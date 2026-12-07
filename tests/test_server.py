"""Unit tests for chrome_cdp.server."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from chrome_cdp import server


def test_switches_use_equals_form() -> None:
    flags = server.compose_flags(
        chrome="chrome",
        port=9222,
        bind="127.0.0.1",
        user_data_dir=Path("/tmp/p"),
    )
    assert "--remote-debugging-port=9222" in flags
    assert "--remote-debugging-address=127.0.0.1" in flags
    assert "--user-data-dir=/tmp/p" in flags
    assert not any(
        item in ("--remote-debugging-port", "--user-data-dir") for item in flags
    )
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


def test_find_chrome_missing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(server, "MACOS_APP_CANDIDATES", ())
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
    # Wait briefly for short-lived subprocess to finish.
    os.waitpid(pid, 0)
    assert log_path.exists()
    assert (log_path.stat().st_mode & 0o777) == 0o600
    assert "hello-log" in log_path.read_text(encoding="utf-8")


def test_alive_and_zombie_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server.alive(os.getpid())
    assert not server.alive(999_999_999)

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
    signals_sent: list[int] = []
    monkeypatch.setattr(server, "alive", lambda _pid: True)
    monkeypatch.setattr(server, "kill_group", lambda _pid, sig: signals_sent.append(sig))
    server.stop(12345, timeout=0.05)
    assert signals_sent == [signal.SIGTERM, signal.SIGKILL]


def test_owns_process_boundary_and_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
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
