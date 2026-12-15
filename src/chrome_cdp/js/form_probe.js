((action, payload) => {
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK']);
  const CONTROL_SELECTOR =
    'input, textarea, select, [contenteditable="true"], [role="textbox"], ' +
    '[role="combobox"], [role="checkbox"], [role="radio"], [role="switch"]';

  const norm = (value) => String(value || '').replace(/\s+/g, ' ').trim();

  function isVisible(el, win) {
    try {
      if (!el || !el.getBoundingClientRect) return false;
      const style = win && win.getComputedStyle ? win.getComputedStyle(el) : null;
      if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
      const rect = el.getBoundingClientRect();
      return !!(rect && (rect.width > 0 || rect.height > 0));
    } catch (_) {
      return false;
    }
  }

  function collectControls() {
    const out = [];
    const seen = typeof Set !== 'undefined' ? new Set() : null;

    function walk(root, win, depth) {
      if (!root || depth > 6) return;
      let nodes = [];
      try {
        nodes = Array.from(root.querySelectorAll('*'));
      } catch (_) {
        return;
      }
      for (const el of nodes) {
        if (!el || !el.tagName || SKIP.has(el.tagName)) continue;
        try {
          if (el.matches && el.matches(CONTROL_SELECTOR)) {
            const tag = String(el.tagName).toLowerCase();
            const type = tag === 'input' ? String(el.type || el.getAttribute('type') || 'text').toLowerCase() : '';
            const ignoredInput = tag === 'input' && ['hidden', 'submit', 'reset', 'button', 'image'].includes(type);
            if (!ignoredInput && (!seen || !seen.has(el))) {
              if (seen) seen.add(el);
              out.push({ el, win });
            }
          }
        } catch (_) {}
        try {
          if (el.shadowRoot) walk(el.shadowRoot, win, depth + 1);
          if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
            const doc = el.contentDocument;
            if (doc) walk(doc, el.contentWindow || win, depth + 1);
          }
        } catch (_) {}
      }
    }

    walk(document, window, 0);
    return out;
  }

  function textById(el, id) {
    try {
      const root = el.getRootNode ? el.getRootNode() : document;
      const target = root && root.getElementById ? root.getElementById(id) : document.getElementById(id);
      return target ? norm(target.innerText || target.textContent || '') : '';
    } catch (_) {
      return '';
    }
  }

  function labelFor(el) {
    const parts = [];
    const aria = norm(el.getAttribute && el.getAttribute('aria-label'));
    if (aria) parts.push(aria);
    const labelled = el.getAttribute && el.getAttribute('aria-labelledby');
    if (labelled) {
      for (const id of String(labelled).split(/\s+/).filter(Boolean)) {
        const text = textById(el, id);
        if (text) parts.push(text);
      }
    }
    if (el.labels && el.labels.length) {
      for (const label of Array.from(el.labels)) {
        const text = norm(label.innerText || label.textContent || '');
        if (text) parts.push(text);
      }
    }
    for (const part of parts) {
      if (part) return part;
    }
    return '';
  }

  function typeFor(el) {
    const tag = String(el.tagName || '').toLowerCase();
    if (tag === 'select') return 'select';
    if (tag === 'textarea') return 'textarea';
    if (tag === 'input') return String(el.type || el.getAttribute('type') || 'text').toLowerCase();
    if (el.getAttribute && el.getAttribute('role')) {
      return String(el.getAttribute('role')).toLowerCase();
    }
    if (el.getAttribute && el.getAttribute('contenteditable') === 'true') return 'contenteditable';
    return tag || 'field';
  }

  function isValidValue(el) {
    try {
      if (el.validity && el.validity.valid === false) return false;
    } catch (_) {}
    if (el.getAttribute && el.getAttribute('aria-invalid') === 'true') return false;
    return true;
  }

  function validationMessageFor(el) {
    try {
      if (el.validationMessage) return String(el.validationMessage);
    } catch (_) {}
    const errId = el.getAttribute && el.getAttribute('aria-errormessage');
    if (errId) {
      const msg = textById(el, errId);
      if (msg) return msg;
    }
    return '';
  }

  function valueFor(el, type) {
    const tag = String(el.tagName || '').toLowerCase();
    if (tag === 'input' && (type === 'checkbox' || type === 'radio')) return !!el.checked;
    if (tag === 'select') {
      if (el.multiple) {
        return Array.from(el.selectedOptions || []).map((opt) => String(opt.value));
      }
      return String(el.value || '');
    }
    if (tag === 'input' || tag === 'textarea') return String(el.value || '');
    return norm(el.innerText || el.textContent || '');
  }

  function fieldDescriptor(entry) {
    const el = entry.el;
    const win = entry.win || window;
    const tag = String(el.tagName || '').toLowerCase();
    const type = typeFor(el);
    const label = labelFor(el);
    const name = norm(el.getAttribute && el.getAttribute('name'));
    const id = norm(el.id);
    const placeholder = norm(el.getAttribute && el.getAttribute('placeholder'));
    const descriptor = {
      label: label || placeholder || name || id,
      name,
      id,
      tag,
      type,
      value: valueFor(el, type),
      required: !!el.required || (el.getAttribute && el.getAttribute('aria-required') === 'true'),
      disabled: !!el.disabled || (el.getAttribute && el.getAttribute('aria-disabled') === 'true'),
      read_only: !!el.readOnly || (el.getAttribute && el.getAttribute('aria-readonly') === 'true'),
      invalid: !isValidValue(el),
      validation_message: validationMessageFor(el),
      visible: isVisible(el, win),
    };
    if (placeholder) descriptor.placeholder = placeholder;
    if (tag === 'select') {
      descriptor.multiple = !!el.multiple;
      descriptor.options = Array.from(el.options || []).map((opt) => ({
        value: String(opt.value),
        label: norm(opt.textContent || opt.label || ''),
        selected: !!opt.selected,
        disabled: !!opt.disabled,
      }));
    }
    return descriptor;
  }

  if (action === 'fields') {
    return collectControls().map(fieldDescriptor);
  }

  if (action === 'fill') {
    const pairs = Array.isArray(payload) ? payload : [];
    const controls = collectControls();
    const resolved = [];
    const errors = [];

    for (const pair of pairs) {
      const target = norm(pair && pair.target);
      if (!target) {
        errors.push('empty field target');
        continue;
      }
      const targetLower = target.toLowerCase();
      const matches = [];
      for (const entry of controls) {
        const el = entry.el;
        const names = [
          labelFor(el),
          norm(el.getAttribute && el.getAttribute('placeholder')),
          norm(el.getAttribute && el.getAttribute('name')),
          norm(el.id),
          norm(el.getAttribute && el.getAttribute('aria-label')),
        ].filter(Boolean);
        let exact = false;
        let contains = false;
        for (const name of names) {
          const lower = name.toLowerCase();
          if (lower === targetLower) exact = true;
          if (lower.includes(targetLower)) contains = true;
        }
        if (exact) matches.push({ entry, rank: 0 });
        else if (contains) matches.push({ entry, rank: 1 });
      }
      const exactMatches = matches.filter((item) => item.rank === 0);
      const chosen =
        exactMatches.length > 0
          ? exactMatches
          : matches.filter((item) => item.rank === 1);
      if (chosen.length === 0) {
        errors.push(`field not found: ${target}`);
      } else if (chosen.length > 1) {
        const labels = chosen.slice(0, 5).map((item) => fieldDescriptor(item.entry).label || '?');
        errors.push(`ambiguous field ${JSON.stringify(target)}: ${labels.join(', ')}`);
      } else {
        resolved.push({ target, entry: chosen[0].entry, value: pair ? pair.value : undefined });
      }
    }

    if (errors.length) return { ok: false, errors };

    const filled = [];
    for (const item of resolved) {
      const el = item.entry.el;
      const win = item.entry.win || window;
      const tag = String(el.tagName || '').toLowerCase();
      const type = typeFor(el);
      const before = valueFor(el, type);
      if (tag === 'select') {
        const values = Array.isArray(item.value)
          ? item.value.map((value) => String(value))
          : [String(item.value === undefined || item.value === null ? '' : item.value)];
        const options = Array.from(el.options || []);
        const matchedOptions = options.filter((opt) =>
          values.includes(String(opt.value)) ||
          values.some((value) => norm(value).toLowerCase() === norm(opt.textContent || opt.label || '').toLowerCase())
        );
        if (!matchedOptions.length) {
          errors.push(`option not found for ${item.target}: ${values.join(', ')}`);
          continue;
        }
        if (!el.multiple) {
          for (const opt of options) opt.selected = false;
          matchedOptions[0].selected = true;
        } else {
          for (const opt of options) {
            opt.selected = matchedOptions.includes(opt);
          }
        }
        el.dispatchEvent(new win.Event('input', { bubbles: true }));
        el.dispatchEvent(new win.Event('change', { bubbles: true }));
      } else if (type === 'checkbox' || type === 'radio' || type === 'switch') {
        const desired =
          typeof item.value === 'string'
            ? !['false', '0', 'no', 'off', ''].includes(item.value.trim().toLowerCase())
            : Boolean(item.value);
        const nativeInput = tag === 'input' && (type === 'checkbox' || type === 'radio');
        if (nativeInput) {
          if (!!el.checked !== desired) {
            if (typeof el.click === 'function') el.click();
            else {
              el.checked = desired;
              el.dispatchEvent(new win.Event('input', { bubbles: true }));
              el.dispatchEvent(new win.Event('change', { bubbles: true }));
            }
          }
        } else {
          const current = el.getAttribute && el.getAttribute('aria-checked') === 'true';
          if (current !== desired) {
            if (typeof el.click === 'function') el.click();
            if (el.setAttribute) el.setAttribute('aria-checked', desired ? 'true' : 'false');
          }
        }
      } else {
        const textValue = item.value === undefined || item.value === null ? '' : String(item.value);
        if (tag === 'input' || tag === 'textarea') {
          let proto = Object.getPrototypeOf(el);
          while (proto && !Object.getOwnPropertyDescriptor(proto, 'value')) {
            proto = Object.getPrototypeOf(proto);
          }
          const descriptor = proto ? Object.getOwnPropertyDescriptor(proto, 'value') : null;
          if (descriptor && descriptor.set) descriptor.set.call(el, textValue);
          else el.value = textValue;
          el.dispatchEvent(new win.Event('input', { bubbles: true }));
          el.dispatchEvent(new win.Event('change', { bubbles: true }));
        } else {
          el.textContent = textValue;
          el.dispatchEvent(new win.Event('input', { bubbles: true }));
          el.dispatchEvent(new win.Event('change', { bubbles: true }));
        }
      }
      filled.push({
        target: item.target,
        label: fieldDescriptor(item.entry).label,
        type,
        before,
        after: valueFor(el, type),
      });
    }
    if (errors.length) return { ok: false, errors, filled };
    return { ok: true, filled };
  }

  return { ok: false, errors: ['unknown form probe action'] };
})
