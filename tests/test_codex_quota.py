"""Codex 的额度 (docs/quota.md): the signed-in ChatGPT account's limits read off the App Server's account/rateLimits/read
(backends/codex/quota.py) and kept as one quota source among the others (gates.QUOTA_SOURCE, app/account_pools.py
``sources``, the quota watch and the page's 刷新)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO

from covey.app import account_pools
from covey.app.panels import quota_watch
from covey.app.web import web_quota
from covey.backends.codex import quota as codex_quota
from covey.backends.codex.bridge import CodexBackend
from covey.core import gates, quota, quota_sources
from covey.core.harness import backend_capabilities

NOW = 1_800_000_000
SIGNED_IN = {"account": {"type": "chatgpt", "email": "someone@example.com", "planType": "pro"}, "requiresOpenaiAuth": True,
             "userId": "user-fake0000"}
WEEK = {"usedPercent": 0, "windowDurationMins": 10080, "resetsAt": NOW + 6 * 86400}


def limits(primary=None, secondary=None, allowed=True, others=None, **bucket):
    main = {"limitId": "codex", "limitName": None, "primary": primary, "secondary": secondary, "planType": "pro",
            "rateLimitReachedType": None, "credits": {"hasCredits": True, "unlimited": False, "balance": "12.5"}, **bucket}
    return {"accountId": "acct-fake0000", "ordinaryUsageAllowed": allowed, "rateLimits": main,
            "rateLimitsByLimitId": {"codex": main, **(others or {})}}


# A stand-in for ``codex app-server --stdio``: answers initialize, account/read and account/rateLimits/read with the
# answers it is given; "hang" never answers the read.
FAKE_SERVER = """
import json, sys
signed_in, read = json.loads(sys.argv[1]), json.loads(sys.argv[2])
for line in sys.stdin:
    row = json.loads(line)
    method, rid = row.get("method"), row.get("id")
    if rid is None:
        continue
    if method == "initialize":
        answer = {"result": {"userAgent": "fake"}}
    elif method == "account/read":
        answer = {"result": signed_in}
    elif read == "hang":
        continue
    elif isinstance(read, dict) and "error" in read:
        answer = read
    else:
        answer = {"result": read}
    sys.stdout.write(json.dumps({"id": rid, **answer}) + "\\n")
    sys.stdout.flush()
"""


class SnapshotTest(unittest.TestCase):
    """What the answers become: format 1, and nothing of the sign-in but the readings."""

    def test_a_weekly_window_alone_is_one_account_with_one_week_column(self):
        shown = codex_quota.snapshot(SIGNED_IN, limits(primary=WEEK), NOW)
        self.assertEqual(shown, {"schema": 1, "title": "Codex", "collected_at": NOW, "ttl": codex_quota.TTL, "accounts": [
            {"alias": "ChatGPT 账号", "state": "ok", "available_at": None,
             "windows": [{"kind": "7d", "label": "周", "used": 0.0, "resets_at": NOW + 6 * 86400}]}]})
        self.assertEqual(quota.parse(shown)["accounts"][0]["windows"][0]["kind"], "7d")

    def test_the_five_hour_and_the_weekly_window_by_their_length_or_by_their_slot(self):
        five = {"usedPercent": 42, "windowDurationMins": 300, "resetsAt": NOW + 3600}
        week = {"usedPercent": 80, "windowDurationMins": 10080, "resetsAt": NOW + 86400}
        windows = codex_quota.snapshot(SIGNED_IN, limits(primary=five, secondary=week), NOW)["accounts"][0]["windows"]
        self.assertEqual([(w["kind"], w["label"], w["used"]) for w in windows], [("5h", "5 小时", 0.42), ("7d", "周", 0.8)])
        # An App Server that gives no length had the 5-hour window first and the weekly one second.
        bare = codex_quota.snapshot(SIGNED_IN, limits(primary={"usedPercent": 10}, secondary={"usedPercent": 20}), NOW)
        self.assertEqual([w["kind"] for w in bare["accounts"][0]["windows"]], ["5h", "7d"])
        odd = codex_quota.snapshot(SIGNED_IN, limits(primary={"usedPercent": 5, "windowDurationMins": 720}), NOW)
        self.assertEqual(odd["accounts"][0]["windows"][0]["kind"], "other")

    def test_whether_it_can_be_used_is_the_servers_word(self):
        five = {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": NOW + 3600}
        week = {"usedPercent": 60, "windowDurationMins": 10080, "resetsAt": NOW + 86400}
        spent = codex_quota.snapshot(SIGNED_IN, limits(primary=five, secondary=week, allowed=False), NOW)["accounts"][0]
        self.assertEqual((spent["state"], spent["available_at"]), ("spent", NOW + 3600))  # The full window's reset.
        # The server says ordinary use is still allowed at 100%: it is.
        self.assertEqual(codex_quota.snapshot(SIGNED_IN, limits(primary=five), NOW)["accounts"][0]["state"], "ok")
        # The server says nothing: a reached limit or a full window says spent.
        unsaid = codex_quota.snapshot(SIGNED_IN, limits(primary=five, allowed=None), NOW)["accounts"][0]
        self.assertEqual((unsaid["state"], unsaid["available_at"]), ("spent", NOW + 3600))
        reached = limits(primary=week, allowed=None, rateLimitReachedType="workspace_member_usage_limit_reached")
        self.assertEqual(codex_quota.snapshot(SIGNED_IN, reached, NOW)["accounts"][0]["state"], "spent")
        self.assertEqual(quota.pool(quota.parse(codex_quota.snapshot(SIGNED_IN, limits(primary=five, allowed=False), NOW))),
                         {"usable": 0, "total": 1, "next_available_at": NOW + 3600})

    def test_a_model_of_its_own_limit_is_an_account_of_its_own_and_nothing_is_summed(self):
        spark = {"limitId": "codex_spark", "limitName": "GPT-5.3-Codex-Spark",
                 "primary": {"usedPercent": 30, "windowDurationMins": 300, "resetsAt": NOW + 600}}
        unnamed = {"limitId": "codex_" + "x" * 30, "primary": {"usedPercent": 1, "windowDurationMins": 10080}}
        shown = codex_quota.snapshot(SIGNED_IN, limits(primary=WEEK, others={"codex_spark": spark,
                                                                              unnamed["limitId"]: unnamed}), NOW)
        self.assertIs(shown["pooled"], False)
        self.assertEqual([a["alias"] for a in shown["accounts"]], ["ChatGPT 账号", "GPT-5.3-Codex-Spark", "其他额度 2"])
        self.assertEqual(len(quota.parse(shown)["accounts"]), 3)

    def test_nothing_to_show_without_a_chatgpt_sign_in_or_without_any_limit(self):
        for signed_in in ({"account": None, "requiresOpenaiAuth": True}, {"account": {"type": "apiKey"}},
                          {"account": {"type": "amazonBedrock"}}, {}):
            with self.subTest(signed_in=signed_in):
                self.assertIsNone(codex_quota.snapshot(signed_in, limits(primary=WEEK), NOW))
        self.assertIsNone(codex_quota.snapshot(SIGNED_IN, None, NOW))
        self.assertIsNone(codex_quota.snapshot(SIGNED_IN, limits(), NOW))  # No window and usable: no limit to show.
        self.assertEqual(codex_quota.snapshot(SIGNED_IN, limits(allowed=False), NOW)["accounts"][0]["state"], "spent")

    def test_no_email_account_id_plan_or_balance_leaves(self):
        text = json.dumps(codex_quota.snapshot(SIGNED_IN, limits(primary=WEEK), NOW), ensure_ascii=False)
        for secret in ("someone@example.com", "acct-fake0000", "user-fake0000", "pro", "12.5", "credits"):
            self.assertNotIn(secret, text)


class ReadTest(unittest.TestCase):
    """The App Server asked and closed; what ``main`` prints for each way it goes."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        (self.dir / "fake_codex.py").write_text(FAKE_SERVER)

    def command(self, signed_in, read):
        return [sys.executable, "-I", str(self.dir / "fake_codex.py"), json.dumps(signed_in), json.dumps(read)]

    def outcome(self, signed_in, read):
        return codex_quota.outcome(self.command(signed_in, read), now=NOW)

    def test_a_signed_in_account_gives_its_snapshot(self):
        self.assertEqual(self.outcome(SIGNED_IN, limits(primary=WEEK)),
                         codex_quota.snapshot(SIGNED_IN, limits(primary=WEEK), NOW))

    def test_no_codex_and_no_chatgpt_sign_in_are_absent(self):
        self.assertEqual(codex_quota.outcome([str(self.dir / "no-such-codex")]), {"status": "absent"})
        self.assertEqual(self.outcome({"account": {"type": "apiKey"}}, limits(primary=WEEK)), {"status": "absent"})

    def test_an_error_or_no_answer_says_why(self):
        said = self.outcome(SIGNED_IN, {"error": {"code": -32603, "message": "failed to fetch codex rate limits"}})
        self.assertEqual(said, {"status": "error", "error": "Codex 读额度出错：failed to fetch codex rate limits"})
        with mock.patch.object(codex_quota, "READ_SECONDS", 1):
            self.assertEqual(self.outcome(SIGNED_IN, "hang"), {"status": "error", "error": "Codex 1 秒内没有读到额度"})

    def test_the_quota_watch_reads_it_like_any_command_source(self):
        """The backend's source through bin/covey_codex_quota.py, kept by core/quota_sources.py ``take``: the page's entry."""
        store = quota.Store(self.dir / "state")
        source = CodexBackend.quota_source(self.command(SIGNED_IN, limits(primary=WEEK)))
        self.assertEqual((source.id, source.kind, source.timeout), ("codex", "command", codex_quota.SOURCE_TIMEOUT))
        entry = quota_sources.take(store, source)
        self.assertEqual((entry["error"], entry["title"]), ("", "Codex"))
        self.assertEqual(entry["snapshot"]["accounts"][0]["windows"][0]["kind"], "7d")
        failed = quota_sources.take(store, CodexBackend.quota_source(self.command(SIGNED_IN, {"error": {"message": "boom"}})))
        self.assertEqual((failed["error"], failed["stale"]), ("Codex 读额度出错：boom", True))  # The last reading stays.
        absent = quota_sources.take(quota.Store(self.dir / "other"), CodexBackend.quota_source([str(self.dir / "none")]))
        self.assertTrue(absent["absent"])
        self.assertEqual(web_quota.view(self.dir / "other")["sources"], [])  # The page draws no row for it.


class SourceTest(unittest.TestCase):
    """Which Harness gives a source, and where the watch and 刷新 take it."""

    @staticmethod
    def apps(command=("codex",)):
        return {"codex": SimpleNamespace(harness=SimpleNamespace(context=SimpleNamespace(backend_cmd=list(command)))),
                "claude": SimpleNamespace(harness=SimpleNamespace(context=SimpleNamespace(backend_cmd=["claude"])))}

    def test_codex_declares_it_on_this_machine_only(self):
        local = backend_capabilities(CodexBackend(), None)
        self.assertTrue(gates.provided(local, gates.QUOTA_SOURCE))
        self.assertFalse(gates.provided(local, gates.QUOTA_SOURCE, device=True))

    def test_an_enabled_codex_is_read_with_the_command_its_turns_run(self):
        with mock.patch.object(quota_sources, "sources", return_value=([], "")):
            found, problem = account_pools.sources(self.apps(["/absolute/codex-wrapper", "--profile", "x"]))
            self.assertEqual(([s.id for s in found], problem), (["codex"], ""))
            self.assertEqual(found[0].argv[-3:], ("/absolute/codex-wrapper", "--profile", "x"))
            self.assertEqual(found[0].argv[1:3], ("-B", str(REPO / "bin" / "covey_codex_quota.py")))
            self.assertEqual(account_pools.sources({})[0], [])  # Codex not enabled in this Bridge: not read.
        same = quota_sources.Source("codex", "command", argv=("/absolute/other",))
        mine = quota_sources.Source("vps", "command", argv=("/absolute/vps",))
        with mock.patch.object(quota_sources, "sources", return_value=([same, mine], "")):
            self.assertEqual([s.argv[-1] for s in account_pools.sources(self.apps())[0]], ["codex", "/absolute/vps"])

    def test_the_watch_and_the_refresh_read_the_harness_sources(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(state, ignore_errors=True))
        source = quota_sources.Source("codex", "command", argv=("/absolute/codex-quota",))
        with mock.patch.object(account_pools, "sources", return_value=([source], "")) as given, \
                mock.patch.object(quota_sources, "refresh", return_value=["codex"]) as read:
            apps = self.apps()
            watch = quota_watch.QuotaWatch(SimpleNamespace(log=lambda line: None), apps=apps)
            self.assertEqual(watch.tick(SimpleNamespace(state_dir=state))[:1], ["codex"])
            self.assertIs(given.call_args.args[0], apps)
            self.assertEqual(read.call_args_list[0].args[1], [source])
            refresher = web_quota.Refresher(state, apps=lambda: apps, limit=5)
            refresher.work(0)
            self.assertIs(given.call_args.args[0], apps)
            self.assertEqual((read.call_args.args[1], read.call_args.kwargs), ([source], {"force": True}))


if __name__ == "__main__":
    unittest.main()
