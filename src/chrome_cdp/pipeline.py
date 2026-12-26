"""Sequential JSON step runner for batching browser actions in a single call."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from . import browser, cdp, mock

SUPPORTED_ACTIONS: frozenset[str] = frozenset(
    {
        "open",
        "snap",
        "click",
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
        "wait",
        "expect",
        "eval",
        "text",
        "shot",
    }
)

_STEP_KEYS: dict[str, frozenset[str]] = {
    "open": frozenset(
        {
            "url",
            "wait",
            "timeout",
            "snap",
            "interactive",
            "selector",
            "max_depth",
            "stats",
            "max_text",
            "vision_hints",
            "redact",
            "on_dialog",
            "dialog_prompt",
        }
    ),
    "snap": frozenset(
        {
            "interactive",
            "all_refs",
            "diff",
            "selector",
            "max_depth",
            "max_text",
            "urls",
            "vision_hints",
            "stats",
            "redact",
        }
    ),
    "click": frozenset(
        {
            "ref",
            "selector",
            "xy",
            "role",
            "text",
            "button",
            "double",
            "wait_after",
            "diff",
            "on_dialog",
            "dialog_prompt",
            "upload",
        }
    ),
    "download": frozenset({"ref", "selector", "xy", "role", "text", "out", "timeout", "diff"}),
    "upload": frozenset({"ref", "selector", "files", "wait_after", "diff"}),
    "form": frozenset({"redact"}),
    "fill_form": frozenset({"values", "fields", "diff", "redact"}),
    "hover": frozenset({"ref", "selector", "xy", "role", "text", "diff"}),
    "drag": frozenset(
        {
            "ref",
            "to_ref",
            "selector",
            "to_selector",
            "xy",
            "to_xy",
            "role",
            "text",
            "touch",
            "button",
            "steps",
            "duration_ms",
            "wait_after",
            "diff",
        }
    ),
    "fill": frozenset(
        {
            "value",
            "ref",
            "selector",
            "xy",
            "role",
            "text",
            "append",
            "delay_ms",
            "submit",
            "diff",
            "on_dialog",
            "dialog_prompt",
        }
    ),
    "press": frozenset({"key", "diff", "on_dialog", "dialog_prompt"}),
    "select": frozenset({"ref", "selector", "role", "text", "value", "label", "index", "diff"}),
    "scroll": frozenset(
        {
            "direction",
            "amount",
            "ref",
            "selector",
            "text",
            "xy",
            "touch",
            "until_end",
            "max_steps",
            "load_more",
            "diff",
        }
    ),
    "wait": frozenset(
        {
            "text",
            "selector",
            "url",
            "js",
            "ms",
            "network_idle",
            "gone",
            "timeout",
            "stable",
            "stable_ms",
        }
    ),
    "expect": frozenset(
        {
            "text",
            "selector",
            "count",
            "visible",
            "gone",
            "value",
            "url",
            "title",
            "js",
            "console_errors",
            "net_failed",
            "timeout",
        }
    ),
    "eval": frozenset({"expr", "expression", "await"}),
    "text": frozenset({"selector", "markdown"}),
    "shot": frozenset({"path", "full_page", "format", "quality", "som", "selector", "ref"}),
}


def _xy_from_spec(raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    if isinstance(raw, str):
        return browser.parse_xy(raw)
    raise browser.BrowserError(f"invalid xy value: {raw!r} (expected [x, y] or 'x,y')")


def _files_from_spec(raw: Any) -> list[str]:
    if isinstance(raw, str) and raw.strip():
        return [raw]
    if (
        isinstance(raw, list)
        and raw
        and all(isinstance(item, str) and item.strip() for item in raw)
    ):
        return list(raw)
    raise browser.BrowserError(
        f"invalid files value: {raw!r} (expected a file path or non-empty list of paths)"
    )


def _parse_step(step: Any, index: int) -> tuple[str, Any, str | None]:
    if not isinstance(step, dict) or not step:
        raise browser.BrowserError(f"step {index}: expected a non-empty object")
    save_key: str | None = None
    action_keys = [k for k in step if k != "save"]
    if len(action_keys) != 1:
        raise browser.BrowserError(
            f"step {index}: expected exactly one action key, got {action_keys!r}"
        )
    action = action_keys[0]
    payload = step[action]
    allowed = _STEP_KEYS.get(action)
    if allowed is not None and isinstance(payload, dict):
        unknown = sorted(set(payload) - allowed - {"save"})
        if unknown:
            names = ", ".join(repr(name) for name in unknown)
            raise browser.BrowserError(f"step {index} ({action}): unknown option(s) {names}")
    if "save" in step and step["save"] is not None:
        save_key = str(step["save"])
    elif isinstance(payload, dict) and payload.get("save") is not None:
        save_key = str(payload["save"])
    return action, payload, save_key


def _exec_action(
    page: browser.BrowserPage,
    action: str,
    payload: Any,
    *,
    default_diff: bool,
) -> tuple[str, Any, dict[str, Any] | None]:
    opts: dict[str, Any]
    if action == "open":
        opts = {"url": payload} if isinstance(payload, str) else dict(payload)
        res = page.open(
            str(opts["url"]),
            wait=str(opts.get("wait", "load")),
            timeout=float(opts.get("timeout", 30.0)),
            snap_after=bool(opts.get("snap", False)),
            interactive=bool(opts.get("interactive", False)),
            selector=opts.get("selector"),
            max_depth=int(opts["max_depth"]) if opts.get("max_depth") is not None else None,
            stats=bool(opts.get("stats", False)),
            max_text=int(opts["max_text"]) if opts.get("max_text") is not None else 120,
            vision_hints=bool(opts.get("vision_hints", True)),
            redact=str(opts.get("redact", "sensitive")),
            on_dialog=opts.get("on_dialog"),
            dialog_prompt=opts.get("dialog_prompt"),
        )
        out: Any = res.diff or res.data
        if res.notices:
            notice_text = "\n".join(res.notices)
            if isinstance(out, str) and out:
                out = f"{out}\n{notice_text}"
            elif isinstance(out, dict):
                out = {**out, "notices": res.notices}
            else:
                out = notice_text
        return res.summary, out, res.dialog

    if action == "snap":
        opts = {} if isinstance(payload, bool) else dict(payload)
        _, snap_text = page.snap(
            interactive=bool(opts.get("interactive", False)),
            all_refs=bool(opts.get("all_refs", False)),
            diff=bool(opts.get("diff", False)),
            selector=opts.get("selector"),
            max_depth=int(opts["max_depth"]) if opts.get("max_depth") is not None else None,
            max_text=int(opts["max_text"]) if opts.get("max_text") is not None else 120,
            include_urls=bool(opts.get("urls", False)),
            vision_hints=bool(opts.get("vision_hints", True)),
            stats=bool(opts.get("stats", False)),
            redact=str(opts.get("redact", "sensitive")),
        )
        auth_fn = getattr(page, "auth_state", None)
        notice = browser.format_auth_notice(auth_fn() if callable(auth_fn) else None)
        if notice:
            snap_text = f"{snap_text}\n{notice}"
        return f"snap ({len(snap_text)} chars)", snap_text, None

    if action == "click":
        opts = {"ref": payload} if isinstance(payload, str) else dict(payload)
        res = page.click(
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            xy=_xy_from_spec(opts.get("xy")),
            role=opts.get("role"),
            text=opts.get("text"),
            button=str(opts.get("button", "left")),
            double=bool(opts.get("double", False)),
            wait_after=float(opts.get("wait_after", 0.15)),
            diff=bool(opts.get("diff", default_diff)),
            on_dialog=opts.get("on_dialog"),
            dialog_prompt=opts.get("dialog_prompt"),
            upload_files=(
                _files_from_spec(opts["upload"]) if opts.get("upload") is not None else None
            ),
        )
        return res.summary, res.format_text(), res.dialog

    if action == "download":
        opts = dict(payload)
        res = page.download(
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            xy=_xy_from_spec(opts.get("xy")),
            role=opts.get("role"),
            text=opts.get("text"),
            out_dir=Path(str(opts["out"])).expanduser() if opts.get("out") else None,
            timeout=float(opts.get("timeout", 15.0)),
            diff=bool(opts.get("diff", default_diff)),
        )
        return res.summary, res.format_text(), res.dialog

    if action == "form":
        opts = dict(payload)
        redact = str(opts.get("redact", "sensitive"))
        fields = page.form_fields(redact=redact)
        return f"form ({len(fields)} field(s))", fields, None

    if action == "fill_form":
        opts = dict(payload)
        redact = str(opts.get("redact", "sensitive"))
        if "values" in opts:
            values = opts["values"]
        elif "fields" in opts:
            values = opts["fields"]
        else:
            values = {key: value for key, value in opts.items() if key not in ("diff", "redact")}
        if not isinstance(values, (dict, list)):
            raise browser.BrowserError("fill_form values must be an object or list")
        res = page.fill_form(
            values,
            diff=bool(opts.get("diff", default_diff)),
            redact=redact,
        )
        return res.summary, res.format_text(), res.dialog

    if action == "upload":
        opts = dict(payload)
        if opts.get("files") is None:
            raise browser.BrowserError("upload step requires 'files'")
        res = page.upload(
            _files_from_spec(opts["files"]),
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            wait_after=float(opts.get("wait_after", 0.15)),
            diff=bool(opts.get("diff", default_diff)),
        )
        return res.summary, res.format_text(), res.dialog

    if action == "hover":
        opts = {"ref": payload} if isinstance(payload, str) else dict(payload)
        res = page.hover(
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            xy=_xy_from_spec(opts.get("xy")),
            role=opts.get("role"),
            text=opts.get("text"),
            diff=bool(opts.get("diff", default_diff)),
        )
        return res.summary, res.format_text(), res.dialog

    if action == "drag":
        opts = dict(payload)
        res = page.drag(
            ref=opts.get("ref"),
            to_ref=opts.get("to_ref"),
            selector=opts.get("selector"),
            to_selector=opts.get("to_selector"),
            xy=_xy_from_spec(opts.get("xy")),
            to_xy=_xy_from_spec(opts.get("to_xy")),
            role=opts.get("role"),
            text=opts.get("text"),
            touch=bool(opts.get("touch", False)),
            button=str(opts.get("button", "left")),
            steps=int(opts.get("steps", 10)),
            duration_ms=int(opts.get("duration_ms", 250)),
            wait_after=float(opts.get("wait_after", 0.15)),
            diff=bool(opts.get("diff", default_diff)),
        )
        return res.summary, res.format_text(), res.dialog

    if action == "fill":
        opts = dict(payload)
        raw_delay = opts.get("delay_ms", 0)
        res = page.fill(
            str(opts.get("value", "")),
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            xy=_xy_from_spec(opts.get("xy")),
            role=opts.get("role"),
            text=opts.get("text"),
            append=bool(opts.get("append", False)),
            delay_ms=int(raw_delay) if raw_delay is not None else 0,
            submit=bool(opts.get("submit", False)),
            diff=bool(opts.get("diff", default_diff)),
            on_dialog=opts.get("on_dialog"),
            dialog_prompt=opts.get("dialog_prompt"),
        )
        return res.summary, res.diff or res.summary, res.dialog

    if action == "press":
        opts = {"key": payload} if isinstance(payload, str) else dict(payload)
        res = page.press(
            str(opts["key"]),
            diff=bool(opts.get("diff", default_diff)),
            on_dialog=opts.get("on_dialog"),
            dialog_prompt=opts.get("dialog_prompt"),
        )
        return res.summary, res.diff or res.summary, res.dialog

    if action == "select":
        opts = dict(payload)
        raw_idx = opts.get("index")
        res = page.select(
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            role=opts.get("role"),
            text=opts.get("text"),
            value=opts.get("value"),
            label=opts.get("label"),
            index=int(raw_idx) if raw_idx is not None else None,
            diff=bool(opts.get("diff", default_diff)),
        )
        return res.summary, res.diff or res.summary, res.dialog

    if action == "scroll":
        opts = {"direction": payload} if isinstance(payload, str) else dict(payload)
        res = page.scroll(
            direction=str(opts.get("direction", "down")),
            amount=int(opts.get("amount", 500)),
            ref=opts.get("ref"),
            selector=opts.get("selector"),
            text=opts.get("text"),
            xy=_xy_from_spec(opts.get("xy")),
            touch=bool(opts.get("touch", False)),
            diff=bool(opts.get("diff", False)),
            until_end=bool(opts.get("until_end", False)),
            max_steps=int(opts.get("max_steps", 20)),
            load_more=opts.get("load_more"),
        )
        return res.summary, res.diff or res.summary, res.dialog

    if action == "wait":
        opts = {"ms": int(payload)} if isinstance(payload, (int, float)) else dict(payload)
        raw_ms = opts.get("ms")
        res = page.wait(
            text=opts.get("text"),
            selector=opts.get("selector"),
            url=opts.get("url"),
            js=opts.get("js"),
            ms=int(raw_ms) if raw_ms is not None else None,
            network_idle=bool(opts.get("network_idle", False)),
            gone=bool(opts.get("gone", False)),
            timeout=float(opts.get("timeout", 15.0)),
            stable=bool(opts.get("stable", False)),
            stable_ms=int(opts.get("stable_ms", 500)),
        )
        return res.summary, True, None

    if action == "expect":
        if not isinstance(payload, dict):
            raise browser.BrowserError("expect step requires an object")
        opts = dict(payload)
        summary = page.expect(
            text=opts.get("text"),
            selector=opts.get("selector"),
            count=int(opts["count"]) if opts.get("count") is not None else None,
            visible=bool(opts["visible"]) if opts.get("visible") is not None else None,
            gone=bool(opts.get("gone", False)),
            value=str(opts["value"]) if opts.get("value") is not None else None,
            url=opts.get("url"),
            title=opts.get("title"),
            js=opts.get("js"),
            console_errors=(
                bool(opts["console_errors"]) if opts.get("console_errors") is not None else None
            ),
            net_failed=bool(opts["net_failed"]) if opts.get("net_failed") is not None else None,
            timeout=float(opts.get("timeout", 0.0)),
        )
        return summary, True, None

    if action == "eval":
        opts = {"expr": payload} if isinstance(payload, str) else dict(payload)
        expr = str(opts.get("expr") or opts.get("expression", ""))
        val = page.eval_js(expr, await_promise=bool(opts.get("await", True)))
        return "eval ok", val, None

    if action == "text":
        opts = (
            {}
            if isinstance(payload, bool)
            else ({"selector": payload} if isinstance(payload, str) else dict(payload))
        )
        val = page.text(
            selector=opts.get("selector"),
            markdown=bool(opts.get("markdown", False)),
        )
        return f"text ({len(val)} chars)", val, None

    if action == "shot":
        opts = {"path": payload} if isinstance(payload, str) else dict(payload)
        shot_path = Path(opts["path"]).expanduser() if opts.get("path") else None
        raw_q = opts.get("quality")
        raw_fmt = str(opts["format"]) if opts.get("format") is not None else None
        sres = page.shot(
            shot_path,
            full_page=bool(opts.get("full_page", False)),
            fmt=raw_fmt,
            quality=raw_q,
            som=bool(opts.get("som", False)),
            selector=opts.get("selector"),
            ref=str(opts["ref"]) if opts.get("ref") is not None else None,
        )
        summary = f"shot ({len(sres.data)} bytes)" + (f" -> {shot_path}" if shot_path else "")
        out = {
            "path": str(shot_path) if shot_path else None,
            "bytes": len(sres.data),
            "marks": len(sres.som_marks),
        }
        return summary, out, None

    supported = ", ".join(sorted(SUPPORTED_ACTIONS))
    raise browser.BrowserError(f"unknown step action {action!r} (supported: {supported})")


def _write_artifact_text(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def _capture_failure_artifacts(
    page: browser.BrowserPage,
    report: dict[str, Any],
    directory: Path,
    console: list[dict[str, Any]],
) -> None:
    created = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    if created and os.name != "nt":
        directory.chmod(0o700)
    artifacts: dict[str, str] = {}
    try:
        shot_path = directory / "failure.png"
        page.shot(shot_path, full_page=False)
        if shot_path.exists():
            if os.name != "nt":
                shot_path.chmod(0o600)
            artifacts["screenshot"] = str(shot_path)
    except (browser.BrowserError, cdp.CDPError, OSError):
        pass
    try:
        _, snap_text = page.snap(vision_hints=False)
        snap_path = directory / "failure.snap.txt"
        _write_artifact_text(snap_path, snap_text)
        artifacts["snapshot"] = str(snap_path)
    except (browser.BrowserError, cdp.CDPError, OSError):
        pass
    try:
        if not console:
            console = page.console_logs(wait_ms=0)
        console_path = directory / "console.json"
        _write_artifact_text(
            console_path,
            json.dumps(console, ensure_ascii=False, indent=2),
        )
        artifacts["console"] = str(console_path)
    except (browser.BrowserError, cdp.CDPError, OSError):
        pass
    try:
        net_entries = page.net_logs(wait_ms=0)
        net_path = directory / "net.json"
        _write_artifact_text(
            net_path,
            json.dumps(net_entries[-100:], ensure_ascii=False, indent=2),
        )
        artifacts["net"] = str(net_path)
    except (browser.BrowserError, cdp.CDPError, OSError):
        pass
    report_path = directory / "report.json"
    artifacts["report"] = str(report_path)
    report["artifacts"] = artifacts
    _write_artifact_text(
        report_path,
        json.dumps(report, ensure_ascii=False, indent=2),
    )


def run_pipeline(
    page: browser.BrowserPage,
    steps: list[dict[str, Any]],
    *,
    stop_on_error: bool = True,
    default_diff: bool = False,
    mock_rules: list[mock.MockRule] | None = None,
    artifact_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute a sequential list of step objects against ``page``."""
    saved: dict[str, Any] = {}
    log: list[dict[str, Any]] = []
    console: list[dict[str, Any]] = []
    ok = True

    mock_ctx = (
        page.mock_requests(mock_rules) if mock_rules is not None else contextlib.nullcontext(None)
    )
    with mock_ctx as mock_stats:
        for idx, raw_step in enumerate(steps):
            action = "?"
            if isinstance(raw_step, dict):
                action_keys = [k for k in raw_step if k != "save"]
                if len(action_keys) == 1:
                    action = str(action_keys[0])
            try:
                action, payload, save_key = _parse_step(raw_step, idx)
                summary, out_val, dialog = _exec_action(
                    page, action, payload, default_diff=default_diff
                )
                if dialog is not None and not dialog.get("_handled"):
                    ok = False
                    dtype = dialog.get("type", "dialog")
                    dmsg = dialog.get("message", "")
                    log.append(
                        {
                            "step": idx,
                            "action": action,
                            "ok": False,
                            "summary": summary,
                            "dialog": dialog,
                            "error": f"unhandled dialog ({dtype}): {dmsg!r}",
                        }
                    )
                    if stop_on_error:
                        break
                    continue
                if save_key is not None:
                    saved[save_key] = out_val
                entry: dict[str, Any] = {
                    "step": idx,
                    "action": action,
                    "ok": True,
                    "summary": summary,
                }
                if dialog is not None:
                    entry["dialog"] = dialog
                if action in ("eval", "snap", "text", "form") and save_key is None:
                    entry["output"] = out_val
                log.append(entry)
            except (
                browser.BrowserError,
                cdp.CDPError,
                KeyError,
                TypeError,
                ValueError,
                OSError,
            ) as exc:
                ok = False
                if artifact_dir is not None and isinstance(exc, browser.ExpectError):
                    console.extend(exc.console)
                log.append({"step": idx, "action": action, "ok": False, "error": str(exc)})
                if stop_on_error:
                    break

    url, title = "", ""
    with contextlib.suppress(browser.BrowserError, cdp.CDPError):
        url, title = page.page_info()
    report: dict[str, Any] = {
        "ok": ok,
        "url": url,
        "title": title,
        "steps": log,
        "saved": saved,
    }
    if mock_stats is not None:
        report["mock"] = mock_stats.to_dict()
    if not ok and artifact_dir is not None:
        if console and not stop_on_error:
            # Keep messages from later steps without repeating the same page buffer.
            with contextlib.suppress(browser.BrowserError, cdp.CDPError, OSError):
                console.extend(page.console_logs(wait_ms=0))
            console = list({tuple(item.items()): item for item in console}.values())
        _capture_failure_artifacts(page, report, artifact_dir, console)
    return report
