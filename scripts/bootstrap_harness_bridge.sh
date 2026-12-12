#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKDIR=""
PROFILE=""
APP_ID=""
STATE_DIR=""
INSTANCE_ID=""
EXTRA=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --workdir) WORKDIR="${2:?}"; shift 2 ;;
    --profile) PROFILE="${2:?}"; shift 2 ;;
    --app-id) APP_ID="${2:?}"; shift 2 ;;
    --state-dir) STATE_DIR="${2:?}"; shift 2 ;;
    --instance-id) INSTANCE_ID="${2:?}"; shift 2 ;;
    --help|-h)
      printf '%s\n' 'Usage: bootstrap_harness_bridge.sh --workdir DIR [--profile PROFILE --app-id APP_ID | --instance-id ID] [--state-dir DIR] [bridge options]'
      printf '%s\n' 'Without --profile/--app-id, starts a Feishu-free local service (default --instance-id local).'
      printf '%s\n' 'Bridge options: --owner OPEN_ID or --pairing-file FILE; --harness-config FILE; Codex model/transport flags.'
      printf '%s\n' 'Codex sandbox defaults to danger-full-access; --sandbox can restrict it.'
      printf '%s\n' 'Persists service configuration. Boot registration is installed separately with covey_service_install.py.'
      exit 0 ;;
    *) EXTRA+=("$1"); shift ;;
  esac
done
[ -d "$WORKDIR" ] || { printf 'workdir is required and must be a directory\n' >&2; exit 2; }
if [ -n "$PROFILE" ] && [ -z "$APP_ID" ]; then
  printf 'profile requires app-id\n' >&2; exit 2
fi
if [ -n "$APP_ID" ] && [ -z "$PROFILE" ]; then
  printf 'app-id requires profile\n' >&2; exit 2
fi
# The manifest keeps this shell's LARK_* settings. A permission variable the backends no longer read, set to a
# value that restricted them, would register a service looser than asked (core/ignored_env.py): refused.
python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from covey.core.ignored_env import loosened
lines = loosened()
for line in lines: print("refused: " + line, file=sys.stderr)
sys.exit(2 if lines else 0)' "$ROOT" || exit 2
if [ -z "$STATE_DIR" ]; then
  TAG="${APP_ID:-${INSTANCE_ID:-local}}"
  STATE_DIR="$(python3 -B "$ROOT/bin/covey_paths.py" "harness-$TAG")"
fi
BRIDGE_FEISHU=()
if [ -n "$PROFILE" ]; then
  BRIDGE_FEISHU=(--profile "$PROFILE" --app-id "$APP_ID")
fi
python3 -B "$ROOT/bin/covey_service.py" launch \
  --state-dir "$STATE_DIR" --workdir "$WORKDIR" --profile "$PROFILE" \
  -- "$(command -v python3)" -B "$ROOT/bin/covey_bridge.py" --harness unified \
  --state-dir "$STATE_DIR" --workdir "$WORKDIR" ${BRIDGE_FEISHU[@]+"${BRIDGE_FEISHU[@]}"} \
  --sandbox danger-full-access ${EXTRA[@]+"${EXTRA[@]}"}
python3 -B "$ROOT/bin/covey_service.py" status --state-dir "$STATE_DIR"
