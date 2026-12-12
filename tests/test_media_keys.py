from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from covey.core.attachments import ATTACHMENTS_HEADER  # noqa: E402
from covey.feishu.forward import MERGE_FORWARD_TYPE, render_merge_forward_detail  # noqa: E402
from covey.feishu.media import enrich_incoming_event  # noqa: E402
from covey.feishu.message_parts import collect_message_parts  # noqa: E402
from covey.feishu.message_read import IncomingMedia  # noqa: E402
from covey.feishu.events import REPLY_CONTEXT  # noqa: E402


def merge_item(
    msg_type: str,
    content: dict[str, str] | str,
    *,
    message_id: str,
    sender_id: str = "ou_test_sender",
    sender_type: str = "user",
    create_time: str = "1700000000",
) -> dict:
    body_content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return {
        "message_id": message_id,
        "msg_type": msg_type,
        "body": {"content": body_content},
        "sender": {"sender_type": sender_type, "sender_id": {"open_id": sender_id}},
        "create_time": create_time,
    }


def message_detail(*items: dict) -> dict:
    return {"data": {"items": list(items)}}


class MediaKeyExtractionTest(unittest.TestCase):
    """Regression: img/file key regexes must not swallow ordinary English words."""

    def test_common_english_words_in_rich_text_are_not_media_keys(self) -> None:
        post_content = {"content": [[{"tag": "text", "text": "please check file lark_bridge_media.py and the image loading bug"}]]}
        texts, image_keys, file_keys = collect_message_parts(post_content)
        self.assertEqual(texts, ["please check file lark_bridge_media.py and the image loading bug"])
        self.assertEqual(image_keys, [])
        self.assertEqual(file_keys, [])

    def test_img_and_file_prefixed_words_are_not_media_keys(self) -> None:
        texts, image_keys, file_keys = collect_message_parts(
            {"tag": "text", "text": "my filename is a.txt, imgs look wrong, see file_path and file_system"}
        )
        self.assertEqual(texts, ["my filename is a.txt, imgs look wrong, see file_path and file_system"])
        self.assertEqual(image_keys, [])
        self.assertEqual(file_keys, [])

    def test_versioned_key_shapes_still_parse(self) -> None:
        self.assertEqual(collect_message_parts("[Image: img_v3_smoke]"), ([], ["img_v3_smoke"], []))
        self.assertEqual(
            collect_message_parts({"tag": "text", "text": "看图 [Image: img_v3_text]"}),
            (["看图"], ["img_v3_text"], []),
        )
        self.assertEqual(collect_message_parts("file_v2_abc123")[2], ["file_v2_abc123"])

    def test_uuid_style_key_shapes_still_parse(self) -> None:
        v2_key = "img_v2_041b28e3-5680-48c2-9af2-497ace79333g"
        legacy_key = "img_7ea74629-9191-4176-998c-2e603c9c5e8g"
        self.assertEqual(collect_message_parts(v2_key)[1], [v2_key])
        self.assertEqual(collect_message_parts(legacy_key)[1], [legacy_key])

    def test_structured_key_fields_bypass_the_text_regex(self) -> None:
        self.assertEqual(collect_message_parts({"image_key": "img_v3_from_dict"})[1], ["img_v3_from_dict"])
        self.assertEqual(
            collect_message_parts({"zh_cn": {"content": [[{"tag": "text", "text": "hello"}, {"tag": "img", "image_key": "img_v3_json"}]]}}),
            (["hello"], ["img_v3_json"], []),
        )


class MergeForwardRenderingTest(unittest.TestCase):
    def test_merge_forward_detail_renders_text_card_and_downloaded_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp)
            calls: list[tuple[str, str, str]] = []

            def fake_download(**kwargs):
                calls.append((kwargs["message_id"], kwargs["kind"], kwargs["file_key"]))
                return IncomingMedia(
                    key=kwargs["file_key"],
                    kind=kwargs["kind"],
                    local_path=media_dir / f"{kwargs['file_key']}.png",
                )

            parent_id = "om_parent"
            detail = {
                "ok": True,
                "data": {
                    "items": [
                        merge_item(MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"', message_id=parent_id),
                        merge_item("text", {"text": "我把任务重跑了，看下指标正常吗？"}, message_id="om_child_1"),
                        merge_item("image", {"image_key": "img_v3_child"}, message_id="om_child_2"),
                        merge_item(
                            "interactive",
                            {
                                "elements": [
                                    [
                                        {"tag": "text", "text": "卡片正文"},
                                        {"tag": "img", "image_key": "img_v3_card"},
                                    ]
                                ]
                            },
                            message_id="om_child_3",
                            sender_type="app",
                        ),
                    ]
                },
            }

            rendered = render_merge_forward_detail(
                detail,
                parent_message_id=parent_id,
                media_dir=media_dir,
                downloader=fake_download,
            )

            self.assertIn("合并转发消息，共 3 条记录", rendered)
            self.assertIn("我把任务重跑了，看下指标正常吗？", rendered)
            self.assertIn("卡片正文", rendered)
            self.assertIn("[图片:", rendered)
            # Each resource is downloaded through the forwarded message that holds it.
            self.assertEqual(
                calls,
                [
                    ("om_child_2", "image", "img_v3_child"),
                    ("om_child_3", "image", "img_v3_card"),
                ],
            )

    def test_merge_forward_detail_truncates_long_threads(self) -> None:
        detail = {
            "ok": True,
            "data": {
                "items": [
                    merge_item("text", {"text": f"msg {idx}"}, message_id=f"om_child_{idx}")
                    for idx in range(5)
                ]
            },
        }

        rendered = render_merge_forward_detail(
            detail,
            parent_message_id="om_parent",
            media_dir=Path("/tmp"),
            max_items=2,
            downloader=lambda **_kwargs: IncomingMedia(key="unused", kind="image", error="unused"),
        )

        self.assertIn("合并转发消息，共 5 条记录", rendered)
        self.assertIn("仅解析前 2 条", rendered)
        self.assertIn("msg 0", rendered)
        self.assertIn("msg 1", rendered)
        self.assertNotIn("msg 2", rendered)

    def test_forwarded_card_keeps_its_header_columns_panels_and_divs(self) -> None:
        # The detail API gives the sender's card JSON (user_card_content), not the flattened form.
        def column_set(text):
            return {"tag": "column_set", "columns": [{"tag": "column", "elements": [{"tag": "markdown", "content": text}]}]}
        card = {
            "header": {"title": {"tag": "plain_text", "content": "Oncall工单信息"}},
            "elements": [
                {"tag": "markdown", "content": "基础信息"},
                column_set("【问题描述】：提交时报没有权限"),
                {"tag": "div", "text": {"tag": "lark_md", "content": "logId 2026"},
                 "fields": [{"is_short": True, "text": {"tag": "plain_text", "content": "级别 P2"}}]},
                {"tag": "collapsible_panel", "header": {"title": {"tag": "lark_md", "content": "详情信息"}},
                 "elements": [column_set("【工单详情】：链接")]},
                {"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "认领"}}]},
            ],
        }
        rendered = render_merge_forward_detail(
            message_detail(merge_item("interactive", card, message_id="om_card", sender_type="app")),
            parent_message_id="om_parent",
            media_dir=Path("/tmp"),
            downloader=lambda **_kwargs: IncomingMedia(key="unused", kind="image", error="unused"),
        )

        texts = ["Oncall工单信息", "基础信息", "【问题描述】：提交时报没有权限", "logId 2026", "级别 P2", "详情信息", "【工单详情】：链接"]
        positions = [rendered.index(text) for text in texts]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("认领", rendered)
        # A post's title is not a header: it stays out of the text a command is read from.
        self.assertEqual(collect_message_parts({"title": "标题", "content": [[{"tag": "text", "text": "/pair 1"}]]})[0],
                         ["/pair 1"])

    def test_enrich_merge_forward_uses_injected_detail_and_reports_api_failure(self) -> None:
        event = {
            "message_id": "om_parent",
            "message_type": MERGE_FORWARD_TYPE,
            "content": '"Merged and Forwarded Message"',
        }

        rendered = enrich_incoming_event(
            event,
            Path("/tmp"),
            message_detail={"ok": False, "error": {"message": "no permission"}},
        ).text

        self.assertIn("合并转发消息", rendered)
        self.assertIn("no permission", rendered)

    def test_an_answer_sent_as_a_merge_forward_carries_the_forwarded_messages(self) -> None:
        detail = {"ok": True, "data": {"items": [merge_item(MERGE_FORWARD_TYPE, {}, message_id="om_parent"),
                                                 merge_item("text", {"text": "转发的正文"}, message_id="om_inner")]}}
        enriched = enrich_incoming_event({"message_id": "om_parent", "message_type": MERGE_FORWARD_TYPE,
                                          "content": '"Merged and Forwarded Message"'}, Path("/tmp"),
                                         message_detail=detail)
        self.assertTrue(enriched.display_text.startswith("[合并转发 "))
        self.assertNotIn("转发的正文", enriched.display_text)
        self.assertIn("转发的正文", enriched.attachments)  # The answer's or held note's model text.
        self.assertEqual(enriched.attachments, enriched.text)


class NestedForwardTest(unittest.TestCase):
    def detail(self, *items):
        return {"ok":True,"data":{"items":list(items)}}

    def test_nested_text_image_and_cycle(self):
        root = self.detail(merge_item(MERGE_FORWARD_TYPE, {}, message_id="nested"))
        nested = self.detail(
            merge_item(MERGE_FORWARD_TYPE, {}, message_id="nested"),
            merge_item("text", {"text":"内层正文"}, message_id="text"),
            merge_item("image", {"image_key":"img_v3_nested"}, message_id="image"),
            merge_item(MERGE_FORWARD_TYPE, {}, message_id="root"))
        fetches, downloads = [], []
        def fetch(mid, profile):
            fetches.append(mid)
            return nested
        def download(**kw):
            downloads.append(kw)
            return IncomingMedia(key=kw['file_key'],kind=kw['kind'],local_path=Path('/tmp/image.png'))
        text = render_merge_forward_detail(root,parent_message_id="root",media_dir=Path('/tmp'),message_detail_fetcher=fetch,downloader=download)
        self.assertIn("内层正文",text)
        self.assertIn("/tmp/image.png",text)
        self.assertIn("循环引用",text)
        self.assertEqual(fetches,["nested"])
        self.assertEqual(downloads[0]['message_id'],'image')

    def test_shared_budget_depth_and_fetch_failure(self):
        root = self.detail(merge_item(MERGE_FORWARD_TYPE,{},message_id='nested'))
        calls=[]
        def fetch(mid, profile):
            calls.append(mid)
            return self.detail(merge_item('text',{'text':'first'},message_id='one'),merge_item('text',{'text':'second'},message_id='two'))
        text=render_merge_forward_detail(root,parent_message_id='root',media_dir=Path('/tmp'),max_items=2,message_detail_fetcher=fetch)
        self.assertIn('first',text)
        self.assertNotIn('second',text)
        self.assertIn('累计达到',text)
        calls.clear()
        text=render_merge_forward_detail(root,parent_message_id='root',media_dir=Path('/tmp'),max_depth=1,message_detail_fetcher=fetch)
        self.assertIn('层限制',text)
        self.assertEqual(calls,[])
        text=render_merge_forward_detail(root,parent_message_id='root',media_dir=Path('/tmp'),message_detail_fetcher=lambda *args:{'ok':False,'error':'不可访问'})
        self.assertIn('不可访问',text)

    def test_reply_to_forward_expands_nested_contents(self):
        parent=self.detail(merge_item(MERGE_FORWARD_TYPE,{},message_id='parent'),merge_item(MERGE_FORWARD_TYPE,{},message_id='nested'))
        nested=self.detail(merge_item('text',{'text':'被回复内层正文'},message_id='text'))
        from covey.feishu.forward import render_replied_message_context
        text=render_replied_message_context({'parent_id':'parent'},parent,media_dir=Path('/tmp'),message_detail_fetcher=lambda *args:nested)
        self.assertIn('被回复内层正文',text)


class ReplyContextRenderingTest(unittest.TestCase):
    # A reply in a thread as lark-cli 1.0.98 delivers it (MESSAGE_EVENT_JQ) and the consumer marks
    # it, and the message details Feishu returns for it and its parent (shapes as recorded in live
    # history, 2026-10-26).
    EVENT = {"message_id": "om_reply", "message_type": "text", "chat_id": "oc_chat", "create_time": "1700000000",
             "content": json.dumps({"text": "我回复的是这条"}, ensure_ascii=False),
             "root_id": "om_parent", "reply_to": "om_parent", "thread_id": "omt_reply",
             "mentions": [{"id": "ou_codex", "key": "@_user_1", "name": "Codex"}], REPLY_CONTEXT: True}
    # The same message from a lark-cli before 1.0.69: no reply context, and no marker.
    OLD_CLI = ("reply_to", "root_id", "thread_id", "mentions", REPLY_CONTEXT)

    def enrich(self, drop=(), again=None, **fields):
        """The enriched EVENT without ``drop``, with ``fields``; and the message IDs fetched. A list
        ``again`` gets the same event enriched a second time, over the same media directory."""
        reply_item = merge_item("text", {"text": "你怎么看？"}, message_id="om_reply")
        reply_item.update(root_id="om_parent", parent_id="om_parent", thread_id="omt_reply", chat_id="oc_chat",
                          mentions=[{"id": "ou_codex", "id_type": "open_id", "key": "@_user_1", "name": "Codex",
                                     "tenant_key": "t"}])
        parent_item = merge_item("interactive", {"elements": [[{"tag": "text", "text": "已开启全新 Codex 会话。"}]]},
                                 message_id="om_parent", sender_type="app")
        details = {"om_reply": message_detail(reply_item), "om_parent": message_detail(parent_item)}
        calls: list[str] = []

        def fake_fetch(message_id: str, _profile=None) -> dict:
            calls.append(message_id)
            return details[message_id]
        event = {**{k: v for k, v in self.EVENT.items() if k not in drop}, **fields}
        with tempfile.TemporaryDirectory() as tmp:
            enriched = enrich_incoming_event(event, Path(tmp), fetch_message_details=True,
                                             message_detail_fetcher=fake_fetch)
            if again:
                again.append(enrich_incoming_event(event, Path(tmp), fetch_message_details=True,
                                                   message_detail_fetcher=fake_fetch))
        return enriched, calls

    def test_a_reply_fetches_only_its_parent(self) -> None:
        from covey.feishu.events import MESSAGE_EVENT_JQ
        self.assertIn("reply_to", MESSAGE_EVENT_JQ)  # lark-cli's name for the parent.
        enriched, calls = self.enrich()
        self.assertEqual(calls, ["om_parent"])
        self.assertEqual(enriched.event["parent_id"], "om_parent")
        self.assertEqual(enriched.event["root_id"], "om_parent")
        self.assertEqual(enriched.event["thread_id"], "omt_reply")
        self.assertIn("我回复的是这条", enriched.text)
        self.assertIn("提及信息", enriched.text)
        self.assertIn("@_user_1", enriched.text)
        self.assertIn("话题起始消息（背景参考）", enriched.text)
        self.assertIn("不代表本条消息要补充话题的第一个任务", enriched.text)
        self.assertNotIn("被回复消息：", enriched.text)
        self.assertIn("parent_id: `om_parent`", enriched.text)
        self.assertIn("已开启全新 Codex 会话", enriched.text)

    def test_a_topic_s_first_message_is_read_from_feishu_once(self) -> None:
        # S37: every reply in a topic read it again (msg_get 0.43 s on the way to its queued card).
        again = [None]
        enriched, calls = self.enrich(again=again)
        self.assertEqual(calls, ["om_parent"])  # Not read a second time.
        self.assertEqual(again[1].text, enriched.text)  # The model gets the same text.
        _, calls = self.enrich(again=[None], root_id="om_root")  # A quoted message, not the first: read each time.
        self.assertEqual(calls, ["om_parent", "om_parent"])

    def test_the_event_gives_what_the_messages_own_detail_gave(self) -> None:
        # The own detail is still read first for an event of an older lark-cli, which names no
        # parent, and for a marked one with a root but no reply_to: the prompt, the card text and
        # the reply fields come out as from the event alone. (Another bot's mention shows its
        # open_id from the event where the detail gave its app ID.)
        enriched, _ = self.enrich()
        for drop in (self.OLD_CLI, ("reply_to",)):
            fetched, calls = self.enrich(drop=drop)
            self.assertEqual(calls, ["om_reply", "om_parent"], drop)
            self.assertEqual((enriched.text, enriched.display_text, enriched.attachments),
                             (fetched.text, fetched.display_text, fetched.attachments), drop)
            for key in ("message_id", "message_type", "root_id", "parent_id", "thread_id", "chat_id", "create_time"):
                self.assertEqual(enriched.event.get(key), fetched.event.get(key), (drop, key))

    def test_a_message_that_replies_to_nothing_fetches_nothing(self) -> None:
        enriched, calls = self.enrich(drop=("root_id", "reply_to", "thread_id"))
        self.assertEqual(calls, [])
        self.assertNotIn("parent_id", enriched.text)
        self.assertIn("我回复的是这条", enriched.text)
        self.assertIn("@_user_1", enriched.text)
        topic_root, calls = self.enrich(drop=("root_id", "reply_to"))  # A topic group's root post.
        self.assertEqual((calls, topic_root.text), ([], enriched.text))
        _, calls = self.enrich(drop=("root_id", "reply_to", "thread_id", REPLY_CONTEXT))
        self.assertEqual(calls, ["om_reply", "om_parent"])  # Unmarked: it may be a reply all the same.

    def test_a_message_without_its_type_still_fetches_its_detail(self) -> None:
        enriched, calls = self.enrich(drop=("message_type", "root_id", "reply_to", "thread_id"))
        self.assertEqual(calls, ["om_reply", "om_parent"])  # The detail names the parent.
        self.assertEqual(enriched.event["message_type"], "text")

    def test_explicit_reply_to_later_message_preserves_that_quote(self):
        from covey.feishu.forward import render_replied_message_context
        text = render_replied_message_context(
            {"parent_id": "om_second", "root_id": "om_first", "thread_id": "omt_thread"},
            message_detail(merge_item("text", {"text": "第二轮的具体要求"}, message_id="om_second")),
            media_dir=Path("/unused"))
        self.assertIn("回复上下文", text)
        self.assertIn("被回复消息：", text)
        self.assertIn("第二轮的具体要求", text)
        self.assertNotIn("话题起始消息", text)

    def test_enrich_reply_of_a_slash_message_keeps_its_reply_context(self) -> None:
        # 2026-10-26: slash commands are no longer recognised; "/help" is text like any other.
        enriched, calls = self.enrich(content=json.dumps({"text": "/help"}, ensure_ascii=False))
        self.assertEqual(calls, ["om_parent"])
        self.assertTrue(enriched.text.startswith("/help"))
        self.assertIn("om_parent", enriched.text)  # Its reply context is kept like any message's.
        self.assertEqual(enriched.event["parent_id"], "om_parent")

    def test_an_answer_gets_the_quoted_message_but_shows_only_what_was_written(self) -> None:
        enriched, _ = self.enrich(root_id="om_root")
        self.assertEqual(enriched.display_text, "我回复的是这条")
        self.assertIn("被回复消息：", enriched.attachments)  # An answer or held note sends this to the model.
        self.assertIn("已开启全新 Codex 会话", enriched.attachments)
        self.assertNotIn("我回复的是这条", enriched.attachments)

    def test_an_answer_in_a_topic_does_not_carry_the_topic_root_or_the_mentions(self):
        enriched, _ = self.enrich()  # parent_id == root_id in a thread: the topic's first message.
        self.assertIn("话题起始消息（背景参考）", enriched.text)
        self.assertEqual(enriched.attachments, "")


class ReplyContextMarkerTest(unittest.TestCase):
    """The consumer marks message events only when its lark-cli's schema names the reply context."""

    @staticmethod
    def cli(stdout, code=0, asked=None):
        def argv(profile, *args):
            if asked is not None:
                asked.append((profile, *args))
            return [sys.executable, "-c", f"import sys; sys.stdout.write({stdout!r}); sys.exit({code})"]
        return argv

    def test_only_a_schema_with_the_reply_context_counts(self) -> None:
        from covey.feishu.events import names_reply_context
        schema = lambda *fields: json.dumps({"resolved_output_schema": {"properties": dict.fromkeys(fields, {})}})
        asked = []
        self.assertTrue(names_reply_context(self.cli(schema("reply_to", "root_id", "mentions", "content"), asked=asked), "p"))
        self.assertEqual(asked, [("p", "event", "schema", "im.message.receive_v1", "--json")])
        for argv in (self.cli(schema("root_id", "mentions", "content")),  # Before 1.0.69.
                     self.cli(schema("reply_to", "root_id", "mentions"), code=1),
                     self.cli("unknown command \"schema\""), self.cli("[]"),
                     lambda profile, *args: [str(Path(__file__).parent / "no-such-lark-cli")]):
            self.assertFalse(names_reply_context(argv, "p"))

    def test_the_consumer_marks_each_event_when_its_lark_cli_names_the_context(self) -> None:
        from types import SimpleNamespace
        from unittest import mock
        from covey.feishu import events
        for names, expected in ((True, {"message_id": "om_1", REPLY_CONTEXT: True}), (False, {"message_id": "om_1"})):
            handled, logs = [], []

            def stream(**kwargs):
                kwargs["handle_event"]({"message_id": "om_1"})
            with mock.patch.object(events, "names_reply_context", lambda argv, profile: names), \
                    mock.patch.object(events, "consume_event_stream", stream):
                events.consume(SimpleNamespace(profile="p"), events.MESSAGE_EVENT_KEY, shutdown=None, set_process=None,
                               handle=lambda event, ctx: handled.append(event), log=logs.append, retry_seconds=300)
            self.assertEqual(handled, [expected])
            self.assertEqual(len(logs), 0 if names else 1)


if __name__ == "__main__":
    unittest.main()


class AttachmentReceiptTest(unittest.TestCase):
    """What the request panel shows and what the model is told about attachments."""

    POST = ('![Image](img_v3_0216k_a7948a8b-3519-4579-8110-4b4719d852bg)\n'
            '还有两个问题\n<file key="file_v3_0016k_1869e4e0-a592-41b0-a868-a2153e1fa1ag" name="report.html"/>')

    def enrich(self, content, downloads):
        from unittest import mock
        from covey.feishu import message_read

        def fake(**kw):
            ok = downloads.get(kw["file_key"], True)
            path = Path("/tmp/media") / (kw["file_key"] + (Path(kw.get("name") or "x.png").suffix or ".bin"))
            return IncomingMedia(key=kw["file_key"], kind=kw["kind"], local_path=path if ok else None,
                                 error=None if ok else "HTTP 403 no permission")
        with mock.patch.object(message_read, "download_resource", side_effect=fake):
            return enrich_incoming_event({"message_id": "om_x", "message_type": "post", "content": content}, Path("/tmp/media"))

    def test_rendered_attachments_become_a_summary_not_broken_markup(self):
        enriched = self.enrich(self.POST, {})
        for text in (enriched.text, enriched.display_text):
            self.assertNotIn("!(", text)
            self.assertNotIn("![", text)
            self.assertNotIn("<file", text)
        self.assertNotIn("img_v3_", enriched.display_text)
        self.assertEqual(enriched.display_text, "还有两个问题\n附件：图片 1 张、文件 1 个（report.html）")
        self.assertIn("文件 1（report.html）: `/tmp/media/file_v3_0016k_1869e4e0-a592-41b0-a868-a2153e1fa1ag.html`",
                      enriched.text)
        self.assertIn("已下载到本地", enriched.text)

    def test_the_attachment_lines_are_kept_apart_for_answers(self):
        enriched = self.enrich(self.POST, {"file_v3_0016k_1869e4e0-a592-41b0-a868-a2153e1fa1ag": False})
        self.assertTrue(enriched.attachments.startswith(ATTACHMENTS_HEADER))
        self.assertIn("`/tmp/media/img_v3_0216k_a7948a8b-3519-4579-8110-4b4719d852bg.png`", enriched.attachments)
        self.assertIn("文件 1（report.html）: HTTP 403 no permission", enriched.attachments)
        self.assertNotIn("还有两个问题", enriched.attachments)
        plain = enrich_incoming_event({"message_id": "om_y", "message_type": "text",
                                       "content": '{"text": "只有文字"}'}, Path("/tmp/media"))
        self.assertEqual(plain.attachments, "")

    def test_a_failed_download_is_counted_and_named(self):
        enriched = self.enrich(self.POST, {"file_v3_0016k_1869e4e0-a592-41b0-a868-a2153e1fa1ag": False})
        self.assertIn("1 个下载失败", enriched.display_text)
        self.assertIn("附件下载失败（内容未传给模型）", enriched.text)
        self.assertIn("文件 1（report.html）: HTTP 403 no permission", enriched.text)

    def test_quoted_and_forwarded_links_keep_their_address(self):
        post = {"zh_cn": {"content": [[{"tag": "text", "text": "看这个 "},
                                      {"tag": "a", "text": "周报", "href": "https://example.feishu.cn/docx/AbC123"}]]}}
        texts, _, _ = collect_message_parts(post)
        self.assertEqual(texts, ["看这个", "[周报](https://example.feishu.cn/docx/AbC123)"])
        child = {"message_id": "c1", "msg_type": "post", "body": {"content": json.dumps(post)}}
        text = render_merge_forward_detail({"data": {"items": [child]}}, parent_message_id="root", media_dir=Path("/tmp"),
                                           downloader=lambda **_kw: None)
        self.assertIn("https://example.feishu.cn/docx/AbC123", text)

    def test_document_links_say_the_document_was_not_read(self):
        enriched = self.enrich("看下 [周报](https://example.feishu.cn/wiki/AbC123)", {})
        self.assertIn("[周报](https://example.feishu.cn/wiki/AbC123)", enriched.text)
        self.assertIn("没有读取文档正文", enriched.text)
        self.assertNotIn("没有读取文档正文", self.enrich("普通消息 https://example.com/a", {}).text)

    def test_forward_summary_counts_content_and_names_what_was_left_out(self):
        items = [{"message_id": "c%d" % i, "msg_type": "text", "body": {"content": json.dumps({"text": "m%d" % i})}}
                 for i in range(3)]
        items.append({"message_id": "img", "msg_type": "image", "body": {"content": json.dumps({"image_key": "img_v3_a"})}})
        items.append({"message_id": "file", "msg_type": "file",
                      "body": {"content": json.dumps({"file_key": "file_v3_b", "file_name": "日志.txt"})}})
        from unittest import mock
        from covey.feishu import message_read
        outputs = []

        def run(argv, cwd, **_kw):
            out = argv[argv.index("--output") + 1]
            outputs.append(out)
            if argv[argv.index("--type") + 1] == "image":
                (Path(cwd) / out).write_text("x")
                return mock.Mock(returncode=0, stdout="", stderr="")
            return mock.Mock(returncode=1, stdout="", stderr="denied")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(message_read.subprocess, "run", side_effect=run):
            enriched = enrich_incoming_event({"message_id": "om_f", "message_type": MERGE_FORWARD_TYPE, "content": "x"},
                                             Path(tmp), message_detail={"data": {"items": items}})
        self.assertEqual(enriched.display_text, "[合并转发 5 条，图片 1 张，1 个下载失败]")
        self.assertIn("[文件下载失败（日志.txt）", enriched.text)
        self.assertTrue(outputs[-1].endswith(".txt"))  # The forwarded file name reached the download.
        failed = enrich_incoming_event({"message_id": "om_g", "message_type": MERGE_FORWARD_TYPE, "content": "x"},
                                       Path("/tmp"), message_detail={"ok": False, "error": "forbidden"})
        self.assertEqual(failed.display_text, "[合并转发 0 条；未完整展开：展开失败]")
        self.assertIn("没有传给模型", failed.text)

    def test_slow_lark_cli_marks_the_attachment_failed_instead_of_dropping_the_message(self):
        import subprocess
        from unittest import mock
        from covey.feishu import message_read
        def run(argv, **_kw):
            raise subprocess.TimeoutExpired(argv, 60)
        event = {"message_id": "om_slow", "message_type": "image", "parent_id": "om_parent",
                 "content": json.dumps({"image_key": "img_v3_k"})}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(message_read.subprocess, "run", side_effect=run):
            enriched = enrich_incoming_event(event, Path(tmp), fetch_message_details=True)
        self.assertIn("timed out after 60s", enriched.text)
        self.assertNotIn("lark-cli", enriched.text)

    def test_a_slow_or_missing_lark_cli_leaves_an_outgoing_image_link_as_written(self):
        import subprocess
        from unittest import mock
        from covey.feishu import outgoing_images
        for error in (subprocess.TimeoutExpired(["lark-cli"], 60), FileNotFoundError("lark-cli")):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "plot.png").write_bytes(b"\x89PNG")
                text = "结果见图：![曲线](plot.png)"
                with mock.patch.object(outgoing_images.subprocess, "run", side_effect=error):
                    shown = outgoing_images.prepare_outgoing_markdown_images(text, base_dirs=[Path(tmp)])
                self.assertEqual(shown, text)

    def test_a_legacy_local_state_outbox_is_not_searched(self):
        # <workdir>/.local-state/outgoing_media and generated went after 0.2.0 (CHANGELOG): the image stays a path.
        from unittest import mock
        from covey.feishu import outgoing_images
        with tempfile.TemporaryDirectory() as tmp:
            outbox = Path(tmp) / ".local-state" / "outgoing_media"
            outbox.mkdir(parents=True)
            (outbox / "old.png").write_bytes(b"\x89PNG")
            (Path(tmp) / "new.png").write_bytes(b"\x89PNG")
            for name, shown in (("new.png", "![图](img_v3_fake)"), ("old.png", "![图](old.png)")):
                with self.subTest(name=name), mock.patch.object(outgoing_images, "upload_image", return_value="img_v3_fake"):
                    self.assertEqual(outgoing_images.prepare_outgoing_markdown_images(f"![图]({name})", base_dirs=[Path(tmp)]),
                                     shown)

    def test_downloaded_file_keeps_its_type(self):
        from unittest import mock
        from covey.feishu import message_read
        with tempfile.TemporaryDirectory() as tmp:
            def run(argv, cwd, **_kw):
                out = argv[argv.index("--output") + 1]
                (Path(cwd) / out).write_text("x")
                return mock.Mock(returncode=0, stdout="", stderr="")
            with mock.patch.object(message_read.subprocess, "run", side_effect=run):
                got = message_read.download_resource(message_id="om_x", file_key="file_v3_k", kind="file",
                                              media_dir=Path(tmp), name="验收报告.HTML")
        self.assertEqual(got.local_path.suffix, ".html")


class ForwardTreeTest(unittest.TestCase):
    """Shapes taken from a real 2026-10-19 forward (detail of one merge_forward message)."""

    def item(self, mid, msg_type, content, upper=None):
        row = merge_item(msg_type, content, message_id=mid)
        if upper:
            row["upper_message_id"] = upper
        return row

    def test_one_response_holds_the_whole_tree_and_is_rendered_once(self):
        detail = message_detail(
            self.item("root", MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"'),
            self.item("mid", MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"', "root"),
            self.item("deep", MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"', "mid"),
            self.item("hidden", "text", {"text": "[转发层数过多，内容已被隐藏]"}, "deep"),
            self.item("mid-note", "text", {"text": "中间层正文"}, "mid"),
            self.item("top-note", "text", {"text": "外层正文"}, "root"))
        enriched = enrich_incoming_event({"message_id": "root", "message_type": MERGE_FORWARD_TYPE, "content": "x"},
                                         Path("/tmp"), message_detail=detail,
                                         message_detail_fetcher=lambda *a: self.fail("already in the response"))
        self.assertEqual(enriched.text.count("中间层正文"), 1)
        self.assertEqual(enriched.text.count("外层正文"), 1)
        self.assertEqual(enriched.display_text, "[合并转发 5 条；未完整展开：飞书隐藏了过深的转发层]")

    def test_post_files_array_and_child_message_download_with_fallback(self):
        post = {"title": "", "content": [[{"tag": "text", "text": "看附件"}]],
                "files": [{"file_key": "file_v3_csv", "file_name": "data.csv", "is_folder": False}]}
        detail = message_detail(
            self.item("root", MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"'),
            self.item("om_post", "post", post, "root"),
            self.item("om_img", "post", {"content": [[{"tag": "img", "image_key": "img_v3_x"}]]}, "root"))
        calls = []

        def download(**kw):
            calls.append((kw["message_id"], kw["file_key"], kw.get("name")))
            ok = kw["message_id"] != "om_img"  # This child refuses; the forward itself is tried next.
            return IncomingMedia(key=kw["file_key"], kind=kw["kind"], local_path=Path("/tmp/x") if ok else None,
                                 error=None if ok else "File not in msg.")
        text = render_merge_forward_detail(detail, parent_message_id="root", media_dir=Path("/tmp"), downloader=download)
        self.assertEqual(calls, [("om_post", "file_v3_csv", "data.csv"), ("om_img", "img_v3_x", ""), ("root", "img_v3_x", "")])
        self.assertIn("看附件", text)
        self.assertIn("（data.csv）", text)

    def test_note_sent_with_a_forward_loses_its_paragraph_markup(self):
        enriched = enrich_incoming_event({"message_id": "om_n", "message_type": "text",
                                          "content": "<p>验收测试 F: 看 a &amp; b</p>"}, Path("/tmp"))
        self.assertEqual(enriched.display_text, "验收测试 F: 看 a & b")
        child = merge_item("text", {"text": "<p>留言</p><p>第二段</p>"}, message_id="c")
        text = render_merge_forward_detail(message_detail(child), parent_message_id="root", media_dir=Path("/tmp"))
        self.assertIn("留言\n第二段", text)
        self.assertNotIn("<p>", text)
        self.assertEqual(collect_message_parts("a <p>literal</p>")[0], ["a <p>literal</p>"])


class SpeakerRowPictureTest(unittest.TestCase):
    """2026-12-02 (信宇): a reply to a lead's answer card took the card's avatar as the quoted message's image, and the web
    page showed the lead's face as the image the owner sent. The picture of a Covey card's speaker row (cards/ui.py
    speaker_row, Feishu gives the card back with its element ids) is the card's look: neither a quote nor a forward
    brings it, and it is not even downloaded. The row's words and the card's other images still come."""

    @staticmethod
    def card(url="https://example.invalid/m"):
        from covey.cards.ui import speaker_row
        row = speaker_row({"who": "专项「RLAC质检」· 负责人", "doing": "answer", "at": "19:57", "words": "汇报一下进展"},
                          avatar="img_face", url=url)
        return {"schema": "2.0", "body": {"elements": [row, {"tag": "markdown", "content": "进展如下"},
                                                       {"tag": "img", "img_key": "img_shot"}]}}

    def setUp(self):
        self.fetched: list[str] = []

    def download(self, **kw):
        self.fetched.append(kw["file_key"])
        return IncomingMedia(key=kw["file_key"], kind=kw["kind"], local_path=Path("/tmp/media") / f"{kw['file_key']}.png")

    def test_the_rows_picture_is_not_an_image_of_the_card_and_its_words_stay(self):
        from covey.cards import ui
        from covey.feishu import message_parts
        self.assertEqual(message_parts.SPEAKER_ROW, ui.ROW_ID)
        for url in ("https://example.invalid/m", ""):  # With a link the row is wrapped in an interactive container.
            texts, images, _files, _names = message_parts.collect_message_parts_named(json.dumps(self.card(url)))
            self.assertEqual(images, ["img_shot"], url)
            self.assertIn("RLAC质检 · 负责人", "\n".join(texts))
            self.assertIn("进展如下", texts)

    def test_a_reply_to_a_covey_card_neither_downloads_nor_lists_its_avatar(self):
        from covey.feishu.forward import render_replied_message_context
        card = merge_item("interactive", self.card(), message_id="om_card", sender_type="app")
        text = render_replied_message_context({"parent_id": "om_card"}, message_detail(card), media_dir=Path("/tmp/media"),
                                              downloader=self.download)
        self.assertEqual(self.fetched, ["img_shot"])
        self.assertEqual(text.count("[被回复图片:"), 1)
        self.assertNotIn("img_face", text)

    def test_a_forwarded_covey_card_counts_only_its_other_images(self):
        from covey.feishu.forward import new_forward_state
        state = new_forward_state()
        card = merge_item("interactive", self.card(), message_id="om_card", sender_type="app")
        text = render_merge_forward_detail(message_detail(card), parent_message_id="om_fwd", media_dir=Path("/tmp/media"),
                                           downloader=self.download, _state=state)
        self.assertEqual((self.fetched, state["images"]), (["img_shot"], 1))
        self.assertNotIn("img_face", text)


class CardFallbackFilterTest(unittest.TestCase):
    """Feishu sends legacy-client downgrade copy and a grey rocket placeholder image for forwarded Card 2.0
    interactive messages unless fetched with card_msg_content_type=user_card_content."""

    DOWNGRADED_CARD = {
        "title": None,
        "elements": [[
            {"tag": "img", "image_key": "img_v3_rocket_placeholder"},
            {"tag": "text", "text": "请升级至最新版本客户端，以查看内容"},
            {"tag": "text", "text": ""},
        ]],
    }
    REAL_CARD = {
        "body": {
            "elements": [
                {
                    "tag": "column_set",
                    "element_id": "speaker_row",
                    "columns": [
                        {"tag": "column", "elements": [{"tag": "img", "img_key": "img_v3_avatar"}]},
                        {"tag": "column", "elements": [{"tag": "markdown", "content": "**专项 · 负责人**"}]},
                    ],
                },
                {"tag": "markdown", "content": "卡片里的真实分析正文"},
                {"tag": "img", "img_key": "img_v3_real_chart"},
            ],
        },
    }

    def test_whole_card_downgrade_drops_upgrade_copy_and_rocket_key(self) -> None:
        from covey.feishu import message_parts
        self.assertTrue(message_parts.is_card_fallback_content(self.DOWNGRADED_CARD))
        self.assertFalse(message_parts.is_card_fallback_content(self.REAL_CARD))
        texts, images, files = collect_message_parts(self.DOWNGRADED_CARD)
        self.assertEqual((texts, images, files), ([], [], []))

    def test_partial_card_downgrade_keeps_real_text_and_chart_image(self) -> None:
        argos = {
            "title": "[critical] cpu使用率>80%",
            "elements": [
                [{"tag": "text", "text": "服务: demo-svc"}],
                [{"tag": "img", "image_key": "img_v3_monitor_chart"}],
                [{"tag": "text", "text": "Argos根因分析"}, {"tag": "text", "text": "[分析完成]"}],
                [{"tag": "text", "text": "请升级至最新版本客户端，以查看内容"}],
                [{"tag": "text", "text": "已确认报警"}],
            ],
        }
        texts, images, files = collect_message_parts(argos)
        self.assertIn("服务: demo-svc", texts)
        self.assertIn("已确认报警", texts)
        self.assertNotIn("请升级至最新版本客户端，以查看内容", texts)
        self.assertEqual(images, ["img_v3_monitor_chart"])
        self.assertEqual(files, [])

    def test_plain_text_and_post_discussing_upgrade_copy_are_preserved(self) -> None:
        plain = {"text": "请升级至最新版本客户端，以查看内容"}
        post = {"zh_cn": {"content": [[{"tag": "text", "text": "请升级至最新版本客户端，以查看内容"}]]}}
        self.assertEqual(collect_message_parts(post)[0], ["请升级至最新版本客户端，以查看内容"])
        with tempfile.TemporaryDirectory() as tmp:
            enriched_text = enrich_incoming_event(
                {"message_id": "om_plain", "message_type": "text", "content": json.dumps(plain, ensure_ascii=False)},
                Path(tmp),
            )
            enriched_post = enrich_incoming_event(
                {"message_id": "om_post", "message_type": "post", "content": json.dumps(post, ensure_ascii=False)},
                Path(tmp),
            )
        self.assertEqual(enriched_text.text, "请升级至最新版本客户端，以查看内容")
        self.assertEqual(enriched_post.text, "请升级至最新版本客户端，以查看内容")

    def test_enrich_fetches_user_card_content_for_interactive_even_with_reply_context(self) -> None:
        from unittest import mock
        from covey.app.steer.source_watch import same_words
        from covey.feishu import forward, message_read

        calls: list[str] = []
        downloaded: list[str] = []
        card_item = merge_item("interactive", self.REAL_CARD, message_id="om_card_1")

        def fake_fetch(message_id: str, _profile=None) -> dict:
            calls.append(message_id)
            return message_detail(card_item)

        def fake_download(**kw):
            downloaded.append(kw["file_key"])
            return IncomingMedia(key=kw["file_key"], kind=kw["kind"],
                                 local_path=Path(kw["media_dir"]) / f"{kw['file_key']}.png")

        event = {
            "message_id": "om_card_1",
            "message_type": "interactive",
            "content": json.dumps(self.DOWNGRADED_CARD, ensure_ascii=False),
            REPLY_CONTEXT: True,
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(message_read, "download_resource", side_effect=fake_download):
            enriched = enrich_incoming_event(event, Path(tmp), fetch_message_details=True,
                                             message_detail_fetcher=fake_fetch)
        self.assertEqual(calls, ["om_card_1"])
        self.assertEqual(downloaded, ["img_v3_real_chart"])
        self.assertIn("卡片里的真实分析正文", enriched.text)
        self.assertNotIn("请升级至最新版本客户端", enriched.text)
        self.assertNotIn("img_v3_rocket_placeholder", enriched.text)
        self.assertNotIn("img_v3_avatar", enriched.text)
        # Inbound words match source_watch read-back so replying to the card does not trigger a false edit notice.
        from covey.core.attachments import message_words
        self.assertTrue(same_words(message_words(enriched.text), forward.message_text(card_item)))

    def test_enrich_downgraded_card_without_detail_falls_back_cleanly(self) -> None:
        from unittest import mock
        from covey.feishu import message_parts, message_read

        downloaded: list[str] = []
        event = {
            "message_id": "om_card_offline",
            "message_type": "interactive",
            "content": json.dumps(self.DOWNGRADED_CARD, ensure_ascii=False),
            REPLY_CONTEXT: True,
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            message_read, "download_resource", side_effect=lambda **kw: downloaded.append(kw["file_key"])
        ):
            enriched = enrich_incoming_event(event, Path(tmp), fetch_message_details=True,
                                             message_detail_fetcher=lambda *_: {"ok": False, "error": "timeout"})
        self.assertEqual(downloaded, [])
        self.assertEqual(enriched.text, message_parts.CARD_NO_TEXT)
        self.assertEqual(enriched.display_text, message_parts.CARD_NO_TEXT)
        self.assertNotIn("elements", enriched.text)
        self.assertNotIn("请升级", enriched.text)

    def test_merge_forward_refreshes_downgraded_card_child_and_drops_fallback_when_unavailable(self) -> None:
        from covey.feishu.forward import new_forward_state
        child = merge_item("interactive", self.DOWNGRADED_CARD, message_id="om_child_card", sender_type="app")
        refreshed_item = merge_item("interactive", self.REAL_CARD, message_id="om_child_card", sender_type="app")
        fetched: list[str] = []
        downloaded: list[str] = []

        def fake_fetch(mid: str, _profile=None) -> dict:
            fetched.append(mid)
            return message_detail(refreshed_item)

        def fake_download(**kw):
            downloaded.append(kw["file_key"])
            return IncomingMedia(key=kw["file_key"], kind=kw["kind"],
                                 local_path=Path("/tmp/media") / f"{kw['file_key']}.png")

        state = new_forward_state()
        rendered = render_merge_forward_detail(
            message_detail(child),
            parent_message_id="om_fwd",
            media_dir=Path("/tmp/media"),
            message_detail_fetcher=fake_fetch,
            downloader=fake_download,
            _state=state,
        )
        self.assertEqual(fetched, ["om_child_card"])
        self.assertEqual(downloaded, ["img_v3_real_chart"])
        self.assertIn("卡片里的真实分析正文", rendered)
        self.assertNotIn("请升级至最新版本客户端", rendered)
        self.assertEqual(state["images"], 1)

        # Without a working detail fetch, the downgraded child stays clean with zero images counted.
        downloaded.clear()
        state2 = new_forward_state()
        fallback_rendered = render_merge_forward_detail(
            message_detail(child),
            parent_message_id="om_fwd",
            media_dir=Path("/tmp/media"),
            message_detail_fetcher=lambda *_: {"ok": False, "error": "denied"},
            downloader=fake_download,
            _state=state2,
        )
        self.assertEqual(downloaded, [])
        self.assertEqual(state2["images"], 0)
        self.assertIn("[卡片消息，无可提取文本]", fallback_rendered)
        self.assertNotIn("请升级", fallback_rendered)

    def test_downloaded_rocket_placeholder_and_handoff_carry_are_filtered_by_hash(self) -> None:
        import hashlib
        from unittest import mock
        from covey.app.butler import butler_handoff
        from covey.core.attachments import ListedAttachment
        from covey.feishu import message_parts, message_read

        fake_rocket = b"\x89PNG\r\n\x1a\nFAKE_ROCKET_BYTES"
        fake_digest = hashlib.sha256(fake_rocket).hexdigest()
        real_bytes = b"\x89PNG\r\n\x1a\nREAL_IMAGE_BYTES_LONGER"

        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / "incoming_media"
            media_dir.mkdir()
            rocket_path = media_dir / "om_x-1-img_v3_rocket.png"
            real_path = media_dir / "om_x-2-img_v3_real.png"

            def fake_download(**kw):
                out = rocket_path if kw["file_key"] == "img_v3_rocket" else real_path
                out.write_bytes(fake_rocket if kw["file_key"] == "img_v3_rocket" else real_bytes)
                return IncomingMedia(key=kw["file_key"], kind=kw["kind"], local_path=out)

            with (mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SIZES", frozenset({len(fake_rocket)})),
                  mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_SHA256S", frozenset({fake_digest})),
                  mock.patch.object(message_read, "download_resource", side_effect=fake_download)):
                enriched = enrich_incoming_event(
                    {"message_id": "om_x", "message_type": "interactive",
                     "content": json.dumps({"elements": [[{"tag": "img", "image_key": "img_v3_rocket"},
                                                          {"tag": "img", "image_key": "img_v3_real"}]]})},
                    media_dir,
                )
                self.assertFalse(rocket_path.exists())
                self.assertTrue(real_path.exists())
                self.assertIn(str(real_path), enriched.text)
                self.assertEqual(enriched.display_text, "附件：图片 1 张")

                # Re-create rocket file to verify butler_handoff.carry also filters legacy on-disk rocket files.
                rocket_path.write_bytes(fake_rocket)
                carried = butler_handoff.carry(
                    [ListedAttachment("image", "", str(rocket_path)), ListedAttachment("image", "", str(real_path))],
                    (media_dir,),
                )
                self.assertEqual([Path(item.path) for item in carried], [real_path.resolve()])


class MediaHardeningTest(unittest.TestCase):
    """Regressions for forward fetcher fallback, topic_root no-download placeholders, atomic resource download,
    stale downgraded root-card refresh, speaker-row avatar markdown filtering, and outgoing upload LRU+TTL cache."""

    def tearDown(self) -> None:
        from covey.feishu import outgoing_images

        outgoing_images.clear_upload_cache()

    def test_render_merge_forward_detail_uses_default_fetcher_for_downgraded_card(self) -> None:
        from unittest import mock
        from covey.feishu import message_read

        child = merge_item("interactive", CardFallbackFilterTest.DOWNGRADED_CARD, message_id="om_child_card",
                           sender_type="app")
        refreshed = merge_item("interactive", CardFallbackFilterTest.REAL_CARD, message_id="om_child_card",
                               sender_type="app")
        fetched: list[str] = []

        def fake_default_fetch(mid: str, _profile=None) -> dict:
            fetched.append(mid)
            return message_detail(refreshed)

        with mock.patch.object(message_read, "fetch_message_detail", side_effect=fake_default_fetch):
            rendered = render_merge_forward_detail(
                message_detail(child),
                parent_message_id="om_fwd",
                media_dir=Path("/tmp/media"),
                downloader=lambda **kw: IncomingMedia(key=kw["file_key"], kind=kw["kind"],
                                                      local_path=Path("/tmp/media") / f"{kw['file_key']}.png"),
            )
        self.assertEqual(fetched, ["om_child_card"])
        self.assertIn("卡片里的真实分析正文", rendered)
        self.assertNotIn("请升级", rendered)

    def test_topic_root_reply_skips_media_download_for_direct_and_merge_forward_roots(self) -> None:
        from covey.feishu.forward import render_replied_message_context

        dl_calls: list[dict] = []
        event = {"parent_id": "om_root", "root_id": "om_root", "thread_id": "omt_1"}

        img_root = merge_item("image", {"image_key": "img_root_1"}, message_id="om_root")
        text_img = render_replied_message_context(event, message_detail(img_root), media_dir=Path("/tmp/media"),
                                                  downloader=lambda **kw: dl_calls.append(kw))
        self.assertEqual(dl_calls, [])
        self.assertIn("[被回复图片]", text_img)
        self.assertNotIn("img_root_1", text_img)

        file_root = merge_item("file", {"file_key": "file_root_1", "file_name": "report.pdf"}, message_id="om_root")
        text_file = render_replied_message_context(event, message_detail(file_root), media_dir=Path("/tmp/media"),
                                                   downloader=lambda **kw: dl_calls.append(kw))
        self.assertEqual(dl_calls, [])
        self.assertIn("[被回复文件（report.pdf）]", text_file)
        self.assertNotIn("file_root_1", text_file)

        fwd_root = message_detail(
            merge_item(MERGE_FORWARD_TYPE, '"Merged and Forwarded Message"', message_id="om_root"),
            {**merge_item("image", {"image_key": "img_nested"}, message_id="om_c1"), "upper_message_id": "om_root"},
            {**merge_item("file", {"file_key": "file_nested", "file_name": "spec.csv"}, message_id="om_c2"),
             "upper_message_id": "om_root"},
        )
        text_fwd = render_replied_message_context(event, fwd_root, media_dir=Path("/tmp/media"),
                                                  downloader=lambda **kw: dl_calls.append(kw))
        self.assertEqual(dl_calls, [])
        self.assertIn("[图片]", text_fwd)
        self.assertIn("[文件（spec.csv）]", text_fwd)
        self.assertNotIn("img_nested", text_fwd)
        self.assertNotIn("file_nested", text_fwd)

    def test_download_resource_reuses_valid_cache_atomic_replaces_and_cleans_interrupted_temp(self) -> None:
        import subprocess
        from unittest import mock
        from covey.feishu import message_read

        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp)
            target = media_dir / "om_ok-1-img_k.png"
            target.write_bytes(b"\x89PNG-cached")
            with mock.patch.object(message_read, "run_cli", side_effect=AssertionError("must reuse valid file")):
                reused = message_read.download_resource(message_id="om_ok", file_key="img_k", kind="image",
                                                        media_dir=media_dir, index=1)
            self.assertEqual(reused.local_path, target)

            # A 0-byte leftover file must NOT hit cache; download writes to a sibling temp file then replaces atomically.
            zero = media_dir / "om_zero-1-img_z.png"
            zero.write_bytes(b"")
            seen_outputs: list[str] = []

            def run_ok(argv, cwd, **_kw):
                out = argv[argv.index("--output") + 1]
                seen_outputs.append(out)
                self.assertNotEqual(Path(out).name, zero.name)
                (Path(cwd) / out).write_bytes(b"\x89PNG-fresh")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(message_read, "run_cli", side_effect=run_ok):
                fresh = message_read.download_resource(message_id="om_zero", file_key="img_z", kind="image",
                                                       media_dir=media_dir, index=1)
            self.assertEqual(fresh.local_path, zero)
            self.assertEqual(zero.read_bytes(), b"\x89PNG-fresh")
            self.assertEqual([p.name for p in media_dir.glob(".dl-*")], [])

            # Timeout after partial temp write cleans up the temp file and never creates the target path.
            def run_timeout(argv, cwd, **_kw):
                out = argv[argv.index("--output") + 1]
                (Path(cwd) / out).write_bytes(b"partial-bytes")
                raise subprocess.TimeoutExpired(argv, 60)

            with mock.patch.object(message_read, "run_cli", side_effect=run_timeout):
                timed_out = message_read.download_resource(message_id="om_to", file_key="img_to", kind="image",
                                                           media_dir=media_dir, index=1)
            self.assertIsNone(timed_out.local_path)
            self.assertIn("timed out", timed_out.error or "")
            self.assertFalse((media_dir / "om_to-1-img_to.png").exists())
            self.assertEqual([p.name for p in media_dir.glob(".dl-*")], [])

            # Non-zero exit code after partial temp write cleans up the temp file and leaves no target file.
            def run_fail(argv, cwd, **_kw):
                out = argv[argv.index("--output") + 1]
                (Path(cwd) / out).write_bytes(b"corrupt-partial")
                return mock.Mock(returncode=1, stdout="", stderr="network reset")

            with mock.patch.object(message_read, "run_cli", side_effect=run_fail):
                failed = message_read.download_resource(message_id="om_err", file_key="img_err", kind="image",
                                                        media_dir=media_dir, index=1)
            self.assertIsNone(failed.local_path)
            self.assertIn("network reset", failed.error or "")
            self.assertFalse((media_dir / "om_err-1-img_err.png").exists())
            self.assertEqual([p.name for p in media_dir.glob(".dl-*")], [])

            # Exit code 0 with an empty 0-byte temp file fails cleanly and cleans up the temp file.
            def run_empty(argv, cwd, **_kw):
                out = argv[argv.index("--output") + 1]
                (Path(cwd) / out).write_bytes(b"")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(message_read, "run_cli", side_effect=run_empty):
                empty = message_read.download_resource(message_id="om_empty", file_key="img_empty", kind="image",
                                                       media_dir=media_dir, index=1)
            self.assertIsNone(empty.local_path)
            self.assertIn("empty", empty.error or "")
            self.assertFalse((media_dir / "om_empty-1-img_empty.png").exists())
            self.assertEqual([p.name for p in media_dir.glob(".dl-*")], [])

    def test_saved_topic_root_downgraded_interactive_card_is_refreshed(self) -> None:
        from covey.feishu.media import _save_root

        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp)
            downgraded = message_detail(merge_item("interactive", CardFallbackFilterTest.DOWNGRADED_CARD,
                                                   message_id="om_root", sender_type="app"))
            real = message_detail(merge_item("interactive", CardFallbackFilterTest.REAL_CARD,
                                             message_id="om_root", sender_type="app"))
            _save_root(media_dir, "om_root", downgraded)

            fetched: list[str] = []

            def fake_fetch(mid: str, _profile=None) -> dict:
                fetched.append(mid)
                return real

            reply = {
                "message_id": "om_reply_1", "parent_id": "om_root", "root_id": "om_root", "thread_id": "omt_1",
                "message_type": "text", "content": json.dumps({"text": "继续看"}, ensure_ascii=False),
                REPLY_CONTEXT: True,
            }
            first = enrich_incoming_event(reply, media_dir, fetch_message_details=True,
                                          message_detail_fetcher=fake_fetch)
            self.assertEqual(fetched, ["om_root"])
            self.assertIn("卡片里的真实分析正文", first.text)
            self.assertNotIn("请升级", first.text)

            # Second reply now hits the refreshed on-disk root cache without calling fetcher again.
            reply2 = {**reply, "message_id": "om_reply_2"}
            second = enrich_incoming_event(reply2, media_dir, fetch_message_details=True,
                                           message_detail_fetcher=fake_fetch)
            self.assertEqual(fetched, ["om_root"])
            self.assertIn("卡片里的真实分析正文", second.text)

    def test_speaker_row_markdown_and_raw_image_keys_are_ignored(self) -> None:
        from covey.feishu.message_parts import SPEAKER_ROW, collect_message_parts

        texts, img_keys, file_keys = collect_message_parts({
            "elements": [
                {
                    "element_id": SPEAKER_ROW,
                    "elements": [
                        {"tag": "img", "image_key": "img_av1"},
                        {"tag": "markdown", "content": "![Image](img_av2) 张三 img_v3_av3"},
                    ],
                },
                {"tag": "markdown", "content": "正文 ![图](img_real) file_v3_doc"},
            ],
        })
        self.assertEqual(img_keys, ["img_real"])
        self.assertEqual(file_keys, ["file_v3_doc"])
        self.assertTrue(any("张三" in line for line in texts))

    def test_outgoing_upload_cache_lru_eviction_ttl_expiry_and_stat_warning(self) -> None:
        from unittest import mock
        from covey.feishu import outgoing_images

        outgoing_images.clear_upload_cache()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b, c = root / "a.png", root / "b.png", root / "c.png"
            for p, data in ((a, b"\x89PNG-a"), (b, b"\x89PNG-b"), (c, b"\x89PNG-c")):
                p.write_bytes(data)

            # LRU eviction: capacity=2; insert a, b; touch a; insert c -> b evicted, a and c retained.
            calls: list[Path] = []

            def fake_upload(path: Path, _profile=None) -> str:
                calls.append(path)
                return f"img_{path.stem}_{len(calls)}"

            with (mock.patch.object(outgoing_images, "_UPLOAD_CACHE_MAX", 2),
                  mock.patch.object(outgoing_images, "upload_image", side_effect=fake_upload)):
                k_a = outgoing_images._upload_cached(a, "p")
                k_b = outgoing_images._upload_cached(b, "p")
                self.assertEqual(outgoing_images._upload_cached(a, "p"), k_a)  # Touch a -> MRU.
                k_c = outgoing_images._upload_cached(c, "p")
                self.assertEqual(len(calls), 3)
                # a and c still cached; b was evicted so it re-uploads.
                self.assertEqual(outgoing_images._upload_cached(a, "p"), k_a)
                self.assertEqual(outgoing_images._upload_cached(c, "p"), k_c)
                self.assertEqual(len(calls), 3)
                k_b2 = outgoing_images._upload_cached(b, "p")
                self.assertNotEqual(k_b2, k_b)
                self.assertEqual(len(calls), 4)

            # TTL expiry: hit just before 6h, miss and re-upload at/after 6h.
            outgoing_images.clear_upload_cache()
            calls.clear()
            clock = [1000.0]
            with (mock.patch.object(outgoing_images.time, "monotonic", side_effect=lambda: clock[0]),
                  mock.patch.object(outgoing_images, "upload_image", side_effect=fake_upload)):
                first = outgoing_images._upload_cached(a, "p")
                clock[0] = 1000.0 + outgoing_images._UPLOAD_CACHE_TTL - 1.0
                self.assertEqual(outgoing_images._upload_cached(a, "p"), first)
                self.assertEqual(len(calls), 1)
                clock[0] = 1000.0 + outgoing_images._UPLOAD_CACHE_TTL
                refreshed = outgoing_images._upload_cached(a, "p")
                self.assertNotEqual(refreshed, first)
                self.assertEqual(len(calls), 2)

            # Missing/unreadable path logs warning and falls back to upload_image without caching None.
            missing = root / "missing.png"
            with (self.assertLogs("covey.feishu.outgoing_images", level="WARNING") as logs,
                  mock.patch.object(outgoing_images, "upload_image", return_value=None) as up_mock):
                self.assertIsNone(outgoing_images._upload_cached(missing, "p"))
            self.assertEqual(up_mock.call_count, 1)
            self.assertTrue(any("outgoing image stat failed" in msg for msg in logs.output))
