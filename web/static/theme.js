/* Synchronous, after URL cleanup and before the first stylesheet. */
(function () {
  'use strict';
  const key = 'bridge.studio.theme';
  const modes = ['ink', 'porcelain', 'dusk', 'system'];
  const chrome = { ink: '#101c23', porcelain: '#fcfcfa', dusk: '#2c2037' };
  const root = document.documentElement;
  const meta = document.querySelector('meta[name="theme-color"]');
  const light = window.matchMedia?.('(prefers-color-scheme: light)');
  let mode, theme;
  const pickers = [];

  function read() {
    try { return localStorage.getItem(key); } catch { return null; }
  }

  // A retained WindowProxy can point at a different document after navigation.
  // Check the live document, not just the initial src or the requested URL.
  function applyFrame(frame) {
    try {
      const doc = frame?.contentDocument;
      const expected = frame?.dataset.panelUrl;
      if (!doc?.head || !expected) return false;
      const url = new URL(doc.URL);
      const match = /^\/plugin\/([A-Za-z0-9][A-Za-z0-9_.-]{0,39})\//.exec(url.pathname);
      if (!match || url.origin !== location.origin || url.pathname !== expected) return false;
      if (!doc.documentElement.dataset.bridgePanel && frame.parentElement?.getAttribute('aria-busy') === 'true') {
        doc.documentElement.dataset.panelPreparing = 'true';
      }
      doc.documentElement.dataset.bridgePanel = match[1];
      doc.documentElement.dataset.theme = theme;
      if (root.dataset.expert) doc.documentElement.dataset.expert = root.dataset.expert;
      if (root.dataset.motion) doc.documentElement.dataset.motion = root.dataset.motion;
      if (match[1] === 'toolflow') {
        for (const element of doc.querySelectorAll('.developer-tool')) element.hidden = root.dataset.expert !== 'on';
      }
      for (const file of ['theme', 'theme-panel']) {
        if (doc.head.querySelector(`link[data-bridge-style="${file}"]`)) continue;
        const link = doc.createElement('link');
        link.rel = 'stylesheet';
        link.dataset.bridgeStyle = file;
        link.href = location.origin + '/static/' + file + '.css';
        doc.head.appendChild(link);
      }
      return true;
    } catch { return false; } // inaccessible, detached or mid-navigation
  }

  function render(next) {
    const resolved = next === 'system' ? (light?.matches ? 'porcelain' : 'ink') : next;
    if (mode === next && resolved === theme) return;
    mode = next;
    theme = resolved;
    root.dataset.theme = theme;
    root.dataset.themeMode = mode;
    if (meta) meta.content = chrome[theme];
    for (const picker of pickers) picker.value = mode;
    applyFrame(document.getElementById('panelFrame'));
    window.dispatchEvent(new CustomEvent('bridge:themechange', { detail: { mode, theme } }));
  }

  function set(next) {
    if (!modes.includes(next)) return false;
    try { localStorage.setItem(key, next); } catch { /* private mode: remember in this page */ }
    render(next);
    return true;
  }

  function bind() {
    for (const id of ['themePicker', 'toolbarTheme']) {
      const picker = document.getElementById(id);
      if (!picker) continue;
      pickers.push(picker);
      picker.value = mode;
      picker.addEventListener('change', () => set(picker.value));
    }
  }

  window.BridgeTheme = Object.freeze({ get: () => mode, set, applyFrame });
  const saved = read();
  render(modes.includes(saved) ? saved : 'system');
  const follow = () => { if (mode === 'system') render('system'); };
  if (light?.addEventListener) light.addEventListener('change', follow);
  else light?.addListener?.(follow);
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) render(modes.includes(event.newValue) ? event.newValue : 'system');
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, { once: true });
  else bind();
})();
