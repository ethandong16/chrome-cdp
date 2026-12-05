"""Command line: start / stop / restart / status / url / logs / doctor / mcp."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__, server, state

DEFAULT_PORT = 9222
DEFAULT_BIND = "127.0.0.1"
DEFAULT_MCP_PACKAGE = "chrome-devtools-mcp@1.15.0"


@dataclass(frozen=True)
class RunSettings:
    port: int
    bind: str
    headless: bool
    profile: Path | None
    chrome: str | None
    extra: list[str]
    explicit_port: int | None = None
    explicit_bind: str | None = None
    explicit_headed: bool = False
    explicit_profile: Path | None = None
    explicit_chrome: str | None = None


def _state_paths() -> tuple[Path, Path, Path]:
    directory = state.state_dir()
    return directory, directory / "state.json", directory / "chrome.log"


def _settings(args: argparse.Namespace) -> RunSettings:
    """Resolve CLI flags against ``CHROME_CDP_*`` environment variables."""
    env = os.environ
    env_port = env.get("CHROME_CDP_PORT")
    port = args.port if args.port is not None else int(env_port or DEFAULT_PORT)
    bind = args.bind or env.get("CHROME_CDP_BIND") or DEFAULT_BIND
    raw_profile = args.profile or env.get("CHROME_CDP_PROFILE")
    profile = Path(raw_profile).expanduser() if raw_profile else None
    chrome = args.chrome or env.get("CHROME_CDP_CHROME")
    extra = shlex.split(env.get("CHROME_CDP_ARGS", ""))
    return RunSettings(
        port=port,
        bind=bind,
        headless=not args.headed,
        profile=profile,
        chrome=chrome,
        extra=extra,
        explicit_port=args.port,
        explicit_bind=args.bind,
        explicit_headed=bool(args.headed),
        explicit_profile=Path(args.profile).expanduser() if args.profile else None,
        explicit_chrome=args.chrome,
    )


def _warn_if_mismatched(current: state.State, settings: RunSettings) -> None:
    """Warn on stderr when reusing an instance that differs from explicit flags."""
    mismatches: list[str] = []
    if settings.explicit_port not in (None, 0) and settings.explicit_port != current.port:
        mismatches.append(f"--port {settings.explicit_port} (running: {current.port})")
    if settings.explicit_bind and settings.explicit_bind != current.bind:
        mismatches.append(f"--bind {settings.explicit_bind} (running: {current.bind})")
    if settings.explicit_headed and current.headless:
        mismatches.append("--headed (running: headless)")
    if settings.explicit_profile and str(settings.explicit_profile) != current.user_data_dir:
        mismatches.append(
            f"--profile {settings.explicit_profile} (running: {current.user_data_dir})"
        )
    if settings.explicit_chrome and settings.explicit_chrome != current.chrome:
        mismatches.append(f"--chrome {settings.explicit_chrome} (running: {current.chrome})")
    if mismatches:
        joined = ", ".join(mismatches)
        print(
            f"warning: reusing existing instance; ignored {joined}. "
            "Run `chrome-cdp restart` to apply new options, "
            "or set CHROME_CDP_HOME for another instance.",
            file=sys.stderr,
        )


def _is_live(current: state.State | None) -> tuple[bool, dict[str, str] | None]:
    if not current or not current.alive():
        return False, None
    info = server.endpoint_alive(current.port, bind=current.bind)
    if info is None:
        return False, None
    return True, info


# ---- start / restart -----------------------------------------------------


def _launch_and_record(
    settings: RunSettings,
    directory: Path,
    state_path: Path,
    log_path: Path,
) -> tuple[state.State, dict[str, str]]:
    chrome = server.find_chrome(settings.chrome)
    port = settings.port or server.free_port(settings.bind)
    if settings.port and not server.port_available(port, settings.bind):
        raise server.ServerError(f"port {port} on {settings.bind} is already in use")

    profile = settings.profile or directory / "chrome-profile"
    flags = server.compose_flags(
        chrome=chrome,
        port=port,
        bind=settings.bind,
        user_data_dir=profile,
        headless=settings.headless,
        extra_args=settings.extra,
    )
    pid = server.launch(flags, log_path)
    try:
        info = server.wait_ready(port, pid, bind=settings.bind)
    except server.ServerError:
        server.stop(pid)
        raise

    current = state.State(
        pid=pid,
        port=port,
        bind=settings.bind,
        endpoint=info["webSocketDebuggerUrl"],
        user_data_dir=str(profile),
        log_path=str(log_path),
        chrome=chrome,
        headless=settings.headless,
        extra_args=list(settings.extra),
    )
    current.save(state_path)
    return current, info


def _ensure_detached(settings: RunSettings) -> tuple[state.State, dict[str, str], bool]:
    """Return ``(state, version_info, started_new)``, starting Chrome if needed.

    Safe to call concurrently from several processes: the blocking lock makes
    subsequent callers wait for the first start and reuse the running server.
    """
    directory, state_path, log_path = _state_paths()
    with state.locked(directory) as acquired:
        if not acquired:
            raise server.ServerError("timed out waiting for another start/stop to finish")
        current = state.State.load(state_path)
        live, info = _is_live(current)
        if live and current is not None and info is not None:
            _warn_if_mismatched(current, settings)
            return current, info, False

        if current and current.alive() and server.owns_process(current.pid, current.user_data_dir):
            # Left over from a crashed run: the pid lives but CDP does not answer.
            server.stop(current.pid)
        state_path.unlink(missing_ok=True)

        current, info = _launch_and_record(settings, directory, state_path, log_path)
        return current, info, True


def cmd_start(args: argparse.Namespace) -> int:
    settings = _settings(args)
    directory, state_path, log_path = _state_paths()

    if args.console:
        return _run_foreground(settings, directory, state_path, log_path)

    try:
        current, info, _ = _ensure_detached(settings)
    except server.ServerError as exc:
        _tail(log_path)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{'listening':<13}{current.endpoint_url}")
    print(f"{'browser':<13}{info.get('Browser', 'unknown')}")
    return 0


def _run_foreground(
    settings: RunSettings,
    directory: Path,
    state_path: Path,
    log_path: Path,
) -> int:
    try:
        with state.locked(directory) as acquired:
            if not acquired:
                raise server.ServerError("timed out waiting for another start/stop to finish")
            existing = state.State.load(state_path)
            live, _ = _is_live(existing)
            if live and existing is not None:
                raise server.ServerError(
                    f"server already running (pid {existing.pid} on {existing.endpoint_url}); "
                    "run `chrome-cdp stop` first"
                )
            if (
                existing
                and existing.alive()
                and server.owns_process(existing.pid, existing.user_data_dir)
            ):
                server.stop(existing.pid)
            state_path.unlink(missing_ok=True)
            current, _ = _launch_and_record(settings, directory, state_path, log_path)
    except server.ServerError as exc:
        _tail(log_path)
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"listening on {current.endpoint_url}  (Ctrl-C to stop)")
    loop = asyncio.new_event_loop()

    def _on_sigterm() -> None:
        raise KeyboardInterrupt

    loop.add_signal_handler(signal.SIGTERM, _on_sigterm)
    try:
        while server.alive(current.pid):
            loop.run_until_complete(asyncio.sleep(0.5))
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()
        server.stop(current.pid)
        with state.locked(directory, timeout=5.0) as acquired:
            if acquired:
                latest = state.State.load(state_path)
                if latest and latest.pid == current.pid:
                    state_path.unlink(missing_ok=True)
    return 0


def _stop_current() -> bool:
    """Stop the managed server under lock. Returns True if a state existed."""
    directory, state_path, _ = _state_paths()
    with state.locked(directory) as acquired:
        if not acquired:
            raise server.ServerError("timed out waiting for another start/stop to finish")
        current = state.State.load(state_path)
        if not current:
            return False
        if current.alive() and server.owns_process(current.pid, current.user_data_dir):
            server.stop(current.pid)
        state_path.unlink(missing_ok=True)
        return True


def cmd_restart(args: argparse.Namespace) -> int:
    try:
        _stop_current()
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return cmd_start(args)


def _tail(log_path: Path, lines: int = 15, stream: Any = None) -> None:
    target = stream if stream is not None else sys.stderr
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in text[-lines:]:
        print(f"  {line}", file=target)


# ---- mcp -----------------------------------------------------------------


def _build_mcp_argv(args: argparse.Namespace, endpoint_url: str) -> tuple[str, list[str]]:
    """Build ``(executable, argv)`` for the MCP stdio server."""
    extra_mcp_args = list(getattr(args, "mcp_args", []) or [])
    if extra_mcp_args and extra_mcp_args[0] == "--":
        extra_mcp_args = extra_mcp_args[1:]

    flags = ["--browserUrl", endpoint_url]
    if not getattr(args, "usage_statistics", False):
        flags.append("--no-usage-statistics")
    if not getattr(args, "performance_crux", False):
        flags.append("--no-performance-crux")
    flags.extend(extra_mcp_args)

    mcp_bin = os.environ.get("CHROME_CDP_MCP_BIN")
    if mcp_bin:
        resolved = server._resolve_executable(mcp_bin)
        if not resolved:
            raise server.ServerError(f"CHROME_CDP_MCP_BIN is not executable: {mcp_bin}")
        return resolved, [resolved, *flags]

    npx = shutil.which("npx")
    if not npx:
        raise server.ServerError(
            "npx not found in PATH (install Node.js or set CHROME_CDP_MCP_BIN)"
        )
    package = (
        getattr(args, "mcp_package", None)
        or os.environ.get("CHROME_CDP_MCP_PACKAGE")
        or DEFAULT_MCP_PACKAGE
    )
    return npx, [npx, "-y", package, *flags]


def cmd_mcp(args: argparse.Namespace) -> int:
    """Serve ``chrome-devtools-mcp`` on stdio attached to our managed Chrome."""
    settings = _settings(args)
    # The MCP client owns stdout; everything from the launcher goes to stderr.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            current, _, _ = _ensure_detached(settings)
            executable, argv = _build_mcp_argv(args, current.endpoint_url)
        except server.ServerError as exc:
            print(f"chrome-cdp: {exc}", file=sys.stderr)
            return 1

    os.execv(executable, argv)
    return 1  # unreachable


# ---- stop / status / url / logs / doctor ---------------------------------


def cmd_stop(args: argparse.Namespace) -> int:
    try:
        existed = _stop_current()
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("stopped" if existed else "not running")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    _, state_path, _ = _state_paths()
    current = state.State.load(state_path)
    as_json = bool(getattr(args, "json", False))

    if not current:
        if as_json:
            print(json.dumps({"running": False, "state": "stopped"}))
        else:
            print("not running")
        return 1

    live, info = _is_live(current)
    if not live or info is None:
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
                    "pid": current.pid,
                    "browser": info.get("Browser", "unknown"),
                    "url": current.endpoint_url,
                    "ws_url": ws_url,
                    "bind": current.bind,
                    "port": current.port,
                    "headless": current.headless,
                    "chrome": current.chrome,
                    "profile": current.user_data_dir,
                    "log": current.log_path,
                },
                indent=2,
            )
        )
        return 0

    print(f"{'running':<13}pid {current.pid}")
    print(f"{'browser':<13}{info.get('Browser', 'unknown')}")
    print(f"{'endpoint':<13}{current.endpoint_url}")
    print(f"{'websocket':<13}{ws_url}")
    print(f"{'mode':<13}{'headless' if current.headless else 'headed'}")
    print(f"{'profile':<13}{current.user_data_dir}")
    print(f"{'log':<13}{current.log_path}")
    return 0


def cmd_url(args: argparse.Namespace) -> int:
    current = state.State.load(_state_paths()[1])
    live, info = _is_live(current)
    if not live or current is None or info is None:
        return 1
    if getattr(args, "ws", False):
        print(info.get("webSocketDebuggerUrl") or current.endpoint)
    else:
        print(current.endpoint_url)
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    _, _, log_path = _state_paths()
    if not log_path.exists():
        print(f"no log file at {log_path}", file=sys.stderr)
        return 1

    lines = max(1, int(args.lines))
    content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in content[-lines:]:
        print(line)

    if not args.follow:
        return 0

    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(0, os.SEEK_END)
            while True:
                chunk = handle.readline()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                else:
                    time.sleep(0.2)
    except KeyboardInterrupt:
        return 0


def _probe_chrome_version(chrome_path: str) -> str | None:
    try:
        result = subprocess.run(
            [chrome_path, "--version"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or result.stderr).strip()
    return text or None


def cmd_doctor(args: argparse.Namespace) -> int:
    directory, state_path, log_path = _state_paths()
    env = os.environ
    port = int(env.get("CHROME_CDP_PORT") or DEFAULT_PORT)
    bind = env.get("CHROME_CDP_BIND") or DEFAULT_BIND

    chrome_path: str | None = None
    chrome_version: str | None = None
    chrome_error: str | None = None
    try:
        chrome_path = server.find_chrome(env.get("CHROME_CDP_CHROME"))
        chrome_version = _probe_chrome_version(chrome_path)
    except server.ServerError as exc:
        chrome_error = str(exc)

    current = state.State.load(state_path)
    live, info = _is_live(current)
    port_free = server.port_available(port, bind)

    npx_path = shutil.which("npx")
    node_path = shutil.which("node")
    mcp_bin = env.get("CHROME_CDP_MCP_BIN")

    dir_mode: str | None = None
    if directory.exists():
        dir_mode = oct(directory.stat().st_mode & 0o777)

    default_pkg = env.get("CHROME_CDP_MCP_PACKAGE") or DEFAULT_MCP_PACKAGE
    report: dict[str, Any] = {
        "version": __version__,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "chrome": {
            "ok": chrome_path is not None,
            "path": chrome_path,
            "version": chrome_version,
            "error": chrome_error,
        },
        "server": {
            "running": live,
            "pid": current.pid if live and current else None,
            "url": current.endpoint_url if live and current else None,
            "browser": info.get("Browser") if live and info else None,
            "configured_bind": bind,
            "configured_port": port,
            "port_available": port_free,
        },
        "state": {
            "dir": str(directory),
            "exists": directory.exists(),
            "mode": dir_mode,
            "log": str(log_path),
        },
        "mcp": {
            "ok": bool(mcp_bin or npx_path),
            "npx": npx_path,
            "node": node_path,
            "mcp_bin": mcp_bin,
            "default_package": default_pkg,
        },
    }

    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
        return 0 if chrome_path is not None else 1

    print(f"chrome-cdp {__version__} (Python {report['python']}, {report['platform']})")
    if chrome_path:
        ver = f" ({chrome_version})" if chrome_version else ""
        print(f"  [ok]   chrome: {chrome_path}{ver}")
    else:
        print(f"  [fail] chrome: {chrome_error}")

    if live and current:
        print(f"  [ok]   server: running pid {current.pid} at {current.endpoint_url}")
    elif port_free:
        print(f"  [ok]   server: stopped ({bind}:{port} is available)")
    else:
        print(f"  [warn] server: stopped, but {bind}:{port} is already in use")

    if directory.exists():
        print(f"  [ok]   state:  {directory} (mode {dir_mode})")
    else:
        print(f"  [ok]   state:  {directory} (will be created on start)")

    if mcp_bin:
        print(f"  [ok]   mcp:    using CHROME_CDP_MCP_BIN={mcp_bin}")
    elif npx_path:
        print(f"  [ok]   mcp:    npx at {npx_path} (package {default_pkg})")
    else:
        print("  [warn] mcp:    npx not found in PATH (required only for `chrome-cdp mcp`)")

    return 0 if chrome_path is not None else 1


# ---- wiring --------------------------------------------------------------


def _add_run_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", type=int, help=f"default {DEFAULT_PORT}, 0 = any free")
    parser.add_argument("--bind", help=f"default {DEFAULT_BIND}")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    parser.add_argument("--profile", help="Chrome --user-data-dir to reuse")
    parser.add_argument("--chrome", help="explicit browser binary")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-cdp",
        description="Supervised headless Chrome exposed over the DevTools Protocol.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="launch the CDP server")
    _add_run_flags(start)
    start.add_argument("--console", action="store_true", help="run in the foreground")
    start.set_defaults(func=cmd_start)

    stop = sub.add_parser("stop", help="stop the server")
    stop.set_defaults(func=cmd_stop)

    restart = sub.add_parser("restart", help="stop and re-launch the server")
    _add_run_flags(restart)
    restart.add_argument("--console", action="store_true", help="run in the foreground")
    restart.set_defaults(func=cmd_restart)

    status = sub.add_parser("status", help="show server state")
    status.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    status.set_defaults(func=cmd_status)

    url = sub.add_parser("url", help="print the CDP endpoint")
    url.add_argument("--ws", action="store_true", help="print the WebSocket debugger URL")
    url.set_defaults(func=cmd_url)

    logs = sub.add_parser("logs", help="show Chrome logs")
    logs.add_argument("-n", "--lines", type=int, default=50, help="number of trailing lines")
    logs.add_argument("-f", "--follow", action="store_true", help="follow log output")
    logs.set_defaults(func=cmd_logs)

    doctor = sub.add_parser("doctor", help="check Chrome, state, port, and MCP tooling")
    doctor.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    doctor.set_defaults(func=cmd_doctor)

    mcp = sub.add_parser("mcp", help="serve chrome-devtools-mcp on stdio")
    _add_run_flags(mcp)
    mcp.add_argument(
        "--mcp-package",
        help=f"npm package spec for npx (default {DEFAULT_MCP_PACKAGE})",
    )
    mcp.add_argument(
        "--usage-statistics",
        action="store_true",
        help="allow chrome-devtools-mcp usage statistics",
    )
    mcp.add_argument(
        "--performance-crux",
        action="store_true",
        help="allow chrome-devtools-mcp CrUX lookups",
    )
    mcp.add_argument(
        "mcp_args",
        nargs=argparse.REMAINDER,
        help="extra arguments forwarded to chrome-devtools-mcp (prefix with --)",
    )
    mcp.set_defaults(func=cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
