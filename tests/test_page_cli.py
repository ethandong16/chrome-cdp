"""Unit tests for the page interaction CLI handlers."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from chrome_cdp import browser, cli, pipeline, profile_auth, snapshot
from chrome_cdp.cli import page


class _FakePage:
    """Minimal BrowserPage stand-in that records handler calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.snap_result = snapshot.Snapshot(url="https://example.test", title="Example", nodes=[])
        self.snap_text = "snapshot text"
        self.auth: dict[str, Any] | None = None
        self.eval_result: Any = {"ok": True}
        self.text_result = "page text"
        self.wait_result = browser.ActionResult(summary="wait condition satisfied")
        self.console_result: list[dict[str, Any]] = []
        self.net_result: list[dict[str, Any]] = []
        self.instance_dir: Path | None = None

    def __enter__(self) -> _FakePage:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def open(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("open", *args, **kwargs)
        return browser.ActionResult(summary=f"opened {args[0]}")

    def snap(self, *args: Any, **kwargs: Any) -> tuple[snapshot.Snapshot, str]:
        self._record("snap", *args, **kwargs)
        return self.snap_result, self.snap_text

    def auth_state(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        self._record("auth_state", *args, **kwargs)
        return self.auth

    def click(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("click", *args, **kwargs)
        return browser.ActionResult(summary="clicked")

    def download(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("download", *args, **kwargs)
        return browser.ActionResult(summary="downloaded report.txt")

    def upload(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("upload", *args, **kwargs)
        return browser.ActionResult(summary="uploaded")

    def fill(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("fill", *args, **kwargs)
        return browser.ActionResult(summary="filled")

    def hover(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("hover", *args, **kwargs)
        return browser.ActionResult(summary="hovered")

    def console_logs(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self._record("console_logs", *args, **kwargs)
        return self.console_result

    def net_logs(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self._record("net_logs", *args, **kwargs)
        return self.net_result

    def press(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("press", *args, **kwargs)
        return browser.ActionResult(summary="pressed")

    def form_fields(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self._record("form_fields", *args, **kwargs)
        return [
            {"type": "email", "label": "Email", "value": "a@b.c", "required": True},
            {
                "type": "textbox",
                "label": "Name",
                "value": "",
                "invalid": True,
                "validation_message": "required",
            },
        ]

    def fill_form(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("fill_form", *args, **kwargs)
        return browser.ActionResult(summary="filled 2 form field(s)")

    def select(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("select", *args, **kwargs)
        return browser.ActionResult(summary="selected")

    def scroll(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("scroll", *args, **kwargs)
        return browser.ActionResult(summary="scrolled")

    def drag(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("drag", *args, **kwargs)
        return browser.ActionResult(summary="dragged")

    def wait(self, *args: Any, **kwargs: Any) -> browser.ActionResult:
        self._record("wait", *args, **kwargs)
        return self.wait_result

    def eval_js(self, *args: Any, **kwargs: Any) -> Any:
        self._record("eval_js", *args, **kwargs)
        return self.eval_result

    def text(self, *args: Any, **kwargs: Any) -> str:
        self._record("text", *args, **kwargs)
        return self.text_result

    def shot(self, *args: Any, **kwargs: Any) -> Any:
        self._record("shot", *args, **kwargs)
        return None

    def discard_isolated(self) -> None:
        self._record("discard_isolated")

    def page_info(self) -> tuple[str, str]:
        return "https://example.com", "Example"


@pytest.fixture
def fake_page(monkeypatch: pytest.MonkeyPatch) -> _FakePage:
    fake = _FakePage()
    monkeypatch.setattr(page, "_open_page", lambda *_args, **_kwargs: fake)
    return fake


def _parse(argv: list[str]) -> Any:
    return cli.build_parser().parse_args(argv)


def _last_call(fake: _FakePage) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
    return fake.calls[-1]


def test_cmd_open_without_snap(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(["open", "https://example.test"])
    assert page.cmd_open(args) == 0

    name, argv, kwargs = fake_page.calls[0]
    assert name == "open"
    assert argv == ("https://example.test",)
    assert kwargs["snap_after"] is False
    assert capsys.readouterr().out.strip() == "opened https://example.test"


def test_cmd_open_with_snap_json(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(["open", "https://example.test", "--snap", "--json"])
    assert page.cmd_open(args) == 0

    _name, _argv, kwargs = fake_page.calls[0]
    assert kwargs["snap_after"] is True
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"] == "opened https://example.test"


def test_cmd_snap_prints_text(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(["snap"])
    assert page.cmd_snap(args) == 0

    assert [call[0] for call in fake_page.calls] == ["snap", "auth_state"]
    _name, _args, kwargs = fake_page.calls[0]
    assert kwargs["redact"] == "sensitive"
    assert capsys.readouterr().out.strip() == "snapshot text"

    assert page.cmd_snap(_parse(["snap", "--redact", "all"])) == 0
    _name, _args, kwargs = [call for call in fake_page.calls if call[0] == "snap"][-1]
    assert kwargs["redact"] == "all"
    capsys.readouterr()


def test_cmd_snap_find_passes_pattern_and_prints_filtered_text(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_page.snap_text = '@ https://example.test | Example\n> [e1] button "Save Profile"'
    args = _parse(["snap", "--find", "save profile"])
    assert page.cmd_snap(args) == 0
    _name, _args, kwargs = fake_page.calls[0]
    assert kwargs["find"] == "save profile"
    assert '> [e1] button "Save Profile"' in capsys.readouterr().out

    assert page.cmd_snap(_parse(["snap", "--find", "save", "--json"])) == 1
    assert "--find cannot be combined with --json" in capsys.readouterr().err
    assert page.cmd_snap(_parse(["snap", "--find", "save", "--diff"])) == 1
    assert "--find cannot be combined with --diff" in capsys.readouterr().err


def test_cmd_snap_appends_pending_login_notice(
    fake_page: _FakePage,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_page.instance_dir = tmp_path
    profile_auth.save_pending_login(
        tmp_path,
        url="https://app.example.test",
        source_instance="work",
        cookies=[
            {
                "name": "SID",
                "value": "secret",
                "domain": "app.example.test",
                "path": "/",
            }
        ],
    )
    assert page.cmd_snap(_parse(["snap"])) == 0
    out = capsys.readouterr().out
    assert "! login-detected" in out
    assert "chrome-cdp login --save --name work --yes" in out
    assert "secret" not in out


def test_cmd_snap_json_with_auth(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    fake_page.auth = {"required": True, "confidence": "high", "reason": "login form"}
    args = _parse(["snap", "--json"])
    assert page.cmd_snap(args) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["url"] == "https://example.test"
    assert payload["auth"]["reason"] == "login form"


def test_cmd_semantic_locator_flags(fake_page: _FakePage) -> None:
    assert page.cmd_click(_parse(["click", "--role", "button", "--text", "Save"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["role"] == "button"
    assert kwargs["text"] == "Save"

    assert page.cmd_fill(_parse(["fill", "--role", "textbox", "--text", "Email", "a@b.c"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["role"] == "textbox"
    assert kwargs["text"] == "Email"

    assert page.cmd_hover(_parse(["hover", "--role", "link", "--text", "More"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["role"] == "link"
    assert kwargs["text"] == "More"

    assert (
        page.cmd_select(_parse(["select", "--role", "combobox", "--text", "Role", "--value", "x"]))
        == 0
    )
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["role"] == "combobox"
    assert kwargs["text"] == "Role"

    assert (
        page.cmd_drag(_parse(["drag", "--role", "slider", "--text", "Volume", "--to-xy", "1,2"]))
        == 0
    )
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["role"] == "slider"
    assert kwargs["text"] == "Volume"


def test_cmd_click_ref_and_selector_with_dialog(fake_page: _FakePage) -> None:
    assert page.cmd_click(_parse(["click", "e1"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["ref"] == "e1"
    assert kwargs["selector"] is None
    assert kwargs["on_dialog"] is None

    args = _parse(["click", "--selector", "#go", "--on-dialog", "accept", "--dialog-prompt", "yes"])
    assert page.cmd_click(args) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["ref"] is None
    assert kwargs["selector"] == "#go"
    assert kwargs["on_dialog"] == "accept"
    assert kwargs["dialog_prompt"] == "yes"


def test_cmd_fill_value_and_submit(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    assert page.cmd_fill(_parse(["fill", "e1", "hello"])) == 0
    _name, args, kwargs = _last_call(fake_page)
    assert args == ("hello",)
    assert kwargs["ref"] == "e1"
    assert kwargs["submit"] is False
    assert capsys.readouterr().out.strip() == "filled"

    assert page.cmd_fill(_parse(["fill", "e1", "hello", "--submit"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["submit"] is True


def test_cmd_fill_missing_value_errors(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    assert page.cmd_fill(_parse(["fill", "e1"])) == 1
    assert fake_page.calls == []
    assert "usage: chrome-cdp fill" in capsys.readouterr().err


def test_cmd_press(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    assert page.cmd_press(_parse(["press", "Enter"])) == 0
    _name, args, _kwargs = _last_call(fake_page)
    assert args == ("Enter",)
    assert capsys.readouterr().out.strip() == "pressed"


def test_cmd_select_value_label_and_index(fake_page: _FakePage) -> None:
    assert page.cmd_select(_parse(["select", "e1", "--value", "b"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["value"] == "b"
    assert kwargs["label"] is None
    assert kwargs["index"] is None

    assert page.cmd_select(_parse(["select", "e1", "--label", "Beta"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["value"] is None
    assert kwargs["label"] == "Beta"

    assert page.cmd_select(_parse(["select", "e1", "--index", "2"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["index"] == 2


def test_cmd_scroll(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(["scroll", "down", "300", "--ref", "e1"])
    assert page.cmd_scroll(args) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["direction"] == "down"
    assert kwargs["amount"] == 300
    assert kwargs["ref"] == "e1"
    assert kwargs["touch"] is False
    assert capsys.readouterr().out.strip() == "scrolled"

    assert page.cmd_scroll(_parse(["scroll", "down", "200", "--touch"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["touch"] is True
    capsys.readouterr()

    assert (
        page.cmd_scroll(_parse(["scroll", "down", "--until-end", "--max-steps", "5", "--touch"]))
        == 0
    )
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["until_end"] is True
    assert kwargs["max_steps"] == 5
    capsys.readouterr()

    assert page.cmd_scroll(_parse(["scroll", "down", "--load-more", "More"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["load_more"] == "More"


def test_cmd_form_and_fill_form(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    assert page.cmd_form(_parse(["form", "--json"])) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["label"] == "Email"

    assert page.cmd_form(_parse(["form"])) == 0
    out = capsys.readouterr().out
    assert "Email" in out and "invalid" in out and "! form-invalid: 1 field(s)" in out

    assert page.cmd_fill_form(_parse(["fill_form", '{"Email": "x@y.z"}', "--no-diff"])) == 0
    _name, args, kwargs = _last_call(fake_page)
    assert args[0] == {"Email": "x@y.z"}
    assert kwargs["diff"] is False
    assert capsys.readouterr().out.strip() == "filled 2 form field(s)"


def test_cmd_download(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(
        ["download", "--selector", "#dl", "--out", "/tmp/dl-out", "--timeout", "5", "--json"]
    )
    assert page.cmd_download(args) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["selector"] == "#dl"
    assert kwargs["out_dir"] == Path("/tmp/dl-out")
    assert kwargs["timeout"] == 5.0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"] == "downloaded report.txt"


def test_cmd_drag(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    args = _parse(
        [
            "drag",
            "e1",
            "e2",
            "--touch",
            "--steps",
            "5",
            "--duration-ms",
            "100",
            "--button",
            "left",
        ]
    )
    assert page.cmd_drag(args) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["ref"] == "e1"
    assert kwargs["to_ref"] == "e2"
    assert kwargs["touch"] is True
    assert kwargs["steps"] == 5
    assert kwargs["duration_ms"] == 100
    assert kwargs["button"] == "left"
    assert capsys.readouterr().out.strip() == "dragged"

    assert page.cmd_drag(_parse(["drag", "--selector", "#a", "--to-xy", "20,30"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["selector"] == "#a"
    assert kwargs["to_xy"] == (20.0, 30.0)
    assert kwargs["xy"] is None


def test_cmd_wait_text_gone_and_selector(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    assert page.cmd_wait(_parse(["wait", "--text", "Ready"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["text"] == "Ready"
    assert kwargs["gone"] is False

    assert page.cmd_wait(_parse(["wait", "--selector", "#done", "--gone"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["selector"] == "#done"
    assert kwargs["gone"] is True

    assert page.cmd_wait(_parse(["wait", "--selector", "#done"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["selector"] == "#done"
    assert kwargs["gone"] is False
    assert kwargs["stable"] is False
    assert capsys.readouterr().out.splitlines()[-1] == "wait condition satisfied"

    assert page.cmd_wait(_parse(["wait", "--stable", "--stable-ms", "250"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["stable"] is True
    assert kwargs["stable_ms"] == 250
    capsys.readouterr()


def test_cmd_eval_json(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    fake_page.eval_result = {"answer": 42}
    args = _parse(["eval", "({answer: 42})"])
    assert page.cmd_eval(args) == 0
    _name, args_called, kwargs = _last_call(fake_page)
    assert args_called == ("({answer: 42})",)
    assert kwargs["await_promise"] is True
    assert json.loads(capsys.readouterr().out) == {"answer": 42}


def test_cmd_text_markdown_and_selector(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    assert page.cmd_text(_parse(["text", "--markdown"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["markdown"] is True
    assert kwargs["selector"] is None
    capsys.readouterr()

    assert page.cmd_text(_parse(["text", "--selector", "#main"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["markdown"] is False
    assert kwargs["selector"] == "#main"
    assert capsys.readouterr().out.strip() == "page text"


def test_cmd_run_from_file(
    tmp_path: Path,
    fake_page: _FakePage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    steps = [{"action": "text"}]
    source = tmp_path / "steps.json"
    source.write_text(json.dumps(steps), encoding="utf-8")

    captured: list[list[dict[str, Any]]] = []

    def fake_run_pipeline(
        _page: Any, parsed_steps: list[dict[str, Any]], **_kwargs: Any
    ) -> dict[str, Any]:
        captured.append(parsed_steps)
        return {"ok": True, "url": "https://example.test", "title": "Example", "steps": []}

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    assert page.cmd_run(_parse(["run", str(source)])) == 0
    assert captured == [steps]
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_cmd_run_from_stdin(
    fake_page: _FakePage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO('[{"action": "text"}]'))
    captured: list[list[dict[str, Any]]] = []

    def fake_run_pipeline(
        _page: Any, parsed_steps: list[dict[str, Any]], **_kwargs: Any
    ) -> dict[str, Any]:
        captured.append(parsed_steps)
        return {"ok": True, "url": "", "title": "", "steps": []}

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    assert page.cmd_run(_parse(["run", "-"])) == 0
    assert captured == [[{"action": "text"}]]
    capsys.readouterr()


def test_cmd_run_invalid_json(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    assert page.cmd_run(_parse(["run", "not json"])) == 1
    assert fake_page.calls == []
    assert "invalid JSON pipeline" in capsys.readouterr().err


def test_cmd_run_unreadable_file_raises_oserror(
    fake_page: _FakePage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny_read(_self: Path, encoding: str | None = None) -> str:
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "is_file", lambda _self: True)
    monkeypatch.setattr(Path, "read_text", deny_read)
    with pytest.raises(OSError, match="permission denied"):
        page.cmd_run(_parse(["run", "unreadable.json"]))
    assert fake_page.calls == []


def test_cmd_run_with_mock_file_wires_rules_and_validates_errors(
    tmp_path: Path,
    fake_page: _FakePage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_file = tmp_path / "mock.json"
    mock_file.write_text(
        json.dumps([{"url": "https://example.test/api/*", "status": 200, "body": "mocked"}]),
        encoding="utf-8",
    )
    captured_rules: list[Any] = []

    def fake_run_pipeline(
        _page: Any, _steps: list[dict[str, Any]], **kwargs: Any
    ) -> dict[str, Any]:
        captured_rules.append(kwargs.get("mock_rules"))
        return {"ok": True, "url": "https://example.test", "title": "Example", "steps": []}

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    assert page.cmd_run(_parse(["run", '[{"text": "h1"}]', "--mock", str(mock_file)])) == 0
    assert len(captured_rules) == 1 and len(captured_rules[0]) == 1
    assert captured_rules[0][0].url == "https://example.test/api/*"
    capsys.readouterr()

    missing_args = _parse(["run", '[{"text": "h1"}]', "--mock", str(tmp_path / "nope.json")])
    assert page.cmd_run(missing_args) == 1
    assert "mock rules file not found" in capsys.readouterr().err


def test_run_guarded_maps_errors_to_exit_code_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert page._run_guarded(lambda: 0) == 0

    def fail() -> int:
        raise browser.BrowserError("boom")

    assert page._run_guarded(fail) == 1
    assert capsys.readouterr().err.strip() == "error: boom"


def test_cmd_hover_wires_target_and_flags(fake_page: _FakePage) -> None:
    assert page.cmd_hover(_parse(["hover", "e1", "--no-diff", "--stats"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["ref"] == "e1"
    assert kwargs["selector"] is None
    assert kwargs["diff"] is False
    assert kwargs["stats"] is True

    assert page.cmd_hover(_parse(["hover", "--selector", "#go"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["selector"] == "#go"
    assert kwargs["diff"] is True

    assert page.cmd_hover(_parse(["hover", "--xy", "12,34"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["xy"] == (12.0, 34.0)


def test_cmd_console_prints_lines_and_json(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_page.console_result = [
        {
            "level": "error",
            "text": "Uncaught TypeError: boom",
            "source": "https://example.test/static/app.js",
            "line": 42,
            "timestamp": 1,
        },
        {
            "level": "log",
            "text": "plain",
            "source": "",
            "line": None,
            "timestamp": 2,
        },
    ]
    assert page.cmd_console(_parse(["console"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["wait_ms"] == 500
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "[error] Uncaught TypeError: boom  (app.js:42)"
    assert out[1] == "[log] plain"

    assert page.cmd_console(_parse(["console", "--json", "-n", "1"])) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1 and payload[0]["text"] == "plain"

    assert page.cmd_console(_parse(["console", "--wait-ms", "25"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["wait_ms"] == 25
    capsys.readouterr()


def test_cmd_console_empty_message(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    assert page.cmd_console(_parse(["console"])) == 0
    assert capsys.readouterr().out.strip() == "(no console messages)"


def test_cmd_net_table_failed_filter_and_json(
    fake_page: _FakePage, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_page.net_result = [
        {
            "method": "GET",
            "status": 200,
            "duration_ms": 4.0,
            "type": "fetch",
            "failed": False,
            "url": "https://example.test/api/ok",
        },
        {
            "method": "POST",
            "status": 500,
            "duration_ms": 12.5,
            "type": "xhr",
            "failed": True,
            "url": "https://example.test/api/bad",
        },
    ]
    assert page.cmd_net(_parse(["net"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["failed_only"] is False
    assert kwargs["wait_ms"] == 500
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["METHOD", "STATUS", "DURATION", "TYPE", "URL"]
    assert "api/ok" in out[1]
    assert "api/bad [failed]" in out[2]

    assert page.cmd_net(_parse(["net", "--failed", "--json", "-n", "1"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["failed_only"] is True
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1 and payload[0]["status"] == 500

    fake_page.net_result = [
        {
            "method": "GET",
            "status": 200,
            "type": "fetch",
            "failed": False,
            "url": "https://example.test/api/body",
            "body_path": "/tmp/bodies/001-body.json",
            "body_chars": 42,
        }
    ]
    assert page.cmd_net(_parse(["net", "--body", "--out", "/tmp/bodies", "--max-chars", "0"])) == 0
    _name, _args, kwargs = _last_call(fake_page)
    assert kwargs["include_bodies"] is True
    assert kwargs["body_out_dir"] == Path("/tmp/bodies")
    assert kwargs["max_body_chars"] == 0
    body_out = capsys.readouterr().out
    assert "body https://example.test/api/body -> /tmp/bodies/001-body.json (42 chars)" in body_out


def test_cmd_net_empty_message(fake_page: _FakePage, capsys: pytest.CaptureFixture[str]) -> None:
    assert page.cmd_net(_parse(["net"])) == 0
    assert capsys.readouterr().out.strip() == "(no network requests)"


def test_cmd_open_isolated_and_target_conflict(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _FakePage()
    open_calls: list[dict[str, Any]] = []

    def _capture_open(_args: Any, **kwargs: Any) -> _FakePage:
        open_calls.append(kwargs)
        return fake

    monkeypatch.setattr(page, "_open_page", _capture_open)
    assert page.cmd_open(_parse(["open", "https://example.test", "--isolated"])) == 0
    assert open_calls[-1]["isolated"] is True
    assert "opened https://example.test" in capsys.readouterr().out

    assert (
        page.cmd_open(_parse(["open", "https://example.test", "--isolated", "--target", "0"])) == 1
    )
    assert "--isolated cannot be combined with --target" in capsys.readouterr().err

    # Failed navigation in open --isolated rolls back the isolated context.
    def _nav_fail(*_args: Any, **_kwargs: Any) -> browser.ActionResult:
        raise browser.BrowserError("navigation failed")

    monkeypatch.setattr(fake, "open", _nav_fail)
    assert page.cmd_open(_parse(["open", "http://nonexistent.invalid", "--isolated"])) == 1
    assert any(call[0] == "discard_isolated" for call in fake.calls)
    assert "navigation failed" in capsys.readouterr().err


def test_cmd_run_isolated_uses_ephemeral_context_and_rejects_target(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import contextlib

    fake = _FakePage()
    ephemeral_used: list[bool] = []

    @contextlib.contextmanager
    def _fake_ephemeral(_args: Any, **kwargs: Any) -> Any:
        ephemeral_used.append(bool(kwargs.get("auto_start")))
        yield fake

    monkeypatch.setattr(page, "_open_ephemeral_page", _fake_ephemeral)
    monkeypatch.setattr(
        page,
        "_open_page",
        lambda *_a, **_k: pytest.fail("_open_page should not be called for run --isolated"),
    )
    monkeypatch.setattr(
        pipeline,
        "run_pipeline",
        lambda _page, _steps, **_kw: {
            "ok": True,
            "url": "https://iso.test",
            "title": "Iso",
            "steps": [],
            "saved": {},
        },
    )

    assert page.cmd_run(_parse(["run", "--isolated", '[{"text": true}]'])) == 0
    assert ephemeral_used == [True]
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert page.cmd_run(_parse(["run", "--isolated", "--target", "0", '[{"text": true}]'])) == 1
    assert "--isolated cannot be combined with --target" in capsys.readouterr().err


def test_cmd_fill_and_press_forward_on_dialog_options(fake_page: _FakePage) -> None:
    assert (
        page.cmd_fill(
            _parse(
                [
                    "fill",
                    "e1",
                    "hello",
                    "--on-dialog",
                    "accept",
                    "--dialog-prompt",
                    "yes",
                ]
            )
        )
        == 0
    )
    name, _args, kwargs = _last_call(fake_page)
    assert name == "fill"
    assert kwargs["on_dialog"] == "accept"
    assert kwargs["dialog_prompt"] == "yes"

    assert (
        page.cmd_press(
            _parse(["press", "Enter", "--on-dialog", "dismiss", "--dialog-prompt", "no"])
        )
        == 0
    )
    name, _args, kwargs = _last_call(fake_page)
    assert name == "press"
    assert kwargs["on_dialog"] == "dismiss"
    assert kwargs["dialog_prompt"] == "no"


def test_cmd_shot_and_eval_formats(
    fake_page: _FakePage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_shot(path: Path | None = None, **kwargs: Any) -> browser.ShotResult:
        fake_page.calls.append(("shot", (path,), kwargs))
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x89PNGshot")
        mark = snapshot.SomMark(
            ref="m1", tag="button", role="button", name="Save", x=1, y=2, width=10, height=10
        )
        return browser.ShotResult(
            data=b"\x89PNGshot",
            fmt=str(kwargs.get("fmt", "png")),
            path=path,
            som_marks=[mark] if kwargs.get("som") else [],
        )

    monkeypatch.setattr(fake_page, "shot", fake_shot)

    out_png = tmp_path / "shot.png"
    assert page.cmd_shot(_parse(["shot", str(out_png), "--som"])) == 0
    out_text = capsys.readouterr().out
    assert f"saved {out_png}" in out_text
    assert '[m1] button "Save"' in out_text

    assert page.cmd_shot(_parse(["shot", "--base64"])) == 0
    assert (
        capsys.readouterr().out.strip()
        == browser.ShotResult(data=b"\x89PNGshot", fmt="png").base64_data
    )

    assert page.cmd_shot(_parse(["shot", "--som", "--base64", "--json"])) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["bytes"] == len(b"\x89PNGshot")
    assert payload["marks"][0]["ref"] == "m1"
    assert "base64" in payload

    monkeypatch.setattr(fake_page, "eval_js", lambda *_a, **_k: None)
    assert page.cmd_eval(_parse(["eval", "void 0"])) == 0
    assert capsys.readouterr().out.strip() == "null"

    monkeypatch.setattr(fake_page, "eval_js", lambda *_a, **_k: True)
    assert page.cmd_eval(_parse(["eval", "true"])) == 0
    assert capsys.readouterr().out.strip() == "true"

    monkeypatch.setattr(fake_page, "eval_js", lambda *_a, **_k: {"k": 1})
    assert page.cmd_eval(_parse(["eval", "({k: 1})"])) == 0
    assert json.loads(capsys.readouterr().out) == {"k": 1}


def test_cmd_upload_and_click_upload(
    fake_page: _FakePage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert page.cmd_upload(_parse(["upload", "e3", "a.png", "b.png"])) == 0
    name, args, kwargs = _last_call(fake_page)
    assert name == "upload"
    assert args == (["a.png", "b.png"],)
    assert kwargs["ref"] == "e3" and kwargs["selector"] is None

    assert page.cmd_upload(_parse(["upload", "--selector", "#file", "a.png"])) == 0
    name, args, kwargs = _last_call(fake_page)
    assert name == "upload"
    assert args == (["a.png"],)
    assert kwargs["ref"] is None and kwargs["selector"] == "#file"

    assert page.cmd_upload(_parse(["upload", "only-one-arg"])) == 1
    assert "usage: chrome-cdp upload" in capsys.readouterr().err

    assert page.cmd_click(_parse(["click", "e4", "--upload", "a.png", "b.png"])) == 0
    name, _args, kwargs = _last_call(fake_page)
    assert name == "click"
    assert kwargs["upload_files"] == ["a.png", "b.png"]

    report = pipeline.run_pipeline(
        cast(browser.BrowserPage, fake_page),
        [
            {"upload": {"selector": "#f", "files": ["a.png", "b.png"]}},
            {"click": {"ref": "e1", "upload": "a.png"}},
        ],
    )
    assert report["ok"] is True
    by_name = {call[0]: call for call in fake_page.calls[-2:]}
    assert by_name["upload"][1] == (["a.png", "b.png"],)
    assert by_name["click"][2]["upload_files"] == ["a.png"]

    bad = pipeline.run_pipeline(
        cast(browser.BrowserPage, fake_page),
        [{"upload": {"selector": "#f", "files": []}}],
    )
    assert bad["ok"] is False
    assert "invalid files value" in bad["steps"][0]["error"]


def test_cmd_net_forwards_type_and_match_filters(fake_page: _FakePage) -> None:
    assert (
        page.cmd_net(
            _parse(["net", "--type", "fetch,xhr", "--type", "document", "--match", "/api/"])
        )
        == 0
    )
    name, _args, kwargs = _last_call(fake_page)
    assert name == "net_logs"
    assert kwargs["types"] == ["fetch,xhr", "document"]
    assert kwargs["match"] == "/api/"


def test_cmd_wait_network_idle_and_scroll_text(fake_page: _FakePage) -> None:
    assert page.cmd_scroll(_parse(["scroll", "into-view", "--text", "Social preview"])) == 0
    name, _args, kwargs = _last_call(fake_page)
    assert name == "scroll"
    assert kwargs["direction"] == "into-view"
    assert kwargs["text"] == "Social preview"

    assert page.cmd_wait(_parse(["wait", "--network-idle", "--timeout", "7"])) == 0
    name, _args, kwargs = _last_call(fake_page)
    assert name == "wait"
    assert kwargs["network_idle"] is True
    assert kwargs["timeout"] == 7.0

    report = pipeline.run_pipeline(
        cast(browser.BrowserPage, fake_page),
        [
            {"wait": {"network_idle": True, "timeout": 5}},
            {"scroll": {"direction": "into-view", "text": "Settings"}},
        ],
    )
    assert report["ok"] is True
    by_name = {call[0]: call for call in fake_page.calls[-2:]}
    assert by_name["wait"][2]["network_idle"] is True
    assert by_name["scroll"][2]["text"] == "Settings"


def test_cmd_open_forwards_selector_and_max_depth(fake_page: _FakePage) -> None:
    assert (
        page.cmd_open(
            _parse(
                ["open", "https://example.com", "--snap", "--selector", "main", "--max-depth", "3"]
            )
        )
        == 0
    )
    name, _args, kwargs = _last_call(fake_page)
    assert name == "open"
    assert kwargs["selector"] == "main"
    assert kwargs["max_depth"] == 3

    report = pipeline.run_pipeline(
        cast(browser.BrowserPage, fake_page),
        [
            {
                "open": {
                    "url": "https://example.com",
                    "snap": True,
                    "selector": "main",
                    "max_depth": 2,
                }
            }
        ],
    )
    assert report["ok"] is True
    assert fake_page.calls[-1][2]["selector"] == "main"
    assert fake_page.calls[-1][2]["max_depth"] == 2
