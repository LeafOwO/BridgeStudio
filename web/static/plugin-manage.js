// 设置页插件管理（IIFE，避免与基准经典脚本顶层词法重名；不使用 innerHTML）。
(function () {
  'use strict';

  var state = {
    catalog: [],
    localAdmin: false,
    catalogLoaded: false,
    filter: '',
    loadError: '',
    loadSeq: 0,
    loading: false,
    busy: false,
    lastFocus: null,
    pendingFocus: null
  };

  function byId(id) { return document.getElementById(id); }

  function node(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function nameOf(item) { return (item && (item.name || item.id)) || ''; }

  function statusLabel(item) {
    if (item.status === 'disabled') return '已关闭';
    if (item.status === 'loaded') {
      if (item.close_failed) return '停止失败';
      if (item.fallback) return '旧版运行中（重载失败）';
      return '已加载';
    }
    return '加载失败';
  }

  function statusClass(item) {
    if (item.status === 'disabled') return 'pm-disabled';
    if (item.status === 'loaded') return item.close_failed || item.fallback ? 'pm-error' : 'pm-loaded';
    return 'pm-error';
  }

  function openExternal(url) {
    if (window.BridgeSDK && typeof window.BridgeSDK.safeOpen === 'function') {
      window.BridgeSDK.safeOpen(url, { allowExternal: true });
      return;
    }
    window.open(url, '_blank', 'noopener,noreferrer');
  }

  function actionButton(label, aria, cls, action, item, trigger) {
    var btn = node('button', cls || '', label);
    btn.type = 'button';
    btn.setAttribute('aria-label', aria);
    var write = action !== 'view' && action !== 'homepage';
    btn.disabled = write && (state.busy || !state.localAdmin);
    btn.onclick = function (ev) {
      if (action === 'view') return showDetail(item, btn);
      if (action === 'homepage') return openExternal(item.homepage);
      if (write && state.busy) return;
      runAction(action, item, ev && ev.currentTarget);
    };
    return btn;
  }

  function confirmFor(action, item) {
    var name = nameOf(item);
    var core = item.group === 'core' ? ' 这是核心底座模块，关闭可能影响主界面功能。' : '';
    if (action === 'uninstall') {
      var extra = item.group === 'core' ? ' 这是核心底座模块，卸载后主界面相关功能将不可用。' : '';
      return '卸载「' + name + '」？插件目录会移入数据目录的 plugins-removed 归档（可手动恢复），并从当前实例和后续启动中移除；该插件会保持关闭状态。' + extra;
    }
    if (action === 'disable') {
      return '关闭「' + name + '」？关闭后当前实例会立即停止加载它，相关入口与其他插件的联动会失效，可随时在此页重新启用。' + core;
    }
    return '';
  }

  function setBusy(value) {
    state.busy = !!value;
    render();
  }

  function refreshCatalog() {
    var seq = ++state.loadSeq;
    state.loading = true;
    render();
    return api('/api/plugins', { timeout: 8000 }).then(function (data) {
      if (seq !== state.loadSeq) return false;
      if (!data || typeof data !== 'object' || !Array.isArray(data.catalog)) {
        throw new Error('插件列表返回格式不正确');
      }
      state.catalog = data.catalog;
      state.localAdmin = data.local_admin === true;
      state.catalogLoaded = true;
      state.loadError = '';
      return true;
    }).catch(function (e) {
      if (seq !== state.loadSeq) return false;
      state.loadError = '读取插件信息失败：' + (e && e.message ? e.message : String(e));
      return false;
    }).then(function (ok) {
      if (seq === state.loadSeq) {
        state.loading = false;
        render();
      }
      return ok;
    });
  }

  function load() {
    if (state.busy || state.loading) return Promise.resolve(false);
    return refreshCatalog();
  }

  function reloadCatalog() {
    return refreshCatalog();
  }

  async function runAction(action, item, trigger) {
    if (state.busy) return;
    var message = confirmFor(action, item);
    if (message && !window.confirm(message)) return;
    setBusy(true);
    try {
      var body = { id: item.id };
      if (action === 'uninstall') body.confirm = true;
      var res = await api('/api/plugins/' + action, { method: 'POST', body: JSON.stringify(body) });
      if (action === 'enable') {
        if (res && res.loaded === false) toast('已启用但加载失败，请查看错误后重试');
        else if (res && res.fallback === true) toast('重试失败，仍在使用旧版本，请查看错误');
        else toast('已启用 ' + nameOf(item));
      } else if (action === 'disable') {
        toast('已关闭 ' + nameOf(item));
      } else if (action === 'uninstall') {
        var left = res && Array.isArray(res.warnings) && res.warnings.indexOf('leftover_staging') >= 0;
        toast(left ? '已卸载，但留下临时目录，请查看排障说明' : '已卸载 ' + nameOf(item));
      }
      await reloadCatalog();
      try {
        if (window.agentBridgePanels && typeof window.agentBridgePanels.refresh === 'function') {
          await window.agentBridgePanels.refresh();
        }
      } catch (e) { /* 面板刷新失败不影响管理结果 */ }
      try {
        if (typeof loadExtras === 'function') await loadExtras();
      } catch (e) { /* 状态卡刷新失败忽略 */ }
    } catch (e) {
      toast(e && e.message ? e.message : String(e));
      try { await reloadCatalog(); } catch (err) { /* ignore */ }
    } finally {
      state.pendingFocus = { itemId: item.id, action: action };
      setBusy(false);
    }
  }

  function restoreDetailFocus() {
    var focus = state.lastFocus;
    state.lastFocus = null;
    if (focus && focus.isConnected && typeof focus.focus === 'function') focus.focus();
  }

  function closeDetail(dialog) {
    if (!dialog) return;
    if (typeof dialog.close === 'function') {
      dialog.close();
    } else {
      dialog.removeAttribute('open');
      restoreDetailFocus();
    }
  }

  function appendKV(host, label, value) {
    var row = node('div', 'kv');
    row.appendChild(node('span', '', label));
    row.appendChild(node('span', '', value === '' || value === null || value === undefined ? '—' : value));
    host.appendChild(row);
  }

  function showDetail(item, trigger) {
    var dialog = byId('pluginDetailDialog');
    var title = byId('pluginDetailTitle');
    var body = byId('pluginDetailBody');
    if (!dialog || !title || !body) return;
    state.lastFocus = trigger || null;
    title.textContent = nameOf(item);
    while (body.firstChild) body.removeChild(body.firstChild);
    appendKV(body, '名称', nameOf(item));
    appendKV(body, 'ID', item.id);
    appendKV(body, '版本', item.version || '—');
    appendKV(body, '状态', statusLabel(item));
    appendKV(body, '简介', item.description || item.summary || '（无简介）');
    appendKV(body, '作者', item.author || '—');
    appendKV(body, '分组', item.group === 'core' ? '核心底座模块' : '扩展工作台');
    appendKV(body, 'API 版本', item.api);
    appendKV(body, '最低框架版本', item.min_framework_version || '—');
    appendKV(body, '执行方式', item.execution === 'process' ? '独立进程' : '同进程');
    appendKV(body, '命令 / 路由 / 能力 / 钩子',
      (item.commands || 0) + ' / ' + (item.routes || 0) + ' / ' + (item.capabilities || 0) + ' / ' + (item.hooks || 0));
    var panels = Array.isArray(item.panels) ? item.panels : [];
    appendKV(body, '面板', panels.length ? panels.map(function (p) { return (p.title || p.id) + ' (' + p.id + ')'; }).join('、') : '—');
    var w = item.worker;
    if (w) {
      appendKV(body, '进程状态',
        (w.disabled ? '已停用' : '活跃 ' + w.active + '/' + w.max_concurrency) + ' · 连续失败 ' + (w.failures || 0) + ' 次');
    }
    if (item.error) appendKV(body, '错误', item.error);
    if (item.homepage) {
      var row = node('div', 'row');
      row.appendChild(actionButton('插件库', '打开 ' + nameOf(item) + ' 的插件库', '', 'homepage', item));
      body.appendChild(row);
    }
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
  }

  function renderRow(item) {
    var row = node('div', 'plugin-manage-row');
    row.dataset.pluginId = item.id;
    var main = node('div', 'plugin-manage-main');
    main.appendChild(node('span', 'plugin-manage-name', nameOf(item)));
    main.appendChild(node('span', 'hint', ' ' + item.id + ' · v' + (item.version || '?')));
    var badge = node('span', 'pm-badge ' + statusClass(item), statusLabel(item));
    main.appendChild(badge);
    row.appendChild(main);
    if (item.summary) row.appendChild(node('div', 'plugin-manage-desc hint', item.summary));
    if (item.error) row.appendChild(node('div', 'plugin-manage-error', item.error));
    var actions = node('div', 'plugin-manage-actions');
    var nm = nameOf(item);
    actions.appendChild(actionButton('查看', '查看 ' + nm, '', 'view', item));
    if (item.status === 'disabled') {
      actions.appendChild(actionButton('启用', '启用 ' + nm, 'primary', 'enable', item));
    } else if (item.status === 'loaded') {
      if (item.close_failed) actions.appendChild(actionButton('重试关闭', '重试关闭 ' + nm, 'danger', 'disable', item));
      else if (item.fallback) actions.appendChild(actionButton('重试加载', '重试加载 ' + nm, 'primary', 'enable', item));
      else actions.appendChild(actionButton('关闭', '关闭 ' + nm, '', 'disable', item));
    } else {
      actions.appendChild(actionButton('重试', '重试 ' + nm, 'primary', 'enable', item));
      actions.appendChild(actionButton('关闭', '关闭 ' + nm, '', 'disable', item));
    }
    actions.appendChild(actionButton('卸载', '卸载 ' + nm, 'danger expert-only', 'uninstall', item));
    if (item.homepage) actions.appendChild(actionButton('插件库', '打开 ' + nm + ' 的插件库', '', 'homepage', item));
    row.appendChild(actions);
    return row;
  }

  function render() {
    var box = byId('pluginManageBox');
    var hint = byId('pluginManageHint');
    var refreshBtn = byId('pluginManageRefresh');
    if (refreshBtn) refreshBtn.disabled = state.busy || state.loading;
    if (hint) {
      if (!state.catalogLoaded) {
        hint.textContent = state.localAdmin === false ? '' : '';
      } else {
        var loaded = 0, disabled = 0, error = 0;
        state.catalog.forEach(function (it) {
          if (it.status === 'loaded') loaded += 1;
          else if (it.status === 'disabled') disabled += 1;
          else error += 1;
        });
        var base = '已加载 ' + loaded + ' · 已关闭 ' + disabled + ' · 加载失败 ' + error;
        if (state.localAdmin !== true) base += '。当前会话只读：仅本机管理员可关闭、启用或卸载插件。';
        hint.textContent = base;
      }
    }
    if (!box) return;
    while (box.firstChild) box.removeChild(box.firstChild);
    if (state.loadError) {
      var err = node('div', 'pm-error-banner', state.loadError + (state.catalogLoaded && state.catalog.length ? '（列表可能过期，请刷新重试）' : ''));
      err.setAttribute('role', 'status');
      box.appendChild(err);
    }
    if (!state.catalogLoaded) {
      state.pendingFocus = null;
      if (state.loading || !state.loadError) box.appendChild(node('div', 'hint', '加载中…'));
      return;
    }
    if (!state.catalog.length) {
      state.pendingFocus = null;
      box.appendChild(node('div', 'hint', '没有插件。'));
      return;
    }
    var term = (state.filter || '').trim().toLowerCase();
    var items = state.catalog.filter(function (item) {
      if (!term) return true;
      return [item.name, item.id, item.summary, item.description].join(' ').toLowerCase().indexOf(term) >= 0;
    });
    if (!items.length) {
      state.pendingFocus = null;
      box.appendChild(node('div', 'hint', '没有匹配的插件。'));
      return;
    }
    var groups = [
      ['核心底座模块', 'core'],
      ['扩展工作台', 'extension']
    ];
    groups.forEach(function (g) {
      var rows = items.filter(function (it) { return (it.group === 'core' ? 'core' : 'extension') === g[1]; });
      if (!rows.length) return;
      box.appendChild(node('div', 'hint pm-group-title', g[0] + '（' + rows.length + '）'));
      rows.forEach(function (item) { box.appendChild(renderRow(item)); });
    });
    if (state.pendingFocus) {
      var pending = state.pendingFocus;
      state.pendingFocus = null;
      var row = null;
      for (var i = 0; i < box.children.length; i++) {
        if (box.children[i].dataset && box.children[i].dataset.pluginId === pending.itemId) {
          row = box.children[i];
          break;
        }
      }
      var target = null;
      if (row) {
        var wanted = pending.action === 'disable' ? '启用' : (pending.action === 'enable' ? '关闭' : null);
        var buttons = row.children.length ? row.children[row.children.length - 1] : null;
        if (wanted && buttons && buttons.children) {
          for (var j = 0; j < buttons.children.length; j++) {
            if (buttons.children[j].textContent === wanted) { target = buttons.children[j]; break; }
          }
        }
        if (!target && buttons && buttons.children && buttons.children.length) target = buttons.children[0];
      }
      if (!target && refreshBtn) target = refreshBtn;
      if (target && typeof target.focus === 'function' && !target.disabled) target.focus();
    }
  }

  function bind() {
    var refreshBtn = byId('pluginManageRefresh');
    if (refreshBtn) refreshBtn.onclick = function () { load(); };
    var filter = byId('pluginManageFilter');
    if (filter) filter.oninput = function () { state.filter = filter.value || ''; render(); };
    var dialog = byId('pluginDetailDialog');
    var closeBtn = byId('pluginDetailClose');
    if (dialog) {
      if (closeBtn) closeBtn.onclick = function () { closeDetail(dialog); };
      if (typeof dialog.addEventListener === 'function') {
        dialog.addEventListener('cancel', function (ev) {
          if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
          closeDetail(dialog);
        });
        dialog.addEventListener('close', restoreDetailFocus);
        dialog.addEventListener('click', function (ev) {
          if (ev && ev.target === dialog) closeDetail(dialog);
        });
      }
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();

  window.agentBridgePluginManage = {
    load: load,
    refresh: load,
    reloadCatalog: reloadCatalog,
    render: render,
    _state: state
  };
})();
