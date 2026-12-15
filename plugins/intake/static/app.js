/* intake 单页前端：入库 / 画风 / 提示词 / 生图 / 图库。零外部依赖，所有后端文本走 textContent。
 *
 * 三模式：standalone / embedded / frame 由 IntakeLogic.detectMode 判定；
 * 所有请求与 img.src 都走 IntakeLogic.withToken（同源补 ?t=，跨源不带 token）。
 */
(function () {
  'use strict';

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
    if (source === 'a1111') return 'A1111';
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
    var headers = {};
    var body;
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.body);
    }
    var response;
    try {
      response = await fetch(withToken(path), {
        method: opts.method || 'GET',
        headers: headers,
        body: body,
        credentials: 'same-origin',
        cache: 'no-store'
      });
    } catch (error) {
      var netError = new Error('网络请求失败：' + (error && error.message ? error.message : error));
      netError.code = 'network_error';
      throw netError;
    }

    var payload = null;
    try { payload = await response.json(); } catch (error) { payload = null; }

    if (payload && payload.ok) return payload.data;

    var info = (payload && payload.error) || {};
    var requestError = new Error(info.message || (response.status + ' ' + (response.statusText || '请求失败')));
    requestError.code = info.code || ('http_' + response.status);
    requestError.hint = info.hint || '';
    requestError.status = response.status;
    if (response.status === 401 || requestError.code === 'unauthorized') showAuthHint();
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
    var win = window.open(target, '_blank', 'noopener,noreferrer');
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

  /* ---------------- 入库：选择 / 拖拽 / 解析 ---------------- */

  function arrayBufferToBase64(buffer) {
    var bytes = new Uint8Array(buffer);
    var chunk = 0x8000;
    var binary = '';
    for (var i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  let scanVersion = 0, localPreview = '';
  function beginScan() {
    if (localPreview) URL.revokeObjectURL(localPreview);
    localPreview = '';
    scanState = {meta:null};
    scanCard.hidden = importCard.hidden = true;
    return ++scanVersion;
  }

  function handleFile(file) {
    if (!file) return;
    const version = beginScan();
    if (file.size > MAX_BYTES) {
      /* 清掉上一张的结果，避免用户误把旧结果显示成这张图的解析结果 */
      scanCard.hidden = true;
      importCard.hidden = true;
      clear(scanBody);
      clear(importResults);
      scanState = { meta: null, upload: '', path: '', name: '' };
      setStatus(
        ingestStatus,
        '文件 ' + fmtBytes(file.size) + ' 超过 11 MiB：请复制到图库目录后用路径方式。',
        'warn'
      );
      return;
    }
    setStatus(ingestStatus, '正在读取 ' + file.name + '（' + fmtBytes(file.size) + '）…', 'busy');
    var reader = new FileReader();
    reader.onload = function () {
      try {
        if (version !== scanVersion) return;
        doScan({name:file.name, temporary:true, data_b64:arrayBufferToBase64(reader.result)}, file.name, file);
      } catch (error) {
        setStatus(ingestStatus, '编码失败：' + (error && error.message ? error.message : error), 'err');
      }
    };
    reader.onerror = function () {
      if (version !== scanVersion) return;
      var reason = reader.error && reader.error.message ? reader.error.message : '未知错误';
      setStatus(ingestStatus, '读取文件失败：' + reason, 'err');
    };
    reader.readAsArrayBuffer(file);
  }

  async function doScan(body, displayName, file) {
    const version = beginScan();
    scanCard.hidden = true;
    importCard.hidden = true;
    clear(scanBody);
    clear(importResults);
    scanState = { meta: null, upload: '', path: body.path ? String(body.path) : '', name: displayName || '' };
    setStatus(ingestStatus, '正在解析元数据…', 'busy');
    try {
      var meta = await api('/api/intake/scan', { method: 'POST', body: body });
      if (version !== scanVersion) return;
      if (file) {
        localPreview = URL.createObjectURL(file);
        scanState.bytes = body.data_b64;
      }
      scanState.meta = meta;
      scanState.upload = meta && meta.upload ? String(meta.upload) : '';
      renderScan(meta, scanState.name);
      if (meta && meta.ok) {
        setStatus(ingestStatus, '解析完成（' + sourceLabel(meta.source) + '）。确认目标后入库。', 'ok');
      } else {
        var warnings = meta && Array.isArray(meta.warnings) && meta.warnings.length
          ? '：' + meta.warnings.join(' / ')
          : '。';
        setStatus(ingestStatus, '未解析到可用元数据，无法入库' + warnings, 'warn');
      }
    } catch (error) {
      if (version !== scanVersion) return;
      scanState = { meta: null, upload: '', path: '', name: '' };
      setStatus(ingestStatus, '解析失败：' + errText(error), 'err');
    }
  }

  function textBlock(label, text) {
    var value = String(text === null || text === undefined ? '' : text);
    var box = el('div', 'block');
    box.appendChild(el('div', 'block-label', label));
    var body = el('div', 'block-text', value || '（空）');
    if (!value) body.classList.add('empty');
    box.appendChild(body);
    if (value && value.length > 320) {
      body.classList.add('clamp');
      var toggle = el('button', 'link-btn', '展开');
      toggle.type = 'button';
      toggle.addEventListener('click', function () {
        var clamped = body.classList.toggle('clamp');
        toggle.textContent = clamped ? '展开' : '收起';
      });
      box.appendChild(toggle);
    }
    return box;
  }

  function kv(key, value) {
    var row = el('div', 'kv');
    row.appendChild(el('span', 'k', key));
    row.appendChild(el('span', 'v', value));
    return row;
  }

  function scanGroup(group) {
    var box = el('div', 'group');
    var head = el('div', 'group-head');
    head.appendChild(el('span', 'group-stage', stageLabel(group && group.stage)));
    if (group && group.unet) head.appendChild(el('span', 'group-unet', '底模 ' + group.unet));
    box.appendChild(head);

    var loras = group && Array.isArray(group.loras) ? group.loras : [];
    if (!loras.length) {
      box.appendChild(el('div', 'empty-inline', '本组没有 LoRA。'));
      return box;
    }
    loras.forEach(function (lora) {
      var active = !(lora && lora.active === false);
      var row = el('div', 'lora-row' + (active ? '' : ' inactive'));
      row.appendChild(el('span', 'nm', lora && lora.name ? lora.name : '未命名'));
      row.appendChild(el(
        'span',
        'wt',
        '模型 ' + fmtWeight(lora && lora.model_weight) + ' / CLIP ' + fmtWeight(lora && lora.clip_weight)
      ));
      if (!active) row.appendChild(el('span', 'st', '停用'));
      box.appendChild(row);
    });
    return box;
  }

  function appendWarnings(warnings, container) {
    var list = Array.isArray(warnings) ? warnings.filter(Boolean) : [];
    if (!list.length) return;
    var ul = el('ul', 'warn-list');
    list.forEach(function (warning) {
      ul.appendChild(el('li', null, warning));
    });
    container.appendChild(ul);
  }

  /* 解析结果视图：入库与图库共用（只返回节点，不碰 DOM 引用）。 */
  function buildScanView(meta, name) {
    var box = el('div', 'scan-view');
    if (!meta) {
      box.appendChild(el('div', 'notice', '没有可展示的解析结果。'));
      return box;
    }

    var fileRow = el('div', 'scan-file');
    fileRow.appendChild(el('span', 'name', name || '图片'));
    var size = Array.isArray(meta.size) ? meta.size : [0, 0];
    var details = [];
    if (size[0] && size[1]) details.push(size[0] + ' × ' + size[1]);
    if (meta.upload) details.push('已上传：' + meta.upload);
    if (details.length) fileRow.appendChild(el('span', 'size', details.join(' · ')));
    box.appendChild(fileRow);

    if (!meta.ok) {
      box.appendChild(el('div', 'notice', '没有解析到可用的 ComfyUI / A1111 元数据，无法入库。'));
      appendWarnings(meta.warnings, box);
      return box;
    }

    box.appendChild(textBlock('正向提示词', meta.positive));
    box.appendChild(textBlock('负向提示词', meta.negative));

    var model = meta.model && typeof meta.model === 'object' ? meta.model : {};
    var modelBox = el('div', 'block');
    modelBox.appendChild(el('div', 'block-label', '底模 / 模型'));
    modelBox.appendChild(kv('底模', model.unet || '未标注'));
    if (model.clip) modelBox.appendChild(kv('CLIP', model.clip));
    if (model.vae) modelBox.appendChild(kv('VAE', model.vae));
    box.appendChild(modelBox);

    box.appendChild(el('div', 'section-title', 'LoRA（按 groups 分组）'));
    var groups = Array.isArray(meta.groups) ? meta.groups : [];
    if (!groups.length) box.appendChild(el('div', 'empty-inline', '未发现 LoRA。'));
    groups.forEach(function (group) {
      box.appendChild(scanGroup(group));
    });

    var sampler = meta.sampler && typeof meta.sampler === 'object' ? meta.sampler : {};
    var samplerBox = el('div', 'block');
    samplerBox.appendChild(el('div', 'block-label', '采样参数'));
    var samplerRows = [
      ['步数', sampler.steps],
      ['CFG', sampler.cfg],
      ['采样器', sampler.sampler],
      ['调度器', sampler.scheduler],
      ['种子', sampler.seed_text ?? sampler.seed],
      ['尺寸', size[0] && size[1] ? size[0] + ' × ' + size[1] : '']
    ];
    var shown = 0;
    samplerRows.forEach(function (pair) {
      var value = pair[1];
      if (value === null || value === undefined || value === '') return;
      samplerBox.appendChild(kv(pair[0], value));
      shown += 1;
    });
    if (!shown) samplerBox.appendChild(el('div', 'empty-inline', '未解析到采样参数。'));
    box.appendChild(samplerBox);

    appendWarnings(meta.warnings, box);
    return box;
  }

  function renderScan(meta, name) {
    if (!meta) return;
    scanCard.hidden = false;
    clear(scanBody);
    scanSource.textContent = sourceLabel(meta.source);
    var thumbUrl = localPreview || String(meta.thumb_url || '');
    if (thumbUrl) {
      var preview = el('div', 'scan-preview');
      var previewImg = document.createElement('img');
      previewImg.alt = '解析预览';
      previewImg.loading = 'lazy';
      previewImg.src = localPreview || withToken(thumbUrl);
      preview.appendChild(previewImg);
      scanBody.appendChild(preview);
    }
    scanBody.appendChild(buildScanView(meta, name));

    if (!meta.ok) {
      importCard.hidden = true;
      return;
    }
    importCard.hidden = false;
  }

  /* ---------------- 入库：提交 ---------------- */

  function renderImportResults(results) {
    clear(importResults);
    var list = Array.isArray(results) ? results : [];
    list.forEach(function (result) {
      var ok = !!(result && result.ok === true);
      var skipped = !!(result && result.skipped === true);
      var kind = ok ? (skipped ? 'warn' : 'ok') : 'err';
      var row = el('div', 'result-row ' + kind);
      row.appendChild(el('span', 'tgt', targetLabel(result && result.target)));
      var message;
      if (ok && result && result.duplicate) {
        message = result.message || '与库中已有内容完全一致，已跳过';
      } else if (ok && result && result.updated) {
        message = result.message || '已存在，仅补样图';
      } else if (ok && skipped) message = '已存在，跳过';
      else if (ok) message = '成功' + (result && result.path ? '：' + result.path : '');
      else message = '失败' + (result && result.error ? '：' + result.error : '');
      if (result.indexed) {
        const status = result.legacy_status;
        if (status === 'disabled') message = '已入库 · 兼容导出已关闭';
        else if (status === 'failed') message = '已入库 · 兼容导出' + message;
        else message = '已入库 · 兼容导出：' + message;
      }
      row.appendChild(el('span', 'msg', message));
      importResults.appendChild(row);
    });
  }

  function importTargets(kind) {
    var promptTarget = (targetPromptLib && targetPromptLib.value) || 'prompt';
    var styleTarget = (targetStyleLib && targetStyleLib.value) || 'style';
    if (kind === 'prompt') return [promptTarget];
    if (kind === 'style') return [styleTarget];
    return [promptTarget, styleTarget];
  }

  function importButtons() {
    return [importPromptBtn, importStyleBtn, importBothBtn];
  }

  async function doImport(kind) {
    if (!scanState.meta || !scanState.meta.ok) {
      setStatus(ingestStatus, '没有可入库的解析结果，请先解析图片。', 'warn');
      return;
    }
    var targets = importTargets(kind);
    var body = { targets: targets, tags: byId('asset-tags').value.split(/[,，]/).map(x=>x.trim()).filter(Boolean) };
    const version = scanVersion;
    if (scanState.bytes) body.data_b64 = scanState.bytes;
    else if (scanState.upload) body.upload = scanState.upload;
    else if (scanState.path) body.path = scanState.path;
    else {
      setStatus(ingestStatus, '没有可入库的源文件，请重新解析。', 'err');
      return;
    }
    var slug = slugInput.value.trim();
    if (slug) body.slug = slug;

    importButtons().forEach(function (btn) { if (btn) btn.disabled = true; });
    setStatus(ingestStatus, '正在入库…', 'busy');
    try {
      var data = await api('/api/intake/import', { method: 'POST', body: body });
      var results = data && Array.isArray(data.results) ? data.results : [];
      if (version !== scanVersion) return;
      var original = data && data.original;
      if (original) {
        results = results.concat([{
          target: 'original', ok: !!original.ok, skipped: !!original.skipped,
          path: original.path || '', error: original.error || ''
        }]);
      }
      renderImportResults(results);
      if (data.asset) {
        const note = data.asset.preview_ready ? '' : ' · 缺少 WebP 预览，可安装 Pillow 后重新导入';
        const link = el('button', 'btn', '查看资源 #' + data.asset.id + note);
        link.onclick = () => { selectTab('assets'); showAsset(data.asset.id, false, data.asset.scope); };
        importResults.appendChild(link);
        const status = LOGIC.archiveStatus(data);
        setStatus(ingestStatus, status.message, status.kind);
        invalidateLibraries();
        return;
      }
      var okCount = results.filter(function (result) { return result && result.ok; }).length;
      var addedCount = results.filter(function (result) {
        return result && result.ok && !result.skipped && !result.updated;
      }).length;
      var updatedCount = results.filter(function (result) {
        return result && result.ok && result.updated;
      }).length;
      var dupCount = results.filter(function (result) {
        return result && result.duplicate;
      }).length;
      if (!results.length) {
        setStatus(ingestStatus, '入库返回空结果。', 'warn');

      } else if (addedCount) {
        setStatus(ingestStatus, '入库完成：' + addedCount + ' / ' + results.length + ' 个目标写入'
          + (dupCount ? '，' + dupCount + ' 项与库中完全一致已跳过' : '') + '。', 'ok');
        invalidateLibraries();
        if (kind === 'style' || kind === 'both') {
          stylesLoaded = false;
          if (!data.asset && kind === 'style') selectTab('styles');
          await loadStyles();
        }
        if (kind === 'prompt' || kind === 'both') {
          promptsLoaded = false;
          if (!data.asset && kind === 'prompt') selectTab('prompts');
          await loadPrompts();
        }
      } else if (updatedCount) {
        setStatus(ingestStatus, '已存在，未重复录入；仅补上了 ' + updatedCount + ' 项缺失样图。', 'warn');
        invalidateLibraries();
      } else if (dupCount) {
        setStatus(ingestStatus, '未录入：' + dupCount + ' 项与库中已有内容完全一致。', 'warn');
        toast('与现有库完全一致，已跳过录入', 'warn');
      } else if (okCount) {
        setStatus(ingestStatus, '已存在，跳过（' + okCount + ' 项）。', 'warn');
      } else {
        setStatus(ingestStatus, '入库失败：所有目标都未成功。', 'err');
      }
    } catch (error) {
      setStatus(ingestStatus, '入库失败：' + errText(error), 'err');
    } finally {
      importButtons().forEach(function (btn) { if (btn) btn.disabled = false; });
    }
  }

  /* 库内容变了：列表与画风缓存都失效，下次进 tab 重新拉。 */
  function invalidateLibraries() {
    stylesLoaded = false;
    stylesItems = [];
    dedupeState.loaded = false;
    dedupeState.groups = [];
    dedupeState.pages = [];
    promptsLoaded = false;
    genStyles = [];
    galState.loaded = false;
  }

  /* ---------------- 画风 ---------------- */

  const notes = IS_STANDALONE ? null : window.BridgeAnnotations;
  const words = item => [item?.positive,item?.negative].filter(Boolean).join(String.fromCharCode(10));
  function assetTools(item) {
    if (!notes || !item.scope) return;
    return {type:'asset',id:notes.key(item.scope,item.id),title:'资源 #'+item.id,
      onJump:()=>showAsset(item.id,false,item.scope),getText:async()=>{
        const data = item.variants ? item : await api('/api/intake/assets?'+new URLSearchParams({id:item.id,scope:item.scope}));
        return [...new Set([words(data.prompt),words(data.style)].filter(Boolean))].join(String.fromCharCode(10));
      }};
  }
  async function jumpToNote() {
    const dest=notes?.target();
    if (!dest) return;
    const [library,key] = dest.parts;
    try {
      if (dest.type==='asset' && /^[1-9][0-9]*$/.test(key)) {
        selectTab('assets'); return await showAsset(Number(key),false,library);
      }
      if (!['prompt','intake-style'].includes(dest.type)) return;
      const item=await api('/api/intake/locate?'+new URLSearchParams({type:dest.type,library,key}));
      if (dest.type==='prompt') {
        ++promptsSeq; promptsLoaded=true; promptLibSelect.value=library;
        selectTab('prompts'); renderPrompts([item]);
        setStatus(promptsStatus,'已按标记定位 · 刷新返回列表','ok');
      } else {
        ++stylesSeq; stylesLoaded=true; stylesItems=[item];
        selectTab('styles'); renderStyles([item]);
        setStatus(stylesStatus,'已按标记定位 · 刷新返回列表','ok');
      }
    } catch (e) { toast(errText(e),'err'); }
  }

  function styleCard(item) {
    var card = el('article', 'style-card');

    var thumb = el('div', 'style-thumb');
    var thumbUrl = item && item.thumb_url ? String(item.thumb_url) : '';
    if (thumbUrl) {
      var img = document.createElement('img');
      img.alt = (item && (item.title || item.file)) || '画风样图';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.src = withToken(thumbUrl);
      img.addEventListener('error', function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        thumb.appendChild(el('span', 'thumb-fallback', '缩略图加载失败'));
      });
      thumb.appendChild(img);
    } else {
      thumb.appendChild(el('span', 'thumb-fallback', '无样图'));
    }
    card.appendChild(thumb);

    var main = el('div', 'style-main');
    var head = el('div', 'style-head');
    head.appendChild(el('h2', 'style-title', item && (item.title || item.file) ? (item.title || item.file) : '未命名画风'));
    if (item && item.library_name) head.appendChild(el('span', 'badge', String(item.library_name)));
    if (item && item.pinned) head.appendChild(el('span', 'badge pin', '置顶'));
    main.appendChild(head);

    var metaRow = el('div', 'style-meta');
    metaRow.appendChild(el('span', 'meta-key', '底模'));
    metaRow.appendChild(el('span', 'meta-val', item && item.model ? item.model : '未标注'));
    main.appendChild(metaRow);

    if (item && item.trigger) {
      var triggerRow = el('div', 'style-meta');
      triggerRow.appendChild(el('span', 'meta-key', '触发词'));
      triggerRow.appendChild(el('span', 'meta-val', String(item.trigger)));
      main.appendChild(triggerRow);
    }
    if (item && item.note) {
      var noteRow = el('div', 'style-meta');
      noteRow.appendChild(el('span', 'meta-key', '备注'));
      noteRow.appendChild(el('span', 'meta-val', String(item.note)));
      main.appendChild(noteRow);
    }

    var groups = item && Array.isArray(item.groups) ? item.groups : [];
    if (!groups.length) main.appendChild(el('div', 'empty-inline', '没有可复制的 LoRA 组。'));
    groups.forEach(function (group) {
      var box = el('div', 'group');
      var groupHead = el('div', 'group-head');
      groupHead.appendChild(el('span', 'group-stage', stageLabel(group && group.stage)));
      var groupActions = el('div', 'group-actions');
      groupActions.appendChild(copyButton('复制 LoRA 串', group && group.loras_text, 'LoRA 串', 'btn tiny'));
      groupActions.appendChild(copyButton('复制行列表', group && group.loras_rows, '行列表', 'btn tiny'));
      groupHead.appendChild(groupActions);
      box.appendChild(groupHead);
      if (group && group.loras_text) box.appendChild(el('div', 'group-preview', group.loras_text));
      main.appendChild(box);
    });

    var actions = el('div', 'style-actions');
    actions.appendChild(studioButton(item && item.positive, item && item.negative));
    actions.appendChild(copyButton('复制提示词', item && item.positive, '提示词', 'btn'));
    actions.appendChild(pushNodeButton({
      title: item && (item.title || item.file),
      positive: item && item.positive,
      negative: item && item.negative,
      lora_rows: groups[0] && groups[0].loras_text
    }, 'btn'));
    var pinBtn = el('button', 'btn' + (item && item.pinned ? '' : ' ghost'), item && item.pinned ? '取消置顶' : '置顶');
    pinBtn.type = 'button';
    pinBtn.addEventListener('click', function () {
      pinStyle(item, pinBtn);
    });
    actions.appendChild(pinBtn);

    var editBtn = el('button', 'btn', '编辑');
    editBtn.type = 'button';
    editBtn.addEventListener('click', function () { openEdit(item); });
    actions.appendChild(editBtn);

    var exportBtn = el('button', 'btn', '导出 md');
    exportBtn.type = 'button';
    exportBtn.addEventListener('click', function () { exportStyleMd(item); });
    actions.appendChild(exportBtn);

    var genBtn = el('button', 'btn' + (IS_STANDALONE ? ' ghost' : ''), '用于生图');
    genBtn.type = 'button';
    genBtn.addEventListener('click', function () { styleToGen(item); });
    actions.appendChild(genBtn);
    if (item?.library_id && item.file) notes?.mount(actions,{type:'intake-style',
      id:notes.key(item.library_id,item.file),title:item.title||item.file,getText:()=>words(item)});
    main.appendChild(actions);

    card.appendChild(main);
    return card;
  }

  function renderStyles(items) {
    clear(styleList);
    stylesEmpty.hidden = items.length > 0;
    var fragment = document.createDocumentFragment();
    items.forEach(function (item) {
      fragment.appendChild(styleCard(item));
    });
    styleList.appendChild(fragment);
  }

  async function pinStyle(item, button) {
    if (!item || !item.file) return;
    button.disabled = true;
    var next = !item.pinned;
    try {
      await api('/api/intake/pin', { method: 'POST', body: { file: item.file, pinned: next } });
      toast(next ? '已置顶' : '已取消置顶', 'ok');
      await loadStyles();
    } catch (error) {
      toast('置顶失败：' + errText(error), 'err');
      button.disabled = false;
    }
  }

  async function loadStyles() {
    var seq = ++stylesSeq;
    setStatus(stylesStatus, '加载画风…', 'busy');
    var query = styleSearch.value.trim();
    var url = '/api/intake/styles?limit=200' + (query ? '&q=' + encodeURIComponent(query) : '');
    try {
      var data = await api(url);
      if (seq !== stylesSeq) return;
      var items = data && Array.isArray(data.items) ? data.items : [];
      stylesItems = items;
      stylesLoaded = true;
      if (styleMode === 'dedupe') return;
      renderStyles(items);
      if (data && data.hint === 'vault_not_found') {
        setStatus(stylesStatus, '未找到 vault：先配置图库目录。', 'warn');
      } else {
        setStatus(stylesStatus, items.length ? '共 ' + items.length + ' 个画风档案' : '没有匹配的画风档案', items.length ? 'ok' : 'warn');
      }
    } catch (error) {
      if (seq !== stylesSeq) return;
      stylesLoaded = false;
      stylesItems = [];
      if (styleMode === 'dedupe') return;
      clear(styleList);
      stylesEmpty.hidden = false;
      setStatus(stylesStatus, '画风加载失败：' + errText(error), 'err');
    }
  }

  /* ---------------- 画风去重：按 LoRA 名字集合分组，组内翻页 ---------------- */

  function dedupeThumb(item) {
    var thumb = el('div', 'style-thumb dedupe-thumb');
    var url = item && item.thumb_url ? String(item.thumb_url) : '';
    if (url) {
      var img = document.createElement('img');
      img.alt = (item && (item.title || item.file)) ? String(item.title || item.file) : '画风样图';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.src = withToken(url);
      img.addEventListener('error', function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        thumb.appendChild(el('span', 'thumb-fallback', '缩略图加载失败'));
      });
      thumb.appendChild(img);
    } else {
      thumb.appendChild(el('span', 'thumb-fallback', '无样图'));
    }
    return thumb;
  }

  function dedupeBlock(label, text, toastLabel) {
    var box = el('div', 'dedupe-block');
    var head = el('div', 'dedupe-block-head');
    head.appendChild(el('span', 'dedupe-label', label));
    head.appendChild(copyButton('复制', text, toastLabel, 'btn tiny'));
    box.appendChild(head);
    box.appendChild(el('pre', 'dedupe-pre', text ? String(text) : '（空）'));
    return box;
  }

  function dedupeStep(index, delta) {
    var group = dedupeState.groups[index];
    var total = group && Array.isArray(group.items) ? group.items.length : 0;
    if (!total) return;
    var current = dedupeState.pages[index] || 0;
    var next = Math.max(0, Math.min(total - 1, current + delta));
    if (next === current) return;
    dedupeState.pages[index] = next;
    renderDedupe();
  }

  function dedupeCard(group, index) {
    var items = group && Array.isArray(group.items) ? group.items : [];
    var pos = Math.min(dedupeState.pages[index] || 0, Math.max(0, items.length - 1));
    var item = items[pos] || {};

    var card = el('article', 'dedupe-card');
    card.setAttribute('data-dedupe', 'group');

    var head = el('div', 'dedupe-head');
    var count = el('span', 'dedupe-count', '重复 ' + items.length + ' 条');
    count.setAttribute('data-dedupe', 'count');
    head.appendChild(count);
    if (group && group.signature) {
      head.appendChild(el('span', 'pill dedupe-sig', String(group.signature).slice(0, 10)));
    }
    if (group && group.cross_library) {
      head.appendChild(el('span', 'pill dedupe-sig', '跨库重复'));
    }
    card.appendChild(head);

    var body = el('div', 'dedupe-body');
    body.appendChild(dedupeThumb(item));

    var main = el('div', 'dedupe-main');
    // 卡头固定写「重复 N 条」，翻页后靠这一行认人：标题 + 文件名（小字）。
    var nameRow = el('div', 'dedupe-meta');
    nameRow.appendChild(el('span', 'meta-key', '当前'));
    var nameVal = el('span', 'meta-val');
    var nameTitle = el('span', 'dedupe-title', item.title ? String(item.title) : '未命名画风');
    nameTitle.setAttribute('data-dedupe', 'title');
    var nameFile = el('span', 'dedupe-file', item.file ? String(item.file) : '');
    nameFile.setAttribute('data-dedupe', 'file');
    nameVal.appendChild(nameTitle);
    nameVal.appendChild(nameFile);
    nameRow.appendChild(nameVal);
    main.appendChild(nameRow);

    var modelRow = el('div', 'dedupe-meta');
    modelRow.appendChild(el('span', 'meta-key', '底模'));
    modelRow.appendChild(el('span', 'meta-val', item.model ? String(item.model) : '未标注'));
    main.appendChild(modelRow);

    var libRow = el('div', 'dedupe-meta');
    libRow.appendChild(el('span', 'meta-key', '所在库'));
    libRow.appendChild(el('span', 'meta-val', item.library_name ? String(item.library_name) : '未标注'));
    main.appendChild(libRow);

    var posRow = el('div', 'dedupe-meta');
    posRow.appendChild(el('span', 'meta-key', '进度'));
    var posText = el('span', 'meta-val dedupe-pos', '第 ' + (items.length ? pos + 1 : 0) + '/' + items.length + ' 条');
    posText.setAttribute('data-dedupe', 'pos');
    posRow.appendChild(posText);
    main.appendChild(posRow);

    main.appendChild(dedupeBlock('LoRA 串', item.loras_text, 'LoRA 串'));
    main.appendChild(dedupeBlock('权重行', item.loras_rows, '行列表'));
    main.appendChild(dedupeBlock('正向提示词', item.positive, '提示词'));
    if (item.negative) main.appendChild(dedupeBlock('负向提示词', item.negative, '反向提示词'));
    body.appendChild(main);
    card.appendChild(body);

    var foot = el('div', 'dedupe-foot');
    var prev = el('button', 'btn tiny dedupe-prev', '‹ 上一条');
    prev.type = 'button';
    prev.setAttribute('data-dedupe', 'prev');
    if (index === 0) prev.id = 'dedupe-prev';
    prev.disabled = pos <= 0;
    prev.addEventListener('click', function () { dedupeStep(index, -1); });

    var next = el('button', 'btn tiny dedupe-next', '下一条 ›');
    next.type = 'button';
    next.setAttribute('data-dedupe', 'next');
    if (index === 0) next.id = 'dedupe-next';
    next.disabled = pos >= items.length - 1;
    next.addEventListener('click', function () { dedupeStep(index, 1); });

    foot.appendChild(prev);
    foot.appendChild(next);
    card.appendChild(foot);
    return card;
  }

  function renderDedupe() {
    clear(dedupeList);
    var groups = dedupeState.groups;
    if (!groups.length) {
      dedupeList.appendChild(el('div', 'empty-inline', '没有重复画风。'));
      return;
    }
    var fragment = document.createDocumentFragment();
    groups.forEach(function (group, index) {
      fragment.appendChild(dedupeCard(group, index));
    });
    dedupeList.appendChild(fragment);
  }

  async function loadDedupe() {
    var seq = ++dedupeState.seq;
    setStatus(stylesStatus, '扫描重复画风…', 'busy');
    try {
      var data = await api('/api/intake/dedupe', { method: 'POST', body: {} });
      if (seq !== dedupeState.seq) return;
      var groups = data && Array.isArray(data.groups) ? data.groups : [];
      dedupeState.groups = groups;
      dedupeState.pages = groups.map(function () { return 0; });
      dedupeState.stats = data || {};
      dedupeState.loaded = true;
      renderDedupe();
      if (styleMode !== 'dedupe') return;
      var total = Number(data && data.total) || 0;
      var skipped = Number(data && data.skipped) || 0;
      var dupItems = Number(data && data.dup_items) || 0;
      if (dedupeCount) {
        dedupeCount.textContent = '重复 ' + dupItems + ' 条 · ' + groups.length + ' 组';
        dedupeCount.hidden = false;
      }
      if (data && data.hint === 'vault_not_found') {
        setStatus(stylesStatus, '未找到 vault：先配置图库目录。', 'warn');
      } else if (!groups.length) {
        setStatus(stylesStatus, '没有重复画风（扫描 ' + total + ' 条，' + skipped + ' 条无 LoRA）。', 'ok');
      } else {
        setStatus(
          stylesStatus,
          groups.length + ' 组重复，共 ' + dupItems + ' 条（扫描 ' + total + ' 条，' + skipped + ' 条无 LoRA 跳过）',
          'ok'
        );
      }
    } catch (error) {
      if (seq !== dedupeState.seq) return;
      dedupeState.loaded = false;
      dedupeState.groups = [];
      dedupeState.pages = [];
      dedupeState.stats = {};
      if (dedupeCount) dedupeCount.hidden = true;
      clear(dedupeList);
      dedupeList.appendChild(el('div', 'empty-inline', '去重扫描失败：' + errText(error)));
      setStatus(stylesStatus, '去重扫描失败：' + errText(error), 'err');
    }
  }

  function setStyleMode(mode) {
    styleMode = mode === 'dedupe' ? 'dedupe' : 'normal';
    var dedupe = styleMode === 'dedupe';
    styleList.hidden = dedupe;
    dedupeList.hidden = !dedupe;
    if (dedupe) stylesEmpty.hidden = true;
    if (dedupeCount) dedupeCount.hidden = !dedupe;
    if (styleDedupeBtn) {
      styleDedupeBtn.classList.toggle('active', dedupe);
      styleDedupeBtn.classList.toggle('ghost', !dedupe);
      styleDedupeBtn.setAttribute('aria-pressed', dedupe ? 'true' : 'false');
    }
    if (styleNormalBtn) {
      styleNormalBtn.classList.toggle('ghost', dedupe);
      styleNormalBtn.setAttribute('aria-pressed', dedupe ? 'false' : 'true');
    }
    if (dedupe) {
      // 每次点「去重」都强制重扫：库可能在别处改过，缓存失效时也要能手动刷新。
      loadDedupe();
      return;
    }
    if (stylesLoaded) {
      renderStyles(stylesItems);
      setStatus(
        stylesStatus,
        stylesItems.length ? '共 ' + stylesItems.length + ' 个画风档案' : '没有匹配的画风档案',
        stylesItems.length ? 'ok' : 'warn'
      );
    } else {
      loadStyles();
    }
  }

  /* ---------------- 编辑画风（标题 / 触发词 / 置顶 / 备注） ---------------- */

  function openEdit(item) {
    if (!item || !item.file) {
      toast('这条画风没有文件名', 'warn');
      return;
    }
    editState.item = item;
    editFile.textContent = String(item.file);
    editTitle.value = item.title ? String(item.title) : '';
    editTrigger.value = item.trigger ? String(item.trigger) : '';
    editPinned.checked = !!item.pinned;
    editNote.value = item.note ? String(item.note) : '';
    setStatus(editStatus, '', '');
    editModal.hidden = false;
    try { editTitle.focus(); editTitle.select(); } catch (error) { /* 老浏览器没有 select */ }
  }

  function closeEdit() {
    editModal.hidden = true;
    editState.item = null;
  }

  async function saveEdit() {
    var item = editState.item;
    if (!item) {
      closeEdit();
      return;
    }
    var patch = {
      title: editTitle.value.trim(),
      trigger: editTrigger.value.trim(),
      pinned: editPinned.checked,
      note: editNote.value.trim()
    };
    editSave.disabled = true;
    setStatus(editStatus, '保存中…', 'busy');
    try {
      var data = await api('/api/intake/edit', { method: 'POST', body: { file: item.file, patch: patch } });
      var changed = data && Array.isArray(data.changed) ? data.changed : [];
      toast('已保存' + (changed.length ? '：' + changed.join(' / ') : '（无变化）'), 'ok');
      closeEdit();
      invalidateLibraries();
      await loadStyles();
    } catch (error) {
      setStatus(editStatus, '保存失败：' + errText(error), 'err');
    } finally {
      editSave.disabled = false;
    }
  }

  /* ---------------- 提示词 ---------------- */

  function promptRow(entry) {
    var index = entry && entry.i !== null && entry.i !== undefined ? String(entry.i) : '';
    var positive = entry && entry.p !== null && entry.p !== undefined ? String(entry.p) : '';
    var negative = entry && entry.n !== null && entry.n !== undefined ? String(entry.n) : '';
    var imageUrl = entry && entry.image_url ? String(entry.image_url) : '';

    var row = el('article', 'prompt-row');
    row.appendChild(el('div', 'prompt-index', index ? '#' + index : '#'));

    var main = el('div', 'prompt-main');
    if (imageUrl) {
      var thumb = el('img', 'prompt-thumb');
      thumb.src = withToken(imageUrl);
      thumb.alt = '样图';
      thumb.loading = 'lazy';
      thumb.addEventListener('click', function () {
        window.open(withToken(imageUrl), '_blank', 'noopener');
      });
      main.appendChild(thumb);
    }
    var body = el('div', 'prompt-body');
    var text = el('div', 'prompt-text', positive || '（空）');
    if (positive.length > 240) {
      text.classList.add('clamp');
      body.appendChild(text);
      var toggle = el('button', 'link-btn', '展开');
      toggle.type = 'button';
      toggle.addEventListener('click', function () {
        var clamped = text.classList.toggle('clamp');
        toggle.textContent = clamped ? '展开' : '收起';
      });
      body.appendChild(toggle);
    } else {
      body.appendChild(text);
    }
    if (negative) body.appendChild(el('div', 'prompt-neg', '反向：' + negative));
    main.appendChild(body);
    row.appendChild(main);

    var actions = el('div', 'prompt-actions');
    actions.appendChild(copyButton('复制', positive, '提示词', 'btn primary'));
    actions.appendChild(studioButton(positive, negative));
    if (negative) actions.appendChild(copyButton('复制反向', negative, '反向提示词', 'btn'));
    actions.appendChild(pushNodeButton({
      title: index ? '#' + index : '提示词',
      positive: positive,
      negative: negative
    }, 'btn'));
    if (entry?.annotation_key && entry.library_id) notes?.mount(actions,{type:'prompt',
      id:notes.key(entry.library_id,entry.annotation_key),title:'提示词 #'+index,
      getText:()=>words({positive,negative})});
    row.appendChild(actions);
    return row;
  }

  function renderPrompts(items) {
    clear(promptList);
    promptsEmpty.hidden = items.length > 0;
    var fragment = document.createDocumentFragment();
    items.forEach(function (entry) {
      fragment.appendChild(promptRow(entry));
    });
    promptList.appendChild(fragment);
  }

  async function loadPrompts() {
    var seq = ++promptsSeq;
    setStatus(promptsStatus, '加载提示词…', 'busy');
    var query = promptSearch.value.trim();
    var lib = promptLibSelect ? String(promptLibSelect.value || '') : '';
    var url = '/api/intake/prompts?limit=200' +
      (lib ? '&lib=' + encodeURIComponent(lib) : '') +
      (query ? '&q=' + encodeURIComponent(query) : '');
    try {
      var data = await api(url);
      if (seq !== promptsSeq) return;
      var items = data && Array.isArray(data.items) ? data.items : [];
      var total = data && typeof data.total === 'number' ? data.total : items.length;
      renderPrompts(items);
      promptsLoaded = true;
      if (!total) {
        setStatus(promptsStatus, '没有匹配的提示词', 'warn');
      } else {
        var more = items.length < total ? '（显示前 ' + items.length + ' 条）' : '';
        var libName = '';
        if (lib && promptLibs.length) {
          var hit = promptLibs.filter(function (x) { return String(x.id) === lib; })[0];
          if (hit) libName = ' · ' + String(hit.name || hit.id);
        }
        setStatus(promptsStatus, '共 ' + total + ' 条' + more + libName, 'ok');
      }
    } catch (error) {
      if (seq !== promptsSeq) return;
      promptsLoaded = false;
      clear(promptList);
      promptsEmpty.hidden = false;
      setStatus(promptsStatus, '提示词加载失败：' + errText(error), 'err');
    }
  }

  /* ---------------- 图库查看器 ---------------- */

  var VIEWER_ERRORS = {
    viewer_not_found: '未配置查看器：在 settings.json 填 viewer_exe',
    viewer_failed: '启动失败（超时或进程退出）'
  };
  var viewerBusy = false;

  function setViewerState(text, kind) {
    if (!viewerState) return;
    viewerState.textContent = String(text || '');
    viewerState.className = 'viewer-state' + (kind ? ' ' + kind : '');
    viewerState.removeAttribute('title');
  }

  function viewerErrorText(code) {
    return VIEWER_ERRORS[code] || '查看器操作失败（' + String(code || '未知错误') + '）';
  }

  function viewerStatusText(data) {
    if (data && data.builtin) return '查看器：内置网页版';
    if (data && data.running === true) return '查看器：运行中';
    if (data && data.error === 'viewer_not_found') return '查看器：未启动（未配置 viewer_exe）';
    if (data && data.error) return viewerErrorText(String(data.error));
    return '查看器：未启动';
  }

  function openViewerWindow(url) {
    var target = safePreviewUrl(withToken(url));
    if (!target) {
      toast('查看器没有返回地址', 'warn');
      return;
    }
    var win = window.open(target, '_blank', 'noopener,noreferrer');
    if (win) win.opener = null;
    else toast('新窗口被浏览器拦截，请允许弹窗后重试', 'warn');
  }

  async function loadViewerStatus() {
    if (!viewerState) return;
    try {
      var data = await api('/api/intake/viewer', { method: 'POST', body: { action: 'status' } });
      var running = !!(data && data.running === true);
      setViewerState(viewerStatusText(data), running ? 'ok' : (data && data.error ? 'warn' : ''));
    } catch (error) {
      if (error.status === 401 || error.code === 'unauthorized') {
        setViewerState('查看器：需要 token', 'warn');
      } else {
        setViewerState('查看器：状态未知', 'err');
        viewerState.title = errText(error);
      }
    }
  }

  async function openViewer() {
    if (viewerBusy) return;
    viewerBusy = true;
    if (viewerBtn) viewerBtn.disabled = true;
    setViewerState('查看器：启动中…', 'busy');
    try {
      var data = await api('/api/intake/viewer', { method: 'POST', body: { action: 'open' } });
      if (data && data.builtin) {
        setViewerState('查看器：内置网页版已打开', 'ok');
        if (data.url) openViewerWindow(String(data.url));
        else toast('内置查看器没有返回地址', 'warn');
      } else if (data && data.running === true) {
        var pid = data.spawned_pid;
        var label = pid ? '已启动（pid ' + pid + '）' : '已在运行';
        setViewerState('查看器：' + label, 'ok');
        if (data.url) openViewerWindow(String(data.url));
        else toast('查看器已启动，但没有返回地址', 'warn');
      } else if (data && data.error) {
        setViewerState(viewerErrorText(String(data.error)), 'warn');
      } else {
        setViewerState('查看器：未启动', '');
      }
    } catch (error) {
      if (error.status === 401 || error.code === 'unauthorized') {
        setViewerState('查看器：需要 token', 'warn');
      } else {
        setViewerState('查看器：' + errText(error), 'err');
      }
    } finally {
      viewerBusy = false;
      if (viewerBtn) viewerBtn.disabled = false;
    }
  }

  /* ---------------- 生图 ---------------- */

  function loraFieldText(value) {
    if (value === null || value === undefined) return '';
    if (Array.isArray(value)) {
      var parts = value.map(function (row) {
        if (row === null || row === undefined) return '';
        if (typeof row === 'string') return row;
        if (typeof row === 'object') {
          if (Array.isArray(row.__value__)) return '';
          if (!row.name) return '';
          var weight = row.strength === null || row.strength === undefined ? '1' : String(row.strength);
          return String(row.name) + ':' + weight;
        }
        return String(row);
      });
      return parts.filter(Boolean).join(', ');
    }
    if (typeof value === 'object' && Array.isArray(value.__value__)) return loraFieldText(value.__value__);
    return String(value);
  }

  function renderGenForm(detail) {
    clear(genForm);
    genState.fields = [];
    var fields = detail && Array.isArray(detail.fields) ? detail.fields : [];
    if (!fields.length) {
      genForm.appendChild(el('div', 'empty-inline', '这个工作流没有可填的参数。'));
      return;
    }

    fields.forEach(function (field) {
      var key = field && field.key ? String(field.key) : '';
      if (!key) return;
      var type = String(field.type || 'text');
      var value = field.default;
      var wrap = el('div', 'gen-field');
      var labelText = String(field.label || key) + (field.stale ? '（图里残留值）' : '');
      wrap.appendChild(el('div', 'field-label', labelText));

      var control;
      if (type === 'textarea') {
        control = document.createElement('textarea');
        control.rows = key === 'positive' || key === 'negative' ? 4 : 2;
        control.value = value === null || value === undefined ? '' : String(value);
        control.spellcheck = false;
      } else if (type === 'loras') {
        control = document.createElement('textarea');
        control.rows = 3;
        control.spellcheck = false;
        control.placeholder = '<lora:名:模型权重:CLIP权重> 或 名:权重,名:权重';
        control.value = loraFieldText(value);
      } else if (type === 'int' || type === 'float' || type === 'seed') {
        control = document.createElement('input');
        // 64 位 seed 超出 JS Number 安全整数范围：seed 用文本输入，保留原始十进制字符串。
        control.type = type === 'seed' ? 'text' : 'number';
        if (type === 'seed') control.inputMode = 'numeric';
        control.step = field.step !== undefined && field.step !== null ? String(field.step) : (type === 'float' ? '0.1' : '1');
        if (field.min !== undefined && field.min !== null) control.min = String(field.min);
        if (field.max !== undefined && field.max !== null) control.max = String(field.max);
        control.value = value === null || value === undefined ? '' : String(value);
      } else if (type === 'select') {
        var options = Array.isArray(field.options) ? field.options.map(String) : [];
        var current = value === null || value === undefined ? '' : String(value);
        if (options.length) {
          control = document.createElement('select');
          options.forEach(function (opt) {
            var node = el('option', null, opt);
            node.value = opt;
            control.appendChild(node);
          });
          if (current && options.indexOf(current) === -1) {
            var extraOpt = el('option', null, current);
            extraOpt.value = current;
            control.insertBefore(extraOpt, control.firstChild);
          }
          control.value = current;
        } else {
          control = document.createElement('input');
          control.type = 'text';
          control.value = current;
          control.spellcheck = false;
          control.placeholder = 'ComfyUI 离线，手填模型名';
        }
      } else if (type === 'bool') {
        control = document.createElement('input');
        control.type = 'checkbox';
        control.checked = !!value;
      } else {
        control = document.createElement('input');
        control.type = 'text';
        control.value = value === null || value === undefined ? '' : String(value);
        control.spellcheck = false;
      }

      control.id = 'gen-f-' + key;
      wrap.appendChild(control);
      if (field.hint) wrap.appendChild(el('p', 'hint', String(field.hint)));
      genForm.appendChild(wrap);
      genState.fields.push({ key: key, type: type, control: control });
    });
  }

  async function loadWorkflowDetail(id) {
    if (!id) {
      genState.detail = null;
      genState.fields = [];
      clear(genForm);
      genWorkflowPill.textContent = '';
      setStatus(genStatus, '没有可用工作流。', 'warn');
      return;
    }
    setStatus(genStatus, '加载工作流参数…', 'busy');
    try {
      var detail = await api('/api/workflows?id=' + encodeURIComponent(id));
      genState.detail = detail && typeof detail === 'object' ? detail : null;
      genWorkflowPill.textContent = detail && (detail.name || detail.id) ? String(detail.name || detail.id) : id;
      renderGenForm(genState.detail);
      var description = detail && detail.description ? String(detail.description) : '';
      setStatus(genStatus, description || '参数已载入，可以点「生成」。', 'ok');
    } catch (error) {
      genState.detail = null;
      genState.fields = [];
      clear(genForm);
      setStatus(genStatus, '工作流参数加载失败：' + errText(error), 'err');
    }
  }

  async function loadWorkflows() {
    setStatus(genStatus, '加载工作流列表…', 'busy');
    var data;
    try {
      data = await api('/api/workflows');
    } catch (error) {
      genState.loaded = false;
      setStatus(genStatus, '工作流列表加载失败：' + errText(error), 'err');
      return;
    }
    var list = data && Array.isArray(data.workflows) ? data.workflows : [];
    genState.workflows = list;
    genState.loaded = true;

    var keep = genWorkflow.value;
    clear(genWorkflow);
    if (!list.length) {
      genState.detail = null;
      genState.fields = [];
      clear(genForm);
      genWorkflowPill.textContent = '';
      setStatus(genStatus, '框架没有配置任何工作流。', 'warn');
      return;
    }
    list.forEach(function (row) {
      var id = row && row.id ? String(row.id) : '';
      if (!id) return;
      var label = row.name ? String(row.name) : id;
      if (row.default === true) label += '（默认）';
      var option = el('option', null, label);
      option.value = id;
      genWorkflow.appendChild(option);
    });
    var pick = '';
    if (keep && list.some(function (row) { return row && String(row.id) === keep; })) pick = keep;
    else if (data && data.default) pick = String(data.default);
    else pick = String(list[0].id || '');
    genWorkflow.value = pick;
    await loadWorkflowDetail(pick);
  }

  function ensureWorkflows() {
    if (genState.loaded) return Promise.resolve();
    if (genState.pending) return genState.pending;
    genState.pending = loadWorkflows().then(function (value) {
      genState.pending = null;
      return value;
    }, function (error) {
      genState.pending = null;
      throw error;
    });
    return genState.pending;
  }

  function readGenField(entry) {
    var control = entry.control;
    if (entry.type === 'bool') return control.checked;
    var raw = String(control.value === null || control.value === undefined ? '' : control.value).trim();
    if (raw === '') return undefined;
    if (entry.type === 'seed') {
      if (!/^-?\d+$/.test(raw)) return undefined;
      // 安全整数内仍发 number；超过 2^53 保留字符串，由后端 int() 精确解析。
      var safe = Number(raw);
      return Number.isSafeInteger(safe) ? safe : raw;
    }
    if (entry.type === 'int') {
      var intValue = Number(raw);
      return isFinite(intValue) ? Math.trunc(intValue) : undefined;
    }
    if (entry.type === 'float') {
      var floatValue = Number(raw);
      return isFinite(floatValue) ? floatValue : undefined;
    }
    return raw;
  }

  function collectGenParams() {
    var params = {};
    genState.fields.forEach(function (entry) {
      var value = readGenField(entry);
      if (value === undefined) return;
      params[entry.key] = value;
    });
    return params;
  }

  function showProgress(percent, text) {
    genProgressWrap.hidden = false;
    var safe = Math.max(0, Math.min(100, Number(percent) || 0));
    genProgress.style.width = safe + '%';
    genProgressText.textContent = String(text || (safe + '%'));
  }

  function hideProgress() {
    genProgressWrap.hidden = true;
    genProgress.style.width = '0%';
    genProgressText.textContent = '0%';
  }

  function jobErrorText(job) {
    var bits = [];
    if (job && job.detail) bits.push(String(job.detail));
    var failure = job && job.failure;
    if (failure && typeof failure === 'object') {
      if (failure.exception_message) bits.push(String(failure.exception_message));
      else if (failure.summary) bits.push(String(failure.summary));
      else if (failure.node_type || failure.node_id) {
        bits.push('节点 ' + String(failure.node_type || '') + (failure.node_id ? '（' + failure.node_id + '）' : ''));
      }
    } else if (failure) {
      bits.push(String(failure));
    }
    if (job && job.hint) bits.push(String(job.hint));
    return bits.filter(Boolean).join(' / ') || '未知原因';
  }

  function imageRelPath(item) {
    if (!item) return '';
    var url = item.url ? String(item.url) : '';
    if (url) {
      try {
        var parsed = new URL(url, location.origin);
        var value = parsed.searchParams.get('path');
        if (value) return value;
      } catch (error) {
        /* 继续用字段兜底 */
      }
    }
    if (item.path) return String(item.path);
    var sub = item.subfolder ? String(item.subfolder).replace(/^\/+|\/+$/g, '') : '';
    var file = item.filename ? String(item.filename) : '';
    if (file) return sub ? sub + '/' + file : file;
    return '';
  }

  async function importPath(path, targets, button) {
    if (!path) {
      toast('没有可导入的路径', 'warn');
      return;
    }
    if (button) button.disabled = true;
    try {
      var data = await api('/api/intake/import', { method: 'POST', body: { path: path, targets: targets } });
      if (data.asset) {
        const status = LOGIC.archiveStatus(data);
        invalidateLibraries();
        return toast(status.message, status.kind);
      }
      var results = data && Array.isArray(data.results) ? data.results : [];
      var addedCount = results.filter(function (row) {
        return row && row.ok && !row.skipped && !row.updated;
      }).length;
      var dup = results.filter(function (row) { return row && row.duplicate; })[0];
      var changed = results.filter(function (row) { return row && row.updated; })[0];
      if (addedCount) {
        toast('已导入' + targetLabel(targets[0]) + '（' + addedCount + ' / ' + results.length + '）', 'ok');
        invalidateLibraries();
      } else if (changed) {
        toast(changed.message || '已存在，仅补上缺失样图', 'warn');
        invalidateLibraries();
      } else if (dup) {
        toast(dup.message || '与现有库完全一致，已跳过录入', 'warn');
      } else {
        var first = results[0] || {};
        toast('导入失败：' + (first.error || '没有成功的目标'), 'err');
      }
    } catch (error) {
      toast('导入失败：' + errText(error), 'err');
    } finally {
      if (button) button.disabled = false;
    }
  }

  function genImageCard(item) {
    var rel = imageRelPath(item);
    var name = item && (item.name || item.filename)
      ? String(item.name || item.filename)
      : (rel ? baseName(rel) : '图片');
    var url = rel ? '/api/image?path=' + encodeURIComponent(rel) : (item && item.url ? String(item.url) : '');

    var card = el('article', 'gen-image');
    var thumb = el('div', 'gen-thumb');
    if (url) {
      var img = document.createElement('img');
      img.alt = name;
      img.loading = 'lazy';
      img.decoding = 'async';
      img.src = withToken(url);
      img.addEventListener('error', function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        thumb.appendChild(el('span', 'thumb-fallback', '预览加载失败'));
      });
      thumb.appendChild(img);
    } else {
      thumb.appendChild(el('span', 'thumb-fallback', '无预览'));
    }
    card.appendChild(thumb);

    var main = el('div', 'gen-image-main');
    main.appendChild(el('div', 'gen-image-name', name));
    if (rel) main.appendChild(el('div', 'gen-image-path', rel));

    var actions = el('div', 'style-actions');
    var styleBtn = el('button', 'btn primary', '导入画风库');
    styleBtn.type = 'button';
    styleBtn.addEventListener('click', function () { importPath(rel, ['style'], styleBtn); });
    actions.appendChild(styleBtn);

    var promptBtn = el('button', 'btn', '导入提示词库');
    promptBtn.type = 'button';
    promptBtn.addEventListener('click', function () { importPath(rel, ['prompt'], promptBtn); });
    actions.appendChild(promptBtn);

    var previewBtn = el('button', 'btn', '预览');
    previewBtn.type = 'button';
    previewBtn.addEventListener('click', function () {
      if (!url) { toast('这张图没有可用地址', 'warn'); return; }
      openPreview(withToken(url), name);
    });
    actions.appendChild(previewBtn);

    var downloadBtn = el('button', 'btn', '下载');
    downloadBtn.type = 'button';
    downloadBtn.addEventListener('click', function () {
      if (!rel) { toast('这张图没有可用路径', 'warn'); return; }
      downloadViaFetch('/api/intake/export?kind=image&path=' + encodeURIComponent(rel), name);
    });
    actions.appendChild(downloadBtn);

    main.appendChild(actions);
    card.appendChild(main);
    return card;
  }

  function finishGen(message, kind, badge) {
    genState.running = false;
    genState.pollSeq += 1;            /* 让在途轮询失效 */
    clearTimeout(genState.timer);
    genState.timer = 0;
    genRun.disabled = false;
    genResultStatus.textContent = badge || (kind === 'err' ? '失败' : (kind === 'warn' ? '中断' : '完成'));
    setStatus(genStatus, message, kind);
  }

  function schedulePoll(seq, promptId) {
    clearTimeout(genState.timer);
    genState.timer = setTimeout(function () { pollGen(seq, promptId); }, document.hidden ? 15000 : POLL_INTERVAL);
  }

  async function pollGen(seq, promptId) {
    if (seq !== genState.pollSeq) return;
    genState.pollCount += 1;

    try {
      var progressInfo = await api('/api/progress?id=' + encodeURIComponent(promptId));
      if (seq !== genState.pollSeq) return;
      var percent = progressInfo && isFinite(Number(progressInfo.percent)) ? Number(progressInfo.percent) : 0;
      var stateText = progressInfo && progressInfo.state ? String(progressInfo.state) : 'unknown';
      var nodeText = progressInfo && progressInfo.node ? String(progressInfo.node) : '';
      showProgress(percent, percent.toFixed(1) + '% · ' + stateText + (nodeText ? ' · ' + nodeText : ''));
    } catch (error) {
      /* 进度是尽力而为的展示，失败不影响终态判定 */
    }

    var job = null;
    try {
      job = await api('/api/job?id=' + encodeURIComponent(promptId));
    } catch (error) {
      if (seq !== genState.pollSeq) return;
      if (error.code === 'comfy_down' || error.status === 503) {
        hideProgress();
        finishGen('ComfyUI 离线：' + errText(error), 'err');
        return;
      }
      schedulePoll(seq, promptId);
      return;
    }
    if (seq !== genState.pollSeq) return;

    var status = job && job.status ? String(job.status) : 'unknown';
    if (status === 'done') {
      var images = job && Array.isArray(job.images) ? job.images : [];
      showProgress(100, '100%');
      genState.running = false;
      genState.pollSeq += 1;
      clearTimeout(genState.timer);
      genState.timer = 0;
      genRun.disabled = false;
      genResultStatus.textContent = images.length ? '完成 · ' + images.length + ' 张' : '完成（无图）';
      setStatus(genStatus, images.length ? '生成完成：可导入画风库 / 提示词库，或预览、下载。' : '任务完成但没有返回图片。', images.length ? 'ok' : 'warn');
      clear(genResultBody);
      if (!images.length) {
        genResultBody.appendChild(el('div', 'empty-inline', '没有返回图片。'));
        return;
      }
      images.forEach(function (row) { genResultBody.appendChild(genImageCard(row)); });
      return;
    }
    if (status === 'error') {
      hideProgress();
      finishGen('生成失败：' + jobErrorText(job), 'err');
      return;
    }
    if (status === 'cancelled') {
      hideProgress();
      finishGen('任务已取消。', 'warn');
      return;
    }

    genResultStatus.textContent = status === 'running' ? '生成中' : (status === 'queued' ? '排队中' : '等待中');
    setStatus(genStatus, '任务 ' + status + '（第 ' + genState.pollCount + ' 次轮询）', 'busy');
    if (genState.pollCount >= POLL_LIMIT) {
      hideProgress();
      finishGen('轮询超时（约 10 分钟），任务可能仍在跑：' + promptId, 'warn');
      return;
    }
    schedulePoll(seq, promptId);
  }

  async function runGen() {
    if (genState.running) return;
    var workflow = genWorkflow.value;
    if (!workflow) {
      setStatus(genStatus, '先选一个工作流。', 'warn');
      return;
    }
    if (!genState.detail || !genState.fields.length) {
      setStatus(genStatus, '工作流参数还没载入，稍后再点生成。', 'warn');
      return;
    }
    var params = collectGenParams();

    genState.running = true;
    genState.pollCount = 0;
    genState.promptId = '';
    genState.pollSeq += 1;
    var seq = genState.pollSeq;
    genRun.disabled = true;
    clear(genResultBody);
    genResultStatus.textContent = '提交中';
    showProgress(0, '提交中…');
    setStatus(genStatus, '提交生成任务…', 'busy');

    var data;
    try {
      data = await api('/api/run', { method: 'POST', body: { workflow: workflow, params: params } });
    } catch (error) {
      hideProgress();
      finishGen('提交失败：' + errText(error), 'err', '失败');
      return;
    }
    var promptId = data && data.prompt_id ? String(data.prompt_id) : '';
    if (!promptId) {
      hideProgress();
      finishGen('提交成功但没拿到 prompt_id。', 'err', '失败');
      return;
    }
    genState.promptId = promptId;
    genResultStatus.textContent = '排队中';
    setStatus(genStatus, '已提交：' + promptId + '，正在轮询进度…', 'ok');
    pollGen(seq, promptId);
  }

  function fillGenFromStyle(item) {
    if (!item) return;
    if (!genState.detail) {
      setStatus(genStatus, '还没有载入工作流，无法套用画风。', 'warn');
      return;
    }
    var params = LOGIC.buildRunParams(item, {});
    var applied = [];
    genState.fields.forEach(function (entry) {
      if (!Object.prototype.hasOwnProperty.call(params, entry.key)) return;
      var value = params[entry.key];
      if (entry.type === 'loras') entry.control.value = loraFieldText(value);
      else if (entry.type === 'bool') entry.control.checked = !!value;
      else entry.control.value = value === null || value === undefined ? '' : String(value);
      applied.push(entry.key);
    });
    if (!applied.length) {
      setStatus(genStatus, '当前工作流没有 positive / lora_stack 字段可载入（' + (item.title || item.file) + '）。', 'warn');
      return;
    }
    setStatus(genStatus, '已从画风载入：' + (item.title || item.file) + '（' + applied.join(' / ') + '）', 'ok');
  }

  /* ---------------- 画风本地资源检查 / 替换弹窗 ---------------- */

  function styleLabel(item) {
    return String((item && (item.title || item.file)) || '画风');
  }

  async function fetchStyleCheck(item) {
    var file = item && item.file ? String(item.file) : '';
    var path = item && item.path ? String(item.path) : '';
    if (!file && !path) return null;
    var query = 'file=' + encodeURIComponent(file);
    if (path) query += '&path=' + encodeURIComponent(path);
    try {
      return await api('/api/intake/style-check?' + query);
    } catch (error) {
      setStatus(genStatus, '本地资源检查失败，按原样载入：' + errText(error), 'warn');
      return null;
    }
  }

  function closeStyleCheck(result) {
    if (styleCheckModal) styleCheckModal.hidden = true;
    var resolve = styleCheckState.resolve;
    styleCheckState = { item: null, check: null, resolve: null };
    if (resolve) resolve(result || { action: 'cancel' });
  }

  function styleCheckRow(kind, name, meta, candidates, skipValue, skipLabel) {
    var row = el('div', 'style-check-row');
    row.setAttribute('data-kind', kind);
    row.setAttribute('data-name', name || '');
    row.appendChild(el('div', 'style-check-name', name || '（未命名）'));
    if (meta) row.appendChild(el('div', 'style-check-meta', meta));

    var select = document.createElement('select');
    var skip = el('option', null, skipLabel);
    skip.value = skipValue;
    select.appendChild(skip);
    (candidates || []).forEach(function (value) {
      var option = el('option', null, String(value));
      option.value = String(value);
      select.appendChild(option);
    });
    if (candidates && candidates.length) select.value = String(candidates[0]);
    else select.value = skipValue;
    row.appendChild(select);
    if (!candidates || !candidates.length) {
      row.appendChild(el(
        'div',
        'style-check-meta',
        kind === 'model' ? '本地没有可替换底模，可保留当前值。' : '本地没有可替换 LoRA，可跳过该项。'
      ));
    }
    return row;
  }

  function openStyleCheck(item, check) {
    styleCheckState.item = item;
    styleCheckState.check = check;
    if (styleCheckFile) styleCheckFile.textContent = String(item.file || '');
    if (styleCheckIntro) {
      styleCheckIntro.textContent = '画风「' + styleLabel(item) + '」有 ' + String(check.missing_count || 0)
        + ' 项本地缺失。逐项选择替换，或点「不使用该画风」保持当前参数不变。';
    }
    clear(styleCheckBody);
    (check.missing_loras || []).forEach(function (row) {
      var weight = row.model_weight === null || row.model_weight === undefined
        ? '' : ('权重 ' + String(row.model_weight));
      styleCheckBody.appendChild(styleCheckRow(
        'lora', row.name, weight, row.candidates, '__skip__', '不使用（跳过该 LoRA）'
      ));
    });
    if (check.model_checked && !check.model_local) {
      styleCheckBody.appendChild(styleCheckRow(
        'model', check.model, '底模本地缺失', check.model_candidates, '__keep__', '保留工作流当前底模'
      ));
    }
    if (styleCheckStatus) {
      var notes = [];
      if (!check.checked) {
        notes.push('本地清单不可用，未做检查。');
      } else {
        if (!check.lora_checked && check.active_lora_count) notes.push('LoRA 清单不可用，未检查 LoRA');
        if (check.model && !check.model_checked) notes.push('底模清单不可用，未检查底模');
      }
      styleCheckStatus.textContent = notes.join('；');
    }
    if (styleCheckModal) styleCheckModal.hidden = false;
    return new Promise(function (resolve) {
      styleCheckState.resolve = resolve;
    });
  }

  function applyStyleCheckDecisions() {
    var decisions = { loras: {}, model: '' };
    var rows = styleCheckBody ? styleCheckBody.querySelectorAll('.style-check-row') : [];
    Array.prototype.forEach.call(rows, function (row) {
      var select = row.querySelector('select');
      if (!select) return;
      var value = String(select.value || '');
      if (row.getAttribute('data-kind') === 'model') decisions.model = value;
      else decisions.loras[row.getAttribute('data-name') || ''] = value;
    });
    closeStyleCheck({ action: 'apply', decisions: decisions });
  }

  function styleWithDecisions(item, decisions) {
    var choices = (decisions && decisions.loras) || {};
    var groups = (item.groups || []).map(function (group) {
      var rows = [];
      (group.loras || []).forEach(function (row) {
        var pick = choices[row.name];
        if (pick === '__skip__') return;
        var copy = {};
        Object.keys(row).forEach(function (key) { copy[key] = row[key]; });
        if (pick && pick !== '__keep__') copy.name = pick;
        rows.push(copy);
      });
      var next = {};
      Object.keys(group).forEach(function (key) { next[key] = group[key]; });
      next.loras = rows;
      return next;
    });
    var out = {};
    Object.keys(item).forEach(function (key) { out[key] = item[key]; });
    out.groups = groups;
    return out;
  }

  function findModelField(currentModel, replacement) {
    var keys = ['unet', 'model', 'ckpt', 'checkpoint', 'model_name', 'base_model'];
    var fields = genState.fields || [];
    var index;
    for (index = 0; index < fields.length; index += 1) {
      var entry = fields[index];
      if (entry.type === 'select' && keys.indexOf(String(entry.key || '').toLowerCase()) !== -1) return entry;
    }
    if (!currentModel && !replacement) return null;
    for (index = 0; index < fields.length; index += 1) {
      var field = fields[index];
      if (field.type !== 'select' || !field.control || !field.control.options) continue;
      for (var opt = 0; opt < field.control.options.length; opt += 1) {
        var value = String(field.control.options[opt].value);
        if (value === String(currentModel || '') || value === String(replacement || '')) return field;
      }
    }
    return null;
  }

  function applyModelReplacement(value, currentModel) {
    var field = findModelField(currentModel, value);
    if (!field || !field.control) return false;
    var control = field.control;
    var exists = false;
    for (var index = 0; index < control.options.length; index += 1) {
      if (String(control.options[index].value) === String(value)) {
        exists = true;
        break;
      }
    }
    if (!exists) {
      var option = document.createElement('option');
      option.textContent = String(value);
      option.value = String(value);
      control.appendChild(option);
    }
    control.value = String(value);
    return true;
  }

  async function applyStyleWithCheck(item) {
    if (!item || styleCheckBusy) return;       // 在途请求 / 弹窗打开中：不重复发起
    styleCheckBusy = true;
    try {
      await applyStyleWithCheckInner(item);
    } finally {
      styleCheckBusy = false;
    }
  }

  async function applyStyleWithCheckInner(item) {
    if (!item) return;
    if (styleCheckState.resolve) return;       // 上一次弹窗还开着：不重复发起
    if (IS_STANDALONE) {
      toast('独立模式不支持生图（没有框架 / ComfyUI）', 'warn');
      return;
    }
    var check = await fetchStyleCheck(item);
    if (!check) {
      fillGenFromStyle(item);
      setStatus(genStatus, '本地资源检查失败，已按原样载入画风。', 'warn');
      return;
    }
    if (!check.has_missing) {
      fillGenFromStyle(item);
      var coverage = [];
      if (check.lora_checked) coverage.push('LoRA');
      if (check.model_checked) coverage.push('底模');
      if (!check.checked) {
        setStatus(genStatus, '画风已载入；本地清单不可用，未做缺失检查。', 'warn');
      } else {
        setStatus(
          genStatus,
          '画风已载入；本地 ' + (coverage.join(' / ') || '资源') + ' 检查通过。',
          'ok'
        );
      }
      return;
    }

    var result = await openStyleCheck(item, check);
    if (!result || result.action !== 'apply') {
      setStatus(
        genStatus,
        result && result.action === 'skip'
          ? '已选择不使用该画风，参数保持不变。'
          : '已取消，参数保持不变。',
        'warn'
      );
      return;
    }

    var decisions = result.decisions || {};
    var modified = styleWithDecisions(item, decisions);
    fillGenFromStyle(modified);

    var modelNote = '';
    if (check.model_checked && !check.model_local) {
      var modelValue = String(decisions.model || '');
      if (modelValue && modelValue !== '__keep__'
          && !applyModelReplacement(modelValue, check.model)) {
        modelNote = '；当前工作流没有可写的主模型字段，底模替换未应用';
      }
    }
    var skipped = 0;
    Object.keys(decisions.loras || {}).forEach(function (name) {
      if (decisions.loras[name] === '__skip__') skipped += 1;
    });
    setStatus(
      genStatus,
      '已按替换载入画风：' + styleLabel(item) + '（缺 ' + String(check.missing_count || 0)
        + ' 项' + (skipped ? '，跳过 ' + skipped + ' 个 LoRA' : '') + modelNote + '）',
      'ok'
    );
  }

  async function styleToGen(item) {
    if (IS_STANDALONE) {
      toast('独立模式不支持生图（没有框架 / ComfyUI）', 'warn');
      return;
    }
    selectTab('gen');
    try {
      await ensureWorkflows();
    } catch (error) {
      return;
    }
    await applyStyleWithCheck(item);
  }

  async function openStylePicker() {
    if (!genStyles.length) {
      try {
        var data = await api('/api/intake/styles?limit=200');
        genStyles = data && Array.isArray(data.items) ? data.items : [];
      } catch (error) {
        setStatus(genStatus, '画风加载失败：' + errText(error), 'err');
        return;
      }
    }
    clear(genStyleSelect);
    if (!genStyles.length) {
      setStatus(genStatus, '画风库为空：先入库一张带元数据的图。', 'warn');
      return;
    }
    genStyles.forEach(function (item, index) {
      var label = String(item.title || item.file || ('画风 ' + (index + 1)));
      if (item.model) label += ' · ' + String(item.model);
      var option = el('option', null, label);
      option.value = String(index);
      genStyleSelect.appendChild(option);
    });
    genStyleSelect.hidden = false;
    genStyleApply.hidden = false;
    setStatus(genStatus, '选一个画风，点「载入选中画风」。', '');
  }

  async function applyPickedStyle() {
    var index = Number(genStyleSelect.value);
    var item = genStyles[index];
    if (!item) {
      setStatus(genStatus, '没有选中画风。', 'warn');
      return;
    }
    await applyStyleWithCheck(item);
    genStyleSelect.hidden = true;
    genStyleApply.hidden = true;
  }

  /* ---------------- 图库 ---------------- */

  function galleryEndpoint(offset) {
    if (IS_STANDALONE) return '/api/intake/gallery?limit=' + GALLERY_PAGE + '&offset=' + offset;
    return '/api/images?limit=' + GALLERY_PAGE + '&offset=' + offset;
  }

  function tileUsable(item) {
    if (!item || typeof item !== 'object') return false;
    if (item.kind === 'video') return false;
    return true;
  }

  function galTile(item) {
    var name = item && (item.name || item.path) ? String(item.name || item.path) : '图片';
    var tile = el('button', 'gal-tile');
    tile.type = 'button';
    tile.title = name;

    var url = item && item.url ? String(item.url) : '';
    if (!url && item && item.path) {
      url = IS_STANDALONE
        ? '/api/intake/file?path=' + encodeURIComponent(String(item.path))
        : '/api/image?path=' + encodeURIComponent(String(item.path));
    }
    if (url) {
      var img = document.createElement('img');
      img.alt = name;
      img.loading = 'lazy';
      img.decoding = 'async';
      img.src = withToken(url);
      img.addEventListener('error', function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        tile.appendChild(el('span', 'thumb-fallback', '预览加载失败'));
      });
      tile.appendChild(img);
    } else {
      tile.appendChild(el('span', 'thumb-fallback', '无预览'));
    }
    tile.appendChild(el('span', 'gal-name', name));
    if (notes && item.scope && item.relative) notes.mount(tile,{...notes.gallery(item),badge:true});
    tile.addEventListener('click', function () { scanGalleryItem(item, tile); });
    return tile;
  }

  async function loadGallery(reset) {
    if (reset) {
      galState.offset = 0;
      galState.items = [];
      galState.scan = null;
      clear(galGrid);
      galDetail.hidden = true;
    }
    if (galSource) {
      galSource.textContent = IS_STANDALONE
        ? '图库来源：vault + uploads（独立模式）'
        : '图库来源：ComfyUI 输出目录';
    }
    setStatus(galStatus, reset ? '加载图库…' : '加载更多…', 'busy');
    var data;
    try {
      data = await api(galleryEndpoint(galState.offset));
    } catch (error) {
      setStatus(galStatus, '图库加载失败：' + errText(error), 'err');
      return;
    }
    var items = data && Array.isArray(data.items) ? data.items : [];
    var total = 0;
    if (data && typeof data.count === 'number') total = data.count;
    else if (data && typeof data.total === 'number') total = data.total;
    else total = galState.offset + items.length;
    galState.total = total;
    galState.loaded = true;
    items.forEach(function (item) {
      if (!tileUsable(item)) return;
      galState.items.push(item);
      galGrid.appendChild(galTile(item));
    });
    galState.offset += items.length;
    galEmpty.hidden = galState.items.length > 0;
    galMore.hidden = items.length === 0 || galState.offset >= total;
    setStatus(
      galStatus,
      galState.items.length ? '已显示 ' + galState.items.length + ' / ' + total + ' 张' : '图库为空',
      galState.items.length ? 'ok' : 'warn'
    );
  }

  function renderGalleryDetail(meta, item, path) {
    clear(galDetailBody);

    var previewUrl = item && item.url ? String(item.url) : '';
    if (previewUrl) {
      var box = el('div', 'gal-preview');
      var img = document.createElement('img');
      img.alt = item && (item.name || path) ? String(item.name || path) : '预览';
      img.src = withToken(previewUrl);
      box.appendChild(img);
      galDetailBody.appendChild(box);
    }

    galDetailBody.appendChild(buildScanView(meta, item && item.name ? String(item.name) : baseName(path)));

    var actions = el('div', 'style-actions');
    var styleBtn = el('button', 'btn primary', '导入画风库');
    styleBtn.type = 'button';
    styleBtn.disabled = !(meta && meta.ok);
    styleBtn.addEventListener('click', function () { importGallery('style', styleBtn); });
    actions.appendChild(styleBtn);

    var promptBtn = el('button', 'btn', '导入提示词库');
    promptBtn.type = 'button';
    promptBtn.disabled = !(meta && meta.ok);
    promptBtn.addEventListener('click', function () { importGallery('prompt', promptBtn); });
    actions.appendChild(promptBtn);

    if (previewUrl) {
      var previewBtn = el('button', 'btn', '预览');
      previewBtn.type = 'button';
      previewBtn.addEventListener('click', function () {
        openPreview(withToken(previewUrl), item && item.name ? String(item.name) : '预览');
      });
      actions.appendChild(previewBtn);
    }

    var downloadBtn = el('button', 'btn', '下载');
    downloadBtn.type = 'button';
    downloadBtn.addEventListener('click', function () {
      var name = item && (item.name || path) ? String(item.name || path) : 'image';
      downloadViaFetch('/api/intake/export?kind=image&path=' + encodeURIComponent(path), baseName(name));
    });
    actions.appendChild(downloadBtn);
    if (notes && item.scope && item.relative) notes.mount(actions,notes.gallery(item,()=>words(meta)));
    galDetailBody.appendChild(actions);
  }

  async function scanGalleryItem(item, tile) {
    var path = item && item.path ? String(item.path) : '';
    if (!path) {
      toast('这张图没有可用路径', 'warn');
      return;
    }
    if (tile) tile.classList.add('busy');
    galDetail.hidden = false;
    galDetailName.textContent = item && item.name ? String(item.name) : baseName(path);
    clear(galDetailBody);
    galDetailBody.appendChild(el('div', 'status busy', '正在解析元数据…'));
    setStatus(galStatus, '解析中：' + (item && item.name ? String(item.name) : path), 'busy');

    var meta;
    try {
      meta = await api('/api/intake/scan', { method: 'POST', body: { path: path } });
    } catch (error) {
      if (tile) tile.classList.remove('busy');
      clear(galDetailBody);
      galDetailBody.appendChild(el('div', 'notice', '解析失败：' + errText(error)));
      setStatus(galStatus, '解析失败：' + errText(error), 'err');
      return;
    }
    if (tile) tile.classList.remove('busy');
    galState.scan = { meta: meta, path: path, upload: meta && meta.upload ? String(meta.upload) : '', item: item };
    renderGalleryDetail(meta, item, path);
    setStatus(
      galStatus,
      meta && meta.ok ? '解析完成：' + sourceLabel(meta.source) + '，可导入。' : '未解析到元数据：仍可预览 / 下载。',
      meta && meta.ok ? 'ok' : 'warn'
    );
  }

  async function importGallery(target, button) {
    var scan = galState.scan;
    if (!scan) return;
    var body = { targets: [target] };
    if (scan.upload) body.upload = scan.upload;
    else body.path = scan.path;
    if (button) button.disabled = true;
    try {
      var data = await api('/api/intake/import', { method: 'POST', body: body });
      if (data.asset) {
        const status = LOGIC.archiveStatus(data);
        invalidateLibraries();
        setStatus(galStatus, status.message, status.kind);
        return toast(status.message, status.kind);
      }
      var results = data && Array.isArray(data.results) ? data.results : [];
      var addedCount = results.filter(function (row) {
        return row && row.ok && !row.skipped && !row.updated;
      }).length;
      var dup = results.filter(function (row) { return row && row.duplicate; })[0];
      var changed = results.filter(function (row) { return row && row.updated; })[0];
      if (addedCount) {
        toast('已导入' + targetLabel(target) + '（' + addedCount + ' / ' + results.length + '）', 'ok');
        setStatus(galStatus, '已导入' + targetLabel(target) + '（' + addedCount + ' / ' + results.length + '）', 'ok');
        invalidateLibraries();
      } else if (changed) {
        var changedNote = changed.message || '已存在，仅补上缺失样图';
        toast(changedNote, 'warn');
        setStatus(galStatus, changedNote, 'warn');
        invalidateLibraries();
      } else if (dup) {
        var note = dup.message || '与现有库完全一致，已跳过录入';
        toast(note, 'warn');
        setStatus(galStatus, note, 'warn');
      } else {
        var first = results[0] || {};
        toast('导入失败：' + (first.error || '没有成功的目标'), 'err');
        setStatus(galStatus, '导入失败：' + (first.error || '未知原因'), 'err');
      }
    } catch (error) {
      toast('导入失败：' + errText(error), 'err');
      setStatus(galStatus, '导入失败：' + errText(error), 'err');
    } finally {
      if (button) button.disabled = false;
    }
  }

  /* ---------------- 存储设置 ---------------- */

  function setSettingsStatus(text, kind) {
    if (!settingsStatus) return;
    settingsStatus.textContent = text == null ? '' : String(text);
    settingsStatus.className = 'status' + (kind ? ' ' + kind : '');
  }

  function fillSettingsForm(data) {
    settingsData = data || {};
    var raw = (data && data.settings) || {};
    var effective = (data && data.effective) || {};
    var defaults = (data && data.defaults) || {};
    for (const [id,key,hint,type] of [
      ['asset-root','asset_root'], ['asset-db','asset_index'], ['asset-mini','preview_dir'],
      ['settings-original-dir','original_image_dir','settings-original-default'],
      ['settings-prompt-dir','prompt_library_dir','settings-prompt-default','prompt-json'],
      ['settings-style-dir','style_library_dir','settings-style-default','style-md']
    ]) {
      byId(id).value = raw[key] || '';
      byId(id).placeholder = effective[key] || '';
      const actual = type && data.compatibility ? data.compatibility[type]?.path || '无可用库' : effective[key];
      byId(hint || id+'-default').textContent = '安装默认：' + (defaults[key] || '—') +
        '\n' + (type ? '默认目标：' : '当前有效：') + (actual || '—') +
        (type && raw.legacy_write === false ? '（兼容导出已关闭）' : '');
    }
    byId('asset-legacy').checked = raw.legacy_write !== false;
    if (settingsVault) settingsVault.value = raw.vault_root || '';
    if (settingsViewerExe) settingsViewerExe.value = raw.viewer_exe || '';
    if (settingsRegisterLegacy) settingsRegisterLegacy.checked = !!raw.register_legacy;
    if (settingsCrossDedupe) settingsCrossDedupe.checked = raw.cross_library_dedupe !== false;
    describeTargets();
  }

  async function loadSettings() {
    try {
      setSettingsStatus('加载设置…', 'busy');
      var data = await api('/api/intake/settings');
      fillSettingsForm(data);
      settingsLoaded = true;
      setSettingsStatus('已加载。修改路径并保存后生效，不迁移已有数据。', 'ok');
    } catch (error) {
      settingsLoaded = false;
      setSettingsStatus('设置加载失败：' + errText(error), 'err');
    }
  }

  function fillDefaultPaths() {
    var defaults = settingsData && settingsData.defaults ? settingsData.defaults : {};
    if (settingsPromptDir && defaults.prompt_library_dir) settingsPromptDir.value = defaults.prompt_library_dir;
    if (settingsStyleDir && defaults.style_library_dir) settingsStyleDir.value = defaults.style_library_dir;
    for (const id of ['asset-root','asset-db','asset-mini','settings-original-dir']) byId(id).value='';
    setSettingsStatus('已填入默认路径；点保存后生效。', 'warn');
  }

  async function saveSettings() {
    if (settingsSaveBtn) settingsSaveBtn.disabled = true;
    try {
      var payload = {
        settings: {
          prompt_library_dir: settingsPromptDir ? settingsPromptDir.value.trim() : '',
          style_library_dir: settingsStyleDir ? settingsStyleDir.value.trim() : '',
          asset_root: byId('asset-root').value.trim(), asset_index: byId('asset-db').value.trim(),
          preview_dir: byId('asset-mini').value.trim(), legacy_write: byId('asset-legacy').checked,
          original_image_dir: settingsOriginalDir ? settingsOriginalDir.value.trim() : '',
          vault_root: settingsVault ? settingsVault.value.trim() : '',
          // viewer_exe / register_legacy 会触达子进程与旧脚本，只能改 settings.json。
          cross_library_dedupe: !!(settingsCrossDedupe && settingsCrossDedupe.checked)
        }
      };
      setSettingsStatus('保存中…', 'busy');
      var data = await api('/api/intake/settings', { method: 'POST', body: payload });
      fillSettingsForm(data);
      settingsLoaded = true;
      invalidateLibraries();
      try {
        applyLibraryData(await api('/api/intake/libraries?full=1'));
      } catch (error) {
        setSettingsStatus('已保存，但目标库列表刷新失败。请刷新页面后再入库。', 'warn');
        return;
      }
      setSettingsStatus('已保存，不迁移已有文件。入库目标见上方，手选库优先。', 'ok');
      toast('存储设置已保存', 'ok');
    } catch (error) {
      setSettingsStatus('保存失败：' + errText(error), 'err');
    } finally {
      if (settingsSaveBtn) settingsSaveBtn.disabled = false;
    }
  }

  /* ---------------- 分区切换 / 初始化 ---------------- */

  let assetPage=0, assetSeq=0;
  function mini(id, scope) {
    const image=el('img'); image.loading='lazy'; image.alt='资源预览';
    image.src=withToken('/api/intake/assets/preview?'+new URLSearchParams({id,scope}));
    image.onerror=()=>image.replaceWith(el('div','asset-empty','预览不可用'));
    return image;
  }
  let detailSeq = 0;
  byId('asset-info').addEventListener('close', () => {
    ++detailSeq;
    clear(byId('asset-body'));
  });

  function assetActions(item, trash, dialog, body) {
    const row = el('div', 'row');
    const id = item.id;
    row.append(copyButton('复制完整 JSON', JSON.stringify(item, null, 2), '资源 JSON'));
    body.append(row);
    if (trash) return;
    if (MODE === 'embedded' && (item.prompt || item.style)) {
      const send = el('button', 'btn primary', '送回创作台');
      send.onclick = () => {
        const ticket = window.parent.beginBridgeEdit?.(document);
        if (!ticket) return;
        window.parent.postMessage({...LOGIC.studioMessage(item), ticket}, location.origin);
        dialog.close();
      };
      row.append(send);
    }
    if (!item.variants.some(v => v.role === 'original')) return;
    const view = el('button', 'btn', '查看原图');
    const photo = el('img', 'asset-original');
    photo.alt = '资源 #' + id + ' 原图';
    photo.hidden = true;
    photo.referrerPolicy = 'no-referrer';
    view.onclick = () => {
      photo.hidden = !photo.hidden;
      view.textContent = photo.hidden ? '查看原图' : '收起原图';
      if (!photo.hidden && !photo.hasAttribute('src')) {
        view.disabled = true;
        view.textContent = '正在读取原图…';
        photo.onload = () => { view.disabled = false; view.textContent = '收起原图'; };
        photo.onerror = () => {
          photo.hidden = true;
          photo.removeAttribute('src');
          view.disabled = false;
          view.textContent = '重试原图';
          if (dialog.open && photo.isConnected) toast('原图不可用，请检查资源和存储位置。', 'err');
        };
        photo.src = withToken('/api/intake/assets/original?' + new URLSearchParams({id,scope:item.scope}));
      }
    };
    row.append(view);
    body.append(photo);
  }

  function tagEditor(item, body, seq) {
    const row = el('div', 'row');
    const input = el('input');
    input.type = 'text';
    input.setAttribute('aria-label', '资源标签，逗号分隔');
    input.placeholder = '标签以逗号分隔，留空清除';
    input.value = item.tags.join(', ');
    const save = el('button', 'btn', '保存标签');
    save.onclick = async () => {
      const tags = input.value.split(/[,，]/).map(s => s.trim()).filter(Boolean);
      try {
        save.disabled = true;
        await api('/api/intake/assets', {method:'POST', body:{action:'tags', id:item.id, scope:item.scope, tags}});
        if (seq !== detailSeq) return;
        loadAssets();
        await showAsset(item.id, false, item.scope);
        if (seq+1 === detailSeq) toast('标签已保存', 'ok');
      } catch (e) {
        if (seq === detailSeq) toast(errText(e), 'err');
      } finally { save.disabled = false; }
    };
    row.append(input, save);
    body.append(row);
  }

  function assetFields(item, body) {
    const data = item.prompt || item.style || {};
    const stack = (data.groups || []).filter(g => g.active !== false).flatMap(g => g.loras || [])
      .filter(l => l.name && l.active !== false)
      .map(l => `<lora:${l.name}:${l.model_weight ?? 1}:${l.clip_weight ?? l.model_weight ?? 1}>`).join(' ');
    for (const [label, text] of [['正向提示词', data.positive], ['负向提示词', data.negative], ['LoRA', stack]]) {
      body.append(dedupeBlock(label, text, label));
    }
    const params = el('div', 'asset-params');
    const settings = LOGIC.studioMessage(item).settings;
    const original = item.variants.find(v => v.role === 'original');
    for (const [label,value] of [['种子 Seed',settings.seed], ['模型',data.model], ['CLIP',data.clip], ['VAE',data.vae],
      ['宽',settings.width], ['高',settings.height], ['步数',settings.steps], ['CFG',settings.cfg],
      ['采样器',settings.sampler_name], ['调度器',settings.scheduler], ['降噪',settings.denoise],
      ['来源',data.source], ['画风名',item.style?.slug], ['集合',item.collections.join(', ')],
      ['标签',item.tags.join(', ')], ['原图 SHA-256',original?.sha256]]) {
      if (value != null && value !== '') params.append(dedupeBlock(label, String(value), label));
    }
    body.append(params, dedupeBlock('采样参数', JSON.stringify(data.sampler || {}, null, 2), '采样参数'));
    const details = el('details');
    details.append(el('summary','','全部已保存信息'), el('pre','', JSON.stringify(item,null,2)));
    body.append(details);
  }

  async function showAsset(id, trash, scope='') {
    const seq = ++detailSeq, dialog = byId('asset-info'), body = byId('asset-body');
    const feedback = byId('asset-feedback');
    byId('asset-title').textContent = '资源 #' + id;
    clear(body);
    setStatus(feedback, '正在读取…', 'busy');
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    try {
      if (!scope) throw new Error('缺少索引标识，请刷新资源列表。');
      const item = LOGIC.exactAsset(await api('/api/intake/assets?id='+id+'&trash='+Number(trash)+'&scope='+encodeURIComponent(scope)));
      if (seq !== detailSeq || !dialog.open) return;
      setStatus(feedback, '');
      if (item.scope !== scope) throw new Error('资源索引已切换，请刷新资源列表。');
      assetActions(item, trash, dialog, body);
      if (!trash && item.scope) notes?.mount(body,assetTools(item));
      if (!item.has_original) {
        body.append(el('p', 'hint', item.preview_ready ? '仅保存微型预览，未保存原图。' : '纯文字资源，无原图。'));
      }
      if (item.preview_ready && !trash) body.append(mini(id,item.scope));
      if (!trash) tagEditor(item, body, seq);
      assetFields(item, body);
      const change = el('button','btn',trash?'恢复资源':'移入回收站');
      body.append(change);
      change.onclick = async () => {
        try {
          change.disabled = true;
          await api('/api/intake/assets',{method:'POST',body:{id,scope:item.scope,action:trash?'restore':'trash'}});
          if (seq === detailSeq) { dialog.close(); loadAssets(); }
        } catch (e) {
          change.disabled = false;
          if (seq === detailSeq) setStatus(feedback, errText(e), 'err');
        }
      };
    } catch (e) { if (seq === detailSeq) setStatus(feedback, errText(e), 'err'); }
  }
  async function loadAssets() {
    const seq=++assetSeq, grid=byId('asset-list'), status=byId('asset-status'), trash=byId('asset-trash').checked;
    const collection=byId('asset-collection');
    const q=new URLSearchParams({q:byId('asset-query').value.trim(),tag:byId('asset-tag').value.trim(),
      collection:collection.value,trash:trash?'1':'0',limit:25,offset:assetPage*24});
    setStatus(status,'读取中…','busy'); clear(grid);
    try {
      const [data,facets]=await Promise.all([api('/api/intake/assets?'+q),api('/api/intake/assets/facets')]);
      if(seq!==assetSeq) return;
      collection.replaceChildren(new Option('全部集合',''));
      for(const key of facets.collections) collection.add(new Option(key,key,false,key===q.get('collection')));
      for(const x of data.items.slice(0,24)) {
        const btn=el('button');btn.type='button';btn.onclick=()=>showAsset(x.id,trash,x.scope);
        const empty = trash ? '回收站' : (x.has_original ? '暂无预览' : '纯文字');
        btn.appendChild(x.preview_ready&&!trash?mini(x.id,x.scope):el('div','asset-empty',empty));
        btn.appendChild(el('small','hint','#'+x.id+(x.has_prompt?' · 提示词':'')+(x.has_style?' · 画风':'')+
          (x.preview_ready&&!x.has_original?' · 仅预览':'')));
        btn.appendChild(el('span','',x.caption||x.slug||'无正文'));
        if (!trash && x.scope) notes?.mount(btn,{...assetTools(x),badge:true});
        grid.appendChild(btn);
      }
      byId('asset-prev').disabled=!assetPage;byId('asset-next').disabled=data.items.length<=24;
      setStatus(status,data.items.length?'第 '+(assetPage+1)+' 页 · 点击查看详情':'暂无匹配资源。','ok');
    } catch(e) { if(seq===assetSeq) setStatus(status,errText(e),'err'); }
  }
  byId('asset-search').onsubmit=e=>{e.preventDefault();assetPage=0;loadAssets();};
  byId('asset-prev').onclick=()=>{assetPage=Math.max(0,assetPage-1);loadAssets();};
  byId('asset-next').onclick=()=>{assetPage++;loadAssets();};
  byId('asset-trash').onchange=()=>{assetPage=0;loadAssets();};
  function selectTab(name) {
    if(name==='assets'){assetPage=0;loadAssets();}
    if (IS_STANDALONE && name === 'gen') name = 'ingest';
    tabButtons.forEach(function (button) {
      var active = button.getAttribute('data-tab') === name;
      button.classList.toggle('active', active);
      button.setAttribute('aria-selected', active ? 'true' : 'false');
      button.setAttribute('tabindex', active ? '0' : '-1');
    });
    panels.forEach(function (panel) {
      panel.classList.toggle('active', panel.id === 'panel-' + name);
    });
    if (name === 'styles') {
      if (styleMode === 'dedupe') {
        if (!dedupeState.loaded) loadDedupe();
      } else if (!stylesLoaded) {
        loadStyles();
      }
    }
    if (name === 'prompts' && !promptsLoaded) loadPrompts();
    if (name === 'settings' && !settingsLoaded) loadSettings();
    if (name === 'gen' && !IS_STANDALONE && !genState.loaded) {
      ensureWorkflows().catch(function () { /* 错误已写进 gen-status */ });
    }
    if (name === 'gal' && !galState.loaded) loadGallery(true);
  }

  function debounce(fn, wait) {
    var timer = 0;
    return function () {
      clearTimeout(timer);
      timer = setTimeout(fn, wait);
    };
  }

  function wire() {
    tabButtons.forEach(function (button, index) {
      button.addEventListener('click', function () {
        selectTab(button.getAttribute('data-tab'));
      });
      button.addEventListener('keydown', function (event) {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        if (button.hidden) return;
        event.preventDefault();
        var step = event.key === 'ArrowRight' ? 1 : -1;
        var next = tabButtons[(index + step + tabButtons.length) % tabButtons.length];
        next.focus();
        selectTab(next.getAttribute('data-tab'));
      });
    });

    var dragDepth = 0;
    dropzone.addEventListener('dragenter', function (event) {
      event.preventDefault();
      dragDepth += 1;
      dropzone.classList.add('over');
    });
    dropzone.addEventListener('dragover', function (event) {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    });
    dropzone.addEventListener('dragleave', function (event) {
      event.preventDefault();
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) dropzone.classList.remove('over');
    });
    dropzone.addEventListener('drop', function (event) {
      event.preventDefault();
      event.stopPropagation();
      dragDepth = 0;
      dropzone.classList.remove('over');
      var transfer = event.dataTransfer;
      if (transfer && transfer.files && transfer.files.length) handleFile(transfer.files[0]);
    });
    dropzone.addEventListener('click', function (event) {
      if (event.target && event.target.closest && event.target.closest('button')) return;
      fileInput.click();
    });
    dropzone.addEventListener('keydown', function (event) {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      fileInput.click();
    });
    pickBtn.addEventListener('click', function (event) {
      event.stopPropagation();
      fileInput.click();
    });
    fileInput.addEventListener('change', function () {
      var file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (file) handleFile(file);
    });

    pathBtn.addEventListener('click', function () {
      var value = pathInput.value.trim();
      if (!value) {
        setStatus(ingestStatus, '请先填图库 / 输出目录内的图片路径。', 'warn');
        pathInput.focus();
        return;
      }
      doScan({ path: value }, baseName(value));
    });
    pathInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        pathBtn.click();
      }
    });

    if (importPromptBtn) importPromptBtn.addEventListener('click', function () { doImport('prompt'); });
    if (importStyleBtn) importStyleBtn.addEventListener('click', function () { doImport('style'); });
    if (importBothBtn) importBothBtn.addEventListener('click', function () { doImport('both'); });

    if (viewerBtn) viewerBtn.addEventListener('click', openViewer);

    styleRefresh.addEventListener('click', function () {
      if (styleMode === 'dedupe') loadDedupe();
      else loadStyles();
    });
    styleSearch.addEventListener('input', debounce(function () {
      if (styleMode === 'dedupe') setStyleMode('normal');
      loadStyles();
    }, 280));
    if (styleDedupeBtn) {
      styleDedupeBtn.addEventListener('click', function () { setStyleMode('dedupe'); });
    }
    if (styleNormalBtn) {
      styleNormalBtn.addEventListener('click', function () { setStyleMode('normal'); });
    }
    promptRefresh.addEventListener('click', loadPrompts);
    if (settingsRefreshBtn) settingsRefreshBtn.addEventListener('click', loadSettings);
    if (settingsDefaultsBtn) settingsDefaultsBtn.addEventListener('click', fillDefaultPaths);
    if (settingsSaveBtn) settingsSaveBtn.addEventListener('click', saveSettings);
    if (settingsCrossDedupe) {
      // 这是行为开关，改完立即落盘，避免用户以为「勾了就等于生效」
      settingsCrossDedupe.addEventListener('change', function () { saveSettings(); });
    }
    if (libraryAdd) libraryAdd.addEventListener('click', addLibraryFromForm);
    for (const [sel, key] of [[targetPromptLib,'intake.target.prompt'], [targetStyleLib,'intake.target.style']]) {
      sel.addEventListener('change', () => {
        sel.dataset.manual = sel.value;
        storeSet(key, sel.value);
        describeTargets();
      });
    }
    byId('follow-defaults').onclick = () => {
      targetPromptLib.dataset.manual = targetStyleLib.dataset.manual = '';
      storeSet('intake.target.prompt', '');
      storeSet('intake.target.style', '');
      applyLibraryData(libraryData);
    };
    promptSearch.addEventListener('input', debounce(loadPrompts, 280));
    if (promptLibSelect) {
      promptLibSelect.addEventListener('change', function () {
        promptLibSelect.dataset.manual = promptLibSelect.value;
        promptsLoaded = false;
        loadPrompts();
      });
    }

    genRefresh.addEventListener('click', function () {
      genState.loaded = false;
      ensureWorkflows().catch(function () { /* 错误已写进 gen-status */ });
    });
    genWorkflow.addEventListener('change', function () {
      loadWorkflowDetail(genWorkflow.value);
    });
    genFromStyle.addEventListener('click', openStylePicker);
    genStyleApply.addEventListener('click', applyPickedStyle);
    if (styleCheckApply) styleCheckApply.addEventListener('click', applyStyleCheckDecisions);
    if (styleCheckSkip) {
      styleCheckSkip.addEventListener('click', function () {
        closeStyleCheck({ action: 'skip' });
      });
    }
    if (styleCheckCancel) {
      styleCheckCancel.addEventListener('click', function () {
        closeStyleCheck({ action: 'cancel' });
      });
    }
    if (styleCheckModal) {
      styleCheckModal.addEventListener('click', function (event) {
        if (event.target === styleCheckModal) closeStyleCheck({ action: 'cancel' });
      });
      styleCheckModal.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') {
          event.preventDefault();
          closeStyleCheck({ action: 'cancel' });
        }
      });
    }
    genReset.addEventListener('click', function () {
      renderGenForm(genState.detail);
      setStatus(genStatus, '已还原为工作流默认值。', 'ok');
    });
    genRun.addEventListener('click', runGen);
    if (IS_STANDALONE) {
      genFromStyle.disabled = true;
      genRun.disabled = true;
      genReset.disabled = true;
    }

    galRefresh.addEventListener('click', function () { loadGallery(true); });
    galMore.addEventListener('click', function () { loadGallery(false); });

    editSave.addEventListener('click', saveEdit);
    editCancel.addEventListener('click', closeEdit);
    editModal.addEventListener('click', function (event) {
      if (event.target === editModal) closeEdit();
    });
    editModal.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeEdit();
      } else if (event.key === 'Enter' && event.target && event.target.tagName === 'INPUT') {
        event.preventDefault();
        saveEdit();
      }
    });

    authCopy.addEventListener('click', function () {
      copyText(tokenizedUrl(), '带 token 的地址');
    });
    authClose.addEventListener('click', function () {
      authBanner.hidden = true;
    });
  }

  async function bootstrap() {
    if (!LOGIC) {
      connDot.className = 'dot off';
      libMeta.textContent = 'logic.js 未加载';
      setStatus(ingestStatus, '前端逻辑模块 /plugin/intake/logic.js 未加载，页面功能不可用。', 'err');
      return;
    }
    try {
      var data;
      try {
        data = await api('/api/intake/libraries?full=1');
      } catch (error) {
        // 只读账号拿不到带路径的完整库清单：退回精简版，库管理区显示只读提示
        if (error.status === 403) data = await api('/api/intake/libraries');
        else throw error;
      }
      applyLibraryData(data);
      connDot.className = 'dot on';
    } catch (error) {
      connDot.className = 'dot off';
      if (error.status === 401 || error.code === 'unauthorized') {
        libMeta.textContent = '未授权（需要 token）';
      } else {
        libMeta.textContent = '连接失败';
        toast('库列表加载失败：' + errText(error), 'err');
      }
    }
  }

  /* ---------------- 多库：列表 / 选择 / 管理 ---------------- */

  function storeGet(key) {
    try { return localStorage.getItem(key) || ''; } catch (error) { return ''; }
  }

  function storeSet(key, value) {
    try { localStorage.setItem(key, String(value || '')); } catch (error) { /* 隐私模式忽略 */ }
  }

  function describeTargets() {
    const states = [], paths = [];
    for (const [label, sel] of [['提示词',targetPromptLib], ['画风',targetStyleLib]]) {
      const lib = libraryData.libraries.find(x => x.id === sel.value && x.enabled !== false);
      const mode = lib ? (sel.dataset.manual ? '手选' : '跟随默认') : '无可用库';
      states.push(label + '：' + mode);
      if (lib) paths.push(`${label}（${mode}）：${lib.name} [${lib.id}]` + (lib.path ? ' · ' + lib.path : ''));
    }
    byId('target-mode').textContent = states.join(' / ');
    byId('follow-defaults').disabled = !targetPromptLib.dataset.manual && !targetStyleLib.dataset.manual;
    byId('settings-selection').textContent = '入库页当前选择（手选优先）\n' + paths.join('\n');
  }

  function libsOfType(type, enabledOnly) {
    return (libraryData.libraries || []).filter(function (lib) {
      return lib && lib.type === type && (!enabledOnly || lib.enabled !== false);
    });
  }

  function fillLibSelect(sel, libs, type, fallback, storageKey) {
    if (!sel) return;
    const saved = sel.dataset.manual ?? (storageKey ? storeGet(storageKey) : '');
    const choice = LOGIC.libraryChoice(libs, saved);
    sel.dataset.manual = saved === choice ? saved : '';
    if (storageKey && saved && !sel.dataset.manual) storeSet(storageKey, '');
    clear(sel);
    if (!libs.length) {
      var empty = document.createElement('option');
      empty.value = fallback || '';
      empty.textContent = type === 'prompt-json'
        ? '（没有可用的提示词库）'
        : (type === 'style-md' ? '（没有可用的画风库）' : '（没有可用库）');
      sel.appendChild(empty);
      return;
    }
    libs.forEach(function (lib) {
      var option = document.createElement('option');
      option.value = String(lib.id || '');
      option.textContent = String(lib.name || lib.id || '未命名') + (lib.default ? '（默认）' : '');
      sel.appendChild(option);
    });
    sel.value = choice;
  }

  function renderLibMeta(libs) {
    var suffix = IS_STANDALONE ? ' · 独立模式' : '';
    if (libraryData.hint === 'vault_not_found') {
      libMeta.textContent = '未找到 vault（vault_not_found）' + suffix;
    } else if (!libs.length) {
      libMeta.textContent = '库：未配置' + suffix;
    } else {
      var names = libs.map(function (lib) {
        var name = String(lib.name || lib.id || '未命名');
        var type = lib.type === 'prompt-json' ? '提示词' : (lib.type === 'style-md' ? '画风' : String(lib.type || ''));
        return name + (type ? '（' + type + '）' : '') + (lib.enabled === false ? '[停用]' : '');
      });
      libMeta.textContent = '库：' + names.join(' · ') + suffix;
    }
    libMeta.title = libMeta.textContent;
  }

  function applyLibraryData(data) {
    var next = data && typeof data === 'object' ? data : {};
    libraryData = {
      libraries: Array.isArray(next.libraries) ? next.libraries : [],
      defaults: next.defaults && typeof next.defaults === 'object' ? next.defaults : {},
      hint: next.hint || ''
    };
    var libs = libraryData.libraries;
    promptLibs = libs.filter(function (lib) {
      return lib && lib.type === 'prompt-json' && lib.enabled !== false;
    });
    fillLibSelect(targetPromptLib, promptLibs, 'prompt-json', 'prompt', 'intake.target.prompt');
    fillLibSelect(targetStyleLib, libsOfType('style-md', true), 'style-md', 'style', 'intake.target.style');
    fillLibSelect(promptLibSelect, promptLibs, 'prompt-json', '', '');
    renderLibraryManager();
    renderLibMeta(libs);
    describeTargets();
  }

  function setLibraryStatus(text, kind) {
    if (!libraryStatus) return;
    libraryStatus.textContent = text == null ? '' : String(text);
    libraryStatus.className = 'status' + (kind ? ' ' + kind : '');
  }

  function libraryRow(lib) {
    var row = el('div', 'library-row');
    row.dataset.id = String(lib.id || '');
    var head = el('div', 'library-row-head');
    var enabledLabel = el('label', 'lib-enabled');
    var enabled = document.createElement('input');
    enabled.type = 'checkbox';
    enabled.checked = lib.enabled !== false;
    enabled.setAttribute('aria-label', '启用库');
    enabledLabel.appendChild(enabled);
    enabledLabel.appendChild(document.createTextNode('启用'));
    head.appendChild(enabledLabel);

    var nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.className = 'lib-name';
    nameInput.value = String(lib.name || lib.id || '');
    nameInput.setAttribute('aria-label', '库名称');
    head.appendChild(nameInput);

    var typeBadge = el('span', 'library-badge', String(lib.type_name || (lib.type === 'prompt-json' ? '提示词库' : '画风库')));
    head.appendChild(typeBadge);
    if (lib.default) head.appendChild(el('span', 'library-badge on', '默认'));
    if (lib.external) head.appendChild(el('span', 'library-badge', '外部路径'));
    if (lib.settings_override) head.appendChild(el('span', 'library-badge', '来自设置'));
    row.appendChild(head);

    var pathInput = document.createElement('input');
    pathInput.type = 'text';
    pathInput.className = 'lib-path';
    pathInput.value = String(lib.path || '');
    pathInput.placeholder = '库路径';
    pathInput.setAttribute('aria-label', '库路径');
    row.appendChild(pathInput);

    var actions = el('div', 'library-row-actions');
    var save = el('button', 'btn', '保存');
    save.type = 'button';
    save.addEventListener('click', function () {
      libraryAction({
        action: 'update',
        id: lib.id,
        name: nameInput.value.trim(),
        path: pathInput.value.trim(),
        enabled: !!enabled.checked
      }).catch(function (error) {
        setLibraryStatus('保存失败：' + errText(error), 'err');
      });
    });
    actions.appendChild(save);
    var makeDefault = el('button', 'btn', '设为默认');
    makeDefault.type = 'button';
    makeDefault.disabled = lib.enabled === false || !!lib.default;
    makeDefault.addEventListener('click', function () {
      libraryAction({ action: 'set_default', id: lib.id }).catch(function (error) {
        setLibraryStatus('设置默认失败：' + errText(error), 'err');
      });
    });
    actions.appendChild(makeDefault);
    var remove = el('button', 'btn', '删除');
    remove.type = 'button';
    remove.addEventListener('click', function () {
      if (!window.confirm('只移除「' + (lib.name || lib.id) + '」的登记，不删除磁盘文件。确定？')) return;
      libraryAction({ action: 'remove', id: lib.id }).catch(function (error) {
        setLibraryStatus('删除失败：' + errText(error), 'err');
      });
    });
    actions.appendChild(remove);
    row.appendChild(actions);
    return row;
  }

  function renderLibraryManager() {
    if (!libraryList) return;
    clear(libraryList);
    var libs = libraryData.libraries || [];
    if (libraryCount) libraryCount.textContent = libs.length + ' 个库';
    if (!libs.length) {
      libraryList.appendChild(el('div', 'library-empty',
        libraryData.hint === 'vault_not_found'
          ? 'vault 不存在：先配置 vault，或直接添加绝对路径的库。'
          : '还没有库：展开「＋ 添加库」新建一个。'));
      return;
    }
    var writable = libs.some(function (lib) { return lib && lib.path !== undefined; });
    if (libraryAdd) libraryAdd.disabled = !writable;
    if (!writable) {
      libraryList.appendChild(el('div', 'library-empty', '当前账号只读：可浏览库清单，不能改路径/增删库。'));
      libs.forEach(function (lib) {
        var row = el('div', 'library-row');
        row.appendChild(el('div', 'library-row-head', String(lib.name || lib.id || '未命名')));
        libraryList.appendChild(row);
      });
      return;
    }
    libs.forEach(function (lib) { libraryList.appendChild(libraryRow(lib)); });
  }

  async function libraryAction(body) {
    setLibraryStatus('处理中…', 'busy');
    try {
      var data = await api('/api/intake/libraries', { method: 'POST', body: body });
      applyLibraryData(data);
      invalidateLibraries();
      stylesLoaded = false;
      promptsLoaded = false;
      await loadSettings();
      setLibraryStatus('已更新；列表已刷新。', 'ok');
      toast('库设置已更新', 'ok');
      return data;
    } catch (error) {
      setLibraryStatus('操作失败：' + errText(error), 'err');
      throw error;
    }
  }

  async function addLibraryFromForm() {
    var name = libraryName ? libraryName.value.trim() : '';
    var path = libraryPath ? libraryPath.value.trim() : '';
    var type = libraryType ? libraryType.value : 'prompt-json';
    if (!name) { setLibraryStatus('先给库起个名字。', 'warn'); return; }
    if (!path) { setLibraryStatus('填库文件夹（或 prompts.json）路径。', 'warn'); return; }
    try {
      await libraryAction({ action: 'add', name: name, type: type, path: path });
      if (libraryName) libraryName.value = '';
      if (libraryPath) libraryPath.value = '';
    } catch (error) { /* 状态已写 */ }
  }

  function boot() {
    if (IS_STANDALONE) {
      var genTab = byId('tab-gen');
      if (genTab) genTab.hidden = true;
      setStatus(genStatus, '独立模式不支持生图（没有框架 / ComfyUI）。', 'warn');
      if (galSource) galSource.textContent = '图库来源：vault + uploads（独立模式）';
    }
    wire();
    // 首屏是普通列表：同步按钮的 ghost / aria-pressed，别让「去重」看起来是选中态。
    setStyleMode('normal');
    selectTab('ingest');
    if (notes) {
      for (const [id,type] of [['asset-list','asset'],['style-list','intake-style'],['prompt-list','prompt'],['gal-status','gallery']]) {
        const slot=document.createElement('span'); byId(id).before(slot); notes.indexLink(slot,type);
      }
    }
    bootstrap().then(jumpToNote);
    loadViewerStatus();
  }

  boot();
})();
