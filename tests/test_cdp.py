"""Unit tests for chrome_cdp.cdp (pure-Python RFC 6455 WebSocket + CDP client)."""

from __future__ import annotations

import contextlib
import json
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any, cast

import pytest

from chrome_cdp import cdp


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError
        buf.extend(chunk)
    return bytes(buf)


def _read_server_frame(sock: socket.socket) -> tuple[bool, int, bytes]:
    head = _recv_exact(sock, 2)
    fin = bool(head[0] & 0x80)
    opcode = head[0] & 0x0F
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    mask = _recv_exact(sock, 4) if masked else b""
    payload = _recv_exact(sock, length) if length else b""
    if masked:
        payload = cdp._mask_payload(payload, mask)
    return fin, opcode, payload


def _raw_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    out = bytearray()
    out.append((0x80 if fin else 0x00) | opcode)
    length = len(payload)
    if length < 126:
        out.append(length)
    elif length < 65536:
        out.append(126)
        out.extend(struct.pack("!H", length))
    else:
        out.append(127)
        out.extend(struct.pack("!Q", length))
    out.extend(payload)
    return bytes(out)


class _FakeWS:
    """Minimal WebSocket stand-in that replays queued text and then reports idle timeouts."""

    def __init__(self, messages: list[str] | None = None) -> None:
        self.messages = list(messages or [])
        self.sent: list[str] = []
        self.closed = False

    def send_text(self, text: str, *, timeout: float = 10.0) -> None:
        self.sent.append(text)

    def recv_text(self, *, timeout: float | None = 30.0) -> str:
        if self.messages:
            return self.messages.pop(0)
        raise cdp.CDPTimeoutError("idle")

    def close(self) -> None:
        self.closed = True


def _ws_socketpair() -> tuple[cdp.WebSocket, socket.socket]:
    local, peer = socket.socketpair()
    return cdp.WebSocket(local), peer


def _start_mock_ws(
    handler: Callable[[socket.socket], None],
    *,
    bad_accept: bool = False,
    piggyback: bytes = b"",
) -> tuple[str, threading.Thread, socket.socket]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def _run() -> None:
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(5.0)
                req = bytearray()
                while b"\r\n\r\n" not in req:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    req.extend(chunk)
                key = ""
                for line in req.decode("latin-1").split("\r\n"):
                    if line.lower().startswith("sec-websocket-key:"):
                        key = line.split(":", 1)[1].strip()
                accept = "INVALID==" if bad_accept else cdp.compute_accept_key(key)
                resp = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii") + piggyback
                conn.sendall(resp)
                if not bad_accept:
                    handler(conn)
        except OSError:
            pass
        finally:
            srv.close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return f"ws://127.0.0.1:{port}/devtools/page/test", thread, srv


def test_handshake_rejects_bad_accept() -> None:
    url, thread, _ = _start_mock_ws(lambda _c: None, bad_accept=True)
    with pytest.raises(cdp.CDPError, match="Sec-WebSocket-Accept"):
        cdp.WebSocket.connect(url, timeout=3.0)
    thread.join(timeout=3.0)


def test_websocket_fragmentation_ping_pong_large_and_piggyback() -> None:
    pongs: list[bytes] = []
    large_text = "A" * 70_000
    piggy = _raw_frame(cdp.OP_TEXT, b"hello-piggy")

    def handler(conn: socket.socket) -> None:
        # Send fragmented text with an interleaved PING frame.
        conn.sendall(_raw_frame(cdp.OP_TEXT, b"part1-", fin=False))
        conn.sendall(_raw_frame(cdp.OP_PING, b"ping-data"))
        conn.sendall(_raw_frame(cdp.OP_CONT, b"part2", fin=True))

        # Read the client's PONG reply.
        _, op, payload = _read_server_frame(conn)
        assert op == cdp.OP_PONG
        pongs.append(payload)

        # Echo large client frame (>65535 bytes -> 64-bit length header).
        _, op2, payload2 = _read_server_frame(conn)
        assert op2 == cdp.OP_TEXT
        conn.sendall(_raw_frame(cdp.OP_TEXT, payload2))

        # Close gracefully.
        conn.sendall(_raw_frame(cdp.OP_CLOSE, struct.pack("!H", 1000)))

    url, thread, _ = _start_mock_ws(handler, piggyback=piggy)
    with cdp.WebSocket.connect(url, timeout=3.0) as ws:
        assert ws.recv_text(timeout=3.0) == "hello-piggy"
        assert ws.recv_text(timeout=3.0) == "part1-part2"
        ws.send_text(large_text, timeout=3.0)
        assert ws.recv_text(timeout=3.0) == large_text
        with pytest.raises(cdp.CDPConnectionClosed):
            ws.recv_text(timeout=3.0)

    thread.join(timeout=3.0)
    assert pongs == [b"ping-data"]


def test_cdp_client_send_errors_events_and_dialog_interrupt() -> None:
    def handler(conn: socket.socket) -> None:
        # 1. Normal request + out-of-band event arriving first.
        _, _, raw1 = _read_server_frame(conn)
        req1 = json.loads(raw1)
        conn.sendall(
            _raw_frame(
                cdp.OP_TEXT,
                json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 1}}).encode(),
            )
        )
        conn.sendall(
            _raw_frame(
                cdp.OP_TEXT,
                json.dumps({"id": req1["id"], "result": {"value": 42}}).encode(),
            )
        )

        # 2. Error response.
        _, _, raw2 = _read_server_frame(conn)
        req2 = json.loads(raw2)
        conn.sendall(
            _raw_frame(
                cdp.OP_TEXT,
                json.dumps(
                    {"id": req2["id"], "error": {"code": -32000, "message": "boom"}}
                ).encode(),
            )
        )

        # 3. Blocking input command interrupted by javascriptDialogOpening.
        _, _, _raw3 = _read_server_frame(conn)
        conn.sendall(
            _raw_frame(
                cdp.OP_TEXT,
                json.dumps(
                    {
                        "method": "Page.javascriptDialogOpening",
                        "params": {"type": "alert", "message": "hi"},
                    }
                ).encode(),
            )
        )

    url, thread, _ = _start_mock_ws(handler)
    seen: list[str] = []
    with cdp.CDPClient.connect(url, timeout=3.0) as client:
        client.on("*", lambda ev: seen.append(str(ev["method"])))
        assert client.send("Runtime.evaluate", {"expression": "42"}) == {"value": 42}
        ev = client.wait_for_event("Page.loadEventFired", timeout=1.0)
        assert ev["params"]["timestamp"] == 1

        with pytest.raises(cdp.CDPCommandError, match="boom"):
            client.send("Bad.method")

        result, interrupted = client.send_or_event(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed"},
            interrupt_events={"Page.javascriptDialogOpening"},
            timeout=2.0,
        )
        assert result is None
        assert interrupted is not None
        assert interrupted["params"]["message"] == "hi"

    thread.join(timeout=3.0)
    assert "Page.loadEventFired" in seen
    assert "Page.javascriptDialogOpening" in seen


def test_mask_payload_roundtrip() -> None:
    mask = b"\x12\x34\x56\x78"
    for data in (b"", b"a", b"ab", b"abcd", b"hello world! " * 17):
        masked = cdp._mask_payload(data, mask)
        assert cdp._mask_payload(masked, mask) == data
        assert isinstance(masked, bytes)


def test_cdp_client_timeout() -> None:
    hold = threading.Event()

    def handler(conn: socket.socket) -> None:
        _read_server_frame(conn)
        hold.wait(timeout=2.0)

    url, thread, _ = _start_mock_ws(handler)
    try:
        with cdp.CDPClient.connect(url, timeout=2.0) as client, pytest.raises(cdp.CDPTimeoutError):
            client.send("Slow.call", timeout=0.1)
    finally:
        hold.set()
        thread.join(timeout=2.0)


def test_encode_frame_lengths() -> None:
    small = cdp.encode_frame(cdp.OP_TEXT, b"hi", masked=False)
    assert small[:2] == bytes([0x81, 2])
    med = cdp.encode_frame(cdp.OP_TEXT, b"x" * 200, masked=False)
    assert med[1] == 126
    assert struct.unpack("!H", med[2:4])[0] == 200
    big: Any = cdp.encode_frame(cdp.OP_BINARY, b"y" * 70_000, masked=False)
    assert big[1] == 127
    assert struct.unpack("!Q", big[2:10])[0] == 70_000


def test_partial_read_timeout_closes_socket() -> None:
    ws, peer = _ws_socketpair()
    try:
        # Send only the first byte of a frame header, then stall.
        peer.sendall(b"\x81")
        with pytest.raises(cdp.CDPTimeoutError):
            ws.recv_text(timeout=0.1)
        assert ws.closed is True
    finally:
        peer.close()


def test_idle_timeout_leaves_socket_usable() -> None:
    ws, peer = _ws_socketpair()
    try:
        with pytest.raises(cdp.CDPTimeoutError):
            ws.recv_text(timeout=0.05)
        assert ws.closed is False
        peer.sendall(_raw_frame(cdp.OP_TEXT, b"after-idle"))
        assert ws.recv_text(timeout=1.0) == "after-idle"
    finally:
        ws.close()
        peer.close()


def test_send_timeout_closes_socket() -> None:
    class _TimeoutSocket:
        def __init__(self) -> None:
            self.closed = False

        def settimeout(self, _timeout: float | None) -> None:
            return None

        def sendall(self, _data: bytes) -> None:
            raise TimeoutError("stalled write")

        def close(self) -> None:
            self.closed = True

    sock = _TimeoutSocket()
    ws = cdp.WebSocket(cast(socket.socket, sock))
    with pytest.raises(cdp.CDPTimeoutError):
        ws.send_text("hello", timeout=0.1)
    assert ws.closed is True
    assert sock.closed is True


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (bytes([0xC1, 0x00]), "reserved bits"),
        (cdp.encode_frame(cdp.OP_TEXT, b"masked", masked=True), "must not be masked"),
        (
            bytes([0x81, 127]) + struct.pack("!Q", 1 << 63),
            "most significant bit",
        ),
        (_raw_frame(cdp.OP_PING, b"", fin=False), "control frame"),
        (_raw_frame(cdp.OP_PING, b"x" * 126), "control frame"),
        (
            bytes([0x81, 127]) + struct.pack("!Q", cdp._MAX_FRAME_PAYLOAD + 1),
            "too large",
        ),
    ],
)
def test_frame_validation_rejects_invalid_server_frames(frame: bytes, message: str) -> None:
    ws, peer = _ws_socketpair()
    try:
        peer.sendall(frame)
        with pytest.raises(cdp.CDPError, match=message):
            ws.recv_text(timeout=1.0)
        assert ws.closed is True
    finally:
        peer.close()


def test_close_frame_is_echoed_once() -> None:
    received: list[tuple[bool, int, bytes]] = []

    def handler(conn: socket.socket) -> None:
        conn.sendall(_raw_frame(cdp.OP_CLOSE, struct.pack("!H", 1000)))
        with contextlib.suppress(EOFError, OSError):
            received.append(_read_server_frame(conn))

    url, thread, _ = _start_mock_ws(handler)
    ws = cdp.WebSocket.connect(url, timeout=3.0)
    with pytest.raises(cdp.CDPConnectionClosed):
        ws.recv_text(timeout=3.0)
    ws.close()
    thread.join(timeout=3.0)
    close_frames = [item for item in received if item[1] == cdp.OP_CLOSE]
    assert len(close_frames) == 1


def test_batch_routes_reordered_responses_and_dispatches_events() -> None:
    class _BatchWS(_FakeWS):
        def recv_text(self, *, timeout: float | None = 30.0) -> str:
            assert len(self.sent) == 2
            return super().recv_text(timeout=timeout)

    ws = _BatchWS(
        [
            json.dumps({"id": 2, "error": {"code": -1, "message": "unsupported"}}),
            json.dumps({"method": "Page.loadEventFired", "sessionId": "tab"}),
            json.dumps({"id": 1, "result": {"nodes": ["root"]}}),
        ]
    )
    root = cdp.CDPClient(cast(cdp.WebSocket, ws))
    client = cdp.CDPClient(root._ws, parent=root, default_session_id="tab")
    events: list[dict[str, Any]] = []
    client.on("Page.loadEventFired", events.append)
    ax, styles = client.send_with_optional(
        ("Accessibility.getFullAXTree", {}),
        ("DOMSnapshot.captureSnapshot", {"computedStyles": ["cursor"]}),
    )
    assert [json.loads(msg)["sessionId"] for msg in ws.sent] == ["tab", "tab"]
    assert ax == {"nodes": ["root"]}
    assert isinstance(styles, cdp.CDPCommandError) and styles.cdp_message == "unsupported"
    assert len(events) == 1
    assert not root._responses and not root._ignored_response_ids


def test_batch_timeout_discards_buffered_and_late_replies() -> None:
    ws = _FakeWS([json.dumps({"id": 2, "result": {}})])
    client = cdp.CDPClient(cast(cdp.WebSocket, ws))
    with pytest.raises(cdp.CDPTimeoutError):
        client.send_with_optional(("First.get", {}), ("Second.get", {}))
    assert not client._responses
    client._dispatch_message({"id": 1, "result": {}})
    assert not client._responses and not client._ignored_response_ids


def test_optional_timeout_keeps_primary_result_and_discards_late_response() -> None:
    ws = _FakeWS([json.dumps({"id": 1, "result": {"ok": True}})])
    client = cdp.CDPClient(cast(cdp.WebSocket, ws))
    result, error = client.send_with_optional(("First.get", {}), ("Second.get", {}))
    assert result == {"ok": True} and isinstance(error, cdp.CDPTimeoutError)
    client._dispatch_message({"id": 2, "result": {}})
    assert not client._responses and not client._ignored_response_ids


def test_required_error_does_not_wait_for_optional_read() -> None:
    ws = _FakeWS([json.dumps({"id": 1, "error": {"code": -1, "message": "missing"}})])
    client = cdp.CDPClient(cast(cdp.WebSocket, ws))
    with pytest.raises(cdp.CDPCommandError, match="missing"):
        client.send_with_optional(("First.get", {}), ("Second.get", {}))
    assert client._ignored_response_ids == {2}


def test_listener_errors_do_not_become_optional_read_failures() -> None:
    ws = _FakeWS(
        [
            json.dumps({"id": 1, "result": {}}),
            json.dumps({"method": "During.read"}),
        ]
    )
    client = cdp.CDPClient(cast(cdp.WebSocket, ws))

    def fail(event: dict[str, Any]) -> None:
        raise cdp.CDPCommandError("Listener.call", -1, "failed")

    client.on("During.read", fail)
    with pytest.raises(cdp.CDPCommandError, match=r"Listener\.call"):
        client.send_with_optional(("First.get", {}), ("Second.get", {}))
    assert client._ignored_response_ids == {2}


def test_send_timeout_prunes_pending_response() -> None:
    client = cdp.CDPClient(cast(cdp.WebSocket, _FakeWS()))
    with pytest.raises(cdp.CDPTimeoutError):
        client.send("Slow.call", timeout=0.01)
    assert client._responses == {}


def test_response_buffer_is_capped() -> None:
    client = cdp.CDPClient(cast(cdp.WebSocket, _FakeWS()))
    for msg_id in range(cdp._MAX_PENDING_RESPONSES + 10):
        client._dispatch_message({"id": msg_id, "result": {}})
    assert len(client._responses) == cdp._MAX_PENDING_RESPONSES
    assert 0 not in client._responses
    assert cdp._MAX_PENDING_RESPONSES + 9 in client._responses


def test_send_or_event_consumes_buffered_interrupt() -> None:
    fake = _FakeWS()
    client = cdp.CDPClient(cast(cdp.WebSocket, fake))
    client._dispatch_message(
        {
            "method": "Page.javascriptDialogOpening",
            "params": {"message": "hi"},
        }
    )
    result, event = client.send_or_event(
        "Input.dispatchKeyEvent",
        interrupt_events={"Page.javascriptDialogOpening"},
    )
    assert result is None
    assert event is not None
    assert event["params"]["message"] == "hi"
    assert fake.sent == []
    assert client.drain_events() == []


def test_poll_and_drain_events() -> None:
    fake = _FakeWS(
        [
            json.dumps({"method": "Page.loadEventFired", "params": {"n": 1}}),
            json.dumps({"method": "Network.responseReceived", "sessionId": "s1"}),
        ]
    )
    client = cdp.CDPClient(cast(cdp.WebSocket, fake))
    events = client.poll_events(timeout=0.5)
    assert [event["method"] for event in events] == [
        "Page.loadEventFired",
        "Network.responseReceived",
    ]
    assert client.drain_events("Page.loadEventFired") == [events[0]]
    assert client.drain_events() == [events[1]]
    assert client.drain_events() == []


def test_ready_poll_stops_without_reading_an_idle_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    ws, peer = _ws_socketpair()
    with ws, peer:
        root = cdp.CDPClient(ws)
        client = cdp.CDPClient(ws, parent=root, default_session_id="s1")
        recv_text = ws.recv_text
        calls = 0

        def read_once(*, timeout: float) -> str:
            nonlocal calls
            calls += 1
            assert calls == 1
            assert 0 < timeout <= 0.5
            return recv_text(timeout=timeout)

        monkeypatch.setattr(ws, "recv_text", read_once)
        # A previous read can leave another message in memory with an idle socket.
        event = {"method": "Page.javascriptDialogOpening", "sessionId": "s1"}
        ws._buf.extend(_raw_frame(cdp.OP_TEXT, json.dumps(event).encode()))
        assert client.poll_events(timeout=0.5, ready_only=True) == [event]
        assert client.poll_events(timeout=0.5, ready_only=True) == []
        assert calls == 1


def test_ready_poll_dispatches_fragmented_and_other_session_events() -> None:
    ws, peer = _ws_socketpair()
    with ws, peer:
        root = cdp.CDPClient(ws)
        client = cdp.CDPClient(ws, parent=root, default_session_id="s1")
        event = {"method": "Page.javascriptDialogOpening", "sessionId": "s1"}
        other = {"method": "Page.loadEventFired", "sessionId": "s2"}
        data = json.dumps(event).encode()
        peer.sendall(
            _raw_frame(cdp.OP_TEXT, json.dumps(other).encode())
            + _raw_frame(cdp.OP_TEXT, data[:5], fin=False)
            + _raw_frame(cdp.OP_PING, b"ping")
            + _raw_frame(cdp.OP_CONT, data[5:])
        )
        assert client.poll_events(timeout=0.5, ready_only=True) == [event]
        assert root.drain_events() == [other, event]


def test_send_nowait_discard_response_and_invalid_json_raises_cdp_error() -> None:
    fake = _FakeWS([json.dumps({"id": 1, "result": {}})])
    client = cdp.CDPClient(cast(cdp.WebSocket, fake))
    msg_id = client.send_nowait("Fetch.continueRequest", {"requestId": "r1"}, discard_response=True)
    assert msg_id == 1
    assert client.poll_events(timeout=0.1) == []
    assert client._responses == {}
    assert client._ignored_response_ids == set()

    bad_client = cdp.CDPClient(cast(cdp.WebSocket, _FakeWS(["not valid json"])))
    with pytest.raises(cdp.CDPError, match="invalid JSON"):
        bad_client.poll_events(timeout=0.1)
