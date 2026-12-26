"""Merged forwards up to 500 messages kept whole beside the topic's history (feishu/forward.py keep_original)
and hidden original-record lines stripped from every user-facing surface (core/attachments.py without_original)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import web_collect, web_images, web_said
from covey.cards.review import question_display_text, recent_user_questions
from covey.cards.steer_receipts import receipt_card
from covey.core import attachments
from covey.core.deliveries import shown_preview
from covey.feishu import forward
from covey.feishu.media import enrich_incoming_event


def child(number, kind="text", content=None, **fields):
    """A forwarded message as Feishu's detail lists it."""
    return {
        "message_id": f"om_child_{number}",
        "msg_type": kind,
        "create_time": "1700000000000",
        "sender": {"id": f"ou_{number % 3}", "sender_type": "user"},
        "body": {
            "content": json.dumps(
                {"text": f"第 {number} 条原话"} if content is None else content,
                ensure_ascii=False,
            )
        },
        **fields,
    }


def detail(count):
    return {"ok": True, "data": {"items": [child(number) for number in range(1, count + 1)]}}


def forwards(*numbers):
    """What Feishu returns for a forward of a message and of the forwards ``numbers``, each to be asked for apart."""
    return {
        "ok": True,
        "data": {
            "items": [
                child(1),
                *(child(number, "merge_forward", "Merged") for number in numbers),
            ]
        },
    }


def layered(layers):
    """A forward ``layers`` deep as Feishu returns it at once: each layer's message, then the next forward."""
    items, above = [], "om_fwd"
    for number in range(1, layers + 1):
        items += [
            child(number, content={"text": f"第 {number} 层的话"}, upper_message_id=above),
            child(100 + number, "merge_forward", "Merged", upper_message_id=above),
        ]
        above = f"om_child_{100 + number}"
    return {"ok": True, "data": {"items": items[:-1]}}


REFUSED = {"ok": False, "error": {"message": "无权查看"}}


class ForwardOriginal500Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.topic = Path(tmp.name) / "topics" / "t1"
        self.media = self.topic / "incoming_media"
        self.media.mkdir(parents=True)

    def read(self, answer, message="om_fwd"):
        """The merged forward ``message`` read as it came in; Feishu answers ``answer`` (one, or by message id)."""
        answers = answer if isinstance(answer, dict) and "om_fwd" in answer else {message: answer}
        return enrich_incoming_event(
            {"message_id": message, "message_type": "merge_forward", "content": "{}"},
            self.media,
            message_detail_fetcher=lambda mid, *_, **__: answers[mid],
        )

    def kept(self, message="om_fwd"):
        return json.loads((self.topic / "messages" / f"{message}-forward.json").read_text(encoding="utf-8"))

    def test_a_forward_past_fifty_messages_reaches_the_model_whole(self):
        said = self.read(detail(120))
        self.assertIn("共 120 条记录", said.text)
        self.assertIn("第 1 条原话", said.text)
        self.assertIn("第 120 条原话", said.text)
        self.assertNotIn("已省略", said.text)
        self.assertNotIn(forward.ORIGINAL_HEAD, said.text)
        self.assertIn("[合并转发 120 条", said.display_text)
        self.assertNotIn("未完整展开", said.display_text)
        kept = self.kept()
        self.assertEqual(
            (kept["message_id"], kept["total_children"], kept["omitted"], kept["failed"]),
            ("om_fwd", 120, [], []),
        )
        self.assertEqual(kept["detail"], detail(120))

    def test_past_five_hundred_the_rest_is_said_and_the_original_has_it(self):
        self.assertEqual(forward.MAX_MERGE_FORWARD_ITEMS, 500)
        said = self.read(detail(503))
        self.assertIn("仅解析前 500 条", said.text)
        self.assertIn("第 500 条原话", said.text)
        self.assertNotIn("第 501 条原话", said.text)
        self.assertIn("未完整展开：超过 500 条", said.display_text)
        path = self.topic / "messages" / "om_fwd-forward.json"
        self.assertIn(f"{forward.ORIGINAL_HEAD}`{path}`", said.text)
        kept = self.kept()
        self.assertEqual(kept["omitted"], ["超过 500 条（message_id=om_fwd）"])
        self.assertEqual(kept["detail"]["data"]["items"][-1]["message_id"], "om_child_503")

    def test_a_nested_forward_read_apart_is_kept_with_it(self):
        inner = {"ok": True, "data": {"items": [child(7, content={"text": "里层原话"})]}}
        outer = {"ok": True, "data": {"items": [child(1), child(2, "merge_forward", "Merged and Forwarded Message")]}}
        said = self.read({"om_fwd": outer, "om_child_2": inner})
        self.assertIn("里层原话", said.text)
        self.assertEqual(self.kept()["nested_details"], {"om_child_2": inner})

    def test_the_line_says_whether_the_file_has_what_was_left_out(self):
        path = self.topic / "messages" / "om_fwd-forward.json"
        inside = self.read(layered(6))  # Past the depth, but Feishu gave every layer at once.
        self.assertNotIn("第 6 层的话", inside.text)
        self.assertIn(f"{forward.ORIGINAL_HEAD}`{path}`", inside.text)
        self.assertIn("第 6 层的话", path.read_text(encoding="utf-8"))
        path.unlink()

        hidden = detail(2)
        hidden["data"]["items"][1] = child(2, content={"text": "转发层数过多"})
        for name, answers in (
            ("refused", {"om_fwd": forwards(2), "om_child_2": REFUSED}),
            ("hidden by Feishu", {"om_fwd": hidden}),
        ):
            with self.subTest(name):
                said = self.read(answers)
                self.assertIn(f"{forward.ORIGINAL_WITHOUT}`{path}`", said.text)
                self.assertNotIn("含上面省略的部分", said.text)
                path.unlink()

        many = {
            "ok": True,
            "data": {
                "items": [
                    child(1),
                    child(2, "merge_forward", "Merged"),
                    *(child(number) for number in range(3, 504)),
                ]
            },
        }
        said = self.read({"om_fwd": many, "om_child_2": REFUSED})
        self.assertIn(f"{forward.ORIGINAL_PARTLY.format(count=1)}`{path}`", said.text)

    def test_a_damaged_original_is_written_anew_by_a_reading_that_got_the_messages(self):
        path = self.topic / "messages" / "om_fwd-forward.json"
        path.parent.mkdir()
        for damaged in ("{corrupt", "[]", '{"message_id": "om_fwd"}'):
            with self.subTest(damaged):
                path.write_text(damaged, encoding="utf-8")
                with self.assertLogs("covey.feishu.forward", "WARNING"):
                    self.assertNotIn(forward.ORIGINAL_HEAD, self.read(REFUSED).text)
                self.assertEqual(path.read_text(encoding="utf-8"), damaged)
                with self.assertLogs("covey.feishu.forward", "WARNING"):
                    self.assertIn(f"{forward.ORIGINAL_HEAD}`{path}`", self.read(detail(501)).text)
                self.assertEqual(self.kept()["detail"], detail(501))

    def test_two_readings_that_missed_different_nested_forwards_make_one_whole(self):
        inner = {
            f"om_child_{number}": {"ok": True, "data": {"items": [child(10 + number, content={"text": f"里层 {number}"})]}}
            for number in (2, 3)
        }
        self.read({"om_fwd": forwards(2, 3), "om_child_2": inner["om_child_2"], "om_child_3": REFUSED})
        self.assertEqual(self.kept()["failed"], ["om_child_3"])
        said = self.read({"om_fwd": forwards(2, 3), "om_child_2": REFUSED, "om_child_3": inner["om_child_3"]})
        self.assertEqual((self.kept()["nested_details"], self.kept()["failed"]), (inner, []))
        self.assertIn(forward.ORIGINAL_HEAD, said.text)
        self.read(detail(1))  # Fewer messages: what is kept stays.
        self.assertEqual((self.kept()["detail"], self.kept()["nested_details"]), (forwards(2, 3), inner))
        self.read(detail(9))
        self.assertEqual(
            (self.kept()["detail"], self.kept()["total_children"], self.kept()["nested_details"]),
            (detail(9), 9, inner),
        )

    def test_a_later_reading_replaces_the_original_only_when_it_got_more(self):
        said = self.read(REFUSED)
        self.assertIn("展开失败：无权查看", said.text)
        self.assertNotIn(forward.ORIGINAL_HEAD, said.text)
        self.assertEqual(self.kept()["failed"], ["om_fwd"])
        self.read(detail(3))
        self.assertEqual((self.kept()["failed"], self.kept()["total_children"]), ([], 3))
        self.read(REFUSED)
        self.assertEqual((self.kept()["failed"], self.kept()["total_children"]), ([], 3))

    def test_the_original_of_a_quoted_forward_is_kept_under_its_own_id(self):
        quoted = {
            "ok": True,
            "data": {
                "items": [
                    {**child(0, "merge_forward", "Merged"), "message_id": "om_fwd"},
                    *(child(number) for number in range(1, 502)),
                ]
            },
        }
        asked = {
            "message_id": "om_ask",
            "message_type": "text",
            "parent_id": "om_fwd",
            "content": json.dumps({"text": "看看这段"}),
        }
        answers = {
            "om_fwd": quoted,
            "om_ask": {
                "ok": True,
                "data": {"items": [child(0, content={"text": "看看这段"}, message_id="om_ask", parent_id="om_fwd")]},
            },
        }
        said = enrich_incoming_event(
            asked,
            self.media,
            fetch_message_details=True,
            message_detail_fetcher=lambda mid, *_, **__: answers[mid],
        )
        self.assertIn("看看这段", said.text)
        self.assertIn(forward.ORIGINAL_HEAD, said.text)
        self.assertEqual(self.kept()["total_children"], 501)

    def test_no_message_id_leads_out_of_the_folder_and_disk_full_costs_no_message(self):
        for message in ("../escaped", "a/b", "..", ".hidden", ""):
            with self.subTest(message=message):
                self.assertEqual(forward.keep_original(self.media, message, detail(1), forward.new_forward_state()), "")
        self.assertEqual(list(self.topic.parent.rglob("*.json")), [])

        elsewhere = self.topic / "other"
        elsewhere.mkdir()
        with mock.patch.object(self, "media", elsewhere):
            self.assertIn("共 2 条记录", self.read(detail(2)).text)
        self.assertFalse((self.topic / "messages").exists())

        with mock.patch("covey.feishu.forward.write_json", side_effect=OSError("disk full")), \
                self.assertLogs("covey.feishu.forward", "WARNING"):
            said = self.read(detail(501))
        self.assertIn("第 500 条原话", said.text)
        self.assertNotIn(forward.ORIGINAL_HEAD, said.text)

    def test_without_original_strips_all_variants_and_keeps_other_lines(self):
        path = self.topic / "messages" / "om_fwd-forward.json"
        for head in (
            attachments.ORIGINAL_HEAD,
            forward.ORIGINAL_WITHOUT,
            forward.ORIGINAL_PARTLY.format(count=2),
        ):
            with self.subTest(head=head):
                raw = f"正文第一行\n\n{head}`{path}`\n\n尾部说明"
                cleaned = attachments.without_original(raw)
                self.assertEqual(cleaned, "正文第一行\n\n尾部说明")
                quoted = f"> {head}`{path}`\n保留行"
                self.assertEqual(attachments.without_original(quoted).strip(), "保留行")
        plain = "普通消息，不含原始记录行"
        self.assertEqual(attachments.without_original(plain), plain)

    def test_nobody_is_shown_the_local_path_with_or_without_a_text_to_show(self):
        """Every user-facing surface strips the hidden original-record line while preserving visible text."""
        quoted = {
            "ok": True,
            "data": {
                "items": [
                    {**child(0, "merge_forward", "Merged"), "message_id": "om_fwd"},
                    *detail(501)["data"]["items"],
                ]
            },
        }
        asked = {
            "message_id": "om_ask",
            "message_type": "text",
            "parent_id": "om_fwd",
            "content": json.dumps({"text": "看看这段"}),
        }
        quote = enrich_incoming_event(
            asked,
            self.media,
            fetch_message_details=True,
            message_detail_fetcher=lambda mid, *_, **__: {
                "om_fwd": quoted,
                "om_ask": {
                    "ok": True,
                    "data": {"items": [child(0, content={"text": "看看这段"}, message_id="om_ask", parent_id="om_fwd")]},
                },
            }[mid],
        )
        deep = self.read(layered(6))
        refused = self.read({"om_fwd": forwards(2), "om_child_2": REFUSED})
        state = self.topic.parent.parent
        collector = web_collect.Collector(SimpleNamespace(state_dir=state))
        origins = web_said.Origins(state, "oc_chat")

        def page(row):
            return [data for _, data, _ in collector.entries([row], [], topic="t1")]

        ways = {
            "page": lambda text: page({"role": "user", "content": text, "message_id": "om_s", "time": 1}),
            "page, a text to show": lambda text: page(
                {"role": "user", "content": text, "display_content": "看看", "message_id": "om_s", "time": 1}
            ),
            "page, said": lambda text: web_said.said(
                {"role": "user", "content": text, "display_content": deep.display_text, "message_id": "om_fwd"},
                None,
                origins,
            ),
            "page's words": web_images.scrub,
            "task card": lambda text: recent_user_questions([{"role": "user", "content": text}], "别的"),
            "question": lambda text: [
                question_display_text({"content": text}),
                question_display_text({"display_content": text}),
            ],
            "his words": attachments.message_words,
            "latest supplement": lambda text: shown_preview({"text": text}),
            "receipt": lambda text: receipt_card({"status": "sent", "job_id": 7, "text": text}),
        }
        for name, text in (("quoted", quote.text), ("deep", deep.text), ("refused", refused.text)):
            self.assertIn(str(self.topic), text)
            for way, shown in ways.items():
                with self.subTest(message=name, way=way):
                    rendered = json.dumps(shown(text), ensure_ascii=False)
                    self.assertNotIn("-forward.json", rendered)
                    self.assertNotIn("合并转发原始记录", rendered)
        self.assertIn("第 1 层的话", json.dumps(ways["page"](deep.text), ensure_ascii=False))

    def test_surfaces_strip_literal_original_line_without_leaking_path(self):
        raw = (
            "用户正文\n\n"
            "合并转发原始记录（含上面省略的部分）：`/tmp/topics/t1/messages/om_fwd-forward.json`"
        )
        for name, rendered in (
            ("web_images.scrub", web_images.scrub(raw)),
            ("question_display_text(content)", question_display_text({"content": raw})),
            ("question_display_text(display_content)", question_display_text({"display_content": raw})),
            ("message_words", attachments.message_words(raw)),
            ("shown_preview", shown_preview({"text": raw})),
            ("receipt_card", json.dumps(receipt_card({"status": "sent", "job_id": 7, "text": raw}), ensure_ascii=False)),
        ):
            with self.subTest(surface=name):
                self.assertNotIn("om_fwd-forward.json", rendered)
                self.assertNotIn("合并转发原始记录", rendered)
                self.assertIn("用户正文", rendered)


if __name__ == "__main__":
    unittest.main()
