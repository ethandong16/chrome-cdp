"""Unit tests for chrome_cdp.pipeline (sequential JSON step runner)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chrome_cdp import browser, pipeline


class _StubPage:
    def __init__(self) -> None:
        self.seen: list[tuple[str, Any]] = []

    def open(self, url: str, **_kw: Any) -> browser.ActionResult:
        self.seen.append(("open", url))
        return browser.ActionResult(summary=f"opened {url}", data={"url": url, "title": "Demo"})

    def fill(self, value: str, **kw: Any) -> browser.ActionResult:
        self.seen.append(("fill", value, kw.get("selector")))
        return browser.ActionResult(summary="filled")

    def click(self, **kw: Any) -> browser.ActionResult:
        self.seen.append(("click", kw.get("selector"), kw.get("on_dialog")))
        return browser.ActionResult(summary="clicked")

    def text(self, selector: str | None = None, markdown: bool = False) -> str:
        self.seen.append(("text", selector, markdown))
        return "Hello World"

    def eval_js(self, expr: str, await_promise: bool = True) -> Any:
        self.seen.append(("eval", expr))
        if expr == "boom":
            raise browser.BrowserError("ReferenceError: boom")
        return 42

    def page_info(self) -> tuple[str, str]:
        return "https://example.com", "Demo"

    def shot(self, path: Path | None = None, **_kw: Any) -> browser.ShotResult:
        return browser.ShotResult(data=b"png", fmt="png", path=path)


def test_pipeline_runs_sequentially_and_saves_outputs() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [
            {"open": "https://example.com"},
            {"fill": {"selector": "#q", "value": "cdp"}},
            {"click": {"selector": "#go", "on_dialog": "accept"}},
            {"text": {"selector": "h1", "save": "heading"}},
            {"eval": "1+41"},
        ],
    )
    assert report["ok"] is True
    assert report["saved"] == {"heading": "Hello World"}
    assert report["steps"][-1]["output"] == 42
    assert page.seen[2] == ("click", "#go", "accept")


def test_pipeline_stops_or_continues_on_error_and_rejects_unknown() -> None:
    page: Any = _StubPage()
    stopped = pipeline.run_pipeline(
        page,
        [
            {"eval": "boom"},
            {"text": {"selector": "h1", "save": "never"}},
        ],
    )
    assert stopped["ok"] is False
    assert len(stopped["steps"]) == 1
    assert "never" not in stopped["saved"]

    continued = pipeline.run_pipeline(
        page,
        [
            {"repeat": {"times": 2, "steps": []}},
            {"text": {"selector": "h1", "save": "after"}},
        ],
        stop_on_error=False,
    )
    assert continued["ok"] is False
    assert "unknown step action" in continued["steps"][0]["error"]
    assert continued["saved"] == {"after": "Hello World"}
