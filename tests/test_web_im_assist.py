"""The chat area's read-only AI help (``im_assist``, docs/web.md 数据约定 v93, app/web/web_im_assist.py): the page's messages are
checked once, read by the 辅助模型 once as the owner's own call, and the summary or the reply draft rides the ack's data; nothing
of the chat is written down, logged or sent."""
from __future__ import annotations

import json
import time
from pathlib import Path
from unittest import mock

from covey.app import assist
from covey.app.butler.track_judge import Failed
from covey.app.web import web_im_assist
from covey.core import web_sync
from test_web_sync import WebCase

API = Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts"
SECRET = "只在聊天里出现的一句话"


def _envelope(text: str) -> str:
    return json.dumps({"type": "result", "result": text, "is_error": False})


def _payload(mode: str = "summary", **extra) -> dict:
    messages = [
        {"sender": "同事甲", "text": "今晚八点上线，大家确认一下", "at": 1797000000, "msg_id": "m1"},
        {"sender": "同事乙", "text": SECRET, "at": 1797000060, "msg_id": "m2"},
        {"sender": "我", "text": "我这边没问题", "at": 1797000120, "msg_id": "m3", "is_self": True},
    ]
    return {"mode": mode, "messages": messages, "chat_title": "发布群", "chat_kind": "group", **extra}


class RequestTest(WebCase):
    def test_the_payload_is_checked_once_as_the_pages_server_checks_it(self):
        req = web_im_assist.request(_payload("draft", reply_to_msg_id="m1", intent="委婉推到下周三"))
        self.assertEqual((req.mode, len(req.messages), req.reply_to_msg_id, req.intent), ("draft", 3, "m1", "委婉推到下周三"))
        self.assertIs(req.messages[2].is_self, True)
        bad = [
            ({**_payload(), "mode": "translate"}, "mode"),
            ({**_payload(), "messages": []}, "非空列表"),
            ({**_payload(), "messages": [{"sender": "a", "text": "b"}] * (web_im_assist.MESSAGES_MAX + 1)}, "最多"),
            ({**_payload(), "messages": [{"sender": "a", "text": "  "}]}, "text 不能为空"),
            ({**_payload(), "messages": [{"sender": "a", "text": "b", "avatar": "x"}]}, "只能有"),
            ({**_payload(), "messages": [{"sender": "a", "text": "长" * (web_im_assist.TEXT_MAX_CHARS + 1)}]}, "最多"),
            ({**_payload(), "messages": [{"sender": "a", "text": "b", "at": True}]}, "秒数"),
            ({**_payload(), "intent": "快点"}, "只在 draft 时用"),
            ({**_payload("draft"), "intent": "长" * (web_im_assist.INTENT_MAX_CHARS + 1)}, "最多"),
            ({**_payload(), "chat_kind": "channel"}, "chat_kind"),
            ({**_payload(), "topic_key": "x"}, "不认识"),
            ({**_payload(), "messages": [{"sender": "a" * 80, "text": "长" * 2000, "msg_id": str(i)} for i in range(40)]},
             "KB 上限"),
        ]
        for payload, words in bad:
            with self.subTest(words=words):
                with self.assertRaises(ValueError) as caught:
                    web_im_assist.request(payload)
                self.assertIn(words, str(caught.exception))

    def test_the_model_reads_the_newest_messages_that_fit_and_a_draft_names_the_one_to_answer(self):
        long = [{"sender": f"人{i}", "text": "a" * 1900, "at": 1797000000 + i} for i in range(30)]
        text, used, truncated = web_im_assist.prompt(web_im_assist.request({"mode": "summary", "messages": long}))
        self.assertTrue(truncated)
        self.assertLess(used, 30)
        self.assertLessEqual(len(text), web_im_assist.READ_MAX_CHARS + 200)
        self.assertIn("人29", text)  # The newest is always there.
        self.assertNotIn("人0]", text)
        self.assertIn(f"更早的 {30 - used} 条没有给出", text)

        draft, used, truncated = web_im_assist.prompt(web_im_assist.request(_payload("draft", intent="委婉推到下周三")))
        self.assertFalse(truncated)
        self.assertEqual(used, 3)
        tail = draft.split("要回的那条：", 1)[1]
        self.assertIn("同事乙", tail)  # Without reply_to_msg_id: the latest message someone else wrote.
        self.assertIn("使用者想这样回：委婉推到下周三", tail)
        self.assertIn("我] 我这边没问题", draft)
        aimed, _, _ = web_im_assist.prompt(web_im_assist.request(_payload("draft", reply_to_msg_id="m1")))
        self.assertIn("同事甲", aimed.split("要回的那条：", 1)[1])

    def test_a_draft_for_a_message_not_sent_along_says_so_and_never_answers_another(self):
        """The page named a message it could not send (recalled, without words, older than it had): the draft is refused
        in so many words, not written for the latest message instead; only a draft that names none goes to the latest."""
        with self.assertRaises(ValueError) as caught:
            web_im_assist.request(_payload("draft", reply_to_msg_id="m0"))
        self.assertEqual(str(caught.exception), web_im_assist.TARGET_MISSING)
        twice = _payload("draft", reply_to_msg_id="m1")
        twice["messages"] = [*twice["messages"], {**twice["messages"][0], "text": "同一条又来一次"}]
        with self.assertRaises(ValueError) as caught:
            web_im_assist.request(twice)
        self.assertIn("msg_id 有重复", str(caught.exception))
        long = [{"sender": f"人{i}", "text": "a" * 1900, "msg_id": f"m{i}"} for i in range(30)]
        oldest, _, truncated = web_im_assist.prompt(web_im_assist.request({"mode": "draft", "messages": long,
                                                                           "reply_to_msg_id": "m0"}))
        self.assertTrue(truncated)  # Cut from what the model reads as history, still the one it answers.
        self.assertIn("[人0]", oldest.split("要回的那条：", 1)[1])

    def test_the_feature_is_one_of_the_assists_own_and_asks_at_a_low_budget(self):
        self.assertEqual(assist.FEATURES[assist.IM_ASSIST].max_effort, "low")
        self.assertEqual(list(web_im_assist.MODES), _ts_array("IM_ASSIST_MODES"))
        self.assertEqual(list(web_im_assist.ERROR_CODES), _ts_array("IM_ASSIST_ERROR_CODES"))
        api = API.read_text(encoding="utf-8")
        for name, value in (("IM_ASSIST_MESSAGES_MAX", web_im_assist.MESSAGES_MAX),
                            ("IM_ASSIST_TEXT_MAX_CHARS", web_im_assist.TEXT_MAX_CHARS),
                            ("IM_ASSIST_INTENT_MAX_CHARS", web_im_assist.INTENT_MAX_CHARS)):
            self.assertIn(f"export const {name} = {value};", api)
        self.assertIn("export const IM_ASSIST_PAYLOAD_MAX_BYTES = 64 * 1024;", api)
        self.assertEqual(web_im_assist.PAYLOAD_MAX_BYTES, 64 * 1024)


def _ts_array(name: str) -> list[str]:
    import re

    found = re.search(rf"export const {name} = \[(.*?)\] as const;", API.read_text(encoding="utf-8"), re.S)
    assert found, name
    return re.findall(r"'([^']+)'", found.group(1))


class ImAssistOpTest(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda uid: True
        self.web.contract = web_sync.CONTRACT_VERSION
        self.web.writes_acks = True
        self.lines: list[str] = []
        self.runtime.log = self.lines.append
        self.seq = 0
        self.sync.inbox_once()

    def _run(self, payload: dict, **row) -> dict:
        self.seq += 1
        op = {"seq": self.seq, "op_id": f"assist-{self.seq}", "kind": "im_assist", "payload": payload, **row}
        before = len(self.web.acks)
        self.sync.do_op(op, time.time())
        self.assertGreater(len(self.web.acks), before)
        return self.web.acks[-1]

    def test_a_summary_rides_the_ack_and_nothing_of_the_chat_is_kept(self):
        asked = {}

        def ask(feature, system, data, **kwargs):
            asked.update(feature=feature, system=system, data=data, **kwargs)
            return _envelope("**要点**\n- 今晚八点上线")

        with mock.patch.object(assist, "ask", side_effect=ask):
            got = self._run(_payload())
        self.assertEqual(got["state"], "done", got)
        self.assertEqual(got["message"], "已写好摘要")
        data = got["data"]
        self.assertEqual((data["ok"], data["mode"], data["text"]), (True, "summary", "**要点**\n- 今晚八点上线"))
        self.assertIsInstance(data["ms"], int)
        self.assertNotIn("truncated", data)
        self.assertEqual(asked["feature"], assist.IM_ASSIST)
        self.assertIs(asked["manual"], True)  # The owner's own click.
        self.assertEqual(asked["system"], web_im_assist.SUMMARY_SYSTEM)
        self.assertIn(SECRET, asked["data"])
        self.assertIn("群聊：发布群", asked["data"])
        # The chat's words are in no log line and in no file of the state directory.
        self.assertFalse([line for line in self.lines if SECRET in line])
        self.assertTrue([line for line in self.lines if line.startswith("im assist mode=summary messages=3")])
        for path in Path(self.state).rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET, path.read_text(encoding="utf-8", errors="replace"), path)
        self.assertEqual(self.sync.lane_of({"kind": "im_assist"}), "im-assist")
        self.assertTrue(self.sync.is_memory_only_ledger_op({"kind": "im_assist"}))

    def test_a_draft_and_the_ways_it_does_not_come(self):
        with mock.patch.object(assist, "ask", return_value=_envelope("好的，我这边下周三再跟进可以吗？")) as ask:
            got = self._run(_payload("draft", intent="委婉推到下周三"))
        self.assertEqual(got["message"], "已拟好回复草稿")
        self.assertEqual(got["data"]["text"], "好的，我这边下周三再跟进可以吗？")
        self.assertEqual(ask.call_args.args[1], web_im_assist.DRAFT_SYSTEM)

        def failing(reason, via="claude"):
            exc = Failed(reason)
            exc.via, exc.model = via, ""
            return exc

        for reason, code in (("none", "off"), ("no_backend", "off"), ("timeout", "failed"), ("policy_refusal", "failed")):
            with self.subTest(reason=reason):
                with mock.patch.object(assist, "ask", side_effect=failing(reason)):
                    got = self._run(_payload())
                self.assertEqual(got["state"], "done", got)
                self.assertEqual(got["data"]["ok"], False)
                self.assertEqual(got["data"]["error_code"], code)
                self.assertEqual(got["message"], got["data"]["error_text"])
        with mock.patch.object(assist, "ask", return_value=_envelope("   ")):
            empty = self._run(_payload())
        self.assertEqual(empty["data"]["error_code"], "failed")
        with mock.patch.object(assist, "ask", return_value=_envelope("长" * (web_im_assist.ANSWER_MAX_CHARS + 50))):
            long = self._run(_payload())
        self.assertEqual(len(long["data"]["text"]), web_im_assist.ANSWER_MAX_CHARS)
        self.assertTrue(long["data"]["text"].endswith("…"))

    def test_a_payload_that_does_not_hold_or_a_topic_fails_before_any_model_is_asked(self):
        with mock.patch.object(assist, "ask") as ask:
            bad = self._run({"mode": "summary", "messages": []})
            aimed = self._run(_payload(), topic_key="a" * 32)
            missing = self._run(_payload("draft", reply_to_msg_id="m0"))
        ask.assert_not_called()
        self.assertEqual(bad["state"], "failed")
        self.assertIn("非空列表", bad["message"])
        self.assertEqual((missing["state"], missing["message"]), ("failed", web_im_assist.TARGET_MISSING))
        self.assertEqual(aimed["state"], "failed")
        self.runtime.access.is_owner = lambda uid: False
        with mock.patch.object(assist, "ask") as ask:
            stranger = self._run(_payload())
        ask.assert_not_called()
        self.assertEqual(stranger["state"], "failed")


if __name__ == "__main__":
    import unittest

    unittest.main()
