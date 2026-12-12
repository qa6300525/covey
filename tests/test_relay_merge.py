"""连着做完的回带合成一条 (app/butler/relay_send.py send_merged, T604 #49): a 做完了 relay goes at once when nothing else in the
chat is at work, as before; while other topics work, it waits COVEY_RELAY_MERGE_SECONDS for theirs and the ones that came
go as one 「N 个话题做完了」 card. 等你 and 停住了 never wait. Each record still leaves PENDING once (rule 6)."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest import mock

from test_butler_relay import OWNER, REPLY, TOPIC, Case
from covey.app.turns import runner
from covey.app.butler import relay_send
from covey.app.butler.butler_relay import relay
from covey.cards.relay_card import DONE, STOPPED, WAITING, merged_card
from covey.core import background
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import read_object
from covey.core.topics import message_topic
from support.butler import BUTLER, CHAT

OTHER = "cd" * 16


class MergeCase(Case):
    def setUp(self):
        super().setUp()
        self.topic(OTHER, topic_id=OTHER, topic_number=411, origin={"title": "查日志"})
        self.opened("t1", plan={"start": True}, topic_id=TOPIC)
        self.opened("t2", at=2.0, plan={"start": True}, topic_id=OTHER)
        self.later = []  # The windows started, run by hand (``wait``).
        started = mock.patch.object(relay_send.background, "start", side_effect=lambda kind, target: self.later.append((kind, target)))
        started.start()
        self.addCleanup(started.stop)
        paused = mock.patch.object(relay_send, "pause")
        self.pause = paused.start()
        self.addCleanup(paused.stop)

    def working(self, message="main-t2", job_id=10, topic=OTHER, status="running"):
        upsert_job_record(self.state, job_key(message, job_id), job_id=job_id,
                          message_id=message, chat_id=CHAT, topic_id=topic, status=status)

    def wait(self):
        """Each window that was started ends now, in the order they started."""
        while self.later:
            kind, target = self.later.pop(0)
            self.assertEqual(kind, background.RELAY)
            target()

    def saved(self, message, job_id):
        return read_object(relay_send.relay_path(self.state, job_key(message, job_id)))


class AloneTest(MergeCase):
    def test_nothing_else_at_work_goes_at_once_as_before(self):
        send = self.send()
        self.assertEqual("sent", relay(self.state, self.job(), DONE, send=send, text=REPLY))
        self.assertEqual(self.later, [])
        self.assertEqual(TOPIC, message_topic(self.state, CHAT, "om_relay"))  # Its own card, the topic's.
        self.assertFalse((self.state / relay_send.WAITING).exists())

    def test_waiting_and_stopped_never_wait(self):
        self.working()
        send = self.send()
        self.assertEqual("sent", relay(self.state, self.job(), STOPPED, send=send, reason="超时"))
        self.assertEqual("sent", relay(self.state, self.job("main-t2", 10, topic=OTHER), WAITING, send=send,
                                       question="选哪个？"))
        self.assertEqual(self.later, [])
        self.assertEqual(send.call_count, 2)

    def test_off_every_relay_goes_at_once(self):
        self.working()
        with mock.patch.object(relay_send, "MERGE_SECONDS", 0):
            self.assertEqual("sent", relay(self.state, self.job(), DONE, send=self.send(), text=REPLY))
        self.assertEqual(self.later, [])

    def test_the_setting(self):
        self.assertEqual(relay_send.merge_seconds({}), relay_send.MERGE_SECONDS)

    def test_one_with_what_the_owner_must_see_goes_at_once_on_its_own_card(self):
        # T647 P1-A2: merged, its 没满足 or 提交号对不上 was gone, and a reply to it went to the butler.
        from covey.cards.answer_card import criteria_element
        self.working()
        send = self.send()
        unmet = [criteria_element([("没满足", "全量测试过")])]
        self.assertEqual("sent", relay(self.state, self.job(), DONE, send=send, text=REPLY, inputs=[], outputs=[],
                                       notes=unmet))
        self.assertEqual(self.later, [])
        self.assertIn("全量测试过", json.dumps(send.call_args.args[4], ensure_ascii=False))
        self.assertEqual(TOPIC, message_topic(self.state, CHAT, "om_relay"))  # A reply to it goes to T410.
        mismatch = {"commit": "951327a", "not_found": ["951327a"]}
        other = self.job("main-t2", 10, topic=OTHER)
        self.working("om_y", 14, topic=TOPIC)
        self.assertEqual("sent", relay(self.state, other, DONE, send=send, text="查完了", inputs=[], outputs=[],
                                       change=mismatch))
        self.assertEqual(self.later, [])

    def test_the_butlers_own_turn_and_its_own_topic_do_not_count(self):
        self.working("om_x", 12, topic=TOPIC)  # The same topic's next message: it relays after this one, not with it.
        upsert_job_record(self.state, job_key(OWNER, 13), job_id=13, message_id=OWNER,
                          chat_id=CHAT, topic_id=BUTLER, status="running")
        self.assertEqual("sent", relay(self.state, self.job(), DONE, send=self.send(), text=REPLY))


class MergedTest(MergeCase):
    def test_two_done_close_together_go_as_one_card(self):
        self.working()  # T411's task is at work while T410's ends.
        send = self.send()
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY))
        send.assert_not_called()
        self.assertEqual(self.saved("main-t1", 9)["state"], relay_send.PENDING)
        upsert_job_record(self.state, job_key("main-t2", 10), status="done")
        other = self.job("main-t2", 10, topic=OTHER)
        self.assertEqual(relay_send.PENDING, relay(self.state, other, DONE, send=send, text="查完了：没有异常。"))
        self.wait()
        send.assert_called_once()
        chat, text, key, reply_to, card, _ = send.call_args.args
        self.assertEqual((chat, key, reply_to), (CHAT, job_key("main-t1", 9) + "-merged", ""))
        shown = json.dumps(card, ensure_ascii=False)
        for words in ("2 个话题做完了", "有结果", "**T410**", "**T411**", "**查日志**", "两种做法都行", "查完了：没有异常"):
            self.assertIn(words, shown)
        self.assertEqual(card["config"]["summary"]["content"], "2 个话题 · 有结果：T410、T411")
        self.assertTrue(text.startswith("**2 个话题做完了**"))
        first, second = self.saved("main-t1", 9), self.saved("main-t2", 10)
        self.assertEqual((first["state"], second["state"]), ("sent", "sent"))
        self.assertEqual(first["message_id"], second["message_id"])
        self.assertEqual(first["merged"], [job_key("main-t1", 9), job_key("main-t2", 10)])
        self.assertEqual(read_object(self.state / relay_send.WAITING), {})
        self.assertEqual(message_topic(self.state, CHAT, "om_relay"), BUTLER)  # Several topics'.
        self.assertEqual("sent", relay(self.state, other, DONE, send=send, text="又一次"))  # Never again.
        send.assert_called_once()

    def test_a_rows_files_are_counted_on_the_merged_card(self):
        # T647 P1-A2: merged, a turn's 产物 were gone without a word.
        upsert_job_record(self.state, job_key("main-t1", 9), job_id=9, message_id="main-t1",
                          result_file_path="/absolute/out/report.md", diff_artifact_path="/absolute/out/changes.diff")
        self.working()
        send = self.send()
        panel = {"tag": "collapsible_panel", "element_id": "answer_artifacts", "elements": []}
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY, files=panel))
        self.assertEqual(self.saved("main-t1", 9)["item"]["files"], 2)
        upsert_job_record(self.state, job_key("main-t2", 10), status="done")
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send,
                                                   text="查完了：没有异常。"))
        self.assertNotIn("files", self.saved("main-t2", 10)["item"])
        self.wait()
        shown = json.dumps(send.call_args.args[4], ensure_ascii=False)
        self.assertIn("两种做法都行，先用第一种 · 产物 2 个", shown)
        self.assertIn("回复这张卡是跟管家说", shown)

    def test_a_pending_relay_with_files_has_them_brought_up_once_its_window_sent_it(self):
        # T1046: its card was drawn 上传中 a window before it went; the upload ended meanwhile and its refresh found no
        # card of the relay to bring up, so the top-level card said 上传中 for good (327 of 331 such cards).
        from covey.app.turns import answer_cards
        upsert_job_record(self.state, job_key("main-t1", 9), job_id=9, message_id="main-t1",
                          result_file_path="/absolute/out/report.md")
        self.working()
        order = []
        sent = self.send()
        send = mock.Mock(side_effect=lambda *args: order.append("send") or sent(*args))
        refresh = mock.Mock(side_effect=lambda: order.append("refresh"))
        panel = {"tag": "collapsible_panel", "element_id": "answer_artifacts", "elements": []}
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY, files=panel,
                                                   refresh=refresh))
        refresh.assert_not_called()  # Nothing of it sent yet.
        self.wait()
        self.assertEqual(order, ["send", "refresh"])
        cards = read_object(answer_cards.record_path(self.state, job_key("main-t1", 9)))["cards"]
        self.assertEqual([(entry["where"], entry["message_id"]) for entry in cards], [("relay", "om_relay")])

    def test_a_pending_relay_goes_with_its_files_as_the_upload_stands_when_its_window_ends(self):
        # T1046 (#8873): the window sent the card drawn 上传中 and the write after it was refused as too frequent; the
        # card now goes with the links the upload gave during the window, and is registered at that status.
        from covey.app.turns import answer_cards
        from covey.cards.answer_card import ARTIFACTS_ID
        upsert_job_record(self.state, job_key("main-t1", 9), job_id=9, message_id="main-t1",
                          result_file_path="/absolute/out/report.md")
        self.working()
        send = self.send()
        drawn = {"tag": "collapsible_panel", "element_id": ARTIFACTS_ID, "elements": [], "header": "产物 1 个 · 上传中"}
        now = {"tag": "collapsible_panel", "element_id": ARTIFACTS_ID, "elements": [], "header": "产物 1 个 · report.md"}
        files_now = mock.Mock(return_value=(now, "done"))
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY, files=drawn,
                                                   files_status="uploading", files_now=files_now))
        files_now.assert_not_called()  # Read when the window ends, not before.
        self.wait()
        shown = json.dumps(send.call_args.args[4], ensure_ascii=False)
        self.assertIn("产物 1 个 · report.md", shown)
        self.assertNotIn("上传中", shown)
        cards = read_object(answer_cards.record_path(self.state, job_key("main-t1", 9)))["cards"]
        self.assertEqual([(entry["where"], entry["status"]) for entry in cards], [("relay", "done")])

    def test_a_window_that_cannot_read_the_upload_sends_the_card_as_drawn(self):
        from covey.cards.answer_card import ARTIFACTS_ID
        upsert_job_record(self.state, job_key("main-t1", 9), job_id=9, message_id="main-t1",
                          result_file_path="/absolute/out/report.md")
        self.working()
        send = self.send()
        drawn = {"tag": "collapsible_panel", "element_id": ARTIFACTS_ID, "elements": [], "header": "产物 1 个 · 上传中"}
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY, files=drawn,
                                                   files_now=mock.Mock(side_effect=OSError)))
        self.wait()
        self.assertIn("产物 1 个 · 上传中", json.dumps(send.call_args.args[4], ensure_ascii=False))
        self.assertEqual(self.saved("main-t1", 9)["state"], "sent")

    def test_a_relay_sent_at_once_leaves_its_refresh_to_its_caller(self):
        refresh = mock.Mock()
        self.assertEqual("sent", relay(self.state, self.job(), DONE, send=self.send(), text=REPLY, refresh=refresh))
        refresh.assert_not_called()  # app/butler/butler_relay.py after_turn refreshes once relay returns.

    def test_one_alone_after_its_window_is_its_own_card(self):
        self.working()
        send = self.send()
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY))
        self.pause.assert_not_called()
        self.wait()
        self.pause.assert_called_once_with(relay_send.MERGE_SECONDS)
        chat, text, key, reply_to, card, _ = send.call_args.args
        self.assertEqual(key, job_key("main-t1", 9))
        row = card["body"]["elements"][0]  # The T number is its badge (cards/ui.py topic_badge), the state a tag.
        self.assertEqual("<font color='white'>**T410**</font>", row["columns"][0]["elements"][0]["elements"][0]["content"])
        self.assertIn("<text_tag color='green'>有结果</text_tag>", row["columns"][1]["elements"][0]["content"])
        self.assertEqual(self.saved("main-t1", 9)["state"], "sent")
        self.assertNotIn("merged", self.saved("main-t1", 9))
        self.assertEqual(TOPIC, message_topic(self.state, CHAT, "om_relay"))

    def test_a_merged_send_not_confirmed_is_uncertain_for_each_and_never_sent_again(self):
        self.working()
        send = mock.Mock(side_effect=TimeoutError())
        relay(self.state, self.job(), DONE, send=send, text=REPLY)
        relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send, text="查完了")
        self.wait()
        self.assertEqual(send.call_count, 1)
        self.assertEqual((self.saved("main-t1", 9)["state"], self.saved("main-t2", 10)["state"]), ("uncertain", "uncertain"))
        self.assertEqual("uncertain", relay(self.state, self.job(), DONE, send=send, text=REPLY))
        self.assertEqual(send.call_count, 1)

    def test_one_taken_by_anothers_window_is_not_sent_by_its_own(self):
        self.working()
        send = self.send()
        relay(self.state, self.job(), DONE, send=send, text=REPLY)
        relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send, text="查完了")
        first, second = self.later
        self.later = [second, first]  # The second's window ends first: it takes both.
        self.wait()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], job_key("main-t2", 10) + "-merged")

    def test_a_relay_left_pending_by_a_runner_that_died_goes_with_the_next(self):
        self.working()
        relay(self.state, self.job(), DONE, send=self.send(), text=REPLY)
        self.later.clear()  # Its runner died in its window.
        send = self.send()
        relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send, text="查完了")
        self.wait()
        self.assertIn("2 个话题", json.dumps(send.call_args.args[4], ensure_ascii=False))
        self.assertEqual(self.saved("main-t1", 9)["state"], "sent")


class WhoRelaysTest(MergeCase):
    """T911: ``others_at_work`` counts only the tasks that will relay a conclusion. A member topic, a lead's wake-up and a
    协作 ask relay none, and waiting for them held a single topic's relay for a window and merged it with no one."""

    def test_member_lead_and_collab_turns_do_not_hold_a_relay(self):
        from covey.core import butler, projects, turn_source
        mock.patch.dict(os.environ, {projects.ENV: "1"}).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))  # A lead topic is told by its state.
        pid = "a1b2c3d4e5f6"
        lead = projects.lead_topic_id(CHAT, pid)
        member = "ef" * 16
        self.topic(lead, chat_id=CHAT, harness_id="claude", project=projects.project_field(pid, projects.LEAD))
        self.topic(member, chat_id=CHAT, harness_id="claude", project=projects.project_field(pid, projects.MEMBER))
        self.working("om_member", 20, topic=member)
        self.working("om_wake", 21, topic=lead)
        self.working("om_ask", 22, topic=OTHER)
        upsert_job_record(self.state, job_key("om_ask", 22),
                          turn_source=turn_source.make(turn_source.ASK, asserted_by="bridge", collab="c", ask="a"))
        self.assertFalse(relay_send.others_at_work(self.state, self.job(), CHAT))
        send = self.send()
        self.assertEqual("sent", relay(self.state, self.job(), DONE, send=send, text=REPLY))
        self.assertEqual(self.later, [])  # At once, no window.
        self.pause.assert_not_called()

    def test_two_ordinary_topics_still_merge(self):
        self.working()
        self.assertTrue(relay_send.others_at_work(self.state, self.job(), CHAT))
        send = self.send()
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY))
        relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send, text="查完了")
        self.wait()
        send.assert_called_once()
        self.assertIn("2 个话题", json.dumps(send.call_args.args[4], ensure_ascii=False))

    def test_a_merged_card_is_not_routed_to_a_topic(self):
        """引用直达 is for a card that is one topic's alone: a merged relay card is several topics', so a quote of it stays
        the butler's (a single topic's relay card routes a quote to that topic: test_butler_relay OriginTest)."""
        from covey.core.topics import routed_topic
        self.working()
        send = self.send()
        relay(self.state, self.job(), DONE, send=send, text=REPLY)
        relay(self.state, self.job("main-t2", 10, topic=OTHER), DONE, send=send, text="查完了")
        self.wait()
        self.assertEqual(("", BUTLER), (routed_topic(self.state, CHAT, "om_relay"),
                                        message_topic(self.state, CHAT, "om_relay")))


class StaleTest(MergeCase):
    """A relay left PENDING past two merge windows (its window thread never took it) goes from the outbox loop, once."""

    def pending(self):
        self.working()
        send = self.send()
        self.assertEqual(relay_send.PENDING, relay(self.state, self.job(), DONE, send=send, text=REPLY))
        self.later.clear()  # Its runner died with its window.
        return send

    def test_a_relay_left_over_two_windows_is_sent_once_by_the_outbox_step(self):
        from covey.app.turns import outbox
        send = self.pending()
        path = relay_send.relay_path(self.state, job_key("main-t1", 9))
        now = read_object(path)["at"]
        self.assertEqual([], relay_send.flush_stale(self.state, send, now=now + 30))
        send.assert_not_called()  # Within two windows: its own window's.
        late = now + 2 * relay_send.MERGE_SECONDS + 1
        self.assertEqual([job_key("main-t1", 9)],
                         relay_send.flush_stale(self.state, send, now=late))
        send.assert_called_once()
        self.assertEqual("sent", read_object(path)["state"])
        self.assertEqual([], relay_send.flush_stale(self.state, send, now=late + 5))
        send.assert_called_once()
        self.assertTrue(callable(outbox.relay_stale))

    def test_the_outbox_loop_runs_the_step(self):
        from covey.app.turns import outbox
        gateway, ctx = mock.Mock(), mock.Mock(state_dir=self.state, profile=None)
        with mock.patch.object(outbox, "every") as every:
            outbox.run(gateway, ctx)
        self.assertIn(outbox.relay_stale, every.call_args.args)


class CardTest(unittest.TestCase):
    def test_the_merged_card(self):
        built, text = merged_card([{"label": "T12", "title": "改看板", "lead": "按钮改好了", "url": "https://x/t12"},
                                   {"label": "T13", "title": "", "lead": ""}])
        head, first, second, hint = built["body"]["elements"]
        # A reply to it is the butler's (it holds several topics): its last line says so (T647 P1-A2).
        self.assertEqual("<font color='grey'>回复这张卡是跟管家说；要接着跟某个话题说，点那一行进话题</font>", hint["content"])
        self.assertTrue(head["content"].startswith("**2 个话题做完了** <text_tag color='green'>有结果</text_tag>"))
        # Each row is one block, the whole of it opening its topic; one whose link is not known opens nothing.
        self.assertEqual([{"type": "open_url", "default_url": "https://x/t12"}], first["behaviors"])
        self.assertNotIn("behaviors", second)
        # Each row: the topic's T number as its badge (its own link too, a click on it stops there), the title bold
        # and the lead grey beside it.
        badge, words = (column["elements"][0] for column in first["elements"][0]["columns"])
        self.assertEqual(("topic-0", "<font color='white'>**T12**</font>", "https://x/t12"),
                         (badge["background_style"], badge["elements"][0]["content"], badge["behaviors"][0]["default_url"]))
        self.assertEqual("**改看板**\n<font color='grey'>按钮改好了</font>", words["content"])
        badge, words = (column["elements"][0] for column in second["elements"][0]["columns"])
        self.assertNotIn("behaviors", badge)
        self.assertEqual("**T13**", words["content"])  # Nothing else to say: the number again, not an empty line.
        self.assertEqual({"topic-0", "topic-5"}, set(built["config"]["style"]["color"]))  # 12 × 5 % 12, 13 × 5 % 12.
        self.assertEqual(text, "**2 个话题做完了**\n- T12 改看板：按钮改好了\n- T13\n\n回复这张卡是跟管家说；要接着跟某个话题说，点那一行进话题")

    def test_a_row_counts_its_turns_files(self):
        built, text = merged_card([{"label": "T12", "title": "改看板", "lead": "按钮改好了", "files": 3},
                                   {"label": "T13", "title": "查日志", "lead": "", "files": 1}])
        first, second = (row["elements"][0]["columns"][1]["elements"][0]["content"] for row in built["body"]["elements"][1:3])
        self.assertEqual("**改看板**\n<font color='grey'>按钮改好了 · 产物 3 个</font>", first)
        self.assertEqual("**查日志**\n<font color='grey'>产物 1 个</font>", second)
        self.assertIn("- T12 改看板：按钮改好了（产物 3 个）", text)


    def test_too_many_for_one_card_the_last_go_on_one_line(self):
        """30 topics split across paged merged cards so every topic keeps a clickable row; overflow past MAX_PAGES falls
        back to MERGED_MORE on the last page."""
        from covey.cards.elements import element_count
        from covey.cards.pages import MAX_PAGES, PAGE_NODES, Paged, fits
        from covey.cards.relay_card import MERGED_MORE
        rows = [{"label": f"T{n}", "title": f"第 {n} 个话题", "lead": "做完了，结论在话题里" * 3, "files": 2,
                 "url": f"https://applink.feishu.cn/client/thread/open?open_chat_id=oc_{n:040d}&open_thread_id=omt_{n:040d}"}
                for n in range(100, 130)]
        whole, _ = merged_card(rows)
        self.assertFalse(fits(whole))
        with mock.patch.object(relay_send, "linked", side_effect=lambda state, chat, built, text, profile, cards=None: (built, text)):
            built, text = relay_send.merged_fit("/absolute/state", "oc_x", rows, {}, None)
        self.assertIsInstance(built, Paged)
        self.assertGreater(len(built.pages), 1)
        self.assertLessEqual(len(built.pages), MAX_PAGES)
        all_shown = ""
        for idx, page in enumerate(built.pages, 1):
            self.assertTrue(fits(page.card))
            self.assertLessEqual(element_count(page.card), PAGE_NODES)
            page_json = json.dumps(page.card, ensure_ascii=False)
            self.assertIn("30 个话题做完了", page_json)
            self.assertIn(f"{idx}/{len(built.pages)}", page_json)
            all_shown += page_json
        for row in rows:
            self.assertIn(f"**{row['label']}**", all_shown)
        self.assertEqual(text.count("\n- T"), 30)  # The Markdown, sent when the card is refused, lists them all.

        # Past MAX_PAGES cards, the excess rows go on the last card's MERGED_MORE line.
        huge = [{"label": f"T{n}", "title": f"第 {n} 个话题", "lead": "做完了，结论在话题里" * 3, "files": 2,
                 "url": f"https://applink.feishu.cn/client/thread/open?open_chat_id=oc_{n:040d}&open_thread_id=omt_{n:040d}"}
                for n in range(100, 230)]
        with mock.patch.object(relay_send, "linked", side_effect=lambda state, chat, built, text, profile, cards=None: (built, text)):
            paged_huge, _ = relay_send.merged_fit("/absolute/state", "oc_x", huge, {}, None)
        self.assertIsInstance(paged_huge, Paged)
        self.assertEqual(len(paged_huge.pages), MAX_PAGES)
        for page in paged_huge.pages:
            self.assertTrue(fits(page.card))
            self.assertLessEqual(element_count(page.card), PAGE_NODES)
        last_json = json.dumps(paged_huge.pages[-1].card, ensure_ascii=False)
        shown_all = "".join(json.dumps(p.card, ensure_ascii=False) for p in paged_huge.pages)
        left = [row["label"] for row in huge if f"**{row['label']}**" not in shown_all]
        self.assertTrue(left)
        self.assertIn(MERGED_MORE.format(n=len(left), labels="、".join(left)), last_json)


    def test_a_card_over_its_nodes_does_not_fit_however_small(self):
        from covey.cards.pages import PAGE_NODES, fits
        small = {"schema": "2.0", "body": {"elements": [{"tag": "hr"} for _ in range(PAGE_NODES)]}}
        self.assertTrue(fits(small))
        small["body"]["elements"].append({"tag": "hr"})
        self.assertFalse(fits(small))  # A few hundred bytes, yet CardKit would refuse it (300305).


class RunnerTest(unittest.TestCase):
    def test_a_relay_window_does_not_hold_the_topic_but_the_exit_waits_for_it(self):
        before = set(threading.enumerate())
        done = threading.Event()
        thread = threading.Thread(target=done.wait, args=(5,), name=background.RELAY, daemon=True)
        thread.start()
        started = time.monotonic()
        runner._wait_background(before, uploads=False)  # Before done.json: not waited for.
        self.assertLess(time.monotonic() - started, 1)
        self.assertIn(background.RELAY, runner.BACKGROUND)
        done.set()
        runner._wait_background(before)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
