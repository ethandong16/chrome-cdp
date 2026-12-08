"""Unit tests for chrome_cdp.browser (coordinates, key chords, diffs, SoM cleanup)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import browser, cdp, snapshot


class _MockCDP:
    def __init__(self, handler: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._handler = handler
        self._listeners: dict[str, list[Any]] = {}

    def on(self, method: str, cb: Any) -> None:
        self._listeners.setdefault(method, []).append(cb)

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        payload = params or {}
        self.calls.append((method, payload))
        return self._handler(method, payload)

    def send_or_event(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        **_kw: Any,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        payload = params or {}
        self.calls.append((method, payload))
        res = self._handler(method, payload)
        if isinstance(res, tuple):
            return res
        return res, None

    def poll_events(self, timeout: float = 0.0) -> list[dict[str, Any]]:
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
