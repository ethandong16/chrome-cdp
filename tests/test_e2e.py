"""End-to-end integration test against a real headless Chrome binary.

Enabled when ``CHROME_CDP_E2E=1`` is set in the environment.
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import pytest

from chrome_cdp import contexts, server, session, state

pytestmark = pytest.mark.skipif(
    os.environ.get("CHROME_CDP_E2E") != "1",
    reason="set CHROME_CDP_E2E=1 to run live headless Chrome integration tests",
)

_HTML = """<!doctype html>
<html>
<head><title>E2E Playground</title></head>
<body>
  <header><h1>Playground Title</h1></header>
  <main>
    <p>Static welcome paragraph that should not reappear in diffs.</p>
    <form id="f" onsubmit="event.preventDefault();
      document.getElementById('out').textContent =
        'Hello ' + document.getElementById('name').value +
        ' (' + document.getElementById('role').value +
        ', agree=' + document.getElementById('agree').checked + ')';">
      <label for="name">Name</label>
      <input id="name" type="text" value="old-value" />
      <label for="role">Role</label>
      <select id="role">
        <option value="dev">Developer</option>
        <option value="ops">Operator</option>
      </select>
      <label><input id="agree" type="checkbox" /> Accept terms</label>
      <button type="submit">Save Profile</button>
    </form>
    <button id="confirmBtn"
      onclick="document.getElementById('out').textContent='confirm='+confirm('proceed?')">
      Show Confirm
    </button>
    <div id="out" role="status">idle</div>
    <div id="shadow-host"></div>
    <canvas id="board" width="320" height="180" aria-label="Game Canvas"></canvas>
    <a id="nextLink" href="/page2">Go to Page 2</a>
  </main>
  <script>
    const ctx = document.getElementById('board').getContext('2d');
    ctx.fillStyle = '#3b82f6';
    ctx.fillRect(0, 0, 320, 180);
    window.__canvasClicks = 0;
    document.getElementById('board').addEventListener('click', () => {
      window.__canvasClicks += 1;
      document.getElementById('out').textContent = 'canvas-clicked-' + window.__canvasClicks;
    });
    const host = document.getElementById('shadow-host');
    const sr = host.attachShadow({mode: 'open'});
    sr.innerHTML = '<button id="sbtn">Shadow Button</button>';
    sr.getElementById('sbtn').addEventListener('click', () => {
      document.getElementById('out').textContent = 'shadow-clicked';
    });
  </script>
</body>
</html>
"""

_PAGE2 = """<!doctype html>
<html><head><title>Page 2</title></head>
<body><h1>Second Page</h1><a href="/">Back home</a></body>
</html>
"""

_LOGIN_PAGE = """<!doctype html>
<html><head><title>Sign in</title></head>
<body>
  <main>
    <h1>Sign in</h1>
    <form action="/login" method="post">
      <label for="user">Username</label>
      <input id="user" name="user" type="text" autocomplete="username" />
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password" />
      <button type="submit">Continue</button>
    </form>
  </main>
</body>
</html>
"""

_MOCK_PAGE = """<!doctype html>
<html><head><title>Mock Fixture</title></head>
<body>
  <div id="mock-out">pending</div>
  <script>
    fetch('/api/mock-check')
      .then((res) => res.text().then((body) => {
        document.getElementById('mock-out').textContent = res.status + ':' + body;
      }))
      .catch((err) => {
        document.getElementById('mock-out').textContent = 'error:' + err;
      });
  </script>
</body>
</html>
"""

_EXTRAS_PAGE = """<!doctype html>
<html><head><title>Extras Fixture</title></head>
<body>
  <main id="scope-box">
    <h1>Extras</h1>
    <a id="download" href="data:text/plain,local-fixture" download="sample.txt">Download</a>
    <input type="file" id="hiddenFile" style="display:none" />
    <button id="uploadBtn" onclick="document.getElementById('hiddenFile').click()">
      Trigger Upload
    </button>
    <button id="slowFetchBtn" onclick="
      document.getElementById('fetch-out').textContent = 'loading';
      fetch('/api/slow').then(r => r.text()).then(t => {
        document.getElementById('fetch-out').textContent = 'fetched:' + t;
      });
    ">Slow Fetch</button>
    <button id="alertBtn" onclick="alert('e2e-alert')">Alert</button>
    <div id="upload-out" role="status">no-file</div>
    <div id="fetch-out" role="status">idle</div>
    <label style="position:relative;display:block;width:40px;height:40px">
      <input id="rect" aria-label="Rectangle" type="radio"
        style="position:absolute;inset:0;margin:0;width:100%;height:100%;opacity:0" />
      <svg viewBox="0 0 40 40" style="position:absolute;inset:0"><path d="M2 2H38V38H2Z"/></svg>
    </label>
  </main>
  <div style="height: 2200px">spacer</div>
  <section id="bottom-sec">
    <h2 id="farHeading">Far Section Heading</h2>
    <p>Bottom content</p>
  </section>
  <script>
    document.getElementById('hiddenFile').addEventListener('change', (ev) => {
      const names = Array.from(ev.target.files || []).map(f => f.name).join(',');
      document.getElementById('upload-out').textContent = 'uploaded:' + names;
    });
  </script>
</body>
</html>
"""


_SLIDES_PAGE = """<!doctype html>
<html><head><title>Slides Fixture</title></head>
<body style="margin:0">
  <input id="slide-slider" type="range" min="0" max="100" value="0"
    style="width:200px;height:30px;display:block" />
  <div id="slide-box" style="width:200px;height:120px;overflow:auto;background:#eee">
    <div style="width:600px;height:700px;background:linear-gradient(#fff,#ccc)"></div>
  </div>
  <div id="slide-track" style="width:220px;height:100px;background:#ddd;touch-action:none"></div>
  <script>
    window.__slideInputs = 0;
    window.__slidePointerTypes = [];
    const slider = document.getElementById('slide-slider');
    slider.addEventListener('input', () => { window.__slideInputs += 1; });
    const track = document.getElementById('slide-track');
    track.addEventListener('pointerdown', (ev) => {
      window.__slidePointerTypes.push(ev.pointerType);
    });
  </script>
</body></html>
"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/api/mock-check":
            raw = b'{"source":"real-server"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/api/slow":
            time.sleep(0.35)
            raw = b"slow-ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/status-404":
            raw = (
                b"<!doctype html><html><head><title>Not Found</title></head>"
                b'<body><h1>404</h1><img src="/missing.png"></body></html>'
            )
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/missing.png":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        pages = {
            "/unicode": "<h1>Résumé 测试</h1>",
            "/page2": _PAGE2,
            "/login": _LOGIN_PAGE,
            "/mock-page": _MOCK_PAGE,
            "/extras": _EXTRAS_PAGE,
            "/slides": _SLIDES_PAGE,
        }
        body = pages.get(self.path, _HTML)
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def local_site() -> Iterator[str]:
    class _ThreadingServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with _ThreadingServer(("127.0.0.1", 0), _Handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            httpd.shutdown()
            thread.join(timeout=2.0)


@pytest.fixture(autouse=True)
def isolated_browser_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the selected binary, but never inherit a personal profile or launch flags.
    for key in list(os.environ):
        if key.startswith("CHROME_CDP_") and key not in {"CHROME_CDP_CHROME", "CHROME_CDP_E2E"}:
            monkeypatch.delenv(key)
    try:
        server.find_chrome(os.environ.get("CHROME_CDP_CHROME"))
    except server.ServerError as exc:
        pytest.skip(str(exc))


def test_full_headless_chrome_workflow(tmp_path: Path, local_site: str) -> None:
    env = os.environ.copy()
    env["CHROME_CDP_HOME"] = str(tmp_path / "state 测试 é")
    env["PYTHONUTF8"] = "1"
    # Ensure local CDP probes bypass bogus system proxy settings.
    env["HTTP_PROXY"] = "http://127.0.0.1:1"
    env["ALL_PROXY"] = "http://127.0.0.1:1"

    def run_cli(
        *args: str,
        check: bool = True,
        stdin_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "chrome_cdp.cli", *args],
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=35,
        )
        if check and proc.returncode != 0:
            raise AssertionError(
                f"[{stage[0]}] command failed {args} (rc={proc.returncode})\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc

    # Each block below is a numbered stage. ``step()`` names the stage so a failure
    # reports which phase broke instead of pointing at one monolithic test body.
    stage: list[str] = ["setup"]

    def step(name: str) -> None:
        stage[0] = name

    try:
        # 1. Start with ephemeral port 0 + viewport and verify restart preserves options.
        step("1 start/restart preserves options")
        profile = tmp_path / "profile 测试 é"
        run_cli("start", "--port", "0", "--viewport", "1280x800", "--profile", str(profile))
        st = json.loads(run_cli("status", "--json").stdout)
        assert st["running"] is True and st["port"] > 0 and st["viewport"] == "1280x800"
        assert server.owns_process(st["pid"], str(profile.resolve()))
        assert not server.owns_process(st["pid"], str(tmp_path / "profile"))
        run_cli("restart")
        st2 = json.loads(run_cli("status", "--json").stdout)
        assert st2["pid"] != st["pid"] and not server.alive(st["pid"])
        assert st2["port"] == st["port"] and st2["viewport"] == "1280x800"

        step("1b attach mode")
        # 1b. Attach to the same endpoint under a second name; stop must not kill it.
        run_cli("start", "external", "--attach", f"http://127.0.0.1:{st['port']}")
        ext_status = json.loads(run_cli("status", "external", "--json").stdout)
        assert ext_status["attached"] is True
        run_cli("open", local_site, "--name", "external", "--snap")
        run_cli("stop", "external")
        still = json.loads(run_cli("status", "--json").stdout)
        assert still["running"] is True
        assert still["pid"] == st2["pid"]
        run_cli("rm", "external")

        step("1c browser WebSocket, replaced references, and partial occlusion")
        external = ("--name", "external")
        run_cli("start", "external", "--attach", st2["ws_url"])
        run_cli("open", local_site, *external)
        nodes = json.loads(run_cli("snap", "--json", *external).stdout)["nodes"]
        button = next(n["ref"] for n in nodes if n["name"] == "Save Profile" and n["ref"])
        # Retain the detached DOM node so this also works before Chrome collects it.
        run_cli(
            "eval",
            """(() => {
              window.oldButton = document.querySelector('button[type=submit]');
              const fresh = oldButton.cloneNode(true);
              fresh.style.cssText = 'position:fixed;top:100px;left:100px;width:160px;height:40px';
              oldButton.replaceWith(fresh);
              const cover = document.createElement('div');
              cover.style.cssText = 'position:fixed;top:100px;left:160px;width:40px;height:40px';
              document.body.append(cover);
            })()""",
            *external,
        )
        assert "Hello old-value" in run_cli("click", button, *external).stdout
        for ext, signature in (("webp", b"RIFF"), ("jpg", b"\xff\xd8")):
            crop = tmp_path / f"button.{ext}"
            run_cli("shot", str(crop), "--ref", button, "--quality", "85", *external)
            assert crop.read_bytes().startswith(signature)
        run_cli("stop", "external")
        run_cli("rm", "external")
        assert json.loads(run_cli("status", "--json").stdout)["pid"] == st2["pid"]

        step("2 snap baseline")
        # 2. Open + full snap, then interactive snap must NOT corrupt full diff baseline.
        r_open = run_cli("open", local_site, "--snap", "--stats")
        assert "! vision: [c1] <canvas>" in r_open.stdout
        run_cli("snap", "-i")

        snap_data = json.loads(run_cli("snap", "--json").stdout)
        name_ref = next(n["ref"] for n in snap_data["nodes"] if n["role"] == "textbox" and n["ref"])
        role_ref = next(
            n["ref"] for n in snap_data["nodes"] if n["role"] == "combobox" and n["ref"]
        )
        agree_ref = next(
            n["ref"] for n in snap_data["nodes"] if n["role"] == "checkbox" and n["ref"]
        )
        save_ref = next(
            n["ref"] for n in snap_data["nodes"] if n["role"] == "button" and "Save" in n["name"]
        )
        confirm_ref = next(
            n["ref"] for n in snap_data["nodes"] if n["role"] == "button" and "Confirm" in n["name"]
        )

        # Filtered snap right before fill; diff must remain minimal (no static paragraph re-added).
        run_cli("snap", "-i")
        r_fill = run_cli("fill", name_ref, "Alice", "--stats")
        assert "Static welcome paragraph" not in r_fill.stdout
        assert 'val="Alice"' in r_fill.stdout

        run_cli("fill", "--append", "中文")
        run_cli("select", role_ref, "--value", "ops")
        run_cli("click", agree_ref)
        r_clk = run_cli("click", save_ref)
        assert "Hello Alice中文 (ops, agree=true)" in r_clk.stdout

        step("3 dialog")
        # 3. Dialog handled inline with --on-dialog accept.
        r_dlg = run_cli("click", confirm_ref, "--on-dialog", "accept")
        assert "[accepted]" in r_dlg.stdout
        assert "confirm=true" in r_dlg.stdout

        step("4 shadow dom")
        # 4. A scoped snapshot includes controls in a shadow root and excludes its siblings.
        shadow_snap = run_cli("snap", "--selector", "#shadow-host")
        assert "Shadow Button" in shadow_snap.stdout and "Save Profile" not in shadow_snap.stdout
        assert "Shadow Button" in run_cli("snap", "--selector", "#shadow-host >>> #sbtn").stdout
        r_sh = run_cli("click", "--selector", "#shadow-host >>> #sbtn")
        assert "shadow-clicked" in r_sh.stdout

        step("5 som/canvas")
        # 5. Set-of-Marks screenshot, overlay cleanup, and canvas click.
        som_png = tmp_path / "som.png"
        r_som = run_cli("shot", str(som_png), "--som")
        assert som_png.is_file() and som_png.stat().st_size > 1000
        assert "[c1]" in r_som.stdout and "[shadow]" in r_som.stdout
        shadow_png = tmp_path / "shadow.png"
        run_cli("shot", str(shadow_png), "--selector", "#shadow-host >>> #sbtn")
        assert shadow_png.is_file() and shadow_png.stat().st_size > 100
        leftover = run_cli(
            "eval", "Boolean(document.getElementById('__chrome_cdp_som_overlay__'))"
        ).stdout.strip()
        assert leftover == "false"
        r_canvas = run_cli("click", "c1")
        assert "canvas-clicked-1" in r_canvas.stdout

        step("6 markdown")
        # 6. Markdown extraction.
        md = run_cli("text", "--markdown").stdout
        assert "# Playground Title" in md and "[Go to Page 2]" in md

        step("7 run pipeline")
        # 7. Sequential JSON run pipeline.
        steps = json.dumps(
            [
                {"open": local_site},
                {"click": {"selector": "#nextLink"}},
                {"wait": {"text": "Second Page"}},
                {"text": {"selector": "h1", "save": "heading"}},
                {"eval": {"expr": "location.pathname", "save": "path"}},
            ]
        )
        pipe_out = json.loads(run_cli("run", steps).stdout)
        assert pipe_out["ok"] is True
        assert pipe_out["saved"] == {"heading": "Second Page", "path": "/page2"}

        step("7b oopif")
        # 7b. Cross-origin (different port) OOPIF child content is stitched into snapshots.
        oopif_main = (
            "<!doctype html><html><head><title>OOPIF Host</title></head><body>"
            "<h1>OOPIF Host</h1>"
            f"<iframe src='{local_site}/page2'></iframe>"
            "</body></html>"
        )

        class _OopifHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                raw = oopif_main.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args: object) -> None:
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OopifHandler) as oopif_httpd:
            oopif_port = oopif_httpd.server_address[1]
            oopif_thread = threading.Thread(target=oopif_httpd.serve_forever, daemon=True)
            oopif_thread.start()
            try:
                r_oopif = run_cli("open", f"http://127.0.0.1:{oopif_port}", "--snap")
                assert "Second Page" in r_oopif.stdout
                assert "Second Page" in run_cli("snap", "--selector", "body").stdout
            finally:
                oopif_httpd.shutdown()
                oopif_thread.join(timeout=2.0)

        step("7c mock")
        # 7c. CDP Fetch request mocking inside `run --mock` overrides the fixture API body,
        # and disables interception cleanly afterward.
        mock_file = tmp_path / "mock-rules.json"
        mock_file.write_text(
            json.dumps(
                [
                    {
                        "url": f"{local_site}/api/mock-check",
                        "status": 200,
                        "body_json": {"source": "mocked", "ok": True},
                    }
                ]
            ),
            encoding="utf-8",
        )
        mock_steps = json.dumps(
            [
                {"open": f"{local_site}/mock-page"},
                {"wait": {"text": '"mocked"'}},
                {"text": {"selector": "#mock-out", "save": "mocked_text"}},
            ]
        )
        mock_out = json.loads(run_cli("run", mock_steps, "--mock", str(mock_file)).stdout)
        assert mock_out["ok"] is True
        assert '"mocked"' in mock_out["saved"]["mocked_text"]
        assert '"real-server"' not in mock_out["saved"]["mocked_text"]
        assert mock_out["mock"]["fulfilled"] >= 1

        unmocked_steps = json.dumps(
            [
                {"open": f"{local_site}/mock-page"},
                {"wait": {"text": '"real-server"'}},
                {"text": {"selector": "#mock-out", "save": "real_text"}},
            ]
        )
        unmocked_out = json.loads(run_cli("run", unmocked_steps).stdout)
        assert unmocked_out["ok"] is True
        assert '"real-server"' in unmocked_out["saved"]["real_text"]

        step("8 tabs")
        # 8. Tabs pruning. Create several blank tabs so the count drops even when
        # one of them is still the active target, which prune always keeps.
        run_cli("tabs", "new", local_site)
        run_cli("tabs", "new", "about:blank")
        run_cli("tabs", "new", "about:blank")
        run_cli("tabs", "new", "about:blank")
        before_tabs = json.loads(run_cli("tabs", "ls", "--json").stdout)
        run_cli("tabs", "prune", "--blank-only")
        after_tabs = json.loads(run_cli("tabs", "ls", "--json").stdout)
        assert len(after_tabs) < len(before_tabs)

        step("9 mcp")
        # 9. Native (12 tools) & slim (4 tools) zero-Node MCP stdio server.
        run_cli("open", local_site)
        mcp_in = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26"},
                        }
                    ),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "browser_eval",
                                "arguments": {"expression": "document.title"},
                            },
                        }
                    ),
                ]
            )
            + "\n"
        )
        replies = [
            json.loads(line)
            for line in run_cli("mcp", "--native", stdin_text=mcp_in).stdout.splitlines()
            if line.strip()
        ]
        assert len(replies[1]["result"]["tools"]) == 12
        assert replies[2]["result"]["content"][0]["text"] == "E2E Playground"

        slim_in = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        slim_reply = json.loads(run_cli("mcp", "--slim", stdin_text=slim_in).stdout.strip())
        assert len(slim_reply["result"]["tools"]) == 4

        mcp_modern_in = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18"},
                        }
                    ),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "browser_snap", "arguments": {}},
                        }
                    ),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "browser_tabs", "arguments": {"action": "list"}},
                        }
                    ),
                ]
            )
            + "\n"
        )
        modern_replies = [
            json.loads(line)
            for line in run_cli("mcp", "--native", stdin_text=mcp_modern_in).stdout.splitlines()
            if line.strip()
        ]
        assert modern_replies[0]["result"]["protocolVersion"] == "2025-06-18"
        assert "structuredContent" in modern_replies[1]["result"]
        assert "url" in modern_replies[1]["result"]["structuredContent"]
        assert (
            modern_replies[1]["result"]["structuredContent"]["snapshot"]
            == modern_replies[1]["result"]["content"][0]["text"]
        )
        assert "structuredContent" in modern_replies[2]["result"]
        assert len(modern_replies[2]["result"]["structuredContent"]["tabs"]) >= 1

        step("10 auth gate")
        # 10. Auth-gate detection on a login form.
        r_login = run_cli("open", f"{local_site}/login")
        assert "! auth-required (high)" in r_login.stdout

        step("10b upload, net filter, wait --network-idle, scroll --text, open --selector")
        upload_a = tmp_path / "alpha 测试 é.txt"
        upload_a.write_text("alpha", encoding="utf-8")
        upload_b = tmp_path / "beta.txt"
        upload_b.write_text("beta", encoding="utf-8")

        r_scoped = run_cli(
            "open",
            f"{local_site}/extras",
            "--snap",
            "--selector",
            "#scope-box",
            "--max-depth",
            "3",
        )
        assert "Extras" in r_scoped.stdout
        assert "Far Section Heading" not in r_scoped.stdout

        # Direct upload on hidden <input type="file">.
        r_up = run_cli("upload", "--selector", "#hiddenFile", str(upload_a))
        assert f"uploaded {upload_a.name}" in r_up.stdout
        assert (
            f"uploaded:{upload_a.name}"
            in run_cli("eval", "document.getElementById('upload-out').textContent").stdout
        )

        # Intercepted file chooser on button click.
        r_click_up = run_cli("click", "--selector", "#uploadBtn", "--upload", str(upload_b))
        assert "uploaded beta.txt" in r_click_up.stdout
        assert (
            "uploaded:beta.txt"
            in run_cli("eval", "document.getElementById('upload-out').textContent").stdout
        )

        downloads = tmp_path / "downloads 测试 é"
        run_cli("download", "--selector", "#download", "--out", str(downloads))
        assert (downloads / "sample.txt").read_bytes() == b"local-fixture"
        artifacts = tmp_path / "artifacts 测试 é"
        failed = run_cli(
            "run",
            "-",
            "--artifacts",
            str(artifacts),
            check=False,
            stdin_text='[{"expect":{"text":"missing-text","timeout":0.1}}]',
        )
        assert failed.returncode == 1
        assert not json.loads((artifacts / "report.json").read_text(encoding="utf-8"))["ok"]
        assert (artifacts / "failure.png").stat().st_size > 0

        # Slow fetch awaited with --network-idle and filtered via net --type / --match.
        run_cli("click", "--selector", "#slowFetchBtn", "--no-diff")
        r_idle = run_cli("wait", "--network-idle", "--timeout", "10")
        assert "network idle" in r_idle.stdout
        assert (
            "fetched:slow-ok"
            in run_cli("eval", "document.getElementById('fetch-out').textContent").stdout
        )
        net_filtered = json.loads(
            run_cli("net", "--type", "fetch", "--match", "/api/slow", "--json").stdout
        )
        assert len(net_filtered) == 1
        assert net_filtered[0]["url"].endswith("/api/slow")

        # A label forwards clicks on its icon to the radio. An unrelated overlay must block it.
        run_cli("click", "--role", "radio", "--text", "Rectangle")
        assert run_cli("eval", "document.querySelector('#rect').checked").stdout.strip() == "true"
        for change in (
            "label.htmlFor = 'other'",
            "label.htmlFor = 'rect'; label.insertAdjacentHTML('beforeend', "
            '\'<a href="#" style="position:absolute;inset:0">link</a>\')',
        ):
            run_cli(
                "eval",
                f"((label) => {{ {change} }})(document.querySelector('#rect').parentElement)",
            )
            blocked = run_cli("click", "--selector", "#rect", check=False)
            assert blocked.returncode == 1 and "occluded" in blocked.stderr

        # Scroll off-screen heading into view by visible text.
        r_scroll = run_cli("scroll", "into-view", "--text", "Far Section Heading")
        assert "scrolled text 'Far Section Heading' into view" in r_scroll.stdout
        scroll_y = float(run_cli("eval", "window.scrollY").stdout.strip())
        assert scroll_y > 500.0

        step("10d drag and touch scroll")
        run_cli("open", f"{local_site}/slides")
        slider_rect = json.loads(
            run_cli(
                "eval",
                "(() => { const r = document.getElementById('slide-slider')"
                ".getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; })()",
            ).stdout
        )
        r_drag = run_cli(
            "drag",
            "--selector",
            "#slide-slider",
            "--to-xy",
            f"{slider_rect['x'] + slider_rect['w'] - 4},{slider_rect['y'] + slider_rect['h'] / 2}",
            "--steps",
            "5",
            "--duration-ms",
            "100",
        )
        assert "dragged" in r_drag.stdout
        slider_value = float(
            run_cli("eval", "document.getElementById('slide-slider').value").stdout.strip()
        )
        assert slider_value > 50.0

        box_rect = json.loads(
            run_cli(
                "eval",
                "(() => { const r = document.getElementById('slide-box')"
                ".getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; })()",
            ).stdout
        )
        r_touch_scroll = run_cli(
            "scroll",
            "down",
            "120",
            "--xy",
            f"{box_rect['x'] + box_rect['w'] / 2},{box_rect['y'] + box_rect['h'] / 2}",
            "--touch",
        )
        assert "scrolled down 120px (touch)" in r_touch_scroll.stdout
        box_top = float(
            run_cli("eval", "document.getElementById('slide-box').scrollTop").stdout.strip()
        )
        assert box_top > 0.0

        track_rect = json.loads(
            run_cli(
                "eval",
                "(() => { const r = document.getElementById('slide-track')"
                ".getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; })()",
            ).stdout
        )
        r_touch_drag = run_cli(
            "drag",
            "--xy",
            f"{track_rect['x'] + 20},{track_rect['y'] + 20}",
            "--to-xy",
            f"{track_rect['x'] + 140},{track_rect['y'] + 20}",
            "--touch",
            "--steps",
            "4",
            "--duration-ms",
            "0",
        )
        assert "(touch)" in r_touch_drag.stdout
        pointer_types = run_cli("eval", "window.__slidePointerTypes.join(',')").stdout.strip()
        assert "touch" in pointer_types
        run_cli("open", f"{local_site}/extras")

        step("10c dogfood regressions: snap --selector, unhandled alert, 404/net, tabs new")
        r_snap_scoped = run_cli("snap", "--selector", "#scope-box", "--max-depth", "3")
        assert "Extras" in r_snap_scoped.stdout
        assert "Far Section Heading" not in r_snap_scoped.stdout
        assert "(empty accessibility tree)" not in r_snap_scoped.stdout

        # Unhandled alert auto-dismisses so subsequent snap does not wedge.
        r_alert = run_cli("click", "--selector", "#alertBtn", "--no-diff")
        assert "! dialog (alert):" in r_alert.stdout
        r_after_alert = run_cli("snap", "--selector", "#scope-box")
        assert "Extras" in r_after_alert.stdout

        # A delayed dialog still belongs to the click, including with --no-diff.
        run_cli(
            "eval",
            "window.clickCount = 0; document.querySelector('#alertBtn').onclick = () => {"
            "window.clickCount++; setTimeout(() => alert('delayed-alert'), 30); }; true",
        )
        delayed = run_cli("click", "--selector", "#alertBtn", "--no-diff")
        assert "delayed-alert" in delayed.stdout
        assert run_cli("eval", "window.clickCount").stdout.strip() == "1"

        # Main-document HTTP 404 notice and net --failed coverage.
        r_404 = run_cli("open", f"{local_site}/status-404")
        assert "! http-status 404:" in r_404.stdout
        r_net_failed = run_cli("net", "--failed", "--json")
        failed_urls = [item["url"] for item in json.loads(r_net_failed.stdout)]
        assert any(u.endswith("/status-404") for u in failed_urls)
        assert any(u.endswith("/missing.png") for u in failed_urls)

        # tabs new <url> waits for initial navigation to commit before returning.
        run_cli("tabs", "new", f"{local_site}/page2")
        r_new_snap = run_cli("snap")
        assert "Second Page" in r_new_snap.stdout

        step("11 session cookies")
        # 11. Session-only cookies survive restart through in-memory reinjection.
        run_cli("open", local_site)
        run_cli("eval", "document.cookie = 'e2esid=abc123; path=/'; document.cookie")
        run_cli("restart")
        run_cli("open", local_site)
        cookie_jar = run_cli("eval", "document.cookie").stdout
        assert "e2esid=abc123" in cookie_jar

        step("12 supervisor restart")
        # 12. Multi-instance supervisor crash recovery.
        run_cli("start", "worker1", "--port", "0", "--auto-restart", "--extra-arg=--disable-sync")
        w_st = json.loads(run_cli("status", "worker1", "--json").stdout)
        old_pid = w_st["pid"]
        assert w_st["supervisor_pid"] is not None
        assert server.owns_process(old_pid, w_st["user_data_dir"])
        if sys.platform == "win32":
            server._win_taskkill(old_pid, force=True)
        else:
            os.kill(old_pid, signal.SIGKILL)
        restarted = False
        cur: dict[str, Any] = {}
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            time.sleep(0.25)
            probe = run_cli("status", "worker1", "--json", check=False)
            if not probe.stdout.strip():
                continue
            cur = json.loads(probe.stdout)
            if (
                cur.get("running")
                and cur.get("pid") != old_pid
                and cur.get("restart_count", 0) >= 1
            ):
                restarted = True
                break
        if not restarted:
            worker_dir = tmp_path / "instances" / "worker1"
            sup_log = worker_dir / "supervisor.log"
            chrome_log = worker_dir / "chrome.log"
            sup_tail = "\n".join(server.tail_lines(sup_log, lines=20)) if sup_log.exists() else ""
            chrome_tail = (
                "\n".join(server.tail_lines(chrome_log, lines=20)) if chrome_log.exists() else ""
            )
            pytest.fail(
                "supervisor did not restart killed Chrome within 30s\n"
                f"last status: {cur}\n"
                f"supervisor_alive: {server.alive(w_st['supervisor_pid'])}\n"
                f"supervisor.log:\n{sup_tail}\n"
                f"chrome.log:\n{chrome_tail}"
            )

        assert cur["port"] == w_st["port"]
        run_cli("rm", "worker1", "--force")
        assert not server.alive(cur["pid"]) and not server.alive(cur["supervisor_pid"])
        run_cli("stop", "--all")
    finally:
        run_cli("stop", "--all", check=False)


def test_e2e_console_memory_restart_and_stop(tmp_path: Path) -> None:
    env = dict(os.environ, CHROME_CDP_HOME=str(tmp_path))
    cli = [sys.executable, "-m", "chrome_cdp.cli"]
    path = tmp_path / "state.json"
    proc = subprocess.Popen(
        [*cli, "start", "--console", "--auto-restart", "--max-memory", "1", "--port", "0"],
        env=env,
    )

    def wait_for_launch(count: int) -> state.State:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and proc.poll() is None:
            current = state.State.load(path)
            if current is not None and current.restart_count >= count:
                assert server.owns_process(current.pid, current.user_data_dir)
                return current
            time.sleep(0.1)
        pytest.fail(f"console supervisor did not reach restart count {count}")

    try:
        first = wait_for_launch(0)
        assert (server.process_group_rss_kb(first.pid) or 0) > 1024
        second = wait_for_launch(1)
        assert second.port == first.port and not server.alive(first.pid)
        subprocess.run([*cli, "stop"], env=env, timeout=35, check=True)
        assert proc.wait(timeout=10) == 0
        assert not path.exists() and not server.alive(second.pid)
        assert server.port_available(second.port, second.bind)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=25)
        if path.exists():
            subprocess.run([*cli, "stop"], env=env, timeout=35, check=True)


def test_e2e_concurrent_commands_share_one_browser(tmp_path: Path) -> None:
    env = dict(os.environ, CHROME_CDP_HOME=str(tmp_path), CHROME_CDP_PORT="0")
    request = b""

    def invoke(args: tuple[str, ...]) -> bytes:
        result = subprocess.run(
            [sys.executable, "-m", "chrome_cdp.cli", *args],
            env=env,
            input=request,
            capture_output=True,
            timeout=35,
        )
        assert result.returncode == 0, result.stderr
        if args[0] == "mcp":
            assert not json.loads(result.stdout)["result"].get("isError")
        return result.stdout

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            starts = list(pool.map(invoke, [("start",)] * 4))
            record = state.State.load(tmp_path / "state.json")
            assert record and all(record.endpoint_url.encode() in output for output in starts)
            # Keep the snapshot on the original tab. Navigation replaces a tab's JS context.
            target = json.loads(invoke(("tabs", "ls", "--json")))[0]["id"]
            params = {"name": "browser_snap", "arguments": {"target": target}}
            rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
            request = json.dumps(rpc).encode() + b"\n"
            commands = [
                ("tabs",),
                ("open", "about:blank", "--new-tab"),
                ("mcp", "--native"),
                ("start",),
            ]
            list(pool.map(invoke, commands))
            assert state.State.load(tmp_path / "state.json") == record
            assert len(json.loads(invoke(("tabs", "ls", "--json")))) == 2
    finally:
        invoke(("stop",))


@pytest.mark.parametrize("mode", ["--native", "--slim"])
def test_e2e_mcp_stdio(tmp_path: Path, local_site: str, mode: str) -> None:
    env = dict(os.environ, CHROME_CDP_HOME=str(tmp_path / "MCP 测试 é"), CHROME_CDP_PORT="0")
    cli = [sys.executable, "-m", "chrome_cdp.cli"]
    large_id = "测试" * 32768
    calls: list[dict[str, object]] = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "browser_open", "arguments": {"url": f"{local_site}/unicode"}},
        },
        {
            "id": large_id,
            "method": "tools/call",
            "params": {"name": "browser_snap", "arguments": {}},
        },
    ]
    data = "".join(
        json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False) + "\r\n" for msg in calls
    )
    try:
        proc = subprocess.run(
            [*cli, "mcp", mode], input=data.encode(), env=env, capture_output=True, timeout=40
        )
        assert proc.returncode == 0, proc.stderr
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        assert [reply["id"] for reply in replies] == [1, 2, 3, large_id]
        assert len(replies[1]["result"]["tools"]) == (4 if mode == "--slim" else 12)
        for reply in replies[2:]:
            assert "Résumé 测试" in reply["result"]["content"][0]["text"]
    finally:
        subprocess.run([*cli, "stop"], env=env, timeout=30, check=True)


def test_e2e_viewer_and_handoff(tmp_path: Path, local_site: str) -> None:
    env = os.environ.copy()
    env["CHROME_CDP_HOME"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    env["HTTP_PROXY"] = "http://127.0.0.1:1"
    env["ALL_PROXY"] = "http://127.0.0.1:1"

    def run_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "chrome_cdp.cli", *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=35,
        )
        if check and proc.returncode != 0:
            raise AssertionError(
                f"command failed {args} (rc={proc.returncode})\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc

    def readline_timeout(proc: subprocess.Popen[str], timeout: float = 10.0) -> str:
        box: Queue[str] = Queue(maxsize=1)

        def _read() -> None:
            assert proc.stdout is not None
            box.put(proc.stdout.readline())

        reader = threading.Thread(target=_read, daemon=True)
        reader.start()
        try:
            return box.get(timeout=timeout)
        except Empty:
            raise AssertionError("timed out waiting for viewer URL") from None

    def http_call(
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, object] | None = None,
    ) -> tuple[int, str, bytes]:
        parsed = urllib.parse.urlsplit(url)
        assert parsed.hostname and parsed.port is not None
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
        headers: dict[str, str] = {}
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type") or "", resp.read()
        finally:
            conn.close()

    def stop_process(proc: subprocess.Popen[str]) -> None:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    view_proc: subprocess.Popen[str] | None = None
    handoff_proc: subprocess.Popen[str] | None = None
    try:
        run_cli("start", "--port", "0")
        run_cli("open", local_site)
        rect = json.loads(
            run_cli(
                "eval",
                "(() => { const r = document.getElementById('board').getBoundingClientRect(); "
                "return {x:r.x + r.width / 2, y:r.y + r.height / 2}; })()",
            ).stdout
        )

        view_proc = subprocess.Popen(
            [sys.executable, "-m", "chrome_cdp.cli", "view", "--json"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        info = json.loads(readline_timeout(view_proc))
        viewer_url = str(info["url"])
        parsed_view = urllib.parse.urlsplit(viewer_url)
        token = urllib.parse.parse_qs(parsed_view.query)["token"][0]
        base = f"http://127.0.0.1:{info['port']}"

        status, _ctype, body = http_call(f"{base}/api/state?token={token}")
        assert status == 200
        state_payload = json.loads(body)
        assert state_payload["connected"] is True
        assert "Playground" in state_payload["title"]

        status, ctype, frame = http_call(f"{base}/api/frame?token={token}")
        assert status == 200 and ctype == "image/jpeg"
        assert frame.startswith(b"\xff\xd8") and len(frame) > 1000

        status, _ctype, body = http_call(
            f"{base}/api/input?token={token}",
            method="POST",
            payload={"action": "click", "x": rect["x"], "y": rect["y"]},
        )
        assert status == 200
        assert run_cli("eval", "window.__canvasClicks").stdout.strip() == "1"

        handoff_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "chrome_cdp.cli",
                "handoff",
                "Please press Done",
                "--timeout",
                "20",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        handoff_url = ""
        for _ in range(5):
            line = readline_timeout(handoff_proc)
            assert line, "handoff exited before printing its viewer URL"
            if line.startswith("viewer"):
                handoff_url = line.split(None, 1)[1].strip()
                break
        assert handoff_url
        parsed_handoff = urllib.parse.urlsplit(handoff_url)
        handoff_token = urllib.parse.parse_qs(parsed_handoff.query)["token"][0]
        handoff_base = f"http://127.0.0.1:{parsed_handoff.port}"

        status, _ctype, body = http_call(f"{handoff_base}/api/state?token={handoff_token}")
        assert status == 200
        pending = json.loads(body)["handoff"]
        assert pending["message"] == "Please press Done"
        assert pending["status"] == "pending"

        # The persistent viewer also sees the pending handoff.
        status, _ctype, body = http_call(f"{base}/api/state?token={token}")
        assert status == 200
        assert json.loads(body)["handoff"]["id"] == pending["id"]

        status, _ctype, body = http_call(
            f"{base}/api/handoff/done?token={token}",
            method="POST",
            payload={"id": pending["id"]},
        )
        assert status == 200
        out, _err = handoff_proc.communicate(timeout=15)
        assert handoff_proc.returncode == 0
        assert "handoff completed" in out

        status, _ctype, body = http_call(f"{base}/api/state?token={token}")
        assert status == 200 and json.loads(body)["handoff"] is None
    finally:
        if handoff_proc is not None:
            stop_process(handoff_proc)
        if view_proc is not None:
            stop_process(view_proc)
        run_cli("stop", "--all", check=False)


def test_e2e_isolated_browser_contexts(local_site: str, tmp_path: Path) -> None:
    env = os.environ.copy()
    env["CHROME_CDP_HOME"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    home = tmp_path / "home"

    def run_cli(
        *args: str,
        check: bool = True,
        stdin_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "chrome_cdp.cli", *args],
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
        )
        if check and proc.returncode != 0:
            raise AssertionError(
                f"command {args!r} exited {proc.returncode}\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc

    def live_isolated_contexts(port: int, bind: str) -> list[str]:
        with session.connect_browser(port, bind) as client:
            isolated_ids, _ = contexts.list_browser_contexts(client)
            return isolated_ids

    try:
        run_cli("start", "--port", "0")
        st = json.loads(run_cli("status", "--json").stdout)
        port = int(st["port"])
        bind = str(st["bind"])

        # Seed persistent default profile with cookie + localStorage.
        run_cli("open", local_site)
        run_cli(
            "eval",
            "document.cookie = 'persist_auth=keepme; path=/'; "
            "localStorage.setItem('persist_ls', 'keepme'); 'seeded'",
        )
        persist_tab = state.get_active_target(home)
        assert persist_tab is not None
        assert live_isolated_contexts(port, bind) == []

        # 1. Single-shot `run --isolated`: separate cookie/localStorage, auto-disposed,
        # active_target preserved, and temporary snapshot cache cleaned up.
        run_steps = json.dumps(
            [
                {"open": local_site},
                {"snap": True},
                {
                    "eval": {
                        "expr": (
                            "({cookie: document.cookie, ls: localStorage.getItem('persist_ls')})"
                        ),
                        "save": "before",
                    }
                },
                {
                    "eval": (
                        "document.cookie = 'ephemeral_cookie=temp; path=/'; "
                        "localStorage.setItem('ephemeral_ls', 'temp'); 'set'"
                    )
                },
                {"eval": {"expr": "document.cookie", "save": "after"}},
            ]
        )
        iso_run = json.loads(run_cli("run", "--isolated", run_steps).stdout)
        assert iso_run["ok"] is True
        assert iso_run["saved"]["before"]["cookie"] == ""
        assert iso_run["saved"]["before"]["ls"] is None
        assert "ephemeral_cookie=temp" in iso_run["saved"]["after"]
        assert live_isolated_contexts(port, bind) == []
        assert state.get_active_target(home) == persist_tab
        cache_dir = home / "cache"
        if cache_dir.is_dir():
            assert all(p.name.startswith(persist_tab) for p in cache_dir.glob("*.json"))

        # Persistent profile remains intact and unpolluted.
        persist_check = json.loads(
            run_cli(
                "eval",
                "--json",
                "({cookie: document.cookie, ls: localStorage.getItem('persist_ls'), "
                "ephemeral: localStorage.getItem('ephemeral_ls')})",
            ).stdout
        )
        assert "persist_auth=keepme" in persist_check["cookie"]
        assert "ephemeral_cookie" not in persist_check["cookie"]
        assert persist_check["ls"] == "keepme"
        assert persist_check["ephemeral"] is None

        # 2. Multi-command `open --isolated` + `tabs ls` + `tabs close` auto-dispose.
        run_cli("open", local_site, "--isolated", "--snap")
        iso_tab = state.get_active_target(home)
        assert iso_tab is not None and iso_tab != persist_tab
        assert len(live_isolated_contexts(port, bind)) == 1
        assert run_cli("eval", "document.cookie").stdout.strip() == ""
        run_cli("eval", "document.cookie = 'iso_session=v1; path=/'")
        assert "iso_session=v1" in run_cli("eval", "document.cookie").stdout

        tabs_text = run_cli("tabs", "ls").stdout
        assert "[isolated]" in tabs_text
        tabs_json = json.loads(run_cli("tabs", "ls", "--json").stdout)
        iso_entries = [t for t in tabs_json if t.get("isolated")]
        assert len(iso_entries) == 1
        assert iso_entries[0]["id"] == iso_tab
        assert iso_entries[0].get("browserContextId")

        close_out = run_cli("tabs", "close", iso_tab).stdout
        assert "disposed 1 isolated context(s)" in close_out
        assert live_isolated_contexts(port, bind) == []

        # 2b. Failed `open --isolated` navigation rolls back context and preserves active_target.
        run_cli("tabs", "focus", persist_tab)
        fail_open = run_cli(
            "open", "http://nonexistent.invalid", "--isolated", "--timeout", "3", check=False
        )
        assert fail_open.returncode == 1
        assert state.get_active_target(home) == persist_tab
        assert live_isolated_contexts(port, bind) == []

        # 3. `tabs new --isolated` + `tabs prune --isolated` (with dry-run check).
        run_cli("tabs", "new", "--isolated", local_site)
        run_cli("tabs", "new", "--isolated", f"{local_site}/page2")
        assert len(live_isolated_contexts(port, bind)) == 2

        dry_out = run_cli("tabs", "prune", "--isolated", "--dry-run").stdout
        assert "would close" in dry_out
        assert "would dispose 2 isolated context(s)" in dry_out
        assert len(live_isolated_contexts(port, bind)) == 2

        prune_out = run_cli("tabs", "prune", "--isolated").stdout
        assert "disposed 2 isolated context(s)" in prune_out
        assert live_isolated_contexts(port, bind) == []

        # 4. MCP --slim `browser_run(isolated=True)` stays isolated and disposes context.
        mcp_in = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26"},
                        }
                    ),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "browser_run",
                                "arguments": {
                                    "isolated": True,
                                    "steps": [
                                        {"open": local_site},
                                        {"eval": {"expr": "document.cookie", "save": "c"}},
                                    ],
                                },
                            },
                        }
                    ),
                ]
            )
            + "\n"
        )
        replies = [
            json.loads(line)
            for line in run_cli("mcp", "--slim", stdin_text=mcp_in).stdout.splitlines()
            if line.strip()
        ]
        mcp_report = json.loads(replies[1]["result"]["content"][0]["text"])
        assert mcp_report["ok"] is True
        assert mcp_report["saved"]["c"] == ""
        assert live_isolated_contexts(port, bind) == []

        # Default profile still holds original persistent session at the end.
        run_cli("tabs", "focus", persist_tab)
        assert "persist_auth=keepme" in run_cli("eval", "document.cookie").stdout
    finally:
        run_cli("stop", "--all", check=False)
