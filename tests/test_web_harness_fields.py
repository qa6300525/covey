"""Data contract v62 (docs/web.md 数据约定 v62): what the page reads of a topic's Harness, ``harness_title`` and ``actions``
(app/web/web_switch.py harness_fields), computed as the topic's next turn would run: its model (an ACP Harness lights what the
agent of that model offered), its device, the Harness this Bridge has enabled or not."""
from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context

from covey.app.harnesses import components, title_of
from covey.app.web import web_switch
from covey.core import acp_agents, gates
from covey.core.harness import HarnessCapabilities, backend_capabilities


class FakeBackend:
    """Steers on the model ``steady`` only; can rewind and compact here (both off on a device)."""

    def __init__(self):
        self.asked = []

    def capabilities(self, ctx):
        self.asked.append((ctx.model, ctx.device))
        return HarnessCapabilities(steer=gates.LIVE if ctx.model == "steady" else gates.NONE, rewind=True,
                                   session_files=True, compaction=True)


def app_of(backend, ctx, title="Fake Harness"):
    return SimpleNamespace(harness=SimpleNamespace(context=ctx, spec=SimpleNamespace(title=title)), backend=backend)


class HarnessFieldsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.ctx = dataclasses.replace(make_context(self.root), model="steady")
        self.backend = FakeBackend()
        self.apps = {"fake": app_of(self.backend, self.ctx)}

    def test_the_topics_model_is_the_context_the_actions_are_computed_for(self):
        found = web_switch.harness_fields(self.apps, "fake", "other")
        self.assertEqual(found, {"harness_title": "Fake Harness", "actions": ["rewind", "compact"]})
        self.assertEqual(self.backend.asked[-1], ("other", ""))
        found = web_switch.harness_fields(self.apps, "fake", "steady")
        self.assertEqual(found["actions"], ["steer", "rewind", "compact"])  # The gate table's order (gates.FEATURES).

    def test_no_model_is_the_harnesss_default(self):
        self.assertIn("steer", web_switch.harness_fields(self.apps, "fake", "")["actions"])
        self.assertEqual(self.backend.asked[-1], ("steady", ""))

    def test_a_topic_on_a_device_has_none_of_what_a_device_cannot(self):
        found = web_switch.harness_fields(self.apps, "fake", "steady", "box:/srv/work")
        self.assertEqual(self.backend.asked[-1], ("steady", "box"))
        self.assertEqual(found["actions"], ["steer"])  # rewind, compaction: gates.DEVICE_OFF.
        self.assertEqual(web_switch.harness_fields(self.apps, "fake", "steady", str(self.root))["actions"],
                         ["steer", "rewind", "compact"])

    def test_a_harness_this_bridge_has_not_enabled_has_its_roster_title_and_no_action(self):
        self.assertEqual(web_switch.harness_fields({}, "codex", "gpt-6"), {"harness_title": title_of("codex"), "actions": []})
        self.assertEqual(title_of("codex"), "Codex")
        self.assertEqual(web_switch.harness_fields({}, "no-such", ""), {"harness_title": "no-such", "actions": []})

    def test_no_harness_says_nothing(self):
        self.assertEqual(web_switch.harness_fields(self.apps, "", "steady"), {})

    def test_a_core_harness_is_named_by_its_spec_and_offers_what_its_card_offers(self):
        spec, backend, _ = components("claude")
        app = SimpleNamespace(harness=SimpleNamespace(context=self.ctx, spec=spec), backend=backend)
        found = web_switch.harness_fields({"claude": app}, "claude", "")
        self.assertEqual(found["harness_title"], "Claude Code")
        self.assertEqual(found["actions"], list(gates.actions(backend_capabilities(backend, self.ctx), self.ctx)))
        self.assertIn("steer", found["actions"])


class AcpModelTest(unittest.TestCase):
    """ACP lights each agent's capabilities from what that agent offered (backends/acp/offer.py lit): the topic's model names
    its agent (core/acp_agents.py for_model), so two topics on two agents of the one Harness can do different things."""

    def setUp(self):
        from covey.backends.acp import bridge as acp_bridge, offer as acp_offer
        self.addCleanup(acp_agents.configure, None)
        acp_agents.configure({"steady": {"command": ["/absolute/bin/steady-acp", "acp"]},
                              "plain": {"command": ["/absolute/bin/plain-acp", "acp"]}})
        offers = {"steady": acp_offer.Offer(steering=True, fork=True), "plain": acp_offer.Offer()}
        patch = mock.patch.object(acp_bridge.AcpBackend, "offer_of", staticmethod(lambda ctx, agent: offers[agent.name]))
        patch.start()
        self.addCleanup(patch.stop)
        spec, backend, _ = components("acp")
        ctx = dataclasses.replace(make_context(Path(tempfile.mkdtemp())), model="")
        self.apps = {"acp": SimpleNamespace(harness=SimpleNamespace(context=ctx, spec=spec), backend=backend)}

    def test_each_agents_offer_is_its_models_topic(self):
        steady = web_switch.harness_fields(self.apps, "acp", "steady/model-a")
        plain = web_switch.harness_fields(self.apps, "acp", "plain/model-b")
        self.assertEqual(steady["actions"], ["steer", "questions", "fork", "retry_rate_limited", "retry_server_fault"])
        self.assertEqual(plain["actions"], ["questions", "retry_rate_limited", "retry_server_fault"])
        self.assertEqual(steady["harness_title"], plain["harness_title"])

    def test_no_model_reads_the_first_agent(self):
        self.assertEqual(
            web_switch.harness_fields(self.apps, "acp", "")["actions"],
            ["steer", "questions", "fork", "retry_rate_limited", "retry_server_fault"],
        )


if __name__ == "__main__":
    unittest.main()
