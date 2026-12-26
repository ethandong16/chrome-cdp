"""Persistent state, multi-instance paths, and file locking for chrome-cdp."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import server

if sys.platform != "win32":
    import fcntl
else:
    import msvcrt

DIR_MODE = 0o700
FILE_MODE = 0o600
DEFAULT_INSTANCE = "default"

_INSTANCE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_instance_name(name: str) -> str:
    """Validate and return a safe instance name."""
    cleaned = name.strip()
    if not cleaned or cleaned in (".", "..") or not _INSTANCE_NAME_RE.match(cleaned):
        raise ValueError(
            f"invalid name {name!r}: must start with alphanumeric and contain only "
            "letters, digits, '.', '_', '-' (max 64 chars)"
        )
    return cleaned


def base_state_dir() -> Path:
    """Return the root state directory (``$CHROME_CDP_HOME``, XDG, or ``%LOCALAPPDATA%``)."""
    override = os.environ.get("CHROME_CDP_HOME")
    if override:
        return Path(override).expanduser().resolve()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg) / "chrome-cdp"
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "chrome-cdp"
    return Path.home() / ".local" / "state" / "chrome-cdp"


def resolve_instance_name(name: str | None = None) -> str:
    """Resolve the active instance name from explicit argument or ``CHROME_CDP_NAME``."""
    raw = name if name is not None else os.environ.get("CHROME_CDP_NAME")
    if not raw or raw.strip() == DEFAULT_INSTANCE:
        return DEFAULT_INSTANCE
    return validate_instance_name(raw)


def state_dir(name: str | None = None) -> Path:
    """Return the state directory for ``name`` (default instance uses root dir)."""
    resolved = resolve_instance_name(name)
    root = base_state_dir()
    if resolved == DEFAULT_INSTANCE:
        return root
    return root / "instances" / resolved


def list_instance_dirs() -> list[tuple[str, Path]]:
    """Return ``(name, directory)`` pairs for default and all named instances."""
    root = base_state_dir()
    result: list[tuple[str, Path]] = []
    if (root / "state.json").exists() or (root / "chrome-profile").exists():
        result.append((DEFAULT_INSTANCE, root))
    instances_root = root / "instances"
    if instances_root.is_dir():
        for entry in sorted(instances_root.iterdir(), key=lambda p: p.name):
            if entry.is_dir() and _INSTANCE_NAME_RE.match(entry.name):
                result.append((entry.name, entry))
    return result


def _chmod_if_posix(path: Path, mode: int) -> None:
    if sys.platform != "win32":
        os.chmod(path, mode)


def _fchmod_if_posix(fd: int, mode: int) -> None:
    if sys.platform != "win32":
        os.fchmod(fd, mode)


def ensure_state_dir(directory: Path) -> Path:
    """Create ``directory`` and any parent under the state root with mode 0700 on POSIX."""
    directory.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    if sys.platform == "win32":
        return directory
    root = base_state_dir()
    targets = [directory]
    if directory != root:
        for parent in directory.parents:
            if parent == root:
                targets.append(parent)
                break
            try:
                parent.relative_to(root)
            except ValueError:
                break
            targets.append(parent)
    for target in targets:
        _chmod_if_posix(target, DIR_MODE)
    return directory


def tighten_permissions(directory: Path) -> None:
    """Tighten state files left world-readable by older versions on POSIX."""
    if sys.platform == "win32":
        return
    for name in (
        "state.json",
        "chrome.log",
        "chrome.log.1",
        "supervisor.log",
        "supervisor.log.1",
        "lock",
        "active_target",
        "pending-login.json",
        "session-cookies.json",
        "handoff.json",
        "devtools-auth.json",
    ):
        path = directory / name
        if not path.exists():
            continue
        with contextlib.suppress(OSError):
            _chmod_if_posix(path, FILE_MODE)
    cache_dir = directory / "cache"
    if cache_dir.is_dir():
        for path in cache_dir.glob("*.json"):
            with contextlib.suppress(OSError):
                _chmod_if_posix(path, FILE_MODE)


def write_private_text(path: Path, content: str) -> None:
    """Atomically write ``content`` to ``path`` with mode ``0600`` on POSIX."""
    ensure_state_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        _fchmod_if_posix(fd, FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if sys.platform == "win32":
            for attempt in range(5):
                try:
                    os.replace(tmp_name, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.01)
        else:
            os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def get_active_target(directory: Path) -> str | None:
    """Return the last selected tab target ID for an instance, if any."""
    try:
        value = (directory / "active_target").read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


def set_active_target(directory: Path, target_id: str | None) -> None:
    """Persist or clear the remembered active tab target ID."""
    path = directory / "active_target"
    if not target_id:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
        return
    with contextlib.suppress(OSError):
        write_private_text(path, f"{target_id}\n")


def snapshot_cache_dir(directory: Path) -> Path:
    """Return the private directory storing AX/SoM snapshot caches."""
    return ensure_state_dir(directory / "cache")


@dataclass
class State:
    pid: int
    port: int
    bind: str
    endpoint: str
    user_data_dir: str
    log_path: str
    chrome: str
    headless: bool = True
    extra_args: list[str] = field(default_factory=list)
    name: str = DEFAULT_INSTANCE
    started_at: float | None = None
    supervisor_pid: int | None = None
    restart_count: int = 0
    gpu: bool = False
    extensions: list[str] = field(default_factory=list)
    proxy: str | None = None
    viewport: str | None = None
    user_agent: str | None = None
    auto_restart: bool = False
    max_memory_mb: int | None = None
    attached: bool = False
    attach_url: str | None = None
    ws_only: bool = False

    @property
    def probe_host(self) -> str:
        return server.probe_host(self.bind)

    @property
    def endpoint_url(self) -> str:
        if self.attached and self.ws_only and self.endpoint:
            return self.endpoint
        return server.format_http_url(self.probe_host, self.port)

    @classmethod
    def load(cls, path: Path) -> State | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        if not isinstance(raw, dict):
            return None
        pid = raw.get("pid")
        if "pid" in raw:
            if not isinstance(pid, int) or isinstance(pid, bool):
                return None
            # Attached state legitimately records pid 0; managed state must
            # point at a real process so it can never signal init or our group.
            if pid <= 1 and raw.get("attached") is not True:
                return None
        port = raw.get("port")
        if "port" in raw and (not isinstance(port, int) or isinstance(port, bool) or port < 0):
            return None
        started_at = raw.get("started_at")
        if (
            "started_at" in raw
            and started_at is not None
            and (isinstance(started_at, bool) or not isinstance(started_at, (int, float)))
        ):
            return None
        supervisor_pid = raw.get("supervisor_pid")
        if (
            "supervisor_pid" in raw
            and supervisor_pid is not None
            and (
                not isinstance(supervisor_pid, int)
                or isinstance(supervisor_pid, bool)
                or supervisor_pid <= 1
            )
        ):
            return None
        if "ws_only" in raw and not isinstance(raw["ws_only"], bool):
            return None
        allowed = {item.name for item in fields(cls)}
        filtered = {key: value for key, value in raw.items() if key in allowed}
        try:
            return cls(**filtered)
        except TypeError:
            return None

    def save(self, path: Path) -> None:
        payload = json.dumps(asdict(self), indent=2) + "\n"
        write_private_text(path, payload)

    def alive(self) -> bool:
        # Attached browsers are external processes; liveness comes from the CDP
        # endpoint probe in ``common.is_live`` rather than a managed PID.
        if self.attached:
            return True
        return server.alive(self.pid)

    def supervisor_alive(self) -> bool:
        return self.supervisor_pid is not None and server.alive(self.supervisor_pid)


def _acquire_fd_lock(fd: int, *, blocking: bool) -> bool:
    """Acquire an exclusive lock on ``fd`` (``fcntl.flock`` on POSIX, ``msvcrt`` on Windows)."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    else:
        if blocking:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def _release_fd_lock(fd: int) -> None:
    """Release an exclusive lock previously acquired on ``fd``."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(
    directory: Path,
    timeout: float | None = 30.0,
    poll_interval: float = 0.05,
) -> Iterator[bool]:
    """Acquire an exclusive file lock on ``directory/lock``.

    Uses ``fcntl.flock`` on POSIX and ``msvcrt.locking`` on Windows:

    - ``timeout=None`` blocks indefinitely until the lock is acquired.
    - ``timeout=0`` performs a single non-blocking attempt.
    - ``timeout>0`` retries until acquired or the deadline expires.
    """
    ensure_state_dir(directory)
    tighten_permissions(directory)
    lock_path = directory / "lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with contextlib.suppress(OSError):
        _fchmod_if_posix(fd, FILE_MODE)
    acquired = False
    try:
        if timeout is None:
            if sys.platform != "win32":
                acquired = _acquire_fd_lock(fd, blocking=True)
            else:
                while not acquired:
                    acquired = _acquire_fd_lock(fd, blocking=False)
                    if not acquired:
                        time.sleep(poll_interval)
        else:
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                if _acquire_fd_lock(fd, blocking=False):
                    acquired = True
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(poll_interval)
        yield acquired
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                _release_fd_lock(fd)
        os.close(fd)
