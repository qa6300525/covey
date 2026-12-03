"""Tests for automatic cache reading, hourly refresh checks, and manual refresh in covey/app/web_quota.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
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
                "llmbox": {
                    "resource": "llmbox",
                    "name": "LLMBOX",
                    "status": "ok",
                    "windows": [{"id": "d", "label": "Daily Limits", "remainingPct": 98.7, "resetsAt": "2026-12-03T16:00:00Z"}],
                    "balances": [],
                    "lastAttemptAt": now - 120,
                    "lastSuccessAt": now - 120,
                },
                "antigravity": {
                    "resource": "antigravity",
                    "name": "Antigravity",
                    "status": "ok",
                    "windows": [{"id": "w", "label": "Gemini · 每周", "remainingPct": 11.2, "resetsAt": "2026-12-08T06:00:00Z"}],
                    "balances": [],
                    "lastAttemptAt": now - 120,
                    "lastSuccessAt": now - 120,
                },
            }
        }
        (self.quota_state / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
        snap = web_quota.read_cached(now)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual([r["id"] for r in snap["resources"]], ["antigravity", "llmbox"])
        self.assertFalse(snap["resources"][0]["stale"])
        self.assertGreater(web_quota.stamp(), 0)
        self.assertFalse(web_quota.auto_due(now))
        # Past 1 hour -> due for automatic refresh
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


if __name__ == "__main__":
    unittest.main()
