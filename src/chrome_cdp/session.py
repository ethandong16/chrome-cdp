"""Session-only cookie capture and reinjection over CDP.

Chrome stores session-only cookies in memory and discards them when the browser
process exits. ``chrome-cdp login`` restarts Chrome headed to headless, so cookies
created during login would otherwise be lost. This module reads them through the
browser-level CDP endpoint and writes them back after the restart. Values are
kept in Python memory only and are never written to disk.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import attach, cdp, server, targets

# Storage.setCookies accepts CookieParam fields. ``session`` and ``size`` are
# read-only outputs of Storage.getCookies and must not be sent back.
_COOKIE_PARAM_KEYS = (
    "name",
    "value",
    "url",
    "domain",
    "path",
    "secure",
    "httpOnly",
    "sameSite",
    "expires",
    "priority",
    "sameParty",
    "sourceScheme",
    "sourcePort",
    "partitionKey",
)


class SessionCookieError(server.ServerError):
    """Raised when session-only cookies cannot be read or restored."""


def browser_ws_url(port: int, bind: str = "127.0.0.1", *, timeout: float = 2.0) -> str:
    """Return the browser-level WebSocket URL for a live CDP endpoint."""
    info = server.endpoint_alive(port, bind=bind, timeout=timeout)
    if not info:
        endpoint = server.format_http_url(server.probe_host(bind), port)
        raise SessionCookieError(f"no live CDP endpoint at {endpoint}")
    raw_ws = str(info.get("webSocketDebuggerUrl") or "")
    if not raw_ws:
        raise SessionCookieError("CDP endpoint did not report a webSocketDebuggerUrl")
    return targets.rewrite_ws_url(raw_ws, bind, port)


def connect_browser(
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 5.0,
    instance_dir: Path | None = None,
) -> cdp.CDPClient:
    """Connect to the browser-level CDP endpoint."""
    ws_state = attach.load_ws_only_state(instance_dir)
    if ws_state is not None:
        return attach.connect_browser_ws(
            ws_state.endpoint,
            instance_dir=instance_dir,
            timeout=timeout,
            allow_prompt=True,
        )
    return cdp.CDPClient.connect(browser_ws_url(port, bind, timeout=timeout), timeout=timeout)


def _context_params(browser_context_id: str | None) -> dict[str, Any]:
    return {"browserContextId": browser_context_id} if browser_context_id else {}


def get_cookies(
    client: cdp.CDPClient,
    *,
    timeout: float = 10.0,
    browser_context_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return cookies visible to the browser or a specific ``BrowserContext``."""
    params = _context_params(browser_context_id)
    raw = (
        client.send("Storage.getCookies", params, timeout=timeout)
        if params
        else client.send("Storage.getCookies", timeout=timeout)
    )
    cookies = raw.get("cookies")
    if not isinstance(cookies, list):
        return []
    return [item for item in cookies if isinstance(item, dict)]


def cookie_key(cookie: dict[str, Any]) -> tuple[str, str, str]:
    """Return the ``(domain, path, name)`` identity of a cookie."""
    return (
        str(cookie.get("domain", "")),
        str(cookie.get("path", "/")),
        str(cookie.get("name", "")),
    )


def is_session_cookie(cookie: dict[str, Any]) -> bool:
    """Return whether ``cookie`` is session-only (no persistent expiry)."""
    if cookie.get("session") is True:
        return True
    expires = cookie.get("expires")
    return isinstance(expires, (int, float)) and expires <= 0


def session_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter a cookie list down to session-only cookies."""
    return [cookie for cookie in cookies if is_session_cookie(cookie)]


def new_session_cookies(
    baseline: list[dict[str, Any]],
    current: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return session-only cookies added or changed since ``baseline``."""
    before = {cookie_key(cookie): str(cookie.get("value", "")) for cookie in baseline}
    changed: list[dict[str, Any]] = []
    for cookie in session_cookies(current):
        key = cookie_key(cookie)
        if before.get(key) != str(cookie.get("value", "")):
            changed.append(cookie)
    return changed


def cookie_params(cookie: dict[str, Any]) -> dict[str, Any]:
    """Return writable CookieParam fields for ``Storage.setCookies``."""
    params = {key: cookie[key] for key in _COOKIE_PARAM_KEYS if key in cookie}
    expires = params.get("expires")
    if isinstance(expires, (int, float)) and expires <= 0:
        params.pop("expires", None)
    return params


def set_cookies(
    client: cdp.CDPClient,
    cookies: list[dict[str, Any]],
    *,
    browser_context_id: str | None = None,
) -> int:
    """Restore ``cookies`` in the connected browser; returns the restored count."""
    params_list = [
        cookie_params(cookie) for cookie in cookies if cookie.get("name") and cookie.get("domain")
    ]
    if not params_list:
        return 0
    ctx = _context_params(browser_context_id)

    def _payload(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {"cookies": items, **ctx}

    try:
        client.send("Storage.setCookies", _payload(params_list), timeout=10.0)
        return len(params_list)
    except cdp.CDPError:
        # A single malformed cookie rejects the whole batch, so retry one by one.
        restored = 0
        for params in params_list:
            try:
                client.send("Storage.setCookies", _payload([params]), timeout=10.0)
            except cdp.CDPError:
                continue
            restored += 1
        return restored


def capture_browser_cookies(
    port: int,
    bind: str = "127.0.0.1",
    *,
    browser_context_id: str | None = None,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Connect, read, and return all cookies from a browser or a specific context."""
    try:
        with connect_browser(port, bind, timeout=min(timeout, 5.0)) as client:
            return get_cookies(
                client,
                timeout=timeout,
                browser_context_id=browser_context_id,
            )
    except (cdp.CDPError, SessionCookieError, OSError, TimeoutError) as exc:
        raise SessionCookieError(f"cannot read cookies: {exc}") from exc


def capture_session_cookies(
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Connect, read, and return session-only cookies from a live browser."""
    try:
        with connect_browser(port, bind, timeout=min(timeout, 5.0)) as client:
            return session_cookies(get_cookies(client, timeout=timeout))
    except (cdp.CDPError, OSError, TimeoutError) as exc:
        raise SessionCookieError(f"cannot read session cookies: {exc}") from exc


def reinject_session_cookies(
    cookies: list[dict[str, Any]],
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 10.0,
) -> int:
    """Restore session-only cookies into a freshly started browser."""
    if not cookies:
        return 0
    try:
        with connect_browser(port, bind, timeout=min(timeout, 5.0)) as client:
            return set_cookies(client, cookies)
    except (cdp.CDPError, OSError, TimeoutError) as exc:
        raise SessionCookieError(f"cannot restore session cookies: {exc}") from exc
