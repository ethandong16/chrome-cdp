#!/usr/bin/env python3
"""Reproducible local benchmark for chrome-cdp snapshot compression and pipeline latency.

Usage:
    uv run python benchmarks/compare.py [--rows 30] [--rounds 1] [--warmup 0] [--json]

Methodology:
    Each round starts an isolated Chrome instance in a temporary CHROME_CDP_HOME,
    serves the dashboard over loopback, and measures payload sizes plus wall-clock
    latency. ``--rounds`` reports the median of measured rounds; ``--warmup`` runs
    discarded rounds first. Timing includes Python CLI process startup and imports,
    so the sequential call and pipeline numbers reflect real CLI overhead rather
    than only CDP round-trip time.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import socketserver
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from chrome_cdp import browser, mcp_native, server


def _build_dashboard_html(rows: int) -> str:
    items = "\n".join(
        f"""<div class="row-wrap"><div class="inner">
          <span class="id">#{1000 + i}</span>
          <span class="title">Deployment Pipeline Task {i}</span>
          <span class="status">running</span>
          <a href="/tasks/{1000 + i}">View</a>
          <button onclick="document.getElementById('msg').textContent='restarted #{1000 + i}'">
            Restart
          </button>
        </div></div>"""
        for i in range(rows)
    )
    return f"""<!doctype html>
<html>
<head><title>Ops Console</title></head>
<body>
  <nav>
    <a href="/">Home</a>
    <a href="/tasks">Tasks</a>
    <a href="/settings">Settings</a>
  </nav>
  <main>
    <h1>Operations Dashboard</h1>
    <form onsubmit="event.preventDefault();
      document.getElementById('msg').textContent='Filtered: '+document.getElementById('q').value;">
      <label for="q">Search tasks</label>
      <input id="q" type="text" placeholder="keyword" />
      <button type="submit">Filter</button>
    </form>
    <div id="msg" role="status">Ready</div>
    <section aria-label="Task list">{items}</section>
  </main>
</body>
</html>"""


def run_benchmark(rows: int = 30) -> dict[str, Any]:
    html = _build_dashboard_html(rows)
    raw_html = html.encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw_html)))
            self.end_headers()
            self.wfile.write(raw_html)

        def log_message(self, *_args: object) -> None:
            pass

    home = Path(tempfile.mkdtemp(prefix="chrome-cdp-bench-"))
    env = os.environ.copy()
    env["CHROME_CDP_HOME"] = str(home)

    def run_cli(*args: str) -> tuple[str, float]:
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "chrome_cdp.cli", *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=35,
        )
        return proc.stdout, (time.perf_counter() - t0) * 1000.0

    with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            _, cold_start_ms = run_cli("start", "--port", "0")
            status = json.loads(run_cli("status", "--json")[0])
            _, warm_open_ms = run_cli("open", url)

            with browser.BrowserPage.connect(
                status["port"], bind=status["bind"], instance_dir=home
            ) as page:
                raw_ax = page.client.send("Accessibility.getFullAXTree")
                raw_ax_nodes = len(raw_ax.get("nodes", []))
                raw_ax_chars = len(json.dumps(raw_ax))

                t0 = time.perf_counter()
                snap_full, snap_full_text = page.snap()
                snap_full_ms = (time.perf_counter() - t0) * 1000.0
                _, snap_inter_text = page.snap(interactive=True)

                q_ref = next(n.ref for n in snap_full.nodes if n.role == "textbox" and n.ref)
                btn_ref = next(
                    n.ref for n in snap_full.nodes if n.role == "button" and n.name == "Filter"
                )
                # Run fill right after `snap -i` to confirm filtered cache isolation.
                res_fill = page.fill("prod-api", ref=q_ref, diff=True)
                res_click = page.click(ref=btn_ref, diff=True)

            t0 = time.perf_counter()
            run_cli("open", url)
            run_cli("fill", "--selector", "#q", "v2", "--no-diff")
            run_cli("click", "--selector", "button[type=submit]", "--no-diff")
            message, _ = run_cli("text", "--selector", "#msg")
            seq_4_ms = (time.perf_counter() - t0) * 1000.0

            steps = json.dumps(
                [
                    {"open": url},
                    {"fill": {"selector": "#q", "value": "v2"}},
                    {"click": {"selector": "button[type=submit]"}},
                    {"text": {"selector": "#msg", "save": "msg"}},
                ]
            )
            pipeline, pipeline_4_ms = run_cli("run", steps)
            if "Filtered: v2" not in message or "Filtered: v2" not in pipeline:
                raise RuntimeError("The dashboard did not show the expected filter result.")

            # Measure scoped capture after both workflows to keep their cache state unchanged.
            with browser.BrowserPage.connect(
                status["port"], bind=status["bind"], instance_dir=home
            ) as page:
                t0 = time.perf_counter()
                scoped, _ = page.snap(selector="form")
                snap_form_ms = (time.perf_counter() - t0) * 1000.0
                if [node.role for node in scoped.nodes if node.ref] != ["textbox", "button"]:
                    raise RuntimeError("The scoped snapshot lost the dashboard form controls.")
                t0 = time.perf_counter()
                button, _ = page.snap(selector="button[type=submit]")
                snap_button_ms = (time.perf_counter() - t0) * 1000.0
                if [node.name for node in button.nodes if node.ref] != ["Filter"]:
                    raise RuntimeError("The scoped snapshot lost the Filter button.")

            native_tools = mcp_native.tool_definitions(slim=False)
            slim_tools = mcp_native.tool_definitions(slim=True)

            return {
                "browser": status.get("browser", ""),
                "rows": rows,
                "cold_start_ms": round(cold_start_ms, 1),
                "warm_open_ms": round(warm_open_ms, 1),
                "html_chars": len(html),
                "raw_ax_nodes": raw_ax_nodes,
                "raw_ax_json_chars": raw_ax_chars,
                "snap_full_ms": round(snap_full_ms, 1),
                "snap_form_ms": round(snap_form_ms, 1),
                "snap_button_ms": round(snap_button_ms, 1),
                "snap_full_chars": len(snap_full_text),
                "snap_interactive_chars": len(snap_inter_text),
                "fill_diff_chars": len(res_fill.diff),
                "click_diff_chars": len(res_click.diff),
                "seq_4_cli_ms": round(seq_4_ms, 1),
                "single_run_pipeline_ms": round(pipeline_4_ms, 1),
                "mcp_native_tools": len(native_tools),
                "mcp_native_schema_chars": len(json.dumps(native_tools)),
                "mcp_slim_tools": len(slim_tools),
                "mcp_slim_schema_chars": len(json.dumps(slim_tools)),
            }
        finally:
            subprocess.run(
                [sys.executable, "-m", "chrome_cdp.cli", "stop", "--all"],
                env=env,
                capture_output=True,
                check=False,
            )
            shutil.rmtree(home, ignore_errors=True)
            httpd.shutdown()
            thread.join(timeout=2.0)


def _aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    if len(results) == 1:
        return results[0]
    combined: dict[str, Any] = {}
    for key, value in results[0].items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            combined[key] = round(float(statistics.median([r[key] for r in results])), 1)
        else:
            combined[key] = value
    combined["rounds"] = len(results)
    return combined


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=30, help="dashboard row count (default: 30)")
    parser.add_argument(
        "--rounds", type=int, default=1, help="measured rounds; median is reported (default: 1)"
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help="discarded warmup rounds before measuring (default: 0)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")
    if args.warmup < 0:
        parser.error("--warmup cannot be negative")

    chrome_path = _preflight()
    if chrome_path is None:
        return 2

    for i in range(args.warmup):
        print(f"warmup {i + 1}/{args.warmup}", file=sys.stderr)
        run_benchmark(rows=args.rows)

    results: list[dict[str, Any]] = []
    for i in range(args.rounds):
        print(f"round {i + 1}/{args.rounds}", file=sys.stderr)
        results.append(run_benchmark(rows=args.rows))
    result = _aggregate(results)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    raw_ax = result["raw_ax_json_chars"]
    snap_full = result["snap_full_chars"]

    def _pct(val: int, base: int) -> str:
        return f"-{(1.0 - val / base) * 100:.1f}%" if base else "0.0%"

    print(f"Browser: {result['browser']} | Synthetic dashboard rows: {result['rows']}\n")
    print(f"{'Payload':<30} {'Chars':>10} {'vs raw AX':>10} {'vs full snap':>13}")
    print("-" * 66)
    print(f"{'CDP getFullAXTree JSON':<30} {raw_ax:>10,} {'baseline':>10} {'-':>13}")
    print(
        f"{'Raw HTML':<30} {result['html_chars']:>10,} "
        f"{_pct(result['html_chars'], raw_ax):>10} {'-':>13}"
    )
    print(
        f"{'snap (full compressed)':<30} {snap_full:>10,} "
        f"{_pct(snap_full, raw_ax):>10} {'baseline':>13}"
    )
    print(
        f"{'snap -i (interactive only)':<30} {result['snap_interactive_chars']:>10,} "
        f"{_pct(result['snap_interactive_chars'], raw_ax):>10} "
        f"{_pct(result['snap_interactive_chars'], snap_full):>13}"
    )
    print(
        f"{'fill diff (after snap -i)':<30} {result['fill_diff_chars']:>10,} "
        f"{_pct(result['fill_diff_chars'], raw_ax):>10} "
        f"{_pct(result['fill_diff_chars'], snap_full):>13}"
    )
    print(
        f"{'click diff (submit)':<30} {result['click_diff_chars']:>10,} "
        f"{_pct(result['click_diff_chars'], raw_ax):>10} "
        f"{_pct(result['click_diff_chars'], snap_full):>13}"
    )
    print()
    print(f"Cold start (--port 0):       {result['cold_start_ms']:.1f} ms")
    print(f"Warm open:                   {result['warm_open_ms']:.1f} ms")
    print(f"Full snapshot:               {result['snap_full_ms']:.1f} ms")
    print(f"Form snapshot:               {result['snap_form_ms']:.1f} ms")
    print(f"Button snapshot:             {result['snap_button_ms']:.1f} ms")
    print(f"4 sequential CLI calls:      {result['seq_4_cli_ms']:.1f} ms")
    print(f"Single `run` JSON pipeline:  {result['single_run_pipeline_ms']:.1f} ms")
    print(
        f"MCP schemas:                 --native {result['mcp_native_tools']} tools "
        f"({result['mcp_native_schema_chars']:,} chars) | "
        f"--slim {result['mcp_slim_tools']} tools ({result['mcp_slim_schema_chars']:,} chars)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
