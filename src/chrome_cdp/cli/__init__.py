"""Command line interface package for chrome-cdp."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys

from .. import __version__
from . import common, guide, lifecycle, mcp_cmd, mcp_config, page, supervisor, tabs, viewer

DEFAULT_PORT = common.DEFAULT_PORT
DEFAULT_BIND = common.DEFAULT_BIND
DEFAULT_MCP_PACKAGE = common.DEFAULT_MCP_PACKAGE
RunSettings = common.RunSettings


def add_name_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--name", help="instance name (default: $CHROME_CDP_NAME or 'default')")


def add_run_flags(parser: argparse.ArgumentParser) -> None:
    add_name_flag(parser)
    parser.add_argument("--port", type=int, help="CDP port (default: 9222; 0 for ephemeral)")
    parser.add_argument("--bind", help="listen address (default: 127.0.0.1)")
    parser.add_argument("--headed", action="store_true", help="show the Chrome browser window")
    parser.add_argument("--headless", action="store_true", help="force headless mode")
    parser.add_argument("--profile", help="Chrome --user-data-dir path")
    parser.add_argument("--chrome", help="Chrome/Chromium executable path")
    gpu_group = parser.add_mutually_exclusive_group()
    gpu_group.add_argument(
        "--gpu", dest="gpu", action="store_true", default=None, help="enable GPU"
    )
    gpu_group.add_argument("--no-gpu", dest="gpu", action="store_false", help="disable GPU")
    parser.add_argument(
        "--extension",
        action="append",
        default=[],
        help="load unpacked Chrome extension directory (repeatable)",
    )
    parser.add_argument("--proxy", help="proxy server URL (e.g. http://127.0.0.1:7890)")
    parser.add_argument(
        "--attach",
        nargs="?",
        const="",
        metavar="URL",
        help=(
            "attach to an existing CDP endpoint instead of launching Chrome "
            "(default: http://127.0.0.1:<port>)"
        ),
    )
    parser.add_argument("--viewport", help="window size WIDTHxHEIGHT (e.g. 1280x800)")
    parser.add_argument("--user-agent", help="override User-Agent string")
    parser.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="extra Chrome flag in --switch=value form (repeatable)",
    )
    parser.add_argument(
        "--supervise",
        action="store_true",
        help="run a detached supervisor daemon for Chrome",
    )
    parser.add_argument(
        "--auto-restart",
        action="store_true",
        help="automatically restart Chrome with backoff on crash",
    )
    parser.add_argument(
        "--max-memory",
        type=int,
        metavar="MB",
        help="restart Chrome when process-group RSS exceeds MB",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-cdp",
        description="Supervise local Chrome instances over CDP.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--name",
        dest="global_name",
        help="instance name (default: $CHROME_CDP_NAME or 'default')",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    start_p = sub.add_parser("start", help="launch the CDP server")
    start_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(start_p)
    start_p.add_argument("--console", action="store_true", help="run Chrome in the foreground")
    start_p.set_defaults(func=lifecycle.cmd_start)

    stop_p = sub.add_parser("stop", help="stop the server")
    stop_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(stop_p)
    stop_p.add_argument("--all", action="store_true", help="stop every known instance")
    stop_p.set_defaults(func=lifecycle.cmd_stop)

    ls_p = sub.add_parser("ls", aliases=["list"], help="list managed Chrome instances")
    ls_p.add_argument("--json", action="store_true", help="emit JSON output")
    ls_p.set_defaults(func=lifecycle.cmd_ls)

    rm_p = sub.add_parser("rm", help="remove a named instance and its profile directory")
    rm_p.add_argument("instance", help="named instance to remove")
    rm_p.add_argument("-f", "--force", action="store_true", help="stop if running before removal")
    rm_p.set_defaults(func=lifecycle.cmd_rm)

    login_p = sub.add_parser(
        "login",
        help="open a headed window for manual login/2FA, then resume headless",
    )
    login_p.add_argument("url", nargs="?", help="optional URL to open in the headed window")
    add_run_flags(login_p)
    login_p.add_argument(
        "--no-resume",
        action="store_true",
        help="leave the instance stopped after the login window closes",
    )
    login_p.add_argument(
        "--keep-headed",
        action="store_true",
        help="resume in a headed window (for sites that reject headless sessions)",
    )
    login_p.add_argument(
        "--isolated",
        action="store_true",
        help="log in inside an isolated BrowserContext and leave the profile untouched",
    )
    login_p.add_argument(
        "--save",
        action="store_true",
        help="merge a pending isolated login into the default profile after confirmation",
    )
    login_p.add_argument(
        "--yes",
        action="store_true",
        help="confirm `login --save` non-interactively (use only after the user agrees)",
    )
    login_p.set_defaults(func=lifecycle.cmd_login)

    restart_p = sub.add_parser("restart", help="stop and re-launch preserving prior flags")
    restart_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(restart_p)
    restart_p.set_defaults(func=lifecycle.cmd_restart)

    status_p = sub.add_parser("status", help="show server state")
    status_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(status_p)
    status_p.add_argument("--json", action="store_true", help="emit JSON output")
    status_p.set_defaults(func=lifecycle.cmd_status)

    url_p = sub.add_parser("url", help="print the CDP endpoint")
    url_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(url_p)
    url_p.add_argument("--ws", action="store_true", help="print WebSocket debugger URL")
    url_p.set_defaults(func=lifecycle.cmd_url)

    logs_p = sub.add_parser("logs", help="show Chrome logs")
    logs_p.add_argument("instance", nargs="?", help="optional instance name")
    add_name_flag(logs_p)
    logs_p.add_argument("-n", "--lines", type=int, default=50, help="number of lines to display")
    logs_p.add_argument("-f", "--follow", action="store_true", help="stream appended lines")
    logs_p.set_defaults(func=lifecycle.cmd_logs)

    doctor_p = sub.add_parser("doctor", help="check Chrome, state, port, and MCP tooling")
    doctor_p.add_argument("instance", nargs="?", help="optional instance name")
    add_run_flags(doctor_p)
    doctor_p.add_argument("--json", action="store_true", help="emit JSON output")
    doctor_p.set_defaults(func=lifecycle.cmd_doctor)

    tabs.register_tabs_parser(sub)
    viewer.register_viewer_parsers(sub)

    guide_p = sub.add_parser("guide", help="print the agent workflow guide")
    guide_p.set_defaults(func=guide.cmd_guide)

    mcp_p = sub.add_parser(
        "mcp",
        help="serve MCP on stdio (--native/--slim zero-Node, or --devtools chrome-devtools-mcp)",
    )
    add_run_flags(mcp_p)
    mode_group = mcp_p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--native",
        action="store_true",
        help="use built-in zero-Node MCP server (12 tools)",
    )
    mode_group.add_argument(
        "--slim",
        action="store_true",
        help="use built-in zero-Node MCP server (4 minimal tools)",
    )
    mode_group.add_argument(
        "--devtools",
        action="store_true",
        help="bridge upstream chrome-devtools-mcp via npx / CHROME_CDP_MCP_BIN",
    )
    mcp_p.add_argument("--mcp-package", help="npm package spec for chrome-devtools-mcp")
    mcp_p.add_argument("--usage-statistics", action="store_true")
    mcp_p.add_argument("--performance-crux", action="store_true")
    config_group = mcp_p.add_mutually_exclusive_group()
    config_group.add_argument(
        "--print-config",
        choices=mcp_config.PRINT_CONFIG_CLIENTS,
        metavar="CLIENT",
        help="print an MCP setup command or JSON config using the absolute CLI path",
    )
    config_group.add_argument(
        "--install",
        choices=mcp_config.INSTALL_CLIENTS,
        metavar="CLIENT",
        help="register chrome-cdp in an MCP client CLI using the absolute CLI path",
    )
    mcp_p.add_argument(
        "--dry-run",
        action="store_true",
        help="with --install, print the registration command without running it",
    )
    mcp_p.add_argument("mcp_args", nargs=argparse.REMAINDER)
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
