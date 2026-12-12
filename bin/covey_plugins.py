#!/usr/bin/env python3
"""Stable entry path; the implementation is covey.service.plugins."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    # First on sys.path: an empty PYTHONPATH entry puts the cwd ahead of anything
    # appended, and the cwd may hold another checkout of this package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from covey.app import old_paths
    old_paths.install()  # deploy-check imports every hook module of an extension, which may name a moved module's old path.
    runpy.run_module("covey.service.plugins", run_name="__main__", alter_sys=True)
