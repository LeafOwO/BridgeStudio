/* 抽取器终端 · 页面逻辑（三模式：plugin / standalone / file 离线）。
 *
 * 铁律：
 *  - 只用 textContent / createElement / setAttribute 建 DOM，不拼 innerHTML。
 *  - 页面只请求根绝对路径 /api/extractor/v1/；file:// 模式零网络请求。
 *  - 发送体固定 {library_id,entry_id,workflow,params,render}；params 不覆盖 prompt_slot。
 *  - 模式只由 capabilities 判定，不用 fetch 失败猜。
 */
(function () {
  'use strict';

  var C = window.ExtractorCore;
  if (!C) { document.body.textContent = '核心脚本未加载'; return; }

  /* ---------------- 基础工具 ---------------- */

  function $(sel, root) { return (root || document).querySelector(sel); }

  function append(node, children) {
    for (var i = 0; i < children.length; i++) {
      var child = children[i];
      if (child == null || child === false) continue;
      if (Array.isArray(child)) { append(node, child); continue; }
      if (child instanceof Node) node.appendChild(child);
      else node.appendChild(document.createTextNode(String(child)));
    }
  }

  function el(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v == null || v === false) return;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k === 'value') node.value = v;
        else if (k === 'checked') node.checked = !!v;
        else if (k === 'dataset') Object.keys(v).forEach(function (d) { node.dataset[d] = String(v[d]); });
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, String(v));
      });
    }
    append(node, Array.prototype.slice.call(arguments, 2));
    return node;
  }

  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }

  function setText(node, text) { if (node) node.textContent = text == null ? '' : String(text); }

  var toastTimer = null;
  function toast(msg, ms) {
    var t = $('#toast');
    if (!t) return;
    t.textContent = msg == null ? '' : String(msg);
    t.classList.add('on');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove('on'); }, ms || 2400);
  }

  function storeGet(key, fallback) {
    try {
      var raw = window.localStorage.getItem(key);
      return raw == null ? fallback : JSON.parse(raw);
    } catch (e) { return fallback; }
  }
  function storeSet(key, value) {
    try { window.localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* 隐身模式忽略 */ }
  }

  var PREFS_KEY = 'extractor.prefs.v1';
  var prefs = storeGet(PREFS_KEY, {}) || {};

  function savePrefs() {
    storeSet(PREFS_KEY, {
      lib: S.libId || '',
      libs: Array.isArray(S.libIds) ? S.libIds.slice() : [],
      multi: !!S.multi,
      wf: S.wfId || '',
      demo: S.demoEnabled !== false,
      aspect: S.aspectValue || ''
    });
  }

  function entryLib(entry) {
    return String((entry && (entry.library_id || entry.library)) || S.libId || '');
  }

  function libFromEntryId(id) {
    var text = String(id || '');
    var cut = text.indexOf(':');
    if (cut > 0) {
      var candidate = text.slice(0, cut);
      var hit = S.libraries.filter(function (lib) { return String(lib.id) === candidate; })[0];
      if (hit) return String(hit.id);
    }
    return S.libId;
  }

  /* ---------------- 全局状态 ---------------- */

  var S = {
    protocol: location.protocol,
    mode: 'unknown',
    caps: null,
    base: '',
    options: { workflows: [], aspects: [] },
    workflows: [],
    wfId: '',
    libraries: [],
    libId: '',
    libIds: Array.isArray(prefs.libs) ? prefs.libs.slice() : [],
    multi: !!prefs.multi,
    entries: [],
    nextCursor: null,
    cursorStack: [],
    total: 0,
    query: '',
    scope: 'all',
    selected: null,
    selectedText: '',
    selectedLoading: false,
    textCache: Object.create(null),
    favSet: new Set(),
    settings: null,
    settingsKeys: [],
    dataRoot: null,
    settingsWritable: false,
    demoEnabled: prefs.demo !== false,
    demo: null,
    demoEntries: [],
    busy: false,
    sending: false,
    sendTimer: null,
    sendPolls: 0,
    aspectValue: prefs.aspect || '',
    defaultAspect: '',
    canWrite: false,
    comfyUp: false,
    historyLoaded: false
  };

  /* ---------------- 网络层 ---------------- */

  function ApiError(err) { this.name = 'ApiError'; this.code = err.code; this.message = err.message; this.hint = err.hint || ''; this.status = err.status; }
  ApiError.prototype = Object.create(Error.prototype);

  function fail(status, json) {
    var info = C.parseApiError(status, json);
    return new ApiError(info);
  }

  async function request(path, opts) {
    opts = opts || {};
    if (S.mode === 'offline') throw new ApiError({ code: 'OFFLINE', message: '离线模式不发请求', status: 0 });
    var url = S.base + path;
    var init = { method: opts.method || 'GET', credentials: 'same-origin', cache: 'no-store', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
      init.method = opts.method || 'POST';
    }
    var res;
    try {
      res = await fetch(url, init);
    } catch (e) {
      throw new ApiError({ code: 'NETWORK', message: '连接不上服务（' + (e && e.message ? e.message : '网络错误') + '）', status: 0 });
    }
    var json = null;
    try { json = await res.json(); } catch (e) { json = null; }
    if (!res.ok) {
      var e = fail(res.status, json);
      if (res.status === 401) markAuthLost(e.message);
      throw e;
    }
    if (json && json.ok === false) throw fail(res.status, json);
    if (json && json.ok === true && Object.prototype.hasOwnProperty.call(json, 'data')) return json.data;
    return json;
  }

  function markAuthLost(msg) {
    S.canWrite = false;
    setBadge('#modeBadge', '未登录', 'err');
    setState('unauth', msg || '登录已失效，请刷新页面重新登录', [
      { label: '刷新页面', act: 'reload' }
    ]);
  }

  /* ---------------- 状态 UI ---------------- */

  function setBadge(sel, text, tone) {
    var node = $(sel);
    if (!node) return;
    node.textContent = text;
    node.className = 'badge' + (tone ? ' ' + tone : '');
  }

  function setStatus(text) { setText($('#statusText'), text); }

  function setState(kind, text, actions) {
    var host = $('#listState');
    if (!host) return;
    clear(host);
    if (!kind) { host.hidden = true; return; }
    host.hidden = false;
    host.appendChild(el('div', { text: text }));
    if (actions && actions.length) {
      var row = el('div', { class: 'rowline', style: 'justify-content:center' });
      actions.forEach(function (a) {
        row.appendChild(el('button', { type: 'button', class: 'btn', 'data-act': a.act, text: a.label }));
      });
      host.appendChild(row);
    }
  }

  function modeLabel() {
    if (S.mode === 'plugin') return '插件模式';
    if (S.mode === 'standalone') return '独立模式';
    if (S.mode === 'offline') return '离线浏览';
    return '未连接';
  }

  function applyModeChrome() {
    setBadge('#modeBadge', modeLabel(), S.mode === 'unknown' ? 'err' : (S.mode === 'offline' ? 'warn' : 'ok'));
    var dot = $('#connDot');
    dot.className = 'dot ' + (S.mode === 'unknown' ? 'off' : (S.mode === 'offline' ? 'warn' : 'on'));
    if (S.mode === 'offline') {
      setBadge('#comfyBadge', '不发请求', 'warn');
    } else {
      setBadge('#comfyBadge', S.comfyUp ? 'ComfyUI 在线' : 'ComfyUI 离线', S.comfyUp ? 'ok' : 'warn');
    }
    var composer = $('#composer');
    if (composer && !S.canWrite) { composer.hidden = true; }
    $('#btnCompose').disabled = !S.canWrite;
    $('#btnCompose').title = S.canWrite ? '' : '当前模式不能保存';
    var importBtn = document.querySelector('[data-act="open-import"]');
    if (importBtn) importBtn.disabled = !S.canWrite;
  }

  /* ---------------- 启动 ---------------- */

  async function boot() {
    var bootNode = $('#boot');
    try {
      // 离线模式只由 file: 协议触发；http(s) 下的 ?offline=1 不再生效，
      // 否则页面仍会请求 capabilities / 示例文件，离线承诺不成立。
      if (S.protocol === 'file:') {
        S.mode = 'offline';
        S.base = '';
        S.caps = { mode: 'offline', api_version: 1, version: 'offline', can_write: false, data_root_writable: false, comfy_up: false, limits: {} };
        S.canWrite = false;
        S.comfyUp = false;
        S.options = { workflows: [{ id: 'demo', name: '示例工作流', prompt_slot: 'text', fields: [] }], aspects: ['1:1', '4:3', '3:4', '16:9', '9:16'] };
        S.workflows = S.options.workflows;
        S.wfId = S.workflows[0].id;
        S.demo = await loadDemo();
        S.demoEntries = S.demo ? normalizeDemo(S.demo) : [];
        S.libraries = [{ id: 'demo', name: (S.demo && S.demo.library && S.demo.library.name) || '示例库（合成）', count: S.demoEntries.length }];
        S.libId = 'demo';
        S.libIds = ['demo'];
        rebuildFreeEntries();
        setStatus('离线浏览：不发请求，保存与发送已禁用');
      } else {
        S.base = C.apiBase(location.origin);
        S.caps = await request('capabilities');
        S.mode = C.modeFrom(S.protocol, S.caps);
        if (S.mode === 'unknown') throw new ApiError({ code: 'BAD_CAPS', message: '服务返回了无法识别的模式', status: 0 });
        S.canWrite = C.canWrite(S.mode, S.caps);
        S.comfyUp = C.comfyReady(S.mode, S.caps);
        await Promise.all([loadLibraries(), loadOptions(), loadSettings()]);
      }

      applyModeChrome();
      renderLibraries();
      renderWorkflowSelect();
      renderEntries();
      setText($('#prevText'), '从左侧选一条查看正文');
      renderSendForm();
      bootNode.hidden = true;
      bind();
      if (notes && S.mode==='plugin' && S.canWrite) {
        notes.indexLink($('#scope').parentNode,'extractor');
        if(jump?.type==='extractor') jumpEntry(jump.parts).catch(e=>toast(e.message));
      }
      if (S.mode !== 'offline' && !S.canWrite) setStatus('只读账号：可以浏览、复制、导出');
      if (S.mode !== 'offline' && S.caps && S.caps.data_root_writable === false) {
        toast('数据目录不可写，保存和导入会失败', 4200);
      }
    } catch (e) {
      bootNode.hidden = false;
      bootNode.className = 'boot err';
      clear(bootNode);
      bootNode.appendChild(el('div', { text: '连接失败：' + (e && e.message ? e.message : e) }));
      bootNode.appendChild(el('div', { class: 'hint', text: '确认服务已启动、登录有效，然后刷新。' }));
      bootNode.appendChild(el('button', { type: 'button', class: 'btn', 'data-act': 'reload', text: '刷新' }));
      setBadge('#modeBadge', '连接失败', 'err');
      bind();
    }
  }

  async function loadDemo() {
    var inline = document.getElementById('demoData');
    if (inline && inline.textContent && inline.textContent.trim()) {
      try { return JSON.parse(inline.textContent); } catch (e) { return null; }
    }
    if (location.protocol !== 'file:') {
      try {
        var res = await fetch('examples/demo.json', { cache: 'no-store', credentials: 'omit' });
        if (res.ok) return await res.json();
      } catch (e) { /* 没有示例文件就按空库处理 */ }
    }
    return null;
  }

  function normalizeDemo(demo) {
    var lib = (demo && demo.library) || {};
    var list = Array.isArray(lib.entries) ? lib.entries : [];
    return list.map(function (e, i) {
      var id = String(e.id || ('demo:' + (i + 1)));
      return {
        id: id,
        name: String(e.name || ('示例 #' + (i + 1))),
        tag: String(e.tag || '示例'),
        volume: String(e.volume || 'demo'),
        chars: String(e.text || '').length,
        text: String(e.text || ''),
        favorite: !!e.favorite
      };
    });
  }

  function rebuildFreeEntries() {
    if (S.mode !== 'offline') return;
    S.entries = S.demoEnabled ? S.demoEntries.slice() : [];
    S.total = S.entries.length;
    S.nextCursor = null;
    S.demoEntries.forEach(function (e) { S.textCache[e.id] = e.text; });
  }

  /* ---------------- 数据加载 ---------------- */

  async function loadLibraries() {
    var data = await request('libraries');
    var list = (data && (data.libraries || data.items)) || [];
    S.libraries = Array.isArray(list) ? list : [];
    var existing = S.libraries.map(function (l) { return String(l.id); });
    var wanted = (S.libIds && S.libIds.length ? S.libIds : (Array.isArray(prefs.libs) ? prefs.libs : []))
      .map(function (id) { return String(id); })
      .filter(function (id, index, arr) { return existing.indexOf(id) >= 0 && arr.indexOf(id) === index; });
    if (!wanted.length) {
      var preferred = S.libId || prefs.lib || '';
      wanted = existing.indexOf(preferred) >= 0 ? [preferred] : (existing[0] ? [existing[0]] : []);
    }
    S.libIds = wanted;
    S.libId = wanted[0] || '';
    await loadEntries(true);
  }

  async function loadOptions() {
    try {
      var data = await request('options');
      var o = data || {};
      S.options = {
        workflows: Array.isArray(o.workflows) ? o.workflows : [],
        aspects: Array.isArray(o.aspects) ? o.aspects : [],
        default_workflow: o.default_workflow || '',
        default_aspect: o.default_aspect || ''
      };
    } catch (e) {
      S.options = { workflows: [], aspects: [] };
      toast('读取工作流选项失败：' + e.message, 3200);
    }
    S.workflows = S.options.workflows;
    S.defaultAspect = String(S.options.default_aspect || '');
    var wanted = S.wfId || prefs.wf || String(S.options.default_workflow || '');
    var has = S.workflows.some(function (w) { return w.id === wanted; });
    if (!has && S.options.default_workflow) {
      has = S.workflows.some(function (w) { return w.id === S.options.default_workflow; });
      if (has) wanted = S.options.default_workflow;
    }
    S.wfId = has ? wanted : ((S.workflows[0] && S.workflows[0].id) || '');
  }

  async function loadSettings() {
    try {
      var data = await request('settings');
      S.settings = (data && data.settings) || data || {};
      S.settingsKeys = (data && Array.isArray(data.keys)) ? data.keys : [];
      S.settingsWritable = data && data.writable !== undefined ? !!data.writable : S.canWrite;
    } catch (e) {
      S.settings = null;
      S.settingsWritable = false;
    }
    try {
      S.dataRoot = await request('data_root');
    } catch (e) {
      S.dataRoot = null;   // 独立模式只有 GET；缺接口时退回只读展示
    }
    renderSettings();
  }

  function syncFavorites(items) {
    const values = new Map();
    for (const item of items) {
      if (!item || typeof item.favorite !== 'boolean') continue;
      const key = C.entryKey(entryLib(item), item.id);
      values.set(key, item.favorite);
      if (item.favorite) S.favSet.add(key); else S.favSet.delete(key);
    }
    if (!values.size) return;
    // Pagination can retain an earlier row; a preview can hold the pre-refresh object.
    const selected = S.selected;
    const selectedKey = selected && C.entryKey(entryLib(selected), selected.id);
    for (const row of S.entries) {
      if (!row) continue;
      const key = C.entryKey(entryLib(row), row.id);
      if (values.has(key)) row.favorite = values.get(key);
    }
    if (selected && values.has(selectedKey)) {
      selected.favorite = values.get(selectedKey);
      renderPreviewHeader(selected);
      updateFavButton();
    }
  }

  async function loadEntries(reset, opts) {
    opts = opts || {};
    if (S.mode === 'offline') { rebuildFreeEntries(); renderEntries(); return; }
    if (!S.libIds.length) { S.entries = []; S.nextCursor = null; renderEntries(); return; }
    var q = 'entries?library=' + encodeURIComponent(S.libIds.join(','));
    if (opts.query) q += '&q=' + encodeURIComponent(opts.query);
    if (opts.favorite) q += '&favorite=1';
    if (!reset && S.nextCursor) q += '&cursor=' + encodeURIComponent(S.nextCursor);
    setStatus('加载条目…');
    try {
      var data = await request(q);
      var items = (data && data.items) || [];
      if (reset) {
        S.entries = items.slice();
        S.cursorStack = [];
      } else {
        S.entries = C.mergeEntries(S.entries, items);
        S.cursorStack.push(S.nextCursor);
      }
      S.nextCursor = data ? data.next_cursor || null : null;
      if (data && typeof data.total === 'number') S.total = data.total;
      else S.total = S.entries.length;
      items.forEach(function (e) {
        if (e && !e.library_id) e.library_id = entryLib(e);
      });
      syncFavorites(items);
      setStatus(items.length ? '已加载 ' + S.entries.length + ' / ' + S.total + ' 条' : '没有条目');
      renderEntries();
    } catch (e) {
      if (e.status === 401) return;
      setState('error', '加载条目失败：' + e.message, [{ label: '重试', act: 'reload-entries' }]);
      setStatus('加载失败');
    }
  }

  function entriesQuery() {
    return { query: S.query, favorite: S.scope === 'favorites' };
  }

  /* ---------------- 库 / 列表渲染 ---------------- */

  function renderLibraries() {
    var host = $('#libBar');
    clear(host);
    if (!S.libraries.length) { host.hidden = true; return; }
    host.hidden = false;
    var multiBtn = el('button', {
      type: 'button',
      class: 'libbtn' + (S.multi ? ' active' : ''),
      'data-act': 'toggle-multi',
      title: '多选：可选一个或多个库一起浏览/抽取',
      'aria-pressed': S.multi ? 'true' : 'false'
    }, el('span', { text: S.multi ? '多选 · 开' : '多选' }));
    host.appendChild(multiBtn);
    if (S.multi) {
      host.appendChild(el('button', {
        type: 'button',
        class: 'libbtn',
        'data-act': 'select-all-libs',
        text: '全部库'
      }));
    }
    S.libraries.forEach(function (lib) {
      var count = lib.count != null ? lib.count : (lib.entries != null ? lib.entries : '');
      var active = S.libIds.indexOf(String(lib.id)) >= 0;
      var btn = el('button', {
        type: 'button',
        class: 'libbtn' + (active ? ' active' : ''),
        'data-act': 'switch-lib',
        dataset: { lib: lib.id },
        'aria-pressed': active ? 'true' : 'false'
      }, el('span', { text: lib.name || lib.id }));
      if (count !== '') btn.appendChild(el('span', { class: 'cnt', text: String(count) }));
      host.appendChild(btn);
    });
  }

  function currentWorkflow() {
    for (var i = 0; i < S.workflows.length; i++) {
      if (S.workflows[i].id === S.wfId) return S.workflows[i];
    }
    return S.workflows[0] || null;
  }

  function renderWorkflowSelect() {
    var host = $('#paramRows');
    if (!host) return;
    clear(host);
    var wf = currentWorkflow();
    var standalone = S.mode === 'standalone';

    if (S.workflows.length > 1) {
      host.appendChild(fieldRow('workflow', '工作流', 'select', null, {
        value: S.wfId,
        options: S.workflows.map(function (w) { return { value: w.id, label: w.name || w.id }; })
      }));
    }

    if (!wf) {
      host.appendChild(el('div', { class: 'hint', text: '没有可用的工作流，发送已禁用。' }));
      return;
    }

    if (!standalone) {
      host.appendChild(fieldRow('__character', '角色（可选）', 'text', '用于替换正文里的角色占位符', { value: storeGet('extractor.character', '') || '' }));
      if (S.options.slot_profiles && S.options.slot_profiles.length) {
        host.appendChild(fieldRow('__slot_profile', '槽位档案', 'select', null, {
          value: storeGet('extractor.slot_profile', 'default') || 'default',
          options: S.options.slot_profiles.map(function (p) { return { value: String(p), label: String(p) }; })
        }));
      } else {
        var profileDefault = storeGet('extractor.slot_profile', '') ||
          (S.settings && S.settings.slot_profile) || 'default';
        host.appendChild(fieldRow('__slot_profile', '槽位档案', 'text', '默认 default', { value: profileDefault }));
      }
      host.appendChild(fieldRow('__slot_seed', '槽位种子', 'number', '同一种子得到同一套槽位', { value: storeGet('extractor.slot_seed', 0), min: 0, step: 1 }));
    }

    var aspectTarget = C.resolveAspect(S.options, wf);
    var aspectVals = C.aspectValues(S.options, wf, aspectTarget);
    var aspectRow = null;
    if (aspectTarget.kind !== 'none' && aspectVals.length) {
      var aspectPick = aspectVals.indexOf(S.aspectValue) >= 0 ? S.aspectValue
        : (aspectVals.indexOf(S.defaultAspect) >= 0 ? S.defaultAspect : (aspectVals[0] || ''));
      aspectRow = fieldRow('__aspect', '画幅', 'select', null, {
        value: aspectPick,
        options: aspectVals.map(function (v) { return { value: v, label: v }; })
      });
      host.appendChild(aspectRow);
    } else if (aspectTarget.kind !== 'none') {
      aspectRow = fieldRow('__aspect', '画幅', 'text', null, { value: S.aspectValue || '' });
      host.appendChild(aspectRow);
    }

    // 工作流字段：负向 / LoRA / seed 放基础区，其余进高级折叠。
    var slotKey = String(wf.prompt_slot || '');
    var excluded = {};
    excluded[slotKey] = 1;
    excluded.text = 1;
    excluded.prompt = 1;
    if (aspectTarget.kind === 'field' && aspectTarget.field) excluded[aspectTarget.field] = 1;
    if (aspectTarget.kind === 'size') {
      if (aspectTarget.widthKey) excluded[aspectTarget.widthKey] = 1;
      if (aspectTarget.heightKey) excluded[aspectTarget.heightKey] = 1;
    }
    var advanced = [];
    (wf.fields || []).forEach(function (f) {
      if (!f || !f.key || excluded[f.key]) return;
      var type = String(f.type || 'text');
      var isNegative = f.key === 'negative';
      var isLora = type === 'loras' || type === 'lora_stack';
      var isSeed = type === 'seed';
      var row = fieldRow(f.key, f.label || f.key, type, f.hint || '', {
        value: f.default !== undefined && f.default !== null ? f.default : '',
        options: f.options,
        min: f.min, max: f.max, step: f.step,
        datalist: isLora && Array.isArray(f.options) ? ('lora-' + f.key) : null
      });
      if (type === 'textarea' || isNegative || type === 'text') row.classList.add('wide');
      if (isNegative || isLora || isSeed) host.appendChild(row);
      else advanced.push(row);
    });

    var advBox = $('#advancedBox');
    var advRows = $('#advancedRows');
    clear(advRows);
    if (advanced.length) {
      advanced.forEach(function (r) { advRows.appendChild(r); });
      advBox.hidden = false;
    } else {
      advBox.hidden = true;
      advBox.open = false;
    }
  }

  function fieldRow(key, label, type, hint, cfg) {
    cfg = cfg || {};
    var row = el('div', { class: 'paramrow' });
    var id = 'f-' + key.replace(/[^A-Za-z0-9_-]/g, '_');
    row.appendChild(el('label', { for: id, text: label }));
    var input;
    if (cfg.options && cfg.options.length && (type === 'select' || type === 'choice')) {
      input = el('select', { id: id, dataset: { key: key } });
      if (!cfg.value && type !== 'loras') {
        input.appendChild(el('option', { value: '', text: '（默认）' }));
      }
      cfg.options.forEach(function (o) {
        var val = o && typeof o === 'object' ? (o.value != null ? o.value : o.id) : o;
        var lab = o && typeof o === 'object' ? (o.label != null ? o.label : val) : o;
        input.appendChild(el('option', { value: String(val), text: String(lab) }));
      });
      if (cfg.value !== undefined && cfg.value !== null) input.value = String(cfg.value);
    } else if (type === 'textarea' || type === 'text') {
      input = el('input', { id: id, type: 'text', dataset: { key: key }, value: cfg.value == null ? '' : String(cfg.value) });
    } else if (type === 'bool') {
      input = el('input', { id: id, type: 'checkbox', dataset: { key: key }, checked: !!cfg.value });
      input.className = 'checkrow';
    } else if (type === 'int' || type === 'seed' || type === 'float' || type === 'number') {
      input = el('input', {
        id: id, type: 'number', dataset: { key: key },
        value: cfg.value == null ? '' : String(cfg.value),
        min: cfg.min, max: cfg.max, step: cfg.step != null ? cfg.step : (type === 'float' ? 0.1 : 1)
      });
    } else if (type === 'loras' || type === 'lora_stack') {
      input = el('input', { id: id, type: 'text', dataset: { key: key }, value: cfg.value == null ? '' : String(cfg.value), placeholder: 'name:0.8, name2:0.6' });
    } else {
      input = el('input', { id: id, type: 'text', dataset: { key: key }, value: cfg.value == null ? '' : String(cfg.value) });
    }
    row.appendChild(input);
    if (cfg.datalist) {
      var dl = el('datalist', { id: cfg.datalist });
      cfg.options.forEach(function (o) { dl.appendChild(el('option', { value: String(o) })); });
      row.appendChild(dl);
      input.setAttribute('list', cfg.datalist);
    }
    if (hint) row.appendChild(el('div', { class: 'rowhint', text: hint }));
    return row;
  }

  function readParamValues() {
    var values = {};
    document.querySelectorAll('#paramRows [data-key], #advancedRows [data-key]').forEach(function (input) {
      var key = input.dataset.key;
      if (!key || key.slice(0, 2) === '__') return;
      if (input.type === 'checkbox') values[key] = input.checked;
      else values[key] = input.value;
    });
    return values;
  }

  function renderEntries() {
    var host = $('#entryList');
    clear(host);
    var list = S.entries;
    var visible;
    if (S.mode === 'offline') {
      visible = C.filterEntries(list, { query: S.query, scope: S.scope, favorites: S.favSet, library: S.libIds.length === 1 ? S.libId : '' });
    } else if (S.scope !== 'all' && S.scope !== 'favorites') {
      // 卷是存储位置，服务端不分页过滤；只对已加载条目做客户端过滤
      visible = list.filter(function (e) { return C.str(e.volume || e.range) === S.scope; });
    } else {
      // 查询与收藏已由服务端 q= / favorite= 过滤
      visible = list.slice();
    }

    if (!S.libraries.length && S.mode !== 'offline') {
      setState('empty', S.canWrite ? '还没有库。新增一条会写入默认库。' : '还没有库。', S.canWrite ? [{ label: '新增', act: 'toggle-compose' }] : []);
    } else if (!list.length) {
      if (S.mode === 'offline' && !S.demoEnabled) {
        setState('empty', '示例库已关闭，离线模式没有可浏览的数据。可在设置里重新打开。', [{ label: '打开设置', act: 'open-settings' }]);
      } else if (S.mode === 'offline' && !S.demoEntries.length) {
        setState('empty', '这个离线页没有内嵌示例。请打开构建产物 extractor-publish.html。', []);
      } else if (S.query || S.scope === 'favorites') {
        setState('empty', S.query ? '没有匹配的条目。' : '还没有收藏。', []);
      } else {
        setState('empty', S.canWrite ? '这个库还没有条目。' : '这个库是空的。',
          S.canWrite ? [{ label: '新增', act: 'toggle-compose' }, { label: '导入', act: 'open-import' }] : []);
      }
    } else if (!visible.length) {
      setState('empty', S.scope === 'favorites' ? '还没有收藏。' : '没有匹配的条目。', []);
    } else {
      setState(null);
    }

    visible.forEach(function (entry) {
      host.appendChild(renderEntry(entry));
    });

    var meta = $('#listMeta');
    clear(meta);
    meta.appendChild(el('span', { text: visible.length + ' / ' + (S.total || list.length) + ' 条' }));
    if (S.query) meta.appendChild(el('span', { text: '筛选：' + S.query }));
    if (S.scope === 'favorites') meta.appendChild(el('span', { text: '仅收藏' }));
    if (S.scope !== 'all' && S.scope !== 'favorites') {
      // 卷维度只存在于条目元数据里，服务端分页接口不支持卷过滤；
      // 这里明确告诉用户只筛已加载的页，并隐藏“加载更多”避免误解。
      meta.appendChild(el('span', {
        text: '卷筛选：仅当前已加载 ' + list.length + ' / ' + (S.total || list.length) + ' 条；切回“全部”可加载更多'
      }));
    }

    $('#btnMore').hidden = !S.nextCursor || (S.scope !== 'all' && S.scope !== 'favorites');
    $('#countBadge').textContent = S.total ? ('库内 ' + S.total + ' 条') : '';
    renderScopeOptions();
  }

  const notes = window.BridgeAnnotations;
  function extractorNote(entry) {
    if (!notes || S.mode!=='plugin' || !S.canWrite || !entry?.library_id || !entry.id) return;
    return {type:'extractor',id:notes.key(entry.library_id,entry.id),title:entry.name||entry.id,
      getFavorite:()=>C.isFavorite(entry,S.favSet,entryLib(entry)),
      onFavorite:async on=>{
        const data=await request('favorite',{method:'POST',body:{library_id:entryLib(entry),entry_id:entry.id,on}});
        entry.favorite=typeof data.favorite==='boolean' ? data.favorite : data.on;
        if (typeof entry.favorite!=='boolean') throw new Error('来源未返回收藏状态');
        syncFavorites([entry]);
        if (S.scope==='favorites' && !entry.favorite) await loadEntries(true,entriesQuery());
        return entry.favorite;
      },getText:async()=>{
        const data=await request('entry?library='+encodeURIComponent(entryLib(entry))+'&id='+encodeURIComponent(entry.id));
        return data.text || '';
      },onJump:()=>selectEntry(entry.id)};
  }
  function renderEntry(entry) {
    var libId = entryLib(entry);
    var key = C.entryKey(libId, entry.id);
    var fav = C.isFavorite(entry, S.favSet, libId);
    var li = el('li', {
      class: 'entry',
      role: 'button',
      tabindex: '0',
      'data-act': 'select-entry',
      dataset: { id: String(entry.id) },
      'aria-current': S.selected && S.selected.id === entry.id ? 'true' : 'false'
    });
    var row1 = el('div', { class: 'row1' });
    row1.appendChild(el('span', { class: 'eid', title: entry.id, text: entry.id }));
    if (entry.tag) row1.appendChild(el('span', { class: 'etag', text: entry.tag }));
    row1.appendChild(el('button', {
      type: 'button', class: 'favbtn', 'data-act': 'favorite-entry',
      'aria-pressed': fav ? 'true' : 'false',
      'aria-label': fav ? '取消收藏' : '收藏',
      dataset: { id: String(entry.id) },
      text: fav ? '★' : '☆'
    }));
    li.appendChild(row1);
    if (entry.name) li.appendChild(el('div', { class: 'ename', text: entry.name }));
    var bits = [];
    var len = entry.chars != null ? entry.chars : entry.length;
    if (len != null) bits.push(len + ' 字');
    if (entry.seq != null) bits.push('#' + entry.seq);
    if (entry.volume) bits.push('卷 ' + entry.volume);
    if (entry.range && entry.range !== entry.volume) bits.push(entry.range);
    if (bits.length) li.appendChild(el('div', { class: 'emeta', text: bits.join(' · ') }));
    if (entry.preview) li.appendChild(el('div', { class: 'epreview', text: entry.preview }));
    li.dataset.key = key;
    const note=extractorNote(entry);
    if (note) {
      notes.mount(li,note);
      li.querySelector('.favbtn').hidden=true;
    }
    return li;
  }

  function renderScopeOptions() {
    var sel = $('#scope');
    if (!sel) return;
    var keep = S.scope;
    clear(sel);
    sel.appendChild(el('option', { value: 'all', text: '全部' }));
    sel.appendChild(el('option', { value: 'favorites', text: '收藏' }));
    var vols = C.volumeList(S.entries);
    vols.forEach(function (v) { sel.appendChild(el('option', { value: v, text: '卷 ' + v + '（仅已加载）' })); });
    sel.value = keep;
    if (sel.value !== keep) { sel.value = 'all'; S.scope = 'all'; }
  }

  /* ---------------- 预览 / 参数 ---------------- */

  async function selectEntry(id) {
    var entry = null;
    for (var i = 0; i < S.entries.length; i++) {
      if (String(S.entries[i].id) === String(id)) { entry = S.entries[i]; break; }
    }
    if (!entry && S.mode === 'offline') {
      for (var j = 0; j < S.demoEntries.length; j++) {
        if (String(S.demoEntries[j].id) === String(id)) { entry = S.demoEntries[j]; break; }
      }
    }
    if (!entry && S.mode !== 'offline') {
      try {
        entry = await request('entry?library=' + encodeURIComponent(libFromEntryId(id)) + '&id=' + encodeURIComponent(id));
        entry = Object.assign({ id: id }, entry);
        S.entries = C.upsertEntry(S.entries, entry);
      } catch (e) {
        toast(e.status === 404 ? '条目不存在或已被删除' : ('读取条目失败：' + e.message));
        return;
      }
    }
    if (!entry) return;
    S.selected = entry;
    S.selectedText = '';
    S.selectedLoading = true;
    renderEntries();
    renderPreviewHeader(entry);
    openPreview();
    setText($('#prevText'), '读取中…');

    var text = S.textCache[entry.id];
    if (typeof text !== 'string' && S.mode !== 'offline') {
      try {
        var data = await request('entry?library=' + encodeURIComponent(entryLib(entry)) + '&id=' + encodeURIComponent(entry.id));
        text = data && typeof data.text === 'string' ? data.text : '';
        S.textCache[entry.id] = text;
        if (data && data.name && !entry.name) { entry.name = data.name; renderEntries(); }
      } catch (e) {
        text = '';
        setText($('#prevText'), '读取失败：' + e.message);
      }
    }
    if (S.selected !== entry) return;
    S.selectedText = typeof text === 'string' ? text : '';
    S.selectedLoading = false;
    setText($('#prevText'), S.selectedText || '（这条没有正文）');
    updateFavButton();
    renderSendForm();
  }

  function renderPreviewHeader(entry) {
    setText($('#prevId'), entry.id);
    setText($('#prevTag'), entry.tag || '');
    var meta = $('#prevMeta');
    clear(meta);
    if (entry.name) meta.appendChild(el('span', { text: entry.name }));
    if (entry.volume) meta.appendChild(el('span', { text: '卷 ' + entry.volume }));
    var len = entry.chars != null ? entry.chars : entry.length;
    if (len != null) meta.appendChild(el('span', { text: len + ' 字' }));
    if (entry.seq != null) meta.appendChild(el('span', { text: '#' + entry.seq }));
    if (entry.library_id) meta.appendChild(el('span', { text: '库 ' + entry.library_id }));
    const note=extractorNote(entry);
    $('#btnFav').hidden=!!note;
    if (note) notes.mount(meta,note);
  }

  // 外层滚动锁：弹窗或窄屏预览抽屉任一打开时锁 body，最后一个关闭时解锁。
  function anyModalOpen() {
    var modals = ['#modalImport', '#modalHistory', '#modalSettings'];
    for (var i = 0; i < modals.length; i++) {
      var node = $(modals[i]);
      if (node && !node.hidden) return true;
    }
    return false;
  }

  function syncScrollLock() {
    var prev = $('#preview');
    var drawer = !!(prev && prev.classList.contains('open') &&
      window.matchMedia('(max-width:759px)').matches);
    document.body.style.overflow = (anyModalOpen() || drawer) ? 'hidden' : '';
  }

  function openPreview() {
    var prev = $('#preview');
    prev.classList.add('open');
    prev.setAttribute('aria-hidden', 'false');
    if (window.matchMedia('(max-width:759px)').matches) {
      $('#drawerMask').hidden = false;
    }
    syncScrollLock();
  }

  function closePreview() {
    var prev = $('#preview');
    prev.classList.remove('open');
    prev.setAttribute('aria-hidden', 'true');
    $('#drawerMask').hidden = true;
    syncScrollLock();
    S.selected = null;
    S.selectedText = '';
    resetPreview();
    renderEntries();
  }

  function resetPreview() {
    setText($('#prevId'), '');
    setText($('#prevTag'), '');
    clear($('#prevMeta'));
    setText($('#prevText'), '从左侧选一条查看正文');
    $('#sendStatus').hidden = true;
    var btn = $('#btnFav');
    btn.textContent = '收藏';
    btn.setAttribute('aria-pressed', 'false');
    updateFavButton();
    renderSendForm();
  }

  function updateFavButton() {
    if (!S.selected) return;
    var fav = C.isFavorite(S.selected, S.favSet, entryLib(S.selected));
    var btn = $('#btnFav');
    btn.textContent = fav ? '取消收藏' : '收藏';
    btn.setAttribute('aria-pressed', fav ? 'true' : 'false');
  }

  function renderSendForm() {
    var wf = currentWorkflow();
    var sendBtn = $('#btnSend');
    var hint = $('#sendHint');
    clear(hint);
    if (!S.selected) {
      sendBtn.disabled = true;
      hint.appendChild(el('span', { text: '选一条条目后才能发送。' }));
      return;
    }
    if (!wf) {
      sendBtn.disabled = true;
      hint.appendChild(el('span', { text: '没有可用的工作流。' }));
      return;
    }
    if (!S.canWrite) {
      sendBtn.disabled = true;
      hint.appendChild(el('span', { text: S.mode === 'offline' ? '离线模式不能发送。' : '只读账号不能发送。' }));
      return;
    }
    if (S.mode !== 'offline' && !S.comfyUp) {
      sendBtn.disabled = false; // 仍允许尝试：服务端可能刚恢复；失败会给出明确错误码
      hint.appendChild(el('span', { text: 'ComfyUI 当前显示离线，发送可能失败。' }));
    }
    sendBtn.disabled = false;
    hint.appendChild(el('span', { text: '正文由服务端按条目渲染，页面不上传正文。' }));
  }

  /* ---------------- 操作 ---------------- */

  async function saveEntry() {
    var text = $('#composeText').value;
    if (!text.trim()) { setText($('#composeMsg'), '内容不能为空'); return; }
    if (!S.canWrite) { setText($('#composeMsg'), '当前模式不能保存'); return; }
    var btn = $('#composeSave');
    btn.disabled = true;
    setText($('#composeMsg'), '保存中…');
    try {
      var body = { text: text };
      if (S.libId) body.library_id = S.libId;
      var data = await request('save', { method: 'POST', body: body });
      var entry = (data && data.entry) || (data ? {
        id: data.id,
        library_id: data.library_id || S.libId,
        length: data.length != null ? data.length : String(text).length,
        seq: data.seq
      } : null);
      if (!entry || !entry.id) throw new ApiError({ code: 'BAD_RESPONSE', message: '保存成功但没拿到条目 id', status: 0 });
      if (entry.chars == null && entry.length == null) entry.length = String(text).length;
      entry.favorite = false;
      S.textCache[entry.id] = text;
      S.entries = C.upsertEntry(S.entries, entry, 'top');
      if (!data || data.added !== false) {
        S.total = data && typeof data.count === 'number' ? data.count : S.total + 1;
      }
      $('#composeText').value = '';
      setText($('#composeCount'), '0 字');
      setText($('#composeMsg'), (data && data.added === false ? '已存在，已定位到 ' : '已保存 ') + entry.id);
      renderEntries();
      selectEntry(entry.id);
      if (S.libraries.length) {
        var lib = S.libraries.filter(function (l) { return l.id === S.libId; })[0];
        if (lib && (!data || data.added !== false)) lib.count = (Number(lib.count) || 0) + 1;
        renderLibraries();
      }
      toast('已保存 ' + entry.id);
    } catch (e) {
      setText($('#composeMsg'), '保存失败：' + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  // 按 entryId 定位条目：点列表里 B 的星标只改 B，不能借用当前预览的 A。
  // 只有被点的条目正好是选中项时才同步预览按钮状态。
  async function toggleFavorite(entryId) {
    var id = entryId != null && entryId !== '' ? String(entryId)
      : (S.selected ? String(S.selected.id) : '');
    if (!id) return;
    if (!S.canWrite) { toast('只读账号不能改收藏'); return; }

    var entry = null;
    for (var i = 0; i < S.entries.length; i++) {
      if (S.entries[i] && String(S.entries[i].id) === id) { entry = S.entries[i]; break; }
    }
    if (!entry && S.mode === 'offline') {
      for (var j = 0; j < S.demoEntries.length; j++) {
        if (S.demoEntries[j] && String(S.demoEntries[j].id) === id) { entry = S.demoEntries[j]; break; }
      }
    }
    if (!entry && S.selected && String(S.selected.id) === id) entry = S.selected;
    if (!entry && S.mode !== 'offline') {
      try {
        var data = await request('entry?library=' + encodeURIComponent(libFromEntryId(id)) + '&id=' + encodeURIComponent(id));
        entry = Object.assign({ id: id }, data);
        S.entries = C.upsertEntry(S.entries, entry);
      } catch (e) {
        toast(e.status === 404 ? '条目不存在或已被删除' : ('收藏失败：' + e.message));
        return;
      }
    }
    if (!entry) { toast('找不到条目'); return; }

    var libId = entryLib(entry);
    var next = !C.isFavorite(entry, S.favSet, libId);
    try {
      const saved = await request('favorite', { method: 'POST', body: { library_id: libId, entry_id: id, on: next } });
      if (typeof saved?.favorite === 'boolean') next = saved.favorite;
      else if (typeof saved?.on === 'boolean') next = saved.on;
      entry.favorite = next;
      syncFavorites([entry]);
      renderEntries();
      toast((next ? '已收藏 ' : '已取消收藏 ') + id);
    } catch (e) {
      toast('收藏失败：' + e.message);
    }
  }

  function showStudio() { document.getElementById('btnStudio').hidden = parent === window; }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', showStudio);
  else showStudio();

  async function copySelected() {
    var text = S.selectedText || '';
    if (!text) { toast('没有可复制的内容'); return; }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error('no clipboard');
      }
      toast('已复制');
    } catch (e) {
      var ta = el('textarea', { style: 'position:fixed;left:-9999px;top:0' });
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
      document.body.removeChild(ta);
      toast(ok ? '已复制' : '复制失败，请选中正文手动复制');
    }
  }

  async function sendCurrent() {
    var wf = currentWorkflow();
    if (!wf) { toast('没有可用的工作流'); return; }
    if (!S.selected) { toast('先选一条'); return; }
    if (!S.canWrite) { toast(S.mode === 'offline' ? '离线模式不能发送' : '只读账号不能发送'); return; }
    if (S.sending) { toast('正在提交，请稍候'); return; }

    var values = readParamValues();
    var params = C.collectParams(wf, values);
    var target = C.resolveAspect(S.options, wf);
    var aspect = readAspectValue();
    var aspectPatch = C.aspectParams(target, aspect, S.options);
    Object.keys(aspectPatch).forEach(function (k) { params[k] = aspectPatch[k]; });

    var render = { character: '', slot_seed: 0, slot_profile: C.DEFAULT_SLOT_PROFILE };
    if (S.mode !== 'standalone') {
      render.character = storeGet('extractor.character', '') || '';
      render.slot_seed = storeGet('extractor.slot_seed', 0) || 0;
      render.slot_profile = storeGet('extractor.slot_profile', 'default') || 'default';
    }

    var payload;
    try {
      payload = C.buildSendPayload({
        library_id: entryLib(S.selected),
        entry_id: S.selected.id,
        workflow: wf.id,
        params: params,
        render: render
      });
    } catch (e) { toast(e.message); return; }

    S.sending = true;
    var btn = $('#btnSend');
    btn.disabled = true;
    btn.textContent = '提交中…';
    showSendStatus('提交中…');
    try {
      var data = await request('send', { method: 'POST', body: payload });
      var pid = data && data.prompt_id;
      if (!pid) throw new ApiError({ code: 'BAD_RESPONSE', message: '提交成功但没拿到 prompt_id', status: 0 });
      showSendStatus('已入队 · ' + pid, { promptId: pid, status: data.status || 'queued' });
      S.sendPolls = 0;
      pollStatus(pid);
      if (S.historyLoaded) loadHistory();
    } catch (e) {
      var extra = e.code ? ('（' + e.code + '）') : '';
      showSendStatus('提交失败：' + e.message + extra, { error: true });
      if (e.code === 'WF_MISSING' || e.code === 'COMFY_DOWN') {
        showSendStatus(C.errorText(e.code) + ' · ' + e.message + extra, { error: true });
      }
    } finally {
      S.sending = false;
      btn.disabled = false;
      btn.textContent = '发送到 ComfyUI';
    }
  }

  function readAspectValue() {
    var node = document.querySelector('#paramRows [data-key="__aspect"]');
    if (node) return node.value;
    return S.aspectValue || '';
  }

  function showSendStatus(text, opts) {
    opts = opts || {};
    var box = $('#sendStatus');
    box.hidden = false;
    clear(box);
    box.appendChild(el('span', { text: text, style: opts.error ? 'color:var(--err)' : '' }));
    if (opts.promptId) {
      box.appendChild(el('span', { class: 'muted', text: 'prompt_id ' + opts.promptId }));
    }
    if (opts.gallery && S.mode === 'plugin') {
      var a = el('a', {
        class: 'link',
        href: location.origin + '/?tab=gal',
        target: '_blank',
        rel: 'noopener noreferrer',
        text: '打开图库'
      });
      box.appendChild(a);
    }
  }

  async function pollStatus(pid) {
    clearTimeout(S.sendTimer);
    S.sendPolls += 1;
    if (S.sendPolls > 40) {
      showSendStatus('超过 60 秒未出结果，任务可能还在后台。可到历史里看状态。', { promptId: pid, gallery: true });
      return;
    }
    try {
      var data = await request('status?prompt_id=' + encodeURIComponent(pid));
      // 插件后端返回小写、独立后端返回大写；统一归一后只比大写。
      var st = C.normalizeStatus(data && data.status);
      var label = C.historyLabel({ status: st });
      if (st === 'DONE') {
        // historyLabel(DONE) 本身就是“完成”，再拼一次会得到“完成 · 完成”。
        showSendStatus('完成', { promptId: pid, gallery: true });
        return;
      }
      if (st === 'ERROR' || st === 'CANCELLED') {
        var extra = data && data.error_code ? '（' + data.error_code + '）' : '';
        showSendStatus('结束 · ' + label + extra, { promptId: pid, error: true });
        return;
      }
      if (st === 'UNKNOWN') {
        showSendStatus('状态未知：' + label + '，已停止轮询；可到历史里查看任务结果。', { promptId: pid, error: true });
        return;
      }
      showSendStatus(label + ' · 第 ' + S.sendPolls + ' 次查询', { promptId: pid });
      S.sendTimer = setTimeout(function () { pollStatus(pid); }, document.hidden ? 15000 : 1500);
    } catch (e) {
      showSendStatus('状态查询失败：' + e.message, { promptId: pid });
    }
  }

  /* ---------------- 设置 / 历史 / 导入 ---------------- */

  var SETTING_LABELS = {
    default_workflow: '默认工作流',
    default_aspect: '默认画幅',
    slot_profile: '默认槽位档案',
    page_size: '每页条数',
    scan_dirs: '扫描目录（; 分隔）',
    keep_history: '历史保留条数',
    theme: '主题'
  };
  // 后端 SETTING_KEYS；schema_version 之类只读字段不进表单
  var SETTING_KEYS_UI = ['default_workflow', 'default_aspect', 'slot_profile', 'page_size', 'scan_dirs'];

  function settingType(v) {
    if (typeof v === 'boolean') return 'bool';
    if (typeof v === 'number') return 'number';
    return 'text';
  }

  function renderSettings() {
    var host = $('#settingsRows');
    if (!host) return;
    clear(host);
    var box = $('#dataRootBox');
    clear(box);
    var dr = S.dataRoot || {};
    var root = dr.data_root || (S.caps && (S.caps.data_root || S.caps.data_dir)) || '由服务端决定';
    box.appendChild(el('div', { text: String(root) }));
    var notes = [];
    if (dr.source) notes.push('来源 ' + dr.source);
    if (dr.writable === false || (S.caps && S.caps.data_root_writable === false)) notes.push('当前不可写：保存、导入会失败');
    if (dr.env_locked) notes.push('EXTRACTOR_HOME 已锁定');
    if (!notes.length) notes.push('写入前会做备份');
    box.appendChild(el('div', { class: 'muted', text: notes.join(' · ') }));

    var canEditRoot = S.mode === 'plugin' && S.canWrite && !!dr.data_root && dr.writable !== false && !dr.env_locked;
    var rootInput = $('#dataRootInput');
    if (rootInput) {
      rootInput.disabled = !canEditRoot;
      rootInput.placeholder = canEditRoot ? '绝对路径' : '当前模式不允许修改';
    }

    if (!S.settings) {
      host.appendChild(el('div', { class: 'muted', text: '设置接口不可用。' }));
    } else {
      var keys = S.settingsKeys.length ? S.settingsKeys : SETTING_KEYS_UI.map(function (k) {
        return { key: k, label: SETTING_LABELS[k] || k, type: settingType(S.settings[k]) };
      });
      var shown = 0;
      keys.forEach(function (k) {
        var key = k.key || k;
        if (!SETTING_KEYS_UI.includes(key)) return;
        var raw = S.settings[key];
        if (raw === undefined) return;
        shown++;
        var type = k.type || settingType(raw);
        var row = el('div', { class: 'paramrow wide', dataset: { setting: key } });
        row.appendChild(el('label', { text: k.label || SETTING_LABELS[key] || key }));
        var input;
        if (key === 'scan_dirs') {
          input = el('textarea', {
            rows: 3,
            dataset: { settingKey: key },
            value: raw == null ? '' : String(raw)
          });
        } else if (type === 'bool') {
          input = el('input', { type: 'checkbox', dataset: { settingKey: key }, checked: !!raw });
          input.className = 'checkrow';
        } else if (Array.isArray(k.options) && k.options.length) {
          input = el('select', { dataset: { settingKey: key } });
          k.options.forEach(function (o) {
            var v = o && typeof o === 'object' ? (o.value != null ? o.value : o.id) : o;
            var l = o && typeof o === 'object' ? (o.label != null ? o.label : v) : o;
            input.appendChild(el('option', { value: String(v), text: String(l) }));
          });
          input.value = raw == null ? '' : String(raw);
        } else {
          input = el('input', {
            type: type === 'number' ? 'number' : 'text',
            dataset: { settingKey: key },
            value: raw == null ? '' : String(raw),
            min: k.min, max: k.max, step: k.step
          });
        }
        input.disabled = !S.settingsWritable || !S.canWrite;
        row.appendChild(input);
        host.appendChild(row);
      });
      if (!shown) host.appendChild(el('div', { class: 'muted', text: '没有可调的设置项。' }));
    }
    var toggle = $('#demoToggle');
    toggle.checked = S.demoEnabled !== false;
    toggle.disabled = S.mode !== 'offline';
  }

  async function saveDataRoot() {
    var input = $('#dataRootInput');
    var path = (input && input.value || '').trim();
    if (!path) { toast('先填一个绝对路径'); return; }
    if (S.mode !== 'plugin' || !S.canWrite) { toast('当前模式不能改数据根'); return; }
    setText($('#settingsMsg'), '切换数据根…');
    try {
      var data = await request('data_root', { method: 'POST', body: { path: path } });
      S.dataRoot = data || S.dataRoot;
      input.value = '';
      setText($('#settingsMsg'), '数据根已切换');
      toast('数据根已切换');
      await loadLibraries();
      renderSettings();
    } catch (e) {
      setText($('#settingsMsg'), '切换失败：' + e.message + (e.code ? '（' + e.code + '）' : ''));
    }
  }

  async function saveSettings() {
    if (!S.settingsWritable || !S.canWrite) { toast('当前不可写'); return; }
    var patch = {};
    document.querySelectorAll('#settingsRows [data-setting-key]').forEach(function (input) {
      var key = input.dataset.settingKey;
      if (input.type === 'checkbox') patch[key] = input.checked;
      else if (input.type === 'number') {
        var n = Number(input.value);
        if (isFinite(n)) patch[key] = n;
      } else if (input.value !== '') patch[key] = input.value;
    });
    if (!Object.keys(patch).length) { toast('没有改动'); return; }
    setText($('#settingsMsg'), '保存中…');
    try {
      await request('settings', { method: 'POST', body: patch });
      setText($('#settingsMsg'), '已保存');
      S.settings = Object.assign({}, S.settings || {}, patch);
      toast('设置已保存');
    } catch (e) {
      setText($('#settingsMsg'), '保存失败：' + e.message);
    }
  }

  async function loadHistory() {
    var host = $('#historyList');
    var state = $('#historyState');
    clear(host);
    state.hidden = true;
    if (S.mode === 'offline') { state.hidden = false; state.textContent = '离线模式没有历史。'; return; }
    try {
      var data = await request('history?limit=50');
      var items = (data && (data.items || data.history)) || [];
      S.historyLoaded = true;
      if (!items.length) { state.hidden = false; state.textContent = '还没有提交记录。'; return; }
      items.forEach(function (h) {
        var st = C.normalizeStatus(h.status);
        var tone = st === 'DONE' ? 'ok' : (st === 'ERROR' ? 'err' : 'warn');
        var li = el('li', { class: 'hitem' });
        var row = el('div', { class: 'hrow' });
        row.appendChild(el('span', { class: 'hstate ' + tone, text: C.historyLabel(h) }));
        if (h.workflow) row.appendChild(el('span', { text: h.workflow }));
        if (h.aspect) row.appendChild(el('span', { text: h.aspect }));
        if (h.ts) row.appendChild(el('span', { class: 'muted', text: String(h.ts) }));
        li.appendChild(row);
        if (h.entry_id) {
          var btn = el('button', {
            type: 'button', class: 'hlink', 'data-act': 'history-open',
            dataset: { id: h.entry_id, lib: h.library_id || '' },
            text: '查看条目 ' + h.entry_id
          });
          li.appendChild(btn);
        }
        var extra = [];
        if (h.prompt_id) extra.push('prompt_id ' + h.prompt_id);
        if (h.error_code) extra.push('错误码 ' + h.error_code);
        if (extra.length) li.appendChild(el('div', { class: 'hextra', text: extra.join(' · ') }));
        host.appendChild(li);
      });
    } catch (e) {
      state.hidden = false;
      state.textContent = '读取历史失败：' + e.message;
    }
  }

  async function openHistoryEntry(entryId, libId) {
    if (S.scope === 'favorites' || S.query) { S.query = ''; $('#filter').value = ''; S.scope = 'all'; }
    if (libId && S.libIds.indexOf(String(libId)) < 0) {
      S.libIds = [String(libId)];
      S.libId = String(libId);
      renderLibraries();
      await loadEntries(true);
    }
    var found = S.entries.some(function (e) { return String(e.id) === String(entryId); });
    if (!found && S.mode !== 'offline') {
      await loadEntries(true);
    }
    await selectEntry(entryId);
    closeModal('#modalHistory');
  }

  /* ---------------- 导入 / 导出 / 迁移 ---------------- */

  function formatBytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  var scanFiles = [];

  function renderScanFiles() {
    var host = $('#scanList');
    if (!host) return;
    clear(host);
    var needle = String(($('#scanFilter') && $('#scanFilter').value) || '').trim().toLowerCase();
    var files = scanFiles.filter(function (file) {
      if (!needle) return true;
      return (String(file.name || '') + ' ' + String(file.path || '')).toLowerCase().includes(needle);
    });
    if (!files.length) {
      host.appendChild(el('li', { class: 'muted', text: scanFiles.length ? '没有匹配的扫描结果' : '没有扫描到可导入文件。可在设置里添加扫描目录。' }));
      return;
    }
    files.forEach(function (file) {
      var row = el('li', { class: 'scanrow' });
      var main = el('div', { class: 'scanmain' });
      main.appendChild(el('strong', { text: file.name || file.path }));
      main.appendChild(el('span', { class: 'muted', text: file.path + ' · ' + formatBytes(file.size) }));
      row.appendChild(main);
      var btn = el('button', { class: 'btn tiny', text: '导入此文件' });
      btn.type = 'button';
      btn.addEventListener('click', function () { importScanFile(file.path, btn); });
      row.appendChild(btn);
      host.appendChild(row);
    });
  }

  async function scanDirs() {
    var hint = $('#scanHint');
    if (hint) hint.textContent = '扫描中…';
    try {
      var data = await request('scan-dirs', { method: 'POST', body: {} });
      scanFiles = data && Array.isArray(data.files) ? data.files : [];
      var dirs = data && Array.isArray(data.dirs) ? data.dirs : [];
      var existing = dirs.filter(function (d) { return d && d.exists; }).length;
      if (hint) {
        hint.textContent = '扫描到 ' + scanFiles.length + ' 个提示词文件（' + existing + '/' + dirs.length +
          ' 个目录可用）' + (data && data.truncated ? '；结果已截断' : '');
      }
      renderScanFiles();
    } catch (error) {
      scanFiles = [];
      renderScanFiles();
      if (hint) hint.textContent = '扫描失败：' + error.message + (error.code ? '（' + error.code + '）' : '');
    }
  }

  async function importScanFile(path, button) {
    var lib = $('#importLibrary').value || S.libId;
    var dry = $('#importDry').checked;
    if (button) button.disabled = true;
    setText($('#importMsg'), dry ? '预演中…' : '导入中…');
    try {
      var data = await request('import', {
        method: 'POST',
        body: { path: path, library_id: lib || undefined, dry_run: !!dry }
      });
      setText($('#importMsg'), summarizeImport(data, dry));
      if (!dry) {
        importToast(data);
        await loadLibraries();
        await loadEntries(true);
      }
    } catch (error) {
      setText($('#importMsg'), '失败：' + error.message + (error.code ? '（' + error.code + '）' : ''));
    } finally {
      if (button) button.disabled = false;
    }
  }

  function openImport() {
    if (!S.canWrite) { toast('当前模式不能导入'); return; }
    var sel = $('#importLibrary');
    clear(sel);
    S.libraries.forEach(function (l) { sel.appendChild(el('option', { value: l.id, text: l.name || l.id })); });
    if (S.libId) sel.value = S.libId;
    setText($('#importMsg'), '');
    openModal('#modalImport');
    var scanBlock = $('#scanBlock');
    if (S.mode === 'plugin') {
      if (scanBlock) scanBlock.hidden = false;
      scanDirs();
    } else if (scanBlock) {
      scanBlock.hidden = true;
    }
  }

  async function submitImport() {
    var file = $('#importFile').files && $('#importFile').files[0];
    var text = $('#importText').value;
    var dry = $('#importDry').checked;
    var lib = $('#importLibrary').value || S.libId;
    setText($('#importMsg'), dry ? '预演中…' : '导入中…');
    try {
      var content = text;
      var format = 'text';
      if (file) {
        content = await readFileText(file);
        format = detectFormat(file.name, content);
      } else if (content.trim()) {
        format = detectFormat('', content);
      }
      if (!content.trim()) { setText($('#importMsg'), '先选文件或粘贴内容'); return; }
      var data = await request('import', {
        method: 'POST',
        body: {
          text: content,
          filename: file ? file.name : '',
          kind: format,
          dry_run: !!dry,
          library_id: lib || undefined
        }
      });
      var msg = summarizeImport(data, dry);
      setText($('#importMsg'), msg);
      if (!dry) {
        importToast(data);
        $('#importText').value = '';
        $('#importFile').value = '';
        await loadLibraries();
        await loadEntries(true);
      }
    } catch (e) {
      setText($('#importMsg'), '失败：' + e.message + (e.code ? '（' + e.code + '）' : ''));
    }
  }

  function importToast(data) {
    var s = (data && (data.summary || data)) || {};
    toast(s.duplicate ? (s.message || '与现有库完全一致，已跳过录入') : '导入完成');
  }

  function summarizeImport(data, dry) {
    if (!data) return dry ? '预演完成' : '导入完成';
    var bits = [];
    var s = data.summary || data;
    if (s && s.duplicate) {
      return (dry ? '预演：' : '未录入：') + (s.message || '与现有库完全一致，已跳过');
    }
    ['added', 'skipped', 'duplicated', 'failed', 'total', 'entries'].forEach(function (k) {
      if (s && s[k] != null) bits.push(k + ' ' + s[k]);
    });
    if (Array.isArray(s && s.errors) && s.errors.length) bits.push('错误 ' + s.errors.length);
    if (Array.isArray(data.errors) && data.errors.length) bits.push('错误 ' + data.errors.length);
    if (s && s.message) bits.push(String(s.message));
    return (dry ? '预演：' : '已导入：') + (bits.join(' · ') || '没有统计信息');
  }

  function detectFormat(name, content) {
    var ext = String(name || '').toLowerCase().split('.').pop();
    // .jsonl/.ndjson 是行式 JSON，后端 importers 有独立 kind，不能并到 json。
    if (ext === 'jsonl' || ext === 'ndjson') return 'jsonl';
    if (ext === 'json') return 'json';
    if (ext === 'html' || ext === 'htm') return 'html';
    var head = String(content || '').trim().slice(0, 1);
    if (head === '[' || head === '{') return 'json';
    if (/^<(!doctype|html|\?xml)/i.test(String(content || '').trim())) return 'html';
    return 'text';
  }

  function readFileText(file) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () { resolve(String(r.result || '')); };
      r.onerror = function () { reject(new Error('读取文件失败')); };
      r.readAsText(file, 'utf-8');
    });
  }

  async function exportLibrary() {
    if (S.busy) { toast('正在导出，请稍候'); return; }
    S.busy = true;
    setStatus('导出中…');
    try {
      var entries;
      if (S.mode === 'offline') {
        entries = (S.demoEnabled ? S.demoEntries : []).map(function (e) {
          return { id: e.id, name: e.name, tag: e.tag, text: S.textCache[e.id] || '' };
        });
      } else {
        entries = await exportCollect();
      }
      var libs = S.libIds.map(function (id) {
        var hit = S.libraries.filter(function (l) { return String(l.id) === String(id); })[0] || {};
        return { id: String(id), name: String(hit.name || id) };
      });
      var doc = {
        schema_version: 1,
        exported_at: new Date().toISOString(),
        library: libs[0] || { id: S.libId, name: S.libId },
        libraries: libs,
        entries: entries
      };
      var blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
      var a = el('a', { href: URL.createObjectURL(blob), download: 'extractor-export-' + new Date().toISOString().slice(0, 10) + '.json' });
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1500);
      setStatus('已导出 ' + entries.length + ' 条');
      toast('已导出 ' + entries.length + ' 条');
    } catch (e) {
      setStatus('导出失败');
      toast('导出失败：' + e.message);
    } finally {
      S.busy = false;
    }
  }

  async function exportCollect() {
    var all = S.entries.slice();
    var cursor = S.nextCursor;
    var guard = 0;
    while (cursor && guard < 40) {
      guard++;
      var page = await request('entries?library=' + encodeURIComponent(S.libIds.join(',')) + '&cursor=' + encodeURIComponent(cursor));
      all = C.mergeEntries(all, (page && page.items) || []);
      cursor = page && page.next_cursor;
      setStatus('导出中：已收集 ' + all.length + ' 条');
    }
    if (all.length > 800) all = all.slice(0, 800);
    var out = [];
    var bytes = 0;
    for (var i = 0; i < all.length; i++) {
      var e = all[i];
      var text = S.textCache[e.id];
      if (typeof text !== 'string') {
        try {
          var data = await request('entry?library=' + encodeURIComponent(entryLib(e)) + '&id=' + encodeURIComponent(e.id));
          text = data && typeof data.text === 'string' ? data.text : '';
          S.textCache[e.id] = text;
        } catch (err) { text = ''; }
      }
      bytes += text.length;
      if (bytes > 3 * 1024 * 1024) break;
      out.push({ id: e.id, library_id: entryLib(e), name: e.name || '', tag: e.tag || '', text: text });
    }
    return out;
  }

  async function migrate() {
    if (!S.canWrite) { toast('当前模式不能迁移'); return; }
    setText($('#settingsMsg'), '预演中…');
    try {
      var path = ($('#migratePath').value || '').trim();
      if (!path) { setText($('#settingsMsg'), '先填旧手动卷目录（仅本机）'); return; }
      var plan = await request('migrate', { method: 'POST', body: { path: path, dry_run: true } });
      setText($('#settingsMsg'), '预演：' + summarizeImport(plan, true));
      if (!window.confirm('按预演结果执行迁移？源文件会保留。')) return;
      var done = await request('migrate', { method: 'POST', body: { path: path, dry_run: false } });
      setText($('#settingsMsg'), '迁移：' + summarizeImport(done, false));
      toast('迁移完成');
      await loadLibraries();
    } catch (e) {
      setText($('#settingsMsg'), '迁移失败：' + e.message);
    }
  }

  /* ---------------- 弹窗 / 抽屉 ---------------- */

  function openModal(sel) {
    var node = $(sel);
    if (!node) return;
    node.hidden = false;
    syncScrollLock();
    var focusable = node.querySelector('button, input, select, textarea');
    if (focusable) focusable.focus();
  }

  function closeModal(sel) {
    var node = $(sel);
    if (node) node.hidden = true;
    syncScrollLock();
  }

  function closeTopLayer() {
    var modals = ['#modalImport', '#modalHistory', '#modalSettings'];
    for (var i = 0; i < modals.length; i++) {
      var node = $(modals[i]);
      if (node && !node.hidden) { closeModal(modals[i]); return true; }
    }
    var prev = $('#preview');
    if (prev && prev.classList.contains('open')) { closePreview(); return true; }
    return false;
  }

  /* ---------------- 事件 ---------------- */

  var bound = false;

  function bindMix() {
    const open=$('#mixOpen'), dialog=$('#mixBox'), form=$('#mixForm');
    if (!open || !dialog || S.mode!=='plugin' || !S.canWrite) return;
    open.hidden=false;
    const msg=$('#mixStatus'), jobs=$('#mixJobs'), submit=$('#mixSubmit'), preview=$('#mixPreview');
    let ticket=null, generation=0, sending=false;
    const history=$('#mixHistory'), historyStatus=$('#mixHistoryStatus'), refresh=$('#mixRefresh');
    function details(job, title, expanded) {
      const scope=job.scope;
      const box=el('details'), summary=el('summary', {text:title});
      box.open=expanded;
      box.appendChild(summary);
      if (job.batch) {
        const time=job.time ? new Date(job.time*1000).toLocaleString() : '';
        box.appendChild(el('div',{class:'hint',text:`${time} · ${job.workflow} · 组合种子 ${job.seed} · 批次 ${job.batch}`}));
        if (job.prompt_id) box.appendChild(el('div',{class:'mix-queued',text:'prompt_id '+job.prompt_id}));
        if (job.error || job.message) box.appendChild(el('div',{class:'mix-error',text:[job.error,job.message].filter(Boolean).join(' · ')}));
      }
      if (job.sources) {
        for (const [role,label] of [['prompt','提示词'],['style','画风']]) {
          const source=job.sources[role];
          if (!source) continue;
          const filters=[source.library || '全部库',source.tag && '标签 '+source.tag,source.slug,source.source];
          const meta=[(source.collections || []).join(' / '),(source.tags || []).join(' / '),(source.models || []).join(' / ')];
          box.appendChild(el('div',{class:'hint',text:label+'来源：'+filters.concat(meta).filter(Boolean).join(' · ')}));
        }
      }
      if (notes && scope) {
        for (const [role,label] of [['prompt','提示词'],['style','画风']]) {
          const id=job[role+'_asset'];
          if (!id) continue;
          const slot=el('div',{text:label+' #'+id+' '}); box.appendChild(slot);
          const info={type:'asset',id:notes.key(scope,id),title:label+' #'+id};
          notes.mount(slot,{...info,getText:async()=>{
            const data=await notes.request('/api/intake/assets?'+new URLSearchParams({id,scope}));
            return [data[role]?.positive,data[role]?.negative].filter(Boolean).join(String.fromCharCode(10));
          }});
          slot.appendChild(notes.link('定位来源',notes.destination(info)));
        }
      } else if (notes && job.batch) {
        box.appendChild(el('div',{class:'hint',text:'旧批次没有索引标识，未关联当前库。'}));
      }
      if (job.workflow_models && job.workflow_models.length) {
        box.appendChild(el('div',{class:'hint',text:'工作流模型：'+job.workflow_models.join(' / ')}));
      }
      box.appendChild(el('pre',{text:job.params ? JSON.stringify(job.params,null,2) : '旧记录未保存参数'}));
      return box;
    }
    let historyRequest=0;
    async function loadBatches() {
      const id=++historyRequest;
      refresh.disabled=true;
      historyStatus.textContent='读取中…';
      try {
        const data=await request('mix/history?limit=50');
        if (id!==historyRequest) return;
        history.replaceChildren();
        historyStatus.textContent=data.items.length ? `最近 ${data.items.length} 条，按记录时间倒序` : '暂无随机批次。';
        for (const row of data.items) {
          const state=row.phase==='preflight' ? '预检失败 · 整批未提交' : (row.status==='queued' ? '已排队' : '提交失败');
          const position=row.total ? `${row.position}/${row.total}` : row.position;
          const title=`${state} · 第 ${position} 项 · 提示词 #${row.prompt_asset} × 画风 #${row.style_asset}`;
          const box=details(row,title,false);
          if (row.status==='failed') box.className='mix-error';
          history.appendChild(box);
        }
      } catch (e) {
        if (id===historyRequest) {
          history.replaceChildren();
          historyStatus.textContent='读取批次历史失败：'+e.message;
        }
      } finally { if(id===historyRequest)refresh.disabled=false; }
    }
    refresh.onclick=loadBatches;
    function reset(){generation++;ticket=null;submit.disabled=true;jobs.replaceChildren();msg.textContent='';msg.className='';}
    form.oninput=reset;
    open.onclick=async()=>{
      if(sending){dialog.showModal();return;}
      reset();dialog.showModal();loadBatches();
      const wf=$('#mixWf');wf.replaceChildren();
      for(const w of S.workflows) wf.add(new Option(w.name||w.id,w.id,false,w.id===S.wfId));
      preview.disabled=true;
      try {
        const sources=await request('mix/sources');
        for (const [sel,type] of [['#mixPrompt','prompt-json'],['#mixStyle','style-md']]) {
          const node=$(sel);node.replaceChildren(new Option('全部已入库资源',''));
          for(const lib of sources.libraries.filter(x=>x.type===type && x.enabled!==false)) node.add(new Option(lib.name,lib.id));
        }
        preview.disabled=!wf.value;
        if(!wf.value) msg.textContent='请先在主面板导入并配置工作流。';
      }catch(e){msg.textContent=e.message;}
    };
    form.onsubmit=async e=>{
      e.preventDefault();if(sending)return; reset();const id=generation;
      preview.disabled=true;msg.textContent='正在生成预览，不会提交到队列…';
      try {
        const body={workflow:$('#mixWf').value,count:Number($('#mixCount').value),seed:$('#mixSeed').value.trim(),
          prompt_library:$('#mixPrompt').value,style_library:$('#mixStyle').value,prompt_tag:$('#mixPt').value.trim(),
          style_tag:$('#mixSt').value.trim(),unique:$('#mixUnique').checked,include_style_text:$('#mixText').checked};
        const data=await request('mix/preview',{body}); if(id!==generation)return;
        for(const [i,j] of data.jobs.entries()){
          jobs.appendChild(details(j,`${i+1}. 提示词 #${j.prompt_asset} × 画风 #${j.style_asset}`,i===0));
        }
        ticket=data.preview_id;submit.disabled=false;msg.textContent=`${data.jobs.length} 张 · 组合种子 ${data.seed} · 尚未提交，预览 15 分钟有效`;
      }catch(e){if(id===generation)msg.textContent=e.message;}finally{preview.disabled=false;}
    };
    submit.onclick=async()=>{
      if(!ticket||sending)return;
      sending=true;submit.disabled=true;preview.disabled=true;const ref=ticket;ticket=null;
      for(const field of form.querySelectorAll('input,select'))field.disabled=true;
      msg.textContent='正在预检和提交，请勿重复操作…';
      try{
        const data=await request('mix/submit',{body:{preview_id:ref,confirm:true}});
        const failed=data.items.find(r=>r.status==='failed');
        msg.textContent=`已排队 ${data.queued}/${data.total} 张`+(failed?` · 第 ${failed.position} 项停止：${failed.message}`:'');
        if(failed)msg.className='mix-error';
        if(data.items.some(r=>r.history_error))msg.textContent+=' · 部分历史写入失败';
      }catch(e){
        msg.className='mix-error';msg.textContent=e.message;
      }finally{
        for(const field of form.querySelectorAll('input,select'))field.disabled=false;
        sending=false;preview.disabled=false;loadBatches();
      }
    };
  }

  function bind() {
    bindMix();
    if (bound) return;
    bound = true;
    var scanFilter = $('#scanFilter');
    if (scanFilter) scanFilter.addEventListener('input', renderScanFiles);

    document.addEventListener('click', function (ev) {
      if (ev.target instanceof Element && ev.target.classList.contains('modal')) {
        ev.target.hidden = true;
        syncScrollLock();
        return;
      }
      var target = ev.target instanceof Element ? ev.target.closest('[data-act]') : null;
      if (!target) {
        if (ev.target === $('#drawerMask')) closePreview();
        return;
      }
      var act = target.dataset.act;
      if (act === 'select-entry') {
        selectEntry(target.dataset.id);
      } else if (act === 'favorite-entry') {
        ev.stopPropagation();
        toggleFavorite(target.dataset.id);
      } else if (act === 'switch-lib') {
        switchLibrary(target.dataset.lib, ev.ctrlKey || ev.metaKey || ev.shiftKey);
      } else if (act === 'toggle-multi') {
        S.multi = !S.multi;
        if (S.multi) {
          if (!S.libIds.length && S.libId) S.libIds = [S.libId];
        } else {
          // 关掉多选必须收回成单库，否则列表/导出仍混着多个库，和按钮状态不一致
          var keep = S.libId || S.libIds[0] || '';
          S.libIds = keep ? [keep] : [];
          S.libId = keep;
          if (S.selected) closePreview();
          S.selected = null;
          S.selectedText = '';
          S.entries = [];
          S.nextCursor = null;
          S.cursorStack = [];
          loadEntries(true);
        }
        renderLibraries();
        savePrefs();
      } else if (act === 'select-all-libs') {
        S.multi = true;
        S.libIds = S.libraries.map(function (lib) { return String(lib.id); });
        S.libId = S.libIds[0] || '';
        S.multi = true;
        renderLibraries();
        savePrefs();
        loadEntries(true);
      } else if (act === 'toggle-compose') {
        var c = $('#composer');
        c.hidden = !c.hidden;
        if (!c.hidden) $('#composeText').focus();
      } else if (act === 'cancel-compose') {
        $('#composer').hidden = true;
      } else if (act === 'close-preview') {
        closePreview();
      } else if (act === 'studio') {
        if (!S.selectedText) return toast('请先选择条目');
        const ticket = parent.beginBridgeEdit?.(document);
        if (ticket) parent.postMessage({type:'bridge.edit', ticket, positive:S.selectedText}, location.origin);
      } else if (act === 'copy') {
        copySelected();
      } else if (act === 'favorite') {
        toggleFavorite();
      } else if (act === 'more') {
        if (S.mode === 'offline') return;
        loadEntries(false);
      } else if (act === 'reload') {
        location.reload();
      } else if (act === 'reload-entries') {
        loadEntries(true);
      } else if (act === 'open-settings') {
        renderSettings();
        openModal('#modalSettings');
      } else if (act === 'close-settings') {
        closeModal('#modalSettings');
      } else if (act === 'save-settings') {
        saveSettings();
      } else if (act === 'save-data-root') {
        saveDataRoot();
      } else if (act === 'open-history') {
        openModal('#modalHistory');
        loadHistory();
      } else if (act === 'close-history') {
        closeModal('#modalHistory');
      } else if (act === 'history-refresh') {
        loadHistory();
      } else if (act === 'history-open') {
        openHistoryEntry(target.dataset.id, target.dataset.lib);
      } else if (act === 'open-import') {
        openImport();
      } else if (act === 'close-import') {
        closeModal('#modalImport');
      } else if (act === 'scan-dirs') {
        scanDirs();
      } else if (act === 'import-submit') {
        submitImport();
      } else if (act === 'export') {
        exportLibrary();
      } else if (act === 'migrate') {
        migrate();
      }
    });

    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && closeTopLayer()) ev.preventDefault();
      var t = ev.target;
      if (t && t.classList && t.classList.contains('entry') && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        selectEntry(t.dataset.id);
      }
    });

    var filter = $('#filter');
    var timer = null;
    filter.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        S.query = filter.value.trim();
        if (S.mode === 'offline') renderEntries();
        else loadEntries(true, entriesQuery());
      }, 140);
    });

    $('#scope').addEventListener('change', function (ev) {
      S.scope = ev.target.value;
      if (S.mode === 'offline') renderEntries();
      else if (S.scope !== 'all' && S.scope !== 'favorites') renderEntries(); // 卷过滤只作用于已加载页
      else loadEntries(true, entriesQuery());
    });

    $('#composeText').addEventListener('input', function (ev) {
      setText($('#composeCount'), ev.target.value.length + ' 字');
    });

    $('#composer').addEventListener('submit', function (ev) {
      ev.preventDefault();
      saveEntry();
    });

    $('#sendForm').addEventListener('submit', function (ev) {
      ev.preventDefault();
      sendCurrent();
    });

    $('#demoToggle').addEventListener('change', function (ev) {
      S.demoEnabled = !!ev.target.checked;
      savePrefs();
      rebuildFreeEntries();
      renderEntries();
    });

    // 记住角色 / 种子 / 档案（只存本机偏好，不传服务端）
    document.addEventListener('change', function (ev) {
      var t = ev.target;
      if (!t || !t.dataset || !t.dataset.key) return;
      var k = t.dataset.key;
      if (k === '__character') storeSet('extractor.character', t.value);
      else if (k === '__slot_seed') storeSet('extractor.slot_seed', Number(t.value) || 0);
      else if (k === '__slot_profile') storeSet('extractor.slot_profile', t.value);
      else if (k === '__aspect') { S.aspectValue = t.value; savePrefs(); }
      else if (k === 'workflow') { S.wfId = t.value; savePrefs(); renderWorkflowSelect(); }
    });

    window.addEventListener('beforeunload', function () { clearTimeout(S.sendTimer); });
    window.addEventListener('resize', syncScrollLock);
  }

  async function switchLibrary(id, additive) {
    id = String(id || '');
    if (!id) return;
    var multi = S.multi || !!additive;
    if (multi) {
      S.multi = true;
      var index = S.libIds.indexOf(id);
      if (index >= 0) {
        if (S.libIds.length <= 1) return;  // 至少保留一个库
        S.libIds.splice(index, 1);
      } else {
        S.libIds.push(id);
      }
      S.libId = S.libIds[0] || '';
    } else {
      if (id === S.libId && S.libIds.length === 1) return;
      S.libIds = [id];
      S.libId = id;
    }
    if (S.selected) closePreview();
    S.selected = null;
    S.selectedText = '';
    S.entries = [];
    S.nextCursor = null;
    S.cursorStack = [];
    S.scope = 'all';
    S.query = '';
    $('#filter').value = '';
    renderLibraries();
    savePrefs();
    if (S.mode === 'offline') {
      rebuildFreeEntries();
      renderEntries();
    } else {
      await loadEntries(true);
    }
  }

  /* ---------------- 走起 ---------------- */

  const jump=notes?.target();
  async function jumpEntry([library,id]) {
    if (!S.libraries.some(l=>String(l.id)===library)) throw new Error('原提示词库不存在');
    const q=encodeURIComponent(library);
    const item=await request('entry?library='+q+'&id='+encodeURIComponent(id));
    if (item.id!==id || item.library_id!==library) throw new Error('来源条目不匹配');
    S.libIds=[library]; S.libId=library; S.scope='all'; S.query='';
    $('#filter').value=''; renderLibraries(); renderScopeOptions();
    await loadEntries(true);
    if (!S.entries.some(e=>e.id===id)) {
      // Detail does not carry favorite. Read the source's favorite pages rather than guessing.
      let cursor=0;
      do {
        const page=await request('entries?library='+q+'&limit=200&favorite=1&cursor='+cursor);
        item.favorite=page.items.some(e=>e.id===id);
        cursor=page.next_cursor;
      } while (!item.favorite && cursor);
      S.entries=C.upsertEntry(S.entries,item);
      syncFavorites([item]);
    }
    S.textCache[id]=item.text; await selectEntry(id);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
