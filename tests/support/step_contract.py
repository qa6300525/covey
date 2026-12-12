"""The step lifecycle every Harness adapter keeps (tests/test_backend_contract.py StepLifecycleContractTests; an extension's
adapter runs the same ``check_step_lifecycle`` in that extension's tests): a driver per adapter says how a step starts and ends."""
from __future__ import annotations

import copy

from covey.core.trace import ToolTrace


class StepDriver:
    """One adapter and the rows that start and end its steps; ``events`` is what it published.
    ``repeat`` is a start repeated while the step runs (a compaction's keepalive where there is one),
    ``stray`` an end it cannot place, ``fetch`` a tool given a URL (None: no such tool)."""
    URL = "https://example.invalid/doc?token=PRIVATE#part"

    def __init__(self):
        self.events, self.now = [], 100.0
        self.adapter = self.make(lambda kind, data: self.events.append((kind, copy.deepcopy(data))))

    def tick(self):
        self.now += 1
        return self.now

    def repeat(self):
        self.start("again")
        self.start("again")

    def close(self):
        """What the driver made for its adapter goes (a work directory)."""


def check_step_lifecycle(case, d):
    """An ended step never runs again, a start repeated while it runs is that one step, an end the adapter cannot place
    publishes nothing, and a URL's query and fragment never reach a detail. ``d``: a StepDriver."""
    case.addCleanup(d.close)
    trace = ToolTrace()
    tools = lambda since: [data for kind, data in d.events[since:] if kind == "tool"]
    d.start("s")
    d.end("s")
    ended = len(d.events)
    d.start("s")
    for data in tools(0):
        trace.accept("tool", data)
    case.assertEqual([data["status"] for data in tools(0)][-1], "done")
    case.assertEqual(tools(ended), [])
    case.assertEqual([step["status"] for step in trace.steps.values()], ["done"])

    since = len(d.events)
    d.stray()  # Before repeat leaves a compaction open, which its end would then close.
    case.assertEqual(tools(since), [])

    since = len(d.events)
    d.repeat()
    case.assertTrue(tools(since))
    case.assertEqual(len({data["id"] for data in tools(since)}), 1)
    for data in tools(since):
        trace.accept("tool", data)
    case.assertEqual(len(trace.steps), 2)

    if d.fetch is not None:
        since = len(d.events)
        d.fetch("f")
        case.assertTrue(tools(since))
        for data in tools(since):
            case.assertNotIn("PRIVATE", str(data))
            case.assertNotIn("?", data.get("detail", ""))
            case.assertNotIn("#", data.get("detail", ""))
