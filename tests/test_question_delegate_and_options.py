"""Behavior tests for long Feishu option anti-truncation and low-risk question delegation."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from covey.app.answers import answer_message
from covey.app.web import web_ops, web_pairing
from covey.cards.elements import shown_width
from covey.cards.question_cards import mirror_card, question_card, question_element
from covey.core import ask_kinds, card_limits
from test_questions import QuestionFixture, pick_buttons, text_of, walk_dicts


def _all_buttons(node) -> list[dict]:
    return [item for item in walk_dicts(node) if item.get("tag") == "button"]


def _button_by_name(node, name: str):
    return next((item for item in _all_buttons(node) if item.get("name") == name), None)


class LongOptionAntiTruncationTest(QuestionFixture, unittest.TestCase):
    """Options wider than 28 CJK display width render numbered markdown details plus full-width short buttons."""

    def test_long_options_without_description_render_numbered_markdown_and_full_width_short_buttons(self):
        long_labels = [
            "1. 保留草稿并在新版实验组上继续跑完首轮评测再作决定（推荐）",
            "2、回退到上一个稳定基线并重新抽样 50 道题跑一轮回归",
            "1.5x 扩大样本规模同时保留原有评测集做全量对比验证",
        ]
        record = {
            **self.record,
            "questions": [{"id": "plan", "question": "接下来怎么推进？", "options": [{"label": text} for text in long_labels]}],
        }
        form = question_element(record)
        body = text_of(form)
        # Positive: numbered full option descriptions appear in markdown even when description is absent.
        self.assertIn("**选项说明**", body)
        self.assertIn("1. **保留草稿并在新版实验组上继续跑完首轮评测再作决定（推荐）**", body)
        self.assertIn("2. **回退到上一个稳定基线并重新抽样 50 道题跑一轮回归**", body)
        # Decimal prefix like 1.5x must not be stripped as an option index.
        self.assertIn("3. **1.5x 扩大样本规模同时保留原有评测集做全量对比验证**", body)

        buttons = pick_buttons(form)
        self.assertEqual([b["name"] for b in buttons], ["pick_0", "pick_1", "pick_2", "pick_skip"])
        self.assertEqual([b["width"] for b in buttons[:3]], ["fill", "fill", "fill"])
        labels = [b["text"]["content"] for b in buttons[:3]]
        self.assertTrue(labels[0].startswith("1. ") and not labels[0].startswith("1. 1."))
        self.assertTrue(labels[0].endswith("（推荐）"))
        self.assertTrue(labels[1].startswith("2. ") and not labels[1].startswith("2. 2"))
        self.assertTrue(labels[2].startswith("3. 1.5x"))
        for label in labels:
            self.assertLessEqual(shown_width(label), 28, f"button too wide for mobile Feishu: {label!r}")

    def test_long_options_with_descriptions_merge_without_duplicating_and_survive_compact(self):
        options = [
            {"label": "方案一：保留现有结构只调整卡片正文与按钮宽度（推荐）", "description": "改动面小，回滚成本低"},
            {"label": "方案二：重构整个问题卡排版并新增多套展示风格", "description": "需要同步更新全部卡片样本"},
        ]
        record = {**self.record, "questions": [{"id": "opt", "question": "按哪套改？", "options": options}]}
        for compact in (0, 1, 2):
            with self.subTest(compact=compact):
                form = question_element(record, compact=compact)
                body = text_of(form)
                self.assertIn("**选项说明**", body)
                self.assertEqual(body.count("改动面小，回滚成本低"), 1)
                self.assertEqual(body.count("需要同步更新全部卡片样本"), 1)
                self.assertNotIn("- **方案一", body)

    def test_short_options_at_or_below_28_width_do_not_add_extra_option_section(self):
        # 14 CJK chars == 28 display width: boundary must NOT trigger numbered markdown split.
        exact_28 = "一" * 14
        self.assertEqual(shown_width(exact_28), 28)
        record = {
            **self.record,
            "questions": [{"id": "q", "question": "选哪个？", "options": [{"label": exact_28}, {"label": "另一个选项"}]}],
        }
        form = question_element(record)
        self.assertNotIn("**选项说明**", text_of(form))
        buttons = pick_buttons(form)
        self.assertEqual(buttons[0]["text"]["content"], exact_28)

    def test_heavy_long_options_stay_within_card_limits(self):
        options = [{"label": f"{i + 1}. " + ("超长选项描述内容用于压测卡片尺寸" * 8), "description": "补充背景" * 20} for i in range(8)]
        record = {**self.record, "questions": [{"id": "stress", "question": "压力测试题？", "options": options}]}
        for built in (question_card(record, "T99"), mirror_card(record, "T99", "本轮输出摘要")):
            self.assertLessEqual(card_limits.json_size(built), card_limits.CARD_BYTES)
            self.assertLessEqual(card_limits.element_count(built), card_limits.CARD_NODES)


class QuestionDelegateTest(QuestionFixture, unittest.TestCase):
    """Low-risk single questions with >=2 options support one-click delegation; all 5 high-risk kinds are strictly blocked."""

    HIGH_RISK_CASES = (
        ("deploy", {"id": "q", "kind": "deploy", "question": "现在选哪一步？", "options": [{"label": "继续"}, {"label": "暂缓"}]}),
        ("delete", {"id": "q", "kind": "delete", "question": "现在选哪一步？", "options": [{"label": "继续"}, {"label": "暂缓"}]}),
        ("spend", {"id": "q", "kind": "spend", "question": "现在选哪一步？", "options": [{"label": "继续"}, {"label": "暂缓"}]}),
        ("send", {"id": "q", "kind": "send", "question": "现在选哪一步？", "options": [{"label": "继续"}, {"label": "暂缓"}]}),
        ("occupy", {"id": "q", "kind": "occupy", "question": "现在选哪一步？", "options": [{"label": "继续"}, {"label": "暂缓"}]}),
        # Words override declared kind="other": never lowered.
        ("deploy_words", {"id": "q", "kind": "other", "question": "要不要部署上线到现网？", "options": [{"label": "好"}, {"label": "先不"}]}),
        ("delete_words", {"id": "q", "kind": "other", "question": "直接删除这些旧记录吗？", "options": [{"label": "删除"}, {"label": "保留"}]}),
        ("spend_words", {"id": "q", "kind": "other", "question": "要不要购买更高配的套餐？", "options": [{"label": "购买"}, {"label": "不买"}]}),
        ("send_words", {"id": "q", "kind": "other", "question": "是否把这个进展发给群里同事？", "options": [{"label": "发"}, {"label": "不发"}]}),
        ("occupy_words", {"id": "q", "kind": "other", "question": "是否占用 8 张 GPU 跑训练任务？", "options": [{"label": "占用"}, {"label": "不跑"}]}),
        # Option-level approval flag must also block delegation.
        ("approval_flag", {"id": "q", "kind": "other", "question": "按这个方案继续？",
                           "options": [{"label": "同意", "grants_approval": True}, {"label": "不同意"}]}),
    )

    def _save_questions(self, questions: list[dict]) -> dict:
        record = {**self.record, "questions": questions}
        self.path.write_text(json.dumps(record, ensure_ascii=False))
        return record

    def test_ask_kinds_delegatable_single_source_of_truth(self):
        regular = [{"id": "q", "question": "用哪种排版风格？", "options": [{"label": "紧凑列表"}, {"label": "分组卡片"}]}]
        self.assertTrue(ask_kinds.delegatable(regular))
        # Less than 2 options or multi-question: False.
        self.assertFalse(ask_kinds.delegatable([{"id": "q", "question": "确认吗？", "options": [{"label": "好"}]}]))
        self.assertFalse(ask_kinds.delegatable([{"id": "q", "question": "怎么看？", "options": []}]))
        self.assertFalse(ask_kinds.delegatable([regular[0], {**regular[0], "id": "q2"}]))
        # Every high-risk category must be rejected.
        for name, q in self.HIGH_RISK_CASES:
            with self.subTest(case=name):
                self.assertFalse(ask_kinds.delegatable([q]))

    def test_feishu_card_shows_delegate_for_regular_and_hides_for_high_risk(self):
        from covey.cards.question_cards import DELEGATE_KIND, DELEGATE_LABEL

        regular = self._save_questions([{"id": "q", "question": "标题用哪种写法？",
                                         "options": [{"label": "短标题"}, {"label": "带副标题"}]}])
        form = question_element(regular)
        btn = _button_by_name(form, "delegate")
        self.assertIsNotNone(btn)
        self.assertEqual(btn["text"]["content"], DELEGATE_LABEL)
        self.assertEqual(btn["behaviors"][0]["value"]["kind"], DELEGATE_KIND)

        # Multiple-choice single question with >= 2 options also shows delegate.
        multi = self._save_questions([{"id": "q", "question": "先看哪几块？", "multiple": True,
                                       "options": [{"label": "卡片"}, {"label": "网页"}]}])
        self.assertIsNotNone(_button_by_name(question_element(multi), "delegate"))

        # Every high-risk card hides the delegate button completely.
        for name, q in self.HIGH_RISK_CASES:
            with self.subTest(case=name):
                rec = self._save_questions([q])
                self.assertIsNone(_button_by_name(question_element(rec), "delegate"))
                self.assertNotIn(DELEGATE_LABEL, text_of(question_card(rec, "T70")))

    def test_feishu_delegate_click_succeeds_for_regular_and_blocks_forged_high_risk(self):
        from covey.cards.question_cards import DELEGATE_KIND

        self._save_questions([{"id": "q", "question": "字段名用哪个？",
                              "options": [{"label": "compact"}, {"label": "dense"}]}])
        value = {"kind": DELEGATE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token}
        with mock.patch("covey.app.questions.questions.project_context.remember_answer") as remember:
            self.app.interaction.interaction_action(
                self.ctx_topic,
                {"chat_id": "oc_chat", "event_id": "evt-delegate-ok", "operator_id": "ou_owner",
                 "action_value": value, "form_value": {"supplement": "尽量简洁"}},
            )
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "answered")
            self.assertEqual(saved.get("response_kind"), "delegate")
            self.assertEqual(saved.get("supplement"), "尽量简洁")
            self.assertNotIn("chose_recommended", saved)
            shown, text, _ = answer_message(saved, saved["answers"], "", [])
            self.assertIn("交给你定", shown)
            self.assertIn("尽量简洁", text)
            # Even if remember_answer is invoked, real project_context.remember_answer ignores delegate records.
            remember.assert_called()

        # Forged callback on every high-risk category must be rejected server-side without changing pending status.
        for name, q in self.HIGH_RISK_CASES:
            with self.subTest(case=name):
                self._save_questions([q])
                with self.assertRaises(ValueError):
                    self.app.interaction.interaction_action(
                        self.ctx_topic,
                        {"chat_id": "oc_chat", "event_id": f"evt-forged-{name}", "operator_id": "ou_owner",
                         "action_value": value, "form_value": {}},
                    )
                still = json.loads(self.path.read_text(encoding="utf-8"))
                self.assertEqual(still["status"], "pending")

    def test_web_pairing_and_web_ops_enforce_delegate_rules(self):
        regular = self._save_questions([{"id": "q", "question": "按钮顺序用哪套？",
                                         "options": [{"label": "左主右次"}, {"label": "右主左次"}]}])
        regular["question_message_id"] = "om_q"
        view = web_pairing.question(regular, self.ctx_topic.topic_id, 1)
        self.assertIsNotNone(view)
        self.assertTrue(view.get("delegatable"))

        from types import SimpleNamespace
        env = SimpleNamespace(
            runtime=self.app.runtime,
            topics=SimpleNamespace(target=lambda _s, _k, _c: (self.app, self.ctx_topic, None)),
            state_dir=self.ctx_topic.state_dir,
        )
        ops = web_ops.Ops(env)
        msg = ops.answer(
            Path(self.ctx_topic.state_dir),
            "oc_chat",
            {"op_id": "op-del-1", "topic_key": self.ctx_topic.topic_id},
            {"token": self.token, "delegate": True, "note": "按默认来"},
        )
        self.assertIn("交", msg)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "answered")
        self.assertEqual(saved.get("response_kind"), "delegate")

        # Duplicate click on already-delegated question is idempotent.
        again = ops.answer(
            Path(self.ctx_topic.state_dir),
            "oc_chat",
            {"op_id": "op-del-2", "topic_key": self.ctx_topic.topic_id},
            {"token": self.token, "delegate": True, "note": "按默认来"},
        )
        self.assertIn("没有重复发送", again)

        # High-risk questions expose delegatable=False and reject forged web delegate ops.
        for name, q in self.HIGH_RISK_CASES:
            with self.subTest(case=name):
                rec = self._save_questions([q])
                rec["question_message_id"] = "om_q"
                hi_view = web_pairing.question(rec, self.ctx_topic.topic_id, 1)
                self.assertIsNotNone(hi_view)
                self.assertFalse(hi_view.get("delegatable"))
                with self.assertRaises(ValueError):
                    ops.answer(
                        Path(self.ctx_topic.state_dir),
                        "oc_chat",
                        {"op_id": f"op-forged-{name}", "topic_key": self.ctx_topic.topic_id},
                        {"token": self.token, "delegate": True},
                    )
                still = json.loads(self.path.read_text(encoding="utf-8"))
                self.assertEqual(still["status"], "pending")


if __name__ == "__main__":
    unittest.main()
