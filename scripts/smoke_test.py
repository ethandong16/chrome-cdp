#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright"]
# ///
"""Smoke test: connect Playwright over CDP and read a page's title.

Usage: uv run scripts/smoke_test.py [cdp-endpoint]
"""

from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

endpoint = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:9222"

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp(endpoint)
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()
    page.goto("https://example.com")
    print(f"connected to {browser.browser_type.name} {browser.version}")
    print(f"title: {page.title()}")
    print(f"url:   {page.url}")
    page.screenshot(path="/tmp/chrome-cdp-smoke.png")
    print("screenshot: /tmp/chrome-cdp-smoke.png")
