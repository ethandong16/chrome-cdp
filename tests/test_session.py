"""Unit tests for chrome_cdp.session (session-only cookie capture and restore)."""

from __future__ import annotations

from typing import Any, cast

import pytest

from chrome_cdp import cdp, session

_SESSION_COOKIE = {
    "name": "JSESSIONID",
    "value": "abc123",
    "domain": "sso.example.com",
    "path": "/",
    "secure": True,
    "httpOnly": True,
    "sameSite": "Lax",
    "session": True,
    "expires": -1,
    "size": 16,
}
_PERSISTENT_COOKIE = {
    "name": "theme",
    "value": "dark",
    "domain": "example.com",
    "path": "/",
    "secure": False,
    "httpOnly": False,
    "session": False,
    "expires": 4102444800.0,
}


class _CookieClient:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies = cookies
        self.get_payloads: list[dict[str, Any]] = []
        self.set_payloads: list[dict[str, Any]] = []

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        if method == "Storage.getCookies":
            self.get_payloads.append(params or {})
            return {"cookies": self.cookies}
        if method == "Storage.setCookies":
            self.set_payloads.append(params or {})
            return {}
        raise AssertionError(f"unexpected CDP call: {method}")

    def __enter__(self) -> _CookieClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_is_session_cookie_and_cookie_key() -> None:
    assert session.is_session_cookie(_SESSION_COOKIE) is True
    assert session.is_session_cookie({"name": "x", "expires": -1}) is True
    assert session.is_session_cookie(_PERSISTENT_COOKIE) is False
    assert session.is_session_cookie({"name": "x"}) is False
    assert session.cookie_key(_SESSION_COOKIE) == ("sso.example.com", "/", "JSESSIONID")


def test_session_cookies_filters_persistent_cookies() -> None:
    assert session.session_cookies([_SESSION_COOKIE, _PERSISTENT_COOKIE]) == [_SESSION_COOKIE]


def test_new_session_cookies_returns_added_and_changed_only() -> None:
    baseline = [
        {**_SESSION_COOKIE, "name": "OLD", "value": "1"},
        {**_PERSISTENT_COOKIE, "name": "theme", "value": "light"},
    ]
    current = [
        {**_SESSION_COOKIE, "name": "OLD", "value": "1"},
        {**_SESSION_COOKIE, "name": "NEW", "value": "2"},
        {**_SESSION_COOKIE, "name": "CHANGED", "value": "after"},
    ]
    baseline.append({**_SESSION_COOKIE, "name": "CHANGED", "value": "before"})
    changed = session.new_session_cookies(baseline, current)
    assert sorted(cookie["name"] for cookie in changed) == ["CHANGED", "NEW"]


def test_set_cookies_drops_read_only_fields_and_session_expiry() -> None:
    client = _CookieClient([])
    restored = session.set_cookies(cast(cdp.CDPClient, client), [_SESSION_COOKIE])
    assert restored == 1
    sent = client.set_payloads[0]["cookies"]
    assert sent == [
        {
            "name": "JSESSIONID",
            "value": "abc123",
            "domain": "sso.example.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "Lax",
        }
    ]
    assert "session" not in sent[0]
    assert "size" not in sent[0]
    assert "expires" not in sent[0]


def test_get_and_set_cookies_scope_to_browser_context_id() -> None:
    client = _CookieClient([_SESSION_COOKIE])
    typed_client = cast(cdp.CDPClient, client)
    assert session.get_cookies(typed_client, browser_context_id="CTX") == [_SESSION_COOKIE]
    assert client.get_payloads[0]["browserContextId"] == "CTX"
    assert (
        session.set_cookies(
            typed_client,
            [_SESSION_COOKIE],
            browser_context_id="CTX",
        )
        == 1
    )
    assert client.set_payloads[0]["browserContextId"] == "CTX"


def test_capture_browser_cookies_can_target_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _CookieClient([_SESSION_COOKIE, _PERSISTENT_COOKIE])
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)
    cookies = session.capture_browser_cookies(
        9222,
        browser_context_id="CTX",
        timeout=2.0,
    )
    assert cookies == [_SESSION_COOKIE, _PERSISTENT_COOKIE]
    assert client.get_payloads[0]["browserContextId"] == "CTX"


def test_capture_and_reinject_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _CookieClient([_SESSION_COOKIE, _PERSISTENT_COOKIE])
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)

    captured = session.capture_session_cookies(9222, "127.0.0.1")
    assert captured == [_SESSION_COOKIE]

    restored = session.reinject_session_cookies(captured, 9222, "127.0.0.1")
    assert restored == 1
    assert client.set_payloads[0]["cookies"][0]["name"] == "JSESSIONID"


def test_capture_reports_unreachable_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_a: Any, **_k: Any) -> Any:
        raise cdp.CDPConnectionClosed("peer closed")

    monkeypatch.setattr(session, "connect_browser", _boom)
    with pytest.raises(session.SessionCookieError, match="cannot read session cookies"):
        session.capture_session_cookies(9222)

    with pytest.raises(session.SessionCookieError, match="cannot restore session cookies"):
        session.reinject_session_cookies([_SESSION_COOKIE], 9222)


@pytest.mark.parametrize("error", [OSError("connection refused"), TimeoutError("race")])
def test_connection_oserror_wrapped_as_session_cookie_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def _boom(*_a: Any, **_k: Any) -> Any:
        raise error

    monkeypatch.setattr(session, "connect_browser", _boom)
    with pytest.raises(session.SessionCookieError, match="cannot read session cookies"):
        session.capture_session_cookies(9222)
    with pytest.raises(session.SessionCookieError, match="cannot restore session cookies"):
        session.reinject_session_cookies([_SESSION_COOKIE], 9222)


class _FallbackCookieClient:
    """Rejects batch writes but accepts individual cookies except those marked "bad"."""

    def __init__(self) -> None:
        self.batches: list[list[dict[str, Any]]] = []
        self.singles: list[dict[str, Any]] = []

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        assert method == "Storage.setCookies"
        cookies = list((params or {}).get("cookies") or [])
        if len(cookies) != 1:
            self.batches.append(cookies)
            raise cdp.CDPCommandError(method, -32602, "invalid batch")
        cookie = cookies[0]
        if cookie.get("value") == "bad":
            raise cdp.CDPCommandError(method, -32602, "invalid cookie")
        self.singles.append(cookie)
        return {}


def test_set_cookies_falls_back_to_individual_writes() -> None:
    client = _FallbackCookieClient()
    cookies = [
        {**_SESSION_COOKIE, "name": "GOOD1", "value": "1"},
        {**_SESSION_COOKIE, "name": "BROKEN", "value": "bad"},
        {**_SESSION_COOKIE, "name": "GOOD2", "value": "2"},
    ]
    restored = session.set_cookies(cast(cdp.CDPClient, client), cookies)
    assert restored == 2
    assert len(client.batches) == 1
    assert [cookie["name"] for cookie in client.singles] == ["GOOD1", "GOOD2"]


def test_set_cookies_batch_success_skips_fallback() -> None:
    client = _CookieClient([])
    assert session.set_cookies(cast(cdp.CDPClient, client), [_SESSION_COOKIE]) == 1
    assert len(client.set_payloads) == 1


def test_reinject_empty_list_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def _connect(*_a: Any, **_k: Any) -> Any:
        nonlocal called
        called = True
        return _CookieClient([])

    monkeypatch.setattr(session, "connect_browser", _connect)
    assert session.reinject_session_cookies([], 9222) == 0
    assert called is False
