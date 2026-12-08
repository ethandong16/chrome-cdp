(() => {
  const MAX_DEPTH = 4;

  function parentOf(node) {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const parent = node.parentNode;
    if (parent && parent.nodeType === 11 && parent.host) return parent.host;
    return null;
  }

  function ancestorsVisible(el) {
    let node = el;
    while (node && node.nodeType === 1) {
      const doc = node.ownerDocument || document;
      const win = doc.defaultView || window;
      let style = null;
      try {
        style = win.getComputedStyle(node);
      } catch (_) {
        style = null;
      }
      if (style) {
        if (style.display === 'none' || style.visibility === 'hidden') return false;
        if (parseFloat(style.opacity || '1') === 0) return false;
      }
      node = parentOf(node);
    }
    return true;
  }

  function onScreen(el) {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    if (rect.right < -100 || rect.bottom < -100) return false;
    return true;
  }

  function visible(el) {
    return ancestorsVisible(el) && onScreen(el);
  }

  function attrTokens(el, name) {
    return (el.getAttribute(name) || '')
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
  }

  function hasOtpHint(el) {
    const parts = [
      el.getAttribute('name'),
      el.getAttribute('id'),
      el.getAttribute('placeholder'),
      el.getAttribute('aria-label'),
      el.getAttribute('autocomplete'),
      el.getAttribute('data-testid'),
      el.getAttribute('data-test'),
      el.getAttribute('data-field'),
      el.getAttribute('data-otp'),
      el.className,
    ];
    return parts.some(
      (part) => part && /otp|one[-_\s]?time|code|pin|token|verif|passcode/i.test(String(part))
    );
  }

  function isOtpInput(el) {
    const autocomplete = attrTokens(el, 'autocomplete');
    if (autocomplete.includes('one-time-code')) return true;

    const type = (el.getAttribute('type') || 'text').toLowerCase();
    const inputmode = (el.getAttribute('inputmode') || '').toLowerCase();
    const numeric =
      inputmode === 'numeric' ||
      inputmode === 'tel' ||
      type === 'number' ||
      type === 'tel';
    const maxAttr = el.getAttribute('maxlength');
    const max = maxAttr === null ? NaN : parseInt(maxAttr, 10);
    const bounded = Number.isFinite(max) && max >= 4 && max <= 8;
    return bounded && hasOtpHint(el) && (numeric || type === 'text');
  }

  function scan(root, depth, found) {
    if (!root || !root.querySelectorAll || depth > MAX_DEPTH) return;
    for (const el of root.querySelectorAll('input')) {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (type === 'password') {
        if (visible(el)) found.passwords.push(el);
      } else if (isOtpInput(el) && visible(el)) {
        found.otp.push(el);
      }
    }
    for (const host of root.querySelectorAll('*')) {
      if (host.shadowRoot) scan(host.shadowRoot, depth + 1, found);
    }
    for (const frame of root.querySelectorAll('iframe')) {
      let childDoc = null;
      try {
        if (frame.contentDocument && frame.contentDocument.body) childDoc = frame.contentDocument;
      } catch (_) {
        childDoc = null;
      }
      if (childDoc) scan(childDoc, depth + 1, found);
    }
  }

  const found = { passwords: [], otp: [] };
  scan(document, 0, found);

  function formFor(el) {
    return el.form || el.closest('form') || null;
  }

  let form = null;
  for (const el of found.passwords) {
    form = formFor(el);
    if (form) break;
  }
  if (!form) {
    for (const el of found.otp) {
      form = formFor(el);
      if (form) break;
    }
  }

  let formInViewport = false;
  if (form) {
    const rect = form.getBoundingClientRect();
    formInViewport =
      rect.width > 0 &&
      rect.height > 0 &&
      rect.left < innerWidth &&
      rect.right > 0 &&
      rect.top < innerHeight &&
      rect.bottom > 0;
  }

  const body = document.body;
  const text = body && body.innerText ? body.innerText : '';
  return {
    password_fields: found.passwords.length,
    otp_fields: found.otp.length,
    form_in_viewport: formInViewport,
    text_length: text.trim().length,
  };
})()
