((maxMarks) => {
  const OVERLAY_ID = '__chrome_cdp_som_overlay__';
  const existing = document.getElementById(OVERLAY_ID);
  if (existing) existing.remove();

  const parsedLimit = Number(maxMarks);
  const limit = Number.isFinite(parsedLimit) && parsedLimit >= 0
    ? Math.floor(parsedLimit)
    : 120;
  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 800;
  const interactiveSelector = [
    'a[href]',
    'button',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    'summary',
    '[contenteditable="true"]',
    '[contenteditable=""]',
    '[tabindex]:not([tabindex="-1"])',
    '[onclick]',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="option"]',
    '[role="slider"]',
    '[role="spinbutton"]'
  ].join(',');
  const descendantSelector = [
    'a[href]',
    'button',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    'summary',
    '[role]',
    '[contenteditable="true"]',
    '[onclick]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const marks = [];
  const canvasMarks = [];
  const seen = new Set();

  function visibleRect(el, ox, oy) {
    const raw = el.getBoundingClientRect();
    const left = ox + raw.left;
    const top = oy + raw.top;
    if (raw.width < 4 || raw.height < 4) return null;
    if (top + raw.height <= 0 || left + raw.width <= 0 || top >= vh || left >= vw) return null;
    const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
    const style = win.getComputedStyle(el);
    if (
      style.display === 'none' ||
      style.visibility === 'hidden' ||
      parseFloat(style.opacity || '1') < 0.05
    ) return null;
    return { left, top, width: raw.width, height: raw.height };
  }

  function elemLabel(el) {
    const raw = (
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('alt') ||
      (el.innerText || el.textContent || '')
    ).replace(/\s+/g, ' ').trim();
    return raw.slice(0, 60);
  }

  function totalMarks() {
    return marks.length + canvasMarks.length;
  }

  function isDuplicateBox(rect) {
    for (const item of marks.concat(canvasMarks)) {
      if (
        Math.abs(item.x - rect.left) < 4 &&
        Math.abs(item.y - rect.top) < 4 &&
        Math.abs(item.width - rect.width) < 6 &&
        Math.abs(item.height - rect.height) < 6
      ) return true;
      const overlapWidth = Math.max(
        0,
        Math.min(item.x + item.width, rect.left + rect.width) - Math.max(item.x, rect.left)
      );
      const overlapHeight = Math.max(
        0,
        Math.min(item.y + item.height, rect.top + rect.height) - Math.max(item.y, rect.top)
      );
      const overlap = overlapWidth * overlapHeight;
      const smaller = Math.min(item.width * item.height, rect.width * rect.height);
      if (smaller > 0 && overlap / smaller > 0.8) return true;
    }
    return false;
  }

  function isGenericTabindexWrapper(el) {
    if (el.hasAttribute('role') || el.hasAttribute('onclick') || el.isContentEditable) {
      return false;
    }
    const tag = el.tagName;
    if (
      tag === 'A' ||
      tag === 'BUTTON' ||
      tag === 'INPUT' ||
      tag === 'SELECT' ||
      tag === 'TEXTAREA' ||
      tag === 'SUMMARY'
    ) {
      return false;
    }
    if (!el.hasAttribute('tabindex')) return false;
    return Boolean(el.querySelector(descendantSelector));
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
    } catch (_) {}
    return { x: borderLeft + padLeft, y: borderTop + padTop };
  }

  function hasMarkedAncestor(el) {
    let anc = el.parentElement;
    while (anc) {
      if (seen.has(anc)) return true;
      anc = anc.parentElement;
    }
    return false;
  }

  function isPointerClickable(el, win) {
    const tag = el.tagName;
    if (tag === 'HTML' || tag === 'BODY') return false;
    if (hasMarkedAncestor(el)) return false;
    let cursor = '';
    try {
      cursor = win.getComputedStyle(el).cursor || '';
    } catch (_) {
      return false;
    }
    if (cursor !== 'pointer') return false;
    if (el.querySelector(descendantSelector)) return false;
    const text = elemLabel(el);
    return text.length > 0 && text.length <= 80;
  }

  function walk(root, inShadow, ox, oy, depth) {
    if (!root || !root.querySelectorAll || depth > 4) return;
    for (const el of root.querySelectorAll(interactiveSelector)) {
      if (totalMarks() >= limit) break;
      if (seen.has(el)) continue;
      seen.add(el);
      if (isGenericTabindexWrapper(el)) continue;
      const rect = visibleRect(el, ox, oy);
      if (!rect) continue;
      if (isDuplicateBox(rect)) continue;
      const tag = el.tagName.toLowerCase();
      const role = (el.getAttribute('role') || tag).toLowerCase();
      marks.push({
        tag,
        role,
        name: elemLabel(el),
        x: Math.round(rect.left * 10) / 10,
        y: Math.round(rect.top * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10,
        in_shadow: inShadow,
      });
    }
    for (const el of root.querySelectorAll('*')) {
      if (totalMarks() >= limit) break;
      if (seen.has(el)) continue;
      const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
      if (!isPointerClickable(el, win)) continue;
      seen.add(el);
      const rect = visibleRect(el, ox, oy);
      if (!rect) continue;
      if (isDuplicateBox(rect)) continue;
      marks.push({
        tag: el.tagName.toLowerCase(),
        role: 'clickable',
        name: elemLabel(el),
        x: Math.round(rect.left * 10) / 10,
        y: Math.round(rect.top * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10,
        in_shadow: inShadow,
      });
    }
    for (const el of root.querySelectorAll('canvas, iframe, video')) {
      if (totalMarks() >= limit || canvasMarks.length >= 20) break;
      const rect = visibleRect(el, ox, oy);
      if (!rect || rect.width < 100 || rect.height < 60) continue;
      const tag = el.tagName.toLowerCase();
      if (tag === 'iframe') {
        let childDoc = null;
        try {
          if (el.contentDocument && el.contentDocument.body) childDoc = el.contentDocument;
        } catch (_) {
          childDoc = null;
        }
        if (childDoc) {
          const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
          const offset = iframeContentOffset(el, win);
          walk(childDoc, inShadow, rect.left + offset.x, rect.top + offset.y, depth + 1);
          continue;
        }
      }
      if (isDuplicateBox(rect)) continue;
      canvasMarks.push({
        tag,
        role: tag,
        name: elemLabel(el) || el.id || '',
        x: Math.round(rect.left * 10) / 10,
        y: Math.round(rect.top * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10,
        in_shadow: inShadow,
      });
    }
    for (const host of root.querySelectorAll('*')) {
      if (host.shadowRoot) walk(host.shadowRoot, true, ox, oy, depth + 1);
    }
  }

  walk(document, false, 0, 0, 0);

  const container = document.createElement('div');
  container.id = OVERLAY_ID;
  container.setAttribute('data-chrome-cdp', 'som');
  container.style.cssText = [
    'position:fixed',
    'inset:0',
    'pointer-events:none',
    'z-index:2147483647',
    'overflow:hidden',
    'font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace'
  ].join(';');

  const palette = ['#e11d48', '#2563eb', '#059669', '#d97706', '#7c3aed', '#0891b2'];
  const out = [];

  function drawMark(item, ref, color, dashed) {
    const box = document.createElement('div');
    box.style.cssText = [
      'position:fixed',
      `left:${item.x}px`,
      `top:${item.y}px`,
      `width:${item.width}px`,
      `height:${item.height}px`,
      `border:2px ${dashed ? 'dashed' : 'solid'} ${color}`,
      'box-sizing:border-box',
      'border-radius:3px',
      'pointer-events:none'
    ].join(';');
    const tagEl = document.createElement('div');
    tagEl.textContent = ref;
    const topPos = item.y >= 16 ? -16 : 0;
    tagEl.style.cssText = [
      'position:absolute',
      'left:-2px',
      `top:${topPos}px`,
      `background:${color}`,
      'color:#ffffff',
      'font-size:11px',
      'font-weight:700',
      'line-height:14px',
      'padding:0 4px',
      'border-radius:2px',
      'white-space:nowrap',
      'box-shadow:0 1px 2px rgba(0,0,0,0.4)'
    ].join(';');
    box.appendChild(tagEl);
    container.appendChild(box);
    out.push({ ref, ...item });
  }

  marks.forEach((item, idx) => {
    drawMark(item, `m${idx + 1}`, palette[idx % palette.length], item.in_shadow);
  });
  canvasMarks.forEach((item, idx) => {
    drawMark(item, `c${idx + 1}`, '#dc2626', true);
  });

  (document.documentElement || document.body).appendChild(container);
  return out;
})
