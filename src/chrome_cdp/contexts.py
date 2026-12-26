"""Isolated CDP BrowserContext lifecycle helpers.

Keeps a single persistent default profile for authenticated sessions while letting
isolated tasks run in disposable CDP ``BrowserContext`` instances with separate
cookies, storage, and caches.
"""

from __future__ import annotations

import contextlib
import os
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import attach, cdp, server, session, targets


class ContextError(server.ServerError):
    """Raised when an isolated BrowserContext cannot be created or disposed."""


def _debug(msg: str) -> None:
    if os.environ.get("CHROME_CDP_DEBUG"):
        print(f"[chrome-cdp debug] {msg}", file=sys.stderr)


def _page_ws_url(port: int, target_id: str, bind: str = "127.0.0.1") -> str:
    host = server.probe_host(bind)
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return f"ws://{netloc}/devtools/page/{urllib.parse.quote(target_id, safe='')}"


def _build_target_descriptor(
    port: int,
    target_id: str,
    target_url: str,
    context_id: str,
    *,
    bind: str = "127.0.0.1",
    ws_only: bool = False,
) -> dict[str, Any]:
    descriptor: dict[str, Any] = {}
    if not ws_only:
        try:
            for item in server.list_targets(port, bind=bind, timeout=2.0):
                if str(item.get("id", "")) == target_id:
                    descriptor = dict(item)
                    break
        except server.ServerError as exc:
            _debug(f"list_targets lookup after createTarget fell back to direct WS URL: {exc}")

    descriptor["id"] = target_id
    descriptor.setdefault("type", "page")
    if not descriptor.get("url"):
        descriptor["url"] = target_url
    descriptor.setdefault("title", "")
    if not ws_only:
        raw_ws = str(descriptor.get("webSocketDebuggerUrl") or "")
        descriptor["webSocketDebuggerUrl"] = (
            targets.rewrite_ws_url(raw_ws, bind, port)
            if raw_ws
            else _page_ws_url(port, target_id, bind=bind)
        )
    descriptor["browserContextId"] = context_id
    descriptor["isolated"] = True
    return descriptor


@contextlib.contextmanager
def _open_or_borrow_browser(
    port: int,
    bind: str,
    *,
    timeout: float,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> Iterator[cdp.CDPClient]:
    if browser_client is not None:
        yield browser_client
        return
    with session.connect_browser(
        port,
        bind,
        timeout=timeout,
        instance_dir=instance_dir,
    ) as client:
        yield client


def list_browser_contexts(
    client: cdp.CDPClient,
    *,
    timeout: float = 5.0,
) -> tuple[list[str], str | None]:
    """Return ``(isolated_context_ids, default_context_id)`` from CDP."""
    raw = client.send("Target.getBrowserContexts", timeout=timeout)
    default_raw = raw.get("defaultBrowserContextId")
    default_id = str(default_raw) if isinstance(default_raw, str) and default_raw else None
    raw_ids = raw.get("browserContextIds")
    isolated_ids: list[str] = []
    if isinstance(raw_ids, list):
        for item in raw_ids:
            if isinstance(item, str) and item and item != default_id:
                isolated_ids.append(item)
    return isolated_ids, default_id


def get_target_infos(
    client: cdp.CDPClient,
    *,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    """Return raw CDP ``TargetInfo`` dicts from ``Target.getTargets``."""
    raw = client.send("Target.getTargets", timeout=timeout)
    infos = raw.get("targetInfos")
    if not isinstance(infos, list):
        return []
    return [item for item in infos if isinstance(item, dict)]


def _is_user_page_info(info: dict[str, Any]) -> bool:
    if info.get("type") != "page":
        return False
    return not str(info.get("url", "")).startswith("devtools://")


def annotate_targets(
    items: list[dict[str, Any]],
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 3.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> list[dict[str, Any]]:
    """Annotate targets belonging to isolated ``BrowserContext`` instances.

    Best-effort: when no isolated contexts exist or the browser-level WebSocket
    is unavailable, returns shallow copies of ``items`` unchanged (preserving any
    existing ``isolated`` / ``browserContextId`` fields).
    """
    if not items:
        return []

    copies = [dict(item) for item in items]
    try:
        with _open_or_borrow_browser(
            port,
            bind,
            timeout=timeout,
            instance_dir=instance_dir,
            browser_client=browser_client,
        ) as client:
            isolated_ids, _ = list_browser_contexts(client, timeout=timeout)
            if not isolated_ids:
                return copies
            isolated_set = set(isolated_ids)
            infos = get_target_infos(client, timeout=timeout)
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        _debug(f"annotate_targets skipped browser context lookup: {exc}")
        return copies

    tid_to_ctx: dict[str, str] = {}
    for info in infos:
        tid = str(info.get("targetId") or "")
        ctx = str(info.get("browserContextId") or "")
        if tid and ctx in isolated_set:
            tid_to_ctx[tid] = ctx

    if not tid_to_ctx:
        return copies

    for item in copies:
        tid = str(item.get("id") or "")
        mapped_ctx = tid_to_ctx.get(tid)
        if mapped_ctx:
            item["browserContextId"] = mapped_ctx
            item["isolated"] = True
    return copies


def create_isolated_target(
    port: int,
    target_url: str = "about:blank",
    bind: str = "127.0.0.1",
    *,
    timeout: float = 5.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> dict[str, Any]:
    """Create a persistent-until-closed isolated ``BrowserContext`` and one page tab."""
    ws_only = browser_client is not None or attach.load_ws_only_state(instance_dir) is not None
    try:
        with _open_or_borrow_browser(
            port,
            bind,
            timeout=timeout,
            instance_dir=instance_dir,
            browser_client=browser_client,
        ) as client:
            created_ctx = client.send(
                "Target.createBrowserContext",
                {"disposeOnDetach": False},
                timeout=timeout,
            )
            context_id = str(created_ctx.get("browserContextId") or "")
            if not context_id:
                raise ContextError("Target.createBrowserContext returned no browserContextId")
            try:
                created_target = client.send(
                    "Target.createTarget",
                    {"url": target_url, "browserContextId": context_id},
                    timeout=timeout,
                )
                target_id = str(created_target.get("targetId") or "")
                if not target_id:
                    raise ContextError("Target.createTarget returned no targetId")
            except BaseException:
                with contextlib.suppress(cdp.CDPError, OSError, TimeoutError):
                    client.send(
                        "Target.disposeBrowserContext",
                        {"browserContextId": context_id},
                        timeout=min(timeout, 3.0),
                    )
                raise
    except ContextError:
        raise
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        raise ContextError(f"failed to create isolated tab: {exc}") from exc

    return _build_target_descriptor(
        port,
        target_id,
        target_url,
        context_id,
        bind=bind,
        ws_only=ws_only,
    )


def dispose_browser_context(
    port: int,
    browser_context_id: str,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 5.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> None:
    """Explicitly dispose an isolated ``BrowserContext`` and all its targets."""
    if not browser_context_id:
        return
    try:
        with _open_or_borrow_browser(
            port,
            bind,
            timeout=timeout,
            instance_dir=instance_dir,
            browser_client=browser_client,
        ) as client:
            client.send(
                "Target.disposeBrowserContext",
                {"browserContextId": browser_context_id},
                timeout=timeout,
            )
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        raise ContextError(
            f"failed to dispose isolated context {browser_context_id[:8]}: {exc}"
        ) from exc


def _select_empty_contexts(
    client: cdp.CDPClient,
    *,
    candidate_ids: set[str] | None = None,
    closed_target_ids: set[str] | None = None,
    timeout: float = 5.0,
) -> list[str]:
    isolated_ids, _ = list_browser_contexts(client, timeout=timeout)
    scoped = (
        [cid for cid in isolated_ids if cid in candidate_ids]
        if candidate_ids is not None
        else isolated_ids
    )
    if not scoped:
        return []

    ignored = closed_target_ids or set()
    occupied: set[str] = set()
    for info in get_target_infos(client, timeout=timeout):
        if not _is_user_page_info(info):
            continue
        tid = str(info.get("targetId") or "")
        if tid in ignored:
            continue
        ctx = str(info.get("browserContextId") or "")
        if ctx:
            occupied.add(ctx)
    return [cid for cid in scoped if cid not in occupied]


def empty_isolated_contexts(
    port: int,
    bind: str = "127.0.0.1",
    *,
    candidate_ids: set[str] | None = None,
    closed_target_ids: set[str] | None = None,
    timeout: float = 3.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> list[str]:
    """Return isolated ``BrowserContext`` IDs that have no remaining open page tabs."""
    try:
        with _open_or_borrow_browser(
            port,
            bind,
            timeout=timeout,
            instance_dir=instance_dir,
            browser_client=browser_client,
        ) as client:
            return _select_empty_contexts(
                client,
                candidate_ids=candidate_ids,
                closed_target_ids=closed_target_ids,
                timeout=timeout,
            )
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        _debug(f"empty_isolated_contexts skipped lookup: {exc}")
        return []


def dispose_empty_contexts(
    port: int,
    bind: str = "127.0.0.1",
    *,
    candidate_ids: set[str] | None = None,
    closed_target_ids: set[str] | None = None,
    timeout: float = 5.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> list[str]:
    """Dispose every isolated ``BrowserContext`` with no remaining open page tabs.

    ``closed_target_ids`` excludes page targets just requested to close, avoiding
    a race while Chrome finishes tearing down their renderers. Never touches the
    browser's default profile context.
    """
    try:
        with _open_or_borrow_browser(
            port,
            bind,
            timeout=timeout,
            instance_dir=instance_dir,
            browser_client=browser_client,
        ) as client:
            to_dispose = _select_empty_contexts(
                client,
                candidate_ids=candidate_ids,
                closed_target_ids=closed_target_ids,
                timeout=timeout,
            )
            disposed: list[str] = []
            for cid in to_dispose:
                try:
                    client.send(
                        "Target.disposeBrowserContext",
                        {"browserContextId": cid},
                        timeout=timeout,
                    )
                except cdp.CDPError as exc:
                    _debug(f"disposeBrowserContext skipped for {cid[:8]}: {exc}")
                    continue
                disposed.append(cid)
            return disposed
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        raise ContextError(f"failed to dispose empty isolated contexts: {exc}") from exc


@contextlib.contextmanager
def ephemeral_target(
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 5.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield a fresh page target inside a disposable isolated ``BrowserContext``.

    Creates the context with ``disposeOnDetach=True`` so Chrome cleans it up even
    on an abrupt disconnect, and explicitly disposes the context in ``finally``.
    """
    ws_only = browser_client is not None or attach.load_ws_only_state(instance_dir) is not None
    owns_client = browser_client is None
    if browser_client is not None:
        active_client = browser_client
    else:
        try:
            active_client = session.connect_browser(
                port,
                bind,
                timeout=timeout,
                instance_dir=instance_dir,
            )
        except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
            raise ContextError(f"cannot connect to browser for isolated context: {exc}") from exc

    context_id: str | None = None
    try:
        try:
            created_ctx = active_client.send(
                "Target.createBrowserContext",
                {"disposeOnDetach": True},
                timeout=timeout,
            )
            context_id = str(created_ctx.get("browserContextId") or "")
            if not context_id:
                raise ContextError("Target.createBrowserContext returned no browserContextId")
            created_target = active_client.send(
                "Target.createTarget",
                {"url": "about:blank", "browserContextId": context_id},
                timeout=timeout,
            )
            target_id = str(created_target.get("targetId") or "")
            if not target_id:
                raise ContextError("Target.createTarget returned no targetId")
        except ContextError:
            raise
        except (cdp.CDPError, OSError, TimeoutError) as exc:
            raise ContextError(f"failed to create isolated context: {exc}") from exc

        target = _build_target_descriptor(
            port,
            target_id,
            "about:blank",
            context_id,
            bind=bind,
            ws_only=ws_only,
        )
        target["_browser_client"] = active_client
        yield target
    finally:
        if context_id:
            with contextlib.suppress(cdp.CDPError, OSError, TimeoutError):
                active_client.send(
                    "Target.disposeBrowserContext",
                    {"browserContextId": context_id},
                    timeout=min(timeout, 3.0),
                )
        if owns_client:
            active_client.close()
