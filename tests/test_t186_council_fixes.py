"""Regression tests for T186: council S7 (interjection lost on guest completion),
S8 (early decide overwritten to stopped by exiting guest), D2 (dual-end refresh consistency),
and R3 (bubble numbering past 80-message display window)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from support.records import write_job, write_topic

from covey.app import council_cards as app_cc, model_council as app_mc
from covey.app.web import web_ops as app_web_ops
from covey.cards import council_card as view_cc
from covey.core import model_council as core_mc
from covey.core.harness import BridgeContext, RunResult


def _make_chatroom_harness(root: Path, *, topic_id: str = "t186_topic", chat_id: str = "oc_t186", root_id: str = "om_t186_root"):
    state = root / "state"
    workdir = root / "repo"
    workdir.mkdir(parents=True, exist_ok=True)
    tdir = state / "topics" / topic_id
    tdir.mkdir(parents=True, exist_ok=True)
    history_path = tdir / "history.jsonl"
    history_path.write_text('{"role": "user", "content": "讨论缓存一致性方案"}\n', encoding="utf-8")
    write_topic(
        state,
        {"topic_id": topic_id},
        topic_id=topic_id,
        chat_id=chat_id,
        root_id=root_id,
        harness_id="claude",
        model="claude-opus-4-6",
        workdir=str(workdir),
        workspace_name="covey",
    )

    enqueued: list[dict] = []
    web_touches: list[str] = []

    class FakeSubmission:
        def event_context(self, _ctx, _evt):
            return SimpleNamespace(topic_id=topic_id, history_path=history_path)

        def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
            job_id = 9800 + len(enqueued) + 1
            enqueued.append({"job_id": job_id, "topic_id": where.topic_id, "text": text, "msg_id": msg_id})
            return SimpleNamespace(job_id=job_id)

    base_ctx = BridgeContext(
        profile="prof_t186",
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
    return state, workdir, base_ctx, FakeSubmission(), enqueued, web_touches


def _build_env(state: Path, base_ctx: BridgeContext, submission, guest_backend, web_touches: list[str]):
    claude_app = SimpleNamespace(
        spec=SimpleNamespace(name="claude"),
        submission=submission,
        harness=SimpleNamespace(context=base_ctx, backend=guest_backend),
    )
    codex_app = SimpleNamespace(
        spec=SimpleNamespace(name="codex"),
        submission=submission,
        harness=SimpleNamespace(context=base_ctx, backend=guest_backend),
    )
    messenger = MagicMock()
    messenger.create_and_send_card.return_value = ("card_t186_1", "om_card_t186_1")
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
        web_touch=lambda tid: web_touches.append(str(tid)),
    )
    cards_ctrl.env = env
    topics.butler_env = env
    return env, claude_app, codex_app, cards_ctrl, messenger


def _participants() -> list[dict[str, str]]:
    return [
        {"key": "claude:claude-opus-4-6", "harness": "claude", "harness_title": "Claude Code", "model": "claude-opus-4-6", "label": "Claude"},
        {"key": "codex:gpt-6-codex", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-codex", "label": "Codex"},
    ]


class CouncilS7InterjectionTests(unittest.TestCase):
    def test_s7_interjection_during_opening_survives_guest_completion_and_replied_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_s7"
            chat_id = "oc_s7"
            state, workdir, base_ctx, submission, _enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_s7_root"
            )
            guest_entered = threading.Event()
            release_guest = threading.Event()
            interject_prompts: list[tuple[str, str]] = []

            class BarrierBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    model = request.context.model
                    sid = request.session_id or f"sid-{model}"
                    request.observers.session(sid)
                    if "用户刚刚的插话追问" in request.prompt:
                        interject_prompts.append((model, request.prompt))
                        return RunResult(f"{model} 收到并回应：按幂等键去重。", sid, False)
                    if "claude" in model:
                        guest_entered.set()
                        release_guest.wait(timeout=5.0)
                    return RunResult(f"{model} 首轮独立立论。", sid, False)

            env, claude_app, _codex_app, _cards, _messenger = _build_env(
                state, base_ctx, submission, BarrierBackend(), web_touches
            )
            cid = "mc-s7-open"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-s7-1",
                prompt="如何防止重复扣款？",
                participants=_participants(),
                rounds=1,
                mode="chatroom",
            )
            core_mc.save_council(state, topic_id, rec)
            stop_ev = app_mc.threading.Event()
            with app_mc._LOCK:
                app_mc._STOP_EVENTS[cid] = stop_ev

            def fake_framing(*_a, **_kw):
                return ({"title": "防重扣方案", "summary": "核心约束", "focus_points": ["幂等键"]}, "背景")

            t = threading.Thread(
                target=lambda: app_mc._run_council_bg(
                    env, claude_app, state, chat_id, topic_id, "防重扣", workdir, "ou_owner", rec, stop_ev, None
                ),
                daemon=True,
            )
            with patch.object(app_mc, "_run_moderator_framing", side_effect=fake_framing):
                t.start()
                self.assertTrue(guest_entered.wait(timeout=5.0), "guest did not enter opening")

                owner_text = "必须兼容离线重试且只能由 Codex 回应这一点"
                receipt = app_mc.interject_council(
                    env,
                    claude_app,
                    state,
                    chat_id,
                    topic_id,
                    cid,
                    owner_text,
                    target_keys=["codex:gpt-6-codex"],
                    message_id="om_owner_ij_1",
                    topic_title="防重扣",
                    workdir=workdir,
                )
                self.assertIn("已收到插话", receipt)

                # Release opening guest; its completion must NOT overwrite owner bubble or owner_queue.
                release_guest.set()
                t.join(timeout=8.0)
                self.assertFalse(t.is_alive())

            final = core_mc.load_council(state, topic_id, cid)
            assert final is not None
            self.assertEqual(final["status"], "awaiting_owner")
            self.assertEqual(final.get("owner_queue") or [], [])

            owner_bubbles = [m for m in final["messages"] if m.get("role") == "owner" and owner_text in str(m.get("body") or "")]
            self.assertEqual(len(owner_bubbles), 1, f"owner interjection bubble lost: {final['messages']}")

            # Target guest (Codex) received original text and replied exactly once; non-target (Claude) did not.
            self.assertEqual(len(interject_prompts), 1, f"expected 1 interjection reply, got {interject_prompts}")
            self.assertEqual(interject_prompts[0][0], "gpt-6-codex")
            self.assertIn(owner_text, interject_prompts[0][1])

            ij_bubbles = [m for m in final["messages"] if m.get("stage") == "interject_reply" and m.get("role") == "guest"]
            self.assertEqual(len(ij_bubbles), 1)
            self.assertEqual(ij_bubbles[0]["speaker_key"], "codex:gpt-6-codex")


class CouncilS8EarlyDecideTests(unittest.TestCase):
    def test_s8_early_decide_while_guest_running_reaches_done_not_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_s8_done"
            chat_id = "oc_s8"
            state, workdir, base_ctx, submission, enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_s8_root"
            )
            guest_entered = threading.Event()
            release_guest = threading.Event()

            class SlowGuestBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    guest_entered.set()
                    release_guest.wait(timeout=5.0)
                    return RunResult("", request.session_id or "", True)

            env, claude_app, _codex_app, _cards, _messenger = _build_env(
                state, base_ctx, submission, SlowGuestBackend(), web_touches
            )
            cid = "mc-s8-decide"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-s8-1",
                prompt="讨论提前决断竞态",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            core_mc.save_council(state, topic_id, rec)
            stop_ev = app_mc._StopSignal() if hasattr(app_mc, "_StopSignal") else app_mc.threading.Event()
            with app_mc._LOCK:
                app_mc._STOP_EVENTS[cid] = stop_ev

            def fake_framing(*_a, **_kw):
                return ({"title": "提前决断", "summary": "摘要", "focus_points": ["焦点"]}, "背景")

            t = threading.Thread(
                target=lambda: app_mc._run_council_bg(
                    env, claude_app, state, chat_id, topic_id, "提前决断", workdir, "ou_owner", rec, stop_ev, None
                ),
                daemon=True,
            )
            with patch.object(app_mc, "_run_moderator_framing", side_effect=fake_framing):
                t.start()
                self.assertTrue(guest_entered.wait(timeout=5.0))

                msg = app_mc.decide_council(env, claude_app, state, chat_id, topic_id, cid, owner_note="立刻按现有意见拍板")
                self.assertIn("最终决断", msg)

                # Release the old guest AFTER decide_council handed off to synthesis.
                release_guest.set()
                t.join(timeout=5.0)
                self.assertFalse(t.is_alive())

            mid_rec = core_mc.load_council(state, topic_id, cid)
            assert mid_rec is not None
            self.assertEqual(mid_rec["status"], "synthesizing", f"late guest overwrote status: {mid_rec['status']}")
            self.assertEqual(len(enqueued), 1)

            # Complete the synthesis job on disk and settle; council must reach 'done'.
            synth_msg_id = enqueued[0]["msg_id"]
            synth_job_id = enqueued[0]["job_id"]
            write_job(
                state,
                synth_msg_id,
                topic_id=topic_id,
                chat_id=chat_id,
                message_id=synth_msg_id,
                job_id=synth_job_id,
                status="done",
            )
            still_watching = core_mc.settle_synthesis(state, topic_id, cid)
            self.assertFalse(still_watching)
            final_rec = core_mc.load_council(state, topic_id, cid)
            assert final_rec is not None
            self.assertEqual(final_rec["status"], "done")

    def test_s8_explicit_stop_while_guest_running_marks_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_s8_stop"
            chat_id = "oc_s8s"
            state, workdir, base_ctx, submission, enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_s8s_root"
            )
            guest_entered = threading.Event()
            release_guest = threading.Event()

            class SlowGuestBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    guest_entered.set()
                    release_guest.wait(timeout=5.0)
                    return RunResult("", request.session_id or "", True)

            env, claude_app, _codex_app, _cards, _messenger = _build_env(
                state, base_ctx, submission, SlowGuestBackend(), web_touches
            )
            cid = "mc-s8-stop"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-s8s-1",
                prompt="显式停止验证",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            core_mc.save_council(state, topic_id, rec)
            stop_ev = app_mc._StopSignal() if hasattr(app_mc, "_StopSignal") else app_mc.threading.Event()
            with app_mc._LOCK:
                app_mc._STOP_EVENTS[cid] = stop_ev

            def fake_framing(*_a, **_kw):
                return ({"title": "显式停止", "summary": "摘要", "focus_points": ["焦点"]}, "背景")

            t = threading.Thread(
                target=lambda: app_mc._run_council_bg(
                    env, claude_app, state, chat_id, topic_id, "显式停止", workdir, "ou_owner", rec, stop_ev, None
                ),
                daemon=True,
            )
            with patch.object(app_mc, "_run_moderator_framing", side_effect=fake_framing):
                t.start()
                self.assertTrue(guest_entered.wait(timeout=5.0))
                res = app_mc.stop_council(state, topic_id, cid)
                self.assertIn("已停止", res)
                release_guest.set()
                t.join(timeout=5.0)

            final_rec = core_mc.load_council(state, topic_id, cid)
            assert final_rec is not None
            self.assertEqual(final_rec["status"], "stopped")
            self.assertEqual(len(enqueued), 0)

    def test_s8_duplicate_decide_enqueues_only_one_synthesis_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_s8_dup"
            chat_id = "oc_s8d"
            state, _workdir, base_ctx, _submission, enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_s8d_root"
            )
            enqueue_entered = threading.Event()
            release_enqueue = threading.Event()

            class SlowEnqueueSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=base_ctx.history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
                    enqueue_entered.set()
                    release_enqueue.wait(timeout=5.0)
                    job_id = 9900 + len(enqueued) + 1
                    enqueued.append({"job_id": job_id, "topic_id": where.topic_id, "msg_id": msg_id})
                    return SimpleNamespace(job_id=job_id)

            env, claude_app, _codex_app, _cards, _messenger = _build_env(
                state, base_ctx, SlowEnqueueSubmission(), MagicMock(), web_touches
            )
            cid = "mc-s8-dup"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-s8d-1",
                prompt="重复点击决断",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "awaiting_owner"
            rec["stage"] = "awaiting_owner"
            core_mc.save_council(state, topic_id, rec)

            results: list[str] = []
            t1 = threading.Thread(
                target=lambda: results.append(app_mc.decide_council(env, claude_app, state, chat_id, topic_id, cid)),
                daemon=True,
            )
            t1.start()
            self.assertTrue(enqueue_entered.wait(timeout=5.0))

            # Second click arrives while first decide_council is still enqueuing synthesis.
            r2 = app_mc.decide_council(env, claude_app, state, chat_id, topic_id, cid)
            release_enqueue.set()
            t1.join(timeout=5.0)

            self.assertIn("已经在汇总决断", r2)
            self.assertEqual(len(enqueued), 1, f"duplicate decide created {len(enqueued)} synthesis jobs")


class CouncilD2DualRefreshTests(unittest.TestCase):
    def test_d2_web_stop_refreshes_web_once_and_hides_existing_feishu_card_buttons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_d2_web"
            chat_id = "oc_d2"
            state, _workdir, base_ctx, submission, _enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_d2_root"
            )
            env, claude_app, _codex_app, cards_ctrl, messenger = _build_env(
                state, base_ctx, submission, MagicMock(), web_touches
            )
            cid = "mc-d2-webstop"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-d2-1",
                prompt="网页停止同步刷新飞书卡",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "awaiting_owner"
            rec["stage"] = "awaiting_owner"
            rec["card"] = {"card_id": "card_existing_1", "message_id": "om_existing_1", "sequence": 1, "digest": "old_digest"}
            core_mc.save_council(state, topic_id, rec)

            ops = app_web_ops.Ops(env, on_touch=lambda tid: web_touches.append(str(tid)))
            with patch.object(ops, "topic", return_value=(claude_app, base_ctx)):
                msg = ops.council_stop(state, chat_id, {"topic_key": topic_id, "op_id": "op1"}, {"council_id": cid})
            self.assertIn("已停止", msg)

            self.assertEqual(len(web_touches), 1)
            self.assertEqual(messenger.create_and_send_card.call_count, 0)
            self.assertEqual(messenger.put_card.call_count, 1, "web stop did not refresh existing Feishu card")
            sent_card = messenger.put_card.call_args.args[2]
            serialized = json.dumps(sent_card, ensure_ascii=False)
            self.assertNotIn(view_cc.DECIDE_LABEL, serialized)
            self.assertNotIn(view_cc.STOP_LABEL, serialized)

    def test_d2_feishu_interject_and_stop_refresh_web_and_existing_card_once_each(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_d2_fs"
            chat_id = "oc_d2_fs"
            state, _workdir, base_ctx, submission, _enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_d2_fs_root"
            )

            class FastGuestBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    return RunResult("快速回应。", "sid-fast", False)

            env, claude_app, _codex_app, _cards_ctrl, messenger = _build_env(
                state, base_ctx, submission, FastGuestBackend(), web_touches
            )
            claude_app.runtime = env.runtime
            claude_app.topics = env.topics
            claude_app.messenger = messenger
            claude_app.voice = SimpleNamespace(key=lambda p, c: f"{p}-{c}")

            cid = "mc-d2-fs"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-d2-fs-1",
                prompt="飞书插话与停止双端刷新",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "running"
            rec["stage"] = "opening"
            rec["card"] = {"card_id": "card_fs_1", "message_id": "om_fs_1", "sequence": 1, "digest": "old_digest"}
            core_mc.save_council(state, topic_id, rec)
            stop_ev = app_mc._StopSignal() if hasattr(app_mc, "_StopSignal") else app_mc.threading.Event()
            with app_mc._LOCK:
                app_mc._STOP_EVENTS[cid] = stop_ev
            try:
                fs_ctx = SimpleNamespace(state_dir=state, topic_id=topic_id, profile="prof_t186", workdir=str(base_ctx.workdir))
                orig_refresh = env.council_cards.refresh
                refresh_calls: list[bool] = []

                def counted_refresh(*a, **kw):
                    refresh_calls.append(bool(kw.get("create", True)))
                    return orig_refresh(*a, **kw)

                with patch.object(env.council_cards, "refresh", side_effect=counted_refresh):
                    handled_ij = app_cc.maybe_handle_topic_message(
                        claude_app, fs_ctx, chat_id, "om_fs_ij_1", "ou_owner", "飞书发一条插话"
                    )
                    self.assertTrue(handled_ij)
                    self.assertEqual(len(web_touches), 1, f"expected 1 web touch on Feishu interject, got {len(web_touches)}")
                    self.assertEqual(len(refresh_calls), 1, f"expected 1 card refresh on Feishu interject, got {len(refresh_calls)}")
                    self.assertEqual(messenger.put_card.call_count, 1)

                    web_touches.clear()
                    refresh_calls.clear()
                    messenger.put_card.reset_mock()

                    handled_stop = app_cc.maybe_handle_topic_message(
                        claude_app, fs_ctx, chat_id, "om_fs_stop_1", "ou_owner", "停止讨论"
                    )
                    self.assertTrue(handled_stop)
                    self.assertEqual(len(web_touches), 1, f"expected 1 web touch on Feishu stop, got {len(web_touches)}")
                    self.assertEqual(len(refresh_calls), 1, f"expected 1 card refresh on Feishu stop, got {len(refresh_calls)}")
                    self.assertEqual(messenger.put_card.call_count, 1)
            finally:
                with app_mc._LOCK:
                    app_mc._STOP_EVENTS.pop(cid, None)

    def test_d2_quiet_topic_without_card_creates_no_card_on_interject_or_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topic_id = "t186_d2_quiet"
            chat_id = "oc_d2_quiet"
            # Quiet topic that has a real om_ root_id but never sent a council card yet.
            state, _workdir, base_ctx, submission, _enqueued, web_touches = _make_chatroom_harness(
                root, topic_id=topic_id, chat_id=chat_id, root_id="om_d2_quiet_root"
            )
            env, claude_app, _codex_app, _cards_ctrl, messenger = _build_env(
                state, base_ctx, submission, MagicMock(), web_touches
            )
            cid = "mc-d2-quiet"
            rec = core_mc.make_council(
                council_id=cid,
                topic_id=topic_id,
                message_id="web-d2-q-1",
                prompt="静默未发卡话题",
                participants=_participants()[:1],
                rounds=1,
                mode="chatroom",
            )
            rec["status"] = "running"
            rec["stage"] = "opening"
            rec["card"] = {}
            core_mc.save_council(state, topic_id, rec)
            stop_ev = app_mc._StopSignal() if hasattr(app_mc, "_StopSignal") else app_mc.threading.Event()
            with app_mc._LOCK:
                app_mc._STOP_EVENTS[cid] = stop_ev
            try:
                ops = app_web_ops.Ops(env, on_touch=lambda tid: web_touches.append(str(tid)))
                with patch.object(ops, "topic", return_value=(claude_app, base_ctx)):
                    ops.council_say(
                        state,
                        chat_id,
                        {"topic_key": topic_id, "op_id": "op_ij"},
                        {"council_id": cid, "text": "网页插话不应新增飞书卡"},
                    )
                    ops.council_stop(
                        state,
                        chat_id,
                        {"topic_key": topic_id, "op_id": "op_stop"},
                        {"council_id": cid},
                    )
                self.assertEqual(messenger.create_and_send_card.call_count, 0, "quiet never-carded topic created a new Feishu card")
                self.assertEqual(messenger.put_card.call_count, 0)
                self.assertEqual(len(web_touches), 2)
            finally:
                with app_mc._LOCK:
                    app_mc._STOP_EVENTS.pop(cid, None)


class CouncilR3BubbleNumberingTests(unittest.TestCase):
    def test_r3_long_discussion_past_80_messages_has_unique_ids_and_updates_last_bubble(self) -> None:
        rec = core_mc.make_council(
            council_id="mc-r3-long",
            topic_id="t186_r3",
            message_id="web-r3-1",
            prompt="长讨论编号测试",
            participants=_participants()[:1],
            rounds=1,
            mode="chatroom",
        )
        created = []
        for idx in range(1, 83):
            item = core_mc.append_message(
                rec,
                role="guest",
                speaker_key="claude:claude-opus-4-6",
                speaker_label="Claude",
                stage="interject_reply",
                rnd=idx,
                status="running" if idx == 82 else "done",
                body="" if idx == 82 else f"第 {idx} 条气泡正文",
            )
            created.append(dict(item))

        self.assertEqual(len(rec["messages"]), core_mc.MAX_MESSAGES)
        ids = [m["id"] for m in rec["messages"]]
        self.assertEqual(len(ids), len(set(ids)), f"duplicate bubble ids found: {ids[-5:]}")
        self.assertEqual(rec["messages"][-2]["id"], "m81")
        self.assertEqual(rec["messages"][-1]["id"], "m82")
        self.assertEqual(rec["messages"][-1]["seq"], 82)

        core_mc.update_message(rec, created[-1]["id"], status="done", body="第 82 条最终正文")
        self.assertEqual(rec["messages"][-2]["body"], "第 81 条气泡正文")
        self.assertEqual(rec["messages"][-1]["status"], "done")
        self.assertEqual(rec["messages"][-1]["body"], "第 82 条最终正文")

    def test_r3_legacy_record_without_message_seq_continues_from_last_saved_seq(self) -> None:
        rec = core_mc.make_council(
            council_id="mc-r3-legacy",
            topic_id="t186_r3",
            message_id="web-r3-2",
            prompt="旧记录接续编号",
            participants=_participants()[:1],
            rounds=1,
            mode="chatroom",
        )
        # Simulate a legacy disk record with 80 messages (seq 1..80) and no message_seq field.
        rec["messages"] = [
            {"id": f"m{i}", "seq": i, "role": "guest", "status": "done", "body": f"旧消息 {i}"}
            for i in range(1, 81)
        ]
        rec.pop("message_seq", None)

        m81 = core_mc.append_message(rec, role="guest", speaker_key="claude", speaker_label="Claude", body="新消息 81")
        m82 = core_mc.append_message(rec, role="guest", speaker_key="claude", speaker_label="Claude", body="新消息 82")

        self.assertEqual(len(rec["messages"]), core_mc.MAX_MESSAGES)
        self.assertEqual(m81["id"], "m81")
        self.assertEqual(m81["seq"], 81)
        self.assertEqual(m82["id"], "m82")
        self.assertEqual(m82["seq"], 82)
        self.assertEqual(len({m["id"] for m in rec["messages"]}), core_mc.MAX_MESSAGES)


if __name__ == "__main__":
    unittest.main()
