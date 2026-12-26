"""Tests for Chrome 144+/162+ browser-WebSocket attach, token caching, wss, and MCP reuse."""

from __future__ import annotations

from pathlib import Path

import pytest

from chrome_cdp import attach, targets
from chrome_cdp.cli import common


def test_auth_token_never_saved_for_remote_query_or_wss_and_urls_redact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for disallowed in (
        "wss://cdp.example.test/devtools/browser",
        "ws://192.168.1.20:9222/devtools/browser",
        "ws://127.0.0.1:9222/devtools/browser?token=inline",
        "ws://127.0.0.1:9222/devtools/page/PAGE1",
        "ws://app.localhost:9222/devtools/browser",
        "ws://localhost:9222/devtools/browser",
    ):
        attach.save_auth_token(tmp_path, disallowed, "secret-tok")
        assert attach.load_auth_token(tmp_path, disallowed) is None
    assert not (tmp_path / attach.AUTH_TOKEN_FILE).exists()
    local = "ws://127.0.0.1:9222/devtools/browser"
    attach.save_auth_token(tmp_path, local, "valid")
    assert attach.load_auth_token(tmp_path, local.replace("9222", "9223")) is None
    assert attach.load_auth_token(tmp_path, local.replace("127.0.0.1", "localhost")) is None
    assert attach.load_auth_token(tmp_path, local) == "valid"

    raw_wss = "wss://user:secret@cdp.example.test:8443/devtools/browser?apiKey=topsecret"
    redacted = attach.redact_url(raw_wss)
    assert "secret" not in redacted and "topsecret" not in redacted
    assert redacted == "wss://***@cdp.example.test:8443/devtools/browser?<redacted>"

    common.warn_if_remote_attach(raw_wss)
    err = capsys.readouterr().err
    assert "not a loopback address" in err
    assert "topsecret" not in err and "user:secret" not in err


def test_pick_default_target_prefers_web_pages_over_extension_targets() -> None:
    items = [
        {"id": "1", "type": "page", "url": "chrome-extension://abc/bg.html", "title": "Ext"},
        {"id": "2", "type": "page", "url": "chrome://settings/", "title": "Settings"},
        {"id": "3", "type": "page", "url": "https://example.com/", "title": "Example"},
    ]
    assert targets.pick_default_target(items)["id"] == "3"

    no_web = [
        {"id": "1", "type": "page", "url": "chrome-extension://abc/bg.html", "title": "Ext"},
        {"id": "2", "type": "page", "url": "about:blank", "title": ""},
    ]
    assert targets.pick_default_target(no_web)["id"] == "2"
