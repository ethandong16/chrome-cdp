"""Unit tests for chrome_cdp.cdp (pure-Python RFC 6455 WebSocket + CDP client)."""

from __future__ import annotations

import json
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any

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
