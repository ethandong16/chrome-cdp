"""Unit tests for chrome_cdp.mcp_native (zero-Node stdio MCP server)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import browser, cli, mcp_native, server, snapshot, state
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

    def fill(self, value: str, **kwargs: Any) -> browser.ActionResult:
        self.calls.append(("fill", value, kwargs))
        return browser.ActionResult(summary="filled [e1]", diff=f'~ [e1] val="{value}"')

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
    assert len(native_tools) == 9
    assert "browser_pdf" not in {t["name"] for t in native_tools}
    assert len(slim_tools) == 4
    assert {t["name"] for t in slim_tools} == {
        "browser_open",
        "browser_snap",
        "browser_act",
        "browser_run",
    }
    assert len(json.dumps(slim_tools)) < len(json.dumps(native_tools))

    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(mcp_cmd.shutil, "which", lambda _name: None)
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
    assert replies[6]["result"]["isError"] is True
    assert replies[7]["error"]["code"] == -32700
