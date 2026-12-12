"""scripts/deploy_bridge.sh on a fake state directory and service root (DeployFixture), and throwaway git
repositories of a core and an extension for it (``make_repo``, EXT_FILES): shared by tests/test_tooling_scripts.py and
tests/test_deploy_extensions.py."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from covey.service.manager import runtime_environment
from support import REPO

DEPLOY = REPO / "scripts" / "deploy_bridge.sh"
APP = "cli_test"


class DeployFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.data, self.services, self.workdir = self.root / "data", self.root / "services", self.root / "work"
        self.state = self.data / f"harness-{APP}"
        for path in (self.state, self.services / "services", self.workdir):
            path.mkdir(parents=True)
        self.env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(self.root)), "LANG": "C.UTF-8",
                    "TMPDIR": str(self.root), "COVEY_DATA_HOME": str(self.data),
                    "COVEY_SERVICE_ROOT": str(self.services), "APP_ID": APP}
        self.args = ["--harness", "unified", "--state-dir", str(self.state), "--workdir", str(self.workdir),
                     "--profile", "bot", "--app-id", APP, "--sandbox", "danger-full-access",
                     "--harness-config", str(self.data / "harnesses.json"), "--sandbox", "danger-full-access"]
        self.manifest(runtime_environment(self.env), self.args)

    def manifest(self, environment, args):
        python = shutil.which("python3", path=self.env["PATH"])
        (self.services / "services" / "a.json").write_text(json.dumps({
            "state_dir": str(self.state.resolve()), "environment": environment,
            "command": [python, "-B", "/releases/old/bin/covey_bridge.py", *args]}))

    def deploy(self, *args, env=None):
        child = subprocess.run(["bash", str(DEPLOY), *args], env=env or self.env, capture_output=True, text=True,
                               timeout=120)
        lines = child.stdout.splitlines()
        self.assertEqual(len(lines), 1, child.stdout + child.stderr)
        return child.returncode, json.loads(lines[0])


def make_repo(path, files, message="init"):
    """A git repository at path with the given files ({relative path: text}, one commit); returns its commit."""
    for name, text in files.items():
        target = Path(path) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}
    for cmd in (["init", "-q", "-b", "master"], ["add", "-A"], ["commit", "-q", "-m", message]):
        subprocess.run(["git", *cmd], cwd=path, env=env, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True).stdout.strip()


EXT_FILES = {"acme_ext/manifest.py": "HARNESSES = {}\n", "acme_ext/__init__.py": "",
             "acme_ext/bin/acme_tool.py": "# the real one\n",
             "acme_ext/standalone/core.lock": "x\n", "acme_ext/tests/test_x.py": "# t\n",
             "README.md": "ext\n", "core.lock": "# comment\n{core}\n", "dev/test.sh": "#!/bin/sh\n"}
