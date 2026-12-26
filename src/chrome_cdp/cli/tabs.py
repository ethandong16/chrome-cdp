"""Tab management CLI subcommands: ls, new, focus, close, prune."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .. import attach, browser, cdp, contexts, server, snapshot, state, targets
from . import common


def cmd_tabs(args: argparse.Namespace) -> int:
    action = getattr(args, "tabs_action", None) or "ls"
    try:
        current, directory = common.require_running(args, auto_start=(action == "new"))
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    active_id = state.get_active_target(directory)
    ws_only = current.attached and current.ws_only
    ws_kw: dict[str, Any] = {"instance_dir": directory} if ws_only else {}

    shared = None
    try:
        if ws_only:
            shared = attach.connect_browser_ws(
                current.endpoint, instance_dir=directory, allow_prompt=True
            )
            ws_kw["browser_client"] = shared
        if action in ("ls", "list"):
            items = contexts.annotate_targets(
                targets.page_targets(
                    current.port,
                    bind=current.bind,
                    include_all=bool(getattr(args, "all", False)),
                    **ws_kw,
                ),
                current.port,
                bind=current.bind,
                **ws_kw,
            )
            if getattr(args, "json", False):
                print(json.dumps(items, indent=2))
                return 0
            if not items:
                print("no tabs open")
                return 0
            for idx, item in enumerate(items):
                tid = str(item.get("id", ""))
                mark = "*" if tid == active_id else " "
                short_id = tid[:8]
                iso_tag = "[isolated] " if item.get("isolated") else ""
                url = str(item.get("url", ""))
                title = str(item.get("title", "")).strip()
                suffix = f" | {title}" if title else ""
                print(f"{mark} [{idx}] {short_id}  {iso_tag}{url}{suffix}")
            return 0

        if action == "new":
            url = targets.normalize_url(getattr(args, "url", None) or "about:blank")
            isolated = bool(getattr(args, "isolated", False))
            if isolated:
                created = contexts.create_isolated_target(
                    current.port,
                    url,
                    bind=current.bind,
                    **ws_kw,
                )
            elif ws_only:
                created = targets.create_target(
                    current.port,
                    url,
                    bind=current.bind,
                    **ws_kw,
                )
            else:
                created = server.new_target(current.port, url, bind=current.bind)
            if url != "about:blank" and (ws_only or created.get("webSocketDebuggerUrl")):
                created = browser.wait_for_target_ready(
                    current.port,
                    created,
                    bind=current.bind,
                    **ws_kw,
                )
            tid = str(created.get("id", ""))
            if tid:
                state.set_active_target(directory, tid)
            if getattr(args, "json", False):
                print(json.dumps(created, indent=2))
            else:
                iso_tag = "[isolated] " if isolated else ""
                print(f"opened tab {tid[:8]}  {iso_tag}{created.get('url', url)}")
            return 0

        if action == "focus":
            items = targets.page_targets(current.port, bind=current.bind, **ws_kw)
            chosen = targets.match_target(items, str(args.target))
            tid = str(chosen.get("id", ""))
            if ws_only:
                targets.activate_target(current.port, tid, bind=current.bind, **ws_kw)
            else:
                server.activate_target(current.port, tid, bind=current.bind)
            state.set_active_target(directory, tid)
            print(f"focused {tid[:8]}  {chosen.get('url', '')}")
            return 0

        if action == "close":
            items = contexts.annotate_targets(
                targets.page_targets(current.port, bind=current.bind, **ws_kw),
                current.port,
                bind=current.bind,
                **ws_kw,
            )
            seen: set[str] = set()
            closed_ids: set[str] = set()
            affected_contexts: set[str] = set()
            for spec in args.targets:
                chosen = targets.match_target(items, spec)
                tid = str(chosen.get("id", ""))
                if tid in seen:
                    continue
                seen.add(tid)
                closed_ok = (
                    targets.close_target(current.port, tid, bind=current.bind, **ws_kw)
                    if ws_only
                    else server.close_target(current.port, tid, bind=current.bind)
                )
                if closed_ok:
                    closed_ids.add(tid)
                    snapshot.clear_cached_snapshot(directory, tid)
                    if tid == active_id:
                        state.set_active_target(directory, None)
                    ctx_id = str(chosen.get("browserContextId") or "")
                    if chosen.get("isolated") and ctx_id:
                        affected_contexts.add(ctx_id)
                    iso_tag = "[isolated] " if chosen.get("isolated") else ""
                    print(f"closed {tid[:8]}  {iso_tag}{chosen.get('url', '')}")
            if affected_contexts:
                disposed = contexts.dispose_empty_contexts(
                    current.port,
                    bind=current.bind,
                    candidate_ids=affected_contexts,
                    closed_target_ids=closed_ids,
                    **ws_kw,
                )
                if disposed:
                    print(f"disposed {len(disposed)} isolated context(s)")
            if not closed_ids:
                print("no tabs closed")
            return 0

        if action == "prune":
            items = contexts.annotate_targets(
                targets.page_targets(current.port, bind=current.bind, **ws_kw),
                current.port,
                bind=current.bind,
                **ws_kw,
            )
            isolated_only = bool(getattr(args, "isolated", False))
            prune_kwargs: dict[str, Any] = {
                "active_id": active_id,
                "keep": getattr(args, "keep", None),
                "match_pattern": getattr(args, "match", None),
                "blank_only": bool(getattr(args, "blank_only", False)),
                "duplicates": bool(getattr(args, "duplicates", False)),
            }
            if isolated_only:
                prune_kwargs["isolated_only"] = True
            victims = targets.select_targets_to_prune(items, **prune_kwargs)
            dry_run = bool(getattr(args, "dry_run", False))
            if dry_run:
                victim_ids = {str(item.get("id", "")) for item in victims}
                affected_dry = {
                    str(item.get("browserContextId") or "")
                    for item in victims
                    if item.get("isolated") and item.get("browserContextId")
                }
                would_dispose: list[str] = []
                if isolated_only:
                    would_dispose = contexts.empty_isolated_contexts(
                        current.port,
                        bind=current.bind,
                        closed_target_ids=victim_ids,
                        **ws_kw,
                    )
                elif affected_dry:
                    would_dispose = contexts.empty_isolated_contexts(
                        current.port,
                        bind=current.bind,
                        candidate_ids=affected_dry,
                        closed_target_ids=victim_ids,
                        **ws_kw,
                    )
                if not victims and not would_dispose:
                    print("nothing to prune")
                    return 0
                for item in victims:
                    tid = str(item.get("id", ""))
                    iso_tag = "[isolated] " if item.get("isolated") else ""
                    print(f"would close {tid[:8]}  {iso_tag}{item.get('url', '')}")
                if would_dispose:
                    print(f"would dispose {len(would_dispose)} isolated context(s)")
                return 0

            failures = 0
            closed_ids = set()
            affected_contexts = set()
            for item in victims:
                tid = str(item.get("id", ""))
                iso_tag = "[isolated] " if item.get("isolated") else ""
                closed_ok = (
                    targets.close_target(current.port, tid, bind=current.bind, **ws_kw)
                    if ws_only
                    else server.close_target(current.port, tid, bind=current.bind)
                )
                if not closed_ok:
                    print(
                        f"error: failed to close {tid[:8]}  {iso_tag}{item.get('url', '')}",
                        file=sys.stderr,
                    )
                    failures += 1
                    continue
                closed_ids.add(tid)
                snapshot.clear_cached_snapshot(directory, tid)
                if tid == active_id:
                    state.set_active_target(directory, None)
                ctx_id = str(item.get("browserContextId") or "")
                if item.get("isolated") and ctx_id:
                    affected_contexts.add(ctx_id)
                print(f"closed {tid[:8]}  {iso_tag}{item.get('url', '')}")

            disposed_contexts: list[str] = []
            if isolated_only:
                disposed_contexts = contexts.dispose_empty_contexts(
                    current.port,
                    bind=current.bind,
                    candidate_ids=None,
                    closed_target_ids=closed_ids,
                    **ws_kw,
                )
            elif affected_contexts:
                disposed_contexts = contexts.dispose_empty_contexts(
                    current.port,
                    bind=current.bind,
                    candidate_ids=affected_contexts,
                    closed_target_ids=closed_ids,
                    **ws_kw,
                )
            if not victims and not disposed_contexts:
                print("nothing to prune")
                return 0
            if disposed_contexts:
                print(f"disposed {len(disposed_contexts)} isolated context(s)")
            return 1 if failures else 0
    except (server.ServerError, targets.TargetError, cdp.CDPError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if shared is not None:
            shared.close()

    print(f"error: unknown tabs action {action!r}", file=sys.stderr)
    return 1


def register_tabs_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    tabs_p = sub.add_parser("tabs", help="list, open, select, close, or prune browser tabs")
    tabs_p.add_argument("--name", help="instance name (default: $CHROME_CDP_NAME or default)")
    tabs_p.add_argument("--all", action="store_true", help="include other CDP targets")
    tabs_p.add_argument("--json", action="store_true", help="print output as JSON")
    tabs_p.set_defaults(func=cmd_tabs, tabs_action="ls")

    tsub = tabs_p.add_subparsers(dest="tabs_action")

    # Duplicate parent flags must use SUPPRESS so subparser defaults do not
    # overwrite values supplied before the subcommand (`tabs --json ls`).
    ls_p = tsub.add_parser("ls", aliases=["list"], help="list open tabs")
    ls_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    ls_p.add_argument(
        "--all", action="store_true", default=argparse.SUPPRESS, help="include other CDP targets"
    )
    ls_p.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print output as JSON"
    )

    new_p = tsub.add_parser("new", help="open a new tab and select it")
    new_p.add_argument("url", nargs="?", default="about:blank", help="URL to open")
    new_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    new_p.add_argument(
        "--isolated",
        action="store_true",
        help="open in a new isolated browser context with separate cookies and storage",
    )
    new_p.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print output as JSON"
    )

    focus_p = tsub.add_parser("focus", help="select a tab as active")
    focus_p.add_argument("target", help="tab index, target ID prefix, or part of its title or URL")
    focus_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")

    close_p = tsub.add_parser("close", help="close one or more tabs")
    close_p.add_argument(
        "targets",
        nargs="+",
        help="tab indices, target ID prefixes, or parts of titles or URLs",
    )
    close_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")

    prune_p = tsub.add_parser("prune", help="close blank, duplicate, matching, or excess tabs")
    prune_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    prune_p.add_argument(
        "--keep",
        type=int,
        help="keep at most N tabs (0 allows closing all tabs)",
    )
    prune_p.add_argument(
        "--match",
        help="close tabs whose title or URL matches a regular expression",
    )
    prune_p.add_argument(
        "--blank-only",
        action="store_true",
        help="close blank and new-tab pages",
    )
    prune_p.add_argument("--duplicates", action="store_true", help="close tabs with duplicate URLs")
    prune_p.add_argument(
        "--isolated",
        action="store_true",
        help="close isolated tabs and remove empty isolated browser contexts",
    )
    prune_p.add_argument(
        "--dry-run",
        action="store_true",
        help="list matching tabs without closing them",
    )
