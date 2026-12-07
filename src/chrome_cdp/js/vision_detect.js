(() => {
  const results = [];
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 800;
  const seen = new Set();

  function walk(root, inShadow) {
    if (!root || !root.querySelectorAll) return;
    const els = root.querySelectorAll('canvas, svg, iframe, video');
    for (const el of els) {
      if (seen.has(el)) continue;
      seen.add(el);
      const rect = el.getBoundingClientRect();
      if (rect.width < 120 || rect.height < 80) continue;
      if (rect.bottom < 0 || rect.right < 0 || rect.top > vh * 3 || rect.left > vw * 2) continue;
      const style = window.getComputedStyle(el);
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
        let sameOrigin = false;
        try {
          sameOrigin = Boolean(el.contentDocument && el.contentDocument.body);
        } catch (_) {
          sameOrigin = false;
        }
        if (sameOrigin) continue;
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
        x: Math.round(rect.left * 10) / 10,
        y: Math.round(rect.top * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10,
        webgl,
        in_shadow: inShadow,
      });
      if (results.length >= 20) return;
    }
    for (const host of root.querySelectorAll('*')) {
      if (host.shadowRoot) {
        walk(host.shadowRoot, true);
        if (results.length >= 20) return;
      }
    }
  }
  walk(document, false);
  return results;
})()
