(() => {
  const results = [];
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 800;
  const seen = new Set();

  function walk(root, inShadow, ox, oy, depth) {
    if (!root || !root.querySelectorAll || depth > 4 || results.length >= 20) return;
    const els = root.querySelectorAll('canvas, svg, iframe, video');
    for (const el of els) {
      if (results.length >= 20) return;
      if (seen.has(el)) continue;
      seen.add(el);
      const rect = el.getBoundingClientRect();
      const left = ox + rect.left;
      const top = oy + rect.top;
      if (rect.width < 120 || rect.height < 80) continue;
      if (top + rect.height < 0 || left + rect.width < 0 || top > vh * 3 || left > vw * 2) continue;
      const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
      const style = win.getComputedStyle(el);
      if (
        style.display === 'none' ||
        style.visibility === 'hidden' ||
        parseFloat(style.opacity || '1') === 0
      ) continue;
      const tag = el.tagName.toLowerCase();
      if (tag === 'svg') {
        const primSel = 'path, circle, rect, polygon, line, polyline, ellipse, text';
        const prims = el.querySelectorAll(primSel).length;
        if (prims < 12) continue;
      }
      if (tag === 'iframe') {
        let childDoc = null;
        try {
          if (el.contentDocument && el.contentDocument.body) childDoc = el.contentDocument;
        } catch (_) {
          childDoc = null;
        }
        if (childDoc) {
          walk(childDoc, inShadow, left, top, depth + 1);
          continue;
        }
      }
      let webgl = false;
      if (tag === 'canvas') {
        const hintSrc = el.getAttribute('data-engine') || el.className || el.id || '';
        const attrHint = hintSrc.toString().toLowerCase();
        if (attrHint.includes('webgl') || attrHint.includes('three') || attrHint.includes('gl')) {
          webgl = true;
        }
      }
      const label = (
        el.getAttribute('aria-label') ||
        el.getAttribute('title') ||
        el.getAttribute('alt') ||
        el.id ||
        ''
      ).trim().slice(0, 60);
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
        if (results.length >= 20) return;
      }
    }
  }
  walk(document, false, 0, 0, 0);
  return results;
})()
