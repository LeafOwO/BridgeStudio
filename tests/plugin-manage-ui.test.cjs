// Offline tests for settings plugin management UI and panel.js refresh API.
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');
const read = name => readFileSync(join(root, 'web/static', name), 'utf8');

class El {
  constructor(id = '', tag = 'div') {
    this.id = id;
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.attrs = {};
    this.dataset = {};
    this.className = '';
    this._text = '';
    this.value = '';
    this.disabled = false;
    this.checked = false;
    this.hidden = false;
    this.open = false;
    this.style = {};
    this.onclick = null;
    this.oninput = null;
    this.onchange = null;
    this.isConnected = true;
    this.listeners = {};
    this.classList = {
      _set: new Set(),
      add: c => this.classList._set.add(c),
      remove: c => this.classList._set.delete(c),
      toggle: (c, on) => { if (on === undefined) { if (this.classList._set.has(c)) this.classList._set.delete(c); else this.classList._set.add(c); } else if (on) this.classList._set.add(c); else this.classList._set.delete(c); },
      contains: c => this.classList._set.has(c),
    };
  }
  get firstChild() { return this.children[0] || null; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this._text = String(v == null ? '' : v); this.children = []; }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  append(...items) { items.forEach(c => this.appendChild(c)); }
  querySelectorAll(sel) {
    if (sel === 'button[data-panel]') return this.children.filter(c => c.dataset && c.dataset.panel);
    return [];
  }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); this.removed = true; }
  replaceChildren(...items) { this.children = []; items.forEach(c => this.appendChild(c)); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] == null ? null : this.attrs[k]; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  dispatchEvent(type, ev = {}) { (this.listeners[type] || []).forEach(fn => fn(Object.assign({preventDefault(){}, stopPropagation(){}}, ev))); }
  showModal() { this.showModalCalls = (this.showModalCalls || 0) + 1; this.open = true; }
  close() { this.open = false; this.dispatchEvent('close'); }
  focus() { this.focused = true; }
  click() { if (typeof this.onclick === 'function') this.onclick({currentTarget: this, target: this, preventDefault(){}, stopPropagation(){}}); if (this.type === 'submit' && this.form && this.form.onsubmit) this.form.onsubmit({preventDefault(){}}); }
}

function pluginItem(overrides = {}) {
  return Object.assign({
    id: 'alpha', name: 'Alpha', version: '1.0.0', summary: 'Alpha 简介',
    description: 'Alpha 完整简介', author: 'qa', homepage: '', group: 'extension',
    api: 2, min_framework_version: '0.21.0', execution: 'inprocess',
    status: 'loaded', enabled: true, loaded: true, fallback: false, close_failed: false,
    error: '', commands: 1, routes: 2, capabilities: 3, hooks: 0, panels: [], worker: null,
  }, overrides);
}

function manageHarness() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new El(id));
    return elements.get(id);
  };
  const state = { catalog: [], localAdmin: true, calls: [], confirmations: [], toasts: [], panelsRefreshed: 0, loadExtrasCalls: 0, opened: [], confirmResult: true };
  const context = {
    console, Promise, JSON, Array, Object, String, Number,
    document: {
      readyState: 'complete',
      getElementById: get,
      createElement: tag => new El('', tag),
      addEventListener() {},
    },
    location: {protocol: 'http:', hostname: '127.0.0.1', origin: 'http://127.0.0.1:8196'},
    toast: msg => state.toasts.push(String(msg)),
    loadExtras: async snapshot => { state.loadExtrasCalls += 1; state.extras = snapshot; },
    confirm: msg => { state.confirmations.push(String(msg)); return state.confirmResult !== false; },
    api: async (path, opts = {}) => {
      state.calls.push({path, opts, body: opts.body ? JSON.parse(opts.body) : null});
      if (state.handler) return state.handler(path, opts);
      return state.response;
    },
  };
  context.window = context;
  context.window.agentBridgePanels = {
    refresh: async snapshot => { state.panelsRefreshed += 1; state.panels = snapshot; return true; },
    ready: () => true,
    list: () => [],
    open: () => true,
  };
  context.window.BridgeSDK = {safeOpen: (url, opts) => { state.opened.push({url, opts}); return {}; }};
  context.window.open = (url, target, features) => { state.opened.push({url, target, features}); return {}; };
  vm.createContext(context);
  vm.runInContext(read('plugin-manage.js'), context);
  return {
    context, get, state,
    mgr: context.window.agentBridgePluginManage,
    setResponse(data) { state.response = data; state.handler = null; },
    setHandler(fn) { state.handler = fn; },
    setCatalog(catalog, localAdmin = true) {
      state.response = {catalog, local_admin: localAdmin};
      state.handler = null;
    },
  };
}

function allButtons(node) {
  let out = [];
  if (node.tagName === 'BUTTON') out.push(node);
  for (const child of node.children) out = out.concat(allButtons(child));
  return out;
}

function rowFor(root, id) {
  return root.children.find(el => el.dataset && el.dataset.pluginId === id);
}

function buttonFor(row, text) {
  return allButtons(row).find(b => b.textContent === text);
}

test('settings plugin management structure and read-only rendering', async () => {
  const html = read('index.html');
  for (const token of ['id="pluginManageCard"', 'id="pluginManageRefresh"', 'id="pluginManageFilter"', 'id="pluginManageBox"', 'id="pluginDetailDialog"', 'src="/static/plugin-manage.js"']) {
    assert.ok(html.includes(token), token);
  }
  assert.ok(html.indexOf('/static/plugin-manage.js') > html.indexOf('/static/settings.js'));
  assert.ok(html.indexOf('/static/plugin-manage.js') < html.indexOf('/static/desk.js'));
  const h = manageHarness();
  h.setCatalog([
    pluginItem({id: 'core', name: 'Core', group: 'core', summary: '核心简介'}),
    pluginItem({id: 'off', name: 'Off', status: 'disabled', enabled: false, loaded: false}),
    pluginItem({id: 'bad', name: 'Bad', status: 'error', enabled: true, loaded: false, error: '加载失败'}),
  ], false);
  await h.mgr.load();
  const box = h.get('pluginManageBox');
  assert.ok(box.textContent.includes('核心底座模块（1）'));
  assert.ok(box.textContent.includes('扩展工作台（2）'));
  assert.ok(h.get('pluginManageHint').textContent.includes('当前会话只读'));
  const off = rowFor(box, 'off');
  assert.ok(buttonFor(off, '启用').disabled);
  assert.ok(buttonFor(off, '卸载').disabled);
  assert.equal(buttonFor(off, '查看').disabled, false);
  const bad = rowFor(box, 'bad');
  assert.ok(bad.textContent.includes('加载失败'));
  assert.ok(!bad.textContent.includes('已加载'));
  assert.ok(buttonFor(bad, '重试'));
});

test('plugin management actions send exact bodies, toast variants and refresh panels', async () => {
  const h = manageHarness();
  const core = pluginItem({id: 'core', name: 'Core', group: 'core'});
  const fallback = pluginItem({id: 'fb', name: 'Fallback', fallback: true, error: '旧版错误'});
  const off = pluginItem({id: 'off', name: 'Off', status: 'disabled', enabled: false, loaded: false});
  h.setCatalog([core, fallback, off], true);
  await h.mgr.load();
  const box = h.get('pluginManageBox');
  // disable core
  h.setResponse({id: 'core', enabled: false, loaded: false});
  buttonFor(rowFor(box, 'core'), '关闭').click();
  await new Promise(r => setTimeout(r, 0));
  assert.match(h.state.confirmations.at(-1), /关闭「Core」/);
  assert.match(h.state.confirmations.at(-1), /立即停止加载/);
  assert.match(h.state.confirmations.at(-1), /核心底座模块/);
  const disableCall = h.state.calls.find(c => c.path === '/api/plugins/disable');
  assert.deepEqual(disableCall.body, {id: 'core'});
  assert.equal(h.state.panelsRefreshed, 1);
  assert.equal(h.state.loadExtrasCalls, 1);
  // uninstall warnings
  await h.mgr.load();
  h.setResponse({id: 'off', removed: true, archive: 'off-1', warnings: ['leftover_staging']});
  const offRow = rowFor(h.get('pluginManageBox'), 'off');
  buttonFor(offRow, '卸载').click();
  await new Promise(r => setTimeout(r, 0));
  const uninstallCall = h.state.calls.filter(c => c.path === '/api/plugins/uninstall').at(-1);
  assert.deepEqual(uninstallCall.body, {id: 'off', confirm: true});
  assert.match(h.state.confirmations.at(-1), /plugins-removed/);
  assert.match(h.state.confirmations.at(-1), /保持关闭/);
  assert.ok(h.state.toasts.some(t => t.includes('临时目录')));
  // fallback retry failure toast
  await h.mgr.load();
  const fbRow = rowFor(h.get('pluginManageBox'), 'fb');
  assert.ok(buttonFor(fbRow, '重试加载'));
  h.setResponse({id: 'fb', enabled: true, loaded: true, fallback: true});
  buttonFor(fbRow, '重试加载').click();
  await new Promise(r => setTimeout(r, 0));
  assert.ok(h.state.toasts.some(t => t.includes('仍在使用旧版本')));
  // enable failed toast
  await h.mgr.load();
  const offRow2 = rowFor(h.get('pluginManageBox'), 'off');
  h.setResponse({id: 'off', enabled: true, loaded: false});
  buttonFor(offRow2, '启用').click();
  await new Promise(r => setTimeout(r, 0));
  assert.ok(h.state.toasts.some(t => t.includes('加载失败')));
});

test('plugin details and both destructive prompts explain the affected operations', async () => {
  const h = manageHarness();
  const studio = {plugin: 'creative_studio', name: '创作台', operation: '出图'};
  const impacts = [studio, {...studio, capability: 'run.submit'}, {...studio, operation: '重试'},
    ...Array.from({length: 10}, (_, i) => ({plugin: 'tool' + i, operation: '批处理'}))];
  const dependencies = [{provider: 'run', capability: 'run.submit', operation: '出图', available: false},
    {provider: 'previz', operation: '构图', available: true}];
  h.setCatalog([pluginItem({id: 'run', impacts}), pluginItem({id: 'creative_studio', dependencies})]);
  await h.mgr.load();
  const box = h.get('pluginManageBox');
  const run = rowFor(box, 'run');
  h.state.confirmResult = false;
  const before = h.state.calls.length;
  for (const action of ['关闭', '卸载']) {
    buttonFor(run, action).click();
    const message = h.state.confirmations.at(-1);
    assert.match(message, /创作台 \(creative_studio\) · 出图、重试/);
    assert.match(message, /另有 1 个插件/);
    assert.doesNotMatch(message, /tool9/);
  }
  assert.equal(h.state.calls.length, before);
  buttonFor(run, '查看').click();
  const body = h.get('pluginDetailBody');
  assert.match(body.textContent, /停用影响.*tool9/);
  h.get('pluginDetailDialog').close();
  buttonFor(rowFor(box, 'creative_studio'), '查看').click();
  assert.match(body.textContent, /缺少依赖出图 · run \/ run.submit/);
  assert.match(body.textContent, /功能依赖构图 · previz/);
});

test('one catalog refresh supplies both panels and status after a mutation', async () => {
  const h = manageHarness();
  h.setCatalog([pluginItem()]);
  assert.equal(await h.mgr.load(), true);
  const fresh = {catalog: [], plugins: [], panels: [], local_admin: true};
  h.setHandler(path => path === '/api/plugins' ? fresh : {id: 'alpha', enabled: false});
  h.state.calls.length = 0;
  buttonFor(rowFor(h.get('pluginManageBox'), 'alpha'), '关闭').click();
  await new Promise(setImmediate);
  assert.deepEqual(h.state.calls.map(x => x.path), ['/api/plugins/disable', '/api/plugins']);
  assert.equal(h.state.panels, fresh);
  assert.equal(h.state.extras, fresh);
  assert.equal(await h.mgr.reloadCatalog(), true);
  assert.equal(h.state.calls.length, 3);
});

test('plugin management detail dialog, focus, filter, errors and busy lock', async () => {
  const h = manageHarness();
  const alpha = pluginItem({id: 'alpha', name: 'Alpha', description: '', summary: '', homepage: 'https://example.com/a'});
  h.setCatalog([alpha], true);
  await h.mgr.load();
  const box = h.get('pluginManageBox');
  const view = buttonFor(rowFor(box, 'alpha'), '查看');
  assert.equal(view.getAttribute('aria-label'), '查看 Alpha');
  view.click();
  const dialog = h.get('pluginDetailDialog');
  assert.equal(dialog.showModalCalls, 1);
  assert.equal(h.get('pluginDetailTitle').textContent, 'Alpha');
  assert.ok(h.get('pluginDetailBody').textContent.includes('（无简介）'));
  assert.ok(h.get('pluginDetailBody').textContent.includes('https://example.com/a') === false);
  dialog.dispatchEvent('cancel', {});
  assert.equal(dialog.open, false);
  assert.equal(view.focused, true);
  view.isConnected = false;
  view.click();
  dialog.close();
  // filter
  const filter = h.get('pluginManageFilter');
  filter.value = 'zzz';
  filter.oninput();
  assert.ok(box.textContent.includes('没有匹配的插件。'));
  filter.value = '';
  filter.oninput();
  // load error retains rows
  h.setHandler(() => Promise.reject(new Error('offline')));
  await h.mgr.load();
  assert.ok(h.get('pluginManageBox').textContent.includes('读取插件信息失败'));
  assert.ok(rowFor(h.get('pluginManageBox'), 'alpha'));
  assert.ok(h.get('pluginManageBox').textContent.includes('列表可能过期'));
  // busy prevents double click and disables buttons during POST
  h.setCatalog([alpha, pluginItem({id: 'b', name: 'B'})], true);
  await h.mgr.load();
  let resolvePost;
  h.setHandler((path) => {
    if (path === '/api/plugins/disable') return new Promise(r => { resolvePost = r; });
    return Promise.resolve({catalog: [alpha], local_admin: true});
  });
  const closeBtn = buttonFor(rowFor(h.get('pluginManageBox'), 'alpha'), '关闭');
  closeBtn.click();
  await new Promise(r => setTimeout(r, 0));
  const postCalls = h.state.calls.filter(c => c.path === '/api/plugins/disable').length;
  assert.equal(postCalls, 1);
  const writeLabels = new Set(['关闭', '启用', '卸载', '重试', '重试关闭', '重试加载']);
  const btns = allButtons(h.get('pluginManageBox'));
  assert.ok(btns.filter(b => writeLabels.has(b.textContent)).every(b => b.disabled));
  assert.ok(btns.filter(b => b.textContent === '查看').every(b => !b.disabled));
  closeBtn.click();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(h.state.calls.filter(c => c.path === '/api/plugins/disable').length, 1);
  assert.equal(h.get('pluginManageRefresh').disabled, true);
  resolvePost({id: 'alpha', enabled: false, loaded: false});
  await new Promise(r => setTimeout(r, 0));
  await new Promise(r => setTimeout(r, 0));
  assert.equal(h.get('pluginManageRefresh').disabled, false);
});

test('plugin management handles close_failed, library links, cancel confirm and dialog fallback', async () => {
  const h = manageHarness();
  const cf = pluginItem({id: 'cf', name: 'CF', close_failed: true, error: '停止插件失败，请重试关闭或重启服务'});
  const dis = pluginItem({id: 'dis', name: 'Dis', status: 'disabled', enabled: false, loaded: false, homepage: 'https://example.com/dis'});
  h.setCatalog([cf, dis], true);
  await h.mgr.load();
  let box = h.get('pluginManageBox');
  const retryClose = buttonFor(rowFor(box, 'cf'), '重试关闭');
  assert.ok(retryClose);
  h.setResponse({id: 'cf', enabled: false, loaded: false});
  retryClose.click();
  await new Promise(r => setTimeout(r, 0));
  assert.ok(h.state.confirmations.at(-1).includes('立即停止加载'));
  assert.equal(h.state.calls.filter(c => c.path === '/api/plugins/disable').length, 1);
  // library link while read-only is still enabled and opens with safeOpen allowExternal
  await h.mgr.load();
  h.state.localAdmin = false;
  h.mgr.render();
  box = h.get('pluginManageBox');
  const disRow = rowFor(box, 'dis');
  const lib = buttonFor(disRow, '插件库');
  assert.equal(lib.disabled, false);
  lib.click();
  assert.deepEqual(JSON.parse(JSON.stringify(h.state.opened.at(-1))), {url: 'https://example.com/dis', opts: {allowExternal: true}});
  // cancel confirmation sends nothing
  h.state.localAdmin = true;
  h.mgr.render();
  box = h.get('pluginManageBox');
  const before = h.state.calls.filter(c => c.path === '/api/plugins/uninstall').length;
  h.state.confirmResult = false;
  buttonFor(rowFor(box, 'dis'), '卸载').click();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(h.state.calls.filter(c => c.path === '/api/plugins/uninstall').length, before);
  // dialog without showModal/close falls back to open attribute and closes via removeAttribute
  const plain = manageHarness();
  plain.setCatalog([pluginItem({id: 'x', name: 'X', homepage: 'https://example.com/x'})], true);
  await plain.mgr.load();
  const dialog = plain.get('pluginDetailDialog');
  dialog.showModal = undefined;
  dialog.close = undefined;
  const view = buttonFor(rowFor(plain.get('pluginManageBox'), 'x'), '查看');
  view.click();
  assert.equal(dialog.attrs.open, '');
  view.click();
  assert.equal(dialog.showModalCalls || 0, 0);
  plain.get('pluginDetailClose').click();
  assert.equal(dialog.attrs.open, undefined);
  assert.equal(view.focused, true);
});

function panelHarness(fetchResponses, opts = {}) {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new El(id));
    return elements.get(id);
  };
  const nav = get('nav');
  const main = get('main');
  const tabGen = new El('tab-gen', 'section');
  tabGen.dataset.tab = 'gen';
  tabGen.classList.add('active');
  const tabBtn = new El('tab-btn', 'button');
  tabBtn.dataset.tab = 'gen';
  tabBtn.classList.add('active');
  const panelHost = get('panelHost');
  const panelFrame = get('panelFrame');
  panelFrame.contentWindow = {location: {replace() {}}};
  const mobile = get('mobilePanels');
  const group = get('panelGroup');
  const settingsCalls = [];
  const responses = fetchResponses.slice();
  let currentFetch = responses.shift();
  const context = {
    console, Promise, JSON, URL, URLSearchParams, Array, Object, String, Number,
    setTimeout: (...args)=>setTimeout(...args).unref(), clearTimeout,
    location: {href: 'http://127.0.0.1:8196/?tab=gen' + (opts.hash || ''), origin: 'http://127.0.0.1:8196', search: '?tab=gen', hash: opts.hash || ''},
    history: {state: null, pushState() {}, replaceState() {}},
    fetch: () => typeof currentFetch === 'function' ? currentFetch() : Promise.resolve(currentFetch),
    watchQueue() {},
    activateStudioTab() {},
    renderPanelSettings: (panels, localAdmin) => settingsCalls.push({panels, localAdmin}),
    document: {
      readyState: 'complete',
      getElementById: get,
      querySelector(sel) {
        if (sel === 'nav') return nav;
        if (sel === 'main') return main;
        if (sel === 'nav button[data-tab].active') return tabBtn;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === 'nav button[data-tab]') return [tabBtn];
        if (sel === 'nav button') return [tabBtn];
        if (sel === 'section') return [tabGen];
        if (sel === 'nav button[data-panel]') return nav.children.filter(c => c.dataset && c.dataset.panel);
        if (sel === '#mobilePanels button') return mobile.children;
        if (sel === '#mobilePanels') return mobile.children;
        return [];
      },
      createElement(tag) { return new El('', tag); },
      createElementNS(ns, tag) { return new El('', tag); },
      createTextNode(text) { const n = new El('', '#text'); n.textContent = text; return n; },
      addEventListener() {},
      body: {classList: {add() {}, remove() {}}},
    },
    Element: El,
  };
  context.window = context;
  context.window.addEventListener = () => {};
  context.window.BridgeTheme = {applyFrame() {}};
  vm.createContext(context);
  vm.runInContext(read('panel.js'), context);
  const setFetch = fn => { currentFetch = fn; };
  return {context, get, nav, main, panelHost, panelFrame, mobile, group, settingsCalls, setFetch};
}

test('panel.js exposes refresh/ready and refresh keeps old list on failure and clears empty panels', async () => {
  const h = panelHarness([
    {ok: true, json: async () => ({ok: true, data: {panels: [{id: 'alpha', title: 'Alpha', url: '/plugin/alpha/'}], local_admin: true}})},
  ]);
  await new Promise(r => setTimeout(r, 0));
  const api = h.context.window.agentBridgePanels;
  assert.equal(typeof api.refresh, 'function');
  assert.equal(typeof api.ready, 'function');
  assert.equal(api.ready(), true);
  assert.equal(api.list().length, 1);
  assert.equal(api.open('missing'), false);
  assert.equal(h.settingsCalls.at(-1).localAdmin, true);
  // failure keeps list
  h.setFetch({ok: false, json: async () => ({})});
  assert.equal(await api.refresh(), false);
  assert.equal(api.list().length, 1);
  // invalid payload keeps list
  h.setFetch({ok: true, json: async () => ({ok: false, error: {message: 'x'}})});
  assert.equal(await api.refresh(), false);
  assert.equal(api.list().length, 1);
  // empty panels succeeds, removes old status entry and hides panelGroup
  const oldEntry = h.get('panelEntryBox');
  const card = h.get('card');
  h.get('pluginBox').appendChild(card);
  card.appendChild(oldEntry);
  h.setFetch({ok: true, json: async () => ({ok: true, data: {panels: [], local_admin: false}})});
  assert.equal(await api.refresh(), true);
  assert.equal(api.list().length, 0);
  assert.equal(h.get('panelEntryBox'), oldEntry);
  assert.equal(oldEntry.removed, true);
  assert.equal(h.get('panelGroup').hidden, true);
  assert.equal(h.settingsCalls.at(-1).localAdmin, false);
});

test('a catalog snapshot keeps panel validation and wins over a delayed fetch', async () => {
  let resolveBoot, fetches = 0;
  const h = panelHarness([() => {
    fetches++;
    return new Promise(done => { resolveBoot = done; });
  }]);
  const api = h.context.agentBridgePanels;
  const item = {id: 'alpha', title: 'Alpha', url: '/plugin/alpha/'};
  const panels = [item, item, {id: 'other', url: '/plugin/alpha/'}];
  assert.equal(await api.refresh({panels, local_admin: false}), true);
  resolveBoot({ok: true, json: async () => ({panels: [], local_admin: true})});
  await new Promise(setImmediate);
  assert.equal(fetches, 1);
  assert.deepEqual(Array.from(api.list(), p => p.id), ['alpha']);
  assert.equal(h.settingsCalls.at(-1).localAdmin, false);
  h.setFetch({ok: true, json: async () => ({panels: [], local_admin: true})});
  assert.equal(await api.refresh({panels: 'broken'}), true);
  assert.equal(h.settingsCalls.at(-1).localAdmin, true);
  assert.equal(api.list().length, 0);
});

test('panel.js rejects bad payloads, parents plugins fallback, prefers empty panels, and handles deep link/current removal', async () => {
  for (const response of [
    Promise.reject(new Error('offline')),
    {ok: true, json: async () => ({ok: false, error: {message: 'x'}})},
    {ok: true, json: async () => []},
    {ok: true, json: async () => ({ok: true, data: {plugins: 'bad'}})},
  ]) {
    const h = panelHarness([response]);
    await new Promise(r => setTimeout(r, 0));
    const api = h.context.window.agentBridgePanels;
    assert.equal(api.ready(), false);
    assert.equal(api.list().length, 0);
  }
  const onlyPlugins = panelHarness([{ok: true, json: async () => ({
    plugins: [{panels: [{id: 'beta', title: 'Beta', url: '/plugin/beta/'}]}], local_admin: false,
  })}]);
  await new Promise(r => setTimeout(r, 0));
  assert.equal(onlyPlugins.context.window.agentBridgePanels.ready(), true);
  assert.deepEqual(Array.from(onlyPlugins.context.window.agentBridgePanels.list().map(p => p.id)), ['beta']);
  const emptyWins = panelHarness([{ok: true, json: async () => ({
    panels: [], plugins: [{panels: [{id: 'beta', title: 'Beta', url: '/plugin/beta/'}]}],
  })}]);
  await new Promise(r => setTimeout(r, 0));
  assert.equal(emptyWins.context.window.agentBridgePanels.list().length, 0);
  const deep = panelHarness([{ok: true, json: async () => ({ok: true, data: {
    panels: [{id: 'alpha', title: 'Alpha', url: '/plugin/alpha/'}], local_admin: true,
  }})}], {hash: '#panel=alpha'});
  await new Promise(r => setTimeout(r, 0));
  const api = deep.context.window.agentBridgePanels;
  assert.equal(api.current(), 'alpha');
  assert.equal(deep.panelHost.hidden, false);
  deep.setFetch({ok: true, json: async () => ({ok: true, data: {panels: [], local_admin: true}})});
  assert.equal(await api.refresh(), true);
  assert.equal(api.current(), '');
  assert.equal(deep.panelHost.hidden, true);
  // status card button has contextual accessible name and old element without remove() is cleaned via parentNode
  const card = deep.get('card');
  const legacy = {parentNode: card}; card.children = [legacy];
  card.removeChild = function (node) { this.children = this.children.filter(x => x !== node); node.removed = true; };
  deep.context.document.getElementById = id => id === 'panelEntryBox' ? legacy : deep.get(id);
  deep.setFetch({ok: true, json: async () => ({ok: true, data: {panels: [{id: 'alpha', title: 'Alpha', url: '/plugin/alpha/'}]}})});
  await api.refresh();
  assert.ok(deep.nav.children.some(c => c.attrs && c.attrs['data-panel'] === 'alpha'));
  assert.equal(legacy.removed, true);
  deep.setFetch({ok: true, json: async () => ({ok: true, data: {panels: []}})});
  await api.refresh();
  assert.equal(legacy.removed, true);
});

test('navigation keeps edited local panels mounted and evicts removed plugins', async () => {
  const panels = ['one','two'].map(id => ({id, title:id, url:'/plugin/' + id + '/'}));
  const h = panelHarness([{ok:true, json:async () => ({panels, local_admin:true})}]);
  await new Promise(setImmediate);
  const api = h.context.agentBridgePanels, first = h.panelFrame;
  h.context.requestAnimationFrame = fn => fn();
  h.context.queueMicrotask = queueMicrotask;
  first.cloneNode = () => {
    const frame = new El('', 'iframe');
    frame.contentWindow = {location:{replace(){}}};
    return frame;
  };
  function loaded(frame, id) {
    const doc = new El();
    doc.URL = h.context.location.origin + '/plugin/' + id + '/';
    doc.documentElement = {getBoundingClientRect(){}, removeAttribute(){}};
    doc.querySelectorAll = () => [{sheet:{}}, {sheet:{}}];
    frame.contentDocument = doc;
    frame.dispatchEvent('load');
    return new Promise(setImmediate);
  }
  api.open('one');
  await loaded(first, 'one');
  first.contentDocument.dispatchEvent('input');
  const draft = first.contentDocument;
  api.openTab('gen');
  api.open('two');
  assert.equal(first.hidden, true);
  const second = h.panelHost.children.at(-1);
  await loaded(second, 'two');
  api.open('one');
  assert.equal(first.hidden, false);
  assert.equal(first.contentDocument, draft);
  assert.equal(second.removed, true);
  api.open('two');
  await api.refresh({panels:panels.slice(1), local_admin:true});
  assert.equal(first.removed, true);
  const active = h.panelHost.children.at(-1);
  await api.refresh({panels, local_admin:false});
  assert.equal(active.dataset.panelUrl, undefined);
  assert.equal(api.current(), '');
});

test('panel only reveals a current, styled document and recovers after stylesheet failure', async () => {
  const panels=['one','two'].map(id=>({id,title:id,url:'/plugin/'+id+'/'}));
  const h=panelHarness([{ok:true,json:async()=>({panels})}]);
  await new Promise(setImmediate);
  const api=h.context.agentBridgePanels, frame=h.panelFrame, host=h.panelHost;
  const paint=[];
  h.context.requestAnimationFrame=fn=>paint.push(fn);
  function load(id) {
    const links=[new El('brand'),new El('panel')];
    frame.contentDocument={
      URL:h.context.location.origin+'/plugin/'+id+'/',
      querySelectorAll:()=>links,documentElement:{getBoundingClientRect(){},removeAttribute(){}}
    };
    frame.dispatchEvent('load');
    return links;
  }
  const busy=()=>host.getAttribute('aria-busy');
  api.open('one');
  const old=load('one');
  old[0].dispatchEvent('load');
  await new Promise(setImmediate);
  assert.equal(busy(),'true'); assert.equal(paint.length,0);
  api.open('two');
  const fresh=load('two');
  old[1].dispatchEvent('load');
  await new Promise(setImmediate);
  assert.equal(paint.length,0);
  fresh[0].dispatchEvent('load');fresh[1].dispatchEvent('load');
  await new Promise(setImmediate);
  paint.shift()();assert.equal(busy(),'true');
  paint.shift()();assert.equal(busy(),'false');
  api.openTab('gen');api.open('two');
  assert.equal(busy(),'false');
  api.open('one');
  load('one')[0].dispatchEvent('error');
  await new Promise(setImmediate);
  assert.equal(host.classList.contains('panel-failed'),true);
  h.get('panelRetry').click();
  assert.equal(busy(),'true');
  assert.equal(host.classList.contains('panel-failed'),false);
});
