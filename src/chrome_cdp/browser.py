"""CDP page operations with real mouse/keyboard input and incremental AX diffs."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import sys
import time
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import cdp, contexts, mock, server, snapshot, state, targets

_DIALOG_EVENTS = frozenset({"Page.javascriptDialogOpening"})
_BUTTON_MASKS = {"left": 1, "right": 2, "middle": 4}

# Console levels reported by the Log domain that differ from Runtime.consoleAPICalled.
_CONSOLE_LEVEL_ALIASES = {"warning": "warn", "verbose": "debug"}

# Installed on every new document and into the current document by open/connect.
# The marker makes repeated installs cheap, and the ring buffers let the CLI see
# console output and fetch/XHR activity that happened before it attached.
_PAGE_HOOKS_JS = r"""(() => {
  if (window.__chrome_cdp_hooks_installed) return;
  window.__chrome_cdp_hooks_installed = true;
  const MAX = 500;
  const consoleLog = (window.__chrome_cdp_console = window.__chrome_cdp_console || []);
  const netLog = (window.__chrome_cdp_net = window.__chrome_cdp_net || []);
  const trim = (buffer) => {
    if (buffer.length > MAX) buffer.splice(0, buffer.length - MAX);
  };
  const format = (value) => {
    if (typeof value === 'string') return value;
    if (value instanceof Error) return value.stack || String(value);
    try {
      const text = JSON.stringify(value);
      return text === undefined ? String(value) : text;
    } catch (_) {
      return String(value);
    }
  };
  const recordConsole = (level, args, source, line) => {
    try {
      consoleLog.push({
        level: level,
        text: args.map(format).join(' '),
        source: source || String(location.href || ''),
        line: typeof line === 'number' ? line : null,
        timestamp: Date.now(),
      });
      trim(consoleLog);
    } catch (_) {}
  };
  ['log', 'info', 'warn', 'error', 'debug'].forEach((name) => {
    const original = console[name];
    if (typeof original !== 'function' || original.__chrome_cdp_wrapped) return;
    const wrapped = function (...args) {
      recordConsole(name, args, null, null);
      return original.apply(this, args);
    };
    wrapped.__chrome_cdp_wrapped = true;
    console[name] = wrapped;
  });
  window.addEventListener('error', (event) => {
    recordConsole('error', [event.message || 'error'], event.filename, event.lineno);
  });
  window.addEventListener('unhandledrejection', (event) => {
    recordConsole('error', ['Uncaught (in promise) ' + format(event.reason)]);
  });
  const recordNet = (entry) => {
    try {
      netLog.push(entry);
      trim(netLog);
    } catch (_) {}
  };
  if (typeof window.fetch === 'function') {
    const originalFetch = window.fetch;
    window.fetch = function (input, init) {
      const started = performance.now();
      let url = '';
      let method = 'GET';
      try {
        url = typeof input === 'string' ? input : String((input && input.url) || '');
        const requested = (init && init.method) || (input && input.method);
        if (requested) method = String(requested).toUpperCase();
      } catch (_) {}
      const finish = (status, ok, failed) => {
        recordNet({
          method: method,
          url: url,
          status: status,
          ok: ok,
          duration: performance.now() - started,
          failed: failed,
          type: 'fetch',
          timestamp: Date.now(),
        });
      };
      return originalFetch.apply(this, arguments).then(
        (response) => {
          finish(response.status, response.ok, !response.ok);
          return response;
        },
        (error) => {
          finish(0, false, true);
          throw error;
        }
      );
    };
  }
  const originalOpen = XMLHttpRequest.prototype.open;
  const originalSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__chrome_cdp_request = {
      method: String(method || 'GET').toUpperCase(),
      url: String(url || ''),
    };
    return originalOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    const request = this.__chrome_cdp_request || {method: 'GET', url: ''};
    const started = performance.now();
    this.addEventListener('loadend', () => {
      recordNet({
        method: request.method,
        url: request.url,
        status: this.status,
        ok: this.status >= 200 && this.status < 400,
        duration: performance.now() - started,
        failed: this.status === 0 || this.status >= 400,
        type: 'xhr',
        timestamp: Date.now(),
      });
    });
    return originalSend.apply(this, arguments);
  };
})();"""

_NET_LOG_JS = r"""(() => ({
  href: String(location.href || ''),
  resources: (performance.getEntriesByType
    ? performance.getEntriesByType('resource') : []).map((entry) => ({
      name: entry.name,
      type: entry.initiatorType,
      duration: entry.duration,
      transferSize: entry.transferSize,
    })),
  requests: window.__chrome_cdp_net || [],
}))()"""

_CONSOLE_LOG_JS = "window.__chrome_cdp_console || []"

_AUTH_PATH_TOKENS = frozenset(
    {
        "login",
        "log-in",
        "signin",
        "sign-in",
        "signon",
        "logon",
        "sso",
        "saml",
        "auth",
        "cas",
        "idp",
        "oauth",
        "oauth2",
        "adfs",
    }
)
_AUTH_QUERY_KEYS = (
    "samlrequest",
    "samlresponse",
    "redirect_uri",
    "return_to",
    "returnurl",
    "service",
    "client_id",
)
_AUTH_HOST_PREFIXES = ("login.", "sso.", "idp.", "cas.", "auth.")

# Canonical lowercase key name -> (key, code, windowsVirtualKeyCode, text)
_SPECIAL_KEYS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "del": ("Delete", "Delete", 46, ""),
    "insert": ("Insert", "Insert", 45, ""),
    "space": (" ", "Space", 32, " "),
    " ": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "down": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
    "capslock": ("CapsLock", "CapsLock", 20, ""),
    "contextmenu": ("ContextMenu", "ContextMenu", 93, ""),
}
for _fn in range(1, 13):
    _SPECIAL_KEYS[f"f{_fn}"] = (f"F{_fn}", f"F{_fn}", 111 + _fn, "")

_MODIFIER_BITS = {
    "alt": 1,
    "option": 1,
    "control": 2,
    "ctrl": 2,
    "meta": 4,
    "cmd": 4,
    "command": 4,
    "super": 4,
    "shift": 8,
}


class BrowserError(targets.TargetError):
    """Raised when a high-level browser action fails."""


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _console_level(value: Any) -> str:
    level = str(value or "log").strip().lower()
    return _CONSOLE_LEVEL_ALIASES.get(level, level)


def _console_timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp <= 0:
            return int(time.time() * 1000)
        # Runtime timestamps are seconds; Log entries and ring buffers use milliseconds.
        return int(stamp * 1000) if stamp < 1_000_000_000_000 else int(stamp)
    return int(time.time() * 1000)


def _format_remote_arg(arg: Any) -> str:
    """Render a CDP ``RemoteObject`` the way ``console.log`` would show it."""
    if not isinstance(arg, dict):
        return str(arg)
    if "value" in arg:
        value = arg["value"]
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    if arg.get("type") == "undefined":
        return "undefined"
    description = arg.get("description")
    if isinstance(description, str):
        return description
    return str(arg.get("type") or "")


def _console_entry(
    level: Any,
    text: Any,
    source: Any,
    line: Any,
    timestamp: Any,
) -> dict[str, Any]:
    return {
        "level": _console_level(level),
        "text": str(text or ""),
        "source": str(source or ""),
        "line": line if isinstance(line, int) and line > 0 else None,
        "timestamp": _console_timestamp(timestamp),
    }


def _debug(msg: str) -> None:
    if os.environ.get("CHROME_CDP_DEBUG"):
        print(f"[chrome-cdp debug] {msg}", file=sys.stderr)


def parse_xy(spec: str) -> tuple[float, float]:
    """Parse an ``X,Y`` or ``XxY`` coordinate string."""
    parts = [p.strip() for p in spec.replace("x", ",").replace("X", ",").split(",")]
    if len(parts) != 2:
        raise BrowserError(f"invalid coordinates {spec!r}: expected X,Y (e.g. 420,310)")
    try:
        return float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise BrowserError(f"invalid coordinates {spec!r}: expected numbers") from exc


def parse_key_chord(spec: str) -> tuple[str, str, int, str, int]:
    """Parse a key chord like ``Control+Shift+a`` or ``Enter`` into CDP key fields."""
    raw = spec.strip()
    if not raw:
        raise BrowserError("key specification cannot be empty")
    tokens = [raw] if raw == "+" else [t.strip() for t in raw.split("+") if t.strip()]
    if not tokens:
        raise BrowserError(f"invalid key chord {spec!r}")

    modifiers = 0
    for mod in tokens[:-1]:
        bit = _MODIFIER_BITS.get(mod.lower())
        if bit is None:
            raise BrowserError(f"unknown key modifier {mod!r} in {spec!r}")
        modifiers |= bit

    main = tokens[-1]
    special = _SPECIAL_KEYS.get(main.lower())
    if special is not None:
        key, code, vk, text = special
        if modifiers & (1 | 2 | 4):
            text = ""
        return key, code, vk, text, modifiers

    if len(main) == 1:
        upper = main.upper()
        if "A" <= upper <= "Z":
            vk = ord(upper)
            code = f"Key{upper}"
        elif "0" <= main <= "9":
            vk = ord(main)
            code = f"Digit{main}"
        else:
            vk = ord(main)
            code = ""
        if modifiers & (1 | 2 | 4):
            text = ""
        elif "A" <= upper <= "Z" and modifiers & 8:
            text = upper
        else:
            text = main
        return main, code, vk, text, modifiers

    return main, main, 0, "", modifiers


def auth_url_hint(url: str) -> str | None:
    """Return a short reason when ``url`` looks like a login or SSO endpoint."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = (parsed.hostname or "").lower()
    for prefix in _AUTH_HOST_PREFIXES:
        if host.startswith(prefix):
            return f"auth host {host}"
    segments = [seg.lower() for seg in parsed.path.split("/") if seg]
    for index, segment in enumerate(segments):
        token = segment.split(";")[0].split(".")[0]
        if token in _AUTH_PATH_TOKENS:
            joined = "/".join(segments[max(0, index - 1) : index + 1])
            return f"auth path /{joined}"
    try:
        query_keys = {
            key.lower() for key in urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        }
    except ValueError:
        query_keys = set()
    for key in _AUTH_QUERY_KEYS:
        if key in query_keys:
            return f"redirect parameter {key}"
    return None


def _same_url(left: str, right: str) -> bool:
    def _normalize(value: str) -> str:
        parsed = urllib.parse.urlsplit(value)
        path = parsed.path.rstrip("/") or "/"
        return urllib.parse.urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
        )

    return _normalize(left) == _normalize(right)


def _is_benign_redirect(requested: str, final: str) -> bool:
    """Return True for an http->https upgrade at the same canonical location."""
    try:
        old = urllib.parse.urlsplit(requested)
        new = urllib.parse.urlsplit(final)
    except ValueError:
        return False
    if old.scheme != "http" or new.scheme != "https":
        return False
    if old.netloc.lower() != new.netloc.lower():
        return False
    old_path = old.path.rstrip("/") or "/"
    new_path = new.path.rstrip("/") or "/"
    return old_path == new_path and old.query == new.query


def _shadow_selector_parts(selector: str) -> list[str]:
    parts = [part.strip() for part in selector.split(">>>") if part.strip()]
    if not parts:
        raise BrowserError(f"empty selector: {selector!r}")
    return parts


def _shadow_query_js(selector: str, action_body: str) -> str:
    parts = _shadow_selector_parts(selector)
    return (
        "((parts) => {"
        "  let root = document;"
        "  let el = null;"
        "  for (let i = 0; i < parts.length; i++) {"
        "    el = root ? root.querySelector(parts[i]) : null;"
        "    if (!el) return null;"
        "    if (i < parts.length - 1) root = el.shadowRoot || null;"
        "  }"
        f"  {action_body}"
        f"}})({json.dumps(parts)})"
    )


def _remove_event_listener(client: Any, method: str, callback: Any) -> None:
    """Detach a callback, supporting clients with or without an explicit ``off`` API."""
    off = getattr(client, "off", None)
    if callable(off):
        off(method, callback)
        return
    remove = getattr(client, "remove_listener", None)
    if callable(remove):
        remove(method, callback)
        return
    listeners = getattr(client, "_listeners", None)
    if not isinstance(listeners, dict):
        return
    entries = listeners.get(method)
    if not isinstance(entries, list):
        return
    with contextlib.suppress(ValueError):
        entries.remove(callback)
    if not entries:
        listeners.pop(method, None)


def format_auth_notice(auth: dict[str, Any] | None) -> str:
    """Format a one-line auth status hint for CLI and MCP output."""
    if not auth or not auth.get("required"):
        return ""
    confidence = str(auth.get("confidence") or "medium")
    reason = str(auth.get("reason") or "login page detected")
    return f"! auth-required ({confidence}): {reason}"


@dataclass
class ActionResult:
    summary: str
    diff: str = ""
    dialog: dict[str, Any] | None = None
    data: dict[str, Any] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)

    def format_text(self) -> str:
        parts = [self.summary, *self.notices]
        if self.dialog:
            dtype = self.dialog.get("type", "alert")
            dmsg = self.dialog.get("message", "")
            handled = self.dialog.get("_handled")
            if handled:
                parts.append(f"! dialog ({dtype}): {dmsg!r} [{handled}]")
            else:
                parts.append(
                    f"! dialog ({dtype}): {dmsg!r} — re-run with --on-dialog accept|dismiss"
                )
        if self.diff:
            parts.append(self.diff)
        return "\n".join(parts)


@dataclass
class ShotResult:
    data: bytes
    fmt: str
    path: Path | None = None
    som_marks: list[snapshot.SomMark] = field(default_factory=list)

    @property
    def base64_data(self) -> str:
        return base64.b64encode(self.data).decode("ascii")

    @property
    def mime_type(self) -> str:
        return f"image/{self.fmt}"

    def format_legend(self) -> str:
        if not self.som_marks:
            return ""
        lines: list[str] = []
        for mark in self.som_marks:
            cx, cy = mark.center
            label = f' "{mark.name[:50]}"' if mark.name else ""
            shadow = " [shadow]" if mark.in_shadow else ""
            role = mark.role or mark.tag
            lines.append(f"[{mark.ref}] {role}{label}{shadow} @({int(cx)},{int(cy)})")
        return "\n".join(lines)


class BrowserPage:
    """High-level CDP handle bound to a single Chrome page target."""

    def __init__(
        self,
        client: cdp.CDPClient,
        target_id: str,
        *,
        instance_dir: Path | None = None,
        port: int = 9222,
        bind: str = "127.0.0.1",
        browser_context_id: str | None = None,
        previous_active_target: str | None = None,
    ) -> None:
        self.client = client
        self.target_id = target_id
        self.instance_dir = instance_dir
        self.port = port
        self.bind = bind
        self.browser_context_id = browser_context_id
        self._previous_active_target = previous_active_target
        self._enabled_domains: set[str] = set()
        self._last_dialog: dict[str, Any] | None = None
        self._main_doc_status: int | None = None
        self._main_doc_status_url = ""
        self._main_frame_id: str | None = None
        self._hooks_installed = False
        self._fetch_interception_active = False
        self.client.on("Page.javascriptDialogOpening", self._on_dialog)
        self.client.on("Network.responseReceived", self._on_network_response)

    def _on_dialog(self, event: dict[str, Any]) -> None:
        params = event.get("params")
        self._last_dialog = params if isinstance(params, dict) else {}

    def _on_network_response(self, event: dict[str, Any]) -> None:
        params = _as_dict(event.get("params"))
        if params.get("type") != "Document":
            return
        frame_id = params.get("frameId")
        if self._main_frame_id and isinstance(frame_id, str) and frame_id != self._main_frame_id:
            return
        response = _as_dict(params.get("response"))
        status = response.get("status")
        if isinstance(status, int):
            self._main_doc_status = status
            self._main_doc_status_url = str(response.get("url", ""))

    def _refresh_main_frame_id(self) -> None:
        try:
            self.enable("Page")
            tree = self.client.send("Page.getFrameTree")
        except cdp.CDPError as exc:
            _debug(f"Page.getFrameTree unavailable: {exc}")
            return
        frame = _as_dict(_as_dict(tree.get("frameTree")).get("frame"))
        frame_id = frame.get("id")
        if isinstance(frame_id, str) and frame_id:
            self._main_frame_id = frame_id

    @classmethod
    def connect(
        cls,
        port: int,
        bind: str = "127.0.0.1",
        *,
        target_spec: str | None = None,
        instance_dir: Path | None = None,
        new_tab: bool = False,
        isolated: bool = False,
        timeout: float = 15.0,
    ) -> BrowserPage:
        """Connect to a page target over WebSocket."""
        if isolated and target_spec:
            raise BrowserError("--isolated cannot be combined with --target")
        created_context_id: str | None = None
        if isolated:
            target = contexts.create_isolated_target(
                port,
                "about:blank",
                bind=bind,
                timeout=min(timeout, 5.0),
            )
            created_context_id = str(target.get("browserContextId") or "") or None
        elif new_tab:
            target = server.new_target(port, "about:blank", bind=bind, timeout=timeout)
        else:
            target = targets.resolve_target(
                port,
                bind=bind,
                target_spec=target_spec,
                instance_dir=instance_dir,
                create_if_empty=True,
            )
        target_id = str(target.get("id", ""))
        raw_ws = str(target.get("webSocketDebuggerUrl", ""))
        if not raw_ws:
            if created_context_id:
                with contextlib.suppress(contexts.ContextError, cdp.CDPError, OSError):
                    contexts.dispose_browser_context(port, created_context_id, bind=bind)
            raise BrowserError(
                f"target {target_id[:8] or '?'} has no webSocketDebuggerUrl "
                "(another DevTools client may hold exclusive access)"
            )
        ws_url = targets.rewrite_ws_url(raw_ws, bind, port)
        prev_active = (
            state.get_active_target(instance_dir) if isolated and instance_dir is not None else None
        )
        try:
            client = cdp.CDPClient.connect(ws_url, timeout=timeout)
            page = cls(
                client,
                target_id,
                instance_dir=instance_dir,
                port=port,
                bind=bind,
                browser_context_id=created_context_id,
                previous_active_target=prev_active,
            )
            try:
                page._ensure_page_hooks()
            except BaseException:
                page.close()
                raise
        except BaseException:
            if created_context_id:
                with contextlib.suppress(contexts.ContextError, cdp.CDPError, OSError):
                    contexts.dispose_browser_context(port, created_context_id, bind=bind)
            raise
        if instance_dir is not None and target_id:
            state.set_active_target(instance_dir, target_id)
        return page

    def discard_isolated(self) -> None:
        """Dispose this page's isolated ``BrowserContext`` and restore prior active tab."""
        ctx_id = self.browser_context_id
        if not ctx_id:
            return
        self.close()
        if self.instance_dir is not None:
            snapshot.clear_cached_snapshot(self.instance_dir, self.target_id)
            if state.get_active_target(self.instance_dir) == self.target_id:
                state.set_active_target(self.instance_dir, self._previous_active_target)
        with contextlib.suppress(contexts.ContextError, cdp.CDPError, OSError):
            contexts.dispose_browser_context(self.port, ctx_id, bind=self.bind)
        self.browser_context_id = None

    @classmethod
    @contextlib.contextmanager
    def connect_ephemeral(
        cls,
        port: int,
        bind: str = "127.0.0.1",
        *,
        instance_dir: Path | None = None,
        timeout: float = 15.0,
    ) -> Iterator[BrowserPage]:
        """Connect to a temporary tab in a disposable isolated ``BrowserContext``.

        Does not overwrite the instance's remembered active tab, clears any
        snapshot cache files for the temporary target on exit, and disposes the
        ``BrowserContext`` in ``finally``.
        """
        with contexts.ephemeral_target(port, bind=bind, timeout=min(timeout, 5.0)) as target:
            target_id = str(target.get("id", ""))
            raw_ws = str(target.get("webSocketDebuggerUrl", ""))
            if not raw_ws:
                raise BrowserError(
                    f"isolated target {target_id[:8] or '?'} has no webSocketDebuggerUrl"
                )
            ws_url = targets.rewrite_ws_url(raw_ws, bind, port)
            client = cdp.CDPClient.connect(ws_url, timeout=timeout)
            context_id = str(target.get("browserContextId") or "") or None
            page = cls(
                client,
                target_id,
                instance_dir=instance_dir,
                port=port,
                bind=bind,
                browser_context_id=context_id,
            )
            try:
                page._ensure_page_hooks()
                yield page
            finally:
                page.close()
                if instance_dir is not None and target_id:
                    snapshot.clear_cached_snapshot(instance_dir, target_id)

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> BrowserPage:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def enable(self, domain: str) -> None:
        if domain not in self._enabled_domains:
            self.client.send(f"{domain}.enable")
            self._enabled_domains.add(domain)

    def _pause_or_poll(self, seconds: float) -> None:
        delay = max(0.0, seconds)
        if self._fetch_interception_active:
            self.client.poll_events(timeout=delay)
        else:
            time.sleep(delay)

    @contextlib.contextmanager
    def mock_requests(self, rules: list[mock.MockRule]) -> Iterator[mock.MockStats]:
        """Enable CDP Fetch interception for ``rules`` on the page session."""
        stats = mock.MockStats(rules=len(rules))
        if not rules:
            yield stats
            return
        interceptor = mock.FetchInterceptor(self.client, rules)
        self.client.on("Fetch.requestPaused", interceptor.handle_paused)
        prev_active = self._fetch_interception_active
        self._fetch_interception_active = True
        try:
            self.client.send("Fetch.enable", {"patterns": mock.fetch_patterns(rules)})
            yield interceptor.stats
        finally:
            self._fetch_interception_active = prev_active
            _remove_event_listener(self.client, "Fetch.requestPaused", interceptor.handle_paused)
            with contextlib.suppress(cdp.CDPError, OSError):
                self.client.send("Fetch.disable")

    def _ensure_page_hooks(self) -> None:
        """Install console/network ring buffers on future and current documents."""
        if self._hooks_installed:
            return
        self._hooks_installed = True
        try:
            self.enable("Page")
            self.client.send(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _PAGE_HOOKS_JS},
            )
        except cdp.CDPError as exc:
            _debug(f"addScriptToEvaluateOnNewDocument skipped: {exc}")
        try:
            self.eval_js(_PAGE_HOOKS_JS, await_promise=False, timeout=5.0)
        except (BrowserError, cdp.CDPError) as exc:
            _debug(f"page hooks injection skipped: {exc}")

    def _load_latest_snapshot(self) -> snapshot.Snapshot | None:
        if self.instance_dir is None:
            return None
        return snapshot.load_cached_snapshot(self.instance_dir, self.target_id)

    def _load_baseline_snapshot(self) -> snapshot.Snapshot | None:
        if self.instance_dir is None:
            return None
        return snapshot.load_baseline_snapshot(self.instance_dir, self.target_id)

    def _save_snapshot(self, snap: snapshot.Snapshot) -> None:
        if self.instance_dir is None:
            return
        snapshot.save_cached_snapshot(self.instance_dir, self.target_id, snap)

    def _preserve_som_marks(
        self, curr: snapshot.Snapshot, previous: snapshot.Snapshot | None
    ) -> None:
        if previous is not None and previous.url == curr.url and previous.som_marks:
            curr.som_marks = previous.som_marks

    def page_info(self) -> tuple[str, str]:
        """Return ``(url, title)`` for the current page."""
        self.enable("Runtime")
        data = self.eval_js(
            "({url: String(location.href || ''), title: String(document.title || '')})",
            await_promise=False,
        )
        if isinstance(data, dict):
            return str(data.get("url", "")), str(data.get("title", ""))
        return "", ""

    def eval_js(
        self,
        expression: str,
        *,
        await_promise: bool = True,
        timeout: float = 15.0,
    ) -> Any:
        """Evaluate ``expression`` inside the page and return its JSON-serialized value."""
        self.enable("Runtime")
        res = self.client.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        exc = res.get("exceptionDetails")
        if isinstance(exc, dict):
            exc_obj = _as_dict(exc.get("exception"))
            desc = exc_obj.get("description") or exc.get("text") or "JavaScript exception"
            raise BrowserError(str(desc))
        result_obj = res.get("result")
        if not isinstance(result_obj, dict):
            return None
        if "value" in result_obj:
            return result_obj["value"]
        if result_obj.get("type") == "undefined":
            return None
        return result_obj.get("description")

    def _probe_auth_form(self) -> dict[str, Any]:
        """Return visible password/one-time-code form signals."""
        try:
            raw = self.eval_js(snapshot.load_js("auth_probe.js"), await_promise=False, timeout=3.0)
        except (BrowserError, cdp.CDPError) as exc:
            _debug(f"auth form probe skipped: {exc}")
            return {}
        return raw if isinstance(raw, dict) else {}

    def _detect_auth(
        self,
        url: str,
        *,
        status: int | None = None,
        requested_url: str | None = None,
    ) -> dict[str, Any] | None:
        """Decide whether the current page is an authentication gate."""
        hint = auth_url_hint(url)
        redirected = (
            bool(requested_url)
            and not _same_url(str(requested_url), url)
            and not _is_benign_redirect(str(requested_url), url)
        )
        signals = self._probe_auth_form()
        password_fields = int(signals.get("password_fields") or 0)
        otp_fields = int(signals.get("otp_fields") or 0)
        text_length = int(signals.get("text_length") or 0)
        form_in_viewport = bool(signals.get("form_in_viewport"))

        status_for_url = status
        if (
            status is not None
            and self._main_doc_status_url
            and not _same_url(self._main_doc_status_url, url)
        ):
            status_for_url = None

        confidence: str | None = None
        reason = ""
        if status_for_url in (401, 403):
            confidence = "high"
            reason = f"HTTP {status_for_url}"
        elif password_fields and (hint or redirected or (form_in_viewport and text_length < 5000)):
            confidence = "high" if (hint or redirected or otp_fields) else "medium"
            reason = "visible password form"
            if hint:
                reason += f" ({hint})"
        elif otp_fields and (hint or redirected or text_length < 2500):
            confidence = "medium"
            reason = "visible one-time-code form"
        elif hint and redirected and text_length < 8000:
            confidence = "medium"
            reason = f"redirected to {hint}"
        if confidence is None:
            return None
        return {
            "required": True,
            "confidence": confidence,
            "reason": reason,
            "url": url,
            "http_status": status_for_url,
            "password_fields": password_fields,
            "otp_fields": otp_fields,
        }

    def auth_state(self, *, requested_url: str | None = None) -> dict[str, Any] | None:
        """Return auth-gate information for the current page, if detected."""
        try:
            url, _ = self.page_info()
        except (BrowserError, cdp.CDPError) as exc:
            _debug(f"auth detection skipped: {exc}")
            return None
        return self._detect_auth(
            url,
            status=self._main_doc_status,
            requested_url=requested_url,
        )

    def _detect_vision_regions(self) -> list[snapshot.VisionRegion]:
        try:
            raw = self.eval_js(snapshot.VISION_DETECT_JS, await_promise=False, timeout=5.0)
        except (BrowserError, cdp.CDPError) as exc:
            _debug(f"vision region detection skipped: {exc}")
            return []
        if not isinstance(raw, list):
            return []
        regions: list[snapshot.VisionRegion] = []
        for idx, item in enumerate(raw, start=1):
            if not isinstance(item, dict):
                continue
            regions.append(
                snapshot.VisionRegion(
                    ref=f"c{idx}",
                    tag=str(item.get("tag", "canvas")),
                    label=str(item.get("label", "")),
                    x=float(item.get("x", 0.0)),
                    y=float(item.get("y", 0.0)),
                    width=float(item.get("width", 0.0)),
                    height=float(item.get("height", 0.0)),
                    webgl=bool(item.get("webgl", False)),
                    in_shadow=bool(item.get("in_shadow", False)),
                )
            )
        return regions

    def _query_backend_node_id(self, selector: str) -> int:
        """Resolve a CSS selector (supporting ``host >>> inner`` shadow pierce)."""
        self.enable("DOM")
        self.enable("Runtime")
        js = _shadow_query_js(selector, "return el;")
        res = self.client.send(
            "Runtime.evaluate",
            {"expression": js, "returnByValue": False},
        )
        result_obj = _as_dict(res.get("result"))
        object_id = result_obj.get("objectId")
        if not object_id:
            raise BrowserError(f"element not found for selector: {selector!r}")
        try:
            described = self.client.send("DOM.describeNode", {"objectId": object_id})
            node = _as_dict(described.get("node"))
            backend_id = node.get("backendNodeId")
            if not isinstance(backend_id, int):
                raise BrowserError(f"could not resolve DOM node for selector: {selector!r}")
            return backend_id
        finally:
            self._release_object(object_id)

    def _release_object(self, object_id: str) -> None:
        with contextlib.suppress(cdp.CDPError):
            self.client.send("Runtime.releaseObject", {"objectId": object_id})

    def _collect_full_ax_tree(self, *, max_depth: int | None = None) -> list[dict[str, Any]]:
        """Fetch main-frame AX tree and stitch in non-empty child iframe AX subtrees."""
        params: dict[str, Any] = {}
        if max_depth is not None:
            params["depth"] = max_depth + 6
        ax_main = self.client.send("Accessibility.getFullAXTree", params)
        main_nodes = list(ax_main.get("nodes") or [])
        if not main_nodes:
            return main_nodes

        # Index existing nodes by backendDOMNodeId so we can attach each child frame
        # underneath its owning <iframe> AX node.
        by_backend: dict[int, dict[str, Any]] = {}
        for node in main_nodes:
            bid = node.get("backendDOMNodeId")
            if isinstance(bid, int):
                by_backend[bid] = node
        main_root = main_nodes[0]
        merged = list(main_nodes)
        depth_param = max_depth + 6 if max_depth is not None else None
        stitched_frames: set[str] = set()

        def _resolve_owner(
            fid: str,
            owner_session_ids: list[str | None],
        ) -> tuple[bool, dict[str, Any] | None]:
            for session_id in owner_session_ids:
                try:
                    owner_res = self.client.send(
                        "DOM.getFrameOwner",
                        {"frameId": fid},
                        session_id=session_id,
                    )
                except cdp.CDPError as exc:
                    _debug(f"DOM.getFrameOwner({fid}) skipped: {exc}")
                    continue
                owner_bid = owner_res.get("backendNodeId")
                owner_node = by_backend.get(owner_bid) if isinstance(owner_bid, int) else None
                return True, owner_node
            return False, None

        def _stitch(
            child_nodes: list[dict[str, Any]],
            fid: str,
            frame_idx: int,
            owner_node: dict[str, Any] | None,
        ) -> None:
            if len(child_nodes) <= 2:
                return
            prefix = f"f{frame_idx}:"
            remapped: list[dict[str, Any]] = []
            referenced: set[str] = set()
            for raw in child_nodes:
                if not isinstance(raw, dict) or not raw.get("nodeId"):
                    continue
                copied = dict(raw)
                copied["nodeId"] = f"{prefix}{raw['nodeId']}"
                if raw.get("parentId"):
                    copied["parentId"] = f"{prefix}{raw['parentId']}"
                if raw.get("childIds"):
                    new_cids = [f"{prefix}{cid}" for cid in raw["childIds"]]
                    copied["childIds"] = new_cids
                    referenced.update(new_cids)
                remapped.append(copied)
                bid = copied.get("backendDOMNodeId")
                if isinstance(bid, int):
                    by_backend[bid] = copied

            if not remapped:
                return
            child_roots = [n["nodeId"] for n in remapped if n["nodeId"] not in referenced]
            if not child_roots:
                child_roots = [remapped[0]["nodeId"]]

            attach_target = owner_node if owner_node is not None else main_root
            existing_children = list(attach_target.get("childIds") or [])
            existing_children.extend(child_roots)
            attach_target["childIds"] = existing_children
            merged.extend(remapped)
            stitched_frames.add(fid)

        child_frame_ids: list[str] = []
        try:
            self.enable("Page")
            ft_res = self.client.send("Page.getFrameTree")
        except cdp.CDPError as exc:
            _debug(f"Page.getFrameTree unavailable: {exc}")
            ft_res = {}

        root_ft = _as_dict(ft_res.get("frameTree"))

        def _gather_frames(node: dict[str, Any], depth: int) -> None:
            if depth > 4 or len(child_frame_ids) >= 24:
                return
            for ch in node.get("childFrames") or ():
                if not isinstance(ch, dict):
                    continue
                fr = _as_dict(ch.get("frame"))
                fid = fr.get("id")
                if isinstance(fid, str) and fid:
                    child_frame_ids.append(fid)
                    if len(child_frame_ids) >= 24:
                        return
                _gather_frames(ch, depth + 1)

        _gather_frames(root_ft, 0)
        known_page_frame_ids = set(child_frame_ids)

        try:
            self.enable("DOM")
        except cdp.CDPError as exc:
            _debug(f"DOM.enable skipped: {exc}")

        frame_count = 0
        for fid in child_frame_ids:
            if frame_count >= 24:
                break
            frame_count += 1
            child_params: dict[str, Any] = {"frameId": fid}
            if depth_param is not None:
                child_params["depth"] = depth_param
            try:
                child_nodes = list(
                    self.client.send("Accessibility.getFullAXTree", child_params).get("nodes") or []
                )
            except cdp.CDPError as exc:
                _debug(f"child frame {fid} AX tree skipped: {exc}")
                continue
            _, owner_node = _resolve_owner(fid, [None])
            _stitch(child_nodes, fid, frame_count, owner_node)

        # Out-of-process iframes live in separate targets. Attach only to targets in
        # the same BrowserContext and verify ownership via DOM.getFrameOwner from this
        # page (or its verified OOPIFs) so other tabs' iframes never bleed in.
        attached_sessions: list[str] = []
        try:
            try:
                target_res = self.client.send("Target.getTargets")
            except cdp.CDPError as exc:
                _debug(f"Target.getTargets unavailable: {exc}")
                return merged
            target_infos = [
                item for item in (target_res.get("targetInfos") or ()) if isinstance(item, dict)
            ]
            current_ctx = self.browser_context_id
            if not current_ctx:
                for item in target_infos:
                    if item.get("targetId") == self.target_id:
                        raw_ctx = item.get("browserContextId")
                        if isinstance(raw_ctx, str) and raw_ctx:
                            current_ctx = raw_ctx
                        break

            oopif_target_ids: list[str] = []
            for item in target_infos:
                if item.get("type") != "iframe":
                    continue
                item_ctx = item.get("browserContextId")
                if (
                    current_ctx
                    and isinstance(item_ctx, str)
                    and item_ctx
                    and item_ctx != current_ctx
                ):
                    continue
                tid = item.get("targetId")
                if isinstance(tid, str) and tid:
                    oopif_target_ids.append(tid)

            pending_oopifs: list[tuple[str, str, str]] = []
            for tid in oopif_target_ids:
                if frame_count >= 24 or len(pending_oopifs) >= 48:
                    break
                try:
                    attach_res = self.client.send(
                        "Target.attachToTarget",
                        {"targetId": tid, "flatten": True},
                    )
                except cdp.CDPError as exc:
                    _debug(f"OOPIF target {tid[:8]} attach skipped: {exc}")
                    continue
                session_id = attach_res.get("sessionId")
                if not isinstance(session_id, str) or not session_id:
                    _debug(f"OOPIF target {tid[:8]} attach returned no session")
                    continue
                attached_sessions.append(session_id)

                try:
                    session_ft = self.client.send("Page.getFrameTree", session_id=session_id)
                except cdp.CDPError as exc:
                    _debug(f"OOPIF target {tid[:8]} frame tree skipped: {exc}")
                    continue
                frame = _as_dict(_as_dict(session_ft.get("frameTree")).get("frame"))
                oopif_fid = frame.get("id")
                if not isinstance(oopif_fid, str) or not oopif_fid:
                    _debug(f"OOPIF target {tid[:8]} frame tree has no frame id")
                    continue
                if oopif_fid in stitched_frames:
                    continue
                pending_oopifs.append((tid, session_id, oopif_fid))

            verified_sessions: list[str | None] = [None]
            while pending_oopifs and frame_count < 24:
                progressed = False
                remaining_oopifs: list[tuple[str, str, str]] = []
                for tid, session_id, oopif_fid in pending_oopifs:
                    if frame_count >= 24:
                        break
                    owned, owner_node = _resolve_owner(oopif_fid, verified_sessions)
                    if not owned and oopif_fid not in known_page_frame_ids:
                        remaining_oopifs.append((tid, session_id, oopif_fid))
                        continue
                    progressed = True
                    verified_sessions.append(session_id)
                    child_params = {}
                    if depth_param is not None:
                        child_params["depth"] = depth_param
                    try:
                        child_nodes = list(
                            self.client.send(
                                "Accessibility.getFullAXTree",
                                child_params,
                                session_id=session_id,
                            ).get("nodes")
                            or []
                        )
                    except cdp.CDPError as exc:
                        _debug(f"OOPIF frame {oopif_fid} AX tree skipped: {exc}")
                        continue
                    frame_count += 1
                    _stitch(child_nodes, oopif_fid, frame_count, owner_node)
                if not progressed:
                    break
                pending_oopifs = remaining_oopifs
        finally:
            for session_id in attached_sessions:
                try:
                    self.client.send(
                        "Target.detachFromTarget",
                        {"sessionId": session_id},
                    )
                except cdp.CDPError as exc:
                    _debug(f"OOPIF session {session_id[:8]} detach skipped: {exc}")

        return merged

    def _collect_pointer_backend_ids(self) -> set[int]:
        """Collect ``backendNodeId``s whose computed CSS ``cursor`` is ``pointer``."""
        try:
            ds = self.client.send("DOMSnapshot.captureSnapshot", {"computedStyles": ["cursor"]})
        except cdp.CDPError as exc:
            _debug(f"DOMSnapshot.captureSnapshot skipped: {exc}")
            return set()
        strings = ds.get("strings")
        if not isinstance(strings, list):
            return set()
        pointer_ids: set[int] = set()
        for doc in ds.get("documents") or ():
            if not isinstance(doc, dict):
                continue
            nodes = _as_dict(doc.get("nodes"))
            layout = _as_dict(doc.get("layout"))
            bids = nodes.get("backendNodeId")
            n_idxs = layout.get("nodeIndex")
            styles = layout.get("styles")
            if not (
                isinstance(bids, list) and isinstance(n_idxs, list) and isinstance(styles, list)
            ):
                continue
            for ni, style_idxs in zip(n_idxs, styles, strict=False):
                if (
                    isinstance(ni, int)
                    and 0 <= ni < len(bids)
                    and isinstance(style_idxs, list)
                    and style_idxs
                ):
                    str_idx = style_idxs[0]
                    if (
                        isinstance(str_idx, int)
                        and 0 <= str_idx < len(strings)
                        and strings[str_idx] == "pointer"
                        and isinstance(bids[ni], int)
                    ):
                        pointer_ids.add(bids[ni])
        return pointer_ids

    def snap(
        self,
        *,
        interactive: bool = False,
        all_refs: bool = False,
        diff: bool = False,
        max_depth: int | None = None,
        max_text: int = 120,
        include_urls: bool = False,
        vision_hints: bool = True,
        selector: str | None = None,
        stats: bool = False,
    ) -> tuple[snapshot.Snapshot, str]:
        """Capture a compressed AX tree snapshot (or scoped diff vs previous)."""
        self.enable("Accessibility")
        self.enable("Runtime")
        scope = snapshot.make_scope(
            interactive_only=interactive,
            all_refs=all_refs,
            max_depth=max_depth,
            selector=selector,
        )
        latest = self._load_latest_snapshot()
        prev_for_diff = (
            snapshot.load_scoped_snapshot(self.instance_dir, self.target_id, scope)
            if self.instance_dir is not None
            else None
        )

        url, title = self.page_info()
        if selector:
            backend_id = self._query_backend_node_id(selector)
            self.enable("DOM")
            ax_res = self.client.send(
                "Accessibility.getPartialAXTree",
                {"backendNodeId": backend_id, "fetchRelatives": False},
            )
            raw_nodes = ax_res.get("nodes") or []
        else:
            raw_nodes = self._collect_full_ax_tree(max_depth=max_depth)

        regions = self._detect_vision_regions() if vision_hints else []
        pointer_ids = self._collect_pointer_backend_ids()
        curr = snapshot.build_snapshot_from_ax_tree(
            raw_nodes,
            url=url,
            title=title,
            interactive_only=interactive,
            all_refs=all_refs,
            max_depth=max_depth,
            max_text=max_text,
            include_urls=include_urls,
            vision_regions=regions,
            clickable_backend_ids=pointer_ids,
            previous=latest,
        )
        curr.scope = scope
        self._preserve_som_marks(curr, latest)
        self._save_snapshot(curr)

        if diff:
            result = snapshot.diff_snapshots(
                prev_for_diff,
                curr,
                max_text=max_text,
                include_stats=stats,
            )
            return curr, result.text
        text = snapshot.format_snapshot(
            curr,
            max_text=max_text,
            include_vision_hints=vision_hints,
            include_stats=stats,
        )
        return curr, text

    def _after_action(
        self,
        summary: str,
        *,
        baseline: snapshot.Snapshot | None,
        latest: snapshot.Snapshot | None = None,
        diff: bool,
        full_snap: bool = False,
        wait_after: float = 0.12,
        stats: bool = False,
        dialog: dict[str, Any] | None = None,
    ) -> ActionResult:
        if dialog is not None:
            return ActionResult(summary=summary, dialog=dialog)
        if wait_after > 0:
            self.client.poll_events(timeout=wait_after)
            if self._last_dialog is not None:
                dlg = self._last_dialog
                self._last_dialog = None
                return ActionResult(summary=summary, dialog=dlg)
        if not diff and not full_snap:
            return ActionResult(summary=summary)
        try:
            self.enable("Accessibility")
            url, title = self.page_info()
            raw_nodes = self._collect_full_ax_tree()
            pointer_ids = self._collect_pointer_backend_ids()
            curr = snapshot.build_snapshot_from_ax_tree(
                raw_nodes,
                url=url,
                title=title,
                clickable_backend_ids=pointer_ids,
                previous=latest if latest is not None else baseline,
            )
            self._preserve_som_marks(curr, latest if latest is not None else baseline)
            self._save_snapshot(curr)
            if full_snap or baseline is None:
                text = snapshot.format_snapshot(curr, include_stats=stats)
                return ActionResult(summary=summary, diff=text)
            diff_res = snapshot.diff_snapshots(baseline, curr, include_stats=stats)
            return ActionResult(
                summary=summary,
                diff=diff_res.text,
                stats={
                    "added": diff_res.added,
                    "removed": diff_res.removed,
                    "changed": diff_res.changed,
                    "diff_chars": diff_res.diff_chars,
                    "full_chars": diff_res.full_chars,
                    "full_fallback": diff_res.full_fallback,
                },
            )
        except (cdp.CDPError, BrowserError) as exc:
            _debug(f"post-action snapshot failed: {exc}")
            return ActionResult(summary=summary, diff=f"# (snapshot unavailable: {exc})")

    def _center_for_backend_node(self, backend_id: int) -> tuple[float, float]:
        self.enable("DOM")
        with contextlib.suppress(cdp.CDPError):
            self.client.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_id})

        try:
            quads_res = self.client.send("DOM.getContentQuads", {"backendNodeId": backend_id})
            for quad in quads_res.get("quads") or []:
                if isinstance(quad, list) and len(quad) == 8:
                    xs, ys = quad[0::2], quad[1::2]
                    if max(xs) - min(xs) > 0 and max(ys) - min(ys) > 0:
                        return sum(xs) / 4.0, sum(ys) / 4.0
        except cdp.CDPError as exc:
            _debug(f"getContentQuads fallback for node {backend_id}: {exc}")

        try:
            box_res = self.client.send("DOM.getBoxModel", {"backendNodeId": backend_id})
            model = _as_dict(box_res.get("model"))
            border = model.get("border") or model.get("content")
            if isinstance(border, list) and len(border) == 8:
                return sum(border[0::2]) / 4.0, sum(border[1::2]) / 4.0
        except cdp.CDPError as exc:
            _debug(f"getBoxModel fallback for node {backend_id}: {exc}")

        resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        obj = _as_dict(resolved.get("object"))
        object_id = obj.get("objectId")
        if not object_id:
            raise BrowserError(f"element (backendNodeId={backend_id}) is no longer in the DOM")
        try:
            call = self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": (
                        "function() {"
                        "  const el = this.nodeType === 3 ? this.parentElement : this;"
                        "  if (!el || !el.getBoundingClientRect) return null;"
                        "  el.scrollIntoView({block:'center', inline:'center'});"
                        "  const r = el.getBoundingClientRect();"
                        "  return {x: r.left + r.width/2, y: r.top + r.height/2,"
                        " w: r.width, h: r.height};"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
            val = call.get("result", {}).get("value")
            if isinstance(val, dict) and (val.get("w", 0) > 0 or val.get("h", 0) > 0):
                return float(val["x"]), float(val["y"])
        finally:
            self._release_object(object_id)
        raise BrowserError("element has zero size or is not visible on the page")

    def _validate_hit_target(self, backend_id: int) -> None:
        """Reject targets that are outside the viewport or covered by another element."""
        try:
            resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        except cdp.CDPError as exc:
            _debug(f"DOM.resolveNode while validating target failed: {exc}")
            return
        object_id = _as_dict(resolved.get("object")).get("objectId")
        if not object_id:
            return
        try:
            call = self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": (
                        "function() {"
                        "  const el = this.nodeType === 3 ? this.parentElement : this;"
                        "  if (!el || !el.getBoundingClientRect) {"
                        "    return {ok:false, kind:'invalid',"
                        "      reason:'target is not a DOM element'};"
                        "  }"
                        "  const r = el.getBoundingClientRect();"
                        "  if (r.width <= 0 || r.height <= 0) {"
                        "    return {ok:false, kind:'zero-size',"
                        "      reason:'target has zero size'};"
                        "  }"
                        "  const x = r.left + r.width / 2;"
                        "  const y = r.top + r.height / 2;"
                        "  const vw = window.innerWidth || 0;"
                        "  const vh = window.innerHeight || 0;"
                        "  if (!vw || !vh || x < 0 || y < 0 || x >= vw || y >= vh) {"
                        "    return {ok:false, kind:'off-viewport', x: x, y: y,"
                        "      viewport: {width: vw, height: vh},"
                        "      reason:'target center is outside the viewport'};"
                        "  }"
                        "  const deepHit = (root) => {"
                        "    const hit = root ? root.elementFromPoint(x, y) : null;"
                        "    if (hit && hit.shadowRoot) {"
                        "      const inner = deepHit(hit.shadowRoot);"
                        "      if (inner) return inner;"
                        "    }"
                        "    return hit;"
                        "  };"
                        "  const hit = deepHit(document);"
                        "  if (!hit) {"
                        "    return {ok:false, kind:'not-hit-testable', x: x, y: y,"
                        "      reason:'no element at the target point'};"
                        "  }"
                        "  const within = (node, ancestor) => {"
                        "    let n = node;"
                        "    while (n) {"
                        "      if (n === ancestor) return true;"
                        "      n = n.parentNode || (n.getRootNode ? n.getRootNode().host : null);"
                        "    }"
                        "    return false;"
                        "  };"
                        "  if (!within(hit, el) && !within(el, hit)) {"
                        "    const tag = (hit.tagName || '').toLowerCase();"
                        "    const id = hit.id ? '#' + hit.id : '';"
                        "    const clsText = typeof hit.className === 'string'"
                        "      ? hit.className.trim() : '';"
                        "    const cls = clsText ? '.' + clsText.replaceAll(' ', '.') : '';"
                        "    const occluder = tag + id + cls;"
                        "    return {ok:false, kind:'occluded', x: x, y: y,"
                        "      occluder: occluder,"
                        "      reason:'target is covered by ' + occluder};"
                        "  }"
                        "  return {ok:true, x: x, y: y};"
                        "}"
                    ),
                    "returnByValue": True,
                },
                timeout=5.0,
            )
        except cdp.CDPError as exc:
            _debug(f"hit-test validation skipped for node {backend_id}: {exc}")
            return
        finally:
            self._release_object(object_id)

        outcome = _as_dict(call.get("result")).get("value")
        if not isinstance(outcome, dict) or outcome.get("ok") is not False:
            return
        kind = str(outcome.get("kind") or "")
        if kind == "off-viewport":
            viewport = _as_dict(outcome.get("viewport"))
            vw = float(viewport.get("width") or 0)
            vh = float(viewport.get("height") or 0)
            x = float(outcome.get("x") or 0)
            y = float(outcome.get("y") or 0)
            raise BrowserError(
                f"target is outside the viewport (center {x:.0f},{y:.0f}; "
                f"viewport {vw:.0f}x{vh:.0f}); scroll it into view and retry"
            )
        if kind == "occluded":
            occluder = str(outcome.get("occluder") or "another element")
            raise BrowserError(
                f"target is occluded by {occluder}; dismiss the overlay or scroll it into "
                "view and retry"
            )
        if kind == "zero-size":
            raise BrowserError("target has zero size or is not visible on the page")

    def _resolve_target_point(
        self,
        *,
        ref: str | None = None,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
    ) -> tuple[float, float, int | None, str]:
        if xy is not None:
            return xy[0], xy[1], None, f"({xy[0]:.0f},{xy[1]:.0f})"
        if selector is not None:
            backend_id = self._query_backend_node_id(selector)
            cx, cy = self._center_for_backend_node(backend_id)
            return cx, cy, backend_id, f"selector {selector!r}"
        if ref is not None:
            cached = self._load_latest_snapshot()
            if cached is None:
                raise BrowserError(
                    f"no cached snapshot found for ref {ref!r}; run `chrome-cdp snap` first"
                )
            item = cached.find_ref(ref)
            if item is None:
                raise BrowserError(
                    f"ref {ref!r} not found in cached snapshot; run `chrome-cdp snap` to refresh"
                )
            if isinstance(item, snapshot.SnapshotNode):
                if item.backend_node_id is not None:
                    cx, cy = self._center_for_backend_node(item.backend_node_id)
                    label = f"[{item.ref}] {item.role}"
                    if item.name:
                        label += f' "{item.name[:40]}"'
                    return cx, cy, item.backend_node_id, label
                if item.bbox and len(item.bbox) == 4:
                    cx = item.bbox[0] + item.bbox[2] / 2.0
                    cy = item.bbox[1] + item.bbox[3] / 2.0
                    return cx, cy, None, f"[{item.ref}]"
                raise BrowserError(f"ref {ref!r} has no DOM node or bounding box")
            cx, cy = item.center
            return cx, cy, None, f"[{item.ref}] ({int(cx)},{int(cy)})"
        raise BrowserError("action requires a ref (e.g. e1), --selector, or --xy X,Y")

    def _try_select_native_option(self, backend_id: int) -> bool:
        resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        obj = _as_dict(resolved.get("object"))
        object_id = obj.get("objectId")
        if not object_id:
            return False
        try:
            call = self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": (
                        "function() {"
                        "  if (!(this instanceof HTMLOptionElement)) return false;"
                        "  const sel = this.closest('select');"
                        "  if (!sel || sel.disabled || this.disabled) return false;"
                        "  this.selected = true;"
                        "  sel.dispatchEvent(new Event('input', {bubbles:true}));"
                        "  sel.dispatchEvent(new Event('change', {bubbles:true}));"
                        "  return true;"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
            return bool(call.get("result", {}).get("value"))
        finally:
            self._release_object(object_id)

    def _finish_dialog_action(
        self,
        summary: str,
        *,
        baseline: snapshot.Snapshot | None,
        latest: snapshot.Snapshot | None,
        diff: bool,
        full_snap: bool,
        wait_after: float,
        stats: bool,
        dialog_event: dict[str, Any] | None,
        on_dialog: str | None,
        dialog_prompt: str | None,
    ) -> ActionResult:
        handled_dialog = self._maybe_handle_dialog(dialog_event, on_dialog, dialog_prompt)
        if handled_dialog is not None and handled_dialog.get("_handled"):
            res = self._after_action(
                summary,
                baseline=baseline,
                latest=latest,
                diff=diff,
                full_snap=full_snap,
                wait_after=wait_after,
                stats=stats,
            )
            res.dialog = handled_dialog
            return res
        return self._after_action(
            summary,
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            dialog=handled_dialog,
        )

    def _maybe_handle_dialog(
        self,
        dialog_event: dict[str, Any] | None,
        on_dialog: str | None,
        dialog_prompt: str | None,
    ) -> dict[str, Any] | None:
        if dialog_event is None or not on_dialog:
            return dialog_event
        accept = on_dialog == "accept"
        params: dict[str, Any] = {"accept": accept}
        if dialog_prompt is not None:
            params["promptText"] = dialog_prompt
        try:
            self.client.send("Page.handleJavaScriptDialog", params, timeout=5.0)
        except cdp.CDPError as exc:
            _debug(f"handleJavaScriptDialog failed: {exc}")
            return dialog_event
        self._last_dialog = None
        updated = dict(dialog_event)
        updated["_handled"] = "accepted" if accept else "dismissed"
        return updated

    def open(
        self,
        url: str,
        *,
        wait: str = "load",
        timeout: float = 30.0,
        snap_after: bool = False,
        interactive: bool = False,
        stats: bool = False,
        max_text: int = 120,
        vision_hints: bool = True,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
    ) -> ActionResult:
        """Navigate to ``url`` and wait according to ``wait`` strategy."""
        target_url = targets.normalize_url(url)
        self.enable("Page")
        self.enable("Runtime")
        self.enable("Network")
        self._last_dialog = None
        self._main_doc_status = None
        self._main_doc_status_url = ""
        self.client.drain_events()
        self._ensure_page_hooks()
        self._refresh_main_frame_id()

        inflight: set[str] = set()
        last_net_change = time.monotonic()

        def _track_net(ev: dict[str, Any]) -> None:
            nonlocal last_net_change
            method = ev.get("method")
            req_id = str((ev.get("params") or {}).get("requestId", ""))
            if not req_id:
                return
            if method == "Network.requestWillBeSent":
                inflight.add(req_id)
                last_net_change = time.monotonic()
            elif method in ("Network.loadingFinished", "Network.loadingFailed"):
                inflight.discard(req_id)
                last_net_change = time.monotonic()

        track_network = wait == "networkidle"
        if track_network:
            self.client.on("*", _track_net)

        dialog_event: dict[str, Any] | None = None
        timed_out = False
        nav: dict[str, Any] | None = None
        nav_event: dict[str, Any] | None = None
        try:
            try:
                nav, nav_event = self.client.send_or_event(
                    "Page.navigate",
                    {"url": target_url},
                    interrupt_events=set(_DIALOG_EVENTS),
                    timeout=timeout,
                )
            except cdp.CDPTimeoutError:
                timed_out = True

            if nav_event is not None:
                dialog_event = self._maybe_handle_dialog(
                    _as_dict(nav_event.get("params")),
                    on_dialog or "accept",
                    dialog_prompt,
                )
            if nav is not None:
                error_text = nav.get("errorText")
                if error_text:
                    raise BrowserError(f"navigation to {target_url} failed: {error_text}")

            is_same_doc = (
                nav is not None
                and nav_event is None
                and "loaderId" not in nav
                and target_url != "about:blank"
            )
            if not is_same_doc and wait != "none" and not timed_out:
                deadline = time.monotonic() + timeout
                target_event = (
                    "Page.domContentEventFired"
                    if wait == "domcontentloaded"
                    else "Page.loadEventFired"
                )
                while time.monotonic() < deadline:
                    pending = self._last_dialog
                    if pending is not None:
                        self._last_dialog = None
                        handled = self._maybe_handle_dialog(
                            pending,
                            on_dialog or "accept",
                            dialog_prompt,
                        )
                        if handled is not None:
                            dialog_event = handled
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        self.client.wait_for_event(
                            target_event,
                            timeout=min(0.25, remaining),
                        )
                        break
                    except cdp.CDPTimeoutError:
                        continue

                if wait == "networkidle" and not timed_out:
                    while time.monotonic() < deadline:
                        self.client.poll_events(timeout=0.1)
                        pending = self._last_dialog
                        if pending is not None:
                            self._last_dialog = None
                            handled = self._maybe_handle_dialog(
                                pending,
                                on_dialog or "accept",
                                dialog_prompt,
                            )
                            if handled is not None:
                                dialog_event = handled
                        if not inflight and (time.monotonic() - last_net_change) >= 0.4:
                            break
        finally:
            if track_network:
                _remove_event_listener(self.client, "*", _track_net)

        pending = self._last_dialog
        if pending is not None:
            self._last_dialog = None
            handled = self._maybe_handle_dialog(
                pending,
                on_dialog or "accept",
                dialog_prompt,
            )
            if handled is not None:
                dialog_event = handled

        final_url, title = self.page_info()
        summary = f"opened {final_url or target_url}"
        if title:
            summary += f" | {title}"
        if timed_out:
            summary += " [load timeout]"

        auth = self._detect_auth(
            final_url,
            status=self._main_doc_status,
            requested_url=target_url,
        )
        notice = format_auth_notice(auth)
        notices = [notice] if notice else []
        data: dict[str, Any] = {"url": final_url, "title": title}
        if auth is not None:
            data["auth"] = auth
        if dialog_event is not None:
            data["dialog"] = dialog_event
        if snap_after:
            snap_obj, snap_text = self.snap(
                interactive=interactive,
                stats=stats,
                max_text=max_text,
                vision_hints=vision_hints,
            )
            if not snap_obj.nodes and target_url.startswith(("http://", "https://")):
                settle_deadline = time.monotonic() + min(1.5, max(0.2, timeout))
                while time.monotonic() < settle_deadline and not snap_obj.nodes:
                    self._pause_or_poll(0.15)
                    snap_obj, snap_text = self.snap(
                        interactive=interactive,
                        stats=stats,
                        max_text=max_text,
                        vision_hints=vision_hints,
                    )
            return ActionResult(
                summary=summary,
                diff=snap_text,
                dialog=dialog_event,
                data=data,
                notices=notices,
            )
        return ActionResult(
            summary=summary,
            dialog=dialog_event,
            data=data,
            notices=notices,
        )

    def click(
        self,
        ref: str | None = None,
        *,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        button: str = "left",
        double: bool = False,
        wait_after: float = 0.15,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
    ) -> ActionResult:
        """Click an element via real CDP mouse events and return an incremental AX diff."""
        if button not in _BUTTON_MASKS:
            raise BrowserError(f"invalid mouse button {button!r}: expected left, right, or middle")
        self.enable("Page")
        self._last_dialog = None
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()

        cx, cy, backend_id, label = self._resolve_target_point(ref=ref, selector=selector, xy=xy)
        if (
            not double
            and button == "left"
            and backend_id is not None
            and self._try_select_native_option(backend_id)
        ):
            return self._after_action(
                f"selected option {label}",
                baseline=baseline,
                latest=latest,
                diff=diff,
                full_snap=full_snap,
                wait_after=wait_after,
                stats=stats,
            )

        if backend_id is not None:
            self._validate_hit_target(backend_id)

        mask = _BUTTON_MASKS[button]
        self.client.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
        )
        clicks = 2 if double else 1
        dialog_event: dict[str, Any] | None = None
        for idx in range(1, clicks + 1):
            _, ev = self.client.send_or_event(
                "Input.dispatchMouseEvent",
                {
                    "type": "mousePressed",
                    "x": cx,
                    "y": cy,
                    "button": button,
                    "buttons": mask,
                    "clickCount": idx,
                },
                interrupt_events=set(_DIALOG_EVENTS),
            )
            if ev is not None:
                dialog_event = _as_dict(ev.get("params"))
                break
            _, ev = self.client.send_or_event(
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseReleased",
                    "x": cx,
                    "y": cy,
                    "button": button,
                    "buttons": 0,
                    "clickCount": idx,
                },
                interrupt_events=set(_DIALOG_EVENTS),
            )
            if ev is not None:
                dialog_event = _as_dict(ev.get("params"))
                break

        verb = "double-clicked" if double else ("right-clicked" if button == "right" else "clicked")
        return self._finish_dialog_action(
            f"{verb} {label}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            dialog_event=dialog_event,
            on_dialog=on_dialog,
            dialog_prompt=dialog_prompt,
        )

    def hover(
        self,
        ref: str | None = None,
        *,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        wait_after: float = 0.1,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Move the real mouse pointer over a ref, selector, or viewport point."""
        self.enable("Page")
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()
        cx, cy, _backend_id, label = self._resolve_target_point(ref=ref, selector=selector, xy=xy)
        self.client.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
        )
        return self._after_action(
            f"hovered {label}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
        )

    def console_logs(self, wait_ms: int = 500) -> list[dict[str, Any]]:
        """Return console messages, page errors, and log entries seen by the page.

        In current Chrome, ``Runtime.enable`` does not replay console history,
        while ``Log.enable`` replays entries such as failed resource loads.
        Listeners are attached before enabling so that replay is captured, and
        the page-side ring buffer supplies ``console.*`` calls made before the
        client attached. Overlapping entries are dropped during the merge, so
        identical messages logged back to back collapse into one entry.
        """
        entries: list[dict[str, Any]] = []

        def _on_console(event: dict[str, Any]) -> None:
            params = _as_dict(event.get("params"))
            args = params.get("args")
            text = (
                " ".join(_format_remote_arg(arg) for arg in args) if isinstance(args, list) else ""
            )
            source = ""
            line: int | None = None
            frames = _as_dict(params.get("stackTrace")).get("callFrames")
            if isinstance(frames, list) and frames and isinstance(frames[0], dict):
                frame = frames[0]
                source = str(frame.get("url") or "")
                raw_line = frame.get("lineNumber")
                if isinstance(raw_line, int):
                    line = raw_line + 1
            entries.append(
                _console_entry(params.get("type"), text, source, line, params.get("timestamp"))
            )

        def _on_exception(event: dict[str, Any]) -> None:
            params = _as_dict(event.get("params"))
            details = _as_dict(params.get("exceptionDetails"))
            exception = _as_dict(details.get("exception"))
            text = str(
                exception.get("description") or details.get("text") or "JavaScript exception"
            )
            raw_line = details.get("lineNumber")
            entries.append(
                _console_entry(
                    "error",
                    text,
                    details.get("url"),
                    raw_line + 1 if isinstance(raw_line, int) else None,
                    params.get("timestamp"),
                )
            )

        def _on_log(event: dict[str, Any]) -> None:
            entry = _as_dict(_as_dict(event.get("params")).get("entry"))
            raw_line = entry.get("lineNumber")
            entries.append(
                _console_entry(
                    entry.get("level"),
                    entry.get("text"),
                    entry.get("url"),
                    raw_line + 1 if isinstance(raw_line, int) else None,
                    entry.get("timestamp"),
                )
            )

        listeners: list[tuple[str, Any]] = [
            ("Runtime.consoleAPICalled", _on_console),
            ("Runtime.exceptionThrown", _on_exception),
            ("Log.entryAdded", _on_log),
        ]
        for method, callback in listeners:
            self.client.on(method, callback)
        ring: Any = []
        try:
            self.enable("Runtime")
            self.enable("Log")
            self.client.poll_events(timeout=max(0.0, wait_ms / 1000.0))
            ring = self.eval_js(_CONSOLE_LOG_JS, await_promise=False, timeout=5.0)
        finally:
            for method, callback in listeners:
                _remove_event_listener(self.client, method, callback)

        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str, int | None]] = set()
        for entry in entries:
            key = (entry["level"], entry["text"], entry["source"], entry["line"])
            if key in seen:
                continue
            seen.add(key)
            merged.append(entry)

        replayed = {(entry["level"], entry["text"]) for entry in merged}
        if isinstance(ring, list):
            for raw in ring:
                if not isinstance(raw, dict):
                    continue
                entry = _console_entry(
                    raw.get("level"),
                    raw.get("text"),
                    raw.get("source"),
                    raw.get("line"),
                    raw.get("timestamp"),
                )
                if (entry["level"], entry["text"]) in replayed:
                    continue
                replayed.add((entry["level"], entry["text"]))
                merged.append(entry)
        return merged

    def net_logs(self, wait_ms: int = 500, *, failed_only: bool = False) -> list[dict[str, Any]]:
        """Merge resource timings, fetch/XHR ring buffers, and live Network events."""
        live: dict[str, dict[str, Any]] = {}
        live_order: list[str] = []

        def _slot(params: dict[str, Any]) -> dict[str, Any]:
            request_id = str(params.get("requestId") or "")
            if request_id not in live:
                live[request_id] = {}
                live_order.append(request_id)
            return live[request_id]

        def _on_request(event: dict[str, Any]) -> None:
            params = _as_dict(event.get("params"))
            request = _as_dict(params.get("request"))
            slot = _slot(params)
            slot["method"] = str(request.get("method") or "")
            slot["url"] = str(request.get("url") or "")
            slot["type"] = str(params.get("type") or "")

        def _on_response(event: dict[str, Any]) -> None:
            params = _as_dict(event.get("params"))
            response = _as_dict(params.get("response"))
            slot = _slot(params)
            status = response.get("status")
            if isinstance(status, int):
                slot["status"] = status
            slot["url"] = str(response.get("url") or slot.get("url") or "")
            slot["type"] = str(params.get("type") or slot.get("type") or "")

        def _on_failed(event: dict[str, Any]) -> None:
            params = _as_dict(event.get("params"))
            slot = _slot(params)
            slot["failed"] = True
            slot["error"] = str(params.get("errorText") or "")

        def _on_finished(event: dict[str, Any]) -> None:
            _slot(_as_dict(event.get("params")))["finished"] = True

        listeners: list[tuple[str, Any]] = [
            ("Network.requestWillBeSent", _on_request),
            ("Network.responseReceived", _on_response),
            ("Network.loadingFailed", _on_failed),
            ("Network.loadingFinished", _on_finished),
        ]
        for method, callback in listeners:
            self.client.on(method, callback)
        data: Any = {}
        try:
            self.enable("Network")
            self.enable("Runtime")
            self.client.poll_events(timeout=max(0.0, wait_ms / 1000.0))
            data = self.eval_js(_NET_LOG_JS, await_promise=False, timeout=5.0)
        finally:
            for method, callback in listeners:
                _remove_event_listener(self.client, method, callback)

        merged: dict[str, dict[str, Any]] = {}
        url_order: list[str] = []

        def _entry(url: str) -> dict[str, Any]:
            if url not in merged:
                merged[url] = {
                    "method": None,
                    "status": None,
                    "duration_ms": None,
                    "type": None,
                    "failed": False,
                    "url": url,
                }
                url_order.append(url)
            return merged[url]

        payload = _as_dict(data)
        base_url = str(payload.get("href") or "")

        def _normalize_url(raw: Any) -> str:
            url = str(raw or "")
            if base_url and url:
                return urllib.parse.urljoin(base_url, url)
            return url

        def _set_duration(entry: dict[str, Any], raw: Any) -> None:
            if isinstance(raw, (int, float)):
                entry["duration_ms"] = round(float(raw), 1)

        resources = payload.get("resources")
        if isinstance(resources, list):
            for raw in resources:
                if not isinstance(raw, dict):
                    continue
                url = _normalize_url(raw.get("name"))
                if not url:
                    continue
                entry = _entry(url)
                entry["type"] = str(raw.get("type") or entry["type"] or "resource")
                _set_duration(entry, raw.get("duration"))

        buffered = payload.get("requests")
        if isinstance(buffered, list):
            for raw in buffered:
                if not isinstance(raw, dict):
                    continue
                url = _normalize_url(raw.get("url"))
                if not url:
                    continue
                entry = _entry(url)
                method = str(raw.get("method") or "")
                if method:
                    entry["method"] = method
                status = raw.get("status")
                if isinstance(status, int):
                    entry["status"] = status
                entry["type"] = str(raw.get("type") or entry["type"] or "resource")
                _set_duration(entry, raw.get("duration"))
                if bool(raw.get("failed")) or (isinstance(status, int) and status >= 400):
                    entry["failed"] = True

        for request_id in live_order:
            raw = live[request_id]
            url = _normalize_url(raw.get("url"))
            if not url:
                continue
            entry = _entry(url)
            method = str(raw.get("method") or "")
            if method:
                entry["method"] = method
            status = raw.get("status")
            if isinstance(status, int):
                entry["status"] = status
            kind = str(raw.get("type") or "")
            if kind:
                entry["type"] = kind.lower()
            if bool(raw.get("failed")) or (isinstance(status, int) and status >= 400):
                entry["failed"] = True

        results = [merged[url] for url in url_order]
        if failed_only:
            results = [entry for entry in results if entry["failed"]]
        return results

    def _ensure_input_cleared(self, backend_id: int) -> None:
        try:
            resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        except cdp.CDPError as exc:
            _debug(f"DOM.resolveNode while clearing input failed: {exc}")
            return
        object_id = _as_dict(resolved.get("object")).get("objectId")
        if not object_id:
            return
        try:
            self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": (
                        "function() {"
                        "  if (this instanceof HTMLInputElement"
                        " || this instanceof HTMLTextAreaElement) {"
                        "    if (this.value !== '') {"
                        "      const proto = Object.getPrototypeOf(this);"
                        "      const desc = Object.getOwnPropertyDescriptor(proto, 'value');"
                        "      if (desc && desc.set) desc.set.call(this, '');"
                        "      else this.value = '';"
                        "      this.dispatchEvent(new Event('input', {bubbles:true}));"
                        "      this.dispatchEvent(new Event('change', {bubbles:true}));"
                        "    }"
                        "  }"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
        except cdp.CDPError as exc:
            _debug(f"input clear fallback failed: {exc}")
        finally:
            self._release_object(object_id)

    def _dispatch_key_chord(self, spec: str) -> dict[str, Any] | None:
        key, code, vk, text, modifiers = parse_key_chord(spec)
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

        _, ev = self.client.send_or_event(
            "Input.dispatchKeyEvent",
            down_params,
            interrupt_events=set(_DIALOG_EVENTS),
        )
        if ev is not None:
            return _as_dict(ev.get("params"))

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
        _, ev = self.client.send_or_event(
            "Input.dispatchKeyEvent",
            up_params,
            interrupt_events=set(_DIALOG_EVENTS),
        )
        return _as_dict(ev.get("params")) if ev is not None else None

    def fill(
        self,
        value: str,
        *,
        ref: str | None = None,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        append: bool = False,
        delay_ms: int = 0,
        submit: bool = False,
        wait_after: float = 0.12,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
    ) -> ActionResult:
        """Focus an input (if given), optionally clear it, and insert ``value``.

        When ``append=True`` and no target is passed, text is inserted into the
        currently focused element (replacing the separate ``type`` command).
        """
        self.enable("Page")
        self.enable("DOM")
        self._last_dialog = None
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()

        has_target = ref is not None or selector is not None or xy is not None
        dialog_event: dict[str, Any] | None = None
        if has_target:
            cx, cy, backend_id, label = self._resolve_target_point(
                ref=ref, selector=selector, xy=xy
            )
            if backend_id is not None:
                self._validate_hit_target(backend_id)
            self.client.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
            )
            _, ev = self.client.send_or_event(
                "Input.dispatchMouseEvent",
                {
                    "type": "mousePressed",
                    "x": cx,
                    "y": cy,
                    "button": "left",
                    "buttons": 1,
                    "clickCount": 1,
                },
                interrupt_events=set(_DIALOG_EVENTS),
            )
            if ev is not None:
                dialog_event = _as_dict(ev.get("params"))
            else:
                _, ev = self.client.send_or_event(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseReleased",
                        "x": cx,
                        "y": cy,
                        "button": "left",
                        "buttons": 0,
                        "clickCount": 1,
                    },
                    interrupt_events=set(_DIALOG_EVENTS),
                )
                if ev is not None:
                    dialog_event = _as_dict(ev.get("params"))
            if dialog_event is None and backend_id is not None:
                with contextlib.suppress(cdp.CDPError):
                    self.client.send("DOM.focus", {"backendNodeId": backend_id})
        elif append:
            backend_id = None
            label = "focused element"
        else:
            raise BrowserError(
                "fill requires a ref, --selector, or --xy (or pass --append to type into focus)"
            )

        if dialog_event is None and not append:
            select_all = "Meta+a" if sys.platform == "darwin" else "Control+a"
            dialog_event = self._dispatch_key_chord(select_all)
            if dialog_event is None:
                dialog_event = self._dispatch_key_chord("Backspace")
            if dialog_event is None and backend_id is not None:
                self._ensure_input_cleared(backend_id)

        if dialog_event is None and value:
            if delay_ms > 0:
                delay_s = delay_ms / 1000.0
                for ch in value:
                    self.client.send("Input.insertText", {"text": ch})
                    time.sleep(delay_s)
            else:
                self.client.send("Input.insertText", {"text": value})

        if dialog_event is None and submit:
            dialog_event = self._dispatch_key_chord("Enter")
        verb = "typed into" if append and not has_target else "filled"
        return self._finish_dialog_action(
            f"{verb} {label}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            dialog_event=dialog_event,
            on_dialog=on_dialog,
            dialog_prompt=dialog_prompt,
        )

    def press(
        self,
        key: str,
        *,
        wait_after: float = 0.12,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
    ) -> ActionResult:
        """Press a key or chord such as ``Enter``, ``Escape``, ``Control+a``."""
        self.enable("Page")
        self._last_dialog = None
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()
        dialog_event = self._dispatch_key_chord(key)
        return self._finish_dialog_action(
            f"pressed {key}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            dialog_event=dialog_event,
            on_dialog=on_dialog,
            dialog_prompt=dialog_prompt,
        )

    def select(
        self,
        *,
        ref: str | None = None,
        selector: str | None = None,
        value: str | None = None,
        label: str | None = None,
        index: int | None = None,
        wait_after: float = 0.12,
        diff: bool = True,
        stats: bool = False,
    ) -> ActionResult:
        """Select an option in a ``<select>`` element by value, visible label, or index."""
        if value is None and label is None and index is None:
            raise BrowserError("select requires --value, --label, or --index")
        self.enable("DOM")
        self.enable("Runtime")
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()
        _, _, backend_id, desc = self._resolve_target_point(ref=ref, selector=selector)
        if backend_id is None:
            raise BrowserError("select requires a DOM element ref or --selector")

        resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        object_id = _as_dict(resolved.get("object")).get("objectId")
        if not object_id:
            raise BrowserError(f"element {desc} is no longer in the DOM")
        try:
            call = self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "arguments": [{"value": value}, {"value": label}, {"value": index}],
                    "functionDeclaration": (
                        "function(val, lbl, idx) {"
                        "  const sel = this instanceof HTMLSelectElement"
                        " ? this : this.closest('select');"
                        "  if (!sel) return {ok:false, err:'element is not a <select>'};"
                        "  const opts = Array.from(sel.options);"
                        "  let chosen = null;"
                        "  if (idx !== null && idx !== undefined) chosen = opts[idx] || null;"
                        "  else if (val !== null && val !== undefined)"
                        "    chosen = opts.find(o => o.value === String(val)) || null;"
                        "  else if (lbl !== null && lbl !== undefined)"
                        "    chosen = opts.find(o => o.text.trim() === String(lbl).trim()) || null;"
                        "  if (!chosen) return {ok:false, err:'matching option not found'};"
                        "  chosen.selected = true;"
                        "  sel.dispatchEvent(new Event('input', {bubbles:true}));"
                        "  sel.dispatchEvent(new Event('change', {bubbles:true}));"
                        "  return {ok:true, value: chosen.value, text: chosen.text.trim()};"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
            outcome = call.get("result", {}).get("value")
            if not isinstance(outcome, dict) or not outcome.get("ok"):
                err = outcome.get("err") if isinstance(outcome, dict) else "select failed"
                raise BrowserError(f"failed to select on {desc}: {err}")
        finally:
            self._release_object(object_id)

        return self._after_action(
            f"selected {outcome.get('text')!r} (value={outcome.get('value')!r}) on {desc}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            wait_after=wait_after,
            stats=stats,
        )

    def scroll(
        self,
        direction: str = "down",
        amount: int = 500,
        *,
        ref: str | None = None,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        diff: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Scroll the viewport via mouse wheel or scroll an element into view."""
        self.enable("Page")
        baseline = self._load_baseline_snapshot()
        latest = self._load_latest_snapshot()
        if (ref or selector) and direction == "into-view":
            _, _, backend_id, label = self._resolve_target_point(ref=ref, selector=selector)
            if backend_id is not None:
                self.enable("DOM")
                self.client.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_id})
            return self._after_action(
                f"scrolled {label} into view",
                baseline=baseline,
                latest=latest,
                diff=diff,
                stats=stats,
            )

        dir_lower = direction.lower()
        deltas = {
            "down": (0, amount),
            "up": (0, -amount),
            "right": (amount, 0),
            "left": (-amount, 0),
        }
        if dir_lower not in deltas:
            raise BrowserError(
                f"invalid scroll direction {direction!r}: "
                "expected down, up, left, right, or into-view"
            )
        dx, dy = deltas[dir_lower]
        if xy is not None or ref is not None or selector is not None:
            px, py, _, _ = self._resolve_target_point(ref=ref, selector=selector, xy=xy)
        else:
            dims = self.eval_js(
                "({w: window.innerWidth || 800, h: window.innerHeight || 600})",
                await_promise=False,
            )
            px = float(dims["w"]) / 2.0 if isinstance(dims, dict) else 400.0
            py = float(dims["h"]) / 2.0 if isinstance(dims, dict) else 300.0

        self.client.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseWheel", "x": px, "y": py, "deltaX": dx, "deltaY": dy},
        )
        return self._after_action(
            f"scrolled {dir_lower} {amount}px",
            baseline=baseline,
            latest=latest,
            diff=diff,
            stats=stats,
        )

    def wait(
        self,
        *,
        text: str | None = None,
        selector: str | None = None,
        url: str | None = None,
        js: str | None = None,
        ms: int | None = None,
        gone: bool = False,
        timeout: float = 15.0,
    ) -> ActionResult:
        """Wait for visible text, CSS selector, URL regex, JS predicate, or fixed ms."""
        if ms is not None and text is None and selector is None and url is None and js is None:
            self._pause_or_poll(ms / 1000.0)
            return ActionResult(summary=f"waited {ms}ms")

        if text is None and selector is None and url is None and js is None:
            raise BrowserError("wait requires --text, --selector, --url, --js, or --ms")

        try:
            url_re = re.compile(url) if url is not None else None
        except re.error as exc:
            raise BrowserError(f"invalid --url regex {url!r}: {exc}") from exc

        deadline = time.monotonic() + max(0.1, timeout)
        while True:
            matched = True
            if text is not None:
                found_text = bool(
                    self.eval_js(
                        "((t) => {"
                        "  function hasText(doc, d) {"
                        "    if (!doc || d > 4) return false;"
                        "    if (doc.body && (doc.body.innerText || '').includes(t)) return true;"
                        "    for (const f of doc.querySelectorAll('iframe')) {"
                        "      try { if (hasText(f.contentDocument, d + 1)) return true; } "
                        "catch (_) {}"
                        "    }"
                        "    return false;"
                        "  }"
                        f"  return hasText(document, 0); }})({json.dumps(text)})",
                        await_promise=False,
                    )
                )
                matched = matched and (not found_text if gone else found_text)
            if matched and selector is not None:
                found_sel = bool(
                    self.eval_js(
                        _shadow_query_js(selector, "return Boolean(el);"),
                        await_promise=False,
                    )
                )
                matched = matched and (not found_sel if gone else found_sel)
            if matched and url_re is not None:
                cur_url, _ = self.page_info()
                found_url = bool(url_re.search(cur_url))
                matched = matched and (not found_url if gone else found_url)
            if matched and js is not None:
                val = bool(self.eval_js(f"Boolean({js})", await_promise=True))
                matched = matched and (not val if gone else val)

            if matched:
                return ActionResult(summary="wait condition satisfied")
            if time.monotonic() >= deadline:
                raise BrowserError(f"wait timed out after {timeout:.1f}s")
            self._pause_or_poll(0.12)

    def text(self, *, selector: str | None = None, markdown: bool = False) -> str:
        """Extract clean visible text or lightweight structured Markdown."""
        self.enable("Runtime")
        if markdown:
            expr = f"({snapshot.TEXT_MARKDOWN_JS})({json.dumps(selector)})"
            out = self.eval_js(expr, await_promise=False)
            if out is None and selector:
                raise BrowserError(f"element not found for selector: {selector!r}")
            return str(out or "")
        if selector:
            out = self.eval_js(
                _shadow_query_js(
                    selector,
                    "return (el.innerText || el.textContent || '').trim();",
                ),
                await_promise=False,
            )
            if out is None:
                raise BrowserError(f"element not found for selector: {selector!r}")
            return str(out)
        out = self.eval_js(
            "(() => {"
            "  const chunks = [];"
            "  function collect(doc, d) {"
            "    if (!doc || d > 4) return;"
            "    const t = (doc.body ? doc.body.innerText"
            "      : (doc.documentElement ? doc.documentElement.innerText : '') || '').trim();"
            "    if (t) chunks.push(t);"
            "    for (const f of doc.querySelectorAll('iframe')) {"
            "      try { if (f.contentDocument) collect(f.contentDocument, d + 1); } catch (_) {}"
            "    }"
            "  }"
            "  collect(document, 0);"
            "  return chunks.join('\\n\\n');"
            "})()",
            await_promise=False,
        )
        return str(out or "")

    def shot(
        self,
        path: Path | None = None,
        *,
        full_page: bool = False,
        fmt: str = "png",
        quality: int | None = None,
        som: bool = False,
        max_marks: int = 120,
        selector: str | None = None,
    ) -> ShotResult:
        """Capture a screenshot, optionally annotated with Set-of-Marks (SoM) overlays."""
        fmt_lower = fmt.lower()
        if fmt_lower == "jpg":
            fmt_lower = "jpeg"
        if fmt_lower not in ("png", "jpeg", "webp"):
            raise BrowserError(f"unsupported screenshot format {fmt!r}: use png, jpeg, or webp")

        self.enable("Page")
        self.enable("Runtime")

        marks: list[snapshot.SomMark] = []
        if som:
            raw_marks = self.eval_js(snapshot.build_som_inject_js(max_marks), await_promise=False)
            if isinstance(raw_marks, list):
                for item in raw_marks:
                    if not isinstance(item, dict):
                        continue
                    marks.append(
                        snapshot.SomMark(
                            ref=str(item.get("ref", "")),
                            tag=str(item.get("tag", "")),
                            role=str(item.get("role", "")),
                            name=str(item.get("name", "")),
                            x=float(item.get("x", 0.0)),
                            y=float(item.get("y", 0.0)),
                            width=float(item.get("width", 0.0)),
                            height=float(item.get("height", 0.0)),
                            in_shadow=bool(item.get("in_shadow", False)),
                        )
                    )

        try:
            params: dict[str, Any] = {"format": fmt_lower}
            if quality is not None and fmt_lower in ("jpeg", "webp"):
                params["quality"] = max(0, min(100, int(quality)))
            if selector:
                clip = self.eval_js(
                    _shadow_query_js(
                        selector,
                        "el.scrollIntoView({block:'center', inline:'center'}); "
                        "const r = el.getBoundingClientRect(); "
                        "return {x: r.left + window.scrollX, y: r.top + window.scrollY, "
                        "width: Math.max(1, r.width), height: Math.max(1, r.height), scale: 1};",
                    ),
                    await_promise=False,
                )
                if not isinstance(clip, dict):
                    raise BrowserError(f"element not found for selector: {selector!r}")
                params["clip"] = clip
                params["captureBeyondViewport"] = True
            elif full_page:
                params["captureBeyondViewport"] = True
                metrics = self.client.send("Page.getLayoutMetrics")
                content = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
                if isinstance(content, dict) and content.get("width") and content.get("height"):
                    params["clip"] = {
                        "x": 0,
                        "y": 0,
                        "width": float(content["width"]),
                        "height": float(content["height"]),
                        "scale": 1,
                    }
            res = self.client.send("Page.captureScreenshot", params, timeout=30.0)
        finally:
            if som:
                with contextlib.suppress(cdp.CDPError, BrowserError):
                    self.eval_js(snapshot.SOM_CLEANUP_JS, await_promise=False, timeout=5.0)

        encoded = res.get("data")
        if not isinstance(encoded, str):
            raise BrowserError("Chrome returned empty screenshot payload")
        raw_bytes = base64.b64decode(encoded)

        if som:
            cached = self._load_latest_snapshot()
            url, title = self.page_info()
            if cached is None or cached.url != url:
                # Non-full scope ensures a SoM-only shot never clobbers the diff baseline.
                cached = snapshot.Snapshot(
                    url=url, title=title, nodes=[], som_marks=marks, scope="som-only"
                )
            else:
                cached.som_marks = marks
            self._save_snapshot(cached)

        written_path: Path | None = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw_bytes)
            written_path = path

        return ShotResult(data=raw_bytes, fmt=fmt_lower, path=written_path, som_marks=marks)
