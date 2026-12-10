"""Unit tests for chrome_cdp.mock (Fetch interception and response mocking)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import browser, cdp, mock


class _FakeFetchCDP:
    def __init__(self, paused_events: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.nowait_calls: list[tuple[str, dict[str, Any]]] = []
        self._listeners: dict[str, list[Any]] = {}
        self._paused_events = list(paused_events or [])
        self._next_id = 1

    def on(self, method: str, callback: Any) -> None:
        self._listeners.setdefault(method, []).append(callback)

    def send(self, method: str, params: dict[str, Any] | None = None, **_kw: Any) -> dict[str, Any]:
        self.calls.append((method, params or {}))
        return {}

    def send_nowait(self, method: str, params: dict[str, Any] | None = None, **_kw: Any) -> int:
        self.nowait_calls.append((method, params or {}))
        msg_id = self._next_id
        self._next_id += 1
        return msg_id

    def emit(self, event: dict[str, Any]) -> None:
        method = str(event.get("method", ""))
        for cb in list(self._listeners.get(method, ())):
            cb(event)

    def poll_events(self, timeout: float = 0.0) -> list[dict[str, Any]]:
        out = list(self._paused_events)
        self._paused_events.clear()
        for ev in out:
            self.emit(ev)
        return out

    def drain_events(self, method: str | None = None) -> list[dict[str, Any]]:
        return []

    def close(self) -> None:
        pass


def test_parse_mock_rules_supports_array_and_map_formats() -> None:
    arr_rules = mock.parse_mock_rules(
        [
            {
                "url": "https://api.example.com/v1/*?q=?",
                "method": "post",
                "resource_type": "fetch",
                "status": 201,
                "headers": {"X-Mock": "yes"},
                "body_json": {"created": True},
            },
            {
                "url": r"regex:^https://cdn\.example\.com/.*\.js$",
                "phase": "response",
                "headers": {"Cache-Control": "no-store"},
            },
            {
                "url": "*://tracker.example.com/*",
                "phase": "fail",
                "error_reason": "blockedbyclient",
            },
        ]
    )
    assert len(arr_rules) == 3
    assert arr_rules[0].method == "POST"
    assert arr_rules[0].resource_type == "Fetch"
    assert arr_rules[0].default_content_type == "application/json; charset=utf-8"
    assert arr_rules[1].is_regex is True
    assert arr_rules[1].cdp_stage == "Response"
    assert arr_rules[2].error_reason == "BlockedByClient"

    map_rules = mock.parse_mock_rules(
        {
            "https://example.com/data.bin": {
                "body_base64": base64.b64encode(b"\x00\x01\x02").decode("ascii"),
            }
        }
    )
    assert len(map_rules) == 1
    assert map_rules[0].url == "https://example.com/data.bin"
    assert map_rules[0].body_bytes == b"\x00\x01\x02"


@pytest.mark.parametrize(
    ("raw", "pattern"),
    [
        ("not-a-collection", "JSON array"),
        ([{"url": "https://x.test", "bogus": 1}], "unknown rule option"),
        ([{"status": 200}], "'url' must be a non-empty"),
        ([{"url": "https://x.test", "phase": "bogus"}], "invalid phase"),
        ([{"url": "https://x.test", "resource_type": "bogus"}], "unknown resource_type"),
        ([{"url": "https://x.test", "body": "a", "body_json": {}}], "at most one of"),
        ([{"url": "https://x.test", "body_base64": "!!!"}], "invalid 'body_base64'"),
        ([{"url": "https://x.test", "status": True}], "'status' must be an integer"),
        ([{"url": "https://x.test", "status": 99}], "out of range"),
        ([{"url": "https://x.test", "phase": "fail", "status": 500}], "cannot be combined"),
        ([{"url": "https://x.test", "error_reason": "Failed"}], "only valid when phase is 'fail'"),
        ([{"url": "https://x.test", "error_reason": "Nope", "phase": "fail"}], "error_reason"),
        ([{"url": "regex:[unclosed"}], "invalid URL regex"),
        ([{"url": "regex:"}], "empty regex"),
        (
            [{"url": "https://x.test", "phase": "response", "request_headers": {"A": "1"}}],
            "only valid when phase is 'request'",
        ),
        (
            [{"url": "https://x.test", "request_headers": {"A": "1"}, "body": "x"}],
            "cannot be combined with mocked response",
        ),
        ({"https://a.test": {"url": "https://b.test"}}, "does not match map key"),
    ],
)
def test_parse_mock_rules_rejects_invalid_specs(raw: Any, pattern: str) -> None:
    with pytest.raises(mock.MockError, match=pattern):
        mock.parse_mock_rules(raw)


def test_load_mock_rules_reads_file_and_reports_errors(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(mock.MockError, match="mock rules file not found"):
        mock.load_mock_rules(missing)

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(mock.MockError, match="invalid JSON"):
        mock.load_mock_rules(bad)

    good = tmp_path / "rules.json"
    good.write_text(json.dumps({"https://example.test/api": {"body": "ok"}}), encoding="utf-8")
    loaded = mock.load_mock_rules(good)
    assert len(loaded) == 1
    assert loaded[0].body_bytes == b"ok"


def test_fetch_patterns_and_glob_matching_escape_brackets() -> None:
    rules = mock.parse_mock_rules(
        [
            {
                "url": "https://example.com/items[0]?id=*",
                "phase": "request",
                "resource_type": "xhr",
            },
            {
                "url": "https://example.com/items[0]?id=*",
                "phase": "request",
                "resource_type": "xhr",
            },
            {"url": "regex:^https://example\\.com/v[12]/.*$", "phase": "response"},
        ]
    )
    assert mock.fetch_patterns(rules) == [
        {
            "urlPattern": "https://example.com/items[0]?id=*",
            "requestStage": "Request",
            "resourceType": "XHR",
        },
        {"urlPattern": "*", "requestStage": "Response"},
    ]
    assert rules[0].matches(
        url="https://example.com/items[0]1id=abc/def",
        method="GET",
        resource_type="XHR",
        stage="Request",
    )
    assert not rules[0].matches(
        url="https://example.com/items0?id=abc",
        method="GET",
        resource_type="XHR",
        stage="Request",
    )
    assert rules[2].matches(
        url="https://example.com/v2/users",
        method="GET",
        resource_type="Fetch",
        stage="Response",
    )


def test_fetch_interceptor_covers_request_response_fail_and_passthrough() -> None:
    rules = mock.parse_mock_rules(
        [
            {
                "url": "https://api.example.com/mock",
                "method": "GET",
                "status": 201,
                "headers": {"X-Custom": "1"},
                "body_json": {"mocked": True},
            },
            {
                "url": "https://api.example.com/rewrite-req",
                "request_headers": {"Authorization": "Bearer new", "X-Added": "yes"},
                "override_method": "POST",
                "override_url": "https://api.example.com/v2/rewrite-req",
            },
            {
                "url": "https://api.example.com/headers-only",
                "phase": "response",
                "status": 202,
                "headers": {"X-Resp": "patched"},
            },
            {
                "url": "https://api.example.com/replace-body",
                "phase": "response",
                "headers": {"X-Replaced": "yes"},
                "body": "new-body",
            },
            {
                "url": "https://api.example.com/down",
                "phase": "fail",
                "error_reason": "TimedOut",
            },
        ]
    )
    client = _FakeFetchCDP()
    interceptor = mock.FetchInterceptor(client, rules)

    # 1. Request fulfill
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-1",
                "request": {"url": "https://api.example.com/mock", "method": "GET"},
                "resourceType": "Fetch",
            },
        }
    )
    # 2. Request modify + continue
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-2",
                "request": {
                    "url": "https://api.example.com/rewrite-req",
                    "method": "GET",
                    "headers": {"authorization": "Bearer old", "Accept": "*/*"},
                },
                "resourceType": "XHR",
            },
        }
    )
    # 3. Response modify headers/status only -> continueResponse
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-3",
                "request": {"url": "https://api.example.com/headers-only", "method": "GET"},
                "resourceType": "Fetch",
                "responseStatusCode": 200,
                "responseHeaders": [
                    {"name": "Content-Type", "value": "text/plain"},
                    {"name": "x-resp", "value": "orig"},
                ],
            },
        }
    )
    # 4. Response replace body -> fulfillRequest preserving code and stripping encoding/length
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-4",
                "request": {"url": "https://api.example.com/replace-body", "method": "GET"},
                "resourceType": "Document",
                "responseStatusCode": 206,
                "responseHeaders": [
                    {"name": "Content-Type", "value": "text/html"},
                    {"name": "Content-Encoding", "value": "gzip"},
                    {"name": "Content-Length", "value": "999"},
                ],
            },
        }
    )
    # 5. Failure phase -> failRequest
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-5",
                "request": {"url": "https://api.example.com/down", "method": "GET"},
                "resourceType": "Fetch",
            },
        }
    )
    # 6 & 7. Unmatched request and response -> passthrough
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-6",
                "request": {"url": "https://api.example.com/other", "method": "GET"},
                "resourceType": "Fetch",
            },
        }
    )
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-7",
                "request": {"url": "https://api.example.com/other", "method": "GET"},
                "resourceType": "Fetch",
                "responseStatusCode": 200,
            },
        }
    )

    assert len(client.nowait_calls) == 7
    m1, p1 = client.nowait_calls[0]
    assert m1 == "Fetch.fulfillRequest"
    assert p1["responseCode"] == 201
    assert json.loads(base64.b64decode(p1["body"]).decode("utf-8")) == {"mocked": True}
    assert {h["name"].lower(): h["value"] for h in p1["responseHeaders"]} == {
        "x-custom": "1",
        "content-type": "application/json; charset=utf-8",
    }

    m2, p2 = client.nowait_calls[1]
    assert m2 == "Fetch.continueRequest"
    assert p2["url"] == "https://api.example.com/v2/rewrite-req"
    assert p2["method"] == "POST"
    assert {h["name"].lower(): h["value"] for h in p2["headers"]} == {
        "accept": "*/*",
        "authorization": "Bearer new",
        "x-added": "yes",
    }

    m3, p3 = client.nowait_calls[2]
    assert m3 == "Fetch.continueResponse"
    assert p3["responseCode"] == 202
    assert {h["name"].lower(): h["value"] for h in p3["responseHeaders"]} == {
        "content-type": "text/plain",
        "x-resp": "patched",
    }

    m4, p4 = client.nowait_calls[3]
    assert m4 == "Fetch.fulfillRequest"
    assert p4["responseCode"] == 206
    assert base64.b64decode(p4["body"]) == b"new-body"
    h4 = {h["name"].lower(): h["value"] for h in p4["responseHeaders"]}
    assert h4 == {"content-type": "text/html", "x-replaced": "yes"}

    assert client.nowait_calls[4] == (
        "Fetch.failRequest",
        {"requestId": "req-5", "errorReason": "TimedOut"},
    )
    assert client.nowait_calls[5] == ("Fetch.continueRequest", {"requestId": "req-6"})
    assert client.nowait_calls[6] == ("Fetch.continueResponse", {"requestId": "req-7"})
    assert interceptor.stats.to_dict() == {
        "rules": 5,
        "matched": 5,
        "fulfilled": 2,
        "continued_request": 1,
        "continued_response": 1,
        "failed": 1,
        "passthrough": 2,
    }


def test_fetch_interceptor_ignores_socket_close_during_send() -> None:
    rules = mock.parse_mock_rules([{"url": "https://api.example.com/*", "body": "ok"}])
    client = _FakeFetchCDP()

    def closed_send_nowait(*_args: Any, **_kw: Any) -> int:
        raise cdp.CDPConnectionClosed("closed")

    client.send_nowait = closed_send_nowait  # type: ignore[method-assign]
    interceptor = mock.FetchInterceptor(client, rules)
    interceptor.handle_paused(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-closed",
                "request": {"url": "https://api.example.com/x", "method": "GET"},
            },
        }
    )


def test_browser_page_mock_requests_enables_polls_and_cleans_up(tmp_path: Path) -> None:
    paused = [
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "req-wait",
                "request": {"url": "https://api.example.com/item", "method": "GET"},
                "resourceType": "Fetch",
            },
        }
    ]
    client: Any = _FakeFetchCDP(paused_events=paused)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    rules = mock.parse_mock_rules([{"url": "https://api.example.com/*", "body_json": {"ok": 1}}])

    with pytest.raises(RuntimeError, match="boom"), page.mock_requests(rules) as stats:
        page.wait(ms=10)
        assert stats.fulfilled == 1
        raise RuntimeError("boom")

    assert client.calls[0][0] == "Fetch.enable"
    assert client.calls[-1][0] == "Fetch.disable"
    assert client._listeners.get("Fetch.requestPaused", []) == []
    assert page._fetch_interception_active is False

    # Empty rules are a clean no-op.
    client.calls.clear()
    with page.mock_requests([]) as empty_stats:
        assert empty_stats.rules == 0
    assert client.calls == []
