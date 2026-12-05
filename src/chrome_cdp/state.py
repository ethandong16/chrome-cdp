"""Persistent state for a background CDP server (one JSON file)."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


def state_dir() -> Path:
    """``$CHROME_CDP_HOME`` or ``~/.local/state/chrome-cdp`` (XDG)."""
    override = os.environ.get("CHROME_CDP_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
    return Path(base) / "chrome-cdp"


@dataclass
class State:
    pid: int
    port: int
    bind: str
    endpoint: str
    user_data_dir: str
    log_path: str
    chrome: str

    @property
    def endpoint_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @classmethod
    def load(cls, path: Path) -> "State | None":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        try:
            return cls(**raw)
        except TypeError:
            return None

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")

    def alive(self) -> bool:
        from .server import alive as process_alive

        return process_alive(self.pid)


@contextlib.contextmanager
def locked(directory: Path):
    """Hold an exclusive ``flock`` for the whole server lifecycle."""
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / "lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)
