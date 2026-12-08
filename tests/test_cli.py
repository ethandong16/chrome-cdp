"""Unit tests for chrome_cdp.cli."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import cli, server, state
from chrome_cdp.cli import common, lifecycle, mcp_cmd


class _NoCookieClient:
    """Bare CDP stand-in that reports no cookies."""

    def send(self, method: str, params: dict[str, Any] | None = None, **_kw: Any) -> Any:
        assert method == "Storage.getCookies"
        return {"cookies": []}

    def close(self) -> None:
        return None

    def __enter__(self) -> _NoCookieClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class _LoginCookieClient:
    """Returns no cookies before login, then one session-only auth cookie."""

    def __init__(self, cookie: dict[str, Any]) -> None:
        self.cookie = cookie
        self.calls = 0

    def send(self, method: str, params: dict[str, Any] | None = None, **_kw: Any) -> Any:
        assert method == "Storage.getCookies"
        self.calls += 1
        return {"cookies": [] if self.calls == 1 else [self.cookie]}

    def close(self) -> None:
        return None

    def __enter__(self) -> _LoginCookieClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def _make_state(home: Path, **overrides: Any) -> state.State:
    defaults: dict[str, Any] = {
        "pid": 43210,
        "port": 9222,
        "bind": "127.0.0.1",
        "endpoint": "ws://127.0.0.1:9222/devtools/browser/test-id",
        "user_data_dir": str(home / "chrome-profile"),
        "log_path": str(home / "chrome.log"),
        "chrome": "/usr/bin/google-chrome",
        "headless": True,
    }
    defaults.update(overrides)
    return state.State(**defaults)


def test_settings_env_and_cli_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHROME_CDP_PORT", "9333")
    monkeypatch.setenv("CHROME_CDP_BIND", "0.0.0.0")
    monkeypatch.setenv("CHROME_CDP_PROFILE", str(tmp_path / "env-prof"))
    monkeypatch.setenv("CHROME_CDP_CHROME", "/opt/env-chrome")
    monkeypatch.setenv("CHROME_CDP_ARGS", "--lang=zh-CN --window-size=1280,800")

    args = cli.build_parser().parse_args(["start"])
    settings = common.resolve_settings(args)
    assert settings.port == 9333
    assert settings.bind == "0.0.0.0"
    assert settings.profile == tmp_path / "env-prof"
    assert settings.chrome == "/opt/env-chrome"
    assert settings.extra == ["--lang=zh-CN", "--window-size=1280,800"]
    assert settings.headless is True

    args_override = cli.build_parser().parse_args(
        ["start", "--port", "9444", "--bind", "::1", "--headed"]
    )
    over = common.resolve_settings(args_override)
    assert over.port == 9444
    assert over.bind == "::1"
    assert over.headless is False


def test_start_reuses_and_warns_on_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(home, port=9222, headless=True)
    record.save(home / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == record.pid)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda port, bind="127.0.0.1": {
            "Browser": "Chrome/130.0",
            "webSocketDebuggerUrl": record.endpoint,
        },
    )

    rc = cli.main(["start", "--headed", "--port", "9333"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "http://127.0.0.1:9222" in captured.out
    assert "warning: reusing existing instance" in captured.err
    assert "--headed" in captured.err
    assert "--port 9333" in captured.err


def test_warn_mismatch_normalizes_symlink_profile(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real_prof = tmp_path / "real-prof"
    real_prof.mkdir()
    link_prof = tmp_path / "link-prof"
    link_prof.symlink_to(real_prof)

    current = _make_state(tmp_path, user_data_dir=str(real_prof))
    args = cli.build_parser().parse_args(["start", "--profile", str(link_prof)])
    common.warn_if_mismatched(current, common.resolve_settings(args))
    assert capsys.readouterr().err == ""


def test_status_json_and_url_ws(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(home, bind="::1", port=9222)
    record.save(home / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == record.pid)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda port, bind="127.0.0.1": {
            "Browser": "Chrome/130.0",
            "webSocketDebuggerUrl": "ws://[::1]:9222/devtools/browser/live",
        },
    )

    assert cli.main(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["running"] is True
    assert payload["url"] == "http://[::1]:9222"
    assert payload["ws_url"] == "ws://[::1]:9222/devtools/browser/live"

    assert cli.main(["url"]) == 0
    assert capsys.readouterr().out.strip() == "http://[::1]:9222"

    assert cli.main(["url", "--ws"]) == 0
    assert capsys.readouterr().out.strip() == "ws://[::1]:9222/devtools/browser/live"


def test_status_stopped_and_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))

    assert cli.main(["status", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {"running": False, "state": "stopped"}

    record = _make_state(home)
    record.save(home / "state.json")
    monkeypatch.setattr(server, "alive", lambda _pid: False)

    assert cli.main(["status", "--json"]) == 1
    stale = json.loads(capsys.readouterr().out)
    assert stale["running"] is False
    assert stale["state"] == "stale"


def test_stop_and_restart_preserves_previous_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(
        home,
        port=9333,
        headless=False,
        gpu=True,
        proxy="http://127.0.0.1:7890",
        viewport="1440x900",
        extra_args=["--lang=zh-CN"],
    )
    record.save(home / "state.json")

    stopped_pids: list[int] = []
    monkeypatch.setattr(server, "alive", lambda pid: pid == record.pid)
    monkeypatch.setattr(server, "owns_process", lambda pid, prof: pid == record.pid)
    monkeypatch.setattr(server, "stop", lambda pid: stopped_pids.append(pid))

    assert cli.main(["stop"]) == 0
    assert stopped_pids == [record.pid]
    assert not (home / "state.json").exists()
    assert capsys.readouterr().out.strip() == "stopped"

    captured: list[cli.RunSettings] = []

    def fake_launch(
        settings: cli.RunSettings,
        directory: Path,
        state_path: Path,
        log_path: Path,
    ) -> tuple[state.State, dict[str, str]]:
        captured.append(settings)
        fresh = _make_state(directory, pid=99999, port=settings.port, headless=settings.headless)
        fresh.save(state_path)
        return fresh, {"Browser": "Chrome/131.0", "webSocketDebuggerUrl": fresh.endpoint}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    record.save(home / "state.json")
    assert cli.main(["restart"]) == 0
    assert len(captured) == 1
    assert captured[0].port == 9333
    assert captured[0].headless is False
    assert captured[0].gpu is True
    assert captured[0].proxy == "http://127.0.0.1:7890"
    assert captured[0].viewport == "1440x900"
    assert captured[0].extra == ["--lang=zh-CN"]
    capsys.readouterr()

    record.save(home / "state.json")
    assert cli.main(["restart", "--headless", "--no-gpu", "--port", "9555"]) == 0
    assert captured[1].headless is True
    assert captured[1].gpu is False
    assert captured[1].port == 9555
    assert "http://127.0.0.1:9555" in capsys.readouterr().out


def test_stop_reports_stale_and_reused_pid_honestly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(home, pid=77777)

    record.save(home / "state.json")
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    assert cli.main(["stop"]) == 0
    out_dead = capsys.readouterr().out.strip()
    assert "stale state" in out_dead and "already exited" in out_dead

    record.save(home / "state.json")
    killed: list[int] = []
    monkeypatch.setattr(server, "alive", lambda _pid: True)
    monkeypatch.setattr(server, "owns_process", lambda _pid, _prof: False)
    monkeypatch.setattr(server, "stop", lambda pid: killed.append(pid))
    assert cli.main(["stop"]) == 0
    assert killed == []
    out_reused = capsys.readouterr().out.strip()
    assert "belongs to another process" in out_reused and "not killed" in out_reused


def test_logs_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))

    assert cli.main(["logs"]) == 1
    assert "no log file" in capsys.readouterr().err

    home.mkdir(parents=True)
    (home / "chrome.log").write_text("line1\nline2\nline3\n", encoding="utf-8")
    assert cli.main(["logs", "-n", "2"]) == 0
    assert capsys.readouterr().out.splitlines() == ["line2", "line3"]


def test_build_mcp_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.delenv("CHROME_CDP_MCP_PACKAGE", raising=False)
    monkeypatch.setattr(
        mcp_cmd.shutil, "which", lambda name: "/usr/bin/npx" if name == "npx" else None
    )

    args = cli.build_parser().parse_args(
        ["mcp", "--mcp-package", "chrome-devtools-mcp@1.0.0", "--", "--isolated"]
    )
    exe, argv = mcp_cmd.build_mcp_argv(args, "http://127.0.0.1:9222")
    assert exe == "/usr/bin/npx"
    assert argv == [
        "/usr/bin/npx",
        "-y",
        "chrome-devtools-mcp@1.0.0",
        "--browserUrl",
        "http://127.0.0.1:9222",
        "--no-usage-statistics",
        "--no-performance-crux",
        "--isolated",
    ]

    local_bin = tmp_path / "chrome-devtools-mcp"
    local_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    local_bin.chmod(0o755)
    monkeypatch.setenv("CHROME_CDP_MCP_BIN", str(local_bin))
    args_opt_in = cli.build_parser().parse_args(["mcp", "--usage-statistics", "--performance-crux"])
    exe2, argv2 = mcp_cmd.build_mcp_argv(args_opt_in, "http://127.0.0.1:9222")
    assert exe2 == str(local_bin)
    assert argv2 == [str(local_bin), "--browserUrl", "http://127.0.0.1:9222"]


def test_doctor_json_and_mcp_bin_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(server, "find_chrome", lambda _c=None: "/usr/bin/google-chrome")
    monkeypatch.setattr(lifecycle, "probe_chrome_version", lambda _p: "Google Chrome 130.0")
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)

    assert cli.main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["chrome"]["ok"] is True
    assert report["chrome"]["version"] == "Google Chrome 130.0"
    assert report["server"]["running"] is False

    monkeypatch.setenv("CHROME_CDP_MCP_BIN", str(tmp_path / "missing-bin"))
    assert cli.main(["doctor", "--json"]) == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["mcp"]["ok"] is False
    assert bad["mcp"]["mcp_bin_executable"] is False


def test_multi_instance_ls_rm_and_stop_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    work_dir = state.state_dir("work")
    rec = _make_state(work_dir, pid=88888, port=9444, name="work")
    rec.save(work_dir / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == 88888)
    monkeypatch.setattr(server, "owns_process", lambda pid, _p: pid == 88888)
    monkeypatch.setattr(server, "process_group_rss_kb", lambda _pid: 204800)
    monkeypatch.setattr(
        server,
        "list_targets",
        lambda _p, bind="127.0.0.1", timeout=2.0: [
            {"id": "1", "type": "page", "url": "https://x"}
        ],
    )
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda _p, bind="127.0.0.1": {
            "Browser": "Chrome/131",
            "webSocketDebuggerUrl": rec.endpoint,
        },
    )

    assert cli.main(["ls", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["name"] == "work"
    assert rows[0]["tabs"] == 1
    assert rows[0]["rss_mb"] == 200.0

    # Refuse rm on default or running instance without --force.
    assert cli.main(["rm", "default"]) == 1
    assert cli.main(["rm", "work"]) == 1
    capsys.readouterr()

    stopped: list[int] = []
    monkeypatch.setattr(server, "stop", lambda pid: stopped.append(pid))
    assert cli.main(["stop", "--all"]) == 0
    assert stopped == [88888]
    capsys.readouterr()

    assert cli.main(["rm", "work"]) == 0
    assert not work_dir.exists()


def test_login_headed_takeover_and_resume_headless(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    prev = _make_state(home, pid=1001, port=9222, headless=True)
    prev.save(home / "state.json")

    alive_set = {1001}
    monkeypatch.setattr(server, "alive", lambda pid: pid in alive_set)
    monkeypatch.setattr(server, "owns_process", lambda _pid, _p: True)
    monkeypatch.setattr(server, "stop", lambda pid: alive_set.discard(pid))
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda _p, bind="127.0.0.1", **_kw: {
            "Browser": "Chrome/131",
            "webSocketDebuggerUrl": prev.endpoint,
        },
    )
    monkeypatch.setattr(lifecycle.session, "connect_browser", lambda *_a, **_k: _NoCookieClient())

    launches: list[tuple[bool, str]] = []

    def fake_launch(
        settings: cli.RunSettings,
        directory: Path,
        state_path: Path,
        log_path: Path,
        **kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        launches.append((settings.headless, kwargs.get("initial_url", "about:blank")))
        new_pid = 2002 if not settings.headless else 3003
        if settings.headless:
            alive_set.add(new_pid)
        st = _make_state(directory, pid=new_pid, port=settings.port, headless=settings.headless)
        st.save(state_path)
        return st, {"Browser": "Chrome/131", "webSocketDebuggerUrl": st.endpoint}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)
    assert cli.main(["login", "https://github.com/login"]) == 0
    assert launches == [(False, "https://github.com/login"), (True, "about:blank")]
    out = capsys.readouterr().out
    assert "resumed headless" in out
    assert "Session-only cookies created during login are captured" in out
    assert "no session-only cookies found" in out


def test_login_restores_session_only_cookies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    prev = _make_state(home, pid=1001, port=9222, headless=True)
    prev.save(home / "state.json")

    alive_set = {1001}
    headed_probes = {"count": 0}

    def fake_alive(pid: int) -> bool:
        if pid == 2002:
            headed_probes["count"] += 1
            return headed_probes["count"] == 1
        return pid in alive_set

    monkeypatch.setattr(server, "alive", fake_alive)
    monkeypatch.setattr(server, "owns_process", lambda _pid, _p: True)
    monkeypatch.setattr(server, "stop", lambda pid: alive_set.discard(pid))
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda _p, bind="127.0.0.1", **_kw: {
            "Browser": "Chrome/131",
            "webSocketDebuggerUrl": prev.endpoint,
        },
    )

    def fake_launch(
        settings: cli.RunSettings,
        directory: Path,
        state_path: Path,
        log_path: Path,
        **kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        new_pid = 3003 if settings.headless else 2002
        if settings.headless:
            alive_set.add(new_pid)
        st = _make_state(directory, pid=new_pid, port=settings.port, headless=settings.headless)
        st.save(state_path)
        return st, {"Browser": "Chrome/131", "webSocketDebuggerUrl": st.endpoint}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)

    cookie = {
        "name": "JSESSIONID",
        "value": "abc123",
        "domain": "sso.test",
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "sameSite": "Lax",
        "session": True,
        "expires": -1,
    }
    monkeypatch.setattr(
        lifecycle.session,
        "connect_browser",
        lambda *_a, **_k: _LoginCookieClient(cookie),
    )
    restored: list[dict[str, Any]] = []

    def fake_reinject(
        cookies: list[dict[str, Any]],
        _port: int,
        _bind: str = "127.0.0.1",
    ) -> int:
        restored.extend(cookies)
        return len(cookies)

    monkeypatch.setattr(lifecycle.session, "reinject_session_cookies", fake_reinject)
    verified: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        lifecycle,
        "_verify_login",
        lambda _record, url, keep_headed: verified.append((url, keep_headed)),
    )

    assert cli.main(["login", "https://sso.test/app"]) == 0
    out = capsys.readouterr().out
    assert "detected 1 new or changed session-only cookie(s)" in out
    assert "restored 1 session-only cookie(s)" in out
    assert [item["name"] for item in restored] == ["JSESSIONID"]
    assert verified == [("https://sso.test/app", False)]


def test_attach_url_normalization() -> None:
    assert common.normalize_attach_url("", 9333) == "http://127.0.0.1:9333"
    assert (
        common.normalize_attach_url("ws://127.0.0.1:9222/devtools/browser/abc", 9222)
        == "http://127.0.0.1:9222"
    )
    assert common.normalize_attach_url("example.test:9222", 9222) == "http://example.test:9222"
    assert common.attach_endpoint("http://example.test:9555") == ("example.test", 9555)

    with pytest.raises(server.ServerError, match="unsupported --attach scheme"):
        common.normalize_attach_url("https://example.test:9222", 9222)
    with pytest.raises(server.ServerError, match="invalid --attach port"):
        common.attach_endpoint("http://127.0.0.1:0")


def test_attach_records_and_detaches_external_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    endpoint = "ws://127.0.0.1:9555/devtools/browser/external"

    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda port, bind="127.0.0.1", **_kw: (
            {"Browser": "Chrome/131", "webSocketDebuggerUrl": endpoint}
            if port == 9555 and bind == "127.0.0.1"
            else None
        ),
    )
    stopped: list[int] = []
    monkeypatch.setattr(server, "stop", lambda pid: stopped.append(pid))

    assert cli.main(["start", "--attach", "http://127.0.0.1:9555"]) == 0
    record = state.State.load(home / "state.json")
    assert record is not None
    assert record.attached is True
    assert record.pid == 0
    assert record.port == 9555
    assert record.bind == "127.0.0.1"
    assert record.attach_url == "http://127.0.0.1:9555"
    capsys.readouterr()

    assert cli.main(["ls", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["mode"] == "attached"
    assert rows[0]["attached"] is True
    assert rows[0]["rss_mb"] is None

    assert cli.main(["stop"]) == 0
    assert stopped == []
    assert not (home / "state.json").exists()
    assert "detached" in capsys.readouterr().out


def test_attach_rejects_supervisor_login_and_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))

    assert cli.main(["start", "--attach", "--auto-restart"]) == 1
    assert "--attach cannot be combined" in capsys.readouterr().err

    record = _make_state(
        home,
        pid=0,
        attached=True,
        attach_url="http://127.0.0.1:9555",
    )
    record.save(home / "state.json")
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda *a, **_kw: {"Browser": "Chrome/131", "webSocketDebuggerUrl": record.endpoint},
    )

    assert cli.main(["login", "https://example.com"]) == 1
    assert "attach mode" in capsys.readouterr().err

    assert (
        cli.main(["login", "https://example.com", "--attach", "http://127.0.0.1:9555"])
        == 1
    )
    assert "attach mode" in capsys.readouterr().err

    assert cli.main(["restart"]) == 1
    assert "cannot restart an attached instance" in capsys.readouterr().err


def test_supervisor_argv_and_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    from chrome_cdp.cli import supervisor

    args = cli.build_parser().parse_args(
        ["start", "work", "--port", "9444", "--gpu", "--auto-restart", "--max-memory", "2048"]
    )
    settings = common.resolve_settings(args)
    assert settings.needs_supervisor is True
    argv = supervisor.settings_to_supervisor_argv(settings)
    assert "_supervise" in argv
    assert "--name" in argv and "work" in argv
    assert "--gpu" in argv
    assert "--auto-restart" in argv
    assert "--max-memory" in argv and "2048" in argv

    monkeypatch.setattr(
        server,
        "_process_cmdline",
        lambda _pid: "python3 -m chrome_cdp.cli _supervise --name work --port 9444",
    )
    assert server.owns_supervisor_process(100, "work")
    assert not server.owns_supervisor_process(100, "work2")
    assert not server.owns_supervisor_process(100, "default")
