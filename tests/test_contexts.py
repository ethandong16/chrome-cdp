"""Unit tests for chrome_cdp.contexts (isolated CDP BrowserContext lifecycle)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from chrome_cdp import cdp, contexts, server, session


class _FakeBrowserClient:
    def __init__(self, handler: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        del timeout
        payload = dict(params or {})
        self.calls.append((method, payload))
        return self._handler(method, payload)

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> _FakeBrowserClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def test_list_browser_contexts_excludes_default() -> None:
    def handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Target.getBrowserContexts"
        return {
            "browserContextIds": ["ISO1", "DEFAULT", "", "ISO2"],
            "defaultBrowserContextId": "DEFAULT",
        }

    client: Any = _FakeBrowserClient(handler)
    isolated, default_id = contexts.list_browser_contexts(client)
    assert isolated == ["ISO1", "ISO2"]
    assert default_id == "DEFAULT"


def test_annotate_targets_marks_only_isolated_tabs(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.getBrowserContexts":
            return {"browserContextIds": ["CTX1"], "defaultBrowserContextId": "DEF"}
        if method == "Target.getTargets":
            return {
                "targetInfos": [
                    {"targetId": "T_DEF", "type": "page", "browserContextId": "DEF"},
                    {"targetId": "T_ISO", "type": "page", "browserContextId": "CTX1"},
                ]
            }
        raise AssertionError(method)

    client = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)

    raw = [
        {"id": "T_DEF", "url": "https://a.test", "title": "A"},
        {"id": "T_ISO", "url": "https://b.test", "title": "B"},
    ]
    out = contexts.annotate_targets(raw, 9222)
    assert out[0] == {"id": "T_DEF", "url": "https://a.test", "title": "A"}
    assert out[1]["isolated"] is True
    assert out[1]["browserContextId"] == "CTX1"
    # Input list is not mutated in place.
    assert "isolated" not in raw[1]


def test_annotate_targets_fast_path_and_unreachable_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert contexts.annotate_targets([], 9222) == []

    # Fast path: no isolated contexts -> does not invoke Target.getTargets.
    client = _FakeBrowserClient(lambda _m, _p: {"browserContextIds": []})
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)
    items = [{"id": "T1", "url": "https://a.test"}]
    assert contexts.annotate_targets(items, 9222) == items
    assert [m for m, _ in client.calls] == ["Target.getBrowserContexts"]

    # Unreachable browser WS -> preserves existing fields on shallow copies.
    def _fail(*_a: Any, **_k: Any) -> Any:
        raise session.SessionCookieError("no live CDP endpoint")

    monkeypatch.setattr(session, "connect_browser", _fail)
    pre_marked = [{"id": "T2", "url": "https://iso.test", "isolated": True}]
    assert contexts.annotate_targets(pre_marked, 9222) == pre_marked


def test_create_isolated_target_merges_descriptor_and_ipv6_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.createBrowserContext":
            assert params == {"disposeOnDetach": False}
            return {"browserContextId": "CTX_PERSIST"}
        if method == "Target.createTarget":
            assert params == {"url": "https://example.test", "browserContextId": "CTX_PERSIST"}
            return {"targetId": "T_NEW"}
        raise AssertionError(method)

    client = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)
    monkeypatch.setattr(
        server,
        "list_targets",
        lambda _port, bind="127.0.0.1", timeout=2.0: [
            {
                "id": "T_NEW",
                "type": "page",
                "url": "https://example.test",
                "title": "Example",
                "webSocketDebuggerUrl": "ws://0.0.0.0:9222/devtools/page/T_NEW",
            }
        ],
    )

    desc = contexts.create_isolated_target(9222, "https://example.test")
    assert desc["id"] == "T_NEW"
    assert desc["browserContextId"] == "CTX_PERSIST"
    assert desc["isolated"] is True
    assert desc["webSocketDebuggerUrl"] == "ws://127.0.0.1:9222/devtools/page/T_NEW"

    # Fallback WS URL on IPv6 when list_targets fails.
    def _list_fail(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise server.ServerError("list failed")

    monkeypatch.setattr(server, "list_targets", _list_fail)
    desc_v6 = contexts.create_isolated_target(9333, "https://example.test", bind="::1")
    assert desc_v6["webSocketDebuggerUrl"] == "ws://[::1]:9333/devtools/page/T_NEW"


def test_create_isolated_target_disposes_context_on_create_target_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.createBrowserContext":
            return {"browserContextId": "CTX_LEAK"}
        if method == "Target.createTarget":
            raise cdp.CDPError("boom")
        if method == "Target.disposeBrowserContext":
            return {}
        raise AssertionError(method)

    client = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)

    with pytest.raises(contexts.ContextError, match="failed to create isolated tab"):
        contexts.create_isolated_target(9222, "https://example.test")

    assert ("Target.disposeBrowserContext", {"browserContextId": "CTX_LEAK"}) in client.calls


def test_dispose_empty_contexts_ignores_non_pages_and_respects_closed_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.getBrowserContexts":
            return {
                "browserContextIds": ["CTX_EMPTY", "CTX_CLOSING", "CTX_STILL_OPEN"],
                "defaultBrowserContextId": "DEF",
            }
        if method == "Target.getTargets":
            return {
                "targetInfos": [
                    # Non-page targets in CTX_EMPTY must not keep it alive.
                    {"targetId": "SW1", "type": "service_worker", "browserContextId": "CTX_EMPTY"},
                    {"targetId": "UI1", "type": "browser_ui", "browserContextId": "CTX_EMPTY"},
                    {
                        "targetId": "DT1",
                        "type": "page",
                        "url": "devtools://devtools/bundled/inspector.html",
                        "browserContextId": "CTX_EMPTY",
                    },
                    # Page currently being closed asynchronously by Chrome.
                    {
                        "targetId": "T_CLOSING",
                        "type": "page",
                        "url": "https://a.test",
                        "browserContextId": "CTX_CLOSING",
                    },
                    # Context that still has another open page must stay alive.
                    {
                        "targetId": "T_CLOSED_1",
                        "type": "page",
                        "url": "https://b.test",
                        "browserContextId": "CTX_STILL_OPEN",
                    },
                    {
                        "targetId": "T_ALIVE_2",
                        "type": "page",
                        "url": "https://b.test/popup",
                        "browserContextId": "CTX_STILL_OPEN",
                    },
                ]
            }
        if method == "Target.disposeBrowserContext":
            return {}
        raise AssertionError((method, params))

    client = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)

    # Scoped to candidate_ids: only CTX_CLOSING (not CTX_EMPTY) is disposed.
    disposed_scoped = contexts.dispose_empty_contexts(
        9222,
        candidate_ids={"CTX_CLOSING", "CTX_STILL_OPEN"},
        closed_target_ids={"T_CLOSING", "T_CLOSED_1"},
    )
    assert disposed_scoped == ["CTX_CLOSING"]

    # Unscoped (candidate_ids=None): disposes both CTX_EMPTY and CTX_CLOSING.
    disposed_all = contexts.dispose_empty_contexts(
        9222,
        candidate_ids=None,
        closed_target_ids={"T_CLOSING", "T_CLOSED_1"},
    )
    assert disposed_all == ["CTX_EMPTY", "CTX_CLOSING"]


def test_ephemeral_target_disposes_on_normal_exit_and_propagates_caller_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.createBrowserContext":
            assert params == {"disposeOnDetach": True}
            return {"browserContextId": "CTX_EPH"}
        if method == "Target.createTarget":
            return {"targetId": "T_EPH"}
        if method == "Target.disposeBrowserContext":
            return {}
        raise AssertionError(method)

    client = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client)
    monkeypatch.setattr(server, "list_targets", lambda *_a, **_k: [])

    with contexts.ephemeral_target(9222) as target:
        assert target["id"] == "T_EPH"
        assert target["browserContextId"] == "CTX_EPH"
        assert target["isolated"] is True
        assert not client.closed

    assert client.closed
    assert ("Target.disposeBrowserContext", {"browserContextId": "CTX_EPH"}) in client.calls

    # Caller exception must propagate as-is (not wrapped in ContextError) and still dispose.
    client2 = _FakeBrowserClient(handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: client2)
    with pytest.raises(RuntimeError, match="caller boom"), contexts.ephemeral_target(9222):
        raise RuntimeError("caller boom")
    assert client2.closed
    assert ("Target.disposeBrowserContext", {"browserContextId": "CTX_EPH"}) in client2.calls


def test_dispose_browser_context_and_empty_isolated_contexts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Empty context ID is a no-op without connecting.
    monkeypatch.setattr(
        session,
        "connect_browser",
        lambda *_a, **_k: pytest.fail("should not connect for empty context id"),
    )
    contexts.dispose_browser_context(9222, "")

    # Happy path and error wrapping for dispose_browser_context.
    disposed: list[str] = []

    def ok_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Target.disposeBrowserContext"
        disposed.append(str(params["browserContextId"]))
        return {}

    monkeypatch.setattr(
        session, "connect_browser", lambda *_a, **_k: _FakeBrowserClient(ok_handler)
    )
    contexts.dispose_browser_context(9222, "CTX_OK")
    assert disposed == ["CTX_OK"]

    def err_handler(_method: str, _params: dict[str, Any]) -> dict[str, Any]:
        raise cdp.CDPError("context gone")

    monkeypatch.setattr(
        session, "connect_browser", lambda *_a, **_k: _FakeBrowserClient(err_handler)
    )
    with pytest.raises(contexts.ContextError, match="failed to dispose isolated context"):
        contexts.dispose_browser_context(9222, "CTX_ERR")

    # empty_isolated_contexts falls back to [] when browser WS is unreachable.
    def conn_fail(*_a: Any, **_k: Any) -> Any:
        raise session.SessionCookieError("offline")

    monkeypatch.setattr(session, "connect_browser", conn_fail)
    assert contexts.empty_isolated_contexts(9222) == []

    # ephemeral_target wraps connection and createTarget errors in ContextError.
    with (
        pytest.raises(contexts.ContextError, match="cannot connect to browser"),
        contexts.ephemeral_target(9222),
    ):
        pass

    def bad_target_handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        if method == "Target.createBrowserContext":
            return {"browserContextId": "CTX_BAD"}
        if method == "Target.createTarget":
            return {"targetId": ""}
        if method == "Target.disposeBrowserContext":
            return {}
        raise AssertionError(method)

    bad_client = _FakeBrowserClient(bad_target_handler)
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: bad_client)
    with (
        pytest.raises(contexts.ContextError, match="returned no targetId"),
        contexts.ephemeral_target(9222),
    ):
        pass
    assert bad_client.closed
    assert ("Target.disposeBrowserContext", {"browserContextId": "CTX_BAD"}) in bad_client.calls
