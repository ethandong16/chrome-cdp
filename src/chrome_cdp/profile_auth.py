"""Explicit login-state promotion from isolated sessions into the default profile."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import cdp, server, session, state

PENDING_LOGIN_FILE = "pending-login.json"
SESSION_COOKIES_FILE = "session-cookies.json"


class ProfileAuthError(server.ServerError):
    """Raised when isolated login cookies cannot be stored or merged."""


@dataclass(frozen=True)
class CookieSummary:
    total: int
    persistent: int
    session_only: int
    domains: tuple[str, ...]


@dataclass(frozen=True)
class StorageSummary:
    origins: int
    local_keys: int
    session_keys: int
    indexeddb_databases: int
    indexeddb_records: int


@dataclass(frozen=True)
class MergeResult:
    added: int
    overwritten: int
    persistent: int
    session_only: int
    storage_origins: int = 0
    storage_keys: int = 0
    indexeddb_databases: int = 0
    indexeddb_records: int = 0


@dataclass(frozen=True)
class PendingLogin:
    url: str
    source_instance: str
    created_at: float
    cookies: list[dict[str, Any]]
    storage: list[dict[str, Any]] = field(default_factory=list)


def summarize_cookies(cookies: list[dict[str, Any]]) -> CookieSummary:
    """Return non-secret counts and domains for user-facing confirmation."""
    session_count = sum(1 for cookie in cookies if session.is_session_cookie(cookie))
    domains = sorted(
        {
            str(cookie.get("domain", "")).lstrip(".").lower()
            for cookie in cookies
            if cookie.get("domain")
        }
    )
    return CookieSummary(
        total=len(cookies),
        persistent=len(cookies) - session_count,
        session_only=session_count,
        domains=tuple(domains),
    )


def cookie_identity(cookie: dict[str, Any]) -> tuple[str, str, str, str]:
    """Return a cookie identity that includes CDP partition keys."""
    partition = cookie.get("partitionKey")
    partition_key = (
        json.dumps(partition, sort_keys=True, separators=(",", ":")) if partition else ""
    )
    return (
        str(cookie.get("domain", "")),
        str(cookie.get("path", "/")),
        str(cookie.get("name", "")),
        partition_key,
    )


def summarize_storage(entries: list[dict[str, Any]]) -> StorageSummary:
    """Return non-secret counts for captured origin storage entries."""
    local_keys = 0
    session_keys = 0
    databases = 0
    records = 0
    origins = 0
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("origin"):
            continue
        origins += 1
        local = entry.get("local")
        session = entry.get("session")
        if isinstance(local, dict):
            local_keys += len(local)
        if isinstance(session, dict):
            session_keys += len(session)
        dbs = entry.get("indexeddb")
        if isinstance(dbs, list):
            databases += len(dbs)
            for db in dbs:
                if not isinstance(db, dict):
                    continue
                stores = db.get("stores")
                if isinstance(stores, list):
                    for store in stores:
                        if isinstance(store, dict) and isinstance(store.get("records"), list):
                            records += len(store["records"])
    return StorageSummary(
        origins=origins,
        local_keys=local_keys,
        session_keys=session_keys,
        indexeddb_databases=databases,
        indexeddb_records=records,
    )


def save_pending_login(
    directory: Path,
    *,
    url: str,
    source_instance: str,
    cookies: list[dict[str, Any]],
    storage: list[dict[str, Any]] | None = None,
) -> PendingLogin:
    """Persist an isolated login snapshot in a private state file."""
    state.ensure_state_dir(directory)
    normalized_url = url or "about:blank"
    instance = source_instance or state.DEFAULT_INSTANCE
    created_at = time.time()
    storage_entries = list(storage or [])
    payload: dict[str, Any] = {
        "version": 1,
        "url": normalized_url,
        "source_instance": instance,
        "created_at": created_at,
        "cookies": cookies,
        "storage": storage_entries,
    }
    state.write_private_text(
        directory / PENDING_LOGIN_FILE,
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )
    return PendingLogin(
        url=normalized_url,
        source_instance=instance,
        created_at=created_at,
        cookies=list(cookies),
        storage=storage_entries,
    )


def load_pending_login(directory: Path) -> PendingLogin | None:
    """Load the pending isolated login snapshot, if present and valid."""
    path = directory / PENDING_LOGIN_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    raw_cookies = raw.get("cookies")
    if not isinstance(raw_cookies, list):
        return None
    cookies = [item for item in raw_cookies if isinstance(item, dict)]
    raw_storage = raw.get("storage")
    storage = (
        [item for item in raw_storage if isinstance(item, dict)]
        if isinstance(raw_storage, list)
        else []
    )
    created = raw.get("created_at")
    created_at = (
        float(created)
        if isinstance(created, (int, float)) and not isinstance(created, bool)
        else 0.0
    )
    return PendingLogin(
        url=str(raw.get("url") or "about:blank"),
        source_instance=str(raw.get("source_instance") or state.DEFAULT_INSTANCE),
        created_at=created_at,
        cookies=cookies,
        storage=storage,
    )


def clear_pending_login(directory: Path) -> None:
    """Remove the pending login snapshot if it exists."""
    with contextlib.suppress(FileNotFoundError):
        (directory / PENDING_LOGIN_FILE).unlink()


def save_command(source_instance: str) -> str:
    """Return the CLI command that confirms a pending isolated login."""
    command = "chrome-cdp login --save"
    if source_instance and source_instance != state.DEFAULT_INSTANCE:
        command += f" --name {source_instance}"
    return command


def format_pending_login_notice(pending: PendingLogin) -> str:
    """Format a short, token-free reminder for the agent and user."""
    summary = summarize_cookies(pending.cookies)
    domains = ", ".join(summary.domains) or "unknown"
    storage = summarize_storage(pending.storage)
    storage_note = ""
    if storage.origins:
        storage_note = (
            f"; storage: {storage.origins} origin(s), {storage.local_keys} local key(s), "
            f"{storage.session_keys} session key(s), "
            f"{storage.indexeddb_databases} IndexedDB DB(s)/{storage.indexeddb_records} record(s)"
        )
    return (
        f"! login-detected: isolated login for {pending.url} has {summary.total} cookie(s) "
        f"({summary.persistent} persistent, {summary.session_only} session-only; "
        f"domains: {domains}{storage_note}). Ask the user whether to save this login to the "
        f"default profile; if yes, run `{save_command(pending.source_instance)} --yes`."
    )


def pending_login_notice(directory: Path | None) -> str:
    """Return a reminder line when ``directory`` has an unsaved isolated login."""
    if directory is None:
        return ""
    pending = load_pending_login(directory)
    return format_pending_login_notice(pending) if pending is not None else ""


def load_saved_session_cookies(directory: Path) -> list[dict[str, Any]]:
    """Load explicitly saved session-only cookies for an instance."""
    path = directory / SESSION_COOKIES_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def update_saved_session_cookies(
    directory: Path,
    incoming: list[dict[str, Any]],
) -> int:
    """Persist session-only cookies and drop saved entries superseded by persistent ones."""
    by_key = {
        cookie_identity(cookie): cookie
        for cookie in load_saved_session_cookies(directory)
        if cookie.get("name") and cookie.get("domain")
    }
    saved = 0
    for cookie in incoming:
        if not cookie.get("name") or not cookie.get("domain"):
            continue
        key = cookie_identity(cookie)
        if session.is_session_cookie(cookie):
            by_key[key] = cookie
            saved += 1
        else:
            by_key.pop(key, None)
    path = directory / SESSION_COOKIES_FILE
    if by_key:
        ordered = [by_key[key] for key in sorted(by_key)]
        state.write_private_text(
            path,
            json.dumps(ordered, ensure_ascii=False, separators=(",", ":")),
        )
    else:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
    return saved


def reinject_saved_session_cookies(
    directory: Path,
    port: int,
    bind: str = "127.0.0.1",
    *,
    timeout: float = 10.0,
) -> int:
    """Reinject explicitly saved session-only cookies into a started instance."""
    cookies = load_saved_session_cookies(directory)
    if not cookies:
        return 0
    return session.reinject_session_cookies(cookies, port, bind, timeout=timeout)


def merge_cookies(
    port: int,
    bind: str,
    cookies: list[dict[str, Any]],
    *,
    session_store_dir: Path,
    browser_context_id: str | None = None,
    timeout: float = 10.0,
) -> MergeResult:
    """Merge cookies through CDP, rolling back target cookies if the write fails."""
    incoming_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for cookie in cookies:
        if cookie.get("name") and cookie.get("domain"):
            incoming_by_key[cookie_identity(cookie)] = cookie
    incoming = list(incoming_by_key.values())
    if not incoming:
        raise ProfileAuthError("no cookies to merge")
    summary = summarize_cookies(incoming)
    try:
        client = session.connect_browser(port, bind, timeout=min(timeout, 5.0))
    except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as exc:
        raise ProfileAuthError(f"cannot connect to target browser: {exc}") from exc

    with client:
        try:
            existing = session.get_cookies(
                client,
                timeout=timeout,
                browser_context_id=browser_context_id,
            )
        except (cdp.CDPError, OSError, TimeoutError) as exc:
            raise ProfileAuthError(f"cannot read target cookies: {exc}") from exc
        existing_by_key = {cookie_identity(cookie): cookie for cookie in existing}
        old_for_source = [existing_by_key[key] for key in incoming_by_key if key in existing_by_key]
        new_keys = [key for key in incoming_by_key if key not in existing_by_key]
        added = len(new_keys)
        overwritten = len(incoming) - added

        try:
            restored = session.set_cookies(
                client,
                incoming,
                browser_context_id=browser_context_id,
            )
            if restored != len(incoming):
                raise ProfileAuthError(
                    f"only {restored} of {len(incoming)} cookies could be written"
                )
            update_saved_session_cookies(session_store_dir, incoming)
        except BaseException as exc:
            rollback_errors: list[str] = []
            try:
                if old_for_source:
                    session.set_cookies(
                        client,
                        old_for_source,
                        browser_context_id=browser_context_id,
                    )
                if new_keys:
                    expired = [
                        {**session.cookie_params(incoming_by_key[key]), "expires": 1}
                        for key in new_keys
                    ]
                    session.set_cookies(
                        client,
                        expired,
                        browser_context_id=browser_context_id,
                    )
            except (cdp.CDPError, session.SessionCookieError, OSError, TimeoutError) as rb_exc:
                rollback_errors.append(str(rb_exc))
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            detail = f"failed to merge cookies: {exc}"
            if rollback_errors:
                detail += f"; rollback warning: {'; '.join(rollback_errors)}"
            raise ProfileAuthError(detail) from exc

        return MergeResult(
            added=added,
            overwritten=overwritten,
            persistent=summary.persistent,
            session_only=summary.session_only,
        )
