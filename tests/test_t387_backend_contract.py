"""Unit and regression tests for T387 7 backend streaming contract alignments (0 changes in web/)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import web_live, web_live_events, worker
from covey.core import longtask, redaction, subagents, web_sync
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import write_json


class T387BackendStreamingContractTests(unittest.TestCase):
    def test_contract_version_stays_63(self):
        self.assertEqual(web_sync.CONTRACT_VERSION, 63)

    def test_s1_never_sends_empty_full_text_and_single_body_truth(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            topic = "t_s1_" + "a" * 16
            upsert_job_record(
                state,
                "m1",
                message_id="m1",
                job_id=10,
                topic_id=topic,
                chat_id="oc_owner",
                status="running",
                backend="agy",
                timings={"backend_started": 1_800_000_000.0},
            )
            jkey = job_key("m1", 10)
            live_file = state / "runs" / jkey / "live-text.txt"
            live_file.parent.mkdir(parents=True, exist_ok=True)
            live_file.write_text("已输出的正文内容", encoding="utf-8")

            posted = []
            client = SimpleNamespace(
                settings=lambda: SimpleNamespace(base_url="http://local.test"),
                request=lambda method, path, body, timeout=8: (posted.append((method, path, body)), {"ok": True, "accepted": len(body["items"])})[1],
            )
            shared = SimpleNamespace(lock=threading.Lock(), live_turn_seq={jkey: 2})
            runtime = SimpleNamespace(
                access=SimpleNamespace(owner_chat=lambda: "oc_owner"),
                shutdown=threading.Event(),
                log=lambda *_: None,
            )
            sync_seq_called = []
            live = web_live.WebLive(
                runtime,
                SimpleNamespace(state_dir=state),
                client,
                shared,
                lambda: (sync_seq_called.append(1), 999)[1],
                clock=lambda: 100.0,
                wall_clock=lambda: 1_800_000_010.0,
            )
            self.assertEqual(live.push_once(), 1)
            self.assertEqual(posted[-1][2]["items"][0].get("full_text"), "已输出的正文内容")
            # S2: decoupled from web_sync sync_seq domain.
            self.assertNotIn("sync_seq", posted[-1][2])
            self.assertEqual(sync_seq_called, [])

            # Simulate AnswerNotes.to_notes() emptying live-text.txt mid-turn.
            live_file.write_text("", encoding="utf-8")
            live._clock = lambda: 103.0
            live.push_once()
            # Must NOT emit full_text="" to erase already-streamed body.
            for _, _, body in posted:
                for it in body["items"]:
                    self.assertNotEqual(it.get("full_text"), "")

    def test_s2_monotonic_live_seq_int32_safe_and_rejected_resync(self):
        now_wall = 1_800_000_000.0
        s1 = web_live.next_live_seq("t_s2", "11", wall=now_wall)
        s2 = web_live.next_live_seq("t_s2", "11", wall=now_wall)
        self.assertLess(s1, s2)
        self.assertLessEqual(s2, 2_147_000_000)

        # Simulate restart clearing in-memory cache 1s later: live_seq must not regress.
        with web_live._LIVE_SEQ_LOCK:
            web_live._LIVE_SEQ_BY_JOB.clear()
        s3 = web_live.next_live_seq("t_s2", "11", wall=now_wall + 1.0)
        self.assertGreater(s3, s2)
        self.assertLessEqual(s3, 2_147_000_000)

        # Rejected TurnLiveResponse.accepted triggers cursor reset and full resync on next push.
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            topic = "t_s2_" + "b" * 16
            upsert_job_record(state, "m2", message_id="m2", job_id=12, topic_id=topic, chat_id="oc_owner", status="running", backend="agy")
            jkey = job_key("m2", 12)
            live_file = state / "runs" / jkey / "live-text.txt"
            live_file.parent.mkdir(parents=True, exist_ok=True)
            live_file.write_text("hello world", encoding="utf-8")

            responses = [{"ok": True, "accepted": 0}, {"ok": True, "accepted": 1}]
            posted = []
            client = SimpleNamespace(
                settings=lambda: SimpleNamespace(base_url="http://local.test"),
                request=lambda method, path, body, timeout=8: (posted.append(body), responses.pop(0))[1],
            )
            shared = SimpleNamespace(lock=threading.Lock(), live_turn_seq={jkey: 1})
            runtime = SimpleNamespace(
                access=SimpleNamespace(owner_chat=lambda: "oc_owner"),
                shutdown=threading.Event(),
                log=lambda *_: None,
            )
            live = web_live.WebLive(
                runtime,
                SimpleNamespace(state_dir=state),
                client,
                shared,
                lambda: 0,
                clock=lambda: 10.0,
                wall_clock=lambda: now_wall,
            )
            self.assertEqual(live.push_once(), 0)
            self.assertEqual(live.push_once(), 1)
            self.assertEqual(len(posted), 2)
            self.assertGreater(posted[1]["items"][0]["live_seq"], posted[0]["items"][0]["live_seq"])
            self.assertEqual(posted[1]["items"][0].get("full_text"), "hello world")

    def test_s3_live_events_ms_since_no_mtime_fallback_no_live_text_and_stable_ids(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            sid = "sid-s3-test"
            sessions_dir = state / "agy-home" / "sessions"
            tpath = state / "agy-home" / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True, exist_ok=True)
            t0 = datetime(2026, 12, 17, 10, 0, 0, 100000, tzinfo=timezone.utc)
            t_start = datetime(2026, 12, 17, 10, 0, 0, 500000, tzinfo=timezone.utc).timestamp()
            t1 = datetime(2026, 12, 17, 10, 0, 0, 800000, tzinfo=timezone.utc)
            tpath.write_text(
                "\n".join([
                    json.dumps({"type": "PLANNER_RESPONSE", "created_at": t0.isoformat(), "thinking": "old-turn-thought"}),
                    json.dumps({"type": "PLANNER_RESPONSE", "thinking": "missing-ts-thought"}),
                    json.dumps({"type": "PLANNER_RESPONSE", "created_at": t1.isoformat(), "thinking": "current-turn-thought"}),
                ]) + "\n",
                encoding="utf-8",
            )
            jkey = job_key("m3", 13)
            live_file = state / "runs" / jkey / "live-text.txt"
            live_file.parent.mkdir(parents=True, exist_ok=True)
            live_file.write_text("streamed body text", encoding="utf-8")

            job = {
                "message_id": "m3",
                "job_id": 13,
                "topic_id": "t_s3",
                "backend": "agy",
                "session_id": sid,
                "sessions_dir": str(sessions_dir),
                "created_at": datetime(2026, 12, 17, 9, 59, 50, tzinfo=timezone.utc).isoformat(),
                "timings": {"backend_started": t_start},
            }
            evs = web_live_events.live_events(state, job, [])
            texts = [e["text"] for e in evs]
            self.assertEqual(texts, ["current-turn-thought"])
            self.assertNotIn("old-turn-thought", texts)
            self.assertNotIn("missing-ts-thought", texts)
            self.assertNotIn("streamed body text", texts)

            # Packing > 32 events preserves global monotonic seq [9..40] and stable ids.
            many = [{"ts": 1000.0 + i, "kind": "reasoning", "text": f"step-{i}"} for i in range(40)]
            packed = web_live_events.pack_live_events(many)
            self.assertEqual(len(packed), web_live_events.LIVE_CONTENT_STEPS_MAX)
            self.assertEqual(packed[0]["seq"], 9)
            self.assertEqual(packed[-1]["seq"], 40)
            id_of_39 = packed[-1]["id"]
            packed2 = web_live_events.pack_live_events(many + [{"ts": 1050.0, "kind": "reasoning", "text": "step-40"}])
            self.assertEqual(packed2[-2]["id"], id_of_39)
            self.assertEqual(packed2[-2]["seq"], 40)
            self.assertEqual(packed2[-1]["seq"], 41)

    def test_s4_longtask_dict_trace_real_job_id_no_retrying_stage_and_failover(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live_path = root / "live-state.json"
            ckpt = root / "ckpt.json"
            write_json(ckpt, {"phase": "working"})
            trace = SimpleNamespace(
                steps={"s1": {"status": "running", "title": "执行命令", "detail": "pytest", "started": 1000.0}},
                step_order=["s1"],
                input_tokens=1200,
                cache_read_tokens=400,
                output_tokens=300,
                total_tokens=1500,
                generation_seconds=10.0,
                context_tokens=5000,
                context_window=200000,
                ttft_seconds=1.25,
            )
            job = SimpleNamespace(
                job_id=42,
                message_id="om_msg_99",
                topic_id="t_s4",
                model="gemini-4-hydrogen",
                timings={"backend_started": 1_800_000_000.0},
                tool_trace=trace,
                trace_lock=threading.Lock(),
                backend_retry={"attempt": 1, "reason": "server_fault"},
                failover={"from_model": "gemini-4-neon", "to_model": "gemini-4-hydrogen", "reason": "model_unavailable"},
                auto_fallback={},
            )
            mon = longtask.TaskMonitor(
                job,
                ckpt,
                lambda *_: None,
                lambda **_: None,
                lambda *_: None,
                lambda *_: None,
                lambda: None,
                clock=lambda: 10.0,
                wall=lambda: 1_800_000_005.0,
                live_state_path=live_path,
                harness_name="agy",
                redacted=False,
            )
            mon._write_live_state(force=True)
            data = json.loads(live_path.read_text(encoding="utf-8"))
            self.assertEqual(data["job_id"], "42")
            self.assertEqual(data["stage"], "tool_use")
            self.assertNotEqual(data["stage"], "retrying")
            self.assertEqual(data["active_step"]["id"], "s1")
            self.assertEqual(data["active_step"]["title"], "执行命令")
            self.assertEqual(data["retry"]["attempt"], 1)
            self.assertEqual(data["failover"]["to_model"], "gemini-4-hydrogen")
            self.assertEqual(data["input_tokens"], 1200)
            self.assertEqual(data["cache_read_tokens"], 400)
            self.assertEqual(data["total_tokens"], 1500)
            self.assertEqual(data["context_used"], 5000)
            self.assertEqual(data["context_limit"], 200000)
            self.assertLessEqual(data["live_seq"], 2_147_000_000)

    def test_s5_redaction_checked_via_topic_json_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            topic = "t_s5_" + "c" * 16
            write_json(state / "topics" / topic / "topic.json", {redaction.TOPIC_KEY: True})
            self.assertTrue(redaction.is_topic_redacted(state, topic))

            # Corrupt topic.json fails closed (True).
            bad_topic = "t_s5_bad"
            bad_path = state / "topics" / bad_topic / "topic.json"
            bad_path.parent.mkdir(parents=True, exist_ok=True)
            bad_path.write_text("{corrupt json", encoding="utf-8")
            self.assertTrue(redaction.is_topic_redacted(state, bad_topic))

            # worker._task_monitor picks up topic_redaction even without ctx.options["redaction_enabled"].
            ctx = SimpleNamespace(state_dir=state, topic_id=topic, options={})
            job = SimpleNamespace(
                job_id=55,
                message_id="m55",
                topic_id=topic,
                chat_id="oc_owner",
                checkpoint_path=str(state / "ckpt.json"),
                progress=None,
            )
            mon = worker._task_monitor(
                ctx,
                job,
                cards=SimpleNamespace(messenger=None, voice=None),
                runtime=SimpleNamespace(log=lambda *_: None),
                record_job_state=lambda *a, **kw: None,
                send_text=lambda *a, **kw: None,
                prefix="claude",
            )
            self.assertTrue(mon.redacted)

            # live_stage_object enforces redaction from topic.json and strips reasoning preview/chars.
            stage = web_live.live_stage_object(
                {"stage": "reasoning", "reasoning_preview": "SECRET", "reasoning_chars": 99, "redacted": False},
                {"topic_id": topic},
                state_dir=state,
            )
            self.assertTrue(stage["redacted"])
            self.assertEqual(stage["reasoning_preview"], "")
            self.assertEqual(stage["reasoning_chars"], 0)

            # web_live_events.live_events never reads native transcripts when topic.json redacts.
            with mock.patch.object(web_live_events, "read_claude_live_events", side_effect=AssertionError("must not read")):
                evs = web_live_events.live_events(state, {"backend": "claude", "topic_id": topic}, [(1.0, "进展说明")])
                self.assertEqual(len(evs), 1)

    def test_s6_metrics_ordered_terminal_flush_codex_rollout_and_utf16_clip(self):
        # 1) UTF-16 tail clip matches JS slice(-max) without splitting surrogate pairs.
        emoji_str = "😀" * 5  # 10 UTF-16 code units
        clipped = web_live.clip_tail_utf16(emoji_str, 5)  # odd units would split leading surrogate
        self.assertEqual(clipped, "😀" * 2)
        self.assertEqual(web_live._utf16_len(clipped), 4)

        # 2) find_codex_rollout respects CODEX_HOME and picks newest rollout instead of pinning stale cache.
        with tempfile.TemporaryDirectory() as td:
            chome = Path(td) / "custom-codex"
            today = datetime.now()
            ddir = chome / "sessions" / f"{today.year:04d}" / f"{today.month:02d}" / f"{today.day:02d}"
            ddir.mkdir(parents=True, exist_ok=True)
            old_f = ddir / "rollout-1-sidxyz.jsonl"
            old_f.write_text("{}\n", encoding="utf-8")
            os.utime(old_f, (time.time() - 100, time.time() - 100))
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(chome)}):
                self.assertEqual(subagents.find_codex_rollout("sidxyz"), old_f)
                new_f = ddir / "rollout-2-sidxyz.jsonl"
                new_f.write_text("{}\n", encoding="utf-8")
                os.utime(new_f, (time.time(), time.time()))
                self.assertEqual(subagents.find_codex_rollout("sidxyz"), new_f)

        # 3) Ordered terminal flush emits final running delta BEFORE terminal done frame + full metrics.
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            topic = "t_s6_" + "d" * 16
            upsert_job_record(
                state,
                "m6",
                message_id="m6",
                job_id=66,
                topic_id=topic,
                chat_id="oc_owner",
                status="running",
                backend="agy",
                timings={"backend_started": 1_800_000_000.0},
            )
            jkey = job_key("m6", 66)
            rdir = state / "runs" / jkey
            rdir.mkdir(parents=True, exist_ok=True)
            (rdir / "live-text.txt").write_text("第一段", encoding="utf-8")
            write_json(rdir / "live-state.json", {
                "v": 1,
                "job_id": "66",
                "topic_key": topic,
                "live_seq": 100,
                "stage": "streaming",
                "elapsed_s": 5.0,
                "input_tokens": 500,
                "cache_read_tokens": 200,
                "output_tokens": 100,
                "total_tokens": 600,
                "tokens_per_sec": 20.0,
                "context_used": 1000,
                "context_limit": 200000,
                "context_pct": 0.5,
            })

            posted = []
            client = SimpleNamespace(
                settings=lambda: SimpleNamespace(base_url="http://local.test"),
                request=lambda method, path, body, timeout=8: (posted.append(body), {"ok": True, "accepted": len(body["items"])})[1],
            )
            shared = SimpleNamespace(lock=threading.Lock(), live_turn_seq={jkey: 3})
            runtime = SimpleNamespace(
                access=SimpleNamespace(owner_chat=lambda: "oc_owner"),
                shutdown=threading.Event(),
                log=lambda *_: None,
            )
            live = web_live.WebLive(
                runtime,
                SimpleNamespace(state_dir=state),
                client,
                shared,
                lambda: 0,
                clock=lambda: 50.0,
                wall_clock=lambda: 1_800_000_005.0,
            )
            self.assertEqual(live.push_once(), 1)
            m0 = posted[-1]["items"][0]["metrics"]
            self.assertEqual(m0["input_tokens"], 500)
            self.assertEqual(m0["cache_read_tokens"], 200)
            self.assertEqual(m0["total_tokens"], 600)
            self.assertEqual(m0["context_used"], 1000)
            self.assertEqual(m0["context_limit"], 200000)
            self.assertEqual(m0["elapsed_s"], 5.0)

            # Task finishes with final unread text appended to live-text.txt.
            (rdir / "live-text.txt").write_text("第一段\n最终结论", encoding="utf-8")
            upsert_job_record(state, "m6", message_id="m6", job_id=66, topic_id=topic, chat_id="oc_owner", status="done", backend="agy")
            live.task_ended(topic)
            self.assertTrue(live._wake.is_set())
            self.assertEqual(live.push_once(), 2)
            final_batch = posted[-1]["items"]
            self.assertEqual(final_batch[0]["status"], "running")
            self.assertEqual(final_batch[0].get("delta_text"), "\n最终结论")
            self.assertEqual(final_batch[1]["status"], "done")
            self.assertGreater(final_batch[1]["live_seq"], final_batch[0]["live_seq"])


if __name__ == "__main__":
    unittest.main()
