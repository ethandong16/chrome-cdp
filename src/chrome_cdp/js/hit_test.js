function validateHitTarget(allowLabel) {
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
    // Only a label's non-interactive content forwards a primary click to its control.
    if (allowLabel && !el.matches(':disabled')) {
      const owner = hit.closest('label, a[href], button, input, select, textarea, summary, '
        + 'audio[controls], video[controls], [contenteditable]');
      if (owner?.control === el) return { ok: true, x: x, y: y };
    }
    const describeNode = (node) => {
      const tag = (node.tagName || '').toLowerCase();
      const id = node.id ? '#' + node.id : '';
      const clsText = typeof node.className === 'string' ? node.className.trim() : '';
      const cls = clsText ? '.' + clsText.split(/\s+/).join('.') : '';
      return tag + id + cls;
    };
    let occluder = describeNode(hit);
    if (!hit.id && !(typeof hit.className === 'string' && hit.className.trim())) {
      let anc = hit.parentElement;
      for (let step = 0; step < 3 && anc; step += 1) {
        const hasCls = typeof anc.className === 'string' && anc.className.trim();
        const role = typeof anc.getAttribute === 'function' ? anc.getAttribute('role') : '';
        if (anc.id || hasCls || role) {
          let ancDesc = describeNode(anc);
          if (!anc.id && !hasCls && role) ancDesc += '[role="' + role + '"]';
          occluder = ancDesc + ' > ' + occluder;
          break;
        }
        anc = anc.parentElement;
      }
    }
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
