"""Unit tests for chrome_cdp.mcp_native (zero-Node stdio MCP server)."""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from chrome_cdp import (
    browser,
    cli,
    contexts,
    mcp_native,
    profile_auth,
    server,
    snapshot,
    state,
    targets,
)
from chrome_cdp.cli import mcp_cmd


class _FakePage:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.instance_dir: Path | None = None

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

    def upload(self, files: list[str], **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("upload", files, kwargs))
        return browser.ActionResult(summary=f"uploaded {len(files)} file(s)", diff='+ "uploaded"')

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

    def net_logs(
        self,
        wait_ms: int = 500,
        *,
        failed_only: bool = False,
        types: Any = None,
        match: str | None = None,
        include_bodies: bool = False,
        body_out_dir: Path | None = None,
        max_body_chars: int = 2000,
    ) -> list[dict[str, Any]]:
        self.calls.append(
            (
                "net",
                wait_ms,
                failed_only,
                types,
                match,
                {
                    "include_bodies": include_bodies,
                    "body_out_dir": body_out_dir,
                    "max_body_chars": max_body_chars,
                },
            )
        )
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

    def drag(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("drag", kwargs))
        return browser.ActionResult(summary="dragged", diff="+ dragged")

    def download(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("download", kwargs))
        return browser.ActionResult(summary="downloaded report.txt")

    def form_fields(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"label": "Email", "type": "email", "value": "a@b"}]

    def fill_form(self, values: dict[str, Any], **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("fill_form", values, kwargs))
        return browser.ActionResult(summary=f"filled {len(values)} form field(s)")

    def eval_js(self, expr: str, **kwargs: Any) -> Any:
        self.calls.append(("eval", expr))
        return {"answer": 42} if expr == "obj" else "Example Title"

    def text(self, **kwargs: Any) -> str:
        return "# Example\nHello"

    def wait(self, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("wait", kwargs))
        return browser.ActionResult(summary="wait condition satisfied")

    def shot(self, path: Path | None = None, **kwargs: Any) -> browser.ShotResult:
        mark = snapshot.SomMark(
            ref="m1", tag="button", role="button", name="OK", x=10, y=10, width=40, height=20
        )
        return browser.ShotResult(data=b"\x89PNGfake", fmt="png", path=path, som_marks=[mark])

    def page_info(self) -> tuple[str, str]:
        return "https://example.com", "Example"

    def auth_state(self) -> dict[str, Any] | None:
        return None

    def discard_isolated(self) -> None:
        self.calls.append(("discard_isolated",))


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
    assert len(native_tools) == 12
    native_names = {t["name"] for t in native_tools}
    assert {"browser_console", "browser_net", "browser_handoff"} <= native_names
    assert "browser_pdf" not in native_names
    assert len(slim_tools) == 4
    assert {t["name"] for t in slim_tools} == {
        "browser_open",
        "browser_snap",
        "browser_act",
        "browser_run",
    }
    assert "browser_console" not in {t["name"] for t in slim_tools}
    assert "browser_handoff" not in {t["name"] for t in slim_tools}
    assert all("outputSchema" not in t for t in slim_tools)
    for tool in native_tools:
        assert tool["inputSchema"]["additionalProperties"] is False
    act_schema = next(t for t in native_tools if t["name"] == "browser_act")
    assert "hover" in act_schema["inputSchema"]["properties"]["action"]["enum"]
    assert len(json.dumps(slim_tools)) < len(json.dumps(native_tools))
    assert "description" in json.dumps(act_schema["inputSchema"])

    slim_json = json.dumps(slim_tools)
    assert len(slim_json) < 5000, f"slim tool list grew to {len(slim_json)} chars"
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


@pytest.mark.parametrize("slim", [False, True])
def test_tools_list_annotations(tmp_path: Path, slim: bool) -> None:
    srv = _make_server(tmp_path, slim=slim)
    reply = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert reply is not None
    tools = {tool["name"]: tool for tool in reply["result"]["tools"]}
    read_only = {"browser_snap", "browser_text", "browser_console"}
    destructive = {
        "browser_open",
        "browser_act",
        "browser_eval",
        "browser_wait",
        "browser_shot",
        "browser_tabs",
        "browser_run",
        "browser_net",
    }
    if slim:
        assert set(tools) == {"browser_open", "browser_snap", "browser_act", "browser_run"}
    else:
        assert set(tools) == read_only | destructive | {"browser_handoff"}
    for name, tool in tools.items():
        hints = tool["annotations"]
        assert hints["readOnlyHint"] is (name in read_only), name
        assert hints["destructiveHint"] is (name in destructive), name
        assert hints["idempotentHint"] is (name in read_only), name
        assert hints["openWorldHint"] is True, name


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
    for requested, expected in [
        ("1999-01-01", mcp_native.SUPPORTED_PROTOCOL_VERSION),
        ("2024-11-05", mcp_native.SUPPORTED_PROTOCOL_VERSION),
        ("2025-03-26", "2025-03-26"),
        ("2025-06-18", "2025-06-18"),
        ("2025-11-25", mcp_native.LATEST_PROTOCOL_VERSION),
        (None, mcp_native.SUPPORTED_PROTOCOL_VERSION),
    ]:
        srv = _make_server(tmp_path)
        params = {"protocolVersion": requested} if requested is not None else {}
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": params,
            }
        )
        assert reply is not None
        assert reply["result"]["protocolVersion"] == expected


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
        ("browser_snap", {"max_depth": []}),
        ("browser_snap", {"interactive": "false"}),
        ("browser_snap", {"bogus": 1}),
        ("browser_shot", {"quality": "high"}),
        ("browser_shot", {"format": "bmp"}),
        ("browser_console", {"limit": []}),
        ("browser_net", {"wait_ms": True}),
        ("browser_wait", {"timeout": "fast"}),
        ("browser_handoff", {}),
        ("browser_handoff", {"message": "   "}),
        ("browser_handoff", {"message": "Log in", "timeout": 0}),
        ("browser_handoff", {"message": "Log in", "timeout": True}),
        ("browser_handoff", {"message": "Log in", "target": 1}),
        ("browser_act", {"action": "click", "xy": ["a", "b"]}),
        ("browser_act", {"action": "scroll", "amount": "lots"}),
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

    srv._handle_act(
        page, {"action": "press", "key": "Enter", "on_dialog": "dismiss", "prompt": "no"}
    )
    assert fake.calls[-1][0:2] == ("press", "Enter")
    assert fake.calls[-1][2]["on_dialog"] == "dismiss"
    assert fake.calls[-1][2]["dialog_prompt"] == "no"

    srv._handle_act(
        page,
        {
            "action": "fill",
            "ref": "e1",
            "value": "hi",
            "on_dialog": "accept",
            "prompt": "ok",
        },
    )
    assert fake.calls[-1][0:2] == ("fill", "hi")
    assert fake.calls[-1][2]["on_dialog"] == "accept"
    assert fake.calls[-1][2]["dialog_prompt"] == "ok"

    srv._handle_act(page, {"action": "select", "ref": "e1", "value": "v1"})
    assert fake.calls[-1][0] == "select"
    assert fake.calls[-1][1]["value"] == "v1"

    srv._handle_act(page, {"action": "scroll", "direction": "up", "amount": 120})
    assert fake.calls[-1][0:3] == ("scroll", "up", 120)

    srv._handle_act(
        page,
        {
            "action": "drag",
            "ref": "e1",
            "to_ref": "e2",
            "touch": True,
            "steps": 4,
            "duration_ms": 0,
        },
    )
    assert fake.calls[-1][0] == "drag"
    assert fake.calls[-1][1]["ref"] == "e1"
    assert fake.calls[-1][1]["to_ref"] == "e2"
    assert fake.calls[-1][1]["touch"] is True
    assert fake.calls[-1][1]["steps"] == 4
    assert fake.calls[-1][1]["duration_ms"] == 0

    srv._handle_act(page, {"action": "drag", "xy": [1, 2], "to_xy": [30, 40]})
    assert fake.calls[-1][1]["xy"] == (1.0, 2.0)
    assert fake.calls[-1][1]["to_xy"] == (30.0, 40.0)

    form_res = srv._handle_act(page, {"action": "form"})
    assert '"Email"' in form_res.diff
    fill_res = srv._handle_act(
        page, {"action": "fill_form", "values": {"Email": "x@y.z"}, "diff": False}
    )
    assert fill_res.summary == "filled 1 form field(s)"
    assert fake.calls[-1][0] == "fill_form"
    assert fake.calls[-1][1] == {"Email": "x@y.z"}

    srv._handle_act(
        page,
        {"action": "download", "selector": "#dl", "out": "/tmp/dl", "timeout": 3},
    )
    assert fake.calls[-1][0] == "download"
    assert fake.calls[-1][1]["selector"] == "#dl"
    assert fake.calls[-1][1]["out_dir"] == Path("/tmp/dl")
    assert fake.calls[-1][1]["timeout"] == 3.0

    srv._handle_act(page, {"action": "scroll", "direction": "left", "touch": True})
    assert fake.calls[-1][0] == "scroll"
    assert fake.calls[-1][3]["touch"] is True

    srv._handle_act(page, {"action": "click", "role": "button", "text": "Save"})
    assert fake.calls[-1][0] == "click"
    assert fake.calls[-1][1]["role"] == "button"
    assert fake.calls[-1][1]["text"] == "Save"

    srv._handle_act(page, {"action": "fill", "role": "textbox", "text": "Email", "value": "a@b"})
    assert fake.calls[-1][0] == "fill"
    assert fake.calls[-1][1] == "a@b"
    assert fake.calls[-1][2]["role"] == "textbox"
    assert fake.calls[-1][2]["text"] == "Email"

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


def test_structured_output_only_for_negotiated_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    monkeypatch.setattr(
        targets,
        "page_targets",
        lambda *_a, **_kw: [
            {"id": "AAA11111", "type": "page", "url": "https://example.com", "title": "Example"}
        ],
    )
    monkeypatch.setattr(state, "get_active_target", lambda _dir: "AAA11111")
    srv = _make_server(tmp_path)
    console_call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "browser_console", "arguments": {"limit": 2, "wait_ms": 5}},
    }
    snap_call = {
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "browser_snap", "arguments": {}},
    }

    # Before initialize there is no negotiated version, so results stay text only.
    early = srv.handle_message(console_call)
    assert early is not None
    assert "structuredContent" not in early["result"]

    srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    legacy = srv.handle_message(console_call)
    assert legacy is not None
    assert "structuredContent" not in legacy["result"]
    legacy_snap = srv.handle_message(snap_call)
    assert legacy_snap is not None
    assert "structuredContent" not in legacy_snap["result"]

    srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    modern = srv.handle_message(console_call)
    assert modern is not None
    structured = modern["result"]["structuredContent"]
    assert structured["count"] == 2
    assert structured["entries"][-1]["text"] == "message 59"
    # The text content is still present for clients that only read text.
    assert json.loads(modern["result"]["content"][0]["text"]) == structured["entries"]

    # Slim servers omit outputSchema and never emit structuredContent.
    slim_srv = _make_server(tmp_path, slim=True)
    slim_srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    slim_snap = slim_srv.handle_message(snap_call)
    assert slim_snap is not None
    assert "structuredContent" not in slim_snap["result"]

    schemas: dict[str, Any] = {
        t["name"]: t.get("outputSchema") for t in mcp_native.tool_definitions()
    }
    assert set(name for name, schema in schemas.items() if schema is not None) == {
        "browser_snap",
        "browser_tabs",
        "browser_run",
        "browser_console",
        "browser_net",
    }
    assert schemas["browser_console"]["required"] == ["entries", "count"]
    assert schemas["browser_net"]["properties"]["entries"]["items"]["type"] == "object"
    assert schemas["browser_snap"]["properties"]["snapshot"] == {"type": "string"}
    assert "snapshot" in schemas["browser_snap"]["required"]


def _assert_matches_schema(value: Any, schema: dict[str, Any]) -> None:
    """Validate a JSON payload against a tool's outputSchema subset."""
    if not schema:
        return
    if "enum" in schema:
        assert value in schema["enum"]
    raw_type = schema.get("type")
    if raw_type is not None:
        allowed = raw_type if isinstance(raw_type, list) else [raw_type]
        matchers: dict[str, Callable[[Any], bool]] = {
            "null": lambda v: v is None,
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "string": lambda v: isinstance(v, str),
            "array": lambda v: isinstance(v, list),
            "object": lambda v: isinstance(v, dict),
        }
        assert any(matchers[kind](value) for kind in allowed), (
            f"{value!r} does not match type {raw_type!r}"
        )
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            assert req in value, f"missing required field {req!r} in {value!r}"
        for key, item in value.items():
            if not schema.get("additionalProperties", True):
                assert key in props, f"unexpected property {key!r} in {value!r}"
            if key in props:
                _assert_matches_schema(item, props[key])
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for elem in value:
            _assert_matches_schema(elem, schema["items"])


def test_structured_content_matches_output_schema_for_all_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv = _make_server(tmp_path)
    init = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    assert init is not None
    assert init["result"]["protocolVersion"] == "2025-06-18"

    tools_reply = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools_reply is not None
    by_name = {tool["name"]: tool for tool in tools_reply["result"]["tools"]}

    def call_tool(msg_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        assert reply is not None and "result" in reply
        result: dict[str, Any] = reply["result"]
        assert result["content"][0]["type"] == "text"
        _assert_matches_schema(result["structuredContent"], by_name[name]["outputSchema"])
        return result

    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))

    snap_res = call_tool(3, "browser_snap", {})
    assert snap_res["structuredContent"] == {
        "url": "https://example.com",
        "title": "Example",
        "scope": "full",
        "diff": False,
        "node_count": 0,
        "ref_count": 0,
        "auth_required": False,
        "snapshot": snap_res["content"][0]["text"],
    }

    monkeypatch.setattr(
        fake,
        "auth_state",
        lambda: {"required": True, "confidence": "high", "reason": "login form"},
    )
    snap_diff = call_tool(4, "browser_snap", {"diff": True})
    assert snap_diff["structuredContent"]["diff"] is True
    assert snap_diff["structuredContent"]["auth_required"] is True
    assert "! auth-required" in snap_diff["content"][0]["text"]
    assert "! auth-required" in snap_diff["structuredContent"]["snapshot"]

    fake.instance_dir = tmp_path
    profile_auth.save_pending_login(
        tmp_path,
        url="https://app.example.test",
        source_instance="default",
        cookies=[{"name": "SID", "value": "hidden", "domain": "app.example.test"}],
    )
    pending_snap = call_tool(5, "browser_snap", {})
    pending_text = pending_snap["content"][0]["text"]
    assert "! login-detected" in pending_text
    assert "! login-detected" in pending_snap["structuredContent"]["snapshot"]
    assert "login --save --yes" in pending_text
    assert "hidden" not in pending_text

    pages = [
        {"id": "AAA11111", "type": "page", "url": "https://example.com", "title": "Example"},
        {"id": "BBB22222", "type": "page", "url": "about:blank", "title": ""},
    ]
    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_kw: list(pages))
    monkeypatch.setattr(targets, "match_target", lambda items, _spec: items[0])
    monkeypatch.setattr(targets, "select_targets_to_prune", lambda *_a, **_kw: [pages[1]])
    monkeypatch.setattr(
        server,
        "new_target",
        lambda _port, url, bind="127.0.0.1": {"id": "CCC33333", "url": None},
    )
    monkeypatch.setattr(server, "activate_target", lambda *_a, **_kw: None)
    monkeypatch.setattr(server, "close_target", lambda *_a, **_kw: None)
    monkeypatch.setattr(state, "get_active_target", lambda _dir: "AAA11111")
    monkeypatch.setattr(state, "set_active_target", lambda *_a, **_kw: None)

    tabs_list = call_tool(5, "browser_tabs", {"action": "list"})
    assert tabs_list["structuredContent"]["tabs"][0]["active"] is True
    tabs_new = call_tool(6, "browser_tabs", {"action": "new", "url": "example.org"})
    assert tabs_new["structuredContent"]["url"] == "https://example.org"
    call_tool(7, "browser_tabs", {"action": "focus", "target": "AAA11111"})
    call_tool(8, "browser_tabs", {"action": "close", "target": "AAA11111"})
    tabs_prune = call_tool(9, "browser_tabs", {"action": "prune", "keep": 1})
    assert tabs_prune["structuredContent"] == {"action": "prune", "closed": 1}

    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_kw: [])
    tabs_empty = call_tool(10, "browser_tabs", {"action": "list"})
    assert tabs_empty["structuredContent"] == {"action": "list", "tabs": []}

    monkeypatch.setattr(
        fake,
        "console_logs",
        lambda wait_ms=500: [
            {"level": "log", "text": "hi", "source": "", "line": None, "timestamp": 1000}
        ],
    )
    console_res = call_tool(11, "browser_console", {"limit": 5})
    assert console_res["structuredContent"]["count"] == 1

    monkeypatch.setattr(
        fake,
        "net_logs",
        lambda wait_ms=500, failed_only=False: [
            {
                "method": None,
                "status": None,
                "duration_ms": None,
                "type": None,
                "failed": False,
                "url": "https://example.com/app.js",
            }
        ],
    )
    net_res = call_tool(12, "browser_net", {"limit": 5})
    assert net_res["structuredContent"]["count"] == 1

    run_ok = call_tool(
        13,
        "browser_run",
        {
            "steps": [
                {"open": "https://example.com"},
                {"eval": {"expr": "obj", "save": "out"}},
                {"eval": "title"},
            ]
        },
    )
    assert run_ok["structuredContent"]["ok"] is True
    assert run_ok["structuredContent"]["saved"] == {"out": {"answer": 42}}

    run_err = call_tool(14, "browser_run", {"steps": [{"bogus": True}]})
    assert run_err["isError"] is True
    assert run_err["structuredContent"]["ok"] is False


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


def test_mcp_isolated_validation_and_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib

    srv = _make_server(tmp_path)
    srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": mcp_native.LATEST_PROTOCOL_VERSION},
        }
    )

    # Invalid isolated combinations return JSON-RPC -32602.
    bad_calls = [
        ("browser_open", {"url": "https://example.test", "isolated": True, "target": "0"}),
        ("browser_open", {"url": "https://example.test", "isolated": "yes"}),
        ("browser_run", {"steps": [{"text": True}], "isolated": True, "target": "0"}),
        ("browser_run", {"steps": [{"text": True}], "isolated": 1}),
        ("browser_tabs", {"action": "focus", "target": "0", "isolated": True}),
        ("browser_tabs", {"action": "new", "isolated": "true"}),
    ]
    for idx, (tool_name, arguments) in enumerate(bad_calls, start=1):
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": idx,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        assert reply is not None
        assert reply["error"]["code"] == -32602

    # browser_open(isolated=True) passes isolated=True to BrowserPage.connect.
    fake = _FakePage()
    connect_kwargs: list[dict[str, Any]] = []

    def fake_connect(cls: Any, *args: Any, **kwargs: Any) -> _FakePage:
        del cls, args
        connect_kwargs.append(kwargs)
        return fake

    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(fake_connect))
    open_reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "browser_open",
                "arguments": {"url": "https://iso.test", "isolated": True},
            },
        }
    )
    assert open_reply is not None
    assert "opened https://iso.test" in open_reply["result"]["content"][0]["text"]
    assert connect_kwargs[-1]["isolated"] is True

    # Failed browser_open(isolated=True) rolls back the isolated context.
    def _open_fail(*_a: Any, **_k: Any) -> browser.ActionResult:
        raise browser.BrowserError("navigation failed")

    monkeypatch.setattr(fake, "open", _open_fail)
    fail_reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "browser_open",
                "arguments": {"url": "http://nonexistent.invalid", "isolated": True},
            },
        }
    )
    assert fail_reply is not None
    assert fail_reply["result"]["isError"] is True
    assert ("discard_isolated",) in fake.calls

    # browser_run(isolated=True) uses BrowserPage.connect_ephemeral.
    ephemeral_calls: list[int] = []

    @contextlib.contextmanager
    def fake_ephemeral(cls: Any, /, port: int, **_kwargs: Any) -> Any:
        del cls
        ephemeral_calls.append(port)
        yield fake

    monkeypatch.setattr(browser.BrowserPage, "connect_ephemeral", classmethod(fake_ephemeral))
    run_reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "browser_run",
                "arguments": {"steps": [{"eval": {"expr": "obj", "save": "x"}}], "isolated": True},
            },
        }
    )
    assert run_reply is not None
    assert run_reply["result"]["structuredContent"]["ok"] is True
    assert run_reply["result"]["structuredContent"]["saved"] == {"x": {"answer": 42}}
    assert ephemeral_calls == [9222]

    # browser_tabs isolated list/new/close/prune.
    pages = [
        {"id": "DEF11111", "type": "page", "url": "https://auth.test", "title": "Auth"},
        {
            "id": "ISO22222",
            "type": "page",
            "url": "https://clean.test",
            "title": "Clean",
            "isolated": True,
            "browserContextId": "CTX_MCP_1",
        },
    ]
    monkeypatch.setattr(targets, "page_targets", lambda *_a, **_k: list(pages))
    monkeypatch.setattr(contexts, "annotate_targets", lambda raw, *_a, **_k: list(raw))
    monkeypatch.setattr(
        contexts,
        "create_isolated_target",
        lambda _p, url, bind="127.0.0.1": {
            "id": "ISO33333",
            "url": url,
            "isolated": True,
            "browserContextId": "CTX_MCP_2",
        },
    )
    monkeypatch.setattr(server, "close_target", lambda *_a, **_k: True)
    monkeypatch.setattr(
        contexts,
        "dispose_empty_contexts",
        lambda *_a, **_k: ["CTX_MCP_1"],
    )

    listed = srv._handle_tabs({"action": "list"})
    assert "[isolated]" in listed["content"][0]["text"]
    assert listed["structuredContent"]["tabs"][1]["isolated"] is True
    assert listed["structuredContent"]["tabs"][1]["context"] == "CTX_MCP_1"

    created = srv._handle_tabs({"action": "new", "url": "https://fresh.test", "isolated": True})
    assert "[isolated]" in created["content"][0]["text"]
    assert created["structuredContent"]["isolated"] is True
    assert created["structuredContent"]["context"] == "CTX_MCP_2"

    closed = srv._handle_tabs({"action": "close", "target": "ISO22222"})
    assert "disposed 1 isolated context(s)" in closed["content"][0]["text"]
    assert closed["structuredContent"]["disposed_contexts"] == 1

    pruned = srv._handle_tabs({"action": "prune", "isolated": True})
    assert "pruned 1 tab(s), disposed 1 isolated context(s)" in pruned["content"][0]["text"]
    assert pruned["structuredContent"] == {
        "action": "prune",
        "closed": 1,
        "disposed_contexts": 1,
    }


def test_run_step_schemas_stay_in_sync_with_pipeline_options() -> None:
    from chrome_cdp import pipeline

    native_props = mcp_native._RUN_STEP_SCHEMA["properties"]
    slim_props = mcp_native._SLIM_RUN_STEP_SCHEMA["properties"]
    expected_actions = set(pipeline.SUPPORTED_ACTIONS)
    assert set(native_props) - {"save"} == expected_actions
    assert set(slim_props) - {"save"} == expected_actions

    for action, allowed_keys in pipeline._STEP_KEYS.items():
        schema = native_props[action]
        if "oneOf" in schema:
            obj_schema = next(
                branch for branch in schema["oneOf"] if branch.get("type") == "object"
            )
        else:
            obj_schema = schema
        schema_keys = set(obj_schema["properties"]) - {"save"}
        assert schema_keys == allowed_keys, f"schema drift for step action {action!r}"


def test_type_error_inside_tool_execution_does_not_crash_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv = _make_server(tmp_path)

    def _raise_type_error(_name: str, _args: dict[str, Any]) -> dict[str, Any]:
        raise TypeError("unexpected internal type error")

    monkeypatch.setattr(srv, "_call_tool", _raise_type_error)
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "browser_snap", "arguments": {}},
            }
        )
        + "\n"
    )
    stdout = io.StringIO()
    assert srv.serve(stdin=stdin, stdout=stdout) == 0
    reply = json.loads(stdout.getvalue().strip())
    assert reply["result"]["isError"] is True
    assert "unexpected internal type error" in reply["result"]["content"][0]["text"]


def test_mcp_upload_and_click_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    srv = _make_server(tmp_path)

    def call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        assert reply is not None
        return reply

    bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("browser_act", {"action": "upload", "files": ["a.png"]}),
        ("browser_act", {"action": "upload", "selector": "#f"}),
        ("browser_act", {"action": "upload", "selector": "#f", "files": [123]}),
        ("browser_act", {"action": "fill", "ref": "e1", "value": "x", "files": ["a.png"]}),
    ]
    for tool_name, arguments in bad_cases:
        reply = call(tool_name, arguments)
        assert reply["error"]["code"] == -32602, f"expected -32602 for {tool_name} {arguments}"

    r_up = call("browser_act", {"action": "upload", "selector": "#f", "files": ["a.png"]})
    assert "uploaded 1 file(s)" in r_up["result"]["content"][0]["text"]
    assert (
        "upload",
        ["a.png"],
        {"ref": None, "selector": "#f", "diff": True, "full_snap": False, "stats": False},
    ) in fake.calls

    r_click = call("browser_act", {"action": "click", "ref": "e1", "files": ["a.png"]})
    assert "clicked" in r_click["result"]["content"][0]["text"]
    click_call = next(c for c in fake.calls if c[0] == "click")
    assert click_call[1]["upload_files"] == ["a.png"]


def test_mcp_net_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "browser_net",
                "arguments": {"type": "fetch,xhr", "match": "/upload/"},
            },
        }
    )
    assert reply is not None and "result" in reply
    net_call = next(c for c in fake.calls if c[0] == "net")
    assert net_call[3] == "fetch,xhr" and net_call[4] == "/upload/"

    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "browser_net",
                "arguments": {"body": True, "out": "/tmp/net-bodies", "max_chars": 50},
            },
        }
    )
    assert reply is not None and "result" in reply
    assert json.loads(reply["result"]["content"][0]["text"])
    body_call = next(c for c in reversed(fake.calls) if c[0] == "net" and c[5]["include_bodies"])
    assert body_call[5]["body_out_dir"] == Path("/tmp/net-bodies")
    assert body_call[5]["max_body_chars"] == 50


def test_mcp_wait_network_idle_and_scroll_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    srv = _make_server(tmp_path)

    def call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        assert reply is not None
        return reply

    bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("browser_act", {"action": "click", "ref": "e1", "text": "Hello"}),
        ("browser_act", {"action": "scroll", "direction": "down", "text": "Hello"}),
        ("browser_act", {"action": "scroll", "direction": "into-view", "ref": "e1", "text": "Hi"}),
    ]
    for tool_name, arguments in bad_cases:
        reply = call(tool_name, arguments)
        assert reply["error"]["code"] == -32602

    r_scroll = call(
        "browser_act",
        {"action": "scroll", "direction": "into-view", "text": "Social preview"},
    )
    assert "scrolled into-view" in r_scroll["result"]["content"][0]["text"]
    scroll_call = next(c for c in fake.calls if c[0] == "scroll")
    assert scroll_call[3]["text"] == "Social preview"

    r_wait = call("browser_wait", {"network_idle": True, "timeout": 5})
    assert "result" in r_wait
    wait_call = next(c for c in fake.calls if c[0] == "wait")
    assert wait_call[1]["network_idle"] is True


def test_mcp_open_forwards_selector_and_max_depth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "browser_open",
                "arguments": {"url": "https://example.com", "selector": "main", "max_depth": 3},
            },
        }
    )
    assert reply is not None
    assert "opened https://example.com" in reply["result"]["content"][0]["text"]
    open_call = next(c for c in fake.calls if c[0] == "open")
    assert open_call[2]["selector"] == "main" and open_call[2]["max_depth"] == 3


def test_mcp_tabs_new_waits_for_non_blank_navigation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    srv = _make_server(tmp_path)
    waited: list[str] = []
    monkeypatch.setattr(
        server,
        "new_target",
        lambda _port, url, bind="127.0.0.1": {
            "id": "TABWAIT1",
            "url": url,
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/TABWAIT1",
        },
    )

    def fake_wait(_port: int, target: dict[str, Any], **_k: Any) -> dict[str, Any]:
        waited.append(str(target["id"]))
        return {**target, "url": "https://loaded.test/"}

    monkeypatch.setattr(browser, "wait_for_target_ready", fake_wait)
    monkeypatch.setattr(state, "set_active_target", lambda *_a, **_k: None)

    out = srv._handle_tabs({"action": "new", "url": "https://loaded.test"})
    assert waited == ["TABWAIT1"]
    assert "https://loaded.test/" in out["content"][0]["text"]


def test_mcp_act_fill_with_text_hints_value(tmp_path: Path) -> None:
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "browser_act",
                "arguments": {"action": "fill", "ref": "e1", "text": "hello"},
            },
        }
    )
    assert reply is not None
    assert "use 'value'" in reply["error"]["message"]


def test_mcp_act_tools_call_accepts_form_fill_form_drag_download_and_semantic_locators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv = _make_server(tmp_path)
    fake = _FakePage()
    monkeypatch.setattr(browser.BrowserPage, "connect", classmethod(lambda cls, *a, **kw: fake))

    def call_act(msg_id: int, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "method": "tools/call",
                "params": {"name": "browser_act", "arguments": arguments},
            }
        )
        assert reply is not None and "result" in reply, reply
        return cast(dict[str, Any], reply["result"])

    form_res = call_act(1, {"action": "form"})
    assert '"Email"' in form_res["content"][0]["text"]

    fill_form_res = call_act(
        2, {"action": "fill_form", "values": {"Email": "ada@example.com"}, "diff": False}
    )
    assert "filled 1 form field(s)" in fill_form_res["content"][0]["text"]
    assert fake.calls[-1][0] == "fill_form"

    call_act(3, {"action": "drag", "ref": "e1", "to_ref": "e2", "steps": 5, "duration_ms": 100})
    assert fake.calls[-1][0] == "drag"
    call_act(4, {"action": "drag", "xy": [10, 20], "to_xy": [100, 120]})
    assert fake.calls[-1][1]["xy"] == (10.0, 20.0)
    call_act(5, {"action": "drag", "role": "button", "text": "Card", "to_selector": "#slot"})
    assert fake.calls[-1][1]["role"] == "button"
    assert fake.calls[-1][1]["text"] == "Card"

    dl_res = call_act(6, {"action": "download", "selector": "#dl", "out": "/tmp/dl", "timeout": 5})
    assert "downloaded report.txt" in dl_res["content"][0]["text"]
    assert fake.calls[-1][0] == "download"
    call_act(7, {"action": "download", "role": "link", "text": "Download CSV"})
    assert fake.calls[-1][1]["role"] == "link"
    assert fake.calls[-1][1]["text"] == "Download CSV"

    for idx, act_name in enumerate(("click", "dblclick", "rightclick", "hover"), start=10):
        call_act(idx, {"action": act_name, "role": "button", "text": "Submit"})
        assert fake.calls[-1][1]["text"] == "Submit"

    call_act(20, {"action": "fill", "role": "textbox", "text": "Work Email", "value": "a@b.c"})
    assert fake.calls[-1][0:2] == ("fill", "a@b.c")
    assert fake.calls[-1][2]["text"] == "Work Email"

    call_act(21, {"action": "select", "role": "combobox", "text": "Role", "label": "Operator"})
    assert fake.calls[-1][0] == "select"
    assert fake.calls[-1][1]["text"] == "Role"


@pytest.mark.parametrize(
    ("arguments", "expected_substr"),
    [
        ({"action": "fill_form"}, "non-empty 'values'"),
        ({"action": "fill_form", "values": {}}, "non-empty 'values'"),
        ({"action": "drag", "ref": "e1"}, "destination"),
        ({"action": "drag", "to_ref": "e2"}, "source target"),
        ({"action": "drag", "ref": "e1", "to_ref": "e2", "steps": 0}, "at least 1"),
        ({"action": "drag", "ref": "e1", "to_ref": "e2", "duration_ms": -1}, "non-negative"),
        ({"action": "download"}, "requires a target"),
        ({"action": "download", "ref": "e1", "timeout": 0}, "positive number"),
        ({"action": "click", "ref": "e1", "text": "Submit"}, "cannot combine semantic locator"),
        ({"action": "fill", "ref": "e1", "text": "Email", "value": "x"}, "cannot combine"),
        ({"action": "select", "ref": "e1", "role": "combobox", "value": "a"}, "cannot combine"),
        ({"action": "select", "xy": [1, 2], "value": "a"}, "does not support 'xy'"),
        ({"action": "drag", "ref": "e1", "role": "button", "to_ref": "e2"}, "cannot combine"),
        ({"action": "form", "text": "Email"}, "does not support 'text'"),
        ({"action": "press", "key": "Enter", "role": "button"}, "does not support 'role'"),
        ({"action": "upload", "ref": "e1", "files": ["a.txt"], "text": "File"}, "does not support"),
        ({"action": "click", "text": "   "}, "'text' cannot be empty"),
        ({"action": "click", "role": "   "}, "'role' cannot be empty"),
    ],
)
def test_mcp_act_validation_rejects_invalid_new_actions_and_combinations(
    tmp_path: Path, arguments: dict[str, Any], expected_substr: str
) -> None:
    srv = _make_server(tmp_path)
    reply = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "browser_act", "arguments": arguments},
        }
    )
    assert reply is not None
    assert reply["error"]["code"] == -32602
    assert expected_substr in reply["error"]["message"]
