/* 框架面板扩展（agent-bridge web/static/panel.js）。
 *
 * 只做四件事：
 *  1. 父页面登录后把地址栏里的 ?t= 令牌清掉（cookie 已由服务端换取）；
 *  2. 从 /api/plugins 读面板元数据，动态生成桌面标签入口与「状态 → 插件」入口；
 *  3. #panel=<id> 深链、后退恢复、事件委托导航；
 *  4. 面板激活时隐藏生成条与主区，iframe 独立滚动（不让外层双滚动）。
 *
 * 约定：iframe 为同源 UI 隔离，不是权限隔离；URL 不带 token，鉴权靠 cookie。
 */
(function () {
  'use strict';

  var PANEL_PREFIX = '/plugin/';
  var generation = 0; // 关闭再打开同一个 iframe 时，Window 和 URL 都可能不变。
  var state = { panels: [], id: '', lastTab: 'gen', ready: false, localAdmin: false, host: null, frame: null, nav: null, main: null, genbar: null };
  var panelsSeq = 0;
  let transfer, centerDraft;

  // Only the active document owns #panelFrame and receives navigation payloads.
  const parked = new Map();
  const edited = new WeakSet();
  const workbenches = new Set(['toolflow', 'creative_studio', 'previz', 'extractor']);
  function deliver() {
    const frame = state.frame;
    if (!transfer || !state.localAdmin || transfer.id !== state.id ||
        frame.contentDocument?.URL !== location.origin + transfer.src ||
        frame.contentDocument.readyState !== 'complete') return;
    const data = transfer.payload;
    transfer = null;
    frame.contentWindow.receivePanelData?.(data);
  }

  function byId(id) { return document.getElementById(id); }

  function stripToken() {
    try {
      var url = new URL(location.href);
      if (!url.searchParams.has('t')) return;
      url.searchParams.delete('t');
      var next = url.pathname + (url.search || '') + url.hash;
      history.replaceState(history.state || null, '', next);
    } catch (e) { /* 老浏览器忽略 */ }
  }

  function text(v, max) {
    var s = v == null ? '' : String(v).replace(/[\u0000-\u001f\u007f]/g, ' ').trim();
    return max && s.length > max ? s.slice(0, max) : s;
  }

  function safePanel(raw) {
    if (!raw || typeof raw !== 'object') return null;
    var id = text(raw.id, 40);
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(id)) return null;
    var rawUrl = text(raw.url, 200);
    // URL 只能是本插件自己的静态前缀，且不允许 query/hash（令牌无处可带）
    var base = PANEL_PREFIX + id + '/';
    var url = rawUrl;
    try {
      var parsed = new URL(rawUrl, location.origin);
      if (parsed.origin !== location.origin || parsed.search || parsed.hash) return null;
      if (parsed.pathname !== base && parsed.pathname.indexOf(base) !== 0) return null;
      var rest = parsed.pathname.slice(base.length);
      if (rest) {
        var segments = rest.split('/');
        for (var i = 0; i < segments.length; i++) {
          var seg = '';
          try { seg = decodeURIComponent(segments[i]); } catch (err) { return null; }
          if (seg === '.' || seg === '..' || seg.indexOf('/') >= 0 || seg.indexOf('\\') >= 0) return null;
        }
      }
      url = parsed.pathname;
    } catch (err) { return null; }
    if (rawUrl !== base && rawUrl.indexOf(base) !== 0) return null;
    if (/[?#]/.test(rawUrl)) return null;
    return {
      id: id,
      title: text(raw.title, 40) || id,
      icon: text(raw.icon, 8) || '▣',
      url: url,
      order: Number.isFinite(Number(raw.order)) ? Number(raw.order) : 0
    };
  }

  function readPanels(data) {
    var src = (data && data.panels) || [];
    if (!Array.isArray(src) || !src.length) {
      var plugins = (data && data.plugins) || [];
      if (Array.isArray(plugins)) {
        plugins.forEach(function (p) {
          if (p && Array.isArray(p.panels)) src = src.concat(p.panels);
        });
      }
    }
    var out = [];
    var seen = Object.create(null);
    (Array.isArray(src) ? src : []).forEach(function (raw) {
      var panel = safePanel(raw);
      if (!panel || seen[panel.id]) return;
      seen[panel.id] = 1;
      out.push(panel);
    });
    out.sort(function (a, b) { return a.order - b.order || (a.id < b.id ? -1 : 1); });
    return out;
  }

  function loadPanelsState() {
    return fetch('/api/plugins', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) {
        if (!r || r.ok !== true) return { ok: false };
        return r.json().then(function (j) {
          if (!j || typeof j !== 'object' || Array.isArray(j) || j.ok === false) return { ok: false };
          var data = (j.ok === true && j.data && typeof j.data === 'object') ? j.data : j;
          var raw = null;
          if (Array.isArray(data.panels)) raw = data.panels;
          else if (Array.isArray(data.plugins)) {
            raw = [];
            data.plugins.forEach(function (p) {
              if (p && Array.isArray(p.panels)) raw = raw.concat(p.panels);
            });
          } else return { ok: false };
          return { ok: true, panels: readPanels({ panels: raw }), localAdmin: data.local_admin === true };
        }, function () { return { ok: false }; });
      }, function () { return { ok: false }; });
  }

  function currentTab() {
    var gear = byId('headerSettings');
    if (gear && gear.classList.contains('active')) return 'set';
    var active = document.querySelector('nav button[data-tab].active');
    return active ? active.dataset.tab : 'gen';
  }

  function mark(button, active) {
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else if (typeof button.removeAttribute === 'function') button.removeAttribute('aria-current');
  }

  function markTab(tab) {
    document.querySelectorAll('nav button').forEach(function (b) {
      if (b.dataset.tab) mark(b, b.dataset.tab === tab);
      if (b.dataset.panel) mark(b, false);
    });
    var gear = byId('headerSettings');
    if (gear) mark(gear, tab === 'set');
    document.querySelectorAll('section').forEach(function (s) { s.classList.remove('active'); });
    var section = byId('tab-' + tab);
    if (section) section.classList.add('active');
    var genbar = byId('genbar');
    if (genbar) genbar.style.display = tab === 'gen' ? 'flex' : 'none';
  }

  function markPanelButton(id) {
    document.querySelectorAll('#mobilePanels button').forEach(function (button) {
      mark(button, button.dataset.panelOpen === id);
    });
    document.querySelectorAll('nav button[data-panel]').forEach(function (b) {
      mark(b, !!id && b.dataset.panel === id);
    });
    if (id) document.querySelectorAll('nav button[data-tab]').forEach(function (b) { mark(b, false); });
    if (id) { var gear = byId('headerSettings'); if (gear) mark(gear, false); }
  }

  // Only the document for the most recent navigation can reveal the frame.
  var opening = null;
  function clearOpening() {
    if (opening) clearTimeout(opening.timeout);
    opening = null;
    state.host.classList.remove('panel-failed');
    state.host.setAttribute('aria-busy', 'false');
  }

  function preparePanel(src) {
    if (opening) clearTimeout(opening.timeout);
    var pending = opening = {src:src};
    state.host.setAttribute('aria-busy', 'true');
    state.host.classList.remove('panel-failed');
    pending.timeout = setTimeout(function () { failPanel(pending); }, 15000);
  }

  function failPanel(pending) {
    if (opening !== pending) return;
    state.host.classList.add('panel-failed');
    state.host.setAttribute('aria-busy','false');
  }

  function revealPanel() {
    var pending = opening;
    if (!pending) return;
    var frame = state.frame;
    var doc = frame.contentDocument;
    if (!doc || doc.URL === 'about:blank' || new URL(doc.URL).pathname !== pending.src) return;
    var links = Array.from(doc.querySelectorAll('link[data-bridge-style]'));
    if (links.length !== 2) { failPanel(pending); return; }
    function current() {
      return opening === pending && frame.contentDocument === doc && frame.dataset.panelUrl === pending.src;
    }
    function waitForStyle(link) {
      return new Promise(function (resolve, reject) {
        if (link.sheet) { resolve(); return; }
        link.addEventListener('load', resolve, {once:true});
        link.addEventListener('error', reject, {once:true});
      });
    }
    Promise.all(links.map(waitForStyle)).then(function () {
      if (!current()) return;
      // Commit the inherited palette with transitions suppressed before first paint.
      doc.documentElement.getBoundingClientRect();
      requestAnimationFrame(function () {
        if (!current()) return;
        doc.documentElement.removeAttribute('data-panel-preparing');
        requestAnimationFrame(function () {
          if (!current()) return;
          clearOpening();
        });
      });
    }, function () { if (current()) failPanel(pending); });
  }

  function watchFrame(frame) {
    frame.addEventListener('load', function () {
      if (frame !== state.frame || frame.contentDocument?.URL === 'about:blank') return;
      generation++;
      window.BridgeTheme?.applyFrame(frame);
      window.StudioImageDrop?.installPanel(frame);
      const doc = frame.contentDocument;
      const remember = () => edited.add(doc);
      doc?.addEventListener?.('input', remember, {capture:true, once:true});
      doc?.addEventListener?.('change', remember, {capture:true, once:true});
      revealPanel();
      deliver();
    });
  }

  function keepFrame() {
    const frame = state.frame, url = frame.dataset.panelUrl;
    if (!state.localAdmin || opening || !url || frame.contentDocument?.URL !== location.origin + url) return false;
    return workbenches.has(url.split('/')[2]) || edited.has(frame.contentDocument);
  }

  function switchFrame(src, keep) {
    const old = state.frame, next = parked.get(src);
    if (!keep && !next) return;
    // Moving an iframe in the DOM destroys its document, including canvas, undo and file inputs.
    if (keep) {
      old.removeAttribute('id');
      old.hidden = true;
      parked.set(old.dataset.panelUrl, old);
    } else {
      old.remove();
    }
    if (next) {
      parked.delete(src);
      clearOpening();
      state.frame = next;
      next.id = 'panelFrame';
      next.hidden = false;
    } else {
      const frame = old.cloneNode(false);
      frame.id = 'panelFrame';
      frame.hidden = false;
      delete frame.dataset.panelUrl;
      state.frame = frame;
      watchFrame(frame);
      state.host.appendChild(frame);
    }
  }

  function ensureHost() {
    if (state.host) return state.host;
    var host = byId('panelHost');
    if (!host) return null;
    state.host = host;
    state.frame = byId('panelFrame');
    if (state.frame) watchFrame(state.frame);
    var retry = byId('panelRetry');
    if (retry) retry.onclick = function () {
      if (!state.id || !opening) return;
      state.frame.dataset.panelUrl = '';
      openPanel(state.id, {history:'none'});
    };
    state.nav = document.querySelector('nav');
    state.main = document.querySelector('main');
    state.genbar = byId('genbar');
    return host;
  }

  function openPanel(id, opts) {
    opts = opts || {};
    var view = id;
    if (view === 'prompts') id = 'intake';
    var panel = null;
    for (var i = 0; i < state.panels.length; i++) {
      if (state.panels[i].id === id) { panel = state.panels[i]; break; }
    }
    var host = ensureHost();
    if (!panel || !host || !state.frame) return false;
    const src = panel.url;
    const switching = state.frame.dataset.panelUrl !== src;
    const keep = switching && keepFrame();
    if (state.id !== panel.id) window.BridgeWorkshop?.workflow?.beforeOpen(panel.id, keep);
    generation++;
    if (!state.id) state.lastTab = currentTab();

    if (state.id !== panel.id) watchQueue(false);
    state.id = panel.id;
    if (switching) {
      transfer = null;
      switchFrame(src, keep);
    }
    const replace = state.frame.dataset.panelUrl !== src;
    if (replace && state.localAdmin && state.frame.contentDocument?.URL === location.origin + '/plugin/extractor/') {
      const draft = state.frame.contentWindow.testCenterDraft?.();
      if (draft) centerDraft = {instance:byId('instanceSel')?.value, value:structuredClone(draft)};
    }
    if (replace || opts.payload) {
      const saved = replace && id === 'extractor' && centerDraft && centerDraft.instance === byId('instanceSel')?.value && centerDraft.value;
      const payload = saved ? {draft:saved, ...opts.payload} : opts.payload;
      transfer = payload && {id, src, payload};
    }
    state.frame.dataset.libraryView = view;
    if (id === 'intake' && state.frame.dataset.panelUrl === src) {
      state.frame.contentWindow.postMessage({type:'bridge.library',view:view}, location.origin);
    }
    // 仅外层路由写历史，否则后退时 iframe 已切换但地址仍是旧面板。
    if (replace) {
      preparePanel(src);
      state.frame.dataset.panelUrl = src;
      state.frame.contentWindow.location.replace(src);
    }
    state.frame.setAttribute('title', view === 'prompts' ? '提示词库' : panel.title);
    // Reopening a cached panel causes no load event.
    window.BridgeTheme?.applyFrame(state.frame);
    host.hidden = false;
    if (state.main) state.main.hidden = true;
    if (state.genbar) state.genbar.style.display = 'none';
    document.body.classList.add('panel-open');
    markPanelButton(panel.id);
    window.BridgeDirectory?.(state.panels, view, state.localAdmin);
    if (!replace) deliver();
    if (!replace && switching) {
      const frame = state.frame;
      // A workflow transfer is queued by the caller immediately after open() returns.
      queueMicrotask(() => {
        if (frame === state.frame && state.id === id) frame.contentWindow.resumeWorkflow?.();
      });
    }

    var hash = '#panel=' + encodeURIComponent(view);
    if (opts.history === 'push') {
      if (location.hash !== hash) history.pushState({ panel: panel.id }, '', hash);
    } else if (opts.history === 'replace') {
      if (location.hash !== hash) history.replaceState({ panel: panel.id }, '', hash);
    }
    return true;
  }

  function openTab(tab, opts) {
    var valid = Array.from(document.querySelectorAll('nav button[data-tab]')).some(function (b) {
      return b.dataset.tab === tab;
    }) || tab === 'set';
    if (!valid || !byId('tab-' + tab)) return false;
    var host = ensureHost();
    generation++;
    state.id = '';
    transfer = null;
    state.lastTab = tab;
    if (host) host.hidden = true;
    if (state.main) state.main.hidden = false;
    document.body.classList.remove('panel-open');
    markPanelButton('');
    markTab(tab);
    window.BridgeDirectory?.(state.panels, tab, state.localAdmin);
    var mode = (opts || {}).history || 'push';
    if (mode !== 'none') {
      var url = new URL(location.href);
      url.hash = '';
      url.searchParams.delete('setup');
      url.searchParams.set('tab', tab);
      if (url.href !== location.href) {
        if (mode === 'replace') history.replaceState({tab: tab}, '', url);
        else history.pushState({tab: tab}, '', url);
      }
    }
    activateStudioTab(tab);
    return true;
  }

  function closePanel(opts) {
    if (state.id) openTab(state.lastTab, opts);
  }

  function syncFromHash() {
    var tab = new URLSearchParams(location.search).get('tab') || 'gen';
    var match = /^#panel=([^&]+)$/.exec(location.hash || '');
    if (match) {
      if (!state.ready) return;
      var id = '';
      try { id = decodeURIComponent(match[1]); } catch (e) { /* invalid fragment */ }
      if (id === 'viewer') { openTab('gal', {history:'replace'}); return; }
      if (openPanel(id, {history: 'none'})) return;
      history.replaceState(null, '', location.pathname + location.search);
    }
    if (state.id || tab !== currentTab()) {
      if (!openTab(tab, {history: 'none'})) openTab('gen', {history: 'none'});
    }
  }

  function makeNavButton(panel) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute('data-panel', panel.id);
    btn.setAttribute('title', panel.title);
    var iconId = panel.id === 'lora_hub' ? 'lora' : panel.id;
    var ns = 'http://www.w3.org/2000/svg';
    var ico = document.createElementNS(ns, 'svg');
    ico.setAttribute('class', 'ico');
    ico.setAttribute('aria-hidden', 'true');
    var use = document.createElementNS(ns, 'use');
    use.setAttribute('href', byId('bi-' + iconId) ? '#bi-' + iconId : '#bi-panel');
    ico.appendChild(use);
    btn.appendChild(ico);
    btn.appendChild(document.createTextNode(panel.title));
    return btn;
  }

  function renderNav() {
    var nav = document.querySelector('nav');
    if (!nav) return;
    nav.querySelectorAll('button[data-panel]').forEach(function (b) { b.remove(); });
    var listed = state.panels.filter(p => p.id !== 'annotations' &&
      (p.id !== 'style' || !state.panels.some(item => item.id === 'intake')));
    if (listed.some(p => p.id === 'intake')) listed.push({id:'prompts', title:'提示词库'});
    listed.forEach(function (p) { nav.appendChild(makeNavButton(p)); });
    var mobile = byId('mobilePanels');
    mobile.replaceChildren();
    listed.forEach(function (panel) {
      var btn = document.createElement('button');
      btn.setAttribute('data-panel-open', panel.id);
      btn.textContent = panel.title;
      mobile.appendChild(btn);
    });
    byId('panelGroup').hidden = !listed.length;
    const selected = state.id === 'intake' ? state.frame.dataset.libraryView : state.id;
    window.BridgeDirectory?.(state.panels, selected || currentTab(), state.localAdmin);
  }

  function renderStatusCard() {
    var box = byId('pluginBox');
    var old = byId('panelEntryBox');
    if (old) {
      if (typeof old.remove === 'function') old.remove();
      else if (old.parentNode && typeof old.parentNode.removeChild === 'function') old.parentNode.removeChild(old);
    }
    if (!box || !state.panels.length) return;
    var card = typeof box.closest === 'function' ? box.closest('.card') : null;
    if (!card) return;
    var wrap = document.createElement('div');
    wrap.id = 'panelEntryBox';
    var title = document.createElement('h2');
    title.textContent = '插件面板';
    wrap.appendChild(title);
    state.panels.forEach(function (p) {
      var row = document.createElement('div');
      row.className = 'kv';
      var name = document.createElement('span');
      name.textContent = p.title;
      row.appendChild(name);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'hbtn';
      btn.setAttribute('data-panel-open', p.id);
      btn.setAttribute('aria-label', '打开 ' + p.title);
      btn.textContent = '打开';
      row.appendChild(btn);
      wrap.appendChild(row);
    });
    var hint = document.createElement('div');
    hint.className = 'hint';
    hint.textContent = '面板在页面内打开，地址栏会同步 #panel=<id>，可用后退返回。';
    wrap.appendChild(hint);
    card.insertBefore(wrap, card.firstChild);
  }

  function handleOpenById(id, payload) {
    if (payload && !state.localAdmin) return false;
    return openPanel(id, { history:'push', payload:payload && structuredClone(payload) });
  }

  window.TestCenter = {
    open:payload => handleOpenById('extractor', payload),
    workflow:() => document.querySelector('#wfChips .chip.active')?.dataset.id
  };

  function applyPanels(result, seq) {
    if (seq !== panelsSeq || !result || !result.ok) return false;
    var wasReady = state.ready;
    var prevId = state.id;
    const lostAdmin = state.localAdmin && result.localAdmin !== true;
    state.panels = result.panels || [];
    state.localAdmin = result.localAdmin === true;
    const enabled = new Set(state.panels.map(panel => panel.url));
    for (const [url, frame] of parked) {
      if (!state.localAdmin || !enabled.has(url)) {
        frame.remove();
        parked.delete(url);
      }
    }
    if (!state.localAdmin || !enabled.has('/plugin/extractor/')) centerDraft = null;
    const current = state.frame?.dataset.panelUrl;
    const expired = current && (lostAdmin || !enabled.has(current));
    if (expired) {
      clearOpening();
      transfer = null;
      delete state.frame.dataset.panelUrl;
      state.frame.contentWindow.location.replace('about:blank');
    }
    const adapt = byId('flowAdapt');
    if (adapt) adapt.hidden = !state.localAdmin || !state.panels.some(panel => panel.id === 'toolflow');
    state.ready = true;
    renderNav();
    renderStatusCard();
    if (typeof renderPanelSettings === 'function') {
      renderPanelSettings(state.panels, state.localAdmin === true);
    }
    if (prevId && (expired || !state.panels.some(function (p) { return p.id === prevId; }))) {
      if (!openTab(state.lastTab, { history: 'replace' })) {
        if (!openTab('gen', { history: 'replace' })) {
          var host = ensureHost();
          if (host) host.hidden = true;
          state.id = '';
        }
      }
    } else if (prevId) {
      markPanelButton(prevId);
    }
    if (!wasReady) syncFromHash();
    return true;
  }

  function refresh(snapshot) {
    var seq = ++panelsSeq;
    if (snapshot && Array.isArray(snapshot.panels) && typeof snapshot.local_admin === 'boolean') {
      return Promise.resolve(applyPanels({
        ok: true, panels: readPanels({ panels: snapshot.panels }), localAdmin: snapshot.local_admin
      }, seq));
    }
    return loadPanelsState().then(function (result) {
      if (seq !== panelsSeq) return false;
      if (!result || !result.ok) return false;
      return applyPanels(result, seq);
    });
  }

  function bind() {
    // 事件委托：nav（标签 + 面板）、状态卡按钮都走同一条路径
    var gear = byId('headerSettings');
    if (gear) {
      gear.addEventListener('click', function (ev) {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        openTab('set');
      });
    }
    var nav = document.querySelector('nav');
    if (nav) {
      nav.addEventListener('click', function (ev) {
        var t = ev.target instanceof Element ? ev.target.closest('button') : null;
        if (!t) return;
        if (t.dataset.panel) {
          ev.preventDefault();
          handleOpenById(t.dataset.panel);
        } else if (t.dataset.tab) {
          openTab(t.dataset.tab);
        }
      }, true);

      // 键盘激活：button 原生支持 Enter/Space，这里只补 hash 同步前的关闭逻辑
      nav.addEventListener('keydown', function (ev) {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        var t = ev.target instanceof Element ? ev.target.closest('button[data-panel]') : null;
        if (t) { ev.preventDefault(); handleOpenById(t.dataset.panel); }
      });
    }

    document.addEventListener('click', function (ev) {
      var t = ev.target instanceof Element ? ev.target.closest('[data-panel-open]') : null;
      if (!t) return;
      ev.preventDefault();
      handleOpenById(t.getAttribute('data-panel-open'));
    });

    window.addEventListener('hashchange', syncFromHash);
    window.addEventListener('popstate', syncFromHash);
  }

  function boot() {
    stripToken();
    ensureHost();
    bind();
    openTab(new URLSearchParams(location.search).get('tab') || 'gen', {history:'none'});
    var seq = ++panelsSeq;
    loadPanelsState().then(function (result) {
      if (seq !== panelsSeq) return;
      if (!result || !result.ok) { state.ready = false; return; }
      applyPanels(result, seq);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  // 供测试/排错查看状态（不含敏感数据）
  window.agentBridgePanels = {
    list: function () { return state.panels.map(function (p) { return { id: p.id, title: p.title, order: p.order }; }); },
    open: handleOpenById,
    openScene: function (doc, scene) {
      if (!state.localAdmin || !state.id) return false;
      const active = state.frame.contentDocument;
      const source = state.id === 'creative_studio' ? active.querySelector('#sceneDesk iframe')?.contentDocument :
        state.id === 'previz' ? active : null;
      if (!source || doc !== source || doc.location.pathname !== '/plugin/previz/') return false;
      // Keep the renderer in the mounted preview. Rasterize only channels selected for upload.
      return openPanel('toolflow', {history:'push', payload:{scene}});
    },
    libraryView: function (doc, name) {
      if (state.id !== 'intake' || doc !== state.frame?.contentDocument) return;
      const view = name === 'prompts' ? 'prompts' : 'intake';
      if (state.frame.dataset.libraryView === view) return;
      state.frame.dataset.libraryView = view;
      state.frame.setAttribute('title', view === 'prompts' ? '提示词库' : '画风库');
      history.replaceState({panel:view}, '', '#panel=' + view);
      window.BridgeDirectory?.(state.panels, view, state.localAdmin);
    },
    openTab: openTab,
    close: function () { closePanel({ history: 'replace' }); },
    generation: function () { return generation; },
    localAdmin: function () { return state.localAdmin; },
    current: function () { return state.id; },
    refresh: refresh,
    ready: function () { return state.ready; }
  };
})();
