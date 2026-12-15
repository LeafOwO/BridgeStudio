'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..', 'plugins');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const logic = require(path.join(root, 'tag_library/static/logic.js'));
const core = require(path.join(root, 'extractor/static/core.js'));

test('isGibberish and displayName follow exact rules', () => {
  assert.equal(logic.isGibberish('short'), false);
  assert.equal(logic.isGibberish('aaaaaaaa'), true);
  assert.equal(logic.isGibberish('ababababab'), true);
  assert.equal(logic.isGibberish('正常的译文标签内容'), false);
  assert.equal(logic.displayName('blue_hair', '蓝发'), '蓝发');
  assert.equal(logic.displayName('blue_hair', ''), 'blue hair');
  assert.equal(logic.displayName('blue_hair', 'aaaaaaaa'), 'blue hair');
  assert.equal(logic.displayName('blue_hair', '   '), 'blue hair');
});

test('normalizeTagList trim set, code points, dedupe and limits', () => {
  assert.deepEqual(logic.normalizeTagList([' a ', 'a', '', '\u3000b\ufeff']), { ok: true, tags: ['a', 'b'] });
  assert.deepEqual(logic.normalizeTagList(['\u0085x\u001c']), { ok: true, tags: ['\u0085x\u001c'] });
  assert.equal(logic.normalizeTagList([' ', '\ufeff']).error, 'empty');
  assert.equal(logic.normalizeTagList('not-array').error, 'empty');
  assert.equal(logic.normalizeTagList(['x'.repeat(257)]).error, 'too_long_item');
  assert.equal(logic.normalizeTagList(Array.from({ length: 201 }, (_, i) => 't' + i)).error, 'too_many');
  const emoji = '😀'.repeat(256);
  assert.equal(logic.codePointLength(emoji), 256);
  assert.equal(logic.normalizeTagList([emoji]).ok, true);
  assert.equal(logic.normalizeTagList([emoji + 'a']).error, 'too_long_item');
  // same rule in extractor core
  assert.deepEqual(core.normalizeTagList([' a ', 'b', 'a', '\u3000c\ufeff']), { ok: true, tags: ['a', 'b', 'c'] });
  assert.equal(core.normalizeTagList([emoji + 'a']).error, 'too_long_item');
  assert.equal(core.normalizeTagList([1, null, 'ok']).tags.length, 1);
});

test('buildPickerMessage constructs only normalized valid messages', () => {
  assert.deepEqual(logic.buildPickerMessage('ticket-1', [' a ', 'a', 'b']), {
    type: 'bridge.taglibrary.pick', ticket: 'ticket-1', tags: ['a', 'b']
  });
  assert.equal(logic.buildPickerMessage('', ['a']), null);
  assert.equal(logic.buildPickerMessage('x'.repeat(65), ['a']), null);
  assert.equal(logic.buildPickerMessage('t', []), null);
  assert.equal(logic.buildPickerMessage('t', ['']), null);
  assert.equal(logic.buildPickerMessage('t', Array.from({ length: 201 }, (_, i) => 'x' + i)), null);
  assert.equal(logic.pickerErrorMessage('too_many'), '标签过多（最多 200 个）');
  assert.equal(logic.pickerErrorMessage('unknown'), '标签列表不合法，无法加入抽取器');
});

test('pool filter and category badge/count formulas', () => {
  const rows = [
    { name: 'blue_hair', translated: '蓝发', translationCategory: 'hair_color', category: 0 },
    { name: 'red_eyes', translated: '红眼', translationCategory: 'eyes', category: 0 },
    { name: 'plain_tag', translated: '', translationCategory: '', category: 0 },
    { name: 'general_only', translated: '通用', translationCategory: 'general', category: 0 },
    { name: 'hair_generic', translated: '发', translationCategory: 'hair', category: 0 },
  ];
  assert.equal(logic.filterPool(rows, '').length, 5);
  assert.deepEqual(logic.filterPool(rows, 'blue').map(r => r.name), ['blue_hair']);
  assert.deepEqual(logic.filterPool(rows, 'blueh').map(r => r.name), ['blue_hair']);
  assert.deepEqual(logic.filterPool(rows, '蓝').map(r => r.name), ['blue_hair']);
  assert.deepEqual(logic.filterPool(rows, 'plain tag').map(r => r.name), ['plain_tag']);
  const counts = logic.categoryCounts(rows);
  assert.equal(counts.hair_color, 1);
  assert.equal(counts.eyes, 1);
  assert.equal(counts.general, 2);
  assert.equal(counts.hair, undefined);
  assert.equal(counts.other, undefined);
  const summary = logic.badgeSummary(rows);
  assert.equal(summary.visible.length, 3);
  assert.equal(summary.overflow.length, 0);
  assert.equal(logic.resolveCategoryKey('hair_color', 0), 'hair_color');
  assert.equal(logic.resolveCategoryKey('hair', 0), 'general');
  assert.equal(logic.resolveCategoryKey('general', 1), 'artist');
  assert.equal(logic.badgeFor({ translationCategory: 'eyes', category: 0 }).label, '瞳色/眼部');
  assert.equal(logic.scopeNote({ kind: 'top', returned: 5, limit: null }, '固定榜单'), '固定榜单 5 条');
  assert.equal(logic.scopeNote({ kind: 'top', returned: 20, limit: 100 }), '当前结果前 20 条（单次上限 100）');
  assert.equal(logic.scopeNote({ kind: 'top', returned: 10, limit: 80 }, '动态标签'), '动态标签前 10 条（单次上限 80）');
  assert.equal(logic.scopeNote({ kind: 'complete', returned: 3, limit: null }), '');
  assert.equal(logic.formatPostCount(1200), '1.2K');
  assert.equal(logic.formatPostCount(42), '42');
});

test('anima filter, placeholder skip and selection values', () => {
  const section = { id: 's', title: '段标题', fields: [{ key: 'f', lab: '字段标签' }] };
  const field = section.fields[0];
  assert.equal(logic.animaMatches({ label: '甲', value: 'Alpha' }, field, section, ''), true);
  assert.equal(logic.animaMatches({ label: '甲', value: 'Alpha' }, field, section, 'alp'), true);
  assert.equal(logic.animaMatches({ label: '甲', value: 'Alpha' }, field, section, '字段'), true);
  assert.equal(logic.animaMatches({ label: '甲', value: 'Alpha' }, field, section, '段标'), true);
  assert.equal(logic.animaMatches({ label: '甲', value: 'Alpha' }, field, section, 'zzz'), false);
  const selected = new Map([
    ['tag_a', 'tag_a'],
    ['anima:s:f:0', { label: '甲', value: 'alpha' }],
    ['anima:s:f:1', { label: '空', value: '' }],
  ]);
  assert.deepEqual(logic.selectionValues(selected), ['tag_a', 'alpha']);
  assert.deepEqual(logic.selectionValues(selected, { skipAnima: true }), ['tag_a']);
  assert.deepEqual(logic.selectionValues(selected, { animaOnly: true }), ['alpha']);
});

test('tag_library page CSP, element ids and DOM safety', () => {
  const html = read('tag_library/static/index.html');
  assert.match(html, /Content-Security-Policy/);
  assert.equal(/<script(?![^>]*\bsrc=)[^>]*>[\s\S]*?<\/script>/i.test(html), false);
  for (const id of ['navTree', 'subList', 'cardGrid', 'poolFilter', 'selBar', 'importDialog', 'animaPanel', 'sendDialog', 'decisionDialog', 'pickerBar', 'btnPickSel']) {
    assert.ok(html.includes('id="' + id + '"'), id);
  }
  assert.ok(html.includes('lingdongbudong'));
  assert.ok(html.includes('PolyForm'));
  for (const file of ['tag_library/static/app.js', 'tag_library/static/logic.js']) {
    const src = read(file);
    assert.equal(/\.innerHTML\s*=/.test(src), false, file);
    assert.equal(/(?:\bwindow\.)?\bparent(?:\.(?:document|state)\b|\s*\[\s*['"](?:document|state)['"]\s*\])/.test(src), false, file);
    assert.equal(/\bwindow\.open\(/.test(src), false, file);
  }
  // syntax check app.js by loading with a minimal DOM stub is covered by node --check; assert no top-level return
  for (const file of ['tag_library/static/app.js', 'tag_library/static/logic.js']) {
    for (const line of read(file).split('\n')) assert.equal(/^return\b/.test(line), false, file);
  }
});

test('picker receiver validation rejects bad origin/source/ticket/active/dialog/data', () => {
  const frame = { contentWindow: {} };
  const active = { active: true, ticket: 'abc', frame };
  const valid = { type: 'bridge.taglibrary.pick', ticket: 'abc', tags: [' a ', 'b', 'a'] };
  globalThis.location = { origin: 'https://studio.test' };
  try {
    const ok = core.validateTagPickerMessage(valid, 'abc', frame.contentWindow, 'https://studio.test', active, true);
    assert.deepEqual(ok, { ok: true, tags: ['a', 'b'] });
    const rejects = [
      [null, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ type: 'other', ticket: 'abc', tags: ['a'] }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [valid, 'abc', {}, 'https://studio.test', active, true],
      [valid, 'abc', frame.contentWindow, 'https://evil.test', active, true],
      [valid, 'abc', frame.contentWindow, 'https://studio.test', { ...active, active: false }, true],
      [valid, 'abc', frame.contentWindow, 'https://studio.test', active, false],
      [valid, 'abc', frame.contentWindow, 'https://studio.test', { ...active, ticket: 'other' }, true],
      [{ ...valid, ticket: 'other' }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ ...valid, tags: 'a' }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ ...valid, tags: [] }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ ...valid, tags: [''] }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ ...valid, tags: Array.from({ length: 201 }, (_, i) => 't' + i) }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
      [{ ...valid, tags: ['x'.repeat(257)] }, 'abc', frame.contentWindow, 'https://studio.test', active, true],
    ];
    for (const args of rejects) assert.equal(core.validateTagPickerMessage(...args).ok, false, JSON.stringify(args[0]));
  } finally {
    delete globalThis.location;
  }
  assert.equal(core.validateTagPickerMessage(valid, 'abc', frame.contentWindow, 'https://studio.test', active, true).ok, false);
});

test('appendTagText appends with comma and keeps existing text', () => {
  assert.equal(core.appendTagText('hello', ['a', 'b']), 'hello, a, b');
  assert.equal(core.appendTagText('', ['a']), 'a');
  assert.equal(core.appendTagText('  ', ['a']), 'a');
  assert.equal(core.appendTagText('hello  ', ['a', 'a']), 'hello, a');
  assert.equal(core.appendTagText('hello', []), 'hello');
  assert.equal(core.appendTagText('hello', ['x'.repeat(257)]), 'hello');
});

test('extractor page wires tag picker toolbar, dialog, iframe and scripts', () => {
  const html = read('extractor/static/index.html');
  assert.ok(html.includes('id="btnTagPicker"'));
  assert.ok(/<iframe[^>]*id="tagPickerFrame"[^>]*sandbox="allow-scripts allow-same-origin allow-forms allow-modals"/.test(html));
  assert.equal(/srcdoc/.test(html), false);
  const order = ['app-import.js', 'app-pick.js', 'app.js'].map(name => html.indexOf('src="' + name + '"'));
  assert.ok(order[0] > 0 && order[0] < order[1] && order[1] < order[2]);
  const pick = read('extractor/static/app-pick.js');
  assert.match(pick, /\/plugin\/tag_library\/\?picker=extractor&ticket=/);
  assert.equal(/parent\.document|parent\.state/.test(pick), false);
  assert.equal(/innerHTML\s*=/.test(pick), false);
  const app = read('extractor/static/app.js');
  assert.ok(app.includes("act === 'open-tag-picker'"));
  const coreSrc = read('extractor/static/core.js');
  assert.ok(coreSrc.includes('ExtractorCore'));
  assert.equal(/ExtendCore/.test(coreSrc), false);
});

test('picker sender normalizes candidates and refuses invalid payloads', () => {
  const sendError = (candidates, ticket) => {
    const normalized = logic.normalizeTagList(candidates);
    if (!normalized.ok) return logic.pickerErrorMessage(normalized.error);
    const message = logic.buildPickerMessage(ticket, normalized.tags);
    if (message === null) return '标签列表不合法，无法加入抽取器';
    return message;
  };
  assert.equal(sendError([], 'ticket'), '没有可加入抽取器的标签');
  assert.deepEqual(sendError([' a ', 'a'], 'ticket'), { type: 'bridge.taglibrary.pick', ticket: 'ticket', tags: ['a'] });
  assert.equal(sendError(Array.from({ length: 201 }, (_, i) => 'x' + i), 'ticket'), '标签过多（最多 200 个）');
  assert.equal(sendError(['x'.repeat(257)], 'ticket'), '单个标签过长（最多 256 字符）');
  assert.equal(sendError(['a'], ''), '标签列表不合法，无法加入抽取器');
});

test('app-pick.js initializes in mocked extractor page and handles message flow', async () => {
  const listeners = {};
  const elements = new Map();
  const makeNode = (tag) => ({
    tag, hidden: false, open: false, value: '', src: '', children: [],
    addEventListener(name, fn) { (this._ev = this._ev || {})[name] = fn; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    setAttribute(k, v) { this[k] = v; },
    removeAttribute(k) { delete this[k]; },
    focus() { this.focused = true; },
    querySelector(sel) { return elements.get(sel) || null; }
  });
  for (const [sel, id] of [['#btnTagPicker', 'btn'], ['#tagPickerBox', 'dialog'], ['#tagPickerFrame', 'frame'], ['#composer', 'composer'], ['#composeText', 'text']]) {
    const node = makeNode(sel);
    node.id = id;
    elements.set(sel, node);
  }
  const dialog = elements.get('#tagPickerBox');
  const frame = elements.get('#tagPickerFrame');
  frame.contentWindow = {};
  const composer = elements.get('#composer');
  const textEl = elements.get('#composeText');
  composer.hidden = true;
  const windowObj = {
    location: { origin: 'https://studio.test' },
    crypto: { getRandomValues(arr) { for (let i = 0; i < arr.length; i++) arr[i] = i; return arr; } },
    BridgeSDK: { api: async (url) => { assert.equal(url, '/api/plugins'); return { panels: [{ plugin_id: 'tag_library' }] }; } },
    addEventListener(name, fn) { listeners[name] = fn; },
  };
  const context = {
    window: windowObj, document: { querySelector: sel => elements.get(sel), getElementById: () => null },
    location: windowObj.location, console, setTimeout, clearTimeout,
    S: { mode: 'plugin', canWrite: true },
    $: sel => elements.get(sel),
    syncScrollLock: () => {},
    setText: () => {},
    toast: () => {},
    C: core,
    encodeURIComponent,
    Uint8Array,
  };
  vm.runInNewContext(read('extractor/static/app-pick.js'), context);
  globalThis.location = { origin: 'https://studio.test' };
  try {
    await context.initTagPicker();
  assert.equal(elements.get('#btnTagPicker').hidden, false);
  context.S.canWrite = false;
  context.openTagPicker();
  assert.equal(frame.src, '');
  context.S.canWrite = true;
  context.openTagPicker();
  assert.ok(frame.src.startsWith('/plugin/tag_library/?picker=extractor&ticket='));
  const ticket = frame.src.split('ticket=')[1];
  dialog.open = true;
  // wrong origin ignored
  listeners.message({ data: { type: 'bridge.taglibrary.pick', ticket, tags: ['a'] }, source: frame.contentWindow, origin: 'https://evil.test' });
  assert.equal(textEl.value, '');
  assert.equal(pickerActive(), true);
  // valid message appends to compose text and closes dialog
  listeners.message({ data: { type: 'bridge.taglibrary.pick', ticket, tags: [' a ', 'b', 'a'] }, source: frame.contentWindow, origin: 'https://studio.test' });
  assert.equal(textEl.value, 'a, b');
  assert.equal(composer.hidden, false);
  assert.equal(textEl.focused, true);
  assert.equal(frame.src, 'about:blank');
  assert.equal(pickerActive(), false);
  } finally {
    delete globalThis.location;
  }
  function pickerActive() { return typeof context.pickerState !== 'undefined' ? context.pickerState.active : false; }
});
