"""Unit tests for the bundled browser JavaScript assets."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ASSETS = Path(__file__).resolve().parents[1] / "src" / "chrome_cdp" / "js"
ASSET_NAMES = [
    "vision_detect.js",
    "text_markdown.js",
    "auth_probe.js",
    "som_inject.js",
    "som_cleanup.js",
    "page_hooks.js",
    "hit_test.js",
    "viewer.js",
]
NODE = shutil.which("node")
requires_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def _run_node(script: str) -> Any:
    if NODE is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


JS_HARNESS = r"""
class FakeText {
  constructor(value) {
    this.nodeType = 3;
    this.nodeValue = value;
    this.parentNode = null;
  }
}

function attachDocument(node, doc) {
  if (!node || node.nodeType === 3) return;
  node._doc = doc;
  for (const child of node.childNodes || []) attachDocument(child, doc);
}

function collectText(node) {
  let text = '';
  for (const child of node.childNodes || []) {
    if (child.nodeType === 3) {
      text += child.nodeValue || '';
    } else if (child.nodeType === 1) {
      if (child.tagName === 'IMG') text += child.getAttribute('alt') || '';
      else if (child.tagName === 'BR') text += ' ';
      else text += collectText(child);
    }
  }
  return text;
}

class FakeElement {
  constructor(tag, opts) {
    opts = opts || {};
    this.nodeType = 1;
    this.tagName = String(tag).toUpperCase();
    this.id = opts.id || '';
    this.className = opts.className || '';
    this.attributes = Object.assign({}, opts.attributes || {});
    this.style = Object.assign({}, opts.style || {});
    this.style.cssText = this.style.cssText || '';
    this._rect = Object.assign(
      { left: 0, top: 0, width: 100, height: 100 },
      opts.rect || {}
    );
    this._clientLeft = opts.clientLeft || 0;
    this._clientTop = opts.clientTop || 0;
    this.childNodes = [];
    this.parentNode = null;
    this.shadowRoot = null;
    this._doc = opts.doc || null;
    this.isContentEditable = false;
  }
  get ownerDocument() { return this._doc; }
  get parentElement() {
    return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null;
  }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstElementChild() { return this.children[0] || null; }
  get rows() {
    if (this.tagName !== 'TABLE') return [];
    const rows = [];
    const visit = (node) => {
      for (const child of node.childNodes || []) {
        if (child.nodeType !== 1) continue;
        if (child.tagName === 'TR') rows.push(child);
        visit(child);
      }
    };
    visit(this);
    return rows;
  }
  get textContent() { return collectText(this); }
  get innerText() { return collectText(this); }
  get classList() {
    const self = this;
    return {
      contains(name) {
        return self.className.split(/\s+/).filter(Boolean).includes(name);
      },
    };
  }
  appendChild(child) {
    child.parentNode = this;
    attachDocument(child, this._doc || this.ownerDocument || null);
    this.childNodes.push(child);
    return child;
  }
  removeChild(child) {
    const idx = this.childNodes.indexOf(child);
    if (idx >= 0) this.childNodes.splice(idx, 1);
    child.parentNode = null;
    return child;
  }
  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'id') this.id = String(value);
    if (name === 'class') this.className = String(value);
  }
  getAttribute(name) {
    if (name === 'id') return this.id || null;
    if (name === 'class') return this.className || null;
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? String(this.attributes[name])
      : null;
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  getBoundingClientRect() {
    const r = this._rect;
    return {
      left: r.left,
      top: r.top,
      width: r.width,
      height: r.height,
      right: r.left + r.width,
      bottom: r.top + r.height,
    };
  }
  get clientLeft() { return this._clientLeft; }
  get clientTop() { return this._clientTop; }
  querySelectorAll(selector) { return querySelectorAllFrom(this, selector); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    let node = this;
    while (node && node.nodeType === 1) {
      if (matchesSelector(node, selector)) return node;
      node = node.parentElement;
    }
    return null;
  }
}

class FakeShadowRoot {
  constructor(host) {
    this.nodeType = 11;
    this.host = host;
    this.childNodes = [];
    this.parentNode = null;
    this._doc = host.ownerDocument;
  }
  appendChild(child) {
    child.parentNode = this;
    attachDocument(child, this._doc);
    this.childNodes.push(child);
    return child;
  }
  removeChild(child) {
    const idx = this.childNodes.indexOf(child);
    if (idx >= 0) this.childNodes.splice(idx, 1);
    child.parentNode = null;
    return child;
  }
  querySelectorAll(selector) { return querySelectorAllFrom(this, selector); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

class FakeDocument {
  constructor() {
    this.nodeType = 9;
    this.documentElement = new FakeElement('html', { doc: this });
    this.body = new FakeElement('body', { doc: this });
    this.documentElement.appendChild(this.body);
    this.defaultView = null;
  }
  get childNodes() { return [this.documentElement]; }
  createElement(tag, opts) {
    const element = new FakeElement(tag, opts || {});
    element._doc = this;
    return element;
  }
  appendChild(child) { return this.documentElement.appendChild(child); }
  getElementById(id) {
    return allDescendants(this.documentElement).find((el) => el.id === id) || null;
  }
  querySelectorAll(selector) { return querySelectorAllFrom(this, selector); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

function allDescendants(root) {
  const out = [];
  const visit = (node) => {
    for (const child of node.childNodes || []) {
      if (child.nodeType !== 1) continue;
      out.push(child);
      visit(child);
    }
  };
  visit(root);
  return out;
}

function splitSelector(selector) {
  const parts = [];
  let current = '';
  let depth = 0;
  for (const ch of selector) {
    if (ch === '[' || ch === '(') depth += 1;
    else if (ch === ']' || ch === ')') depth -= 1;
    if (ch === ',' && depth === 0) {
      parts.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function matchesSelector(el, selector) {
  selector = selector.trim();
  if (!selector) return false;
  const nots = [];
  selector = selector.replace(/:not\(([^)]*)\)/g, (_, inner) => {
    nots.push(inner.trim());
    return '';
  });
  if (nots.some((inner) => matchesSelector(el, inner))) return false;

  const tagMatch = selector.match(/^([a-zA-Z][\w-]*|\*)/);
  if (tagMatch) {
    const tag = tagMatch[1].toLowerCase();
    if (tag !== '*' && el.tagName.toLowerCase() !== tag) return false;
    selector = selector.slice(tagMatch[0].length);
  }

  const attrRe = /\[([a-zA-Z_:-][\w:-]*)(?:([~^$*|]?=)"?([^"\]]*)"?)?\]/g;
  let match;
  while ((match = attrRe.exec(selector))) {
    const name = match[1];
    const op = match[2];
    const value = match[3];
    const actual = el.getAttribute(name);
    if (actual === null) return false;
    if (op === '=' && actual !== value) return false;
    if (op === '~=') {
      const tokens = String(actual).toLowerCase().split(/\s+/);
      if (!tokens.includes(String(value).toLowerCase())) return false;
    }
    if (op === '^=' && !actual.startsWith(value)) return false;
    if (op === '$=' && !actual.endsWith(value)) return false;
    if (op === '*=' && !actual.includes(value)) return false;
    if (op === '|=' && actual !== value && !actual.startsWith(`${value}-`)) return false;
  }

  const idMatch = selector.match(/#([\w-]+)/);
  if (idMatch && el.id !== idMatch[1]) return false;
  const classMatches = selector.match(/\.([\w-]+)/g) || [];
  for (const cls of classMatches) {
    if (!el.classList.contains(cls.slice(1))) return false;
  }
  return true;
}

function querySelectorAllFrom(root, selector) {
  const trimmed = selector.trim();
  if (trimmed.startsWith(':scope')) {
    const tags = splitSelector(trimmed).map((part) =>
      part.replace(/^:scope\s*>\s*/, '').trim().toLowerCase()
    );
    return (root.childNodes || []).filter(
      (node) => node.nodeType === 1 && tags.includes(node.tagName.toLowerCase())
    );
  }
  const parts = splitSelector(trimmed);
  return allDescendants(root).filter((el) =>
    parts.some((part) => matchesSelector(el, part))
  );
}

function getStyle(el) {
  return Object.assign(
    {
      display: 'block',
      visibility: 'visible',
      opacity: '1',
      borderLeftWidth: '0px',
      borderTopWidth: '0px',
      paddingLeft: '0px',
      paddingTop: '0px',
    },
    el.style || {}
  );
}

function setupGlobals(doc, width, height) {
  const view = {
    innerWidth: width || 1280,
    innerHeight: height || 800,
    getComputedStyle: (el) => getStyle(el),
  };
  doc.defaultView = view;
  globalThis.document = doc;
  globalThis.window = view;
  globalThis.innerWidth = view.innerWidth;
  globalThis.innerHeight = view.innerHeight;
  globalThis.getComputedStyle = view.getComputedStyle;
}

function runAsset(source, args) {
  let value = eval(source);
  if (typeof value === 'function') value = value.apply(null, args || []);
  return value;
}
"""


def test_all_js_assets_exist_and_are_non_empty() -> None:
    for name in ASSET_NAMES:
        path = ASSETS / name
        assert path.is_file(), f"missing JS asset: {name}"
        assert path.read_text(encoding="utf-8").strip(), f"empty JS asset: {name}"


@requires_node
@pytest.mark.parametrize("name", ASSET_NAMES)
def test_js_assets_pass_node_check(name: str) -> None:
    if NODE is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [NODE, "--check", str(ASSETS / name)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@requires_node
def test_run_node_explicitly_decodes_utf8_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    real_run = subprocess.run
    seen_encodings: list[str | None] = []

    def checked_run(*args: Any, **kwargs: Any) -> Any:
        seen_encodings.append(kwargs.get("encoding"))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", checked_run)
    assert _run_node(r"console.log(JSON.stringify('done \u2014 ok'))") == "done \u2014 ok"
    assert seen_encodings == ["utf-8"]


@requires_node
@pytest.mark.parametrize("mode", ["temporary", "shutdown", "persistent"])
def test_viewer_done_stops_polling_only_on_shutdown(mode: str) -> None:
    script = (
        f"const mode = {json.dumps(mode)};\n"
        + r"""
const elements = {};
const window = { location: { search: '?token=test' }, addEventListener() {} };
const document = {
  addEventListener() {},
  getElementById(id) {
    return elements[id] = {
      dataset: { temporary: String(mode === 'temporary') },
      addEventListener(name, fn) { this[name] = fn; },
    };
  },
};
const timers = new Map();
function setInterval(fn, ms) { timers.set(ms, fn); return ms; }
function clearInterval(id) { timers.delete(id); }
const setTimeout = setInterval, clearTimeout = clearInterval;
let pending = { id: 'first', status: 'pending', message: 'Sign in' };
let closed = false;
const calls = [];
async function fetch(path) {
  const route = path.split('?')[0];
  calls.push(route);
  if (closed) throw new TypeError('Failed to fetch');
  if (route === '/api/state') {
    return { ok: true, json: async () => ({ connected: true, handoff: pending }) };
  }
  return { ok: route === '/api/handoff/done' };
}
"""
        + _asset("viewer.js")
        + r"""
(async function () {
  const tick = () => new Promise(resolve => setImmediate(resolve));
  await tick();
  const button = elements['handoff-done'];
  const status = () => [elements.status.textContent, elements.status.className,
                        elements.handoff.hidden, button.disabled];
  const fallback = timers.get(3000);
  if (mode !== 'persistent') elements.frame.error();
  button.click();
  await tick();
  const immediate = status();
  if (mode === 'persistent') {
    await timers.get(1500)();  // A stale response still contains the completed ID.
    const stale = status();
    elements.frame.error();
    pending = { id: 'second', status: 'pending', message: 'Confirm' };
    await timers.get(1500)();
    console.log(JSON.stringify({ immediate, stale, next: status(), polling: timers.has(150) }));
  } else {
    closed = true;
    if (mode === 'shutdown') {
      await timers.get(150)();
      await timers.get(150)();
      await timers.get(1500)();
    }
    elements.frame.error();
    fallback();
    await tick();
    console.log(JSON.stringify({ immediate, final: status(), timers: timers.size, calls }));
  }
})();
"""
    )
    result = _run_node(script)
    done = ["done \u2014 you can close this window", "status live", True, True]
    assert result["immediate"] == done
    if mode == "persistent":
        assert result["stale"] == done
        assert result["next"] == ["live", "status live", False, False]
        assert result["polling"]
    else:
        assert result["final"] == done
        assert result["timers"] == 0
        expected = ["/api/state", "/api/frame", "/api/handoff/done"]
        if mode == "shutdown":
            expected.extend(["/api/frame", "/api/state"])
        assert result["calls"] == expected


@requires_node
def test_vision_detect_webgl_and_svg_heuristics() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const single = doc.createElement('canvas', {id: 'single-canvas', "
                "className: 'single global glow', rect: {left: 10, top: 10, width: 200, "
                "height: 100}});"
            ),
            (
                "const webgl = doc.createElement('canvas', {id: 'webgl-canvas', "
                "className: 'webgl-canvas', rect: {left: 220, top: 10, width: 200, "
                "height: 100}});"
            ),
            (
                "const three = doc.createElement('canvas', {id: 'three-canvas', "
                "attributes: {'data-engine': 'three.js'}, rect: {left: 430, top: 10, "
                "width: 200, height: 100}});"
            ),
            (
                "const icon = doc.createElement('svg', {id: 'icon', rect: {left: 10, "
                "top: 200, width: 140, height: 100}});"
            ),
            "for (let i = 0; i < 15; i += 1) icon.appendChild(doc.createElement('path'));",
            (
                "const diagram = doc.createElement('svg', {id: 'diagram', rect: {left: 200, "
                "top: 200, width: 400, height: 300}});"
            ),
            "for (let i = 0; i < 15; i += 1) diagram.appendChild(doc.createElement('path'));",
            "doc.body.appendChild(single);",
            "doc.body.appendChild(webgl);",
            "doc.body.appendChild(three);",
            "doc.body.appendChild(icon);",
            "doc.body.appendChild(diagram);",
            "setupGlobals(doc);",
            f"const result = runAsset({json.dumps(_asset('vision_detect.js'))});",
            "console.log(JSON.stringify(result));",
        ]
    )
    results = _run_node(script)
    by_label = {item["label"]: item for item in results}
    assert by_label["single-canvas"]["webgl"] is False
    assert by_label["webgl-canvas"]["webgl"] is True
    assert by_label["three-canvas"]["webgl"] is True
    assert "icon" not in by_label
    assert by_label["diagram"]["tag"] == "svg"
    assert [item["tag"] for item in results].count("svg") == 1


@requires_node
def test_text_markdown_tables_lists_links_and_hidden_nodes() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            "const table = doc.createElement('table');",
            "const head = doc.createElement('tr');",
            "const th1 = doc.createElement('th');",
            "th1.appendChild(new FakeText('Name'));",
            "const th2 = doc.createElement('th');",
            "th2.appendChild(new FakeText('Value'));",
            "head.appendChild(th1); head.appendChild(th2); table.appendChild(head);",
            "const row = doc.createElement('tr');",
            "const td1 = doc.createElement('td');",
            "td1.appendChild(new FakeText('Alpha'));",
            "const td2 = doc.createElement('td');",
            "td2.appendChild(new FakeText('1'));",
            "row.appendChild(td1); row.appendChild(td2); table.appendChild(row);",
            "const list = doc.createElement('ul');",
            "const first = doc.createElement('li');",
            "first.appendChild(new FakeText('One'));",
            "const nested = doc.createElement('ul');",
            "const nestedItem = doc.createElement('li');",
            "nestedItem.appendChild(new FakeText('Nested'));",
            "nested.appendChild(nestedItem); first.appendChild(nested);",
            "const second = doc.createElement('li');",
            "second.appendChild(new FakeText('Two'));",
            "list.appendChild(first); list.appendChild(second);",
            ("const link = doc.createElement('a', {attributes: {href: 'https://example.com/'}});"),
            "link.appendChild(new FakeText('Go '));",
            "const image = doc.createElement('img', {attributes: {alt: 'Home'}});",
            "link.appendChild(image);",
            ("const hidden = doc.createElement('div', {style: {opacity: '0'}});"),
            "hidden.appendChild(new FakeText('SECRET'));",
            "doc.body.appendChild(table);",
            "doc.body.appendChild(list);",
            "doc.body.appendChild(link);",
            "doc.body.appendChild(hidden);",
            "setupGlobals(doc);",
            (f"const result = runAsset({json.dumps(_asset('text_markdown.js'))}, [null]);"),
            "console.log(JSON.stringify(result));",
        ]
    )
    text = _run_node(script)
    assert "| Name | Value |" in text
    assert "| --- | --- |" in text
    assert "\n  - Nested" in text
    assert "[Go Home](https://example.com/)" in text
    assert "SECRET" not in text


@requires_node
def test_text_markdown_supports_shadow_pierce_selector() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            "const outside = doc.createElement('p');",
            "outside.appendChild(new FakeText('Outside text'));",
            "const host = doc.createElement('div', {id: 'host'});",
            "const shadow = new FakeShadowRoot(host);",
            "host.shadowRoot = shadow;",
            "const panel = doc.createElement('section', {className: 'panel'});",
            "const h2 = doc.createElement('h2');",
            "h2.appendChild(new FakeText('Shadow Section'));",
            "panel.appendChild(h2);",
            "shadow.appendChild(panel);",
            "doc.body.appendChild(outside);",
            "doc.body.appendChild(host);",
            "setupGlobals(doc);",
            (
                f"const result = runAsset({json.dumps(_asset('text_markdown.js'))}, "
                "['#host >>> .panel']);"
            ),
            "console.log(JSON.stringify(result));",
        ]
    )
    text = _run_node(script)
    assert text == "## Shadow Section"


@requires_node
def test_auth_probe_shadow_iframe_otp_and_honeypots() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const form = doc.createElement('form', {rect: {left: 100, top: 100, "
                "width: 300, height: 200}});"
            ),
            "form.appendChild(new FakeText('Sign in'));",
            (
                "const password = doc.createElement('input', {attributes: {type: 'password'}, "
                "rect: {left: 120, top: 120, width: 200, height: 30}});"
            ),
            (
                "const otp = doc.createElement('input', {attributes: "
                "{autocomplete: 'one-time-code'}, rect: {left: 120, top: 170, width: 200, "
                "height: 30}});"
            ),
            ("const hiddenWrap = doc.createElement('div', {style: {opacity: '0'}});"),
            (
                "const hiddenPassword = doc.createElement('input', {attributes: "
                "{type: 'password'}, rect: {left: 120, top: 210, width: 200, height: 30}});"
            ),
            "hiddenWrap.appendChild(hiddenPassword); form.appendChild(hiddenWrap);",
            (
                "const offscreen = doc.createElement('input', {attributes: {type: 'password'}, "
                "rect: {left: -5000, top: -5000, width: 100, height: 30}});"
            ),
            "form.appendChild(password); form.appendChild(otp); form.appendChild(offscreen);",
            "doc.body.appendChild(form);",
            "const host = doc.createElement('div');",
            "doc.body.appendChild(host);",
            "const shadow = new FakeShadowRoot(host);",
            "host.shadowRoot = shadow;",
            (
                "const shadowOtp = doc.createElement('input', {id: 'otp-code', attributes: "
                "{inputmode: 'numeric', maxlength: '6'}, rect: {left: 500, top: 200, "
                "width: 60, height: 40}});"
            ),
            "shadow.appendChild(shadowOtp);",
            "const frameDoc = new FakeDocument();",
            (
                "const framePassword = frameDoc.createElement('input', {attributes: "
                "{type: 'password'}, rect: {left: 10, top: 10, width: 200, height: 30}});"
            ),
            "frameDoc.body.appendChild(framePassword);",
            (
                "const frame = doc.createElement('iframe', {rect: {left: 600, top: 300, "
                "width: 400, height: 300}});"
            ),
            "frame.contentDocument = frameDoc;",
            "doc.body.appendChild(frame);",
            "setupGlobals(doc, 1280, 800);",
            "frameDoc.defaultView = doc.defaultView;",
            f"const result = runAsset({json.dumps(_asset('auth_probe.js'))});",
            "console.log(JSON.stringify(result));",
        ]
    )
    result = _run_node(script)
    assert result["password_fields"] == 2
    assert result["otp_fields"] == 2
    assert result["form_in_viewport"] is True
    assert result["text_length"] > 0


@requires_node
def test_som_inject_budget_dedupe_and_generic_wrappers() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const rects = [{left: 10, top: 10, width: 80, height: 30}, "
                "{left: 110, top: 10, width: 80, height: 30}, "
                "{left: 210, top: 10, width: 80, height: 30}, "
                "{left: 310, top: 10, width: 80, height: 30}];"
            ),
            (
                "rects.forEach((rect, idx) => { const button = doc.createElement('button', "
                "{id: `b${idx}`, rect}); button.appendChild(new FakeText(`B${idx}`)); "
                "doc.body.appendChild(button); });"
            ),
            (
                "const wrapper = doc.createElement('div', {attributes: {tabindex: '0'}, "
                "rect: {left: 20, top: 200, width: 100, height: 40}});"
            ),
            (
                "const inner = doc.createElement('button', {id: 'inside', "
                "rect: {left: 20, top: 200, width: 100, height: 40}});"
            ),
            "wrapper.appendChild(inner); doc.body.appendChild(wrapper);",
            (
                "const duplicate = doc.createElement('canvas', {id: 'duplicate', "
                "rect: {left: 10, top: 10, width: 80, height: 30}});"
            ),
            (
                "const chart = doc.createElement('canvas', {id: 'chart', "
                "rect: {left: 300, top: 300, width: 200, height: 100}});"
            ),
            "doc.body.appendChild(duplicate); doc.body.appendChild(chart);",
            "setupGlobals(doc);",
            f"const inject = eval({json.dumps(_asset('som_inject.js'))});",
            "const budgeted = inject(2);",
            "const full = inject(10);",
            "console.log(JSON.stringify({budgeted, full}));",
        ]
    )
    result = _run_node(script)
    assert len(result["budgeted"]) == 2
    assert [item["ref"] for item in result["budgeted"]] == ["m1", "m2"]
    assert len(result["full"]) <= 10
    assert all(item["ref"] != "m0" for item in result["full"])
    canvas_items = [item for item in result["full"] if item["tag"] == "canvas"]
    assert len(canvas_items) == 1
    assert canvas_items[0]["name"] == "chart"
    assert not any(item["tag"] == "div" and item["role"] == "div" for item in result["full"])


@requires_node
def test_som_cleanup_removes_duplicate_overlays_without_throwing() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            ("const first = doc.createElement('div', {id: '__chrome_cdp_som_overlay__'});"),
            ("const second = doc.createElement('div', {id: '__chrome_cdp_som_overlay__'});"),
            "doc.documentElement.appendChild(first);",
            "doc.documentElement.appendChild(second);",
            "setupGlobals(doc);",
            f"const cleaned = runAsset({json.dumps(_asset('som_cleanup.js'))});",
            f"const again = runAsset({json.dumps(_asset('som_cleanup.js'))});",
            ("const remaining = doc.querySelectorAll('#__chrome_cdp_som_overlay__').length;"),
            "console.log(JSON.stringify({cleaned, again, remaining}));",
        ]
    )
    result = _run_node(script)
    assert result == {"cleaned": True, "again": False, "remaining": 0}


@requires_node
def test_som_inject_includes_pointer_divs_and_iframe_offset() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const btn = doc.createElement('button', {id: 'b1', "
                "style: {cursor: 'pointer'}, rect: {left: 10, top: 10, width: 80, height: 30}});"
            ),
            (
                "const innerSpan = doc.createElement('span', {id: 'sp', "
                "style: {cursor: 'pointer'}, rect: {left: 15, top: 15, width: 40, height: 15}});"
            ),
            "innerSpan.appendChild(new FakeText('Save'));",
            "btn.appendChild(innerSpan);",
            (
                "const card = doc.createElement('div', {id: 'card', "
                "style: {cursor: 'pointer'}, rect: {left: 10, top: 80, width: 140, height: 40}});"
            ),
            "card.appendChild(new FakeText('Open Card'));",
            "const frameDoc = new FakeDocument();",
            (
                "const frameBtn = frameDoc.createElement('button', {id: 'fbtn', "
                "rect: {left: 10, top: 20, width: 60, height: 24}});"
            ),
            "frameBtn.appendChild(new FakeText('In Frame'));",
            "frameDoc.body.appendChild(frameBtn);",
            (
                "const frame = doc.createElement('iframe', {"
                "style: {borderLeftWidth: '4px', borderTopWidth: '6px', "
                "paddingLeft: '2px', paddingTop: '3px'}, "
                "rect: {left: 200, top: 100, width: 300, height: 200}});"
            ),
            "frame.contentDocument = frameDoc;",
            "doc.body.appendChild(btn); doc.body.appendChild(card); doc.body.appendChild(frame);",
            "setupGlobals(doc);",
            "frameDoc.defaultView = doc.defaultView;",
            f"const inject = eval({json.dumps(_asset('som_inject.js'))});",
            "const marks = inject(20);",
            "console.log(JSON.stringify(marks));",
        ]
    )
    marks = _run_node(script)
    by_name = {m["name"]: m for m in marks}
    assert "Open Card" in by_name
    assert by_name["Open Card"]["role"] == "clickable"
    # Inherited pointer span inside <button> must not duplicate <button>.
    assert [m for m in marks if m["name"] == "Save"] == [by_name["Save"]]
    assert by_name["In Frame"]["x"] == 216
    assert by_name["In Frame"]["y"] == 129


@requires_node
def test_page_hooks_buffers_console_and_fetch_idempotently() -> None:
    script = "\n".join(
        [
            "const listeners = {};",
            "const logs = [];",
            "globalThis.location = { href: 'https://hooks.local/' };",
            "globalThis.performance = { now: () => 10 };",
            "globalThis.console = { log: (...a) => logs.push(a), info: () => {}, "
            "warn: () => {}, error: () => {}, debug: () => {} };",
            "globalThis.window = {",
            "  addEventListener: (ev, cb) => { (listeners[ev] = listeners[ev] || []).push(cb); },",
            "  fetch: async () => ({ status: 201, ok: true }),",
            "};",
            "globalThis.console.log.__proto__ = Function.prototype;",
            "globalThis.XMLHttpRequest = function() {};",
            "globalThis.XMLHttpRequest.prototype = { open() {}, send() {} };",
            f"eval({json.dumps(_asset('page_hooks.js'))});",
            # Second eval must be a no-op via __chrome_cdp_hooks_installed.
            f"eval({json.dumps(_asset('page_hooks.js'))});",
            "console.log('hello', {a: 1});",
            "(async () => {",
            "  await window.fetch('https://hooks.local/api', { method: 'post' });",
            "  listeners.error[0]({ message: 'boom', filename: 'a.js', lineno: 9 });",
            "  process.stdout.write(JSON.stringify({",
            "    c: window.__chrome_cdp_console,",
            "    n: window.__chrome_cdp_net,",
            "    passthru: logs.length,",
            "  }));",
            "})();",
        ]
    )
    res = _run_node(script)
    assert res["passthru"] == 1
    assert [entry["text"] for entry in res["c"]] == ['hello {"a":1}', "boom"]
    assert res["n"][0]["method"] == "POST"
    assert res["n"][0]["status"] == 201


@requires_node
def test_hit_test_detects_off_viewport_occluded_and_ok_targets() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const okBtn = doc.createElement('button', {id: 'ok', "
                "rect: {left: 10, top: 10, width: 40, height: 20}});"
            ),
            (
                "const offBtn = doc.createElement('button', {id: 'off', "
                "rect: {left: 5000, top: 10, width: 40, height: 20}});"
            ),
            (
                "const zeroBtn = doc.createElement('button', {id: 'zero', "
                "rect: {left: 10, top: 10, width: 0, height: 0}});"
            ),
            (
                "const modal = doc.createElement('div', {id: 'modal', className: 'overlay', "
                "rect: {left: 0, top: 0, width: 200, height: 200}});"
            ),
            (
                "doc.body.appendChild(okBtn); doc.body.appendChild(offBtn); "
                "doc.body.appendChild(zeroBtn); doc.body.appendChild(modal);"
            ),
            "setupGlobals(doc, 1280, 800);",
            "let hitTarget = okBtn;",
            "doc.elementFromPoint = () => hitTarget;",
            f"eval({json.dumps(_asset('hit_test.js'))});",
            "const okRes = validateHitTarget.call(okBtn);",
            "hitTarget = modal;",
            "const occRes = validateHitTarget.call(okBtn);",
            "const offRes = validateHitTarget.call(offBtn);",
            "const zeroRes = validateHitTarget.call(zeroBtn);",
            "console.log(JSON.stringify({okRes, occRes, offRes, zeroRes}));",
        ]
    )
    res = _run_node(script)
    assert res["okRes"]["ok"] is True
    assert res["occRes"]["kind"] == "occluded" and "div#modal.overlay" in res["occRes"]["occluder"]
    assert res["offRes"]["kind"] == "off-viewport"
    assert res["zeroRes"]["kind"] == "zero-size"


@requires_node
def test_hit_test_includes_ancestor_context_for_bare_tag_occluder() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const btn = doc.createElement('button', {id: 'behind', "
                "rect: {left: 10, top: 10, width: 40, height: 20}});"
            ),
            (
                "const modal = doc.createElement('div', {id: 'modal', className: 'modal-body', "
                "rect: {left: 0, top: 0, width: 200, height: 200}});"
            ),
            (
                "const para = doc.createElement('p', "
                "{rect: {left: 0, top: 0, width: 200, height: 100}});"
            ),
            "modal.appendChild(para);",
            "doc.body.appendChild(btn);",
            "doc.body.appendChild(modal);",
            "setupGlobals(doc, 1280, 800);",
            "doc.elementFromPoint = () => para;",
            f"eval({json.dumps(_asset('hit_test.js'))});",
            "const res = validateHitTarget.call(btn);",
            "console.log(JSON.stringify(res));",
        ]
    )
    res = _run_node(script)
    assert res["kind"] == "occluded"
    assert res["occluder"] == "div#modal.modal-body > p"


@requires_node
def test_hit_test_falls_back_to_exposed_subrect_for_sticky_bar_and_wrapped_link() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const doc = new FakeDocument();",
            (
                "const sticky = doc.createElement('header', {id: 'topbar', "
                "rect: {left: 0, top: 0, width: 1280, height: 34}});"
            ),
            (
                "const partialBtn = doc.createElement('button', {id: 'partial', "
                "rect: {left: 20, top: 16, width: 80, height: 32}});"
            ),
            (
                "const other = doc.createElement('span', {id: 'between', "
                "rect: {left: 200, top: 100, width: 300, height: 40}});"
            ),
            (
                "const wrappedLink = doc.createElement('a', {id: 'wrap', "
                "rect: {left: 40, top: 100, width: 720, height: 40}});"
            ),
            "wrappedLink.getClientRects = () => [",
            "  {left: 660, top: 100, width: 100, height: 18},",
            "  {left: 40, top: 122, width: 110, height: 18},",
            "];",
            "doc.body.appendChild(sticky);",
            "doc.body.appendChild(partialBtn);",
            "doc.body.appendChild(other);",
            "other.appendChild(wrappedLink);",
            "setupGlobals(doc, 1280, 800);",
            "doc.elementFromPoint = (px, py) => {",
            "  if (py < 34) return sticky;",
            "  if (px >= 20 && px <= 100 && py >= 34 && py <= 48) return partialBtn;",
            "  if (px >= 660 && px <= 760 && py >= 100 && py <= 118) return wrappedLink;",
            "  if (px >= 40 && px <= 150 && py >= 122 && py <= 140) return wrappedLink;",
            "  return other;",
            "};",
            f"eval({json.dumps(_asset('hit_test.js'))});",
            "const partialRes = validateHitTarget.call(partialBtn);",
            "const wrapRes = validateHitTarget.call(wrappedLink);",
            "console.log(JSON.stringify({partialRes, wrapRes}));",
        ]
    )
    res = _run_node(script)
    assert res["partialRes"]["ok"] is True
    assert res["partialRes"]["fallback"] is True
    assert 34 <= res["partialRes"]["y"] <= 48
    assert res["wrapRes"]["ok"] is True
    assert res["wrapRes"]["fallback"] is True
    assert (660 <= res["wrapRes"]["x"] <= 760) or (40 <= res["wrapRes"]["x"] <= 150)


@requires_node
def test_page_hooks_tracks_inflight_fetch_and_xhr_without_duplicate_xhr_logs() -> None:
    script = "\n".join(
        [
            "globalThis.location = { href: 'https://hooks.local/' };",
            "globalThis.performance = { now: () => 25 };",
            "globalThis.console = { log: () => {}, info: () => {}, warn: () => {}, "
            "error: () => {}, debug: () => {} };",
            "let resolveFetch;",
            "globalThis.window = {",
            "  addEventListener: () => {},",
            "  fetch: () => new Promise((res) => { resolveFetch = res; }),",
            "};",
            "class FakeXHR {",
            "  constructor() { this._ls = []; this.status = 200; }",
            "  open() {}",
            "  send() {}",
            "  addEventListener(ev, cb, opts) {",
            "    this._ls.push({ev, cb, once: !!(opts && opts.once)});",
            "  }",
            "  finish(status) {",
            "    this.status = status;",
            "    const list = this._ls.slice();",
            "    this._ls = list.filter((item) => !item.once);",
            "    for (const item of list) item.cb();",
            "  }",
            "}",
            "globalThis.XMLHttpRequest = FakeXHR;",
            f"eval({json.dumps(_asset('page_hooks.js'))});",
            "(async () => {",
            "  const p = window.fetch('https://hooks.local/slow');",
            "  const duringFetch = window.__chrome_cdp_inflight;",
            "  const xhr = new XMLHttpRequest();",
            "  xhr.open('POST', 'https://hooks.local/xhr');",
            "  xhr.send();",
            "  const duringBoth = window.__chrome_cdp_inflight;",
            "  xhr.finish(204);",
            "  const afterXhr = window.__chrome_cdp_inflight;",
            "  xhr.open('PUT', 'https://hooks.local/xhr2');",
            "  xhr.send();",
            "  xhr.finish(200);",
            "  resolveFetch({ status: 200, ok: true });",
            "  await p;",
            "  const afterAll = window.__chrome_cdp_inflight;",
            "  process.stdout.write(JSON.stringify({",
            "    duringFetch, duringBoth, afterXhr, afterAll,",
            "    netCount: window.__chrome_cdp_net.length,",
            "  }));",
            "})();",
        ]
    )
    res = _run_node(script)
    assert res["duringFetch"] == 1
    assert res["duringBoth"] == 2
    assert res["afterXhr"] == 1
    assert res["afterAll"] == 0
    assert res["netCount"] == 3


@requires_node
def test_page_hooks_captures_failed_resource_loads_in_net_log() -> None:
    script = "\n".join(
        [
            "const captureListeners = {};",
            "globalThis.location = { href: 'https://hooks.local/' };",
            "globalThis.performance = { now: () => 10 };",
            "globalThis.console = { log: () => {}, info: () => {}, warn: () => {}, "
            "error: () => {}, debug: () => {} };",
            "globalThis.window = {",
            "  addEventListener: (ev, cb, cap) => {",
            "    const key = ev + ':' + Boolean(cap);",
            "    (captureListeners[key] = captureListeners[key] || []).push(cb);",
            "  },",
            "};",
            "globalThis.XMLHttpRequest = function() {};",
            "globalThis.XMLHttpRequest.prototype = { open() {}, send() {} };",
            f"eval({json.dumps(_asset('page_hooks.js'))});",
            "captureListeners['error:true'][0]({",
            "  target: { tagName: 'IMG', src: 'https://hooks.local/missing.png' }",
            "});",
            "process.stdout.write(JSON.stringify({",
            "  n: window.__chrome_cdp_net,",
            "  c: window.__chrome_cdp_console,",
            "}));",
        ]
    )
    res = _run_node(script)
    assert len(res["n"]) == 1
    assert res["n"][0]["url"] == "https://hooks.local/missing.png"
    assert res["n"][0]["type"] == "img"
    assert res["n"][0]["failed"] is True
    assert res["c"] == []


@requires_node
def test_scroll_text_prefers_deepest_visible_match_and_pierces_shadow_and_iframe() -> None:
    script = "\n".join(
        [
            JS_HARNESS,
            "const scrolled = [];",
            (
                "FakeElement.prototype.scrollIntoView = function(opts) {"
                " scrolled.push({id: this.id, opts}); };"
            ),
            "const doc = new FakeDocument();",
            (
                "const sec = doc.createElement('section', "
                "{id: 'sec', rect: {left:0, top:0, width:400, height:300}});"
            ),
            (
                "const h2 = doc.createElement('h2', "
                "{id: 'heading', rect: {left:0, top:50, width:200, height:30}});"
            ),
            "h2.appendChild(new FakeText('Social preview'));",
            (
                "const hidden = doc.createElement('div', "
                "{id: 'hidden', style: {display: 'none'}, "
                "rect: {left:0, top:0, width:100, height:20}});"
            ),
            "hidden.appendChild(new FakeText('Social preview'));",
            "sec.appendChild(h2); sec.appendChild(hidden); doc.body.appendChild(sec);",
            (
                "const host = doc.createElement('div', "
                "{id: 'host', rect: {left:0, top:200, width:200, height:40}});"
            ),
            "const sr = new FakeShadowRoot(host);",
            "host.shadowRoot = sr;",
            (
                "const sEl = doc.createElement('span', "
                "{id: 'shadow-item', rect: {left:0, top:200, width:100, height:20}});"
            ),
            "sEl.appendChild(new FakeText('Shadow Target'));",
            "sr.appendChild(sEl);",
            (
                "Object.defineProperty(sr, 'children', "
                "{ get() { return this.childNodes.filter((n) => n.nodeType === 1); } });"
            ),
            "doc.body.appendChild(host);",
            "const childDoc = new FakeDocument();",
            (
                "const inFrame = childDoc.createElement('p', "
                "{id: 'frame-text', rect: {left:0, top:0, width:120, height:20}});"
            ),
            "inFrame.appendChild(new FakeText('Inside Frame Text'));",
            "childDoc.body.appendChild(inFrame);",
            (
                "const iframe = doc.createElement('iframe', "
                "{id: 'child-frame', rect: {left:0, top:400, width:300, height:150}});"
            ),
            "iframe.contentDocument = childDoc;",
            "iframe.contentWindow = { getComputedStyle: getStyle };",
            "doc.body.appendChild(iframe);",
            "setupGlobals(doc, 1280, 800);",
            f"const fn = eval({json.dumps(_asset('scroll_text.js'))});",
            "const r1 = fn('Social preview');",
            "const r2 = fn('shadow target');",
            "const r3 = fn('Inside Frame');",
            "const r4 = fn('Does Not Exist');",
            "const r5 = fn('   ');",
            "console.log(JSON.stringify({r1, r2, r3, r4, r5, scrolled}));",
        ]
    )
    res = _run_node(script)
    assert res["r1"] == {"ok": True, "tag": "h2", "text": "Social preview"}
    assert res["r2"] == {"ok": True, "tag": "span", "text": "Shadow Target"}
    assert res["r3"] == {"ok": True, "tag": "p", "text": "Inside Frame Text"}
    assert res["r4"] == {"ok": False, "reason": "not-found"}
    assert res["r5"] == {"ok": False, "reason": "empty"}
    ids = [item["id"] for item in res["scrolled"]]
    assert ids == ["heading", "shadow-item", "child-frame", "frame-text"]
