"""Console and network diagnostic collection helpers over CDP and page ring buffers."""

from __future__ import annotations

import base64
import contextlib
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import cdp

# Console levels reported by the Log domain that differ from Runtime.consoleAPICalled.
CONSOLE_LEVEL_ALIASES = {"warning": "warn", "verbose": "debug"}

# Map PerformanceResourceTiming initiatorType names onto CDP resource types.
NET_TYPE_ALIASES = {"xmlhttprequest": "xhr", "img": "image"}
# Initiator names such as "link" and "css" need not equal the CDP resource type.
_DISTINCT_NET_TYPES = {"fetch", "xhr", "document", "preflight"}
# Allow for the delay between the page calling fetch/send and Chrome starting the request.
_MAX_START_SKEW_MS = 50

NET_LOG_JS = r"""((includeBodies) => ({
  href: String(location.href || ''),
  navigations: (performance.getEntriesByType
    ? performance.getEntriesByType('navigation') : []).map((entry) => ({
      name: entry.name,
      type: 'document',
      start: performance.timeOrigin + entry.startTime,
      duration: entry.duration,
      status: typeof entry.responseStatus === 'number' ? entry.responseStatus : null,
    })),
  resources: (performance.getEntriesByType
    ? performance.getEntriesByType('resource') : []).map((entry) => ({
      name: entry.name,
      type: entry.initiatorType,
      start: performance.timeOrigin + entry.startTime,
      duration: entry.duration,
      transferSize: entry.transferSize,
      status: typeof entry.responseStatus === 'number' ? entry.responseStatus : null,
    })),
  requests: !Array.isArray(window.__chrome_cdp_net) ? [] : includeBodies
    ? window.__chrome_cdp_net : window.__chrome_cdp_net.map(entry => ({...entry, body: undefined})),
}))"""

CONSOLE_LOG_JS = "window.__chrome_cdp_console || []"


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def console_level(value: Any) -> str:
    level = str(value or "log").strip().lower()
    return CONSOLE_LEVEL_ALIASES.get(level, level)


def console_timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp <= 0:
            return int(time.time() * 1000)
        # Runtime timestamps are seconds; Log entries and ring buffers use milliseconds.
        return int(stamp * 1000) if stamp < 1_000_000_000_000 else int(stamp)
    return int(time.time() * 1000)


def format_remote_arg(arg: Any) -> str:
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


def console_entry(
    level: Any,
    text: Any,
    source: Any,
    line: Any,
    timestamp: Any,
) -> dict[str, Any]:
    return {
        "level": console_level(level),
        "text": str(text or ""),
        "source": str(source or ""),
        "line": line if isinstance(line, int) and line > 0 else None,
        "timestamp": console_timestamp(timestamp),
    }


def remove_event_listener(client: Any, method: str, callback: Any) -> None:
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


def collect_console_logs(
    client: Any,
    enable_fn: Callable[[str], None],
    eval_fn: Callable[..., Any],
    *,
    wait_ms: int = 500,
) -> list[dict[str, Any]]:
    """Collect and merge live CDP console/exception/log events with page ring-buffer logs."""
    entries: list[dict[str, Any]] = []

    def _on_console(event: dict[str, Any]) -> None:
        params = as_dict(event.get("params"))
        args = params.get("args")
        text = " ".join(format_remote_arg(arg) for arg in args) if isinstance(args, list) else ""
        source = ""
        line: int | None = None
        frames = as_dict(params.get("stackTrace")).get("callFrames")
        if isinstance(frames, list) and frames and isinstance(frames[0], dict):
            frame = frames[0]
            source = str(frame.get("url") or "")
            raw_line = frame.get("lineNumber")
            if isinstance(raw_line, int):
                line = raw_line + 1
        entries.append(
            console_entry(params.get("type"), text, source, line, params.get("timestamp"))
        )

    def _on_exception(event: dict[str, Any]) -> None:
        params = as_dict(event.get("params"))
        details = as_dict(params.get("exceptionDetails"))
        exception = as_dict(details.get("exception"))
        text = str(exception.get("description") or details.get("text") or "JavaScript exception")
        raw_line = details.get("lineNumber")
        entries.append(
            console_entry(
                "error",
                text,
                details.get("url"),
                raw_line + 1 if isinstance(raw_line, int) else None,
                params.get("timestamp"),
            )
        )

    def _on_log(event: dict[str, Any]) -> None:
        entry = as_dict(as_dict(event.get("params")).get("entry"))
        raw_line = entry.get("lineNumber")
        entries.append(
            console_entry(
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
        client.on(method, callback)
    ring: Any = []
    try:
        enable_fn("Runtime")
        enable_fn("Log")
        client.poll_events(timeout=max(0.0, wait_ms / 1000.0))
        ring = eval_fn(CONSOLE_LOG_JS, await_promise=False, timeout=5.0)
    finally:
        for method, callback in listeners:
            remove_event_listener(client, method, callback)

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
            entry = console_entry(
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


def canonical_net_type(value: Any) -> str:
    """Normalize a resource/network type name for case-insensitive filtering."""
    raw = str(value or "").strip().lower()
    return NET_TYPE_ALIASES.get(raw, raw)


def normalize_net_types(raw: Sequence[str] | str | None) -> set[str]:
    """Parse comma-separated or repeated resource type filters."""
    if raw is None:
        return set()
    items = [raw] if isinstance(raw, str) else list(raw)
    result: set[str] = set()
    for item in items:
        for token in str(item).split(","):
            normalized = canonical_net_type(token)
            if normalized:
                result.add(normalized)
    return result


_BODY_EXTENSIONS = {
    "application/json": ".json",
    "text/html": ".html",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "application/javascript": ".js",
    "text/javascript": ".js",
}


def _safe_body_filename(index: int, url: str, content_type: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    name = Path(parsed.path).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "body"
    if "." not in name:
        mime = content_type.split(";", 1)[0].strip().lower()
        ext = _BODY_EXTENSIONS.get(mime, ".txt")
        name += ext
    return f"{index:03d}-{name[:120]}"


def collect_net_logs(
    client: Any,
    enable_fn: Callable[[str], None],
    eval_fn: Callable[..., Any],
    *,
    wait_ms: int = 500,
    failed_only: bool = False,
    types: Sequence[str] | str | None = None,
    match: str | None = None,
    include_bodies: bool = False,
    body_out_dir: Path | None = None,
    max_body_chars: int = 2000,
) -> list[dict[str, Any]]:
    """Merge resource timings, fetch/XHR ring buffers, and live Network events."""
    allowed_types = normalize_net_types(types)
    try:
        match_re = re.compile(match) if match is not None else None
    except re.error as exc:
        raise ValueError(f"invalid --match regex {match!r}: {exc}") from exc
    live: dict[str, dict[str, Any]] = {}

    def _slot(params: dict[str, Any]) -> dict[str, Any]:
        request_id = str(params.get("requestId") or "")
        return live.setdefault(request_id, {})

    def _on_request(event: dict[str, Any]) -> None:
        params = as_dict(event.get("params"))
        request = as_dict(params.get("request"))
        slot = _slot(params)
        slot["method"] = str(request.get("method") or "")
        slot["url"] = str(request.get("url") or "")
        slot["type"] = str(params.get("type") or "")
        if isinstance(params.get("wallTime"), (int, float)):
            slot["start"] = params["wallTime"] * 1000

    def _on_response(event: dict[str, Any]) -> None:
        params = as_dict(event.get("params"))
        response = as_dict(params.get("response"))
        slot = _slot(params)
        status = response.get("status")
        if isinstance(status, int):
            slot["status"] = status
        slot["url"] = str(response.get("url") or slot.get("url") or "")
        slot["type"] = str(params.get("type") or slot.get("type") or "")
        slot["mimeType"] = str(response.get("mimeType") or "")

    def _on_failed(event: dict[str, Any]) -> None:
        params = as_dict(event.get("params"))
        slot = _slot(params)
        slot["failed"] = True
        slot["error"] = str(params.get("errorText") or "")

    def _on_finished(event: dict[str, Any]) -> None:
        _slot(as_dict(event.get("params")))["finished"] = True

    listeners: list[tuple[str, Any]] = [
        ("Network.requestWillBeSent", _on_request),
        ("Network.responseReceived", _on_response),
        ("Network.loadingFailed", _on_failed),
        ("Network.loadingFinished", _on_finished),
    ]
    for method, callback in listeners:
        client.on(method, callback)
    data: Any = {}
    try:
        enable_fn("Network")
        enable_fn("Runtime")
        client.poll_events(timeout=max(0.0, wait_ms / 1000.0))
        data = eval_fn(
            f"{NET_LOG_JS}({json.dumps(include_bodies)})", await_promise=False, timeout=5.0
        )
    finally:
        for method, callback in listeners:
            remove_event_listener(client, method, callback)

    results: list[dict[str, Any]] = []
    available: dict[str, list[dict[str, Any]]] = {}

    def _index_previous_sources() -> None:
        # Each source may contribute at most once to a request, even for identical retries.
        available.clear()
        for row in results:
            available.setdefault(row["url"], []).append(row)

    def _entry(url: str, raw: dict[str, Any]) -> dict[str, Any]:
        # Resource timings are in start order, hooks fire in completion order, and CDP
        # can see only the tail. Match the closest compatible start on the same clock.
        status = raw.get("status")
        failed = bool(raw.get("failed")) or (isinstance(status, int) and status >= 400)
        # A live request still awaiting headers cannot be an earlier completed attempt.
        pool = available.get(url, []) if status is not None or failed else []
        start = raw.get("start")
        kind = canonical_net_type(raw.get("type"))
        best = None
        distance = float("inf")
        for i, row in enumerate(pool):
            if row["method"] and raw.get("method") and row["method"] != raw["method"]:
                continue
            if row["status"] is not None and row["failed"] != failed:
                continue
            if row["status"] and status and row["status"] != status:
                continue
            other_kind = canonical_net_type(row["type"])
            if (
                kind
                and other_kind
                and kind != other_kind
                and (kind in _DISTINCT_NET_TYPES or other_kind in _DISTINCT_NET_TYPES)
            ):
                continue
            other = row["_sort"][0]
            if isinstance(start, (int, float)) and other is not None:
                delta = abs(start - other)
                if delta > _MAX_START_SKEW_MS:
                    continue
            else:
                delta = _MAX_START_SKEW_MS  # Fall back to occurrence order without timestamps.
            if delta < distance:
                best, distance = i, delta
                if delta < 1 or start is None:
                    break
        if best is not None:
            row = pool.pop(best)
        else:
            row = dict(method=None, status=None, duration_ms=None, type=None, failed=False, url=url)
            row["_sort"] = (None, 0)
            results.append(row)
        if isinstance(start, (int, float)):
            # Hooks record dispatch order before requests can finish out of order in one tick.
            order = raw.get("order")
            row["_sort"] = (start, order if isinstance(order, int) else 0)
        if isinstance(status, int) and status > 0:
            row["status"] = status
        row["failed"] = failed
        return row

    payload = as_dict(data)
    base_url = str(payload.get("href") or "")

    def _normalize_url(raw: Any) -> str:
        url = str(raw or "")
        if base_url and url:
            url = urllib.parse.urljoin(base_url, url)
        if match_re is not None and not match_re.search(url):
            return ""
        return url

    def _set_duration(entry: dict[str, Any], raw: Any) -> None:
        if isinstance(raw, (int, float)):
            entry["duration_ms"] = round(float(raw), 1)

    for source in ("navigations", "resources"):
        resources = payload.get(source)
        if not isinstance(resources, list):
            continue
        for raw in resources:
            if not isinstance(raw, dict):
                continue
            url = _normalize_url(raw.get("name"))
            if not url:
                continue
            entry = _entry(url, raw)
            entry["type"] = (
                "document" if source == "navigations" else str(raw.get("type") or "resource")
            )
            _set_duration(entry, raw.get("duration"))

    buffered = payload.get("requests")
    if isinstance(buffered, list) and buffered:
        _index_previous_sources()
        for raw in buffered:
            if not isinstance(raw, dict):
                continue
            url = _normalize_url(raw.get("url"))
            if not url:
                continue
            entry = _entry(url, raw)
            method = str(raw.get("method") or "")
            if method:
                entry["method"] = method
            if raw.get("status") == 0 and entry["status"] is None:
                entry["status"] = 0
            entry["type"] = str(raw.get("type") or entry["type"] or "resource")
            if raw.get("content_type"):
                entry["content_type"] = str(raw.get("content_type"))
            _set_duration(entry, raw.get("duration"))
            if include_bodies and isinstance(raw.get("body"), str):
                entry["_body"] = {
                    "body": raw["body"],
                    "content_type": str(raw.get("content_type") or ""),
                    "truncated": bool(raw.get("body_truncated")),
                    "body_chars": int(raw.get("body_length") or len(raw["body"])),
                }

    if live:
        # CDP sees the tail of the history. Pair newest first, using dispatch order
        # when the page clock cannot reliably distinguish sub-millisecond starts.
        _index_previous_sources()
        for pool in available.values():
            pool.sort(key=lambda row: (row["_sort"][0] is not None, row["_sort"]), reverse=True)
    for request_id, raw in sorted(
        live.items(), key=lambda pair: pair[1].get("start", 0), reverse=True
    ):
        url = _normalize_url(raw.get("url"))
        if not url:
            continue
        entry = _entry(url, raw)
        method = str(raw.get("method") or "")
        if method:
            entry["method"] = method
        kind = str(raw.get("type") or "")
        if kind:
            entry["type"] = kind.lower()
        if include_bodies:
            entry["_request_id"] = request_id

    results.sort(key=lambda row: (row["_sort"][0] is None, row["_sort"]))
    for entry in results:
        del entry["_sort"]
    if failed_only:
        results = [entry for entry in results if entry["failed"]]
    if allowed_types:
        results = [
            entry for entry in results if canonical_net_type(entry.get("type")) in allowed_types
        ]
    if include_bodies and results:
        for entry in results:
            request_id = entry.pop("_request_id", None)
            if request_id is None:
                continue
            raw = live[request_id]
            status = raw.get("status")
            if (
                raw.get("failed")
                or not raw.get("finished")
                or not isinstance(status, int)
                or status < 200
                or status in (204, 304)
            ):
                continue
            try:
                body_raw = client.send(
                    "Network.getResponseBody",
                    {"requestId": request_id},
                    timeout=2.0,
                )
            except (cdp.CDPError, OSError, TimeoutError):
                continue
            body_value = body_raw.get("body")
            if not isinstance(body_value, str):
                continue
            if body_raw.get("base64Encoded"):
                try:
                    body_value = base64.b64decode(body_value).decode("utf-8", errors="replace")
                except (ValueError, TypeError):
                    continue
            entry["_body"] = {
                "body": body_value,
                "content_type": str(raw.get("mimeType") or ""),
                "truncated": False,
                "body_chars": len(body_value),
            }

        if body_out_dir is not None:
            body_out_dir.mkdir(parents=True, exist_ok=True)
        for index, entry in enumerate(results, start=1):
            url = str(entry.get("url") or "")
            body_info = entry.pop("_body", None)
            if body_info is None:
                continue
            body_text = str(body_info["body"])
            content_type = str(body_info.get("content_type") or entry.get("content_type") or "")
            if content_type:
                entry["content_type"] = content_type
            entry["body_chars"] = int(body_info.get("body_chars") or len(body_text))
            entry["body_truncated"] = bool(body_info.get("truncated"))
            if body_out_dir is not None:
                body_path = body_out_dir / _safe_body_filename(index, url, content_type)
                body_path.write_text(body_text, encoding="utf-8")
                entry["body_path"] = str(body_path)
            if max_body_chars > 0:
                entry["body"] = body_text[:max_body_chars]
                if len(body_text) > max_body_chars:
                    entry["body_truncated"] = True
    return results
