#!/usr/bin/env python3
"""Deterministic local benchmark for chrome-cdp payload sizes.

Usage:
    uv run python benchmarks/local_fixtures.py [--rounds 3] [--json PATH] [--check]

Methodology:
    The pages under ``benchmarks/fixtures/`` are self-contained HTML files with
    inline CSS and JavaScript and no external network requests. Each run serves
    them over loopback, starts an isolated Chrome instance in a temporary
    ``CHROME_CDP_HOME``, and measures four payloads per page:

    * raw HTML bytes on disk;
    * characters printed by ``open --snap --stats`` (the full compressed snapshot);
    * characters printed by ``snap -i --stats`` (interactive refs only);
    * characters printed by ``text --markdown``;
    * characters in the diff after clicking a known ref, parsed from the
      ``# diff ... (N vs M chars)`` stats line.

    Each round opens every page from a clean full snapshot, so the diff baseline
    is the page as served. ``--rounds`` reports the median of measured rounds.
    The fixture server, the Chrome instance, and the temporary state directory
    are removed deterministically, including when a measurement fails.

    ``--check`` exits nonzero when the dashboard snapshot-to-raw ratio exceeds
    ``DASHBOARD_MAX_SNAP_RATIO`` or when the dashboard click diff exceeds
    ``MAX_DIFF_RATIO`` of the full snapshot.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chrome_cdp import server

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
INSTANCE = "bench-fixtures"
DASHBOARD_MAX_SNAP_RATIO = 0.25
MAX_DIFF_RATIO = 0.10


@dataclass(frozen=True)
class Fixture:
    name: str
    filename: str
    click_target: str


FIXTURES = (
    Fixture("dashboard", "dashboard.html", "Restart #1001"),
    Fixture("shadow", "shadow.html", "Increment support count"),
    Fixture("frames", "frames.html", "Submit request"),
    Fixture("canvas", "canvas.html", "Redraw chart"),
)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass


def _start_server() -> tuple[http.server.ThreadingHTTPServer, threading.Thread]:
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES_DIR))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def _bench_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["CHROME_CDP_HOME"] = str(home)
    # Keep loopback traffic away from any configured HTTP proxy.
    bypass = ["127.0.0.1", "localhost", "::1"]
    for key in ("NO_PROXY", "no_proxy"):
        existing = [part for part in env.get(key, "").split(",") if part]
        env[key] = ",".join(existing + [host for host in bypass if host not in existing])
    return env


def _cli(env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "chrome_cdp.cli", *args, "--name", INSTANCE],
        env=env,
        capture_output=True,
        text=True,
        check=check,
        timeout=60,
    )


def _find_ref(env: dict[str, str], target: str) -> str:
    proc = _cli(env, "snap", "-i", "--json")
    payload = json.loads(proc.stdout)
    nodes = payload.get("nodes", [])
    for node in nodes:
        if node.get("ref") and node.get("name") == target:
            return str(node["ref"])
    for node in nodes:
        name = str(node.get("name", ""))
        if node.get("ref") and target.lower() in name.lower():
            return str(node["ref"])
    raise RuntimeError(f"could not find a ref named {target!r} in the interactive snapshot")


def _parse_diff_chars(output: str, fixture: str) -> tuple[int, int]:
    match = re.search(r"# diff .*?\((\d+) vs (\d+) chars", output)
    if match is None:
        raise RuntimeError(
            f"click on {fixture!r} did not print a diff stats line; output was:\n{output}"
        )
    return int(match.group(1)), int(match.group(2))


def _clear_cache(home: Path) -> None:
    cache_dir = home / "instances" / INSTANCE / "cache"
    if not cache_dir.is_dir():
        return
    for path in cache_dir.glob("*.json"):
        path.unlink(missing_ok=True)


def _measure(env: dict[str, str], home: Path, base_url: str, fixture: Fixture) -> dict[str, Any]:
    # Start from an empty ref cache so ref ids and payload sizes do not depend
    # on how many pages this browser tab has already visited.
    _clear_cache(home)
    path = FIXTURES_DIR / fixture.filename
    raw_bytes = len(path.read_bytes())
    url = f"{base_url}/{fixture.filename}"

    open_output = _cli(env, "open", url, "--snap", "--stats").stdout
    interactive_output = _cli(env, "snap", "-i", "--stats").stdout
    markdown_output = _cli(env, "text", "--markdown").stdout
    ref = _find_ref(env, fixture.click_target)
    click_output = _cli(env, "click", ref, "--stats").stdout
    diff_chars, full_chars = _parse_diff_chars(click_output, fixture.name)

    return {
        "name": fixture.name,
        "raw_bytes": raw_bytes,
        "open_chars": len(open_output),
        "interactive_chars": len(interactive_output),
        "markdown_chars": len(markdown_output),
        "diff_chars": diff_chars,
        "full_chars": full_chars,
        "snapshot_ratio": len(open_output) / raw_bytes if raw_bytes else 0.0,
        "diff_ratio": diff_chars / full_chars if full_chars else 0.0,
    }


def _aggregate(rounds: list[dict[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    fixtures: list[dict[str, Any]] = []
    for fixture in FIXTURES:
        runs = [round_result[fixture.name] for round_result in rounds]
        entry: dict[str, Any] = {"name": fixture.name}
        for key in (
            "raw_bytes",
            "open_chars",
            "interactive_chars",
            "markdown_chars",
            "diff_chars",
            "full_chars",
        ):
            entry[key] = round(statistics.median([float(run[key]) for run in runs]))
        for key in ("snapshot_ratio", "diff_ratio"):
            entry[key] = round(statistics.median([float(run[key]) for run in runs]), 4)
        fixtures.append(entry)
    return fixtures


def _run_round(env: dict[str, str], home: Path, base_url: str) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for fixture in FIXTURES:
        results[fixture.name] = _measure(env, home, base_url, fixture)
    return results


def _check(fixtures: list[dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    dashboard = next((entry for entry in fixtures if entry["name"] == "dashboard"), None)
    if dashboard is None:
        return ["dashboard fixture is missing from the results"]
    ratio = float(dashboard["snapshot_ratio"])
    if ratio > DASHBOARD_MAX_SNAP_RATIO:
        problems.append(
            f"dashboard snapshot/raw ratio {ratio:.3f} exceeds {DASHBOARD_MAX_SNAP_RATIO:.2f}"
        )
    diff_ratio = float(dashboard["diff_ratio"])
    if diff_ratio > MAX_DIFF_RATIO:
        problems.append(
            f"dashboard click diff/full ratio {diff_ratio:.3f} exceeds {MAX_DIFF_RATIO:.2f}"
        )
    return problems


def _preflight() -> str | None:
    try:
        return server.find_chrome()
    except server.ServerError as exc:
        print(
            f"error: {exc}\n"
            "Install Chrome, Chromium, Brave, or Edge, or pass a browser path through "
            "CHROME_CDP_CHROME before running this benchmark.",
            file=sys.stderr,
        )
        return None


def _print_table(fixtures: list[dict[str, Any]], rounds: int) -> None:
    print(f"Deterministic local fixtures | {rounds} round(s) | median values\n")
    print(
        f"{'Fixture':<12} {'Raw HTML':>10} {'open snap':>11} {'snap/raw':>9} "
        f"{'snap -i':>9} {'text md':>9} {'click diff':>11} {'diff/full':>10}"
    )
    print("-" * 88)
    for entry in fixtures:
        print(
            f"{entry['name']:<12} {entry['raw_bytes']:>10,} {entry['open_chars']:>11,} "
            f"{entry['snapshot_ratio']:>8.1%} {entry['interactive_chars']:>9,} "
            f"{entry['markdown_chars']:>9,} {entry['diff_chars']:>11,} "
            f"{entry['diff_ratio']:>9.1%}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rounds", type=int, default=3, help="measured rounds; median is reported (default: 3)"
    )
    parser.add_argument("--json", metavar="PATH", help="write the aggregated results as JSON")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero when dashboard size or diff thresholds are exceeded",
    )
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")

    if _preflight() is None:
        return 2

    home = Path(tempfile.mkdtemp(prefix="chrome-cdp-fixtures-"))
    env = _bench_env(home)
    httpd: http.server.ThreadingHTTPServer | None = None
    thread: threading.Thread | None = None

    try:
        try:
            httpd, thread = _start_server()
            base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
            _cli(env, "start", "--port", "0")

            rounds: list[dict[str, dict[str, Any]]] = []
            for index in range(args.rounds):
                print(f"round {index + 1}/{args.rounds}", file=sys.stderr)
                rounds.append(_run_round(env, home, base_url))

            fixtures = _aggregate(rounds)
            _print_table(fixtures, args.rounds)

            result = {"rounds": args.rounds, "fixtures": fixtures}
            if args.json:
                out_path = Path(args.json)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    json.dumps(result, indent=2) + "\n",
                    encoding="utf-8",
                )

            problems = _check(fixtures) if args.check else []
            if problems:
                for problem in problems:
                    print(f"check failed: {problem}", file=sys.stderr)
                return 1
            if args.check:
                dashboard = next(entry for entry in fixtures if entry["name"] == "dashboard")
                print(
                    "\ncheck: dashboard snapshot/raw "
                    f"{dashboard['snapshot_ratio']:.1%} <= {DASHBOARD_MAX_SNAP_RATIO:.0%}; "
                    f"dashboard diff/full {dashboard['diff_ratio']:.1%} <= "
                    f"{MAX_DIFF_RATIO:.0%}"
                )
            return 0
        except subprocess.CalledProcessError as exc:
            print(
                f"error: chrome-cdp command failed ({exc.cmd})\n{exc.stderr}",
                file=sys.stderr,
            )
            return 1
        except (json.JSONDecodeError, RuntimeError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    finally:
        _cli(env, "stop", check=False)
        shutil.rmtree(home, ignore_errors=True)
        if httpd is not None:
            httpd.shutdown()
        if thread is not None:
            thread.join(timeout=2.0)


if __name__ == "__main__":
    raise SystemExit(main())
