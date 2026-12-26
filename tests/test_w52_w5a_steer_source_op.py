"""W52 Wave 5-A (FEAT-059①): steer_receipts_flow._requeue source_op/shown fidelity and RestartGateBlockedError guards."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from covey.app.runtime import Runtime
from covey.app.steering import Steering
from covey.core import deliveries, jobs, run_dir


def _make_harness(state: Path, enqueue_fn):
    rt = Runtime(script_path="/tmp/fake.py")
    harness = SimpleNamespace(
        voice=SimpleNamespace(key=lambda *a: "k"),
        spec=SimpleNamespace(name="codex"),
        context=None,
    )
    st = Steering(
        harness,
        runtime=rt,
        messenger=SimpleNamespace(reply=lambda *a, **k: None),
        cards=SimpleNamespace(replace_record_card=lambda *a, **k: False, repaint_browse_card=lambda *a, **k: False),
        record_job_state=lambda *a, **k: None,
        enqueue_chat_job=enqueue_fn,
    )
    ctx = SimpleNamespace(
        topic_id="t-w5a",
        state_dir=state,
        history_path=state / "history.jsonl",
        profile=None,
    )
    return st, ctx


def _read_history(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class TestW52W5aSteerRequeueSourceOp(unittest.TestCase):
    def test_web_requeue_strips_source_op_and_skips_blank_web_mid(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            seq = {"n": 0}

            def enqueue(ctx, text, chat, mid, **_kwargs):
                seq["n"] += 1
                jobs.upsert_job_record(ctx.state_dir, mid, job_id=seq["n"], status="queued")
                return SimpleNamespace(job_id=seq["n"], message_id=mid)

            st, ctx = _make_harness(state, enqueue)

            # 1) Padded web-<op_id> is stripped cleanly on job record and history
            p1 = deliveries.delivery_path(state, ctx.topic_id, "web- op-trim-1 ")
            r1 = {
                "status": "refused",
                "topic_id": ctx.topic_id,
                "chat_id": "oc_1",
                "job_id": 10,
                "job_key": "k10",
                "token": p1.stem,
                "mid": "web- op-trim-1 ",
                "requeue": {"text": "补一句", "prompt": "补一句", "sender_id": "ou_owner"},
            }
            deliveries.save_delivery(p1, r1)
            st._requeue(ctx, "oc_1", p1, r1)
            new_mid1 = "requeue-" + p1.stem[:24]
            self.assertEqual((jobs.find_job_record(state, new_mid1) or {}).get("source_op"), "op-trim-1")
            rows1 = [row for row in _read_history(ctx.history_path) if row.get("message_id") == new_mid1]
            self.assertEqual(len(rows1), 1)
            self.assertEqual(rows1[0].get("source_op"), "op-trim-1")

            # 2) QUEUED_STEER-prefixed web-<op_id> also preserves source_op
            raw_q = deliveries.QUEUED_STEER + "web-op-queued-2"
            p2 = deliveries.delivery_path(state, ctx.topic_id, raw_q)
            r2 = {**r1, "token": p2.stem, "mid": raw_q, "requeue": {"text": "排队转补充", "prompt": "排队转补充"}}
            deliveries.save_delivery(p2, r2)
            st._requeue(ctx, "oc_1", p2, r2)
            new_mid2 = "requeue-" + p2.stem[:24]
            self.assertEqual((jobs.find_job_record(state, new_mid2) or {}).get("source_op"), "op-queued-2")

            # 3) Whitespace-only "web-   " must NOT stamp blank source_op into job record or history
            p3 = deliveries.delivery_path(state, ctx.topic_id, "web-   ")
            r3 = {**r1, "token": p3.stem, "mid": "web-   ", "requeue": {"text": "空白op", "prompt": "空白op"}}
            deliveries.save_delivery(p3, r3)
            st._requeue(ctx, "oc_1", p3, r3)
            new_mid3 = "requeue-" + p3.stem[:24]
            self.assertNotIn("source_op", jobs.find_job_record(state, new_mid3) or {})
            rows3 = [row for row in _read_history(ctx.history_path) if row.get("message_id") == new_mid3]
            self.assertEqual(len(rows3), 1)
            self.assertNotIn("source_op", rows3[0])

    def test_web_requeue_preserves_record_shown_and_source_op_in_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)

            def enqueue(ctx, text, chat, mid, **_kwargs):
                jobs.upsert_job_record(ctx.state_dir, mid, job_id=21, status="queued")
                return SimpleNamespace(job_id=21, message_id=mid)

            st, ctx = _make_harness(state, enqueue)
            p = deliveries.delivery_path(state, ctx.topic_id, "web-op-shown-1")
            shown_display = "请结合截图复查\n[图片: chart.png]"
            rec = {
                "status": "refused",
                "topic_id": ctx.topic_id,
                "chat_id": "oc_1",
                "job_id": 11,
                "job_key": "k11",
                "token": p.stem,
                "mid": "web-op-shown-1",
                "shown": shown_display,
                "requeue": {"text": "请结合截图复查", "prompt": "prompt body", "sender_id": "ou_owner"},
            }
            deliveries.save_delivery(p, rec)
            st._requeue(ctx, "oc_1", p, rec)

            new_mid = "requeue-" + p.stem[:24]
            self.assertEqual((jobs.find_job_record(state, new_mid) or {}).get("source_op"), "op-shown-1")
            rows = _read_history(ctx.history_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].get("content"), shown_display)
            self.assertEqual(rows[0].get("source_op"), "op-shown-1")

    def test_web_requeue_preserves_explicit_source_op_on_chained_requeue(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            seq = {"n": 30}

            def enqueue(ctx, text, chat, mid, **_kwargs):
                seq["n"] += 1
                jobs.upsert_job_record(ctx.state_dir, mid, job_id=seq["n"], status="queued")
                return SimpleNamespace(job_id=seq["n"], message_id=mid)

            st, ctx = _make_harness(state, enqueue)

            # Explicit source_op on delivery record (e.g., chained requeue whose mid is requeue-...)
            p1 = deliveries.delivery_path(state, ctx.topic_id, "requeue-prev-1")
            r1 = {
                "status": "refused",
                "topic_id": ctx.topic_id,
                "chat_id": "oc_1",
                "job_id": 12,
                "job_key": "k12",
                "token": p1.stem,
                "mid": "requeue-prev-1",
                "source_op": "op-chain-1",
                "requeue": {"text": "二次重排", "prompt": "二次重排"},
            }
            deliveries.save_delivery(p1, r1)
            st._requeue(ctx, "oc_1", p1, r1)
            mid1 = "requeue-" + p1.stem[:24]
            self.assertEqual((jobs.find_job_record(state, mid1) or {}).get("source_op"), "op-chain-1")

            # Explicit source_op on requeue payload
            p2 = deliveries.delivery_path(state, ctx.topic_id, "om_feishu_2")
            r2 = {
                **r1,
                "token": p2.stem,
                "mid": "om_feishu_2",
                "source_op": "",
                "requeue": {"text": "携带op重排", "prompt": "携带op重排", "source_op": "op-again-2"},
            }
            deliveries.save_delivery(p2, r2)
            st._requeue(ctx, "oc_1", p2, r2)
            mid2 = "requeue-" + p2.stem[:24]
            self.assertEqual((jobs.find_job_record(state, mid2) or {}).get("source_op"), "op-again-2")
            rows2 = [row for row in _read_history(ctx.history_path) if row.get("message_id") == mid2]
            self.assertEqual(len(rows2), 1)
            self.assertEqual(rows2[0].get("source_op"), "op-again-2")

    def test_restart_gate_blocked_guards_and_retry_preserves_shown_and_source_op(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            mode = {"step": "blocked_before_io", "intent": None}

            def enqueue(ctx, text, chat, mid, **_kwargs):
                if mode["step"] == "blocked_before_io":
                    raise run_dir.RestartGateBlockedError("restart gate active")
                if mode["step"] == "blocked_after_io":
                    mode["intent"].mark_io_started()
                    raise run_dir.RestartGateBlockedError("restart gate after io")
                jobs.upsert_job_record(ctx.state_dir, mid, job_id=44, status="queued")
                return SimpleNamespace(job_id=44, message_id=mid)

            st, ctx = _make_harness(state, enqueue)
            p1 = deliveries.delivery_path(state, ctx.topic_id, "web- op-retry-44 ")
            r1 = {
                "status": "refused",
                "topic_id": ctx.topic_id,
                "chat_id": "oc_1",
                "job_id": 13,
                "job_key": "k13",
                "token": p1.stem,
                "mid": "web- op-retry-44 ",
                "shown": "重启后再排\n[附件: log.txt]",
                "requeue_state": "submitting",
                "requeue": {"text": "重启后再排", "prompt": "重启后再排"},
            }
            deliveries.save_delivery(p1, r1)

            # 1) RestartGateBlockedError before io_started -> cleanly clears requeue_state, no job/history stamped
            intent1 = run_dir.begin_inflight_intent(state, kind="steer_requeue", key=p1.stem)
            with self.assertRaises(run_dir.RestartGateBlockedError):
                st._requeue_and_show(ctx, "oc_1", p1, r1, "evt-1", intent=intent1)
            after_block = deliveries.read_delivery(p1)
            self.assertEqual(after_block.get("requeue_state"), "")
            self.assertEqual(_read_history(ctx.history_path), [])
            self.assertIsNone(jobs.find_job_record(state, "requeue-" + p1.stem[:24]))

            # 2) RestartGateBlockedError after io_started -> marks delivery & intent uncertain (never auto-requeue)
            p2 = deliveries.delivery_path(state, ctx.topic_id, "web-op-uncertain-45")
            r2 = {**r1, "token": p2.stem, "mid": "web-op-uncertain-45"}
            deliveries.save_delivery(p2, r2)
            mode["step"] = "blocked_after_io"
            intent2 = run_dir.begin_inflight_intent(state, kind="steer_requeue", key=p2.stem)
            mode["intent"] = intent2
            with self.assertRaises(run_dir.RestartGateBlockedError):
                st._requeue_and_show(ctx, "oc_1", p2, r2, "evt-2", intent=intent2)
            self.assertEqual(deliveries.read_delivery(p2).get("requeue_state"), "uncertain")

            # 3) Retry p1 after restart gate clears -> succeeds preserving shown & stripped source_op
            mode["step"] = "ok"
            intent3 = run_dir.begin_inflight_intent(state, kind="steer_requeue", key=p1.stem)
            st._requeue_and_show(ctx, "oc_1", p1, deliveries.read_delivery(p1), "evt-3", intent=intent3)
            new_mid = "requeue-" + p1.stem[:24]
            self.assertEqual(deliveries.read_delivery(p1).get("requeue_state"), "queued")
            self.assertEqual((jobs.find_job_record(state, new_mid) or {}).get("source_op"), "op-retry-44")
            rows = _read_history(ctx.history_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].get("content"), "重启后再排\n[附件: log.txt]")
            self.assertEqual(rows[0].get("source_op"), "op-retry-44")


if __name__ == "__main__":
    unittest.main()
