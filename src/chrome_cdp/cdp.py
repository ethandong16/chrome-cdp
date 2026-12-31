"""Zero-dependency RFC 6455 WebSocket and Chrome DevTools Protocol client."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import selectors
import socket
import ssl
import struct
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from typing import Any, NoReturn

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_EVENT_BUFFER = 512
_MAX_PENDING_RESPONSES = 256
_MAX_FRAME_PAYLOAD = 64 * 1024 * 1024
_MAX_MESSAGE_BYTES = 64 * 1024 * 1024

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class CDPError(RuntimeError):
    """Base error for CDP/WebSocket failures."""


class CDPConnectionClosed(CDPError):
    """Raised when the underlying WebSocket closes unexpectedly."""


class CDPTimeoutError(CDPError, TimeoutError):
    """Raised when waiting for a CDP response or event exceeds its timeout."""


class CDPCommandError(CDPError):
    """Raised when Chrome returns a JSON-RPC error object."""

    def __init__(
        self,
        method: str,
        code: int,
        message: str,
        data: Any = None,
    ) -> None:
        self.method = method
        self.code = code
        self.cdp_message = message
        self.data = data
        detail = f" ({data})" if data is not None else ""
        super().__init__(f"CDP {method} failed [{code}]: {message}{detail}")


def _mask_payload(payload: bytes, mask: bytes) -> bytes:
    """Apply a 4-byte RFC 6455 XOR mask quickly using pure stdlib big-int XOR."""
    length = len(payload)
    if length == 0:
        return b""
    repeated = (mask * ((length // 4) + 1))[:length]
    masked_int = int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")
    return masked_int.to_bytes(length, "big")


def encode_frame(opcode: int, payload: bytes = b"", *, masked: bool = True) -> bytes:
    """Encode a single FIN=1 RFC 6455 WebSocket frame."""
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if masked:
        mask = os.urandom(4)
        header.extend(mask)
        header.extend(_mask_payload(payload, mask))
    else:
        header.extend(payload)
    return bytes(header)


def compute_accept_key(client_key: str) -> str:
    """Compute the RFC 6455 ``Sec-WebSocket-Accept`` header value."""
    digest = hashlib.sha1((client_key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class WebSocket:
    """Minimal synchronous RFC 6455 WebSocket client over stdlib sockets."""

    def __init__(
        self,
        sock: socket.socket,
        initial_buffer: bytes = b"",
        *,
        response_headers: dict[str, str] | None = None,
    ) -> None:
        self._sock = sock
        self._buf = bytearray(initial_buffer)
        self._closed = False
        self.response_headers: dict[str, str] = dict(response_headers or {})

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> WebSocket:
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in ("ws", "wss"):
            raise CDPError(f"unsupported WebSocket scheme in {url!r}")
        host = parsed.hostname
        if not host:
            raise CDPError(f"missing host in WebSocket URL {url!r}")
        default_port = 443 if scheme == "wss" else 80
        try:
            port = parsed.port or default_port
        except ValueError as exc:
            raise CDPError(f"invalid port in WebSocket URL {url!r}: {exc}") from exc
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        sock: socket.socket = raw_sock
        if scheme == "wss":
            ctx = ssl.create_default_context()
            try:
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            except BaseException:
                with contextlib.suppress(OSError):
                    raw_sock.close()
                raise
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        host_header = f"[{host}]" if ":" in host else host
        if port != default_port:
            host_header = f"{host_header}:{port}"

        client_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {client_key}",
            "Sec-WebSocket-Version: 13",
        ]
        for key, value in (headers or {}).items():
            req_lines.append(f"{key}: {value}")
        req_lines.append("")
        req_lines.append("")

        try:
            sock.settimeout(timeout)
            sock.sendall("\r\n".join(req_lines).encode("ascii"))
            raw_resp = bytearray()
            deadline = time.monotonic() + timeout
            while b"\r\n\r\n" not in raw_resp:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CDPTimeoutError("WebSocket handshake timed out")
                sock.settimeout(remaining)
                chunk = sock.recv(4096)
                if not chunk:
                    raise CDPConnectionClosed("EOF during WebSocket handshake")
                raw_resp.extend(chunk)
                if len(raw_resp) > 65536:
                    raise CDPError("WebSocket handshake response headers too large")

            sep = raw_resp.index(b"\r\n\r\n")
            head_bytes = bytes(raw_resp[:sep])
            leftover = bytes(raw_resp[sep + 4 :])

            lines = head_bytes.decode("latin-1").split("\r\n")
            if not lines or " 101 " not in f"{lines[0]} ":
                status = lines[0] if lines else "<empty>"
                raise CDPError(f"WebSocket handshake failed: {status}")

            resp_headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    resp_headers[k.strip().lower()] = v.strip()

            expected_accept = compute_accept_key(client_key)
            if resp_headers.get("sec-websocket-accept") != expected_accept:
                raise CDPError("WebSocket handshake rejected: invalid Sec-WebSocket-Accept")

            return cls(sock, leftover, response_headers=resp_headers)
        except BaseException:
            with contextlib.suppress(OSError):
                sock.close()
            raise

    @property
    def closed(self) -> bool:
        return self._closed

    def has_pending_data(self) -> bool:
        """Check for buffered bytes or a readable socket without consuming a frame."""
        if self._closed:
            raise CDPConnectionClosed("WebSocket is closed")
        if self._buf:
            return True
        try:
            if isinstance(self._sock, ssl.SSLSocket) and self._sock.pending():
                return True
            with selectors.DefaultSelector() as selector:
                selector.register(self._sock, selectors.EVENT_READ)
                return bool(selector.select(timeout=0))
        except (OSError, ValueError) as exc:
            raise CDPError(f"WebSocket readiness check failed: {exc}") from exc

    def _abort(self) -> None:
        """Mark the stream unusable and close the socket without a close frame."""
        self._closed = True
        with contextlib.suppress(OSError):
            self._sock.close()

    def _fail(self, message: str) -> NoReturn:
        """Abort the connection after a protocol violation."""
        self._abort()
        raise CDPError(message)

    def _read_exact(self, n: int, deadline: float | None) -> bytes:
        while len(self._buf) < n:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # A non-empty buffer means a frame was partially consumed, so the
                    # stream can no longer be trusted. An empty buffer timed out while
                    # waiting for the next frame, which is safe to retry.
                    if self._buf:
                        self._abort()
                    raise CDPTimeoutError("timed out reading from WebSocket")
                self._sock.settimeout(remaining)
            else:
                self._sock.settimeout(None)
            try:
                chunk = self._sock.recv(max(65536, n - len(self._buf)))
            except TimeoutError as exc:
                if self._buf:
                    self._abort()
                raise CDPTimeoutError("timed out reading from WebSocket") from exc
            except OSError as exc:
                self._abort()
                raise CDPConnectionClosed(f"WebSocket read error: {exc}") from exc
            if not chunk:
                self._abort()
                raise CDPConnectionClosed("WebSocket closed by peer")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_frame(self, deadline: float | None) -> tuple[bool, int, bytes]:
        head = self._read_exact(2, deadline)
        first, second = head[0], head[1]
        if first & 0x70:
            self._fail("WebSocket frame has reserved bits set")
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        if second & 0x80:
            self._fail("WebSocket server frame must not be masked")
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2, deadline))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8, deadline))[0]
            if length & (1 << 63):
                self._fail("WebSocket frame length has the most significant bit set")
        if length > _MAX_FRAME_PAYLOAD:
            self._fail(f"WebSocket frame too large ({length} bytes)")
        if opcode >= OP_CLOSE and (not fin or length > 125):
            self._fail("invalid WebSocket control frame")
        payload = self._read_exact(length, deadline) if length else b""
        return fin, opcode, payload

    def send_text(self, text: str, *, timeout: float = 10.0) -> None:
        if self._closed:
            raise CDPConnectionClosed("WebSocket is closed")
        frame = encode_frame(OP_TEXT, text.encode("utf-8"), masked=True)
        try:
            self._sock.settimeout(timeout)
            self._sock.sendall(frame)
        except TimeoutError as exc:
            # sendall may have written part of the frame, so the stream is unusable.
            self._abort()
            raise CDPTimeoutError("timed out sending WebSocket frame") from exc
        except OSError as exc:
            self._abort()
            raise CDPConnectionClosed(f"WebSocket write error: {exc}") from exc

    def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        if self._closed:
            return
        with contextlib.suppress(OSError):
            self._sock.settimeout(2.0)
            self._sock.sendall(encode_frame(opcode, payload[:125], masked=True))

    def recv_text(self, *, timeout: float | None = 30.0) -> str:
        """Read one complete UTF-8 text message (reassembling fragmented frames)."""
        if self._closed:
            raise CDPConnectionClosed("WebSocket is closed")
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        fragments: list[bytes] = []
        message_opcode: int | None = None
        received = 0

        while True:
            fin, opcode, payload = self._read_frame(deadline)
            if opcode == OP_PING:
                self._send_control(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                # Echo the close frame once, then close without sending another.
                self._send_control(OP_CLOSE, payload[:2])
                self._closed = True
                self.close()
                raise CDPConnectionClosed("WebSocket closed by server")
            if opcode in (OP_TEXT, OP_BINARY):
                if message_opcode is not None:
                    self._fail("unexpected data frame inside fragmented message")
                if fin:
                    return payload.decode("utf-8", errors="replace")
                message_opcode = opcode
                received += len(payload)
                if received > _MAX_MESSAGE_BYTES:
                    self._fail("WebSocket message exceeds maximum size")
                fragments.append(payload)
            elif opcode == OP_CONT:
                if message_opcode is None:
                    self._fail("unexpected continuation frame")
                received += len(payload)
                if received > _MAX_MESSAGE_BYTES:
                    self._fail("WebSocket message exceeds maximum size")
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")
            else:
                self._fail(f"unsupported WebSocket opcode: {opcode:#x}")

    def close(self) -> None:
        if not self._closed:
            self._send_control(OP_CLOSE, struct.pack("!H", 1000))
            self._closed = True
        with contextlib.suppress(OSError):
            self._sock.close()

    def __enter__(self) -> WebSocket:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


EventCallback = Callable[[dict[str, Any]], None]


class CDPClient:
    """Synchronous JSON-RPC client speaking Chrome DevTools Protocol over WebSocket."""

    def __init__(
        self,
        ws: WebSocket,
        *,
        parent: CDPClient | None = None,
        default_session_id: str | None = None,
        owns_browser: bool = True,
    ) -> None:
        self._ws = ws
        self._parent = parent
        self._default_session_id = default_session_id
        self._owns_browser = owns_browser
        self._session_closed = False
        self._parent_callbacks: list[tuple[str, EventCallback]] = []
        self._next_id = 1
        self._responses: dict[int, dict[str, Any]] = {}
        self._ignored_response_ids: set[int] = set()
        self._events: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENT_BUFFER)
        self._listeners: dict[str, list[EventCallback]] = {}

    @classmethod
    def connect(
        cls,
        ws_url: str,
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> CDPClient:
        return cls(WebSocket.connect(ws_url, timeout=timeout, headers=headers))

    @property
    def closed(self) -> bool:
        if self._session_closed:
            return True
        if self._parent is not None:
            return self._parent.closed
        return self._ws.closed

    @property
    def response_headers(self) -> dict[str, str]:
        if self._parent is not None:
            return self._parent.response_headers
        return self._ws.response_headers

    def attach_target(
        self,
        target_id: str,
        *,
        owns_browser: bool = False,
        timeout: float = 10.0,
    ) -> CDPClient:
        """Attach to ``target_id`` as a flattened CDP session sharing this browser socket."""
        root = self._parent if self._parent is not None else self
        res = root.send(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": True},
            timeout=timeout,
        )
        session_id = str(res.get("sessionId") or "")
        if not session_id:
            raise CDPError(f"Target.attachToTarget returned no sessionId for {target_id}")
        return CDPClient(
            root._ws,
            parent=root,
            default_session_id=session_id,
            owns_browser=owns_browser,
        )

    def _effective_session_id(self, method: str, session_id: str | None) -> str | None:
        if session_id is not None:
            return session_id
        if self._default_session_id is None:
            return None
        if method.startswith(("Browser.", "Target.")):
            return None
        return self._default_session_id

    def close(self) -> None:
        if self._session_closed:
            return
        self._session_closed = True
        if self._parent is not None:
            for method, wrapper in self._parent_callbacks:
                callbacks = self._parent._listeners.get(method)
                if callbacks and wrapper in callbacks:
                    callbacks.remove(wrapper)
            self._parent_callbacks.clear()
            if self._default_session_id is not None:
                self._parent._drop_session_events(self._default_session_id)
                if not self._parent.closed:
                    with contextlib.suppress(CDPError, OSError):
                        self._parent.send(
                            "Target.detachFromTarget",
                            {"sessionId": self._default_session_id},
                            timeout=2.0,
                        )
            if self._owns_browser:
                self._parent.close()
            return
        self._ws.close()

    def _drop_session_events(self, session_id: str) -> None:
        self._events = deque(
            (ev for ev in self._events if ev.get("sessionId") != session_id),
            maxlen=_MAX_EVENT_BUFFER,
        )

    def __enter__(self) -> CDPClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def on(self, method: str, callback: EventCallback) -> None:
        """Subscribe ``callback`` to CDP event ``method`` (or ``"*"`` for all events)."""
        if self._parent is not None:
            expected_sid = self._default_session_id

            def _filtered(ev: dict[str, Any]) -> None:
                if ev.get("sessionId") in (None, expected_sid):
                    callback(ev)

            self._parent_callbacks.append((method, _filtered))
            self._parent.on(method, _filtered)
            return
        self._listeners.setdefault(method, []).append(callback)

    def _dispatch_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        msg_id = msg.get("id")
        if isinstance(msg_id, int):
            if msg_id in self._ignored_response_ids:
                self._ignored_response_ids.discard(msg_id)
                return None
            self._responses[msg_id] = msg
            overflow = len(self._responses) - _MAX_PENDING_RESPONSES
            if overflow > 0:
                for stale_id in sorted(self._responses)[:overflow]:
                    del self._responses[stale_id]
            return None
        if "method" in msg:
            self._events.append(msg)
            event_name = str(msg["method"])
            for cb in list(self._listeners.get(event_name, ())):
                cb(msg)
            for cb in list(self._listeners.get("*", ())):
                cb(msg)
            return msg
        return None

    def _read_one(self, timeout: float) -> dict[str, Any] | None:
        raw = self._ws.recv_text(timeout=timeout)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CDPError(f"invalid JSON from CDP WebSocket: {exc}") from exc
        if isinstance(parsed, dict):
            return self._dispatch_message(parsed)
        return None

    def send_nowait(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 10.0,
        discard_response: bool = False,
    ) -> int:
        """Send a CDP command and return its request id without waiting for the reply."""
        effective_sid = self._effective_session_id(method, session_id)
        if self._parent is not None:
            return self._parent.send_nowait(
                method,
                params,
                session_id=effective_sid,
                timeout=timeout,
                discard_response=discard_response,
            )
        msg_id = self._next_id
        self._next_id += 1
        if discard_response:
            self._discard_response(msg_id)
        payload: dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        if effective_sid is not None:
            payload["sessionId"] = effective_sid
        self._ws.send_text(json.dumps(payload, separators=(",", ":")), timeout=timeout)
        return msg_id

    def _discard_response(self, msg_id: int) -> None:
        if self._responses.pop(msg_id, None) is not None:
            return
        self._ignored_response_ids.add(msg_id)
        overflow = len(self._ignored_response_ids) - _MAX_PENDING_RESPONSES * 4
        if overflow > 0:
            self._ignored_response_ids.difference_update(
                sorted(self._ignored_response_ids)[:overflow]
            )

    def _take_response(self, msg_id: int, method: str) -> dict[str, Any]:
        resp = self._responses.pop(msg_id)
        err = resp.get("error")
        if isinstance(err, dict):
            raise CDPCommandError(
                method,
                int(err.get("code", -1)),
                str(err.get("message", "unknown CDP error")),
                err.get("data"),
            )
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    def _wait_for_response(self, msg_id: int, method: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while msg_id not in self._responses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPTimeoutError(f"CDP command {method} timed out after {timeout:.1f}s")
            self._read_one(remaining)

    def send_with_optional(
        self,
        required: tuple[str, dict[str, Any]],
        optional: tuple[str, dict[str, Any]],
        *,
        timeout: float = 30.0,
    ) -> tuple[dict[str, Any], dict[str, Any] | CDPCommandError | CDPTimeoutError]:
        """Overlap two independent reads, giving priority to the required result.

        An unsupported or slow optional read can degrade gracefully. Transport
        failures and errors from event callbacks must still reach the caller.
        """
        owner = self._parent or self
        deadline = time.monotonic() + timeout
        primary_id = self.send_nowait(*required, timeout=min(timeout, 10.0))
        pending = {primary_id}
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPTimeoutError(f"CDP command {required[0]} timed out")
            extra_id = self.send_nowait(*optional, timeout=min(remaining, 10.0))
            pending.add(extra_id)
            owner._wait_for_response(primary_id, required[0], max(0.0, deadline - time.monotonic()))
            pending.remove(primary_id)
            result = owner._take_response(primary_id, required[0])
            try:
                owner._wait_for_response(
                    extra_id, optional[0], max(0.0, deadline - time.monotonic())
                )
            except CDPTimeoutError as exc:
                if owner.closed:
                    raise
                return result, exc
            pending.remove(extra_id)
            try:
                return result, owner._take_response(extra_id, optional[0])
            except CDPCommandError as exc:
                return result, exc
        finally:
            for msg_id in pending:
                owner._discard_response(msg_id)

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Execute a CDP command and return its ``result`` mapping."""
        effective_sid = self._effective_session_id(method, session_id)
        if self._parent is not None:
            return self._parent.send(method, params, session_id=effective_sid, timeout=timeout)
        msg_id = self.send_nowait(
            method,
            params,
            session_id=effective_sid,
            timeout=min(timeout, 10.0),
        )
        try:
            self._wait_for_response(msg_id, method, timeout)
            return self._take_response(msg_id, method)
        except CDPTimeoutError:
            self._discard_response(msg_id)
            raise

    def send_or_event(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        interrupt_events: set[str],
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Send ``method`` and return ``(result, None)`` or ``(None, event)`` if interrupted.

        Useful for mouse/keyboard input that may open a blocking JavaScript dialog
        (``Page.javascriptDialogOpening``), which prevents Chrome from acknowledging
        the input command until the dialog is dismissed.
        """
        effective_sid = self._effective_session_id(method, session_id)
        if self._parent is not None:
            return self._parent.send_or_event(
                method,
                params,
                interrupt_events=interrupt_events,
                session_id=effective_sid,
                timeout=timeout,
            )
        for idx, buffered in enumerate(self._events):
            if buffered.get("method") in interrupt_events and (
                effective_sid is None or buffered.get("sessionId") == effective_sid
            ):
                del self._events[idx]
                return None, buffered
        msg_id = self.send_nowait(
            method,
            params,
            session_id=effective_sid,
            timeout=min(timeout, 10.0),
        )
        deadline = time.monotonic() + timeout
        try:
            while True:
                if msg_id in self._responses:
                    return self._take_response(msg_id, method), None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CDPTimeoutError(f"CDP command {method} timed out after {timeout:.1f}s")
                event = self._read_one(remaining)
                if (
                    event
                    and event.get("method") in interrupt_events
                    and (effective_sid is None or event.get("sessionId") == effective_sid)
                ):
                    # The command may never be acknowledged while the dialog is open.
                    self._responses.pop(msg_id, None)
                    return None, event
        except CDPTimeoutError:
            self._responses.pop(msg_id, None)
            raise

    def poll_events(
        self, timeout: float = 0.05, *, ready_only: bool = False
    ) -> list[dict[str, Any]]:
        """Read events until the deadline, stopping at an idle socket if requested."""
        if self._parent is not None:
            events = self._parent.poll_events(timeout=timeout, ready_only=ready_only)
            return [ev for ev in events if ev.get("sessionId") in (None, self._default_session_id)]
        collected: list[dict[str, Any]] = []
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # Once a message starts, allow time for any remaining fragments.
            if ready_only and not self._ws.has_pending_data():
                break
            try:
                event = self._read_one(remaining)
            except CDPTimeoutError:
                break
            if event is not None:
                collected.append(event)
        return collected

    def drain_events(self, method: str | None = None) -> list[dict[str, Any]]:
        """Pop and return buffered events (optionally filtered by ``method``)."""
        if self._parent is not None:
            matched_child: list[dict[str, Any]] = []
            kept_parent: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENT_BUFFER)
            for item in self._parent._events:
                in_session = item.get("sessionId") in (None, self._default_session_id)
                if in_session and (method is None or item.get("method") == method):
                    matched_child.append(item)
                else:
                    kept_parent.append(item)
            self._parent._events = kept_parent
            return matched_child
        if method is None:
            items = list(self._events)
            self._events.clear()
            return items
        matched: list[dict[str, Any]] = []
        remaining: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENT_BUFFER)
        for item in self._events:
            if item.get("method") == method:
                matched.append(item)
            else:
                remaining.append(item)
        self._events = remaining
        return matched

    def wait_for_event(
        self,
        method: str,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
        session_id: str | None = None,
        timeout: float = 15.0,
        check_buffered: bool = True,
    ) -> dict[str, Any]:
        """Wait until CDP emits ``method`` matching ``predicate``."""
        effective_sid = self._effective_session_id(method, session_id)
        if self._parent is not None:
            return self._parent.wait_for_event(
                method,
                predicate=predicate,
                session_id=effective_sid,
                timeout=timeout,
                check_buffered=check_buffered,
            )

        def _matches(ev: dict[str, Any]) -> bool:
            if ev.get("method") != method:
                return False
            if effective_sid is not None and ev.get("sessionId") != effective_sid:
                return False
            return predicate(ev) if predicate is not None else True

        if check_buffered:
            kept: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENT_BUFFER)
            found: dict[str, Any] | None = None
            for ev in self._events:
                if found is None and _matches(ev):
                    found = ev
                else:
                    kept.append(ev)
            self._events = kept
            if found is not None:
                return found

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPTimeoutError(f"timed out waiting for CDP event {method}")
            event = self._read_one(remaining)
            if event is not None and _matches(event):
                return event
