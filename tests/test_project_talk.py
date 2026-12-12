"""Direct conversation entry for project leads across Feishu panels (app/project/project_talk.py,
digest dead-link fix, overview projects section, conversation-first 专项卡, lead wording/recovery/report)."""
from __future__ import annotations

import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.fake_lark import FakeCardKit
from support.world import UnifiedCase

CHAT = "oc_dm"

from covey.cards import board, overview as overview_cards, project_card as pc, steer_form
from covey.core import butler, projects, turn_source
from covey.core.jobs import BridgeReplyJob
from covey.core.state import write_json
from covey.core.topics import routed_topic, topic_file


def _buttons(node):
    found = []
    if isinstance(node, dict):
        if node.get("tag") == "button":
            found.append(node)
        for value in node.values():
            found.extend(_buttons(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_buttons(value))
    return found


class ProjectTalkFlowTests(UnifiedCase):
    """1-click 找负责人 / 发消息 opens a top-level direct-talk form and submits directly to the lead."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1", butler.ENV: "1"}))
        self.app.runtime.access.remember_owner_chat(CHAT)
        self.record = projects.new_record(chat_id=CHAT, name="模型压缩专项", goal="把延迟压到一半")
        self.record["card"] = {"card_id": "c_pj", "message_id": "om_pj_card", "sequence": 1}
        projects.create(self.state, self.record)
        self.pid = self.record["id"]
        self.lead = self.record["lead_topic_id"]
        write_json(topic_file(self.state, self.lead), {
            "topic_id": self.lead, "chat_id": CHAT, "harness_id": "claude",
            "workdir": str(self.ctx.workdir), "workspace_name": self.ctx.workspace_name,
            "binding_revision": 1, "project": {"id": self.pid, "role": projects.LEAD},
        })
        self.sent = []
        self._card_seq = 0
        self.put_ok = True

        def fake_api(profile, method, path, data, **kw):
            if method == "POST":
                self._card_seq += 1
                return {"code": 0, "data": {"card_id": f"cid_talk_{self._card_seq}"}}
            return {"code": 0} if self.put_ok else None

        def fake_send(profile, chat, card_id, key, **kw):
            mid = f"om_talk_{len(self.sent) + 1}"
            created = [c for c in self.lark.calls if c.method == "POST"][-1].created
            self.sent.append((chat, created, key))
            return mid, False

        self.lark = FakeCardKit(side_effect=fake_api, sent_effect=fake_send).start(self)
        self.app.messenger.patch_card = mock.Mock(return_value=True)
        self.app.messenger.send_message = mock.Mock(return_value="om_notice")

    def puts(self):
        return [c for c in self.lark.calls if c.method == "PUT"]

    def click(self, raw, *, operator="owner", chat=CHAT, message_id="om_board1", event_id="ev1", form_value=None):
        event = {"event_id": event_id, "operator_id": operator, "chat_id": chat,
                 "message_id": message_id, "action_value": raw}
        if form_value is not None:
            event["form_value"] = form_value
        return self.app.handle_card_action_event(event, self.ctx)

    def test_talk_click_is_owner_only_and_sends_top_level_form_routed_to_lead(self):
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, operator="someone", event_id="ev0")
        self.assertEqual(self.sent, [])
        with mock.patch("covey.app.project.project_talk.link_for", return_value="https://applink.feishu.cn/p/1"):
            self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, event_id="ev1")
        self.assertEqual(len(self.sent), 1)
        chat, card, _ = self.sent[0]
        self.assertEqual(chat, CHAT)
        self.assertIs(card["config"]["update_multi"], True)
        self.assertEqual(card["body"]["padding"], "12px")
        body = json.dumps(card, ensure_ascii=False)
        self.assertIn("发给「模型压缩专项」负责人", body)
        self.assertIn("发给负责人", body)
        self.assertIn("https://applink.feishu.cn/p/1", body)
        self.assertEqual(routed_topic(self.state, CHAT, "om_talk_1"), self.lead)

    def test_submit_when_idle_or_paused_starts_owner_turn_and_reopens_project_idempotently(self):
        projects.set_state(self.state, self.pid, projects.PAUSED, projects.OWNER_STOP)
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, event_id="ev1")
        claude = self.app.apps["claude"]
        queued = []
        def fake_enqueue(ctx, content, chat_id, message_id, **kw):
            queued.append((ctx.topic_id, content, message_id, kw.get("source")))
            from covey.app.project import project_loop
            project_loop.owner_turn(ctx.state_dir, ctx.topic_id, chat_id, message_id)
            from covey.core.jobs import upsert_job_record
            upsert_job_record(ctx.state_dir, message_id, job_id=101, topic_id=ctx.topic_id, chat_id=chat_id, status="queued")
            return SimpleNamespace(job_id=101)
        with mock.patch.object(claude.submission, "enqueue_chat_job", side_effect=fake_enqueue):
            self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                       message_id="om_talk_1", event_id="ev2", form_value={"message": "先压 P99 延迟"})
            # Second submit of the same card must be idempotent (no duplicate turn).
            self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                       message_id="om_talk_1", event_id="ev3", form_value={"message": "先压 P99 延迟"})
        self.assertEqual(len(queued), 1)
        topic_id, text, _, source = queued[0]
        self.assertEqual((topic_id, text), (self.lead, "先压 P99 延迟"))
        self.assertEqual((source["kind"], source["via"]), (turn_source.OWNER, "card"))
        self.assertEqual(projects.read_record(self.state, self.pid)["state"], projects.ACTIVE)
        self.app.messenger.patch_card.assert_not_called()
        puts = self.puts()
        self.assertEqual(len(puts), 2)
        self.assertEqual([c.data["sequence"] for c in puts], [1, 2])
        self.assertEqual(puts[-1].path, "/open-apis/cardkit/v1/cards/cid_talk_1")
        self.assertIn("已发给「模型压缩专项」负责人", json.dumps(puts[-1].card, ensure_ascii=False))

    def test_submit_when_lead_is_running_steers_running_turn(self):
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, event_id="ev1")
        claude = self.app.apps["claude"]
        job = BridgeReplyJob(job_id=9, user_text="old", chat_id=CHAT, message_id="om_live", timeout=0, topic_id=self.lead)
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        with mock.patch.object(claude.steering, "deliver_steer", return_value={"status": "delivered"}) as deliver:
            self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                       message_id="om_talk_1", event_id="ev2", form_value={"message": "顺便补一份基准对比"})
        self.assertEqual(deliver.call_count, 1)
        self.assertEqual(deliver.call_args.args[2], "顺便补一份基准对比")
        self.app.messenger.patch_card.assert_not_called()
        self.assertIn("已补充给「模型压缩专项」负责人", json.dumps(self.puts()[-1].card, ensure_ascii=False))

    def test_submit_when_lead_waits_for_answer_preserves_text_with_notice(self):
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, event_id="ev1")
        claude = self.app.apps["claude"]
        job = BridgeReplyJob(job_id=10, user_text="old", chat_id=CHAT, message_id="om_wait", timeout=0, topic_id=self.lead)
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        with mock.patch.object(claude.steering, "steer_stage", return_value="paused"):
            self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                       message_id="om_talk_1", event_id="ev2", form_value={"message": "保留我的话"})
        self.app.messenger.patch_card.assert_not_called()
        body = json.dumps(self.puts()[-1].card, ensure_ascii=False)
        self.assertIn("正在等你回答问题", body)
        self.assertIn("保留我的话", body)
        self.assertNotIn("⚠", body)

    def test_put_card_failure_falls_back_with_real_notice_and_distinct_keys_per_attempt(self):
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, event_id="ev1")
        self.put_ok = False
        self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                   message_id="om_talk_1", event_id="ev_empty_1", form_value={"message": "   "})
        claude = self.app.apps["claude"]
        job = BridgeReplyJob(job_id=11, user_text="old", chat_id=CHAT, message_id="om_wait2", timeout=0, topic_id=self.lead)
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        with mock.patch.object(claude.steering, "steer_stage", return_value="paused"):
            self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                       message_id="om_talk_1", event_id="ev_paused_2", form_value={"message": "第二条"})
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        first, second = self.app.messenger.send_message.call_args_list
        self.assertIn("还没写要说的话", first.args[2])
        self.assertNotIn("找「模型压缩专项」负责人说话", first.args[2])
        self.assertIn("正在等你回答问题", second.args[2])
        self.assertNotEqual(first.args[3], second.args[3])

    def test_legacy_record_without_card_id_still_uses_patch_card(self):
        mid = "om_legacy_talk"
        write_json(self.state / "browse-cards" / (self.app.voice.safe_key(mid) + ".json"),
                   {"topic_id": self.lead, "chat_id": CHAT, "project_id": self.pid})
        self.click({"kind": pc.TALK_SEND_KIND, "project_id": self.pid},
                   message_id=mid, event_id="ev_leg", form_value={"message": "  "})
        self.app.messenger.patch_card.assert_called_once()
        self.assertEqual(self.puts(), [])

    def test_claim_without_event_id_uses_distinct_keys_across_repeated_clicks(self):
        self.app.messenger.send_message.reset_mock()
        # Missing project twice without event_id must not collide on message_id.
        self.click({"kind": pc.TALK_KIND, "project_id": "no-such-project"}, message_id="om_same", event_id="")
        self.click({"kind": pc.TALK_KIND, "project_id": "no-such-project"}, message_id="om_same", event_id="")
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        k1, k2 = [c.args[3] for c in self.app.messenger.send_message.call_args_list]
        self.assertNotEqual(k1, k2)

        # Cancelled project twice without event_id also generates distinct keys.
        self.app.messenger.send_message.reset_mock()
        projects.set_state(self.state, self.pid, projects.CANCELLED, "done")
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, message_id="om_same", event_id="")
        self.click({"kind": pc.TALK_KIND, "project_id": self.pid}, message_id="om_same", event_id="")
        self.assertEqual(self.app.messenger.send_message.call_count, 2)
        c1, c2 = [c.args[3] for c in self.app.messenger.send_message.call_args_list]
        self.assertNotEqual(c1, c2)


class PanelDeadLinkAndOverviewProjectTests(UnifiedCase):
    """Digest passes card_message (no dead links), overview exposes active projects, lead wording points to cards."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1", butler.ENV: "1", "COVEY_TOPIC_FIRST": "1"}))
        self.app.runtime.access.remember_owner_chat(CHAT)
        self.record = projects.new_record(chat_id=CHAT, name="推理优化", goal="降低首字延迟")
        self.record["card"] = {"card_id": "c_opt", "message_id": "om_opt_card", "sequence": 1}
        projects.create(self.state, self.record)
        write_json(topic_file(self.state, self.record["lead_topic_id"]), {
            "topic_id": self.record["lead_topic_id"], "chat_id": CHAT, "harness_id": "claude",
            "workdir": str(self.ctx.workdir), "workspace_name": self.ctx.workspace_name,
            "binding_revision": 1, "project": {"id": self.record["id"], "role": projects.LEAD},
        })

    def test_digest_passes_project_card_message_id_in_all_three_views(self):
        seen_pairs = []
        def fake_urls(ctx, pairs):
            seen_pairs.extend(pairs)
            return {pair: f"https://applink.feishu.cn/msg/{pair[1]}" if pair[1] else "" for pair in pairs}
        with mock.patch.object(self.app.digest, "urls", side_effect=fake_urls):
            pview = self.app.digest.projects_view(self.ctx, CHAT, {"waiting": [], "running": [], "done": []})
            prog = self.app.digest.progress_view(self.ctx, CHAT, time.time())
        self.assertEqual(pview["projects"][0]["url"], "https://applink.feishu.cn/msg/om_opt_card")
        self.assertEqual(prog["progress"][0]["url"], "https://applink.feishu.cn/msg/om_opt_card")
        # Halted project in asks_view also passes card_message_id.
        projects.set_state(self.state, self.record["id"], projects.PAUSED, "tokens")
        with mock.patch.object(self.app.digest, "urls", side_effect=fake_urls):
            aview = self.app.digest.asks_view(self.ctx, CHAT)
        self.assertEqual(aview["projects"][0]["url"], "https://applink.feishu.cn/msg/om_opt_card")

    def test_overview_lists_active_projects_with_talk_button_and_valid_link(self):
        with mock.patch.object(self.app.overview, "link",
                               side_effect=lambda state, topic, card: f"https://applink.feishu.cn/msg/{card}" if card else ""):
            view = self.app.overview.view(self.ctx, CHAT, time.time())
        self.assertEqual(len(view["projects"]), 1)
        self.assertEqual(view["projects"][0]["url"], "https://applink.feishu.cn/msg/om_opt_card")
        card = overview_cards.overview_card(view, time.time(), "14:00")
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn("**专项**", text)
        self.assertIn("推理优化", text)
        talk_btns = [b for b in _buttons(card) if (b.get("behaviors") or [{}])[0].get("value", {}).get("kind") == pc.TALK_KIND]
        self.assertEqual(len(talk_btns), 1)
        self.assertEqual(talk_btns[0]["text"]["content"], steer_form.TALK_LABEL)

    def test_board_project_block_has_talk_button_and_clickable_chevron(self):
        card = board.board_card({"projects": [{"id": self.record["id"], "name": "推理优化", "goal": "降低首字延迟",
                                               "topics": [], "url": "https://applink.feishu.cn/msg/om_opt_card"}]})
        talk_btns = [b for b in _buttons(card) if (b.get("behaviors") or [{}])[0].get("value", {}).get("kind") == pc.TALK_KIND]
        self.assertEqual(len(talk_btns), 1)
        self.assertEqual(talk_btns[0]["text"]["content"], steer_form.TALK_LABEL)
        self.assertIn("›", json.dumps(card, ensure_ascii=False))

    def test_lead_wording_points_to_card_instead_of_butler_private_chat(self):
        self.assertEqual(butler.worded("在本话题再说一下要做什么。", butler.LEAD),
                         "在这张卡或专项卡里再说一下要做什么。")
        self.assertEqual(butler.worded("请查看本话题的结果卡片。", butler.LEAD),
                         "请查看负责人的结果卡片。")

    def test_lead_recovery_card_includes_direct_talk_button(self):
        from covey.app.turns.recovery_cards import recovery_card
        rec = {"job_id": 77, "topic_id": self.record["lead_topic_id"], "chat_id": CHAT,
               "status": "failed", "user_text": "继续推进", "error": "timeout"}
        card = recovery_card(rec, state_dir=self.state)
        body = json.dumps(card, ensure_ascii=False)
        self.assertIn("回复这张卡，就是直接跟负责人说", body)
        self.assertIn(pc.TALK_KIND, body)

    def test_repaint_card_without_event_id_uses_distinct_keys_on_repeated_same_error(self):
        from covey.app.project.project_talk import repaint_card
        sent_keys = []
        messenger = mock.Mock()
        messenger.patch_card.return_value = False
        messenger.send_message.side_effect = lambda p, c, t, k, **kw: sent_keys.append(k) or True
        built = {"config": {"summary": {"content": "表单"}}}
        repaint_card(self.ctx, messenger, self.app.voice, CHAT, "om_legacy", built, fallback_text="还没写要说的话。", event_id="")
        repaint_card(self.ctx, messenger, self.app.voice, CHAT, "om_legacy", built, fallback_text="还没写要说的话。", event_id="")
        self.assertEqual(len(sent_keys), 2)
        self.assertNotEqual(sent_keys[0], sent_keys[1])


if __name__ == "__main__":
    unittest.main()
