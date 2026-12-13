function validateHitTarget() {
  const el = this.nodeType === 3 ? this.parentElement : this;
  if (!el || !el.getBoundingClientRect) {
    return { ok: false, kind: 'invalid', reason: 'target is not a DOM element' };
  }
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) {
    return { ok: false, kind: 'zero-size', reason: 'target has zero size' };
  }
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  if (!vw || !vh || x < 0 || y < 0 || x >= vw || y >= vh) {
    return {
      ok: false,
      kind: 'off-viewport',
      x: x,
      y: y,
      viewport: { width: vw, height: vh },
      reason: 'target center is outside the viewport',
    };
  }
  const deepHit = (root) => {
    const hit = root ? root.elementFromPoint(x, y) : null;
    if (hit && hit.shadowRoot) {
      const inner = deepHit(hit.shadowRoot);
      if (inner) return inner;
    }
    return hit;
  };
  const hit = deepHit(document);
  if (!hit) {
    return {
      ok: false,
      kind: 'not-hit-testable',
      x: x,
      y: y,
      reason: 'no element at the target point',
    };
  }
  const within = (node, ancestor) => {
    let n = node;
    while (n) {
      if (n === ancestor) return true;
      n = n.parentNode || (n.getRootNode ? n.getRootNode().host : null);
    }
    return false;
  };
  if (!within(hit, el) && !within(el, hit)) {
    const tag = (hit.tagName || '').toLowerCase();
    const id = hit.id ? '#' + hit.id : '';
    const clsText = typeof hit.className === 'string' ? hit.className.trim() : '';
    const cls = clsText ? '.' + clsText.replaceAll(' ', '.') : '';
    const occluder = tag + id + cls;
    return {
      ok: false,
      kind: 'occluded',
      x: x,
      y: y,
      occluder: occluder,
      reason: 'target is covered by ' + occluder,
    };
  }
  return { ok: true, x: x, y: y };
}
