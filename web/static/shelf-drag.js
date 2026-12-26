// Desktop: only opaque, short-lived tickets cross the WebView boundary.
// Browser: dragstart is synchronous. Never fall back to a URL or a partial batch.
(() => {
  'use strict';
  const trusted = () => window === window.top && location.protocol === 'http:' &&
    ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname) &&
    ['/', '/index.html'].includes(location.pathname) && !document.hidden;
  const bridge = window === window.top && window.chrome?.webview;
  const bound = new WeakMap();
  let doc = '', current, lastCopy;

  function notify(text) {
    if (typeof window.toast === 'function') window.toast(text);
    else {
      const status = document.getElementById('galMeta');
      if (status) status.textContent = text;
    }
  }

  function reset() {
    if (!current) return;
    current.controller.abort();
    clearTimeout(current.timer);
    current = null;
  }
  for (const event of ['blur', 'pagehide', 'pointerup', 'pointercancel', 'dragend'])
    window.addEventListener(event, reset, true);
  document.addEventListener('visibilitychange', reset);

  function describe(item) {
    const {scope, relative, version, kind, size, name} = item;
    if (![scope, version].every(s => typeof s === 'string' && s.trim() && s.length <= 256 &&
        !/[/\x5c\x00-\x1f\x7f]/.test(s)) || typeof relative !== 'string' || relative.length > 2048 ||
        /[:\x5c\x00-\x1f\x7f]/.test(relative) || relative.split('/').some(p => !p || /[. ]$/.test(p)) ||
        !['image','video'].includes(kind) || !Number.isSafeInteger(size) || size < 0 ||
        name !== relative.split('/').pop() || !/\.(png|jpe?g|gif|bmp|webp|mp4|webm|mov|mkv)$/i.test(name))
      throw new Error('invalid media');
    // Rebuild the URL from the identity; never fetch an item-provided path or URL.
    return {key:{scope, relative, version}, name, kind, size};
  }

  function within(element, target) {
    return target === element || !!element?.contains?.(target);
  }

  // A card's media is inside its action button. Only that media's own target
  // (including a target nested inside it) may pass the button guard. The
  // lightbox media has no button ancestor and therefore remains draggable.
  function mediaFrameException(element, target) {
    const frame = element?.parentElement;
    return /^(IMG|VIDEO)$/.test(element?.tagName || '') && within(element, target) &&
      frame?.tagName === 'BUTTON' && frame.classList?.contains('ms-frame');
  }

  function blockedControl(element, target) {
    const control = target?.closest?.('a,button,input,textarea,select,[contenteditable=true]');
    return !!control && !mediaFrameException(element, target);
  }

  function selection(item, getSelected) {
    const source = describe(item);
    const selected = getSelected?.() ?? [];
    if (!Array.isArray(selected)) throw new Error('invalid selection');
    const hasSource = selected.some(x => x.scope === source.key.scope && x.relative === source.key.relative);
    if (!hasSource) return [source];
    if (selected.length > 64) throw new Error('too many files');
    const rows = selected.map(describe);
    const keys = rows.map(row => JSON.stringify(row.key));
    if (!keys.includes(JSON.stringify(source.key)) || new Set(keys).size !== keys.length)
      throw new Error('stale or duplicate selection');
    return rows;
  }

  async function webFiles(rows, signal) {
    const files = [];
    // Bound the live File set; the desktop path never buffers media bytes.
    if (rows.reduce((sum, row) => sum + row.size, 0) > 128 * 1024 * 1024) throw new Error('too large');
    for (const {key, size, name, kind} of rows) {
      const response = await fetch('/api/gallery/file?' + new URLSearchParams(key), {
        signal, credentials:'same-origin', redirect:'error', cache:'no-store', mode:'same-origin'
      });
      if (response.status !== 200 || response.headers.get('Content-Length') !== String(size))
        throw new Error('stale media');
      const blob = await response.blob();
      if (blob.size !== size || !blob.type.startsWith(kind + '/')) throw new Error('media mismatch');
      files.push(new File([blob], name, {type:blob.type}));
    }
    return files;
  }

  function deliver(drag) {
    if (drag !== current || !trusted() || !drag.element.isConnected || !drag.ticket || !drag.press ||
        drag.doc !== doc || drag.sent) return;
    drag.sent = true;
    lastCopy = drag.press;
    bridge.postMessage('shelf-copy ' + drag.press + ' ' + drag.ticket);
  }
  if (bridge) bridge.addEventListener('message', e => {
    if (typeof e.data !== 'string') return;
    const m = /^shelf-(ready|arm|failed) ([0-9a-f]{32})$/.exec(e.data);
    if (!m) return;
    if (m[1] === 'ready') { reset(); doc = m[2]; }
    if (m[1] === 'arm' && current && doc && trusted()) {
      current.press = m[2];
      deliver(current);
    }
    if (m[1] === 'failed' && m[2] === lastCopy) notify('拖放未完成，请刷新图库后重试。');
  });

  async function prepare(drag, rows) {
    const signal = drag.controller.signal;
    if (bridge) {
      if (!drag.doc) throw new Error('desktop not ready');
      const result = await fetch('/api/desktop/gallery-ticket', {
        method:'POST', credentials:'same-origin', mode:'same-origin', redirect:'error', signal,
        headers:{'Content-Type':'application/json'}, cache:'no-store',
        body:JSON.stringify({document:drag.doc, items:rows.map(row => row.key)})
      });
      if (!result.ok) throw new Error('ticket rejected');
      const reply = await result.json();
      if (!reply.ok || !/^[0-9a-f]{64}$/.test(reply.data?.ticket)) throw new Error('bad ticket');
      drag.ticket = reply.data.ticket;
      deliver(drag);
    } else {
      drag.files = await webFiles(rows, signal);
    }
  }

  window.bindShelfDrag = function bindShelfDrag(element, item, getSelected) {
    bound.get(element)?.();
    const oldDraggable = element.getAttribute('draggable');
    element.setAttribute('data-shelf-drag', '');
    element.draggable = !bridge;
    function down(e) {
      reset();
      if (!trusted() || !element.isConnected || !e.isTrusted || !e.isPrimary || e.pointerType !== 'mouse' ||
          e.button !== 0 || e.buttons !== 1 || blockedControl(element, e.target)) return;
      let rows;
      try {
        rows = selection(item, getSelected);
        if (window.MediaShelf?.shareEnabled?.() && item.scope !== 'share') {
          const copies = rows.map(row => window.MediaShelf.shareFor(row.key));
          if (copies.some(copy => !copy || copy.scope !== 'share')) {
            notify('请先生成所选图片的分享副本'); return;
          }
          rows = [...new Map(copies.map(copy => [copy.relative, describe(copy)])).values()];
        }
      }
      catch { notify('拖放选择无效，最多选择 64 个文件。'); return; }
      const drag = current = {element, doc, controller:new AbortController()};
      drag.timer = setTimeout(() => { if (current === drag) reset(); }, bridge ? 6000 : 60000);
      prepare(drag, rows).catch(() => {
        if (current !== drag) return;
        reset();
        notify('文件准备失败，请刷新图库或减少选择后重试。');
      });
    }
    function start(e) {
      const drag = current;
      const dt = e.dataTransfer;
      if (bridge || !e.isTrusted || !trusted() || !element.isConnected || drag?.element !== element ||
          !drag.files || !dt?.items) {
        e.preventDefault();
        if (!bridge && drag?.element === element) notify('文件还未就绪，请按住鼠标稍候再拖动。');
        return;
      }
      try {
        dt.clearData();
        dt.items.clear();
        dt.effectAllowed = 'copy';
        for (const file of drag.files) {
          if (!dt.items.add(file)) throw new Error('unsupported File drop');
        }
      } catch {
        e.preventDefault();
        notify('当前浏览器不支持文件拖放。');
      } finally { reset(); }
    }
    element.addEventListener('pointerdown', down);
    element.addEventListener('dragstart', start, true);
    function unbind() {
      if (bound.get(element) !== unbind) return;
      if (current?.element === element) reset();
      element.removeEventListener('pointerdown', down);
      element.removeEventListener('dragstart', start, true);
      element.removeAttribute('data-shelf-drag');
      if (oldDraggable === null) element.removeAttribute('draggable');
      else element.setAttribute('draggable', oldDraggable);
      bound.delete(element);
    }
    bound.set(element, unbind);
    return unbind;
  };
})();
