/* Gallery lightbox shortcuts. Bindings live in this browser (localStorage). */
(function (win, doc) {
  'use strict';
  const STORAGE_KEY = 'bridge.gallery.shortcuts.v1';
  const ACTIONS = [
    {id: 'prev', label: '上一张', desc: '查看上一张作品', def: 'Numpad4'},
    {id: 'next', label: '下一张', desc: '查看下一张作品', def: 'Numpad6'},
    {id: 'zoomIn', label: '放大', desc: '放大当前图片', def: 'Numpad8'},
    {id: 'zoomOut', label: '缩小', desc: '缩小当前图片', def: 'Numpad2'},
    {id: 'favorite', label: '收藏 / 取消收藏', desc: '切换当前作品的收藏状态', def: ''},
    {id: 'delete', label: '移入回收站', desc: '删除当前作品（需按回车确认）', def: 'Delete'},
    {id: 'zoomReset', label: '适应窗口', desc: '图片恢复适应窗口大小', def: 'Digit0'},
    {id: 'fullscreen', label: '全屏', desc: '进入或退出沉浸看图', def: 'KeyG'},
    {id: 'close', label: '关闭查看器', desc: '关闭图库详情弹层', def: ''},
  ];
  const ACTION_IDS = ACTIONS.map(a => a.id);
  const DEFAULT_KEYS = Object.freeze(ACTIONS.reduce((out, a) => ({...out, [a.id]: a.def}), {}));
  const MODIFIERS = ['Ctrl', 'Alt', 'Shift', 'Meta'];
  const RESERVED_CODES = new Set(['Escape', 'Tab', 'Enter', 'NumpadEnter', 'Space', 'F5', 'F11', 'F12']);
  const RESERVED_CTRL_CODES = new Set([
    'KeyW', 'KeyR', 'KeyT', 'KeyN', 'KeyL', 'KeyQ', 'KeyP', 'KeyS', 'KeyF', 'KeyD', 'KeyO', 'KeyH', 'KeyJ',
  ]);
  const RESERVED_ALT_CODES = new Set(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'F4']);
  const KEY_NAMES = {
    Delete: 'Delete', Backspace: 'Backspace', Enter: 'Enter', NumpadEnter: '小键盘 Enter',
    Tab: 'Tab', Space: '空格', Escape: 'Esc', Insert: 'Insert',
    ArrowLeft: '←', ArrowRight: '→', ArrowUp: '↑', ArrowDown: '↓',
    Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
    NumpadAdd: '小键盘 +', NumpadSubtract: '小键盘 −', NumpadMultiply: '小键盘 *',
    NumpadDivide: '小键盘 /', NumpadDecimal: '小键盘 .',
    Numpad0: '小键盘 0', Numpad1: '小键盘 1', Numpad2: '小键盘 ↓', Numpad3: '小键盘 3',
    Numpad4: '小键盘 ←', Numpad5: '小键盘 5', Numpad6: '小键盘 →', Numpad7: '小键盘 7',
    Numpad8: '小键盘 ↑', Numpad9: '小键盘 9',
    Minus: '-', Equal: '=', Comma: ',', Period: '.', Slash: '/', Backslash: '\\',
    Semicolon: ';', Quote: "'", Backquote: '`', BracketLeft: '[', BracketRight: ']',
    IntlBackslash: '\\',
  };
  const MODIFIER_NAMES = {Ctrl: 'Ctrl', Alt: 'Alt', Shift: 'Shift', Meta: 'Win'};
  let bindings = {...DEFAULT_KEYS};
  let captureId = '';
  let captureHandler = null;

  function parseCombo(value) {
    if (typeof value !== 'string') return '';
    const parts = value.split('+');
    if (parts.length < 1 || parts.length > MODIFIERS.length + 1) return '';
    const mods = new Set();
    let base = '';
    for (const raw of parts) {
      const part = raw.trim();
      if (!part) return '';
      if (MODIFIERS.includes(part)) {
        if (mods.has(part)) return '';
        mods.add(part);
        continue;
      }
      if (base || !/^[A-Za-z][A-Za-z0-9]*$/.test(part)) return '';
      base = part;
    }
    if (!base) return '';
    return MODIFIERS.filter(m => mods.has(m)).concat(base).join('+');
  }

  function baseCode(combo) {
    const parts = String(combo || '').split('+');
    return parts[parts.length - 1] || '';
  }

  function keyLabel(code) {
    if (KEY_NAMES[code]) return KEY_NAMES[code];
    let match = /^Key([A-Z])$/.exec(code);
    if (match) return match[1];
    match = /^Digit([0-9])$/.exec(code);
    if (match) return match[1];
    match = /^F([1-9]|1[0-2])$/.exec(code);
    if (match) return 'F' + match[1];
    return code || '未设置';
  }

  function label(combo) {
    const normalized = parseCombo(combo);
    if (!normalized) return '未设置';
    const parts = normalized.split('+');
    const code = parts.pop();
    return parts.map(m => MODIFIER_NAMES[m] || m).concat(keyLabel(code)).join(' + ');
  }

  function comboFromEvent(e) {
    if (!e || typeof e !== 'object') return '';
    let code = typeof e.code === 'string' && e.code ? e.code : '';
    if (!code) {
      const key = typeof e.key === 'string' ? e.key : '';
      if (/^(?:Numpad[0-9]|Numpad(?:Add|Subtract|Multiply|Divide|Decimal|Enter)|Delete|Backspace|Enter|Space|Tab|Arrow(?:Up|Down|Left|Right)|Home|End|PageUp|PageDown|Insert|F(?:[1-9]|1[0-2]))$/.test(key)) code = key;
      else if (/^[A-Za-z]$/.test(key)) code = 'Key' + key.toUpperCase();
      else if (/^[0-9]$/.test(key)) code = 'Digit' + key;
    }
    if (!code || /^(?:Control|Shift|Alt|Meta)(?:Left|Right)$/.test(code)) return '';
    const mods = [];
    if (e.ctrlKey) mods.push('Ctrl');
    if (e.altKey) mods.push('Alt');
    if (e.shiftKey) mods.push('Shift');
    if (e.metaKey) mods.push('Meta');
    return mods.concat(code).join('+');
  }

  function readStored() {
    let raw = null;
    try { raw = win.localStorage ? win.localStorage.getItem(STORAGE_KEY) : null; } catch (_) { return null; }
    if (!raw) return null;
    try {
      const parsed = JSON.parse(raw);
      const source = parsed && typeof parsed === 'object' && parsed.keys && typeof parsed.keys === 'object' ? parsed.keys : parsed;
      if (!source || typeof source !== 'object' || Array.isArray(source)) return null;
      return source;
    } catch (_) { return null; }
  }

  function loadBindings() {
    const next = {...DEFAULT_KEYS};
    const stored = readStored();
    if (stored) {
      for (const id of ACTION_IDS) {
        if (!Object.prototype.hasOwnProperty.call(stored, id) || typeof stored[id] !== 'string') continue;
        const value = stored[id];
        if (value === '') { next[id] = ''; continue; }
        const normalized = parseCombo(value);
        if (normalized && baseCode(normalized) !== 'Escape') next[id] = normalized;
      }
    }
    const used = new Set();
    for (const id of ACTION_IDS) {
      const combo = next[id];
      if (!combo) continue;
      if (used.has(combo)) next[id] = used.has(DEFAULT_KEYS[id]) ? '' : DEFAULT_KEYS[id];
      else used.add(combo);
    }
    bindings = next;
  }

  function emit() {
    try {
      if (typeof win.dispatchEvent === 'function' && typeof win.CustomEvent === 'function')
        win.dispatchEvent(new win.CustomEvent('bridge:shortcuts-changed', {detail: {...bindings}}));
    } catch (_) { /* optional DOM event */ }
  }

  function persist(remove) {
    try {
      if (!win.localStorage) return;
      if (remove) win.localStorage.removeItem(STORAGE_KEY);
      else win.localStorage.setItem(STORAGE_KEY, JSON.stringify({version: 1, keys: bindings}));
    } catch (_) { /* private mode: keep this page only */ }
    emit();
  }

  function actionForEvent(e) {
    const combo = comboFromEvent(e);
    if (!combo) return '';
    for (const action of ACTIONS) if (bindings[action.id] && bindings[action.id] === combo) return action.id;
    const id = {ArrowLeft:'prev', PageUp:'prev', ArrowRight:'next', PageDown:'next',
      ArrowUp:'zoomIn', Equal:'zoomIn', 'Shift+Equal':'zoomIn', NumpadAdd:'zoomIn',
      ArrowDown:'zoomOut', Minus:'zoomOut', NumpadSubtract:'zoomOut'}[combo];
    return id && bindings[id] === DEFAULT_KEYS[id] ? id : '';
  }

  function isReserved(combo) {
    const parts = combo.split('+');
    const code = parts.pop() || '';
    const mods = new Set(parts);
    if (RESERVED_CODES.has(code)) return true;
    if ((mods.has('Ctrl') || mods.has('Meta')) &&
        (RESERVED_CTRL_CODES.has(code) || /^Digit[1-9]$/.test(code))) return true;
    if (mods.has('Alt') && RESERVED_ALT_CODES.has(code)) return true;
    return false;
  }

  function setKey(actionId, combo) {
    if (!ACTION_IDS.includes(actionId)) return {ok: false, reason: 'unknown', message: '未知的快捷键动作'};
    const normalized = parseCombo(combo);
    if (!normalized) return {ok: false, reason: 'invalid', message: '这个按键不能用作快捷键，请换一个。'};
    if (baseCode(normalized) === 'Escape') return {ok: false, reason: 'reserved', message: 'Esc 保留给取消 / 关闭，请换一个按键。'};
    if (isReserved(normalized)) return {ok: false, reason: 'reserved', message: '该按键被浏览器或系统占用，请换一个。'};
    const conflict = ACTIONS.find(action => action.id !== actionId && bindings[action.id] === normalized);
    if (conflict) return {ok: false, reason: 'conflict', conflict: conflict.id,
      message: `「${label(normalized)}」已用于「${conflict.label}」，请先清除或换一个。`};
    if (bindings[actionId] === normalized) return {ok: true, combo: normalized};
    bindings[actionId] = normalized;
    persist(false);
    return {ok: true, combo: normalized};
  }

  function clearKey(actionId) {
    if (!ACTION_IDS.includes(actionId) || !bindings[actionId]) return false;
    bindings[actionId] = '';
    persist(false);
    return true;
  }

  function resetDefaults() {
    bindings = {...DEFAULT_KEYS};
    persist(true);
  }

  function setStatus(text, error) {
    const out = doc.getElementById && doc.getElementById('shortcutStatus');
    if (!out) return;
    out.textContent = text || '';
    if (out.classList) out.classList.toggle('shortcut-error', !!error);
  }

  function focusActionButton(actionId, role = 'key') {
    const host = doc.getElementById && doc.getElementById('galleryShortcutList');
    if (!host || typeof host.querySelectorAll !== 'function') return;
    const match = [...host.querySelectorAll('button[data-action-id]')].find(button =>
      button.getAttribute('data-action-id') === actionId && button.getAttribute('data-action-role') === role);
    if (match && typeof match.focus === 'function') {
      try { match.focus(); } catch (_) { /* ignore */ }
    }
  }

  function cancelCaptureForNavigation() {
    if (!captureId) return;
    stopCapture(false);
    renderSettings();
    setStatus('已取消设置');
  }

  function stopCapture(rerender) {
    if (captureHandler) doc.removeEventListener('keydown', captureHandler, true);
    captureHandler = null;
    captureId = '';
    if (rerender) renderSettings();
  }

  function startCapture(actionId) {
    if (!ACTION_IDS.includes(actionId)) return;
    if (captureId) stopCapture(false);
    captureId = actionId;
    setStatus('按下新的快捷键；按 Esc 取消。');
    captureHandler = e => {
      if (!captureId || e.isComposing) return;
      if (e.key === 'Escape' && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey) {
        e.preventDefault(); e.stopPropagation();
        const id = captureId;
        stopCapture(false); renderSettings(); focusActionButton(id, 'key'); setStatus('已取消设置');
        return;
      }
      const combo = comboFromEvent(e);
      if (!combo) return;
      e.preventDefault(); e.stopPropagation();
      const id = captureId;
      const result = setKey(id, combo);
      if (!result.ok) { setStatus(result.message || '无法设置该快捷键', true); return; }
      stopCapture(false); renderSettings(); focusActionButton(id, 'key');
      const action = ACTIONS.find(a => a.id === id);
      setStatus(`已把「${action.label}」设为 ${label(combo)}`);
    };
    doc.addEventListener('keydown', captureHandler, true);
    renderSettings();
    focusActionButton(actionId, 'key');
  }

  function bindOutsideClick() {
    if (typeof doc.addEventListener !== 'function') return;
    doc.addEventListener('click', e => {
      if (!captureId) return;
      const host = doc.getElementById && doc.getElementById('galleryShortcutList');
      const target = e && e.target;
      if (host && typeof host.contains === 'function' && target && host.contains(target)) return;
      stopCapture(true);
      setStatus('已取消设置');
    }, true);
  }

  function renderSettings() {
    const host = doc.getElementById && doc.getElementById('galleryShortcutList');
    if (!host) return;
    host.replaceChildren();
    for (const action of ACTIONS) {
      const row = doc.createElement('div'); row.className = 'shortcut-row';
      const info = doc.createElement('div'); info.className = 'shortcut-info';
      const title = doc.createElement('strong'); title.textContent = action.label;
      const aliases = {prev:'← / Page Up',next:'→ / Page Down',zoomIn:'↑ / +',zoomOut:'↓ / −'};
      const desc = doc.createElement('span'); desc.className = 'hint';
      desc.textContent = action.desc + (aliases[action.id] && bindings[action.id]===action.def ? ' · '+aliases[action.id] : '');
      info.append(title, desc);
      const current = bindings[action.id];
      const key = doc.createElement('button');
      key.type = 'button'; key.className = 'shortcut-key';
      key.textContent = captureId === action.id ? '请按键…（Esc 取消）' : (current ? label(current) : '未设置');
      key.setAttribute('aria-label', `修改${action.label}快捷键`);
      key.setAttribute('aria-pressed', String(captureId === action.id));
      key.setAttribute('data-action-id', action.id);
      key.setAttribute('data-action-role', 'key');
      key.onclick = () => {
        if (captureId === action.id) {
          stopCapture(false); renderSettings(); focusActionButton(action.id, 'key'); setStatus('已取消设置');
        } else startCapture(action.id);
      };
      const clear = doc.createElement('button');
      clear.type = 'button'; clear.textContent = '清除';
      clear.setAttribute('aria-label', `清除${action.label}快捷键`);
      clear.setAttribute('data-action-id', action.id);
      clear.setAttribute('data-action-role', 'clear');
      clear.disabled = !current;
      clear.onclick = () => {
        stopCapture(false);
        if (clearKey(action.id)) setStatus(`已清除「${action.label}」快捷键`);
        renderSettings(); focusActionButton(action.id, 'key');
      };
      row.append(info, key, clear);
      host.append(row);
    }
    const reset = doc.getElementById && doc.getElementById('shortcutReset');
    if (reset && !reset._galleryShortcutsBound) {
      reset._galleryShortcutsBound = true;
      reset.onclick = () => {
        stopCapture(false); resetDefaults(); renderSettings(); setStatus('已恢复默认快捷键');
        if (typeof reset.focus === 'function') { try { reset.focus(); } catch (_) { /* ignore */ } }
      };
    }
  }

  loadBindings();
  if (typeof win.addEventListener === 'function') {
    win.addEventListener('storage', event => {
      try {
        if (event.key !== STORAGE_KEY && event.key !== null) return;
        loadBindings(); renderSettings(); emit();
      } catch (_) { /* ignore */ }
    });
    win.addEventListener('blur', cancelCaptureForNavigation);
    win.addEventListener('popstate', cancelCaptureForNavigation);
    win.addEventListener('hashchange', cancelCaptureForNavigation);
  }
  if (typeof doc.addEventListener === 'function') {
    doc.addEventListener('visibilitychange', () => {
      try { if (doc.hidden) cancelCaptureForNavigation(); } catch (_) { /* ignore */ }
    });
  }
  bindOutsideClick();
  if (doc.getElementById && doc.getElementById('galleryShortcutList')) renderSettings();

  win.GalleryShortcuts = {
    actions: ACTIONS.map(a => ({...a})),
    defaults: DEFAULT_KEYS,
    storageKey: STORAGE_KEY,
    keys: () => ({...bindings}),
    keyFor: id => bindings[id] || '',
    label,
    displayFor: id => bindings[id] ? label(bindings[id]) : '未设置',
    comboFromEvent,
    actionForEvent,
    setKey,
    clearKey,
    resetDefaults,
    renderSettings,
    stopCapture: () => stopCapture(true),
  };
})(window, document);
