"""Unit tests for chrome_cdp.mcp_native (zero-Node stdio MCP server)."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

from chrome_cdp import browser, cli, mcp_native, pipeline, server, snapshot, state, targets
from chrome_cdp.cli import mcp_cmd


class _FakePage:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __enter__(self) -> _FakePage:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def open(self, url: str, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("open", url, kwargs))
        return browser.ActionResult(summary=f"opened {url}", diff=f'@ {url}\n[e1] button "Go"')

    def snap(self, **kwargs: Any) -> tuple[snapshot.Snapshot, str]:
        self.calls.append(("snap", kwargs))
        snap_obj = snapshot.Snapshot(url="https://example.com", title="Example", nodes=[])
        return snap_obj, '@ https://example.com\n[e1] link "More"'

    def click(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("click", kwargs))
        return browser.ActionResult(summary="clicked [e1]", diff='+ "done"')

    def hover(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("hover", kwargs))
        return browser.ActionResult(summary="hovered [e1]", diff='~ "menu"')

    def console_logs(self, wait_ms: int = 500) -> list[dict[str, Any]]:
        self.calls.append(("console", wait_ms))
        return [
            {
                "level": "log" if index % 2 else "error",
                "text": f"message {index}",
                "source": "https://example.com/app.js",
                "line": index + 1,
                "timestamp": 1000.0 + index,
            }
            for index in range(60)
        ]

    def net_logs(self, wait_ms: int = 500, *, failed_only: bool = False) -> list[dict[str, Any]]:
        self.calls.append(("net", wait_ms, failed_only))
        return [
            {
                "method": "GET",
                "status": 500 if index % 3 == 0 else 200,
                "duration_ms": 12.5,
                "type": "fetch",
                "failed": index % 3 == 0,
                "url": f"https://example.com/api/{index}",
            }
            for index in range(60)
        ]

    def fill(self, value: str, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("fill", value, kwargs))
        return browser.ActionResult(summary="filled [e1]", diff=f'~ [e1] val="{value}"')

    def press(self, key: str, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("press", key, kwargs))
        return browser.ActionResult(summary=f"pressed {key}", diff="+ pressed")

    def select(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("select", kwargs))
        return browser.ActionResult(summary="selected option", diff="~ selected")

    def scroll(
        self, direction: str = "down", amount: int = 500, **kwargs: Any
    ) -> browser.ActionResult:
        self.calls.append(("scroll", direction, amount, kwargs))
        return browser.ActionResult(summary=f"scrolled {direction}", diff="+ scrolled")

    def eval_js(self, expr: str, **kwargs: Any) -> Any:
        self.calls.append(("eval", expr))
        return {"answer": 42} if expr == "obj" else "Example Title"

    def text(self, **kwargs: Any) -> str:
        return "# Example\nHello"

    def wait(self, **kwargs: Any) -> browser.ActionResult:
        return browser.ActionResult(summary="wait condition satisfied")

    def shot(self, path: Path | None = None, **kwargs: Any) -> browser.ShotResult:
        mark = snapshot.SomMark(
            ref="m1", tag="button", role="button", name="OK", x=10, y=10, width=40, height=20
        )
        return browser.ShotResult(data=b"\x89PNGfake", fmt="png", path=path, som_marks=[mark])

    def page_info(self) -> tuple[str, str]:
        return "https://example.com", "Example"


def _make_server(tmp_path: Path, *, slim: bool = False) -> mcp_native.NativeMCPServer:
    st = state.State(
        pid=123,
        port=9222,
        bind="127.0.0.1",
        endpoint="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "chrome-profile"),
        log_path=str(tmp_path / "chrome.log"),
        chrome="/usr/bin/chrome",
    )
    return mcp_native.NativeMCPServer(lambda: (st, tmp_path), slim=slim)


def test_tool_definitions_native_vs_slim_and_backend_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native_tools = mcp_native.tool_definitions(slim=False)
    slim_tools = mcp_native.tool_definitions(slim=True)
    assert len(native_tools) == 11
    native_names = {t["name"] for t in native_tools}
    assert {"browser_console", "browser_net"} <= native_names
    assert "browser_pdf" not in native_names
    assert len(slim_tools) == 4
    assert {t["name"] for t in slim_tools} == {
        "browser_open",
        "browser_snap",
        "browser_act",
        "browser_run",
    }
    assert "browser_console" not in {t["name"] for t in slim_tools}
    for tool in native_tools:
        assert tool["inputSchema"]["additionalProperties"] is False
    act_schema = next(t for t in native_tools if t["name"] == "browser_act")
    assert "hover" in act_schema["inputSchema"]["properties"]["action"]["enum"]
    assert len(json.dumps(slim_tools)) < len(json.dumps(native_tools))
    assert "description" in json.dumps(act_schema["inputSchema"])

    slim_json = json.dumps(slim_tools)
    assert len(slim_json) < 4000, f"slim tool list grew to {len(slim_json)} chars"
    slim_run = next(t for t in slim_tools if t["name"] == "browser_run")
    step_schema = slim_run["inputSchema"]["properties"]["steps"]["items"]
    assert step_schema["additionalProperties"] is False
    assert {
        "open",
        "snap",
        "click",
        "hover",
        "fill",
        "press",
        "select",
        "scroll",
        "wait",
        "eval",
        "text",
        "shot",
        "save",
    } <= set(step_schema["properties"])
    assert "description" not in json.dumps(slim_run["inputSchema"])
    assert all(tool.get("description") for tool in slim_tools)

    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert mcp_cmd.resolve_backend(cli.build_parser().parse_args(["mcp"])) == "native"
    assert mcp_cmd.resolve_backend(cli.build_parser().parse_args(["mcp", "--slim"])) == "slim"
    assert (
        mcp_cmd.resolve_backend(cli.build_parser().parse_args(["mcp", "--devtools"])) == "devtools"
    )


def test_protocol_handshake_and_errors(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    init = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "chrome-cdp-native"
    assert srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"}) == {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {},
    }
    unknown = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "nope/method"})
    assert unknown is not None and unknown["error"]["code"] == -32601

    bad_args = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "browser_snap", "arguments": "bad"},
        }
    )
    assert bad_args is not None and bad_args["error"]["code"] == -32602


def test_tool_calls_and_stdio_serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    monkeypatch.setattr(
        server,
        "list_targets",
        lambda _p, bind="127.0.0.1": [
            {"id": "AAA11111", "type": "page", "url": "https://example.com", "title": "Example"}
        ],
    )

    lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "browser_open", "arguments": {"url": "https://example.com"}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "browser_act",
                    "arguments": {"action": "click", "ref": "e1", "on_dialog": "accept"},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "browser_eval", "arguments": {"expression": "obj"}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "browser_shot", "arguments": {"som": True}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "browser_tabs", "arguments": {"action": "list"}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "browser_run",
                    "arguments": {"steps": [{"eval": {"expr": "title", "save": "t"}}]},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "unknown_tool", "arguments": {}},
            }
        ),
        "{bad json",
    ]
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    srv = _make_server(tmp_path)
    assert srv.serve(stdin=stdin, stdout=stdout) == 0

    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(replies) == 8
    assert "opened https://example.com" in replies[0]["result"]["content"][0]["text"]
    assert "clicked [e1]" in replies[1]["result"]["content"][0]["text"]
    assert json.loads(replies[2]["result"]["content"][0]["text"]) == {"answer": 42}
    shot_blocks = replies[3]["result"]["content"]
    assert shot_blocks[0]["type"] == "image"
    assert shot_blocks[0]["mimeType"] == "image/png"
    assert "[m1] button" in shot_blocks[1]["text"]
    assert "AAA11111" in replies[4]["result"]["content"][0]["text"]
    run_out = json.loads(replies[5]["result"]["content"][0]["text"])
    assert run_out["ok"] is True and run_out["saved"]["t"] == "Example Title"
    assert replies[6]["error"]["code"] == -32602
    assert replies[7]["error"]["code"] == -32700


def test_notifications_never_emit_a_response(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    notifications: list[dict[str, Any]] = [
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "notifications/other", "params": {"x": 1}},
        {"jsonrpc": "2.0", "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "ping"},
        {"jsonrpc": "2.0", "method": "tools/list"},
        {"jsonrpc": "2.0", "method": "resources/list"},
        {"jsonrpc": "2.0", "method": "prompts/list"},
        {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "unknown_tool", "arguments": {}},
        },
        {"jsonrpc": "2.0", "method": "unknown/method"},
        {"jsonrpc": "2.0", "method": "ping", "params": ["not", "an", "object"]},
        {"jsonrpc": "1.0", "method": "ping"},
        {"method": "ping"},
    ]
    for msg in notifications:
        assert srv.handle_message(msg) is None


def test_notifications_namespace_request_with_id_is_not_swallowed(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    reply = srv.handle_message({"jsonrpc": "2.0", "id": 9, "method": "notifications/initialized"})
    assert reply is not None and reply["error"]["code"] == -32601


def test_protocol_version_negotiation(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        }
    )
    assert reply is not None
    assert reply["result"]["protocolVersion"] == mcp_native.SUPPORTED_PROTOCOL_VERSION


def test_invalid_jsonrpc_and_params(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    wrong_version = srv.handle_message({"jsonrpc": "1.0", "id": 1, "method": "ping"})
    assert wrong_version is not None and wrong_version["error"]["code"] == -32600

    array_params = srv.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": [1, 2]}
    )
    assert array_params is not None and array_params["error"]["code"] == -32602


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("unknown_tool", {}),
        ("browser_open", {}),
        ("browser_open", {"url": "   "}),
        ("browser_act", {"action": "press"}),
        ("browser_act", {"action": "hover"}),
        ("browser_act", {"action": "fill", "ref": "e1"}),
        ("browser_act", {"action": "select", "ref": "e1"}),
        ("browser_act", {"action": "select", "value": "v"}),
        ("browser_run", {}),
        ("browser_run", {"steps": []}),
        ("browser_tabs", {"action": "close"}),
    ],
)
def test_missing_or_invalid_tool_arguments_return_32602(
    tmp_path: Path,
    name: str,
    arguments: dict[str, Any],
) -> None:
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert reply is not None
    assert reply["error"]["code"] == -32602


def test_oserror_is_reported_as_tool_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv = _make_server(tmp_path)

    def _raise_oserror(_name: str, _args: dict[str, Any]) -> dict[str, Any]:
        raise PermissionError("permission denied writing screenshot")

    monkeypatch.setattr(srv, "_call_tool", _raise_oserror)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "browser_open", "arguments": {"url": "https://example.com"}},
        }
    )
    assert reply is not None
    assert reply["result"]["isError"] is True
    assert "permission denied" in reply["result"]["content"][0]["text"]


def test_handle_act_covers_all_actions(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    fake = _FakePage()
    # _FakePage implements only the BrowserPage methods exercised by browser_act.
    page = cast(browser.BrowserPage, fake)

    srv._handle_act(page, {"action": "dblclick", "ref": "e1"})
    assert fake.calls[-1][0] == "click"
    assert fake.calls[-1][1]["double"] is True

    srv._handle_act(page, {"action": "rightclick", "ref": "e1"})
    assert fake.calls[-1][0] == "click"
    assert fake.calls[-1][1]["button"] == "right"

    srv._handle_act(page, {"action": "press", "key": "Enter"})
    assert fake.calls[-1][0:2] == ("press", "Enter")

    srv._handle_act(page, {"action": "select", "ref": "e1", "value": "v1"})
    assert fake.calls[-1][0] == "select"
    assert fake.calls[-1][1]["value"] == "v1"

    srv._handle_act(page, {"action": "scroll", "direction": "up", "amount": 120})
    assert fake.calls[-1][0:3] == ("scroll", "up", 120)

    with pytest.raises(browser.BrowserError):
        srv._handle_act(page, {"action": "fill", "ref": "e1"})

    srv._handle_act(page, {"action": "hover", "selector": "#menu"})
    assert fake.calls[-1][0] == "hover"
    assert fake.calls[-1][1]["selector"] == "#menu"

    with pytest.raises(browser.BrowserError, match="unknown browser_act action"):
        srv._handle_act(page, {"action": "bogus"})


def test_console_and_net_tools_format_entries_and_enforce_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    srv = _make_server(tmp_path)

    console = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "browser_console", "arguments": {"limit": 5, "wait_ms": 25}},
        }
    )
    assert console is not None
    console_text = console["result"]["content"][0]["text"]
    assert "\n" not in console_text
    entries = json.loads(console_text)
    assert len(entries) == 5
    assert entries[-1]["text"] == "message 59"
    assert set(entries[-1]) == {"level", "text", "source", "line", "timestamp"}
    assert ("console", 25) in fake.calls

    console_default = srv._call_tool("browser_console", {})
    default_entries = json.loads(console_default["content"][0]["text"])
    assert len(default_entries) == 50

    net = srv._call_tool("browser_net", {"limit": 3, "wait_ms": 10, "failed": True})
    net_entries = json.loads(net["content"][0]["text"])
    assert len(net_entries) == 3
    assert net_entries[-1]["url"] == "https://example.com/api/59"
    assert set(net_entries[-1]) == {
        "method",
        "status",
        "duration_ms",
        "type",
        "failed",
        "url",
    }
    assert ("net", 10, True) in fake.calls


def test_handle_tabs_covers_all_actions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv = _make_server(tmp_path)
    pages = [
        {"id": "AAA11111", "type": "page", "url": "https://example.com", "title": "Example"},
        {"id": "BBB22222", "type": "page", "url": "about:blank", "title": ""},
    ]
    closed: list[str] = []
    activated: list[str] = []
    active_writes: list[str | None] = []

    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_kw: list(pages))
    monkeypatch.setattr(targets, "match_target", lambda items, _spec: items[0])
    monkeypatch.setattr(targets, "select_targets_to_prune", lambda *_a, **_kw: [pages[1]])
    monkeypatch.setattr(
        server,
        "new_target",
        lambda _port, url, bind="127.0.0.1": {"id": "CCC33333", "url": url},
    )
    monkeypatch.setattr(
        server,
        "activate_target",
        lambda _port, tid, bind="127.0.0.1": activated.append(tid),
    )
    monkeypatch.setattr(
        server,
        "close_target",
        lambda _port, tid, bind="127.0.0.1": closed.append(tid),
    )
    monkeypatch.setattr(state, "get_active_target", lambda _dir: "AAA11111")
    monkeypatch.setattr(
        state,
        "set_active_target",
        lambda _dir, tid: active_writes.append(tid),
    )

    listed = srv._handle_tabs({"action": "list"})
    assert "* [0] AAA11111" in listed["content"][0]["text"]
    assert "BBB22222" in listed["content"][0]["text"]

    opened = srv._handle_tabs({"action": "new", "url": "https://example.org"})
    assert "CCC33333" in opened["content"][0]["text"]
    assert active_writes[-1] == "CCC33333"

    focused = srv._handle_tabs({"action": "focus", "target": "AAA11111"})
    assert "focused AAA11111" in focused["content"][0]["text"]
    assert activated == ["AAA11111"]

    close_out = srv._handle_tabs({"action": "close", "target": "AAA11111"})
    assert "closed AAA11111" in close_out["content"][0]["text"]
    assert closed == ["AAA11111"]
    assert active_writes[-1] is None

    pruned = srv._handle_tabs({"action": "prune", "keep": 1})
    assert "pruned 1 tab(s)" in pruned["content"][0]["text"]
    assert closed == ["AAA11111", "BBB22222"]

    with pytest.raises(browser.BrowserError, match="unknown browser_tabs action"):
        srv._handle_tabs({"action": "bogus"})


def test_mcp_2025_06_18_protocol_negotiation_and_structured_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv = _make_server(tmp_path)

    init_new = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    assert init_new is not None
    assert init_new["result"]["protocolVersion"] == "2025-06-18"

    init_old = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    assert init_old is not None
    assert init_old["result"]["protocolVersion"] == "2025-03-26"

    tools_reply = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert tools_reply is not None
    by_name = {tool["name"]: tool for tool in tools_reply["result"]["tools"]}
    structured_tools = {
        "browser_snap",
        "browser_tabs",
        "browser_run",
        "browser_console",
        "browser_net",
    }
    for name in structured_tools:
        assert "outputSchema" in by_name[name]
        assert by_name[name]["outputSchema"]["type"] == "object"

    def _assert_matches_output_schema(name: str, payload: dict[str, Any]) -> None:
        schema = by_name[name]["outputSchema"]
        for req in schema.get("required", []):
            assert req in payload
        props = schema["properties"]
        type_map: dict[str, type | tuple[type, ...]] = {
            "string": str,
            "integer": int,
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        for key, value in payload.items():
            if not schema.get("additionalProperties", True):
                assert key in props
            if key in props:
                expected_type = type_map[props[key]["type"]]
                assert isinstance(value, expected_type)

    fake = _FakePage()
    monkeypatch.setattr(fake, "auth_state", lambda: None, raising=False)
    monkeypatch.setattr(browser.BrowserPage, "connect", lambda *_a, **_kw: fake)
    monkeypatch.setattr(
        targets,
        "page_targets",
        lambda *_a, **_kw: [
            {"id": "AAA11111", "type": "page", "url": "https://example.com", "title": "Example"}
        ],
    )
    monkeypatch.setattr(state, "get_active_target", lambda _dir: "AAA11111")

    snap_res = srv._call_tool("browser_snap", {})
    assert snap_res["content"][0]["type"] == "text"
    _assert_matches_output_schema("browser_snap", snap_res["structuredContent"])

    tabs_res = srv._call_tool("browser_tabs", {"action": "list"})
    assert tabs_res["content"][0]["type"] == "text"
    _assert_matches_output_schema("browser_tabs", tabs_res["structuredContent"])

    console_res = srv._call_tool("browser_console", {"limit": 2})
    assert console_res["content"][0]["type"] == "text"
    _assert_matches_output_schema("browser_console", console_res["structuredContent"])

    net_res = srv._call_tool("browser_net", {"limit": 2})
    assert net_res["content"][0]["type"] == "text"
    _assert_matches_output_schema("browser_net", net_res["structuredContent"])

    monkeypatch.setattr(
        pipeline,
        "run_pipeline",
        lambda *_a, **_kw: {"ok": True, "results": [{"step": 0}]},
    )
    run_res = srv._call_tool("browser_run", {"steps": [{"open": "https://example.com"}]})
    assert run_res["content"][0]["type"] == "text"
    _assert_matches_output_schema("browser_run", run_res["structuredContent"])
