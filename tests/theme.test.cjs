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

function panelDoc(url = origin + '/plugin/viewer/') {
  const links = new Map();
  return {
    URL: url, links, documentElement: { dataset: {} },
    head: {
      querySelector(selector) { return links.get(selector); },
      appendChild(link) { links.set(`link[data-bridge-style="${link.dataset.bridgeStyle}"]`, link); }
    },
    createElement(tag) { assert.equal(tag, 'link'); return { dataset: {} }; }
  };
}

function harness(saved, systemLight = false, disabled = false) {
  const root = { dataset: {} }, meta = {}, handlers = {}, changes = [];
  const picker = () => ({ addEventListener(type, fn) { this[type] = fn; } });
  const controls = { themePicker: picker(), toolbarTheme: picker() };
  const frame = { dataset: { panelUrl: '/plugin/viewer/' }, contentDocument: panelDoc() };
  const store = new Map(saved == null ? [] : [[key, saved]]);
  const localStorage = {
    getItem(k) { if (disabled) throw Error('disabled'); return store.get(k); },
    setItem(k,v) { if (disabled) throw Error('disabled'); store.set(k,v); }
  };
  const light = { matches: systemLight, addEventListener(type, fn) { this[type] = fn; } };
  const window = {
    matchMedia(query) { assert.equal(query, '(prefers-color-scheme: light)'); return light; },
    addEventListener(type, fn) { handlers[type] = fn; },
    dispatchEvent(event) { if (event.type === 'bridge:themechange') changes.push(event.detail); }
  };
  const document = {
    documentElement: root, readyState: 'loading',
    querySelector(selector) { return selector === 'meta[name="theme-color"]' ? meta : null; },
    getElementById(id) { return id === 'panelFrame' ? frame : controls[id]; },
    addEventListener(type, fn) { handlers[type] = fn; }
  };
  const context = { window, document, localStorage, location: { origin }, URL,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } } };
  vm.runInNewContext(read('theme.js'), context, { filename: 'theme.js' });
  return { api:window.BridgeTheme, root, meta, controls, frame, store, light, handlers, changes };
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

test('motion respects accessibility settings; no continuous animations, blur or polling', () => {
  const css = ['theme.css','theme-panel.css','studio.css','panel.css','desk.css'].map(read).join('\n');
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.match(css, /animation:none!important/);
  assert.doesNotMatch(css, /\bblur\(|\binfinite\b/);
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
