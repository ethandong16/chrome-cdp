"""Zero-Node native stdio Model Context Protocol (MCP) server for chrome-cdp."""

from __future__ import annotations

import contextlib
import json
import math
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from . import (
    __version__,
    attach,
    browser,
    cdp,
    contexts,
    guide,
    pipeline,
    profile_auth,
    server,
    snapshot,
    state,
    targets,
    viewer,
)

SUPPORTED_PROTOCOL_VERSION = "2025-03-26"
LATEST_PROTOCOL_VERSION = "2025-06-18"
DEFAULT_MCP_HANDOFF_TIMEOUT = 150.0
# Structured tool output (``outputSchema`` plus ``structuredContent``) was added in
# MCP 2025-06-18. Only emit it for non-slim clients that negotiated that revision or
# later so older clients and --slim callers keep receiving plain text results.
STRUCTURED_OUTPUT_VERSION = LATEST_PROTOCOL_VERSION
SUPPORTED_PROTOCOL_VERSIONS = (LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSION)

# Output schemas keyed by tool name (native mode only; --slim omits them to stay compact).
_OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "browser_snap": {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "title": {"type": "string"},
            "scope": {"type": "string"},
            "diff": {"type": "boolean"},
            "node_count": {"type": "integer"},
            "ref_count": {"type": "integer"},
            "auth_required": {"type": "boolean"},
            "snapshot": {"type": "string"},
        },
        "required": [
            "url",
            "title",
            "scope",
            "diff",
            "node_count",
            "ref_count",
            "auth_required",
            "snapshot",
        ],
        "additionalProperties": False,
    },
    "browser_tabs": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "new", "focus", "close", "prune"],
            },
            "tabs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer"},
                        "id": {"type": "string"},
                        "url": {"type": "string"},
                        "title": {"type": "string"},
                        "active": {"type": "boolean"},
                        "isolated": {"type": "boolean"},
                        "context": {"type": "string"},
                    },
                    "required": ["index", "id", "url", "title", "active"],
                    "additionalProperties": False,
                },
            },
            "id": {"type": "string"},
            "url": {"type": "string"},
            "isolated": {"type": "boolean"},
            "context": {"type": "string"},
            "closed": {"type": "integer"},
            "disposed_contexts": {"type": "integer"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "browser_run": {
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "url": {"type": "string"},
            "title": {"type": "string"},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "integer"},
                        "action": {"type": "string"},
                        "ok": {"type": "boolean"},
                        "summary": {"type": "string"},
                        "output": {},
                        "dialog": {"type": "object"},
                        "error": {"type": "string"},
                    },
                    "required": ["step", "action", "ok"],
                    "additionalProperties": False,
                },
            },
            "saved": {"type": "object"},
            "artifacts": {"type": "object"},
        },
        "required": ["ok", "url", "title", "steps", "saved"],
        "additionalProperties": False,
    },
    "browser_console": {
        "type": "object",
        "properties": {
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "level": {"type": "string"},
                        "text": {"type": "string"},
                        "source": {"type": "string"},
                        "line": {"type": ["integer", "null"]},
                        "timestamp": {"type": "number"},
                    },
                },
            },
            "count": {"type": "integer"},
        },
        "required": ["entries", "count"],
        "additionalProperties": False,
    },
    "browser_net": {
        "type": "object",
        "properties": {
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "method": {"type": ["string", "null"]},
                        "status": {"type": ["integer", "null"]},
                        "duration_ms": {"type": ["number", "null"]},
                        "type": {"type": ["string", "null"]},
                        "failed": {"type": "boolean"},
                        "url": {"type": "string"},
                        "content_type": {"type": "string"},
                        "body_chars": {"type": "integer"},
                        "body_truncated": {"type": "boolean"},
                        "body_path": {"type": "string"},
                        "body": {"type": "string"},
                    },
                },
            },
            "count": {"type": "integer"},
        },
        "required": ["entries", "count"],
        "additionalProperties": False,
    },
}

EnsureBrowserFn = Callable[[], tuple[state.State, Path]]

_STEP_SAVE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "Save this step's output under this key",
}
_STEP_XY_SCHEMA: dict[str, Any] = {
    "oneOf": [
        {"type": "string", "description": "Coordinates as 'x,y'"},
        {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 2,
            "maxItems": 2,
            "description": "Viewport coordinates [x, y]",
        },
    ]
}


def _step_object(
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
) -> dict[str, Any]:
    """Build a pipeline step payload schema that also accepts a nested 'save'."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {**properties, "save": _STEP_SAVE_SCHEMA},
        "additionalProperties": False,
    }
    if required is not None:
        schema["required"] = required
    return schema


_RUN_STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "One action key (open, snap, click, upload, hover, fill, press, select, scroll, wait, "
        "eval, text, shot) plus an optional 'save' key."
    ),
    "properties": {
        "save": _STEP_SAVE_SCHEMA,
        "open": {
            "oneOf": [
                {"type": "string", "description": "URL to open"},
                _step_object(
                    {
                        "url": {"type": "string"},
                        "wait": {
                            "type": "string",
                            "enum": ["none", "domcontentloaded", "load", "networkidle"],
                        },
                        "timeout": {"type": "number"},
                        "snap": {"type": "boolean"},
                        "interactive": {"type": "boolean"},
                        "selector": {"type": "string"},
                        "max_depth": {"type": "integer"},
                        "stats": {"type": "boolean"},
                        "max_text": {"type": "integer"},
                        "vision_hints": {"type": "boolean"},
                        "redact": {"type": "string", "enum": ["sensitive", "all", "off"]},
                        "on_dialog": {"type": "string", "enum": ["accept", "dismiss"]},
                        "dialog_prompt": {"type": "string"},
                    },
                    required=["url"],
                ),
            ]
        },
        "snap": {
            "oneOf": [
                {"type": "boolean"},
                _step_object(
                    {
                        "interactive": {"type": "boolean"},
                        "all_refs": {"type": "boolean"},
                        "diff": {"type": "boolean"},
                        "selector": {"type": "string"},
                        "max_depth": {"type": "integer"},
                        "max_text": {"type": "integer"},
                        "urls": {"type": "boolean"},
                        "vision_hints": {"type": "boolean"},
                        "stats": {"type": "boolean"},
                        "redact": {"type": "string", "enum": ["sensitive", "all", "off"]},
                    }
                ),
            ]
        },
        "click": {
            "oneOf": [
                {"type": "string", "description": "Ref to click"},
                _step_object(
                    {
                        "ref": {"type": "string"},
                        "selector": {"type": "string"},
                        "xy": _STEP_XY_SCHEMA,
                        "role": {"type": "string"},
                        "text": {"type": "string"},
                        "button": {"type": "string", "enum": ["left", "right", "middle"]},
                        "double": {"type": "boolean"},
                        "wait_after": {"type": "number"},
                        "diff": {"type": "boolean"},
                        "on_dialog": {"type": "string", "enum": ["accept", "dismiss"]},
                        "dialog_prompt": {"type": "string"},
                        "upload": {
                            "oneOf": [
                                {"type": "string"},
                                {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "minItems": 1,
                                },
                            ]
                        },
                    }
                ),
            ]
        },
        "form": _step_object({"redact": {"type": "string", "enum": ["sensitive", "all", "off"]}}),
        "fill_form": _step_object(
            {
                "values": {"type": "object"},
                "fields": {"type": "object"},
                "diff": {"type": "boolean"},
                "redact": {"type": "string", "enum": ["sensitive", "all", "off"]},
            }
        ),
        "upload": _step_object(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "files": {
                    "oneOf": [
                        {"type": "string"},
                        {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                        },
                    ]
                },
                "wait_after": {"type": "number"},
                "diff": {"type": "boolean"},
            },
            required=["files"],
        ),
        "hover": {
            "oneOf": [
                {"type": "string", "description": "Ref to hover"},
                _step_object(
                    {
                        "ref": {"type": "string"},
                        "selector": {"type": "string"},
                        "xy": _STEP_XY_SCHEMA,
                        "role": {"type": "string"},
                        "text": {"type": "string"},
                        "diff": {"type": "boolean"},
                    }
                ),
            ]
        },
        "drag": _step_object(
            {
                "ref": {"type": "string"},
                "to_ref": {"type": "string"},
                "selector": {"type": "string"},
                "to_selector": {"type": "string"},
                "xy": _STEP_XY_SCHEMA,
                "to_xy": _STEP_XY_SCHEMA,
                "role": {"type": "string"},
                "text": {"type": "string"},
                "touch": {"type": "boolean"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "steps": {"type": "integer"},
                "duration_ms": {"type": "integer"},
                "wait_after": {"type": "number"},
                "diff": {"type": "boolean"},
            }
        ),
        "download": _step_object(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "xy": _STEP_XY_SCHEMA,
                "role": {"type": "string"},
                "text": {"type": "string"},
                "out": {"type": "string"},
                "timeout": {"type": "number"},
                "diff": {"type": "boolean"},
            }
        ),
        "fill": _step_object(
            {
                "value": {"type": "string"},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "xy": _STEP_XY_SCHEMA,
                "role": {"type": "string"},
                "text": {"type": "string"},
                "append": {"type": "boolean"},
                "delay_ms": {"type": "integer"},
                "submit": {"type": "boolean"},
                "diff": {"type": "boolean"},
                "on_dialog": {"type": "string", "enum": ["accept", "dismiss"]},
                "dialog_prompt": {"type": "string"},
            },
            required=["value"],
        ),
        "press": {
            "oneOf": [
                {"type": "string", "description": "Key chord to press"},
                _step_object(
                    {
                        "key": {"type": "string"},
                        "diff": {"type": "boolean"},
                        "on_dialog": {"type": "string", "enum": ["accept", "dismiss"]},
                        "dialog_prompt": {"type": "string"},
                    },
                    required=["key"],
                ),
            ]
        },
        "select": _step_object(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "role": {"type": "string"},
                "text": {"type": "string"},
                "value": {"type": "string"},
                "label": {"type": "string"},
                "index": {"type": "integer"},
                "diff": {"type": "boolean"},
            }
        ),
        "scroll": {
            "oneOf": [
                {"type": "string", "enum": ["down", "up", "left", "right", "into-view"]},
                _step_object(
                    {
                        "direction": {
                            "type": "string",
                            "enum": ["down", "up", "left", "right", "into-view"],
                        },
                        "amount": {"type": "integer"},
                        "ref": {"type": "string"},
                        "selector": {"type": "string"},
                        "text": {"type": "string"},
                        "xy": _STEP_XY_SCHEMA,
                        "touch": {"type": "boolean"},
                        "until_end": {"type": "boolean"},
                        "max_steps": {"type": "integer"},
                        "load_more": {"type": "string"},
                        "diff": {"type": "boolean"},
                    }
                ),
            ]
        },
        "wait": {
            "oneOf": [
                {"type": "number", "description": "Delay in milliseconds"},
                _step_object(
                    {
                        "text": {"type": "string"},
                        "selector": {"type": "string"},
                        "url": {"type": "string"},
                        "js": {"type": "string"},
                        "ms": {"type": "integer"},
                        "network_idle": {"type": "boolean"},
                        "gone": {"type": "boolean"},
                        "timeout": {"type": "number"},
                        "stable": {"type": "boolean"},
                        "stable_ms": {"type": "integer"},
                    }
                ),
            ]
        },
        "expect": _step_object(
            {
                "text": {"type": "string"},
                "selector": {"type": "string"},
                "count": {"type": "integer"},
                "visible": {"type": "boolean"},
                "gone": {"type": "boolean"},
                "value": {"type": "string"},
                "url": {"type": "string"},
                "title": {"type": "string"},
                "js": {"type": "string"},
                "console_errors": {"type": "boolean"},
                "net_failed": {"type": "boolean"},
                "timeout": {"type": "number"},
            }
        ),
        "eval": {
            "oneOf": [
                {"type": "string", "description": "JavaScript expression"},
                _step_object(
                    {
                        "expr": {"type": "string"},
                        "expression": {"type": "string"},
                        "await": {"type": "boolean"},
                    }
                ),
            ]
        },
        "text": {
            "oneOf": [
                {"type": "boolean"},
                {"type": "string", "description": "CSS selector"},
                _step_object(
                    {
                        "selector": {"type": "string"},
                        "markdown": {"type": "boolean"},
                    }
                ),
            ]
        },
        "shot": {
            "oneOf": [
                {"type": "string", "description": "Path to save the image"},
                _step_object(
                    {
                        "path": {"type": "string"},
                        "full_page": {"type": "boolean"},
                        "format": {"type": "string", "enum": ["png", "jpeg", "webp"]},
                        "quality": {"type": "integer"},
                        "som": {"type": "boolean"},
                        "selector": {"type": "string"},
                        "ref": {"type": "string"},
                    }
                ),
            ]
        },
    },
    "additionalProperties": False,
    "minProperties": 1,
}

# Classify the full set of supported arguments, including optional JS and file writes.
_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_DESTRUCTIVE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}

_ALL_TOOLS: list[dict[str, Any]] = [
    {
        "name": "browser_open",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Navigate to a URL (or open a new tab). Optionally return a compressed AX snapshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to open (e.g. https://example.com)"},
                "new_tab": {"type": "boolean", "description": "Open in a new tab (default false)"},
                "isolated": {
                    "type": "boolean",
                    "description": "Open in a fresh isolated BrowserContext (default false)",
                },
                "wait": {
                    "type": "string",
                    "enum": ["none", "domcontentloaded", "load", "networkidle"],
                    "description": "Wait condition after navigation (default load)",
                },
                "snap": {
                    "type": "boolean",
                    "description": "Include compressed AX snapshot (default true)",
                },
                "interactive": {
                    "type": "boolean",
                    "description": "Interactive elements only when snap=true",
                },
                "selector": {
                    "type": "string",
                    "description": "Scope snap output to CSS selector (supports >>> shadow)",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Limit snap tree depth when snap=true",
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
                "timeout": {"type": "number", "description": "Navigation timeout in seconds"},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_snap",
        "annotations": _READ_ONLY_ANNOTATIONS,
        "description": (
            "Capture a compressed accessibility tree snapshot with clickable [eN] refs, "
            "or an incremental diff vs the previous snapshot of the same scope."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "interactive": {"type": "boolean", "description": "Interactive controls only"},
                "diff": {"type": "boolean", "description": "Return diff vs previous snapshot"},
                "all_refs": {"type": "boolean", "description": "Assign [eN] refs to all nodes"},
                "selector": {
                    "type": "string",
                    "description": "Scope to a CSS selector (supports >>> shadow pierce)",
                },
                "max_depth": {"type": "integer", "description": "Maximum tree depth"},
                "max_text": {"type": "integer", "description": "Max chars per label (default 120)"},
                "urls": {"type": "boolean", "description": "Include link href URLs"},
                "stats": {"type": "boolean", "description": "Include compression stats"},
                "redact": {
                    "type": "string",
                    "enum": ["sensitive", "all", "off"],
                    "description": "Redact sensitive field values (default sensitive)",
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_act",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Interact using real CDP mouse/keyboard/touch input and return an incremental AX diff. "
            "Targets [eN] AX refs, [mN]/[cN] Set-of-Marks refs, CSS selectors, or [x,y]. "
            "Actions are click, dblclick, rightclick, download, upload, form, fill_form, hover, "
            "drag, fill, press, select, and scroll."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "click",
                        "dblclick",
                        "rightclick",
                        "download",
                        "upload",
                        "form",
                        "fill_form",
                        "hover",
                        "drag",
                        "fill",
                        "press",
                        "select",
                        "scroll",
                    ],
                    "description": "Interaction to perform",
                },
                "ref": {"type": "string", "description": "Cached ref (e.g. e1, m2, c1)"},
                "selector": {
                    "type": "string",
                    "description": "CSS selector (supports >>> shadow pierce)",
                },
                "xy": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "Viewport coordinates [x, y]",
                },
                "role": {
                    "type": "string",
                    "description": "Accessible role locator (e.g. button, textbox)",
                },
                "to_ref": {"type": "string", "description": "Destination ref for drag"},
                "to_selector": {
                    "type": "string",
                    "description": "Destination CSS selector for drag (supports >>> shadow)",
                },
                "to_xy": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "Destination viewport coordinates [x, y] for drag",
                },
                "touch": {
                    "type": "boolean",
                    "description": "Use touch events for drag or touch scroll swipe",
                },
                "steps": {"type": "integer", "description": "Drag move steps (default 10)"},
                "duration_ms": {
                    "type": "integer",
                    "description": "Drag duration in milliseconds (default 250)",
                },
                "value": {
                    "type": "string",
                    "description": "Required for fill; text to fill or option value for select",
                },
                "values": {
                    "type": "object",
                    "description": "Field map for fill_form, keyed by label/name/id/placeholder",
                },
                "redact": {
                    "type": "string",
                    "enum": ["sensitive", "all", "off"],
                    "description": "Redact sensitive field values (default sensitive)",
                },
                "label": {"type": "string", "description": "Visible option label for select"},
                "index": {"type": "integer", "description": "0-based option index for select"},
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "description": "Mouse button for drag (default left)",
                },
                "key": {"type": "string", "description": "Key chord for press (e.g. Control+a)"},
                "direction": {
                    "type": "string",
                    "enum": ["down", "up", "left", "right", "into-view"],
                    "description": "Scroll direction (default down)",
                },
                "amount": {"type": "integer", "description": "Scroll delta in px (default 500)"},
                "until_end": {
                    "type": "boolean",
                    "description": "Repeat scroll until metrics stop changing",
                },
                "max_steps": {
                    "type": "integer",
                    "description": "Max steps for scroll until_end/load_more (default 20)",
                },
                "load_more": {
                    "type": "string",
                    "description": "Visible text of a load-more control to click repeatedly",
                },
                "text": {
                    "type": "string",
                    "description": (
                        "Accessible name/text locator (optional with role), or visible text "
                        "for scroll direction='into-view'"
                    ),
                },
                "out": {
                    "type": "string",
                    "description": "Directory for download action (default instance downloads dir)",
                },
                "timeout": {
                    "type": "number",
                    "description": "Download timeout in seconds (default 15)",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": (
                        "Local file path(s) for upload, or to intercept a file chooser on click"
                    ),
                },
                "append": {
                    "type": "boolean",
                    "description": "Append without clearing for fill (uses focus if no target)",
                },
                "delay_ms": {"type": "integer", "description": "Per-char delay in ms for fill"},
                "submit": {"type": "boolean", "description": "Press Enter after fill"},
                "on_dialog": {
                    "type": "string",
                    "enum": ["accept", "dismiss"],
                    "description": "Auto-handle JS alert/confirm/prompt opened by click",
                },
                "prompt": {"type": "string", "description": "Response text for prompt() dialog"},
                "diff": {
                    "type": "boolean",
                    "description": (
                        "Return incremental AX diff (default true; scroll defaults to false)"
                    ),
                },
                "full": {"type": "boolean", "description": "Return full snapshot instead of diff"},
                "stats": {"type": "boolean", "description": "Append diff compression stats"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_text",
        "annotations": _READ_ONLY_ANNOTATIONS,
        "description": (
            "Extract clean visible text or lightweight structured Markdown from the page."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "Optional CSS selector"},
                "markdown": {"type": "boolean", "description": "Emit Markdown (default false)"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_eval",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": "Evaluate a JavaScript expression in the page and return JSON result.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "JavaScript expression"},
                "await_promise": {
                    "type": "boolean",
                    "description": "Await Promises (default true)",
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_wait",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Wait for visible text, a CSS selector, URL regex, JS predicate, network idle, or ms."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "selector": {"type": "string"},
                "url": {"type": "string", "description": "URL regular expression"},
                "js": {"type": "string", "description": "JavaScript predicate"},
                "ms": {"type": "integer", "description": "Fixed delay in milliseconds"},
                "network_idle": {
                    "type": "boolean",
                    "description": "Wait until in-flight network requests settle",
                },
                "stable": {
                    "type": "boolean",
                    "description": "Wait until DOM content/dimensions stay unchanged",
                },
                "stable_ms": {
                    "type": "integer",
                    "description": "DOM stability duration in ms (default 500)",
                },
                "gone": {"type": "boolean", "description": "Wait until condition becomes false"},
                "timeout": {"type": "number", "description": "Timeout in seconds (default 15)"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_shot",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Capture a screenshot. Pass som=true to draw temporary Set-of-Marks boxes "
            "(covers <canvas>, WebGL, cross-origin iframes, and open Shadow DOM) "
            "with clickable [mN]/[cN] refs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "som": {"type": "boolean", "description": "Draw Set-of-Marks overlay"},
                "max_marks": {"type": "integer", "description": "Max SoM boxes (default 120)"},
                "full_page": {"type": "boolean"},
                "ref": {"type": "string", "description": "Crop to cached element ref"},
                "selector": {"type": "string"},
                "format": {"type": "string", "enum": ["png", "jpeg", "webp"]},
                "quality": {"type": "integer", "description": "0-100 for jpeg/webp"},
                "path": {"type": "string", "description": "Optional path to save image file"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_tabs",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": "List, open, focus, close, or prune browser tabs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "new", "focus", "close", "prune"],
                    "description": "Tab operation (default list)",
                },
                "url": {"type": "string", "description": "URL for action=new"},
                "target": {"type": "string", "description": "Target for focus/close"},
                "keep": {"type": "integer", "description": "Max tabs to keep for prune"},
                "match": {"type": "string", "description": "Regex filter for prune"},
                "blank_only": {"type": "boolean"},
                "duplicates": {"type": "boolean"},
                "isolated": {
                    "type": "boolean",
                    "description": (
                        "For new: open in an isolated BrowserContext; "
                        "for prune: close isolated tabs and dispose empty isolated contexts"
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_run",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Run browser steps in order in one call. "
            'Add "save": "key" to a step to collect its output.'
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": _RUN_STEP_SCHEMA,
                    "minItems": 1,
                    "description": (
                        "Ordered list of step objects, "
                        'e.g. [{"open":"https://..."}, {"text":{"selector":"h1","save":"out"}}]'
                    ),
                },
                "stop_on_error": {"type": "boolean", "description": "Stop on error (default true)"},
                "diff": {"type": "boolean", "description": "Return AX diffs per action"},
                "isolated": {
                    "type": "boolean",
                    "description": "Run in a temporary isolated BrowserContext disposed on exit",
                },
                "artifacts": {
                    "type": "string",
                    "description": (
                        "Write failure artifacts (screenshot, snapshot, console, net, report) "
                        "to this directory"
                    ),
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_handoff",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
        "description": (
            "Ask a person to intervene in the live page (login, CAPTCHA, payment or other "
            "confirmation). Opens a loopback viewer showing the page and the message with a "
            "Done button, then waits until the person presses Done or the timeout expires."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "Instructions shown to the person in the viewer",
                },
                "timeout": {
                    "type": "number",
                    "description": (
                        "Seconds to wait for Done "
                        "(default 150; keep below your client's tool timeout)"
                    ),
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_console",
        "annotations": _READ_ONLY_ANNOTATIONS,
        "description": (
            "Read browser diagnostics: console messages, page errors, and failed resource logs. "
            "Returns the most recent entries as compact JSON."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Return the last N entries (default 50)",
                },
                "wait_ms": {
                    "type": "integer",
                    "description": "Collect live events for this long in ms (default 500)",
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_net",
        "annotations": _DESTRUCTIVE_ANNOTATIONS,
        "description": (
            "Read browser diagnostics: resource timings and fetch/XHR request history. "
            "Returns the most recent entries as compact JSON."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "failed": {
                    "type": "boolean",
                    "description": "Only failed requests (status >= 400 or network error)",
                },
                "type": {
                    "type": "string",
                    "description": "Filter by comma-separated resource types (e.g. fetch,xhr)",
                },
                "match": {
                    "type": "string",
                    "description": "Filter requests by URL regular expression",
                },
                "limit": {
                    "type": "integer",
                    "description": "Return the last N entries (default 50)",
                },
                "wait_ms": {
                    "type": "integer",
                    "description": "Collect live events for this long in ms (default 500)",
                },
                "body": {
                    "type": "boolean",
                    "description": "Include response bodies inline up to max_chars",
                },
                "out": {
                    "type": "string",
                    "description": "Write full response bodies to this directory",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Max inline body chars per entry (default 2000; 0 disables)",
                },
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "additionalProperties": False,
        },
    },
]

_SLIM_NAMES = frozenset({"browser_open", "browser_snap", "browser_act", "browser_run"})

# Slim mode trades per-parameter JSON Schema detail for a much smaller tool list.
# Action keys and value shapes stay validated; the server rejects unknown options
# through pipeline._STEP_KEYS so typos still fail with an actionable error.
_SLIM_RUN_STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "open": {"type": ["string", "object"]},
        "snap": {"type": ["boolean", "object"]},
        "click": {"type": ["string", "object"]},
        "download": {"type": "object"},
        "upload": {"type": "object"},
        "form": {"type": "object"},
        "fill_form": {"type": "object"},
        "hover": {"type": ["string", "object"]},
        "drag": {"type": "object"},
        "fill": {"type": "object"},
        "press": {"type": ["string", "object"]},
        "select": {"type": "object"},
        "scroll": {"type": ["string", "object"]},
        "wait": {"type": ["number", "object"]},
        "expect": {"type": "object"},
        "eval": {"type": ["string", "object"]},
        "text": {"type": ["boolean", "string", "object"]},
        "shot": {"type": ["string", "object"]},
        "save": {"type": "string"},
    },
    "additionalProperties": False,
    "minProperties": 1,
}


def _strip_descriptions(value: Any) -> Any:
    """Return a copy with every ``description`` key removed."""
    if isinstance(value, dict):
        return {
            key: _strip_descriptions(item) for key, item in value.items() if key != "description"
        }
    if isinstance(value, list):
        return [_strip_descriptions(item) for item in value]
    return value


def _slim_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Compact a tool definition for slim mode without touching the original."""
    slim = dict(tool)
    schema = slim.get("inputSchema")
    if not isinstance(schema, dict):
        return slim
    stripped = _strip_descriptions(schema)
    props = stripped.get("properties")
    if isinstance(props, dict):
        steps = props.get("steps")
        if isinstance(steps, dict) and isinstance(steps.get("items"), dict):
            steps["items"] = _strip_descriptions(_SLIM_RUN_STEP_SCHEMA)
    slim["inputSchema"] = stripped
    return slim


def tool_definitions(*, slim: bool = False) -> list[dict[str, Any]]:
    """Return MCP tool definitions (12 in native mode, 4 in slim mode)."""
    if slim:
        return [_slim_tool(tool) for tool in _ALL_TOOLS if tool["name"] in _SLIM_NAMES]
    tools: list[dict[str, Any]] = []
    for tool in _ALL_TOOLS:
        entry = dict(tool)
        schema = _OUTPUT_SCHEMAS.get(str(entry["name"]))
        if schema is not None:
            entry["outputSchema"] = schema
        tools.append(entry)
    return tools


def _parse_version(raw: str) -> tuple[int, ...]:
    """Parse a ``YYYY-MM-DD`` protocol version into a comparable tuple."""
    parts = raw.strip().split("-")
    if len(parts) != 3 or not all(
        len(part) == width and part.isdigit() for part, width in zip(parts, (4, 2, 2), strict=True)
    ):
        raise ValueError(f"invalid protocol version: {raw!r}")
    return tuple(int(part) for part in parts)


def _negotiate_protocol_version(requested: Any) -> str:
    """Negotiate the MCP protocol version from a client's ``initialize`` request."""
    if not isinstance(requested, str) or not requested.strip():
        return SUPPORTED_PROTOCOL_VERSION
    cleaned = requested.strip()
    if cleaned in SUPPORTED_PROTOCOL_VERSIONS:
        return cleaned
    try:
        if _parse_version(cleaned) >= _parse_version(LATEST_PROTOCOL_VERSION):
            return LATEST_PROTOCOL_VERSION
    except ValueError:
        pass
    return SUPPORTED_PROTOCOL_VERSION


def _diagnostic_entries(
    entries: list[dict[str, Any]], args: dict[str, Any]
) -> list[dict[str, Any]]:
    limit = max(0, int(args.get("limit", 50)))
    if limit:
        return entries[-limit:]
    return list(entries)


def _diagnostic_result(entries: list[dict[str, Any]], args: dict[str, Any]) -> dict[str, Any]:
    """Return compact JSON text plus ``structuredContent`` for diagnostic tools."""
    limited = _diagnostic_entries(entries, args)
    text = json.dumps(limited, ensure_ascii=False, separators=(",", ":"))
    return _text_result(text, structured={"entries": limited, "count": len(limited)})


def _text_result(
    text: str,
    *,
    is_error: bool = False,
    structured: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if structured is not None:
        out["structuredContent"] = structured
    if is_error:
        out["isError"] = True
    return out


def _error_response(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _parse_xy_arg(raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    if isinstance(raw, list) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    if isinstance(raw, str):
        return browser.parse_xy(raw)
    raise browser.BrowserError(f"invalid xy argument: {raw!r} (expected [x, y])")


def _validate_schema_value(name: str, key: str, value: Any, schema: dict[str, Any]) -> str | None:
    """Validate one top-level MCP tool parameter against its JSON Schema definition."""
    expected_type = schema.get("type")
    if expected_type == "boolean" and not isinstance(value, bool):
        return f"{name} '{key}' must be a boolean"
    if expected_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        return f"{name} '{key}' must be an integer"
    if expected_type == "number" and (
        isinstance(value, bool) or not isinstance(value, (int, float))
    ):
        return f"{name} '{key}' must be a number"
    if expected_type == "string" and not isinstance(value, str):
        return f"{name} '{key}' must be a string"
    if expected_type == "array":
        if not isinstance(value, list):
            return f"{name} '{key}' must be an array"
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if isinstance(min_items, int) and len(value) < min_items:
            return f"{name} '{key}' requires at least {min_items} item(s)"
        if isinstance(max_items, int) and len(value) > max_items:
            return f"{name} '{key}' allows at most {max_items} item(s)"
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            item_type = items_schema.get("type")
            if item_type == "number":
                for item in value:
                    if isinstance(item, bool) or not isinstance(item, (int, float)):
                        return f"{name} '{key}' items must be numbers"
            elif item_type == "string":
                for item in value:
                    if not isinstance(item, str):
                        return f"{name} '{key}' items must be strings"
    if "enum" in schema and value not in schema["enum"]:
        return f"{name} '{key}' must be one of {schema['enum']!r}, got {value!r}"
    return None


class NativeMCPServer:
    """Line-delimited JSON-RPC 2.0 MCP server operating over stdio."""

    def __init__(self, ensure_browser: EnsureBrowserFn, *, slim: bool = False) -> None:
        self._ensure_browser = ensure_browser
        self._slim = slim
        self._tools = tool_definitions(slim=slim)
        self._tool_names = {tool["name"] for tool in self._tools}
        self._tool_schemas = {
            str(tool["name"]): tool.get("inputSchema", {})
            for tool in self._tools
            if isinstance(tool.get("inputSchema"), dict)
        }
        # Set from the client's requested protocolVersion during initialize.
        self._client_protocol: str | None = None
        self._write_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[Any, threading.Event] = {}
        self._browser_lock = threading.Lock()
        self._browser_client: cdp.CDPClient | None = None
        self._browser_endpoint = ""

    def close(self) -> None:
        """Close any cached attached browser WebSocket connection."""
        with self._browser_lock:
            client = self._browser_client
            self._browser_client = None
            self._browser_endpoint = ""
        if client is not None:
            with contextlib.suppress(cdp.CDPError, OSError):
                client.close()

    def keep_browser_connection(self, endpoint: str, client: cdp.CDPClient) -> None:
        """Adopt the approved WebSocket from the first MCP attachment."""
        with self._browser_lock:
            old = self._browser_client
            self._browser_client = client
            self._browser_endpoint = endpoint
        if old is not None:
            old.close()

    def _get_ws_browser_client(
        self,
        st: state.State,
        directory: Path,
    ) -> cdp.CDPClient | None:
        if not (st.attached and st.ws_only and st.endpoint):
            if self._browser_client is not None:
                self.close()
            return None
        endpoint = st.endpoint
        with self._browser_lock:
            if (
                self._browser_client is not None
                and not self._browser_client.closed
                and self._browser_endpoint == endpoint
            ):
                return self._browser_client
            old = self._browser_client
            self._browser_client = None
            self._browser_endpoint = ""
            if old is not None:
                with contextlib.suppress(cdp.CDPError, OSError):
                    old.close()
            fresh = attach.connect_browser_ws(
                endpoint,
                instance_dir=directory,
                allow_prompt=True,
            )
            self._browser_client = fresh
            self._browser_endpoint = endpoint
            return fresh

    def _connect(
        self,
        args: dict[str, Any],
        *,
        new_tab: bool = False,
        isolated: bool = False,
    ) -> browser.BrowserPage:
        st, directory = self._ensure_browser()
        shared = self._get_ws_browser_client(st, directory)
        target_spec = str(args["target"]) if args.get("target") is not None else None
        kwargs: dict[str, Any] = {
            "bind": st.bind,
            "target_spec": target_spec,
            "instance_dir": directory,
            "new_tab": new_tab,
        }
        if shared is not None:
            kwargs["browser_client"] = shared
        if isolated:
            kwargs["isolated"] = True
        return browser.BrowserPage.connect(st.port, **kwargs)

    def _connect_ephemeral(self) -> contextlib.AbstractContextManager[browser.BrowserPage]:
        st, directory = self._ensure_browser()
        shared = self._get_ws_browser_client(st, directory)
        kwargs: dict[str, Any] = {
            "bind": st.bind,
            "instance_dir": directory,
        }
        if shared is not None:
            kwargs["browser_client"] = shared
        return browser.BrowserPage.connect_ephemeral(st.port, **kwargs)

    def _handle_act(self, page: browser.BrowserPage, args: dict[str, Any]) -> browser.ActionResult:
        action = str(args.get("action", "")).strip()
        ref = str(args["ref"]) if args.get("ref") is not None else None
        selector = str(args["selector"]) if args.get("selector") is not None else None
        role = str(args["role"]) if args.get("role") is not None else None
        locator_text = str(args["text"]) if args.get("text") is not None else None
        xy = _parse_xy_arg(args.get("xy"))
        diff = bool(args.get("diff", True))
        full = bool(args.get("full", False))
        stats = bool(args.get("stats", False))
        on_dialog = str(args["on_dialog"]) if args.get("on_dialog") is not None else None
        dialog_prompt = str(args["prompt"]) if args.get("prompt") is not None else None

        if action == "click":
            click_kwargs: dict[str, Any] = {
                "ref": ref,
                "selector": selector,
                "xy": xy,
                "role": role,
                "text": locator_text,
                "diff": diff,
                "full_snap": full,
                "stats": stats,
                "on_dialog": on_dialog,
                "dialog_prompt": dialog_prompt,
            }
            raw_files = args.get("files")
            if isinstance(raw_files, list):
                click_kwargs["upload_files"] = list(raw_files)
            return page.click(**click_kwargs)
        if action == "form":
            fields = page.form_fields(redact=str(args.get("redact", "sensitive")))
            return browser.ActionResult(
                summary=f"{len(fields)} form field(s)",
                diff=json.dumps(fields, ensure_ascii=False, indent=2),
                data={"fields": fields},
            )
        if action == "fill_form":
            values = args.get("values")
            if not isinstance(values, dict) or not values:
                raise browser.BrowserError(
                    "browser_act fill_form requires a non-empty 'values' object"
                )
            return page.fill_form(
                values,
                diff=diff,
                full_snap=full,
                stats=stats,
                redact=str(args.get("redact", "sensitive")),
            )
        if action == "download":
            return page.download(
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=locator_text,
                out_dir=(
                    Path(str(args["out"])).expanduser() if args.get("out") is not None else None
                ),
                timeout=float(args.get("timeout", 15.0)),
                diff=diff,
                full_snap=full,
                stats=stats,
            )
        if action == "upload":
            raw_files = args.get("files")
            if not isinstance(raw_files, list) or not raw_files:
                raise browser.BrowserError("browser_act upload requires non-empty 'files'")
            return page.upload(
                list(raw_files),
                ref=ref,
                selector=selector,
                diff=diff,
                full_snap=full,
                stats=stats,
            )
        if action == "dblclick":
            return page.click(
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=locator_text,
                double=True,
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "rightclick":
            return page.click(
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=locator_text,
                button="right",
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "hover":
            return page.hover(
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=locator_text,
                diff=diff,
                full_snap=full,
                stats=stats,
            )
        if action == "drag":
            return page.drag(
                ref=ref,
                to_ref=str(args["to_ref"]) if args.get("to_ref") is not None else None,
                selector=selector,
                to_selector=(
                    str(args["to_selector"]) if args.get("to_selector") is not None else None
                ),
                xy=xy,
                to_xy=_parse_xy_arg(args.get("to_xy")),
                role=role,
                text=locator_text,
                touch=bool(args.get("touch", False)),
                button=str(args.get("button", "left")),
                steps=int(args.get("steps", 10)),
                duration_ms=int(args.get("duration_ms", 250)),
                diff=diff,
                full_snap=full,
                stats=stats,
            )
        if action == "fill":
            if args.get("value") is None:
                raise browser.BrowserError("browser_act fill requires 'value'")
            return page.fill(
                str(args["value"]),
                ref=ref,
                selector=selector,
                xy=xy,
                role=role,
                text=locator_text,
                append=bool(args.get("append", False)),
                delay_ms=int(args["delay_ms"]) if args.get("delay_ms") is not None else 0,
                submit=bool(args.get("submit", False)),
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "press":
            return page.press(
                str(args["key"]),
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "select":
            return page.select(
                ref=ref,
                selector=selector,
                role=role,
                text=locator_text,
                value=str(args["value"]) if args.get("value") is not None else None,
                label=str(args["label"]) if args.get("label") is not None else None,
                index=int(args["index"]) if args.get("index") is not None else None,
                diff=diff,
                stats=stats,
            )
        if action == "scroll":
            scroll_kwargs: dict[str, Any] = {
                "direction": str(args.get("direction", "down")),
                "amount": int(args.get("amount", 500)),
                "ref": ref,
                "selector": selector,
                "xy": xy,
                "touch": bool(args.get("touch", False)),
                "diff": bool(args.get("diff", False)),
                "stats": stats,
                "until_end": bool(args.get("until_end", False)),
                "max_steps": int(args.get("max_steps", 20)),
                "load_more": (
                    str(args["load_more"]) if args.get("load_more") is not None else None
                ),
            }
            if args.get("text") is not None:
                scroll_kwargs["text"] = locator_text
            return page.scroll(**scroll_kwargs)
        raise browser.BrowserError(f"unknown browser_act action: {action!r}")

    def _handle_tabs(self, args: dict[str, Any]) -> dict[str, Any]:
        st, directory = self._ensure_browser()
        shared = self._get_ws_browser_client(st, directory)
        ws_only = shared is not None or (st.attached and st.ws_only)
        ws_kw: dict[str, Any] = {}
        if ws_only:
            ws_kw["instance_dir"] = directory
            if shared is not None:
                ws_kw["browser_client"] = shared
        action = str(args.get("action", "list"))
        active_id = state.get_active_target(directory)

        if action == "list":
            items = contexts.annotate_targets(
                targets.page_targets(st.port, bind=st.bind, **ws_kw),
                st.port,
                bind=st.bind,
                **ws_kw,
            )
            if not items:
                return _text_result("no open tabs", structured={"action": "list", "tabs": []})
            lines = []
            tabs_data = []
            for idx, item in enumerate(items):
                tid = str(item.get("id", ""))
                mark = "*" if tid == active_id else " "
                title = str(item.get("title", "")).strip()
                url = str(item.get("url", ""))
                is_isolated = bool(item.get("isolated"))
                ctx_id = str(item.get("browserContextId") or "")
                iso_tag = "[isolated] " if is_isolated else ""
                suffix = f" | {title}" if title else ""
                lines.append(f"{mark} [{idx}] {tid[:8]} {iso_tag}{url}{suffix}")
                entry: dict[str, Any] = {
                    "index": idx,
                    "id": tid,
                    "url": url,
                    "title": title,
                    "active": tid == active_id,
                }
                if is_isolated:
                    entry["isolated"] = True
                    if ctx_id:
                        entry["context"] = ctx_id
                tabs_data.append(entry)
            return _text_result(
                "\n".join(lines),
                structured={"action": "list", "tabs": tabs_data},
            )

        if action == "new":
            url = targets.normalize_url(str(args.get("url", "about:blank")))
            isolated = bool(args.get("isolated", False))
            if isolated:
                created = contexts.create_isolated_target(st.port, url, bind=st.bind, **ws_kw)
            elif ws_only:
                created = targets.create_target(st.port, url, bind=st.bind, **ws_kw)
            else:
                created = server.new_target(st.port, url, bind=st.bind)
            if url != "about:blank" and (ws_only or created.get("webSocketDebuggerUrl")):
                created = browser.wait_for_target_ready(
                    st.port,
                    created,
                    bind=st.bind,
                    **ws_kw,
                )
            tid = str(created.get("id", ""))
            raw_url = created.get("url")
            resolved_url = str(raw_url) if raw_url is not None else url
            if tid:
                state.set_active_target(directory, tid)
            structured: dict[str, Any] = {"action": "new", "id": tid, "url": resolved_url}
            iso_tag = ""
            if isolated:
                iso_tag = "[isolated] "
                structured["isolated"] = True
                ctx_id = str(created.get("browserContextId") or "")
                if ctx_id:
                    structured["context"] = ctx_id
            return _text_result(
                f"opened tab {tid[:8]} {iso_tag}{resolved_url}",
                structured=structured,
            )

        if action == "focus":
            items = targets.page_targets(st.port, bind=st.bind, **ws_kw)
            chosen = targets.match_target(items, str(args["target"]))
            tid = str(chosen.get("id", ""))
            url = str(chosen.get("url", ""))
            if ws_only:
                targets.activate_target(st.port, tid, bind=st.bind, **ws_kw)
            else:
                server.activate_target(st.port, tid, bind=st.bind)
            state.set_active_target(directory, tid)
            return _text_result(
                f"focused {tid[:8]} {url}",
                structured={"action": "focus", "id": tid, "url": url},
            )

        if action == "close":
            items = contexts.annotate_targets(
                targets.page_targets(st.port, bind=st.bind, **ws_kw),
                st.port,
                bind=st.bind,
                **ws_kw,
            )
            chosen = targets.match_target(items, str(args["target"]))
            tid = str(chosen.get("id", ""))
            url = str(chosen.get("url", ""))
            closed_ok = (
                targets.close_target(st.port, tid, bind=st.bind, **ws_kw)
                if ws_only
                else server.close_target(st.port, tid, bind=st.bind)
            ) is not False
            disposed_contexts: list[str] = []
            if closed_ok:
                snapshot.clear_cached_snapshot(directory, tid)
                if tid == active_id:
                    state.set_active_target(directory, None)
                ctx_id = str(chosen.get("browserContextId") or "")
                if chosen.get("isolated") and ctx_id:
                    disposed_contexts = contexts.dispose_empty_contexts(
                        st.port,
                        bind=st.bind,
                        candidate_ids={ctx_id},
                        closed_target_ids={tid},
                        **ws_kw,
                    )
            structured = {"action": "close", "id": tid, "url": url}
            suffix = ""
            if disposed_contexts:
                structured["disposed_contexts"] = len(disposed_contexts)
                suffix = f" (disposed {len(disposed_contexts)} isolated context(s))"
            return _text_result(
                f"closed {tid[:8]} {url}{suffix}",
                structured=structured,
            )

        if action == "prune":
            items = contexts.annotate_targets(
                targets.page_targets(st.port, bind=st.bind, **ws_kw),
                st.port,
                bind=st.bind,
                **ws_kw,
            )
            isolated_only = bool(args.get("isolated", False))
            prune_kwargs: dict[str, Any] = {
                "active_id": active_id,
                "keep": int(args["keep"]) if args.get("keep") is not None else None,
                "match_pattern": str(args["match"]) if args.get("match") is not None else None,
                "blank_only": bool(args.get("blank_only", False)),
                "duplicates": bool(args.get("duplicates", False)),
            }
            if isolated_only:
                prune_kwargs["isolated_only"] = True
            victims = targets.select_targets_to_prune(items, **prune_kwargs)
            closed_ids: set[str] = set()
            affected_contexts: set[str] = set()
            for item in victims:
                tid = str(item.get("id", ""))
                closed_item = (
                    targets.close_target(st.port, tid, bind=st.bind, **ws_kw)
                    if ws_only
                    else server.close_target(st.port, tid, bind=st.bind)
                )
                if closed_item is False:
                    continue
                closed_ids.add(tid)
                snapshot.clear_cached_snapshot(directory, tid)
                if tid == active_id:
                    state.set_active_target(directory, None)
                ctx_id = str(item.get("browserContextId") or "")
                if item.get("isolated") and ctx_id:
                    affected_contexts.add(ctx_id)
            disposed_contexts = []
            if isolated_only:
                disposed_contexts = contexts.dispose_empty_contexts(
                    st.port,
                    bind=st.bind,
                    candidate_ids=None,
                    closed_target_ids=closed_ids,
                    **ws_kw,
                )
            elif affected_contexts:
                disposed_contexts = contexts.dispose_empty_contexts(
                    st.port,
                    bind=st.bind,
                    candidate_ids=affected_contexts,
                    closed_target_ids=closed_ids,
                    **ws_kw,
                )
            structured = {"action": "prune", "closed": len(closed_ids)}
            msg = f"pruned {len(closed_ids)} tab(s)"
            if disposed_contexts:
                structured["disposed_contexts"] = len(disposed_contexts)
                msg = f"{msg}, disposed {len(disposed_contexts)} isolated context(s)"
            return _text_result(msg, structured=structured)

        raise browser.BrowserError(f"unknown browser_tabs action: {action!r}")

    def _call_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[float, float, str], None] | None = None,
    ) -> dict[str, Any]:
        result = self._dispatch_tool(
            name,
            args,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )
        if not self._structured_output_enabled():
            result.pop("structuredContent", None)
        return result

    def _dispatch_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[float, float, str], None] | None = None,
    ) -> dict[str, Any]:
        if name not in self._tool_names:
            return _text_result(f"unknown tool: {name!r}", is_error=True)

        if name == "browser_tabs":
            return self._handle_tabs(args)

        if name == "browser_open":
            isolated = bool(args.get("isolated", False))
            with self._connect(
                args,
                new_tab=bool(args.get("new_tab", False)),
                isolated=isolated,
            ) as page:
                try:
                    open_kwargs: dict[str, Any] = {
                        "wait": str(args.get("wait", "load")),
                        "timeout": float(args.get("timeout", 30.0)),
                        "snap_after": bool(args.get("snap", True)),
                        "interactive": bool(args.get("interactive", False)),
                    }
                    if args.get("selector") is not None:
                        open_kwargs["selector"] = str(args["selector"])
                    if args.get("max_depth") is not None:
                        open_kwargs["max_depth"] = int(args["max_depth"])
                    res = page.open(str(args["url"]), **open_kwargs)
                except BaseException:
                    if isolated:
                        page.discard_isolated()
                    raise
                pending_notice = profile_auth.pending_login_notice(
                    getattr(page, "instance_dir", None)
                )
            text = res.format_text()
            if pending_notice:
                text = f"{text}\n{pending_notice}"
            return _text_result(text)

        if name == "browser_snap":
            diff_mode = bool(args.get("diff", False))
            with self._connect(args) as page:
                snap_obj, text = page.snap(
                    interactive=bool(args.get("interactive", False)),
                    all_refs=bool(args.get("all_refs", False)),
                    diff=diff_mode,
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
                    max_depth=int(args["max_depth"]) if args.get("max_depth") is not None else None,
                    max_text=int(args.get("max_text", 120)),
                    include_urls=bool(args.get("urls", False)),
                    stats=bool(args.get("stats", False)),
                    redact=str(args.get("redact", "sensitive")),
                )
                auth = page.auth_state()
                pending_notice = profile_auth.pending_login_notice(
                    getattr(page, "instance_dir", None)
                )
            notice = browser.format_auth_notice(auth)
            if notice:
                text = f"{text}\n{notice}"
            if pending_notice:
                text = f"{text}\n{pending_notice}"
            return _text_result(
                text,
                structured={
                    "url": snap_obj.url,
                    "title": snap_obj.title,
                    "scope": snap_obj.scope,
                    "diff": diff_mode,
                    "node_count": len(snap_obj.nodes),
                    "ref_count": snap_obj.ref_count(),
                    "auth_required": bool(auth and auth.get("required")),
                    "snapshot": text,
                },
            )

        if name == "browser_act":
            with self._connect(args) as page:
                res = self._handle_act(page, args)
            return _text_result(res.format_text())

        if name == "browser_handoff":
            message = str(args.get("message", "")).strip()
            timeout = float(args.get("timeout", DEFAULT_MCP_HANDOFF_TIMEOUT))
            target_spec = str(args["target"]) if args.get("target") is not None else None
            st, directory = self._ensure_browser()

            def _ready(url: str, _handoff: viewer.Handoff) -> None:
                print(f"chrome-cdp viewer: {url}", file=sys.stderr, flush=True)

            outcome = viewer.run_handoff(
                st.port,
                st.bind,
                directory,
                message=message,
                target_spec=target_spec,
                timeout=timeout,
                on_viewer_ready=_ready,
                open_viewer=True,
                bring_to_front=not st.headless,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
            if outcome.status == "done":
                return _text_result(f"handoff completed\nviewer: {outcome.viewer_url}")
            return _text_result(outcome.error or f"handoff {outcome.status}", is_error=True)

        if name == "browser_console":
            with self._connect(args) as page:
                entries = page.console_logs(wait_ms=int(args.get("wait_ms", 500)))
            return _diagnostic_result(entries, args)

        if name == "browser_net":
            net_kwargs: dict[str, Any] = {
                "wait_ms": int(args.get("wait_ms", 500)),
                "failed_only": bool(args.get("failed", False)),
            }
            if args.get("type") is not None:
                net_kwargs["types"] = str(args["type"])
            if args.get("match") is not None:
                net_kwargs["match"] = str(args["match"])
            body_out = Path(str(args["out"])).expanduser() if args.get("out") is not None else None
            if args.get("body") or body_out is not None:
                net_kwargs["include_bodies"] = True
                net_kwargs["body_out_dir"] = body_out
                net_kwargs["max_body_chars"] = int(args.get("max_chars", 2000))
            with self._connect(args) as page:
                entries = page.net_logs(**net_kwargs)
            return _diagnostic_result(entries, args)

        if name == "browser_text":
            with self._connect(args) as page:
                out = page.text(
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
                    markdown=bool(args.get("markdown", False)),
                )
            return _text_result(out)

        if name == "browser_eval":
            with self._connect(args) as page:
                val = page.eval_js(
                    str(args["expression"]),
                    await_promise=bool(args.get("await_promise", True)),
                )
            if isinstance(val, str):
                return _text_result(val)
            return _text_result(json.dumps(val, ensure_ascii=False, indent=2))

        if name == "browser_wait":
            wait_kwargs: dict[str, Any] = {
                "text": str(args["text"]) if args.get("text") is not None else None,
                "selector": str(args["selector"]) if args.get("selector") is not None else None,
                "url": str(args["url"]) if args.get("url") is not None else None,
                "js": str(args["js"]) if args.get("js") is not None else None,
                "ms": int(args["ms"]) if args.get("ms") is not None else None,
                "gone": bool(args.get("gone", False)),
                "timeout": float(args.get("timeout", 15.0)),
                "stable": bool(args.get("stable", False)),
                "stable_ms": int(args.get("stable_ms", 500)),
            }
            if args.get("network_idle"):
                wait_kwargs["network_idle"] = True
            with self._connect(args) as page:
                res = page.wait(**wait_kwargs)
            return _text_result(res.summary)

        if name == "browser_shot":
            shot_path = Path(str(args["path"])).expanduser() if args.get("path") else None
            raw_fmt = str(args["format"]) if args.get("format") is not None else None
            with self._connect(args) as page:
                sres = page.shot(
                    shot_path,
                    full_page=bool(args.get("full_page", False)),
                    fmt=raw_fmt,
                    quality=int(args["quality"]) if args.get("quality") is not None else None,
                    som=bool(args.get("som", False)),
                    max_marks=int(args.get("max_marks", 120)),
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
                    ref=str(args["ref"]) if args.get("ref") is not None else None,
                )
            content: list[dict[str, Any]] = [
                {"type": "image", "data": sres.base64_data, "mimeType": sres.mime_type}
            ]
            legend = sres.format_legend()
            if legend:
                content.append({"type": "text", "text": legend})
            elif shot_path is not None:
                content.append({"type": "text", "text": f"saved {shot_path}"})
            return {"content": content}

        if name == "browser_run":
            steps = args.get("steps")
            if not isinstance(steps, list):
                raise browser.BrowserError("browser_run requires a 'steps' array")
            page_cm: contextlib.AbstractContextManager[browser.BrowserPage] = (
                self._connect_ephemeral()
                if bool(args.get("isolated", False))
                else self._connect(args)
            )
            with page_cm as page:
                report = pipeline.run_pipeline(
                    page,
                    steps,
                    stop_on_error=bool(args.get("stop_on_error", True)),
                    default_diff=bool(args.get("diff", False)),
                    artifact_dir=(
                        Path(str(args["artifacts"])).expanduser()
                        if args.get("artifacts") is not None
                        else None
                    ),
                )
            return _text_result(
                json.dumps(report, ensure_ascii=False, indent=2),
                is_error=not report["ok"],
                structured=report,
            )

        return _text_result(f"unknown tool: {name!r}", is_error=True)

    @staticmethod
    def _has_target(args: dict[str, Any]) -> bool:
        return any(args.get(key) is not None for key in ("ref", "selector", "xy"))

    @staticmethod
    def _has_semantic_target(args: dict[str, Any]) -> bool:
        return any(args.get(key) is not None for key in ("role", "text"))

    @staticmethod
    def _has_drag_dest(args: dict[str, Any]) -> bool:
        return any(args.get(key) is not None for key in ("to_ref", "to_selector", "to_xy"))

    def _validate_tool_arguments(self, name: str, args: dict[str, Any]) -> str | None:
        """Return an error message when required tool arguments are missing or invalid."""
        schema = self._tool_schemas.get(name, {})
        props = schema.get("properties")
        if isinstance(props, dict):
            if schema.get("additionalProperties") is False:
                unknown = sorted(set(args) - set(props))
                if unknown:
                    names = ", ".join(repr(item) for item in unknown)
                    return f"{name} received unknown parameter(s): {names}"
            for key, value in args.items():
                prop_schema = props.get(key)
                if not isinstance(prop_schema, dict):
                    continue
                err = _validate_schema_value(name, key, value, prop_schema)
                if err is not None:
                    return err

        if name == "browser_open":
            url = args.get("url")
            if not isinstance(url, str) or not url.strip():
                return "browser_open requires 'url'"
            isolated = args.get("isolated")
            if isolated is not None and not isinstance(isolated, bool):
                return "browser_open 'isolated' must be a boolean"
            if isolated is True and args.get("target") is not None:
                return "browser_open cannot combine 'isolated' with 'target'"
        elif name == "browser_eval":
            if not isinstance(args.get("expression"), str):
                return "browser_eval requires 'expression'"
        elif name == "browser_run":
            steps = args.get("steps")
            if not isinstance(steps, list) or not steps:
                return "browser_run requires a non-empty 'steps' array"
            isolated = args.get("isolated")
            if isolated is not None and not isinstance(isolated, bool):
                return "browser_run 'isolated' must be a boolean"
            if isolated is True and args.get("target") is not None:
                return "browser_run cannot combine 'isolated' with 'target'"
        elif name == "browser_act":
            raw_action = args.get("action")
            if not isinstance(raw_action, str) or not raw_action.strip():
                return "browser_act requires 'action'"
            action = raw_action.strip()
            if args.get("files") is not None and action not in ("click", "upload"):
                return f"browser_act {action} does not support 'files'"
            if isinstance(args.get("role"), str) and not args["role"].strip():
                return "browser_act 'role' cannot be empty"
            if isinstance(args.get("text"), str) and not args["text"].strip():
                return "browser_act 'text' cannot be empty"
            semantic_actions = (
                "click",
                "dblclick",
                "rightclick",
                "hover",
                "download",
                "drag",
                "fill",
                "select",
            )
            if args.get("role") is not None and action not in semantic_actions:
                return f"browser_act {action} does not support 'role'"
            if args.get("text") is not None and action not in (*semantic_actions, "scroll"):
                return f"browser_act {action} does not support 'text'"

            if action in ("click", "dblclick", "rightclick", "hover", "download"):
                if self._has_target(args) and self._has_semantic_target(args):
                    return (
                        f"browser_act {action} cannot combine semantic locator (role/text) "
                        "with ref, selector, or xy"
                    )
                if not self._has_target(args) and not self._has_semantic_target(args):
                    return (
                        f"browser_act {action} requires a target (ref, selector, xy, role, or text)"
                    )
                if action == "download" and args.get("timeout") is not None:
                    dl_timeout = args["timeout"]
                    if (
                        isinstance(dl_timeout, bool)
                        or not isinstance(dl_timeout, (int, float))
                        or not math.isfinite(float(dl_timeout))
                        or float(dl_timeout) <= 0
                    ):
                        return "browser_act download 'timeout' must be a positive number"
            elif action == "drag":
                if self._has_target(args) and self._has_semantic_target(args):
                    return (
                        "browser_act drag cannot combine semantic locator (role/text) "
                        "with ref, selector, or xy"
                    )
                if not self._has_target(args) and not self._has_semantic_target(args):
                    return (
                        "browser_act drag requires a source target "
                        "(ref, selector, xy, role, or text)"
                    )
                if not self._has_drag_dest(args):
                    return "browser_act drag requires a destination (to_ref, to_selector, or to_xy)"
                if args.get("steps") is not None and (
                    isinstance(args["steps"], bool) or int(args["steps"]) < 1
                ):
                    return "browser_act drag 'steps' must be at least 1"
                if args.get("duration_ms") is not None and (
                    isinstance(args["duration_ms"], bool) or int(args["duration_ms"]) < 0
                ):
                    return "browser_act drag 'duration_ms' must be non-negative"
            elif action == "form":
                pass
            elif action == "fill_form":
                values = args.get("values")
                if not isinstance(values, dict) or not values:
                    return "browser_act fill_form requires a non-empty 'values' object"
            elif action == "fill":
                if args.get("value") is None:
                    if args.get("text") is not None:
                        return (
                            "browser_act fill requires 'value' "
                            "(use 'value' for the text to enter; "
                            "'text' is only for semantic targeting)"
                        )
                    return "browser_act fill requires 'value'"
                if self._has_target(args) and self._has_semantic_target(args):
                    return (
                        "browser_act fill cannot combine semantic locator (role/text) "
                        "with ref, selector, or xy"
                    )
                if (
                    not self._has_target(args)
                    and not self._has_semantic_target(args)
                    and not args.get("append")
                ):
                    return (
                        "browser_act fill requires a target "
                        "(ref, selector, xy, role, or text) or 'append'"
                    )
            elif action == "press":
                pressed_key = args.get("key")
                if not isinstance(pressed_key, str) or not pressed_key:
                    return "browser_act press requires 'key'"
            elif action == "select":
                has_select_target = isinstance(args.get("ref"), str) or isinstance(
                    args.get("selector"), str
                )
                if args.get("xy") is not None:
                    return "browser_act select does not support 'xy'"
                if has_select_target and self._has_semantic_target(args):
                    return (
                        "browser_act select cannot combine semantic locator (role/text) "
                        "with ref or selector"
                    )
                if not has_select_target and not self._has_semantic_target(args):
                    return "browser_act select requires 'ref', 'selector', 'role', or 'text'"
                if all(args.get(key) is None for key in ("value", "label", "index")):
                    return "browser_act select requires 'value', 'label', or 'index'"
            elif action == "upload":
                if not isinstance(args.get("ref"), str) and not isinstance(
                    args.get("selector"), str
                ):
                    return "browser_act upload requires 'ref' or 'selector'"
                files = args.get("files")
                if not isinstance(files, list) or not files:
                    return "browser_act upload requires a non-empty 'files' array"
            elif action == "scroll":
                direction = args.get("direction")
                if direction is not None and direction not in (
                    "down",
                    "up",
                    "left",
                    "right",
                    "into-view",
                ):
                    return f"unknown browser_act scroll direction: {direction!r}"
                if args.get("text") is not None:
                    if direction != "into-view":
                        return "browser_act scroll 'text' requires direction='into-view'"
                    if self._has_target(args):
                        return "browser_act scroll cannot combine 'text' with ref, selector, or xy"
            else:
                return f"unknown browser_act action: {action!r}"
        elif name == "browser_shot":
            if args.get("ref") is not None and args.get("selector") is not None:
                return "browser_shot cannot combine 'ref' with 'selector'"
            if args.get("full_page") is True and (
                args.get("ref") is not None or args.get("selector") is not None
            ):
                return "browser_shot cannot combine 'full_page' with 'ref' or 'selector'"
            if args.get("quality") is not None:
                q = args["quality"]
                if isinstance(q, bool) or not isinstance(q, int) or not (0 <= q <= 100):
                    return "browser_shot 'quality' must be an integer between 0 and 100"
        elif name == "browser_handoff":
            message = args.get("message")
            if not isinstance(message, str) or not message.strip():
                return "browser_handoff requires a non-empty 'message'"
            timeout = args.get("timeout")
            if timeout is not None and (
                isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or not math.isfinite(float(timeout))
                or float(timeout) <= 0
            ):
                return "browser_handoff 'timeout' must be a positive number"
            if args.get("target") is not None and not isinstance(args.get("target"), str):
                return "browser_handoff 'target' must be a string"
        elif name == "browser_tabs":
            action = args.get("action", "list")
            if not isinstance(action, str):
                return "browser_tabs 'action' must be a string"
            if action in ("focus", "close") and not isinstance(args.get("target"), str):
                return f"browser_tabs {action} requires 'target'"
            if action not in ("list", "new", "focus", "close", "prune"):
                return f"unknown browser_tabs action: {action!r}"
            isolated = args.get("isolated")
            if isolated is not None and not isinstance(isolated, bool):
                return "browser_tabs 'isolated' must be a boolean"
            if isolated is True and action not in ("new", "prune"):
                return f"browser_tabs {action} does not support 'isolated'"
        return None

    def _handle_tools_call(
        self,
        msg_id: Any,
        params: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[float, float, str], None] | None = None,
    ) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or tool_name not in self._tool_names:
            return _error_response(msg_id, -32602, f"Invalid params: unknown tool {tool_name!r}")

        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error_response(msg_id, -32602, "Invalid params: arguments must be an object")

        invalid = self._validate_tool_arguments(tool_name, arguments)
        if invalid is not None:
            return _error_response(msg_id, -32602, f"Invalid params: {invalid}")

        try:
            if cancel_event is None and on_progress is None:
                result = self._call_tool(tool_name, arguments)
            else:
                result = self._call_tool(
                    tool_name,
                    arguments,
                    cancel_event=cancel_event,
                    on_progress=on_progress,
                )
        except (
            browser.BrowserError,
            targets.TargetError,
            cdp.CDPError,
            server.ServerError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            if isinstance(exc, (cdp.CDPConnectionClosed, OSError)):
                self.close()
            result = _text_result(str(exc), is_error=True)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _structured_output_enabled(self) -> bool:
        """Return True when a non-slim client negotiated MCP 2025-06-18 or later."""
        if self._slim:
            return False
        version = self._client_protocol
        if not version:
            return False
        try:
            return _parse_version(version) >= _parse_version(STRUCTURED_OUTPUT_VERSION)
        except ValueError:
            return False

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request or notification."""
        is_notification = "id" not in msg
        msg_id = msg.get("id")

        if msg.get("jsonrpc") != "2.0":
            if is_notification:
                return None
            return _error_response(msg_id, -32600, "Invalid Request: jsonrpc must be '2.0'")

        method = msg.get("method")
        if not isinstance(method, str):
            if is_notification:
                return None
            return _error_response(msg_id, -32600, "Invalid Request: missing method")

        raw_params = msg.get("params")
        if raw_params is not None and not isinstance(raw_params, dict):
            if is_notification:
                return None
            return _error_response(msg_id, -32602, "Invalid params: params must be an object")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        reply: dict[str, Any] | None
        if method == "notifications/cancelled":
            request_id = params.get("requestId")
            if isinstance(request_id, (str, int)):
                with self._cancel_lock:
                    cancel_ev = self._cancel_events.get(request_id)
                if cancel_ev is not None:
                    cancel_ev.set()
            reply = (
                None
                if is_notification
                else _error_response(msg_id, -32601, f"Method not found: {method}")
            )
        elif method.startswith("notifications/"):
            reply = (
                None
                if is_notification
                else _error_response(msg_id, -32601, f"Method not found: {method}")
            )
        elif method == "initialize":
            negotiated = _negotiate_protocol_version(params.get("protocolVersion"))
            self._client_protocol = negotiated
            reply = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "chrome-cdp-native-slim" if self._slim else "chrome-cdp-native",
                        "version": __version__,
                    },
                    "instructions": guide.MCP_INSTRUCTIONS,
                },
            }
        elif method == "ping":
            reply = {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        elif method == "tools/list":
            reply = {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self._tools}}
        elif method == "resources/list":
            reply = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "resources": [
                        {
                            "uri": guide.GUIDE_RESOURCE_URI,
                            "name": "core",
                            "description": "chrome-cdp agent workflow guide",
                            "mimeType": "text/markdown",
                        }
                    ]
                },
            }
        elif method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                reply = _error_response(msg_id, -32602, "Invalid params: 'uri' is required")
            elif uri != guide.GUIDE_RESOURCE_URI:
                reply = _error_response(msg_id, -32002, f"Resource not found: {uri}")
            else:
                reply = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "contents": [
                            {
                                "uri": guide.GUIDE_RESOURCE_URI,
                                "mimeType": "text/markdown",
                                "text": guide.CORE_GUIDE,
                            }
                        ]
                    },
                }
        elif method == "prompts/list":
            reply = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "prompts": [
                        {
                            "name": guide.GUIDE_PROMPT_NAME,
                            "description": "chrome-cdp agent workflow guide",
                            "arguments": [],
                        }
                    ]
                },
            }
        elif method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                reply = _error_response(msg_id, -32602, "Invalid params: 'name' is required")
            elif name != guide.GUIDE_PROMPT_NAME:
                reply = _error_response(msg_id, -32602, f"Unknown prompt: {name}")
            else:
                reply = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "description": "chrome-cdp agent workflow guide",
                        "messages": [
                            {
                                "role": "user",
                                "content": {"type": "text", "text": guide.CORE_GUIDE},
                            }
                        ],
                    },
                }
        elif method == "tools/call":
            reply = self._handle_tools_call(msg_id, params)
        else:
            reply = _error_response(msg_id, -32601, f"Method not found: {method}")

        if is_notification:
            return None
        return reply

    def _write_reply(self, out_stream: TextIO, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n"
        with self._write_lock:
            out_stream.write(line)
            out_stream.flush()

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """Run the newline-delimited JSON-RPC stdio loop until EOF."""
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        workers: list[threading.Thread] = []
        try:
            for raw_line in in_stream:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    self._write_reply(
                        out_stream,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": f"Parse error: {exc}"},
                        },
                    )
                    continue
                if not isinstance(msg, dict):
                    self._write_reply(
                        out_stream,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32600, "message": "Invalid Request"},
                        },
                    )
                    continue

                if (
                    msg.get("jsonrpc") == "2.0"
                    and msg.get("method") == "tools/call"
                    and "id" in msg
                    and isinstance(msg.get("params"), dict)
                    and msg["params"].get("name") == "browser_handoff"
                    and "browser_handoff" in self._tool_names
                ):
                    msg_id = msg.get("id")
                    params = msg["params"]
                    meta = params.get("_meta")
                    progress_token = meta.get("progressToken") if isinstance(meta, dict) else None
                    cancel_event = threading.Event()
                    if isinstance(msg_id, (str, int)):
                        with self._cancel_lock:
                            self._cancel_events[msg_id] = cancel_event

                    def _make_progress(
                        token: Any,
                    ) -> Callable[[float, float, str], None] | None:
                        if token is None:
                            return None

                        def _emit(elapsed: float, total: float, text: str) -> None:
                            self._write_reply(
                                out_stream,
                                {
                                    "jsonrpc": "2.0",
                                    "method": "notifications/progress",
                                    "params": {
                                        "progressToken": token,
                                        "progress": round(elapsed, 1),
                                        "total": total,
                                        "message": text,
                                    },
                                },
                            )

                        return _emit

                    on_progress = _make_progress(progress_token)

                    def _run_handoff_worker(
                        req_id: Any = msg_id,
                        req_params: dict[str, Any] = params,
                        ev: threading.Event = cancel_event,
                        progress_cb: Callable[[float, float, str], None] | None = on_progress,
                    ) -> None:
                        try:
                            worker_reply = self._handle_tools_call(
                                req_id,
                                req_params,
                                cancel_event=ev,
                                on_progress=progress_cb,
                            )
                        finally:
                            if isinstance(req_id, (str, int)):
                                with self._cancel_lock:
                                    if self._cancel_events.get(req_id) is ev:
                                        del self._cancel_events[req_id]
                        if not ev.is_set():
                            self._write_reply(out_stream, worker_reply)

                    worker = threading.Thread(
                        target=_run_handoff_worker,
                        name="chrome-cdp-mcp-handoff",
                        daemon=True,
                    )
                    workers = [t for t in workers if t.is_alive()]
                    workers.append(worker)
                    worker.start()
                    continue

                reply = self.handle_message(msg)
                if reply is not None:
                    self._write_reply(out_stream, reply)
        finally:
            for worker in workers:
                worker.join()
            self.close()
        return 0
