"""scripts/compat_report.py (repo review R2): the # compat(...) comments and its checks stay in step, each
check counts what still needs its code, and the report only reads."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("compat_report_script", REPO / "scripts" / "compat_report.py")
compat = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = compat  # Its dataclass looks the module up.
_spec.loader.exec_module(compat)

MARK = re.compile(r"# compat\((?P<commit>[0-9a-f]{7,40})\): (?P<body>(?:[^\n]*\n[ \t]*# )*?[^\n]*?)"
                  r"\(compat_report: (?P<name>[\w-]+)\)")


def marks():
    """(check name, commit, file relative to covey/) of every # compat(...) comment."""
    root = REPO / "covey"
    found = set()
    for path in sorted(root.rglob("*.py")):
        text = path.read_text()
        for match in MARK.finditer(text):
            assert "; retire when " in " ".join(match["body"].replace("#", " ").split()), (path, match["body"])
            found.add((match["name"], match["commit"], str(path.relative_to(root))))
        assert text.count("# compat(") == len(MARK.findall(text)), f"{path}: a # compat( comment without its check"
    return found


class CommentTests(unittest.TestCase):
    def test_each_compat_comment_names_a_check_with_its_commit_and_each_check_has_its_comments(self):
        found = marks()
        listed = {(c.name, c.commit, f) for c in compat.CHECKS for f in c.files}
        self.assertEqual(found, listed)

    def test_the_fields_maintenance_drops_as_unread_are_read_nowhere(self):
        # Repo review R2: no live release named these; only the list that drops them does.
        from covey.core.jobs import FINISHED_UNREAD_FIELDS
        dead = FINISHED_UNREAD_FIELDS[3:]
        self.assertEqual(dead, ("diff_doc_error", "diff_doc_id", "diff_doc_url", "diff_status", "topic_only",
                                "card_style", "input_tokens_source"))
        users = [f"{path.relative_to(REPO)}:{name}" for path in sorted([*(REPO / "covey").rglob("*.py"),
                                                                         *(REPO / "bin").glob("*.py")])
                 if path.name != "jobs.py" for name in dead if name in path.read_text()]
        self.assertEqual(users, [])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name) / "data" / "harness-app"
        self.state.mkdir(parents=True)
        self.services = Path(self.temp.name) / "data" / "bridge-services"
        self.alive = set()
        # The user's home and crontab the deployment checks read (old-unit, old-bin-names): this test's own.
        self.home = Path(self.temp.name) / "home"
        self.home.mkdir()
        self.crontab = ""
        for patch in (mock.patch.dict(os.environ, {"HOME": str(self.home)}),
                      mock.patch.object(compat.Facts, "crontab", lambda facts: self.crontab)):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, value):
        # Records as older releases left them (fields no writer of this release makes, no updated_at, runs/
        # files of old runners), byte for byte: by hand, not through support/records.py.
        path = self.state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return path

    def register(self, command):
        """The service's manifest, as the Manager keeps it, with this command line."""
        path = self.services / "services" / (compat.service_key(self.state) + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"id": compat.service_key(self.state), "state_dir": str(self.state),
                                    "command": command}))

    def run_report(self, *args):
        out = io.StringIO()
        with mock.patch.object(compat, "runner_alive", lambda run: run.name in self.alive), redirect_stdout(out):
            code = compat.main(["--state", str(self.state), "--service-root", str(self.services), "--json", *args])
        return code, {row["check"]: row for row in json.loads(out.getvalue())}

    def test_an_empty_state_needs_none_of_them(self):
        self.write("../harnesses.json", {"claude": []})
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py", "--state-dir", str(self.state)])
        code, rows = self.run_report()
        self.assertEqual(code, 0)
        self.assertEqual({name: row["verdict"] for name, row in rows.items()},
                         {**{c.name: "可删" for c in compat.CHECKS}, "lock-recheck": "已删",
                          **dict.fromkeys(compat.STALE_CHECKS, "已删"), **dict.fromkeys(compat.CLEANUP_CHECKS, "已删")})

    def test_what_a_deploy_says_is_marked_in_both_outputs_and_runs_alone(self):
        # 弃用预告 (CHANGELOG Deprecated) announced what the first release after RETIRES removes; the batch CLEANUP took it
        # out, and a deploy's pre-check keeps saying it to a deployment that still counts one.
        self.assertEqual((compat.RETIRES, compat.DEPRECATED), ("0.2.0", ()))
        self.assertEqual({check.name for check, batch in compat.REMOVED if batch == compat.CLEANUP}, set(compat.CLEANUP_CHECKS))
        self.write("../harnesses.json", {"claude": []})
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py"])
        _, rows = self.run_report()
        self.assertEqual({name: row["deprecated"] for name, row in rows.items() if row["deprecated"]},
                         dict.fromkeys(compat.CLEANUP_CHECKS, "已删（0.2.0 之后）"))
        _, rows = self.run_report("--deprecated")
        self.assertEqual(list(rows), list(compat.CLEANUP_CHECKS))
        out = io.StringIO()
        with mock.patch.object(compat, "runner_alive", lambda run: False), redirect_stdout(out):
            compat.main(["--state", str(self.state), "--service-root", str(self.services), "--deprecated"])
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), len(compat.CLEANUP_CHECKS))
        self.assertTrue(all(line.endswith("\t0.2.0 之后删\t已删（0.2.0 之后）") for line in lines), lines)
        self.assertIn("已删\tlocal-state\tcore/paths.py (43e99b4)\t0\t0.2.0 之后删\t已删（0.2.0 之后）", lines)

    def test_the_deployment_s_old_names_are_counted_where_it_still_starts_them(self):
        _, rows = self.run_report()
        self.assertEqual((rows["old-bin-names"]["verdict"], rows["old-bin-names"]["count"]), ("不知道", None))
        self.register(["/absolute/python3", "-B", "/absolute/release/bin/lark_harness_bridge.py", "--state-dir", "/s"])
        self.crontab = "@reboot cd / && /absolute/python3 -B /absolute/release/bin/bridge_service.py --root /r run\n"
        unit = self.home / ".config" / "systemd" / "user" / "lark-bridge-manager.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nExecStart=/absolute/python3 -B /absolute/release/bin/covey_service.py --root /r run\n")
        boot = self.home / ".config" / "lark-bridge-service" / "boot.json"
        boot.parent.mkdir(parents=True)
        boot.write_text(json.dumps({"command": ["/absolute/python3", "/absolute/release/bin/covey_service.py"]}))
        _, rows = self.run_report()
        self.assertEqual((rows["old-unit"]["verdict"], rows["old-unit"]["count"], rows["old-unit"]["detail"]),
                         ("已删但还有数据要它", 1, str(unit)))
        self.assertEqual((rows["old-bin-names"]["count"], rows["old-bin-names"]["detail"]),
                         (2, "服务命令行：lark_harness_bridge.py；crontab：bridge_service.py"))
        self.crontab = None
        self.assertEqual(self.run_report()[1]["old-bin-names"]["verdict"], "不知道")
        self.crontab = ""
        unit.unlink()
        self.register(["/absolute/python3", "-B", "/absolute/release/bin/covey_bridge.py"])
        _, rows = self.run_report()
        self.assertEqual({name: rows[name]["count"] for name in ("old-unit", "old-bin-names")},
                         {"old-unit": 0, "old-bin-names": 0})
        # A personal extension (<data home>/extensions/) that imports the old package name or patches a name under it.
        mine = self.state.parent / "extensions" / "mine" / "covey_mine"
        mine.mkdir(parents=True)
        (mine / "hook.py").write_text("from harness_bridge.core import state\n")
        (mine / "test_hook.py").write_text("import covey\npatch = mock.patch('harness_bridge.app.topics.now')\n")
        (mine / "fine.py").write_text("import covey  # harness_bridge_x\nname = 'harness_bridge'\n")
        (mine / "node_modules").mkdir()
        (mine / "node_modules" / "x.py").write_text("import harness_bridge\n")
        row = self.run_report()[1]["old-package-import"]
        self.assertEqual((row["verdict"], row["count"], row["detail"]),
                         ("已删但还有数据要它", 2, f"{mine / 'hook.py'} {mine / 'test_hook.py'}"))

    def test_an_enabled_extension_naming_a_retired_hook_is_counted(self):
        self.assertEqual(self.run_report()[1]["retired-hooks"]["verdict"], "不知道")  # No manifest: no release.
        release = self.release("aaaaaaa4-bbbbbbb4")
        (release / "bin").mkdir()
        (release / "extensions").mkdir()
        (release / "extensions" / "enabled").write_text("covey_ext\n")
        folder = release / "extensions" / "covey_ext"
        folder.mkdir()
        (folder / "manifest.py").write_text("HOOKS = {'dashboard_entry': 'covey_ext.entry', 'claude_turn': 'covey_ext.t'}\n")
        self.register(["/absolute/python3", "-B", str(release / "bin" / "covey_bridge.py")])
        row = self.run_report()[1]["retired-hooks"]
        self.assertEqual((row["verdict"], row["count"], row["detail"]), ("已删但还有数据要它", 1, "covey_ext：dashboard_entry"))
        (folder / "manifest.py").write_text("HOOKS = {'claude_turn': 'covey_ext.t'}\n")
        self.assertEqual(self.run_report()[1]["retired-hooks"]["count"], 0)
        (folder / "manifest.py").write_text("HOOKS = dict(claude_turn='covey_ext.t')\n")
        row = self.run_report()[1]["retired-hooks"]
        self.assertEqual((row["verdict"], row["detail"]), ("不知道", "读不到扩展的 HOOKS：covey_ext"))

    def test_a_harness_config_it_cannot_read_leaves_its_checks_unknown(self):
        # The service's --harness-config can be anywhere: none next to the state directory is not none at all.
        _, rows = self.run_report()
        self.assertEqual({name: (row["verdict"], row["count"]) for name, row in rows.items()
                          if name in ("removed-options", "local-state")},
                         {"removed-options": ("不知道", None), "local-state": ("不知道", None)})
        config = self.write("../elsewhere/bridge.json", {"claude": ["--traex-site", "i18n-tt"]})
        _, rows = self.run_report("--harness-config", str(config))
        self.assertEqual((rows["removed-options"]["verdict"], rows["removed-options"]["count"]), ("还要留", 1))
        self.assertEqual(rows["local-state"]["verdict"], "已删")

    def test_codex_transport_is_counted_where_codex_options_are_parsed(self):
        # Codex is the default Harness: its options come from the service's command line, copied into each task
        # runner's handoff; harnesses.json's "codex" entry is never read, so it does not keep the option.
        self.write("../harnesses.json", {"codex": ["--codex-transport", "app-server"]})
        row = self.run_report()[1]["codex-transport"]
        self.assertEqual((row["verdict"], row["count"]), ("不知道", None))
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py"])
        row = self.run_report()[1]["codex-transport"]
        self.assertEqual((row["verdict"], row["count"]), ("已删", 0))
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py", "--codex-transport=app-server"])
        self.write("runs/old/handoff.json", {"argv": ["--codex-transport", "app-server", "--state-dir", "/absolute/state"]})
        self.write("runs/old/runner.json", {"release": "/absolute/releases/old"})
        self.write("runs/new/handoff.json", {"argv": ["--state-dir", "/absolute/state"]})
        self.write("runs/new/runner.json", {"release": "/absolute/releases/new"})
        self.write("runs/ended/handoff.json", {"argv": ["--codex-transport", "app-server"]})
        self.alive = {"old", "new"}
        row = self.run_report()[1]["codex-transport"]
        self.assertEqual((row["verdict"], row["count"], row["detail"]), ("已删但还有数据要它", 2, "服务命令行、任务进程 old"))

    def test_each_check_counts_the_records_that_need_it(self):
        self.write("topics/t1/topic.json", {"harness_id": "neeko"})
        self.write("topics/t2/topic.json", {"harness_id": "codex-w"})
        self.write("topics/t3/topic.json", {"harness_id": "claude"})
        self.write("topics/t4/topic.json", {"harness_id": "doubao"})  # A Harness, then a provider; both removed.
        self.write("topics/t5/topic.json", {"harness_id": "claude", "model": "traex/meilin/claude-opus-5-5"})
        self.write("topics/t6/topic.json", {"harness_id": "claude", "model": "claude-opus-5-5"})
        # Frozen by core/migrate.py retired-topics: refused as frozen, so neither needs the migration any more.
        self.write("topics/t7/topic.json", {"harness_id": "neeko", "retired": "harness"})
        self.write("topics/t8/topic.json", {"harness_id": "claude", "model": "kiro-shared/claude-opus-5-5", "retired": "provider"})
        # A "doubao:" key of the Harness is on no menu, so skipped without any code.
        self.write("launch-defaults/chat.json", {"model_choice": "doubao:claude-opus-5-5"})
        self.write("launch-defaults/other.json", {"model_choice": "claude:doubao/claude-opus-5-5"})
        self.write("launch-defaults.json", {"model_choice": "codex:magpie/gpt-x"})  # The latest anywhere.
        self.write("model-usage.json", {"events": [{"model": "doubao:claude-opus-5-5"}, {"model": "claude:opus"},
                                                   {"model": "claude:kiro-shared/claude-opus-5-5"}]})
        self.write("launch-forms/old.json", {"schema_version": 2})
        self.write("launch-forms/split.json", {"schema_version": 3, "split_config": True})
        self.write("launch-forms/new.json", {"schema_version": 3})
        self.write("jobs/a.json", {"key": "a", "tool_steps": {"s": {"started": 1}}, "updated_at": "2026-10-19T01"})
        self.write("jobs/b.json", {"key": "b", "tool_steps": {"s": {"started": 1}}})
        self.write("traces/b.jsonl", "")
        self.write("jobs/c.json", {"key": "c", "trace_snapshot": {"steps": {}}})
        self.write("traces/c.jsonl.gz", "")
        self.write("jobs/d.json", {"key": "d", "card_id": "card", "updated_at": "2026-10-21T02"})
        self.write("jobs/e.json", {"key": "e", "card_id": "card", "card_sequence": 7})
        self.write("jobs/f.json", {"key": "f", "card_id": "card", "card_sequence": 1, "created_at": "2026-11-03T10:00Z"})
        self.write("jobs/g.json", {"key": "g", "card_id": "card", "card_sequence": 1, "created_at": "2026-11-05T01:00Z"})
        self.write("jobs/h.json", {"key": "h", "backend": "doubao"})
        self.write("proxy/panels/old.json", {"view": {"found": {"query": "q"}, "lookup": None}})
        self.write("proxy/panels/new.json", {"view": {"found": None, "lookup": {"id": "x"}}})
        self.write("proxy/panels/latest.json", {"token": "new"})
        self.write("../harnesses.json", {"maso": ["--maso-python", "/code/.local-state/maso-runtime/venv/bin/python"],
                                         "claude": ["--claude-transport", "stream-json", "--traex-ppe-env", "ppe_trae_eval",
                                                    "--traex-site=i18n-tt"],
                                         "codex": ["--codex-transport", "app-server"], "dsh": ["--dsh-cmd", "dsh"]})
        self.write("jobs/l.json", {"key": "l", "auto_retry_state": "pending"})
        self.write("jobs/m.json", {"key": "m", "auto_retry_state": "pending", "auto_retry_kind": "incomplete"})
        # A policy stop writes "cancelled" without a kind today, and kind_of never reads it.
        self.write("jobs/n.json", {"key": "n", "status": "cancelled", "policy_guard_finalized": True,
                                   "auto_retry_state": "cancelled", "session_id": "s"})
        self.write("job-diffs/x/diff.json", {"files": [{"path": "a", "diff_text": "+a"}]})
        self.write("job-diffs/y/diff.json", {"files": [{"path": "a"}]})
        self.write("switch-forms/old.json", {"token": "old", "selected_model": "claude:opus"})
        self.write("switch-forms/new.json", {"token": "new", "selected_workspace": "w"})
        self.write("switch-forms/home.json", {"token": "home", "no_place": True})  # Drawn since the home start: current.
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py"])
        _, rows = self.run_report()
        counts = {name: (row["verdict"], row["count"]) for name, row in rows.items()}
        self.assertEqual(counts["retired-harness"], ("还要留", 3))
        self.assertEqual(rows["retired-harness"]["detail"], "codex-w 1、doubao 1、neeko 1")
        # Taken out for 已失效 (旧卡统一回已失效): no record needs them, the old ones are said in the detail.
        self.assertEqual((counts["retired-launch-form"], rows["retired-launch-form"]["detail"]),
                         (("已删", 0), "2 条旧启动卡，点了回已失效"))
        self.assertEqual(counts["embedded-trace"], ("已删但还有数据要它", 1))
        self.assertEqual(rows["embedded-trace"]["detail"], "最新一条 2026-10-19")
        self.assertEqual(counts["card-sequence-floor"], ("还要留", 1))
        self.assertEqual(counts["local-state"], ("已删但还有数据要它", 1))
        self.assertEqual((counts["panel-lookup"], rows["panel-lookup"]["detail"]), (("已删", 0), "1 条旧代答设置卡，点了回已失效"))
        # d and e have no created_at: older.
        self.assertEqual((counts["trace-pages"], rows["trace-pages"]["detail"]),
                         (("已删", 0), "3 条带翻页按钮的旧任务卡，点了回已失效"))
        self.assertEqual(counts["retired-provider"], ("还要留", 4))
        self.assertEqual(rows["retired-provider"]["detail"], "话题 1、启动默认 2、最近选择 1")
        # Claude's options of removed code still passed: its transport's (ab0ce25) and the TRAE provider's; the
        # "codex" entry is never read, so it is not counted.
        self.assertEqual(counts["removed-options"], ("还要留", 3))
        self.assertEqual(rows["removed-options"]["detail"], "harnesses.json 里 --claude-transport 1、--traex-* 2")
        self.assertEqual((counts["doubao-jobs"], rows["doubao-jobs"]["detail"]), (("已删", 0), "1 条豆包任务记录的任务卡，点了回已失效"))
        self.assertEqual(counts["auto-retry-kind"], ("已删但还有数据要它", 1))
        self.assertEqual(counts["fat-diff-index"], ("已删但还有数据要它", 1))
        self.assertEqual((counts["switch-form-fields"], rows["switch-form-fields"]["detail"]),
                         (("已删", 0), "1 条旧换配置卡，点了回已失效"))
        self.assertEqual({row["removed"] for name, row in rows.items() if name in compat.STALE_CHECKS}, {compat.STALE})

    def release(self, name, files=None, manifest=None):
        """A release directory as scripts/assemble_release.py makes one: its covey/ files and RELEASE_MANIFEST."""
        root = Path(self.temp.name) / "releases" / name
        for file, text in (files or {}).items():
            (root / "covey" / file).parent.mkdir(parents=True, exist_ok=True)
            (root / "covey" / file).write_text(text)
        root.mkdir(parents=True, exist_ok=True)
        if manifest:
            (root / "RELEASE_MANIFEST").write_text(manifest)
        return root

    def test_a_release_is_placed_by_its_core_commit_then_by_the_mark_of_the_check(self):
        # The live releases are <core 8>-<extensions 8>, and the commits of the marks are from before the repository was
        # re-rooted (2026-11-14): git places none of them, the release's own code does (the mark is there from that commit on).
        new = self.release("aaaaaaa1-bbbbbbb1", {"app/runner_ipc.py": "# compat(b20cfed): old runners; retire when …\n"})
        old = self.release("aaaaaaa2-bbbbbbb2", {"app/runner_ipc.py": "def steer(): pass\n"})
        self.write("runs/new/runner.json", {"release": str(new)})
        self.write("runs/ended/runner.json", {"release": str(old)})
        self.alive = {"new"}
        row = self.run_report()[1]["steer-refused"]
        self.assertEqual((row["verdict"], row["count"]), ("已删", 0))
        self.write("runs/old/runner.json", {"release": str(old)})
        self.alive = {"new", "old"}
        row = self.run_report()[1]["steer-refused"]
        self.assertEqual((row["verdict"], row["count"], row["detail"]), ("已删但还有数据要它", 1, "任务进程 old"))
        self.write("runs/odd/runner.json", {"release": "/somewhere/a-worktree"})
        self.alive.add("odd")
        row = self.run_report()[1]["steer-refused"]
        self.assertEqual((row["verdict"], row["detail"]), ("不知道", "不知道这些任务进程的 release：odd"))
        # A release with the code of the batch that took it out: the mark is gone and git does not place the old commit,
        # yet it is no older one.
        after = self.release("aaaaaaa8-bbbbbbb8", {"app/runner_ipc.py": "def steer(): pass\n",
                                                   "core/memstore.py": "def import_legacy(state_dir): pass\n"})
        for name in ("new", "old", "odd"):
            (self.state / "runs" / name / "runner.json").write_text(json.dumps({"release": str(after)}))
        rows = self.run_report()[1]
        self.assertEqual({name: (rows[name]["verdict"], rows[name]["count"]) for name in ("steer-refused", "policy-event-runners")},
                         {"steer-refused": ("已删", 0), "policy-event-runners": ("已删", 0)})
        facts = compat.Facts(self.state, REPO, service_root=self.services)
        self.assertIsNone(facts.contains("", "b20cfed", ("app/runner_ipc.py",)))  # None named: not the code where it runs.

    def test_a_release_from_before_app_was_split_is_read_where_it_had_the_file(self):
        # A check names the file where it is now (app/clicks/interaction.py); a release from before the move into app/'s
        # subpackages has it in app/ itself, and is placed by it there, not taken for one whose code is unknown.
        old = self.release("aaaaaaa6-bbbbbbb6", {
            "app/interaction.py": "# compat(dd3ee63): pages; retire when …\n",  # move_modules: keep
            "app/detached.py": "def adopt_runners(): pass\n"})  # move_modules: keep
        new = self.release("aaaaaaa7-bbbbbbb7", {"app/turns/detached.py": "# compat(ff57531): adoption; retire when …\n"})
        facts = compat.Facts(self.state, REPO, service_root=self.services)
        self.assertIs(facts.contains(old, "dd3ee63", ("app/clicks/interaction.py",)), True)
        self.assertIs(facts.contains(old, "ff57531", ("app/turns/detached.py",)), False)
        self.assertIs(facts.contains(new, "ff57531", ("app/turns/detached.py",)), True)
        self.assertIsNone(facts.contains(old, "b20cfed", ("app/runner_ipc.py",)))  # Neither release has the file.
        self.assertEqual(compat.homes("app/turns/detached.py"), ("app/turns/detached.py", "app/detached.py"))  # move_modules: keep
        self.assertEqual(compat.homes("app/runner_ipc.py"), ("app/runner_ipc.py",))  # Never moved.

    def test_the_core_commit_of_a_release(self):
        full = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(compat.release_commit(self.release("98abd6e0-32cc3f7a", manifest=f"core {full}\nextension "
                                                            f"{'f' * 40} covey_ext\n")), full)
        self.assertEqual(compat.release_commit(self.release("98abd6e1-32cc3f7b")), "98abd6e1")
        self.assertEqual(compat.release_commit(self.release(full)), full)
        self.assertIsNone(compat.release_commit(self.release("a-worktree")))

    def test_git_places_a_release_whose_core_commit_it_has(self):
        try:
            head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                                  check=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            self.skipTest("needs the repository's history")
        facts = compat.Facts(self.state, REPO, service_root=self.services)
        self.assertTrue(facts.contains(self.release(f"{head[:8]}-bbbbbbbb"), head))  # No mark asked for: git said.

    def extension(self, release, package, harnesses):
        folder = release / "extensions" / package
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.py").write_text(f"HARNESSES = {harnesses!r}\n")

    def test_the_harnesses_of_the_extensions_the_service_s_release_enables_are_not_retired(self):
        # Run from the core's checkout the script knows no extension: the service's release says which it enables.
        release = self.release("aaaaaaa3-bbbbbbb3")
        (release / "bin").mkdir()
        (release / "extensions").mkdir()
        (release / "extensions" / "enabled").write_text("# The deployment's extensions.\ncovey_ext\n")
        self.extension(release, "covey_ext", {"extharness": {"module": "covey_ext.bridge", "store": "Store"}})
        self.extension(release, "covey_off", {"offharness": {"module": "covey_off.bridge", "store": "Store"}})
        self.write("topics/t1/topic.json", {"harness_id": "extharness"})
        self.write("topics/t2/topic.json", {"harness_id": "offharness"})  # Its package is there, not enabled.
        self.write("topics/t3/topic.json", {"harness_id": "neeko"})
        self.write("runs/ext/handoff.json", {"harness": "extharness"})
        self.alive = {"ext"}
        _, rows = self.run_report()
        self.assertEqual((rows["retired-harness"]["count"], rows["retired-harness"]["detail"]), (3, "extharness 1、"
                         "neeko 1、offharness 1；读不到服务清单里的 release，只认这个检出启用的扩展的 Harness"))
        self.register(["/absolute/python3", "-B", str(release / "bin" / "covey_bridge.py")])
        _, rows = self.run_report()
        self.assertEqual((rows["retired-harness"]["count"], rows["retired-harness"]["detail"]), (2, "neeko 1、offharness 1"))
        self.assertEqual((rows["removed-harness-runners"]["verdict"], rows["removed-harness-runners"]["count"]), ("已删", 0))
        # The data home's choices (bin/covey_plugins.py) over the release's list, as the Bridge reads them.
        data = self.state.parent
        (data / "extensions").mkdir()
        (data / "extensions" / "enabled").write_text("-covey_ext\n+covey_off\n")
        path = self.services / "services" / (compat.service_key(self.state) + ".json")
        path.write_text(json.dumps({**json.loads(path.read_text()), "environment": {"LARK_BRIDGE_DATA_HOME": str(data)}}))
        _, rows = self.run_report()
        self.assertEqual(rows["retired-harness"]["detail"], "extharness 1、neeko 1")
        self.assertEqual((rows["removed-harness-runners"]["count"], rows["removed-harness-runners"]["detail"]), (1, "ext"))
        (release / "extensions" / "covey_off" / "manifest.py").write_text("HARNESSES = dict(offharness={})\n")
        _, rows = self.run_report()
        self.assertEqual(rows["retired-harness"]["detail"], "extharness 1、neeko 1、offharness 1；读不到扩展 covey_off 的 Harness")

    def test_a_live_runner_of_a_removed_harness_fails_the_report(self):
        self.write("runs/gone/handoff.json", {"harness": "neeko"})
        self.write("runs/here/handoff.json", {"harness": "claude"})
        self.write("runs/ended/handoff.json", {"harness": "neeko"})
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py"])
        self.alive = {"gone", "here"}
        row = self.run_report()[1]["removed-harness-runners"]
        self.assertEqual((row["verdict"], row["count"], row["detail"]), ("已删但还有数据要它", 1, "gone"))

    def test_a_runner_of_a_release_from_before_a_records_shape_fails_the_report(self):
        # The removed stale-card branches (旧卡统一回已失效) rest on no live runner still drawing the old shape.
        locks = {"core/locks.py": "def _same_file(): pass\n"}  # Not a runner the lock re-check's removal needs.
        new = self.release("aaaaaaa3-bbbbbbb3", {"app/clicks/interaction.py": "# compat(dd3ee63): pages; retire when …\n", **locks})
        old = self.release("aaaaaaa4-bbbbbbb4", {"app/clicks/interaction.py": "def show_trace_page(): pass\n", **locks})
        self.write("runs/new/runner.json", {"release": str(new)})
        self.alive = {"new"}
        code, rows = self.run_report()
        self.assertEqual((code, rows["trace-pages"]["verdict"], rows["trace-pages"]["count"]), (0, "已删", 0))
        self.write("runs/old/runner.json", {"release": str(old)})
        self.alive = {"new", "old"}
        code, rows = self.run_report()
        self.assertEqual((code, rows["trace-pages"]["verdict"], rows["trace-pages"]["detail"]),
                         (1, "已删但还有数据要它", "任务进程 old"))
        self.write("runs/odd/runner.json", {"release": "/somewhere/a-worktree"})
        self.alive.add("odd")
        code, rows = self.run_report()
        self.assertEqual((rows["trace-pages"]["verdict"], rows["trace-pages"]["count"]), ("不知道", None))
        # A release with this batch's code: the mark is gone and git does not place the old commit, yet it draws no page
        # control (not taken for an older one).
        after = self.release("aaaaaaa5-bbbbbbb5", {"app/clicks/interaction.py": "def interaction_action(): pass\n",
                                                   "app/card_actions.py": "def tell_stale(messenger): pass\n", **locks})
        for name in ("new", "old", "odd"):
            (self.state / "runs" / name / "runner.json").write_text(json.dumps({"release": str(after)}))
        code, rows = self.run_report()
        self.assertEqual((code, rows["trace-pages"]["verdict"], rows["trace-pages"]["count"]), (0, "已删", 0))
        self.assertEqual({rows[name]["count"] for name in compat.STALE_CHECKS}, {0})

    def test_a_runner_without_the_lock_recheck_fails_the_report(self):
        # The condition the lock re-check's removal rests on (repo review R2): no such runner alive.
        release = Path(self.temp.name) / "releases" / "af89642"
        (release / "covey" / "core").mkdir(parents=True)
        (release / "covey" / "core" / "locks.py").write_text("def _open_locked(self): pass\n")
        self.write("runs/k/runner.json", {"release": str(release)})
        self.alive = {"k"}
        code, rows = self.run_report()
        self.assertEqual((code, rows["lock-recheck"]["verdict"], rows["lock-recheck"]["count"]),
                         (1, "已删但还有数据要它", 1))

    def test_the_report_only_reads(self):
        self.write("topics/t1/topic.json", {"harness_id": "neeko"})
        self.write("jobs/a.json", {"key": "a", "tool_steps": {}, "card_id": "c"})
        self.write("runs/k/runner.json", {"release": "/nowhere"})
        self.register(["/absolute/python3", "/absolute/bin/lark_bridge.py"])
        self.alive = {"k"}

        def snapshot():
            root = self.state.parent
            return sorted((str(p.relative_to(root)), p.stat().st_mtime_ns, p.stat().st_size)
                          for p in root.rglob("*"))
        before = snapshot()
        out = io.StringIO()
        with mock.patch.object(compat, "runner_alive", lambda run: True), redirect_stdout(out):
            compat.main(["--state", str(self.state), "--service-root", str(self.services)])
        self.assertEqual(snapshot(), before)
        self.assertIn("还要留\tretired-harness\tcore/migrate.py (d3aaeb6)\t1\tneeko 1", out.getvalue())
        self.assertEqual(os.listdir(self.state / "jobs"), ["a.json"])


if __name__ == "__main__":
    unittest.main()
