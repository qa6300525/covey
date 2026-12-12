"""scripts/move_modules.py: moving app/ modules into subpackages and rewriting what names them, again without harm."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from support import REPO

_spec = importlib.util.spec_from_file_location("move_modules_script", REPO / "scripts" / "move_modules.py")
mm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mm)

MOVED = {"proxy": "proxy", "proxy_send": "proxy", "steering": "steer", "questions": "questions",
         "held_notes": "questions"}


def rewritten(source, python=True, moved=MOVED):
    return mm.Rewriter(moved).text(textwrap.dedent(source), python=python)


class RewriteTests(unittest.TestCase):

    def test_a_from_import_splits_by_where_each_name_is_now_and_keeps_its_place(self):
        text, count = rewritten("""\
            from covey.app import cards, proxy_send, steering as st
            def f():
                from covey.app import questions, held_notes  # noqa: E402
                try: from covey.app import proxy_send
                except ImportError: pass
            """)
        self.assertEqual(text, textwrap.dedent("""\
            from covey.app import cards
            from covey.app.proxy import proxy_send
            from covey.app.steer import steering as st
            def f():
                from covey.app.questions import questions, held_notes  # noqa: E402
                try: from covey.app.proxy import proxy_send
                except ImportError: pass
            """))
        self.assertEqual(count, 3)

    def test_a_parenthesized_import_is_rewritten_and_a_long_one_wrapped(self):
        text, _ = rewritten("""\
            from covey.app import (
                cards,
                proxy_send,
            )
            """)
        self.assertEqual(text, "from covey.app import cards\nfrom covey.app.proxy import proxy_send\n")
        many = {f"module_number_{i}": "pkg" for i in range(12)}
        text, _ = rewritten("from covey.app import " + ", ".join(many) + "\n", moved=many)
        self.assertTrue(text.startswith("from covey.app.pkg import (\n    module_number_0,"), text)
        self.assertTrue(all(len(line) <= mm.WIDTH for line in text.splitlines()), text)
        compile(text, "<rewritten>", "exec")

    def test_dotted_names_and_paths_get_the_subpackage_and_nothing_else_changes(self):
        text, count = rewritten("""\
            import covey.app.proxy_send as ps
            from covey.app.steering import Steering
            with mock.patch("covey.app.proxy_send.subprocess.run"), mock.patch("covey.app.held_notes.held"):
                runpy.run_module("covey.app.steering")
            # see app/steering.py:12, covey/app/proxy_send.py and docs/x.md
            self.app.proxy_send, core/held_notes.py, webapp/steering.py, covey.app.steering_v2, covey.app.cards
            """)
        self.assertEqual(text, textwrap.dedent("""\
            import covey.app.proxy.proxy_send as ps
            from covey.app.steer.steering import Steering
            with mock.patch("covey.app.proxy.proxy_send.subprocess.run"), mock.patch("covey.app.questions.held_notes.held"):
                runpy.run_module("covey.app.steer.steering")
            # see app/steer/steering.py:12, covey/app/proxy/proxy_send.py and docs/x.md
            self.app.proxy_send, core/held_notes.py, webapp/steering.py, covey.app.steering_v2, covey.app.cards
            """))
        self.assertEqual(count, 7)

    def test_a_module_named_like_its_subpackage_is_told_apart_by_what_follows(self):
        old = """\
            from covey.app import proxy
            from covey.app.proxy import Proxy
            mock.patch("covey.app.proxy.Proxy.tick"); BRIDGE_ONLY = {"covey.app.proxy"}  # app/proxy.py
            """
        new = """\
            from covey.app.proxy import proxy
            from covey.app.proxy.proxy import Proxy
            mock.patch("covey.app.proxy.proxy.Proxy.tick"); BRIDGE_ONLY = {"covey.app.proxy.proxy"}  # app/proxy/proxy.py
            """
        self.assertEqual(rewritten(old)[0], textwrap.dedent(new))
        already = """\
            from covey.app.proxy import proxy_send, proxy
            from covey.app.proxy import (
                proxy_send,
            )
            mock.patch("covey.app.proxy.proxy_send.run"); covey.app.questions.held_notes
            mock.patch(f"covey.app.proxy.{name}.user_cli")
            """
        self.assertEqual(rewritten(already), (textwrap.dedent(already), 0))

    def test_the_rewrite_is_idempotent_and_leaves_nothing_check_would_name(self):
        source = textwrap.dedent("""\
            from covey.app import cards, proxy, proxy_send
            mock.patch("covey.app.questions.Questions.ask")  # app/questions.py
            """)
        rewriter = mm.Rewriter(MOVED)
        self.assertEqual([n for n, _ in rewriter.leftovers(source, True)], [1, 2])
        once, _ = rewriter.text(source, python=True)
        self.assertEqual(rewriter.text(once, python=True), (once, 0))
        self.assertEqual(rewriter.leftovers(once, True), [])

    def test_a_line_that_says_keep_is_left_alone(self):
        source = 'OLD = "covey.app.steering"  # move_modules: keep\nfrom covey.app import steering  # move_modules: keep\n'
        self.assertEqual(rewritten(source), (source, 0))
        self.assertEqual(mm.Rewriter(MOVED).leftovers(source, True), [])

    def test_non_python_text_gets_dotted_names_and_paths(self):
        text, count = rewritten("`covey.app.steering` in `app/steering.py`; from covey.app import steering\n", python=False)
        self.assertEqual(text, "`covey.app.steer.steering` in `app/steer/steering.py`; from covey.app import steering\n")
        self.assertEqual(count, 2)


def git_repo(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(textwrap.dedent(text))
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class CheckoutTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        record = (REPO / "covey" / "app" / "old_paths.py").read_text()
        start, end = record.index("MOVED = {"), record.index("}\nSUBPACKAGES")
        git_repo(self.root, {
            "covey/__init__.py": "", "covey/app/__init__.py": "",
            "covey/app/old_paths.py": record[:start] + "MOVED = {\n" + record[end:],
            "covey/app/proxy.py": "from covey.app import proxy_send, cards\n\n\nclass Proxy:\n    pass\n",
            "covey/app/proxy_send.py": "import subprocess\n\n\ndef send():\n    return subprocess.run\n",
            "covey/app/cards.py": "",
            "tests/support/__init__.py": "",
            "tests/test_x.py": """\
                from unittest import mock
                from covey.app import proxy_send


                class T:
                    def test_a(self):
                        with mock.patch("covey.app.proxy_send.subprocess"), mock.patch("covey.app.proxy.Proxy"):
                            mock.patch.object(proxy_send, "send")
                """,
            "docs/x.md": "`app/proxy.py` and `app/proxy_send.py`\n",
            "CHANGELOG.md": "app/proxy_send.py once\n",
            "notes.txt": "covey.app.proxy_send\n"})
        (self.root / "untracked.md").write_text("app/proxy_send.py\n")

    def run_move(self, moves, **flags):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = mm.run_move(self.root, moves, code_map=False, **flags)
        return code, out.getvalue()

    def test_move_moves_rewrites_records_and_counts_the_same_patches_and_a_second_run_changes_nothing(self):
        moves = {"proxy": "proxy", "proxy_send": "proxy"}
        code, said = self.run_move(moves, keep=["notes.txt"])
        self.assertEqual(code, 0, said)
        self.assertIn("2 modules to move", said)
        self.assertIn("patch targets in tests/: 3 before, 3 after", said)
        app = self.root / "covey" / "app"
        self.assertFalse((app / "proxy.py").exists())
        self.assertEqual((app / "proxy" / "__init__.py").read_text(), "")
        self.assertEqual(mm.read_moved(app / "old_paths.py"), moves)
        self.assertEqual((app / "proxy" / "proxy.py").read_text().splitlines()[:2],
                         ["from covey.app import cards", "from covey.app.proxy import proxy_send"])
        self.assertIn('mock.patch("covey.app.proxy.proxy_send.subprocess"), mock.patch("covey.app.proxy.proxy.Proxy")',
                      (self.root / "tests" / "test_x.py").read_text())
        self.assertEqual((self.root / "docs" / "x.md").read_text(), "`app/proxy/proxy.py` and `app/proxy/proxy_send.py`\n")
        for kept in ("CHANGELOG.md", "notes.txt", "untracked.md"):  # KEEP, the map's keep, what git does not track.
            self.assertNotIn("/proxy/", (self.root / kept).read_text(), kept)
        status = subprocess.run(["git", "-C", str(self.root), "status", "--short"], capture_output=True, text=True).stdout
        self.assertIn("R  covey/app/proxy_send.py -> covey/app/proxy/proxy_send.py", status)
        snapshot = {p: p.read_text() for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts}
        code, said = self.run_move(moves, keep=["notes.txt"])
        self.assertEqual(code, 0, said)
        self.assertIn("0 modules to move, 2 moved already", said)
        self.assertEqual({p: p.read_text() for p in snapshot}, snapshot)

    def test_rewrite_only_and_check_follow_what_was_recorded(self):
        self.assertEqual(self.run_move({"proxy_send": "send"})[0], 0)
        (self.root / "late.py").write_text("from covey.app import proxy_send\n")  # A branch's new code, by the old path.
        subprocess.run(["git", "-C", str(self.root), "add", "late.py"], check=True)
        moved = str(self.root / "covey" / "app" / "old_paths.py")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(mm.main(["check", "--root", str(self.root), "--moved", moved]), 1)
            self.assertEqual(mm.main(["rewrite", "--root", str(self.root), "--moved", moved, "--dry-run"]), 0)
            self.assertEqual((self.root / "late.py").read_text(), "from covey.app import proxy_send\n")
            self.assertEqual(mm.main(["rewrite", "--root", str(self.root), "--moved", moved]), 0)
            self.assertEqual(mm.main(["check", "--root", str(self.root), "--moved", moved]), 0)
        self.assertIn("late.py:1: from covey.app import proxy_send", out.getvalue())
        self.assertEqual((self.root / "late.py").read_text(), "from covey.app.send import proxy_send\n")

    def test_rewrite_does_not_count_a_subpackage_named_like_its_module_as_an_old_path(self):
        # covey.app.proxy is the subpackage once app/proxy.py moved into it: a patch on one of its modules named at run
        # time (f"covey.app.proxy.{name}.x") is by the new path, not one the rewrite left by the old.
        self.assertEqual(self.run_move({"proxy": "proxy", "proxy_send": "proxy"})[0], 0)
        (self.root / "tests" / "test_y.py").write_text(textwrap.dedent("""\
            from unittest import mock


            class T:
                def test_b(self):
                    for name in ("proxy", "proxy_send"):
                        mock.patch(f"covey.app.proxy.{name}.subprocess")
            """))
        subprocess.run(["git", "-C", str(self.root), "add", "tests/test_y.py"], check=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = mm.main(["rewrite", "--root", str(self.root), "--moved", str(self.root / "covey" / "app" / "old_paths.py")])
        self.assertNotIn("still by the old path", out.getvalue())
        self.assertEqual(code, 0, out.getvalue())

    def test_a_subpackage_may_not_hide_a_module_that_stays(self):
        with self.assertRaisesRegex(SystemExit, "would hide app/proxy.py"):
            self.run_move({"proxy_send": "proxy"})

    def test_a_map_names_subpackages_and_modules_once(self):
        path = self.root / "map.json"
        for bad in ({"moves": {"Proxy": ["a"]}}, {"moves": {"a": ["x"], "b": ["x"]}}, {"moves": {"a": ["x.py"]}}):
            path.write_text(json.dumps(bad))
            with self.assertRaises(SystemExit):
                mm.load_map(str(path))
        path.write_text(json.dumps({"moves": {"proxy": ["proxy", "proxy_send"]}, "keep": ["docs/"]}))
        self.assertEqual(mm.load_map(str(path)), ({"proxy": "proxy", "proxy_send": "proxy"}, ["docs/"]))


class ThisCheckoutTests(unittest.TestCase):
    # Left as they were on purpose: core/ modules an extension's isolated interpreter imports, which no wave changes;
    # their descriptions and comments still name app/proxy.py, app/unstick.py, app/policy_retry.py and the like.
    # Rewrite them when they next change.
    UNCHANGED = ["covey/core/extensions.py", "covey/core/model_policy.py", "covey/core/result.py", "covey/core/steer.py"]

    def test_nothing_in_this_checkout_names_a_moved_module_by_its_old_path(self):
        left = mm.leftovers(REPO, mm.read_moved(), keep=self.UNCHANGED)
        self.assertEqual(left, [], "old import paths or app/<module>.py paths of moved modules: "
                                   "python3 -B scripts/move_modules.py rewrite (docs/testing.md 搬模块)")


if __name__ == "__main__":
    unittest.main()
