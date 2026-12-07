"""MCP stdio bridge command."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from .. import server
from . import common


def build_mcp_argv(args: argparse.Namespace, endpoint_url: str) -> tuple[str, list[str]]:
    """Build ``(executable, argv)`` for ``chrome-devtools-mcp``."""
    extra_mcp = list(getattr(args, "mcp_args", None) or [])
    if extra_mcp and extra_mcp[0] == "--":
        extra_mcp = extra_mcp[1:]

    flags = ["--browserUrl", endpoint_url]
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
        raise server.ServerError("npx not found in PATH; install Node.js or set CHROME_CDP_MCP_BIN")
    package = (
        getattr(args, "mcp_package", None)
        or os.environ.get("CHROME_CDP_MCP_PACKAGE")
        or common.DEFAULT_MCP_PACKAGE
    )
    return npx, [npx, "-y", package, *flags]


def cmd_mcp(args: argparse.Namespace) -> int:
    try:
        settings = common.resolve_settings(args)
        record, _, _ = common.ensure_detached(settings)
        exe, argv = build_mcp_argv(args, record.endpoint_url)
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    os.execv(exe, argv)
    return 0
