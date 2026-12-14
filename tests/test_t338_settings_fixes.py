"""Regression tests for T338 settings audit & ineffective-option fixes."""
from __future__ import annotations

import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.world import UnifiedCase
from covey.app import (
    auto_fallback,
    auto_retry,
    butler as app_butler,
    butler_harness,
    butler_topics,
    council_cards,
    lane_routing,
    model_council,
    web_panels,
    web_settings,
)
from covey.app.butler_env import ButlerEnv
from covey.app.web_ops import Ops
from covey.app.web_sync import WebSync
from covey.cards import butler_panel as cards
from covey.core import (
    butler,
    butler_settings,
    groups as group_records,
    lanes,
    placement,
    projects,
    redaction,
    web_sync,
)
from covey.core.state import read_object, write_json
from covey.core.topics import topic_file
from covey.core.workspaces import config_path


class T338SettingsFixesTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.app.runtime.access.remember_owner_chat("dm")
        write_json(
            config_path(self.ctx.state_dir),
            {
                "default": "project",
                "workspaces": {
                    "project": str(self.work),
                    "docs": str(self.root),
                    "gone": str(self.root / "nope"),
                },
            },
        )
        butler_settings.update(self.ctx.state_dir, enabled=True)
        self.env = ButlerEnv(
            runtime=self.app.runtime,
            topics=self.app.topics,
            messenger=self.app.messenger,
            voice=self.app.voice,
            state_dir=self.ctx.state_dir,
            profile=self.ctx.profile,
            settings=self.app.settings_hub,
        )
        self.ops = Ops(self.env)
        self.web = self.ops.web_settings

    def op(self, **payload):
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op-t338", "payload": payload})

    def test_push_settings_wait_blocks_and_generation_prevents_lost_due(self):
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.env)
        pushed_batches = []
        sync._post_upsert = lambda body: pushed_batches.append(body)

        # Hold settings_lock on another thread briefly, then release: wait=True must wait and push instead of returning 0.
        sync.settings_lock.acquire()
        released = threading.Event()

        def releaser():
            time.sleep(0.08)
            released.set()
            sync.settings_lock.release()

        t = threading.Thread(target=releaser, daemon=True)
        t.start()
        sync.mark_settings_due()
        sent = sync.push_settings("dm", time.time(), wait=True)
        t.join(2)
        self.assertTrue(released.is_set())
        self.assertEqual(sent, 1)
        self.assertEqual(len(pushed_batches), 1)
        self.assertTrue(sync.sent_changed)

        # If a new mutation bumps _settings_gen during snapshot construction, settings_due must NOT be cleared to False.
        real_snapshot = sync.ops.web_settings.snapshot

        def mutating_snapshot(chat, now=None):
            res = real_snapshot(chat, now)
            sync.mark_settings_due()
            return res

        with mock.patch.object(sync.ops.web_settings, "snapshot", side_effect=mutating_snapshot):
            sync.mark_settings_due()
            sync.settings_items("dm", time.time(), False)
        self.assertTrue(sync.settings_due)

    def test_stamps_detects_groups_nodes_proxy_auto_fallback_and_redaction_turns(self):
        s0 = self.web.stamps()

        # 1. groups/*.json change
        group_records.save_group(
            self.ctx.state_dir,
            "oc_grp_t338",
            lambda rec: {**rec, "chat_id": "oc_grp_t338", "active": True, "external": False},
        )
        s1 = self.web.stamps()
        self.assertNotEqual(s0, s1)

        # 2. nodes/registry.json change
        nodes_dir = self.ctx.state_dir / "nodes"
        nodes_dir.mkdir(parents=True, exist_ok=True)
        write_json(nodes_dir / "registry.json", {"nodes": {"box1": {"title": "Box1"}}})
        s2 = self.web.stamps()
        self.assertNotEqual(s1, s2)

        # 3. proxy/settings.json change
        proxy_dir = self.ctx.state_dir / "proxy"
        proxy_dir.mkdir(parents=True, exist_ok=True)
        write_json(proxy_dir / "settings.json", {"enabled": True})
        s3 = self.web.stamps()
        self.assertNotEqual(s2, s3)

        # 4. auto_fallback env change
        with mock.patch.dict(os.environ, {"COVEY_AUTO_FALLBACK": "1", "COVEY_AUTO_FALLBACK_HARNESS": "agy"}):
            s4 = self.web.stamps()
        self.assertNotEqual(s3, s4)

        # 5. redaction/turns.jsonl change
        redaction.record_turn(
            self.ctx.state_dir,
            {"ts": time.time(), "topic": "t" * 32, "number": 12, "model": "claude", "requests": 1, "replaced": 2},
        )
        s5 = self.web.stamps()
        self.assertNotEqual(s3, s5)

    def test_redaction_records_expose_epoch_timestamp(self):
        ts = 1_760_000_123.0
        redaction.record_turn(
            self.ctx.state_dir,
            {"ts": ts, "topic": "a" * 32, "number": 99, "model": "claude", "requests": 2, "replaced": 3},
        )
        records = self.web.snapshot("dm")["redaction"]["records"]
        self.assertEqual(len(records), 1)
        self.assertIsInstance(records[0]["time"], (int, float))
        self.assertEqual(records[0]["time"], ts)

    def test_workspace_remove_and_prune_clear_main_thread_refs_and_butler_topics_fallback(self):
        butler_settings.update(
            self.ctx.state_dir,
            workspace="docs",
            workspace_notes=(("docs", "文档目录"), ("gone", "旧目录")),
            topic_defaults=butler_settings.TopicDefaults(workspace="docs"),
        )
        self.assertEqual(self.op(what="workspace_remove", workspace="docs")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual(saved.topic_defaults.workspace, "")
        self.assertEqual(saved.workspace, "")
        self.assertEqual(saved.note("docs"), "")
        self.assertEqual(saved.note("gone"), "旧目录")

        # Prune missing workspace "gone" clears its refs too.
        butler_settings.update(
            self.ctx.state_dir,
            topic_defaults=butler_settings.TopicDefaults(workspace="gone"),
        )
        self.assertEqual(self.op(what="workspace_prune")[0], "done")
        saved2 = butler_settings.load(self.ctx.state_dir)
        self.assertEqual(saved2.topic_defaults.workspace, "")
        self.assertEqual(saved2.note("gone"), "")

        # Even if topic_defaults.workspace was stale on disk (e.g. removed via card), butler_topics.plan_start falls back cleanly.
        butler_settings.update(
            self.ctx.state_dir,
            topic_defaults=butler_settings.TopicDefaults(workspace="vanished"),
        )
        plan = butler_topics.plan_start(
            self.env,
            {"workspace": "project"},
            butler_settings.load(self.ctx.state_dir),
            ask=False,
            probe=False,
        )
        self.assertIsInstance(plan, dict, plan)
        self.assertEqual(plan["workspace"], "project")

    def test_web_launch_preselect_clears_unsupported_redaction_and_device_worktree(self):
        butler_settings.update(
            self.ctx.state_dir,
            topic_defaults=butler_settings.TopicDefaults(harness="codex", redaction=True, run_mode="worktree"),
        )
        catalog = self.web.snapshot("dm")["launch"]
        chosen = next(m for m in catalog["models"] if m["key"] == catalog["preselect"]["model"])
        if not chosen["redaction"]:
            self.assertEqual(catalog["preselect"]["redaction"], "off")

        # Switching new-topic harness to one without redaction automatically turns topic_defaults.redaction off.
        butler_settings.update(
            self.ctx.state_dir,
            topic_defaults=butler_settings.TopicDefaults(harness="claude", redaction=True),
        )
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_HARNESS, option="codex")[0], "done")
        self.assertFalse(butler_settings.load(self.ctx.state_dir).topic_defaults.redaction)
        # Setting TOPIC_REDACTION=on while non-redacting harness is selected is refused.
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_REDACTION, option="on")[0], "failed")

    def test_butler_workspace_rejects_and_falls_back_from_device_workspace(self):
        write_json(
            config_path(self.ctx.state_dir),
            {
                "default": "project",
                "workspaces": {
                    "project": str(self.work),
                    "gpu": "gpu1:/home/me/proj",
                },
            },
        )
        # Web settings butler workspace list omits remote device workspaces.
        main_rows = self.web.snapshot("dm")["config"]["main"]["rows"]
        space_row = next(r for r in main_rows if r["kind"] == cards.SPACE)
        self.assertNotIn("gpu", [o["value"] for o in space_row["options"]])
        # Attempting to set butler workspace to a device workspace is rejected.
        self.assertEqual(self.op(what="row", kind=cards.SPACE, option="gpu")[0], "failed")
        # Even if hand-edited in main-thread.json, workspace_of falls back to local default instead of resolving "gpu1:...".
        name, workdir = butler_harness.workspace_of(
            self.ctx.state_dir,
            self.work,
            butler_settings.Settings(workspace="gpu"),
        )
        self.assertEqual(name, "project")
        self.assertEqual(workdir, str(self.work.resolve()))

    def test_butler_running_harness_switch_keeps_old_harness_model_consistent(self):
        chat = "dm"
        tid = butler.butler_topic_id(chat)
        tpath = topic_file(self.ctx.state_dir, tid)
        write_json(
            tpath,
            {
                "topic_id": tid,
                "chat_id": chat,
                "root_id": "",
                "thread_id": "",
                "main_thread": True,
                "harness_id": "claude",
                "binding_revision": 1,
                "workspace_locked": True,
                "harness_locked": True,
                "model_settings_snapshot": True,
                "workspace_name": "project",
                "workdir": str(self.work.resolve()),
                "model": "claude-opus",
                "effort": "high",
            },
        )
        butler_settings.update(self.ctx.state_dir, harness="codex", model="codex-gpt", effort="medium")
        b = app_butler.Butler(self.env.topics)
        codex_app = self.env.topics.apps["codex"]

        # While a turn is running in the butler topic, keep_topic must NOT pair harness_id="claude" with model="codex-gpt".
        with mock.patch.object(self.env.runtime.jobs, "in_topic", return_value=True):
            active_harness = b.keep_topic(self.ctx, codex_app, chat)
        self.assertEqual(active_harness, "claude")
        mid = read_object(tpath)
        self.assertEqual((mid["harness_id"], mid["model"], mid["effort"]), ("claude", "claude-opus", "high"))

        # Once idle, keep_topic swaps harness_id, model, and effort together.
        with mock.patch.object(self.env.runtime.jobs, "in_topic", return_value=False):
            swapped_harness = b.keep_topic(self.ctx, codex_app, chat)
        self.assertEqual(swapped_harness, "codex")
        after = read_object(tpath)
        self.assertEqual((after["harness_id"], after["model"], after["effort"]), ("codex", "codex-gpt", "medium"))

    def test_lane_quiet_disable_allows_feishu_response_only_and_updates_turn_lane_note(self):
        with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
            # Saving enabled=False with empty/invalid schedule must succeed and persist feishu_response_only=True.
            state, msg = self.op(
                what="lane_quiet",
                enabled=False,
                start="",
                end="",
                days=[],
                feishu_response_only=True,
            )
            self.assertEqual(state, "done", msg)
            self.assertIn("已暂停副线按时段静默", msg)
            self.assertIn("全天仅需回应时弹飞书", msg)
            self.assertNotIn("全天均照常提醒", msg)

            cfg = lanes.load_config(self.ctx.state_dir)
            self.assertFalse(cfg["enabled"])
            self.assertTrue(cfg["feishu_response_only"])
            # placement.plan / quiet_topic pass state_dir so feishu_quiet reads lane-quiet.json even without global _state.
            lanes.configure_state(None)
            self.assertTrue(placement.feishu_quiet(self.ctx.state_dir))
            self.assertTrue(
                placement.quiet_topic(
                    self.ctx.state_dir,
                    {"topic_id": "t" * 32, "chat_id": "dm", "message_id": "web-op1"},
                )
            )

            # turn_lane_note reflects enabled=False instead of hardcoding 工作日静默时段.
            tid = "b" * 32
            write_json(topic_file(self.ctx.state_dir, tid), {"topic_id": tid, "chat_id": "dm", "lane": "side"})
            note_off = lane_routing.turn_lane_note(self.ctx.state_dir, tid, chat_id="dm")
            self.assertIn("已暂停副线静默", note_off)
            self.assertNotIn("工作日静默时段", note_off)

            # Custom weekend days show 周末 instead of 工作日.
            lanes.save_config(
                self.ctx.state_dir,
                enabled=True,
                start="10:00",
                end="16:00",
                days=[6, 7],
                feishu_response_only=False,
            )
            note_wknd = lane_routing.turn_lane_note(self.ctx.state_dir, tid, chat_id="dm")
            self.assertIn("周末静默时段（10:00–16:00）", note_wknd)

    def test_web_panels_proxy_source_name_and_stale_joining_ttl(self):
        from covey.core import proxy as proxy_records

        # 1. Stale joining record older than JOINING_TTL expires automatically instead of sticking forever.
        now = 1_800_000_000.0
        write_json(
            web_panels.joins_path(self.ctx.state_dir),
            {
                "stuck": {"state": "joining", "at": now - web_panels.JOINING_TTL - 10, "message": ""},
                "fresh": {"state": "joining", "at": now - 10, "message": ""},
            },
        )
        joins = web_panels.read_joins(self.ctx.state_dir, now=now)
        self.assertNotIn("stuck", joins)
        self.assertIn("fresh", joins)

        # 2. Proxy whitelist reads source.name for "来自 <群名>".
        proxy_obj = mock.Mock(
            settings=lambda ctx: {"enabled": True, "user_profile": "me"},
            web_login=mock.Mock(login_seen=(True, 1.0)),
            web=mock.Mock(problems=lambda ctx, settings: []),
            topics=self.env.topics,
        )
        panel = mock.Mock(proxy=proxy_obj, current=lambda s, c: None)
        contacts = [
            {
                "key": "ou_1",
                "name": "张三",
                "kind": "member",
                "paused": False,
                "source": {"chat_id": "oc_group_1", "name": "核心研发群"},
            }
        ]
        with mock.patch.object(proxy_records, "read_contacts", return_value=contacts), \
                mock.patch("covey.cards.proxy_panel.model_rows", return_value=[]):
            tab = web_panels.proxy_tab(self.web.context(), panel, web_settings.row, web_settings.LIMIT)
        self.assertEqual(tab["contacts"][0]["from"], "核心研发群")

    def test_auto_fallback_excludes_butler_topic(self):
        chat = "dm"
        tid = butler.butler_topic_id(chat)
        cfg = auto_fallback.FallbackConfig(enabled=True, retries=3, harness="codex", model="", effort="")
        with self.assertRaisesRegex(ValueError, "管家话题不参与自动切备"):
            auto_fallback.check_compatibility(
                self.env.topics,
                self.ctx,
                {"topic_id": tid, "chat_id": chat, "harness_id": "claude"},
                {"topic_id": tid, "chat_id": chat, "key": "k1"},
                cfg,
            )

    def test_council_feishu_discuss_passes_default_preset_debate(self):
        captured = {}

        def fake_start_council(*args, **kwargs):
            captured.update(kwargs)
            return {}

        bridge_app = SimpleNamespace(
            runtime=self.env.runtime,
            messenger=mock.Mock(),
            voice=mock.Mock(),
            topics=SimpleNamespace(butler_env=self.env),
        )
        ctx = SimpleNamespace(state_dir=self.ctx.state_dir, topic_id="t" * 32, workdir=str(self.work))
        with mock.patch.object(model_council, "start_council", side_effect=fake_start_council):
            handled = council_cards.maybe_handle_topic_message(
                bridge_app,
                ctx,
                "dm",
                "om_msg_1234567890123456",
                self.env.runtime.owner_open_id,
                "/discuss 方案对比",
            )
        self.assertTrue(handled)
        self.assertEqual(captured.get("default_preset"), "debate")

    def test_checkpoint_council_auto_models_string_preserved(self):
        from covey.core.jobs import checkpoint_file, job_key, upsert_job_record

        spec = {"prompt": "讨论一下", "models": "auto"}
        captured = {}

        def fake_start_council(env, topic_app, state, chat_id, topic_id, op_id, payload, **kwargs):
            captured["payload"] = payload
            return {}

        tid = "c" * 32
        write_json(topic_file(self.ctx.state_dir, tid), {"topic_id": tid, "chat_id": "dm", "harness_id": "claude", "title": "测试"})
        jkey = job_key("om_1", 1)
        cp_path = checkpoint_file(self.ctx.state_dir, jkey)
        write_json(cp_path, {"council": spec})
        upsert_job_record(
            self.ctx.state_dir,
            jkey,
            topic_id=tid,
            chat_id="dm",
            job_id=1,
            message_id="om_1",
            status="done",
            checkpoint_path=str(cp_path),
        )
        gateway = SimpleNamespace(butler_env=self.env, topics=self.env.topics, runtime=self.env.runtime)
        job = SimpleNamespace(key=jkey, topic_id=tid, chat_id="dm", job_id=1, message_id="om_1")
        with mock.patch.object(model_council, "start_council", side_effect=fake_start_council):
            model_council.after_runner(gateway, job, self.ctx)
        self.assertEqual(captured["payload"]["models"], ["auto"])

    def test_new_project_lead_inherits_fresh_butler_settings_over_stale_topic_json(self):
        from covey.app.projects import Projects

        chat = "dm"
        butler_tid = butler.butler_topic_id(chat)
        butler_path = topic_file(self.ctx.state_dir, butler_tid)
        write_json(
            butler_path,
            {
                "topic_id": butler_tid,
                "chat_id": chat,
                "harness_id": "claude",
                "model": "claude-old",
                "effort": "low",
                "workspace_name": "project",
                "workdir": str(self.work.resolve()),
            },
        )
        # Ensure main-thread.json has strictly newer mtime than stale butler topic.json.
        old_ns = butler_path.stat().st_mtime_ns - 5_000_000_000
        os.utime(butler_path, ns=(old_ns, old_ns))
        butler_settings.update(self.ctx.state_dir, harness="codex", model="codex-fresh", effort="high")

        rec = projects.new_record(chat_id=chat, name="同步测试专项", project_id="pt338fresh")
        projects.create(self.ctx.state_dir, rec)
        proj = Projects(self.env)
        self.assertTrue(proj.step_lead(projects.read_record(self.ctx.state_dir, "pt338fresh")))
        lead = read_object(topic_file(self.ctx.state_dir, rec["lead_topic_id"]))
        self.assertEqual((lead["harness_id"], lead["model"], lead["effort"]), ("codex", "codex-fresh", "high"))

    def test_auto_fallback_web_settings_override_env_and_validate(self):
        with mock.patch.dict(
            os.environ,
            {
                "COVEY_AUTO_FALLBACK": "0",
                "COVEY_AUTO_FALLBACK_RETRIES": "3",
                "COVEY_AUTO_FALLBACK_HARNESS": "",
            },
        ):
            # Initially reads env defaults with source='env' and editable=True.
            snap0 = self.web.snapshot("dm")
            self.assertEqual(snap0["auto_fallback"]["enabled"], False)
            self.assertEqual(snap0["auto_fallback"]["source"], "env")
            self.assertTrue(snap0["auto_fallback"]["editable"])

            # Enabling without target harness is rejected.
            state, msg = self.op(what="auto_fallback", enabled=True, retries=2, harness="", model="", effort="")
            self.assertEqual(state, "failed")
            self.assertIn("备用模型", msg)

            # Saving valid fallback overrides env defaults in main-thread.json and auto_fallback.config(state_dir).
            choices = self.web.choices(self.ctx)
            codex_entry = next((v for v in choices.values() if v.get("harness") == "codex"), None)
            target_model = codex_entry["model"] if codex_entry else ""
            target_effort = (codex_entry.get("levels") or [""])[0] if codex_entry else ""
            state, msg = self.op(
                what="auto_fallback",
                enabled=True,
                retries=2,
                harness="codex",
                model=target_model,
                effort=target_effort,
            )
            self.assertEqual(state, "done", msg)
            self.assertIn("已启用自动切备", msg)
            cfg = auto_fallback.config(self.ctx.state_dir)
            self.assertTrue(cfg.enabled)
            self.assertEqual((cfg.retries, cfg.harness, cfg.model, cfg.effort), (2, "codex", target_model, target_effort))
            self.assertTrue(auto_fallback.enabled(self.ctx.state_dir))
            snap1 = self.web.snapshot("dm")
            self.assertEqual(snap1["auto_fallback"]["source"], "settings")
            self.assertTrue(snap1["auto_fallback"]["enabled"])

            # Turning off explicitly via web overrides even when env COVEY_AUTO_FALLBACK=1.
            with mock.patch.dict(os.environ, {"COVEY_AUTO_FALLBACK": "1", "COVEY_AUTO_FALLBACK_HARNESS": "codex"}):
                state, msg = self.op(
                    what="auto_fallback",
                    enabled=False,
                    retries=2,
                    harness="codex",
                    model=target_model,
                    effort=target_effort,
                )
                self.assertEqual(state, "done", msg)
                self.assertFalse(auto_fallback.enabled(self.ctx.state_dir))

    def test_non_claude_butler_exposes_rollover_threshold_and_edits_compact_tokens(self):
        butler_settings.update(self.ctx.state_dir, harness="codex", model="codex-gpt", effort="high")
        snap = self.web.snapshot("dm")
        main_rows = {r["key"]: r for r in snap["config"]["main"]["rows"]}
        self.assertIn("compact", main_rows)
        self.assertEqual(main_rows["compact"]["label"], "会话滚动阈值")
        self.assertTrue(main_rows["compact"]["editable"])

        state, msg = self.op(what="row", kind=cards.COMPACT, option="300000")
        self.assertEqual(state, "done", msg)
        self.assertEqual(butler_settings.load(self.ctx.state_dir).compact_tokens, 300_000)

    def test_auto_retry_result_elements_reads_saved_auto_fallback_state_dir(self):
        choices = self.web.choices(self.ctx)
        codex_entry = next((v for v in choices.values() if v.get("harness") == "codex"), None)
        target_model = codex_entry["model"] if codex_entry else ""
        target_effort = (codex_entry.get("levels") or [""])[0] if codex_entry else ""
        state, msg = self.op(
            what="auto_fallback",
            enabled=True,
            retries=4,
            harness="codex",
            model=target_model,
            effort=target_effort,
        )
        self.assertEqual(state, "done", msg)
        rec = {
            "status": "failed",
            "execution_status": "failed",
            "auto_retry_state": "pending",
            "auto_retry_kind": auto_retry.AUTO_FALLBACK,
            "auto_retry_at": time.time() + 60,
            "auto_retry_attempt": 5,
        }
        # Works both without state_dir (backward-compatible) and with state_dir (reads main-thread.json target).
        elems_plain = auto_retry.result_elements("topic", 7, rec)
        self.assertTrue(elems_plain)
        elems_state = auto_retry.result_elements("topic", 7, rec, state_dir=self.ctx.state_dir)
        self.assertIn("codex", str(elems_state[0]))
        ctrls = auto_retry.failed_controls("topic", 7, rec, state_dir=self.ctx.state_dir)
        self.assertIn("codex", str(ctrls[0]))

    def test_auto_retry_count_consistent_across_delivery_notice_queue_and_web(self):
        from support import make_job
        from covey.app import web_turns
        from covey.app.turn_delivery import TurnDelivery
        from covey.core.jobs import job_key, upsert_job_record

        choices = self.web.choices(self.ctx)
        codex_entry = next((v for v in choices.values() if v.get("harness") == "codex"), None)
        target_model = codex_entry["model"] if codex_entry else ""
        target_effort = (codex_entry.get("levels") or [""])[0] if codex_entry else ""

        # Env defaults to retries=3, while web settings configure enabled=True, retries=1.
        with mock.patch.dict(
            os.environ,
            {
                "COVEY_AUTO_FALLBACK": "0",
                "COVEY_AUTO_FALLBACK_RETRIES": "3",
                "COVEY_AUTO_FALLBACK_HARNESS": "",
            },
        ):
            state, msg = self.op(
                what="auto_fallback",
                enabled=True,
                retries=1,
                harness="codex",
                model=target_model,
                effort=target_effort,
            )
            self.assertEqual(state, "done", msg)

            tid = "r" * 32
            due_at = time.time() + 60
            write_json(
                topic_file(self.ctx.state_dir, tid),
                {
                    "topic_id": tid,
                    "chat_id": "dm",
                    "root_id": "om_root_retry",
                    "thread_id": "omt_retry",
                    "harness_id": "claude",
                    "binding_revision": 1,
                    "workspace_name": "project",
                    "workdir": str(self.work.resolve()),
                    "model": "claude-opus",
                    "effort": "high",
                },
            )
            import dataclasses
            ctx = dataclasses.replace(
                self.ctx,
                topic_id=tid,
                reply_to_message_id="om_root_retry",
                workspace_name="project",
                workdir=str(self.work.resolve()),
                history_path=self.ctx.state_dir / "history-retry.jsonl",
                session_path=self.ctx.state_dir / "session-retry.json",
                sessions_dir=self.ctx.state_dir / "sessions",
                timeout=300,
                model="claude-opus",
                effort="high",
                options={"binding_revision": 1},
            )

            # 1. TurnDelivery failure settlement (status_message + terminal notice) & QuietDelivery.notice_words
            planned = auto_retry.Planned(due_at, 1, auto_retry.RESOURCE_UNAVAILABLE)
            job = make_job(
                job_id=42,
                topic_id=tid,
                chat_id="dm",
                message_id="om_fail_42",
                progress=SimpleNamespace(card_id="card_42", message_id="om_card_42"),
                checkpoint_path=str(self.ctx.state_dir / "cp-42.json"),
                sender_id=self.env.runtime.owner_open_id,
                user_text="测试重试一致性",
            )
            turn = SimpleNamespace(
                status="failed",
                status_message="quota_exhausted",
                final_text="额度不足",
                verified_delivery=None,
                verified_outcome=SimpleNamespace(status="failed", notice=lambda: "", error_code="quota_exhausted"),
                outcome=SimpleNamespace(status="failed", error_code="quota_exhausted", policy_event=None),
                allow_resume=True,
            )
            mock_cards = mock.Mock()
            mock_cards.render_stream_final = lambda j, text, **kw: text
            mock_cards.exceeds_stream_card_limit = lambda text: False
            mock_cards.body_cut.return_value = False
            mock_cards.update_job_streaming_reply.return_value = True
            record_calls = []
            send_text = mock.Mock(return_value=True)
            delivery = TurnDelivery(
                job,
                ctx,
                turn,
                prefix="p",
                cards=mock_cards,
                runtime=mock.Mock(),
                artifacts=mock.Mock(),
                questions=mock.Mock(),
                steering=mock.Mock(),
                record_job_state=lambda c, j, st, sm, **kw: record_calls.append((st, sm, kw)),
                send_text=send_text,
                retry=planned,
            )
            with mock.patch.object(TurnDelivery, "texts", return_value=("额度不足", "额度不足", False)), \
                    mock.patch.object(TurnDelivery, "send", return_value=(True, True)), \
                    mock.patch("covey.app.turn_delivery.append_history"), \
                    mock.patch("covey.app.turn_delivery.close_streaming_reply_async"), \
                    mock.patch("covey.app.turn_delivery.show_outcome"), \
                    mock.patch("covey.app.turn_delivery.butler_reply.show_dropped", return_value=False), \
                    mock.patch("covey.app.turn_delivery.butler_reply.say_outcome"):
                delivery.deliver(None)

            # Settlement status_message written to job record uses 1/1 (not 1/3)
            self.assertIn("（第 1/1 次）", turn.status_message)
            self.assertNotIn("1/3", turn.status_message)
            self.assertTrue(any("（第 1/1 次）" in sm for _, sm, _ in record_calls))
            self.assertFalse(any("1/3" in sm for _, sm, _ in record_calls))

            # Failure terminal notification uses 1/1 (not 1/3)
            send_text.assert_called_once()
            notice_text = send_text.call_args.args[2]
            self.assertIn("（第 1/1 次）", notice_text)
            self.assertNotIn("1/3", notice_text)

            # QuietDelivery.notice_words uses 1/1 (not 1/3)
            quiet_words = delivery.notice_words()
            self.assertIn("（第 1/1 次）", quiet_words)
            self.assertNotIn("1/3", quiet_words)

            # 2. Result card (result_elements) & Web workbench (web_turns.failure_of) use 1/1 / total=1
            jkey = job_key("om_fail_42", 42)
            rec = {
                "key": jkey,
                "job_id": 42,
                "message_id": "om_fail_42",
                "topic_id": tid,
                "chat_id": "dm",
                "kind": "chat",
                "backend": "claude",
                "harness_id": "claude",
                "model": "claude-opus",
                "effort": "high",
                "binding_revision": 1,
                "status": "failed",
                "execution_status": "failed",
                "failure_code": "quota_exhausted",
                "status_message": turn.status_message,
                "user_text": "测试重试一致性",
                "workdir": str(self.work.resolve()),
                "auto_retry_state": "pending",
                "auto_retry_kind": auto_retry.RESOURCE_UNAVAILABLE,
                "auto_retry_at": due_at,
                "auto_retry_attempt": 1,
            }
            upsert_job_record(self.ctx.state_dir, jkey, **{k: v for k, v in rec.items() if k != "key"})
            elems = auto_retry.result_elements(tid, 42, rec, state_dir=self.ctx.state_dir)
            self.assertIn("（第 1/1 次）", str(elems[0]))
            self.assertNotIn("1/3", str(elems[0]))

            web_fail_res = web_turns.failure_of(rec, state_dir=self.ctx.state_dir)
            self.assertEqual(web_fail_res["auto_retry"]["total"], 1)
            web_fail_rl = web_turns.failure_of(
                {**rec, "failure_code": "rate_limited", "auto_retry_kind": auto_retry.RATE_LIMITED},
                state_dir=self.ctx.state_dir,
            )
            self.assertEqual(web_fail_rl["auto_retry"]["total"], 1)

            # 3. TaskControls automatic retry queued line uses 1/1 (not 1/3)
            claude_app = self.env.topics.apps["claude"]
            queued_msgs = []
            with mock.patch.object(claude_app.controls.cards, "create_streaming_reply", return_value=None), \
                    mock.patch.object(
                        claude_app.controls,
                        "record_job_state",
                        side_effect=lambda c, j, st, sm, **kw: queued_msgs.append((st, sm)),
                    ), \
                    mock.patch.object(claude_app.controls.runtime, "enqueue_reply_job", return_value=None):
                claude_app.controls.retry_topic(ctx, "dm", "auto-retry-42-1", job_id=42, automatic=1)
            self.assertTrue(any(st == "queued" and "（第 1/1 次）" in sm for st, sm in queued_msgs), queued_msgs)
            self.assertFalse(any("1/3" in sm for _, sm in queued_msgs), queued_msgs)


if __name__ == "__main__":
    unittest.main()
