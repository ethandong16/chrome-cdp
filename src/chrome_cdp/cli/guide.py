"""CLI handler for the agent workflow guide."""

from __future__ import annotations

import argparse

from .. import guide


def cmd_guide(_args: argparse.Namespace) -> int:
    """Print the agent workflow guide without requiring a running browser."""
    print(guide.CORE_GUIDE)
    return 0


__all__ = ["cmd_guide"]
