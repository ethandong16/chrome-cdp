"""Unit tests for chrome_cdp.pipeline (sequential JSON step runner)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from chrome_cdp import browser, mock, pipeline


class _StubPage:
    def __init__(self) -> None:
        self.seen: list[tuple[Any, ...]] = []
        self.dialog: dict[str, Any] | None = None
        self.shot_error = False

    def open(self, url: str, **kw: Any) -> browser.ActionResult:
        self.seen.append(("open", url, kw))
        return browser.ActionResult(summary=f"opened {url}", data={"url": url, "title": "Demo"})

    def snap(self, **kw: Any) -> tuple[Any, str]:
        self.seen.append(("snap", kw))
        return None, "snap text"

    def fill(self, value: str, **kw: Any) -> browser.ActionResult:
        self.seen.append(("fill", value, kw.get("selector"), kw))
        return browser.ActionResult(summary="filled")

    def press(self, key: str, **kw: Any) -> browser.ActionResult:
        self.seen.append(("press", key, kw))
        return browser.ActionResult(summary=f"pressed {key}", dialog=self.dialog)

    def click(self, **kw: Any) -> browser.ActionResult:
        self.seen.append(("click", kw.get("selector"), kw.get("on_dialog")))
        return browser.ActionResult(summary="clicked")

    def download(self, **kw: Any) -> browser.ActionResult:
        self.seen.append(("download", kw))
        return browser.ActionResult(summary="downloaded report.txt")

    def form_fields(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"label": "Email", "type": "email", "value": "a@b.c"}]

    def fill_form(self, values: Any, **kw: Any) -> browser.ActionResult:
        self.seen.append(("fill_form", values, kw))
        return browser.ActionResult(summary=f"filled {len(values)} form field(s)")

    def hover(self, **kw: Any) -> browser.ActionResult:
        self.seen.append(("hover", kw))
        return browser.ActionResult(summary="hovered", diff='~ "menu"')

    def drag(self, **kw: Any) -> browser.ActionResult:
        self.seen.append(("drag", kw))
        return browser.ActionResult(summary="dragged", diff="+ dragged")

    def scroll(self, direction: str = "down", amount: int = 500, **kw: Any) -> browser.ActionResult:
        self.seen.append(("scroll", direction, amount, kw))
        return browser.ActionResult(summary=f"scrolled {direction}")

    def expect(self, **kw: Any) -> str:
        self.seen.append(("expect", kw))
        if kw.get("text") == "boom":
            raise browser.BrowserError("expect failed: text 'boom' was not found")
        return "expect ok: text"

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
        if self.shot_error:
            raise OSError("permission denied writing screenshot")
        if path is not None:
            path.write_bytes(b"png")
        return browser.ShotResult(data=b"png", fmt="png", path=path)

    def console_logs(self, wait_ms: int = 0) -> list[dict[str, Any]]:
        return [{"level": "error", "text": "boom", "source": "app.js", "line": 1}]

    def net_logs(self, wait_ms: int = 0, **_kw: Any) -> list[dict[str, Any]]:
        return [{"method": "GET", "status": 500, "url": "https://example.com/fail"}]

    @contextlib.contextmanager
    def mock_requests(self, rules: list[mock.MockRule]) -> Iterator[mock.MockStats]:
        self.seen.append(("mock_requests", len(rules)))
        yield mock.MockStats(rules=len(rules), matched=1, fulfilled=1)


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


def test_pipeline_form_and_fill_form_steps() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [
            {"form": {}},
            {"fill_form": {"values": {"Email": "x@y.z"}}},
        ],
    )
    assert report["ok"] is True
    assert report["steps"][0]["output"][0]["label"] == "Email"
    assert report["steps"][1]["action"] == "fill_form"
    call = next(item for item in page.seen if item[0] == "fill_form")
    assert call[1] == {"Email": "x@y.z"}


def test_pipeline_expect_assertions() -> None:
    page: Any = _StubPage()
    ok = pipeline.run_pipeline(
        page,
        [
            {"expect": {"text": "Ready"}},
            {
                "expect": {
                    "selector": ".item",
                    "count": 3,
                    "visible": True,
                    "value": "ok",
                    "url": "/done",
                    "console_errors": False,
                    "net_failed": False,
                    "timeout": 1,
                }
            },
        ],
    )
    assert ok["ok"] is True
    assert [step["action"] for step in ok["steps"]] == ["expect", "expect"]
    call = page.seen[-1][1]
    assert call["selector"] == ".item"
    assert call["count"] == 3
    assert call["visible"] is True
    assert call["console_errors"] is False
    assert call["net_failed"] is False
    assert call["timeout"] == 1.0

    failed = pipeline.run_pipeline(page, [{"expect": {"text": "boom"}}])
    assert failed["ok"] is False
    assert "expect failed" in failed["steps"][0]["error"]

    bad_option = pipeline.run_pipeline(page, [{"expect": {"bogus": True}}])
    assert bad_option["ok"] is False
    assert "unknown option" in bad_option["steps"][0]["error"]


def test_pipeline_writes_failure_artifacts(tmp_path: Path) -> None:
    page: Any = _StubPage()
    out_dir = tmp_path / "artifacts"
    report = pipeline.run_pipeline(
        page,
        [{"eval": "boom"}],
        artifact_dir=out_dir,
    )
    assert report["ok"] is False
    assert report["artifacts"]["screenshot"] == str(out_dir / "failure.png")
    assert report["artifacts"]["snapshot"] == str(out_dir / "failure.snap.txt")
    assert report["artifacts"]["console"] == str(out_dir / "console.json")
    assert report["artifacts"]["net"] == str(out_dir / "net.json")
    assert report["artifacts"]["report"] == str(out_dir / "report.json")
    for key, path in report["artifacts"].items():
        assert Path(path).exists(), key
    saved_report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert saved_report["ok"] is False
    assert "boom" in saved_report["steps"][0]["error"]

    # Passing runs do not create failure artifacts.
    passing_dir = tmp_path / "passing"
    ok_report = pipeline.run_pipeline(
        page,
        [{"text": {"selector": "h1"}}],
        artifact_dir=passing_dir,
    )
    assert ok_report["ok"] is True
    assert "artifacts" not in ok_report
    assert not passing_dir.exists()


def test_pipeline_runs_download_step() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [{"download": {"selector": "#export", "out": "/tmp/exports", "timeout": 4}}],
    )
    assert report["ok"] is True
    assert report["steps"][0]["action"] == "download"
    call = next(item for item in page.seen if item[0] == "download")
    assert call[1]["selector"] == "#export"
    assert call[1]["out_dir"] == Path("/tmp/exports")
    assert call[1]["timeout"] == 4.0


def test_pipeline_runs_drag_and_touch_scroll_steps() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [
            {"drag": {"ref": "e1", "to_ref": "e2", "touch": True, "steps": 4, "duration_ms": 0}},
            {"scroll": {"direction": "left", "amount": 200, "touch": True}},
        ],
    )
    assert report["ok"] is True
    assert [step["action"] for step in report["steps"]] == ["drag", "scroll"]
    drag_call = next(item for item in page.seen if item[0] == "drag")
    assert drag_call[1]["ref"] == "e1"
    assert drag_call[1]["to_ref"] == "e2"
    assert drag_call[1]["touch"] is True
    assert drag_call[1]["steps"] == 4
    scroll_call = next(item for item in page.seen if item[0] == "scroll")
    assert scroll_call[1:3] == ("left", 200)
    assert scroll_call[3]["touch"] is True


def test_pipeline_rejects_unknown_step_options() -> None:
    page: Any = _StubPage()
    rejected = pipeline.run_pipeline(page, [{"click": {"selctor": "#go"}}])
    assert rejected["ok"] is False
    assert "unknown option" in rejected["steps"][0]["error"]
    assert "'selctor'" in rejected["steps"][0]["error"]
    assert page.seen == []

    saved = pipeline.run_pipeline(page, [{"text": {"selector": "h1", "save": "k"}}])
    assert saved["ok"] is True
    assert saved["saved"] == {"k": "Hello World"}


def test_pipeline_forwards_render_options_and_dialog_options() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [
            {
                "open": {
                    "url": "https://example.com",
                    "stats": True,
                    "max_text": 80,
                    "vision_hints": False,
                }
            },
            {
                "snap": {
                    "stats": True,
                    "max_text": 60,
                    "vision_hints": False,
                    "all_refs": True,
                }
            },
            {
                "fill": {
                    "selector": "#q",
                    "value": "x",
                    "on_dialog": "dismiss",
                    "dialog_prompt": "p",
                }
            },
            {
                "press": {
                    "key": "Enter",
                    "on_dialog": "accept",
                    "dialog_prompt": "q",
                }
            },
        ],
    )
    assert report["ok"] is True
    open_seen = next(item for item in page.seen if item[0] == "open")
    assert open_seen[2]["stats"] is True
    assert open_seen[2]["max_text"] == 80
    assert open_seen[2]["vision_hints"] is False
    snap_seen = next(item for item in page.seen if item[0] == "snap")
    assert snap_seen[1]["stats"] is True
    assert snap_seen[1]["max_text"] == 60
    assert snap_seen[1]["vision_hints"] is False
    fill_seen = next(item for item in page.seen if item[0] == "fill")
    assert fill_seen[3]["on_dialog"] == "dismiss"
    assert fill_seen[3]["dialog_prompt"] == "p"
    press_seen = next(item for item in page.seen if item[0] == "press")
    assert press_seen[2]["on_dialog"] == "accept"
    assert press_seen[2]["dialog_prompt"] == "q"


def test_pipeline_hover_dispatches_parsed_targets() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [
            {"hover": "e4"},
            {"hover": {"selector": "#menu", "diff": True}},
            {"hover": {"xy": [420, 310]}},
            {"hover": {"xy": "12,34"}},
        ],
    )
    assert report["ok"] is True
    hovers = [item[1] for item in page.seen if item[0] == "hover"]
    assert hovers[0]["ref"] == "e4"
    assert hovers[0]["diff"] is False
    assert hovers[1]["selector"] == "#menu"
    assert hovers[1]["diff"] is True
    assert hovers[2]["xy"] == (420.0, 310.0)
    assert hovers[3]["xy"] == (12.0, 34.0)


def test_pipeline_marks_unhandled_dialog_as_failed_and_stops() -> None:
    page: Any = _StubPage()
    page.dialog = {"type": "alert", "message": "Hi"}
    report = pipeline.run_pipeline(
        page,
        [
            {"press": "Enter"},
            {"text": {"selector": "h1", "save": "never"}},
        ],
    )
    assert report["ok"] is False
    assert len(report["steps"]) == 1
    assert report["steps"][0]["ok"] is False
    assert "unhandled dialog" in report["steps"][0]["error"]
    assert "never" not in report["saved"]

    page.dialog = None
    resumed = pipeline.run_pipeline(
        page,
        [
            {"press": "Enter"},
            {"text": {"selector": "h1", "save": "after"}},
        ],
        stop_on_error=False,
    )
    assert resumed["ok"] is True
    assert resumed["saved"] == {"after": "Hello World"}


def test_pipeline_records_oserror_as_step_error() -> None:
    page: Any = _StubPage()
    page.shot_error = True
    report = pipeline.run_pipeline(
        page,
        [
            {"shot": {"path": "/unwritable/page.png"}},
            {"text": {"selector": "h1", "save": "later"}},
        ],
    )
    assert report["ok"] is False
    assert len(report["steps"]) == 1
    assert report["steps"][0]["ok"] is False
    assert "permission denied" in report["steps"][0]["error"]
    assert "later" not in report["saved"]


def test_pipeline_runs_with_mock_rules_and_reports_stats() -> None:
    page: Any = _StubPage()
    rules = mock.parse_mock_rules([{"url": "https://example.com/api/*", "body_json": {"ok": True}}])
    report = pipeline.run_pipeline(
        page,
        [{"open": "https://example.com"}],
        mock_rules=rules,
    )
    assert report["ok"] is True
    assert ("mock_requests", 1) in page.seen
    assert report["mock"] == {
        "rules": 1,
        "matched": 1,
        "fulfilled": 1,
        "continued_request": 0,
        "continued_response": 0,
        "failed": 0,
        "passthrough": 0,
    }


def test_pipeline_reports_real_action_name_on_step_validation_error() -> None:
    page: Any = _StubPage()
    report = pipeline.run_pipeline(
        page,
        [{"fill": {"selector": "#q", "txt": "hello"}}],
    )
    assert report["ok"] is False
    assert report["steps"][0]["action"] == "fill"
    assert "unknown option(s)" in report["steps"][0]["error"]
