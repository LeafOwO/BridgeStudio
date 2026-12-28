// 命令面板与新增前端入口的离线检查（K-19 / 前端接线）。
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');

function loadPalette(doc) {
  const context = {console};
  context.document = doc;
  context.window = context;
  context.globalThis = context;
  vm.createContext(context);
  vm.runInContext(readFileSync(join(root, 'web/static/command-palette.js'), 'utf8'), context);
  return context;
}

test('command palette filters commands by label, group and id', () => {
  const ctx = loadPalette();
  const api = ctx.BridgeCommandPalette;
  assert.ok(api && typeof api.filterCommands === 'function');
  const commands = [
    {id: 'nav-gal', group: '导航', label: '打开图库'},
    {id: 'nav-queue', group: '导航', label: '打开任务中心'},
    {id: 'refresh-panel', group: '工具', label: '刷新当前面板'},
  ];
  assert.equal(api.filterCommands(commands, '').length, 3);
  assert.deepEqual(api.filterCommands(commands, '图库').map(c => c.id), ['nav-gal']);
  assert.deepEqual(api.filterCommands(commands, '任务 中心').map(c => c.id), ['nav-queue']);
  assert.deepEqual(api.filterCommands(commands, 'nav-queue').map(c => c.id), ['nav-queue']);
  assert.deepEqual(api.filterCommands(commands, '没有这个').map(c => c.id), []);
});

test('command palette static commands cover navigation and tools', () => {
  const ctx = loadPalette();
  ctx.document = {
    querySelectorAll: () => [],
    querySelector: () => null,
    getElementById: () => null,
  };
  const list = ctx.BridgeCommandPalette.staticCommands();
  assert.ok(list.length >= 7);
  for (const id of ['nav-gen', 'nav-queue', 'nav-gal', 'open-settings', 'open-machine', 'refresh-panel']) {
    assert.ok(list.some(c => c.id === id), id);
  }
});

test('index wires new host scripts, styles and UI containers', () => {
  const html = readFileSync(join(root, 'web/static/index.html'), 'utf8');
  for (const token of [
    'id="instanceSel"', 'id="titlebarSlots"', 'id="backgroundTasks"', 'id="downloadQueue"',
    'id="pluginSettingsBox"', 'id="pluginLogBox"', 'id="pluginPackageFile"', 'id="shelfCompareDiff"',
    'id="shelfBatchMove"', 'id="shelfBatchCopy"', 'id="shelfBatchRename"', 'id="machineGpuSelect"',
    'id="updateRelease"', 'id="updateDownload"', 'id="envHealthCard"', 'id="gitMirrorCard"',
    '/static/command-palette.js', '/static/platform-ui.js', '/static/kano-extras.js',
    '/static/command-palette.css', '/static/platform-extra.css',
  ]) {
    assert.ok(html.includes(token), token);
  }
  assert.ok(html.indexOf('/static/command-palette.js') > html.indexOf('/static/core.js'));
  assert.ok(html.indexOf('/static/platform-ui.js') > html.indexOf('/static/core.js'));
});

test('command palette open-comfy resolves panel buttons by data-panel or data-panel-id', () => {
  let clicked = 0;
  const seen = [];
  const fakeDoc = {
    querySelector(sel) {
      seen.push(sel);
      if (sel.indexOf('[data-panel="webui"]') >= 0) return {click() { clicked += 1; }};
      return null;
    },
    querySelectorAll: () => [],
    getElementById: () => null,
  };
  const ctx = loadPalette(fakeDoc);
  const cmd = ctx.BridgeCommandPalette.staticCommands().find(c => c.id === 'open-comfy');
  assert.ok(cmd);
  cmd.run();
  assert.equal(clicked, 1);
  assert.ok(seen.some(sel => sel.indexOf('[data-panel="webui"]') >= 0));
});

test('kano extras exposes workflow cover, order, trash and filter controls', () => {
  const text = readFileSync(join(root, 'web/static/kano-extras.js'), 'utf8');
  for (const token of ['wfCoverEdit', 'wfOrderEdit', 'wfTrash', 'wfFavFilter', 'wfTagFilter',
    '/api/workflow/meta', '/api/workflow/trash', 'changes: { cover:', 'changes: { order:']) {
    assert.ok(text.includes(token), token);
  }
  assert.ok(!/\binnerHTML\s*=/.test(text));
});

test('WebUI waits for readiness, opens only the host action and loads the selected log', async () => {
  const nodes = {}, pending = [], opened = [], logs = [];
  const element = () => ({value: '', append() {}, replaceChildren() {}});
  const node = id => nodes[id] ||= element();
  const document = {getElementById: node, createElement: element, addEventListener() {}};
  const window = {top: {bridgeNativeComfy: true}, open: url => opened.push(url)};
  let status = {up: false, loopback: true, url: 'http://127.0.0.1:8188', instance: {id: 'a', name: 'A'}};
  const fetch = async (path, opts) => {
    let data = status;
    if (path.endsWith('/log')) {
      const name = opts.body ? JSON.parse(opts.body).name : 'new';
      logs.push(name);
      data = {name, batches: ['new', 'old'], text: 'batch:' + name};
    }
    return {ok: true, json: async () => ({data})};
  };
  vm.runInNewContext(readFileSync(join(root, 'plugins/webui/static/app.js'), 'utf8'), {
    document, window, fetch, URL, clearTimeout() {}, setTimeout(fn) { pending.push(fn); }
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(node('open').disabled, true);
  assert.equal(pending.length, 1);
  status = {...status, up: true};
  await pending.shift()();
  assert.equal(node('open').disabled, false);
  assert.equal(node('native').hidden, false);
  node('native').onclick();
  assert.deepEqual(opened, ['/plugin/webui/#desktop']);
  node('logName').value = 'old';
  await node('logName').onchange();
  assert.deepEqual(logs, ['new', 'old']);
  assert.equal(node('logText').textContent, 'batch:old');
  status = {...status, up: false, loopback: false, error_code: 'remote_not_allowed'};
  await node('retry').onclick();
  assert.equal(node('native').hidden, true);
  assert.equal(node('open').disabled, true);
  assert.equal(pending.length, 0);
});

test('ComfyUI toolbar never opens a cached instance URL or requires the native host', async () => {
  let button, panel, target;
  const header = {insertBefore(el) { button = el; }};
  const window = {agentBridgePanels: {open(id) { panel = id; return true; }}, open(url) { target = url; }};
  const document = {getElementById() {}, querySelector() { return header; }, createElement() { return {}; }};
  const fetch = async () => ({ok: true, json: async () => ({data: {url: 'http://127.0.0.1:8188', loopback: true}})});
  vm.runInNewContext(readFileSync(join(root, 'web/static/kano-extras.js'), 'utf8'), {window, document, fetch});
  await new Promise(resolve => setImmediate(resolve));
  button.onclick();
  assert.equal(panel, 'webui');
  assert.equal(target, undefined);
  window.bridgeNativeComfy = true;
  button.onclick();
  assert.equal(target, '/plugin/webui/#desktop');
});

test('platform-ui health card asks for the ComfyUI network probe', () => {
  const text = readFileSync(join(root, 'web/static/platform-ui.js'), 'utf8');
  assert.ok(text.includes('/api/env_manager/health?include_network=1'));
});

test('new classic scripts are guarded IIFEs and avoid inline handlers', () => {
  for (const name of ['platform-ui.js', 'command-palette.js', 'kano-extras.js']) {
    const text = readFileSync(join(root, 'web/static', name), 'utf8');
    assert.match(text, /\(function\s*\(/, name);
    assert.ok(!/\binnerHTML\s*=/.test(text), name + ' must not use innerHTML');
    assert.ok(!/\bparent\.(document|state)\b/.test(text), name + ' must not touch parent state');
  }
});
