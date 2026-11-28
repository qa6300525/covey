"""Tests for in-topic multi-model council persistence, two-round orchestration, synthesis handoff, and stop."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import model_council as app_mc
from covey.core import model_council as core_mc


class ModelCouncilTest(unittest.TestCase):
    def test_council_persistence_and_web_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            rec = core_mc.make_council(
                council_id="mc-op1",
                topic_id="topic123",
                message_id="web-op1",
                prompt="请评审这个分片合并方案",
                participants=[
                    {"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"},
                    {"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"},
                ],
                rounds=2,
                angle="critique",
                now=1000.0,
            )
            core_mc.save_council(state, "topic123", rec)

            self.assertIn("topic123", core_mc.active_topic_ids(state))
            loaded = core_mc.load_council(state, "topic123", "mc-op1")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["rounds"], 2)
            self.assertEqual(len(loaded["entries"]), 4)

            loaded["status"] = "synthesizing"
            loaded["stage"] = "synthesizing"
            view_live = core_mc.web_view(loaded, synth_job={"status": "running"})
            self.assertEqual(view_live["status"], "synthesizing")
            view_done = core_mc.web_view(loaded, synth_job={"status": "done", "updated_at": 1050.0})
            self.assertEqual(view_done["status"], "done")
            self.assertEqual(view_done["stage"], "done")
            self.assertEqual(view_done["ended_at"], 1050.0)
            # A synthesis turn that asked a follow-up question and moved to continued/waiting_user is also settled
            view_cont = core_mc.web_view(loaded, synth_job={"status": "continued", "updated_at": 1060.0})
            self.assertEqual(view_cont["status"], "done")
            view_wait = core_mc.web_view(loaded, synth_job={"status": "waiting_user", "updated_at": 1055.0})
            self.assertEqual(view_wait["status"], "done")

    def test_extract_gateway_text(self) -> None:
        self.assertEqual(app_mc._extract_gateway_text('{"output_text": "hello world"}'), "hello world")
        nested = '{"output": [{"type": "message", "content": [{"type": "output_text", "text": "part 1"}, {"type": "output_text", "text": "part 2"}]}]}'
        self.assertEqual(app_mc._extract_gateway_text(nested), "part 1\n\npart 2")

    def test_two_round_council_runs_and_enqueues_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            topic_id = "abcdef1234567890"
            history_path = state / "topics" / topic_id / "history.jsonl"
            history_path.parent.mkdir(parents=True, exist_ok=True)
            history_path.write_text('{"role": "assistant", "content": "初版方案：直接覆盖目标文件"}\n', encoding="utf-8")

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
                    return SimpleNamespace(job_id=9001)

            app = SimpleNamespace(submission=FakeSubmission(), harness=SimpleNamespace(context=SimpleNamespace()))
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner",
                    jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                    log=lambda msg: None,
                ),
                topics=SimpleNamespace(apps={"agy": app, "codex": app}, default="codex"),
            )

            calls: list[tuple[str, str, int]] = []

            def fake_ask(_env, _state, harness, model, system, prompt, *, workdir=None, timeout=180):
                rnd = 2 if "第 2 轮" in system else 1
                calls.append((harness, model, rnd))
                return True, f"{model} 第 {rnd} 轮意见：建议增加 SHA 校验", ""

            rec = core_mc.make_council(
                council_id="mc-test2",
                topic_id=topic_id,
                message_id="web-test2",
                prompt="评审上面的覆盖写入方案",
                participants=[
                    {"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"},
                    {"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"},
                ],
                rounds=2,
                angle="balanced",
            )
            core_mc.save_council(state, topic_id, rec)

            touches: list[int] = []
            with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
                app_mc._run_council_bg(
                    env, app, state, "oc_chat", topic_id, "分片合并方案", None, "ou_owner", rec,
                    app_mc.threading.Event(), lambda: touches.append(1),
                )

            self.assertEqual(len(calls), 4)
            self.assertEqual(len(enqueued), 1)
            self.assertIn("Gemini 4 Carbon", enqueued[0]["text"])
            self.assertIn("GPT-6 Astra", enqueued[0]["text"])
            self.assertIn("第 2 轮", enqueued[0]["text"])
            saved = core_mc.load_council(state, topic_id, "mc-test2")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved["status"], "synthesizing")
            self.assertEqual(saved["synth_job_id"], "9001")
            self.assertGreaterEqual(len(touches), 5)

    def test_stop_council_marks_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            rec = core_mc.make_council(
                council_id="mc-stop1",
                topic_id="topic999",
                message_id="web-stop1",
                prompt="测试停止",
                participants=[{"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"}],
                rounds=1,
            )
            core_mc.save_council(state, "topic999", rec)
            msg = app_mc.stop_council(state, "topic999", "mc-stop1")
            self.assertIn("已停止", msg)
            saved = core_mc.load_council(state, "topic999", "mc-stop1")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved["status"], "stopped")
            self.assertTrue(all(e["status"] == "skipped" for e in saved["entries"]))

    def test_stage0_explorer_injects_context_brief_into_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "topic_stage0_001"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "topic.json").write_text(
                '{"topic_id": "topic_stage0_001", "workspace_name": "URM", "workdir": "' + str(workdir) + '", "harness_id": "agy", "model": "gemini-4-carbon"}',
                encoding="utf-8",
            )
            (tdir / "history.jsonl").write_text('{"role": "user", "content": "先看 sync 模块"}\n', encoding="utf-8")

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=tdir / "history.jsonl")

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    return SimpleNamespace(job_id=9002)

            app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=SimpleNamespace(model="gemini-4-carbon")),
            )
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(owner_open_id="ou_1", jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []), log=lambda msg: None),
                topics=SimpleNamespace(apps={"agy": app, "codex": app}, default="agy"),
            )
            seen_prompts: list[tuple[str, str]] = []

            def fake_ask(_env, _state, harness, model, system, prompt, *, workdir=None, timeout=180):
                seen_prompts.append((system, prompt))
                if "Stage 0" in system:
                    return True, "关键事实：`web_sync.py` 使用 `Ledger.after()` 控制幂等游标。", ""
                return True, f"{model} 评审通过", ""

            rec = core_mc.make_council(
                council_id="mc-stage0",
                topic_id=topic_id,
                message_id="web-stage0",
                prompt="评审 inbox 快慢分离方案",
                participants=[{"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"}],
                rounds=1,
            )
            core_mc.save_council(state, topic_id, rec)
            with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
                app_mc._run_council_bg(env, app, state, "oc_chat", topic_id, "同步优化", workdir, "ou_1", rec, app_mc.threading.Event(), None)

            self.assertEqual(len(seen_prompts), 2)
            self.assertIn("Stage 0", seen_prompts[0][0])
            self.assertIn("Ledger.after()", seen_prompts[1][1])
            saved = core_mc.load_council(state, topic_id, "mc-stage0")
            assert saved is not None
            self.assertIn("Ledger.after()", saved.get("brief", ""))
            self.assertIn("Ledger.after()", core_mc.web_view(saved).get("brief", ""))


if __name__ == "__main__":
    unittest.main()
