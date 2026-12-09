#!/usr/bin/env bash
# Reproducible chrome-cdp demo against local fixtures, no public internet.
#
# Serves benchmarks/fixtures over loopback, starts an isolated headless Chrome
# instance in a temporary CHROME_CDP_HOME, and walks through open, snap, click,
# net, and text. Every command is echoed before it runs so the output reads like
# a terminal session.
#
# docs/demo.gif is generated from a captured run of this script. To refresh it:
#   bash scripts/demo.sh > docs/demo.log 2>&1
#   python3 scripts/render_demo_gif.py
set -eu

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FIXTURES="$ROOT/benchmarks/fixtures"
PORT=8765
INSTANCE="demo"

# Resolve a usable chrome-cdp entry point. CI runs from a checkout where the
# console script lives in .venv, not on PATH, so fall back to it before giving
# up. CHROME_CDP overrides everything.
CDP="${CHROME_CDP:-}"
if [ -z "$CDP" ]; then
    if command -v chrome-cdp >/dev/null 2>&1; then
        CDP="$(command -v chrome-cdp)"
    elif [ -x "$ROOT/.venv/bin/chrome-cdp" ]; then
        CDP="$ROOT/.venv/bin/chrome-cdp"
    else
        printf 'error: chrome-cdp not found; install it or set CHROME_CDP\n' >&2
        exit 1
    fi
fi

CHROME_CDP_HOME="$(mktemp -d)"
export CHROME_CDP_HOME
export CHROME_CDP_NAME="$INSTANCE"
# Keep loopback traffic away from any configured HTTP proxy.
export NO_PROXY="127.0.0.1,localhost,::1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

HTTP_PID=""

cleanup() {
    "$CDP" stop --name "$INSTANCE" >/dev/null 2>&1 || true
    if [ -n "$HTTP_PID" ]; then
        kill "$HTTP_PID" >/dev/null 2>&1 || true
        wait "$HTTP_PID" 2>/dev/null || true
    fi
    rm -rf "$CHROME_CDP_HOME"
}
trap cleanup EXIT INT TERM

# echo_cmd COMMAND... prints the command with the resolved binary shown as
# "chrome-cdp", so a transcript from a checkout using .venv matches one using
# a globally installed binary.
echo_cmd() {
    printf '$ chrome-cdp'
    printf ' %s' "${@:2}"
    printf '\n'
}

# run COMMAND... echoes the command as typed, then runs it.
run() {
    echo_cmd "$@"
    "$@"
    printf '\n'
}

# run_sliced FIRST LAST COMMAND... echoes the command, runs it into a temp
# file, and prints the first FIRST lines plus the last LAST lines, with "..."
# marking the gap. Keeps long snapshots readable without losing the stats line.
run_sliced() {
    first=$1
    last=$2
    shift 2
    echo_cmd "$@"
    tmp="$(mktemp)"
    if "$@" >"$tmp" 2>&1; then
        status=0
    else
        status=$?
    fi
    total="$(wc -l <"$tmp")"
    head -n "$first" "$tmp"
    if [ "$total" -gt $((first + last)) ]; then
        printf '...\n'
        tail -n "$last" "$tmp"
    elif [ "$total" -gt "$first" ]; then
        tail -n +"$((first + 1))" "$tmp"
    fi
    rm -f "$tmp"
    printf '\n'
    return "$status"
}

printf 'Starting fixture server on http://127.0.0.1:%s\n' "$PORT"
python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$FIXTURES" >/dev/null 2>&1 &
HTTP_PID=$!
sleep 1

printf 'Starting headless Chrome in an isolated profile\n\n'
"$CDP" start --port 0 --name "$INSTANCE"
printf '\n'

run_sliced 20 1 "$CDP" open "http://127.0.0.1:$PORT/dashboard.html" --snap --stats
run_sliced 10 1 "$CDP" snap -i --stats
# e4 is the "Restart #1001" button. Clicking it updates the "Last action" line
# in the page, so the printed diff shows a real state change.
run "$CDP" click e4 --stats
# The restart buttons on the page point at /api/v1/services/<id>/restart. The
# static fixture server answers 501, which gives `net --failed` something real
# to show without any external request.
run "$CDP" eval "fetch('/api/v1/services/1001/restart', {method: 'POST'}).then((r) => r.status)"
run "$CDP" net --failed
run_sliced 16 0 "$CDP" text --markdown --selector main
