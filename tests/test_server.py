"""Tests for server flag composition (pure, no browser needed)."""

from __future__ import annotations

from pathlib import Path

from chrome_cdp import server


def test_switches_use_equals_form():
    flags = server.compose_flags(
        chrome="chrome",
        port=9222,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
    )
    assert "--remote-debugging-port=9222" in flags
    assert "--remote-debugging-address=127.0.0.1" in flags
    assert "--user-data-dir=/tmp/p" in flags
    # No flag may be left as ``--switch value``: headless Chrome treats the
    # bare value as a second target and refuses to start.
    assert not any(
        item == "--remote-debugging-port" or item == "--user-data-dir" for item in flags
    )
    assert flags[-1] == "about:blank"


def test_headless_is_default_and_toggles():
    common = dict(chrome="chrome", port=1, bind="127.0.0.1", user_data_dir=Path("/tmp/p"))
    assert "--headless=new" in server.compose_flags(**common)
    assert "--headless=new" not in server.compose_flags(headless=False, **common)


def test_extra_args_come_before_the_target():
    flags = server.compose_flags(
        chrome="chrome",
        port=1,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
        extra_args=["--lang=en-US"],
    )
    assert flags[-1] == "about:blank"
    assert flags[-2] == "--lang=en-US"


def test_sandbox_stays_on():
    flags = server.compose_flags(
        chrome="chrome",
        port=1,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
    )
    assert "--no-sandbox" not in flags
