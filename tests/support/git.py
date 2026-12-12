"""Throwaway Git repositories for diff and worktree tests."""
from __future__ import annotations

import subprocess
from pathlib import Path


# A git call of a throwaway repository takes well under a second; one stuck on a slow disk ends here instead of holding
# its module to test_map.py's 600 s (its retry runs it again).
GIT_SECONDS = 120


def run_git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True,
                          timeout=GIT_SECONDS).stdout


def init_git_repo(root: Path) -> None:
    run_git(root, "init")
    run_git(root, "config", "user.email", "unit@example.com")
    run_git(root, "config", "user.name", "Unit Test")


def commit_all(root: Path, message: str = "init") -> None:
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", message)
