"""Versioned release helpers (core/versions.py), scripts/release.py and versioned upgrade reporting."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from covey.app.panels import auto_upgrade, self_upgrade
from covey.core import versions
from covey.service import doctor_baseline, doctor_words

REPO = Path(__file__).resolve().parent.parent
RELEASE_SCRIPT = REPO / "scripts" / "release.py"
ASSEMBLE_SCRIPT = REPO / "scripts" / "assemble_release.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], env={**os.environ, **GIT_ENV},
                          capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise AssertionError(f"git {args} failed: {done.stderr or done.stdout}")
    return done.stdout.strip()


class VersionParsingTests(unittest.TestCase):
    def test_semver_normalization_and_ordering(self):
        self.assertEqual(versions.normalize_tag("0.3.0"), "v0.3.0")
        self.assertEqual(versions.normalize_tag("v0.3.0-ext.2"), "v0.3.0-ext.2")
        self.assertEqual(versions.normalize_tag("not-a-ver"), "")
        self.assertEqual(versions.core_version_of("v0.3.0-ext.2"), "v0.3.0")
        self.assertTrue(versions.is_ext_patch("v0.3.0-ext.1"))
        self.assertFalse(versions.is_ext_patch("v0.3.0"))
        ordered = ["v0.2.0", "v0.3.0", "v0.3.0-ext.1", "v0.3.0-ext.2", "v0.3.1", "v1.0.0"]
        parsed = [versions.parse_version(item) for item in ordered]
        self.assertEqual(parsed, sorted(parsed))
        self.assertTrue(versions.valid_version_label("v0.3.0"))
        self.assertTrue(versions.valid_version_label("v0.3.0+dev.7512d750"))
        self.assertFalse(versions.valid_version_label("latest"))

    def test_parse_release_note_and_changelog(self):
        note = """---
version: v0.3.0
date: 2026-12-05
title: 版本化发布上线
---

## 亮点
- 支持语义化版本号与中文发布说明
- 支持按版本号一键升级与回滚

## 升级注意
- 首次切换后旧配置项自动兼容

### Highlights (English)
- Should not appear in Chinese highlights
"""
        parsed = versions.parse_release_note(note)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["version"], "v0.3.0")
        self.assertEqual(parsed["date"], "2026-12-05")
        self.assertEqual(parsed["title"], "版本化发布上线")
        self.assertEqual(len(parsed["highlights"]), 2)
        self.assertEqual(parsed["breaking"], ["首次切换后旧配置项自动兼容"])

        changelog = """# 更新记录

## [Unreleased]

## [0.3.0] - 2026-12-05

### Added 新增
- 新增版本发布工具

### Added (English)
- Added release script

### Removed 移除
- 移除过期旧兼容

## [0.2.0] - 2026-12-02

### Changed 变更
- 旧版本内容
"""
        only = versions.parse_changelog(changelog, version="v0.3.0")
        self.assertEqual(len(only), 1)
        self.assertEqual(only[0]["version"], "v0.3.0")
        self.assertEqual(only[0]["highlights"], ["新增版本发布工具"])
        self.assertEqual(only[0]["breaking"], ["移除过期旧兼容"])


class GitVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "core"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "pyproject.toml").write_text('[project]\nname = "covey"\nversion = "0.2.0"\n', encoding="utf-8")
        (self.repo / "CHANGELOG.md").write_text(
            "# 更新记录\n\n## [Unreleased]\n\n### Added 新增\n\n- 新增版本化发布能力\n\n"
            "## [0.2.0] - 2026-12-02\n\n### Changed 变更\n\n- 上一版本变更\n",
            encoding="utf-8",
        )
        (self.repo / "covey").mkdir()
        (self.repo / "covey" / "__init__.py").write_text("", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "init v0.2.0")
        self.v020 = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "tag", "-a", "v0.2.0", "-m", "Covey v0.2.0")
        (self.repo / "feature.txt").write_text("hello\n", encoding="utf-8")
        git(self.repo, "add", "feature.txt")
        git(self.repo, "commit", "-q", "-m", "新增功能说明")
        self.dev_head = git(self.repo, "rev-parse", "HEAD")

    def test_describe_commit_and_releases_between(self):
        self.assertEqual(versions.describe_commit(self.repo, self.v020), "v0.2.0")
        self.assertEqual(versions.describe_commit(self.repo, self.dev_head), f"v0.2.0+dev.{self.dev_head[:8]}")

        # Dry-run release script makes no changes
        dry = subprocess.run([sys.executable, "-B", str(RELEASE_SCRIPT), "--repo", str(self.repo),
                              "--version", "v0.3.0", "--skip-privacy", "--json"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        info = json.loads(dry.stdout.strip().splitlines()[-1])
        self.assertEqual((info["tag"], info["applied"], info["prev_tag"]), ("v0.3.0", False, "v0.2.0"))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.dev_head)

        # Apply creates commit + annotated tag and updates pyproject.toml & CHANGELOG.md
        applied = subprocess.run([sys.executable, "-B", str(RELEASE_SCRIPT), "--repo", str(self.repo),
                                  "--version", "v0.3.0", "--date", "2026-12-05", "--apply", "--skip-privacy", "--json"],
                                 env={**os.environ, **GIT_ENV}, capture_output=True, text=True, timeout=60)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        res = json.loads(applied.stdout.strip().splitlines()[-1])
        self.assertTrue(res["applied"])
        self.assertIn('version = "0.3.0"', (self.repo / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("## [0.3.0] - 2026-12-05", (self.repo / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertEqual(versions.describe_commit(self.repo, res["commit"]), "v0.3.0")

        between = versions.releases_between(self.repo, self.v020, res["commit"], notes_dir="", changelog="CHANGELOG.md")
        self.assertEqual(len(between), 1)
        self.assertEqual(between[0]["version"], "v0.3.0")
        self.assertIn("新增版本化发布能力", between[0]["highlights"])

        # Reject lower or duplicate version
        dup = subprocess.run([sys.executable, "-B", str(RELEASE_SCRIPT), "--repo", str(self.repo),
                              "--version", "v0.3.0", "--skip-privacy"], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(dup.returncode, 0)

    def test_assemble_release_writes_version_in_manifest(self):
        out = self.tmp / "rel"
        done = subprocess.run([sys.executable, "-B", str(ASSEMBLE_SCRIPT), "--core", str(self.repo),
                               "--core-ref", self.v020, "--out", str(out), "--channel", "stable"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        manifest = versions.read_manifest(out)
        self.assertEqual(manifest["version"], "v0.2.0")
        self.assertEqual(manifest["channel"], "stable")


class UpgradeReportingTests(unittest.TestCase):
    def test_self_upgrade_and_auto_upgrade_carry_version_fields(self):
        raw = {
            "live": "aaaaaaaa-bbbbbbbb",
            "latest": "aaaaaaaa-cccccccc",
            "live_version": "v0.2.0",
            "latest_version": "v0.3.0",
            "channel": "stable",
            "releases": [{"version": "v0.3.0", "date": "2026-12-05", "title": "正式版",
                          "highlights": ["新增中文更新要点"], "breaking": ["注意项"]}],
            "bridge": True,
            "web": {"kind": "app", "current": False, "manual": False},
            "count": 3,
            "changes": [{"repo": "covey", "sha": "cccccccc", "subject": "提交", "at": 1795600000}],
            "blocked": "",
        }
        cleaned = self_upgrade.clean_status(raw)
        self.assertEqual((cleaned["live_version"], cleaned["latest_version"], cleaned["channel"]),
                         ("v0.2.0", "v0.3.0", "stable"))
        self.assertEqual(cleaned["releases"][0]["version"], "v0.3.0")

        msg = auto_upgrade.words({
            "state": auto_upgrade.DONE,
            "to": "aaaaaaaa-cccccccc",
            "to_version": "v0.3.0",
            "channel": "stable",
            "highlights": ["新增中文更新要点"],
            "changes": ["提交"],
            "count": 3,
        }, "05:00")
        self.assertIn("v0.3.0（正式版）", msg)
        self.assertIn("新增中文更新要点", msg)

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "upgrade").mkdir()
            (state / "upgrade" / "status.json").write_text(json.dumps({**cleaned, "checked_at": 1795600000}))
            row = doctor_baseline.upgrade_row(state, "aaaaaaaa-bbbbbbbb", {})
            self.assertEqual(row["check"]["live_version"], "v0.2.0")
            self.assertEqual(row["check"]["latest_version"], "v0.3.0")
            lines = doctor_words.upgrade_rows(row)
            self.assertTrue(any("v0.2.0（aaaaaaaa-bbbbbbbb）" in text and "v0.3.0（aaaaaaaa-cccccccc）" in text
                                for _, text, _ in lines))
