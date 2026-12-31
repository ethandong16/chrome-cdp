"""AX tree compression, semantic diffing, ref caching, and Set-of-Marks (SoM) vision helpers."""

from __future__ import annotations

import contextlib
import functools
import importlib.resources
import json
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from . import state

INTERACTIVE_ROLES: frozenset[str] = frozenset(
    {
        "button",
        "link",
        "textbox",
        "searchbox",
        "combobox",
        "listbox",
        "option",
        "checkbox",
        "radio",
        "switch",
        "slider",
        "spinbutton",
        "tab",
        "menuitem",
        "menuitemcheckbox",
        "menuitemradio",
        "treeitem",
        "summary",
        "disclosuretriangle",
        "colorwell",
        "date",
        "datetime-local",
        "inputtime",
        "month",
        "week",
    }
)

_MAX_COLLAPSED_OPTIONS = 15

HOIST_ROLES: frozenset[str] = frozenset(
    {
        "none",
        "presentation",
        "generic",
        "genericcontainer",
        "layouttable",
        "layouttablerow",
        "layouttablecell",
        "inlinetextbox",
        "linebreak",
        "ignored",
        "paragraph",
        "section",
        "sectionwithoutname",
        "div",
        "group",
        "listmarker",
        "labeltext",
        "legend",
        "ruby",
        "mark",
        "strong",
        "emphasis",
        "code",
        "time",
        "abbr",
        "superscript",
        "subscript",
        "insertion",
        "deletion",
        "contentinfo",
        "document",
        "menulistpopup",
    }
)

LANDMARK_ROLES: frozenset[str] = frozenset(
    {
        "navigation",
        "main",
        "banner",
        "complementary",
        "search",
        "form",
        "region",
        "dialog",
        "alertdialog",
        "alert",
        "status",
        "toolbar",
        "tablist",
        "tabpanel",
        "table",
        "grid",
        "tree",
        "menu",
        "menubar",
        "article",
    }
)

_WHITESPACE_RE = re.compile(r"\s+")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SENSITIVE_NAME_RE = re.compile(
    r"(?:password|passwd|passcode|passphrase|secret|token|api[_ -]?key|"
    r"authorization|\bauth\b|session|cookie|credential|otp|one[- ]?time|"
    r"verification code|mfa|2fa|密码|验证码|令牌)",
    re.IGNORECASE,
)
_MAX_INDENT_DEPTH = 6
_MAX_HEADER_URL = 160


def is_sensitive_name(name: str | None) -> bool:
    """Return whether an accessible name/label looks credential-like."""
    return bool(name and _SENSITIVE_NAME_RE.search(str(name)))


def should_redact_node(node: SnapshotNode, redact: str = "sensitive") -> bool:
    """Decide whether a snapshot node's value should be replaced by ``***``."""
    if redact == "off" or not node.value:
        return False
    if redact == "all":
        return node.role != "text"
    if redact == "sensitive":
        return is_sensitive_name(node.name) or is_sensitive_name(node.description)
    raise ValueError(f"invalid redact mode {redact!r}: expected sensitive, all, or off")


def _norm_ws(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _truncate(text: str, max_len: int) -> str:
    if max_len <= 0 or len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    return text[: max_len - 1].rstrip() + "…"


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _ax_value(field_obj: Any) -> Any:
    if isinstance(field_obj, dict):
        return field_obj.get("value")
    return None


def _ax_str(field_obj: Any) -> str:
    val = _ax_value(field_obj)
    if val is None:
        return ""
    return _norm_ws(str(val))


def _extract_properties(raw_node: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for item in raw_node.get("properties") or ():
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str):
            props[name] = _ax_value(item.get("value"))
    return props


def _format_states(props: dict[str, Any], role_lower: str) -> list[str]:
    states: list[str] = []
    if role_lower == "heading":
        level = props.get("level")
        if isinstance(level, int) and 1 <= level <= 6:
            states.append(f"level={level}")
    if props.get("focused") is True:
        states.append("focused")
    if props.get("disabled") is True:
        states.append("disabled")
    checked = props.get("checked")
    if checked in (True, "true"):
        states.append("checked")
    elif checked == "mixed":
        states.append("checked=mixed")
    pressed = props.get("pressed")
    if pressed in (True, "true"):
        states.append("pressed")
    elif pressed == "mixed":
        states.append("pressed=mixed")
    if props.get("selected") is True:
        states.append("selected")
    expanded = props.get("expanded")
    if expanded is True:
        states.append("expanded")
    elif expanded is False:
        states.append("collapsed")
    if props.get("required") is True:
        states.append("required")
    if props.get("readonly") is True:
        states.append("readonly")
    if props.get("multiselectable") is True:
        states.append("multi")
    invalid = props.get("invalid")
    if invalid and invalid not in ("false", False):
        states.append("invalid")
    if props.get("modal") is True:
        states.append("modal")
    url = props.get("url")
    if role_lower == "link" and isinstance(url, str) and url and not url.startswith("javascript:"):
        states.append(f"href={_truncate(url, 80)}")
    return states


@dataclass
class SnapshotNode:
    ref: str  # "" for unreferenced structural/text lines
    role: str
    name: str
    value: str = ""
    description: str = ""
    depth: int = 0
    backend_node_id: int | None = None
    interactive: bool = False
    states: list[str] = field(default_factory=list)
    bbox: list[float] | None = None  # [x, y, width, height]

    def format_line(
        self,
        *,
        indent: bool = True,
        max_text: int = 120,
        redact: str = "sensitive",
    ) -> str:
        prefix = "  " * min(self.depth, _MAX_INDENT_DEPTH) if indent else ""
        ref_part = f"[{self.ref}] " if self.ref else ""
        name_text = _truncate(self.name, max_text) if self.name else ""
        val_text = _truncate(self.value, max_text) if self.value else ""
        if self.value and should_redact_node(self, redact):
            val_text = "***"
        desc_text = _truncate(self.description, max_text // 2) if self.description else ""

        if self.role == "text" and not self.ref and not self.states:
            return f"{prefix}{_quote(name_text)}"

        role_label = self.role
        display_states = list(self.states)
        if self.role == "heading":
            for st in list(display_states):
                if st.startswith("level="):
                    role_label = f"h{st.split('=', 1)[1]}"
                    display_states.remove(st)
                    break

        parts = [f"{prefix}{ref_part}{role_label}"]
        if name_text:
            parts.append(_quote(name_text))
        if val_text and val_text != name_text:
            parts.append(f"val={_quote(val_text)}")
        if desc_text and desc_text != name_text:
            parts.append(f"desc={_quote(desc_text)}")
        if display_states:
            parts.append(" ".join(display_states))
        return " ".join(parts)

    def content_signature(self) -> tuple[str, str, str, str, tuple[str, ...]]:
        return (self.role, self.name, self.value, self.description, tuple(self.states))


@dataclass
class VisionRegion:
    ref: str
    tag: str
    label: str
    x: float
    y: float
    width: float
    height: float
    webgl: bool = False
    in_shadow: bool = False

    @property
    def center(self) -> tuple[float, float]:
        return (round(self.x + self.width / 2.0, 1), round(self.y + self.height / 2.0, 1))

    def format_hint(self) -> str:
        cx, cy = self.center
        kind = f"<{self.tag}> webgl" if self.webgl else f"<{self.tag}>"
        label = f" {_quote(_truncate(self.label, 40))}" if self.label else ""
        shadow = " shadow" if self.in_shadow else ""
        return (
            f"[{self.ref}] {kind}{shadow} {int(self.width)}x{int(self.height)} "
            f"@({int(self.x)},{int(self.y)}) center=({int(cx)},{int(cy)}){label}"
        )


@dataclass
class SomMark:
    ref: str
    tag: str
    role: str
    name: str
    x: float
    y: float
    width: float
    height: float
    backend_node_id: int | None = None
    in_shadow: bool = False

    @property
    def center(self) -> tuple[float, float]:
        return (round(self.x + self.width / 2.0, 1), round(self.y + self.height / 2.0, 1))


@dataclass
class Snapshot:
    url: str
    title: str
    nodes: list[SnapshotNode]
    vision_regions: list[VisionRegion] = field(default_factory=list)
    som_marks: list[SomMark] = field(default_factory=list)
    raw_node_count: int = 0
    scope: str = "full"
    timestamp: float = field(default_factory=time.time)

    @property
    def is_full_baseline(self) -> bool:
        return self.scope == "full"

    def ref_map(self) -> dict[str, SnapshotNode]:
        return {node.ref: node for node in self.nodes if node.ref}

    def find_ref(self, ref: str) -> SnapshotNode | VisionRegion | SomMark | None:
        clean = ref.strip().lstrip("[").rstrip("]")
        for node in self.nodes:
            if node.ref == clean:
                return node
        for mark in self.som_marks:
            if mark.ref == clean:
                return mark
        for region in self.vision_regions:
            if region.ref == clean:
                return region
        return None

    def ref_count(self) -> int:
        return sum(1 for node in self.nodes if node.ref)

    def to_dict(self, *, redact: str = "off") -> dict[str, Any]:
        nodes: list[dict[str, Any]] = []
        for node in self.nodes:
            item = asdict(node)
            if should_redact_node(node, redact):
                item["value"] = "***"
            nodes.append(item)
        return {
            "url": self.url,
            "title": self.title,
            "raw_node_count": self.raw_node_count,
            "scope": self.scope,
            "timestamp": self.timestamp,
            "nodes": nodes,
            "vision_regions": [asdict(v) for v in self.vision_regions],
            "som_marks": [asdict(m) for m in self.som_marks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        nodes = [SnapshotNode(**item) for item in data.get("nodes", []) if isinstance(item, dict)]
        vision = [
            VisionRegion(**item)
            for item in data.get("vision_regions", [])
            if isinstance(item, dict)
        ]
        som = [SomMark(**item) for item in data.get("som_marks", []) if isinstance(item, dict)]
        return cls(
            url=str(data.get("url", "")),
            title=str(data.get("title", "")),
            nodes=nodes,
            vision_regions=vision,
            som_marks=som,
            raw_node_count=int(data.get("raw_node_count", len(nodes))),
            scope=str(data.get("scope", "full")),
            timestamp=float(data.get("timestamp", 0.0)),
        )


def make_scope(
    *,
    interactive_only: bool = False,
    all_refs: bool = False,
    max_depth: int | None = None,
    selector: str | None = None,
) -> str:
    """Build a canonical cache-scope tag distinguishing full vs filtered snapshots."""
    if not interactive_only and not all_refs and max_depth is None and not selector:
        return "full"
    parts: list[str] = []
    if interactive_only:
        parts.append("interactive")
    elif all_refs:
        parts.append("all_refs")
    if max_depth is not None:
        parts.append(f"depth={max_depth}")
    if selector:
        parts.append(f"sel={selector.strip()}")
    return "filtered:" + ",".join(parts)


def _is_hidden_ignored(raw_node: dict[str, Any]) -> bool:
    reasons = raw_node.get("ignoredReasons") or ()
    for item in reasons:
        if isinstance(item, dict) and item.get("name") in (
            "ariaHiddenSubtree",
            "ariaHiddenElement",
            "notRendered",
            "inertElement",
            "inertSubtree",
        ):
            return True
    return False


def _is_icon_glyph_only(text: str) -> bool:
    """Return True if ``text`` consists solely of Private Use Area icon-font glyphs / whitespace."""
    has_char = False
    for ch in text:
        if ch.isspace():
            continue
        has_char = True
        code = ord(ch)
        if not (0xE000 <= code <= 0xF8FF or 0xF0000 <= code <= 0xFFFFD):
            return False
    return has_char


def _is_redundant_static_text(
    name: str,
    ancestor_names: tuple[str, ...],
    *,
    inside_interactive: bool,
) -> bool:
    """Return True when StaticText duplicates an immediate ancestor's label."""
    recent = ancestor_names[-2:]
    if any(name == anc for anc in recent):
        return True
    if len(name) < 2:
        return False
    if name.isascii() and re.fullmatch(r"[A-Za-z0-9_]+", name):
        if not inside_interactive and len(name) < 3:
            return False
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
        return any(pattern.search(anc) is not None for anc in recent)
    if inside_interactive or len(name) >= 4 or any(ord(ch) > 127 for ch in name):
        return any(name in anc for anc in recent)
    return False


def build_snapshot_from_ax_tree(
    raw_nodes: list[dict[str, Any]],
    *,
    url: str = "",
    title: str = "",
    interactive_only: bool = False,
    all_refs: bool = False,
    max_depth: int | None = None,
    max_text: int = 120,
    include_urls: bool = False,
    vision_regions: list[VisionRegion] | None = None,
    clickable_backend_ids: set[int] | Callable[[], set[int]] | None = None,
    previous: Snapshot | None = None,
) -> Snapshot:
    """Compress a raw CDP ``Accessibility.getFullAXTree`` node list into a ``Snapshot``.

    When ``previous`` is supplied, refs for matching ``backendDOMNodeId`` values are
    reused so callers can keep targeting the same elements across refreshes.
    """
    by_id: dict[str, dict[str, Any]] = {}
    referenced_children: set[str] = set()
    for node in raw_nodes:
        node_id = str(node.get("nodeId", ""))
        if not node_id:
            continue
        by_id[node_id] = node
        for cid in node.get("childIds") or ():
            referenced_children.add(str(cid))

    roots = [node_id for node_id in by_id if node_id not in referenced_children]
    if not roots and raw_nodes:
        first_id = str(raw_nodes[0].get("nodeId", ""))
        if first_id:
            roots = [first_id]

    result_nodes: list[SnapshotNode] = []
    ref_counter = 0
    visited: set[str] = set()
    previous_refs: dict[int, list[str]] = {}
    if previous is not None:
        for old_node in previous.nodes:
            if old_node.ref and old_node.backend_node_id is not None:
                previous_refs.setdefault(old_node.backend_node_id, []).append(old_node.ref)
            if old_node.ref.startswith("e") and old_node.ref[1:].isdigit():
                ref_counter = max(ref_counter, int(old_node.ref[1:]))
    used_refs: set[str] = set()

    def _next_ref(backend_id: int | None = None) -> str:
        nonlocal ref_counter
        if backend_id is not None:
            pending = previous_refs.get(backend_id)
            while pending:
                candidate = pending.pop(0)
                if candidate not in used_refs:
                    used_refs.add(candidate)
                    return candidate
        while True:
            ref_counter += 1
            candidate = f"e{ref_counter}"
            if candidate not in used_refs:
                used_refs.add(candidate)
                return candidate

    effective_all_refs = all_refs and not interactive_only

    # A scoped tree may contain only native controls. Defer the whole-page style
    # read until a node could actually be promoted to clickable.
    def _has_pointer(backend_id: int) -> bool:
        nonlocal clickable_backend_ids
        if callable(clickable_backend_ids):
            clickable_backend_ids = clickable_backend_ids()
        return clickable_backend_ids is not None and backend_id in clickable_backend_ids

    def _count_options(root_ids: list[str]) -> int:
        stack = list(root_ids)
        seen_ids: set[str] = set()
        count = 0
        while stack:
            cur_id = stack.pop()
            if cur_id in seen_ids:
                continue
            seen_ids.add(cur_id)
            node = by_id.get(cur_id)
            if node is None:
                continue
            r = (_ax_str(node.get("role")) or "generic").lower()
            if r == "option":
                count += 1
            stack.extend(str(c) for c in (node.get("childIds") or ()))
        return count

    def _has_interactive_descendant(root_ids: list[str], *, limit: int = 32) -> bool:
        stack = list(root_ids)
        seen_ids: set[str] = set()
        while stack and len(seen_ids) < limit:
            cur_id = stack.pop()
            if cur_id in seen_ids:
                continue
            seen_ids.add(cur_id)
            node = by_id.get(cur_id)
            if node is None:
                continue
            r = (_ax_str(node.get("role")) or "generic").lower()
            if r in INTERACTIVE_ROLES:
                return True
            stack.extend(str(c) for c in (node.get("childIds") or ()))
        return False

    def _walk(
        node_id: str,
        depth: int,
        ancestor_names: tuple[str, ...],
        inside_interactive: bool = False,
        *,
        skip_unselected_options: bool = False,
    ) -> None:
        if node_id in visited:
            return
        visited.add(node_id)
        if max_depth is not None and depth > max_depth:
            return

        raw = by_id.get(node_id)
        if raw is None:
            return

        children = [str(c) for c in (raw.get("childIds") or ())]
        if raw.get("ignored") is True:
            if _is_hidden_ignored(raw):
                return
            for cid in children:
                _walk(
                    cid,
                    depth,
                    ancestor_names,
                    inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        role_raw = _ax_str(raw.get("role")) or "generic"
        role_lower = role_raw.lower()

        if role_lower in ("rootwebarea", "webarea"):
            for cid in children:
                _walk(
                    cid,
                    depth,
                    ancestor_names,
                    inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        name = _ax_str(raw.get("name"))
        value = _ax_str(raw.get("value"))
        description = _ax_str(raw.get("description"))
        props = _extract_properties(raw)
        backend_id_raw = raw.get("backendDOMNodeId")
        backend_id = int(backend_id_raw) if isinstance(backend_id_raw, int) else None

        states = _format_states(props, role_lower)
        if not include_urls:
            states = [st for st in states if not st.startswith("href=")]
        if skip_unselected_options and role_lower == "option" and "selected" not in states:
            return

        is_focusable = props.get("focusable") is True
        is_editable = props.get("editable") in ("plaintext", "richtext", True)
        is_interactive = (
            role_lower in INTERACTIVE_ROLES
            or is_editable
            or (
                is_focusable
                and role_lower not in LANDMARK_ROLES
                and role_lower != "statictext"
                and bool(name or value)
            )
        )

        # StaticText deduplication against ancestor labels (major token savings).
        if role_lower == "statictext":
            if not name:
                return
            if _is_redundant_static_text(
                name, ancestor_names, inside_interactive=inside_interactive
            ):
                return
            is_pointer_clickable = (
                not inside_interactive
                and backend_id is not None
                and len(name) <= 80
                and _has_pointer(backend_id)
                and not _is_icon_glyph_only(name)
            )
            if is_pointer_clickable:
                result_nodes.append(
                    SnapshotNode(
                        ref=_next_ref(backend_id),
                        role="clickable",
                        name=_truncate(name, max_text * 2),
                        depth=0 if interactive_only else depth,
                        backend_node_id=backend_id,
                        interactive=True,
                    )
                )
                return
            if interactive_only:
                return
            ref = _next_ref(backend_id) if (effective_all_refs and backend_id is not None) else ""
            result_nodes.append(
                SnapshotNode(
                    ref=ref,
                    role="text",
                    name=_truncate(name, max_text * 2),
                    depth=depth,
                    backend_node_id=backend_id,
                    interactive=False,
                )
            )
            return

        next_inside_interactive = inside_interactive or is_interactive

        # Promote cursor:pointer elements with a label/title (e.g. <span title="Edit"><svg/></span>)
        # when they do not wrap other interactive controls.
        clickable_label = name or description
        if (
            role_lower in HOIST_ROLES
            and not is_interactive
            and not inside_interactive
            and backend_id is not None
            and clickable_label
            and len(clickable_label) <= 80
            and _has_pointer(backend_id)
            and not _has_interactive_descendant(children)
        ):
            result_nodes.append(
                SnapshotNode(
                    ref=_next_ref(backend_id),
                    role="clickable",
                    name=_truncate(clickable_label, max_text * 2),
                    depth=depth if not interactive_only else 0,
                    backend_node_id=backend_id,
                    interactive=True,
                    states=states,
                )
            )
            return

        # Drop purely decorative / unnamed layout containers while hoisting children.
        if role_lower in HOIST_ROLES and not is_interactive:
            for cid in children:
                _walk(
                    cid,
                    depth,
                    ancestor_names,
                    next_inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        if role_lower in ("inlinetextbox", "linebreak"):
            return

        if interactive_only and not is_interactive:
            # In interactive-only mode, hoist all non-interactive containers cleanly.
            next_anc = (*ancestor_names, name) if name else ancestor_names
            for cid in children:
                _walk(
                    cid,
                    depth,
                    next_anc,
                    next_inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        # Skip unnamed structural containers with no useful state.
        if (
            not is_interactive
            and role_lower
            in ("list", "listitem", "row", "rowgroup", "cell", "figure", "table", "generic")
            and not name
            and not value
            and not states
        ):
            for cid in children:
                _walk(
                    cid,
                    depth,
                    ancestor_names,
                    next_inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        # Skip unnamed empty images/SVGs.
        if role_lower in ("image", "img", "graphics-document") and not name and not is_interactive:
            return

        # Landmarks without names only add noise; hoist their children.
        if role_lower in LANDMARK_ROLES and not name and not states and not is_interactive:
            for cid in children:
                _walk(
                    cid,
                    depth,
                    ancestor_names,
                    next_inside_interactive,
                    skip_unselected_options=skip_unselected_options,
                )
            return

        normalized_role = "img" if role_lower == "image" else role_lower
        needs_ref = is_interactive or (effective_all_refs and backend_id is not None)
        ref = _next_ref(backend_id) if needs_ref else ""

        result_nodes.append(
            SnapshotNode(
                ref=ref,
                role=normalized_role,
                name=_truncate(name, max_text * 2),
                value=_truncate(value, max_text * 2),
                description=_truncate(description, max_text),
                depth=depth if not interactive_only else 0,
                backend_node_id=backend_id,
                interactive=is_interactive,
                states=states,
            )
        )

        # Skip internal shadow-DOM text containers inside plain inputs/sliders;
        # their value is already captured on the control itself.
        if role_lower in ("textbox", "searchbox", "spinbutton", "slider") and (
            props.get("editable") != "richtext"
        ):
            return

        # For leaf-like interactive controls whose label already captures children,
        # only recurse if children themselves might contain interactive controls.
        next_anc = (*ancestor_names, name) if name else ancestor_names
        next_depth = depth + 1 if not interactive_only else 0
        child_skip_options = skip_unselected_options or (
            role_lower == "combobox"
            and "collapsed" in states
            and _count_options(children) > _MAX_COLLAPSED_OPTIONS
        )
        for cid in children:
            _walk(
                cid,
                next_depth,
                next_anc,
                next_inside_interactive,
                skip_unselected_options=child_skip_options,
            )

    for root_id in roots:
        _walk(root_id, 0, ())

    scope = make_scope(
        interactive_only=interactive_only,
        all_refs=all_refs,
        max_depth=max_depth,
    )
    return Snapshot(
        url=url,
        title=title,
        nodes=result_nodes,
        vision_regions=list(vision_regions or []),
        raw_node_count=len(raw_nodes),
        scope=scope,
    )


def format_snapshot(
    snap: Snapshot,
    *,
    max_text: int = 120,
    include_header: bool = True,
    include_vision_hints: bool = True,
    include_stats: bool = False,
    redact: str = "sensitive",
) -> str:
    """Render a compressed, token-efficient textual representation of ``snap``."""
    lines: list[str] = []
    if include_header:
        title = _truncate(_norm_ws(snap.title), 80) if snap.title else ""
        url = _truncate(_norm_ws(snap.url), _MAX_HEADER_URL) if snap.url else ""
        header = f"@ {url}" if not title else f"@ {url} | {title}"
        lines.append(header)

    if not snap.nodes:
        lines.append("  (empty accessibility tree)")
    else:
        for node in snap.nodes:
            lines.append(node.format_line(indent=True, max_text=max_text, redact=redact))

    if include_vision_hints and snap.vision_regions:
        for region in snap.vision_regions:
            lines.append(
                f"! vision: {region.format_hint()} — use `shot --som` or `click {region.ref}`"
            )

    if include_stats and snap.raw_node_count > 0:
        kept = len(snap.nodes)
        refs = snap.ref_count()
        saved_pct = max(0, round((1.0 - kept / snap.raw_node_count) * 100))
        lines.append(
            f"# {kept} lines ({refs} refs) from {snap.raw_node_count} raw AX nodes (-{saved_pct}%)"
        )

    return "\n".join(lines)


def compile_find_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a case-insensitive regex for ``snap --find``."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid --find pattern {pattern!r}: {exc}") from exc


def find_snapshot(
    snap: Snapshot,
    pattern: str,
    *,
    context: int = 2,
    max_text: int = 120,
    include_vision_hints: bool = True,
    redact: str = "sensitive",
) -> str:
    """Render snapshot lines matching ``pattern`` plus surrounding context lines."""
    compiled = compile_find_pattern(pattern)
    rendered = format_snapshot(
        snap,
        max_text=max_text,
        include_vision_hints=include_vision_hints,
        redact=redact,
    ).splitlines()
    header, body = rendered[0], rendered[1:]
    matches = [index for index, line in enumerate(body) if compiled.search(line)]
    lines = [header]
    if not matches:
        lines.append(f"(no matches for {_quote(pattern)})")
        return "\n".join(lines)

    blocks: list[tuple[int, int]] = []
    for index in matches:
        start = max(0, index - context)
        end = min(len(body) - 1, index + context)
        if blocks and start <= blocks[-1][1] + 1:
            blocks[-1] = (blocks[-1][0], max(blocks[-1][1], end))
        else:
            blocks.append((start, end))

    matched_set = set(matches)
    for block_index, (start, end) in enumerate(blocks):
        if block_index:
            lines.append("  ...")
        for index in range(start, end + 1):
            marker = "> " if index in matched_set else "  "
            lines.append(f"{marker}{body[index]}")
    count = len(matches)
    noun = "match" if count == 1 else "matches"
    lines.append(f"# find: {count} {noun} in {len(blocks)} block(s)")
    return "\n".join(lines)


@dataclass(frozen=True)
class DiffResult:
    text: str
    added: int
    removed: int
    changed: int
    full_chars: int
    diff_chars: int
    full_fallback: bool = False


def _node_key_list(nodes: list[SnapshotNode]) -> list[tuple[Any, ...]]:
    seen_ids: dict[int, int] = {}
    seen_sigs: dict[tuple[str, str], int] = {}
    keys: list[tuple[Any, ...]] = []
    for node in nodes:
        if node.backend_node_id is not None:
            occ = seen_ids.get(node.backend_node_id, 0)
            seen_ids[node.backend_node_id] = occ + 1
            keys.append(("id", node.backend_node_id, occ))
        else:
            sig = (node.role, node.name)
            occ = seen_sigs.get(sig, 0)
            seen_sigs[sig] = occ + 1
            keys.append(("sig", node.role, node.name, occ))
    return keys


def _describe_delta(
    old: SnapshotNode,
    new: SnapshotNode,
    *,
    redact: str = "sensitive",
) -> str:
    changes: list[str] = []
    if old.role != new.role:
        changes.append(f"role:{old.role}->{new.role}")
    if old.name != new.name:
        changes.append(f"name:{_quote(_truncate(old.name, 40))}")
    if old.value != new.value:
        if should_redact_node(new, redact) or should_redact_node(old, redact):
            changes.append('val:"***"')
        else:
            changes.append(f"val:{_quote(_truncate(old.value, 40))}")
    if old.description != new.description:
        changes.append(f"desc:{_quote(_truncate(old.description, 40))}")
    if old.states != new.states:
        removed_s = [s for s in old.states if s not in new.states]
        added_s = [s for s in new.states if s not in old.states]
        delta_parts = [f"-{s}" for s in removed_s] + [f"+{s}" for s in added_s]
        if delta_parts:
            changes.append(" ".join(delta_parts))
    return f"  (was: {', '.join(changes)})" if changes else ""


def diff_snapshots(
    prev: Snapshot | None,
    curr: Snapshot,
    *,
    max_text: int = 120,
    include_stats: bool = False,
    fallback_to_full: bool = True,
    redact: str = "sensitive",
) -> DiffResult:
    """Compute a minimal semantic diff from ``prev`` to ``curr``."""
    full_text = format_snapshot(
        curr,
        max_text=max_text,
        include_stats=include_stats,
        redact=redact,
    )
    if prev is None:
        return DiffResult(
            text=full_text,
            added=len(curr.nodes),
            removed=0,
            changed=0,
            full_chars=len(full_text),
            diff_chars=len(full_text),
            full_fallback=True,
        )

    lines: list[str] = []
    url_changed = prev.url != curr.url
    title_changed = prev.title != curr.title
    if url_changed:
        lines.append(f"@ url: {prev.url} -> {curr.url}")
    if title_changed:
        lines.append(f"@ title: {_truncate(curr.title, 80)}")

    prev_keys = _node_key_list(prev.nodes)
    curr_keys = _node_key_list(curr.nodes)
    prev_map = dict(zip(prev_keys, prev.nodes, strict=True))
    curr_set = set(curr_keys)
    curr_refs = {node.ref for node in curr.nodes if node.ref}

    removed = 0
    added = 0
    changed = 0

    for key, old_node in zip(prev_keys, prev.nodes, strict=True):
        if key not in curr_set:
            removed += 1
            line_node = old_node
            if old_node.ref and old_node.ref in curr_refs:
                line_node = replace(old_node, ref="")
            lines.append(
                f"- {line_node.format_line(indent=False, max_text=max_text, redact=redact)}"
            )

    for key, new_node in zip(curr_keys, curr.nodes, strict=True):
        old_node_opt = prev_map.get(key)
        if old_node_opt is None:
            added += 1
            lines.append(
                f"+ {new_node.format_line(indent=False, max_text=max_text, redact=redact)}"
            )
        elif old_node_opt.content_signature() != new_node.content_signature():
            changed += 1
            delta = _describe_delta(old_node_opt, new_node, redact=redact)
            lines.append(
                f"~ {new_node.format_line(indent=False, max_text=max_text, redact=redact)}{delta}"
            )

    if not lines:
        no_change = "(no changes)"
        return DiffResult(
            text=no_change,
            added=0,
            removed=0,
            changed=0,
            full_chars=len(full_text),
            diff_chars=len(no_change),
            full_fallback=False,
        )

    diff_body = "\n".join(lines)
    if (
        fallback_to_full
        and len(curr.nodes) > 0
        and len(diff_body) >= int(len(full_text) * 0.92)
        and (url_changed or (added + removed) >= len(curr.nodes))
    ):
        text = f"@ full snapshot (page replaced)\n{full_text}"
        return DiffResult(
            text=text,
            added=added,
            removed=removed,
            changed=changed,
            full_chars=len(full_text),
            diff_chars=len(text),
            full_fallback=True,
        )

    if include_stats and len(full_text) > 0:
        saved_pct = max(0, round((1.0 - len(diff_body) / len(full_text)) * 100))
        lines.append(
            f"# diff +{added} -{removed} ~{changed} "
            f"({len(diff_body)} vs {len(full_text)} chars, -{saved_pct}%)"
        )
        diff_body = "\n".join(lines)

    return DiffResult(
        text=diff_body,
        added=added,
        removed=removed,
        changed=changed,
        full_chars=len(full_text),
        diff_chars=len(diff_body),
        full_fallback=False,
    )


def _cache_filename(target_id: str, *, suffix: str = "") -> str:
    safe = _SAFE_FILENAME_RE.sub("_", target_id).strip("._") or "default"
    return f"{safe}{suffix}.json"


def _cache_path(instance_dir: Path, target_id: str, *, suffix: str = "") -> Path:
    return state.snapshot_cache_dir(instance_dir) / _cache_filename(target_id, suffix=suffix)


def clear_cached_snapshot(instance_dir: Path, target_id: str) -> None:
    """Remove cached ref and baseline snapshot files for ``target_id`` if present."""
    if not target_id:
        return
    cache_dir = instance_dir / "cache"
    if not cache_dir.is_dir():
        return
    for suffix in ("", ".baseline"):
        path = cache_dir / _cache_filename(target_id, suffix=suffix)
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _read_snapshot_file(path: Path) -> Snapshot | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return Snapshot.from_dict(raw)
    except (TypeError, ValueError):
        return None


def save_cached_snapshot(
    instance_dir: Path,
    target_id: str,
    snap: Snapshot,
    *,
    update_baseline: bool = True,
) -> None:
    """Persist ``snap`` for ref resolution and update the full diff baseline if unfiltered."""
    payload = json.dumps(snap.to_dict(), separators=(",", ":"))
    state.write_private_text(_cache_path(instance_dir, target_id), payload)
    if update_baseline and snap.is_full_baseline:
        state.write_private_text(_cache_path(instance_dir, target_id, suffix=".baseline"), payload)


def load_cached_snapshot(instance_dir: Path, target_id: str) -> Snapshot | None:
    """Load the most recently saved snapshot for ``target_id`` (for ref lookups)."""
    return _read_snapshot_file(_cache_path(instance_dir, target_id))


def load_baseline_snapshot(instance_dir: Path, target_id: str) -> Snapshot | None:
    """Load the latest unfiltered full-tree snapshot used as the diff baseline."""
    baseline = _read_snapshot_file(_cache_path(instance_dir, target_id, suffix=".baseline"))
    if baseline is not None:
        return baseline
    latest = load_cached_snapshot(instance_dir, target_id)
    if latest is not None and latest.is_full_baseline:
        return latest
    return None


def load_scoped_snapshot(
    instance_dir: Path, target_id: str, scope: str, *, latest: Snapshot | None = None
) -> Snapshot | None:
    """Load the previous snapshot matching ``scope`` for ``snap --diff``."""
    if scope == "full":
        return load_baseline_snapshot(instance_dir, target_id)
    if latest is None:
        latest = load_cached_snapshot(instance_dir, target_id)
    if latest is not None and latest.scope == scope:
        return latest
    return None


@functools.lru_cache(maxsize=16)
def load_js(filename: str) -> str:
    """Load a bundled browser JS helper from ``chrome_cdp/js/``."""
    return (
        importlib.resources.files("chrome_cdp")
        .joinpath("js")
        .joinpath(filename)
        .read_text(encoding="utf-8")
        .strip()
    )


VISION_DETECT_JS = load_js("vision_detect.js")
SOM_CLEANUP_JS = load_js("som_cleanup.js")
TEXT_MARKDOWN_JS = load_js("text_markdown.js")
PAGE_HOOKS_JS = load_js("page_hooks.js")
HIT_TEST_JS = load_js("hit_test.js")
SCROLL_TEXT_JS = load_js("scroll_text.js")
FORM_PROBE_JS = load_js("form_probe.js")
STORAGE_PROBE_JS = load_js("storage_probe.js")


def build_som_inject_js(max_marks: int = 120) -> str:
    """Return JS that paints a temporary high-contrast Set-of-Marks overlay."""
    return f"({load_js('som_inject.js')})({int(max_marks)})"
