'use strict';
// Synthetic DOM and media queries only. No browser, network or user data.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const read = name => readFileSync(join(__dirname, '..', 'web', 'static', name), 'utf8');
const origin = 'https://studio.invalid';
const key = 'bridge.studio.theme';
const starKey = key + '.star';
const appearanceKey = key + '.appearance';

function styleStub() {
  return {
    setProperty(name, value) { this[name] = String(value); },
    removeProperty(name) { delete this[name]; }
  };
}

function panelDoc(url = origin + '/plugin/viewer/') {
  const links = new Map();
  return {
    URL: url, links, documentElement: { dataset: {}, style: styleStub() },
    head: {
      querySelector(selector) { return links.get(selector); },
      appendChild(link) { links.set(`link[data-bridge-style="${link.dataset.bridgeStyle}"]`, link); }
    },
    createElement(tag) { assert.equal(tag, 'link'); return { dataset: {} }; }
  };
}

function harness(saved, systemLight = false, disabled = false, brand) {
  const root = { dataset: {}, style: styleStub() }, meta = {}, handlers = {}, changes = [];
  const picker = () => ({ addEventListener(type, fn) { this[type] = fn; } });
  const controls = { themePicker: picker(), toolbarTheme: picker() };
  const frame = { dataset: { panelUrl: '/plugin/viewer/' }, contentDocument: panelDoc() };
  const store = new Map(saved == null ? [] : [[key, saved]]);
  if (brand?.saved) store.set(starKey, brand.saved);
  if (brand?.appearance) store.set(appearanceKey, brand.appearance);
  const localStorage = {
    getItem(k) { if (disabled) throw Error('disabled'); return store.get(k); },
    setItem(k,v) { if (disabled) throw Error('disabled'); store.set(k,v); },
    removeItem(k) { if (disabled) throw Error('disabled'); store.delete(k); }
  };
  const light = { matches: systemLight, addEventListener(type, fn) { this[type] = fn; } };
  const window = {
    ...brand?.timers,
    CSS: { supports: selector => selector === 'selector(select:open)' },
    matchMedia(query) { assert.equal(query, '(prefers-color-scheme: light)'); return light; },
    addEventListener(type, fn) { handlers[type] = fn; },
    dispatchEvent(event) { if (event.type === 'bridge:themechange') changes.push(event.detail); }
  };
  const document = {
    documentElement: root, readyState: 'loading',
    querySelector(selector) { return selector === 'meta[name="theme-color"]' ? meta : brand?.nodes[selector]; },
    createElement: brand?.create,
    createElementNS: (_, tag) => brand.create(tag),
    getElementById(id) { return id === 'panelFrame' ? frame : controls[id]; },
    addEventListener(type, fn) { handlers[type === 'keydown' ? 'document:keydown' : type] = fn; }
  };
  const context = { window, document, localStorage, location: { origin }, URL, Date: brand?.clock || Date,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } } };
  vm.runInNewContext(read('theme.js'), context, { filename: 'theme.js' });
  return { api:window.BridgeTheme, root, meta, controls, frame, store, localStorage, light, handlers, changes, document };
}

function workbench(saved, disabled = false) {
  const elements = [], timers = new Map();
  let time = new Date(2026, 11, 31, 23, 30);
  class Clock extends Date {
    constructor(value = time) { super(value); }
  }
  function create(tag) {
    const node = {
      tag, children: [], attrs: {}, classes: new Set(),
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      setAttribute(name, value) { this.attrs[name] = value; },
      addEventListener(type, fn) { this[type] = fn; },
      style: { setProperty(name, value) { this[name] = value; } }
    };
    node.classList = {
      add: name => node.classes.add(name),
      toggle: (name, on) => on ? node.classes.add(name) : node.classes.delete(name)
    };
    elements.push(node);
    return node;
  }
  const header = create('svg'), card = create('div');
  card.querySelector = () => create('label');
  const h = harness('ink', false, disabled, {
    saved, create, clock: Clock, nodes: { 'header .brand > svg': header, '.theme-card': card },
    timers: {
      setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
      clearTimeout(fn) { timers.delete(fn); }
    }
  });
  return {
    ...h, header, elements, timers,
    input: type => elements.find(node => node.type === type),
    choose: value => elements.find(node => node.value === value).change(),
    task: detail => h.handlers['mimi:taskstatus']({detail}),
    advance(ms) { time = new Date(+time + ms); }
  };
}

test('clean URL first, resolve theme before CSS; annotations is a classic ordered defer script', () => {
  const html = read('index.html');
  const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ['app','tab-gen','positive','negative','result','go','stop','panelHost','panelFrame','themePicker','toolbarTheme']) assert.ok(ids.includes(id), id);
  const theme = html.indexOf('<script src="/static/theme.js"></script>');
  assert.ok(html.indexOf('history.replaceState') >= 0 && html.indexOf('history.replaceState') < theme && theme < html.indexOf('<link'));
  for (const css of ['/static/theme.css','/static/jobs.css','/plugin/annotations/annotations.css']) assert.ok(html.includes(`href="${css}"`));
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*>/g)];
  const names = scripts.map(m => m[1]);
  const index = names.indexOf('/plugin/annotations/annotations.js');
  assert.ok(index > 0);
  assert.equal(names[index-1], '/static/core.js');
  assert.equal(names[index+1], '/static/status.js');
  for (const name of ['/static/gallery.js','/static/presets-lora.js']) assert.ok(index < names.indexOf(name));
  assert.match(scripts[index][0], /\bdefer\b/);
  assert.doesNotMatch(scripts[index][0], /\b(?:module|async)\b/i);
});

test('bootstrap remembers a mode before DOMContentLoaded, then both native pickers stay synchronized', () => {
  const h = harness('dusk');
  assert.equal(h.api.get(), 'dusk');
  assert.equal(h.root.dataset.theme, 'dusk');
  assert.equal(h.meta.content, '#2c2037');
  h.handlers.DOMContentLoaded();
  const {themePicker, toolbarTheme} = h.controls;
  assert.equal(toolbarTheme.value, 'dusk');
  toolbarTheme.value = 'porcelain'; toolbarTheme.change();
  assert.equal(themePicker.value, 'porcelain');
  assert.equal(h.store.get(key), 'porcelain');
  themePicker.value = 'ink'; themePicker.change();
  assert.equal(toolbarTheme.value, 'ink');
  assert.equal(h.api.set('not-a-theme'), false);
  assert.equal(h.api.get(), 'ink');
  assert.equal(h.store.get(key), 'ink');
  assert.equal(h.changes.at(-1).theme, 'ink');
});

test('system follows OS changes, explicit modes do not; storage events never write back', () => {
  const h = harness('unknown', true);
  assert.equal(h.api.get(), 'system');
  assert.equal(h.root.dataset.theme, 'porcelain');
  h.light.matches = false; h.light.change();
  assert.equal(h.root.dataset.theme, 'ink');
  assert.equal(h.root.dataset.themeMode, 'system');
  assert.equal(h.api.set('dusk'), true);
  h.light.matches = true; h.light.change();
  assert.equal(h.root.dataset.theme, 'dusk');
  h.handlers.storage({key:'unrelated', newValue:'ink'});
  assert.equal(h.api.get(), 'dusk');
  h.handlers.storage({key, newValue:'ink'});
  assert.equal(h.root.dataset.theme, 'ink');
  assert.equal(h.store.get(key), 'dusk');
  h.handlers.storage({key, newValue:null});
  assert.equal(h.api.get(), 'system');
  assert.equal(h.root.dataset.theme, 'porcelain');
});

test('blocked storage still allows in-page mode changes', () => {
  const h = harness(null, false, true);
  assert.equal(h.api.get(), 'system');
  assert.equal(h.api.set('porcelain'), true);
  assert.equal(h.root.dataset.theme, 'porcelain');
  assert.equal(h.store.size, 0);
});

test('header and previews use independent gradient IDs, with a separate star and saved custom color', () => {
  const h = workbench();
  h.handlers.DOMContentLoaded();
  const marks = h.elements.filter(el => el.tag === 'svg');
  const ids = new Set();
  assert.equal(marks.length, 5);
  for (const mark of marks) {
    const [defs, rear, front, outline, fill] = mark.children;
    const [fenrir, mimi] = defs.children;
    for (const gradient of defs.children) ids.add(gradient.attrs.id);
    assert.equal(rear.attrs.fill, 'url(#' + fenrir.attrs.id + ')');
    assert.equal(front.attrs.fill, 'url(#' + mimi.attrs.id + ')');
    assert.equal(fenrir.children[0].attrs['stop-color'], 'var(--fenrir-start)');
    assert.equal(mimi.children[1].attrs['stop-color'], 'var(--mimi-end)');
    assert.notEqual(rear.attrs.d, front.attrs.d);
    assert.equal(outline.attrs['fill-rule'], 'evenodd');
    assert.ok(outline.attrs.d.endsWith(fill.attrs.d));
    assert.equal(outline.attrs.stroke, undefined);
  }
  assert.equal(ids.size, marks.length * 2);
  const [, hero, small] = marks;
  assert.notEqual(hero.children[3].attrs.d, small.children[3].attrs.d);
  assert.equal(h.header.children[3].attrs.d, small.children[3].attrs.d);
  h.choose('custom');
  const input = h.input('color');
  input.value = '#aBcDeF'; input.input();
  h.choose('theme');
  assert.equal(h.header.style['--star-color'], 'var(--accent)');
  h.api.set('dusk');
  h.choose('custom');
  const reopened = workbench(h.store.get(starKey));
  reopened.handlers.DOMContentLoaded();
  assert.equal(reopened.header.style['--star-color'], '#aBcDeF');
  assert.equal(reopened.input('color').hidden, false);
  assert.equal(reopened.store.get(starKey), h.store.get(starKey));
});

test('each star control patches the latest preferences without losing nested extensions', () => {
  const initial = { mode:'custom', color:'#3266cc', feedback:false, extraFuture:{mode:7} };
  const h = workbench(JSON.stringify(initial));
  h.handlers.DOMContentLoaded();
  const feedback = h.input('checkbox');
  feedback.checked = true;
  feedback.change();
  assert.deepEqual(JSON.parse(h.store.get(starKey)), {...initial, feedback:true});

  // Another tab can write before its storage event reaches this document.
  const latest = {...initial, extraFuture:{mode:8, nested:[null, {enabled:true}]}, other:'kept'};
  h.store.set(starKey, JSON.stringify(latest));
  h.choose('time');
  assert.deepEqual(JSON.parse(h.store.get(starKey)), {...latest, mode:'time'});
  assert.equal(feedback.checked, false);
  h.choose('custom');
  const color = h.input('color');
  color.value = '#a4b5c6';
  color.input();
  assert.deepEqual(JSON.parse(h.store.get(starKey)), {...latest, color:color.value});
  assert.equal(h.store.get(key), 'ink');

  const reopened = workbench(h.store.get(starKey));
  reopened.handlers.DOMContentLoaded();
  assert.equal(reopened.header.style['--star-color'], color.value);
  assert.equal(reopened.input('checkbox').checked, false);
  assert.equal(reopened.store.get(starKey), h.store.get(starKey));
});

test('star display defaults do not replace missing or unsupported values on an unrelated edit', () => {
  const samples = [
    ['{', {}], ['null', {}], ['42', {}], ['"old"', {}], ['[1,2]', {}],
    ['{"mode":"next","color":"url(#x)"}', {mode:'next', color:'url(#x)'}],
    ['{"color":"#123456"}', {color:'#123456'}]
  ];
  for (const [raw, original] of samples) {
    const h = workbench(raw);
    h.handlers.DOMContentLoaded();
    assert.equal(h.store.get(starKey), raw);
    const feedback = h.input('checkbox');
    feedback.checked = false;
    feedback.change();
    assert.deepEqual(JSON.parse(h.store.get(starKey)), {...original, feedback:false});
  }
});

test('a failed write keeps local edits for the next save alongside the latest extensions', () => {
  const h = workbench('{"mode":"custom","color":"#3266cc","future":1}');
  h.handlers.DOMContentLoaded();
  const write = h.localStorage.setItem;
  h.localStorage.setItem = () => { throw Error('quota'); };
  h.choose('time');
  assert.equal(h.timers.size, 1);
  assert.equal(JSON.parse(h.store.get(starKey)).mode, 'custom');
  h.localStorage.setItem = write;
  h.store.set(starKey, '{"mode":"custom","color":"#123456","future":2}');
  const feedback = h.input('checkbox');
  feedback.checked = false;
  feedback.change();
  assert.deepEqual(JSON.parse(h.store.get(starKey)), {mode:'time', color:'#123456', future:2, feedback:false});
  assert.equal(h.elements.find(el => el.attrs.role === 'status').hidden, true);
});

test('task replay, error priority, opt-out and completion never overwrite star preferences', () => {
  const saved = JSON.stringify({mode:'custom', color:'#567abc', feedback:true});
  const h = workbench(saved);
  h.task({active:true, error:false, progress:0.45});
  h.handlers.DOMContentLoaded();
  const empty = () => h.header.style['--star-empty'];
  assert.equal(empty(), '55%');
  h.task({active:true, error:false});
  assert.equal(empty(), '100%');
  h.task({active:true, error:true, progress:0.2});
  assert.equal(empty(), '0%');
  assert.ok(h.header.classes.has('mimi-error'));
  assert.equal(h.store.get(starKey), saved);
  const feedback = h.input('checkbox');
  feedback.checked = false; feedback.change();
  assert.equal(empty(), '100%');
  assert.ok(!h.header.classes.has('mimi-error'));
  h.task({active:true, error:false, progress:1});
  assert.equal(empty(), '100%');
  feedback.checked = true; feedback.change();
  assert.equal(empty(), '0%');
  h.task({active:false, error:false});
  assert.equal(empty(), '100%');
  assert.equal(h.header.style['--star-color'], '#567abc');
  assert.equal(h.store.get(starKey), saved);
});

test('local time schedules just the next boundary and refreshes after background suspension', () => {
  const h = workbench();
  h.handlers.DOMContentLoaded();
  assert.equal(h.timers.size, 0);
  h.choose('time');
  const hour = 3600000, night = h.header.style['--star-color'];
  assert.deepEqual([...h.timers.values()], [6.5 * hour]);
  h.advance(6.5 * hour);
  h.timers.keys().next().value();
  const morning = h.header.style['--star-color'];
  assert.notEqual(morning, night);
  assert.deepEqual([...h.timers.values()], [4 * hour]);
  h.document.hidden = true; h.handlers.visibilitychange();
  assert.equal(h.timers.size, 0);
  h.advance(7 * hour);
  h.task({active:true, error:true});
  assert.ok(!h.header.classes.has('mimi-error'));
  h.document.hidden = false; h.handlers.visibilitychange();
  assert.ok(h.header.classes.has('mimi-error'));
  assert.notEqual(h.header.style['--star-color'], morning);
  assert.deepEqual([...h.timers.values()], [4 * hour]);
  h.choose('classic');
  assert.equal(h.timers.size, 0);
});

test('bad values, blocked storage and remote clears preserve a usable theme panel', () => {
  const h = workbench('{', true);
  h.handlers.DOMContentLoaded();
  const base = h.header.style['--star-color'];
  h.choose('theme');
  assert.equal(h.header.style['--star-color'], 'var(--accent)');
  assert.equal(h.elements.find(el => el.attrs.role === 'status').hidden, false);
  for (const value of ['{', '{"mode":"custom","color":"url(#x)"}', '{"mode":"__proto__"}']) {
    h.handlers.storage({key:starKey, newValue:value});
    assert.equal(h.header.style['--star-color'], base);
  }
  h.handlers.storage({key:starKey, newValue:'{"mode":"custom","color":"#445599"}'});
  assert.equal(h.header.style['--star-color'], '#445599');
  h.handlers.storage({key:null, newValue:null});
  assert.equal(h.header.style['--star-color'], base);
  assert.equal(h.store.get(starKey), '{');
});

test('cached and replaced plugin documents get precisely two links, without re-navigation', () => {
  const {api,frame} = harness('ink');
  const doc = frame.contentDocument;
  assert.equal(api.applyFrame(frame), true);
  assert.deepEqual(doc.documentElement.dataset, {bridgePanel:'viewer', theme:'ink'});
  const links = [...doc.links.values()];
  assert.deepEqual(links.map(link => link.href), [origin+'/static/theme.css',origin+'/static/theme-panel.css']);
  api.set('dusk');
  assert.equal(doc.documentElement.dataset.theme, 'dusk');
  assert.deepEqual([...doc.links.values()], links);
  frame.contentDocument = panelDoc();
  assert.equal(api.applyFrame(frame), true);
  assert.equal(frame.contentDocument.links.size, 2);
  assert.equal(frame.contentDocument.documentElement.dataset.theme, 'dusk');
  api.set('ink');
  assert.equal(doc.documentElement.dataset.theme, 'dusk');
});

test('foreign, stale, detached and inaccessible frame documents are skipped', () => {
  const {api,frame} = harness('ink');
  for (const url of ['https://other.invalid/plugin/viewer/',origin+'/plugin/other/',origin+'/login','about:blank']) {
    frame.contentDocument = panelDoc(url);
    assert.equal(api.applyFrame(frame), false);
    assert.equal(frame.contentDocument.links.size, 0);
    assert.deepEqual(frame.contentDocument.documentElement.dataset, {});
  }
  frame.contentDocument = null;
  assert.equal(api.applyFrame(frame), false);
  assert.equal(api.applyFrame({get contentDocument() { throw Error('cross-origin'); }}), false);
});

function luminance(hex) {
  const rgb = Buffer.from(hex.slice(1),'hex');
  return [0.2126,0.7152,0.0722].reduce((sum, weight, i) => {
    const v = rgb[i] / 255;
    return sum + weight * (v <= 0.04045 ? v/12.92 : ((v+0.055)/1.055)**2.4);
  },0);
}

test('all three palettes cover the shared tokens with at least 4.5:1 text contrast', () => {
  const css = read('theme.css');
  const palettes = [...css.matchAll(/data-theme="(\w+)"\]\s*\{([^}]+)\}/g)];
  assert.deepEqual(palettes.map(m=>m[1]), ['ink','porcelain','dusk']);
  for (const [,mode,rules] of palettes) {
    const vars = Object.fromEntries([...rules.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6});/gi)].map(([,k,v]) => [k,luminance(v)]));
    for (const k of ['line','focus']) assert.ok(k in vars);
    const pairs = [['accent','accent-soft'],['on-accent','accent'],['on-accent','accent2']];
    for (const bg of ['bg','panel','panel2','card','field']) for (const fg of ['fg','dim','accent','err','ok','warn']) pairs.push([fg,bg]);
    for (const [a,b] of pairs) {
      const ratio = (Math.max(vars[a],vars[b])+.05)/(Math.min(vars[a],vars[b])+.05);
      assert.ok(ratio >= 4.5, `${mode} ${a}/${b}: ${ratio}`);
    }
  }
});

test('motion respects accessibility settings; glass surfaces, no continuous animations or polling', () => {
  const css = ['theme.css','theme-panel.css','studio.css','panel.css','desk.css'].map(read).join('\n');
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.match(css, /animation:none!important/);
  assert.match(css, /backdrop-filter:\s*blur\(/);
  assert.match(css, /prefers-reduced-transparency/);
  assert.doesNotMatch(css, /\binfinite\b/);
  assert.doesNotMatch(read('theme.js'), /setInterval|requestAnimationFrame|postMessage/);
  assert.doesNotMatch(read('theme-panel.css'), /--tap\s*:/);
});

test('panel load and retained-document hooks coexist with original generation and message checks', () => {
  const panel = read('panel.js'), desk = read('desk.js');
  assert.match(panel, /addEventListener\('load',[^}]*generation\+\+;[^}]*BridgeTheme\?\.applyFrame/);
  assert.match(panel, /BridgeTheme\?\.applyFrame\(state.frame\);\s*host.hidden = false/);
  assert.match(desk, /e.origin!==location.origin/);
  assert.match(desk, /e.source!==\$\('#panelFrame'\).contentWindow/);
  assert.match(desk, /ticket.generation!==generation/);
});

test('gallery without optional annotations keeps favorite, inspect and reference actions', async () => {
  const elements = new Map();
  const createElement = tag => ({ tagName:tag.toUpperCase(), value:'', children:[], append(...items){this.children.push(...items);}, replaceChildren(...items){this.children=items;} });
  function $(id) { if (!elements.has(id)) elements.set(id,createElement('div')); return elements.get(id); }
  const context = { window:{}, document:{createElement}, $, state:{galOffset:0}, URLSearchParams,
    api: async () => ({ scope:'sample',count:1,items:[{kind:'image',name:'test',relative:'test.png',url:'/demo'}] }) };
  await vm.runInNewContext(read('gallery.js')+'\nloadGallery(true)',context);
  const bar = $('#gal').children[0].children[1];
  const buttons = bar.children.filter(el=>el.tagName==='BUTTON');
  assert.equal(buttons.length,3);
  assert.ok(buttons.every(el=>typeof el.onclick==='function'));
});

const paletteBases = ['ink','porcelain','dusk','ocean','sage','linen'];
function contrastRatio(a, b) {
  const la = luminance(a), lb = luminance(b);
  return (Math.max(la, lb) + .05) / (Math.min(la, lb) + .05);
}

test('extended presets keep legacy theme aliases while new modes apply their own full palettes', () => {
  const h = harness('system');
  const app = h.api.appearance;
  assert.deepEqual(Object.keys(app).sort(),
    ['cancel','check','exportJSON','importJSON','preset','preview','reset','save'].sort());
  for (const base of paletteBases) {
    const profile = app.preset(base);
    const plain = JSON.parse(JSON.stringify(profile));
    assert.equal(plain.version, 1, base);
    assert.equal(plain.base, base);
    assert.deepEqual(Object.keys(plain.colors).sort(), [
      'accent','accent-soft','accent2','bg','card','dim','err','fg','field','focus',
      'lamp-active','lamp-error','lamp-off','lamp-ready','lamp-wait','line','ok','on-accent',
      'panel','panel2','warn'
    ].sort());
    assert.equal(app.preset('system'), null);
    assert.equal(app.preset('__proto__'), null);
    assert.equal(app.preset(null), null);
  }
  const modes = [
    ['ocean', 'ink', 'ocean', true],
    ['sage', 'porcelain', 'sage', true],
    ['linen', 'porcelain', 'linen', true],
    ['ink', 'ink', undefined, false],
    ['porcelain', 'porcelain', undefined, false],
    ['dusk', 'dusk', undefined, false],
    ['custom', 'ink', 'custom', true]
  ];
  for (const [mode, compatible, appearance, inline] of modes) {
    assert.equal(h.api.set(mode), true, mode);
    assert.equal(h.api.get(), mode);
    assert.equal(h.root.dataset.themeMode, mode);
    assert.equal(h.root.dataset.theme, compatible);
    assert.equal(h.root.dataset.appearance, appearance);
    const colors = JSON.parse(JSON.stringify(app.preset(mode === 'custom' ? 'ink' : mode).colors));
    for (const [name, value] of Object.entries(colors)) {
      assert.equal(h.root.style['--' + name], inline ? value : undefined, `${mode} --${name}`);
    }
  }
  // Invalid modes do not write or change the current explicit mode.
  assert.equal(h.api.set('ocean'), true);
  assert.equal(h.api.set('neon'), false);
  assert.equal(h.api.set('__proto__'), false);
  assert.equal(h.api.get(), 'ocean');
  assert.equal(h.store.get(key), 'ocean');
  // Saved new modes are restored on boot; unknown saved values fall back to system.
  for (const mode of ['ocean','sage','linen']) {
    const loaded = harness(mode);
    assert.equal(loaded.api.get(), mode);
    assert.equal(loaded.root.dataset.themeMode, mode);
  }
  assert.equal(harness('neon').api.get(), 'system');
});

test('profile validation covers controlled bounds, exact keys and independent text, lamp and focus contrast', () => {
  const h = harness('ink'), app = h.api.appearance, good = app.preset('ocean');
  for (const base of paletteBases) {
    const profile = app.preset(base), colors = profile.colors;
    const checked = app.check(profile);
    assert.equal(checked.ok, true, base + ': ' + checked.message);
    assert.match(checked.message, /4\.5.*3/);
    for (const [a, b] of [['accent','accent-soft'],['on-accent','accent'],['on-accent','accent2']]) {
      assert.ok(contrastRatio(colors[a], colors[b]) >= 4.5, `${base} ${a}/${b}`);
    }
    for (const bg of ['bg','panel','panel2','card','field']) {
      for (const fg of ['fg','dim','accent','ok','warn','err']) {
        assert.ok(contrastRatio(colors[fg], colors[bg]) >= 4.5, `${base} ${fg}/${bg}`);
      }
      for (const fg of ['focus','lamp-ready','lamp-active','lamp-wait','lamp-off','lamp-error']) {
        assert.ok(contrastRatio(colors[fg], colors[bg]) >= 3, `${base} ${fg}/${bg}`);
      }
    }
  }
  const clone = () => JSON.parse(JSON.stringify(good));
  const invalid = [[null,'null'], [[],'array'], ['ocean','string'], [3,'number']];
  const add = (name, mutate) => {
    const value = clone();
    mutate(value);
    invalid.push([value, name]);
  };
  add('extra root', value => { value.extra = true; });
  add('missing radius', value => { delete value.radius; });
  add('version 2', value => { value.version = 2; });
  add('base system', value => { value.base = 'system'; });
  add('base custom', value => { value.base = 'custom'; });
  add('font', value => { value.font = 'comic'; });
  add('size low', value => { value.size = 12; });
  add('size high', value => { value.size = 19; });
  add('size fraction', value => { value.size = 13.5; });
  add('density', value => { value.density = 'cozy'; });
  add('gap low', value => { value.gap = 3; });
  add('gap high', value => { value.gap = 19; });
  add('radius low', value => { value.radius = -1; });
  add('radius high', value => { value.radius = 23; });
  add('missing color', value => { delete value.colors.focus; });
  add('extra color', value => { value.colors.sun = '#ffffff'; });
  add('short color', value => { value.colors.bg = '#123'; });
  add('css color', value => { value.colors.bg = 'var(--evil)'; });
  add('non-string color', value => { value.colors.bg = null; });
  add('text contrast', value => { value.colors.fg = value.colors.bg; });
  add('lamp contrast', value => { value.colors['lamp-ready'] = value.colors.panel; });
  add('focus contrast', value => { value.colors.focus = value.colors.card; });
  add('base brightness mismatch', value => {
    const porcelain = JSON.parse(JSON.stringify(app.preset('porcelain')));
    porcelain.base = 'ink';
    Object.assign(value, porcelain);
  });
  for (const [profile, name] of invalid) {
    let result;
    assert.doesNotThrow(() => { result = app.check(profile); }, name);
    assert.equal(result.ok, false, name);
    assert.equal(typeof result.message, 'string', name);
    assert.ok(result.message.length > 0, name);
  }
  for (const [name, mutate] of [
    ['min', value => Object.assign(value, {font:'mono',size:13,density:'compact',gap:4,radius:0})],
    ['max', value => Object.assign(value, {font:'serif',size:18,density:'roomy',gap:18,radius:22})],
    ['sans', value => Object.assign(value, {font:'sans'})],
    ['system', value => Object.assign(value, {font:'system'})]
  ]) {
    const value = clone();
    mutate(value);
    const snapshot = JSON.stringify(value);
    assert.equal(app.check(value).ok, true, name);
    assert.equal(JSON.stringify(value), snapshot, name + ' must not mutate the profile');
  }
});

test('preview is non-persistent, cancel clears applied tokens, and save persists reusable custom appearance', () => {
  const h = harness('ink'), app = h.api.appearance;
  const draft = JSON.parse(JSON.stringify(app.preset('sage')));
  Object.assign(draft, {font:'serif',size:17,density:'roomy',gap:12,radius:18});
  const expected = JSON.parse(JSON.stringify(draft));
  const before = new Map(h.store);
  assert.equal(app.preview(null), false);
  assert.equal(app.preview({...draft, version:2}), false);
  assert.equal(app.preview(draft), true);
  assert.equal(h.api.get(), 'ink');
  assert.equal(h.root.dataset.themeMode, 'ink');
  assert.equal(h.root.dataset.theme, 'porcelain');
  assert.equal(h.root.dataset.appearance, 'preview');
  for (const [name, value] of Object.entries(expected.colors)) {
    assert.equal(h.root.style['--' + name], value, name);
  }
  assert.match(h.root.style['--ui-font'], /Source Han Serif SC/);
  assert.equal(h.root.style['--ui-size'], '17px');
  assert.equal(h.root.style['--ui-gap'], '12px');
  assert.equal(h.root.style['--ui-pad'], '12px');
  assert.equal(h.root.style['--r'], '18px');
  assert.equal(h.root.style['--r-sm'], '11px');
  assert.deepEqual(new Map(h.store), before);
  // The caller's object cannot alter the live preview or its exported snapshot.
  draft.colors.bg = '#ffffff';
  draft.size = 13;
  assert.equal(h.root.style['--bg'], expected.colors.bg);
  assert.equal(JSON.parse(app.exportJSON()).size, 17);
  assert.deepEqual(JSON.parse(app.exportJSON()), expected);
  app.cancel();
  assert.equal(h.root.dataset.appearance, undefined);
  assert.equal(h.root.dataset.themeMode, 'ink');
  assert.equal(h.root.dataset.theme, 'ink');
  for (const token of [...Object.keys(expected.colors).map(name => '--' + name),
    '--ui-font','--ui-size','--ui-gap','--ui-pad','--r','--r-sm']) {
    assert.equal(h.root.style[token], undefined, token + ' not cleared');
  }
  assert.deepEqual(new Map(h.store), before);
  assert.equal(JSON.parse(app.exportJSON()).base, 'ink');

  // Saving while previewing persists the validated profile and moves to custom mode.
  assert.equal(app.preview(expected), true);
  const saved = {...expected, font:'sans', size:16, density:'compact', gap:10, radius:20};
  assert.equal(app.save({...saved, extra:true}), false);
  assert.equal(app.save(saved), true);
  assert.equal(h.api.get(), 'custom');
  assert.equal(h.root.dataset.themeMode, 'custom');
  assert.equal(h.root.dataset.theme, 'porcelain');
  assert.equal(h.root.dataset.appearance, 'custom');
  assert.equal(h.store.get(appearanceKey), JSON.stringify(saved));
  assert.equal(h.store.get(key), 'custom');
  assert.match(h.root.style['--ui-font'], /^Inter,/);
  assert.equal(h.root.style['--ui-size'], '16px');
  assert.equal(h.root.style['--ui-gap'], '10px');
  assert.equal(h.root.style['--ui-pad'], '5px');
  assert.equal(h.root.style['--r'], '20px');
  assert.equal(h.root.style['--r-sm'], '12px');
  assert.deepEqual(JSON.parse(app.exportJSON()), saved);
  assert.equal(h.api.set('ocean'), true);
  assert.equal(h.api.set('custom'), true);
  assert.equal(h.root.dataset.appearance, 'custom');
  assert.equal(h.root.style['--bg'], saved.colors.bg);
  assert.equal(h.root.style['--ui-size'], '16px');
});

test('import previews only validated JSON up to 8 KiB and export round-trips without hidden persistence', () => {
  const h = harness('ink'), app = h.api.appearance;
  assert.deepEqual(JSON.parse(app.exportJSON()), JSON.parse(JSON.stringify(app.preset('ink'))));
  const profile = JSON.parse(JSON.stringify(app.preset('sage')));
  Object.assign(profile, {font:'mono',size:15,density:'roomy',gap:14,radius:9});
  const before = new Map(h.store), raw = JSON.stringify(profile);
  assert.equal(app.importJSON(raw), true);
  assert.equal(h.api.get(), 'ink');
  assert.equal(h.root.dataset.themeMode, 'ink');
  assert.equal(h.root.dataset.theme, 'porcelain');
  assert.equal(h.root.dataset.appearance, 'preview');
  assert.equal(h.root.style['--bg'], profile.colors.bg);
  assert.match(h.root.style['--ui-font'], /IBM Plex Mono/);
  assert.equal(h.root.style['--ui-size'], '15px');
  assert.equal(h.root.style['--ui-gap'], '14px');
  assert.equal(h.root.style['--ui-pad'], '12px');
  assert.equal(h.root.style['--r'], '9px');
  assert.equal(h.root.style['--r-sm'], '5px');
  assert.deepEqual(new Map(h.store), before);
  assert.deepEqual(JSON.parse(app.exportJSON()), profile);
  for (const value of [null, undefined, 7, {}, '', '{', '[]', 'null', '{"version":2}']) {
    assert.equal(app.importJSON(value), false, String(value));
  }
  // Invalid imports leave the current preview alone.
  assert.equal(h.root.style['--bg'], profile.colors.bg);
  assert.equal(h.root.dataset.appearance, 'preview');
  const linen = JSON.parse(JSON.stringify(app.preset('linen')));
  const minimum = JSON.stringify(linen);
  const exact = minimum + ' '.repeat(8192 - minimum.length);
  assert.equal(exact.length, 8192);
  assert.equal(app.importJSON(exact), true);
  assert.equal(JSON.parse(app.exportJSON()).base, 'linen');
  assert.equal(h.root.style['--bg'], linen.colors.bg);
  const oversized = JSON.stringify(app.preset('ocean'));
  assert.equal(app.importJSON(oversized + ' '.repeat(8193 - oversized.length)), false);
  assert.deepEqual(JSON.parse(app.exportJSON()), linen);
  // Only an explicit save commits the imported preview.
  assert.equal(app.save(JSON.parse(app.exportJSON())), true);
  assert.deepEqual(JSON.parse(h.store.get(appearanceKey)), linen);
  assert.equal(h.store.get(key), 'custom');
  assert.equal(h.root.dataset.appearance, 'custom');
});

test('saved custom appearance restores across boot, propagates to plugin frames and handles storage events', () => {
  const initial = JSON.parse(JSON.stringify(harness('ink').api.appearance.preset('linen')));
  Object.assign(initial, {font:'serif',size:18,density:'roomy',gap:16,radius:22});
  const raw = JSON.stringify(initial);
  const h = harness('custom', false, false, {appearance:raw});
  assert.equal(h.api.get(), 'custom');
  assert.equal(h.root.dataset.themeMode, 'custom');
  assert.equal(h.root.dataset.theme, 'porcelain');
  assert.equal(h.root.dataset.appearance, 'custom');
  assert.equal(h.root.style['--bg'], initial.colors.bg);
  assert.equal(h.root.style['--ui-size'], '18px');
  assert.equal(h.root.style['--ui-pad'], '12px');
  assert.equal(h.root.style['--r-sm'], '13px');
  const frameRoot = h.frame.contentDocument.documentElement;
  assert.equal(frameRoot.dataset.theme, 'porcelain');
  assert.equal(frameRoot.dataset.appearance, 'custom');
  assert.equal(frameRoot.style['--bg'], initial.colors.bg);
  assert.equal(frameRoot.style['--ui-size'], '18px');
  assert.equal(frameRoot.style['--lamp-active'], initial.colors['lamp-active']);
  assert.deepEqual([...h.frame.contentDocument.links.values()].map(link => link.href),
    [origin + '/static/theme.css', origin + '/static/theme-panel.css']);
  // A built-in theme clears every old custom property from the frame, including dimensions.
  assert.equal(h.api.set('ocean'), true);
  assert.equal(frameRoot.dataset.theme, 'ink');
  assert.equal(frameRoot.dataset.appearance, 'ocean');
  assert.equal(frameRoot.style['--bg'], harness('ink').api.appearance.preset('ocean').colors.bg);
  for (const token of ['--ui-font','--ui-size','--ui-gap','--ui-pad','--r','--r-sm']) {
    assert.equal(frameRoot.style[token], undefined, token);
  }
  assert.equal(h.api.set('custom'), true);
  assert.equal(frameRoot.style['--bg'], initial.colors.bg);
  assert.equal(h.api.set('system'), true);
  assert.equal(frameRoot.dataset.appearance, undefined);
  assert.equal(frameRoot.style['--bg'], undefined);

  // Another window may publish a validated appearance; it is never written back.
  const remote = JSON.parse(JSON.stringify(h.api.appearance.preset('ocean')));
  Object.assign(remote, {font:'sans',size:13,density:'compact',gap:4,radius:0});
  const remoteRaw = JSON.stringify(remote), before = new Map(h.store);
  h.handlers.storage({key:appearanceKey,newValue:remoteRaw});
  assert.deepEqual(new Map(h.store), before);
  assert.equal(h.api.set('custom'), true);
  assert.equal(h.root.style['--bg'], remote.colors.bg);
  assert.equal(h.root.style['--ui-pad'], '5px');
  h.handlers.storage({key:appearanceKey,newValue:'{"version":1,"extra":true}'});
  assert.match(h.root.style['--bg'], /^#[0-9a-f]{6}$/);
  assert.equal(h.root.dataset.themeMode, 'custom');
});

test('reset restores system, removes appearance and rolls back both keys when storage rejects writes', () => {
  const h = harness('ink'), app = h.api.appearance;
  const profile = JSON.parse(JSON.stringify(app.preset('ocean')));
  assert.equal(app.save(profile), true);
  const appearanceRaw = h.store.get(appearanceKey);
  const originalSet = h.localStorage.setItem.bind(h.localStorage);
  h.localStorage.setItem = function (name, value) {
    if (name === key) throw Object.assign(Error('quota'), {name:'QuotaExceededError'});
    return originalSet(name, value);
  };
  assert.equal(app.reset(), false);
  assert.equal(h.api.get(), 'custom');
  assert.equal(h.root.dataset.appearance, 'custom');
  assert.equal(h.root.style['--bg'], profile.colors.bg);
  assert.equal(h.store.get(appearanceKey), appearanceRaw);
  assert.equal(h.store.get(key), 'custom');
  h.localStorage.setItem = originalSet;
  assert.equal(app.reset(), true);
  assert.equal(h.api.get(), 'system');
  assert.equal(h.root.dataset.themeMode, 'system');
  assert.equal(h.root.dataset.theme, 'ink');
  assert.equal(h.root.dataset.appearance, undefined);
  assert.equal(h.root.style['--bg'], undefined);
  assert.equal(h.root.style['--ui-size'], undefined);
  assert.equal(h.store.get(key), 'system');
  assert.equal(h.store.has(appearanceKey), false);
  // With no saved custom profile, selecting custom uses the controlled base palette.
  assert.equal(h.api.set('custom'), true);
  assert.equal(h.root.style['--bg'], harness('ink').api.appearance.preset('ink').colors.bg);

  const denied = harness('ink', false, true), blocked = denied.api.appearance;
  const safe = JSON.parse(JSON.stringify(blocked.preset('sage')));
  assert.equal(blocked.preview(safe), true);
  assert.equal(denied.root.dataset.appearance, 'preview');
  assert.equal(blocked.save(safe), false);
  assert.equal(blocked.reset(), false);
  assert.equal(blocked.cancel(), undefined);
  assert.equal(denied.root.dataset.appearance, undefined);
  assert.equal(blocked.importJSON(JSON.stringify(safe)), true);
  assert.equal(denied.root.dataset.appearance, 'preview');
});

test('open studio pickers isolate dismiss and submit shortcuts without cancelling native input', () => {
  const h = harness('ink');
  h.api.set('bay');
  const listener = h.handlers['document:keydown'];
  assert.equal(typeof listener, 'function');
  let stopped = 0;
  const press = (key, open = true, ctrlKey = false, metaKey = false) => listener({
    key, ctrlKey, metaKey, target:{closest: selector => open && selector === 'select:open'},
    stopPropagation: () => { stopped++; }
  });
  press('Escape'); press('Enter', true, true); press('Enter', true, false, true);
  assert.equal(stopped, 3);
  press('ArrowDown'); press('Enter'); press('Escape', false);
  h.api.set('ink'); press('Escape'); press('Enter', true, true);
  assert.equal(stopped, 3);
});

test('studio themes are opt-in and leave no scoped styles during preview or after switching back', () => {
  for (const name of ['lotus','bay','cocoa','harbor']) {
    const h = harness(name), a = h.api.appearance;
    const panel = h.frame.contentDocument;
    assert.equal(h.api.get(), name);
    assert.equal(h.root.dataset.studioTheme, name);
    assert.equal(panel.documentElement.dataset.studioTheme, name);
    assert.equal(panel.links.size, 3);
    assert.equal(h.root.dataset.theme, 'porcelain');
    const exported = JSON.parse(a.exportJSON());
    assert.equal(a.check(exported).ok, true);
    assert.equal(exported.base, 'porcelain');
    assert.equal(a.preview(a.preset('dusk')), true);
    assert.equal(h.root.dataset.studioTheme, undefined);
    assert.equal(panel.documentElement.dataset.studioTheme, undefined);
    a.cancel();
    assert.equal(panel.documentElement.dataset.studioTheme, name);
    assert.equal(h.api.set('ink'), true);
    assert.equal(h.root.dataset.studioTheme, undefined);
    assert.equal(panel.documentElement.dataset.studioTheme, undefined);
    assert.equal(h.root.style['--bg'], undefined);
    assert.equal(h.api.set(name), true);
    assert.equal(h.store.get(key), name);
    assert.equal(panel.links.size, 3);
    assert.equal(h.store.has(appearanceKey), false);
  }
});

test('appearance editor is wired into settings with explicit preview, save, import and export controls', () => {
  const html = read('index.html'), theme = read('theme.js'), css = read('theme.css');
  for (const id of ['themeEditor','themeLayout','themeColors','themeResult','themePreview','themeSave',
    'themeCancel','themeReset','themeImport','themeFile','themeExport']) {
    assert.equal((html.match(new RegExp(`id="${id}"`, 'g')) || []).length, 1, id);
  }
  for (const mode of ['ocean','sage','linen','custom']) {
    assert.ok(html.includes(`<option value="${mode}"`), mode);
  }
  assert.ok(html.indexOf('/static/theme.js') < html.indexOf('/static/theme.css'));
  for (const token of ['--ui-size','--ui-gap','--ui-pad','--r-sm','#themeEditor .appearance-grid',
    '#themeResult.appearance-warning']) assert.ok(css.includes(token), token);
  assert.match(css, /:root:is\(\[data-appearance=custom\],\[data-appearance=preview\]\)/);
  assert.match(theme, /themeImport.*file\.click\(\)/s);
  assert.match(theme, /URL\.createObjectURL\(new Blob/);
  assert.match(theme, /selected\.size > 8192/);
  assert.match(theme, /URL\.revokeObjectURL/);
  assert.doesNotMatch(theme, /innerHTML|eval\(|new Function/);
});
