/* intake 前端 · 查看器、生图与画风资源检查 */
'use strict';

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
  var win = (window.BridgeSDK && window.BridgeSDK.safeOpen)
    ? window.BridgeSDK.safeOpen(target)
    : window.open(target, '_blank', 'noopener,noreferrer');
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
  if (item.type === 'temp' || item.preview === true) return '';
  var url = item.url ? String(item.url) : '';
  if (url) {
    try {
      var parsed = new URL(url, location.origin);
      if (parsed.origin === location.origin) {
        if (parsed.pathname === '/api/image') {
          var value = parsed.searchParams.get('path');
          if (value) return value;
        }
        return '';
      }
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
  var rawUrl = item && item.url ? String(item.url) : '';
  var url = rel ? '/api/image?path=' + encodeURIComponent(rel)
    : (rawUrl && typeof safePreviewUrl === 'function' ? safePreviewUrl(rawUrl) : rawUrl);
  var noLocalHint = '临时预览或远端输出没有本地路径，无法导入/下载';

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
  if (!rel) { styleBtn.disabled = true; styleBtn.title = noLocalHint; }
  styleBtn.addEventListener('click', function () { importPath(rel, ['style'], styleBtn); });
  actions.appendChild(styleBtn);

  var promptBtn = el('button', 'btn', '导入提示词库');
  promptBtn.type = 'button';
  if (!rel) { promptBtn.disabled = true; promptBtn.title = noLocalHint; }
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
  if (!rel) { downloadBtn.disabled = true; downloadBtn.title = noLocalHint; }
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
  if (window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost()) {
    finishGen('登录已过期，请重新登录。', 'err');
    return;
  }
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
    if (error && (error.status === 401 || error.code === 'unauthorized')) {
      finishGen('登录已过期，请重新登录。', 'err');
      return;
    }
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
  var decisions = { loras: Object.create(null), model: '' };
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
  var choices = (decisions && decisions.loras) || Object.create(null);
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
