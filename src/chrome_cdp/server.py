"""Supervise a Chrome/Chromium process exposing the DevTools Protocol."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MiB

LINUX_CANDIDATES = (
    "google-chrome-stable",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "brave-browser",
    "microsoft-edge",
)

MACOS_APP_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerError(RuntimeError):
    """Raised when the Chrome CDP server cannot be started or managed."""


def _candidate_paths() -> list[str]:
    candidates: list[str] = list(LINUX_CANDIDATES)
    if sys.platform == "darwin":
        home = Path.home()
        for app_path in MACOS_APP_CANDIDATES:
            candidates.append(app_path)
            candidates.append(str(home / app_path.lstrip("/")))
    return candidates


def find_chrome(explicit: str | None = None) -> str:
    """Locate a Chrome/Chromium binary.

    Precedence: ``explicit`` argument > ``CHROME_PATH`` env var > PATH names >
    standard macOS ``.app`` bundles.
    """
    if explicit:
        resolved = _resolve_executable(explicit)
        if resolved:
            return resolved
        raise ServerError(f"specified Chrome binary is not executable: {explicit}")

    env_chrome = os.environ.get("CHROME_PATH")
    if env_chrome:
        resolved = _resolve_executable(env_chrome)
        if resolved:
            return resolved
        raise ServerError(f"CHROME_PATH is not executable: {env_chrome}")

    for candidate in _candidate_paths():
        resolved = _resolve_executable(candidate)
        if resolved:
            return resolved

    raise ServerError(
        "no Chrome/Chromium binary found; install one or set CHROME_PATH / --chrome"
    )


def _resolve_executable(candidate: str) -> str | None:
    expanded = os.path.expanduser(candidate)
    if os.path.sep in expanded or os.path.isabs(expanded):
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
        return None
    return _which(expanded)


def _which(name: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        path = Path(directory) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def probe_host(bind: str) -> str:
    """Return the host to probe/connect to for a given ``--bind`` address."""
    stripped = bind.strip().strip("[]")
    if stripped in ("", "0.0.0.0", "*"):
        return "127.0.0.1"
    if stripped == "::":
        return "::1"
    return stripped


def format_http_url(host: str, port: int) -> str:
    """Format an HTTP base URL, wrapping bare IPv6 literals in brackets."""
    clean = host.strip().strip("[]")
    if ":" in clean:
        return f"http://[{clean}]:{port}"
    return f"http://{clean}:{port}"


def _address_family(bind: str) -> int:
    clean = bind.strip().strip("[]")
    if ":" in clean:
        return socket.AF_INET6
    return socket.AF_INET


def port_available(port: int, bind: str = "127.0.0.1") -> bool:
    """Return whether ``(bind, port)`` can currently be bound."""
    clean = bind.strip().strip("[]") or "127.0.0.1"
    family = _address_family(clean)
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((clean, port))
        except OSError:
            return False
    return True


def free_port(bind: str = "127.0.0.1") -> int:
    """Ask the OS for an unused ephemeral TCP port on ``bind``."""
    clean = bind.strip().strip("[]") or "127.0.0.1"
    family = _address_family(clean)
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((clean, 0))
        return int(sock.getsockname()[1])


def compose_flags(
    *,
    chrome: str,
    port: int,
    bind: str,
    user_data_dir: Path,
    headless: bool = True,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Build Chrome argv using ``--switch=value`` syntax."""
    # Chrome only understands ``--switch=value``. The space-separated form
    # leaves the value as a positional argument, which headless mode rejects
    # with "Multiple targets are not supported in headless mode".
    flags = [
        chrome,
        f"--remote-debugging-port={port}",
        f"--remote-debugging-address={bind}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--disable-sync",
        "--disable-gpu",
    ]
    if headless:
        flags += ["--headless=new", "--hide-scrollbars", "--mute-audio"]
    flags += extra_args or []
    flags.append("about:blank")
    return flags


def rotate_log(log_path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    """Rotate ``log_path`` to ``<name>.1`` if it exceeds ``max_bytes``."""
    if max_bytes <= 0:
        return
    try:
        size = log_path.stat().st_size
    except OSError:
        return
    if size >= max_bytes:
        backup = log_path.with_name(f"{log_path.name}.1")
        with contextlib.suppress(OSError):
            os.replace(log_path, backup)


def launch(
    flags: list[str],
    log_path: Path,
    *,
    max_log_bytes: int = MAX_LOG_BYTES,
) -> int:
    """Start Chrome in its own session/process group, logging to ``log_path``."""
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    rotate_log(log_path, max_bytes=max_log_bytes)
    fd = os.open(log_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        process = subprocess.Popen(
            flags,
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,  # its own session + process group
            close_fds=True,
        )
    finally:
        os.close(fd)
    return process.pid


def _local_http_read(url: str, *, method: str = "GET", timeout: float = 2.0) -> bytes:
    """Perform a direct HTTP request bypassing ``HTTP_PROXY`` / ``ALL_PROXY``."""
    request = urllib.request.Request(url, method=method)
    with _LOCAL_OPENER.open(request, timeout=timeout) as response:
        return bytes(response.read())


def endpoint_alive(
    port: int,
    bind: str = "127.0.0.1",
    timeout: float = 0.5,
) -> dict[str, str] | None:
    """Return ``/json/version`` for a live CDP endpoint, else ``None``."""
    url = f"{format_http_url(probe_host(bind), port)}/json/version"
    try:
        raw = _local_http_read(url, timeout=timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_ready(
    port: int,
    process_id: int,
    bind: str = "127.0.0.1",
    timeout: float = 20.0,
) -> dict[str, str]:
    """Block until CDP answers, or raise if Chrome dies first."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(process_id):
            raise ServerError(
                f"Chrome (pid {process_id}) exited during startup; see the log"
            )
        info = endpoint_alive(port, bind=bind)
        if info:
            return info
        time.sleep(0.1)
    raise ServerError(
        f"Chrome did not expose CDP on {format_http_url(probe_host(bind), port)} within {timeout}s"
    )


def _process_state(process_id: int) -> str | None:
    """Return single-letter process state (e.g. 'Z' for zombie) on Linux/macOS."""
    proc_stat = Path(f"/proc/{process_id}/stat")
    try:
        return proc_stat.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, IndexError, OSError):
        pass

    if not Path("/proc").is_dir():
        try:
            result = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(process_id)],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        text = result.stdout.strip()
        return text[0] if text else None
    return None


def _process_cmdline(process_id: int) -> str | None:
    """Return the space-joined command line for ``process_id`` on Linux/macOS."""
    proc_cmdline = Path(f"/proc/{process_id}/cmdline")
    try:
        raw = proc_cmdline.read_bytes()
        # Chrome rewrites its command line into one space-joined argument, so
        # compare against the NUL-stripped text rather than single argv entries.
        return raw.replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        pass

    if not Path("/proc").is_dir():
        try:
            result = subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", str(process_id)],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        text = result.stdout.strip()
        return text or None
    return None


def alive(process_id: int) -> bool:
    """Return whether ``process_id`` exists and is not a zombie."""
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state_code = _process_state(process_id)
    if state_code is None:
        return True
    return state_code != "Z"


def _cmdline_has_user_data_dir(cmdline: str, profile: str) -> bool:
    """Match ``--user-data-dir=<profile>`` at exact argument boundaries.

    Avoids substring collisions such as ``/tmp/a`` matching ``/tmp/ab`` or
    ``/tmp/a b --headless=new``, while still supporting profile paths containing spaces.
    """
    candidates = [profile]
    resolved = str(Path(profile).expanduser().resolve(strict=False))
    if resolved not in candidates:
        candidates.append(resolved)

    boundary_after = r"(?=$|\s+-|\s+(?:about|https?|file|chrome|data):|\s*$)"
    for candidate in candidates:
        if not candidate:
            continue
        pattern = rf"(?<!\S)--user-data-dir={re.escape(candidate)}{boundary_after}"
        if re.search(pattern, cmdline):
            return True
    return False


def owns_process(process_id: int, profile: str) -> bool:
    """Return whether ``process_id`` is a Chrome started with ``profile``.

    Guards against killing an unrelated process that reused a stale pid.
    """
    cmdline = _process_cmdline(process_id)
    if not cmdline:
        return False
    return _cmdline_has_user_data_dir(cmdline, profile)


def kill_group(process_id: int, sig: int) -> None:
    """Signal the whole process group Chrome was started in."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process_id, sig)


def stop(process_id: int, timeout: float = 10.0) -> None:
    """Stop a detached Chrome by pid: SIGTERM, then SIGKILL, the process group."""
    if not alive(process_id):
        return
    kill_group(process_id, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and alive(process_id):
        time.sleep(0.1)
    if alive(process_id):
        kill_group(process_id, signal.SIGKILL)
