"""T210 regression tests for C1, C2, and U5 (council visibility, clean handoff, turn_source, and active-council gates)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import (
    binding,
    butler_topics,
    detached,
    launch_submit,
    model_council as app_council,
    project_loop,
    web_collect,
    web_ops,
)
from covey.core import model_council as core_council, projects, queued_inputs, turn_source
from covey.core.state import read_json, write_json


def _make_topic_dir(state: Path, topic_id: str, chat_id: str = "oc_chat", *, title: str = "测试话题") -> Path:
    tdir = state / "topics" / topic_id
    tdir.mkdir(parents=True, exist_ok=True)
    write_json(
        tdir / "topic.json",
        {
            "topic_id": topic_id,
            "chat_id": chat_id,
            "root_id": "om_root_1",
            "title": title,
            "harness_id": "codex",
            "model": "gpt-5",
            "workspace_name": "covey",
        },
        ensure_ascii=False,
    )
    return tdir


def _make_active_council(
    state: Path,
    topic_id: str,
    council_id: str = "mc-t210-1",
    *,
    status: str = "running",
    stage: str = "opening",
) -> dict:
    rec = core_council.make_council(
        council_id=council_id,
        topic_id=topic_id,
        message_id="cp-bt-1",
        prompt="方案 A 和方案 B 怎么选？",
        participants=[{"key": "codex:gpt-5", "harness": "codex", "label": "GPT-5"}],
        rounds=1,
        mode="chatroom",
    )
    rec["status"] = status
    rec["stage"] = stage
    core_council.save_council(state, topic_id, rec)
    return rec


class C1WebCollectCouncilVisibilityTests(unittest.TestCase):
    def test_council_only_topic_is_visible_with_running_and_awaiting_owner_states(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_c1"
            topic = "a" * 64
            _make_topic_dir(state, topic, chat, title="管家直拉讨论室")

            for status, expected_word, expected_tone in (
                ("running", "在做", "running"),
                ("awaiting_owner", "等你", "waiting"),
                ("done", "做完", "done"),
            ):
                _make_active_council(state, topic, council_id="mc-direct-1", status=status, stage=status)
                collector = web_collect.Collector(
                    SimpleNamespace(state_dir=state, topics=SimpleNamespace(apps={}, default="codex"))
                )
                collector.look_inputs(state, chat)
                items = collector.topic_items(state, chat, topic, [], now=1_800_000_000.0)
                topic_item = next((it for it in items if it.get("type") == "topic" and it.get("key") == topic), None)
                self.assertIsNotNone(topic_item, f"council-only topic hidden in status={status}")
                data = topic_item["data"]
                self.assertEqual(data["state"], expected_word)
                self.assertEqual(data["tone"], expected_tone)
                self.assertGreater(data["updated_at"], 0)
                self.assertEqual(len(data.get("councils") or ()), 1)

    def test_council_topic_ids_discovers_council_only_topics_for_pass(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_c1"
            topic = "b" * 64
            _make_topic_dir(state, topic, chat, title="无主任务讨论室")
            _make_active_council(state, topic, council_id="mc-direct-2", status="done", stage="done")
            found = core_council.council_topic_ids(state, chat_id=chat, since=0.0)
            self.assertIn(topic, found)


class C1ButlerDirectCouncilHandoffTests(unittest.TestCase):
    def test_butler_direct_council_strips_bridge_wrapper_and_calls_model_council_directly(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_bt"
            topic_id = "c" * 64
            tdir = _make_topic_dir(state, topic_id, chat, title="讨论架构")
            path = state / "butler-open.json"
            req = SimpleNamespace(
                id="req1234567890abcd",
                job_key="jk-1",
                args={"council": {"prompt": "评估同步架构演进", "preset": "debate"}},
            )
            plan = {
                "harness": "codex",
                "model": "gpt-5",
                "effort": "",
                "workspace": "covey",
                "workdir": str(state),
                "run_mode": "direct",
                "worktree_wanted": False,
                "redaction": False,
                "start": True,
            }
            record = {
                "request": req.id,
                "job_key": req.job_key,
                "chat_id": chat,
                "title": "讨论架构",
                "why": "",
                "plan": plan,
                "at": 1_800_000_000.0,
                "sequence": 0,
                "root_message_id": "om_root_bt",
                "topic_id": topic_id,
            }
            write_json(path, record, ensure_ascii=False)

            captured = {}

            def fake_start_council(env, app, st, ch, tid, op_id, payload, **kwargs):
                captured["payload"] = dict(payload)
                captured["kwargs"] = dict(kwargs)
                return "已开启讨论聊天室（受邀：GPT-5）"

            ctx = SimpleNamespace(state_dir=state, topic_id=topic_id, history_path=tdir / "history.jsonl")
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                submission=SimpleNamespace(event_context=lambda base, ev: ctx),
            )
            env = SimpleNamespace(
                state_dir=state,
                topics=SimpleNamespace(apps={"codex": app}),
                council_cards=None,  # Deliberately None: must not rely on Feishu council_cards wrapper.
                web_touch=None,
            )
            owner = SimpleNamespace(model_words="主人原话：重点对比延迟和一致性", said=(("主人原话：重点对比延迟和一致性", 0),))

            with (
                mock.patch.object(butler_topics, "_place"),
                mock.patch.object(butler_topics, "send_root", return_value=True),
                mock.patch.object(butler_topics, "bind_topic", return_value="T210"),
                mock.patch.object(butler_topics, "handed", return_value=(owner, ())),
                mock.patch.object(butler_topics, "link_back", return_value=""),
                mock.patch.object(butler_topics, "config_line", return_value="codex"),
                mock.patch.object(app_council, "start_council", side_effect=fake_start_council),
            ):
                res = butler_topics._open(env, req, path, record, chat, "评估同步架构演进", req.args)

            self.assertTrue(res["ok"])
            self.assertEqual(captured["payload"]["text"], "评估同步架构演进")
            self.assertNotIn("[Bridge 说明]", captured["payload"]["text"])
            self.assertIn("主人原话", captured["payload"].get("handoff_context", ""))
            self.assertNotIn("[Bridge 说明]", captured["payload"].get("handoff_context", ""))

    def test_butler_worktree_council_preserves_launch_draft_and_starts_in_confirmed_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            repo_dir = state / "orig-repo"
            repo_dir.mkdir()
            wt_dir = state / "worktree-t210"
            wt_dir.mkdir()
            chat = "oc_chat_wt"
            topic_id = "9" * 64
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            write_json(
                tdir / "topic.json",
                {
                    "topic_id": topic_id,
                    "chat_id": chat,
                    "root_id": "om_root_wt",
                    "title": "独立工作树讨论",
                    "harness_id": "codex",
                    "binding_revision": 1,
                    "origin": {
                        "launch": {
                            "workspace": "covey",
                            "run_mode": "worktree",
                            "model": "gpt-5",
                            "effort": "",
                        }
                    },
                },
                ensure_ascii=False,
            )
            path = state / "butler-open-wt.json"
            req = SimpleNamespace(
                id="reqwt1234567890ab",
                job_key="jk-wt",
                args={"council": {"prompt": "评审独立工作树改造方案", "preset": "debate"}},
            )
            plan = {
                "harness": "codex",
                "model": "gpt-5",
                "effort": "",
                "workspace": "covey",
                "workdir": str(repo_dir),
                "run_mode": "worktree",
                "worktree_wanted": False,
                "redaction": False,
                "start": False,
            }
            record = {
                "request": req.id,
                "job_key": req.job_key,
                "chat_id": chat,
                "title": "独立工作树讨论",
                "why": "",
                "plan": plan,
                "at": 1_800_000_000.0,
                "sequence": 0,
                "root_message_id": "om_root_wt",
                "topic_id": topic_id,
            }
            write_json(path, record, ensure_ascii=False)

            ctx = SimpleNamespace(
                state_dir=state,
                topic_id=topic_id,
                history_path=tdir / "history.jsonl",
                default_workdir=repo_dir,
            )
            enqueued_calls: list[tuple] = []

            def fake_enqueue(env_, app_, req_, rec_, ch_, pr_, ev_, tok_, lbl_):
                from covey.core.jobs import upsert_job_record

                enqueued_calls.append((pr_, rec_["plan"]["start"]))
                upsert_job_record(
                    state,
                    f"main-{tok_}",
                    job_id=101,
                    topic_id=topic_id,
                    chat_id=chat,
                    message_id=f"main-{tok_}",
                    status="waiting_workspace",
                    user_text=pr_,
                )
                return False

            started_councils: list[dict] = []

            def fake_start_council(env_, app_, st_, ch_, tid_, op_id_, payload_, **kwargs_):
                started_councils.append({"topic_id": tid_, "payload": dict(payload_), "kwargs": dict(kwargs_)})
                return "已开启讨论聊天室（受邀：GPT-5）"

            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                submission=SimpleNamespace(event_context=lambda base, ev: ctx),
                models=SimpleNamespace(configured_context=lambda c: c),
                runtime=SimpleNamespace(log=lambda m: None),
            )
            env = SimpleNamespace(
                state_dir=state,
                topics=SimpleNamespace(apps={"codex": app}),
                council_start=fake_start_council,
                web_touch=None,
            )
            owner = SimpleNamespace(model_words="主人原话：不要动原仓库", said=(("主人原话：不要动原仓库", 0),))

            with (
                mock.patch.object(butler_topics, "_place"),
                mock.patch.object(butler_topics, "send_root", return_value=True),
                mock.patch.object(butler_topics, "bind_topic", return_value="T211"),
                mock.patch.object(butler_topics, "handed", return_value=(owner, ())),
                mock.patch.object(butler_topics, "link_back", return_value=""),
                mock.patch.object(butler_topics, "config_line", return_value="codex"),
                mock.patch.object(butler_topics, "_enqueue", side_effect=fake_enqueue),
            ):
                res = butler_topics._open(env, req, path, record, chat, "评审独立工作树改造方案", req.args)

            # 1) Must NOT start council on original repo or lock original repo; must keep launch draft + council spec
            self.assertTrue(res["ok"])
            self.assertFalse(res.get("started", False))
            self.assertIn("确认启动后将自动拉起多模型讨论室", res["text"])
            self.assertEqual(started_councils, [])
            self.assertEqual(len(enqueued_calls), 1)
            tdata = read_json(tdir / "topic.json")
            self.assertFalse(tdata.get("workspace_locked"))
            self.assertNotEqual(tdata.get("workdir"), str(repo_dir))
            draft = tdata["origin"]["launch"]
            self.assertEqual(draft["run_mode"], "worktree")
            self.assertEqual(draft["council"]["payload"]["text"], "评审独立工作树改造方案")
            self.assertNotIn("[Bridge 说明]", draft["council"]["payload"]["text"])
            self.assertIn("不要动原仓库", draft["council"]["payload"].get("handoff_context", ""))

            # 2) Confirming launch card after worktree creation starts council inside wt_dir and skips normal turn
            deferred_callbacks: list = []
            start_ws_calls: list[dict] = []

            def fake_start_workspace(c_, ch_, ws_, directory=None, on_bound=None, release=True):
                start_ws_calls.append({"directory": directory, "release": release})
                if on_bound:
                    on_bound()
                return ""

            app.submission.start_workspace = fake_start_workspace
            topics_obj = SimpleNamespace(
                apps={"codex": app},
                butler_env=env,
                select_harness=lambda c_, ch_, h_: ctx,
            )
            app.topics = topics_obj
            form_path = state / "launch-forms" / "form123.json"
            form_path.parent.mkdir(parents=True, exist_ok=True)
            form_rec = {"status": "creating_worktree", "topic_id": topic_id, "chat_id": chat}
            write_json(form_path, form_rec, ensure_ascii=False)
            launch_plan = {
                "chat_id": chat,
                "harness": "codex",
                "model": "gpt-5",
                "effort": "",
                "label": "GPT-5",
                "work_mode": "",
                "model_key": "codex:gpt-5",
                "preference_effort": "",
                "workspace": "covey",
                "source": str(repo_dir),
                "run_mode": "worktree",
                "submitted_at": 1_800_000_010.0,
                "topic": "T211",
            }
            with (
                mock.patch.object(launch_submit, "after_ack", side_effect=lambda fn, **kw: deferred_callbacks.append(fn)),
                mock.patch.object(launch_submit, "remember_launch"),
                mock.patch.object(launch_submit, "publish_receipt"),
            ):
                launch_submit._start_topic(app, ctx, form_path, form_rec, launch_plan, wt_dir, "covey/t211")

            self.assertEqual(len(start_ws_calls), 1)
            self.assertEqual(start_ws_calls[0]["directory"], wt_dir)
            self.assertFalse(start_ws_calls[0]["release"], "must not release waiting placeholder job as normal turn")
            # Run deferred callbacks (starts council in wt_dir)
            for cb in deferred_callbacks:
                cb()
            self.assertEqual(len(started_councils), 1)
            self.assertEqual(started_councils[0]["kwargs"]["workdir"], wt_dir)
            self.assertTrue(started_councils[0]["kwargs"]["skip_history_user"])
            self.assertEqual(started_councils[0]["payload"]["text"], "评审独立工作树改造方案")
            # Council spec consumed from topic.json so it never double-triggers
            tdata_after = read_json(tdir / "topic.json")
            self.assertNotIn("council", (tdata_after.get("origin") or {}).get("launch") or {})

    def test_butler_worktree_council_keeps_and_releases_followup_supplements_sent_during_launch_wait(self):
        from covey.core.jobs import find_job_record, upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            repo_dir = state / "orig-repo"
            repo_dir.mkdir()
            wt_dir = state / "worktree-t210-supp"
            wt_dir.mkdir()
            chat = "oc_chat_wt_supp"
            topic_id = "8" * 64
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            placeholder_mid = "main-toksupp1"
            write_json(
                tdir / "topic.json",
                {
                    "topic_id": topic_id,
                    "chat_id": chat,
                    "root_id": "om_root_wt_supp",
                    "title": "独立工作树补充测试",
                    "harness_id": "codex",
                    "binding_revision": 1,
                    "origin": {
                        "launch": {
                            "workspace": "covey",
                            "run_mode": "worktree",
                            "council": {
                                "op_id": "butler-supp",
                                "message_id_override": "cp-bt-supp",
                                "council_id_override": "mc-bt-supp",
                                "placeholder_message_id": placeholder_mid,
                                "topic_title": "独立工作树补充测试",
                                "payload": {"text": "评审方案", "preset": "debate"},
                            },
                        }
                    },
                },
                ensure_ascii=False,
            )
            # 1) Placeholder job from butler topic_start
            upsert_job_record(
                state,
                placeholder_mid,
                job_id=201,
                topic_id=topic_id,
                chat_id=chat,
                message_id=placeholder_mid,
                status="waiting_workspace",
                user_text="评审方案",
            )
            # 2) User follow-up supplement sent while waiting on the launch card
            upsert_job_record(
                state,
                "om_supp_followup",
                job_id=202,
                topic_id=topic_id,
                chat_id=chat,
                message_id="om_supp_followup",
                status="waiting_workspace",
                user_text="补充：再看一下边界条件",
            )

            ctx = SimpleNamespace(
                state_dir=state,
                topic_id=topic_id,
                history_path=tdir / "history.jsonl",
                default_workdir=repo_dir,
            )
            start_ws_calls: list[dict] = []
            started_councils: list[dict] = []
            deferred_callbacks: list = []

            def fake_start_workspace(c_, ch_, ws_, directory=None, on_bound=None, release=True):
                start_ws_calls.append({"directory": directory, "release": release})
                if on_bound:
                    on_bound()
                return ""

            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                submission=SimpleNamespace(
                    event_context=lambda base, ev: ctx,
                    start_workspace=fake_start_workspace,
                ),
                models=SimpleNamespace(configured_context=lambda c: c),
                runtime=SimpleNamespace(log=lambda m: None),
            )
            env = SimpleNamespace(
                state_dir=state,
                topics=SimpleNamespace(apps={"codex": app}),
                council_start=lambda *a, **kw: started_councils.append({"args": a, "kwargs": kw}) or "ok",
                web_touch=None,
            )
            app.topics = SimpleNamespace(
                apps={"codex": app},
                butler_env=env,
                select_harness=lambda c_, ch_, h_: ctx,
            )
            form_path = state / "launch-forms" / "form_supp.json"
            form_path.parent.mkdir(parents=True, exist_ok=True)
            form_rec = {"status": "creating_worktree", "topic_id": topic_id, "chat_id": chat}
            write_json(form_path, form_rec, ensure_ascii=False)
            launch_plan = {
                "chat_id": chat,
                "harness": "codex",
                "model": "gpt-5",
                "effort": "high",
                "label": "GPT-5",
                "work_mode": "",
                "model_key": "codex:gpt-5",
                "preference_effort": "high",
                "workspace": "covey",
                "source": str(repo_dir),
                "run_mode": "worktree",
                "submitted_at": 1_800_000_020.0,
                "topic": "T212",
            }
            with (
                mock.patch.object(launch_submit, "after_ack", side_effect=lambda fn, **kw: deferred_callbacks.append(fn)),
                mock.patch.object(launch_submit, "remember_launch"),
                mock.patch.object(launch_submit, "publish_receipt"),
            ):
                launch_submit._start_topic(app, ctx, form_path, form_rec, launch_plan, wt_dir, "covey/t212")

            # Placeholder job cancelled; user follow-up supplement preserved & updated; start_workspace releases it
            ph_rec = find_job_record(state, placeholder_mid)
            supp_rec = find_job_record(state, "om_supp_followup")
            self.assertEqual(ph_rec["status"], "cancelled")
            self.assertEqual(ph_rec["cancel_requested_by"], "council_launch")
            self.assertEqual(supp_rec["status"], "waiting_workspace")
            self.assertEqual(supp_rec["model"], "gpt-5")
            self.assertEqual(supp_rec["effort"], "high")
            self.assertEqual(len(start_ws_calls), 1)
            self.assertTrue(start_ws_calls[0]["release"], "must release non-placeholder user supplements")
            for cb in deferred_callbacks:
                cb()
            self.assertEqual(len(started_councils), 1)
            self.assertEqual(started_councils[0]["kwargs"]["workdir"], wt_dir)


class C2CouncilSynthTurnSourceTests(unittest.TestCase):
    def test_council_synth_turn_source_behavior_and_refusal(self):
        src = turn_source.make(
            turn_source.COUNCIL_SYNTH,
            asserted_by=turn_source.PARTY_BRIDGE,
            origin={"topic": "t1", "chat": "c1"},
        )
        beh = turn_source.behavior({"turn_source": src})
        self.assertFalse(beh.owner_words)
        self.assertFalse(beh.answers_questions)
        self.assertFalse(beh.steers)
        self.assertTrue(beh.own_delivery)
        self.assertFalse(beh.owner_send)
        # Must run even when COVEY_COLLAB is disabled.
        with mock.patch.dict("os.environ", {"COVEY_COLLAB": "0"}, clear=False):
            self.assertEqual(turn_source.refusal({"turn_source": src}), "")

    def test_enqueue_synthesis_uses_non_web_prefix_and_explicit_turn_source(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_c2"
            topic = "d" * 64
            _make_topic_dir(state, topic, chat)
            rec = _make_active_council(state, topic, council_id="mc-synth-1", status="running", stage="debate")
            captured = {}

            def fake_enqueue(where, content, chat_id, message_id, **kwargs):
                captured["message_id"] = message_id
                captured["kwargs"] = dict(kwargs)
                return SimpleNamespace(job_id=42)

            ctx = SimpleNamespace(state_dir=state, topic_id=topic, history_path=state / "topics" / topic / "history.jsonl")
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                submission=SimpleNamespace(
                    event_context=lambda base, ev: ctx,
                    enqueue_chat_job=fake_enqueue,
                ),
            )
            env = SimpleNamespace(state_dir=state)
            import threading

            with mock.patch.object(app_council, "watch_synthesis"):
                ok = app_council._enqueue_council_synthesis(
                    env,
                    app,
                    state,
                    chat,
                    topic,
                    "ou_owner",
                    rec,
                    threading.Lock(),
                    app_council._StopSignal(),
                    on_update=None,
                )
            self.assertTrue(ok)
            self.assertEqual(captured["message_id"], "council-synth-mc-synth-1")
            self.assertFalse(captured["message_id"].startswith("web-"))
            ts = captured["kwargs"].get("source")
            self.assertIsInstance(ts, dict)
            self.assertEqual(turn_source.kind({"turn_source": ts}), turn_source.COUNCIL_SYNTH)
            self.assertFalse(turn_source.behavior({"turn_source": ts}).owner_words)
            # Legacy prefix remains readable in core sync_synthesizing.
            from covey.core.jobs import job_file

            legacy_cid = "mc-old-legacy"
            legacy_rec = _make_active_council(state, topic, council_id=legacy_cid, status="synthesizing", stage="synthesizing")
            legacy_rec["synth_job_id"] = "77"
            core_council.save_council(state, topic, legacy_rec)
            write_json(
                job_file(state, f"web-council-synth-{legacy_cid}"),
                {"job_id": 77, "topic_id": topic, "message_id": f"web-council-synth-{legacy_cid}", "status": "done"},
                ensure_ascii=False,
            )
            self.assertFalse(core_council.settle_synthesis(state, topic, legacy_cid))
            self.assertEqual(core_council.load_council(state, topic, legacy_cid)["status"], "done")


class U5ActiveCouncilGatesTests(unittest.TestCase):
    def test_drain_queued_inputs_holds_while_council_active_and_stop_end_stop_council(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_u5"
            topic = "e" * 64
            tdir = _make_topic_dir(state, topic, chat)
            _make_active_council(state, topic, council_id="mc-u5-1", status="running", stage="opening")
            queued_inputs.enqueue_item(state, topic, "q1", "等讨论室结束再发的消息")

            ctx = SimpleNamespace(state_dir=state, topic_id=topic, history_path=tdir / "history.jsonl")
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                submission=SimpleNamespace(event_context=lambda base, ev: ctx),
                controls=None,
            )
            runtime = SimpleNamespace(
                jobs=SimpleNamespace(topic_jobs=lambda tid, cid: [], in_topic=lambda tid: False),
                owner_open_id="ou_owner",
                adopted_keys=(),
                log=lambda msg: None,
            )
            env = SimpleNamespace(
                state_dir=state,
                runtime=runtime,
                topics=SimpleNamespace(apps={"codex": app}, default="codex", runtime=runtime),
            )
            ops = web_ops.Ops(env)

            # 1) drain_queued_inputs must hold while council is active
            drained = ops.drain_queued_inputs(state, chat)
            self.assertEqual(drained, [])
            self.assertEqual(len(queued_inputs.list_items(state, topic)), 1)

            # 2) binding.busy_reason must reject switch while council is active
            reason = binding.busy_reason(env.topics, ctx, chat)
            self.assertIn("多模型讨论", reason)

            # 3) Ops.stop must stop the active council instead of raising ValueError
            with mock.patch.object(ops, "topic", return_value=(app, {"harness_id": "codex", "chat_id": chat})):
                msg = ops.stop(state, chat, {"topic_key": topic, "op_id": "op-stop-1"}, {})
            self.assertIn("已停止 1 场多模型讨论", msg)
            self.assertFalse(core_council.topic_council_active(state, topic))
            self.assertEqual(core_council.load_council(state, topic, "mc-u5-1")["status"], "stopped")

            # 4) Ops.end must also stop an active council
            _make_active_council(state, topic, council_id="mc-u5-2", status="awaiting_owner", stage="awaiting_owner")
            self.assertTrue(core_council.topic_council_active(state, topic))
            with mock.patch.object(ops, "topic", return_value=(app, {"harness_id": "codex", "chat_id": chat})):
                end_msg = ops.end(state, chat, {"topic_key": topic, "op_id": "op-end-1"}, {})
            self.assertIn("停了多模型讨论", end_msg)
            self.assertFalse(core_council.topic_council_active(state, topic))

    def test_detached_after_job_starts_council_before_project_thread_end_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_proj"
            topic = "f" * 64
            _make_topic_dir(state, topic, chat)

            job_rec = {
                "key": "om_m1-1",
                "job_id": 1,
                "message_id": "om_m1",
                "topic_id": topic,
                "chat_id": chat,
                "status": "done",
            }
            job = SimpleNamespace(job_id=1, message_id="om_m1", topic_id=topic, chat_id=chat)
            ctx = SimpleNamespace(state_dir=state)

            call_order: list[str] = []

            def fake_council_after(gw, j, c):
                call_order.append("council_after")
                _make_active_council(state, topic, council_id="mc-cp-1", status="running", stage="framing")

            receipts: list[tuple] = []

            def fake_end_receipt(*args, **kwargs):
                receipts.append((args, kwargs))
                return {}

            gateway = SimpleNamespace(
                runtime=SimpleNamespace(in_runner=False, log=lambda m: None),
                collab=None,
                council_after=fake_council_after,
            )
            app = SimpleNamespace(messenger=None)

            with (
                mock.patch.object(detached.knowledge_collect, "collect"),
                mock.patch.object(detached.memory_collect, "collect"),
                mock.patch.object(detached.owner_send, "collect"),
                mock.patch.object(detached.butler_asks, "collect"),
                mock.patch.object(detached.butler_asks, "answered"),
                mock.patch.object(detached.butler_relay, "after_runner"),
                mock.patch.object(projects, "enabled", return_value=True),
                mock.patch.object(projects, "topic_project", return_value=SimpleNamespace(id="p1", role=projects.MEMBER)),
                mock.patch.object(project_loop, "find_job_record", return_value=job_rec),
                mock.patch.object(project_loop, "count_tokens", return_value=True),
                mock.patch.object(project_loop, "end_receipt", side_effect=fake_end_receipt),
                mock.patch.object(project_loop.project_context, "turn_to_library"),
            ):
                detached.after_job(gateway, app, job, ctx)

            self.assertEqual(call_order, ["council_after"])
            self.assertEqual(receipts, [], "project thread_end receipt must be held when council self-starts")

    def test_member_council_stopped_before_synthesis_emits_exactly_one_thread_end_receipt(self):
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_proj_stop"
            lead_topic = "1" * 64
            member_topic = "2" * 64
            _make_topic_dir(state, lead_topic, chat, title="专项负责人")
            _make_topic_dir(state, member_topic, chat, title="成员话题")

            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                pid = "projstop01"
                projects.create(
                    state,
                    {
                        "id": pid,
                        "name": "测试专项",
                        "chat_id": chat,
                        "lead_topic_id": lead_topic,
                        "lead_root_id": "om_lead_root",
                        "goal": "测试讨论室中途停止补发回执",
                        "status": projects.ACTIVE,
                        "threads": [member_topic],
                    },
                )
                tpath = state / "topics" / member_topic / "topic.json"
                tdata = read_json(tpath)
                tdata["project"] = projects.project_field(pid, projects.MEMBER)
                write_json(tpath, tdata, ensure_ascii=False)

                upsert_job_record(
                    state,
                    "om_mem_1",
                    job_id=11,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id="om_mem_1",
                    status="done",
                    reply_summary="已发起讨论室",
                )
                _make_active_council(state, member_topic, council_id="mc-stop-receipt", status="running", stage="opening")

                job = SimpleNamespace(job_id=11, message_id="om_mem_1", topic_id=member_topic, chat_id=chat)
                # 1) Member job ends while council is active: held in council_held, 0 thread_end receipts yet
                project_loop.after_runner(lambda m: None, state, job)
                ends_before = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends_before), 0)
                self.assertEqual(len(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD) or ()), 1)

                # 2) Stop council before synthesis: immediately emits exactly 1 thread_end receipt
                app_council.stop_council(state, member_topic, "mc-stop-receipt")
                ends_after = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends_after), 1)
                self.assertEqual(ends_after[0]["thread"], member_topic)
                self.assertFalse(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD))

                # 3) Repeated after_runner / release calls remain strictly idempotent (still 1 receipt)
                project_loop.after_runner(lambda m: None, state, job)
                project_loop.release_council_ends(state, topic_id=member_topic)
                ends_repeat = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends_repeat), 1)

    def test_member_council_with_synthesis_job_does_not_duplicate_thread_end_receipt(self):
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_proj_synth"
            lead_topic = "3" * 64
            member_topic = "4" * 64
            _make_topic_dir(state, lead_topic, chat, title="专项负责人")
            _make_topic_dir(state, member_topic, chat, title="成员话题汇总")

            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                pid = "projsynth01"
                projects.create(
                    state,
                    {
                        "id": pid,
                        "name": "汇总专项",
                        "chat_id": chat,
                        "lead_topic_id": lead_topic,
                        "lead_root_id": "om_lead_root_2",
                        "goal": "验证正常汇总不重复发回执",
                        "status": projects.ACTIVE,
                        "threads": [member_topic],
                    },
                )
                tpath = state / "topics" / member_topic / "topic.json"
                tdata = read_json(tpath)
                tdata["project"] = projects.project_field(pid, projects.MEMBER)
                write_json(tpath, tdata, ensure_ascii=False)

                upsert_job_record(
                    state,
                    "om_mem_2",
                    job_id=21,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id="om_mem_2",
                    status="done",
                    reply_summary="发起讨论室",
                )
                rec = _make_active_council(state, member_topic, council_id="mc-synth-ok", status="running", stage="debate")
                job1 = SimpleNamespace(job_id=21, message_id="om_mem_2", topic_id=member_topic, chat_id=chat)
                project_loop.after_runner(lambda m: None, state, job1)
                self.assertEqual(len([r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]), 0)

                # Council transitions to synthesis and completes with synth_job_id=22
                synth_mid = "council-synth-mc-synth-ok"
                upsert_job_record(
                    state,
                    synth_mid,
                    job_id=22,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id=synth_mid,
                    status="done",
                    reply_summary="最终汇总定稿",
                    turn_source=turn_source.make(
                        turn_source.COUNCIL_SYNTH,
                        asserted_by=turn_source.PARTY_BRIDGE,
                        origin={"topic": member_topic, "chat": chat},
                    ),
                )
                rec["synth_job_id"] = "22"
                rec["status"] = "done"
                rec["stage"] = "done"
                core_council.save_council(state, member_topic, rec)

                # Releasing council_held sees synth_job_id=22 and does NOT emit stale receipt for job #21
                emitted = project_loop.release_council_ends(state, topic_id=member_topic)
                self.assertEqual(emitted, 0)
                self.assertFalse(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD))

                # Synthesis job #22's own after_runner emits the single authoritative thread_end receipt
                job2 = SimpleNamespace(job_id=22, message_id=synth_mid, topic_id=member_topic, chat_id=chat)
                project_loop.after_runner(lambda m: None, state, job2)
                ends = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends), 1)
                self.assertIn("#22", ends[0]["text"])

    def test_consecutive_councils_same_topic_binds_council_id_and_does_not_swallow_second_receipt(self):
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_proj_consec"
            lead_topic = "5" * 64
            member_topic = "6" * 64
            _make_topic_dir(state, lead_topic, chat, title="专项负责人")
            _make_topic_dir(state, member_topic, chat, title="连续两场讨论")

            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                pid = "projconsec01"
                projects.create(
                    state,
                    {
                        "id": pid,
                        "name": "连续讨论专项",
                        "chat_id": chat,
                        "lead_topic_id": lead_topic,
                        "lead_root_id": "om_lead_root_3",
                        "goal": "验证同话题连续两场讨论室互不干扰回执",
                        "status": projects.ACTIVE,
                        "threads": [member_topic],
                    },
                )
                tpath = state / "topics" / member_topic / "topic.json"
                tdata = read_json(tpath)
                tdata["project"] = projects.project_field(pid, projects.MEMBER)
                write_json(tpath, tdata, ensure_ascii=False)

                # 1) First council finished moments ago with a real synthesis job #31
                synth_mid_1 = "council-synth-mc-first-1"
                upsert_job_record(
                    state,
                    synth_mid_1,
                    job_id=31,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id=synth_mid_1,
                    status="done",
                    reply_summary="第一场汇总完成",
                )
                c1 = _make_active_council(state, member_topic, council_id="mc-first-1", status="done", stage="done")
                c1["synth_job_id"] = "31"
                core_council.save_council(state, member_topic, c1)

                # 2) Immediately start a second council on the same topic from job #32
                upsert_job_record(
                    state,
                    "om_mem_32",
                    job_id=32,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id="om_mem_32",
                    status="done",
                    reply_summary="开启第二场讨论",
                )
                _make_active_council(state, member_topic, council_id="mc-second-2", status="running", stage="opening")

                job32 = SimpleNamespace(job_id=32, message_id="om_mem_32", topic_id=member_topic, chat_id=chat)
                project_loop.after_runner(lambda m: None, state, job32)
                held = projects.read_record(state, pid).get(project_loop.COUNCIL_HELD) or []
                self.assertEqual(len(held), 1)
                self.assertEqual(held[0].get("council_id"), "mc-second-2")

                # 3) Stop the second council before synthesis: must NOT be swallowed by first council's synth_job_id=31
                app_council.stop_council(state, member_topic, "mc-second-2")
                ends = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends), 1)
                self.assertIn("#32", ends[0]["text"])
                self.assertFalse(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD))


class T236CouncilResolveAndUnifiedWaitingTests(unittest.TestCase):
    def _setup_project_topic(self, state: Path, chat: str, pid: str, lead_topic: str, member_topic: str) -> None:
        _make_topic_dir(state, lead_topic, chat, title="专项负责人")
        _make_topic_dir(state, member_topic, chat, title="T236台账归因")
        projects.create(
            state,
            {
                "id": pid,
                "name": "测试专项",
                "chat_id": chat,
                "lead_topic_id": lead_topic,
                "lead_root_id": "om_lead_root_t236",
                "goal": "验证讨论室显式收口与计数统一",
                "status": projects.ACTIVE,
                "threads": [member_topic],
            },
        )
        tpath = state / "topics" / member_topic / "topic.json"
        tdata = read_json(tpath)
        tdata["project"] = projects.project_field(pid, projects.MEMBER)
        write_json(tpath, tdata, ensure_ascii=False)

    def _run_after_job(
        self,
        state: Path,
        chat: str,
        topic: str,
        job_id: int,
        message_id: str,
        checkpoint: dict,
        *,
        status: str = "done",
        source: dict | None = None,
        user_text: str = "例行任务",
        final_text: str = "已定案",
        authorized_resolve_councils: list[str] | None = None,
    ) -> None:
        from covey.core.jobs import upsert_job_record

        cp_path = state / "checkpoints" / f"{message_id}.json"
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(cp_path, checkpoint, ensure_ascii=False)
        fields = {
            "job_id": job_id,
            "topic_id": topic,
            "chat_id": chat,
            "message_id": message_id,
            "status": status,
            "checkpoint_path": str(cp_path),
            "user_text": user_text,
            "final_text": final_text,
            "reply_summary": final_text,
        }
        if source is not None:
            fields["turn_source"] = source
        if authorized_resolve_councils is not None:
            fields["authorized_resolve_councils"] = list(authorized_resolve_councils)
        upsert_job_record(state, message_id, **fields)
        job = SimpleNamespace(
            job_id=job_id,
            message_id=message_id,
            topic_id=topic,
            chat_id=chat,
            user_text=user_text,
            prompt_text=user_text,
        )
        ctx = SimpleNamespace(state_dir=state, topic_id=topic)
        touched: list[str] = []
        gateway = SimpleNamespace(
            runtime=SimpleNamespace(in_runner=False, log=lambda m: None),
            butler_env=SimpleNamespace(web_touch=lambda tid: touched.append(tid)),
            topics=SimpleNamespace(apps={}, default="codex"),
            collab=None,
            council_after=lambda gw, j, c: app_council.after_runner(gw, j, c),
        )
        app = SimpleNamespace(messenger=None)
        with (
            mock.patch.object(detached.knowledge_collect, "collect"),
            mock.patch.object(detached.memory_collect, "collect"),
            mock.patch.object(detached.owner_send, "collect"),
            mock.patch.object(detached.butler_asks, "collect"),
            mock.patch.object(detached.butler_asks, "answered"),
            mock.patch.object(detached.butler_relay, "after_runner"),
            mock.patch.object(project_loop.project_context, "turn_to_library"),
        ):
            detached.after_job(gateway, app, job, ctx)

    def test_authorized_explicit_resolve_unifies_topic_project_board_and_is_idempotent(self):
        from covey.app import prompts
        from covey.app.runs import Runs
        from covey.core import board_read
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_t236_ok"
            lead_topic = "a1" * 32
            member_topic = "b2" * 32
            pid = "projt236ok"
            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                self._setup_project_topic(state, chat, pid, lead_topic, member_topic)
                c_ok = _make_active_council(
                    state,
                    member_topic,
                    council_id="mc-cp-t236-ok",
                    status="awaiting_owner",
                    stage="awaiting_owner",
                )
                c_ok["decide_policy"] = "on_consensus"
                c_ok["owner_only_decision"] = False
                core_council.save_council(state, member_topic, c_ok)
                now = 1_800_000_000.0

                # 0) Real prompt check: both fresh (resumed=False) and resumed (resumed=True) prompts carry resolved_councils protocol
                for resumed in (False, True):
                    fake_runs = SimpleNamespace(
                        lead_turn=lambda *a: False,
                        slim=lambda *a: False,
                        _used=lambda *a: (False, False, False),
                    )
                    rules = Runs.checkpoint_rules(fake_runs, SimpleNamespace(options={}), SimpleNamespace(), resumed=resumed)
                    built = prompts.bridge_rules(
                        backend_name="Codex",
                        workspace_name="covey",
                        workdir=state,
                        checkpoint=rules,
                    )
                    self.assertIn("resolved_councils", built)

                # Real turn note check: authorized turn receives exact council_id in prompt & persists authorized_resolve_councils
                auth_user_text = "请核查多模型讨论室状态并完成终裁定案落盘，明确下一步边界。"
                upsert_job_record(
                    state,
                    "main-7452",
                    job_id=7452,
                    topic_id=member_topic,
                    chat_id=chat,
                    message_id="main-7452",
                    status="running",
                    user_text=auth_user_text,
                )
                runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)
                turn_note = Runs._council_resolve_note(
                    runs_stub,
                    SimpleNamespace(state_dir=state, topic_id=member_topic, options={}),
                    SimpleNamespace(
                        topic_id=member_topic,
                        message_id="main-7452",
                        user_text=auth_user_text,
                        prompt_text=auth_user_text,
                    ),
                )
                self.assertIn("mc-cp-t236-ok", turn_note)
                self.assertIn("resolved_councils", turn_note)
                self.assertEqual(read_json(state / "jobs" / "main-7452.json").get("authorized_resolve_councils"), ["mc-cp-t236-ok"])

                # Before resolve: topic, project, and board_read.waits all count 1 waiting
                waits_before = board_read.waits(state, chat, now)
                self.assertEqual(waits_before.count(), 1)
                self.assertEqual(waits_before.all[0].kind, "council")
                self.assertEqual(waits_before.all[0].topic, member_topic)

                collector = web_collect.Collector(
                    SimpleNamespace(state_dir=state, topics=SimpleNamespace(apps={}, default="codex"))
                )
                collector.look_inputs(state, chat)
                items_before = collector.topic_items(state, chat, member_topic, [], now=now)
                t_before = next(it for it in items_before if it.get("type") == "topic" and it.get("key") == member_topic)
                self.assertEqual(t_before["data"]["state"], "等你")
                self.assertEqual(t_before["data"]["tone"], "waiting")
                p_word_before, _ = collector.project_state(projects.read_record(state, pid), [lead_topic, member_topic], state=state)
                self.assertEqual(p_word_before, "等你")

                # Real entrypoint: authorized done turn explicitly resolves by council_id
                cp = {
                    "phase": "讨论室终裁定案已完成",
                    "requires_user": False,
                    "resolved_councils": ["mc-cp-t236-ok"],
                }
                self._run_after_job(
                    state,
                    chat,
                    member_topic,
                    7452,
                    "main-7452",
                    cp,
                    user_text=auth_user_text,
                    authorized_resolve_councils=["mc-cp-t236-ok"],
                )

                rec = core_council.load_council(state, member_topic, "mc-cp-t236-ok")
                self.assertEqual(rec["status"], "done")
                self.assertEqual(rec["stage"], "done")
                self.assertEqual(rec.get("resolved_by_job_id"), "7452")
                self.assertTrue(rec.get("ended_at"))

                # After resolve: topic, project, and board_read.waits all return to 0 waiting
                self.assertEqual(board_read.waits(state, chat, now).count(), 0)
                records = [read_json(state / "jobs" / "main-7452.json")]
                collector2 = web_collect.Collector(
                    SimpleNamespace(state_dir=state, topics=SimpleNamespace(apps={}, default="codex"))
                )
                collector2.look_inputs(state, chat)
                items_after = collector2.topic_items(state, chat, member_topic, records, now=now)
                t_after = next(it for it in items_after if it.get("type") == "topic" and it.get("key") == member_topic)
                self.assertEqual(t_after["data"]["state"], "做完")
                self.assertEqual(t_after["data"]["tone"], "done")
                p_word_after, _ = collector2.project_state(projects.read_record(state, pid), [lead_topic, member_topic], state=state)
                self.assertEqual(p_word_after, "在做")

                # Exactly 1 thread_end receipt, 0 council_held; repeated resolve & after_job stay strictly idempotent
                ends_1 = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends_1), 1)
                self.assertFalse(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD))

                repeat_msg = app_council.resolve_council(state, member_topic, "mc-cp-t236-ok", resolved_by_job_id="7452")
                self.assertIn("已经结束", repeat_msg)
                self._run_after_job(
                    state,
                    chat,
                    member_topic,
                    7452,
                    "main-7452",
                    cp,
                    user_text=auth_user_text,
                    authorized_resolve_councils=["mc-cp-t236-ok"],
                )
                ends_2 = [r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]
                self.assertEqual(len(ends_2), 1)

    def test_counterexamples_keep_awaiting_owner_and_do_not_hold_unrelated_receipts(self):
        from covey.app.runs import Runs
        from covey.core import board_read

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_t236_ce"
            lead_topic = "c3" * 32
            member_topic = "d4" * 32
            other_topic = "e5" * 32
            pid = "projt236ce"
            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                self._setup_project_topic(state, chat, pid, lead_topic, member_topic)
                _make_topic_dir(state, other_topic, chat, title="其他话题")
                _make_active_council(
                    state,
                    member_topic,
                    council_id="mc-cp-keep-1",
                    status="awaiting_owner",
                    stage="awaiting_owner",
                )
                now = 1_800_000_000.0

                # 1) Unrelated done turn (like #7463): EVEN IF model puts exact council_id into resolved_councils, system denies!
                unrelated_text = "T230（#7461）已完结 c22 54 侧 Prefix-Replay 快筛，请做独立 0-diff 复核。"
                runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)
                self.assertEqual(
                    Runs._council_resolve_note(
                        runs_stub,
                        SimpleNamespace(state_dir=state, topic_id=member_topic, options={}),
                        SimpleNamespace(topic_id=member_topic, message_id="main-7463", user_text=unrelated_text, prompt_text=unrelated_text),
                    ),
                    "",
                )
                self._run_after_job(
                    state, chat, member_topic, 7463, "main-7463",
                    {"phase": "c22 复核完成", "requires_user": False, "resolved_councils": ["mc-cp-keep-1"]},
                    user_text=unrelated_text,
                    final_text="c22 止损复核完成",
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-keep-1")["status"], "awaiting_owner")
                self.assertEqual(board_read.waits(state, chat, now).count(), 1)
                self.assertFalse(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD))
                self.assertEqual(len([r for r in project_loop.receipts(state, pid) if r.get("kind") == "thread_end"]), 1)

                # 2) Reference-only reminder mentioning council_id: keeps awaiting_owner
                self._run_after_job(
                    state, chat, member_topic, 8002, "main-8002",
                    {"phase": "提醒：mc-cp-keep-1 仍在等你拍板", "requires_user": False, "resolved_councils": ["mc-cp-keep-1"]},
                    user_text="提醒主人讨论室 mc-cp-keep-1 仍在等你拍板，不要关。",
                    final_text="讨论室 mc-cp-keep-1 仍等待主人确认路线。",
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-keep-1")["status"], "awaiting_owner")

                # 3) Turn still requiring owner decision (requires_user=True) even if authorized: keeps awaiting_owner
                self._run_after_job(
                    state, chat, member_topic, 8003, "main-8003",
                    {"phase": "请主人拍板", "requires_user": True, "resolved_councils": ["mc-cp-keep-1"]},
                    user_text="请核查讨论室 mc-cp-keep-1 状态并完成终裁定案",
                    authorized_resolve_councils=["mc-cp-keep-1"],
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-keep-1")["status"], "awaiting_owner")

                # 4) Unauthorized read-only consult turn with resolved_councils: keeps awaiting_owner
                self._run_after_job(
                    state, chat, member_topic, 8004, "ask-8004",
                    {"phase": "只读咨询完成", "requires_user": False, "resolved_councils": ["mc-cp-keep-1"]},
                    user_text="请核查讨论室 mc-cp-keep-1 状态并完成终裁定案",
                    source=turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_BRIDGE, origin={"topic": member_topic}),
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-keep-1")["status"], "awaiting_owner")

                # 5) Cross-topic resolved_councils targeting another topic's council_id: keeps awaiting_owner
                self._run_after_job(
                    state, chat, other_topic, 8005, "main-8005",
                    {"phase": "其他话题完成", "requires_user": False, "resolved_councils": ["mc-cp-keep-1"]},
                    user_text="请完成讨论室 mc-cp-keep-1 终裁定案",
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-keep-1")["status"], "awaiting_owner")

                # 6) Owner-only decision council (owner_only_decision=True or decide_policy='never'): NEVER closed by model turn
                owner_rec = _make_active_council(
                    state, member_topic, council_id="mc-cp-owner-only", status="awaiting_owner", stage="awaiting_owner"
                )
                owner_rec["owner_only_decision"] = True
                core_council.save_council(state, member_topic, owner_rec)
                self.assertEqual(
                    core_council.authorized_resolve_councils_for_turn(
                        state,
                        member_topic,
                        user_text="请完成讨论室 mc-cp-owner-only 终裁定案收口",
                    ),
                    [],
                )
                self._run_after_job(
                    state, chat, member_topic, 8007, "main-8007",
                    {"phase": "尝试收口主人专决", "requires_user": False, "resolved_councils": ["mc-cp-owner-only"]},
                    user_text="请完成讨论室 mc-cp-owner-only 终裁定案收口",
                    authorized_resolve_councils=["mc-cp-owner-only"],
                )
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-owner-only")["status"], "awaiting_owner")

                # 7) Running council refuses resolve_council
                _make_active_council(state, member_topic, council_id="mc-cp-run-1", status="running", stage="debate")
                msg_run = app_council.resolve_council(state, member_topic, "mc-cp-run-1", resolved_by_job_id="8006")
                self.assertIn("仍在进行中", msg_run)
                self.assertEqual(core_council.load_council(state, member_topic, "mc-cp-run-1")["status"], "running")

    def test_t159_repro_startup_reconcile_disposition_and_unhandled_preserved(self):
        """Reproduces T159 #7526: startup reconcile while awaiting_owner never wakes lead; item-by-item disposition
        records evidence for handled receipts without replay, emits unhandled receipts once, and stays idempotent."""
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_t159_reconcile"
            lead_topic = "7a" * 32
            member_topic = "8b" * 32
            pid = "projt159rec"
            cid = "mc-cp-901a42bba571c107"
            with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}, clear=False):
                self._setup_project_topic(state, chat, pid, lead_topic, member_topic)
                _make_active_council(state, member_topic, council_id=cid, status="awaiting_owner", stage="awaiting_owner")

                held_entries = []
                for jid, key in (
                    (7445, "main-7445"),
                    (7452, "main-7452"),
                    (7463, "main-7463"),
                    (7467, "web-7467"),
                    (7509, "main-7509"),
                    (7599, "main-7599-unhandled"),
                ):
                    upsert_job_record(
                        state,
                        key,
                        job_id=jid,
                        topic_id=member_topic,
                        chat_id=chat,
                        message_id=key,
                        status="done",
                        reply_summary=f"任务 #{jid} 完成",
                    )
                    held_entries.append({"key": key, "topic": member_topic, "council_id": cid, "at": 1_800_000_000.0 + jid})
                projects.update(state, pid, lambda d: d.__setitem__(project_loop.COUNCIL_HELD, list(held_entries)))

                # 1) Startup reconcile BEFORE single-council close: awaiting_owner must NOT release any held receipts!
                self.assertEqual(project_loop.release_council_ends(state, project_id=pid), 0)
                self.assertEqual(len(project_loop.unread(state, pid)), 0)
                self.assertEqual(len(projects.read_record(state, pid).get(project_loop.COUNCIL_HELD) or ()), 6)

                # 2) Item-by-item disposition: 5 verified handled (skip with evidence), 1 unhandled (emit once)
                handled_map = {
                    "main-7445": "已由 #7452 终裁定案覆盖",
                    "main-7452": "负责人已推进 c22 (#7463)",
                    "main-7463": "主人已于 #7467 拍板路线 1",
                    "web-7467": "负责人已推进 033636b (#7509)",
                    "main-7509": "负责人 lead #7514 已核验 033636b 报告并转向 Harbor 外挂",
                }
                disp = project_loop.dispose_council_held(
                    state,
                    pid,
                    topic_id=member_topic,
                    council_id=cid,
                    handled_keys=handled_map,
                    emit_keys=["main-7599-unhandled"],
                )
                self.assertEqual(len(disp["skipped"]), 5)
                self.assertEqual(disp["emitted"], ["main-7599-unhandled"])
                self.assertEqual(disp["unclassified"], [])

                # 3) Close council and run reconcile repeatedly: 0 extra releases, only the 1 unhandled receipt exists
                res_msg = app_council.resolve_council(
                    state, member_topic, cid, resolved_by_job_id="7452", resolved_by_key="main-7452", release_receipts=False
                )
                self.assertIn("已收口", res_msg)
                self.assertEqual(project_loop.release_council_ends(state, project_id=pid), 0)
                self.assertEqual(project_loop.release_council_ends(state, project_id=pid), 0)

                unread_rows = project_loop.unread(state, pid)
                self.assertEqual(len(unread_rows), 1)
                self.assertIn("#7599", unread_rows[0]["text"])

                # Evidence persisted in project record for all 5 handled + 1 emitted
                disposed_rec = projects.read_record(state, pid).get(project_loop.COUNCIL_HELD_DISPOSED) or []
                self.assertEqual(len(disposed_rec), 6)
                self.assertEqual(sum(1 for x in disposed_rec if x.get("action") == "handled_skip"), 5)

    def test_t159_7531_quoted_citation_and_named_id_never_fallback_or_misauthorize(self):
        """Reproduces T159 #7531: quoted resolution text, proofread/non-exec turns, and explicitly named
        owner-only or unknown council IDs must never authorize or fall back to closing another council."""
        from covey.app.runs import Runs
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_t159_7531"
            topic = "9c" * 32
            _make_topic_dir(state, topic, chat, title="T159-7531授权边界")
            cid_ok = "mc-cp-901a42bba571c107"
            cid_owner = "mc-cp-aaaaaaaaaaaaaaaa"

            c1 = _make_active_council(state, topic, council_id=cid_ok, status="awaiting_owner", stage="awaiting_owner")
            c1["decide_policy"] = "on_consensus"
            c1["owner_only_decision"] = False
            core_council.save_council(state, topic, c1)

            c2 = _make_active_council(state, topic, council_id=cid_owner, status="awaiting_owner", stage="awaiting_owner")
            c2["decide_policy"] = "on_consensus"
            c2["owner_only_decision"] = True
            core_council.save_council(state, topic, c2)

            runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)

            def _try_turn(jid: int, key: str, text: str) -> tuple[str, str]:
                ctx = SimpleNamespace(options={}, state_dir=state, topic_id=topic, device="", chat_id=chat)
                job = SimpleNamespace(
                    topic_id=topic,
                    chat_id=chat,
                    message_id=key,
                    job_id=jid,
                    user_text=text,
                    prompt_text="",
                    checkpoint_path=str(state / "checkpoints" / f"{key}.json"),
                )
                upsert_job_record(state, key, job_id=jid, topic_id=topic, chat_id=chat, message_id=key, status="running", user_text=text)
                note = Runs._council_resolve_note(runs_stub, ctx, job)
                cp = {"requires_user": False}
                import re as _re
                m = _re.search(r'"resolved_councils": (\[.*?\])', note)
                if m:
                    cp["resolved_councils"] = json.loads(m.group(1))
                Path(job.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
                write_json(Path(job.checkpoint_path), cp, ensure_ascii=False)
                upsert_job_record(state, key, status="done", checkpoint_path=job.checkpoint_path)
                app_council.after_runner(SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None)), job, ctx)
                return note, core_council.load_council(state, topic, cid_ok)["status"]

            # 1) Quoted citation + proofread / non-executing instruction must NOT authorize
            n1, s1 = _try_turn(
                9101,
                "main-9101",
                f"只引用原文「请完成讨论室 {cid_ok} 的定案」，仅校对错别字，不执行引文指令。",
            )
            self.assertEqual(n1, "")
            self.assertEqual(s1, "awaiting_owner")

            # 2) Markdown blockquote citation must NOT authorize
            n2, s2 = _try_turn(9102, "main-9102", f"> 请完成讨论室 {cid_ok} 的定案\n\n帮我看一下上面那句有没有错别字。")
            self.assertEqual(n2, "")
            self.assertEqual(s2, "awaiting_owner")

            # 3) Explicitly naming owner-only council must NOT fall back to cid_ok
            n3, s3 = _try_turn(9103, "main-9103", f"请完成讨论室 {cid_owner} 的定案")
            self.assertEqual(n3, "")
            self.assertEqual(s3, "awaiting_owner")
            self.assertEqual(core_council.load_council(state, topic, cid_owner)["status"], "awaiting_owner")

            # 4) Explicitly naming an unknown council ID must NOT fall back to cid_ok
            n4, s4 = _try_turn(9104, "main-9104", "请完成讨论室 mc-cp-notexist9999 的定案")
            self.assertEqual(n4, "")
            self.assertEqual(s4, "awaiting_owner")

            # 5) Ambiguous unnamed instruction when multiple awaiting_owner councils exist must NOT guess
            n5, s5 = _try_turn(9105, "main-9105", "请完成讨论室定案")
            self.assertEqual(n5, "")
            self.assertEqual(s5, "awaiting_owner")

            # 6) Explicit authorization naming cid_ok succeeds cleanly and leaves cid_owner untouched
            n6, s6 = _try_turn(9106, "main-9106", f"请完成讨论室 {cid_ok} 的定案")
            self.assertIn(cid_ok, n6)
            self.assertEqual(s6, "done")
            self.assertEqual(core_council.load_council(state, topic, cid_owner)["status"], "awaiting_owner")

    def test_t159_7536_chinese_quotes_adjacent_ids_and_unnumbered_single_entry(self):
        """Reproduces T159 #7536: unknown IDs inside Chinese quotes or directly adjacent to Chinese characters
        must never fall back to the sole awaiting_owner council; valid IDs in Chinese quotes / adjacent to Chinese
        and explicit unnumbered single-council instructions remain authorized."""
        from covey.app.runs import Runs
        from covey.core.jobs import upsert_job_record
        import re as _re

        cid_ok = "mc-cp-901a42bba571c107"
        cid_unknown = "mc-cp-bbbbbbbbbbbbbbbb"
        cases = [
            # Negative cases: unknown ID in various forms must NEVER fall back to cid_ok
            (f"请完成讨论室「{cid_unknown}」的定案", False, "awaiting_owner"),
            (f"请完成讨论室 “{cid_unknown}” 的定案", False, "awaiting_owner"),
            (f"请完成讨论室{cid_unknown}的定案", False, "awaiting_owner"),
            (f"请完成讨论室 `{cid_unknown}` 的定案", False, "awaiting_owner"),
            # Negative case: ID appears only inside a quoted sentence while outer text says complete council -> raw ID present, no fallback!
            (f"针对引文「参考 {cid_unknown} 的历史意见」，请完成讨论室定案", False, "awaiting_owner"),
            # Positive cases: valid ID inside Chinese quotes or directly adjacent to Chinese characters
            (f"请完成讨论室「{cid_ok}」的定案", True, "done"),
            (f"请完成讨论室 “{cid_ok}” 的定案", True, "done"),
            (f"请完成讨论室{cid_ok}的定案", True, "done"),
            # Positive case: explicit unnumbered directive on unambiguous single awaiting_owner topic
            ("请核查多模型讨论室状态并完成终裁定案落盘", True, "done"),
        ]
        runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)

        for idx, (text, expect_auth, expect_status) in enumerate(cases, start=1):
            with self.subTest(case=idx, text=text), tempfile.TemporaryDirectory() as td:
                state = Path(td)
                chat = "oc_chat_t159_7536"
                topic = f"{idx:02x}" * 32
                _make_topic_dir(state, topic, chat, title="T159-7536回归")
                rec = _make_active_council(state, topic, council_id=cid_ok, status="awaiting_owner", stage="awaiting_owner")
                rec["decide_policy"] = "on_consensus"
                rec["owner_only_decision"] = False
                core_council.save_council(state, topic, rec)

                key = f"main-7536-{idx}"
                ctx = SimpleNamespace(options={}, state_dir=state, topic_id=topic, device="", chat_id=chat)
                job = SimpleNamespace(
                    topic_id=topic,
                    chat_id=chat,
                    message_id=key,
                    job_id=9200 + idx,
                    user_text=text,
                    prompt_text="",
                    checkpoint_path=str(state / "checkpoints" / f"{key}.json"),
                )
                upsert_job_record(
                    state, key, job_id=job.job_id, topic_id=topic, chat_id=chat, message_id=key, status="running", user_text=text
                )
                note = Runs._council_resolve_note(runs_stub, ctx, job)
                m = _re.search(r'"resolved_councils": (\[.*?\])', note)
                cp = {"requires_user": False}
                if m:
                    cp["resolved_councils"] = json.loads(m.group(1))
                Path(job.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
                write_json(Path(job.checkpoint_path), cp, ensure_ascii=False)
                upsert_job_record(state, key, status="done", checkpoint_path=job.checkpoint_path)
                app_council.after_runner(SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None)), job, ctx)

                if expect_auth:
                    self.assertIn(cid_ok, note)
                else:
                    self.assertEqual(note, "")
                self.assertEqual(core_council.load_council(state, topic, cid_ok)["status"], expect_status)

    def test_t159_7540_requires_explicit_delegation_and_rejects_inspection_negation_deferral_conflict(self):
        """Reproduces T159 #7540: co-occurrence of council ID and '定案' is insufficient; inspection, negation,
        deferral, awaiting owner confirmation, questions, and conflicting instructions must neither authorize
        nor allow after_runner to close even if the checkpoint forcibly fills the exact council ID."""
        from covey.app.runs import Runs
        from covey.core.jobs import find_job_record, upsert_job_record

        cid_ok = "mc-cp-901a42bba571c107"
        cases = [
            # Positive cases: explicit delegation
            (f"请完成讨论室「{cid_ok}」的定案", True, "done"),
            (f"讨论室 {cid_ok} 请直接定案收口", True, "done"),
            # Negative cases: inspection / negation / deferral / wait-owner / question / conflict / co-occurrence
            (f"请查看讨论室 {cid_ok}，不要定案，等我确认。", False, "awaiting_owner"),
            (f"讨论室 {cid_ok} 暂不定案，等我拍板。", False, "awaiting_owner"),
            (f"看看讨论室 {cid_ok} 的定案进展", False, "awaiting_owner"),
            (f"讨论室 {cid_ok} 的定案文档放哪了", False, "awaiting_owner"),
            (f"讨论室 {cid_ok} 是否可以定案？", False, "awaiting_owner"),
            (f"请完成讨论室 {cid_ok} 的定案，先暂缓等我确认。", False, "awaiting_owner"),
        ]
        runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)

        for idx, (text, expect_auth, expect_status) in enumerate(cases, start=1):
            with self.subTest(case=idx, text=text), tempfile.TemporaryDirectory() as td:
                state = Path(td)
                chat = "oc_chat_t159_7540"
                topic = f"a{idx:01x}" * 32
                _make_topic_dir(state, topic, chat, title="T159-7540委托校验")
                rec = _make_active_council(state, topic, council_id=cid_ok, status="awaiting_owner", stage="awaiting_owner")
                rec["decide_policy"] = "on_consensus"
                rec["owner_only_decision"] = False
                core_council.save_council(state, topic, rec)

                key = f"main-7540-{idx}"
                ctx = SimpleNamespace(options={}, state_dir=state, topic_id=topic, device="", chat_id=chat)
                job = SimpleNamespace(
                    topic_id=topic,
                    chat_id=chat,
                    message_id=key,
                    job_id=9300 + idx,
                    user_text=text,
                    prompt_text="",
                    checkpoint_path=str(state / "checkpoints" / f"{key}.json"),
                )
                upsert_job_record(
                    state, key, job_id=job.job_id, topic_id=topic, chat_id=chat, message_id=key, status="running", user_text=text
                )
                note = Runs._council_resolve_note(runs_stub, ctx, job)
                saved_auth = (find_job_record(state, key) or {}).get("authorized_resolve_councils")
                if expect_auth:
                    self.assertIn(cid_ok, note)
                    self.assertEqual(saved_auth, [cid_ok])
                else:
                    self.assertEqual(note, "")
                    self.assertIsNone(saved_auth)

                # Even if the model forcibly writes the exact cid_ok into checkpoint resolved_councils,
                # after_runner MUST still reject closure when unauthorized.
                cp = {"requires_user": False, "resolved_councils": [cid_ok]}
                Path(job.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
                write_json(Path(job.checkpoint_path), cp, ensure_ascii=False)
                upsert_job_record(state, key, status="done", checkpoint_path=job.checkpoint_path)
                app_council.after_runner(SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None)), job, ctx)
                self.assertEqual(core_council.load_council(state, topic, cid_ok)["status"], expect_status)

    def test_t159_7545_clause_scoped_delegation_and_owner_reservation_precedence(self):
        """Reproduces T159 #7545: each authorized council ID must come strictly from the same delegating clause;
        owner reservation or conflict takes precedence over delegation; covers both-exist, A-missing, swapped order,
        same-council conflict, ambiguous global hold, neutral cross-clause mention, and #7452 positive delegation."""
        from covey.app.runs import Runs
        from covey.core.jobs import find_job_record, upsert_job_record

        cid_a = "mc-cp-1111222233334444"
        cid_b = "mc-cp-901a42bba571c107"
        cid_missing = "mc-cp-deadbeef00001111"
        runs_stub = SimpleNamespace(lead_turn=lambda *a: False, slim=lambda *a: False)

        # (name, existing_cids, user_text, forced_cp_ids, expected_auth, expected_statuses)
        scenarios = [
            (
                "both_exist_delegate_a_reserve_b",
                [cid_a, cid_b],
                f"请完成讨论室 {cid_a} 的定案。讨论室 {cid_b} 我自己拍板。",
                [cid_a, cid_b],
                [cid_a],
                {cid_a: "done", cid_b: "awaiting_owner"},
            ),
            (
                "both_exist_swapped_order",
                [cid_a, cid_b],
                f"讨论室 {cid_b} 我自己拍板。请完成讨论室 {cid_a} 的定案。",
                [cid_a, cid_b],
                [cid_a],
                {cid_a: "done", cid_b: "awaiting_owner"},
            ),
            (
                "both_exist_comma_separated",
                [cid_a, cid_b],
                f"请完成讨论室 {cid_a} 的定案，讨论室 {cid_b} 留给我拍板。",
                [cid_a, cid_b],
                [cid_a],
                {cid_a: "done", cid_b: "awaiting_owner"},
            ),
            (
                "a_missing_reserve_b_t159_exact",
                [cid_b],
                f"请完成讨论室 {cid_a} 的定案。讨论室 {cid_b} 我自己拍板。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "a_missing_reserve_b_swapped",
                [cid_b],
                f"讨论室 {cid_b} 我自己拍板。请完成讨论室 {cid_a} 的定案。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "a_missing_neutral_mention_b",
                [cid_b],
                f"请完成讨论室 {cid_missing} 的定案。讨论室 {cid_b} 稍后再看。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "same_council_conflict_delegate_then_reserve",
                [cid_b],
                f"请完成讨论室 {cid_b} 的定案。讨论室 {cid_b} 我自己拍板。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "same_council_conflict_reserve_then_delegate",
                [cid_b],
                f"讨论室 {cid_b} 我自己拍板。请完成讨论室 {cid_b} 的定案。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "global_unnumbered_owner_reservation_blocks_all",
                [cid_a, cid_b],
                f"请完成讨论室 {cid_a} 的定案。我自己拍板。",
                [cid_a, cid_b],
                None,
                {cid_a: "awaiting_owner", cid_b: "awaiting_owner"},
            ),
            (
                "raw_id_present_no_fallback_when_delegating_clause_unnumbered",
                [cid_b],
                f"讨论室 {cid_missing} 已记录。请完成讨论室定案。",
                [cid_b],
                None,
                {cid_b: "awaiting_owner"},
            ),
            (
                "7452_style_explicit_unnumbered_single_delegation_preserved",
                [cid_b],
                "你 04:14 拉起的讨论室可能受中间服务重启影响，请核查其状态并完成终裁定案落盘。",
                [cid_b],
                [cid_b],
                {cid_b: "done"},
            ),
        ]

        for idx, (name, existing_cids, text, forced_cp_ids, expected_auth, expected_statuses) in enumerate(scenarios, start=1):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as td:
                state = Path(td)
                chat = "oc_chat_t159_7545"
                topic = f"b{idx:01x}" * 32
                _make_topic_dir(state, topic, chat, title=f"T159-7545-{name}")
                for cid in existing_cids:
                    rec = _make_active_council(state, topic, council_id=cid, status="awaiting_owner", stage="awaiting_owner")
                    rec["decide_policy"] = "on_consensus"
                    rec["owner_only_decision"] = False
                    core_council.save_council(state, topic, rec)

                key = f"main-7545-{idx}"
                ctx = SimpleNamespace(options={}, state_dir=state, topic_id=topic, device="", chat_id=chat)
                job = SimpleNamespace(
                    topic_id=topic,
                    chat_id=chat,
                    message_id=key,
                    job_id=9400 + idx,
                    user_text=text,
                    prompt_text="",
                    checkpoint_path=str(state / "checkpoints" / f"{key}.json"),
                )
                upsert_job_record(
                    state, key, job_id=job.job_id, topic_id=topic, chat_id=chat, message_id=key, status="running", user_text=text
                )
                note = Runs._council_resolve_note(runs_stub, ctx, job)
                saved_auth = (find_job_record(state, key) or {}).get("authorized_resolve_councils")
                self.assertEqual(saved_auth, expected_auth)
                if expected_auth:
                    for cid in expected_auth:
                        self.assertIn(cid, note)
                    for cid in existing_cids:
                        if cid not in expected_auth:
                            self.assertNotIn(cid, note)
                else:
                    self.assertEqual(note, "")

                # Even when checkpoint forcibly lists unauthorized/wrong IDs, after_runner only closes authorized ones.
                cp = {"requires_user": False, "resolved_councils": list(forced_cp_ids)}
                Path(job.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
                write_json(Path(job.checkpoint_path), cp, ensure_ascii=False)
                upsert_job_record(state, key, status="done", checkpoint_path=job.checkpoint_path)
                app_council.after_runner(SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None)), job, ctx)
                for cid, want_status in expected_statuses.items():
                    self.assertEqual(core_council.load_council(state, topic, cid)["status"], want_status)

    def test_awaiting_owner_does_not_block_binding_switch_while_running_still_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            chat = "oc_chat_switch_await"
            topic = "f6" * 32
            _make_topic_dir(state, topic, chat)
            _make_active_council(state, topic, council_id="mc-await-sw", status="awaiting_owner", stage="awaiting_owner")
            ctx = SimpleNamespace(state_dir=state, topic_id=topic, history_path=state / "topics" / topic / "history.jsonl")
            topics_obj = SimpleNamespace(
                apps={},
                runtime=SimpleNamespace(jobs=SimpleNamespace(in_topic=lambda tid: False)),
            )
            self.assertEqual(binding.busy_reason(topics_obj, ctx, chat), "")
            _make_active_council(state, topic, council_id="mc-run-sw", status="running", stage="opening")
            self.assertIn("多模型讨论", binding.busy_reason(topics_obj, ctx, chat))


if __name__ == "__main__":
    unittest.main()
