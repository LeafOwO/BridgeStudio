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

  // 同一操作可能需要多项能力，按插件与操作合并，避免在确认框中重复列出。
  function impactLines(item) {
    var groups = new Map();
    if (!Array.isArray(item.impacts)) return [];
    item.impacts.forEach(function (impact) {
      if (!impact || !impact.plugin || !impact.operation) return;
      if (!groups.has(impact.plugin)) {
        var label = impact.name && impact.name !== impact.plugin ? impact.name + ' (' + impact.plugin + ')' : impact.plugin;
        groups.set(impact.plugin, { label: label, operations: new Set() });
      }
      groups.get(impact.plugin).operations.add(impact.operation);
    });
    return Array.from(groups.values(), function (g) {
      return g.label + ' · ' + Array.from(g.operations).join('、');
    });
  }

  function impactNotice(item) {
    var lines = impactLines(item);
    if (!lines.length) return '';
    var more = lines.length > 10 ? '\n另有 ' + (lines.length - 10) + ' 个插件，完整列表请点「查看」。' : '';
    return '\n\n以下操作可能受影响\n• ' + lines.slice(0, 10).join('\n• ') + more;
  }

  function confirmFor(action, item) {
    var name = nameOf(item);
    var core = item.group === 'core' ? ' 这是核心底座模块，关闭可能影响主界面功能。' : '';
    if (action === 'uninstall') {
      var extra = item.group === 'core' ? ' 这是核心底座模块，卸载后主界面相关功能将不可用。' : '';
      return '卸载「' + name + '」？插件目录会移入数据目录的 plugins-removed 归档（可手动恢复），并从当前实例和后续启动中移除。该插件会保持关闭状态。' + extra + impactNotice(item);
    }
    if (action === 'disable') {
      return '关闭「' + name + '」？关闭后当前实例会立即停止加载它，相关入口与其他插件的联动会失效，可随时在此页重新启用。' + core + impactNotice(item);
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
      return data;
    }).catch(function (e) {
      if (seq !== state.loadSeq) return false;
      state.loadError = '读取插件信息失败：' + (e && e.message ? e.message : String(e));
      return false;
    }).then(function (ok) {
      if (seq === state.loadSeq) {
        state.loading = false;
        render();
      }
      return seq === state.loadSeq && ok;
    });
  }

  function load() {
    if (state.busy || state.loading) return Promise.resolve(false);
    return reloadCatalog().then(function (ok) {
      if (ok) {
        try { refreshPluginLogs(); } catch (e) { /* 日志面板可选 */ }
        try { loadPluginSettings(); } catch (e) { /* 设置面板可选 */ }
      }
      return ok;
    });
  }

  function reloadCatalog() {
    return refreshCatalog().then(Boolean);
  }

  async function refreshAfterChange() {
    // 启停后只取一次目录。共享本轮结果，独立刷新仍会重新查询。
    var snapshot = await refreshCatalog();
    // 两个视图互相独立，任一个刷新失败都不影响管理结果。
    await Promise.allSettled([
      Promise.resolve().then(() => window.agentBridgePanels?.refresh?.(snapshot)),
      Promise.resolve().then(() => typeof loadExtras === 'function' && loadExtras(snapshot))
    ]);
  }

  async function runAction(action, item, trigger) {
    if (state.busy || !state.localAdmin) return;
    var message = confirmFor(action, item);
    if (message && !window.confirm(message)) return;
    setBusy(true);
    try {
      var body = { id: item.id };
      if (action === 'uninstall') body.confirm = true;
      if (action === 'rollback') body.confirm = true;
      var endpoint = action === 'reload' ? '/api/plugins/reload' : '/api/plugins/' + action;
      var res = await api(endpoint, { method: 'POST', body: JSON.stringify(body) });
      if (action === 'reload') {
        if (res && res.loaded === false) toast('重载失败：' + (res.error || '请查看日志与错误'));
        else toast('已重载 ' + nameOf(item));
      } else if (action === 'enable') {
        if (res && res.loaded === false) toast('已启用但加载失败，请查看错误后重试');
        else if (res && res.fallback === true) toast('重试失败，仍在使用旧版本，请查看错误');
        else toast('已启用 ' + nameOf(item));
      } else if (action === 'disable') {
        toast('已关闭 ' + nameOf(item));
      } else if (action === 'rollback') {
        toast('已回滚 ' + nameOf(item) + (res && res.version ? (' → v' + res.version) : ''));
      } else if (action === 'uninstall') {
        var warnings = (res.warnings || []).map(function (w) {
          return w === 'leftover_staging' ? '留下临时目录，请查看排障说明' : w;
        });
        toast(['已卸载 ' + nameOf(item)].concat(warnings).join('，'));
      }
      await refreshAfterChange();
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
    impactLines(item).forEach(function (line) { appendKV(body, '停用影响', line); });
    if (Array.isArray(item.dependencies)) {
      item.dependencies.forEach(function (dep) {
        if (!dep || !dep.provider || !dep.operation) return;
        var source = dep.provider + (dep.capability ? ' / ' + dep.capability : '');
        appendKV(body, dep.available ? '功能依赖' : '缺少依赖', dep.operation + ' · ' + source);
      });
    }
    var w = item.worker;
    if (w) {
      appendKV(body, '进程状态',
        (w.disabled ? '已停用' : '活跃 ' + w.active + '/' + w.max_concurrency) + ' · 连续失败 ' + (w.failures || 0) + ' 次');
    }
    if (item.error) appendKV(body, '错误', item.error);
    var perm = item.permissions;
    if (perm && typeof perm === 'object') {
      var permText = '';
      if (perm.trusted) permText = '内置可信（不拦截）';
      else if (!perm.declared) permText = '未声明（按最严格处理）';
      else {
        var p = perm.permissions || {};
        var parts = [];
        if (Array.isArray(p.fs) && p.fs.length) parts.push('fs:' + p.fs.join('/'));
        if (Array.isArray(p.http) && p.http.length) parts.push('http:' + p.http.length + ' 个来源');
        ['git', 'python', 'shell', 'storage', 'system', 'metrics', 'gallery'].forEach(function (k) { if (p[k]) parts.push(k); });
        permText = parts.join('、') || '（无特权）';
      }
      appendKV(body, '权限', permText);
    }
    if (item.permission_warning) appendKV(body, '权限提醒', item.permission_warning);
    if (item.settings_count) appendKV(body, '声明式设置', item.settings_count + ' 项');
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
      else {
        actions.appendChild(actionButton('重载', '重载 ' + nm, '', 'reload', item));
        actions.appendChild(actionButton('关闭', '关闭 ' + nm, '', 'disable', item));
      }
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

  // ---- 插件日志 / 声明式设置 / 本地插件包（K-10 / K-08 / K-21） ----
  function refreshPluginLogs() {
    var box = byId('pluginLogBox');
    if (!box || !state.localAdmin) return;
    var filter = byId('pluginLogFilter');
    if (filter && filter.options && filter.options.length <= 1) {
      state.catalog.forEach(function (item) {
        var opt = document.createElement('option');
        opt.value = item.id; opt.textContent = nameOf(item) + ' (' + item.id + ')';
        filter.appendChild(opt);
      });
    }
    var plugin = filter ? filter.value : '';
    api('/api/plugins/logs?limit=120' + (plugin ? '&plugin=' + encodeURIComponent(plugin) : ''), { timeout: 6000 }).then(function (data) {
      if (!data || !Array.isArray(data.items)) return;
      box.textContent = data.items.length ? data.items.map(function (it) {
        return new Date((it.ts || 0) * 1000).toLocaleTimeString() + ' [' + it.level + '] [' + it.plugin + '/' + it.category + '] ' + it.message + (it.detail ? '\n  ' + it.detail : '');
      }).join('\n') : '（没有插件日志）';
    }).catch(function (e) {
      box.textContent = '读取失败：' + (e && e.message ? e.message : String(e));
    });
    api('/api/plugins/diagnostics', { timeout: 6000 }).then(function (diag) {
      var hint = byId('pluginDiagHint');
      if (!hint || !diag) return;
      var pkgs = diag.packages || {};
      var names = Object.keys(pkgs);
      hint.textContent = names.length ? ('本地安装记录：' + names.map(function (k) {
        var p = pkgs[k] || {};
        return k + ' v' + (p.version || '?') + (p.previous && p.previous.length ? '（可回滚）' : '');
      }).join('、')) : '没有本地安装的第三方插件包记录。';
    }).catch(function () {});
  }

  function loadPluginSettings() {
    var box = byId('pluginSettingsBox');
    if (!box || !state.localAdmin) return;
    api('/api/plugin-settings', { timeout: 6000 }).then(function (data) {
      if (!data || !Array.isArray(data.plugins)) return;
      while (box.firstChild) box.removeChild(box.firstChild);
      if (!data.plugins.length) {
        box.appendChild(node('div', 'hint', '当前没有插件声明 settings。'));
        return;
      }
      data.plugins.forEach(function (plugin) {
        var wrap = node('div', 'plugin-settings-item');
        wrap.appendChild(node('strong', '', (plugin.name || plugin.id) + '（' + plugin.id + '）'));
        var inputs = {};
        (plugin.schema || []).forEach(function (field) {
          var line = node('div', 'ps-field');
          var label = node('label', '', field.label || field.id);
          line.appendChild(label);
          var input;
          if (field.type === 'boolean') {
            input = node('input'); input.type = 'checkbox'; input.checked = !!plugin.values[field.id];
          } else if (field.type === 'select') {
            input = node('select');
            (field.options || []).forEach(function (opt) {
              var o = node('option', '', opt.label || opt.value); o.value = opt.value; input.appendChild(o);
            });
            input.value = plugin.values[field.id] != null ? String(plugin.values[field.id]) : '';
          } else if (field.type === 'text') {
            input = node('textarea'); input.rows = 3; input.value = plugin.values[field.id] != null ? String(plugin.values[field.id]) : '';
          } else {
            input = node('input');
            input.type = field.type === 'number' || field.type === 'port' ? 'number' : 'text';
            if (field.type === 'number' || field.type === 'port') {
              if (field.min != null) input.min = field.min;
              if (field.max != null) input.max = field.max;
              if (field.step != null) input.step = field.step;
            }
            input.value = plugin.values[field.id] != null ? String(plugin.values[field.id]) : '';
          }
          line.appendChild(input);
          if (field.description) line.appendChild(node('div', 'hint', field.description));
          if (field.warning) line.appendChild(node('div', 'ps-warning', field.warning));
          inputs[field.id] = { input: input, field: field };
          wrap.appendChild(line);
        });
        var save = node('button', 'primary', '保存设置'); save.type = 'button';
        save.onclick = async function () {
          save.disabled = true;
          var values = {};
          Object.keys(inputs).forEach(function (key) {
            var entry = inputs[key], field = entry.field, input = entry.input;
            if (field.type === 'boolean') values[key] = !!input.checked;
            else if (field.type === 'number' || field.type === 'port') {
              var num = Number(input.value);
              values[key] = (field.integer || field.type === 'port') ? Math.trunc(num) : num;
            } else values[key] = input.value;
          });
          try {
            await api('/api/plugin-settings', { method: 'POST', body: JSON.stringify({ id: plugin.id, values: values }) });
            toast('已保存 ' + (plugin.name || plugin.id) + ' 的设置');
          } catch (e) { toast(e && e.message ? e.message : String(e)); }
          finally { save.disabled = false; }
        };
        wrap.appendChild(save);
        box.appendChild(wrap);
      });
    }).catch(function (e) {
      box.textContent = '读取插件设置失败：' + (e && e.message ? e.message : String(e));
    });
  }

  function bindPackageInstall() {
    var btn = byId('pluginPackageInstall');
    var fileInput = byId('pluginPackageFile');
    if (!btn || !fileInput) return;
    btn.onclick = function () {
      var file = fileInput.files && fileInput.files[0];
      if (!file) { toast('请选择 .zip 插件包'); return; }
      if (!window.confirm('安装本地插件包「' + file.name + '」？仅安装通过清单校验的新插件，不会覆盖内置插件。')) return;
      btn.disabled = true;
      var reader = new FileReader();
      reader.onload = async function () {
        try {
          var text = String(reader.result || '');
          var b64 = text.indexOf(',') >= 0 ? text.split(',')[1] : '';
          var res = await api('/api/plugins/install-local', { method: 'POST', body: JSON.stringify({ archive_base64: b64, confirm: true }) });
          toast('已安装插件 ' + res.id + ' v' + res.version + (res.loaded === false ? '（保持关闭）' : ''));
          fileInput.value = '';
          await refreshAfterChange();
          loadPluginSettings();
        } catch (e) { toast(e && e.message ? e.message : String(e)); }
        finally { btn.disabled = false; }
      };
      reader.onerror = function () { toast('读取文件失败'); btn.disabled = false; };
      reader.readAsDataURL(file);
    };
  }

  function bind() {
    var refreshBtn = byId('pluginManageRefresh');
    if (refreshBtn) refreshBtn.onclick = function () { load(); };
    var filter = byId('pluginManageFilter');
    if (filter) filter.oninput = function () { state.filter = filter.value || ''; render(); };
    var logRefresh = byId('pluginLogRefresh');
    if (logRefresh) logRefresh.onclick = function () { refreshPluginLogs(); };
    var logFilter = byId('pluginLogFilter');
    if (logFilter) logFilter.onchange = function () { refreshPluginLogs(); };
    var logClear = byId('pluginLogClear');
    if (logClear) logClear.onclick = async function () {
      if (!window.confirm('清空插件日志？')) return;
      try {
        var f = byId('pluginLogFilter');
        await api('/api/plugins/logs/clear', { method: 'POST', body: JSON.stringify(f && f.value ? { plugin: f.value } : {}) });
        refreshPluginLogs();
      } catch (e) { toast(e && e.message ? e.message : String(e)); }
    };
    bindPackageInstall();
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
