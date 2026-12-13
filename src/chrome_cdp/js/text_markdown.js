((selector) => {
  function queryShadowSelector(spec) {
    const parts = String(spec)
      .split('>>>')
      .map((part) => part.trim())
      .filter(Boolean);
    if (!parts.length) return null;
    let root = document;
    let el = null;
    for (let i = 0; i < parts.length; i += 1) {
      el = root ? root.querySelector(parts[i]) : null;
      if (!el) return null;
      if (i < parts.length - 1) root = el.shadowRoot || null;
    }
    return el;
  }

  const root = selector
    ? queryShadowSelector(selector)
    : (document.body || document.documentElement);
  if (!root) return null;
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'HEAD']);
  const out = [];

  function norm(s) {
    return (s || '').replace(/\s+/g, ' ');
  }

  function textWithAlt(node) {
    let text = '';
    for (const child of node.childNodes || []) {
      if (child.nodeType === 3) {
        text += child.nodeValue || '';
      } else if (child.nodeType === 1) {
        if (child.tagName === 'IMG') {
          text += child.getAttribute('alt') || '';
        } else if (child.tagName === 'BR') {
          text += ' ';
        } else {
          text += textWithAlt(child);
        }
      }
    }
    return text;
  }

  function walk(node, listDepth) {
    if (!node) return;
    if (node.nodeType === 3) {
      const t = norm(node.nodeValue);
      if (t.trim()) out.push(t);
      return;
    }
    if (node.nodeType !== 1) return;
    const tag = node.tagName;
    if (SKIP.has(tag)) return;
    if (node.id === '__chrome_cdp_som_overlay__') return;
    const win = (node.ownerDocument && node.ownerDocument.defaultView) || window;
    const style = win.getComputedStyle(node);
    if (
      style.display === 'none' ||
      style.visibility === 'hidden' ||
      parseFloat(style.opacity || '1') === 0
    ) {
      return;
    }

    if (tag === 'IFRAME') {
      try {
        if (node.contentDocument && node.contentDocument.body) {
          out.push('\n');
          walk(node.contentDocument.body, listDepth);
          out.push('\n');
        }
      } catch (_) {}
      return;
    }

    if (/^H[1-6]$/.test(tag)) {
      const level = Number(tag[1]);
      const t = (node.innerText || '').replace(/\s+/g, ' ').trim();
      if (t) out.push(`\n\n${'#'.repeat(level)} ${t}\n\n`);
      return;
    }
    if (tag === 'PRE') {
      const code = (node.innerText || '').replace(/\n+$/, '');
      if (code.trim()) out.push(`\n\n\`\`\`\n${code}\n\`\`\`\n\n`);
      return;
    }
    if (tag === 'A' && node.getAttribute('href')) {
      const label = norm(textWithAlt(node)).trim();
      const href = node.href || node.getAttribute('href');
      if (label && href && !href.startsWith('javascript:')) {
        out.push(`[${label}](${href})`);
        return;
      }
    }
    if (tag === 'IMG') {
      const alt = (node.getAttribute('alt') || '').trim();
      if (alt) out.push(alt);
      return;
    }
    if (tag === 'LI') {
      out.push(`\n${'  '.repeat(Math.max(0, listDepth - 1))}- `);
      for (const ch of node.childNodes) walk(ch, listDepth);
      return;
    }
    if (tag === 'UL' || tag === 'OL') {
      out.push('\n');
      for (const ch of node.childNodes) walk(ch, listDepth + 1);
      out.push('\n');
      return;
    }
    if (tag === 'TR') {
      const cells = Array.from(node.querySelectorAll(':scope > th, :scope > td'))
        .map(c => (c.innerText || '').replace(/\s+/g, ' ').trim().replace(/\|/g, '\\|'));
      if (cells.length) {
        out.push(`\n| ${cells.join(' | ')} |`);
        const table = node.closest('table');
        if (table && table.rows && table.rows[0] === node) {
          out.push(`\n| ${cells.map(() => '---').join(' | ')} |`);
        }
      }
      return;
    }
    if (tag === 'BR') {
      out.push('\n');
      return;
    }
    const blockTags = [
      'P', 'DIV', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER',
      'MAIN', 'NAV', 'TABLE', 'BLOCKQUOTE', 'HR',
    ];
    const block = blockTags.includes(tag);
    if (tag === 'HR') {
      out.push('\n\n---\n\n');
      return;
    }
    if (block) out.push('\n');
    for (const ch of node.childNodes) walk(ch, listDepth);
    if (node.shadowRoot) {
      for (const ch of node.shadowRoot.childNodes) walk(ch, listDepth);
    }
    if (block) out.push('\n');
  }

  walk(root, 0);
  return out.join('').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
})
