"""Tests for automatic cache reading, hourly refresh checks, manual refresh, and quota_config management in covey/app/web_quota.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from covey.app import web_quota


class WebQuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_home = self.root / "covey-data"
        self.quota_state = self.root / "quota-state"
        self.data_home.mkdir(parents=True)
        self.quota_state.mkdir(parents=True)
        self.collector = self.root / "fake_collector.py"
        self.collector.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home)})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _write_config(self) -> None:
        (self.data_home / "resource-quota.json").write_text(
            json.dumps({"collector": str(self.collector), "state_dir": str(self.quota_state)}),
            encoding="utf-8",
        )

    def test_unconfigured_returns_none_and_zero_stamp(self) -> None:
        self.assertIsNone(web_quota.read_cached())
        self.assertEqual(web_quota.stamp(), 0)
        self.assertFalse(web_quota.auto_due())

    def test_read_cached_orders_default_resources_and_detects_hourly_due(self) -> None:
        self._write_config()
        now = 1_800_000_000.0
        cache = {
            "resources": {
                k: {
                    "resource": k,
                    "name": k.upper(),
                    "status": "ok",
                    "windows": [{"id": "w", "label": "每周", "remainingPct": 80.0, "resetsAt": "2026-12-08T06:00:00Z"}],
                    "balances": [],
                    "lastAttemptAt": now - 120,
                    "lastSuccessAt": now - 120,
                }
                for k in ("llmbox", "antigravity", "claude", "codex", "claude_ny", "claude_share")
            }
        }
        (self.quota_state / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
        snap = web_quota.read_cached(now)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual([r["id"] for r in snap["resources"]][:4], ["antigravity", "claude", "codex", "llmbox"])
        self.assertEqual(len(snap["catalog"]), 6)
        self.assertFalse(snap["resources"][0]["stale"])
        self.assertGreater(web_quota.stamp(), 0)
        self.assertFalse(web_quota.auto_due(now))
        self.assertTrue(web_quota.auto_due(now + 3601))
        stale_snap = web_quota.read_cached(now + 3700)
        assert stale_snap is not None
        self.assertTrue(stale_snap["resources"][0]["stale"])

    def test_manual_refresh_saves_skip_and_posts_upsert(self) -> None:
        self._write_config()
        posted = []
        fake_stdout = json.dumps({
            "resources": [
                {
                    "resource": "codex",
                    "name": "Codex",
                    "status": "ok",
                    "stale": False,
                    "lastSuccessAt": 1_800_000_000.0,
                    "windows": [{"id": "w", "label": "每周", "remainingPct": 92.0, "resetsAt": None}],
                    "balances": [{"label": "Credits", "remaining": 0}],
                }
            ]
        }).encode("utf-8")

        with mock.patch("subprocess.run") as run_mock:
            run_mock.return_value = mock.Mock(stdout=fake_stdout)
            msg = web_quota.refresh(lambda method, url, body: posted.append((method, url, body)), ["claude_share"])

        self.assertEqual(msg, "已读取额度")
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][2]["items"][0]["key"], "resource_quota")
        saved_skip = json.loads((self.quota_state / "covey-web-skip.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_skip, {"skip": ["claude_share"]})

    def test_configure_remove_restore_update_and_injection_guard(self) -> None:
        self._write_config()
        now = 1_800_000_000.0
        (self.quota_state / "config.json").write_text(
            json.dumps({"claudeNY": {"host": "ny-box", "account": "alice"}, "codexAuth": "/tmp/auth.json"}),
            encoding="utf-8",
        )
        (self.quota_state / "cache.json").write_text(
            json.dumps({
                "resources": {
                    "claude_ny": {"resource": "claude_ny", "name": "Claude · 纽约", "status": "ok", "windows": [], "balances": [], "lastAttemptAt": now, "lastSuccessAt": now},
                    "codex": {"resource": "codex", "name": "Codex", "status": "ok", "windows": [], "balances": [], "lastAttemptAt": now, "lastSuccessAt": now},
                }
            }),
            encoding="utf-8",
        )
        posted = []
        req = lambda method, url, body: posted.append(body["items"][0]["data"])

        # 1. Remove claude_ny -> added to disabled, pruned from cache.json and pushed resources
        msg_rm = web_quota.configure(req, {"action": "remove", "id": "claude_ny"})
        self.assertIn("已删除", msg_rm)
        latest = posted[-1]
        self.assertNotIn("claude_ny", [r["id"] for r in latest["resources"]])
        ny_cat = next(c for c in latest["catalog"] if c["id"] == "claude_ny")
        self.assertTrue(ny_cat["removed"])
        disk_cache = json.loads((self.quota_state / "cache.json").read_text())["resources"]
        self.assertNotIn("claude_ny", disk_cache)

        # 2. Reject option-injection in SSH host or local path
        with self.assertRaises(ValueError):
            web_quota.configure(req, {"action": "update", "id": "claude_ny", "fields": {"host": "-oProxyCommand=evil"}})
        with self.assertRaises(ValueError):
            web_quota.configure(req, {"action": "update", "id": "codex", "fields": {"codexAuth": "../relative/auth.json"}})

        # 3. Rename only -> no subprocess spawn, updates name immediately
        with mock.patch("subprocess.run") as run_mock:
            msg_rn = web_quota.configure(req, {"action": "update", "id": "codex", "name": "Codex 主力号"})
            run_mock.assert_not_called()
        self.assertIn("Codex 主力号", msg_rn)
        self.assertEqual(next(r for r in posted[-1]["resources"] if r["id"] == "codex")["name"], "Codex 主力号")

        # 4. Restore claude_ny + update connection field -> triggers single-source collector refresh
        fake_stdout = json.dumps({
            "resources": [
                {"resource": "claude_ny", "name": "Claude · 纽约", "status": "ok", "stale": False, "lastSuccessAt": now, "windows": [], "balances": []},
                {"resource": "codex", "name": "Codex 主力号", "status": "ok", "stale": False, "lastSuccessAt": now, "windows": [], "balances": []},
            ]
        }).encode("utf-8")
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=fake_stdout)) as run_mock:
            msg_rs = web_quota.configure(req, {"action": "restore", "id": "claude_ny"})
            self.assertIn("已添加", msg_rs)
            self.assertIn("--source", run_mock.call_args.args[0])
            self.assertIn("claude_ny", [r["id"] for r in posted[-1]["resources"]])


if __name__ == "__main__":
    unittest.main()
