"""Process supervisor loop: crash auto-restart, RSS memory watchdog, and log rotation."""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
import time
from typing import Any

from .. import server, session, state
from . import common

_LOG_ROTATE_INTERVAL_S = 30.0
_MEMORY_CHECK_INTERVAL_S = 5.0
_COOKIE_SNAPSHOT_INTERVAL_S = 30.0
_ENDPOINT_CHECK_INTERVAL_S = 5.0
_STABLE_UPTIME_RESET_S = 60.0
_BACKOFF_INITIAL_S = 0.5
_BACKOFF_MAX_S = 30.0
_CRASH_CLEANUP_TIMEOUT_S = 1.0
_DETACHED_SHUTDOWN_LOCK_TIMEOUT_S = 0.5


def settings_to_supervisor_argv(settings: common.RunSettings) -> list[str]:
    """Serialize ``RunSettings`` into argv for the hidden ``_supervise`` command."""
    argv = [
        sys.executable,
        "-m",
        "chrome_cdp.cli",
        "_supervise",
        "--name",
        settings.name,
        "--port",
        str(settings.port),
        "--bind",
        settings.bind,
    ]
    argv.append("--headless" if settings.headless else "--headed")
    if settings.profile is not None:
        argv += ["--profile", str(settings.profile)]
    if settings.chrome is not None:
        argv += ["--chrome", settings.chrome]
    if settings.gpu is True:
        argv.append("--gpu")
    elif settings.gpu is False:
        argv.append("--no-gpu")
    for ext in settings.extensions:
        argv += ["--extension", ext]
    if settings.proxy is not None:
        argv += ["--proxy", settings.proxy]
    if settings.viewport is not None:
        argv += ["--viewport", settings.viewport]
    if settings.user_agent is not None:
        argv += ["--user-agent", settings.user_agent]
    if settings.auto_restart:
        argv.append("--auto-restart")
    if settings.max_memory_mb is not None:
        argv += ["--max-memory", str(settings.max_memory_mb)]
    for item in settings.extra:
        argv.append(f"--extra-arg={item}")
    return argv


def launch_detached_supervisor(
    settings: common.RunSettings,
    *,
    timeout: float = 25.0,
) -> tuple[state.State, dict[str, str]]:
    """Launch a background supervisor daemon and wait until Chrome is ready."""
    directory, state_path, _ = common.state_paths(settings.name)
    sup_log = directory / "supervisor.log"
    prev = state.State.load(state_path)
    prev_sup_pid = prev.supervisor_pid if prev is not None else None
    prev_started_at = prev.started_at if prev is not None else None
    argv = settings_to_supervisor_argv(settings)
    sup_pid = server.launch(argv, sup_log, max_log_bytes=server.max_log_bytes_from_env())

    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            current = state.State.load(state_path)
            if not server.alive(sup_pid):
                if (
                    current is not None
                    and current.supervisor_pid is not None
                    and (
                        current.supervisor_pid != prev_sup_pid
                        or current.started_at != prev_started_at
                    )
                    and current.supervisor_alive()
                    and server.owns_supervisor_process(current.supervisor_pid, settings.name)
                ):
                    live, info = common.is_live(current)
                    if live and info is not None:
                        return current, info
                raise server.ServerError(
                    f"supervisor (pid {sup_pid}) exited during startup; see {sup_log}"
                )
            if current is not None and current.supervisor_pid is not None:
                same_sup = current.supervisor_pid == sup_pid
                # On Windows, a virtualenv python.exe launcher shim spawns the real
                # Python child under a different PID, so os.getpid() inside _supervise
                # differs from the shim PID returned by server.launch().
                if (
                    not same_sup
                    and sys.platform == "win32"
                    and (
                        current.supervisor_pid != prev_sup_pid
                        or current.started_at != prev_started_at
                    )
                    and server.alive(current.supervisor_pid)
                    and server.owns_supervisor_process(current.supervisor_pid, settings.name)
                ):
                    same_sup = True
                if same_sup:
                    live, info = common.is_live(current)
                    if live and info is not None:
                        return current, info
            time.sleep(0.15)
        raise server.ServerError(
            f"supervised Chrome for {settings.name!r} did not become ready within {timeout:.0f}s"
        )
    except BaseException:
        if server.alive(sup_pid) and server.owns_supervisor_process(sup_pid, settings.name):
            server.stop(sup_pid, supervisor_name=settings.name)
        raise


def supervise_loop(
    settings: common.RunSettings,
    *,
    record_supervisor_pid: bool = False,
    quiet: bool = False,
) -> int:
    """Supervise Chrome in the current process until exit or SIGINT/SIGTERM."""
    directory, state_path, log_path = common.state_paths(settings.name)
    sup_pid = os.getpid() if record_supervisor_pid else None
    max_log_bytes = server.max_log_bytes_from_env()
    stopping = False

    def _on_signal(_signum: int, _frame: Any) -> None:
        nonlocal stopping
        stopping = True

    prev_int = signal.signal(signal.SIGINT, _on_signal)
    prev_term = signal.signal(signal.SIGTERM, _on_signal)

    record: state.State | None = None
    restart_count = 0
    backoff_s = _BACKOFF_INITIAL_S
    mem_breaches = 0
    active_settings = settings
    cookie_snapshot: list[dict[str, Any]] = []

    def _log(msg: str) -> None:
        if not quiet:
            print(msg, file=sys.stderr, flush=True)

    try:
        while not stopping:
            try:
                with state.locked(directory) as acquired:
                    if not acquired:
                        raise server.ServerError("timed out waiting for chrome-cdp lock")
                    existing = state.State.load(state_path)
                    if restart_count:
                        # A stop or a replacement during backoff cancels this restart.
                        if existing != record:
                            return 0
                    else:
                        live, info = common.is_live(existing)
                        if live and existing is not None and info is not None:
                            common.warn_if_mismatched(existing, active_settings)
                            if not quiet:
                                common.print_running_summary(existing, info, reused=True)
                            return 0
                        if existing is not None:
                            common.cleanup_dead_or_hung(existing)
                            state_path.unlink(missing_ok=True)
                    record, info = common.launch_and_record(
                        active_settings,
                        directory,
                        state_path,
                        log_path,
                        supervisor_pid=sup_pid,
                        restart_count=restart_count,
                    )
            except server.ServerError as exc:
                _log(f"[supervisor] launch failed: {exc}")
                if not active_settings.auto_restart or restart_count == 0:
                    common.tail_to_stream(log_path)
                    return 1
                _sleep_interruptible(backoff_s, lambda: stopping)
                backoff_s = min(_BACKOFF_MAX_S, backoff_s * 2.0)
                continue

            # Once Chrome picked an ephemeral port, keep reusing that port across restarts.
            if active_settings.port == 0 and record.port > 0:
                active_settings = common.RunSettings(
                    **{**active_settings.__dict__, "port": record.port}
                )

            if restart_count > 0 and cookie_snapshot:
                try:
                    restored = session.reinject_session_cookies(
                        cookie_snapshot, record.port, record.bind
                    )
                except session.SessionCookieError as exc:
                    _log(f"[supervisor] session cookie restore failed: {exc}")
                else:
                    _log(f"[supervisor] restored {restored} session-only cookie(s)")

            if restart_count == 0 and not quiet:
                common.print_running_summary(record, info)
            else:
                _log(
                    f"[supervisor] restarted {record.name!r} "
                    f"(pid {record.pid}, port {record.port}, restarts={restart_count})"
                )

            launched_mono = time.monotonic()
            last_rotate = launched_mono
            last_mem_check = launched_mono
            last_cookie_check = launched_mono
            last_endpoint_check = launched_mono
            mem_breaches = 0
            restart_reason: str | None = None

            while not stopping:
                now = time.monotonic()
                if not server.alive(record.pid):
                    restart_reason = "exited unexpectedly"
                    break

                if now - launched_mono >= _STABLE_UPTIME_RESET_S:
                    backoff_s = _BACKOFF_INITIAL_S

                if now - last_endpoint_check >= _ENDPOINT_CHECK_INTERVAL_S:
                    last_endpoint_check = now
                    if (
                        record.port > 0
                        and server.endpoint_alive(record.port, bind=record.bind) is None
                    ):
                        restart_reason = "CDP endpoint became unresponsive"
                        break

                if now - last_rotate >= _LOG_ROTATE_INTERVAL_S:
                    server.rotate_log_inplace(log_path, max_bytes=max_log_bytes)
                    last_rotate = now

                if now - last_cookie_check >= _COOKIE_SNAPSHOT_INTERVAL_S:
                    last_cookie_check = now
                    if record.port > 0:
                        with contextlib.suppress(session.SessionCookieError):
                            cookie_snapshot = session.capture_session_cookies(
                                record.port, record.bind, timeout=2.0
                            )

                if (
                    active_settings.max_memory_mb is not None
                    and now - last_mem_check >= _MEMORY_CHECK_INTERVAL_S
                ):
                    last_mem_check = now
                    rss_kb = server.process_group_rss_kb(record.pid)
                    limit_kb = active_settings.max_memory_mb * 1024
                    if rss_kb is not None and rss_kb > limit_kb:
                        mem_breaches += 1
                        if mem_breaches >= 2:
                            rss_mb = rss_kb / 1024.0
                            restart_reason = (
                                f"RSS {rss_mb:.0f}MiB exceeded limit "
                                f"{active_settings.max_memory_mb}MiB"
                            )
                            try:
                                cookie_snapshot = session.capture_session_cookies(
                                    record.port, record.bind, timeout=2.0
                                )
                            except session.SessionCookieError as exc:
                                _log(f"[supervisor] session cookie capture failed: {exc}")
                            break
                    else:
                        mem_breaches = 0

                time.sleep(0.25)

            if stopping:
                break

            if restart_reason and (
                active_settings.auto_restart or restart_reason.startswith("RSS ")
            ):
                # A console supervisor has no detached PID. `stop` removes its
                # record under this lock, which distinguishes a stop from a crash.
                cleanup_error: server.ServerError | None = None
                with state.locked(directory) as acquired:
                    if not acquired:
                        _log("[supervisor] timed out waiting for the instance lock")
                        return 1
                    if state.State.load(state_path) != record:
                        return 0
                    running = server.alive(record.pid)
                    if running and not server.owns_process(record.pid, record.user_data_dir):
                        _log(f"[supervisor] cannot verify Chrome PID {record.pid}, stopping")
                        return 1
                    try:
                        if sys.platform == "win32" and not running:
                            server.wait_windows_tree(record.pid)
                        elif not running:
                            server.stop(
                                record.pid,
                                timeout=_CRASH_CLEANUP_TIMEOUT_S,
                                profile=record.user_data_dir,
                            )
                        else:
                            server.stop(record.pid, profile=record.user_data_dir)
                        common.wait_for_port_release(record)
                    except server.ServerError as exc:
                        cleanup_error = exc
                restart_count += 1
                if cleanup_error is not None:
                    _log(f"[supervisor] cleanup failed: {cleanup_error}")
                    if not active_settings.auto_restart:
                        return 1
                    _sleep_interruptible(backoff_s, lambda: stopping)
                    backoff_s = min(_BACKOFF_MAX_S, backoff_s * 2.0)
                    continue
                _log(
                    f"[supervisor] Chrome (pid {record.pid}) {restart_reason}; "
                    f"restarting in {backoff_s:.1f}s..."
                )
                if not restart_reason.startswith("RSS "):
                    _sleep_interruptible(backoff_s, lambda: stopping)
                    backoff_s = min(_BACKOFF_MAX_S, backoff_s * 2.0)
                continue
            break
        return 0
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        if record is not None and state_path.exists():
            lock_timeout = (
                _DETACHED_SHUTDOWN_LOCK_TIMEOUT_S if stopping and record_supervisor_pid else 30.0
            )
            with state.locked(directory, timeout=lock_timeout) as acquired:
                if acquired and state.State.load(state_path) == record:
                    if server.alive(record.pid) and server.owns_process(
                        record.pid, record.user_data_dir
                    ):
                        server.stop(record.pid, profile=record.user_data_dir)
                    state_path.unlink(missing_ok=True)


def _sleep_interruptible(seconds: float, should_stop: Any) -> None:
    deadline = time.monotonic() + max(0.0, seconds)
    while not should_stop() and time.monotonic() < deadline:
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def cmd_supervise_internal(args: argparse.Namespace) -> int:
    try:
        settings = common.resolve_settings(args)
    except server.ServerError as exc:
        print(f"[supervisor] error: {exc}", file=sys.stderr)
        return 1
    if settings.attach_url is not None:
        print("[supervisor] error: cannot supervise an attached browser", file=sys.stderr)
        return 1
    return supervise_loop(settings, record_supervisor_pid=True, quiet=False)
