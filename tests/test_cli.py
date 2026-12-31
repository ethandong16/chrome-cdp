"""Unit tests for chrome_cdp.cli."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import (
    browser,
    cli,
    contexts,
    mcp_native,
    profile_auth,
    server,
    session,
    snapshot,
    state,
    storage_state,
    targets,
)
from chrome_cdp.cli import common, lifecycle, mcp_cmd, supervisor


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


def test_build_parser_defers_viewer_and_native_mcp_imports() -> None:
    # Other tests import both modules during collection, so start with a fresh interpreter.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from chrome_cdp import cli\n"
            "cli.build_parser().parse_args(['snap'])\n"
            "for name in ('chrome_cdp.viewer', 'chrome_cdp.mcp_native'):\n"
            "    if name in sys.modules: print(name)",
        ],
        check=True,
        capture_output=True,
    )
    assert not result.stdout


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
    try:
        link_prof.symlink_to(real_prof, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")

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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stopped_pids.append(pid))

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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: killed.append(pid))
    assert cli.main(["stop"]) == 0
    assert killed == []
    out_reused = capsys.readouterr().out.strip()
    assert "belongs to another process" in out_reused and "not killed" in out_reused


@pytest.mark.parametrize(
    "args", [("stop", "work"), ("start", "work"), ("restart", "work"), ("rm", "work", "--force")]
)
def test_windows_waits_for_children_after_browser_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path))
    directory, path, _ = common.state_paths("work")
    record = _make_state(directory, name="work")
    record.save(path)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(state, "locked", lambda _: contextlib.nullcontext(True))
    monkeypatch.setattr(server, "alive", lambda _: False)
    monkeypatch.setattr(server, "stop", lambda *_a, **_kw: pytest.fail("signaled a dead PID"))

    def wait_for_children(pid: int) -> None:
        assert pid == record.pid
        raise server.ServerError("process tree is still running")

    monkeypatch.setattr(server, "wait_windows_tree", wait_for_children)
    assert cli.main(list(args)) == 1
    assert "process tree is still running" in capsys.readouterr().err
    assert state.State.load(path) == record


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
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/npx" if name == "npx" else None)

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
        lambda _p, bind="127.0.0.1", timeout=2.0: [{"id": "1", "type": "page", "url": "https://x"}],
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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stopped.append(pid))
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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: alive_set.discard(pid))
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda _p, bind="127.0.0.1", **_kw: {
            "Browser": "Chrome/131",
            "webSocketDebuggerUrl": prev.endpoint,
        },
    )
    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _NoCookieClient())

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
    monkeypatch.setattr(server, "stop", lambda pid, **kw: alive_set.discard(pid))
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
        session,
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

    monkeypatch.setattr(session, "reinject_session_cookies", fake_reinject)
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


def test_login_isolated_saves_pending_and_reminds_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(server, "activate_target", lambda *_a, **_k: True)

    launches: list[tuple[bool, str]] = []

    def fake_launch(
        settings: cli.RunSettings,
        directory: Path,
        state_path: Path,
        log_path: Path,
        **kwargs: Any,
    ) -> tuple[state.State, dict[str, str]]:
        launches.append((settings.headless, kwargs.get("initial_url", "about:blank")))
        pid = 3003 if settings.headless else 2002
        st = _make_state(directory, pid=pid, port=settings.port, headless=settings.headless)
        st.save(state_path)
        return st, {"Browser": "Chrome/131", "webSocketDebuggerUrl": st.endpoint}

    monkeypatch.setattr(common, "launch_and_record", fake_launch)

    isolated_calls: list[tuple[int, str, str]] = []

    def fake_isolated(port: int, url: str, bind: str = "127.0.0.1", **_k: Any) -> dict[str, Any]:
        isolated_calls.append((port, url, bind))
        return {"id": "T1", "browserContextId": "CTX", "url": url}

    monkeypatch.setattr(contexts, "create_isolated_target", fake_isolated)
    cookie = {
        "name": "JSESSIONID",
        "value": "abc123",
        "domain": "sso.test",
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "session": True,
        "expires": -1,
    }
    seen_contexts: list[str | None] = []

    class _ContextCookieClient:
        def send(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            **_kw: Any,
        ) -> dict[str, Any]:
            assert method == "Storage.getCookies"
            seen_contexts.append(str((params or {}).get("browserContextId") or ""))
            return {"cookies": [cookie]}

        def close(self) -> None:
            return None

        def __enter__(self) -> _ContextCookieClient:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr(session, "connect_browser", lambda *_a, **_k: _ContextCookieClient())

    assert cli.main(["login", "https://sso.test/app", "--isolated"]) == 0
    assert launches == [(False, "about:blank"), (True, "about:blank")]
    assert isolated_calls == [(9222, "https://sso.test/app", "127.0.0.1")]
    assert seen_contexts and all(item == "CTX" for item in seen_contexts)
    out = capsys.readouterr().out
    assert "isolated BrowserContext" in out
    assert "detected 1 cookie(s) in the isolated login context" in out
    assert "! login-detected" in out
    assert "chrome-cdp login --save --yes" in out
    pending = profile_auth.load_pending_login(home)
    assert pending is not None
    assert pending.url == "https://sso.test/app"
    assert [item["name"] for item in pending.cookies] == ["JSESSIONID"]


def test_login_save_confirmation_and_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    cookie = {
        "name": "JSESSIONID",
        "value": "abc123",
        "domain": "sso.test",
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "session": True,
        "expires": -1,
    }
    persistent = {
        "name": "theme",
        "value": "dark",
        "domain": "app.test",
        "path": "/",
        "secure": True,
        "httpOnly": False,
        "session": False,
        "expires": 4102444800.0,
    }
    profile_auth.save_pending_login(
        home,
        url="https://app.test",
        source_instance="default",
        cookies=[cookie, persistent],
    )

    def eof(*_args: Any, **_kwargs: Any) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert cli.main(["login", "--save"]) == 1
    assert "confirmation required" in capsys.readouterr().err
    assert profile_auth.load_pending_login(home) is not None

    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    assert cli.main(["login", "--save"]) == 0
    out = capsys.readouterr().out
    assert "pending login for https://app.test" in out
    assert "not saved; pending login discarded" in out
    assert profile_auth.load_pending_login(home) is None

    profile_auth.save_pending_login(
        home,
        url="https://app.test",
        source_instance="default",
        cookies=[cookie, persistent],
    )
    merged: list[list[dict[str, Any]]] = []

    def fake_merge(
        cookies: list[dict[str, Any]],
        storage: list[dict[str, Any]] | None = None,
    ) -> profile_auth.MergeResult:
        merged.append(cookies)
        assert storage == []
        return profile_auth.MergeResult(
            added=1,
            overwritten=1,
            persistent=1,
            session_only=1,
        )

    monkeypatch.setattr(lifecycle, "_merge_login_to_default", fake_merge)
    assert cli.main(["login", "--save", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "saved 2 cookie(s) to the default profile" in out
    assert "1 added, 1 overwritten" in out
    assert "private state file" in out
    assert [item["name"] for item in merged[0]] == ["JSESSIONID", "theme"]
    assert profile_auth.load_pending_login(home) is None

    assert cli.main(["login", "--save", "--isolated"]) == 1
    assert "--save cannot be combined with --isolated" in capsys.readouterr().err


def test_merge_login_to_default_targets_global_default_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(home, pid=2002, port=9222)
    ensured: list[cli.RunSettings] = []
    stopped: list[str] = []
    merged: list[tuple[int, str, list[dict[str, Any]], Path]] = []

    def fake_ensure(
        settings: cli.RunSettings,
        **kwargs: Any,
    ) -> tuple[state.State, dict[str, str], bool]:
        ensured.append(settings)
        return record, {"Browser": "Chrome/131"}, False

    def fake_merge_cookies(
        port: int,
        bind: str,
        cookies: list[dict[str, Any]],
        *,
        session_store_dir: Path,
        **_kwargs: Any,
    ) -> profile_auth.MergeResult:
        merged.append((port, bind, cookies, session_store_dir))
        return profile_auth.MergeResult(added=1, overwritten=0, persistent=1, session_only=0)

    storage_merged: list[tuple[int, str, list[dict[str, Any]]]] = []

    def fake_merge_storage(
        port: int,
        bind: str,
        entries: list[dict[str, Any]],
    ) -> tuple[int, int, int, int]:
        storage_merged.append((port, bind, entries))
        return 1, 2, 1, 3

    def fake_stop(name: str) -> None:
        stopped.append(name)

    monkeypatch.setattr(common, "ensure_detached", fake_ensure)
    monkeypatch.setattr(common, "stop_instance", fake_stop)
    monkeypatch.setattr(profile_auth, "merge_cookies", fake_merge_cookies)
    monkeypatch.setattr(storage_state, "merge_storage", fake_merge_storage)

    cookie = {"name": "SID", "value": "x", "domain": "app.test", "path": "/"}
    storage = [{"origin": "https://app.test", "local": {"token": "x"}, "session": {}}]
    result = lifecycle._merge_login_to_default([cookie], storage)
    assert result.added == 1
    assert result.storage_origins == 1
    assert result.storage_keys == 2
    assert result.indexeddb_databases == 1
    assert result.indexeddb_records == 3
    assert ensured[0].name == state.DEFAULT_INSTANCE
    assert ensured[0].port == 0
    assert ensured[0].headless is True
    assert merged == [(9222, "127.0.0.1", [cookie], home)]
    assert storage_merged == [(9222, "127.0.0.1", storage)]
    assert stopped == [state.DEFAULT_INSTANCE]


def test_attach_url_normalization(tmp_path: Path) -> None:
    assert common.normalize_attach_url("", 9333) == "http://127.0.0.1:9333"
    assert common.normalize_attach_url("9222") == "http://127.0.0.1:9222"
    assert common.normalize_attach_url("9222", 9333) == "http://127.0.0.1:9222"
    assert common.normalize_attach_url(" 65535 ", 9333) == "http://127.0.0.1:65535"
    assert common.normalize_attach_url("1") == "http://127.0.0.1:1"
    assert common.attach_endpoint(common.normalize_attach_url("9222")) == ("127.0.0.1", 9222)
    assert (
        common.normalize_attach_url("ws://127.0.0.1:9222/devtools/browser/abc", 9222)
        == "ws://127.0.0.1:9222/devtools/browser/abc"
    )
    assert (
        common.normalize_attach_url("ws://127.0.0.1:9222/devtools/browser/abc?token=x#frag", 9222)
        == "ws://127.0.0.1:9222/devtools/browser/abc?token=x"
    )
    assert (
        common.normalize_attach_url("ws://127.0.0.1:9222/devtools/page/TAB1#frag", 9222)
        == "http://127.0.0.1:9222"
    )
    assert (
        common.normalize_attach_url("wss://cdp.example.test/devtools/browser?token=sec#frag", 9222)
        == "wss://cdp.example.test/devtools/browser?token=sec"
    )
    assert common.attach_endpoint("wss://cdp.example.test/devtools/browser") == (
        "cdp.example.test",
        443,
    )
    assert (
        common.normalize_attach_url("http://127.0.0.1:9222/json/version?a=1#b", 9222)
        == "http://127.0.0.1:9222"
    )
    assert common.normalize_attach_url("example.test:9222", 9222) == "http://example.test:9222"
    assert common.normalize_attach_url("localhost:9333") == "http://localhost:9333"
    assert common.attach_endpoint("http://example.test:9555") == ("example.test", 9555)

    prof_dir = tmp_path / "ext-profile"
    prof_dir.mkdir()
    (prof_dir / "DevToolsActivePort").write_text(
        "9444\n/devtools/browser/uuid-144\n",
        encoding="utf-8",
    )
    assert (
        common.normalize_attach_url(str(prof_dir))
        == "ws://127.0.0.1:9444/devtools/browser/uuid-144"
    )
    assert (
        common.normalize_attach_url(str(prof_dir / "DevToolsActivePort"))
        == "ws://127.0.0.1:9444/devtools/browser/uuid-144"
    )

    with pytest.raises(server.ServerError, match="unsupported --attach scheme"):
        common.normalize_attach_url("https://example.test:9222", 9222)
    with pytest.raises(
        server.ServerError,
        match=r"invalid --attach port 0: expected 1\.\.65535 \(do not attach with --port 0\)",
    ):
        common.normalize_attach_url("0")
    with pytest.raises(
        server.ServerError,
        match=r"invalid --attach port 0: expected 1\.\.65535 \(do not attach with --port 0\)",
    ):
        common.normalize_attach_url("", 0)
    with pytest.raises(
        server.ServerError,
        match=r"invalid --attach port 70000: expected 1\.\.65535 \(do not attach with --port 0\)",
    ):
        common.normalize_attach_url("70000")
    with pytest.raises(
        server.ServerError,
        match=r"invalid --attach port 65536: expected 1\.\.65535 \(do not attach with --port 0\)",
    ):
        common.normalize_attach_url("65536")
    with pytest.raises(server.ServerError, match="invalid --attach port"):
        common.attach_endpoint("http://127.0.0.1:0")


def test_attach_bare_port_rejects_out_of_range_before_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    probed: list[tuple[int, str]] = []

    def fake_endpoint_alive(
        port: int,
        bind: str = "127.0.0.1",
        **_kw: Any,
    ) -> dict[str, str] | None:
        probed.append((port, bind))
        return None

    monkeypatch.setattr(server, "endpoint_alive", fake_endpoint_alive)

    assert cli.main(["start", "--attach", "0"]) == 1
    assert "invalid --attach port 0: expected 1..65535" in capsys.readouterr().err

    assert cli.main(["start", "--attach", "70000"]) == 1
    assert "invalid --attach port 70000: expected 1..65535" in capsys.readouterr().err

    assert probed == []


def test_attach_warns_for_non_loopback_endpoints(capsys: pytest.CaptureFixture[str]) -> None:
    common.warn_if_remote_attach("http://127.0.0.1:9222")
    common.warn_if_remote_attach("http://localhost:9222")
    common.warn_if_remote_attach("http://[::1]:9222")
    assert capsys.readouterr().err == ""

    common.warn_if_remote_attach("http://10.1.2.3:9222")
    err = capsys.readouterr().err
    assert "not a loopback address" in err
    assert "no authentication" in err

    common.warn_if_remote_attach("http://chrome.internal:9222")
    assert "not a loopback address" in capsys.readouterr().err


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
        "probe_http_version",
        lambda port, bind="127.0.0.1", **_kw: (
            ("ok", {"Browser": "Chrome/131", "webSocketDebuggerUrl": endpoint})
            if port == 9555 and bind == "127.0.0.1"
            else ("unreachable", None)
        ),
    )
    stopped: list[int] = []
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stopped.append(pid))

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

    assert cli.main(["login", "https://example.com", "--attach", "http://127.0.0.1:9555"]) == 1
    assert "attach mode" in capsys.readouterr().err

    assert cli.main(["restart"]) == 1
    assert "cannot restart an attached instance" in capsys.readouterr().err


def _prepare_tabs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, state.State]:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    home.mkdir(parents=True, exist_ok=True)
    record = _make_state(home)
    monkeypatch.setattr(
        common,
        "require_running",
        lambda args, auto_start=False: (record, home),
    )
    return home, record


def test_tabs_ls_json_and_parent_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _ = _prepare_tabs(tmp_path, monkeypatch)
    items = [
        {"id": "aaaa11112222", "url": "https://alpha.test", "title": "Alpha"},
        {"id": "bbbb33334444", "url": "https://beta.test", "title": ""},
    ]
    include_all_calls: list[bool] = []

    def fake_page_targets(
        port: int,
        bind: str = "127.0.0.1",
        *,
        include_all: bool = False,
    ) -> list[dict[str, Any]]:
        include_all_calls.append(include_all)
        return items

    monkeypatch.setattr(targets, "page_targets", fake_page_targets)
    state.set_active_target(home, items[0]["id"])

    assert cli.main(["tabs", "ls"]) == 0
    out = capsys.readouterr().out
    assert "* [0] aaaa1111  https://alpha.test | Alpha" in out
    assert "  [1] bbbb3333  https://beta.test" in out

    assert cli.main(["tabs", "--json", "ls"]) == 0
    assert json.loads(capsys.readouterr().out) == items
    assert cli.main(["tabs", "ls", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == items

    assert cli.main(["tabs", "--all", "ls"]) == 0
    assert include_all_calls[-1] is True
    assert cli.main(["tabs", "ls", "--all"]) == 0
    assert include_all_calls[-1] is True

    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_k: [])
    assert cli.main(["tabs", "ls"]) == 0
    assert "no tabs open" in capsys.readouterr().out


def test_tabs_new_focus_close_and_prune(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _ = _prepare_tabs(tmp_path, monkeypatch)
    items = [
        {"id": "aaaa11112222", "url": "https://alpha.test", "title": "Alpha"},
        {"id": "bbbb33334444", "url": "https://beta.test", "title": "Beta"},
    ]
    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_k: items)

    opened: list[tuple[str, str]] = []

    def fake_new(
        port: int,
        target_url: str = "about:blank",
        bind: str = "127.0.0.1",
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        opened.append((target_url, bind))
        return {"id": "cccc55556666", "url": target_url}

    monkeypatch.setattr(server, "new_target", fake_new)
    assert cli.main(["tabs", "new", "https://new.test"]) == 0
    out = capsys.readouterr().out
    assert "opened tab cccc5555  https://new.test" in out
    assert opened == [("https://new.test", "127.0.0.1")]
    assert state.get_active_target(home) == "cccc55556666"

    # Non-blank target with webSocketDebuggerUrl waits for initial navigation readiness.
    waited: list[str] = []
    monkeypatch.setattr(
        server,
        "new_target",
        lambda _p, target_url="about:blank", **_k: {
            "id": "dddd77778888",
            "url": target_url,
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/dddd",
        },
    )

    def fake_wait_ready(port: int, target: dict[str, Any], **_k: Any) -> dict[str, Any]:
        del port
        waited.append(str(target["id"]))
        return {**target, "url": "https://ready.test/"}

    monkeypatch.setattr(browser, "wait_for_target_ready", fake_wait_ready)
    assert cli.main(["tabs", "new", "https://ready.test"]) == 0
    assert waited == ["dddd77778888"]
    assert "https://ready.test/" in capsys.readouterr().out

    activated: list[str] = []

    def fake_activate(
        port: int,
        target_id: str,
        bind: str = "127.0.0.1",
        timeout: float = 2.0,
    ) -> bool:
        activated.append(target_id)
        return True

    monkeypatch.setattr(server, "activate_target", fake_activate)
    assert cli.main(["tabs", "focus", "0"]) == 0
    assert "focused aaaa1111" in capsys.readouterr().out
    assert activated == ["aaaa11112222"]
    assert state.get_active_target(home) == "aaaa11112222"

    closed: list[str] = []

    def fake_close(
        port: int,
        target_id: str,
        bind: str = "127.0.0.1",
        timeout: float = 2.0,
    ) -> bool:
        closed.append(target_id)
        return True

    monkeypatch.setattr(server, "close_target", fake_close)
    assert cli.main(["tabs", "close", "1"]) == 0
    assert closed == ["bbbb33334444"]
    assert "closed bbbb3333" in capsys.readouterr().out

    selected: dict[str, Any] = {}

    def fake_prune(
        all_targets: list[dict[str, Any]],
        *,
        active_id: str | None = None,
        keep: int | None = None,
        match_pattern: str | None = None,
        blank_only: bool = False,
        duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        selected.update(
            {
                "active_id": active_id,
                "keep": keep,
                "match_pattern": match_pattern,
                "blank_only": blank_only,
                "duplicates": duplicates,
            }
        )
        return [items[1]]

    monkeypatch.setattr(targets, "select_targets_to_prune", fake_prune)
    closed.clear()
    assert cli.main(["tabs", "prune", "--keep", "1"]) == 0
    assert selected["keep"] == 1
    assert closed == ["bbbb33334444"]

    closed.clear()
    assert cli.main(["tabs", "prune", "--dry-run"]) == 0
    assert closed == []
    assert "would close bbbb3333" in capsys.readouterr().out


def test_start_console_rejects_attach(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    supervised: list[cli.RunSettings] = []

    def fake_supervise(settings: cli.RunSettings) -> int:
        supervised.append(settings)
        return 0

    monkeypatch.setattr(supervisor, "supervise_loop", fake_supervise)

    assert cli.main(["start", "--console", "--attach", "http://127.0.0.1:9555"]) == 1
    assert supervised == []
    assert "--console cannot be combined with --attach" in capsys.readouterr().err

    assert cli.main(["start", "--console"]) == 0
    assert len(supervised) == 1


@pytest.mark.parametrize(
    ("flags", "expected_memory"),
    [
        (["--supervise"], None),
        (["--auto-restart"], None),
        (["--max-memory", "512"], 512),
    ],
)
def test_mcp_supervisor_flags_launch_detached_supervisor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    expected_memory: int | None,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    record = _make_state(home, pid=1234)
    launched: list[cli.RunSettings] = []

    def fake_launch(settings: cli.RunSettings) -> tuple[state.State, dict[str, str]]:
        launched.append(settings)
        return record, {"Browser": "Chrome/131"}

    monkeypatch.setattr(supervisor, "launch_detached_supervisor", fake_launch)
    monkeypatch.setattr(
        common,
        "ensure_detached",
        lambda _settings: pytest.fail("ensure_detached should not be used"),
    )

    class _FakeMCP:
        def __init__(self, ensure: Any, slim: bool = False) -> None:
            self.ensure = ensure

        def serve(self) -> int:
            chosen, directory = self.ensure()
            assert chosen is record
            assert directory == home
            return 0

    monkeypatch.setattr(mcp_native, "NativeMCPServer", _FakeMCP)
    assert cli.main(["mcp", "--native", *flags]) == 0
    assert len(launched) == 1
    assert launched[0].supervise is ("--supervise" in flags)
    assert launched[0].auto_restart is ("--auto-restart" in flags)
    assert launched[0].max_memory_mb == expected_memory


def test_doctor_checks_file_modes_and_mcp_tooling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    home.mkdir(parents=True)
    home.chmod(0o700)
    state_path = home / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    if sys.platform != "win32":
        state_path.chmod(0o644)
    log_path = home / "chrome.log"
    log_path.write_text("", encoding="utf-8")
    if sys.platform != "win32":
        log_path.chmod(0o600)

    monkeypatch.setattr(server, "find_chrome", lambda _c=None: "/usr/bin/google-chrome")
    monkeypatch.setattr(lifecycle, "probe_chrome_version", lambda _p: "Google Chrome 130.0")
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/npx" if name == "npx" else None,
    )

    if sys.platform != "win32":
        assert cli.main(["doctor"]) == 1
        text = capsys.readouterr().out
        assert "state_files  WARN (expected 0600: state.json)" in text
        assert "\u2014" not in text

        assert cli.main(["doctor", "--json"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert report["state_files"]["state.json"]["ok"] is False
        assert report["state_files"]["state.json"]["mode"] == "0o644"
        assert report["state_files"]["chrome.log"]["ok"] is True
        assert report["state_files"]["lock"]["exists"] is False
        assert report["state_files"]["handoff.json"]["exists"] is False
        assert report["mcp"]["ok"] is True
        assert report["mcp"]["devtools_ok"] is True
        assert report["mcp"]["npx"] == "/usr/bin/npx"

        state_path.chmod(0o600)
    assert cli.main(["doctor", "--json"]) == 0
    fixed = json.loads(capsys.readouterr().out)
    assert fixed["state_files"]["state.json"]["ok"] is True

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert cli.main(["doctor", "--json"]) == 0
    native = json.loads(capsys.readouterr().out)
    assert native["mcp"]["ok"] is True
    assert native["mcp"]["devtools_ok"] is False
    assert native["mcp"]["npx"] is None

    monkeypatch.setenv("CHROME_CDP_MCP_BIN", str(tmp_path / "missing-bin"))
    assert cli.main(["doctor", "--json"]) == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["mcp"]["ok"] is False
    assert bad["mcp"]["devtools_ok"] is False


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


def test_tabs_isolated_list_new_close_and_prune(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _ = _prepare_tabs(tmp_path, monkeypatch)
    items = [
        {"id": "aaaa11112222", "url": "https://auth.test", "title": "Auth"},
        {
            "id": "bbbb33334444",
            "url": "https://clean.test",
            "title": "Clean",
            "isolated": True,
            "browserContextId": "CTX_ISO_1",
        },
    ]
    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_k: list(items))
    monkeypatch.setattr(contexts, "annotate_targets", lambda raw, *_a, **_k: list(raw))

    # tabs ls marks isolated tabs in text and preserves metadata in --json.
    assert cli.main(["tabs", "ls"]) == 0
    out = capsys.readouterr().out
    assert "aaaa1111  https://auth.test | Auth" in out
    assert "bbbb3333  [isolated] https://clean.test | Clean" in out

    assert cli.main(["tabs", "ls", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[1]["isolated"] is True
    assert listed[1]["browserContextId"] == "CTX_ISO_1"

    # tabs new --isolated calls create_isolated_target and activates the tab.
    created_calls: list[str] = []

    def fake_create_isolated(
        _port: int,
        url: str = "about:blank",
        bind: str = "127.0.0.1",
        **_kw: Any,
    ) -> dict[str, Any]:
        del bind
        created_calls.append(url)
        return {
            "id": "cccc55556666",
            "url": url,
            "isolated": True,
            "browserContextId": "CTX_ISO_2",
        }

    monkeypatch.setattr(contexts, "create_isolated_target", fake_create_isolated)
    assert cli.main(["tabs", "new", "--isolated", "https://ephemeral.test"]) == 0
    out = capsys.readouterr().out
    assert "opened tab cccc5555  [isolated] https://ephemeral.test" in out
    assert created_calls == ["https://ephemeral.test"]
    assert state.get_active_target(home) == "cccc55556666"

    # tabs close on isolated tab clears cache and disposes empty isolated context.
    snapshot.save_cached_snapshot(
        home,
        "bbbb33334444",
        snapshot.Snapshot(url="https://clean.test", title="Clean", nodes=[]),
    )
    assert (home / "cache" / "bbbb33334444.json").exists()
    monkeypatch.setattr(server, "close_target", lambda *_a, **_k: True)
    disposed_calls: list[tuple[set[str] | None, set[str] | None]] = []

    def fake_dispose_empty(
        _port: int,
        bind: str = "127.0.0.1",
        *,
        candidate_ids: set[str] | None = None,
        closed_target_ids: set[str] | None = None,
        **_kw: Any,
    ) -> list[str]:
        del bind
        disposed_calls.append((candidate_ids, closed_target_ids))
        return ["CTX_ISO_1"]

    monkeypatch.setattr(contexts, "dispose_empty_contexts", fake_dispose_empty)
    assert cli.main(["tabs", "close", "1"]) == 0
    out = capsys.readouterr().out
    assert "closed bbbb3333  [isolated] https://clean.test" in out
    assert "disposed 1 isolated context(s)" in out
    assert disposed_calls == [({"CTX_ISO_1"}, {"bbbb33334444"})]
    assert not (home / "cache" / "bbbb33334444.json").exists()

    # tabs prune --isolated --dry-run reports victims and contexts without mutating.
    monkeypatch.setattr(contexts, "empty_isolated_contexts", lambda *_a, **_k: ["CTX_ISO_1"])
    disposed_calls.clear()
    assert cli.main(["tabs", "prune", "--isolated", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would close bbbb3333  [isolated] https://clean.test" in out
    assert "would dispose 1 isolated context(s)" in out
    assert disposed_calls == []

    # tabs prune --isolated closes isolated tabs and disposes all empty contexts.
    assert cli.main(["tabs", "prune", "--isolated"]) == 0
    out = capsys.readouterr().out
    assert "closed bbbb3333  [isolated] https://clean.test" in out
    assert "disposed 1 isolated context(s)" in out
    assert disposed_calls == [(None, {"bbbb33334444"})]

    # tabs prune --isolated with no open isolated tabs still disposes orphaned empty contexts.
    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_k: [items[0]])
    disposed_calls.clear()
    assert cli.main(["tabs", "prune", "--isolated"]) == 0
    assert "disposed 1 isolated context(s)" in capsys.readouterr().out
    assert disposed_calls == [(None, set())]


def test_doctor_windows_acls_and_version_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True)
    (home / "state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(server, "find_chrome", lambda _c=None: r"C:\Chrome\chrome.exe")
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")

    acl_output = "1\r\n1\r\n"

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert "--version" not in argv
        assert all(key.upper() != "PSMODULEPATH" for key in kw["env"])
        assert kw["timeout"] >= 30.0
        assert r'$env:PSModulePath = "$PSHOME\Modules"' in argv[-1]
        if "Get-Acl" in argv[-1]:
            assert r"Microsoft.PowerShell.Security\Get-Acl" in argv[-1]
            assert kw["env"]["CHROME_CDP_ACL_DIR"] == str(home)
            assert json.loads(kw["env"]["CHROME_CDP_ACL_NAMES"]) == [".", "state.json"]
            return subprocess.CompletedProcess(args=argv, returncode=0, stdout=acl_output)
        assert r"Microsoft.PowerShell.Management\Get-Item" in argv[-1]
        assert kw["env"]["CHROME_CDP_PROBE_BIN"] == r"C:\Chrome\chrome.exe"
        assert "-LiteralPath" in argv[-1]
        return subprocess.CompletedProcess(
            args=argv, returncode=0, stdout="Google Chrome 131.0.6778.86", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["doctor"]) == 0
    text = capsys.readouterr().out
    assert "Chrome 131.0.6778.86" in text
    assert "Windows ACLs" in text

    assert cli.main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["state_dir"]["ok"] is True
    assert report["state_dir"]["mode"] == "windows-acl"
    assert report["state_files"]["state.json"]["ok"] is True
    assert report["state_files"]["state.json"]["mode"] == "windows-acl"

    acl_output = "0\n0\n"
    assert cli.main(["doctor"]) == 1
    text = capsys.readouterr().out
    assert "restrict Windows ACLs" in text and "check Windows ACLs on state.json" in text
    acl_output = "1\n0\n"
    assert cli.main(["doctor", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["state_dir"]["ok"] and not report["state_files"]["state.json"]["ok"]
    acl_output = "1\n"
    assert cli.main(["doctor"]) == 1
    assert "could not read Windows ACLs" in capsys.readouterr().out


def test_mcp_devtools_windows_uses_subprocess_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    monkeypatch.setattr(sys, "platform", "win32")
    record = _make_state(home, pid=1234)
    monkeypatch.setattr(mcp_cmd, "_ensure_instance", lambda _s: record)
    monkeypatch.setattr(
        mcp_cmd,
        "build_mcp_argv",
        lambda _a, _url: ("npx.cmd", ["npx.cmd", "-y", "chrome-devtools-mcp"]),
    )
    ran: list[list[str]] = []

    def fake_run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["mcp", "--devtools"]) == 0
    assert ran == [["npx.cmd", "-y", "chrome-devtools-mcp"]]


def test_help_hides_internal_supervise_and_lists_12_native_tools() -> None:
    parser = cli.build_parser()
    top_help = parser.format_help()
    assert "_supervise" not in top_help
    for command in ("view", "handoff", "guide"):
        assert command in top_help

    mcp_help = next(
        action.choices["mcp"].format_help()
        for action in parser._actions
        if hasattr(action, "choices")
        and isinstance(action.choices, dict)
        and "mcp" in action.choices
    )
    assert "12 tools" in mcp_help


def test_warn_if_mismatched_covers_supervisor_and_launch_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    current = _make_state(tmp_path, supervisor_pid=None, auto_restart=False, max_memory_mb=None)
    args = cli.build_parser().parse_args(
        [
            "start",
            "--supervise",
            "--auto-restart",
            "--max-memory",
            "1024",
            "--user-agent",
            "CustomUA/1.0",
            "--extension",
            str(tmp_path / "ext"),
            "--extra-arg=--lang=en-US",
        ]
    )
    common.warn_if_mismatched(current, common.resolve_settings(args))
    err = capsys.readouterr().err
    for flag in (
        "--supervise",
        "--auto-restart",
        "--max-memory 1024",
        "--user-agent",
        "--extension",
        "--extra-arg",
    ):
        assert flag in err


def test_cmd_ls_dynamically_aligns_long_names_and_ipv6_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    long_name = "very-long-instance-name"
    inst_dir = state.state_dir(long_name)
    record = _make_state(inst_dir, name=long_name, bind="::1", port=19222, pid=77777)
    record.save(inst_dir / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == 77777)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda *_a, **_k: {"Browser": "Chrome/130.0", "webSocketDebuggerUrl": record.endpoint},
    )
    monkeypatch.setattr(server, "process_group_rss_kb", lambda _pid: 102400)
    monkeypatch.setattr(server, "list_targets", lambda *_a, **_k: [{"type": "page"}])

    assert cli.main(["ls"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0].index("STATE") == lines[1].index("running")
    assert lines[0].index("MODE") == lines[1].index("headless")
    assert "http://[::1]:19222" in lines[1]


def test_rm_waits_for_unresponsive_chrome_and_port_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path))
    directory, path, _ = common.state_paths("hung")
    record = _make_state(directory, name="hung")
    record.save(path)
    monkeypatch.setattr(server, "alive", lambda pid: pid == record.pid)
    monkeypatch.setattr(
        server, "owns_process", lambda pid, profile: profile == record.user_data_dir
    )
    monkeypatch.setattr(server, "endpoint_alive", lambda *_a, **_k: None)
    stopped: list[int] = []
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stopped.append(pid))
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: False)
    assert cli.main(["rm", "hung"]) == 1
    assert not stopped and path.exists()
    assert cli.main(["rm", "hung", "--force"]) == 1
    assert stopped == [record.pid] and path.exists()
    assert "still in use after shutdown" in capsys.readouterr().err
    monkeypatch.setattr(server, "wait_port_available", lambda *_a, **_k: True)
    assert cli.main(["rm", "hung", "--force"]) == 0
    assert not directory.exists()


def test_windows_tree_path_preserves_network_and_device_paths() -> None:
    assert lifecycle._windows_tree_path(r"C:\cdp\work") == r"\\?\C:\cdp\work"
    assert lifecycle._windows_tree_path(r"\\host\share\work") == r"\\?\UNC\host\share\work"
    for path in (r"\\?\C:\cdp\work", r"\\?\UNC\host\share\work", r"\\.\C:\cdp\work"):
        assert lifecycle._windows_tree_path(path) == path


def test_rm_removes_profile_files_beyond_windows_path_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "state 测试 é"))
    directory = state.state_dir("deep")
    root = Path("\\\\?\\" + str(directory)) if sys.platform == "win32" else directory
    icons = root / "chrome-profile" / "Default" / ("a" * 120) / ("b" * 120) / "Trusted Icons"
    icons.mkdir(parents=True)
    (icons / "128.png").write_bytes(b"icon")
    assert len(str(icons)) > 264
    assert cli.main(["rm", "deep", "--force"]) == 0
    assert not directory.exists()


def test_windows_rm_retries_sharing_violation_and_reports_other_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    directory = state.state_dir("busy")
    directory.mkdir(parents=True)
    attempts: list[Path] = []

    class SharingViolation(OSError):
        winerror = 32

    def remove(path: Path) -> None:
        attempts.append(path)
        if len(attempts) == 1:
            raise SharingViolation("sharing violation")
        raise OSError("disk unavailable")

    monkeypatch.setattr(shutil, "rmtree", remove)
    assert cli.main(["rm", "busy"]) == 1
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert attempts[0].name == directory.name
    assert "disk unavailable" in capsys.readouterr().err


def test_cmd_rm_restart_logs_and_login_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))

    # rm refuses default, missing, and running without --force; succeeds with --force.
    assert cli.main(["rm", "default"]) == 1
    assert "cannot remove the default instance" in capsys.readouterr().err

    assert cli.main(["rm", "missing-inst"]) == 1
    assert "does not exist" in capsys.readouterr().err

    inst_dir = state.state_dir("work")
    rec = _make_state(inst_dir, name="work", pid=55555)
    rec.save(inst_dir / "state.json")
    monkeypatch.setattr(server, "alive", lambda pid: pid == 55555)
    monkeypatch.setattr(server, "owns_process", lambda _pid, _p: True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda *_a, **_k: {"Browser": "Chrome/131", "webSocketDebuggerUrl": rec.endpoint},
    )
    stopped: list[int] = []
    monkeypatch.setattr(server, "stop", lambda pid, **kw: stopped.append(pid))
    monkeypatch.setattr(server, "port_available", lambda *_a, **_k: True)

    assert cli.main(["rm", "work"]) == 1
    assert "pass --force" in capsys.readouterr().err

    assert cli.main(["rm", "work", "--force"]) == 0
    assert stopped == [55555]
    assert not inst_dir.exists()
    assert "removed instance 'work'" in capsys.readouterr().out

    # logs missing vs existing tail.
    assert cli.main(["logs"]) == 1
    assert "no log file" in capsys.readouterr().err
    _, _, log_path = common.state_paths("default")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("line1\nline2\nline3\n", encoding="utf-8")
    assert cli.main(["logs", "-n", "2"]) == 0
    assert capsys.readouterr().out.splitlines() == ["line2", "line3"]

    # login refuses attach mode and supports --no-resume.
    att_dir = state.state_dir("ext")
    att = _make_state(att_dir, name="ext", pid=0, attached=True, attach_url="http://127.0.0.1:9222")
    att.save(att_dir / "state.json")
    assert cli.main(["login", "--name", "ext"]) == 1
    assert "attach mode" in capsys.readouterr().err
    assert cli.main(["restart", "--name", "ext"]) == 1
    assert "cannot restart an attached instance" in capsys.readouterr().err

    # login --no-resume leaves instance stopped after headed window closes.
    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(
        common,
        "launch_and_record",
        lambda s, d, sp, _lp, **_kw: (
            _make_state(d, pid=2222, port=s.port, headless=s.headless),
            {"Browser": "Chrome/131", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/x"},
        ),
    )
    assert cli.main(["login", "--no-resume", "example.com"]) == 0
    assert "instance left stopped" in capsys.readouterr().out


def test_verify_login_and_restart_cookie_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from chrome_cdp import browser

    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    rec = _make_state(home, pid=4444, port=9222)
    rec.save(home / "state.json")

    class _FakeVerifyPage:
        def __init__(self, auth: dict[str, Any] | None) -> None:
            self._auth = auth

        def __enter__(self) -> _FakeVerifyPage:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def open(self, *_a: Any, **_k: Any) -> None:
            return None

        def auth_state(self, **_k: Any) -> dict[str, Any] | None:
            return self._auth

    monkeypatch.setattr(
        browser.BrowserPage,
        "connect",
        classmethod(lambda cls, *_a, **_k: _FakeVerifyPage(None)),
    )
    lifecycle._verify_login(rec, "https://app.test", keep_headed=False)
    assert "login state verified" in capsys.readouterr().out

    monkeypatch.setattr(
        browser.BrowserPage,
        "connect",
        classmethod(
            lambda cls, *_a, **_k: _FakeVerifyPage(
                {"required": True, "confidence": "high", "reason": "visible password form"}
            )
        ),
    )
    lifecycle._verify_login(rec, "https://app.test", keep_headed=False)
    err = capsys.readouterr().err
    assert "still asks for auth" in err
    assert "--keep-headed" in err

    # restart captures and restores session-only cookies.
    monkeypatch.setattr(server, "alive", lambda pid: pid == 4444)
    monkeypatch.setattr(server, "owns_process", lambda _pid, _p: True)
    monkeypatch.setattr(server, "stop", lambda _pid, **kw: None)
    monkeypatch.setattr(server, "port_available", lambda *_a, **_k: True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda *_a, **_k: {"Browser": "Chrome/131", "webSocketDebuggerUrl": rec.endpoint},
    )
    monkeypatch.setattr(
        session,
        "capture_session_cookies",
        lambda *_a, **_k: [{"name": "SID", "value": "1", "domain": "app.test"}],
    )
    monkeypatch.setattr(session, "reinject_session_cookies", lambda *_a, **_k: 1)
    monkeypatch.setattr(
        common,
        "launch_and_record",
        lambda s, d, sp, _lp, **_kw: (
            _make_state(d, pid=5555, port=s.port, headless=s.headless),
            {"Browser": "Chrome/131", "webSocketDebuggerUrl": rec.endpoint},
        ),
    )
    assert cli.main(["restart"]) == 0
    out = capsys.readouterr().out
    assert "captured 1 session-only cookie(s)" in out
    assert "restored 1 session-only cookie(s)" in out


def test_launch_and_record_ephemeral_port_and_cleanup_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    settings = common.resolve_settings(cli.build_parser().parse_args(["start", "--port", "0"]))
    directory, state_path, log_path = common.state_paths("default")

    monkeypatch.setattr(server, "find_chrome", lambda _c=None: "/usr/bin/chrome")
    cleared: list[Path] = []
    monkeypatch.setattr(server, "clear_devtools_active_port", lambda p: cleared.append(p))
    monkeypatch.setattr(server, "launch", lambda *_a, **_k: 7171)
    monkeypatch.setattr(server, "alive", lambda pid: pid == 7171)
    monkeypatch.setattr(server, "owns_process", lambda pid, _profile: pid == 7171)
    monkeypatch.setattr(
        server,
        "wait_ready_with_port",
        lambda *_a, **_k: (45678, {"Browser": "Chrome/131", "webSocketDebuggerUrl": "ws://x/1"}),
    )

    rec, info = common.launch_and_record(settings, directory, state_path, log_path)
    assert cleared and rec.port == 45678 and info["Browser"] == "Chrome/131"
    assert state.State.load(state_path) is not None

    stopped: list[int] = []

    def stop(pid: int, *, profile: str) -> None:
        assert profile == rec.user_data_dir
        stopped.append(pid)

    def locked_state(_record: state.State, path: Path) -> None:
        raise PermissionError(f"locked file {path}")

    monkeypatch.setattr(server, "stop", stop)
    monkeypatch.setattr(state.State, "save", locked_state)
    with pytest.raises(server.ServerError, match=r"cannot save .*state\.json"):
        common.launch_and_record(settings, directory, state_path, log_path)
    assert stopped == [7171]
    assert state.State.load(state_path) == rec
    stopped.clear()

    # Failed readiness must stop only a process we still own.
    monkeypatch.setattr(
        server,
        "wait_ready_with_port",
        lambda *_a, **_k: (_ for _ in ()).throw(server.ServerError("timed out")),
    )
    with pytest.raises(server.ServerError, match="timed out"):
        common.launch_and_record(settings, directory, state_path, log_path)
    assert stopped == [7171]
    monkeypatch.setattr(server, "owns_process", lambda *_: False)
    with pytest.raises(server.ServerError, match="timed out"):
        common.launch_and_record(settings, directory, state_path, log_path)
    assert stopped == [7171]


def test_doctor_uses_running_ephemeral_port_and_warn_ignores_port_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    inst_dir = state.state_dir("ephem")
    rec = _make_state(inst_dir, name="ephem", pid=6161, port=46369)
    rec.save(inst_dir / "state.json")

    monkeypatch.setattr(server, "find_chrome", lambda _c=None: "/usr/bin/chrome")
    monkeypatch.setattr(lifecycle, "probe_chrome_version", lambda _p: "Google Chrome 131")
    monkeypatch.setattr(server, "alive", lambda pid: pid == 6161)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda port, **_k: (
            {"Browser": "Chrome/131", "webSocketDebuggerUrl": rec.endpoint}
            if port == 46369
            else None
        ),
    )

    assert cli.main(["doctor", "--name", "ephem", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["port"]["port"] == 46369
    assert payload["port"]["ok"] is True

    # --port 0 should not trigger a mismatch warning against the running ephemeral port.
    args = cli.build_parser().parse_args(["start", "--name", "ephem", "--port", "0"])
    common.warn_if_mismatched(rec, common.resolve_settings(args))
    assert capsys.readouterr().err == ""


def test_require_running_reports_active_supervisor_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    inst_dir = state.state_dir("sup")
    rec = _make_state(inst_dir, name="sup", pid=999999, port=9222, supervisor_pid=77777)
    rec.save(inst_dir / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == 77777)
    monkeypatch.setattr(server, "endpoint_alive", lambda *_a, **_k: None)
    monkeypatch.setattr(
        server, "owns_supervisor_process", lambda pid, name: (pid, name) == (77777, "sup")
    )

    args = cli.build_parser().parse_args(["snap", "--name", "sup"])
    with pytest.raises(server.ServerError, match="restarting under supervisor"):
        common.require_running(args, auto_start=False)


def test_main_handles_broken_pipe_and_timeout_help_mentions_seconds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.page,
        "cmd_snap",
        lambda _args: (_ for _ in ()).throw(BrokenPipeError("broken")),
    )
    assert cli.main(["snap"]) == 0
    assert capsys.readouterr().err == ""

    wait_help = cli.build_parser().format_help()
    assert "chrome-cdp" in wait_help
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["wait", "--help"])
    assert "timeout in seconds" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["open", "--help"])
    assert "navigation timeout in seconds" in capsys.readouterr().out


def test_mcp_ensure_warns_at_most_once_per_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    inst_dir = state.state_dir("default")
    rec = _make_state(inst_dir, name="default", pid=4444, port=9222)
    rec.save(inst_dir / "state.json")

    monkeypatch.setattr(server, "alive", lambda pid: pid == 4444)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda *_a, **_k: {"Browser": "Chrome/131", "webSocketDebuggerUrl": rec.endpoint},
    )

    captured_ensure: list[Any] = []

    class FakeServer:
        def __init__(self, ensure_fn: Any, **_kw: Any) -> None:
            self.ensure_fn = ensure_fn

        def serve(self) -> int:
            captured_ensure.append(self.ensure_fn)
            self.ensure_fn()
            self.ensure_fn()
            return 0

    from chrome_cdp import mcp_native

    monkeypatch.setattr(mcp_native, "NativeMCPServer", FakeServer)
    assert cli.main(["mcp", "--native", "--port", "9333"]) == 0
    err = capsys.readouterr().err
    assert err.count("warning: reusing existing instance") == 1
