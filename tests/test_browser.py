"""Unit tests for chrome_cdp.browser (coordinates, key chords, diffs, SoM cleanup)."""

from __future__ import annotations

import base64
import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from chrome_cdp import browser, cdp, pipeline, snapshot


class _MockCDP:
    def __init__(self, handler: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sessions: list[tuple[str, dict[str, Any], str | None]] = []
        self.last_session_id: str | None = None
        self._handler = handler
        self._listeners: dict[str, list[Any]] = {}

    def on(self, method: str, cb: Any) -> None:
        self._listeners.setdefault(method, []).append(cb)

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        payload = params or {}
        self.calls.append((method, payload))
        self.sessions.append((method, payload, session_id))
        self.last_session_id = session_id
        return cast(dict[str, Any], self._handler(method, payload))

    def send_with_optional(
        self, required: tuple[str, dict[str, Any]], optional: tuple[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, Any] | cdp.CDPCommandError]:
        result = self.send(*required)
        try:
            return result, self.send(*optional)
        except cdp.CDPCommandError as exc:
            return result, exc

    def send_or_event(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        **_kw: Any,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        payload = params or {}
        self.calls.append((method, payload))
        self.sessions.append((method, payload, session_id))
        self.last_session_id = session_id
        res = self._handler(method, payload)
        if isinstance(res, tuple):
            return res
        return res, None

    def poll_events(
        self, timeout: float = 0.0, *, ready_only: bool = False
    ) -> list[dict[str, Any]]:
        return []

    def drain_events(self, method: str | None = None) -> list[dict[str, Any]]:
        return []

    def wait_for_event(self, method: str, **_kw: Any) -> dict[str, Any]:
        return {"method": method, "params": {}}

    def close(self) -> None:
        pass


def test_parse_xy_and_key_chord() -> None:
    assert browser.parse_xy("420,310") == (420.0, 310.0)
    assert browser.parse_xy("100x200") == (100.0, 200.0)
    with pytest.raises(browser.BrowserError):
        browser.parse_xy("not-a-coord")

    assert browser.parse_key_chord("Control+Shift+a") == ("a", "KeyA", 65, "", 2 | 8)
    assert browser.parse_key_chord("Enter") == ("Enter", "Enter", 13, "\r", 0)
    assert browser.parse_key_chord("F5")[:3] == ("F5", "F5", 116)
    with pytest.raises(browser.BrowserError):
        browser.parse_key_chord("BogusMod+a")


def test_shot_som_cleans_up_overlay_on_error_and_preserves_baseline(tmp_path: Path) -> None:
    cleaned = False

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleaned
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if (
                "__chrome_cdp_som_overlay__" in expr
                and "remove()" in expr
                and "drawMark" not in expr
            ):
                cleaned = True
                return {"result": {"type": "undefined"}}
            if "drawMark" in expr:
                return {
                    "result": {
                        "value": [
                            {
                                "ref": "m1",
                                "tag": "button",
                                "role": "button",
                                "name": "Play",
                                "x": 10,
                                "y": 20,
                                "width": 100,
                                "height": 40,
                                "in_shadow": False,
                            }
                        ]
                    }
                }
            return {"result": {"value": {"url": "https://x.test", "title": "X"}}}
        if method == "Page.captureScreenshot":
            raise cdp.CDPCommandError(method, -32000, "capture failed")
        return {}

    mock_client: Any = _MockCDP(handler)
    page = browser.BrowserPage(mock_client, "T1", instance_dir=tmp_path)
    with pytest.raises(cdp.CDPCommandError):
        page.shot(tmp_path / "fail.png", som=True)
    assert cleaned is True

    # On a successful SoM shot with no prior snap, baseline must remain None (not empty full snap).
    def ok_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"\x89PNG").decode("ascii")}
        return handler(method, params)

    ok_client: Any = _MockCDP(ok_handler)
    page2 = browser.BrowserPage(ok_client, "T2", instance_dir=tmp_path)
    sres = page2.shot(som=True)
    assert len(sres.som_marks) == 1
    assert snapshot.load_baseline_snapshot(tmp_path, "T2") is None
    latest = snapshot.load_cached_snapshot(tmp_path, "T2")
    assert latest is not None and latest.find_ref("m1") is not None


@pytest.mark.parametrize("navigate_at", ["styles", "vision"])
def test_full_snapshot_rejects_navigation_during_capture(tmp_path: Path, navigate_at: str) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if (navigate_at == "styles" and method == "DOMSnapshot.captureSnapshot") or (
            navigate_at == "vision" and params.get("expression") == snapshot.VISION_DETECT_JS
        ):
            for listener in client._listeners["Page.frameNavigated"]:
                listener({"params": {"frame": {"id": "top"}}})
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="navigated"):
        page.snap()
    assert snapshot.load_cached_snapshot(tmp_path, "T1") is None


def test_post_action_does_not_cache_page_info_from_a_previous_document(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate" and "location.href" in params.get("expression", ""):
            for listener in client._listeners["Page.frameNavigated"]:
                listener({"params": {"frame": {"id": "top"}}})
            return {"result": {"value": {"url": "https://old.test"}}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    result = page._after_action("clicked", baseline=None, diff=True)
    assert "navigated" in result.diff
    assert snapshot.load_cached_snapshot(tmp_path, "T1") is None


def test_full_snapshot_tolerates_optional_style_command_errors() -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "DOMSnapshot.captureSnapshot":
            raise cdp.CDPCommandError(method, -32601, "unavailable")
        if method == "Accessibility.getFullAXTree":
            return {"nodes": [{"nodeId": "1", "role": {"value": "button"}}]}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1")
    snap, _ = page.snap()
    assert [node.role for node in snap.nodes] == ["button"]


def test_snapshot_reads_only_the_cache_needed_for_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: Any = _MockCDP(lambda *_: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    reads: list[str] = []
    read = snapshot._read_snapshot_file

    def track(path: Path) -> snapshot.Snapshot | None:
        reads.append(path.name)
        return read(path)

    monkeypatch.setattr(snapshot, "_read_snapshot_file", track)
    page.snap()
    assert len(reads) == 1
    reads.clear()
    page.snap(interactive=True)
    assert len(reads) == 1
    reads.clear()
    page.snap(interactive=True, diff=True)
    assert len(reads) == 1
    reads.clear()
    page.snap(diff=True)
    assert len(reads) == 2
    assert any(".baseline" in filename for filename in reads)


def test_actions_skip_cache_reads_unless_resolving_refs_or_taking_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: Any = _MockCDP(lambda *_: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    reads: list[Path] = []

    def track(path: Path) -> None:
        reads.append(path)

    monkeypatch.setattr(snapshot, "_read_snapshot_file", track)
    page.click(xy=(2, 3), diff=False)
    page.fill("hello", xy=(2, 3), append=True, diff=False)
    page.press("Enter", diff=False)
    assert reads == []
    with pytest.raises(browser.BrowserError, match="no cached snapshot"):
        page.click(ref="e1", diff=False)
    assert len(reads) == 1
    reads.clear()
    assert page.press("Enter", diff=False, full_snap=True).diff
    assert reads


def test_snap_interactive_does_not_inflate_subsequent_action_diff(tmp_path: Path) -> None:
    def _ax_nodes(input_val: str) -> list[dict[str, Any]]:
        return [
            {
                "nodeId": "1",
                "role": {"value": "RootWebArea"},
                "name": {"value": "Demo"},
                "childIds": ["2", "3"],
            },
            {
                "nodeId": "2",
                "role": {"value": "StaticText"},
                "name": {"value": "Static paragraph text"},
                "backendDOMNodeId": 10,
            },
            {
                "nodeId": "3",
                "role": {"value": "textbox"},
                "name": {"value": "Query"},
                "value": {"value": input_val},
                "backendDOMNodeId": 11,
            },
        ]

    state_box = {"val": ""}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Accessibility.getFullAXTree":
            return {"nodes": _ax_nodes(state_box["val"])}
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://demo.local", "title": "Demo"}}}
            return {"result": {"value": []}}
        if method == "DOM.getContentQuads":
            return {"quads": [[0, 0, 100, 0, 100, 20, 0, 20]]}
        if method == "Input.insertText":
            state_box["val"] += str(params.get("text", ""))
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    # Full snap establishes baseline, then interactive snap updates only latest ref map.
    page.snap(interactive=False, vision_hints=False)
    # Attach a SoM mark to make sure _after_action preserves it on the same URL.
    cached = snapshot.load_cached_snapshot(tmp_path, "T1")
    assert cached is not None
    cached.som_marks = [
        snapshot.SomMark(
            ref="m1", tag="button", role="button", name="OK", x=0, y=0, width=10, height=10
        )
    ]
    snapshot.save_cached_snapshot(tmp_path, "T1", cached)

    page.snap(interactive=True, vision_hints=False)
    res = page.fill("hello", ref="e1", append=True, diff=True, wait_after=0.0)

    # Static text must NOT be emitted as a spurious '+' addition!
    assert "Static paragraph text" not in res.diff
    assert 'val="hello"' in res.diff
    after = snapshot.load_cached_snapshot(tmp_path, "T1")
    assert after is not None and after.find_ref("m1") is not None


def test_snap_find_filters_output_and_updates_ref_cache(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Accessibility.getFullAXTree":
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "Demo"},
                        "childIds": ["2", "3", "4", "5", "6"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "StaticText"},
                        "name": {"value": "Far away heading"},
                    },
                    {
                        "nodeId": "3",
                        "role": {"value": "StaticText"},
                        "name": {"value": "Filler one"},
                    },
                    {
                        "nodeId": "4",
                        "role": {"value": "StaticText"},
                        "name": {"value": "Filler two"},
                    },
                    {
                        "nodeId": "5",
                        "role": {"value": "button"},
                        "name": {"value": "Save Profile"},
                        "backendDOMNodeId": 11,
                    },
                    {
                        "nodeId": "6",
                        "role": {"value": "button"},
                        "name": {"value": "Other"},
                        "backendDOMNodeId": 12,
                    },
                ]
            }
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://demo.local", "title": "Demo"}}}
            return {"result": {"value": []}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    snap_obj, text = page.snap(find="save profile", vision_hints=False)
    assert '> [e1] button "Save Profile"' in text
    assert "Far away heading" not in text
    assert snap_obj.find_ref("e1") is not None
    cached = snapshot.load_cached_snapshot(tmp_path, "T1")
    assert cached is not None and cached.find_ref("e1") is not None

    with pytest.raises(browser.BrowserError, match="invalid --find pattern"):
        page.snap(find="[", vision_hints=False)
    with pytest.raises(browser.BrowserError, match="cannot be combined"):
        page.snap(diff=True, find="save", vision_hints=False)


def test_click_on_dialog_and_fill_append_focused(tmp_path: Path) -> None:
    dialog_handled: list[dict[str, Any]] = []
    inserted: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mousePressed":
            return None, {
                "method": "Page.javascriptDialogOpening",
                "params": {"type": "confirm", "message": "Sure?"},
            }
        if method == "Page.handleJavaScriptDialog":
            dialog_handled.append(params)
            return {}
        if method == "Input.insertText":
            inserted.append(str(params.get("text", "")))
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.click(xy=(50.0, 60.0), on_dialog="accept", diff=False, wait_after=0.0)
    assert dialog_handled == [{"accept": True}]
    assert "[accepted]" in res.format_text()

    # fill(..., append=True) without a target types directly into focused element.
    res_type = page.fill("ab", append=True, delay_ms=1, diff=False, wait_after=0.0)
    assert inserted == ["a", "b"]
    assert "focused element" in res_type.summary

    with pytest.raises(browser.BrowserError, match="fill requires"):
        page.fill("x", diff=False)


def test_auth_url_hint_matches_login_and_sso_redirects() -> None:
    assert "login" in str(browser.auth_url_hint("https://example.com/login"))
    assert "sso" in str(browser.auth_url_hint("https://sso.example.com/cas/login"))
    assert browser.auth_url_hint("https://example.com/app?return_to=https%3A%2F%2Fx") is not None
    assert browser.auth_url_hint("https://example.com/oauth2/authorize?client_id=x") is not None
    assert browser.auth_url_hint("https://example.com/about") is None
    assert browser.auth_url_hint("https://example.com/authors") is None


def test_open_flags_auth_required_and_formats_notice(tmp_path: Path) -> None:
    final_url = "https://app.example.com/login"

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {"result": {"value": {"url": final_url, "title": "Sign in"}}}
            return {
                "result": {
                    "value": {
                        "password_fields": 1,
                        "otp_fields": 0,
                        "form_in_viewport": True,
                        "text_length": 400,
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.open("https://app.example.com/dashboard", wait="none")
    assert res.data["auth"]["required"] is True
    assert res.data["auth"]["confidence"] == "high"
    assert res.notices and res.notices[0].startswith("! auth-required")
    assert "! auth-required" in res.format_text()


def test_auth_detection_ignores_public_page_login_modal(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://example.com/", "title": "Home"}}}
            return {
                "result": {
                    "value": {
                        "password_fields": 1,
                        "otp_fields": 0,
                        "form_in_viewport": True,
                        "text_length": 6000,
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    assert page.auth_state(requested_url="https://example.com/") is None


def test_auth_detection_uses_http_status_and_redirect_without_password(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {
                    "result": {
                        "value": {
                            "url": "https://idp.example.com/account/choose",
                            "title": "Choose account",
                        }
                    }
                }
            return {
                "result": {
                    "value": {
                        "password_fields": 0,
                        "otp_fields": 0,
                        "form_in_viewport": False,
                        "text_length": 500,
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    page._main_doc_status = 401
    auth = page.auth_state()
    assert auth is not None
    assert auth["reason"] == "HTTP 401"

    page._main_doc_status_url = "https://other.example.com/old"
    assert page.auth_state() is None

    page._main_doc_status = 200
    page._main_doc_status_url = ""
    auth = page.auth_state(requested_url="https://app.example.com/dashboard")
    assert auth is not None
    assert auth["confidence"] == "medium"
    assert "redirected" in auth["reason"]


def test_snap_stitches_child_iframe_ax_tree(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": "https://portal.local/#/", "title": "Portal"}}}
        if method == "Page.getFrameTree":
            return {
                "frameTree": {
                    "frame": {"id": "MAIN"},
                    "childFrames": [{"frame": {"id": "CHILD1"}}],
                }
            }
        if method == "DOM.getFrameOwner" and params.get("frameId") == "CHILD1":
            return {"backendNodeId": 79}
        if method == "Accessibility.getFullAXTree":
            if params.get("frameId") == "CHILD1":
                return {
                    "nodes": [
                        {
                            "nodeId": "1",
                            "role": {"value": "RootWebArea"},
                            "name": {"value": "Inner"},
                            "childIds": ["2", "3"],
                        },
                        {
                            "nodeId": "2",
                            "role": {"value": "heading"},
                            "name": {"value": "Latest Notices"},
                            "backendDOMNodeId": 201,
                        },
                        {
                            "nodeId": "3",
                            "role": {"value": "link"},
                            "name": {"value": "Notice 1"},
                            "backendDOMNodeId": 202,
                        },
                    ]
                }
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "Portal"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "Iframe"},
                        "name": {"value": ""},
                        "backendDOMNodeId": 79,
                    },
                ]
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    snap_obj, text = page.snap(vision_hints=False)
    assert "Latest Notices" in text
    assert '[e1] link "Notice 1"' in text
    node = snap_obj.find_ref("e1")
    assert isinstance(node, snapshot.SnapshotNode) and node.backend_node_id == 202


def test_snap_stitches_out_of_process_iframe_ax_tree(tmp_path: Path) -> None:
    main_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Host"},
            "childIds": ["2"],
        },
        {
            "nodeId": "2",
            "role": {"value": "Iframe"},
            "name": {"value": ""},
            "backendDOMNodeId": 79,
        },
    ]
    oopif_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "OOPIF Child"},
            "childIds": ["2", "3"],
        },
        {
            "nodeId": "2",
            "role": {"value": "button"},
            "name": {"value": "Inside OOPIF"},
            "backendDOMNodeId": 201,
        },
        {
            "nodeId": "3",
            "role": {"value": "StaticText"},
            "name": {"value": "OOPIF details"},
            "backendDOMNodeId": 202,
        },
    ]

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        session_id = client.last_session_id
        if method == "Page.getFrameTree":
            if session_id == "S1":
                return {"frameTree": {"frame": {"id": "OOPIF1"}}}
            return {"frameTree": {"frame": {"id": "MAIN"}}}
        if method == "Target.getTargets":
            return {
                "targetInfos": [
                    {"targetId": "OOPIF-TARGET", "type": "iframe"},
                    {"targetId": "PAGE-TARGET", "type": "page"},
                ]
            }
        if method == "Target.attachToTarget":
            assert params == {"targetId": "OOPIF-TARGET", "flatten": True}
            return {"sessionId": "S1"}
        if method == "Target.detachFromTarget":
            return {}
        if method == "DOM.getFrameOwner" and params.get("frameId") == "OOPIF1":
            return {"backendNodeId": 79}
        if method == "Accessibility.getFullAXTree":
            if session_id == "S1":
                return {"nodes": oopif_nodes}
            return {"nodes": main_nodes}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    nodes = page._collect_full_ax_tree()

    iframe_node = next(n for n in nodes if n.get("backendDOMNodeId") == 79)
    assert "f1:1" in iframe_node["childIds"]
    child_names = [
        n.get("name", {}).get("value") for n in nodes if n.get("backendDOMNodeId") == 201
    ]
    assert child_names == ["Inside OOPIF"]

    session_calls = [(method, sid) for method, _, sid in client.sessions if sid is not None]
    assert ("Page.getFrameTree", "S1") in session_calls
    assert ("Accessibility.getFullAXTree", "S1") in session_calls
    assert any(
        method == "Target.detachFromTarget" and params.get("sessionId") == "S1"
        for method, params in client.calls
    )
    owner_calls = [
        (method, sid)
        for method, params, sid in client.sessions
        if method == "DOM.getFrameOwner" and params.get("frameId") == "OOPIF1"
    ]
    assert owner_calls == [("DOM.getFrameOwner", None)]


def test_oopif_session_detached_when_ax_fetch_fails(tmp_path: Path) -> None:
    main_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Host"},
            "childIds": ["2"],
        },
        {
            "nodeId": "2",
            "role": {"value": "Iframe"},
            "backendDOMNodeId": 79,
        },
    ]

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        session_id = client.last_session_id
        if method == "Page.getFrameTree":
            if session_id == "S1":
                return {"frameTree": {"frame": {"id": "OOPIF1"}}}
            return {"frameTree": {"frame": {"id": "MAIN"}}}
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "OOPIF-TARGET", "type": "iframe"}]}
        if method == "Target.attachToTarget":
            return {"sessionId": "S1"}
        if method == "Target.detachFromTarget":
            return {}
        if method == "DOM.getFrameOwner":
            return {"backendNodeId": 79}
        if method == "Accessibility.getFullAXTree":
            if session_id == "S1":
                raise cdp.CDPCommandError(method, -32000, "AX tree unavailable")
            return {"nodes": main_nodes}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    nodes = page._collect_full_ax_tree()

    assert [n.get("backendDOMNodeId") for n in nodes] == [None, 79]
    assert any(
        method == "Target.detachFromTarget" and params.get("sessionId") == "S1"
        for method, params in client.calls
    )


def test_oopif_attach_failure_keeps_same_process_stitch(tmp_path: Path) -> None:
    main_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Host"},
            "childIds": ["2"],
        },
        {
            "nodeId": "2",
            "role": {"value": "Iframe"},
            "backendDOMNodeId": 79,
        },
    ]
    local_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Local Child"},
            "childIds": ["2", "3"],
        },
        {
            "nodeId": "2",
            "role": {"value": "heading"},
            "name": {"value": "Same Process Child"},
            "backendDOMNodeId": 101,
        },
        {
            "nodeId": "3",
            "role": {"value": "StaticText"},
            "name": {"value": "Local details"},
            "backendDOMNodeId": 102,
        },
    ]

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.getFrameTree":
            return {
                "frameTree": {
                    "frame": {"id": "MAIN"},
                    "childFrames": [{"frame": {"id": "CHILD1"}}],
                }
            }
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "OOPIF-TARGET", "type": "iframe"}]}
        if method == "Target.attachToTarget":
            raise cdp.CDPCommandError(method, -32000, "attach refused")
        if method == "Accessibility.getFullAXTree":
            if params.get("frameId") == "CHILD1":
                return {"nodes": local_nodes}
            return {"nodes": main_nodes}
        if method == "DOM.getFrameOwner" and params.get("frameId") == "CHILD1":
            return {"backendNodeId": 79}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    nodes = page._collect_full_ax_tree()

    child = next(n for n in nodes if n.get("backendDOMNodeId") == 101)
    assert child["name"]["value"] == "Same Process Child"
    iframe_node = next(n for n in nodes if n.get("backendDOMNodeId") == 79)
    assert "f1:1" in iframe_node["childIds"]
    assert not any(method == "Target.detachFromTarget" for method, _ in client.calls)


def test_open_snap_settles_empty_csr_page(tmp_path: Path) -> None:
    ax_calls = {"n": 0}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.navigate":
            return {"loaderId": "L1"}
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://spa.local/", "title": "SPA"}}}
            return {"result": {"value": []}}
        if method == "Accessibility.getFullAXTree":
            ax_calls["n"] += 1
            if ax_calls["n"] == 1:
                return {"nodes": [{"nodeId": "1", "role": {"value": "RootWebArea"}}]}
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "heading"},
                        "name": {"value": "Hydrated"},
                        "backendDOMNodeId": 10,
                    },
                ]
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.open("https://spa.local/", snap_after=True, timeout=2.0)
    assert ax_calls["n"] >= 2
    assert "Hydrated" in res.diff


def test_parse_key_chord_does_not_infer_shift_from_uppercase() -> None:
    assert browser.parse_key_chord("Control+A") == ("A", "KeyA", 65, "", 2)
    assert browser.parse_key_chord("Shift+a") == ("a", "KeyA", 65, "A", 8)
    assert browser.parse_key_chord("A") == ("A", "KeyA", 65, "A", 0)
    assert browser.parse_key_chord("Shift+A") == ("A", "KeyA", 65, "A", 8)


def test_auth_query_keys_match_exactly() -> None:
    assert browser.auth_url_hint("https://example.com/?return_to=%2Fapp") is not None
    assert browser.auth_url_hint("https://example.com/?notreturn_to=%2Fapp") is None
    assert browser.auth_url_hint("https://example.com/?redirect_uri=%2Fapp") is not None
    assert browser.auth_url_hint("https://example.com/?xredirect_uri=%2Fapp") is None


def test_open_removes_networkidle_listener(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.navigate":
            return {"loaderId": "L1"}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.open("https://x.test/", wait="networkidle", timeout=0.2)
    assert not client._listeners.get("*")


def test_open_handles_on_load_dialog(tmp_path: Path) -> None:
    handled: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "Page.navigate":
            return (
                None,
                {
                    "method": "Page.javascriptDialogOpening",
                    "params": {"type": "alert", "message": "Welcome"},
                },
            )
        if method == "Page.handleJavaScriptDialog":
            handled.append(params)
            return {}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.open("https://x.test/", wait="none")
    assert handled == [{"accept": True}]
    assert res.dialog is not None and res.dialog["_handled"] == "accepted"


def test_click_and_fill_reject_occluded_or_off_viewport_targets(tmp_path: Path) -> None:
    outcome: dict[str, Any] = {
        "ok": False,
        "kind": "occluded",
        "occluder": "div#overlay",
        "x": 50,
        "y": 60,
    }

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "DOM.getContentQuads":
            return {"quads": [[0, 0, 100, 0, 100, 20, 0, 20]]}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-1"}}
        if method == "Runtime.callFunctionOn":
            if "HTMLOptionElement" in str(params.get("functionDeclaration", "")):
                return {"result": {"value": False}}
            return {"result": {"value": dict(outcome)}}
        return {}

    cached = snapshot.Snapshot(
        url="https://x.test/",
        title="X",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1", role="button", name="Go", backend_node_id=10, interactive=True
            )
        ],
    )
    snapshot.save_cached_snapshot(tmp_path, "T1", cached)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="occluded by div#overlay"):
        page.click(ref="e1", diff=False, wait_after=0.0)

    outcome.update(
        {
            "kind": "off-viewport",
            "viewport": {"width": 800, "height": 600},
            "x": 1200,
            "y": 50,
        }
    )
    with pytest.raises(browser.BrowserError, match="outside the viewport"):
        page.fill("x", ref="e1", diff=False, wait_after=0.0)


def test_fill_and_press_handle_dialogs(tmp_path: Path) -> None:
    handled: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "Input.dispatchKeyEvent" and params.get("key") == "Enter":
            return (
                None,
                {
                    "method": "Page.javascriptDialogOpening",
                    "params": {"type": "confirm", "message": "Submit?"},
                },
            )
        if method == "Page.handleJavaScriptDialog":
            handled.append(params)
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    fill_res = page.fill(
        "hi",
        xy=(20.0, 30.0),
        submit=True,
        on_dialog="accept",
        diff=False,
        wait_after=0.0,
    )
    assert fill_res.dialog is not None and fill_res.dialog["_handled"] == "accepted"
    press_res = page.press(
        "Enter",
        on_dialog="dismiss",
        dialog_prompt="ignored",
        diff=False,
        wait_after=0.0,
    )
    assert press_res.dialog is not None and press_res.dialog["_handled"] == "dismissed"
    assert handled[0] == {"accept": True}
    assert handled[1]["accept"] is False
    assert handled[1]["promptText"] == "ignored"


def test_text_selector_pierces_shadow_dom(tmp_path: Path) -> None:
    expressions: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expressions.append(str(params.get("expression", "")))
            return {"result": {"value": "Shadow content"}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    assert page.text(selector="#host >>> #inner") == "Shadow content"
    assert expressions and "shadowRoot" in expressions[0]
    assert '"#host"' in expressions[0] and '"#inner"' in expressions[0]


def test_shot_without_marks_clears_stale_som_refs(tmp_path: Path) -> None:
    stale = snapshot.Snapshot(
        url="https://x.test/",
        title="X",
        nodes=[snapshot.SnapshotNode(ref="e1", role="button", name="Go", backend_node_id=1)],
        som_marks=[
            snapshot.SomMark(
                ref="m1", tag="button", role="button", name="Old", x=0, y=0, width=1, height=1
            )
        ],
        scope="som-only",
    )
    snapshot.save_cached_snapshot(tmp_path, "T1", stale)

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "drawMark" in expr:
                return {"result": {"value": []}}
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
            return {"result": {"type": "undefined"}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"\x89PNG").decode("ascii")}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.shot(som=True)
    assert res.som_marks == []
    latest = snapshot.load_cached_snapshot(tmp_path, "T1")
    assert latest is not None and latest.som_marks == []
    assert latest.find_ref("m1") is None


def test_network_response_ignores_subframes(tmp_path: Path) -> None:
    client: Any = _MockCDP(lambda method, params: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page._main_frame_id = "MAIN"
    page._on_network_response(
        {
            "params": {
                "type": "Document",
                "frameId": "CHILD",
                "response": {"status": 500, "url": "https://x.test/frame"},
            }
        }
    )
    assert page._main_doc_status is None
    page._on_network_response(
        {
            "params": {
                "type": "Document",
                "frameId": "MAIN",
                "response": {"status": 200, "url": "https://x.test/"},
            }
        }
    )
    assert page._main_doc_status == 200


def test_auth_ignores_benign_scheme_upgrade(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://example.com/app/", "title": "App"}}}
            return {
                "result": {
                    "value": {
                        "password_fields": 0,
                        "otp_fields": 0,
                        "form_in_viewport": False,
                        "text_length": 200,
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    assert page.auth_state(requested_url="http://example.com/app") is None


def test_hover_dispatches_mouse_moved_and_returns_diff(tmp_path: Path) -> None:
    mouse_events: list[dict[str, Any]] = []
    heading = {"name": "Before"}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
            return {"result": {"value": []}}
        if method == "Accessibility.getFullAXTree":
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "X"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "button"},
                        "name": {"value": heading["name"]},
                        "backendDOMNodeId": 10,
                    },
                ]
            }
        if method == "DOM.getContentQuads":
            return {"quads": [[10, 20, 30, 20, 30, 40, 10, 40]]}
        if method == "Input.dispatchMouseEvent":
            mouse_events.append(dict(params))
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.snap(vision_hints=False)
    heading["name"] = "After"

    res = page.hover(ref="e1", wait_after=0.0, diff=True)
    assert "hovered" in res.summary
    assert "After" in res.diff
    moved = [event for event in mouse_events if event.get("type") == "mouseMoved"]
    assert moved and moved[-1]["x"] == 20.0 and moved[-1]["y"] == 30.0

    xy_res = page.hover(xy=(5.0, 6.0), wait_after=0.0, diff=False)
    assert xy_res.summary == "hovered (5,6)"
    assert mouse_events[-1]["type"] == "mouseMoved"
    assert (mouse_events[-1]["x"], mouse_events[-1]["y"]) == (5.0, 6.0)


def test_console_logs_merges_replay_ring_and_exceptions(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _emit(method: str, params: dict[str, Any]) -> None:
        client = holder["client"]
        for callback in list(client._listeners.get(method, [])):
            callback({"method": method, "params": params})

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.enable":
            _emit(
                "Runtime.consoleAPICalled",
                {
                    "type": "log",
                    "args": [{"type": "string", "value": "hello"}],
                    "timestamp": 1_700_000_000.0,
                    "stackTrace": {
                        "callFrames": [{"url": "https://x.test/app.js", "lineNumber": 41}]
                    },
                },
            )
            _emit(
                "Runtime.exceptionThrown",
                {
                    "timestamp": 1_700_000_001.0,
                    "exceptionDetails": {
                        "text": "Uncaught",
                        "exception": {"description": "Uncaught TypeError: boom"},
                        "url": "https://x.test/app.js",
                        "lineNumber": 41,
                        "columnNumber": 3,
                    },
                },
            )
        elif method == "Log.enable":
            _emit(
                "Log.entryAdded",
                {
                    "entry": {
                        "level": "warning",
                        "text": "deprecated API",
                        "url": "https://x.test/app.js",
                        "lineNumber": 9,
                        "timestamp": 1_700_000_002_000,
                    }
                },
            )
        elif method == "Runtime.evaluate":
            return {
                "result": {
                    "value": [
                        {
                            "level": "log",
                            "text": "hello",
                            "source": "https://x.test/app.js",
                            "line": None,
                            "timestamp": 1_700_000_000_000,
                        },
                        {
                            "level": "warn",
                            "text": "early warn",
                            "source": "https://x.test/app.js",
                            "line": 12,
                            "timestamp": 1_700_000_000_500,
                        },
                    ]
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    logs = page.console_logs(wait_ms=0)

    assert [(entry["level"], entry["text"]) for entry in logs] == [
        ("log", "hello"),
        ("error", "Uncaught TypeError: boom"),
        ("warn", "deprecated API"),
        ("warn", "early warn"),
    ]
    error = logs[1]
    assert error["source"] == "https://x.test/app.js"
    assert error["line"] == 42
    assert logs[2]["line"] == 10
    assert not client._listeners.get("Runtime.consoleAPICalled")
    assert not client._listeners.get("Log.entryAdded")


@pytest.mark.parametrize("timeout", [0.0, 0.1])
def test_expect_keeps_one_shot_console_error_in_artifacts(tmp_path: Path, timeout: float) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Log.enable":
            entry = {"level": "error", "text": "Permissions policy violation", "url": "app.js"}
            for callback in client._listeners["Log.entryAdded"]:
                callback({"params": {"entry": entry}})
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    report = pipeline.run_pipeline(
        page, [{"expect": {"console_errors": False, "timeout": timeout}}], artifact_dir=tmp_path
    )
    assert not report["ok"]
    logs = json.loads((tmp_path / "console.json").read_text(encoding="utf-8"))
    assert [(e["level"], e["text"]) for e in logs] == [("error", "Permissions policy violation")]


def test_net_logs_merges_sources_and_filters_failures(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _emit(method: str, params: dict[str, Any]) -> None:
        client = holder["client"]
        for callback in list(client._listeners.get(method, [])):
            callback({"method": method, "params": params})

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Network.enable":
            _emit(
                "Network.requestWillBeSent",
                {
                    "requestId": "r1",
                    "type": "XHR",
                    "request": {"method": "POST", "url": "https://x.test/live"},
                },
            )
            _emit(
                "Network.responseReceived",
                {
                    "requestId": "r1",
                    "type": "XHR",
                    "response": {"status": 500, "url": "https://x.test/live"},
                },
            )
            _emit(
                "Network.requestWillBeSent",
                {
                    "requestId": "r2",
                    "type": "Fetch",
                    "request": {"method": "GET", "url": "https://x.test/missing"},
                },
            )
            _emit(
                "Network.loadingFailed",
                {
                    "requestId": "r2",
                    "type": "Fetch",
                    "errorText": "net::ERR_FAILED",
                },
            )
            _emit(
                "Network.responseReceived",
                {
                    "requestId": "r3",
                    "type": "Stylesheet",
                    "response": {"url": "/app.css", "status": 200},
                },
            )
        elif method == "Runtime.evaluate":
            return {
                "result": {
                    "value": {
                        "href": "https://x.test/page",
                        "resources": [
                            {"name": "/missing", "type": "fetch", "status": 200},
                            {"name": "/app.css", "type": "link", "status": 200},
                            {
                                "name": "https://x.test/app.js",
                                "type": "script",
                                "duration": 12.5,
                                "transferSize": 900,
                            },
                            {
                                "name": "https://x.test/api/ok",
                                "type": "fetch",
                                "duration": 3.0,
                                "transferSize": 40,
                            },
                        ],
                        "requests": [
                            {
                                "method": "GET",
                                "url": "/api/ok",
                                "status": 200,
                                "ok": True,
                                "duration": 4.0,
                                "failed": False,
                                "type": "fetch",
                            },
                            {
                                "method": "GET",
                                "url": "/api/bad",
                                "status": 503,
                                "ok": False,
                                "duration": 9.0,
                                "failed": True,
                                "type": "xhr",
                            },
                        ],
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    entries = page.net_logs(wait_ms=0)
    by_url = {entry["url"]: entry for entry in entries}

    ok = by_url["https://x.test/api/ok"]
    assert ok["method"] == "GET"
    assert ok["status"] == 200
    assert ok["duration_ms"] == 4.0
    assert ok["type"] == "fetch"
    assert ok["failed"] is False

    live = by_url["https://x.test/live"]
    assert live["method"] == "POST"
    assert live["status"] == 500
    assert live["type"] == "xhr"
    assert live["failed"] is True

    attempts = [r for r in entries if r["url"].endswith("/missing")]
    assert [(r["status"], r["failed"]) for r in attempts] == [(200, False), (None, True)]
    assert [r["type"] for r in entries if r["url"].endswith("/app.css")] == ["stylesheet"]
    assert by_url["https://x.test/app.js"]["failed"] is False

    client2: Any = _MockCDP(handler)
    holder["client"] = client2
    page2 = browser.BrowserPage(client2, "T2", instance_dir=tmp_path)
    failed = page2.net_logs(wait_ms=0, failed_only=True)
    assert {entry["url"] for entry in failed} == {
        "https://x.test/live",
        "https://x.test/missing",
        "https://x.test/api/bad",
    }
    assert not client2._listeners.get("Network.requestWillBeSent")


def _action_handler(
    *,
    extra: dict[str, Any] | None = None,
    heading: str = "After",
) -> Callable[[str, dict[str, Any]], dict[str, Any]]:
    """Build a CDP handler that supports a full snap plus click/fill/press paths."""
    state = {"heading": "Before"}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
            if expr.strip().startswith("("):
                return {"result": {"value": {"visible": True, "occluded": False}}}
            return {"result": {"value": []}}
        if method == "Accessibility.getFullAXTree":
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "X"},
                        "childIds": ["2", "3"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "button"},
                        "name": {"value": state["heading"]},
                        "backendDOMNodeId": 10,
                    },
                    {
                        "nodeId": "3",
                        "role": {"value": "textbox"},
                        "name": {"value": "Name"},
                        "backendDOMNodeId": 11,
                    },
                ]
            }
        if method == "DOM.getContentQuads":
            return {"quads": [[10, 20, 30, 20, 30, 40, 10, 40]]}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-1"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": {"ok": True, "value": "ops", "label": "Operator"}}}
        if method in ("Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Input.insertText"):
            return {}
        if extra and method in extra:
            return cast(dict[str, Any], extra[method])
        return {}

    return handler


def test_press_dispatches_key_chord_and_reports_diff(tmp_path: Path) -> None:
    keys: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Input.dispatchKeyEvent":
            keys.append(dict(params))
            return {}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.snap(vision_hints=False)

    res = page.press("Enter", wait_after=0.0, diff=True)
    assert res.summary == "pressed Enter"
    assert any(k.get("type") == "keyDown" for k in keys)
    assert any(k.get("key") == "Enter" for k in keys)


def test_fill_writes_value_and_reports_summary(tmp_path: Path) -> None:
    inserted: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Input.insertText":
            inserted.append(dict(params))
            return {}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.snap(vision_hints=False)

    res = page.fill(ref="e2", value="Alice", wait_after=0.0, diff=True)
    assert "filled" in res.summary
    assert inserted and inserted[-1]["text"] == "Alice"


def test_fill_without_target_or_append_raises(tmp_path: Path) -> None:
    client: Any = _MockCDP(_action_handler())
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="fill requires a ref"):
        page.fill("", wait_after=0.0)


def test_select_requires_a_strategy(tmp_path: Path) -> None:
    client: Any = _MockCDP(_action_handler())
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="requires --value"):
        page.select(ref="e2")


def test_select_by_value_calls_page_function(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.callFunctionOn":
            calls.append(dict(params))
            return {"result": {"value": {"ok": True, "value": "ops"}}}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.snap(vision_hints=False)

    res = page.select(ref="e2", value="ops", wait_after=0.0, diff=False)
    assert "ops" in res.summary or "selected" in res.summary
    assert calls and calls[0]["arguments"][0]["value"] == "ops"


def test_capture_and_restore_storage(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "Runtime.evaluate":
            return {}
        expr = str(params.get("expression", ""))
        seen.append(expr)
        if "('restore'," in expr:
            return {"result": {"value": {"ok": True, "local_count": 1, "session_count": 1}}}
        if '("full", null)' in expr:
            return {
                "result": {
                    "value": {
                        "origin": "https://app.test",
                        "local": {"token": "x"},
                        "session": {"tab": "y"},
                        "indexeddb": [{"name": "auth", "version": 1, "stores": []}],
                    }
                }
            }
        return {
            "result": {
                "value": {
                    "origin": "https://app.test",
                    "local": {"token": "x"},
                    "session": {},
                }
            }
        }

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    light = page.capture_storage()
    assert light["local"] == {"token": "x"}
    full = page.capture_storage(include_indexeddb=True)
    assert full["indexeddb"][0]["name"] == "auth"
    restored = page.restore_storage(full)
    assert restored["ok"] is True
    assert any("('restore'," in expr for expr in seen)

    error_client: Any = _MockCDP(
        lambda _m, _p: {"result": {"value": {"ok": False, "error": "origin mismatch"}}}
    )
    error_page = browser.BrowserPage(error_client, "T2", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="origin mismatch"):
        error_page.restore_storage({"origin": "https://other.test"})


def test_form_values_are_redacted_by_default(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "Runtime.evaluate":
            return {}
        expr = str(params.get("expression", ""))
        if "('fill'" in expr:
            return {
                "result": {
                    "value": {
                        "ok": True,
                        "filled": [
                            {
                                "target": "Password",
                                "label": "Password",
                                "type": "password",
                                "before": "",
                                "after": "secret-value",
                            }
                        ],
                    }
                }
            }
        return {
            "result": {
                "value": [
                    {
                        "label": "Password",
                        "name": "password",
                        "type": "password",
                        "value": "secret-value",
                        "visible": True,
                    },
                    {"label": "Email", "name": "email", "type": "email", "value": "a@b.c"},
                ]
            }
        }

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    fields = page.form_fields()
    assert fields[0]["value"] == "***"
    assert fields[1]["value"] == "a@b.c"
    raw_fields = page.form_fields(redact="off")
    assert raw_fields[0]["value"] == "secret-value"

    res = page.fill_form({"Password": "secret-value"}, diff=False, wait_after=0.0)
    assert res.data["filled"][0]["after"] == "***"
    assert "secret-value" not in str(res.data["filled"])
    assert all_values_redacted(page.form_fields(redact="all"))


def all_values_redacted(fields: list[dict[str, Any]]) -> bool:
    return all(item.get("value") in ("***", "", None, []) for item in fields)


def test_form_fields_and_fill_form_with_validation_notice(tmp_path: Path) -> None:
    state = {"filled": False}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "Runtime.evaluate":
            return {}
        expr = str(params.get("expression", ""))
        if "form_probe" in expr or "('fill'" in expr or "('fields'" in expr:
            if "('fill'" in expr:
                state["filled"] = True
                return {
                    "result": {
                        "value": {
                            "ok": True,
                            "filled": [
                                {
                                    "target": "Email",
                                    "label": "Email",
                                    "type": "email",
                                    "before": "",
                                    "after": "a@b.c",
                                }
                            ],
                        }
                    }
                }
            if state["filled"]:
                return {
                    "result": {
                        "value": [
                            {
                                "label": "Email",
                                "name": "email",
                                "type": "email",
                                "value": "a@b.c",
                                "invalid": True,
                                "validation_message": "missing domain",
                            }
                        ]
                    }
                }
            return {
                "result": {
                    "value": [
                        {
                            "label": "Email",
                            "name": "email",
                            "type": "email",
                            "value": "",
                            "required": True,
                            "invalid": True,
                            "validation_message": "required",
                            "visible": True,
                        }
                    ]
                }
            }
        return {"result": {"value": None}}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    fields = page.form_fields()
    assert fields[0]["label"] == "Email"
    assert fields[0]["required"] is True
    assert page.form_validation_errors()[0]["validation_message"] == "required"

    res = page.fill_form({"Email": "a@b.c"}, diff=False, wait_after=0.0)
    assert "filled 1 form field(s)" in res.summary
    assert res.data["filled"][0]["after"] == "a@b.c"
    assert any("! form-invalid: 1 field(s): Email: missing domain" in n for n in res.notices)
    assert res.data["invalid_fields"][0]["validation_message"] == "missing domain"

    error_client: Any = _MockCDP(
        lambda method, _params: (
            {"result": {"value": {"ok": False, "errors": ["field not found: Missing"]}}}
            if method == "Runtime.evaluate"
            else {}
        )
    )
    error_page = browser.BrowserPage(error_client, "T2", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="field not found: Missing"):
        error_page.fill_form({"Missing": "x"}, diff=False, wait_after=0.0)


def test_semantic_role_and_text_locators(tmp_path: Path) -> None:
    raw = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Demo"},
            "childIds": ["2", "3", "4"],
        },
        {
            "nodeId": "2",
            "role": {"value": "button"},
            "name": {"value": "Save Profile"},
            "backendDOMNodeId": 55,
        },
        {
            "nodeId": "3",
            "role": {"value": "textbox"},
            "name": {"value": "Email"},
            "backendDOMNodeId": 56,
        },
        {
            "nodeId": "4",
            "role": {"value": "StaticText"},
            "name": {"value": "Next Step"},
            "backendDOMNodeId": 57,
        },
    ]
    client: Any = _MockCDP(lambda _m, _p: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(page, "_collect_full_ax_tree", lambda **_kw: raw)
        monkeypatch.setattr(
            page,
            "_center_for_backend_node",
            lambda backend_id: (float(backend_id), 10.0),
        )
        cx, cy, backend_id, label = page._resolve_target_point(
            role="button",
            text="Save Profile",
        )
        assert (cx, cy, backend_id) == (55.0, 10.0, 55)
        assert "role='button'" in label and "Save Profile" in label

        _cx, _cy, backend_id, _label = page._resolve_target_point(text="Email")
        assert backend_id == 56
        _cx, _cy, backend_id, _label = page._resolve_target_point(role="textbox", text="mail")
        assert backend_id == 56
        with pytest.raises(browser.BrowserError, match="no element matched"):
            page._resolve_target_point(role="button", text="Missing")
        with pytest.raises(browser.BrowserError, match="cannot be combined"):
            page._resolve_target_point(selector="#x", role="button")
        with pytest.raises(browser.BrowserError, match="ambiguous"):
            page._resolve_target_point(text="e")
    finally:
        monkeypatch.undo()


def test_scroll_sends_wheel_and_supports_into_view(tmp_path: Path) -> None:
    wheels: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseWheel":
            wheels.append(dict(params))
            return {}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    page.snap(vision_hints=False)

    res = page.scroll("down", 400, xy=(10.0, 10.0), diff=False)
    assert "scrolled" in res.summary
    assert wheels and wheels[-1]["deltaY"] == 400

    page.scroll("into-view", ref="e1", diff=False)
    assert any(c[0] == "DOM.scrollIntoViewIfNeeded" for c in client.calls)


def test_drag_sends_interpolated_mouse_and_touch_sequences(tmp_path: Path) -> None:
    client: Any = _MockCDP(lambda _method, _params: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.drag(
        xy=(10.0, 20.0),
        to_xy=(50.0, 80.0),
        steps=4,
        duration_ms=0,
        wait_after=0.0,
        diff=False,
    )
    assert "dragged" in res.summary
    mouse = [params for method, params in client.calls if method == "Input.dispatchMouseEvent"]
    assert [event["type"] for event in mouse] == [
        "mouseMoved",
        "mousePressed",
        "mouseMoved",
        "mouseMoved",
        "mouseMoved",
        "mouseMoved",
        "mouseReleased",
    ]
    assert mouse[1]["button"] == "left" and mouse[1]["buttons"] == 1
    assert [(event["x"], event["y"]) for event in mouse[2:6]] == [
        (20.0, 35.0),
        (30.0, 50.0),
        (40.0, 65.0),
        (50.0, 80.0),
    ]
    assert all(event["buttons"] == 1 for event in mouse[2:6])
    assert mouse[-1]["x"] == 50.0 and mouse[-1]["y"] == 80.0
    assert mouse[-1]["buttons"] == 0

    touch_client: Any = _MockCDP(lambda _method, _params: {})
    touch_page = browser.BrowserPage(touch_client, "T2", instance_dir=tmp_path)
    touch_res = touch_page.drag(
        xy=(0.0, 0.0),
        to_xy=(30.0, 60.0),
        touch=True,
        steps=3,
        duration_ms=0,
        wait_after=0.0,
        diff=False,
    )
    assert "(touch)" in touch_res.summary
    touches = [
        params for method, params in touch_client.calls if method == "Input.dispatchTouchEvent"
    ]
    assert [event["type"] for event in touches] == [
        "touchStart",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchEnd",
    ]
    assert touches[0]["touchPoints"][0]["x"] == 0.0
    assert touches[-2]["touchPoints"][0]["x"] == 30.0
    assert touches[-2]["touchPoints"][0]["y"] == 60.0
    assert touches[-1]["touchPoints"] == []

    with pytest.raises(browser.BrowserError, match="requires a destination"):
        page.drag(xy=(1.0, 2.0), diff=False)
    with pytest.raises(browser.BrowserError, match="steps"):
        page.drag(xy=(1.0, 2.0), to_xy=(3.0, 4.0), steps=0, diff=False)
    with pytest.raises(browser.BrowserError, match="invalid mouse button"):
        page.drag(xy=(1.0, 2.0), to_xy=(3.0, 4.0), button="bogus", diff=False)


def test_scroll_touch_swipes_in_opposite_direction(tmp_path: Path) -> None:
    client: Any = _MockCDP(lambda _method, _params: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.scroll("down", 300, xy=(100.0, 120.0), touch=True, diff=False)
    assert "scrolled down 300px (touch)" in res.summary
    touches = [params for method, params in client.calls if method == "Input.dispatchTouchEvent"]
    assert [event["type"] for event in touches] == [
        "touchStart",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchMove",
        "touchEnd",
    ]
    assert touches[0]["touchPoints"][0]["x"] == 100.0
    assert touches[0]["touchPoints"][0]["y"] == 120.0
    assert touches[-2]["touchPoints"][0]["x"] == 100.0
    assert touches[-2]["touchPoints"][0]["y"] == -180.0
    assert touches[-1]["touchPoints"] == []

    client.calls.clear()
    page.scroll("right", 120, xy=(10.0, 20.0), touch=True, diff=False)
    vertical_touches = [
        params for method, params in client.calls if method == "Input.dispatchTouchEvent"
    ]
    assert vertical_touches[-2]["touchPoints"][0]["x"] == -110.0
    assert vertical_touches[-2]["touchPoints"][0]["y"] == 20.0
    with pytest.raises(browser.BrowserError, match="touch"):
        page.scroll("into-view", ref="e1", touch=True, diff=False)


def test_scroll_rejects_unknown_direction(tmp_path: Path) -> None:
    client: Any = _MockCDP(_action_handler())
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="invalid scroll direction"):
        page.scroll("sideways", 100, diff=False)


def test_wait_matches_text_and_timeout(tmp_path: Path) -> None:
    texts = {"body": "Loading"}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "hasText" in expr:
                # The probe appends the requested text as a JSON literal.
                return {"result": {"value": '"Loading"' in expr}}
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
            if "innerText" in expr:
                return {"result": {"value": texts["body"]}}
            return {"result": {"value": []}}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.wait(text="Loading", timeout=0.5)
    assert res.summary
    with pytest.raises(browser.BrowserError, match="timed out"):
        page.wait(text="Never", timeout=0.3)


def test_text_extracts_plain_and_markdown(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "innerText" in expr:
                return {"result": {"value": "Plain body"}}
            if "markdown" in expr.lower() or "convert" in expr.lower():
                return {"result": {"value": "# Title"}}
            return {"result": {"value": "Plain body"}}
        return _action_handler()(method, params)

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    assert "Plain body" in page.text()
    assert page.text(markdown=True) is not None


def test_connect_isolated_rejects_target_and_cleans_up_on_ws_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chrome_cdp import cdp as cdp_mod
    from chrome_cdp import contexts, state

    with pytest.raises(browser.BrowserError, match="--isolated cannot be combined with --target"):
        browser.BrowserPage.connect(9222, target_spec="0", isolated=True)

    disposed: list[str] = []
    monkeypatch.setattr(
        contexts,
        "create_isolated_target",
        lambda *_a, **_k: {
            "id": "T_ISO_FAIL",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T_ISO_FAIL",
            "browserContextId": "CTX_FAIL",
            "isolated": True,
        },
    )
    monkeypatch.setattr(
        contexts,
        "dispose_browser_context",
        lambda _p, cid, bind="127.0.0.1": disposed.append(cid),
    )

    def _ws_fail(_ws: str, timeout: float = 15.0) -> Any:
        raise cdp_mod.CDPError("ws connect failed")

    monkeypatch.setattr(
        cdp_mod.CDPClient, "connect", classmethod(lambda cls, *a, **k: _ws_fail(*a, **k))
    )
    with pytest.raises(cdp_mod.CDPError, match="ws connect failed"):
        browser.BrowserPage.connect(9222, instance_dir=tmp_path, isolated=True)
    assert disposed == ["CTX_FAIL"]
    assert state.get_active_target(tmp_path) is None


def test_connect_ephemeral_preserves_active_target_and_clears_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib

    from chrome_cdp import cdp as cdp_mod
    from chrome_cdp import contexts, snapshot, state

    state.set_active_target(tmp_path, "T_PERSIST")
    exited: list[str] = []

    @contextlib.contextmanager
    def _fake_ephemeral(*_a: Any, **_k: Any) -> Any:
        try:
            yield {
                "id": "T_EPH_RUN",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T_EPH_RUN",
                "browserContextId": "CTX_EPH_RUN",
                "isolated": True,
            }
        finally:
            exited.append("CTX_EPH_RUN")

    client: Any = _MockCDP(_action_handler())
    monkeypatch.setattr(contexts, "ephemeral_target", _fake_ephemeral)
    monkeypatch.setattr(cdp_mod.CDPClient, "connect", classmethod(lambda cls, *a, **k: client))

    with browser.BrowserPage.connect_ephemeral(9222, instance_dir=tmp_path) as page:
        assert page.target_id == "T_EPH_RUN"
        assert page.browser_context_id == "CTX_EPH_RUN"
        snapshot.save_cached_snapshot(
            tmp_path,
            "T_EPH_RUN",
            snapshot.Snapshot(url="https://iso.test", title="Iso", nodes=[]),
        )
        assert (tmp_path / "cache" / "T_EPH_RUN.json").exists()
        assert (tmp_path / "cache" / "T_EPH_RUN.baseline.json").exists()

    assert exited == ["CTX_EPH_RUN"]
    assert state.get_active_target(tmp_path) == "T_PERSIST"
    assert not (tmp_path / "cache" / "T_EPH_RUN.json").exists()
    assert not (tmp_path / "cache" / "T_EPH_RUN.baseline.json").exists()


def test_discard_isolated_restores_previous_active_target_and_disposes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chrome_cdp import cdp as cdp_mod
    from chrome_cdp import contexts, snapshot, state

    state.set_active_target(tmp_path, "T_ORIG")
    disposed: list[str] = []
    monkeypatch.setattr(
        contexts,
        "create_isolated_target",
        lambda *_a, **_k: {
            "id": "T_ISO_NAV",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T_ISO_NAV",
            "browserContextId": "CTX_ISO_NAV",
            "isolated": True,
        },
    )
    monkeypatch.setattr(
        contexts,
        "dispose_browser_context",
        lambda _p, cid, bind="127.0.0.1": disposed.append(cid),
    )
    client: Any = _MockCDP(_action_handler())
    monkeypatch.setattr(cdp_mod.CDPClient, "connect", classmethod(lambda cls, *a, **k: client))

    page = browser.BrowserPage.connect(9222, instance_dir=tmp_path, isolated=True)
    assert state.get_active_target(tmp_path) == "T_ISO_NAV"
    snapshot.save_cached_snapshot(
        tmp_path,
        "T_ISO_NAV",
        snapshot.Snapshot(url="about:blank", title="", nodes=[]),
    )
    assert (tmp_path / "cache" / "T_ISO_NAV.json").exists()

    page.discard_isolated()
    assert disposed == ["CTX_ISO_NAV"]
    assert state.get_active_target(tmp_path) == "T_ORIG"
    assert not (tmp_path / "cache" / "T_ISO_NAV.json").exists()
    # Second call is a no-op.
    page.discard_isolated()
    assert disposed == ["CTX_ISO_NAV"]


def test_oopif_ignores_foreign_tabs_and_contexts_while_stitching_nested_frames(
    tmp_path: Path,
) -> None:
    main_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Host"},
            "childIds": ["2"],
        },
        {"nodeId": "2", "role": {"value": "Iframe"}, "backendDOMNodeId": 79},
    ]
    outer_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Outer"},
            "childIds": ["2", "3"],
        },
        {"nodeId": "2", "role": {"value": "Iframe"}, "backendDOMNodeId": 179},
        {
            "nodeId": "3",
            "role": {"value": "button"},
            "name": {"value": "Outer Btn"},
            "backendDOMNodeId": 180,
        },
    ]
    inner_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Inner"},
            "childIds": ["2", "3"],
        },
        {
            "nodeId": "2",
            "role": {"value": "button"},
            "name": {"value": "Inner Btn"},
            "backendDOMNodeId": 280,
        },
        {"nodeId": "3", "role": {"value": "StaticText"}, "name": {"value": "Nested"}},
    ]
    foreign_nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Foreign"},
            "childIds": ["2", "3"],
        },
        {
            "nodeId": "2",
            "role": {"value": "button"},
            "name": {"value": "Secret Other Tab"},
            "backendDOMNodeId": 999,
        },
        {"nodeId": "3", "role": {"value": "StaticText"}, "name": {"value": "Leak"}},
    ]

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        sid = client.last_session_id
        if method == "Page.getFrameTree":
            if sid == "S_OUTER":
                return {"frameTree": {"frame": {"id": "F_OUTER"}}}
            if sid == "S_INNER":
                return {"frameTree": {"frame": {"id": "F_INNER"}}}
            if sid == "S_OTHER_TAB":
                return {"frameTree": {"frame": {"id": "F_OTHER_TAB"}}}
            return {"frameTree": {"frame": {"id": "F_MAIN"}}}
        if method == "Target.getTargets":
            return {
                "targetInfos": [
                    {"targetId": "T_MAIN", "type": "page", "browserContextId": "CTX_A"},
                    # Reverse order (inner before outer) plus foreign-tab/context targets.
                    {"targetId": "T_INNER", "type": "iframe", "browserContextId": "CTX_A"},
                    {"targetId": "T_OTHER_TAB", "type": "iframe", "browserContextId": "CTX_A"},
                    {"targetId": "T_ISOLATED_CTX", "type": "iframe", "browserContextId": "CTX_B"},
                    {"targetId": "T_OUTER", "type": "iframe", "browserContextId": "CTX_A"},
                ]
            }
        if method == "Target.attachToTarget":
            tid = params["targetId"]
            assert tid != "T_ISOLATED_CTX"
            return {
                "sessionId": {
                    "T_INNER": "S_INNER",
                    "T_OUTER": "S_OUTER",
                    "T_OTHER_TAB": "S_OTHER_TAB",
                }[tid]
            }
        if method == "Target.detachFromTarget":
            return {}
        if method == "DOM.getFrameOwner":
            fid = params.get("frameId")
            if fid == "F_OUTER" and sid is None:
                return {"backendNodeId": 79}
            if fid == "F_INNER" and sid == "S_OUTER":
                return {"backendNodeId": 179}
            raise cdp.CDPCommandError(method, -32000, "No frame with given id found")
        if method == "Accessibility.getFullAXTree":
            if sid == "S_OUTER":
                return {"nodes": outer_nodes}
            if sid == "S_INNER":
                return {"nodes": inner_nodes}
            if sid == "S_OTHER_TAB":
                return {"nodes": foreign_nodes}
            return {"nodes": main_nodes}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T_MAIN", instance_dir=tmp_path, browser_context_id="CTX_A")
    nodes = page._collect_full_ax_tree()

    names = [n.get("name", {}).get("value") for n in nodes]
    assert "Outer Btn" in names
    assert "Inner Btn" in names
    assert "Secret Other Tab" not in names
    assert not any(
        method == "Accessibility.getFullAXTree" and sid == "S_OTHER_TAB"
        for method, _, sid in client.sessions
    )
    detached = {p["sessionId"] for m, p in client.calls if m == "Target.detachFromTarget"}
    assert {"S_INNER", "S_OUTER", "S_OTHER_TAB"} <= detached


def test_shot_supports_shadow_pierce_selector_and_fill_stops_on_focus_dialog(
    tmp_path: Path,
) -> None:
    seen_evals: list[str] = []
    inserted: list[str] = []
    handled: list[dict[str, Any]] = []

    def shot_handler(method: str, params: dict[str, Any]) -> Any:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            seen_evals.append(expr)
            if "getBoundingClientRect" in expr:
                return {
                    "result": {"value": {"x": 5, "y": 6, "width": 50, "height": 20, "scale": 1}}
                }
            return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        if method == "Page.captureScreenshot":
            assert params["clip"] == {"x": 5, "y": 6, "width": 50, "height": 20, "scale": 1}
            return {"data": base64.b64encode(b"\x89PNG").decode("ascii")}
        return {}

    shot_client: Any = _MockCDP(shot_handler)
    shot_page = browser.BrowserPage(shot_client, "T1", instance_dir=tmp_path)
    shot_res = shot_page.shot(selector="#host >>> #card")
    assert shot_res.data == b"\x89PNG"
    assert any(
        "shadowRoot" in expr and '"#host"' in expr and '"#card"' in expr for expr in seen_evals
    )

    def dialog_on_fill_handler(method: str, params: dict[str, Any]) -> Any:
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mousePressed":
            return None, {
                "method": "Page.javascriptDialogOpening",
                "params": {"type": "alert", "message": "Focus blocked"},
            }
        if method == "Page.handleJavaScriptDialog":
            handled.append(params)
            return {}
        if method == "Input.insertText":
            inserted.append(str(params.get("text", "")))
            return {}
        return {}

    fill_client: Any = _MockCDP(dialog_on_fill_handler)
    fill_page = browser.BrowserPage(fill_client, "T2", instance_dir=tmp_path)
    fill_res = fill_page.fill(
        "should-not-type",
        xy=(10.0, 20.0),
        diff=False,
        wait_after=0.0,
        on_dialog="accept",
    )
    assert inserted == []
    assert handled == [{"accept": True}]
    assert "[accepted]" in fill_res.format_text()


def test_hit_test_validation_pointer_ids_selector_query_and_shot_options(
    tmp_path: Path,
) -> None:
    released: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-hit"}}
        if method == "Runtime.releaseObject":
            released.append(str(params.get("objectId")))
            return {}
        if method == "Runtime.callFunctionOn":
            if "validateHitTarget" in str(params.get("functionDeclaration", "")):
                return {
                    "result": {
                        "value": {
                            "ok": False,
                            "kind": "occluded",
                            "occluder": "div#modal",
                        }
                    }
                }
            return {"result": {"value": None}}
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
            return {"result": {"objectId": "obj-sel"}}
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": 88}}
        if method == "DOMSnapshot.captureSnapshot":
            return {
                "strings": ["default", "pointer"],
                "documents": [
                    {
                        "nodes": {"backendNodeId": [10, 20]},
                        "layout": {"nodeIndex": [0, 1], "styles": [[0], [1]]},
                    }
                ],
            }
        if method == "Page.getLayoutMetrics":
            return {"cssContentSize": {"width": 1200, "height": 2400}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"\x89PNGfull").decode("ascii")}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    assert page._query_backend_node_id("#host >>> .btn") == 88
    assert page._collect_pointer_backend_ids() == {20}

    with pytest.raises(browser.BrowserError, match="occluded by div#modal"):
        page._validate_hit_target(88)
    assert released.count("obj-hit") == 1 and released.count("obj-sel") == 1

    with pytest.raises(browser.BrowserError, match="empty selector"):
        page._query_backend_node_id(" >>> ")

    with pytest.raises(browser.BrowserError, match="unsupported screenshot format"):
        page.shot(fmt="bmp")

    out_webp = tmp_path / "out.webp"
    sres = page.shot(out_webp, full_page=True, fmt="webp", quality=85)
    assert out_webp.read_bytes() == b"\x89PNGfull"
    assert sres.mime_type == "image/webp"
    shot_params = next(p for m, p in client.calls if m == "Page.captureScreenshot")
    assert shot_params["quality"] == 85
    assert shot_params["clip"]["height"] == 2400.0


def test_upload_sets_files_via_selector_and_cached_ref_without_visibility(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "avatar.png"
    sample.write_bytes(b"\x89PNG")
    sample2 = tmp_path / "extra.txt"
    sample2.write_text("hi", encoding="utf-8")

    set_calls: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://up.test/", "title": "Upload"}}}
            return {"result": {"objectId": "obj-file-input"}}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-file-input"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": True}}
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": 77}}
        if method == "DOM.setFileInputFiles":
            set_calls.append(dict(params))
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.upload([sample], selector="#hidden-file", diff=False, wait_after=0.0)
    assert res.summary == "uploaded avatar.png to selector '#hidden-file'"
    assert set_calls[-1] == {"files": [str(sample.resolve())], "backendNodeId": 77}

    # Hidden ref with backend_node_id works without needing bbox or hit-test.
    cached = snapshot.Snapshot(
        url="https://up.test/",
        title="Upload",
        nodes=[
            snapshot.SnapshotNode(
                ref="e4",
                role="button",
                name="Choose File",
                backend_node_id=91,
                bbox=None,
            )
        ],
    )
    snapshot.save_cached_snapshot(tmp_path, "T1", cached)
    res2 = page.upload([sample, sample2], ref="e4", diff=False, wait_after=0.0)
    assert res2.summary == 'uploaded 2 files to [e4] button "Choose File"'
    assert set_calls[-1] == {
        "files": [str(sample.resolve()), str(sample2.resolve())],
        "backendNodeId": 91,
    }

    with pytest.raises(browser.BrowserError, match="at least one file"):
        page.upload([], selector="#hidden-file")
    with pytest.raises(browser.BrowserError, match="upload file not found"):
        page.upload([tmp_path / "missing.png"], selector="#hidden-file")
    with pytest.raises(browser.BrowserError, match="not a regular file"):
        page.upload([tmp_path], selector="#hidden-file")
    with pytest.raises(browser.BrowserError, match="requires a ref"):
        page.upload([sample])


def test_click_with_upload_intercepts_file_chooser_and_cleans_up(tmp_path: Path) -> None:
    sample = tmp_path / "doc.pdf"
    sample.write_bytes(b"%PDF")
    sample2 = tmp_path / "doc2.pdf"
    sample2.write_bytes(b"%PDF2")

    holder: dict[str, Any] = {}
    intercept_states: list[bool] = []
    set_calls: list[dict[str, Any]] = []
    chooser_mode = {"mode": "selectSingle", "emit": True}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.setInterceptFileChooserDialog":
            intercept_states.append(bool(params.get("enabled")))
            return {}
        if method == "DOM.setFileInputFiles":
            set_calls.append(dict(params))
            return {}
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
            if chooser_mode["emit"]:
                client = holder["client"]
                for cb in list(client._listeners.get("Page.fileChooserOpened", [])):
                    cb(
                        {
                            "method": "Page.fileChooserOpened",
                            "params": {
                                "frameId": "F1",
                                "mode": chooser_mode["mode"],
                                "backendNodeId": 55,
                            },
                        }
                    )
            return {}
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.click(
        xy=(10.0, 20.0),
        upload_files=[sample],
        diff=False,
        wait_after=0.0,
    )
    assert res.summary == "clicked (10,20) (uploaded doc.pdf)"
    assert set_calls == [{"files": [str(sample.resolve())], "backendNodeId": 55}]
    assert intercept_states == [True, False]
    assert not client._listeners.get("Page.fileChooserOpened")

    # Single-file chooser rejects multiple files and still disables interception.
    with pytest.raises(browser.BrowserError, match="only accepts a single file"):
        page.click(xy=(10.0, 20.0), upload_files=[sample, sample2], diff=False, wait_after=0.0)
    assert intercept_states[-2:] == [True, False]

    # Click that does not open a chooser fails cleanly and disables interception.
    chooser_mode["emit"] = False
    with pytest.raises(browser.BrowserError, match="did not open a file chooser"):
        page.click(
            xy=(10.0, 20.0),
            upload_files=[sample],
            upload_timeout=0.05,
            diff=False,
            wait_after=0.0,
        )
    assert intercept_states[-2:] == [True, False]


def test_net_logs_captures_inline_and_disk_bodies(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _emit(method: str, params: dict[str, Any]) -> None:
        client = holder["client"]
        for callback in list(client._listeners.get(method, [])):
            callback({"method": method, "params": params})

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Network.enable":
            _emit(
                "Network.requestWillBeSent",
                {
                    "requestId": "live-1",
                    "type": "Fetch",
                    "request": {"method": "GET", "url": "https://x.test/api/live"},
                },
            )
            _emit(
                "Network.responseReceived",
                {
                    "requestId": "live-1",
                    "type": "Fetch",
                    "response": {
                        "status": 200,
                        "url": "https://x.test/api/live",
                        "mimeType": "application/json",
                    },
                },
            )
            _emit("Network.loadingFinished", {"requestId": "live-1"})
        elif method == "Network.getResponseBody":
            assert params["requestId"] == "live-1"
            return {"body": '{"live":true}', "base64Encoded": False}
        elif method == "Runtime.evaluate":
            return {
                "result": {
                    "value": {
                        "href": "https://x.test/page",
                        "resources": [],
                        "requests": [
                            {
                                "method": "GET",
                                "url": "/api/hook",
                                "status": 200,
                                "failed": False,
                                "type": "fetch",
                                "content_type": "text/plain",
                                "body": "hook-body-full-text",
                                "body_length": 19,
                                "body_truncated": False,
                            }
                        ],
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    out_dir = tmp_path / "bodies"
    entries = page.net_logs(
        wait_ms=0,
        include_bodies=True,
        body_out_dir=out_dir,
        max_body_chars=6,
    )
    by_url = {entry["url"]: entry for entry in entries}
    live = by_url["https://x.test/api/live"]
    assert live["body"] == '{"live'
    assert live["body_truncated"] is True
    assert live["content_type"] == "application/json"
    live_path = Path(live["body_path"])
    assert live_path.read_text(encoding="utf-8") == '{"live":true}'

    hook = by_url["https://x.test/api/hook"]
    assert hook["body"] == "hook-b"
    assert hook["body_truncated"] is True
    assert hook["body_chars"] == 19
    assert Path(hook["body_path"]).read_text(encoding="utf-8") == "hook-body-full-text"


def test_net_retries_keep_separate_statuses_and_bodies(tmp_path: Path) -> None:
    url = "https://app.test/releases"
    statuses = [201, 409, 422, 200, 200, 200]
    requests = [
        {
            "url": url,
            "type": "fetch",
            "method": "POST" if i < 3 else "GET",
            "status": status,
            "start": 1000 + i // 2,
            "order": i,
            "duration": 20 - i,
            "body": f"body-{i}",
        }
        for i, status in enumerate(statuses)
    ]

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Network.enable":
            events: list[tuple[str, dict[str, Any]]] = [
                ("requestWillBeSent", {"request": requests[-1], "wallTime": 1.0021}),
                ("responseReceived", {"response": requests[-1]}),
                ("loadingFinished", {}),
            ]
            for event, fields in events:
                for callback in client._listeners[f"Network.{event}"]:
                    callback({"params": {"requestId": "last", "type": "Fetch", **fields}})
        if method == "Runtime.evaluate":
            timings = [
                dict(name=url, type="fetch", status=r["status"], start=r["start"]) for r in requests
            ]
            # The last two GETs share a clock tick and finish before the first GET.
            hooks = requests[:3] + requests[4:] + [requests[3]]
            return {"result": {"value": {"resources": timings, "requests": hooks}}}
        if method == "Network.getResponseBody":
            return {"body": "last-live"}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    rows = page.net_logs(wait_ms=0, include_bodies=True, body_out_dir=tmp_path)
    assert [r["status"] for r in rows] == statuses
    assert [r["method"] for r in rows] == ["POST"] * 3 + ["GET"] * 3
    assert [r["duration_ms"] for r in rows] == [20, 19, 18, 17, 16, 15]
    assert [r["body"] for r in rows] == [
        "body-0",
        "body-1",
        "body-2",
        "body-3",
        "body-4",
        "last-live",
    ]
    assert all(Path(r["body_path"]).read_text(encoding="utf-8") == r["body"] for r in rows)
    failed = page.net_logs(wait_ms=0, failed_only=True, include_bodies=True)
    assert [(r["status"], r["body"]) for r in failed] == [(409, "body-1"), (422, "body-2")]


def test_net_logs_filters_by_type_aliases_and_url_regex(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            return {
                "result": {
                    "value": {
                        "href": "https://app.test/",
                        "resources": [
                            {
                                "name": "https://app.test/app.js",
                                "type": "script",
                                "duration": 10.0,
                            },
                            {
                                "name": "https://app.test/logo.png",
                                "type": "img",
                                "duration": 5.0,
                            },
                            {
                                "name": "https://app.test/api/legacy",
                                "type": "xmlhttprequest",
                                "duration": 22.0,
                            },
                        ],
                        "requests": [
                            {
                                "method": "POST",
                                "url": "/api/upload",
                                "status": 201,
                                "duration": 30.0,
                                "failed": False,
                                "type": "fetch",
                            },
                            {
                                "method": "PUT",
                                "url": "/api/upload/1",
                                "status": 500,
                                "duration": 40.0,
                                "failed": True,
                                "type": "xhr",
                            },
                        ],
                    }
                }
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    api_only = page.net_logs(wait_ms=0, types="fetch,xhr")
    assert [entry["url"] for entry in api_only] == [
        "https://app.test/api/legacy",
        "https://app.test/api/upload",
        "https://app.test/api/upload/1",
    ]

    imgs = page.net_logs(wait_ms=0, types=["image"])
    assert [entry["url"] for entry in imgs] == ["https://app.test/logo.png"]

    matched = page.net_logs(wait_ms=0, types="fetch,xhr", match=r"/api/upload/\d+$")
    assert [entry["url"] for entry in matched] == ["https://app.test/api/upload/1"]

    with pytest.raises(browser.BrowserError, match="invalid --match regex"):
        page.net_logs(wait_ms=0, match="[unclosed")


def test_expect_checks_text_selector_url_title_js_and_reports_failures(
    tmp_path: Path,
) -> None:
    page_state: dict[str, Any] = {
        "text": True,
        "items": [
            {"visible": True, "value": "ok"},
            {"visible": False, "value": "other"},
        ],
        "js": True,
        "url": "https://app.test/result",
        "title": "Demo Results",
    }

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "Runtime.evaluate":
            return {}
        expr = str(params.get("expression", ""))
        if "hasText" in expr:
            return {"result": {"value": page_state["text"]}}
        if "els.map" in expr:
            return {"result": {"value": page_state["items"]}}
        if "location.href" in expr and "document.title" in expr:
            return {"result": {"value": {"url": page_state["url"], "title": page_state["title"]}}}
        if "Boolean(" in expr:
            return {"result": {"value": page_state["js"]}}
        return {"result": {"value": None}}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    summary = page.expect(
        text="Results",
        selector="#result",
        count=2,
        visible=True,
        value="ok",
        url=r"/result$",
        title="Demo",
        js="document.readyState === 'complete'",
    )
    assert summary.startswith("expect ok:")

    page_state["text"] = False
    with pytest.raises(browser.BrowserError, match="expect failed: text"):
        page.expect(text="Missing")
    with pytest.raises(browser.BrowserError, match="matched 2 element"):
        page.expect(selector="#result", count=1)
    with pytest.raises(browser.BrowserError, match="requires selector"):
        page.expect(count=1)
    page_state["items"] = []
    with pytest.raises(browser.BrowserError, match="matched no elements"):
        page.expect(selector="#missing")
    with pytest.raises(browser.BrowserError, match="title"):
        page.expect(title="Nope")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            page,
            "console_logs",
            lambda wait_ms=0: [{"level": "error", "text": "boom"}],
        )
        with pytest.raises(browser.BrowserError, match="console error"):
            page.expect(console_errors=False)
        monkeypatch.setattr(
            page,
            "net_logs",
            lambda *a, **k: [{"url": "https://x.test/fail", "failed": True}],
        )
        with pytest.raises(browser.BrowserError, match="failed network request"):
            page.expect(net_failed=False)
    finally:
        monkeypatch.undo()


def test_expect_polls_until_timeout(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate" and "hasText" in str(params.get("expression", "")):
            calls["n"] += 1
            return {"result": {"value": calls["n"] >= 2}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    assert page.expect(text="eventually", timeout=1.0).startswith("expect ok:")
    assert calls["n"] == 2


def test_wait_stable_dom(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate" and "querySelectorAll('*')" in str(
            params.get("expression", "")
        ):
            return {"result": {"value": "5:20:40:800:600"}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.wait(stable=True, stable_ms=50, timeout=1.0)
    assert "dom stable for 50ms" in res.summary


def test_scroll_until_end_and_load_more(tmp_path: Path) -> None:
    wheel_calls: list[dict[str, Any]] = []

    def scroll_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "elementFromPoint" in expr:
                return {"result": {"value": "0:0:200:100"}}
            return {"result": {"value": {"w": 400, "h": 300}}}
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseWheel":
            wheel_calls.append(params)
        return {}

    scroll_client: Any = _MockCDP(scroll_handler)
    scroll_page = browser.BrowserPage(scroll_client, "T1", instance_dir=tmp_path)
    res = scroll_page.scroll(
        "down",
        100,
        until_end=True,
        max_steps=5,
        diff=False,
    )
    assert "scrolled to end after 2 step(s)" in res.summary
    assert len(wheel_calls) == 2

    state = {"clicked": False}

    def load_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Accessibility.getFullAXTree":
            if state["clicked"]:
                return {"nodes": []}
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "Feed"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "button"},
                        "name": {"value": "Load more"},
                        "backendDOMNodeId": 77,
                    },
                ]
            }
        if method == "DOM.getContentQuads":
            return {"quads": [[0, 0, 20, 0, 20, 10, 0, 10]]}
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
            state["clicked"] = True
        return {}

    load_client: Any = _MockCDP(load_handler)
    load_page = browser.BrowserPage(load_client, "T2", instance_dir=tmp_path)
    load_res = load_page.scroll(
        "down",
        100,
        load_more="Load more",
        max_steps=3,
        diff=False,
    )
    assert "clicked load-more 'Load more' 1 time(s)" in load_res.summary


def test_wait_network_idle_and_scroll_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser, "_NETWORK_IDLE_WINDOW", 0.05)
    inflight_count = {"n": 2}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "__chrome_cdp_inflight" in expr:
                val = inflight_count["n"]
                inflight_count["n"] = max(0, val - 1)
                return {"result": {"value": val}}
            if "Social preview" in expr:
                return {"result": {"value": {"ok": True, "tag": "h2", "text": "Social preview"}}}
            if "Missing text" in expr:
                return {"result": {"value": {"ok": False, "reason": "not-found"}}}
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    wres = page.wait(network_idle=True, timeout=2.0)
    assert wres.summary == "network idle"
    assert not client._listeners.get("*")

    with pytest.raises(browser.BrowserError, match="--gone cannot be used"):
        page.wait(network_idle=True, gone=True, timeout=0.5)

    sres = page.scroll(direction="into-view", text="Social preview", diff=False)
    assert sres.summary == "scrolled text 'Social preview' into view"

    with pytest.raises(browser.BrowserError, match="no visible element found"):
        page.scroll(direction="into-view", text="Missing text", diff=False)
    with pytest.raises(browser.BrowserError, match="only supported with direction 'into-view'"):
        page.scroll(direction="down", text="Social preview", diff=False)
    with pytest.raises(browser.BrowserError, match="cannot be combined"):
        page.scroll(direction="into-view", ref="e1", text="Social preview", diff=False)


def test_open_forwards_selector_and_max_depth_to_snap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate" and "location.href" in str(params.get("expression", "")):
            return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    snap_calls: list[dict[str, Any]] = []

    def fake_snap(**kwargs: Any) -> tuple[snapshot.Snapshot, str]:
        snap_calls.append(kwargs)
        return snapshot.Snapshot(
            url="https://x.test/",
            title="X",
            nodes=[snapshot.SnapshotNode(ref="e1", role="button", name="Go")],
        ), '@ https://x.test/\n[e1] button "Go"'

    monkeypatch.setattr(page, "snap", fake_snap)
    ores = page.open(
        "https://x.test/",
        wait="none",
        snap_after=True,
        selector="#main",
        max_depth=3,
    )
    assert "opened https://x.test/" in ores.summary
    assert "opened https://x.test/" in ores.summary
    assert snap_calls[-1]["selector"] == "#main"
    assert snap_calls[-1]["max_depth"] == 3


def test_unhandled_and_preexisting_dialogs_auto_dismiss_without_wedging_tab(
    tmp_path: Path,
) -> None:
    dialog_replies: list[dict[str, Any]] = []
    holder: dict[str, Any] = {}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
            for cb in list(holder["client"]._listeners.get("Page.javascriptDialogOpening", [])):
                cb(
                    {
                        "method": "Page.javascriptDialogOpening",
                        "params": {"type": "alert", "message": "I am a JS Alert"},
                    }
                )
            return {}
        if method == "Page.handleJavaScriptDialog":
            dialog_replies.append(dict(params))
            return {}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": "https://x.test/", "title": "X"}}}
        if method == "Accessibility.getFullAXTree":
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "name": {"value": "X"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "button"},
                        "name": {"value": "Trigger"},
                        "backendDOMNodeId": 10,
                    },
                ]
            }
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    res = page.click(xy=(10.0, 20.0), diff=False, wait_after=0.0)
    assert dialog_replies == [{"accept": False}]
    assert res.dialog is not None
    assert res.dialog.get("_auto_dismissed") is True
    assert "_handled" not in res.dialog
    assert "[auto-dismissed]" in res.format_text()

    # Delayed dialog already open when snap() runs is also cleared before AX tree fetch.
    for cb in list(client._listeners.get("Page.javascriptDialogOpening", [])):
        cb(
            {
                "method": "Page.javascriptDialogOpening",
                "params": {"type": "alert", "message": "Delayed alert"},
            }
        )
    _, snap_text = page.snap(vision_hints=False)
    assert dialog_replies == [{"accept": False}, {"accept": False}]
    assert "Trigger" in snap_text


def test_click_only_waits_for_delayed_dialogs_after_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: Any = _MockCDP(lambda *_args: {})
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    polls: list[bool] = []

    def poll_events(timeout: float, *, ready_only: bool = False) -> list[dict[str, Any]]:
        polls.append(ready_only)
        if not ready_only:
            assert timeout == 0.12
            page._on_dialog({"params": {"message": "Delayed"}})
        return []

    monkeypatch.setattr(client, "poll_events", poll_events)
    result = page.click(xy=(5, 5), diff=False, wait_after=0.12)
    assert polls == [True, False]
    assert result.dialog == {"message": "Delayed", "_auto_dismissed": True}


def test_dialog_precheck_consumes_only_the_handled_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, peer = socket.socketpair()
    with cdp.WebSocket(local) as ws, peer:
        root = cdp.CDPClient(ws)
        client = cdp.CDPClient(ws, parent=root, default_session_id="s1")
        page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
        method = "Page.javascriptDialogOpening"
        opening = {"method": method, "sessionId": "s1", "params": {"message": "Again"}}
        other = {**opening, "sessionId": "s2"}
        calls: list[str] = []

        def emit(message: dict[str, Any]) -> None:
            peer.sendall(cdp.encode_frame(cdp.OP_TEXT, json.dumps(message).encode(), masked=False))

        def reply(text: str, *, timeout: float) -> None:
            command = json.loads(text)
            calls.append(command["method"])
            if command["method"] == "Page.handleJavaScriptDialog" and command["params"]["accept"]:
                # The same prompt can reopen before the first reply arrives.
                emit(opening)
            emit({"id": command["id"], "result": {}})

        monkeypatch.setattr(ws, "send_text", reply)
        page.enable("Page")
        emit(other)
        emit(opening)
        first = page._clear_preexisting_dialog(on_dialog="accept")
        assert first is not None and first["_handled"] == "accepted"
        second = page._clear_preexisting_dialog()
        assert second is not None and second["_auto_dismissed"]
        assert page._dispatch_key_chord("Enter") is None
        assert calls == [
            "Page.enable",
            "Page.handleJavaScriptDialog",
            "Page.handleJavaScriptDialog",
            "Input.dispatchKeyEvent",
            "Input.dispatchKeyEvent",
        ]
        assert root.drain_events() == [other]


def test_click_saves_download_and_reports_path(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    target = tmp_path / "report.txt"

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
            for cb in list(holder["client"]._listeners.get("Page.downloadWillBegin", [])):
                cb(
                    {
                        "method": "Page.downloadWillBegin",
                        "params": {
                            "guid": "G1",
                            "suggestedFilename": "report.txt",
                            "url": "https://x.test/r",
                        },
                    }
                )
            for cb in list(holder["client"]._listeners.get("Browser.downloadProgress", [])):
                cb(
                    {
                        "method": "Browser.downloadProgress",
                        "params": {
                            "guid": "G1",
                            "state": "completed",
                            "receivedBytes": 5,
                            "totalBytes": 5,
                            "filePath": str(target),
                        },
                    }
                )
            return {}
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    res = page.download(xy=(10.0, 20.0), out_dir=tmp_path / "dl", timeout=1.0)
    assert any(f"! downloaded report.txt -> {target}" in n for n in res.notices)
    assert res.data["downloads"][0]["path"] == str(target)
    assert any(
        method == "Browser.setDownloadBehavior" and params["downloadPath"] == str(tmp_path / "dl")
        for method, params in client.calls
    )

    # A click without any download event still fails the explicit download action.
    empty_client: Any = _MockCDP(lambda _m, _p: {})
    page2 = browser.BrowserPage(empty_client, "T2", instance_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="no completed download"):
        page2.download(xy=(1.0, 1.0), timeout=0.1)


def test_snap_selector_queries_only_the_subtree_and_preserves_refs(tmp_path: Path) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            if params["expression"] == "window.length === 0":
                return {"result": {"value": True}}
            return {"result": {"objectId": "object"}}
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": 42}}
        if method == "Accessibility.queryAXTree":
            assert params == {"backendNodeId": 42}
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "backendDOMNodeId": 42,
                        "role": {"value": "generic"},
                        "name": {"value": "Actions"},
                        "childIds": ["2"],
                    },
                    {
                        "nodeId": "2",
                        "ignored": True,
                        "ignoredReasons": [{"name": "ariaHiddenSubtree"}],
                        "role": {"value": "button"},
                        "name": {"value": "Hidden"},
                    },
                ]
            }
        if method == "DOMSnapshot.captureSnapshot":
            return {
                "strings": ["pointer"],
                "documents": [
                    {
                        "nodes": {"backendNodeId": [42]},
                        "layout": {"nodeIndex": [0], "styles": [[0]]},
                    }
                ],
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    baseline = snapshot.Snapshot(
        url="",
        title="",
        nodes=[snapshot.SnapshotNode("e7", "clickable", "Old name", backend_node_id=42)],
    )
    snapshot.save_cached_snapshot(tmp_path, "T1", baseline)
    scoped, text = page.snap(selector="#host >>> .actions", vision_hints=False)
    assert "Actions" in text and "Hidden" not in text
    assert scoped.ref_map()["e7"].name == "Actions"
    assert snapshot.load_cached_snapshot(tmp_path, "T1") == scoped
    assert snapshot.load_baseline_snapshot(tmp_path, "T1") == baseline
    assert not any(method == "Accessibility.getFullAXTree" for method, _ in client.calls)


@pytest.mark.parametrize(
    "nodes",
    [
        None,
        [],
        [{"nodeId": "1", "backendDOMNodeId": 99}],
        [{"nodeId": "1", "backendDOMNodeId": 42, "childIds": ["missing"]}],
        [{"nodeId": "1", "backendDOMNodeId": 42}, {"nodeId": "outside"}],
    ],
    ids=["unsupported", "empty", "wrong-root", "truncated", "disconnected"],
)
def test_snap_selector_falls_back_to_full_tree(nodes: list[dict[str, Any]] | None) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            if params["expression"] == "window.length === 0":
                return {"result": {"value": True}}
            return {"result": {"objectId": "object"}}
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": 42}}
        if method == "Accessibility.queryAXTree":
            if nodes is None:
                raise cdp.CDPCommandError(method, -32601, "Method not found")
            return {"nodes": nodes}
        if method == "Accessibility.getFullAXTree":
            button = {
                "nodeId": "1",
                "backendDOMNodeId": 42,
                "role": {"value": "button"},
                "name": {"value": "Save"},
            }
            return {"nodes": [button]}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1")
    _, text = page.snap(selector="#save", vision_hints=False)
    assert "Save" in text
    assert ("Accessibility.queryAXTree", {"backendNodeId": 42}) in client.calls
    assert not any(method == "DOMSnapshot.captureSnapshot" for method, _ in client.calls)


def test_snap_selector_extracts_subtree_and_stitches_small_same_origin_iframe(
    tmp_path: Path,
) -> None:
    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://wiki.test/", "title": "Wiki"}}}
            if expr == "window.length === 0":
                return {"result": {"value": False}}
            if "querySelectorAll('iframe, frame')" in expr:
                return {"result": {"value": "LEFT\n\nRIGHT"}}
            return {"result": {"objectId": "obj-container"}}
        if method == "DOM.describeNode":
            if params.get("objectId") == "obj-container":
                return {"node": {"backendNodeId": 100}}
            return {
                "node": {
                    "backendNodeId": 100,
                    "children": [{"backendNodeId": 101}, {"backendNodeId": 102}],
                }
            }
        if method == "Page.getFrameTree":
            return {
                "frameTree": {
                    "frame": {"id": "MAIN"},
                    "childFrames": [{"frame": {"id": "CHILD_FRAME"}}],
                }
            }
        if method == "DOM.getFrameOwner":
            return {"backendNodeId": 50}
        if method == "Accessibility.getFullAXTree":
            if params.get("frameId") == "CHILD_FRAME":
                return {
                    "nodes": [
                        {
                            "nodeId": "c1",
                            "role": {"value": "RootWebArea"},
                            "childIds": ["c2"],
                        },
                        {
                            "nodeId": "c2",
                            "role": {"value": "heading"},
                            "name": {"value": "This is a sample page"},
                            "parentId": "c1",
                        },
                    ]
                }
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"value": "RootWebArea"},
                        "childIds": ["2", "3", "4"],
                    },
                    {
                        "nodeId": "2",
                        "role": {"value": "heading"},
                        "name": {"value": "Outside Heading"},
                        "backendDOMNodeId": 10,
                    },
                    {
                        "nodeId": "3",
                        "role": {"value": "heading"},
                        "name": {"value": "Inside Article"},
                        "backendDOMNodeId": 101,
                    },
                    {
                        "nodeId": "4",
                        "role": {"value": "button"},
                        "name": {"value": "Edit Section"},
                        "backendDOMNodeId": 102,
                    },
                    {
                        "nodeId": "5",
                        "role": {"value": "Iframe"},
                        "backendDOMNodeId": 50,
                    },
                ]
            }
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    _, scoped_text = page.snap(selector="#mw-content-text", vision_hints=False)
    assert not any(method == "Accessibility.queryAXTree" for method, _ in client.calls)
    assert "Inside Article" in scoped_text
    assert "Edit Section" in scoped_text
    assert "Outside Heading" not in scoped_text

    _, full_text = page.snap(vision_hints=False)
    assert "This is a sample page" in full_text
    assert page.text() == "LEFT\n\nRIGHT"


def test_open_without_snap_clears_stale_cache_and_stale_node_error_is_actionable(
    tmp_path: Path,
) -> None:
    scroll_calls: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": "https://two.test/", "title": "Two"}}}
        if method == "DOM.resolveNode":
            raise cdp.CDPCommandError("DOM.resolveNode", -32000, "No node with given id found")
        if method == "Runtime.callFunctionOn":
            scroll_calls.append(str(params.get("functionDeclaration", "")))
            return {"result": {"value": None}}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    snapshot.save_cached_snapshot(
        tmp_path,
        "T1",
        snapshot.Snapshot(
            url="https://one.test/",
            title="One",
            nodes=[snapshot.SnapshotNode(ref="e1", role="button", name="Old", backend_node_id=999)],
        ),
    )

    page.open("https://two.test/", wait="none", snap_after=False)
    assert snapshot.load_cached_snapshot(tmp_path, "T1") is None

    # Simulate stale cached ref whose backendNodeId no longer exists in DOM.
    snapshot.save_cached_snapshot(
        tmp_path,
        "T1",
        snapshot.Snapshot(
            url="https://two.test/",
            title="Two",
            nodes=[
                snapshot.SnapshotNode(ref="e1", role="button", name="Gone", backend_node_id=999)
            ],
        ),
    )
    with pytest.raises(browser.BrowserError, match=r"ref 'e1' is stale.*chrome-cdp snap"):
        page.click(ref="e1")


def test_scroll_into_view_centers_element_in_viewport(tmp_path: Path) -> None:
    fn_decls: list[str] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-scroll"}}
        if method == "Runtime.callFunctionOn":
            fn_decls.append(str(params.get("functionDeclaration", "")))
            return {"result": {"value": None}}
        if method == "DOM.getContentQuads":
            return {"quads": [[10, 20, 50, 20, 50, 40, 10, 40]]}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)
    snapshot.save_cached_snapshot(
        tmp_path,
        "T1",
        snapshot.Snapshot(
            url="https://x.test/",
            title="X",
            nodes=[
                snapshot.SnapshotNode(ref="e1", role="textbox", name="Date", backend_node_id=42)
            ],
        ),
    )
    res = page.scroll(direction="into-view", ref="e1", diff=False)
    assert "scrolled" in res.summary
    assert any("block:'center'" in decl for decl in fn_decls)


def test_open_surfaces_http_4xx_5xx_notice_and_net_logs_captures_nav_and_img_failures(
    tmp_path: Path,
) -> None:
    holder: dict[str, Any] = {}

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.navigate":
            for cb in list(holder["client"]._listeners.get("Network.responseReceived", [])):
                cb(
                    {
                        "method": "Network.responseReceived",
                        "params": {
                            "type": "Document",
                            "response": {"status": 404, "url": "https://x.test/missing"},
                        },
                    }
                )
            return {"loaderId": "L1"}
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            if "getEntriesByType('navigation')" in expr:
                return {
                    "result": {
                        "value": {
                            "href": "https://x.test/missing",
                            "navigations": [
                                {
                                    "name": "https://x.test/missing",
                                    "type": "document",
                                    "duration": 18.2,
                                    "status": 404,
                                }
                            ],
                            "resources": [
                                {
                                    "name": "https://x.test/ok.js",
                                    "type": "script",
                                    "duration": 4.0,
                                    "status": 200,
                                }
                            ],
                            "requests": [
                                {
                                    "method": "GET",
                                    "url": "https://x.test/broken.png",
                                    "status": 0,
                                    "duration": 0,
                                    "failed": True,
                                    "type": "img",
                                }
                            ],
                        }
                    }
                }
            if "location.href" in expr:
                return {"result": {"value": {"url": "https://x.test/missing", "title": "404"}}}
        return {}

    client: Any = _MockCDP(handler)
    holder["client"] = client
    page = browser.BrowserPage(client, "T1", instance_dir=tmp_path)

    ores = page.open("https://x.test/missing", wait="none")
    assert ores.data["status"] == 404
    assert any("! http-status 404" in n for n in ores.notices)
    assert "! http-status 404: https://x.test/missing" in ores.format_text()

    failed = page.net_logs(wait_ms=0, failed_only=True)
    assert [entry["url"] for entry in failed] == [
        "https://x.test/missing",
        "https://x.test/broken.png",
    ]
    assert failed[0]["status"] == 404 and failed[0]["type"] == "document"
    assert failed[1]["failed"] is True and failed[1]["type"] in ("image", "img")


def test_stale_ref_self_heals_on_same_url_without_clobbering_baseline_and_blocks_cross_url(
    tmp_path: Path,
) -> None:
    from chrome_cdp import snapshot

    initial = snapshot.Snapshot(
        url="https://spa.test/profile",
        title="Profile",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="button",
                name="Save Profile",
                interactive=True,
                backend_node_id=11,
            )
        ],
    )
    snapshot.save_cached_snapshot(tmp_path, "T_HEAL", initial)
    baseline_before = (tmp_path / "cache" / "T_HEAL.baseline.json").read_text(encoding="utf-8")

    live_url = {"value": "https://spa.test/profile"}
    live_buttons: list[tuple[int, str]] = [(77, "Save Profile")]
    mouse_events: list[tuple[float, float]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method in (
            "DOM.getContentQuads",
            "DOM.getBoxModel",
            "DOM.resolveNode",
            "DOM.describeNode",
        ):
            bid = params.get("backendNodeId")
            if bid == 11:
                raise cdp.CDPCommandError(method, -32000, "No node with given id")
            if method == "DOM.getContentQuads":
                return {"quads": [[10, 20, 90, 20, 90, 50, 10, 50]]}
            if method == "DOM.resolveNode":
                return {"object": {"objectId": f"obj-{bid}"}}
            return {"node": {"backendNodeId": bid}}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": live_url["value"], "title": "Profile"}}}
        if method == "Runtime.callFunctionOn":
            fn_decl = str(params.get("functionDeclaration") or "")
            if "HTMLOptionElement" in fn_decl:
                return {"result": {"value": False}}
            return {"result": {"value": {"ok": True, "x": 42.0, "y": 38.0, "fallback": True}}}
        if method == "Accessibility.getFullAXTree":
            child_ids = [str(idx) for idx in range(2, 2 + len(live_buttons))]
            nodes: list[dict[str, Any]] = [
                {
                    "nodeId": "1",
                    "role": {"type": "role", "value": "RootWebArea"},
                    "name": {"type": "computedString", "value": "Profile"},
                    "childIds": child_ids,
                }
            ]
            for offset, (bid, label) in enumerate(live_buttons, start=2):
                nodes.append(
                    {
                        "nodeId": str(offset),
                        "backendDOMNodeId": bid,
                        "role": {"type": "role", "value": "button"},
                        "name": {"type": "computedString", "value": label},
                    }
                )
            return {"nodes": nodes}
        if method == "Input.dispatchMouseEvent":
            if params.get("type") == "mousePressed":
                mouse_events.append((float(params["x"]), float(params["y"])))
            return {}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T_HEAL", instance_dir=tmp_path)

    # 1. Unique match on the same URL self-heals backendNodeId 11 -> 77 and uses the
    # exposed fallback hit-test point (42, 38) without overwriting .baseline.json before diffing.
    res = page.click("e1", diff=False)
    assert 'clicked [e1] button "Save Profile"' in res.summary
    assert mouse_events == [(42.0, 38.0)]
    assert (tmp_path / "cache" / "T_HEAL.baseline.json").read_text(
        encoding="utf-8"
    ) == baseline_before
    reloaded = snapshot.load_cached_snapshot(tmp_path, "T_HEAL")
    assert reloaded is not None
    healed_node = reloaded.find_ref("e1")
    assert isinstance(healed_node, snapshot.SnapshotNode) and healed_node.backend_node_id == 77

    # 2. Ambiguous multi-match after DOM update reports candidate [eN] refs instead of guessing.
    snapshot.save_cached_snapshot(tmp_path, "T_HEAL", initial)
    live_buttons[:] = [(81, "Save Profile"), (82, "Save Profile")]
    with pytest.raises(browser.BrowserError, match="matched 2 elements"):
        page.click("e1", diff=False)

    # 3. Cross-URL navigation never heals onto a button with the same label on another page.
    snapshot.save_cached_snapshot(tmp_path, "T_HEAL", initial)
    live_buttons[:] = [(99, "Save Profile")]
    live_url["value"] = "https://spa.test/danger-zone"
    with pytest.raises(browser.BrowserError, match="ref 'e1' is stale"):
        page.click("e1", diff=False)


def test_shot_format_inference_ref_cropping_and_validation(tmp_path: Path) -> None:
    from chrome_cdp import mcp_native, pipeline, snapshot, state

    assert browser.infer_shot_format(None, Path("hero.webp")) == "webp"
    assert browser.infer_shot_format(None, Path("hero.JPG")) == "jpeg"
    assert browser.infer_shot_format(None, Path("hero.png")) == "png"
    assert browser.infer_shot_format("webp", Path("hero.png")) == "webp"

    snap = snapshot.Snapshot(
        url="https://app.test/",
        title="App",
        nodes=[
            snapshot.SnapshotNode(
                ref="e1",
                role="button",
                name="Card",
                interactive=True,
                backend_node_id=55,
            )
        ],
    )
    snapshot.save_cached_snapshot(tmp_path, "T_SHOT", snap)

    captured_params: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": params.get("backendNodeId")}}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-55"}}
        if method == "Runtime.callFunctionOn":
            return {
                "result": {
                    "value": {"x": 12.0, "y": 24.0, "width": 160.0, "height": 80.0, "scale": 1}
                }
            }
        if method == "Page.captureScreenshot":
            captured_params.append(dict(params))
            return {"data": "UklGRg=="}
        return {}

    client: Any = _MockCDP(handler)
    page = browser.BrowserPage(client, "T_SHOT", instance_dir=tmp_path)

    with pytest.raises(browser.BrowserError, match="cannot combine --ref with --selector"):
        page.shot(ref="e1", selector="#card")
    with pytest.raises(browser.BrowserError, match="--full-page cannot be combined"):
        page.shot(full_page=True, ref="e1")
    with pytest.raises(browser.BrowserError, match="between 0 and 100"):
        page.shot(fmt="webp", quality=120)

    out_webp = tmp_path / "card.webp"
    sres = page.shot(out_webp, ref="e1", quality=75)
    assert sres.fmt == "webp"
    assert captured_params[-1] == {
        "format": "webp",
        "quality": 75,
        "clip": {"x": 12.0, "y": 24.0, "width": 160.0, "height": 80.0, "scale": 1.0},
        "captureBeyondViewport": True,
    }

    report = pipeline.run_pipeline(
        page,
        [{"shot": {"path": str(tmp_path / "pipe.jpg"), "ref": "e1", "quality": 80}}],
    )
    assert report["ok"] is True
    assert captured_params[-1]["format"] == "jpeg"
    assert captured_params[-1]["quality"] == 80
    for invalid in (True, 2.5, "85", -1, 101):
        invalid_report = pipeline.run_pipeline(page, [{"shot": {"quality": invalid}}])
        assert invalid_report["ok"] is False

    srv = mcp_native.NativeMCPServer(
        lambda: (
            state.State(
                pid=12345,
                port=9222,
                bind="127.0.0.1",
                endpoint="ws://127.0.0.1:9222/devtools/browser/test",
                user_data_dir=str(tmp_path),
                log_path=str(tmp_path / "chrome.log"),
                chrome="/usr/bin/google-chrome",
            ),
            tmp_path,
        ),
        slim=False,
    )
    bad = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "browser_shot", "arguments": {"ref": "e1", "selector": "#x"}},
        }
    )
    assert bad is not None and bad["error"]["code"] == -32602
