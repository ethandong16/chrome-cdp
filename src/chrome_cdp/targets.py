"""CDP target URL helpers, tab selection, and zombie-tab pruning."""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from pathlib import Path
from typing import Any

from . import server, state

_BLANK_URLS = frozenset({"about:blank", "chrome://newtab/", "chrome://newtab", "edge://newtab/"})
_EXPLICIT_SCHEMES = (
    "http://",
    "https://",
    "about:",
    "file://",
    "data:",
    "chrome://",
    "edge://",
    "view-source:",
)


class TargetError(RuntimeError):
    """Raised when a target tab cannot be resolved or matched."""


def _is_loopback_host(host: str) -> bool:
    """Return whether ``host`` names the local machine or a loopback address."""
    name = host.rstrip(".").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def normalize_url(raw: str) -> str:
    """Normalize shorthand URLs such as ``example.com`` or ``localhost:3000``."""
    cleaned = raw.strip()
    if not cleaned:
        return "about:blank"
    lower = cleaned.lower()
    if lower.startswith(_EXPLICIT_SCHEMES):
        return cleaned

    # Bare IP literals, including IPv6 such as ``::1`` that urlparse rejects as a netloc.
    try:
        literal = ipaddress.ip_address(cleaned)
    except ValueError:
        literal = None
    if literal is not None:
        host = f"[{cleaned}]" if literal.version == 6 else cleaned
        scheme = "http" if literal.is_loopback else "https"
        return f"{scheme}://{host}"

    try:
        parsed_host = urllib.parse.urlparse(f"//{cleaned}").hostname
    except ValueError:
        return f"https://{cleaned}"
    scheme = "http" if parsed_host and _is_loopback_host(parsed_host) else "https"
    return f"{scheme}://{cleaned}"


def rewrite_ws_url(ws_url: str, bind: str, port: int) -> str:
    """Rewrite a target's ``ws://`` host/port to the locally reachable ``(bind, port)``."""
    parsed = urllib.parse.urlparse(ws_url)
    host = server.probe_host(bind)
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    scheme = parsed.scheme or "ws"
    return urllib.parse.urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, ""))


def page_targets(
    port: int,
    bind: str = "127.0.0.1",
    *,
    include_all: bool = False,
) -> list[dict[str, Any]]:
    """Return CDP page targets (or all targets when ``include_all=True``)."""
    raw = server.list_targets(port, bind=bind)
    if include_all:
        return raw
    pages: list[dict[str, Any]] = []
    for item in raw:
        if item.get("type") != "page":
            continue
        if str(item.get("url", "")).startswith("devtools://"):
            continue
        pages.append(item)
    return pages


def match_target(targets: list[dict[str, Any]], spec: str) -> dict[str, Any]:
    """Resolve a tab by numeric index, target ID prefix, or URL/title substring."""
    cleaned = spec.strip()
    if not cleaned:
        raise TargetError("empty tab selector; pass an index or an ID prefix")
    if not targets:
        raise TargetError("no matching browser tabs found")
    if cleaned.isdigit():
        idx = int(cleaned)
        is_leading_zero = len(cleaned) > 1 and cleaned.startswith("0")
        if not is_leading_zero and 0 <= idx < len(targets):
            return targets[idx]
        lower_num = cleaned.lower()
        for item in targets:
            if str(item.get("id", "")).lower() == lower_num:
                return item
        num_prefix_hits = [
            item for item in targets if str(item.get("id", "")).lower().startswith(lower_num)
        ]
        if len(num_prefix_hits) == 1:
            return num_prefix_hits[0]
        if len(num_prefix_hits) > 1:
            raise TargetError(f"ambiguous tab ID prefix {spec!r} ({len(num_prefix_hits)} matches)")
        raise TargetError(f"tab index {idx} out of range (0..{len(targets) - 1})")

    lower = cleaned.lower()
    for item in targets:
        if str(item.get("id", "")).lower() == lower:
            return item

    prefix_hits = [item for item in targets if str(item.get("id", "")).lower().startswith(lower)]
    if len(prefix_hits) == 1:
        return prefix_hits[0]
    if len(prefix_hits) > 1:
        raise TargetError(f"ambiguous tab ID prefix {spec!r} ({len(prefix_hits)} matches)")

    sub_hits = [
        item
        for item in targets
        if lower in str(item.get("url", "")).lower() or lower in str(item.get("title", "")).lower()
    ]
    if len(sub_hits) == 1:
        return sub_hits[0]
    if len(sub_hits) > 1:
        raise TargetError(
            f"ambiguous tab selector {spec!r} ({len(sub_hits)} matches); use index or ID prefix"
        )
    raise TargetError(f"no tab matching {spec!r}")


def resolve_target(
    port: int,
    bind: str = "127.0.0.1",
    *,
    target_spec: str | None = None,
    instance_dir: Path | None = None,
    create_if_empty: bool = True,
) -> dict[str, Any]:
    """Choose the target tab for an operation."""
    targets = page_targets(port, bind=bind)
    if target_spec:
        return match_target(targets, target_spec)

    if instance_dir is not None:
        remembered = state.get_active_target(instance_dir)
        if remembered:
            for item in targets:
                if item.get("id") == remembered:
                    return item

    if targets:
        return targets[0]

    if not create_if_empty:
        raise TargetError("browser has no open page tabs")
    created = server.new_target(port, "about:blank", bind=bind)
    if instance_dir is not None and created.get("id"):
        state.set_active_target(instance_dir, str(created["id"]))
    return created


def select_targets_to_prune(
    targets: list[dict[str, Any]],
    *,
    active_id: str | None = None,
    keep: int | None = None,
    match_pattern: str | None = None,
    blank_only: bool = False,
    duplicates: bool = False,
    isolated_only: bool = False,
) -> list[dict[str, Any]]:
    """Compute which page targets should be closed by ``tabs prune``."""
    targets = [item for item in targets if str(item.get("id", "")).strip()]
    if not targets:
        return []

    try:
        regex = re.compile(match_pattern, re.IGNORECASE) if match_pattern else None
    except re.error as exc:
        raise TargetError(f"invalid --match regex {match_pattern!r}: {exc}") from exc

    default_mode = (
        keep is None and regex is None and not blank_only and not duplicates and not isolated_only
    )
    to_close_ids: set[str] = set()

    if isolated_only:
        for item in targets:
            if item.get("isolated"):
                to_close_ids.add(str(item.get("id", "")))

    if blank_only or default_mode:
        for item in targets:
            url = str(item.get("url", "")).strip()
            tid = str(item.get("id", ""))
            if url in _BLANK_URLS and tid != active_id:
                to_close_ids.add(tid)

    if duplicates or default_mode:
        seen_urls: set[str] = set()
        ordered = sorted(
            targets,
            key=lambda item: 0 if str(item.get("id", "")) == active_id else 1,
        )
        for item in ordered:
            tid = str(item.get("id", ""))
            url = str(item.get("url", "")).strip()
            if not url:
                continue
            if url in seen_urls:
                to_close_ids.add(tid)
            else:
                seen_urls.add(url)

    if regex is not None:
        for item in targets:
            tid = str(item.get("id", ""))
            haystack = f"{item.get('title', '')}\n{item.get('url', '')}"
            if regex.search(haystack):
                to_close_ids.add(tid)

    if keep is not None:
        keep_count = max(0, keep)
        surviving = [item for item in targets if str(item.get("id", "")) not in to_close_ids]
        if len(surviving) > keep_count:
            prioritized = sorted(
                surviving,
                key=lambda item: 0 if str(item.get("id", "")) == active_id else 1,
            )
            for extra in prioritized[keep_count:]:
                to_close_ids.add(str(extra.get("id", "")))

    allow_empty = keep == 0 or isolated_only
    if not allow_empty and len(to_close_ids) >= len(targets):
        preferred = next(
            (str(t.get("id", "")) for t in targets if str(t.get("id", "")) == active_id),
            str(targets[0].get("id", "")),
        )
        to_close_ids.discard(preferred)

    return [item for item in targets if str(item.get("id", "")) in to_close_ids]
