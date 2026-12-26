"""Tests for Chrome 144+/162+ browser-WebSocket attach, token caching, wss, and MCP reuse."""

from __future__ import annotations

import contextlib
import io
import json
import socket
import struct
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import attach, cdp, cli, mcp_native, state, targets
from chrome_cdp.cli import common, mcp_cmd


def _read_ws_client_frame(conn: socket.socket) -> tuple[int, bytes] | None:
    head = conn.recv(2)
    if len(head) < 2:
        return None
    opcode = head[0] & 0x0F
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", conn.recv(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", conn.recv(8))[0]
    mask = conn.recv(4) if masked else b""
    payload = bytearray()
    while len(payload) < length:
        chunk = conn.recv(length - len(payload))
        if not chunk:
            return None
        payload.extend(chunk)
    if masked:
        for idx in range(length):
            payload[idx] ^= mask[idx % 4]
    return opcode, bytes(payload)


class _InspectMockServer:
    """Simulates Chrome 144+/162+ ``chrome://inspect/#remote-debugging``.

    Answers every plain HTTP ``/json/*`` probe with ``404 Not Found`` and serves
    CDP only over a browser-level WebSocket upgrade at ``/devtools/browser``,
    emitting ``x-devtools-auth-token`` on the handshake response.
    """

    def __init__(self, auth_token: str = "tok-chrome-162") -> None:
        self.auth_token = auth_token
        self.http_404_paths: list[str] = []
        self.received_auth_tokens: list[str | None] = []
        self.ws_handshakes = 0
        self.detached_sessions: list[str] = []
        self.targets: list[dict[str, Any]] = [
            {
                "targetId": "EXT00001",
                "type": "page",
                "title": "Extension Background",
                "url": "chrome-extension://abcdef/popup.html",
            },
            {
                "targetId": "PAGE0001",
                "type": "page",
                "title": "Dashboard",
                "url": "https://app.example.test/home",
            },
        ]
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._session_seq = 0
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self._sock.close()
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(3.0)
            raw = bytearray()
            while b"\r\n\r\n" not in raw:
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    return
                if not chunk:
                    return
                raw.extend(chunk)
            header_text = bytes(raw[: raw.index(b"\r\n\r\n")]).decode("latin-1")
            lines = header_text.split("\r\n")
            req_parts = lines[0].split()
            if len(req_parts) < 2:
                return
            path = req_parts[1]
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() != "websocket" or not path.startswith(
                "/devtools/browser"
            ):
                self.http_404_paths.append(path)
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return

            self.ws_handshakes += 1
            self.received_auth_tokens.append(headers.get(attach.AUTH_HEADER))
            accept = cdp.compute_accept_key(headers["sec-websocket-key"])
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                f"X-DevTools-Auth-Token: {self.auth_token}\r\n\r\n"
            )
            conn.sendall(resp.encode("ascii"))

            while not self._stop.is_set():
                try:
                    frame = _read_ws_client_frame(conn)
                except OSError:
                    break
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == cdp.OP_CLOSE:
                    conn.sendall(cdp.encode_frame(cdp.OP_CLOSE, payload[:2], masked=False))
                    break
                if opcode != cdp.OP_TEXT:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                reply = self._dispatch_cdp(msg)
                conn.sendall(
                    cdp.encode_frame(
                        cdp.OP_TEXT,
                        json.dumps(reply).encode("utf-8"),
                        masked=False,
                    )
                )

    def _dispatch_cdp(self, msg: dict[str, Any]) -> dict[str, Any]:
        msg_id = msg["id"]
        method = msg["method"]
        params = msg.get("params") or {}
        sid = msg.get("sessionId")
        result: dict[str, Any] = {}

        if method == "Browser.getVersion":
            result = {"product": "Chrome/162.0.0.0"}
        elif method == "Target.getTargets":
            result = {"targetInfos": list(self.targets)}
        elif method == "Target.getBrowserContexts":
            result = {"browserContextIds": [], "defaultBrowserContextId": "DEFAULT"}
        elif method == "Target.createTarget":
            new_id = f"NEW{len(self.targets) + 1:05d}"
            self.targets.append(
                {
                    "targetId": new_id,
                    "type": "page",
                    "title": "Created",
                    "url": str(params.get("url") or "about:blank"),
                }
            )
            result = {"targetId": new_id}
        elif method == "Target.closeTarget":
            tid = str(params.get("targetId") or "")
            before = len(self.targets)
            self.targets = [t for t in self.targets if t["targetId"] != tid]
            result = {"success": len(self.targets) < before}
        elif method == "Target.activateTarget":
            result = {}
        elif method == "Target.attachToTarget":
            self._session_seq += 1
            result = {"sessionId": f"flat-sid-{self._session_seq}"}
        elif method == "Target.detachFromTarget":
            self.detached_sessions.append(str(params.get("sessionId") or ""))
            result = {}
        elif method == "Runtime.evaluate":
            expr = str(params.get("expression") or "")
            if "location.href" in expr:
                result = {
                    "result": {
                        "type": "object",
                        "value": {
                            "url": "https://app.example.test/home",
                            "title": "Dashboard",
                            "ready": "complete",
                        },
                    }
                }
            else:
                result = {"result": {"type": "string", "value": "ok-from-ws"}}
        elif method == "Accessibility.getFullAXTree":
            result = {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"type": "role", "value": "RootWebArea"},
                        "name": {"type": "computedString", "value": "Dashboard"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "backendDOMNodeId": 101,
                        "role": {"type": "role", "value": "button"},
                        "name": {"type": "computedString", "value": "Continue"},
                    },
                ]
            }

        out: dict[str, Any] = {"id": msg_id, "result": result}
        if sid is not None:
            out["sessionId"] = sid
        return out


def test_chrome_144_inspect_404_fallback_token_cache_cli_and_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    srv = _InspectMockServer(auth_token="approval-uuid-162")
    try:
        assert cli.main(["start", "--attach", str(srv.port)]) == 0
        out, err = capsys.readouterr()
        assert f"ws://127.0.0.1:{srv.port}/devtools/browser" in out
        assert "waiting for Chrome remote-debugging approval" in err
        assert srv.http_404_paths == ["/json/version"]
        assert srv.received_auth_tokens == [None]

        rec = state.State.load(home / "state.json")
        assert rec is not None and rec.attached is True and rec.ws_only is True

        auth_file = home / attach.AUTH_TOKEN_FILE
        assert auth_file.is_file()
        if sys.platform != "win32":
            assert (auth_file.stat().st_mode & 0o777) == 0o600

        # Doctor validates 0600 on devtools-auth.json and accepts HTTP-404 inspect endpoints.
        assert cli.main(["doctor", "--attach", str(srv.port), "--json"]) == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["attach"]["ok"] is True
        assert doc["state_files"][attach.AUTH_TOKEN_FILE]["ok"] is True

        # Next CLI command sends the cached x-devtools-auth-token without prompting again,
        # and smart default target resolution skips chrome-extension:// at index 0.
        srv.auth_token = "renewed-approval"
        assert cli.main(["eval", "'hello'"]) == 0
        assert capsys.readouterr().out.strip() == "ok-from-ws"
        assert srv.received_auth_tokens[-1] == "approval-uuid-162"
        assert state.get_active_target(home) == "PAGE0001"
        assert srv.detached_sessions

        # Tab operations work end-to-end over Target.* without /json/list.
        assert cli.main(["tabs", "new", "https://app.example.test/second"]) == 0
        capsys.readouterr()
        assert cli.main(["tabs", "ls", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert len(listed) == 3
        assert srv.ws_handshakes == 4
        assert srv.received_auth_tokens[-2:] == ["renewed-approval", "renewed-approval"]

        # Stop clears state.json and devtools-auth.json while leaving the mock server open.
        assert cli.main(["stop"]) == 0
        assert "detached" in capsys.readouterr().out
        assert not auth_file.exists()
        assert not (home / "state.json").exists()
        # A connection completing after stop must not recreate the approval cache.
        with attach.connect_browser_ws(rec.endpoint, instance_dir=home):
            assert not auth_file.exists()
    finally:
        srv.close()


@pytest.mark.parametrize("mode", ["--native", "--slim"])
def test_mcp_first_attach_shares_the_approval_with_tools(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    srv = _InspectMockServer(auth_token="")
    try:
        calls = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": "browser_snap", "arguments": {}},
            }
            for i in (1, 2)
        ]
        monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(c) + "\n" for c in calls)))
        assert cli.main(["mcp", mode, "--attach", str(srv.port)]) == 0
        out, err = capsys.readouterr()
        assert out.count("Continue") >= 2
        assert srv.ws_handshakes == 1
        assert err.count("waiting for Chrome remote-debugging approval") == 1
    finally:
        srv.close()


def test_attach_diagnostics_never_print_url_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHROME_CDP_HOME", str(tmp_path / "home"))
    srv = _InspectMockServer()
    # Use credential sentinels that cannot collide with platform path names
    # such as macOS /private/var in captured diagnostics output.
    password = "s3cr3t-pass"
    key = "s3cr3t-key"
    url = f"ws://alice:{password}@127.0.0.1:{srv.port}/devtools/browser?key={key}"
    try:
        assert cli.main(["start", "--attach", url]) == 0
        for cmd in (["status"], ["ls"], ["doctor", "--attach", url]):
            assert cli.main([*cmd, "--json"]) == 0
            out, err = capsys.readouterr()
            assert password not in out + err and key not in out + err
            assert "<redacted>" in out
        assert cli.main(["url", "--ws"]) == 0
        assert capsys.readouterr().out.strip() == url
        assert cli.main(["stop"]) == 0
        assert cli.main(["start", "--attach", url.replace("/devtools/browser", "/missing")]) == 1
        err = capsys.readouterr().err
        assert password not in err and key not in err
    finally:
        srv.close()


def test_mcp_reuses_single_browser_websocket_across_tool_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    srv = _InspectMockServer(auth_token="mcp-token-1")
    try:
        args = cli.build_parser().parse_args(["start", "--attach", str(srv.port)])
        settings = common.resolve_settings(args)
        record, _, _ = common.ensure_attached(settings, warn_mismatch=False)
        handshakes_after_attach = srv.ws_handshakes

        mcp = mcp_native.NativeMCPServer(lambda: (record, home), slim=False)
        try:
            r1 = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "browser_tabs", "arguments": {"action": "list"}},
                }
            )
            assert r1 is not None and not r1["result"].get("isError")

            r2 = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "browser_snap", "arguments": {}},
                }
            )
            assert r2 is not None and "Continue" in r2["result"]["content"][0]["text"]

            r3 = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "browser_eval", "arguments": {"expression": "'ok'"}},
                }
            )
            assert r3 is not None and "ok-from-ws" in r3["result"]["content"][0]["text"]

            # All three MCP tool calls multiplexed over ONE persistent browser WebSocket.
            assert srv.ws_handshakes == handshakes_after_attach + 1
            assert len(srv.detached_sessions) == 2
        finally:
            mcp.close()
    finally:
        srv.close()


def test_auth_token_never_saved_for_remote_query_or_wss_and_urls_redact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for disallowed in (
        "wss://cdp.example.test/devtools/browser",
        "ws://192.168.1.20:9222/devtools/browser",
        "ws://127.0.0.1:9222/devtools/browser?token=inline",
        "ws://127.0.0.1:9222/devtools/page/PAGE1",
        "ws://app.localhost:9222/devtools/browser",
        "ws://localhost:9222/devtools/browser",
    ):
        attach.save_auth_token(tmp_path, disallowed, "secret-tok")
        assert attach.load_auth_token(tmp_path, disallowed) is None
    assert not (tmp_path / attach.AUTH_TOKEN_FILE).exists()
    local = "ws://127.0.0.1:9222/devtools/browser"
    attach.save_auth_token(tmp_path, local, "valid")
    assert attach.load_auth_token(tmp_path, local.replace("9222", "9223")) is None
    assert attach.load_auth_token(tmp_path, local.replace("127.0.0.1", "localhost")) is None
    assert attach.load_auth_token(tmp_path, local) == "valid"

    raw_wss = "wss://user:secret@cdp.example.test:8443/devtools/browser?apiKey=topsecret"
    redacted = attach.redact_url(raw_wss)
    assert "secret" not in redacted and "topsecret" not in redacted
    assert redacted == "wss://***@cdp.example.test:8443/devtools/browser?<redacted>"

    common.warn_if_remote_attach(raw_wss)
    err = capsys.readouterr().err
    assert "not a loopback address" in err
    assert "topsecret" not in err and "user:secret" not in err


def test_devtools_mcp_bridge_uses_ws_endpoint_for_ws_and_wss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/npx" if name == "npx" else None)
    args = cli.build_parser().parse_args(["mcp", "--devtools"])
    _, ws_argv = mcp_cmd.build_mcp_argv(args, "wss://cdp.example.test/devtools/browser?token=1")
    assert "--wsEndpoint" in ws_argv
    assert "--browserUrl" not in ws_argv

    _, http_argv = mcp_cmd.build_mcp_argv(args, "http://127.0.0.1:9222")
    assert "--browserUrl" in http_argv
    assert "--wsEndpoint" not in http_argv


def test_pick_default_target_prefers_web_pages_over_extension_targets() -> None:
    items = [
        {"id": "1", "type": "page", "url": "chrome-extension://abc/bg.html", "title": "Ext"},
        {"id": "2", "type": "page", "url": "chrome://settings/", "title": "Settings"},
        {"id": "3", "type": "page", "url": "https://example.com/", "title": "Example"},
    ]
    assert targets.pick_default_target(items)["id"] == "3"

    no_web = [
        {"id": "1", "type": "page", "url": "chrome-extension://abc/bg.html", "title": "Ext"},
        {"id": "2", "type": "page", "url": "about:blank", "title": ""},
    ]
    assert targets.pick_default_target(no_web)["id"] == "2"


def test_mcp_serve_closes_cached_ws_client_on_eof(tmp_path: Path) -> None:
    left, right = socket.socketpair()
    try:
        real_client = cdp.CDPClient(cdp.WebSocket(left))
        rec = state.State(
            pid=0,
            port=9222,
            bind="127.0.0.1",
            endpoint="ws://127.0.0.1:9222/devtools/browser",
            user_data_dir="",
            log_path="",
            chrome="Chrome/162",
            attached=True,
            attach_url="http://127.0.0.1:9222",
            ws_only=True,
        )
        srv = mcp_native.NativeMCPServer(lambda: (rec, tmp_path), slim=True)
        srv._browser_client = real_client
        srv._browser_endpoint = rec.endpoint
        out = io.StringIO()
        assert srv.serve(stdin=io.StringIO(""), stdout=out) == 0
        assert real_client.closed is True
    finally:
        right.close()
