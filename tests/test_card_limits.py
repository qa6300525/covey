"""G3 (WAVE12 C11, W2-D 包 C): every card write is checked before it goes (core/card_limits.py ``check``, feishu/messenger.py
``refused``), a card over what Feishu takes is never sent and fails as Feishu would have answered, a card that could not be
updated says so under itself once (``patch_or_tell``), and the cards themselves keep within the limits at their largest."""
from __future__ import annotations

import json
import lzma
import unittest
from unittest import mock

from support import REPO

from covey.cards import project_proposal as tidy_cards
from covey.core import card_limits
from covey.feishu import messenger as messenger_module, transport
from covey.feishu.messenger import Messenger, Voice
from covey.feishu.transport import NOT_SENT, SENT, UNCERTAIN, Failure

VOICE = Voice("t", "COVEY_TEST")
GOLDEN = REPO / "tests" / "golden" / "cards.json.xz"


def card_of(nodes, text="x"):
    """A card of exactly ``nodes`` tagged nodes (each a markdown element)."""
    return {"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": text} for _ in range(nodes)]}}


def card_of_bytes(size):
    """A card of one markdown element whose JSON is exactly ``size`` bytes."""
    built = card_of(1, "")
    built["body"]["elements"][0]["content"] = "a" * (size - card_limits.json_size(built))
    assert card_limits.json_size(built) == size
    return built


class CheckTest(unittest.TestCase):
    def test_the_hard_limits_are_feishus_and_only_a_card_message_is_bounded_by_its_bytes(self):
        self.assertIsNone(card_limits.check(card_of(200)))
        over = card_limits.check(card_of(201))
        self.assertEqual((over.code, over.nodes, over.limit), (card_limits.NODES_OVER, 201, 200))
        self.assertIsNone(card_limits.check(card_of_bytes(30_000), message=True))
        over = card_limits.check(card_of_bytes(30_001), message=True)
        self.assertEqual((over.code, over.bytes, over.limit), (card_limits.SIZE_OVER, 30_001, 30_000))
        # A CardKit card is refused by the size it renders at, not by its bytes (a task card's body is up to 28,000
        # characters): its bytes are never refused here.
        self.assertIsNone(card_limits.check(card_of_bytes(90_000)))
        self.assertEqual(card_limits.check(card_of(196), nodes=card_limits.TARGET_NODES).code, card_limits.NODES_OVER)
        self.assertIsNone(card_limits.check(object()))  # Nothing it can measure: never raises, goes as before.

    def test_the_targets_are_only_named(self):
        self.assertEqual(card_limits.over_target(card_of(195)), "")
        self.assertEqual(card_limits.over_target(card_of(196)), "nodes=196")
        self.assertEqual(card_limits.over_target(card_of_bytes(29_001), message=True), "bytes=29001")
        self.assertEqual(card_limits.over_target(card_of_bytes(29_001)), "")
        heavy = card_of(150, "1\n" * 20)
        self.assertGreater(card_limits.card_cost(heavy), card_limits.CARD_COST_BUDGET)
        self.assertTrue(card_limits.over_target(heavy).startswith("cost="))
        self.assertEqual(card_limits.over_target(heavy, cost=False), "")

    def test_the_cards_modules_name_the_same_measure(self):
        from covey.cards import card_cost, elements, pages, question_cards
        from covey.core import ui_samples
        self.assertIs(elements.element_count, card_limits.element_count)
        self.assertIs(elements.json_size, card_limits.json_size)
        self.assertEqual((elements.CARD_NODES, elements.CARD_BYTES), (200, 30_000))
        self.assertIs(card_cost.card_cost, card_limits.card_cost)
        self.assertIs(card_cost.text_cost, card_limits.text_cost)
        self.assertEqual((card_cost.CARD_COST_BUDGET, card_cost.CARD_TOO_BIG), (300_000, "200860"))
        self.assertIs(pages.sent_size, card_limits.sent_size)
        self.assertEqual((question_cards.CARD_NODES, question_cards.CARD_BYTES), (195, 29_000))
        self.assertEqual(ui_samples.nodes(card_of(7)), 7)


class SamplesWithinTest(unittest.TestCase):
    """The cards at their largest keep within Feishu's limits: every sample tests/test_card_golden.py draws (the crowded
    board, the full digests, the task card over its budget among them) and the 整理专项 card of a 整理 that did a few
    hundred things."""

    def test_every_golden_card_passes_the_check_and_keeps_to_the_node_target(self):
        cards = json.loads(lzma.open(GOLDEN).read())
        self.assertGreater(len(cards), 400)
        for name, built in cards.items():
            with self.subTest(name):
                self.assertIsNone(card_limits.check(built))
                self.assertLessEqual(card_limits.element_count(built), card_limits.TARGET_NODES)
                if name.startswith(("trace.", "task.")):  # Task cards are CardKit's: bounded by their rendered size.
                    self.assertLessEqual(card_limits.card_cost(built), card_limits.CARD_COST_BUDGET)
                else:
                    self.assertIsNone(card_limits.check(built, message=True, size=card_limits.TARGET_BYTES))

    def test_a_tidy_card_of_two_hundred_of_everything_keeps_within_the_targets(self):
        many = 200
        view = {"run": "r", "state": "done", "scope": "Covey",
                "did": [f"把 T{n}「一个名字不短的话题标题第 {n} 号」归进专项「某个专项」" for n in range(many)],
                "proposed": [f"新专项名字第 {n} 号" for n in range(many)],
                "pending": [f"还在等你定的专项第 {n} 号" for n in range(many)],
                "skipped": [f"T{n} 跳过了：它还在跑，下次整理再看" for n in range(many)],
                "rows": [{"proposal": f"p{n}", "line": f"把 T{n} 移出专项「某个专项」", "state": "open"} for n in range(many)]}
        built = tidy_cards.tidy_card(view)
        self.assertIsNone(card_limits.check(built, message=True))
        self.assertIsNone(card_limits.check(built, message=True, nodes=card_limits.TARGET_NODES,
                                            size=card_limits.TARGET_BYTES))
        text = json.dumps(built, ensure_ascii=False)
        self.assertIn(f"另有 {many - tidy_cards.DID_LINES} 条没列出", text)
        self.assertIn(f"另有 {many - tidy_cards.SKIPPED_LINES} 条没列出", text)
        self.assertIn(f" 等 {many} 个", text)
        self.assertIn("新专项的提议（200 个）", text)
        self.assertIn("还在等你定（200 个）", text)
        one = "超" * (tidy_cards.LINE_CHARS + 50)
        line = json.dumps(tidy_cards.tidy_card({"run": "r", "state": "done", "did": [one]}), ensure_ascii=False)
        self.assertNotIn(one, line)
        self.assertIn("超" * (tidy_cards.LINE_CHARS - 1) + "…", line)

    def test_a_small_tidy_card_is_drawn_as_before(self):
        view = {"run": "r", "state": "done", "did": ["把 T1 归进「A」", "把 T2 归进「A」"], "proposed": ["B"],
                "pending": ["C"], "skipped": ["T3 跳过了"]}
        text = json.dumps(tidy_cards.tidy_card(view), ensure_ascii=False)
        self.assertNotIn("另有", text)
        self.assertNotIn(" 等 ", text)
        for words in ("· 把 T1 归进「A」", "「B」", "「C」", "T3 跳过了"):
            self.assertIn(words, text)


def walk(value):
    """Every dict in ``value`` at any depth."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def within_targets(built) -> bool:
    return card_limits.check(built, message=True, nodes=card_limits.TARGET_NODES, size=card_limits.TARGET_BYTES) is None


def text_of(built) -> str:
    return json.dumps(built, ensure_ascii=False)


class FittedAtTheirLargestTest(unittest.TestCase):
    """Cards that drew every row they were given (a review of the cards with real builders and extreme data, 2026-12-03):
    now each draws what fits under the targets and counts the rest."""

    def test_a_proposal_of_many_topics_keeps_within_the_targets_and_counts_the_rest(self):
        long = "看板改成彩色块字号再大一点并且把等你的问题放到最上面" * 3
        for n in (40, 150):
            rows = [{"label": f"T{1000 + i}", "title": f"话题{i}" + long[:20], "link": "https://example.invalid/t",
                     "essence": long, "now": long, "days": 7.2, "turns": 93} for i in range(n)]
            choices = [{"topic": f"{i:064x}", "label": f"T{1000 + i}", "title": f"话题{i}", "chosen": True} for i in range(20)]
            built = tidy_cards.proposal_card({"proposal": "0" * 16, "rows": rows, "choices": choices, "name": "专项",
                                              "goal": long, "why": long, "first": True, "state": "open"})
            with self.subTest(topics=n):
                self.assertTrue(within_targets(built))  # 40 were 31,966 bytes, 150 were 474 nodes.
                self.assertIn(f"这 {n} 个话题像是一件事", text_of(built))
                self.assertIn("个话题", text_of(built))
                self.assertIn("还有", text_of(built))
        few = [{"label": "T1", "title": "一", "link": "", "essence": "在做的事", "now": "现在", "days": 2, "turns": 3}]
        self.assertNotIn("proposal_more", text_of(tidy_cards.proposal_card({"proposal": "0" * 16, "rows": few, "name": "专项",
                                                                             "state": "open"})))

    def test_a_tidy_card_of_suggestions_with_many_topics_keeps_within_the_targets(self):
        rows = [{"proposal": f"{i:016x}", "state": "open", "line": "x",
                 "item": {"kind": "join", "name": f"专项{i}", "project": f"项目{i}", "why": "原因" * 20, "goal": "目标" * 20,
                          "topics": [{"label": f"T{2000 + i * 100 + j}", "title": "话题标题" * 5, "link": "https://example.invalid/t"}
                                     for j in range(30)]}} for i in range(5)]
        built = tidy_cards.tidy_card({"run": "r", "state": "done", "rows": rows, "left": 7})
        self.assertTrue(within_targets(built))  # 36,204 bytes before.
        self.assertIn("还有 27 个话题", text_of(built))
        self.assertIn("另有 7 条建议没列出，下次整理再提", text_of(built))  # More than CARD_ROWS: said, not dropped silently.
        self.assertNotIn("条建议没列出", text_of(tidy_cards.tidy_card({"run": "r", "state": "done", "rows": rows[:1]})))

    def test_board_rows_cut_their_titles_and_name_ten_of_the_rest(self):
        from covey.cards.board import blocks
        rows = [{"topic": f"t{i}", "label": f"T{i}", "title": "超长无空格的标题" * 30, "line": "", "url": ""} for i in range(40)]
        drawn = text_of(blocks("running", rows))
        self.assertNotIn("超长无空格的标题" * 5, drawn)  # Cut to 30 characters, as 手上的事 cuts it.
        self.assertIn("另有 32 个：T8、T9、T10、T11、T12、T13、T14、T15、T16、T17等", drawn)
        self.assertNotIn("T18", drawn)

    def test_the_model_row_is_fitted_to_the_targets(self):
        from covey.cards.launch_config import fitted
        sizes = []

        def draw(limit):
            sizes.append(limit)
            return card_of_bytes(card_limits.TARGET_BYTES + 500 if limit is None or limit > 3 else card_limits.TARGET_BYTES)
        self.assertTrue(within_targets(fitted(draw, 10)))
        self.assertEqual(sizes[-1], 3)

    def test_a_projects_member_rows_with_ids_that_begin_alike_keep_ids_of_their_own(self):
        from covey.cards import project_card as view
        ids = {f"pt_{view.short(topic)}_r" for topic in ("abcdef" + "1" * 58, "abcdef" + "2" * 58, "abcdef" + "3" * 58)}
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(len(one) <= 20 for one in ids))

    def test_missing_fields_draw_no_none_and_raise_nothing(self):
        from types import SimpleNamespace
        from covey.cards.question_cards import question_card
        from covey.cards.relay_card import DONE, STOPPED, relay_card
        from covey.cards.status_card import status_card
        from covey.cards.streaming import task_head
        record = {"token": "t" * 16, "status": "pending", "topic_id": "a" * 64, "chat_id": "chat", "job_id": 1, "blocking": True,
                  "questions": [{"id": "q", "header": None, "question": None, "options": [{"label": None}, {"label": "好"}]}]}
        for built in (question_card(record, "", ""), status_card(None, None, None, None),
                      relay_card(None, DONE, text="")[0], relay_card(None, STOPPED, reason="")[0],
                      task_head(SimpleNamespace(topic_label=None, job_id=None), None, None)):
            drawn = text_of(built)
            self.assertNotIn("None", drawn)
            self.assertNotIn("****", drawn)

    def test_options_cut_say_so_and_the_brief_list_letters_them(self):
        from covey.cards.question_cards import brief_questions, question_element
        long = "选项很长" * 40
        record = {"token": "t" * 16, "status": "pending", "topic_id": "a" * 64, "chat_id": "chat", "job_id": 1, "blocking": True,
                  "questions": [{"id": f"q{i}", "question": "怎么跑？", "options": [{"label": long}, {"label": "B 方案"}]}
                                for i in range(2)]}
        listed = text_of(brief_questions(record))
        self.assertIn("A：" + long[:39] + "…", listed)  # “1 选 A” (BRIEF_HOW) names a letter the list shows.
        self.assertIn("B：B 方案", listed)
        dropdown = [o["text"]["content"] for e in question_element(record)["elements"] for o in e.get("options") or ()]
        self.assertIn(long[:99] + "…", dropdown)

    def test_one_main_button_a_group_row_and_a_summary_on_every_card(self):
        from covey.cards import proxy_panel
        members = [{"key": f"k{i}", "paused": i == 0, "source": {"chat_id": "oc_group", "name": "群"}} for i in range(3)]
        drawn = proxy_panel.source_row(proxy_panel.Controls("t", 1, False), members, {})
        styles = [e["type"] for e in walk(drawn) if e.get("tag") == "button" and e["text"]["content"] != "逐个管理"]
        self.assertEqual([style for style in styles if style.startswith("primary")], ["primary_text"])  # 同步成员 alone.
        from covey.cards.held_note import feedback_chooser
        from covey.cards.streaming import build_stream_card
        from support.cards import stream_runtime
        self.assertEqual(feedback_chooser("a" * 64, "t", [{"token": "q", "questions": [{"question": "哪种？"}]}])
                         ["config"]["summary"]["content"], "选一组问题反馈")
        self.assertTrue(build_stream_card("直接回答", "任务", stream_runtime())["config"]["summary"]["content"])


class _Lark:
    """Feishu, as the Messenger reaches it: every call kept; ``answer`` what it answers, ``failure`` the failure it leaves."""

    def __init__(self):
        self.calls, self.sent, self.answer, self.failure = [], [], {}, None

    def call(self, argv, **kwargs):
        self.calls.append(argv)
        transport.set_failure(self.failure)
        return self.answer

    def cardkit(self, profile, method, path, data, **kwargs):
        self.calls.append((method, path))
        transport.set_failure(self.failure)
        return self.answer

    def send(self, **kwargs):
        self.sent.append(kwargs)
        return True


class _MessengerCase(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.messenger = Messenger(self.logs.append)
        self.lark = _Lark()
        transport.set_failure(None)
        self.addCleanup(transport.set_failure, None)
        for target, value in (("covey.feishu.messenger.call", self.lark.call),
                              ("covey.feishu.messenger.send_message_with_fallback", self.lark.send),
                              ("covey.feishu.cardkit.cardkit_api", self.lark.cardkit)):
            patcher = mock.patch(target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def writes(self, built):
        """Each card write of ``built``, as (step, what came back)."""
        m = self.messenger
        return {"patch": m.patch_card("p", "om_1", built), "create": m.create_card("p", built),
                "put": m.put_card("p", "c1", built, sequence=2, key="k"),
                "write": m.write_card("p", "POST", "c1", "elements", {"elements": built["body"]["elements"]},
                                      sequence=3, key="k")}


class MessengerCheckTest(_MessengerCase):
    def test_a_card_of_201_nodes_is_never_sent_and_fails_as_feishu_would_answer(self):
        for step, came in self.writes(card_of(201)).items():
            with self.subTest(step):
                self.assertFalse(came)
        self.assertEqual(self.lark.calls, [])
        failure = transport.last_failure()
        self.assertEqual((failure.code, failure.category, failure.ambiguous), ("300305", "api_rejected", False))
        self.assertEqual(transport.reason(failure), "卡片超过飞书一张卡 200 个组件的上限（300305）")
        self.assertEqual(sum("card refused before sending" in line for line in self.logs), 4)
        self.messenger.patch_card("p", "om_1", card_of(201))
        self.assertEqual(self.messenger.last_outcome(), NOT_SENT)

    def test_a_card_message_of_30001_bytes_is_never_sent_a_cardkit_card_of_it_goes(self):
        self.assertFalse(self.messenger.patch_card("p", "om_1", card_of_bytes(30_001)))
        self.assertEqual(self.lark.calls, [])
        self.assertEqual(transport.last_failure().code, "200860")
        self.assertEqual(self.messenger.last_outcome(), NOT_SENT)
        self.assertEqual(self.messenger.put_card("p", "c1", card_of_bytes(30_001), sequence=2, key="k"), {})
        self.assertEqual(self.lark.calls, [("PUT", "/open-apis/cardkit/v1/cards/c1")])

    def test_cards_at_the_limits_go_and_one_over_a_target_is_logged_once_a_minute(self):
        came = self.writes(card_of(200))
        self.assertTrue(came["patch"])
        self.assertEqual([came[step] for step in ("create", "put", "write")], [{}, {}, {}])
        self.assertEqual(len(self.lark.calls), 4)
        self.assertTrue(self.messenger.patch_card("p", "om_1", card_of_bytes(30_000)))
        self.assertEqual(self.messenger.last_outcome(), SENT)
        near = [line for line in self.logs if "card over its target" in line]
        self.assertEqual(near, ["card over its target step=patch nodes=200", "card over its target step=create nodes=200",
                                "card over its target step=put nodes=200", "card over its target step=write nodes=200"])
        self.messenger.patch_card("p", "om_1", card_of(199))
        self.assertEqual(len([line for line in self.logs if "card over its target" in line]), 4)

    def test_a_card_that_cannot_be_measured_goes_as_before(self):
        with mock.patch.object(card_limits, "element_count", side_effect=RecursionError):
            self.assertTrue(self.messenger.patch_card("p", "om_1", card_of(300)))
        self.assertEqual(len(self.lark.calls), 1)

    def test_send_message_refuses_an_over_limit_card_and_falls_back_to_markdown(self):
        for bad in (card_of(201), card_of_bytes(30_001)):
            self.lark.sent.clear()
            self.assertTrue(self.messenger.send_message("p", "oc_1", "降级正文", "k1", voice=VOICE, card=bad))
            self.assertEqual(len(self.lark.sent), 1)
            self.assertIsNone(self.lark.sent[0]["card"])
            self.assertEqual(self.lark.sent[0]["text"], "降级正文")
        self.lark.sent.clear()
        ok = card_of(10)
        self.assertTrue(self.messenger.send_message("p", "oc_1", "正文", "k2", voice=VOICE, card=ok))
        self.assertEqual(self.lark.sent[0]["card"], ok)

    def test_expired_card_code_230031_explains_the_14_day_limit_and_points_to_web(self):
        failure = Failure("api_rejected", code="230031", detail="message expired")
        self.assertEqual(transport.reason(failure), "卡片已超过 14 天无法更新（230031）")
        msg = messenger_module.not_updated_text("卡片", failure, NOT_SENT)
        self.assertIn("卡片已超过 14 天无法更新（230031）", msg)
        self.assertIn("请前往网页工作台查看或重新打开新卡操作", msg)
        self.assertNotIn("稍后再点一次", msg)
        self.assertNotIn("⚠", msg)

    def test_publish_card_cardkit_230031_tells_expired_without_retry_hint(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from covey.core.state import write_json

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key = VOICE.safe_key("om_old")
            write_json(state / "browse-cards" / (key + ".json"),
                       {"card_id": "c_old", "topic_id": "t" * 32, "chat_id": "oc_1", "sequence": 1})
            ctx = SimpleNamespace(state_dir=state, topic_id="t" * 32, profile="p", reply_to_message_id="")
            self.lark.answer, self.lark.failure = None, Failure("api_rejected", code="230031", detail="expired")
            with self.assertRaisesRegex(ValueError, "超过 14 天无法更新") as caught:
                self.messenger.publish_card(ctx, "oc_1", "ev1", card_of(2), source_message="om_old",
                                            voice=VOICE, update_only=True)
            self.assertNotIn("稍后重试", str(caught.exception))
            self.assertEqual(len(self.lark.sent), 1)
            self.assertIn("请前往网页工作台查看或重新打开新卡操作", self.lark.sent[0]["text"])
            self.assertNotIn("稍后再点一次", self.lark.sent[0]["text"])
            # update_only=False also stops instead of creating a duplicate card, and does not repeat the notice.
            self.assertFalse(self.messenger.publish_card(ctx, "oc_1", "ev2", card_of(2), source_message="om_old",
                                                         voice=VOICE, update_only=False))
            self.assertEqual(len(self.lark.sent), 1)

    def test_record_cards_update_record_panel_230031_tells_expired_without_retry_hint(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from covey.app.turns.record_cards import RecordCards
        from covey.core.jobs import upsert_job_record

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            record = upsert_job_record(state, "k_old", job_id=9, topic_id="t" * 32, chat_id="oc_1",
                                       card_id="c_old", card_message_id="om_old", card_sequence=1)
            cards_holder = SimpleNamespace(
                messenger=self.messenger, voice=VOICE,
                runtime=SimpleNamespace(jobs=SimpleNamespace(topic_jobs=lambda *_: [])),
            )
            rc = RecordCards(cards_holder)
            ctx = SimpleNamespace(state_dir=state, topic_id="t" * 32, profile="p")
            panel = {"tag": "markdown", "element_id": "process_panel", "content": "第 2 页"}
            self.lark.answer, self.lark.failure = None, Failure("api_rejected", code="230031", detail="expired")
            with self.assertRaisesRegex(ValueError, "卡片已超过 14 天无法更新（230031）") as caught:
                rc.update_record_panel(ctx, "oc_1", "click1", {"message_id": "om_old"}, record, panel)
            self.assertNotIn("重试", str(caught.exception))
            self.assertIn("网页工作台", str(caught.exception))
            self.assertEqual(self.messenger.last_outcome(), NOT_SENT)
            self.assertEqual(len(self.lark.sent), 1)
            self.assertIn("卡片已超过 14 天无法更新（230031）", self.lark.sent[0]["text"])
            self.assertNotIn("稍后再点一次", self.lark.sent[0]["text"])

            # Other errors keep the normal retry prompt.
            self.lark.answer, self.lark.failure = None, Failure("network_timeout", True, True)
            with self.assertRaisesRegex(ValueError, "翻页更新失败，请在原卡片重试"):
                rc.update_record_panel(ctx, "oc_1", "click2", {"message_id": "om_old"}, record, panel)


class PatchOrTellTest(_MessengerCase):
    def test_a_card_that_did_not_take_says_so_under_itself_once(self):
        self.lark.answer, self.lark.failure = None, Failure("api_rejected", code="230099", detail="card message too old")
        self.assertFalse(self.messenger.patch_or_tell("p", "om_card", card_of(3), voice=VOICE, chat_id="oc_1",
                                                      what="「整理专项」卡"))
        self.assertEqual(len(self.lark.sent), 1)
        line = self.lark.sent[0]
        self.assertEqual((line["reply_to_message_id"], line["chat_id"]), ("om_card", "oc_1"))
        self.assertEqual(line["idempotency_key"], VOICE.safe_key(VOICE.key("card-not-updated", "om_card")))
        self.assertEqual(line["text"], "这张「整理专项」卡没更新：飞书拒绝（230099：card message too old）。"
                                       "卡上的状态可能是旧的，稍后再点一次或直接在话题里说。")
        self.assertEqual(self.messenger.last_outcome(), NOT_SENT)  # The card's, not the line's.
        self.assertEqual(transport.last_failure().code, "230099")
        self.assertFalse(self.messenger.patch_or_tell("p", "om_card", card_of(3), voice=VOICE, what="「整理专项」卡"))
        self.assertEqual(len(self.lark.sent), 1)  # The same card: said once.
        self.assertFalse(self.messenger.patch_or_tell("p", "om_other", card_of(3), voice=VOICE))
        self.assertEqual(len(self.lark.sent), 2)
        self.assertTrue(any("card not updated what=「整理专项」卡 outcome=not_sent" in line for line in self.logs))

    def test_one_over_the_limit_and_one_that_may_have_taken_say_why(self):
        self.messenger.patch_or_tell("p", "om_big", card_of(201), voice=VOICE, where="到网页工作台看")
        self.assertEqual(self.lark.sent[0]["text"],
                         "这张卡片没更新：卡片超过飞书一张卡 200 个组件的上限（300305）。到网页工作台看。")
        self.assertEqual(self.lark.calls, [])  # The card itself never went.
        self.lark.answer, self.lark.failure = None, Failure("network_timeout", True, True)
        self.messenger.patch_or_tell("p", "om_slow", card_of(3), voice=VOICE)
        self.assertEqual(self.lark.sent[1]["text"],
                         "这张卡片可能没更新：飞书超时没有回应。卡上的状态可能是旧的，稍后再点一次或直接在话题里说。")
        self.assertEqual(self.messenger.last_outcome(), UNCERTAIN)

    def test_a_card_that_took_or_no_voice_says_nothing_and_the_line_never_recurses(self):
        self.assertTrue(self.messenger.patch_or_tell("p", "om_ok", card_of(3), voice=VOICE))
        self.lark.answer = None
        self.assertFalse(self.messenger.patch_or_tell("p", "om_quiet", card_of(3), voice=None))
        self.assertEqual(self.lark.sent, [])
        self.assertTrue(any("card not updated" in line for line in self.logs))

        def again(**kwargs):  # The line's own send asking for another card update: no second line, no loop.
            self.lark.sent.append(kwargs)
            self.messenger.patch_or_tell("p", "om_inner", card_of(3), voice=VOICE)
            raise OSError("the line did not go")

        with mock.patch.object(messenger_module, "send_message_with_fallback", side_effect=again):
            self.assertFalse(self.messenger.patch_or_tell("p", "om_outer", card_of(3), voice=VOICE))
        self.assertEqual([sent["reply_to_message_id"] for sent in self.lark.sent], ["om_outer"])
        self.assertTrue(any("card not updated line not sent (OSError)" in line for line in self.logs))
        self.assertFalse(self.messenger.patch_or_tell("p", "om_outer", card_of(3), voice=VOICE))
        self.assertEqual(len(self.lark.sent), 1)


if __name__ == "__main__":
    unittest.main()
