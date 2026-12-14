(function () {
  const $ = (id) => document.getElementById(id);
  const state = {
    wf: "", analysis: null, caps: [], promptSinks: [], styleSinks: [],
    role: null, readOnly: false, backups: [], backupsFor: "",
  };

  // 框架对 viewer 的所有非 GET 请求直接 403，写按钮必须在渲染前就禁用，
  // 否则点下去只会得到一条 forbid 错误。角色拿不准时同样按只读处理（fail-closed）。
  const WRITE_IDS = [
    "imp-scan", "imp-go", "edit-save-fields", "edit-save-defaults", "node-save",
    "prompt-save", "run-validate", "run-go", "wf-default", "style-load",
    "style-save", "invoke-go",
  ];

  function setStatus(text, bad) {
    const el = $("status");
    el.textContent = text || "";
    el.style.color = bad ? "var(--err)" : "var(--dim)";
  }

  async function api(path, body) {
    const r = await fetch("/api/toolflow/v1" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
    const j = await r.json().catch(() => ({ ok: false, error: { message: "非 JSON 响应" } }));
    if (!j.ok) {
      const e = j.error || {};
      throw new Error((e.code ? "[" + e.code + "] " : "") + (e.message || "请求失败") + (e.hint ? " — " + e.hint : ""));
    }
    return j.data;
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function pill(text) { return el("span", "pill", text); }

  // 写操作为什么被禁：viewer 与「角色未知」要分开说，别把未知显示成任何角色。
  function blockedReason() {
    return state.role === "viewer"
      ? "只读会话（viewer）不能执行写操作"
      : "角色未知，写操作未解锁";
  }

  // 动态生成的按钮统一走这里，写权限未解锁时一律 disabled。
  function mkButton(text, cls) {
    const b = el("button", cls || "", text);
    if (state.readOnly) {
      b.disabled = true;
      b.title = blockedReason();
    }
    return b;
  }

  // 角色探测 fail-closed：只有明确信号才给角色，其余一律 null（按只读处理）。
  // 框架没有 /api/me，cookie 是 HttpOnly 的不透明会话令牌，页面拿不到角色。
  // /api/toolflow/v1/local-workflows 在 ADMIN_ONLY_GET 里：
  //   viewer → 403 + "这个接口只允许管理员访问"；admin → 200。
  //   401 / 500 / 其它 403 文案 / 网络异常 → null（角色未知，不解锁写操作）。
  async function detectRole() {
    let r;
    try {
      r = await fetch("/api/toolflow/v1/local-workflows", {
        method: "GET", credentials: "same-origin", headers: { Accept: "application/json" },
      });
    } catch (e) {
      return null; // 网络异常：角色未知
    }
    if (r.status === 200) return "admin";
    if (r.status === 403) {
      const j = await r.json().catch(() => null);
      const msg = (j && j.error && j.error.message) || "";
      if (msg.indexOf("管理员") >= 0) return "viewer";
    }
    return null; // 401 / 500 / 文案不符 / 其它状态：角色未知
  }

  function applyReadOnly() {
    if (!state.readOnly) return;
    const why = blockedReason();
    document.body.classList.add("readonly");
    WRITE_IDS.forEach((id) => {
      const n = $(id);
      if (!n) return;
      n.disabled = true;
      n.title = why;
    });
    const apply = $("imp-apply");
    if (apply) { apply.disabled = true; apply.title = why; }
    const banner = $("ro-banner");
    if (banner) {
      banner.textContent = state.role === "viewer"
        ? "只读会话（viewer）：写操作已禁用，仅可查看与浏览。"
        : "角色未知，写操作未解锁：已按只读处理，刷新可重试角色探测。";
      banner.hidden = false;
    }
  }

  function showBox(id, obj) {
    const node = $(id);
    node.textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
  }

  function renderPromptTable(a) {
    const host = $("prompt-table");
    host.innerHTML = "";
    if (!a) return;
    const p = a.prompts || {};
    const rows = [];
    ["positive", "negative"].forEach((role) => {
      ((p[role] || {}).sources || []).forEach((s) => rows.push({ role, ...s }));
    });
    (p.others || []).forEach((s) => rows.push({ role: "other", ...s }));
    (p.bypassed_sources || []).forEach((s) => rows.push({ role: "bypassed", ...s }));
    const table = el("table");
    table.innerHTML = "<thead><tr><th>角色</th><th>节点</th><th>标题</th><th>长度</th><th></th></tr></thead>";
    const tb = el("tbody");
    rows.forEach((s) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", s.role));
      tr.appendChild(el("td", "", String(s.node)));
      tr.appendChild(el("td", "", s.title || ""));
      tr.appendChild(el("td", "", String((s.text || "").length)));
      const td = el("td");
      if (s.editable !== false && s.role !== "bypassed") {
        const b = mkButton("入库");
        b.onclick = async () => {
          try {
            const sinks = state.promptSinks;
            if (!sinks.length) throw new Error("没有 prompt.save 提供者");
            const res = await api("/prompt/save", {
              id: state.wf, sink_plugin: sinks[0].plugin, source_node: s.node,
            });
            setStatus("已入库：" + res.sink + " / " + res.length + " 字");
          } catch (e) { setStatus(e.message, true); }
        };
        td.appendChild(b);
      }
      tr.appendChild(td);
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    host.appendChild(table);
    if (p.composed_text) {
      const row = el("div", "row");
      const b = mkButton("合成全文入库");
      b.onclick = async () => {
        try {
          const sinks = state.promptSinks;
          if (!sinks.length) throw new Error("没有 prompt.save 提供者");
          const res = await api("/prompt/save", {
            id: state.wf, sink_plugin: sinks[0].plugin, composed: true,
          });
          setStatus("已入库全文：" + res.length + " 字");
        } catch (e) { setStatus(e.message, true); }
      };
      row.appendChild(pill("composed " + p.composed_text.length + " 字"));
      row.appendChild(b);
      host.appendChild(row);
    }
  }

  function renderLora(a) {
    const host = $("lora-table");
    host.innerHTML = "";
    if (!a) return;
    const stacks = (a.lora || {}).stacks || [];
    if (!stacks.length) { host.appendChild(el("div", "hint", "没有 LoRA 栈")); return; }
    const table = el("table");
    table.innerHTML = "<thead><tr><th>节点</th><th>类型</th><th>阶段</th><th>状态</th><th>LoRA</th></tr></thead>";
    const tb = el("tbody");
    stacks.forEach((st) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", String(st.node)));
      tr.appendChild(el("td", "", st.format || st.class_type || ""));
      tr.appendChild(el("td", "", st.stage || ""));
      const stt = el("td", st.bypassed ? "bad" : "ok", st.bypassed ? "bypass" : "active");
      tr.appendChild(stt);
      const list = (st.items || []).map((it) =>
        it.name + ":" + it.strength + (it.active ? "" : "(off)") + " " + (it.status || "")
      ).join("\n");
      tr.appendChild(el("td", "sub", list));
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    host.appendChild(table);
  }

  function renderAssets(a) {
    const host = $("asset-table");
    host.innerHTML = "";
    if (!a) return;
    const rows = a.assets || [];
    if (!rows.length) { host.appendChild(el("div", "hint", "没有资产引用")); return; }
    const table = el("table");
    table.innerHTML = "<thead><tr><th>类型</th><th>节点</th><th>值</th><th>状态</th><th>本机</th></tr></thead>";
    const tb = el("tbody");
    rows.forEach((x) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", x.kind));
      tr.appendChild(el("td", "", String(x.node)));
      tr.appendChild(el("td", "", x.value || ""));
      const cls = x.status === "missing" ? "bad" : x.status === "ok" || x.status === "remapped" ? "ok" : "";
      tr.appendChild(el("td", cls, x.status || ""));
      tr.appendChild(el("td", "", x.local_name || ""));
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    host.appendChild(table);
  }

  function renderAnalysis(a) {
    state.analysis = a;
    if (!a) return;
    const p = a.prompts || {};
    $("imp-summary").textContent =
      "格式 " + (a.source_format || "?") + " · 节点 " + ((a.source || {}).nodes || "?") +
      " · 采样器 " + ((a.samplers || []).join(",") || "无") +
      " · LoRA 栈 " + ((a.lora || {}).stacks || []).length +
      " · 资产缺失 " + (a.assets || []).filter((x) => x.status === "missing").length;
    renderPromptTable(a);
    renderLora(a);
    renderAssets(a);
    const rec = $("recipes");
    rec.innerHTML = "";
    (a.recipes || []).forEach((r) => {
      const row = el("div", "item");
      row.appendChild(el("div", "grow", r.family + " · " + JSON.stringify(r.suggest)));
      rec.appendChild(row);
    });
  }

  // viewer 的 /analyze 会被框架 403 拦掉，退回 /workflow 详情里带的计数投影。
  function renderAnalysisSummary(a) {
    const host = $("imp-summary");
    const n = (v, d) => (v === undefined || v === null ? d : v);
    if (!a || a.status === "missing") {
      host.textContent = "分析摘要暂不可用" + (state.readOnly ? "（写权限未解锁，仅能看计数）" : "");
    } else {
      host.textContent =
        "格式 " + (a.source_format || "?") + " · 节点 " + n(a.node_count, "?") +
        " · LoRA 栈 " + n(a.lora_stack_count, 0) +
        " · 资产缺失 " + n(a.asset_missing, 0) +
        " · 提示词片段 " + n(a.prompt_count, 0) +
        (state.readOnly ? " · 写权限未解锁，不展示明细" : "");
    }
    ["prompt-table", "lora-table", "asset-table", "recipes"].forEach((id) => {
      const node = $(id);
      if (node) node.innerHTML = "";
    });
  }

  // ---------------------------------------------------------------- 备份与还原
  function shortHash(h) {
    if (!h) return "—";
    const s = String(h);
    return s.slice(0, 12) + (s.length > 12 ? "…" : "");
  }

  function renderBackups(id, items) {
    state.backups = items || [];
    state.backupsFor = id;
    const host = $("bk-list");
    host.innerHTML = "";
    const hint = $("bk-hint");
    hint.textContent = "工作流 " + id + " · 共 " + state.backups.length + " 条备份" +
      (state.readOnly ? " · 写权限未解锁，不能还原" : " · 还原前会二次确认");
    if (!state.backups.length) {
      host.appendChild(el("div", "hint", "没有备份记录（导入或改动过一次之后才会产生）。"));
      return;
    }
    state.backups.forEach((m) => {
      const ts = String(m.ts || "");
      const reason = String(m.reason || "未知原因");
      const row = el("div", "item backup");
      const grow = el("div", "grow");
      grow.appendChild(el("div", "name mono", ts));            // textContent，不拼 HTML
      const sub = el("div", "sub");
      sub.appendChild(pill(m.created ? "创建态" : "已有态"));
      sub.appendChild(document.createTextNode(" " + reason));
      grow.appendChild(sub);
      const hashes = el("div", "sub mono",
        "spec " + shortHash(m.spec_sha256) + " · api " + shortHash(m.api_sha256));
      const full = [];
      if (m.spec_sha256) full.push("spec_sha256=" + m.spec_sha256);
      if (m.api_sha256) full.push("api_sha256=" + m.api_sha256);
      if (full.length) hashes.title = full.join("\n");
      grow.appendChild(hashes);
      row.appendChild(grow);
      const b = mkButton("还原", "warn");
      b.onclick = () => restoreBackup(ts, reason);
      row.appendChild(b);
      host.appendChild(row);
    });
  }

  async function loadBackups() {
    const id = state.wf || $("wf-select").value;
    if (!id) { setStatus("先选工作流", true); return; }
    state.wf = id;
    try {
      const res = await api("/backups?id=" + encodeURIComponent(id));
      renderBackups(id, res.items || []);
      setStatus("备份 " + (res.items || []).length + " 条：" + id);
    } catch (e) {
      const host = $("bk-list");
      host.innerHTML = "";
      host.appendChild(el("div", "hint bad", "备份列表加载失败：" + e.message));
      $("bk-hint").textContent = "工作流 " + id + " · 备份列表加载失败";
      setStatus(e.message, true);
    }
  }

  function renderRestoreResult(ok, lines) {
    const box = $("bk-result");
    box.hidden = false;
    box.innerHTML = "";
    box.appendChild(el("div", ok ? "restore-ok" : "restore-bad", ok ? "还原成功" : "还原失败"));
    lines.forEach((pair) => {
      const row = el("div", "kv");
      row.appendChild(el("span", "k", pair[0]));
      row.appendChild(el("span", "v", String(pair[1])));      // textContent
      box.appendChild(row);
    });
  }

  async function restoreBackup(ts, reason) {
    if (state.readOnly) { setStatus(blockedReason() + "，不能还原", true); return; }
    const id = state.wf;
    if (!id || !ts) { setStatus("缺少工作流 id 或备份 ts", true); return; }
    const layer = ($("bk-layer") || {}).value || "auto";
    const msg = "确认从备份还原工作流 " + id + "？\n\n" +
      "备份 ts：" + ts + "\n原因：" + reason + "\n目标层：" + layer +
      "\n\n还原前会自动生成 pre_restore 快照。";
    if (!window.confirm(msg)) { setStatus("已取消还原"); return; }
    let res;
    try {
      res = await api("/restore", { id, ts, target_layer: layer });
    } catch (e) {
      renderRestoreResult(false, [["id", id], ["ts", ts], ["message", e.message]]);
      setStatus("还原失败：" + e.message, true);
      return;
    }
    renderRestoreResult(true, [
      ["id", res.id || id],
      ["ts", ts],
      ["written_layer", res.written_layer || "-"],
      ["effective_source", res.effective_source || "-"],
      ["warning", res.warning || "无"],
    ]);
    setStatus("已还原 " + id + " → " + (res.written_layer || "?"));
    // 刷新失败不能反过来算作还原失败：restore 已经落盘成功了。
    try {
      await loadBackups();
      const sel = $("wf-select");
      if (sel) sel.value = id;
      await loadWorkflows();
      if (sel && sel.value !== id) { sel.value = id; await loadDetail(id); }
    } catch (e) {
      setStatus("已还原，但刷新列表失败：" + e.message, true);
    }
  }

  async function loadCaps() {
    const data = await api("/capabilities");
    state.caps = data.capabilities || [];
    state.promptSinks = state.caps.filter((c) => c.name === "prompt.save");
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

  let requestedWorkflow = '', detailVersion = 0;
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || e.source !== parent || e.data?.type !== 'bridge.workflow') return;
    requestedWorkflow = e.data.workflow;
    const sel = $('wf-select');
    if (sel && [...sel.options].some(o => o.value === requestedWorkflow)) {
      sel.value = requestedWorkflow;
      requestedWorkflow = '';
      loadDetail(sel.value);
    }
  });
  async function loadWorkflows() {
    const data = await api("/workflows");
    const sel = $("wf-select");
    sel.innerHTML = "";
    const host = $("wf-list");
    host.innerHTML = "";
    (data.workflows || []).forEach((w) => {
      const o = el("option", "", w.id + " · " + (w.name || ""));
      o.value = w.id;
      sel.appendChild(o);
      const row = el("div", "item");
      const grow = el("div", "grow");
      grow.appendChild(el("div", "name", w.id));
      grow.appendChild(el("div", "sub", (w.source || "") + " · " + (w.fields || 0) + " 字段" +
        (w.default ? " · 默认" : "")));
      row.appendChild(grow);
      const b = el("button", "", "选中");
      b.onclick = () => { sel.value = w.id; loadDetail(w.id); };
      row.appendChild(b);
      host.appendChild(row);
    });
    const preferred = requestedWorkflow || state.wf || data.default;
    if ([...sel.options].some(o => o.value === preferred)) sel.value = preferred;
    requestedWorkflow = '';
    if (sel.value) loadDetail(sel.value);
  }

  async function loadDetail(id) {
    const version = ++detailVersion;
    state.wf = id || $("wf-select").value;
    if (!state.wf) return;
    try {
      const d = await api("/workflow?id=" + encodeURIComponent(state.wf));
      if (version !== detailVersion) return;
      showBox("wf-info", d);
      $("edit-fields").value = JSON.stringify(d.fields || [], null, 2);
      $("edit-defaults").value = JSON.stringify(d.defaults || {}, null, 2);
      $("prompt-slot").value = d.prompt_slot || "";
      if (state.backupsFor !== state.wf) {
        // 切了工作流：上一份备份列表不再属于当前对象，清掉避免还原错 id。
        state.backups = [];
        state.backupsFor = "";
        const host = $("bk-list");
        if (host) host.innerHTML = "";
        const hint = $("bk-hint");
        if (hint) {
          hint.textContent = "点「备份」加载 " + state.wf + " 的备份列表" +
            (state.readOnly ? "（写权限未解锁）" : "") + "。";
        }
        const box = $("bk-result");
        if (box) { box.hidden = true; box.innerHTML = ""; }
      }
      try {
        const a = await api("/analyze", { id: state.wf });
        renderAnalysis(a);
      } catch (e) {
        renderAnalysisSummary(d.analysis);
        if (!state.readOnly) setStatus(e.message, true);
      }
      showBox("imp-result", { id: state.wf, source: d.source, source_format: d.source_format });
    } catch (e) { setStatus(e.message, true); }
  }

  async function doImport() {
    const id = $("imp-id").value.trim();
    if (!id) { setStatus("先填工作流 id", true); return; }
    const body = {
      id, name: $("imp-name").value.trim() || undefined,
      apply: $("imp-apply").checked, force: $("imp-force").checked,
    };
    const path = $("imp-path").value.trim();
    if (path) body.path = path;
    else body.text = $("imp-text").value;
    try {
      const res = await api("/import", body);
      showBox("imp-result", res);
      if (res.analysis) renderAnalysis(res.analysis);
      if (res.status === "duplicate") {
        setStatus(res.message || "与现有工作流完全一致，已跳过导入", true);
        return;
      }
      setStatus(res.applied ? "已导入 " + res.id : "预览完成（未写入）");
      state.wf = res.id || id;
      await loadWorkflows();
    } catch (e) { setStatus(e.message, true); }
  }

  async function scanLocal() {
    try {
      const data = await api("/scan", {});
      const host = $("scan-list");
      host.innerHTML = "";
      (data.items || []).forEach((it) => {
        const row = el("div", "item");
        const grow = el("div", "grow");
        grow.appendChild(el("div", "name", it.name || it.id));
        grow.appendChild(el("div", "sub", (it.folder || "") + " · " + (it.nodes || "?") + " 节点"));
        row.appendChild(grow);
        if (it.path) {
          const b = el("button", "", "填路径");
          b.onclick = () => { $("imp-path").value = it.path; $("imp-id").value = it.id || ""; };
          row.appendChild(b);
        }
        host.appendChild(row);
      });
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveFields() {
    try {
      const fields = JSON.parse($("edit-fields").value);
      const res = await api("/fields", { id: state.wf, fields, prompt_slot: $("prompt-slot").value || null });
      showBox("edit-result", res);
      setStatus("fields 已保存");
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveDefaults() {
    try {
      const defaults = JSON.parse($("edit-defaults").value);
      const res = await api("/defaults", { id: state.wf, defaults });
      showBox("edit-result", res);
      setStatus("defaults 已保存");
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveNode() {
    try {
      const res = await api("/node", {
        id: state.wf, node: $("node-id").value.trim(), input: $("node-input").value.trim(),
        value: $("node-value").value, target: $("node-target").value,
      });
      showBox("edit-result", res);
      setStatus("节点参数已保存");
    } catch (e) { setStatus(e.message, true); }
  }

  async function savePrompt() {
    try {
      const body = { id: state.wf, text: $("prompt-text").value };
      if ($("prompt-node").value.trim()) body.node = $("prompt-node").value.trim();
      else body.slot = $("prompt-slot").value.trim() || undefined;
      const out = await api("/invoke", {
        capability: "workflow.prompt.set", plugin: "toolflow", payload: body,
      });
      showBox("edit-result", out);
      setStatus("提示词已写入");
    } catch (e) { setStatus(e.message, true); }
  }

  async function doValidate() {
    try {
      const params = JSON.parse($("run-params").value || "{}");
      const res = await api("/validate", { id: state.wf, params });
      showBox("run-result", res);
      setStatus(res.valid ? "预检通过" : "预检失败");
    } catch (e) { setStatus(e.message, true); }
  }

  async function doRun() {
    try {
      const params = JSON.parse($("run-params").value || "{}");
      const res = await api("/run", { id: state.wf, params, validate: true });
      showBox("run-result", res);
      setStatus("已提交 " + (res.prompt_id || ""));
    } catch (e) { setStatus(e.message, true); }
  }

  async function loadPromptSource() {
    try {
      const plugin = $("prompt-source").value;
      const res = await api("/prompts?q=" + encodeURIComponent($("prompt-q").value || ""));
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

  async function loadStyles() {
    try {
      const plugin = $("style-source").value;
      const res = await api("/capabilities");
      const caps = res.capabilities || [];
      const p = caps.find((c) => c.name === "style.list" && c.plugin === plugin);
      if (!p) throw new Error("没有 style.list 提供者");
      const out = await api("/invoke", {
        capability: "style.list", plugin, payload: { limit: 20 },
      });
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
      if (!state.wf) throw new Error("先选工作流");
      const sink = $("style-source").value || (state.styleSinks[0] || {}).plugin;
      if (!sink) throw new Error("没有 style.save 提供者");
      const res = await api("/style/save", { id: state.wf, sink_plugin: sink, title: state.wf });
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

  function bindTabs() {
    document.querySelectorAll(".tabs button").forEach((b) => {
      b.onclick = () => {
        document.querySelectorAll(".tabs button").forEach((x) => x.classList.remove("active"));
        document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        $("tab-" + b.dataset.tab).classList.add("active");
      };
    });
  }

  function bind() {
    bindTabs();
    $("refresh").onclick = () => { loadCaps(); loadWorkflows(); };
    // 下拉切换必须同步 state.wf：还原按 state.wf 发请求，不能停留在上一个工作流。
    $("wf-select").onchange = () => loadDetail($("wf-select").value);
    $("wf-detail").onclick = () => loadDetail($("wf-select").value);
    $("wf-default").onclick = async () => {
      try { await api("/default", { id: state.wf }); setStatus("已设为默认"); } catch (e) { setStatus(e.message, true); }
    };
    $("wf-backups").onclick = loadBackups;
    $("bk-refresh").onclick = loadBackups;
    $("imp-go").onclick = doImport;
    $("imp-scan").onclick = scanLocal;
    $("edit-save-fields").onclick = saveFields;
    $("edit-save-defaults").onclick = saveDefaults;
    $("node-save").onclick = saveNode;
    $("prompt-save").onclick = savePrompt;
    $("run-validate").onclick = doValidate;
    $("run-go").onclick = doRun;
    $("prompt-load").onclick = loadPromptSource;
    $("style-load").onclick = loadStyles;
    $("style-save").onclick = saveStyle;
    $("invoke-go").onclick = invoke;
  }

  async function boot() {
    state.role = await detectRole();
    // fail-closed：只有明确的 admin 才解锁写操作；viewer 与「角色未知」都按只读处理。
    state.readOnly = state.role !== "admin";
    applyReadOnly();
    const badge = $("role-badge");
    if (badge) {
      if (state.role === "admin") badge.textContent = "管理员";
      else if (state.role === "viewer") badge.textContent = "只读 viewer";
      else badge.textContent = "角色未知";
      badge.hidden = false;
    }
    bind();
    loadCaps().catch((e) => setStatus(e.message, true));
    loadWorkflows().catch((e) => setStatus(e.message, true));
  }

  boot();
})();
