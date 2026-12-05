"""Persistent state and file locking for a managed CDP server."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import server

DIR_MODE = 0o700
FILE_MODE = 0o600


def state_dir() -> Path:
    """Return ``$CHROME_CDP_HOME`` or ``$XDG_STATE_HOME/chrome-cdp``."""
    override = os.environ.get("CHROME_CDP_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "chrome-cdp"


def ensure_state_dir(directory: Path) -> Path:
    """Create ``directory`` with owner-only permissions (0700)."""
    directory.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    with contextlib.suppress(OSError):
        os.chmod(directory, DIR_MODE)
    return directory


def tighten_permissions(directory: Path) -> None:
    """Tighten state files left world-readable by older versions."""
    for name in ("state.json", "chrome.log", "chrome.log.1", "lock"):
        path = directory / name
        if not path.exists():
            continue
        with contextlib.suppress(OSError):
            os.chmod(path, FILE_MODE)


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

    @property
    def probe_host(self) -> str:
        return server.probe_host(self.bind)

    @property
    def endpoint_url(self) -> str:
        return server.format_http_url(self.probe_host, self.port)

    @classmethod
    def load(cls, path: Path) -> State | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        if not isinstance(raw, dict):
            return None
        allowed = {item.name for item in fields(cls)}
        filtered = {key: value for key, value in raw.items() if key in allowed}
        try:
            return cls(**filtered)
        except TypeError:
            return None

    def save(self, path: Path) -> None:
        ensure_state_dir(path.parent)
        payload = json.dumps(asdict(self), indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        try:
            os.fchmod(fd, FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise

    def alive(self) -> bool:
        return server.alive(self.pid)


@contextlib.contextmanager
def locked(
    directory: Path,
    timeout: float | None = 30.0,
    poll_interval: float = 0.05,
) -> Iterator[bool]:
    """Acquire an exclusive ``flock`` on ``directory/lock``.

    - ``timeout=None`` blocks indefinitely until the lock is acquired.
    - ``timeout=0`` performs a single non-blocking attempt.
    - ``timeout>0`` retries until acquired or the deadline expires.
    """
    ensure_state_dir(directory)
    tighten_permissions(directory)
    lock_path = directory / "lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with contextlib.suppress(OSError):
        os.fchmod(fd, FILE_MODE)
    acquired = False
    try:
        if timeout is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            acquired = True
        else:
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(poll_interval)
        yield acquired
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
