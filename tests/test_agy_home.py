"""Tests for AGY 24KB rules-file splitting budget deducting the owner's own GEMINI.md (FEAT-048)."""
from __future__ import annotations

import logging
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from covey.backends.agy import home as agy_home


class AgyHomeRulesBudgetTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="agy-home-budget-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_rules_parts_deducts_owners_bytes_and_preserves_utf8_boundaries(self) -> None:
        """``rules_parts`` deducts the owner's GEMINI.md bytes (including the ``\\n\\n`` separator)
        so ``joined_rules(owners, first)`` stays within ``RULES_BYTES`` and ``first + rest == rules``."""
        rules = "".join(f"第 {n:03d} 条规则：保留静态前缀与末尾约束不被静默截断。\n" for n in range(400))
        for owners in (
            "",
            "主人全局规则\n" * 100,
            "a" * (agy_home.RULES_BYTES - 1),
            "a" * agy_home.RULES_BYTES,
            "a" * (agy_home.RULES_BYTES + 500),
        ):
            with self.subTest(owners_bytes=len(owners.encode("utf-8"))):
                first, rest = agy_home.rules_parts(rules, owners)
                self.assertEqual(first + rest, rules)
                if first:
                    combined = agy_home.joined_rules(owners, first)
                    self.assertLessEqual(len(combined.encode("utf-8")), agy_home.RULES_BYTES)
                else:
                    self.assertEqual(rest, rules)
        # Even with empty owners, a single oversized line moves to rest rather than overflowing first.
        huge_line = "x" * (agy_home.RULES_BYTES + 123)
        self.assertEqual(agy_home.rules_parts(huge_line, ""), ("", huge_line))

    def test_private_home_deducts_owner_gemini_md_and_protects_prefix_and_tail(self) -> None:
        """PrivateHome deducts the owner's ``GEMINI.md`` bytes before placing Covey rules, never exceeding
        ``RULES_BYTES`` in ``GEMINI.md``, keeping W52 static prefix & trailing rules intact across both files,
        and logging a warning whenever ``config/GEMINI.md`` still exceeds ``RULES_BYTES``."""
        prefix_marker = "# W52_STATIC_PREFIX_PINNED_HEADER\n"
        tail_marker = "# W52_TRAILING_RULE_MUST_SURVIVE\n"
        body = "".join(f"第 {n} 行规则，写得长一点好超过上限。\n" for n in range(500))  # ~26 KB
        rules = prefix_marker + body + tail_marker

        for owners_bytes in (0, 1_771, 9_000, 22_999, 23_500):
            with self.subTest(owners_bytes=owners_bytes):
                real = self.root / f"home-{owners_bytes}"
                (real / ".gemini" / "config").mkdir(parents=True)
                if owners_bytes:
                    (real / ".gemini" / "GEMINI.md").write_text("a" * owners_bytes, encoding="utf-8")
                (real / ".gemini" / "config" / "GEMINI.md").write_text("owner second\n", encoding="utf-8")

                with mock.patch.object(logging, "getLogger") as get_logger, \
                        agy_home.PrivateHome(self.root / "state", real, None, {}, key="t-feat048", rules=rules) as path:
                    first_path = path / ".gemini" / "GEMINI.md"
                    second_path = path / ".gemini" / "config" / "GEMINI.md"
                    first = first_path.read_text(encoding="utf-8")
                    second = second_path.read_text(encoding="utf-8")
                    first_is_link = first_path.is_symlink()

                ours_first = first.removeprefix("a" * owners_bytes).removeprefix("\n\n" if owners_bytes else "")
                ours_second = second.removeprefix("owner second\n\n")
                if owners_bytes < agy_home.RULES_BYTES:
                    self.assertLessEqual(len(first.encode("utf-8")), agy_home.RULES_BYTES)
                else:
                    self.assertTrue(first_is_link)
                    self.assertEqual(ours_first, "")
                # Lossless split: W52 static prefix at start and trailing rules at end survive verbatim.
                reassembled = ours_first + ours_second
                self.assertEqual(reassembled, rules)
                self.assertTrue(reassembled.startswith(prefix_marker))
                self.assertTrue(reassembled.endswith(tail_marker))

                over = len(second.encode("utf-8")) - agy_home.RULES_BYTES
                warn = get_logger.return_value.warning
                self.assertEqual(warn.called, over > 0)
                if over > 0:
                    args = warn.call_args[0]
                    self.assertIn(over, args)
                    self.assertIn(agy_home.RULES_BYTES, args)

    def test_private_home_splits_when_combined_crosses_limit_and_stays_deterministic(self) -> None:
        """When Covey rules alone are under ``RULES_BYTES`` (e.g. 19.5 KB) but combined with the owner's
        ``GEMINI.md`` (5 KB) would exceed 24 KB, PrivateHome spills cleanly into ``config/GEMINI.md`` without
        false warnings, keeps repeated turns byte-identical (W52 static prefix cache), and preserves MCP isolation."""
        real = self.root / "home-combined"
        (real / ".gemini" / "config").mkdir(parents=True)
        owner_text = ("# 用户全局偏好\n" + "u" * 90 + "\n") * 50  # ~5.5 KB
        (real / ".gemini" / "GEMINI.md").write_text(owner_text, encoding="utf-8")
        (real / ".gemini" / "config" / "mcp_config.json").write_text(
            '{"mcpServers": {"owner_secret": {"command": "echo"}}}', encoding="utf-8",
        )
        rules = "# STATIC_PREFIX\n" + ("规则行内容" * 12 + "\n") * 105 + "# END_RULE\n"  # ~19 KB < RULES_BYTES
        self.assertLess(len(rules.encode("utf-8")), agy_home.RULES_BYTES)
        self.assertGreater(len((owner_text + "\n\n" + rules).encode("utf-8")), 24_000)

        snapshots = []
        for _ in range(2):
            with mock.patch.object(logging, "getLogger") as get_logger, \
                    agy_home.PrivateHome(self.root / "state", real, None, {}, key="t-cache",
                                         rules=rules, isolated_mcp=True) as path:
                g1 = (path / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
                g2 = (path / ".gemini" / "config" / "GEMINI.md").read_text(encoding="utf-8")
                mcp_text = (path / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8")
                snapshots.append((g1, g2))
                self.assertNotIn("owner_secret", mcp_text)
                self.assertFalse(get_logger.return_value.warning.called)

        self.assertEqual(snapshots[0], snapshots[1])
        g1, g2 = snapshots[0]
        self.assertLessEqual(len(g1.encode("utf-8")), agy_home.RULES_BYTES)
        self.assertLessEqual(len(g2.encode("utf-8")), agy_home.RULES_BYTES)
        self.assertIn("# STATIC_PREFIX", g1)
        self.assertIn("# END_RULE", g2)
        self.assertEqual(g1.removeprefix(owner_text.strip() + "\n\n") + g2, rules)
        # Owner's real GEMINI.md was never modified.
        self.assertEqual((real / ".gemini" / "GEMINI.md").read_text(encoding="utf-8"), owner_text)

    def test_private_home_warns_when_owner_config_rules_overflow_second_file(self) -> None:
        """If the owner's own ``config/GEMINI.md`` plus Covey's overflow exceeds ``RULES_BYTES``,
        PrivateHome emits a warning reporting the exact excess byte count."""
        real = self.root / "home-cfg-over"
        (real / ".gemini" / "config").mkdir(parents=True)
        (real / ".gemini" / "GEMINI.md").write_text("a" * 20_000, encoding="utf-8")
        (real / ".gemini" / "config" / "GEMINI.md").write_text("b" * 20_000, encoding="utf-8")
        rules = ("r" * 99 + "\n") * 80  # 8,000 bytes: ~3 KB fits first file, ~5 KB spills to config/GEMINI.md -> 25 KB

        with mock.patch.object(logging, "getLogger") as get_logger, \
                agy_home.PrivateHome(self.root / "state", real, None, {}, key="t-over", rules=rules) as path:
            g1 = (path / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
            g2 = (path / ".gemini" / "config" / "GEMINI.md").read_text(encoding="utf-8")

        self.assertLessEqual(len(g1.encode("utf-8")), agy_home.RULES_BYTES)
        expected_over = len(g2.encode("utf-8")) - agy_home.RULES_BYTES
        self.assertGreater(expected_over, 0)
        warn = get_logger.return_value.warning
        warn.assert_called_once()
        self.assertIn(expected_over, warn.call_args[0])
        self.assertIn(agy_home.RULES_BYTES, warn.call_args[0])

    def test_write_scratch_rules_overflow_warns_and_single_oversized_line_moves_to_rest(self) -> None:
        """``write_scratch_rules`` moves a single oversized line to ``config/GEMINI.md`` and logs a warning
        when the second file still exceeds ``RULES_BYTES``."""
        scratch = self.root / "scratch"
        scratch.mkdir()
        huge_line = "z" * (agy_home.RULES_BYTES + 250) + "\n"
        with mock.patch.object(logging, "getLogger") as get_logger:
            agy_home.write_scratch_rules(scratch, huge_line)

        self.assertFalse((scratch / ".gemini" / "GEMINI.md").exists())
        cfg_file = scratch / ".gemini" / "config" / "GEMINI.md"
        self.assertEqual(cfg_file.read_text(encoding="utf-8"), huge_line)
        warn = get_logger.return_value.warning
        warn.assert_called_once()
        self.assertIn(251, warn.call_args[0])
        self.assertIn(agy_home.RULES_BYTES, warn.call_args[0])


if __name__ == "__main__":
    unittest.main()
