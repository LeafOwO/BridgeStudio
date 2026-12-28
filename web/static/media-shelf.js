/* Main gallery. All reads and writes go through the host, never through a library path. */
(function (win, doc) {
  'use strict';
  const el = id => doc.getElementById(id);
  const tab = el('tab-gal'), grid = el('gal'), box = el('shelfLightbox');
  if (!tab || !grid || !box) return;
  const base = '/api/gallery/', limit = 48, maxBatch = 100;
  const key = item => JSON.stringify([item.scope, item.relative, item.trash_id ?? null]);
  const ref = ({scope, relative, version, trash_id}) => ({scope, relative, version,
    ...(trash_id != null ? {trash_id} : {})});
  const versioned = item => item.kind !== 'json' && !item.external && !!item.scope && !!item.relative &&
    item.version != null && item.version !== '';
  const read = (name, args, signal) => api(base + name + (args ? '?' + new URLSearchParams(args) : ''),
    {cache:'no-store', signal});
  const selected = new Map(), errors = new Map(), cards = new Map();
  let rows = [], sources = [], count = 0, offset = 0, more = false, trash = false;
  let initialized = false, legacy = false, first = true, annotations = false;
  let listRequest, detailRequest, busy = false, refreshDue = false, filterKey = '', snapshot = '';
  let session, current, preview, zoom = 1, tagTimer, confirmState = null;
  const FALLBACK_SHORTCUTS = {Numpad4: 'prev', Numpad6: 'next', Numpad8: 'zoomIn', Numpad2: 'zoomOut', Delete: 'delete'};
  function shortcutAction(event) {
    const api = win.GalleryShortcuts;
    if (api && typeof api.actionForEvent === 'function') return api.actionForEvent(event);
    if (event.ctrlKey || event.altKey || event.metaKey) return '';
    const code = event.code || (typeof event.key === 'string' ? event.key : '');
    return FALLBACK_SHORTCUTS[code] || '';
  }
  function shortcutLabel(id) {
    const api = win.GalleryShortcuts;
    if (api && typeof api.displayFor === 'function') {
      const text = api.displayFor(id);
      return text === '未设置' ? '' : text;
    }
    return {prev: '小键盘 ←', next: '小键盘 →', zoomIn: '小键盘 ↑', zoomOut: '小键盘 ↓', delete: 'Delete'}[id] || '';
  }
  function applyShortcutTitles() {
    for (const [id, action, base] of [
      ['shelfPrev', 'prev', '上一项'], ['shelfNext', 'next', '下一项'],
      ['shelfZoomIn', 'zoomIn', '放大'], ['shelfZoomOut', 'zoomOut', '缩小'],
      ['shelfZoomReset', 'zoomReset', '适应窗口'], ['shelfDetailRecycle', 'delete', '移入回收站'],
    ]) {
      const node = el(id), key = shortcutLabel(action);
      if (node) node.title = key ? `${base}（${key}）` : base;
    }
  }
  function confirmParts() {
    return {box: el('shelfConfirm'), text: el('shelfConfirmText'), ok: el('shelfConfirmOk'), cancel: el('shelfConfirmCancel')};
  }
  function closeConfirm(accepted) {
    if (!confirmState) return;
    const pending = confirmState; confirmState = null;
    for (const node of pending.inert || []) {
      try { node.removeAttribute('inert'); } catch (_) { /* detached */ }
    }
    confirmParts().box.hidden = true;
    const restore = pending.restore;
    pending.resolve(!!accepted);
    if (restore && typeof restore.focus === 'function') { try { restore.focus(); } catch (_) {} }
  }
  function askRecycle(item) {
    if (!item || busy || listRequest || !versioned(item) || item.trash_id != null) return Promise.resolve(false);
    if (confirmState) closeConfirm(false);
    const parts = confirmParts();
    parts.text.textContent = `将「${label(item)}」移入回收站？按回车确认，Esc 取消。`;
    parts.box.hidden = false;
    const inert = [];
    const view = parts.box.parentElement;
    if (view) for (const child of view.children) {
      if (child === parts.box || typeof child.setAttribute !== 'function') continue;
      child.setAttribute('inert', ''); inert.push(child);
    }
    const previous = doc.activeElement;
    return new Promise(resolve => {
      confirmState = {item, resolve, restore: previous && typeof previous.focus === 'function' ? previous : null, inert};
      parts.ok.onclick = () => closeConfirm(true);
      parts.cancel.onclick = () => closeConfirm(false);
      if (typeof parts.ok.focus === 'function') parts.ok.focus();
    });
  }
  const message = err => err?.message || String(err || '操作未完成');
  const active = () => tab.classList.contains('active') && !tab.closest('main')?.hidden;
  const label = item => item.name || item.relative?.split('/').pop() || '未命名作品';
  const canMark = item => !trash && !item.external && item.scope && item.relative &&
    annotations && typeof win.BridgeAnnotations?.mount === 'function';
  function node(tag, cls, text) {
    const out = doc.createElement(tag);
    if (cls) out.className = cls;
    if (text != null) out.textContent = text;
    return out;
  }
  function button(text, title, action) {
    const out = node('button', 'ms-button', text);
    out.type = 'button'; out.title = title; out.setAttribute('aria-label', title);
    out.onclick = action;
    return out;
  }
  function status(text, error = false) {
    const out = el('shelfNotice');
    out.textContent = text; out.classList.toggle('ms-error', error);
  }
  function detailStatus(text, error = false) {
    const out = el('shelfDetailStatus');
    out.textContent = text; out.classList.toggle('ms-error', error);
  }
  function info(item) {
    const size = Number(item.size), date = new Date(item.mtime * 1000);
    return [size >= 1048576 ? (size / 1048576).toFixed(1) + ' MB' : size > 0 ? Math.ceil(size / 1024) + ' KB' : '',
      item.mtime && Number.isFinite(+date) ? date.toLocaleDateString('zh-CN') : ''].filter(Boolean).join(' · ');
  }
  function validMedia(url) {
    if (!url) return '';
    try {
      const parsed = new URL(url, location.href);
      if (['http:', 'https:'].includes(parsed.protocol) && parsed.origin === location.origin) return url;
      if (parsed.protocol === 'blob:') return url;
    } catch (_) { /* No navigable fallback for malformed media. */ }
    return '';
  }
  function media(item, large) {
    if (item.kind === 'json') return node('span','ms-json',large ? item.relative : '{ JSON }');
    const video = item.kind === 'video';
    const out = node(video ? 'video' : 'img', large ? 'ms-original' : 'ms-thumb');
    if (video) {
      out.muted = out.defaultMuted = out.playsInline = true;
      out.setAttribute('muted', ''); out.setAttribute('playsinline', '');
      out.controls = large; out.loop = !large; out.preload = 'metadata';
    } else {
      out.alt = label(item); out.loading = large ? 'eager' : 'lazy'; out.decoding = 'async';
    }
    const url = validMedia(item.url);
    const thumb = !large && !video && validMedia(item.thumb);
    out.onerror = () => {
      if (thumb && url && out.getAttribute('src') === thumb && thumb !== url) { out.src = url; return; }
      out.hidden = true;
      if (out.parentNode) out.parentNode.dataset.unavailable = '无法预览';
    };
    if (url && video && !large && visibility) out.dataset.src = url;
    else if (thumb || url) out.src = thumb || url;
    else out.hidden = true;
    return out;
  }
  // Binding is per element (not per reusable stage). The integrator owns temporary blob URLs.
  const disposers = new WeakMap();
  function drag(out, item) {
    if (typeof win.bindShelfDrag !== 'function') return;
    const dispose = win.bindShelfDrag(out, item, () => item.external ? [] : [...selected.values()]);
    if (typeof dispose === 'function') disposers.set(out, dispose);
  }
  function stopPreview() {
    if (!preview) return;
    preview.pause(); try { preview.currentTime = 0; } catch (_) {} preview = null;
  }
  function prime(video) {
    if (!video.dataset.src) return;
    video.src = video.dataset.src; delete video.dataset.src;
  }
  const visibility = typeof win.IntersectionObserver === 'function' ? new win.IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      if (isIntersecting && target.isConnected) prime(target);
      else if (target === preview) stopPreview();
    }
  }) : null;
  function release(out) {
    if (!out) return;
    disposers.get(out)?.(); disposers.delete(out);
    if (out.tagName === 'VIDEO') {
      if (out === preview) stopPreview();
      visibility?.unobserve(out); out.pause(); out.onerror = null; out.removeAttribute('src'); out.load();
    }
  }
  function hover(frame, video) {
    visibility?.observe(video);
    frame.onpointerenter = event => {
      if (event.pointerType === 'touch' || box.open || doc.hidden || !active()) return;
      stopPreview(); prime(video); preview = video; video.muted = true;
      video.play()?.catch(() => { /* Native controls are available in the lightbox. */ });
    };
    frame.onpointerleave = frame.onpointercancel = () => { if (preview === video) stopPreview(); };
  }
  function favoriteButton(item) {
    const star = button('', '收藏', () => favorite(item, !item.favorite));
    star.classList.add('ms-star');
    paintStar(star, item);
    return star;
  }
  function paintStar(star, item) {
    star.textContent = item.favorite ? '★' : '☆';
    star.title = item.favorite ? '取消收藏' : '收藏';
    star.setAttribute('aria-label', star.title); star.setAttribute('aria-pressed', String(!!item.favorite));
  }
  function mountNotes(host, item, badge) {
    if (!canMark(item)) return false;
    const notes = win.BridgeAnnotations;
    const options = {
      type:'gallery', id:notes.key(item.scope, item.relative), title:label(item), badge,
      getText:() => ['positive','negative'].map(k => effective(item, k)).filter(Boolean).join('\n')
    };
    if (versioned(item) && !badge) {
      options.getFavorite = () => !!item.favorite;
      options.onFavorite = async enabled => {
        if (!await favorite(item, enabled)) throw new Error(errors.get(key(item)) || '收藏未完成');
        return !!item.favorite;
      };
    }
    if (item.annotation) options.item = {...item.annotation, favorite:!badge && item.favorite};
    try { notes.mount(host, options); }
    catch (_) { host.replaceChildren(); return false; }
    return true;
  }
  function paintDetailFavorite(item) {
    const notes = el('shelfDetailNotes');
    if (!notes || typeof notes.querySelectorAll !== 'function') return;
    for (const button of notes.querySelectorAll('button')) {
      if (button.classList?.contains('ms-star')) { paintStar(button, item); continue; }
      const pressed = button.getAttribute && button.getAttribute('aria-pressed');
      if (pressed == null || (button.textContent !== '★' && button.textContent !== '☆')) continue;
      button.textContent = item.favorite ? '★' : '☆';
      button.title = item.favorite ? '取消收藏' : '收藏';
      button.setAttribute('aria-label', button.title);
      button.setAttribute('aria-pressed', String(!!item.favorite));
    }
  }
  function toggleFavoriteCurrent() {
    const item = current;
    if (!item || busy || !versioned(item)) return;
    const notes = el('shelfDetailNotes');
    const buttons = notes && typeof notes.querySelectorAll === 'function' ? [...notes.querySelectorAll('button')] : [];
    const star = buttons.find(button => {
      const pressed = button.getAttribute && button.getAttribute('aria-pressed');
      return pressed != null && (button.textContent === '★' || button.textContent === '☆');
    });
    if (star && typeof star.click === 'function' && !star.disabled) { star.click(); return; }
    void favorite(item, !item.favorite);
  }
  async function recycleCurrent() {
    const item = current;
    if (!item || busy || listRequest) return;
    if (!versioned(item) || item.trash_id != null) { detailStatus('当前作品不可移入回收站', true); return; }
    const accepted = await askRecycle(item);
    if (!accepted || current !== item) return;
    const ok = await runBatch('recycle', [item], {confirmed: true});
    if (!ok && current === item) detailStatus(errors.get(key(item)) || '移入回收站未完成', true);
  }
  function runShortcut(id) {
    if (!session) return false;
    if (id === 'fullscreen') { fullscreen(!immersive); return true; }
    if (pair && !['zoomIn','zoomOut','zoomReset','close'].includes(id)) return false;
    if (id === 'prev') { if (session.index > 0) void show(session.index - 1); return true; }
    if (id === 'next') { if (session.index < session.items.length - 1) void show(session.index + 1); return true; }
    if (id === 'zoomIn' || id === 'zoomOut' || id === 'zoomReset') {
      if (el('shelfZoom').hidden) return false;
      el(id === 'zoomIn' ? 'shelfZoomIn' : id === 'zoomOut' ? 'shelfZoomOut' : 'shelfZoomReset').click();
      return true;
    }
    if (id === 'favorite') { toggleFavoriteCurrent(); return true; }
    if (id === 'delete') { void recycleCurrent(); return true; }
    if (id === 'close') { escape(); return true; }
    return false;
  }
  function syncSelection() {
    for (const [id, card] of cards) {
      card.check.checked = selected.has(id); card.check.disabled = busy || !versioned(card.item);
      card.figure.classList.toggle('ms-selected', card.check.checked);
      card.error.textContent = errors.get(id) || '';
      if (card.star) card.star.disabled = busy;
      if (card.restore) card.restore.disabled = busy;
    }
    el('shelfBulkBar').hidden = !selected.size;
    el('shelfSelectedCount').textContent = `已选 ${selected.size} / ${maxBatch}`;
    const all = rows.filter(versioned);
    el('shelfSelectAll').disabled = busy || !all.length;
    el('shelfSelectAll').textContent = selected.size && (selected.size === maxBatch || all.every(i => selected.has(key(i)))) ? '取消全选' : '全选已加载';
    el('shelfBatchRestore').hidden = !trash;
    el('shelfNormalActions').hidden = trash;
    el('shelfBulkBar').disabled = busy || !!listRequest;
    el('shelfBatchTags').hidden = !annotations;
    el('shelfTagControls').hidden = !annotations;
    el('shelfDetailRecycle').disabled = busy || !!listRequest;
    el('shelfFilters').disabled = busy;
    el('shelfSourceRemove').disabled = !sources.some(s => s.scope === el('shelfSource').value && !s.default);
    el('more').disabled = !!listRequest || busy;
  }
  function choose(item, checked) {
    if (busy || !versioned(item)) return;
    if (!checked) selected.delete(key(item));
    else if (selected.size >= maxBatch) status('每次最多操作 100 项，请先处理当前选择。', true);
    else selected.set(key(item), item);
    if (!checked) compare.delete(key(item));
    else if (selected.has(key(item))) compare.set(key(item), item);
    updateCompare();
    syncSelection();
  }
  function paintTags(card) {
    card.tags.textContent = (card.item.tags || []).map(t => '#' + t).join('  ');
    card.tags.title = card.tags.textContent;
  }
  function addCard(item) {
    const id = key(item);
    if (cards.has(id)) return;
    const figure = node('figure', 'ms-card');
    const check = node('input','ms-check'); check.type = 'checkbox'; check.hidden = !versioned(item);
    check.setAttribute('aria-label', '选择 ' + label(item)); check.onchange = () => choose(item, check.checked);
    const card = {item, figure, check, tags:node('span','ms-tags'), error:node('div','ms-error')};
    if (!trash) {
      const frame = button('', '查看 ' + label(item), e => {
        if (e.ctrlKey || e.metaKey) choose(item, !check.checked);
        else return open(item, rows);
      });
      frame.className = 'ms-frame';
      card.media = media(item, false); frame.append(card.media);
      if (item.kind === 'video') {
        hover(frame, card.media);
        frame.append(node('span','ms-play','▶  视频'));
      }
      if (card.media.hidden) frame.dataset.unavailable = '无法预览';
      // Insert first so the drag guard can verify the media's real direct frame parent.
      if (item.source) {
        const badge = node('span','ms-evidence', (item.source === 'comfyui' ? '工作流' : '元数据') + ' · ' + (item.family || '未知'));
        badge.title = item.source; frame.append(badge);
      }
      figure.append(frame); if (item.kind !== 'json') drag(card.media, item);
    }
    const caption = node('figcaption','ms-caption');
    const name = node('strong','ms-title',label(item)); name.title = item.relative;
    const meta = node('div','ms-meta');
    const data = node('span','ms-data',trash ? item.relative : info(item)); data.title = item.relative;
    meta.append(data);
    if (!trash) {
      const mark = node('span','ms-mark'); mountNotes(mark, item, true); meta.append(mark);
      if (versioned(item)) { card.star = favoriteButton(item); meta.append(card.star); }
    } else if (versioned(item) && item.trash_id != null) {
      card.restore = button('恢复', '恢复 ' + label(item), () => runBatch('restore', [item]));
      meta.append(card.restore);
    }
    paintTags(card); caption.append(name, meta, card.tags, card.error);
    figure.append(check, caption); cards.set(id, card); rows.push(item); grid.append(figure);
  }
  function clearGrid() {
    for (const card of cards.values()) release(card.media);
    cards.clear(); rows = []; grid.replaceChildren();
  }
  function summary() {
    el('galMeta').textContent = (trash ? '回收站' : '作品') + `  ${rows.length} / ${count}`;
    el('more').hidden = !more || trash;
    el('shelfEmpty').hidden = rows.length > 0;
    el('shelfEmpty').textContent = trash ? '回收站为空' : '暂无匹配作品，试试其他目录或筛选条件';
    syncSelection();
  }
  function modes() {
    tab.classList.add('ms-active');
    grid.classList.toggle('ms-trash', trash);
    el('shelfTrash').setAttribute('aria-pressed', String(trash));
    el('shelfTrash').textContent = trash ? '返回作品' : '回收站';
    el('shelfSearch').hidden = trash;
    el('shelfSourceAdd').hidden = trash;
    el('shelfSourceRemove').hidden = trash;
    if (trash) el('shelfFolderForm').hidden = true;
  }
  function setSources(items, preferred) {
    const picker = el('shelfSource');
    sources = items;
    picker.replaceChildren();
    const all = node('option','','全部目录');
    all.value = '*'; picker.append(all);
    for (const src of sources) {
      const opt = node('option','',src.name + (src.default ? ' · 默认' : '') + (src.available === false ? ' · 离线' : ''));
      opt.value = src.scope; picker.append(opt);
    }
    // Offline registrations can still be removed.
    const chosen = sources.find(s => s.scope === preferred);
    picker.value = preferred === '*' || (!chosen && !sources.some(s => s.default && s.available)) ? '*' :
      (chosen || sources.find(s => s.default) || sources[0])?.scope || '*';
  }
  async function changeSource(action) {
    if (busy || legacy || listRequest) return;
    const scope = el('shelfSource').value, path = el('shelfPath').value.trim();
    if (action === 'add' && !path) { el('shelfPath').focus(); return; }
    if (action === 'remove') {
      const src = sources.find(s => s.scope === scope);
      if (!src || src.default || !win.confirm(`移除「${src.name}」的登记？不会删除目录或文件。`)) return;
    }
    busy = true; syncSelection();
    let saved = false, preferred = '';
    try {
      const data = await post(base + 'source', action === 'add' ? {action,path} : {action,scope});
      saved = true; preferred = data?.scope || '';
      el('shelfPath').value = ''; el('shelfFolderForm').hidden = true;
    } catch (err) { status(message(err), true); }
    finally { busy = false; syncSelection(); }
    if ((saved || refreshDue) && active()) await load(true, saved ? preferred : undefined);
  }
  let folder = '';
  function directoryBar(children) {
    const bar = el('shelfFolders');
    bar.replaceChildren();
    if (trash || el('shelfSource').value === '*') return;
    const go = path => { folder = path; load(true); };
    const parts = folder.split('/').filter(Boolean);
    bar.append(button('根目录','根目录',() => go('')));
    parts.forEach((part,i) => bar.append(button('› ' + part,part,() => go(parts.slice(0,i+1).join('/')))));
    if (parts.length) bar.append(button('↑','上一级',() => go(parts.slice(0,-1).join('/'))));
    for (const child of children || []) {
      const b = button(child.name + ' · ' + child.count, child.name, () => go([...parts,child.name].join('/')));
      b.className = 'ms-child'; bar.append(b);
    }
  }
  el('shelfRename').onclick = async () => {
    const scope = el('shelfSource').value, src = sources.find(s => s.scope === scope);
    if (!src) return status('请先选择一个目录。', true);
    const label = win.prompt('目录别名',src.name)?.trim();
    if (!label) return;
    try { await post(base+'source',{action:'rename',scope,label}); await load(true,scope); }
    catch(e) { status(message(e),true); }
  };
  el('shelfMeta').onclick = e => {
    const b = e.currentTarget;
    b.setAttribute('aria-pressed',String(b.getAttribute('aria-pressed') !== 'true')); load(true);
  };
  el('shelfFamily').onchange = () => load(true);
  function filters() {
    const chosen = el('shelfSource').value;
    const scope = chosen === '*' ? '' : chosen;
    if (trash) return {scope};
    return {scope, ...(scope ? {folder} : {}),
      ...(el('shelfMeta').getAttribute('aria-pressed') === 'true' ? {meta:'1'} : {}),
      ...(el('shelfFamily').value ? {family:el('shelfFamily').value} : {}), q:el('galQuery').value.trim(), kind:el('galKind').value,
      fav:el('onlyFavorites').getAttribute('aria-pressed') === 'true' ? '1' : '0', tag:el('shelfTag').value.trim()};
  }
  function endPage() {
    snapshot = ''; more = false; el('more').hidden = true;
  }
  async function load(reset = true, preferred) {
    if (legacy) return false;
    // A filter can change before its debounced search fires.
    if (!reset && filterKey !== JSON.stringify([trash, filters()])) reset = true;
    if (reset) endPage();
    if (busy) { refreshDue ||= reset; return true; }
    if (!reset && (listRequest || !more || trash)) return true;
    clearTimeout(tagTimer); refreshDue = false;
    listRequest?.abort();
    const request = listRequest = new AbortController();
    const {signal} = request;
    const jump = first && reset && win.BridgeAnnotations?.target?.();
    const target = jump?.type === 'gallery' && jump.parts?.length === 2 ? jump.parts : null;
    first = false;
    if (preferred || target) folder = '';
    const original = preferred ?? el('shelfSource').value;
    const oldFocus = session;
    el('more').disabled = true;
    grid.setAttribute('aria-busy','true');
    if (initialized) syncSelection();
    let locating = false;
    try {
      if (reset) {
        const data = await read('sources', null, signal);
        if (signal.aborted) return true;
        if (!Array.isArray(data?.items)) throw Error('目录接口不可用');
        setSources(data.items, target?.[0] || original);
        modes();
      }
      const filter = filters(), signature = JSON.stringify([trash,filter]);
      if (target) {
        const [scope, relative] = target;
        locating = true;
        if (!scope || !relative || filter.scope !== scope) throw Error('来源目录已切换或未登记，无法定位作品。');
      }
      const args = trash ? filter : target ? {scope:target[0], file:target[1], offset:0, limit:2} :
        {...filter, offset:reset ? 0 : offset, limit, ...(!reset && snapshot ? {snapshot} : {})};
      const data = await read(trash ? 'trash' : 'list', args, signal);
      if (signal.aborted) return true;
      if (signature !== JSON.stringify([trash,filters()])) { endPage(); return true; }
      if (args.snapshot && data?.snapshot !== args.snapshot) throw Error('图库快照已变化');
      if (!Array.isArray(data?.items)) throw Error('作品列表不可用');
      initialized = true;
      if (target && (data.items.length !== 1 || data.items[0].scope !== target[0] ||
          data.items[0].relative !== target[1] || !['image','video'].includes(data.items[0].kind))) {
        throw Error('标记的作品已移动或不存在，请刷新图库。');
      }
      const incoming = data.items.map(item => ({...item, scope:item.scope || args.scope}));
      if (args.scope && incoming.some(item => item.scope !== args.scope)) throw Error('目录不匹配，请刷新后重试。');
      if (reset) {
        clearGrid(); selected.clear(); errors.clear(); status('');
        directoryBar(data.folders);
        filterKey = signature;
        snapshot = !trash && !target && typeof data.snapshot === 'string' ? data.snapshot : '';
      }
      annotations = !trash && data.annotations !== false;
      for (const item of incoming) addCard(item);
      count = data.count ?? rows.length;
      offset = Number(data.offset ?? args.offset ?? 0) + incoming.length;
      more = !target && !trash && !!data.more && incoming.length > 0;
      el('shelfPendingBuild').hidden = trash || !!target || !(data.pending > 0);
      el('shelfPendingBuild').textContent = `继续构建索引 · ${data.pending || 0} 项待提取`;
      summary();
      if (target && session === oldFocus && !doc.hidden && active()) {
        status('已定位 ' + target[1] + ' · 刷新图库返回列表');
        void open(rows[0], rows);
      }
      return true;
    } catch (err) {
      if (signal.aborted) return true;
      if (!trash && /快照|snapshot|stale|重新加载|已过期/i.test(message(err))) {
        endPage(); status('图库快照已失效，请刷新图库后再继续。', true); return true;
      }
      if (!initialized && !locating && (!sources.length || /not.found|404|不可用|没有这个路由|forbidden|权限|只读|管理员/i.test(message(err)))) {
        // The caller resumes the old /api/images renderer. Never reinterpret a failed scope lookup.
        legacy = true; tab.classList.remove('ms-active'); el('more').hidden = false; return false;
      }
      if (reset && (target || filterKey !== JSON.stringify([trash,filters()]))) {
        clearGrid(); selected.clear(); errors.clear(); more = false; count = offset = 0; summary();
      }
      status(message(err), true); return true;
    } finally {
      if (request === listRequest) {
        listRequest = null; grid.removeAttribute('aria-busy'); el('more').disabled = false;
        if (!legacy) syncSelection();
      }
    }
  }

  // Commit only acknowledged rows. Keep the exact failed version selected, including after recycling.
  function removeCard(item) {
    const id = key(item), card = cards.get(id);
    if (!card) return;
    release(card.media); card.figure.remove(); cards.delete(id);
    rows = rows.filter(row => key(row) !== id);
    count = Math.max(0, count - 1); offset = Math.max(0, offset - 1);
  }
  function applySuccess(item, action, options) {
    const card = cards.get(key(item));
    if (action === 'recycle' || action === 'restore') {
      if (current && key(current) === key(item)) close();
      removeCard(item); return;
    }
    if (action === 'favorite') {
      item.favorite = options.enabled;
      if (card?.star) paintStar(card.star, item);
      if (current === item) paintDetailFavorite(item);
      if (!item.favorite && filters().fav === '1') removeCard(item);
    } else {
      const old = item.tags || [], {mode, tags} = options;
      item.tags = mode === 'add' ? [...new Set([...old, ...tags])] : mode === 'remove' ? old.filter(t => !tags.includes(t)) : tags.slice();
      if (item.annotation) item.annotation.tags = item.tags;
      if (card) paintTags(card);
      if (filters().tag && !item.tags.includes(filters().tag)) removeCard(item);
    }
  }
  async function runBatch(action, items, options = {}) {
    if (busy || listRequest || !items.length || items.length > maxBatch || items.some(item =>
      !versioned(item) || (action === 'restore') !== (item.trash_id != null))) return false;
    const {confirmed, ...payload} = options;
    if (action === 'recycle' && !confirmed && !win.confirm(`将 ${items.length} 项移入回收站？可从当前目录的回收站恢复。`)) return false;
    busy = true; syncSelection();
    const needsRefresh = more && (action === 'recycle' || action === 'restore');
    if (action === 'recycle' || action === 'restore') endPage();
    let failed = 0;
    try {
      let result, problem;
      try { result = await post(base + 'batch', {action, items:items.map(ref), ...payload}); }
      catch (err) { problem = message(err); }
      items.forEach((item, i) => {
        const id = key(item), receipt = result?.results?.[i];
        if (receipt?.ok === true) {
          errors.delete(id); selected.delete(id); applySuccess(item, action, options);
        } else {
          failed++;
          errors.set(id, receipt?.error || problem || '未收到逐项结果，请刷新核实');
          if (selected.size < maxBatch) selected.set(id, item);
        }
      });
      const text = failed ? `${items.length - failed} 项完成，${failed} 项失败 · 请查看卡片提示` : `已完成 ${items.length} 项`;
      status(text + (needsRefresh ? ' · 刷新图库后可继续加载' : ''), !!failed);
      if (current && items.includes(current)) detailStatus(errors.get(key(current)) || text, !!failed);
      return !failed;
    } finally {
      busy = false; summary();
      if (refreshDue && !failed && active()) load(true);
    }
  }
  const favorite = (item, enabled) => runBatch('favorite', [item], {enabled});
  const selection = () => [...selected.values()];
  function tagSelected() {
    const mode = el('shelfTagMode').value;
    const tags = [...new Set(el('shelfTags').value.split(/[,，]/).map(t => t.trim()).filter(Boolean))];
    if (!tags.length && mode !== 'set') return status('请先输入标签。', true);
    if (mode === 'set' && !win.confirm(tags.length ? '覆盖所选作品的全部标签？' : '清空所选作品的全部标签？')) return;
    return runBatch('tags', selection(), {mode,tags});
  }

  // Keep the original extraction independent of overrides. Empty is a real override; null inherits.
  const effective = (item, name) => item.manual?.[name] ?? item[name] ?? item.auto?.[name] ?? '';
  const settings = item => item.settings ?? item.auto?.settings ?? {};
  function draft(item) {
    const raw = settings(item), fields = typeof raw === 'object' ? {...raw} : {};
    if (fields.seed_text != null) fields.seed = String(fields.seed_text);
    if (typeof fields.seed === 'number' && !Number.isSafeInteger(fields.seed)) delete fields.seed;
    if (!fields.sampler_name && typeof fields.sampler === 'string') fields.sampler_name = fields.sampler;
    return {positive:effective(item, 'positive'), negative:effective(item, 'negative'), settings:fields};
  }
  function renderFields(item) {
    const editing = versioned(item) && !item.external;
    el('shelfEditFields').hidden = !editing;
    const reroll = el('shelfRerollOpen');
    reroll.hidden = !editing || trash || item.trash_id != null || !['image','video'].includes(item.kind) || !win.ShelfReroll;
    reroll.onclick = () => {
      if (current !== item || !session || busy || reroll.hidden || !box.open) return;
      return win.ShelfReroll.open(ref(item), item.kind);
    };
    el('shelfDetailReference').hidden = item.external || !item.default || item.kind !== 'image' ||
      !/\.(png|jpe?g|webp)$/i.test(item.relative) || typeof useReference !== 'function';
    el('shelfDetailTransfer').hidden = typeof transferEdit !== 'function';
    el('shelfDetailSource').textContent = (item.family ? item.family + " · " : "") + (item.auto?.source || item.source || '未识别来源');
    for (const name of ['positive','negative']) {
      const text = effective(item, name), automatic = item.auto ? item.auto[name] : item[name];
      el('shelf-' + name).textContent = text || '（空）';
      el('shelf-copy-' + name).disabled = !text;
      el('shelf-auto-' + name).textContent = automatic || '（未提取）';
      const field = el('shelf-manual-' + name), enabled = el('shelf-override-' + name);
      enabled.checked = editing && item.manual?.[name] != null;
      field.value = enabled.checked ? item.manual[name] : '';
      field.disabled = !enabled.checked; field.placeholder = enabled.checked ? '留空保存为空文本' : '未勾选时沿用自动值';
    }
    const data = settings(item);
    const parameters = {...data};
    if (item.auto?.model) parameters.model = item.auto.model;
    if (item.auto?.loras?.length) parameters.loras = item.auto.loras;
    el('shelfDetailSettings').textContent = typeof data === 'string' ? data : JSON.stringify(parameters, null, 2);
    el('shelfDetailNotes').replaceChildren();
    if (!item.external && !mountNotes(el('shelfDetailNotes'), item, false) && editing) {
      const star = favoriteButton(item);
      star.onclick = async () => { if (await favorite(item, !item.favorite)) paintStar(star, item); };
      el('shelfDetailNotes').append(star);
    }
    el('shelfDetailRecycle').hidden = !editing;
    el('shelfExtraActions').replaceChildren();
    el('shelfDetailPanel').hidden = false;
    win.dispatchEvent(new CustomEvent('shelf:detail', {detail:item}));
  }
  function sameVersion(a,b) {
    return b && a.scope === b.scope && a.relative === b.relative && a.version === b.version;
  }
  async function saveEdit(clear) {
    const item = current;
    if (busy || !item || !versioned(item)) return;
    const body = ref(item);
    for (const k of ['positive','negative']) body[k] = !clear && el('shelf-override-' + k).checked ? el('shelf-manual-' + k).value : null;
    const turn = session;
    busy = true; syncSelection(); el('shelfEditFields').disabled = true;
    try {
      const data = await post(base + 'edit', body);
      if (!versioned(data) || key(data) !== key(item)) throw Error('返回的作品不匹配，请刷新后核对。');
      Object.assign(item, data);
      if (session === turn && current === item) {
        renderFields(item); detailStatus(clear ? '已恢复自动值' : '补录已保存');
      }
    } catch (err) {
      if (current === item && session === turn) detailStatus(message(err), true);
      else status(message(err), true);
    } finally {
      busy = false; syncSelection(); el('shelfEditFields').disabled = false;
      if (refreshDue && active()) load(true);
    }
  }
  async function copy(value) {
    const item = current;
    if (!value) return;
    try {
      if (win.navigator.clipboard?.writeText) await win.navigator.clipboard.writeText(value);
      else {
        const field = node('textarea','ms-clipboard'); field.value = value; box.append(field);
        try { field.select(); if (!doc.execCommand('copy')) throw Error('复制失败'); }
        finally { field.remove(); }
      }
      if (item === current) detailStatus('已复制');
    } catch (_) { if (item === current) detailStatus('复制失败，请选中文字手动复制。', true); }
  }

  function clearStage() {
    if (confirmState) closeConfirm(false);
    win.ShelfReroll?.clear();
    if (typeof compareFlash !== 'undefined' && compareFlash) { clearInterval(compareFlash); compareFlash = null; }
    var diffBox = el('shelfCompareDiff'); if (diffBox) { diffBox.hidden = true; diffBox.replaceChildren(); }
    el('shelfRerollOpen').onclick = null;
    const stage = el('shelfLightboxStage');
    release(stage.firstElementChild); stage.replaceChildren(); delete stage.dataset.unavailable;
    el('shelfExtraActions').replaceChildren(); el('shelfDetailNotes').replaceChildren();
    el('shelfDetailPanel').hidden = true; current = null;
  }
  const stageView = el('shelfLightboxStage');
  const compare = new Map();
  let immersive = false, pointer = null, dx = 0, dy = 0, pair = null, compareFlash = null;
  function fullscreen(value) {
    immersive = value;
    box.classList.toggle('ms-full', value);
    el('shelfFullscreen').textContent = value ? '退出全屏' : '全屏';
    stageView.focus();
  }
  function pixelZoom(img, pane) {
    return img?.naturalWidth && pane.clientWidth && pane.clientHeight ?
      Math.max(img.naturalWidth / pane.clientWidth, img.naturalHeight / pane.clientHeight) : 1;
  }
  function activatePane(event) {
    if (!pair?.side || pointer) return;
    const next = pair.panes.findIndex(pane => pane.contains(event.target));
    if (next < 0 || next === pair.index) return;
    pair.views[pair.index] = {zoom, dx, dy, actual:pair.actual};
    pair.index = next;
    const view = pair.views[next];
    ({zoom,dx,dy} = view);
    pair.actual = view.actual;
  }
  function scale(next, event) {
    const img = pair ? pair.images[pair.index] : stageView.firstElementChild;
    if (!img || img.tagName !== 'IMG') return;
    const pane = pair ? pair.panes[pair.index] : stageView;
    const ratio = pixelZoom(img, pane);
    const factor = Math.max(Math.min(.1,ratio), Math.min(Math.max(16,ratio), next));
    if (next === 1 && !event) dx = dy = 0;
    else {
      const rect = (pair && event?.target?.closest?.('.ms-pane') || pane).getBoundingClientRect?.();
      const x = rect && event ? event.clientX - rect.left - rect.width / 2 : 0;
      const y = rect && event ? event.clientY - rect.top - rect.height / 2 : 0;
      dx = x - (x - dx) * factor / zoom;
      dy = y - (y - dy) * factor / zoom;
    }
    zoom = factor;
    for (const photo of pair && !pair.side && pair.single<0 ? pair.images : [img]) {
      const f = pair && pair.actual ? pixelZoom(photo, photo.parentElement) : zoom;
      photo.style.width = photo.style.height = f * 100 + '%';
      photo.style.position = 'absolute';
      photo.style.left = photo.style.top = '50%';
      photo.style.transform = 'translate(-50%, -50%) translate(' + dx + 'px,' + dy + 'px)';
    }
    el('shelfZoomReset').textContent = zoom === 1 && !pair?.actual ? '适应' : Math.round(zoom / ratio * 100) + '%';
  }
  function actual() {
    if (pair) pair.actual = true;
    dx = dy = 0;
    scale(pixelZoom(pair ? pair.images[pair.index] : stageView.firstElementChild,
      pair ? pair.panes[pair.index] : stageView));
  }
  function fit() { if (pair) pair.actual = false; scale(1); }
  function changeZoom(next, event) { if (pair) pair.actual = false; scale(next,event); }
  stageView.ondblclick = e => {
    if (e.target.tagName === 'VIDEO' || e.target.closest?.('button,input')) return;
    activatePane(e);
    if (zoom === 1 && !pair?.actual) actual(); else fit();
  };
  stageView.onpointerdown = e => {
    if (e.button !== 0 || el('shelfZoom').hidden || e.target.closest('button,input') || e.altKey) return;
    activatePane(e);
    if (pair && !pair.line.hidden && Math.abs(e.clientX - pair.line.getBoundingClientRect().left) < 22) {
      pointer = {id:e.pointerId, wipe:true};
    } else {
      if (!pair && zoom <= 1 && e.pointerType === 'mouse') return;
      pointer = {id:e.pointerId, x:e.clientX-dx, y:e.clientY-dy};
    }
    e.preventDefault(); stageView.setPointerCapture(e.pointerId);
  };
  stageView.onpointermove = e => {
    if (!pointer && pair?.follow && !pair.line.hidden && e.pointerType==='mouse' && !e.target.closest?.('.ms-pair-tools')) {
      const rect=stageView.getBoundingClientRect();
      pair.slider.value=Math.min(100,Math.max(0,100*(e.clientX-rect.left)/rect.width));
      pair.slider.oninput();
    }
    if (!pointer || pointer.id !== e.pointerId) return;
    if (pointer.wipe && pair) {
      const r = stageView.getBoundingClientRect();
      pair.slider.value = 100 * (e.clientX - r.left) / r.width;
      pair.slider.oninput();
    } else if (!pointer.wipe) {
      dx = e.clientX-pointer.x; dy = e.clientY-pointer.y;
      scale(zoom,{clientX:e.clientX,clientY:e.clientY});
    }
  };
  stageView.onlostpointercapture = () => { pointer = null; };

  async function copyPhoto(photo) {
    if (!navigator.clipboard?.write || !win.ClipboardItem) throw Error('需要本机安全页面和剪贴板权限');
    await photo.decode();
    if (photo.naturalWidth * photo.naturalHeight > 32000000) throw Error('原图超过 3200 万像素');
    const canvas = doc.createElement('canvas');
    canvas.width = photo.naturalWidth; canvas.height = photo.naturalHeight;
    canvas.getContext('2d').drawImage(photo, 0, 0);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw Error('转为 PNG 失败');
    await navigator.clipboard.write([new win.ClipboardItem({'image/png': blob})]);
  }

  el('shelfCopyImage').onclick = async () => {
    const photo = stageView.firstElementChild;
    try {
      if (!photo?.src || photo.tagName !== 'IMG') throw Error('图片不可用');
      await copyPhoto(photo);
      detailStatus('已复制图片');
    } catch (error) { detailStatus('复制失败 · ' + error.message, true); }
  };

  function startCompare(source) {
    const items = Array.isArray(source) ? [...source] : [...compare.values()];
    if (items.length !== 2 || items.some(i => i.kind !== 'image')) {
      status('请勾选两张图片，目前已选 ' + items.length + ' 项。', true); return;
    }
    clearStage();
    const panes = items.map(() => node('div', 'ms-pane'));
    const images = items.map(item => media(item,true));
    const line = node('span','ms-wipe'), slider = node('input','ms-slider');
    slider.type = 'range'; slider.value = 50; slider.setAttribute('aria-label','分割位置');
    pair = {items, panes, images, line, slider, side:false, single:-1, follow:false, index:0, flash:false, flashIndex:0};
    session = {items,index:0,external:true};
    box.classList.add('ms-compare');
    if (compareFlash) { clearInterval(compareFlash); compareFlash = null; }
    const draw = () => {
      pair.index = Math.max(0,pair.single);
      pair.views = panes.map(()=>({zoom:1,dx:0,dy:0,actual:false}));
      panes.forEach((pane,i) => {
        const label = (i ? 'B · ' : 'A · ') + items[i].relative;
        const title = node('span','ms-compare-name',label); title.title = label;
        images[i].draggable = false;
        images[i].style.width = images[i].style.height = '100%';
        images[i].style.transform = 'translate(-50%, -50%)';
        images[i].style.position = 'absolute';
        images[i].style.left = images[i].style.top = '50%';
        pane.hidden = pair.flash ? i !== (pair.flashIndex || 0) : (pair.single>=0 && pair.single!==i);
        pane.replaceChildren(images[i],title);
      });
      stageView.classList.toggle('side', pair.side);
      line.hidden = slider.hidden = pair.flash || pair.side || pair.single>=0;
      if (follow) follow.hidden = pair.flash || pair.side || pair.single>=0;
      layout.textContent = pair.flash ? '闪切' : (pair.side || pair.single>=0 ? '擦除' : '并排');
      singles.forEach((b,i)=>b.setAttribute('aria-pressed',String(!pair.flash && pair.single===i)));
      slider.oninput(); fit();
    };
    slider.oninput = () => {
      line.style.left = slider.value + '%';
      panes[1].style.clipPath = slider.hidden ? '' : 'inset(0 0 0 ' + slider.value + '%)';
    };
    const layout = button('并排','切换对比布局',() => {
      pair.side = !pair.side && pair.single<0; pair.single=-1; draw();
    });
    const singles = ['A','B'].map((label,i)=>button(label,'单图 '+label,()=>{
      pair.single = pair.single===i ? -1 : i; pair.side=false; draw();
    }));
    const follow = button('跟随鼠标','跟随鼠标或锁定分割位置',()=>{
      pair.follow=!pair.follow;
      follow.textContent=pair.follow?'锁定位置':'跟随鼠标';
      follow.setAttribute('aria-pressed',String(pair.follow));
    });
    const swap = button('⇄','交换 A 和 B',() => { items.reverse(); images.reverse(); draw(); });
    const flash = button('闪切','每 0.6 秒交替显示 A / B',() => {
      pair.flash = !pair.flash;
      flash.setAttribute('aria-pressed', String(pair.flash));
      if (pair.flash) {
        pair.side = false; pair.single = -1; pair.flashIndex = 0; draw();
        compareFlash = setInterval(() => {
          if (!pair || !pair.flash) return;
          pair.flashIndex = (pair.flashIndex || 0) ^ 1;
          panes.forEach((pane, i) => { pane.hidden = i !== pair.flashIndex; });
        }, 600);
      } else {
        if (compareFlash) { clearInterval(compareFlash); compareFlash = null; }
        draw();
      }
    });
    el('shelfDetailName').textContent = '双图对比';
    const controls = node('div','ms-line ms-pair-tools'); controls.append(layout,swap,...singles,follow,slider,flash);
    el('shelfZoom').hidden = false;
    stageView.append(...panes,line,controls);
    renderCompareDiff(items[0], items[1]);
    box.showModal(); draw(); stageView.focus();
  }
  async function renderCompareDiff(a, b) {
    var host = el('shelfCompareDiff');
    if (!host) return;
    host.hidden = false;
    host.replaceChildren();
    host.append(node('div', 'hint', '正在比较已解析参数…'));
    try {
      var data = await post(base + 'diff', { a: ref(a), b: ref(b) });
      host.replaceChildren();
      var head = node('div', 'ms-line');
      head.append(node('strong', '', '参数差异 · ' + data.changed + ' 项不同'));
      var onlyDiff = true;
      var table = node('table');
      var tbody = doc.createElement('tbody');
      var fill = function () {
        tbody.replaceChildren();
        var rows = onlyDiff ? (data.fields || []).filter(function (f) { return f.changed; }) : (data.fields || []);
        if (!rows.length) {
          var tr = node('tr');
          var td = node('td', '', onlyDiff ? '已解析字段没有差异。' : '（没有已解析字段）');
          td.colSpan = 3; tr.append(td); tbody.append(tr); return;
        }
        rows.forEach(function (f) {
          var tr = node('tr', f.changed ? 'changed' : '');
          tr.append(node('td', '', f.label || f.key), node('td', '', f.a || '—'), node('td', '', f.b || '—'));
          tbody.append(tr);
        });
      };
      var toggle = button('仅看差异', '在仅看差异与全部字段间切换', function () {
        onlyDiff = !onlyDiff;
        toggle.textContent = onlyDiff ? '仅看差异' : '显示全部';
        fill();
      });
      var thead = node('tr');
      thead.append(node('th', '', '字段'), node('th', '', 'A'), node('th', '', 'B'));
      table.append(thead, tbody);
      head.append(toggle);
      host.append(head, table);
      fill();
    } catch (e) {
      host.replaceChildren(node('div', 'hint', '参数差异读取失败：' + (e && e.message ? e.message : String(e))));
    }
  }
  el('shelfCompare').onclick = startCompare;
  function updateCompare() {
    el('shelfCompare').textContent = '双图对比' + (compare.size ? ' · ' + compare.size : '');
    el('shelfCompareClear').hidden = !compare.size;
  }
  el('shelfCompareClear').onclick = () => { compare.clear(); selected.clear(); syncSelection(); updateCompare(); };
  doc.addEventListener('keydown', e => {
    if (!active() || !rows.length || box.open || busy || trash || e.defaultPrevented ||
        e.isComposing || e.altKey || e.ctrlKey || e.metaKey || doc.querySelector?.('dialog[open]') ||
        e.target.isContentEditable || /^(INPUT|SELECT|TEXTAREA|VIDEO)$/.test(e.target.tagName)) return;
    const frames = [...grid.querySelectorAll('.ms-frame')];
    if (!frames.length) return;
    const index = frames.indexOf(doc.activeElement);
    const cols = frames.filter(f => f.offsetTop === frames[0].offsetTop).length;
    const move = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-cols, ArrowDown:cols, Home:-frames.length, End:frames.length}[e.code];
    if (move != null) {
      e.preventDefault();
      frames[Math.max(0,Math.min(frames.length-1,index < 0 && e.code !== 'End' ? 0 : index+move))].focus();
    } else if (index >= 0 && !e.repeat && shortcutAction(e) === 'delete') {
      e.preventDefault();
      const item = rows[index];
      open(item,rows).then(ok => { if (ok && current === item) void recycleCurrent(); });
    }
  });
  async function show(index) {
    if (!session || index < 0 || index >= session.items.length) return false;
    if (confirmState) closeConfirm(false);
    detailRequest?.abort();
    const request = detailRequest = new AbortController();
    const item = session.items[index]; session.index = index;
    clearStage(); stopPreview();
    el('shelfPrev').disabled = index === 0;
    el('shelfNext').disabled = index === session.items.length - 1;
    el('shelfPosition').textContent = `${index + 1} / ${session.items.length}`;
    el('shelfDetailName').textContent = label(item);
    el('shelfDetailPath').textContent = [item.relative,info(item)].filter(Boolean).join(' · ');
    const stage = el('shelfLightboxStage'), original = media(item, true);
    stage.append(original); if (item.kind !== 'json') drag(original, item);
    el('shelfCopyImage').hidden = item.kind !== 'image';
    original.onload = () => { if (stage.firstElementChild === original && zoom === 1) fit(); };
    if (original.hidden) stage.dataset.unavailable = '无法预览';
    el('shelfZoom').hidden = item.kind !== 'image';
    scale(1);
    if (!box.open) box.showModal();
    el('shelfDetailScroll').scrollTop = 0;
    if (item.kind === 'video' && !doc.hidden) original.play()?.catch(() => {});
    detailStatus('');
    if (!session.external && (versioned(item) || item.kind === 'json')) {
      detailStatus('正在提取作品信息…');
      try {
        const data = await read('detail', ref(item), request.signal);
        if (request.signal.aborted) return false;
        if (!sameVersion(item, data)) throw Error('文件版本或来源已变更，请刷新图库。');
        Object.assign(item, data); detailStatus('');
      } catch (err) {
        if (!request.signal.aborted) detailStatus(message(err), true);
        return false;
      }
    }
    if (request.signal.aborted) return false;
    current = item; renderFields(item); return true;
  }
  function open(item, items) {
    if (!item || item.trash_id != null) return Promise.resolve(false);
    const external = item.external === true;
    // Keep adapter-specific fields and identities. Never promote adjacent external rows to gallery records.
    const list = Array.isArray(items) ? items.filter(row => row && row.trash_id == null && (external || !row.external)) : [];
    let index = list.indexOf(item);
    if (index < 0) index = list.findIndex(row => key(row) === key(item) && (!external || row.source === item.source));
    if (index < 0) index = list.push(item) - 1;
    else list[index] = item;
    session = {external, items:external ? list.map(row => row.external === true ? row : {...row,external:true}) : list, index};
    return show(index);
  }
  function close() {
    detailRequest?.abort(); session = null;
    if (immersive) fullscreen(false);
    if (pair) {
      pair.images.forEach(release); pair = null;
      box.classList.remove('ms-compare'); stageView.classList.remove('side');
    }
    pointer = null;
    clearStage(); stopPreview();
    if (box.open) box.close();
  }
  function leave() {
    close(); clearTimeout(tagTimer); if (typeof gallerySearch !== 'undefined') clearTimeout(gallerySearch);
    listRequest?.abort();
    if (!legacy) endPage();
    if (legacy) { grid.querySelectorAll('video').forEach(release); return; }
    clearGrid(); selected.clear(); errors.clear(); syncSelection();
  }
  el('shelfSource').onchange = () => { folder = ''; return load(true); };
  el('shelfSourceAdd').onclick = () => {
    const form = el('shelfFolderForm'); form.hidden = !form.hidden;
    if (!form.hidden) el('shelfPath').focus();
  };
  el('shelfFolderForm').onsubmit = e => { e.preventDefault(); return changeSource('add'); };
  el('shelfSourceRemove').onclick = () => changeSource('remove');
  el('shelfTag').oninput = () => { clearTimeout(tagTimer); tagTimer = setTimeout(() => load(true), 240); };
  el('shelfTrash').onclick = () => { trash = !trash; modes(); return load(true); };
  el('shelfPendingBuild').onclick = () => load(true);
  el('shelfDensity').oninput = e => grid.style.setProperty('--ms-width', e.target.value + 'px');
  el('shelfSelectAll').onclick = () => {
    const all = rows.filter(versioned);
    compare.clear();
    if (selected.size === maxBatch || all.every(i => selected.has(key(i)))) selected.clear();
    else {
      for (const item of all) { if (selected.size === maxBatch) break; selected.set(key(item),item); compare.set(key(item),item); }
      updateCompare();
      if (all.length > maxBatch) status('一次最多选择 100 项，已选前 100 项。');
    }
    syncSelection();
  };
  el('shelfClearSelection').onclick = el('shelfCompareClear').onclick;
  el('shelfBatchFavorite').onclick = () => runBatch('favorite', selection(), {enabled:true});
  el('shelfBatchUnfavorite').onclick = () => runBatch('favorite', selection(), {enabled:false});
  el('shelfBatchTags').onclick = tagSelected;
  el('shelfBatchRecycle').onclick = () => runBatch('recycle', selection());
  el('shelfBatchRestore').onclick = () => runBatch('restore', selection());
  async function batchFileAction(action) {
    const items = selection().filter(versioned);
    if (!items.length) { status('请先选择作品。', true); return; }
    const payload = { action: action, items: items.map(ref), confirm: true };
    if (action === 'rename') {
      if (items.length !== 1) { status('重命名一次只能选一个文件。', true); return; }
      payload.new_name = (el('shelfBatchNewName').value || '').trim();
      if (!payload.new_name) { status('请填写新文件名（含扩展名）。', true); return; }
    } else {
      payload.target_rel = (el('shelfBatchTarget').value || '').trim();
    }
    const labelText = action === 'move' ? '移动' : (action === 'copy' ? '复制' : '重命名');
    if (!win.confirm('确认' + labelText + '所选 ' + items.length + ' 个文件？目标同名文件会被拒绝覆盖。')) return;
    try {
      const res = await post(base + 'files', payload);
      const failed = (res.results || []).filter(function (r) { return !r.ok; });
      status(labelText + '完成：成功 ' + res.success + '，失败 ' + res.failed + (failed.length ? '（' + (failed[0].error || failed[0].code) + '）' : ''), res.failed > 0);
      if (res.success > 0) await load(true);
    } catch (e) { status(message(e), true); }
  }
  if (el('shelfBatchMove')) el('shelfBatchMove').onclick = () => batchFileAction('move');
  if (el('shelfBatchCopy')) el('shelfBatchCopy').onclick = () => batchFileAction('copy');
  if (el('shelfBatchRename')) el('shelfBatchRename').onclick = () => batchFileAction('rename');
  el('shelfDetailRecycle').onclick = () => current && runBatch('recycle',[current]);
  el('shelfDetailSave').onclick = () => saveEdit(false);
  el('shelfDetailClear').onclick = () => saveEdit(true);
  for (const name of ['positive','negative']) {
    el('shelf-override-' + name).onchange = e => {
      const field = el('shelf-manual-' + name);
      field.disabled = !e.target.checked;
      field.placeholder = field.disabled ? '未勾选时沿用自动值' : '留空保存为空文本';
      if (!field.disabled) field.focus();
    };
    el('shelf-copy-' + name).onclick = () => current && copy(effective(current,name));
  }
  el('shelfCopyAuto').onclick = () => current && copy([current.auto?.positive,current.auto?.negative].filter(Boolean).join('\n\n'));
  el('shelfCopySettings').onclick = () => copy(el('shelfDetailSettings').textContent);
  el('shelfDetailTransfer').onclick = () => {
    if (!current || busy || typeof transferEdit !== 'function') return;
    const data = draft(current); close(); transferEdit(data);
  };
  el('shelfDetailReference').onclick = () => {
    if (!current || current.external || !current.default || el('shelfDetailReference').hidden) return;
    const file = current.relative; close(); return useReference(file);
  };
  el('shelfPrev').onclick = () => session && show(session.index - 1);
  el('shelfNext').onclick = () => session && show(session.index + 1);
  el('shelfZoomIn').onclick = () => changeZoom(zoom + .25);
  el('shelfZoomOut').onclick = () => changeZoom(zoom - .25);
  el('shelfZoomReset').onclick = fit;
  el('shelfFullscreen').onclick = () => fullscreen(!immersive);
  el('shelfActual').onclick = actual;
  stageView.onwheel = e => {
    if (el('shelfZoom').hidden || e.target?.tagName === 'INPUT' || !e.deltaY) return;
    e.preventDefault();
    activatePane(e);
    changeZoom(zoom * Math.exp(-Math.sign(e.deltaY) * Math.min(.25, Math.abs(e.deltaY)*(e.deltaMode ? .08 : .002))), e);
  };
  el('shelfClose').onclick = close;
  const escape = () => { if (immersive) fullscreen(false); else if (!win.ShelfReroll?.back()) close(); };
  box.oncancel = e => {
    e.preventDefault();
    if (confirmState) { closeConfirm(false); return; }
    escape();
  };
  box.onclose = () => { if (!box.open && session) close(); };
  box.onclick = e => { if (e.target === box) close(); };
  box.onkeydown = e => {
    if (!session || e.isComposing) return;
    if (confirmState) {
      const parts = confirmParts();
      if (e.key === 'Tab') {
        e.preventDefault();
        e.stopPropagation?.();
        const order = [parts.cancel, parts.ok];
        const at = order.indexOf(e.target);
        const next = e.shiftKey
          ? order[at <= 0 ? order.length - 1 : at - 1]
          : order[at < 0 || at === order.length - 1 ? 0 : at + 1];
        if (next && typeof next.focus === 'function') next.focus();
        return;
      }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation?.(); closeConfirm(false); return; }
      if (e.key === 'Enter' || e.code === 'NumpadEnter') {
        e.preventDefault(); e.stopPropagation?.();
        closeConfirm(e.target !== parts.cancel);
        return;
      }
      return;
    }
    if (e.key === 'Escape' && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); if (!e.repeat) escape(); return; }
    if (/^(INPUT|SELECT|TEXTAREA|VIDEO)$/.test(e.target.tagName) || e.target.isContentEditable) return;
    const action = shortcutAction(e);
    if (!action) {
      if (e.ctrlKey || e.metaKey || e.altKey) {
        if (e.key === 'Enter' && !el('shelfReroll').hidden) e.preventDefault();
      }
      return;
    }
    e.preventDefault();
    if (e.repeat && action !== 'zoomIn' && action !== 'zoomOut') return;
    runShortcut(action);
  };
  doc.addEventListener('visibilitychange', () => { if (doc.hidden) close(); });
  win.addEventListener('pagehide', close);
  applyShortcutTitles();
  win.addEventListener('bridge:shortcuts-changed', applyShortcutTitles);
  win.addEventListener('bridge:annotations-changed', ({detail}) => {
    if (detail?.type !== 'gallery') return;
    const apply = item => {
      if (!item || JSON.stringify([item.scope, item.relative]) !== detail.id) return;
      item.annotation = {...item.annotation, ...detail};
      if (Array.isArray(detail.tags)) item.tags = detail.tags;
      if (typeof detail.favorite === 'boolean') item.favorite = detail.favorite;
      const card = cards.get(key(item));
      if (card) {
        if (Array.isArray(detail.tags)) paintTags(card);
        if (typeof detail.favorite === 'boolean' && card.star) paintStar(card.star, item);
      }
      if (current === item && typeof detail.favorite === 'boolean') paintDetailFavorite(item);
    };
    apply(current);
    for (const card of cards.values()) apply(card.item);
  });
  win.addEventListener('blur', stopPreview);
  const observer = new win.MutationObserver(() => { if (!active()) leave(); });
  observer.observe(tab, {attributes:true, attributeFilter:['class']});
  observer.observe(tab.closest('main'), {attributes:true, attributeFilter:['hidden']});
  const cleanCopies = new Map(), chosenCopies = new Map();
  const shareKey = i => JSON.stringify([i.scope,i.relative,i.version]);
  const shareEnabled = () => !!el('cleanShare').checked;
  const shareFor = item => cleanCopies.get(shareKey(item));
  let listed = [], shareBusy = false;
  async function listCopies(append = false) {
    const panel = el('sharePanel'), host = el('shareGrid');
    try {
      const result = await read('copies',{offset:append ? listed.length : 0});
      panel.hidden = false;
      el('shareList').setAttribute('aria-expanded','true');
      if (!append) {
        listed = []; chosenCopies.clear();
        for (const img of host.querySelectorAll('img')) release(img);
        host.replaceChildren();
      }
      el('sharePath').onclick = () => copy(result.directory);
      el('shareTotal').textContent = '无数据副本 · ' + result.count;
      for (const item of result.items) {
        item.external = true; item.source = 'share';
        const frame = button('',item.name,() => open(item,listed));
        frame.className = 'ms-frame';
        const image = media(item,false);
        const row = node('div','ms-share-card'), check = node('input','ms-check');
        check.type = 'checkbox'; check.setAttribute('aria-label','选择分享副本 ' + item.name);
        check.onchange = () => check.checked ? chosenCopies.set(item.name,item) : chosenCopies.delete(item.name);
        frame.append(image); row.append(frame,check); host.append(row);
        const dispose = win.bindShelfDrag?.(image,item,() => [...chosenCopies.values()]);
        if (dispose) disposers.set(image,dispose);
        listed.push(item);
      }
      el('moreShares').hidden = listed.length >= result.count;
    } catch(e) { el('shareProgress').textContent = message(e); }
  }
  async function createCopies() {
    if (shareBusy || !shareEnabled()) return;
    const items = selection(), out = el('shareProgress');
    if (!items.length) { out.textContent = '尚未选择图片'; return listCopies(); }
    shareBusy = true;
    el('makeShares').disabled = el('cleanShare').disabled = true;
    let success = 0;
    const failed = [];
    try {
      for (const [index,item] of items.entries()) {
        out.textContent = '正在生成 ' + (index+1) + ' / ' + items.length;
        try {
          if (item.kind !== 'image') throw Error('仅支持静态图片');
          const row = await post(base+'copies',ref(item));
          if (row.scope !== 'share' || row.kind !== 'image') throw Error('未获得分享副本');
          cleanCopies.set(shareKey(item),row); success++;
        } catch(error) { failed.push(label(item) + ' · ' + message(error)); }
      }
      out.textContent = '已处理 ' + success + ' 张' + (failed.length ? '，失败 ' + failed.length + ' 张 · ' + failed[0] : '');
      out.title = failed.join('\n');
      await listCopies();
    } finally { shareBusy = false; el('makeShares').disabled = el('cleanShare').disabled = false; }
  }
  el('cleanShare').onchange = () => {
    el('makeShares').hidden = !shareEnabled();
    el('shareProgress').textContent = '';
    if (shareEnabled()) return createCopies();
  };
  el('makeShares').onclick = createCopies;
  el('moreShares').onclick = () => listCopies(true);
  el('shareList').onclick = () => {
    if (el('sharePanel').hidden) return listCopies();
    el('sharePanel').hidden = true;
    el('shareList').setAttribute('aria-expanded','false');
  };
  win.MediaShelf = {load, open, close, shareEnabled, shareFor, compareImages:startCompare};
})(window, document);
