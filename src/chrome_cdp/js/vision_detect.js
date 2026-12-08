(() => {
  const results = [];
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 800;
  const seen = new Set();
  const MAX_RESULTS = 20;
  const WEBGL_TOKENS = new Set([
    'webgl',
    'webgl2',
    'three',
    'threejs',
    'babylon',
    'babylonjs',
    'pixi',
    'pixijs',
    'phaser',
    'playcanvas',
    'unity',
    'unitywebgl',
  ]);

  function tokens(value) {
    return String(value || '')
      .toLowerCase()
      .split(/[^a-z0-9]+/)
      .filter(Boolean);
  }

  function hasWebglToken(value) {
    return tokens(value).some((token) => WEBGL_TOKENS.has(token));
  }

  function canvasIsWebgl(el) {
    for (const attr of [
      'data-engine',
      'data-renderer',
      'data-graphics',
      'data-canvas-type',
    ]) {
      if (hasWebglToken(el.getAttribute(attr))) return true;
    }
    const marker = el.getAttribute('data-webgl');
    if (marker !== null && !/^(false|0|no)$/i.test(marker.trim())) return true;
    return hasWebglToken(`${el.id || ''} ${el.className || ''}`);
  }

  function svgIsDecorative(el, rect) {
    if (el.getAttribute('aria-hidden') === 'true') return true;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'presentation' || role === 'none') return true;
    const prims = el.querySelectorAll(
      'path, circle, rect, polygon, line, polyline, ellipse, text'
    ).length;
    if (prims < 12) return true;
    // Small icon-like or decorative SVGs are not useful vision regions.
    const area = rect.width * rect.height;
    return rect.width < 160 || rect.height < 120 || area < 24000;
  }

  function iframeContentOffset(el, win) {
    let borderLeft = el.clientLeft || 0;
    let borderTop = el.clientTop || 0;
    let padLeft = 0;
    let padTop = 0;
    try {
      const style = win.getComputedStyle(el);
      const bLeft = parseFloat(style.borderLeftWidth);
      const bTop = parseFloat(style.borderTopWidth);
      if (!Number.isNaN(bLeft)) borderLeft = Math.max(borderLeft, bLeft);
      if (!Number.isNaN(bTop)) borderTop = Math.max(borderTop, bTop);
      padLeft = parseFloat(style.paddingLeft) || 0;
      padTop = parseFloat(style.paddingTop) || 0;
    } catch (_) {
      // Fall back to clientLeft/clientTop when computed styles are unavailable.
    }
    return { x: borderLeft + padLeft, y: borderTop + padTop };
  }

  function walk(root, inShadow, ox, oy, depth) {
    if (!root || !root.querySelectorAll || depth > 4 || results.length >= MAX_RESULTS) return;
    const els = root.querySelectorAll('canvas, svg, iframe, video');
    for (const el of els) {
      if (results.length >= MAX_RESULTS) return;
      if (seen.has(el)) continue;
      seen.add(el);
      const rect = el.getBoundingClientRect();
      const left = ox + rect.left;
      const top = oy + rect.top;
      if (rect.width < 120 || rect.height < 80) continue;
      if (top + rect.height < 0 || left + rect.width < 0 || top > vh * 3 || left > vw * 2) {
        continue;
      }
      const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
      const style = win.getComputedStyle(el);
      if (
        style.display === 'none' ||
        style.visibility === 'hidden' ||
        parseFloat(style.opacity || '1') === 0
      ) {
        continue;
      }
      const tag = el.tagName.toLowerCase();
      if (tag === 'svg' && svgIsDecorative(el, rect)) continue;
      if (tag === 'iframe') {
        let childDoc = null;
        try {
          if (el.contentDocument && el.contentDocument.body) childDoc = el.contentDocument;
        } catch (_) {
          childDoc = null;
        }
        if (childDoc) {
          const offset = iframeContentOffset(el, win);
          walk(childDoc, inShadow, left + offset.x, top + offset.y, depth + 1);
          continue;
        }
      }
      const webgl = tag === 'canvas' ? canvasIsWebgl(el) : false;
      const label = (
        el.getAttribute('aria-label') ||
        el.getAttribute('title') ||
        el.getAttribute('alt') ||
        el.id ||
        ''
      )
        .trim()
        .slice(0, 60);
      results.push({
        tag,
        label,
        x: Math.round(left * 10) / 10,
        y: Math.round(top * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10,
        webgl,
        in_shadow: inShadow,
      });
    }
    for (const host of root.querySelectorAll('*')) {
      if (host.shadowRoot) {
        walk(host.shadowRoot, true, ox, oy, depth + 1);
        if (results.length >= MAX_RESULTS) return;
      }
    }
  }

  walk(document, false, 0, 0, 0);
  return results;
})()
