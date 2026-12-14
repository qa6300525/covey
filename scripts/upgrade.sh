#!/bin/bash
# 日常升级（docs/deploy.md 日常升级）：把 ./install 装的机器人换到上游的新提交。真正的部署还是 scripts/deploy_bridge.sh
# （docs/deploy.md 升级与回滚），这里替你做它前后那几步：
#
#   scripts/upgrade.sh [--dry-run] [--state-dir DIR] [--ref REV] [--no-fetch]
#
# Implementation lives in scripts/upgrade.py so both CLI invocations and in-process tests share one code path.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 -B -I "$ROOT/scripts/upgrade.py" "$ROOT" "$@"
