((selector) => {
  const root = selector
    ? document.querySelector(selector)
    : (document.body || document.documentElement);
  if (!root) return null;
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'HEAD']);
  const out = [];

  function norm(s) {
    return (s || '').replace(/\s+/g, ' ');
  }

  function walk(node) {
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
    if (style.display === 'none' || style.visibility === 'hidden') return;

    if (tag === 'IFRAME') {
      try {
        if (node.contentDocument && node.contentDocument.body) {
          out.push('\n');
          walk(node.contentDocument.body);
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
      const label = (node.innerText || '').replace(/\s+/g, ' ').trim();
      const href = node.href || node.getAttribute('href');
      if (label && href && !href.startsWith('javascript:')) {
        out.push(`[${label}](${href})`);
        return;
      }
    }
    if (tag === 'LI') {
      out.push('\n- ');
      for (const ch of node.childNodes) walk(ch);
      return;
    }
    if (tag === 'TR') {
      const cells = Array.from(node.querySelectorAll(':scope > th, :scope > td'))
        .map(c => (c.innerText || '').replace(/\s+/g, ' ').trim().replace(/\|/g, '\\|'));
      if (cells.length) out.push(`\n| ${cells.join(' | ')} |`);
      return;
    }
    if (tag === 'BR') {
      out.push('\n');
      return;
    }
    const blockTags = [
      'P', 'DIV', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER',
      'MAIN', 'NAV', 'UL', 'OL', 'TABLE', 'BLOCKQUOTE', 'HR',
    ];
    const block = blockTags.includes(tag);
    if (tag === 'HR') {
      out.push('\n\n---\n\n');
      return;
    }
    if (block) out.push('\n');
    for (const ch of node.childNodes) walk(ch);
    if (node.shadowRoot) {
      for (const ch of node.shadowRoot.childNodes) walk(ch);
    }
    if (block) out.push('\n');
  }

  walk(root);
  return out.join('').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
})
