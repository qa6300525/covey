"""FEAT-043 regressions: unified incremental TopicNumberIndex, topic-links stat cache, AST scan guard,
out-of-lock question card building, lock-free revision re-check, state/paint decoupling, and CardNotice repeat clicks."""
from __future__ import annotations

import ast
import contextlib
import dataclasses
import errno
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_asks, butler_tools, butler_topics, collab_checks, proxy_topics, question_display, runner_ipc, topic_links
from covey.cards.question_cards import SET_ASIDE, SET_ASIDE_KIND, SKIP_ALL_KIND
from covey.core import butler, topics as core_topics
from covey.core.jobs import upsert_job_record
from covey.core.run_dir import ACKS, INBOX, ack, post
from support.world import TopicFixture, acknowledging_lanes, wait_for

CHAT = "oc_chat"
PACKAGE = Path(__file__).resolve().parents[1] / "covey"
THREAD = "https://applink.feishu.cn/client/thread/open?open_chat_id=oc_chat&open_thread_id=omt_1"


def _detail(message_id, thread="", position="7", thread_position=None):
    item = {"message_id": message_id, "thread_id": thread, "message_position": position}
    if thread_position is not None:
        item["thread_message_position"] = thread_position
    return {"data": {"items": [item]}}


class TopicNumberIndexAndLinksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        topic_links._index_cache.clear()
        core_topics.clear_topic_number_index(self.state)
        self.addCleanup(core_topics.clear_topic_number_index, self.state)
        previous = butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, previous)
        self.topic("a" * 32, 404, root="om_root")

    def topic(self, topic_id, number, root="", chat=CHAT):
        folder = self.state / "topics" / topic_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "topic.json").write_text(json.dumps({
            "topic_id": topic_id, "chat_id": chat, "topic_number": number, "root_id": root,
        }, ensure_ascii=False))

    @staticmethod
    def _fetch(replies):
        def fetch(message_id, profile=None):
            reply = replies.get(message_id)
            if isinstance(reply, Exception):
                raise reply
            return reply or {}
        return fetch

    def test_unified_topic_number_index_shared_and_incremental_across_callers(self):
        core_topics.clear_topic_number_index(self.state)
        topics_dir = self.state / "topics"
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))
        upsert_job_record(self.state, "om_job_404", topic_id="a" * 32, chat_id=CHAT, job_id=1)

        found = core_topics.find_topic_by_number(self.state, "T404")
        self.assertIsNotNone(found)
        self.assertEqual(found["topic_id"], "a" * 32)

        env = SimpleNamespace(state_dir=self.state)
        real_scandir = os.scandir

        def no_topics_scandir(path, *args, **kwargs):
            if Path(path).name == "topics":
                raise AssertionError("should hit unified cache")
            return real_scandir(path, *args, **kwargs)

        with (
            mock.patch.object(core_topics.os, "scandir", side_effect=no_topics_scandir),
            mock.patch.object(core_topics, "read_object", wraps=core_topics.read_object) as read_spy,
        ):
            self.assertEqual(butler_topics.numbered_topic(self.state, CHAT, 404), "a" * 32)
            self.assertEqual(butler_topics.numbered_topic(self.state, CHAT, 99999), "")
            self.assertEqual(butler_asks._numbered_topic(self.state, CHAT, 404), "a" * 32)
            self.assertEqual(butler_asks._numbered_topic(self.state, "", 404), "a" * 32)
            self.assertEqual(butler_asks._numbered_topic(self.state, CHAT, 99999), "")
            self.assertIsNone(core_topics.find_topic_by_number(self.state, "T99999"))
            tid, recs = butler_tools.resolve(env, CHAT, "T404")
            self.assertEqual(tid, "a" * 32)
            self.assertEqual(len(recs), 1)
            self.assertEqual(read_spy.call_count, 0)
            self.assertEqual(collab_checks.resolve(self.state, CHAT, "T404"), "a" * 32)
            self.assertEqual(read_spy.call_count, 1)

        # Adding one new topic incrementally reads only the new topic.json, never existing ones.
        self.topic("f" * 32, 499, root="om_root499")
        with mock.patch.object(core_topics, "read_object", wraps=core_topics.read_object) as inc_spy:
            idx = core_topics.topic_number_index(self.state)
        self.assertEqual(idx.by_chat_num.get((CHAT, 499)), "f" * 32)
        self.assertEqual(inc_spy.call_count, 1)

    def test_topic_number_index_survives_transient_estale_and_vanishing_tmp_entries(self):
        core_topics.clear_topic_number_index(self.state)
        real_stat = os.stat
        stat_calls = {"n": 0}

        def flaky_stat(path, *args, **kwargs):
            if str(path).endswith("/topics") and stat_calls["n"] == 0:
                stat_calls["n"] += 1
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_stat(path, *args, **kwargs)

        class FakeEntry:
            def __init__(self, name, is_dir_ok=True, err=None):
                self.name = name
                self._ok = is_dir_ok
                self._err = err

            def is_dir(self, follow_symlinks=True):
                if self._err is not None:
                    raise self._err
                return self._ok

        @contextlib.contextmanager
        def fake_scandir(_base):
            yield [
                FakeEntry(".tmp_atomic_write", err=AssertionError("dot-prefixed temp entry must be skipped")),
                FakeEntry("vanished_dir", err=FileNotFoundError("vanished mid-scan")),
                FakeEntry("a" * 32, is_dir_ok=True),
            ]

        with (
            mock.patch.object(core_topics.os, "stat", side_effect=flaky_stat),
            mock.patch.object(core_topics.os, "scandir", side_effect=fake_scandir),
        ):
            idx = core_topics.topic_number_index(self.state)
        self.assertEqual(stat_calls["n"], 1)
        self.assertEqual(idx.by_chat_num.get((CHAT, 404)), "a" * 32)

    def test_topic_number_index_generation_prevents_stale_scan_from_overwriting_fresh_cache(self):
        core_topics.clear_topic_number_index(self.state)
        topics_dir = self.state / "topics"
        new_folder = topics_dir / ("e" * 32)
        new_folder.mkdir(parents=True, exist_ok=True)
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))

        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real_read = core_topics.read_object
        slow_tid = []

        def gated_read(path):
            res = real_read(path)
            if str(path).endswith("e" * 32 + "/topic.json") and not slow_tid:
                slow_tid.append(threading.get_ident())
                entered.set()
                release.wait(5)
            return res

        slow_result = []
        with mock.patch.object(core_topics, "read_object", side_effect=gated_read):
            slow = threading.Thread(target=lambda: slow_result.append(core_topics.topic_number_index(self.state)))
            slow.start()
            self.assertTrue(entered.wait(5))
            (new_folder / "topic.json").write_text(json.dumps({
                "topic_id": "e" * 32, "chat_id": CHAT, "topic_number": 409, "root_id": "om_root409",
            }))
            core_topics.clear_topic_number_index(self.state)
            fresh = core_topics.topic_number_index(self.state)
            self.assertEqual(fresh.by_chat_num.get((CHAT, 409)), "e" * 32)
            release.set()
            slow.join(5)

        self.assertEqual(len(slow_result), 1)
        self.assertEqual(slow_result[0].by_chat_num.get((CHAT, 409)), "e" * 32)
        after = core_topics.topic_number_index(self.state)
        self.assertEqual(after.by_chat_num.get((CHAT, 409)), "e" * 32)

    def test_canonical_topic_id_empty_chat_guard_and_proxy_cache_invalidation(self):
        folder = self.state / "topics" / ("c" * 32)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "topic.json").write_text(json.dumps({"topic_id": "", "chat_id": CHAT, "topic_number": 410}))
        core_topics.clear_topic_number_index(self.state)
        found = core_topics.find_topic_by_number(self.state, "T410", chat_id=CHAT)
        self.assertIsNotNone(found)
        self.assertEqual(found["topic_id"], "c" * 32)
        self.assertEqual(collab_checks.resolve(self.state, "", "T404"), "")
        self.assertIs(proxy_topics.clear_topic_number_index, core_topics.clear_topic_number_index)

    def test_topic_links_stat_cache_linkify_many_copy_safety_and_thread_safety(self):
        self.topic("b" * 32, 407, root="om_root7")
        links_path = self.state / topic_links.LINKS
        links_path.write_text(json.dumps({
            "a" * 32: {"messages": {"om_root": {"thread_id": "omt_1", "position": "7", "at": 1.0}}},
            "b" * 32: {"messages": {"om_root7": {"thread_id": "omt_7", "position": "8", "at": 2.0}}},
        }))
        real_open = open
        opens = []

        def spy_open(path, *args, **kwargs):
            if str(path).endswith(topic_links.LINKS):
                opens.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(topic_links, "open", side_effect=spy_open, create=True):
            self.assertEqual(THREAD, topic_links.link_for(self.state, "a" * 32, fetch=self._fetch({})))
            self.assertIn("omt_7", topic_links.link_for(self.state, "b" * 32, fetch=self._fetch({})))
            self.assertEqual(THREAD, topic_links.link_for(self.state, "a" * 32, fetch=self._fetch({})))
            self.assertEqual(len(opens), 1)

            links_path.write_text(json.dumps({
                "a" * 32: {"messages": {"om_root": {"thread_id": "omt_new", "position": "7", "at": 3.0}}},
            }))
            self.assertIn("omt_new", topic_links.link_for(self.state, "a" * 32, fetch=self._fetch({})))
            self.assertEqual(len(opens), 2)

        # linkify_many batches multiple fields into a single _links pass.
        self.topic("d" * 32, 408, root="om_root8")
        fetch = self._fetch({
            "om_root": _detail("om_root", thread="omt_1"),
            "om_root8": _detail("om_root8", thread="omt_8"),
        })
        links_path.unlink()
        texts = ["背景 T404", "实测 T408", "复盘 T404 与 T408", "无编号文本"]
        with mock.patch.object(topic_links, "_links", wraps=topic_links._links) as links_spy:
            out = topic_links.linkify_many(texts, self.state, CHAT, fetch=fetch)
        self.assertEqual(links_spy.call_count, 1)
        self.assertIn(f"[T404]({THREAD})", out[0])
        self.assertIn("omt_8", out[1])
        self.assertIn("omt_1", out[2])
        self.assertIn("omt_8", out[2])
        self.assertEqual(out[3], "无编号文本")

        # _read_links_data retries ESTALE and _where returns a defensive dict copy.
        real_stat = os.stat
        estale_once = {"n": 0}

        def flaky_links_stat(path, *args, **kwargs):
            if str(path) == str(links_path) and estale_once["n"] == 0:
                estale_once["n"] += 1
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(topic_links.os, "stat", side_effect=flaky_links_stat):
            place = topic_links.place_of(self.state, "a" * 32, "om_root", fetch=self._fetch({}))
        self.assertEqual(estale_once["n"], 1)
        self.assertEqual(place.get("thread_id"), "omt_1")
        place["thread_id"] = "mutated"
        self.assertEqual(topic_links.place_of(self.state, "a" * 32, "om_root", fetch=self._fetch({})).get("thread_id"), "omt_1")

        # Concurrent topic_numbers calls + cache clears remain thread-safe.
        errors: list[Exception] = []

        def worker(i: int):
            try:
                for step in range(15):
                    nums = topic_links.topic_numbers(self.state, CHAT)
                    self.assertEqual(nums.get(404), "a" * 32)
                    if i == 0 and step % 5 == 0:
                        with topic_links._INDEX_LOCK:
                            topic_links._index_cache.clear()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])


class TopicNumberScanAstGuardTest(unittest.TestCase):
    def test_topic_number_lookup_scans_stay_unified_in_core_topics(self):
        scan_funcs = {"topic_files", "scandir", "listdir"}
        scan_attrs = {"topic_files", "scandir", "listdir", "iterdir", "glob", "rglob"}

        def _own_nodes(fn_node):
            stack = list(fn_node.body)
            while stack:
                cur = stack.pop()
                yield cur
                for child in ast.iter_child_nodes(cur):
                    if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        stack.append(child)

        def _contains_const(node, value: str) -> bool:
            return any(isinstance(sub, ast.Constant) and sub.value == value for sub in ast.walk(node))

        def _contains_name(node, names: set[str]) -> bool:
            return any(isinstance(sub, ast.Name) and sub.id in names for sub in ast.walk(node))

        def _is_topic_number_scan(fn_node) -> bool:
            nodes = list(_own_nodes(fn_node))
            has_scan = any(
                isinstance(n, ast.Call) and (
                    (isinstance(n.func, ast.Name) and n.func.id in scan_funcs)
                    or (isinstance(n.func, ast.Attribute) and n.func.attr in scan_attrs)
                )
                for n in nodes
            )
            if not has_scan:
                return False
            has_topic_number_read = any(
                (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
                 and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == "topic_number")
                or (isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
                    and n.slice.value == "topic_number")
                for n in nodes
            )
            if not has_topic_number_read:
                return False
            num_vars: set[str] = set()
            for n in nodes:
                if isinstance(n, ast.Assign) and _contains_const(n.value, "topic_number"):
                    for target in n.targets:
                        if isinstance(target, ast.Name):
                            num_vars.add(target.id)
                elif isinstance(n, ast.AnnAssign) and n.value is not None and _contains_const(n.value, "topic_number"):
                    if isinstance(n.target, ast.Name):
                        num_vars.add(n.target.id)
                elif isinstance(n, ast.NamedExpr) and _contains_const(n.value, "topic_number"):
                    num_vars.add(n.target.id)
            for n in nodes:
                if isinstance(n, ast.Compare):
                    ops = tuple(type(op) for op in n.ops)
                    if any(op in (ast.Eq, ast.NotEq, ast.In, ast.NotIn) for op in ops):
                        sides = [n.left, *n.comparators]
                        refs_num = any(
                            _contains_const(s, "topic_number") or (num_vars and _contains_name(s, num_vars))
                            for s in sides
                        )
                        non_trivial = any(
                            not (isinstance(s, ast.Constant) and s.value in (None, 0, "", True, False))
                            and not (isinstance(s, ast.Call) and isinstance(s.func, ast.Name) and s.func.id == "type")
                            and not (isinstance(s, ast.Name) and s.id in {"int", "str", "bool"})
                            and not _contains_const(s, "topic_number")
                            and not (isinstance(s, ast.Name) and s.id in num_vars)
                            for s in sides
                        )
                        if refs_num and non_trivial:
                            return True
                elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store):
                    if _contains_const(n.slice, "topic_number") or (num_vars and _contains_name(n.slice, num_vars)):
                        return True
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "setdefault":
                    if n.args and (_contains_const(n.args[0], "topic_number")
                                   or (num_vars and _contains_name(n.args[0], num_vars))):
                        return True
            return False

        bad_eq = ast.parse(
            "def f(s, want):\n    for p in topic_files(s):\n        n = read_object(p).get('topic_number')\n        if n == want: return p\n"
        ).body[0]
        bad_idx = ast.parse(
            "def g(s):\n    out = {}\n    for e in os.scandir(s):\n        x = read_object(e)['topic_number']\n        out[x] = e.name\n"
        ).body[0]
        benign = ast.parse(
            "def h(s):\n    '''topic_number == x'''\n    rows = []\n    for p in topic_files(s):\n        n = read_object(p).get('topic_number')\n        if type(n) is int and n > 0:\n            rows.append({'number': n})\n    return rows\n"
        ).body[0]
        self.assertTrue(_is_topic_number_scan(bad_eq))
        self.assertTrue(_is_topic_number_scan(bad_idx))
        self.assertFalse(_is_topic_number_scan(benign))

        # core/topics.py owns the unified cache; no other module under covey/ may privately scan for topic_number.
        allowed = {"core/topics.py"}
        offenders = []
        for path in sorted(PACKAGE.rglob("*.py")):
            rel = str(path.relative_to(PACKAGE))
            if rel in allowed:
                continue
            source = path.read_text(encoding="utf-8")
            if "topic_number" not in source:
                continue
            tree = ast.parse(source, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_topic_number_scan(node):
                    offenders.append(f"{rel}:{node.lineno} {node.name}")
        self.assertEqual(offenders, [], "按 T 号查话题必须统一走 covey.core.topics.topic_number_index / find_topic_by_number")


class QuestionCardRepaintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.topic_id = "1" * 32
        tdir = self.state / "topics" / self.topic_id
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "topic.json").write_text(json.dumps({
            "topic_id": self.topic_id, "chat_id": CHAT, "topic_number": 501, "custom_title": "重绘测试",
        }, ensure_ascii=False))
        self.voice = SimpleNamespace(safe_key=lambda mid: mid)
        self.ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.topic_id)

    def _make_display(self, messenger=None, questions=None):
        return question_display.QuestionDisplay(
            SimpleNamespace(voice=self.voice),
            runtime=SimpleNamespace(log=lambda _msg: None),
            messenger=messenger or mock.Mock(),
            cards=mock.Mock(),
            questions=questions or mock.Mock(),
        )

    def test_paint_standalone_and_paint_mirror_build_cards_outside_card_lock(self):
        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        token = "0123456789abcdef"
        (browse_dir / "om_standalone.json").write_text(json.dumps({
            "card_id": "card_standalone", "topic_id": self.topic_id, "chat_id": CHAT,
            "question_token": token, "sequence": 1,
        }))
        (browse_dir / "om_mirror.json").write_text(json.dumps({
            "card_id": "card_mirror", "topic_id": self.topic_id, "chat_id": CHAT,
            "question_token": token, "sequence": 1,
        }))
        messenger = mock.Mock()
        messenger.put_card.return_value = {"ok": True}
        display = self._make_display(messenger=messenger)
        rec = {
            "token": token, "topic_id": self.topic_id, "chat_id": CHAT, "job_id": 64,
            "at_top": True, "status": "answered",
            "question_message_id": "om_standalone", "card_id": "card_standalone",
            "mirror_message_id": "om_mirror", "mirror_card_id": "card_mirror",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }

        events: list[str] = []
        real_lock = question_display.resource_lock

        class TrackedLock:
            def __init__(self, kind, key):
                self._ctx = real_lock(kind, key)
                self._kind = kind

            def __enter__(self):
                events.append(f"lock_enter:{self._kind}")
                return self._ctx.__enter__()

            def __exit__(self, *exc):
                events.append(f"lock_exit:{self._kind}")
                return self._ctx.__exit__(*exc)

        real_standalone = question_display.standalone_card
        real_top_card = question_display.top_card

        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "standalone_card",
                              side_effect=lambda *a, **kw: (events.append("build_standalone"), real_standalone(*a, **kw))[1]),
            mock.patch.object(question_display, "top_card",
                              side_effect=lambda *a, **kw: (events.append("build_top"), real_top_card(*a, **kw))[1]),
        ):
            display.paint_standalone(self.ctx, rec)
            self.assertLess(events.index("build_standalone"), events.index("lock_enter:card"))

            events.clear()
            self.assertTrue(display.paint_mirror(self.ctx, rec))
            self.assertLess(events.index("build_top"), events.index("lock_enter:card"))

    def test_paint_standalone_and_paint_mirror_recheck_disk_revision_under_card_lock(self):
        token = "1122334455667788"
        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        (browse_dir / "om_st_rev.json").write_text(json.dumps({
            "card_id": "card_st_rev", "topic_id": self.topic_id, "chat_id": CHAT,
            "question_token": token, "sequence": 1,
        }))
        (browse_dir / "om_mr_rev.json").write_text(json.dumps({
            "card_id": "card_mr_rev", "topic_id": self.topic_id, "chat_id": CHAT,
            "question_token": token, "sequence": 1,
        }))
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{token}.json"
        base = {
            "token": token, "topic_id": self.topic_id, "chat_id": CHAT, "job_id": 66,
            "at_top": True,
            "question_message_id": "om_st_rev", "card_id": "card_st_rev",
            "mirror_message_id": "om_mr_rev", "mirror_card_id": "card_mr_rev",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }
        stale = {**base, "revision": 1, "status": "submitting"}
        newer = {**base, "revision": 3, "status": "answered", "delivery_state": "done", "continuation_job_id": 77}
        qpath.write_text(json.dumps(stale, ensure_ascii=False))

        delivered: list[dict] = []
        messenger = mock.Mock()
        messenger.put_card.side_effect = lambda _profile, _cid, card, **_kw: delivered.append(card) or {"ok": True}
        display = self._make_display(messenger=messenger)
        locks_taken: list[str] = []
        real_lock = question_display.resource_lock
        real_standalone = question_display.standalone_card
        real_top_card = question_display.top_card

        class TrackedLock:
            def __init__(self, kind, key):
                self._ctx = real_lock(kind, key)
                self._kind = kind

            def __enter__(self):
                locks_taken.append(self._kind)
                return self._ctx.__enter__()

            def __exit__(self, *exc):
                return self._ctx.__exit__(*exc)

        def build_then_advance_standalone(c, r):
            built = real_standalone(c, r)
            if r.get("revision") == 1:
                qpath.write_text(json.dumps(newer, ensure_ascii=False))
            return built

        def build_then_advance_top(c, r, files=None):
            built = real_top_card(c, r, files)
            if r.get("revision") == 1:
                qpath.write_text(json.dumps(newer, ensure_ascii=False))
            return built

        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "standalone_card", side_effect=build_then_advance_standalone),
        ):
            display.paint_standalone(self.ctx, stale)
        self.assertEqual(locks_taken, ["card"])
        self.assertIn("#77", json.dumps(delivered[-1], ensure_ascii=False))
        self.assertNotIn("正在发送", json.dumps(delivered[-1], ensure_ascii=False))

        qpath.write_text(json.dumps(stale, ensure_ascii=False))
        locks_taken.clear()
        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "top_card", side_effect=build_then_advance_top),
        ):
            self.assertTrue(display.paint_mirror(self.ctx, stale))
        self.assertEqual(locks_taken, ["card"])
        self.assertIn("#77", json.dumps(delivered[-1], ensure_ascii=False))
        self.assertNotIn("正在发送", json.dumps(delivered[-1], ensure_ascii=False))

    def test_paint_mirror_redraws_when_copy_files_panel_changes_with_same_status(self):
        token = "8877665544332211"
        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        (browse_dir / "om_mr_files.json").write_text(json.dumps({
            "card_id": "card_mr_files", "topic_id": self.topic_id, "chat_id": CHAT,
            "question_token": token, "sequence": 1,
        }))
        delivered: list[dict] = []
        messenger = mock.Mock()
        messenger.put_card.side_effect = lambda _profile, _cid, card, **_kw: delivered.append(card) or {"ok": True}
        display = self._make_display(messenger=messenger)
        rec = {
            "token": token, "topic_id": self.topic_id, "chat_id": CHAT, "job_id": 67,
            "revision": 2, "status": "answered",
            "mirror_message_id": "om_mr_files", "mirror_card_id": "card_mr_files",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }
        old_panel = {"tag": "markdown", "content": "旧产物列表"}
        new_panel = {"tag": "markdown", "content": "新产物列表"}
        with (
            mock.patch.object(display, "copy_files", side_effect=[(old_panel, "done"), (new_panel, "done")]),
            mock.patch.object(display, "listed_copy"),
        ):
            self.assertTrue(display.paint_mirror(self.ctx, rec))
        rendered = json.dumps(delivered[-1], ensure_ascii=False)
        self.assertIn("新产物列表", rendered)
        self.assertNotIn("旧产物列表", rendered)

    def test_update_continuation_persists_before_waiting_for_question_card_lock(self):
        token = "abcdef0123456789"
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{token}.json"
        qpath.write_text(json.dumps({
            "token": token, "topic_id": self.topic_id, "chat_id": CHAT, "job_id": 10,
            "status": "answered", "continuation_job_id": 99, "delivery_state": "queued",
            "revision": 1,
            "questions": [{"id": "q1", "question": "继续？", "options": []}],
        }, ensure_ascii=False))
        painted = []
        questions = SimpleNamespace(paint_question_state=lambda _ctx, rec: painted.append(rec.get("delivery_state")))
        display = self._make_display(questions=questions)
        job = SimpleNamespace(message_id="answer-" + token, chat_id=CHAT, job_id=99)

        locked, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold_card_lock():
            with question_display.question_card_lock(qpath):
                locked.set()
                release.wait(15)

        holder = threading.Thread(target=hold_card_lock)
        holder.start()
        self.assertTrue(locked.wait(5))
        updater = threading.Thread(target=lambda: display.update_continuation(self.ctx, job, "running"))
        updater.start()
        # Even while question_card_lock is held, delivery_state must persist immediately under the short question lock.
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and json.loads(qpath.read_text()).get("delivery_state") != "running":
            time.sleep(0.01)
        self.assertTrue(holder.is_alive())
        self.assertEqual(json.loads(qpath.read_text()).get("delivery_state"), "running")
        release.set()
        holder.join(5)
        updater.join(5)
        self.assertEqual(painted, ["running"])

    def test_mirror_avoids_double_top_fit_when_record_unchanged(self):
        @dataclasses.dataclass
        class _Ctx:
            state_dir: Path
            profile: object
            topic_id: str
            reply_to_message_id: str = ""

        token = "fedcba9876543210"
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{token}.json"
        rec = {
            "token": token, "topic_id": self.topic_id, "chat_id": CHAT, "job_id": 68,
            "status": "pending", "revision": 0, "blocking": True,
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
        }
        qpath.write_text(json.dumps(rec, ensure_ascii=False))
        messenger = mock.Mock()
        messenger.publish_card.return_value = True
        display = self._make_display(messenger=messenger)
        ctx = _Ctx(state_dir=self.state, profile=None, topic_id=self.topic_id)
        fake_place = SimpleNamespace(
            row=SimpleNamespace(question_copy=question_display.placement.TOP, ask_block=False),
            traits=SimpleNamespace(relays=False),
            role="",
        )
        with (
            mock.patch.object(question_display.placement, "plan", return_value=fake_place),
            mock.patch("covey.app.lane_routing.should_suppress_dm", return_value=False),
            mock.patch.object(display, "copy_files", return_value=(None, None)),
            mock.patch.object(question_display, "top_fit", wraps=question_display.top_fit) as fit_spy,
        ):
            display.mirror(ctx, rec, output="先汇总一下背景")
        self.assertEqual(fit_spy.call_count, 1)


class QuestionRepeatClickAndDecouplingTest(TopicFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.receive("om_q", "task")
        job = self.app.runtime.jobs.queue.get_nowait()
        self.app.runtime.unregister_reply_job(job)
        self.ctx_topic = self.topic("om_q")
        upsert_job_record(self.ctx_topic.state_dir, job.message_id, status="waiting_user", model="m", effort="e")
        self.token = "c" * 16
        self.path = self.ctx_topic.state_dir / "questions" / (self.token + ".json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "token": self.token, "job_id": job.job_id, "topic_id": job.topic_id, "chat_id": CHAT,
            "status": "pending", "blocking": True, "request_id": "r", "created_at": 1, "revision": 0,
            "questions": [{"id": "q", "question": "范围？", "header": "范围", "options": []}],
        }, ensure_ascii=False))
        patcher = mock.patch("covey.core.model_settings.strict_recorded_model_settings", return_value=("m", "e"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.painted = []
        self.app.questions.paint_question_state = lambda ctx, rec: self.painted.append(rec["status"])
        self.lanes, self.acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)

    def _record(self):
        return json.loads(self.path.read_text())

    def _said(self):
        return [c.args[2] for c in self.app.messenger.send_message.call_args_list]

    def _click(self, event_id, action_val=None, form_val=None):
        self.lanes.submit({
            "operator_id": "ou_user", "chat_id": CHAT, "event_id": event_id,
            "action_value": action_val or {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": form_val if form_val is not None else {"answer_0": "全部"},
        }, self.ctx_topic)

    def test_commit_answer_advances_status_without_waiting_for_slow_card_paint(self):
        paint_started, paint_gate = threading.Event(), threading.Event()
        self.addCleanup(paint_gate.set)
        painted = []

        def blocked_paint(ctx, rec):
            paint_started.set()
            paint_gate.wait(5)
            painted.append(rec["status"])

        self.app.questions.paint_question_state = blocked_paint
        self.app.questions.enqueue_continuation = mock.Mock(return_value=SimpleNamespace(job_id=101))
        self._click("ev-decouple-1")
        self.assertTrue(paint_started.wait(5))
        wait_for(self, lambda: self._record()["status"] == "answered")
        self.assertEqual(self._record().get("continuation_job_id"), 101)
        self.assertNotIn(self.token, self.app.questions.answering)
        paint_gate.set()
        wait_for(self, lambda: len(painted) == 2 and painted[-1] == "answered" and not self.lanes.lanes)

    def test_repeat_click_across_answer_actions_returns_friendly_notice_without_failure_prefix(self):
        queuing, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold_enqueue(*args, **kwargs):
            queuing.set()
            release.wait(5)
            return SimpleNamespace(job_id=105)

        self.app.questions.enqueue_continuation = mock.Mock(side_effect=hold_enqueue)
        self._click("ev-first")
        self.assertTrue(queuing.wait(5))

        before_sub = len(self._said())
        self._click("ev-repeat-submitting")
        wait_for(self, lambda: len(self._said()) > before_sub)
        sub_reply = self._said()[-1]
        self.assertIn("回答已提交", sub_reply)
        self.assertIn("正在创建后续任务", sub_reply)
        self.assertNotIn("未完成", sub_reply)
        self.assertNotIn("没办成", sub_reply)

        release.set()
        wait_for(self, lambda: self._record()["status"] == "answered" and not self.lanes.lanes)

        repeat_events = [
            ("ev-after-submit", {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
             {"answer_0": "全部"}),
            ("ev-after-feedback", {"kind": "bridge_question", "mode": "feedback", "topic_id": self.ctx_topic.topic_id,
                                   "token": self.token}, {}),
            ("ev-after-skip", {"kind": SKIP_ALL_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
             {"supplement": "补充"}),
        ]
        for event_id, action_val, form_val in repeat_events:
            before = len(self._said())
            self._click(event_id, action_val, form_val)
            wait_for(self, lambda n=before: len(self._said()) > n)
            reply_text = self._said()[-1]
            with self.subTest(event_id=event_id):
                self.assertIn("已经提交", reply_text)
                self.assertIn("#105", reply_text)
                self.assertIn("不会重复提交", reply_text)
                self.assertNotIn("未完成", reply_text)
                self.assertNotIn("没办成", reply_text)
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)

        # Genuine refusal (cancelled question) still reports refusal with "未完成：".
        cancelled_token = "d" * 16
        cancelled_path = self.ctx_topic.state_dir / "questions" / (cancelled_token + ".json")
        cancelled_path.write_text(json.dumps({
            **self._record(), "token": cancelled_token, "status": "cancelled",
        }, ensure_ascii=False))
        before = len(self._said())
        self._click("ev-cancelled", {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": cancelled_token},
                    {"answer_0": "全部"})
        wait_for(self, lambda: len(self._said()) > before)
        self.assertIn("提交回答未完成：该问题已取消", self._said()[-1])
        wait_for(self, lambda: not self.lanes.lanes)

    def test_runner_ipc_propagates_card_notice_and_falls_back_for_old_runner(self):
        from covey.app.card_actions import CardNotice

        run_dir = self.root / "runner-dir"
        (run_dir / INBOX).mkdir(parents=True, exist_ok=True)
        (run_dir / ACKS).mkdir(parents=True, exist_ok=True)
        notice_msg = "该问题已经提交（后续任务 #105 正在执行），不会重复提交；如需补充，请直接在话题里说。"
        op_id = post(run_dir / INBOX, {
            "kind": "answer", "chat_id": CHAT, "token": self.token,
            "fields": {"answer_0": "全部"}, "event_id": "ev-ipc-1",
        })
        fake_job = SimpleNamespace(job_id=self._record()["job_id"], topic_id=self.ctx_topic.topic_id, chat_id=CHAT,
                                   message_id="om_ask", model="m", effort="", work_mode="")
        fake_gateway = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None))
        fake_app = SimpleNamespace(
            harness=SimpleNamespace(context=self.ctx_topic),
            questions=SimpleNamespace(submit_answer=mock.Mock(side_effect=CardNotice(notice_msg))),
        )
        with mock.patch.object(runner_ipc, "context_for_job", return_value=self.ctx_topic):
            runner_ipc.take_inbox(fake_gateway, fake_app, fake_job, self.ctx_topic, run_dir)

        ack_data = json.loads((run_dir / ACKS / f"{op_id}.json").read_text())
        self.assertFalse(ack_data["ok"])
        self.assertTrue(ack_data["notice"])

        with (
            mock.patch.object(runner_ipc, "runner_for", return_value=run_dir),
            mock.patch.object(runner_ipc, "write_inbox", return_value=op_id),
        ):
            with self.assertRaises(CardNotice) as caught:
                runner_ipc.forward_answer(self.app.runtime, self.ctx_topic, CHAT, self.token, {}, "ev-ipc-1")
            self.assertEqual(str(caught.exception), notice_msg)

        legacy_op = "legacy-op"
        ack(run_dir, legacy_op, False, "旧版拒绝")
        with (
            mock.patch.object(runner_ipc, "runner_for", return_value=run_dir),
            mock.patch.object(runner_ipc, "write_inbox", return_value=legacy_op),
        ):
            with self.assertRaises(ValueError) as caught_old:
                runner_ipc.forward_answer(self.app.runtime, self.ctx_topic, CHAT, self.token, {}, "ev-ipc-2")
            self.assertNotIsInstance(caught_old.exception, CardNotice)

    def test_feedback_click_on_settled_question_uses_readonly_check_and_handles_concurrent_restore(self):
        from covey.app.card_actions import CardNotice

        self.path.write_text(json.dumps({
            **self._record(), "status": "answered", "continuation_job_id": 106, "delivery_state": "running",
        }, ensure_ascii=False))
        with (
            mock.patch.object(self.app.questions, "submit_answer", side_effect=AssertionError("must not submit")) as sub_spy,
            mock.patch.object(runner_ipc, "forward_answer", side_effect=AssertionError("must not forward")) as fwd_spy,
        ):
            for mode in ("feedback", "feedback_submit"):
                with self.assertRaises(CardNotice) as caught:
                    self.app.interaction.interaction_action(self.ctx_topic, {
                        "operator_id": "ou_user", "chat_id": CHAT, "event_id": f"ev-{mode}",
                        "action_value": {"kind": "bridge_question", "mode": mode,
                                         "topic_id": self.ctx_topic.topic_id, "token": self.token},
                        "form_value": {"feedback": "反馈内容"} if mode == "feedback_submit" else {},
                    })
                self.assertIn("#106", str(caught.exception))
            sub_spy.assert_not_called()
            fwd_spy.assert_not_called()

        # TOCTOU race: initially set_aside, concurrently restored to pending before check_settled_click locks.
        self.path.write_text(json.dumps({**self._record(), "status": SET_ASIDE}, ensure_ascii=False))
        real_check = self.app.questions.check_settled_click

        def restore_then_check(ctx, chat, tok):
            self.path.write_text(json.dumps({**self._record(), "status": "pending"}, ensure_ascii=False))
            return real_check(ctx, chat, tok)

        with (
            mock.patch.object(self.app.questions, "check_settled_click", side_effect=restore_then_check),
            mock.patch.object(self.app.questions, "submit_answer", side_effect=AssertionError("must not submit feedback")),
        ):
            self.app.interaction.interaction_action(self.ctx_topic, {
                "operator_id": "ou_user", "chat_id": CHAT, "event_id": "ev-fb-race",
                "action_value": {"kind": "bridge_question", "mode": "feedback",
                                 "topic_id": self.ctx_topic.topic_id, "token": self.token},
                "form_value": {},
            })

    def test_set_aside_and_resume_saved_answer_raise_card_notice_when_already_settled(self):
        from covey.app.card_actions import CardNotice

        self.path.write_text(json.dumps({
            **self._record(), "status": "answered", "continuation_job_id": 108,
        }, ensure_ascii=False))
        with self.assertRaises(CardNotice):
            self.app.interaction.interaction_action(self.ctx_topic, {
                "operator_id": "ou_user", "chat_id": CHAT, "event_id": "ev-aside-settled",
                "action_value": {"kind": SET_ASIDE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
            })
        before = len(self._said())
        self._click("ev-aside-settled-lane",
                    {"kind": SET_ASIDE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token}, {})
        wait_for(self, lambda: len(self._said()) > before)
        self.assertNotIn("未完成", self._said()[-1])

        with self.assertRaises(CardNotice):
            self.app.questions.resume_saved_answer(self.ctx_topic, CHAT, self.token, "ev-resume-done")
        before = len(self._said())
        self._click("ev-resume-done-lane",
                    {"kind": "bridge_question_resume", "topic_id": self.ctx_topic.topic_id, "token": self.token}, {})
        wait_for(self, lambda: len(self._said()) > before)
        self.assertNotIn("未完成", self._said()[-1])
        wait_for(self, lambda: not self.lanes.lanes)

    def test_refuse_on_card_builds_outside_card_lock_and_rechecks_revision(self):
        self.path.write_text(json.dumps({
            **self._record(), "question_message_id": "om_refuse", "card_id": "card_refuse", "revision": 1,
        }, ensure_ascii=False))
        events: list[str] = []
        built_revs: list[int] = []
        real_lock = self.app.interaction.__class__.__module__
        from covey.app import interaction as interaction_mod
        real_qclock = interaction_mod.question_card_lock
        real_standalone = interaction_mod.standalone_card

        class TrackedCardLock:
            def __init__(self, p):
                self._ctx = real_qclock(p)

            def __enter__(self):
                events.append("lock_enter")
                return self._ctx.__enter__()

            def __exit__(self, *exc):
                events.append("lock_exit")
                return self._ctx.__exit__(*exc)

        def build_and_bump(ctx, rec):
            events.append(f"build:{rec.get('revision')}")
            built_revs.append(rec.get("revision"))
            if rec.get("revision") == 1:
                self.path.write_text(json.dumps({**self._record(), "revision": 2}, ensure_ascii=False))
            return real_standalone(ctx, rec)

        self.app.cards.repaint_browse_card = mock.Mock(return_value=True)
        with (
            mock.patch.object(interaction_mod, "question_card_lock", side_effect=TrackedCardLock),
            mock.patch.object(interaction_mod, "standalone_card", side_effect=build_and_bump),
        ):
            self.app.interaction.refuse_on_card(
                self.ctx_topic, CHAT, {"message_id": "om_refuse"}, self.token, "请补答", "ev-refuse",
            )
        self.assertEqual(built_revs, [1, 2])
        self.assertLess(events.index("build:1"), events.index("lock_enter"))
        self.assertGreater(events.index("build:2"), events.index("lock_enter"))
        self.assertTrue(real_lock)


if __name__ == "__main__":
    unittest.main()
