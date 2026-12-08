"""Unit tests for the process supervisor loop."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import server, session, state
from chrome_cdp.cli import common, supervisor


class _StopLoop(Exception):
    """Raised by fake sleep helpers to end a supervisor test loop."""


def _settings(**overrides: Any) -> common.RunSettings:
    values: dict[str, Any] = {
        "port": 9222,
        "bind": "127.0.0.1",
        "headless": True,
        "profile": None,
        "chrome": "/bin/chrome",
        "extra": [],
    }
    values.update(overrides)
    return common.RunSettings(**values)


def _record(index: int, log_path: Path, *, pid: int, port: int = 9222) -> state.State:
    return state.State(
        pid=pid,
        port=port,
        bind="127.0.0.1",
        endpoint=f"ws://127.0.0.1:{port}/devtools/browser/{index}",
        user_data_dir=f"/tmp/profile-{index}",
        log_path=str(log_path),
        chrome="/bin/chrome",
    )


def test_supervise_loop_restarts_crashes_with_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    launches: list[state.State] = []
    stops: list[int] = []
    waits: list[tuple[Any, ...]] = []

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=1000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    sleeps: list[float] = []

    def fake_sleep(seconds: float, _should_stop: Any) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "stop", lambda pid: stops.append(pid))

    def fake_wait(*args: Any, **_kwargs: Any) -> bool:
        waits.append(args)
        return True

    monkeypatch.setattr(server, "wait_port_available", fake_wait)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", fake_sleep)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert sleeps == [supervisor._BACKOFF_INITIAL_S, supervisor._BACKOFF_INITIAL_S * 2.0]
    assert stops == [launches[0].pid, launches[1].pid]
    assert len(waits) == 2


def test_supervise_loop_restarts_on_rss_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(max_memory_mb=1, auto_restart=False)
    launches: list[state.State] = []
    stops: list[int] = []
    waits: list[tuple[Any, ...]] = []

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=2000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda pid: pid == 2000)
    monkeypatch.setattr(server, "process_group_rss_kb", lambda _pid: 4096)
    monkeypatch.setattr(server, "stop", lambda pid: stops.append(pid))

    def fake_wait(*args: Any, **_kwargs: Any) -> bool:
        waits.append(args)
        return True

    monkeypatch.setattr(server, "wait_port_available", fake_wait)
    monkeypatch.setattr(session, "capture_session_cookies", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(supervisor, "_MEMORY_CHECK_INTERVAL_S", 0.0)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    assert supervisor.supervise_loop(settings) == 0
    assert len(launches) == 2
    assert stops == [launches[0].pid]
    assert waits == [(launches[0].port, launches[0].bind)]


def test_supervise_loop_restarts_when_endpoint_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    launches: list[state.State] = []
    stops: list[int] = []

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=3000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    sleeps: list[float] = []

    def fake_sleep(seconds: float, _should_stop: Any) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda pid: pid == 3000)
    monkeypatch.setattr(server, "endpoint_alive", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server, "stop", lambda pid: stops.append(pid))
    monkeypatch.setattr(server, "wait_port_available", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(supervisor, "_ENDPOINT_CHECK_INTERVAL_S", 0.0)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", fake_sleep)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert stops[0] == launches[0].pid


def test_supervise_loop_unlinks_matching_state_under_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings()
    _directory, state_path, _log_path = common.state_paths(settings.name)

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(0, log_path, pid=4000)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    real_locked = state.locked
    acquired_flags: list[bool] = []

    @contextlib.contextmanager
    def spy_locked(directory: Path, *args: Any, **kwargs: Any) -> Iterator[bool]:
        with real_locked(directory, *args, **kwargs) as acquired:
            acquired_flags.append(acquired)
            yield acquired

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(state, "locked", spy_locked)

    assert supervisor.supervise_loop(settings) == 0
    assert not state_path.exists()
    assert acquired_flags
    assert acquired_flags[-1] is True


def test_supervise_loop_keeps_state_when_it_no_longer_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings()
    _directory, state_path, _log_path = common.state_paths(settings.name)

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(0, log_path, pid=4100)
        replacement = _record(1, log_path, pid=9999)
        replacement.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda _pid: False)

    assert supervisor.supervise_loop(settings) == 0
    assert state_path.exists()
    loaded = state.State.load(state_path)
    assert loaded is not None
    assert loaded.pid == 9999
