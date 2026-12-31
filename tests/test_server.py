"""Unit tests for chrome_cdp.server."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from chrome_cdp import server


def _wait_exit(pid: int, timeout: float = 5.0) -> None:
    """Wait for a launched child process to exit on both POSIX and Windows."""
    if sys.platform != "win32":
        os.waitpid(pid, 0)
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server.alive(pid):
        time.sleep(0.02)
    assert not server.alive(pid), f"child process {pid} did not exit within {timeout}s"


def test_switches_use_equals_form() -> None:
    flags = server.compose_flags(
        chrome="chrome",
        port=9222,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
    )
    assert "--remote-debugging-port=9222" in flags
    assert "--remote-debugging-address=127.0.0.1" in flags
    assert f"--user-data-dir={Path('/tmp/p')}" in flags
    assert not any(item in ("--remote-debugging-port", "--user-data-dir") for item in flags)
    assert flags[-1] == "about:blank"


def test_headless_is_default_and_toggles() -> None:
    flags_default = server.compose_flags(
        chrome="chrome", port=1, bind="127.0.0.1", user_data_dir=Path("/tmp/p")
    )
    flags_headed = server.compose_flags(
        chrome="chrome",
        port=1,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
        headless=False,
    )
    assert "--headless=new" in flags_default
    assert "--headless=new" not in flags_headed


def test_extra_args_come_before_the_target() -> None:
    flags = server.compose_flags(
        chrome="chrome",
        port=1,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
        extra_args=["--lang=en-US"],
    )
    assert flags[-1] == "about:blank"
    assert flags[-2] == "--lang=en-US"


def test_sandbox_stays_on() -> None:
    flags = server.compose_flags(
        chrome="chrome",
        port=1,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
    )
    assert "--no-sandbox" not in flags


@pytest.mark.parametrize(
    ("bind", "expected_host"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("0.0.0.0", "127.0.0.1"),
        ("", "127.0.0.1"),
        ("192.168.1.5", "192.168.1.5"),
        ("::1", "::1"),
        ("[::1]", "::1"),
        ("::", "::1"),
    ],
)
def test_probe_host(bind: str, expected_host: str) -> None:
    assert server.probe_host(bind) == expected_host


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("127.0.0.1", 9222, "http://127.0.0.1:9222"),
        ("192.168.1.5", 9333, "http://192.168.1.5:9333"),
        ("::1", 9222, "http://[::1]:9222"),
        ("[::1]", 9222, "http://[::1]:9222"),
    ],
)
def test_format_http_url(host: str, port: int, expected: str) -> None:
    assert server.format_http_url(host, port) == expected


def test_free_port_and_port_available() -> None:
    port = server.free_port("127.0.0.1")
    assert port > 0
    assert server.port_available(port, "127.0.0.1")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))
        sock.listen(1)
        assert not server.port_available(port, "127.0.0.1")


def test_find_chrome_explicit_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "my-chrome"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)

    assert server.find_chrome(str(fake)) == str(fake)

    with pytest.raises(server.ServerError, match="not executable"):
        server.find_chrome(str(tmp_path / "missing-chrome"))

    monkeypatch.setenv("CHROME_PATH", str(fake))
    assert server.find_chrome() == str(fake)

    monkeypatch.setenv("CHROME_PATH", str(tmp_path / "missing-env-chrome"))
    with pytest.raises(server.ServerError, match="CHROME_PATH"):
        server.find_chrome()


def test_find_chrome_macos_app_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(sys, "platform", "darwin")

    app_bin = tmp_path / "Google Chrome"
    app_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    app_bin.chmod(0o755)

    monkeypatch.setattr(server, "MACOS_APP_CANDIDATES", (str(app_bin),))
    assert server.find_chrome() == str(app_bin)


def test_find_chrome_linux_fallback_when_path_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(sys, "platform", "linux")

    chrome_bin = tmp_path / "google-chrome"
    chrome_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    chrome_bin.chmod(0o755)

    monkeypatch.setattr(server, "LINUX_FALLBACK_PATHS", (str(chrome_bin),))
    assert server.find_chrome() == str(chrome_bin)


def test_find_chrome_missing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(server, "LINUX_FALLBACK_PATHS", ())
    monkeypatch.setattr(server, "MACOS_APP_CANDIDATES", ())
    monkeypatch.setattr(server, "WINDOWS_APP_RELPATHS", ())
    with pytest.raises(server.ServerError, match="no Chrome/Chromium binary found"):
        server.find_chrome()


def test_rotate_log_and_launch_permissions(tmp_path: Path) -> None:
    log_path = tmp_path / "state" / "chrome.log"
    log_path.parent.mkdir(parents=True)
    log_path.write_bytes(b"x" * 128)

    server.rotate_log(log_path, max_bytes=64)
    backup = log_path.with_name("chrome.log.1")
    assert backup.exists()
    assert backup.read_bytes() == b"x" * 128
    assert not log_path.exists()

    pid = server.launch([sys.executable, "-c", "print('hello-log')"], log_path)
    _wait_exit(pid)
    assert log_path.exists()
    if sys.platform != "win32":
        assert (log_path.stat().st_mode & 0o777) == 0o600
    assert "hello-log" in log_path.read_text(encoding="utf-8")


def test_alive_and_zombie_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server.alive(os.getpid())
    assert not server.alive(999_999_999)

    if sys.platform != "win32":
        monkeypatch.setattr(server, "_process_state", lambda _pid: "Z")
        assert not server.alive(os.getpid())


def test_owns_process_uses_cmdline_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        server,
        "_process_cmdline",
        lambda _pid: "/opt/chrome --user-data-dir=/tmp/prof-a --headless=new",
    )
    assert server.owns_process(1234, "/tmp/prof-a")
    assert not server.owns_process(1234, "/tmp/prof-b")


def test_macos_ps_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    # Force fallback path by pretending /proc does not exist.
    orig_is_dir = Path.is_dir
    orig_read_bytes = Path.read_bytes
    orig_read_text = Path.read_text

    def fake_is_dir(self: Path) -> bool:
        if str(self) == "/proc":
            return False
        return orig_is_dir(self)

    def fake_read_bytes(self: Path) -> bytes:
        if str(self).startswith("/proc/"):
            raise FileNotFoundError(self)
        return orig_read_bytes(self)

    def fake_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if str(self).startswith("/proc/"):
            raise FileNotFoundError(self)
        return orig_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "is_dir", fake_is_dir)
    monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)
    monkeypatch.setattr(Path, "read_text", fake_read_text)

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=["ps"], returncode=0, stdout="/Applications/Google Chrome --user-data-dir=/tmp/x\n"
        ),
    ):
        assert server.owns_process(42, "/tmp/x")

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(args=["ps"], returncode=0, stdout="Z+\n"),
    ):
        assert server._process_state(42) == "Z"


def test_stop_escalates_to_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        pytest.skip("SIGKILL is POSIX-only; Windows uses taskkill /F /T")
    signals_sent: list[int] = []
    monkeypatch.setattr(server, "alive", lambda _pid: True)
    monkeypatch.setattr(server, "kill_group", lambda _pid, sig: signals_sent.append(sig))
    server.stop(12345, timeout=0.05)
    assert signals_sent == [signal.SIGTERM, signal.SIGKILL]


def test_owns_process_boundary_and_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
    # Linux Chrome rewrites argv as a space-joined string without quoting paths.
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        server,
        "_process_cmdline",
        lambda _pid: "/opt/chrome --user-data-dir=/tmp/prof-ab --headless=new",
    )
    assert not server.owns_process(1234, "/tmp/prof-a")
    assert server.owns_process(1234, "/tmp/prof-ab")

    monkeypatch.setattr(
        server,
        "_process_cmdline",
        lambda _pid: "/opt/chrome --user-data-dir=/tmp/my prof --headless=new",
    )
    assert not server.owns_process(1234, "/tmp/my")
    assert server.owns_process(1234, "/tmp/my prof")

    monkeypatch.setattr(
        server,
        "_process_cmdline",
        lambda _pid: "/opt/chrome --user-data-dir=/tmp/prof-a about:blank",
    )
    assert server.owns_process(1234, "/tmp/prof-a")


def test_local_opener_bypasses_system_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.server
    import json
    import socketserver
    import threading

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            raw = json.dumps({"Browser": "Chrome/Test"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args: object) -> None:
            pass

    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")

    with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            info = server.endpoint_alive(port, bind="127.0.0.1", timeout=2.0)
            assert info == {"Browser": "Chrome/Test"}
        finally:
            httpd.shutdown()
            thread.join(timeout=2.0)


def test_wait_ready_with_ephemeral_port_reads_devtools_active_port(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / "DevToolsActivePort").write_text("41234\n/devtools/browser/abc\n", encoding="utf-8")
    monkeypatch.setattr(server, "alive", lambda _pid: True)
    monkeypatch.setattr(
        server,
        "endpoint_alive",
        lambda port, bind="127.0.0.1": (
            {
                "Browser": "Chrome/131",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/browser/abc",
            }
            if port == 41234
            else None
        ),
    )
    actual_port, info = server.wait_ready_with_port(0, 999, user_data_dir=prof, timeout=2.0)
    assert actual_port == 41234
    assert info["Browser"] == "Chrome/131"


def test_rotate_log_inplace_tail_lines_and_follow_rotation(tmp_path: Path) -> None:
    import io
    import threading
    import time

    log = tmp_path / "chrome.log"
    lines = [f"entry-{i:04d}" for i in range(500)]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert server.tail_lines(log, lines=3, chunk_size=64) == [
        "entry-0497",
        "entry-0498",
        "entry-0499",
    ]

    orig_ino = log.stat().st_ino
    assert server.rotate_log_inplace(log, max_bytes=128) is True
    assert log.stat().st_ino == orig_ino
    assert log.stat().st_size == 0
    assert (tmp_path / "chrome.log.1").stat().st_size > 128

    stream = io.StringIO()
    stop_ev = threading.Event()

    def wait_for(needle: str, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if needle in stream.getvalue():
                return
            time.sleep(0.01)
        raise AssertionError(f"timed out waiting for {needle!r} in {stream.getvalue()!r}")

    t = threading.Thread(
        target=server.follow_log,
        args=(log, stream),
        kwargs={"poll_interval": 0.02, "stop_event": stop_ev},
    )
    t.start()
    try:
        time.sleep(0.05)
        with log.open("a", encoding="utf-8") as fh:
            fh.write("before-rotate\n")
        wait_for("before-rotate")
        if sys.platform != "win32":
            os.replace(log, tmp_path / "chrome.log.1")
            log.write_text("after-rename\n", encoding="utf-8")
            wait_for("after-rename")
        with log.open("a", encoding="utf-8") as writer:
            assert server.rotate_log_inplace(log, max_bytes=1)
            writer.write("after-trunc\n")
        wait_for("after-trunc")
    finally:
        stop_ev.set()
        t.join(timeout=2.0)

    out = stream.getvalue()
    assert "before-rotate" in out
    if sys.platform != "win32":
        assert "after-rename" in out
    assert "after-trunc" in out


def test_compose_flags_explicit_options(tmp_path: Path) -> None:
    ext = tmp_path / "my-ext"
    flags = server.compose_flags(
        chrome="chrome",
        port=0,
        bind="127.0.0.1",
        user_data_dir=tmp_path / "p",
        gpu=True,
        extensions=[str(ext)],
        proxy="socks5://127.0.0.1:1080",
        viewport="1440x900",
        user_agent="CustomUA/1.0",
        initial_url="https://example.com",
    )
    assert "--remote-debugging-port=0" in flags
    assert "--disable-gpu" not in flags
    assert "--disable-extensions" not in flags
    assert f"--load-extension={ext.resolve(strict=False)}" in flags
    assert "--proxy-server=socks5://127.0.0.1:1080" in flags
    assert "--window-size=1440,900" in flags
    assert "--user-agent=CustomUA/1.0" in flags
    assert flags[-1] == "https://example.com"

    # Respects --enable-gpu / --load-extension passed via extra_args.
    flags_extra = server.compose_flags(
        chrome="chrome",
        port=9222,
        bind="127.0.0.1",
        user_data_dir=tmp_path / "p",
        extra_args=["--enable-gpu", "--load-extension=/tmp/e"],
    )
    assert "--disable-gpu" not in flags_extra
    assert "--disable-extensions" not in flags_extra

    with pytest.raises(server.ServerError):
        server.parse_viewport("invalid")


def test_format_duration() -> None:
    assert server.format_duration(42) == "42s"
    assert server.format_duration(125) == "2m05s"
    assert server.format_duration(900) == "15m"
    assert server.format_duration(3900) == "1h05m"
    assert server.format_duration(90000) == "1d1h"


def test_port_available_handles_active_listener_and_time_wait() -> None:
    # Active listener must still be reported as unavailable.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        assert server.port_available(port, "127.0.0.1") is False

        # Establish and actively close from server side to put (127.0.0.1, port) into TIME_WAIT.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as client:
            conn, _ = listener.accept()
            conn.close()
            client.recv(1)

    # Once the listener is gone, TIME_WAIT must not block reuse.
    assert server.port_available(port, "127.0.0.1") is True


def test_wait_port_available_waits_for_listener_close() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    try:
        assert (
            server.wait_port_available(port, "127.0.0.1", timeout=0.05, poll_interval=0.01) is False
        )

        def _close_soon() -> None:
            time.sleep(0.1)
            listener.close()

        closer = threading.Thread(target=_close_soon, daemon=True)
        closer.start()
        assert (
            server.wait_port_available(port, "127.0.0.1", timeout=2.0, poll_interval=0.02) is True
        )
        closer.join(timeout=1.0)
    finally:
        listener.close()


def test_stop_waits_for_lingering_group_members(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    signals_sent: list[int] = []
    checks = {"n": 0}

    def fake_other_alive(_pgid: int) -> bool:
        checks["n"] += 1
        return checks["n"] < 3

    monkeypatch.setattr(server, "alive", lambda _pid: False)
    monkeypatch.setattr(server, "_other_group_members_alive", fake_other_alive)
    monkeypatch.setattr(server, "kill_group", lambda _pid, sig: signals_sent.append(sig))

    server.stop(12345, timeout=1.0)
    assert signals_sent == [signal.SIGTERM]
    assert checks["n"] >= 3


@pytest.mark.parametrize("process_id", [-1, 0, 1])
def test_pid_guards_never_signal_init_or_own_group(
    process_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kill_calls: list[tuple[object, ...]] = []
    killpg_calls: list[tuple[object, ...]] = []
    win_calls: list[tuple[object, ...]] = []

    def fake_win_alive(pid: int) -> bool:
        win_calls.append(("alive", pid))
        return True

    def fake_win_taskkill(pid: int, *, force: bool = False) -> bool:
        win_calls.append(("taskkill", pid, force))
        return True

    monkeypatch.setattr(os, "kill", lambda *args: kill_calls.append(args))
    monkeypatch.setattr(os, "killpg", lambda *args: killpg_calls.append(args), raising=False)
    monkeypatch.setattr(server, "_win_alive", fake_win_alive)
    monkeypatch.setattr(server, "_win_taskkill", fake_win_taskkill)

    assert server.alive(process_id) is False
    server.kill_group(process_id, signal.SIGTERM)
    server.stop(process_id, timeout=0.01)

    assert kill_calls == []
    assert killpg_calls == []
    assert win_calls == []


def test_compose_flags_strips_ipv6_brackets(tmp_path: Path) -> None:
    flags = server.compose_flags(
        chrome="chrome",
        port=9222,
        bind="[::1]",
        user_data_dir=tmp_path / "p",
    )
    assert "--remote-debugging-address=::1" in flags
    assert not any("[::1]" in item for item in flags)


@pytest.mark.parametrize(
    ("bind", "expected_family"),
    [
        ("127.0.0.1", socket.AF_INET),
        ("0.0.0.0", socket.AF_INET),
        ("::1", socket.AF_INET6),
        ("[::1]", socket.AF_INET6),
        ("::", socket.AF_INET6),
        ("", socket.AF_INET),
    ],
)
def test_address_family(bind: str, expected_family: int) -> None:
    assert server._address_family(bind) == expected_family


def test_address_family_resolves_hostnames() -> None:
    assert server._address_family("localhost") in (socket.AF_INET, socket.AF_INET6)


def test_launch_tightens_existing_log_parent(tmp_path: Path) -> None:
    parent = tmp_path / "state"
    parent.mkdir(mode=0o755)
    if sys.platform != "win32":
        parent.chmod(0o755)
    log_path = parent / "chrome.log"

    pid = server.launch([sys.executable, "-c", "pass"], log_path)
    _wait_exit(pid)

    if sys.platform != "win32":
        assert (parent.stat().st_mode & 0o777) == 0o700
        assert (log_path.stat().st_mode & 0o777) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot rename an open log file")
def test_follow_log_survives_missing_file_during_rotation(tmp_path: Path) -> None:
    import io

    log_path = tmp_path / "chrome.log"
    log_path.write_text("before\n", encoding="utf-8")
    stream = io.StringIO()
    stop_event = threading.Event()
    thread = threading.Thread(
        target=server.follow_log,
        args=(log_path, stream),
        kwargs={"poll_interval": 0.01, "stop_event": stop_event},
    )
    thread.start()
    try:
        time.sleep(0.03)
        os.replace(log_path, tmp_path / "chrome.log.1")
        # The path is missing briefly, mimicking copytruncate/rename rotation.
        time.sleep(0.05)
        log_path.write_text("recreated\n", encoding="utf-8")
        time.sleep(0.05)
    finally:
        stop_event.set()
        thread.join(timeout=2.0)

    assert "recreated" in stream.getvalue()


def _force_no_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Path.is_dir

    def fake_is_dir(self: Path) -> bool:
        if str(self) == "/proc":
            return False
        return original(self)

    monkeypatch.setattr(Path, "is_dir", fake_is_dir)


def test_process_group_rss_kb_current_process() -> None:
    if sys.platform == "win32":
        from chrome_cdp import _win32

        pid = os.getpid()
        assert _win32.alive(pid) and _win32.command_line(pid)
        assert _win32.descendants(pid) is not None
        assert (_win32.tree_rss_kb(pid) or 0) > 0
        return
    if not Path("/proc").is_dir():
        pytest.skip("requires /proc")
    assert (server.process_group_rss_kb(os.getpgrp()) or 0) > 0


def test_process_group_rss_kb_ps_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    _force_no_proc(monkeypatch)
    stdout = "100 500 1024\n101 500 2048\n200 600 4096\n"
    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(args=["ps"], returncode=0, stdout=stdout),
    ):
        assert server.process_group_rss_kb(500) == 3072

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(args=["ps"], returncode=1, stdout=""),
    ):
        assert server.process_group_rss_kb(500) is None


def test_other_group_members_alive_ps_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    _force_no_proc(monkeypatch)
    monkeypatch.setattr(os, "killpg", lambda *_args: None, raising=False)

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=["ps"], returncode=0, stdout="500 S\n600 Z\n"
        ),
    ):
        assert server._other_group_members_alive(500) is True

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(args=["ps"], returncode=0, stdout="500 Z\n"),
    ):
        assert server._other_group_members_alive(500) is False


def test_other_group_members_alive_missing_group(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    def missing(*_args: object) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", missing, raising=False)
    assert server._other_group_members_alive(54321) is False


def test_close_target_retries_with_put_on_405(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    from email.message import Message

    calls: list[str] = []

    def fake_read(url: str, *, method: str = "GET", timeout: float = 2.0) -> bytes:
        calls.append(method)
        if method == "GET":
            raise urllib.error.HTTPError(url, 405, "Method Not Allowed", Message(), None)
        return b"ok"

    monkeypatch.setattr(server, "_local_http_read", fake_read)
    assert server.close_target(41234, "ABC", bind="127.0.0.1") is True
    assert calls == ["GET", "PUT"]


def test_activate_target_retries_with_put_on_405(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    from email.message import Message

    calls: list[str] = []

    def fake_read(url: str, *, method: str = "GET", timeout: float = 2.0) -> bytes:
        calls.append(method)
        if method == "GET":
            raise urllib.error.HTTPError(url, 405, "Method Not Allowed", Message(), None)
        return b"ok"

    monkeypatch.setattr(server, "_local_http_read", fake_read)
    assert server.activate_target(41234, "ABC", bind="127.0.0.1") is True
    assert calls == ["GET", "PUT"]


def test_close_target_reports_failure_when_both_methods_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error
    from email.message import Message

    def fake_read(url: str, *, method: str = "GET", timeout: float = 2.0) -> bytes:
        raise urllib.error.HTTPError(url, 500, "Server Error", Message(), None)

    monkeypatch.setattr(server, "_local_http_read", fake_read)
    assert server.close_target(41234, "ABC", bind="127.0.0.1") is False


def test_find_chrome_windows_candidates_and_pathext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("PROGRAMFILES(X86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    pf = tmp_path / "Program Files"
    chrome_exe = pf / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome_exe.parent.mkdir(parents=True)
    chrome_exe.write_bytes(b"MZ")
    chrome_exe.chmod(0o755)
    monkeypatch.setenv("PROGRAMFILES", str(pf))
    assert server.find_chrome() == str(chrome_exe)

    # PATHEXT lookup on Windows PATH without explicit .exe suffix.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    edge = bin_dir / "msedge.exe"
    edge.write_bytes(b"MZ")
    edge.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    assert server._which("msedge") == str(edge)


def test_windows_per_user_chrome_precedes_system_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("PROGRAMFILES(X86)", raising=False)
    local = tmp_path / "测试 é" / "Local AppData"
    programs = tmp_path / "Program Files"
    monkeypatch.setenv("PROGRAMFILES", str(programs))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    chrome = local / "Google/Chrome/Application/chrome.exe"
    edge = programs / "Microsoft/Edge/Application/msedge.exe"
    for exe in (chrome, edge):
        exe.parent.mkdir(parents=True)
        exe.touch(mode=0o755)
    assert server.find_chrome() == str(chrome)
    chrome.unlink()
    assert server.find_chrome() == str(edge)


def test_windows_cmdline_ownership_and_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")

    quoted_flag = (
        '"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" '
        '"--user-data-dir=C:\\Users\\Alice Smith\\chrome-profile" --headless=new'
    )
    monkeypatch.setattr(server, "_process_cmdline", lambda _pid: quoted_flag)
    assert server.owns_process(42, r"C:\Users\Alice Smith\chrome-profile")
    assert server.owns_process(42, r"c:\users\alice smith\chrome-profile")
    assert server.owns_process(42, "C:/Users/Alice Smith/chrome-profile")
    assert not server.owns_process(42, r"C:\Users\Alice")
    assert not server.owns_process(42, r"C:\Users\Alice Smith\chrome-profile2")

    quoted_val = 'chrome.exe --user-data-dir="C:\\Users\\Alice Smith\\prof" about:blank'
    monkeypatch.setattr(server, "_process_cmdline", lambda _pid: quoted_val)
    assert server.owns_process(42, r"C:\Users\Alice Smith\prof")
    assert not server.owns_process(42, r"C:\Users\Alice")

    sup_cmd = '"C:\\Python312\\python.exe" -m chrome_cdp.cli _supervise --name "work" --port 9444'
    monkeypatch.setattr(server, "_process_cmdline", lambda _pid: sup_cmd)
    assert server.owns_supervisor_process(99, "work")
    assert not server.owns_supervisor_process(99, "work2")


def test_windows_process_ownership_requires_distinct_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    api = mock.Mock()
    monkeypatch.setattr(server, "_win32", api)
    monkeypatch.setattr(server, "_process_cmdline", lambda pid: "command")
    profile = r"C:\Users\测试 é\example"
    flag = f"--user-data-dir={profile}"
    for args in [[f"--note=text {flag}"], [flag, flag + "2"], [flag + " --headless=new"]]:
        api.argv.return_value = ["chrome.exe", *args]
        assert not server.owns_process(42, profile)
    api.argv.return_value = ["chrome.exe", flag]
    assert server.owns_process(42, profile)
    api.argv.return_value = ["python.exe", "-c", "chrome_cdp.cli _supervise --name test"]
    assert not server.owns_supervisor_process(42, "test")
    api.argv.return_value = [
        "python.exe",
        "-m",
        "chrome_cdp.cli",
        "_supervise",
        "--name",
        "test",
        "--name=other",
    ]
    assert not server.owns_supervisor_process(42, "test")


def test_windows_stop_never_signals_a_reused_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(server, "_win32", None)
    checks = iter([False, True, False])
    monkeypatch.setattr(server, "alive", lambda _pid: next(checks))
    kill = mock.Mock()
    monkeypatch.setattr(server, "_win_taskkill", kill)
    server.stop(44, timeout=1)
    kill.assert_not_called()


def test_windows_stop_rechecks_ownership_while_holding_process_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    api = mock.MagicMock()
    api.descendants.return_value = set()
    monkeypatch.setattr(server, "_win32", api)
    monkeypatch.setattr(server, "alive", lambda pid: True)
    monkeypatch.setattr(server, "_process_cmdline", lambda pid: "unrelated")
    api.argv.return_value = ["other.exe"]
    kill = mock.Mock()
    monkeypatch.setattr(server, "_win_taskkill", kill)
    with pytest.raises(server.ServerError, match="cannot verify PID 44"):
        server.stop(44, profile=r"C:\profile")
    with pytest.raises(server.ServerError, match="cannot verify PID 45"):
        server.stop(45, supervisor_name="worker")
    assert api.process_handle.return_value.__exit__.call_count == 2
    kill.assert_not_called()


def test_windows_waits_for_descendants_without_signaling_child_pids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    api = mock.MagicMock()
    api.descendants.side_effect = [{45, 46}, set(), set(), set()]
    monkeypatch.setattr(server, "_win32", api)
    monkeypatch.setattr(server, "alive", lambda pid: pid == 46 and api.descendants.call_count < 3)
    kill = mock.Mock()
    monkeypatch.setattr(server, "_win_taskkill", kill)
    server.stop(44, timeout=1)
    assert api.descendants.call_count == 3
    kill.assert_not_called()
    monkeypatch.setattr(server, "alive", lambda pid: True)
    with pytest.raises(server.ServerError, match="still running"):
        server.stop(44, timeout=0.01)


def test_taskkill_ignores_localized_output() -> None:
    with mock.patch.object(subprocess, "run") as run:
        run.return_value.returncode = 0
        assert server._win_taskkill(123, force=True)
        assert run.call_args.kwargs["stdout"] == subprocess.DEVNULL
        assert run.call_args.kwargs["stderr"] == subprocess.DEVNULL


def test_windows_process_cmdline_and_tree_rss_kb(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(server, "_win32", None)
    modules = r"C:\Program Files\PowerShell\7\Modules"
    monkeypatch.setenv("PSMODULEPATH", modules)

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout='chrome.exe "--user-data-dir=C:\\tmp\\prof"\n',
        ),
    ) as run:
        assert server._process_cmdline(42) == 'chrome.exe "--user-data-dir=C:\\tmp\\prof"'
        assert "PSMODULEPATH" not in run.call_args.kwargs["env"]
        assert r'$env:PSModulePath = "$PSHOME\Modules"' in run.call_args.args[0][-1]
        assert r"CimCmdlets\Get-CimInstance" in run.call_args.args[0][-1]
        assert run.call_args.kwargs["timeout"] >= 30.0

    # Process tree: root 100 -> children 101, 102 -> grandchild 103; unrelated 200.
    tree_stdout = (
        "100 10 1048576\n101 100 2097152\n102 100 524288\n103 101 524288\n200 10 9999999\n"
    )
    assert server._parse_win_process_tree_rss_kb(tree_stdout, 100) == 4096
    assert server._parse_win_process_tree_rss_kb(tree_stdout, 999) is None

    with mock.patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=["powershell.exe"], returncode=0, stdout=tree_stdout
        ),
    ) as run:
        assert server.process_group_rss_kb(100) == 4096
        assert "PSMODULEPATH" not in run.call_args.kwargs["env"]
        assert r'$env:PSModulePath = "$PSHOME\Modules"' in run.call_args.args[0][-1]
        assert r"CimCmdlets\Get-CimInstance" in run.call_args.args[0][-1]
        assert run.call_args.kwargs["timeout"] >= 30.0
    assert os.environ["PSMODULEPATH"] == modules


def test_windows_stop_taskkill_and_launch_creationflags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(server, "_win32", None)

    # Graceful taskkill succeeds and process exits -> no forced kill.
    calls: list[bool] = []
    alive_checks = {"n": 0}

    def fake_alive(_pid: int) -> bool:
        alive_checks["n"] += 1
        return alive_checks["n"] == 1

    def fake_taskkill_ok(_pid: int, *, force: bool = False) -> bool:
        calls.append(force)
        return True

    def fake_taskkill_force_only(_pid: int, *, force: bool = False) -> bool:
        calls.append(force)
        return force

    monkeypatch.setattr(server, "alive", fake_alive)
    monkeypatch.setattr(server, "_win_taskkill", fake_taskkill_ok)
    server.stop(400, timeout=0.5)
    assert calls == [False]

    # Graceful taskkill rejected (e.g. headless process without window) -> immediate force kill.
    calls.clear()
    monkeypatch.setattr(server, "alive", lambda _pid: True not in calls)
    monkeypatch.setattr(server, "_win_taskkill", fake_taskkill_force_only)
    server.stop(400, timeout=0.05)
    assert calls == [False, True]

    # kill_group dispatches to _win_taskkill.
    calls.clear()
    server.kill_group(400, signal.SIGTERM)
    server.kill_group(400, signal.SIGINT)
    assert calls == [False, True]

    # launch on Windows passes creationflags instead of start_new_session.
    popen_kwargs_seen: list[dict[str, object]] = []

    class _FakeProc:
        pid = 4321

    def fake_popen(_argv: list[str], **kwargs: object) -> _FakeProc:
        popen_kwargs_seen.append(dict(kwargs))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    log_path = tmp_path / "win" / "chrome.log"
    assert server.launch(["chrome.exe"], log_path) == 4321
    assert "start_new_session" not in popen_kwargs_seen[-1]
    assert "creationflags" in popen_kwargs_seen[-1]


def test_alive_rechecks_when_process_state_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX os.kill(pid, 0) behavior")
    calls = {"n": 0}

    def fake_kill(_pid: int, _sig: int) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise ProcessLookupError

    monkeypatch.setattr(os, "kill", fake_kill)
    monkeypatch.setattr(server, "_process_state", lambda _pid: None)
    assert server.alive(4242) is False
    assert calls["n"] == 2


def test_stop_reaps_direct_zombie_child(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX zombie reaping")
    log_path = tmp_path / "zombie.log"
    pid = server.launch([sys.executable, "-c", "pass"], log_path)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and server.alive(pid):
        time.sleep(0.02)
    assert not server.alive(pid)
    server.stop(pid)
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
