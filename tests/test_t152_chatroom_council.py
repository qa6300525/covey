"""Unit tests for T152 Phase 3: Moderated 5-step multi-model discussion chatroom, native read-only guest session
continuation, owner interjection, decide handoff, and Feishu single in-thread live card."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from support.records import write_topic

from covey.app import council_cards as app_cc, model_council as app_mc
from covey.cards import council_card as view_cc
from covey.core import model_council as core_mc
from covey.core.harness import BridgeContext, READ, RunResult, TOOL_LIMIT


class ChatroomCouncilTests(unittest.TestCase):
    def test_chatroom_five_step_flow_pauses_for_interject_and_decides_with_resumed_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "chatroom_topic_01"
            chat_id = "oc_chat_1"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            history_path = tdir / "history.jsonl"
            history_path.write_text('{"role": "user", "content": "准备重构缓存失效机制"}\n', encoding="utf-8")
            write_topic(
                state,
                {"topic_id": topic_id},
                topic_id=topic_id,
                chat_id=chat_id,
                root_id="om_thread_root_1",
                harness_id="claude",
                model="claude-opus-4-6",
                workdir=str(workdir),
                workspace_name="covey",
            )

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
                    return SimpleNamespace(job_id=9501)

            seen_backend_runs: list[dict] = []

            class FakeGuestBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    model = request.context.model
                    sid_in = request.session_id
                    opts = dict(request.context.options or {})
                    seen_backend_runs.append({
                        "model": model,
                        "session_id": sid_in,
                        "tool_limit": opts.get(TOOL_LIMIT),
                        "sandbox": opts.get("sandbox"),
                        "prompt": request.prompt,
                    })
                    new_sid = sid_in or f"sess-{model}-001"
                    request.observers.session(new_sid)
                    if sid_in is None:
                        return RunResult(f"{model} 首轮独立立论：推荐双删加版本号兜底。", new_sid, False)
                    if "主人刚刚的插话追问" in request.prompt:
                        return RunResult(f"[回应: 你] {model} 追问回应：Redis 宕机时降级走本地短期 TTL。", new_sid, False)
                    other = "GPT-6" if "claude" in model else "Claude"
                    return RunResult(f"[回应: {other}] {model} 交锋意见：赞同版本号，但需防并发写乱序。", new_sid, False)

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=history_path,
                session_path=tdir / "session_id",
                sessions_dir=state / "sessions",
                model="claude-opus-4-6",
                effort="high",
                timeout=60,
                backend_cmd=["claude"],
                skip_permissions=True,
                options={},
            )
            guest_backend = FakeGuestBackend()
            claude_app = SimpleNamespace(
                spec=SimpleNamespace(name="claude"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=base_ctx, backend=guest_backend),
            )
            codex_app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=base_ctx, backend=guest_backend),
            )

            messenger = MagicMock()
            messenger.create_and_send_card.return_value = ("card_live_1", "om_live_card_1")
            messenger.put_card.return_value = {"ok": True}
            voice = SimpleNamespace(key=lambda prefix, cid: f"{prefix}-{cid}")
            runtime = SimpleNamespace(
                in_runner=False,
                owner_open_id="ou_owner",
                jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                log=lambda msg: None,
                access=SimpleNamespace(is_owner=lambda u: u == "ou_owner"),
            )
            topics = SimpleNamespace(apps={"claude": claude_app, "codex": codex_app}, default="claude")
            cards_ctrl = app_cc.CouncilCards(runtime, topics, messenger, voice)
            env = SimpleNamespace(
                state_dir=state,
                runtime=runtime,
                topics=topics,
                council_cards=cards_ctrl,
            )
            cards_ctrl.env = env
            topics.butler_env = env

            rec = core_mc.make_council(
                council_id="mc-chat-1",
                topic_id=topic_id,
                message_id="web-chat-1",
                prompt="怎么设计高并发缓存失效方案？",
                participants=[
                    {"key": "claude:claude-opus-4-6", "harness": "claude", "harness_title": "Claude Code", "model": "claude-opus-4-6", "label": "Claude Opus 4.6"},
                    {"key": "codex:gpt-6-codex", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-codex", "label": "GPT-6 Codex"},
                ],
                rounds=2,
                mode="chatroom",
                moderator_label="Claude Opus 4.6",
                moderator_harness="claude",
            )
            core_mc.save_council(state, topic_id, rec)

            def fake_framing(*_args, **_kwargs):
                return (
                    {
                        "title": "缓存失效一致性方案",
                        "summary": "当前读写比 50:1，需兼顾吞吐与防脏读。",
                        "focus_points": ["双删延迟怎么定", "Redis 故障降级策略"],
                    },
                    "背景事实：读写比 50:1",
                )

            with patch.object(app_mc, "_run_moderator_framing", side_effect=fake_framing):
                app_mc._run_council_bg(
                    env,
                    claude_app,
                    state,
                    chat_id,
                    topic_id,
                    "缓存重构",
                    workdir,
                    "ou_owner",
                    rec,
                    app_mc.threading.Event(),
                    lambda: cards_ctrl.refresh(base_ctx, topic_id, "mc-chat-1"),
                )

            # Paused at Step 4 (awaiting_owner), synthesis NOT auto-triggered yet
            self.assertEqual(len(enqueued), 0)
            saved = core_mc.load_council(state, topic_id, "mc-chat-1")
            assert saved is not None
            self.assertEqual(saved["status"], "awaiting_owner")
            self.assertEqual(saved["stage"], "awaiting_owner")
            self.assertIn("chatroom_topic_01", core_mc.active_topic_ids(state))

            # Verify native read-only options and session continuation between opening (sid=None) and debate (sid!=None)
            self.assertEqual(len(seen_backend_runs), 4)
            opening_runs = [r for r in seen_backend_runs if r["session_id"] is None]
            debate_runs = [r for r in seen_backend_runs if r["session_id"] is not None]
            self.assertEqual(len(opening_runs), 2)
            self.assertEqual(len(debate_runs), 2)
            for r in seen_backend_runs:
                self.assertEqual(r["tool_limit"], READ)
                if "gpt-6" in r["model"]:
                    self.assertEqual(r["sandbox"], "read-only")

            # Verify web_view hides guest_sessions while exposing agenda and reply_to bubbles
            wview = core_mc.web_view(saved)
            self.assertNotIn("guest_sessions", wview)
            self.assertEqual(wview["agenda"]["title"], "缓存失效一致性方案")
            debate_bubbles = [m for m in wview["messages"] if m["stage"] == "debate" and m["role"] == "guest"]
            self.assertEqual(len(debate_bubbles), 2)
            self.assertTrue(any(m["reply_to"] for m in debate_bubbles))

            # Verify Feishu card was sent ONCE in-thread (root_id) and updated in place via put_card
            self.assertEqual(messenger.create_and_send_card.call_count, 1)
            self.assertEqual(messenger.create_and_send_card.call_args.kwargs["reply_to_message_id"], "om_thread_root_1")
            self.assertGreaterEqual(messenger.put_card.call_count, 2)

            # Owner interjects targeting ONLY Claude Opus 4.6
            receipt = app_mc.interject_council(
                env,
                claude_app,
                state,
                chat_id,
                topic_id,
                "mc-chat-1",
                "如果 Redis 整集群宕机怎么降级？",
                target_keys=["claude:claude-opus-4-6"],
                topic_title="缓存重构",
                workdir=workdir,
            )
            self.assertIn("已发送插话", receipt)

            # Wait briefly for background interjection worker to settle back to awaiting_owner
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = core_mc.load_council(state, topic_id, "mc-chat-1")
                if cur and cur.get("status") == "awaiting_owner" and any(m.get("stage") == "interject_reply" for m in cur.get("messages") or ()):
                    break
                time.sleep(0.05)

            after_ij = core_mc.load_council(state, topic_id, "mc-chat-1")
            assert after_ij is not None
            self.assertEqual(after_ij["status"], "awaiting_owner")
            ij_replies = [m for m in after_ij["messages"] if m["stage"] == "interject_reply" and m["role"] == "guest"]
            self.assertEqual(len(ij_replies), 1)
            self.assertEqual(ij_replies[0]["speaker_key"], "claude:claude-opus-4-6")
            self.assertIn("本地短期 TTL", ij_replies[0]["body"])
            # Ensure only 1 targeted guest ran and resumed its session!
            self.assertEqual(len(seen_backend_runs), 5)
            self.assertEqual(seen_backend_runs[-1]["session_id"], "sess-claude-opus-4-6-001")

            # Step 5: Owner triggers final host decision with a closing instruction
            dec_msg = app_mc.decide_council(
                env,
                claude_app,
                state,
                chat_id,
                topic_id,
                "mc-chat-1",
                owner_note="采纳版本号加本地短期 TTL 兜底定稿",
            )
            self.assertIn("最终决断", dec_msg)
            self.assertEqual(len(enqueued), 1)
            synth_text = enqueued[0]["text"]
            self.assertIn("缓存失效一致性方案", synth_text)
            self.assertIn("如果 Redis 整集群宕机怎么降级？", synth_text)
            self.assertIn("本地短期 TTL", synth_text)
            self.assertIn("采纳版本号加本地短期 TTL 兜底定稿", synth_text)

            final_rec = core_mc.load_council(state, topic_id, "mc-chat-1")
            assert final_rec is not None
            self.assertEqual(final_rec["status"], "synthesizing")
            self.assertEqual(final_rec["synth_job_id"], "9501")

    def test_rootless_topic_never_spams_top_level_and_card_uses_no_retired_words(self) -> None:
        from test_glossary import RETIRED, strings

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            tid = "rootless_topic"
            write_topic(state, {"topic_id": tid}, topic_id=tid, chat_id="oc_dm", root_id="", harness_id="claude")
            rec = core_mc.make_council(
                council_id="mc-nospam",
                topic_id=tid,
                message_id="web-1",
                prompt="测试无话题串根消息时不发顶层卡",
                participants=[{"key": "claude:claude-opus-4-6", "harness": "claude", "harness_title": "Claude", "model": "claude-opus-4-6", "label": "Claude"}],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "awaiting_owner"
            rec["stage"] = "awaiting_owner"
            core_mc.append_message(rec, role="guest", speaker_key="claude:claude-opus-4-6", speaker_label="Claude", body="测试观点")
            core_mc.save_council(state, tid, rec)

            messenger = MagicMock()
            ctrl = app_cc.CouncilCards(
                SimpleNamespace(in_runner=False, log=lambda _: None),
                SimpleNamespace(apps={}),
                messenger,
                SimpleNamespace(key=lambda p, c: f"{p}-{c}"),
            )
            ctx = SimpleNamespace(state_dir=state, profile="prof")
            self.assertFalse(ctrl.refresh(ctx, tid, "mc-nospam"))
            messenger.create_and_send_card.assert_not_called()

            built = view_cc.council_card({**core_mc.web_view(rec), "topic_key": tid}, web_url="https://web.example.test/topics/t1")
            self.assertIn(view_cc.DECIDE_LABEL, json.dumps(built, ensure_ascii=False))
            self.assertEqual([s for s in strings(built) if RETIRED.search(s)], [])


if __name__ == "__main__":
    unittest.main()
