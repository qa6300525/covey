"""群里的话题 on the web page (docs/web.md 数据约定 v61): the topics of the groups the Bridge serves go to a page that says contract
GROUPS_FROM or newer (app/web/web_sync.py group_scope), never to an older one nor with ``"groups": false`` in the config; each carries its group
(``chat``: a short key, never the chat id, the group's name, a link to it), who started it (``started_by``) and what the page may do on it
(``ops``); a member's line is the member's (``by`` ``member``); 要你处理 carries the groups' share of the topics the owner started
(``asks.groups``); the page's operations on such a topic run in its group as on one of the chat's (app/web/web_ops.py chat_for: a say
is its next turn told who speaks, a stop says on its cards that the owner stopped it on the page, 不管了 is kept in the group's record); the groups listed (app/access.py web_groups) and their names noted (core/spaces.py note_group)."""
from __future__ import annotations

import time
import unittest
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic

from covey.app import access as access_module
from covey.app.web import web_ops as app_ops
from covey.app.web.web_sync import WebSync
from covey.core import http_upstream, spaces, topic_pins, web_sync
from covey.core.groups import save_group
from covey.core.history_storage import append_history
from covey.core.state import read_object, write_json
from covey.core.topic_seen import read_seen

from test_project_lead import CHAT
from test_web_sync import T0, TOPIC, Ctx, WebCase

GROUP = "oc_group_eval"
OTHER_GROUP = "oc_group_unshown"
GTOPIC = "e" * 32
MTOPIC = "f" * 32
OWNER, MEMBER = "ou_owner", "ou_member_zhang"


class GroupCase(WebCase):
    def setUp(self):
        super().setUp()
        self.groups = {GROUP: "team"}
        self.noted, self.looked = [], []
        self.runtime.access = SimpleNamespace(
            owner_chat=lambda: CHAT, owner_space=lambda: CHAT, feishu_owner_chat=lambda: CHAT,
            feishu_deliverable=lambda c: True, owner_id=lambda: OWNER,
            web_groups=lambda: dict(self.groups), is_owner=lambda user: user == OWNER,
            note_group=lambda chat, **fields: self.noted.append((chat, fields)) or spaces.note_group(self.state, chat, **fields),
            lookup=lambda profile, chat: self.looked.append(("chat", chat)) or {"name": "评测对齐群（新名）"},
            members=lambda profile, chat: self.looked.append(("members", chat)) or [{"id": MEMBER, "name": "张三"}])
        spaces.note_group(self.state, GROUP, title="评测对齐群", names={MEMBER: "张三"})
        self.web.contract = web_sync.GROUPS_FROM

    def group_topic(self, topic=GTOPIC, number=12, sender=OWNER, status="done", chat=GROUP,
                    lines=(("user", "出本周评测周报"), ("assistant", "周报写好了"))):
        write_topic(self.state, topic_id=topic, chat_id=chat, harness_id="claude", topic_number=number, origin={"title": "评测周报"},
                    workspace_name="ws1")
        write_job(self.state, f"k-{topic[:4]}", topic_id=topic, chat_id=chat, job_id=number, status=status, model="opus",
                  card_message_id=f"om_card_{topic[:4]}", message_id=f"om_{topic[:4]}_0", sender_id=sender)
        for i, (role, text) in enumerate(lines):
            append_history(self.state / "topics" / topic / "history.jsonl", role, text,
                           {"message_id": f"om_{topic[:4]}_{i}"} if role == "user" else {})

    def push(self, times=2):
        """The first answer of the page says its contract (heard_answer); the looks after it show the groups."""
        for i in range(times):
            self.sync.push_once(T0 + i * 100)

    def topic_item(self, key):
        found = [each for each in self.web.items("topic") if each["key"] == key]
        return found[-1]["data"] if found else None


class ShownTest(GroupCase):
    def test_a_page_older_than_v61_gets_no_topic_of_a_group(self):
        self.web.contract = web_sync.GROUPS_FROM - 1
        self.topic()
        self.group_topic()
        self.push()
        self.assertIsNotNone(self.topic_item(TOPIC))
        self.assertIsNone(self.topic_item(GTOPIC))
        self.assertNotIn("chat", self.topic_item(TOPIC))

    def test_a_page_before_the_handshake_gets_none_either(self):
        self.web.contract = None
        self.group_topic()
        self.push()
        self.assertIsNone(self.topic_item(GTOPIC))

    def test_groups_false_in_the_config_keeps_them_off_a_new_page(self):
        config = self.state / "web.json"
        write_json(config, {**read_object(config), "groups": False})
        self.sync.client.config = None  # Read again now, not CHECK_SECONDS later.
        self.group_topic()
        self.push()
        self.assertIsNone(self.topic_item(GTOPIC))

    def test_a_v61_page_gets_the_groups_topic_with_its_group_who_started_it_and_what_it_may_do(self):
        self.topic()
        self.group_topic()
        self.push()
        data = self.topic_item(GTOPIC)
        self.assertIsNotNone(data)
        self.assertEqual(data["number"], 12)
        self.assertEqual(data["chat"]["space"], "team")
        self.assertEqual(data["chat"]["name"], "评测对齐群")
        self.assertTrue(data["chat"]["key"].startswith("c_"))
        self.assertNotIn(GROUP, data["chat"]["key"])  # A short hash: the chat id itself is only in the link that opens it.
        self.assertIn("openChatId=" + GROUP, data["chat"]["open_url"])
        self.assertEqual(data["started_by"], {"by": "owner"})
        self.assertNotIn("ops", data)  # The page does on it all it does on one of the chat's.
        private = self.topic_item(TOPIC)
        self.assertFalse({"chat", "started_by", "ops"} & set(private))  # The private chat's topics are as they were.

    def test_a_members_topic_names_them_and_their_line_is_theirs(self):
        self.group_topic(MTOPIC, 13, sender=MEMBER, lines=(("user", "训练任务 OOM 了"), ("assistant", "改成 8 个进程就好")))
        self.push()
        data = self.topic_item(MTOPIC)
        self.assertEqual(data["started_by"], {"by": "member", "name": "张三"})
        turns = {each["key"]: each["data"] for each in self.web.items("turn") if each["key"].startswith(MTOPIC)}
        first = turns[f"{MTOPIC}:1"]
        self.assertEqual((first["role"], first["by"], first["by_name"]), ("owner", "member", "张三"))

    def test_the_owners_line_in_a_group_stays_his(self):
        self.group_topic()
        self.push()
        first = next(each["data"] for each in self.web.items("turn") if each["key"] == f"{GTOPIC}:1")
        self.assertEqual(first.get("by", "owner"), "owner")
        self.assertNotIn("by_name", first)

    def test_a_quiet_topic_of_a_group_comes_with_the_next_pass_once_the_page_says_v61(self):
        """The groups shown changed (the page just said v61): the next pass starts at once, not FULL_SECONDS on."""
        self.group_topic()  # Done: not hot, only a pass reads it.
        self.sync.push_once(T0)
        self.sync.push_once(T0 + 1)
        self.assertIsNotNone(self.topic_item(GTOPIC))

    def test_a_groups_result_not_seen_is_one_with_the_board_on(self):
        """A group keeps no board record: its finished topic not seen yet is a result (有结果) whatever the private chat's says."""
        from covey.core import topic_seen
        with mock.patch.dict(os.environ, {topic_seen.PINNED_TOPICS_ENV: "1", "COVEY_PINNED_OVERVIEW": "1"}):
            write_json(self.state / "pinned-topics.json", {"chat_id": CHAT, "since": time.time(), "results": {}})
            self.group_topic(MTOPIC, 13, sender=MEMBER)
            write_job(self.state, f"k-{MTOPIC[:4]}", finished_at=time.time() - 60,
                      timings={"backend_started": time.time() - 300, "execution_finished": time.time() - 60})
            self.push()
            data = self.topic_item(MTOPIC)
            self.assertTrue(data["unseen"])
            self.assertEqual((data["tone"], data.get("board")), ("result", "result"))

    def test_a_group_no_longer_shown_has_its_topics_deleted_when_a_pass_ends(self):
        self.group_topic()
        self.push()
        self.assertIsNotNone(self.topic_item(GTOPIC))
        self.groups = {}
        self.sync.scope_read = None
        for i in range(2, 5):
            self.sync.push_once(T0 + i * 100)
        deleted = [row for batch in self.web.upserts for row in batch["deleted"]]
        self.assertTrue(any(row.get("type") == "topic" and row.get("key") == GTOPIC and row.get("ver", 0) > 0 for row in deleted), deleted)

    def test_a_restart_keeps_the_groups_topics_on_the_page(self):
        """A process's first pass began before the page's first answer, so no group was shown yet (group_scope): its end
        deleted every topic of the groups, turns and all, and the next pass pushed them again. Each restart, a deploy. A folder
        with no job left that the page may keep is deleted all the same: by the next pass, which knows the groups."""
        self.topic()
        self.group_topic()
        self.push()
        self.assertIsNotNone(self.topic_item(GTOPIC))
        left = "f" * 32
        write_topic(self.state, topic_id=left, chat_id=CHAT, harness_id="claude", topic_number=40)
        before = len(self.web.upserts)
        again = WebSync(self.runtime, self.env)
        again.client.opener = http_upstream.opener(direct=True)
        for i in range(3, 6):
            again.push_once(T0 + i * 100)
        deleted = [row["key"] for batch in self.web.upserts[before:] for row in batch["deleted"] if row["type"] == "topic"]
        self.assertNotIn(GTOPIC, deleted)
        self.assertNotIn(TOPIC, deleted)
        self.assertIn(left, deleted)

    def test_a_group_the_access_does_not_list_is_not_read(self):
        self.group_topic(chat=OTHER_GROUP)
        self.push()
        self.assertIsNone(self.topic_item(GTOPIC))

    def test_a_running_topic_of_a_group_is_built_by_the_quick_look(self):
        self.group_topic(status="running")
        self.sync.push_hot(T0)  # Learns the contract.
        self.sync.push_hot(T0 + 1)
        self.assertIsNotNone(self.topic_item(GTOPIC))
        self.assertIn(GTOPIC, self.sync.collector.hot)


class AsksTest(GroupCase):
    def waiting(self, topic, number, sender):
        self.group_topic(topic, number, sender=sender, status="waiting_user")
        write_json(self.state / "questions" / f"tokg{number:08d}.json", {
            "token": f"tokg{number:08d}", "chat_id": GROUP, "topic_id": topic, "status": "pending", "created_at": time.time(),
            "question_message_id": f"om_q{number}", "job_id": number,
            "questions": [{"id": "q1", "header": "基线", "question": "用哪一周？", "options": [{"label": "上周", "description": ""}]}]})

    def test_the_groups_share_of_asks_counts_the_owners_topics_only(self):
        self.waiting(GTOPIC, 12, OWNER)
        self.waiting(MTOPIC, 13, MEMBER)
        self.push(3)
        asks = [each["data"] for each in self.web.items("settings") if each["key"] == web_sync.ASKS_KEY][-1]
        self.assertEqual(asks["groups"]["waiting"], 1)
        self.assertEqual(asks["waiting"], 0)  # The private chat's own count is as the cards' (飞书看板 unchanged).
        self.assertEqual(self.topic_item(GTOPIC)["tone"], "waiting")

    def test_without_a_group_shown_asks_has_no_groups_key(self):
        self.web.contract = web_sync.GROUPS_FROM - 1
        self.waiting(GTOPIC, 12, OWNER)
        self.topic(status="waiting_user")
        self.question()
        self.push(3)
        asks = [each["data"] for each in self.web.items("settings") if each["key"] == web_sync.ASKS_KEY]
        self.assertTrue(asks)
        self.assertNotIn("groups", asks[-1])


class OpsTest(GroupCase):
    """The page acts on what it was shown: each test pushes first (the contract heard, the groups read)."""

    def group_topic(self, *args, **fields):
        super().group_topic(*args, **fields)
        self.push()

    def acks(self):
        return {row["op_id"]: (row["state"], row["message"]) for row in self.web.acks}

    def test_seen_on_a_groups_topic_runs_in_its_group(self):
        self.group_topic()
        self.web.op("seen", 1, "op-g1", GTOPIC)
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-g1"], ("done", "已记为看过"))
        self.assertIn(GTOPIC, read_seen(self.state))

    def test_a_pin_is_kept_under_its_group_and_the_page_reads_it(self):
        self.group_topic()
        self.web.op("topic_pin", 1, "op-g2", GTOPIC, pinned=True)
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-g2"], ("done", "已置顶"))
        self.assertIn(GTOPIC, topic_pins.read(self.state, GROUP))
        self.assertNotIn(GTOPIC, topic_pins.read(self.state, CHAT))
        self.push()
        self.assertIn("pinned_at", self.topic_item(GTOPIC))

    def group_app(self):
        """The fake app answers for the group's topic too, its event read in the event's chat."""
        from covey.core.topics import message_topic
        app, case = self.app, self

        def event_context(base, event):
            topic = message_topic(case.state, event["chat_id"], event["message_id"])
            return Ctx(topic, case.state, case.state / "topics" / topic / "history.jsonl")
        app.submission.event_context = event_context
        target = self.target
        self.sync.env.topics.target = lambda state, topic, chat: (
            (app, Ctx(topic, state), {}) if topic == GTOPIC and chat == GROUP else target(state, topic, chat))

    def test_a_say_is_the_groups_topics_next_turn_told_who_speaks(self):
        self.group_topic()
        self.group_app()
        queued = []
        self.app.submission.enqueue_chat_job = lambda ctx, content, chat, message, **fields: (
            queued.append((ctx.topic_id, chat, content, fields.get("prompt_content"), fields.get("sender_id"))), SimpleNamespace(job_id=9))[1]
        self.web.op("say", 1, "op-s1", GTOPIC, text="再加一张按模型的分布图")
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-s1"], ("done", "已开下一轮"))
        self.assertEqual(queued, [(GTOPIC, GROUP, "再加一张按模型的分布图", "发送者：用户\n\n再加一张按模型的分布图", OWNER)])

    def test_a_stop_closes_the_groups_question_saying_the_owner_stopped_it_on_the_page(self):
        self.group_topic(status="waiting_user")
        write_json(self.state / "questions" / "tokg00000012.json", {
            "token": "tokg00000012", "chat_id": GROUP, "topic_id": GTOPIC, "status": "pending", "created_at": T0,
            "question_message_id": "om_qg", "questions": [{"id": "q1", "header": "基线", "question": "用哪一周？", "options": []}]})
        self.group_app()
        self.web.op("stop", 1, "op-st", GTOPIC)
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-st"][0], "done", self.acks())
        saved = read_object(self.state / "questions" / "tokg00000012.json")
        self.assertEqual((saved["status"], saved.get("cancel_reason")), ("cancelled", "web_stop_group"))
        from covey.cards.question_cards import cancel_reason_text
        self.assertEqual(cancel_reason_text(saved), "在网页上停了这个话题")  # U39: no 主人; who and when is the card's grey line.
        from covey.app.questions.question_display import settled_by
        self.assertRegex(settled_by(self.state, saved), r"^(用户|.+) · \d\d:\d\d · 在网页上$")

    def test_an_answer_goes_to_the_groups_question(self):
        self.group_topic(status="waiting_user")
        write_json(self.state / "questions" / "tokg00000013.json", {
            "token": "tokg00000013", "chat_id": GROUP, "topic_id": GTOPIC, "status": "pending", "created_at": T0,
            "question_message_id": "om_qg2", "questions": [{"id": "q1", "header": "基线", "question": "用哪一周？",
                                                            "options": [{"label": "上周", "description": ""}]}]})
        self.group_app()
        self.web.op("answer", 1, "op-an", GTOPIC, token="tokg00000013", answers={"q1": "上周"})
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-an"][0], "done", self.acks())
        self.assertEqual([token for _, token, _, _ in self.app.answers], ["tokg00000013"])

    def test_dismiss_is_kept_in_the_groups_record_never_the_private_chats_board(self):
        from covey.core import topic_seen
        board = {"chat_id": CHAT, "since": T0 - 86400, "dismissed": {TOPIC: {"group": "result", "at": T0}}}
        write_json(self.state / "pinned-topics.json", board)
        with mock.patch.dict(os.environ, {topic_seen.PINNED_TOPICS_ENV: "1", "COVEY_PINNED_OVERVIEW": "1"}):
            self.group_topic(status="failed")
            self.web.op("dismiss", 1, "op-d", GTOPIC)
            self.sync.inbox_once()
            self.assertEqual(self.acks()["op-d"], ("done", "已从看板拿掉"))
            self.assertEqual(read_object(self.state / "pinned-topics.json"), board)  # The private chat's board is as it was.
            self.assertIn(GTOPIC, spaces.read_space(self.state, GROUP)["dismissed"])
            self.web.op("dismiss", 2, "op-d2", GTOPIC)
            self.sync.inbox_once()
            self.assertEqual(self.acks()["op-d2"], ("done", "已经拿掉了"))
            self.sync.collector.touch(GTOPIC)
            self.sync.push_once(T0 + 300)
            self.assertEqual(self.topic_item(GTOPIC).get("board"), "")  # Off 要你处理 on the page, as the chat's 不管了 takes one off.

    def test_without_dismiss_the_groups_stopped_topic_asks(self):
        from covey.core import topic_seen
        with mock.patch.dict(os.environ, {topic_seen.PINNED_TOPICS_ENV: "1", "COVEY_PINNED_OVERVIEW": "1"}):
            self.group_topic(status="failed")
            self.assertEqual(self.topic_item(GTOPIC).get("board"), "stopped")

    def test_a_topic_of_a_group_not_shown_is_refused_as_before(self):
        self.groups = {}
        self.group_topic()
        self.web.op("seen", 1, "op-g3", GTOPIC)
        self.sync.inbox_once()
        state, message = self.acks()["op-g3"]
        self.assertEqual(state, "failed")
        self.assertIn("不在你的私聊里", message)
        self.assertNotIn(GTOPIC, read_seen(self.state))

    def test_with_no_group_shown_an_operation_reads_no_topic_json_more(self):
        self.web.contract = web_sync.GROUPS_FROM - 1
        self.group_topic()
        with mock.patch.object(app_ops, "read_object", wraps=app_ops.read_object) as reads:
            self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "seen", {"topic_key": GTOPIC}), CHAT)
        self.assertEqual(reads.call_count, 0)

    def test_left_group_limits_ops_and_blocks_writes_while_allowing_local_housekeeping(self):
        spaces.note_group(self.state, GROUP, left=True)
        self.group_topic()
        self.group_app()
        data = self.topic_item(GTOPIC)
        self.assertTrue(data["chat"]["left"])
        self.assertEqual(data["ops"], list(web_sync.LEFT_GROUP_OPS))
        self.web.op("say", 1, "op-left-say", GTOPIC, text="还在吗")
        self.web.op("stop", 2, "op-left-stop", GTOPIC)
        self.web.op("seen", 3, "op-left-seen", GTOPIC)
        self.web.op("topic_pin", 4, "op-left-pin", GTOPIC, pinned=True)
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-left-say"], ("failed", "机器人已经不在那个群里，这个话题现在只能看"))
        self.assertEqual(self.acks()["op-left-stop"], ("failed", "机器人已经不在那个群里，这个话题现在只能看"))
        self.assertEqual(self.acks()["op-left-seen"][0], "done")
        self.assertEqual(self.acks()["op-left-pin"][0], "done")

    def test_cold_start_group_op_and_touch_work_before_first_push(self):
        GroupCase.group_topic(self)  # No push() yet: shared.scope and shared.chat_of are both empty.
        self.assertEqual(self.sync.shared.scope, {})
        self.web.op("seen", 1, "op-cold", GTOPIC)
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-cold"], ("done", "已记为看过"))
        # touch_once resolves the group topic via topic.json fallback even without a prior pass.
        self.sync.sent_loaded = True
        self.sync.shared.chat_of.clear()
        self.sync.touch_soon([GTOPIC])
        self.assertGreater(self.sync.touch_once(T0 + 50), 0)
        self.assertIsNotNone(self.topic_item(GTOPIC))

    def test_group_pin_patches_before_ack_and_group_question_pushes_and_wakes_touch(self):
        self.group_topic(status="waiting_user")
        qpath = self.state / "questions" / "tokg00000014.json"
        write_json(qpath, {
            "token": "tokg00000014", "chat_id": GROUP, "topic_id": GTOPIC, "status": "pending", "created_at": T0,
            "question_message_id": "om_qg3", "questions": [{"id": "q1", "header": "基线", "question": "用哪一周？",
                                                            "options": [{"label": "上周", "description": ""}]}]})
        self.group_app()
        # topic_pin patches pinned_at immediately before ack (reading group's pin file, not owner_chat's).
        self.web.op("topic_pin", 1, "op-gpin", GTOPIC, pinned=True)
        self.sync.inbox_once()
        self.assertIn("pinned_at", self.topic_item(GTOPIC))
        # Answering a group question pushes the closed question item right before ack.
        def close_q(ctx, chat, token, fields, event, by=None):
            self.app.answers.append((ctx.topic_id, token, fields, event))
            write_json(qpath, {**read_object(qpath), "status": "answered", "answers": {"q1": {"answers": ["上周"]}},
                               "answered_at": T0 + 20, "answer_event": event})

        before_q = len(self.web.items("question"))
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=close_q):
            self.web.op("answer", 2, "op-gan", GTOPIC, token="tokg00000014", answers={"q1": "上周"})
            self.sync.inbox_once()
        self.assertEqual(self.acks()["op-gan"][0], "done")
        self.assertGreater(len(self.web.items("question")), before_q)
        self.assertEqual(self.web.items("question")[-1]["data"]["state"], "answered")
        # Feishu-side question write wakes asked_topics for group questions too.
        self.assertEqual(self.sync.asked_topics({"tokg00000014"}, CHAT), {GTOPIC})

    def test_group_steer_requeue_keeps_owner_sender_prefix(self):
        self.group_topic(status="running")
        self.group_app()
        captured = []
        self.jobs[GTOPIC] = [SimpleNamespace(job_id=7)]
        self.app.steering.deliver_steer = (
            lambda where, live, text, mid, **kw: captured.append((text, kw)) or {}
        )
        self.web.op("say", 1, "op-gsteer", GTOPIC, text="补一句")
        self.sync.inbox_once()
        self.assertEqual(self.acks()["op-gsteer"][0], "done")
        sent_text, kw = captured[0]
        self.assertEqual(sent_text, "发送者：用户\n\n补一句")
        self.assertEqual(kw.get("shown"), "补一句")
        self.assertEqual(kw["requeue"]["prompt"], "发送者：用户\n\n补一句")
        self.assertTrue(kw["requeue"]["topic"])


class NamesTest(GroupCase):
    def test_a_pass_looks_up_a_group_with_no_name_and_a_starter_with_none_in_a_thread_of_its_own(self):
        spaces.note_group(self.state, "oc_group_new")
        self.groups = {GROUP: "team", "oc_group_new": "team"}
        self.group_topic(MTOPIC, 13, sender="ou_someone_new", chat="oc_group_new")
        self.push(3)
        thread = self.sync.group_thread
        self.assertIsNotNone(thread)
        thread.join(5)
        self.assertIn(("chat", "oc_group_new"), self.looked)
        self.assertNotIn(("chat", GROUP), self.looked)  # Its name was noted just now: not asked again for a day.
        self.assertEqual(spaces.read_space(self.state, "oc_group_new")["title"], "评测对齐群（新名）")

    def test_nothing_is_looked_up_without_a_group_shown(self):
        self.web.contract = None
        self.group_topic()
        self.push(3)
        self.assertIsNone(self.sync.group_thread)
        self.assertEqual(self.looked, [])

    def test_a_failed_lookup_is_logged_and_tried_again_later_only(self):
        spaces.note_group(self.state, "oc_group_new")
        self.groups = {"oc_group_new": "team"}
        self.runtime.access.lookup = lambda profile, chat: (_ for _ in ()).throw(OSError("down"))
        self.push(3)
        self.sync.group_thread.join(5)
        self.assertTrue(any("not looked up" in line for line in self.logs))
        before = self.sync.group_thread
        self.sync.groups_due(self.sync.passer)
        self.assertIs(self.sync.group_thread, before)  # Within GROUP_RETRY_SECONDS: no new thread.


class NoteGroupTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.state = Path(tempfile.mkdtemp(prefix="covey-groups-"))
        self.addCleanup(__import__("shutil").rmtree, self.state, True)

    def test_names_merge_and_a_personal_groups_card_keeps_them(self):
        spaces.note_group(self.state, GROUP, title="评测群", names={MEMBER: "张三"})
        spaces.note_group(self.state, GROUP, names={"ou_li": "李四", "not-an-open-id": "x"})
        spaces.save_space(self.state, GROUP, spaces.PERSONAL, "评测群改")  # app/panels/group_menu.py's write keeps the page's fields.
        record = spaces.read_space(self.state, GROUP)
        self.assertEqual(record["names"], {MEMBER: "张三", "ou_li": "李四"})
        self.assertEqual((record["kind"], record["title"]), (spaces.PERSONAL, "评测群改"))
        self.assertTrue(record["title_at"])

    def test_left_is_noted_and_taken_off(self):
        spaces.note_group(self.state, GROUP, left=True)
        self.assertTrue(spaces.read_space(self.state, GROUP)["left"])
        spaces.note_group(self.state, GROUP, left=False)
        self.assertNotIn("left", spaces.read_space(self.state, GROUP))

    def test_nothing_changed_writes_nothing(self):
        spaces.note_group(self.state, GROUP, names={MEMBER: "张三"})
        path = spaces.space_path(self.state, GROUP)
        stamp = path.stat().st_mtime_ns
        time.sleep(0.01)
        spaces.note_group(self.state, GROUP, names={MEMBER: "张三"})
        self.assertEqual(path.stat().st_mtime_ns, stamp)


class WebGroupsTest(unittest.TestCase):
    """app/access.py web_groups: every group with a record and every personal group, but the owner's chat and the proxy's."""

    def setUp(self):
        import tempfile
        self.state = Path(tempfile.mkdtemp(prefix="covey-groups-"))
        self.addCleanup(__import__("shutil").rmtree, self.state, True)
        self.logs = []
        runtime = SimpleNamespace(state_dir=self.state, owner_open_id=OWNER, log=self.logs.append)
        self.access = access_module.Access(runtime, lookup=lambda profile, chat: {"external": False, "name": "评测对齐群"},
                                           members=lambda profile, chat: [{"id": OWNER, "name": "用户"}])
        write_json(self.state / "owner-chat.json", {"owner": OWNER, "chat_id": CHAT})

    def test_groups_with_a_record_are_listed_with_what_they_are(self):
        save_group(self.state, GROUP, lambda record: {**record, "active": True, "external": False})
        save_group(self.state, "oc_group_ext", lambda record: {**record, "active": False, "external": True})
        found = self.access.web_groups()
        self.assertEqual(found, {GROUP: "team", "oc_group_ext": "external"})

    def test_a_personal_group_is_listed_and_the_proxys_is_not(self):
        save_group(self.state, GROUP, lambda record: {**record, "active": True, "external": False})
        save_group(self.state, "oc_proxy_group", lambda record: {**record, "active": True, "external": False})
        write_json(self.state / "proxy" / "settings.json", {"group_chat_id": "oc_proxy_group"})
        self.access.spaces = spaces.Settings(personal_groups=frozenset({"oc_personal"}))
        found = self.access.web_groups()
        self.assertEqual(found, {GROUP: "team", "oc_personal": "personal"})

    def test_the_list_is_kept_a_while(self):
        self.assertEqual(self.access.web_groups(), {})
        save_group(self.state, GROUP, lambda record: {**record, "active": True, "external": False})
        self.assertEqual(self.access.web_groups(), {})
        with mock.patch.object(access_module, "WEB_GROUPS_SECONDS", 0.0):
            self.assertEqual(self.access.web_groups(), {GROUP: "team"})

    def test_the_owners_at_that_opens_a_group_notes_its_name(self):
        ctx = SimpleNamespace(profile="p")
        self.access.owner_message(ctx, GROUP, OWNER)
        record = spaces.read_space(self.state, GROUP)
        self.assertEqual((record["title"], record["kind"]), ("评测对齐群", spaces.TEAM))


if __name__ == "__main__":
    unittest.main()


class SaidOnWebCardTest(unittest.TestCase):
    """The task card of a turn the owner typed on the web page in a group's topic says so under its row (who and when, "李四 · 14:05 ·
    在网页上", U39; it said 主人在网页工作台说); a turn typed in Feishu, and every turn of the private chat, has no such line."""

    def card(self, message_id, chat):
        from covey.app.clicks.task_card import card_look
        from covey.cards.streaming import SAID_ELEMENT_ID, build_stream_card
        job = SimpleNamespace(job_id=3, message_id=message_id, chat_id=chat, topic_id="e" * 32, user_text="再加一张图", title="",
                              harness_id="claude", kind="chat", topic_label="T12")
        runtime = SimpleNamespace(idempotency_prefix="claude-lark", default_title="Claude Code", element_id="body", card_limit=28000,
                                  compact_text=lambda text, n: text[:n], look=lambda j: card_look(j, False, lambda j: "李四 · 14:05 · 在网页上" if j.chat_id == GROUP and j.message_id.startswith("web-") else ""))
        card = build_stream_card("在做", "再加一张图", runtime, job=job)
        return [e for e in card["body"]["elements"] if e.get("element_id") == SAID_ELEMENT_ID]

    def test_only_a_web_turn_in_a_group_says_whose_words(self):
        said = self.card("web-op-1", GROUP)
        self.assertEqual(len(said), 1)
        self.assertIn("李四 · 14:05 · 在网页上", said[0]["content"])
        self.assertNotIn("主人", said[0]["content"])
        self.assertEqual(self.card("om_x1", GROUP), [])
        self.assertEqual(self.card("web-op-2", CHAT), [])
