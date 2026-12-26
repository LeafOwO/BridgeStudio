(function () {
  const $ = (id) => document.getElementById(id);
  function syncDeveloperTabs() {
    let enabled = false;
    try { enabled = localStorage.getItem("bridge.interface.expert") === "on"; } catch {}
    for (const element of document.querySelectorAll(".developer-tool")) element.hidden = !enabled;
    if (!enabled && $("tab-link")?.classList.contains("active")) document.querySelector('[data-tab="lib"]')?.click();
  }
  syncDeveloperTabs();
  window.addEventListener("storage", syncDeveloperTabs);
  const state = {
    wf: "", analysis: null, caps: [], promptSinks: [], styleSinks: [],
    role: null, readOnly: false, backups: [], backupsFor: "",
    impFilename: "", autoId: "", detailFor: "",
  };

  // 框架对 viewer 的所有非 GET 请求直接 403，写按钮必须在渲染前就禁用，
  // 否则点下去只会得到一条 forbid 错误。角色拿不准时同样按只读处理（fail-closed）。
  const WRITE_IDS = [
    "imp-scan", "imp-preview", "imp-go", "edit-save-fields", "edit-save-defaults",
    "node-save", "prompt-save", "run-validate", "run-go", "wf-default",
    "style-load", "style-save", "invoke-go",
  ];

  function setStatus(text, bad) {
    const el = $("status");
    el.textContent = text || "";
    el.style.color = bad ? "var(--err)" : "var(--dim)";
  }

  async function api(path, body) {
    const endpoint = "/api/toolflow/v1" + path;
    const init = {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    };
    if (window.BridgeSDK && typeof window.BridgeSDK.api === "function") {
      try {
        return await window.BridgeSDK.api(endpoint, init);
      } catch (e) {
        const code = e && e.code ? e.code : "";
        const hint = e && e.hint ? e.hint : "";
        throw new Error((code ? "[" + code + "] " : "") + ((e && e.message) || "请求失败") + (hint ? " — " + hint : ""));
      }
    }
    const r = await fetch(endpoint, init);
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

  // 角色探测 fail-closed：GET /api/me 返回当前会话角色；只有明确的 admin 才解锁写操作。
  // 401 / HTTP 异常 / 网络异常 / JSON 格式不符 → null（角色未知，按只读处理）。
  async function detectRole() {
    let r;
    try {
      r = await fetch("/api/me", {
        method: "GET", credentials: "same-origin", headers: { Accept: "application/json" },
      });
    } catch (e) {
      return null; // 网络异常：角色未知
    }
    if (!r || r.ok === false || (r.status && r.status !== 200)) return null;
    let j;
    try {
      j = await r.json();
    } catch (e) {
      return null; // 非 JSON 响应
    }
    if (!j || j.ok !== true || !j.data || typeof j.data !== "object") return null;
    const role = j.data.role;
    if (role === "admin" || role === "viewer") return role;
    return null; // 未登录 / 未知角色
  }

  function applyReadOnly() {
    const readonly = !!state.readOnly;
    const why = blockedReason();
    document.body.classList.toggle("readonly", readonly);
    WRITE_IDS.forEach((id) => {
      const n = $(id);
      if (!n) return;
      n.disabled = readonly;
      n.title = readonly ? why : "";
    });
    const banner = $("ro-banner");
    if (banner) {
      banner.textContent = state.role === "viewer"
        ? "只读会话（viewer）：写操作已禁用，仅可查看与浏览。"
        : "角色未知，写操作未解锁：已按只读处理，刷新可重试角色探测。";
      banner.hidden = !readonly;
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
      ((p[role] || {}).sources || []).forEach((s) => { if (!s.zeroed) rows.push({ role, ...s }); });
    });
    (p.others || []).forEach((s) => { if (!s.zeroed) rows.push({ role: "other", ...s }); });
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

  function renderFields(a) {
    const host = $("field-table");
    host.innerHTML = "";
    if (!a) return;
    const p = a.prompts || {};
    const fields = (p.fields || []).filter((f) => f && f.key && !f.hidden);
    const hidden = p.hidden || [];
    if (!fields.length) {
      host.appendChild(el("div", "hint", "没有可推断的字段" + (hidden.length ? "（已隐藏 " + hidden.length + " 个不可调项）" : "")));
      return;
    }
    const table = el("table");
    table.innerHTML = "<thead><tr><th>字段</th><th>类型</th><th>节点/输入</th><th>标签</th></tr></thead>";
    const tb = el("tbody");
    fields.forEach((f) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", String(f.key)));
      tr.appendChild(el("td", "", String(f.type || "text")));
      tr.appendChild(el("td", "", String(f.node ?? "") + "." + String(f.input ?? "")));
      tr.appendChild(el("td", "", String(f.label || "")));
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    host.appendChild(table);
    if (hidden.length) {
      const note = el("div", "hint", "已隐藏 " + hidden.length + " 个不可调项：" +
        hidden.slice(0, 6).map((h) => (h.title || h.class_type || h.node || "") + "（" + (h.reason || "hidden") + "）").join("、") +
        (hidden.length > 6 ? " 等" : ""));
      host.appendChild(note);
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
      " · 可调字段 " + ((p.fields || []).length) +
      " · 已隐藏不可调项 " + ((p.hidden || []).length) +
      " · LoRA 栈 " + ((a.lora || {}).stacks || []).length +
      " · 资产缺失 " + (a.assets || []).filter((x) => x.status === "missing").length;
    renderFields(a);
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
    ["field-table", "prompt-table", "lora-table", "asset-table", "recipes"].forEach((id) => {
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

  let backupVersion = 0;
  async function loadBackups() {
    const id = state.wf || $("wf-select").value;
    if (!id) { setStatus("先选工作流", true); return; }
    if (!workflowReady()) return;
    const version = ++backupVersion;
    state.wf = id;
    try {
      const res = await api("/backups?id=" + encodeURIComponent(id));
      if (version !== backupVersion || state.wf !== id) return;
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
    if (!workflowReady()) return;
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
  let workflowsVersion = 0;
  async function loadWorkflows() {
    const version = ++workflowsVersion;
    const data = await api("/workflows");
    if (version !== workflowsVersion) return;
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
    const target = id || $("wf-select").value;
    if (!target) { state.wf = ""; state.detailFor = ""; return; }
    state.wf = target;
    state.detailFor = "";
    try {
      const d = await api("/workflow?id=" + encodeURIComponent(target));
      if (version !== detailVersion || state.wf !== target) return;
      state.detailFor = target;
      showBox("wf-info", d);
      $("edit-fields").value = JSON.stringify(d.fields || [], null, 2);
      $("edit-defaults").value = JSON.stringify(d.defaults || {}, null, 2);
      $("prompt-slot").value = d.prompt_slot || "";
      if (state.backupsFor !== target) {
        // 切了工作流：上一份备份列表不再属于当前对象，清掉避免还原错 id。
        state.backups = [];
        state.backupsFor = "";
        const host = $("bk-list");
        if (host) host.innerHTML = "";
        const hint = $("bk-hint");
        if (hint) {
          hint.textContent = "点「备份」加载 " + target + " 的备份列表" +
            (state.readOnly ? "（写权限未解锁）" : "") + "。";
        }
        const box = $("bk-result");
        if (box) { box.hidden = true; box.innerHTML = ""; }
      }
      try {
        const a = await api("/analyze", { id: target });
        if (version !== detailVersion) return;
        renderAnalysis(a);
      } catch (e) {
        if (version !== detailVersion) return;
        renderAnalysisSummary(d.analysis);
        if (!state.readOnly) setStatus(e.message, true);
      }
      const impBox = $("imp-result");
      if (impBox && !impBox.innerHTML) {
        renderImportResult({ id: target, source: d.source, source_format: d.source_format });
      }
    } catch (e) {
      if (version !== detailVersion) return;
      state.detailFor = "";
      setStatus(e.message, true);
    }
  }

  function workflowReady() {
    if (!state.wf || !state.detailFor || state.detailFor !== state.wf) {
      setStatus("工作流详情尚未加载完成，请先选择并等待载入完成", true);
      return false;
    }
    return true;
  }

  function humanValue(v) {
    if (v === null || v === undefined) return "";
    if (Array.isArray(v)) return v.map((x) => (typeof x === "string" ? x : JSON.stringify(x))).join("、");
    if (typeof v === "object") return JSON.stringify(v);
    return String(v);
  }

  function renderImportResult(res) {
    const host = $("imp-result");
    if (!host) return;
    host.innerHTML = "";
    const wrap = el("div", "restore-result");
    const addRow = (label, value, cls) => {
      if (value === undefined || value === null || value === "") return;
      const kv = el("div", "kv");
      kv.appendChild(el("span", "k", label));
      kv.appendChild(el("span", "v" + (cls ? " " + cls : ""), String(value)));
      wrap.appendChild(kv);
    };
    const status = res && res.status !== undefined ? String(res.status) : "";
    if (status) {
      const statusLabel = {
        ok: "成功",
        duplicate: "重复（已跳过）",
        blocked: "受阻（blocked）",
        unsupported: "不支持（unsupported）",
        error: "失败",
      }[status] || status;
      addRow("状态", status + "（" + statusLabel + "）", status === "ok" ? "ok" : "bad");
    }
    if (res && res.applied !== undefined) addRow("写入", res.applied ? "是（已写入）" : "否（仅预览）");
    if (res && res.id) addRow("id", String(res.id));
    if (res && res.suggested_id && res.suggested_id !== res.id) addRow("建议 id", String(res.suggested_id));
    if (res && typeof res.source === "string" && res.source) addRow("来源", res.source);
    if (res && res.source_format) addRow("来源格式", String(res.source_format));
    let nodes;
    if (res && res.summary && res.summary.node_count !== undefined) nodes = res.summary.node_count;
    else if (res && res.analysis && res.analysis.source && res.analysis.source.nodes !== undefined) nodes = res.analysis.source.nodes;
    if (nodes !== undefined && nodes !== null) addRow("节点数", String(nodes));
    if (res && (res.duplicate_of || res.duplicate_of_id || res.duplicate_of_name)) {
      const d = res.duplicate_of && typeof res.duplicate_of === "object" ? res.duplicate_of : {};
      const dupName = res.duplicate_of_name || d.name || (typeof res.duplicate_of === "string" ? res.duplicate_of : "");
      const dupId = res.duplicate_of_id || d.id || "";
      const dupReason = res.duplicate_reason || d.reason || "";
      const dupText = [
        dupName || dupId || "已有工作流",
        dupName && dupId ? "（" + dupId + "）" : (dupId && !dupName ? dupId : ""),
        dupReason ? " · 原因：" + dupReason : "",
      ].join("");
      addRow("重复提示", dupText, "bad");
    }
    if (res && res.code) addRow("错误码", String(res.code));
    if (res && res.message) addRow("说明", String(res.message));
    if (res && res.hint) addRow("提示", String(res.hint));
    const warnings = [];
    if (res && res.warning) warnings.push(String(res.warning));
    if (res && Array.isArray(res.warnings)) res.warnings.forEach((w) => warnings.push(humanValue(w)));
    if (res && res.analysis && Array.isArray(res.analysis.warnings)) {
      res.analysis.warnings.forEach((w) => warnings.push(humanValue(w)));
    }
    const uniqWarnings = [...new Set(warnings.filter(Boolean))];
    if (uniqWarnings.length) addRow("警告", uniqWarnings.join("；"), "bad");
    if (res && res.missing_classes && humanValue(res.missing_classes)) {
      addRow("缺少节点类", humanValue(res.missing_classes), "bad");
    }
    if (res && res.unsupported && humanValue(res.unsupported)) {
      addRow("不支持项", humanValue(res.unsupported), "bad");
    }
    if (res && res.convert && typeof res.convert === "object" && Object.keys(res.convert).length) {
      addRow("转换统计", JSON.stringify(res.convert));
    }
    host.appendChild(wrap);
    const details = el("details");
    details.style.marginTop = "8px";
    details.appendChild(el("summary", "", "原始 JSON"));
    const pre = el("pre", "box");
    pre.textContent = JSON.stringify(res, null, 2);
    details.appendChild(pre);
    host.appendChild(details);
  }

  function renderImportError(err) {
    const res = { status: "error", message: (err && err.message) || String(err) };
    if (err && err.code) res.code = err.code;
    renderImportResult(res);
  }

  function slugIdFromFilename(filename) {
    const base = String(filename || "").trim();
    if (!base) return "wf_imported";
    let stem = base.replace(/\\/g, "/").split("/").pop() || "";
    const dot = stem.lastIndexOf(".");
    if (dot > 0) stem = stem.slice(0, dot);
    let id = stem.replace(/[^A-Za-z0-9._-]+/g, "_");
    id = id.replace(/\.{2,}/g, ".");
    id = id.replace(/\.(api|raw)\./gi, "_$1_");
    id = id.slice(0, 64).replace(/^[._-]+|[._-]+$/g, "");
    if (!id) return "wf_imported";
    if (!/^[A-Za-z0-9]/.test(id)) id = ("wf_" + id).slice(0, 64).replace(/^[._-]+|[._-]+$/g, "");
    if (/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(id.split(".")[0].trim())) {
      id = ("wf_" + id).slice(0, 64).replace(/^[._-]+|[._-]+$/g, "");
    }
    return id || "wf_imported";
  }

  function readImportFileText(file) {
    if (file && typeof file.text === "function") return file.text();
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("读取文件失败"));
      reader.readAsText(file);
    });
  }

  function loadImportFile(file) {
    if (!file) return;
    const name = String(file.name || "");
    if (!/\.json$/i.test(name)) { setStatus("只接受 .json 工作流文件", true); return; }
    if (file.size > 20 * 1024 * 1024) { setStatus("文件超过 20MB，已拒绝", true); return; }
    setStatus("读取文件…");
    readImportFileText(file).then((text) => {
      $("imp-text").value = text;
      $("imp-path").value = "";
      state.impFilename = name;
      const auto = slugIdFromFilename(name);
      const cur = $("imp-id").value.trim();
      if (!cur || cur === state.autoId) $("imp-id").value = auto;
      state.autoId = auto;
      const hint = $("imp-file-hint");
      if (hint) hint.textContent = "已选择：" + name + "（" + text.length + " 字符）";
      setStatus("已载入文件 " + name + "，可预览或导入");
    }).catch((e) => {
      setStatus("读取文件失败：" + ((e && e.message) || String(e)), true);
    });
  }

  function bindImportFileUi() {
    const card = $("imp-card");
    const input = $("imp-file");
    const pick = $("imp-file-pick");
    if (pick && input) pick.onclick = () => input.click();
    if (input) input.onchange = () => {
      const files = Array.from(input.files || []);
      input.value = "";
      const file = files.find((f) => /\.json$/i.test((f && f.name) || "")) || files[0];
      if (!file) { setStatus("没有选择文件", true); return; }
      if (files.length > 1) setStatus("一次只导入一个文件，已使用 " + (file.name || "第一个文件"));
      loadImportFile(file);
    };
    const text = $("imp-text");
    const path = $("imp-path");
    if (text) text.addEventListener("input", () => {
      if (state.impFilename) {
        state.impFilename = "";
        const hint = $("imp-file-hint");
        if (hint) hint.textContent = "文本已手动修改，不再使用已选文件名";
      }
    });
    if (path) path.addEventListener("input", () => {
      if (path.value.trim()) {
        state.impFilename = "";
        const hint = $("imp-file-hint");
        if (hint) hint.textContent = "使用本机路径导入";
      }
    });
    if (!card) return;
    document.addEventListener("dragover", e => {
      if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; }
    });
    document.addEventListener("drop", e => {
      if (!e.dataTransfer?.files.length) return;
      e.preventDefault();
      const files = Array.from(e.dataTransfer.files);
      if (files.length !== 1 || !/\.json$/i.test(files[0].name)) {
        setStatus("一次请拖入一份工作流 JSON", true);
        return;
      }
      document.querySelector('[data-tab="imp"]')?.click();
      loadImportFile(files[0]);
      card.scrollIntoView({block:"nearest"});
    });
    const clearDrag = () => { card.style.borderColor = ""; };
    const markDrag = () => { card.style.borderColor = "var(--accent)"; };
    card.addEventListener("dragenter", (e) => { e.preventDefault(); e.stopPropagation(); markDrag(); });
    card.addEventListener("dragover", (e) => {
      e.preventDefault(); e.stopPropagation();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      markDrag();
    });
    card.addEventListener("dragleave", (e) => { e.preventDefault(); e.stopPropagation(); clearDrag(); });
    card.addEventListener("drop", (e) => {
      e.preventDefault(); e.stopPropagation(); clearDrag();
      const files = e.dataTransfer && e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
      const file = files.find((f) => /\.json$/i.test((f && f.name) || ""));
      if (!file) { setStatus("请拖入 .json 工作流文件", true); return; }
      loadImportFile(file);
    });
  }

  function fillFieldsFromAnalysis() {
    const a = state.analysis || {};
    const fields = a.prompts && a.prompts.fields;
    if (!Array.isArray(fields)) {
      setStatus("当前没有可用的分析结果；请先在「导入与资产」预览或选中一个已分析的工作流", true);
      return;
    }
    $("edit-fields").value = JSON.stringify(fields, null, 2);
    setStatus("已用分析结果填充 fields（" + fields.length + " 个字段）");
  }

  let importVersion = 0;
  async function runImport(apply) {
    if (state.readOnly) { setStatus(blockedReason() + "，不能导入", true); return; }
    const version = ++importVersion;
    const id = $("imp-id").value.trim();
    const name = $("imp-name").value.trim();
    const path = $("imp-path").value.trim();
    const text = $("imp-text").value;
    if (!path && !text.trim()) {
      setStatus("先选择 .json 文件、填本机路径或粘贴工作流 JSON 文本", true);
      return;
    }
    const body = { apply: !!apply, force: $("imp-force").checked };
    if (id) body.id = id;
    if (name) body.name = name;
    if (!path && state.impFilename) body.filename = state.impFilename;
    if (path) body.path = path;
    else body.text = text;
    const btn = apply ? $("imp-go") : $("imp-preview");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/import", body);
      if (version !== importVersion) return;
      renderImportResult(res);
      if (res && res.analysis) renderAnalysis(res.analysis);
      else state.analysis = null;
      if (res && res.status === "duplicate") {
        const d = res.duplicate_of;
        const dupInfo = d && typeof d === "object"
          ? [d.name || d.id || "", d.name && d.id ? "（" + d.id + "）" : "", d.reason ? "，原因：" + d.reason : ""].join("")
          : (typeof d === "string" ? d : "");
        setStatus("重复工作流" + (dupInfo ? "：" + dupInfo : "") + (res.message ? " — " + res.message : ""), true);
        return;
      }
      if (!res || res.status !== "ok") {
        setStatus("导入未完成：" + ((res && res.status) || "未知状态") +
          (res && res.message ? " — " + res.message : ""), true);
        return;
      }
      if (res.applied) {
        state.wf = res.id || id;
        if (res.id) $("imp-id").value = res.id;
        setStatus("已导入并写入：" + (state.wf || "?"));
        try {
          await loadWorkflows();
        } catch (e) {
          setStatus("已导入，但刷新列表失败：" + e.message, true);
        }
        return;
      }
      if (res.suggested_id) {
        const idInput = $("imp-id");
        const cur = idInput.value.trim();
        if (!cur || cur === state.autoId) {
          idInput.value = String(res.suggested_id);
          state.autoId = String(res.suggested_id);
        }
      }
      const previewId = res.id || res.suggested_id || id;
      setStatus("预览完成（未写入）" + (previewId ? "：" + previewId : ""));
    } catch (e) {
      renderImportError(e);
      setStatus(e.message, true);
    } finally {
      if (btn) btn.disabled = state.readOnly;
    }
  }

  function doImport() { return runImport(true); }
  function doPreview() { return runImport(false); }

  async function scanLocal() {
    try {
      const data = await api("/scan", {});
      const host = $("scan-list");
      host.innerHTML = "";
      (data.items || []).forEach((it) => {
        const row = el("div", "item");
        const grow = el("div", "grow");
        grow.appendChild(el("div", "name", it.name || it.id));
        const where = it.source === "framework" ? (it.folder || "框架内置") : (it.folder || "");
        grow.appendChild(el("div", "sub", (where ? where + " · " : "") + (it.nodes ?? "?") + " 节点"));
        row.appendChild(grow);
        if (it.path && it.source !== "framework") {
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
      if (!workflowReady()) return;
      const fields = JSON.parse($("edit-fields").value);
      const res = await api("/fields", { id: state.wf, fields, prompt_slot: $("prompt-slot").value || null });
      showBox("edit-result", res);
      setStatus("fields 已保存");
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveDefaults() {
    try {
      if (!workflowReady()) return;
      const defaults = JSON.parse($("edit-defaults").value);
      const res = await api("/defaults", { id: state.wf, defaults });
      showBox("edit-result", res);
      setStatus("defaults 已保存");
    } catch (e) { setStatus(e.message, true); }
  }

  async function saveNode() {
    try {
      if (!workflowReady()) return;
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
      if (!workflowReady()) return;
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
      if (!workflowReady()) return;
      const params = JSON.parse($("run-params").value || "{}");
      const res = await api("/validate", { id: state.wf, params });
      showBox("run-result", res);
      setStatus(res.valid ? "预检通过" : "预检失败");
    } catch (e) { setStatus(e.message, true); }
  }

  async function doRun() {
    try {
      if (!workflowReady()) return;
      const params = JSON.parse($("run-params").value || "{}");
      const res = await api("/run", { id: state.wf, params, validate: true });
      showBox("run-result", res);
      setStatus("已提交 " + (res.prompt_id || ""));
    } catch (e) { setStatus(e.message, true); }
  }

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
      if (!workflowReady()) return;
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
      if (!workflowReady()) return;
      try { await api("/default", { id: state.wf }); setStatus("已设为默认"); } catch (e) { setStatus(e.message, true); }
    };
    $("wf-backups").onclick = loadBackups;
    $("bk-refresh").onclick = loadBackups;
    $("imp-preview").onclick = doPreview;
    $("imp-go").onclick = doImport;
    $("imp-scan").onclick = scanLocal;
    $("fill-fields").onclick = fillFieldsFromAnalysis;
    bindImportFileUi();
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
    // 先绑定界面再探测角色：角色请求失败/延迟时界面仍可操作，写按钮按只读禁用。
    state.readOnly = true;
    applyReadOnly();
    bind();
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
    loadCaps().catch((e) => setStatus(e.message, true));
    loadWorkflows().catch((e) => setStatus(e.message, true));
  }

  boot();
})();
