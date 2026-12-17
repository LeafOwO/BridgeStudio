// Offline checks for first-run setup wizard scanning, path import and save messaging.
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');
const setupSrc = readFileSync(join(root, 'web/static/setup.js'), 'utf8');

function harness(){
  const elements = new Map();
  const apiCalls = [];
  let apiImpl = null;
  let timerCount = 0;
  function makeEl(id){
    return {
      id, value: '', checked: false, disabled: false, textContent: '', innerHTML: '',
      style: {}, dataset: {}, options: [], files: [],
      classList: {add(){}, remove(){}, toggle(){}},
      addEventListener(){}, appendChild(){}, querySelectorAll(){ return []; },
      querySelector(){ return null; }, focus(){}, click(){},
    };
  }
  function el(id){
    if(!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  }
  const context = {
    console, URL, Set, Map, Promise,
    esc: value => String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch])),
    setTimeout: () => { timerCount += 1; return timerCount; },
    clearTimeout: () => {},
    location: {search: ''},
    document: {
      querySelector: sel => sel.startsWith('#') ? el(sel.slice(1)) : null,
      createElement: tag => makeEl(tag),
    },
    $: sel => sel.startsWith('#') ? el(sel.slice(1)) : null,
    api: async (path, opts = {}) => {
      apiCalls.push([path, opts]);
      if(apiImpl) return apiImpl(path, opts);
      return {};
    },
    toast: () => {},
    loadWorkflows: () => {},
    refreshStatus: () => {},
  };
  vm.createContext(context);
  vm.runInContext(setupSrc +
    '\nglobalThis.__setup = {setupState, scanSetup, importWfPath, saveSetup, renderWfImportResults, renderWfList, renderDefaultWf};', context);
  return {context, el, apiCalls, setApi(fn){ apiImpl = fn; }};
}

test('toggling a workflow row refreshes default-workflow pending options and clears stale default', async () => {
  const h = harness();
  const s = h.context.__setup;
  s.setupState.picked = 'virtual-comfy';
  s.setupState.wfs = [{path: 'virtual-comfy/pending.json', name: 'pending', folder: '', nodes: 1, registered: false}];
  s.setupState.selected = new Set();
  s.setupState.defaultPath = '';
  h.setApi(async path => {
    if(path.startsWith('/api/workflows')) return {workflows: [], default: ''};
    throw new Error('unexpected ' + path);
  });
  const row = {
    dataset: {path: 'virtual-comfy/pending.json'},
    classList: {toggle(){}}, querySelector: () => null, onclick: null,
  };
  h.el('wfList').querySelectorAll = sel => sel === '.pick' ? [row] : [];
  const realDefault = s.renderDefaultWf;
  let defaultCalls = 0;
  h.context.renderDefaultWf = async () => { defaultCalls += 1; return realDefault(); };
  s.renderWfList();
  assert.equal(typeof row.onclick, 'function');
  row.onclick();
  assert.equal(defaultCalls, 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(h.el('defaultWf').innerHTML, /待导入/);
  assert.match(h.el('defaultWf').innerHTML, /virtual-comfy\/pending\.json/);
  assert.equal(s.setupState.selected.size, 1);

  s.setupState.defaultPath = 'virtual-comfy/pending.json';
  row.onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.setupState.selected.size, 0);
  assert.equal(s.setupState.defaultPath, '');
});

test('initial scan sets picked dir and renders counts from returned data', async () => {
  const h = harness();
  const s = h.context.__setup;
  h.setApi(async path => {
    if(path === '/api/setup/scan'){
      return {
        comfy_dirs: [{path: 'virtual-comfy', source: '磁盘扫描'}],
        workflows: [{path: 'virtual-comfy/workflows/demo.json', name: 'demo',
          folder: 'user/default/workflows', nodes: 2, registered: false}],
        workflows_truncated: false, workflows_scanned: 1, workflows_limit: 2000,
        loras: {exists: true, count: 3, dirs: []}, lora_loaders: [],
      };
    }
    if(path === '/api/workflows') return {workflows: [], default: ''};
    throw new Error('unexpected ' + path);
  });
  await s.scanSetup('');
  assert.equal(s.setupState.picked, 'virtual-comfy');
  assert.equal(s.setupState.wfs.length, 1);
  assert.match(h.el('setupMsg').textContent, /找到 1 个 ComfyUI、1 个工作流、3 个 LoRA/);
});

test('path import keeps success message after rescan and records the imported workflow', async () => {
  const h = harness();
  const s = h.context.__setup;
  let scanDir = null;
  let resultsRendered = 0;
  let defaultRendered = 0;
  h.context.scanSetup = async dir => {
    scanDir = dir;
    h.el('setupMsg').textContent = '找到 1 个 ComfyUI、32 个工作流、339 个 LoRA';
  };
  h.context.renderWfImportResults = () => { resultsRendered += 1; };
  h.context.renderDefaultWf = async () => { defaultRendered += 1; };
  h.setApi(async path => {
    assert.equal(path, '/api/setup/import');
    return {id: 'demo_id', name: 'Demo', nodes: 3, prompt_slot: null, notes: ['素材缺失']};
  });
  s.setupState.picked = 'virtual-comfy';
  s.setupState.selected = new Set();
  h.el('wfPath').value = 'external/demo.json';
  h.el('wfOverwrite').checked = false;
  h.el('loraLoader').value = '';
  await s.importWfPath();
  const msg = h.el('setupMsg').textContent;
  assert.match(msg, /已导入 Demo/);
  assert.match(msg, /找到 1 个 ComfyUI、32 个工作流、339 个 LoRA/);
  assert.equal(scanDir, 'virtual-comfy');
  assert.equal(resultsRendered, 1);
  assert.equal(defaultRendered, 1);
  assert.equal(s.setupState.defaultId, 'demo_id');
  assert.deepEqual(JSON.parse(JSON.stringify(s.setupState.pathImports)),
    [{id: 'demo_id', name: 'Demo', path: 'external/demo.json'}]);
  assert.equal(s.setupState.wfResults.length, 1);
  assert.equal(s.setupState.wfResults[0].ok, true);
  assert.ok(s.setupState.wfResults[0].lines.includes('无提示词槽位'));
  assert.ok(!s.setupState.selected.has('external/demo.json'));
});

test('save explains zero new imports when workflows were already path-imported', async () => {
  const h = harness();
  const s = h.context.__setup;
  s.setupState.picked = 'virtual-comfy';
  s.setupState.wfs = [];
  s.setupState.selected = new Set();
  s.setupState.pathImports = [{id: 'demo_id', name: 'Demo', path: 'external/demo.json'}];
  h.el('comfyManual').value = '';
  h.el('defaultWf').value = '';
  h.el('loraManual').value = '';
  h.el('loraLoader').value = '';
  h.el('wfOverwrite').checked = false;
  h.setApi(async (path, opts) => {
    if(path === '/api/setup/save'){
      assert.deepEqual(JSON.parse(opts.body).workflows, []);
      return {imported: []};
    }
    throw new Error('unexpected ' + path);
  });
  await s.saveSetup();
  const msg = h.el('setupMsg').textContent;
  assert.match(msg, /已保存。没有需要新导入的工作流/);
  assert.match(msg, /此前已通过路径导入 1 个：demo_id/);
  assert.ok(!/成功导入 0 个/.test(msg));
});

test('save reports skipped registered selection instead of zero-import wording', async () => {
  const h = harness();
  const s = h.context.__setup;
  s.setupState.picked = 'virtual-comfy';
  s.setupState.wfs = [{path: 'virtual-comfy/wf.json', id: 'wf', name: 'wf', registered: true}];
  s.setupState.selected = new Set(['virtual-comfy/wf.json']);
  s.setupState.pathImports = [];
  h.el('comfyManual').value = '';
  h.el('defaultWf').value = '';
  h.el('loraManual').value = '';
  h.el('loraLoader').value = '';
  h.el('wfOverwrite').checked = false;
  h.setApi(async (path, opts) => {
    if(path === '/api/setup/save'){
      assert.deepEqual(JSON.parse(opts.body).workflows, []);
      return {imported: []};
    }
    throw new Error('unexpected ' + path);
  });
  await s.saveSetup();
  const msg = h.el('setupMsg').textContent;
  assert.match(msg, /没有需要新导入的工作流（所选 1 个均已注册，无需重复导入）/);
  assert.ok(!/成功导入 0 个/.test(msg));
});

test('scan associates a saved default workflow id with its framework row', async () => {
  const h = harness(); const s = h.context.__setup;
  const fwPath = 'app/workflows/_builtin/moss.json';
  h.setApi(async path => {
    if(path.startsWith('/api/setup/scan')) return {
      comfy_dirs: [{path: 'virtual-comfy', source: '指定'}],
      workflows: [{path: fwPath, id: 'moss', name: 'MOSS 基础文生图', folder: '框架基础工作流',
        nodes: 10, registered: true, source: 'framework'}],
      workflows_truncated: false, workflows_scanned: 1, workflows_limit: 2000,
      loras: {exists: true, count: 0, dirs: []}, lora_loaders: [],
    };
    if(path.startsWith('/api/workflows')) return {default: 'moss', workflows: [
      {id: 'moss', name: 'MOSS 基础文生图', source: 'builtin', prompt_slot: 'positive'}]};
    if(path.startsWith('/api/net')) return {url: ''};
    return {};
  });
  await s.scanSetup('');
  assert.equal(s.setupState.defaultId, 'moss');
  assert.equal(s.setupState.defaultPath, fwPath);
  assert.match(h.el('wfList').innerHTML, /class="star on"/);
  assert.equal(s.setupState.selected.has(fwPath), false);
  s.setupState.selected = new Set([fwPath]);
  h.el('comfyManual').value = 'virtual-comfy';
  h.el('loraManual').value = ''; h.el('loraLoader').value = '';
  h.el('wfOverwrite').checked = false; h.el('defaultWf').value = 'moss';
  h.setApi(async (path, opts) => {
    if(path === '/api/setup/save') { assert.deepEqual(JSON.parse(opts.body).workflows, []); return {imported: []}; }
    if(path === '/api/config') return {};
    if(path.startsWith('/api/workflows')) return {default: 'moss', workflows: []};
    return {};
  });
  await s.saveSetup();
  assert.match(h.el('setupMsg').textContent, /框架内置 1 个/);
});

test('framework builtin scan rows are labeled and never sent as import candidates', async () => {
  const h = harness();
  const s = h.context.__setup;
  s.setupState.picked = 'virtual-comfy';
  s.setupState.wfs = [
    {path: 'app/workflows/_builtin/moss.json', id: 'moss', name: 'MOSS 基础文生图',
      folder: '框架基础工作流', nodes: 10, registered: true, source: 'framework'},
    {path: 'virtual-comfy/user/default/workflows/group/nested.json', id: 'nested', name: 'nested',
      folder: 'user/default/workflows/group', nodes: 2, registered: false, source: 'comfyui'},
  ];
  s.setupState.selected = new Set([
    'app/workflows/_builtin/moss.json',
    'virtual-comfy/user/default/workflows/group/nested.json',
  ]);
  s.setupState.pathImports = [];
  s.renderWfList();
  assert.match(h.el('wfList').innerHTML, /框架基础工作流.*框架内置.*已注册/);
  h.el('comfyManual').value = 'virtual-comfy';
  h.el('loraManual').value = '';
  h.el('loraLoader').value = '';
  h.el('wfOverwrite').checked = true;
  h.el('defaultWf').value = 'moss';
  let payload = null;
  h.setApi(async (path, opts) => {
    if(path === '/api/setup/save'){
      payload = JSON.parse(opts.body);
      return {imported: [{id: 'nested', path: 'virtual-comfy/user/default/workflows/group/nested.json'}]};
    }
    if(path === '/api/config') return {};
    if(path.startsWith('/api/workflows')) return {workflows: [], default: ''};
    return {};
  });
  await s.saveSetup();
  assert.ok(payload);
  assert.equal(payload.workflows.length, 1);
  assert.equal(payload.workflows[0].path, 'virtual-comfy/user/default/workflows/group/nested.json');
  assert.equal(s.setupState.defaultId, 'moss');
  assert.match(h.el('setupMsg').textContent, /已保存/);
});
