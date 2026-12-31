(function () {
  const $ = (id) => document.getElementById(id);
  const state = {ready:false, localAdmin:false, readOnly:true, caps:[], styleSinks:[]};
  function syncDeveloperTabs() {
    let enabled;
    try { enabled = localStorage.getItem('bridge.interface.expert') === 'on'; }
    catch { enabled = false; }
    for (const item of document.querySelectorAll('.developer-tool')) item.hidden = !enabled;
  }
  if (window === parent) window.addEventListener('storage', syncDeveloperTabs);

  function setStatus(text, bad) {
    const el = $("status");
    el.textContent = text || "";
    el.style.color = bad ? "var(--err)" : "var(--dim)";
  }

  function api(path, body) {
    const init = body === undefined ? {} : {method:'POST', body:JSON.stringify(body)};
    return window.BridgeSDK.api('/api/toolflow/v1' + path, init);
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function pill(text) { return el("span", "pill", text); }

  async function detectRole() {
    try {
      const data = await window.BridgeSDK.api('/api/me');
      state.localAdmin = data.role === 'admin' && data.local_admin === true;
      return data.role;
    } catch (err) {
      setStatus(err.message, true);
      return null;
    }
  }

  function applyReadOnly() {
    for (const id of ['style-load','style-save','invoke-go']) $(id).disabled = state.readOnly;
    $('ro-banner').hidden = state.localAdmin;
    $('maintenance').textContent = state.readOnly ? '工作流详情' : '高级维护';
    $('maintenance').hidden = false;
    $('ac-meta').hidden = !state.localAdmin;
    $('wf-backup').hidden = !state.localAdmin;
    for (const id of ['prompt-slot', 'edit-fields']) $(id).readOnly = state.readOnly;
    for (const id of ['edit-save-fields','wf-defaults','wf-history','wf-node','wf-import']) $(id).hidden = state.readOnly;
  }

  function showBox(id, obj) {
    const node = $(id);
    node.textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
  }

  async function loadCaps() {
    const data = await api("/capabilities");
    state.caps = data.capabilities || [];
    state.styleSinks = state.caps.filter((c) => c.name === "style.save");
    const host = $("cap-list");
    host.innerHTML = "";
    state.caps.forEach((c) => {
      const row = el("div", "item");
      row.appendChild(el("div", "grow", c.plugin + " · " + c.name + (c.admin_only ? " · admin" : "") +
        (c.scope === "local" ? " · local" : "")));
      row.appendChild(pill(c.kind));
      host.appendChild(row);
    });
    const ps = $("prompt-source");
    ps.innerHTML = "";
    state.caps.filter((c) => c.name === "prompt.list").forEach((c) => {
      const o = el("option", "", c.plugin);
      o.value = c.plugin;
      ps.appendChild(o);
    });
    const ss = $("style-source");
    ss.innerHTML = "";
    state.styleSinks.forEach((c) => {
      const o = el("option", "", c.plugin);
      o.value = c.plugin;
      ss.appendChild(o);
    });
  }

  let capsReady = false, pendingRequest;
  function loadTools() {
    if (capsReady) return;
    capsReady = true;
    loadCaps().catch(e => { capsReady = false; setStatus(e.message, true); });
  }
  function openWorkflow(data) {
    if (state.localAdmin) window.ToolflowAdapter.open(data.workflow);
  }
  let pendingImages;
  let pendingScene;
  window.receivePanelData = data => {
    if (!data?.scene) return;
    if (!state.ready) pendingScene = data.scene;
    else if (state.localAdmin) window.ToolflowAdapter.receiveScene(data.scene);
  };
  function receiveImages(files) {
    if (!state.ready) pendingImages = files;
    else if (files.length > 1 && state.localAdmin && $('tab-adapt').classList.contains('active')) {
      window.ToolflowAdapter.references(files);
    } else window.ToolflowImages.inspect(files, state.localAdmin);
  }
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || e.source !== parent) return;
    if (e.data?.type === 'bridge.workflow.images' && Array.isArray(e.data.files)) {
      const files = e.data.files.filter(file => file instanceof File && window.ToolflowImages.isImage(file));
      if (files.length) receiveImages(files);
      return;
    }
    if (e.data?.type !== 'bridge.workflow') return;
    if (!state.ready) pendingRequest = e.data;
    else openWorkflow(e.data);
  });
  let promptVersion = 0;
  async function loadPromptSource() {
    try {
      const version = ++promptVersion;
      const plugin = $("prompt-source").value;
      const res = await api("/prompts?q=" + encodeURIComponent($("prompt-q").value || ""));
      if (version !== promptVersion) return;
      const host = $("prompt-items");
      host.innerHTML = "";
      const row = (res.providers || []).find((p) => p.plugin === plugin);
      const items = row && row.result ? (row.result.items || []) : [];
      items.forEach((it) => {
        const div = el("div", "item");
        div.appendChild(el("div", "grow", (it.n || it.i || "") + " · " + (it.length || 0) + " 字"));
        host.appendChild(div);
      });
    } catch (e) { setStatus(e.message, true); }
  }

  let styleListVersion = 0;
  async function loadStyles() {
    try {
      const version = ++styleListVersion;
      const plugin = $("style-source").value;
      const res = await api("/capabilities");
      const caps = res.capabilities || [];
      const p = caps.find((c) => c.name === "style.list" && c.plugin === plugin);
      if (!p) throw new Error("没有 style.list 提供者");
      const out = await api("/invoke", {
        capability: "style.list", plugin, payload: { limit: 20 },
      });
      if (version !== styleListVersion) return;
      const items = (out.result || {}).items || [];
      const host = $("style-items");
      host.innerHTML = "";
      items.forEach((it) => {
        const div = el("div", "item");
        const grow = el("div", "grow");
        grow.appendChild(el("div", "name", it.title || it.file || ""));
        grow.appendChild(el("div", "sub", (it.model || "") + " · " + (it.loras || []).length + " LoRA"));
        div.appendChild(grow);
        host.appendChild(div);
      });
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveStyle() {
    try {
      const workflow = $('wf-select').value;
      if (!workflow) throw Error('请先选择工作流');
      const sink = $("style-source").value || (state.styleSinks[0] || {}).plugin;
      if (!sink) throw new Error("没有 style.save 提供者");
      const res = await api("/style/save", { id: workflow, sink_plugin: sink, title: workflow });
      showBox("invoke-result", res);
      setStatus("画风已入库：" + sink);
    } catch (e) { setStatus(e.message, true); }
  }

  async function invoke() {
    try {
      const payload = JSON.parse($("invoke-payload").value || "{}");
      const res = await api("/invoke", {
        capability: $("invoke-name").value.trim(),
        plugin: $("invoke-plugin").value.trim() || undefined,
        payload,
      });
      showBox("invoke-result", res);
    } catch (e) { setStatus(e.message, true); }
  }

  function backupInfo() {
    const snapshot = state.detail.backups?.find(item => item.ts === $('wf-snapshots').value);
    const builtin = state.detail.source === 'builtin';
    $('wf-restore').disabled = !snapshot || builtin;
    $('wf-layer').disabled = !snapshot || builtin || !!snapshot.created;
    $('wf-backup-info').textContent = builtin ? '内置模板只读，编辑时会生成自定义副本。'
      : !snapshot ? '暂无快照' : snapshot.created ? '这是新建前的快照，还原将撤销新建并移除对应文件。'
      : '还原前自动备份。自定义层会优先于根目录生效。';
    return snapshot;
  }

  async function loadDetail(id, preserve) {
    report(null);
    const detail = await api('/workflow?editor=1&id=' + encodeURIComponent(id));
    state.detail = detail;
    $('wf-info').textContent = [detail.source, detail.source_format, detail.description].filter(Boolean).join(' · ');
    $('wf-open').hidden = !state.localAdmin;
    $('wf-default').hidden = state.readOnly;
    $('wf-default').disabled = state.defaultId === id;
    if (preserve !== 'fields') {
      $('edit-fields').value = detail.fields_json;
      $('prompt-slot').value = detail.prompt_slot || '';
    }
    if (preserve !== 'defaults') $('edit-defaults').value = detail.defaults_json || '';
    if (!preserve) for (const name of ['wf-node-id','wf-input','wf-value']) $(name).value = '';
    $('wf-snapshots').replaceChildren(...(detail.backups || []).map(item =>
      new Option([item.ts, item.source].filter(Boolean).join(' · '), item.ts)));
    $('wf-layer').value = 'auto';
    backupInfo();
    $('wf-details').hidden = false;
  }

  async function maintain(action) {
    if (state.editing) return;
    state.editing = true;
    $('tab-maint').inert = $('refresh').disabled = true;
    setStatus('正在读取…');
    try { setStatus(await action()); }
    catch (err) { setStatus(err.message, true); }
    finally {
      state.editing = false;
      $('tab-maint').inert = $('refresh').disabled = false;
    }
  }
  async function catalog(wanted) {
    report(null);
    $('wf-open').hidden = $('wf-default').hidden = $('wf-details').hidden = true;
    state.detail = null;
    const data = await api('/workflows');
    state.defaultId = data.default;
    const list = $('wf-select');
    list.replaceChildren(...data.workflows.map(w => new Option((w.name || w.id) + ' · ' + w.id, w.id)));
    if (!data.workflows.length) return '暂无工作流';
    if (data.workflows.some(w => w.id === wanted)) list.value = wanted;
    await loadDetail(list.value);
  }
  function notifyWorkflows() {
    state.refreshAdapter = true;
    if (parent !== window) parent.postMessage({type:'bridge.workflows.changed'}, location.origin);
  }
  function save(op, data, label) {
    const detail = state.detail;
    if (state.readOnly || !detail || state.editing) return;
    if (!['snapshot','default'].includes(op) && !confirm(detail.id + ' · ' + label + '？')) return;
    return maintain(async () => {
      const result = await api('/' + op, {id:detail.id, revision:detail.revision, ...data});
      if (op === 'snapshot') {
        detail.backups.unshift(result);
        $('wf-snapshots').add(new Option(result.ts, result.ts), 0);
        $('wf-snapshots').value = result.ts;
        backupInfo();
        return '已创建快照 · ' + result.ts;
      }
      notifyWorkflows();
      if (op === 'default') {
        state.defaultId = detail.id;
        $('wf-default').disabled = true;
        return '已设为默认工作流';
      }
      const message = result.warning || (op === 'restore' ? '已还原到 ' + result.written_layer : '已保存');
      try {
        if (op === 'restore') await catalog(detail.id);
        else await loadDetail(detail.id, {fields:'defaults',defaults:'fields'}[op]);
      } catch (err) {
        $('wf-details').hidden = true;
        throw Error(message + '，刷新详情失败 · ' + err.message);
      }
      return message;
    });
  }
  function report(data, current = false) {
    const fields = current && data?.prompts?.fields;
    $('wf-report').hidden = $('wf-copy').hidden = !data;
    showBox('wf-report', data || '');
    $('wf-apply').disabled = current || data?.status !== 'ok';
    $('wf-fill').hidden = state.readOnly || !fields?.length;
    $('wf-fill').onclick = () => {
      $('edit-fields').value = JSON.stringify(fields, null, 2);
      $('prompt-slot').value = data.prompts.prompt_slot || '';
      $('edit-fields').closest('details').open = true;
      $('edit-fields').focus();
      setStatus('已填充，请核对后保存');
    };
  }
  function bindAnalysis() {
    $('wf-analyze').onclick = () => maintain(async () => {
      if (!state.detail) throw Error('请先选择工作流');
      report(null);
      report(await api('/analyze', {id:state.detail.id, refresh:true}), true);
    });
    $('wf-copy').onclick = () => maintain(() => window.ToolflowImages.copy($('wf-report').textContent));
    $('wf-id').oninput = $('wf-json').oninput = () => report(null);
    $('wf-file').onchange = () => maintain(async () => {
      report(null);
      const file = $('wf-file').files[0];
      if (!file) return;
      if (file.size > 20 * 1024 * 1024) throw Error('工作流文件超过 20 MiB');
      $('wf-json').value = await file.text();
      $('wf-id').value = '';
    });
    const source = () => ({text:$('wf-json').value, id:$('wf-id').value.trim(), filename:$('wf-file').files[0]?.name});
    $('wf-preview').onclick = () => maintain(async () => {
      report(null);
      const data = await api('/import', source());
      $('wf-id').value = data.id;
      report(data);
      return data.message || (data.status === 'ok' ? '预览通过，请核对字段与资产' : '请检查缺失或不支持的节点');
    });
    $('wf-apply').onclick = () => maintain(async () => {
      $('wf-apply').disabled = true;
      const data = await api('/import', {...source(), apply:true});
      if (!data.applied) {
        report(data);
        throw Error(data.message || '导入失败，请检查分析结果');
      }
      notifyWorkflows();
      const message = data.warning || '已导入 · ' + data.id;
      try { await catalog(data.id); }
      catch (err) { throw Error(message + '，刷新列表失败 · ' + err.message); }
      return message;
    });
  }
  function bindTabs() {
    document.querySelectorAll(".tabs button[data-tab]").forEach((b) => {
      b.onclick = () => {
        document.querySelectorAll(".tabs button").forEach((x) => x.classList.remove("active"));
        document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        const tab = b.dataset.tab;
        $('refresh').hidden = $('status').hidden = tab !== 'maint';
        $('tab-' + tab).classList.add('active');
        if (tab === 'previz') {
          const frame = $('tab-previz').querySelector('iframe');
          if (!frame.hasAttribute('src')) frame.src = '/plugin/previz/';
        } else if (tab === 'adapt') {
          window.ToolflowAdapter.activate(state.refreshAdapter);
          state.refreshAdapter = false;
        } else if (!state.detail) maintain(() => catalog($('ac-select').value));
      };
    });
  }

  function bind() {
    bindTabs();
    bindAnalysis();
    $('refresh').onclick = () => maintain(() => catalog($('wf-select').value));
    $('wf-links').ontoggle = () => { if ($('wf-links').open) loadTools(); };
    $('wf-select').onchange = () => {
      $('wf-details').hidden = $('wf-open').hidden = $('wf-default').hidden = true;
      state.detail = null;
      return maintain(() => loadDetail($('wf-select').value));
    };
    $('wf-open').onclick = () => window.ToolflowAdapter.open(state.detail.id, true);
    $('wf-default').onclick = () => save('default', {});
    $('wf-backup').onclick = () => save('snapshot', {});
    $('wf-snapshots').onchange = backupInfo;
    $('wf-restore').onclick = () => {
      const item = backupInfo(), layer = item.created ? 'auto' : $('wf-layer').value;
      const label = item.created ? '撤销新建并移除对应文件' : '还原至 ' + layer;
      return save('restore', {ts:item.ts, target_layer:layer}, label + ' · ' + item.ts);
    };
    $('edit-save-fields').onclick = () => save('fields', {text:$('edit-fields').value,
      prompt_slot:$('prompt-slot').value.trim() || null}, '保存字段映射与正向词字段');
    $('edit-save-defaults').onclick = () => save('defaults', {text:$('edit-defaults').value}, '保存默认值');
    $('wf-save-node').onclick = () => save('node', {node:$('wf-node-id').value.trim(),
      input:$('wf-input').value.trim(), target:$('wf-target').value, text:$('wf-value').value}, '写入节点参数');
    $('ac-add-workflow').onclick = () => $('ac-workflow-file').click();
    $('ac-workflow-file').onchange = event => {
      const file = event.target.files[0];
      if (file) parent.importStudioWorkflow(file);
      event.target.value = '';
    };
    $('ac-meta').onclick = () => $('ac-file').click();
    $('ac-file').onchange = () => {
      const files = Array.from($('ac-file').files);
      $('ac-file').value = '';
      if (files.length) receiveImages(files);
    };
    $("prompt-load").onclick = loadPromptSource;
    $("style-load").onclick = loadStyles;
    $("style-save").onclick = saveStyle;
    $("invoke-go").onclick = invoke;
  }

  async function boot() {
    bind();
    if (window === parent) syncDeveloperTabs();
    state.role = await detectRole();
    state.ready = true;
    $('adapt-tab').hidden = !state.localAdmin;
    $('ac-add-workflow').hidden = !state.localAdmin || window === parent || !parent.importStudioWorkflow;
    state.readOnly = state.role !== "admin";
    applyReadOnly();
    const badge = $("role-badge");
    if (badge) {
      if (state.role === "admin") badge.textContent = "管理员";
      else if (state.role === "viewer") badge.textContent = "只读 viewer";
      else badge.textContent = "角色未知";
      badge.hidden = false;
    }
    if (state.localAdmin) {
      window.resumeWorkflow = () => {
        const workflow = window.ToolflowCreative.requested();
        if (workflow) window.ToolflowAdapter.open(workflow);
      };
      const target = pendingRequest?.workflow || window.ToolflowCreative.requested();
      if (target) window.ToolflowAdapter.open(target);
      else $('adapt-tab').click();
    } else $('maintenance').click();
    if (pendingScene && state.localAdmin) {
      window.ToolflowAdapter.receiveScene(pendingScene);
      pendingScene = null;
    }
    if (pendingImages) {
      receiveImages(pendingImages);
      pendingImages = null;
    }
  }

  boot();
})();
