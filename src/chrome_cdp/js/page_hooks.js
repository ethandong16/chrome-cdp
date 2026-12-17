(() => {
  if (window.__chrome_cdp_hooks_installed) return;
  window.__chrome_cdp_hooks_installed = true;
  const MAX = 500;
  const consoleLog = (window.__chrome_cdp_console = window.__chrome_cdp_console || []);
  const netLog = (window.__chrome_cdp_net = window.__chrome_cdp_net || []);
  const trim = (buffer) => {
    if (buffer.length > MAX) buffer.splice(0, buffer.length - MAX);
  };
  const format = (value) => {
    if (typeof value === 'string') return value;
    if (value instanceof Error) return value.stack || String(value);
    try {
      const text = JSON.stringify(value);
      return text === undefined ? String(value) : text;
    } catch (_) {
      return String(value);
    }
  };
  const recordConsole = (level, args, source, line) => {
    try {
      consoleLog.push({
        level: level,
        text: args.map(format).join(' '),
        source: source || String(location.href || ''),
        line: typeof line === 'number' ? line : null,
        timestamp: Date.now(),
      });
      trim(consoleLog);
    } catch (_) {}
  };
  ['log', 'info', 'warn', 'error', 'debug'].forEach((name) => {
    const original = console[name];
    if (typeof original !== 'function' || original.__chrome_cdp_wrapped) return;
    const wrapped = function (...args) {
      recordConsole(name, args, null, null);
      return original.apply(this, args);
    };
    wrapped.__chrome_cdp_wrapped = true;
    console[name] = wrapped;
  });
  window.addEventListener('error', (event) => {
    recordConsole('error', [event.message || 'error'], event.filename, event.lineno);
  });
  window.addEventListener('unhandledrejection', (event) => {
    recordConsole('error', ['Uncaught (in promise) ' + format(event.reason)]);
  });
  const MAX_BODY_CHARS = 1048576;
  let requestOrder = 0;
  const recordNet = (entry) => {
    try {
      netLog.push(entry);
      trim(netLog);
      return entry;
    } catch (_) {
      return null;
    }
  };
  const captureBody = (entry, body, contentType) => {
    if (!entry || body === undefined || body === null) return;
    try {
      const text = typeof body === 'string' ? body : String(body);
      entry.body_length = text.length;
      entry.body_truncated = text.length > MAX_BODY_CHARS;
      entry.body = text.length > MAX_BODY_CHARS ? text.slice(0, MAX_BODY_CHARS) : text;
      if (contentType) entry.content_type = String(contentType);
    } catch (_) {}
  };
  window.addEventListener(
    'error',
    (event) => {
      const tgt = event && event.target;
      if (!tgt || tgt === window || !tgt.tagName) return;
      const url = tgt.currentSrc || tgt.src || tgt.href || '';
      if (!url) return;
      recordNet({
        method: 'GET',
        url: String(url),
        status: 0,
        ok: false,
        duration: 0,
        failed: true,
        type: String(tgt.tagName || 'resource').toLowerCase(),
        timestamp: Date.now(),
      });
    },
    true
  );
  window.__chrome_cdp_inflight = window.__chrome_cdp_inflight || 0;
  const incInflight = () => {
    window.__chrome_cdp_inflight = (window.__chrome_cdp_inflight || 0) + 1;
  };
  const decInflight = () => {
    window.__chrome_cdp_inflight = Math.max(0, (window.__chrome_cdp_inflight || 0) - 1);
  };
  if (typeof window.fetch === 'function') {
    const originalFetch = window.fetch;
    window.fetch = function (input, init) {
      const started = performance.now();
      const order = ++requestOrder;
      let url = '';
      let method = 'GET';
      try {
        url = typeof input === 'string' ? input : String((input && input.url) || '');
        const requested = (init && init.method) || (input && input.method);
        if (requested) method = String(requested).toUpperCase();
      } catch (_) {}
      let settled = false;
      const finish = (status, ok, failed, response) => {
        if (settled) return;
        settled = true;
        decInflight();
        let contentType = '';
        try {
          if (response && response.headers && typeof response.headers.get === 'function') {
            contentType = response.headers.get('content-type') || '';
          }
        } catch (_) {}
        const entry = recordNet({
          method: method,
          url: url,
          start: performance.timeOrigin + started,
          order,
          status: status,
          ok: ok,
          duration: performance.now() - started,
          failed: failed,
          type: 'fetch',
          timestamp: Date.now(),
          content_type: contentType,
        });
        if (entry && response && typeof response.clone === 'function') {
          try {
            response
              .clone()
              .text()
              .then(
                (text) => captureBody(entry, text, contentType),
                () => {}
              );
          } catch (_) {}
        }
      };
      incInflight();
      let promise;
      try {
        promise = originalFetch.apply(this, arguments);
      } catch (error) {
        finish(0, false, true);
        throw error;
      }
      return promise.then(
        (response) => {
          finish(response.status, response.ok, !response.ok, response);
          return response;
        },
        (error) => {
          finish(0, false, true);
          throw error;
        }
      );
    };
  }
  if (typeof XMLHttpRequest === 'function' && XMLHttpRequest.prototype) {
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.__chrome_cdp_request = {
        method: String(method || 'GET').toUpperCase(),
        url: String(url || ''),
      };
      return originalOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      const request = this.__chrome_cdp_request || { method: 'GET', url: '' };
      const started = performance.now();
      const order = ++requestOrder;
      let settled = false;
      const settle = () => {
        if (settled) return;
        settled = true;
        decInflight();
      };
      incInflight();
      this.addEventListener(
        'loadend',
        () => {
          settle();
          let contentType = '';
          try {
            if (typeof this.getResponseHeader === 'function') {
              contentType = this.getResponseHeader('content-type') || '';
            }
          } catch (_) {}
          const entry = recordNet({
            method: request.method,
            url: request.url,
            start: performance.timeOrigin + started,
            order,
            status: this.status,
            ok: this.status >= 200 && this.status < 400,
            duration: performance.now() - started,
            failed: this.status === 0 || this.status >= 400,
            type: 'xhr',
            timestamp: Date.now(),
            content_type: contentType,
          });
          try {
            const responseType = this.responseType || '';
            if (entry && (responseType === '' || responseType === 'text')) {
              captureBody(entry, this.responseText, contentType);
            } else if (entry && responseType === 'json' && this.response !== undefined) {
              captureBody(entry, JSON.stringify(this.response), contentType);
            }
          } catch (_) {}
        },
        { once: true }
      );
      try {
        return originalSend.apply(this, arguments);
      } catch (error) {
        settle();
        throw error;
      }
    };
  }
})();
