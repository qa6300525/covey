"""转成专项提醒 (app/project/topic_promote.py, cards/topic_promote.py, docs/projects.md 转成专项提醒, T1213): an ordinary topic grown
big (context, two long turns in a row, a reading topic asked for heavy work in its thread) is offered a card in its thread once;
转成专项 makes a project of it, 不管了 ends the card, and nothing changes without a click."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic

from covey.app.project import topic_promote as tp
from covey.cards import topic_promote as cards
from covey.core import butler, projects, revisits, turn_source
from covey.core import project_proposals as proposals
from covey.core.jobs import upsert_job_record

CHAT, OWNER, TOPIC = "oc_owner", "ou_owner", "b2" * 16


def timings(seconds, start=1000.0):
    return {"backend_requested": start, "execution_finished": start + seconds}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=518, title="RLAC 质检 review wiki",
                    root_id="om_root")
        self.logs = []
        self.access = SimpleNamespace(agent_chat=lambda chat, group=None: chat == CHAT)
        self.runtime = SimpleNamespace(access=self.access, log=self.logs.append, in_runner=False)
        self.sent = []
        self.patched = []

        def send_message(profile, chat, text, key, **kwargs):
            self.sent.append({"chat": chat, "text": text, "key": key, **kwargs})
            kwargs["on_card"]("om_card")
            return True
        self.messenger = SimpleNamespace(send_message=send_message,
                                         patch_card=lambda profile, message, card: self.patched.append((message, card)) or True)
        self.voice = SimpleNamespace(safe_key=lambda key: key, key=lambda *parts: "-".join(map(str, parts)))
        self.made = []
        self.env = SimpleNamespace(
            chat=lambda: CHAT,
            projects=SimpleNamespace(gather=lambda **kwargs: self.made.append(kwargs) or "p" * 16))
        self.promote = tp.TopicPromote(self.runtime, self.messenger, self.voice, self.env)
        self.enterContext(mock.patch.object(self.promote.words, "topic_rows", return_value=[
            {"label": "T518", "title": "RLAC 质检 review wiki", "link": "", "essence": "", "now": "", "days": 0.4, "turns": 9}]))
        self.ctx = SimpleNamespace(state_dir=self.state, profile="prof")
        self.number = 0

    def turn(self, key=None, *, seconds=60, tokens=0, text="接着写", source=None, status="done", checkpoint=None, **more):
        self.number += 1
        key = key or f"om_turn{self.number}"
        fields = {"status": status, "job_id": self.number, "topic_id": TOPIC, "chat_id": CHAT, "message_id": key,
                  "user_text": text, "timings": timings(seconds, 1000.0 * self.number), "context_tokens": tokens,
                  **more}
        if source is not None:
            fields["turn_source"] = source
        if checkpoint is not None:
            path = self.state / f"checkpoint-{self.number}.json"
            path.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
            fields["checkpoint_path"] = str(path)
        upsert_job_record(self.state, key, **fields)
        job = SimpleNamespace(message_id=key, job_id=self.number)
        self.promote.after_turn(job, self.ctx)
        return job

    def flags(self):
        return proposals.topic_flags(self.state, TOPIC).get(tp.FLAG) or {}


class OfferTest(Case):
    def test_a_small_topic_is_not_offered(self):
        self.turn(text="半小时内出一份 review wiki")
        self.turn(seconds=900, tokens=120_000, text="补上人工审核那一列")
        self.turn(tokens=450_000, text="再补一段结论")  # Big, under CONTEXT_TOKENS.
        self.assertEqual(self.sent, [])
        self.assertEqual(self.flags(), {})

    def test_a_big_context_offers_the_card_once_in_the_topics_thread(self):
        self.turn(tokens=580_000)  # One big turn is one big task: the topic has not gone on yet.
        self.assertEqual(self.sent, [])
        self.turn(tokens=590_000)
        self.assertEqual(len(self.sent), 1)
        sent = self.sent[0]
        self.assertEqual((sent["chat"], sent["reply_to_message_id"]), (CHAT, "om_root"))
        self.assertIn("上下文已到 59 万 token", sent["text"])
        flags = self.flags()
        self.assertEqual((flags["message_id"], flags["why"]), ("om_card", "上下文已到 59 万 token"))
        self.assertNotIn("decided", flags)
        for _ in range(3):  # Offered once, clicked or not: never again.
            self.turn(tokens=500_000, seconds=3000)
        self.assertEqual(len(self.sent), 1)

    def test_two_long_turns_in_a_row_offer_it_one_does_not(self):
        self.turn(seconds=35 * 60)
        self.turn(seconds=5 * 60)
        self.turn(seconds=25 * 60)  # A usual long fix: under LONG_SECONDS.
        self.turn(seconds=31 * 60)
        self.assertEqual(self.sent, [])
        self.turn(seconds=45 * 60)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.flags()["why"], "连续 2 轮每轮都超过 30 分钟")

    def test_a_reading_topic_asked_for_heavy_work_in_two_turns_is_offered(self):
        self.turn(text="半小时内出 RLAC 全盘收敛的 review wiki")
        self.turn(text="revert fe5c6424 五分钟内搞定", source=turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_BUTLER))  # Not the owner's words.
        self.turn(text="开发 2.0.31、建 MR、10 个 Bench 各 10 题")  # One ask is a step.
        self.assertEqual(self.sent, [])
        self.turn(text="再跑一轮评测，把 Bench 结果补进 wiki")  # No heavy word: not this turn.
        self.assertEqual(self.sent, [])
        self.turn(text="重构打分模块，跑实验对比")
        self.assertEqual(self.flags()["why"], "起初是看资料、写文档，后来几轮都在要改代码、建 MR 或跑实验")

    def test_heavy_words_judge_the_start_too(self):
        self.assertTrue(tp.heavy_now("调研 RLAC 的质检方案", "建 MR 改代码"))
        self.assertFalse(tp.heavy_now("实现 RLAC 质检并部署", "再改代码"))  # It started heavy: no change of kind.
        self.assertFalse(tp.heavy_now("调研 RLAC 的质检方案", "把表格改成三列"))
        self.assertFalse(tp.heavy_now("修登录页", "改代码"))  # Not a reading start.

    def test_a_fix_its_merge_and_deploy_are_no_change_of_kind(self):
        """T1244: 「排查修复任务补充卡片提交不生效 帮忙看看这个bug」, then 合入并上线: one line of work."""
        start = "排查修复任务补充卡片提交不生效 帮忙看看这个bug 问题补充不进去"
        for words in ("改代码修掉", "建 MR", "回滚"):
            self.assertFalse(tp.heavy_now(start, words), words)
        for words in ("合入 main 并上线本机", "部署到现网", "发版", "ssh 试连王钰的开发机"):
            self.assertFalse(tp.heavy_now("调研 RLAC 的质检方案", words), words)  # Delivering what was written, a 开发机.
        self.assertFalse(tp.heavy_now("帮我看看这个接口", "改代码"))  # 看看, 了解: any request says them.

    def test_a_turn_the_bridge_woke_never_offers_nor_counts_as_the_owners_words(self):
        """T1203, T1244: a revisit's wake (its words the Bridge's: 开发机, 自动上线) offered the card at its end."""
        wake = revisits.PREFIX + TOPIC[:12] + "-1000-0"
        self.turn(text="出一份 RLAC 评测方案文档")
        self.turn(text="改代码把打分接上")
        self.turn(wake, text="[Bridge 叫醒] 到了约定的回看时间：重构打分模块后跑实验的结果", tokens=900_000, seconds=3600)
        self.turn(text="跑实验", retry_of=wake, tokens=900_000, seconds=3600)  # Its automatic retry is a wake too.
        bg_wake = "bg-3f9a2c-1"
        bg_source = turn_source.make(turn_source.BRIDGE_WAKE, asserted_by=turn_source.PARTY_BRIDGE)
        self.turn(bg_wake, text="[Bridge 叫醒] 长命令结束：重构打分模块后跑实验的结果", tokens=900_000, seconds=3600, source=bg_source)
        self.turn(text="跑实验", retry_of=bg_wake, tokens=900_000, seconds=3600)  # Retry of BRIDGE_WAKE is a wake too.
        self.assertEqual(self.sent, [])
        self.assertEqual(self.flags(), {})
        self.turn(text="[Bridge 说明] 重构完再跑实验")  # The Bridge's words in a legacy turn: not his.
        self.assertEqual(self.sent, [])
        self.turn(text="好，重构打分模块")
        self.assertEqual(self.flags()["why"], "起初是看资料、写文档，后来几轮都在要改代码、建 MR 或跑实验")

    def test_turns_the_owner_was_not_there_for_never_offer(self):
        self.turn(tokens=600_000)
        for kind in (turn_source.SCHEDULE, turn_source.ASK, turn_source.WAKE, turn_source.LEAD):
            with self.subTest(kind):
                self.turn(tokens=900_000, seconds=3600, source=turn_source.make(kind, asserted_by=turn_source.PARTY_BRIDGE))
        self.assertEqual(self.sent, [])
        self.turn(tokens=900_000, source=turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER))
        self.assertEqual(len(self.sent), 1)  # His answer's continuation: he is there.

    def test_a_turn_that_deployed_is_not_offered_the_next_one_is(self):
        self.turn(tokens=600_000)
        self.turn(tokens=650_000, checkpoint={"delivery": {"commit": "abc", "deployed": "本机现网"}})
        self.assertEqual(self.sent, [])
        self.turn(tokens=660_000, checkpoint={"delivery": {"commit": "def", "deployed": ""}})
        self.assertEqual(len(self.sent), 1)

    def test_what_is_not_an_ordinary_topic_of_the_private_chat_is_never_offered(self):
        cases = {"project": {"project": projects.project_field("p" * 16, projects.MEMBER)},
                 "proxy": {"proxy": {"contact": "ou_x"}}, "group": {"chat_id": "oc_group"}, "no thread": {"root_id": ""}}
        for name, fields in cases.items():
            with self.subTest(name):
                write_topic(self.state, {"chat_id": CHAT, "topic_number": 518, "title": "RLAC", "root_id": "om_root",
                                         **fields}, topic_id=TOPIC)
                self.assertFalse(tp.eligible(self.state, TOPIC, CHAT, self.access))
        with mock.patch.object(butler, "is_butler_topic", return_value=True):
            self.assertFalse(tp.eligible(self.state, "c3" * 16, CHAT, self.access))
        write_topic(self.state, {"chat_id": CHAT, "topic_number": 518, "title": "RLAC", "root_id": "om_root"}, topic_id=TOPIC)
        self.assertTrue(tp.eligible(self.state, TOPIC, CHAT, self.access))
        proposals.change_topic(self.state, TOPIC, lambda flags: flags.update(never_auto=True))  # 移出 by the owner.
        self.assertFalse(tp.eligible(self.state, TOPIC, CHAT, self.access))

    def test_the_switch_and_the_projects_turn_it_off_and_a_runner_does_nothing(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.turn(tokens=900_000)
        self.runtime.in_runner = True
        self.turn(tokens=900_000)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.flags(), {})

    def test_a_card_that_did_not_go_out_is_not_sent_again(self):
        self.messenger.send_message = lambda *args, **kwargs: False
        self.turn(tokens=600_000)
        self.turn(tokens=610_000)
        self.turn(tokens=620_000)
        self.assertEqual(self.flags()["message_id"], "")
        self.assertIn("topic promote card not sent", "\n".join(self.logs))

    def test_a_failure_never_reaches_the_turns_end(self):
        with mock.patch.object(tp, "topic_job_records", side_effect=OSError("disk")):
            self.turn(tokens=450_000)
        self.assertIn("topic promote check failed", "\n".join(self.logs))


class ClickTest(Case):
    def setUp(self):
        super().setUp()
        self.turn(tokens=580_000)
        self.turn(tokens=580_000)
        self.events = 0

    def click(self, kind, owner=True, name=None, topic=TOPIC):
        self.events += 1
        event = {"event_id": f"ev{self.events}", "message_id": "om_card", "chat_id": CHAT,
                 **({"form_value": {cards.NAME_FIELD if hasattr(cards, "NAME_FIELD") else "name": name}} if name else {})}
        return self.promote.claim(self.ctx, event, {"kind": kind, "topic": topic}, owner)

    def test_promote_makes_a_project_of_the_topic_named_on_the_card(self):
        self.assertEqual(self.click(cards.PROMOTE_KIND, name="RLAC 质检优化"), "promote")
        self.assertEqual(len(self.made), 1)
        made = self.made[0]
        self.assertEqual((made["topics"], made["key"], made["name"], made["chat"]),
                         ([TOPIC], "promote-" + TOPIC, "RLAC 质检优化", CHAT))
        self.assertTrue(made["owner_named"])
        self.assertIn("转成专项提醒：上下文已到 58 万 token", made["why"])
        message, card = self.patched[-1]
        self.assertEqual(message, "om_card")
        self.assertIn("已转成专项「RLAC 质检优化」", str(card))
        self.assertEqual(self.flags()["decided"], "promote")
        self.assertEqual(self.click(cards.PROMOTE_KIND), "promote_decided")  # Decided once.
        self.assertEqual(len(self.made), 1)

    def test_skip_ends_the_card_and_makes_nothing(self):
        self.assertEqual(self.click(cards.SKIP_KIND), "promote_skip")
        self.assertEqual(self.made, [])
        self.assertIn("不管了", str(self.patched[-1][1]))
        self.assertEqual(self.flags()["decided"], "skip")
        self.assertEqual(self.click(cards.PROMOTE_KIND), "promote_decided")
        self.assertEqual(self.made, [])

    def test_only_the_owner_once_and_only_its_kinds(self):
        self.assertEqual(self.click(cards.PROMOTE_KIND, owner=False), "owner_only")
        self.assertIsNone(self.promote.claim(self.ctx, {"event_id": "x"}, {"kind": "bridge_tidy_create"}, True))
        self.assertEqual(self.click(cards.PROMOTE_KIND, topic="../x"), "promote_bad_value")
        self.assertEqual(self.made, [])
        event = {"event_id": "same", "message_id": "om_card", "chat_id": CHAT}
        self.assertEqual(self.promote.claim(self.ctx, event, {"kind": cards.SKIP_KIND, "topic": TOPIC}, True), "promote_skip")
        self.assertEqual(self.promote.claim(self.ctx, event, {"kind": cards.SKIP_KIND, "topic": TOPIC}, True), "duplicate")

    def test_a_topic_in_a_project_by_then_is_not_made_again(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=518, title="RLAC", root_id="om_root",
                    project=projects.project_field("q" * 16, projects.MEMBER))
        self.assertEqual(self.click(cards.PROMOTE_KIND), "promote")
        self.assertEqual(self.made, [])
        self.assertIn("已经在专项", str(self.patched[-1][1]))


class CardTest(unittest.TestCase):
    def test_open_and_decided(self):
        view = {"topic": TOPIC, "row": {"label": "T518", "title": "RLAC", "link": "", "days": 0.4, "turns": 9},
                "why": "上下文已到 43 万 token", "name": "RLAC", "state": cards.OPEN}
        text = str(cards.promote_card(view))
        for words in ("转成专项？", cards.LEAD, "为什么提：上下文已到 43 万 token", "转成专项", "不管了", cards.PROMOTE_KIND,
                      cards.SKIP_KIND):
            self.assertIn(words, text)
        done = str(cards.promote_card({**view, "state": cards.DONE, "note": "已转成专项「RLAC」"}))
        self.assertIn("转成专项 · 已转成专项", done)
        self.assertNotIn(cards.PROMOTE_KIND, done)

    def test_the_kinds_are_the_bridges_before_topic_routing(self):
        from covey.app.card_actions import ACTIONS, BOT_ONLY
        from covey.app.unified import UnifiedBridgeApp
        for kind in cards.KINDS:
            self.assertIn(kind, ACTIONS)
            self.assertNotIn(kind, BOT_ONLY)
        self.assertIn("topic_promote", UnifiedBridgeApp.PANELS)
        self.assertIn("topic_promote", UnifiedBridgeApp.PARTS)


if __name__ == "__main__":
    unittest.main()
