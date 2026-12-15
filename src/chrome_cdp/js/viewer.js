(function () {
  'use strict';

  const params = new URLSearchParams(window.location.search);
  const token = params.get('token') || '';
  const frameEl = document.getElementById('frame');
  const emptyEl = document.getElementById('empty');
  const statusEl = document.getElementById('status');
  const urlEl = document.getElementById('url');
  const titleEl = document.getElementById('title');
  const handoffPanel = document.getElementById('handoff');
  const handoffMessage = document.getElementById('handoff-message');
  const handoffDone = document.getElementById('handoff-done');
  const textInput = document.getElementById('text-input');
  const sendButton = document.getElementById('send-text');

  let viewport = { width: 1280, height: 800 };
  let handoffId = null;
  let frameBusy = false;
  let objectUrl = null;
  let lastHandoffId = null;

  function api(path) {
    const sep = path.indexOf('?') === -1 ? '?' : '&';
    return path + sep + 'token=' + encodeURIComponent(token);
  }

  function headers() {
    return {
      'Content-Type': 'application/json',
      'X-Chrome-CDP-Token': token,
    };
  }

  async function post(path, payload) {
    return fetch(api(path), {
      method: 'POST',
      cache: 'no-store',
      headers: headers(),
      body: JSON.stringify(payload),
    });
  }

  async function refreshState() {
    try {
      const res = await fetch(api('/api/state'), {
        cache: 'no-store',
        headers: { 'X-Chrome-CDP-Token': token },
      });
      if (!res.ok) {
        throw new Error('HTTP ' + res.status);
      }
      const state = await res.json();
      if (state.viewport && state.viewport.width && state.viewport.height) {
        viewport = state.viewport;
      }
      urlEl.textContent = state.url || '';
      titleEl.textContent = state.title || '';
      if (state.connected) {
        statusEl.textContent = 'live';
        statusEl.className = 'status live';
      } else {
        statusEl.textContent = 'disconnected' + (state.error ? ': ' + state.error : '');
        statusEl.className = 'status error';
      }
      const handoff = state.handoff && state.handoff.status === 'pending' ? state.handoff : null;
      if (handoff) {
        handoffPanel.hidden = false;
        handoffMessage.textContent = handoff.message;
        handoffId = handoff.id;
        if (lastHandoffId !== handoff.id) {
          handoffDone.disabled = false;
          lastHandoffId = handoff.id;
        }
      } else {
        handoffPanel.hidden = true;
        handoffId = null;
        lastHandoffId = null;
      }
    } catch (err) {
      statusEl.textContent = 'viewer error: ' + err.message;
      statusEl.className = 'status error';
    }
  }

  async function refreshFrame() {
    if (frameBusy) {
      return;
    }
    frameBusy = true;
    try {
      const res = await fetch(api('/api/frame'), {
        cache: 'no-store',
        headers: { 'X-Chrome-CDP-Token': token },
      });
      if (!res.ok) {
        return;
      }
      const blob = await res.blob();
      const nextUrl = URL.createObjectURL(blob);
      const previous = objectUrl;
      objectUrl = nextUrl;
      frameEl.onload = function () {
        if (previous) {
          URL.revokeObjectURL(previous);
        }
      };
      frameEl.src = nextUrl;
      emptyEl.hidden = true;
    } catch (err) {
      // Keep showing the last frame; the status line reports connection errors.
    } finally {
      frameBusy = false;
    }
  }

  function pointFromEvent(ev) {
    const rect = frameEl.getBoundingClientRect();
    if (!rect.width || !rect.height) {
      return null;
    }
    const fx = (ev.clientX - rect.left) / rect.width;
    const fy = (ev.clientY - rect.top) / rect.height;
    if (fx < 0 || fy < 0 || fx > 1 || fy > 1) {
      return null;
    }
    return { x: fx * viewport.width, y: fy * viewport.height };
  }

  frameEl.addEventListener('click', function (ev) {
    const point = pointFromEvent(ev);
    if (!point) {
      return;
    }
    post('/api/input', {
      action: 'click',
      x: point.x,
      y: point.y,
      button: 'left',
    }).catch(function () {});
  });

  frameEl.addEventListener('contextmenu', function (ev) {
    ev.preventDefault();
  });

  frameEl.addEventListener('wheel', function (ev) {
    const point = pointFromEvent(ev);
    if (!point) {
      return;
    }
    ev.preventDefault();
    post('/api/input', {
      action: 'wheel',
      x: point.x,
      y: point.y,
      delta_x: ev.deltaX,
      delta_y: ev.deltaY,
    }).catch(function () {});
  }, { passive: false });

  const specialKeys = new Set([
    'Enter', 'Tab', 'Escape', 'Backspace', 'Delete',
    'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown',
  ]);

  document.addEventListener('keydown', function (ev) {
    const target = ev.target;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' ||
        target.isContentEditable)) {
      return;
    }
    if (ev.ctrlKey || ev.metaKey || ev.altKey) {
      return;
    }
    if (specialKeys.has(ev.key)) {
      ev.preventDefault();
      post('/api/input', { action: 'key', key: ev.key }).catch(function () {});
      return;
    }
    if (ev.key.length === 1) {
      ev.preventDefault();
      post('/api/input', { action: 'key', key: ev.key }).catch(function () {});
    }
  });

  async function sendText() {
    const value = textInput.value;
    if (!value) {
      return;
    }
    textInput.value = '';
    try {
      await post('/api/input', { action: 'text', text: value });
    } catch (err) {
      textInput.value = value;
    }
  }

  sendButton.addEventListener('click', function () {
    sendText();
  });

  textInput.addEventListener('keydown', function (ev) {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      sendText();
    }
  });

  handoffDone.addEventListener('click', function () {
    if (!handoffId) {
      return;
    }
    handoffDone.disabled = true;
    post('/api/handoff/done', { id: handoffId })
      .then(function () { return refreshState(); })
      .catch(function () { handoffDone.disabled = false; });
  });

  refreshState();
  refreshFrame();
  setInterval(refreshState, 1000);
  (async function frameLoop() {
    while (true) {
      await refreshFrame();
      await new Promise(function (resolve) { setTimeout(resolve, 350); });
    }
  })();
})();
