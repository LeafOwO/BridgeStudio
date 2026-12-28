(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = {
    selectedPython: '',
    pollTimer: null,
    watchers: new Map(),
    toastTimer: null,
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function setStatus(text) {
    const line = $('statusLine');
    if (line) line.textContent = String(text || '');
  }

  function showNotice(text) {
    const box = $('notice');
    if (!box) return;
    if (!text) {
      box.hidden = true;
      box.textContent = '';
      return;
    }
    box.textContent = String(text);
    box.hidden = false;
  }

  function showToast(text, bad) {
    const box = $('toast');
    if (!box) return;
    box.textContent = String(text || '');
    box.classList.toggle('bad', !!bad);
    box.hidden = false;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { box.hidden = true; }, bad ? 6500 : 3200);
  }

  function showError(error) {
    const parts = [];
    if (error && error.message) parts.push(error.message);
    else parts.push(String(error || '操作失败'));
    if (error && error.code) parts.push('[' + error.code + ']');
    if (error && error.hint) parts.push('建议：' + error.hint);
    const text = parts.join(' ');
    showNotice(text);
    showToast(parts[0], true);
  }

  async function call(path, options) {
    const opts = options || {};
    const init = { method: opts.method || 'GET', credentials: 'same-origin', headers: {} };
    if (init.method === 'POST') {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body || {});
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      const error = new Error('无法连接本地面板服务，请确认 Bridge Studio 仍在运行。');
      error.code = 'network_error';
      throw error;
    }
    let payload = null;
    try {
      payload = await res.json();
    } catch (err) {
      payload = null;
    }
    if (!res.ok || !payload || payload.ok !== true) {
      const info = (payload && payload.error) || {};
      const error = new Error(info.message || ('请求失败（HTTP ' + res.status + '）'));
      error.code = info.code || '';
      error.hint = info.hint || '';
      error.status = res.status;
      throw error;
    }
    return payload.data;
  }

  async function copyText(text) {
    const value = String(text || '');
    if (!value) {
      showToast('没有可复制的内容', true);
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(value);
        showToast('已复制：' + value);
        return;
      }
    } catch (err) {
      // 剪贴板 API 不可用时退回选中复制
    }
    const temp = el('textarea');
    temp.value = value;
    temp.setAttribute('readonly', 'readonly');
    temp.className = 'mono';
    document.body.appendChild(temp);
    temp.select();
    try {
      document.execCommand('copy');
      showToast('已复制：' + value);
    } catch (err) {
      showNotice('复制失败，请手动选择文本：' + value);
    }
    temp.remove();
  }

  function splitList(text) {
    return String(text || '')
      .split(/\n|，|,(?![^\[\]\n]*\])(?!\s*[<>=!~])/)
      .map((item) => item.trim())
      .filter((item) => item.length > 0);
  }

  function statusText(status) {
    return ({ ok: '正常', warning: '注意', error: '错误', info: '提示' })[status] || String(status || '');
  }

  function badge(text, cls) {
    return el('span', 'badge ' + (cls || ''), text);
  }

  function formatTime(seconds) {
    if (!seconds) return '未知时间';
    const date = new Date(Number(seconds) * 1000);
    if (Number.isNaN(date.getTime())) return '未知时间';
    return date.toLocaleString();
  }

  function taskStatusClass(status) {
    if (status === 'done') return 'ok';
    if (status === 'failed') return 'error';
    if (status === 'cancelled') return 'warning';
    return 'info';
  }

  function shortCommit(value) {
    const text = String(value || '');
    return text ? text.slice(0, 12) : '—';
  }

  // ---------- 首次体检 ----------

  function renderHealth(data) {
    const box = $('healthResult');
    clear(box);
    const items = (data && data.items) || [];
    if (!items.length) {
      box.appendChild(el('div', 'item muted', '暂无体检项。'));
      return;
    }
    for (const item of items) {
      const row = el('div', 'item');
      const head = el('div', 'item-head');
      head.appendChild(el('span', 'item-title', item.label || item.id || '检查项'));
      head.appendChild(badge(statusText(item.status), item.status));
      row.appendChild(head);
      row.appendChild(el('div', 'item-body', item.message || ''));
      if (item.action) {
        const action = el('div', 'item-body muted', '下一步：' + item.action);
        row.appendChild(action);
      }
      box.appendChild(row);
    }
  }

  async function loadHealth() {
    setStatus('正在运行首次体检…');
    showNotice('');
    try {
      const net = $('healthNetwork').checked ? '1' : '0';
      const data = await call('/api/env_manager/health?include_network=' + net);
      renderHealth(data);
      setStatus('体检完成：' + (data.ok ? '没有阻断问题' : '存在需要处理的问题'));
    } catch (error) {
      setStatus('体检失败');
      showError(error);
    }
  }

  // ---------- 环境体检 ----------

  function populatePythonSelect(pythons, selectedPath) {
    const select = $('pythonSel');
    clear(select);
    let matched = false;
    for (const item of pythons || []) {
      const opt = document.createElement('option');
      opt.value = item.path;
      const prefix = item.exists ? '' : '[缺失] ';
      const source = item.source ? item.source + ' · ' : '';
      opt.textContent = prefix + source + item.path;
      opt.disabled = !item.exists;
      if (item.path === selectedPath) {
        opt.selected = true;
        matched = true;
      }
      select.appendChild(opt);
    }
    if (!matched && select.options.length) {
      for (const opt of select.options) {
        if (!opt.disabled) {
          opt.selected = true;
          break;
        }
      }
    }
    state.selectedPython = select.value || '';
  }

  function renderInspect(data) {
    const env = (data && data.inspect) || {};
    const summary = $('inspectResult');
    clear(summary);
    const python = env.python || {};
    const lines = [];
    lines.push('Python：' + (python.ok ? (python.version || '未知版本') : '未就绪') +
      (python.path ? '（' + python.path + '）' : '') +
      (python.source ? ' 来源：' + python.source : '') +
      (python.error ? ' 错误：' + python.error : ''));
    const comfy = env.comfy_dir || {};
    lines.push('ComfyUI 目录：' + (comfy.configured ? (comfy.exists ? '存在 ' : '不存在 ') + (comfy.path || '') : '未配置'));
    const req = env.requirements || {};
    if (req.exists) {
      lines.push('requirements.txt：解析 ' + (req.count || 0) + ' 条，跳过 ' + (req.skipped || 0) + ' 条；缺失 ' +
        ((env.missing_packages || []).length) + ' 个，版本不符 ' + ((env.mismatched_packages || []).length) + ' 个');
    } else {
      lines.push('requirements.txt：' + (req.error ? '读取失败（' + req.error + '）' : '未找到或未检查'));
    }
    const packages = env.packages || {};
    lines.push('已安装包：' + (packages.error ? '读取失败（' + packages.error + '）' : String(packages.count || 0) + ' 个'));
    const torch = env.torch || {};
    const torchText = torch.installed
      ? ('已安装 ' + (torch.version || '未知版本') + '，CUDA：' + (torch.cuda === true ? '可用' : (torch.cuda === false ? '不可用' : '未知')) +
        (torch.cuda_version ? '（' + torch.cuda_version + '）' : ''))
      : '未安装';
    lines.push('PyTorch：' + torchText);
    const dev = env.python_dev || {};
    if (python.ok) {
      lines.push('开发文件：Python.h ' + (dev.python_h ? '有' : '缺') + '，libs ' + (dev.libs ? '有' : '缺'));
    }
    const gpu = env.gpu || {};
    const gpuNames = (gpu.gpus || []).map((item) => item.name).filter(Boolean);
    lines.push('GPU：' + (gpu.available ? (gpu.count || 0) + ' 张（' + gpuNames.join('、') + '）' : '未检测到 NVIDIA GPU'));
    for (const line of lines) summary.appendChild(el('div', '', line));

    const issuesBox = $('issueList');
    clear(issuesBox);
    const issues = env.issues || [];
    if (!issues.length) {
      issuesBox.appendChild(el('div', 'item muted', '未发现问题。'));
    } else {
      for (const issue of issues) {
        const row = el('div', 'item');
        const head = el('div', 'item-head');
        head.appendChild(badge(statusText(issue.severity), issue.severity));
        head.appendChild(el('span', 'item-title', issue.code || 'issue'));
        row.appendChild(head);
        row.appendChild(el('div', 'item-body', issue.message || ''));
        if (issue.suggestion) row.appendChild(el('div', 'item-body muted', '建议：' + issue.suggestion));
        issuesBox.appendChild(row);
      }
    }

    const accelBox = $('accelList');
    clear(accelBox);
    const accelerators = (data && data.accelerators) || [];
    if (!accelerators.length) {
      accelBox.appendChild(el('div', 'item muted', '没有加速组件候选。'));
    }
    for (const item of accelerators) {
      const card = el('div', 'item');
      const head = el('div', 'item-head');
      head.appendChild(el('span', 'item-title', item.label || item.id || '组件'));
      head.appendChild(badge(item.installed ? '已安装' : '未安装', item.installed ? 'ok' : 'info'));
      head.appendChild(badge(item.compatible ? '兼容' : '不适用', item.compatible ? 'ok' : 'warning'));
      card.appendChild(head);
      card.appendChild(el('div', 'item-body', item.reason || ''));
      const installArgs = item.install_args || [];
      const suggested = item.suggested_args || [];
      card.appendChild(el('div', 'item-body mono', '安装包：' + (installArgs.length ? installArgs.join(' ') : (item.package || '—'))));
      card.appendChild(el('div', 'item-body mono', '建议启动参数：' + (suggested.length ? suggested.join(' ') : '无需额外参数')));
      const actions = el('div', 'item-actions');
      const copyInstall = el('button', 'quiet', '复制安装包');
      copyInstall.type = 'button';
      copyInstall.addEventListener('click', () => {
        copyText(installArgs.length ? installArgs.join(' ') : (item.package || ''));
      });
      actions.appendChild(copyInstall);
      if (suggested.length) {
        const copyArgs = el('button', 'quiet', '复制建议参数');
        copyArgs.type = 'button';
        copyArgs.addEventListener('click', () => copyText(suggested.join(' ')));
        actions.appendChild(copyArgs);
        if (item.compatible) {
          const applyBtn = el('button', 'primary', '写入启动参数');
          applyBtn.type = 'button';
          applyBtn.addEventListener('click', async () => {
            const text = suggested.join(' ');
            if (!window.confirm('确认写入建议启动参数：' + text + '？\n不会修改启动脚本，只保存到配置。')) return;
            try {
              const result = await call('/api/env_manager/start-args', {
                method: 'POST',
                body: { confirm: true, args: suggested },
              });
              showNotice('');
              showToast('已保存启动参数：' + (result.args || suggested).join(' '));
            } catch (error) {
              showError(error);
            }
          });
          actions.appendChild(applyBtn);
        }
      }
      card.appendChild(actions);
      accelBox.appendChild(card);
    }
  }

  async function loadInspect() {
    setStatus('正在体检 Python 环境…');
    showNotice('');
    try {
      const selected = $('pythonSel').value || state.selectedPython;
      let path = '/api/env_manager/inspect';
      if (selected) path += '?python=' + encodeURIComponent(selected);
      const data = await call(path);
      const env = (data && data.inspect) || {};
      const py = env.python || {};
      populatePythonSelect(data.pythons || [], state.selectedPython || py.path || '');
      renderInspect(data);
      setStatus('环境体检完成：' + (env.ok ? '没有阻断问题' : '存在需要处理的问题'));
    } catch (error) {
      setStatus('环境体检失败');
      showError(error);
    }
  }

  // ---------- 包管理 ----------

  function selectedPythonParam() {
    const value = $('pythonSel').value || state.selectedPython || '';
    return value ? value : undefined;
  }

  async function submitInstall(event) {
    if (event) event.preventDefault();
    showNotice('');
    if (!$('pkgConfirm').checked) {
      showError({ code: 'bad_param', message: '请先勾选“我确认执行该写操作”。' });
      return;
    }
    const specs = splitList($('pkgInput').value);
    const reqPath = $('pkgReqPath').value.trim();
    const body = {
      confirm: true,
      force: $('pkgForce').checked,
      pre: $('pkgPre').checked,
      no_deps: $('pkgNoDeps').checked,
      upgrade: $('pkgUpgrade').checked,
      allow_downgrade: $('pkgAllowDowngrade').checked,
    };
    const python = selectedPythonParam();
    if (python) body.python = python;
    const index = $('pkgIndex').value.trim();
    if (index) body.index_url = index;
    const proxy = $('pkgProxy').value.trim();
    if (proxy) body.proxy = proxy;
    if (reqPath && specs.length) {
      showError({ code: 'bad_param', message: '包名规格与 requirements.txt 路径只能填写一个。' });
      return;
    }
    if (reqPath) body.requirements_path = reqPath;
    else if (specs.length) body.packages = specs;
    else {
      showError({ code: 'bad_param', message: '请填写包名规格或 requirements.txt 路径。' });
      return;
    }
    try {
      const task = await call('/api/env_manager/packages/install', { method: 'POST', body });
      showToast('已提交安装任务：' + (task.title || task.id || ''));
      trackTask(task, async () => { await loadInspect(); await loadHealth(); await refreshTasks(); });
    } catch (error) {
      showError(error);
    }
  }

  async function submitInstallMissing() {
    showNotice('');
    if (!$('pkgConfirm').checked) {
      showError({ code: 'bad_param', message: '请先勾选“我确认执行该写操作”。' });
      return;
    }
    const body = { confirm: true, action: 'install_missing', allow_downgrade: $('pkgAllowDowngrade').checked };
    const python = selectedPythonParam();
    if (python) body.python = python;
    try {
      const task = await call('/api/env_manager/packages/install', { method: 'POST', body });
      showToast('已提交安装缺失依赖任务：' + (task.id || ''));
      trackTask(task, async () => { await loadInspect(); await loadHealth(); await refreshTasks(); });
    } catch (error) {
      showError(error);
    }
  }

  async function exportRequirements() {
    showNotice('');
    try {
      const body = {};
      const python = selectedPythonParam();
      if (python) body.python = python;
      const data = await call('/api/env_manager/export-requirements', { method: 'POST', body });
      $('reqOut').value = data.requirements || '';
      showToast('已导出 ' + (data.count || 0) + ' 个包');
    } catch (error) {
      showError(error);
    }
  }

  async function submitUninstall() {
    showNotice('');
    if (!$('uninstallConfirm').checked) {
      showError({ code: 'bad_param', message: '请先勾选“确认卸载”。' });
      return;
    }
    const names = splitList($('uninstallNames').value);
    if (!names.length) {
      showError({ code: 'bad_param', message: '请填写要卸载的包名。' });
      return;
    }
    const body = { confirm: true, packages: names };
    const python = selectedPythonParam();
    if (python) body.python = python;
    try {
      const task = await call('/api/env_manager/packages/uninstall', { method: 'POST', body });
      showToast('已提交卸载任务：' + (task.id || ''));
      trackTask(task, async () => { await loadInspect(); await loadHealth(); await refreshTasks(); });
    } catch (error) {
      showError(error);
    }
  }

  // ---------- 快照 ----------

  function renderCompare(data) {
    const box = $('snapCompareResult');
    clear(box);
    if (!data) {
      box.appendChild(el('div', 'muted', '尚未对比。'));
      return;
    }
    const lines = [];
    const comfy = data.comfy || {};
    lines.push('ComfyUI 核心：' + (comfy.changed ? ('已变化（' + shortCommit(comfy.before) + ' -> ' + shortCommit(comfy.after) + '）') : '未变化'));
    const nodes = data.nodes || {};
    if (nodes.error) lines.push('节点清单不可比较：' + nodes.error);
    else {
      lines.push('节点新增：' + ((nodes.added || []).join('、') || '无'));
      lines.push('节点移除：' + ((nodes.removed || []).join('、') || '无'));
      lines.push('节点提交变化：' + ((nodes.changed || []).map((x) => x.name + '（' + shortCommit(x.from) + ' -> ' + shortCommit(x.to) + '）').join('；') || '无'));
    }
    const pkgs = data.packages || {};
    if (!pkgs.error) {
      lines.push('包新增：' + ((pkgs.added || []).join('、') || '无'));
      lines.push('包移除：' + ((pkgs.removed || []).join('、') || '无'));
      lines.push('包版本变化：' + ((pkgs.changed || []).map((x) => x.name + '（' + (x.from || '') + ' -> ' + (x.to || '') + '）').join('；') || '无'));
    }
    if (pkgs.error) lines.push('包对比错误：' + pkgs.error);
    for (const line of lines) box.appendChild(el('div', '', line));
  }

  async function compareSnapshot(id) {
    showNotice('');
    try {
      const data = await call('/api/env_manager/snapshots/compare?id=' + encodeURIComponent(id));
      renderCompare(data);
      const incomplete = data.nodes.error || data.packages.error;
      showToast(incomplete ? '清单不完整，请检查对比结果' : '对比完成：' + (data.has_changes ? '发现变化' : '没有变化'), !!incomplete);
    } catch (error) {
      showError(error);
    }
  }

  const scopeNames = { all: '全部', comfy: '核心', nodes: '节点版本', packages: 'Python 依赖' };

  async function restoreSnapshot(id, scope = 'all') {
    showNotice('');
    const effect = scope === 'all' ? '多余节点会移入恢复目录。' : '仅重试所选部分，不移动多余节点。';
    if (!window.confirm('确认恢复快照 ' + id + '（' + scopeNames[scope] + '）？\n需要先停止 ComfyUI；恢复前会自动创建安全快照。' + effect)) return;
    try {
      const task = await call('/api/env_manager/snapshots/restore', {
        method: 'POST',
        body: { confirm: true, id, scope },
      });
      showToast('已提交恢复任务：' + (task.id || ''));
      trackTask(task, async () => { await loadSnapshots(); await loadInspect(); await loadHealth(); });
    } catch (error) {
      showError(error);
    }
  }

  async function deleteSnapshot(id) {
    showNotice('');
    if (!window.confirm('确认删除快照 ' + id + '？\n快照会移入回收目录，可恢复。')) return;
    try {
      await call('/api/env_manager/snapshots/delete', { method: 'POST', body: { confirm: true, id } });
      showToast('快照已移入回收目录');
      await loadSnapshots();
    } catch (error) {
      showError(error);
    }
  }

  function renderSnapshots(rows) {
    const box = $('snapshotList');
    clear(box);
    if (!rows.length) {
      box.appendChild(el('div', 'item muted', '还没有环境快照；可点击“创建快照”记录当前核心/节点/依赖版本。'));
      return;
    }
    for (const row of rows) {
      const item = el('div', 'item');
      const head = el('div', 'item-head');
      head.appendChild(el('span', 'item-title', row.note || row.id));
      if (row.auto) head.appendChild(badge('自动', 'info'));
      head.appendChild(el('span', 'muted mono', row.id));
      item.appendChild(head);
      const body = '实例：' + row.instance_id + '；时间：' + formatTime(row.created_at) +
        '；核心提交：' + shortCommit(row.comfy_commit) +
        '；节点：' + (row.node_count || 0) + '；包：' + (row.package_count || 0);
      item.appendChild(el('div', 'item-body', body));
      const actions = el('div', 'item-actions');
      const compareBtn = el('button', 'quiet', '对比');
      compareBtn.type = 'button';
      compareBtn.addEventListener('click', () => compareSnapshot(row.id));
      const restoreBtn = el('button', 'primary', '恢复');
      restoreBtn.type = 'button';
      restoreBtn.addEventListener('click', () => restoreSnapshot(row.id));
      const deleteBtn = el('button', 'danger', '删除');
      deleteBtn.type = 'button';
      deleteBtn.addEventListener('click', () => deleteSnapshot(row.id));
      actions.appendChild(compareBtn);
      actions.appendChild(restoreBtn);
      actions.appendChild(deleteBtn);
      item.appendChild(actions);
      box.appendChild(item);
    }
  }

  async function loadSnapshots() {
    try {
      const data = await call('/api/env_manager/snapshots');
      renderSnapshots((data && data.snapshots) || []);
    } catch (error) {
      showError(error);
    }
  }

  async function createSnapshot() {
    showNotice('');
    try {
      const note = $('snapNote').value.trim();
      const snap = await call('/api/env_manager/snapshots/create', { method: 'POST', body: { note } });
      $('snapNote').value = '';
      showToast('快照已创建：' + (snap.id || ''));
      await loadSnapshots();
    } catch (error) {
      showError(error);
    }
  }

  // ---------- 配方 ----------

  async function exportRecipe() {
    showNotice('');
    setStatus('正在导出环境配方…');
    try {
      const data = await call('/api/env_manager/recipe/export', {
        method: 'POST',
        body: {
          include_models: $('recIncludeModels').checked,
          include_hashes: $('recIncludeHashes').checked,
        },
      });
      $('recOut').value = JSON.stringify(data, null, 2);
      setStatus('配方导出完成');
      showToast('配方已导出，可复制 JSON 分享');
    } catch (error) {
      setStatus('配方导出失败');
      showError(error);
    }
  }

  async function importRecipe() {
    showNotice('');
    let parsed;
    try {
      parsed = JSON.parse($('recIn').value);
    } catch (error) {
      showError({ code: 'bad_param', message: '配方不是合法 JSON：' + error.message });
      return;
    }
    if (!$('recConfirm').checked) {
      showError({ code: 'bad_param', message: '请先勾选“确认导入”。' });
      return;
    }
    const body = {
      confirm: true,
      recipe: parsed,
      allow_downgrade: $('recAllowDowngrade').checked,
    };
    try {
      const task = await call('/api/env_manager/recipe/import', { method: 'POST', body });
      $('recResult').textContent = '任务已提交：' + (task.id || '');
      showToast('已提交配方导入任务：' + (task.id || ''));
      trackTask(task, async (row) => {
        const result = row && row.result;
        let summary = '';
        if (result && result.summary) {
          summary = (result.ok ? '完成' : '部分失败') + '：新增节点 ' + (result.summary.created_nodes || 0) +
            '，更新节点 ' + (result.summary.updated_nodes || 0) +
            '，安装包 ' + (result.summary.installed_packages || 0) +
            '，缺少模型 ' + (result.summary.missing_models || 0);
          for (const step of result.steps || []) {
            if (step.status === 'failed' || step.status === 'warning') summary += '\n' + step.label + '：' + step.message;
          }
          if (result.missing_models && result.missing_models.length) {
            summary += '\n缺失模型：' + result.missing_models.map((m) => m.kind + '/' + m.filename).join('、');
          }
        }
        $('recResult').textContent = summary || ('任务状态：' + (row ? row.status : '未知'));
        await loadSnapshots();
        await loadInspect();
        await loadHealth();
      });
    } catch (error) {
      showError(error);
    }
  }

  // ---------- 后台任务 ----------

  function renderTaskResult(item, task) {
    const result = task.result;
    if (!result || !task.meta) return;
    const line = (text) => item.appendChild(el('div', 'item-body', text));
    if (task.meta.action === 'install_packages') {
      const report = result.result || {};
      const verified = report.result || report;
      line('复检通过 ' + (verified.verified_count || 0) + ' 项，跳过 ' + (report.skipped || 0) +
        ' 行；安装前快照：' + (result.snapshot_id || '未创建'));
    }
    if (task.meta.action !== 'restore_snapshot') return;
    line('恢复范围：' + scopeNames[result.scope] + '；安全快照：' + result.safety_snapshot.id);
    line(result.comfy.message + '；' + result.packages.message);
    const nodes = result.nodes;
    line('节点切换 ' + nodes.checked_out.length + '，移入恢复目录 ' + nodes.moved.length + '，缺失 ' + nodes.missing.length);
    if (result.restore_dir) line('恢复目录：' + result.restore_dir);
    if (nodes.missing.length) line('需手动补齐：' + nodes.missing.map((n) => n.name).join('、'));
    for (const failure of nodes.failed) line(failure.name + '：' + failure.message);
    for (const warning of result.warnings) line(warning);
    if (result.log_path) line('恢复日志：' + result.log_path);
    if (!result.retry_scopes.length) return;
    const actions = el('div', 'item-actions');
    for (const scope of result.retry_scopes) {
      const retry = el('button', 'quiet', '重试' + scopeNames[scope]);
      retry.type = 'button';
      retry.addEventListener('click', () => restoreSnapshot(result.snapshot_id, scope));
      actions.appendChild(retry);
    }
    item.appendChild(actions);
  }

  function renderTasks(rows) {
    const box = $('tasksList');
    clear(box);
    if (!rows.length) {
      box.appendChild(el('div', 'item muted', '暂无后台任务。'));
      return;
    }
    for (const task of rows) {
      const item = el('div', 'item');
      const head = el('div', 'item-head');
      head.appendChild(el('span', 'item-title', task.title || task.id));
      const partial = task.result && (task.result.partial || task.result.ok === false);
      head.appendChild(partial ? badge('部分完成，需检查', 'warning') : badge(String(task.status || ''), taskStatusClass(task.status)));
      if (task.progress !== null && task.progress !== undefined) {
        head.appendChild(el('span', 'muted mono', String(task.progress) + '%'));
      }
      item.appendChild(head);
      const detail = task.detail || task.subtitle || '';
      if (detail) item.appendChild(el('div', 'item-body', detail));
      if (task.error) item.appendChild(el('div', 'item-body', '错误：' + task.error));
      renderTaskResult(item, task);
      if (['queued', 'running'].includes(task.status) && task.cancellable) {
        const actions = el('div', 'item-actions');
        const cancelBtn = el('button', 'danger', '取消任务');
        cancelBtn.type = 'button';
        cancelBtn.addEventListener('click', async () => {
          try {
            await call('/api/tasks', { method: 'POST', body: { action: 'cancel', id: task.id } });
            showToast('已请求取消任务');
            refreshTasks();
          } catch (error) {
            showError(error);
          }
        });
        actions.appendChild(cancelBtn);
        item.appendChild(actions);
      }
      box.appendChild(item);
    }
  }

  async function refreshTasks() {
    try {
      const data = await call('/api/tasks?plugin=env_manager&include_done=1&limit=30');
      const rows = (data && data.tasks) || [];
      renderTasks(rows);
      return rows;
    } catch (error) {
      return [];
    }
  }

  function trackTask(task, onDone) {
    if (!task || !task.id) return;
    if (typeof onDone === 'function') state.watchers.set(task.id, onDone);
    if (!state.pollTimer) {
      state.pollTimer = setInterval(pollTasks, 1200);
    }
    pollTasks();
  }

  async function pollTasks() {
    const rows = await refreshTasks();
    for (const [id, callback] of Array.from(state.watchers)) {
      const row = rows.find((item) => item.id === id);
      if (!row) continue;
      if (['done', 'failed', 'cancelled'].includes(row.status)) {
        state.watchers.delete(id);
        if (row.status === 'failed') showError({ code: 'task_failed', message: row.error || '后台任务失败' });
        else if (row.status === 'cancelled') showToast('任务已取消', true);
        else if (row.result && row.result.partial) showToast('部分恢复，请查看任务详情并按需重试', true);
        else if (row.result && row.result.ok === false) showToast('部分操作失败，请检查结果', true);
        else showToast('后台任务完成');
        try { await callback(row); } catch (error) { showError(error); }
      }
    }
    if (!state.watchers.size && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  // ---------- 事件绑定 ----------

  function bind() {
    $('reloadAll').addEventListener('click', async () => {
      showNotice('');
      await Promise.all([loadHealth(), loadInspect(), loadSnapshots(), refreshTasks()]);
    });
    $('healthBtn').addEventListener('click', loadHealth);
    $('inspectBtn').addEventListener('click', loadInspect);
    $('pkgForm').addEventListener('submit', submitInstall);
    $('installMissingBtn').addEventListener('click', submitInstallMissing);
    $('exportReqBtn').addEventListener('click', exportRequirements);
    $('copyReqBtn').addEventListener('click', () => copyText($('reqOut').value));
    $('uninstallBtn').addEventListener('click', submitUninstall);
    $('snapCreateBtn').addEventListener('click', createSnapshot);
    $('recExportBtn').addEventListener('click', exportRecipe);
    $('recCopyBtn').addEventListener('click', () => copyText($('recOut').value));
    $('recImportBtn').addEventListener('click', importRecipe);
    $('tasksRefreshBtn').addEventListener('click', refreshTasks);
    window.addEventListener('beforeunload', () => {
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = null;
    });
  }

  bind();
  loadHealth();
  loadInspect();
  loadSnapshots();
  refreshTasks();
})();
