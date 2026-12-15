"""Origin storage promotion (localStorage, sessionStorage, IndexedDB) over CDP."""

from __future__ import annotations

import contextlib
import time
import urllib.parse
from typing import Any

from . import browser, cdp, server, session


class StorageMergeError(server.ServerError):
    """Raised when origin storage cannot be restored into the target profile."""


def _target_ws_url(port: int, bind: str, target_id: str) -> str:
    host = server.probe_host(bind)
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return f"ws://{netloc}/devtools/page/{urllib.parse.quote(target_id, safe='')}"


def merge_storage(
    port: int,
    bind: str,
    entries: list[dict[str, Any]],
    *,
    timeout: float = 15.0,
) -> tuple[int, int, int, int]:
    """Restore captured origin storage into the default browser context.

    Returns ``(origins, keys, indexeddb_databases, indexeddb_records)``.
    """
    usable = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("origin"), str)
        and entry.get("origin") not in ("", "null")
    ]
    if not usable:
        return 0, 0, 0, 0
    try:
        browser_client = session.connect_browser(port, bind, timeout=min(timeout, 5.0))
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        raise StorageMergeError(f"cannot connect to target browser for storage: {exc}") from exc

    origins = 0
    keys = 0
    databases = 0
    records = 0
    with browser_client:
        for entry in usable:
            origin = str(entry["origin"])
            parsed = urllib.parse.urlsplit(origin)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                continue
            try:
                created = browser_client.send(
                    "Target.createTarget",
                    {"url": "about:blank"},
                    timeout=5.0,
                )
            except cdp.CDPError as exc:
                raise StorageMergeError(
                    f"cannot create temporary page for storage origin {origin}: {exc}"
                ) from exc
            target_id = str(created.get("targetId") or "")
            if not target_id:
                continue
            page_client: cdp.CDPClient | None = None
            try:
                page_client = cdp.CDPClient.connect(
                    _target_ws_url(port, bind, target_id),
                    timeout=5.0,
                )
                page = browser.BrowserPage(page_client, target_id, port=port, bind=bind)
                try:
                    page.client.send(
                        "Page.navigate",
                        {"url": origin + "/"},
                        timeout=5.0,
                    )
                except cdp.CDPError as exc:
                    raise StorageMergeError(
                        f"cannot navigate temporary page to {origin}: {exc}"
                    ) from exc
                deadline = time.monotonic() + max(1.0, min(timeout, 10.0))
                ready = False
                while time.monotonic() < deadline:
                    try:
                        info = page.eval_js(
                            "({href:String(location.href||''),"
                            "ready:String(document.readyState||'')})",
                            await_promise=False,
                            timeout=2.0,
                        )
                    except (cdp.CDPError, browser.BrowserError):
                        info = None
                    if isinstance(info, dict):
                        href = str(info.get("href") or "")
                        href_parsed = urllib.parse.urlsplit(href)
                        if (
                            href_parsed.scheme == parsed.scheme
                            and href_parsed.netloc == parsed.netloc
                            and info.get("ready") in ("interactive", "complete")
                        ):
                            ready = True
                            break
                    time.sleep(0.1)
                if not ready:
                    raise StorageMergeError(f"timed out loading origin {origin} to restore storage")
                result = page.restore_storage(entry)
                origins += 1
                keys += int(result.get("local_count") or 0) + int(result.get("session_count") or 0)
                restored_db = result.get("indexeddb")
                if isinstance(restored_db, list):
                    databases += len(restored_db)
                    for db in restored_db:
                        if isinstance(db, dict):
                            records += int(db.get("records") or 0)
            except (cdp.CDPError, browser.BrowserError, OSError, TimeoutError) as exc:
                raise StorageMergeError(f"failed to restore storage for {origin}: {exc}") from exc
            finally:
                if page_client is not None:
                    page_client.close()
                with contextlib.suppress(cdp.CDPError, OSError, TimeoutError):
                    browser_client.send(
                        "Target.closeTarget",
                        {"targetId": target_id},
                        timeout=3.0,
                    )
    return origins, keys, databases, records


__all__ = ["StorageMergeError", "merge_storage"]
