"""Zero-Node native stdio Model Context Protocol (MCP) server for chrome-cdp."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from . import __version__, browser, cdp, pipeline, server, state, targets

SUPPORTED_PROTOCOL_VERSION = "2025-03-26"

EnsureBrowserFn = Callable[[], tuple[state.State, Path]]

_ALL_TOOLS: list[dict[str, Any]] = [
    {
        "name": "browser_open",
        "description": (
            "Navigate to a URL (or open a new tab). Optionally return a compressed AX snapshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to open (e.g. https://example.com)"},
                "new_tab": {"type": "boolean", "description": "Open in a new tab (default false)"},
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
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
                "timeout": {"type": "number", "description": "Navigation timeout in seconds"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "browser_snap",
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
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
        },
    },
    {
        "name": "browser_act",
        "description": (
            "Interact using real CDP mouse/keyboard input and return an incremental AX diff. "
            "Targets [eN] AX refs, [mN]/[cN] Set-of-Marks refs, CSS selectors, or [x,y]."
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
                "value": {"type": "string", "description": "Text for fill or option value"},
                "label": {"type": "string", "description": "Visible option label for select"},
                "index": {"type": "integer", "description": "0-based option index for select"},
                "key": {"type": "string", "description": "Key chord for press (e.g. Control+a)"},
                "direction": {
                    "type": "string",
                    "enum": ["down", "up", "left", "right", "into-view"],
                    "description": "Scroll direction (default down)",
                },
                "amount": {"type": "integer", "description": "Scroll delta in px (default 500)"},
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
                    "description": "Return incremental AX diff (default true)",
                },
                "full": {"type": "boolean", "description": "Return full snapshot instead of diff"},
                "stats": {"type": "boolean", "description": "Append diff compression stats"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "browser_text",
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
        },
    },
    {
        "name": "browser_eval",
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
        },
    },
    {
        "name": "browser_wait",
        "description": (
            "Wait for visible text, a CSS selector, URL regex, JS predicate, or delay in ms."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "selector": {"type": "string"},
                "url": {"type": "string", "description": "URL regular expression"},
                "js": {"type": "string", "description": "JavaScript predicate"},
                "ms": {"type": "integer", "description": "Fixed delay in milliseconds"},
                "gone": {"type": "boolean", "description": "Wait until condition becomes false"},
                "timeout": {"type": "number", "description": "Timeout in seconds (default 15)"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
        },
    },
    {
        "name": "browser_shot",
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
                "selector": {"type": "string"},
                "format": {"type": "string", "enum": ["png", "jpeg", "webp"]},
                "quality": {"type": "integer", "description": "0-100 for jpeg/webp"},
                "path": {"type": "string", "description": "Optional path to save image file"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
        },
    },
    {
        "name": "browser_tabs",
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
            },
        },
    },
    {
        "name": "browser_run",
        "description": (
            "Run a sequential list of browser steps in one call to save LLM round-trips. "
            "Steps: open, snap, click, fill, press, select, scroll, wait, eval, text, shot. "
            "Attach save:'key' to collect outputs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Ordered list of step objects, "
                        'e.g. [{"open":"https://..."}, {"text":{"selector":"h1","save":"out"}}]'
                    ),
                },
                "stop_on_error": {"type": "boolean", "description": "Stop on error (default true)"},
                "diff": {"type": "boolean", "description": "Return AX diffs per action"},
                "target": {"type": "string", "description": "Tab index, ID prefix, or substring"},
            },
            "required": ["steps"],
        },
    },
]

_SLIM_NAMES = frozenset({"browser_open", "browser_snap", "browser_act", "browser_run"})


def tool_definitions(*, slim: bool = False) -> list[dict[str, Any]]:
    """Return MCP tool definitions (9 in native mode, 4 in slim mode)."""
    if slim:
        return [tool for tool in _ALL_TOOLS if tool["name"] in _SLIM_NAMES]
    return list(_ALL_TOOLS)


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        out["isError"] = True
    return out


def _parse_xy_arg(raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    if isinstance(raw, list) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    if isinstance(raw, str):
        return browser.parse_xy(raw)
    raise browser.BrowserError(f"invalid xy argument: {raw!r} (expected [x, y])")


class NativeMCPServer:
    """Line-delimited JSON-RPC 2.0 MCP server operating over stdio."""

    def __init__(self, ensure_browser: EnsureBrowserFn, *, slim: bool = False) -> None:
        self._ensure_browser = ensure_browser
        self._slim = slim
        self._tools = tool_definitions(slim=slim)
        self._tool_names = {tool["name"] for tool in self._tools}

    def _connect(
        self,
        args: dict[str, Any],
        *,
        new_tab: bool = False,
    ) -> browser.BrowserPage:
        st, directory = self._ensure_browser()
        target_spec = str(args["target"]) if args.get("target") is not None else None
        return browser.BrowserPage.connect(
            st.port,
            bind=st.bind,
            target_spec=target_spec,
            instance_dir=directory,
            new_tab=new_tab,
        )

    def _handle_act(self, page: browser.BrowserPage, args: dict[str, Any]) -> browser.ActionResult:
        action = str(args.get("action", "")).strip()
        ref = str(args["ref"]) if args.get("ref") is not None else None
        selector = str(args["selector"]) if args.get("selector") is not None else None
        xy = _parse_xy_arg(args.get("xy"))
        diff = bool(args.get("diff", True))
        full = bool(args.get("full", False))
        stats = bool(args.get("stats", False))
        on_dialog = str(args["on_dialog"]) if args.get("on_dialog") is not None else None
        dialog_prompt = str(args["prompt"]) if args.get("prompt") is not None else None

        if action == "click":
            return page.click(
                ref=ref,
                selector=selector,
                xy=xy,
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "dblclick":
            return page.click(
                ref=ref,
                selector=selector,
                xy=xy,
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
                button="right",
                diff=diff,
                full_snap=full,
                stats=stats,
                on_dialog=on_dialog,
                dialog_prompt=dialog_prompt,
            )
        if action == "fill":
            return page.fill(
                str(args.get("value", "")),
                ref=ref,
                selector=selector,
                xy=xy,
                append=bool(args.get("append", False)),
                delay_ms=int(args["delay_ms"]) if args.get("delay_ms") is not None else 0,
                submit=bool(args.get("submit", False)),
                diff=diff,
                full_snap=full,
                stats=stats,
            )
        if action == "press":
            return page.press(str(args["key"]), diff=diff, full_snap=full, stats=stats)
        if action == "select":
            return page.select(
                ref=ref,
                selector=selector,
                value=str(args["value"]) if args.get("value") is not None else None,
                label=str(args["label"]) if args.get("label") is not None else None,
                index=int(args["index"]) if args.get("index") is not None else None,
                diff=diff,
                stats=stats,
            )
        if action == "scroll":
            return page.scroll(
                direction=str(args.get("direction", "down")),
                amount=int(args.get("amount", 500)),
                ref=ref,
                selector=selector,
                xy=xy,
                diff=bool(args.get("diff", False)),
                stats=stats,
            )
        raise browser.BrowserError(f"unknown browser_act action: {action!r}")

    def _handle_tabs(self, args: dict[str, Any]) -> dict[str, Any]:
        st, directory = self._ensure_browser()
        action = str(args.get("action", "list"))
        active_id = state.get_active_target(directory)

        if action == "list":
            items = targets.page_targets(st.port, bind=st.bind)
            if not items:
                return _text_result("no open tabs")
            lines = []
            for idx, item in enumerate(items):
                tid = str(item.get("id", ""))
                mark = "*" if tid == active_id else " "
                title = str(item.get("title", "")).strip()
                suffix = f" | {title}" if title else ""
                lines.append(f"{mark} [{idx}] {tid[:8]} {item.get('url', '')}{suffix}")
            return _text_result("\n".join(lines))

        if action == "new":
            url = targets.normalize_url(str(args.get("url", "about:blank")))
            created = server.new_target(st.port, url, bind=st.bind)
            tid = str(created.get("id", ""))
            if tid:
                state.set_active_target(directory, tid)
            return _text_result(f"opened tab {tid[:8]} {created.get('url', url)}")

        if action == "focus":
            items = targets.page_targets(st.port, bind=st.bind)
            chosen = targets.match_target(items, str(args["target"]))
            tid = str(chosen.get("id", ""))
            server.activate_target(st.port, tid, bind=st.bind)
            state.set_active_target(directory, tid)
            return _text_result(f"focused {tid[:8]} {chosen.get('url', '')}")

        if action == "close":
            items = targets.page_targets(st.port, bind=st.bind)
            chosen = targets.match_target(items, str(args["target"]))
            tid = str(chosen.get("id", ""))
            server.close_target(st.port, tid, bind=st.bind)
            if tid == active_id:
                state.set_active_target(directory, None)
            return _text_result(f"closed {tid[:8]} {chosen.get('url', '')}")

        if action == "prune":
            items = targets.page_targets(st.port, bind=st.bind)
            victims = targets.select_targets_to_prune(
                items,
                active_id=active_id,
                keep=int(args["keep"]) if args.get("keep") is not None else None,
                match_pattern=str(args["match"]) if args.get("match") is not None else None,
                blank_only=bool(args.get("blank_only", False)),
                duplicates=bool(args.get("duplicates", False)),
            )
            for item in victims:
                tid = str(item.get("id", ""))
                server.close_target(st.port, tid, bind=st.bind)
                if tid == active_id:
                    state.set_active_target(directory, None)
            return _text_result(f"pruned {len(victims)} tab(s)")

        raise browser.BrowserError(f"unknown browser_tabs action: {action!r}")

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name not in self._tool_names:
            return _text_result(f"unknown tool: {name!r}", is_error=True)

        if name == "browser_tabs":
            return self._handle_tabs(args)

        if name == "browser_open":
            with self._connect(args, new_tab=bool(args.get("new_tab", False))) as page:
                res = page.open(
                    str(args["url"]),
                    wait=str(args.get("wait", "load")),
                    timeout=float(args.get("timeout", 30.0)),
                    snap_after=bool(args.get("snap", True)),
                    interactive=bool(args.get("interactive", False)),
                )
            return _text_result(res.format_text())

        if name == "browser_snap":
            with self._connect(args) as page:
                _, text = page.snap(
                    interactive=bool(args.get("interactive", False)),
                    all_refs=bool(args.get("all_refs", False)),
                    diff=bool(args.get("diff", False)),
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
                    max_depth=int(args["max_depth"]) if args.get("max_depth") is not None else None,
                    max_text=int(args.get("max_text", 120)),
                    include_urls=bool(args.get("urls", False)),
                    stats=bool(args.get("stats", False)),
                )
                auth = page.auth_state()
            notice = browser.format_auth_notice(auth)
            if notice:
                text = f"{text}\n{notice}"
            return _text_result(text)

        if name == "browser_act":
            with self._connect(args) as page:
                res = self._handle_act(page, args)
            return _text_result(res.format_text())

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
            with self._connect(args) as page:
                res = page.wait(
                    text=str(args["text"]) if args.get("text") is not None else None,
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
                    url=str(args["url"]) if args.get("url") is not None else None,
                    js=str(args["js"]) if args.get("js") is not None else None,
                    ms=int(args["ms"]) if args.get("ms") is not None else None,
                    gone=bool(args.get("gone", False)),
                    timeout=float(args.get("timeout", 15.0)),
                )
            return _text_result(res.summary)

        if name == "browser_shot":
            shot_path = Path(str(args["path"])).expanduser() if args.get("path") else None
            with self._connect(args) as page:
                sres = page.shot(
                    shot_path,
                    full_page=bool(args.get("full_page", False)),
                    fmt=str(args.get("format", "png")),
                    quality=int(args["quality"]) if args.get("quality") is not None else None,
                    som=bool(args.get("som", False)),
                    max_marks=int(args.get("max_marks", 120)),
                    selector=str(args["selector"]) if args.get("selector") is not None else None,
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
            with self._connect(args) as page:
                report = pipeline.run_pipeline(
                    page,
                    steps,
                    stop_on_error=bool(args.get("stop_on_error", True)),
                    default_diff=bool(args.get("diff", False)),
                )
            return _text_result(
                json.dumps(report, ensure_ascii=False, indent=2),
                is_error=not report["ok"],
            )

        return _text_result(f"unknown tool: {name!r}", is_error=True)

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request or notification."""
        method = msg.get("method")
        msg_id = msg.get("id")
        is_notification = "id" not in msg
        raw_params = msg.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        if not isinstance(method, str):
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32600, "message": "Invalid Request: missing method"},
            }

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            proto = (
                str(client_proto) if isinstance(client_proto, str) else SUPPORTED_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "chrome-cdp-native-slim" if self._slim else "chrome-cdp-native",
                        "version": __version__,
                    },
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self._tools}}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}

        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": "arguments must be an object"},
                }
            try:
                result = self._call_tool(tool_name, arguments)
            except (
                browser.BrowserError,
                targets.TargetError,
                cdp.CDPError,
                server.ServerError,
                KeyError,
                ValueError,
            ) as exc:
                result = _text_result(str(exc), is_error=True)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}

        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """Run the newline-delimited JSON-RPC stdio loop until EOF."""
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                reply: dict[str, Any] | None = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            else:
                if not isinstance(msg, dict):
                    reply = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Invalid Request"},
                    }
                else:
                    reply = self.handle_message(msg)
            if reply is not None:
                out_stream.write(
                    json.dumps(reply, separators=(",", ":"), ensure_ascii=False) + "\n"
                )
                out_stream.flush()
        return 0
