"""The extension entry (core/extensions.py): which packages are enabled, what their manifests merge into the
Harness roster and the provider table, and the features they add. A fake package in a temp dir; with none enabled
the tables are the core's."""
from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from support.world import UnifiedCase
from covey.core import extensions, providers, roster

PACKAGE = "fake_covey_ext"
MANIFEST = f'''
HARNESSES = {{
    "fakeh": {{"module": "{__name__}", "store": "FakeStore", "live_questions": True}},
    "fakep": {{"module": "{__name__}", "store": "FakeStore", "store_module": "x.y", "paused_questions": True,
               "devices": True}},
}}
PROVIDERS = [
    {{"key": "fakeprov", "harness": "fakeh", "name": "", "prefix": "", "access": "fake login"}},
    {{"key": "fakeprov", "harness": "codex", "name": "Fake", "prefix": "fake/", "access": "fake key", "menu": "Fake menu"}},
]
RETIRED_PREFIXES = {{"gone/": "Gone"}}
RETIRED_HARNESSES = {{"oldfake": "Old Fake"}}
'''
FEATURES = '''
class Thing:
    def __init__(self, app):
        self.app = app

    def threads(self):
        return [("fake-thread", lambda ctx: None)]

    def menu_items(self):
        return {"fake_key": lambda ctx, event: None}


def features(app):
    return [Thing(app)]
'''


class FakeStore:
    pass


def make_package(root: Path, name=PACKAGE, manifest=MANIFEST, features=FEATURES) -> Path:
    directory = root / name.replace(".", "/")
    directory.mkdir(parents=True, exist_ok=True)
    for parent in [directory, *[p for p in directory.parents if root in p.parents]]:
        (parent / "__init__.py").touch()
    if manifest is not None:
        (directory / "manifest.py").write_text(textwrap.dedent(manifest))
    if features is not None:
        (directory / "features.py").write_text(textwrap.dedent(features))
    return directory


class ExtensionCase(unittest.TestCase):
    """A temp 'repository root' and a sys.path / sys.modules that are put back afterwards."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "extensions").mkdir()
        path, modules = list(sys.path), set(sys.modules)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), path))
        self.addCleanup(lambda: [sys.modules.pop(m) for m in set(sys.modules) - modules])

    def enable_file(self, text):
        (self.root / "extensions" / "enabled").write_text(text)

    def load(self, **environ):
        return extensions.load(environ, self.root)


class EnabledTest(ExtensionCase):
    def test_no_file_and_no_variable_means_no_extensions(self):
        self.assertEqual(extensions.enabled({}, self.root), [])
        self.assertEqual(self.load(), ())

    def test_the_file_skips_comments_and_blank_lines(self):
        self.enable_file("# first\n\n  alpha  \nbeta # trailing\n   \n# gamma\nalpha\n")
        self.assertEqual(extensions.enabled({}, self.root), ["alpha", "beta"])

    def test_the_variable_wins_over_the_file(self):
        self.enable_file("alpha\n")
        self.assertEqual(extensions.enabled({"COVEY_EXTENSIONS": "beta, gamma,,"}, self.root), ["beta", "gamma"])

    def test_an_empty_variable_means_none_even_with_a_file(self):
        self.enable_file("alpha\n")
        self.assertEqual(extensions.enabled({"COVEY_EXTENSIONS": ""}, self.root), [])
        self.assertEqual(self.load(COVEY_EXTENSIONS=""), ())

    def test_a_name_that_is_not_a_package_is_refused(self):
        with self.assertRaisesRegex(extensions.ExtensionError, "not a Python package name"):
            extensions.enabled({"COVEY_EXTENSIONS": "a-b"}, self.root)

    def test_the_search_path_is_the_variable_else_the_repository_extensions_directory(self):
        self.assertEqual(extensions.search_path({}, self.root), [str(self.root / "extensions")])
        both = os.pathsep.join(["/one", "/two"])
        self.assertEqual(extensions.search_path({"COVEY_EXTENSION_PATH": both}, self.root), ["/one", "/two"])

    def test_search_path_prefers_nested_extensions_dir_and_falls_back_to_root(self):
        nested_repo = self.root / "nested-repo"
        make_package(nested_repo / "extensions", name="nested_pkg")
        (nested_repo / "nested_pkg").mkdir(parents=True, exist_ok=True)  # Empty stale root dir must not shadow manifest.py.
        env_map = {"COVEY_EXTENSION_PATH": str(nested_repo), "COVEY_EXTENSIONS": "nested_pkg"}
        self.assertEqual(
            extensions.search_path(env_map, self.root),
            [str(nested_repo / "extensions"), str(nested_repo)],
        )
        self.assertEqual(extensions.package_dirs(env_map, self.root), [nested_repo / "extensions" / "nested_pkg"])

    def test_the_path_goes_in_front_of_sys_path_once(self):
        extensions.prepare_path(["/one", "/two"])
        extensions.prepare_path(["/one", "/two"])
        self.assertEqual(sys.path[:2], ["/one", "/two"])
        self.assertEqual(sys.path.count("/one"), 1)

    def test_nothing_enabled_leaves_sys_path_alone(self):
        before = list(sys.path)
        self.load()
        self.assertEqual(sys.path, before)


class ChoiceTest(ExtensionCase):
    """The data home's choices over the release's list (bin/covey_plugins.py writes them)."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "data"
        self.environ = {"COVEY_DATA_HOME": str(self.home)}

    def choose(self, text):
        (self.home / "extensions").mkdir(parents=True, exist_ok=True)
        (self.home / "extensions" / "enabled").write_text(text)

    def test_no_choice_file_leaves_the_releases_list(self):
        self.enable_file("alpha\nbeta\n")
        self.assertEqual(extensions.enabled(self.environ, self.root), ["alpha", "beta"])
        self.assertEqual(extensions.choices(self.environ, self.root), ([], []))

    def test_choices_add_after_and_take_out(self):
        self.enable_file("alpha\nbeta\n")
        self.choose("# mine\n+gamma\n-alpha\ndelta\n+alpha\n-alpha # off again\n\n")
        self.assertEqual(extensions.choices(self.environ, self.root), (["gamma", "delta"], ["alpha"]))
        self.assertEqual(extensions.enabled(self.environ, self.root), ["beta", "gamma", "delta"])

    def test_the_variable_still_wins_over_both(self):
        self.enable_file("alpha\n")
        self.choose("+gamma\n")
        self.assertEqual(extensions.enabled({**self.environ, "COVEY_EXTENSIONS": "beta"}, self.root), ["beta"])

    def test_a_chosen_name_that_is_not_a_package_is_refused(self):
        self.choose("+a-b\n")
        with self.assertRaisesRegex(extensions.ExtensionError, "not a Python package name"):
            extensions.enabled(self.environ, self.root)

    def test_the_data_home_defaults_beside_the_code(self):
        self.assertEqual(extensions.choice_path({}, self.root),
                         self.root.resolve().with_name(self.root.name + "-data") / "extensions" / "enabled")

    def test_release_layout_resolves_to_parent_data_home(self):
        from covey.core import plugin_store

        data_root = self.root / "deploy-data"
        release_dir = data_root / "releases" / "20261210-abcd1234"
        release_dir.mkdir(parents=True)
        (release_dir / "RELEASE_MANIFEST").write_text("core abcd1234\n", encoding="utf-8")
        self.assertEqual(extensions.data_home({}, release_dir), data_root.resolve())
        self.assertEqual(extensions.choice_path({}, release_dir), data_root.resolve() / "extensions" / "enabled")
        self.assertEqual(plugin_store.resolve_paths(environ={}, repo_root=release_dir).data_home, data_root.resolve())
        # Explicit COVEY_DATA_HOME still overrides release-layout detection.
        override = self.root / "other-data"
        self.assertEqual(extensions.data_home({"COVEY_DATA_HOME": str(override)}, release_dir), override.resolve())


class PluginsCommandTest(ExtensionCase):
    """bin/covey_plugins.py (covey/service/plugins.py): list, enable, disable, doctor."""

    def setUp(self):
        super().setUp()
        from covey.service import plugins
        self.plugins = plugins
        self.environ = {"COVEY_DATA_HOME": str(self.root / "data")}
        make_package(self.root / "extensions")
        (self.root / "extensions" / PACKAGE / "README.md").write_text("# fake：一个假扩展\n")

    def test_enable_writes_the_data_home_and_disable_takes_it_back(self):
        self.enable_file("")
        result = self.plugins.turn(PACKAGE, True, self.environ, self.root)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["enabled"], [PACKAGE])
        self.assertIn("重启 Bridge 生效", result["message"])
        listing = self.plugins.listing(self.environ, self.root)
        self.assertEqual([(r["package"], r["enabled"], r["source"], r["summary"]) for r in listing["packages"]],
                         [(PACKAGE, True, "数据根启用", "fake：一个假扩展")])
        self.assertEqual(self.plugins.doctor(self.environ, self.root)["ok"], True)
        self.assertTrue(self.plugins.turn(PACKAGE, False, self.environ, self.root)["ok"])
        self.assertEqual(extensions.enabled(self.environ, self.root), [])
        lines = (self.root / "data" / "extensions" / "enabled").read_text().splitlines()
        self.assertEqual([line for line in lines if not line.startswith("#")], ["-" + PACKAGE])  # One line each.
        self.assertEqual((self.root / "extensions" / "enabled").read_text(), "")  # The release's list untouched.

    def test_a_package_not_found_or_not_loading_is_refused_and_nothing_is_written(self):
        result = self.plugins.turn("missing_pkg", True, self.environ, self.root)
        self.assertFalse(result["ok"])
        self.assertIn("找不到扩展 missing_pkg", result["message"])
        make_package(self.root / "extensions", name="broken_pkg", manifest="HARNESSES = 1\n")
        result = self.plugins.turn("broken_pkg", True, self.environ, self.root)
        self.assertFalse(result["ok"])
        self.assertIn("manifest HARNESSES must be a dict", result["message"])
        self.assertFalse((self.root / "data" / "extensions" / "enabled").exists())

    def test_a_package_that_collides_with_an_enabled_one_is_refused(self):
        make_package(self.root / "extensions", name="twin_pkg")  # The same Harness names as PACKAGE.
        self.assertTrue(self.plugins.turn(PACKAGE, True, self.environ, self.root)["ok"])
        result = self.plugins.turn("twin_pkg", True, self.environ, self.root)
        self.assertFalse(result["ok"])
        self.assertIn("already used by " + PACKAGE, result["message"])
        self.assertEqual(extensions.enabled(self.environ, self.root), [PACKAGE])

    def checked(self, *packages, config=None):
        return self.plugins.deploy_check(config, {**self.environ, "COVEY_EXTENSIONS": ",".join(packages)}, self.root)

    def test_deploy_check_asks_every_package_and_a_check_that_fails_is_a_problem(self):
        hooked = "HOOKS = {'deploy_check': '%s.check'}\n"
        for name, body in (("pkg_a", "def check(config):\n    return {'problems': [], 'notes': [f'read {config}']}\n"),
                           ("pkg_b", "def check(config):\n    return {'problems': ['interpreter at another revision']}\n"),
                           ("pkg_c", "def check(config):\n    raise OSError('no such file')\n")):
            make_package(self.root / "extensions", name=name, manifest=hooked % name, features=None)
            (self.root / "extensions" / name / "check.py").write_text(body)
        self.assertEqual(self.checked("pkg_a", "pkg_b", "pkg_c", config=Path("/x/harnesses.json")),
                         {"ok": False, "notes": ["pkg_a: read /x/harnesses.json"], "packages": ["pkg_b", "pkg_c"],
                          "problems": ["pkg_b: interpreter at another revision", "pkg_c: check failed: OSError: no such file"]})
        self.assertEqual(self.checked(), {"ok": True, "problems": [], "notes": [], "packages": []})

    def test_deploy_check_imports_every_hook_and_features_module_and_names_the_package(self):
        """A hook is imported only when the core first asks for it: without this a broken one passed the check before a
        deploy and failed the first turn that used it (T820 W3)."""
        make_package(self.root / "extensions", name="good_pkg", features=None,
                     manifest="HOOKS = {'claude_turn': 'good_pkg.turn'}\n")
        (self.root / "extensions" / "good_pkg" / "turn.py").write_text("import json\n")
        make_package(self.root / "extensions", name="bad_hook_pkg", features=None,
                     manifest="HOOKS = {'claude_turn': 'bad_hook_pkg.turn', 'deploy_check': 'bad_hook_pkg.turn'}\n")
        (self.root / "extensions" / "bad_hook_pkg" / "turn.py").write_text("from covey.core.extensions import moved_away\n")
        make_package(self.root / "extensions", name="bad_features_pkg", manifest="", features="raise RuntimeError('boom')\n")
        result = self.checked("good_pkg", "bad_hook_pkg", "bad_features_pkg")
        self.assertFalse(result["ok"])
        self.assertEqual(result["packages"], ["bad_hook_pkg", "bad_features_pkg"])
        self.assertEqual(len(result["problems"]), 3, result)
        self.assertTrue(result["problems"][0].startswith("bad_hook_pkg: cannot import hook claude_turn (bad_hook_pkg.turn): "
                                                         "ImportError"), result)
        self.assertTrue(result["problems"][2].startswith("bad_features_pkg: cannot import bad_features_pkg.features: "
                                                         "RuntimeError: boom"), result)
        # Only imported: a package without a features module, and the core's own commands, are fine.
        self.assertEqual(self.checked("good_pkg")["ok"], True)
        # A manifest that does not load names its package too.
        make_package(self.root / "extensions", name="broken_pkg", manifest="HARNESSES = 1\n", features=None)
        result = self.checked("good_pkg", "broken_pkg")
        self.assertEqual((result["ok"], result["packages"]), (False, ["broken_pkg"]))
        self.assertIn("manifest HARNESSES must be a dict", result["problems"][0])

    def test_the_variable_overriding_the_choice_is_said(self):
        result = self.plugins.turn(PACKAGE, True, {**self.environ, "COVEY_EXTENSIONS": ""}, self.root)
        self.assertTrue(result["ok"])
        self.assertIn("COVEY_EXTENSIONS", result["message"])


class ManifestTest(ExtensionCase):
    def test_the_default_directory_and_the_enabled_file_find_a_package(self):
        make_package(self.root / "extensions")
        self.enable_file(f"{PACKAGE}\n")
        (found,) = self.load()
        self.assertEqual(found.package, PACKAGE)
        self.assertEqual(sorted(found.harnesses), ["fakeh", "fakep"])
        self.assertEqual(found.retired_prefixes, {"gone/": "Gone"})
        self.assertEqual(found.retired_harnesses, {"oldfake": "Old Fake"})
        self.assertEqual([p["key"] for p in found.providers], ["fakeprov", "fakeprov"])

    def test_the_path_variable_finds_a_package_elsewhere(self):
        elsewhere = self.root / "elsewhere"
        make_package(elsewhere)
        (found,) = self.load(COVEY_EXTENSIONS=PACKAGE, COVEY_EXTENSION_PATH=str(elsewhere))
        self.assertEqual(found.package, PACKAGE)

    def test_every_field_of_a_manifest_is_optional(self):
        make_package(self.root / "extensions", manifest="X = 1\n", features=None)
        (found,) = self.load(COVEY_EXTENSIONS=PACKAGE)
        self.assertEqual((found.harnesses, found.providers, found.retired_prefixes, found.retired_harnesses),
                         ({}, (), {}, {}))

    def test_the_small_tables_are_read_and_checked(self):
        make_package(self.root / "extensions", features=None, manifest="""
            WORK_MODES = {"m1": ["One", "first"], "m2": ["Two", "second"]}
            DEFAULT_WORK_MODE = "m1"
            AGENT_DIRS = [".agent"]
            IGNORED_ENV = {"OLD_VAR": ["fakeh", "--model"], "OLD_SWITCH": ["fakeh", [None, "--off"]]}
        """)
        (found,) = self.load(COVEY_EXTENSIONS=PACKAGE)
        self.assertEqual((found.work_modes, found.default_work_mode, found.agent_dirs), (
            {"m1": ("One", "first"), "m2": ("Two", "second")}, "m1", (".agent",)))
        self.assertEqual(found.ignored_env, {"OLD_VAR": ("fakeh", "--model"), "OLD_SWITCH": ("fakeh", (None, "--off"))})
        for number, bad in enumerate(('WORK_MODES = {"m": "One"}', 'WORK_MODES = {"m": ["One", "x"]}\nDEFAULT_WORK_MODE = "other"',
                    'AGENT_DIRS = "x"', 'IGNORED_ENV = {"V": "x"}')):
            package = f"bad_ext_{number}"  # A module is imported once: one package for each manifest.
            make_package(self.root / "extensions", name=package, features=None, manifest=bad)
            with self.assertRaises(extensions.ExtensionError):
                self.load(COVEY_EXTENSIONS=package)

    def test_an_enabled_package_that_cannot_be_imported_names_itself(self):
        with self.assertRaisesRegex(extensions.ExtensionError, "extension 'fake_missing_ext'.*cannot import"):
            self.load(COVEY_EXTENSIONS="fake_missing_ext")

    def test_a_manifest_that_raises_names_its_package(self):
        make_package(self.root / "extensions", manifest="raise ValueError('boom')\n")
        with self.assertRaisesRegex(extensions.ExtensionError, f"extension '{PACKAGE}'.*ValueError: boom"):
            self.load(COVEY_EXTENSIONS=PACKAGE)

    def test_a_package_without_a_manifest_is_an_error_not_skipped(self):
        make_package(self.root / "extensions", manifest=None, features=None)
        with self.assertRaisesRegex(extensions.ExtensionError, f"extension '{PACKAGE}'"):
            self.load(COVEY_EXTENSIONS=PACKAGE)

    def test_a_manifest_of_the_wrong_shape_is_refused(self):
        for text in ('HARNESSES = [1]\n', 'HARNESSES = {"a": {"module": "m"}}\n',
                     'HARNESSES = {"a": {"module": "m", "store": "S", "bogus": 1}}\n', 'PROVIDERS = {"a": 1}\n',
                     'PROVIDERS = [{"key": "k"}]\n'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as temp:
                make_package(Path(temp), name="fake_shape_ext", manifest=text, features=None)
                with self.assertRaisesRegex(extensions.ExtensionError, "fake_shape_ext"):
                    extensions.load({"COVEY_EXTENSIONS": "fake_shape_ext", "COVEY_EXTENSION_PATH": temp}, self.root)
                sys.modules.pop("fake_shape_ext.manifest", None)
                sys.modules.pop("fake_shape_ext", None)


class FeaturesTest(ExtensionCase):
    def test_a_package_with_a_features_module_adds_its_objects(self):
        make_package(self.root / "extensions")
        with mock.patch.object(extensions, "manifests", lambda: self.load(COVEY_EXTENSIONS=PACKAGE)):
            (thing,) = extensions.features("the app")
        self.assertEqual(thing.app, "the app")
        self.assertEqual(thing.threads()[0][0], "fake-thread")
        self.assertEqual(list(thing.menu_items()), ["fake_key"])

    def test_a_package_without_features_adds_none(self):
        make_package(self.root / "extensions", features=None)
        with mock.patch.object(extensions, "manifests", lambda: self.load(COVEY_EXTENSIONS=PACKAGE)):
            self.assertEqual(extensions.features("app"), [])

    def test_a_features_module_that_fails_names_its_package(self):
        make_package(self.root / "extensions", features="def features(app):\n    raise KeyError('x')\n")
        with mock.patch.object(extensions, "manifests", lambda: self.load(COVEY_EXTENSIONS=PACKAGE)):
            with self.assertRaisesRegex(extensions.ExtensionError, f"extension '{PACKAGE}'.*features"):
                extensions.features("app")

    def test_a_features_module_with_a_broken_import_is_an_error_not_skipped(self):
        make_package(self.root / "extensions", features="import fake_not_installed_dependency\n")
        with mock.patch.object(extensions, "manifests", lambda: self.load(COVEY_EXTENSIONS=PACKAGE)):
            with self.assertRaisesRegex(extensions.ExtensionError, f"extension '{PACKAGE}'"):
                extensions.features("app")

    def test_none_enabled_adds_none(self):
        with mock.patch.object(extensions, "manifests", lambda: ()):
            self.assertEqual(extensions.features("app"), [])


class MergeTest(ExtensionCase):
    def fake(self, **replace):
        make_package(self.root / "extensions")
        (found,) = self.load(COVEY_EXTENSIONS=PACKAGE)
        return found if not replace else extensions.Extension(**{**found.__dict__, **replace})

    def other(self, package, **fields):
        base = dict(harnesses={}, providers=(), retired_prefixes={}, retired_harnesses={})
        return extensions.Extension(package, **{**base, **fields})

    def test_without_extensions_the_tables_are_the_core_ones(self):
        harnesses, retired = roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, ())
        self.assertEqual((harnesses, retired), (roster.CORE_HARNESSES, roster.CORE_RETIRED))
        self.assertEqual((list(harnesses), list(retired)), (list(roster.CORE_HARNESSES), list(roster.CORE_RETIRED)))
        known, prefixes = providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, ())
        self.assertEqual((known, prefixes), (providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES))
        # The module constants are what they were, when no extension is enabled here.
        if not extensions.manifests():
            self.assertEqual((roster.HARNESSES, roster.RETIRED), (roster.CORE_HARNESSES, roster.CORE_RETIRED))
            self.assertEqual((providers.PROVIDERS, providers.RETIRED_PREFIXES),
                             (providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES))
            self.assertEqual(roster.NAMES, tuple(roster.CORE_HARNESSES))

    def test_the_core_comes_first_and_the_extension_s_entries_follow_in_order(self):
        harnesses, retired = roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, (self.fake(),))
        self.assertEqual(list(harnesses), [*roster.CORE_HARNESSES, "fakeh", "fakep"])
        self.assertEqual(list(retired), [*roster.CORE_RETIRED, "oldfake"])
        self.assertEqual(harnesses["fakeh"], roster.RosterEntry(__name__, "FakeStore", live_questions=True))
        self.assertEqual(harnesses["fakep"].store_module, "x.y")
        self.assertTrue(harnesses["fakep"].paused_questions)
        self.assertEqual(list(harnesses)[0], "codex")  # The default route stays the core's first.
        known, prefixes = providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, (self.fake(),))
        self.assertEqual(known[:len(providers.CORE_PROVIDERS)], providers.CORE_PROVIDERS)
        self.assertEqual([(p.key, p.harness, p.prefix, p.menu) for p in known[len(providers.CORE_PROVIDERS):]],
                         [("fakeprov", "fakeh", "", ""), ("fakeprov", "codex", "fake/", "Fake menu")])
        self.assertEqual(list(prefixes), [*providers.CORE_RETIRED_PREFIXES, "gone/"])

    def test_the_derived_sets_come_from_the_merged_table(self):
        harnesses, _ = roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, (self.fake(),))
        live = frozenset(n for n, h in harnesses.items() if h.live_questions)
        self.assertIn("fakeh", live)
        self.assertNotIn("fakep", live)
        # One that says so runs on a device (core/devices.py harness_names); the core's are Claude, Codex and Antigravity.
        on_devices = tuple(n for n, h in harnesses.items() if h.devices)
        self.assertEqual(on_devices, ("codex", "claude", "agy", "fakep"))

    def test_a_second_extension_follows_the_first(self):
        second = self.other("second_ext", harnesses={"third": {"module": "m", "store": "S"}})
        harnesses, _ = roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, (self.fake(), second))
        self.assertEqual(list(harnesses)[-3:], ["fakeh", "fakep", "third"])

    def test_an_entry_with_after_is_listed_right_after_that_harness(self):
        entry = {"module": "m", "store": "S", "after": "claude"}
        harnesses, _ = roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED,
                                     (self.other("late", harnesses={"later": dict(entry)}),
                                      self.other("missing", harnesses={"nowhere": {**entry, "after": "absent"}})))
        self.assertEqual(list(harnesses), ["codex", "claude", "later", "dsh", "agy", "acp", "nowhere"])

    def test_a_harness_name_of_the_core_is_refused_with_the_package_name(self):
        clash = self.other("clash_ext", harnesses={"claude": {"module": "m", "store": "S"}})
        with self.assertRaisesRegex(extensions.ExtensionError, "extension 'clash_ext'.*'claude'.*the core"):
            roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, (clash,))

    def test_a_retired_name_of_the_core_is_refused_too(self):
        clash = self.other("clash_ext", harnesses={"kiro": {"module": "m", "store": "S"}})
        with self.assertRaisesRegex(extensions.ExtensionError, "extension 'clash_ext'.*'kiro'"):
            roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED, (clash,))

    def test_a_name_another_extension_has_is_refused_naming_both(self):
        with self.assertRaisesRegex(extensions.ExtensionError, f"extension 'second_ext'.*'fakeh'.*{PACKAGE}"):
            roster.merged(roster.CORE_HARNESSES, roster.CORE_RETIRED,
                          (self.fake(), self.other("second_ext", harnesses={"fakeh": {"module": "m", "store": "S"}})))

    def test_a_provider_on_a_harness_and_prefix_that_is_taken_is_refused(self):
        clash = self.other("clash_ext", providers=({"key": "x", "harness": "codex", "name": "L", "prefix": "",
                                                     "access": "a"},))
        with self.assertRaisesRegex(extensions.ExtensionError, "extension 'clash_ext'.*provider 'x'.*the core"):
            providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, (clash,))

    def test_a_retired_prefix_that_is_listed_is_refused(self):
        clash = self.other("clash_ext", retired_prefixes={"traex/": "TRAE"})
        with self.assertRaisesRegex(extensions.ExtensionError, "extension 'clash_ext'.*'traex/'"):
            providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, (clash,))

    def test_a_merged_provider_is_found_by_its_prefix(self):
        known, prefixes = providers.merged(providers.CORE_PROVIDERS, providers.CORE_RETIRED_PREFIXES, (self.fake(),))
        with mock.patch.object(providers, "PROVIDERS", known), mock.patch.object(providers, "RETIRED_PREFIXES", prefixes):
            self.assertEqual(providers.provider_of("codex", "fake/model").key, "fakeprov")
            self.assertEqual(providers.provider_of("codex", "gpt").key, "openai")
            self.assertEqual(providers.provider_of("fakeh", "m").key, "fakeprov")
            self.assertEqual(providers.retired_provider("gone/x"), "Gone")


class PackageCompatTest(ExtensionCase):
    """PACKAGE_ALIASES and RETIRED_PACKAGES: smooth upgrades across package renames and removals."""

    def setUp(self):
        super().setUp()
        from covey.service import plugins
        self.plugins = plugins
        self.home = self.root / "data"
        self.environ = {"COVEY_DATA_HOME": str(self.home)}

    def choose(self, text):
        (self.home / "extensions").mkdir(parents=True, exist_ok=True)
        (self.home / "extensions" / "enabled").write_text(text, encoding="utf-8")

    def test_manifest_aliases_and_retired_packages_work_without_importing_or_mutating_sys_path(self):
        make_package(
            self.root / "extensions",
            name="base_ext",
            manifest="""
                PACKAGE_ALIASES = {"old_alias": "new_ext", "chain_a": "old_alias"}
                RETIRED_PACKAGES = {"gone_ext": "replaced by v1 plugin", "still_here": "transition"}
            """,
            features=None,
        )
        make_package(self.root / "extensions", name="new_ext", manifest="HARNESSES = {}\n", features=None)
        make_package(self.root / "extensions", name="still_here", manifest="HARNESSES = {}\n", features=None)
        self.enable_file("base_ext\n")
        self.choose("+old_alias\n+gone_ext\n+still_here\n-gone_ext\n+chain_a\n")

        before_path = list(sys.path)
        with self.assertLogs(extensions.LOG.name, level="INFO") as logs:
            on_list = extensions.enabled(self.environ, self.root)
        self.assertEqual(sys.path, before_path)
        # Later '+chain_a' maps to 'new_ext' and moves it to the end per choice-file last-line-wins order.
        self.assertEqual(on_list, ["base_ext", "still_here", "new_ext"])
        self.assertTrue(any("mapped to" in line for line in logs.output), logs.output)
        self.assertTrue(any("skipping retired extension" in line for line in logs.output), logs.output)

        # Load and deploy_check succeed without blocking upgrade, and emit migration notes.
        loaded = extensions.load(self.environ, self.root)
        self.assertEqual([ext.package for ext in loaded], ["base_ext", "still_here", "new_ext"])
        dep = self.plugins.deploy_check(None, self.environ, self.root)
        self.assertTrue(dep["ok"], dep)
        self.assertTrue(any("自动映射旧包名" in n for n in dep["notes"]), dep["notes"])
        self.assertTrue(any("自动跳过已退役包" in n for n in dep["notes"]), dep["notes"])

    def test_core_level_aliases_and_retired_sets_apply_to_choices_and_env(self):
        make_package(self.root / "extensions", name="renamed_pkg", manifest="HARNESSES = {}\n", features=None)
        self.enable_file("renamed_pkg\n")
        self.choose("-legacy_pkg\n+retired_pkg\n")
        with mock.patch.object(extensions, "PACKAGE_ALIASES", {"legacy_pkg": "renamed_pkg"}), \
                mock.patch.object(extensions, "RETIRED_PACKAGES", frozenset({"retired_pkg"})):
            self.assertEqual(extensions.choices(self.environ, self.root), ([], ["renamed_pkg"]))
            self.assertEqual(extensions.enabled(self.environ, self.root), [])
            env_enabled = extensions.enabled(
                {**self.environ, "COVEY_EXTENSIONS": "legacy_pkg,retired_pkg"},
                self.root,
            )
            self.assertEqual(env_enabled, ["renamed_pkg"])

    def test_unretired_missing_package_still_raises_extension_error(self):
        self.choose("+unknown_missing\n")
        self.assertEqual(extensions.enabled(self.environ, self.root), ["unknown_missing"])
        with self.assertRaisesRegex(extensions.ExtensionError, "unknown_missing"):
            extensions.load(self.environ, self.root)

    def test_invalid_manifest_compat_fields_are_refused(self):
        for idx, bad in enumerate((
            'PACKAGE_ALIASES = {"same": "same"}\n',
            'PACKAGE_ALIASES = {"bad-name": "ok"}\n',
            'RETIRED_PACKAGES = 123\n',
            'RETIRED_PACKAGES = ["bad-name"]\n',
        )):
            pkg = f"bad_compat_{idx}"
            make_package(self.root / "extensions", name=pkg, manifest=bad, features=None)
            with self.assertRaises(extensions.ExtensionError):
                self.load(COVEY_EXTENSIONS=pkg)

    def test_doctor_fix_rewrites_choice_file_and_turn_maps_alias(self):
        make_package(
            self.root / "extensions",
            name="base_ext",
            manifest='PACKAGE_ALIASES = {"old_ext": "new_ext"}\nRETIRED_PACKAGES = ["old_gone"]\n',
            features=None,
        )
        make_package(self.root / "extensions", name="new_ext", manifest="HARNESSES = {}\n", features=None)
        self.enable_file("base_ext\n")
        self.choose("# keep comment\n+old_ext\n+old_gone\n")

        doc = self.plugins.doctor(self.environ, self.root)
        self.assertTrue(doc["ok"], doc)
        self.assertTrue(doc["choice_migrations"])
        self.assertFalse(doc["fixed_choices"])

        fixed = self.plugins.doctor(self.environ, self.root, fix=True)
        self.assertTrue(fixed["ok"], fixed)
        self.assertTrue(fixed["fixed_choices"])
        rewritten = (self.home / "extensions" / "enabled").read_text(encoding="utf-8")
        self.assertIn("+new_ext", rewritten)
        self.assertNotIn("old_ext", rewritten)
        self.assertNotIn("old_gone", rewritten)

        # Turning by old alias name resolves to canonical package name.
        turned = self.plugins.turn("old_ext", False, self.environ, self.root)
        self.assertTrue(turned["ok"], turned)
        self.assertIn("已由旧包名 old_ext 映射", turned["message"])
        self.assertEqual(extensions.enabled(self.environ, self.root), ["base_ext"])


class UnifiedFeaturesTest(UnifiedCase):
    def test_the_extensions_features_come_last_and_add_their_threads_and_menu_items(self):
        class Thing:
            def threads(self):
                return [("fake-thread", lambda ctx: None)]

            def menu_items(self):
                return {"fake_key": lambda ctx, event: None}

        thing = Thing()
        with mock.patch.object(extensions, "features", lambda app: [thing]):
            app, _ = self.bridge()
        self.assertIs(app.features[-1], thing)
        self.assertEqual(len(app.features), len(self.app.features) - len(self.app.extension_features) + 1)
        self.assertEqual(app.features[:-1], tuple(f for f in app.features if f is not thing))
        self.assertIn("fake-thread", [name for name, _ in app.worker_targets()])
        self.assertNotIn("fake-thread", [name for name, _ in self.app.worker_targets()])


if __name__ == "__main__":
    unittest.main()
