"""Read-only visibility of registered open Feishu group topics for the butler and project leads:
topic_read, topics_search, private-chat topic_links.linkify, group permission boundaries,
and strict refusal on all write operations."""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from support.records import write_job, write_topic
from support.world import UnifiedCase

from covey.app import topic_links
from covey.app.butler import batch_switch, butler_search, butler_tools, butler_topics
from covey.app.butler.butler_env import ButlerEnv
from covey.app.project import project_members, project_tools
from covey.core import butler, butler_requests, groups, projects, spaces
from covey.core.history_storage import append_history
from covey.core.state import utc_now_iso, write_json, write_private_text

DM_CHAT = "oc_owner_dm"
GROUP_CHAT = "oc_team_alpha"
GROUP_B_CHAT = "oc_team_beta"
UNREG_CHAT = "oc_unregistered"
LEFT_CHAT = "oc_left_group"
EXTERNAL_CHAT = "oc_external_group"
INACTIVE_CHAT = "oc_inactive_group"
PROXY_CHAT = "oc_proxy_group"

OWNER_ID = "ou_owner_0001"
MEMBER_ID = "ou_colleague_a1b2c3d4"
UNKNOWN_MEMBER_ID = "ou_member_99887766"

GROUP_TOPIC = "3a3b" * 8
GROUP_B_TOPIC = "4a4b" * 8
DM_TOPIC = "1a1b" * 8
UNREG_TOPIC = "2a2b" * 8
LEFT_TOPIC = "5a5b" * 8
EXTERNAL_TOPIC = "6a6b" * 8
INACTIVE_TOPIC = "7a7b" * 8
PROXY_GROUP_TOPIC = "8a8b" * 8
PROXY_FLAG_TOPIC = "9a9b" * 8
FALLBACK_TOPIC = "aa1b" * 8


def _detail(message_id, thread="", position="7", thread_position=None):
    item = {"message_id": message_id, "thread_id": thread, "message_position": position}
    if thread_position is not None:
        item["thread_message_position"] = thread_position
    return {"data": {"items": [item]}}


class GroupTopicReadonlyTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.app.runtime.owner_open_id = OWNER_ID
        self.app.runtime.access.remember_owner_chat(DM_CHAT)
        write_json(self.state / "bot-identity.json", {"owner": OWNER_ID, "owner_name": "李华"})
        self.env = ButlerEnv(
            runtime=self.app.runtime,
            topics=self.app.topics,
            messenger=self.app.messenger,
            voice=self.app.voice,
            state_dir=self.state,
            profile="unit",
        )
        self.addCleanup(butler_search._checkpoints.clear)
        self.addCleanup(topic_links._index_cache.clear)
        self.addCleanup(butler_tools._numbers.clear)
        self.addCleanup(butler_topics._numbered.clear)
        self.turns = 0

    def register_open_group(self, chat_id, *, title="", names=None, left=False):
        groups.save_group(
            self.state,
            chat_id,
            lambda rec: groups.activated(rec, OWNER_ID, False),
        )
        if title or names or left:
            spaces.note_group(
                self.state,
                chat_id,
                kind=spaces.TEAM,
                title=title or None,
                names=names,
                left=True if left else None,
            )

    def seed_topic(
        self,
        topic_id,
        number,
        title,
        *,
        chat,
        turns=(),
        root_id="",
        thread_id="",
        workspace="main-repo",
        extra_topic=None,
    ):
        fields = {
            "topic_id": topic_id,
            "chat_id": chat,
            "topic_number": number,
            "harness_id": "claude",
            "workspace_name": workspace,
            "root_id": root_id or f"om_root_{number}",
        }
        if thread_id:
            fields["thread_id"] = thread_id
        if extra_topic:
            fields.update(extra_topic)
        write_topic(self.state, **fields)
        append_history(self.state / "topics" / topic_id / "history.jsonl", "user", title)
        for item in turns:
            self.turns += 1
            user_text, final_text, sender_id, extra = item
            job_fields = {
                "chat_id": chat,
                "topic_id": topic_id,
                "job_id": self.turns,
                "status": "done",
                "user_text": user_text,
                "final_text": final_text,
                "workspace_name": workspace,
                "card_message_id": f"om_card_{number}_{self.turns}",
                **({"sender_id": sender_id} if sender_id else {}),
                **(extra or {}),
            }
            write_job(self.state, f"job-{number}-{self.turns}", **job_fields)

    def call_tool(self, name, job_key="main-1", **args):
        handlers = {**butler_tools.TOOLS, **butler_search.TOOLS, **butler_topics.TOOLS, **batch_switch.TOOLS}
        return handlers[name](self.env, butler_requests.Request(f"req-{name}", name, args, job_key, time.time()))

    def make_project_lead(self):
        project_id = "projalpha1"
        lead_topic_id = projects.lead_topic_id(DM_CHAT, project_id)
        write_topic(
            self.state,
            topic_id=lead_topic_id,
            chat_id=DM_CHAT,
            harness_id="claude",
            workspace_name="main-repo",
            project={"id": project_id, "role": projects.LEAD},
        )
        record = projects.new_record(chat_id=DM_CHAT, name="体验优化", project_id=project_id)
        write_json(projects.record_path(self.state, project_id), record)
        write_job(
            self.state,
            "lead-job-1",
            chat_id=DM_CHAT,
            topic_id=lead_topic_id,
            job_id=900,
            status="running",
            user_text="排查群里的问题",
        )
        return project_id, lead_topic_id, "lead-job-1"

    def seed_realistic_group_topic(self):
        """Seed a multi-turn open-group topic matching a real team-group troubleshooting thread:
        turns 1-2 started by a colleague, turn 3 continued by the owner, with checkpoint and pending question."""
        self.register_open_group(GROUP_CHAT, title="研发协作群", names={MEMBER_ID: "张明"})
        cp_path = self.state / "checkpoints" / "group_turn_1.json"
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text(
            json.dumps(
                {
                    "phase": "定位到限流误判",
                    "artifacts": ["/absolute/reports/rate-limit-audit.md"],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.seed_topic(
            GROUP_TOPIC,
            1885,
            "帮我看看插件偶发停住的问题",
            chat=GROUP_CHAT,
            root_id="om_group_root_1885",
            thread_id="omt_group_1885",
            turns=[
                (
                    "帮我看看插件偶发停住的问题",
                    "查出三处协议缺口，详情见 /absolute/reports/rate-limit-audit.md",
                    MEMBER_ID,
                    {"checkpoint_path": str(cp_path)},
                ),
                (
                    "我的开发机报需要重新登录，请排查一下",
                    "看起来像是上游限流被错误归类了",
                    MEMBER_ID,
                    None,
                ),
                (
                    "这个是张明的机器，查一下上游状态码",
                    "确认是 HTTP 429 限流触发了鉴权错误码",
                    OWNER_ID,
                    None,
                ),
            ],
        )
        write_private_text(
            self.state / "questions" / "q_group_1885.json",
            json.dumps(
                {
                    "token": "q_group_1885",
                    "topic_id": GROUP_TOPIC,
                    "chat_id": GROUP_CHAT,
                    "job_id": 3,
                    "status": "pending",
                    "created_at": time.time() - 30,
                    "question_message_id": "om_q_1885",
                    "questions": [
                        {
                            "id": "fix_plan",
                            "header": "修复方式",
                            "question": "是否先拆分错误码再补重试？",
                            "options": [{"label": "先拆错误码"}, {"label": "一起修"}],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

    def test_butler_and_lead_topic_read_open_group_with_group_and_speakers(self):
        self.seed_realistic_group_topic()

        # Butler reads by T number (default last 2 turns: turn 2 colleague, turn 3 owner).
        res = self.call_tool("topic_read", topic="T1885")
        self.assertTrue(res["ok"], res)
        text = res["text"]
        first_line = text.splitlines()[0]
        self.assertIn("T1885", first_line)
        self.assertIn("群聊「研发协作群」", first_line)
        self.assertIn("发起人 张明（群成员）", first_line)
        self.assertIn("只读", first_line)
        self.assertIn("张明（群成员）：我的开发机报需要重新登录", text)
        self.assertIn("李华（用户本人）：这个是张明的机器", text)
        self.assertIn("是否先拆分错误码再补重试？", text)
        self.assertEqual(res["data"]["pending_questions"], 1)
        self.assertTrue(res["data"].get("read_only"))

        # Reading only turn #3 (sent by owner) must still report turn #1's colleague as the topic starter.
        turn3 = self.call_tool("topic_read", topic="T1885", job="#3")
        self.assertTrue(turn3["ok"], turn3)
        self.assertIn("发起人 张明（群成员）", turn3["text"].splitlines()[0])
        self.assertIn("李华（用户本人）：这个是张明的机器", turn3["text"])
        self.assertNotIn("查出三处协议缺口", turn3["text"])
        self.assertNotIn("#1 ", turn3["text"])

        # Lookup by hex topic_id works as well.
        by_hex = self.call_tool("topic_read", topic=GROUP_TOPIC, turns=3)
        self.assertTrue(by_hex["ok"], by_hex)
        self.assertIn("张明（群成员）：帮我看看插件偶发停住的问题", by_hex["text"])
        self.assertIn("检查点阶段：定位到限流误判", by_hex["text"])

        # Project lead can also read the open-group topic read-only.
        _, _, lead_job = self.make_project_lead()
        with mock.patch.object(projects, "enabled", return_value=True):
            lead_res = self.call_tool("topic_read", job_key=lead_job, topic="T1885")
        self.assertTrue(lead_res["ok"], lead_res)
        self.assertIn("群聊「研发协作群」", lead_res["text"].splitlines()[0])
        self.assertIn("发起人 张明（群成员）", lead_res["text"].splitlines()[0])

    def test_topic_read_fallbacks_when_group_title_or_member_name_missing(self):
        self.register_open_group(GROUP_B_CHAT)  # Registered & active, no space title or member roster yet.
        self.seed_topic(
            FALLBACK_TOPIC,
            1901,
            "查一下队列积压",
            chat=GROUP_B_CHAT,
            turns=[("查一下队列积压", "目前积压 0 条", UNKNOWN_MEMBER_ID, None)],
        )
        res = self.call_tool("topic_read", topic="T1901")
        self.assertTrue(res["ok"], res)
        first_line = res["text"].splitlines()[0]
        self.assertIn(f"群聊（{GROUP_B_CHAT[-8:]}）", first_line)
        self.assertIn(f"发起人 群成员 {UNKNOWN_MEMBER_ID[-8:]}", first_line)
        self.assertIn(f"群成员 {UNKNOWN_MEMBER_ID[-8:]}：查一下队列积压", res["text"])

    def test_butler_and_lead_topics_search_finds_open_group_with_group_and_starter(self):
        self.seed_realistic_group_topic()
        self.seed_topic(
            DM_TOPIC,
            100,
            "私聊例行巡检",
            chat=DM_CHAT,
            turns=[("查私聊指标", "一切正常", OWNER_ID, None)],
        )
        # Unregistered group topic carrying the same keyword must never appear in search results.
        self.seed_topic(
            UNREG_TOPIC,
            1999,
            "外部未登记群排查",
            chat=UNREG_CHAT,
            turns=[("查 HTTP 429 限流", "未登记群不应被搜到", MEMBER_ID, None)],
        )

        # Clue hits only turn #3 (owner), yet the topic heading must still name turn #1's colleague as starter.
        found = self.call_tool("topics_search", clues=["HTTP 429"])
        self.assertTrue(found["ok"], found)
        text = found["text"]
        self.assertEqual(found["data"]["total"], 1)
        self.assertIn("T1885", text)
        self.assertIn("群聊「研发协作群」", text)
        self.assertIn("发起人 张明（群成员）", text)
        self.assertIn("只读", text)
        self.assertIn("李华（用户本人）", text)
        self.assertNotIn("T1999", text)
        self.assertNotIn(UNREG_TOPIC, text)

        # Project lead topics_search also finds open-group topics read-only.
        _, _, lead_job = self.make_project_lead()
        with mock.patch.object(projects, "enabled", return_value=True):
            lead_found = self.call_tool("topics_search", job_key=lead_job, clues=["/absolute/reports/rate-limit-audit.md"])
        self.assertTrue(lead_found["ok"], lead_found)
        self.assertEqual(lead_found["data"]["total"], 1)
        self.assertIn("群聊「研发协作群」", lead_found["text"])
        self.assertIn("发起人 张明（群成员）", lead_found["text"])
        self.assertIn("张明（群成员）", lead_found["text"])

        # Background warm() caches ended group checkpoints too.
        butler_search._checkpoints.clear()
        warmed = butler_search.ButlerSearch(self.env).warm()
        self.assertEqual(warmed, 1)

    def test_private_chat_linkify_links_open_group_topic_and_respects_boundaries(self):
        self.seed_realistic_group_topic()
        self.register_open_group(GROUP_B_CHAT, title="运维群")
        self.seed_topic(
            GROUP_B_TOPIC,
            1886,
            "运维群巡检",
            chat=GROUP_B_CHAT,
            root_id="om_group_root_1886",
            thread_id="omt_group_1886",
            turns=[("巡检一下", "无告警", MEMBER_ID, None)],
        )
        self.seed_topic(
            DM_TOPIC,
            100,
            "私聊话题",
            chat=DM_CHAT,
            root_id="om_dm_root_100",
            turns=[("私聊任务", "完成", OWNER_ID, None)],
        )
        # Unregistered chat and left group must not link.
        self.seed_topic(UNREG_TOPIC, 1999, "未知群", chat=UNREG_CHAT, root_id="om_unreg_1999", thread_id="omt_unreg")
        self.register_open_group(LEFT_CHAT, title="已退群", left=True)
        self.seed_topic(LEFT_TOPIC, 1998, "退群旧话题", chat=LEFT_CHAT, root_id="om_left_1998", thread_id="omt_left")

        replies = {
            "om_card_1885_3": _detail("om_card_1885_3", thread="omt_group_1885", thread_position="4"),
            "om_dm_root_100": _detail("om_dm_root_100", thread="omt_dm_100"),
            "om_card_100_5": _detail("om_card_100_5", thread="omt_dm_100", thread_position="1"),
            "om_card_1886_4": OSError("message detail unavailable"),
            "om_group_root_1886": OSError("message detail unavailable"),
        }

        def fetch(mid, profile=None):
            val = replies.get(mid)
            if isinstance(val, Exception):
                raise val
            return val or {}

        linked = topic_links.linkify(
            "参考 T1885、T1886 和 T100；忽略 T1999 和 T1998。",
            self.state,
            DM_CHAT,
            fetch=fetch,
        )
        self.assertIn(
            f"[T1885](https://applink.feishu.cn/client/thread/open?open_chat_id={GROUP_CHAT}&open_thread_id=omt_group_1885&thread_position=4)",
            linked,
        )
        # Fallback to saved thread_id when Feishu message detail lookup fails.
        self.assertIn(
            f"[T1886](https://applink.feishu.cn/client/thread/open?open_chat_id={GROUP_B_CHAT}&open_thread_id=omt_group_1886)",
            linked,
        )
        self.assertIn(f"[T100](https://applink.feishu.cn/client/thread/open?open_chat_id={DM_CHAT}&open_thread_id=omt_dm_100", linked)
        self.assertIn("忽略 T1999 和 T1998。", linked)
        self.assertNotIn("omt_unreg", linked)
        self.assertNotIn("omt_left", linked)

        # Group card linkify must NOT cross-link another group's topics.
        in_group_a = topic_links.linkify("看看 T1885 和 T1886", self.state, GROUP_CHAT, fetch=fetch)
        self.assertIn("[T1885](", in_group_a)
        self.assertNotIn("[T1886](", in_group_a)

        # Default topic_numbers (used by tidy_facts for private project assignment) stays private-chat only.
        dm_only = topic_links.topic_numbers(self.state, DM_CHAT)
        self.assertIn(100, dm_only)
        self.assertNotIn(1885, dm_only)

        # Once the bot leaves GROUP_CHAT, linkify cache must invalidate immediately without manual clear.
        spaces.note_group(self.state, GROUP_CHAT, kind=spaces.TEAM, left=True)
        after_leave = topic_links.linkify("再看 T1885", self.state, DM_CHAT, fetch=fetch)
        self.assertEqual("再看 T1885", after_leave)

    def test_visibility_follows_group_access_rules_and_excludes_left_inactive_external_proxy(self):
        self.seed_realistic_group_topic()

        # 1. Unregistered group (bot not in group / never registered).
        self.seed_topic(UNREG_TOPIC, 2001, "未登记", chat=UNREG_CHAT, turns=[("秘密词XYZ", "回执", MEMBER_ID, None)])

        # 2. Bot left the group (space.left == True).
        self.register_open_group(LEFT_CHAT, title="已离开的群", left=True)
        self.seed_topic(LEFT_TOPIC, 2002, "退群", chat=LEFT_CHAT, turns=[("秘密词XYZ", "回执", MEMBER_ID, None)])

        # 3. External group (external == True, active == False).
        groups.save_group(self.state, EXTERNAL_CHAT, lambda rec: groups.activated(rec, OWNER_ID, True))
        self.seed_topic(EXTERNAL_TOPIC, 2003, "外部群", chat=EXTERNAL_CHAT, turns=[("秘密词XYZ", "回执", MEMBER_ID, None)])

        # 4. Deactivated / inactive group.
        groups.save_group(
            self.state,
            INACTIVE_CHAT,
            lambda rec: {**rec, "active": False, "external": False, "deactivated_at": utc_now_iso()},
        )
        self.seed_topic(INACTIVE_TOPIC, 2004, "已停用群", chat=INACTIVE_CHAT, turns=[("秘密词XYZ", "回执", MEMBER_ID, None)])

        # 5. Proxy group (recorded in proxy settings) + proxy-flagged topic inside an active group.
        self.register_open_group(PROXY_CHAT, title="代答群")
        write_json(self.state / "proxy" / "settings.json", {"group_chat_id": PROXY_CHAT})
        self.seed_topic(PROXY_GROUP_TOPIC, 2005, "代答群话题", chat=PROXY_CHAT, turns=[("秘密词XYZ", "回执", MEMBER_ID, None)])
        self.seed_topic(
            PROXY_FLAG_TOPIC,
            2006,
            "代答标记话题",
            chat=GROUP_CHAT,
            extra_topic={"proxy": {"contact": "c1"}},
            turns=[("秘密词XYZ", "回执", MEMBER_ID, None)],
        )

        # Positive control: registered open group is readable.
        self.assertTrue(self.call_tool("topic_read", topic="T1885")["ok"])

        # All disallowed groups/topics are rejected by topic_read (both by T number and hex topic_id).
        for num, tid in (
            ("T2001", UNREG_TOPIC),
            ("T2002", LEFT_TOPIC),
            ("T2003", EXTERNAL_TOPIC),
            ("T2004", INACTIVE_TOPIC),
            ("T2005", PROXY_GROUP_TOPIC),
            ("T2006", PROXY_FLAG_TOPIC),
        ):
            with self.subTest(disallowed=num):
                with self.assertRaises(ValueError):
                    self.call_tool("topic_read", topic=num)
                with self.assertRaises(ValueError):
                    self.call_tool("topic_read", topic=tid)

        # None of them leak into topics_search either.
        search_res = self.call_tool("topics_search", clues=["秘密词XYZ"])
        self.assertTrue(search_res["ok"])
        self.assertEqual(search_res["data"]["total"], 0)

        # Disabling team spaces via Access.spaces blocks open-group visibility too.
        self.app.runtime.access.spaces = spaces.Settings(allow_team_spaces=False)
        with self.assertRaises(ValueError):
            self.call_tool("topic_read", topic="T1885")
        self.assertEqual(self.call_tool("topics_search", clues=["HTTP 429"])["data"]["total"], 0)

    def test_write_operations_still_refuse_open_group_topics(self):
        self.seed_realistic_group_topic()
        write_job(
            self.state,
            "main-1",
            chat_id=DM_CHAT,
            topic_id=butler.butler_topic_id(DM_CHAT),
            job_id=500,
            status="running",
            user_text="帮我操作 T1885 换模型",
        )
        # Read-only lookup succeeds first.
        self.assertTrue(self.call_tool("topic_read", topic="T1885")["ok"])

        # Butler write tools via butler_topics.topic_ref / find_topic must refuse both T number and hex topic_id.
        for ref in ("T1885", GROUP_TOPIC):
            send_res = self.call_tool("topic_send", topic=ref, text="继续排查")
            self.assertFalse(send_res["ok"], f"topic_send should refuse {ref}: {send_res}")
            self.assertIn("只读", send_res["text"])

            fork_res = self.call_tool("topic_fork", topic=ref, title="分叉排查", prompt="接着查")
            self.assertFalse(fork_res["ok"], f"topic_fork should refuse {ref}: {fork_res}")
            self.assertIn("只读", fork_res["text"])

            stop_res = self.call_tool("topic_stop", topic=ref, why="不用查了")
            self.assertFalse(stop_res["ok"], f"topic_stop should refuse {ref}: {stop_res}")
            self.assertIn("只读", stop_res["text"])

        # Butler write tools via butler_tools.resolve() must refuse.
        for tool_name, kwargs in (
            ("topic_priority", {"topic": "T1885"}),
            ("topic_priority", {"topic": "T1885", "remove": True}),
            ("topic_rename", {"topic": "T1885", "title": "改个名字"}),
            ("question_answer", {"topic": "T1885", "answers": {"fix_plan": "先拆错误码"}}),
        ):
            with self.subTest(tool=tool_name, kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, "只读"):
                    self.call_tool(tool_name, **kwargs)

        # Batch switch must refuse group topics too.
        switch_res = self.call_tool("topics_switch", topics=["T1885"], model="sonnet", basis="操作 T1885 换模型")
        self.assertFalse(switch_res["ok"], switch_res)

        # Project lead write tools must refuse group topics and never take them into a project.
        _, _, lead_job = self.make_project_lead()
        with mock.patch.object(projects, "enabled", return_value=True):
            for tool_name, kwargs in (
                ("project_topic_send", {"thread": "T1885", "text": "继续查"}),
                ("project_topic_fork", {"thread": "T1885", "title": "分叉", "prompt": "查"}),
                ("project_topic_stop", {"thread": "T1885", "why": "停"}),
            ):
                with self.subTest(lead_tool=tool_name):
                    res = project_tools.TOOLS[tool_name](
                        self.env,
                        butler_requests.Request(f"req-{tool_name}", tool_name, kwargs, lead_job, time.time()),
                    )
                    self.assertFalse(res["ok"], f"{tool_name} should refuse: {res}")
                    self.assertIn("只读", res["text"])

        joins, refused = project_members.wanted_topics(self.env, DM_CHAT, ["T1885"])
        self.assertEqual(joins, [])
        self.assertEqual(len(refused), 1)
        self.assertIn("只读", refused[0]["why"])

        # Confirm zero side effects on the group topic after all refused write attempts.
        from covey.core.jobs import topic_job_records
        from covey.core.topics import custom_title

        self.assertEqual(len(topic_job_records(self.state, GROUP_TOPIC)), 3)
        self.assertEqual(custom_title(self.state, GROUP_TOPIC), "")
        q_saved = json.loads((self.state / "questions" / "q_group_1885.json").read_text(encoding="utf-8"))
        self.assertEqual(q_saved["status"], "pending")


if __name__ == "__main__":
    unittest.main()
