"""Agent-native page interaction CLI commands."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .. import browser, cdp, mock, pipeline, profile_auth, server, targets
from . import common


def _open_page(
    args: argparse.Namespace,
    *,
    auto_start: bool = True,
    new_tab: bool = False,
    isolated: bool = False,
) -> browser.BrowserPage:
    current, directory = common.require_running(args, auto_start=auto_start)
    kwargs: dict[str, Any] = {
        "bind": current.bind,
        "target_spec": getattr(args, "target", None),
        "instance_dir": directory,
        "new_tab": new_tab,
    }
    if isolated:
        kwargs["isolated"] = True
    return browser.BrowserPage.connect(current.port, **kwargs)


@contextlib.contextmanager
def _open_ephemeral_page(
    args: argparse.Namespace,
    *,
    auto_start: bool = True,
) -> Iterator[browser.BrowserPage]:
    current, directory = common.require_running(args, auto_start=auto_start)
    with browser.BrowserPage.connect_ephemeral(
        current.port,
        bind=current.bind,
        instance_dir=directory,
    ) as page:
        yield page


def _print_action(res: browser.ActionResult, *, as_json: bool = False) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "summary": res.summary,
                    "diff": res.diff,
                    "dialog": res.dialog,
                    "data": res.data,
                    "stats": res.stats,
                    "notices": res.notices,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(res.format_text())


def _run_guarded(fn: Any) -> int:
    try:
        return int(fn())
    except (browser.BrowserError, targets.TargetError, cdp.CDPError, server.ServerError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_open(args: argparse.Namespace) -> int:
    def _do() -> int:
        isolated = bool(getattr(args, "isolated", False))
        if isolated and getattr(args, "target", None):
            raise browser.BrowserError("--isolated cannot be combined with --target")
        open_kwargs: dict[str, Any] = {
            "auto_start": True,
            "new_tab": bool(args.new_tab),
        }
        if isolated:
            open_kwargs["isolated"] = True
        with _open_page(args, **open_kwargs) as page:
            try:
                res = page.open(
                    args.url,
                    wait=args.wait,
                    timeout=float(args.timeout),
                    snap_after=bool(args.snap),
                    interactive=bool(args.interactive),
                    selector=args.selector,
                    max_depth=args.max_depth,
                    stats=bool(args.stats),
                    redact=args.redact,
                )
            except BaseException:
                if isolated:
                    page.discard_isolated()
                raise
            pending_notice = profile_auth.pending_login_notice(getattr(page, "instance_dir", None))
        if pending_notice:
            res.notices.append(pending_notice)
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_snap(args: argparse.Namespace) -> int:
    def _do() -> int:
        if args.find and args.diff:
            raise browser.BrowserError("--find cannot be combined with --diff")
        if args.find and args.json:
            raise browser.BrowserError("--find cannot be combined with --json")
        with _open_page(args, auto_start=False) as page:
            snap_obj, text = page.snap(
                interactive=bool(args.interactive),
                all_refs=bool(args.all_refs),
                diff=bool(args.diff),
                selector=args.selector,
                max_depth=args.max_depth,
                max_text=int(args.max_text),
                include_urls=bool(args.urls),
                vision_hints=not bool(args.no_vision_hints),
                stats=bool(args.stats),
                find=args.find,
                redact=args.redact,
            )
            auth = page.auth_state()
            pending_notice = profile_auth.pending_login_notice(getattr(page, "instance_dir", None))
        notice = browser.format_auth_notice(auth)
        if args.json:
            payload = snap_obj.to_dict(redact=args.redact)
            if auth is not None:
                payload["auth"] = auth
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            if notice:
                text = f"{text}\n{notice}"
            if pending_notice:
                text = f"{text}\n{pending_notice}"
            print(text)
        return 0

    return _run_guarded(_do)


def cmd_click(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        button = "right" if args.right else args.button
        with _open_page(args, auto_start=False) as page:
            res = page.click(
                ref=args.ref,
                selector=args.selector,
                xy=xy,
                role=args.role,
                text=args.text,
                button=button,
                double=bool(args.double),
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
                on_dialog=args.on_dialog,
                dialog_prompt=args.dialog_prompt,
                upload_files=args.upload,
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_form(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            fields = page.form_fields(redact=args.redact)
        if args.json:
            print(json.dumps(fields, ensure_ascii=False, indent=2))
        elif not fields:
            print("(no form fields)")
        else:
            headers = ("TYPE", "LABEL", "VALUE", "FLAGS")
            rows: list[tuple[str, str, str, str]] = []
            for item in fields:
                flags: list[str] = []
                if item.get("required"):
                    flags.append("required")
                if item.get("disabled"):
                    flags.append("disabled")
                if item.get("read_only"):
                    flags.append("readonly")
                if item.get("invalid"):
                    flags.append("invalid")
                if item.get("visible") is False:
                    flags.append("hidden")
                value = item.get("value")
                if isinstance(value, list):
                    value_text = ", ".join(str(part) for part in value)
                elif isinstance(value, bool):
                    value_text = "true" if value else "false"
                else:
                    value_text = str(value or "")
                label = str(item.get("label") or item.get("name") or item.get("id") or "")
                rows.append(
                    (
                        str(item.get("type") or item.get("tag") or "-"),
                        label,
                        value_text,
                        " ".join(flags),
                    )
                )
            widths = [
                max(len(head), *(len(row[index]) for row in rows))
                for index, head in enumerate(headers)
            ]
            print("  ".join(headers[i].ljust(widths[i]) for i in range(4)).rstrip())
            for row in rows:
                print("  ".join(row[i].ljust(widths[i]) for i in range(4)).rstrip())
            invalid = [item for item in fields if item.get("invalid")]
            if invalid:
                print(f"! form-invalid: {len(invalid)} field(s)")
        return 0

    return _run_guarded(_do)


def cmd_fill_form(args: argparse.Namespace) -> int:
    def _do() -> int:
        payload = _load_json_payload(args.source)
        if not isinstance(payload, (dict, list)):
            raise browser.BrowserError(
                "fill_form expects a JSON object mapping fields to values or a list of entries"
            )
        values: dict[str, Any] | list[dict[str, Any]]
        if (
            isinstance(payload, dict)
            and "values" in payload
            and isinstance(payload["values"], (dict, list))
        ):
            raw_values = payload["values"]
            values = raw_values if isinstance(raw_values, (dict, list)) else {}
        else:
            values = payload if isinstance(payload, (dict, list)) else {}
        with _open_page(args, auto_start=False) as page:
            res = page.fill_form(
                values,
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
                redact=args.redact,
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_download(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        out_dir = Path(args.out).expanduser() if args.out else None
        with _open_page(args, auto_start=False) as page:
            res = page.download(
                ref=args.ref,
                selector=args.selector,
                xy=xy,
                role=args.role,
                text=args.text,
                out_dir=out_dir,
                timeout=float(args.timeout),
                diff=bool(args.diff),
                stats=bool(args.stats),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_upload(args: argparse.Namespace) -> int:
    def _do() -> int:
        if args.selector:
            ref: str | None = None
            files = list(args.target_or_files)
        elif len(args.target_or_files) >= 2:
            ref = args.target_or_files[0]
            files = list(args.target_or_files[1:])
        else:
            raise browser.BrowserError(
                "usage: chrome-cdp upload <ref> <file>... or upload --selector CSS <file>..."
            )
        with _open_page(args, auto_start=False) as page:
            res = page.upload(
                files,
                ref=ref,
                selector=args.selector,
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_hover(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        with _open_page(args, auto_start=False) as page:
            res = page.hover(
                ref=args.ref,
                selector=args.selector,
                xy=xy,
                role=args.role,
                text=args.text,
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def _format_console_entry(entry: dict[str, Any]) -> str:
    level = str(entry.get("level") or "log")
    text = str(entry.get("text") or "")
    source = str(entry.get("source") or "")
    location = ""
    if source:
        name = source
        parsed = urllib.parse.urlsplit(source)
        if parsed.scheme and parsed.netloc:
            name = parsed.path.rsplit("/", 1)[-1] or parsed.netloc
        line = entry.get("line")
        location = f"({name}:{line})" if isinstance(line, int) else f"({name})"
    suffix = f"  {location}" if location else ""
    return f"[{level}] {text}{suffix}"


def cmd_console(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            entries = page.console_logs(wait_ms=int(args.wait_ms))
        limit = max(0, int(args.limit))
        if limit:
            entries = entries[-limit:]
        if args.json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
        elif not entries:
            print("(no console messages)")
        else:
            for entry in entries:
                print(_format_console_entry(entry))
        return 0

    return _run_guarded(_do)


def _format_net_table(entries: list[dict[str, Any]]) -> str:
    headers = ("METHOD", "STATUS", "DURATION", "TYPE", "URL")
    rows: list[tuple[str, str, str, str, str]] = []
    for entry in entries:
        method = str(entry.get("method") or "-")
        status = entry.get("status")
        status_text = str(status) if isinstance(status, int) else "-"
        duration = entry.get("duration_ms")
        duration_text = f"{float(duration):.0f}ms" if isinstance(duration, (int, float)) else "-"
        type_text = str(entry.get("type") or "-")
        url = str(entry.get("url") or "")
        if entry.get("failed"):
            url = f"{url} [failed]"
        rows.append((method, status_text, duration_text, type_text, url))
    widths = [max(len(head), *(len(row[i]) for row in rows)) for i, head in enumerate(headers)]
    lines = ["  ".join(head.ljust(widths[i]) for i, head in enumerate(headers)).rstrip()]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def cmd_net(args: argparse.Namespace) -> int:
    def _do() -> int:
        body_out = Path(args.out).expanduser() if getattr(args, "out", None) else None
        include_bodies = bool(getattr(args, "body", False) or body_out is not None)
        with _open_page(args, auto_start=False) as page:
            entries = page.net_logs(
                wait_ms=int(args.wait_ms),
                failed_only=bool(args.failed),
                types=args.types,
                match=args.match,
                include_bodies=include_bodies,
                body_out_dir=body_out,
                max_body_chars=int(getattr(args, "max_chars", 2000)),
            )
        limit = max(0, int(args.limit))
        if limit:
            entries = entries[-limit:]
        if args.json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
        elif not entries:
            print("(no network requests)")
        else:
            print(_format_net_table(entries))
            if include_bodies:
                for entry in entries:
                    if "body_path" in entry:
                        print(
                            f"body {entry['url']} -> {entry['body_path']} "
                            f"({entry.get('body_chars', 0)} chars)"
                        )
                    elif "body" in entry:
                        preview = str(entry["body"]).replace("\n", " ")
                        print(f"body {entry['url']}: {preview}")
        return 0

    return _run_guarded(_do)


def cmd_fill(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        if args.value is not None:
            ref: str | None = args.target_or_value
            value = args.value
        elif (
            args.selector
            or xy is not None
            or args.append
            or getattr(args, "role", None)
            or getattr(args, "text", None)
        ):
            ref = None
            value = args.target_or_value
        else:
            raise browser.BrowserError(
                "usage: chrome-cdp fill <ref> <value>, "
                "fill --selector CSS <value>, fill --role ROLE --text TEXT <value>, "
                "or fill --append <value>"
            )
        with _open_page(args, auto_start=False) as page:
            res = page.fill(
                value,
                ref=ref,
                selector=args.selector,
                xy=xy,
                role=getattr(args, "role", None),
                text=getattr(args, "text", None),
                append=bool(args.append),
                delay_ms=int(args.delay_ms),
                submit=bool(args.submit),
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
                on_dialog=args.on_dialog,
                dialog_prompt=args.dialog_prompt,
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_press(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            res = page.press(
                args.key,
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
                on_dialog=args.on_dialog,
                dialog_prompt=args.dialog_prompt,
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_select(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            res = page.select(
                ref=args.ref,
                selector=args.selector,
                role=args.role,
                text=args.text,
                value=args.value,
                label=args.label,
                index=args.index,
                diff=not bool(args.no_diff),
                stats=bool(args.stats),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_scroll(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        with _open_page(args, auto_start=False) as page:
            res = page.scroll(
                direction=args.direction,
                amount=int(args.amount),
                ref=args.ref,
                selector=args.selector,
                text=args.text,
                xy=xy,
                touch=bool(getattr(args, "touch", False)),
                diff=bool(args.diff),
                stats=bool(args.stats),
                until_end=bool(getattr(args, "until_end", False)),
                max_steps=int(getattr(args, "max_steps", 20)),
                load_more=getattr(args, "load_more", None),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_drag(args: argparse.Namespace) -> int:
    def _do() -> int:
        xy = browser.parse_xy(args.xy) if args.xy else None
        to_xy = browser.parse_xy(args.to_xy) if args.to_xy else None
        with _open_page(args, auto_start=False) as page:
            res = page.drag(
                ref=args.from_ref,
                to_ref=args.to_ref,
                selector=args.selector,
                to_selector=args.to_selector,
                xy=xy,
                to_xy=to_xy,
                role=args.role,
                text=args.text,
                touch=bool(args.touch),
                button=args.button,
                steps=int(args.steps),
                duration_ms=int(args.duration_ms),
                diff=not bool(args.no_diff),
                full_snap=bool(args.full),
                stats=bool(args.stats),
            )
        _print_action(res, as_json=bool(args.json))
        return 0

    return _run_guarded(_do)


def cmd_wait(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            res = page.wait(
                text=args.text,
                selector=args.selector,
                url=args.url,
                js=args.js,
                ms=args.ms,
                network_idle=bool(args.network_idle),
                gone=bool(args.gone),
                timeout=float(args.timeout),
                stable=bool(getattr(args, "stable", False)),
                stable_ms=int(getattr(args, "stable_ms", 500)),
            )
        print(res.summary)
        return 0

    return _run_guarded(_do)


def cmd_eval(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            val = page.eval_js(args.expression, await_promise=not bool(args.no_await))
        if args.json or isinstance(val, (dict, list)):
            print(json.dumps(val, ensure_ascii=False, indent=2))
        elif val is None:
            print("null")
        elif isinstance(val, bool):
            print("true" if val else "false")
        else:
            print(val)
        return 0

    return _run_guarded(_do)


def cmd_text(args: argparse.Namespace) -> int:
    def _do() -> int:
        with _open_page(args, auto_start=False) as page:
            out = page.text(selector=args.selector, markdown=bool(args.markdown))
        print(out)
        return 0

    return _run_guarded(_do)


def cmd_shot(args: argparse.Namespace) -> int:
    def _do() -> int:
        explicit_path = Path(args.path).expanduser() if args.path else None
        fmt = browser.infer_shot_format(getattr(args, "format", None), explicit_path)
        out_path: Path | None
        if explicit_path is not None:
            out_path = explicit_path
        elif args.base64:
            out_path = None
        else:
            out_path = Path(f"chrome-cdp-shot.{fmt}")

        with _open_page(args, auto_start=False) as page:
            sres = page.shot(
                out_path,
                full_page=bool(args.full_page),
                fmt=fmt,
                quality=args.quality,
                som=bool(args.som),
                max_marks=int(args.max_marks),
                selector=args.selector,
                ref=getattr(args, "ref", None),
            )

        if args.json:
            payload: dict[str, Any] = {
                "path": str(sres.path) if sres.path else None,
                "format": sres.fmt,
                "bytes": len(sres.data),
                "marks": [
                    {
                        "ref": m.ref,
                        "role": m.role or m.tag,
                        "name": m.name,
                        "center": list(m.center),
                        "in_shadow": m.in_shadow,
                    }
                    for m in sres.som_marks
                ],
            }
            if args.base64:
                payload["base64"] = sres.base64_data
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.base64:
            print(sres.base64_data)
            return 0

        print(f"saved {sres.path} ({len(sres.data)} bytes)")
        legend = sres.format_legend()
        if legend:
            print(legend)
        return 0

    return _run_guarded(_do)


def _load_json_payload(source: str, *, label: str = "JSON") -> Any:
    raw = sys.stdin.read() if source == "-" else None
    if raw is None:
        candidate = Path(source).expanduser()
        raw = candidate.read_text(encoding="utf-8") if candidate.is_file() else source
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise browser.BrowserError(f"invalid {label}: {exc}") from exc


def _load_steps(source: str) -> list[dict[str, Any]]:
    parsed = _load_json_payload(source, label="JSON pipeline")
    if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
        parsed = parsed["steps"]
    if not isinstance(parsed, list):
        raise browser.BrowserError("pipeline must be a JSON array of step objects")
    return parsed


def cmd_run(args: argparse.Namespace) -> int:
    def _do() -> int:
        isolated = bool(getattr(args, "isolated", False))
        if isolated and getattr(args, "target", None):
            raise browser.BrowserError("--isolated cannot be combined with --target")
        steps = _load_steps(args.source)
        mock_path = getattr(args, "mock", None)
        try:
            mock_rules = mock.load_mock_rules(mock_path) if mock_path else None
        except mock.MockError as exc:
            raise browser.BrowserError(str(exc)) from exc
        page_cm: contextlib.AbstractContextManager[browser.BrowserPage] = (
            _open_ephemeral_page(args, auto_start=True)
            if isolated
            else _open_page(args, auto_start=True)
        )
        with page_cm as page:
            kwargs: dict[str, Any] = {
                "stop_on_error": not bool(args.continue_on_error),
                "default_diff": bool(args.diff),
            }
            if mock_rules is not None:
                kwargs["mock_rules"] = mock_rules
            if getattr(args, "artifacts", None):
                kwargs["artifact_dir"] = Path(args.artifacts).expanduser()
            report = pipeline.run_pipeline(page, steps, **kwargs)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    return _run_guarded(_do)


def _add_target_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--name", help="instance name (default: $CHROME_CDP_NAME or default)")
    parser.add_argument("--target", help="tab index, target ID prefix, or part of its title or URL")


def _add_semantic_locator_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--role",
        help="accessible role locator, such as button or textbox",
    )
    parser.add_argument(
        "--text",
        help="accessible name or visible text locator (can be combined with --role)",
    )


def register_page_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    open_p = sub.add_parser("open", help="open a URL (starts Chrome automatically if stopped)")
    _add_target_flags(open_p)
    open_p.add_argument("url", help="URL to open, such as https://example.com")
    open_p.add_argument("--new-tab", action="store_true", help="open the URL in a new tab")
    open_p.add_argument(
        "--isolated",
        action="store_true",
        help="open in a new isolated browser context with separate cookies and storage",
    )
    open_p.add_argument(
        "--wait",
        choices=("none", "domcontentloaded", "load", "networkidle"),
        default="load",
        help="point at which navigation finishes (default: load)",
    )
    open_p.add_argument(
        "--timeout", type=float, default=30.0, help="navigation timeout in seconds (default: 30)"
    )
    open_p.add_argument(
        "--snap",
        action="store_true",
        help="print a compressed accessibility snapshot after opening",
    )
    open_p.add_argument(
        "-i", "--interactive", action="store_true", help="show only interactive controls in --snap"
    )
    open_p.add_argument(
        "--selector",
        help="limit --snap to a CSS selector (supports >>> for open shadow roots)",
    )
    open_p.add_argument("--max-depth", type=int, help="limit --snap tree depth")
    open_p.add_argument("--stats", action="store_true", help="include snapshot size statistics")
    open_p.add_argument(
        "--redact",
        choices=("sensitive", "all", "off"),
        default="sensitive",
        help="control field-value redaction in snapshots (default: sensitive)",
    )
    open_p.add_argument("--json", action="store_true", help="print output as JSON")
    open_p.set_defaults(func=cmd_open)

    snap_p = sub.add_parser("snap", help="capture a compressed accessibility snapshot")
    _add_target_flags(snap_p)
    snap_p.add_argument(
        "-i", "--interactive", action="store_true", help="show only interactive controls"
    )
    snap_p.add_argument(
        "--all-refs", action="store_true", help="assign [eN] references to all nodes"
    )
    snap_p.add_argument(
        "--diff",
        action="store_true",
        help="show changes since the previous snapshot of the same scope",
    )
    snap_p.add_argument(
        "--selector",
        help="limit snapshot to a CSS selector (supports >>> for open shadow roots)",
    )
    snap_p.add_argument("--max-depth", type=int, help="limit snapshot tree depth")
    snap_p.add_argument(
        "--max-text",
        type=int,
        default=120,
        help="maximum characters per text node (default: 120)",
    )
    snap_p.add_argument("--urls", action="store_true", help="include link URLs")
    snap_p.add_argument(
        "--no-vision-hints",
        action="store_true",
        help="omit [cN] coordinate hints for visual regions",
    )
    snap_p.add_argument("--stats", action="store_true", help="include snapshot size statistics")
    snap_p.add_argument(
        "--find",
        metavar="REGEX",
        help="show snapshot lines matching a case-insensitive regular expression with context",
    )
    snap_p.add_argument(
        "--redact",
        choices=("sensitive", "all", "off"),
        default="sensitive",
        help="control field-value redaction in snapshots (default: sensitive)",
    )
    snap_p.add_argument("--json", action="store_true", help="print output as JSON")
    snap_p.set_defaults(func=cmd_snap)

    click_p = sub.add_parser("click", help="click a reference, CSS selector, or viewport point")
    _add_target_flags(click_p)
    click_p.add_argument("ref", nargs="?", help="cached reference such as e1, m2, or c1")
    click_p.add_argument(
        "--selector",
        help="CSS selector (supports >>> for open shadow roots)",
    )
    click_p.add_argument("--xy", help="viewport coordinates X,Y, such as 420,310")
    _add_semantic_locator_flags(click_p)
    click_p.add_argument(
        "--button",
        choices=("left", "right", "middle"),
        default="left",
        help="mouse button to click (default: left)",
    )
    click_p.add_argument("--right", action="store_true", help="perform a secondary click")
    click_p.add_argument("--double", action="store_true", help="perform a double-click")
    click_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    click_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    click_p.add_argument(
        "--on-dialog",
        choices=("accept", "dismiss"),
        help="handle a JavaScript alert, confirm, or prompt opened by the click",
    )
    click_p.add_argument("--dialog-prompt", help="response text for a JavaScript prompt dialog")
    click_p.add_argument(
        "--upload",
        nargs="+",
        metavar="FILE",
        help="supply one or more files when the click opens a file picker",
    )
    click_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    click_p.add_argument("--json", action="store_true", help="print output as JSON")
    click_p.set_defaults(func=cmd_click)

    form_p = sub.add_parser("form", help="list form fields, values, options, and validation state")
    _add_target_flags(form_p)
    form_p.add_argument(
        "--redact",
        choices=("sensitive", "all", "off"),
        default="sensitive",
        help="control field-value redaction (default: sensitive)",
    )
    form_p.add_argument("--json", action="store_true", help="print output as JSON")
    form_p.set_defaults(func=cmd_form)

    fill_form_p = sub.add_parser(
        "fill_form",
        help="fill multiple form fields from JSON",
    )
    _add_target_flags(fill_form_p)
    fill_form_p.add_argument(
        "source",
        help="inline JSON object or array, path to a JSON file, or - for standard input",
    )
    fill_form_p.add_argument(
        "--redact",
        choices=("sensitive", "all", "off"),
        default="sensitive",
        help="control field-value redaction (default: sensitive)",
    )
    fill_form_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    fill_form_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    fill_form_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    fill_form_p.add_argument("--json", action="store_true", help="print output as JSON")
    fill_form_p.set_defaults(func=cmd_fill_form)

    download_p = sub.add_parser("download", help="click a control and wait for a download")
    _add_target_flags(download_p)
    download_p.add_argument("ref", nargs="?", help="cached reference to click")
    download_p.add_argument(
        "--selector",
        help="CSS selector to click (supports >>> for open shadow roots)",
    )
    download_p.add_argument("--xy", metavar="X,Y", help="viewport coordinates X,Y")
    _add_semantic_locator_flags(download_p)
    download_p.add_argument("--out", metavar="DIR", help="directory for downloaded files")
    download_p.add_argument(
        "--timeout", type=float, default=15.0, help="download timeout in seconds (default: 15)"
    )
    download_p.add_argument("--diff", action="store_true", help="include a post-action diff")
    download_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    download_p.add_argument("--json", action="store_true", help="print output as JSON")
    download_p.set_defaults(func=cmd_download)

    upload_p = sub.add_parser("upload", help="select local files for a file input")
    _add_target_flags(upload_p)
    upload_p.add_argument(
        "target_or_files",
        nargs="+",
        help="reference followed by file paths, or file paths when using --selector",
    )
    upload_p.add_argument(
        "--selector",
        help="CSS selector for <input type=file> (supports >>> for open shadow roots)",
    )
    upload_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    upload_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    upload_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    upload_p.add_argument("--json", action="store_true", help="print output as JSON")
    upload_p.set_defaults(func=cmd_upload)

    hover_p = sub.add_parser(
        "hover",
        help="move the pointer over a reference, CSS selector, or viewport point",
    )
    _add_target_flags(hover_p)
    hover_p.add_argument("ref", nargs="?", help="cached reference such as e1, m2, or c1")
    hover_p.add_argument(
        "--selector",
        help="CSS selector (supports >>> for open shadow roots)",
    )
    hover_p.add_argument("--xy", help="viewport coordinates X,Y, such as 420,310")
    _add_semantic_locator_flags(hover_p)
    hover_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    hover_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    hover_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    hover_p.add_argument("--json", action="store_true", help="print output as JSON")
    hover_p.set_defaults(func=cmd_hover)

    console_p = sub.add_parser("console", help="show console messages and page errors")
    _add_target_flags(console_p)
    console_p.add_argument(
        "-n",
        "--limit",
        type=int,
        default=50,
        help="maximum number of recent entries to print (default: 50)",
    )
    console_p.add_argument(
        "--wait-ms",
        type=int,
        default=500,
        help="milliseconds to collect live events (default: 500)",
    )
    console_p.add_argument("--json", action="store_true", help="print output as JSON")
    console_p.set_defaults(func=cmd_console)

    net_p = sub.add_parser("net", help="show resource timings, failed loads, and network requests")
    _add_target_flags(net_p)
    net_p.add_argument(
        "--failed",
        action="store_true",
        help="show only failed requests (HTTP status 400 or higher)",
    )
    net_p.add_argument(
        "--type",
        action="append",
        dest="types",
        help="filter by resource type, comma-separated or repeatable, such as fetch,xhr",
    )
    net_p.add_argument("--match", metavar="REGEX", help="filter requests by URL regular expression")
    net_p.add_argument(
        "--body",
        action="store_true",
        help="include captured response bodies up to --max-chars",
    )
    net_p.add_argument("--out", metavar="DIR", help="write full captured response bodies to DIR")
    net_p.add_argument(
        "--max-chars",
        type=int,
        default=2000,
        help="maximum inline body characters per entry (0 omits previews; default: 2000)",
    )
    net_p.add_argument(
        "-n",
        "--limit",
        type=int,
        default=50,
        help="maximum number of recent entries to print (default: 50)",
    )
    net_p.add_argument(
        "--wait-ms",
        type=int,
        default=500,
        help="milliseconds to collect live events (default: 500)",
    )
    net_p.add_argument("--json", action="store_true", help="print output as JSON")
    net_p.set_defaults(func=cmd_net)

    fill_p = sub.add_parser("fill", help="replace or append text in a field")
    _add_target_flags(fill_p)
    fill_p.add_argument(
        "target_or_value",
        help="reference (followed by value), or value when using --selector, --xy, or --append",
    )
    fill_p.add_argument("value", nargs="?", help="text to enter when the first argument is a ref")
    fill_p.add_argument(
        "--selector",
        help="CSS selector (supports >>> for open shadow roots)",
    )
    fill_p.add_argument("--xy", help="viewport coordinates X,Y")
    _add_semantic_locator_flags(fill_p)
    fill_p.add_argument(
        "--append",
        action="store_true",
        help="append text without clearing (types into the focused field if no target is given)",
    )
    fill_p.add_argument(
        "--delay-ms",
        type=int,
        default=0,
        help="delay in milliseconds between typed characters (default: 0)",
    )
    fill_p.add_argument("--submit", action="store_true", help="press Enter after entering text")
    fill_p.add_argument(
        "--on-dialog",
        choices=("accept", "dismiss"),
        help="handle a JavaScript alert, confirm, or prompt opened by fill",
    )
    fill_p.add_argument("--dialog-prompt", help="response text for a JavaScript prompt dialog")
    fill_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    fill_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    fill_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    fill_p.add_argument("--json", action="store_true", help="print output as JSON")
    fill_p.set_defaults(func=cmd_fill)

    press_p = sub.add_parser(
        "press",
        help="press a key or keyboard shortcut, such as Enter or Control+a",
    )
    _add_target_flags(press_p)
    press_p.add_argument("key", help="key name or shortcut chord")
    press_p.add_argument(
        "--on-dialog",
        choices=("accept", "dismiss"),
        help="handle a JavaScript alert, confirm, or prompt opened by press",
    )
    press_p.add_argument("--dialog-prompt", help="response text for a JavaScript prompt dialog")
    press_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    press_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    press_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    press_p.add_argument("--json", action="store_true", help="print output as JSON")
    press_p.set_defaults(func=cmd_press)

    sel_p = sub.add_parser("select", help="choose an option in a <select> element")
    _add_target_flags(sel_p)
    sel_p.add_argument("ref", nargs="?", help="cached reference for the <select> element")
    sel_p.add_argument("--selector", help="CSS selector (supports >>> for open shadow roots)")
    _add_semantic_locator_flags(sel_p)
    sel_p.add_argument("--value", help="option value attribute")
    sel_p.add_argument("--label", help="visible option label")
    sel_p.add_argument("--index", type=int, help="zero-based option index")
    sel_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    sel_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    sel_p.add_argument("--json", action="store_true", help="print output as JSON")
    sel_p.set_defaults(func=cmd_select)

    scr_p = sub.add_parser("scroll", help="scroll the viewport or center an element in view")
    _add_target_flags(scr_p)
    scr_p.add_argument(
        "direction",
        nargs="?",
        default="down",
        help="scroll direction: down, up, left, right, or into-view (default: down)",
    )
    scr_p.add_argument(
        "amount",
        nargs="?",
        type=int,
        default=500,
        help="distance to scroll in pixels (default: 500)",
    )
    scr_p.add_argument("--ref", help="cached reference to scroll or bring into view")
    scr_p.add_argument("--selector", help="CSS selector to scroll or bring into view")
    scr_p.add_argument(
        "--text",
        help="bring the first visible element containing TEXT into view (with into-view)",
    )
    scr_p.add_argument("--xy", help="viewport coordinates X,Y for the scroll gesture")
    scr_p.add_argument(
        "--touch",
        action="store_true",
        help="send a touch swipe instead of a mouse wheel scroll",
    )
    scr_p.add_argument(
        "--until-end",
        action="store_true",
        help="repeat scrolling until scroll position and size stop changing",
    )
    scr_p.add_argument(
        "--max-steps",
        type=int,
        default=20,
        help="maximum iterations for --until-end or --load-more (default: 20)",
    )
    scr_p.add_argument(
        "--load-more",
        metavar="TEXT",
        help="click a visible element containing TEXT repeatedly until it disappears",
    )
    scr_p.add_argument("--diff", action="store_true", help="include a post-action diff")
    scr_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    scr_p.add_argument("--json", action="store_true", help="print output as JSON")
    scr_p.set_defaults(func=cmd_scroll)

    drag_p = sub.add_parser("drag", help="drag between references, selectors, or viewport points")
    _add_target_flags(drag_p)
    drag_p.add_argument("from_ref", nargs="?", help="source cached reference")
    drag_p.add_argument("to_ref", nargs="?", help="destination cached reference")
    drag_p.add_argument(
        "--selector",
        help="source CSS selector (supports >>> for open shadow roots)",
    )
    drag_p.add_argument(
        "--to-selector",
        help="destination CSS selector (supports >>> for open shadow roots)",
    )
    drag_p.add_argument("--xy", metavar="X,Y", help="source viewport coordinates X,Y")
    drag_p.add_argument("--to-xy", metavar="X,Y", help="destination viewport coordinates X,Y")
    _add_semantic_locator_flags(drag_p)
    drag_p.add_argument(
        "--touch",
        action="store_true",
        help="send touch events instead of mouse events",
    )
    drag_p.add_argument(
        "--button",
        choices=("left", "right", "middle"),
        default="left",
        help="mouse button to hold during the drag (default: left)",
    )
    drag_p.add_argument(
        "--steps",
        type=int,
        default=10,
        help="number of intermediate move steps (default: 10)",
    )
    drag_p.add_argument(
        "--duration-ms",
        type=int,
        default=250,
        help="total drag duration in milliseconds (default: 250)",
    )
    drag_p.add_argument("--no-diff", action="store_true", help="omit the post-action diff")
    drag_p.add_argument(
        "--full", action="store_true", help="print a full snapshot instead of a diff"
    )
    drag_p.add_argument("--stats", action="store_true", help="include diff size statistics")
    drag_p.add_argument("--json", action="store_true", help="print output as JSON")
    drag_p.set_defaults(func=cmd_drag)

    wait_p = sub.add_parser(
        "wait",
        help="wait for text, a selector, a URL, JavaScript, network idle, stability, or a delay",
    )
    _add_target_flags(wait_p)
    wait_p.add_argument("--text", help="text that must appear on the page")
    wait_p.add_argument("--selector", help="CSS selector that must match")
    wait_p.add_argument("--url", help="regular expression that the URL must match")
    wait_p.add_argument("--js", help="JavaScript expression that must evaluate to true")
    wait_p.add_argument("--ms", type=int, help="fixed delay in milliseconds")
    wait_p.add_argument(
        "--network-idle",
        action="store_true",
        help="wait until tracked network requests settle",
    )
    wait_p.add_argument(
        "--stable",
        action="store_true",
        help="wait until DOM content and dimensions stop changing",
    )
    wait_p.add_argument(
        "--stable-ms",
        type=int,
        default=500,
        help="milliseconds of stability required by --stable (default: 500)",
    )
    wait_p.add_argument(
        "--gone",
        action="store_true",
        help="wait until the condition stops matching",
    )
    wait_p.add_argument(
        "--timeout", type=float, default=15.0, help="timeout in seconds (default: 15)"
    )
    wait_p.set_defaults(func=cmd_wait)

    eval_p = sub.add_parser("eval", help="evaluate JavaScript in the page")
    _add_target_flags(eval_p)
    eval_p.add_argument("expression", help="JavaScript expression to evaluate")
    eval_p.add_argument(
        "--no-await",
        action="store_true",
        help="return immediately without awaiting a promise",
    )
    eval_p.add_argument("--json", action="store_true", help="print output as JSON")
    eval_p.set_defaults(func=cmd_eval)

    text_p = sub.add_parser("text", help="extract visible page text or Markdown")
    _add_target_flags(text_p)
    text_p.add_argument(
        "--selector",
        help="limit output to a CSS selector (supports >>> for open shadow roots)",
    )
    text_p.add_argument("-m", "--markdown", action="store_true", help="format output as Markdown")
    text_p.set_defaults(func=cmd_text)

    shot_p = sub.add_parser("shot", help="take a screenshot (optionally with --som overlays)")
    _add_target_flags(shot_p)
    shot_p.add_argument(
        "path",
        nargs="?",
        help="output path (default: ./chrome-cdp-shot.FORMAT unless --base64 is set)",
    )
    shot_p.add_argument(
        "--som",
        action="store_true",
        help="temporarily number controls ([mN]) and visual regions ([cN])",
    )
    shot_p.add_argument(
        "--max-marks",
        type=int,
        default=120,
        help="maximum number of --som marks (default: 120)",
    )
    shot_p.add_argument("--full-page", action="store_true", help="capture the full scrollable page")
    shot_p.add_argument(
        "--ref",
        help="capture only the element matching a cached reference such as e1",
    )
    shot_p.add_argument(
        "--selector",
        help=(
            "capture only the element matching a CSS selector (supports >>> for open shadow roots)"
        ),
    )
    shot_p.add_argument(
        "--format",
        choices=("png", "jpeg", "jpg", "webp"),
        default=None,
        help="image format (default: inferred from path extension, or png)",
    )
    shot_p.add_argument(
        "--quality",
        type=int,
        help="compression quality from 0 to 100 for JPEG or WebP",
    )
    shot_p.add_argument(
        "--base64",
        action="store_true",
        help="print the image as Base64 and skip the default output file",
    )
    shot_p.add_argument("--json", action="store_true", help="print output as JSON")
    shot_p.set_defaults(func=cmd_shot)

    run_p = sub.add_parser("run", help="run a JSON pipeline of sequential steps")
    _add_target_flags(run_p)
    run_p.add_argument(
        "source",
        help="inline JSON array, path to a JSON file, or - for standard input",
    )
    run_p.add_argument(
        "--continue-on-error",
        action="store_true",
        help="keep running remaining steps after a step fails",
    )
    run_p.add_argument(
        "--diff",
        action="store_true",
        help="include accessibility diffs for supported action steps",
    )
    run_p.add_argument(
        "--isolated",
        action="store_true",
        help="run in a temporary isolated browser context removed on exit",
    )
    run_p.add_argument(
        "--mock",
        metavar="PATH",
        help="JSON file with rules to mock responses, headers, or request failures",
    )
    run_p.add_argument(
        "--artifacts",
        metavar="DIR",
        help="on failure, save screenshot, snapshot, console, network, and report files to DIR",
    )
    run_p.set_defaults(func=cmd_run)
