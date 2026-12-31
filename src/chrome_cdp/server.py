"""Supervise a Chrome/Chromium process exposing the DevTools Protocol."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, TextIO

if sys.platform == "win32":
    from . import _win32
else:
    _win32 = None

MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MiB

LINUX_CANDIDATES = (
    "google-chrome-stable",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "brave-browser",
    "microsoft-edge",
)

LINUX_FALLBACK_PATHS = (
    "/usr/bin/google-chrome-stable",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/brave-browser",
    "/usr/bin/microsoft-edge",
    "/usr/local/bin/google-chrome-stable",
    "/usr/local/bin/google-chrome",
    "/usr/local/bin/chromium",
    "/snap/bin/chromium",
    "/opt/google/chrome/chrome",
    "/opt/brave.com/brave/brave-browser",
    "/opt/microsoft/msedge/msedge",
    "~/.local/bin/google-chrome-stable",
    "~/.local/bin/google-chrome",
    "~/.local/bin/chromium",
)

MACOS_APP_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)

WINDOWS_CANDIDATES = (
    "chrome.exe",
    "chromium.exe",
    "brave.exe",
    "msedge.exe",
)

WINDOWS_APP_RELPATHS = (
    Path("Google") / "Chrome" / "Application" / "chrome.exe",
    Path("Google") / "Chrome Beta" / "Application" / "chrome.exe",
    Path("Google") / "Chrome SxS" / "Application" / "chrome.exe",
    Path("Chromium") / "Application" / "chrome.exe",
    Path("BraveSoftware") / "Brave-Browser" / "Application" / "brave.exe",
    Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
)

_VIEWPORT_RE = re.compile(r"^\s*(\d+)\s*[xX,]\s*(\d+)\s*$")
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerError(RuntimeError):
    """Raised when the Chrome CDP server cannot be started or managed."""


def parse_viewport(viewport: str) -> tuple[int, int]:
    """Parse a viewport string such as ``1280x800`` or ``1280,800``."""
    match = _VIEWPORT_RE.match(viewport)
    if not match:
        raise ServerError(f"invalid viewport {viewport!r}: expected WIDTHxHEIGHT (e.g. 1280x800)")
    width, height = int(match.group(1)), int(match.group(2))
    if not (1 <= width <= 16384 and 1 <= height <= 16384):
        raise ServerError(f"viewport dimensions out of range: {width}x{height}")
    return width, height


def format_duration(seconds: float) -> str:
    """Format elapsed seconds compactly (e.g. ``42s``, ``2m05s``, ``3h15m``, ``2d4h``)."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, rem_s = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m{rem_s:02d}s" if minutes < 10 else f"{minutes}m"
    hours, rem_m = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h{rem_m:02d}m"
    days, rem_h = divmod(hours, 24)
    return f"{days}d{rem_h}h"


def max_log_bytes_from_env() -> int:
    """Return configured max log size in bytes (default 5 MiB)."""
    raw = os.environ.get("CHROME_CDP_LOG_MAX_BYTES")
    if not raw:
        return MAX_LOG_BYTES
    try:
        value = int(raw)
    except ValueError:
        return MAX_LOG_BYTES
    return max(0, value)


def _windows_app_candidates() -> list[str]:
    roots: list[Path] = []
    for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        raw = os.environ.get(env_key)
        if not raw:
            continue
        root = Path(raw)
        if root not in roots:
            roots.append(root)
    candidates: list[str] = []
    for rel in WINDOWS_APP_RELPATHS:
        for root in roots:
            candidates.append(str(root / rel))
    return candidates


def _candidate_paths() -> list[str]:
    if sys.platform == "win32":
        return [*WINDOWS_CANDIDATES, *_windows_app_candidates()]
    candidates: list[str] = list(LINUX_CANDIDATES)
    if sys.platform == "darwin":
        home = Path.home()
        for app_path in MACOS_APP_CANDIDATES:
            candidates.append(app_path)
            candidates.append(str(home / app_path.lstrip("/")))
    else:
        candidates.extend(LINUX_FALLBACK_PATHS)
    return candidates


def find_chrome(explicit: str | None = None) -> str:
    """Locate a Chrome/Chromium binary.

    Precedence: ``explicit`` argument > ``CHROME_PATH`` env var > PATH names >
    standard Linux/macOS/Windows fallback paths.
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

    raise ServerError("no Chrome/Chromium binary found; install one or set CHROME_PATH / --chrome")


def _resolve_executable(candidate: str) -> str | None:
    expanded = os.path.expanduser(candidate)
    has_sep = os.path.sep in expanded or (bool(os.path.altsep) and str(os.path.altsep) in expanded)
    if has_sep or os.path.isabs(expanded):
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
        return None
    return _which(expanded)


def _which(name: str) -> str | None:
    names = [name]
    if sys.platform == "win32":
        pathext = [
            ext.strip()
            for ext in os.environ.get("PATHEXT", ".EXE;.CMD;.BAT;.COM").split(";")
            if ext.strip()
        ]
        lower_name = name.lower()
        if not any(lower_name.endswith(ext.lower()) for ext in pathext):
            for ext in pathext:
                for variant in (ext.lower(), ext):
                    candidate = f"{name}{variant}"
                    if candidate not in names:
                        names.append(candidate)
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for candidate_name in names:
            path = Path(directory) / candidate_name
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
    """Return the socket family for a ``--bind`` literal or hostname."""
    clean = bind.strip().strip("[]")
    if not clean:
        return socket.AF_INET
    try:
        return socket.AF_INET6 if ipaddress.ip_address(clean).version == 6 else socket.AF_INET
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(clean, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return socket.AF_INET
    for family, _type, _proto, _canon, _sockaddr in infos:
        if family in (socket.AF_INET, socket.AF_INET6):
            return int(family)
    return socket.AF_INET


def port_available(port: int, bind: str = "127.0.0.1") -> bool:
    """Return whether ``(bind, port)`` can currently be bound.

    Uses ``SO_REUSEADDR`` on POSIX (matching Chrome's own listener) so recently
    closed ``TIME_WAIT`` connections do not trigger false "port in use" failures
    on immediate restarts while still returning ``False`` for active listeners.
    Windows omits ``SO_REUSEADDR`` because WinSock allows duplicate binds when
    both sockets set it.
    """
    clean = bind.strip().strip("[]") or "127.0.0.1"
    family = _address_family(clean)
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((clean, port))
        except OSError:
            return False
    return True


def wait_port_available(
    port: int,
    bind: str = "127.0.0.1",
    timeout: float = 5.0,
    *,
    poll_interval: float = 0.05,
) -> bool:
    """Wait until ``(bind, port)`` can be bound, returning ``False`` on timeout."""
    if port <= 0 or port_available(port, bind):
        return True
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        time.sleep(poll_interval)
        if port_available(port, bind):
            return True
    return port_available(port, bind)


def free_port(bind: str = "127.0.0.1") -> int:
    """Ask the OS for an unused ephemeral TCP port on ``bind``."""
    clean = bind.strip().strip("[]") or "127.0.0.1"
    family = _address_family(clean)
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((clean, 0))
        return int(sock.getsockname()[1])


def _has_flag(args: list[str], prefix: str) -> bool:
    return any(item == prefix or item.startswith(f"{prefix}=") for item in args)


def compose_flags(
    *,
    chrome: str,
    port: int,
    bind: str,
    user_data_dir: Path,
    headless: bool = True,
    extra_args: list[str] | None = None,
    gpu: bool | None = None,
    extensions: list[str] | None = None,
    proxy: str | None = None,
    viewport: str | None = None,
    user_agent: str | None = None,
    initial_url: str = "about:blank",
) -> list[str]:
    """Build Chrome argv using ``--switch=value`` syntax."""
    extras = list(extra_args or [])
    ext_paths = [str(Path(item).expanduser().resolve(strict=False)) for item in (extensions or [])]
    has_ext = bool(ext_paths) or _has_flag(extras, "--load-extension")
    enable_gpu = _has_flag(extras, "--enable-gpu") if gpu is None else gpu

    # Chrome only understands ``--switch=value``. The space-separated form
    # leaves the value as a positional argument, which headless mode rejects
    # with "Multiple targets are not supported in headless mode".
    # ``--bind`` may arrive as a bracketed IPv6 literal; Chrome expects the
    # bare address.
    clean_bind = bind.strip().strip("[]")
    flags = [
        chrome,
        f"--remote-debugging-port={port}",
        f"--remote-debugging-address={clean_bind}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-dev-shm-usage",
        "--disable-sync",
    ]
    if ext_paths:
        joined = ",".join(ext_paths)
        flags += [
            f"--disable-extensions-except={joined}",
            f"--load-extension={joined}",
        ]
    elif not has_ext:
        flags.append("--disable-extensions")

    if not enable_gpu and not _has_flag(extras, "--disable-gpu"):
        flags.append("--disable-gpu")

    if proxy:
        flags.append(f"--proxy-server={proxy}")
    if viewport:
        width, height = parse_viewport(viewport)
        flags.append(f"--window-size={width},{height}")
    if user_agent:
        flags.append(f"--user-agent={user_agent}")

    if headless:
        flags += ["--headless=new", "--hide-scrollbars", "--mute-audio"]

    flags += extras
    flags.append(initial_url)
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


def rotate_log_inplace(log_path: Path, max_bytes: int = MAX_LOG_BYTES) -> bool:
    """Copy-truncate ``log_path`` to ``<name>.1`` while Chrome holds the fd open.

    Returns ``True`` if rotation occurred.
    """
    if max_bytes <= 0:
        return False
    try:
        size = log_path.stat().st_size
    except OSError:
        return False
    if size < max_bytes:
        return False

    backup = log_path.with_name(f"{log_path.name}.1")
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{backup.name}.",
            suffix=".tmp",
            dir=log_path.parent,
        )
        if sys.platform != "win32":
            os.fchmod(fd, 0o600)
        with (
            os.fdopen(fd, "wb") as dst,
            log_path.open("rb") as src,
        ):
            shutil.copyfileobj(src, dst, length=65536)
        os.replace(tmp_name, backup)
        tmp_name = None
        os.truncate(log_path, 0)
        return True
    except OSError:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        return False


def tail_lines(log_path: Path, lines: int = 50, *, chunk_size: int = 8192) -> list[str]:
    """Read the last ``lines`` lines from ``log_path`` without loading the whole file."""
    count = max(1, lines)
    with log_path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        file_size = handle.tell()
        if file_size == 0:
            return []
        buffer = bytearray()
        position = file_size
        newlines = 0
        while position > 0 and newlines <= count:
            read_size = min(chunk_size, position)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            newlines += chunk.count(b"\n")
            buffer[:0] = chunk
    text = buffer.decode("utf-8", errors="replace")
    return text.splitlines()[-count:]


def follow_log(
    log_path: Path,
    stream: TextIO,
    *,
    poll_interval: float = 0.2,
    stop_event: threading.Event | None = None,
) -> None:
    """Stream appended lines from ``log_path``, handling rename and copytruncate rotation."""
    handle = log_path.open("r", encoding="utf-8", errors="replace")
    try:
        handle.seek(0, os.SEEK_END)
        stat_info = os.fstat(handle.fileno())
        current_inode = (stat_info.st_dev, stat_info.st_ino)
        while stop_event is None or not stop_event.is_set():
            chunk = handle.readline()
            if chunk:
                stream.write(chunk)
                stream.flush()
                continue
            try:
                disk_stat = os.stat(log_path)
            except FileNotFoundError:
                time.sleep(poll_interval)
                continue
            disk_inode = (disk_stat.st_dev, disk_stat.st_ino)
            if disk_inode != current_inode:
                tail = handle.read()
                if tail:
                    stream.write(tail)
                    stream.flush()
                try:
                    new_handle = log_path.open("r", encoding="utf-8", errors="replace")
                except (FileNotFoundError, PermissionError):
                    # Rotation unlinked or briefly locked the old file before the new one
                    # appeared; keep the previous handle until it exists.
                    time.sleep(poll_interval)
                    continue
                handle.close()
                handle = new_handle
                new_stat = os.fstat(handle.fileno())
                current_inode = (new_stat.st_dev, new_stat.st_ino)
                continue
            if disk_stat.st_size < handle.tell():
                handle.seek(0, os.SEEK_SET)
                continue
            time.sleep(poll_interval)
    finally:
        handle.close()


def _win_no_window_flags() -> int:
    if sys.platform != "win32":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _win_powershell() -> str:
    return _which("powershell.exe") or _which("powershell") or _which("pwsh") or "powershell.exe"


def _win_powershell_env(**overrides: str) -> dict[str, str]:
    # Python can inherit PowerShell 7 modules that Windows PowerShell 5.1 can't load.
    # Let the child shell construct its own module search path.
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    return env | overrides


def launch(
    flags: list[str],
    log_path: Path,
    *,
    max_log_bytes: int = MAX_LOG_BYTES,
) -> int:
    """Start Chrome in its own session/process group, logging to ``log_path``."""
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        os.chmod(log_path.parent, 0o700)
    rotate_log(log_path, max_bytes=max_log_bytes)
    fd = os.open(log_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": fd,
            "stderr": fd,
            "close_fds": True,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = (
                int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) | _win_no_window_flags()
            )
        else:
            popen_kwargs["start_new_session"] = True
        process = subprocess.Popen(flags, **popen_kwargs)
    finally:
        os.close(fd)
    return process.pid


def _local_http_read(url: str, *, method: str = "GET", timeout: float = 2.0) -> bytes:
    """Perform a direct HTTP request bypassing ``HTTP_PROXY`` / ``ALL_PROXY``."""
    request = urllib.request.Request(url, method=method)
    with _LOCAL_OPENER.open(request, timeout=timeout) as response:
        return bytes(response.read())


def probe_http_version(
    port: int,
    bind: str = "127.0.0.1",
    timeout: float = 0.5,
) -> tuple[str, dict[str, str] | None]:
    """Classify a CDP HTTP ``/json/version`` endpoint.

    Returns:
      - ``("ok", info)`` when ``/json/version`` responds with valid JSON.
      - ``("not_found", None)`` when a server answers HTTP 404 (such as Chrome 144+
        ``chrome://inspect/#remote-debugging``).
      - ``("unreachable", None)`` on connection failure or any other error.
    """
    url = f"{format_http_url(probe_host(bind), port)}/json/version"
    try:
        raw = _local_http_read(url, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "not_found", None
        return "unreachable", None
    except (urllib.error.URLError, OSError):
        return "unreachable", None
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return "unreachable", None
    if isinstance(data, dict):
        return "ok", data
    return "unreachable", None


def endpoint_alive(
    port: int,
    bind: str = "127.0.0.1",
    timeout: float = 0.5,
) -> dict[str, str] | None:
    """Return ``/json/version`` for a live CDP endpoint, else ``None``."""
    kind, info = probe_http_version(port, bind=bind, timeout=timeout)
    return info if kind == "ok" else None


def list_targets(
    port: int,
    bind: str = "127.0.0.1",
    timeout: float = 2.0,
) -> list[dict[str, Any]]:
    """Return CDP target descriptors from ``/json/list``."""
    url = f"{format_http_url(probe_host(bind), port)}/json/list"
    try:
        raw = _local_http_read(url, timeout=timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ServerError(f"failed to list targets from {url}: {exc}") from exc
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def new_target(
    port: int,
    target_url: str = "about:blank",
    bind: str = "127.0.0.1",
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Open a new tab via ``/json/new`` (PUT, falling back to GET for older Chrome)."""
    base = format_http_url(probe_host(bind), port)
    query = urllib.parse.quote(target_url, safe=":/?&=#%+-_.~")
    url = f"{base}/json/new?{query}" if target_url else f"{base}/json/new"
    try:
        raw = _local_http_read(url, method="PUT", timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 405):
            try:
                raw = _local_http_read(url, method="GET", timeout=timeout)
            except (urllib.error.URLError, OSError) as inner:
                raise ServerError(f"failed to open tab: {inner}") from inner
        else:
            raise ServerError(f"failed to open tab: HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ServerError(f"failed to open tab: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ServerError(f"invalid /json/new response: {exc}") from exc
    if not isinstance(data, dict):
        raise ServerError("unexpected /json/new response payload")
    return data


def _close_or_activate(url: str, timeout: float) -> bool:
    """GET a ``/json/close`` or ``/json/activate`` endpoint, retrying with PUT on 405."""
    try:
        _local_http_read(url, timeout=timeout)
        return True
    except urllib.error.HTTPError as exc:
        # Newer Chrome builds reject GET on these endpoints with 405, the same way
        # /json/new requires PUT. Mirror the fallback used by new_target.
        if exc.code in (400, 405):
            try:
                _local_http_read(url, method="PUT", timeout=timeout)
                return True
            except (urllib.error.URLError, OSError):
                return False
        return False
    except (urllib.error.URLError, OSError):
        return False


def close_target(
    port: int,
    target_id: str,
    bind: str = "127.0.0.1",
    timeout: float = 2.0,
) -> bool:
    """Close a CDP target via ``/json/close/<id>``."""
    base = format_http_url(probe_host(bind), port)
    url = f"{base}/json/close/{urllib.parse.quote(target_id, safe='')}"
    return _close_or_activate(url, timeout)


def activate_target(
    port: int,
    target_id: str,
    bind: str = "127.0.0.1",
    timeout: float = 2.0,
) -> bool:
    """Activate (focus) a CDP target via ``/json/activate/<id>``."""
    base = format_http_url(probe_host(bind), port)
    url = f"{base}/json/activate/{urllib.parse.quote(target_id, safe='')}"
    return _close_or_activate(url, timeout)


def read_devtools_active_port(user_data_dir: Path) -> tuple[int, str] | None:
    """Read ``(port, ws_path)`` from Chrome's ``DevToolsActivePort`` file."""
    path = user_data_dir / "DevToolsActivePort"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    try:
        port = int(lines[0].strip())
    except ValueError:
        return None
    if not (1 <= port <= 65535):
        return None
    ws_path = lines[1].strip() if len(lines) > 1 else ""
    return port, ws_path


def clear_devtools_active_port(user_data_dir: Path) -> None:
    """Remove any stale ``DevToolsActivePort`` before launching Chrome with ``--port 0``."""
    with contextlib.suppress(OSError):
        (user_data_dir / "DevToolsActivePort").unlink(missing_ok=True)


def wait_ready_with_port(
    port: int,
    process_id: int,
    bind: str = "127.0.0.1",
    timeout: float = 20.0,
    *,
    user_data_dir: Path | None = None,
) -> tuple[int, dict[str, str]]:
    """Block until CDP answers (supporting ``port=0`` via ``DevToolsActivePort``)."""
    if port == 0 and user_data_dir is None:
        raise ServerError("user_data_dir is required when waiting for ephemeral port 0")

    deadline = time.monotonic() + timeout
    resolved_port = port
    while time.monotonic() < deadline:
        if not alive(process_id):
            raise ServerError(f"Chrome (pid {process_id}) exited during startup; see the log")
        if resolved_port == 0 and user_data_dir is not None:
            active = read_devtools_active_port(user_data_dir)
            if active is not None:
                resolved_port = active[0]
        if resolved_port > 0:
            info = endpoint_alive(resolved_port, bind=bind)
            if info:
                return resolved_port, info
        time.sleep(0.1)

    target_desc = (
        f"{probe_host(bind)}:<ephemeral>"
        if resolved_port == 0
        else format_http_url(probe_host(bind), resolved_port)
    )
    raise ServerError(f"Chrome did not expose CDP on {target_desc} within {timeout}s")


def wait_ready(
    port: int,
    process_id: int,
    bind: str = "127.0.0.1",
    timeout: float = 20.0,
    *,
    user_data_dir: Path | None = None,
) -> dict[str, str]:
    """Block until CDP answers, or raise if Chrome dies first."""
    _, info = wait_ready_with_port(
        port,
        process_id,
        bind=bind,
        timeout=timeout,
        user_data_dir=user_data_dir,
    )
    return info


def _win_alive(process_id: int) -> bool:
    return _win32 is not None and 1 < process_id <= 0xFFFFFFFF and _win32.alive(process_id)


def _win_process_cmdline(process_id: int) -> str | None:
    """Read the Unicode command line, falling back to PowerShell CIM if necessary."""
    if _win32 is not None:
        command = _win32.command_line(process_id)
        if command:
            return command
    script = (
        r'$env:PSModulePath = "$PSHOME\Modules"; '
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        rf"$p = CimCmdlets\Get-CimInstance Win32_Process -Filter 'ProcessId = {int(process_id)}'; "
        "if ($p -and $p.CommandLine) { [Console]::Out.Write($p.CommandLine) }"
    )
    try:
        result = subprocess.run(
            [_win_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            env=_win_powershell_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30.0,
            check=False,
            creationflags=_win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    return text or None


def _parse_win_process_tree_rss_kb(stdout: str, root_pid: int) -> int | None:
    """Sum ``WorkingSetSize`` (KiB) for ``root_pid`` and all descendant processes."""
    children: dict[int, list[int]] = {}
    ws_by_pid: dict[int, int] = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pid_val = int(parts[0])
            ppid_val = int(parts[1])
            ws_bytes = max(0, int(parts[2]))
        except ValueError:
            continue
        ws_by_pid[pid_val] = ws_bytes
        children.setdefault(ppid_val, []).append(pid_val)
    if root_pid not in ws_by_pid:
        return None
    total_bytes = 0
    stack = [root_pid]
    visited: set[int] = set()
    while stack:
        curr = stack.pop()
        if curr in visited:
            continue
        visited.add(curr)
        total_bytes += ws_by_pid.get(curr, 0)
        stack.extend(children.get(curr, ()))
    return total_bytes // 1024


def _win_process_tree_rss_kb(root_pid: int) -> int | None:
    """Return total working set (KiB) for ``root_pid`` and its Windows process tree."""
    if _win32 is not None:
        rss = _win32.tree_rss_kb(root_pid)
        if rss is not None:
            return rss
    script = (
        r'$env:PSModulePath = "$PSHOME\Modules"; '
        r"CimCmdlets\Get-CimInstance Win32_Process | ForEach-Object { "
        '"$($_.ProcessId) $($_.ParentProcessId) $([int64]$_.WorkingSetSize)" }'
    )
    try:
        result = subprocess.run(
            [_win_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            env=_win_powershell_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30.0,
            check=False,
            creationflags=_win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return _parse_win_process_tree_rss_kb(result.stdout, root_pid)


def _win_taskkill(process_id: int, *, force: bool = False) -> bool:
    """Terminate ``process_id`` and its child tree on Windows using ``taskkill /T``."""
    cmd = ["taskkill", "/T", "/PID", str(int(process_id))]
    if force:
        cmd.insert(1, "/F")
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
            creationflags=_win_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _process_state(process_id: int) -> str | None:
    """Return single-letter process state (e.g. 'Z' for zombie) on Linux/macOS."""
    if sys.platform == "win32":
        return None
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
    """Return the command line for ``process_id`` on Linux, macOS, or Windows."""
    if sys.platform == "win32":
        return _win_process_cmdline(process_id)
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
    """Return whether ``process_id`` exists and is not a zombie.

    ``pid <= 1`` is never a managed Chrome process; checking it could probe
    the caller's own process group or init.
    """
    if process_id <= 1:
        return False
    if sys.platform == "win32":
        return _win_alive(process_id)
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state_code = _process_state(process_id)
    if state_code is None:
        # The process may have exited or been reaped between os.kill and ps.
        try:
            os.kill(process_id, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    return state_code != "Z"


def _cmdline_has_user_data_dir(cmdline: str, profile: str) -> bool:
    """Match ``--user-data-dir=<profile>`` at exact argument boundaries.

    Avoids substring collisions such as ``/tmp/a`` matching ``/tmp/ab`` or
    ``/tmp/a b --headless=new``, while still supporting profile paths containing
    spaces and quoted Windows command-line arguments.
    """
    if not profile:
        return False
    candidates = [profile]
    resolved = str(Path(profile).expanduser().resolve(strict=False))
    if resolved not in candidates:
        candidates.append(resolved)
    if sys.platform == "win32":
        if _win32 is not None:
            paths = [
                arg.partition("=")[2]
                for arg in _win32.argv(cmdline)[1:]
                if arg.startswith("--user-data-dir=")
            ]
            return len(paths) == 1 and os.path.normcase(paths[0]) in {
                os.path.normcase(path) for path in candidates
            }
        for raw in list(candidates):
            alt = raw.replace("/", "\\")
            if alt not in candidates:
                candidates.append(alt)

    boundary_after = r"(?=$|\s+-|\s+(?:about|https?|file|chrome|data):|\s*$)"
    re_flags = re.IGNORECASE if sys.platform == "win32" else 0
    for candidate in candidates:
        if not candidate:
            continue
        escaped = re.escape(candidate)
        patterns = (
            rf"(?<!\S)--user-data-dir={escaped}{boundary_after}",
            rf'(?<!\S)"--user-data-dir={escaped}"(?=$|\s)',
            rf'(?<!\S)--user-data-dir="{escaped}"(?=$|\s)',
        )
        if any(re.search(pattern, cmdline, re_flags) for pattern in patterns):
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


def owns_supervisor_process(process_id: int, instance_name: str) -> bool:
    """Return whether ``process_id`` is a ``chrome-cdp _supervise`` process for instance."""
    cmdline = _process_cmdline(process_id)
    if not cmdline:
        return False
    if sys.platform == "win32" and _win32 is not None:
        args = _win32.argv(cmdline)[1:]
        if args[:3] != ["-m", "chrome_cdp.cli", "_supervise"]:
            return False
        if any(arg == "--name" or arg.startswith("--name=") for arg in args[4:]):
            return False
        return args[3:5] == ["--name", instance_name] or args[3:4] == [f"--name={instance_name}"]
    if "_supervise" not in cmdline or "chrome_cdp" not in cmdline:
        return False
    escaped = re.escape(instance_name)
    patterns = (
        rf"(?<!\S)--name(?:=|\s+){escaped}(?=\s|$)",
        rf'(?<!\S)"--name={escaped}"(?=\s|$)',
        rf'(?<!\S)--name(?:=|\s+)"{escaped}"(?=\s|$)',
    )
    return any(re.search(pattern, cmdline) for pattern in patterns)


def process_group_rss_kb(pgid: int) -> int | None:
    """Return total resident set size (KiB) of Chrome's process group or tree."""
    if sys.platform == "win32":
        return _win_process_tree_rss_kb(pgid)
    proc = Path("/proc")
    if proc.is_dir():
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            page_size = 4096
        total_pages = 0
        found = False
        try:
            entries = list(proc.iterdir())
        except OSError:
            return None
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                rest = stat_text.rsplit(")", 1)[1].split()
                proc_pgrp = int(rest[2])
                proc_pid = int(entry.name)
                if proc_pgrp != pgid and proc_pid != pgid:
                    continue
                total_pages += max(0, int(rest[21]))
                found = True
            except (OSError, IndexError, ValueError):
                continue
        return (total_pages * page_size) // 1024 if found else None

    try:
        result = subprocess.run(
            ["ps", "-eo", "pid=,pgid=,rss="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    total_kb = 0
    found = False
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pid_val, pgid_val, rss_val = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        if pgid_val == pgid or pid_val == pgid:
            total_kb += max(0, rss_val)
            found = True
    return total_kb if found else None


def _other_group_members_alive(pgid: int) -> bool:
    """Return whether any non-zombie process still belongs to process group ``pgid``."""
    if sys.platform == "win32":
        return _win32 is not None and bool(_win32.descendants(pgid))
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass

    proc = Path("/proc")
    if proc.is_dir():
        try:
            entries = list(proc.iterdir())
        except OSError:
            return False
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                rest = stat_text.rsplit(")", 1)[1].split()
                state_code = rest[0]
                proc_pgrp = int(rest[2])
            except (OSError, IndexError, ValueError):
                continue
            if proc_pgrp == pgid and state_code != "Z":
                return True
        return False

    try:
        result = subprocess.run(
            ["ps", "-eo", "pgid=,stat="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            proc_pgrp = int(parts[0])
        except ValueError:
            continue
        if proc_pgrp == pgid and not parts[1].startswith("Z"):
            return True
    return False


def _group_alive(process_id: int) -> bool:
    """Return whether ``process_id`` or any non-zombie member of its process group is alive."""
    return alive(process_id) or _other_group_members_alive(process_id)


def _reap_child(process_id: int) -> None:
    """Reap ``process_id`` if it is a direct exited child of the current process."""
    if sys.platform == "win32" or process_id <= 1:
        return
    wnohang = getattr(os, "WNOHANG", None)
    if wnohang is None:
        return
    with contextlib.suppress(ChildProcessError, OSError):
        os.waitpid(process_id, wnohang)


def kill_group(process_id: int, sig: int) -> None:
    """Signal the whole process group (POSIX) or process tree (Windows)."""
    if process_id <= 1:
        return
    if sys.platform == "win32":
        _win_taskkill(process_id, force=(sig != signal.SIGTERM))
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process_id, sig)


def wait_windows_tree(
    process_id: int, timeout: float = 10.0, *, children: set[int] | None = None
) -> None:
    """Wait for the tree without signaling any PID, even if the root PID is reused."""
    if children is None and _win32 is not None:
        children = _win32.descendants(process_id)
    deadline = time.monotonic() + max(0.05, timeout)
    while _group_alive(process_id) or (children and any(alive(child) for child in children)):
        if time.monotonic() >= deadline:
            raise ServerError(
                f"process tree for PID {process_id} is still running, check Task Manager "
                "and retry `chrome-cdp stop`"
            )
        time.sleep(0.05)


def stop(
    process_id: int,
    timeout: float = 10.0,
    *,
    profile: str | None = None,
    supervisor_name: str | None = None,
) -> None:
    """Stop a detached Chrome by pid (process group on POSIX, ``taskkill /T`` on Windows)."""
    if process_id <= 1:
        return
    if sys.platform == "win32":
        # Once Chrome exits a fresh snapshot can lose the link to grandchildren.
        # Observe their PIDs for cleanup only, never signal them individually.
        # Keep the original process object open through escalation so its PID
        # cannot be recycled while taskkill or the grace period is in progress.
        ref = _win32.process_handle(process_id) if _win32 else contextlib.nullcontext(True)
        with ref as handle:
            children = _win32.descendants(process_id) if _win32 is not None else None
            if handle and alive(process_id):
                # The PID could have changed owners between the caller's check and OpenProcess.
                if (profile is not None and not owns_process(process_id, profile)) or (
                    supervisor_name is not None
                    and not owns_supervisor_process(process_id, supervisor_name)
                ):
                    raise ServerError(
                        f"cannot verify PID {process_id}, check `chrome-cdp status` before retrying"
                    )
                graceful = _win_taskkill(process_id, force=False)
                deadline = time.monotonic() + (timeout if graceful else 0.0)
                while alive(process_id):
                    if time.monotonic() >= deadline:
                        _win_taskkill(process_id, force=True)
                        break
                    time.sleep(0.1)
            wait_windows_tree(process_id, timeout, children=children)
        return

    _reap_child(process_id)
    if not _group_alive(process_id):
        return
    kill_group(process_id, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and _group_alive(process_id):
        time.sleep(0.1)
    if _group_alive(process_id):
        kill_group(process_id, signal.SIGKILL)
        kill_deadline = time.monotonic() + min(2.0, max(0.05, timeout))
        while time.monotonic() < kill_deadline and _group_alive(process_id):
            time.sleep(0.05)
    _reap_child(process_id)
