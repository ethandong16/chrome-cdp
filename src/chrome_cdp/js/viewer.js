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
  let lastHandoffId = null;
  let handoffCompleted = false;
  let stateTimer = null;
  let streamFallbackTimer = null;

  let streamActive = false;
  let fallbackActive = false;
  let fallbackTimer = null;
  let frameBusy = false;
  let objectUrl = null;
  let wasDisconnected = false;

  let inputChain = Promise.resolve();
  let dragState = null;
  let moveTimer = null;
  let pendingMove = null;
  let wheelTimer = null;
  let wheelAcc = { x: 0, y: 0, dx: 0, dy: 0, modifiers: 0 };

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

  function enqueueInput(payload) {
    inputChain = inputChain
      .then(function () {
        if (stateTimer !== null) {
          return post('/api/input', payload);
        }
      })
      .then(function () {
        if (fallbackActive) {
          refreshFrame();
        }
      })
      .catch(function () {});
    return inputChain;
  }

  function startStream() {
    fallbackActive = false;
    if (fallbackTimer) {
      clearInterval(fallbackTimer);
      fallbackTimer = null;
    }
    streamActive = false;
    frameEl.src = api('/api/stream') + '&t=' + Date.now();
    clearTimeout(streamFallbackTimer);
    streamFallbackTimer = setTimeout(function () {
      if (!streamActive) {
        startFallbackPolling();
      }
    }, 3000);
  }

  function startFallbackPolling() {
    if (stateTimer === null || fallbackActive || (handoffCompleted && wasDisconnected)) {
      return;
    }
    fallbackActive = true;
    streamActive = false;
    refreshFrame();
    fallbackTimer = setInterval(refreshFrame, 150);
  }

  function stopPolling() {
    clearInterval(stateTimer);
    clearInterval(fallbackTimer);
    clearTimeout(streamFallbackTimer);
    stateTimer = null;
    fallbackTimer = null;
    fallbackActive = false;
  }

  frameEl.addEventListener('load', function () {
    emptyEl.hidden = true;
    if (!fallbackActive) {
      streamActive = true;
    }
  });

  frameEl.addEventListener('error', startFallbackPolling);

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
      if (stateTimer === null) {
        return;
      }
      if (state.viewport && state.viewport.width && state.viewport.height) {
        viewport = state.viewport;
      }
      urlEl.textContent = state.url || '';
      titleEl.textContent = state.title || '';
      if (state.connected && wasDisconnected) {
        startStream();
      }
      wasDisconnected = !state.connected;
      const handoff = state.handoff && state.handoff.status === 'pending' ? state.handoff : null;
      // A state request started before Done can still report the completed ID.
      if (handoffCompleted && (!handoff || handoff.id === lastHandoffId)) {
        return;
      }
      if (handoff) {
        handoffPanel.hidden = false;
        handoffMessage.textContent = handoff.message;
        handoffId = handoff.id;
        if (lastHandoffId !== handoff.id) {
          handoffDone.disabled = false;
          handoffCompleted = false;
          lastHandoffId = handoff.id;
        }
      } else {
        handoffPanel.hidden = true;
        handoffId = null;
      }
      if (state.connected) {
        statusEl.textContent = 'live';
        statusEl.className = 'status live';
      } else {
        statusEl.textContent = 'disconnected' + (state.error ? ': ' + state.error : '');
        statusEl.className = 'status error';
      }
    } catch (err) {
      if (handoffCompleted) {
        stopPolling();
        return;
      }
      statusEl.textContent = 'viewer error: ' + err.message;
      statusEl.className = 'status error';
    }
  }

  async function refreshFrame() {
    if (stateTimer === null || frameBusy || (handoffCompleted && wasDisconnected)) {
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
      // After Done, wait for the next state check before requesting more frames.
      if (handoffCompleted) {
        wasDisconnected = true;
      }
    } finally {
      frameBusy = false;
    }
  }

  function pointFromEvent(ev, clamp) {
    const rect = frameEl.getBoundingClientRect();
    if (!rect.width || !rect.height) {
      return null;
    }
    let fx = (ev.clientX - rect.left) / rect.width;
    let fy = (ev.clientY - rect.top) / rect.height;
    if (clamp) {
      fx = Math.min(1, Math.max(0, fx));
      fy = Math.min(1, Math.max(0, fy));
    } else if (fx < 0 || fy < 0 || fx > 1 || fy > 1) {
      return null;
    }
    return { x: fx * viewport.width, y: fy * viewport.height };
  }

  function eventModifiers(ev) {
    let mod = 0;
    if (ev.altKey) mod |= 1;
    if (ev.ctrlKey) mod |= 2;
    if (ev.metaKey) mod |= 4;
    if (ev.shiftKey) mod |= 8;
    return mod;
  }

  function buttonName(btn) {
    if (btn === 1) return 'middle';
    if (btn === 2) return 'right';
    return 'left';
  }

  function buttonMask(name) {
    if (name === 'right') return 2;
    if (name === 'middle') return 4;
    return 1;
  }

  function flushMove() {
    if (moveTimer) {
      clearTimeout(moveTimer);
      moveTimer = null;
    }
    if (pendingMove) {
      const payload = pendingMove;
      pendingMove = null;
      enqueueInput(payload);
    }
  }

  frameEl.addEventListener('mousedown', function (ev) {
    if (ev.button > 2) {
      return;
    }
    const point = pointFromEvent(ev, false);
    if (!point) {
      return;
    }
    ev.preventDefault();
    if (document.activeElement === textInput) {
      textInput.blur();
    }
    const button = buttonName(ev.button);
    const clickCount = Math.min(3, Math.max(1, ev.detail || 1));
    const modifiers = eventModifiers(ev);
    dragState = {
      button: button,
      mask: buttonMask(button),
      clickCount: clickCount,
    };
    enqueueInput({
      action: 'mousedown',
      x: point.x,
      y: point.y,
      button: button,
      click_count: clickCount,
      modifiers: modifiers,
    });
  });

  window.addEventListener('mousemove', function (ev) {
    if (!dragState) {
      return;
    }
    const point = pointFromEvent(ev, true);
    if (!point) {
      return;
    }
    pendingMove = {
      action: 'mousemove',
      x: point.x,
      y: point.y,
      buttons: ev.buttons || dragState.mask,
      modifiers: eventModifiers(ev),
    };
    if (!moveTimer) {
      moveTimer = setTimeout(flushMove, 30);
    }
  });

  window.addEventListener('mouseup', function (ev) {
    if (!dragState) {
      return;
    }
    flushMove();
    const point = pointFromEvent(ev, true) || { x: 0, y: 0 };
    const state = dragState;
    dragState = null;
    enqueueInput({
      action: 'mouseup',
      x: point.x,
      y: point.y,
      button: state.button,
      click_count: state.clickCount,
      modifiers: eventModifiers(ev),
    });
  });

  frameEl.addEventListener('contextmenu', function (ev) {
    ev.preventDefault();
  });

  function flushWheel() {
    wheelTimer = null;
    if (!wheelAcc.dx && !wheelAcc.dy) {
      return;
    }
    const payload = {
      action: 'wheel',
      x: wheelAcc.x,
      y: wheelAcc.y,
      delta_x: wheelAcc.dx,
      delta_y: wheelAcc.dy,
      modifiers: wheelAcc.modifiers,
    };
    wheelAcc.dx = 0;
    wheelAcc.dy = 0;
    enqueueInput(payload);
  }

  frameEl.addEventListener('wheel', function (ev) {
    const point = pointFromEvent(ev, false);
    if (!point) {
      return;
    }
    ev.preventDefault();
    wheelAcc.x = point.x;
    wheelAcc.y = point.y;
    wheelAcc.dx += ev.deltaX;
    wheelAcc.dy += ev.deltaY;
    wheelAcc.modifiers = eventModifiers(ev);
    if (!wheelTimer) {
      wheelTimer = setTimeout(flushWheel, 40);
    }
  }, { passive: false });

  const specialKeys = new Set([
    'Enter', 'Tab', 'Escape', 'Backspace', 'Delete',
    'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown',
  ]);
  const shortcutKeys = new Set(['a', 'c', 'x', 'z', 'y']);

  function isTextTarget(target) {
    return !!(
      target &&
      (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
    );
  }

  document.addEventListener('paste', function (ev) {
    if (isTextTarget(ev.target)) {
      return;
    }
    const text = ev.clipboardData ? ev.clipboardData.getData('text') : '';
    if (!text) {
      return;
    }
    ev.preventDefault();
    enqueueInput({ action: 'text', text: text });
  });

  document.addEventListener('keydown', function (ev) {
    if (isTextTarget(ev.target)) {
      return;
    }
    if (ev.ctrlKey || ev.metaKey) {
      if (ev.altKey) {
        return;
      }
      const lower = ev.key.toLowerCase();
      if (lower === 'v') {
        // Allow the browser paste event to fire and forward clipboard text.
        return;
      }
      if (shortcutKeys.has(lower)) {
        ev.preventDefault();
        const mod = ev.metaKey && !ev.ctrlKey ? 'Meta' : 'Control';
        enqueueInput({ action: 'key', key: mod + '+' + lower });
      }
      return;
    }
    if (ev.altKey) {
      return;
    }
    if (specialKeys.has(ev.key)) {
      ev.preventDefault();
      const spec = ev.shiftKey ? 'Shift+' + ev.key : ev.key;
      enqueueInput({ action: 'key', key: spec });
      return;
    }
    if (ev.key.length === 1) {
      ev.preventDefault();
      enqueueInput({ action: 'key', key: ev.key });
    }
  });

  async function sendText() {
    const value = textInput.value;
    if (!value) {
      return;
    }
    textInput.value = '';
    try {
      await enqueueInput({ action: 'text', text: value });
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
    const id = handoffId;
    handoffDone.disabled = true;
    post('/api/handoff/done', { id })
      .then(function (res) {
        if (!res.ok) {
          handoffDone.disabled = false;
          return refreshState();
        }
        if (id === lastHandoffId) {
          handoffCompleted = true;
          handoffPanel.hidden = true;
          handoffId = null;
          statusEl.textContent = 'done \u2014 you can close this window';
          statusEl.className = 'status live';
          if (handoffPanel.dataset.temporary === 'true') {
            stopPolling();
          }
        }
      })
      .catch(function () { handoffDone.disabled = false; });
  });

  stateTimer = setInterval(refreshState, 1500);
  refreshState();
  startStream();
})();
