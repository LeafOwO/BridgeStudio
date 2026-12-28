/* 全局命令面板（K-19）：Ctrl/Cmd+K；纯前端、零后端风险。输入框内不拦截。 */
(function (root, doc) {
  'use strict';
  function filterCommands(commands, query) {
    var text = String(query || '').trim().toLowerCase();
    var list = Array.isArray(commands) ? commands : [];
    if (!text) return list.slice();
    var words = text.split(/\s+/).filter(Boolean);
    return list.filter(function (cmd) {
      var hay = ((cmd.label || '') + ' ' + (cmd.group || '') + ' ' + (cmd.id || '')).toLowerCase();
      return words.every(function (w) { return hay.indexOf(w) >= 0; });
    });
  }
  function clickIf(id) {
    var node = doc && doc.getElementById ? doc.getElementById(id) : null;
    if (node && typeof node.click === 'function') { node.click(); return true; }
    return false;
  }
  function switchTab(tab) {
    var btn = doc && doc.querySelector ? doc.querySelector('[data-tab="' + tab + '"]') : null;
    if (btn && typeof btn.click === 'function') { btn.click(); return true; }
    return false;
  }
  function refreshCurrentPanel() {
    var frame = doc && doc.getElementById ? doc.getElementById('panelFrame') : null;
    if (frame && frame.src && frame.style && frame.style.display !== 'none') {
      try { frame.contentWindow.location.reload(); return true; } catch (e) { /* ignore */ }
    }
    var active = doc && doc.querySelector ? doc.querySelector('main > section.active') : null;
    if (active) {
      var refresh = active.querySelector('button[id*="Refresh"], button[id$="Refresh"], button[id*="Reload"]');
      if (refresh) { refresh.click(); return true; }
    }
    return false;
  }
  function staticCommands() {
    var out = [
      { id: 'nav-gen', group: '导航', label: '打开创作台', run: function () { switchTab('gen'); } },
      { id: 'nav-queue', group: '导航', label: '打开任务中心', run: function () { switchTab('queue'); } },
      { id: 'nav-gal', group: '导航', label: '打开图库', run: function () { switchTab('gal'); } },
      { id: 'nav-lora', group: '导航', label: '打开 LoRA', run: function () { switchTab('lora'); } },
      { id: 'open-settings', group: '导航', label: '打开设置', run: function () { clickIf('headerSettings'); } },
      { id: 'open-machine', group: '工具', label: '查看本机性能', run: function () { clickIf('machineTrigger'); } },
      { id: 'refresh-panel', group: '工具', label: '刷新当前面板', run: function () { refreshCurrentPanel(); } },
      { id: 'open-comfy', group: '工具', label: '打开 ComfyUI 原生界面', run: function () { var btn = doc && doc.querySelector ? doc.querySelector('[data-panel="webui"],[data-panel-id="webui"]') : null; if (btn) btn.click(); } }
    ];
    if (doc && doc.querySelectorAll) {
      var navs = doc.querySelectorAll('nav [data-tab]');
      for (var i = 0; i < navs.length; i++) {
        var tab = navs[i].getAttribute('data-tab');
        if (!tab || out.some(function (c) { return c.id === 'nav-' + tab; })) continue;
        out.push({ id: 'nav-' + tab, group: '导航', label: '切换：' + (navs[i].textContent || tab).trim(), run: (function (t) { return function () { switchTab(t); }; })(tab) });
      }
    }
    return out;
  }

  var ui = null, commands = [], filtered = [], index = 0;

  function close() {
    if (!ui) return;
    ui.style.display = 'none';
    if (ui.input) ui.input.value = '';
  }
  function renderList() {
    if (!ui) return;
    ui.list.replaceChildren();
    if (!filtered.length) {
      var empty = doc.createElement('div');
      empty.className = 'cp-empty';
      empty.textContent = '没有匹配的命令';
      ui.list.append(empty);
      return;
    }
    filtered.slice(0, 40).forEach(function (cmd, i) {
      var row = doc.createElement('div');
      row.className = 'cp-row' + (i === index ? ' on' : '');
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', i === index ? 'true' : 'false');
      var group = doc.createElement('span');
      group.className = 'cp-group';
      group.textContent = cmd.group || '';
      var label = doc.createElement('span');
      label.textContent = cmd.label || cmd.id;
      row.append(group, label);
      row.onclick = function () { runCommand(i); };
      ui.list.append(row);
    });
  }
  function refilter() {
    if (!ui) return;
    filtered = filterCommands(commands, ui.input.value);
    index = 0;
    renderList();
  }
  function runCommand(i) {
    var cmd = filtered[i];
    if (!cmd) return;
    close();
    try { if (typeof cmd.run === 'function') cmd.run(); } catch (e) { /* 命令失败不影响界面 */ }
  }
  function ensureUI() {
    if (ui || !doc || !doc.createElement) return ui;
    var overlay = doc.createElement('div');
    overlay.className = 'cp-overlay';
    overlay.style.display = 'none';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-label', '命令面板');
    var box = doc.createElement('div');
    box.className = 'cp-box';
    var input = doc.createElement('input');
    input.type = 'search';
    input.className = 'cp-input';
    input.placeholder = '输入命令或面板名称…';
    input.setAttribute('aria-label', '搜索命令');
    var list = doc.createElement('div');
    list.className = 'cp-list';
    list.setAttribute('role', 'listbox');
    box.append(input, list);
    overlay.append(box);
    overlay.addEventListener('mousedown', function (ev) { if (ev.target === overlay) close(); });
    input.addEventListener('input', refilter);
    input.addEventListener('keydown', function (ev) {
      if (ev.key === 'ArrowDown') { ev.preventDefault(); index = Math.min(filtered.length - 1, index + 1); renderList(); }
      else if (ev.key === 'ArrowUp') { ev.preventDefault(); index = Math.max(0, index - 1); renderList(); }
      else if (ev.key === 'Enter') { ev.preventDefault(); runCommand(index); }
      else if (ev.key === 'Escape') { ev.preventDefault(); close(); }
    });
    doc.body.append(overlay);
    ui = { overlay: overlay, input: input, list: list };
    return ui;
  }
  function open() {
    if (ensureUI() === null) return;
    commands = staticCommands();
    if (typeof fetch === 'function') {
      fetch('/api/instances', { credentials: 'same-origin', cache: 'no-store' }).then(function (res) { return res.json(); }).then(function (payload) {
        var data = payload && payload.data ? payload.data : null;
        if (!data || !Array.isArray(data.instances)) return;
        data.instances.forEach(function (inst) {
          if (!inst || !inst.id) return;
          commands.push({
            id: 'instance-' + inst.id, group: '实例',
            label: '切换到实例：' + (inst.name || inst.id) + (inst.id === data.active ? '（当前）' : ''),
            run: function () {
              fetch('/api/instances', {
                method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'switch', id: inst.id })
              }).then(function (r) { if (r.ok) setTimeout(function () { location.reload(); }, 200); });
            }
          });
        });
        if (ui && ui.overlay.style.display !== 'none') refilter();
      }).catch(function () { /* 忽略：仅静态命令可用 */ });
    }
    ui.overlay.style.display = 'flex';
    ui.input.value = '';
    filtered = commands.slice();
    index = 0;
    renderList();
    ui.input.focus();
  }
  if (root && typeof doc !== 'undefined' && doc && doc.addEventListener) {
    doc.addEventListener('keydown', function (ev) {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || ev.key.toLowerCase() !== 'k') return;
      var target = ev.target;
      var tag = target && target.tagName ? String(target.tagName).toUpperCase() : '';
      if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].indexOf(tag) >= 0)) return;
      if (root.matchMedia && root.matchMedia('(max-width: 720px)').matches) return;
      ev.preventDefault();
      if (ui && ui.overlay.style.display !== 'none') close(); else open();
    });
  }
  root.BridgeCommandPalette = { filterCommands: filterCommands, staticCommands: staticCommands, open: open, close: close };
})(typeof window !== 'undefined' ? window : globalThis, typeof document !== 'undefined' ? document : undefined);
