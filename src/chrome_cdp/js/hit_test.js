function validateHitTarget(allowLabel) {
  const el = this.nodeType === 3 ? this.parentElement : this;
  if (!el || !el.getBoundingClientRect) {
    return { ok: false, kind: 'invalid', reason: 'target is not a DOM element' };
  }
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) {
    return { ok: false, kind: 'zero-size', reason: 'target has zero size' };
  }
  const cx = r.left + r.width / 2;
  const cy = r.top + r.height / 2;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;

  const rawRects = typeof el.getClientRects === 'function' ? Array.from(el.getClientRects()) : [];
  const rects = rawRects.filter((box) => box && box.width > 0 && box.height > 0);
  if (!rects.length) rects.push(r);

  const visibleBoxes = [];
  if (vw > 0 && vh > 0) {
    for (const box of rects) {
      const left = Math.max(0, box.left);
      const top = Math.max(0, box.top);
      const right = Math.min(vw, box.left + box.width);
      const bottom = Math.min(vh, box.top + box.height);
      if (right - left >= 1 && bottom - top >= 1) {
        visibleBoxes.push({ left: left, top: top, width: right - left, height: bottom - top });
      }
    }
  }

  const centerInViewport = vw > 0 && vh > 0 && cx >= 0 && cy >= 0 && cx < vw && cy < vh;
  if (!centerInViewport && !visibleBoxes.length) {
    return {
      ok: false,
      kind: 'off-viewport',
      x: cx,
      y: cy,
      viewport: { width: vw, height: vh },
      reason: 'target center is outside the viewport',
    };
  }

  const deepHit = (root, px, py) => {
    const hit = root ? root.elementFromPoint(px, py) : null;
    if (hit && hit.shadowRoot) {
      const inner = deepHit(hit.shadowRoot, px, py);
      if (inner) return inner;
    }
    return hit;
  };

  const within = (node, ancestor) => {
    let n = node;
    while (n) {
      if (n === ancestor) return true;
      n = n.parentNode || (n.getRootNode ? n.getRootNode().host : null);
    }
    return false;
  };

  const isDisabled = typeof el.matches === 'function' && el.matches(':disabled');
  const acceptsHit = (hit) => {
    if (!hit) return false;
    // The gap between lines of a wrapped link can hit its containing paragraph.
    if (within(hit, el)) return true;
    if (allowLabel && !isDisabled && typeof hit.closest === 'function') {
      const owner = hit.closest(
        'label, a[href], button, input, select, textarea, summary, '
        + 'audio[controls], video[controls], [contenteditable]'
      );
      if (owner?.control === el) return true;
    }
    return false;
  };

  const candidates = [];
  const pushPoint = (px, py) => {
    if (px < 0 || py < 0 || px >= vw || py >= vh) return;
    for (const prev of candidates) {
      if (Math.abs(prev[0] - px) < 0.5 && Math.abs(prev[1] - py) < 0.5) return;
    }
    candidates.push([px, py]);
  };

  if (centerInViewport) pushPoint(cx, cy);
  for (const box of visibleBoxes) {
    const midX = box.left + box.width * 0.5;
    const midY = box.top + box.height * 0.5;
    pushPoint(midX, midY);
    if (box.width >= 4 && box.height >= 4) {
      const clampX = (frac) => box.left + Math.max(1, Math.min(box.width - 1, box.width * frac));
      const clampY = (frac) => box.top + Math.max(1, Math.min(box.height - 1, box.height * frac));
      pushPoint(midX, clampY(0.25));
      pushPoint(midX, clampY(0.75));
      pushPoint(clampX(0.25), midY);
      pushPoint(clampX(0.75), midY);
    }
  }

  let firstFailure = null;
  for (let idx = 0; idx < candidates.length; idx += 1) {
    const [px, py] = candidates[idx];
    const hit = deepHit(document, px, py);
    if (acceptsHit(hit)) {
      return idx === 0
        ? { ok: true, x: px, y: py }
        : { ok: true, x: px, y: py, fallback: true };
    }
    if (!firstFailure) {
      firstFailure = { hit: hit, x: px, y: py };
    }
  }

  const failX = firstFailure ? firstFailure.x : cx;
  const failY = firstFailure ? firstFailure.y : cy;
  const failHit = firstFailure ? firstFailure.hit : null;
  if (!failHit) {
    return {
      ok: false,
      kind: 'not-hit-testable',
      x: failX,
      y: failY,
      reason: 'no element at the target point',
    };
  }

  const describeNode = (node) => {
    const tag = (node.tagName || '').toLowerCase();
    const id = node.id ? '#' + node.id : '';
    const clsText = typeof node.className === 'string' ? node.className.trim() : '';
    const cls = clsText ? '.' + clsText.split(/\s+/).join('.') : '';
    return tag + id + cls;
  };
  let occluder = describeNode(failHit);
  if (!failHit.id && !(typeof failHit.className === 'string' && failHit.className.trim())) {
    let anc = failHit.parentElement;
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
    x: failX,
    y: failY,
    occluder: occluder,
    reason: 'target is covered by ' + occluder,
  };
}
