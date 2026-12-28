(function () {
  'use strict';

  var activeTaskId = null;
  var pollTimer = null;
  var currentScan = null;
  var workflowRefs = new Map();
  var mappingRevision = 0;

  function byId(id) {
    return document.getElementById(id);
  }

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showNotice(message, isError) {
    var node = byId('notice');
    node.textContent = message ? String(message) : '';
    node.className = isError ? 'notice error' : 'notice';
    node.hidden = !message;
  }

  function errorText(err) {
    var msg = err && err.message ? err.message : String(err);
    if (err && err.hint) msg += '（' + err.hint + '）';
    return msg;
  }

  async function api(path, opts) {
    opts = opts || {};
    var method = opts.method || 'GET';
    var body = opts.body;
    var headers = {};
    if (body !== undefined && body !== null) headers['Content-Type'] = 'application/json';
    var res = await fetch('/api/node_manager/' + path, {
      method: method,
      credentials: 'same-origin',
      headers: headers,
      body: (body !== undefined && body !== null) ? JSON.stringify(body) : undefined
    });
    var payload = null;
    try {
      payload = await res.json();
    } catch (e) {
      throw new Error('服务器返回无法解析（HTTP ' + res.status + '）');
    }
    if (!res.ok || !payload || payload.ok !== true) {
      var err = payload && payload.error ? payload.error : null;
      var info = new Error(err && err.message ? err.message : '请求失败（HTTP ' + res.status + '）');
      if (err) {
        info.hint = err.hint || '';
        info.code = err.code || '';
      }
      throw info;
    }
    return payload.data;
  }

  function setBadge(node, text, kind) {
    if (!node) return;
    node.textContent = text;
    node.className = 'badge' + (kind ? ' ' + kind : '');
  }

  function shortCommit(value) {
    if (!value) return '—';
    return String(value).slice(0, 12);
  }

  function renderNode(node) {
    var box = make('article', 'node');
    var head = make('div', 'node-head');
    head.appendChild(make('span', 'node-name', node.name));
    var stateBadge = make('span', 'badge');
    setBadge(stateBadge, node.enabled ? '已启用' : '已停用', node.enabled ? 'ok' : 'warn');
    head.appendChild(stateBadge);
    if (node.is_git) head.appendChild(make('span', 'badge', 'git'));
    if (node.has_requirements) head.appendChild(make('span', 'badge', 'requirements'));
    if (node.shallow) head.appendChild(make('span', 'badge warn', '浅克隆'));
    box.appendChild(head);

    var meta = make('div', 'node-meta');
    if (node.is_git) {
      meta.appendChild(make('span', '', '提交 ' + shortCommit(node.commit)));
      meta.appendChild(make('span', '', '分支 ' + (node.branch || '—')));
      meta.appendChild(make('span', '', '远程 ' + (node.remote || '未配置')));
      meta.appendChild(make('span', '', '本地修改 ' + (node.dirty ? node.dirty_count + ' 项' : '无')));
    } else {
      meta.appendChild(make('span', '', '非 git 目录'));
    }
    meta.appendChild(make('span', '', '依赖文件 ' + (node.has_requirements ? '存在' : '无')));
    box.appendChild(meta);

    if (node.error) box.appendChild(make('p', 'node-error', 'Git 信息读取提示：' + node.error));

    var actions = make('div', 'node-actions');
    var confirmLabel = make('label', 'check');
    var confirmBox = document.createElement('input');
    confirmBox.type = 'checkbox';
    confirmLabel.appendChild(confirmBox);
    confirmLabel.appendChild(make('span', '', '确认本行操作'));
    actions.appendChild(confirmLabel);

    var toggleBtn = make('button', '', node.enabled ? '停用' : '启用');
    toggleBtn.type = 'button';
    toggleBtn.addEventListener('click', function () { toggleNode(node, confirmBox); });
    actions.appendChild(toggleBtn);

    if (node.is_git) {
      var updateBtn = make('button', '', '更新');
      updateBtn.type = 'button';
      updateBtn.addEventListener('click', function () { updateNode(node, confirmBox); });
      actions.appendChild(updateBtn);
    }
    if (node.has_requirements) {
      var retryBtn = make('button', '', '重试依赖');
      retryBtn.type = 'button';
      retryBtn.addEventListener('click', function () { retryNodeDeps(node, confirmBox); });
      actions.appendChild(retryBtn);
    }
    var removeBtn = make('button', 'danger', '卸载');
    removeBtn.type = 'button';
    removeBtn.addEventListener('click', function () { removeNode(node, confirmBox); });
    actions.appendChild(removeBtn);
    box.appendChild(actions);
    return box;
  }

  function renderScan(scan) {
    currentScan = scan || {};
    var paths = byId('paths');
    if (scan && scan.exists) {
      paths.textContent = 'ComfyUI：' + scan.comfy_dir + ' ｜ custom_nodes：' + scan.custom_nodes_dir;
    } else {
      paths.textContent = '扫描不可用：' + ((scan && scan.reason) || '未配置 comfy_dir');
    }
    var list = byId('nodeList');
    clear(list);
    var nodes = (scan && scan.nodes) || [];
    var enabled = 0;
    var gitCount = 0;
    var dirtyCount = 0;
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].enabled) enabled += 1;
      if (nodes[i].is_git) gitCount += 1;
      if (nodes[i].dirty) dirtyCount += 1;
      list.appendChild(renderNode(nodes[i]));
    }
    byId('listSummary').textContent = '共 ' + nodes.length + ' 个节点（启用 ' + enabled +
      '，git ' + gitCount + '，本地有修改 ' + dirtyCount + '）';
    if (nodes.length === 0) {
      list.appendChild(make('p', 'muted', scan && scan.exists ? 'custom_nodes 下没有直接子目录节点。' : '无法读取节点列表。'));
    }
  }

  function renderStartup(startup) {
    var summary = byId('startupSummary');
    var box = byId('startupResult');
    clear(box);
    if (!startup) {
      summary.textContent = '暂无启动诊断信息。';
      return;
    }
    var failed = startup.failed || [];
    var missing = startup.missing_modules || [];
    summary.textContent = '日志：' + (startup.log_name || '无') + ' ｜ 行数 ' + (startup.line_count || 0) +
      ' ｜ 导入失败 ' + failed.length + ' 条 ｜ 缺失模块 ' + missing.length + ' 条';
    if (startup.log_error) box.appendChild(make('p', 'node-error', '读取日志失败：' + startup.log_error));
    if (startup.scan_error) box.appendChild(make('p', 'muted', '节点扫描提示：' + startup.scan_error));

    var fHead = make('h3', '', '导入失败的节点');
    box.appendChild(fHead);
    if (failed.length === 0) {
      box.appendChild(make('p', 'muted', '启动日志中没有明确的导入失败记录。'));
    } else {
      var fList = make('ul');
      for (var i = 0; i < failed.length; i += 1) {
        var item = failed[i];
        var matched = item.node ? '（匹配节点：' + item.node + (item.enabled === false ? '，已停用' : '') + '）' : '';
        fList.appendChild(make('li', '', item.name + '：' + (item.reason || '导入失败') + matched));
      }
      box.appendChild(fList);
    }

    var mHead = make('h3', '', '缺失的 Python 模块');
    box.appendChild(mHead);
    if (missing.length === 0) {
      box.appendChild(make('p', 'muted', '启动日志中没有 ModuleNotFoundError 记录。'));
    } else {
      var mList = make('ul');
      for (var j = 0; j < missing.length; j += 1) {
        mList.appendChild(make('li', '', missing[j].module));
      }
      box.appendChild(mList);
    }
  }

  function applyStatus(data) {
    var scan = data.scan || {};
    renderScan(scan);
    renderStartup(data.startup);
    if (data.comfy_running) {
      setBadge(byId('comfyBadge'), 'ComfyUI 运行中（更新/回滚前请先停止）', 'warn');
    } else {
      setBadge(byId('comfyBadge'), 'ComfyUI 未运行', 'ok');
    }
    var settings = data.settings || {};
    var depthInput = byId('nodeDepth');
    if (depthInput && settings.default_depth !== undefined && settings.default_depth !== null) {
      depthInput.placeholder = '默认 ' + settings.default_depth + '（0 完整历史）';
    }
  }

  async function refreshStatus() {
    try {
      var data = await api('status');
      applyStatus(data);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  function renderUpdates(data) {
    var box = byId('updatesResult');
    clear(box);
    box.hidden = false;
    box.appendChild(make('h3', '', '更新检查结果'));
    if (!data) {
      box.appendChild(make('p', 'muted', '没有结果。'));
      return;
    }
    if (data.error) box.appendChild(make('p', 'node-error', data.error));
    var items = data.items || [];
    if (items.length === 0) {
      box.appendChild(make('p', 'muted', '没有可检查的 git 节点。'));
      return;
    }
    var list = make('ul');
    for (var i = 0; i < items.length; i += 1) {
      var item = items[i];
      var line = item.name + '：';
      if (item.error) {
        line += '错误 — ' + item.error;
      } else if (item.behind === 0) {
        line += '已是最新';
      } else {
        line += '落后 ' + item.behind + ' 个提交';
      }
      if (item.dirty) line += '（本地有修改，更新会被拒绝）';
      var li = make('li', '', line);
      var commits = item.commits || [];
      if (commits.length > 0) {
        var sub = make('ul');
        for (var j = 0; j < commits.length; j += 1) {
          sub.appendChild(make('li', 'kv', commits[j]));
        }
        li.appendChild(sub);
      }
      list.appendChild(li);
    }
    box.appendChild(list);
  }

  function renderDeps(data) {
    var box = byId('depsResult');
    clear(box);
    box.hidden = false;
    box.appendChild(make('h3', '', '依赖静态扫描'));
    if (!data) {
      box.appendChild(make('p', 'muted', '没有结果。'));
      return;
    }
    var envLine = data.installed ? '已读取当前环境包版本' : '未能读取当前环境包版本，仅做静态声明检查';
    if (data.environment_error) envLine += '：' + data.environment_error;
    if (data.error) envLine += '；' + data.error;
    box.appendChild(make('p', 'kv', envLine));

    var conflicts = data.conflicts || [];
    if (conflicts.length > 0) {
      box.appendChild(make('h3', '', '版本冲突'));
      var cList = make('ul');
      for (var c = 0; c < conflicts.length; c += 1) {
        cList.appendChild(make('li', 'node-error', conflicts[c].message || conflicts[c].package));
      }
      box.appendChild(cList);
    }

    var nodes = data.nodes || [];
    if (nodes.length === 0) {
      box.appendChild(make('p', 'muted', '没有启用且带 requirements.txt 的节点。'));
      return;
    }
    for (var i = 0; i < nodes.length; i += 1) {
      var node = nodes[i];
      box.appendChild(make('h3', '', node.name));
      if (node.error) box.appendChild(make('p', 'node-error', node.error));
      var reqs = node.requirements || [];
      if (reqs.length === 0) {
        box.appendChild(make('p', 'muted', '没有可解析的依赖声明。'));
      } else {
        var list = make('ul');
        for (var j = 0; j < reqs.length; j += 1) {
          var req = reqs[j];
          var state = '';
          if (req.ok === true) state = '（满足）';
          else if (req.ok === false) state = '（不满足/缺失）';
          list.appendChild(make('li', '', req.raw + state));
        }
        box.appendChild(list);
      }
      var missing = node.missing || [];
      if (missing.length > 0) {
        box.appendChild(make('p', 'node-error', '缺失包：' + missing.join(', ')));
      }
    }
  }

  function updateTaskBox(task) {
    byId('taskBox').hidden = false;
    byId('taskTitle').textContent = task.title || '';
    var status = task.status || 'queued';
    var label = status === 'queued' ? '排队中' : status === 'running' ? '执行中' :
      status === 'done' ? '已完成' : status === 'cancelled' ? '已取消' : status === 'failed' ? '失败' : status;
    var result = task.result || {};
    var depsFailed = result.deps_status === 'failed';
    var snapshotFailed = result.snapshot && result.snapshot.ok === false;
    if (depsFailed || snapshotFailed) {
      setBadge(byId('taskStatus'), depsFailed ? '依赖失败' : '快照失败', 'warn');
    } else {
      setBadge(byId('taskStatus'), label, status === 'done' ? 'ok' : status === 'failed' ? 'bad' : status === 'running' ? 'warn' : '');
    }
    var progress = typeof task.progress === 'number' ? task.progress : 0;
    byId('taskProgress').value = progress;
    var detail = task.detail || '';
    if (task.error) detail = '错误：' + task.error + (detail ? ' ｜ ' + detail : '');
    if (depsFailed) detail = (result.deps_error || '依赖安装失败') + '。请在节点列表勾选确认后重试依赖。';
    if (snapshotFailed) detail += ' ｜ 未取得有效快照';
    if (result.snapshot && result.snapshot.result) detail += ' ｜ 快照 ' + result.snapshot.result.id;
    byId('taskDetail').textContent = detail;
    byId('taskCancel').hidden = !(task.cancellable && (status === 'queued' || status === 'running'));
  }

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  async function pollTask() {
    pollTimer = null;
    if (!activeTaskId) return;
    var wanted = activeTaskId;
    try {
      var res = await fetch('/api/tasks?limit=20&plugin=node_manager&include_done=1', {
        credentials: 'same-origin'
      });
      var payload = await res.json();
      if (!payload || payload.ok !== true) throw new Error('无法读取任务状态');
      var rows = (payload.data && payload.data.tasks) || [];
      var task = null;
      for (var i = 0; i < rows.length; i += 1) {
        if (rows[i].id === wanted) { task = rows[i]; break; }
      }
      if (!task) {
        throw new Error('任务已不在最近任务列表中，请刷新状态确认结果');
      }
      updateTaskBox(task);
      if (task.status === 'done' || task.status === 'failed' || task.status === 'cancelled') {
        activeTaskId = null;
        stopPolling();
        if (task.status === 'failed') {
          showNotice('任务失败：' + (task.title || '') + ' — ' + (task.error || '未知错误'), true);
        } else if (task.status === 'cancelled') {
          showNotice('任务已取消：' + (task.title || ''));
        } else {
          if (task.result && task.result.deps_status === 'failed') {
            showNotice('源码已保留，依赖未通过。请查看任务详情并重试依赖。', true);
          } else if (task.meta && ['install', 'retry_deps', 'update', 'rollback'].includes(task.meta.action)) {
            showNotice('操作已结束。请重启 ComfyUI，在缺失节点映射中复检注册状态。');
          } else {
            showNotice('任务完成：' + (task.title || ''));
          }
          if (task.meta && task.meta.action === 'check_updates' && task.result) {
            renderUpdates(task.result);
          }
        }
        await refreshStatus();
        return;
      }
      pollTimer = setTimeout(pollTask, 1200);
    } catch (err) {
      activeTaskId = null;
      stopPolling();
      showNotice(errorText(err), true);
      await refreshStatus();
    }
  }

  function trackTask(task) {
    if (!task || !task.id) {
      showNotice('任务创建失败：未返回任务编号', true);
      return;
    }
    stopPolling();
    activeTaskId = task.id;
    updateTaskBox(task);
    pollTimer = setTimeout(pollTask, 600);
  }

  async function cancelActiveTask() {
    if (!activeTaskId) return;
    try {
      var res = await fetch('/api/tasks', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'cancel', id: activeTaskId })
      });
      var payload = await res.json();
      if (!res.ok || !payload || payload.ok !== true) {
        throw new Error((payload && payload.error && payload.error.message) || '取消任务失败');
      }
      showNotice('已请求取消任务');
      if (activeTaskId) pollTimer = setTimeout(pollTask, 500);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  function requireConfirm(checkbox, message) {
    if (checkbox && checkbox.checked === true) return true;
    showNotice(message || '请先勾选确认复选框再执行写操作。', true);
    return false;
  }

  async function toggleNode(node, checkbox) {
    if (!requireConfirm(checkbox, '请勾选本行“确认本行操作”后再启用/停用。')) return;
    try {
      var result = await api('toggle', {
        method: 'POST',
        body: { name: node.name, enabled: !node.enabled, confirm: true }
      });
      showNotice((result.enabled ? '已启用：' : '已停用：') + result.name + '（磁盘目录名 ' + result.name_on_disk + '）');
      await refreshStatus();
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function updateNode(node, checkbox) {
    if (!requireConfirm(checkbox, '请勾选本行“确认本行操作”后再更新。')) return;
    try {
      var task = await api('update', { method: 'POST', body: { name: node.name, confirm: true } });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function removeNode(node, checkbox) {
    if (!requireConfirm(checkbox, '请勾选本行“确认本行操作”后再卸载。')) return;
    try {
      var result = await api('remove', { method: 'POST', body: { name: node.name, confirm: true } });
      showNotice('已卸载并归档：' + result.name + ' → ' + result.archive);
      await refreshStatus();
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function retryNodeDeps(node, checkbox) {
    if (!requireConfirm(checkbox, '请勾选本行“确认本行操作”后再重试依赖。')) return;
    try {
      var task = await api('retry-deps', { method: 'POST', body: { name: node.name, confirm: true } });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function onInstallSubmit(event) {
    event.preventDefault();
    if (!requireConfirm(byId('installConfirm'), '请勾选“我确认安装到 custom_nodes”后再提交。')) return;
    var repo = byId('repoUrl').value.trim();
    if (!repo) {
      showNotice('请填写仓库地址。', true);
      return;
    }
    var body = { repo_url: repo, confirm: true };
    var name = byId('nodeName').value.trim();
    var branch = byId('nodeBranch').value.trim();
    var tag = byId('nodeTag').value.trim();
    var depthText = byId('nodeDepth').value.trim();
    if (name) body.name = name;
    if (branch) body.branch = branch;
    if (tag) body.tag = tag;
    if (depthText !== '') {
      var depth = Number(depthText);
      if (!Number.isInteger(depth) || depth < 0 || depth > 10000) {
        showNotice('克隆深度必须是 0..10000 的整数。', true);
        return;
      }
      body.depth = depth;
    }
    try {
      var task = await api('install', { method: 'POST', body: body });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function onRollbackSubmit(event) {
    event.preventDefault();
    if (!requireConfirm(byId('rollbackConfirm'), '请勾选“我确认执行回滚”后再提交。')) return;
    var name = byId('rollbackName').value.trim();
    if (!name) {
      showNotice('请填写节点名。', true);
      return;
    }
    var body = {
      name: name,
      allow_overwrite_local: byId('rollbackOverwrite').checked === true,
      confirm: true
    };
    var commit = byId('rollbackCommit').value.trim();
    if (commit) body.commit = commit;
    try {
      var task = await api('rollback', { method: 'POST', body: body });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function onRetrySubmit(event) {
    event.preventDefault();
    if (!requireConfirm(byId('retryConfirm'), '请勾选“我确认重新安装该节点 requirements.txt”后再提交。')) return;
    var name = byId('retryName').value.trim();
    if (!name) {
      showNotice('请填写节点名。', true);
      return;
    }
    try {
      var task = await api('retry-deps', { method: 'POST', body: { name: name, confirm: true } });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function checkUpdates() {
    try {
      var task = await api('updates', { method: 'POST', body: { names: null } });
      trackTask(task);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  async function scanDeps() {
    try {
      var data = await api('deps/scan', { method: 'POST', body: {} });
      renderDeps(data);
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  function renderMapping(data) {
    var box = byId('missingResult');
    clear(box);
    box.hidden = false;
    var items = (data && data.items) || [];
    if (data.checked) {
      box.appendChild(make('p', '', '已检查 ' + data.checked + ' 类，未注册 ' + items.length + ' 类。'));
      if (!items.length) return;
    }
    if (items.length === 0) {
      box.appendChild(make('p', 'muted', '没有输入节点类名。'));
      return;
    }
    var list = make('ul');
    for (var i = 0; i < items.length; i += 1) {
      var item = items[i];
      var refs = workflowRefs.get(item.class_name);
      var text = item.class_name + (refs ? '（' + refs.join('、') + '）' : '') + ' → ';
      if (item.repo) {
        text += item.repo + '（' + item.confidence + '）';
        if (item.suggested) text += ' 包：' + item.suggested;
      } else {
        text += '未匹配（' + item.confidence + '，不猜测来源）';
      }
      var li = make('li', '', text);
      if (item.repo) {
        var fillBtn = make('button', '', '填入安装表单');
        fillBtn.type = 'button';
        (function (repo) {
          fillBtn.addEventListener('click', function () {
            byId('repoUrl').value = repo;
            byId('installConfirm').checked = false;
            ['nodeName', 'nodeBranch', 'nodeTag'].forEach(function (id) { byId(id).value = ''; });
            showNotice('已填入仓库地址，请在“Git 安装节点”中确认后安装。');
            byId('repoUrl').scrollIntoView({ block: 'center' });
          });
        })(item.repo);
        li.appendChild(document.createTextNode(' '));
        li.appendChild(fillBtn);
      }
      list.appendChild(li);
    }
    box.appendChild(list);
  }

  function workflowClasses(raw) {
    var graph = raw && (raw.prompt || raw.workflow || raw);
    if (!graph || typeof graph !== 'object' || Array.isArray(graph)) throw new Error('不是工作流 JSON');
    var refs = new Map();
    var skipped = 0;
    function add(type, id) {
      if (typeof type !== 'string' || !type.trim()) throw new Error('节点缺少类名');
      if (!refs.has(type)) refs.set(type, []);
      refs.get(type).push('#' + String(id).slice(0, 64));
    }
    if (Array.isArray(graph.nodes)) {
      var groups = new Map(((graph.definitions || {}).subgraphs || []).map(function (sub) { return [sub.id, sub]; }));
      var visited = new Set();
      function visit(nodes, prefix) {
        nodes.forEach(function (node) {
          if (node.mode === 2 || node.mode === 4 || ['Reroute', 'Note', 'MarkdownNote', 'PrimitiveNode'].includes(node.type)) {
            skipped += 1;
          } else if (groups.has(node.type)) {
            if (visited.has(node.type)) return;
            visited.add(node.type);
            visit(groups.get(node.type).nodes, prefix + node.id + '/');
          } else {
            add(node.type, prefix + node.id);
          }
        });
      }
      visit(graph.nodes, '');
    } else {
      Object.entries(graph).forEach(function (pair) {
        if (pair[1] && typeof pair[1].class_type === 'string') add(pair[1].class_type, pair[0]);
      });
    }
    if (!refs.size) throw new Error('没有找到可检查的工作流节点');
    if (refs.size > 128) throw new Error('工作流超过 128 个类，请分批手填检查');
    return { refs: refs, skipped: skipped };
  }

  function resetMapping() {
    mappingRevision += 1;
    workflowRefs.clear();
    byId('missingResult').hidden = true;
    byId('workflowSummary').textContent = '按输入类名检查；每行一个或用逗号分隔。';
  }

  async function loadWorkflow(event) {
    var file = event.target.files[0];
    if (!file) return;
    event.target.value = '';
    resetMapping();
    byId('missingInput').value = '';
    var revision = mappingRevision;
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error('工作流 JSON 不得超过 8 MiB');
      var text = await file.text();
      if (revision !== mappingRevision) return;
      var parsed = workflowClasses(JSON.parse(text));
      workflowRefs = parsed.refs;
      byId('missingInput').value = Array.from(workflowRefs.keys()).join('\n');
      byId('workflowSummary').textContent = '提取 ' + workflowRefs.size + ' 类，跳过 ' + parsed.skipped + ' 个停用、旁路或画布节点。';
      await mapMissing(true);
    } catch (err) {
      if (revision === mappingRevision) showNotice(err instanceof SyntaxError ? '工作流 JSON 解析失败' : errorText(err), true);
    }
  }

  async function mapMissing(check) {
    var revision = ++mappingRevision;
    byId('missingResult').hidden = true;
    var raw = byId('missingInput').value || '';
    var names = workflowRefs.size ? Array.from(workflowRefs.keys()) :
      raw.split(/[\r\n,，;；]+/).map(function (x) { return x.trim(); }).filter(Boolean);
    if (names.length === 0) {
      showNotice('请输入至少一个缺失节点类名。', true);
      return;
    }
    try {
      showNotice(check ? '正在查询当前 ComfyUI 注册表…' : '正在匹配来源…');
      var data = await api(check ? 'missing/check' : 'missing/map', { method: 'POST', body: { class_names: names } });
      if (revision !== mappingRevision) return;
      showNotice('');
      renderMapping(data);
    } catch (err) {
      if (revision === mappingRevision) showNotice((check ? '未完成复检：' : '') + errorText(err), true);
    }
  }

  async function refreshCatalog() {
    try {
      var data = await api('catalog');
      var text = '本地目录：' + (data.count || 0) + ' 个节点类';
      if (data.updated_at) text += '，更新于 ' + data.updated_at;
      if (data.error) text += '（' + data.error + '）';
      byId('catalogSummary').textContent = text;
    } catch (err) {
      byId('catalogSummary').textContent = '读取目录失败：' + errorText(err);
    }
  }

  async function importCatalog() {
    if (!requireConfirm(byId('catalogConfirm'), '请勾选“我确认导入并替换本地节点目录”后再导入。')) return;
    var raw = byId('catalogInput').value;
    if (!raw || !raw.trim()) {
      showNotice('请粘贴目录 JSON 内容。', true);
      return;
    }
    try {
      var result = await api('catalog/import', {
        method: 'POST',
        body: { raw_text: raw, confirm: true }
      });
      showNotice('已导入节点目录：' + result.count + ' 个节点类');
      await refreshCatalog();
    } catch (err) {
      showNotice(errorText(err), true);
    }
  }

  function init() {
    byId('refreshBtn').addEventListener('click', refreshStatus);
    byId('updatesBtn').addEventListener('click', checkUpdates);
    byId('depsBtn').addEventListener('click', scanDeps);
    byId('installForm').addEventListener('submit', onInstallSubmit);
    byId('rollbackForm').addEventListener('submit', onRollbackSubmit);
    byId('retryForm').addEventListener('submit', onRetrySubmit);
    byId('workflowFile').addEventListener('change', loadWorkflow);
    byId('missingInput').addEventListener('input', resetMapping);
    byId('checkBtn').addEventListener('click', function () { mapMissing(true); });
    byId('mapBtn').addEventListener('click', function () { mapMissing(false); });
    byId('catalogImportBtn').addEventListener('click', importCatalog);
    byId('taskCancel').addEventListener('click', cancelActiveTask);
    refreshStatus();
    refreshCatalog();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
