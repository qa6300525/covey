"""The old import paths of the modules moved into app/'s subpackages keep working for one release (covey/app/old_paths.py)."""
from __future__ import annotations

import ast
import subprocess
import sys
import unittest

from support import REPO

from covey.app import old_paths

# A fresh interpreter: what the old paths do the first time, which this process's imports have already settled.
SCRIPT = """
import sys
from unittest import mock
from covey.app import old_paths
old_paths.install()
old_paths.install()
assert sum(isinstance(finder, old_paths.Finder) for finder in sys.meta_path) == 1, sys.meta_path
assert isinstance(sys.meta_path[0], old_paths.Finder)

import covey.app.proxy.proxy_send as new
import covey.app.proxy_send as old
assert old is new and sys.modules["covey.app.proxy_send"] is new
assert new.__name__ == new.__spec__.name == "covey.app.proxy.proxy_send", (new.__name__, new.__spec__)

from covey.app import steering                      # First by its old path: the module loads under its new name.
from covey.app.steer import steering as moved
assert steering is moved and steering.__name__ == "covey.app.steer.steering"

real = new.plain_mentions
with mock.patch("covey.app.proxy_send.plain_mentions") as fake:
    assert new.plain_mentions is fake               # A patch by the old path is on the module the code uses.
assert new.plain_mentions is real
with mock.patch.object(old, "plain_mentions") as fake:
    assert new.plain_mentions is fake
assert new.plain_mentions is real

import covey.app.proxy_send                         # Once more: still one line on stderr.
import covey.app.proxy as package                   # Named like its subpackage: the subpackage, no old module.
assert package.__path__ and not hasattr(package, "Proxy")

# The second wave: a personal extension's tests import these three by their old paths.
from covey.app import butler_projects, butler_topics, project_loop
from covey.app.butler import butler_projects as projects_tools, butler_topics as topic_tools
from covey.app.project import project_loop as loop
assert butler_projects is projects_tools and butler_topics is topic_tools and project_loop is loop
assert loop.__name__ == "covey.app.project.project_loop"
with mock.patch("covey.app.project_loop.ProjectLoop") as fake:
    assert loop.ProjectLoop is fake
with mock.patch("covey.app.butler_projects.projects_list") as fake:
    assert projects_tools.projects_list is fake
import covey.app.butler as butler_package           # app/butler.py and app/launch.py: their subpackages' namesakes.
import covey.app.launch as launch_package
assert butler_package.__path__ and not hasattr(butler_package, "Butler")
assert launch_package.__path__ and not hasattr(launch_package, "build_launch_card")
from covey.app.butler.butler import Butler
from covey.app.launch.launch import build_launch_card

# The third wave: the extension's tests import these by their old paths until it is rewritten.
from covey.app import self_upgrade, web_panels
from covey.app.interaction import Interaction
from covey.app.panels import self_upgrade as upgrade
from covey.app.web import web_panels as panels
from covey.app.clicks.interaction import Interaction as Moved
assert self_upgrade is upgrade and web_panels is panels and Interaction is Moved
from covey.app.turns import runner
with mock.patch("covey.app.runner.runner_main") as fake:
    assert runner.runner_main is fake
try:
    import covey.app.no_such_module
except ModuleNotFoundError as error:
    assert error.name == "covey.app.no_such_module", error.name
    print("missing-ok")
"""


class OldPathTests(unittest.TestCase):

    def test_an_old_path_is_the_moved_module_patches_reach_it_and_its_first_use_is_told_once(self):
        done = subprocess.run([sys.executable, "-B", "-c", SCRIPT], cwd=REPO, capture_output=True, text=True,
                              timeout=120, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("missing-ok", done.stdout)
        self.assertEqual(done.stderr.count("covey.app.proxy_send moved to covey.app.proxy.proxy_send"), 1, done.stderr)
        self.assertEqual(done.stderr.count("covey.app.steering moved to covey.app.steer.steering"), 1, done.stderr)
        for name, package in (("butler_projects", "butler"), ("butler_topics", "butler"), ("project_loop", "project"),
                              ("self_upgrade", "panels"), ("web_panels", "web"), ("interaction", "clicks"),
                              ("runner", "turns")):
            self.assertEqual(done.stderr.count(f"covey.app.{name} moved to covey.app.{package}.{name}"), 1, done.stderr)
        self.assertEqual(done.stderr.count("moved to"), 9, done.stderr)

    def test_every_recorded_move_is_where_it_says_and_only_a_subpackages_namesake_has_no_old_path(self):
        app = REPO / "covey" / "app"
        for name, package in old_paths.MOVED.items():
            self.assertTrue((app / package / f"{name}.py").is_file(), name)
            self.assertFalse((app / f"{name}.py").exists(), name)
            self.assertEqual((app / package / "__init__.py").read_text(), "", package)
            expected = None if name in old_paths.SUBPACKAGES else f"covey.app.{package}.{name}"
            self.assertEqual(old_paths.new_path(f"covey.app.{name}"), expected)
        self.assertIsNone(old_paths.new_path("covey.app.unified"))
        self.assertIsNone(old_paths.new_path("covey.core.steer"))

    def test_the_bridge_the_task_runner_a_deploys_check_and_the_tests_install_it_before_an_extension_loads(self):
        for shell, first in (("covey_bridge.py", "covey.app.unified"), ("covey_runner.py", "covey.app.turns.runner"),
                             ("covey_plugins.py", "covey.service.plugins")):
            tree = ast.parse((REPO / "bin" / shell).read_text())
            body = next(node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.If))
                        and any("old_paths.install()" == ast.unparse(s) for s in node.body)).body
            order = [ast.unparse(statement) for statement in body]
            install = order.index("old_paths.install()")
            app = next(i for i, text in enumerate(order) if first in text)
            self.assertLess(install, app, shell)
        # Any process that builds the Bridge without those shells (a probe, a script) has it from app/unified.py.
        probe = ("import sys; import covey.app.unified; from covey.app import old_paths; "
                 "print(any(isinstance(f, old_paths.Finder) for f in sys.meta_path))")
        done = subprocess.run([sys.executable, "-B", "-c", probe], cwd=REPO, capture_output=True, text=True, timeout=120,
                              env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO), "COVEY_EXTENSIONS": ""})
        self.assertEqual(done.stdout.strip(), "True", done.stderr)
        self.assertTrue(any(isinstance(finder, old_paths.Finder) for finder in sys.meta_path))  # tests/support did it.
        support = (REPO / "tests" / "support" / "__init__.py").read_text()
        self.assertLess(support.index("_old_paths.install()"), support.index("from covey.core import extensions"))


if __name__ == "__main__":
    unittest.main()
