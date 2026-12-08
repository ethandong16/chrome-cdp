(() => {
  try {
    const nodes = document.querySelectorAll('#__chrome_cdp_som_overlay__');
    let removed = 0;
    for (const el of nodes) {
      if (el && el.parentNode) {
        el.parentNode.removeChild(el);
        removed += 1;
      } else if (el && el.remove) {
        el.remove();
        removed += 1;
      }
    }
    return removed > 0;
  } catch (_) {
    return false;
  }
})()
