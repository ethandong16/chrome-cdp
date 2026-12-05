"""Command line: start / stop / status / url / mcp.

``start``  launch headless Chrome in the background (or --console foreground)
``stop``   shut it down
``status`` show whether it is up and the endpoint to put in Playwright
``url``    print the endpoint only, for shell composition
``mcp``    run chrome-devtools-mcp over this browser, on stdio
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import shlex
import shutil
import signal
import sys
import time
from pathlib import Path

from . import __version__, server, state

DEFAULT_PORT = 9222
DEFAULT_BIND = "127.0.0.1"
MCP_PACKAGE = "chrome-devtools-mcp@latest"


def _state_paths() -> tuple[Path, Path, Path]:
    directory = state.state_dir()
    return directory, directory / "state.json", directory / "chrome.log"


def _settings(args: argparse.Namespace) -> dict:
    """Resolve flags against ``CHROME_CDP_*`` environment variables."""
    env = os.environ
    port = args.port if args.port is not None else int(env.get("CHROME_CDP_PORT", DEFAULT_PORT))
    bind = args.bind or env.get("CHROME_CDP_BIND", DEFAULT_BIND)
    profile = args.profile or env.get("CHROME_CDP_PROFILE")
    return {
        "port": port,
        "bind": bind,
        "headless": not args.headed,
        "profile": Path(profile).expanduser() if profile else None,
        "chrome": args.chrome or env.get("CHROME_CDP_CHROME"),
        "extra": shlex.split(env.get("CHROME_CDP_ARGS", "")),
    }


# ---- start ---------------------------------------------------------------


def _ensure_detached(settings: dict) -> state.State:
    """Return a live server, starting one if needed.

    Raises ``server.ServerError`` when Chrome cannot start. Safe to call from
    several processes at once: the lock makes the second caller reuse the
    first caller's server.
    """
    directory, state_path, log_path = _state_paths()
    with state.locked(directory) as acquired:
        current = state.State.load(state_path)
        if current and current.alive() and server.endpoint_alive(current.port):
            return current
        if not acquired:
            raise server.ServerError("another start is in progress")
        if current and current.alive() and server.owns_process(
            current.pid, current.user_data_dir
        ):
            # Left over from a crashed run: the pid lives but CDP does not answer.
            server.stop(current.pid)
            state_path.unlink(missing_ok=True)

        chrome = server.find_chrome(settings["chrome"])
        port = settings["port"] or server.free_port()
        if settings["port"] and not server.port_available(port, settings["bind"]):
            raise server.ServerError(f"port {port} is already in use")

        profile = settings["profile"] or directory / "chrome-profile"
        flags = server.compose_flags(
            chrome=chrome,
            port=port,
            bind=settings["bind"],
            user_data_dir=profile,
            headless=settings["headless"],
            extra_args=settings["extra"],
        )
        pid = server.launch(flags, log_path)
        try:
            info = server.wait_ready(port, pid)
        except server.ServerError:
            server.stop(pid)
            raise

        current = state.State(
            pid=pid,
            port=port,
            bind=settings["bind"],
            endpoint=info["webSocketDebuggerUrl"],
            user_data_dir=str(profile),
            log_path=str(log_path),
            chrome=chrome,
        )
        current.save(state_path)
        return current


def cmd_start(args: argparse.Namespace) -> int:
    settings = _settings(args)
    _, _, log_path = _state_paths()

    if args.console:
        directory, state_path, _ = _state_paths()
        try:
            chrome = server.find_chrome(settings["chrome"])
            port = settings["port"] or server.free_port()
            if settings["port"] and not server.port_available(port, settings["bind"]):
                raise server.ServerError(f"port {port} is already in use")
            profile = settings["profile"] or directory / "chrome-profile"
            flags = server.compose_flags(
                chrome=chrome,
                port=port,
                bind=settings["bind"],
                user_data_dir=profile,
                headless=settings["headless"],
                extra_args=settings["extra"],
            )
        except server.ServerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return _run_foreground(flags, settings, port, profile, state_path, log_path)

    try:
        current = _ensure_detached(settings)
    except server.ServerError as exc:
        _tail(log_path)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"listening on {current.endpoint_url}")
    info = server.endpoint_alive(current.port) or {}
    print(f"browser    {info.get('Browser', 'unknown')}")
    return 0


def _run_foreground(
    flags: list[str],
    settings: dict,
    port: int,
    profile: Path,
    state_path: Path,
    log_path: Path,
) -> int:
    pid = server.launch(flags, log_path)
    try:
        info = server.wait_ready(port, pid)
    except server.ServerError as exc:
        server.stop(pid)
        _tail(log_path)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    current = state.State(
        pid=pid,
        port=port,
        bind=settings["bind"],
        endpoint=info["webSocketDebuggerUrl"],
        user_data_dir=str(profile),
        log_path=str(log_path),
        chrome=flags[0],
    )
    current.save(state_path)
    print(f"listening on {current.endpoint_url}  (Ctrl-C to stop)")
    loop = asyncio.new_event_loop()

    def _on_sigterm() -> None:
        raise KeyboardInterrupt

    loop.add_signal_handler(signal.SIGTERM, _on_sigterm)
    try:
        while server.alive(pid):
            loop.run_until_complete(asyncio.sleep(0.5))
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()
        server.stop(pid)
        state_path.unlink(missing_ok=True)
    return 0


def _tail(log_path: Path, lines: int = 15) -> None:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return
    for line in text[-lines:]:
        print(f"  {line}", file=sys.stderr)


# ---- mcp -----------------------------------------------------------------


def cmd_mcp(args: argparse.Namespace) -> int:
    """stdio MCP server: chrome-devtools-mcp attached to our Chrome."""
    settings = _settings(args)
    # The MCP client owns stdout; everything from the launcher goes to stderr.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            current = _ensure_detached(settings)
        except server.ServerError as exc:
            print(f"chrome-cdp: {exc}", file=sys.stderr)
            return 1

    npx = shutil.which("npx")
    if not npx:
        print("chrome-cdp: npx not found in PATH", file=sys.stderr)
        return 1
    argv = [
        npx, "-y", MCP_PACKAGE,
        "--browserUrl", current.endpoint_url,
        "--no-usage-statistics",
        "--no-performance-crux",
    ]
    os.execv(npx, argv)
    return 1  # unreachable


# ---- stop / status / url -------------------------------------------------


def cmd_stop(args: argparse.Namespace) -> int:
    directory, state_path, _ = _state_paths()
    with state.locked(directory) as acquired:
        if not acquired:
            print("a start is in progress", file=sys.stderr)
            return 1
        current = state.State.load(state_path)
        if not current:
            print("not running")
            return 0
        if current.alive() and server.owns_process(current.pid, current.user_data_dir):
            server.stop(current.pid)
        state_path.unlink(missing_ok=True)
        print("stopped")
        return 0


def cmd_status(args: argparse.Namespace) -> int:
    directory, state_path, _ = _state_paths()
    current = state.State.load(state_path)
    if not current:
        print("not running")
        return 1
    info = server.endpoint_alive(current.port)
    if not current.alive() or info is None:
        print(f"stale state (pid {current.pid} gone); run `chrome-cdp start`")
        return 1
    print(f"running     pid {current.pid}")
    print(f"browser     {info['Browser']}")
    print(f"cdp endpoint {current.endpoint_url}")
    print(f"profile     {current.user_data_dir}")
    print(f"log         {current.log_path}")
    return 0


def cmd_url(args: argparse.Namespace) -> int:
    current = state.State.load(_state_paths()[1])
    if not current or not current.alive() or server.endpoint_alive(current.port) is None:
        return 1
    print(current.endpoint_url)
    return 0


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
        description="Headless Chrome exposed over the DevTools Protocol.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="launch the headless CDP server")
    _add_run_flags(start)
    start.add_argument("--console", action="store_true", help="run in the foreground")
    start.set_defaults(func=cmd_start)

    stop = sub.add_parser("stop", help="stop the server")
    stop.set_defaults(func=cmd_stop)

    status = sub.add_parser("status", help="show server state")
    status.set_defaults(func=cmd_status)

    url = sub.add_parser("url", help="print the CDP endpoint")
    url.set_defaults(func=cmd_url)

    mcp = sub.add_parser("mcp", help="serve chrome-devtools-mcp on stdio")
    _add_run_flags(mcp)
    mcp.set_defaults(func=cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
