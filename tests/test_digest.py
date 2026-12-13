"""早晚汇总 (app/panels/digest.py, cards/digest.py): configured via main-thread.json ``digest_times`` (default 09:30,21:30); which time is due
(across midnight, within the catch-up hour, each once), what the three parts list, nothing sent when all are empty,
each part cut at SHOWN rows, a send retried with the same key and given up; the topics taken off the board left out,
the questions waiting over a day as 手上的事's line with its button 这些都不用回答了 (only while it takes effect), and
its click taking them off and turning that line grey on the digest card; the bot menu's 看板, the same card at any
time, folding in place on a second click, without touching digest.json."""
from __future__ import annotations

import datetime
import json
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir, write_topic
from support.world import UnifiedCase
from covey.app.panels import digest, overview, pins
from covey.app.panels.digest import (CATCH_UP, RECORD, ZONE, Digest, collect, due, parse_times, since_of,
                                       slots, taken_off)
from covey.cards.board import OPEN_KIND, board_card
from covey.cards.digest import SHOWN, digest_card, digest_text
from covey.cards.overview import DISMISS, UNDO
from covey.core import butler_settings
from covey.core.jobs import upsert_job_record
from covey.core.butler import butler_topic_id
from covey.core.state import write_json, write_private_text
from covey.core.topic_seen import PINNED_TOPICS_ENV
from covey.feishu.messenger import Voice

CHAT = "oc_dm"
ON = {overview.ENV: "1", PINNED_TOPICS_ENV: "1"}  # 手上的事 and the board: 这些都不用回答了 takes effect.


def at(day, hour, minute, second=0):
    """Epoch seconds of 2026-11-<day> hour:minute at UTC+8."""
    return datetime.datetime(2026, 11, day, hour, minute, second, tzinfo=ZONE).timestamp()


def texts(card):
    return [element.get("content", "") for element in card["body"]["elements"]]


def words(card):
    """Every Markdown of ``card`` at any depth, in order (a topic row's lines sit inside it)."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("tag") == "markdown":
                found.append(value.get("content", ""))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(card["body"]["elements"])
    return found


def texts_of(element):
    """Every Markdown inside ``element``, joined."""
    return "\n".join(words({"body": {"elements": [element]}}))


def badges(card):
    """The T numbers of the topic badges on ``card`` (cards/ui.py topic_badge), in order."""
    return [text.removeprefix("<font color='white'>**").removesuffix("**</font>") for text in words(card)
            if text.startswith("<font color='white'>**T")]


def buttons(card):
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


class TimeTests(unittest.TestCase):
    def test_parse_sorts_drops_repeats_and_logs_what_is_not_a_time(self):
        logs = []
        self.assertEqual(parse_times("23:30, 09:30,9:30,,bad,24:00,12:60", logs.append), [570, 1410])
        self.assertEqual(len(logs), 3)
        self.assertEqual(parse_times(""), [])

    def test_due_once_within_the_catch_up_hour(self):
        times = [570, 1410]  # 09:30, 23:30
        self.assertEqual(due(times, at(8, 9, 30), None), at(8, 9, 30))
        self.assertEqual(due(times, at(8, 10, 29), None), at(8, 9, 30))  # The Bridge was stopped at 09:30.
        self.assertIsNone(due(times, at(8, 9, 30) + CATCH_UP + 1, None))  # Too late: skipped.
        self.assertIsNone(due(times, at(8, 9, 45), at(8, 9, 30)))  # Sent already.
        self.assertEqual(due(times, at(8, 23, 31), at(8, 9, 30)), at(8, 23, 30))
        self.assertIsNone(due(times, at(8, 9, 29), at(7, 23, 30)))

    def test_across_midnight(self):
        self.assertEqual(due([1410], at(9, 0, 15), at(7, 23, 30)), at(8, 23, 30))
        self.assertEqual(slots([1410], at(9, 0, 15))[-2:], [at(7, 23, 30), at(8, 23, 30)])
        self.assertEqual(due([5], at(9, 0, 6), None), at(9, 0, 5))

    def test_done_starts_at_the_time_before_or_the_last_sent_when_times_were_missed(self):
        times = [570, 1410]
        self.assertEqual(since_of(times, at(8, 23, 30), at(8, 9, 30)), at(8, 9, 30))
        self.assertEqual(since_of(times, at(8, 9, 30), at(7, 23, 30)), at(7, 23, 30))
        self.assertEqual(since_of(times, at(8, 23, 30), at(7, 9, 30)), at(7, 9, 30))  # Two missed.
        self.assertEqual(since_of(times, at(8, 23, 30), at(1, 9, 30)), at(8, 23, 30) - digest.LOOKBACK)
        self.assertEqual(since_of([570], at(8, 9, 30), None), at(7, 9, 30))


class Records:
    """Topics, questions and jobs written as the Bridge writes them, for ``collect`` at the real time (board_read.read
    reads jobs by when their record was written)."""

    def setUp(self):
        self.state = state_dir(self)
        self.now = time.time()

    def topic(self, topic_id, number):
        write_topic(self.state, {"topic_number": number}, topic_id=topic_id)
        write_private_text(self.state / "topics" / topic_id / "history.jsonl",
                           json.dumps({"role": "user", "display_content": f"话题 {number}"}) + "\n")

    def job(self, key, job_id, status, topic, **fields):
        upsert_job_record(self.state, key, job_id=job_id, status=status, chat_id=CHAT, topic_id=topic,
                          card_message_id=f"om_{key}", harness_id="claude", **fields)

    def question(self, token, topic, asked_at, text="要不要做？"):
        write_private_text(self.state / "questions" / (token + ".json"), json.dumps({
            "token": token, "topic_id": topic, "chat_id": CHAT, "job_id": 9, "status": "pending",
            "created_at": asked_at, "question_message_id": f"om_{token}", "questions": [{"question": text}]}))

    def launch(self, topic, status="ready"):
        """``topic``'s launch card (app/launch/launch.py): a task waiting for 开始 is 等我 only with one that can start it."""
        write_private_text(self.state / "launch-forms" / f"form-{topic}.json", json.dumps({
            "topic_id": topic, "chat_id": CHAT, "status": status, "message_id": f"om_launch_{topic}"}))


class CollectTests(Records, unittest.TestCase):
    def test_three_parts(self):
        now, slot, since = self.now, self.now - 60, self.now - 12 * 3600
        for number, topic in enumerate(("ask", "start", "run", "seen", "unseen", "old", "again"), 401):
            self.topic(topic, number)
        self.question("q1", "ask", now - 600, "用表格吗？")
        self.job("j-start", 1, "waiting_workspace", "start", timings={"received": now - 120})
        self.launch("start")
        self.job("j-run", 2, "running", "run", phase="跑测试", timings={"backend_started": now - 300})
        self.job("j-run-next", 3, "queued", "run")
        self.job("j-seen", 4, "done", "seen", timings={"backend_started": now - 7200, "execution_finished": now - 3600})
        self.job("j-unseen", 5, "failed", "unseen",
                 timings={"backend_started": now - 1900, "execution_finished": now - 1800})
        self.job("j-old", 6, "done", "old", timings={"execution_finished": since - 60})  # Before the last digest.
        self.job("j-again", 7, "done", "again", timings={"execution_finished": now - 900})
        self.job("j-again2", 8, "running", "again", timings={"backend_started": now - 30})  # Runs again: 在做.
        self.job("j-late", 10, "done", "old", timings={"execution_finished": now - 10})  # After this digest's time.
        self.job("j-main", 9, "done", butler_topic_id(CHAT), timings={"execution_finished": now - 100})
        write_json(self.state / "topic-seen.json", {"seen": now - 3000})
        view = collect(self.state, CHAT, slot, since, now)
        # The newest first, a question or a task waiting for 开始 alike (core/board_read.py waits).
        self.assertEqual([(row["label"], row["state"], row["took"]) for row in view["waiting"]],
                         [("T402", "等你开工", "等了 2分00秒"), ("T401", "等你：用表格吗？", "等了 10分00秒")])
        self.assertEqual([(row["label"], row["state"], row["took"]) for row in view["running"]],
                         [("T407", "在做", "已运行 30秒"), ("T403", "跑测试", "已运行 5分00秒")])
        self.assertEqual([(row["label"], row["state"], row["took"], row["seen"]) for row in view["done"]],
                         [("T405", "停住了", "用时 1分40秒", False), ("T404", "做完", "用时 1小时0分", True)])
        self.assertEqual(view["waiting"][1]["title"], "话题 401")
        # Each 等我 keeps the card it is acted on: the question card, the launch card (core/board_read.py waits).
        self.assertEqual([(row["kind"], row["card"]) for row in view["waiting"]],
                         [("start", "om_launch_start"), ("question", "om_q1")])


    def test_a_task_the_owner_stopped_reads_已停止_in_the_words_of_turn_words_and_never_做完(self):
        """Acceptance 2026-11-17: a stopped T3 read 做完 · 用时 40秒. A stopped task (its card's stop, or the lead's stop of a
        topic that waited for an answer: app/project/project_tools.py project_topic_stop) is ``cancelled`` and reads as turn_words says."""
        from covey.core import turn_words
        now = self.now
        for number, topic in enumerate(("stopped", "waited", "queued"), 421):
            self.topic(topic, number)
        ran = {"backend_started": now - 100, "execution_finished": now - 60}
        self.job("j-stopped", 1, "cancelled", "stopped", cancel_requested_by="card", timings=ran)
        self.job("j-waited", 2, "cancelled", "waited", status_message="负责人按主人的意思停了这个话题", timings=ran)
        self.job("j-queued", 3, "cancelled", "queued", timings={"received": now - 100})  # Never ran: not a result.
        view = collect(self.state, CHAT, now - 10, now - 3600, now)
        rows = {row["label"]: row for row in view["done"]}
        self.assertEqual(set(rows), {"T421", "T422"})
        for row in rows.values():
            self.assertEqual(row["state"], turn_words.STATES["cancelled"])
            self.assertEqual(row["state"], "已停止")

    def test_a_day_old_question_is_on_the_stale_line_not_its_own_row(self):
        now = self.now
        for number, topic in enumerate(("day", "over", "start"), 411):
            self.topic(topic, number)
        self.question("q-day", "day", now - pins.QUESTION_AGE)  # Exactly a day: still a row, as on the board.
        self.question("q-over", "over", now - pins.QUESTION_AGE - 1)  # Just over: the line.
        # A task waiting for 开始 as long goes on the line too: 等我 has one rule of age (core/board_read.py waits).
        self.job("j-start", 1, "waiting_workspace", "start", timings={"received": now - 3 * 86400})
        self.launch("start")
        view = collect(self.state, CHAT, now, now - 3600, now)
        self.assertEqual([row["label"] for row in view["waiting"]], ["T411"])
        self.assertEqual([(row["topic"], row["label"]) for row in view["stale"]], [("over", "T412"), ("start", "T413")])
        self.assertFalse(view["dismissable"])  # Board off: the line without its button.

    def test_the_topics_taken_off_the_board_are_in_no_part(self):
        now = self.now
        for number, topic in enumerate(("ask", "old", "run", "done", "kept"), 421):
            self.topic(topic, number)
        write_json(self.state / pins.RECORD, {"schema_version": 1, "since": now - 7 * 86400})
        self.question("q-ask", "ask", now - 600)
        self.question("q-old", "old", now - 2 * 86400)
        self.job("j-run", 1, "running", "run", timings={"backend_started": now - 300})
        self.job("j-done", 2, "done", "done", timings={"execution_finished": now - 900})
        self.question("q-kept", "kept", now - 3 * 86400)
        pins.dismiss(self.state, CHAT, ["ask", "old", "run", "done"], now - 60, "waiting")
        with mock.patch.dict(os.environ, ON):  # board=True: 手上的事 and the board are on (overview.dismissable).
            view = collect(self.state, CHAT, now, now - 3600, now, board=True)
            self.assertEqual((view["waiting"], view["running"], view["done"]), ([], [], []))
            self.assertEqual([row["topic"] for row in view["stale"]], ["kept"])
            self.assertTrue(view["dismissable"])
            # The same reading as the board's: a question asked after the topic was taken off brings it back.
            self.question("q-ask2", "ask", now - 30)
            self.assertEqual([row["label"] for row in collect(self.state, CHAT, now, now - 3600, now,
                                                              board=True)["waiting"]], ["T421"])
        # 手上的事 or the board off: what was taken off stays off (the page's and the butler's 不管了 work without the board);
        # only the line's button is not drawn.
        view = collect(self.state, CHAT, now, now - 3600, now)
        self.assertEqual(sorted(row["topic"] for row in view["stale"]), ["kept"])
        self.assertEqual(view["running"], [])
        self.assertFalse(view["dismissable"])


class FakeMessenger:
    def __init__(self):
        self.sends, self.ok = [], True

    def send_message(self, profile, chat, text, key, *, voice, card=None, on_card=None, **_):
        self.sends.append({"chat": chat, "key": key, "card": card, "text": text})
        if self.ok and on_card:
            on_card("om_digest")
        return self.ok


class TickTests(Records, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ctx = SimpleNamespace(state_dir=self.state, profile="test-bot")
        self.logs = []
        self.runtime = SimpleNamespace(log=self.logs.append, shutdown=threading.Event(),
                                       access=SimpleNamespace(owner_chat=lambda: CHAT, notify_chat=lambda: CHAT))
        self.messenger = FakeMessenger()
        self.feature = self.bridge()
        # The real time as the digest time's: board_read.read reads by when records were written.
        local = datetime.datetime.fromtimestamp(self.now, ZONE)
        self.slot = local.replace(second=0, microsecond=0).timestamp()
        self.times = [local.hour * 60 + local.minute]

    def bridge(self):
        feature = Digest(self.runtime, self.messenger, Voice("lark-bridge", "LARK_BRIDGE"))
        feature.link = lambda ctx, chat, text, cards=None: "\n".join(f"[{label}](https://link/{label})" for label in text.split("\n"))
        feature.url = lambda ctx, topic, card="": f"https://link/{topic}"  # Each row's link (Digest.link_rows), no Feishu read.
        return feature

    def record(self):
        return json.loads((self.state / RECORD).read_text())

    def test_nothing_to_list_sends_nothing_and_the_time_is_done(self):
        self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        self.assertEqual(self.messenger.sends, [])
        self.assertEqual(self.record()["last_slot"], self.slot)

    def test_sent_once_with_links_and_not_again_after_a_restart(self):
        self.topic("run", 403)
        self.job("j-run", 2, "running", "run", timings={"backend_started": self.now - 300})
        self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        self.assertEqual(len(self.messenger.sends), 1)
        card = self.messenger.sends[0]["card"]
        # The 看板's topic row (T657 B1): its badge, its state and title, the whole row opening the topic.
        self.assertEqual(badges(card), ["T403"])
        self.assertIn("<font color='blue'>**在做**</font> **话题 403**", "\n".join(words(card)))
        self.assertIn('"default_url": "https://link/run"', json.dumps(card))
        self.assertEqual(self.record()["message_id"], "om_digest")
        self.feature.tick(self.ctx, self.times, now=self.slot + 40)
        self.feature = self.bridge()
        self.feature.tick(self.ctx, self.times, now=self.slot + 80)
        self.assertEqual(len(self.messenger.sends), 1)

    def test_each_part_is_cut_and_says_how_many_more(self):
        for number in range(SHOWN + 3):
            self.topic(f"t{number}", 500 + number)
            self.job(f"j{number}", number + 1, "running", f"t{number}", timings={"backend_started": self.now - number})
        self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        card = self.messenger.sends[0]["card"]
        self.assertIn(f"**在做**  <font color='grey'>{SHOWN + 3}</font>", texts(card))
        self.assertEqual(len(badges(card)), SHOWN)
        more = [line for line in texts(card) if line.startswith("<font color='grey'>另有 3 个：")]
        self.assertEqual(len(more), 1)

    def test_only_old_questions_is_sent_with_the_line(self):
        self.topic("old", 404)
        self.question("q-old", "old", self.now - 2 * 86400)
        with mock.patch.dict(os.environ, ON):
            self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        card = self.messenger.sends[0]["card"]
        self.assertIn("另有 1 个等了一天以上：[T404](https://link/old)", json.dumps(card, ensure_ascii=False))
        self.assertEqual(buttons(card), [{"kind": DISMISS, "topics": ["old"], "from": "digest"}])
        self.assertIn("另有 1 个等了一天以上", self.messenger.sends[0]["text"])
        saved = self.record()["sent"]["om_digest"]
        self.assertEqual(saved["slot"], self.slot)
        self.assertEqual([row["topic"] for row in saved["view"]["stale"]], ["old"])

    def test_its_band_counts_what_asks_for_him_as_the_board_does(self):
        """B1 (T657): the 早晚汇总 is the 看板's look and its count: a turn that stopped is listed and counted however long before
        the digest before it ended (core/board_read.py Asks), so its 要你处理 and the 看板's are one number at the same time;
        a row's link is read before the card is built (Digest.link_rows); the 看板's own 检查并继续 is not on it."""
        self.topic("old", 405)
        self.job("j-old", 3, "failed", "old", failure_code="root_failed",
                 timings={"backend_started": self.now - 2 * 86400 - 60, "execution_finished": self.now - 2 * 86400})
        self.topic("run", 403)
        self.job("j-run", 2, "running", "run", timings={"backend_started": self.now - 300})
        self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        card = self.messenger.sends[0]["card"]
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn("**1**</font> **件事**", text)  # The stop of two days ago.
        self.assertIn("**停住了**  <font color='grey'>1</font>", texts(card))
        self.assertIn('"default_url": "https://link/old"', text)
        self.assertNotIn("bridge_board_recover", text)  # A record of its time: 去任务卡 alone.
        self.assertNotIn("recover", json.dumps(self.record()["sent"]["om_digest"]["view"]))
        board = self.feature.board_view(self.ctx, CHAT, self.now)
        self.assertIn("**1**</font> **件事**", json.dumps(board_card(board), ensure_ascii=False))

    def test_a_project_a_guard_paused_and_a_proposal_waiting_are_on_it_as_on_the_board(self):
        """B1, B3 (T657): what 要你处理 counts beyond the topics is on the 早晚汇总 too: a project a guard paused under 停住了 (继续
        is on the 看板), a proposal of 整理专项 under 等你 without its buttons (decided on its card or the 看板)."""
        from covey.core import project_proposals as tidy, projects
        record = projects.new_record(chat_id=CHAT, name="把订单库迁到新集群", goal="周末前切完")
        projects.create(self.state, {**record, "state": projects.PAUSED, "state_reason": "tokens"})
        for topic, number in (("a1" * 8, 406), ("b2" * 8, 407)):
            self.topic(topic, number)
        proposal = tidy.new_proposal(tidy.CREATE, topics=["a1" * 8, "b2" * 8], name="迁库收尾")
        proposal["card"] = {"message_id": "om_proposal"}
        tidy.put_proposal(self.state, proposal)
        with mock.patch.dict(os.environ, {projects.ENV: "1", tidy.ENV: "suggest"}):
            self.feature.tick(self.ctx, self.times, now=self.slot + 5)
        card = self.messenger.sends[0]["card"]
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn("**2**</font> **件事**", text)
        self.assertIn("专项「把订单库迁到新集群」", text)
        self.assertIn("token 用完了；打开专项卡，直接回复负责人或点暂停卡的「继续」", text)
        self.assertIn("「迁库收尾」", text)
        self.assertIn("在它的提议卡或菜单「看板」上定", text)
        self.assertEqual([value for value in buttons(card) if "proposal" in value], [])

    def test_the_web_page_s_link_is_on_its_last_line_only_once_its_address_is_set(self):
        """B9 (T657): 打开 Covey with COVEY_WEB=1 and the config's ``page_url``; without, the card is as it was."""
        import tempfile
        from pathlib import Path
        from covey.core import web_sync
        self.topic("run", 403)
        self.job("j-run", 2, "running", "run", timings={"backend_started": self.now - 300})
        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / "web.json"
        config.write_text(json.dumps({"page_url": "https://example.invalid/app/x"}))
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(config)}):
            self.feature.tick(self.ctx, self.times, now=self.slot + 5)
            board = self.feature.board_view(self.ctx, CHAT, self.now)
        self.assertIn('"default_url": "https://example.invalid/app/x/"', json.dumps(self.messenger.sends[0]["card"]))
        self.assertEqual(board["web"], "https://example.invalid/app/x")
        drawn_board = json.dumps(board_card(board), ensure_ascii=False)
        self.assertIn("打开 Covey", drawn_board)
        self.assertIn('"default_url": "https://example.invalid/app/x/"', drawn_board)
        plain = self.feature.board_view(self.ctx, CHAT, self.now)
        self.assertNotIn("web", plain)
        self.assertNotIn("打开 Covey", json.dumps(board_card(plain), ensure_ascii=False))

    def test_a_send_that_fails_is_tried_again_with_the_same_key_then_given_up(self):
        self.topic("run", 403)
        self.job("j-run", 2, "running", "run", timings={"backend_started": self.now - 300})
        self.messenger.ok = False
        for second in (5, 30, 70, 140, 210, 280):
            self.feature.tick(self.ctx, self.times, now=self.slot + second)
        self.assertEqual(len(self.messenger.sends), digest.SEND_TRIES)
        self.assertEqual(len({send["key"] for send in self.messenger.sends}), 1)
        self.assertEqual(len({json.dumps(send["card"]) for send in self.messenger.sends}), 1)
        self.assertEqual(self.record()["last_slot"], self.slot)
        self.assertIsNone(self.record()["pending"])


class CardTests(unittest.TestCase):
    def test_empty_parts_are_left_out_and_seen_rows_are_folded(self):
        """The 看板's look (T657 B1): the band first, each part only when it has rows; a result seen is in the folded 做完."""
        row = {"label": "T1", "title": "a", "state": "做完", "took": "用时 5秒", "seen": True}
        card = digest_card({"slot": at(8, 9, 30), "since": at(7, 23, 30), "waiting": [], "running": [],
                            "done": [row]})
        self.assertEqual(card["body"]["elements"][0]["border_color"], "band-line")  # The conclusion band.
        self.assertIn("要你处理 · 09:30", texts_of(card["body"]["elements"][0]))
        self.assertIn("**暂无待处理**", texts_of(card["body"]["elements"][0]))
        headings = [line for line in texts(card) if line.startswith("**")]
        self.assertEqual(headings, [])  # No 等你, 停住了, 有结果没看 or 在做 heading: none of them has a row.
        fold = next(element for element in card["body"]["elements"] if element.get("element_id") == "board_done")
        self.assertEqual(fold["header"]["title"]["content"], "23:30 以来做完的话题 1 个，都看过了")
        self.assertIn("T1 a <font color='grey'>· 做完 · 用时 5秒</font>", words(card))


    def stale_view(self, **fields):
        return {"slot": at(8, 9, 30), "since": at(7, 23, 30), "waiting": [], "running": [], "done": [],
                "stale": [{"topic": "t1", "label": "T1", "title": "a"}, {"topic": "t2", "label": "T2", "title": "b"}],
                **fields}

    def test_the_stale_line_has_its_button_only_while_it_takes_effect(self):
        card = digest_card(self.stale_view(dismissable=True))
        self.assertIn("**等你**  <font color='grey'>2</font>", texts(card))
        self.assertEqual(buttons(card), [{"kind": DISMISS, "topics": ["t1", "t2"], "from": "digest"}])
        card = digest_card(self.stale_view(dismissable=False))
        self.assertEqual(buttons(card), [])
        self.assertIn("<font color='grey'>另有 2 个等了一天以上：T1、T2</font>", texts(card))

    def test_once_taken_off_the_line_is_grey_without_the_button(self):
        view = digest.cleared(self.stale_view(dismissable=True), {"t1", "t2"})
        card = digest_card(view)
        self.assertEqual(buttons(card), [])
        # The ones taken off count no more: the part and the header drop them (2026-11-09).
        self.assertIn("**等你**  <font color='grey'>0</font>", texts(card))
        self.assertNotIn("等你", json.dumps(card["header"], ensure_ascii=False))
        self.assertIn("2 等你", json.dumps(digest_card(self.stale_view(dismissable=True))["header"], ensure_ascii=False))
        self.assertIn("<font color='grey'>已撤下 2 个：T1、T2</font>", texts(card))
        self.assertIn("已撤下 2 个：T1、T2", digest_text(view))
        self.assertIsNone(digest.cleared(view, {"t1"}))  # Nothing of theirs left on it.

    def test_the_line_has_undo_only_for_a_click_that_says_what_it_took_and_undone_is_its_inverse(self):
        taken = digest.cleared(self.stale_view(dismissable=True), {"t1", "t2"}, 50.0)
        card = digest_card(taken)
        self.assertEqual(buttons(card), [{"kind": UNDO, "taken": {"t1": 50.0, "t2": 50.0}, "from": "digest"}])
        self.assertIn("已撤下 2 个：T1、T2", json.dumps(card, ensure_ascii=False))
        back = digest.undone(taken, {"t1"}, {"t1", "t2"})  # One of the two put back (an older view saved no ats: none).
        self.assertEqual(([row["topic"] for row in back["stale"]], back["cleared"], back["cleared_taken"]),
                         (["t1"], ["T2"], {"t2": 50.0}))
        whole = digest.undone(taken, {"t1", "t2"}, {"t1"})  # t2 was answered since: not listed again.
        self.assertEqual(([row["topic"] for row in whole["stale"]], any(key in whole for key in ("cleared", "cleared_taken"))),
                         (["t1"], False))
        self.assertIsNone(digest.undone(digest.cleared(self.stale_view(), {"t1"}), {"t1"}, {"t1"}))  # No ats saved.
        self.assertIsNone(digest.undone(taken, {"t9"}, {"t9"}))

    def test_a_view_saved_by_an_older_release_is_drawn_in_the_same_look(self):
        """A view saved before the 看板's look (这些都不用回答了 and 记下 redraw a card from it): its link in its label, a state and
        a time in place of a line and figures, no tone. Drawn as a view of now is (T657 B1)."""
        row = {"label": "T1", "title": "a", "state": "在做", "took": "", "seen": False}
        card = digest_card({"slot": at(8, 9, 30), "since": at(7, 23, 30), "waiting": [], "running": [row],
                            "done": []})
        self.assertIn("**在做**  <font color='grey'>1</font>", texts(card))
        self.assertEqual(badges(card), ["T1"])
        self.assertIn("<font color='blue'>●</font> <font color='blue'>**在做**</font> **a**", words(card))  # No line: its
        # state's words were the state's word alone.
        old = {"slot": at(8, 9, 30), "since": at(7, 23, 30), "running": [],
               "waiting": [{"label": "[T2](https://link/2)", "title": "b", "state": "等你：用表格吗？", "took": "等了 3分00秒"}],
               "done": [{"label": "T3", "title": "c", "state": "失败", "took": "用时 5秒"}]}
        card = digest_card(old)
        self.assertEqual(badges(card), ["T2", "T3"])
        self.assertIn('"default_url": "https://link/2"', json.dumps(card))  # Its link out of its label.
        self.assertIn("**停住了**  <font color='grey'>1</font>", texts(card))  # An old word read as the state it says.
        self.assertIn("要你定：用表格吗？", "\n".join(words(card)))  # A question as the 看板 says it.
        self.assertIn("**2**</font> **件事**", json.dumps(card, ensure_ascii=False))



class SwitchTests(UnifiedCase):
    def test_worker_is_always_started_and_times_follow_settings(self):
        self.assertIn("digest", dict(self.app.worker_targets()))
        self.assertEqual(digest.configured(state_dir=self.ctx.state_dir), [570, 1290])
        butler_settings.update(self.ctx.state_dir, digest_times="08:00,22:00")
        self.assertEqual(digest.configured(state_dir=self.ctx.state_dir), [480, 1320])
        butler_settings.update(self.ctx.state_dir, digest_times="off")
        self.assertEqual(digest.configured(state_dir=self.ctx.state_dir), [])


class ClickTests(UnifiedCase):
    """这些都不用回答了 on the digest card: 手上的事's click, then the digest card redrawn from its saved view."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        messenger = self.app.messenger
        messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_index1"))
        messenger.put_card = mock.Mock(return_value={"code": 0})
        messenger.pin = mock.Mock(return_value=True)
        messenger.unpin = mock.Mock(return_value=True)
        messenger.pin_info = mock.Mock(return_value={"create_time": "1"})
        messenger.patch_card = mock.Mock(return_value=True)
        self.app.runtime.access.remember_owner_chat(CHAT)
        write_topic(self.state, {"topic_number": 404}, topic_id="old")
        write_private_text(self.state / "questions" / "q-old.json", json.dumps({  # Still pending: stays taken off.
            "token": "q-old", "topic_id": "old", "chat_id": CHAT, "job_id": 9, "status": "pending",
            "created_at": time.time() - 2 * 86400, "question_message_id": "om_q-old", "questions": []}))
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        self.view = {"slot": 1.0, "since": 0.0, "waiting": [], "running": [], "done": [], "dismissable": True,
                     "stale": [{"topic": "old", "label": "[T404](https://link/T404)", "title": "a"}]}
        self.value = buttons(digest_card(self.view))[0]

    def click(self, value, message="om_digest"):
        self.app.handle_card_action_event({"event_id": "c1", "operator_id": "owner", "chat_id": CHAT,
                                           "message_id": message, "action_value": value}, self.ctx)

    def test_the_topics_are_taken_off_and_both_cards_change(self):
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": self.view}}})
        self.click(self.value)
        self.assertEqual(list(json.loads((self.state / pins.RECORD).read_text())["dismissed"]), ["old"])
        self.assertTrue(self.app.messenger.create_and_send_card.called)  # 手上的事 drawn after the click.
        message, card = self.app.messenger.patch_card.call_args.args[1:]
        self.assertEqual(message, "om_digest")
        at = json.loads((self.state / pins.RECORD).read_text())["dismissed"]["old"]["at"]
        self.assertEqual(buttons(card), [{"kind": UNDO, "taken": {"old": at}, "from": "digest"}])  # 撤销.
        self.assertIn("已撤下 1 个：[T404](https://link/T404)", json.dumps(card, ensure_ascii=False))
        saved = json.loads((self.state / RECORD).read_text())["sent"]["om_digest"]["view"]
        self.assertEqual((saved["stale"], saved["cleared"]), ([], ["[T404](https://link/T404)"]))

    def test_undo_puts_the_old_question_back_on_the_card_and_on_the_board(self):
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": self.view}}})
        self.click(self.value)
        undo, = [v for v in buttons(self.app.messenger.patch_card.call_args.args[2]) if v["kind"] == UNDO]
        self.click(undo)
        self.assertEqual(json.loads((self.state / pins.RECORD).read_text())["dismissed"], {})
        message, card = self.app.messenger.patch_card.call_args.args[1:]
        self.assertEqual(buttons(card), [self.value])  # The line of old questions and its 不管了 again, no 已撤下.
        self.assertNotIn("已撤下", json.dumps(card, ensure_ascii=False))
        saved = json.loads((self.state / RECORD).read_text())["sent"]["om_digest"]["view"]
        self.assertEqual(([row["topic"] for row in saved["stale"]], "cleared" in saved, "cleared_taken" in saved),
                         (["old"], False, False))

    def test_undo_after_the_question_was_answered_leaves_the_line_gone_and_nothing_back(self):
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": self.view}}})
        self.click(self.value)
        undo, = [v for v in buttons(self.app.messenger.patch_card.call_args.args[2]) if v["kind"] == UNDO]
        write_private_text(self.state / "questions" / "q-old.json", json.dumps({
            "token": "q-old", "topic_id": "old", "chat_id": CHAT, "job_id": 9, "status": "answered",
            "created_at": time.time() - 2 * 86400, "question_message_id": "om_q-old", "questions": []}))
        self.click(undo)
        message, card = self.app.messenger.patch_card.call_args.args[1:]
        self.assertEqual(buttons(card), [])  # Not listed again: nothing waits on it.
        self.assertNotIn("另有", json.dumps(card, ensure_ascii=False))
        self.assertNotIn("已撤下", json.dumps(card, ensure_ascii=False))

    def test_undo_is_the_owners_only(self):
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": self.view}}})
        self.click(self.value)
        self.app.messenger.patch_card.reset_mock()
        undo = {"kind": UNDO, "taken": {"old": json.loads((self.state / pins.RECORD).read_text())["dismissed"]["old"]["at"]},
                "from": "digest"}
        self.assertEqual(self.app.overview.claim(self.ctx, {"message_id": "om_digest"}, undo, False), "owner_only")
        self.assertEqual(list(json.loads((self.state / pins.RECORD).read_text())["dismissed"]), ["old"])
        self.app.messenger.patch_card.assert_not_called()

    def test_a_card_without_a_saved_view_is_left_as_it_is(self):
        write_json(self.state / RECORD, {"last_slot": 1.0, "message_id": "om_digest"})  # Sent before views were kept.
        self.click(self.value)
        self.assertEqual(list(json.loads((self.state / pins.RECORD).read_text())["dismissed"]), ["old"])
        self.app.messenger.patch_card.assert_not_called()
        self.assertTrue(any("digest card not redrawn" in line for line in self.logs), self.logs)

    def test_only_the_owner(self):
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": self.view}}})
        self.assertEqual(self.app.overview.claim(self.ctx, {"message_id": "om_digest"}, self.value, False),
                         "owner_only")
        self.assertFalse((self.state / pins.RECORD).exists())
        self.app.messenger.patch_card.assert_not_called()


class BoardTests(UnifiedCase):
    """看板 (app/panels/digest.py board): the bot menu's item with a time set, the same card as the timed one at any time."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.enterContext(mock.patch.dict(os.environ, ON))
        self.puts = []
        messenger = self.app.messenger
        messenger.create_and_send_card = mock.Mock(side_effect=lambda profile, chat, card, key, **kw: (
            self.puts.append(("new", card, 0)), ("bcard", f"om_board{len(self.puts)}"))[1])
        messenger.put_card = mock.Mock(side_effect=lambda profile, card_id, card, **kw: (
            self.puts.append((card_id, card, kw["sequence"])), {"code": 0})[1])
        for name in ("pin", "unpin", "patch_card"):
            setattr(messenger, name, mock.Mock(return_value=True))
        messenger.pin_info = mock.Mock(return_value={"create_time": "1"})
        self.app.runtime.access.remember_owner_chat(CHAT)
        self.app.digest.link = lambda ctx, chat, text, cards=None: text  # No T links to look up.
        menu = self.app.menu
        self.assertEqual(set(self.app.digest.menu_items()), {"digest_board"})
        menu.actions.update(self.app.digest.menu_items())  # As a Bridge launched with the times set (test_bot_menu).
        menu.folds.update(self.app.digest.menu_folds())
        self.now = time.time()
        self.last = self.now - 3 * 3600
        self.saved = {"schema_version": 1, "last_slot": self.last, "pending": None,
                      "sent": {"om_digest": {"slot": self.last, "view": {"slot": self.last}}}}
        write_json(self.state / RECORD, self.saved)

    def press(self, event_id):
        return self.app.handle_menu_event({"event_id": event_id, "event_key": "digest_board",
                                           "operator_open_id": "owner"}, self.ctx)

    def card(self):
        return self.puts[-1][1]

    def test_with_tidy_on_the_board_lists_the_projects_and_has_the_tidy_button(self):
        """The owner, 2026-11-18: 整理专项 only on the 看板 — not on the 设置 card, not on 早晚汇总."""
        from covey.cards import project_proposal
        from covey.cards.board import board_card
        from covey.core import project_proposals, projects
        record = projects.new_record(chat_id=CHAT, name="账号额度运行台", goal="额度看得准")
        projects.create(self.state, record)
        with mock.patch.dict(os.environ, {projects.ENV: "1", project_proposals.ENV: "suggest"}):
            view = self.app.digest.board_view(self.ctx, CHAT)
            card = json.dumps(board_card(view), ensure_ascii=False)
            timed = json.dumps(digest_card(collect(self.state, CHAT, self.now, self.last, self.now)), ensure_ascii=False)
        self.assertEqual([project["name"] for project in view["projects"]], ["账号额度运行台"])
        self.assertIn("专项", card)
        self.assertIn("账号额度运行台", card)
        self.assertIn("目标：额度看得准", card)
        self.assertIn(project_proposal.START_KIND, card)
        self.assertNotIn(project_proposal.START_KIND, timed)
        with mock.patch.dict(os.environ, {projects.ENV: "1", project_proposals.ENV: "off"}):
            self.assertNotIn("tidy", self.app.digest.board_view(self.ctx, CHAT))

    def test_a_stopped_topic_has_its_own_group_with_why_and_its_not_my_concern_takes_it_off(self):
        write_topic(self.state, {"topic_number": 525}, topic_id="stop")
        write_topic(self.state, {"topic_number": 526}, topic_id="run")
        checkpoint = self.state / "checkpoints" / "job-7.json"
        write_json(checkpoint, {"phase": "等主人选插件形态", "steps": [{"title": "a", "state": "done"}]})
        upsert_job_record(self.state, "j-stop", job_id=7, status="cancelled", chat_id=CHAT, topic_id="stop",
                          card_message_id="om_stop", harness_id="claude", phase="等主人选插件形态",
                          timings={"backend_started": self.now - 900, "execution_finished": self.now - 600})
        upsert_job_record(self.state, "j-run", job_id=8, status="running", chat_id=CHAT, topic_id="run",
                          card_message_id="om_run", harness_id="claude", phase="梳理还剩哪些要收尾",
                          timings={"backend_started": self.now - 300})
        with mock.patch("time.time", return_value=self.now):
            self.press("ev1")
        text = json.dumps(self.card(), ensure_ascii=False)
        for part in ("停住了", "T525", "被停止了；停在：等主人选插件形态", "不管了", "现在：梳理还剩哪些要收尾", "已跑"):
            self.assertIn(part, text)
        off, = [v for v in buttons(self.card()) if v.get("kind") == DISMISS]
        self.assertEqual(off["topics"], ["stop"])
        self.app.handle_card_action_event({"event_id": "c2", "operator_id": "owner", "chat_id": CHAT,
                                           "message_id": "om_board1", "action_value": off}, self.ctx)
        redrawn = json.dumps([c for cid, c, _ in self.puts if cid == "bcard"][-1], ensure_ascii=False)
        self.assertNotIn("T525", redrawn)
        self.assertIn("T526", redrawn)

    def test_a_project_a_guard_paused_is_停住了_with_why_and_its_old_continue_button_starts_nothing(self):
        """P0-3 (T647): 护栏停住的专项 on the 看板 is 停住了 in red with why (docs/ui.md 2.2), counted among 要你处理. Its 继续
        button was taken off (T898: the pause card has it): a click on an older card's says where, starts nothing, and the card is
        redrawn without it."""
        from covey.app.card_actions import RETIRED_TEXT
        from covey.cards.board import PROJECT_GO_KIND
        from covey.core import projects
        record = projects.new_record(chat_id=CHAT, name="把订单库迁到新集群", goal="周末前切完")
        projects.create(self.state, {**record, "state": projects.PAUSED, "state_reason": "tokens"})
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), mock.patch("time.time", return_value=self.now), \
                mock.patch.object(self.app.messenger, "reply", return_value=True) as reply:
            self.press("ev1")
            text = json.dumps(self.card(), ensure_ascii=False)
            self.assertIn("<font color='red'>**停住了**</font><font color='grey'> · token 用完了</font>", text)
            self.assertIn("**1**</font> **件事**", text)  # 要你处理: the project.
            self.assertIn("先看：停住了 · 专项「把订单库迁到新集群」", text)
            self.assertEqual([v for v in buttons(self.card()) if v.get("kind") == PROJECT_GO_KIND], [])
            old = {"kind": PROJECT_GO_KIND, "project": record["id"]}
            for operator, event_id in (("someone", "c0"), ("owner", "c1")):
                self.app.handle_card_action_event({"event_id": event_id, "operator_id": operator, "chat_id": CHAT,
                                                   "message_id": "om_board1", "action_value": old}, self.ctx)
            self.assertEqual(reply.call_args.args[2], RETIRED_TEXT[PROJECT_GO_KIND])
        self.assertEqual(projects.read_record(self.state, record["id"])["state"], projects.PAUSED)  # Nothing resumed it.
        self.assertTrue(any("outcome=board_retired" in line for line in self.logs))

    def test_an_older_evening_cards_remember_button_says_where_and_records_nothing(self):
        """你反复说的 left the evening digest: 记下 / 不用 on a card sent before is answered in words (app/card_actions.py
        MOVED_CARDS, before any panel), records nothing."""
        from covey.app.card_actions import MEMORY_RETIRED
        with mock.patch.object(self.app.messenger, "reply", return_value=True) as reply:
            self.app.handle_card_action_event({"event_id": "r1", "operator_id": "owner", "chat_id": CHAT,
                                               "message_id": "om_evening", "action_value": {
                                                   "kind": "bridge_digest_remember", "op": "save", "group": "g1"}}, self.ctx)
        self.assertEqual(reply.call_args.args[2], MEMORY_RETIRED["bridge_digest_remember"])
        self.assertTrue(any("outcome=extension_missing" in line for line in self.logs))
        self.assertFalse((self.state / "memory-candidates.json").exists())

    def test_a_stopped_topic_opens_its_task_card_and_says_what_comes_next(self):
        """看板走查 1 and 3 (2026-11-19): 停住了 and 可能卡住 rows open their task card (去任务卡), where 检查并继续 and 看看 are;
        a guard's stop says who stopped it."""
        self.app.digest.url = lambda ctx, topic, card="": f"https://applink.example/{topic}/{card}"
        write_topic(self.state, {"topic_number": 530}, topic_id="guard")
        upsert_job_record(self.state, "j-guard", job_id=11, status="cancelled", chat_id=CHAT, topic_id="guard",
                          card_message_id="om_guard", harness_id="claude", cancel_requested_by="guard",
                          timings={"backend_started": self.now - 900, "execution_finished": self.now - 600})
        with mock.patch("time.time", return_value=self.now):
            self.press("ev1")
        text = json.dumps(self.card(), ensure_ascii=False)
        self.assertIn("专项停住了，一起停下了它", text)
        self.assertIn("去任务卡", text)
        self.assertIn("https://applink.example/guard/om_guard", text)

    STOPPED = "ab" * 16  # A topic id as the Bridge makes them (the 看板's 检查并继续 names it, Digest.claim checks its form).

    def stopped_topic(self, number=560, job_id=21, **fields):
        """A topic whose latest turn stopped (``fields`` on its record)."""
        write_topic(self.state, {"topic_number": number, "chat_id": CHAT, "harness_id": "claude"}, topic_id=self.STOPPED)
        upsert_job_record(self.state, f"j-{job_id}", job_id=job_id, chat_id=CHAT, topic_id=self.STOPPED, backend="claude",
                          harness_id="claude", card_message_id=f"om_card{job_id}", message_id=f"om_j{job_id}",
                          **{"status": "failed", "failure_code": "root_failed",
                             "timings": {"backend_started": self.now - 900, "execution_finished": self.now - 600}, **fields})

    def recover_buttons(self, card):
        from covey.cards.board import RECOVER_KIND
        return [value for value in buttons(card) if value.get("kind") == RECOVER_KIND]

    def test_a_stopped_row_has_its_task_card_button_and_an_old_check_and_continue_starts_nothing(self):
        """B10 (T657), T898: a stopped row opens its task card (去任务卡), where 检查并继续 is; the 看板's own 检查并继续 button was
        taken off. A click on an older card's says where, queues nothing (nothing starts twice), and the card is redrawn."""
        from covey.app.card_actions import RETIRED_TEXT
        from covey.cards.board import RECOVER_KIND
        self.app.digest.url = lambda ctx, topic, card="": f"https://applink.example/{card}"
        self.stopped_topic()
        with mock.patch("time.time", return_value=self.now), mock.patch.object(self.app.messenger, "reply", return_value=True) as reply, \
                mock.patch("covey.app.clicks.task_controls.TaskControls.retry_topic") as retry:
            self.press("ev1")
            text = json.dumps(self.card(), ensure_ascii=False)
            self.assertEqual(self.recover_buttons(self.card()), [])
            self.assertIn("去任务卡", text)
            self.assertIn("https://applink.example/om_card21", text)
            self.assertIn("下一步：在任务卡上点", text)
            old = {"kind": RECOVER_KIND, "topic_id": self.STOPPED, "job_id": 21, "action": "continue"}
            for operator, event_id in (("someone", "c0"), ("owner", "c1")):
                self.app.handle_card_action_event({"operator_id": operator, "chat_id": CHAT, "message_id": "om_board1",
                                                   "event_id": event_id, "action_value": old}, self.ctx)
            retry.assert_not_called()
            self.assertEqual(reply.call_args.args[2], RETIRED_TEXT[RECOVER_KIND])
        self.assertTrue(any("outcome=board_retired" in line for line in self.logs))

    def test_a_result_has_no_seen_button_and_an_old_one_marks_nothing_while_refresh_redraws_in_place(self):
        """看板走查 2 and 6, T898: 记为看过 and 全部记为看过 were taken off the rows; a click on an older card's marks nothing and
        redraws the card. 刷新 redraws it in place, no fold (a second menu click folds it)."""
        from covey.app.card_actions import RETIRED_TEXT
        from covey.cards.board import REFRESH_KIND, SEEN_KIND, board_card
        done = [{"topic": f"r{n}", "label": f"T60{n}", "title": "看板", "status": "done", "tone": "result"} for n in range(3)]
        card = board_card({"waiting": [], "running": [], "stale": [], "stamp": "08:00", "done": done})
        self.assertEqual([v for v in buttons(card) if v.get("kind") == SEEN_KIND], [])
        self.assertNotIn("全部记为看过", json.dumps(card, ensure_ascii=False))
        self.assertTrue([v for v in buttons(card) if v.get("kind") == REFRESH_KIND])
        self.press("ev1")
        with mock.patch("covey.core.board_read.mark_seen", return_value=True) as mark, \
                mock.patch.object(self.app.messenger, "reply", return_value=True) as reply, \
                mock.patch.object(self.app.digest, "board_refresh", wraps=self.app.digest.board_refresh) as redraw:
            for action in ({"kind": SEEN_KIND, "topic": "r0"}, {"kind": SEEN_KIND, "topics": ["r0", "r1"]}):
                self.app.handle_card_action_event({"event_id": "c1" + str(len(action)), "operator_id": "owner", "chat_id": CHAT,
                                                  "message_id": "om_board1", "action_value": action}, self.ctx)
            mark.assert_not_called()
            self.assertEqual(redraw.call_count, 2)
            self.assertEqual(reply.call_args.args[2], RETIRED_TEXT[SEEN_KIND])
        before = len(self.puts)
        self.app.handle_card_action_event({"event_id": "c2", "operator_id": "owner", "chat_id": CHAT,
                                           "message_id": "om_board1", "action_value": {"kind": REFRESH_KIND}}, self.ctx)
        self.assertGreater(len(self.puts), before)
        self.assertEqual(self.puts[-1][0], "bcard")  # The same card, redrawn whole.
        self.assertNotIn("已收起", json.dumps(self.card(), ensure_ascii=False))
        self.assertTrue(any("outcome=board_refresh" in line for line in self.logs))

    def test_marking_a_result_seen_records_a_read_after_its_end(self):
        from covey.core import board_read
        from covey.core.topic_seen import read_seen
        write_topic(self.state, {"topic_number": 532}, topic_id="res2", chat_id=CHAT)
        upsert_job_record(self.state, "j-res2", job_id=13, status="done", chat_id=CHAT, topic_id="res2",
                          card_message_id="om_res2", harness_id="claude",
                          timings={"backend_started": self.now - 900, "execution_finished": self.now - 600})
        self.assertTrue(board_read.mark_seen(self.state, CHAT, "res2", self.now))
        self.assertGreaterEqual(read_seen(self.state)["res2"], self.now - 600)
        self.assertFalse(board_read.mark_seen(self.state, CHAT, "res2", self.now))  # Seen already.

    def test_a_topic_the_owner_stopped_himself_is_folded_as_stopped_by_him(self):
        """His own stop and a project lead's (core/look.py CHOSEN_STOPS) are 已停止 in the fold; a guard's is 停住了, a row."""
        write_topic(self.state, {"topic_number": 527}, topic_id="mine")
        write_topic(self.state, {"topic_number": 528}, topic_id="guard")
        write_topic(self.state, {"topic_number": 529}, topic_id="lead")
        for key, number, topic, by in (("j-mine", 9, "mine", "card"), ("j-guard", 10, "guard", "guard"),
                                       ("j-lead", 11, "lead", "lead")):
            upsert_job_record(self.state, key, job_id=number, status="cancelled", chat_id=CHAT, topic_id=topic,
                              card_message_id=f"om_{topic}", harness_id="claude", cancel_requested_by=by,
                              timings={"backend_started": self.now - 900, "execution_finished": self.now - 600})
        with mock.patch("time.time", return_value=self.now):
            self.press("ev1")
        card = self.card()
        stopped = [e for e in card["body"]["elements"] if e.get("tag") == "interactive_container" and "T528" in json.dumps(e, ensure_ascii=False)]
        self.assertTrue(stopped)  # The guard's stop: 停住了, a row of its own.
        fold, = [e for e in card["body"]["elements"] if e.get("element_id") == "board_done"]
        self.assertIn("T527", json.dumps(fold, ensure_ascii=False))  # The owner's own: 已停止, in the fold.
        self.assertIn("T529", json.dumps(fold, ensure_ascii=False))  # The lead's, on purpose: 已停止 too.
        self.assertIn("已停止", json.dumps(fold, ensure_ascii=False))
        self.assertNotIn("T528", json.dumps(fold, ensure_ascii=False))

    def test_the_button_under_an_answered_question_sends_the_board_to_the_owner_only(self):
        """去看板 (cards/board.py OPEN_KIND): a new 看板 card, as the menu's item sends one; keyed by the click's event."""
        def click(event_id, owner="owner", chat=CHAT):
            return self.app.handle_card_action_event({"event_id": event_id, "operator_id": owner, "chat_id": chat,
                                                      "message_id": "om_answered", "action_value": {"kind": OPEN_KIND}}, self.ctx)
        click("ev-other", owner="someone")
        self.assertEqual(self.puts, [])
        click("ev-elsewhere", chat="oc_elsewhere")
        self.assertEqual(self.puts, [])
        click("ev-open")
        self.assertEqual(len(self.puts), 1)
        self.assertEqual(self.card()["header"]["title"]["content"], "看板")
        click("ev-open")  # Delivered twice: one card.
        self.assertEqual(len(self.puts), 1)
        butler_settings.update(self.state, digest_times="off")  # 看板 is always in the bot even with digest off.
        click("ev-off")
        self.assertEqual(len(self.puts), 2)

    def test_the_board_is_there_without_a_time(self):
        butler_settings.update(self.state, digest_times="off")
        self.assertEqual(set(self.app.digest.menu_items()), {"digest_board"})
        self.assertEqual(set(self.app.digest.menu_folds()), {"digest_board"})

    def test_the_same_card_as_the_timed_one_and_digest_json_untouched(self):
        for number, topic in enumerate(("ask", "run", "done", "early", "old"), 501):
            write_topic(self.state, {"topic_number": number}, topic_id=topic)
        write_private_text(self.state / "questions" / "q1.json", json.dumps({
            "token": "q1", "topic_id": "ask", "chat_id": CHAT, "job_id": 1, "status": "pending",
            "created_at": self.now - 600, "question_message_id": "om_q1", "questions": [{"question": "要吗？"}]}))
        write_private_text(self.state / "questions" / "q2.json", json.dumps({
            "token": "q2", "topic_id": "old", "chat_id": CHAT, "job_id": 5, "status": "pending",
            "created_at": self.now - 2 * 86400, "question_message_id": "om_q2", "questions": []}))
        for key, job_id, status, topic, timings in (
                ("j-run", 2, "running", "run", {"backend_started": self.now - 300}),
                ("j-done", 3, "done", "done", {"backend_started": self.now - 1000, "execution_finished": self.now - 900}),
                ("j-early", 4, "done", "early", {"execution_finished": self.last - 60})):  # Before the last digest.
            upsert_job_record(self.state, key, job_id=job_id, status=status, chat_id=CHAT, topic_id=topic,
                              card_message_id=f"om_{key}", harness_id="claude", timings=timings)
        before = (self.state / RECORD).read_bytes()
        with mock.patch("time.time", return_value=self.now):
            self.press("ev1")
        self.assertEqual(self.app.messenger.create_and_send_card.call_count, 1)
        card = self.card()
        # Its own card now (cards/board.py, the owner's 样张 A, 2026-11-18): coloured blocks by what they ask of him.
        self.assertEqual(card["header"]["title"]["content"], "看板")
        text = json.dumps(card, ensure_ascii=False)
        for part in ("T501", "T502", "T503", "不管了", "等你", "在做", "做完的话题 1 个，都看过了", "要你处理", "band-0"):
            self.assertIn(part, text)
        self.assertNotIn("T504", text)
        self.assertNotIn("我本来想找你的事", text)
        self.assertEqual((self.state / RECORD).read_bytes(), before)  # last_slot, pending and sent as they were.
        # 这些都不用回答了 on it: 手上的事's click, then this card redrawn in place from its record.
        dismiss, = [v for v in buttons(card) if v.get("kind") == DISMISS]
        with mock.patch.object(digest, "board_card", wraps=board_card) as drawn:
            self.app.handle_card_action_event({"event_id": "c1", "operator_id": "owner", "chat_id": CHAT,
                                               "message_id": "om_board1", "action_value": dismiss}, self.ctx)
        self.assertIsInstance(drawn.call_args.args[1], float)  # A redraw from the saved view is told the time (T604 #53).
        board = [(cid, c) for cid, c, _ in self.puts if cid == "bcard"]
        self.assertTrue(board)
        self.assertIn("已撤下 1 个", json.dumps(board[-1][1], ensure_ascii=False))
        self.app.messenger.patch_card.assert_not_called()
        self.assertEqual((self.state / RECORD).read_bytes(), before)
        # 撤销 on that card: the record's entry goes and the 看板 is redrawn from a fresh view, the question listed again.
        undo, = [v for v in buttons(board[-1][1]) if v.get("kind") == UNDO]
        self.assertEqual(undo["from"], "digest")
        self.app.handle_card_action_event({"event_id": "c2", "operator_id": "owner", "chat_id": CHAT,
                                           "message_id": "om_board1", "action_value": undo}, self.ctx)
        board = [(cid, c) for cid, c, _ in self.puts if cid == "bcard"]
        text = json.dumps(board[-1][1], ensure_ascii=False)
        self.assertIn("不管了", text)
        self.assertNotIn("已撤下", text)
        self.assertEqual((self.state / RECORD).read_bytes(), before)

    def test_a_chat_that_never_had_a_topic_says_so_not_that_all_is_in_hand(self):
        """T604 #53: the same empty card for a first use and for a clear board hid which it was."""
        self.press("ev1")
        text = json.dumps(self.card(), ensure_ascii=False)
        self.assertIn("还没有话题", text)
        self.assertIn("在私聊里发一句要做的事", text)
        self.assertNotIn("暂无待处理", text)
        self.assertEqual([tag["text"]["content"] for tag in self.card()["header"]["text_tag_list"]], ["还没有话题"])
        self.assertTrue(self.app.digest.board_view(self.ctx, CHAT)["first_use"])
        upsert_job_record(self.state, "j-old", job_id=1, status="done", chat_id=CHAT, topic_id="old")  # Never ran: not listed.
        view = self.app.digest.board_view(self.ctx, CHAT)
        self.assertNotIn("first_use", view)
        self.assertIn("**暂无待处理**", json.dumps(board_card(view), ensure_ascii=False))
        # The butler's own topic is not a topic of the owner's.
        upsert_job_record(self.state, "j-butler", job_id=2, status="done", chat_id="oc_b", topic_id=butler_topic_id("oc_b"))
        self.assertTrue(self.app.digest.board_view(self.ctx, "oc_b")["first_use"])

    def test_a_board_redrawn_from_its_saved_view_says_it_is_a_record_when_nothing_asks(self):
        upsert_job_record(self.state, "j-old", job_id=1, status="done", chat_id=CHAT, topic_id="old")
        view = self.app.digest.board_view(self.ctx, CHAT)
        view = {**view, "stale": [{"topic": "s1", "label": "T9", "title": "旧问题"}], "dismissable": True}
        taken = taken_off(view, {"s1"})
        fresh = json.dumps(board_card(taken, view["at"] + 60), ensure_ascii=False)
        self.assertIn("**暂无待处理**", fresh)  # Drawn a minute after it was read: it is now.
        later = board_card(taken, view["at"] + 3600)
        text = json.dumps(later, ensure_ascii=False)
        self.assertIn(f"{view['stamp']} 时没有等你的事", text)
        self.assertIn("不是现在的", text)
        self.assertNotIn("暂无待处理", text)
        self.assertEqual([tag["text"]["content"] for tag in later["header"]["text_tag_list"]], [f"{view['stamp']} 的记录"])
        asked = {**taken, "waiting": [{"topic": "w", "label": "T1", "title": "问", "url": "u", "line": "等你回答", "meta": []}]}
        text = json.dumps(board_card(asked, view["at"] + 3600), ensure_ascii=False)
        self.assertIn("1 等你", text)  # Something asks: the card says that, however old.
        self.assertNotIn("的记录", text)

    def test_nothing_to_list_says_so_and_a_second_click_folds_and_unfolds(self):
        upsert_job_record(self.state, "j-old", job_id=1, status="done", chat_id=CHAT, topic_id="old")  # Not a first use.
        self.press("ev1")
        text = json.dumps(self.card(), ensure_ascii=False)
        self.assertIn("暂无待处理", text)
        self.press("ev2")
        self.assertEqual((self.puts[-1][0], self.card()["header"]["title"]["content"]), ("bcard", "看板"))
        self.assertIn("再点菜单「看板」展开", json.dumps(self.card(), ensure_ascii=False))
        self.press("ev3")
        self.assertIn("现在没有在等你的事", json.dumps(self.card(), ensure_ascii=False))
        self.assertEqual([seq for _, _, seq in self.puts], [0, 1, 2])
        self.assertEqual(self.app.messenger.create_and_send_card.call_count, 1)
        # Once the owner wrote at the top level, the card is not the newest: a new one, the one before recalled.
        self.app.menu.owner_said(CHAT)
        self.press("ev4")
        self.assertEqual(self.app.messenger.create_and_send_card.call_count, 2)
        self.app.messenger.recall.assert_called_with(self.ctx.profile, "om_board1")
        self.assertEqual(json.loads((self.state / RECORD).read_text()), self.saved)

    def test_board_unifies_bg_commands_and_revisits_under_waiting_on(self):
        from covey.cards.board import RETIRED_KINDS
        from covey.core import bg, revisits as revisit_records

        self.app.runtime.access.remember_owner_chat(CHAT)
        now = datetime.datetime(2026, 12, 6, 15, 30, tzinfo=digest.ZONE).timestamp()
        t_bg = "bg_topic_01"
        t_both = "both_topic_02"
        write_topic(self.state, {"chat_id": CHAT, "workdir": str(self.root),
                                 "custom_title": "跑评测", "topic_number": 43}, topic_id=t_bg)
        write_topic(self.state, {"chat_id": CHAT, "workdir": str(self.root),
                                 "custom_title": "训模型", "topic_number": 44}, topic_id=t_both)
        bg.change_topic_record(
            self.state,
            t_bg,
            lambda _cur: bg.TopicBgRecord(
                topic_id=t_bg,
                chat_id=CHAT,
                items=(
                    bg.BgCommand(
                        id="bg-111111", kind=bg.KIND_MANAGED, label="eval-1", command=("python3", "a.py"),
                        command_text="python3 a.py", cwd=str(self.root), log_path="", task_dir="",
                        pid=101, start_ticks="10", boot_id="b", pgid=102, started_at=now - 600,
                    ),
                    bg.BgCommand(
                        id="bg-222222", kind=bg.KIND_MANAGED, label="eval-2", command=("python3", "b.py"),
                        command_text="python3 b.py", cwd=str(self.root), log_path="", task_dir="",
                        pid=103, start_ticks="11", boot_id="b", pgid=104, started_at=now - 300,
                    ),
                ),
            ),
        )
        bg.change_topic_record(
            self.state,
            t_both,
            lambda _cur: bg.TopicBgRecord(
                topic_id=t_both,
                chat_id=CHAT,
                items=(
                    bg.BgCommand(
                        id="bg-333333", kind=bg.KIND_MANAGED, label="train", command=("python3", "t.py"),
                        command_text="python3 t.py", cwd=str(self.root), log_path="", task_dir="",
                        pid=105, start_ticks="12", boot_id="b", pgid=106, started_at=now - 120,
                    ),
                ),
            ),
        )
        revisit_records.change(
            self.state,
            t_both,
            lambda _cur: {"topic_id": t_both, "chat_id": CHAT, "state": revisit_records.PENDING,
                          "due_at": now + 1800, "set_at": now - 60, "look": "看指标", "round": 1},
        )
        with mock.patch.dict(os.environ, {revisit_records.SWITCH: "1"}), \
                mock.patch.object(self.app.digest, "url", side_effect=lambda _ctx, tid, card="": f"https://applink.feishu.cn/t/{tid}"):
            view = self.app.digest.board_view(self.ctx, CHAT, now=now)
        self.assertEqual(len(view["bg_commands"]), 2)
        self.assertEqual(view["bg_commands"][0]["count"], 2)
        self.assertEqual(view["bg_commands"][0]["since"], "15:20")
        card = json.dumps(board_card(view), ensure_ascii=False)
        self.assertIn("**在等什么**  <font color='grey'>2</font>", card)
        self.assertIn("2 条长命令在跑（最早 15:20 起）", card)
        self.assertIn("1 条长命令在跑（最早 15:28 起）；Covey 将于 16:00 自动回看：看指标（第 1 次）", card)
        self.assertIn(f"https://applink.feishu.cn/t/{t_bg}", card)
        self.assertIn(f"https://applink.feishu.cn/t/{t_both}", card)
        for retired in RETIRED_KINDS:
            self.assertNotIn(retired, card)



class WorktreeTests(UnifiedCase):
    """话题 worktree on the evening digest (T992): the topic worktrees whose topic ended over a day ago, the 网页「路径与设备」's rule,
    counted with 清掉; the click removes, of the ones the card listed, those that still may go, without --force and keeping the
    branches, and redraws the card with what it did; once."""

    def setUp(self):
        super().setUp()
        from covey.app import worktrees
        self.state = self.ctx.state_dir
        (self.state / "topics").mkdir(parents=True, exist_ok=True)
        self.wt_root = self.root / "wt-root"
        self.wt_root.mkdir()
        patcher = mock.patch.object(worktrees, "worktree_root", return_value=self.wt_root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.messenger.patch_card = mock.Mock(return_value=True)
        self.app.runtime.access.remember_owner_chat(CHAT)

    def git(self, *args, cwd):
        import subprocess
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)

    def worktree(self, rel):
        main = self.root / "mains" / "covey"
        if not main.exists():
            main.mkdir(parents=True)
            self.git("init", "-q", "-b", "main", cwd=main)
            self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        target = self.wt_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"topic/{rel.replace('/', '-')}", str(target), cwd=main)
        return target

    def topic(self, topic_id, number, status):
        write_json(self.state / "topics" / topic_id / "topic.json", {"chat_id": CHAT, "topic_number": number})
        upsert_job_record(self.state, "job-" + topic_id, status=status, topic_id=topic_id)

    def branches(self):
        import subprocess
        return subprocess.run(["git", "branch", "--format=%(refname:short)"], cwd=self.root / "mains" / "covey",
                              capture_output=True, text=True, check=True).stdout.split()

    def test_the_card_counts_them_with_a_button_and_after_the_click_says_what_was_done(self):
        from covey.cards.digest import WORKTREE_KIND
        view = {"slot": 1.0, "since": 0.0, "waiting": [], "running": [], "done": [],
                "worktrees": {"count": 3, "paths": ["T1-aaaa1111/covey", "T2-bbbb2222/covey", "T3-cccc3333/covey"]}}
        card = digest_card(view)
        self.assertIn("3 个话题已结束一天以上，它们的 worktree 可以清掉", "\n".join(words(card)))
        self.assertEqual([value for value in buttons(card) if value["kind"] == WORKTREE_KIND], [{"kind": WORKTREE_KIND}])
        self.assertIn("**话题 worktree**", digest_text(view))
        done = digest_card({**view, "worktrees": {**view["worktrees"], "done": {"removed": 1, "kept": 1, "gone": 1}}})
        self.assertEqual([value for value in buttons(done) if value["kind"] == WORKTREE_KIND], [])
        self.assertIn("已清掉 1 个，1 个没清（有没提交的改动或删不了），1 个已经不用清（话题又动了，或已经不在）",
                      json.dumps(done, ensure_ascii=False))
        none = digest_card({**view, "worktrees": {"count": 0, "paths": []}})
        self.assertNotIn("话题 worktree", json.dumps(none, ensure_ascii=False))

    def test_the_view_lists_only_worktrees_whose_topic_ended_over_a_day_ago(self):
        self.worktree("T12-aaaa1111/covey")
        self.worktree("T13-bbbb2222/covey")  # Its topic still runs.
        self.topic("aaaa1111-1", 12, "done")
        self.topic("bbbb2222-2", 13, "running")
        now = time.time()
        self.assertEqual(digest.worktrees_view(self.state, now), {})  # Ended just now: not yet a day.
        self.assertEqual(digest.worktrees_view(self.state, now + 2 * 86400),
                         {"worktrees": {"count": 1, "paths": ["T12-aaaa1111/covey"]}})

    def test_the_click_removes_only_listed_worktrees_that_still_may_go_and_keeps_their_branches(self):
        clean = self.worktree("T12-aaaa1111/covey")
        dirty = self.worktree("T13-bbbb2222/covey")
        (dirty / "work.txt").write_text("unsaved")
        moved = self.worktree("T14-cccc3333/covey")  # Its topic started again after the card was sent.
        not_listed = self.worktree("T15-dddd4444/covey")
        for topic_id, number in (("aaaa1111-1", 12), ("bbbb2222-2", 13), ("cccc3333-3", 14), ("dddd4444-4", 15)):
            self.topic(topic_id, number, "done")
        later = time.time() + 2 * 86400
        view = {"slot": 1.0, "since": 0.0, "waiting": [], "running": [], "done": [],
                **digest.worktrees_view(self.state, later)}
        self.assertEqual(view["worktrees"]["count"], 4)
        view["worktrees"]["paths"].remove("T15-dddd4444/covey")
        write_json(self.state / RECORD, {"sent": {"om_digest": {"slot": 1.0, "view": view}}})
        upsert_job_record(self.state, "job-again", status="running", topic_id="cccc3333-3")
        self.app.digest.worktrees_cleaned(self.ctx, "om_digest", now=later)
        self.assertFalse(clean.exists())
        self.assertTrue(dirty.is_dir() and moved.is_dir() and not_listed.is_dir())
        self.assertIn("topic/T12-aaaa1111-covey", self.branches())  # The branch stays: the topic can build it again.
        message, card = self.app.messenger.patch_card.call_args.args[1:]
        self.assertEqual(message, "om_digest")
        self.assertIn("已清掉 1 个，1 个没清（有没提交的改动或删不了），1 个已经不用清", json.dumps(card, ensure_ascii=False))
        saved = json.loads((self.state / RECORD).read_text())["sent"]["om_digest"]["view"]["worktrees"]
        self.assertEqual({key: saved["done"][key] for key in ("removed", "kept", "gone")}, {"removed": 1, "kept": 1, "gone": 1})
        self.assertNotIn("cleaning", saved)
        self.app.messenger.patch_card.reset_mock()
        self.app.digest.worktrees_cleaned(self.ctx, "om_digest", now=later)  # Once: a second click does nothing.
        self.app.messenger.patch_card.assert_not_called()

    def test_a_click_while_the_cleaning_is_queued_or_runs_is_told_so_and_cleans_nothing_more(self):
        """A17: 清掉 clicked again while it ran was a log line only."""
        from covey.app.card_lanes import collecting
        from covey.cards.digest import WORKTREE_KIND

        event = {"chat_id": CHAT, "message_id": "om_digest", "action_value": {"kind": WORKTREE_KIND}}
        with mock.patch.object(Digest, "worktrees_cleaned") as cleaned:
            with collecting() as follow_ups:
                self.assertEqual(self.app.digest.worktree_click(self.ctx, {**event, "event_id": "c1"}), "digest_worktrees")
                self.assertEqual(self.app.digest.worktree_click(self.ctx, {**event, "event_id": "c2"}), "digest_worktrees_busy")
            self.app.messenger.send_message.assert_not_called()  # Said after the acknowledgement.
            for work, _, _ in follow_ups:
                work()
            self.assertEqual(cleaned.call_count, 1)
            [said] = self.app.messenger.send_message.call_args_list
            self.assertEqual((said.args[2], said.kwargs["reply_to_message_id"]), (digest.CLEANING, "om_digest"))
            # Done here: a click again cleans (worktrees_cleaned says it is done already); one marked by a process before a
            # restart, less than CLEAN_STALE ago, is told so too.
            self.assertEqual(self.app.digest.worktree_click(self.ctx, {**event, "event_id": "c3"}), "digest_worktrees")
            write_json(self.state / RECORD, {"sent": {"om_digest": {"view": {"worktrees": {"cleaning": time.time()}}}}})
            self.app.digest.cleaning.clear()
            self.assertEqual(self.app.digest.worktree_click(self.ctx, {**event, "event_id": "c4"}), "digest_worktrees_busy")

    def test_the_click_is_the_owners_and_routed_to_the_cleaning(self):
        from covey.cards.digest import WORKTREE_KIND
        with mock.patch.object(Digest, "worktrees_cleaned") as cleaned:
            self.app.handle_card_action_event({"event_id": "c9", "operator_id": "someone", "chat_id": CHAT,
                                               "message_id": "om_digest", "action_value": {"kind": WORKTREE_KIND}}, self.ctx)
            cleaned.assert_not_called()
            self.app.handle_card_action_event({"event_id": "c10", "operator_id": "owner", "chat_id": CHAT,
                                               "message_id": "om_digest", "action_value": {"kind": WORKTREE_KIND}}, self.ctx)
        self.assertEqual(cleaned.call_args.args[1:], ("om_digest",))


if __name__ == "__main__":
    unittest.main()
