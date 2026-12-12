"""Several Google accounts for Antigravity (backends/agy/account_homes.py, backends/agy/accounts.py; T674, moved into the
core by T831): each account a HOME of its own, the turn starting on its group's active account (on its conversation's
own when it resumes one), and when /usage shows its group spent ending with the next account the active one, for a new
conversation (T1208: a conversation goes on only on the account it began on); an account signed out held out until it
signs in again, one /usage says nothing of not taken for signed out, the switch under a lock, the page's snapshots made
from the state alone."""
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
from types import SimpleNamespace
from unittest import mock

from covey.backends.agy.bridge import AntigravityBackend
from covey.core import extensions
from covey.core.harness import UUID_RE, HarnessCapabilities, RunCallbacks, RunInputs, RunRequest
from covey.backends.agy import account_homes as agy_homes
from covey.backends.agy import accounts as agy_accounts
from covey.core import quota
from support import FIXTURES, make_context

RUN = "33333333-3333-4333-8333-333333333333"
SID = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
# agy as the hook meets it: /usage answers by the account (the antigravity-cli directory its login is in, links
# followed: a scratch HOME's and a topic's own link the account's login), any other run is the core's scripted stream,
# failed with FAKE_AGY_SPENT for the accounts FAKE_SPENT names. FAKE_PROBES has each /usage's account and whether its
# HOME showed it any conversations (backends/agy/home.py: it must not). An account FAKE_USAGE has no answer for gets an
# error instead: FAKE_USAGE_SAYS's words for it, else a bare "Eligibility check failed" (nothing said of the account).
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
        said = json.loads(os.environ.get("FAKE_USAGE_SAYS", "{}")).get(cli, "Eligibility check failed")
        print("error: " + said, file=sys.stderr); sys.exit(1)
    print(json.dumps(usage)); sys.exit(0)
spent = json.loads(os.environ.get("FAKE_SPENT", "{}")).get(cli)
if spent:
    os.environ["FAKE_AGY_SPENT"] = spent
sys.argv = [os.environ["FAKE_AGY_STREAM"], *args]
runpy.run_path(os.environ["FAKE_AGY_STREAM"], run_name="__main__")
'''
GEMINI = ("Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Orchestrator (Carbon), Gemini 3.8 Flash")
THIRD = "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B"


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def usage(gemini_5h=1.0, gemini_week=1.0, third_5h=1.0, reset_5h=None, reset_week=None, extra=()):
    """``agy -p /usage --output-format json``'s output as agy 1.5.14 printed it (2026-11-23)."""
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
    """{group: tightest(...)} of /usage's output, None when it is not one: what the switch judges a group by (Turn.usage)."""
    found = agy_accounts.buckets(text)
    return None if found is None else {key: agy_accounts.tightest(group) for key, group in found.items()}


class HomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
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
        self.assertEqual((Path(aside) / "c2.db").read_text(), "its own")  # Renamed beside, never removed.
        self.assertEqual(len(list(own_cli.glob("brain.own-*"))), 0)  # An empty one goes.
        self.assertTrue((self.own / ".config" / "antigravity").is_dir())
        self.assertEqual(agy_homes.prepare(self.own, self.real), [])  # Once is enough.
        # A parent the test never made (setUp made accounts/ under the umask): prepare makes both, owner-only.
        fresh = self.root / "new-accounts" / "c"
        agy_homes.prepare(fresh, self.real)
        for path in (fresh.parent, fresh, fresh / ".gemini", fresh / ".gemini" / "antigravity-cli", fresh / ".config"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700, path)  # Owner-only, each directory it made.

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
            # agy writes its login as a new file renamed over the old one: it lands in the account's directory.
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
        self.root = Path(temp.name)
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
        self.assertEqual(agy_accounts.load(), [])  # One account: the machine's own login, nothing to switch to.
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

    def test_the_switch_rule_is_the_soonest_reset_unless_the_file_says_order(self):
        rows = [{"name": "主号"}, {"name": "副号", "home": "/absolute/b"}]
        self.write({"accounts": rows})
        self.assertFalse(agy_accounts.ordered(agy_accounts.load()))
        self.write({"switch": "reset", "accounts": rows})
        self.assertFalse(agy_accounts.ordered(agy_accounts.load()))
        self.write({"switch": "order", "accounts": rows})
        found = agy_accounts.load()
        self.assertTrue(agy_accounts.ordered(found))
        self.assertEqual(found, [agy_accounts.Account("主号", None), agy_accounts.Account("副号", Path("/absolute/b"))])
        self.assertFalse(agy_accounts.ordered([]))  # A plain list (an older caller's): the soonest reset.
        for bad in ("first", "", None, 1):
            with self.subTest(bad=bad):
                self.write({"switch": bad, "accounts": rows})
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
        self.assertEqual(both["window"], "weekly")  # The one that resets last says when it is back.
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
        self.assertEqual(agy_accounts.group_of(state, "o3-mini"), "3p")
        self.assertEqual(agy_accounts.group_of(state, "opus"), "3p")
        self.assertEqual(agy_accounts.group_of(state, ""), "gemini")

    def test_a_turn_starts_on_the_active_account_unless_it_is_held_out(self):
        main, b = agy_accounts.Account("主号", None), agy_accounts.Account("副号", self.root / "b")
        (self.root / "b" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        accounts, now = [main, b], time.time()
        self.assertEqual(agy_accounts.pick({}, accounts, "gemini", now), main)
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "gemini", now), main)  # Not signed in.
        (self.root / "b" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"active": "副号"}, accounts, "3p", now), b)  # An older file's one name: every group's.
        self.assertEqual(agy_accounts.pick({"active": {"gemini": "副号"}}, accounts, "3p", now), main)  # Each group its own.
        spent = {"active": "副号", "spent": {"副号": {"gemini": now + 60}}}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), main)
        self.assertEqual(agy_accounts.pick(spent, accounts, "3p", now), b)
        spent["spent"]["主号"] = {"gemini": now + 30}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), main)  # All held out: the one back first.
        spent["paused"] = {"主号": now}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), b)  # Paused: never back by itself.
        spent = {"active": "副号", "paused": {"副号": now}, "login": {"主号": now + 60}}
        self.assertEqual(agy_accounts.pick(spent, accounts, "gemini", now), b)  # None comes back: the active one.
        self.assertEqual(agy_accounts.pick({"login": {"主号": now + 60}}, accounts, "gemini", now), b)  # An older file's.
        self.assertEqual(agy_accounts.pick({"paused": {"主号": now}}, accounts, "gemini", now), b)
        self.assertEqual(agy_accounts.pick({"only": "主号", "spent": {"主号": {"gemini": now + 60}}}, accounts, "gemini",
                                           now), main)  # 只用这个号: it, spent or not.

    def test_recent_unknown_active_yields_to_healthy_account_and_snapshot_never_fakes_ok(self):
        main, b = agy_accounts.Account("主号", None), agy_accounts.Account("副号", self.root / "b")
        (self.root / "b" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (self.root / "b" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")
        accounts, now = [main, b], time.time()
        state = {
            "active": {"gemini": "副号"},
            "unknown": {"副号": now - 60},
            "usage": {
                "主号": {"at": now - 60, "groups": {"gemini": {"buckets": [{"window": "5h", "left": 0.9, "reset": now + 3600}]}}},
                "副号": {"at": now - 45 * 3600, "groups": {"gemini": {"buckets": [{"window": "5h", "left": 1.0, "reset": 0}]}}},
            },
        }
        self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now), main)
        snap = agy_accounts.snapshot(state, accounts, "gemini", now, self.root)
        by_alias = {row["alias"]: row["state"] for row in snap["accounts"]}
        self.assertEqual(by_alias["主号"], quota.OK)
        self.assertEqual(by_alias["副号"], quota.UNKNOWN)

    def test_an_active_account_unread_of_late_gives_way_only_to_one_known_to_have_room(self):
        """Its /usage not answering of late, the active account gives way to one whose last read shows room (more than
        NEAR left), not to one read near empty or never read: no better known, the move would only shift the turns."""
        main, b = agy_accounts.Account("主号", None), agy_accounts.Account("副号", self.root / "b")
        (self.root / "b" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (self.root / "b" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")
        now = time.time()
        for left, picked in ((None, b), (0.05, b), (0.9, main)):
            with self.subTest(left=left):
                reads = {} if left is None else {"主号": {"at": now - 60, "groups": {"gemini": {"buckets": [
                    {"window": "5h", "left": left, "reset": now + 3600}]}}}}
                state = {"active": {"gemini": "副号"}, "unknown": {"副号": now - 60}, "usage": reads}
                self.assertEqual(agy_accounts.pick(state, [main, b], "gemini", now), picked)

    def test_ineligible_account_is_held_with_cooldown_and_switches_active_group(self):
        b = agy_accounts.Account("副号", self.root / "b")
        (self.root / "b" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (self.root / "b" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")
        self.write({"accounts": [{"name": "主号"}, {"name": "副号", "home": str(self.root / "b")}]})
        state_dir = self.root / "state"
        now = time.time()
        agy_accounts.Records(state_dir).change(lambda s: s["active"].update({"gemini": "副号", "3p": "副号"}))
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertTrue(agy_accounts.hold_out(state_dir, "副号", "Your account is not eligible for this service.",
                                                  os.environ, now=now))
            saved = agy_accounts.Records(state_dir).read()
            self.assertEqual(saved["active"], {"gemini": "主号", "3p": "主号"})
            self.assertTrue(agy_accounts.held(saved, b, "gemini", now + 60, self.root))
            self.assertIn("地区或账号资格不可用", agy_accounts.held_words(saved, b, "gemini", now + 60))
            self.assertFalse(agy_accounts.held(saved, b, "gemini", now + agy_accounts.ELIGIBILITY_HOLD + 1, self.root))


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
        self.assertEqual(agy_accounts.standing(state(("5h", 0.0, now - 60)), a, "gemini", now), (1.0, never))  # Reset since.
        self.assertEqual(agy_accounts.standing(state(("5h", 1.0, 0)), a, "gemini", now), (1.0, never))  # Unused: 1970.
        self.assertEqual(agy_accounts.standing(state(("weekly", 1.0, now + 7 * 86400)), a, "gemini", now), (1.0, never))
        self.assertEqual(agy_accounts.standing(state(("5h", 0.4, now + 600)), a, "3p", now), (None, never))
        self.assertEqual(agy_accounts.rank(state(("5h", 0.08, now + 60)), a, "gemini", now), (1, now + 60))  # NEAR or less.
        self.assertEqual(agy_accounts.standing_words(state(("5h", 0.534, now + 600)), a, "gemini", now),
                         f"（剩 53%，{agy_accounts.when(now + 600, now)} 重置）")
        self.assertEqual(agy_accounts.standing_words(state(("5h", 0.8, 0)), a, "gemini", now), "（剩 80%）")

    def test_a_turn_whose_active_account_is_held_starts_on_the_one_whose_quota_resets_soonest(self):
        with tempfile.TemporaryDirectory() as temp:
            root, now = Path(temp), time.time()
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
            state["usage"]["副号2"] = read(0.05, now + 2 * 3600)  # Little left: after one with its window not started.
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号")
            state["usage"].pop("副号")  # No read at all: after one known to have quota, however little.
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号2")

    def test_by_order_a_turn_starts_on_the_lists_first_that_may_take_it(self):
        """``"switch": "order"`` (T1111, the owner's rule): the list's first not held out, not the one resetting soonest,
        and not kept on the active one when one before it is back; NEAR or less left comes after."""
        with tempfile.TemporaryDirectory() as temp:
            root, now = Path(temp), time.time()
            accounts = agy_accounts.Accounts([agy_accounts.Account("副号2", root / "c"),
                                              agy_accounts.Account("副号", root / "b"), agy_accounts.Account("主号", None)])
            accounts.by_order = True
            for name in ("b", "c"):
                (root / name / ".gemini" / "antigravity-cli").mkdir(parents=True)
                (root / name / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake")

            def read(left, reset):
                return {"at": now - 600, "groups": {"gemini": {"buckets": [{"window": "5h", "left": left, "reset": reset}]}}}
            state = {"active": {"gemini": "主号"}, "spent": {"副号2": {"gemini": now + 600}},
                     "usage": {"副号": read(0.6, now + 5 * 3600), "主号": read(0.3, now + 3600)}}
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号")  # 主号 resets sooner.
            state["spent"]["副号2"]["gemini"] = now - 60  # Back: it takes over again, 主号 active or not.
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号2")  # No read: not put last.
            state["usage"]["副号2"] = read(0.05, now + 3600)  # Little left: after the others.
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "副号")
            state["paused"] = {"副号": now}
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "主号")
            plain = list(accounts)  # The same accounts without the rule: the active one stays.
            self.assertEqual(agy_accounts.pick(state, plain, "gemini", now).name, "主号")
            state["active"]["gemini"] = "副号2"
            self.assertEqual(agy_accounts.pick(state, plain, "gemini", now).name, "副号2")
            self.assertEqual(agy_accounts.pick(state, accounts, "gemini", now).name, "主号")


class TurnSetup(unittest.TestCase):
    """Through the core's Antigravity backend: a turn as the Bridge runs it, its agy a stand-in (WRAPPER)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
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
            **clean, "HOME": str(self.real), agy_accounts.ACCOUNTS_CONFIG_ENV: str(self.config),
            "FAKE_AGY_STREAM": str(FIXTURES / "harness" / "agy_stream.py"),
            "FAKE_AGY_RECORD": str(self.root / "record.json"), "FAKE_PROBES": str(self.probes)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = make_context(self.root, model="gemini-4-neon", effort="", backend_cmd=[sys.executable, "-I", str(wrapper)])
        self.state = self.root / "state" / "agy-accounts"

    def accounts(self, spent=None, **usages):
        """FAKE_SPENT and FAKE_USAGE by account: ``main``, ``b``."""
        clis = {"main": str(self.real_cli.resolve()), "b": str(self.own_cli.resolve())}
        os.environ["FAKE_SPENT"] = json.dumps({clis[k]: v for k, v in (spent or {}).items()})
        os.environ["FAKE_USAGE"] = json.dumps({clis[k]: v for k, v in usages.items()})

    def run_turn(self, scenario="ok", session_id=None):
        os.environ["FAKE_AGY_SCENARIO"] = scenario
        events = []
        with mock.patch.object(extensions, "hook", return_value=None):
            result = AntigravityBackend().run(RunRequest(self.ctx, "做个任务", session_id, callbacks=RunCallbacks(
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

    def test_a_spent_account_ends_the_turn_and_the_next_account_takes_over_in_a_new_conversation(self):
        reset = time.time() + 2 * 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset), b=usage())
        result, runs, notes = self.run_turn()
        # T1208: the conversation goes on in no other account; the turn ends, the core's retry starts it again at once.
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertEqual(runs[0]["cli"], str(self.real_cli.resolve()))
        self.assertEqual(result.failure_detail, f"主号的 Gemini 5 小时额度用完了（{agy_accounts.when(reset)} 恢复），"
                                                "换副号开新会话接着做（剩 100%，还没开始计时）")
        self.assertAlmostEqual(result.limit["reset_at"], time.time() + agy_accounts.RELAY_AFTER, delta=5)
        state = self.state_now()
        self.assertEqual(state["active"], {"gemini": "副号"})
        self.assertEqual(state["switched"]["gemini"]["to"], "副号")
        self.assertAlmostEqual(state["spent"]["主号"]["gemini"], reset, delta=2)
        self.assertEqual(state["groups"], {"gemini-4-neon": "gemini"})
        # The conversation is 主号's: while 主号 is out it does not go on (the Bridge starts a new one instead).
        self.assertEqual(agy_accounts.Records(self.ctx.state_dir).owner(SID), "主号")
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, SID),
                         f"原会话在主号上，主号的 Gemini 额度用完了（{agy_accounts.when(reset)} 恢复）")
        # The next turn, a new conversation, starts on 副号 and stays there, though 主号 has quota again.
        self.accounts(main=usage(), b=usage())
        self.probes.write_text("")
        result, runs, notes = self.run_turn()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(([run["cli"] for run in runs], notes), ([str(self.own_cli.resolve())], []))
        self.assertNotIn("--conversation", runs[0]["argv"])
        self.assertEqual(self.probes.read_text(), "")  # A turn that does not fail asks /usage nothing.
        self.ctx = dataclasses.replace(self.ctx, model="claude-opus-5-5")
        result, runs, notes = self.run_turn()
        # Claude/GPT is a group of its own: its active account is still 主号, whose Claude quota was never spent.
        self.assertEqual([run["cli"] for run in runs], [str(self.real_cli.resolve())])
        rows = [json.loads(line) for line in (self.state / "turns.jsonl").read_text().splitlines()]
        self.assertEqual([(r["account"], r["group"]) for r in rows], [("主号", "gemini"), ("副号", "gemini"), ("主号", "3p")])
        self.assertEqual(rows[0]["run"], RUN)
        log = (self.state / "accounts.log").read_text()
        self.assertIn("switch run=33333333 from=主号 to=副号 code=quota_exhausted group=gemini", log)
        self.assertIn("turn run=33333333 account=副号 group=gemini", log)

    def test_a_conversation_goes_on_only_on_the_account_it_began_on(self):
        """T1208: a turn that resumes a conversation runs on its account, whichever is the group's active one; that
        account out, the conversation goes on nowhere (and is compacted nowhere): the Bridge starts a new one."""
        self.accounts(main=usage(), b=usage())
        records = agy_accounts.Records(self.ctx.state_dir)
        records.bind(SID, "副号")
        result, runs, notes = self.run_turn(session_id=SID)  # 主号 is the group's active account.
        self.assertFalse(result.is_error, result.text)
        run, = runs
        self.assertEqual(run["cli"], str(self.own_cli.resolve()))
        self.assertEqual(run["argv"][run["argv"].index("--conversation") + 1], SID)
        self.assertIn(records.read().get("active", {}).get("gemini"), (None, "主号"))  # Left as it was.
        self.assertIn("own=conversation", (self.state / "accounts.log").read_text())
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, SID), "")
        records.change(lambda s: s["spent"].setdefault("副号", {}).__setitem__("gemini", time.time() + 600))
        why = AntigravityBackend().session_refusal(self.ctx, SID)
        self.assertTrue(why.startswith("原会话在副号上，副号的 Gemini 额度用完了（"), why)
        compacted = AntigravityBackend().compact_session(RunRequest(self.ctx, "", SID, inputs=RunInputs(
            threading.Event(), run_id=RUN)))
        self.assertFalse(compacted)
        self.assertFalse((self.root / "record.json.all").exists())  # No agy started for it.
        # Another account's group, a conversation no account is known to have (from before), the accounts off: it goes on.
        self.assertEqual(AntigravityBackend().session_refusal(dataclasses.replace(self.ctx, model="claude-opus-5-5"), SID), "")
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, "11111111-1111-4111-8111-111111111111"), "")
        records.change(lambda s: s.update(only="主号", spent={}))
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, SID), "原会话在副号上，现在只用主号")
        self.config.write_text(json.dumps({"accounts": [{"name": "主号"}, {"name": "副号2", "home": str(self.own)}]},
                                          ensure_ascii=False))
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, SID), "原会话在副号上，它已不在账号列表里")
        self.config.unlink()
        self.assertEqual(AntigravityBackend().session_refusal(self.ctx, SID), "")

    def test_a_passing_limit_with_quota_left_changes_no_account(self):
        self.accounts(main=usage(gemini_5h=0.4), b=usage())
        result, runs, notes = self.run_turn("busy")
        self.assertEqual(result.outcome.error_code, "rate_limited")
        self.assertEqual((len(runs), notes), (1, []))
        self.assertIn("why=quota-left", (self.state / "accounts.log").read_text())
        self.assertEqual(self.state_now().get("active", {}).get("gemini", "主号"), "主号")

    def test_agys_own_words_count_when_usage_lags_or_says_nothing(self):
        """/usage may lag a request behind the refusal: "exhausted your capacity … reset after 1h2m3s" with NEAR or
        less left is spent until then; without /usage the words alone do; neither, and nothing changes."""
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
                self.assertEqual((result.is_error, len(runs), notes), (True, 1, []))
                detail = result.failure_detail or ""
                self.assertEqual("换副号开新会话接着做" in detail, switched, detail)
                if switched:
                    until = self.state_now()["spent"]["主号"]["gemini"]
                    self.assertAlmostEqual(until, time.time() + 3723, delta=30)  # reset after 1h2m3s
                    self.assertTrue(detail.startswith("主号的 Gemini ") and "，换副号开新会话接着做（剩 100%" in detail, detail)
        self.assertEqual(agy_accounts.reset_in("Your quota will reset after 4h12m."), 4 * 3600 + 12 * 60)
        self.assertEqual(agy_accounts.reset_in("You have exhausted your quota on this model."), 0)

    def test_a_failed_login_holds_the_account_out_and_the_next_account_takes_over(self):
        self.accounts(spent={"main": "logged-out"}, b=usage())
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertEqual(result.failure_detail, "主号的登录用不了了，要重新登录，换副号开新会话接着做（剩 100%，还没开始计时）")
        self.assertEqual(self.state_now()["active"], {"gemini": "副号"})
        self.assertEqual(self.state_now()["login"]["主号"]["mark"], agy_accounts.login_mark(agy_accounts.Account("主号", None),
                                                                                          self.real))
        self.assertEqual(self.probes.read_text().splitlines(), [str(self.own_cli.resolve())])  # Only the next one.
        # Held out however long it is, until it signs in again (its login file changes).
        state, main = self.state_now(), agy_accounts.Account("主号", None)
        self.assertTrue(agy_accounts.held(state, main, "3p", time.time() + 7 * 86400, self.real))
        token = self.real_cli / "antigravity-oauth-token"
        token.write_text("fake-new-login-after-signing-in-again")
        self.assertFalse(agy_accounts.held(state, main, "3p", time.time(), self.real))

    def test_an_account_refused_for_its_region_is_held_half_an_hour_and_the_next_takes_over(self):
        """An account whose region Google refuses (every new conversation failed on it while the other account was fine):
        held out ELIGIBILITY_HOLD, not as one to sign in again, the next account the group's active one; the page says
        it is cooling until when and why, and a 刷新 that finds it answering puts it back at once."""
        self.accounts(spent={"main": "ineligible"}, b=usage())
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertTrue(result.failure_detail.startswith("主号当前地区或账号资格不可用，换副号开新会话接着做"),
                        result.failure_detail)
        state, main, now = self.state_now(), agy_accounts.Account("主号", None), time.time()
        self.assertEqual((state["active"], state["login"]["主号"]["reason"]), ({"gemini": "副号"}, "eligibility"))
        self.assertTrue(agy_accounts.held(state, main, "3p", now, self.real))
        self.assertFalse(agy_accounts.held(state, main, "3p", now + agy_accounts.ELIGIBILITY_HOLD + 1, self.real))
        snap = agy_accounts.snapshot(state, agy_accounts.load(), "gemini", now, self.real)
        self.assertEqual([row["state"] for row in snap["accounts"]], [quota.COOLING, quota.OK])
        self.assertAlmostEqual(snap["accounts"][0]["available_at"], now + agy_accounts.ELIGIBILITY_HOLD, delta=60)
        self.assertIn("主号当前地区或账号资格不可用", snap["warning"])
        # 刷新 asks every account's /usage: answering, it is back in turn; the active one stays as it is.
        self.accounts(main=usage(), b=usage())
        agy_accounts.probe_accounts(self.ctx.state_dir, self.ctx.backend_cmd, dict(os.environ), which="all")
        state = self.state_now()
        self.assertNotIn("主号", state["login"])
        self.assertEqual(agy_accounts.snapshot(state, agy_accounts.load(), "gemini", time.time(), self.real)["accounts"][0]
                         ["state"], quota.OK)
        self.assertEqual(state["active"], {"gemini": "副号"})

    def test_with_every_account_refused_for_its_region_the_turn_says_so_and_when_they_are_asked_again(self):
        """Every account held for its region or eligibility: the turn fails saying so (not only spent or signed out),
        with when the first hold is over, and the next turn of the group is refused before it starts."""
        self.accounts(spent={"main": "ineligible", "b": "ineligible"})
        before = time.time()
        result, runs, notes = self.run_turn()
        self.assertTrue(result.failure_detail.startswith("主号当前地区或账号资格不可用，换副号开新会话接着做"),
                        result.failure_detail)
        result, runs, notes = self.run_turn()  # The new conversation, on 副号.
        self.assertEqual((result.outcome.error_code, notes), ("quota_exhausted", []))
        self.assertTrue(result.failure_detail.startswith("2 个号的 Gemini 额度都用完了、要重新登录或地区不可用，最早 "),
                        result.failure_detail)
        self.assertAlmostEqual(result.limit["reset_at"], before + agy_accounts.ELIGIBILITY_HOLD, delta=60)
        state = self.state_now()
        self.assertEqual({name: row.get("reason") for name, row in state["login"].items()},
                         {"主号": "eligibility", "副号": "eligibility"})
        code, words, _back, _more = AntigravityBackend().start_refusal(self.ctx)
        self.assertEqual((code, words), ("quota_exhausted", result.failure_detail + "；这一轮没有开始"))

    def test_with_every_account_spent_the_turn_fails_as_spent_with_when_the_first_is_back(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset),
                      b=usage(gemini_week=0, reset_week=reset + 86400))
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertAlmostEqual(result.limit["reset_at"], reset, delta=2)  # For the core's retry at the reset.
        self.assertEqual(result.failure_detail,
                         f"2 个号的 Gemini 额度都用完了或要重新登录，最早 {agy_accounts.when(reset)} 恢复")
        spent = self.state_now()["spent"]
        self.assertEqual(sorted(spent), ["主号", "副号"])
        self.assertAlmostEqual(spent["副号"]["gemini"], reset + 86400, delta=2)
        # A turn after 主号's reset starts there by itself.
        self.assertEqual(agy_accounts.pick(self.state_now(), agy_accounts.load(), "gemini", reset + 60).name, "主号")
        # Meanwhile a new turn of the group is refused before it starts (T1153: on 2026-12-01 nine turns in sixteen
        # minutes each started agy on a spent account and asked /usage again), with the same words and reset.
        self.probes.write_text("")
        code, words, back, more = AntigravityBackend().start_refusal(self.ctx)
        self.assertEqual((code, words, more), ("quota_exhausted", result.failure_detail + "；这一轮没有开始",
                                               {"group": "gemini"}))
        self.assertAlmostEqual(back, reset, delta=2)
        self.assertEqual(self.probes.read_text(), "")  # Nothing asked, nothing started.
        self.assertIn("refuse model=gemini-4-neon group=gemini", (self.state / "accounts.log").read_text())
        self.assertIsNone(AntigravityBackend().start_refusal(dataclasses.replace(self.ctx, model="claude-opus-5-5")))
        state_dir = self.ctx.state_dir
        # One turn starts again to look once HOLD_RECHECK passed, or as soon as an account is free again.
        self.assertIsNone(agy_accounts.refusal(state_dir, "gemini-4-neon", now=time.time() + agy_accounts.HOLD_RECHECK + 1))
        agy_accounts.Records(state_dir).change(lambda s: s["spent"]["副号"].pop("gemini"))  # A 刷新 found quota.
        self.assertIsNone(agy_accounts.refusal(state_dir, "gemini-4-neon"))

    def test_without_a_configuration_or_with_a_broken_one_the_turn_runs_as_it_did(self):
        """Fewer than two accounts, or a file that cannot be used: the accounts are off (the doctor says why)."""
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
    """T1153, the owner's rule: an account out of quota goes on in the one with quota whose quota resets soonest (重置时间
    最近; what it has left is lost at its reset), every candidate's /usage read at once; a window not started, NEAR or
    less left, or /usage saying nothing come after; an account the state already holds spent is not asked again."""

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

    def test_a_usage_refusing_the_account_holds_it_out_and_a_bare_eligibility_check_failed_does_not(self):
        """agy's /usage refusing the account itself (ELIGIBILITY_WORDS) holds it out as a turn's failure would and moves
        each group it was the active one of; a bare "Eligibility check failed" says nothing of the account (agy printed
        it for a service briefly unavailable too): unknown, nothing moved."""
        clis = {name: cli for cli, name in self.names.items()}
        records = agy_accounts.Records(self.ctx.state_dir)
        records.change(lambda s: s["active"].update({"gemini": "副号", "3p": "副号"}))
        os.environ["FAKE_USAGE_SAYS"] = json.dumps({clis["b"]: "Ineligible tier: {reason_code: UNSUPPORTED_LOCATION}"})
        self.accounts(main=usage(), c=usage())
        agy_accounts.probe_accounts(self.ctx.state_dir, self.ctx.backend_cmd, dict(os.environ), which="all")
        state = self.state_now()
        self.assertEqual((state["login"]["副号"]["reason"], state["active"]), ("eligibility", {"gemini": "主号", "3p": "主号"}))
        self.assertIn("副号", state["unknown"])  # Its old reading is not shown as ok once the hold is over.
        self.assertIn("hold run= account=副号 code=eligibility", (self.state / "accounts.log").read_text())
        self.fresh()
        del os.environ["FAKE_USAGE_SAYS"]
        records.change(lambda s: s["active"].update({"gemini": "副号", "3p": "副号"}))
        agy_accounts.probe_accounts(self.ctx.state_dir, self.ctx.backend_cmd, dict(os.environ), which="all")
        state = self.state_now()
        self.assertEqual((state["login"], state["active"]), ({}, {"gemini": "副号", "3p": "副号"}))
        self.assertIn("副号", state["unknown"])

    def test_the_next_account_is_the_one_whose_quota_resets_soonest(self):
        now = time.time()
        spent_at, soon, later = now + 2 * 3600, now + 3600, now + 4 * 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=spent_at),
                      b=usage(gemini_5h=0.6, reset_5h=later), c=usage(gemini_5h=0.3, reset_5h=soon))
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertEqual(result.failure_detail, f"主号的 Gemini 5 小时额度用完了（{agy_accounts.when(spent_at)} 恢复），"
                                                f"换副号2开新会话接着做（剩 30%，{agy_accounts.when(soon)} 重置）")
        self.assertEqual(self.probed(), ["b", "c", "main"])  # Both candidates asked.
        self.assertEqual(self.state_now()["active"]["gemini"], "副号2")  # Not 副号, the next in the list.
        self.assertIn("rank run=33333333 group=gemini to=副号2 副号:0/", (self.state / "accounts.log").read_text())
        # The next turn stays on 副号2 though 主号 is back: no going back and forth.
        self.accounts(main=usage(), b=usage(), c=usage(gemini_5h=0.3, reset_5h=soon))
        result, runs, notes = self.run_turn()
        self.assertEqual(([run["cli"] for run in runs], notes), ([str(self.third_cli.resolve())], []))

    def test_by_order_the_next_account_is_the_lists_next_one_with_quota(self):
        now = time.time()
        spent_at, soon, later = now + 2 * 3600, now + 3600, now + 4 * 3600
        self.config.write_text(json.dumps({"switch": "order", "accounts": [
            {"name": "主号"}, {"name": "副号", "home": str(self.own)}, {"name": "副号2", "home": str(self.third)}]},
            ensure_ascii=False))
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=spent_at),
                      b=usage(gemini_5h=0.6, reset_5h=later), c=usage(gemini_5h=0.3, reset_5h=soon))
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs), notes), ("quota_exhausted", 1, []))
        self.assertEqual(result.failure_detail, f"主号的 Gemini 5 小时额度用完了（{agy_accounts.when(spent_at)} 恢复），"
                                                f"换副号开新会话接着做（剩 60%，{agy_accounts.when(later)} 重置）")
        self.assertEqual(self.state_now()["active"]["gemini"], "副号")  # Not 副号2, whose quota resets sooner.
        self.assertIn("rank run=33333333 group=gemini rule=order to=副号 副号:0/1 副号2:0/2",
                      (self.state / "accounts.log").read_text())

    def test_a_window_not_started_little_left_or_no_answer_come_after(self):
        now = time.time()
        main = usage(gemini_5h=0, reset_5h=now + 3600)
        cases = (
            # (副号, 副号2, who goes on, the note's end)
            (usage(), usage(gemini_5h=0.5, reset_5h=now + 3 * 3600), "c", "（剩 50%，"),  # 副号's window not started.
            (usage(gemini_5h=0.05, reset_5h=now + 600), usage(gemini_5h=0.5, reset_5h=now + 3 * 3600), "c", "（剩 50%，"),
            (None, usage(), "c", "（剩 100%，还没开始计时）"),  # 副号's /usage says nothing.
            (usage(), usage(), "b", "（剩 100%，还没开始计时）"),  # Equals: in turn after the current one.
            (None, usage(gemini_5h=0, reset_5h=now + 600), "b", "换副号开新会话接着做"),  # Only one /usage says nothing of.
        )
        for b, c, who, end in cases:
            with self.subTest(b=b and "usage", c=c and "usage", who=who):
                self.fresh()
                self.accounts(spent={"main": "after-steps"}, main=main, **({"b": b} if b else {}), c=c)
                result, runs, notes = self.run_turn()
                detail = result.failure_detail or ""
                self.assertEqual((result.outcome.error_code, len(runs)), ("quota_exhausted", 1))
                self.assertEqual(self.state_now()["active"]["gemini"], {"b": "副号", "c": "副号2"}[who])
                self.assertTrue(detail.endswith(end) if end.startswith("换") else end in detail, detail)

    def test_an_account_already_held_spent_is_not_asked_again_nor_one_read_a_moment_ago(self):
        self.accounts(c=usage())
        records = agy_accounts.Records(self.ctx.state_dir)
        now = time.time()
        with contextlib.ExitStack() as stack:
            turn = agy_accounts.Turn(self.ctx, dict(os.environ), agy_accounts.load(), stack, records, RUN)
            turn.first()
            self.assertEqual(turn.current.name, "主号")

            def other(state):  # Another topic's turn found 主号 spent; 副号 was read a moment ago.
                state["spent"].setdefault("主号", {})["gemini"] = now + 600
                state["usage"]["副号"] = {"at": now - 10, "groups": {"gemini": {"name": "Gemini Models", "models": GEMINI,
                    "buckets": [{"window": "5h", "left": 0.4, "reset": now + 1800}]}}}
            records.change(other)
            self.assertIsNone(turn({"code": "rate_limited", "error": "429 Too Many Requests"}))  # Goes on nowhere else.
        self.assertEqual(self.probed(), ["c"])  # Not 主号 (held spent), not 副号 (read 10 seconds ago).
        self.assertEqual(turn.relayed["to"], "副号")  # Its quota resets before 副号2's (not started).
        note = turn.relayed["words"]
        self.assertTrue(note.startswith("主号的 Gemini 额度用完了（"), note)
        self.assertTrue(note.endswith(f"换副号开新会话接着做（剩 40%，{agy_accounts.when(now + 1800)} 重置）"), note)


class MovedRulesTests(TurnSetup):
    """T831's rules on top of T674's: an account /usage says nothing of is tried, a switch another topic made is taken,
    只用这个号 waits for its account, the page's snapshots, agy-as installed as a copy."""

    def test_usage_is_read_where_no_conversation_is(self):
        """T1167: an agy through an LLM gateway goes on, as it starts, with the conversations it finds, the topics'
        running ones too: /usage runs in a scratch HOME with the account's login and no conversation."""
        (self.real_cli / "conversations").mkdir()
        (self.real_cli / "conversations" / f"{SID}.db").write_text("a topic's, running")
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=time.time() + 3600), b=usage())
        result, _runs, _notes = self.run_turn()
        self.assertIn("换副号开新会话接着做", result.failure_detail)
        asked = set(self.probes.read_text().splitlines())  # Each account told apart by its login all the same.
        self.assertTrue(asked and asked <= {str(self.real_cli.resolve()), str(self.own_cli.resolve())}, asked)
        self.assertFalse(Path(str(self.probes) + ".saw").exists())

    def test_an_account_usage_says_nothing_of_is_not_taken_for_signed_out(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset))  # 副号's /usage fails.
        result, runs, notes = self.run_turn()
        self.assertEqual((result.outcome.error_code, len(runs)), ("quota_exhausted", 1))
        self.assertTrue(result.failure_detail.endswith("换副号开新会话接着做"), result.failure_detail)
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
            self.assertIsNone(turn({"code": "quota_exhausted", "error": "You have exhausted your quota on this model."}))
        note = turn.relayed["words"]
        self.assertTrue(note.startswith("主号的 Gemini 额度用完了（") and note.endswith("恢复），换副号开新会话接着做"), note)
        self.assertFalse(self.probes.exists())  # Nothing asked: the other topic did.
        self.assertIn("followed run=33333333 from=主号 to=副号", (self.state / "accounts.log").read_text())

    def choose(self, **fields):
        """The owner's 只用这个号 (``only``) or 暂停 (``paused``) as the state keeps it (older pages set them)."""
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
        self.assertNotIn("only", state)  # Paused, it is no longer the only one.
        self.assertEqual(agy_accounts.pick(state, agy_accounts.load(), "gemini", time.time()).name, "副号")

    def test_the_snapshots_are_made_from_the_state_one_a_group(self):
        reset = time.time() + 3600
        self.accounts(spent={"main": "after-steps"}, main=usage(gemini_5h=0, reset_5h=reset), b=usage(third_5h=0.3))
        self.run_turn()
        self.probes.unlink()
        written = agy_accounts.snapshots(self.ctx.state_dir)
        self.assertEqual(written, ["agy.gemini", "agy.3p"])
        self.assertFalse(self.probes.exists())  # Made from the state: no account asked.
        store = quota.Store(self.ctx.state_dir)
        gemini, third = store.read("agy.gemini"), store.read("agy.3p")
        self.assertEqual((gemini["kind"], gemini["title"], gemini["switched"]["to"]), ("agy", "Antigravity · Gemini", "副号"))
        main, b = gemini["snapshot"]["accounts"]
        self.assertEqual((main["alias"], main["state"], b["state"], b.get("active")), ("主号", "spent", "ok", True))
        self.assertAlmostEqual(main["available_at"], reset, delta=2)
        self.assertEqual([(w["kind"], w["used"]) for w in main["windows"]], [("5h", 1.0), ("7d", 0.0)])
        self.assertEqual(quota.pool(gemini["snapshot"]), {"usable": 1, "total": 2, "next_available_at": None})
        main3, b3 = third["snapshot"]["accounts"]
        self.assertEqual((main3.get("active"), b3.get("active")), (True, None))  # Claude/GPT still on 主号.
        self.assertEqual([w["used"] for w in b3["windows"] if w["kind"] == "5h"], [0.7])
        # An account named after an e-mail is shown by its number; off, the agy snapshots go.
        self.assertEqual(agy_accounts.alias_of(agy_accounts.Account("someone@example.com", None), 2), "号 2")
        self.config.unlink()
        self.assertEqual(agy_accounts.snapshots(self.ctx.state_dir), [])
        self.assertEqual(store.entries(), [])

    def log_in(self, cli, *emails, tail=""):
        """An agy cli.log of the sign-ins it logged (the line agy 1.5.14 writes), then ``tail``."""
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
        self.assertFalse([path for path in opened if agy_homes.TOKEN in path], opened)  # The login's file is never opened.
        main, spare = quota.Store(self.ctx.state_dir).read("agy.gemini")["snapshot"]["accounts"]
        self.assertEqual((main["alias"], main["login"], spare["login"]), ("主号", "main@example.com", "spare@example.com"))
        self.assertEqual(agy_accounts.login_email(self.root / "nowhere"), "")
        # The log is gone (agy starts a new one): the e-mail seen last stays; one never seen leaves the name to show.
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
                         ["gemini", "3p"])  # Only ids that make a source id of their own.

    def test_the_snapshot_entries_say_which_accounts_ran_a_turn_in_each_group_this_week(self):
        now = time.time()
        records = agy_accounts.Records(self.ctx.state_dir)
        for at, account, group in ((now - 3600, "主号", "gemini"), (now - 8 * 86400, "副号", "gemini"),
                                   (now - 2 * 86400, "副号", "3p")):
            records.turn({"at": round(at), "run": "r", "account": account, "group": group, "model": "m"})
        with (self.state / "turns.jsonl").open("a") as turns:
            turns.write("not json\n{\"at\": \"x\"}\n")  # Rows that do not read are skipped.
        agy_accounts.snapshots(self.ctx.state_dir)
        store = quota.Store(self.ctx.state_dir)
        self.assertEqual((store.read("agy.gemini")["recent"], store.read("agy.3p")["recent"]), (["主号"], ["副号"]))

    def test_agy_as_installs_as_a_copy_that_needs_nothing_else(self):
        folder = self.root / "bin"
        target = agy_homes.install(folder)
        self.assertEqual(target, folder / "agy-as")
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)  # Executable (the test's /dev/shm is noexec: not run here).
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
        agy_homes.install(old)  # The link itself replaced, what it pointed at left alone.
        self.assertEqual(agy_homes.link_problem(old), "")
        # A script of one's own that runs the extension's copy of an older release: said too, replaced the same way.
        (old / "agy-as").write_text("#!/bin/sh\nexec python3 /absolute/releases/x/extensions/covey_internal/bin/agy_as.py\n")
        self.assertIn("还在找扩展里的旧文件", agy_homes.link_problem(old))
        agy_homes.install(old)
        self.assertEqual(agy_homes.link_problem(old), "")
        self.assertEqual((self.root / "covey_internal" / "bin" / "agy_as.py").read_text(), "")


if __name__ == "__main__":
    unittest.main()


class ProbeAtOnceTest(unittest.TestCase):
    def test_every_accounts_usage_is_read_at_once_the_same_accounts_as_before(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        accounts = [agy_accounts.Account("主号", None), agy_accounts.Account("副号", "/absolute/b"),
                    agy_accounts.Account("三号", "/absolute/c")]
        asked = []

        def slow(records, command, account, real, environ, run=""):
            time.sleep(0.5)
            asked.append(account.name)
        with mock.patch.object(agy_accounts, "load", return_value=accounts), \
                mock.patch.object(agy_accounts, "signed_in", return_value=True), \
                mock.patch.object(agy_accounts, "read_usage", slow):
            began = time.monotonic()
            done = agy_accounts.probe_accounts(state, ["agy"], {"HOME": str(state)}, which="all")
            self.assertLess(time.monotonic() - began, 1.2)  # The slowest, not the sum (1.5 s).
        self.assertEqual((done, sorted(asked)), (["主号", "副号", "三号"], sorted(["主号", "副号", "三号"])))



class RelayTests(unittest.TestCase):
    """T1208 at the Bridge: a turn whose conversation's account is out starts a new conversation (app/turns/sessions.py
    ``relay``: the pointer cleared before the turn claims anything) handed what the topic did, nothing asked of a model
    (app/launch/switch_handoff.py ``relay_handoff``)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctx = make_context(self.root, model="gemini-4-neon", effort="")
        self.why = ""
        self.logs = []
        from covey.app.turns.sessions import Sessions
        from covey.backends.agy.bridge import AGY_SPEC
        backend = SimpleNamespace(session_refusal=lambda _ctx, _sid: self.why)
        self.sessions = Sessions(SimpleNamespace(backend=backend, spec=AGY_SPEC),
                                 runtime=SimpleNamespace(session_lock=threading.Lock(), log=self.logs.append))

    def point(self, sid):
        from covey.core.session_state import capture_session_state, compare_and_set_session
        revision, old = capture_session_state(self.ctx.session_path, UUID_RE)
        self.assertTrue(compare_and_set_session(self.ctx.session_path, UUID_RE, revision, old, sid))
        return capture_session_state(self.ctx.session_path, UUID_RE)

    def test_a_conversation_whose_account_is_out_is_not_resumed_and_the_turn_is_told_why(self):
        revision, sid = self.point(SID)
        job = SimpleNamespace(session_relay={})
        self.assertEqual(self.sessions.relay(self.ctx, job, revision, sid), (revision, SID))  # Its account is fine.
        self.assertEqual(job.session_relay, {})
        self.why = "原会话在主号上，主号的 Gemini 额度用完了（03:10 恢复）"
        self.assertEqual(self.sessions.relay(self.ctx, job, revision - 1, sid), (revision - 1, SID))  # Changed meanwhile.
        new_revision, new_sid = self.sessions.relay(self.ctx, job, revision, sid)
        self.assertIsNone(new_sid)
        self.assertGreater(new_revision, revision)
        self.assertEqual(self.sessions.read_session_id(self.ctx.session_path), None)
        self.assertEqual(job.session_relay, {"from": SID, "why": self.why})
        self.assertTrue(any("not resumed" in line for line in self.logs), self.logs)

    def test_the_new_conversation_gets_the_transcript_and_the_old_ones_last_steps(self):
        from covey.app.launch import switch_handoff
        read = []
        backend = SimpleNamespace(session_digest=lambda _ctx, sid, limit: read.append((sid, limit)) or "#3 工具 run_command: pytest",
                                  capabilities=lambda ctx: HarnessCapabilities(provides=frozenset({"session_digest"})))
        relay = {"from": SID, "why": "原会话在主号上，主号的 Gemini 额度用完了（03:10 恢复）"}
        with mock.patch.object(switch_handoff, "read_topic", return_value={"topic_id": "t1", "binding_revision": 2}), \
                mock.patch.object(switch_handoff, "write_transcript", return_value=(Path("/absolute/transcript-r2.md"), 4)):
            note = switch_handoff.relay_handoff(self.ctx, backend, relay)
        self.assertEqual(read, [(SID, switch_handoff.RELAY_DIGEST)])
        self.assertIn("本话题原来的会话不能接着用了：原会话在主号上，主号的 Gemini 额度用完了（03:10 恢复）。", note)
        self.assertIn("会话不带到别的账号上续，这一轮是新会话", note)
        self.assertIn("完整会话记录：/absolute/transcript-r2.md（共 4 轮", note)
        self.assertIn("#3 工具 run_command: pytest", note)
        self.assertIn("做完的不要重做", note)
        # Without a transcript or a record of its own the note still says why; without a relay there is none.
        bare = switch_handoff.relay_note(relay["why"], None, 0)
        self.assertNotIn("完整会话记录", bare)
        self.assertNotIn("原会话最后做到哪", bare)
        self.assertEqual(switch_handoff.relay_handoff(self.ctx, backend, {}), "")
