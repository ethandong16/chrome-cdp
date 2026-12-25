"""Unit tests for chrome_cdp.state."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from chrome_cdp import state


def test_state_dir_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom-home"
    xdg = tmp_path / "xdg-state"

    monkeypatch.setenv("CHROME_CDP_HOME", str(custom))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    assert state.state_dir() == custom

    monkeypatch.delenv("CHROME_CDP_HOME")
    assert state.state_dir() == xdg / "chrome-cdp"


def test_state_save_load_and_permissions(tmp_path: Path) -> None:
    directory = tmp_path / "state"
    path = directory / "state.json"
    record = state.State(
        pid=1234,
        port=9222,
        bind="127.0.0.1",
        endpoint="ws://127.0.0.1:9222/devtools/browser/abc",
        user_data_dir=str(directory / "chrome-profile"),
        log_path=str(directory / "chrome.log"),
        chrome="/usr/bin/google-chrome",
        headless=False,
        extra_args=["--lang=en-US"],
    )
    record.save(path)

    if sys.platform != "win32":
        assert (directory.stat().st_mode & 0o777) == 0o700
        assert (path.stat().st_mode & 0o777) == 0o600
    assert state.State.load(path) == record


def test_state_load_backward_compatible_and_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    # Simulate an older v0.2 state file without headless/extra_args and with an extra field.
    path.write_text(
        json.dumps(
            {
                "pid": 100,
                "port": 9222,
                "bind": "0.0.0.0",
                "endpoint": "ws://127.0.0.1:9222/devtools/browser/1",
                "user_data_dir": "/tmp/p",
                "log_path": "/tmp/chrome.log",
                "chrome": "/usr/bin/chrome",
                "legacy_unused": True,
            }
        ),
        encoding="utf-8",
    )
    loaded = state.State.load(path)
    assert loaded is not None
    assert loaded.headless is True
    assert loaded.extra_args == []
    assert loaded.endpoint_url == "http://127.0.0.1:9222"

    # Corrupt JSON returns None cleanly.
    path.write_text("{not valid json", encoding="utf-8")
    assert state.State.load(path) is None


@pytest.mark.parametrize(
    ("bind", "port", "expected_url"),
    [
        ("127.0.0.1", 9222, "http://127.0.0.1:9222"),
        ("0.0.0.0", 9222, "http://127.0.0.1:9222"),
        ("192.168.1.20", 9333, "http://192.168.1.20:9333"),
        ("::1", 9222, "http://[::1]:9222"),
        ("::", 9222, "http://[::1]:9222"),
    ],
)
def test_state_endpoint_url_formats_bind(bind: str, port: int, expected_url: str) -> None:
    record = state.State(
        pid=1,
        port=port,
        bind=bind,
        endpoint="ws://example",
        user_data_dir="/tmp/p",
        log_path="/tmp/l",
        chrome="chrome",
    )
    assert record.endpoint_url == expected_url


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_tighten_permissions_upgrades_legacy_files(tmp_path: Path) -> None:
    directory = tmp_path / "legacy"
    directory.mkdir(mode=0o755)
    for name in ("state.json", "chrome.log", "handoff.json"):
        path = directory / name
        path.write_text("x", encoding="utf-8")
        path.chmod(0o644)

    state.tighten_permissions(directory)

    assert (directory / "state.json").stat().st_mode & 0o777 == 0o600
    assert (directory / "chrome.log").stat().st_mode & 0o777 == 0o600
    assert (directory / "handoff.json").stat().st_mode & 0o777 == 0o600

    # Locked startup also tightens the directory it manages.
    with state.locked(directory, timeout=0.0):
        pass
    assert directory.stat().st_mode & 0o777 == 0o700


def test_locked_blocks_until_released_and_times_out(tmp_path: Path) -> None:
    directory = tmp_path / "lockdir"
    events: list[str] = []
    ready = threading.Event()

    def holder() -> None:
        with state.locked(directory, timeout=2.0) as acquired:
            assert acquired
            events.append("holder-acquired")
            ready.set()
            time.sleep(0.25)
            events.append("holder-releasing")

    thread = threading.Thread(target=holder)
    thread.start()
    assert ready.wait(timeout=2.0)

    # Non-blocking attempt fails immediately while held.
    with state.locked(directory, timeout=0.0) as acquired_now:
        assert not acquired_now

    # Blocking attempt with sufficient timeout waits and acquires cleanly.
    with state.locked(directory, timeout=2.0, poll_interval=0.02) as acquired_later:
        assert acquired_later
        events.append("waiter-acquired")

    thread.join(timeout=2.0)
    assert events == ["holder-acquired", "holder-releasing", "waiter-acquired"]
    if sys.platform != "win32":
        assert ((directory / "lock").stat().st_mode & 0o777) == 0o600


def test_multi_instance_dirs_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path))
    monkeypatch.delenv("CHROME_CDP_NAME", raising=False)

    assert state.state_dir() == tmp_path
    assert state.state_dir("default") == tmp_path
    assert state.state_dir("work") == tmp_path / "instances" / "work"

    with pytest.raises(ValueError, match="invalid name"):
        state.validate_instance_name("../escape")
    with pytest.raises(ValueError, match="invalid name"):
        state.validate_instance_name("bad name")

    (tmp_path / "chrome-profile").mkdir()
    (tmp_path / "instances" / "alpha").mkdir(parents=True)
    (tmp_path / "instances" / "beta").mkdir(parents=True)
    assert [n for n, _ in state.list_instance_dirs()] == ["default", "alpha", "beta"]

    state.set_active_target(tmp_path, "TAB-1")
    assert state.get_active_target(tmp_path) == "TAB-1"
    state.set_active_target(tmp_path, None)
    assert state.get_active_target(tmp_path) is None


def test_base_state_dir_resolves_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CHROME_CDP_HOME", "relative-home")
    assert state.base_state_dir() == (tmp_path / "relative-home").resolve()

    link = tmp_path / "link-home"
    real = tmp_path / "real-home"
    real.mkdir()
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            return
        raise
    monkeypatch.setenv("CHROME_CDP_HOME", str(link))
    assert state.base_state_dir() == real.resolve()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_ensure_state_dir_tightens_all_parents_under_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    instances = home / "instances"
    home.mkdir(mode=0o755)
    instances.mkdir(mode=0o755)
    home.chmod(0o755)
    instances.chmod(0o755)
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))

    work = state.ensure_state_dir(state.state_dir("work"))

    assert work == home / "instances" / "work"
    for directory in (home, instances, work):
        assert (directory.stat().st_mode & 0o777) == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_ensure_state_dir_reports_chmod_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(_path: object, _mode: int) -> None:
        raise OSError("permission denied")

    monkeypatch.setattr(os, "chmod", deny)
    with pytest.raises(OSError, match="permission denied"):
        state.ensure_state_dir(tmp_path / "state")


def _state_payload() -> dict[str, object]:
    return {
        "pid": 1234,
        "port": 9222,
        "bind": "127.0.0.1",
        "endpoint": "ws://127.0.0.1:9222/devtools/browser/1",
        "user_data_dir": "/tmp/p",
        "log_path": "/tmp/chrome.log",
        "chrome": "/usr/bin/chrome",
        "started_at": 123.5,
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"pid": 0},
        {"pid": 1},
        {"pid": -3},
        {"pid": "1234"},
        {"pid": True},
        {"port": -1},
        {"port": "9222"},
        {"port": True},
        {"started_at": "yesterday"},
        {"started_at": True},
        {"supervisor_pid": 1},
        {"supervisor_pid": "1234"},
        {"supervisor_pid": True},
    ],
)
def test_state_load_rejects_invalid_fields(tmp_path: Path, overrides: dict[str, object]) -> None:
    payload = _state_payload()
    payload.update(overrides)
    path = tmp_path / "state.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert state.State.load(path) is None


def test_state_load_allows_attached_pid_zero(tmp_path: Path) -> None:
    payload = _state_payload()
    payload.update({"pid": 0, "attached": True})
    path = tmp_path / "state.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = state.State.load(path)
    assert loaded is not None
    assert loaded.pid == 0
    assert loaded.attached is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_tighten_permissions_includes_rotated_log_and_cache(tmp_path: Path) -> None:
    directory = tmp_path / "legacy"
    directory.mkdir(mode=0o755)
    cache = directory / "cache"
    cache.mkdir()
    rotated = directory / "supervisor.log.1"
    cached = cache / "snapshot.json"
    for path in (rotated, cached):
        path.write_text("x", encoding="utf-8")
        path.chmod(0o644)

    state.tighten_permissions(directory)

    assert (rotated.stat().st_mode & 0o777) == 0o600
    assert (cached.stat().st_mode & 0o777) == 0o600


def test_windows_state_dir_and_lock_polling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("CHROME_CDP_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    local_app = tmp_path / "AppData" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    assert state.base_state_dir() == local_app / "chrome-cdp"

    # Simulate Windows non-blocking lock polling (including timeout=None blocking path).
    attempts = {"count": 0}
    released: list[int] = []

    def fake_acquire(_fd: int, *, blocking: bool) -> bool:
        assert blocking is False
        attempts["count"] += 1
        return attempts["count"] >= 2

    monkeypatch.setattr(state, "_acquire_fd_lock", fake_acquire)
    monkeypatch.setattr(state, "_release_fd_lock", lambda fd: released.append(fd))

    directory = tmp_path / "win-lock"
    with state.locked(directory, timeout=None, poll_interval=0.001) as acquired:
        assert acquired is True
    assert attempts["count"] == 2
    assert len(released) == 1

    # write_private_text works under win32 without calling os.fchmod.
    state.write_private_text(directory / "sample.txt", "ok\n")
    assert (directory / "sample.txt").read_text(encoding="utf-8") == "ok\n"


@pytest.mark.parametrize("failures", [1, 5])
def test_windows_atomic_replace_retries_and_cleans_temporary_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    path = tmp_path / "state.json"
    path.write_text("old", encoding="utf-8")
    replace = os.replace
    attempts = 0

    def locked_file(source: str, target: Path) -> None:
        nonlocal attempts
        attempts += 1
        assert target.read_text(encoding="utf-8") == "old"
        if attempts <= failures:
            raise PermissionError("file is open")
        replace(source, target)

    monkeypatch.setattr(os, "replace", locked_file)
    if failures == 5:
        with pytest.raises(PermissionError, match="file is open"):
            state.write_private_text(path, "new")
        assert attempts == 5 and path.read_text(encoding="utf-8") == "old"
    else:
        state.write_private_text(path, "new")
        assert attempts == 2 and path.read_text(encoding="utf-8") == "new"
    assert list(tmp_path.iterdir()) == [path]
