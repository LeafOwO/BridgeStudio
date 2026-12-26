// Offline regressions for settings default workflow, LoRA stack weights and prompt preset state.
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');
const read = name => readFileSync(join(root, 'web/static', name), 'utf8');
const esc = value => String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]));

function makeElement(id){
  const el = {
    id, value: '', checked: false, disabled: false, textContent: '', innerHTML: '',
    hidden: false, options: [], files: [], dataset: {}, style: {}, children: [],
    classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
    addEventListener(){}, append(...items){ items.forEach(x => this.appendChild(x)); },
    appendChild(x){ this.children.push(x); return x; },
    replaceChildren(...items){ this.children = []; items.forEach(x => this.appendChild(x)); },
    querySelectorAll(){ return []; }, querySelector(){ return null; },
    closest(){ return null; }, focus(){ this.focused = true; }, click(){ if(this.onclick) this.onclick({}); },
    setAttribute(){}, removeAttribute(){},
  };
  Object.defineProperty(el, 'childElementCount', {get(){ return this.children.length; }});
  return el;
}

function settingsHarness(){
  const elements = new Map();
  const calls = [];
  const posts = [];
  const get = id => {
    if(!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  };
  let status = {};
  let workflows = {workflows: []};
  let fields = {};
  let pluginPayload = {plugins: [], errors: []};
  const toasts = [];
  const context = {
    console, URL, Set, Map, Promise,
    setTimeout: () => 0, clearTimeout: () => {},
    location: {protocol: 'http:', hostname: '127.0.0.1'},
    document: {querySelector: () => null, createElement: tag => makeElement(tag)},
    window: {},
    $: sel => sel.startsWith('#') ? get(sel.slice(1)) : null,
    esc,
    toast: msg => toasts.push(String(msg)),
    SRC_LABEL: {builtin: '内置', user: '我的', custom: '自定义'},
    state: {},
    api: async (path, opts = {}) => {
      calls.push([path, opts]);
      if(path.startsWith('/api/setup/status')) return status;
      if(path === '/api/plugins') return pluginPayload;
      if(path.startsWith('/api/net')) return {url: 'http://127.0.0.1:8196/'};
      if(path.startsWith('/api/workflows')) return workflows;
      if(path.startsWith('/api/workflow/fields')){
        if(opts.method === 'POST'){ posts.push({path, body: JSON.parse(opts.body)}); return {}; }
        const id = decodeURIComponent((path.split('id=')[1] || ''));
        return fields[id] || {fields: [], prompt_slot: null};
      }
      if(path.startsWith('/api/logs')) return {items: []};
      return {};
    },
    loadWorkflows: async () => {},
    saveSetup: () => {},
    scanSetup: async () => {},
    renderWfList: () => {},
    renderDefaultWf: async () => {},
    visibleWfs: () => [],
    importWfPath: async () => {},
    openSetup: async () => {},
  };
  context.window = context;
  context.window.BridgeSDK = {safeOpen: () => null};
  vm.createContext(context);
  vm.runInContext(read('settings.js') + '\nglobalThis.__settings = {loadConfig, loadExtras, feLoad, feSave, feWfChanged, renderPanelSettings};', context);
  return {
    context, get, calls, posts, toasts,
    setStatus(value){ status = value; },
    setWorkflows(value){ workflows = value; },
    setFields(value){ fields = value; },
    setPlugins(value){ pluginPayload = value; },
  };
}

test('field editor refuses saving unloaded or switched workflow', async () => {
  const h = settingsHarness();
  h.setFields({
    A: {fields: [
      {key: 'positive', label: '正向', node: '1', input: 'text', type: 'textarea'},
      {key: 'negative', label: '反向', node: '2', input: 'text', type: 'textarea'},
    ], prompt_slot: 'positive'},
    B: {fields: [{key: 'test_prefix', label: '前缀', node: '3', input: 'prefix', type: 'text'}], prompt_slot: null},
  });
  h.get('feWf').value = 'A';
  await h.context.__settings.feLoad();
  assert.equal(h.get('feSave').disabled, false);
  assert.match(h.get('feMsg').textContent, /2 个字段/);

  h.get('feWf').value = 'B';
  await h.context.__settings.feSave();
  assert.equal(h.posts.length, 0);
  assert.match(h.get('feMsg').textContent, /尚未载入/);

  h.get('feWf').onchange();
  assert.equal(h.get('feSave').disabled, true);
  assert.equal(h.get('feRows').innerHTML, '');
  assert.match(h.get('feMsg').textContent, /工作流已切换/);

  const fresh = settingsHarness();
  fresh.get('feWf').value = 'A';
  await fresh.context.__settings.feSave();
  assert.equal(fresh.posts.length, 0);
  assert.match(fresh.get('feMsg').textContent, /尚未载入/);

  const ok = settingsHarness();
  ok.setFields({A: {fields: [{key: 'positive', node: '1', input: 'text', type: 'textarea'}], prompt_slot: 'positive'}});
  ok.get('feWf').value = 'A';
  await ok.context.__settings.feLoad();
  await ok.context.__settings.feSave();
  assert.equal(ok.posts.length, 1);
  assert.equal(ok.posts[0].body.workflow, 'A');
  assert.equal(ok.posts[0].body.prompt_slot, 'positive');
});

test('cold start always runs setup check and clears setup query after opening', () => {
  const app = readFileSync(join(root, 'web/static/app.js'), 'utf8');
  assert.match(app, /loadWorkflows\(\)\.catch\(e=>toast\(e\.message\)\)\.finally\(\(\) => \{\s*checkSetup\(\);\s*\}\);/);
  const setup = readFileSync(join(root, 'web/static/setup.js'), 'utf8');
  assert.match(setup, /searchParams\.delete\('setup'\)/);
});

test('settings default workflow dropdown lists all registered workflows and keeps current value', async () => {
  const h = settingsHarness();
  h.setStatus({comfy_dir: '', comfy_up: true, workflows: 2, default_workflow: 'no_slot'});
  h.setWorkflows({default: 'no_slot', workflows: [
    {id: 'no_slot', name: 'No Slot', source: 'user', prompt_slot: null},
    {id: 'has_slot', name: 'Has Slot', source: 'builtin', prompt_slot: 'positive'},
  ]});
  await h.context.__settings.loadConfig();
  let html = h.get('defWfSel').innerHTML;
  assert.match(html, /<option value="no_slot" selected>No Slot · 我的 · 无提示词槽位<\/option>/);
  assert.match(html, /<option value="has_slot"[^>]*>Has Slot · 内置<\/option>/);
  assert.match(html, /value=""/);

  h.setStatus({comfy_dir: '', comfy_up: false, workflows: 1, default_workflow: 'ghost'});
  h.setWorkflows({default: 'ghost', workflows: [
    {id: 'only', name: 'Only', source: 'user', prompt_slot: null},
  ]});
  await h.context.__settings.loadConfig();
  html = h.get('defWfSel').innerHTML;
  assert.match(html, /<option value="ghost" selected>ghost · 当前配置（未列出）<\/option>/);
  assert.match(html, /<option value="only"[^>]*>Only · 我的 · 无提示词槽位<\/option>/);
});

function presetsHarness(){
  const elements = new Map();
  const calls = [];
  const toasts = [];
  const get = id => {
    if(!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  };
  const state = {wf: null, detail: null, loraWf: null, loraStack: null, loraDirty: false, stack: []};
  const fields = new Map();
  let apiHandler = async () => ({});
  const context = {
    console, URL, Set, Map, Promise, Array, Number, String, JSON,
    setTimeout: () => 0, clearTimeout: () => {},
    location: {protocol: 'http:', hostname: '127.0.0.1'},
    document: {querySelectorAll: () => [], createElement: tag => makeElement(tag)},
    window: {},
    $: sel => sel.startsWith('#') ? get(sel.slice(1)) : null,
    esc,
    state,
    toast: message => toasts.push(message),
    api: async (path, opts = {}) => {
      calls.push([path, opts]);
      return apiHandler(path, opts);
    },
    fieldFor: key => {
      if(!fields.has(key)) fields.set(key, makeElement('field:' + key));
      return fields.get(key);
    },
    setField: (el, value) => { el.value = value == null ? '' : String(value); },
    collectParams: () => ({}),
    refreshWfDetail: async () => {},
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(read('presets-lora.js') +
    '\nglobalThis.__p = {state, loadStack, renderStack, stackPayload, setStackWeight, saveStack, loadPresets, applyPreset, savePreset};',
    context);
  return {
    context, state, calls, toasts, get, fields,
    p: context.__p,
    setApi(fn){ apiHandler = fn; },
  };
}

test('LoRA page loads clipStrength, renders both weights and saves them back', async () => {
  const h = presetsHarness();
  h.p.state.loraWf = 'demo';
  h.setApi(async path => {
    if(path.startsWith('/api/lora?wf=demo')){
      return {items: [{name: 'BNN3d_c1-st3000', strength: 0.8, clipStrength: 0.3, active: true}]};
    }
    if(path.startsWith('/api/presets?type=lora&wf=demo')){
      return {items: [{name: 'P1', workflow: 'demo'}]};
    }
    throw new Error('unexpected ' + path);
  });
  await h.p.loadStack('demo');
  assert.deepEqual(JSON.parse(JSON.stringify(h.p.state.stack)),
    [{name: 'BNN3d_c1-st3000', strength: 0.8, clipStrength: 0.3, active: true}]);
  const html = h.get('stack').innerHTML;
  assert.match(html, /data-role="strength"[^>]*value="0.8"|value="0.8"[^>]*data-role="strength"/);
  assert.match(html, /data-role="clipStrength"/);
  assert.match(html, /value="0.3"/);

  h.setApi(async (path, opts) => {
    if(path === '/api/lora' && opts.method === 'POST') return {count: 1};
    throw new Error('unexpected ' + path);
  });
  h.p.state.stack[0].active = false;
  await h.p.saveStack();
  const post = h.calls.filter(([path]) => path === '/api/lora').pop();
  assert.deepEqual(JSON.parse(post[1].body), {
    workflow: 'demo', action: 'stack',
    items: [{name: 'BNN3d_c1-st3000', strength: 0.8, clipStrength: 0.3, active: false}],
  });
});

test('LoRA page rejects empty, non-finite and invalid weights without posting', async () => {
  const h = presetsHarness();
  h.p.state.loraWf = 'demo';
  h.p.state.stack = [{name: 'x', strength: 0.8, clipStrength: 0.3, active: true}];
  assert.equal(h.p.setStackWeight(0, 'strength', '1e999'), false);
  assert.equal(h.p.setStackWeight(0, 'clipStrength', ''), false);
  assert.equal(h.p.setStackWeight(0, 'strength', 'NaN'), false);
  assert.equal(h.p.setStackWeight(0, 'strength', 0.5), true);
  assert.equal(h.p.setStackWeight(0, 'clipStrength', '0'), true);
  assert.equal(h.p.state.stack[0].strength, 0.5);
  assert.equal(h.p.state.stack[0].clipStrength, 0);

  let posts = 0;
  h.setApi(async (path, opts) => {
    if(path === '/api/lora' && opts.method === 'POST'){ posts += 1; return {count: 1}; }
    throw new Error('unexpected ' + path);
  });
  h.p.state.stack[0].strength = Infinity;
  await h.p.saveStack();
  assert.equal(posts, 0);
  assert.match(h.toasts.join(' '), /有限数值/);
  assert.equal(h.get('savedState').textContent, '未保存');
});

test('prompt preset retains additional inputs but leaves temporary model branches in this draft', async () => {
  const h = presetsHarness();
  h.state.wf = 'demo';
  h.state.detail = {prompt_slot:'positive'};
  h.context.prompt = () => 'Segments';
  h.context.collectParams = () => ({positive:'sky', positive_2:'clouds', negative_2:'',
    studio_loras_dual_1:[{name:'sample'}], seed:'123'});
  h.get('positive').value = 'sky';
  h.setApi(async () => ({items:[]}));
  await h.p.savePreset('prompt');
  const body = JSON.parse(h.calls[0][1].body);
  assert.equal(body.positive, 'sky');
  assert.deepEqual(body.params, {positive_2:'clouds', negative_2:'', seed:'123'});
  assert.match(h.toasts[0], /临时 LoRA/);
});

test('prompt presets load per workflow, block without selection and refresh state.detail after apply', async () => {
  const h = presetsHarness();
  h.p.state.wf = 'demo';
  h.setApi(async (path, opts) => {
    if(path === '/api/presets?type=prompt&wf=demo') return {items: [{name: 'P1', workflow: 'demo'}]};
    if(path === '/api/presets' && opts.method === 'POST') return {
      kind: 'prompt', name: 'P1', workflow: 'demo',
      preset: {workflow: 'demo', positive: 'VALUE_A', negative: '', params: {test_prefix: 'VALUE_A'}},
    };
    if(path === '/api/workflows?id=demo') return {
      id: 'demo', prompt_slot: 'positive', defaults: {test_prefix: 'VALUE_A'},
      fields: [{key: 'test_prefix', default: 'VALUE_A'}],
    };
    throw new Error('unexpected ' + path);
  });
  await h.p.loadPresets('prompt', 'demo');
  assert.equal(h.calls[0][0], '/api/presets?type=prompt&wf=demo');
  assert.equal(h.get('promptPresetApply').disabled, false);

  await h.p.loadPresets('prompt', null);
  assert.equal(h.calls[1][0], '/api/presets?type=prompt');
  assert.equal(h.get('promptPresetApply').disabled, true);

  h.get('promptPresetSel').value = 'P1';
  h.p.state.detail = {id: 'demo', defaults: {test_prefix: 'old'}};
  await h.p.applyPreset('prompt');
  assert.equal(h.get('positive').value, 'VALUE_A');
  assert.equal(h.fields.get('test_prefix').value, 'VALUE_A');
  assert.equal(h.p.state.detail.defaults.test_prefix, 'VALUE_A');
  const workflowGet = h.calls.find(([path]) => path === '/api/workflows?id=demo');
  assert.ok(workflowGet);

  h.p.state.wf = null;
  const before = h.calls.length;
  await h.p.applyPreset('prompt');
  assert.equal(h.calls.length, before);
  assert.match(h.toasts.join(' '), /先选工作流/);
});

test('selecting a workflow reloads prompt presets for that workflow', async () => {
  const elements = new Map();
  const get = id => {
    if(!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  };
  const presetCalls = [];
  const state = {wf: null, detail: null, loading: false};
  const context = {
    console, Set, Map, Promise, JSON,
    document: {querySelectorAll: () => []},
    $: sel => sel.startsWith('#') ? get(sel.slice(1)) : null,
    esc,
    state,
    toast: () => {},
    updateSubmit: () => {},
    keepDraft: () => {},
    renderParams: () => {},
    renderLoraMini: () => {},
    restoreDraft: () => {},
    loadPresets: (kind, wf) => { presetCalls.push([kind, wf]); },
    api: async path => ({
      id: 'demo', name: 'Demo', description: '', prompt_slot: 'positive', fields: [], defaults: {},
    }),
  };
  vm.createContext(context);
  vm.runInContext(read('workflow.js'), context);
  await context.selectWf('demo');
  assert.deepEqual(presetCalls, [['prompt', 'demo']]);
});

test('settings loadExtras groups by manifest group and renderPanelSettings tolerates missing DOM', async () => {
  const h = settingsHarness();
  h.setPlugins({
    plugins: [
      {id: 'studio', name: 'Studio', version: '1.0.0', commands: 1, group: 'core'},
      {id: 'viewer', name: 'Viewer', version: '1.5.0', commands: 0, group: 'extension'},
      {id: 'future', name: 'Future', version: '0.1.0', commands: 0, group: 'extension'},
    ],
    errors: [], can_reset_workers: false,
  });
  await h.context.__settings.loadExtras();
  const box = h.get('pluginBox');
  const flatten = el => (el.textContent || '') + (el.children || []).map(flatten).join(' ');
  const text = flatten(box);
  assert.match(text, /核心底座模块（1）/);
  assert.match(text, /扩展工作台（2）/);
  assert.match(text, /Future/);
  // missing elements must not throw
  const oldDollar = h.context.$;
  h.context.$ = () => null;
  h.context.__settings.renderPanelSettings(null, false);
  h.context.$ = oldDollar;
  h.context.__settings.renderPanelSettings(undefined, false);
});

test('settings feOpenToolflow and desk openPanelById share four-state entry checks', async () => {
  const h = settingsHarness();
  const opened = [];
  h.context.window.BridgeSDK = {safeOpen: url => { opened.push(url); return {}; }};
  const btn = h.get('feOpenToolflow');
  // no panels API -> fallback safeOpen
  h.context.window.agentBridgePanels = undefined;
  btn.onclick();
  assert.deepEqual(opened, ['/plugin/toolflow/']);
  // SDK exists but not ready
  h.toasts.length = 0;
  h.context.window.agentBridgePanels = {list: () => [], open: () => true, ready: () => false};
  btn.onclick();
  assert.match(h.toasts.at(-1), /尚未加载完成/);
  // ready and missing toolflow
  h.toasts.length = 0;
  h.context.window.agentBridgePanels = {list: () => [{id: 'viewer'}], open: () => true, ready: () => true};
  btn.onclick();
  assert.match(h.toasts.at(-1), /该插件未加载/);
  // ready and open false
  h.toasts.length = 0;
  h.context.window.agentBridgePanels = {list: () => [{id: 'toolflow'}], open: () => false, ready: () => true};
  btn.onclick();
  assert.match(h.toasts.at(-1), /该插件未加载/);
  // ready open true no toast
  h.toasts.length = 0;
  h.context.window.agentBridgePanels = {list: () => [{id: 'toolflow'}], open: () => true, ready: () => true};
  btn.onclick();
  assert.equal(h.toasts.length, 0);

  // desk openPanelById variants
  const desk = {elements: new Map(), toasts: []};
  const getEl = id => { if (!desk.elements.has(id)) desk.elements.set(id, makeElement(id)); return desk.elements.get(id); };
  const context = {
    console, URL, Set, Map, Promise, JSON, structuredClone,
    location: {origin: 'http://127.0.0.1:8196'},
    document: {querySelector: () => null, addEventListener(){}, createElement: tag => makeElement(tag)},
    window: {},
    addEventListener(){},
    $: sel => sel.startsWith('#') ? getEl(sel.slice(1)) : null,
    state: {},
    toast: msg => desk.toasts.push(String(msg)),
    api: async () => ({}),
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(read('desk.js') + '\nglobalThis.__desk = {openPanelById};', context);
  const open = context.__desk.openPanelById;
  open('toolflow');
  assert.match(desk.toasts.at(-1), /面板服务尚未就绪/);
  context.window.agentBridgePanels = {list: () => [], open: () => true, ready: () => false};
  open('toolflow');
  assert.match(desk.toasts.at(-1), /尚未加载完成/);
  context.window.agentBridgePanels = {list: () => [{id: 'viewer'}], open: () => true, ready: () => true};
  open('toolflow');
  assert.match(desk.toasts.at(-1), /该插件未加载/);
  desk.toasts.length = 0;
  let openedId = '';
  context.window.agentBridgePanels = {list: () => [{id: 'toolflow'}], open: id => { openedId = id; return true; }, ready: () => true};
  open('toolflow');
  assert.equal(openedId, 'toolflow');
  assert.equal(desk.toasts.length, 0);
});
