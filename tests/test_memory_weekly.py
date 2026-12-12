"""记忆自己长's weekly look (T1039, app/memory/memory_weekly.py): what the owner said with no word of "from now on" kept as 听到的, the
week's look that names what he said again and again (反复说的) and what of the memory can go (体检), and that the code alone
decides what reaches 待审核: nothing is in force or put away before he says 采纳."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import UNSET_OFF
from support import make_context
from support.records import write_job, write_topic

from covey.app.memory import memory_learn, memory_tidy, memory_weekly
from covey.core import memory, memory_review, memstore, projects
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.state import write_json

ON = {memory.ENV: "1", memory.LEARN_ENV: "1"}
OWNER, DM = "ou_owner", "oc_dm"
NOW = 1_800_000_000.0
DAY = 86400.0


def envelope(value) -> str:
    """The small model's answer as Claude Code's JSON envelope (app/butler/track_judge.py answer_text)."""
    return json.dumps({"result": json.dumps(value, ensure_ascii=False)})


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                               if not name.startswith(("COVEY_", "LARK_BRIDGE_"))} | UNSET_OFF | ON, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []
        self.runtime = mock.Mock(log=self.logs.append, access=mock.Mock(owner_turn=lambda chat, sender: sender == OWNER))
        self.ctx = make_context(Path(tmp.name))
        self.state = Path(self.ctx.state_dir)
        for number in (1, 2, 3, 4):
            write_topic(self.state, topic_id=f"t{number}", topic_number=700 + number, origin={"title": f"话题{number}"})

    def heard(self, rows):
        """听到的 as the turns would have left it: (topic, at, line) each."""
        write_json(memory_weekly.heard_path(self.state), {"version": 1, "rows": [
            {"at": at, "topic": topic, "project": project, "lines": [line], "number": 700 + int(topic[1:])}
            for topic, at, line, project in rows]}, ensure_ascii=False)

    def asker(self, answer):
        asked = []

        def ask(system, data):
            asked.append((system, json.loads(data)))
            return envelope(answer)
        return ask, asked


class HearTest(Case):
    def test_only_his_correction_lines_are_kept_never_an_option_a_forward_a_quote_or_code(self):
        said = "\n".join(["删掉（推荐）", "王小明：这个别动", "> 你别再这样", "```", "别用 rm -rf", "```", "附件：图片 1 张",
                          "能不能大白话给我介绍一下", "这页字太多了，看不过来", "第三行也不要再写了"])
        self.assertEqual(memory_weekly.lines_of(said), ["能不能大白话给我介绍一下", "这页字太多了，看不过来"])
        self.assertEqual(memory_weekly.lines_of("帮我看看这个"), [])  # No mark of a correction.
        self.assertEqual(memory_weekly.lines_of("太" + "长" * 300), [])  # A line past LINE_CHARS is a paste.

    def turn(self, user_text, *, sender=OWNER, key="om_1", **record):
        path = self.state / f"cp-{key}.json"
        write_json(path, {"phase": "完成"})
        write_job(self.state, key, job_id=1, topic_id="t1", chat_id=DM, status="done", user_text=user_text, message_id=key,
                  workspace_name="ws", checkpoint_path=str(path), sender_id=sender, final_text="好的", **record)
        return ReplyJob(job_id=1, user_text=user_text, chat_id=DM, message_id=key, timeout=0, sender_id=sender, topic_id="t1")

    def after(self, job):
        gateway = mock.Mock(runtime=self.runtime, topics=mock.Mock(apps={}))
        with mock.patch.object(memory_learn, "start"):
            memory_learn.after_turn(gateway, mock.Mock(), job, self.ctx)

    def test_a_turn_of_his_with_no_cue_is_heard_and_none_of_anyone_elses(self):
        self.after(self.turn("能不能大白话给我介绍一下？"))
        rows = memory_weekly.heard(self.state, now=None)
        self.assertEqual([row["lines"] for row in rows], [["能不能大白话给我介绍一下？"]])
        self.assertEqual(rows[0]["topic"], "t1")
        self.after(self.turn("能不能大白话给我介绍一下？", sender="ou_other", key="om_2"))  # Someone else in the chat.
        self.after(self.turn("[Bridge 叫醒] 太慢了，别再等", key="om_3"))  # The Bridge's own words.
        self.assertEqual(len(memory_weekly.heard(self.state)), 1)

    def test_with_the_learning_off_nothing_is_heard(self):
        with mock.patch.dict(os.environ, {memory.LEARN_ENV: "0"}):
            self.after(self.turn("能不能大白话给我介绍一下？"))
        self.assertEqual(memory_weekly.heard(self.state), [])

    def test_rows_older_than_two_weeks_go_and_the_ledger_is_bounded(self):
        record = {"topic_id": "t1"}
        self.assertTrue(memory_weekly.hear(self.state, record, "别再这样写结论了", now=NOW))
        self.assertTrue(memory_weekly.hear(self.state, record, "别再那样写结论了", now=NOW + 15 * DAY))
        self.assertEqual([row["lines"] for row in memory_weekly.heard(self.state, now=NOW + 15 * DAY)], [["别再那样写结论了"]])
        with mock.patch.object(memory_weekly, "MAX_ROWS", 3):
            for n in range(5):
                memory_weekly.hear(self.state, record, f"别再这样写结论了 {n}", now=NOW + 16 * DAY + n)
        self.assertEqual(len(memory_weekly.heard(self.state, now=NOW + 17 * DAY)), 3)


GOOD = [("t1", NOW - 5 * DAY, "这儿有点没太懂，能不能大白话给我介绍一下", ""),
        ("t2", NOW - 4 * DAY, "上述你这里的答案用大白话给我解释一下吧", ""),
        ("t3", NOW - 3 * DAY, "这个能大白话解释一下么？为啥可以这样做", ""),
        ("t1", NOW - 2 * DAY, "感觉这个写起来不对，不要只在当前文档上修改", ""),
        ("t2", NOW - 2 * DAY, "不对呀，这个能不能重写一遍啊", ""),
        ("t3", NOW - 1 * DAY, "这个文档需要重写，中间过程的东西不用突出", "")]


def evidence(*pairs):
    return [{"id": f"f{n}", "quote": quote} for n, quote in pairs]


class RepeatsTest(Case):
    def test_what_he_said_in_three_topics_on_three_days_goes_in_with_his_words_and_nothing_else_does(self):
        self.heard(GOOD)
        answer = {"repeats": [
            {"text": "给我解释结论或方案时，先用大白话说清楚", "evidence": evidence((1, "能不能大白话给我介绍一下"),
                                                                    (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))},
            # Three one-off asks of three documents: no run of words they all share (the anchor).
            {"text": "文档写得不对时整篇重写，不在旧稿上修补", "evidence": evidence((4, "不要只在当前文档上修改"),
                                                                     (5, "能不能重写一遍"), (6, "这个文档需要重写"))},
            # A quote that is not his words.
            {"text": "回复要短", "evidence": evidence((1, "回复要短一点"), (2, "用大白话"), (3, "大白话"))}]}
        ask, asked = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 1)
        sent = asked[0][1]
        self.assertEqual([frag["said"] for frag in sent["fragments"]][:1], ["这儿有点没太懂，能不能大白话给我介绍一下"])
        self.assertNotIn("_row", sent["fragments"][0])  # The ledger's own fields never reach the model.
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["flags"], item["suggest"]), ("learn", ["repeat"], {"kind": "rule", "scope": "global"}))
        self.assertEqual(item["text"], "给我解释结论或方案时，先用大白话说清楚")
        self.assertIn("「能不能大白话给我介绍一下」T701", item["quote"])
        self.assertEqual(item["origin"], {"topic_key": "t3", "topic_number": 703})
        # 采纳 writes his rule, in force from the next turn on.
        done = memory_review.decide(self.state, item["key"], "accept", now=NOW)
        entry = memstore.find(self.state, done["refs"][0])
        self.assertEqual((entry.kind, entry.scope, entry.said, entry.status), ("rule", "global", "owner", "active"))

    def test_while_one_is_open_none_is_asked_and_one_turned_down_never_comes_back(self):
        self.heard(GOOD)
        answer = {"repeats": [{"text": "给我解释结论时用大白话说", "evidence": evidence(
            (1, "能不能大白话给我介绍一下"), (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))}]}
        ask, asked = self.asker(answer)
        rows = memory_weekly.heard(self.state, now=NOW)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW), 1)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW), 0)
        self.assertEqual(len(asked), 1)  # One still open: the model is not asked.
        [item] = memstore.review_items(self.state)
        memory_review.decide(self.state, item["key"], "reject", now=NOW)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW + WEEK_LATER), 0)
        self.assertEqual(asked[-1][1]["known"][-1], {"where": "拒过", "text": "给我解释结论时用大白话说"})
        self.assertEqual(memstore.review_items(self.state), [])

    def test_one_topic_or_one_day_a_grant_this_machine_or_a_line_in_use_is_never_proposed(self):
        same_topic = [("t1", NOW - 5 * DAY + n * DAY, line, "") for n, line in
                      enumerate(("改完别问我，直接上线", "改完别问我，直接合入", "改完别问我，直接发布"))]
        self.heard(same_topic + [("t2", NOW - DAY, "改完别问我，直接部署到本机", ""), ("t3", NOW - DAY, "改完别问我直接部署吧", "")])
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文，会话再长也不换成英文", now=NOW - 9 * DAY)
        answer = {"repeats": [
            {"text": "改完别问我", "evidence": evidence((1, "改完别问我"), (2, "改完别问我"), (3, "改完别问我"))},
            {"text": "改完直接部署到本机，不用问", "evidence": evidence((1, "改完别问我"), (4, "改完别问我"), (5, "改完别问我"))},
            {"text": "回复主人用中文，会话再长也不换成英文", "evidence": evidence((1, "改完别问我"), (4, "改完别问我"), (5, "改完别问我"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)

    def test_said_again_in_one_project_alone_it_is_that_projects(self):
        pid = "a1b2c3d4e5f6"
        self.heard([(topic, at, line, pid) for topic, at, line, _ in GOOD[:3]])
        answer = {"repeats": [{"text": "解释结论时用大白话说", "evidence": evidence(
            (1, "能不能大白话给我介绍一下"), (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))}]}
        ask, _ = self.asker(answer)
        memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW)
        [item] = memstore.review_items(self.state)
        self.assertEqual(item["suggest"], {"kind": "rule", "scope": "project", "project_key": pid})

    def test_the_same_mechanical_mistake_said_in_three_topics_is_a_check_for_the_code_not_a_rule(self):
        lines = ("怎么又把 kind 参数写错了，应该是 rule", "kind 参数写错了，应该是 rule 吧", "又是 kind 参数写错了，应该是 rule")
        self.heard([(f"t{n}", NOW - (5 - n) * DAY, line, "") for n, line in enumerate(lines, 1)])
        answer = {"repeats": [{"text": "调用记忆工具时 kind 参数填 rule", "evidence": evidence(
            (1, "kind 参数写错了，应该是 rule"), (2, "kind 参数写错了，应该是 rule"), (3, "kind 参数写错了，应该是 rule"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)
        self.assertEqual(memstore.review_items(self.state), [])

    def test_one_text_pasted_in_three_topics_counts_once(self):
        pasted = "- 总方案：先读第 1、2、4 节，别动别的文件，按里面写的做"
        self.heard([("t1", NOW - 5 * DAY, pasted, ""), ("t2", NOW - 4 * DAY, pasted, ""), ("t3", NOW - 3 * DAY, pasted, "")])
        answer = {"repeats": [{"text": "先读总方案再动手", "evidence": evidence((1, "别动别的文件"), (2, "别动别的文件"),
                                                                       (3, "别动别的文件"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)


WEEK_LATER = 7 * DAY


class CheckTest(Case):
    def entries(self):
        old = memstore.add(self.state, kind="rule", scope="global", text="遇到 frontier_llm 拦截就换 Antigravity", now=NOW - 9 * DAY)
        new = memstore.add(self.state, kind="rule", scope="global", text="遇到 frontier_llm 拦截一律直接切 Antigravity 重跑",
                           now=NOW - 8 * DAY)
        fresh = memstore.add(self.state, kind="note", scope="global", text="周报放在 docs/weekly", now=NOW - DAY)
        return old, new, fresh

    def test_a_duplicate_is_proposed_to_go_and_only_采纳_puts_it_away_one_undo_back(self):
        old, new, _ = self.entries()
        ask, asked = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "两条说的是同一件事"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        self.assertEqual({row["code"] for row in asked[0][1]["entries"]} >= {old.code, new.code}, True)
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["items"], item["title"]), ("archive", [old.ref], "和另一条说的是同一件事"))
        self.assertIn("留下「", item["text"])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")  # Nothing put away before 采纳.
        done = memory_review.decide(self.state, item["key"], "accept", now=NOW)
        self.assertEqual(memstore.find(self.state, old.ref).status, "archived")
        self.assertEqual(memstore.find(self.state, new.ref).status, "active")
        memstore.undo(self.state, done["undo_token"])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")

    def test_turned_down_the_same_entries_are_never_proposed_again(self):
        old, new, _ = self.entries()
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "重复"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        memory_review.decide(self.state, item["key"], "reject", now=NOW)
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        ask, _ = self.asker({"archive": [{"kind": "outdated", "codes": [old.code], "why": "换了个说法再提一次"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + WEEK_LATER), 0)

    def test_an_entry_he_wrote_lately_an_unknown_code_or_a_duplicate_with_nothing_kept_is_never_proposed(self):
        old, new, fresh = self.entries()
        ask, _ = self.asker({"archive": [
            {"kind": "outdated", "codes": [fresh.code], "why": "过时"},  # Written a day ago.
            {"kind": "outdated", "codes": ["RZZZZZ"], "why": "没有这条"},
            {"kind": "duplicate", "codes": [old.code], "why": "没写留哪条"},
            {"kind": "duplicate", "codes": [old.code], "keep": old.code, "why": "留的就是收的"},
            {"kind": "merge", "codes": [old.code], "why": "不认识的一种"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)
        self.assertEqual(memstore.review_items(self.state), [])

    def test_the_homes_agents_md_is_read_and_a_line_written_there_is_proposed_to_go(self):
        home = Path(self.state) / "home"
        home.mkdir()
        (home / "AGENTS.md").write_text("- 写文件用文件工具或带引号的 heredoc\n", encoding="utf-8")
        line = memstore.add(self.state, kind="note", scope="global", text="写文件用带引号的 heredoc，别让反引号被执行", now=NOW - 9 * DAY)
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文", now=NOW - 9 * DAY)
        ask, asked = self.asker({"archive": [{"kind": "agents", "codes": [line.code], "why": "AGENTS.md 已写"}]})
        self.assertEqual(memory_weekly.check(self.state, str(home), ask, now=NOW), 1)
        self.assertIn("heredoc", asked[0][1]["agents"])


class RunTest(Case):
    def test_the_look_waits_a_week_from_the_first_row_heard_then_comes_once_a_week(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        ask, asked = self.asker({"repeats": [], "archive": []})
        self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW - 2 * DAY, ask=ask), {})  # Not a week yet.
        done = memory_weekly.run(self.runtime, None, self.state, now=NOW, ask=ask)
        self.assertEqual((done["repeats"], done["heard"]), (0, 25))
        self.assertEqual(len(asked), 1)  # 体检 with fewer than two entries in use asks nothing.
        self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW + DAY, ask=ask), {})
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + 7 * DAY)
        self.assertTrue(any(line.startswith("memory weekly repeats=0") for line in self.logs))

    def test_a_look_that_failed_is_tried_again_a_day_later_and_none_with_the_learning_off(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文", now=NOW - 9 * DAY)
        memstore.add(self.state, kind="rule", scope="global", text="开工前先看现状", now=NOW - 9 * DAY)

        def broken(system, data):
            raise memory_weekly.Failed("timeout")
        done = memory_weekly.run(self.runtime, None, self.state, now=NOW, ask=broken)
        self.assertEqual(done["failed"], ["repeats:timeout", "archive:timeout"])
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + DAY)
        with mock.patch.dict(os.environ, {memory.LEARN_ENV: "0"}):
            self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW + 2 * DAY, ask=broken), {})

    def test_without_a_model_the_week_is_tried_again_the_next_day(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        with mock.patch.object(memory_weekly.assist, "route", return_value=memory_weekly.assist.Route(why="none")):
            self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW), {})
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + DAY)

    def test_the_tidy_workers_round_runs_it_and_the_digests_view_never_does(self):
        tidy = memory_tidy.MemoryTidy(self.runtime, topics=None)
        with mock.patch.object(memory_weekly, "run") as weekly:
            tidy.view(self.ctx, "oc_x", "21:30", now=NOW)
            weekly.assert_not_called()
            tidy.round(self.ctx, now=NOW)
        weekly.assert_called_once()
        self.assertEqual(weekly.call_args.args[2], Path(self.ctx.state_dir))


class GuardTest(Case):
    """The guards added after the second look (T1039, with T1038's review)."""

    def test_accept_all_never_takes_a_收起建议_named_or_not(self):
        old = memstore.add(self.state, kind="rule", scope="global", text="遇到拦截就换 Antigravity", now=NOW - 9 * DAY)
        new = memstore.add(self.state, kind="rule", scope="global", text="遇到拦截一律直接切 Antigravity 重跑", now=NOW - 8 * DAY)
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "重复"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        rule = memstore.review_put(self.state, {"type": "learn", "text": "回复先给结论", "suggest": {"kind": "rule", "scope": "global"}})[0]
        [archive] = [row["key"] for row in memstore.review_items(self.state) if row["type"] == "archive"]
        done = memory_review.decide_all(self.state, "accept_all", now=NOW)
        self.assertEqual(done["decided"], [rule])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        named = memory_review.decide_all(self.state, "accept_all", keys=[archive], now=NOW)
        self.assertEqual((named["decided"], [row["key"] for row in named["failed"]]), ([], [archive]))
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        self.assertIn(archive, [row["key"] for row in memstore.review_items(self.state)])  # Still open, for its own 采纳.

    def test_a_line_he_answered_不记_on_a_question_card_is_never_proposed(self):
        pid = "a1b2c3d4e5f6"
        projects.create(self.state, projects.new_record(chat_id=DM, name="记忆", goal="记忆重构", project_id=pid, now=NOW - 20 * DAY))
        memstore.add_decision(self.state, scope="project", owner_key=pid,
                              text="主人答：要不要记一条你的规矩：“话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）”？→不记",
                              now=NOW - 10 * DAY)
        memstore.add_decision(self.state, scope="project", owner_key=pid, text="主人答：要不要记成规矩：“改完先跑测试”？→记成规矩（推荐）",
                              now=NOW - 10 * DAY)
        self.assertEqual(memory_weekly.declined(self.state), ["话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）"])
        self.heard([("t1", NOW - 5 * DAY, "你问问neon看看这个方案", ""), ("t2", NOW - 4 * DAY, "感觉不对，你和Neon多聊聊", ""),
                    ("t3", NOW - 3 * DAY, "时间还是太久，拉neon一起出主意", "")])
        ask, asked = self.asker({"repeats": [{"text": "做方案时多拉另一家模型一起出主意", "evidence": evidence(
            (1, "你问问neon"), (2, "和Neon多聊聊"), (3, "拉neon一起出主意"))}]})
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)
        self.assertIn({"where": "拒过", "text": "话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）"}, asked[0][1]["known"])

    def test_an_automatic_retry_or_the_pages_recover_is_never_his_words(self):
        for message in ("auto-retry-812-1", "recover-op9"):
            with self.subTest(message=message):
                self.assertEqual(memory_learn.not_owner_reason({"message_id": message}, text="以后都先写结论"), "bridge-id")

    def test_the_same_line_again_in_one_topic_is_heard_once(self):
        self.assertTrue(memory_weekly.hear(self.state, {"topic_id": "t1"}, "能不能大白话给我介绍一下", now=NOW))
        self.assertFalse(memory_weekly.hear(self.state, {"topic_id": "t1"}, "能不能大白话给我介绍一下", now=NOW + 60))
        self.assertTrue(memory_weekly.hear(self.state, {"topic_id": "t2"}, "能不能大白话给我介绍一下", now=NOW + 120))
        self.assertEqual(len(memory_weekly.heard(self.state, now=NOW + 180)), 2)

    def entry(self, code, text, scope="global", owner="", state="active", kind="rule"):
        return {"code": code, "kind": kind, "ref": f"{scope}:{code}", "where": "", "project_state": state, "at": "2026-11-01",
                "text": text, "title": text[:10], "scope": scope, "owner_key": owner, "recent": False}

    def test_a_收起建议_keeps_to_one_place_and_never_touches_a_line_of_the_five_kinds_on_likeness(self):
        rows = [self.entry("RA", "遇到拦截就换 Antigravity", "project", "pa"),
                self.entry("RB", "遇到拦截一律切 Antigravity", "project", "pb"),
                self.entry("RG", "遇到拦截一律切 Antigravity 重跑"),
                self.entry("RD", "改完直接部署到本机，别人的机器照常问"),
                self.entry("RE", "改完直接部署到本机"),
                self.entry("RF", "黑客松当天改完直接部署", "project", "pd", state=projects.DONE)]
        def one(**item):
            return memory_weekly.archived({"why": "重复", **item}, rows)
        self.assertIsNone(one(kind="duplicate", codes=["RB"], keep="RA"))  # Another project's line kept for this one's.
        self.assertIsNone(one(kind="duplicate", codes=["RG"], keep="RA"))  # A project's line kept for 全局's.
        self.assertEqual(one(kind="duplicate", codes=["RA"], keep="RG")["items"], ["project:RA"])  # 全局 kept, a project's goes.
        self.assertIsNone(one(kind="duplicate", codes=["RA", "RG"], keep="RB"))  # Lines of two places in one proposal.
        self.assertIsNone(one(kind="duplicate", codes=["RD"], keep="RE"))  # A grant with bounds of its own, on likeness.
        self.assertIsNone(one(kind="conflict", codes=["RA"], keep="RE"))
        self.assertEqual(one(kind="outdated", codes=["RF"])["items"], ["project:RF"])  # A finished project's grant may go.
        self.assertIn("同一个专项", memory_weekly.CHECK_SYSTEM)


class AnchorTest(unittest.TestCase):
    def test_a_run_of_words_every_row_shares_and_never_a_filler_word(self):
        self.assertEqual(memory_weekly.anchor(["能不能大白话介绍", "用大白话解释一下", "大白话说说"]), "大白话")
        self.assertEqual(memory_weekly.anchor(["你问问neon", "和 Neon 多聊聊", "拉NEON一起"]), "neon")
        self.assertEqual(memory_weekly.anchor(["这个不对", "这个重写", "这个文档"]), "")
        self.assertEqual(memory_weekly.anchor(["申请就行", "不用等我", "自己找么"]), "")


if __name__ == "__main__":
    unittest.main()
