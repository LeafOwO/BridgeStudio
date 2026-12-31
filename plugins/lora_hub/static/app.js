(() => {
  'use strict';
  const L = window.LoRAHubLogic;
  const {array, check} = L;
  const api = L.client(window.fetch.bind(window));
  const $ = id => document.getElementById(id);
  const embedded = window.parent !== window;
  const state = {
    page: 'library', mode: 'auto', offset: 0, rows: [], selected: new Map(), stack: [],
    target: null, status: null, synced: '', stale: false, managing: false,
    revision: null, query: null,
    styleOffset: 0, styles: [], session: null, sending: null
  };
  const versions = new Map();
  function next(key) {
    const n = (versions.get(key) || 0) + 1;
    versions.set(key, n);
    return () => versions.get(key) === n;
  }
  const node = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = String(text);
    return el;
  };
  function icon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg'), use = document.createElementNS(ns, 'use');
    svg.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', '#' + name);
    svg.append(use);
    return svg;
  }
  let toastTimer;
  function toast(text, bad = false) {
    const el = $('toast');
    (document.querySelector('dialog[open]') || document.body).append(el);
    el.textContent = text;
    el.classList.toggle('bad', bad);
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 6500 : 3200);
  }
  function report(error) {
    if (error.code === 'forbidden') {
      $('notice').textContent = '仅已登录的本机管理员可操作，请回到本机工作台重新登录。';
      $('notice').hidden = false;
    }
    toast(error.message || '操作未完成', true);
  }
  function on(el, event, action) {
    el.addEventListener(event, async e => {
      if (event === 'submit') e.preventDefault();
      try { await action(e); } catch (error) { report(error); }
    });
  }
  const click = (id, action) => on($(id), 'click', action);
  function button(title, fn, cls = '') {
    const b = node('button', cls, title);
    b.type = 'button';
    on(b, 'click', fn);
    return b;
  }
  function iconButton(symbol, title, fn) {
    const b = button('', fn, 'icon');
    b.append(icon(symbol));
    b.title = title;
    b.setAttribute('aria-label', title);
    return b;
  }
  function link(url, label) {
    const safe = L.https(url);
    if (!safe) return node('span', 'hint', label);
    const a = node('a', '', label);
    a.href = safe;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.referrerPolicy = 'no-referrer';
    return a;
  }
  const hint = text => node('p', 'hint', text);
  const tag = (text, cls = '') => node('span', 'tag ' + cls, text);
  function empty(title, description, action) {
    const box = node('div', 'empty');
    box.append(icon('cube'), node('strong', '', title), node('span', '', description));
    if (action) box.append(action);
    return box;
  }
  function size(bytes) {
    if (!Number.isFinite(bytes)) return '—';
    const unit = bytes >= 1024 ** 3 ? 3 : bytes >= 1024 ** 2 ? 2 : bytes >= 1024 ? 1 : 0;
    return (bytes / 1024 ** unit).toFixed(unit ? 1 : 0) + ' ' + ['B', 'KiB', 'MiB', 'GiB'][unit];
  }
  function pager(box, offset, limit, total, select) {
    box.replaceChildren();
    if (total <= limit && offset === 0) return;
    const prev = button('上一页', () => select(Math.max(0, offset - limit)));
    const more = button('下一页', () => select(offset + limit));
    prev.disabled = offset === 0;
    more.disabled = offset + limit >= total;
    box.append(prev, node('span', '', `${1 + Math.floor(offset / limit)} / ${Math.max(1, Math.ceil(total / limit))}`), more);
  }
  async function busy(btn, title, action) {
    if (btn.disabled) return;
    const original = [...btn.childNodes];
    btn.disabled = true;
    btn.textContent = title;
    try { return await action(); }
    finally { btn.replaceChildren(...original); btn.disabled = false; }
  }
  function page(name) {
    if (state.page !== name) state.sending?.abort();
    if (name !== 'manager') closeFrame();
    state.page = name;
    document.querySelectorAll('main > section').forEach(section => { section.hidden = section.id !== name; });
    document.querySelectorAll('[data-page]').forEach(b => {
      if (b.dataset.page === name) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    if (name === 'library') updateLibrary(true);
    if (name === 'styles' && !state.styles.length) loadStyles(0);
    if (name === 'sites') drawTarget();
    if (name === 'archive') return records();
    window.scrollTo(0, 0);
  }
  document.querySelectorAll('[data-page]').forEach(b => on(b, 'click', () => page(b.dataset.page)));
  document.querySelectorAll('[data-close]').forEach(b => on(b, 'click', () => b.closest('dialog').close()));
  click('openInstall', () => $('file').click());
  click('jumpStack', () => $('stack').scrollIntoView({block: 'start'}));

  // Local index. Search replies and tagged previews may arrive after a new selection.
  function filters() {
    return {mode: state.mode, q: $('q').value, category: $('category').value, favorite: $('favorite').checked,
      duplicates: $('duplicates').checked, missing: $('missing').checked};
  }
  function selectable(row) { return !row.missing && L.sha(row.id) && L.relative(row.rel); }
  function drawSelection() {
    const rows = state.rows.filter(selectable);
    const checked = rows.filter(row => state.selected.has(row.id)).length;
    $('all').disabled = !rows.length;
    $('all').checked = !!rows.length && rows.length === checked;
    $('all').indeterminate = checked > 0 && checked < rows.length;
    $('selected').textContent = `已选 ${state.selected.size}`;
    $('unselect').disabled = $('addSelected').disabled = !state.selected.size;
    for (const card of $('results').querySelectorAll('[data-sha]')) {
      const selected = state.selected.has(card.dataset.sha);
      card.classList.toggle('selected', selected);
      card.querySelector('input').checked = selected;
    }
  }
  function showImage(box, src, alt = '') {
    const image = node('img');
    image.alt = alt;
    image.loading = 'lazy';
    image.decoding = 'async';
    image.onerror = () => { box.textContent = '预览不可用'; };
    image.src = src;
    box.replaceChildren(image);
  }
  // The preview endpoint is a POST. Only request visible cards, two at a time.
  const pending = new Set();
  let loading = 0;
  const observer = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      if (!target.isConnected) observer.unobserve(target);
      if (isIntersecting && target.isConnected) pending.add(target);
      else pending.delete(target);
    }
    loadPreviews();
  }, {rootMargin: '160px'});
  function loadPreviews() {
    while (pending.size && loading < 2) {
      const box = pending.values().next().value;
      pending.delete(box);
      observer.unobserve(box);
      if (!box.isConnected) continue;
      loading++;
      loadPreview(box);
    }
  }
  async function loadPreview(box) {
    try {
      const data = await api.call('preview', {id: box.dataset.preview, large: !!box.dataset.large});
      if (!box.isConnected) return;
      const src = L.previewUrl(data?.image);
      if (src) showImage(box, src);
      else box.textContent = '暂无预览';
    } catch (e) {
      box.textContent = '预览不可用';
      box.title = e.message;
    } finally {
      loading--;
      loadPreviews();
    }
  }
  async function copyModel(text, message) {
    try {
      await navigator.clipboard.writeText(text);
      toast(message);
    } catch {
      const input = node('textarea');
      input.value = text;
      input.readOnly = true;
      input.setAttribute('aria-label', '手动复制');
      (document.querySelector('dialog[open]') || document.body).append(input);
      input.select();
      input.onblur = () => input.remove();
      toast('请手动复制选中内容');
    }
  }
  function modelCard(row, readOnly) {
    const card = node('article', 'model');
    const {label, base, words, url} = L.profile(row);
    const cover = button('暂无预览', () => showDetail(row, readOnly), 'cover');
    cover.setAttribute('aria-label', '查看 ' + label);
    cover.title = row.rel || label;
    card.append(cover);
    if (L.sha(row.id) && !row.missing) {
      cover.textContent = '读取预览中…';
      cover.dataset.preview = row.id;
      cover.dataset.large = '1';
      observer.observe(cover);
    }
    const actions = node('div', 'actions');
    if (!readOnly) {
      const choose = node('input');
      choose.type = 'checkbox';
      choose.disabled = !selectable(row);
      choose.setAttribute('aria-label', '选择 ' + label);
      if (!choose.disabled) card.dataset.sha = row.id;
      on(choose, 'change', () => {
        if (choose.checked) state.selected.set(row.id, row); else state.selected.delete(row.id);
        drawSelection();
      });
      actions.append(choose);
      const star = iconButton('star', row.favorite ? '取消本地收藏' : '加入本地收藏', () =>
        busy(star, '…', () => saveEdit(row, {...row, favorite: !row.favorite})));
      star.setAttribute('aria-pressed', String(!!row.favorite));
      actions.append(star);
    } else if (row.favorite) {
      actions.append(tag('已收藏'));
    }
    const site = link(url || 'https://civitai.com/search/models?query=' + encodeURIComponent(label), '');
    site.title = url ? '在 Civitai 查看版本' : '在 Civitai 搜索名称';
    site.setAttribute('aria-label', site.title);
    site.className = 'icon';
    site.append(icon('globe'));
    actions.append(site);
    if (!readOnly) {
      const send = iconButton('plane', '发送到 LoRA 管理器节点', () => openNodes([L.localItem(row)]));
      send.disabled = !selectable(row);
      actions.append(send);
    }
    actions.append(iconButton('copyIcon', words.length ? '复制触发词' : '复制模型资料', () => words.length ?
      copyModel(words.join(', '), '已复制触发词') : copyModel(L.modelBrief(row), '已复制模型资料')));
    const summary = node('div', 'cardSummary');
    const title = button(label, () => showDetail(row, readOnly), 'name');
    title.title = [label, row.rel, size(row.size)].filter(Boolean).join(' · ');
    const meta = node('div', 'meta');
    meta.append(tag(base || '底模未知'));
    if (row.missing) meta.append(tag('失联', 'warn'));
    else if (row.locations?.length > 1) meta.append(tag(row.locations.length + ' 个位置', 'warn'));
    else if (row.category && row.category.replace(/\s+/g, '').toLowerCase() !== base.replace(/\s+/g, '').toLowerCase()) {
      meta.append(tag(row.category, 'neutral'));
    }
    summary.append(title, meta);
    if (!readOnly) {
      const add = iconButton('plus', '加入组合栈', () => addLocal([row]));
      add.disabled = !selectable(row);
      summary.append(add);
    }
    card.append(actions, summary);
    return card;
  }
  function paintModes() {
    for (const b of document.querySelectorAll('[data-mode]')) b.setAttribute('aria-pressed', String(b.dataset.mode === state.mode));
    const managerOnly = state.mode === 'manager';
    $('selection').hidden = managerOnly;
    for (const key of ['category', 'duplicates', 'missing']) $(key).disabled = managerOnly;
    $('libraryHint').textContent = managerOnly ? '管理器快照只读。请在本地已匹配模型的详情中操作。' :
      state.mode === 'local' ? '仅查看本地索引。同内容多位置合并展示，不删除文件。' :
      managerReady() ? '按 SHA-256 合并位置，叠加已同步的管理器信息。' :
      state.stale ? '快照已失效，当前显示本地索引。请手动重新同步。' : '按 SHA-256 合并重复位置。同步管理器后可查看匹配信息。';
  }
  function clearPreviews() {
    for (const cover of $('results').querySelectorAll('[data-preview]')) {
      observer.unobserve(cover);
      pending.delete(cover);
    }
  }
  function visibleCard() {
    if (state.page !== 'library' || !visible || !window.scrollY) return null;
    const header = document.querySelector('.topbar').getBoundingClientRect();
    for (const card of $('results').querySelectorAll('[data-sha]')) {
      const rect = card.getBoundingClientRect();
      if (rect.bottom > header.bottom && rect.top < window.innerHeight) {
        return {id: card.dataset.sha, top: rect.top};
      }
    }
    return null;
  }
  async function list(offset = 0, keepPage = false) {
    const current = next('list');
    state.offset = offset;
    // Refresh the submitted filters, leaving any new text in the search box alone.
    const query = L.listQuery(keepPage && state.query ? state.query : filters(), offset);
    state.query = query;
    paintModes();
    if (!keepPage) {
      clearPreviews();
      $('pager').replaceChildren();
      $('results').replaceChildren(hint('正在读取索引…'));
      state.rows = [];
      drawSelection();
    }
    if (state.mode === 'manager' && !managerReady()) {
      $('total').textContent = '—';
      $('results').replaceChildren(empty('没有可用的管理器快照', '同步后再浏览，或切换到本地模式。', button('前往管理器', () => page('manager'))));
      return;
    }
    try {
      const data = await api.call('list', query);
      if (!current()) return;
      check(Array.isArray(data?.items) && Number.isSafeInteger(data.total) && data.total >= 0, '清单响应无效');
      if (query.mode !== 'local' && managerReady() && data.snapshot !== state.status.manager.snapshot) {
        invalidateManager();
        if (query.mode === 'manager') return list(0);
      }
      if (offset > 0 && offset >= data.total) {
        return list(Math.max(0, Math.ceil(data.total / query.limit) - 1) * query.limit, keepPage);
      }
      const anchor = keepPage && visibleCard();
      if (keepPage) clearPreviews();
      if (query.mode !== 'manager') state.revision = data.revision;
      state.rows = data.items;
      $('total').textContent = data.total.toLocaleString();
      const categories = new Set(array(data.categories).filter(Boolean));
      if (query.category) categories.add(query.category);
      $('category').replaceChildren(new Option('全部分类', ''), ...[...categories].map(c => new Option(c, c)));
      $('category').value = query.category;
      for (const row of state.rows) {
        if (query.mode === 'manager') break;
        if (state.selected.has(row.id)) {
          if (selectable(row)) state.selected.set(row.id, row); else state.selected.delete(row.id);
        }
        if (state.target?.id === row.id) state.target = row;
      }
      $('results').replaceChildren(...state.rows.map(row => modelCard(row, query.mode === 'manager')));
      if (!state.rows.length) {
        const filtered = query.q || query.category || query.duplicates || query.favorite || query.missing || offset;
        const msg = filtered ? empty('没有匹配的模型', '换个关键词或放宽筛选条件。', button('清空筛选', reset)) :
          query.mode === 'manager' ? empty('管理器清单为空', '可在管理器页手动同步。') :
          empty('模型库为空', '可以在设置中指定模型目录，或直接安装本地模型。', button('安装模型', () => $('file').click(), 'accent'));
        $('results').append(msg);
      }
      pager($('pager'), offset, query.limit, data.total, list);
      drawSelection();
      if (anchor) {
        const card = $('results').querySelector('[data-sha="' + anchor.id + '"]');
        if (card) window.scrollBy(0, card.getBoundingClientRect().top - anchor.top);
      }
    } catch (error) {
      if (!current()) return;
      if (error.code === 'stale') invalidateManager();
      if (keepPage) throw error;
      $('total').textContent = '—';
      $('results').replaceChildren(empty('清单暂不可用', error.message,
        button('查看本地索引', () => mode('local'))));
      if (error.code === 'forbidden') report(error);
    }
  }
  function reset() {
    $('q').value = $('category').value = '';
    for (const key of ['favorite', 'duplicates', 'missing']) $(key).checked = false;
    return list();
  }
  function mode(name) {
    state.mode = name;
    if (name === 'manager') {
      $('category').value = '';
      $('duplicates').checked = $('missing').checked = false;
    }
    return list();
  }
  on($('find'), 'submit', () => list());
  for (const key of ['category', 'favorite', 'duplicates', 'missing']) on($(key), 'change', () => list());
  for (const b of document.querySelectorAll('[data-mode]')) on(b, 'click', () => mode(b.dataset.mode));
  click('reset', reset);
  on($('all'), 'change', () => {
    for (const row of state.rows.filter(selectable)) {
      if ($('all').checked) state.selected.set(row.id, row); else state.selected.delete(row.id);
    }
    drawSelection();
  });
  click('unselect', () => { state.selected.clear(); drawSelection(); });
  click('addSelected', () => { addLocal([...state.selected.values()]); state.selected.clear(); drawSelection(); });
  // The host caches hidden iframes, so document.hidden alone cannot determine panel visibility.
  const scanInterval = 60_000;
  const idleLimit = 5 * 60_000;
  const retryable = new Set(['network', 'timeout', 'busy', 'stale', 'missing']);
  let visible = false, ready = false, lastActivity = Date.now(), nextScan = 0;
  function indexStatus(message) {
    $('indexStatus').textContent = message;
    $('indexStatus').hidden = !message;
    $('libraryHint').hidden = !!message;
  }
  function updateLibrary(background) {
    const now = Date.now();
    if (background && (!ready || !visible || document.hidden || state.page !== 'library' || state.mode === 'manager' ||
        now < nextScan || now - lastActivity >= idleLimit)) return;
    return busy($('scan'), '更新中…', async () => {
      try {
        if (!background || nextScan || !state.status) await status();
        if (background && !state.status?.configured && !state.rows.length) {
          nextScan = Date.now() + scanInterval;
          return;
        }
        indexStatus(state.rows.length ? '正在检查本地模型变化…' : '正在检查模型目录…');
        const result = await api.run('scan', background ? {background: true} : {});
        check(typeof result?.revision === 'string' && result.revision, '未收到更新后的模型库版本');
        if (!background || (state.mode !== 'manager' && state.revision !== result.revision)) {
          await list(state.offset, true);
        }
        nextScan = Date.now() + scanInterval;
        indexStatus(result.skipped ? '已跳过 ' + result.skipped + ' 个无效文件。' : '');
        if (!background) toast('本地模型库已刷新');
      } catch (error) {
        const retry = retryable.has(error.code);
        nextScan = retry ? Date.now() + scanInterval : Infinity;
        const reason = error.code === 'timeout' ? '本地更新等待超时。' : error.message;
        indexStatus(reason + (retry ? ' 浏览时将自动重新检查。' : ' 请手动刷新模型库。'));
        if (!background || error.code === 'forbidden') report(error);
      }
    });
  }
  function resume() {
    lastActivity = Date.now();
    updateLibrary(true);
  }
  const panelObserver = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible) resume();
  });
  panelObserver.observe(document.body);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) resume(); });
  for (const type of ['pointerdown', 'keydown', 'scroll']) {
    document.addEventListener(type, e => {
      if (Date.now() - lastActivity >= idleLimit && !e.target.closest?.('#scan')) resume();
      else lastActivity = Date.now();
    }, {passive: true});
  }
  click('scan', () => updateLibrary(false));

  // Details are text only. Preview URLs are restricted to local data images.
  function info(entries) {
    const dl = node('dl', 'detail-grid');
    for (const [key, value] of entries) {
      if (value === '' || value == null) continue;
      dl.append(node('dt', '', key), node('dd', key === 'SHA-256' ? 'path' : '', value));
    }
    return dl;
  }
  function field(label, value, max, multiline = false) {
    const box = node('label', '', label), input = node(multiline ? 'textarea' : 'input');
    input.value = value || '';
    input.maxLength = max;
    box.append(input);
    return {box, input};
  }
  function sourceCard(source) {
    const box = node('div', 'source-row flow');
    box.append(link(source.url, source.title || source.url || source.provider), info([
      ['来源', source.provider], ['匹配依据', source.matched_by], ['模型 ID', source.model_id], ['版本 ID', source.version_id],
      ['底模', source.base_model], ['来源标签', array(source.tags).join(' · ')], ['触发词', array(source.words).join(', ')]
    ]));
    return box;
  }
  async function saveEdit(row, edit) {
    check(L.sha(row.id), '本地标识无效');
    const body = {id: row.id, category: edit.category || '', tags: array(edit.tags), favorite: !!edit.favorite, note: edit.note || ''};
    await api.call('edit', body);
    Object.assign(row, body);
    if (state.target?.id === row.id) state.target = row;
    toast('本地资料已保存');
    await list(state.offset);
  }
  function showDetail(row, readOnly) {
    const dialog = $('detail'), body = $('detailBody');
    const current = next('preview');
    const {label: modelName, base, words, url} = L.profile(row);
    $('detailTitle').textContent = modelName;
    const preview = node('div');
    body.replaceChildren(preview, info([
      ['SHA-256', row.id], ['相对名', row.rel], ['文件大小', readOnly ? '' : size(row.size)],
      ['底模', base], ['触发词', words.join(', ')],
      ['文件标签', array(row.sidecar_tags).join(' · ')],
      ['管理器标签', array(readOnly ? row.tags : row.manager?.tags).join(' · ')], ['模型 ID', row.model_id], ['版本 ID', row.version_id]
    ]));
    const quick = node('div', 'row');
    if (url) quick.append(link(url, '打开 Civitai ↗'));
    if (words.length) quick.append(button('复制触发词', () => copyModel(words.join(', '), '已复制触发词')));
    quick.append(button('复制 AI 资料', () => copyModel(L.modelBrief(row), '已复制模型资料 JSON')));
    body.append(quick);
    if (readOnly) {
      body.append(hint('这是只读快照。管理器收藏：' + (row.favorite ? '已收藏' : '未收藏')));
      if (L.sha(row.id)) body.append(button('在本地库查找', () => {
        dialog.close();
        $('q').value = row.id;
        $('favorite').checked = false;
        return mode('local');
      }));
    } else {
      if (array(row.locations).length) {
        const locations = node('div');
        locations.append(node('h3', '', `位置 · ${row.locations.length}`));
        for (const path of row.locations) locations.append(node('div', 'path', path));
        body.append(locations);
      }
      if (row.missing) body.append(node('p', 'warn', '文件失联，资料仍保留。重新扫描后可更新状态。'));
      if (selectable(row)) {
        quick.append(button('发送到节点', () => openNodes([L.localItem(row)])));
      }
      const category = field('分类', row.category, 80), tags = field('手工标签 · 用逗号分隔', array(row.tags).join(', '), 1500);
      const note = field('备注', row.note, 2000, true);
      const favorite = node('input'), label = node('label');
      favorite.type = 'checkbox';
      favorite.checked = !!row.favorite;
      label.append(favorite, '本地收藏');
      const save = button('保存资料', () => busy(save, '保存中…', async () => {
        await saveEdit(row, {category: category.input.value.trim(), note: note.input.value,
          tags: [...new Set(tags.input.value.split(/[,，\n]/).map(s => s.trim()).filter(Boolean))], favorite: favorite.checked});
        if (current() && dialog.open) dialog.close();
      }), 'primary');
      const add = button('加入组合栈', () => { addLocal([row]); dialog.close(); });
      add.disabled = !selectable(row);
      const actions = node('div', 'row');
      actions.append(save, add, button('关联网站来源', () => { dialog.close(); state.target = row; page('sites'); }));
      if (embedded && selectable(row)) actions.append(button('选择基准作品', () => {
        dialog.close(); return bases(row.rel);
      }));
      actions.append(button('查看实测', () => {
        dialog.close(); return openRecords(row.rel, false);
      }));
      body.append(category.box, tags.box, note.box, label, actions);
      if (row.manager && !row.missing) {
        body.append(node('h3', '', '管理器同步'), hint(`上游${row.manager.favorite ? '已收藏' : '未收藏'}。先保存本地状态，再手动写回。`));
        const bar = node('div', 'row');
        const snapshot = state.status?.manager?.snapshot;
        for (const [action, name] of [['favorite', '写回本地收藏状态'], ['relink', '重关联 Civitai 版本']]) {
          const b = button(name, async () => {
            check(snapshot === state.status?.manager?.snapshot, '管理器快照已切换，请重新打开详情');
            if (action === 'favorite') check(favorite.checked === !!row.favorite, '请先保存本地收藏状态');
            await writeManager(action, row);
          });
          try { L.managerAction(state.status?.manager, action, row); b.disabled = !managerReady() || state.managing; }
          catch (error) { b.disabled = true; b.title = error.message; }
          bar.append(b);
        }
        body.append(bar);
        if (!managerReady()) body.append(hint('请重新同步管理器清单。'));
      }
      body.append(node('h3', '', '网站来源 · ' + array(row.sources).length));
      for (const source of array(row.sources)) body.append(sourceCard(source));
    }
    if (L.sha(row.id) && !row.missing) {
      api.call('preview', {id: row.id, large:true}).then(data => {
        const src = L.previewUrl(data?.image);
        if (src && current() && dialog.open) showImage(preview, src, '模型预览');
      }).catch(() => { if (current()) preview.append(hint('本地预览暂不可用')); });
    }
    dialog.showModal();
    dialog.scrollTop = 0;
  }

  const selectedLens=new Set();
  async function readLens(files){
    const current=next('lens');
    selectedLens.clear();$('lensRows').replaceChildren();$('queries').hidden=true;$('lensInfo').textContent='';
    check(files.length<=32,'每次最多选择 32 个文件');
    const rows=[], errors=[];
    const scan=body=>BridgeSDK.api('/api/intake/scan',{method:'POST',body:JSON.stringify(body)});
    for(const file of files){
      $('lensInfo').textContent='正在读取 '+file.name;
      try{
        const found=await L.lensFile(file,scan);
        if(!found.length)errors.push(file.name+' · 未识别到 LoRA');
        rows.push(...found);
      }catch(e){errors.push(file.name+' · '+(e instanceof SyntaxError?'JSON 格式错误':e.message));}
      if(!current())return;
    }
    const conflicts=L.lensConflicts(rows);
    $('lensInfo').textContent=[rows.length+' 条候选 · '+conflicts.size+' 组同名待核对',...errors].join('\n');
    for(const row of rows){
      const box=node('label','box'), mark=node('input');mark.type='checkbox';
      const conflict=conflicts.has(L.stem(row.name));
      mark.checked=!conflict;
      if(mark.checked)selectedLens.add(row);
      on(mark,'change',()=>{
        if(mark.checked)selectedLens.add(row);else selectedLens.delete(row);
        $('queries').hidden=true;
      });
      box.append(mark,node('strong',conflict?'warn':'',(conflict?'同名待核对 · ':'')+row.name),
        hint([row.origin,'MODEL '+(row.model??'—'),'CLIP '+(row.clip??'—'),row.hash,...array(row.words)].filter(Boolean).join(' · ')));
      $('lensRows').append(box);
    }
  }
  click('copyQuery',async()=>{
    check(selectedLens.size,'请先勾选候选');
    const text=[...new Set([...selectedLens].map(row=>row.hash||row.name))].join('\n');
    try{await navigator.clipboard.writeText(text);toast('已复制查询');}
    catch{$('queries').hidden=false;$('queries').value=text;$('queries').select();}
  });
  click('saveLens',()=>{
    check(selectedLens.size,'请先勾选候选');
    download('lora-lens.json',JSON.stringify({items:[...selectedLens]},null,2));
  });

  function lab(data) {
    check(embedded, '请从工作台打开 LoRA 中心');
    window.parent.postMessage({type:'bridge.lora.lab', ...data}, location.origin);
  }
  async function bases(target, offset=0, snapshot='') {
    const current=next('base'), dialog=$('baselines');
    if(!dialog.open)dialog.showModal();
    $('baseInfo').textContent='正在检索图库…';
    $('baseRows').replaceChildren();$('basePager').replaceChildren();
    const combo=Array.isArray(target);
    const names=combo?target.map(x=>x.name.split('/').pop()):[target.split('/').pop()];
    const query=new URLSearchParams({kind:'image',offset,limit:12,snapshot});
    if(combo)query.set('members',JSON.stringify(names));
    else query.set('lora',names[0]);
    const result=await BridgeSDK.api('/api/gallery/list?'+query);
    if(!current()||!dialog.open)return;
    $('baseInfo').textContent=names.join(' → ')+' · '+result.count+' 张文件名匹配候选，点图核对原始参数、模型路径和当前工作流';
    if(result.pending)$('baseInfo').append(button('继续索引 · '+result.pending,()=>bases(target)));
    for(const {scope,relative,version,name,thumb,loras} of result.items){
      const b=button(name,()=>lab({source:{scope,relative,version,
        target:combo?'':target,members:combo?target.map(x=>x.name):null}}));
      if(combo)b.append(hint(L.variant(target,loras)),hint(loras.map(x=>x.name+' '+
        (x.model_weight??'?')+'/'+(x.clip_weight??'?')).join(' → ')));
      const image=node('img');image.src=thumb;image.alt='';b.prepend(image);$('baseRows').append(b);
    }
    pager($('basePager'),offset,12,result.count,n=>bases(target,n,result.snapshot));
  }
  function openRecords(q, match) {
    $('recordQuery').value=q;$('sameStack').checked=match;$('starred').checked=false;
    return page('archive');
  }
  on(window,'message',e=>{
    if(embedded&&e.origin===location.origin&&e.source===parent&&e.data?.type==='bridge.lora.archive')
      return openRecords('',false);
  });
  click('matches',()=>openRecords('',true));
  click('history',()=>{
    const active=state.stack.filter(x=>x.active).map(x=>({...x}));
    L.stackPayload(active);
    check(active.length<=32,'图库最多识别 32 个 LoRA');
    return bases(active);
  });
  on($('recordForm'),'submit',()=>records());
  async function records(offset=0) {
    const current=next('archive'), rows=$('recordRows'), chosen=new Set();
    rows.replaceChildren();$('recordPager').replaceChildren();$('recordInfo').textContent='';
    $('reopen').disabled=true;
    const p={q:$('recordQuery').value.trim(),favorite:$('starred').checked,offset};
    if($('sameStack').checked){
      const active=state.stack.filter(x=>x.active);
      L.stackPayload(active);
      p.recipe=active.map(({name,strength,clipStrength})=>({name,strength,clipStrength}));
    }
    const data=await api.call('records',p);
    if(!current())return;
    const stats=data.stats.map(s=>s.scene+' · '+s.effect+' '+s.count+'/'+s.total);
    $('recordInfo').textContent=[data.total+' 条实测'+(p.recipe?' · 统计仅含当前筛选中同序、同权重且已标注场景与效果的记录':''),...stats].join('\n');
    for(const item of data.items){
      const r=item.record, box=node('article','box'), mark=node('input');mark.type='checkbox';
      const title=node('label');title.append(mark,(r.star?'★ ':'')+(p.recipe?(item.exact?'原配方 · ':'变体 · '):'')+r.label+' · '+r.workflow+' · '+r.seed);
      on(mark,'change',()=>{
        if(mark.checked)chosen.add(item);else chosen.delete(item);
        $('reopen').disabled=!chosen.size;
      });
      box.append(title,hint(r.recipe.map(x=>x.name+' '+x.strength+'/'+x.clipStrength).join(' → ')),
        node('p','',[r.scene,...r.effects,r.summary].filter(Boolean).join(' · ')),hint('任务 '+r.job));
      rows.append(box);
    }
    $('reopen').onclick=()=>lab({rows:[...chosen],instance:data.instance});
    pager($('recordPager'),offset,20,data.total,records);
  }

  // Stack edits stay in this document. resolve is mandatory before any handoff.
  function append(items) {
    check(!state.sending, '正在发送，请稍候');
    L.stackPayload([...state.stack, ...items]);
    state.stack.push(...items);
    drawStack();
    toast(`已加入 ${items.length} 项`);
  }
  function addLocal(rows) {
    const seen = new Set(state.stack.map(item => item.id));
    const items = [];
    for (const row of rows) {
      if (seen.has(row.id)) continue;
      items.push(L.localItem(row));
      seen.add(row.id);
    }
    if (items.length) append(items); else toast('所选模型已在组合栈中');
  }
  function stackCover(row) {
    const cover = button('暂无预览', () => showDetail({...row, rel:row.rel || row.name}, true), 'cover');
    cover.title = '查看模型详情';
    if (L.sha(row.id)) {
      cover.dataset.preview = row.id;
      observer.observe(cover);
    }
    return cover;
  }
  function drawStack() {
    const box = $('stackRows'), rows = state.stack;
    $('stackCount').textContent = rows.length;
    $('jumpStack').textContent = '组合栈 · ' + rows.length;
    $('copyText').hidden = true;
    $('bridgeControls').hidden = !embedded;
    if (!embedded) $('sendHint').textContent = '独立页面可复制或导出组合。在工作台内打开即可发送草稿。';
    const locked = !!state.sending;
    for (const key of ['clear', 'send', 'sendWorkflow', 'sendStack', 'copy', 'export']) $(key).disabled = !rows.length || locked;
    $('sendMode').disabled = locked;
    box.replaceChildren();
    if (!rows.length) box.append(empty('组合栈还是空的', '在模型库点加号，或多选后一次加入。'));
    rows.forEach((row, i) => {
      const item = node('div', 'stack-row'), top = node('div', 'row');
      const title = node('label', 'name grow'), active = node('input');
      active.type = 'checkbox';
      active.checked = row.active;
      active.disabled = locked;
      title.title = row.name;
      title.append(active, row.name);
      on(active, 'change', () => { row.active = active.checked; $('copyText').hidden = true; });
      top.append(stackCover(row), title);
      for (const [delta, symbol, name] of [[-1, '↑', '上移'], [1, '↓', '下移'], [0, '×', '移除']]) {
        const b = button(symbol, () => {
          rows.splice(i, 1);
          if (delta) rows.splice(i + delta, 0, row);
          drawStack();
        }, 'quiet');
        b.disabled = locked || i + delta < 0 || i + delta >= rows.length;
        b.title = name;
        b.setAttribute('aria-label', name + row.name);
        top.append(b);
      }
      const weights = node('div', 'row weights');
      for (const [key, label] of [['strength', 'Model'], ['clipStrength', 'CLIP']]) {
        const field = node('label', '', label), input = node('input');
        input.type = 'number';
        input.step = 'any';
        input.required = true;
        input.value = Number.isFinite(row[key]) ? row[key] : '';
        input.disabled = locked;
        on(input, 'input', () => { row[key] = input.valueAsNumber; $('copyText').hidden = true; });
        field.append(input);
        weights.append(field);
      }
      item.append(top, weights);
      box.append(item);
    });
  }
  click('clear', () => {
    if (confirm('清空当前组合栈？不影响模型库或工作流。')) { state.stack = []; drawStack(); }
  });
  click('copy', async () => {
    const json = L.exportStack(state.stack);
    try { await navigator.clipboard.writeText(json); toast('已复制组合 JSON'); }
    catch { $('copyText').hidden = false; $('copyText').value = json; $('copyText').select(); toast('请手动复制选中内容'); }
  });
  function download(name, json) {
    const a = node('a');
    a.download = name;
    a.href = URL.createObjectURL(new Blob([json], {type: 'application/json'}));
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
  click('export', () => download('lora-stack.json', L.exportStack(state.stack)));
  click('sendWorkflow', async () => {
    if (!embedded || state.sending) return;
    const send = parent.beginWorkflowStyle?.(document);
    check(send, '请在工作台中重新打开 LoRA 中心');
    const sent = L.stackPayload(state.stack);
    state.sending = new AbortController();
    drawStack();
    $('sendHint').textContent = '正在核对本地模型…';
    try {
      const result = await api.call('resolve', {items:sent});
      if (!state.sending.signal.aborted) send({items:L.resolveResult(result, sent), mode:$('sendMode').value});
    } catch (e) { $('sendHint').textContent = e.message; throw e; }
    finally { state.sending = null; drawStack(); }
  });
  const handoff = L.bridge(window);
  click('send', async () => {
    const mode = $('sendMode').value;
    if (!embedded || state.sending) return;
    L.stackPayload(state.stack);
    if (mode === 'replace' && !confirm('替换创作台草稿中的整个 LoRA 栈？不修改工作流默认值。')) return;
    state.sending = new AbortController();
    drawStack();
    $('sendHint').textContent = '正在核对本地模型和当前工作流…';
    try {
      await handoff(api, state.stack, mode, state.sending.signal);
      $('sendHint').textContent = '已填入草稿，可撤回。未排队，请在创作台预检。';
    } catch (e) { $('sendHint').textContent = e.message; throw e; }
    finally { state.sending = null; drawStack(); }
  });
  on(window, 'pagehide', () => state.sending?.abort());

  let nodeItems = [];
  async function openNodes(rows) {
    const active = rows.filter(item => item.active);
    nodeItems = L.stackPayload(active);
    $('nodeFiles').textContent = active.map(item => item.name).join(' · ');
    $('nodeMode').value = 'append';
    $('nodeDialog').showModal();
    await loadNodes();
  }
  async function loadNodes() {
    const current = next('nodes');
    $('targetNode').replaceChildren();
    $('loadNodes').disabled = $('confirmNode').disabled = true;
    $('nodeInfo').textContent = '正在读取 ComfyUI 当前工作流…';
    try {
      const result = await api.run('nodes');
      if (!current() || !$('nodeDialog').open) return;
      const targets = array(result.items);
      $('targetNode').replaceChildren(...targets.map(item => new Option(item.label, item.target)));
      $('confirmNode').disabled = !targets.length;
      $('nodeInfo').textContent = targets.length ? '仅发送已启用项。管理器合并同名项时可能沿用节点中的权重和启用状态。' : '请在 ComfyUI 打开含可用 LoRA Manager 节点的工作流。';
    } catch (error) {
      if (current()) $('nodeInfo').textContent = error.message;
    } finally {
      if (current()) $('loadNodes').disabled = false;
    }
  }
  click('sendStack', () => openNodes(state.stack));
  click('loadNodes', loadNodes);
  on($('nodeDialog'), 'cancel', event => { if ($('closeNode').disabled) event.preventDefault(); });
  click('confirmNode', async () => {
    const target = $('targetNode').value, mode = $('nodeMode').value;
    if (!target || $('confirmNode').disabled) return;
    if (mode === 'replace' && !confirm('替换所选节点的全部 LoRA？')) return;
    $('confirmNode').disabled = true;
    const controls = ['closeNode', 'loadNodes', 'nodeMode', 'targetNode'];
    for (const id of controls) $(id).disabled = true;
    $('nodeInfo').textContent = '正在核对模型与节点…';
    try {
      const result = await api.run('send-node', {items:nodeItems, target, mode, confirm:true});
      check(result.sent, '未收到管理器回执');
      $('nodeDialog').close();
      toast('管理器已接收，请在 ComfyUI 核对节点');
    } catch (error) {
      $('nodeInfo').textContent = error.message + ' 请在 ComfyUI 核实后刷新节点。';
    } finally {
      for (const id of controls) $(id).disabled = false;
    }
  });

  // Picker is local-only, including when the library view is set to manager.
  let pickAction;
  function pick(title, query, callback) {
    $('pickTitle').textContent = title;
    $('pickQ').value = query;
    pickAction = callback;
    $('picker').showModal();
    loadPicker(0);
  }
  async function loadPicker(offset) {
    const current = next('picker'), box = $('pickRows');
    box.replaceChildren(hint('正在查找…'));
    $('pickPager').replaceChildren();
    const limit = 12;
    try {
      const data = await api.call('list', L.listQuery({q: $('pickQ').value, mode: 'local'}, offset, limit));
      if (!current() || !$('picker').open) return;
      box.replaceChildren();
      for (const row of array(data.items)) {
        const card = node('div', 'model'), name = node('div', 'grow');
        name.append(node('h3', '', row.name), node('div', 'path', row.rel), node('code', '', row.id));
        const choose = button(row.missing ? '失联' : '选择', () => {
          $('picker').close();
          return pickAction(row);
        });
        choose.disabled = !selectable(row);
        card.append(name, choose);
        box.append(card);
      }
      if (!box.childElementCount) box.append(hint('没有候选，请更换关键词或刷新模型库。'));
      pager($('pickPager'), offset, limit, data.total, loadPicker);
    } catch (e) { if (current()) box.replaceChildren(hint(e.message)); }
  }
  on($('pickForm'), 'submit', () => loadPicker(0));

  // Style groups are separate choices; never drop unresolved or disabled members.
  function styleCard(style, i) {
    const card = button('', () => {
      $('styleId').value = String(i);
      $('groups').scrollIntoView({block: 'start'});
      return loadGroup();
    }, 'style-card');
    const cover = node('span', 'cover', '暂无预览');
    if (style.preview) {
      const query = new URLSearchParams({id: style.id, scope: style.scope});
      showImage(cover, '/api/intake/assets/preview?' + query);
    }
    card.append(cover, node('strong', '', style.title));
    card.setAttribute('aria-pressed', 'false');
    return card;
  }
  async function loadStyles(offset) {
    const current = next('styles'), limit = 25;
    next('style');
    state.styleOffset = offset;
    state.styles = [];
    $('styleId').replaceChildren();
    $('stylePager').replaceChildren();
    $('styleCards').replaceChildren();
    $('groups').replaceChildren(hint('读取画风中…'));
    try {
      const data = await api.call('styles', {offset, limit});
      if (!current()) return;
      state.styles = array(data.items);
      $('styleId').replaceChildren(new Option('请选择画风', ''), ...state.styles.map((s, i) => new Option(s.title || `画风 #${s.id}`, String(i))));
      $('styleCards').replaceChildren(...state.styles.map(styleCard));
      pager($('stylePager'), offset, limit, data.total, loadStyles);
      $('groups').replaceChildren(state.styles.length ? hint('选择画风后查看分组和权重。') : empty('还没有画风', '先在图片入库中保存一份画风。'));
    } catch (e) { if (current()) $('groups').replaceChildren(empty('画风暂不可用', e.message + ' · 请检查图片入库插件。模型库仍可独立使用。')); }
  }
  async function loadGroup() {
    const current = next('style'), chosen = state.styles[$('styleId').value];
    for (const [i, card] of [...$('styleCards').children].entries()) {
      card.setAttribute('aria-pressed', String(chosen === state.styles[i]));
    }
    const box = $('groups');
    box.replaceChildren();
    if (!chosen) return;
    const {id: asset_id, scope} = chosen;
    box.append(hint('核对本地模型中…'));
    try {
      const data = await api.call('style', {asset_id, scope});
      if (!current()) return;
      const groups = array(data.groups);
      box.replaceChildren();
      if (!groups.length) box.append(empty('没有 LoRA 分组', '请换一份包含 LoRA 的画风。'));
      if (groups.length > 1) box.append(hint('有多个分组，请分别核对并选择要加入的一组。'));
      groups.forEach((group, index) => {
        const card = node('div', 'style-group');
        card.append(node('h3', '', `分组 ${index + 1} · ${group.stage || '未命名阶段'}`));
        for (const item of array(group.items)) {
          const row = node('div', 'style-item'), main = node('div', 'grow');
          main.append(node('strong', '', item.name), hint(`Model ${item.model_weight ?? 1} · CLIP ${item.clip_weight ?? item.model_weight ?? 1} · ${item.active === false ? '停用' : '启用'}`));
          if (item.error || !L.sha(item.id) || !L.relative(item.rel)) main.append(node('p', 'warn', item.error?.message || item.error || '需要手动匹配'));
          else main.append(node('span', 'path', item.rel));
          row.append(stackCover(item), main, button('手工映射', () => pick('映射 · ' + item.name, '', async target => {
            check(current(), '画风已切换，请重新选择');
            if (!confirm(`为画风「${chosen.title || asset_id}」保存映射？\n${item.name} → ${target.rel}\nSHA-256: ${target.id}`)) return;
            await api.call('bind', {asset_id, scope, name: item.name, id: target.id, confirm: true});
            if (current()) await loadGroup();
            toast('已保存映射');
          })));
          card.append(row);
        }
        const add = button('整组加入组合栈', () => append(L.fromGroup(group)), 'accent');
        try { L.fromGroup(group); }
        catch (e) { add.disabled = true; card.append(hint(e.message)); }
        card.append(add);
        box.append(card);
      });
    } catch (e) { if (current()) box.replaceChildren(empty('读取画风失败', e.message)); }
  }
  click('readStyles', () => loadStyles(state.styleOffset));
  on($('styleId'), 'change', loadGroup);

  // External searches are user initiated. Linking is a separate confirmed operation.
  click('pickTarget', () => pick('选择关联目标', '', row => { state.target = row; drawTarget(); }));
  let linking = false;
  async function associate(provider, url) {
    const target = state.target;
    check(!linking && target && L.sha(target.id) && !target.missing, '请先选择有效的本地模型，并等待上一项关联完成');
    const body = {id: target.id, provider, confirm: true};
    if (provider !== 'civitai') {
      body.url = L.https(url);
      check(body.url, '请输入不含凭据的 HTTPS 原页链接');
      if (provider === 'huggingface') check(new URL(body.url).hostname === 'huggingface.co', '请输入 huggingface.co 模型仓库链接');
    }
    const method = provider === 'manual' ? '仅标记手工来源，不核对文件' : '按文件 SHA-256 核对后关联';
    if (!confirm(`${method}？\n${target.rel}\n${provider} ${body.url || ''}`)) return;
    linking = true;
    const note = node('p', 'hint', '正在关联来源…');
    $('target').append(note);
    try {
      await api.run('link', body);
      toast('来源关联完成，请在本地详情查看');
      await list(state.offset);
    } finally { linking = false; note.remove(); }
  }
  function drawTarget() {
    const box = $('target'), row = state.target;
    box.className = 'box flow';
    box.replaceChildren();
    if (!row) { box.append(hint('选择本地模型后，可按散列核对 Civitai 或 Hugging Face 版本，也可以手工标记链接。')); return; }
    const url = field('Hugging Face 模型页或其他站点 HTTPS 链接', '', 1500);
    const actions = node('div', 'row');
    actions.append(button('按散列核对 Civitai', () => associate('civitai')),
      button('核对 HF 仓库', () => associate('huggingface', url.input.value.trim())),
      button('手工关联', () => associate('manual', url.input.value.trim())));
    box.append(node('strong', '', row.rel), node('code', 'path', row.id), url.box, actions);
  }
  on($('provider'), 'change', () => {
    $('templateField').hidden = $('provider').value !== 'custom';
    $('siteResults').replaceChildren();
    next('search');
  });
  on($('siteForm'), 'submit', () => {
    const provider = $('provider').value, q = $('siteQ').value.trim();
    check(q, '请输入检索词');
    if (provider === 'custom') {
      const url = L.searchUrl($('template').value.trim(), q);
      if (window.BridgeSDK && window.BridgeSDK.safeOpen) {
        window.BridgeSDK.safeOpen(url, {allowExternal: true});
      } else {
        window.open(url, '_blank', 'noopener,noreferrer');
      }
      $('siteResults').replaceChildren(link(url, '在新窗口打开检索结果 ↗'));
      return;
    }
    return busy($('searchSite'), '检索中…', async () => {
      const current = next('search'), box = $('siteResults');
      box.replaceChildren(hint('正在向所选站点查询…'));
      try {
        const data = await api.run('search', {provider, q});
        if (!current()) return;
        box.replaceChildren();
        for (const hit of array(data?.items)) {
          const card = node('article', 'site-result flow');
          card.append(sourceCard(hit));
          const actions = node('div', 'row');
          if (provider === 'huggingface') actions.append(button('核对并关联', () => associate(provider, hit.url)));
          if (L.https(hit.url)) actions.append(button('手工关联此页', () => associate('manual', hit.url)));
          card.append(actions);
          box.append(card);
        }
        if (!box.childElementCount) box.append(empty('没有检索结果', '试试其他名称或站点。'));
      } catch (e) { if (current()) box.replaceChildren(empty('检索未完成', e.message)); }
    });
  });

  // Native manager is a separate, explicitly opened origin, never a script provider.
  function managerReady() {
    const m = state.status?.manager;
    return !state.stale && m?.ready === true && !!m.snapshot;
  }
  function nativeUrl() { return L.managerUrl(state.status?.manager?.url, location.origin); }
  function canEmbed() {
    const m = state.status?.manager;
    return 'credentialless' in HTMLIFrameElement.prototype && !!nativeUrl() && managerReady() && m.embed === true && state.synced === m.snapshot;
  }
  function closeFrame() {
    $('frameHost').replaceChildren();
    $('embed').textContent = '内嵌原生页面';
    $('reloadFrame').hidden = true;
  }
  function openFrame() {
    check(canEmbed(), '请先同步并确认管理器支持内嵌');
    const frame = node('iframe');
    frame.title = 'LoRA 管理器原生页面';
    // An opaque sandbox origin breaks the manager's own module and API requests.
    // Keep a fresh credentialless partition, only for the verified other port.
    frame.credentialless = true;
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
    frame.referrerPolicy = 'no-referrer';
    frame.src = nativeUrl();
    $('frameHost').replaceChildren(node('p', 'frame-note', '原生页面独立运行。若无法显示，请使用新窗口；页面加载不代表同步成功。'), frame);
    $('embed').textContent = '关闭内嵌页';
    $('reloadFrame').hidden = false;
  }
  function drawManager() {
    const m = state.status?.manager, url = nativeUrl(), ready = managerReady();
    $('nativeLink').hidden = !url;
    if (url) $('nativeLink').href = url; else $('nativeLink').removeAttribute('href');
    $('sync').disabled = state.managing || !url;
    $('rebuild').disabled = state.managing || !ready || !url;
    $('browseManager').disabled = !ready || state.managing;
    $('managerSummary').textContent = ready ? `可用快照 · ${m.total ?? 0} 项` : state.stale ? '快照已失效' : url ? '等待同步' : '管理器不可用';
    $('managerHint').textContent = !url ? '未配置可用的独立回环地址或管理器已关闭。本地管理不受影响。' :
      ready ? '按清单匹配本地文件，数据以最近一次同步为准。' : '同步只读取上游清单，不启动或重启 ComfyUI。';
    $('embedTools').hidden = !canEmbed();
    if (!canEmbed()) closeFrame();
    paintModes();
  }
  function invalidateManager() {
    state.stale = true;
    state.synced = '';
    drawManager();
  }
  async function status() {
    const current = next('status');
    const data = await api.call('status');
    if (!current()) return;
    check(typeof data?.configured === 'boolean' && data.manager, '本地状态响应不完整');
    if (state.status?.manager?.url !== data.manager.url || state.status?.manager?.snapshot !== data.manager.snapshot) {
      state.synced = '';
      closeFrame();
    }
    if (state.status?.manager?.ready && !data.manager.ready) state.stale = true;
    if (data.manager.ready && !state.managing) state.stale = false;
    state.status = data;
    $('notice').hidden = true;
    $('connection').textContent = data.configured ? '本机模型目录' : '独立模型库 · 尚未接入 ComfyUI';
    $('destination').textContent = data.configured ? '安装到服务端配置的模型目录。' : '安装到本实例独立模型库，尚未接入 ComfyUI。';
    if (!data.configured) {
      $('notice').textContent = '尚未接入 ComfyUI，当前使用本实例独立模型库。';
      $('notice').hidden = false;
    }
    drawManager();
  }
  async function refresh(local = false) {
    try { await status(); }
    catch (e) {
      state.status = null;
      invalidateManager();
      $('connection').textContent = '状态读取失败';
      $('notice').textContent = e.message;
      $('notice').hidden = false;
      if (e.code === 'forbidden' || e.code === 'unauthorized') {
        nextScan = Infinity;
        return;
      }
    }
    if (local) { state.mode = 'local'; await reset(); }
    else await list(state.offset);
    if (state.page === 'styles') await loadStyles(state.styleOffset);
    if (state.page === 'sites') drawTarget();
  }
  click('embed', () => $('frameHost').childElementCount ? closeFrame() : openFrame());
  click('reloadFrame', openFrame);
  click('browseManager', () => { page('library'); return mode('manager'); });
  click('sync', async () => {
    if (state.managing || !nativeUrl()) return;
    state.managing = true;
    invalidateManager();
    $('sync').textContent = '正在同步…';
    let outcome;
    try {
      await api.run('sync');
      await status();
      check(state.status?.manager?.ready && state.status.manager.snapshot, '未取得有效快照，请核对管理器状态');
      state.stale = false;
      state.synced = state.status.manager.snapshot;
      await list();
      outcome = canEmbed() ? '已同步清单。可在下方打开内嵌页，或使用新窗口。' : '已同步清单。当前浏览器或上游不支持独立内嵌，请使用新窗口。';
    } catch (e) {
      outcome = e.message + ' · 本地资料保留，请手动重新同步。';
      await list();
    } finally {
      state.managing = false;
      $('sync').textContent = '同步清单';
      drawManager();
      if (outcome) $('managerHint').textContent = outcome;
    }
  });
  async function writeManager(action, row) {
    check(managerReady() && nativeUrl() && !state.managing, '请先同步管理器清单');
    const body = L.managerAction(state.status.manager, action, row);
    const question = action === 'scan' ? '请求管理器完整重建上游索引？这可能耗时较长。' :
      action === 'favorite' ? `将「${row.rel}」的上游收藏设为${row.favorite ? '已收藏' : '未收藏'}？` : `按已核对的 Civitai 版本重新关联「${row.rel}」？`;
    if (!confirm(question)) return;
    if ($('detail').open) $('detail').close();
    state.managing = true;
    invalidateManager();
    page('manager');
    $('managerHint').textContent = '等待管理器返回操作结果…';
    let message;
    try {
      await api.run('manager', body);
      message = '操作已返回成功，请重新同步核实上游状态。';
    } catch (e) { message = `${e.message} · 未自动重试。请重新同步核实结果。`; }
    finally {
      state.managing = false;
      drawManager();
      await list(state.offset);
      $('managerHint').textContent = message;
    }
  }
  click('rebuild', () => writeManager('scan'));

  // One staged file per panel. Cancel waits for the current chunk, never repeats install.
  function uploadControls() {
    const s = state.session;
    const locked = !!(s?.stopping || s?.installing);
    $('file').disabled = !!s;
    $('stop').disabled = $('cancel').disabled = locked;
    $('commit').disabled = !s?.result || locked || s.lookup || s.submitted;
    $('folder').disabled = !s?.result || locked || s.submitted || s.result.duplicate;
    $('lookup').disabled = locked || !!s?.lookup || !!s?.submitted;
  }
  function fileDrop(input, choose) {
    const area=input.closest('.drop');
    on(input, 'change', () => choose([...input.files]));
    for (const event of ['dragover', 'dragleave', 'drop']) on(area, event, e => {
      e.preventDefault();
      area.classList.toggle('drag', event === 'dragover');
      if (event === 'drop') {
        input.value = '';
        return choose([...e.dataTransfer.files]);
      }
    });
  }
  fileDrop($('lensFiles'), readLens);
  on($('file'), 'change', () => { if ($('file').files.length) return chooseFile([...$('file').files]); });
  on(window, 'message', event => {
    if (!embedded || event.source !== window.parent || event.origin !== location.origin ||
        event.data?.type !== 'bridge.lora.install' || !(event.data.file instanceof File)) return;
    return chooseFile([event.data.file]);
  });
  on(window, 'dragover', event => {
    if (event.dataTransfer?.types.includes('Files')) event.preventDefault();
  });
  on(window, 'drop', event => {
    if (event.defaultPrevented) return;
    const files = Array.from(event.dataTransfer?.files || []);
    if (!files.some(file => /\.safetensors$/i.test(file.name))) return;
    event.preventDefault();
    return chooseFile(files);
  });
  on($('folder'), 'input', () => { if (state.session) state.session.manual = true; });
  function displayInstall(s, match) {
    const data = s.result, source = match?.source;
    const base = source?.base_model || data.base_model || '未识别，请核对目标目录';
    s.ticket = match?.ticket || '';
    const words = source?.words?.length ? source.words : array(data.words);
    if (!s.manual) $('folder').value = match?.folder ?? data.folder ?? '';
    $('modelInfo').replaceChildren(info([['模型', source?.title || data.model_name], ['底模', base],
      ['触发词', words.join(', ')], ['标签', array(source?.tags).join(' · ')]]));
    if (source) $('modelInfo').append(link(source.url, '在 Civitai 查看匹配版本 ↗'));
    const image = L.previewUrl(match?.image);
    if (image) showImage($('installCover'), image, 'Civitai 预览');
    else $('installCover').textContent = '暂无预览';
    uploadControls();
  }
  async function lookup(s) {
    if (!s?.result || s.lookup || s.submitted || s.stopping) return;
    s.lookup = true;
    $('lookup').hidden = true;
    $('lookupInfo').textContent = '正在按 SHA-256 匹配 Civitai 版本和封面…';
    uploadControls();
    try {
      const match = await api.run('enrich', {upload:s.upload, id:s.result.id}, s.controller.signal);
      if (s !== state.session || s.stopping) return;
      displayInstall(s, match);
      $('lookupInfo').textContent = match.warning || 'Civitai 版本与文件哈希一致';
      $('lookup').hidden = !match.warning;
    } catch (e) {
      if (s !== state.session || s.stopping) return;
      displayInstall(s);
      $('lookupInfo').textContent = e.message + ' 可按本机信息安装。';
      $('lookup').hidden = false;
    } finally {
      s.lookup = false;
      uploadControls();
    }
  }
  click('lookup', () => lookup(state.session));
  async function chooseFile(files) {
    check(!state.session, '请先取消或完成当前暂存');
    check(files.length === 1, '一次只能选择一个文件');
    const file = files[0];
    $('file').value = '';
    L.validateFile(file);
    const s = state.session = {controller:new AbortController()};
    $('fileInfo').textContent = file.name + ' · ' + size(file.size);
    $('installCover').textContent = '暂无预览';
    $('folder').value = '';
    $('modelInfo').replaceChildren();
    $('lookup').hidden = true;
    $('lookupInfo').textContent = '本机校验后，使用文件 SHA-256 匹配 Civitai。';
    $('progress').value = 0;
    $('progress').hidden = false;
    $('uploadInfo').textContent = '正在建立本机暂存…';
    $('commit').textContent = '确认安装';
    uploadControls();
    $('installDialog').showModal();
    try {
      s.work = L.stageFile(api, file, s, (done, total) => {
        $('progress').value = done / total;
        if (!s.stopping) $('uploadInfo').textContent = done === total ? '正在校验文件…' : '已暂存 ' + size(done) + ' / ' + size(total);
      });
      s.result = await s.work;
      if (s.stopping) return;
      const {id, duplicate, folders} = s.result;
      $('progress').hidden = true;
      $('uploadInfo').textContent = 'SHA-256 · ' + id;
      $('folders').replaceChildren(...array(folders).map(name => new Option(name, name)));
      displayInstall(s);
      if (duplicate) {
        $('commit').textContent = '复用已有模型';
        $('lookupInfo').textContent = '发现相同内容，确认后将复核并定位已有模型。';
      } else await lookup(s);
    } catch (error) {
      if (!s.stopping) {
        $('uploadInfo').textContent = error.message;
        $('lookupInfo').textContent = '请关闭弹窗后重新选择文件。';
      }
    } finally { uploadControls(); }
  }
  function release() {
    state.session = null;
    $('installDialog').close();
    uploadControls();
  }
  async function cancelInstall() {
    const s = state.session;
    if (!s || s.stopping || s.installing) return;
    s.stopping = true;
    s.controller.abort();
    uploadControls();
    $('uploadInfo').textContent = '正在停止暂存…';
    await s.work.catch(() => {});
    try {
      if (s.upload) await api.call('cancel', {upload:s.upload});
    } finally { release(); }
  }
  click('cancel', cancelInstall);
  click('stop', cancelInstall);
  on($('installDialog'), 'cancel', e => { e.preventDefault(); return cancelInstall(); });
  click('commit', async () => {
    const s = state.session, folder = $('folder').value.trim();
    if (!s?.result || s.stopping || s.lookup || s.submitted) return;
    check(!folder || L.relative(folder), '请输入安全的相对子目录，层级间使用 /');
    const id = s.result.id;
    s.installing = s.submitted = true;
    uploadControls();
    $('uploadInfo').textContent = '安装中，请勿重复提交…';
    try {
      const installed = await api.run('install', {upload:s.upload, id, folder, confirm:true, ticket:s.ticket});
      release();
      const warnings = array(installed.warnings);
      toast([(installed.duplicate ? '已复用 ' : '已安装 ') + installed.rel, ...warnings].join(' · '), !!warnings.length);
      page('library');
      await refresh(true);
      if (installed.duplicate || !state.rows.some(row => row.id === id)) {
        $('q').value = id;
        await list();
      }
    } catch (error) {
      if (state.session !== s) throw error;
      s.installing = false;
      if (['busy', 'bad_param'].includes(error.code)) {
        s.submitted = false;
        $('uploadInfo').textContent = error.message + ' 请核对目标目录后重试。';
      } else {
        $('uploadInfo').textContent = error.message + ' 请刷新索引核实后再试。';
      }
      uploadControls();
    }
  });

  drawStack();
  drawManager();
  uploadControls();
  refresh().then(() => {
    ready = true;
    window.BridgeSDK.createPoller(() => updateLibrary(true), {interval: scanInterval});
  }).catch(report);
})();
