"""The 27 offline cases of scripts/prompt_eval.py (tests/golden/prompt_eval.jsonl) pass on this checkout: the guards around
the prompts (问题卡退回, local links, the format reminder, 实查观测, what the memory refuses) and what the rules must still
say. ``python3 -B scripts/prompt_eval.py --base <rev>`` runs them on another revision beside this one."""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prompt_eval", ROOT / "scripts" / "prompt_eval.py")
prompt_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prompt_eval)


class PromptEvalTest(unittest.TestCase):
    def test_the_27_cases_cover_every_dimension_and_all_pass_here(self):
        cases = prompt_eval.load()
        self.assertEqual(len(cases), 27)
        self.assertEqual(len({case["id"] for case in cases}), 27)
        self.assertEqual({case["dimension"] for case in cases}, set(prompt_eval.HANDLERS))
        environ = dict(os.environ)
        results = prompt_eval.run(cases)
        self.assertEqual(dict(os.environ), environ)  # The machine's settings are put back.
        failed = [(row["id"], row["status"], row["got"]) for row in results if row["status"] != prompt_eval.PASS]
        self.assertEqual(failed, [])

    def test_a_case_whose_guard_this_code_lacks_is_not_applicable_and_a_wrong_expectation_fails(self):
        case = next(case for case in prompt_eval.load() if case["dimension"] == "ask")
        with mock.patch.dict(sys.modules, {"covey.core.question_gate": None}):  # A revision before the guard.
            [row] = prompt_eval.run([case])
        self.assertEqual(row["status"], prompt_eval.NA)
        [row] = prompt_eval.run([{"id": "Y", "dimension": "display", "title": "", "input": {"text": "x"},
                                  "expect": {"shown": "y"}}])
        self.assertEqual(row["status"], prompt_eval.FAIL)


if __name__ == "__main__":
    unittest.main()
