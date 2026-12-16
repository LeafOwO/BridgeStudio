/* extractor 前端 · 操作、设置与历史 */
'use strict';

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
    var duplicate = !!(data && data.added === false);
    // 重复保存只定位已有条目：不能拿新建状态的 favorite=false 覆盖原收藏/标注。
    if (!duplicate) entry.favorite = false;
    S.textCache[entry.id] = text;
    S.entries = C.upsertEntry(S.entries, entry, 'top');
    if (!data || data.added !== false) {
      S.total = data && typeof data.count === 'number' ? data.count : S.total + 1;
    }
    $('#composeText').value = '';
    setText($('#composeCount'), '0 字');
    setText($('#composeMsg'), (duplicate ? '已存在，已定位到 ' : '已保存 ') + entry.id);
    if (S.scope === 'favorites') {
      // 收藏视图以服务端过滤结果为准：未收藏的新条目不应残留，重复条目按原收藏状态显示。
      await loadEntries(true, entriesQuery());
      if (S.entries.some(function (e) { return String(e.id) === String(entry.id); })) await selectEntry(entry.id);
    } else {
      renderEntries();
      selectEntry(entry.id);
    }
    if (S.libraries.length) {
      var lib = S.libraries.filter(function (l) { return l.id === S.libId; })[0];
      if (lib && (!data || data.added !== false)) lib.count = (Number(lib.count) || 0) + 1;
      renderLibraries();
    }
    toast((duplicate ? '已存在，已定位到 ' : '已保存 ') + entry.id);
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
    if (S.scope === 'favorites' && !entry.favorite) await loadEntries(true, entriesQuery());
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
    if (e && (e.status === 401 || e.unauthorized)) return;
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
  var invalid = '';
  document.querySelectorAll('#settingsRows [data-setting-key]').forEach(function (input) {
    var key = input.dataset.settingKey;
    if (input.type === 'checkbox') patch[key] = input.checked;
    else if (input.type === 'number') {
      var raw = String(input.value == null ? '' : input.value).trim();
      if (raw === '') { patch[key] = null; return; }
      var n = Number(raw);
      if (!isFinite(n)) { invalid = key; return; }
      patch[key] = n;
    } else {
      // 空字符串也是有效值（用于清空 scan_dirs / default_workflow / default_aspect 等）。
      patch[key] = String(input.value == null ? '' : input.value);
    }
  });
  if (invalid) { setText($('#settingsMsg'), '保存失败：' + invalid + ' 必须是数字'); toast('设置保存失败：数值不合法'); return; }
  if (!Object.keys(patch).length) { toast('没有改动'); return; }
  setText($('#settingsMsg'), '保存中…');
  try {
    var saved = await request('settings', { method: 'POST', body: patch });
    S.settings = (saved && typeof saved === 'object') ? saved : Object.assign({}, S.settings || {}, patch);
    setText($('#settingsMsg'), '已保存');
    toast('设置已保存');
    renderSettings();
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
