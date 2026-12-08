#!/usr/bin/env python3
"""Real-website Phase 1 benchmark for chrome-cdp (Track A public sites).

Runs each scenario multiple rounds against an isolated chrome-cdp instance,
separating network navigation time from local CDP snap/diff latency, and emits
structured JSON plus a Markdown summary table.

Usage:
    uv run python benchmarks/real_sites.py [--instance bench-pub] [--rounds 3] [--out PATH]
                                           [--json]

Prerequisites:
    Start the dedicated instance first; the script does not launch Chrome:

        chrome-cdp start bench-pub --port 0

    The instance must stay running for the whole run. Network access to the public
    test sites is required.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from chrome_cdp import browser, state


def _status(instance: str) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "chrome_cdp.cli", "status", instance, "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(
            f"error: instance {instance!r} is not running; start it with "
            f"`chrome-cdp start {instance} --port 0` and re-run this benchmark.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        print(f"error: could not parse status output: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if not isinstance(data, dict):
        print("error: unexpected status output; expected a JSON object", file=sys.stderr)
        raise SystemExit(2)
    return data


def _clear_cache(instance_dir: Path) -> None:
    cache_dir = instance_dir / "cache"
    if not cache_dir.is_dir():
        return
    for path in cache_dir.glob("*.json"):
        path.unlink(missing_ok=True)


def _rss_mb(instance: str) -> float | None:
    out = subprocess.check_output(
        [sys.executable, "-m", "chrome_cdp.cli", "ls", "--json"],
        text=True,
    )
    for row in json.loads(out):
        if row.get("name") == instance:
            val = row.get("rss_mb")
            return float(val) if val is not None else None
    return None


def _measure_page_sizes(page: browser.BrowserPage) -> dict[str, Any]:
    html_chars = int(page.eval_js("document.documentElement.outerHTML.length", await_promise=False))
    raw_ax = page.client.send("Accessibility.getFullAXTree")
    raw_ax_nodes = len(raw_ax.get("nodes", []))
    raw_ax_json_chars = len(json.dumps(raw_ax))

    t1 = time.perf_counter()
    _, inter_text = page.snap(interactive=True, vision_hints=False)
    snap_i_ms = (time.perf_counter() - t1) * 1000.0

    t0 = time.perf_counter()
    snap_full, full_text = page.snap(interactive=False, vision_hints=True)
    snap_full_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "html_chars": html_chars,
        "raw_ax_nodes": raw_ax_nodes,
        "raw_ax_json_chars": raw_ax_json_chars,
        "snap_full_chars": len(full_text),
        "snap_full_refs": snap_full.ref_count(),
        "snap_full_ms": round(snap_full_ms, 1),
        "snap_i_chars": len(inter_text),
        "snap_i_ms": round(snap_i_ms, 1),
        "vision_regions": len(snap_full.vision_regions),
        "snap_obj": snap_full,
        "snap_text": full_text,
    }


def _scenario_hackernews(page: browser.BrowserPage) -> dict[str, Any]:
    t0 = time.perf_counter()
    page.open("https://news.ycombinator.com/", wait="load", timeout=20.0)
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    top10 = page.eval_js(
        """(() => Array.from(document.querySelectorAll('tr.athing')).slice(0, 10).map(tr => {
            const a = tr.querySelector('.titleline > a');
            const sub = tr.nextElementSibling ? tr.nextElementSibling.innerText : '';
            const cm = sub.match(/(\\d+)\\s*comment/);
            return {title: a ? a.innerText.trim() : '', comments: cm ? Number(cm[1]) : 0};
        }))()""",
        await_promise=False,
    )
    more_ref = next(
        (n.ref for n in m["snap_obj"].nodes if n.role == "link" and n.name == "More" and n.ref),
        None,
    )
    t1 = time.perf_counter()
    clk = page.click(ref=more_ref, diff=True, wait_after=0.6)
    action_ms = (time.perf_counter() - t1) * 1000.0
    page.wait(url=r"p=2", timeout=10.0)
    p2_items = page.eval_js(
        """(() => Array.from(document.querySelectorAll('tr.athing')).slice(0, 5).map(tr => {
            const a = tr.querySelector('.titleline > a');
            return a ? a.innerText.trim() : '';
        }))()""",
        await_promise=False,
    )
    ok = (
        isinstance(top10, list)
        and len(top10) == 10
        and isinstance(p2_items, list)
        and len(p2_items) == 5
    )
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": len(clk.diff),
        "full_fallback": bool(clk.stats.get("full_fallback", False)),
        "sample": {"p1_first": top10[0]["title"][:48] if top10 else "", "p2_count": len(p2_items)},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_todomvc(page: browser.BrowserPage) -> dict[str, Any]:
    t0 = time.perf_counter()
    page.open("https://demo.playwright.dev/todomvc/", wait="load", timeout=20.0)
    page.eval_js("localStorage.clear(); location.reload();", await_promise=False)
    time.sleep(0.6)
    page.wait(selector=".new-todo", timeout=10.0)
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    t1 = time.perf_counter()
    diffs: list[int] = []
    fallbacks = 0
    for item in ("买牛奶", "Write tests", "Deploy v0.4"):
        res = page.fill(item, selector=".new-todo", submit=True, diff=True)
        diffs.append(len(res.diff))
        if res.stats.get("full_fallback"):
            fallbacks += 1
    # Check off first todo, filter Active, clear completed.
    r_chk = page.click(selector=".todo-list li:first-child .toggle", diff=True)
    diffs.append(len(r_chk.diff))
    r_act = page.click(selector='a[href="#/active"]', diff=True)
    diffs.append(len(r_act.diff))
    r_clr = page.click(selector=".clear-completed", diff=True)
    diffs.append(len(r_clr.diff))
    action_ms = (time.perf_counter() - t1) * 1000.0

    remaining = page.eval_js(
        "Array.from(document.querySelectorAll('.todo-list li label')).map(e => e.innerText.trim())",
        await_promise=False,
    )
    ok = remaining == ["Write tests", "Deploy v0.4"]
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": int(statistics.median(diffs)),
        "full_fallback": fallbacks > 0,
        "sample": {"remaining": remaining},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_saucedemo(page: browser.BrowserPage) -> dict[str, Any]:
    t0 = time.perf_counter()
    page.open("https://www.saucedemo.com/", wait="load", timeout=20.0)
    page.eval_js("localStorage.clear(); sessionStorage.clear();", await_promise=False)
    open_ms = (time.perf_counter() - t0) * 1000.0

    # Login
    page.fill("standard_user", selector="#user-name", diff=False)
    page.fill("secret_sauce", selector="#password", diff=False)
    page.click(selector="#login-button", diff=False)
    page.wait(selector=".inventory_list", timeout=10.0)

    # Measure inventory page (the rich logged-in screen).
    m = _measure_page_sizes(page)
    t1 = time.perf_counter()
    r_sel = page.select(selector=".product_sort_container", value="lohi", diff=True)
    r_add1 = page.click(selector=".inventory_item:nth-child(1) button", diff=True)
    r_add2 = page.click(selector=".inventory_item:nth-child(2) button", diff=True)
    action_ms = (time.perf_counter() - t1) * 1000.0

    page.click(selector=".shopping_cart_link", diff=False)
    page.wait(selector=".cart_item", timeout=10.0)
    cart = page.eval_js(
        """(() => Array.from(document.querySelectorAll('.cart_item')).map(el => ({
            name: el.querySelector('.inventory_item_name')?.innerText?.trim(),
            price: parseFloat(
                (el.querySelector('.inventory_item_price')?.innerText || '').replace('$','')
            )
        })))()""",
        await_promise=False,
    )
    total = round(sum(float(x["price"]) for x in cart), 2) if isinstance(cart, list) else 0.0
    ok = isinstance(cart, list) and len(cart) == 2 and total == 17.98
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": int(
            statistics.median([len(r_sel.diff), len(r_add1.diff), len(r_add2.diff)])
        ),
        "full_fallback": bool(r_add1.stats.get("full_fallback", False)),
        "sample": {"items": [x["name"] for x in cart], "total": total},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_mdn(page: browser.BrowserPage) -> dict[str, Any]:
    t0 = time.perf_counter()
    page.open(
        "https://developer.mozilla.org/en-US/docs/Web/API/IntersectionObserver",
        wait="load",
        timeout=25.0,
    )
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    t1 = time.perf_counter()
    md_text = page.text(selector="main", markdown=True)
    search_btn = next(
        (n.ref for n in m["snap_obj"].nodes if n.role == "button" and "Search" in n.name and n.ref),
        None,
    )
    diff_chars = 0
    full_fb = False
    if search_btn:
        r_open_s = page.click(ref=search_btn, diff=True, wait_after=0.3)
        diff_chars = len(r_open_s.diff)
        full_fb = bool(r_open_s.stats.get("full_fallback", False))
        page.press("Escape", diff=False)
    action_ms = (time.perf_counter() - t1) * 1000.0

    ok = "IntersectionObserver" in md_text and len(md_text) > 500
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": diff_chars,
        "full_fallback": full_fb,
        "markdown_chars": len(md_text),
        "sample": {"md_head": md_text.splitlines()[0][:60] if md_text else ""},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_github_issues(page: browser.BrowserPage) -> dict[str, Any]:
    t0 = time.perf_counter()
    page.open(
        "https://github.com/astral-sh/ruff/issues?q=is%3Aissue%20state%3Aopen%20label%3Abug",
        wait="load",
        timeout=25.0,
    )
    page.wait(selector='a[href*="/astral-sh/ruff/issues/"]', timeout=15.0)
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    issues = page.eval_js(
        """(() => {
            const seen = new Set();
            const out = [];
            for (const a of document.querySelectorAll('a[href*="/astral-sh/ruff/issues/"]')) {
                const m = a.href.match(/\\/issues\\/(\\d+)$/);
                if (!m || seen.has(m[1])) continue;
                const title = (a.innerText || '').trim();
                if (!title || title.length < 4) continue;
                seen.add(m[1]);
                out.push({num: Number(m[1]), title, href: a.href});
                if (out.length >= 5) break;
            }
            return out;
        })()""",
        await_promise=False,
    )
    t1 = time.perf_counter()
    first_href = issues[0]["href"] if isinstance(issues, list) and issues else ""
    diff_chars = 0
    full_fb = False
    author = ""
    if first_href:
        first_ref = next(
            (
                n.ref
                for n in m["snap_obj"].nodes
                if n.role == "link" and issues[0]["title"][:25] in n.name and n.ref
            ),
            None,
        )
        if first_ref:
            clk = page.click(ref=first_ref, diff=True, wait_after=1.0)
            diff_chars = len(clk.diff)
            full_fb = bool(clk.stats.get("full_fallback", False))
        else:
            page.open(first_href, wait="load", timeout=20.0)
        page.wait(url=rf"/issues/{issues[0]['num']}", timeout=15.0)
        author = str(
            page.eval_js(
                "(document.querySelector("
                "'a[data-testid=\"issue-body-header-author\"], .author'"
                ")?.innerText || '').trim()",
                await_promise=False,
            )
            or ""
        )
    action_ms = (time.perf_counter() - t1) * 1000.0
    ok = isinstance(issues, list) and len(issues) == 5 and bool(author)
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": diff_chars,
        "full_fallback": full_fb,
        "sample": {"top_issue": issues[0]["num"] if issues else None, "author": author},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_canvas_and_shadow(page: browser.BrowserPage) -> dict[str, Any]:
    # Part 1: Excalidraw <canvas> detection + SoM overlay + cleanup.
    t0 = time.perf_counter()
    page.open("https://excalidraw.com/", wait="load", timeout=25.0)
    time.sleep(2.0)
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    t1 = time.perf_counter()
    som_res = page.shot(som=True)
    leftover = bool(
        page.eval_js(
            "Boolean(document.getElementById('__chrome_cdp_som_overlay__'))", await_promise=False
        )
    )
    canvas_refs = [mk.ref for mk in som_res.som_marks if mk.ref.startswith("c")]

    # Part 2: MDN open Shadow DOM pierce.
    page.open(
        "https://mdn.github.io/web-components-examples/popup-info-box-web-component/",
        wait="load",
        timeout=15.0,
    )
    som_shadow = page.shot(som=True)
    shadow_marks = [mk.ref for mk in som_shadow.som_marks if mk.in_shadow]
    clk_sh = page.click(selector="popup-info >>> span.icon", diff=True)
    action_ms = (time.perf_counter() - t1) * 1000.0

    ok = (
        m["vision_regions"] >= 1
        and len(canvas_refs) >= 1
        and not leftover
        and len(shadow_marks) >= 1
    )
    return {
        "ok": ok,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": len(clk_sh.diff),
        "full_fallback": bool(clk_sh.stats.get("full_fallback", False)),
        "som_marks": len(som_res.som_marks),
        "canvas_refs": canvas_refs,
        "shadow_marks": shadow_marks,
        "sample": {"canvas_refs": canvas_refs, "shadow_marks": shadow_marks},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


def _scenario_echarts_iframe_edge(page: browser.BrowserPage) -> dict[str, Any]:
    """Same-origin blank-src iframe sample: ECharts editor wraps its chart <canvas> in an iframe."""
    t0 = time.perf_counter()
    page.open(
        "https://echarts.apache.org/examples/en/editor.html?c=line-simple",
        wait="load",
        timeout=25.0,
    )
    time.sleep(2.5)
    open_ms = (time.perf_counter() - t0) * 1000.0

    m = _measure_page_sizes(page)
    t1 = time.perf_counter()
    som_res = page.shot(som=True)
    action_ms = (time.perf_counter() - t1) * 1000.0
    canvas_refs = [mk.ref for mk in som_res.som_marks if mk.ref.startswith("c")]
    iframe_count = int(
        page.eval_js("document.querySelectorAll('iframe').length", await_promise=False)
    )
    return {
        "ok": m["vision_regions"] >= 1 and len(canvas_refs) >= 1,
        "open_ms": round(open_ms, 1),
        "action_ms": round(action_ms, 1),
        "action_diff_chars": 0,
        "full_fallback": False,
        "som_marks": len(som_res.som_marks),
        "canvas_refs": canvas_refs,
        "iframe_count": iframe_count,
        "sample": {"canvas_refs": canvas_refs, "vision_regions": m["vision_regions"]},
        **{k: v for k, v in m.items() if k not in ("snap_obj", "snap_text")},
    }


SCENARIOS = [
    ("hackernews", _scenario_hackernews),
    ("todomvc", _scenario_todomvc),
    ("saucedemo", _scenario_saucedemo),
    ("mdn", _scenario_mdn),
    ("github_issues", _scenario_github_issues),
    ("canvas_shadow", _scenario_canvas_and_shadow),
    ("echarts_iframe_edge", _scenario_echarts_iframe_edge),
]


def _median(vals: list[float]) -> float:
    return round(float(statistics.median(vals)), 1) if vals else 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", default="bench-pub")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--out", help="Optional JSON output path")
    parser.add_argument(
        "--json", action="store_true", help="emit JSON results on stdout instead of a table"
    )
    args = parser.parse_args()

    st = _status(args.instance)
    inst_dir = state.state_dir(args.instance)
    results: dict[str, Any] = {
        "browser": st.get("browser", ""),
        "viewport": st.get("viewport", ""),
        "rounds": args.rounds,
        "rss_before_mb": _rss_mb(args.instance),
        "scenarios": {},
    }

    with browser.BrowserPage.connect(st["port"], bind=st["bind"], instance_dir=inst_dir) as page:
        for name, fn in SCENARIOS:
            runs: list[dict[str, Any]] = []
            for r in range(args.rounds):
                _clear_cache(inst_dir)
                try:
                    entry = fn(page)
                except Exception as exc:
                    entry = {"ok": False, "error": str(exc)}
                runs.append(entry)
                print(
                    f"[{name}] round {r + 1}/{args.rounds}: "
                    f"ok={entry.get('ok')} open={entry.get('open_ms')}ms "
                    f"snap={entry.get('snap_full_chars')}c diff={entry.get('action_diff_chars')}c",
                    flush=True,
                )
            ok_runs = [x for x in runs if x.get("ok")]
            summary: dict[str, Any] = {
                "pass_rate": f"{len(ok_runs)}/{len(runs)}",
                "runs": runs,
            }
            if ok_runs:
                for key in (
                    "html_chars",
                    "raw_ax_nodes",
                    "raw_ax_json_chars",
                    "snap_full_chars",
                    "snap_i_chars",
                    "action_diff_chars",
                    "open_ms",
                    "snap_full_ms",
                    "action_ms",
                ):
                    vals = [float(x[key]) for x in ok_runs if key in x]
                    summary[f"p50_{key}"] = _median(vals)
                summary["fallback_runs"] = sum(1 for x in ok_runs if x.get("full_fallback"))
                if "note" in ok_runs[0]:
                    summary["note"] = ok_runs[0]["note"]
                if "sample" in ok_runs[-1]:
                    summary["sample"] = ok_runs[-1]["sample"]
            results["scenarios"][name] = summary

    results["rss_after_mb"] = _rss_mb(args.instance)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    print(
        "\n| Scenario | Pass | Raw AX JSON | HTML | snap | snap -i "
        "| Action Diff | open p50 | snap p50 |"
    )
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, s in results["scenarios"].items():
        if "p50_raw_ax_json_chars" not in s:
            print(f"| {name} | {s['pass_rate']} | - | - | - | - | - | - | - |")
            continue
        ax_c = int(s["p50_raw_ax_json_chars"])
        snap_c = int(s["p50_snap_full_chars"])
        pct = f"(-{(1 - snap_c / ax_c) * 100:.1f}%)" if ax_c else ""
        print(
            f"| {name} | {s['pass_rate']} | {ax_c:,} | {int(s['p50_html_chars']):,} | "
            f"{snap_c:,} {pct} | {int(s['p50_snap_i_chars']):,} | "
            f"{int(s['p50_action_diff_chars']):,} | "
            f"{s['p50_open_ms']:.0f}ms | {s['p50_snap_full_ms']:.0f}ms |"
        )
    print(f"\nRSS: {results['rss_before_mb']} MiB -> {results['rss_after_mb']} MiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
