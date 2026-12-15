// Offline checks for the settings version/update card; no browser or network.
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');
const settings = readFileSync(join(root, 'web/static/settings.js'), 'utf8');
const start = settings.indexOf('// ---------- 版本与更新 ----------');
const end = settings.indexOf('// ---------- 设置页 ----------');
assert.ok(start >= 0 && end > start);
const updateScript = settings.slice(start, end);

function harness(){
  const elements = new Map();
  const calls = {api: [], toast: []};
  const timers = new Map();
  let timerSeq = 0;
  let lastDeferred = null;
  let responder = null;
  function el(id){
    if(!elements.has(id)) elements.set(id, {id, textContent: '', disabled: false, onclick: null});
    return elements.get(id);
  }
  const context = {
    console,
    URL,
    window: {},
    document: {querySelector: sel => sel.startsWith('#') ? el(sel.slice(1)) : null},
    $: sel => sel.startsWith('#') ? el(sel.slice(1)) : null,
    api: (path, opts = {}) => {
      calls.api.push({path, opts});
      if(responder) return Promise.resolve(responder(path, opts));
      return new Promise((resolve, reject) => { lastDeferred = {resolve, reject}; });
    },
    toast: (...args) => calls.toast.push(args),
    setTimeout: (fn, ms) => { const id = ++timerSeq; timers.set(id, {fn, ms}); return id; },
    clearTimeout: id => { timers.delete(id); },
  };
  vm.createContext(context);
  vm.runInContext(updateScript +
    '\nglobalThis.__update = {renderUpdate, loadUpdate, openProjectPage, UPDATE_PROJECT_URL};', context);
  return {
    context, el, calls, timers,
    get lastDeferred(){ return lastDeferred; },
    setResponder(fn){ responder = fn; },
  };
}

test('settings exposes versions, manual check and project button without dialogs', () => {
  const html = readFileSync(join(root, 'web/static/index.html'), 'utf8');
  assert.match(html, /id="updateCard"/);
  for(const id of ['curVersion', 'latestVersion', 'updateCheck', 'updateOpenProject']){
    assert.ok(html.includes(`id="${id}"`), id);
  }
  assert.ok(readFileSync(join(root, 'web/static/app.js'), 'utf8').includes('loadUpdate()'));
  assert.ok(!/toast\(/.test(updateScript));
  assert.ok(!/alert\(/.test(updateScript));
  assert.ok(!/confirm\(/.test(updateScript));
});

test('renderUpdate shows unreachable and latest version in the version slots', () => {
  const h = harness();
  const u = h.context.__update;
  u.renderUpdate({current_version: '1.2.3', status: 'unreachable', message: '无法链接至 GitHub'});
  assert.equal(h.el('curVersion').textContent, '1.2.3');
  assert.equal(h.el('latestVersion').textContent, '无法链接至 GitHub');
  assert.equal(h.calls.toast.length, 0);

  u.renderUpdate({current_version: '1.2.3', latest_version: '1.3.0', status: 'ok', has_update: true});
  assert.equal(h.el('latestVersion').textContent, '1.3.0');
  assert.match(h.el('updateHint').textContent, /新版本/);

  u.renderUpdate({current_version: '1.2.3', status: 'checking'});
  assert.equal(h.el('latestVersion').textContent, '检查中…');
  assert.equal(h.el('updateCheck').disabled, true);
});

test('manual check posts once even when clicked concurrently', async () => {
  const h = harness();
  const u = h.context.__update;
  const first = u.loadUpdate(true);
  const second = u.loadUpdate(true);
  await second;
  assert.equal(h.calls.api.length, 1);
  assert.equal(h.calls.api[0].path, '/api/update/check');
  assert.equal(h.calls.api[0].opts.method, 'POST');
  assert.equal(h.el('updateCheck').disabled, true);
  h.lastDeferred.resolve({current_version: '1.2.3', latest_version: '1.3.0', status: 'ok', has_update: true});
  await first;
  assert.equal(h.el('latestVersion').textContent, '1.3.0');
  assert.equal(h.el('updateCheck').disabled, false);
  assert.equal(h.calls.toast.length, 0);
});

test('failed check stays inline and never pops up', async () => {
  const h = harness();
  const pending = h.context.__update.loadUpdate(true);
  h.lastDeferred.reject(new Error('offline'));
  await pending;
  assert.equal(h.el('latestVersion').textContent, '无法链接至 GitHub');
  assert.equal(h.el('updateCheck').disabled, false);
  assert.equal(h.calls.toast.length, 0);
});

test('opening settings reads cached status without starting a check', async () => {
  const h = harness();
  h.setResponder(() => ({current_version: '1.2.3', latest_version: '1.2.3', status: 'ok', has_update: false}));
  await h.context.__update.loadUpdate(false);
  assert.equal(h.calls.api.length, 1);
  assert.equal(h.calls.api[0].path, '/api/update/status');
  assert.equal(h.calls.api[0].opts.method, undefined);
});

test('project button opens the exact repository URL via safeOpen', () => {
  const h = harness();
  const opened = [];
  h.context.window.BridgeSDK = {
    safeOpen: (url, opts) => { opened.push({url, opts}); return {}; },
  };
  h.context.__update.openProjectPage();
  assert.equal(opened.length, 1);
  assert.equal(opened[0].url, 'https://github.com/LeafOwO/BridgeStudio');
  assert.equal(opened[0].opts.allowExternal, true);
});
