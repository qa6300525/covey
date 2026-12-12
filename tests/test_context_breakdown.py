"""Unit tests for covey.core.context_breakdown across Claude Code, Codex and Antigravity transcripts."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from covey.core import context_breakdown as cb


class BreakdownTest(unittest.TestCase):
    def test_estimate_tokens_handles_mixed_ascii_and_cjk(self):
        self.assertEqual(cb.estimate_tokens(""), 0)
        self.assertAlmostEqual(cb.estimate_tokens("a" * 400), 100, delta=2)
        self.assertAlmostEqual(cb.estimate_tokens("中" * 100), 65, delta=2)
        self.assertEqual(cb.estimate_value({"type": "image", "source": {"data": "x" * 100_000}}), cb.IMAGE_TOKENS)

    def test_claude_resets_at_compact_boundary_and_uses_api_shape(self):
        rows = [
            {"type": "user", "message": {"content": "old message " * 500}},
            {"type": "system", "subtype": "compact_boundary"},
            {"type": "api-request-shape", "shape": {
                "system": [{"type": "text", "text": "system rules " * 400}],
                "tools": [{"name": "Bash", "description": "run command " * 300}],
            }},
            {"type": "user", "message": {"content": [{"type": "text", "text": "fix the bug " * 100}]}},
            {"type": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "brief"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest"}},
            ]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "log line\n" * 1200}]}},
        ]
        buckets, has_system = cb.parse_claude([json.dumps(r) for r in rows])
        self.assertTrue(has_system)
        self.assertGreater(buckets["tools"], buckets["chat"])
        summary = cb.summarize(buckets, total_tokens=100_000, rules_tokens=5_000, has_system=has_system)
        self.assertIsNotNone(summary)
        self.assertEqual(summary["total"], 100_000)
        self.assertEqual(sum(item["tokens"] for item in summary["items"]), 100_000)
        self.assertEqual(sum(item["pct"] for item in summary["items"]), 100)
        by_key = {item["key"]: item for item in summary["items"]}
        self.assertEqual(by_key["rules"]["tokens"], 5_000)
        self.assertNotIn("residual", by_key.get("system", {}))
        self.assertNotIn("thinking", by_key)  # < 1% thinking slice dropped.

    def test_codex_parses_meta_tools_messages_and_compaction(self):
        rows = [
            {"type": "session_meta", "payload": {"base_instructions": "base " * 300}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": "stale " * 800}},
            {"type": "compacted", "payload": {}},
            {"type": "response_item", "payload": {"type": "additional_tools", "tools": [{"name": "shell", "desc": "x" * 800}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": "new question " * 100}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "diff line " * 900}},
            {"type": "response_item", "payload": {"type": "reasoning", "summary": "plan " * 200}},
        ]
        buckets, has_system = cb.parse_codex([json.dumps(r) for r in rows])
        self.assertTrue(has_system)
        summary = cb.summarize(buckets, total_tokens=80_000, rules_tokens=4_000, has_system=has_system)
        self.assertEqual(sum(item["tokens"] for item in summary["items"]), 80_000)
        self.assertEqual(sum(item["pct"] for item in summary["items"]), 100)
        self.assertIn("tools", {item["key"] for item in summary["items"]})

    def test_agy_adds_residual_system_when_known_buckets_fall_short(self):
        rows = [
            {"type": "USER_INPUT", "content": "old " * 500},
            {"type": "CHECKPOINT", "content": "summary " * 60},
            {"type": "USER_INPUT", "content": "please inspect " * 40},
            {"type": "PLANNER_RESPONSE", "content": "checking " * 40, "tool_calls": [{"name": "read"}], "thinking": "hmm " * 80},
            {"type": "GENERIC", "content": "output " * 400, "media": [{"mime": "image/png"}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcript_full.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            summary = cb.from_transcript("agy", path, total_tokens=100_000, rules_tokens=6_000)
        self.assertIsNotNone(summary)
        by_key = {item["key"]: item for item in summary["items"]}
        self.assertTrue(by_key["system"].get("residual"))
        self.assertEqual(by_key["rules"]["tokens"], 6_000)
        self.assertEqual(sum(item["tokens"] for item in summary["items"]), 100_000)
        self.assertEqual(sum(item["pct"] for item in summary["items"]), 100)

    def test_empty_corrupt_or_oversized_transcript_refuses_fake_system(self):
        self.assertIsNone(cb.summarize({"tools": 0, "chat": 0, "system": 0, "thinking": 0},
                                       total_tokens=100_000, rules_tokens=2_000, has_system=False))
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty.jsonl"
            empty.write_text("", encoding="utf-8")
            self.assertIsNone(cb.from_transcript("agy", empty, total_tokens=100_000, rules_tokens=2_000))
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text("not json\n{broken\n", encoding="utf-8")
            self.assertIsNone(cb.from_transcript("claude", bad, total_tokens=100_000))

    def test_normalization_handles_tiny_totals_small_tails_and_dirty_inputs(self):
        tiny = cb.summarize({"tools": 100, "chat": 100, "system": 100}, total_tokens=1, has_system=True)
        self.assertEqual(tiny["items"], [{"key": "tools", "tokens": 1, "pct": 100}])

        skewed = cb.summarize({"tools": 99_400, "chat": 200, "system": 400},
                              total_tokens=100_000, rules_tokens=200, has_system=True)
        self.assertEqual(sum(item["tokens"] for item in skewed["items"]), 100_000)
        self.assertEqual(sum(item["pct"] for item in skewed["items"]), 100)
        self.assertTrue(all(item["pct"] >= 1 for item in skewed["items"]))

        self.assertIsNone(cb.summarize("not-a-dict", total_tokens=10_000))  # type: ignore[arg-type]
        self.assertIsNone(cb.summarize({"tools": "bad", "chat": True}, total_tokens=10_000, rules_tokens="x"))  # type: ignore[arg-type]

    def test_claude_skips_sidechain_and_rules_in_chat_deducts_from_chat(self):
        rows = [
            {"type": "user", "message": {"content": "main question " * 100}},
            {"type": "user", "isSidechain": True, "message": {"content": "subagent huge log " * 5000}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"path": "a" * 5000}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "main output " * 200}]}},
        ]
        buckets, has_system = cb.parse_claude([json.dumps(r) for r in rows])
        self.assertFalse(has_system)
        self.assertLess(buckets["chat"], 2_000)
        self.assertLess(buckets["tools"], 2_000)

        chat_rules = cb.summarize({"tools": 50_000, "chat": 8_000, "system": 0, "thinking": 0},
                                  total_tokens=100_000, rules_tokens=6_000, has_system=False, rules_in_chat=True)
        by_key = {item["key"]: item for item in chat_rules["items"]}
        self.assertEqual(by_key["rules"]["tokens"], 6_000)
        self.assertEqual(by_key["chat"]["tokens"], 2_000)
        self.assertEqual(by_key["system"]["tokens"], 42_000)

    def test_transcript_path_rejects_traversal_and_glob_wildcards(self):
        from covey.app.turns import context_summary
        from covey.backends.agy.sessions import AntigravitySessionStore
        from covey.backends.claude.sessions import ClaudeSessionStore
        from covey.backends.codex.sessions import CodexSessionStore

        stores = (ClaudeSessionStore(), CodexSessionStore(), AntigravitySessionStore())
        with tempfile.TemporaryDirectory() as tmp:
            for bad_id in ("", "../etc/passwd", "a/b", "a\\b", "*", "abc?def", "a[0]", "bad.id"):
                for store in stores:
                    self.assertIsNone(context_summary.transcript_path(store, tmp, bad_id))
            self.assertIsNone(context_summary.transcript_path(AntigravitySessionStore(), tmp, "not-a-uuid"))


if __name__ == "__main__":
    unittest.main()
