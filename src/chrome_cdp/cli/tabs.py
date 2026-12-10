"""Tab management CLI subcommands: ls, new, focus, close, prune."""

from __future__ import annotations

import argparse
import json
import sys

from .. import server, state, targets
from . import common


def cmd_tabs(args: argparse.Namespace) -> int:
    action = getattr(args, "tabs_action", None) or "ls"
    try:
        current, directory = common.require_running(args, auto_start=(action == "new"))
    except server.ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    active_id = state.get_active_target(directory)

    try:
        if action in ("ls", "list"):
            items = targets.page_targets(
                current.port, bind=current.bind, include_all=bool(getattr(args, "all", False))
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
                url = str(item.get("url", ""))
                title = str(item.get("title", "")).strip()
                suffix = f" | {title}" if title else ""
                print(f"{mark} [{idx}] {short_id}  {url}{suffix}")
            return 0

        if action == "new":
            url = targets.normalize_url(getattr(args, "url", None) or "about:blank")
            created = server.new_target(current.port, url, bind=current.bind)
            tid = str(created.get("id", ""))
            if tid:
                state.set_active_target(directory, tid)
            if getattr(args, "json", False):
                print(json.dumps(created, indent=2))
            else:
                print(f"opened tab {tid[:8]}  {created.get('url', url)}")
            return 0

        if action == "focus":
            items = targets.page_targets(current.port, bind=current.bind)
            chosen = targets.match_target(items, str(args.target))
            tid = str(chosen.get("id", ""))
            server.activate_target(current.port, tid, bind=current.bind)
            state.set_active_target(directory, tid)
            print(f"focused {tid[:8]}  {chosen.get('url', '')}")
            return 0

        if action == "close":
            items = targets.page_targets(current.port, bind=current.bind)
            seen: set[str] = set()
            closed = 0
            for spec in args.targets:
                chosen = targets.match_target(items, spec)
                tid = str(chosen.get("id", ""))
                if tid in seen:
                    continue
                seen.add(tid)
                if server.close_target(current.port, tid, bind=current.bind):
                    closed += 1
                    if tid == active_id:
                        state.set_active_target(directory, None)
                    print(f"closed {tid[:8]}  {chosen.get('url', '')}")
            if closed == 0:
                print("no tabs closed")
            return 0

        if action == "prune":
            items = targets.page_targets(current.port, bind=current.bind)
            victims = targets.select_targets_to_prune(
                items,
                active_id=active_id,
                keep=getattr(args, "keep", None),
                match_pattern=getattr(args, "match", None),
                blank_only=bool(getattr(args, "blank_only", False)),
                duplicates=bool(getattr(args, "duplicates", False)),
            )
            if not victims:
                print("nothing to prune")
                return 0
            dry_run = bool(getattr(args, "dry_run", False))
            failures = 0
            for item in victims:
                tid = str(item.get("id", ""))
                prefix = "would close" if dry_run else "closed"
                if not dry_run:
                    if not server.close_target(current.port, tid, bind=current.bind):
                        print(
                            f"error: failed to close {tid[:8]}  {item.get('url', '')}",
                            file=sys.stderr,
                        )
                        failures += 1
                        continue
                    if tid == active_id:
                        state.set_active_target(directory, None)
                print(f"{prefix} {tid[:8]}  {item.get('url', '')}")
            return 1 if failures else 0
    except (server.ServerError, targets.TargetError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"error: unknown tabs action {action!r}", file=sys.stderr)
    return 1


def register_tabs_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    tabs_p = sub.add_parser("tabs", help="inspect, open, focus, close, or prune browser tabs")
    tabs_p.add_argument("--name", help="instance name (default: $CHROME_CDP_NAME or 'default')")
    tabs_p.add_argument("--all", action="store_true", help="include non-page targets")
    tabs_p.add_argument("--json", action="store_true", help="emit JSON output")
    tabs_p.set_defaults(func=cmd_tabs, tabs_action="ls")

    tsub = tabs_p.add_subparsers(dest="tabs_action")

    # Duplicate parent flags must use SUPPRESS so subparser defaults do not
    # overwrite values supplied before the subcommand (`tabs --json ls`).
    ls_p = tsub.add_parser("ls", aliases=["list"], help="list open tabs")
    ls_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    ls_p.add_argument(
        "--all", action="store_true", default=argparse.SUPPRESS, help="include non-page targets"
    )
    ls_p.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON output"
    )

    new_p = tsub.add_parser("new", help="open a new tab")
    new_p.add_argument("url", nargs="?", default="about:blank", help="URL to open")
    new_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    new_p.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON output"
    )

    focus_p = tsub.add_parser("focus", help="focus/select a tab as active")
    focus_p.add_argument("target", help="tab index, target ID prefix, or URL/title substring")
    focus_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")

    close_p = tsub.add_parser("close", help="close one or more tabs")
    close_p.add_argument("targets", nargs="+", help="tab indices, ID prefixes, or substrings")
    close_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")

    prune_p = tsub.add_parser("prune", help="close blank, duplicate, matching, or excess tabs")
    prune_p.add_argument("--name", default=argparse.SUPPRESS, help="instance name")
    prune_p.add_argument("--keep", type=int, help="keep at most N tabs (0 allows closing all)")
    prune_p.add_argument("--match", help="close tabs whose title or URL matches regex")
    prune_p.add_argument("--blank-only", action="store_true", help="close only blank/newtab tabs")
    prune_p.add_argument("--duplicates", action="store_true", help="close duplicate URLs")
    prune_p.add_argument("--dry-run", action="store_true", help="print tabs without closing them")
