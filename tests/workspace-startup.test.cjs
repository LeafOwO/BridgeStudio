'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const read = name => readFileSync(join(__dirname, '..', 'web', 'static', name), 'utf8');
const flush = () => new Promise(setImmediate);

function host(loadWorkflows = async () => {}) {
  const nodes = new Map(), calls = [], watches = [], timers = new Set();
  const stub = () => {};
  function $(selector) {
    if (selector === '#wfChips .chip') return null;
    if (!nodes.has(selector)) {
      const classes = new Set();
      nodes.set(selector, {
        textContent:'', dataset:{}, options:[{}], children:[], hidden:false,
        classList:{toggle(key, on) { if (on) classes.add(key); else classes.delete(key); }, contains:key=>classes.has(key)},
        setAttribute(key, value) { this[key] = value; },
        append(item) { item.parentNode = this; },
        before(item) { item.parentNode = this.parentNode; },
        addEventListener:stub, after:stub, focus:stub,
        click() { return this.onclick(); }
      });
    }
    return nodes.get(selector);
  }
  const main = $('main'), queue = $('#tab-queue');
  queue.parentNode = main;
  queue.nextElementSibling = $('#tab-gal');
  queue.nextElementSibling.parentNode = main;
  $('#taskDrawer').hidden = $('#workspaceRetry').hidden = true;
  const handlers = {};
  const ctx = vm.createContext({
    $, state:{detail:{id:'a'}, defaultLoraWorkflows:new Map()},
    document:{documentElement:{dataset:{}}, getElementById:id=>$('#'+id),
      querySelector:()=>null, addEventListener:(key, fn)=>{handlers[key]=fn;}},
    location:{hostname:'offline.invalid'}, MutationObserver:class { observe() {} disconnect() {} },
    addEventListener:stub, matchMedia:()=>({matches:true,addEventListener:stub}),
    setTimeout(fn) { timers.add(fn); return fn; }, clearTimeout:fn=>timers.delete(fn),
    BridgeHelp:{button:()=>({})}, loadWorkflows, checkSetup:stub, openSetup:stub, refreshStatus:stub,
    toast:stub, loadPresets:stub, generate:stub, searchLora:stub, searchLoraToAdd:stub,
    agentBridgePanels:{ready:()=>true, localAdmin:()=>true, current:()=>''},
    MimiDraft:{ready:async()=>{calls.push('draft');}}, MimiJobs:{restore:async()=>{calls.push('jobs');}},
    watchQueue:on=>watches.push(on)
  });
  ctx.window = ctx;
  vm.runInContext(read('app.js'), ctx);
  vm.runInContext(read('shell.js'), ctx);
  const activate = vm.runInContext('workspaceShell.activate', ctx);
  const route = key => activate(key, key, ctx.agentBridgePanels.localAdmin());
  return {ctx, $, route, calls, watches, handlers, timers};
}

test('host loads job and draft owners before startup and accepts twenty copies', () => {
  const html = read('index.html');
  const scripts = [...html.matchAll(/<script src="[/]static[/]([^"/]+)" defer>/g)].map(m=>m[1]);
  const required = ['jobs.js','desk.js','app.js','composer.js','shell.js','workspaces.js','panel.js'];
  assert.deepEqual(scripts.filter(script=>required.includes(script)), required);
  assert.match(html, /id="copies"[^>]+min="1" max="20"/);
  assert.match(read('app.js'), /1 到 20 个独立任务/);
  assert.match(read('app.js'), /逐项提交 1 到 16 个任务/);
  for (const id of ['openQueue','tab-queue','queueNotice','panelHost','panelFrame','genbar']) {
    assert.equal(html.split('id="'+id+'"').length, 2, id);
  }
});

test('the first local snapshot and workflow completion precede draft and batch restore exactly once', async () => {
  const workflows = Promise.withResolvers(), draft = Promise.withResolvers();
  const {ctx, calls, route} = host(()=>workflows.promise);
  ctx.MimiDraft.ready = () => { calls.push('draft'); return draft.promise; };
  ctx.agentBridgePanels.ready = () => false;
  route('gen');
  await flush();
  assert.deepEqual(calls, []);
  ctx.agentBridgePanels.ready = () => true;
  route('gen');
  await flush();
  assert.deepEqual(calls, []);
  workflows.resolve();
  await flush();
  route('gal');
  assert.deepEqual(calls, ['draft']);
  draft.resolve();
  await flush();
  route('queue');
  await flush();
  assert.deepEqual(calls, ['draft','jobs']);
});

test('an unconfirmed or remote identity cannot restore or resume a stale session', async () => {
  const {ctx, calls, route, timers, $} = host();
  const identities=[];
  ctx.MimiJobs.syncPanel=()=>identities.push(ctx.agentBridgePanels.localAdmin());
  const late = Promise.withResolvers();
  ctx.agentBridgePanels.ready = () => false;
  ctx.agentBridgePanels.refresh = async () => false;
  route('gen');
  for (const timeout of timers) timeout();
  await $('#workspaceRetry').click();
  assert.match($('#workspaceNotice').textContent, /权限/);
  ctx.agentBridgePanels.ready = () => true;
  ctx.agentBridgePanels.localAdmin = () => false;
  route('gen');
  await flush();
  assert.deepEqual(identities,[false]);
  assert.deepEqual(calls, []);
  ctx.agentBridgePanels.localAdmin = () => true;
  ctx.MimiDraft.ready = () => {calls.push('draft'); return late.promise;};
  route('gen');
  await flush();
  ctx.agentBridgePanels.localAdmin = () => false;
  route('gen');
  late.resolve();
  await flush();
  assert.deepEqual(calls, ['draft']);
  assert.equal($('#workspaceRetry').hidden, true);
  ctx.agentBridgePanels.localAdmin = () => true;
  route('gen');
  await flush();
  assert.deepEqual(calls, ['draft','draft','jobs']);
  assert.deepEqual(identities,[false,true,false,true]);
});

test('failed workflow discovery is retryable and an empty installation can restore tasks', async () => {
  let attempts = 0;
  const {ctx, calls, route, $} = host(async () => {
    if (++attempts === 1) throw Error('offline');
    ctx.state.defaultLoraWorkflows = new Map();
  });
  ctx.state = {detail:null};
  route('gen');
  await flush();
  assert.deepEqual(calls, []);
  assert.match($('#workspaceNotice').textContent, /加载工作流失败/);
  await $('#workspaceRetry').click();
  assert.deepEqual(calls, ['draft','jobs']);
  assert.equal(attempts, 2);
});

test('explicit retries resume the failed step without overlapping or reapplying the draft', async () => {
  const {ctx, calls, route, $} = host();
  const retry = $('#workspaceRetry');
  ctx.MimiDraft.ready = async () => {calls.push('refused'); throw Error('denied');};
  ctx.MimiJobs.restore = async () => {calls.push('interrupted'); throw Error('offline');};
  route('gen');
  await flush();
  route('gal');
  assert.deepEqual(calls, ['refused']);
  assert.match($('#workspaceNotice').textContent, /恢复草稿失败.*denied/);
  ctx.MimiDraft.ready = async () => {calls.push('draft');};
  const resume = retry.onclick;
  await Promise.all([resume(), resume()]);
  assert.match($('#workspaceNotice').textContent, /恢复任务失败.*offline/);
  ctx.MimiJobs.restore = async () => {calls.push('jobs');};
  await retry.click();
  assert.deepEqual(calls, ['refused','draft','interrupted','jobs']);
  assert.equal(retry.hidden, true);
  assert.equal($('#workspaceNotice').textContent, '');
});

test('a partially loaded host cannot restore tasks before the draft owner is available', async () => {
  const {ctx, calls, route, $} = host();
  const draft = ctx.MimiDraft;
  delete ctx.MimiDraft;
  route('gen');
  await flush();
  assert.match($('#workspaceNotice').textContent, /草稿服务尚未就绪/);
  assert.deepEqual(calls, []);
  ctx.MimiDraft = draft;
  await $('#workspaceRetry').click();
  assert.deepEqual(calls, ['draft','jobs']);
});

test('drawer preserves the queue node and polling follows visible routes and dismissal', () => {
  const {ctx, $, route, handlers, watches} = host();
  const queue = $('#tab-queue'), drawer = $('#taskDrawer'), toggle = $('#openQueue');
  route('gen');
  toggle.click();
  assert.equal(queue.parentNode, drawer);
  assert.equal(queue.classList.contains('active'), true);
  assert.equal(toggle['aria-expanded'], 'true');
  route('gen');
  handlers.keydown({key:'Escape'});
  assert.equal(queue.parentNode, $('main'));
  assert.equal(queue.classList.contains('active'), false);
  assert.equal(toggle['aria-expanded'], 'false');
  toggle.click();
  route('queue');
  ctx.activateStudioTab('queue');
  assert.equal(queue.parentNode, $('main'));
  assert.equal(queue.classList.contains('active'), true);
  assert.equal(toggle.hidden, true);
  route('gen');
  ctx.activateStudioTab('gen');
  assert.equal(toggle.hidden, false);
  toggle.click();
  ctx.agentBridgePanels.current = () => 'intake';
  route('intake');
  assert.equal(drawer.hidden, true);
  assert.deepEqual(watches, [true,false,true,true,false,true,false]);
});
