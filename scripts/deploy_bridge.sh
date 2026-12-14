#!/bin/bash
# Deploy Covey from a git checkout, following docs/deploy.md#部署新版本 steps 1-4.
# Prints one JSON line on stdout (exit 0: ok, 1: a check failed, 2: bad arguments, 3: another deploy is running);
# command logs go to the run dir.
#
#   deploy_bridge.sh --workdir DIR --profile NAME [--app-id ID] [--state-dir DIR] [--harness-config FILE]
#                    [--check-only] [--repo CHECKOUT] [--commit REV] [--run-dir DIR] [--allow-command-change]
#                    [--ext-repo CHECKOUT [--ext-commit REV]]... [--allow-core-mismatch] [--allow-rollback]
#                    [--allow-extension-checks] [--restart-gate DIR] [-- BRIDGE_OPTION ...]
#
# Implementation lives in scripts/deploy_bridge.py so both CLI invocations and in-process tests share one code path.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
unset HTTPS_PROXY
exec python3 -B -I "$ROOT/scripts/deploy_bridge.py" "$ROOT" "$@"
