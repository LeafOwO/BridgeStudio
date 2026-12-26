/* intake 单页前端：入库 / 画风 / 提示词 / 生图 / 图库。零外部依赖，所有后端文本走 textContent。
 *
 * 三模式：standalone / embedded / frame 由 IntakeLogic.detectMode 判定；
 * 所有请求与 img.src 都走 IntakeLogic.withToken（同源补 ?t=，跨源不带 token）。
 */
/* intake 前端 · 核心：模式判定、DOM 引用、状态、请求与预览工具 */
'use strict';

/* intake 单页前端：入库 / 画风 / 提示词 / 生图 / 图库。零外部依赖，所有后端文本走 textContent。
 *
 * 三模式：standalone / embedded / frame 由 IntakeLogic.detectMode 判定；
 * 所有请求与 img.src 都走 IntakeLogic.withToken（同源补 ?t=，跨源不带 token）。
 */

var TOKEN_KEY = 'intake.token';
var MAX_BYTES = 11 * 1024 * 1024;
var LOGIC = window.IntakeLogic;
var POLL_INTERVAL = 2000;
var POLL_LIMIT = 300;              /* 2s * 300 = 10 分钟，超过就停手等用户决定 */
var GALLERY_PAGE = 48;

function readToken() {
  // 服务端已用 ?t= 换取 HttpOnly cookie；清除地址栏与旧 sessionStorage，不再扩散令牌。
  try {
    var u = new URL(location.href);
    if (u.searchParams.has('t')) {
      u.searchParams.delete('t');
      history.replaceState(history.state || null, '', u.pathname + (u.search || '') + u.hash);
    }
  } catch (error) { /* 忽略旧浏览器 */ }
  try { sessionStorage.removeItem(TOKEN_KEY); } catch (error) { /* 隐私模式忽略 */ }
  return '';
}

var TOKEN = readToken();

function byId(id) { return document.getElementById(id); }

/* ---------------- 模式判定（三模式） ---------------- */

var MODE = 'frame';
if (LOGIC) {
  MODE = LOGIC.detectMode({
    parent: typeof window.parent !== 'undefined' && window.parent !== window ? window.parent : null,
    standalone: window.INTAKE_STANDALONE === true,
    path: location.pathname
  });
}
var IS_STANDALONE = MODE === 'standalone';
// 宿主 iframe 内嵌态：生图/图库由主创作台承担，这里折叠这两个 Tab，避免重复入口；
// standalone 独立服务与直开页面保持完整功能。
if (MODE === 'embedded') {
  ['tab-gen', 'tab-gal'].forEach(function (id) {
    var node = byId(id);
    if (node) node.hidden = true;
  });
  ['panel-gen', 'panel-gal'].forEach(function (id) {
    var node = byId(id);
    if (node) node.hidden = true;
  });
}

/* ---------------- DOM 引用 ---------------- */

var connDot = byId('conn-dot');
var libMeta = byId('lib-meta');
var authBanner = byId('auth-banner');
var authText = byId('auth-text');
var authCopy = byId('auth-copy');
var authClose = byId('auth-close');

var tabButtons = Array.prototype.slice.call(document.querySelectorAll('.tab')).filter(function (button) {
  return !button.hidden;
});
var panels = Array.prototype.slice.call(document.querySelectorAll('.panel'));

var dropzone = byId('dropzone');
var pickBtn = byId('pick-btn');
var fileInput = byId('file-input');
var pathInput = byId('path-input');
var pathBtn = byId('path-btn');
var ingestStatus = byId('ingest-status');

var scanCard = byId('scan-card');
var scanSource = byId('scan-source');
var scanBody = byId('scan-body');

var importCard = byId('import-card');
var targetPromptLib = byId('target-prompt-lib');
var slugInput = byId('slug-input');
var importPromptBtn = byId('import-prompt-btn');
var importStyleBtn = byId('import-style-btn');
var importBothBtn = byId('import-both-btn');
var importResults = byId('import-results');

var styleSearch = byId('style-search');
var styleRefresh = byId('style-refresh');
var styleDedupeBtn = byId('style-dedupe');
var styleNormalBtn = byId('style-normal');
var stylesStatus = byId('styles-status');
var styleList = byId('style-list');
var dedupeList = byId('dedupe-list');
var dedupeCount = byId('dedupe-count');
var stylesEmpty = byId('styles-empty');

var promptSearch = byId('prompt-search');
var promptRefresh = byId('prompt-refresh');
var promptLibSelect = byId('prompt-lib-select');
var promptsStatus = byId('prompts-status');
var promptList = byId('prompt-list');
var promptsEmpty = byId('prompts-empty');

var settingsPromptDir = byId('settings-prompt-dir');
var settingsStyleDir = byId('settings-style-dir');
var settingsOriginalDir = byId('settings-original-dir');
var settingsVault = byId('settings-vault');
var settingsViewerExe = byId('settings-viewer-exe');
var settingsRegisterLegacy = byId('settings-register-legacy');
var settingsCrossDedupe = byId('settings-cross-dedupe');
var targetStyleLib = byId('target-style-lib');
var libraryList = byId('library-list');
var libraryCount = byId('library-count');
var libraryName = byId('library-name');
var libraryType = byId('library-type');
var libraryPath = byId('library-path');
var libraryAdd = byId('library-add');
var libraryStatus = byId('library-status');
var libraryData = { libraries: [], defaults: {} };
var settingsStatus = byId('settings-status');
var settingsSaveBtn = byId('settings-save');
var settingsRefreshBtn = byId('settings-refresh');
var settingsDefaultsBtn = byId('settings-fill-defaults');

var viewerBtn = byId('viewer-open');
var viewerState = byId('viewer-state');

var genWorkflow = byId('gen-workflow');
var genRefresh = byId('gen-refresh');
var genStatus = byId('gen-status');
var genWorkflowPill = byId('gen-workflow-pill');
var genForm = byId('gen-form');
var genFromStyle = byId('gen-from-style');
var genReset = byId('gen-reset');
var genRun = byId('gen-run');
var genStyleSelect = byId('gen-style-select');
var genStyleApply = byId('gen-style-apply');
var genResultStatus = byId('gen-result-status');
var genProgressWrap = byId('gen-progress-wrap');
var genProgress = byId('gen-progress');
var genProgressText = byId('gen-progress-text');
var genResultBody = byId('gen-result-body');

var styleCheckModal = byId('style-check-modal');
var styleCheckFile = byId('style-check-file');
var styleCheckIntro = byId('style-check-intro');
var styleCheckBody = byId('style-check-body');
var styleCheckStatus = byId('style-check-status');
var styleCheckApply = byId('style-check-apply');
var styleCheckSkip = byId('style-check-skip');
var styleCheckCancel = byId('style-check-cancel');

var galSource = byId('gal-source');
var galRefresh = byId('gal-refresh');
var galStatus = byId('gal-status');
var galDetail = byId('gal-detail');
var galDetailName = byId('gal-detail-name');
var galDetailBody = byId('gal-detail-body');
var galGrid = byId('gal-grid');
var galEmpty = byId('gal-empty');
var galMore = byId('gal-more');

var editModal = byId('edit-modal');
var editFile = byId('edit-file');
var editTitle = byId('edit-title');
var editTrigger = byId('edit-trigger');
var editPinned = byId('edit-pinned');
var editNote = byId('edit-note');
var editStatus = byId('edit-status');
var editSave = byId('edit-save');
var editCancel = byId('edit-cancel');

var toastEl = byId('toast');

var stylesLoaded = false;
var stylesSeq = 0;
var stylesItems = [];
var styleMode = 'normal';
var dedupeState = { loaded: false, seq: 0, groups: [], pages: [], stats: {} };
var promptsLoaded = false;
var settingsLoaded = false;
var settingsData = null;
var promptsSeq = 0;
var promptLibs = [];
var scanState = { meta: null, upload: '', path: '', name: '' };
var toastTimer = 0;
var genStyles = [];
var genState = {
  loaded: false,
  pending: null,
  workflows: [],
  detail: null,
  fields: [],
  running: false,
  promptId: '',
  timer: 0,
  pollSeq: 0,
  pollCount: 0
};
var galState = { loaded: false, offset: 0, total: 0, items: [], scan: null };
var editState = { item: null };
var styleCheckState = { item: null, check: null, resolve: null };
var styleCheckBusy = false;

/* ---------------- 基础工具 ---------------- */

function el(tag, className, text) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
}

function setStatus(node, text, kind) {
  if (!node) return;
  node.textContent = String(text || '');
  node.className = 'status' + (kind ? ' ' + kind : '');
}

function errText(error) {
  if (!error) return '未知错误';
  var message = error.message ? String(error.message) : String(error);
  return message + (error.hint ? '（' + error.hint + '）' : '');
}

function fmtBytes(size) {
  var value = Number(size) || 0;
  if (value < 1024) return value + ' B';
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KiB';
  return (value / 1024 / 1024).toFixed(1) + ' MiB';
}

function fmtWeight(value) {
  if (value === null || value === undefined || value === '') return '—';
  var num = Number(value);
  if (!isFinite(num)) return String(value);
  return String(Number(num.toFixed(3)));
}

function baseName(value) {
  var parts = String(value || '').split(/[\\/]/);
  return parts[parts.length - 1] || '图片';
}

function stageLabel(stage) {
  var key = String(stage || '');
  var map = { moss: 'MOSS 段', krea: 'Krea 段', main: '主体段' };
  return map[key] || key || '未分组';
}

function sourceLabel(source) {
  if (source === 'comfyui') return 'ComfyUI';
  if (source === 'swarmui') return 'SwarmUI/MooshieUI';
  if (source === 'a1111') return 'A1111';
  if (source === 'novelai') return 'NovelAI';
  return '无元数据';
}

function targetLabel(target) {
  if (target === 'prompt') return '提示词库';
  if (target === 'style') return '画风库';
  if (target === 'original') return '原图保存';
  if (target === 'legacy') return '旧总览';
  if (target === '*') return '整体';
  var hit = (libraryData.libraries || []).filter(function (lib) {
    return String(lib.id) === String(target);
  })[0];
  if (hit) return String(hit.name || hit.id);
  return String(target || '未知目标');
}

function toast(message, kind) {
  if (byId('asset-info').open) {
    setStatus(byId('asset-feedback'), message, kind);
    return;
  }
  toastEl.textContent = String(message || '');
  toastEl.className = 'toast on' + (kind ? ' ' + kind : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function () {
    toastEl.className = 'toast' + (kind ? ' ' + kind : '');
  }, 2600);
}

/* ---------------- token / 请求 ---------------- */

function withToken(url) {
  var raw = String(url || '');
  if (!raw) return raw;
  if (!LOGIC) return raw;
  return LOGIC.withToken(raw, { token: TOKEN, origin: location.origin });
}

function tokenizedUrl() {
  var tokenText = TOKEN ? encodeURIComponent(TOKEN) : '<token>';
  try {
    var url = new URL(location.href);
    url.searchParams.delete('t');
    var query = url.searchParams.toString();
    return url.origin + url.pathname + (query ? '?' + query + '&' : '?') + 't=' + tokenText + url.hash;
  } catch (error) {
    return location.href + (location.search ? '&' : '?') + 't=' + tokenText;
  }
}

function showAuthHint() {
  authText.textContent = '请用带 token 的地址打开：' + tokenizedUrl();
  authBanner.hidden = false;
  connDot.className = 'dot off';
}

async function api(path, options) {
  var opts = options || {};
  var requestOpts = { method: opts.method || 'GET', credentials: 'same-origin', cache: 'no-store' };
  if (opts.body !== undefined) {
    requestOpts.headers = { 'Content-Type': 'application/json' };
    requestOpts.body = JSON.stringify(opts.body);
  }
  if (window.BridgeSDK && typeof window.BridgeSDK.api === 'function') {
    try {
      return await window.BridgeSDK.api(withToken(path), requestOpts);
    } catch (error) {
      if (error && error.status === 401) {
        showAuthHint();
      } else if (error && error.code === 'timeout') {
        throw error;
      } else if (error && !error.status) {
        var netError = new Error('网络请求失败：' + (error && error.message ? error.message : error));
        netError.code = 'network_error';
        throw netError;
      }
      throw error;
    }
  }
  var response;
  try {
    response = await fetch(withToken(path), requestOpts);
  } catch (error) {
    var netError2 = new Error('网络请求失败：' + (error && error.message ? error.message : error));
    netError2.code = 'network_error';
    throw netError2;
  }
  var payload = null;
  try { payload = await response.json(); } catch (error) { payload = null; }
  if (payload && payload.ok) return payload.data;
  var info = (payload && payload.error) || {};
  var requestError = new Error(info.message || (response.status + ' ' + (response.statusText || '请求失败')));
  requestError.code = info.code || ('http_' + response.status);
  requestError.hint = info.hint || '';
  requestError.status = response.status;
  if (response.status === 401 || requestError.code === 'unauthorized') {
    showAuthHint();
    if (window.BridgeSDK && window.BridgeSDK.notifyUnauthorized) window.BridgeSDK.notifyUnauthorized(requestError.message);
  }
  throw requestError;
}

/* ---------------- 复制 / 下载 / 预览 ---------------- */

function legacyCopy(text) {
  try {
    var area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.top = '-1000px';
    area.style.left = '-1000px';
    area.style.opacity = '0';
    (byId('asset-info').open ? byId('asset-info') : document.body).appendChild(area);
    area.select();
    area.setSelectionRange(0, area.value.length);
    var ok = document.execCommand('copy');
    return ok;
  } catch (error) {
    return false;
  } finally {
    if (area) area.remove();
  }
}

async function copyText(text, label) {
  var value = String(text === null || text === undefined ? '' : text);
  if (!value) {
    toast('没有可复制的内容', 'err');
    return;
  }
  var copied = false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(value);
      copied = true;
    }
  } catch (error) {
    copied = false;
  }
  if (!copied) copied = legacyCopy(value);
  if (copied) toast('已复制' + (label ? '：' + label : ''), 'ok');
  else toast('复制失败，请手动选择文本', 'err');
}

function copyButton(label, text, toastLabel, className) {
  var button = el('button', className || 'btn', label);
  button.type = 'button';
  button.addEventListener('click', function () {
    copyText(text === null || text === undefined ? '' : String(text), toastLabel);
  });
  return button;
}

/* 把一条内容推到 ComfyUI 里选中的 Image Meta Inspector 节点（节点 v3.1 的 /push 路由）。 */
function studioButton(positive, negative) {
  const button = el('button', 'btn', '送回创作台');
  button.type = 'button';
  button.hidden = parent === window;
  button.onclick = () => {
    const ticket = parent.beginBridgeEdit?.(document);
    if (ticket) parent.postMessage({type:'bridge.edit', ticket, positive, negative}, location.origin);
  };
  return button;
}

function pushNodeButton(payload, className) {
  var button = el('button', className || 'btn tiny', '→ 节点');
  button.type = 'button';
  button.title = '推到 ComfyUI 里选中/唯一的 Image Meta Inspector 节点';
  button.addEventListener('click', async function () {
    button.disabled = true;
    try {
      var data = await api('/api/intake/push-node', { method: 'POST', body: payload || {} });
      var fields = data && Array.isArray(data.fields) ? data.fields.join(' / ') : '';
      toast('已推到节点' + (fields ? '：' + fields : ''), 'ok');
    } catch (error) {
      toast('推送失败：' + errText(error), 'err');
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

/* 导出走插件导出接口；用 fetch + blob 才能在 404/403 时给出可读错误（而不是下载到一个 JSON）。 */
async function downloadViaFetch(url, filename) {
  try {
    var response = await fetch(withToken(url), { credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) {
      var payload = null;
      try { payload = await response.json(); } catch (error) { payload = null; }
      var info = (payload && payload.error) || {};
      throw new Error(info.message || (response.status + ' ' + (response.statusText || '下载失败')));
    }
    var blob = await response.blob();
    var objectUrl = URL.createObjectURL(blob);
    var anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = String(filename || 'download');
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    setTimeout(function () { URL.revokeObjectURL(objectUrl); }, 4000);
    toast('已开始下载' + (filename ? '：' + filename : ''), 'ok');
  } catch (error) {
    toast('下载失败：' + errText(error), 'err');
  }
}

function safePreviewUrl(url) {
  if (window.BridgeSDK && typeof window.BridgeSDK.safeUrl === 'function') {
    return window.BridgeSDK.safeUrl(url, { allowData: false, allowBlob: false });
  }
  var raw = String(url || '').trim();
  if (!raw) return '';
  if (raw.charAt(0) === '/' && raw.charAt(1) !== '/') return raw;
  try {
    var parsed = new URL(raw, location.origin);
    if (parsed.origin !== location.origin) return '';
    return parsed.pathname + parsed.search + parsed.hash;
  } catch (error) { return ''; }
}

function openPreview(url, name) {
  var target = safePreviewUrl(url);
  if (!target) {
    toast('这张图没有可用地址', 'warn');
    return;
  }
  var win = (window.BridgeSDK && window.BridgeSDK.safeOpen)
    ? window.BridgeSDK.safeOpen(target)
    : window.open(target, '_blank', 'noopener,noreferrer');
  if (win) win.opener = null;
  else toast('新窗口被浏览器拦截，请允许弹窗后重试', 'warn');
  if (name) toast('已打开预览：' + name, 'ok');
}

function exportStyleMd(item) {
  if (!item) return;
  var path = item.path ? String(item.path) : String(item.file || '');
  if (!path) {
    toast('这条画风没有可导出的路径', 'warn');
    return;
  }
  var file = item.file ? String(item.file) : baseName(path);
  downloadViaFetch('/api/intake/export?kind=md&path=' + encodeURIComponent(path), file);
}
