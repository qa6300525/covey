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

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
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
                    if "用户刚刚的插话追问" in request.prompt:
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

    def test_custom_moderator_model_frames_and_synthesizes_without_enqueuing_host_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "chatroom_custom_mod"
            chat_id = "oc_chat_mod"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            history_path = tdir / "history.jsonl"
            history_path.write_text('{"role": "user", "content": "初始背景"}\n', encoding="utf-8")
            write_topic(
                state,
                {"topic_id": topic_id},
                topic_id=topic_id,
                chat_id=chat_id,
                root_id="om_root_mod",
                harness_id="codex",
                model="gpt-6-astra",
                workdir=str(workdir),
                workspace_name="covey",
            )

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
                    enqueued.append({"topic_id": where.topic_id, "text": text})
                    return SimpleNamespace(job_id=9999)

            seen_runs: list[str] = []

            class FakeBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    m = request.context.model
                    seen_runs.append(m)
                    sid = request.session_id or f"sid-{m}"
                    request.observers.session(sid)
                    if m == "claude-opus-4-6":
                        return RunResult("由指定主持人 Claude Opus 综合拍板的最终方案。", sid, False)
                    return RunResult(f"{m} 的嘉宾观点。", sid, False)

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=history_path,
                session_path=tdir / "session_id",
                sessions_dir=state / "sessions",
                model="gpt-6-astra",
                effort="high",
                timeout=60,
                backend_cmd=["codex"],
                skip_permissions=True,
            )
            fake_backend = FakeBackend()
            host_app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                harness=SimpleNamespace(backend=fake_backend, context=base_ctx),
                submission=FakeSubmission(),
            )
            claude_app = SimpleNamespace(
                spec=SimpleNamespace(name="claude"),
                harness=SimpleNamespace(backend=fake_backend, context=base_ctx),
                submission=FakeSubmission(),
            )
            agy_app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                harness=SimpleNamespace(backend=fake_backend, context=base_ctx),
                submission=FakeSubmission(),
            )
            env = SimpleNamespace(
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner_1",
                    log=lambda _m: None,
                    jobs=SimpleNamespace(topic_jobs=lambda _tid, _c: []),
                    in_runner=False,
                ),
                topics=SimpleNamespace(apps={"codex": host_app, "claude": claude_app, "agy": agy_app}),
                council_cards=None,
            )
            catalog = {
                "claude:claude-opus-4-6": {"harness": "claude", "model": "claude-opus-4-6", "display_name": "Claude Opus"},
                "codex:gpt-6-astra": {"harness": "codex", "model": "gpt-6-astra", "display_name": "GPT-6"},
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon", "display_name": "Gemini 4"},
            }
            seen_framing_models: list[tuple[str, str]] = []

            def fake_framing(_env, _state, harness, model, _sys, _usr, *, workdir=None, timeout=90):
                seen_framing_models.append((harness, model))
                return True, '```json\n{"title":"自定义主持拆题","summary":"背景","focus_points":["焦点A"]}\n```', ""

            with (
                patch("covey.app.launch_models.available_models", return_value=catalog),
                patch("covey.app.web.web_launch.base_app", return_value=(host_app, base_ctx)),
                patch.object(app_mc.gateways, "for_model", return_value=None),
                patch.object(app_mc, "ask_council_model", side_effect=fake_framing),
            ):
                app_mc.start_council(
                    env,
                    host_app,
                    state,
                    chat_id,
                    topic_id,
                    "op-custom-mod",
                    {
                        "text": "自定义主持人测试议题",
                        "models": ["codex:gpt-6-astra", "agy:gemini-4-neon"],
                        "moderator_model": "claude:claude-opus-4-6",
                        "mode": "chatroom",
                    },
                    workdir=workdir,
                    council_id_override="mc-custom-mod",
                )
                deadline = time.monotonic() + 5.0
                rec = None
                while time.monotonic() < deadline:
                    rec = core_mc.load_council(state, topic_id, "mc-custom-mod")
                    if rec and rec.get("status") == "awaiting_owner":
                        break
                    time.sleep(0.03)
                assert rec is not None
                self.assertEqual(rec["status"], "awaiting_owner")
                self.assertTrue(rec["moderator"]["custom"])
                self.assertEqual(rec["moderator"]["key"], "claude:claude-opus-4-6")
                self.assertEqual(seen_framing_models[0], ("claude", "claude-opus-4-6"))

                app_mc.decide_council(env, host_app, state, chat_id, topic_id, "mc-custom-mod")
                while time.monotonic() < deadline:
                    rec = core_mc.load_council(state, topic_id, "mc-custom-mod")
                    if rec and rec.get("status") == "done":
                        break
                    time.sleep(0.03)
                assert rec is not None
                self.assertEqual(rec["status"], "done")
                self.assertEqual(enqueued, [])
                self.assertEqual(seen_framing_models[-1], ("claude", "claude-opus-4-6"))
                hist_txt = history_path.read_text(encoding="utf-8")
                self.assertIn("讨论室主持决断 · Claude Opus", hist_txt)

    def test_feishu_discuss_and_subagent_mentions_never_cross_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            tid = "feishu_iso_topic"
            write_topic(state, {"topic_id": tid}, topic_id=tid, chat_id="oc_dm", root_id="om_root", harness_id="claude")
            ctx = SimpleNamespace(state_dir=state, topic_id=tid, workdir=Path(tmp))
            bridge_app = SimpleNamespace(
                spec=SimpleNamespace(name="claude"),
                runtime=SimpleNamespace(access=SimpleNamespace(is_owner=lambda s: s == "ou_owner")),
                topics=SimpleNamespace(butler_env=SimpleNamespace(council_cards=None, web_touch=None)),
                messenger=MagicMock(),
                voice=SimpleNamespace(key=lambda p, c: f"{p}-{c}"),
            )

            # Without active chatroom: @mentions and covey-mention:model tokens never start a chatroom
            self.assertFalse(app_cc.maybe_handle_topic_message(bridge_app, ctx, "oc_dm", "om_1", "ou_owner", "@Claude 帮我查一下日志"))
            self.assertFalse(
                app_cc.maybe_handle_topic_message(
                    bridge_app, ctx, "oc_dm", "om_2", "ou_owner", "[@GPT-6](covey-mention:model:codex%3Agpt-6) 跑单测"
                )
            )

            # With an active awaiting_owner chatroom: unrelated /slash or covey-mention:model tokens are not swallowed,
            # while 停止讨论 stops the chatroom cleanly.
            rec = core_mc.make_council(
                council_id="mc-iso",
                topic_id=tid,
                message_id="om_start",
                prompt="隔离测试",
                participants=[{"key": "claude:claude-opus-4-6", "harness": "claude", "harness_title": "Claude", "model": "claude-opus-4-6", "label": "Claude"}],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "awaiting_owner"
            rec["stage"] = "awaiting_owner"
            core_mc.save_council(state, tid, rec)

            self.assertFalse(app_cc.maybe_handle_topic_message(bridge_app, ctx, "oc_dm", "om_3", "ou_owner", "/goal 继续执行"))
            self.assertFalse(
                app_cc.maybe_handle_topic_message(
                    bridge_app, ctx, "oc_dm", "om_4", "ou_owner", "[@GPT-6](covey-mention:model:codex%3Agpt-6) 查文件"
                )
            )
            self.assertTrue(app_cc.maybe_handle_topic_message(bridge_app, ctx, "oc_dm", "om_5", "ou_owner", "停止讨论"))
            after = core_mc.load_council(state, tid, "mc-iso")
            assert after is not None
            self.assertEqual(after["status"], "stopped")


class CheckpointCouncilAndTiebreakerTests(unittest.TestCase):
    def test_agy_long_model_mapping_and_synthesis_prompt_carries_council_id(self) -> None:
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-carbon", 100), "gemini-4-carbon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-carbon-high", 15000), "gemini-4-carbon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-carbon-medium", 15000), "gemini-4-carbon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-carbon-medium", 500), "gemini-4-carbon-medium")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-neon-low", 30000), "gemini-4-neon-low")

        chat_rec = core_mc.make_council(
            council_id="mc-cp-demo123",
            topic_id="t1",
            message_id="cp-mc-cp-demo123",
            prompt="看题讨论",
            participants=[{"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2"}],
            rounds=1,
            mode="chatroom",
        )
        core_mc.append_message(chat_rec, role="guest", speaker_key="codex:gpt-6.2-astra", speaker_label="GPT-6.2", stage="opening", body="verdict: issue")
        p_chat = app_mc._synthesis_prompt(chat_rec)
        self.assertIn("mc-cp-demo123", p_chat)
        self.assertIn("councils/mc-cp-demo123.json", p_chat)

        classic_rec = core_mc.make_council(
            council_id="mc-classic-456",
            topic_id="t1",
            message_id="web-1",
            prompt="经典讨论",
            participants=[{"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2"}],
            rounds=1,
            mode="classic",
        )
        p_classic = app_mc._synthesis_prompt(classic_rec)
        self.assertIn("mc-classic-456", p_classic)
        self.assertIn("councils/mc-classic-456.json", p_classic)

    def test_context_file_skips_framing_and_tiebreaker_runs_on_disagreement_with_skip_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "case_topic_01"
            chat_id = "oc_chat_case"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            history_path = tdir / "history.jsonl"
            history_path.write_text('{"role": "user", "content": "看一道 RLCR 题"}\n', encoding="utf-8")
            write_topic(
                state,
                {"topic_id": topic_id},
                topic_id=topic_id,
                chat_id=chat_id,
                root_id="om_case_root",
                harness_id="codex",
                model="gpt-6.2-astra",
                workdir=str(workdir),
                workspace_name="covey",
            )

            # Build a 24KB evidence pack (> 5500 BRIEF_CHARS) inside workdir with a distinct tail marker
            tail_marker = "TAIL_EVIDENCE_MARKER_24KB"
            ev_file = workdir / "evidence_pack.txt"
            ev_file.write_text(("A" * 22000) + "\n" + tail_marker + "\n", encoding="utf-8")

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
                    enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
                    return SimpleNamespace(job_id=9701)

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=history_path,
                session_path=tdir / "session_id",
                sessions_dir=state / "sessions",
                model="gpt-6.2-astra",
                effort="medium",
                timeout=60,
                backend_cmd=["codex"],
                skip_permissions=True,
                options={},
            )
            host_app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=base_ctx, backend=None),
            )
            runtime = SimpleNamespace(
                in_runner=False,
                owner_open_id="ou_owner",
                jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                log=lambda msg: None,
            )
            env = SimpleNamespace(
                state_dir=state,
                runtime=runtime,
                topics=SimpleNamespace(apps={"codex": host_app}, default="codex"),
                council_cards=None,
            )

            rec = core_mc.make_council(
                council_id="mc-case-tb-1",
                topic_id=topic_id,
                message_id="cp-mc-case-tb-1",
                prompt="评审 RLCR 题目 238d90a7 是否属于过严误杀",
                participants=[
                    {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT-6.2 Astra"},
                    {"key": "agy:gemini-4-neon-low", "harness": "agy", "model": "gemini-4-neon-low", "label": "Gemini 4 Neon"},
                ],
                rounds=1,
                angle="critique",
                mode="chatroom",
                auto_decide=True,
                context_file=str(ev_file),
                tiebreakers=[
                    {"key": "claude:auto/claude-opus-5-5", "harness": "claude", "model": "auto/claude-opus-5-5", "label": "Claude Opus 5.5"},
                    {"key": "agy:gemini-4-carbon-low", "harness": "agy", "model": "gemini-4-carbon-low", "label": "Gemini 4 Carbon"},
                ],
            )
            core_mc.save_council(state, topic_id, rec)

            seen_calls: list[tuple[str, str, str]] = []

            def fake_ask(_env, _state, harness, model, _sys, prompt, **_kwargs):
                seen_calls.append((harness, model, prompt))
                if model == "gpt-6.2-astra":
                    return True, "verdict: pass\n模型短板，测试合理。", ""
                if model == "gemini-4-neon-low":
                    return True, "verdict: issue\nverifier_strict 过严误杀。", ""
                if model == "auto/claude-opus-5-5":
                    return False, "", "quota_exhausted"
                if model == "gemini-4-carbon-low":
                    return True, "仲裁结论：verdict: issue（断言耦合而非过严，放宽会导致旧代码误过）。", ""
                return False, "", "unknown"

            with (
                patch.object(app_mc, "_run_moderator_framing", side_effect=AssertionError("framing should be skipped when context_file is set")),
                patch.object(app_mc, "ask_council_model", side_effect=fake_ask),
            ):
                app_mc._run_council_bg(
                    env, host_app, state, chat_id, topic_id, "看题测试", workdir, "ou_owner", rec, app_mc.threading.Event(), None
                )

            # Verify full >22KB evidence pack reached Round 1 without 5500-char clipping
            r1_prompts = [p for h, m, p in seen_calls if m in ("gpt-6.2-astra", "gemini-4-neon-low")]
            self.assertEqual(len(r1_prompts), 2)
            for p in r1_prompts:
                self.assertIn(tail_marker, p)

            # Verify tiebreaker ran in order: claude skipped (quota_exhausted), carbon succeeded
            saved = core_mc.load_council(state, topic_id, "mc-case-tb-1")
            assert saved is not None
            tb_msgs = [m for m in saved["messages"] if m.get("stage") == "tiebreaker"]
            self.assertEqual(len(tb_msgs), 2)
            self.assertEqual(tb_msgs[0]["speaker_key"], "claude:auto/claude-opus-5-5")
            self.assertEqual(tb_msgs[0]["status"], "skipped")
            self.assertEqual(tb_msgs[1]["speaker_key"], "agy:gemini-4-carbon-low")
            self.assertEqual(tb_msgs[1]["status"], "done")
            self.assertIn("断言耦合", tb_msgs[1]["body"])

            # auto_decide=True enqueued synthesis carrying council_id
            self.assertEqual(len(enqueued), 1)
            self.assertIn("mc-case-tb-1", enqueued[0]["text"])
            self.assertIn("councils/mc-case-tb-1.json", enqueued[0]["text"])

            # Verify Feishu card renders tiebreaker stage word cleanly
            view_tb = {**core_mc.web_view(saved), "topic_key": topic_id, "stage": "tiebreaker", "status": "running"}
            card_json = json.dumps(view_cc.council_card(view_tb), ensure_ascii=False)
            self.assertIn("分歧仲裁", card_json)

    def test_after_runner_checkpoint_handoff_is_idempotent_and_tolerates_cooldown_or_missing_models(self) -> None:
        from covey.app.turns import detached
        from covey.core import model_health
        from covey.core.jobs import job_key, upsert_job_record

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "member_topic_case"
            chat_id = "oc_chat_case2"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            history_path = tdir / "history.jsonl"
            history_path.write_text("", encoding="utf-8")
            write_topic(
                state,
                {"topic_id": topic_id},
                topic_id=topic_id,
                chat_id=chat_id,
                root_id="om_root_case2",
                harness_id="codex",
                model="gpt-6.2-astra",
                workdir=str(workdir),
                workspace_name="covey",
                title="看题话题",
            )

            # Put gemini-4-neon-low into cooldown; codex:gpt-6.2-astra remains healthy
            model_health.observe(state, "agy", "gemini-4-neon-low", status="failed", error="quota_exhausted", cooldown=True)

            msg_id = "om_turn_done_1"
            jkey = job_key(msg_id, 42)
            cp_path = state / "checkpoints" / f"{jkey}.json"
            cp_path.parent.mkdir(parents=True, exist_ok=True)
            cp_path.write_text(
                json.dumps(
                    {
                        "phase": "证据已就绪，交由原生讨论室",
                        "council": {
                            "council_id": "rlcr-238d90a7",
                            "prompt": "请盲审 RLCR 题 238d90a7",
                            "models": ["codex:gpt-6.2-astra", "agy:gemini-4-neon-low", "missing:nonexistent"],
                            "tiebreakers": ["claude:auto/claude-opus-5-5", "agy:gemini-4-carbon"],
                            "mode": "chatroom",
                            "rounds": 2,
                            "angle": "critique",
                            "auto_decide": True,
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            upsert_job_record(
                state,
                msg_id,
                job_id=42,
                topic_id=topic_id,
                chat_id=chat_id,
                status="done",
                checkpoint_path=str(cp_path),
            )

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, mid, *, prompt_content="", sender_id="", source=None):
                    return SimpleNamespace(job_id=9801)

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=history_path,
                session_path=tdir / "session_id",
                sessions_dir=state / "sessions",
                model="gpt-6.2-astra",
                effort="medium",
                timeout=60,
                backend_cmd=["codex"],
                skip_permissions=True,
                options={},
            )
            codex_app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=base_ctx, backend=None),
            )
            touched: list[str] = []
            refreshed: list[tuple[str, str]] = []
            cards_ctrl = SimpleNamespace(
                refresh=lambda _ctx, tid, cid, **_kw: refreshed.append((tid, cid)),
            )
            runtime = SimpleNamespace(
                in_runner=False,
                owner_open_id="ou_owner",
                jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                log=lambda msg: None,
            )
            topics = SimpleNamespace(apps={"codex": codex_app}, default="codex")
            env = SimpleNamespace(
                state_dir=state,
                runtime=runtime,
                topics=topics,
                council_cards=cards_ctrl,
                web_touch=lambda tid: touched.append(tid),
            )
            gateway = SimpleNamespace(
                runtime=runtime,
                topics=topics,
                butler_env=env,
                council_cards=cards_ctrl,
                council_after=app_mc.after_runner,
            )
            job_obj = SimpleNamespace(job_id=42, message_id=msg_id, topic_id=topic_id, chat_id=chat_id)

            fake_catalog = {
                "codex:gpt-6.2-astra": {"harness": "codex", "model": "gpt-6.2-astra", "display_name": "GPT-6.2 Astra"},
                "agy:gemini-4-neon-low": {"harness": "agy", "model": "gemini-4-neon-low", "display_name": "Gemini 4 Neon"},
                "agy:gemini-4-carbon-low": {"harness": "agy", "model": "gemini-4-carbon-low", "display_name": "Gemini 4 Carbon"},
                "claude:auto/claude-opus-5-5": {"harness": "claude", "model": "auto/claude-opus-5-5", "display_name": "Claude Opus 5.5"},
            }
            bg_started: list[dict] = []

            class DummyThread:
                def __init__(self, target=None, args=(), **_kw):
                    bg_started.append({"target": target, "args": args})

                def start(self):
                    return None

            with (
                patch("covey.app.launch_models.available_models", return_value=fake_catalog),
                patch("covey.app.web.web_launch.base_app", return_value=(codex_app, base_ctx)),
                patch.object(app_mc.threading, "Thread", DummyThread),
            ):
                detached.council_after(gateway, job_obj, base_ctx)
                # Second call must be strictly idempotent
                detached.council_after(gateway, job_obj, base_ctx)

            self.assertEqual(len(bg_started), 1)
            cid = "mc-cp-rlcr-238d90a7"
            saved = core_mc.load_council(state, topic_id, cid)
            assert saved is not None
            # Only non-cooling, catalog-present model survived (codex:gpt-6.2-astra)
            self.assertEqual([p["key"] for p in saved["participants"]], ["codex:gpt-6.2-astra"])
            # Tiebreakers resolved (including alias agy:gemini-4-carbon -> agy:gemini-4-carbon-low)
            self.assertEqual(
                [t["key"] for t in saved["tiebreakers"]],
                ["claude:auto/claude-opus-5-5", "agy:gemini-4-carbon-low"],
            )
            self.assertEqual(saved["auto_decide"], True)
            self.assertEqual(saved["angle"], "critique")
            self.assertIn(topic_id, touched)
            self.assertIn((topic_id, cid), refreshed)

    def test_guest_turn_process_callback_effort_fallback_backend_said_and_appserver_guard(self) -> None:
        from covey.app import council_shared
        from covey.backends.codex import appserver

        # 1) appserver.open_thread must tolerate observe=None without TypeError
        fake_rpc = SimpleNamespace(
            process=SimpleNamespace(pid=123),
            request=MagicMock(side_effect=[{"ok": True}, {"thread": {"id": "thr_abc123"}}]),
            send=MagicMock(),
        )
        fake_ctx = SimpleNamespace(
            workdir=Path("/tmp"),
            options={},
            model="gpt-6.2-astra",
            effort="medium",
        )
        fake_req = SimpleNamespace(
            context=fake_ctx,
            session_id=None,
            instructions="inst",
            observers=SimpleNamespace(session=MagicMock()),
        )
        fake_state = SimpleNamespace(invalidate=MagicMock())
        with patch.object(appserver, "thread_params", return_value=({}, None)):
            appserver.open_thread(fake_rpc, fake_req, fake_state, None)
        fake_req.observers.session.assert_called_once_with("thr_abc123")

        # 2) run_council_guest_turn passes callable process callback, avoids inheriting global max, and surfaces backend_said
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            seen_requests: list = []

            class InspectBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    seen_requests.append(request)
                    # Must be callable (never None)
                    request.observers.process(SimpleNamespace(pid=999))
                    if request.context.model == "gpt-fail":
                        return RunResult(
                            text="",
                            session_id=None,
                            is_error=True,
                            outcome=SimpleNamespace(error_code="protocol_error"),
                            backend_said="upstream json-rpc closed unexpectedly",
                        )
                    return RunResult(text="评审通过", session_id="sid-1", is_error=False)

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=root / "h.jsonl",
                session_path=root / "sid",
                sessions_dir=state / "sessions",
                model="gpt-6.2-astra",
                effort="max",
                timeout=60,
                backend_cmd=["codex"],
                skip_permissions=True,
                options={},
            )
            codex_app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                harness=SimpleNamespace(context=base_ctx, backend=InspectBackend()),
            )
            env = SimpleNamespace(topics=SimpleNamespace(apps={"codex": codex_app}))

            # Without catalog default_effort, global max -> medium
            ok1, txt1, _, _ = app_mc.run_council_guest_turn(
                env, state, "mc-eff-1", 1,
                {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT"},
                "sys", "usr", workdir=workdir,
            )
            self.assertTrue(ok1)
            self.assertEqual(txt1, "评审通过")
            self.assertEqual(seen_requests[0].context.effort, "medium")

            # With catalog default_effort="high", honors catalog default instead of max
            ok2, _, _, _ = app_mc.run_council_guest_turn(
                env, state, "mc-eff-2", 1,
                {"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT", "default_effort": "high"},
                "sys", "usr", workdir=workdir,
            )
            self.assertTrue(ok2)
            self.assertEqual(seen_requests[1].context.effort, "high")

            # Error with backend_said surfaces through human_error
            ok3, _, code3, _ = app_mc.run_council_guest_turn(
                env, state, "mc-eff-3", 1,
                {"key": "codex:gpt-fail", "harness": "codex", "model": "gpt-fail", "label": "GPT"},
                "sys", "usr", workdir=workdir,
            )
            self.assertFalse(ok3)
            self.assertIn("upstream json-rpc closed unexpectedly", council_shared.human_error(code3))

    def test_long_context_normalizes_neon_low_and_uses_stateless_direct_and_quiet_topic_skips_card(self) -> None:
        # 1) _normalize_agy_long_model covers gemini-4-neon on long inputs (>= 12000 chars)
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-neon", 15000), "gemini-4-neon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-neon-high", 15000), "gemini-4-neon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-neon-medium", 15000), "gemini-4-neon-low")
        self.assertEqual(app_mc._normalize_agy_long_model("gemini-4-neon", 500), "gemini-4-neon")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)

            # 2) stateless_direct=True bypasses backend.run and calls ask_council_model with neon-low & >=210s timeout
            class ForbiddenBackend:
                def run(self, _req):
                    raise AssertionError("stateless_direct must not invoke tool-capable backend.run")

            base_ctx = BridgeContext(
                profile="prof_test",
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=root / "h.jsonl",
                session_path=root / "sid",
                sessions_dir=state / "sessions",
                model="gemini-4-neon",
                effort="high",
                timeout=60,
                backend_cmd=["agy"],
                skip_permissions=True,
                options={},
            )
            agy_app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                harness=SimpleNamespace(context=base_ctx, backend=ForbiddenBackend()),
            )
            env = SimpleNamespace(topics=SimpleNamespace(apps={"agy": agy_app}))

            asked: list[dict] = []

            def fake_ask(_env, _state, harness, model, _sys, prompt, **kw):
                asked.append({"harness": harness, "model": model, "timeout": kw.get("timeout"), "len": len(prompt)})
                return True, "长证据包直出结论", ""

            long_prompt = "X" * 15000
            with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
                ok, txt, _, sid = app_mc.run_council_guest_turn(
                    env, state, "mc-long-1", 1,
                    {"key": "agy:gemini-4-neon", "harness": "agy", "model": "gemini-4-neon", "label": "Gemini 4 Neon"},
                    "sys", long_prompt, workdir=workdir, stateless_direct=True,
                )
            self.assertTrue(ok)
            self.assertEqual(txt, "长证据包直出结论")
            self.assertEqual(sid, "")
            self.assertEqual(len(asked), 1)
            self.assertEqual(asked[0]["model"], "gemini-4-neon-low")
            self.assertGreaterEqual(asked[0]["timeout"], app_mc.AGY_LONG_TIMEOUT)

            # 3) Quiet subtopic (root_id not starting with om_) skips sending Feishu reply card
            tid = "quiet_subtopic_01"
            write_topic(
                state, {"topic_id": tid}, topic_id=tid, chat_id="oc_quiet", root_id="quiet-topic-abc123", harness_id="codex"
            )
            rec = core_mc.make_council(
                council_id="mc-quiet-1",
                topic_id=tid,
                message_id="cp-mc-quiet-1",
                prompt="静默子话题讨论",
                participants=[{"key": "codex:gpt-6.2-astra", "harness": "codex", "model": "gpt-6.2-astra", "label": "GPT"}],
                rounds=1,
                mode="chatroom",
            )
            core_mc.save_council(state, tid, rec)
            messenger = MagicMock()
            runtime = SimpleNamespace(in_runner=False, log=MagicMock())
            ctrl = app_cc.CouncilCards(runtime, SimpleNamespace(), messenger, SimpleNamespace(key=lambda p, c: f"{p}-{c}"))
            self.assertFalse(ctrl.refresh(base_ctx, tid, "mc-quiet-1"))
            messenger.create_and_send_card.assert_not_called()


if __name__ == "__main__":
    unittest.main()
