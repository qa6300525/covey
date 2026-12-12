"""排队消息在对话里的位置 (app/web/web_pairing.py order_queued_users): a user row queued behind an earlier task goes right after that
task's reply, past the supplements, as the step-by-step version did, row for row; and 500 turns with 10 queued ones take well under
50 ms (the step-by-step version took 2.9 s, scanning from the top again after each row it moved)."""
from __future__ import annotations

import random
import time
import unittest

from covey.app.web import web_pairing
from covey.app.web.web_pairing import _job_id_of, _ran_before, order_queued_users


def step_by_step(paired) -> list:
    """The version before: move the first user row that has an earlier reply after it, then scan from the top again."""
    out = list(paired)
    moved = True
    while moved:
        moved = False
        for idx, entry in enumerate(out):
            row, own, _ = entry
            if row.get("role") != "user" or _job_id_of(own) <= 0:
                continue
            last_earlier = -1
            for pos in range(idx + 1, len(out)):
                other_row, other_job, _ = out[pos]
                if other_row.get("role") != "user" and _ran_before(other_job, own):
                    last_earlier = pos
            if last_earlier < 0:
                continue
            target = last_earlier + 1
            while target < len(out) and out[target][0].get("role") == "user" and _ran_before(out[target][1], own):
                target += 1
            out.pop(idx)
            out.insert(target - 1, entry)
            moved = True
            break
    return out


T0 = 1_700_000_000


def record(job_id, start=None, status="done"):
    return {"job_id": job_id, "message_id": f"m{job_id}", "status": status,
            "timings": {} if start is None else {"dispatched": start}}


def history(turns, queued):
    """``turns`` turns one after the other, then ``queued`` groups of two: the second message came while the first ran, so its
    line is before the first one's reply and it started after."""
    paired = []
    for n in range(1, turns + 1):
        job = record(n, T0 + n * 10)
        paired += [({"role": "user", "message_id": f"m{n}"}, job, None), ({"role": "assistant", "job_id": n}, job, None)]
    for k in range(queued):
        a, b = turns + 2 * k + 1, turns + 2 * k + 2
        first, second = record(a, T0 + a * 10), record(b, T0 + a * 10 + 5)
        paired += [({"role": "user", "message_id": f"m{a}"}, first, None), ({"role": "user", "message_id": f"m{b}"}, second, None),
                   ({"role": "assistant", "job_id": a}, first, None), ({"role": "assistant", "job_id": b}, second, None)]
    return paired


def shuffled(rng, size):
    """A history of ``size`` rows of every kind order_queued_users meets: tasks with and without a start, queued and running ones,
    the same start twice, a job id written as a string, two records of one job id, rows with no task."""
    jobs = []
    for n in range(1, rng.randint(2, 8) + 1):
        start = rng.choice([None, T0 + rng.randint(0, 6)])
        status = rng.choice(["done", "done", "queued", "running", "failed"])
        jid = str(n) if rng.random() < 0.1 else n
        jobs.append({"job_id": jid, "status": status, "timings": {} if start is None else {"dispatched": start}})
        if rng.random() < 0.15:  # Another record of the same job id.
            jobs.append({"job_id": jid, "status": status, "timings": {"backend_started": T0 + rng.randint(0, 6)}})
    rows = []
    for n in range(size):
        role = rng.choice(["user", "user", "assistant", "assistant", "event"])
        job = rng.choice(jobs + [None, {"job_id": 0}])
        rows.append(({"role": role, "n": n}, job, None))
    return rows


class OrderQueuedUsersTest(unittest.TestCase):
    def test_the_queued_message_goes_after_the_reply_it_waited_for(self):
        paired = history(1, 1)
        got = [row.get("message_id") or f"a{row['job_id']}" for row, _, _ in order_queued_users(paired)]
        self.assertEqual(got, ["m1", "a1", "m2", "a2", "m3", "a3"])

    def test_a_supplement_after_the_reply_stays_after_the_moved_row(self):
        first, second = record(1, T0), record(2, T0 + 5)
        paired = [({"role": "user", "message_id": "m1"}, first, None), ({"role": "user", "message_id": "m2"}, second, None),
                  ({"role": "assistant", "job_id": 1}, first, None), ({"role": "user", "message_id": "m3"}, None, None),
                  ({"role": "assistant", "job_id": 2}, second, None)]
        got = [row.get("message_id") or f"a{row['job_id']}" for row, _, _ in order_queued_users(paired)]
        self.assertEqual(got, ["m1", "a1", "m2", "m3", "a2"])

    def test_same_order_as_moving_one_row_at_a_time(self):
        rng = random.Random(20261205)
        for case in range(3000):
            paired = shuffled(rng, rng.randint(0, 24))
            want = [id(entry) for entry in step_by_step(paired)]
            got = [id(entry) for entry in order_queued_users(paired)]
            self.assertEqual(got, want, f"case {case}")

    def test_same_order_on_the_long_histories(self):
        for turns, queued in ((0, 3), (40, 0), (40, 10), (120, 30)):
            paired = history(turns, queued)
            self.assertEqual([id(e) for e in order_queued_users(paired)], [id(e) for e in step_by_step(paired)], (turns, queued))

    def test_500_turns_with_10_queued_take_well_under_50_ms(self):
        paired = history(500, 10)
        order_queued_users(paired)
        took = min(self._took(paired) for _ in range(3))
        self.assertLess(took, 0.05, f"{took * 1000:.1f} ms")

    @staticmethod
    def _took(paired) -> float:
        began = time.perf_counter()
        web_pairing.order_queued_users(paired)
        return time.perf_counter() - began


class WebQuestionContextAndSourceTest(unittest.TestCase):
    def test_web_question_preserves_full_context_beyond_feishu_120_chars(self):
        from covey.cards import question_cards

        long_ctx = (
            "基于四档并发实测：16/32/64/128 档合计约 6.5 小时、占 64 卡；"
            "若增加第 5 档 max（256 并发），单档多耗 3.2 小时与 1.4M token，峰值显存逼近 88%。\n\n"
            "同时 200v200 可覆盖剩余 47 道多容器复杂题，预计额外耗时 4.8 小时。"
        )
        self.assertGreater(len(long_ctx), question_cards.CONTEXT_CHARS)
        # 飞书问题卡保持 120 字单行截断不受影响
        self.assertTrue(question_cards.question_context({"context": long_ctx}).endswith("…"))
        self.assertLessEqual(len(question_cards.question_context({"context": long_ctx})), question_cards.CONTEXT_CHARS)

        row = {
            "token": "tokctx01",
            "topic_id": "lead_topic_1",
            "status": "pending",
            "question_message_id": "om_q_ctx",
            "created_at": "2026-12-12T08:15:00Z",
            "questions": [
                {"id": "tier", "header": "实验档位", "question": "是否加第五档？", "context": long_ctx, "options": []},
            ],
        }
        view = web_pairing.question(row, "lead_topic_1", 3, project="proj1", number=0)
        self.assertIsNotNone(view)
        self.assertEqual(view["questions"][0]["context"], long_ctx)

        # 超出 2000 字上限才安全截断
        huge_ctx = "背" * (web_pairing.WEB_CONTEXT_CHARS + 50)
        clipped = web_pairing.web_question_context({"context": huge_ctx})
        self.assertEqual(len(clipped), web_pairing.WEB_CONTEXT_CHARS)
        self.assertTrue(clipped.endswith("…"))

    def test_web_question_extracts_source_topic_key_from_asking_job_handoff(self):
        src_topic = "2111" + "c" * 28
        lead_topic = "lead" + "d" * 28
        row = {
            "token": "toksrc01",
            "topic_id": lead_topic,
            "status": "pending",
            "question_message_id": "om_q_src",
            "job_id": 16010,
            "created_at": "2026-12-12T08:15:00Z",
            "questions": [{"id": "q1", "question": "怎么定？", "options": []}],
        }
        records = [
            {
                "job_id": 16010,
                "handoff_ref": {"from_room": f"topic:{src_topic}", "kind": "ask_lead", "to_room": "lead:proj1"},
            }
        ]
        view = web_pairing.question(row, lead_topic, 5, project="proj1", number=0, records=records)
        self.assertEqual(view["source_topic_key"], src_topic)

        # 没有来源或指向自身时不附带空字段
        plain = web_pairing.question(row, lead_topic, 5, project="proj1", number=0, records=[{"job_id": 16010}])
        self.assertNotIn("source_topic_key", plain)
        # 问题记录本身没有 source_topic_key 写入方，不走无依据直接字段回退
        unwritten_row = {**row, "source_topic_key": src_topic}
        self.assertNotIn("source_topic_key", web_pairing.question(unwritten_row, lead_topic, 5, project="proj1", number=0, records=[]))
        # 已关闭的问题不附带 source_topic_key，避免 push_question 与全量采集之间 rev 抖动
        answered_row = {**row, "status": "answered", "answers": {"q1": {"answers": ["好"]}}}
        self.assertNotIn("source_topic_key", web_pairing.question(answered_row, lead_topic, 5, project="proj1", number=0, records=records))
        self_ref = web_pairing.question(
            row,
            lead_topic,
            5,
            project="proj1",
            number=0,
            records=[{"job_id": 16010, "handoff_ref": {"from_room": f"topic:{lead_topic}"}}],
        )
        self.assertNotIn("source_topic_key", self_ref)


if __name__ == "__main__":
    unittest.main()
