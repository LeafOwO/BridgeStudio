'use strict';
// Synthetic DOM only: verifies gallery shortcut defaults, customization and settings capture.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const src = name => readFileSync(join(__dirname, '..', 'web', 'static', name), 'utf8');
const html = src('index.html');

class Element {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase(); this.id = id; this.textContent = ''; this.value = '';
    this.type = ''; this.disabled = false; this.className = ''; this.children = [];
    this.parentElement = null; this.attributes = {}; this.onclick = null;
    const classes = new Set();
    this.classList = {
      toggle: (name, on) => { if (on === undefined) { if (classes.has(name)) classes.delete(name); else classes.add(name); }
        else if (on) classes.add(name); else classes.delete(name); },
      contains: name => classes.has(name),
    };
  }
  append(...items) { for (const item of items) { item.parentElement = this; this.children.push(item); } }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }
  contains(node) { for (let cur = node; cur; cur = cur.parentElement) if (cur === this) return true; return false; }
  click() { if (!this.disabled && this.onclick) return this.onclick({target: this, preventDefault() {}}); }
  focus() { this.focused = true; }
  querySelectorAll(selector) {
    if (!selector.startsWith('button')) return [];
    const out = [];
    const walk = node => { for (const child of node.children) { if (child.tagName === 'BUTTON') out.push(child); walk(child); } };
    walk(this);
    return out;
  }
  find(pred, out = []) {
    for (const child of this.children) { if (pred(child)) out.push(child); out = child.find ? child.find(pred, out) : out; }
    return out;
  }
}

function harness(saved = null) {
  const store = new Map(saved == null ? [] : [['bridge.gallery.shortcuts.v1', saved]]);
  const localStorage = {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(k, String(v)); },
    removeItem(k) { store.delete(k); },
  };
  const ids = {};
  for (const [, tag, id] of html.matchAll(/<(\w+)\b[^>]*?\bid="([^"]+)"/g)) ids[id] = new Element(tag, id);
  const docListeners = {};
  const winListeners = {};
  const doc = {
    getElementById: id => ids[id] || null,
    createElement: tag => new Element(tag),
    addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { const list = docListeners[type] || []; const at = list.indexOf(fn); if (at >= 0) list.splice(at, 1); },
  };
  const context = {
    document: doc, localStorage, URLSearchParams, JSON, Set, Map,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
    dispatchEvent(event) { for (const fn of winListeners[event.type] || []) fn(event); },
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(src('shelf-keys.js'), context, {filename: 'shelf-keys.js'});
  const press = (event, capture = true) => {
    for (const fn of [...(docListeners[capture ? 'keydown' : 'keydown'] || [])]) fn({preventDefault() {}, stopPropagation() {}, isComposing: false, ...event});
  };
  return {api: context.GalleryShortcuts, doc, docListeners, winListeners, store, press, ids};
}

test('default bindings are numpad arrows and Delete, labels are readable, other actions stay unbound', () => {
  const h = harness(), api = h.api;
  assert.deepEqual({...api.keys()}, {
    prev: 'Numpad4', next: 'Numpad6', zoomIn: 'Numpad8', zoomOut: 'Numpad2',
    favorite: '', delete: 'Delete', zoomReset: 'Digit0', fullscreen: 'KeyG', close: '',
  });
  assert.equal(api.label('Numpad4'), '小键盘 ←');
  assert.equal(api.label('Numpad6'), '小键盘 →');
  assert.equal(api.label('Numpad8'), '小键盘 ↑');
  assert.equal(api.label('Numpad2'), '小键盘 ↓');
  assert.equal(api.label('Delete'), 'Delete');
  assert.equal(api.label(''), '未设置');
  assert.equal(api.label('Ctrl+KeyF'), 'Ctrl + F');
  assert.equal(api.displayFor('favorite'), '未设置');
  assert.equal(api.displayFor('prev'), '小键盘 ←');
  assert.equal(api.actionForEvent({code: 'Numpad4', key: 'ArrowLeft'}), 'prev');
  assert.equal(api.actionForEvent({code: 'Numpad6', key: '6'}), 'next');
  assert.equal(api.actionForEvent({code: 'Delete', key: 'Delete'}), 'delete');
  assert.equal(api.actionForEvent({code: 'Numpad4', ctrlKey: true}), '');
  assert.equal(api.actionForEvent({key: 'Numpad2'}), 'zoomOut');
  assert.equal(api.actionForEvent({code: 'KeyG'}), 'fullscreen');
  assert.equal(api.actionForEvent({code:'ArrowRight'}), 'next');
  assert.equal(api.actionForEvent({code:'ArrowDown'}), 'zoomOut');
});

test('custom bindings validate, persist, conflict-check and reset cleanly', () => {
  const h = harness(), api = h.api, events = [];
  h.winListeners['bridge:shortcuts-changed'] = [e => events.push(e.detail)];
  const ok = api.setKey('favorite', 'KeyF');
  assert.equal(ok.ok, true); assert.equal(ok.combo, 'KeyF');
  assert.equal(api.keyFor('favorite'), 'KeyF');
  assert.equal(api.actionForEvent({code: 'KeyF'}), 'favorite');
  assert.ok(JSON.parse(h.store.get('bridge.gallery.shortcuts.v1')).keys.favorite === 'KeyF');
  assert.equal(events.length, 1);
  const conflict = api.setKey('zoomReset', 'KeyF');
  assert.equal(conflict.ok, false); assert.equal(conflict.reason, 'conflict'); assert.match(conflict.message, /收藏/);
  assert.equal(api.keyFor('zoomReset'), 'Digit0');
  assert.equal(api.setKey('close', 'Escape').reason, 'reserved');
  assert.equal(api.setKey('close', '').reason, 'invalid');
  assert.equal(api.clearKey('prev'), true);
  assert.equal(api.keyFor('prev'), '');
  assert.equal(api.actionForEvent({code: 'Numpad4'}), '');
  api.resetDefaults();
  assert.equal(h.store.has('bridge.gallery.shortcuts.v1'), false);
  assert.equal(api.keyFor('prev'), 'Numpad4');
  assert.equal(api.keyFor('favorite'), '');

  // A second load reads the saved map; malformed entries and duplicates are ignored.
  const saved = harness(JSON.stringify({version: 1, keys: {favorite: 'KeyG', zoomReset: 'Delete', close: 'Bogus+', prev: 'Escape'}}));
  assert.equal(saved.api.keyFor('favorite'), 'KeyG');
  assert.equal(saved.api.keyFor('delete'), 'Delete');
  assert.equal(saved.api.keyFor('zoomReset'), 'Digit0');
  assert.equal(saved.api.keyFor('prev'), 'Numpad4');
  const broken = harness('{bad json');
  assert.equal(broken.api.keyFor('prev'), 'Numpad4');
});

test('settings card renders rows, records keys, cancels capture and clears or resets rows', () => {
  const h = harness(), api = h.api;
  const host = h.ids.galleryShortcutList, status = h.ids.shortcutStatus, reset = h.ids.shortcutReset;
  const rows = () => host.children;
  assert.equal(rows().length, 9);
  const rowFor = label => rows().find(row => row.children[0].children[0].textContent === label);
  const keyButton = label => rowFor(label).children[1];
  assert.equal(keyButton('上一张').textContent, '小键盘 ←');
  assert.equal(keyButton('下一张').textContent, '小键盘 →');
  assert.equal(keyButton('放大').textContent, '小键盘 ↑');
  assert.equal(keyButton('缩小').textContent, '小键盘 ↓');
  assert.equal(keyButton('移入回收站').textContent, 'Delete');
  assert.equal(keyButton('收藏 / 取消收藏').textContent, '未设置');
  assert.equal(rowFor('上一张').children[2].disabled, false);
  assert.equal(rowFor('收藏 / 取消收藏').children[2].disabled, true);

  // Capture a new key for favorite.
  keyButton('收藏 / 取消收藏').click();
  assert.match(status.textContent, /按下新的快捷键/);
  assert.equal(keyButton('收藏 / 取消收藏').textContent, '请按键…（Esc 取消）');
  h.press({key: 'F', code: 'KeyF'});
  assert.equal(api.keyFor('favorite'), 'KeyF');
  assert.match(status.textContent, /已把「收藏 \/ 取消收藏」设为 F/);
  assert.equal(keyButton('收藏 / 取消收藏').textContent, 'F');

  // Duplicate key is rejected and leaves both actions unchanged.
  keyButton('适应窗口').click();
  h.press({key: 'F', code: 'KeyF'});
  assert.match(status.textContent, /已用于/);
  assert.equal(api.keyFor('zoomReset'), 'Digit0');
  assert.equal(keyButton('适应窗口').textContent, '请按键…（Esc 取消）');

  // Esc cancels an active capture without changing bindings.
  h.press({key: 'Escape', code: 'Escape'});
  assert.equal(api.keyFor('zoomReset'), 'Digit0');
  assert.match(status.textContent, /已取消/);
  assert.equal(keyButton('适应窗口').textContent, '0');

  // Clicking elsewhere also cancels; Esc is reserved while recording.
  keyButton('关闭查看器').click();
  h.press({key: 'Escape', code: 'Escape', ctrlKey: false});
  assert.match(status.textContent, /已取消/);
  keyButton('关闭查看器').click();
  for (const fn of h.docListeners.click || []) fn({target: new Element('div')});
  assert.match(status.textContent, /已取消/);

  // Clear one row, then reset all defaults.
  rowFor('上一张').children[2].click();
  assert.equal(api.keyFor('prev'), '');
  assert.equal(keyButton('上一张').textContent, '未设置');
  assert.equal(rowFor('上一张').children[2].disabled, true);
  reset.click();
  assert.equal(api.keyFor('prev'), 'Numpad4');
  assert.equal(api.keyFor('favorite'), '');
  assert.equal(typeof reset.onclick, 'function');
});

test('reserved keys are rejected and blur/navigation cancels capture without hijacking input', () => {
  const h = harness(), api = h.api;
  for (const combo of ['Tab', 'Enter', 'Space', 'Ctrl+KeyW', 'Ctrl+KeyR', 'Alt+ArrowLeft', 'F5']) {
    const result = api.setKey('close', combo);
    assert.equal(result.ok, false, combo);
    assert.equal(result.reason, 'reserved', combo);
  }
  assert.equal(api.setKey('close', 'Delete').reason, 'conflict');
  const status = h.ids.shortcutStatus, host = h.ids.galleryShortcutList;
  const keyButton = label => host.children.find(row => row.children[0].children[0].textContent === label).children[1];
  keyButton('收藏 / 取消收藏').click();
  assert.equal(keyButton('收藏 / 取消收藏').focused, true);
  for (const fn of h.winListeners.blur || []) fn({type: 'blur'});
  assert.match(status.textContent, /已取消设置/);
  assert.equal(keyButton('收藏 / 取消收藏').textContent, '未设置');
  h.press({key: 'F', code: 'KeyF'});
  assert.equal(api.keyFor('favorite'), '');

  keyButton('收藏 / 取消收藏').click();
  h.doc.hidden = true;
  for (const fn of h.docListeners.visibilitychange || []) fn({type: 'visibilitychange'});
  assert.match(status.textContent, /已取消设置/);
  h.doc.hidden = false;
  h.press({key: 'F', code: 'KeyF'});
  assert.equal(api.keyFor('favorite'), '');

  keyButton('收藏 / 取消收藏').click();
  for (const fn of h.winListeners.popstate || []) fn({type: 'popstate'});
  assert.match(status.textContent, /已取消设置/);
  h.press({key: 'F', code: 'KeyF'});
  assert.equal(api.keyFor('favorite'), '');
});

test('settings markup and header gear entry are wired in index.html', () => {
  assert.match(html, /id="headerSettings"[^>]*aria-label="打开设置"/);
  assert.match(html, /<symbol id="bi-gear"/);
  assert.match(html, /id="shortcutCard"[\s\S]*?id="shortcutReset"[\s\S]*?id="galleryShortcutList"[\s\S]*?id="shortcutStatus"/);
  assert.doesNotMatch(html, /<button data-tab="set"/);
  assert.match(html, /<script src="\/static\/shelf-keys\.js" defer><\/script>/);
  assert.match(html, /id="shelfConfirm"[\s\S]*?id="shelfConfirmOk"[\s\S]*?回车确认/);
});
