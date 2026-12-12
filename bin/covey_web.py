#!/usr/bin/env python3
"""Self-hosted web workbench login approval and one-time login link CLI."""

import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
runpy.run_module("covey.service.web_cli", run_name="__main__", alter_sys=True)
