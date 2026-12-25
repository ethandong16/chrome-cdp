"""Resolve stable CLI paths and format or register MCP client configurations."""

from __future__ import annotations

import argparse
import json
import ntpath
import os
import posixpath
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .. import state
from . import common

DEFAULT_SERVER_NAME = "chrome-cdp"
INSTALL_CLIENTS: tuple[str, ...] = ("opencode", "claude", "codex")
PRINT_CONFIG_CLIENTS: tuple[str, ...] = (
    "opencode",
    "claude",
    "codex",
    "claude-desktop",
    "cursor",
    "json",
)

_LINUX_SERVICE_PATH_DIRS = (
    "/usr/local/sbin",
    "/usr/local/bin",
    "/usr/sbin",
    "/usr/bin",
    "/sbin",
    "/bin",
)
_MACOS_SERVICE_PATH_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
_SCRIPT_NAMES = ("chrome-cdp", "chrome-cdp.exe", "chrome-cdp-script.py")


@dataclass(frozen=True)
class CliInvocation:
    """Resolved CLI invocation prefix suitable for background MCP configs."""

    argv: list[str]
    executable: str
    in_service_path: bool
    ephemeral: bool
    warning: str | None = None


def is_in_service_path(executable: str) -> bool:
    """Return whether ``executable`` resides in the OS default non-interactive service PATH."""
    if sys.platform == "win32":
        parent = ntpath.normpath(ntpath.dirname(executable))
        system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        win_dirs = {
            ntpath.normpath(system_root).lower(),
            ntpath.normpath(ntpath.join(system_root, "System32")).lower(),
        }
        return parent.lower() in win_dirs
    parent = posixpath.normpath(posixpath.dirname(executable))
    if sys.platform == "darwin":
        return parent in _MACOS_SERVICE_PATH_DIRS
    return parent in _LINUX_SERVICE_PATH_DIRS


def is_ephemeral_path(path: str) -> bool:
    """Return True for transient uvx or pipx run cache paths that may be pruned."""
    parts = [part.lower() for part in Path(path).parts]
    if any(part.startswith("archive-v") for part in parts):
        cache = os.environ.get("UV_CACHE_DIR")
        if "uv" in parts or (
            cache and Path(path).is_relative_to(Path(cache).expanduser().absolute())
        ):
            return True
    return "pipx" in parts and any(part in (".cache", "cache") for part in parts)


def _is_executable_file(path_str: str) -> bool:
    return os.path.isfile(path_str) and os.access(path_str, os.X_OK)


def _resolve_candidate_path(raw: str) -> str | None:
    """Resolve an executable path without dereferencing symlinks."""
    if not raw:
        return None
    expanded = os.path.expanduser(raw)
    has_sep = os.path.sep in expanded or (bool(os.path.altsep) and str(os.path.altsep) in expanded)
    if has_sep or os.path.isabs(expanded):
        abs_path = os.path.abspath(expanded)
        if _is_executable_file(abs_path):
            return abs_path
        if sys.platform == "win32":
            found = shutil.which(abs_path)
            if found:
                return os.path.abspath(found)
        return None
    found = shutil.which(expanded)
    return os.path.abspath(found) if found else None


def _find_persistent_cli() -> str | None:
    """Return a non-ephemeral ``chrome-cdp`` executable from ``PATH`` if installed."""
    found = shutil.which("chrome-cdp")
    if not found:
        return None
    abs_path = os.path.abspath(found)
    if _is_executable_file(abs_path) and not is_ephemeral_path(abs_path):
        return abs_path
    return None


def _ephemeral_fallback(ephemeral_path: str) -> CliInvocation:
    persistent = _find_persistent_cli()
    if persistent is not None:
        return CliInvocation(
            argv=[persistent],
            executable=persistent,
            in_service_path=is_in_service_path(persistent),
            ephemeral=False,
            warning=f"running from an ephemeral cache; using installed CLI at {persistent}",
        )
    uvx = shutil.which("uvx")
    if uvx:
        abs_uvx = os.path.abspath(uvx)
        return CliInvocation(
            argv=[abs_uvx, "chrome-cdp"],
            executable=abs_uvx,
            in_service_path=is_in_service_path(abs_uvx),
            ephemeral=True,
            warning=(
                "running from an ephemeral uvx cache; install persistently with "
                "`uv tool install chrome-cdp` for faster startup"
            ),
        )
    return CliInvocation(
        argv=[ephemeral_path],
        executable=ephemeral_path,
        in_service_path=False,
        ephemeral=True,
        warning=(
            "running from an ephemeral cache path that may be pruned; "
            "install persistently with `uv tool install chrome-cdp`"
        ),
    )


def resolve_self_command(
    *,
    argv0: str | None = None,
    python_executable: str | None = None,
) -> CliInvocation:
    """Resolve a stable, absolute CLI command prefix for MCP client configs."""
    raw_argv0 = sys.argv[0] if argv0 is None else argv0
    py_exe = os.path.abspath(
        os.path.expanduser(sys.executable if python_executable is None else python_executable)
    )

    argv0_path = Path(raw_argv0) if raw_argv0 else Path()
    if raw_argv0 and (
        argv0_path.stem.lower() == "chrome-cdp" or argv0_path.name.lower() in _SCRIPT_NAMES
    ):
        candidate = _resolve_candidate_path(raw_argv0)
        if candidate is not None:
            if is_ephemeral_path(candidate):
                return _ephemeral_fallback(candidate)
            return CliInvocation(
                argv=[candidate],
                executable=candidate,
                in_service_path=is_in_service_path(candidate),
                ephemeral=False,
            )

    if is_ephemeral_path(py_exe):
        return _ephemeral_fallback(py_exe)

    sibling_names = ("chrome-cdp.exe", "chrome-cdp") if sys.platform == "win32" else ("chrome-cdp",)
    py_dir = Path(py_exe).parent
    for name in sibling_names:
        sibling = os.path.abspath(str(py_dir / name))
        if _is_executable_file(sibling) and not is_ephemeral_path(sibling):
            return CliInvocation(
                argv=[sibling],
                executable=sibling,
                in_service_path=is_in_service_path(sibling),
                ephemeral=False,
            )

    return CliInvocation(
        argv=[py_exe, "-m", "chrome_cdp.cli"],
        executable=py_exe,
        in_service_path=is_in_service_path(py_exe),
        ephemeral=False,
    )


def build_mcp_server_argv(
    args: argparse.Namespace,
    settings: common.RunSettings,
    invocation: CliInvocation,
) -> tuple[list[str], str]:
    """Build the full ``mcp`` server argv with an explicit mode and explicit flags."""
    if getattr(args, "slim", False):
        mode = "slim"
    elif getattr(args, "devtools", False):
        mode = "devtools"
    else:
        mode = "native"

    argv = [*invocation.argv, "mcp", f"--{mode}"]

    if (
        settings.name != state.DEFAULT_INSTANCE
        or getattr(args, "name", None)
        or getattr(args, "global_name", None)
    ):
        argv += ["--name", settings.name]
    if settings.explicit_port is not None:
        argv += ["--port", str(settings.explicit_port)]
    if settings.explicit_bind is not None:
        argv += ["--bind", settings.explicit_bind]
    if settings.explicit_headed:
        argv.append("--headed")
    if settings.explicit_headless:
        argv.append("--headless")
    if settings.explicit_profile is not None:
        argv += ["--profile", str(settings.explicit_profile)]
    if settings.explicit_chrome is not None:
        argv += ["--chrome", settings.explicit_chrome]
    if settings.explicit_gpu is True:
        argv.append("--gpu")
    elif settings.explicit_gpu is False:
        argv.append("--no-gpu")
    if settings.explicit_extensions:
        for ext in settings.extensions:
            argv += ["--extension", ext]
    if settings.explicit_proxy is not None:
        argv += ["--proxy", settings.explicit_proxy]
    if settings.explicit_viewport is not None:
        argv += ["--viewport", settings.explicit_viewport]
    if settings.explicit_user_agent is not None:
        argv += ["--user-agent", settings.explicit_user_agent]
    if settings.attach_url is not None:
        argv += ["--attach", settings.attach_url]
    if settings.supervise:
        argv.append("--supervise")
    if settings.explicit_auto_restart:
        argv.append("--auto-restart")
    if settings.explicit_max_memory_mb is not None:
        argv += ["--max-memory", str(settings.explicit_max_memory_mb)]
    if settings.explicit_extra:
        for item in list(getattr(args, "extra_arg", None) or []):
            argv.append(f"--extra-arg={item}")

    if mode == "devtools":
        mcp_pkg = getattr(args, "mcp_package", None)
        if mcp_pkg:
            argv += ["--mcp-package", str(mcp_pkg)]
        if getattr(args, "usage_statistics", False):
            argv.append("--usage-statistics")
        if getattr(args, "performance_crux", False):
            argv.append("--performance-crux")
        extra_mcp = list(getattr(args, "mcp_args", None) or [])
        if extra_mcp and extra_mcp[0] == "--":
            extra_mcp = extra_mcp[1:]
        if extra_mcp:
            argv += ["--", *extra_mcp]

    return argv, mode


def devtools_path_warning() -> str | None:
    """Warn when ``--devtools`` depends on an ``npx`` outside the default service PATH."""
    if os.environ.get("CHROME_CDP_MCP_BIN"):
        return None
    npx = shutil.which("npx")
    if npx is None:
        return (
            "npx is not in PATH; background MCP clients will fail in --devtools mode "
            "unless CHROME_CDP_MCP_BIN is set (or use --native / --slim)"
        )
    abs_npx = os.path.abspath(npx)
    if not is_in_service_path(abs_npx):
        return (
            f"npx ({abs_npx}) is outside the default service PATH; background MCP clients "
            "may fail to spawn --devtools (use --native / --slim or set CHROME_CDP_MCP_BIN)"
        )
    return None


def build_client_install_argv(
    client: str,
    server_argv: list[str],
    *,
    server_name: str = DEFAULT_SERVER_NAME,
) -> list[str]:
    """Return the registration command argv for a supported CLI MCP client."""
    if client == "opencode":
        return ["opencode", "mcp", "add", "--global", server_name, "--", *server_argv]
    if client == "claude":
        return ["claude", "mcp", "add", "--scope", "user", server_name, "--", *server_argv]
    if client == "codex":
        return ["codex", "mcp", "add", server_name, "--", *server_argv]
    raise ValueError(f"unsupported install client: {client!r}")


def format_command(argv: list[str]) -> str:
    """Quote an argv list for display in a shell."""
    if sys.platform == "win32":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def format_client_config(
    client: str,
    server_argv: list[str],
    *,
    server_name: str = DEFAULT_SERVER_NAME,
) -> str:
    """Render a registration command or JSON config snippet for ``client``."""
    if client in INSTALL_CLIENTS:
        install_argv = build_client_install_argv(client, server_argv, server_name=server_name)
        return format_command(install_argv)
    if client in ("claude-desktop", "cursor", "json"):
        payload = {
            "mcpServers": {
                server_name: {
                    "command": server_argv[0],
                    "args": server_argv[1:],
                }
            }
        }
        return json.dumps(payload, indent=2)
    raise ValueError(f"unsupported config client: {client!r}")


def install_mcp_client(
    client: str,
    server_argv: list[str],
    *,
    dry_run: bool = False,
    server_name: str = DEFAULT_SERVER_NAME,
) -> int:
    """Register ``chrome-cdp`` in ``client`` via its native CLI, or print with ``dry_run``."""
    install_argv = build_client_install_argv(client, server_argv, server_name=server_name)
    rendered = format_command(install_argv)
    if dry_run:
        print(rendered)
        return 0

    client_bin = shutil.which(install_argv[0])
    if client_bin is None:
        print(
            f"error: {install_argv[0]!r} CLI not found in PATH; install it or run this "
            f"command once available:\n  {rendered}",
            file=sys.stderr,
        )
        return 1

    result = subprocess.run([client_bin, *install_argv[1:]], check=False)
    if result.returncode != 0:
        print(
            f"error: {client} exited with status {result.returncode}; command was: {rendered}",
            file=sys.stderr,
        )
        return int(result.returncode)

    print(f"registered {server_name} in {client} ({server_argv[0]})")
    return 0
