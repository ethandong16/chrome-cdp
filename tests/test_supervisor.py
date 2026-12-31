"""Unit tests for the process supervisor loop."""

from __future__ import annotations

import contextlib
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import server, session, state
from chrome_cdp.cli import build_parser, common, supervisor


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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stops.append(pid))
    monkeypatch.setattr(server, "wait_windows_tree", lambda pid: stops.append(pid))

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
    monkeypatch.setattr(server, "owns_process", lambda pid, _profile: pid == 2000)
    monkeypatch.setattr(server, "process_group_rss_kb", lambda _pid: 4096)
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stops.append(pid))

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
    monkeypatch.setattr(server, "owns_process", lambda pid, _profile: pid == 3000)
    monkeypatch.setattr(server, "endpoint_alive", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stops.append(pid))
    monkeypatch.setattr(server, "wait_port_available", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(supervisor, "_ENDPOINT_CHECK_INTERVAL_S", 0.0)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", fake_sleep)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert stops[0] == launches[0].pid


@pytest.mark.parametrize("during_backoff", [False, True])
def test_console_stop_cancels_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during_backoff: bool
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path))
    settings = _settings(auto_restart=True)
    _, path, log = common.state_paths(settings.name)
    record = _record(0, log, pid=4444, port=0)
    launches = 0

    def launch(*_args: Any, **_kwargs: Any) -> tuple[state.State, dict[str, str]]:
        nonlocal launches
        launches += 1
        assert launches == 1
        record.save(path)
        return record, {"Browser": "Chrome/Test"}

    def exited(_pid: int) -> bool:
        if not during_backoff:
            path.unlink(missing_ok=True)
        return False

    monkeypatch.setattr(common, "launch_and_record", launch)
    monkeypatch.setattr(server, "alive", exited)
    monkeypatch.setattr(server, "stop", lambda pid, **kw: None)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", lambda *_: path.unlink())
    assert supervisor.supervise_loop(settings) == 0
    assert not path.exists()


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


def test_supervise_loop_reuses_running_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings()
    _directory, state_path, log_path = common.state_paths(settings.name)
    existing = _record(0, log_path, pid=5000)
    existing.save(state_path)

    monkeypatch.setattr(common, "is_live", lambda _state: (True, {"Browser": "Chrome/Test"}))
    monkeypatch.setattr(common, "warn_if_mismatched", lambda *_a, **_k: None)
    monkeypatch.setattr(common, "print_running_summary", lambda *_a, **_k: None)
    launched: list[int] = []

    def unexpected_launch(*_args: Any, **_kwargs: Any) -> tuple[state.State, dict[str, str]]:
        launched.append(1)
        return existing, {}

    monkeypatch.setattr(common, "launch_and_record", unexpected_launch)

    assert supervisor.supervise_loop(settings) == 0
    assert launched == []
    assert state_path.exists()


def test_supervise_loop_exits_when_launch_fails_without_auto_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=False)

    def fail_launch(*_args: Any, **_kwargs: Any) -> tuple[state.State, dict[str, str]]:
        raise server.ServerError("port already in use")

    monkeypatch.setattr(common, "launch_and_record", fail_launch)
    monkeypatch.setattr(common, "is_live", lambda _state: (False, None))
    monkeypatch.setattr(common, "tail_to_stream", lambda *_a, **_k: None)

    assert supervisor.supervise_loop(settings) == 1


def test_supervise_loop_retries_launch_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relaunch failure after a crash is retried; the first launch failure is not."""
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    attempts: list[int] = []

    def flaky_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        attempts.append(1)
        if len(attempts) == 2:
            # The second attempt follows a crash, so the loop must retry it.
            raise server.ServerError("port not ready")
        record = _record(len(attempts), log_path, pid=8000 + len(attempts))
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    def stop_after_retry(_seconds: float, _should_stop: Any) -> None:
        if len(attempts) >= 3:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", flaky_launch)
    monkeypatch.setattr(common, "is_live", lambda _state: (False, None))
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "stop", lambda _pid, **kw: None)
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", stop_after_retry)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(attempts) == 3


def test_supervise_loop_does_not_retry_first_launch_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    attempts: list[int] = []

    def fail_launch(*_args: Any, **_kwargs: Any) -> tuple[state.State, dict[str, str]]:
        attempts.append(1)
        raise server.ServerError("port not ready")

    monkeypatch.setattr(common, "launch_and_record", fail_launch)
    monkeypatch.setattr(common, "is_live", lambda _state: (False, None))
    monkeypatch.setattr(common, "tail_to_stream", lambda *_a, **_k: None)

    assert supervisor.supervise_loop(settings) == 1
    assert len(attempts) == 1


def test_supervise_loop_restores_cookies_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    launches: list[state.State] = []
    restored: list[list[dict[str, Any]]] = []

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=6000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    def fake_reinject(cookies: list[dict[str, Any]], *_a: Any, **_k: Any) -> int:
        restored.append(cookies)
        return len(cookies)

    # The first browser stays alive for a few monitor ticks so the loop captures
    # cookies, then reports dead so it restarts and reinjects them.
    alive_calls: list[int] = []

    def alive(pid: int) -> bool:
        if pid != 6000:
            return False
        alive_calls.append(1)
        return len(alive_calls) <= 3

    def stop_after_restart(_seconds: float, _should_stop: Any) -> None:
        if len(launches) >= 2:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", alive)
    monkeypatch.setattr(server, "stop", lambda _pid, **kw: None)
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(
        session, "capture_session_cookies", lambda *_a, **_k: [{"name": "JSESSIONID"}]
    )
    monkeypatch.setattr(session, "reinject_session_cookies", fake_reinject)
    monkeypatch.setattr(supervisor, "_COOKIE_SNAPSHOT_INTERVAL_S", 0.0)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", stop_after_restart)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert restored and restored[0][0]["name"] == "JSESSIONID"


def test_supervise_loop_survives_cookie_restore_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    launches: list[state.State] = []

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=7000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    def fail_reinject(*_args: Any, **_kwargs: Any) -> int:
        raise session.SessionCookieError("connection closed")

    alive_calls: list[int] = []

    def alive(pid: int) -> bool:
        if pid != 7000:
            return False
        alive_calls.append(1)
        return len(alive_calls) <= 3

    def stop_after_restart(_seconds: float, _should_stop: Any) -> None:
        if len(launches) >= 2:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", alive)
    monkeypatch.setattr(server, "stop", lambda _pid, **kw: None)
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(
        session, "capture_session_cookies", lambda *_a, **_k: [{"name": "JSESSIONID"}]
    )
    monkeypatch.setattr(session, "reinject_session_cookies", fail_reinject)
    monkeypatch.setattr(supervisor, "_COOKIE_SNAPSHOT_INTERVAL_S", 0.0)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", stop_after_restart)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert "session cookie restore failed" in capsys.readouterr().err


def test_cmd_supervise_internal_rejects_attach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    args = type(
        "Args",
        (),
        {
            "name": state.DEFAULT_INSTANCE,
            "port": 9222,
            "bind": "127.0.0.1",
            "headed": False,
            "headless": None,
            "profile": None,
            "chrome": None,
            "gpu": None,
            "extension": None,
            "proxy": None,
            "viewport": None,
            "user_agent": None,
            "extra_arg": None,
            "supervise": False,
            "auto_restart": False,
            "max_memory": None,
            "attach": "http://127.0.0.1:9222",
        },
    )()
    assert supervisor.cmd_supervise_internal(args) == 1
    assert "cannot supervise an attached browser" in capsys.readouterr().err


def test_settings_to_supervisor_argv_round_trips_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(
        name="worker",
        port=9333,
        profile=tmp_path / "profile",
        chrome="/bin/chrome",
        gpu=False,
        extensions=["/ext/a"],
        proxy="socks5://127.0.0.1:1080",
        viewport="1280x800",
        user_agent="UA/1.0",
        auto_restart=True,
        max_memory_mb=512,
        extra=["--foo=bar"],
    )
    argv = supervisor.settings_to_supervisor_argv(settings)
    assert argv[:3] == [__import__("sys").executable, "-m", "chrome_cdp.cli"]
    assert "_supervise" in argv and "--name" in argv and "worker" in argv
    assert "--no-gpu" in argv and "--auto-restart" in argv
    assert "--max-memory" in argv and "512" in argv
    monkeypatch.setenv("CHROME_CDP_ARGS", "--foo=bar")
    parsed = build_parser().parse_args(argv[3:])
    assert common.resolve_settings(parsed).extra == ["--foo=bar"]
    assert "--viewport" in argv and "1280x800" in argv


def test_launch_detached_supervisor_returns_when_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(name="detached")
    _directory, state_path, log_path = common.state_paths(settings.name)
    ready = _record(0, log_path, pid=9000)
    ready.supervisor_pid = 4242
    ready.save(state_path)

    monkeypatch.setattr(server, "launch", lambda *_a, **_k: 4242)
    monkeypatch.setattr(server, "alive", lambda pid: pid == 4242)
    monkeypatch.setattr(common, "is_live", lambda _state: (True, {"Browser": "Chrome/Test"}))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    record, info = supervisor.launch_detached_supervisor(settings, timeout=1.0)
    assert record.pid == 9000
    assert info["Browser"] == "Chrome/Test"


def test_launch_detached_supervisor_reports_early_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(name="detached")

    monkeypatch.setattr(server, "launch", lambda *_a, **_k: 4343)
    monkeypatch.setattr(server, "alive", lambda _pid: False)

    with pytest.raises(server.ServerError, match="exited during startup"):
        supervisor.launch_detached_supervisor(settings, timeout=1.0)


def test_launch_detached_supervisor_times_out_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(name="detached")
    stops: list[int] = []

    monkeypatch.setattr(server, "launch", lambda *_a, **_k: 4444)
    monkeypatch.setattr(server, "alive", lambda _pid: True)
    monkeypatch.setattr(server, "owns_supervisor_process", lambda pid, name: pid == 4444)
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stops.append(pid))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    clock = {"now": 0.0}

    def fake_monotonic() -> float:
        clock["now"] += 0.5
        return clock["now"]

    monkeypatch.setattr(time, "monotonic", fake_monotonic)

    with pytest.raises(server.ServerError, match="did not become ready"):
        supervisor.launch_detached_supervisor(settings, timeout=0.2)
    assert stops == [4444]
    monkeypatch.setattr(server, "owns_supervisor_process", lambda *_: False)
    with pytest.raises(server.ServerError, match="did not become ready"):
        supervisor.launch_detached_supervisor(settings, timeout=0.2)
    assert stops == [4444]


def test_launch_detached_supervisor_matches_windows_venv_child_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "platform", "win32")
    settings = _settings(name="worker1")
    _directory, state_path, log_path = common.state_paths(settings.name)

    # Simulate Windows venv launcher shim PID 5000 spawning child supervisor PID 5001.
    def fake_launch(*_a: object, **_k: object) -> int:
        ready = _record(0, log_path, pid=9100)
        ready.name = "worker1"
        ready.supervisor_pid = 5001
        ready.started_at = 12345.0
        ready.save(state_path)
        return 5000

    monkeypatch.setattr(server, "launch", fake_launch)
    monkeypatch.setattr(server, "alive", lambda pid: pid in (5000, 5001, 9100))
    monkeypatch.setattr(
        server,
        "owns_supervisor_process",
        lambda pid, name: pid == 5001 and name == "worker1",
    )
    monkeypatch.setattr(common, "is_live", lambda _state: (True, {"Browser": "Chrome/Win"}))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    record, info = supervisor.launch_detached_supervisor(settings, timeout=1.0)
    assert record.pid == 9100
    assert record.supervisor_pid == 5001
    assert info["Browser"] == "Chrome/Win"


def test_launch_detached_supervisor_reuses_winning_supervisor_on_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(name="racer")
    _directory, state_path, log_path = common.state_paths(settings.name)

    def fake_launch(*_a: object, **_k: object) -> int:
        # Simulate another concurrent process winning the startup lock before our pid exits.
        winner = _record(0, log_path, pid=9200)
        winner.name = "racer"
        winner.supervisor_pid = 6001
        winner.started_at = 23456.0
        winner.save(state_path)
        return 6002

    monkeypatch.setattr(server, "launch", fake_launch)
    monkeypatch.setattr(server, "alive", lambda pid: pid in (6001, 9200))
    monkeypatch.setattr(
        server,
        "owns_supervisor_process",
        lambda pid, name: pid == 6001 and name == "racer",
    )
    monkeypatch.setattr(common, "is_live", lambda _state: (True, {"Browser": "Chrome/Winner"}))

    record, info = supervisor.launch_detached_supervisor(settings, timeout=1.0)
    assert record.pid == 9200
    assert record.supervisor_pid == 6001
    assert info["Browser"] == "Chrome/Winner"


def test_supervise_loop_uses_short_timeout_for_dead_browser_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    stop_calls: list[tuple[int, dict[str, Any]]] = []
    waited: list[int] = []
    launches = 0

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        nonlocal launches
        launches += 1
        record = _record(launches, log_path, pid=11000 + launches)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    def stop_after_one(_seconds: float, _should_stop: Any) -> None:
        raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stop_calls.append((pid, kw)))
    monkeypatch.setattr(server, "wait_windows_tree", lambda pid: waited.append(pid))
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", stop_after_one)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    if sys.platform == "win32":
        assert waited == [11001]
        assert stop_calls == []
    else:
        assert len(stop_calls) == 1
        assert stop_calls[0][1]["timeout"] == supervisor._CRASH_CLEANUP_TIMEOUT_S


def test_supervise_loop_retries_after_cleanup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    launches: list[state.State] = []
    port_checks = 0

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        state_path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(len(launches), log_path, pid=12000 + len(launches))
        launches.append(record)
        record.save(state_path)
        return record, {"Browser": "Chrome/Test"}

    def flaky_wait_port(_record: state.State) -> None:
        nonlocal port_checks
        port_checks += 1
        if port_checks == 1:
            raise server.ServerError("port 9222 is still in use after shutdown")

    def stop_after_retry(_seconds: float, _should_stop: Any) -> None:
        if len(launches) >= 2:
            raise _StopLoop

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "stop", lambda _pid, **_kw: None)
    monkeypatch.setattr(server, "wait_windows_tree", lambda _pid: None)
    monkeypatch.setattr(common, "wait_for_port_release", flaky_wait_port)
    monkeypatch.setattr(supervisor, "_sleep_interruptible", stop_after_retry)

    with pytest.raises(_StopLoop):
        supervisor.supervise_loop(settings)

    assert len(launches) == 2
    assert "cleanup failed" in capsys.readouterr().err


def test_supervise_loop_detached_shutdown_uses_short_lock_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    settings = _settings(auto_restart=True)
    _directory, state_path, _log_path = common.state_paths(settings.name)
    lock_timeouts: list[float | None] = []
    handlers: dict[int, Any] = {}

    def fake_signal(sig: int, handler: Any) -> Any:
        prev = handlers.get(sig)
        handlers[sig] = handler
        return prev

    def fake_launch(
        _settings: common.RunSettings,
        _directory: Path,
        path: Path,
        log_path: Path,
        **_kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        record = _record(0, log_path, pid=13000)
        record.save(path)
        return record, {"Browser": "Chrome/Test"}

    real_locked = state.locked

    @contextlib.contextmanager
    def spy_locked(directory: Path, timeout: float | None = 30.0, **kwargs: Any) -> Iterator[bool]:
        lock_timeouts.append(timeout)
        if timeout == supervisor._DETACHED_SHUTDOWN_LOCK_TIMEOUT_S:
            yield False
            return
        with real_locked(directory, timeout=timeout, **kwargs) as acquired:
            yield acquired

    def alive_then_sigterm(_pid: int) -> bool:
        handler = handlers.get(signal.SIGTERM)
        if callable(handler):
            handler(signal.SIGTERM, None)
        return True

    monkeypatch.setattr(signal, "signal", fake_signal)
    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    monkeypatch.setattr(server, "alive", alive_then_sigterm)
    monkeypatch.setattr(state, "locked", spy_locked)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    assert supervisor.supervise_loop(settings, record_supervisor_pid=True) == 0
    assert lock_timeouts[-1] == supervisor._DETACHED_SHUTDOWN_LOCK_TIMEOUT_S
    assert state_path.exists()
