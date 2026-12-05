"""Supervise a headless Chrome that speaks the DevTools Protocol."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


class ServerError(RuntimeError):
    """Raised when the server cannot be started."""


def find_chrome(explicit: str | None = None) -> str:
    """Locate a Chrome/Chromium binary, preferring ``CHROME_PATH``."""
    candidates = [
        explicit,
        os.environ.get("CHROME_PATH"),
        "google-chrome-stable",
        "google-chrome",
        "chromium",
        "chromium-browser",
        "brave-browser",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        if os.path.isabs(candidate):
            if os.access(candidate, os.X_OK):
                return candidate
            continue
        executable = _which(candidate)
        if executable:
            return executable
    raise ServerError(
        "no Chrome/Chromium binary found; install one or set CHROME_PATH"
    )


def _which(name: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        path = Path(directory) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def port_available(port: int, bind: str) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind, port))
        except OSError:
            return False
    return True


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def compose_flags(
    *,
    chrome: str,
    port: int,
    bind: str,
    user_data_dir: Path,
    headless: bool = True,
    extra_args: list[str] | None = None,
) -> list[str]:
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


def launch(flags: list[str], log_path: Path) -> int:
    """Start Chrome with no controlling terminal, logging to ``log_path``."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab", buffering=0) as log:
        process = subprocess.Popen(
            flags,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,  # its own session + process group
            close_fds=True,
        )
    return process.pid


def endpoint_alive(port: int, timeout: float = 0.3) -> dict | None:
    """Return ``/json/version`` for a live CDP endpoint, else ``None``."""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json/version", timeout=timeout
        ) as response:
            return json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_ready(port: int, process_id: int, timeout: float = 20.0) -> dict:
    """Block until CDP answers, or raise if Chrome dies first."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(process_id):
            raise ServerError(f"Chrome (pid {process_id}) exited during startup; see the log")
        info = endpoint_alive(port)
        if info:
            return info
        time.sleep(0.1)
    raise ServerError(f"Chrome did not expose CDP on port {port} within {timeout}s")


def alive(process_id: int) -> bool:
    """Whether a pid exists and is not a zombie."""
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{process_id}/stat")
    try:
        state = stat.read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, IndexError):
        return True
    return state != "Z"


def owns_process(process_id: int, profile: str) -> bool:
    """Whether a pid is a Chrome started with ``profile``.

    Guards against killing an unrelated process that reused a stale pid.
    """
    try:
        raw = Path(f"/proc/{process_id}/cmdline").read_bytes()
    except OSError:
        return False
    # Chrome rewrites its command line into one space-joined argument, so
    # compare against the NUL-stripped text rather than single argv entries.
    text = raw.replace(b"\0", b" ").decode(errors="replace")
    return f"--user-data-dir={profile}" in text


def kill_group(process_id: int, sig: int) -> None:
    """Signal the whole process group Chrome was started in."""
    try:
        os.killpg(process_id, sig)
    except (ProcessLookupError, PermissionError):
        pass


def stop(process_id: int, timeout: float = 10.0) -> None:
    """Stop a detached Chrome by pid: SIGTERM, then SIGKILL, the group."""
    if not alive(process_id):
        return
    kill_group(process_id, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and alive(process_id):
        time.sleep(0.1)
    if alive(process_id):
        kill_group(process_id, signal.SIGKILL)
