"""Unit tests for chrome_cdp.snapshot (AX compression, diffing, caching, SoM)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import snapshot


def _ax(
    node_id: str,
    role: str,
    name: str = "",
    *,
    value: str = "",
    children: list[str] | None = None,
    backend_id: int | None = None,
    ignored: bool = False,
    ignored_reasons: list[str] | None = None,
    props: dict[str, Any] | None = None,
) -> dict[str, Any]:
    node: dict[str, Any] = {
        "nodeId": node_id,
        "ignored": ignored,
        "role": {"type": "role", "value": role},
        "name": {"type": "computedString", "value": name},
    }
    if value:
        node["value"] = {"type": "string", "value": value}
    if children:
        node["childIds"] = children
    if backend_id is not None:
        node["backendDOMNodeId"] = backend_id
    if ignored_reasons:
        node["ignoredReasons"] = [{"name": r} for r in ignored_reasons]
    if props:
        node["properties"] = [{"name": k, "value": {"value": v}} for k, v in props.items()]
    return node


def _sample_ax_tree() -> list[dict[str, Any]]:
    return [
        _ax("1", "RootWebArea", "Demo", children=["2", "3", "7", "10", "12"]),
        # Non-hidden ignored wrapper should hoist its heading child.
        _ax("2", "generic", ignored=True, children=["2a"]),
        _ax("2a", "heading", "Welcome", backend_id=100, props={"level": 1}, children=["2b"]),
        # Duplicate StaticText matching heading name should be dropped.
        _ax("2b", "StaticText", "Welcome"),
        # Hidden ignored subtree must be dropped completely.
        _ax(
            "3",
            "generic",
            ignored=True,
            ignored_reasons=["ariaHiddenSubtree"],
            children=["3a"],
        ),
        _ax("3a", "button", "Secret Hidden", backend_id=999),
        # Plain textbox with inner editable generic shadow node -> inner node skipped!
        _ax(
            "7",
            "textbox",
            "Email",
            value="a@b.com",
            backend_id=101,
            props={"focused": True, "required": True, "editable": "plaintext"},
            children=["8"],
        ),
        _ax("8", "generic", props={"editable": "plaintext"}, children=["9"]),
        _ax("9", "StaticText", "a@b.com"),
        # Select with menulistpopup hoisted.
        _ax(
            "10",
            "combobox",
            "Plan",
            value="Free",
            backend_id=102,
            props={"expanded": False},
            children=["10a"],
        ),
        _ax("10a", "MenuListPopup", children=["10b", "10c"]),
        _ax("10b", "option", "Free", backend_id=103, props={"selected": True}),
        _ax("10c", "option", "Pro", backend_id=104),
        # Button + link.
        _ax("12", "button", "Submit", backend_id=105, children=["12a"]),
        _ax("12a", "StaticText", "Submit"),
    ]


def test_build_and_format_snapshot_compression() -> None:
    raw = _sample_ax_tree()
    region = snapshot.VisionRegion(
        ref="c1", tag="canvas", label="Chart", x=10, y=20, width=400, height=200, webgl=True
    )
    snap = snapshot.build_snapshot_from_ax_tree(
        raw, url="https://demo.local", title="Demo", vision_regions=[region]
    )
    text = snapshot.format_snapshot(snap, include_stats=True)

    assert "@ https://demo.local | Demo" in text
    assert 'h1 "Welcome"' in text
    assert "Secret Hidden" not in text
    assert "menulistpopup" not in text.lower()
    # Inner duplicate generic + text inside textbox are suppressed.
    assert text.count("a@b.com") == 1
    assert '[e1] textbox "Email" val="a@b.com" focused required' in text
    assert '[e2] combobox "Plan" val="Free" collapsed' in text
    assert '[e3] option "Free" selected' in text
    assert '[e5] button "Submit"' in text
    # Duplicate StaticText under button/heading eliminated.
    assert text.count("Submit") == 1
    assert text.count("Welcome") == 1
    assert "! vision: [c1] <canvas> webgl 400x200 @(10,20) center=(210,120)" in text
    assert "raw AX nodes" in text


def test_interactive_only_and_all_refs() -> None:
    raw = _sample_ax_tree()
    inter = snapshot.build_snapshot_from_ax_tree(raw, interactive_only=True)
    assert all(n.interactive for n in inter.nodes)
    assert all(n.ref for n in inter.nodes)
    assert not any(n.role == "heading" for n in inter.nodes)

    full_refs = snapshot.build_snapshot_from_ax_tree(raw, all_refs=True)
    heading = next(n for n in full_refs.nodes if n.role == "heading")
    assert heading.ref.startswith("e")


def test_find_snapshot_matches_with_context_and_reports_misses() -> None:
    snap = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(ref="", role="text", name="Top", backend_node_id=1),
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Save", backend_node_id=2, interactive=True
            ),
            snapshot.SnapshotNode(ref="", role="text", name="Middle", backend_node_id=3),
            snapshot.SnapshotNode(
                ref="e2", role="button", name="Cancel", backend_node_id=4, interactive=True
            ),
            snapshot.SnapshotNode(
                ref="e3", role="button", name="Save Profile", backend_node_id=5, interactive=True
            ),
            snapshot.SnapshotNode(ref="", role="text", name="After", backend_node_id=6),
            snapshot.SnapshotNode(ref="", role="text", name="Footer", backend_node_id=7),
            snapshot.SnapshotNode(ref="", role="text", name="Very Far", backend_node_id=8),
        ],
    )
    found = snapshot.find_snapshot(snap, "save profile")
    assert found.splitlines()[0] == "@ https://demo.local | Demo"
    assert '> [e3] button "Save Profile"' in found
    assert "  " + '[e2] button "Cancel"' in found
    assert "  " + '"Middle"' in found
    assert "  " + '"After"' in found
    assert "  " + '"Footer"' in found
    assert '"Top"' not in found
    assert '"Very Far"' not in found
    assert "# find: 1 match in 1 block(s)" in found

    misses = snapshot.find_snapshot(snap, "nowhere")
    assert '(no matches for "nowhere")' in misses
    with pytest.raises(ValueError, match="invalid --find pattern"):
        snapshot.find_snapshot(snap, "[")


def test_scoped_pointer_styles_are_loaded_only_for_possible_clickable_nodes() -> None:
    calls = 0

    def styles() -> set[int]:
        nonlocal calls
        calls += 1
        return {2, 3}

    nodes: list[dict[str, Any]] = [
        {"nodeId": "1", "role": {"value": "button"}, "childIds": ["2", "3"]},
        *[
            {
                "nodeId": str(i),
                "backendDOMNodeId": i,
                "role": {"value": "StaticText"},
                "name": {"value": f"Item {i}"},
            }
            for i in (2, 3)
        ],
    ]
    snapshot.build_snapshot_from_ax_tree(nodes, clickable_backend_ids=styles)
    assert calls == 0
    snap = snapshot.build_snapshot_from_ax_tree(nodes[1:], clickable_backend_ids=styles)
    assert calls == 1
    assert [node.role for node in snap.nodes] == ["clickable", "clickable"]


def test_find_renders_each_node_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    snap = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[snapshot.SnapshotNode(ref="e1", role="textbox", name="Field", value="hidden")],
    )
    modes: list[str] = []
    original = snapshot.SnapshotNode.format_line

    def track(node: snapshot.SnapshotNode, **kwargs: Any) -> str:
        modes.append(kwargs["redact"])
        return original(node, **kwargs)

    monkeypatch.setattr(snapshot.SnapshotNode, "format_line", track)
    text = snapshot.find_snapshot(snap, "field", redact="all")
    assert modes == ["all"]
    assert "hidden" not in text


def test_diff_snapshots_minimal_no_change_and_fallback() -> None:
    s1 = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(ref="", role="heading", name="Demo", backend_node_id=1),
            snapshot.SnapshotNode(
                ref="e1",
                role="textbox",
                name="Email",
                value="old",
                backend_node_id=2,
                interactive=True,
            ),
            snapshot.SnapshotNode(
                ref="e2", role="button", name="Save", backend_node_id=3, interactive=True
            ),
            snapshot.SnapshotNode(ref="", role="text", name="idle", backend_node_id=4),
        ],
    )
    # Identical -> (no changes)
    same = snapshot.diff_snapshots(s1, s1)
    assert same.text == "(no changes)"
    assert same.added == same.removed == same.changed == 0

    # Modify value & replace status text.
    s2 = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(ref="", role="heading", name="Demo", backend_node_id=1),
            snapshot.SnapshotNode(
                ref="e1",
                role="textbox",
                name="Email",
                value="new@x.com",
                backend_node_id=2,
                interactive=True,
                states=["focused"],
            ),
            snapshot.SnapshotNode(
                ref="e2", role="button", name="Save", backend_node_id=3, interactive=True
            ),
            snapshot.SnapshotNode(ref="", role="text", name="saved!", backend_node_id=5),
        ],
    )
    diff = snapshot.diff_snapshots(s1, s2, include_stats=True)
    assert diff.changed == 1
    assert diff.added == 1
    assert diff.removed == 1
    assert '- "idle"' in diff.text
    assert '+ "saved!"' in diff.text
    assert '~ [e1] textbox "Email" val="new@x.com" focused' in diff.text
    assert 'val:"old"' in diff.text
    assert "# diff +1 -1 ~1" in diff.text

    # Complete cross-URL navigation falls back to full snapshot when shorter than diff.
    s3 = snapshot.Snapshot(
        url="https://other.local/next",
        title="Other",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1", role="link", name="Home", backend_node_id=99, interactive=True
            )
        ],
    )
    nav_diff = snapshot.diff_snapshots(s1, s3)
    assert nav_diff.full_fallback is True
    assert "@ https://other.local/next | Other" in nav_diff.text


def test_snapshot_cache_roundtrip_and_find_ref(tmp_path: Path) -> None:
    snap = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[snapshot.SnapshotNode(ref="e1", role="button", name="Go", backend_node_id=7)],
        som_marks=[
            snapshot.SomMark(
                ref="m1",
                tag="button",
                role="button",
                name="Shadow",
                x=10,
                y=20,
                width=80,
                height=30,
                in_shadow=True,
            )
        ],
        vision_regions=[
            snapshot.VisionRegion(
                ref="c1", tag="canvas", label="Board", x=0, y=0, width=200, height=100
            )
        ],
        raw_node_count=12,
    )
    snapshot.save_cached_snapshot(tmp_path, "TARGET/123", snap)
    loaded = snapshot.load_cached_snapshot(tmp_path, "TARGET/123")
    assert loaded is not None
    assert loaded.url == "https://demo.local"
    assert isinstance(loaded.find_ref("[e1]"), snapshot.SnapshotNode)
    assert isinstance(loaded.find_ref("m1"), snapshot.SomMark)
    c1 = loaded.find_ref("c1")
    assert isinstance(c1, snapshot.VisionRegion)
    assert c1.center == (100.0, 50.0)
    assert loaded.find_ref("missing") is None


def test_filtered_snapshot_does_not_overwrite_full_baseline(tmp_path: Path) -> None:
    full = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        scope="full",
        nodes=[
            snapshot.SnapshotNode(ref="", role="text", name="Static paragraph", backend_node_id=1),
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Save", backend_node_id=2, interactive=True
            ),
        ],
    )
    filtered = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        scope=snapshot.make_scope(interactive_only=True),
        nodes=[
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Save", backend_node_id=2, interactive=True
            )
        ],
    )
    snapshot.save_cached_snapshot(tmp_path, "TAB1", full)
    snapshot.save_cached_snapshot(tmp_path, "TAB1", filtered)

    # Latest ref cache reflects the interactive view, while full baseline stays intact.
    latest = snapshot.load_cached_snapshot(tmp_path, "TAB1")
    baseline = snapshot.load_baseline_snapshot(tmp_path, "TAB1")
    assert latest is not None and len(latest.nodes) == 1
    assert baseline is not None and len(baseline.nodes) == 2
    assert snapshot.load_scoped_snapshot(tmp_path, "TAB1", "full") == baseline
    assert snapshot.load_scoped_snapshot(tmp_path, "TAB1", filtered.scope) == latest
    assert snapshot.load_scoped_snapshot(tmp_path, "TAB1", "filtered:sel=#other") is None


def test_snapshot_and_diff_redact_sensitive_values() -> None:
    snap = snapshot.Snapshot(
        url="https://app.test",
        title="Login",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="textbox",
                name="Password",
                value="super-secret",
                backend_node_id=1,
                interactive=True,
            ),
            snapshot.SnapshotNode(
                ref="e2",
                role="textbox",
                name="Email",
                value="a@b.c",
                backend_node_id=2,
                interactive=True,
            ),
        ],
    )
    hidden = snapshot.format_snapshot(snap)
    assert 'val="***"' in hidden
    assert "super-secret" not in hidden
    assert 'val="a@b.c"' in hidden
    assert "super-secret" in snapshot.format_snapshot(snap, redact="off")
    all_hidden = snapshot.format_snapshot(snap, redact="all")
    assert "a@b.c" not in all_hidden and "super-secret" not in all_hidden
    payload = snap.to_dict(redact="sensitive")
    assert payload["nodes"][0]["value"] == "***"
    assert payload["nodes"][1]["value"] == "a@b.c"
    assert snap.to_dict()["nodes"][0]["value"] == "super-secret"

    updated = snapshot.Snapshot(
        url="https://app.test",
        title="Login",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="textbox",
                name="Password",
                value="new-secret",
                backend_node_id=1,
                interactive=True,
            )
        ],
    )
    diff = snapshot.diff_snapshots(snap, updated, fallback_to_full=False)
    assert "super-secret" not in diff.text and "new-secret" not in diff.text
    assert 'val="***"' in diff.text


def test_bundled_js_helpers_load() -> None:
    assert "getBoundingClientRect" in snapshot.VISION_DETECT_JS
    assert "__chrome_cdp_som_overlay__" in snapshot.SOM_CLEANUP_JS
    assert "innerText" in snapshot.TEXT_MARKDOWN_JS
    injected = snapshot.build_som_inject_js(42)
    assert injected.endswith("(42)")
    assert "drawMark" in injected


def test_pointer_cursor_non_aria_nodes_get_clickable_refs() -> None:
    raw = [
        _ax("1", "RootWebArea", "SPA", children=["2", "3", "4", "5"]),
        _ax("2", "StaticText", "待办任务", backend_id=501),
        _ax("3", "StaticText", "普通标题", backend_id=502),
        _ax("4", "StaticText", "\ue60c", backend_id=503),
        _ax("5", "button", "保存", backend_id=504, children=["5a"]),
        _ax("5a", "StaticText", "确认", backend_id=505),
    ]
    snap = snapshot.build_snapshot_from_ax_tree(
        raw,
        url="https://spa.local",
        title="SPA",
        clickable_backend_ids={501, 503, 505},
    )
    text = snapshot.format_snapshot(snap)
    assert '[e1] clickable "待办任务"' in text
    assert '"普通标题"' in text and 'clickable "普通标题"' not in text
    assert "\ue60c" not in text or "clickable" not in next(
        line for line in text.splitlines() if "\ue60c" in line
    )
    # Text nested inside an already-interactive <button> must not receive a duplicate ref.
    assert 'clickable "确认"' not in text

    # Also included in interactive_only (-i) mode.
    inter = snapshot.build_snapshot_from_ax_tree(
        raw,
        interactive_only=True,
        clickable_backend_ids={501, 503, 505},
    )
    assert any(n.role == "clickable" and n.name == "待办任务" and n.ref for n in inter.nodes)


def test_refs_are_stable_for_matching_backend_nodes() -> None:
    previous = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Gone", backend_node_id=10, interactive=True
            ),
            snapshot.SnapshotNode(
                ref="e4", role="button", name="Keep", backend_node_id=20, interactive=True
            ),
        ],
    )
    raw = [
        _ax("1", "RootWebArea", "Demo", children=["2", "3"]),
        _ax("2", "button", "Keep", backend_id=20),
        _ax("3", "button", "New", backend_id=30),
    ]
    curr = snapshot.build_snapshot_from_ax_tree(raw, previous=previous)
    by_backend = {node.backend_node_id: node.ref for node in curr.nodes if node.ref}
    assert by_backend == {20: "e4", 30: "e5"}


def test_diff_includes_description_and_avoids_colliding_removed_refs() -> None:
    prev = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="button",
                name="Go",
                description="old hint",
                backend_node_id=10,
                interactive=True,
            )
        ],
    )
    curr = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="button",
                name="Go",
                description="new hint",
                backend_node_id=10,
                interactive=True,
            )
        ],
    )
    diff = snapshot.diff_snapshots(prev, curr, fallback_to_full=False)
    assert 'desc="new hint"' in diff.text
    assert '(was: desc:"old hint")' in diff.text

    replaced = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="button",
                name="New",
                backend_node_id=20,
                interactive=True,
            )
        ],
    )
    replaced_diff = snapshot.diff_snapshots(prev, replaced, fallback_to_full=False)
    removed_lines = [line for line in replaced_diff.text.splitlines() if line.startswith("- ")]
    assert removed_lines and "[e1]" not in removed_lines[0]


def test_diff_falls_back_when_same_url_replaces_every_node() -> None:
    prev = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Old one", backend_node_id=1, interactive=True
            ),
            snapshot.SnapshotNode(
                ref="e2", role="button", name="Old two", backend_node_id=2, interactive=True
            ),
        ],
    )
    curr = snapshot.Snapshot(
        url="https://demo.local",
        title="Demo",
        nodes=[
            snapshot.SnapshotNode(
                ref="e3", role="button", name="Brand new", backend_node_id=3, interactive=True
            )
        ],
    )
    diff = snapshot.diff_snapshots(prev, curr)
    assert diff.full_fallback is True
    assert "@ full snapshot (page replaced)" in diff.text


def test_interactive_scope_wins_over_all_refs_and_keeps_flat_indentation() -> None:
    assert snapshot.make_scope(interactive_only=True, all_refs=True) == "filtered:interactive"
    raw = [
        _ax("1", "RootWebArea", "SPA", children=["2", "3"]),
        _ax("2", "generic", children=["4"]),
        _ax("3", "StaticText", "Click me", backend_id=501),
        _ax("4", "button", "Save", backend_id=502),
    ]
    snap = snapshot.build_snapshot_from_ax_tree(
        raw,
        interactive_only=True,
        all_refs=True,
        clickable_backend_ids={501},
    )
    clickable = next(node for node in snap.nodes if node.role == "clickable")
    assert clickable.ref and clickable.depth == 0
    assert all(node.depth == 0 for node in snap.nodes)


def test_format_snapshot_truncates_long_urls() -> None:
    long_url = "data:text/html," + "a" * 500
    snap = snapshot.Snapshot(url=long_url, title="", nodes=[])
    header = snapshot.format_snapshot(snap).splitlines()[0]
    assert long_url not in header
    assert header.endswith("…")
    assert len(header) < 200


def test_statictext_dedup_preserves_short_words_inside_labeled_containers() -> None:
    raw = [
        _ax("1", "RootWebArea", "App", children=["2", "3", "4"]),
        _ax("2", "region", "Notifications", backend_id=10, children=["2a"]),
        _ax("2a", "StaticText", "No"),
        _ax("3", "region", "Configuration", backend_id=11, children=["3a"]),
        _ax("3a", "StaticText", "on"),
        _ax("4", "button", "Go back", backend_id=12, children=["4a"]),
        _ax("4a", "StaticText", "Go"),
    ]
    snap = snapshot.build_snapshot_from_ax_tree(raw, url="https://app.local", title="App")
    text = snapshot.format_snapshot(snap)
    assert '"No"' in text
    assert '"on"' in text
    assert text.count("Go") == 1


def test_pointer_cursor_generic_icon_with_title_gets_clickable_ref() -> None:
    raw = [
        _ax("1", "RootWebArea", "Table", children=["2", "3"]),
        _ax("2", "generic", "Edit", backend_id=601, children=["2a"]),
        _ax("2a", "image", "", backend_id=602),
        _ax("3", "generic", "Actions", backend_id=603, children=["3a"]),
        _ax("3a", "button", "Delete", backend_id=604),
    ]
    snap = snapshot.build_snapshot_from_ax_tree(
        raw,
        url="https://table.local",
        title="Table",
        clickable_backend_ids={601, 603},
    )
    text = snapshot.format_snapshot(snap)
    assert '[e1] clickable "Edit"' in text
    assert 'clickable "Actions"' not in text


def test_collapsed_combobox_prunes_large_option_lists_but_keeps_small_ones() -> None:
    many_options = [
        {
            "nodeId": f"opt-{year}",
            "role": {"value": "option"},
            "name": {"value": str(year)},
            "properties": (
                [{"name": "selected", "value": {"type": "boolean", "value": True}}]
                if year == 2026
                else []
            ),
        }
        for year in range(1900, 2101)
    ]
    raw_large: list[dict[str, Any]] = [
        _ax("1", "RootWebArea", "Datepicker", children=["2"]),
        {
            "nodeId": "2",
            "role": {"value": "combobox"},
            "name": {"value": "Year"},
            "value": {"value": "2026"},
            "properties": [{"name": "expanded", "value": {"type": "boolean", "value": False}}],
            "childIds": [opt["nodeId"] for opt in many_options],
        },
        *many_options,
    ]
    snap_large = snapshot.build_snapshot_from_ax_tree(raw_large)
    text_large = snapshot.format_snapshot(snap_large)
    assert 'option "2026" selected' in text_large
    assert 'option "1900"' not in text_large
    assert 'option "2100"' not in text_large

    small_options = [_ax(f"s-{i}", "option", f"Opt {i}") for i in range(4)]
    raw_small: list[dict[str, Any]] = [
        _ax("1", "RootWebArea", "Small", children=["2"]),
        {
            "nodeId": "2",
            "role": {"value": "combobox"},
            "name": {"value": "Choice"},
            "properties": [{"name": "expanded", "value": {"type": "boolean", "value": False}}],
            "childIds": [opt["nodeId"] for opt in small_options],
        },
        *small_options,
    ]
    snap_small = snapshot.build_snapshot_from_ax_tree(raw_small)
    text_small = snapshot.format_snapshot(snap_small)
    for i in range(4):
        assert f'option "Opt {i}"' in text_small
