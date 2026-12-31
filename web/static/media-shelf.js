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
    out.title = ''; out.textContent = text; out.classList.toggle('ms-error', error);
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
    if (/^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(url)) return url;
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
      if (selecting || event.pointerType === 'touch' || box.open || doc.hidden || !active()) return;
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
  let selecting = false, bulkOpen = false, restoreTools = false, marquee = null;
  const results = el('shelfResults');
  function showTools(show) {
    el('shelfTools').hidden = !show;
    el('shelfToolsToggle').setAttribute('aria-expanded', String(show));
  }
  const menu = el('shelfMenu'), trigger = el('shelfMoreTools');
  const menuOpen = () => menu?.hidePopover && menu.matches(':popover-open');
  function anchorMenu() {
    const r = trigger.getBoundingClientRect();
    menu.style.setProperty('--menu-top', Math.round(r.bottom + 6) + 'px');
    menu.style.setProperty('--menu-right', Math.round(win.innerWidth - r.right) + 'px');
  }
  menu?.addEventListener?.('beforetoggle', e => { if (e.newState === 'open') anchorMenu(); });
  menu?.addEventListener?.('click', e => {
    const btn = e.target.closest('button');
    if (!btn) return;
    menu.hidePopover?.();
    if (btn.id === 'shelfTrash') showTools(false);
  }, true);
  win.addEventListener('resize', () => { if (menuOpen()) anchorMenu(); });
  el('shelfToolsToggle').onclick = () => showTools(el('shelfTools').hidden);
  el('shelfBatchToggle').onclick = () => { bulkOpen = !bulkOpen; syncSelection(); };
  function setSelecting(value) {
    if (busy) return;
    finishMarquee(false);
    if (selecting !== value) {
      if (value) {
        restoreTools = !el('shelfTools').hidden;
        showTools(false);
      } else if (restoreTools) showTools(true);
    }
    selecting = value;
    bulkOpen = false;
    if (!value) selected.clear();
    stopPreview();
    syncSelection();
  }
  el('shelfSelectMode').onclick = () => setSelecting(!selecting);
  function syncSelection() {
    const mode = selecting || trash;
    el('shelfSelectHelp').textContent = (selected.size === 1 ? '再选一张图片即可对比' : '点图或拖框选择') + ' · Alt 或长按拖出';
    el('shelfExport').hidden = trash;
    grid.classList.toggle('ms-selecting', mode);
    el('shelfSelectMode').hidden = trash;
    el('shelfSelectMode').disabled = busy;
    el('shelfSelectMode').textContent = selecting ? '退出选择' : '选择';
    el('shelfSelectMode').setAttribute('aria-pressed', String(selecting));
    el('shelfSelection').hidden = !mode;
    el('shelfSelectHelp').hidden = trash;
    el('shelfBatchMove').hidden = trash;
    el('shelfBatchMove').disabled = busy || !!listRequest || !selected.size;
    el('shelfBatchToggle').hidden = trash;
    el('shelfBatchToggle').setAttribute('aria-expanded', String(bulkOpen));
    el('shelfClearSelection').disabled = busy || !selected.size;
    el('shelfMoveFolder').hidden = trash || el('shelfSource').value === '*';
    el('shelfMoveFolder').disabled = busy || !!listRequest || !snapshot;
    el('shelfCompare').hidden = trash;
    el('shelfCompare').disabled = busy || (selecting && (selected.size !== 2 ||
      [...selected.values()].some(item => item.kind !== 'image')));
    el('shelfCompare').textContent = '双图对比' + (selected.size ? ' · ' + selected.size : '');
    el('shelfCompare').classList.toggle('primary', selected.size === 2 && !el('shelfCompare').disabled);
    el('shelfFileTools').hidden = trash;
    for (const [id, card] of cards) {
      card.check.hidden = !mode || !versioned(card.item);
      if (card.frame && versioned(card.item)) {
        card.frame.title = (mode ? '选择 ' : '查看 ') + label(card.item);
        card.frame.setAttribute('aria-label',card.frame.title);
        if (mode) card.frame.setAttribute('aria-pressed',String(selected.has(id)));
        else card.frame.removeAttribute('aria-pressed');
      }
      card.check.checked = selected.has(id); card.check.disabled = busy || !versioned(card.item);
      card.figure.classList.toggle('ms-selected', card.check.checked);
      card.error.textContent = errors.get(id) || '';
      if (card.star) card.star.disabled = busy;
      if (card.restore) card.restore.disabled = busy;
    }
    el('shelfBulkBar').hidden = !mode || !(trash || bulkOpen);
    el('shelfSelectedCount').textContent = `已选 ${selected.size} / ${maxBatch}`;
    const all = rows.filter(versioned);
    el('shelfSelectAll').disabled = busy || !all.length;
    el('shelfSelectAll').textContent = selected.size && (selected.size === maxBatch || all.every(i => selected.has(key(i)))) ? '取消全选' : '全选已加载';
    el('shelfBatchRestore').hidden = !trash;
    el('shelfNormalActions').hidden = trash;
    el('shelfBulkBar').disabled = busy || !!listRequest || !selected.size;
    el('shelfBatchTags').hidden = !annotations;
    el('shelfTagControls').hidden = !annotations;
    el('shelfDetailRecycle').disabled = busy || !!listRequest;
    el('shelfFilters').disabled = busy;
    el('shelfDateReset').disabled = busy;
    el('shelfSourceRemove').disabled = !sources.some(s => s.scope === el('shelfSource').value && !s.default);
    el('more').disabled = !!listRequest || busy;
  }
  function choose(item, checked) {
    if (busy || !versioned(item)) return;
    if (!checked) selected.delete(key(item));
    else if (selected.size >= maxBatch) status('每次最多操作 100 项，请先处理当前选择。', true);
    else selected.set(key(item), item);
    syncSelection();
  }
  function paintTags(card) {
    card.tags.textContent = (card.item.tags || []).map(t => '#' + t).join('  ');
    card.tags.title = card.tags.textContent;
  }
  function evidence(item) {
    const labels = item.families?.length ? item.families : [item.family].filter(Boolean);
    if (labels.length) return labels.join(' → ');
    const source = item.auto?.source || item.source;
    const model = item.model || item.auto?.model;
    if (model) return model.replace(/\.(?:safetensors|gguf|ckpt)$/i,'');
    return ({comfyui:'ComfyUI',novelai:'NAI',a1111:'A1111'})[source] || source || '未识别来源';
  }
  // Keep the original text (including escaping, spaces and delimiters) intact for selection/copy.
  function highlight(host, text) {
    host.textContent = text;
    if (!doc.createDocumentFragment || text.length > 65536 || !/[,，:{}[\]<>]/.test(text)) return;
    const fragment = doc.createDocumentFragment();
    const tokens = /\s*(?:artist|character|copyright|series|画师|角色|作品):[^,\n，|()[\]{}<>:]{1,160}|<(?:(?:lyco|lora|embedding):)[^<>\r\n]{1,300}>|(?:[ \t]*-?\d+(?:\.\d+)?::|::|:\s*-?\d+(?:\.\d+)?(?=\)))|[()[\]{}]|[,，\n|]|[^,，\n|()[\]{}<>:]+|./giu;
    let count = 0;
    for (const match of text.matchAll(tokens)) {
      if (++count > 6000) return;
      const t = match[0], v = t.trim();
      let type = '';
      if (/^</.test(v) && v.endsWith('>')) type = 'lora';
      else if (/^(?:-?[\d.]*::|:\s*-?\d|[()[\]{}])/.test(v)) type = 'weight';
      else if (/^(?:artist|by |画师|作者|style of )/i.test(v)) type = 'artist';
      else if (/^(?:角色:|作品:|character:|copyright:|series:)/i.test(v)) type = 'subject';
      else if (/^(?:character|copyright|series|[0-9]+(?:girls?|boys?|others?)|solo|duo|multiple girls)\b/i.test(v)) type = 'subject';
      else if (/^(?:masterpiece|best quality|very aesthetic|highres|absurdres|rating|year|high quality|low quality|bad anatomy|general|safe)\b/i.test(v)) type = 'quality';
      else if (/^(?:blue|red|black|white|green|brown|long|short|blonde|pink|purple|silver)[ _](?:hair|eyes|dress|skirt|shirt)\b/i.test(v)) type = 'trait';
      else if (/^[,，|]$/.test(v)) type = 'separator';
      if (type) fragment.append(node('span','ms-token-'+type,t)); else fragment.append(t);
    }
    host.replaceChildren(fragment);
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
        if (versioned(item) && (selecting || e.ctrlKey || e.metaKey)) {
          if (!selecting) setSelecting(true);
          choose(item, !check.checked);
        }
        else return open(item, rows);
      });
      card.frame = frame; frame.className = 'ms-frame';
      card.media = media(item, false); frame.append(card.media);
      if (item.kind === 'video') {
        hover(frame, card.media);
        frame.append(node('span','ms-play','▶  视频'));
      }
      if (card.media.hidden) frame.dataset.unavailable = '无法预览';
      // Insert first so the drag guard can verify the media's real direct frame parent.
      if (item.source) {
        const badge = node('span','ms-evidence',evidence(item));
        badge.title = badge.textContent; frame.append(badge);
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
  // Cache card bounds in scroll coordinates once, including rows outside the viewport.
  // Capturing only after the threshold preserves ordinary click and keyboard activation.
  function paintMarquee() {
    const m = marquee;
    m.frame = null;
    const r = results.getBoundingClientRect();
    const old = results.scrollTop;
    if (m.y < r.top + 24) results.scrollTop -= 14;
    else if (m.y > r.bottom - 24) results.scrollTop += 14;
    const y = m.startY - results.scrollTop;
    const left = Math.max(r.left, Math.min(m.x0, m.x)), right = Math.min(r.right, Math.max(m.x0, m.x));
    const top = Math.min(y, m.y), bottom = Math.max(y, m.y);
    Object.assign(m.overlay.style,{left:left+'px',top:Math.max(top,r.top)+'px',width:(right-left)+'px',
      height:Math.max(0,Math.min(r.bottom,bottom)-Math.max(r.top,top))+'px'});
    m.next = new Map(m.initial);
    m.overflow = false;
    for (const {card,id,rect} of m.bounds) {
      const hit = left < rect.right && right > rect.left && top + results.scrollTop < rect.bottom &&
        bottom + results.scrollTop > rect.top;
      if (hit && !m.next.has(id)) {
        if (m.next.size < maxBatch) m.next.set(id,card.item);
        else m.overflow = true;
      }
      if (card.check.checked !== m.next.has(id)) {
        card.check.checked = m.next.has(id);
        card.figure.classList.toggle('ms-selected',card.check.checked);
      }
    }
    el('shelfSelectedCount').textContent = `已选 ${m.next.size} / ${maxBatch}`;
    if (results.scrollTop !== old) m.frame = win.requestAnimationFrame(paintMarquee);
  }
  function finishMarquee(commit) {
    const m = marquee;
    if (!m) return;
    if (m.frame != null) win.cancelAnimationFrame(m.frame);
    marquee = null;
    if (!m.overlay) return;
    m.overlay.remove();
    if (commit) {
      selected.clear();
      for (const [id,item] of m.next) selected.set(id,item);
      if (m.overflow) status('每次最多操作 100 项，已保留前 100 项。', true);
    }
    syncSelection();
  }
  grid.addEventListener?.('pointerdown', e => {
    if (!selecting || trash || busy || listRequest || e.altKey || e.button !== 0 ||
        e.pointerType !== 'mouse' || e.target.closest('input,.ms-caption,.ms-json')) return;
    // Keep the image's pointerdown for long press. A quick drag still draws the selection.
    if (e.target.tagName !== 'IMG') e.stopPropagation();
    if (!e.target.draggable || e.target.tagName !== 'IMG') e.preventDefault();
    marquee = {id:e.pointerId,x0:e.clientX,y0:e.clientY,startY:e.clientY+results.scrollTop};
  }, true);
  grid.onpointermove = e => {
    const m = marquee;
    if (!m || m.id !== e.pointerId) return;
    if (!(e.buttons & 1)) return finishMarquee(false);
    m.x = e.clientX; m.y = e.clientY;
    if (!m.overlay) {
      if (Math.hypot(m.x-m.x0,m.y-m.y0) < 5) return;
      grid.setPointerCapture(m.id);
      m.initial = new Map(selected);
      m.bounds = [];
      for (const [id,card] of cards) {
        if (!versioned(card.item)) continue;
        const {left,right,top,bottom} = card.figure.getBoundingClientRect();
        m.bounds.push({id,card,rect:{left,right,top:top+results.scrollTop,bottom:bottom+results.scrollTop}});
      }
      m.overlay = node('div','ms-marquee');
      doc.body.append(m.overlay);
    }
    if (m.frame == null) m.frame = win.requestAnimationFrame(paintMarquee);
  };
  grid.onpointerup = e => {
    if (marquee?.id !== e.pointerId) return;
    if (marquee.overlay) {
      if (marquee.frame != null) win.cancelAnimationFrame(marquee.frame);
      marquee.x = e.clientX; marquee.y = e.clientY;
      paintMarquee();
    }
    finishMarquee(true);
  };
  grid.onpointercancel = grid.onlostpointercapture = e => {
    if (marquee?.id === e.pointerId) finishMarquee(false);
  };
  win.addEventListener('pointerup', () => finishMarquee(false));
  win.addEventListener('blur', () => finishMarquee(false));
  function clearGrid() {
    finishMarquee(false);
    results.scrollTop = 0;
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
    if (!tab.classList.contains('ms-active')) showTools(false);
    tab.classList.add('ms-active');
    grid.classList.toggle('ms-trash', trash);
    el('shelfDateChip').hidden = trash || !period;
    el('shelfTrash').setAttribute('aria-pressed', String(trash));
    el('shelfTrash').textContent = trash ? '返回作品' : '回收站';
    el('shelfFilters').hidden = el('galQuery').hidden = trash;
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
  let folder = '', folderMediaCount = 0;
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
  const markSwitches = {marked:'shelfMarked', tagged:'shelfTagged', noted:'shelfNoted'};
  const choices = {color:'shelfColor', tone:'shelfTone', match:'shelfMatch', sort:'shelfSort'};
  const pressed = id => el(id).getAttribute('aria-pressed') === 'true';
  for (const id of ['shelfMeta', ...Object.values(markSwitches)]) {
    el(id).onclick = () => {
      el(id).setAttribute('aria-pressed', String(!pressed(id)));
      return load(true);
    };
  }
  for (const id of Object.values(choices)) el(id).onchange = () => load(true);
  el('shelfClassify').onclick = () => {
    const panel = el('shelfCriteria');
    panel.hidden = !panel.hidden;
    el('shelfClassify').setAttribute('aria-expanded', String(!panel.hidden));
  };
  el('shelfNotes').onclick = () => win.agentBridgePanels.open('annotations');
  function clearFilters() {
    for (const id of ['onlyFavorites', 'shelfMeta', ...Object.values(markSwitches)]) el(id).setAttribute('aria-pressed','false');
    for (const id of ['galKind', 'shelfFamily', ...Object.values(choices)]) el(id).selectedIndex = 0;
    el('shelfTag').value = el('galQuery').value = '';
  }
  el('shelfReset').onclick = () => {
    clearFilters();
    period = null;
    el('shelfDateChip').hidden = true;
    return load(true);
  };
  function classification() {
    const active = {};
    el('shelfTone').disabled = ['video','json'].includes(el('galKind').value);
    if (el('shelfTone').disabled) el('shelfTone').value = '';
    for (const [name,id] of Object.entries(markSwitches)) if (pressed(id)) active[name] = '1';
    for (const [name,id] of Object.entries(choices)) {
      const value = el(id).value;
      if (value && value !== 'all' && value !== 'recent') active[name] = value;
    }
    return active;
  }
  el('shelfFamily').onchange = () => load(true);
  let period = null;
  function openPeriod({scope, kind, date_from, date_to}) {
    if (legacy || busy) return false;
    // A statistics drilldown covers the whole source, including its subfolders.
    trash = false;
    first = false;
    folder = '';
    clearFilters();
    el('galKind').value = kind;
    period = {date_from, date_to, source:scope || '*'};
    modes();
    el('shelfDates').textContent = date_from === date_to ? date_from : date_from + ' 至 ' + date_to;
    return win.agentBridgePanels.openTab('gal');
  }
  el('shelfDateReset').onclick = () => {
    period = null;
    el('shelfDateChip').hidden = true;
    el('galQuery').focus();
    return load(true);
  };
  function filters() {
    const chosen = el('shelfSource').value;
    const scope = chosen === '*' ? '' : chosen;
    if (trash) return {scope};
    return {scope, ...(scope ? {folder} : {}),
      ...(period ? {date_from:period.date_from, date_to:period.date_to} : {}),
      ...(el('shelfMeta').getAttribute('aria-pressed') === 'true' ? {meta:'1'} : {}),
      ...classification(),
      ...(el('shelfFamily').value ? {family:el('shelfFamily').value} : {}),
      q:el('galQuery').value.trim(), kind:el('galKind').value,
      fav:pressed('onlyFavorites') ? '1' : '0', tag:el('shelfTag').value.trim()};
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
    if (['vault','upload'].includes(jump?.type)) win.openShelfNote?.(jump);
    const target = jump?.type === 'gallery' && jump.parts?.length === 2 ? jump.parts : null;
    first = false;
    if (preferred || target) folder = '';
    const original = preferred ?? period?.source ?? el('shelfSource').value;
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
        if (period?.source && original !== '*' && !data.items.some(item => item.scope === original)) {
          el('shelfDateChip').hidden = false;
          locating = true;
          throw Error('来源目录已移除，请清除日期筛选后刷新图库。');
        }
        setSources(data.items, target?.[0] || original);
        if (period) period.source = null;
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
      // Recheck the page boundary when another batch may have filled gaps in the color index.
      const overlap = !trash && args.tone && args.offset > 0;
      const query = overlap ? {...args, offset:offset - 1, limit:limit + 1} : args;
      let data = await read(trash ? 'trash' : 'list', query, signal);
      // Bound the wait even when a rare color is missing from a large catalog.
      let previous = Infinity;
      for (let batches = 1; batches < 4 && reset && !trash && args.tone && data.snapshot; batches++) {
        if (data.count >= limit || !(data.pending > 0 && data.pending < previous) || signal.aborted || !active()) break;
        previous = data.pending;
        status('正在分析画面主色 · 剩余 ' + previous + ' 张');
        data = await read('list', {...args, snapshot:data.snapshot}, signal);
      }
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
      if (overlap && (!incoming.length || !rows.length || key(incoming.shift()) !== key(rows.at(-1)))) return load(true);
      if (args.scope && incoming.some(item => item.scope !== args.scope)) throw Error('目录不匹配，请刷新后重试。');
      if (reset) {
        clearGrid(); selected.clear(); errors.clear(); status('');
        directoryBar(data.folders);
        folderMediaCount = data.folder_media_count || 0;
        filterKey = signature;
        snapshot = !trash && !target && typeof data.snapshot === 'string' ? data.snapshot : '';
      }
      annotations = !trash && data.annotations !== false;
      const criteria = ['tag','meta','noted','color','tone','sort','family'].filter(key => filter[key]);
      el('shelfClassify').textContent = '分类与筛选' + (criteria.length ? ' · ' + criteria.length : '') + ' ▾';
      el('shelfNotes').hidden = !annotations;
      for (const id of ['shelfMarked','shelfTagged','shelfNoted','shelfColor','shelfTag','shelfMatch']) {
        el(id).disabled = !annotations;
      }
      for (const item of incoming) addCard(item);
      count = data.count ?? rows.length;
      offset = Number(data.offset ?? query.offset ?? 0) + data.items.length;
      more = !target && !trash && !!data.more && incoming.length > 0;
      el('shelfPendingBuild').hidden = trash || !!target || !(data.pending > 0);
      const indexing = args.tone ? '继续分析主色' : '继续构建索引';
      el('shelfPendingBuild').textContent = `${indexing} · ${data.pending || 0} 项待提取`;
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
      refreshMarkFilters();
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
  const original = (item, name) => item.auto?.original?.[name] ?? item.auto?.[name] ?? item[name] ?? '';
  const manualDrafts = new Map();
  const manualKey = item => JSON.stringify([item.scope, item.relative, item.version]);
  function rememberManual() {
    if (!current || !versioned(current)) return;
    const values = {};
    for (const name of ['positive', 'negative']) {
      values[name] = {enabled:el('shelf-override-' + name).checked, text:el('shelf-manual-' + name).value};
    }
    manualDrafts.set(manualKey(current), values);
  }
  const settings = item => item.settings ?? item.auto?.settings ?? {};
  function draft(item) {
    const raw = settings(item), fields = typeof raw === 'object' ? {...raw} : {};
    if (fields.seed_text != null) fields.seed = String(fields.seed_text);
    if (typeof fields.seed === 'number' && !Number.isSafeInteger(fields.seed)) delete fields.seed;
    if (!fields.sampler_name && typeof fields.sampler === 'string') fields.sampler_name = fields.sampler;
    const prompt = name => item.manual?.[name] ?? original(item, name);
    return {positive:prompt('positive'), negative:prompt('negative'), settings:fields};
  }
  async function loadCover(host, info) {
    if (!host.isConnected) return;
    const img = node('img');
    img.alt = '';
    const adjacent = async () => {
      if (!host.isConnected) return;
      host.replaceChildren();
      host.textContent = '无图';
      try {
        const {image} = await post('/api/lora_hub/model-preview', {rel:info.rel});
        if (!host.isConnected || !/^data:image\/(webp|png|jpeg);base64,/i.test(image)) return;
        img.onerror = () => { host.textContent = '无图'; };
        img.src = image;
        host.replaceChildren(img);
      } catch (err) { host.title = message(err); }
    };
    const url = win.loraPreviewUrl?.(info);
    if (!url) return adjacent();
    img.onerror = adjacent;
    img.src = url;
    host.replaceChildren(img);
  }
  async function renderLoras(rows = []) {
    const host = el('shelfLoras');
    host.replaceChildren();
    host.hidden = !rows.length;
    if (host.hidden) return;
    const title = node('strong', 'ms-label', 'LoRA · ' + rows.length);
    const list = node('div', 'ms-stack');
    host.append(title, list);
    const cards = rows.map(row => {
      const card = node('div', 'ms-lora');
      const cover = node('span', 'ms-cover', '无图');
      const name = node('div', 'ms-name', row.name);
      const model = row.model_weight ?? row.strength ?? row.weight;
      const clip = row.clip_weight ?? row.clipStrength;
      const weight = node('span', 'ms-weight', model ?? '—');
      weight.title = '模型权重';
      if (row.stage) weight.append(node('small', '', String(row.stage).toUpperCase()));
      if (clip != null && clip !== model) weight.append(node('small', '', 'CLIP ' + clip));
      card.append(cover, name, weight);
      list.append(card);
      return {cover, name};
    });
    const names = rows.map(row => row.name);
    const key = JSON.stringify(names);
    const view = session;
    try {
      if (view.stack?.key !== key) view.stack = {key, request:post(base + 'lora-info', {names})};
      const {items} = await view.stack.request;
      if (!list.isConnected) return;
      const pending = [];
      items.forEach((info, i) => {
        const {name, cover} = cards[i];
        if (info.warning) return name.append(node('small', '', info.warning));
        name.textContent = info.model_name || info.name;
        name.title = info.rel;
        if (info.model_name && info.model_name !== info.name) name.append(node('small', '', info.name));
        pending.push({cover,info});
      });
      async function next() {
        while (list.isConnected && pending.length) {
          const {cover, info} = pending.shift();
          await loadCover(cover, info);
        }
      }
      await Promise.all([next(), next(), next()]);
    } catch (err) {
      if (view.stack?.key === key) view.stack = null;
      title.append(node('small', '', '预览不可用'));
      title.title = message(err);
    }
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
    const panels = win.agentBridgePanels;
    el('shelfDetailTest').hidden = !win.TestCenter || !panels?.localAdmin?.() ||
      !panels.list().some(panel => panel.id === 'extractor') ||
      !(effective(item,'positive') || effective(item,'negative'));
    const modelInfo = el('shelfModelInfo');
    const workflow = item.workflow_name || item.auto?.workflow_name || item.workflow_match || item.auto?.workflow_match;
    const models = item.auto?.model_chain?.join(' → ') || item.auto?.model || item.model;
    modelInfo.replaceChildren(node('strong','',evidence(item)));
    if (models) modelInfo.append(node('span','',models));
    const recipe = item.auto?.bridge_style;
    if (recipe) {
      for (const side of ['moss','k2']) {
        for (const suffix of ['', '_all']) {
          const text = recipe[side + suffix];
          if (!text) continue;
          const label = '复制 ' + side.toUpperCase() + (suffix ? ' 含固定加速' : ' 画风');
          modelInfo.append(button(label, label, () => copy(text)));
        }
      }
    }
    if (workflow) modelInfo.append(node('span','',(item.workflow_name ? '工作流 · ' : '匹配 · ') + workflow));
    modelInfo.hidden = false;
    void renderLoras(item.auto?.loras);
    const unsaved = editing && manualDrafts.get(manualKey(item));
    if (unsaved) detailStatus('已恢复未保存的补录');
    el('shelfDetailSource').textContent = item.auto?.warning || item.auto?.source || item.source || '未识别来源';
    for (const name of ['positive','negative']) {
      const text = effective(item, name), automatic = original(item, name);
      highlight(el('shelf-' + name), text || '（空）');
      el('shelf-copy-' + name).disabled = !text;
      highlight(el('shelf-auto-' + name), automatic || '（未提取）');
      const field = el('shelf-manual-' + name), enabled = el('shelf-override-' + name);
      enabled.checked = unsaved ? unsaved[name].enabled : editing && item.manual?.[name] != null;
      field.value = unsaved ? unsaved[name].text : enabled.checked ? item.manual[name] : '';
      field.disabled = !enabled.checked; field.placeholder = enabled.checked ? '留空保存为空文本' : '未勾选时沿用自动值';
    }
    const data = settings(item);
    const parameters = {...data};
    if (item.auto?.model) parameters.model = item.auto.model;
    if (item.auto?.loras?.length) parameters.loras = item.auto.loras;
    if (recipe) parameters.bridge_style = recipe;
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
      manualDrafts.delete(manualKey(item));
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
    pointer = null;
    el('previewExport').hidden = el('previewExportInfo').hidden = el('shelfDragStatus').hidden = true;
    if (confirmState) closeConfirm(false);
    win.ShelfReroll?.clear();
    cancelWipe();
    el('shelfDiffToggle').hidden = true;
    el('shelfDiffToggle').setAttribute('aria-expanded','false');
    if (compareFlash) { clearInterval(compareFlash); compareFlash = null; }
    var diffBox = el('shelfCompareDiff'); if (diffBox) { diffBox.hidden = true; diffBox.replaceChildren(); }
    el('shelfRerollOpen').onclick = null;
    const stage = el('shelfLightboxStage');
    release(stage.firstElementChild); stage.replaceChildren(); delete stage.dataset.unavailable;
    el('shelfExtraActions').replaceChildren(); el('shelfDetailNotes').replaceChildren();
    el('shelfLoras').replaceChildren();
    el('shelfDetailPanel').hidden = true; current = null;
  }
  const stageView = el('shelfLightboxStage');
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
  function positionPhotos(animate) {
    const image = pair ? pair.images[pair.index] : stageView.firstElementChild;
    if (!image || image.tagName !== 'IMG') return;
    if (!pair && image.naturalWidth && image.naturalHeight && stageView.clientWidth && stageView.clientHeight) {
      // object-fit:contain can leave letterboxing on either axis. Bound the visible pixels, not the img box.
      const factor = zoom / pixelZoom(image, stageView);
      const clamp = (value, viewport, size) => {
        const edge = Math.abs(size - viewport) / 2 + Math.min(size, viewport) * .12;
        return Math.max(-edge, Math.min(edge, value));
      };
      dx = clamp(dx, stageView.clientWidth, image.naturalWidth * factor);
      dy = clamp(dy, stageView.clientHeight, image.naturalHeight * factor);
    }
    for (const photo of pair && !pair.side && pair.single < 0 ? pair.images : [image]) {
      const factor = pair?.actual ? pixelZoom(photo,photo.parentElement) : zoom;
      photo.style.transition = animate ? 'transform var(--motion-fast) var(--ease)' : 'none';
      photo.style.transform = 'translate(-50%, -50%) translate3d(' + dx + 'px,' + dy + 'px,0) scale(' + factor + ')';
    }
  }
  function scale(next, event, actualPixels = false) {
    const img = pair ? pair.images[pair.index] : stageView.firstElementChild;
    if (!img || img.tagName !== 'IMG') return;
    const pane = pair ? pair.panes[pair.index] : stageView;
    const ratio = pixelZoom(img, pane);
    const minimum = pair ? Math.min(.1, ratio) : Math.min(.75, zoom);
    const factor = actualPixels ? ratio : Math.max(minimum, next);
    if (!Number.isFinite(factor)) return;
    if (next === 1 && !event) dx = dy = 0;
    else {
      const rect = (pair && event?.target?.closest?.('.ms-pane') || pane).getBoundingClientRect?.();
      const x = rect && event ? event.clientX - rect.left - rect.width / 2 : 0;
      const y = rect && event ? event.clientY - rect.top - rect.height / 2 : 0;
      dx = x - (x - dx) * (factor / zoom);
      dy = y - (y - dy) * (factor / zoom);
    }
    zoom = factor;
    positionPhotos(!pointer);
    el('shelfZoomReset').textContent = zoom === 1 && !pair?.actual ? '适应' : Math.round(zoom / ratio * 100) + '%';
  }
  function actual() {
    if (pair) pair.actual = true;
    dx = dy = 0;
    scale(1, null, true);
  }
  function fit() { if (pair) pair.actual = false; scale(1); }
  function changeZoom(next, event) { if (pair) pair.actual = false; scale(next,event); }
  if (win.ResizeObserver) {
    new win.ResizeObserver(() => {
      if (!pair && box.open) positionPhotos(false);
    }).observe(stageView);
  }
  stageView.ondblclick = e => {
    if (e.target.tagName === 'VIDEO' || e.target.closest?.('button,input')) return;
    activatePane(e);
    if (zoom === 1 && !pair?.actual) actual(); else fit();
  };
  stageView.onpointerdown = e => {
    if (pointer || e.button !== 0 || e.altKey || el('shelfZoom').hidden || e.target.closest('button,input')) return;
    activatePane(e);
    if (pair && !pair.line.hidden && (!pair.follow || zoom === 1) && Math.abs(e.clientX - pair.line.getBoundingClientRect().left) < 22) {
      pointer = {id:e.pointerId, wipe:true};
    } else {
      pointer = {id:e.pointerId, x:e.clientX-dx, y:e.clientY-dy};
    }
    if (!e.target.draggable || e.target.tagName !== 'IMG') e.preventDefault();
    stageView.setPointerCapture(e.pointerId);
  };
  let wipeFrame = null, wipeX = 0;
  function cancelWipe() {
    if (wipeFrame != null) win.cancelAnimationFrame(wipeFrame);
    wipeFrame = null;
  }
  function queueWipe(x) {
    wipeX = x;
    if (wipeFrame != null) return;
    wipeFrame = win.requestAnimationFrame(() => {
      wipeFrame = null;
      if (!pair || pair.line.hidden) return;
      const rect = stageView.getBoundingClientRect();
      if (rect.width) {
        pair.slider.value = Math.min(100,Math.max(0,100*(wipeX-rect.left)/rect.width));
        pair.slider.oninput();
      }
    });
  }
  stageView.onpointermove = e => {
    if (!pointer && pair?.follow && !pair.line.hidden && e.pointerType==='mouse' && !e.target.closest?.('.ms-pair-tools')) {
      queueWipe(e.clientX);
    }
    if (!pointer || pointer.id !== e.pointerId) return;
    if (pointer.wipe && pair) {
      queueWipe(e.clientX);
    } else if (!pointer.wipe) {
      dx = e.clientX-pointer.x; dy = e.clientY-pointer.y;
      positionPhotos(false);
      pointer.x = e.clientX - dx;
      pointer.y = e.clientY - dy;
    }
  };
  stageView.onpointerup = stageView.onpointercancel = stageView.onlostpointercapture = e => {
    if (pointer?.id === e.pointerId) pointer = null;
  };

  async function copyCanvas(canvas) {
    if (!navigator.clipboard?.write || !win.ClipboardItem) throw Error('需要本机安全页面和剪贴板权限');
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw Error('转为 PNG 失败');
    await navigator.clipboard.write([new win.ClipboardItem({'image/png': blob})]);
  }

  async function copyPhoto(photo) {
    await photo.decode();
    if (photo.naturalWidth * photo.naturalHeight > 32000000) throw Error('原图超过 3200 万像素');
    const canvas = doc.createElement('canvas');
    canvas.width = photo.naturalWidth; canvas.height = photo.naturalHeight;
    canvas.getContext('2d').drawImage(photo, 0, 0);
    return copyCanvas(canvas);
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
    const items = Array.isArray(source) ? [...source] : selection();
    if (items.length !== 2 || items.some(i => i.kind !== 'image')) {
      status('请勾选两张图片，目前已选 ' + items.length + ' 项。', true); return;
    }
    clearStage();
    const panes = items.map(() => node('div', 'ms-pane'));
    const images = items.map(item => media(item,true));
    const line = node('span','ms-wipe'), slider = node('input','ms-slider');
    slider.type = 'range'; slider.step = '0.01'; slider.value = 50;
    pair = {items,panes,images,line,slider,side:false,single:-1,follow:true,index:0,mode:'wipe'};
    slider.onkeydown = e => {
      const delta = {ArrowLeft:-1,ArrowDown:-1,ArrowRight:1,ArrowUp:1}[e.key];
      if (!delta) return;
      e.preventDefault();
      slider.value = Number(slider.value) + delta * (e.shiftKey ? 10 : 1);
      slider.oninput();
    };
    session = {items,index:0,external:true};
    box.classList.add('ms-compare');
    const values = {wipe:50,blend:50};
    const amount = node('span','ms-blend-amount');
    slider.oninput = () => {
      cancelWipe();
      if (slider.hidden) return;
      const value = Number(slider.value);
      values[pair.mode] = value;
      if (pair.mode === 'blend') {
        panes[1].style.opacity = String(value / 100);
        amount.textContent = 'B ' + Math.round(value) + '%';
      } else {
        line.style.transform = 'translate3d(' + value + '%,0,0)';
        panes[1].style.clipPath = 'inset(0 0 0 ' + value + '%)';
      }
    };
    const modes = [['wipe','擦除'],['blend','叠化'],['side','并排'],['flash','闪切'],['a','A'],['b','B']];
    const actions = modes.map(([mode,name]) => button(name,
      mode === 'flash' ? '每 0.6 秒交替显示 A / B' : name+'视图', () => {
        pair.mode = pair.mode === mode ? 'wipe' : mode;
        draw();
      }));
    const follow = button('锁定位置','跟随鼠标或锁定分割位置',() => {
      cancelWipe();
      pair.follow = !pair.follow;
      paintFollow();
    });
    function paintFollow() {
      follow.textContent = pair.follow ? '锁定位置' : '跟随鼠标';
      follow.setAttribute('aria-pressed',String(pair.follow));
    }
    const diff = el('shelfCompareDiff'), toggle = el('shelfDiffToggle');
    toggle.hidden = items.some(i => i.external && !i.scope);
    toggle.onclick = () => {
      if (diff.hidden) renderCompareDiff(items[0],items[1]);
      else diff.hidden = true;
      toggle.setAttribute('aria-expanded',String(!diff.hidden));
    };
    const swap = button('⇄','交换 A 和 B',() => {
      items.reverse(); images.reverse(); draw();
      if (!diff.hidden) renderCompareDiff(items[0],items[1]);
    });
    function draw() {
      cancelWipe();
      if (compareFlash) { clearInterval(compareFlash); compareFlash = null; }
      const mode = pair.mode;
      const blend = mode === 'blend', wipe = mode === 'wipe';
      pair.side = mode === 'side';
      pair.single = ['a','b'].indexOf(mode);
      pair.index = Math.max(0,pair.single);
      pair.views = panes.map(()=>({zoom:1,dx:0,dy:0,actual:false}));
      actions.forEach((b,i)=>b.setAttribute('aria-pressed',String(mode === modes[i][0])));
      panes.forEach((pane,i) => {
        const label = (i ? 'B · ' : 'A · ') + items[i].relative;
        const title = node('span','ms-compare-name',label); title.title = label;
        images[i].draggable = false;
        Object.assign(images[i].style,{width:'100%',height:'100%',transform:'translate(-50%, -50%)',
          position:'absolute',left:'50%',top:'50%'});
        pane.hidden = mode === 'flash' ? i !== 0 : pair.single >= 0 && pair.single !== i;
        pane.style.clipPath = pane.style.opacity = '';
        pane.style.willChange = i === 1 && wipe ? 'clip-path' : '';
        pane.replaceChildren(images[i],title);
      });
      if (mode === 'flash') {
        compareFlash = setInterval(() => { for (const pane of panes) pane.hidden = !pane.hidden; },600);
      }
      stageView.classList.toggle('side',pair.side);
      line.hidden = follow.hidden = !wipe;
      slider.hidden = !wipe && !blend;
      amount.hidden = !blend;
      paintFollow();
      slider.value = values[mode] ?? 50;
      slider.setAttribute('aria-label',blend ? 'B 图不透明度' : '分割位置');
      slider.oninput(); fit();
    }
    el('shelfDetailName').textContent = '双图对比';
    const controls = node('div','ms-line ms-pair-tools');
    controls.append(...actions,swap,follow,slider,amount);
    el('shelfZoom').hidden = false;
    stageView.append(...panes,line,controls);
    box.showModal(); draw(); stageView.focus();
  }
  async function renderCompareDiff(a, b) {
    const owner = pair;
    const request = owner.diffRequest = {};
    var host = el('shelfCompareDiff');
    if (!host) return;
    host.hidden = false;
    host.replaceChildren();
    host.append(node('div', 'hint', '正在比较已解析参数…'));
    try {
      var data = await post(base + 'diff', { a: ref(a), b: ref(b) });
      if (pair !== owner || request !== owner.diffRequest) return;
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
      if (pair !== owner || request !== owner.diffRequest) return;
      host.replaceChildren(node('div', 'hint', '参数差异读取失败：' + (e && e.message ? e.message : String(e))));
    }
  }
  el('shelfCompare').onclick = () => {
    if (!selecting) return setSelecting(true);
    startCompare();
  };
  el('shelfClearSelection').onclick = () => { selected.clear(); syncSelection(); };
  doc.addEventListener('keydown', e => {
    // The navigation drawer can rebuild its buttons before Escape bubbles to the document.
    if (e.defaultPrevented || e.isComposing || !active() || menuOpen() || box.open || busy ||
        doc.querySelector?.('dialog[open]') || e.composedPath?.().some(node => node.tagName === 'NAV')) return;
    if (e.key === 'Escape' && selecting) {
      e.preventDefault();
      if (marquee) finishMarquee(false); else setSelecting(false);
      return;
    }
    if (!rows.length || trash || e.altKey || e.ctrlKey || e.metaKey ||
        e.target.isContentEditable || /^(INPUT|SELECT|TEXTAREA|VIDEO)$/.test(e.target.tagName)) return;
    const remove = !e.repeat && shortcutAction(e) === 'delete';
    if (!remove && !['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.code)) return;
    const frames = [...grid.querySelectorAll('.ms-frame')];
    if (!frames.length) return;
    const index = frames.indexOf(doc.activeElement);
    // Each button is positioned relative to its own figure. Compare the grid items themselves.
    const firstRow = frames[0].parentElement.offsetTop;
    const nextRow = frames.findIndex(frame => frame.parentElement.offsetTop !== firstRow);
    const cols = nextRow < 0 ? frames.length : nextRow;
    const move = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-cols, ArrowDown:cols, Home:-frames.length, End:frames.length}[e.code];
    if (move != null) {
      e.preventDefault();
      frames[Math.max(0,Math.min(frames.length-1,index < 0 && e.code !== 'End' ? 0 : index+move))].focus();
    } else if (remove && index >= 0) {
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
    el('shelfModelInfo').hidden = true;
    el('shelfPrev').disabled = index === 0;
    el('shelfNext').disabled = index === session.items.length - 1;
    el('shelfPosition').textContent = `${index + 1} / ${session.items.length}`;
    el('shelfDetailName').textContent = label(item);
    el('shelfDetailPath').textContent = [item.relative,info(item)].filter(Boolean).join(' · ');
    const stage = el('shelfLightboxStage'), original = media(item, true);
    box.classList.toggle('ms-preview-only', !!item.previewOnly);
    stage.append(original);
    if (versioned(item) || listed.includes(item)) drag(original, item);
    else if (item.kind === 'image') original.draggable = false;
    el('previewExport').hidden = !versioned(item) || item.kind !== 'image';
    updateExportInfo();
    el('shelfCopyImage').hidden = item.kind !== 'image';
    if (original.hidden) stage.dataset.unavailable = '无法预览';
    el('shelfZoom').hidden = item.kind !== 'image';
    if (item.kind === 'image') original.onload = () => {
      if (stage.firstElementChild === original) positionPhotos(false);
    };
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
    current = item;
    if (!item.previewOnly) renderFields(item);
    return true;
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
    box.classList.remove('ms-preview-only');
    if (immersive) fullscreen(false);
    if (pair) {
      pair.images.forEach(release); pair = null;
      box.classList.remove('ms-compare'); stageView.classList.remove('side');
    }
    clearStage(); stopPreview();
    if (box.open) box.close();
  }
  function leave() {
    close(); clearTimeout(tagTimer); if (typeof gallerySearch !== 'undefined') clearTimeout(gallerySearch);
    listRequest?.abort();
    if (!legacy) endPage();
    if (legacy) { grid.querySelectorAll('video').forEach(release); return; }
    if (selecting && restoreTools) showTools(true);
    selecting = bulkOpen = false; clearGrid(); selected.clear(); errors.clear(); syncSelection();
  }
  el('shelfSource').onchange = () => { folder = ''; return load(true); };
  el('shelfSourceAdd').onclick = () => {
    const form = el('shelfFolderForm'); form.hidden = !form.hidden;
    if (!form.hidden) el('shelfPath').focus();
  };
  el('shelfFolderForm').onsubmit = e => { e.preventDefault(); return changeSource('add'); };
  el('shelfSourceRemove').onclick = () => changeSource('remove');
  el('shelfTag').oninput = () => { clearTimeout(tagTimer); tagTimer = setTimeout(() => load(true), 240); };
  el('shelfTrash').onclick = () => { setSelecting(false); trash = !trash; modes(); return load(true); };
  el('shelfPendingBuild').onclick = () => load(true);
  let densityFrame;
  el('shelfDensity').oninput = e => {
    const width = e.target.value + 'px';
    if (densityFrame) win.cancelAnimationFrame(densityFrame);
    densityFrame = win.requestAnimationFrame(() => {
      densityFrame = null;
      const visible = [];
      if (doc.documentElement.dataset.motion === 'on' && active()) {
        const viewport = results.getBoundingClientRect();
        for (const {figure} of cards.values()) {
          const before = figure.getBoundingClientRect();
          if (before.top >= viewport.bottom || visible.length >= 80) break;
          if (before.bottom > viewport.top) visible.push({figure,before});
        }
      }
      // Batch the new bounds before starting animations to avoid a layout flush per card.
      const animations = visible.flatMap(({figure}) => figure.getAnimations?.() || []);
      for (const animation of animations) if (animation.id === 'density') animation.cancel();
      grid.style.setProperty('--ms-width',width);
      for (const item of visible) item.after = item.figure.getBoundingClientRect();
      for (const {figure,before,after} of visible) {
        if (after.width) figure.animate?.([{translate:(before.left-after.left)+'px '+(before.top-after.top)+'px',
          scale:String(before.width/after.width),transformOrigin:'top left'},{translate:'0 0',scale:'1',transformOrigin:'top left'}],
          {id:'density',duration:190,easing:'cubic-bezier(.2,.8,.3,1)'});
      }
    });
  };
  el('shelfSelectAll').onclick = () => {
    const all = rows.filter(versioned);
    if (!trash) selecting = true;
    if (selected.size === maxBatch || all.every(i => selected.has(key(i)))) selected.clear();
    else {
      for (const item of all) { if (selected.size === maxBatch) break; selected.set(key(item),item); }
      if (all.length > maxBatch) status('一次最多选择 100 项，已选前 100 项。');
    }
    syncSelection();
  };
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
    const labelText = action === 'copy' ? '复制' : '重命名';
    if (!win.confirm('确认' + labelText + '所选 ' + items.length + ' 个文件？目标同名文件会被拒绝覆盖。')) return;
    try {
      const res = await post(base + 'files', payload);
      const failed = (res.results || []).filter(function (r) { return !r.ok; });
      status(labelText + '完成：成功 ' + res.success + '，失败 ' + res.failed + (failed.length ? '（' + (failed[0].error || failed[0].code) + '）' : ''), res.failed > 0);
      if (res.success > 0) await load(true);
    } catch (e) { status(message(e), true); }
  }
  const moveDialog = el('shelfMove'), moveSource = el('shelfMoveSource'), movePath = el('shelfMovePath');
  let movePlan, browseId = 0;
  async function browseTarget(path) {
    const id = ++browseId, bar = el('shelfMoveFolders');
    movePath.value = path;
    bar.replaceChildren();
    el('shelfMoveStatus').textContent = '';
    if (path) {
      bar.append(button('根目录','返回目标根目录',() => browseTarget('')),
        button('↑ 上一级','返回上一级',() => browseTarget(path.split('/').slice(0,-1).join('/'))));
    }
    try {
      const data = await post(base+'destinations',{scope:moveSource.value, folder:path});
      if (id !== browseId || !moveDialog.open) return;
      for (const child of data.folders) {
        bar.append(button(child,'进入 '+child,() => browseTarget([path,child].filter(Boolean).join('/'))));
      }
    } catch (e) { if (id === browseId) el('shelfMoveStatus').textContent = message(e); }
  }
  function planMove(whole) {
    if (busy || listRequest || trash || moveDialog.open) return;
    const scope = filters().scope;
    const source = sources.find(s => s.scope === scope);
    if (whole && (!source || !snapshot || !folderMediaCount)) return status('当前目录没有可移动的图片或视频。',true);
    const items = selection().filter(versioned);
    if (!whole && !items.length) return;
    movePlan = whole ? {scope,folder,snapshot,count:folderMediaCount} : {items:items.map(ref)};
    el('shelfMoveTitle').textContent = whole ? '转移整个目录' : '移动所选';
    el('shelfMoveSummary').textContent = whole ?
      `「${source.name}/${folder}」下全部 ${folderMediaCount} 个图片和视频，含子目录及未加载项，忽略筛选。` +
      (folder ? '保留本级文件夹及子目录结构。' : '保留子目录结构。') + '其他文件及空目录保留在原处。' :
      `将所选 ${items.length} 个文件直接移入目标目录。`;
    moveSource.replaceChildren();
    for (const src of sources.filter(s => s.available !== false)) {
      const opt = node('option','',src.name);
      opt.value = src.scope; moveSource.append(opt);
    }
    if (source) moveSource.value = scope;
    if (whole && !folder) {
      const other = sources.find(s => s.scope !== scope && s.available !== false);
      if (other) moveSource.value = other.scope;
    }
    moveDialog.showModal();
    return browseTarget('');
  }
  moveSource.onchange = () => browseTarget('');
  movePath.oninput = () => { ++browseId; el('shelfMoveFolders').replaceChildren(); };
  el('shelfBatchMove').onclick = () => planMove(false);
  el('shelfMoveFolder').onclick = () => planMove(true);
  el('shelfMoveCancel').onclick = () => moveDialog.close();
  el('shelfMoveForm').onsubmit = async e => {
    e.preventDefault();
    if (busy || !movePlan || !moveDialog.open) return;
    const payload = {...movePlan,action:'move',confirm:true,target_scope:moveSource.value,target_rel:movePath.value.trim()};
    busy = true; syncSelection();
    ++browseId;
    moveDialog.close(); movePlan = null;
    status('正在移动，请等待完成…');
    let res;
    try {
      res = await api(base+'files',{method:'POST',body:JSON.stringify(payload),timeout:0});
    } catch (err) { status(message(err),true); }
    finally { busy = false; syncSelection(); }
    if (!res) return;
    if (active() && (res.success || refreshDue)) {
      await load(true);
      if (payload.items && res.failed && selecting) {
        for (const [i,r] of res.results.entries()) {
          const card = cards.get(key(r));
          if (r.ok || !card || card.item.version !== payload.items[i]?.version) continue;
          selected.set(key(r),card.item);
          errors.set(key(r),r.error);
        }
        syncSelection();
      }
    }
    const failed = (res.results || []).filter(r => !r.ok);
    const first = failed[0];
    status(`移动完成 · 成功 ${res.success}，未移动 ${res.failed}` +
      (first ? ' · '+first.relative+'（'+first.error+'）' : ''), !!res.failed);
    el('shelfNotice').title = failed.map(r => r.relative+' · '+r.error).join('\n');
  };
  if (el('shelfBatchCopy')) el('shelfBatchCopy').onclick = () => batchFileAction('copy');
  if (el('shelfBatchRename')) el('shelfBatchRename').onclick = () => batchFileAction('rename');
  el('shelfDetailRecycle').onclick = () => current && runBatch('recycle',[current]);
  el('shelfDetailSave').onclick = () => saveEdit(false);
  el('shelfDetailClear').onclick = () => saveEdit(true);
  for (const name of ['positive','negative']) {
    el('shelf-manual-' + name).oninput = rememberManual;
    el('shelf-override-' + name).onchange = e => {
      rememberManual();
      const field = el('shelf-manual-' + name);
      field.disabled = !e.target.checked;
      field.placeholder = field.disabled ? '未勾选时沿用自动值' : '留空保存为空文本';
      if (!field.disabled) field.focus();
    };
    el('shelf-copy-' + name).onclick = () => current && copy(effective(current,name));
  }
  el('shelfCopyAuto').onclick = () => current && copy(['positive','negative'].map(name => original(current,name)).filter(Boolean).join('\n\n'));
  el('shelfCopySettings').onclick = () => copy(el('shelfDetailSettings').textContent);
  el('shelfDetailTransfer').onclick = () => {
    if (!current || busy || typeof transferEdit !== 'function') return;
    const data = draft(current); close(); transferEdit(data);
  };
  el('shelfDetailTest').onclick = () => {
    if (!current || busy || el('shelfDetailTest').hidden) return;
    const {positive,negative} = draft(current);
    if (win.TestCenter.open({positive,negative})) close();
    else detailStatus('请检查测试中心是否启用及本机管理员权限。',true);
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
  function refreshMarkFilters() {
    const {marked, tagged, noted, tag, color} = filters();
    if (!(marked || tagged || noted || tag || color)) return;
    clearTimeout(tagTimer);
    tagTimer = setTimeout(() => { if (active()) load(true); }, 180);
  }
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
    refreshMarkFilters();
  });
  win.addEventListener('blur', stopPreview);
  const observer = new win.MutationObserver(() => { if (!active()) leave(); });
  observer.observe(tab, {attributes:true, attributeFilter:['class']});
  observer.observe(tab.closest('main'), {attributes:true, attributeFilter:['hidden']});
  const copies = new Map(), chosenCopies = new Map();
  let exportMode = 'original', listed = [], shareJob = 0, listGeneration = 0;
  const shareEnabled = () => exportMode !== 'original';
  const listScope = () => exportMode === 'encrypted' ? 'encrypted' : 'share';
  function updateExportInfo() {
    const encrypted = exportMode === 'encrypted';
    el('shelfExportInfo').hidden = !encrypted;
    const info = el('previewExportInfo');
    info.hidden = el('previewExport').hidden;
    info.textContent = '直接拖动平移 · Alt 或长按拖出' + (encrypted ? ' · ' + el('shelfExportInfo').textContent : '');
  }
  function setExportMode(mode, generate = false) {
    if (!['original','share','encrypted'].includes(mode)) return;
    win.dispatchEvent(new CustomEvent('shelf:export-mode', {detail:mode}));
    el('shelfDragStatus').hidden = true;
    const previous = listScope();
    exportMode = mode;
    el('shelfExport').value = el('previewExport').value = mode;
    el('cleanShare').checked = mode === 'share';
    el('encryptedShare').checked = mode === 'encrypted';
    el('makeShares').hidden = !shareEnabled();
    el('makeShares').disabled = false;
    shareJob++;
    el('shareProgress').textContent = el('shareProgress').title = '';
    updateExportInfo();
    listGeneration++;
    const refresh = !el('sharePanel').hidden && previous !== listScope();
    if (refresh) {
      el('sharePanel').hidden = true;
      el('shareList').setAttribute('aria-expanded','false');
    }
    if (generate && shareEnabled()) return createCopies();
    if (refresh) return listCopies();
  }
  function shareFor(item, mode) {
    if (item.scope === mode) return Promise.resolve(item);
    if (item.kind !== 'image') throw Error('分享副本仅支持静态图片');
    const id = JSON.stringify([mode,item.scope,item.relative,item.version]);
    if (!copies.has(id)) {
      const request = post(base+'copies', {...ref(item), mode}).then(row => {
        if (row?.scope !== mode || row.kind !== 'image') throw Error('分享副本类型不符');
        return row;
      }).catch(error => {
        if (copies.get(id) === request) copies.delete(id);
        throw error;
      });
      copies.set(id,request);
    }
    return copies.get(id);
  }
  function beginExport(id) {
    if (marquee?.id === id) finishMarquee(false);
    if (pointer?.id === id) {
      pointer = null;
      if (stageView.hasPointerCapture?.(id)) stageView.releasePointerCapture(id);
    }
  }
  async function listCopies(append = false) {
    const panel = el('sharePanel'), host = el('shareGrid');
    const generation = ++listGeneration, scope = listScope();
    try {
      const result = await read('copies',{scope,offset:append ? listed.length : 0});
      if (generation !== listGeneration) return;
      panel.hidden = false;
      el('shareList').setAttribute('aria-expanded','true');
      if (!append) {
        listed = []; chosenCopies.clear();
        for (const img of host.querySelectorAll('img')) release(img);
        host.replaceChildren();
      }
      el('sharePath').onclick = () => copy(result.directory);
      el('shareTotal').textContent = (scope === 'encrypted' ? '加密配方' : '无数据副本') + ' · ' + result.count;
      for (const item of result.items) {
        item.external = true; item.source = scope;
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
    } catch(e) { if (generation === listGeneration) el('shareProgress').textContent = message(e); }
  }
  async function createCopies() {
    if (el('makeShares').disabled || !shareEnabled()) return;
    const items = selection(), out = el('shareProgress'), mode = exportMode;
    if (!items.length) { out.textContent = '尚未选择图片'; return listCopies(); }
    const job = ++shareJob;
    el('makeShares').disabled = true;
    let success = 0;
    const failed = [];
    try {
      for (const [index,item] of items.entries()) {
        if (job !== shareJob) return;
        out.textContent = '正在生成 ' + (index+1) + ' / ' + items.length;
        try {
          await shareFor(item,mode);
          success++;
        } catch(error) { failed.push(label(item) + ' · ' + message(error)); }
      }
      if (job !== shareJob) return;
      out.textContent = '已处理 ' + success + ' 张' + (failed.length ? '，失败 ' + failed.length + ' 张 · ' + failed[0] : '');
      out.title = failed.join('\n');
      await listCopies();
    } finally { if (job === shareJob) el('makeShares').disabled = false; }
  }
  el('shelfExport').onchange = el('previewExport').onchange = e => setExportMode(e.target.value);
  el('cleanShare').onchange = () => setExportMode(el('cleanShare').checked ? 'share' : 'original', true);
  el('encryptedShare').onchange = () => setExportMode(el('encryptedShare').checked ? 'encrypted' : 'original', true);
  el('makeShares').onclick = createCopies;
  el('moreShares').onclick = () => listCopies(true);
  el('shareList').onclick = () => {
    if (el('sharePanel').hidden) return listCopies();
    listGeneration++;
    el('sharePanel').hidden = true;
    el('shareList').setAttribute('aria-expanded','false');
  };
  win.MediaShelf = {load, open, close, copyCanvas, exportMode:() => exportMode, shareFor, beginExport,
    clearShareCache:() => copies.clear(), compareImages:startCompare};
  win.MediaShelf.openPeriod = openPeriod;
})(window, document);
