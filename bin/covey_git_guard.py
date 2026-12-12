#!/usr/bin/env python3
"""Stable entry path of the git shim's commit check (core/home.py GIT_SHIM_TEXT); the implementation is
covey.core.git_guard. Exit 3: the commit holds Covey's inside words and is not made; anything else lets git run."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    # First on sys.path: the shim runs it with -I, and the cwd may hold another checkout of this package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("covey.core.git_guard", run_name="__main__", alter_sys=True)
