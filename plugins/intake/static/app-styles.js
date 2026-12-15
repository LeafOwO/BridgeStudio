/* intake 前端 · 画风、去重、编辑与提示词 */
'use strict';

/* ---------------- 画风 ---------------- */

var notes = IS_STANDALONE ? null : window.BridgeAnnotations;
var words = item => [item?.positive,item?.negative].filter(Boolean).join(String.fromCharCode(10));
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

  if (!IS_STANDALONE) {
    var recipeBtn = el('button', 'btn', '生成配方');
    recipeBtn.type = 'button';
    recipeBtn.title = '把这条画风档案存为当前默认工作流的工作流配方（参数快照）';
    recipeBtn.addEventListener('click', function () { styleToRecipe(item, recipeBtn); });
    actions.appendChild(recipeBtn);
  }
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

async function styleToRecipe(item, button) {
  if (!item) return;
  button.disabled = true;
  try {
    var loras = (item.all_loras || []).map(function (row) {
      return {
        name: row && row.name,
        model_weight: row && row.model_weight,
        clip_weight: row && row.clip_weight,
        active: !(row && row.active === false)
      };
    });
    var data = await api('/api/style/from_archive', {
      method: 'POST',
      body: {
        title: item.title || item.file || '画风档案',
        file: item.file || '',
        positive: item.positive || '',
        negative: item.negative || '',
        sampler: item.sampler || {},
        loras: loras
      }
    });
    var params = data && Array.isArray(data.params) && data.params.length ? ' · 参数 ' + data.params.join('/') : '';
    toast('已生成工作流配方「' + (data && data.name || '') + '」→ ' + (data && data.workflow || '') +
      '（LoRA ' + (data && data.lora_count || 0) + '）' + params, 'ok');
  } catch (error) {
    toast('生成配方失败：' + errText(error), 'err');
  } finally {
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
      var target = withToken(imageUrl);
      if (window.BridgeSDK && window.BridgeSDK.safeOpen) window.BridgeSDK.safeOpen(target);
      else window.open(target, '_blank', 'noopener,noreferrer');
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
