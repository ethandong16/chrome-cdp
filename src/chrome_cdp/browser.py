"""CDP page operations with real mouse/keyboard input and incremental AX diffs."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    attach,
    auth,
    cdp,
    contexts,
    diagnostics,
    input_events,
    mock,
    server,
    snapshot,
    state,
    targets,
)

_DIALOG_EVENTS = frozenset({"Page.javascriptDialogOpening"})
_NETWORK_IDLE_WINDOW = 0.5
_BUTTON_MASKS = input_events.BUTTON_MASKS
_CONSOLE_LEVEL_ALIASES = diagnostics.CONSOLE_LEVEL_ALIASES
_PAGE_HOOKS_JS = snapshot.PAGE_HOOKS_JS
_NET_LOG_JS = diagnostics.NET_LOG_JS
_CONSOLE_LOG_JS = diagnostics.CONSOLE_LOG_JS

BrowserError = input_events.BrowserError
parse_xy = input_events.parse_xy
parse_key_chord = input_events.parse_key_chord
auth_url_hint = auth.auth_url_hint
format_auth_notice = auth.format_auth_notice
_as_dict = diagnostics.as_dict
_console_level = diagnostics.console_level
_console_timestamp = diagnostics.console_timestamp
_format_remote_arg = diagnostics.format_remote_arg
_console_entry = diagnostics.console_entry
_same_url = auth.same_url
_is_benign_redirect = auth.is_benign_redirect
_remove_event_listener = diagnostics.remove_event_listener


def _debug(msg: str) -> None:
    if os.environ.get("CHROME_CDP_DEBUG"):
        print(f"[chrome-cdp debug] {msg}", file=sys.stderr)


def _resolve_upload_files(files: Sequence[str | Path]) -> list[str]:
    """Validate and resolve local file paths to absolute strings for CDP upload."""
    if not files:
        raise BrowserError("upload requires at least one file path")
    resolved: list[str] = []
    for raw in files:
        path = Path(raw).expanduser().resolve()
        if not path.exists():
            raise BrowserError(f"upload file not found: {raw!r}")
        if not path.is_file():
            raise BrowserError(f"upload path is not a regular file: {raw!r}")
        resolved.append(str(path))
    return resolved


def _format_upload_label(abs_files: Sequence[str]) -> str:
    if len(abs_files) == 1:
        return Path(abs_files[0]).name
    return f"{len(abs_files)} files"


def infer_shot_format(fmt: str | None, path: Path | None = None) -> str:
    """Resolve screenshot format from explicit ``fmt`` or ``path`` extension."""
    if fmt is not None and fmt.strip():
        fmt_lower = fmt.strip().lower()
        if fmt_lower == "jpg":
            fmt_lower = "jpeg"
    elif path is not None:
        ext = path.suffix.lower()
        if ext in (".jpg", ".jpeg"):
            fmt_lower = "jpeg"
        elif ext == ".webp":
            fmt_lower = "webp"
        else:
            fmt_lower = "png"
    else:
        fmt_lower = "png"
    if fmt_lower not in ("png", "jpeg", "webp"):
        raise BrowserError(f"unsupported screenshot format {fmt!r}: use png, jpeg, or webp")
    return fmt_lower


def _is_stale_node_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "no node with given id" in msg
        or "could not find node" in msg
        or "is no longer in the dom" in msg
    )


def wait_for_target_ready(
    port: int,
    target: dict[str, Any],
    *,
    bind: str = "127.0.0.1",
    timeout: float = 15.0,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
) -> dict[str, Any]:
    """Wait until a newly created tab finishes its initial non-blank navigation."""
    raw_ws = str(target.get("webSocketDebuggerUrl") or "")
    target_id = str(target.get("id") or "")
    ws_only = browser_client is not None or attach.load_ws_only_state(instance_dir) is not None
    if not raw_ws and not (ws_only and target_id):
        return target
    deadline = time.monotonic() + max(0.2, timeout)
    updated = dict(target)
    try:
        if ws_only and target_id:
            if browser_client is not None:
                session_cm: contextlib.AbstractContextManager[cdp.CDPClient] = (
                    browser_client.attach_target(
                        target_id,
                        owns_browser=False,
                        timeout=min(timeout, 5.0),
                    )
                )
            else:
                ws_state = attach.load_ws_only_state(instance_dir)
                if ws_state is None:
                    return updated
                root = attach.connect_browser_ws(
                    ws_state.endpoint,
                    instance_dir=instance_dir,
                    timeout=min(timeout, 5.0),
                    allow_prompt=True,
                )
                try:
                    session_cm = root.attach_target(
                        target_id,
                        owns_browser=True,
                        timeout=min(timeout, 5.0),
                    )
                except BaseException:
                    root.close()
                    raise
        else:
            ws_url = targets.rewrite_ws_url(raw_ws, bind, port)
            session_cm = cdp.CDPClient.connect(ws_url, timeout=min(timeout, 5.0))
        with session_cm as client:
            client.send("Runtime.enable")
            while time.monotonic() < deadline:
                res = client.send(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "({url: String(location.href || ''), "
                            "title: String(document.title || ''), "
                            "ready: String(document.readyState || '')})"
                        ),
                        "returnByValue": True,
                    },
                    timeout=min(3.0, max(0.2, deadline - time.monotonic())),
                )
                val = _as_dict(_as_dict(res.get("result")).get("value"))
                cur_url = str(val.get("url") or "")
                ready = str(val.get("ready") or "")
                if cur_url and cur_url != "about:blank" and ready in ("interactive", "complete"):
                    updated["url"] = cur_url
                    updated["title"] = str(val.get("title") or "")
                    break
                time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
    except (cdp.CDPError, server.ServerError, OSError) as exc:
        _debug(f"wait_for_target_ready skipped: {exc}")
    return updated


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


def _shadow_query_all_js(selector: str, action_body: str) -> str:
    parts = _shadow_selector_parts(selector)
    return (
        "((parts) => {"
        "  let root = document;"
        "  for (let i = 0; i < parts.length - 1; i++) {"
        "    const host = root ? root.querySelector(parts[i]) : null;"
        "    if (!host) return [];"
        "    root = host.shadowRoot || null;"
        "  }"
        "  const els = root ? Array.from(root.querySelectorAll(parts[parts.length - 1])) : [];"
        f"  {action_body}"
        f"}})({json.dumps(parts)})"
    )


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
            elif self.dialog.get("_auto_dismissed"):
                parts.append(
                    f"! dialog ({dtype}): {dmsg!r} [auto-dismissed] "
                    "— re-run with --on-dialog accept|dismiss"
                )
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


class ExpectError(BrowserError):
    """Keep the diagnostic sample that triggered an assertion for failure artifacts."""

    def __init__(self, failures: list[str], console: list[dict[str, Any]]) -> None:
        super().__init__("expect failed: " + "; ".join(failures))
        self.console = console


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
        self._downloads: dict[str, dict[str, Any]] = {}
        self._download_dir: Path = self._default_download_dir()
        self._download_behavior_dir: str | None = None
        self._main_doc_status: int | None = None
        self._main_doc_status_url = ""
        self._main_frame_id: str | None = None
        self._document_generation = 0
        self._hooks_installed = False
        self._fetch_interception_active = False
        self.client.on("Page.frameNavigated", self._on_frame_navigated)
        self.client.on("Page.javascriptDialogOpening", self._on_dialog)
        self.client.on("Browser.downloadWillBegin", self._on_download_begin)
        self.client.on("Page.downloadWillBegin", self._on_download_begin)
        self.client.on("Browser.downloadProgress", self._on_download_progress)
        self.client.on("Page.downloadProgress", self._on_download_progress)
        self.client.on("Network.responseReceived", self._on_network_response)

    def _default_download_dir(self) -> Path:
        env_dir = os.environ.get("CHROME_CDP_DOWNLOAD_DIR")
        if env_dir:
            return Path(env_dir).expanduser().resolve()
        if self.instance_dir is not None:
            return (self.instance_dir / "downloads").resolve()
        return (Path.cwd() / "downloads").resolve()

    def _ensure_download_behavior(self, directory: Path | None = None) -> Path:
        target = (
            directory.expanduser().resolve()
            if directory is not None
            else self._default_download_dir()
        )
        if self._download_behavior_dir == str(target) and target.exists():
            return target
        if self.instance_dir is not None and target == self._default_download_dir():
            state.ensure_state_dir(target)
        else:
            target.mkdir(parents=True, exist_ok=True)
        try:
            self.client.send(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow",
                    "downloadPath": str(target),
                    "eventsEnabled": True,
                },
            )
        except cdp.CDPError:
            try:
                self.client.send(
                    "Page.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": str(target)},
                )
            except cdp.CDPError as exc:
                _debug(f"download behavior setup failed: {exc}")
                return target
        self._download_dir = target
        self._download_behavior_dir = str(target)
        return target

    def _on_frame_navigated(self, event: dict[str, Any]) -> None:
        frame = _as_dict(_as_dict(event.get("params")).get("frame"))
        if frame and not frame.get("parentId"):
            self._document_generation += 1

    def _check_document(self, generation: int) -> None:
        if self._document_generation != generation:
            raise BrowserError("Page navigated during snapshot capture. Run snap again.")

    def _on_dialog(self, event: dict[str, Any]) -> None:
        params = event.get("params")
        self._last_dialog = params if isinstance(params, dict) else {}

    def _on_download_begin(self, event: dict[str, Any]) -> None:
        params = _as_dict(event.get("params"))
        guid = str(params.get("guid") or "")
        if not guid:
            return
        entry = self._downloads.setdefault(guid, {"guid": guid, "state": "inProgress"})
        if params.get("url"):
            entry["url"] = str(params["url"])
        if params.get("suggestedFilename"):
            entry["filename"] = str(params["suggestedFilename"])
        entry.setdefault("state", "inProgress")

    def _on_download_progress(self, event: dict[str, Any]) -> None:
        params = _as_dict(event.get("params"))
        guid = str(params.get("guid") or "")
        if not guid:
            return
        entry = self._downloads.setdefault(guid, {"guid": guid, "state": "inProgress"})
        for key in ("state", "receivedBytes", "totalBytes"):
            if key in params:
                entry[key] = params[key]
        if params.get("filePath"):
            entry["path"] = str(params["filePath"])

    def _collect_downloads(self, timeout: float) -> list[dict[str, Any]]:
        if not self._downloads:
            return []
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            pending = [
                item for item in self._downloads.values() if item.get("state") == "inProgress"
            ]
            if not pending:
                break
            self.client.poll_events(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
        results: list[dict[str, Any]] = []
        for guid in list(self._downloads):
            entry = self._downloads.pop(guid)
            state_name = str(entry.get("state") or "inProgress")
            path = entry.get("path")
            resolved: Path | None
            if isinstance(path, str) and path:
                resolved = Path(path)
            else:
                filename = str(entry.get("filename") or "").strip()
                candidate = self._download_dir / Path(filename).name if filename else None
                resolved = candidate if candidate is not None and candidate.exists() else None
            if resolved is not None:
                entry["path"] = str(resolved)
            if state_name == "inProgress":
                state_name = (
                    "completed" if resolved is not None and resolved.exists() else "unfinished"
                )
                entry["state"] = state_name
            results.append(entry)
        return results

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
        browser_client: cdp.CDPClient | None = None,
    ) -> BrowserPage:
        """Connect to a page target over WebSocket."""
        if isolated and target_spec:
            raise BrowserError("--isolated cannot be combined with --target")
        ws_state = attach.load_ws_only_state(instance_dir)
        use_browser_ws = browser_client is not None or ws_state is not None
        owned_root: cdp.CDPClient | None = None
        active_browser = browser_client
        if use_browser_ws and active_browser is None and ws_state is not None:
            owned_root = attach.connect_browser_ws(
                ws_state.endpoint,
                instance_dir=instance_dir,
                timeout=timeout,
                allow_prompt=True,
            )
            active_browser = owned_root

        created_context_id: str | None = None
        ws_kwargs: dict[str, Any] = {}
        if use_browser_ws:
            ws_kwargs["instance_dir"] = instance_dir
            ws_kwargs["browser_client"] = active_browser
        try:
            if isolated:
                target = contexts.create_isolated_target(
                    port,
                    "about:blank",
                    bind=bind,
                    timeout=min(timeout, 5.0),
                    **ws_kwargs,
                )
                created_context_id = str(target.get("browserContextId") or "") or None
            elif new_tab:
                target = (
                    targets.create_target(
                        port,
                        "about:blank",
                        bind=bind,
                        timeout=timeout,
                        **ws_kwargs,
                    )
                    if use_browser_ws
                    else server.new_target(port, "about:blank", bind=bind, timeout=timeout)
                )
            else:
                resolve_kwargs: dict[str, Any] = {
                    "bind": bind,
                    "target_spec": target_spec,
                    "instance_dir": instance_dir,
                    "create_if_empty": True,
                }
                if active_browser is not None:
                    resolve_kwargs["browser_client"] = active_browser
                target = targets.resolve_target(port, **resolve_kwargs)
            target_id = str(target.get("id", ""))
            prev_active = (
                state.get_active_target(instance_dir)
                if isolated and instance_dir is not None
                else None
            )
            if use_browser_ws and active_browser is not None:
                if not target_id:
                    raise BrowserError("browser returned a target without an id")
                client = active_browser.attach_target(
                    target_id,
                    owns_browser=owned_root is not None,
                    timeout=timeout,
                )
                owned_root = None
            else:
                raw_ws = str(target.get("webSocketDebuggerUrl", ""))
                if not raw_ws:
                    raise BrowserError(
                        f"target {target_id[:8] or '?'} has no webSocketDebuggerUrl "
                        "(another DevTools client may hold exclusive access)"
                    )
                ws_url = targets.rewrite_ws_url(raw_ws, bind, port)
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
                page._ensure_download_behavior()
                page._ensure_page_hooks()
            except BaseException:
                page.close()
                raise
        except BaseException:
            if created_context_id:
                with contextlib.suppress(contexts.ContextError, cdp.CDPError, OSError):
                    contexts.dispose_browser_context(
                        port,
                        created_context_id,
                        bind=bind,
                        **ws_kwargs,
                    )
            if owned_root is not None:
                owned_root.close()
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
        dispose_kwargs: dict[str, Any] = {}
        if attach.load_ws_only_state(self.instance_dir) is not None:
            dispose_kwargs["instance_dir"] = self.instance_dir
        with contextlib.suppress(contexts.ContextError, cdp.CDPError, OSError):
            contexts.dispose_browser_context(
                self.port,
                ctx_id,
                bind=self.bind,
                **dispose_kwargs,
            )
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
        browser_client: cdp.CDPClient | None = None,
    ) -> Iterator[BrowserPage]:
        """Connect to a temporary tab in a disposable isolated ``BrowserContext``.

        Does not overwrite the instance's remembered active tab, clears any
        snapshot cache files for the temporary target on exit, and disposes the
        ``BrowserContext`` in ``finally``.
        """
        ws_only = browser_client is not None or attach.load_ws_only_state(instance_dir) is not None
        eph_kwargs: dict[str, Any] = {}
        if ws_only:
            eph_kwargs["instance_dir"] = instance_dir
            eph_kwargs["browser_client"] = browser_client
        with contexts.ephemeral_target(
            port,
            bind=bind,
            timeout=min(timeout, 5.0),
            **eph_kwargs,
        ) as target:
            target_id = str(target.get("id", ""))
            raw_ws = str(target.get("webSocketDebuggerUrl", ""))
            shared_browser = target.get("_browser_client")
            if ws_only and isinstance(shared_browser, cdp.CDPClient):
                client = shared_browser.attach_target(
                    target_id,
                    owns_browser=False,
                    timeout=timeout,
                )
            else:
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
                page._ensure_download_behavior()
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
            if self._last_dialog is not None:
                self._hooks_installed = False
                return
            self.client.send(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _PAGE_HOOKS_JS},
                timeout=2.0,
            )
        except cdp.CDPError as exc:
            _debug(f"addScriptToEvaluateOnNewDocument skipped: {exc}")
            if isinstance(exc, cdp.CDPTimeoutError):
                self._hooks_installed = False
                return
        try:
            self.eval_js(_PAGE_HOOKS_JS, await_promise=False, timeout=2.0)
        except (BrowserError, cdp.CDPError) as exc:
            _debug(f"page hooks injection skipped: {exc}")
            if isinstance(exc, cdp.CDPTimeoutError) or self._last_dialog is not None:
                self._hooks_installed = False

    def _load_latest_snapshot(self) -> snapshot.Snapshot | None:
        if self.instance_dir is None:
            return None
        return snapshot.load_cached_snapshot(self.instance_dir, self.target_id)

    def _load_baseline_snapshot(self) -> snapshot.Snapshot | None:
        if self.instance_dir is None:
            return None
        return snapshot.load_baseline_snapshot(self.instance_dir, self.target_id)

    def _action_snapshots(
        self, diff: bool, full_snap: bool = False
    ) -> tuple[snapshot.Snapshot | None, snapshot.Snapshot | None]:
        # Ref resolution can load the latest snapshot on demand without reading a baseline.
        if not diff and not full_snap:
            return None, None
        latest = self._load_latest_snapshot()
        if full_snap and latest is not None:
            return None, latest
        return self._load_baseline_snapshot(), latest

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
        return auth.classify_auth_gate(
            url,
            self._probe_auth_form(),
            status=status,
            status_url=self._main_doc_status_url,
            requested_url=requested_url,
        )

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

    def _collect_full_snapshot_data(
        self, max_depth: int | None = None
    ) -> tuple[list[dict[str, Any]], set[int]]:
        """Overlap the two largest independent reads before resolving frame ownership."""
        params = {"depth": max_depth + 6} if max_depth is not None else {}
        ax, styles = self.client.send_with_optional(
            ("Accessibility.getFullAXTree", params),
            ("DOMSnapshot.captureSnapshot", {"computedStyles": ["cursor"]}),
        )
        if isinstance(styles, cdp.CDPError):
            _debug(f"DOMSnapshot.captureSnapshot skipped: {styles}")
            pointer_ids: set[int] = set()
        else:
            pointer_ids = self._pointer_backend_ids(styles)
        return self._stitch_ax_frames(ax, max_depth), pointer_ids

    def _collect_full_ax_tree(self) -> list[dict[str, Any]]:
        """Fetch the AX tree without collecting pointer styles for locator queries."""
        return self._stitch_ax_frames(self.client.send("Accessibility.getFullAXTree", {}), None)

    def _stitch_ax_frames(
        self, ax_main: dict[str, Any], max_depth: int | None
    ) -> list[dict[str, Any]]:
        """Stitch non-empty child iframe AX subtrees into the main-frame AX tree."""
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
            if len(child_nodes) <= 1:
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
            root_set = set(child_roots)
            for node in remapped:
                if node["nodeId"] in root_set:
                    node.pop("parentId", None)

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
        return self._pointer_backend_ids(ds)

    @staticmethod
    def _pointer_backend_ids(ds: dict[str, Any]) -> set[int]:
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

    def _query_ax_subtree(self, backend_id: int) -> list[dict[str, Any]]:
        """Return a complete selector subtree or request the full-tree fallback."""
        try:
            # queryAXTree omits child documents, even for frame owners with custom roles.
            if self.eval_js("window.length === 0", await_promise=False) is not True:
                return []
            result = self.client.send("Accessibility.queryAXTree", {"backendNodeId": backend_id})
        except (BrowserError, cdp.CDPCommandError) as exc:
            _debug(f"Scoped AX query unavailable: {exc}")
            return []

        nodes = result.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            return []
        root = _as_dict(nodes[0])
        if root.get("backendDOMNodeId") != backend_id:
            return []

        # Chrome returns parents before children. Reject disconnected or truncated results.
        pending = {str(root.get("nodeId", ""))}
        for node in nodes:
            node_id = _as_dict(node).get("nodeId")
            if not isinstance(node_id, str) or not node_id or node_id not in pending:
                return []
            pending.remove(node_id)
            pending.update(str(cid) for cid in node.get("childIds") or ())
            if node.get("ignored"):
                # Match getFullAXTree so hidden controls cannot affect clickable ancestors.
                node["role"] = {"type": "role", "value": "none"}
        return [] if pending else nodes

    def _descendant_backend_ids(self, backend_id: int) -> set[int]:
        """Collect ``backendNodeId``s for ``backend_id`` and all its DOM descendants."""
        try:
            self.enable("DOM")
            described = self.client.send(
                "DOM.describeNode",
                {"backendNodeId": backend_id, "depth": -1, "pierce": True},
            )
        except cdp.CDPError as exc:
            _debug(f"DOM.describeNode subtree lookup skipped: {exc}")
            return {backend_id}

        collected: set[int] = set()

        def _visit(node: Any) -> None:
            if not isinstance(node, dict):
                return
            bid = node.get("backendNodeId")
            if isinstance(bid, int):
                collected.add(bid)
            for child in node.get("children") or ():
                _visit(child)
            for shadow in node.get("shadowRoots") or ():
                _visit(shadow)
            if "contentDocument" in node:
                _visit(node["contentDocument"])

        _visit(described.get("node"))
        collected.add(backend_id)
        return collected

    def _extract_ax_subtree(
        self,
        full_nodes: list[dict[str, Any]],
        backend_id: int,
    ) -> list[dict[str, Any]]:
        """Extract the AX subtree rooted at ``backend_id`` from ``full_nodes``."""
        if not full_nodes:
            return []
        by_id = {str(n["nodeId"]): n for n in full_nodes if isinstance(n, dict) and n.get("nodeId")}
        root_ids: list[str] = [
            str(n["nodeId"])
            for n in full_nodes
            if isinstance(n, dict) and n.get("nodeId") and n.get("backendDOMNodeId") == backend_id
        ]
        if not root_ids:
            descendant_bids = self._descendant_backend_ids(backend_id)
            matching_ids = {
                str(n["nodeId"])
                for n in full_nodes
                if isinstance(n, dict)
                and n.get("nodeId")
                and isinstance(n.get("backendDOMNodeId"), int)
                and n["backendDOMNodeId"] in descendant_bids
            }
            parent_of: dict[str, str] = {}
            for node in full_nodes:
                if not isinstance(node, dict) or not node.get("nodeId"):
                    continue
                pid = str(node["nodeId"])
                for cid in node.get("childIds") or ():
                    parent_of[str(cid)] = pid

            def _has_matching_ancestor(nid: str) -> bool:
                cur = parent_of.get(nid)
                seen_anc: set[str] = set()
                while cur and cur not in seen_anc:
                    seen_anc.add(cur)
                    if cur in matching_ids:
                        return True
                    cur = parent_of.get(cur)
                return False

            root_ids = [
                str(n["nodeId"])
                for n in full_nodes
                if isinstance(n, dict)
                and str(n.get("nodeId", "")) in matching_ids
                and not _has_matching_ancestor(str(n["nodeId"]))
            ]

        if not root_ids:
            return []

        root_set = set(root_ids)
        subtree: list[dict[str, Any]] = []
        visited: set[str] = set()

        def _collect(nid: str) -> None:
            if nid in visited:
                return
            visited.add(nid)
            raw = by_id.get(nid)
            if raw is None:
                return
            copied = dict(raw)
            if nid in root_set:
                copied.pop("parentId", None)
            subtree.append(copied)
            for cid in raw.get("childIds") or ():
                _collect(str(cid))

        for rid in root_ids:
            _collect(rid)
        return subtree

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
        find: str | None = None,
        redact: str = "sensitive",
    ) -> tuple[snapshot.Snapshot, str]:
        """Capture a compressed AX tree snapshot (or scoped diff vs previous)."""
        if redact not in ("sensitive", "all", "off"):
            raise BrowserError(f"invalid redact mode {redact!r}: expected sensitive, all, or off")
        if find is not None:
            if diff:
                raise BrowserError("--find cannot be combined with --diff")
            try:
                snapshot.compile_find_pattern(find)
            except ValueError as exc:
                raise BrowserError(str(exc)) from exc
        self._clear_preexisting_dialog()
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
            snapshot.load_scoped_snapshot(self.instance_dir, self.target_id, scope, latest=latest)
            if diff and self.instance_dir is not None
            else None
        )

        document = self._document_generation
        url, title = self.page_info()
        pointer_ids: set[int] | Callable[[], set[int]]
        if selector:
            backend_id = self._query_backend_node_id(selector)
            raw_nodes = self._query_ax_subtree(backend_id)
            if not raw_nodes:
                raw_nodes = self._extract_ax_subtree(self._collect_full_ax_tree(), backend_id)
            if not raw_nodes:
                self.enable("DOM")
                ax_res = self.client.send(
                    "Accessibility.getPartialAXTree",
                    {"backendNodeId": backend_id, "fetchRelatives": True},
                )
                raw_nodes = ax_res.get("nodes") or []
            pointer_ids = self._collect_pointer_backend_ids
        else:
            raw_nodes, pointer_ids = self._collect_full_snapshot_data(max_depth)

        regions = self._detect_vision_regions() if vision_hints else []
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
        self._check_document(document)
        curr.scope = scope
        self._preserve_som_marks(curr, latest)
        self._save_snapshot(curr)

        if find is not None:
            text = snapshot.find_snapshot(
                curr,
                find,
                max_text=max_text,
                include_vision_hints=vision_hints,
                redact=redact,
            )
            return curr, text
        if diff:
            result = snapshot.diff_snapshots(
                prev_for_diff,
                curr,
                max_text=max_text,
                include_stats=stats,
                redact=redact,
            )
            return curr, result.text
        text = snapshot.format_snapshot(
            curr,
            max_text=max_text,
            include_vision_hints=vision_hints,
            include_stats=stats,
            redact=redact,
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
        download_timeout: float = 15.0,
        redact: str = "sensitive",
    ) -> ActionResult:
        notices: list[str] = []
        if dialog is not None:
            return ActionResult(summary=summary, dialog=dialog)
        if wait_after > 0:
            self.client.poll_events(timeout=wait_after)
        if self._last_dialog is not None:
            dlg = self._last_dialog
            self._last_dialog = None
            cleared = self._maybe_handle_dialog(dlg, None, None)
            return ActionResult(summary=summary, dialog=cleared)
        downloads = self._collect_downloads(download_timeout)
        for entry in downloads:
            filename = str(entry.get("filename") or entry.get("url") or "file")
            path = str(entry.get("path") or "")
            state_name = str(entry.get("state") or "inProgress")
            if state_name == "completed" and path:
                notices.append(f"! downloaded {filename} -> {path}")
            elif state_name == "canceled":
                notices.append(f"! download canceled ({filename})")
            else:
                notices.append(f"! download {state_name} ({filename})")
        data: dict[str, Any] = {"downloads": downloads} if downloads else {}
        if not diff and not full_snap:
            return ActionResult(summary=summary, notices=notices, data=data)
        try:
            self.enable("Accessibility")
            document = self._document_generation
            url, title = self.page_info()
            raw_nodes, pointer_ids = self._collect_full_snapshot_data()
            self._check_document(document)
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
                text = snapshot.format_snapshot(
                    curr,
                    include_stats=stats,
                    redact=redact,
                )
                return ActionResult(summary=summary, diff=text, notices=notices, data=data)
            diff_res = snapshot.diff_snapshots(
                baseline,
                curr,
                include_stats=stats,
                redact=redact,
            )
            return ActionResult(
                summary=summary,
                diff=diff_res.text,
                notices=notices,
                data=data,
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
            return ActionResult(
                summary=summary,
                diff=f"# (snapshot unavailable: {exc})",
                notices=notices,
                data=data,
            )

    def _scroll_backend_node_to_center(self, backend_id: int) -> None:
        self.enable("DOM")
        with contextlib.suppress(cdp.CDPError):
            self.client.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_id})
        try:
            resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        except cdp.CDPError as exc:
            if _is_stale_node_error(exc):
                raise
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
                        "  const el = this.nodeType === 3 ? this.parentElement : this;"
                        "  if (el && el.scrollIntoView) {"
                        "    el.scrollIntoView({block:'center', inline:'center'});"
                        "  }"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
        except cdp.CDPError as exc:
            _debug(f"scrollIntoView center fallback for node {backend_id}: {exc}")
        finally:
            self._release_object(object_id)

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
                        "  if (!this.isConnected) return {detached: true};"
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
            if isinstance(val, dict) and val.get("detached"):
                raise BrowserError(f"element (backendNodeId={backend_id}) is no longer in the DOM")
            if isinstance(val, dict) and (val.get("w", 0) > 0 or val.get("h", 0) > 0):
                return float(val["x"]), float(val["y"])
        finally:
            self._release_object(object_id)
        raise BrowserError("element has zero size or is not visible on the page")

    def _validate_hit_target(
        self,
        backend_id: int,
        *,
        allow_label: bool = False,
    ) -> tuple[float, float] | None:
        """Reject targets outside the viewport or occluded; return an exposed hit point."""
        try:
            resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        except cdp.CDPError as exc:
            _debug(f"DOM.resolveNode while validating target failed: {exc}")
            return None
        object_id = _as_dict(resolved.get("object")).get("objectId")
        if not object_id:
            return None
        try:
            call = self.client.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": object_id,
                    "functionDeclaration": snapshot.HIT_TEST_JS,
                    "arguments": [{"value": allow_label}],
                    "returnByValue": True,
                },
                timeout=5.0,
            )
        except cdp.CDPError as exc:
            _debug(f"hit-test validation skipped for node {backend_id}: {exc}")
            return None
        finally:
            self._release_object(object_id)

        outcome = _as_dict(call.get("result")).get("value")
        if not isinstance(outcome, dict):
            return None
        if outcome.get("ok") is not False:
            hx = outcome.get("x")
            hy = outcome.get("y")
            if isinstance(hx, (int, float)) and isinstance(hy, (int, float)):
                return float(hx), float(hy)
            return None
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
        return None

    def _heal_stale_ref(
        self,
        cached: snapshot.Snapshot,
        item: snapshot.SnapshotNode,
        ref: str,
        *,
        cause: Exception | None = None,
    ) -> int:
        """Re-resolve a stale ``[eN]`` ref on the same URL by unique ``(role, name)``."""
        stale_msg = (
            f"ref {ref!r} is stale (element no longer in DOM); run `chrome-cdp snap` to refresh"
        )
        norm_name = " ".join(item.name.split())
        if not cached.url or not item.role or not norm_name:
            raise BrowserError(stale_msg) from cause
        document = self._document_generation
        try:
            cur_url, cur_title = self.page_info()
        except (BrowserError, cdp.CDPError):
            raise BrowserError(stale_msg) from cause
        if cur_url != cached.url:
            raise BrowserError(stale_msg) from cause
        try:
            self.enable("Accessibility")
            raw_nodes, pointer_ids = self._collect_full_snapshot_data()
            self._check_document(document)
            live_snap = snapshot.build_snapshot_from_ax_tree(
                raw_nodes,
                url=cur_url,
                title=cur_title,
                clickable_backend_ids=pointer_ids,
                previous=cached,
            )
        except (BrowserError, cdp.CDPError):
            raise BrowserError(stale_msg) from cause

        matches = [
            node
            for node in live_snap.nodes
            if node.backend_node_id is not None
            and node.role == item.role
            and " ".join(node.name.split()) == norm_name
        ]
        if len(matches) == 1:
            healed_id = matches[0].backend_node_id
            assert healed_id is not None
            item.backend_node_id = healed_id
            if self.instance_dir is not None:
                snapshot.save_cached_snapshot(
                    self.instance_dir,
                    self.target_id,
                    cached,
                    update_baseline=False,
                )
            return healed_id
        if len(matches) > 1:
            if self.instance_dir is not None:
                live_snap.scope = cached.scope
                self._preserve_som_marks(live_snap, cached)
                snapshot.save_cached_snapshot(
                    self.instance_dir,
                    self.target_id,
                    live_snap,
                    update_baseline=False,
                )
            candidates = ", ".join(f'[{m.ref}] {m.role} "{m.name[:30]}"' for m in matches[:5])
            raise BrowserError(
                f"ref {ref!r} is stale after DOM update and matched {len(matches)} elements "
                f"({candidates}); pick a candidate ref or run `chrome-cdp snap` to refresh"
            ) from cause
        raise BrowserError(stale_msg) from cause

    def _ensure_live_backend_node_id(
        self,
        cached: snapshot.Snapshot,
        item: snapshot.SnapshotNode,
        ref: str,
    ) -> int:
        """Verify ``item.backend_node_id`` still exists in the DOM, healing once if replaced."""
        if item.backend_node_id is None:
            raise BrowserError(f"ref {ref!r} does not map to a DOM node")
        self.enable("DOM")
        try:
            resolved = self.client.send("DOM.resolveNode", {"backendNodeId": item.backend_node_id})
            object_id = _as_dict(resolved.get("object")).get("objectId")
            if not object_id:
                return self._heal_stale_ref(cached, item, ref)
            try:
                check = self.client.send(
                    "Runtime.callFunctionOn",
                    {
                        "objectId": object_id,
                        "functionDeclaration": "function() { return this.isConnected; }",
                        "returnByValue": True,
                    },
                )
            finally:
                self._release_object(object_id)
            if _as_dict(check.get("result")).get("value") is False:
                return self._heal_stale_ref(cached, item, ref)
            return item.backend_node_id
        except cdp.CDPError as exc:
            if _is_stale_node_error(exc):
                return self._heal_stale_ref(cached, item, ref, cause=exc)
            raise

    def _resolve_backend_node_id(
        self,
        *,
        cached: snapshot.Snapshot | None = None,
        ref: str | None = None,
        selector: str | None = None,
    ) -> tuple[int, str]:
        """Resolve a DOM backendNodeId without requiring visibility or non-zero size."""
        if selector is not None:
            backend_id = self._query_backend_node_id(selector)
            return backend_id, f"selector {selector!r}"
        if ref is not None:
            if cached is None:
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
            if isinstance(item, snapshot.SnapshotNode) and item.backend_node_id is not None:
                backend_id = self._ensure_live_backend_node_id(cached, item, ref)
                label = f"[{item.ref}] {item.role}"
                if item.name:
                    label += f' "{item.name[:40]}"'
                return backend_id, label
            raise BrowserError(f"ref {ref!r} does not map to a DOM node")
        raise BrowserError("upload requires a ref (e.g. e1) or --selector")

    def _resolve_semantic_node(
        self,
        *,
        role: str | None = None,
        text: str | None = None,
    ) -> tuple[int, str]:
        if role is None and text is None:
            raise BrowserError("semantic locator requires role or text")
        self.enable("Accessibility")
        raw_nodes = self._collect_full_ax_tree()
        transient = snapshot.build_snapshot_from_ax_tree(raw_nodes)

        def _norm(value: str) -> str:
            return " ".join(value.split()).casefold()

        candidates = [node for node in transient.nodes if node.backend_node_id is not None]
        if role is not None:
            role_norm = role.strip().casefold()
            if not role_norm:
                raise BrowserError("semantic locator role cannot be empty")
            matches = [node for node in candidates if node.role.casefold() == role_norm]
        else:
            matches = candidates
        if text is not None:
            target = _norm(text)
            if not target:
                raise BrowserError("semantic locator text cannot be empty")
            exact = [node for node in matches if _norm(node.name) == target]
            if exact:
                matches = exact
            else:
                matches = [node for node in matches if target in _norm(node.name)]
                if len(matches) > 1:
                    interactive = [node for node in matches if node.interactive]
                    if interactive:
                        matches = interactive
        desc = "role=" + repr(role) if role is not None else ""
        if text is not None:
            desc = f"{desc} text={text!r}".strip()
        if not matches:
            raise BrowserError(
                f"no element matched semantic locator ({desc}); run `chrome-cdp snap` to inspect"
            )
        if len(matches) > 1:
            labels = ", ".join(f'[{node.role} "{node.name[:30]}"]' for node in matches[:5])
            raise BrowserError(
                f"ambiguous semantic locator ({desc}): matched {len(matches)} elements: {labels}"
            )
        node = matches[0]
        if node.backend_node_id is None:
            raise BrowserError(f"semantic locator ({desc}) has no DOM node")
        label = f"semantic {desc} [{node.role}"
        if node.name:
            label += f' "{node.name[:40]}"'
        label += "]"
        return node.backend_node_id, label

    def _resolve_target_point(
        self,
        *,
        cached: snapshot.Snapshot | None = None,
        ref: str | None = None,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        role: str | None = None,
        text: str | None = None,
    ) -> tuple[float, float, int | None, str]:
        if role is not None or text is not None:
            if ref is not None or selector is not None or xy is not None:
                raise BrowserError(
                    "semantic locator (--role/--text) cannot be combined with ref, selector, or xy"
                )
            backend_id, label = self._resolve_semantic_node(role=role, text=text)
            cx, cy = self._center_for_backend_node(backend_id)
            return cx, cy, backend_id, label
        if xy is not None:
            return xy[0], xy[1], None, f"({xy[0]:.0f},{xy[1]:.0f})"
        if selector is not None:
            backend_id = self._query_backend_node_id(selector)
            cx, cy = self._center_for_backend_node(backend_id)
            return cx, cy, backend_id, f"selector {selector!r}"
        if ref is not None:
            if cached is None:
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
                    backend_id = item.backend_node_id
                    try:
                        cx, cy = self._center_for_backend_node(backend_id)
                    except (cdp.CDPError, BrowserError) as exc:
                        if _is_stale_node_error(exc):
                            backend_id = self._heal_stale_ref(cached, item, ref, cause=exc)
                            cx, cy = self._center_for_backend_node(backend_id)
                        else:
                            raise
                    label = f"[{item.ref}] {item.role}"
                    if item.name:
                        label += f' "{item.name[:40]}"'
                    return cx, cy, backend_id, label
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
        download_timeout: float = 15.0,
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
                download_timeout=download_timeout,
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
            download_timeout=download_timeout,
        )

    def _dismiss_open_dialog(
        self,
        dialog: dict[str, Any],
        *,
        accept: bool = False,
        prompt_text: str | None = None,
    ) -> bool:
        params: dict[str, Any] = {"accept": accept}
        if prompt_text is not None:
            params["promptText"] = prompt_text
        try:
            self.client.send("Page.handleJavaScriptDialog", params, timeout=3.0)
        except cdp.CDPError as exc:
            _debug(f"handleJavaScriptDialog failed: {exc}")
            return False
        # A second dialog can arrive before Chrome acknowledges the first one.
        # Consume just the handled event so it cannot interrupt the next input.
        with contextlib.suppress(cdp.CDPTimeoutError):
            self.client.wait_for_event(
                "Page.javascriptDialogOpening",
                predicate=lambda event: event.get("params") is dialog,
                timeout=0,
            )
        if self._last_dialog is dialog:
            self._last_dialog = None
        return True

    def _clear_preexisting_dialog(
        self,
        *,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
    ) -> dict[str, Any] | None:
        try:
            self.enable("Page")
            if self._last_dialog is None:
                self.client.poll_events(timeout=0.05, ready_only=True)
        except cdp.CDPError as exc:
            _debug(f"dialog pre-check skipped: {exc}")
            return None
        pending = self._last_dialog
        if pending is None:
            return None
        return self._maybe_handle_dialog(pending, on_dialog, dialog_prompt)

    def _maybe_handle_dialog(
        self,
        dialog_event: dict[str, Any] | None,
        on_dialog: str | None,
        dialog_prompt: str | None,
    ) -> dict[str, Any] | None:
        if dialog_event is None:
            return None
        if not on_dialog:
            if self._dismiss_open_dialog(dialog_event, accept=False):
                updated = dict(dialog_event)
                updated["_auto_dismissed"] = True
                return updated
            return dialog_event
        accept = on_dialog == "accept"
        if not self._dismiss_open_dialog(dialog_event, accept=accept, prompt_text=dialog_prompt):
            return dialog_event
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
        selector: str | None = None,
        max_depth: int | None = None,
        stats: bool = False,
        max_text: int = 120,
        vision_hints: bool = True,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
        redact: str = "sensitive",
    ) -> ActionResult:
        """Navigate to ``url`` and wait according to ``wait`` strategy."""
        target_url = targets.normalize_url(url)
        self.enable("Page")
        self._ensure_download_behavior()
        self._clear_preexisting_dialog(
            on_dialog=on_dialog,
            dialog_prompt=dialog_prompt,
        )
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
        notices: list[str] = []
        data: dict[str, Any] = {"url": final_url, "title": title}
        if self._main_doc_status is not None and self._main_doc_status >= 400:
            data["status"] = self._main_doc_status
            notices.append(f"! http-status {self._main_doc_status}: {final_url or target_url}")
        notice = format_auth_notice(auth)
        if notice:
            notices.append(notice)
        if auth is not None:
            data["auth"] = auth
        if dialog_event is not None:
            data["dialog"] = dialog_event
        if snap_after:
            snap_obj, snap_text = self.snap(
                interactive=interactive,
                selector=selector,
                max_depth=max_depth,
                stats=stats,
                max_text=max_text,
                vision_hints=vision_hints,
                redact=redact,
            )
            if not snap_obj.nodes and target_url.startswith(("http://", "https://")):
                settle_deadline = time.monotonic() + min(1.5, max(0.2, timeout))
                while time.monotonic() < settle_deadline and not snap_obj.nodes:
                    self._pause_or_poll(0.15)
                    snap_obj, snap_text = self.snap(
                        interactive=interactive,
                        selector=selector,
                        max_depth=max_depth,
                        stats=stats,
                        max_text=max_text,
                        vision_hints=vision_hints,
                        redact=redact,
                    )
            return ActionResult(
                summary=summary,
                diff=snap_text,
                dialog=dialog_event,
                data=data,
                notices=notices,
            )
        if not snap_after and self.instance_dir is not None:
            snapshot.clear_cached_snapshot(self.instance_dir, self.target_id)
        return ActionResult(
            summary=summary,
            dialog=dialog_event,
            data=data,
            notices=notices,
        )

    def upload(
        self,
        files: Sequence[str | Path],
        *,
        ref: str | None = None,
        selector: str | None = None,
        wait_after: float = 0.15,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Assign local file(s) to an ``<input type="file">`` via ``DOM.setFileInputFiles``."""
        abs_files = _resolve_upload_files(files)
        self.enable("Page")
        self.enable("DOM")
        self._last_dialog = None
        baseline, latest = self._action_snapshots(diff, full_snap)
        backend_id, label = self._resolve_backend_node_id(cached=latest, ref=ref, selector=selector)
        try:
            self.client.send(
                "DOM.setFileInputFiles",
                {"files": abs_files, "backendNodeId": backend_id},
            )
        except cdp.CDPError as exc:
            if ref is not None and _is_stale_node_error(exc):
                raise BrowserError(
                    f"ref {ref!r} is stale (element no longer in DOM); "
                    "run `chrome-cdp snap` to refresh"
                ) from exc
            raise
        return self._after_action(
            f"uploaded {_format_upload_label(abs_files)} to {label}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
        )

    def click(
        self,
        ref: str | None = None,
        *,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        role: str | None = None,
        text: str | None = None,
        button: str = "left",
        double: bool = False,
        wait_after: float = 0.15,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
        on_dialog: str | None = None,
        dialog_prompt: str | None = None,
        upload_files: Sequence[str | Path] | None = None,
        upload_timeout: float = 5.0,
        download_dir: Path | None = None,
        download_timeout: float = 15.0,
    ) -> ActionResult:
        """Click an element via real CDP mouse events and return an incremental AX diff."""
        if button not in _BUTTON_MASKS:
            raise BrowserError(f"invalid mouse button {button!r}: expected left, right, or middle")
        abs_upload_files = _resolve_upload_files(upload_files) if upload_files is not None else None
        self.enable("Page")
        self._ensure_download_behavior(download_dir)
        self._clear_preexisting_dialog()
        self._last_dialog = None
        baseline, latest = self._action_snapshots(diff, full_snap)

        cx, cy, backend_id, label = self._resolve_target_point(
            cached=latest,
            ref=ref,
            selector=selector,
            xy=xy,
            role=role,
            text=text,
        )
        if (
            abs_upload_files is None
            and not double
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
            hit_pt = self._validate_hit_target(backend_id, allow_label=button == "left")
            if hit_pt is not None:
                cx, cy = hit_pt

        chooser_event: dict[str, Any] | None = None

        def _on_chooser(ev: dict[str, Any]) -> None:
            nonlocal chooser_event
            if chooser_event is None:
                chooser_event = _as_dict(ev.get("params"))

        intercept_enabled = False
        if abs_upload_files is not None:
            self.enable("DOM")
            self.client.on("Page.fileChooserOpened", _on_chooser)
            self.client.send("Page.setInterceptFileChooserDialog", {"enabled": True})
            intercept_enabled = True

        dialog_event: dict[str, Any] | None = None
        upload_suffix = ""
        try:
            mask = _BUTTON_MASKS[button]
            self.client.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
            )
            clicks = 2 if double else 1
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

            if abs_upload_files is not None and dialog_event is None:
                deadline = time.monotonic() + max(0.2, upload_timeout)
                while (
                    chooser_event is None
                    and self._last_dialog is None
                    and time.monotonic() < deadline
                ):
                    t_poll = time.monotonic()
                    self.client.poll_events(timeout=min(0.1, max(0.01, deadline - t_poll)))
                    if (
                        chooser_event is None
                        and self._last_dialog is None
                        and (time.monotonic() - t_poll) < 0.02
                    ):
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
                if chooser_event is None and self._last_dialog is not None:
                    dialog_event = self._last_dialog
                    self._last_dialog = None
                elif chooser_event is None:
                    raise BrowserError("click did not open a file chooser dialog")
                else:
                    mode = str(chooser_event.get("mode") or "")
                    if mode == "selectSingle" and len(abs_upload_files) > 1:
                        raise BrowserError(
                            f"file chooser only accepts a single file (got {len(abs_upload_files)})"
                        )
                    chooser_bid = chooser_event.get("backendNodeId")
                    if not isinstance(chooser_bid, int):
                        raise BrowserError("file chooser opened without a target DOM node")
                    self.client.send(
                        "DOM.setFileInputFiles",
                        {"files": abs_upload_files, "backendNodeId": chooser_bid},
                    )
                    upload_suffix = f" (uploaded {_format_upload_label(abs_upload_files)})"
        finally:
            if intercept_enabled:
                _remove_event_listener(self.client, "Page.fileChooserOpened", _on_chooser)
                with contextlib.suppress(cdp.CDPError):
                    self.client.send("Page.setInterceptFileChooserDialog", {"enabled": False})

        verb = "double-clicked" if double else ("right-clicked" if button == "right" else "clicked")
        return self._finish_dialog_action(
            f"{verb} {label}{upload_suffix}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            dialog_event=dialog_event,
            on_dialog=on_dialog,
            dialog_prompt=dialog_prompt,
            download_timeout=download_timeout,
        )

    def download(
        self,
        ref: str | None = None,
        *,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        role: str | None = None,
        text: str | None = None,
        out_dir: Path | None = None,
        timeout: float = 15.0,
        diff: bool = False,
        full_snap: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Click a target and require a completed download in ``out_dir``."""
        res = self.click(
            ref=ref,
            selector=selector,
            xy=xy,
            role=role,
            text=text,
            wait_after=0.05,
            diff=diff,
            full_snap=full_snap,
            stats=stats,
            download_dir=out_dir,
            download_timeout=timeout,
        )
        downloads = list(res.data.get("downloads") or [])
        completed = [item for item in downloads if item.get("state") == "completed"]
        if not completed:
            raise BrowserError("no completed download was triggered by the target")
        return res

    def hover(
        self,
        ref: str | None = None,
        *,
        selector: str | None = None,
        xy: tuple[float, float] | None = None,
        role: str | None = None,
        text: str | None = None,
        wait_after: float = 0.1,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Move the real mouse pointer over a ref, selector, viewport point, or locator."""
        self.enable("Page")
        baseline, latest = self._action_snapshots(diff, full_snap)
        cx, cy, _backend_id, label = self._resolve_target_point(
            cached=latest,
            ref=ref,
            selector=selector,
            xy=xy,
            role=role,
            text=text,
        )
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
        """Return console messages, page errors, and log entries seen by the page."""
        return diagnostics.collect_console_logs(
            self.client,
            self.enable,
            self.eval_js,
            wait_ms=wait_ms,
        )

    def net_logs(
        self,
        wait_ms: int = 500,
        *,
        failed_only: bool = False,
        types: Sequence[str] | str | None = None,
        match: str | None = None,
        include_bodies: bool = False,
        body_out_dir: Path | None = None,
        max_body_chars: int = 2000,
    ) -> list[dict[str, Any]]:
        """Merge resource timings, fetch/XHR ring buffers, and live Network events."""
        try:
            return diagnostics.collect_net_logs(
                self.client,
                self.enable,
                self.eval_js,
                wait_ms=wait_ms,
                failed_only=failed_only,
                types=types,
                match=match,
                include_bodies=include_bodies,
                body_out_dir=body_out_dir,
                max_body_chars=max_body_chars,
            )
        except (ValueError, OSError) as exc:
            raise BrowserError(str(exc)) from exc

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

    def capture_storage(self, *, include_indexeddb: bool = False) -> dict[str, Any]:
        """Capture current-origin localStorage/sessionStorage and optional IndexedDB."""
        self.enable("Runtime")
        mode = "full" if include_indexeddb else "light"
        raw = self.eval_js(
            f"({snapshot.STORAGE_PROBE_JS})({json.dumps(mode)}, null)",
            await_promise=True,
            timeout=15.0,
        )
        return raw if isinstance(raw, dict) else {}

    def restore_storage(self, state: dict[str, Any]) -> dict[str, Any]:
        """Write captured localStorage/sessionStorage/IndexedDB into the current origin."""
        self.enable("Runtime")
        raw = self.eval_js(
            f"({snapshot.STORAGE_PROBE_JS})('restore', {json.dumps(state, ensure_ascii=False)})",
            await_promise=True,
            timeout=20.0,
        )
        if not isinstance(raw, dict) or not raw.get("ok"):
            error = raw.get("error") if isinstance(raw, dict) else "storage restore failed"
            raise BrowserError(f"restore storage failed: {error}")
        return raw

    @staticmethod
    def _redact_form_fields(
        fields: list[dict[str, Any]],
        redact: str = "sensitive",
    ) -> list[dict[str, Any]]:
        if redact == "off":
            return fields
        redacted: list[dict[str, Any]] = []
        for item in fields:
            copy = dict(item)
            descriptor = " ".join(
                str(copy.get(key) or "") for key in ("label", "name", "id", "type", "placeholder")
            )
            if redact == "all" or snapshot.is_sensitive_name(descriptor):
                value = copy.get("value")
                if isinstance(value, str) and value:
                    copy["value"] = "***"
                elif isinstance(value, list) and value:
                    copy["value"] = ["***"]
            redacted.append(copy)
        return redacted

    def form_fields(self, *, redact: str = "sensitive") -> list[dict[str, Any]]:
        """Return descriptors for visible form controls across open shadow roots and frames."""
        if redact not in ("sensitive", "all", "off"):
            raise BrowserError(f"invalid redact mode {redact!r}: expected sensitive, all, or off")
        self.enable("Runtime")
        raw = self.eval_js(
            f"({snapshot.FORM_PROBE_JS})('fields', null)",
            await_promise=False,
        )
        if not isinstance(raw, list):
            return []
        fields = [item for item in raw if isinstance(item, dict)]
        return self._redact_form_fields(fields, redact)

    def form_validation_errors(self, *, redact: str = "sensitive") -> list[dict[str, Any]]:
        """Return invalid form fields with their validation messages."""
        return [item for item in self.form_fields(redact=redact) if item.get("invalid")]

    def fill_form(
        self,
        values: dict[str, Any] | list[dict[str, Any]],
        *,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
        wait_after: float = 0.12,
        redact: str = "sensitive",
    ) -> ActionResult:
        """Fill multiple form fields by label/name/id/placeholder in one action."""
        pairs: list[dict[str, Any]]
        if isinstance(values, dict):
            pairs = [{"target": str(key), "value": value} for key, value in values.items()]
        elif isinstance(values, list):
            pairs = []
            for item in values:
                if not isinstance(item, dict):
                    raise BrowserError("fill_form entries must be objects with target/value")
                target = item.get("target", item.get("name", item.get("label")))
                if target is None:
                    raise BrowserError("fill_form entry requires target, name, or label")
                pairs.append({"target": str(target), "value": item.get("value")})
        else:
            raise BrowserError("fill_form requires an object of fields or a list of entries")
        if not pairs:
            raise BrowserError("fill_form requires at least one field")
        self.enable("Page")
        self.enable("Runtime")
        self._ensure_download_behavior()
        baseline, latest = self._action_snapshots(diff, full_snap)
        raw = self.eval_js(
            f"({snapshot.FORM_PROBE_JS})('fill', {json.dumps(pairs, ensure_ascii=False)})",
            await_promise=False,
        )
        if not isinstance(raw, dict) or not raw.get("ok"):
            errors = raw.get("errors") if isinstance(raw, dict) else None
            if isinstance(errors, list) and errors:
                detail = "; ".join(str(item) for item in errors)
            else:
                detail = "form fill failed"
            raise BrowserError(f"fill_form failed: {detail}")
        filled = raw.get("filled")
        filled_items = (
            [item for item in filled if isinstance(item, dict)] if isinstance(filled, list) else []
        )
        if redact != "off":
            redacted_items: list[dict[str, Any]] = []
            for item in filled_items:
                copy = dict(item)
                descriptor = " ".join(
                    str(copy.get(key) or "") for key in ("target", "label", "type")
                )
                if redact == "all" or snapshot.is_sensitive_name(descriptor):
                    for key in ("before", "after"):
                        value = copy.get(key)
                        if isinstance(value, str) and value:
                            copy[key] = "***"
                        elif isinstance(value, list) and value:
                            copy[key] = ["***"]
                redacted_items.append(copy)
            filled_items = redacted_items
        res = self._after_action(
            f"filled {len(filled_items)} form field(s)",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
            wait_after=wait_after,
            stats=stats,
            redact=redact,
        )
        res.data["filled"] = filled_items
        invalid = self.form_validation_errors(redact=redact)
        if invalid:
            labels = ", ".join(
                f"{item.get('label') or item.get('name') or '?'}: "
                f"{item.get('validation_message') or 'invalid'}"
                for item in invalid[:5]
            )
            res.notices.append(f"! form-invalid: {len(invalid)} field(s): {labels}")
            res.data["invalid_fields"] = invalid
        return res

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
        role: str | None = None,
        text: str | None = None,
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
        self._ensure_download_behavior()
        self._last_dialog = None
        baseline, latest = self._action_snapshots(diff, full_snap)

        has_target = (
            ref is not None
            or selector is not None
            or xy is not None
            or role is not None
            or text is not None
        )
        dialog_event: dict[str, Any] | None = None
        if has_target:
            cx, cy, backend_id, label = self._resolve_target_point(
                cached=latest,
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=text,
            )
            if backend_id is not None:
                hit_pt = self._validate_hit_target(backend_id)
                if hit_pt is not None:
                    cx, cy = hit_pt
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
        self._ensure_download_behavior()
        self._clear_preexisting_dialog()
        self._last_dialog = None
        baseline, latest = self._action_snapshots(diff, full_snap)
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
        role: str | None = None,
        text: str | None = None,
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
        baseline, latest = self._action_snapshots(diff)
        _, _, backend_id, desc = self._resolve_target_point(
            cached=latest,
            ref=ref,
            selector=selector,
            role=role,
            text=text,
        )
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

    def _dispatch_touch_swipe(
        self,
        sx: float,
        sy: float,
        tx: float,
        ty: float,
        *,
        steps: int,
        duration_ms: int,
    ) -> None:
        """Dispatch a touchStart/move/end sequence from one point to another."""
        interval = duration_ms / 1000.0 / steps
        point: dict[str, Any] = {
            "x": sx,
            "y": sy,
            "id": 1,
            "radiusX": 1,
            "radiusY": 1,
            "force": 1,
        }
        self.client.send(
            "Input.dispatchTouchEvent",
            {"type": "touchStart", "touchPoints": [dict(point)]},
        )
        for index in range(1, steps + 1):
            ratio = index / steps
            point["x"] = sx + (tx - sx) * ratio
            point["y"] = sy + (ty - sy) * ratio
            if interval > 0:
                time.sleep(interval)
            self.client.send(
                "Input.dispatchTouchEvent",
                {"type": "touchMove", "touchPoints": [dict(point)]},
            )
        self.client.send(
            "Input.dispatchTouchEvent",
            {"type": "touchEnd", "touchPoints": []},
        )

    def drag(
        self,
        ref: str | None = None,
        to_ref: str | None = None,
        *,
        selector: str | None = None,
        to_selector: str | None = None,
        xy: tuple[float, float] | None = None,
        to_xy: tuple[float, float] | None = None,
        role: str | None = None,
        text: str | None = None,
        touch: bool = False,
        button: str = "left",
        steps: int = 10,
        duration_ms: int = 250,
        wait_after: float = 0.15,
        diff: bool = True,
        full_snap: bool = False,
        stats: bool = False,
    ) -> ActionResult:
        """Drag from one element or point to another with mouse or touch events."""
        if button not in _BUTTON_MASKS:
            raise BrowserError(f"invalid mouse button {button!r}: expected left, right, or middle")
        if steps < 1:
            raise BrowserError("drag steps must be at least 1")
        if duration_ms < 0:
            raise BrowserError("drag duration-ms must be non-negative")
        if to_ref is None and to_selector is None and to_xy is None:
            raise BrowserError("drag requires a destination (to_ref, to_selector, or to_xy)")
        self.enable("Page")
        baseline, latest = self._action_snapshots(diff, full_snap)
        if latest is None and ref is not None and to_ref is not None:
            # Resolve both endpoints against the same ref map, even with --no-diff.
            latest = self._load_latest_snapshot()
        sx, sy, backend_id, label = self._resolve_target_point(
            cached=latest,
            ref=ref,
            selector=selector,
            xy=xy,
            role=role,
            text=text,
        )
        tx, ty, _to_backend, to_label = self._resolve_target_point(
            cached=latest,
            ref=to_ref,
            selector=to_selector,
            xy=to_xy,
        )
        if backend_id is not None:
            hit_pt = self._validate_hit_target(backend_id)
            if hit_pt is not None:
                sx, sy = hit_pt

        if touch:
            self._dispatch_touch_swipe(
                sx,
                sy,
                tx,
                ty,
                steps=steps,
                duration_ms=duration_ms,
            )
        else:
            interval = duration_ms / 1000.0 / steps
            mask = _BUTTON_MASKS[button]
            self.client.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": sx, "y": sy, "button": "none", "buttons": 0},
            )
            self.client.send(
                "Input.dispatchMouseEvent",
                {
                    "type": "mousePressed",
                    "x": sx,
                    "y": sy,
                    "button": button,
                    "buttons": mask,
                    "clickCount": 1,
                },
            )
            for index in range(1, steps + 1):
                ratio = index / steps
                px = sx + (tx - sx) * ratio
                py = sy + (ty - sy) * ratio
                if interval > 0:
                    time.sleep(interval)
                self.client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": px,
                        "y": py,
                        "button": button,
                        "buttons": mask,
                    },
                )
            self.client.send(
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseReleased",
                    "x": tx,
                    "y": ty,
                    "button": button,
                    "buttons": 0,
                    "clickCount": 1,
                },
            )
        suffix = " (touch)" if touch else ""
        return self._after_action(
            f"dragged {label} to {to_label}{suffix}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            full_snap=full_snap,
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
        text: str | None = None,
        xy: tuple[float, float] | None = None,
        touch: bool = False,
        diff: bool = False,
        stats: bool = False,
        until_end: bool = False,
        max_steps: int = 20,
        load_more: str | None = None,
    ) -> ActionResult:
        """Scroll the viewport via mouse wheel, touch gesture, or scroll into view."""
        self.enable("Page")
        baseline, latest = self._action_snapshots(diff)
        if until_end and load_more is not None:
            raise BrowserError("scroll --until-end cannot be combined with --load-more")
        if (until_end or load_more is not None) and text is not None:
            raise BrowserError("scroll --until-end/--load-more cannot be combined with --text")
        if max_steps < 1:
            raise BrowserError("scroll max-steps must be at least 1")
        if touch and direction.lower() == "into-view":
            raise BrowserError("scroll --touch cannot be used with direction 'into-view'")
        if load_more is not None:
            clicked = 0
            attempts = min(int(max_steps), 100)
            for _ in range(attempts):
                try:
                    cx, cy, _, _ = self._resolve_target_point(text=load_more)
                except BrowserError:
                    break
                self.client.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
                )
                self.client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mousePressed",
                        "x": cx,
                        "y": cy,
                        "button": "left",
                        "buttons": 1,
                        "clickCount": 1,
                    },
                )
                self.client.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseReleased",
                        "x": cx,
                        "y": cy,
                        "button": "left",
                        "buttons": 0,
                        "clickCount": 1,
                    },
                )
                clicked += 1
                self._pause_or_poll(0.35)
            if clicked == 0:
                raise BrowserError(
                    f"no visible load-more element found containing text: {load_more!r}"
                )
            return self._after_action(
                f"clicked load-more {load_more!r} {clicked} time(s)",
                baseline=baseline,
                latest=latest,
                diff=diff,
                stats=stats,
            )
        if text is not None:
            if touch:
                raise BrowserError("scroll --touch cannot be combined with --text")
            if ref is not None or selector is not None or xy is not None:
                raise BrowserError("scroll --text cannot be combined with ref, selector, or xy")
            if direction.lower() != "into-view":
                raise BrowserError("scroll --text is only supported with direction 'into-view'")
            self.enable("Runtime")
            outcome = self.eval_js(
                f"({snapshot.SCROLL_TEXT_JS})({json.dumps(text)})",
                await_promise=False,
            )
            if not isinstance(outcome, dict) or not outcome.get("ok"):
                raise BrowserError(f"no visible element found containing text: {text!r}")
            return self._after_action(
                f"scrolled text {text!r} into view",
                baseline=baseline,
                latest=latest,
                diff=diff,
                stats=stats,
            )
        if (ref or selector) and direction == "into-view":
            _, _, backend_id, label = self._resolve_target_point(
                cached=latest, ref=ref, selector=selector
            )
            if backend_id is not None:
                self._scroll_backend_node_to_center(backend_id)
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
            px, py, _, _ = self._resolve_target_point(
                cached=latest, ref=ref, selector=selector, xy=xy
            )
        else:
            dims = self.eval_js(
                "({w: window.innerWidth || 800, h: window.innerHeight || 600})",
                await_promise=False,
            )
            px = float(dims["w"]) / 2.0 if isinstance(dims, dict) else 400.0
            py = float(dims["h"]) / 2.0 if isinstance(dims, dict) else 300.0

        def _scroll_step() -> None:
            if touch:
                # Swipe the finger opposite the scroll direction to move page content.
                self._dispatch_touch_swipe(
                    px,
                    py,
                    px - dx,
                    py - dy,
                    steps=10,
                    duration_ms=250,
                )
            else:
                self.client.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseWheel", "x": px, "y": py, "deltaX": dx, "deltaY": dy},
                )

        suffix = " (touch)" if touch else ""
        if until_end:
            steps = min(int(max_steps), 100)
            metric_js = (
                "(() => {"
                "  let node = document.elementFromPoint("
                f"{px}, {py});"
                "  while (node && node !== document.body && node !== document.documentElement) {"
                "    if (node.scrollHeight > node.clientHeight + 2 || "
                "node.scrollWidth > node.clientWidth + 2) {"
                "      return [node.scrollTop, node.scrollLeft, node.scrollHeight, "
                "node.scrollWidth].join(':');"
                "    }"
                "    node = node.parentElement;"
                "  }"
                "  const d = document.documentElement;"
                "  return d ? [window.scrollY, window.scrollX, d.scrollHeight, "
                "d.scrollWidth].join(':') : '';"
                "})()"
            )
            last_metrics: str | None = None
            stagnant = 0
            performed = 0
            for _ in range(steps):
                try:
                    metrics = str(self.eval_js(metric_js, await_promise=False) or "")
                except (cdp.CDPError, BrowserError):
                    metrics = ""
                if last_metrics is not None and metrics == last_metrics:
                    stagnant += 1
                    if stagnant >= 2:
                        break
                else:
                    stagnant = 0
                _scroll_step()
                performed += 1
                self._pause_or_poll(0.3)
                last_metrics = metrics
            return self._after_action(
                f"scrolled to end after {performed} step(s){suffix}",
                baseline=baseline,
                latest=latest,
                diff=diff,
                stats=stats,
            )
        _scroll_step()
        return self._after_action(
            f"scrolled {dir_lower} {amount}px{suffix}",
            baseline=baseline,
            latest=latest,
            diff=diff,
            stats=stats,
        )

    def expect(
        self,
        *,
        text: str | None = None,
        selector: str | None = None,
        count: int | None = None,
        visible: bool | None = None,
        gone: bool = False,
        value: str | None = None,
        url: str | None = None,
        title: str | None = None,
        js: str | None = None,
        console_errors: bool | None = None,
        net_failed: bool | None = None,
        timeout: float = 0.0,
    ) -> str:
        """Assert one or more page conditions, optionally polling until ``timeout``."""
        if count is not None and selector is None:
            raise BrowserError("expect count requires selector")
        if visible is not None and selector is None:
            raise BrowserError("expect visible requires selector")
        if value is not None and selector is None:
            raise BrowserError("expect value requires selector")
        if (
            text is None
            and selector is None
            and url is None
            and title is None
            and js is None
            and console_errors is None
            and net_failed is None
        ):
            raise BrowserError("expect requires at least one condition")
        try:
            url_re = re.compile(url) if url is not None else None
        except re.error as exc:
            raise BrowserError(f"invalid expect url regex {url!r}: {exc}") from exc

        deadline = time.monotonic() + max(0.0, timeout)
        entries: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        while True:
            failures: list[str] = []
            if text is not None:
                found = bool(
                    self.eval_js(
                        "((t) => {"
                        "  function hasText(doc, d) {"
                        "    if (!doc || d > 4) return false;"
                        "    if (doc.body && (doc.body.innerText || '').includes(t)) return true;"
                        "    for (const f of doc.querySelectorAll('iframe, frame')) {"
                        "      try { if (hasText(f.contentDocument, d + 1)) return true; } "
                        "catch (_) {}"
                        "    }"
                        "    return false;"
                        "  }"
                        f"  return hasText(document, 0); }})({json.dumps(text)})",
                        await_promise=False,
                    )
                )
                if found == gone:
                    failures.append(f"text {text!r} was {'present' if gone else 'not found'}")
            if selector is not None:
                infos = self.eval_js(
                    _shadow_query_all_js(
                        selector,
                        "return els.map((el) => {"
                        "  const r = el.getBoundingClientRect();"
                        "  const st = getComputedStyle(el);"
                        "  const vis = r.width > 0 && r.height > 0 && st.display !== 'none' "
                        "    && st.visibility !== 'hidden';"
                        "  let val = '';"
                        "  try {"
                        "    val = el.value !== undefined ? String(el.value) : "
                        "      (el.getAttribute('value') || el.textContent || '');"
                        "  } catch (_) {}"
                        "  return {visible: vis, value: val};"
                        "});",
                    ),
                    await_promise=False,
                )
                items = (
                    [item for item in infos if isinstance(item, dict)]
                    if isinstance(infos, list)
                    else []
                )
                total = len(items)
                visible_count = sum(1 for item in items if item.get("visible"))
                if gone:
                    if total != 0:
                        failures.append(f"selector {selector!r} still matched {total} element(s)")
                elif count is not None:
                    if total != count:
                        failures.append(
                            f"selector {selector!r} matched {total} element(s), expected {count}"
                        )
                elif total == 0:
                    failures.append(f"selector {selector!r} matched no elements")
                if not gone and visible is not None:
                    if visible and visible_count == 0:
                        failures.append(f"selector {selector!r} is not visible")
                    if not visible and visible_count > 0 and total > 0:
                        failures.append(f"selector {selector!r} is visible")
                if value is not None and not gone:
                    actual_values = [str(item.get("value", "")) for item in items]
                    if value not in actual_values:
                        failures.append(
                            f"selector {selector!r} has value(s) {actual_values!r}, "
                            f"expected {value!r}"
                        )
            if url_re is not None:
                current_url, _ = self.page_info()
                if not url_re.search(current_url):
                    failures.append(f"url {current_url!r} does not match {url!r}")
            if title is not None:
                _, current_title = self.page_info()
                if title not in current_title:
                    failures.append(f"title {current_title!r} does not contain {title!r}")
            if js is not None:
                result = bool(self.eval_js(f"Boolean({js})", await_promise=True))
                if not result:
                    failures.append(f"js predicate {js!r} was false")
            if console_errors is not None:
                # Log.enable can deliver an error only once, even across multiple polls.
                if not errors:
                    entries = self.console_logs(wait_ms=0)
                    errors = [entry for entry in entries if entry.get("level") == "error"]
                if console_errors and not errors:
                    failures.append("expected at least one console error")
                elif not console_errors and errors:
                    first = str(errors[0].get("text") or errors[0])
                    failures.append(f"found {len(errors)} console error(s), first: {first[:200]}")
            if net_failed is not None:
                failed = self.net_logs(wait_ms=0, failed_only=True)
                if net_failed and not failed:
                    failures.append("expected at least one failed network request")
                elif not net_failed and failed:
                    urls = ", ".join(str(item.get("url") or "") for item in failed[:3])
                    failures.append(f"found {len(failed)} failed network request(s): {urls}")
            if not failures:
                labels: list[str] = []
                if text is not None:
                    labels.append(f"text {text!r}")
                if selector is not None:
                    labels.append(f"selector {selector!r}")
                if url is not None:
                    labels.append(f"url /{url}/")
                if title is not None:
                    labels.append(f"title {title!r}")
                if js is not None:
                    labels.append(f"js {js!r}")
                if console_errors is not None:
                    labels.append(f"console_errors={console_errors}")
                if net_failed is not None:
                    labels.append(f"net_failed={net_failed}")
                return f"expect ok: {'; '.join(labels)}"
            if (console_errors is False and errors) or time.monotonic() >= deadline:
                raise ExpectError(failures, entries)
            time.sleep(0.12)

    def wait(
        self,
        *,
        text: str | None = None,
        selector: str | None = None,
        url: str | None = None,
        js: str | None = None,
        ms: int | None = None,
        network_idle: bool = False,
        gone: bool = False,
        timeout: float = 15.0,
        stable: bool = False,
        stable_ms: int = 500,
    ) -> ActionResult:
        """Wait for text, selector, URL, JS, network idle, stable DOM, or delay."""
        has_predicate = any(item is not None for item in (text, selector, url, js)) or stable
        if ms is not None and not has_predicate and not network_idle:
            self._pause_or_poll(ms / 1000.0)
            return ActionResult(summary=f"waited {ms}ms")

        if not has_predicate and not network_idle:
            raise BrowserError(
                "wait requires --text, --selector, --url, --js, --network-idle, --stable, or --ms"
            )
        if gone and network_idle and not has_predicate:
            raise BrowserError("--gone cannot be used with --network-idle alone")

        try:
            url_re = re.compile(url) if url is not None else None
        except re.error as exc:
            raise BrowserError(f"invalid --url regex {url!r}: {exc}") from exc

        inflight: set[str] = set()
        last_net_change = time.monotonic()

        def _track_net(ev: dict[str, Any]) -> None:
            nonlocal last_net_change
            method = ev.get("method")
            req_id = str(_as_dict(ev.get("params")).get("requestId") or "")
            if not req_id:
                return
            if method == "Network.requestWillBeSent":
                inflight.add(req_id)
                last_net_change = time.monotonic()
            elif method in ("Network.loadingFinished", "Network.loadingFailed"):
                inflight.discard(req_id)
                last_net_change = time.monotonic()

        if network_idle:
            self.enable("Network")
            self.enable("Runtime")
            self.client.on("*", _track_net)

        deadline = time.monotonic() + max(0.1, timeout)
        last_dom_sig: str | None = None
        dom_stable_since: float | None = None
        try:
            while True:
                t_loop = time.monotonic()
                if network_idle:
                    self.client.poll_events(timeout=min(0.1, max(0.01, deadline - t_loop)))
                matched = True
                if stable:
                    try:
                        dom_sig = str(
                            self.eval_js(
                                "(() => {"
                                "  const b = document.body;"
                                "  const d = document.documentElement;"
                                "  return [document.querySelectorAll('*').length,"
                                "    b ? (b.innerText || '').length : 0,"
                                "    b ? (b.innerHTML || '').length : 0,"
                                "    d ? d.scrollHeight : 0,"
                                "    d ? d.scrollWidth : 0].join(':');"
                                "})()",
                                await_promise=False,
                            )
                            or ""
                        )
                    except (cdp.CDPError, BrowserError):
                        dom_sig = ""
                    now = time.monotonic()
                    if dom_sig != last_dom_sig:
                        last_dom_sig = dom_sig
                        dom_stable_since = now
                        matched = False
                    elif dom_stable_since is None or (
                        now - dom_stable_since < max(0, stable_ms) / 1000.0
                    ):
                        matched = False
                if text is not None:
                    found_text = bool(
                        self.eval_js(
                            "((t) => {"
                            "  function hasText(doc, d) {"
                            "    if (!doc || d > 4) return false;"
                            "    if (doc.body && (doc.body.innerText || '').includes(t))"
                            "      return true;"
                            "    for (const f of doc.querySelectorAll('iframe, frame')) {"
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

                if network_idle:
                    try:
                        raw_inflight = self.eval_js(
                            "Number(window.__chrome_cdp_inflight || 0)",
                            await_promise=False,
                        )
                    except (cdp.CDPError, BrowserError):
                        raw_inflight = 0
                    page_inflight = (
                        int(raw_inflight) if isinstance(raw_inflight, (int, float)) else 0
                    )
                    if inflight or page_inflight > 0:
                        last_net_change = time.monotonic()
                    net_ready = (
                        not inflight
                        and page_inflight <= 0
                        and (time.monotonic() - last_net_change) >= _NETWORK_IDLE_WINDOW
                    )
                    matched = matched and net_ready

                if matched:
                    if (
                        stable
                        and not any(item is not None for item in (text, selector, url, js, ms))
                        and not network_idle
                    ):
                        summary = f"dom stable for {max(0, stable_ms)}ms"
                    elif network_idle and not has_predicate:
                        summary = "network idle"
                    else:
                        summary = "wait condition satisfied"
                    return ActionResult(summary=summary)
                if time.monotonic() >= deadline:
                    raise BrowserError(f"wait timed out after {timeout:.1f}s")
                if network_idle:
                    if (time.monotonic() - t_loop) < 0.02:
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
                else:
                    self._pause_or_poll(0.12)
        finally:
            if network_idle:
                _remove_event_listener(self.client, "*", _track_net)

    def text(self, *, selector: str | None = None, markdown: bool = False) -> str:
        """Extract clean visible text or lightweight structured Markdown."""
        self._clear_preexisting_dialog()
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
            "    for (const f of doc.querySelectorAll('iframe, frame')) {"
            "      try { if (f.contentDocument) collect(f.contentDocument, d + 1); } catch (_) {}"
            "    }"
            "  }"
            "  collect(document, 0);"
            "  return chunks.join('\\n\\n');"
            "})()",
            await_promise=False,
        )
        return str(out or "")

    def _clip_for_backend_node(self, backend_id: int) -> dict[str, float]:
        self.enable("DOM")
        resolved = self.client.send("DOM.resolveNode", {"backendNodeId": backend_id})
        object_id = _as_dict(resolved.get("object")).get("objectId")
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
                        "  return {x: r.left + window.scrollX, y: r.top + window.scrollY,"
                        "    width: Math.max(1, r.width), height: Math.max(1, r.height),"
                        "    scale: 1};"
                        "}"
                    ),
                    "returnByValue": True,
                },
            )
        finally:
            self._release_object(object_id)
        clip = _as_dict(call.get("result")).get("value")
        if not isinstance(clip, dict):
            raise BrowserError("target element has no bounding box")
        return {
            "x": float(clip.get("x", 0.0)),
            "y": float(clip.get("y", 0.0)),
            "width": float(clip.get("width", 1.0)),
            "height": float(clip.get("height", 1.0)),
            "scale": float(clip.get("scale", 1.0)),
        }

    def shot(
        self,
        path: Path | None = None,
        *,
        full_page: bool = False,
        fmt: str | None = None,
        quality: int | None = None,
        som: bool = False,
        max_marks: int = 120,
        selector: str | None = None,
        ref: str | None = None,
    ) -> ShotResult:
        """Capture a screenshot, optionally annotated with Set-of-Marks (SoM) overlays."""
        if ref and selector:
            raise BrowserError("shot cannot combine --ref with --selector")
        if full_page and (ref or selector):
            raise BrowserError("shot --full-page cannot be combined with --ref or --selector")
        fmt_lower = infer_shot_format(fmt, path)
        if quality is not None and (
            isinstance(quality, bool) or not isinstance(quality, int) or not 0 <= quality <= 100
        ):
            raise BrowserError(
                f"screenshot quality must be an integer between 0 and 100 (got {quality!r})"
            )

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
                params["quality"] = int(quality)
            if ref:
                backend_id, _ = self._resolve_backend_node_id(ref=ref)
                params["clip"] = self._clip_for_backend_node(backend_id)
                params["captureBeyondViewport"] = True
            elif selector:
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
