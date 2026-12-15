/* extractor 前端 · 导入 / 导出 / 迁移与弹窗 */
'use strict';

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
