"""网页的协作 (data contract v31, docs/web.md 协作与三层记忆, COVEY_COLLAB): the page's ``say`` with several picked or a quote of a collaboration goes
by core/collab.py ``route``, ``stop`` with ``collab`` stops that collaboration alone, ``memory_fix`` corrects a project's memory line; the
collaboration records become ``collab`` items, the integrator's continuation turn and a helper's 已协助 line are marked. Without the switch nothing
of it is read, pushed or changed: the say to one and the plain stop are as they were."""
from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic

from covey.app import collab_checks, steward, web_collect as app_collect
from covey.core import collab, collab_records, memory as core_memory, project_memory, projects, turn_source, web_sync
from covey.core.history_storage import append_history

from test_web_sync import BUTLER, CHAT, OTHER, PID, T0, TOPIC, WebCase, Ctx

THIRD, FOURTH, FIFTH = "e" * 32, "f" * 32, "a" * 32
ON = {turn_source.SWITCH: "1"}


class Gateway:
    """The Bridge's ``collab`` part as the page calls it: what it was asked, and what it answers."""

    def __init__(self):
        self.calls, self.start_answer, self.clarify_answer = [], None, {"collab": {}}

    def start(self, ctx, chat, **fields):
        self.calls.append(("start", chat, fields))
        return self.start_answer or {"collab": {"id": "c1"}}

    def clarify(self, ctx, collab_id, helper, question):
        self.calls.append(("clarify", collab_id, helper, question))
        return self.clarify_answer

    def stop(self, ctx, collab_id, by="card"):
        self.calls.append(("stop", collab_id, by))
        return {"collab": {}}


class CollabCase(WebCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        self.gateway = Gateway()
        self.env.collab = self.gateway
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.env.topics.target = self.reach
        self.topic(TOPIC, 7, "整理账单")
        self.topic(OTHER, 8, "对账脚本")
        for number, key in enumerate((THIRD, FOURTH, FIFTH), 9):
            write_topic(self.state, topic_id=key, chat_id=CHAT, harness_id="claude", topic_number=number, origin={"title": f"话题{number}"})

    def reach(self, state, topic, chat):
        if chat != CHAT or topic not in (TOPIC, OTHER, THIRD, FOURTH, FIFTH):
            return None
        return self.app, Ctx(topic, state), {}

    def say(self, op_id, topic=TOPIC, **payload):
        self.web.op("say", len(self.web.outbox) + 1, op_id, topic, **payload)
        self.sync.inbox_once()
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def collaboration(self, cid="c" * 24, integrator=OTHER, helpers=(THIRD,), asks=(), **fields):
        """A collaboration record of the chat, written as the Bridge writes it; ``asks``: [(to, [states it goes through], {fields})]."""
        def edit(_):
            record = collab_records.new_record(cid, CHAT, root={"message_id": "web-op-1", "job_key": "k1", "job_id": 5, "words": "请核对对账"},
                                               integrator=collab_records.participant(integrator, collab.TOPIC, label="T8"),
                                               helpers=[collab_records.participant(key, collab.TOPIC, label=f"T{9 + i}", named=True)
                                                        for i, key in enumerate(helpers)], goal_rev=5, source={}, now=T0 - 100)
            for to, states, extra in asks:
                ask = collab_records.new_ask(cid, to=to, frm=integrator, number=1, text="账对得上吗", channel="collab-x", now=T0 - 90)
                for state in states:
                    collab_records.move_ask(ask, state, T0 - 50)
                ask.update(extra)
                record["asks"].append(ask)
            record.update(fields)
            return record
        collab_records.change(self.state, cid, edit)
        return cid

    def acked(self, index=-1):
        return self.web.acks[index]["state"], self.web.acks[index]["message"]


@mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "1"})
class StewardTest(CollabCase):
    def setUp(self):
        super().setUp()
        self.butler_topic()
        self.hearing()
        self.first = projects.lead_topic_id(CHAT, PID)
        other = projects.create(self.state, projects.new_record(chat_id=CHAT, name="看板"))[0]
        self.second, self.pid = other["lead_topic_id"], other["id"]
        write_topic(self.state, topic_id=self.second, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(self.pid, projects.LEAD))
        self.picks = ["steward:new", self.first, self.second]

    def test_entry_goes_only_to_the_owner_desk_with_verified_scope(self):
        words = "幕僚长跟进「迁移账单」「看板」，保留验收标准。"
        for i, (to, text) in enumerate(((self.picks, "幕僚长跟进"), (self.picks[:1], words),
                                        (self.picks[:1], "「迁移账单」「看板」"))):
            self.assertEqual(self.say(f"give{i}", BUTLER, room=True, text=text, to=to), ("done", "已交给管家"))
            event = self.heard[-1]
            self.assertEqual((event["sender_id"], event["message_id"]), ("ou_owner", f"web-give{i}"))
            sent = json.loads(event["content"])["text"]
            self.assertEqual(list(steward.assign(self.state, CHAT, [PID, self.pid], sent)), [PID, self.pid])
        self.assertEqual(json.loads(self.heard[0]["content"])["text"], f"幕僚长跟进「{PID}」「{self.pid}」")
        self.assertEqual(json.loads(self.heard[1]["content"])["text"], words)
        self.assertEqual((len(self.heard), self.gateway.calls, self.app.queued), (3, [], []))

    def test_custom_and_standard_names_share_the_same_owner_and_scope_checks(self):
        from covey.core import butler_settings
        butler_settings.update(self.state, steward_profile=butler_settings.StewardProfile("军师"))
        for i, role in enumerate(("军师", "幕僚长")):
            for j, (text, to) in enumerate(((f"请让{role}跟进，保持原计划", self.picks),
                                             (f"{role}跟进「迁移账单」「看板」", self.picks[:1]))):
                self.assertEqual(self.say(f"yes{i}{j}", BUTLER, room=True, text=text, to=to)[0], "done")
                sent = json.loads(self.heard[-1]["content"])["text"]
                self.assertEqual(list(steward.assign(self.state, CHAT, [PID, self.pid], sent)), [PID, self.pid])
        for i, text in enumerate(("能否让军师跟进", "军师跟进？", "先别让军师跟进", "军师跟进，保留原目标但暂缓",
                                  "讨论军师跟进", "军师跟进「看板」「看板」", "军师跟进「看板」「替换」")):
            self.assertEqual(self.say(f"no{i}", BUTLER, room=True, text=text, to=self.picks)[0], "failed", text)
        self.assertEqual(len(self.heard), 4)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="军师"))
        self.assertEqual(self.say("conflict", BUTLER, room=True, text="军师跟进", to=self.picks)[0], "failed")
        self.assertEqual(self.say("written", BUTLER, room=True, text="军师跟进「迁移账单」「看板」", to=self.picks)[0], "failed")
        self.assertEqual(self.say("standard", BUTLER, room=True, text="幕僚长跟进", to=self.picks)[0], "done")
        for i, text in enumerate(("", "跟进", "保留原计划", "「迁移账单」「看板」", "跟进「迁移账单」「看板」")):
            with self.subTest(text=text):
                self.assertEqual(self.say(f"implicit{i}", BUTLER, room=True, text=text, to=self.picks)[0], "done")
                sent = json.loads(self.heard[-1]["content"])["text"]
                self.assertTrue(sent.startswith("幕僚长跟进"))
                self.assertEqual(list(steward.assign(self.state, CHAT, [PID, self.pid], sent)), [PID, self.pid])

    def test_pills_keep_only_whitelisted_instructions(self):
        ids = [PID, self.pid]
        for i, (phrase, note) in enumerate((("来跟进 和 ，正常推进", "正常推进"), ("请跟进 与 本周内收口", "本周内收口"),
                                           ("正常推进、本周内收口", "正常推进、本周内收口"),
                                           ("帮忙跟进及", ""), ("请幕僚长来跟进、", ""), ("本周内收口", "本周内收口"),
                                           ("正常推进，保留原验收标准", "正常推进"),
                                           ("跟进，正常推进，保留原验收标准", "正常推进"),
                                           ("和 正常推进，保留原验收标准", "正常推进"))):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.say(f"pills{i}", BUTLER, room=True, text=phrase, to=self.picks)[0], "done")
                event = self.heard[-1]
                self.assertEqual(event.get("steward_note", ""), note)
                sent = json.loads(event["content"])["text"]
                self.assertEqual(list(steward.assign(self.state, CHAT, ids, sent)), ids)
                with self.assertRaises(ValueError):
                    steward.assign(self.state, CHAT, [PID, "extra"], sent)
        for name in ("迁移账单", PID):
            with self.assertRaises(ValueError):
                steward.assign(self.state, CHAT, ids, f"幕僚长跟进「{name}」「{self.pid}」，正常推进")
        with self.assertRaises(ValueError):
            steward.room_instruction(self.state, CHAT, [], "来跟进「迁移账单」和「看板」，正常推进")
        for i, words in enumerate(("保留原验收标准", "跟进，保留原验收标准", "幕僚长跟进，保留原验收标准",
                                   "请让幕僚长跟进：保留原验收标准", "跟进。")):
            self.assertEqual(self.say(f"keep{i}", BUTLER, room=True, text=words, to=self.picks)[0], "done", words)
            sent = json.loads(self.heard[-1]["content"])["text"]
            suffix = "" if words == "跟进。" else "，保留原验收标准"
            self.assertEqual(sent, f"幕僚长跟进「{PID}」「{self.pid}」{suffix}")
            self.assertEqual(list(steward.assign(self.state, CHAT, [PID, self.pid], sent)), [PID, self.pid])

    def test_entry_is_not_authority_to_infer_or_replace_a_list(self):
        self.assertEqual(self.say("more0", BUTLER, room=True, text="幕僚长跟进", to=self.picks[:1]),
                         ("failed", "请再 @ 至少 1 个在做的专项负责人（或写明「专项A」）来交办"))
        for i, text in enumerate(("先别开", "跟进，先别开", "保留原验收标准但先别开", "可以吗？", "跟进？",
                                  "来跟进和正常推进？", "请跟进与正常推进?", "帮忙跟进吗", "来跟进和暂缓", "先不跟进",
                                  "请跟进和别推进", "不要正常推进", "试试跟进", "和正常推进顺带周报", "来跟进「其他」和正常推进",
                                  "跟进吗", "暂缓", "只是问问方案", "幕僚长跟进「迁移账单」「看板」？",
                                  "幕僚长跟进「迁移账单」「看板」，先别做", "幕僚长跟进「迁移账单」「其他」")):
            self.assertEqual(self.say(f"discussion{i}", BUTLER, room=True, text=text, to=self.picks)[0], "failed", text)
        for i, text in enumerate(("先别开", "可以吗？", "暂缓", "能否把「迁移账单」交给幕僚长")):
            self.assertEqual(self.say(f"single-bad{i}", BUTLER, room=True, text=text, to=self.picks[:2])[0], "failed", text)
        for i, extra in enumerate(({"room": False}, {"quote": {"topic_key": OTHER}}, {"integrator": self.first},
                                   {"files": [{"id": "a" * 32}]}, {"collab": "c1"},
                                   {"models": ["test"]}, {"to": [*self.picks, TOPIC]}, {"to": [*self.picks, self.first]})):
            payload = {"room": True, "to": self.picks, "text": "跟进", **extra}
            self.assertEqual(self.say(f"mix{i}", BUTLER, **payload)[0], "failed", extra)
        self.runtime.access.is_owner = lambda _: False
        self.assertEqual(self.say("no-owner", BUTLER, room=True, text="来跟进 和 正常推进", to=self.picks)[0], "failed")
        self.assertEqual((self.heard, self.gateway.calls, self.app.queued), ([], [], []))

    def test_single_project_room_entry_and_written_directives(self):
        cases = (
            (self.picks[:2], "幕僚长跟进", ""),
            (self.picks[:2], "接手", ""),
            (self.picks[:2], "来跟进，正常推进", "正常推进"),
            (self.picks[:2], "把「迁移账单」交给幕僚长", ""),
            (self.picks[:1], "幕僚长跟进「迁移账单」", ""),
            (self.picks[:1], "「迁移账单」", ""),
            (self.picks[:1], "把「迁移账单」交给幕僚长", ""),
        )
        for i, (to, text, note) in enumerate(cases):
            with self.subTest(to=to, text=text):
                self.assertEqual(self.say(f"one{i}", BUTLER, room=True, text=text, to=to), ("done", "已交给管家"))
                event = self.heard[-1]
                self.assertEqual(event.get("steward_note", ""), note)
                sent = json.loads(event["content"])["text"]
                self.assertEqual(list(steward.assign(self.state, CHAT, [PID], sent)), [PID])

    def test_web_steward_append_updates_scope_lane_and_wakes_steward(self):
        from covey.app import project_loop
        self.assertIn("steward_append", web_sync.KINDS)
        self.assertLessEqual(len("steward_append"), 16)
        sw = projects.create(self.state, projects.new_record(chat_id=CHAT, name="排期幕僚长"))[0]
        projects.update(self.state, sw["id"], lambda r: r.update(coordinating={PID: "sig"}, lane="side"))
        projects.set_lane(self.state, self.pid, "main")

        # 走真实 web_sync.inbox_once 链路：确认触发 collector.mark("projects") 与 patch_project 即时刷新
        self.sync.push_once()
        marked, patched = [], []
        orig_mark = self.sync.collector.mark
        orig_patch = self.sync.patch_project
        self.sync.collector.mark = lambda part: (marked.append(part), orig_mark(part))[1]
        self.sync.patch_project = lambda key: (patched.append(key), orig_patch(key))[1]
        self.web.op("steward_append", len(self.web.outbox) + 1, "ap-sync", project=sw["id"], targets=[self.pid], note="正常推进")
        self.sync.inbox_once()
        self.assertEqual(self.acked(), ("done", "已追加跟进：「看板」"))
        self.assertIn("projects", marked)
        self.assertEqual(patched, [sw["id"]])
        pushed = [item["data"] for item in self.web.items("project") if item["key"] == sw["id"]][-1]
        self.assertEqual(set(pushed["coordinating"]), {PID, self.pid})
        self.assertEqual(pushed["coordinating_count"], 2)
        self.assertEqual(pushed["lane"], "main")

        updated = projects.read_record(self.state, sw["id"])
        self.assertEqual(set(updated["coordinating"]), {PID, self.pid})
        self.assertEqual(updated["lane"], "main")
        receipt, = project_loop.unread(self.state, sw["id"])
        self.assertEqual(receipt["kind"], "owner_choice")
        self.assertIn(self.pid, receipt["text"])
        self.assertIn("正常推进", receipt["text"])

        def run_append(project_key, payload):
            return self.sync.ops.run({"op_id": "ap1", "kind": "steward_append", "project_key": project_key, "payload": payload})

        # 重复追加、非预置说明、已占用、非在做、非幕僚长、非主人都应拒绝
        extra = projects.create(self.state, projects.new_record(chat_id=CHAT, name="新项"))[0]
        self.assertEqual(run_append(sw["id"], {"targets": [self.pid]})[0], "failed")
        self.assertEqual(run_append(sw["id"], {"targets": [extra["id"]], "note": "顺便部署上线"})[0], "failed")
        self.assertEqual(run_append(PID, {"targets": [extra["id"]]})[0], "failed")
        other_sw = projects.create(self.state, projects.new_record(chat_id=CHAT, name="另一幕僚长"))[0]
        projects.update(self.state, other_sw["id"], lambda r: r.update(coordinating={extra["id"]: "sig"}, state=projects.PAUSED))
        self.assertEqual(run_append(sw["id"], {"targets": [extra["id"]]})[0], "failed")
        projects.update(self.state, other_sw["id"], lambda r: r.update(coordinating={}))
        projects.set_state(self.state, extra["id"], projects.PAUSED)
        self.assertEqual(run_append(sw["id"], {"targets": [extra["id"]]})[0], "failed")
        projects.set_state(self.state, extra["id"], projects.ACTIVE)
        projects.set_state(self.state, sw["id"], projects.PAUSED)
        self.assertEqual(run_append(sw["id"], {"targets": [extra["id"]]})[0], "failed")
        projects.set_state(self.state, sw["id"], projects.ACTIVE)
        self.runtime.access.is_owner = lambda _: False
        self.assertEqual(run_append(sw["id"], {"targets": [extra["id"]]})[0], "failed")

    def test_unavailable_or_delegated_target_blocks_the_whole_request(self):
        phrase = "来跟进「迁移账单」和「看板」，正常推进"
        words = steward.room_instruction(self.state, CHAT, self.picks[1:], phrase)
        other = projects.create(self.state, projects.new_record(chat_id=CHAT, name="看板"))[0]
        self.assertEqual(self.say("same-name", BUTLER, room=True, text=phrase, to=self.picks)[0], "failed")
        projects.update(self.state, self.pid, lambda r: r.update(name="新版看板"))
        with self.assertRaises(ValueError):
            steward.assign(self.state, CHAT, [PID, other["id"]], words)
        self.assertEqual(list(steward.assign(self.state, CHAT, [PID, self.pid], words)), [PID, self.pid])
        for i, fields in enumerate(({"expired": True}, {"state": projects.PAUSED}, {"state": projects.DONE})):
            projects.update(self.state, self.pid, lambda r: r.update({"state": projects.ACTIVE, "expired": False, **fields}))
            self.assertEqual(self.say(f"gone{i}", BUTLER, room=True, text="跟进", to=self.picks)[0], "failed", fields)
        projects.update(self.state, self.pid, lambda r: r.update(state=projects.ACTIVE))
        third = projects.create(self.state, projects.new_record(chat_id=CHAT, name="周报"))[0]
        projects.update(self.state, third["id"], lambda r: r.update(coordinating={PID: ""}, state=projects.PAUSED))
        self.assertIn("已有幕僚长", self.say("taken", BUTLER, room=True, text="跟进", to=self.picks)[1])
        projects.update(self.state, third["id"], lambda r: r.update(coordinating={}))
        projects.set_state(self.state, self.pid, projects.CANCELLED)
        self.assertEqual(self.say("cancelled", BUTLER, room=True, text="跟进", to=self.picks)[0], "failed")
        self.assertEqual((self.heard, self.gateway.calls), ([], []))

    def test_steward_quote_is_direct_only_on_its_own_page(self):
        projects.update(self.state, PID, lambda r: r.update(coordinating={self.pid: "sig"}))
        quote = {"topic_key": self.first, "seq": 1}
        self.assertEqual(self.say("self", self.first, text="接着说", quote=quote)[0], "done")
        for i, (topic, extra) in enumerate(((TOPIC, {}), (self.first, {"room": True}),
                                            (self.first, {"quote": {"topic_key": OTHER}}),
                                            (self.first, {"quote": {**quote, "collab": "c1"}}),
                                            (self.first, {"to": [self.first]}), (self.first, {"to": [OTHER]}),
                                            (self.first, {"integrator": OTHER}), (self.first, {"models": ["test"]}))):
            state, message = self.say(f"mixed{i}", topic, text="接着说", **{"quote": quote, **extra})
            self.assertEqual(state, "failed", extra)
            self.assertIn("幕僚长", message)
        self.assertEqual((self.heard, self.gateway.calls, self.app.queued), ([], [], [(self.first, "web-self", "接着说")]))

    def test_active_steward_is_visible_and_direct_only(self):
        projects.update(self.state, PID, lambda r: r.update(coordinating={self.pid: "sig", "other": "sig"}))
        self.sync.push_once()
        data = next(item["data"] for item in self.web.items("project") if item["key"] == PID)
        self.assertEqual((data["is_steward"], data["coordinating_count"]), (True, 2))
        self.assertCountEqual(data["coordinating"], [self.pid, "other"])
        row = {"project_key": PID}
        with self.assertRaisesRegex(ValueError, "幕僚长"):
            self.sync.ops.project_pin(self.state, CHAT, row, {"pinned": True})
        with mock.patch.dict(os.environ, COVEY_SIDE_QUIET="1"), self.assertRaisesRegex(ValueError, "幕僚长"):
            self.sync.ops.project_lane(self.state, CHAT, row, {"lane": "main"})
        self.assertEqual(self.say("direct", BUTLER, room=True, text="进展如何？", to=[self.first])[0], "done")
        self.assertEqual(self.say("nested", BUTLER, room=True, text="跟进", to=self.picks)[0], "failed")
        for i, args in enumerate(({"to": [self.first, OTHER]}, {"to": [self.first, OTHER], "integrator": self.first},
                                  {"to": [OTHER], "integrator": self.first}, {"to": [self.first], "quote": {"topic_key": OTHER}})):
            self.assertEqual(self.say(f"unsafe{i}", BUTLER, room=True, text="协作", **args)[0], "failed")
        for i, fields in enumerate(({"state": projects.PAUSED}, {"state": projects.DONE},
                                    {"state": projects.ACTIVE, "expired": True}, {"expired": False, "coordinating": {}})):
            projects.update(self.state, PID, lambda r: r.update(fields))
            self.assertEqual(self.say(f"stale{i}", self.first, text="继续")[0], "failed")
            self.assertEqual(self.say(f"old{i}", self.first, room=True, text="继续", to=[self.first])[0], "failed")
            self.assertEqual(self.say(f"old-quote{i}", self.first, text="继续", quote={"topic_key": self.first})[0], "failed")
        for op in (self.sync.ops.reopen, self.sync.ops.project_stop, self.sync.ops.project_finish):
            with self.assertRaisesRegex(ValueError, "只供回顾"):
                op(self.state, CHAT, row, {})
        projects.update(self.state, PID, lambda r: r.update(coordinating={self.pid: "sig"}, state=projects.PAUSED,
                                                           state_reason=projects.OWNER_STOP))
        self.runtime.access.is_owner = lambda _: False
        with self.assertRaisesRegex(ValueError, "主人"):
            self.sync.ops.reopen(self.state, CHAT, row, {})
        self.assertEqual((self.heard, self.gateway.calls, self.app.queued), ([], [], [(self.first, "web-direct", "进展如何？")]))


class SayTest(CollabCase):
    def test_steward_cannot_be_picked_or_quoted_in_web_collaboration(self):
        projects.update(self.state, PID, lambda row: row.update(coordinating={}))
        lead = projects.lead_topic_id(CHAT, PID)
        for i, args in enumerate(({"to": [lead]}, {"to": [OTHER], "quote": {"topic_key": lead}})):
            state, message = self.say(f"op-block{i}", text="核对", **args)
            self.assertNotEqual(state, "done")
            self.assertIn("幕僚长", message)
        self.assertEqual(self.gateway.calls, [])

    def test_several_picked_in_the_room_start_a_collaboration_whose_integrator_is_the_first_topic(self):
        state, message = self.say("op-s1", BUTLER, room=True, text="三位核对一下账", to=[TOPIC, OTHER, THIRD])
        self.assertEqual(state, "done")
        self.assertTrue(message.startswith("已发起协作："), message)
        kind, chat, fields = self.gateway.calls[0]
        self.assertEqual((kind, chat, fields["integrator"], [ask["to"] for ask in fields["asks"]], fields["owner_named"]),
                         ("start", CHAT, TOPIC, [OTHER, THIRD], [TOPIC, OTHER, THIRD]))
        self.assertEqual((fields["root"]["message_id"], fields["root"]["words"], fields["asserted_by"]),
                         ("web-op-s1", "三位核对一下账", turn_source.PARTY_OWNER))
        self.assertEqual({ask["question"] for ask in fields["asks"]}, {"三位核对一下账"})
        self.assertEqual(self.app.queued, [])

    def test_the_owner_picks_the_integrator(self):
        self.say("op-s2", BUTLER, room=True, text="核对", to=[TOPIC, OTHER], integrator=OTHER)
        fields = self.gateway.calls[0][2]
        self.assertEqual((fields["integrator"], [ask["to"] for ask in fields["asks"]]), (OTHER, [TOPIC]))

    def test_in_a_topic_the_picked_ones_are_helpers_and_the_topic_integrates(self):
        state, _ = self.say("op-s3", TOPIC, text="帮我看下", to=[OTHER])
        fields = self.gateway.calls[0][2]
        self.assertEqual((state, fields["integrator"], [ask["to"] for ask in fields["asks"]]), ("done", TOPIC, [OTHER]))

    def test_a_started_collaboration_that_was_started_before_says_so(self):
        self.gateway.start_answer = {"collab": {}, "again": True}
        self.assertIn("已经发起过", self.say("op-s4", BUTLER, room=True, text="核对", to=[TOPIC, OTHER])[1])

    def test_a_refusal_of_the_start_is_the_failure(self):
        self.gateway.start_answer = {"refused": "协作只在主人的私聊里发起"}
        self.assertEqual(self.say("op-s5", BUTLER, room=True, text="核对", to=[TOPIC, OTHER]), ("failed", "协作只在主人的私聊里发起"))

    def test_one_picked_is_the_single_target_as_before(self):
        state, message = self.say("op-s6", TOPIC, room=True, text="你好", to=[TOPIC])
        self.assertEqual((state, message, self.gateway.calls), ("done", "已开下一轮", []))
        self.assertEqual([(topic, text) for topic, _, text in self.app.queued], [(TOPIC, "你好")])
        self.assertEqual(self.say("op-s7", TOPIC, text="再说", to=[TOPIC])[0], "done")  # The topic page's own topic.

    def test_more_than_three_helpers_are_refused_before_anything_is_sent(self):
        state, message = self.say("op-s8", BUTLER, room=True, text="都来", to=[TOPIC, OTHER, THIRD, FOURTH, FIFTH])
        self.assertEqual((state, self.gateway.calls, self.app.queued), ("failed", [], []))
        self.assertIn("一次最多请 3 位", message)

    def test_only_leads_picked_go_to_the_butler_once_told_whom(self):
        self.butler_topic()
        self.hearing()
        lead = lambda state, chat, key: collab.Participant(key, collab.LEAD) if key in (TOPIC, OTHER) else None  # noqa: E731
        with mock.patch.object(collab_checks, "participant", side_effect=lead):
            state, message = self.say("op-s9", BUTLER, room=True, text="这件事怎么办", to=[TOPIC, OTHER])
        self.assertEqual((state, message, self.gateway.calls), ("done", "已交给管家", []))
        said = json.loads(self.heard[0]["content"])["text"]
        self.assertTrue(said.startswith("（主人在网页上点了"), said)
        self.assertTrue(said.endswith("这件事怎么办"), said)

    def test_a_quote_of_a_collaboration_asks_each_picked_again(self):
        cid = self.collaboration(integrator=OTHER, helpers=(THIRD,))
        state, message = self.say("op-q1", BUTLER, room=True, text="再核对一次", to=[THIRD], quote={"topic_key": OTHER, "collab": cid})
        self.assertEqual((state, self.gateway.calls), ("done", [("clarify", cid, THIRD, "再核对一次")]))
        self.assertTrue(message.startswith("已再问 "), message)
        self.gateway.clarify_answer = {"refused": "上一次还没有答复"}
        state, message = self.say("op-q2", BUTLER, room=True, text="再核对一次", to=[THIRD], quote={"topic_key": OTHER, "collab": cid})
        self.assertEqual(state, "failed")
        self.assertIn("上一次还没有答复", message)

    def test_a_quote_of_a_collaboration_with_no_one_picked_goes_to_its_integrator_as_the_owners_words(self):
        cid = self.collaboration(integrator=OTHER, helpers=(THIRD,))
        state, _ = self.say("op-q3", BUTLER, room=True, text="补一句", quote={"topic_key": OTHER, "collab": cid})
        self.assertEqual((state, self.gateway.calls, [(topic, text) for topic, _, text in self.app.queued]), ("done", [], [(OTHER, "补一句")]))
        self.assertEqual(self.say("op-q4", BUTLER, room=True, text="x", quote={"topic_key": OTHER, "collab": "z" * 24})[0], "failed")

    def test_without_the_switch_the_new_fields_change_nothing_for_one_target_and_the_rest_fail_saying_so(self):
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertEqual(self.say("op-o1", TOPIC, text="你好", to=[OTHER]), ("done", "已开下一轮"))  # Not asked: to the topic as before.
            self.assertEqual([(topic, text) for topic, _, text in self.app.queued], [(TOPIC, "你好")])
            for op, fields in (("op-o2", {"to": [TOPIC, OTHER]}), ("op-o3", {"quote": {"topic_key": OTHER, "collab": "c" * 24}})):
                state, message = self.say(op, TOPIC, text="核对", **fields)
                self.assertEqual(state, "failed")
                self.assertIn("COVEY_COLLAB", message)
        self.assertEqual(self.gateway.calls, [])
        self.env.collab = None
        state, message = self.say("op-o4", TOPIC, text="核对", to=[TOPIC, OTHER])
        self.assertEqual(state, "failed")
        self.assertIn("没有协作部件", message)
        self.assertEqual(self.say("op-o5", TOPIC, text="你好", to=[OTHER])[0], "done")  # Without the part too: as before.


class StopTest(CollabCase):
    def test_stop_with_a_collaboration_stops_that_one_only(self):
        cid = self.collaboration(integrator=OTHER, helpers=(THIRD,), asks=[(THIRD, [collab.QUEUED], {})])
        self.web.op("stop", 1, "op-t1", OTHER, collab=cid)
        self.sync.inbox_once()
        state, message = self.acked()
        self.assertEqual((state, self.gateway.calls, self.app.stopped), ("done", [("stop", cid, "web")], []))
        self.assertIn("已停止这次协作", message)
        self.assertIn("1 次咨询", message)

    def test_a_collaboration_that_is_over_has_nothing_to_stop(self):
        cid = self.collaboration(state=collab.DONE)
        self.web.op("stop", 1, "op-t2", OTHER, collab=cid)
        self.web.op("stop", 2, "op-t3", OTHER, collab="z" * 24)
        self.sync.inbox_once()
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual([row["state"] for row in self.web.acks], ["done", "failed"])

    def test_without_the_switch_a_collab_stop_fails_and_never_stops_the_integrators_task(self):
        cid = self.collaboration(integrator=OTHER)
        self.jobs[OTHER] = [SimpleNamespace(job_id="8", message_id="om_8", status="running")]
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.web.op("stop", 1, "op-t4", OTHER, collab=cid)
            self.sync.inbox_once()
        self.assertEqual(self.acked()[0], "failed")
        self.assertIn("COVEY_COLLAB", self.acked()[1])
        self.assertEqual((self.gateway.calls, self.app.stopped), ([], []))


class MemoryFixTest(CollabCase):
    def setUp(self):
        super().setUp()
        self.entry, _ = project_memory.add(self.state, PID, "对账以月底为准", "constraint", "lead")

    def fix(self, op_id, project=PID, **payload):
        self.web.op("memory_fix", len(self.web.outbox) + 1, op_id, project=project, project_key=project, entry_id=self.entry["id"], **payload)
        self.sync.inbox_once()
        return self.acked()

    def facts(self):
        row = next(row for row in project_memory.entries(self.state, self.reload()) if row["id"] == self.entry["id"])
        return core_memory.describe(row)

    def test_confirm_makes_a_rule_at_the_owners_level_with_this_operation_as_its_origin(self):
        state, message = self.fix("op-m1", what="confirm")
        self.assertEqual((state, message), ("done", "已确认为长期约定：对账以月底为准"))
        facts = self.facts()
        self.assertEqual((facts["layer"], facts["asserted_by"], facts["level"], facts["origin"]["message_id"]),
                         ("rule", "owner", "owner", "web-op-m1"))

    def test_scope_sets_the_conditions_and_once_a_decision_for_this_time(self):
        self.assertEqual(self.fix("op-m2", what="scope", applies="只在迁移账单时")[0], "done")
        self.assertEqual(self.facts()["applies"], "只在迁移账单时")
        self.assertEqual(self.fix("op-m3", what="once")[0], "done")
        self.assertEqual(self.facts()["layer"], "decision")

    def test_a_refusal_says_why(self):
        for op, fields, words in (("op-m4", {"what": "scope"}, "applies"), ("op-m5", {"what": "nope"}, "纠正只有"),
                                  ("op-m6", {"what": "confirm", "project": "zzzzzz999999"}, "不认识")):
            state, message = self.fix(op, **fields)
            self.assertEqual(state, "failed")
            self.assertIn(words, message)
        self.web.op("memory_fix", 20, "op-m7", PID, project_key=PID, entry_id="nope", what="confirm")
        self.sync.inbox_once()
        self.assertEqual(self.acked(), ("failed", "这条记忆已经不在了"))
        projects.update(self.state, PID, lambda record: record.update(chat_id="oc_other"))
        self.assertEqual(self.fix("op-m8", what="confirm")[0], "failed")

    def test_only_the_owner_confirms(self):
        self.runtime.owner_open_id = "ou_somebody"
        state, message = self.fix("op-m9", what="confirm")
        self.assertEqual((state, message), ("failed", "只有主人能改专项记忆"))
        self.assertEqual(self.facts()["level"], "agent")

    def test_a_topics_own_memory_is_not_corrected_yet(self):
        self.web.op("memory_fix", 1, "op-m10", TOPIC, topic_key=TOPIC, entry_id="abc", what="once")
        self.sync.inbox_once()
        self.assertEqual(self.acked(), ("failed", "话题记忆的纠正还不支持"))


class PushTest(CollabCase):
    def items(self, kind="collab"):
        return {item["key"]: item["data"] for item in self.web.items(kind)}

    def helped(self):
        """A collaboration of T8 asking T7 (TOPIC), answered, on the answer of T7's task #7."""
        reply = {"text": "对得上，差 3 分钱", "at": T0 - 40, "job_id": 7, "goal_rev": 5, "owner_since": 0,
                 "evidence": {"level": collab.FORKED, "helper": TOPIC, "job_id": 7}}
        return self.collaboration(integrator=OTHER, helpers=(TOPIC,), asks=[(TOPIC, [collab.QUEUED, collab.TAKEN, collab.REPLIED],
                                                                          {"reply": reply, "evidence": reply["evidence"]})])

    def test_a_collaboration_is_one_item_with_its_asks_their_words_and_the_answer(self):
        cid = self.helped()
        self.sync.push_once(T0)
        data = self.items()[cid]
        self.assertEqual((data["key"], data["integrator"], data["helpers"], data["state"], data["goal_rev"]), (cid, OTHER, [TOPIC], "open", "5"))
        self.assertEqual(data["root"], {"message_id": "web-op-1", "job": "k1", "words": "请核对对账"})
        ask = data["asks"][0]
        self.assertEqual((ask["from"], ask["to"], ask["number"], ask["state"], ask["words"], ask["text"], ask["late"]),
                         (OTHER, TOPIC, 1, "replied", "已答复", "账对得上吗", None))
        self.assertEqual((ask["reply"]["text"], ask["reply"]["at"], ask["reply"]["topic_key"]), ("对得上，差 3 分钱", int(T0 - 40), TOPIC))
        self.assertEqual(ask["reply"]["evidence"][0]["text"], collab.EVIDENCE_WORDS[collab.FORKED])
        self.assertEqual(ask["reply"]["evidence"][0]["topic_key"], TOPIC)
        turns = self.items("turn")
        seq = next(turn["seq"] for key, turn in turns.items() if turn["topic_key"] == TOPIC and turn["role"] == "agent" and turn.get("job_id") == "7")
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 1)
        self.assertEqual(self.items()[cid]["asks"][0]["reply"]["seq"], seq)
        self.assertEqual(self.items()[cid]["asks"][0]["reply"]["evidence"][0]["seq"], seq)

    def test_an_ask_that_was_not_taken_has_its_reason_and_a_late_answer_its_words(self):
        cid = self.collaboration(integrator=OTHER, helpers=(TOPIC, THIRD), asks=[
            (TOPIC, [collab.NOT_TAKEN], {"reason": "对方在等主人回答问题"}),
            (THIRD, [collab.QUEUED, collab.CANCELLED], {"reason": "主人停了这件事", "late": {"text": "迟到的答复", "at": T0 - 5}})])
        self.sync.push_once(T0)
        asks = self.items()[cid]["asks"]
        self.assertEqual([(ask["state"], ask["reason"], ask["reply"]) for ask in asks],
                         [("not_taken", "对方在等主人回答问题", None), ("cancelled", "主人停了这件事", None)])
        self.assertEqual(asks[1]["late"], {"text": "迟到的答复", "at": int(T0 - 5)})

    def test_only_a_changed_collaboration_goes_again_and_one_that_is_gone_is_deleted(self):
        cid = self.helped()
        self.sync.push_once(T0)
        sent = len(self.web.items("collab"))
        self.sync.push_once(T0 + 1)
        self.assertEqual(len(self.web.items("collab")), sent)
        collab_records.change(self.state, cid, lambda record: {**record, "state": collab.CANCELLED, "stopped_by": "web"})
        self.sync.push_once(T0 + 2)
        self.assertEqual(self.items()[cid]["state"], "cancelled")
        (self.state / "collab" / f"{cid}.json").unlink()
        self.sync.push_once(T0 + 100)
        self.assertIn({"type": "collab", "key": cid}, [row for batch in self.web.upserts for row in batch["deleted"]])

    def test_another_chats_collaboration_is_not_pushed(self):
        cid = self.helped()
        collab_records.change(self.state, cid, lambda record: {**record, "chat_id": "oc_other"})
        self.sync.push_once(T0)
        self.assertEqual(self.items(), {})

    def test_the_continuation_turn_of_the_integrator_is_marked_and_its_prompt_is_not_pushed(self):
        cid = self.helped()
        message = collab.reply_message(cid, 1)
        long = "协作的答复到齐了。" + "很长的提示 " * 200
        append_history(self.state / "topics" / OTHER / "history.jsonl", "user", long, {"message_id": message, "chat_id": CHAT})
        append_history(self.state / "topics" / OTHER / "history.jsonl", "assistant", "对得上", {"job_id": 31})
        write_job(self.state, "k-reply", topic_id=OTHER, chat_id=CHAT, job_id=31, status="done", message_id=message, model="opus")
        self.sync.push_once(T0)
        turns = sorted((item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == OTHER), key=lambda turn: turn["seq"])
        mine = [turn for turn in turns if turn.get("collab")]
        self.assertEqual([(turn["role"], turn["collab"]) for turn in mine],
                         [("owner", {"key": cid, "role": "integrator"}), ("agent", {"key": cid, "role": "integrator"})])
        self.assertEqual((mine[0]["body"], mine[0]["display"]), (app_collect.CONTINUED_WORDS, app_collect.CONTINUED_WORDS))
        self.assertEqual(mine[1]["body"], "对得上")
        self.assertFalse([turn for turn in turns if turn.get("collab") is None and "很长的提示" in turn["body"]])

    def test_a_helper_gets_one_event_line_that_changes_nothing_else_of_its_topic(self):
        self.sync.push_once(T0)
        before = self.items("topic")[TOPIC]
        cid = self.collaboration(integrator=OTHER, helpers=(TOPIC,), asks=[(TOPIC, [collab.QUEUED, collab.TAKEN], {})])
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 1)
        line = self.items("turn")[f"{TOPIC}:collab-{cid}"]
        self.assertEqual((line["role"], line["status"], line["collab"], line["topic_key"]), ("event", "running", {"key": cid, "role": "helper"}, TOPIC))
        self.assertIn("协助 T8", line["body"])
        topic = self.items("topic")[TOPIC]
        self.assertLessEqual(line["seq"], topic["last_seq"])
        self.assertEqual({key: topic[key] for key in ("unseen", "last_seq", "state", "round", "tone")},
                         {key: before[key] for key in ("unseen", "last_seq", "state", "round", "tone")})
        reply = {"text": "好了", "at": T0, "job_id": 7, "evidence": {"level": collab.FORKED, "job_id": 7}}
        collab_records.change(self.state, cid, lambda record: record.update(asks=[
            collab_records.move_ask(dict(record["asks"][0]), collab.REPLIED, T0, reply=reply)]) or record)
        self.sync.push_once(T0 + 2)
        done = self.items("turn")[f"{TOPIC}:collab-{cid}"]
        self.assertEqual((done["status"], done["body"]), ("done", "已协助 T8（看这次协作）"))
        self.assertLessEqual(done["seq"], self.items("topic")[TOPIC]["last_seq"])

    def test_a_helper_that_did_not_take_the_ask_has_no_line(self):
        self.collaboration(integrator=OTHER, helpers=(TOPIC,), asks=[(TOPIC, [collab.NOT_TAKEN], {"reason": "x"})])
        self.sync.push_once(T0)
        self.assertEqual([key for key in self.items("turn") if "collab" in key], [])

    def test_without_the_switch_nothing_is_read_pushed_or_marked(self):
        cid = self.helped()
        message = collab.reply_message(cid, 1)
        append_history(self.state / "topics" / OTHER / "history.jsonl", "user", "长提示", {"message_id": message, "chat_id": CHAT})
        write_job(self.state, "k-reply", topic_id=OTHER, chat_id=CHAT, job_id=31, status="done", message_id=message, model="opus")
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}), \
                mock.patch.object(app_collect.collab_records, "read", side_effect=AssertionError("collab/ was read")), \
                mock.patch.object(app_collect.collab_records, "records", side_effect=AssertionError("collab/ was read")):
            self.sync.push_once(T0)
        self.assertEqual(self.web.items("collab"), [])
        self.assertFalse([item for item in self.web.items("turn") if "collab" in item["key"] or item["data"].get("collab")])
        owners = [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == OTHER and item["data"]["role"] == "owner"]
        self.assertEqual([turn["body"] for turn in owners], ["你好", "长提示"])
        self.assertFalse([turn for turn in owners if "display" in turn])


if __name__ == "__main__":
    unittest.main()
