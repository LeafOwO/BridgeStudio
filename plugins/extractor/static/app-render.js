/* extractor 前端 · 列表与预览渲染 */
'use strict';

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

var notes = window.BridgeAnnotations;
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
  var picker = document.getElementById('tagPickerBox');
  if (picker && (picker.open || picker.hasAttribute('open'))) return true;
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
