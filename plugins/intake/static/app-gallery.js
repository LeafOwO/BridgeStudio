/* intake 前端 · 图库与存储设置 */
'use strict';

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
  var scanSeq = (galState.scanSeq || 0) + 1;
  galState.scanSeq = scanSeq;
  try {
    meta = await api('/api/intake/scan', { method: 'POST', body: { path: path } });
  } catch (error) {
    if (scanSeq !== galState.scanSeq) return;
    if (tile) tile.classList.remove('busy');
    clear(galDetailBody);
    galDetailBody.appendChild(el('div', 'notice', '解析失败：' + errText(error)));
    setStatus(galStatus, '解析失败：' + errText(error), 'err');
    return;
  }
  if (scanSeq !== galState.scanSeq) {
    if (tile) tile.classList.remove('busy');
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
