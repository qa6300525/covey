"""core/budgets.py: the one register of a model's 思考预算 levels, its default and what a saved level runs as."""
import json
import tempfile
import unittest
from pathlib import Path

from covey.core import budgets
from covey.core.budgets import Budgets, default_level, ladder
from covey.core.defaults import RECOMMENDED


class LadderTest(unittest.TestCase):
    def test_levels_go_from_the_lowest_up_once_each(self):
        self.assertEqual(ladder(["high", "medium", "low", "xhigh", "high"]), ("low", "medium", "high", "xhigh"))
        self.assertEqual(ladder(["ultracode", "max", "low", "xhigh"]), ("low", "xhigh", "max", "ultracode"))

    def test_an_unknown_level_is_kept_after_the_known_ones(self):
        self.assertEqual(ladder(["future", "high", "low", ""]), ("low", "high", "future"))

    def test_a_catalogs_default_is_the_models_own_not_a_level(self):
        self.assertEqual(ladder(["max", "default", "xhigh", "high"]), ("high", "xhigh", "max"))
        self.assertEqual(ladder(["default"]), ())


class DefaultLevelTest(unittest.TestCase):
    def test_next_to_the_highest_when_it_is_xhigh_or_deeper(self):
        self.assertEqual(default_level(["max", "low", "xhigh", "high", "medium"]), "xhigh")
        self.assertEqual(default_level(["low", "medium", "high", "xhigh", "max", "ultra"]), "xhigh")
        self.assertEqual(default_level(["low", "xhigh", "max", "ultracode"]), "xhigh")

    def test_else_the_highest_never_an_orchestration_mode(self):
        self.assertEqual(default_level(["low", "medium", "high"]), "high")
        self.assertEqual(default_level(["low", "medium", "high", "xhigh"]), "xhigh")
        self.assertEqual(default_level(["low", "high", "max"]), "max")
        self.assertEqual(default_level(["high", "xhigh", "ultracode"]), "xhigh")
        self.assertEqual(default_level(["max", "ultra"]), "max")
        self.assertEqual(default_level(["xhigh", "max", "future"]), "xhigh")

    def test_the_backend_s_recommendation_where_the_model_has_it(self):
        self.assertEqual(default_level(["low", "medium", "high", "xhigh"], "high"), "high")
        self.assertEqual(default_level(["low", "medium", "high"], "max"), "high")

    def test_none_without_levels(self):
        self.assertEqual(default_level([]), "")


class RunsTest(unittest.TestCase):
    NEON = Budgets(("low", "medium", "high"), "high")

    def test_a_level_the_model_lists_runs_as_it_is_none_saved_its_default(self):
        self.assertEqual(self.NEON.runs("medium"), "medium")
        self.assertEqual(self.NEON.runs(""), "high")

    def test_a_level_it_lacks_runs_the_nearest_below(self):
        self.assertEqual(self.NEON.runs("xhigh"), "high")
        self.assertEqual(self.NEON.runs("max"), "high")
        self.assertEqual(self.NEON.runs("ultracode"), "high")
        self.assertEqual(Budgets(("low", "high", "max"), "max").runs("medium"), "low")

    def test_nothing_below_runs_the_lowest(self):
        self.assertEqual(Budgets(("high", "max"), "max").runs("minimal"), "high")

    def test_retired_options_and_unknown_words_run_the_default(self):
        for saved in (RECOMMENDED, "default", "bogus"):
            with self.subTest(saved=saved):
                self.assertEqual(self.NEON.runs(saved), "high")

    def test_a_model_without_levels_runs_none(self):
        self.assertEqual(Budgets((), "").runs("xhigh"), "")

    def test_a_model_not_in_the_catalog_keeps_the_saved_one(self):
        self.assertEqual(Budgets(known=False).runs("xhigh"), "xhigh")
        self.assertEqual(Budgets(known=False).runs(""), "")


class RegisterTest(unittest.TestCase):
    def test_a_catalog_row_is_registered_from_the_lowest_up_with_its_default(self):
        self.assertEqual(budgets.register(["high", "medium", "low"]), {"levels": ["low", "medium", "high"], "recommended": "high"})
        self.assertEqual(budgets.register([]), {"levels": [], "recommended": ""})

    def test_a_menu_entry(self):
        self.assertEqual(budgets.of({"levels": ["xhigh", "low", "high"]}), Budgets(("low", "high", "xhigh"), "xhigh"))
        self.assertFalse(budgets.of(None).known)

    def test_lookup_reads_the_cached_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "launch-models"
            folder.mkdir()
            (folder / "agy.json").write_text(json.dumps({"updated_at": 1, "models": {
                "flux/neon": {"levels": ["high", "low", "medium"], "recommended": ""},
                "preset-high": {"levels": ["high"], "family": {"high": "preset-high"}}}}), encoding="utf-8")
            self.assertEqual(budgets.lookup(tmp, "agy", "flux/neon"), Budgets(("low", "medium", "high"), "high"))
            self.assertEqual(budgets.lookup(tmp, "agy", "flux/neon").runs("xhigh"), "high")
            self.assertFalse(budgets.lookup(tmp, "agy", "gone").known)
            self.assertFalse(budgets.lookup(tmp, "agy", "preset-high").known)
            self.assertFalse(budgets.lookup(tmp, "codex", "flux/neon").known)
            self.assertEqual(budgets.lookup(None, "agy", "flux/neon").runs("xhigh"), "xhigh")


if __name__ == "__main__":
    unittest.main()
