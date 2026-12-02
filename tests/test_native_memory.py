"""A Harness's own memory and scheduled-task isolation (T1167): Claude Code's own cron disabled on every turn,
auto memory disabled on 代答 turns, and Codex's memories neither read nor made on 代答 or gateway-model turns."""

from __future__ import annotations

import unittest
from pathlib import Path

from support import make_context
from covey.backends.claude import argv as claude_argv
from covey.backends.codex import appserver
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT


def flag_pairs(flags):
    return dict(flags[i + 1].split("=", 1) for i in range(0, len(flags), 2))


class ClaudeAutoMemoryTest(unittest.TestCase):
    def env(self, **options):
        return claude_argv.turn_env(make_context(Path("/x"), options=options), {"PATH": "/bin"})

    def test_a_proxy_turn_runs_without_auto_memory(self):
        self.assertEqual(self.env(**{TOOL_LIMIT: PROXY})[claude_argv.NO_AUTO_MEMORY], "1")

    def test_every_other_turn_keeps_it_as_the_environment_has_it(self):
        for options in ({}, {TOOL_LIMIT: READ}, {TOOL_LIMIT: LEAD}, {TOOL_LIMIT: CONSULT},
                        {"mcp_config": {"mcpServers": {"bridge": {}}}}):
            self.assertNotIn(claude_argv.NO_AUTO_MEMORY, self.env(**options), options)
        kept = claude_argv.turn_env(make_context(Path("/x")), {"PATH": "/bin", claude_argv.NO_AUTO_MEMORY: "1"})
        self.assertEqual(kept[claude_argv.NO_AUTO_MEMORY], "1")  # The deployer's own value stays.

    def test_no_turn_has_claude_codes_own_scheduled_tasks(self):
        """T1167: a durable one is the working directory's, and the next Claude Code started there takes over its
        scheduler once its maker is gone: another topic's turn would run it with its own tools."""
        for options in ({}, {TOOL_LIMIT: READ}, {TOOL_LIMIT: LEAD}, {TOOL_LIMIT: CONSULT}, {TOOL_LIMIT: PROXY},
                        {"mcp_config": {"mcpServers": {"bridge": {}}}}):
            self.assertEqual(self.env(**options)[claude_argv.NO_CRON], "1", options)


class CodexMemoriesTest(unittest.TestCase):
    def ctx(self, **options):
        return make_context(Path("/x"), options=options)

    def test_a_proxy_turns_server_neither_reads_nor_makes_memories_and_keeps_its_question(self):
        pairs = flag_pairs(appserver.server_flags(self.ctx(**{TOOL_LIMIT: PROXY})))
        self.assertEqual(pairs, {"features.default_mode_request_user_input": "true", "features.memories": "false",
                                 "memories.generate_memories": "false", "memories.use_memories": "false"})

    def test_an_ordinary_turn_has_the_question_alone_as_before(self):
        self.assertEqual(appserver.server_flags(self.ctx()), ["-c", "features.default_mode_request_user_input=true"])

    def test_a_gateway_models_server_neither_reads_nor_makes_memories(self):
        """T1167: a server that makes memories goes through the other threads of its CODEX_HOME as it starts and sends
        them to its own provider, a gateway for a gateway model's turn (codex-cli 0.172.0)."""
        pairs = flag_pairs(appserver.server_flags(self.ctx(model_provider="my-gateway")))
        self.assertEqual(pairs, {"features.default_mode_request_user_input": "true", "features.memories": "false",
                                 "memories.generate_memories": "false", "memories.use_memories": "false"})


if __name__ == "__main__":
    unittest.main()
