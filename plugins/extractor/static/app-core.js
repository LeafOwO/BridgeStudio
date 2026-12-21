/* 抽取器终端 · 页面逻辑（三模式：plugin / standalone / file 离线）。
 *
 * 铁律：
 *  - 只用 textContent / createElement / setAttribute 建 DOM，不拼 innerHTML。
 *  - 页面只请求根绝对路径 /api/extractor/v1/；file:// 模式零网络请求。
 *  - 发送体固定 {library_id,entry_id,workflow,params,render}；params 不覆盖 prompt_slot。
 *  - 模式只由 capabilities 判定，不用 fetch 失败猜。
 */
/* extractor 前端 · 核心：工具、状态、网络层、启动与数据加载 */
'use strict';

/* 抽取器终端 · 页面逻辑（三模式：plugin / standalone / file 离线）。
 *
 * 铁律：
 *  - 只用 textContent / createElement / setAttribute 建 DOM，不拼 innerHTML。
 *  - 页面只请求根绝对路径 /api/extractor/v1/；file:// 模式零网络请求。
 *  - 发送体固定 {library_id,entry_id,workflow,params,render}；params 不覆盖 prompt_slot。
 *  - 模式只由 capabilities 判定，不用 fetch 失败猜。
 */

var C = window.ExtractorCore;
if (!C) { document.body.textContent = '核心脚本未加载'; throw new Error('ExtractorCore 未加载'); }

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
  if (window.BridgeSDK && typeof window.BridgeSDK.api === 'function') {
    try {
      var sdkData = await window.BridgeSDK.api(url, init);
      return sdkData === undefined ? null : sdkData;
    } catch (err) {
      var status = err && err.status ? err.status : 0;
      var code = err && err.code ? String(err.code).toUpperCase() : (status === 401 ? 'UNAUTHORIZED' : 'NETWORK');
      var wrapped = new ApiError({
        code: code,
        message: (err && err.message) || '请求失败',
        hint: (err && err.hint) || '',
        status: status
      });
      if (status === 401 || code === 'UNAUTHORIZED') markAuthLost(wrapped.message);
      throw wrapped;
    }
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
    if (res.status === 401) {
      markAuthLost(e.message);
      if (window.BridgeSDK && window.BridgeSDK.notifyUnauthorized) window.BridgeSDK.notifyUnauthorized(e.message);
    }
    throw e;
  }
  if (json && json.ok === false) {
    var bodyError = fail(res.status, json);
    if (res.status === 401 || bodyError.code === 'unauthorized' || bodyError.code === 'UNAUTHORIZED') {
      markAuthLost(bodyError.message);
      if (window.BridgeSDK && window.BridgeSDK.notifyUnauthorized) window.BridgeSDK.notifyUnauthorized(bodyError.message);
    }
    throw bodyError;
  }
  if (json && json.ok === true && Object.prototype.hasOwnProperty.call(json, 'data')) return json.data;
  return json;
}

function markAuthLost(msg) {
  clearTimeout(S.sendTimer);
  S.sendTimer = 0;
  S.sendPolls = 41;
  S.sending = false;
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
    if (typeof initTagPicker === 'function') initTagPicker();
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

var entriesSeq = 0;

async function loadEntries(reset, opts) {
  opts = opts || {};
  if (S.mode === 'offline') { rebuildFreeEntries(); renderEntries(); return; }
  if (!S.libIds.length) { S.entries = []; S.nextCursor = null; renderEntries(); return; }
  var seq = ++entriesSeq;
  var q = 'entries?library=' + encodeURIComponent(S.libIds.join(','));
  if (opts.query) q += '&q=' + encodeURIComponent(opts.query);
  if (opts.favorite) q += '&favorite=1';
  if (!reset && S.nextCursor) q += '&cursor=' + encodeURIComponent(S.nextCursor);
  setStatus('加载条目…');
  try {
    var data = await request(q);
    if (seq !== entriesSeq) return;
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
    if (seq !== entriesSeq) return;
    if (e.status === 401) return;
    setState('error', '加载条目失败：' + e.message, [{ label: '重试', act: 'reload-entries' }]);
    setStatus('加载失败');
  }
}

function entriesQuery() {
  return { query: S.query, favorite: S.scope === 'favorites' };
}
