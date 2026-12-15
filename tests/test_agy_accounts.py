"""Several Google accounts for Antigravity (backends/agy/accounts.py): each account a HOME of its own that shares the
conversations, the turn starting on its group's active account and going on in the same conversation on the next one
when /usage shows its group spent; an account signed out held out until it signs in again, one /usage says nothing of
not taken for signed out, the switch under a lock, the page's snapshots made from the state alone."""
from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from covey.backends.agy import accounts as agy_accounts, bridge as agy_bridge
from covey.backends.agy.bridge import AntigravityBackend
from covey.core import extensions
from covey.core.harness import RunCallbacks, RunInputs, RunRequest
from support import FIXTURES, make_context

agy_homes = agy_accounts.homes
quota = agy_accounts.quota

RUN = "33333333-3333-4333-8333-333333333333"
SID = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
WRAPPER = '''import json, os, runpy, sys
args = sys.argv[1:]
own = os.path.join(os.environ.get("HOME", ""), ".gemini", "antigravity-cli")
cli = os.path.dirname(os.path.realpath(os.path.join(own, "antigravity-oauth-token")))
if args == ["-p", "/usage", "--output-format", "json"]:
    with open(os.environ["FAKE_PROBES"], "a") as probes:
        probes.write(cli + "\\n")
    if os.path.exists(os.path.join(own, "conversations")):
        with open(os.environ["FAKE_PROBES"] + ".saw", "a") as saw:
            saw.write(os.path.realpath(os.path.join(own, "conversations")) + "\\n")
    usage = json.loads(os.environ.get("FAKE_USAGE", "{}")).get(cli)
    if usage is None:
        print("error: Eligibility check failed", file=sys.stderr); sys.exit(1)
    print(json.dumps(usage)); sys.exit(0)
spent = json.loads(os.environ.get("FAKE_SPENT", "{}")).get(cli)
if spent:
    os.environ["FAKE_AGY_SPENT"] = spent
sys.argv = [os.environ["FAKE_AGY_STREAM"], *args]
runpy.run_path(os.environ["FAKE_AGY_STREAM"], run_name="__main__")
'''
GEMINI = "Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Orchestrator (Carbon), Gemini 3.8 Flash"
THIRD = "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B"


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def usage(gemini_5h=1.0, gemini_week=1.0, third_5h=1.0, reset_5h=None, reset_week=None, extra=()):
    now = time.time()
    reset_5h, reset_week = reset_5h or now + 3 * 3600, reset_week or now + 5 * 86400

    def bucket(key, window, left, reset):
        return {"id": f"{key}-{window}", "name": "Five Hour Limit Remaining" if window == "5h" else
                "Weekly Limit Remaining", "window": window, "remaining_fraction": left, "reset_time": iso(reset)}
    return {"conversation_id": "", "status": "SUCCESS", "response": "Gemini Models\t...", "command": {"name": "usage",
            "data": {"description": "Within each group, models share a weekly limit and a 5-hour limit.", "groups": [
                {"name": "Gemini Models", "description": GEMINI,
                 "buckets": [bucket("gemini", "weekly", gemini_week, reset_week),
                             bucket("gemini", "5h", gemini_5h, reset_5h)]},
                {"name": "Claude and GPT models", "description": THIRD,
                 "buckets": [bucket("3p", "weekly", 1, 0), bucket("3p", "5h", third_5h, reset_5h)]}, *extra]}}}


def parse_usage(text):
    found = agy_accounts.buckets(text)
    return None if found is None else {key: agy_accounts.tightest(group) for key, group in found.items()}


class HomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.real, self.own = self.root / "home", self.root / "accounts" / "b"
        cli = self.real / ".gemini" / "antigravity-cli"
        (cli / "conversations").mkdir(parents=True)
        (cli / "conversations" / "c1.db").write_text("main's")
        (cli / "antigravity-oauth-token").write_text("fake-main-login")
        (self.real / ".gemini" / "config").mkdir()
        (self.real / ".gemini" / "config" / "GEMINI.md").write_text("rules")
        (self.real / ".config" / "git").mkdir(parents=True)
        (self.real / ".config" / "antigravity").mkdir()
        (self.real / ".ssh").mkdir()
        (self.real / ".gitconfig").write_text("[user]\n")

    def test_an_account_shares_the_conversations_and_keeps_what_it_had_aside(self):
        own_cli = self.own / ".gemini" / "antigravity-cli"
        (own_cli / "conversations").mkdir(parents=True)
        (own_cli / "conversations" / "c2.db").write_text("its own")
        (own_cli / "brain").mkdir()
        moved = agy_homes.prepare(self.own, self.real)
        real_cli = self.real / ".gemini" / "antigravity-cli"
        for name in agy_homes.SHARED:
            self.assertTrue((own_cli / name).is_symlink(), name)
            self.assertEqual(os.readlink(own_cli / name), str(real_cli / name))
            self.assertTrue((real_cli / name).is_dir(), name)
        self.assertEqual((own_cli / "conversations" / "c1.db").read_text(), "main's")
        aside, = moved
        self.assertEqual((Path(aside) / "c2.db").read_text(), "its own")
        self.assertEqual(len(list(own_cli.glob("brain.own-*"))), 0)
        self.assertTrue((self.own / ".config" / "antigravity").is_dir())
        self.assertEqual(agy_homes.prepare(self.own, self.real), [])
        fresh = self.root / "new-accounts" / "c"
        agy_homes.prepare(fresh, self.real)
        for path in (fresh.parent, fresh, fresh / ".gemini", fresh / ".gemini" / "antigravity-cli", fresh / ".config"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700, path)

    def test_a_home_links_the_real_one_but_the_accounts_login(self):
        with agy_homes.AccountHome(self.root / "tmp", self.real, self.own) as home:
            self.assertEqual(home.parent, self.root / "tmp")
            self.assertEqual(os.readlink(home / ".ssh"), str(self.real / ".ssh"))
            self.assertEqual(os.readlink(home / ".gitconfig"), str(self.real / ".gitconfig"))
            gemini, config = home / ".gemini", home / ".config"
            self.assertTrue(gemini.is_dir() and not gemini.is_symlink())
            self.assertEqual(os.readlink(gemini / "config"), str(self.real / ".gemini" / "config"))
            self.assertEqual(os.readlink(gemini / "antigravity-cli"), str(self.own / ".gemini" / "antigravity-cli"))
            self.assertEqual(os.readlink(config / "git"), str(self.real / ".config" / "git"))
            self.assertEqual(os.readlink(config / "antigravity"), str(self.own / ".config" / "antigravity"))
            cli = gemini / "antigravity-cli"
            (cli / "token.tmp").write_text("fake-b-login")
            os.replace(cli / "token.tmp", cli / "antigravity-oauth-token")
            self.assertEqual((cli / "conversations" / "c1.db").read_text(), "main's")
        self.assertFalse(home.exists())
        self.assertEqual((self.own / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").read_text(),
                         "fake-b-login")
        self.assertEqual((self.real / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").read_text(),
                         "fake-main-login")
        self.assertEqual((self.real / ".gemini" / "config" / "GEMINI.md").read_text(), "rules")
        self.assertTrue(agy_homes.signed_in(self.own))

    def test_agy_as_runs_agy_as_the_account_and_lists_the_accounts(self):
        record = self.root / "agy-as.json"
        script = self.root / "fake_agy.py"
        script.write_text("import json, os, sys\n"
                          "json.dump({'args': sys.argv[1:], 'home': os.environ['HOME'], 'cli': os.path.realpath("
                          "os.path.join(os.environ['HOME'], '.gemini', 'antigravity-cli'))}, open(sys.argv[1], 'w'))\n"
                          "sys.exit(7)\n")
        env = {"HOME": str(self.real), "AGY_ACCOUNTS_DIR": str(self.root / "accounts"), "AGY_CMD": sys.executable}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err), \
                mock.patch("signal.signal"):
            self.assertEqual(agy_homes.main(["b", str(script), str(record), "-p", "x"]), 7)
            self.assertIn("还没有登录", err.getvalue())
            self.assertEqual(agy_homes.main(["--list"]), 0)
            self.assertEqual(agy_homes.main(["../x"]), 2)
        seen = json.loads(record.read_text())
        self.assertEqual(seen["args"], [str(record), "-p", "x"])
        self.assertEqual(seen["cli"], str((self.own / ".gemini" / "antigravity-cli").resolve()))
        self.assertFalse(Path(seen["home"]).exists())
        self.assertEqual(Path(seen["home"]).parent, self.root / "accounts" / ".homes")
        self.assertEqual(out.getvalue().split("\t")[:2], ["b", "未登录"])


class ReadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "agy-accounts.json"
        patcher = mock.patch.dict(os.environ, {agy_accounts.ACCOUNTS_CONFIG_ENV: str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, value):
        self.path.write_text(json.dumps(value, ensure_ascii=False))

    def test_the_configuration_is_off_until_written_and_says_what_is_wrong(self):
        self.assertEqual(agy_accounts.load(), [])
        self.write({"accounts": [{"name": "主号"}, {"name": "副号", "home": "/absolute/b"}]})
        self.assertEqual(agy_accounts.load(), [agy_accounts.Account("主号", None),
                                               agy_accounts.Account("副号", Path("/absolute/b"))])
        self.write({"enabled": False, "accounts": [{"name": "主号"}, {"name": "副号", "home": "/absolute/b"}]})
        self.assertEqual(agy_accounts.load(), [])
        self.write({"accounts": [{"name": "主号"}]})
        self.assertEqual(agy_accounts.load(), [])
        self.write({"accounts": [{"name": "主号"}, {"name": "副号", "home": "/absolute/b", "enabled": False}]})
        self.assertEqual(agy_accounts.load(), [])
        self.assertFalse(agy_accounts.configured())
        for bad in ({"accounts": [{"name": "a"}, {"name": "a", "home": "/b"}]},
                    {"accounts": [{"name": "a"}, {"name": "b", "home": "relative"}]},
                    {"accounts": [{"name": "a"}, {"name": "b"}]}, {"accounts": "x"}, [1]):
            with self.subTest(bad=bad):
                self.write(bad)
                with self.assertRaises(ValueError):
                    agy_accounts.load()
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            agy_accounts.load()

    def test_usage_reads_each_groups_lowest_bucket_and_when_a_spent_one_resets(self):
        now = time.time()
        found = parse_usage(json.dumps(usage(gemini_5h=0, reset_5h=now + 7200)))
        self.assertEqual(sorted(found), ["3p", "gemini"])
        gemini = found["gemini"]
        self.assertEqual((gemini["left"], gemini["window"], gemini["name"]), (0.0, "5h", "Gemini Models"))
        self.assertAlmostEqual(gemini["reset"], now + 7200, delta=2)
        self.assertEqual((found["3p"]["left"], found["3p"]["reset"]), (1.0, 0.0))
        both = parse_usage(json.dumps(usage(gemini_5h=0, gemini_week=0.005, reset_5h=now + 60,
                                            reset_week=now + 86400)))["gemini"]
        self.assertEqual(both["window"], "weekly")
        for text in ("", "{", json.dumps({"status": "ERROR", "error": "Eligibility check failed"}), "[]"):
            self.assertIsNone(parse_usage(text))

    def test_a_models_group_is_the_one_usage_names_it_in_else_told_from_its_id(self):
        state = self.root / "state"
        (state / "launch-models").mkdir(parents=True)
        (state / "launch-models" / "agy.json").write_text(json.dumps({"models": {
            "gemini-pro-orchestrator": {"display_name": "Orchestrator (Carbon)"},
            "claude-opus-5-5": {"display_name": "Claude Opus 5.5"}}}))
        groups = parse_usage(json.dumps(usage()))
        self.assertEqual(agy_accounts.group_of(state, "gemini-pro-orchestrator", groups), "gemini")
        self.assertEqual(agy_accounts.group_of(state, "claude-opus-5-5", groups), "3p")
        self.assertEqual(agy_accounts.group_of(state, "gpt-oss-120b"), "3p")
        self.assertEqual(agy_accounts.group_of(state, ""), "gemini")

    def test_a_turn_starts_on_the_active_account_unless_it_is_held_out(self):
        main, b = agy_accounts.Account("主号", None), agy_accounts.Account("副号", self.root / "b")
        (self.root / "b" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        accounts, now = [main, b], time.time()
        self.assertEqual(agy_accounts.pick({}, accounts, "gemini", now), main)
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "gemini", now), main)
        (self.root / "b" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "3p", now), b)
        self.assertEqual(agy_accounts.pick({"active": {"gemini": "副号"}}, accounts, "3p", now), main)
        spent = {"active": "副号", "spent": {"副号": {"gemini": now + 60}}}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), main)
        self.assertEqual(agy_accounts.pick(spent, accounts, "3p", now), b)
        spent["spent"]["主号"] = {"gemini": now + 30}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), main)
        spent["paused"] = {"主号": now}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), b)
        spent = {"active": "副号", "paused": {"副号": now}, "login": {"主号": now + 60}}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"login": {"主号": now + 60}}, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"paused": {"主号": now}}, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"only": "主号", "spent": {"主号": {"gemini": now + 60}}}, accounts, "gemini",
                                           now), main)


class RankTests(unittest.TestCase):
    """T1153: how the accounts stand by their last /usage reads, what ``pick`` takes when the active one is held out."""

    def test_an_accounts_standing_counts_a_bucket_reset_since_full_and_a_window_not_started_as_never(self):
        now, a = time.time(), agy_accounts.Account("副号", None)

        def state(*buckets):
            return {"usage": {"副号": {"at": now - 7200, "groups": {"gemini": {"buckets": [
                {"window": w, "left": left, "reset": reset} for w, left, reset in buckets]}}}}}
        never = agy_accounts.NEVER
        self.assertEqual(agy_accounts.standing({}, a, "gemini", now), (None, never))
        self.assertEqual(agy_accounts.standing(state(("5h", 0.4, now + 600), ("weekly", 0.7, now + 86400)), a,
                                               "gemini", now), (0.4, now + 600))
        self.assertEqual(agy_accounts.standing(state(("5h", 0.0, now - 60)), a, "gemini", now), (1.0, never))
        self.assertEqual(agy_accounts.standing(state(("5h", 1.0, 0)), a, "gemini", now), (1.0, never))
        self.assertEqual(agy_accounts.standing(state(("weekly", 1.0, now + 7 * 86400)), a, "gemini", now), (1.0, never))
        self.assertEqual(agy_accounts.standing(state(("5h", 0.4, now + 600)), a, "3p", now), (None, never))
        self.assertEqual(agy_accounts.rank(state(("5h", 0.08, now + 60)), a, "gemini", now), (1, now + 60))
        self.assertEqual(agy_accounts.standing_words(state(("5h", 0.534, now + 600)), a, "gemini", now),
                         f"（剩 53%，{agy_accounts.when(now + 600, now)} 重置）")
        self.assertEqual(agy_accounts.standing_words(state(("5h", 0.8, 0)), a, "gemini", now), "（剩 80%）")

    def test_a_turn_whose_active_account_is_held_starts_on_the_one_whose_quota_resets_soonest(self):
        with tempfile.TemporaryDirectory() as temp:
            root, now = Path(temp).resolve(), time.time()
            accounts = [agy_accounts.Account("主号", None), agy_accounts.Account("副号", root / "b"),
                        agy_accounts.Account("副号2", root / "c")]
            for name in ("b", "c"):
                (root / name / ".gemini" / "antigravity-cli").mkdir(parents=True)
                (root / name / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")

            def read(left, reset):
                return {"at": now - 600, "groups": {"gemini": {"buckets": [{"window": "5h", "left": left, "reset": reset}]}}}
            state = {"active": {"gemini": "主号"}, "spent": {"主号": {"gemini": now + 600}},
                     "usage": {"副号": read(1.0, now + 5 * 3600), "副号2": read(0.5, now + 2 * 3600)}}
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号2")
            state["usage"]["副号2"] = read(0.05, now + 2 * 3600)
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号")
            state["usage"].pop("副号")
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号2")


def _in_process_agy_probe(command, home, cwd, environ):
    """In-process equivalent of agy_accounts.probe() against WRAPPER: exercises ScratchHome + FAKE_PROBES + buckets()."""
    try:
        scratch = agy_accounts.ScratchHome(cwd, {"HOME": str(home)})
        path = scratch.__enter__()
    except OSError:
        return None
    try:
        own = os.path.join(str(path), ".gemini", "antigravity-cli")
        cli = os.path.dirname(os.path.realpath(os.path.join(own, "antigravity-oauth-token")))
        probes_path = environ.get("FAKE_PROBES") or os.environ.get("FAKE_PROBES")
        if probes_path:
            with open(probes_path, "a") as probes:
                probes.write(cli + "\n")
            if os.path.exists(os.path.join(own, "conversations")):
                with open(probes_path + ".saw", "a") as saw:
                    saw.write(os.path.realpath(os.path.join(own, "conversations")) + "\n")
        raw_usage = environ.get("FAKE_USAGE", os.environ.get("FAKE_USAGE", "{}"))
        found = json.loads(raw_usage).get(cli)
        if found is None:
            return None
        return agy_accounts.buckets(json.dumps(found))
    finally:
        scratch.__exit__(None, None, None)


def _in_process_agy_stream(argv, *, stdin_text="", timeout=None, on_line=None, env=None, cwd=None,
                           cancel_event=None, process_observer=None, ctx=None):
    """In-process equivalent of WRAPPER + agy_stream.py for TurnSetup tests (non-smoke)."""
    run_env = env if env is not None else os.environ
    home = run_env.get("HOME", "")
    own = os.path.join(home, ".gemini", "antigravity-cli")
    cli = os.path.dirname(os.path.realpath(os.path.join(own, "antigravity-oauth-token")))
    spent_map = json.loads(run_env.get("FAKE_SPENT", os.environ.get("FAKE_SPENT", "{}")))
    spent = spent_map.get(cli, run_env.get("FAKE_AGY_SPENT", ""))
    # Strip leading [python, -I, wrapper] prefix so recorded argv matches what agy_stream.py sees as sys.argv[1:].
    args = list(argv[3:]) if len(argv) >= 3 and str(argv[2]).endswith("agy_wrapper.py") else list(argv[1:])
    record = {
        "argv": args,
        "stdin": stdin_text or "",
        "cwd": str(cwd or os.getcwd()),
        "home": home,
        "spent": spent,
        "cli": os.path.realpath(own),
    }
    rec_path = run_env.get("FAKE_AGY_RECORD") or os.environ.get("FAKE_AGY_RECORD")
    if rec_path:
        Path(rec_path).write_text(json.dumps(record))
        with open(rec_path + ".all", "a") as runs:
            runs.write(json.dumps(record) + "\n")

    scenario = run_env.get("FAKE_AGY_SCENARIO", os.environ.get("FAKE_AGY_SCENARIO", "ok"))
    sid = args[args.index("--conversation") + 1] if "--conversation" in args else SID
    text = run_env.get("FAKE_AGY_TEXT", os.environ.get("FAKE_AGY_TEXT", "完成"))
    usage_row = {"input_tokens": 15436, "output_tokens": 132, "thinking_tokens": 65,
                 "cache_read_tokens": 11130, "total_tokens": 15568}

    def emit(row):
        if on_line is not None:
            on_line(json.dumps(row, ensure_ascii=False))

    def step(index, state, kind, **fields):
        emit({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": index, "state": state,
                                                      "step_type": kind, **fields}})

    def emit_result(status, response="", **fields):
        emit({"event": "result", "result": {"conversation_id": sid, "status": status, "response": response,
                                            "duration_seconds": 7.1, "num_turns": 1, "usage": usage_row, **fields}})

    rc_holder = [0]

    def _done(code, stderr=""):
        rc_holder[0] = code
        if process_observer is not None:
            fake_proc = type("_FakeProc", (), {
                "pid": None,
                "poll": lambda self: rc_holder[0],
                "signal_group": lambda self, _sig: None,
                "terminate": lambda self: None,
                "kill": lambda self: None,
            })()
            process_observer(fake_proc)
        return code, stderr

    if spent == "before-init":
        emit({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "", "error":
              "RESOURCE_EXHAUSTED (code 429): You have exhausted your capacity on this model. Your quota will reset after "
              "1h2m3s."}})
        return _done(1)
    if scenario == "logged-out" or spent == "logged-out":
        stderr = ("Authentication required. Please visit the URL to log in:\n"
                  "  https://accounts.google.com/o/oauth2/auth?x=1\n"
                  "error: authentication failed or timed out\n")
        emit({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "",
                                            "error": "authentication failed or timed out"}})
        return _done(1, stderr)

    emit({"event": "init", "conversation_id": sid,
          "init": {"cwd": record["cwd"], "tools": ["run_command", "view_file"], "permission_mode": "always-proceed"}})
    step(0, "DONE", "user_input")
    if spent == "after-input":
        emit_result("ERROR", error="You have exhausted your quota on this model.")
        return _done(1)
    step(1, "ACTIVE", "agent_response", text_delta="先看一下")
    step(1, "ACTIVE", "agent_response", text_delta="目录")
    step(1, "DONE", "agent_response", duration_seconds=4.0, usage={
        "input_tokens": 13187, "output_tokens": 91, "thinking_tokens": 40, "cache_read_tokens": 0, "total_tokens": 13278})
    step(2, "ACTIVE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {
        "CommandLine": "ls", "Cwd": "/x"}})
    step(2, "DONE", "tool", tool_name="run_command", duration_seconds=0.07, tool_info={
        "name": "run_command", "parameters": {"CommandLine": "ls"}, "output": "PRIVATE_OUTPUT\r\n"})
    if spent == "after-steps":
        emit_result("ERROR", error="You have exhausted your quota on this model. PRIVATE_DETAIL")
        return _done(1)
    if scenario == "busy":
        emit_result("ERROR", error="429 RESOURCE_EXHAUSTED: PRIVATE_DETAIL")
        return _done(3)
    if scenario == "error":
        emit_result("ERROR", error="PRIVATE_DETAIL internal")
        return _done(3)
    step(3, "ACTIVE", "agent_response", text_delta=text)
    step(3, "DONE", "agent_response", text_delta="\n", duration_seconds=1.0, usage={
        "input_tokens": 2249, "output_tokens": 41, "thinking_tokens": 25, "cache_read_tokens": 11130, "total_tokens": 2290})
    emit_result("SUCCESS", "先看一下目录" + text + "\n")
    return _done(0)


class TurnSetup(unittest.TestCase):
    real_subprocess = False

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.real, self.own = self.root / "home", self.root / "accounts" / "b"
        self.real_cli = self.real / ".gemini" / "antigravity-cli"
        self.own_cli = self.own / ".gemini" / "antigravity-cli"
        for cli in (self.real_cli, self.own_cli):
            cli.mkdir(parents=True)
            (cli / "antigravity-oauth-token").write_text("fake-login")
        self.config = self.root / "agy-accounts.json"
        self.config.write_text(json.dumps({"accounts": [{"name": "主号"}, {"name": "副号", "home": str(self.own)}]},
                                          ensure_ascii=False))
        wrapper = self.root / "agy_wrapper.py"
        wrapper.write_text(WRAPPER)
        self.probes = self.root / "probes.txt"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_")}
        patcher = mock.patch.dict(os.environ, {
            **clean, "HOME": str(self.real), "COVEY_DATA_HOME": str(self.root / "data"),
            agy_accounts.ACCOUNTS_CONFIG_ENV: str(self.config),
            "FAKE_AGY_STREAM": str(FIXTURES / "harness" / "agy_stream.py"),
            "FAKE_AGY_RECORD": str(self.root / "record.json"), "FAKE_PROBES": str(self.probes)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = make_context(self.root, model="gemini-4-neon", effort="", backend_cmd=[sys.executable, "-I", str(wrapper)])
        self.state = self.root / "state" / "agy-accounts"
        if not self.real_subprocess:
            self._stream_patch = mock.patch.object(agy_bridge, "stream_subprocess_lines", side_effect=_in_process_agy_stream)
            self._probe_patch = mock.patch.object(agy_accounts, "probe", side_effect=_in_process_agy_probe)
            self._stream_patch.start()
            self._probe_patch.start()
            self.addCleanup(self._stream_patch.stop)
            self.addCleanup(self._probe_patch.stop)
        else:
            self._stream_patch = self._probe_patch = None

    @contextlib.contextmanager
    def use_real_subprocess(self):
        """Temporarily disable in-process patches for an end-to-end subprocess smoke test."""
        if self._stream_patch is not None:
            self._stream_patch.stop()
        if self._probe_patch is not None:
            self._probe_patch.stop()
        try:
            yield
        finally:
            if self._stream_patch is not None:
                self._stream_patch.start()
            if self._probe_patch is not None:
                self._probe_patch.start()

    def accounts(self, spent=None, **usages):
        clis = {"main": str(self.real_cli.resolve()), "b": str(self.own_cli.resolve())}
        os.environ["FAKE_SPENT"] = json.dumps({clis[k]: v for k, v in (spent or {}).items()})
        os.environ["FAKE_USAGE"] = json.dumps({clis[k]: v for k, v in usages.items()})

    def run_turn(self, scenario="ok"):
        os.environ["FAKE_AGY_SCENARIO"] = scenario
        events = []
        with mock.patch.object(extensions, "hook", return_value=None):
            result = AntigravityBackend().run(RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
                event=lambda kind, data, control: events.append((kind, data))),
                inputs=RunInputs(threading.Event(), run_id=RUN)))
        path = self.root / "record.json.all"
        runs = [json.loads(line) for line in path.read_text().splitlines()]
        path.unlink()
        notes = [data["text"] for kind, data in events if kind == "progress_note" and data["id"].startswith("agy-switch-")]
        return result, runs, notes

    def state_now(self):
        return json.loads((self.state / "state.json").read_text())


class TurnTests(TurnSetup):
    def test_a_spent_account_hands_the_conversation_to_the_next_and_the_next_turns_stay_there(self):
        # End-to-end real subprocess smoke test (real AccountHome + agy_wrapper.py + agy_stream.py + /usage).
        with self.use_real_subprocess():
            reset = time.time() + 2 * 3600
            self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset), b=usage())
            result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        first, second = runs
        self.assertEqual((first["home"], first["cli"]), (str(self.real), str(self.real_cli.resolve())))
        self.assertEqual(second["cli"], str(self.own_cli.resolve()))
        self.assertEqual(second["argv"][second["argv"].index("--conversation") + 1], SID)
        self.assertFalse(Path(second["home"]).exists())
        note, = notes
        self.assertEqual(note, f"主号的 Gemini 5 小时额度用完了（{agy_accounts.when(reset)} 恢复），换副号接着做"
                               "（剩 100%，还没开始计时）")
        state = self.state_now()
        self.assertEqual(state["active"], {"gemini": "副号"})
        self.assertEqual(state["switched"]["gemini"]["to"], "副号")
        self.assertAlmostEqual(state["spent"]["主号"]["gemini"], reset, delta=2)
        self.assertEqual(state["groups"], {"gemini-4-neon": "gemini"})
        self.accounts(main=usage(), b=usage())
        self.probes.write_text("")
        result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(([run["cli"] for run in runs], notes), ([str(self.own_cli.resolve())], []))
        self.assertEqual(self.probes.read_text(), "")
        self.ctx = dataclasses.replace(self.ctx, model="claude-opus-5-5")
        result, runs, notes = self.run_turn()
        self.assertEqual([run["cli"] for run in runs], [str(self.real_cli.resolve())])
        rows = [json.loads(line) for line in (self.state / "turns.jsonl").read_text().splitlines()]
        self.assertEqual([(r["account"], r["group"]) for r in rows],
                         [("主号", "gemini"), ("副号", "gemini"), ("副号", "gemini"), ("主号", "3p")])
        self.assertEqual(rows[0]["run"], RUN)
        log = (self.state / "accounts.log").read_text()
        self.assertIn("switch run=33333333 from=主号 to=副号 code=quota_exhausted group=gemini", log)
        self.assertIn("turn run=33333333 account=副号 group=gemini", log)

    def test_a_passing_limit_with_quota_left_changes_no_account(self):
        self.accounts(main=usage(gemini_5h=0.4), b=usage())
        result, runs, notes = self.run_turn("busy")
        self.assertEqual(result.outcome.error_code, "rate_limited")
        self.assertEqual((len(runs), notes), (1, []))
        self.assertIn("why=quota-left", (self.state / "accounts.log").read_text())
        self.assertEqual(self.state_now().get("active", {}).get("gemini", "主号"), "主号")

    def test_agys_own_words_count_when_usage_lags_or_says_nothing(self):
        cases = ((usage(gemini_5h=0.05), "before-init", True), (None, "before-init", True),
                 (usage(gemini_5h=0.5), "before-init", False), (None, "busy", False))
        for main, spent, switched in cases:
            with self.subTest(main=main and "usage", spent=spent):
                for leftover in (self.state / "state.json", self.probes):
                    if leftover.exists():
                        leftover.unlink()
                self.accounts(spent={"main": spent} if spent != "busy" else {}, b=usage(),
                              **({"main": main} if main else {}))
                result, runs, notes = self.run_turn("busy" if spent == "busy" else "ok")
                self.assertEqual((not result.is_error, len(runs)), (switched, 2 if switched else 1))
                if switched:
                    until = self.state_now()["spent"]["主号"]["gemini"]
                    self.assertAlmostEqual(until, time.time() + 3723, delta=30)
                    self.assertTrue(notes[0].startswith("主号的 Gemini ") and "，换副号接着做（剩 100%" in notes[0], notes)
        self.assertEqual(agy_accounts.reset_in("Your quota will reset after 4h12m."), 4 * 3600 + 12 * 60)
        self.assertEqual(agy_accounts.reset_in("You have exhausted your quota on this model."), 0)

    def test_a_failed_login_holds_the_account_out_and_the_turn_goes_on(self):
        self.accounts(spent={"main": "logged-out"}, b=usage())
        result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(notes, ["主号的登录用不了了，要重新登录，换副号接着做（剩 100%，还没开始计时）"])
        self.assertEqual(self.state_now()["login"]["主号"]["mark"], agy_accounts.login_mark(agy_accounts.Account("主号", None),
                                                                                            self.real))
        self.assertEqual(self.probes.read_text().splitlines(), [str(self.own_cli.resolve())])
        state, main = self.state_now(), agy_accounts.Account("主号", None)
        self.assertTrue(agy_accounts.held(state, main, "3p", time.time() + 7 * 86400, self.real))
        token = self.real_cli / "antigravity-oauth-token"
        token.write_text("fake-new-login-after-signing-in-again")
        self.assertFalse(agy_accounts.held(state, main, "3p", time.time(), self.real))

    def test_with_every_account_spent_the_turn_fails_as_spent_with_when_the_first_is_back(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset),
                      b=usage(gemini_week=0, reset_week=reset + 86400))
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertAlmostEqual(result.limit["reset_at"], reset, delta=2)
        self.assertEqual(result.failure_detail,
                         f"2 个号的 Gemini 额度都用完了或要重新登录，最早 {agy_accounts.when(reset)} 恢复")
        spent = self.state_now()["spent"]
        self.assertEqual(sorted(spent), ["主号", "副号"])
        self.assertAlmostEqual(spent["副号"]["gemini"], reset + 86400, delta=2)
        self.assertEqual(agy_accounts.pick(self.state_now(), agy_accounts.load(), "gemini", reset + 60).name, "主号")
        self.probes.write_text("")
        code, words, back, more = AntigravityBackend().start_refusal(self.ctx)
        self.assertEqual((code, words, more), ("quota_exhausted", result.failure_detail + "；这一轮没有开始",
                                               {"group": "gemini"}))
        self.assertAlmostEqual(back, reset, delta=2)
        self.assertEqual(self.probes.read_text(), "")
        self.assertIn("refuse model=gemini-4-neon group=gemini", (self.state / "accounts.log").read_text())
        self.assertIsNone(AntigravityBackend().start_refusal(dataclasses.replace(self.ctx, model="claude-opus-5-5")))
        state_dir = self.ctx.state_dir
        self.assertIsNone(agy_accounts.refusal(state_dir, "gemini-4-neon", now=time.time() + agy_accounts.HOLD_RECHECK + 1))
        agy_accounts.Records(state_dir).change(lambda s: s["spent"]["副号"].pop("gemini"))
        self.assertIsNone(agy_accounts.refusal(state_dir, "gemini-4-neon"))

    def test_without_a_configuration_or_with_a_broken_one_the_turn_runs_as_it_did(self):
        self.accounts(spent={"main": "after-steps"}, b=usage())
        for text in (None, "{"):
            with self.subTest(text=text):
                if text is None:
                    self.config.unlink()
                else:
                    self.config.write_text(text)
                result, runs, notes = self.run_turn()
                self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
                self.assertEqual(runs[0]["home"], str(self.real))
        self.assertFalse(self.probes.exists())


class NearestResetTests(TurnSetup):
    def setUp(self):
        super().setUp()
        self.third = self.root / "accounts" / "c"
        self.third_cli = self.third / ".gemini" / "antigravity-cli"
        self.third_cli.mkdir(parents=True)
        (self.third_cli / "antigravity-oauth-token").write_text("fake-login")
        self.config.write_text(json.dumps({"accounts": [{"name": "主号"}, {"name": "副号", "home": str(self.own)},
                                                        {"name": "副号2", "home": str(self.third)}]}, ensure_ascii=False))
        self.names = {str(self.real_cli.resolve()): "main", str(self.own_cli.resolve()): "b",
                      str(self.third_cli.resolve()): "c"}

    def accounts(self, spent=None, **usages):
        clis = {name: cli for cli, name in self.names.items()}
        os.environ["FAKE_SPENT"] = json.dumps({clis[k]: v for k, v in (spent or {}).items()})
        os.environ["FAKE_USAGE"] = json.dumps({clis[k]: v for k, v in usages.items()})

    def probed(self):
        return sorted(self.names[line] for line in self.probes.read_text().splitlines()) if self.probes.exists() else []

    def fresh(self):
        for leftover in (self.state / "state.json", self.probes):
            if leftover.exists():
                leftover.unlink()

    def test_the_next_account_is_the_one_whose_quota_resets_soonest(self):
        now = time.time()
        spent_at, soon, later = now + 2 * 3600, now + 3600, now + 4 * 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=spent_at),
                      b=usage(gemini_5h=0.6, reset_5h=later), c=usage(gemini_5h=0.3, reset_5h=soon))
        result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(runs[1]["cli"], str(self.third_cli.resolve()))
        self.assertEqual(notes, [f"主号的 Gemini 5 小时额度用完了（{agy_accounts.when(spent_at)} 恢复），"
                                 f"换副号2接着做（剩 30%，{agy_accounts.when(soon)} 重置）"])
        self.assertEqual(self.probed(), ["b", "c", "main"])
        self.assertEqual(self.state_now()["active"]["gemini"], "副号2")
        self.assertIn("rank run=33333333 group=gemini to=副号2 副号:0/", (self.state / "accounts.log").read_text())
        self.accounts(main=usage(), b=usage(), c=usage(gemini_5h=0.3, reset_5h=soon))
        result, runs, notes = self.run_turn()
        self.assertEqual(([run["cli"] for run in runs], notes), ([str(self.third_cli.resolve())], []))

    def test_a_window_not_started_little_left_or_no_answer_come_after(self):
        now = time.time()
        main = usage(gemini_5h=0, reset_5h=now + 3600)
        cases = (
            (usage(), usage(gemini_5h=0.5, reset_5h=now + 3 * 3600), "c", "（剩 50%，"),
            (usage(gemini_5h=0.05, reset_5h=now + 600), usage(gemini_5h=0.5, reset_5h=now + 3 * 3600), "c", "（剩 50%，"),
            (None, usage(), "c", "（剩 100%，还没开始计时）"),
            (usage(), usage(), "b", "（剩 100%，还没开始计时）"),
            (None, usage(gemini_5h=0, reset_5h=now + 600), "b", "换副号接着做"),
        )
        for b, c, who, end in cases:
            with self.subTest(b=b and "usage", c=c and "usage", who=who):
                self.fresh()
                self.accounts(spent={"main": "after-steps"}, main=main, **({"b": b} if b else {}), c=c)
                result, runs, notes = self.run_turn()
                self.assertFalse(result.is_error, result.text)
                self.assertEqual(self.names[runs[1]["cli"]], who)
                self.assertTrue(notes[0].endswith(end) if end.startswith("换") else end in notes[0], notes)

    def test_an_account_already_held_spent_is_not_asked_again_nor_one_read_a_moment_ago(self):
        self.accounts(c=usage())
        records = agy_accounts.Records(self.ctx.state_dir)
        now = time.time()
        with contextlib.ExitStack() as stack:
            turn = agy_accounts.Turn(self.ctx, dict(os.environ), agy_accounts.load(), stack, records, RUN)
            turn.first()
            self.assertEqual(turn.current.name, "主号")

            def other(state):
                state["spent"].setdefault("主号", {})["gemini"] = now + 600
                state["usage"]["副号"] = {"at": now - 10, "groups": {"gemini": {"name": "Gemini Models", "models": GEMINI,
                    "buckets": [{"window": "5h", "left": 0.4, "reset": now + 1800}]}}}
            records.change(other)
            _env, note = turn({"code": "rate_limited", "error": "429 Too Many Requests"})
        self.assertEqual(self.probed(), ["c"])
        self.assertEqual(turn.current.name, "副号")
        self.assertTrue(note.startswith("主号的 Gemini 额度用完了（"), note)
        self.assertTrue(note.endswith(f"换副号接着做（剩 40%，{agy_accounts.when(now + 1800)} 重置）"), note)


class MovedRulesTests(TurnSetup):
    def test_usage_is_read_where_no_conversation_is(self):
        # End-to-end real subprocess smoke test for ScratchHome + /usage.
        (self.real_cli / "conversations").mkdir()
        (self.real_cli / "conversations" / f"{SID}.db").write_text("a topic's, running")
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=time.time() + 3600), b=usage())
        with self.use_real_subprocess():
            result, _runs, _notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        asked = set(self.probes.read_text().splitlines())
        self.assertTrue(asked and asked <= {str(self.real_cli.resolve()), str(self.own_cli.resolve())}, asked)
        self.assertFalse(Path(str(self.probes) + ".saw").exists())

    def test_an_account_usage_says_nothing_of_is_not_taken_for_signed_out(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset))
        result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(len(runs), 2)
        self.assertTrue(notes[0].endswith("换副号接着做"), notes)
        state = self.state_now()
        self.assertIn("副号", state["unknown"])
        self.assertNotIn("副号", state["login"])

    def test_a_switch_another_topic_made_meanwhile_is_taken_without_asking(self):
        self.accounts(b=usage())
        records = agy_accounts.Records(self.ctx.state_dir)
        with contextlib.ExitStack() as stack:
            turn = agy_accounts.Turn(self.ctx, dict(os.environ), agy_accounts.load(), stack, records, RUN)
            turn.first()
            self.assertEqual(turn.current.name, "主号")

            def other(state):
                state["active"]["gemini"] = "副号"
                state["spent"].setdefault("主号", {})["gemini"] = time.time() + 600
            records.change(other)
            _env, note = turn({"code": "quota_exhausted", "error": "You have exhausted your quota on this model."})
        self.assertTrue(note.startswith("主号的 Gemini 额度用完了（") and note.endswith("恢复），换副号接着做"), note)
        self.assertFalse(self.probes.exists())
        self.assertIn("followed run=33333333 from=主号 to=副号", (self.state / "accounts.log").read_text())

    def choose(self, **fields):
        def change(state):
            if "paused" in fields:
                state["paused"].update(fields["paused"])
                if state.get("only") in fields["paused"]:
                    state.pop("only", None)
            if "only" in fields:
                state["only"] = fields["only"]
        return agy_accounts.Records(self.ctx.state_dir).change(change)

    def test_only_this_account_waits_for_it_and_says_so(self):
        reset = time.time() + 1800
        self.choose(only="主号")
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset), b=usage())
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertEqual(result.failure_detail, f"只用主号：它的 Gemini 额度用完了，最早 {agy_accounts.when(reset)} 恢复")
        self.assertAlmostEqual(result.limit["reset_at"], reset, delta=2)
        state = self.choose(paused={"主号": time.time()})
        self.assertNotIn("only", state)
        self.assertEqual(agy_accounts.pick(state, agy_accounts.load(), "gemini", time.time()).name, "副号")

    def test_the_snapshots_are_made_from_the_state_one_a_group(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset), b=usage(third_5h=0.3))
        self.run_turn()
        self.probes.unlink()
        written = agy_accounts.snapshots(self.ctx.state_dir)
        self.assertEqual(written, ["agy.gemini", "agy.3p"])
        self.assertFalse(self.probes.exists())
        store = quota.Store(self.ctx.state_dir)
        gemini, third = store.read("agy.gemini"), store.read("agy.3p")
        self.assertEqual((gemini["kind"], gemini["title"], gemini["switched"]["to"]), ("agy", "Antigravity · Gemini", "副号"))
        main, b = gemini["snapshot"]["accounts"]
        self.assertEqual((main["alias"], main["state"], b["state"], b.get("active")), ("主号", "spent", "ok", True))
        self.assertAlmostEqual(main["available_at"], reset, delta=2)
        self.assertEqual([(w["kind"], w["used"]) for w in main["windows"]], [("5h", 1.0), ("7d", 0.0)])
        self.assertEqual(quota.pool(gemini["snapshot"]), {"usable": 1, "total": 2, "next_available_at": None})
        main3, b3 = third["snapshot"]["accounts"]
        self.assertEqual((main3.get("active"), b3.get("active")), (True, None))
        self.assertEqual([w["used"] for w in b3["windows"] if w["kind"] == "5h"], [0.7])
        self.assertEqual(agy_accounts.alias_of(agy_accounts.Account("someone@example.com", None), 2), "号 2")
        self.config.unlink()
        self.assertEqual(agy_accounts.snapshots(self.ctx.state_dir), [])
        self.assertEqual(store.entries(), [])

    def log_in(self, cli, *emails, tail=""):
        lines = [f"I1126 20:31:16.740793       1 server_oauth.go:226] OAuth: authenticated successfully as {e}" for e in emails]
        (cli / "cli.log").write_text("\n".join(["I1126 20:00:00.000000 1 other.go:1] starting", *lines, tail]) + "\n")

    def test_each_account_shows_the_e_mail_its_own_log_says_and_never_reads_the_token(self):
        self.log_in(self.real_cli, "old@example.com", "main@example.com", tail="I1126 20:32:00.000000 1 x.go:1] done")
        self.log_in(self.own_cli, "spare@example.com")
        opened = []
        real_open = open

        def watching(file, *args, **kwargs):
            opened.append(str(file))
            return real_open(file, *args, **kwargs)
        with mock.patch("builtins.open", watching):
            agy_accounts.snapshots(self.ctx.state_dir)
        self.assertFalse([path for path in opened if agy_homes.TOKEN in path], opened)
        main, spare = quota.Store(self.ctx.state_dir).read("agy.gemini")["snapshot"]["accounts"]
        self.assertEqual((main["alias"], main["login"], spare["login"]), ("主号", "main@example.com", "spare@example.com"))
        self.assertEqual(agy_accounts.login_email(self.root / "nowhere"), "")
        (self.real_cli / "cli.log").unlink()
        (self.own_cli / "cli.log").write_text("OAuth: authenticated successfully as not-an-email\n")
        agy_accounts.snapshots(self.ctx.state_dir)
        main, spare = quota.Store(self.ctx.state_dir).read("agy.gemini")["snapshot"]["accounts"]
        self.assertEqual((main["login"], spare["login"]), ("main@example.com", "spare@example.com"))
        state = agy_accounts.Records(self.ctx.state_dir).read()
        state["logins"].pop("副号")
        (self.state / "state.json").write_text(json.dumps(state))
        agy_accounts.snapshots(self.ctx.state_dir)
        self.assertNotIn("login", quota.Store(self.ctx.state_dir).read("agy.gemini")["snapshot"]["accounts"][1])
        self.assertNotIn("fake-login", json.dumps(quota.Store(self.ctx.state_dir).entries()))

    def test_a_group_agy_adds_gets_a_snapshot_of_its_own_named_as_agy_names_it(self):
        reset = time.time() + 3600
        flash = {"name": "Gemini Flash Models", "description": "Gemini Flash", "buckets": [
            {"id": "flash-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.4,
             "reset_time": iso(reset)}]}
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset, extra=[flash]),
                      b=usage(extra=[flash]))
        self.run_turn()
        self.assertEqual(agy_accounts.snapshots(self.ctx.state_dir), ["agy.gemini", "agy.3p", "agy.flash"])
        entry = quota.Store(self.ctx.state_dir).read("agy.flash")
        self.assertEqual((entry["title"], entry["group"]), ("Antigravity · Gemini Flash Models", "flash"))
        windows = {a["alias"]: [(w["kind"], w["used"]) for w in a["windows"]] for a in entry["snapshot"]["accounts"]}
        self.assertIn([("5h", 0.6)], windows.values())
        self.assertEqual(agy_accounts.groups_of({"usage": {"a": {"groups": {"3p": {}, "Bad Id": {}, "x" * 30: {}}}}}),
                         ["gemini", "3p"])

    def test_the_snapshot_entries_say_which_accounts_ran_a_turn_in_each_group_this_week(self):
        now = time.time()
        records = agy_accounts.Records(self.ctx.state_dir)
        for at, account, group in ((now - 3600, "主号", "gemini"), (now - 8 * 86400, "副号", "gemini"),
                                   (now - 2 * 86400, "副号", "3p")):
            records.turn({"at": round(at), "run": "r", "account": account, "group": group, "model": "m"})
        with (self.state / "turns.jsonl").open("a") as turns:
            turns.write("not json\n{\"at\": \"x\"}\n")
        agy_accounts.snapshots(self.ctx.state_dir)
        store = quota.Store(self.ctx.state_dir)
        self.assertEqual((store.read("agy.gemini")["recent"], store.read("agy.3p")["recent"]), (["主号"], ["副号"]))

    def test_agy_as_installs_as_a_copy_that_needs_nothing_else(self):
        folder = self.root / "bin"
        target = agy_homes.install(folder)
        self.assertEqual(target, folder / "agy-as")
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertTrue(target.read_text().startswith("#!"))
        done = subprocess.run([sys.executable, "-I", str(target), "--help"], capture_output=True, text=True, timeout=30,
                              cwd=str(self.root))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("agy-as --install", done.stdout)
        old = self.root / "old"
        old.mkdir()
        os.symlink(self.root / "covey_internal" / "bin" / "agy_as.py", old / "agy-as")
        self.assertIn("已经没有了", agy_homes.link_problem(old))
        (self.root / "covey_internal" / "bin").mkdir(parents=True)
        (self.root / "covey_internal" / "bin" / "agy_as.py").write_text("")
        self.assertIn("扩展里的旧文件", agy_homes.link_problem(old))
        agy_homes.install(old)
        self.assertEqual(agy_homes.link_problem(old), "")
        (old / "agy-as").write_text("#!/bin/sh\nexec python3 /absolute/releases/x/extensions/covey_internal/bin/agy_as.py\n")
        self.assertIn("还在找扩展里的旧文件", agy_homes.link_problem(old))
        agy_homes.install(old)
        self.assertEqual(agy_homes.link_problem(old), "")
        self.assertEqual((self.root / "covey_internal" / "bin" / "agy_as.py").read_text(), "")


class ProbeAtOnceTest(unittest.TestCase):
    def test_every_accounts_usage_is_read_at_once_the_same_accounts_as_before(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        accounts = [agy_accounts.Account("主号", None), agy_accounts.Account("副号", "/absolute/b"),
                    agy_accounts.Account("三号", "/absolute/c")]
        asked = []

        def slow(records, command, account, real, environ, run=""):
            time.sleep(0.08)
            asked.append(account.name)
        with mock.patch.object(agy_accounts, "load", return_value=accounts), \
                mock.patch.object(agy_accounts, "signed_in", return_value=True), \
                mock.patch.object(agy_accounts, "read_usage", slow):
            began = time.monotonic()
            done = agy_accounts.probe_accounts(state, ["agy"], {"HOME": str(state)}, which="all")
            self.assertLess(time.monotonic() - began, 0.35)
        self.assertEqual((done, sorted(asked)), (["主号", "副号", "三号"], sorted(["主号", "副号", "三号"])))


class StaleQuotaCacheAndCapacityTests(unittest.TestCase):
    def test_unknown_probe_with_stale_usage_reports_unknown_and_demotes_in_pick(self):
        from covey.backends.agy import bridge as agy_bridge
        now = 1_700_000_000.0
        a1 = agy_accounts.Account("主号", None)
        a2 = agy_accounts.Account("副号", None)
        state = {
            "active": {"gemini": "主号"},
            "usage": {
                "主号": {"at": now - 7200, "groups": {"gemini": {"buckets": [{"window": "5h", "left": 0.9, "reset": now + 3600}]}}},
                "副号": {"at": now - 60, "groups": {"gemini": {"buckets": [{"window": "5h", "left": 0.8, "reset": now + 3600}]}}},
            },
            "unknown": {"主号": now - 30},
        }
        # Stale usage + newer unknown probe must NOT fake state=ok in snapshot.
        snap = agy_accounts.snapshot(state, [a1, a2], "gemini", now)
        by_alias = {row["alias"]: row for row in snap["accounts"]}
        self.assertEqual(by_alias["主号"]["state"], agy_accounts.quota.UNKNOWN)
        self.assertEqual(by_alias["副号"]["state"], agy_accounts.quota.OK)

        # pick() yields from recently-unknown active account to healthy peer; falls back when no healthy peer exists.
        self.assertTrue(agy_accounts.recent_unknown(state, "主号", now))
        self.assertEqual(agy_accounts.pick(state, [a1, a2], "gemini", now).name, "副号")
        both_unknown = {**state, "unknown": {"主号": now - 30, "副号": now - 20}}
        self.assertEqual(agy_accounts.pick(both_unknown, [a1, a2], "gemini", now).name, "主号")
        # After UNKNOWN_AVOID elapses, active account is eligible again.
        self.assertEqual(agy_accounts.pick(state, [a1, a2], "gemini", now + agy_accounts.UNKNOWN_AVOID + 1).name, "主号")

        # Expanded 3p prefixes in group_of().
        for model in ("o3-pro", "o4-mini", "opus-5", "sonnet-4", "haiku-4", "codex-1"):
            self.assertEqual(agy_accounts.group_of(Path("/nonexistent"), model), "3p", model)
        self.assertEqual(agy_accounts.group_of(Path("/nonexistent"), "gemini-4-neon"), "gemini")

        # CAPACITY_EXHAUSTED / no capacity available / exhausted your capacity classification.
        self.assertEqual(agy_bridge.error_code("MODEL_CAPACITY_EXHAUSTED"), "rate_limited")
        self.assertEqual(agy_bridge.error_code("No capacity available for model"), "rate_limited")
        self.assertEqual(agy_bridge.error_code("You have exhausted your capacity on this model."), "quota_exhausted")


class UnifiedTokenCompatTests(unittest.TestCase):
    def test_signed_in_login_mark_and_standalone_list_support_legacy_unified_and_both(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        acc_root = root / "accounts"
        for name in ("legacy", "unified", "both", "empty"):
            (acc_root / name / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (acc_root / "legacy" / ".gemini" / "antigravity-cli" / agy_homes.TOKEN).write_text("fake-legacy")
        (acc_root / "unified" / ".gemini" / "antigravity-cli" / agy_homes.UNIFIED_TOKEN).write_text("fake-unified")
        (acc_root / "both" / ".gemini" / "antigravity-cli" / agy_homes.TOKEN).write_text("fake-legacy")
        (acc_root / "both" / ".gemini" / "antigravity-cli" / agy_homes.UNIFIED_TOKEN).write_text("fake-unified")
        (acc_root / "empty" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified-session").write_text("s")

        self.assertTrue(agy_accounts.signed_in(acc_root / "legacy"))
        self.assertTrue(agy_accounts.signed_in(acc_root / "unified"))
        self.assertTrue(agy_accounts.signed_in(acc_root / "both"))
        self.assertFalse(agy_accounts.signed_in(acc_root / "empty"))

        legacy_acc = agy_accounts.Account("legacy", acc_root / "legacy")
        unified_acc = agy_accounts.Account("unified", acc_root / "unified")
        both_acc = agy_accounts.Account("both", acc_root / "both")
        empty_acc = agy_accounts.Account("empty", acc_root / "empty")

        legacy_mark = agy_accounts.login_mark(legacy_acc)
        unified_mark = agy_accounts.login_mark(unified_acc)
        both_mark = agy_accounts.login_mark(both_acc)
        self.assertIsInstance(legacy_mark, list)
        self.assertEqual(len(legacy_mark), 2)
        self.assertIsNotNone(unified_mark)
        self.assertIsNotNone(both_mark)
        self.assertIsNone(agy_accounts.login_mark(empty_acc))

        # Re-logging in with unified token clears the held state.
        state = {"login": {"unified": {"mark": unified_mark}}}
        self.assertTrue(agy_accounts.held(state, unified_acc, "gemini", time.time()))
        (acc_root / "unified" / ".gemini" / "antigravity-cli" / agy_homes.UNIFIED_TOKEN).write_text("fake-unified-new")
        self.assertFalse(agy_accounts.held(state, unified_acc, "gemini", time.time()))

        # Re-logging in when both exist also changes login_mark.
        state_both = {"login": {"both": {"mark": both_mark}}}
        self.assertTrue(agy_accounts.held(state_both, both_acc, "gemini", time.time()))
        (acc_root / "both" / ".gemini" / "antigravity-cli" / agy_homes.UNIFIED_TOKEN).write_text("fake-unified-updated")
        self.assertFalse(agy_accounts.held(state_both, both_acc, "gemini", time.time()))

        # Installed standalone agy-as --list sees legacy, unified, and both as signed in, empty as unsigned.
        bin_dir = root / "bin"
        tool = agy_accounts.install(bin_dir)
        out = subprocess.run(
            [sys.executable, str(tool), "--list"],
            env={**os.environ, "HOME": str(root / "home"), "AGY_ACCOUNTS_DIR": str(acc_root)},
            capture_output=True, text=True, check=True,
        ).stdout
        by_name = {line.split()[0]: line for line in out.splitlines() if line.strip()}
        self.assertIn("已登录", by_name["legacy"])
        self.assertIn("已登录", by_name["unified"])
        self.assertIn("已登录", by_name["both"])
        self.assertIn("未登录", by_name["empty"])


if __name__ == "__main__":
    unittest.main()
