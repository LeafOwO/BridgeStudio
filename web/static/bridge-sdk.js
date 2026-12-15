/* Bridge Studio 前端公共 SDK（零依赖经典脚本，挂 window.BridgeSDK）。
 *
 * 统一：esc / safeUrl / safeOpen / api / createPoller / registerPoller /
 *       notifyUnauthorized / BridgeChannel。
 * 不得使用 import/export（保持普通 <script> 与 Node vm 测试兼容）。
 */
(function (root) {
  'use strict';
  if (root.BridgeSDK) return;

  var pollers = new Set();
  var authLost = false;
  var unauthorizedListeners = [];

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function safeUrl(raw, options) {
    options = options || {};
    var text = String(raw == null ? '' : raw).trim();
    if (!text) return '';
    if (/^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(text)) {
      return options.allowData === false ? '' : text;
    }
    if (/^blob:/i.test(text)) return options.allowBlob === false ? '' : text;
    var origin = options.origin || (root.location && root.location.origin) || '';
    if (!origin) return '';
    try {
      var url = new URL(text, origin);
      if (url.protocol !== 'http:' && url.protocol !== 'https:') return '';
      if (url.origin !== origin) {
        if (!options.allowExternal || url.username || url.password) return '';
        return url.href;
      }
      return url.pathname + url.search + url.hash;
    } catch (error) {
      return '';
    }
  }

  function safeOpen(url, options) {
    options = options || {};
    var target = safeUrl(url, {
      origin: options.origin, allowData: false, allowBlob: false,
      allowExternal: options.allowExternal === true
    });
    if (!target) return null;
    var win = options.win || root;
    if (!win || typeof win.open !== 'function') return null;
    var opened = win.open(target, options.name || '_blank', 'noopener,noreferrer');
    if (opened) {
      try { opened.opener = null; } catch (error) { /* ignore */ }
    }
    return opened;
  }

  function stopAllPollers() {
    var list = Array.from(pollers);
    pollers.clear();
    list.forEach(function (handle) {
      try { if (handle && typeof handle.stop === 'function') handle.stop(); } catch (error) { /* ignore */ }
    });
  }

  function notifyUnauthorized(message) {
    var first = !authLost;
    authLost = true;
    stopAllPollers();
    if (!first) return;
    var detail = { message: message || '登录已过期，请重新登录' };
    unauthorizedListeners.slice().forEach(function (fn) {
      try { fn(detail); } catch (error) { /* ignore */ }
    });
    if (typeof root.dispatchEvent === 'function' && typeof root.CustomEvent === 'function') {
      try {
        root.dispatchEvent(new root.CustomEvent('bridge:unauthorized', { detail: detail }));
      } catch (error) { /* ignore */ }
    }
  }

  function onUnauthorized(fn) {
    if (typeof fn !== 'function') return function () {};
    unauthorizedListeners.push(fn);
    return function () {
      var index = unauthorizedListeners.indexOf(fn);
      if (index >= 0) unauthorizedListeners.splice(index, 1);
    };
  }

  function registerPoller(handle) {
    if (!handle || typeof handle.stop !== 'function') return function () {};
    pollers.add(handle);
    return function () { pollers.delete(handle); };
  }

  function createPoller(task, options) {
    options = options || {};
    var interval = Math.max(100, Number(options.interval) || 2000);
    var limit = Math.max(0, Number(options.limit) || 0);
    var count = 0;
    var timer = 0;
    var running = false;
    var stopped = false;
    var handle = {
      stop: function () {
        if (stopped) return;
        stopped = true;
        clearTimeout(timer);
        timer = 0;
        pollers.delete(handle);
      }
    };
    function delay() {
      if (typeof options.delay === 'function') return Math.max(100, Number(options.delay(count)) || interval);
      if (options.hiddenInterval && root.document && root.document.hidden) return options.hiddenInterval;
      return interval;
    }
    async function tick() {
      if (stopped) return;
      if (authLost) { handle.stop(); return; }
      if (limit && count >= limit) { handle.stop(); return; }
      if (running) return;
      running = true;
      count += 1;
      try {
        await task({ count: count, stop: handle.stop, delay: delay });
      } catch (error) {
        if (error && (error.unauthorized || error.status === 401)) {
          handle.stop();
          return;
        }
        if (typeof options.onError === 'function') options.onError(error, handle);
      } finally {
        running = false;
      }
      if (!stopped && !authLost) {
        if (limit && count >= limit) {
          handle.stop();
          if (typeof options.onLimit === 'function') options.onLimit();
        } else {
          timer = setTimeout(tick, delay());
        }
      }
    }
    handle.tick = tick;
    handle.count = function () { return count; };
    handle.isStopped = function () { return stopped; };
    pollers.add(handle);
    if (options.immediate !== false) tick();
    return handle;
  }

  async function api(path, options) {
    options = options || {};
    var timeout = options.timeout === undefined ? 45000 : options.timeout;
    var fetchOpts = {};
    Object.keys(options).forEach(function (key) {
      if (key !== 'timeout' && key !== 'headers') fetchOpts[key] = options[key];
    });
    fetchOpts.headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
    if (!fetchOpts.credentials) fetchOpts.credentials = 'same-origin';
    if (!fetchOpts.cache) fetchOpts.cache = 'no-store';
    var timer = 0;
    var controller = null;
    var signal = fetchOpts.signal;
    if (!signal && timeout > 0 && typeof AbortController !== 'undefined') {
      controller = new AbortController();
      signal = controller.signal;
      timer = setTimeout(function () { controller.abort(); }, timeout);
    }
    if (signal) fetchOpts.signal = signal;
    try {
      var response = await fetch(path, fetchOpts);
      var payload = null;
      try { payload = await response.json(); } catch (error) { payload = null; }
      if (!payload || typeof payload !== 'object') {
        payload = { ok: false, error: { message: '响应不是 JSON' } };
      }
      if (!response.ok || !payload.ok) {
        var info = payload.error || {};
        var err = new Error(info.message || ('HTTP ' + response.status));
        err.status = response.status;
        err.code = info.code || '';
        err.hint = info.hint || '';
        if (response.status === 401 || err.code === 'unauthorized') {
          err.unauthorized = true;
          notifyUnauthorized(err.message);
        }
        throw err;
      }
      authLost = false;
      return payload.data;
    } catch (error) {
      if (error && error.name === 'AbortError') {
        var timeoutError = new Error('请求超时，请稍后重试');
        timeoutError.code = 'timeout';
        throw timeoutError;
      }
      throw error;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function BridgeChannel(target, options) {
    if (!(this instanceof BridgeChannel)) return new BridgeChannel(target, options);
    options = options || {};
    this.target = target || null;
    this.origin = options.origin || (root.location && root.location.origin) || '';
    this.handlers = Object.create(null);
    this.pending = new Map();
    this.seq = 0;
    this.destroyed = false;
    var self = this;
    this._onMessage = function (event) {
      if (self.destroyed) return;
      if (self.origin && event.origin !== self.origin) return;
      if (self.target && event.source !== self.target) return;
      var data = event.data;
      if (!data || typeof data !== 'object' || typeof data.type !== 'string') return;
      if (data.type === 'bridge.reply') {
        var pending = self.pending.get(data.id);
        if (!pending) return;
        self.pending.delete(data.id);
        clearTimeout(pending.timer);
        if (data.ok) pending.resolve(data.data);
        else {
          var err = new Error(data.error || '桥接请求失败');
          err.code = data.code || '';
          pending.reject(err);
        }
        return;
      }
      var list = self.handlers[data.type];
      if (!list) return;
      list.slice().forEach(function (fn) {
        try { fn(data, event); } catch (error) { /* ignore */ }
      });
    };
    if (typeof root.addEventListener === 'function') {
      root.addEventListener('message', this._onMessage);
    }
  }

  BridgeChannel.prototype.on = function (type, fn) {
    if (typeof fn !== 'function') return function () {};
    var self = this;
    var list = this.handlers[type] || (this.handlers[type] = []);
    list.push(fn);
    return function () {
      var index = list.indexOf(fn);
      if (index >= 0) list.splice(index, 1);
      if (!list.length) delete self.handlers[type];
    };
  };

  BridgeChannel.prototype.post = function (type, payload) {
    if (this.destroyed || !this.target || this.target === root) return false;
    var message = {};
    if (payload && typeof payload === 'object') {
      Object.keys(payload).forEach(function (key) {
        if (key !== 'type') message[key] = payload[key];
      });
    }
    message.type = type;
    try {
      this.target.postMessage(message, this.origin || '*');
      return true;
    } catch (error) {
      return false;
    }
  };

  BridgeChannel.prototype.request = function (type, payload, timeout) {
    var self = this;
    var id = 'r' + (++this.seq) + '-' + Math.random().toString(36).slice(2, 8);
    return new Promise(function (resolve, reject) {
      if (self.destroyed || !self.target || self.target === root) {
        reject(new Error('当前不在可通信的 iframe 中'));
        return;
      }
      var timer = setTimeout(function () {
        self.pending.delete(id);
        reject(new Error('桥接请求超时'));
      }, Number(timeout) || 5000);
      self.pending.set(id, { resolve: resolve, reject: reject, timer: timer });
      var message = {};
      if (payload && typeof payload === 'object') {
        Object.keys(payload).forEach(function (key) { message[key] = payload[key]; });
      }
      message.id = id;
      message.action = type;
      if (!self.post('bridge.request', message)) {
        clearTimeout(timer);
        self.pending.delete(id);
        reject(new Error('桥接消息发送失败'));
      }
    });
  };

  BridgeChannel.prototype.destroy = function () {
    if (this.destroyed) return;
    this.destroyed = true;
    if (typeof root.removeEventListener === 'function') {
      root.removeEventListener('message', this._onMessage);
    }
    this.pending.forEach(function (pending) {
      clearTimeout(pending.timer);
      pending.reject(new Error('通道已关闭'));
    });
    this.pending.clear();
    this.handlers = Object.create(null);
  };

  var exported = {
    esc: esc,
    safeUrl: safeUrl,
    safeOpen: safeOpen,
    api: api,
    stopAllPollers: stopAllPollers,
    notifyUnauthorized: notifyUnauthorized,
    onUnauthorized: onUnauthorized,
    registerPoller: registerPoller,
    createPoller: createPoller,
    isAuthLost: function () { return authLost; },
    BridgeChannel: BridgeChannel
  };
  root.BridgeSDK = exported;
  if (typeof module === 'object' && module && module.exports) module.exports = exported;
})(typeof window !== 'undefined' ? window : globalThis);
