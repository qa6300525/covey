#!/usr/bin/env bash
# Idempotently sync web source files into the local build/typecheck
# mirror ($HOME/covey-data/web/app) without wiping node_modules or triggering interactive npx.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST_DIR="${1:-${COVEY_DATA_HOME:-$HOME/covey-data}/web/app}"

if [[ ! -d "$DEST_DIR/node_modules" ]]; then
  echo "Error: $DEST_DIR/node_modules not found. Initialize mirror once with web/scripts/build.sh first." >&2
  exit 1
fi

for sub in client server shared scripts; do
  if [[ -d "$SRC_DIR/$sub" ]]; then
    rsync -a --delete "$SRC_DIR/$sub/" "$DEST_DIR/$sub/"
  fi
done

for cfg in tsconfig.json tsconfig.app.json tsconfig.node.json tsconfig.selfhost.json nest-cli.selfhost.json vite.config.ts vite.selfhost.config.ts vite-layer-order.ts vite-pwa-manifest.ts vite-vendor-chunks.ts vite-web-build.ts tailwind.config.ts tailwind.selfhost.config.ts; do
  if [[ -f "$SRC_DIR/$cfg" ]]; then
    cp "$SRC_DIR/$cfg" "$DEST_DIR/$cfg"
  fi
done

echo "Synced web source -> $DEST_DIR"
