"""Unit tests for chrome_cdp.targets (URL normalization, matching, pruning)."""

from __future__ import annotations

from typing import Any

import pytest

from chrome_cdp import targets


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", "about:blank"),
        ("about:blank", "about:blank"),
        ("https://example.com/a", "https://example.com/a"),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        ("example.com", "https://example.com"),
        ("localhost:3000/app", "http://localhost:3000/app"),
        ("127.0.0.1:5173", "http://127.0.0.1:5173"),
        ("[::1]:3000/app", "http://[::1]:3000/app"),
        ("::1", "http://[::1]"),
        ("localhost.evil.com/path", "https://localhost.evil.com/path"),
        ("127.0.0.1.evil.com", "https://127.0.0.1.evil.com"),
        ("data:text/html,hi", "data:text/html,hi"),
        ("file:///tmp/index.html", "file:///tmp/index.html"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert targets.normalize_url(raw) == expected


def test_rewrite_ws_url_for_ipv6_and_wildcard() -> None:
    assert (
        targets.rewrite_ws_url("ws://127.0.0.1:9222/devtools/page/ABC", "127.0.0.1", 19222)
        == "ws://127.0.0.1:19222/devtools/page/ABC"
    )
    assert (
        targets.rewrite_ws_url("ws://0.0.0.0:9222/devtools/browser/1", "::1", 9333)
        == "ws://[::1]:9333/devtools/browser/1"
    )
    assert (
        targets.rewrite_ws_url("ws://10.0.0.2:9222/devtools/page/Z", "0.0.0.0", 9222)
        == "ws://127.0.0.1:9222/devtools/page/Z"
    )


def test_match_target_and_prune() -> None:
    items = [
        {"id": "AAAA1111", "type": "page", "url": "https://a.com", "title": "Alpha"},
        {"id": "AAAA2222", "type": "page", "url": "about:blank", "title": ""},
        {"id": "BBBB3333", "type": "page", "url": "https://a.com", "title": "Alpha"},
        {"id": "CCCC4444", "type": "page", "url": "https://b.com/docs", "title": "Docs"},
    ]
    assert targets.match_target(items, "0")["id"] == "AAAA1111"
    assert targets.match_target(items, "bbbb")["id"] == "BBBB3333"
    assert targets.match_target(items, "docs")["id"] == "CCCC4444"
    with pytest.raises(targets.TargetError, match="ambiguous"):
        targets.match_target(items, "aaaa")

    # All-digit target ID prefixes (including leading-zero prefixes) resolve as IDs.
    hex_items = [
        {"id": "AAAA1111", "type": "page", "url": "https://a.com", "title": "Alpha"},
        {"id": "04677D0F", "type": "page", "url": "https://httpbin.org/html", "title": "Html"},
        {"id": "9988AABB", "type": "page", "url": "https://b.com", "title": "Beta"},
    ]
    assert targets.match_target(hex_items, "0")["id"] == "AAAA1111"
    assert targets.match_target(hex_items, "0467")["id"] == "04677D0F"
    assert targets.match_target(hex_items, "9988")["id"] == "9988AABB"
    with pytest.raises(targets.TargetError, match="out of range"):
        targets.match_target(hex_items, "77")

    # Default prune removes blank + duplicate URL while preferring active tab.
    victims = targets.select_targets_to_prune(items, active_id="BBBB3333")
    assert {v["id"] for v in victims} == {"AAAA2222", "AAAA1111"}

    matched = targets.select_targets_to_prune(items, match_pattern=r"b\.com")
    assert [v["id"] for v in matched] == ["CCCC4444"]

    with pytest.raises(targets.TargetError, match="invalid --match regex"):
        targets.select_targets_to_prune(items, match_pattern="[unclosed")

    all_blank = [
        {"id": "T1", "type": "page", "url": "about:blank", "title": ""},
        {"id": "T2", "type": "page", "url": "about:blank", "title": ""},
    ]
    assert len(targets.select_targets_to_prune(all_blank, blank_only=True)) == 1
    assert len(targets.select_targets_to_prune(all_blank, keep=0)) == 2


def test_match_target_rejects_empty_spec() -> None:
    items = [{"id": "AAAA1111", "type": "page", "url": "https://a.com", "title": "Alpha"}]
    for spec in ("", "   "):
        with pytest.raises(targets.TargetError, match="empty tab selector"):
            targets.match_target(items, spec)


def test_prune_skips_targets_without_ids() -> None:
    items = [
        {"type": "page", "url": "about:blank", "title": ""},
        {"id": "", "type": "page", "url": "about:blank", "title": ""},
        {"id": "REAL", "type": "page", "url": "https://a.com", "title": "Alpha"},
    ]
    assert targets.select_targets_to_prune(items, blank_only=True) == []
    assert targets.select_targets_to_prune(items, keep=0) == [
        {"id": "REAL", "type": "page", "url": "https://a.com", "title": "Alpha"}
    ]


def test_prune_isolated_only_leaves_default_and_allows_closing_all_isolated() -> None:
    mixed: list[dict[str, Any]] = [
        {"id": "DEF1", "type": "page", "url": "https://auth.test", "title": "Auth"},
        {
            "id": "ISO1",
            "type": "page",
            "url": "https://clean.test",
            "title": "Clean",
            "isolated": True,
            "browserContextId": "CTX1",
        },
    ]
    victims = targets.select_targets_to_prune(mixed, active_id="ISO1", isolated_only=True)
    assert [v["id"] for v in victims] == ["ISO1"]

    only_isolated = [mixed[1]]
    victims_all = targets.select_targets_to_prune(
        only_isolated, active_id="ISO1", isolated_only=True
    )
    assert [v["id"] for v in victims_all] == ["ISO1"]
