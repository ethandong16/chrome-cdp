"""Command line: start / stop / status / url.

``start``  — launch headless Chrome in the background (or --console foreground)
``stop``   — shut it down
``status`` — show whether it is up and the endpoint to put in Playwright
``url``    — print the endpoint only, for shell composition
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import server, state

DEFAULT_PORT = 9222
DEFAULT_BIND = "127.0.0.1"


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


def cmd_start(args: argparse.Namespace) -> int:
    directory, state_path, log_path = _state_paths()
    settings = _settings(args)

    with state.locked(directory) as acquired:
        if not acquired:
            current = state.State.load(state_path)
            if current and current.alive():
                print(f"already running (pid {current.pid}) at {current.endpoint}")
            else:
                print("another start is in progress", file=sys.stderr)
                return 1
            return 0

        existing = state.State.load(state_path)
        if existing and existing.alive() and server.endpoint_alive(existing.port):
            print(f"already running (pid {existing.pid}) at {existing.endpoint}")
            return 0

        try:
            chrome = server.find_chrome(settings["chrome"])
        except server.ServerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        port = settings["port"]
        if port == 0:
            port = server.free_port()
        elif not server.port_available(port, settings["bind"]):
            print(f"error: port {port} is already in use", file=sys.stderr)
            return 1

        profile = settings["profile"] or directory / "chrome-profile"
        flags = server.compose_flags(
            chrome=chrome,
            port=port,
            bind=settings["bind"],
            user_data_dir=profile,
            headless=settings["headless"],
            extra_args=settings["extra"],
        )

        if args.console:
            return _run_foreground(flags, settings, port, directory, state_path, log_path)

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
            chrome=chrome,
        )
        current.save(state_path)
        print(f"listening on {current.endpoint_url}")
        print(f"browser    {info['Browser']}")
        return 0


def _run_foreground(
    flags: list[str],
    settings: dict,
    port: int,
    directory: Path,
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
        user_data_dir=str(settings["profile"] or directory / "chrome-profile"),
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
        print(f"stale state (pid {current.pid} gone) — run `chrome-cdp start`")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-cdp",
        description="Headless Chrome exposed over the DevTools Protocol.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="launch the headless CDP server")
    start.add_argument("--port", type=int, help=f"default {DEFAULT_PORT}, 0 = any free")
    start.add_argument("--bind", help=f"default {DEFAULT_BIND}")
    start.add_argument("--console", action="store_true", help="run in the foreground")
    start.add_argument("--headed", action="store_true", help="show the browser window")
    start.add_argument("--profile", help="Chrome --user-data-dir to reuse")
    start.add_argument("--chrome", help="explicit browser binary")
    start.set_defaults(func=cmd_start)

    stop = sub.add_parser("stop", help="stop the server")
    stop.set_defaults(func=cmd_stop)

    status = sub.add_parser("status", help="show server state")
    status.set_defaults(func=cmd_status)

    url = sub.add_parser("url", help="print the CDP endpoint")
    url.set_defaults(func=cmd_url)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
