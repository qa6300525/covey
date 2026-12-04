"""Tests for web workbench idle-topic archiving, gist backfill, keep preferences, and digest undo."""
from __future__ import annotations

import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir, write_topic
from covey.app import web_archive as app_web_archive
from covey.app.digest import Digest
from covey.app.web_collect import Collector, Shared
from covey.app.web_ops import Ops
from covey.cards.digest import ARCHIVE_UNDO_KIND, digest_card, digest_text
from covey.core import memory, topic_gist, topic_pins, web_archive, web_ended
from covey.core.jobs import upsert_job_record
from covey.core.state import DAY, write_json
from covey.feishu.messenger import Voice

CHAT = "oc_dm_owner"
OWNER = "ou_owner_1"


def _buttons(card):
    found = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("type") == "callback" and isinstance(value.get("value"), dict):
                found.append(value["value"])
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(card)
    return found


class WebArchiveTests(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.now = time.time()
        self.jobs = 0

    def make_topic(self, tid: str, number: int, *, title="测试话题", workspace="covey", redaction=False, proxy=False):
        write_topic(
            self.state,
            {
                "chat_id": CHAT,
                "topic_number": number,
                "topic_title": title,
                "workspace_name": workspace,
                "harness_id": "claude",
                **({"redaction": True} if redaction else {}),
                **({"proxy": {"key": "p"}} if proxy else {}),
            },
            topic_id=tid,
        )

    def add_turn(self, tid: str, *, ago: float, status="done", user_text="查一下配置", final_text="已经查清了"):
        self.jobs += 1
        finished = self.now - ago
        upsert_job_record(
            self.state,
            f"job-{self.jobs}",
            job_id=self.jobs,
            status=status,
            chat_id=CHAT,
            topic_id=tid,
            user_text=user_text,
            final_text=final_text,
            sender_id=OWNER,
            message_id=f"om_{self.jobs}",
            created_at=finished - 10,
            updated_at=finished,
            timings={"execution_finished": finished, "delivered": finished},
        )
        return self.jobs

    def mark_seen(self, tid: str, at: float | None = None):
        seen_file = self.state / "topic-seen.json"
        cur = json.loads(seen_file.read_text()) if seen_file.is_file() else {}
        cur[tid] = self.now if at is None else at
        write_json(seen_file, cur)

    def test_candidates_respect_idle_thresholds_pins_unseen_and_keep(self):
        t_short = "a" * 16  # 1 turn, seen, 4 days idle -> archive
        t_long_fresh = "b" * 16  # 3 turns, seen, 4 days idle -> NOT yet (needs 7d)
        t_long_old = "c" * 16  # 3 turns, seen, 8 days idle -> archive
        t_pinned = "d" * 16  # idle 10 days, but pinned -> skip
        t_unseen = "e" * 16  # unseen result 8 days old -> skip (< 14d)
        t_ended = "f" * 16  # web_ended 4 days ago -> archive
        t_revisit = "9" * 16  # idle 8 days, but pending revisit -> skip

        for idx, tid in enumerate((t_short, t_long_fresh, t_long_old, t_pinned, t_unseen, t_ended, t_revisit), 1):
            self.make_topic(tid, idx, title=f"Topic {idx}")

        self.add_turn(t_short, ago=4 * DAY)
        self.mark_seen(t_short)

        for d in (6, 5, 4):
            self.add_turn(t_long_fresh, ago=d * DAY)
        self.mark_seen(t_long_fresh)

        for d in (10, 9, 8):
            self.add_turn(t_long_old, ago=d * DAY)
        self.mark_seen(t_long_old)

        self.add_turn(t_pinned, ago=10 * DAY)
        self.mark_seen(t_pinned)
        topic_pins.set_pin(self.state, CHAT, t_pinned, True, now=self.now - DAY)

        self.add_turn(t_unseen, ago=8 * DAY)
        # With pinned board on, t_unseen has no read receipt in topic-seen.json -> unseen!

        j_end = self.add_turn(t_ended, ago=4 * DAY, status="failed")
        web_ended.mark(self.state, CHAT, t_ended, self.now - 4 * DAY, job=j_end)

        self.add_turn(t_revisit, ago=8 * DAY)
        self.mark_seen(t_revisit)
        write_json(self.state / "revisits" / f"{t_revisit}.json",
                   {"topic_id": t_revisit, "chat_id": CHAT, "state": "pending", "due_at": self.now + 600})

        with mock.patch.dict(os.environ, {"COVEY_PINNED_TOPICS": "1", "COVEY_PINNED_OVERVIEW": "1", "COVEY_REVISIT": "1"}):
            write_json(self.state / "pinned-topics.json", {"schema_version": 1, "chat_id": CHAT, "since": self.now - 20 * DAY,
                                                           "keep_since": self.now - 20 * DAY, "stopped_since": self.now - 20 * DAY})
            found = app_web_archive.candidates(self.state, CHAT, now=self.now)

        got_ids = [row["topic"] for row in found]
        self.assertEqual(set(got_ids), {t_short, t_long_old, t_ended})

    def test_scan_backfills_gist_without_writing_memory_and_unarchives_on_new_turn(self):
        t_normal = "1" * 16
        t_redact = "2" * 16
        self.make_topic(t_normal, 11, title="排查网关超时")
        self.make_topic(t_redact, 12, title="脱敏客户话题", redaction=True)
        self.add_turn(t_normal, ago=8 * DAY, user_text="网关偶发 504 帮我查下", final_text="定位为连接池空闲回收过短，已调至 90s。")
        self.add_turn(t_redact, ago=8 * DAY, user_text="秘密内容", final_text="秘密结论")
        self.mark_seen(t_normal)
        self.mark_seen(t_redact)

        touched = []
        runtime = SimpleNamespace(log=lambda _: None)
        archiver = app_web_archive.WebArchive(runtime, topics=object(), on_touch=touched.append)

        fake_gist_reply = json.dumps({
            "essence": "排查网关偶发 504 超时并调整连接池参数",
            "goal": "定位并消除网关 504 超时",
            "involves": "网关连接池配置",
            "related": [],
        }, ensure_ascii=False)

        asked_prompts = []

        def fake_ask(_sys, prompt, **_kw):
            asked_prompts.append(prompt)
            return json.dumps({"result": fake_gist_reply}, ensure_ascii=False)

        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1", "COVEY_WEB": "1", "COVEY_WEB_ARCHIVE": "1"}), \
                mock.patch("covey.app.track_judge.ask", side_effect=fake_ask):
            batch = archiver.run_scan(self.state, CHAT, by="auto", now=self.now)

        self.assertIsNotNone(batch)
        self.assertEqual(set(batch["topics"]), {t_normal, t_redact})
        self.assertEqual(len(asked_prompts), 1, "Redacted topic must never be sent to gist backfill model")
        saved_gist = topic_gist.gist_of(topic_gist.read(self.state, t_normal))
        self.assertIsNotNone(saved_gist)
        self.assertIn("504", saved_gist["essence"])
        self.assertEqual(topic_gist.gist_of(topic_gist.read(self.state, t_redact)), {})
        # Ensure long-term memory was NOT polluted
        self.assertFalse((self.state / "principles.json").exists())
        self.assertFalse((self.state / "topics" / t_normal / "memory.json").exists())
        self.assertFalse(memory.enabled() and (self.state / "knowledge").exists())

        # Collector pushes archived=True and gist even when COVEY_PROJECT_TIDY is off
        env = SimpleNamespace(state_dir=self.state, topics=SimpleNamespace(harnesses={}, apps={}), runtime=runtime)
        collector = Collector(env, None, runtime.log, shared=Shared())
        with mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_ARCHIVE": "1", "COVEY_PROJECT_TIDY": "off"}):
            collector.look_begins(CHAT, self.now)
            _, items = collector.build(self.state, CHAT, t_normal, self.now)
        topic_item = next(x for x in items if x["type"] == "topic")
        self.assertTrue(topic_item["data"].get("archived"))
        self.assertIn("504", topic_item["data"].get("gist", {}).get("essence", ""))

        # A new turn arrives -> topic automatically unarchives!
        self.add_turn(t_normal, ago=10, user_text="再看一眼新日志", final_text="一切正常")
        with mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_ARCHIVE": "1"}):
            collector.look_begins(CHAT, self.now + 5)
            _, items2 = collector.build(self.state, CHAT, t_normal, self.now + 5)
        topic_item2 = next(x for x in items2 if x["type"] == "topic")
        self.assertNotIn("archived", topic_item2["data"])

    def test_manual_restore_and_digest_undo_record_keep_preference(self):
        t1 = "3" * 16
        self.make_topic(t1, 21, title="保留测试话题")
        self.add_turn(t1, ago=9 * DAY)
        self.mark_seen(t1)

        runtime = SimpleNamespace(
            log=lambda _: None,
            owner_open_id=OWNER,
            access=SimpleNamespace(owner_chat=lambda: CHAT, notify_chat=lambda: CHAT, is_owner=lambda uid: uid == OWNER),
            jobs=SimpleNamespace(topic_jobs=lambda tid, cid: []),
        )
        archiver = app_web_archive.WebArchive(runtime, topics=None)
        batch = archiver.run_scan(self.state, CHAT, by="auto", slot=self.now, now=self.now)
        self.assertIsNotNone(batch)
        self.assertIn(t1, web_archive.active(self.state, CHAT))

        # Render digest card with archive batch and click 撤销
        view = {
            "slot": self.now,
            "since": self.now - 12 * 3600,
            "waiting": [],
            "stale": [],
            "running": [],
            "done": [],
            "archived": {"id": batch["id"], "count": 1, "labels": ["T21"], "state": "done"},
        }
        card = digest_card(view)
        self.assertIn("网页闲置归档", json.dumps(card, ensure_ascii=False))
        self.assertIn("网页闲置归档", digest_text(view))
        undo_btn = next(b for b in _buttons(card) if b.get("kind") == ARCHIVE_UNDO_KIND)
        self.assertEqual(undo_btn["id"], batch["id"])

        patched_cards = []
        messenger = SimpleNamespace(patch_card=lambda _prof, _mid, c: (patched_cards.append(c) or True))
        dig = Digest(runtime, messenger, Voice("Bot", "COVEY"))
        dig.archiver = archiver
        ctx = SimpleNamespace(state_dir=self.state, profile="default")
        write_json(dig.path(ctx), {"schema_version": 1, "sent": {"om_digest_1": {"slot": self.now, "view": view}}})

        dig.archive_undone(ctx, "om_digest_1", batch["id"])
        self.assertEqual(len(patched_cards), 1)
        self.assertIn("已撤销本次归档", json.dumps(patched_cards[0], ensure_ascii=False))
        self.assertEqual(web_archive.active(self.state, CHAT), {})
        self.assertIn(t1, web_archive.read_chat(self.state, CHAT)["keep"])

        # Subsequent automatic scan skips t1 because it is in keep!
        later = self.now + 2 * DAY
        self.assertEqual(app_web_archive.candidates(self.state, CHAT, now=later), [])

        # Owner manually archives via web_ops -> overrides keep, then manually restores with reason -> records lesson
        env = SimpleNamespace(state_dir=self.state, runtime=runtime, topics=SimpleNamespace(target=lambda *_: None), web_archive=archiver)
        ops = Ops(env)
        st1, msg1 = ops.run({"op_id": "op1", "kind": "topic_archive", "topic_key": t1, "payload": {"archived": True}})
        self.assertEqual(st1, "done")
        self.assertIn("已归档", msg1)
        self.assertIn(t1, web_archive.active(self.state, CHAT))

        st2, msg2 = ops.run({"op_id": "op2", "kind": "topic_archive", "topic_key": t1,
                             "payload": {"archived": False, "why": "线上值班排障话题一直留着"}})
        self.assertEqual(st2, "done")
        self.assertIn("不再自动归档", msg2)
        chat_view = web_archive.read_chat(self.state, CHAT)
        self.assertIn(t1, chat_view["keep"])
        self.assertEqual(chat_view["lessons"][-1]["text"], "线上值班排障话题一直留着")


    def test_lesson_filter_and_web_ops_scan_undo_and_patch_topic(self):
        t_keep_by_lesson = "4" * 16
        t_arch = "5" * 16
        self.make_topic(t_keep_by_lesson, 31, title="线上值班巡检排障", workspace="ops")
        self.make_topic(t_arch, 32, title="临时查一下正则语法", workspace="covey")
        self.add_turn(t_keep_by_lesson, ago=9 * DAY, user_text="线上值班巡检排障")
        self.add_turn(t_arch, ago=9 * DAY, user_text="临时查一下正则语法")
        self.mark_seen(t_keep_by_lesson)
        self.mark_seen(t_arch)

        # Seed a lesson via restore reason on another dummy topic
        t_seed = "6" * 16
        self.make_topic(t_seed, 30, title="旧值班")
        self.add_turn(t_seed, ago=9 * DAY)
        web_archive.set_archived(self.state, CHAT, t_seed, False, why="值班巡检类话题一直保留不归档", now=self.now)

        runtime = SimpleNamespace(
            log=lambda _: None,
            owner_open_id=OWNER,
            access=SimpleNamespace(owner_chat=lambda: CHAT, notify_chat=lambda: CHAT, is_owner=lambda uid: uid == OWNER),
            jobs=SimpleNamespace(topic_jobs=lambda tid, cid: []),
        )
        archiver = app_web_archive.WebArchive(runtime, topics=SimpleNamespace(apps={}))
        env = SimpleNamespace(state_dir=self.state, runtime=runtime, topics=SimpleNamespace(apps={}, target=lambda *_: None),
                              web_archive=archiver)
        ops = Ops(env)

        def fake_judge(system, prompt, **_kw):
            if "keep" in system:
                data = json.loads(prompt)
                keep_idx = [row["index"] for row in data["candidates"] if "值班" in row["title"]]
                return json.dumps({"result": json.dumps({"keep": keep_idx})})
            return json.dumps({"result": json.dumps({"essence": "查询正则语法示例", "goal": "弄清正则写法", "involves": "正则", "related": []})})

        with mock.patch("covey.app.track_judge.ask", side_effect=fake_judge):
            st, msg = ops.run({"op_id": "scan1", "kind": "topic_archive", "payload": {"scan": True}})

        self.assertEqual(st, "done")
        self.assertIn("T32", msg)
        self.assertNotIn("T31", msg)
        active_now = web_archive.active(self.state, CHAT)
        self.assertIn(t_arch, active_now)
        self.assertNotIn(t_keep_by_lesson, active_now)

        # Undo batch via web_ops
        batch_id = active_now[t_arch]["batch"]
        st_undo, msg_undo = ops.run({"op_id": "undo1", "kind": "topic_archive", "payload": {"undo_batch": batch_id}})
        self.assertEqual(st_undo, "done")
        self.assertIn("已撤销归档", msg_undo)
        self.assertEqual(web_archive.active(self.state, CHAT), {})
        self.assertIn(t_arch, web_archive.read_chat(self.state, CHAT)["keep"])

        # Fallback daily check when COVEY_DIGEST_TIMES is unset
        from covey.app import digest as digest_mod
        from covey.core import env as cenv
        t_daily = "7" * 16
        self.make_topic(t_daily, 33, title="兜底日扫测试")
        self.add_turn(t_daily, ago=9 * DAY)
        self.mark_seen(t_daily)
        with (
            mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_ARCHIVE": "1", "COVEY_DIGEST_TIMES": ""}),
            mock.patch("covey.app.track_judge.ask", side_effect=fake_judge),
        ):
            self.assertEqual(digest_mod.parse_times(cenv.get("COVEY_DIGEST_TIMES", "").strip()), [])
            b2 = archiver.maybe_daily(self.state, CHAT, now=self.now + 2 * DAY)
            self.assertIsNotNone(b2)
            self.assertIn(t_daily, web_archive.active(self.state, CHAT))


if __name__ == "__main__":
    unittest.main()
