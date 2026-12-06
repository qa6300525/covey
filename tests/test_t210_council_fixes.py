"""T210 regression tests for C1, C2, and U5 (council visibility, clean handoff, turn_source, and active-council gates)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import binding, butler_topics, detached, model_council as app_council, project_loop, web_collect, web_ops
from covey.core import model_council as core_council, projects, queued_inputs, turn_source
from covey.core.state import write_json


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
    def test_butler_direct_council_strips_bridge_wrapper_handles_worktree_and_calls_model_council_directly(self):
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
                "run_mode": "worktree",
                "worktree_wanted": True,
                "redaction": False,
                "start": False,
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
            # Simulate topic_start plan normalization when council is requested with worktree mode
            plan_norm = dict(plan)
            if isinstance(req.args.get("council"), dict) and (plan_norm["run_mode"] != "direct" or plan_norm.get("worktree_wanted")):
                plan_norm["run_mode"] = "direct"
                plan_norm["worktree_wanted"] = False
                plan_norm["council_forced_direct"] = True
            plan_norm["start"] = plan_norm["run_mode"] == "direct" and not plan_norm.get("worktree_wanted")
            record["plan"] = plan_norm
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
            self.assertIn("未建独立 worktree", res["text"])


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


if __name__ == "__main__":
    unittest.main()
