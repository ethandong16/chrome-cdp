"""Core lifecycle CLI commands: start, stop, restart, status, url, logs, doctor."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import (
    __version__,
    attach,
    browser,
    cdp,
    contexts,
    profile_auth,
    server,
    session,
    state,
    storage_state,
    targets,
)
from . import common, mcp_config, supervisor


def cmd_start(args: argparse.Namespace) -> int:
    try:
        settings = common.resolve_settings(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "console", False):
        if settings.attach_url is not None:
            print(
                "error: --console cannot be combined with --attach; the external "
                "browser owns the process. Run `chrome-cdp start --attach ...` "
                "without --console.",
                file=sys.stderr,
            )
            return 1
        return supervisor.supervise_loop(settings)

    directory, state_path, log_path = common.state_paths(settings.name)
    try:
        if settings.needs_supervisor:
            current = state.State.load(state_path)
            live, info = common.is_live(current)
            if live and current is not None and info is not None:
                common.warn_if_mismatched(current, settings)
                common.print_running_summary(current, info, reused=True)
                return 0
            record, info = supervisor.launch_detached_supervisor(settings)
            common.print_running_summary(record, info)
            return 0
        record, info, reused = common.ensure_detached(settings)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        err_log = directory / "supervisor.log" if settings.needs_supervisor else log_path
        common.tail_to_stream(err_log)
        return 1

    common.print_running_summary(record, info, reused=reused)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    if getattr(args, "all", False):
        instances = state.list_instance_dirs()
        if not instances:
            print("not running")
            return 0
        had_error = False
        for inst_name, _ in instances:
            try:
                outcome, prev = common.stop_instance(inst_name)
            except server.ServerError as exc:
                print(f"{inst_name}: error: {exc}", file=sys.stderr)
                had_error = True
                continue
            if outcome != "not_running":
                print(f"{inst_name}: {common.format_stop_message(outcome, prev)}")
        return 1 if had_error else 0

    try:
        name = common.resolve_name(args)
        outcome, prev = common.stop_instance(name)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(common.format_stop_message(outcome, prev))
    return 0


def _instance_summary(inst_name: str, directory: Path) -> dict[str, Any]:
    current = state.State.load(directory / "state.json")
    if not current:
        return {
            "name": inst_name,
            "state": "stopped",
            "running": False,
            "pid": None,
            "url": None,
            "mode": None,
            "rss_mb": None,
            "tabs": None,
            "uptime_s": None,
            "attached": False,
        }
    live, _ = common.is_live(current)
    mode = "attached" if current.attached else ("headless" if current.headless else "headed")
    if not live:
        return {
            "name": inst_name,
            "state": "stale",
            "running": False,
            "pid": current.pid,
            "url": None,
            "mode": mode,
            "rss_mb": None,
            "tabs": None,
            "uptime_s": None,
            "attached": current.attached,
        }
    rss_kb = server.process_group_rss_kb(current.pid) if current.pid > 0 else None
    rss_mb = round(rss_kb / 1024.0, 1) if rss_kb is not None else None
    tab_count: int | None = None
    if current.ws_only:
        if current.endpoint.startswith("wss://") or attach.load_auth_token(
            directory, current.endpoint
        ):
            with (
                contextlib.suppress(cdp.CDPError, server.ServerError, OSError),
                attach.connect_browser_ws(
                    current.endpoint,
                    instance_dir=directory,
                    timeout=1.5,
                ) as ws_client,
            ):
                ws_targets = attach.list_targets_ws(ws_client, timeout=1.5)
                tab_count = sum(1 for item in ws_targets if item.get("type") == "page")
    else:
        with contextlib.suppress(server.ServerError):
            target_items = server.list_targets(current.port, bind=current.bind, timeout=1.0)
            tab_count = sum(1 for item in target_items if item.get("type") == "page")
    uptime_s = max(0.0, time.time() - current.started_at) if current.started_at else None
    return {
        "name": inst_name,
        "state": "running",
        "running": True,
        "pid": current.pid,
        "url": attach.redact_url(current.endpoint_url),
        "mode": mode,
        "rss_mb": rss_mb,
        "tabs": tab_count,
        "uptime_s": round(uptime_s, 1) if uptime_s is not None else None,
        "attached": current.attached,
    }


def _format_ls_table(rows: list[dict[str, Any]]) -> str:
    headers = ("NAME", "STATE", "PID", "ENDPOINT", "MODE", "MEM", "TABS", "UPTIME")
    table_rows: list[tuple[str, ...]] = []
    for row in rows:
        pid_s = str(row["pid"]) if row["pid"] is not None else "-"
        url_s = str(row["url"]) if row["url"] else "-"
        mode_s = str(row["mode"]) if row["mode"] else "-"
        mem_s = f"{round(row['rss_mb'])}MiB" if row["rss_mb"] is not None else "-"
        tabs_s = str(row["tabs"]) if row["tabs"] is not None else "-"
        up_s = server.format_duration(row["uptime_s"]) if row["uptime_s"] is not None else "-"
        table_rows.append(
            (str(row["name"]), str(row["state"]), pid_s, url_s, mode_s, mem_s, tabs_s, up_s)
        )
    widths = [max(len(head), *(len(r[i]) for r in table_rows)) for i, head in enumerate(headers)]
    lines = ["  ".join(head.ljust(widths[i]) for i, head in enumerate(headers)).rstrip()]
    for table_row in table_rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(table_row)).rstrip())
    return "\n".join(lines)


def cmd_ls(args: argparse.Namespace) -> int:
    rows = [_instance_summary(name, path) for name, path in state.list_instance_dirs()]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no instances found")
        return 0
    print(_format_ls_table(rows))
    return 0


def _windows_tree_path(path: str) -> str:
    """Allow deep Chrome profile files even when Windows limits ordinary paths."""
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def cmd_rm(args: argparse.Namespace) -> int:
    try:
        name = state.validate_instance_name(args.instance)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if name == state.DEFAULT_INSTANCE:
        print(
            "error: cannot remove the default instance with `rm`; "
            "stop it and clean CHROME_CDP_HOME manually",
            file=sys.stderr,
        )
        return 1
    directory, state_path, _ = common.state_paths(name)
    if not directory.exists():
        print(f"error: instance {name!r} does not exist", file=sys.stderr)
        return 1
    current = state.State.load(state_path)
    if current is not None:
        if getattr(args, "force", False):
            common.stop_instance(name)
        elif current.alive() or current.supervisor_alive():
            print(
                f"error: instance {name!r} is running; stop it first or pass --force",
                file=sys.stderr,
            )
            return 1
        elif sys.platform == "win32":
            server.wait_windows_tree(current.pid)
    # Keep the instance itself unresolved so rmtree can reject links and junctions.
    tree = Path(_windows_tree_path(os.path.abspath(directory))) if os.name == "nt" else directory
    attempts = 20 if sys.platform == "win32" else 1
    for attempt in range(attempts):
        try:
            shutil.rmtree(tree)
            break
        except OSError as exc:
            if attempt + 1 == attempts or getattr(exc, "winerror", None) not in (5, 32, 145):
                print(
                    f"error: cannot remove {directory}: {exc}. Close open files and retry.",
                    file=sys.stderr,
                )
                return 1
            time.sleep(0.1)
    print(f"removed instance {name!r}")
    return 0


def _verify_login(record: state.State, target_url: str, keep_headed: bool) -> None:
    """Best-effort check that a restored session still authenticates."""
    try:
        with browser.BrowserPage.connect(record.port, bind=record.bind) as page:
            page.open(target_url, wait="domcontentloaded", timeout=15.0)
            auth = page.auth_state(requested_url=target_url)
    except (browser.BrowserError, targets.TargetError, cdp.CDPError, server.ServerError) as exc:
        print(f"warning: could not verify login state: {exc}", file=sys.stderr)
        return
    notice = browser.format_auth_notice(auth)
    if not notice:
        print("login state verified")
        return
    print(f"warning: session restored but the site still asks for auth: {notice}", file=sys.stderr)
    if not keep_headed:
        print(
            "hint: retry with `chrome-cdp login --keep-headed` or run "
            "`chrome-cdp start --headed` if this site binds sessions to browser "
            "memory or headed fingerprints",
            file=sys.stderr,
        )


def _merge_login_to_default(
    cookies: list[dict[str, Any]],
    storage: list[dict[str, Any]] | None = None,
) -> profile_auth.MergeResult:
    """Merge isolated login cookies and origin storage into the default profile."""
    default_dir, _, _ = common.state_paths(state.DEFAULT_INSTANCE)
    default_settings = common.RunSettings(
        port=0,
        bind=common.DEFAULT_BIND,
        headless=True,
        profile=None,
        chrome=None,
        extra=[],
        name=state.DEFAULT_INSTANCE,
    )
    record, _, reused = common.ensure_detached(default_settings, warn_mismatch=False)
    if reused and record.attached:
        raise server.ServerError(
            "default instance is attached to an external browser; "
            "cannot merge into its managed profile"
        )
    try:
        result = profile_auth.merge_cookies(
            record.port,
            record.bind,
            cookies,
            session_store_dir=default_dir,
        )
        if storage:
            try:
                origins, keys, databases, records = storage_state.merge_storage(
                    record.port,
                    record.bind,
                    storage,
                )
            except storage_state.StorageMergeError as exc:
                raise profile_auth.ProfileAuthError(str(exc)) from exc
            result = replace(
                result,
                storage_origins=origins,
                storage_keys=keys,
                indexeddb_databases=databases,
                indexeddb_records=records,
            )
        return result
    finally:
        if not reused:
            common.stop_instance(state.DEFAULT_INSTANCE)


def _cmd_login_save(args: argparse.Namespace, settings: common.RunSettings) -> int:
    directory, _, _ = common.state_paths(settings.name)
    pending = profile_auth.load_pending_login(directory)
    if pending is None:
        print("error: no pending isolated login to save", file=sys.stderr)
        return 1
    summary = profile_auth.summarize_cookies(pending.cookies)
    domains = ", ".join(summary.domains) or "unknown"
    storage_summary = profile_auth.summarize_storage(pending.storage)
    storage_note = ""
    if storage_summary.origins:
        storage_note = (
            f"; storage {storage_summary.origins} origin(s), "
            f"{storage_summary.local_keys} local key(s), "
            f"{storage_summary.session_keys} session key(s), "
            f"{storage_summary.indexeddb_databases} IndexedDB DB(s), "
            f"{storage_summary.indexeddb_records} record(s)"
        )
    print(
        f"pending login for {pending.url} (source instance {pending.source_instance!r}): "
        f"{summary.total} cookie(s) ({summary.persistent} persistent, "
        f"{summary.session_only} session-only; domains: {domains}{storage_note})"
    )
    if not getattr(args, "yes", False):
        try:
            answer = input("Save this login to the default profile? [y/N] ").strip().lower()
        except EOFError:
            print(
                "error: confirmation required; ask the user and re-run "
                f"`{profile_auth.save_command(pending.source_instance)} --yes`",
                file=sys.stderr,
            )
            return 1
        if answer not in ("y", "yes"):
            profile_auth.clear_pending_login(directory)
            print("not saved; pending login discarded")
            return 0
    try:
        result = _merge_login_to_default(pending.cookies, pending.storage)
    except (server.ServerError, profile_auth.ProfileAuthError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    profile_auth.clear_pending_login(directory)
    print(
        f"saved {summary.total} cookie(s) to the default profile "
        f"({summary.persistent} persistent, {summary.session_only} session-only; "
        f"{result.added} added, {result.overwritten} overwritten)"
    )
    if result.storage_origins:
        print(
            f"restored storage for {result.storage_origins} origin(s) "
            f"({result.storage_keys} key(s), {result.indexeddb_databases} IndexedDB DB(s), "
            f"{result.indexeddb_records} record(s))"
        )
    if result.session_only:
        print("session-only cookies are stored in a private state file and restored on start")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    """Temporarily launch Chrome headed for manual login/2FA, then resume headless."""
    try:
        settings = common.resolve_settings(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "save", False):
        if getattr(args, "isolated", False):
            print("error: --save cannot be combined with --isolated", file=sys.stderr)
            return 1
        if getattr(args, "url", None):
            print(
                "error: login --save does not take a URL; "
                "run `chrome-cdp login <url> --isolated` first",
                file=sys.stderr,
            )
            return 1
        return _cmd_login_save(args, settings)

    directory, state_path, log_path = common.state_paths(settings.name)
    previous = state.State.load(state_path)
    if settings.attach_url is not None or (previous is not None and previous.attached):
        print(
            "error: cannot open a login window in attach mode; "
            "log in through the external browser instead",
            file=sys.stderr,
        )
        return 1
    was_running, _ = common.is_live(previous)
    if previous is not None:
        settings = common.merge_previous_state(previous, settings)

    isolated_mode = bool(getattr(args, "isolated", False))
    raw_url = (getattr(args, "url", None) or "").strip()
    target_url = targets.normalize_url(raw_url) if raw_url else "about:blank"
    initial_url = "about:blank" if isolated_mode else target_url

    should_resume = not getattr(args, "no_resume", False)
    keep_headed = bool(getattr(args, "keep_headed", False))
    resume_headless = (
        should_resume
        and not keep_headed
        and (previous.headless if (was_running and previous is not None) else True)
    )
    headed_settings = common.RunSettings(
        **{**settings.__dict__, "headless": False, "supervise": False}
    )

    if previous is not None:
        common.stop_instance(settings.name)
    if isolated_mode:
        profile_auth.clear_pending_login(directory)

    headed_record: state.State | None = None
    isolated_context_id: str | None = None
    isolated_notice: str | None = None
    interrupted = False
    baseline: list[dict[str, Any]] = []
    latest: list[dict[str, Any]] = []
    captured: list[dict[str, Any]] = []
    new_cookies: list[dict[str, Any]] = []
    cookie_client: cdp.CDPClient | None = None
    storage_page: browser.BrowserPage | None = None
    storage_by_origin: dict[str, dict[str, Any]] = {}

    def _capture_storage(include_idb: bool) -> None:
        if storage_page is None:
            return
        try:
            data = storage_page.capture_storage(include_indexeddb=include_idb)
        except (browser.BrowserError, cdp.CDPError, OSError, TimeoutError):
            return
        origin = str(data.get("origin") or "")
        if not origin or origin == "null":
            return
        existing = storage_by_origin.get(origin, {})
        local = (
            data.get("local") if isinstance(data.get("local"), dict) else existing.get("local", {})
        )
        session = (
            data.get("session")
            if isinstance(data.get("session"), dict)
            else existing.get("session", {})
        )
        entry: dict[str, Any] = {
            "origin": origin,
            "local": local if isinstance(local, dict) else {},
            "session": session if isinstance(session, dict) else {},
        }
        indexeddb = data.get("indexeddb")
        if include_idb and isinstance(indexeddb, list):
            entry["indexeddb"] = indexeddb
        elif isinstance(existing.get("indexeddb"), list):
            entry["indexeddb"] = existing["indexeddb"]
        if entry["local"] or entry["session"] or entry.get("indexeddb"):
            storage_by_origin[origin] = entry

    def _on_sig(_signum: int, _frame: Any) -> None:
        nonlocal interrupted
        interrupted = True

    prev_int = signal.signal(signal.SIGINT, _on_sig)
    prev_term = signal.signal(signal.SIGTERM, _on_sig)
    try:
        with state.locked(directory) as acquired:
            if not acquired:
                raise server.ServerError("timed out waiting for chrome-cdp lock")
            headed_record, _ = common.launch_and_record(
                headed_settings,
                directory,
                state_path,
                log_path,
                initial_url=initial_url,
            )
        if isolated_mode:
            try:
                isolated_target = contexts.create_isolated_target(
                    headed_record.port,
                    target_url,
                    bind=headed_record.bind,
                )
            except contexts.ContextError as exc:
                raise server.ServerError(f"failed to create isolated login tab: {exc}") from exc
            isolated_context_id = str(isolated_target.get("browserContextId") or "")
            isolated_target_id = str(isolated_target.get("id") or "")
            if not isolated_context_id:
                raise server.ServerError("isolated login tab returned no browserContextId")
            if isolated_target_id:
                with contextlib.suppress(server.ServerError, cdp.CDPError, OSError):
                    server.activate_target(
                        headed_record.port,
                        isolated_target_id,
                        bind=headed_record.bind,
                    )
                ws_raw = str(isolated_target.get("webSocketDebuggerUrl") or "")
                if ws_raw:
                    try:
                        page_client = cdp.CDPClient.connect(
                            targets.rewrite_ws_url(
                                ws_raw,
                                headed_record.bind,
                                headed_record.port,
                            ),
                            timeout=5.0,
                        )
                        storage_page = browser.BrowserPage(
                            page_client,
                            isolated_target_id,
                            instance_dir=directory,
                            port=headed_record.port,
                            bind=headed_record.bind,
                        )
                    except (cdp.CDPError, OSError, TimeoutError) as exc:
                        print(
                            f"warning: isolated storage capture unavailable: {exc}",
                            file=sys.stderr,
                        )
        print(f"opened headed browser for {settings.name!r} at {headed_record.endpoint_url}")
        print(
            "Complete your login in the browser window, "
            "then close the window (or press Ctrl-C) to continue."
        )
        if isolated_mode:
            print(
                "Login runs in an isolated BrowserContext; the persistent profile is "
                "untouched until you save it."
            )
        elif should_resume:
            print(
                "Session-only cookies created during login are captured in memory "
                "and restored after the restart."
            )
        if isolated_mode or should_resume:
            try:
                cookie_client = session.connect_browser(headed_record.port, headed_record.bind)
                if isolated_mode:
                    latest = session.get_cookies(
                        cookie_client,
                        browser_context_id=isolated_context_id,
                    )
                    baseline = []
                else:
                    baseline = session.get_cookies(cookie_client)
                    latest = baseline
            except (session.SessionCookieError, cdp.CDPError) as exc:
                label = "isolated cookie capture" if isolated_mode else "session cookie capture"
                print(f"warning: {label} unavailable: {exc}", file=sys.stderr)
                cookie_client = None
        last_poll = time.monotonic()
        last_storage_poll = time.monotonic()
        last_idb_poll = 0.0
        while not interrupted and server.alive(headed_record.pid):
            now = time.monotonic()
            if cookie_client is not None and now - last_poll >= 1.0:
                last_poll = now
                try:
                    if isolated_mode:
                        latest = session.get_cookies(
                            cookie_client,
                            timeout=2.0,
                            browser_context_id=isolated_context_id,
                        )
                    else:
                        latest = session.get_cookies(cookie_client, timeout=2.0)
                except cdp.CDPError as exc:
                    if os.environ.get("CHROME_CDP_DEBUG"):
                        print(f"[chrome-cdp debug] cookie poll stopped: {exc}", file=sys.stderr)
            if storage_page is not None and now - last_storage_poll >= 1.0:
                last_storage_poll = now
                include_idb = now - last_idb_poll >= 2.0
                if include_idb:
                    last_idb_poll = now
                _capture_storage(include_idb)
            time.sleep(0.25)
        if cookie_client is not None:
            try:
                if isolated_mode:
                    latest = session.get_cookies(
                        cookie_client,
                        timeout=2.0,
                        browser_context_id=isolated_context_id,
                    )
                else:
                    latest = session.get_cookies(cookie_client, timeout=2.0)
            except cdp.CDPError as exc:
                if os.environ.get("CHROME_CDP_DEBUG"):
                    print(f"[chrome-cdp debug] final cookie read failed: {exc}", file=sys.stderr)
        if isolated_mode:
            _capture_storage(True)
            isolated_cookies = list(latest)
            storage_entries = [storage_by_origin[key] for key in sorted(storage_by_origin)]
            if isolated_cookies or storage_entries:
                pending = profile_auth.save_pending_login(
                    directory,
                    url=target_url,
                    source_instance=settings.name,
                    cookies=isolated_cookies,
                    storage=storage_entries,
                )
                isolated_notice = profile_auth.format_pending_login_notice(pending)
                storage_summary = profile_auth.summarize_storage(storage_entries)
                if storage_entries:
                    print(
                        f"detected {len(isolated_cookies)} cookie(s) and storage for "
                        f"{storage_summary.origins} origin(s) in the isolated login context"
                    )
                else:
                    print(
                        f"detected {len(isolated_cookies)} cookie(s) in the isolated login context"
                    )
        else:
            captured = session.session_cookies(latest)
            new_cookies = session.new_session_cookies(baseline, latest)
            if new_cookies:
                print(
                    f"detected {len(new_cookies)} new or changed session-only cookie(s) "
                    "during login"
                )
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        common.tail_to_stream(log_path)
        return 1
    finally:
        if storage_page is not None:
            storage_page.close()
        if cookie_client is not None:
            cookie_client.close()
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        if headed_record is not None:
            common.stop_recorded_browser(headed_record)
            common.wait_for_port_release(headed_record)
            with state.locked(directory) as acquired:
                if acquired:
                    remaining = state.State.load(state_path)
                    if remaining is not None and remaining.pid == headed_record.pid:
                        state_path.unlink(missing_ok=True)

    if not should_resume:
        print("login window closed; instance left stopped (run `chrome-cdp start` to resume)")
        if isolated_mode:
            if isolated_notice:
                print(isolated_notice)
            elif target_url != "about:blank":
                print("no cookies found in the isolated login context; nothing to save")
        return 0

    resume_settings = common.RunSettings(**{**settings.__dict__, "headless": resume_headless})
    try:
        if resume_settings.needs_supervisor:
            resumed, info = supervisor.launch_detached_supervisor(resume_settings)
        else:
            with state.locked(directory) as acquired:
                if not acquired:
                    raise server.ServerError("timed out waiting for chrome-cdp lock")
                resumed, info = common.launch_and_record(
                    resume_settings, directory, state_path, log_path
                )
    except server.ServerError as exc:
        print(f"error: failed to resume the instance: {exc}", file=sys.stderr)
        common.tail_to_stream(log_path)
        if isolated_mode and isolated_notice:
            print(isolated_notice)
        return 1

    mode = "headless" if resume_headless else "headed"
    print(f"resumed {mode} {resumed.endpoint_url} ({info.get('Browser', 'Chrome')})")

    if isolated_mode:
        if isolated_notice:
            print(isolated_notice)
        elif target_url != "about:blank":
            print("no cookies found in the isolated login context; nothing to save")
        return 0

    if captured:
        try:
            restored = session.reinject_session_cookies(captured, resumed.port, resumed.bind)
        except session.SessionCookieError as exc:
            print(f"warning: {exc}", file=sys.stderr)
        else:
            new_note = "" if new_cookies else " (none changed during login)"
            print(f"restored {restored} session-only cookie(s) from the login window{new_note}")
            if target_url != "about:blank":
                _verify_login(resumed, target_url, keep_headed)
    elif target_url != "about:blank":
        print("no session-only cookies found; persistent cookies remain in the profile")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    try:
        settings = common.resolve_settings(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    directory, state_path, log_path = common.state_paths(settings.name)
    previous = state.State.load(state_path)
    if previous is not None and previous.attached and getattr(args, "attach", None) is None:
        print(
            "error: cannot restart an attached instance; use `chrome-cdp stop` "
            "to clear the state, then restart the external browser",
            file=sys.stderr,
        )
        return 1
    if previous is not None:
        settings = common.merge_previous_state(previous, settings)

    if settings.attach_url is not None:
        try:
            common.stop_instance(settings.name)
            record, info, _ = common.ensure_detached(settings)
        except server.ServerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        common.print_running_summary(record, info)
        return 0

    captured: list[dict[str, Any]] = []
    was_running, _ = common.is_live(previous)
    if was_running and previous is not None and not previous.attached:
        try:
            captured = session.capture_session_cookies(previous.port, previous.bind)
        except session.SessionCookieError as exc:
            print(f"warning: {exc}", file=sys.stderr)
        if captured:
            print(f"captured {len(captured)} session-only cookie(s) before restart")

    try:
        common.stop_instance(settings.name)
        if settings.needs_supervisor:
            record, info = supervisor.launch_detached_supervisor(settings)
        else:
            with state.locked(directory) as acquired:
                if not acquired:
                    raise server.ServerError("timed out waiting for chrome-cdp lock")
                record, info = common.launch_and_record(settings, directory, state_path, log_path)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        common.tail_to_stream(log_path)
        return 1

    common.print_running_summary(record, info)
    if captured:
        try:
            restored = session.reinject_session_cookies(captured, record.port, record.bind)
        except session.SessionCookieError as exc:
            print(f"warning: {exc}", file=sys.stderr)
        else:
            print(f"restored {restored} session-only cookie(s) from the previous process")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        name = common.resolve_name(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    _, state_path, _ = common.state_paths(name)
    current = state.State.load(state_path)
    as_json = bool(getattr(args, "json", False))

    if not current:
        if as_json:
            payload: dict[str, Any] = {"running": False, "state": "stopped"}
            if name != state.DEFAULT_INSTANCE:
                payload["name"] = name
            print(json.dumps(payload))
        else:
            print("not running")
        return 1

    live, info = common.is_live(current)
    if not live or info is None:
        if current.attached:
            if as_json:
                print(
                    json.dumps(
                        {
                            "running": False,
                            "state": "unreachable",
                            "attached": True,
                            "attach_url": attach.redact_url(current.attach_url)
                            if current.attach_url
                            else None,
                            "state_path": str(state_path),
                        }
                    )
                )
            else:
                print(
                    f"attached endpoint unreachable "
                    f"({attach.redact_url(current.attach_url or '')}); "
                    "start the external browser or re-run `chrome-cdp start --attach`"
                )
            return 1
        if as_json:
            print(
                json.dumps(
                    {
                        "running": False,
                        "state": "stale",
                        "pid": current.pid,
                        "state_path": str(state_path),
                    }
                )
            )
        else:
            print(f"stale state (pid {current.pid} gone); run `chrome-cdp start`")
        return 1

    ws_url = info.get("webSocketDebuggerUrl") or current.endpoint
    if as_json:
        print(
            json.dumps(
                {
                    "running": True,
                    "state": "running",
                    "name": current.name,
                    "pid": current.pid,
                    "port": current.port,
                    "bind": current.bind,
                    "url": attach.redact_url(current.endpoint_url),
                    "ws_url": attach.redact_url(ws_url),
                    "browser": info.get("Browser", ""),
                    "headless": current.headless,
                    "gpu": current.gpu,
                    "proxy": current.proxy,
                    "viewport": current.viewport,
                    "user_data_dir": current.user_data_dir,
                    "log_path": current.log_path,
                    "chrome": current.chrome,
                    "supervisor_pid": current.supervisor_pid,
                    "restart_count": current.restart_count,
                    "attached": current.attached,
                    "attach_url": attach.redact_url(current.attach_url)
                    if current.attach_url
                    else None,
                }
            )
        )
        return 0

    mode = "attached" if current.attached else ("headless" if current.headless else "headed")
    rows = [
        ("status", f"running ({mode})"),
        ("instance", current.name),
        ("pid", str(current.pid) if not current.attached else "-"),
        ("url", attach.redact_url(current.endpoint_url)),
        ("ws_url", attach.redact_url(ws_url)),
        ("browser", info.get("Browser", "unknown")),
    ]
    if current.attached:
        rows.append(("attach", attach.redact_url(current.attach_url or current.endpoint_url)))
    else:
        rows.append(("profile", current.user_data_dir))
        rows.append(("log", current.log_path))
    for key, val in rows:
        print(f"{key:<12} {val}")
    return 0


def cmd_url(args: argparse.Namespace) -> int:
    try:
        name = common.resolve_name(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _, state_path, _ = common.state_paths(name)
    current = state.State.load(state_path)
    live, info = common.is_live(current)
    if not live or current is None or info is None:
        print("not running", file=sys.stderr)
        return 1
    if getattr(args, "ws", False):
        print(info.get("webSocketDebuggerUrl") or current.endpoint)
    else:
        print(current.endpoint_url)
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    try:
        name = common.resolve_name(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _, _, log_path = common.state_paths(name)
    if not log_path.is_file():
        print(f"error: no log file at {log_path}", file=sys.stderr)
        return 1
    recent = server.tail_lines(log_path, lines=int(args.lines))
    if recent:
        print("\n".join(recent))
    if getattr(args, "follow", False):
        with contextlib.suppress(KeyboardInterrupt):
            server.follow_log(log_path, sys.stdout)
    return 0


_WIN_POWERSHELL_TIMEOUT = 30.0


def _win_file_version(chrome_path: str) -> str | None:
    """Read the browser's name and version without launching a Windows GUI process."""
    script = (
        r'$env:PSModulePath = "$PSHOME\Modules"; '
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        r"$v = (Microsoft.PowerShell.Management\Get-Item "
        "-LiteralPath $env:CHROME_CDP_PROBE_BIN).VersionInfo; "
        "if ($v.ProductVersion) { [Console]::Out.Write("
        "($v.ProductName + ' ' + $v.ProductVersion).Trim()) }"
    )
    try:
        result = subprocess.run(
            [server._win_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            env=server._win_powershell_env(CHROME_CDP_PROBE_BIN=chrome_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_WIN_POWERSHELL_TIMEOUT,
            check=False,
            creationflags=server._win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def probe_chrome_version(chrome_path: str) -> str | None:
    """Query metadata on Windows, where ``--version`` can open a personal profile."""
    if sys.platform == "win32":
        return _win_file_version(chrome_path)
    try:
        result = subprocess.run(
            [chrome_path, "--version"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            creationflags=server._win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or result.stderr).strip()
    if text:
        return text.splitlines()[0]
    return None


def _windows_acl_checks(directory: Path, names: list[str]) -> dict[str, bool]:
    """Check explicit and inherited grants by SID in one PowerShell process."""
    script = r"""
    $ErrorActionPreference = 'Stop'
    $env:PSModulePath = "$PSHOME\Modules"
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($me, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4')
    $names = Microsoft.PowerShell.Utility\ConvertFrom-Json $env:CHROME_CDP_ACL_NAMES
    foreach ($name in $names) {
        $path = Microsoft.PowerShell.Management\Join-Path $env:CHROME_CDP_ACL_DIR $name
        $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $path
        $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
        $private = $acl.Sddl -notmatch 'NO_ACCESS_CONTROL'
        foreach ($rule in $rules) {
            if ($rule.AccessControlType -eq 'Allow' -and
                $rule.IdentityReference.Value -notin $trusted -and
                ($rule.FileSystemRights -band 0x1F01FF)) { $private = $false }
        }
        [Console]::WriteLine([int]$private)
    }
    """
    try:
        result = subprocess.run(
            [server._win_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            env=server._win_powershell_env(
                CHROME_CDP_ACL_DIR=str(directory), CHROME_CDP_ACL_NAMES=json.dumps(names)
            ),
            capture_output=True,
            encoding="ascii",
            errors="replace",
            timeout=_WIN_POWERSHELL_TIMEOUT,
            check=False,
            creationflags=server._win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != len(names) or not set(lines) <= {"0", "1"}:
        return {}
    return dict(zip(names, (line == "1" for line in lines), strict=True))


def cmd_doctor(args: argparse.Namespace) -> int:
    try:
        settings = common.resolve_settings(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    directory, state_path, _ = common.state_paths(settings.name)
    as_json = bool(getattr(args, "json", False))

    chrome_ok = True
    chrome_path: str | None = None
    chrome_version: str | None = None
    chrome_error: str | None = None
    if settings.attach_url is None:
        try:
            chrome_path = server.find_chrome(settings.chrome)
            chrome_version = probe_chrome_version(chrome_path)
        except server.ServerError as exc:
            chrome_ok = False
            chrome_error = str(exc)

    current = state.State.load(state_path)
    live, info = common.is_live(current)
    if settings.attach_url is not None:
        attach_host, attach_port = common.attach_endpoint(settings.attach_url)
        port_ok = attach.check_endpoint_reachable(settings.attach_url)
        port_bind, port_number = attach_host, attach_port
    else:
        port_bind, port_number = settings.bind, settings.port
        if (
            current is not None
            and current.port > 0
            and (settings.port == 0 or (live and settings.explicit_port is None))
        ):
            # An ephemeral or running launch recorded the port Chrome actually picked.
            port_bind, port_number = current.bind, current.port
        if live or port_number == 0:
            port_ok = True
        else:
            port_ok = server.port_available(port_number, port_bind)

    is_windows = sys.platform == "win32"
    dir_mode_ok = True
    dir_mode: str | None = None
    if directory.exists() and not is_windows:
        mode_bits = directory.stat().st_mode & 0o777
        dir_mode = oct(mode_bits)
        dir_mode_ok = (mode_bits & 0o077) == 0

    state_files: dict[str, Any] = {}
    files_ok = True
    file_names = [
        "state.json",
        "lock",
        "chrome.log",
        "supervisor.log",
        "active_target",
        "pending-login.json",
        "session-cookies.json",
        "handoff.json",
        "devtools-auth.json",
    ]
    if is_windows and directory.exists():
        file_names.extend(["chrome.log.1", "supervisor.log.1", "cache"])
        present = [name for name in file_names if (directory / name).exists()]
        acl = _windows_acl_checks(directory, [".", *present])
        dir_mode = "windows-acl" if acl else "windows-acl-unverified"
        dir_mode_ok = acl.get(".", False)
    else:
        acl = {}
    for file_name in file_names:
        file_path = directory / file_name
        if not file_path.exists():
            state_files[file_name] = {
                "path": str(file_path),
                "exists": False,
                "mode": None,
                "ok": True,
            }
            continue
        if is_windows:
            file_ok = acl.get(file_name, False)
            files_ok = files_ok and file_ok
            state_files[file_name] = {
                "path": str(file_path),
                "exists": True,
                "mode": dir_mode,
                "ok": file_ok,
            }
            continue
        file_mode = file_path.stat().st_mode & 0o777
        file_ok = file_mode == state.FILE_MODE
        files_ok = files_ok and file_ok
        state_files[file_name] = {
            "path": str(file_path),
            "exists": True,
            "mode": oct(file_mode),
            "ok": file_ok,
        }

    mcp_bin = os.environ.get("CHROME_CDP_MCP_BIN")
    npx_path = shutil.which("npx")
    mcp_bin_executable: bool | None = None
    if mcp_bin:
        expanded = Path(mcp_bin).expanduser()
        mcp_bin_executable = expanded.is_file() and os.access(expanded, os.X_OK)
        mcp_ok = mcp_bin_executable
        devtools_ok = mcp_bin_executable
    else:
        # The built-in native server needs no Node, but report devtools availability.
        mcp_ok = True
        devtools_ok = npx_path is not None

    cli_info = mcp_config.resolve_self_command()

    report: dict[str, Any] = {
        "version": __version__,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "instance": settings.name,
        "cli": {
            "path": cli_info.executable,
            "argv": cli_info.argv,
            "in_service_path": cli_info.in_service_path,
            "ephemeral": cli_info.ephemeral,
            "warning": cli_info.warning,
        },
        "chrome": {
            "ok": chrome_ok,
            "path": chrome_path,
            "version": chrome_version,
            "error": chrome_error,
        },
        "server": {
            "running": live,
            "pid": current.pid if live and current else None,
            "url": attach.redact_url(current.endpoint_url) if live and current else None,
            "browser": info.get("Browser") if live and info else None,
        },
        "port": {
            "ok": port_ok,
            "bind": port_bind,
            "port": port_number,
        },
        "attach": (
            {"url": attach.redact_url(settings.attach_url), "ok": port_ok}
            if settings.attach_url is not None
            else None
        ),
        "state_dir": {
            "path": str(directory),
            "exists": directory.exists(),
            "mode": dir_mode,
            "ok": dir_mode_ok,
        },
        "state_files": state_files,
        "mcp": {
            "ok": mcp_ok,
            "native_ok": True,
            "devtools_ok": devtools_ok,
            "mcp_bin": mcp_bin,
            "mcp_bin_executable": mcp_bin_executable,
            "npx": npx_path,
        },
    }

    overall_ok = chrome_ok and port_ok and dir_mode_ok and files_ok and mcp_ok
    if as_json:
        print(json.dumps(report, indent=2))
        return 0 if overall_ok else 1

    print(f"chrome-cdp   {__version__} (Python {platform.python_version()})")
    if cli_info.ephemeral:
        print(
            f"cli          {cli_info.executable} "
            "(ephemeral cache; install with `uv tool install chrome-cdp`)"
        )
    elif not cli_info.in_service_path:
        print(
            f"cli          {cli_info.executable} "
            "(outside default service PATH; use full path in MCP configs)"
        )
    else:
        print(f"cli          ok ({cli_info.executable})")
    if settings.attach_url is not None:
        print("chrome       external (attach mode)")
    elif chrome_ok:
        print(f"chrome       ok ({chrome_version or chrome_path})")
    else:
        print(f"chrome       FAIL ({chrome_error})")
    if live and current:
        pid_label = "-" if current.attached else str(current.pid)
        shown_ep = attach.redact_url(current.endpoint_url)
        print(f"server       running (pid {pid_label}, {shown_ep})")
    else:
        print("server       stopped")
    if settings.attach_url is not None:
        shown_att = attach.redact_url(settings.attach_url)
        print(f"attach       {'ok' if port_ok else 'FAIL'} ({shown_att})")
    print(f"port         {'ok' if port_ok else 'IN USE'} ({port_bind}:{port_number})")
    if is_windows and dir_mode:
        if not acl:
            perm_label = "WARN (could not read Windows ACLs, check PowerShell and permissions)"
        elif not dir_mode_ok:
            perm_label = "WARN (other accounts have access, restrict Windows ACLs)"
        else:
            perm_label = "ok (Windows ACLs)"
    else:
        perm_label = f"ok ({dir_mode})" if dir_mode else "not created yet"
        if not dir_mode_ok:
            perm_label = f"WARN ({dir_mode}, expected 0o700)"
    print(f"state_dir    {perm_label}  {directory}")
    bad_files = [name for name, meta in state_files.items() if not meta["ok"]]
    present_files = [name for name, meta in state_files.items() if meta["exists"]]
    if bad_files and is_windows:
        print(f"state_files  WARN (check Windows ACLs on {', '.join(bad_files)})")
    elif bad_files:
        print(f"state_files  WARN (expected 0600: {', '.join(bad_files)})")
    elif present_files and is_windows:
        print(f"state_files  ok ({len(present_files)} file(s), Windows ACLs)")
    elif present_files:
        print(f"state_files  ok ({len(present_files)} private file(s))")
    else:
        print("state_files  not created yet")
    if mcp_bin:
        print(f"mcp_bin      {'ok' if mcp_bin_executable else 'FAIL (not executable)'} ({mcp_bin})")
    elif npx_path:
        print(f"npx          ok ({npx_path})")
    else:
        print("npx          not found (native MCP still available)")
    return 0 if overall_ok else 1
