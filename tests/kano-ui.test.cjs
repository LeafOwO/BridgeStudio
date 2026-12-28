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
