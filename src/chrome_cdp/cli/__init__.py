"""Command line interface package for chrome-cdp."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys

from .. import __version__, server
from . import common, guide, lifecycle, mcp_cmd, mcp_config, page, supervisor, tabs, viewer

DEFAULT_PORT = common.DEFAULT_PORT
DEFAULT_BIND = common.DEFAULT_BIND
DEFAULT_MCP_PACKAGE = common.DEFAULT_MCP_PACKAGE
RunSettings = common.RunSettings


def add_name_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--name",
        help="instance name (default: $CHROME_CDP_NAME or default)",
    )


def add_run_flags(parser: argparse.ArgumentParser) -> None:
    add_name_flag(parser)
    parser.add_argument(
        "--port",
        type=int,
        help="CDP port (default: 9222; use 0 for an ephemeral port)",
    )
    parser.add_argument("--bind", help="listen address (default: 127.0.0.1)")
    parser.add_argument("--headed", action="store_true", help="show the Chrome browser window")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="start Chrome without a visible window",
    )
    parser.add_argument("--profile", help="path to Chrome's --user-data-dir profile directory")
    parser.add_argument("--chrome", help="path to the Chrome, Chromium, Brave, or Edge executable")
    gpu_group = parser.add_mutually_exclusive_group()
    gpu_group.add_argument(
        "--gpu", dest="gpu", action="store_true", default=None, help="turn on GPU acceleration"
    )
    gpu_group.add_argument(
        "--no-gpu", dest="gpu", action="store_false", help="turn off GPU acceleration"
    )
    parser.add_argument(
        "--extension",
        action="append",
        default=[],
        help="load an unpacked Chrome extension directory (repeatable)",
    )
    parser.add_argument(
        "--proxy",
        help="proxy server URL, such as http://127.0.0.1:7890",
    )
    parser.add_argument(
        "--attach",
        nargs="?",
        const="",
        metavar="URL",
        help=(
            "connect to a running CDP endpoint instead of starting Chrome "
            "(accepts PORT, http://, ws://, wss://, or a profile directory)"
        ),
    )
    parser.add_argument(
        "--viewport",
        help="window size in WIDTHxHEIGHT format, such as 1280x800",
    )
    parser.add_argument("--user-agent", help="override the User-Agent header")
    parser.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="extra Chrome flag in --switch=value format (repeatable)",
    )
    parser.add_argument(
        "--supervise",
        action="store_true",
        help="run a background supervisor for Chrome",
    )
    parser.add_argument(
        "--auto-restart",
        action="store_true",
        help="restart Chrome automatically after a crash with exponential backoff",
    )
    parser.add_argument(
        "--max-memory",
        type=int,
        metavar="MB",
        help="restart Chrome when process-group resident memory exceeds MB MiB",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-cdp",
        description="Control and supervise local Chrome instances over CDP.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--name",
        dest="global_name",
        help="instance name (default: $CHROME_CDP_NAME or default)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    start_p = sub.add_parser("start", help="start Chrome or reuse a running instance")
    start_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(start_p)
    start_p.add_argument(
        "--console",
        action="store_true",
        help="run the supervisor in the foreground",
    )
    start_p.set_defaults(func=lifecycle.cmd_start)

    stop_p = sub.add_parser("stop", help="stop a managed browser or disconnect an attached one")
    stop_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(stop_p)
    stop_p.add_argument("--all", action="store_true", help="stop or disconnect all known instances")
    stop_p.set_defaults(func=lifecycle.cmd_stop)

    ls_p = sub.add_parser("ls", aliases=["list"], help="list managed Chrome instances")
    ls_p.add_argument("--json", action="store_true", help="print output as JSON")
    ls_p.set_defaults(func=lifecycle.cmd_ls)

    rm_p = sub.add_parser("rm", help="delete a named instance and its local profile")
    rm_p.add_argument("instance", help="named instance to remove")
    rm_p.add_argument(
        "-f", "--force", action="store_true", help="stop the instance first if it is running"
    )
    rm_p.set_defaults(func=lifecycle.cmd_rm)

    login_p = sub.add_parser(
        "login",
        help="open a visible window for sign-in or two-factor authentication, then resume headless",
    )
    login_p.add_argument("url", nargs="?", help="optional URL to open in the sign-in window")
    add_run_flags(login_p)
    login_p.add_argument(
        "--no-resume",
        action="store_true",
        help="leave the instance stopped after the window closes",
    )
    login_p.add_argument(
        "--keep-headed",
        action="store_true",
        help="resume in a visible window for sites that reject headless sessions",
    )
    login_p.add_argument(
        "--isolated",
        action="store_true",
        help="sign in inside an isolated browser context without changing the profile",
    )
    login_p.add_argument(
        "--save",
        action="store_true",
        help="review and merge a pending isolated sign-in into the default profile",
    )
    login_p.add_argument(
        "--yes",
        action="store_true",
        help="confirm `login --save` noninteractively (use only after the user agrees)",
    )
    login_p.set_defaults(func=lifecycle.cmd_login)

    restart_p = sub.add_parser(
        "restart",
        help="stop and relaunch Chrome with its previous settings",
    )
    restart_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(restart_p)
    restart_p.set_defaults(func=lifecycle.cmd_restart)

    status_p = sub.add_parser("status", help="show the state of an instance")
    status_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(status_p)
    status_p.add_argument("--json", action="store_true", help="print output as JSON")
    status_p.set_defaults(func=lifecycle.cmd_status)

    url_p = sub.add_parser("url", help="print the CDP HTTP or WebSocket endpoint")
    url_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(url_p)
    url_p.add_argument("--ws", action="store_true", help="print the browser WebSocket URL")
    url_p.set_defaults(func=lifecycle.cmd_url)

    logs_p = sub.add_parser("logs", help="show Chrome log output")
    logs_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(logs_p)
    logs_p.add_argument(
        "-n", "--lines", type=int, default=50, help="number of recent lines to print (default: 50)"
    )
    logs_p.add_argument("-f", "--follow", action="store_true", help="follow new log entries")
    logs_p.set_defaults(func=lifecycle.cmd_logs)

    doctor_p = sub.add_parser("doctor", help="check Chrome, state permissions, port, and MCP tools")
    doctor_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(doctor_p)
    doctor_p.add_argument("--json", action="store_true", help="print output as JSON")
    doctor_p.set_defaults(func=lifecycle.cmd_doctor)

    tabs.register_tabs_parser(sub)
    viewer.register_viewer_parsers(sub)

    guide_p = sub.add_parser("guide", help="print the agent workflow guide")
    guide_p.set_defaults(func=guide.cmd_guide)

    mcp_p = sub.add_parser(
        "mcp",
        help="run an MCP server over stdio (--native, --slim, or --devtools)",
    )
    add_run_flags(mcp_p)
    mode_group = mcp_p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--native",
        action="store_true",
        help="run the built-in Python MCP server with all 12 tools",
    )
    mode_group.add_argument(
        "--slim",
        action="store_true",
        help="run the built-in Python MCP server with four core tools",
    )
    mode_group.add_argument(
        "--devtools",
        action="store_true",
        help="bridge chrome-devtools-mcp using npx or CHROME_CDP_MCP_BIN",
    )
    mcp_p.add_argument(
        "--mcp-package",
        help="npm package specification for chrome-devtools-mcp",
    )
    mcp_p.add_argument(
        "--usage-statistics",
        action="store_true",
        help="turn on usage statistics when using --devtools",
    )
    mcp_p.add_argument(
        "--performance-crux",
        action="store_true",
        help="turn on Chrome UX Report lookups when using --devtools",
    )
    config_group = mcp_p.add_mutually_exclusive_group()
    config_group.add_argument(
        "--print-config",
        choices=mcp_config.PRINT_CONFIG_CLIENTS,
        metavar="CLIENT",
        help="print an MCP setup command or JSON configuration using the absolute CLI path",
    )
    config_group.add_argument(
        "--install",
        choices=mcp_config.INSTALL_CLIENTS,
        metavar="CLIENT",
        help="register chrome-cdp in an MCP client using the absolute CLI path",
    )
    mcp_p.add_argument(
        "--dry-run",
        action="store_true",
        help="with --install, print the registration command without running it",
    )
    mcp_p.add_argument(
        "mcp_args",
        nargs=argparse.REMAINDER,
        help="additional arguments forwarded to chrome-devtools-mcp after --",
    )
    mcp_p.set_defaults(func=mcp_cmd.cmd_mcp)

    page.register_page_parsers(sub)

    sup_p = sub.add_parser("_supervise")
    add_run_flags(sup_p)
    sup_p.set_defaults(func=supervisor.cmd_supervise_internal)
    sub.metavar = "{" + ",".join(name for name in sub.choices if name != "_supervise") + "}"

    return parser


def _configure_windows_stdio() -> None:
    """Use UTF-8 on Windows stdio streams so Unicode snapshots and MCP JSON-RPC never fail."""
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding="utf-8", errors="replace")
    if isinstance(sys.stdin, io.TextIOWrapper):
        with contextlib.suppress(OSError, ValueError):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _configure_windows_stdio()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            devnull_fd = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull_fd, sys.stdout.fileno())
            finally:
                os.close(devnull_fd)
        return 0


__all__ = [
    "DEFAULT_BIND",
    "DEFAULT_MCP_PACKAGE",
    "DEFAULT_PORT",
    "RunSettings",
    "build_parser",
    "main",
]
