"""CLI handlers for the loopback live viewer and human handoff."""

from __future__ import annotations

import argparse
import json
import math
import sys

from .. import server, targets
from . import common


def _add_name_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--name", help="instance name (default: $CHROME_CDP_NAME or default)")


def cmd_view(args: argparse.Namespace) -> int:
    """Serve the loopback live viewer until interrupted."""
    from .. import viewer

    try:
        current, directory = common.require_running(args, auto_start=False)
        port = int(getattr(args, "port", 0))
        if not (0 <= port <= 65535):
            raise server.ServerError(f"viewer port out of range (0..65535): {port}")
        target = targets.resolve_target(
            current.port,
            bind=current.bind,
            target_spec=getattr(args, "target", None),
            instance_dir=directory,
            create_if_empty=True,
        )
    except (server.ServerError, targets.TargetError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    target_id = str(target.get("id") or "")
    session = viewer.ViewerSession(
        current.port,
        current.bind,
        instance_dir=directory,
        target_spec=target_id or getattr(args, "target", None),
    )
    try:
        server_obj = viewer.ViewerServer(session, directory, port=port)
    except (viewer.ViewerError, OSError) as exc:
        session.close()
        print(f"error: cannot start viewer on 127.0.0.1:{port}: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "url": server_obj.url,
                    "port": server_obj.port,
                    "instance": current.name,
                    "target": target_id,
                    "page_url": str(target.get("url") or ""),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"viewer   {server_obj.url}")
        print(f"instance {current.name}")
        if target_id:
            print(f"target   {target_id[:8]}  {target.get('url', '')}")
        print("Press Ctrl-C to stop.")
    sys.stdout.flush()

    if getattr(args, "open", False):
        viewer.open_viewer_url(server_obj.url)
    try:
        server_obj.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server_obj.close()
    return 0


def cmd_handoff(args: argparse.Namespace) -> int:
    """Block until a person presses Done in the handoff viewer, or timeout."""
    from .. import viewer

    try:
        current, directory = common.require_running(args, auto_start=False)
        timeout = float(getattr(args, "timeout", viewer.DEFAULT_HANDOFF_TIMEOUT))
        if not math.isfinite(timeout) or timeout <= 0:
            raise server.ServerError("--timeout must be a positive number of seconds")
    except (server.ServerError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    message = str(getattr(args, "message", "") or "")

    def _ready(url: str, handoff: viewer.Handoff) -> None:
        first_line = handoff.message.splitlines()[0][:160]
        print(f"handoff  {first_line}")
        print(f"viewer   {url}")
        print(f"waiting for Done (timeout {timeout:g}s)...")
        sys.stdout.flush()

    try:
        outcome = viewer.run_handoff(
            current.port,
            current.bind,
            directory,
            message=message,
            target_spec=getattr(args, "target", None),
            timeout=timeout,
            on_viewer_ready=_ready,
            open_viewer=bool(getattr(args, "open", False)),
            bring_to_front=not current.headless,
        )
    except (server.ServerError, targets.TargetError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if outcome.status == "done":
        print("handoff completed")
        return 0
    print(f"error: {outcome.error or outcome.status}", file=sys.stderr)
    return 1


def register_viewer_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``view`` and ``handoff`` subcommands."""
    view_p = sub.add_parser(
        "view",
        help="serve a local live viewer for a running tab",
    )
    _add_name_flag(view_p)
    view_p.add_argument("--target", help="tab index, target ID prefix, or part of its title or URL")
    view_p.add_argument(
        "--port",
        type=int,
        default=0,
        help="local viewer port (default: 0 for a free port)",
    )
    view_p.add_argument(
        "--open", action="store_true", help="open the viewer in the default browser"
    )
    view_p.add_argument("--json", action="store_true", help="print viewer details as JSON")
    view_p.set_defaults(func=cmd_view)

    handoff_p = sub.add_parser(
        "handoff",
        help="ask someone to complete a step in the page and wait until they click Done",
    )
    _add_name_flag(handoff_p)
    handoff_p.add_argument("message", help="instructions shown in the viewer")
    handoff_p.add_argument(
        "--target",
        help="tab index, target ID prefix, or part of its title or URL",
    )
    handoff_p.add_argument(
        "--timeout",
        type=float,
        default=argparse.SUPPRESS,
        metavar="SECONDS",
        help="seconds to wait for Done (default: 300)",
    )
    handoff_p.add_argument(
        "--open", action="store_true", help="open the viewer in the default browser"
    )
    handoff_p.set_defaults(func=cmd_handoff)


__all__ = ["cmd_handoff", "cmd_view", "register_viewer_parsers"]
