"""MCP stdio command supporting built-in native/slim servers and chrome-devtools-mcp."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import server, state
from . import common, mcp_config, supervisor


def build_mcp_argv(args: argparse.Namespace, endpoint_url: str) -> tuple[str, list[str]]:
    """Build ``(executable, argv)`` for upstream ``chrome-devtools-mcp``."""
    extra_mcp = list(getattr(args, "mcp_args", None) or [])
    if extra_mcp and extra_mcp[0] == "--":
        extra_mcp = extra_mcp[1:]

    endpoint_flag = (
        "--wsEndpoint" if endpoint_url.startswith(("ws://", "wss://")) else "--browserUrl"
    )
    flags = [endpoint_flag, endpoint_url]
    if not getattr(args, "usage_statistics", False):
        flags.append("--no-usage-statistics")
    if not getattr(args, "performance_crux", False):
        flags.append("--no-performance-crux")
    flags.extend(extra_mcp)

    local_bin = os.environ.get("CHROME_CDP_MCP_BIN")
    if local_bin:
        resolved = str(Path(local_bin).expanduser())
        if not (os.path.isfile(resolved) and os.access(resolved, os.X_OK)):
            raise server.ServerError(f"CHROME_CDP_MCP_BIN is not executable: {resolved}")
        return resolved, [resolved, *flags]

    npx = shutil.which("npx")
    if not npx:
        raise server.ServerError(
            "npx not found in PATH (background services such as systemd/launchd do not "
            "inherit shell PATH); install Node.js, set CHROME_CDP_MCP_BIN, or use "
            "--native / --slim"
        )
    package = (
        getattr(args, "mcp_package", None)
        or os.environ.get("CHROME_CDP_MCP_PACKAGE")
        or common.DEFAULT_MCP_PACKAGE
    )
    return npx, [npx, "-y", package, *flags]


def resolve_backend(args: argparse.Namespace) -> str:
    """Return ``'slim'``, ``'native'``, or ``'devtools'``."""
    if getattr(args, "slim", False):
        return "slim"
    if getattr(args, "native", False):
        return "native"
    if getattr(args, "devtools", False):
        return "devtools"
    if os.environ.get("CHROME_CDP_MCP_BIN") or shutil.which("npx"):
        return "devtools"
    return "native"


def _ensure_instance(settings: common.RunSettings, *, warn_mismatch: bool = True) -> state.State:
    """Ensure Chrome is running, routing supervisor flags to the detached daemon."""
    if not settings.attach_url and settings.needs_supervisor:
        _, state_path, _ = common.state_paths(settings.name)
        current = state.State.load(state_path)
        live, _ = common.is_live(current)
        if live and current is not None:
            if warn_mismatch:
                common.warn_if_mismatched(current, settings)
            return current
        record, _ = supervisor.launch_detached_supervisor(settings)
        return record
    record, _, _ = common.ensure_detached(settings, warn_mismatch=warn_mismatch)
    return record


def cmd_mcp(args: argparse.Namespace) -> int:
    dry_run = bool(getattr(args, "dry_run", False))
    print_client = getattr(args, "print_config", None)
    install_client = getattr(args, "install", None)
    if dry_run and not install_client:
        print("error: --dry-run can only be used with --install", file=sys.stderr)
        return 1

    try:
        settings = common.resolve_settings(args)
        backend = resolve_backend(args)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if print_client or install_client:
        invocation = mcp_config.resolve_self_command()
        server_argv, mode = mcp_config.build_mcp_server_argv(args, settings, invocation)
        if invocation.warning:
            print(f"warning: {invocation.warning}", file=sys.stderr)
        if mode == "devtools":
            dev_warn = mcp_config.devtools_path_warning()
            if dev_warn:
                print(f"warning: {dev_warn}", file=sys.stderr)
        if print_client:
            print(mcp_config.format_client_config(str(print_client), server_argv))
            return 0
        return mcp_config.install_mcp_client(str(install_client), server_argv, dry_run=dry_run)

    if backend in ("native", "slim"):
        from .. import mcp_native

        ensured = False

        def _ensure() -> tuple[state.State, Path]:
            nonlocal ensured
            if settings.attach_url:
                record, _, _ = common.ensure_attached(
                    settings, warn_mismatch=not ensured, keep_connection=srv.keep_browser_connection
                )
            else:
                record = _ensure_instance(settings, warn_mismatch=not ensured)
            ensured = True
            directory, _, _ = common.state_paths(settings.name)
            return record, directory

        srv = mcp_native.NativeMCPServer(_ensure, slim=(backend == "slim"))
        return srv.serve()

    try:
        record = _ensure_instance(settings)
        exe, argv = build_mcp_argv(args, record.endpoint_url)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if sys.platform == "win32":
        return subprocess.run(argv, check=False).returncode
    os.execv(exe, argv)
    return 0
