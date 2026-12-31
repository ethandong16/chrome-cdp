"""Unit tests for the loopback viewer, handoff state, and related CLI/MCP wiring."""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, ClassVar

import pytest

from chrome_cdp import cdp, cli, mcp_native, server, state, targets, viewer
from chrome_cdp.cli import common


class _FakeCDPClient:
    """Stand-in for CDPClient recording viewer CDP calls."""

    created: ClassVar[list[_FakeCDPClient]] = []
    fail_on: ClassVar[set[str]] = set()

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.closed = False
        _FakeCDPClient.created.append(self)

    @classmethod
    def connect(cls, ws_url: str, *, timeout: float = 10.0) -> _FakeCDPClient:
        del ws_url, timeout
        return cls()

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        del session_id, timeout
        self.calls.append((method, dict(params) if params is not None else None))
        if method in self.fail_on:
            raise cdp.CDPError(f"boom: {method}")
        if method == "Runtime.evaluate":
            return {
                "result": {
                    "type": "object",
                    "value": {
                        "url": "https://example.test/",
                        "title": "Example",
                        "width": 1024,
                        "height": 768,
                    },
                }
            }
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"\xff\xd8jpegdata").decode("ascii")}
        return {}

    def close(self) -> None:
        self.closed = True


def _target() -> dict[str, Any]:
    return {
        "id": "AAAA11112222",
        "url": "https://example.test/",
        "title": "Example",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/AAAA11112222",
    }


def _prepare_viewer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _FakeCDPClient.created.clear()
    _FakeCDPClient.fail_on.clear()
    monkeypatch.setattr(viewer, "CDPClient", _FakeCDPClient)
    monkeypatch.setattr(
        targets,
        "resolve_target",
        lambda *_a, **_k: _target(),
    )
    monkeypatch.setattr(viewer, "notify_handoff", lambda _msg: False)


def _http(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def test_handoff_state_roundtrip_permissions_and_supersede(tmp_path: Path) -> None:
    with pytest.raises(viewer.ViewerError, match="cannot be empty"):
        viewer.create_handoff(tmp_path, message="   ")
    with pytest.raises(viewer.ViewerError, match="too long"):
        viewer.create_handoff(tmp_path, message="x" * (viewer.MAX_HANDOFF_MESSAGE_CHARS + 1))

    handoff = viewer.create_handoff(tmp_path, message="Log in, then press Done", target_id="T1")
    loaded = viewer.load_handoff(tmp_path)
    assert loaded == handoff
    assert loaded is not None and loaded.status == "pending"
    path = viewer.handoff_path(tmp_path)
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600

    assert viewer.complete_handoff(tmp_path, "wrong-id") is False
    assert viewer.complete_handoff(tmp_path, handoff.id) is True
    done = viewer.load_handoff(tmp_path)
    assert done is not None and done.status == "done" and done.completed_at is not None
    assert viewer.complete_handoff(tmp_path, handoff.id) is False

    other = viewer.create_handoff(tmp_path, message="Second")
    viewer.clear_handoff(tmp_path, handoff.id)
    assert viewer.load_handoff(tmp_path) == other
    viewer.clear_handoff(tmp_path, other.id)
    assert viewer.load_handoff(tmp_path) is None

    # A corrupt or malformed file is treated as absent.
    path.write_text("{not json", encoding="utf-8")
    assert viewer.load_handoff(tmp_path) is None
    path.write_text(json.dumps({"id": 1, "message": "bad"}), encoding="utf-8")
    assert viewer.load_handoff(tmp_path) is None


def test_wait_for_handoff_done_timeout_and_superseded(tmp_path: Path) -> None:
    handoff = viewer.create_handoff(tmp_path, message="Go")
    assert viewer.wait_for_handoff(tmp_path, handoff, timeout=1.0, poll_interval=0.01) == "timeout"

    other = viewer.create_handoff(tmp_path, message="Replacement")
    with pytest.raises(viewer.ViewerError, match="superseded"):
        viewer.wait_for_handoff(tmp_path, handoff, timeout=1.0, poll_interval=0.01)
    viewer.clear_handoff(tmp_path, other.id)

    current = viewer.create_handoff(tmp_path, message="Done soon")

    def _finish() -> None:
        time.sleep(0.03)
        assert viewer.complete_handoff(tmp_path, current.id)

    thread = threading.Thread(target=_finish)
    thread.start()
    try:
        assert viewer.wait_for_handoff(tmp_path, current, timeout=1.0, poll_interval=0.01) == "done"
    finally:
        thread.join(timeout=2.0)
    viewer.clear_handoff(tmp_path, current.id)


def test_viewer_session_cdp_methods_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path, target_spec="T1")

    info = session.state()
    assert info["connected"] is True
    assert info["url"] == "https://example.test/"
    assert info["title"] == "Example"
    assert info["viewport"] == {"width": 1024, "height": 768}
    assert info["target_id"] == "AAAA11112222"

    frame = session.capture_frame()
    assert frame == b"\xff\xd8jpegdata"

    assert session.dispatch_input({"action": "click", "x": 12, "y": 34}) == {
        "ok": True,
        "action": "click",
    }
    assert (
        session.dispatch_input({"action": "wheel", "x": 1, "y": 2, "delta_y": -120})["action"]
        == "wheel"
    )
    assert session.dispatch_input({"action": "key", "key": "Enter"})["action"] == "key"
    assert session.dispatch_input({"action": "text", "text": "hello"})["action"] == "text"

    client = _FakeCDPClient.created[-1]
    methods = [method for method, _params in client.calls]
    assert "Page.captureScreenshot" in methods
    assert methods.count("Input.dispatchMouseEvent") == 4  # click (move/press/release) + wheel
    assert methods.count("Input.dispatchKeyEvent") == 2
    assert ("Input.insertText", {"text": "hello"}) in client.calls
    click_press = next(
        params
        for method, params in client.calls
        if method == "Input.dispatchMouseEvent" and params and params.get("type") == "mousePressed"
    )
    assert click_press["x"] == 12.0 and click_press["y"] == 34.0
    assert click_press["button"] == "left" and click_press["buttons"] == 1

    for bad in (
        {"action": "bogus"},
        {"action": "click", "x": "bad", "y": 1},
        {"action": "click", "x": True, "y": 1},
        {"action": "click", "x": 1, "y": 1, "button": "fourth"},
        {"action": "click", "x": 1, "y": 1, "click_count": 0},
        {"action": "wheel", "x": 1, "y": 2, "delta_x": float("inf")},
        {"action": "key", "key": ""},
        {"action": "key", "key": "NotARealChordModifier+a"},
        {"action": "text", "text": 5},
        {"action": "text", "text": "x" * 10001},
    ):
        with pytest.raises(viewer.ViewerError) as excinfo:
            session.dispatch_input(bad)
        assert excinfo.value.status == 400

    # CDP failures become a disconnected state / ViewerError and close the client.
    _FakeCDPClient.fail_on.add("Runtime.evaluate")
    _FakeCDPClient.fail_on.add("Page.captureScreenshot")
    disconnected = session.state()
    assert disconnected["connected"] is False
    assert "browser connection failed" in disconnected["error"]
    with pytest.raises(viewer.ViewerError):
        session.capture_frame()
    assert client.closed is True
    session.close()


def test_viewer_http_auth_routes_and_handoff_done(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path, target_spec="T1")
    srv = viewer.ViewerServer(session, tmp_path, port=0, token="test-token")
    srv.start()
    try:
        token_query = "token=test-token"

        status, _headers, _body = _http(srv.port, "GET", "/")
        assert status == 403
        status, _headers, body = _http(srv.port, "GET", f"/?{token_query}")
        assert status == 200
        assert b'data-temporary="false"' in body
        assert b"/viewer.js?token=test-token" in body
        status, _headers, body = _http(srv.port, "GET", f"/viewer.js?{token_query}")
        assert status == 200
        assert b"refreshState" in body

        status, _headers, body = _http(srv.port, "GET", f"/api/health?{token_query}")
        assert status == 200 and json.loads(body) == {"ok": True}

        status, _headers, body = _http(srv.port, "GET", f"/api/state?{token_query}")
        assert status == 200
        payload = json.loads(body)
        assert payload["connected"] is True
        assert payload["handoff"] is None

        status, headers, body = _http(srv.port, "GET", f"/api/frame?{token_query}")
        assert status == 200
        assert headers["Content-Type"] == "image/jpeg"
        assert body == b"\xff\xd8jpegdata"

        input_body = json.dumps({"action": "click", "x": 5, "y": 6}).encode("utf-8")
        status, _headers, _body = _http(
            srv.port,
            "POST",
            f"/api/input?{token_query}",
            body=input_body,
            headers={"Content-Type": "application/json"},
        )
        assert status == 200

        # Wrong origin is rejected even with a valid token.
        status, _headers, _body = _http(
            srv.port,
            "POST",
            f"/api/input?{token_query}",
            body=input_body,
            headers={"Content-Type": "application/json", "Origin": "https://evil.test"},
        )
        assert status == 403

        status, _headers, _body = _http(srv.port, "POST", "/api/input", body=input_body)
        assert status == 403

        handoff = viewer.create_handoff(tmp_path, message="Please sign in", target_id="T1")
        status, _headers, body = _http(srv.port, "GET", f"/api/state?{token_query}")
        assert status == 200
        state_payload = json.loads(body)
        assert state_payload["handoff"]["id"] == handoff.id
        assert state_payload["handoff"]["message"] == "Please sign in"

        bad_done = json.dumps({"id": "wrong"}).encode("utf-8")
        status, _headers, _body = _http(
            srv.port,
            "POST",
            f"/api/handoff/done?{token_query}",
            body=bad_done,
            headers={"Content-Type": "application/json"},
        )
        assert status == 404
        barrier = threading.Barrier(2, timeout=5)

        def post_done() -> int:
            barrier.wait()
            status, _, _ = _http(
                srv.port,
                "POST",
                f"/api/handoff/done?{token_query}",
                body=json.dumps({"id": handoff.id}).encode(),
                headers={"Content-Type": "application/json"},
            )
            return status

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(post_done) for _ in range(2)]
            assert sorted(request.result() for request in requests) == [200, 404]
        done_handoff = viewer.load_handoff(tmp_path)
        assert done_handoff is not None and done_handoff.status == "done"

        # Invalid body and unknown route.
        status, _headers, _body = _http(
            srv.port,
            "POST",
            f"/api/input?{token_query}",
            body=b"{bad",
            headers={"Content-Type": "application/json"},
        )
        assert status == 400
        status, _headers, _body = _http(srv.port, "GET", f"/nope?{token_query}")
        assert status == 404

        # Frame failures return 503 JSON.
        _FakeCDPClient.fail_on.add("Page.captureScreenshot")
        status, _headers, body = _http(srv.port, "GET", f"/api/frame?{token_query}")
        assert status == 503
        assert "error" in json.loads(body)
    finally:
        srv.close()
    assert _FakeCDPClient.created[-1].closed is True


def test_rejected_post_delivers_403_without_parsing_request(tmp_path: Path) -> None:
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path, target_spec="T1")
    srv = viewer.ViewerServer(session, tmp_path, port=0, token="local-test")
    srv.start()
    try:
        for path, headers, error in [
            ("/api/input?token=local-test", {"Origin": "https://invalid.test"}, "forbidden origin"),
            ("/api/input", {}, "forbidden"),
        ]:
            # A body larger than the socket buffer used to cause a reset on Windows.
            status, _, body = _http(srv.port, "POST", path, body=b"x" * 262144, headers=headers)
            assert status == 403 and json.loads(body) == {"ok": False, "error": error}
    finally:
        srv.close()


def test_run_handoff_done_timeout_and_supersede(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    opened: list[str] = []
    monkeypatch.setattr(viewer, "open_viewer_url", lambda url: opened.append(url))

    ready = threading.Event()
    ready_urls: list[str] = []
    outcome_box: list[viewer.HandoffOutcome] = []

    def _ready(url: str, _handoff: viewer.Handoff) -> None:
        ready_urls.append(url)
        ready.set()

    def _runner() -> None:
        outcome_box.append(
            viewer.run_handoff(
                9222,
                "127.0.0.1",
                tmp_path,
                message="Log in, then press Done",
                target_spec="T1",
                timeout=5.0,
                on_viewer_ready=_ready,
                open_viewer=True,
            )
        )

    thread = threading.Thread(target=_runner)
    thread.start()
    assert ready.wait(timeout=3.0)
    url = ready_urls[0]
    assert opened == [url]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.hostname == "127.0.0.1"
    token = urllib.parse.parse_qs(parsed.query)["token"][0]
    port = parsed.port
    assert port is not None
    status, _, page = _http(port, "GET", f"/?token={token}")
    assert status == 200 and b'data-temporary="true"' in page
    pending = viewer.load_handoff(tmp_path)
    assert pending is not None and pending.status == "pending"
    # Hold the response past a full waiter poll and server shutdown cycle.
    send_json = viewer._ViewerHandler._send_json
    returned_early = threading.Event()

    def delayed_send(handler: viewer._ViewerHandler, status: int, payload: dict[str, Any]) -> None:
        thread.join(timeout=0.5)
        if not thread.is_alive():
            returned_early.set()
        send_json(handler, status, payload)

    with monkeypatch.context() as patch:
        patch.setattr(viewer._ViewerHandler, "_send_json", delayed_send)
        status, _, body = _http(
            port,
            "POST",
            f"/api/handoff/done?token={token}",
            body=json.dumps({"id": pending.id}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    assert not returned_early.is_set(), "run_handoff returned before sending the Done response"
    assert status == 200 and json.loads(body) == {"ok": True}
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    outcome = outcome_box[0]
    assert outcome.status == "done"
    assert outcome.target_id == "AAAA11112222"
    assert outcome.viewer_url == url
    assert viewer.load_handoff(tmp_path) is None

    # Timeout clears the pending handoff.
    timeout_outcome = viewer.run_handoff(
        9222,
        "127.0.0.1",
        tmp_path,
        message="Nobody is here",
        timeout=0.15,
    )
    assert timeout_outcome.status == "timeout"
    assert timeout_outcome.error is not None and "timed out" in timeout_outcome.error
    assert viewer.load_handoff(tmp_path) is None

    # A second handoff supersedes the first waiter and leaves the newer file intact.
    ready.clear()
    ready_urls.clear()
    outcome_box.clear()
    thread = threading.Thread(target=_runner)
    thread.start()
    assert ready.wait(timeout=3.0)
    replacement = viewer.create_handoff(tmp_path, message="Replacement")
    thread.join(timeout=5.0)
    assert outcome_box[0].status == "superseded"
    assert viewer.load_handoff(tmp_path) == replacement
    viewer.clear_handoff(tmp_path, replacement.id)

    with pytest.raises(viewer.ViewerError, match="timeout must be positive"):
        viewer.run_handoff(9222, "127.0.0.1", tmp_path, message="x", timeout=0)


def test_cli_guide_view_and_handoff_help_and_no_browser_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    assert cli.main(["guide"]) == 0
    guide_out = capsys.readouterr().out
    assert "Human handoff and live viewer" in guide_out
    assert "when no browser is listening" in guide_out
    assert "browser_handoff" in guide_out

    assert cli.main(["view"]) == 1
    err = capsys.readouterr().err
    assert "is not running" in err and "chrome-cdp start" in err and "chrome-cdp open URL" in err

    assert cli.main(["handoff", "Please log in"]) == 1
    err = capsys.readouterr().err
    assert "is not running" in err and "chrome-cdp start" in err

    for argv in (["view", "--help"], ["handoff", "--help"], ["guide", "--help"]):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(argv)
        assert "usage:" in capsys.readouterr().out


def test_cli_view_and_handoff_success_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    record = state.State(
        pid=123,
        port=9222,
        bind="127.0.0.1",
        endpoint="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "chrome-profile"),
        log_path=str(tmp_path / "chrome.log"),
        chrome="/usr/bin/chrome",
    )
    directory = tmp_path / "home"
    directory.mkdir(parents=True)
    monkeypatch.setattr(
        common, "require_running", lambda _args, auto_start=False: (record, directory)
    )
    monkeypatch.setattr(targets, "resolve_target", lambda *_a, **_k: _target())

    closed: list[bool] = []

    class _FakeViewerServer:
        def __init__(self, session: Any, directory: Path, *, port: int = 0) -> None:
            del session, directory, port
            self.url = "http://127.0.0.1:4567/?token=abc"
            self.port = 4567

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(viewer, "ViewerServer", _FakeViewerServer)
    assert cli.main(["view", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["url"] == "http://127.0.0.1:4567/?token=abc"
    assert payload["target"] == "AAAA11112222"
    assert closed == [True]

    seen: dict[str, Any] = {}

    def fake_run_handoff(
        port: int,
        bind: str,
        handoff_dir: Path,
        **kwargs: Any,
    ) -> viewer.HandoffOutcome:
        seen.update({"port": port, "bind": bind, "directory": handoff_dir, **kwargs})
        handoff = viewer.Handoff(id="h1", message=kwargs["message"], target_id="T1", created_at=1.0)
        ready = kwargs["on_viewer_ready"]
        ready("http://127.0.0.1:4567/?token=abc", handoff)
        return viewer.HandoffOutcome(
            status="done",
            handoff=handoff,
            viewer_url="http://127.0.0.1:4567/?token=abc",
            target_id="T1",
        )

    monkeypatch.setattr(viewer, "run_handoff", fake_run_handoff)
    assert cli.main(["handoff", "Please log in", "--timeout", "2.5"]) == 0
    out = capsys.readouterr().out
    assert "handoff  Please log in" in out
    assert "viewer   http://127.0.0.1:4567/?token=abc" in out
    assert "waiting for Done (timeout 2.5s)" in out
    assert "handoff completed" in out
    assert seen["port"] == 9222 and seen["timeout"] == 2.5
    assert cli.main(["handoff", "Please log in"]) == 0
    assert seen["timeout"] == viewer.DEFAULT_HANDOFF_TIMEOUT


def test_mcp_handoff_tool_and_guide_resource(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = state.State(
        pid=123,
        port=9222,
        bind="127.0.0.1",
        endpoint="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "chrome-profile"),
        log_path=str(tmp_path / "chrome.log"),
        chrome="/usr/bin/chrome",
    )
    srv = mcp_native.NativeMCPServer(lambda: (record, tmp_path))
    init = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    assert init is not None
    assert "instructions" in init["result"]
    assert init["result"]["capabilities"]["resources"]["listChanged"] is False
    assert init["result"]["capabilities"]["prompts"]["listChanged"] is False

    resources = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
    assert resources is not None
    assert resources["result"]["resources"][0]["uri"] == "chrome-cdp://guide/core"
    read = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "resources/read",
            "params": {"uri": "chrome-cdp://guide/core"},
        }
    )
    assert read is not None
    assert "Human handoff and live viewer" in read["result"]["contents"][0]["text"]
    missing = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "chrome-cdp://missing"},
        }
    )
    assert missing is not None and missing["error"]["code"] == -32002

    prompts = srv.handle_message({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})
    assert prompts is not None
    assert prompts["result"]["prompts"][0]["name"] == "chrome_cdp_workflow"
    prompt = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "prompts/get",
            "params": {"name": "chrome_cdp_workflow"},
        }
    )
    assert prompt is not None
    assert "chrome-cdp" in prompt["result"]["messages"][0]["content"]["text"]

    calls: list[dict[str, Any]] = []

    def fake_run_handoff(
        port: int,
        bind: str,
        directory: Path,
        **kwargs: Any,
    ) -> viewer.HandoffOutcome:
        calls.append({"port": port, "bind": bind, "directory": directory, **kwargs})
        handoff = viewer.Handoff(id="h1", message=kwargs["message"], target_id="T1", created_at=1.0)
        kwargs["on_viewer_ready"]("http://127.0.0.1:4567/?token=abc", handoff)
        return viewer.HandoffOutcome(
            status="done",
            handoff=handoff,
            viewer_url="http://127.0.0.1:4567/?token=abc",
            target_id="T1",
        )

    monkeypatch.setattr(viewer, "run_handoff", fake_run_handoff)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "browser_handoff",
                "arguments": {"message": "Log in", "timeout": 12, "target": "0"},
            },
        }
    )
    assert reply is not None
    assert "handoff completed" in reply["result"]["content"][0]["text"]
    assert calls[-1]["message"] == "Log in"
    assert calls[-1]["timeout"] == 12.0
    assert calls[-1]["target_spec"] == "0"
    assert calls[-1]["open_viewer"] is True
    assert calls[-1]["directory"] == tmp_path

    bad = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "browser_handoff", "arguments": {"message": "  "}},
        }
    )
    assert bad is not None and bad["error"]["code"] == -32602


def test_viewer_bind_does_not_use_reverse_dns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    monkeypatch.setattr(
        socket,
        "getfqdn",
        lambda _host: (_ for _ in ()).throw(AssertionError("reverse DNS should not run")),
    )
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path)
    srv = viewer.ViewerServer(session, tmp_path, port=0)
    try:
        assert srv.port > 0
    finally:
        srv.close()


def test_viewer_is_loopback_only() -> None:
    # The viewer is intentionally loopback-only: no --bind flag is exposed.
    parser = cli.build_parser()
    view_parser = next(
        action.choices["view"]
        for action in parser._actions
        if hasattr(action, "choices")
        and isinstance(action.choices, dict)
        and "view" in action.choices
    )
    assert "--bind" not in view_parser.format_help()
    assert viewer.VIEWER_HOST == "127.0.0.1"


def test_viewer_session_caches_connection_and_resets_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeCDPClient.created.clear()
    _FakeCDPClient.fail_on.clear()
    resolve_calls = 0

    def _resolve(*_a: Any, **_k: Any) -> dict[str, Any]:
        nonlocal resolve_calls
        resolve_calls += 1
        return _target()

    monkeypatch.setattr(viewer, "CDPClient", _FakeCDPClient)
    monkeypatch.setattr(targets, "resolve_target", _resolve)
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path)
    try:
        assert session.state()["connected"] is True
        assert session.capture_frame() == b"\xff\xd8jpegdata"
        assert session.dispatch_input({"action": "click", "x": 1, "y": 2})["ok"] is True
        assert resolve_calls == 1
        assert len(_FakeCDPClient.created) == 1

        _FakeCDPClient.fail_on.add("Runtime.evaluate")
        assert session.state()["connected"] is False
        _FakeCDPClient.fail_on.clear()
        assert session.state()["connected"] is True
        assert resolve_calls == 2
        assert len(_FakeCDPClient.created) == 2
    finally:
        session.close()


def test_viewer_session_drag_mouse_events_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path)
    try:
        assert session.dispatch_input(
            {"action": "mousedown", "x": 10, "y": 20, "button": "left", "click_count": 1}
        ) == {"ok": True, "action": "mousedown"}
        assert session.dispatch_input(
            {"action": "mousemove", "x": 30, "y": 40, "buttons": 1, "modifiers": 2}
        ) == {"ok": True, "action": "mousemove"}
        assert session.dispatch_input(
            {"action": "mouseup", "x": 30, "y": 40, "button": "left", "click_count": 1}
        ) == {"ok": True, "action": "mouseup"}

        client = _FakeCDPClient.created[-1]
        mouse_calls = [
            params for method, params in client.calls if method == "Input.dispatchMouseEvent"
        ]
        assert len(mouse_calls) == 3
        assert mouse_calls[0] == {
            "type": "mousePressed",
            "x": 10.0,
            "y": 20.0,
            "button": "left",
            "buttons": 1,
            "clickCount": 1,
            "modifiers": 0,
        }
        assert mouse_calls[1] == {
            "type": "mouseMoved",
            "x": 30.0,
            "y": 40.0,
            "button": "none",
            "buttons": 1,
            "modifiers": 2,
        }
        assert mouse_calls[2] == {
            "type": "mouseReleased",
            "x": 30.0,
            "y": 40.0,
            "button": "left",
            "buttons": 0,
            "clickCount": 1,
            "modifiers": 0,
        }

        for bad in (
            {"action": "mousedown", "x": 1, "y": 2, "button": "extra"},
            {"action": "mouseup", "x": 1, "y": 2, "click_count": 4},
            {"action": "mousemove", "x": 1, "y": 2, "buttons": -1},
            {"action": "mousemove", "x": 1, "y": 2, "buttons": 8},
            {"action": "mousemove", "x": 1, "y": 2, "buttons": True},
            {"action": "mousemove", "x": 1, "y": 2, "modifiers": 99},
        ):
            with pytest.raises(viewer.ViewerError) as excinfo:
                session.dispatch_input(bad)
            assert excinfo.value.status == 400
    finally:
        session.close()


@pytest.mark.parametrize("emit_during", ["Page.startScreencast", "Page.captureScreenshot", "poll"])
def test_viewer_mjpeg_stream_auth_frames_and_clean_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    emit_during: str,
) -> None:
    stream_clients: list[_FakeStreamClient] = []

    class _FakeStreamClient(_FakeCDPClient):
        def __init__(self) -> None:
            super().__init__()
            self.nowait_calls: list[tuple[str, dict[str, Any] | None]] = []
            self.buffer: list[dict[str, Any]] = []
            self.listeners: dict[str, cdp.EventCallback] = {}
            self.acked_on_dispatch = False
            stream_clients.append(self)

        def on(self, method: str, callback: cdp.EventCallback) -> None:
            self.listeners[method] = callback

        def _emit(self) -> None:
            event = {
                "method": "Page.screencastFrame",
                "params": {
                    "data": base64.b64encode(b"\xff\xd8streamframe").decode("ascii"),
                    "sessionId": 42,
                },
            }
            self.buffer.append(event)
            if callback := self.listeners.get("Page.screencastFrame"):
                callback(event)
            self.acked_on_dispatch = bool(self.nowait_calls)

        def send(
            self, method: str, params: dict[str, Any] | None = None, **kwargs: Any
        ) -> dict[str, Any]:
            if emit_during == method:
                self._emit()
            return super().send(method, params, **kwargs)

        def send_nowait(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            *,
            session_id: str | None = None,
            timeout: float = 10.0,
            discard_response: bool = False,
        ) -> int:
            del session_id, timeout
            assert discard_response
            self.nowait_calls.append((method, dict(params) if params is not None else None))
            return 1

        def poll_events(self, timeout: float = 0.05) -> list[dict[str, Any]]:
            if emit_during == "poll" and not self.nowait_calls:
                self._emit()
                return self.buffer.copy()
            time.sleep(min(timeout, 0.02))
            return []

        def drain_events(self) -> list[dict[str, Any]]:
            events, self.buffer = self.buffer, []
            return events

    monkeypatch.setattr(viewer, "CDPClient", _FakeStreamClient)
    monkeypatch.setattr(targets, "resolve_target", lambda *_a, **_k: _target())
    session = viewer.ViewerSession(9222, "127.0.0.1", instance_dir=tmp_path)
    srv = viewer.ViewerServer(session, tmp_path, port=0, token="stream-token")
    srv.start()
    try:
        status, _headers, _body = _http(srv.port, "GET", "/api/stream")
        assert status == 403

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        try:
            conn.request("GET", "/api/stream?token=stream-token")
            resp = conn.getresponse()
            assert resp.status == 200
            assert resp.getheader("Content-Type") == "multipart/x-mixed-replace; boundary=frame"
            chunks = bytearray()
            deadline = time.monotonic() + 3.0
            while b"\xff\xd8streamframe" not in chunks and time.monotonic() < deadline:
                chunks.extend(resp.read1(4096))
            assert b"--frame\r\n" in chunks
            assert b"Content-Type: image/jpeg\r\n" in chunks
            assert b"\xff\xd8jpegdata" in chunks or b"\xff\xd8streamframe" in chunks
        finally:
            conn.close()
    finally:
        srv.close()

    assert stream_clients
    assert any(method == "Page.startScreencast" for method, _params in stream_clients[-1].calls)
    assert stream_clients[-1].acked_on_dispatch
    assert stream_clients[-1].nowait_calls == [("Page.screencastFrameAck", {"sessionId": 42})]
    assert not stream_clients[-1].buffer
    assert session._latest_frame == b"\xff\xd8streamframe"
    assert session._frame_seq == (2 if emit_during == "poll" else 1)
    assert any(method == "Page.stopScreencast" for method, _params in stream_clients[-1].calls)


def test_open_viewer_url_and_notify_handoff_are_detached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[tuple[list[str], dict[str, Any]]] = []

    class _FakeProc:
        pass

    def _fake_popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        spawned.append((list(argv), dict(kwargs)))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(server, "find_chrome", lambda: "/usr/bin/google-chrome-stable")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("xdg-open", "notify-send") else None,
    )

    assert viewer.open_viewer_url("http://127.0.0.1:4567/?token=secret-tok") is True
    assert spawned[-1][0] == [
        "/usr/bin/google-chrome-stable",
        "--app=http://127.0.0.1:4567/?token=secret-tok",
    ]
    assert spawned[-1][1]["stdin"] is subprocess.DEVNULL
    assert spawned[-1][1]["stdout"] is subprocess.DEVNULL
    assert spawned[-1][1]["stderr"] is subprocess.DEVNULL
    assert spawned[-1][1]["start_new_session"] is True

    # Fallback to xdg-open when Chrome is missing.
    spawned.clear()
    monkeypatch.setattr(
        server,
        "find_chrome",
        lambda: (_ for _ in ()).throw(server.ServerError("no chrome")),
    )
    assert viewer.open_viewer_url("http://127.0.0.1:4567/?token=secret-tok") is True
    assert spawned[-1][0] == ["/usr/bin/xdg-open", "http://127.0.0.1:4567/?token=secret-tok"]

    # No-op on Linux without DISPLAY or WAYLAND_DISPLAY.
    spawned.clear()
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert viewer.open_viewer_url("http://127.0.0.1:4567/?token=secret-tok") is False
    assert viewer.notify_handoff("Please log in") is False
    assert spawned == []

    # Notification never includes any URL/token.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    assert viewer.notify_handoff("Please log in\nSecond line") is True
    assert spawned[-1][0] == [
        "/usr/bin/notify-send",
        "chrome-cdp: Action required",
        "Please log in",
    ]

    # macOS uses detached `open`.
    spawned.clear()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("open", "osascript") else None,
    )
    assert viewer.open_viewer_url("http://127.0.0.1:4567/?token=secret-tok") is True
    assert spawned[-1][0] == ["/usr/bin/open", "http://127.0.0.1:4567/?token=secret-tok"]


def test_run_handoff_cancel_progress_and_bring_to_front(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_viewer(monkeypatch, tmp_path)
    cancel_ev = threading.Event()
    progress_events: list[tuple[float, float, str]] = []

    def _runner() -> viewer.HandoffOutcome:
        return viewer.run_handoff(
            9222,
            "127.0.0.1",
            tmp_path,
            message="Need login",
            timeout=10.0,
            bring_to_front=True,
            cancel_event=cancel_ev,
            on_progress=lambda elapsed, total, msg: progress_events.append((elapsed, total, msg)),
            progress_interval=0.05,
        )

    box: list[viewer.HandoffOutcome] = []
    thread = threading.Thread(target=lambda: box.append(_runner()))
    thread.start()
    time.sleep(0.12)
    cancel_ev.set()
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert box[0].status == "cancelled"
    assert progress_events
    assert "Waiting for handoff in viewer:" in progress_events[0][2]
    assert any(
        method == "Page.bringToFront" for method, _params in _FakeCDPClient.created[-1].calls
    )


def test_mcp_handoff_default_timeout_progress_and_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = state.State(
        pid=123,
        port=9222,
        bind="127.0.0.1",
        endpoint="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "chrome-profile"),
        log_path=str(tmp_path / "chrome.log"),
        chrome="/usr/bin/chrome",
    )
    srv = mcp_native.NativeMCPServer(lambda: (record, tmp_path))
    seen_timeouts: list[float] = []
    started = threading.Event()
    cancelled = threading.Event()

    def fake_run_handoff(
        port: int,
        bind: str,
        directory: Path,
        **kwargs: Any,
    ) -> viewer.HandoffOutcome:
        del port, bind, directory
        seen_timeouts.append(kwargs["timeout"])
        handoff = viewer.Handoff(id="h1", message=kwargs["message"], target_id="T1", created_at=1.0)
        if kwargs.get("on_progress") is not None:
            kwargs["on_progress"](0.0, kwargs["timeout"], "Waiting for handoff in viewer: http://x")
        started.set()
        ev = kwargs.get("cancel_event")
        if ev is not None:
            ev.wait(timeout=5.0)
            if ev.is_set():
                cancelled.set()
        return viewer.HandoffOutcome(
            status="cancelled",
            handoff=handoff,
            viewer_url="http://127.0.0.1:4567/?token=abc",
            target_id="T1",
            error="handoff cancelled",
        )

    monkeypatch.setattr(viewer, "run_handoff", fake_run_handoff)

    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    in_stream = os.fdopen(in_r, "r", encoding="utf-8")
    out_stream = os.fdopen(out_w, "w", encoding="utf-8")
    writer = os.fdopen(in_w, "w", encoding="utf-8")
    reader = os.fdopen(out_r, "r", encoding="utf-8")

    server_thread = threading.Thread(target=srv.serve, args=(in_stream, out_stream), daemon=True)
    server_thread.start()
    try:
        # Call browser_handoff without explicit timeout -> defaults to 150.0.
        writer.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "browser_handoff",
                        "arguments": {"message": "Sign in"},
                        "_meta": {"progressToken": "tok-1"},
                    },
                }
            )
            + "\n"
        )
        writer.flush()
        assert started.wait(timeout=3.0)

        # Progress notification arrives immediately.
        progress_line = json.loads(reader.readline())
        assert progress_line["method"] == "notifications/progress"
        assert progress_line["params"]["progressToken"] == "tok-1"
        assert progress_line["params"]["total"] == 150.0

        # Server remains responsive to ping while browser_handoff is waiting.
        writer.write(json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}) + "\n")
        writer.flush()
        ping_reply = json.loads(reader.readline())
        assert ping_reply == {"jsonrpc": "2.0", "id": 11, "result": {}}

        # Cancel request 10 via notifications/cancelled.
        writer.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 10},
                }
            )
            + "\n"
        )
        writer.flush()
        assert cancelled.wait(timeout=3.0)
        assert seen_timeouts == [150.0]

        writer.close()
        server_thread.join(timeout=3.0)
        assert not server_thread.is_alive()
        out_stream.close()
        # Cancelled request must not emit a JSON-RPC response.
        assert reader.read() == ""
    finally:
        writer.close()
        reader.close()
        in_stream.close()
        out_stream.close()
