"""T192 讨论室机制优化回归测试：P0（自起契约/统一健康选模/防静默/去重气泡）、P1（PRESETS/管家直通）、P2（单轨 track_judge 动态收敛与三态收口）。"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import butler_handoff, butler_topics, model_council as app_mc, prompts, track_judge
from covey.core.attachments import ListedAttachment, parse_attachment_block
from covey.core import butler_tool_specs, checkpoint as core_cp, model_council as core_mc, model_health
from covey.core.state import write_json
from support.records import write_job, write_topic


def _fake_catalog() -> dict[str, dict[str, object]]:
    return {
        "claude:auto/claude-opus-5-5": {
            "harness": "claude",
            "model": "auto/claude-opus-5-5",
            "display_name": "Claude Opus 5.5",
        },
        "codex:gpt-6.2-astra": {
            "harness": "codex",
            "model": "gpt-6.2-astra",
            "display_name": "GPT-6.2 Astra",
        },
        "codex:maso-cowork/gemini-4-neon": {
            "harness": "codex",
            "model": "maso-cowork/gemini-4-neon",
            "display_name": "Gemini 4 Neon",
        },
        "agy:gemini-4-carbon-low": {
            "harness": "agy",
            "model": "gemini-4-carbon-low",
            "display_name": "Gemini 4 Carbon",
        },
    }


def _make_host_env(state: Path, chat_id: str, topic_id: str):
    enqueued: list[tuple[str, str]] = []
    replies: list[str] = []

    class _Submission:
        def event_context(self, base_ctx, event):
            return SimpleNamespace(
                topic_id=topic_id,
                history_path=state / "topics" / topic_id / "history.jsonl",
                state_dir=state,
                chat_id=chat_id,
            )

        def enqueue_chat_job(self, where, text, chat, msg_id, **kwargs):
            enqueued.append((msg_id, text))
            return SimpleNamespace(job_id="901")

    class _Messenger:
        def reply(self, ctx, chat, text, key, voice=None):
            replies.append(text)
            return "om_notice_1"

    class _Voice:
        def key(self, *parts):
            return "-".join(str(p) for p in parts)

    base_ctx = SimpleNamespace(state_dir=state, workdir=state, model="auto/claude-opus-5-5", topic_id="", root_id="")
    host_app = SimpleNamespace(
        spec=SimpleNamespace(name="claude"),
        harness=SimpleNamespace(context=base_ctx),
        submission=_Submission(),
        messenger=_Messenger(),
        voice=_Voice(),
    )
    jobs = SimpleNamespace(topic_jobs=lambda tid, cid: [])
    runtime = SimpleNamespace(in_runner=False, owner_open_id="ou_owner", jobs=jobs, log=lambda *_a, **_k: None)
    topics = SimpleNamespace(default="claude", apps={"claude": host_app})
    env = SimpleNamespace(runtime=runtime, topics=topics, council_cards=None, web_touch=None)
    return env, host_app, enqueued, replies


class CouncilOptimizationTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tempdir = self._td.name

    def tearDown(self):
        self._td.cleanup()
    def test_p0_rules_expose_council_contract_and_butler_tool_spec(self):
        self.assertIn("council：", core_cp.CHECKPOINT_RULES)
        self.assertIn("不要转交管家", core_cp.CHECKPOINT_RULES)
        self.assertIn("topic_start", prompts.butler_rules())
        self.assertIn("council", prompts.butler_rules())
        topic_start_spec = next(t for t in butler_tool_specs.TOOLS if t["name"] == "topic_start")
        self.assertIn("council", topic_start_spec["input_schema"]["properties"])

    def test_p0_pick_healthy_models_skips_cooling_and_host_and_diversifies(self):
        state = Path(self.tempdir)
        catalog = _fake_catalog()
        model_health.observe(state, "codex", "gpt-6.2-astra", status="failed", error="quota_exhausted", cooldown=True)
        picked = app_mc.pick_healthy_models(state, catalog, exclude_key="claude:auto/claude-opus-5-5", max_count=2)
        self.assertEqual(len(picked), 2)
        self.assertNotIn("codex:gpt-6.2-astra", picked)
        self.assertIn("codex:maso-cowork/gemini-4-neon", picked)

    def test_p0_after_runner_auto_picks_models_omits_duplicate_history_and_notifies_on_error(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_chat_p0", "t_p0_auto"
        write_topic(state, topic_id=topic_id, chat_id=chat_id, root_id="om_root_p0", harness_id="claude", model="auto/claude-opus-5-5", title="P0 测试")
        hpath = state / "topics" / topic_id / "history.jsonl"
        hpath.parent.mkdir(parents=True, exist_ok=True)
        hpath.write_text(json.dumps({"role": "user", "content": "原始提问"}, ensure_ascii=False) + "\n", encoding="utf-8")

        cp_path = state / "checkpoints" / "m_p0_1-101.json"
        write_json(cp_path, {"phase": "done", "council": {"prompt": "讨论优化方案", "preset": "quick"}})
        write_job(state, app_mc.job_key("m_p0_1", "101"), message_id="m_p0_1", job_id="101", topic_id=topic_id, chat_id=chat_id, status="done", checkpoint_path=str(cp_path))

        env, host_app, _enq, replies = _make_host_env(state, chat_id, topic_id)
        gateway = SimpleNamespace(runtime=env.runtime, topics=env.topics, butler_env=env)
        job = SimpleNamespace(message_id="m_p0_1", job_id="101", topic_id=topic_id, chat_id=chat_id)
        ctx = SimpleNamespace(state_dir=state, workdir=state)

        with (
            patch("covey.app.launch_models.available_models", return_value=_fake_catalog()),
            patch("covey.app.web_launch.base_app", return_value=(host_app, host_app.harness.context)),
            patch.object(app_mc, "_run_council_bg", return_value=None),
        ):
            app_mc.after_runner(gateway, job, ctx)

        councils = core_mc.list_councils(state, topic_id)
        self.assertEqual(len(councils), 1)
        self.assertEqual(councils[0].get("preset"), "quick")
        self.assertEqual(councils[0].get("decide_policy"), "always")
        self.assertEqual(len(councils[0]["participants"]), 2)
        # No duplicate user bubble written into history.jsonl
        self.assertEqual(len(hpath.read_text(encoding="utf-8").splitlines()), 1)

        # Missing prompt should notify the topic instead of silently returning
        cp_bad = state / "checkpoints" / "m_p0_2-102.json"
        write_json(cp_bad, {"phase": "done", "council": {"prompt": "   "}})
        write_job(state, app_mc.job_key("m_p0_2", "102"), message_id="m_p0_2", job_id="102", topic_id=topic_id, chat_id=chat_id, status="done", checkpoint_path=str(cp_bad))
        job2 = SimpleNamespace(message_id="m_p0_2", job_id="102", topic_id=topic_id, chat_id=chat_id)
        app_mc.after_runner(gateway, job2, ctx)
        self.assertTrue(any("讨论室未拉起" in r for r in replies))

    def test_auto_pick_never_fills_with_cooling_models(self):
        state = Path(self.tempdir)
        catalog = _fake_catalog()
        keys = list(catalog)
        for key in keys[:-1]:
            entry = catalog[key]
            model_health.observe(state, entry["harness"], entry["model"], status="failed", error="quota_exhausted", cooldown=True)
        self.assertEqual(app_mc.pick_healthy_models(state, catalog), [keys[-1]])
        entry = catalog[keys[-1]]
        model_health.observe(state, entry["harness"], entry["model"], status="failed", error="quota_exhausted", cooldown=True)
        self.assertEqual(app_mc.pick_healthy_models(state, catalog), [])

    def test_checkpoint_defaults_to_debate_and_keeps_explicit_policy(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_default", "t_default"
        write_topic(state, topic_id=topic_id, chat_id=chat_id, root_id="om_default", harness_id="claude", model="auto/claude-opus-5-5", title="默认预设")
        env, host_app, _, _ = _make_host_env(state, chat_id, topic_id)
        gateway = SimpleNamespace(runtime=env.runtime, topics=env.topics, butler_env=env)
        ctx = SimpleNamespace(state_dir=state, workdir=state)
        for index, extra, expected in [(1, {}, "on_consensus"), (2, {"auto_decide": False}, "never"), (3, {"decide_policy": "always"}, "always")]:
            with self.subTest(extra=extra):
                mid, jid = f"m_default_{index}", str(index)
                cp_path = state / "checkpoints" / f"{mid}-{jid}.json"
                write_json(cp_path, {"council": {"prompt": "讨论默认行为", **extra}})
                write_job(state, app_mc.job_key(mid, jid), message_id=mid, job_id=jid, topic_id=topic_id, chat_id=chat_id, status="done", checkpoint_path=str(cp_path))
                job = SimpleNamespace(message_id=mid, job_id=jid, topic_id=topic_id, chat_id=chat_id)
                with (
                    patch("covey.app.launch_models.available_models", return_value=_fake_catalog()),
                    patch("covey.app.web_launch.base_app", return_value=(host_app, host_app.harness.context)),
                    patch.object(app_mc, "_run_council_bg"),
                ):
                    app_mc.after_runner(gateway, job, ctx)
                record = next(r for r in core_mc.list_councils(state, topic_id) if r["status"] == "running")
                self.assertEqual(record["preset"], "debate")
                self.assertEqual(record["decide_policy"], expected)
                record["status"] = "done"
                core_mc.save_council(state, topic_id, record)

    def test_p1_quick_preset_skips_framing_and_debate_and_auto_synthesizes(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_chat_q", "t_quick"
        write_topic(state, topic_id=topic_id, chat_id=chat_id, root_id="om_root_q", harness_id="claude", model="auto/claude-opus-5-5", title="快速把关")
        env, host_app, enqueued, _ = _make_host_env(state, chat_id, topic_id)
        rec = core_mc.make_council(
            council_id="mc-quick-1",
            topic_id=topic_id,
            message_id="cp-mc-quick-1",
            prompt="快速把关这个开关默认值",
            participants=[
                {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2 Astra"},
                {"key": "codex:maso-cowork/gemini-4-neon", "harness": "codex", "model": "maso-cowork/gemini-4-neon", "label": "Gemini 4 Neon"},
            ],
            rounds=1,
            mode="chatroom",
            preset="quick",
        )
        core_mc.save_council(state, topic_id, rec)

        with (
            patch.object(app_mc, "_run_moderator_framing", side_effect=AssertionError("quick must skip framing")),
            patch.object(app_mc, "run_council_guest_turn", return_value=(True, "建议默认关闭，风险低。", "", "sid1")),
        ):
            app_mc._run_council_bg(env, host_app, state, chat_id, topic_id, "快速把关", state, "ou_owner", rec, app_mc.threading.Event(), None)

        saved = core_mc.load_council(state, topic_id, "mc-quick-1")
        assert saved is not None
        self.assertEqual(saved["status"], "synthesizing")
        self.assertEqual(len(enqueued), 1)
        self.assertFalse(any(m.get("stage") == "debate" for m in saved["messages"]))

    def test_p1_butler_topic_start_with_council_launches_directly(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_chat_bt", "t_bt_council"
        env, host_app, _, _ = _make_host_env(state, chat_id, topic_id)
        env.state_dir = state
        path = state / "opened.json"
        record = {
            "request": "req-1234567890ab",
            "job_key": "j-1",
            "chat_id": chat_id,
            "title": "讨论室直开测试",
            "plan": {"harness": "claude", "model": "auto/claude-opus-5-5", "start": True, "workdir": str(state)},
            "root_message_id": "om_root_bt",
            "topic_id": topic_id,
        }
        source = state / "source" / "requirements.txt"
        source.parent.mkdir()
        source.write_text("附件里的验收条件", encoding="utf-8")
        owner = butler_handoff.Asked(
            said=(("只评审附件中的需求，不修改代码", 0),),
            attachments=(ListedAttachment("file", "requirements.txt", str(source)),),
            roots=(source.parent,),
        )
        request = SimpleNamespace(id="req-1234567890ab", job_key="j-1", args={"council": {"preset": "debate"}, "attachments": "all"})
        started_calls: list[dict] = []

        def fake_start(_env, _app, _state, _chat, tid, _op, payload, **_kw):
            started_calls.append({"topic_id": tid, "payload": payload})
            return "已开启讨论聊天室（受邀：GPT-6.2 Astra、Gemini 4 Neon）"

        env.council_start = fake_start
        with (
            patch.object(butler_topics, "config_line", return_value="claude"),
            patch.object(butler_topics, "_place", return_value=None),
            patch.object(butler_topics, "send_root", return_value=True),
            patch.object(butler_topics, "bind_topic", return_value="T200"),
            patch.object(butler_topics, "_enqueue", side_effect=AssertionError("must not enqueue empty host turn")),
            patch.object(butler_topics, "link_back", return_value=""),
            patch.object(butler_handoff, "asked", return_value=owner),
        ):
            res = butler_topics._open(env, request, path, record, chat_id, "讨论一下方案", request.args)

        self.assertTrue(res["ok"])
        self.assertEqual(len(started_calls), 1)
        self.assertEqual(started_calls[0]["payload"]["preset"], "debate")
        received = started_calls[0]["payload"]["text"]
        handoff_ctx = started_calls[0]["payload"].get("handoff_context", "")
        self.assertEqual(received, "讨论一下方案")
        self.assertNotIn("[Bridge 说明]", received)
        self.assertIn(owner.words, handoff_ctx)
        self.assertNotIn("[Bridge 说明]", handoff_ctx)
        carried = parse_attachment_block(handoff_ctx)
        self.assertEqual(len(carried), 1)
        self.assertEqual(Path(carried[0].path).parent, state / "topics" / topic_id / "incoming_media")
        self.assertEqual(Path(carried[0].path).read_text(encoding="utf-8"), "附件里的验收条件")
        self.assertIn("直接拉起讨论室", res["text"])

    def test_p2_high_consensus_skips_debate_and_respects_decide_policy(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_chat_p2", "t_p2_cons"
        write_topic(state, topic_id=topic_id, chat_id=chat_id, root_id="om_root_p2", harness_id="claude", model="auto/claude-opus-5-5", title="共识跳轮")
        env, host_app, enqueued, _ = _make_host_env(state, chat_id, topic_id)
        rec = core_mc.make_council(
            council_id="mc-cons-1",
            topic_id=topic_id,
            message_id="cp-mc-cons-1",
            prompt="验证高共识跳过交锋并自动收口",
            participants=[
                {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2 Astra"},
                {"key": "codex:maso-cowork/gemini-4-neon", "harness": "codex", "model": "maso-cowork/gemini-4-neon", "label": "Gemini 4 Neon"},
            ],
            rounds=2,
            mode="chatroom",
            preset="debate",
            focus_points=["是否跳过交锋"],
        )
        core_mc.save_council(state, topic_id, rec)

        high_verdict = {"consensus": "high", "unresolved_focus": "", "needs_owner": False, "reason": "双方均推荐方案A"}
        backend = SimpleNamespace(ask_once=lambda *_a, **_kw: json.dumps(high_verdict))
        with (
            patch.object(app_mc, "_run_moderator_framing", side_effect=AssertionError("focus_points should skip framing")),
            patch.object(app_mc, "run_council_guest_turn", return_value=(True, "推荐方案A，简单稳妥。", "", "sid1")),
            patch.object(track_judge, "available", return_value=True),
            patch.object(track_judge, "tools", return_value=(backend, host_app.harness.context)),
            patch.object(track_judge, "ask", side_effect=track_judge.ask_native),
        ):
            app_mc._run_council_bg(env, host_app, state, chat_id, topic_id, "共识跳轮", state, "ou_owner", rec, app_mc.threading.Event(), None)

        saved = core_mc.load_council(state, topic_id, "mc-cons-1")
        assert saved is not None
        self.assertEqual(saved["status"], "synthesizing")
        self.assertEqual(len(enqueued), 1)
        r2_entries = [e for e in saved["entries"] if e["round"] == 2]
        self.assertTrue(all(e["status"] == "skipped" for e in r2_entries))
        self.assertTrue(any("跳过冗余交锋轮" in str(m.get("body") or "") for m in saved["messages"]))

        # When decide_policy == "never" (explicit auto_decide=False), even high consensus must pause in awaiting_owner
        rec_wait = core_mc.make_council(
            council_id="mc-cons-wait",
            topic_id=topic_id,
            message_id="cp-mc-cons-wait",
            prompt="显式要求停等主人",
            participants=rec["participants"],
            rounds=2,
            mode="chatroom",
            preset="debate",
            auto_decide=False,
            focus_points=["验证停等"],
        )
        core_mc.save_council(state, topic_id, rec_wait)
        with (
            patch.object(app_mc, "run_council_guest_turn", return_value=(True, "推荐方案A。", "", "sid2")),
            patch.object(app_mc, "_judge_council_convergence", return_value=high_verdict),
        ):
            app_mc._run_council_bg(env, host_app, state, chat_id, topic_id, "共识跳轮", state, "ou_owner", rec_wait, app_mc.threading.Event(), None)
        saved_wait = core_mc.load_council(state, topic_id, "mc-cons-wait")
        assert saved_wait is not None
        self.assertEqual(saved_wait["status"], "awaiting_owner")

    def test_p2_low_consensus_injects_focus_and_splits_owner_wait_vs_force_conclude(self):
        state = Path(self.tempdir)
        chat_id, topic_id = "oc_chat_p2d", "t_p2_div"
        write_topic(state, topic_id=topic_id, chat_id=chat_id, root_id="om_root_p2d", harness_id="claude", model="auto/claude-opus-5-5", title="分歧聚焦")
        env, host_app, enqueued, _ = _make_host_env(state, chat_id, topic_id)
        rec = core_mc.make_council(
            council_id="mc-div-1",
            topic_id=topic_id,
            message_id="cp-mc-div-1",
            prompt="验证分歧注入与需主人拍板停等",
            participants=[
                {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2 Astra"},
                {"key": "codex:maso-cowork/gemini-4-neon", "harness": "codex", "model": "maso-cowork/gemini-4-neon", "label": "Gemini 4 Neon"},
            ],
            rounds=2,
            mode="chatroom",
            preset="debate",
            focus_points=["选A还是选B"],
        )
        core_mc.save_council(state, topic_id, rec)

        seen_prompts: list[str] = []

        def fake_turn(_env, _state, _cid, _slot, _part, _sys, usr, **_kw):
            seen_prompts.append(usr)
            return True, "观点已给出。", "", "sid"

        low_needs_owner = {"consensus": "low", "unresolved_focus": "上线节奏取舍", "needs_owner": True, "reason": "取决于主人优先级"}
        with (
            patch.object(app_mc, "run_council_guest_turn", side_effect=fake_turn),
            patch.object(app_mc, "_judge_council_convergence", return_value=low_needs_owner),
        ):
            app_mc._run_council_bg(env, host_app, state, chat_id, topic_id, "分歧聚焦", state, "ou_owner", rec, app_mc.threading.Event(), None)

        saved = core_mc.load_council(state, topic_id, "mc-div-1")
        assert saved is not None
        self.assertEqual(saved["status"], "awaiting_owner")
        self.assertEqual(len(enqueued), 0)
        self.assertTrue(any("上线节奏取舍" in p for p in seen_prompts[2:]))
        self.assertTrue(any("上线节奏取舍" in str(m.get("body") or "") for m in saved["messages"] if m.get("stage") == "awaiting_owner"))

    def test_backward_compat_resolve_decide_policy_and_web_view(self):
        self.assertEqual(core_mc.resolve_decide_policy(mode="chatroom"), "never")
        self.assertEqual(core_mc.resolve_decide_policy(mode="classic"), "always")
        self.assertEqual(core_mc.resolve_decide_policy(preset="quick", mode="chatroom"), "always")
        self.assertEqual(core_mc.resolve_decide_policy(preset="debate", mode="chatroom"), "on_consensus")
        self.assertEqual(core_mc.resolve_decide_policy(preset="debate", auto_decide=False, mode="chatroom"), "never")
        old_rec = {
            "id": "mc-old",
            "message_id": "m1",
            "prompt": "old",
            "mode": "chatroom",
            "auto_decide": False,
            "rounds": 2,
            "angle": "balanced",
            "status": "done",
            "stage": "done",
            "current_round": 2,
            "participants": [],
            "entries": [],
            "messages": [],
        }
        view = core_mc.web_view(old_rec)
        self.assertEqual(view["decide_policy"], "never")
        self.assertNotIn("preset", view)


if __name__ == "__main__":
    unittest.main()
