/* intake 前端 · 入库：选择 / 拖拽 / 解析 / 提交 */
'use strict';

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

var scanVersion = 0, localPreview = '';
window.addEventListener('pagehide', function () { if (localPreview) { try { URL.revokeObjectURL(localPreview); } catch (e) {} localPreview = ''; } });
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
