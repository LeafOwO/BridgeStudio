(function () {
  'use strict';
  window.__PREVIZ_READY__ = false;
  window.__PREVIZ_ERROR__ = '';
  fetch('boot.json', { cache: 'no-store', credentials: 'omit' })
    .then((r) => { if (!r.ok) throw new Error('boot.json HTTP ' + r.status); return r.json(); })
    .then((catalog) => {
      const engine = window.PrevizEngine.create(catalog);
      engine.loadScenePreset('human_scale');
      engine.setTool('select');
      engine.applyColorTheme('blueprint');
      window.Previz = { version: '1.0.0', engine, catalog, applyCatalog(c) { this.catalog = c; engine.setCatalog(c); } };
      window.FRUSTUM_API = window.PrevizEngine.createFrustumApi(engine, {});
      window.__PREVIZ_READY__ = true;
    })
    .catch((err) => {
      window.__PREVIZ_ERROR__ = String(err && err.message || err);
    });
})();
