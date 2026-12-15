"""Unit tests for chrome_cdp.profile_auth (pending login and cookie merge)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

import pytest

from chrome_cdp import browser, cdp, profile_auth, session, storage_state

_SESSION_COOKIE = {
    "name": "JSESSIONID",
    "value": "secret-session",
    "domain": ".sso.example.com",
    "path": "/",
    "secure": True,
    "httpOnly": True,
    "sameSite": "Lax",
    "session": True,
    "expires": -1,
}
_PERSISTENT_COOKIE = {
    "name": "theme",
    "value": "dark",
    "domain": "app.example.com",
    "path": "/",
    "secure": True,
    "httpOnly": False,
    "sameSite": "Lax",
    "session": False,
    "expires": 4102444800.0,
}
_OLD_COOKIE = {
    "name": "theme",
    "value": "light",
    "domain": "app.example.com",
    "path": "/",
    "secure": True,
    "httpOnly": False,
    "sameSite": "Lax",
    "session": False,
    "expires": 4102444800.0,
}


class _DummyClient:
    def __enter__(self) -> _DummyClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_pending_login_roundtrip_notice_and_permissions(tmp_path: Path) -> None:
    pending = profile_auth.save_pending_login(
        tmp_path,
        url="https://app.example.com/",
        source_instance="work",
        cookies=[_SESSION_COOKIE, _PERSISTENT_COOKIE],
    )
    loaded = profile_auth.load_pending_login(tmp_path)
    assert loaded is not None
    assert loaded.url == "https://app.example.com/"
    assert loaded.source_instance == "work"
    assert loaded.cookies == pending.cookies

    notice = profile_auth.format_pending_login_notice(loaded)
    assert notice.startswith("! login-detected:")
    assert "2 cookie(s)" in notice
    assert "1 persistent, 1 session-only" in notice
    assert "sso.example.com" in notice and "app.example.com" in notice
    assert "chrome-cdp login --save --name work --yes" in notice
    assert "secret-session" not in notice
    assert "dark" not in notice
    assert profile_auth.summarize_storage([]).origins == 0

    with_storage = profile_auth.save_pending_login(
        tmp_path,
        url="https://app.example.com/",
        source_instance="work",
        cookies=[_SESSION_COOKIE],
        storage=[
            {
                "origin": "https://app.example.com",
                "local": {"token": "hidden-token"},
                "session": {"tab": "x"},
                "indexeddb": [
                    {
                        "name": "auth",
                        "version": 1,
                        "stores": [{"name": "tokens", "records": [{"key": "k", "value": "v"}]}],
                    }
                ],
            }
        ],
    )
    storage_summary = profile_auth.summarize_storage(with_storage.storage)
    assert storage_summary.origins == 1
    assert storage_summary.local_keys == 1
    assert storage_summary.session_keys == 1
    assert storage_summary.indexeddb_databases == 1
    assert storage_summary.indexeddb_records == 1
    storage_notice = profile_auth.format_pending_login_notice(with_storage)
    assert "1 origin(s)" in storage_notice and "1 IndexedDB DB(s)/1 record(s)" in storage_notice
    assert "hidden-token" not in storage_notice

    path = tmp_path / profile_auth.PENDING_LOGIN_FILE
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600

    profile_auth.clear_pending_login(tmp_path)
    assert profile_auth.load_pending_login(tmp_path) is None


def test_saved_session_cookie_store_updates_and_supersedes(tmp_path: Path) -> None:
    saved = profile_auth.update_saved_session_cookies(tmp_path, [_SESSION_COOKIE])
    assert saved == 1
    loaded = profile_auth.load_saved_session_cookies(tmp_path)
    assert [cookie["value"] for cookie in loaded] == ["secret-session"]

    updated = {**_SESSION_COOKIE, "value": "newer"}
    profile_auth.update_saved_session_cookies(tmp_path, [updated])
    loaded = profile_auth.load_saved_session_cookies(tmp_path)
    assert [cookie["value"] for cookie in loaded] == ["newer"]

    # A persistent cookie with the same identity supersedes the saved session copy.
    persistent_same_key = {
        **_PERSISTENT_COOKIE,
        "name": "JSESSIONID",
        "value": "persistent",
        "domain": ".sso.example.com",
    }
    profile_auth.update_saved_session_cookies(tmp_path, [persistent_same_key])
    assert profile_auth.load_saved_session_cookies(tmp_path) == []

    path = tmp_path / profile_auth.SESSION_COOKIES_FILE
    if sys.platform != "win32":
        profile_auth.update_saved_session_cookies(tmp_path, [_SESSION_COOKIE])
        assert path.stat().st_mode & 0o777 == 0o600


def test_merge_cookies_updates_target_and_persists_session_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[list[dict[str, Any]]] = []
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _DummyClient())

    def fake_get(_client: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [_OLD_COOKIE]

    def fake_set(_client: Any, cookies: list[dict[str, Any]], **_kwargs: Any) -> int:
        writes.append(list(cookies))
        return len(cookies)

    monkeypatch.setattr(session, "get_cookies", fake_get)
    monkeypatch.setattr(session, "set_cookies", fake_set)

    result = profile_auth.merge_cookies(
        9222,
        "127.0.0.1",
        [_PERSISTENT_COOKIE, _SESSION_COOKIE],
        session_store_dir=tmp_path,
    )
    assert result.added == 1
    assert result.overwritten == 1
    assert result.persistent == 1
    assert result.session_only == 1
    assert len(writes) == 1
    assert {cookie["name"] for cookie in writes[0]} == {"theme", "JSESSIONID"}
    saved = profile_auth.load_saved_session_cookies(tmp_path)
    assert [cookie["name"] for cookie in saved] == ["JSESSIONID"]


def test_merge_cookies_rolls_back_partial_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _DummyClient())
    monkeypatch.setattr(
        session,
        "get_cookies",
        lambda _client, **_kwargs: [{**_OLD_COOKIE, "name": "theme"}],
    )

    def fake_set(client: Any, cookies: list[dict[str, Any]], **kwargs: Any) -> int:
        calls.append((list(cookies), dict(kwargs)))
        if len(calls) == 1:
            return max(0, len(cookies) - 1)
        return len(cookies)

    monkeypatch.setattr(session, "set_cookies", fake_set)

    with pytest.raises(profile_auth.ProfileAuthError, match="failed to merge cookies"):
        profile_auth.merge_cookies(
            9222,
            "127.0.0.1",
            [_OLD_COOKIE, _SESSION_COOKIE],
            session_store_dir=tmp_path,
        )

    assert len(calls) == 3
    rollback_existing, rollback_kwargs = calls[1]
    assert rollback_existing == [_OLD_COOKIE]
    assert rollback_kwargs["browser_context_id"] is None
    rollback_new, _ = calls[2]
    assert len(rollback_new) == 1
    assert rollback_new[0]["name"] == "JSESSIONID"
    assert rollback_new[0]["expires"] == 1
    assert profile_auth.load_saved_session_cookies(tmp_path) == []


def test_merge_cookies_rolls_back_on_cdp_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _DummyClient())
    monkeypatch.setattr(session, "get_cookies", lambda _client, **_kwargs: [])

    def fake_set(client: Any, cookies: list[dict[str, Any]], **kwargs: Any) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise cdp.CDPCommandError("Storage.setCookies", -32000, "boom")
        return len(cookies)

    monkeypatch.setattr(session, "set_cookies", fake_set)

    with pytest.raises(profile_auth.ProfileAuthError, match="boom"):
        profile_auth.merge_cookies(
            9222,
            "127.0.0.1",
            [_PERSISTENT_COOKIE],
            session_store_dir=tmp_path,
        )

    assert calls == 2
    assert profile_auth.load_saved_session_cookies(tmp_path) == []


def test_reinject_saved_session_cookies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_auth.update_saved_session_cookies(tmp_path, [_SESSION_COOKIE])
    seen: list[tuple[list[dict[str, Any]], int, str]] = []

    def fake_reinject(
        cookies: list[dict[str, Any]],
        port: int,
        bind: str = "127.0.0.1",
        **_kwargs: Any,
    ) -> int:
        seen.append((cookies, port, bind))
        return len(cookies)

    monkeypatch.setattr(session, "reinject_session_cookies", fake_reinject)
    restored = profile_auth.reinject_saved_session_cookies(tmp_path, 9333, "::1")
    assert restored == 1
    assert seen == [([_SESSION_COOKIE], 9333, "::1")]

    # A missing store is a no-op and does not connect to the browser.
    assert profile_auth.reinject_saved_session_cookies(tmp_path / "missing", 9333) == 0


def test_merge_storage_restores_through_temporary_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class _Browser:
        def __enter__(self) -> _Browser:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def send(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            **_kw: Any,
        ) -> dict[str, Any]:
            calls.append((method, dict(params or {})))
            if method == "Target.createTarget":
                return {"targetId": "TMP1"}
            return {}

    class _PageClient:
        def __enter__(self) -> _PageClient:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def send(
            self, method: str, params: dict[str, Any] | None = None, **_kw: Any
        ) -> dict[str, Any]:
            calls.append((method, dict(params or {})))
            return {}

        def close(self) -> None:
            return None

    class _FakePage:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.client = _PageClient()

        def eval_js(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"href": "https://app.test/", "ready": "complete"}

        def restore_storage(self, entry: dict[str, Any]) -> dict[str, Any]:
            assert entry["origin"] == "https://app.test"
            return {
                "ok": True,
                "local_count": 1,
                "session_count": 1,
                "indexeddb": [{"name": "db", "records": 2}],
            }

    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _Browser())
    monkeypatch.setattr(
        cdp.CDPClient,
        "connect",
        classmethod(lambda cls, *_a, **_k: _PageClient()),
    )
    monkeypatch.setattr(browser, "BrowserPage", _FakePage)
    counts = storage_state.merge_storage(
        9222,
        "127.0.0.1",
        [
            {"origin": "about:blank", "local": {}},
            {"origin": "https://app.test", "local": {"a": "b"}, "session": {"s": "t"}},
        ],
    )
    assert counts == (1, 2, 1, 2)
    assert any(method == "Page.navigate" for method, _ in calls)
    assert any(method == "Target.closeTarget" for method, _ in calls)


def test_cookie_identity_includes_partition_key() -> None:
    plain = cast(dict[str, Any], {**_SESSION_COOKIE})
    partitioned = {**plain, "partitionKey": {"topLevelSite": "https://top.example"}}
    assert profile_auth.cookie_identity(plain) != profile_auth.cookie_identity(partitioned)
    assert profile_auth.summarize_cookies([plain]).domains == ("sso.example.com",)
