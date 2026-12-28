(function () {
  'use strict';
  var current = { url: '' };
  var retries = 0, timer, checkId = 0, logId = 0;
  var desktop = false;
  try { desktop = window.top.bridgeNativeComfy === true; } catch (e) { /* standalone */ }
  function el(id) { return document.getElementById(id); }
  function safeUrl(raw) {
    try {
      var u = new URL(String(raw || ''));
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return '';
      if (u.username || u.password) return '';
      return u.href;
    } catch (e) { return ''; }
  }
  async function request(path, body) {
    var opts = { headers: { 'Accept': 'application/json' }, cache: 'no-store' };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    var res = await fetch(path, opts);
    var data = await res.json().catch(function () { return {}; });
    if (!res.ok || data.ok === false) {
      var message = (data.error && data.error.message) || ('请求失败：' + res.status);
      throw new Error(message);
    }
    return data.data;
  }
  function render(d) {
    current.url = d.error_code === 'remote_not_allowed' ? '' : safeUrl(d.url);
    el('native').hidden = !desktop || !d.loopback || !current.url;
    el('native').disabled = d.error_code === 'not_comfy';
    el('copy').disabled = !current.url;
    el('inst').textContent = d.instance.name + '（' + d.instance.id + '）';
    el('url').textContent = d.url || '—';
    el('state').textContent = d.up ? ('就绪' + (d.version ? ' · ' + d.version : '')) : '未就绪';
    el('msg').textContent = d.message || (d.up ? '可以打开 ComfyUI 原生界面。' : '请启动 ComfyUI 后重试。');
    el('open').disabled = !d.up || !current.url;
  }
  async function refresh() {
    clearTimeout(timer);
    var id = ++checkId;
    try {
      var data = await request('/api/webui/status');
      if (id !== checkId) return;
      render(data);
      if (!data.up && current.url && data.error_code !== 'not_comfy' && retries < 15 && !document.hidden) {
        retries++;
        el('msg').textContent += ' 2 秒后自动重试（' + retries + '/15）';
        timer = setTimeout(refresh, 2000);
      }
    } catch (e) {
      if (id !== checkId) return;
      current.url = '';
      el('open').disabled = el('copy').disabled = el('native').disabled = true;
      el('state').textContent = '检测失败';
      el('msg').textContent = e.message;
    }
  }
  async function loadLog() {
    var name = el('logName').value, id = ++logId;
    try {
      var data = await request('/api/webui/log', name ? { name: name } : undefined);
      if (id !== logId) return;
      var select = el('logName');
      select.replaceChildren();
      (data.batches || []).forEach(function (item) {
        var opt = document.createElement('option');
        opt.value = item; opt.textContent = item;
        if (item === data.name) opt.selected = true;
        select.append(opt);
      });
      el('logText').textContent = data.text || '（暂无日志）';
    } catch (e) {
      if (id !== logId) return;
      el('logText').textContent = '读取失败：' + e.message;
    }
  }
  el('retry').onclick = function () { retries = 0; return refresh(); };
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) clearTimeout(timer);
    else el('retry').onclick();
  });
  el('native').onclick = function () {
    window.open('/plugin/webui/#desktop', '_blank', 'noopener,noreferrer');
  };
  el('open').onclick = function () {
    if (!current.url) return;
    window.open(current.url, '_blank', 'noopener,noreferrer');
  };
  el('copy').onclick = async function () {
    if (!current.url) return;
    try { await navigator.clipboard.writeText(current.url); el('msg').textContent = '已复制地址'; }
    catch (e) { el('msg').textContent = '复制失败，请手动复制地址'; }
  };
  el('logRefresh').onclick = loadLog;
  el('logName').onchange = loadLog;
  refresh();
  loadLog();
})();
