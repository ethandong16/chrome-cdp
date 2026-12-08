#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright"]
# ///
"""Smoke test: connect Playwright over CDP and read a page's title.

Usage: uv run scripts/smoke_test.py [--url URL] [--endpoint URL] [--out PATH]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://example.com", help="page to open")
    parser.add_argument(
        "--endpoint",
        default="http://127.0.0.1:9222",
        help="CDP HTTP endpoint (default: http://127.0.0.1:9222)",
    )
    parser.add_argument("--out", default="/tmp/chrome-cdp-smoke.png", help="screenshot output path")
    args = parser.parse_args()

    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(args.endpoint)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(args.url)
            print(f"connected to {browser.browser_type.name} {browser.version}")
            print(f"title: {page.title()}")
            print(f"url:   {page.url}")
            page.screenshot(path=str(out_path))
            print(f"screenshot: {out_path}")
    except PlaywrightError as exc:
        print(
            f"error: could not drive Chrome at {args.endpoint}: {exc}\n"
            "Check that Chrome is running and the CDP endpoint is reachable, for example "
            "`chrome-cdp start` then `chrome-cdp status`.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
