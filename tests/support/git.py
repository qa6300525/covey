"""Throwaway Git repositories for diff and worktree tests."""
from __future__ import annotations

import atexit
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

_TEMPLATE_LOCK = threading.Lock()
_TEMPLATE_DIR: Path | None = None


def _blank_repo() -> Path:
    """One initialized, configured blank Git repo per process; copying ``.git`` avoids 3 git spawns per test."""
    global _TEMPLATE_DIR
    if _TEMPLATE_DIR is not None and (_TEMPLATE_DIR / ".git").is_dir():
        return _TEMPLATE_DIR
    with _TEMPLATE_LOCK:
        if _TEMPLATE_DIR is not None and (_TEMPLATE_DIR / ".git").is_dir():
            return _TEMPLATE_DIR
        tmp = Path(tempfile.mkdtemp(prefix="covey-git-tpl-"))
        atexit.register(shutil.rmtree, tmp, True)
        run_git(tmp, "init", "-q")
        run_git(tmp, "config", "user.email", "unit@example.com")
        run_git(tmp, "config", "user.name", "Unit Test")
        run_git(tmp, "config", "commit.gpgsign", "false")
        _TEMPLATE_DIR = tmp
        return _TEMPLATE_DIR


def run_git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True).stdout


def init_git_repo(root: Path) -> None:
    target = Path(root) / ".git"
    if target.exists():
        run_git(root, "init", "-q")
        run_git(root, "config", "user.email", "unit@example.com")
        run_git(root, "config", "user.name", "Unit Test")
        return
    shutil.copytree(_blank_repo() / ".git", target)


def commit_all(root: Path, message: str = "init") -> None:
    run_git(root, "add", ".")
    run_git(root, "commit", "-q", "-m", message)
