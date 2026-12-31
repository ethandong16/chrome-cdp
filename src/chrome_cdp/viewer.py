"""Loopback live viewer and human handoff state for chrome-cdp.

The viewer serves a small self-contained page on ``127.0.0.1`` and talks to the
running Chrome page over CDP. Every request carries a random per-process token.
Handoff state is a short-lived private file (``handoff.json``) so a CLI or MCP
handoff process, and any number of viewer processes, can cooperate without a
shared server.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import html
import http.server
import json
import math
import os
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from . import attach, cdp, input_events, server, snapshot, state, targets
from .cdp import CDPClient

VIEWER_HOST = "127.0.0.1"
HANDOFF_FILE = "handoff.json"
DEFAULT_HANDOFF_TIMEOUT = 300.0
MAX_HANDOFF_MESSAGE_CHARS = 4000
_MAX_REQUEST_BYTES = 1024 * 1024
_FRAME_QUALITY = 70


class ViewerError(server.ServerError):
    """Raised when the loopback viewer or handoff operation fails."""

    def __init__(self, message: str, *, status: int = 503) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Handoff:
    """A pending or completed request for a human to act in the viewer."""

    id: str
    message: str
    target_id: str
    created_at: float
    status: str = "pending"
    completed_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": 1,
            "id": self.id,
            "message": self.message,
            "target_id": self.target_id,
            "created_at": self.created_at,
            "status": self.status,
        }
        if self.completed_at is not None:
            payload["completed_at"] = self.completed_at
        return payload

    @classmethod
    def from_dict(cls, raw: object) -> Handoff | None:
        if not isinstance(raw, dict):
            return None
        handoff_id = raw.get("id")
        message = raw.get("message")
        if not isinstance(handoff_id, str) or not handoff_id:
            return None
        if not isinstance(message, str):
            return None
        created = raw.get("created_at")
        created_at = (
            float(created)
            if isinstance(created, (int, float)) and not isinstance(created, bool)
            else 0.0
        )
        completed = raw.get("completed_at")
        completed_at = (
            float(completed)
            if isinstance(completed, (int, float)) and not isinstance(completed, bool)
            else None
        )
        status = raw.get("status")
        if status not in ("pending", "done"):
            status = "pending"
        return cls(
            id=handoff_id,
            message=message,
            target_id=str(raw.get("target_id") or ""),
            created_at=created_at,
            status=str(status),
            completed_at=completed_at,
        )


def handoff_path(directory: Path) -> Path:
    """Return the transient handoff state file for an instance directory."""
    return directory / HANDOFF_FILE


@contextlib.contextmanager
def _handoff_lock(directory: Path) -> Iterator[None]:
    with state.locked(directory) as acquired:
        if not acquired:
            raise ViewerError("timed out waiting for the chrome-cdp instance lock")
        yield


def save_handoff(directory: Path, handoff: Handoff) -> None:
    """Atomically write private handoff state (``0600`` on POSIX)."""
    state.ensure_state_dir(directory)
    state.write_private_text(
        handoff_path(directory),
        json.dumps(handoff.to_dict(), ensure_ascii=False, separators=(",", ":")),
    )


def load_handoff(directory: Path) -> Handoff | None:
    """Load the current handoff state, or ``None`` if absent or invalid."""
    try:
        raw = json.loads(handoff_path(directory).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return Handoff.from_dict(raw)


def create_handoff(directory: Path, *, message: str, target_id: str = "") -> Handoff:
    """Create a new pending handoff, replacing any previous one."""
    cleaned = message.strip()
    if not cleaned:
        raise ViewerError("handoff message cannot be empty", status=400)
    if len(cleaned) > MAX_HANDOFF_MESSAGE_CHARS:
        raise ViewerError(
            f"handoff message is too long (max {MAX_HANDOFF_MESSAGE_CHARS} characters)",
            status=400,
        )
    handoff = Handoff(
        id=secrets.token_hex(8),
        message=cleaned,
        target_id=target_id,
        created_at=time.time(),
    )
    with _handoff_lock(directory):
        save_handoff(directory, handoff)
    return handoff


def complete_handoff(directory: Path, handoff_id: str) -> bool:
    """Mark the matching pending handoff done; return whether it changed."""
    with _handoff_lock(directory):
        return _complete_handoff_locked(directory, handoff_id)


def _complete_handoff_locked(directory: Path, handoff_id: str) -> bool:
    current = load_handoff(directory)
    if current is None or current.id != handoff_id or current.status != "pending":
        return False
    save_handoff(
        directory,
        Handoff(
            id=current.id,
            message=current.message,
            target_id=current.target_id,
            created_at=current.created_at,
            status="done",
            completed_at=time.time(),
        ),
    )
    return True


def clear_handoff(directory: Path, handoff_id: str | None = None) -> None:
    """Remove the handoff file when it matches ``handoff_id`` (or always if omitted)."""
    with _handoff_lock(directory):
        current = load_handoff(directory)
        if current is None or (handoff_id is not None and current.id != handoff_id):
            return
        with contextlib.suppress(FileNotFoundError):
            handoff_path(directory).unlink()


def wait_for_handoff(
    directory: Path,
    handoff: Handoff,
    *,
    timeout: float,
    poll_interval: float = 0.1,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[float, float], None] | None = None,
    progress_interval: float = 5.0,
) -> str:
    """Wait until ``handoff`` is done, timed out, or cancelled."""
    start = time.monotonic()
    deadline = start + timeout
    next_progress = start + max(0.1, progress_interval)
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return "cancelled"
        current = load_handoff(directory)
        if current is None:
            raise ViewerError("handoff was cleared before it was completed", status=409)
        if current.id != handoff.id:
            raise ViewerError("handoff was superseded by another handoff", status=409)
        if current.status == "done":
            return "done"
        now = time.monotonic()
        if on_progress is not None and now >= next_progress:
            on_progress(now - start, timeout)
            next_progress = now + max(0.1, progress_interval)
        remaining = deadline - now
        if remaining <= 0:
            return "timeout"
        wait_for = min(poll_interval, remaining)
        if cancel_event is not None:
            if cancel_event.wait(timeout=wait_for):
                return "cancelled"
        else:
            time.sleep(wait_for)


@dataclass(frozen=True)
class HandoffOutcome:
    """Result of a blocking handoff operation."""

    status: str
    handoff: Handoff
    viewer_url: str
    target_id: str
    error: str | None = None


def _positive_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    number = int(value)
    return number if number > 0 else default


def _number(
    value: Any, name: str, *, minimum: float = -10000.0, maximum: float = 100000.0
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ViewerError(f"input '{name}' must be a number", status=400)
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise ViewerError(f"input '{name}' is out of range", status=400)
    return number


class ViewerSession:
    """Thread-safe CDP connection used by the loopback viewer."""

    def __init__(
        self,
        port: int,
        bind: str = VIEWER_HOST,
        *,
        instance_dir: Path | None = None,
        target_spec: str | None = None,
    ) -> None:
        self.port = port
        self.bind = bind
        self.instance_dir = instance_dir
        self.target_spec = target_spec
        self._lock = threading.Lock()
        self._client: CDPClient | None = None
        self._target_id = ""
        self._target_url = ""
        self._target_title = ""
        self._ws_url = ""
        self._frame_cond = threading.Condition()
        self._latest_frame: bytes | None = None
        self._frame_seq = 0
        self._stream_subscribers = 0
        self._stream_stop = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._stream_error: str | None = None
        self._closed = False

    @property
    def target_id(self) -> str:
        return self._target_id

    def _close_locked(self) -> None:
        client = self._client
        self._client = None
        self._ws_url = ""
        if client is not None:
            with contextlib.suppress(cdp.CDPError, OSError):
                client.close()

    def _resolve_ws_url(self) -> tuple[str, str, str, str]:
        ws_state = attach.load_ws_only_state(self.instance_dir)
        target = targets.resolve_target(
            self.port,
            bind=self.bind,
            target_spec=self.target_spec,
            instance_dir=self.instance_dir,
            create_if_empty=True,
        )
        target_id = str(target.get("id") or "")
        if not target_id:
            raise ViewerError("browser returned a page target without an id")
        if ws_state is not None:
            return (
                target_id,
                ws_state.endpoint,
                str(target.get("url") or ""),
                str(target.get("title") or ""),
            )
        raw_ws = str(target.get("webSocketDebuggerUrl") or "")
        if not raw_ws:
            raise ViewerError(
                f"target {target_id[:8] or '?'} has no webSocketDebuggerUrl "
                "(another DevTools client may hold exclusive access)"
            )
        ws_url = targets.rewrite_ws_url(raw_ws, self.bind, self.port)
        return (
            target_id,
            ws_url,
            str(target.get("url") or ""),
            str(target.get("title") or ""),
        )

    def _open_page_client(self, ws_url: str, target_id: str) -> CDPClient:
        if attach.load_ws_only_state(self.instance_dir) is not None:
            root = attach.connect_browser_ws(
                ws_url,
                instance_dir=self.instance_dir,
                timeout=5.0,
                allow_prompt=True,
            )
            try:
                return root.attach_target(target_id, owns_browser=True, timeout=5.0)
            except BaseException:
                root.close()
                raise
        return CDPClient.connect(ws_url, timeout=5.0)

    def _connect_locked(self) -> CDPClient:
        if self._client is not None:
            return self._client
        target_id, ws_url, target_url, target_title = self._resolve_ws_url()
        client = self._open_page_client(ws_url, target_id)
        try:
            with contextlib.suppress(cdp.CDPCommandError):
                client.send("Page.enable", timeout=5.0)
        except BaseException:
            with contextlib.suppress(cdp.CDPError, OSError):
                client.close()
            raise
        self._client = client
        self._target_id = target_id
        self._ws_url = ws_url
        self._target_url = target_url
        self._target_title = target_title
        return client

    def _with_client(self, action: Callable[[CDPClient], Any]) -> Any:
        with self._lock:
            try:
                client = self._connect_locked()
                return action(client)
            except ViewerError:
                raise
            except (cdp.CDPError, OSError, targets.TargetError, server.ServerError) as exc:
                self._close_locked()
                raise ViewerError(f"browser connection failed: {exc}") from exc

    def state(self) -> dict[str, Any]:
        """Return page metadata for the viewer, or a disconnected state."""

        def _action(client: CDPClient) -> dict[str, Any]:
            raw = client.send(
                "Runtime.evaluate",
                {
                    "expression": (
                        "({url: location.href, title: document.title, "
                        "width: window.innerWidth, height: window.innerHeight})"
                    ),
                    "returnByValue": True,
                    "awaitPromise": False,
                },
                timeout=5.0,
            )
            result = raw.get("result")
            value = result.get("value") if isinstance(result, dict) else None
            info: dict[str, Any] = value if isinstance(value, dict) else {}
            return {
                "connected": True,
                "target_id": self._target_id,
                "url": str(info.get("url") or self._target_url),
                "title": str(info.get("title") or self._target_title),
                "viewport": {
                    "width": _positive_int(info.get("width"), 1280),
                    "height": _positive_int(info.get("height"), 800),
                },
            }

        try:
            return cast(dict[str, Any], self._with_client(_action))
        except ViewerError as exc:
            return {
                "connected": False,
                "error": str(exc),
                "target_id": self._target_id,
                "url": self._target_url,
                "title": self._target_title,
                "viewport": {"width": 1280, "height": 800},
            }

    def capture_frame(self) -> bytes:
        """Capture the current page viewport as JPEG bytes."""

        def _action(client: CDPClient) -> bytes:
            raw = client.send(
                "Page.captureScreenshot",
                {
                    "format": "jpeg",
                    "quality": _FRAME_QUALITY,
                    "fromSurface": True,
                },
                timeout=8.0,
            )
            data = raw.get("data")
            if not isinstance(data, str) or not data:
                raise ViewerError("Page.captureScreenshot returned no image data")
            try:
                return base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ViewerError("Page.captureScreenshot returned invalid base64 data") from exc

        return cast(bytes, self._with_client(_action))

    def bring_to_front(self) -> None:
        """Best-effort bring the target tab to the foreground in a headed browser."""
        with contextlib.suppress(ViewerError, cdp.CDPCommandError):
            self._with_client(lambda client: client.send("Page.bringToFront", timeout=3.0))

    def _publish_frame(self, frame: bytes) -> None:
        with self._frame_cond:
            self._latest_frame = frame
            self._frame_seq += 1
            self._stream_error = None
            self._frame_cond.notify_all()

    def _run_screencast_loop(self) -> None:
        stream_client: CDPClient | None = None
        try:
            with self._lock:
                ws_url = self._ws_url
                target_id = self._target_id
            if not ws_url or not target_id:
                target_id, ws_url, target_url, target_title = self._resolve_ws_url()
                with self._lock:
                    if not self._target_id:
                        self._target_id = target_id
                    if not self._ws_url:
                        self._ws_url = ws_url
                    if not self._target_url:
                        self._target_url = target_url
                    if not self._target_title:
                        self._target_title = target_title
            stream_client = self._open_page_client(ws_url, target_id)
            with contextlib.suppress(cdp.CDPCommandError):
                stream_client.send("Page.enable", timeout=5.0)
            received_frame = False

            def _on_frame(event: dict[str, Any]) -> None:
                nonlocal received_frame
                params = event.get("params")
                if stream_client is None or not isinstance(params, dict):
                    return
                session_id = params.get("sessionId")
                if session_id is not None:
                    with contextlib.suppress(cdp.CDPError, OSError):
                        stream_client.send_nowait(
                            "Page.screencastFrameAck",
                            {"sessionId": session_id},
                            discard_response=True,
                        )
                data = params.get("data")
                if isinstance(data, str) and data:
                    with contextlib.suppress(ValueError, binascii.Error):
                        self._publish_frame(base64.b64decode(data, validate=True))
                        received_frame = True

            # Frames can arrive while a command is waiting for its reply.
            stream_client.on("Page.screencastFrame", _on_frame)
            stream_client.send(
                "Page.startScreencast",
                {"format": "jpeg", "quality": _FRAME_QUALITY, "everyNthFrame": 1},
                timeout=5.0,
            )
            # Seed an idle page only if a live frame hasn't arrived yet.
            if not received_frame:
                with contextlib.suppress(cdp.CDPError, OSError, ValueError, binascii.Error):
                    raw = stream_client.send(
                        "Page.captureScreenshot",
                        {"format": "jpeg", "quality": _FRAME_QUALITY, "fromSurface": True},
                        timeout=5.0,
                    )
                    seed_data = raw.get("data")
                    if not received_frame and isinstance(seed_data, str) and seed_data:
                        self._publish_frame(base64.b64decode(seed_data, validate=True))

            # This dedicated connection has already delivered the frames to the callback.
            stream_client.drain_events()
            while not self._stream_stop.is_set():
                with self._frame_cond:
                    if self._stream_subscribers <= 0 or self._closed:
                        break
                stream_client.poll_events(timeout=0.15)
                stream_client.drain_events()
        except (
            cdp.CDPError,
            OSError,
            targets.TargetError,
            server.ServerError,
            AttributeError,
        ) as exc:
            with self._frame_cond:
                self._stream_error = str(exc)
                self._frame_cond.notify_all()
        finally:
            if stream_client is not None:
                with contextlib.suppress(cdp.CDPError, OSError):
                    stream_client.send("Page.stopScreencast", timeout=1.0)
                with contextlib.suppress(cdp.CDPError, OSError):
                    stream_client.close()
                stream_client = None
            with self._frame_cond:
                self._stream_thread = None
                self._frame_cond.notify_all()

    def iter_frames(self, *, wait_timeout: float = 0.5) -> Iterator[bytes]:
        """Yield JPEG frames from a shared ``Page.startScreencast`` loop."""
        with self._frame_cond:
            if self._closed:
                return
            self._stream_subscribers += 1
            self._stream_error = None
            if self._stream_thread is None or not self._stream_thread.is_alive():
                self._stream_stop.clear()
                thread = threading.Thread(
                    target=self._run_screencast_loop,
                    name="chrome-cdp-screencast",
                    daemon=True,
                )
                self._stream_thread = thread
                thread.start()
            last_seq = 0
        try:
            while True:
                with self._frame_cond:
                    if self._closed or self._stream_stop.is_set():
                        return
                    if self._stream_error is not None:
                        return
                    if self._frame_seq <= last_seq:
                        self._frame_cond.wait(timeout=wait_timeout)
                        if self._closed or self._stream_stop.is_set():
                            return
                        if self._stream_error is not None:
                            return
                    if self._frame_seq > last_seq and self._latest_frame is not None:
                        last_seq = self._frame_seq
                        frame = self._latest_frame
                    else:
                        continue
                yield frame
        finally:
            with self._frame_cond:
                self._stream_subscribers = max(0, self._stream_subscribers - 1)
                if self._stream_subscribers == 0:
                    self._stream_stop.set()
                self._frame_cond.notify_all()

    def dispatch_input(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and dispatch one viewer input event over CDP."""
        action = payload.get("action")
        if action == "click":
            x = _number(payload.get("x"), "x")
            y = _number(payload.get("y"), "y")
            button = str(payload.get("button") or "left")
            if button not in input_events.BUTTON_MASKS:
                raise ViewerError(f"unknown mouse button {button!r}", status=400)
            click_count = payload.get("click_count", 1)
            if isinstance(click_count, bool) or not isinstance(click_count, int):
                raise ViewerError("input 'click_count' must be an integer", status=400)
            if click_count not in (1, 2, 3):
                raise ViewerError("input 'click_count' must be 1, 2, or 3", status=400)
            modifiers = _modifiers(payload.get("modifiers"))
            mask = input_events.BUTTON_MASKS[button]

            def _click(client: CDPClient) -> dict[str, Any]:
                client.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0},
                    timeout=5.0,
                )
                client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mousePressed",
                        "x": x,
                        "y": y,
                        "button": button,
                        "buttons": mask,
                        "clickCount": click_count,
                        "modifiers": modifiers,
                    },
                    timeout=5.0,
                )
                client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseReleased",
                        "x": x,
                        "y": y,
                        "button": button,
                        "buttons": 0,
                        "clickCount": click_count,
                        "modifiers": modifiers,
                    },
                    timeout=5.0,
                )
                return {"ok": True, "action": "click"}

            return cast(dict[str, Any], self._with_client(_click))

        if action in ("mousedown", "mouseup"):
            x = _number(payload.get("x"), "x")
            y = _number(payload.get("y"), "y")
            button = str(payload.get("button") or "left")
            if button not in input_events.BUTTON_MASKS:
                raise ViewerError(f"unknown mouse button {button!r}", status=400)
            click_count = payload.get("click_count", 1)
            if isinstance(click_count, bool) or not isinstance(click_count, int):
                raise ViewerError("input 'click_count' must be an integer", status=400)
            if click_count not in (1, 2, 3):
                raise ViewerError("input 'click_count' must be 1, 2, or 3", status=400)
            modifiers = _modifiers(payload.get("modifiers"))
            is_down = action == "mousedown"
            event_type = "mousePressed" if is_down else "mouseReleased"
            buttons = input_events.BUTTON_MASKS[button] if is_down else 0

            def _mouse_button(client: CDPClient) -> dict[str, Any]:
                client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": event_type,
                        "x": x,
                        "y": y,
                        "button": button,
                        "buttons": buttons,
                        "clickCount": click_count,
                        "modifiers": modifiers,
                    },
                    timeout=5.0,
                )
                return {"ok": True, "action": action}

            return cast(dict[str, Any], self._with_client(_mouse_button))

        if action == "mousemove":
            x = _number(payload.get("x"), "x")
            y = _number(payload.get("y"), "y")
            buttons = payload.get("buttons", 0)
            if isinstance(buttons, bool) or not isinstance(buttons, int) or not (0 <= buttons <= 7):
                raise ViewerError("input 'buttons' must be an integer from 0 to 7", status=400)
            modifiers = _modifiers(payload.get("modifiers"))

            def _mouse_move(client: CDPClient) -> dict[str, Any]:
                client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": x,
                        "y": y,
                        "button": "none",
                        "buttons": buttons,
                        "modifiers": modifiers,
                    },
                    timeout=5.0,
                )
                return {"ok": True, "action": "mousemove"}

            return cast(dict[str, Any], self._with_client(_mouse_move))

        if action == "wheel":
            x = _number(payload.get("x"), "x")
            y = _number(payload.get("y"), "y")
            delta_x = _number(payload.get("delta_x", 0), "delta_x", minimum=-10000, maximum=10000)
            delta_y = _number(payload.get("delta_y", 0), "delta_y", minimum=-10000, maximum=10000)
            modifiers = _modifiers(payload.get("modifiers"))

            def _wheel(client: CDPClient) -> dict[str, Any]:
                client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseWheel",
                        "x": x,
                        "y": y,
                        "deltaX": delta_x,
                        "deltaY": delta_y,
                        "button": "none",
                        "buttons": 0,
                        "modifiers": modifiers,
                    },
                    timeout=5.0,
                )
                return {"ok": True, "action": "wheel"}

            return cast(dict[str, Any], self._with_client(_wheel))

        if action == "key":
            key_spec = payload.get("key")
            if not isinstance(key_spec, str) or not key_spec.strip():
                raise ViewerError("input 'key' must be a non-empty string", status=400)
            if len(key_spec) > 64:
                raise ViewerError("input 'key' is too long", status=400)
            try:
                key, code, vk, text, modifiers = input_events.parse_key_chord(key_spec)
            except targets.TargetError as exc:
                raise ViewerError(str(exc), status=400) from exc
            down_params: dict[str, Any] = {
                "type": "keyDown" if text else "rawKeyDown",
                "key": key,
                "modifiers": modifiers,
            }
            if code:
                down_params["code"] = code
            if vk:
                down_params["windowsVirtualKeyCode"] = vk
                down_params["nativeVirtualKeyCode"] = vk
            if text:
                down_params["text"] = text
                down_params["unmodifiedText"] = text
            up_params: dict[str, Any] = {
                "type": "keyUp",
                "key": key,
                "modifiers": modifiers,
            }
            if code:
                up_params["code"] = code
            if vk:
                up_params["windowsVirtualKeyCode"] = vk
                up_params["nativeVirtualKeyCode"] = vk

            def _key(client: CDPClient) -> dict[str, Any]:
                client.send("Input.dispatchKeyEvent", down_params, timeout=5.0)
                client.send("Input.dispatchKeyEvent", up_params, timeout=5.0)
                return {"ok": True, "action": "key"}

            return cast(dict[str, Any], self._with_client(_key))

        if action == "text":
            input_text = payload.get("text")
            if not isinstance(input_text, str):
                raise ViewerError("input 'text' must be a string", status=400)
            if len(input_text) > 10000:
                raise ViewerError("input 'text' is too long", status=400)

            def _text(client: CDPClient) -> dict[str, Any]:
                if input_text:
                    client.send("Input.insertText", {"text": input_text}, timeout=5.0)
                return {"ok": True, "action": "text"}

            return cast(dict[str, Any], self._with_client(_text))

        raise ViewerError(f"unknown input action {action!r}", status=400)

    def close(self) -> None:
        with self._frame_cond:
            self._closed = True
            self._stream_stop.set()
            thread = self._stream_thread
            self._frame_cond.notify_all()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._close_locked()


def _modifiers(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 15):
        raise ViewerError("input 'modifiers' must be an integer from 0 to 15", status=400)
    return value


_VIEWER_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>chrome-cdp viewer</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  background: #111827;
  color: #e5e7eb;
  font: 14px/1.4 system-ui, -apple-system, sans-serif;
}
header { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px 14px; }
.status { font-weight: 600; }
.status.live { color: #34d399; }
.status.error { color: #f87171; }
.meta { min-width: 0; overflow-wrap: anywhere; color: #9ca3af; }
.meta strong { color: #f9fafb; }
#handoff {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid #f59e0b;
  border-radius: 8px;
  background: #451a03;
}
#handoff p { margin: 0; flex: 1; white-space: pre-wrap; overflow-wrap: anywhere; }
button {
  border: 1px solid #4b5563;
  border-radius: 6px;
  padding: 7px 12px;
  background: #1f2937;
  color: #f9fafb;
  cursor: pointer;
  font: inherit;
}
button:hover { background: #374151; }
button:disabled { opacity: 0.5; cursor: default; }
#handoff-done { border-color: #f59e0b; background: #b45309; }
#stage {
  position: relative;
  flex: 1;
  min-height: 240px;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: auto;
  border: 1px solid #374151;
  border-radius: 8px;
  background: #030712;
}
#frame {
  display: block;
  max-width: 100%;
  height: auto;
  cursor: crosshair;
  user-select: none;
  -webkit-user-select: none;
  touch-action: none;
}
#empty { position: absolute; color: #6b7280; }
footer { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
#text-input {
  flex: 1;
  min-width: 180px;
  padding: 7px 10px;
  border: 1px solid #4b5563;
  border-radius: 6px;
  background: #1f2937;
  color: #f9fafb;
  font: inherit;
}
.hint { color: #9ca3af; }
[hidden] { display: none !important; }
</style>
</head>
<body>
<header>
  <span id="status" class="status">connecting...</span>
  <span class="meta"><strong id="title"></strong> <span id="url"></span></span>
</header>
<section id="handoff" data-temporary="__TEMPORARY__" hidden>
  <p id="handoff-message"></p>
  <button id="handoff-done" type="button">Done</button>
</section>
<main id="stage">
  <img id="frame" alt="live page view" draggable="false">
  <div id="empty">No frame yet</div>
</main>
<footer>
  <input id="text-input" type="text" placeholder="Type text and press Enter">
  <button id="send-text" type="button">Send text</button>
  <span class="hint">Click or drag the page to interact; scroll to scroll; type or paste
  when the text box is not focused.</span>
</footer>
<script src="/viewer.js?token=__TOKEN__"></script>
</body>
</html>
"""


def _viewer_html(token: str, *, temporary: bool) -> str:
    quoted = urllib.parse.quote(token, safe="")
    page = _VIEWER_HTML.replace("__TEMPORARY__", json.dumps(temporary))
    return page.replace("__TOKEN__", html.escape(quoted, quote=True))


class _ViewerHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind calls socket.getfqdn(), which can block on
        # reverse DNS (notably on macOS) before the viewer URL is printed.
        socketserver.TCPServer.server_bind(self)
        self.server_name = VIEWER_HOST
        self.server_port = int(self.server_address[1])

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler: type[http.server.BaseHTTPRequestHandler],
        *,
        session: ViewerSession,
        token: str,
        directory: Path,
        temporary: bool,
    ) -> None:
        super().__init__(server_address, request_handler)
        self.session = session
        self.token = token
        self.directory = directory
        self.page = _viewer_html(token, temporary=temporary).encode("utf-8")


class _ViewerHandler(http.server.BaseHTTPRequestHandler):
    server_version = "chrome-cdp-viewer"

    def _server(self) -> _ViewerHTTPServer:
        return cast(_ViewerHTTPServer, self.server)

    def log_message(self, format: str, *args: object) -> None:
        if os.environ.get("CHROME_CDP_DEBUG") == "1":
            super().log_message(format, *args)

    def _token(self) -> str | None:
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        values = query.get("token")
        if values:
            return values[0]
        header = self.headers.get("X-Chrome-CDP-Token")
        if header:
            return header.strip()
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    def _authorized(self) -> bool:
        token = self._token()
        if token is None:
            return False
        expected = self._server().token.encode("utf-8")
        return secrets.compare_digest(token.encode("utf-8"), expected)

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self._server().server_address[1]
        return origin == f"http://{VIEWER_HOST}:{port}"

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'unsafe-inline'; "
            "img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'",
        )

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": message})

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise ViewerError("missing Content-Length header", status=411)
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ViewerError("invalid Content-Length header", status=400) from exc
        if length < 0 or length > _MAX_REQUEST_BYTES:
            raise ViewerError("request body is too large", status=413)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ViewerError("invalid JSON body", status=400) from exc
        if not isinstance(payload, dict):
            raise ViewerError("JSON body must be an object", status=400)
        return payload

    def do_GET(self) -> None:
        if not self._origin_ok():
            self._send_error_json(403, "forbidden origin")
            return
        if not self._authorized():
            self._send_error_json(403, "forbidden")
            return
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send_bytes(200, self._server().page, "text/html; charset=utf-8")
            return
        if path == "/viewer.js":
            body = snapshot.load_js("viewer.js").encode("utf-8")
            self._send_bytes(200, body, "text/javascript; charset=utf-8")
            return
        if path == "/api/health":
            self._send_json(200, {"ok": True})
            return
        if path == "/api/state":
            state_payload = self._server().session.state()
            handoff = load_handoff(self._server().directory)
            state_payload["handoff"] = (
                handoff.to_dict() if handoff is not None and handoff.status == "pending" else None
            )
            self._send_json(200, state_payload)
            return
        if path == "/api/frame":
            try:
                frame = self._server().session.capture_frame()
            except ViewerError as exc:
                self._send_error_json(exc.status, str(exc))
                return
            self._send_bytes(200, frame, "image/jpeg")
            return
        if path == "/api/stream":
            self.send_response(200)
            self._common_headers()
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for frame in self._server().session.iter_frames():
                    header = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                    )
                    self.wfile.write(header)
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return
            return
        self._send_error_json(404, "not found")

    def _reject_post(self, message: str) -> None:
        self.close_connection = True
        self._send_error_json(403, message)
        # Closing with unread request bytes can reset the connection on Windows
        # before the client sees the 403. Discard a bounded body without parsing it.
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if not 0 < remaining <= _MAX_REQUEST_BYTES:
            return
        deadline = time.monotonic() + 0.25
        with contextlib.suppress(ConnectionError, TimeoutError):
            while remaining and (timeout := deadline - time.monotonic()) > 0:
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)

    def do_POST(self) -> None:
        if not self._origin_ok():
            self._reject_post("forbidden origin")
            return
        if not self._authorized():
            self._reject_post("forbidden")
            return
        path = urllib.parse.urlsplit(self.path).path
        try:
            payload = self._read_json_body()
            if path == "/api/input":
                result = self._server().session.dispatch_input(payload)
                self._send_json(200, result)
                return
            if path == "/api/handoff/done":
                handoff_id = payload.get("id")
                if not isinstance(handoff_id, str) or not handoff_id:
                    raise ViewerError("handoff id is required", status=400)
                directory = self._server().directory
                # run_handoff must acquire this same lock to clear the file before shutdown.
                with _handoff_lock(directory):
                    if not _complete_handoff_locked(directory, handoff_id):
                        raise ViewerError("no pending handoff with that id", status=404)
                    self._send_json(200, {"ok": True})
                    self.wfile.flush()
                return
            self._send_error_json(404, "not found")
        except ViewerError as exc:
            self._send_error_json(exc.status, str(exc))


class ViewerServer:
    """Loopback HTTP viewer bound to ``127.0.0.1`` with a random token."""

    def __init__(
        self,
        session: ViewerSession,
        directory: Path,
        *,
        port: int = 0,
        token: str | None = None,
        temporary: bool = False,
    ) -> None:
        if not (0 <= port <= 65535):
            raise ViewerError(f"viewer port out of range (0..65535): {port}", status=400)
        self.session = session
        self.directory = directory
        self.token = token or secrets.token_urlsafe(24)
        self._httpd = _ViewerHTTPServer(
            (VIEWER_HOST, port),
            _ViewerHandler,
            session=session,
            token=self.token,
            directory=directory,
            temporary=temporary,
        )
        self.port = int(self._httpd.server_address[1])
        quoted_token = urllib.parse.quote(self.token, safe="")
        self.url = f"http://{VIEWER_HOST}:{self.port}/?token={quoted_token}"
        self._thread: threading.Thread | None = None
        self._closed = False

    def start(self) -> None:
        """Start serving in a background daemon thread."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="chrome-cdp-viewer",
            daemon=True,
        )
        self._thread.start()

    def serve_forever(self) -> None:
        """Serve in the current thread until interrupted or closed."""
        self._httpd.serve_forever(poll_interval=0.2)

    def close(self) -> None:
        """Stop serving, release the port, and close the CDP connection."""
        if self._closed:
            return
        self._closed = True
        self.session.close()
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=3.0)
        self._httpd.server_close()


def _spawn_detached(argv: list[str]) -> bool:
    """Spawn a GUI helper completely detached from stdio so MCP pipes stay clean."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        if flags:
            kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(argv, **kwargs)
    except OSError:
        return False
    return True


def open_viewer_url(url: str) -> bool:
    """Best-effort open a viewer URL in a detached browser window without blocking."""
    if sys.platform == "darwin":
        opener = shutil.which("open")
        return bool(opener and _spawn_detached([opener, url]))

    if sys.platform == "win32":
        try:
            chrome_bin = server.find_chrome()
        except server.ServerError:
            chrome_bin = ""
        if chrome_bin and _spawn_detached([chrome_bin, f"--app={url}"]):
            return True
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            with contextlib.suppress(OSError):
                startfile(url)
                return True
        return False

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        chrome_bin = server.find_chrome()
    except server.ServerError:
        chrome_bin = ""
    if chrome_bin and _spawn_detached([chrome_bin, f"--app={url}"]):
        return True
    xdg_open = shutil.which("xdg-open")
    return bool(xdg_open and _spawn_detached([xdg_open, url]))


def notify_handoff(message: str) -> bool:
    """Best-effort detached desktop notification for a pending handoff (never includes URLs)."""
    first_line = message.strip().splitlines()[0][:160] if message.strip() else "Action required"
    title = "chrome-cdp: Action required"
    if sys.platform == "darwin":
        osascript = shutil.which("osascript")
        if not osascript:
            return False
        script = f'on run argv\ndisplay notification (item 1 of argv) with title "{title}"\nend run'
        return _spawn_detached([osascript, "-e", script, "--", first_line])
    if sys.platform == "win32":
        return False
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    notify_send = shutil.which("notify-send")
    if not notify_send:
        return False
    return _spawn_detached([notify_send, title, first_line])


def run_handoff(
    port: int,
    bind: str,
    directory: Path,
    *,
    message: str,
    target_spec: str | None = None,
    timeout: float = DEFAULT_HANDOFF_TIMEOUT,
    on_viewer_ready: Callable[[str, Handoff], None] | None = None,
    open_viewer: bool = False,
    bring_to_front: bool = False,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[float, float, str], None] | None = None,
    progress_interval: float = 5.0,
) -> HandoffOutcome:
    """Create a handoff, serve a temporary viewer, and block until done or timeout."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ViewerError(f"handoff timeout must be positive: {timeout}", status=400)
    target = targets.resolve_target(
        port,
        bind=bind,
        target_spec=target_spec,
        instance_dir=directory,
        create_if_empty=True,
    )
    target_id = str(target.get("id") or "")
    handoff = create_handoff(directory, message=message, target_id=target_id)
    session = ViewerSession(port, bind, instance_dir=directory, target_spec=target_id)
    viewer: ViewerServer | None = None
    try:
        viewer = ViewerServer(session, directory, temporary=True)
        viewer.start()
        if bring_to_front:
            session.bring_to_front()
        if on_viewer_ready is not None:
            on_viewer_ready(viewer.url, handoff)
        if open_viewer:
            open_viewer_url(viewer.url)
            notify_handoff(handoff.message)
        if on_progress is not None:
            on_progress(0.0, timeout, f"Waiting for handoff in viewer: {viewer.url}")
        _tick = (
            (
                lambda elapsed, total: on_progress(
                    elapsed, total, f"Waiting for handoff ({int(elapsed)}s/{int(total)}s)"
                )
            )
            if on_progress is not None
            else None
        )
        try:
            status = wait_for_handoff(
                directory,
                handoff,
                timeout=timeout,
                cancel_event=cancel_event,
                on_progress=_tick,
                progress_interval=progress_interval,
            )
        except ViewerError as exc:
            return HandoffOutcome(
                status="superseded" if "superseded" in str(exc) else "cancelled",
                handoff=handoff,
                viewer_url=viewer.url,
                target_id=target_id,
                error=str(exc),
            )
        except KeyboardInterrupt:
            return HandoffOutcome(
                status="cancelled",
                handoff=handoff,
                viewer_url=viewer.url,
                target_id=target_id,
                error="handoff cancelled",
            )
        if status == "cancelled":
            return HandoffOutcome(
                status="cancelled",
                handoff=handoff,
                viewer_url=viewer.url,
                target_id=target_id,
                error="handoff cancelled",
            )
        if status == "timeout":
            return HandoffOutcome(
                status="timeout",
                handoff=handoff,
                viewer_url=viewer.url,
                target_id=target_id,
                error=f"handoff timed out after {timeout:g}s",
            )
        return HandoffOutcome(
            status="done",
            handoff=handoff,
            viewer_url=viewer.url,
            target_id=target_id,
        )
    finally:
        try:
            clear_handoff(directory, handoff.id)
        finally:
            if viewer is not None:
                viewer.close()
            else:
                session.close()


__all__ = [
    "DEFAULT_HANDOFF_TIMEOUT",
    "HANDOFF_FILE",
    "MAX_HANDOFF_MESSAGE_CHARS",
    "VIEWER_HOST",
    "Handoff",
    "HandoffOutcome",
    "ViewerError",
    "ViewerServer",
    "ViewerSession",
    "clear_handoff",
    "complete_handoff",
    "create_handoff",
    "handoff_path",
    "load_handoff",
    "notify_handoff",
    "open_viewer_url",
    "run_handoff",
    "save_handoff",
    "wait_for_handoff",
]
