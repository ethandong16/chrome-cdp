((query) => {
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'META', 'LINK', 'HEAD', 'TITLE']);
  const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const target = normalize(query);
  if (!target) return { ok: false, reason: 'empty' };
  const targetLower = target.toLowerCase();

  const isVisible = (el, win) => {
    if (!el || SKIP.has(el.tagName)) return false;
    try {
      if (win && typeof win.getComputedStyle === 'function') {
        const style = win.getComputedStyle(el);
        if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
      }
      if (typeof el.getBoundingClientRect === 'function') {
        const rect = el.getBoundingClientRect();
        if (rect && rect.width <= 0 && rect.height <= 0) return false;
      }
    } catch (_) {
      return false;
    }
    return true;
  };

  let best = null;
  const consider = (el, tier, depth, textLen, frames) => {
    if (
      !best ||
      tier < best.tier ||
      (tier === best.tier && depth > best.depth) ||
      (tier === best.tier && depth === best.depth && textLen < best.textLen)
    ) {
      best = { el, tier, depth, textLen, frames };
    }
  };

  const walk = (root, win, depth, frames, frameDepth) => {
    if (!root || frameDepth > 4) return;
    const children = root.children || [];
    for (let i = 0; i < children.length; i += 1) {
      const el = children[i];
      if (!el || SKIP.has(el.tagName)) continue;

      if (el.tagName === 'IFRAME') {
        try {
          if (el.contentDocument && el.contentDocument.body) {
            walk(
              el.contentDocument.body,
              el.contentWindow || win,
              depth + 1,
              frames.concat(el),
              frameDepth + 1
            );
          }
        } catch (_) {}
      }

      if (isVisible(el, win)) {
        const rawText =
          typeof el.innerText === 'string' && el.innerText.trim()
            ? el.innerText
            : el.textContent || '';
        const norm = normalize(rawText);
        if (norm) {
          const normLower = norm.toLowerCase();
          if (norm === target) {
            consider(el, 0, depth, norm.length, frames);
          } else if (normLower === targetLower) {
            consider(el, 1, depth, norm.length, frames);
          } else if (norm.includes(target)) {
            consider(el, 2, depth, norm.length, frames);
          } else if (normLower.includes(targetLower)) {
            consider(el, 3, depth, norm.length, frames);
          }
        }
      }

      if (el.shadowRoot) {
        walk(el.shadowRoot, win, depth + 1, frames, frameDepth);
      }
      if (el.children && el.children.length) {
        walk(el, win, depth + 1, frames, frameDepth);
      }
    }
  };

  walk(document.body || document.documentElement, window, 0, [], 0);
  if (!best) return { ok: false, reason: 'not-found' };

  for (const frame of best.frames) {
    if (typeof frame.scrollIntoView === 'function') {
      frame.scrollIntoView({ block: 'center', inline: 'nearest' });
    }
  }
  if (typeof best.el.scrollIntoView === 'function') {
    best.el.scrollIntoView({ block: 'center', inline: 'nearest' });
  }
  const matchedText = normalize(best.el.innerText || best.el.textContent || '').slice(0, 120);
  return {
    ok: true,
    tag: String(best.el.tagName || '').toLowerCase(),
    text: matchedText,
  };
})
