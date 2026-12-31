/* 宿主平台 UI 集成：实例切换/管理、顶栏槽位、后台任务/下载、体检卡片、Git 镜像与远端隧道（IIFE）。 */
(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  function node(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function call(path, opts) {
    if (typeof window.api === 'function') return window.api(path, opts || {});
    return fetch(path, Object.assign({ credentials: 'same-origin' }, opts || {})).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok || data.ok === false) throw new Error((data.error && data.error.message) || ('请求失败：' + res.status));
        return data.data;
      });
    });
  }
  function post(path, body) {
    return call(path, { method: 'POST', body: JSON.stringify(body || {}) });
  }
  function notify(msg, ms) {
    if (typeof window.toast === 'function') window.toast(msg, ms);
  }
  var localAdmin = false;

  // ---- 实例选择与管理工作（K-01 / K-17） ----
  function fillInstanceSelect(data) {
    var sel = el('instanceSel');
    if (!sel) return;
    var list = Array.isArray(data.instances) ? data.instances : [];
    sel.replaceChildren();
    list.forEach(function (item) {
      var opt = document.createElement('option');
      opt.value = item.id;
      opt.textContent = (item.name || item.id) + (item.id === data.active ? ' ✓' : '');
      if (item.id === data.active) opt.selected = true;
      sel.append(opt);
    });
    sel.hidden = list.length <= 1;
    sel.onchange = async function () {
      var id = sel.value;
      sel.disabled = true;
      try {
        await post('/api/instances', { action: 'switch', id: id });
        notify('已切换到实例：' + id);
        setTimeout(function () { location.reload(); }, 250);
      } catch (e) { notify(e.message, 4000); sel.disabled = false; }
    };
  }
  async function loadInstances() {
    try {
      var data = await call('/api/instances', { timeout: 8000 });
      fillInstanceSelect(data);
      renderInstanceManager(data);
    } catch (e) {
      var sel = el('instanceSel');
      if (sel) sel.hidden = true;
    }
  }
  function renderInstanceManager(data) {
    var box = el('instanceManager');
    if (!box) return;
    box.replaceChildren();
    var list = data.instances || [];
    list.forEach(function (item) {
      var row = node('div', 'row');
      var label = node('span', '', (item.name || item.id) + '（' + item.id + '） · ' + (item.comfy_url || '') + (item.remote ? ' · 远端' : ''));
      row.append(label);
      if (item.id !== data.active) {
        var sw = node('button', '', '切换');
        sw.type = 'button';
        sw.onclick = async function () {
          sw.disabled = true;
          try { await post('/api/instances', { action: 'switch', id: item.id }); notify('已切换，刷新中…'); setTimeout(function () { location.reload(); }, 250); }
          catch (e) { notify(e.message, 4000); sw.disabled = false; }
        };
        row.append(sw);
      }
      if (list.length > 1) {
        var del = node('button', 'danger', '删除');
        del.type = 'button';
        del.onclick = async function () {
          if (!window.confirm('删除实例「' + (item.name || item.id) + '」？该实例的独立状态目录会归档保留，不影响模型和输出文件。')) return;
          del.disabled = true;
          try { await post('/api/instances', { action: 'delete', id: item.id, confirm: true }); notify('已删除实例'); await loadInstances(); }
          catch (e) { notify(e.message, 4000); del.disabled = false; }
        };
        row.append(del);
      }
      box.append(row);
    });
    var form = el('instanceAddForm');
    if (form) form.hidden = !localAdmin;
    var remoteBox = el('remoteStatusBox');
    if (remoteBox && !remoteBox.dataset.loaded) {
      remoteBox.dataset.loaded = '1';
      loadRemoteStatus();
    }
  }
  function bindInstanceForm() {
    var form = el('instanceAddForm');
    if (!form) return;
    var scan = el('instScan'), choices = el('instCandidates'), hint = el('instScanHint');
    scan.onclick = async function () {
      scan.disabled = true;
      choices.hidden = true;
      choices.replaceChildren(new Option('选择目录，填入下方表单', ''));
      hint.textContent = '正在浅扫常用目录…';
      try {
        var result = await post('/api/instances', { action: 'scan' });
        for (var item of result.candidates) {
          var option = new Option(item.path, item.path);
          option.dataset.python = item.python;
          choices.append(option);
        }
        var count = result.candidates.length;
        choices.hidden = !count;
        hint.textContent = count ? '找到 ' + count + ' 个本地安装目录' : '未找到 ComfyUI，请手动填写含 main.py 和 comfy 的目录。';
      } catch (e) { hint.textContent = '扫描失败：' + e.message; }
      finally { scan.disabled = false; }
    };
    choices.onchange = function () {
      if (!choices.value) return;
      el('instDir').value = choices.value;
      el('instPython').value = choices.selectedOptions[0].dataset.python;
      el('instRemote').checked = false;
      el('instId').focus();
    };
    form.onsubmit = async function (ev) {
      ev.preventDefault();
      var payload = {
        id: (el('instId').value || '').trim(),
        name: (el('instName').value || '').trim(),
        comfy_url: (el('instUrl').value || '').trim() || 'http://127.0.0.1:8188',
        comfy_dir: (el('instDir').value || '').trim(),
        comfy_python: (el('instPython').value || '').trim(),
        remote: !!el('instRemote').checked
      };
      if (!payload.id) { notify('请填写实例 id', 3000); return; }
      try {
        await post('/api/instances', { action: 'add', instance: payload });
        notify('已新增实例：' + payload.id);
        form.reset();
        await loadInstances();
      } catch (e) { notify(e.message, 4000); }
    };
  }
  async function loadRemoteStatus() {
    var box = el('remoteStatusBox');
    if (!box) return;
    try {
      var d = await call('/api/remote/status', { timeout: 6000 });
      box.replaceChildren();
      var probe = d.probe || {};
      box.append(node('div', 'hint', '当前目标：' + d.url + (d.loopback ? '（本机回环）' : '（远端）') + ' · 探测：' + (probe.ok ? '可用' : (probe.message || '不可用'))));
      if (d.tunnel && d.tunnel.configured) {
        box.append(node('div', 'hint', 'SSH 隧道：' + (d.tunnel.running ? '运行中（本机端口 ' + d.tunnel.local_port + '）' : '未运行（本机端口 ' + d.tunnel.local_port + '）')));
        var row = node('div', 'row');
        var startBtn = node('button', '', '启动 SSH 隧道');
        startBtn.type = 'button';
        startBtn.onclick = async function () {
          startBtn.disabled = true;
          try { await post('/api/remote/tunnel', { action: 'start', confirm: true }); notify('隧道已启动'); await loadRemoteStatus(); }
          catch (e) { notify(e.message, 4000); startBtn.disabled = false; }
        };
        var stopBtn = node('button', '', '停止 SSH 隧道');
        stopBtn.type = 'button';
        stopBtn.onclick = async function () {
          stopBtn.disabled = true;
          try { await post('/api/remote/tunnel', { action: 'stop' }); notify('隧道已停止'); await loadRemoteStatus(); }
          catch (e) { notify(e.message, 4000); stopBtn.disabled = false; }
        };
        row.append(startBtn, stopBtn);
        box.append(row);
      } else {
        box.append(node('div', 'hint', '当前实例未配置 SSH 隧道；远端连接可自行建立端口转发后填写远端地址并勾选 remote。'));
      }
    } catch (e) { box.textContent = '远端状态读取失败：' + e.message; }
  }

  // ---- 插件 UI 槽位与拖入规则（K-23） ----
  async function loadSlots() {
    var host = el('titlebarSlots');
    if (!host) return;
    try {
      var data = await call('/api/ui-slots', { timeout: 5000 });
      host.replaceChildren();
      var slots = (data.slots || []).filter(function (s) { return s.kind === 'titlebar' || s.kind === 'status'; });
      slots.slice(0, 8).forEach(function (s) {
        if (typeof s.url !== 'string' || s.url.indexOf('/plugin/') !== 0) return;
        var a = node('a', 'hbtn slot-btn' + (s.kind === 'status' ? ' slot-status' : ''), s.label);
        a.href = s.url;
        if (s.title) a.title = s.title;
        host.append(a);
      });
      host.hidden = !host.childElementCount;
    } catch (e) { /* 槽位异常不影响主界面 */ }
  }
  var dropRules = [];
  async function loadDrops() {
    try {
      var data = await call('/api/plugin_drops', { timeout: 5000 });
      dropRules = Array.isArray(data.drops) ? data.drops : [];
    } catch (e) { dropRules = []; }
  }
  function ruleMatches(rule, file) {
    var name = String(file.name || '').toLowerCase();
    var ext = name.indexOf('.') >= 0 ? name.slice(name.lastIndexOf('.')) : '';
    var mime = String(file.type || '').toLowerCase();
    return (rule.accept || []).some(function (pattern) {
      if (pattern.charAt(0) === '.') return ext === pattern;
      if (pattern.slice(-2) === '/*') return mime.indexOf(pattern.slice(0, -1)) === 0;
      return mime === pattern;
    });
  }
  function bindDrops() {
    window.addEventListener('dragover', function (ev) {
      if (ev.defaultPrevented) return;
      if (ev.dataTransfer && Array.prototype.indexOf.call(ev.dataTransfer.types || [], 'Files') >= 0) {
        ev.preventDefault();
      }
    });
    window.addEventListener('drop', function (ev) {
      if (ev.defaultPrevented) return;
      var files = ev.dataTransfer && ev.dataTransfer.files ? Array.prototype.slice.call(ev.dataTransfer.files) : [];
      if (!files.length || !dropRules.length) return;
      for (var i = 0; i < dropRules.length; i++) {
        var rule = dropRules[i];
        var file = files.find(function (f) { return ruleMatches(rule, f); });
        if (!file) continue;
        ev.preventDefault();
        if (file.size > 2 * 1024 * 1024) { notify('拖入文件超过 2 MB 上限', 4000); return; }
        var reader = new FileReader();
        reader.onload = async function () {
          try {
            var text = String(reader.result || '');
            var b64 = '';
            try { b64 = text.indexOf(',') >= 0 ? text.split(',')[1] : ''; } catch (e) { b64 = ''; }
            await post(rule.url, { name: file.name, type: file.type || '', size: file.size, content_base64: b64 });
            notify('已交给插件处理：' + rule.label);
          } catch (e) { notify(e.message, 4000); }
        };
        reader.readAsDataURL(file);
        return;
      }
    });
  }

  // ---- 后台任务与下载队列（K-06 / K-05） ----
  var bgTimer = 0, bgBusy = false;
  function renderTasks(rows) {
    var box = el('backgroundTasks');
    if (!box) return;
    box.replaceChildren();
    if (!rows.length) { box.append(node('div', 'hint', '没有后台任务。')); return; }
    rows.forEach(function (t) {
      var row = node('div', 'row bg-task');
      var title = node('strong', '', t.title || t.id);
      var issue = t.error || t.result_error;
      var state = node('span', 'hint', (t.status || '') + (t.progress != null ? ' · ' + t.progress + '%' : '') + (t.detail ? ' · ' + t.detail : '') + (issue ? ' · ' + issue : ''));
      row.append(title, state);
      if (['queued', 'running'].indexOf(t.status) >= 0 && t.cancellable !== false) {
        var cancelBtn = node('button', 'danger', '取消');
        cancelBtn.type = 'button';
        cancelBtn.onclick = async function () {
          cancelBtn.disabled = true;
          try { await post('/api/tasks', { action: 'cancel', id: t.id }); notify('已请求取消'); refreshBackground(); }
          catch (e) { notify(e.message, 4000); cancelBtn.disabled = false; }
        };
        row.append(cancelBtn);
      }
      box.append(row);
    });
  }
  function renderDownloads(rows) {
    var box = el('downloadQueue');
    if (!box) return;
    box.replaceChildren();
    if (!rows.length) { box.append(node('div', 'hint', '没有下载任务。')); return; }
    rows.forEach(function (d) {
      var row = node('div', 'row bg-download');
      var pct = d.percent != null ? (' · ' + d.percent + '%') : '';
      var speed = d.speed_bps ? (' · ' + (d.speed_bps / 1048576).toFixed(1) + ' MB/s') : '';
      var info = node('span', '', (d.filename || '') + ' · ' + d.status + pct + speed + (d.error ? ' · ' + d.error : ''));
      row.append(info);
      function actionBtn(label, action, cls) {
        var b = node('button', cls || '', label);
        b.type = 'button';
        b.onclick = async function () {
          b.disabled = true;
          try {
            var body = { action: action, id: d.id };
            if (action === 'clear') body = { action: 'clear' };
            await post('/api/downloads', body);
            refreshBackground();
          } catch (e) { notify(e.message, 4000); b.disabled = false; }
        };
        return b;
      }
      if (d.status === 'running' || d.status === 'queued') row.append(actionBtn('暂停', 'pause'), actionBtn('取消', 'cancel', 'danger'));
      if (d.status === 'paused') row.append(actionBtn('继续', 'resume'), actionBtn('取消', 'cancel', 'danger'));
      if (d.status === 'failed' || d.status === 'cancelled') row.append(actionBtn('重试', 'retry'), actionBtn('移除', 'remove'));
      if (d.status === 'done') row.append(actionBtn('移除', 'remove'));
      box.append(row);
    });
    if (rows.some(function (d) { return ['done', 'failed', 'cancelled'].indexOf(d.status) >= 0; })) {
      var clear = node('button', '', '清空已完成记录');
      clear.type = 'button';
      clear.onclick = async function () {
        clear.disabled = true;
        try { await post('/api/downloads', { action: 'clear' }); refreshBackground(); }
        catch (e) { notify(e.message, 4000); clear.disabled = false; }
      };
      box.append(clear);
    }
  }
  async function refreshBackground() {
    if (bgBusy) return;
    var tab = el('tab-queue');
    if (!tab || !tab.classList.contains('active')) return;
    bgBusy = true;
    try {
      var res = await Promise.all([
        call('/api/tasks?include_done=1&limit=30', { timeout: 6000 }).catch(function () { return { tasks: [] }; }),
        call('/api/downloads?limit=30', { timeout: 6000 }).catch(function () { return { downloads: [] }; })
      ]);
      renderTasks(res[0].tasks || []);
      renderDownloads(res[1].downloads || []);
    } finally { bgBusy = false; }
  }
  function loopBackground() {
    clearTimeout(bgTimer);
    refreshBackground();
    bgTimer = setTimeout(loopBackground, 5000);
  }

  // ---- 首次体检卡片（K-12） ----
  var healthLoaded = false;
  async function loadHealthCard() {
    if (healthLoaded) return;
    var data;
    try { data = await call('/api/env_manager/health?include_network=1', { timeout: 12000 }); }
    catch (e) { return; }
    healthLoaded = true;
    [el('envHealthCard'), el('setupHealthCard')].forEach(function (box) {
      if (!box) return;
      box.hidden = false;
      box.replaceChildren();
      var warned = (data.items || []).some(it => ['warn', 'warning'].includes(it.status));
      box.append(node('h2', '', '环境体检 · ' + (!data.ok ? '需要处理' : warned ? '有提醒' : '正常')));
      var list = node('div', '');
      (data.items || []).forEach(function (it) {
        var row = node('div', 'row');
        var mark = it.status === 'ok' ? '✅' : (it.status === 'error' ? '⛔' : (['warning', 'warn'].includes(it.status) ? '⚠️' : 'ℹ️'));
        row.append(node('span', '', mark + ' ' + (it.label || it.id) + '：' + (it.message || '')));
        if (it.action) row.append(node('span', 'hint', ' → ' + it.action));
        list.append(row);
      });
      box.append(list);
      var recheck = node('button', '', '重新体检');
      recheck.type = 'button';
      recheck.onclick = function () { healthLoaded = false; loadHealthCard(); };
      box.append(recheck);
    });
  }

  // ---- Git 镜像设置（K-04） ----
  async function loadGitMirror() {
    var box = el('gitMirrorCard');
    if (!box) return;
    try {
      var d = await call('/api/gitmirror', { timeout: 5000 });
      var cfg = d.config || {};
      el('gmEnabled').checked = !!cfg.enabled;
      el('gmGithubPrefix').value = cfg.github_prefix || '';
      el('gmRawPrefix').value = cfg.raw_prefix || '';
      el('gmFallback').checked = cfg.fallback_to_origin !== false;
    } catch (e) { /* 非管理员或未加载忽略 */ }
  }
  function bindGitMirror() {
    var save = el('gmSave'), test = el('gmTest'), box = el('gitMirrorCard');
    if (!box || !save) return;
    save.onclick = async function () {
      try {
        var payload = {
          enabled: !!el('gmEnabled').checked,
          github_prefix: el('gmGithubPrefix').value.trim(),
          raw_prefix: el('gmRawPrefix').value.trim(),
          fallback_to_origin: !!el('gmFallback').checked,
          rules: []
        };
        await post('/api/gitmirror', { action: 'save', config: payload });
        el('gmHint').textContent = '已保存 Git 镜像设置。';
        notify('Git 镜像设置已保存');
      } catch (e) { el('gmHint').textContent = e.message; }
    };
    if (test) test.onclick = async function () {
      var url = el('gmTestUrl').value.trim();
      if (!url) { el('gmHint').textContent = '请填写测试地址'; return; }
      el('gmHint').textContent = '测试中…';
      try {
        var r = await post('/api/gitmirror', { action: 'test', url: url });
        el('gmHint').textContent = r.ok ? ('连通正常 · ' + r.status + ' · ' + r.latency_ms + 'ms') : ('连接失败：' + (r.error || r.status));
      } catch (e) { el('gmHint').textContent = e.message; }
    };
  }

  async function init() {
    try {
      var me = await call('/api/me', { timeout: 4000 });
      localAdmin = !!(me && me.role === 'admin' && me.loopback);
    } catch (e) { localAdmin = false; }
    if (localAdmin) {
      loadInstances();
      loadDrops();
      bindDrops();
      bindInstanceForm();
      loadGitMirror();
      bindGitMirror();
      loadHealthCard();
    }
    loadSlots();
    loopBackground();
    var refreshBtn = el('refreshQueue');
    if (refreshBtn) refreshBtn.addEventListener('click', refreshBackground);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
  window.BridgePlatformUI = { loadInstances: loadInstances, loadSlots: loadSlots, loadHealthCard: loadHealthCard, refreshBackground: refreshBackground };
})();
