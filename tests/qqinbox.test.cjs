// Offline UI tests. Run the entire shipped script, without exposing its closure or using a real timer.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const source = name => readFileSync(join(__dirname, '..', 'plugins', 'qqinbox', 'static', name), 'utf8');
const html = source('index.html');
const script = new vm.Script(source('app.js'), {filename: 'qqinbox/static/app.js'});
const turn = () => new Promise(resolve => setImmediate(resolve));

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.events = {};
    this.dataset = {};
    this.hidden = this.checked = this.disabled = false;
    this.value = this.text = '';
    const classes = new Set();
    this.classList = {add: key => classes.add(key), remove: key => classes.delete(key),
      toggle: (key, on) => on ? classes.add(key) : classes.delete(key), contains: key => classes.has(key)};
  }
  set textContent(value) { this.replaceChildren(); this.text = String(value); }
  get textContent() { return this.text + this.children.map(e => e.textContent).join(''); }
  set value(value) { this.raw = String(value); }
  get value() { return this.raw; }
  get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); }
  append(...children) { for (const e of children) { e.parent = this; this.children.push(e); } }
  add(option) { this.append(option); }
  replaceChildren(...nodes) {
    this.text = '';
    this.children = [];
    this.append(...nodes);
    if (this.tag === 'select') this.value = nodes[0]?.value ?? '';
  }
  remove() { this.parent.children = this.parent.children.filter(e => e !== this); }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  addEventListener(name, fn) { (this.events[name] ??= []).push(fn); }
  querySelectorAll(selector) {
    assert.ok(['input', 'input:checked'].includes(selector));
    return this.children.flatMap(e => e.tag === 'input' ?
      (selector === 'input' || e.checked ? [e] : []) : e.querySelectorAll(selector));
  }
  emit(name, event = {}) {
    for (let node = this; node; node = node.parent) {
      node['on' + name]?.(event);
      for (const fn of node.events[name] || []) fn(event);
    }
  }
  click() {
    for (let node = this; node; node = node.parent) if (node.disabled || node.hidden) return;
    if (this.type === 'checkbox') {
      this.checked = !this.checked;
      this.emit('input'); this.emit('change');
    }
    this.emit('click');
  }
  focus() {}
}

function makeDocument() {
  const doc = new Element('document'), ids = new Map(), stack = [doc];
  // Preserve the actual fieldset, hidden controls and input event ancestry from index.html.
  for (const [tag, close, name] of html.matchAll(/<(\/?)([a-z]+\d*)\b[^>]*>/gi)) {
    if (close) { stack.pop(); continue; }
    const e = new Element(name);
    for (const [, key, value] of tag.matchAll(/\s(id|type|value)="([^"]*)"/g)) e[key] = value;
    e.hidden = /\shidden\b/.test(tag);
    e.disabled = /\sdisabled\b/.test(tag);
    if (e.id) ids.set(e.id, e);
    if (name === 'body') doc.body = e;
    stack.at(-1).append(e);
    if (!['meta', 'link', 'input', 'img', 'br'].includes(name)) stack.push(e);
  }
  doc.createElement = tag => new Element(tag);
  doc.getElementById = id => { assert.ok(ids.has(id), `missing #${id}`); return ids.get(id); };
  return doc;
}

const candidate = (id, meta = {}) => ({id, group: '12345', title: `draft ${id}`, reason: 'sample',
  kind: meta.preview_b64 ? 'image' : 'text', has_image: !!meta.preview_b64, created: 1800000000,
  meta: {positive: `draft ${id}`, reason: 'sample', source: 'text', groups: [], ...meta}});
const library = (id, type = 'prompt-json') => ({id, name: id, type, enabled: true});
const group = {loras: [{name: 'demo', model_weight: 0, clip_weight: 0.75, active: true}]};
const receipt = {id: 'R-42', preview_ready: true, has_original: false, duplicate: false};

async function panel(items = [candidate('A'), candidate('B')], running = true) {
  const document = makeDocument(), $ = document.getElementById;
  const calls = [], queued = new Map(), intervals = [], confirmations = [];
  const state = {items, running, revision: 1, frameVisible: true, confirm: true};
  const handlers = {
    status: () => ({running: state.running, revision: state.revision, pending: state.items.length,
      groups: ['12345'], port: 18796, max_items: 120, max_bytes: 48 * 1048576, media_bytes: 0,
      counts: {}, transport: {}}),
    items: () => ({revision: state.revision, items: state.items.map(({meta, ...row}) => row)}),
    libraries: () => ({libraries: [library('words'), library('art', 'style-md'),
      {...library('disabled'), enabled: false}, library('wrong', 'other')]}),
    detail: body => state.items.find(item => item.id === body.id),
    stop: () => { state.running = false; return handlers.status(); },
    approve: () => receipt
  };
  // A held reply lets tests choose completion order without sleeping.
  function hold(name) {
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    if (!queued.has(name)) queued.set(name, []);
    queued.get(name).push(pending);
    return async result => { finish(result); await turn(); };
  }
  async function fetch(url, options) {
    const name = url.slice('/api/qqinbox/'.length);
    const body = options.body === undefined ? undefined : JSON.parse(options.body);
    calls.push({name, body, url, options});
    const pending = queued.get(name)?.shift();
    const result = pending ? await pending : handlers[name]?.(body);
    const ok = result !== undefined && !(result instanceof Error);
    const reply = ok ? {ok, data: structuredClone(result)} : {ok, error: {message: result?.message || name}};
    return {ok, json: async () => reply};
  }
  const frameElement = {getClientRects: () => state.frameVisible ? [{}] : []};
  script.runInNewContext({document, window: {frameElement, innerWidth: 1100}, fetch,
    confirm: message => { confirmations.push(message); return state.confirm; },
    setInterval: (fn, delay) => intervals.push({fn, delay}),
    Option: class extends Element { constructor(label, value) { super('option'); this.textContent = label; this.value = value; } },
    FileReader: class { readAsDataURL(file) { this.result = 'data:image/png;base64,' + file.data; this.onload(); } }
  });
  await turn();
  assert.equal(intervals.length, 1);
  assert.ok(intervals[0].delay >= 5000);
  assert.deepEqual(calls.map(c => c.name), ['status', 'items']);
  const click = async e => { (typeof e === 'string' ? $(e) : e).click(); await turn(); };
  const input = (id, value) => { $(id).value = value; $(id).emit('input'); };
  const target = id => $('targets').querySelectorAll('input').find(e => e.value === id);
  const drop = async data => {
    $('drop').emit('drop', {preventDefault() {}, dataTransfer: {files: [{size: 3, data}]}});
    await turn();
  };
  return {$, state, document, calls, hold, confirmations, click, input, target, drop,
    row: index => click($('rows').children[index]),
    sent: name => calls.filter(c => c.name === name).map(c => c.body),
    tick: async () => { intervals[0].fn(); await turn(); }};
}

test('poll refreshes summaries, never overwrites the active draft, and expires a removed candidate', async () => {
  const h = await panel(), {$, state} = h;
  await h.row(0);
  h.input('positive', 'keep my edits'); h.input('negative', 'avoid'); h.input('tags', 'blue');
  await h.click(h.target('words'));
  await h.tick();
  assert.equal(h.sent('items').length, 1);
  state.items.unshift(candidate('C')); state.revision++;
  await h.tick();
  assert.equal($('count').textContent, '3');
  assert.equal($('positive').value, 'keep my edits');
  assert.equal($('negative').value, 'avoid');
  assert.equal($('tags').value, 'blue');
  assert.equal(h.target('words').checked, true);
  assert.equal($('approve').disabled, false);
  assert.deepEqual(h.sent('detail'), [{id: 'A'}]);
  assert.equal(h.sent('libraries').length, 1);
  state.items = [candidate('C')]; state.revision++;
  await h.tick();
  assert.equal($('positive').value, 'keep my edits');
  assert.equal($('approve').disabled, true);
  assert.equal($('discard').disabled, true);
  assert.match($('notice').textContent, /其他窗口|已处理|失效/);
  assert.equal(h.sent('approve').length, 0);
});

test('hidden document, hidden iframe and stopped service do not poll; a late poll cannot undo stop', async () => {
  const h = await panel(), {$, state, document} = h;
  document.hidden = true; document.emit('visibilitychange'); await h.tick();
  state.frameVisible = false; document.hidden = false; document.emit('visibilitychange'); await h.tick();
  assert.equal(h.sent('status').length, 1);
  state.frameVisible = true; document.emit('visibilitychange'); await turn();
  assert.equal(h.sent('status').length, 2);
  const stale = h.hold('status');
  await h.tick(); await h.tick();
  assert.equal(h.sent('status').length, 3);
  await h.click('toggle');
  assert.deepEqual(h.sent('stop'), [{}]);
  const count = h.calls.length;
  await stale({running: true, groups: [], counts: {}, transport: {}, revision: 99});
  await h.tick();
  assert.equal(h.calls.length, count);
  assert.match($('status').textContent, /停用/);
});

test('latest choice wins across pages and a stale library response cannot replace its targets', async () => {
  const h = await panel(Array.from({length: 11}, (_, i) => candidate(String(i))));
  const {$} = h, first = h.hold('detail');
  await h.row(0); await h.click('next');
  assert.equal($('pages').textContent, '2 / 2');
  const oldLibraries = h.hold('libraries');
  await h.row(0);
  assert.equal($('positive').value, 'draft 10');
  await first(candidate('0'));
  assert.equal($('positive').value, 'draft 10');
  await h.click('prev'); await h.row(1); await h.click(h.target('art'));
  await oldLibraries({libraries: [library('stale')]});
  assert.equal($('positive').value, 'draft 1');
  assert.equal(h.target('stale'), undefined);
  assert.equal(h.target('art').checked, true);
  assert.deepEqual(h.sent('detail'), [{id: '0'}, {id: '10'}, {id: '1'}]);
});

test('reselecting the current row cancels a pending switch to a different row', async () => {
  const h = await panel();
  await h.row(0);
  const late = h.hold('detail');
  await h.row(1); await h.row(0);
  await late(candidate('B'));
  assert.equal(h.$('positive').value, 'draft A');
});

test('declining a dirty switch or starting a new draft prevents delayed detail from taking over', async () => {
  const h = await panel();
  await h.row(0); h.input('positive', 'private edit');
  h.state.confirm = false;
  await h.row(1);
  assert.equal(h.confirmations.length, 1);
  assert.equal(h.sent('detail').length, 1);
  assert.equal(h.$('positive').value, 'private edit');
  h.state.confirm = true;
  const late = h.hold('detail');
  await h.row(1); await h.click('new'); h.input('positive', 'manual edit');
  await late(candidate('B'));
  assert.equal(h.$('positive').value, 'manual edit');
  assert.match(h.$('title').textContent, /手动/);
});

test('replacing an image clears original consent, ignores stale inspection and submits only the last file', async () => {
  const h = await panel([candidate('A', {preview_b64: 'OLD', has_metadata: true})]), {$} = h;
  await h.row(0); h.input('positive', 'user wins');
  await h.click(h.target('words')); await h.click('keep');
  assert.equal($('keep').checked, true);
  const first = h.hold('inspect'), last = h.hold('inspect');
  await h.drop('YWJj');
  assert.equal($('approve').disabled, true);
  assert.equal($('keep').checked, false);
  $('file').files = [{size: 3, data: 'ZGVm'}]; $('file').emit('change'); await turn();
  await last({has_metadata: false, preview_b64: 'NEW', positive: 'do not import'});
  await first({has_metadata: true, preview_b64: 'STALE'});
  assert.equal($('thumb').src, 'data:image/webp;base64,NEW');
  assert.equal($('keepWrap').hidden, true);
  assert.equal($('positive').value, 'user wins');
  assert.deepEqual(h.sent('inspect'), [{image_b64: 'YWJj'}, {image_b64: 'ZGVm'}]);
  await h.click('approve');
  const [body] = h.sent('approve');
  assert.equal(body.media, 'attachment');
  assert.equal(body.image_b64, 'ZGVm');
  assert.equal(body.keep_original, false);
  assert.equal(body.positive, 'user wins');
});

test('failed image replacement cannot silently reuse the candidate original', async () => {
  const h = await panel([candidate('A', {preview_b64: 'OLD', has_metadata: true})]);
  await h.row(0); await h.click(h.target('art')); await h.click('keep');
  const reply = h.hold('inspect');
  await h.drop('YWJj'); await reply(new Error('invalid picture'));
  assert.equal(h.$('thumb').hidden, true);
  assert.match(h.$('notice').textContent, /invalid picture/);
  await h.click('approve');
  const [body] = h.sent('approve');
  assert.equal(body.media, 'none');
  assert.equal(body.keep_original, false);
  assert.ok(!('image_b64' in body));
});

test('manual entry works while stopped; no preselection, unchecking the last target disables approval', async () => {
  const h = await panel([], false), {$} = h;
  await h.click('create'); h.input('positive', 'manual');
  assert.deepEqual($('targets').querySelectorAll('input').map(e => e.value), ['words', 'art']);
  assert.equal($('approve').disabled, true);
  await h.click(h.target('words')); await h.click(h.target('art')); await h.click(h.target('words'));
  assert.equal($('approve').disabled, false);
  await h.click(h.target('art'));
  assert.equal($('approve').disabled, true);
  await h.click('approve');
  assert.equal(h.sent('approve').length, 0);
  await h.click(h.target('words'));
  const libs = h.hold('libraries');
  await h.click('reloadLibs');
  assert.equal($('approve').disabled, true);
  await libs({libraries: [library('art', 'style-md')]});
  assert.equal($('approve').disabled, true);
  assert.equal($('positive').value, 'manual');
  assert.equal(h.sent('start').length, 0);
});

test('failed approval retains edits, media and targets; single retry reports receipt and resets editor', async () => {
  const h = await panel([candidate('A', {groups: [group], preview_b64: 'OLD', has_metadata: true}), candidate('B')]);
  const {$} = h;
  await h.row(0); h.input('positive', 'edited'); h.input('tags', 'blue，red; blue');
  await h.click('keep'); await h.click(h.target('words')); await h.click(h.target('art'));
  const finish = h.hold('approve');
  await h.click('approve'); await h.click('approve'); await h.row(1);
  assert.equal(h.sent('approve').length, 1);
  assert.equal(h.sent('detail').length, 1);
  for (const id of ['approve', 'discard', 'clear', 'new']) assert.equal($(id).disabled, true, id);
  await finish(new Error('write failed'));
  assert.equal($('editor').hidden, false);
  assert.equal($('positive').value, 'edited');
  assert.equal($('keep').checked, true);
  assert.equal($('approve').disabled, false);
  assert.match($('notice').textContent, /write failed/);
  assert.ok($('notice').classList.contains('error'));
  const retry = h.hold('approve');
  await h.click('approve');
  h.state.items = [candidate('B')]; h.state.revision++;
  await retry({...receipt, duplicate: true, has_original: true});
  const [first, second] = h.sent('approve');
  assert.deepEqual(first, second);
  assert.equal(first.id, 'A'); assert.equal(first.confirm, true);
  assert.equal(first.media, 'candidate'); assert.equal(first.keep_original, true);
  assert.deepEqual(first.tags, ['blue', 'red']);
  assert.deepEqual(first.groups, [group]);
  assert.deepEqual(first.targets, ['words', 'art']);
  assert.equal($('editor').hidden, true);
  assert.equal($('count').textContent, '1');
  assert.match($('notice').textContent, /已复用.*R-42.*已保存原图.*微型预览/);
  assert.equal($('notice').classList.contains('error'), false);
  for (const {name, url, options} of h.calls) {
    assert.equal(url, '/api/qqinbox/' + name);
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.method ?? 'GET', ['status', 'items', 'libraries'].includes(name) ? 'GET' : 'POST');
  }
});

test('pending detail cannot overwrite a fresh edit or restore a row removed by polling', async () => {
  const h = await panel();
  await h.row(0);
  const late = h.hold('detail');
  await h.row(1); h.input('positive', 'typed during load');
  await late(candidate('B'));
  assert.equal(h.$('positive').value, 'typed during load');
  const removed = h.hold('detail');
  await h.row(1);
  h.state.items = [candidate('A')]; h.state.revision++;
  await h.tick(); await removed(candidate('B'));
  assert.equal(h.$('positive').value, 'typed during load');
  assert.equal(h.sent('detail').length, 3);
});

test('changing a target during automatic inspection cancels the old approval snapshot', async () => {
  const h = await panel([], false);
  await h.click('new'); h.input('positive', '<lora:demo:0>'); await h.click(h.target('words'));
  const delayed = h.hold('inspect');
  await h.click('approve');
  await h.click(h.target('words')); await h.click(h.target('art'));
  await delayed({groups: []});
  assert.equal(h.sent('approve').length, 0);
  assert.equal(h.target('art').checked, true);
  assert.equal(h.$('approve').disabled, false);
});

test('reloading libraries during inspection must not approve a target that disappeared', async () => {
  const h = await panel([], false);
  await h.click('new'); h.input('positive', 'sample <lora:>');
  await h.click(h.target('words')); await h.click(h.target('art'));
  const inspect = h.hold('inspect');
  await h.click('approve');
  const libs = h.hold('libraries');
  await h.click('reloadLibs'); await libs({libraries: [library('art', 'style-md')]});
  assert.deepEqual(h.$('targets').querySelectorAll('input:checked').map(e => e.value), ['art']);
  await inspect({groups: []});
  assert.deepEqual(h.sent('approve').map(body => body.targets), []);
  assert.equal(h.$('positive').value, 'sample <lora:>');
  assert.equal(h.$('approve').disabled, false);
});

test('explicitly removing an extracted LoRA does not restore it on approval', async () => {
  const h = await panel([], false);
  await h.click('new'); h.input('positive', '<lora:demo:0>'); await h.click(h.target('words'));
  const parse = h.hold('inspect');
  await h.click('parse'); await parse({groups: [group]});
  const row = h.$('loras').children[0];
  await h.click(row.children.find(e => e.tag === 'button'));
  assert.equal(h.$('loras').children.length, 0);
  await h.click('approve');
  assert.equal(h.sent('inspect').length, 1);
  assert.deepEqual(h.sent('approve')[0].groups, []);
});

test('automatic extraction is single-flight and zero weights require review before saving', async () => {
  const h = await panel([], false), {$} = h;
  await h.click('new'); h.input('positive', '<lora:demo:0>'); await h.click(h.target('art'));
  const parse = h.hold('inspect');
  await h.click('approve'); await h.click('approve');
  assert.equal(h.sent('inspect').length, 1);
  assert.equal($('approve').disabled, true);
  await parse({groups: [group]});
  assert.equal(h.sent('approve').length, 0);
  assert.equal($('loras').children.length, 1);
  await h.click(h.target('art'));
  assert.equal($('approve').disabled, true);
  await h.click(h.target('words')); await h.click('approve');
  assert.equal(h.sent('inspect').length, 1);
  assert.deepEqual(h.sent('approve')[0].groups, [group]);
  assert.deepEqual(h.sent('approve')[0].targets, ['words']);
  assert.match($('notice').textContent, /已入库.*R-42/);
});
