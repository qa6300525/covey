"""The 首次导入 card at the Bridge (app/panels/first_import.py, cards/first_import.py): the thread a new deployment starts with, the
card sent once the import is done, and its clicks: 先不导, 全部导入 (one judge, 知识条目, 规矩 in 待审核, a project handed to the
butler as the owner's message), 接着做 and 撤销已导入的, each the owner's, once, on the card sent."""
from __future__ import annotations

import json
import os
from unittest import mock

from support.world import UnifiedCase
from covey.app.panels import first_import as feature
from covey.app.card_actions import ACTIONS, BOT_ONLY
from covey.cards import first_import as cards
from covey.core import butler, knowledge, memory_review, welcome
from covey.core import first_import as imports
from covey.core.state import write_json

CHAT = "oc_dm"
BATCH = "imp-20261130-170000"
UNFINISHED = [{"repo": "web-app", "path": "/abs/web-app", "cwd": "/abs/web-app", "branch": "fix-login", "session": "s1",
               "file": "/abs/s1.jsonl", "src": "claude", "first": "修登录页", "last": "回调地址再查一下", "turns": 3,
               "when": "2026-11-29T10:00:00Z", "why": ["asked"]},
              {"repo": "lib", "path": "/abs/lib", "cwd": "/abs/lib", "branch": "main", "session": "s2", "file": "/abs/s2.jsonl",
               "src": "codex", "first": "看日志", "last": "好了吗", "turns": 2, "when": "2026-11-28T10:00:00Z", "why": ["asked"]}]
PROJECTS = [{"repo": "pipeline", "path": "/abs/pipeline", "branch": "cache", "days": 5, "turns": 30, "sessions": 3,
             "first": "加缓存", "last": "过期时间"}]
RULES = [{"text": "以后提交前先跑单测", "sessions": 2, "repo": ""}]


def envelope(value) -> str:
    return json.dumps({"type": "result", "result": json.dumps(value, ensure_ascii=False)})


def answers(name, system, data, **kwargs):
    if system == feature.JUDGE_SYSTEM:
        return envelope({"unfinished": [{"i": 0, "open": True, "summary": "登录页跳转改了一半，还差回调地址"},
                                        {"i": 1, "open": False}], "projects": [{"i": 0, "goal": "给数据管道加缓存"}]})
    if system == feature.KNOWLEDGE_SYSTEM:
        return envelope({"entries": [{"kind": "practice", "text": "测试用 pytest -q"}]})
    return envelope({"rules": [{"text": "提交前先跑单测", "repo": ""}]})


class CardCase(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {butler.ENV: "0"}))  # No butler: a message opens a topic.
        messenger = self.app.messenger
        messenger.create_card = mock.Mock(return_value={"code": 0, "data": {"card_id": "card_i"}})
        messenger.send_card = mock.Mock(return_value=("om_import", False))
        messenger.send_card_to_user = mock.Mock(return_value=("om_import", CHAT))
        messenger.send_text = mock.Mock(side_effect=lambda profile, chat, text, key: f"om_t{len(messenger.send_text.mock_calls)}")
        messenger.put_card = mock.Mock(return_value={"code": 0})
        self.feature = self.app.first_import
        self.state = self.ctx.state_dir
        imports.folder(self.state).mkdir(parents=True, exist_ok=True)
        write_json(imports.folder(self.state) / f"{BATCH}.json",
                   {"version": 1, "batch": BATCH, "state": imports.DONE, "days": 90, "retention": {"days": 30},
                    "repos": [{"name": "web-app", "path": "/abs/web-app"}, {"name": "lib", "path": "/abs/lib"}],
                    "history": {"sessions": 4, "turns": 9}})
        self.enterContext(mock.patch.object(feature.FirstImport, "candidates",
                                            lambda _self, ctx: {"unfinished": UNFINISHED, "projects": PROJECTS,
                                                                "rules": RULES}))
        self.enterContext(mock.patch.object(feature.FirstImport, "spawn", lambda _self, work, ctx: work(ctx)))
        self.enterContext(mock.patch.object(feature.import_candidates, "repo_excerpts",
                                            lambda state, path, now=None: {"commands": [("pytest -q", 4)], "finals": []}))
        self.enterContext(mock.patch.object(feature.import_candidates, "last_answer", lambda state, session: "改了一半"))

    def sent(self):
        self.assertEqual(self.feature.send(self.ctx, imports.latest(self.state)), feature.SENT)

    def click(self, kind, event_id="ev1", message="om_import", operator="owner", **extra):
        self.app.handle_card_action_event({"event_id": event_id, "operator_id": operator, "chat_id": CHAT,
                                           "message_id": message, "action_value": {"kind": kind, "batch": BATCH, **extra}},
                                          self.ctx)
        return [line.split("outcome=")[1].split()[0] for line in self.logs if line.startswith("card action ")][-1]

    def record(self):
        return imports.read_card(self.state)

    def drawn_text(self):
        return json.dumps(self.app.messenger.put_card.call_args.args[2], ensure_ascii=False)


class FirstImportCardTest(CardCase):
    def test_a_new_deployment_has_the_thread_until_the_card_is_sent(self):
        welcome.settle(self.state)
        self.assertEqual([name for name, _ in self.feature.threads()], ["first_import"])
        self.sent()
        record = self.record()
        self.assertEqual((record["state"], record["message_id"], record["chat_id"], record["decision"]),
                         (feature.SENT, "om_import", CHAT, cards.PENDING))
        self.assertEqual(record["view"]["repos"], ["web-app", "lib"])
        self.assertEqual(record["view"]["calls"], 1 + 2 + 1)
        card = json.dumps(self.app.messenger.create_card.call_args.args[1], ensure_ascii=False)
        for words in ("全部导入", "先不导", "撤销已导入的", "回调地址再查一下", "加缓存"):
            self.assertIn(words, card)
        self.assertEqual(self.feature.threads(), ())  # Sent: no thread at the next start.
        key = self.app.messenger.send_card_to_user.call_args.args[3]
        self.assertIn("card_i", key)  # The card in the key: sent again after the record is lost, it meets no old key.
        imports.card_path(self.state).unlink()
        self.app.messenger.create_card.return_value = {"code": 0, "data": {"card_id": "card_j"}}
        self.sent()
        self.assertNotEqual(self.app.messenger.send_card_to_user.call_args.args[3], key)

    def test_the_buttons_are_listed_and_two_start_work(self):
        self.assertTrue(cards.KINDS <= set(ACTIONS))
        self.assertEqual({kind for kind in cards.KINDS if kind in BOT_ONLY}, {cards.ALL, cards.RESUME})

    def test_skip_keeps_what_was_taken_and_takes_nothing_more(self):
        self.sent()
        self.assertEqual(self.click(cards.SKIP), "first_import_skip")
        self.assertEqual(self.record()["decision"], cards.SKIPPED)
        self.assertEqual(self.app.messenger.put_card.call_args.kwargs["sequence"], 1)
        drawn = self.drawn_text()
        self.assertIn(cards.ALL, drawn)  # 先不导 is not for ever: 全部导入 and 撤销 stay on the card.
        self.assertIn(cards.UNDO, drawn)
        self.assertNotIn(cards.SKIP, drawn)
        self.assertIn("以后想导入或撤销，点下面的按钮", drawn)
        self.assertEqual(self.click(cards.SKIP), "duplicate")
        self.assertEqual(self.click(cards.SKIP, "ev3", operator="someone"), "not_owner")  # Access stops it first.
        self.assertEqual(self.click(cards.SKIP, "ev4"), "first_import_done_already")
        with mock.patch.object(feature.assist, "ask", side_effect=answers):
            self.assertEqual(self.click(cards.ALL, "ev2"), "first_import_all")
        self.assertEqual(self.record()["decision"], cards.DONE)

    def test_all_judges_writes_knowledge_and_rules_and_hands_the_project_to_the_butler(self):
        self.sent()
        with mock.patch.object(feature.assist, "ask", side_effect=answers) as asked:
            self.assertEqual(self.click(cards.ALL), "first_import_all")
        self.assertEqual(asked.call_count, 1 + 2 + 1)  # The judge, two repositories' knowledge, the rules.
        self.assertEqual(asked.call_args.args[0], feature.assist.IMPORT)
        record = self.record()
        self.assertEqual(record["decision"], cards.DONE)
        self.assertEqual([row["summary"] for row in record["done"]["unfinished"]], ["登录页跳转改了一半，还差回调地址"])
        self.assertEqual((record["done"]["knowledge"], record["done"]["rules"]), (2, 1))
        entries = knowledge.search(self.state, "pytest")
        self.assertEqual({entry["by"] for entry in entries}, {"import"})
        self.assertIn("web-app：测试用 pytest -q", [entry["text"] for entry in entries])
        self.assertEqual([item.text for item in memory_review.items(self.state)
                          if item.key in record["undo"]["reviews"]], ["提交前先跑单测"])
        said = [call.args[2] for call in self.app.messenger.send_text.mock_calls]
        self.assertEqual(len(said), 1)
        self.assertIn("把 pipeline（分支 cache）这段时间的活开成专项", said[0])
        self.assertIn("目标：给数据管道加缓存", said[0])
        self.assertIn("接着做", self.drawn_text())
        self.assertIn("已请管家开 1 个专项", self.drawn_text())

    def test_resume_hands_one_thing_to_the_butler_once(self):
        self.sent()
        with mock.patch.object(feature.assist, "ask", side_effect=answers):
            self.click(cards.ALL)
        self.assertEqual(self.click(cards.RESUME, "ev2", item=0), "first_import_resume")
        text = self.app.messenger.send_text.call_args.args[2]
        self.assertIn("接着做首次导入找到的事：web-app（分支 fix-login），目录 /abs/web-app", text)
        self.assertIn("还差回调地址", text)
        self.assertEqual(self.record()["resumed"], {"0": "sent"})
        self.assertIn("已交给管家", self.drawn_text())
        self.assertEqual(self.click(cards.RESUME, "ev3", item=0), "first_import_again")
        self.assertEqual(self.click(cards.RESUME, "ev4", item=5), "first_import_again")

    def test_undo_takes_back_what_the_import_took(self):
        self.sent()
        with mock.patch.object(feature.assist, "ask", side_effect=answers):
            self.click(cards.ALL)
        reviews = self.record()["undo"]["reviews"]
        self.assertEqual(self.click(cards.UNDO, "ev2"), "first_import_undo")
        record = self.record()
        self.assertEqual(record["decision"], cards.UNDONE)
        self.assertIn("作废了 2 条知识条目", record["outcome"])
        self.assertIn("撤回了 1 条待审核的规矩", record["outcome"])
        self.assertIn("专项卡上点「不要专项」", record["outcome"])
        self.assertEqual(knowledge.search(self.state, "pytest"), [])
        self.assertFalse(any(item.key in reviews and item.state == "open" for item in memory_review.items(self.state)))
        self.assertEqual(imports.latest(self.state)["state"], imports.UNDONE)

    def test_a_failing_model_still_finishes_with_what_it_could(self):
        self.sent()
        with mock.patch.object(feature.assist, "ask", side_effect=feature.Failed("model_error")):
            self.click(cards.ALL)
        record = self.record()
        self.assertEqual(record["decision"], cards.DONE)
        self.assertIn("没判断出哪几件没做完（model_error）", record["outcome"])
        self.assertEqual(record["done"]["unfinished"], [])

    def test_run_catches_sqlite_error_backs_off_and_stops_after_tries(self):
        import sqlite3
        self.feature.runtime.owner_open_id = "owner"
        waits = []

        def fake_wait(timeout=None):
            if timeout is None or len(waits) >= 20:
                return True  # Final idle park at end of run().
            waits.append(timeout)
            return False

        self.feature.runtime.shutdown = mock.Mock(wait=fake_wait)
        with mock.patch.object(self.feature, "send", side_effect=sqlite3.OperationalError("disk I/O error")) as send:
            self.feature.run(self.ctx)
        self.assertEqual(send.call_count, feature.TRIES)
        self.assertEqual(waits, [feature.FIRST, 30, 60, 120, 240, 480])
        errors = [line for line in self.logs if "first import send failed" in line]
        self.assertEqual(len(errors), feature.TRIES)
        self.assertIn("OperationalError: disk I/O error", errors[0])
        self.assertIn("giving up until next start", errors[-1])

    def test_run_recovers_after_transient_sqlite_error(self):
        import sqlite3
        self.feature.runtime.owner_open_id = "owner"
        waits = []
        self.feature.runtime.shutdown = mock.Mock(
            wait=lambda timeout=None: True if timeout is None or len(waits) >= 20 else (waits.append(timeout) or False))
        with mock.patch.object(self.feature, "send", side_effect=[sqlite3.OperationalError("database is locked"), feature.SENT]) as send:
            self.feature.run(self.ctx)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(waits, [feature.FIRST, 30])

    def test_import_all_handles_sqlite_error_and_still_finishes_card(self):
        import sqlite3
        self.sent()
        with mock.patch.object(feature.import_candidates, "last_answer", side_effect=sqlite3.OperationalError("database is locked")), \
                mock.patch.object(feature.import_candidates, "repo_excerpts", side_effect=sqlite3.OperationalError("disk I/O error")), \
                mock.patch.object(feature.assist, "ask", side_effect=answers):
            self.click(cards.ALL)
        record = self.record()
        self.assertEqual(record["decision"], cards.DONE)
        self.assertIn("OperationalError", record["outcome"])
