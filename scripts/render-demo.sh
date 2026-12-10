#!/usr/bin/env bash
# Render the README demo with a real terminal.
#
#   bash scripts/render-demo.sh
#
# Requires vhs, ttyd, ffmpeg, and ffprobe (see docs/demo.tape). The tape uses an
# isolated .demo-state directory and a local fixture server on port 18765. This
# wrapper cleans both up even when vhs fails, because vhs exits before the
# trailing hidden commands in a tape are guaranteed to run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

cleanup() {
    CHROME_CDP_HOME="$ROOT/.demo-state" CHROME_CDP_NAME=demo \
        chrome-cdp stop demo >/dev/null 2>&1 || true
    fuser -k 18765/tcp >/dev/null 2>&1 || true
    rm -rf "$ROOT/.demo-state" "$ROOT/.demo-config"
}
trap cleanup EXIT INT TERM

vhs "$ROOT/docs/demo.tape"
