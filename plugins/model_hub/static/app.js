(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const base = '/api/model_hub/';
  const CATEGORIES = [
    'checkpoints', 'diffusion_models', 'text_encoders', 'loras', 'vae', 'controlnet',
    'upscale_models', 'embeddings', 'clip_vision', 'style_models', 'audio_encoders',
    'ipadapter', 'other',
  ];
  const CIVITAI_TYPES = [
    'Checkpoint', 'TextualInversion', 'Hypernetwork', 'AestheticGradient', 'LORA',
    'LoCon', 'DoRA', 'Controlnet', 'Poses', 'Upscaler', 'MotionModule', 'VAE', 'Other',
  ];
  const STATUS_LABELS = {
    queued: '排队中', running: '下载中', paused: '已暂停',
    done: '已完成', failed: '失败', cancelled: '已取消',
  };
  const TASK_LABELS = {
    queued: '排队中', running: '执行中', done: '已完成',
    failed: '失败', cancelled: '已取消',
  };

  const state = {
    allItems: [],
    roots: [],
    settings: {},
    selected: new Set(),
    shown: 300,
    duplicateIds: new Set(),
    duplicateGroups: [],
    civitaiItems: [],
    civitaiCursor: null,
    civitaiQuery: '',
    hfItems: [],
    hfRepo: null,
    hfRevision: 'main',
    downloads: [],
    tasks: [],
    processedTasks: new Set(),
    timer: null,
    polling: false,
  };

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }

  function badge(text, tone) {
    return el('span', text, 'badge' + (tone ? ' ' + tone : ''));
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function setNotice(message, tone) {
    const node = $('notice');
    if (!message) {
      node.hidden = true;
      node.textContent = '';
      node.dataset.tone = '';
      return;
    }
    node.hidden = false;
    node.textContent = String(message);
    node.dataset.tone = tone || '';
  }

  function fmtBytes(value) {
    let n = Number(value);
    if (!Number.isFinite(n) || n < 0) n = 0;
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) {
      n /= 1024;
      i += 1;
    }
    return (i === 0 ? String(Math.round(n)) : n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)) + ' ' + units[i];
  }

  function formatSizeKB(value) {
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return '大小未知';
    return fmtBytes(n * 1024);
  }

  function fmtDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return m > 0 ? m + ' 分 ' + s + ' 秒' : s + ' 秒';
  }

  function statusTone(status) {
    if (status === 'done') return 'ok';
    if (status === 'failed') return 'danger';
    if (status === 'running' || status === 'queued') return 'info';
    return 'warn';
  }

  async function api(path, body) {
    const opts = {
      credentials: 'same-origin',
      mode: 'same-origin',
      cache: 'no-store',
      redirect: 'error',
      referrerPolicy: 'no-referrer',
      signal: AbortSignal.timeout(60000),
    };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(body);
    }
    const url = path.startsWith('/api/') ? path : base + path;
    let response;
    let envelope;
    try {
      response = await fetch(url, opts);
      envelope = await response.json();
    } catch (err) {
      throw new Error('本机请求中断、超时或响应异常');
    }
    if (!response.ok || !envelope || envelope.ok !== true) {
      const error = envelope && envelope.error ? envelope.error : {};
      const message = typeof error.message === 'string' && error.message
        ? error.message : ('请求失败（HTTP ' + response.status + '）');
      const e = new Error(message);
      e.code = typeof error.code === 'string' ? error.code : '';
      throw e;
    }
    return envelope.data;
  }

  async function copyText(text, okMessage) {
    if (!text) {
      setNotice('没有可复制的内容。', 'warn');
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        setNotice(okMessage || '已复制。', 'ok');
        return;
      }
    } catch (err) { /* fallback below */ }
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.focus();
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
    area.remove();
    setNotice(ok ? (okMessage || '已复制。') : '复制失败，请手动选择文本复制。', ok ? 'ok' : 'warn');
  }

  function populateSelect(select, values, allLabel) {
    clear(select);
    if (allLabel !== undefined) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = allLabel;
      select.appendChild(opt);
    }
    for (const value of values) {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = value;
      select.appendChild(opt);
    }
  }

  function setSelectIfPresent(select, value) {
    if (!value) return;
    for (const opt of select.options) {
      if (opt.value === value) {
        select.value = value;
        return;
      }
    }
  }

  // ---- 本地模型 ----

  function renderRoots() {
    const box = $('rootsBox');
    clear(box);
    if (!state.roots.length) {
      box.appendChild(el('p', '尚未配置 comfy_dir 或共享模型目录。', 'muted'));
      return;
    }
    for (const root of state.roots) {
      const chip = el('div', null, 'rootChip');
      const head = el('div', null, 'inlineRow');
      head.appendChild(el('span', root.label || root.id || '模型根', 'cardTitle'));
      if (root.writable) head.appendChild(badge('可写', 'ok'));
      if (root.shared) head.appendChild(badge('只读共享', 'warn'));
      if (!root.writable && !root.shared) head.appendChild(badge('只读', 'warn'));
      if (!root.exists) head.appendChild(badge('不存在', 'danger'));
      chip.appendChild(head);
      chip.appendChild(el('div', root.root || '', 'rootPath'));
      box.appendChild(chip);
    }
  }

  function updateSelectionUI() {
    const count = state.selected.size;
    $('selectedCount').textContent = '已选 ' + count + ' 项';
    const total = state.allItems.length;
    const all = total > 0 && state.allItems.every((item) => state.selected.has(item.id));
    $('selectAll').checked = all;
    $('selectAll').indeterminate = count > 0 && !all;
  }

  function renderModelTable() {
    const tbody = $('modelRows');
    clear(tbody);
    const items = state.allItems;
    const slice = items.slice(0, state.shown);
    for (const item of slice) {
      const tr = document.createElement('tr');
      if (state.selected.has(item.id)) tr.classList.add('selected');

      const tdCheck = document.createElement('td');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = state.selected.has(item.id);
      box.setAttribute('aria-label', '选择 ' + item.name);
      box.addEventListener('change', () => {
        if (box.checked) state.selected.add(item.id);
        else state.selected.delete(item.id);
        tr.classList.toggle('selected', box.checked);
        updateSelectionUI();
      });
      tdCheck.appendChild(box);
      tr.appendChild(tdCheck);

      const tdName = el('td', null, 'cellName');
      const name = el('div', item.name, 'cardTitle');
      name.title = item.rel || item.name || '';
      tdName.appendChild(name);
      tdName.appendChild(el('div', item.rel || '', 'cardSub'));
      tr.appendChild(tdName);

      const tdCat = document.createElement('td');
      tdCat.textContent = item.category + (item.category === 'other' && item.raw_dir ? ' (' + item.raw_dir + ')' : '');
      tr.appendChild(tdCat);

      const tdSize = document.createElement('td');
      tdSize.textContent = fmtBytes(item.size);
      tr.appendChild(tdSize);

      const tdSrc = document.createElement('td');
      tdSrc.textContent = item.shared ? '共享只读' : (item.writable ? '本地可写' : '本地只读');
      tr.appendChild(tdSrc);

      const tdMarks = document.createElement('td');
      const marks = el('div', null, 'badgeRow');
      if (item.shared) marks.appendChild(badge('共享', 'warn'));
      else if (item.writable) marks.appendChild(badge('可写', 'ok'));
      else marks.appendChild(badge('只读', 'warn'));
      if (item.duplicate_of || state.duplicateIds.has(item.id)) marks.appendChild(badge('重复', 'info'));
      if (item.metadata && item.metadata.base_model) marks.appendChild(badge('元数据', 'ok'));
      tdMarks.appendChild(marks);
      tr.appendChild(tdMarks);

      const tdMeta = el('td', null, 'cellMeta');
      const meta = item.metadata || {};
      if (meta.base_model) tdMeta.appendChild(el('div', '基础模型：' + meta.base_model, 'metaLine'));
      const triggers = Array.isArray(meta.trigger_words) ? meta.trigger_words : [];
      if (triggers.length) {
        const line = el('div', null, 'inlineRow');
        line.appendChild(el('span', '触发词：' + triggers.slice(0, 3).join(', ') + (triggers.length > 3 ? ' …' : ''), 'metaLine'));
        const copyBtn = el('button', '复制');
        copyBtn.type = 'button';
        copyBtn.addEventListener('click', () => copyText(triggers.join(', '), '已复制触发词。'));
        line.appendChild(copyBtn);
        tdMeta.appendChild(line);
      }
      if (!meta.base_model && !triggers.length) tdMeta.textContent = '—';
      tr.appendChild(tdMeta);

      const tdAct = document.createElement('td');
      const actWrap = el('div', null, 'inlineRow');
      const matchBtn = el('button', '匹配 Civitai');
      matchBtn.type = 'button';
      matchBtn.addEventListener('click', () => matchByLocalId(item.id));
      actWrap.appendChild(matchBtn);
      tdAct.appendChild(actWrap);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    }
    if (!slice.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 8;
      td.className = 'muted';
      td.textContent = '没有匹配的模型。';
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
    $('loadMoreModels').hidden = items.length <= state.shown;
  }

  async function loadRoots() {
    try {
      const data = await api('roots');
      state.roots = Array.isArray(data.roots) ? data.roots : [];
      state.settings = data.settings && typeof data.settings === 'object' ? data.settings : {};
      if (typeof state.settings.default_category === 'string') {
        setSelectIfPresent($('dlCategory'), state.settings.default_category);
      }
      const mirror = state.settings.hf_mirror !== false;
      $('hfMirror').checked = mirror;
      $('dlMirror').checked = mirror;
      if (state.settings.auto_union_roots === false) $('showShared').checked = false;
      renderRoots();
    } catch (err) {
      $('rootsBox').textContent = '';
      $('rootsBox').appendChild(el('p', '无法读取模型根目录：' + err.message, 'muted'));
    }
  }

  async function loadModels(opts) {
    const options = opts || {};
    const quiet = options.quiet === true;
    $('libraryNote').textContent = '正在扫描本地模型…';
    try {
      const params = new URLSearchParams();
      const category = $('categoryFilter').value;
      if (category) params.set('category', category);
      const query = $('modelQuery').value.trim();
      if (query) params.set('q', query);
      params.set('shared', $('showShared').checked ? '1' : '0');
      if (options.refresh) params.set('refresh', '1');
      const data = await api('models?' + params.toString());
      state.allItems = Array.isArray(data.items) ? data.items : [];
      if (Array.isArray(data.roots) && data.roots.length) state.roots = data.roots;
      state.shown = 300;
      const ids = new Set(state.allItems.map((item) => item.id));
      state.selected = new Set(Array.from(state.selected).filter((id) => ids.has(id)));
      state.duplicateIds = new Set();
      for (const item of state.allItems) {
        if (item.duplicate_of) {
          state.duplicateIds.add(item.id);
          state.duplicateIds.add(item.duplicate_of);
        }
      }
      renderRoots();
      renderModelTable();
      updateSelectionUI();
      const errors = Array.isArray(data.errors) ? data.errors : [];
      const summary = '共 ' + data.total + ' 个模型';
      $('modelSummary').textContent = summary;
      if (errors.length) {
        $('libraryNote').textContent = summary + ' · 扫描提示：' + errors.slice(0, 3).map((e) => e.message || e.code).join('；');
        if (!quiet) setNotice('扫描完成，但有提示：' + (errors[0].message || errors[0].code), 'warn');
      } else {
        $('libraryNote').textContent = summary;
      }
    } catch (err) {
      $('libraryNote').textContent = '';
      setNotice(err.message, 'error');
    }
  }

  function selectedItemsPayload() {
    const items = [];
    for (const item of state.allItems) {
      if (state.selected.has(item.id)) items.push({ id: item.id, root_id: item.root_id, rel: item.rel });
    }
    return items;
  }

  async function moveSelected() {
    if (!$('moveConfirm').checked) {
      setNotice('请先勾选“确认移动”。', 'warn');
      return;
    }
    const target = $('targetSubdir').value.trim();
    if (!target) {
      setNotice('请填写目标子目录，例如 loras/sdxl。', 'warn');
      return;
    }
    const items = selectedItemsPayload();
    if (!items.length) {
      setNotice('请先选择要移动的模型。', 'warn');
      return;
    }
    try {
      const result = await api('organize', { items, target_subdir: target, confirm: true });
      $('moveConfirm').checked = false;
      const moved = (result.moved || []).length;
      const failed = (result.failed || []).length;
      setNotice('移动完成：成功 ' + moved + '，失败 ' + failed + '。', failed ? 'warn' : 'ok');
      if (failed) {
        $('libraryNote').textContent = (result.failed || []).slice(0, 5)
          .map((row) => (row.name || row.rel || row.id || '模型') + '：' + (row.error || row.code || '失败')).join('；');
      }
      state.selected.clear();
      await loadModels({ quiet: true });
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  async function trashSelected() {
    if (!$('trashConfirm').checked) {
      setNotice('请先勾选“确认移入回收站”。', 'warn');
      return;
    }
    const items = selectedItemsPayload();
    if (!items.length) {
      setNotice('请先选择要移入回收站的模型。', 'warn');
      return;
    }
    try {
      const result = await api('trash', { items, confirm: true });
      $('trashConfirm').checked = false;
      const trashed = (result.trashed || []).length;
      const failed = (result.failed || []).length;
      setNotice('已移入回收站：成功 ' + trashed + '，失败 ' + failed + '。', failed ? 'warn' : 'ok');
      if (failed) {
        $('libraryNote').textContent = (result.failed || []).slice(0, 5)
          .map((row) => (row.name || row.rel || row.id || '模型') + '：' + (row.error || row.code || '失败')).join('；');
      }
      state.selected.clear();
      await loadModels({ quiet: true });
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  async function startHash(ids) {
    try {
      const body = ids ? { ids } : {};
      const task = await api('hash', body);
      setNotice('已创建哈希任务：' + (task.id || ''), 'ok');
      await pollTasks();
      renderTasks();
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  function hashSelected() {
    const items = selectedItemsPayload();
    if (!items.length) {
      setNotice('请先选择模型，或使用“计算全部哈希”。', 'warn');
      return;
    }
    startHash(items.map((item) => item.id));
  }

  function hashAll() {
    startHash(null);
  }

  async function findDuplicates() {
    try {
      const task = await api('duplicates', {});
      setNotice('已创建查重任务：' + (task.id || ''), 'ok');
      await pollTasks();
      renderTasks();
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  function renderDuplicates() {
    const box = $('duplicatesBox');
    clear(box);
    if (!state.duplicateGroups.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const wasted = state.duplicateGroups.reduce((sum, group) => sum + (Number(group.size) || 0) * Math.max(0, (group.ids || []).length - 1), 0);
    box.appendChild(el('h3', '重复文件：' + state.duplicateGroups.length + ' 组，可释放 ' + fmtBytes(wasted)));
    for (const group of state.duplicateGroups) {
      const card = el('div', null, 'card');
      card.appendChild(el('div', 'SHA-256: ' + (group.sha256 || '') + ' · ' + fmtBytes(group.size), 'mono'));
      const list = el('div', null, 'list');
      const names = Array.isArray(group.names) ? group.names : [];
      const paths = Array.isArray(group.paths) ? group.paths : [];
      for (let i = 0; i < names.length; i += 1) {
        list.appendChild(el('div', (names[i] || '(未知)') + (paths[i] ? ' · ' + paths[i] : ''), 'cardSub'));
      }
      card.appendChild(list);
      box.appendChild(card);
    }
  }

  function applyDuplicates(result) {
    const groups = Array.isArray(result.groups) ? result.groups
      : (Array.isArray(result.duplicates) ? result.duplicates : []);
    state.duplicateGroups = groups;
    const ids = new Set();
    for (const group of groups) {
      for (const id of (group.ids || [])) ids.add(id);
    }
    state.duplicateIds = ids;
    renderDuplicates();
    renderModelTable();
  }

  // ---- 后台任务 ----

  function taskKind(task) {
    const meta = task.meta && typeof task.meta === 'object' ? task.meta : {};
    if (meta.kind) return meta.kind;
    const title = String(task.title || '');
    if (title.indexOf('重复') >= 0) return 'duplicates';
    if (title.indexOf('SHA') >= 0) return 'hash';
    return '';
  }

  function handleTaskDone(task) {
    if (state.processedTasks.has(task.id)) return;
    state.processedTasks.add(task.id);
    const kind = taskKind(task);
    const result = task.result && typeof task.result === 'object' ? task.result : {};
    if (kind === 'duplicates') {
      applyDuplicates(result);
      setNotice('查重完成：' + (result.group_count || 0) + ' 组重复，可释放 ' + fmtBytes(result.wasted_bytes || 0) + '。', 'ok');
    } else if (kind === 'hash') {
      setNotice('哈希计算完成：' + (result.count || 0) + ' 个模型。', 'ok');
      loadModels({ quiet: true });
    }
  }

  function renderTasks() {
    const box = $('taskList');
    clear(box);
    if (!state.tasks.length) {
      box.appendChild(el('p', '暂无模型库后台任务。', 'muted'));
      return;
    }
    for (const task of state.tasks.slice(0, 20)) {
      const card = el('div', null, 'card');
      const head = el('div', null, 'cardHead');
      const left = el('div', null, 'inlineRow');
      left.appendChild(el('span', task.title || '任务', 'cardTitle'));
      left.appendChild(badge(TASK_LABELS[task.status] || task.status || '', statusTone(task.status)));
      head.appendChild(left);
      const actions = el('div', null, 'inlineRow');
      if ((task.status === 'running' || task.status === 'queued') && task.cancellable) {
        const cancelBtn = el('button', '取消任务', 'danger');
        cancelBtn.type = 'button';
        cancelBtn.addEventListener('click', () => cancelTask(task.id));
        actions.appendChild(cancelBtn);
      }
      head.appendChild(actions);
      card.appendChild(head);
      const info = [];
      if (task.detail) info.push(task.detail);
      if (task.progress !== null && task.progress !== undefined) info.push(task.progress + '%');
      if (info.length) card.appendChild(el('div', info.join(' · '), 'cardSub'));
      if (task.progress !== null && task.progress !== undefined) {
        const bar = el('div', null, 'progress');
        const inner = el('span');
        inner.style.width = Math.max(0, Math.min(100, Number(task.progress) || 0)) + '%';
        bar.appendChild(inner);
        card.appendChild(bar);
      }
      if (task.error) card.appendChild(el('div', task.error, 'muted'));
      box.appendChild(card);
    }
  }

  async function pollTasks() {
    if (state.polling) return;
    state.polling = true;
    try {
      const data = await api('/api/tasks?limit=20');
      const tasks = Array.isArray(data.tasks) ? data.tasks : [];
      state.tasks = tasks.filter((task) => task.plugin === 'model_hub');
      for (const task of state.tasks) {
        if (task.status === 'done') {
          handleTaskDone(task);
        } else if (task.status === 'failed' || task.status === 'cancelled') {
          if (!state.processedTasks.has(task.id)) {
            state.processedTasks.add(task.id);
            if (task.status === 'failed') setNotice('任务失败：' + (task.error || task.title || ''), 'error');
          }
        }
      }
      renderTasks();
    } catch (err) {
      // 任务轮询失败不打断页面操作
    } finally {
      state.polling = false;
    }
  }

  async function cancelTask(id) {
    try {
      await api('/api/tasks', { action: 'cancel', id });
      await pollTasks();
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  // ---- Civitai ----

  function categoryForCivitaiType(type) {
    const t = String(type || '').toUpperCase();
    if (t === 'CHECKPOINT') return 'checkpoints';
    if (t === 'LORA' || t === 'LOCON' || t === 'DORA') return 'loras';
    if (t === 'VAE') return 'vae';
    if (t === 'CONTROLNET') return 'controlnet';
    if (t === 'UPSCALER') return 'upscale_models';
    if (t === 'TEXTUALINVERSION') return 'embeddings';
    return '';
  }

  function syncProviderFields() {
    const provider = $('dlProvider').value;
    $('dlCivitaiFields').hidden = provider !== 'civitai';
    $('dlHfFields').hidden = provider !== 'hf';
    $('dlDirectFields').hidden = provider !== 'direct';
  }

  function fillDownloadFromCivitai(chosen) {
    $('dlProvider').value = 'civitai';
    syncProviderFields();
    $('dlVersionId').value = String(chosen.versionId || '');
    $('dlFilename').value = chosen.filename || '';
    $('dlSha').value = chosen.sha || '';
    setSelectIfPresent($('dlCategory'), categoryForCivitaiType(chosen.type));
    $('dlConfirm').checked = false;
    $('dlNote').hidden = false;
    $('dlNote').textContent = '已填入 Civitai 下载表单，请核对文件名与目标分类后勾选确认。';
    $('downloadSection').scrollIntoView({ behavior: 'smooth', block: 'start' });
    $('dlFilename').focus();
  }

  function renderCivitaiItems() {
    const box = $('civitaiResults');
    clear(box);
    if (!state.civitaiItems.length) {
      box.appendChild(el('p', '没有结果。', 'muted'));
      $('civitaiNext').hidden = true;
      return;
    }
    for (const model of state.civitaiItems) {
      const card = el('div', null, 'card');
      const head = el('div', null, 'cardHead');
      const title = el('div', null, 'inlineRow');
      title.appendChild(el('span', model.name || ('模型 ' + model.id), 'cardTitle'));
      if (model.type) title.appendChild(badge(model.type, 'info'));
      if (model.nsfw) title.appendChild(badge('NSFW', 'warn'));
      head.appendChild(title);
      head.appendChild(el('span', 'ID ' + model.id, 'cardSub'));
      card.appendChild(head);
      const sub = [];
      if (model.creator) sub.push('作者：' + model.creator);
      if (model.stats && model.stats.downloadCount !== undefined) sub.push('下载 ' + model.stats.downloadCount);
      if (model.stats && model.stats.thumbsUpCount !== undefined) sub.push('赞 ' + model.stats.thumbsUpCount);
      if (sub.length) card.appendChild(el('div', sub.join(' · '), 'cardSub'));
      for (const version of (model.versions || [])) {
        const vbox = el('div', null, 'versionBox');
        vbox.appendChild(el('div', '版本：' + (version.name || version.id) + ' · ' + version.id
          + (version.baseModel ? ' · ' + version.baseModel : ''), 'cardSub'));
        const files = version.files || [];
        for (const file of files) {
          const row = el('div', null, 'fileRow');
          const sha = file.hashes && file.hashes.SHA256 ? file.hashes.SHA256 : '';
          const label = (file.name || '(未命名)') + ' · ' + formatSizeKB(file.sizeKB)
            + (file.type ? ' · ' + file.type : '') + (sha ? ' · SHA256 ' + sha.slice(0, 12) + '…' : '');
          row.appendChild(el('span', label, 'filePath'));
          const pick = el('button', '选用此文件');
          pick.type = 'button';
          pick.addEventListener('click', () => fillDownloadFromCivitai({
            versionId: version.id, filename: file.name || '', sha, type: model.type || '',
          }));
          row.appendChild(pick);
          vbox.appendChild(row);
        }
        if (!files.length) vbox.appendChild(el('div', '该版本没有返回文件。', 'muted'));
        card.appendChild(vbox);
      }
      box.appendChild(card);
    }
    $('civitaiNext').hidden = !state.civitaiCursor;
  }

  async function searchCivitai(cursor, reset) {
    const query = $('civitaiQuery').value.trim();
    const note = $('civitaiNote');
    if (reset) {
      state.civitaiItems = [];
      state.civitaiCursor = null;
      state.civitaiQuery = query;
      renderCivitaiItems();
    }
    note.textContent = '正在搜索 Civitai…';
    try {
      const params = new URLSearchParams();
      if (state.civitaiQuery) params.set('q', state.civitaiQuery);
      const type = $('civitaiType').value;
      if (type) params.set('types', type);
      params.set('sort', $('civitaiSort').value);
      params.set('limit', '20');
      if (cursor) params.set('cursor', cursor);
      const data = await api('market/civitai?' + params.toString());
      state.civitaiItems = state.civitaiItems.concat(Array.isArray(data.items) ? data.items : []);
      state.civitaiCursor = data.nextCursor || null;
      renderCivitaiItems();
      note.textContent = '已加载 ' + state.civitaiItems.length + ' 个模型' + (state.civitaiCursor ? '，可继续加载下一页。' : '。');
    } catch (err) {
      note.textContent = '';
      setNotice(err.message, 'error');
    }
  }

  function renderMatchResult(result) {
    const box = $('matchResult');
    clear(box);
    box.hidden = false;
    const sha = result.sha256 || '';
    if (!result.found) {
      box.appendChild(el('p', '未找到匹配的 Civitai 模型（404）。', 'muted'));
      if (sha) box.appendChild(el('p', 'SHA-256: ' + sha, 'mono'));
      return;
    }
    const model = result.model || {};
    const version = result.version || {};
    const head = el('div', null, 'inlineRow');
    head.appendChild(el('span', model.name || ('模型 ' + model.id), 'cardTitle'));
    if (model.type) head.appendChild(badge(model.type, 'info'));
    box.appendChild(head);
    box.appendChild(el('div', '模型 ID ' + model.id + ' · 版本 ' + (version.name || version.id)
      + ' (' + version.id + ')' + (version.baseModel ? ' · ' + version.baseModel : ''), 'cardSub'));
    if (sha) box.appendChild(el('div', 'SHA-256: ' + sha, 'mono'));
    const triggers = Array.isArray(version.triggerWords) ? version.triggerWords : [];
    if (triggers.length) {
      const wrap = el('div', null, 'card');
      const headLine = el('div', null, 'inlineRow');
      headLine.appendChild(el('span', '触发词', 'cardTitle'));
      const copyBtn = el('button', '复制触发词');
      copyBtn.type = 'button';
      copyBtn.addEventListener('click', () => copyText(triggers.join(', '), '已复制触发词。'));
      headLine.appendChild(copyBtn);
      wrap.appendChild(headLine);
      const list = el('div', null, 'triggerList');
      for (const word of triggers) list.appendChild(el('span', word, 'triggerWord'));
      wrap.appendChild(list);
      box.appendChild(wrap);
    } else {
      box.appendChild(el('p', '该模型版本未返回触发词。', 'muted'));
    }
    for (const file of (version.files || [])) {
      const row = el('div', null, 'fileRow');
      const fileSha = file.hashes && file.hashes.SHA256 ? file.hashes.SHA256 : '';
      row.appendChild(el('span', (file.name || '(未命名)') + ' · ' + formatSizeKB(file.sizeKB)
        + (fileSha ? ' · ' + fileSha.slice(0, 12) + '…' : ''), 'filePath'));
      const pick = el('button', '选用此文件');
      pick.type = 'button';
      pick.addEventListener('click', () => fillDownloadFromCivitai({
        versionId: version.id, filename: file.name || '', sha: fileSha, type: model.type || '',
      }));
      row.appendChild(pick);
      box.appendChild(row);
    }
  }

  async function runMatch(params, token) {
    const note = $('civitaiNote');
    note.textContent = '正在匹配 Civitai…';
    try {
      let data;
      if (token) {
        data = await api('market/civitai/match', Object.assign({}, params, { token }));
        $('civitaiToken').value = '';
      } else {
        data = await api('market/civitai/match?' + new URLSearchParams(params).toString());
      }
      renderMatchResult(data);
      note.textContent = data.found ? '匹配成功。' : 'Civitai 未找到对应模型（404）。';
    } catch (err) {
      if (token) $('civitaiToken').value = '';
      note.textContent = '';
      setNotice(err.message, 'error');
    }
  }

  function matchToken() {
    return $('civitaiToken').value.trim();
  }

  function matchByLocalId(id) {
    if (!id) {
      setNotice('请选择本地模型。', 'warn');
      return;
    }
    runMatch({ id }, matchToken());
  }

  // ---- HuggingFace ----

  function renderHfResults() {
    const box = $('hfResults');
    clear(box);
    if (!state.hfItems || !state.hfItems.length) {
      box.appendChild(el('p', '没有结果。', 'muted'));
      return;
    }
    for (const repo of state.hfItems) {
      const card = el('div', null, 'card');
      const head = el('div', null, 'cardHead');
      const left = el('div', null, 'inlineRow');
      left.appendChild(el('span', repo.id, 'cardTitle'));
      if (repo.pipeline_tag) left.appendChild(badge(repo.pipeline_tag, 'info'));
      head.appendChild(left);
      const open = el('button', '查看文件');
      open.type = 'button';
      open.addEventListener('click', () => loadHfFiles(repo.id));
      head.appendChild(open);
      card.appendChild(head);
      const sub = [];
      sub.push('下载 ' + (repo.downloads || 0));
      sub.push('赞 ' + (repo.likes || 0));
      if (repo.updated) sub.push('更新 ' + repo.updated);
      card.appendChild(el('div', sub.join(' · '), 'cardSub'));
      const tags = Array.isArray(repo.tags) ? repo.tags : [];
      if (tags.length) {
        const line = el('div', null, 'badgeRow');
        for (const tag of tags.slice(0, 10)) line.appendChild(badge(tag));
        card.appendChild(line);
      }
      box.appendChild(card);
    }
  }

  async function searchHf() {
    const note = $('hfNote');
    note.textContent = '正在搜索 HuggingFace…';
    try {
      const params = new URLSearchParams();
      const query = $('hfQuery').value.trim();
      if (query) params.set('q', query);
      params.set('limit', '20');
      params.set('mirror', $('hfMirror').checked ? '1' : '0');
      const data = await api('market/hf?' + params.toString());
      state.hfItems = Array.isArray(data.items) ? data.items : [];
      renderHfResults();
      note.textContent = '已加载 ' + state.hfItems.length + ' 个仓库。';
    } catch (err) {
      note.textContent = '';
      setNotice(err.message, 'error');
    }
  }

  function fillDownloadFromHf(repo, revision, path, sha) {
    $('dlProvider').value = 'hf';
    syncProviderFields();
    $('dlRepo').value = repo;
    $('dlPath').value = path;
    $('dlRevision').value = revision || 'main';
    $('dlMirror').checked = $('hfMirror').checked;
    $('dlFilename').value = path.split('/').pop() || '';
    $('dlSha').value = sha || '';
    $('dlConfirm').checked = false;
    $('dlNote').hidden = false;
    $('dlNote').textContent = '已填入 HuggingFace 下载表单，请核对文件名与目标分类后勾选确认。';
    $('downloadSection').scrollIntoView({ behavior: 'smooth', block: 'start' });
    $('dlFilename').focus();
  }

  async function loadHfFiles(repo) {
    const box = $('hfFilesBox');
    const list = $('hfFiles');
    $('hfFilesTitle').textContent = repo + ' 文件列表';
    clear(list);
    box.hidden = false;
    list.appendChild(el('p', '正在读取文件列表…', 'muted'));
    try {
      const params = new URLSearchParams();
      params.set('repo', repo);
      params.set('revision', 'main');
      params.set('mirror', $('hfMirror').checked ? '1' : '0');
      const data = await api('market/hf/files?' + params.toString());
      state.hfRepo = repo;
      state.hfRevision = data.revision || 'main';
      clear(list);
      const files = Array.isArray(data.files) ? data.files : [];
      if (!files.length) {
        list.appendChild(el('p', '该仓库没有可列出的文件。', 'muted'));
        return;
      }
      for (const file of files) {
        const row = el('div', null, 'fileRow');
        const sha = file.lfs && file.lfs.oid ? file.lfs.oid : '';
        const label = el('span', null, 'filePath');
        label.appendChild(el('span', file.path));
        label.appendChild(document.createTextNode(' · ' + fmtBytes(file.size)));
        if (file.lfs) label.appendChild(document.createTextNode(' · LFS'));
        row.appendChild(label);
        const pick = el('button', '选用');
        pick.type = 'button';
        pick.addEventListener('click', () => fillDownloadFromHf(repo, data.revision || 'main', file.path, sha));
        row.appendChild(pick);
        list.appendChild(row);
      }
    } catch (err) {
      clear(list);
      list.appendChild(el('p', '读取失败：' + err.message, 'muted'));
    }
  }

  // ---- 下载 ----

  async function submitDownload(event) {
    event.preventDefault();
    if (!$('dlConfirm').checked) {
      setNotice('请先勾选“确认入队下载”。', 'warn');
      return;
    }
    const provider = $('dlProvider').value;
    const filename = $('dlFilename').value.trim();
    const category = $('dlCategory').value;
    const body = { provider, filename, category, confirm: true };
    const sha = $('dlSha').value.trim();
    if (sha) body.expected_sha256 = sha;
    try {
      if (provider === 'civitai') {
        const versionId = $('dlVersionId').value.trim();
        if (!versionId) {
          setNotice('请填写 Civitai 版本 ID。', 'warn');
          return;
        }
        body.version_id = versionId;
        const token = $('dlToken').value.trim();
        if (token) body.token = token;
      } else if (provider === 'hf') {
        const repo = $('dlRepo').value.trim();
        const path = $('dlPath').value.trim();
        if (!repo || !path) {
          setNotice('请填写 HuggingFace 仓库与文件路径。', 'warn');
          return;
        }
        body.repo = repo;
        body.path = path;
        body.revision = $('dlRevision').value.trim() || 'main';
        body.mirror = $('dlMirror').checked;
        if (!body.filename) body.filename = path.split('/').pop() || '';
      } else {
        const url = $('dlUrl').value.trim();
        if (!url) {
          setNotice('请填写直链下载地址。', 'warn');
          return;
        }
        body.url = url;
      }
      if (!body.filename) {
        setNotice('请填写下载文件名。', 'warn');
        return;
      }
      $('dlNote').hidden = false;
      $('dlNote').textContent = '正在入队…';
      const job = await api('download', body);
      $('dlConfirm').checked = false;
      if (provider === 'civitai') $('dlToken').value = '';
      $('dlNote').textContent = '已入队：' + (job.filename || body.filename) + '（任务 ' + (job.id || '?') + '）';
      setNotice('下载已加入队列。', 'ok');
      await loadDownloads(true);
    } catch (err) {
      if (provider === 'civitai') $('dlToken').value = '';
      $('dlNote').hidden = true;
      setNotice(err.message, 'error');
    }
  }

  function renderDownloads() {
    const box = $('downloadList');
    clear(box);
    if (!state.downloads.length) {
      box.appendChild(el('p', '暂无下载任务。', 'muted'));
      return;
    }
    for (const job of state.downloads) {
      const card = el('div', null, 'card');
      const head = el('div', null, 'cardHead');
      const left = el('div', null, 'inlineRow');
      left.appendChild(el('span', job.filename || '(未命名)', 'cardTitle'));
      left.appendChild(badge(STATUS_LABELS[job.status] || job.status || '', statusTone(job.status)));
      head.appendChild(left);
      const actions = el('div', null, 'inlineRow');
      const addButton = (label, action, tone) => {
        const btn = el('button', label, tone || '');
        btn.type = 'button';
        btn.addEventListener('click', () => downloadAction(action, job.id));
        actions.appendChild(btn);
      };
      if (job.status === 'running' || job.status === 'queued') addButton('暂停', 'pause');
      if (job.status === 'paused'
        || (job.status === 'failed' && ['network', 'io', 'interrupted', 'http_416'].indexOf(job.error_code) >= 0)) {
        addButton('继续', 'resume');
      }
      if (['running', 'queued', 'paused'].indexOf(job.status) >= 0) addButton('取消', 'cancel', 'danger');
      if (['failed', 'cancelled'].indexOf(job.status) >= 0) addButton('重试', 'retry');
      if (['done', 'failed', 'cancelled'].indexOf(job.status) >= 0) addButton('移除', 'remove');
      head.appendChild(actions);
      card.appendChild(head);
      const info = [];
      info.push(fmtBytes(job.bytes_done || 0) + ' / ' + (job.bytes_total ? fmtBytes(job.bytes_total) : '未知'));
      if (job.percent !== null && job.percent !== undefined) info.push(job.percent + '%');
      if (job.status === 'running' && job.speed_bps) info.push(fmtBytes(job.speed_bps) + '/s');
      if (job.eta_sec !== null && job.eta_sec !== undefined) info.push('剩余约 ' + fmtDuration(job.eta_sec));
      if (job.target_dir) info.push(job.target_dir);
      card.appendChild(el('div', info.join(' · '), 'cardSub'));
      const bar = el('div', null, 'progress');
      const inner = el('span');
      inner.style.width = Math.max(0, Math.min(100, Number(job.percent) || 0)) + '%';
      bar.appendChild(inner);
      card.appendChild(bar);
      if (job.error) {
        card.appendChild(el('div', job.error + (job.error_code ? ' [' + job.error_code + ']' : ''), 'muted'));
      }
      box.appendChild(card);
    }
  }

  async function loadDownloads(quiet) {
    try {
      const data = await api('downloads?limit=100');
      state.downloads = Array.isArray(data.downloads) ? data.downloads : [];
      renderDownloads();
      if (!quiet) $('queueNote').textContent = '共 ' + state.downloads.length + ' 条任务。';
    } catch (err) {
      if (!quiet) setNotice(err.message, 'error');
    }
  }

  async function downloadAction(action, id) {
    try {
      await api('downloads/action', { action, id });
      await loadDownloads(true);
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  async function clearFinished() {
    if (!$('clearConfirm').checked) {
      setNotice('请先勾选“确认清空已完成”。', 'warn');
      return;
    }
    try {
      const result = await api('downloads/action', { action: 'clear', confirm: true });
      $('clearConfirm').checked = false;
      setNotice('已清空 ' + (result.removed || 0) + ' 条已完成任务。', 'ok');
      await loadDownloads(true);
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  function startTimer() {
    if (state.timer) clearInterval(state.timer);
    state.timer = setInterval(() => {
      if (document.hidden) return;
      pollTasks();
      loadDownloads(true);
    }, 2000);
  }

  async function refreshAll() {
    await loadRoots();
    await loadModels({ refresh: true });
    await loadDownloads(false);
    await pollTasks();
  }

  function bindEvents() {
    $('refreshAll').addEventListener('click', refreshAll);
    $('reloadModels').addEventListener('click', () => loadModels({ refresh: true }));
    $('categoryFilter').addEventListener('change', () => loadModels());
    $('modelQuery').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        loadModels();
      }
    });
    $('showShared').addEventListener('change', () => loadModels());
    $('selectAll').addEventListener('change', () => {
      if ($('selectAll').checked) {
        for (const item of state.allItems) state.selected.add(item.id);
      } else {
        state.selected.clear();
      }
      renderModelTable();
      updateSelectionUI();
    });
    $('loadMoreModels').addEventListener('click', () => {
      state.shown += 300;
      renderModelTable();
    });
    $('moveSelected').addEventListener('click', moveSelected);
    $('trashSelected').addEventListener('click', trashSelected);
    $('hashSelected').addEventListener('click', hashSelected);
    $('hashAll').addEventListener('click', hashAll);
    $('findDuplicates').addEventListener('click', findDuplicates);
    $('matchSelected').addEventListener('click', () => {
      const items = selectedItemsPayload();
      if (!items.length) {
        setNotice('请先在本地模型列表中勾选模型。', 'warn');
        return;
      }
      matchByLocalId(items[0].id);
    });
    $('matchById').addEventListener('click', () => {
      const id = $('matchModelId').value.trim();
      if (!id) {
        setNotice('请填写本地模型 ID。', 'warn');
        return;
      }
      matchByLocalId(id);
    });
    $('matchBySha').addEventListener('click', () => {
      const sha = $('matchSha').value.trim();
      if (!sha) {
        setNotice('请填写 64 位 SHA-256。', 'warn');
        return;
      }
      runMatch({ sha256: sha }, matchToken());
    });
    $('civitaiForm').addEventListener('submit', (ev) => {
      ev.preventDefault();
      searchCivitai(null, true);
    });
    $('civitaiNext').addEventListener('click', () => {
      if (state.civitaiCursor) searchCivitai(state.civitaiCursor, false);
    });
    $('hfForm').addEventListener('submit', (ev) => {
      ev.preventDefault();
      searchHf();
    });
    $('dlProvider').addEventListener('change', syncProviderFields);
    $('downloadForm').addEventListener('submit', submitDownload);
    $('refreshDownloads').addEventListener('click', () => loadDownloads(false));
    $('clearFinished').addEventListener('click', clearFinished);
  }

  function init() {
    populateSelect($('categoryFilter'), CATEGORIES, '全部分类');
    populateSelect($('dlCategory'), CATEGORIES);
    populateSelect($('civitaiType'), CIVITAI_TYPES, '全部类型');
    setSelectIfPresent($('dlCategory'), 'checkpoints');
    syncProviderFields();
    bindEvents();
    renderRoots();
    renderTasks();
    renderDownloads();
    loadRoots().then(() => loadModels());
    loadDownloads(false);
    pollTasks();
    startTimer();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
