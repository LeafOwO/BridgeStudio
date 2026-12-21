'use strict';
// Offline contract tests for the shared classic-script frontend SDK.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const source = readFileSync(join(__dirname, '..', 'web', 'static', 'bridge-sdk.js'), 'utf8');
const origin = 'https://studio.invalid';

function load(fetchImpl) {
  const listeners = {};
  const events = [];
  class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } }
  const win = {
    location: { origin },
    CustomEvent,
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter(f => f !== fn); },
    dispatchEvent(event) { events.push(event); return true; },
    open(url, name, features) { this.opened = { url, name, features }; return { opener: {} }; }
  };
  const context = {
    window: win, URL, URLSearchParams, AbortController, setTimeout, clearTimeout, CustomEvent,
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({ ok: true, data: {} }) }))
  };
  vm.runInNewContext(source, context, { filename: 'bridge-sdk.js' });
  return { sdk: win.BridgeSDK, win, listeners, events, context };
}

test('esc and safeUrl keep same-origin relative URLs and reject active or cross-origin URLs', () => {
  const { sdk } = load();
  assert.equal(sdk.esc('<a href="x">&\''), '&lt;a href=&quot;x&quot;&gt;&amp;&#39;');
  assert.equal(sdk.safeUrl('/api/x?a=1#h'), '/api/x?a=1#h');
  assert.equal(sdk.safeUrl(origin + '/plugin/viewer/'), '/plugin/viewer/');
  assert.equal(sdk.safeUrl('javascript:alert(1)'), '');
  assert.equal(sdk.safeUrl('https://evil.invalid/x'), '');
  assert.equal(sdk.safeUrl('//evil.invalid/x'), '');
  assert.equal(sdk.safeUrl('data:text/html;base64,QQ=='), '');
  assert.equal(sdk.safeUrl('data:image/png;base64,QQ=='), 'data:image/png;base64,QQ==');
  assert.equal(sdk.safeUrl('data:image/png;base64,QQ==', { allowData: false }), '');
  assert.equal(sdk.safeUrl('blob:https://studio.invalid/id'), 'blob:https://studio.invalid/id');
  assert.equal(sdk.safeUrl('https://example.org/search?q=1'), '');
  assert.equal(sdk.safeUrl('https://example.org/search?q=1', { allowExternal: true }), 'https://example.org/search?q=1');
  assert.equal(sdk.safeUrl('https://' + 'u:p@example.org/', { allowExternal: true }), '');
  assert.equal(sdk.safeUrl('javascript:alert(1)', { allowExternal: true }), '');
});

test('safeOpen always uses noopener,noreferrer and refuses unsafe schemes', () => {
  const { sdk, win } = load();
  const opened = sdk.safeOpen('/plugin/viewer/');
  assert.ok(opened);
  assert.deepEqual(win.opened, { url: '/plugin/viewer/', name: '_blank', features: 'noopener,noreferrer' });
  assert.equal(opened.opener, null);
  win.opened = null;
  assert.equal(sdk.safeOpen('javascript:alert(1)'), null);
  assert.equal(win.opened, null);
});

test('api returns data, separates hint, and a 401 stops all registered pollers once', async () => {
  const calls = [];
  const { sdk, events } = load(async (url, init) => {
    calls.push({ url, init });
    if (url === '/api/denied') {
      return { ok: false, status: 401, json: async () => ({ ok: false, error: { message: '登录已过期', hint: '请重新登录', code: 'unauthorized' } }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true, data: { ready: true } }) };
  });
  assert.deepEqual(await sdk.api('/api/ok'), { ready: true });
  assert.equal(calls[0].init.credentials, 'same-origin');
  let stopped = 0;
  sdk.registerPoller({ stop() { stopped += 1; } });
  const seen = [];
  sdk.onUnauthorized(detail => seen.push(detail.message));
  await assert.rejects(sdk.api('/api/denied'), error => {
    assert.equal(error.status, 401);
    assert.equal(error.code, 'unauthorized');
    assert.equal(error.message, '登录已过期');
    assert.equal(error.hint, '请重新登录');
    return true;
  });
  assert.equal(stopped, 1);
  assert.equal(sdk.isAuthLost(), true);
  assert.deepEqual(seen, ['登录已过期']);
  assert.equal(events[0].type, 'bridge:unauthorized');
  await assert.rejects(sdk.api('/api/denied'));
  assert.deepEqual(seen, ['登录已过期'], 'unauthorized listeners fire once per auth loss');
  assert.equal(stopped, 1);
});

test('createPoller is single-flight by design and stops on limit or 401', async () => {
  const { sdk } = load();
  let runs = 0;
  const handle = sdk.createPoller(async ({ count }) => {
    runs += 1;
    if (count >= 2) throw Object.assign(new Error('gone'), { status: 401 });
  }, { interval: 10, immediate: false });
  await handle.tick();
  await handle.tick();
  assert.equal(runs, 2);
  assert.equal(handle.isStopped(), true);
  assert.equal(sdk.isAuthLost(), false);

  let limited = 0;
  let limitHit = 0;
  const h2 = sdk.createPoller(async () => { limited += 1; }, { interval: 1000, limit: 2, immediate: false, onLimit: () => { limitHit += 1; } });
  await h2.tick();
  await h2.tick();
  assert.equal(limited, 2);
  assert.equal(limitHit, 1);
  assert.equal(h2.isStopped(), true);
});

test('auth loss is global and stops future poller ticks', async () => {
  const { sdk } = load();
  sdk.notifyUnauthorized('expired');
  assert.equal(sdk.isAuthLost(), true);
  let runs = 0;
  const handle = sdk.createPoller(async () => { runs += 1; }, { interval: 1000, immediate: false });
  await handle.tick();
  assert.equal(runs, 0);
  assert.equal(handle.isStopped(), true);
});

test('BridgeChannel validates origin and source, posts messages and resolves request replies', async () => {
  const { sdk, listeners } = load();
  const posted = [];
  const target = { postMessage(message, origin) { posted.push({ message, origin }); } };
  const channel = new sdk.BridgeChannel(target, { origin });
  channel.post('bridge.host', { action: 'style-select', workflow: 'demo' });
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0])), {
    message: { type: 'bridge.host', action: 'style-select', workflow: 'demo' }, origin
  });

  const received = [];
  channel.on('bridge.host', data => received.push(data.action));
  const dispatch = event => listeners.message.forEach(fn => fn(event));
  dispatch({ origin: 'https://evil.invalid', source: target, data: { type: 'bridge.host', action: 'bad-origin' } });
  dispatch({ origin, source: {}, data: { type: 'bridge.host', action: 'bad-source' } });
  dispatch({ origin, source: target, data: { type: 'other', action: 'ignored' } });
  dispatch({ origin, source: target, data: { type: 'bridge.host', action: 'ok' } });
  assert.deepEqual(received, ['ok']);

  const pending = channel.request('ping', { n: 1 }, 1000);
  const request = posted.at(-1).message;
  assert.equal(request.type, 'bridge.request');
  assert.equal(request.action, 'ping');
  assert.equal(request.n, 1);
  assert.ok(request.id);
  dispatch({ origin, source: target, data: { type: 'bridge.reply', id: request.id, ok: true, data: { pong: 2 } } });
  assert.deepEqual(JSON.parse(JSON.stringify(await pending)), { pong: 2 });
  channel.destroy();
  assert.equal(listeners.message.length, 0);
});
