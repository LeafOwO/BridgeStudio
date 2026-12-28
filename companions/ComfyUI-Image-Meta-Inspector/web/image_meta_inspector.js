// Image Meta Inspector · Bridge Studio. 本地解析与显式归库分离；热重载只替换 runtime。
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_TYPE = "ImageMetaInspector";
const VERSION = "3.7";
const RUNTIME_KEY = "__imiRuntime";
const REPORT_PATH = "/image_meta_inspector/report";
const FRAMEWORK_PATH = "/image_meta_inspector/framework";
const RELOAD_PATH = "/image_meta_inspector/reload";
const PUSH_EVENT = "image_meta_inspector.push";
const SETTINGS_KEY = "ImageMetaInspector.framework";
const PANEL_HEIGHT = 216;
const STUDIO = 'http://127.0.0.1:8196';
function studioAddress(raw) {
  if (!raw) return '';
  const u = new URL(raw.includes('://') ? raw : `http://${raw}`);
  if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password || u.pathname !== '/' ||
      u.search || u.hash || ['0', '8190'].includes(u.port)) throw new Error('请输入新版 Studio 的 HTTP(S) 地址和端口');
  return u.origin;
}
const INTAKE_TAB = "__intake";
const SETTINGS_TAB = "__settings";
const META_TAB = "__meta";

// [后端控件名, 标签名]；这些控件仍然存在，只是被隐藏当数据槽用
const VIEWS = [
  ["report_view", "概览"],
  ["positive_view", "正向"],
  ["negative_view", "负向"],
  ["lora_view", "LoRA"],
  ["settings_view", "参数"],
];
const CONTENT_VIEWS = ["positive_view", "negative_view", "lora_view", "settings_view"];

const CSS = `
.imi-wrap,.imi-wrap *{box-sizing:border-box}
.imi-wrap{--ink:#eef1fa;--quiet:#a8b1c8;--accent:#c5b6ff;--edge:#373b4d;display:grid;grid-template-rows:29px minmax(0,1fr) 31px;gap:4px;padding:5px 7px 4px;height:100%;min-height:0;background:#191b25;color:var(--ink);border:1px solid var(--edge);border-radius:10px;font:12px/1.45 system-ui,'Microsoft YaHei',sans-serif;overflow:hidden;isolation:isolate;container-type:inline-size;color-scheme:dark}
.imi-tabs,.imi-foot,.imi-row,.imi-chips,.imi-summary{display:flex;align-items:center;gap:4px;min-width:0}
.imi-tabs{border-bottom:1px solid var(--edge);gap:1px;overflow:auto;scrollbar-width:none}
.imi-wrap button,.imi-wrap input,.imi-wrap textarea{font:inherit;margin:0;line-height:1.35;box-shadow:none;letter-spacing:normal;text-transform:none}
.imi-wrap button{color:var(--quiet);border:1px solid transparent;background:none;padding:3px 7px;min-height:24px;border-radius:6px;white-space:nowrap;cursor:pointer;flex:0 0 auto}
.imi-wrap button:hover:not(:disabled){background:#343849;color:white}
.imi-wrap button:focus-visible,.imi-wrap :is(input,textarea):focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.imi-wrap .imi-tab{height:100%;border-radius:0;padding:3px 6px;border:0;border-bottom:2px solid transparent}
.imi-wrap .imi-tab.active{color:var(--accent);border-color:currentColor;font-weight:650}
.imi-wrap .imi-btn{background:#292d3b;border-color:var(--edge);color:#dce2f1}
.imi-wrap .imi-btn.primary{background:var(--accent);border-color:transparent;color:#211933;font-weight:650;padding-inline:10px}
.imi-wrap .imi-btn.primary:hover:not(:disabled){background:#e0d6ff;color:#161329}
.imi-wrap button:disabled{cursor:default;opacity:.48}
.imi-wrap .spacer{flex:1 0 0}
.imi-wrap .imi-body{overflow:auto;overscroll-behavior:contain;scrollbar-width:thin;padding:1px 2px;min-height:0;scrollbar-color:#474c61 transparent;user-select:text}
.imi-wrap pre{font:12px/1.54 ui-monospace,Consolas,'Microsoft YaHei',monospace;color:#e3e6f1;white-space:pre-wrap;overflow-wrap:anywhere;background:none;margin:0;padding:1px 0;border:none;user-select:text}
.imi-summary{flex-wrap:wrap;margin-bottom:5px}.imi-summary span{padding:2px 6px;background:#282e40;color:#c7d5f6;border-radius:4px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.imi-foot{border-top:1px solid var(--edge);padding-top:4px}.imi-wrap .imi-dot{min-height:20px;width:15px;padding:0;display:grid;place-items:center}
.imi-wrap .imi-dot:before{content:'';width:7px;height:7px;border-radius:50%;background:#858ca3}.imi-wrap .imi-dot.on:before{background:#79dcb4}.imi-wrap .imi-dot.warn:before{background:#eab974}
.imi-status{color:var(--quiet);flex:1 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:11px}
.imi-wrap .ok,.imi-result{color:#87dfc0}.imi-wrap .err{color:#ffac9e}.imi-line,.imi-result{font-size:11px;overflow-wrap:anywhere;line-height:1.45}.imi-wrap .dim{color:var(--quiet)}
.imi-row{gap:6px}.imi-chips{gap:4px;flex-wrap:wrap}.imi-chk{display:flex;align-items:center;gap:4px;background:#272b37;border:1px solid var(--edge);border-radius:5px;cursor:pointer;padding:3px 6px;max-width:100%;overflow-wrap:anywhere}
.imi-chk:has(:checked){border-color:#8273b8;color:#e5dbff;background:#35304d}.imi-chk input{accent-color:var(--accent);inline-size:13px;block-size:13px;flex:none}
.imi-wrap .imi-input,.imi-wrap .imi-area{min-width:0;flex:1 1 auto;background:#11131c;color:var(--ink);border:1px solid var(--edge);border-radius:5px;padding:4px 7px;user-select:text}
.imi-wrap .imi-input{height:25px;width:70px}.imi-wrap .imi-area{resize:none;width:100%;min-height:44px}.imi-wrap .imi-num{max-width:76px}
.imi-meta,.imi-intake{display:flex;flex-direction:column;gap:6px;min-width:0}.imi-meta{height:100%}.imi-intake .imi-summary{margin:0}.imi-meta .imi-row label{min-width:32px;color:var(--quiet)}
.imi-wrap .imi-blank{color:var(--quiet);display:grid;place-items:center;height:100%;text-align:center;font-size:12px}
.imi-wrap .imi-action{position:sticky;bottom:0;background:#191b25;padding:2px 0}
@container(max-width:410px){.imi-wrap .imi-tab{padding-inline:4px}.imi-wrap .imi-btn{padding-inline:5px}.imi-tabs,.imi-foot{gap:2px}.imi-status{font-size:10.5px}}
`;

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (key === "checked") node.checked = !!value;
    else if (key === "value") node.value = value;
    else if (key === "disabled") node.disabled = !!value;
    else node.setAttribute(key, value);
  }
  for (const child of [].concat(children)) {
    if (child) node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function ensureStyles() {
  const style = document.getElementById('imi-styles') || document.createElement('style');
  style.id = 'imi-styles';
  if (style.textContent !== CSS) style.textContent = CSS;
  if (!style.parentNode) document.head.appendChild(style);
}

function graphNodes() {
  return (app.graph && app.graph._nodes) || [];
}

// ---------------------------------------------------------------- runtime

function createRuntime() {
  let probeCache = { ts: 0, data: null };
  let hoveredNode = null;

  function getWidget(node, name) {
    const ws = node && node.widgets ? node.widgets : [];
    for (const w of ws) {
      if (w && w.name === name) return w;
    }
    return null;
  }

  function currentImage(node) {
    const value = getWidget(node, "image")?.value;
    return typeof value === "string" ? value : "";
  }

  // 与后端 request_signature() 完全同构：image \u241f extra_metadata \u241f int(prompt_chars)
  function signatureText(node) {
    const extra = String(getWidget(node, "extra_metadata")?.value ?? "");
    const chars = Math.trunc(Number(getWidget(node, "prompt_chars")?.value ?? 600)) || 0;
    return `${currentImage(node)}\u241f${extra}\u241f${chars}`;
  }

  async function sha256Hex(text) {
    try {
      if (!globalThis.crypto?.subtle) return null;
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
      return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
    } catch (e) {
      return null;
    }
  }

  function stateOf(node) {
    if (!node.__imi) {
      node.__imi = { tab: "report_view", probe: null, scan: null, busy: false, note: "", targets: null, generation: 0, tags: "", receipt: null };
    }
    return node.__imi;
  }

  function labelOf(node) {
    const tab = stateOf(node).tab;
    const found = VIEWS.find(([key]) => key === tab);
    if (found) return found[1];
    if (tab === META_TAB) return "元数据";
    if (tab === INTAKE_TAB) return "入库";
    return "设置";
  }

  function setTab(node, tab) {
    stateOf(node).tab = tab;
    renderPanel(node);
  }

  function setStatus(node, text, kind = "") {
    const st = stateOf(node);
    st.note = text;
    const label = node.__imiStatus;
    if (label) {
      label.textContent = text || "";
      label.className = "imi-status" + (kind ? ` ${kind}` : "");
      label.title = text || "";
    }
    if (node.__imiFallback && kind === "err") {
      const view = getWidget(node, "report_view");
      if (view) view.value = `${text}\n\n${view.value || ""}`.trim();
    }

  }

  function tabsFor(node) {
    const st = stateOf(node);
    const tabs = [...VIEWS, [META_TAB, "元数据"]];
    if (st.scan) tabs.push([INTAKE_TAB, "入库"]);
    return tabs;
  }

  function renderTabs(node) {
    const st = stateOf(node);
    const bar = node.__imiTabs;
    if (!bar) return;
    bar.textContent = "";
    for (const [key, label] of tabsFor(node)) {
      bar.appendChild(el("button", {
        class: `imi-tab${st.tab === key ? " active" : ""}`,
        text: label, "aria-pressed": st.tab === key,
        onclick: () => setTab(node, key),
      }));
    }
    bar.appendChild(el("div", { class: "spacer" }));
    const copyable = VIEWS.some(([key]) => key === st.tab);
    bar.appendChild(el("button", {
      class: "imi-btn",
      text: "复制",
      title: `复制「${labelOf(node)}」全文`,
      disabled: !copyable,
      onclick: () => copyActive(node),
    }));
    bar.appendChild(el("button", {
      class: "imi-btn", text: "复制图片", title: "复制当前原图到剪贴板",
      onclick: async () => {
        try {
          const path = currentImage(node).replace(/\\/g, "/").replace(/ \[input\]$/, "").split("/");
          const filename = path.pop();
          if (!filename) throw Error("请先选择图片");
          const query = new URLSearchParams({filename, subfolder: path.join("/"), type:"input"});
          const res = await api.fetchApi("/view?" + query);
          if (!res.ok) throw Error("原图读取失败");
          await copyPixels(await res.blob());
          setStatus(node, "已复制图片", "ok");
        } catch (error) { setStatus(node, "复制图片失败 · " + error.message, "err"); }
      },
    }));
  }

  function renderBody(node) {
    const st = stateOf(node);
    const body = node.__imiBody;
    if (!body) return;
    body.textContent = "";
    if (st.tab === INTAKE_TAB) {
      body.appendChild(buildIntakeView(node));
      return;
    }
    if (st.tab === SETTINGS_TAB) {
      body.appendChild(buildSettingsView(node));
      return;
    }
    if (st.tab === META_TAB) {
      body.appendChild(buildMetaView(node));
      return;
    }
    const text = String(getWidget(node, st.tab)?.value ?? "");
    body.appendChild(text ? el('pre', { text }) : el('div', { class: 'imi-blank',
      text: currentImage(node) ? '当前分类暂无内容' : '选择或拖入图片，自动解析元数据' }));
  }

  function renderPanel(node) {
    const st = stateOf(node);
    if (node.__imiUploadBtn) {
      node.__imiUploadBtn.disabled = !!st.busy || !currentImage(node);
      node.__imiUploadBtn.textContent = st.busy ? '处理中…' : st.scan ? (st.receipt ? '回执' : '待确认') : '扫描入库';
    }
    renderTabs(node);
    renderBody(node);
    node.setDirtyCanvas?.(true, true);
  }

  function panelText(node) {
    const st = stateOf(node);
    if (st.tab === INTAKE_TAB || st.tab === SETTINGS_TAB || st.tab === META_TAB) return "";
    return String(getWidget(node, st.tab)?.value ?? "");
  }

  async function copyPixels(blob) {
    if (!navigator.clipboard?.write || !window.ClipboardItem) throw Error('需要本机安全页面和剪贴板权限');
    if (!blob || !blob.type.startsWith('image/') || blob.size > 67108864) throw Error('原图无效或超过 64 MiB');
    if (blob.type !== 'image/png') {
      const image = await createImageBitmap(blob);
      try {
        if (image.width * image.height > 32000000) throw Error('原图超过 3200 万像素');
        const canvas = document.createElement('canvas');
        canvas.width = image.width; canvas.height = image.height;
        canvas.getContext('2d').drawImage(image, 0, 0);
        blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
        if (!blob) throw Error('转为 PNG 失败');
      } finally { image.close(); }
    }
    await navigator.clipboard.write([new ClipboardItem({'image/png': blob})]);
  }

  async function copyText(text) {
    if (!text) return false;
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      /* 非安全上下文继续走兜底 */
    }
    const active = document.activeElement;
    let area = null;
    try {
      area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      return document.execCommand("copy");
    } catch (e) {
      return false;
    } finally {
      if (area) area.remove();
      try {
        if (active && typeof active.focus === "function") active.focus();
      } catch (e) {
        /* 元素已移除就算了 */
      }
    }
  }

  async function copyActive(node) {
    const text = panelText(node);
    if (!text) {
      setStatus(node, "没有可复制的内容");
      return;
    }
    const ok = await copyText(text);
    setStatus(node, ok ? `已复制「${labelOf(node)}」` : "复制失败（浏览器拒绝剪贴板权限）", ok ? "ok" : "err");
  }

  // ---------------------------------------------------------------- 框架设置

  let pageSettings;
  function loadSettings() {
    if (pageSettings) return pageSettings;
    let base = "";
    try {
      const old = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}");
      try { base = studioAddress(typeof old?.base === 'string' ? old.base.trim() : ''); } catch { base = ''; }
      if (old?.token || old?.base !== base) localStorage.setItem(SETTINGS_KEY, JSON.stringify({ base }));
    } catch { /* 禁用存储时使用页面内配置 */ }
    return pageSettings = { base, token: "" };
  }

  function saveSettings(patch) {
    pageSettings = { ...loadSettings(), ...patch };
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify({ base: pageSettings.base }));
    } catch { /* 本页仍生效 */ }
    return pageSettings;
  }

  function frameworkBody(extra = {}) {
    const cfg = loadSettings();
    const body = { ...extra };
    if (cfg.base) body.base = cfg.base;
    if (cfg.token) body.token = cfg.token;
    return body;
  }

  async function frameworkCall(extra) {
    const res = await api.fetchApi(FRAMEWORK_PATH, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(frameworkBody(extra)),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      const error = new Error(data.error || `HTTP ${res.status}`);
      error.code = data.code || "";
      error.hint = data.hint || "";
      throw error;
    }
    return data.data;
  }

  async function runProbe(node, force = false) {
    const settings = loadSettings(), original = node.__imi;
    const now = Date.now();
    if (!force && probeCache.data && now - probeCache.ts < 60000) {
      applyProbe(node, probeCache.data);
      return probeCache.data;
    }
    try {
      const data = await frameworkCall({ action: "probe" });
      if (settings !== pageSettings || original !== node.__imi) return;
      probeCache = { ts: Date.now(), data };
      applyProbe(node, data);
      return data;
    } catch (e) {
      const data = { online: false, error: e?.message || String(e), hint: e?.hint || "" };
      if (settings !== pageSettings || original !== node.__imi) return;
      probeCache = { ts: Date.now(), data };
      applyProbe(node, data);
      return data;
    }
  }

  function applyProbe(node, data) {
    stateOf(node).probe = data || null;
    const dot = node.__imiDot;
    if (dot) {
      dot.className = "imi-dot " + (!data ? "off" : data.needs_token ? "warn" : data.online ? "on" : "off");
      dot.title = !data ? "框架未检测"
        : data.needs_token ? `框架在线，但需要 token：${data.hint || ""}`
        : data.online ? `框架在线 ${data.base || ""}${data.version ? ` v${data.version}` : ""}`
        : `框架离线：${data.error || "未启动 Studio"}`;
    }
    if (stateOf(node).busy || stateOf(node).scan) return;
    if (data?.online && !data?.needs_token) {
      setStatus(node, `Studio 在线 · ${(data.libraries || []).filter(l => l.enabled !== false).length} 个库`, 'ok');
    } else if (data?.needs_token) {
      setStatus(node, "Studio 需要令牌 · 点设置", "err");
    } else if (data) {
      setStatus(node, 'Studio 离线 · 可本地解析');
    }
  }

  // ---------------------------------------------------------------- 入库视图

  function invalidateScan(node) {
    const st = stateOf(node);
    st.generation++;
    st.scan = st.receipt = st.targets = null;
    st.tags = '';
    st.busy = false;
    if (st.tab === INTAKE_TAB) st.tab = 'report_view';
    setStatus(node, '');
  }

  function choicesFor(scan) {
    return (scan.libraries || []).filter(lib => lib?.id && lib.enabled !== false);
  }

  function buildIntakeView(node) {
    const st = stateOf(node), scan = st.scan, saved = st.receipt;
    const wrap = el('div', { class: 'imi-intake' });
    const line = (text, kind = 'dim') => el('div', { class: `imi-line ${kind}`, text });
    const button = (text, onclick, primary = false) => el('button', {
      class: `imi-btn${primary ? ' primary' : ''}`, text, onclick, disabled: !!st.busy,
    });
    const libs = choicesFor(scan);
    const names = new Map(libs.map(lib => [lib.id, lib.name || lib.id]));
    const summary = saved ? [
      `资源 #${saved.asset_id}`, saved.duplicate ? '复用原图' : '原图已归库',
      saved.preview_ready ? '预览已生成' : '暂无预览',
    ] : [scan.image.split(/[\\/]/).pop(), scan.size?.join('×'), `${scan.loras || 0} LoRA`,
      scan.sampler?.steps && `${scan.sampler.steps} 步`, scan.sampler?.seed_text && `种子 ${scan.sampler.seed_text}`];
    wrap.appendChild(el('div', { class: 'imi-summary' }, summary.filter(Boolean).map(text => el('span', { text, title: text }))));
    if (saved) {
      for (const r of saved.results || []) {
        const name = names.get(r.library_id) || names.get(r.target) || r.target || '目标库';
        const legacy = {failed:'兼容导出失败', skipped:'兼容导出跳过', written:'兼容导出完成', disabled:'未启用兼容导出'}[r.legacy_status];
        const label = r.indexed ? '已归库' : r.ok ? '已处理' : '未归库';
        wrap.appendChild(line([name, label, legacy].filter(Boolean).join(' · '), r.indexed && r.legacy_status !== 'failed' ? 'ok' : 'err'));
      }
    } else {
      wrap.appendChild(line(scan.libraries_error || (!libs.length ? '没有可用的目标库，请检查 Studio 设置。' : '仅扫描原图，尚未入库。选择要保存的内容：'), libs.length ? 'dim' : 'err'));
      if (scan.warnings?.length) wrap.appendChild(line(scan.warnings.join(' · ')));
    }
    const confirm = button(saved ? '保存标签' : '确认入库', () => submit(node), true);
    const update = () => { confirm.disabled = !!st.busy || (saved ? !saved.tags_ready : !st.targets.length); };
    if (!saved) {
      const chips = el('div', { class: 'imi-chips' });
      for (const lib of libs) {
        const check = el('input', { type: 'checkbox', checked: st.targets.includes(lib.id), disabled: !!st.busy });
        check.addEventListener('change', () => {
          st.targets = st.targets.filter(id => id !== lib.id);
          if (check.checked) st.targets.push(lib.id);
          update();
        });
        chips.appendChild(el('label', { class: 'imi-chk', title: lib.type || lib.id }, [check, names.get(lib.id)]));
      }
      wrap.appendChild(chips);
    }
    const tags = el('input', { class: 'imi-input', 'aria-label': '资源标签', placeholder: '标签，用逗号分隔', value: st.tags,
      disabled: !!st.busy || !!(saved && !saved.tags_ready), oninput: e => { st.tags = e.target.value; } });
    const actions = el('div', { class: 'imi-row imi-action' }, [tags, confirm,
      button('重扫', () => doScan(node)), button(saved ? '完成' : '取消', () => {
        invalidateScan(node);
        renderPanel(node);
        setStatus(node, saved ? `资源 #${saved.asset_id} 已归库` : '已取消，未入库');
      })]);
    update();
    wrap.appendChild(actions);
    if (saved && !saved.tags_ready) wrap.appendChild(line('未取得完整标签，请到 Studio 查看，避免覆盖已有标签。'));
    return wrap;
  }

  function buildSettingsView(node) {
    const cfg = loadSettings();
    const baseInput = el("input", {
      class: "imi-input",
      placeholder: STUDIO,
      value: cfg.base || "",
      title: "Studio 地址；留空使用节点默认地址",
    });
    const tokenInput = el("input", {
      class: "imi-input",
      type: "password",
      placeholder: '输入 Studio 令牌 · 不跟随浏览器登录', autocomplete: 'off', 
      value: cfg.token || "",
      title: "Studio 令牌（仅当前页面有效，不进工作流）",
    });
    baseInput.addEventListener('input', () => { tokenInput.value = ''; });
    return el("div", { class: "imi-meta" }, [
      el("div", { class: "imi-line dim", text: "只记住地址 · 令牌仅在当前页面有效" }),
      el("div", { class: "imi-row" }, [el("label", { text: "地址" }), baseInput]),
      el("div", { class: "imi-row" }, [el("label", { text: "令牌" }), tokenInput]),
      el("div", { class: "imi-row" }, [
        el("button", {
          class: "imi-btn primary",
          text: "保存并测试",
          onclick: async () => {
            let base;
            try { base = studioAddress(baseInput.value.trim()); }
            catch { return setStatus(node, '请填写新版 HTTP(S) 地址和端口，或留空', 'err'); }
            saveSettings({ base, token: tokenInput.value.trim() });
            probeCache = { ts: 0, data: null };
            for (const other of new Set([node, ...graphNodes().filter(n => n.type === NODE_TYPE && n.__imi)])) {
              invalidateScan(other);
              other.__imi.probe = null;
              renderPanel(other);
              runProbe(other, true);
            }
          },
        }),
        el('button', { class: 'imi-btn', text: '热重载', title: '重载节点后端与面板', onclick: () => doReload(node) }),
        el("button", { class: "imi-btn", text: "返回", onclick: () => setTab(node, "report_view") }),
      ]),
    ]);
  }

  function buildMetaView(node) {
    const extra = getWidget(node, "extra_metadata");
    const chars = getWidget(node, "prompt_chars");
    const area = el("textarea", {
      class: "imi-area",
      placeholder: "图片没有元数据时，把 A1111 参数串 / workflow JSON 贴这里（优先按它解析）",
      spellcheck: "false",
    });
    area.value = String(extra?.value ?? "");
    area.addEventListener("input", () => {
      if (extra) extra.value = area.value;
      scheduleRead(node, 500);
    });
    const num = el("input", {
      class: "imi-input imi-num",
      type: "number",
      min: "0",
      max: "20000",
      step: "100",
      value: String(chars?.value ?? 600),
      title: "报告里提示词最多显示多少字符（0 = 全文）",
    });
    num.addEventListener("change", () => {
      if (chars) chars.value = Number(num.value) || 0;
      scheduleRead(node, 200);
    });
    return el("div", { class: "imi-meta" }, [
      area,
      el("div", { class: "imi-row" }, [
        el("span", { class: "imi-line dim", text: "报告字数" }),
        num,
        el("button", { class: "imi-btn", text: "重读", onclick: () => scheduleRead(node, 0) }),
      ]),
    ]);
  }

  // 默认勾选：上次入库的库（后端 default_targets）> 每类型默认库 > 第一个库；
  // 已删除 / 停用的库由 selected / ids 过滤，保证默认值都落在当前可选库上。
  function defaultTargets(libs, preferred) {
    if (!libs || !libs.length) return [];
    const ids = new Set(libs.map((lib) => String(lib.id)));
    const picked = [];
    for (const item of preferred || []) {
      const id = String(item || "");
      if (id && ids.has(id) && !picked.includes(id)) picked.push(id);
    }
    if (picked.length) return picked;
    const defaults = libs.filter((lib) => lib.default);
    return (defaults.length ? defaults : libs.slice(0, 1)).map((lib) => lib.id);
  }

  // 独立于本地报告：切图、推送、修改连接或重挂面板后，旧响应不再改变当前节点。
  async function operation(node, message, work) {
    const st = stateOf(node), image = currentImage(node);
    if (st.busy) return;
    const generation = ++st.generation;
    const active = () => node.__imi === st && st.generation === generation && currentImage(node) === image;
    st.busy = true;
    renderPanel(node);
    setStatus(node, message);
    try {
      await work(active);
    } catch (e) {
      if (active()) {
        if (['scan_mismatch', 'stale_scan', 'image_changed', 'scan_expired', 'scan_required'].includes(e.code)) {
          st.tab = 'report_view';
          st.scan = st.receipt = null;
        }
        setStatus(node, e.code === 'unauthorized' ? '请在设置中填写 Studio 令牌' : e.message || '操作失败，请检查 Studio', 'err');
      }
    } finally {
      if (node.__imi === st && st.generation === generation) {
        if (!active()) invalidateScan(node);
        st.busy = false;
        renderPanel(node);
      }
    }
  }

  async function doScan(node) {
    const st = stateOf(node), image = currentImage(node);
    if (st.busy) return;
    if (!image) return setStatus(node, '请先选择或拖入一张图片', 'err');
    const previous = st.scan?.image === image ? st.targets : null;
    st.scan = st.receipt = null;
    if (st.tab === INTAKE_TAB) st.tab = 'report_view';
    await operation(node, '临时扫描中，尚未入库…', async active => {
      const data = await frameworkCall({ action: 'scan', image });
      if (!active()) return;
      if (!data?.temporary || data.image !== image || !/^[a-f0-9]{64}$/.test(data.content_id)) {
        throw new Error('扫描信息不匹配，请确认节点后端已升级到 3.7');
      }
      const libs = choicesFor(data);
      st.scan = data;
      st.targets = previous === null ? defaultTargets(libs, data.default_targets || data.last_targets) :
        previous.filter(id => libs.some(lib => lib.id === id));
      st.tab = INTAKE_TAB;
      setStatus(node, '扫描完成 · 尚未入库', 'ok');
    });
  }

  async function submit(node) {
    const st = stateOf(node), scan = st.scan, saved = st.receipt;
    if (st.busy || !scan || (saved ? !saved.tags_ready : !st.targets.length)) return;
    if (scan.image !== currentImage(node)) {
      invalidateScan(node);
      renderPanel(node);
      return setStatus(node, '图片已切换，请重新扫描', 'err');
    }
    const tags = [...new Set(st.tags.split(/[,，\n]/).map(t => t.trim()).filter(Boolean))];
    if (tags.length > 64 || tags.some(t => [...t].length > 80)) return setStatus(node, '最多 64 个标签，每个不超过 80 字', 'err');
    await operation(node, saved ? '正在保存标签…' : '正在归库…', async active => {
      if (saved) {
        const data = await frameworkCall({ action: 'tags', asset_id: saved.asset_id, tags });
        if (!active()) return;
        st.tags = data.tags.join(', ');
        return setStatus(node, `资源 #${saved.asset_id} 标签已保存`, 'ok');
      }
      const data = await frameworkCall({ action: 'import', image: scan.image, content_id: scan.content_id, targets: st.targets, tags });
      if (!active()) return;
      if (!data?.asset_id || !data.indexed) throw new Error('未收到归库确认，请检查目标库和资源列表');
      st.receipt = data;
      if (!data.tags_ready) {
        try {
          const full = await frameworkCall({ action: 'asset', asset_id: data.asset_id });
          if (!active()) return;
          data.tags_ready = full.tags_ready;
          data.tags = full.tags;
        } catch { /* 正式归库已完成，保留回执但禁用标签覆盖。 */ }
      }
      st.tags = data.tags_ready ? data.tags.join(', ') : '';
      const partial = data.results?.some(r => !r.indexed || r.legacy_status === 'failed');
      setStatus(node, `资源 #${data.asset_id} 已归库${partial ? ' · 请查看分项结果' : ''}`, partial ? '' : 'ok');
    });
  }

  async function doReload(node) {
    setStatus(node, "热重载中…");
    let note = "已热重载";
    try {
      const res = await api.fetchApi(RELOAD_PATH, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const files = data.data?.files || {};
      const stamp = Object.entries(files).map(([name, at]) => `${name}@${at || "?"}`).join(" · ");
      note = `已热重载 v${data.data?.version || "?"}${stamp ? ` · ${stamp}` : ""}`;
    } catch (e) {
      setStatus(node, `后端重载失败：${e?.message || e}`, "err");
      return;
    }
    try {
      window.__imiReloadNote = note;
      const url = new URL(import.meta.url);
      url.searchParams.set("v", String(Date.now()));
      await import(url.href);
      // 新 runtime 会在下一拍重挂所有本类型节点（旧面板被替换）
    } catch (e) {
      setStatus(node, `前端重载失败：${e?.message || e}（刷新页面也行）`, "err");
    }
  }

  // ---------------------------------------------------------------- 数据填充

  function setView(node, name, text) {
    const view = getWidget(node, name);
    if (view) view.value = text;
    node.setDirtyCanvas?.(true, true);
    if (stateOf(node).tab === name) renderBody(node);
  }

  function clearContentViews(node) {
    for (const name of CONTENT_VIEWS) setView(node, name, "");
  }

  function pickString(...values) {
    for (const value of values) {
      if (typeof value === "string" && value.length > 0) return value;
    }
    return "";
  }

  function fillViews(node, data) {
    if (!data || typeof data !== "object" || Array.isArray(data)) return false;
    const overview = pickString(data.overview, data.category);
    const positive = pickString(data.positive);
    const negative = pickString(data.negative);
    const lora = pickString(data.lora_text, data.lora_tags, data.lora, data.lora_rows);
    const settings = pickString(
      data.settings_text,
      data.settings,
      data.settings_json === "{}" ? "" : data.settings_json
    );
    if (!overview && !positive && !negative && !lora && !settings) return false;
    setView(node, "report_view", overview);
    setView(node, "positive_view", positive);
    setView(node, "negative_view", negative);
    setView(node, "lora_view", lora);
    setView(node, "settings_view", settings);
    const tab = stateOf(node).tab;
    if (tab !== INTAKE_TAB && tab !== SETTINGS_TAB && tab !== META_TAB) renderBody(node);
    return true;
  }

  function bumpToken(node) {
    node.__imiReportRequest?.abort();
    node.__imiReportRequest = null;
    node.__metaInspectorToken = (node.__metaInspectorToken || 0) + 1;
    return node.__metaInspectorToken;
  }

  async function readReport(node, token = bumpToken(node)) {
    if (token !== node.__metaInspectorToken) return;
    const image = currentImage(node);
    if (!image) {
      for (const [name] of VIEWS) setView(node, name, "");
      renderPanel(node);
      return;
    }
    const extra = getWidget(node, "extra_metadata")?.value || "";
    const chars = Number(getWidget(node, "prompt_chars")?.value ?? 600);

    const changedImage = node.__metaInspectorLastImage !== image;
    if (changedImage && stateOf(node).scan && stateOf(node).scan.image !== image) {
      invalidateScan(node);
      renderPanel(node);
    }
    node.__metaInspectorLastImage = image;
    if (changedImage) clearContentViews(node); // 换图先清空；只改附加参数时保留旧内容避免闪烁
    if (stateOf(node).tab !== INTAKE_TAB) setView(node, "report_view", "读取中…");
    try {
      const request = node.__imiReportRequest = new AbortController();
      const res = await api.fetchApi(REPORT_PATH, {
        signal: request.signal,
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image, extra_metadata: extra, prompt_chars: chars }),
      });
      const data = await res.json().catch(() => ({}));
      if (token !== node.__metaInspectorToken) return;
      if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (!fillViews(node, data)) throw new Error("返回数据不完整");
    } catch (e) {
      if (token !== node.__metaInspectorToken) return;
      clearContentViews(node);
      setView(node, "report_view", `元数据读取失败：${e?.message || e}`);
    }
  }

  function scheduleRead(node, delay = 120) {
    clearTimeout(node.__metaInspectorTimer);
    const token = bumpToken(node);
    node.__metaInspectorTimer = setTimeout(() => readReport(node, token), delay);
  }

  // 钩子只做转发，重载后自动指向新 runtime
  function hookWidgets(node) {
    for (const [name, delay] of [["image", 120], ["extra_metadata", 450], ["prompt_chars", 450]]) {
      const widget = getWidget(node, name);
      if (!widget || widget.__imiHooked === true) continue;
      widget.__imiHooked = true;
      const original = widget.callback;
      widget.callback = function () {
        const ret = original?.apply(this, arguments);
        window[RUNTIME_KEY]?.onWidgetChanged?.(node, name, delay);
        return ret;
      };
    }
  }

  function onWidgetChanged(node, name, delay) {
    if (name === 'image') {
      invalidateScan(node);
      for (const [key] of VIEWS) setView(node, key, '');
      renderPanel(node);
    }
    scheduleRead(node, typeof delay === "number" ? delay : 200);
  }

  // ---------------------------------------------------------------- 粘贴 / 拖入图片

  const IMAGE_MIME_ALLOW = new Set(["image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp"]);
  const IMAGE_NAME_RE = /\.(png|jpe?g|webp|bmp|gif)$/i;

  function isImageFile(file) {
    if (!file) return false;
    const type = String(file.type || "").toLowerCase();
    if (type.startsWith("image/")) return IMAGE_MIME_ALLOW.has(type);
    return IMAGE_NAME_RE.test(String(file.name || ""));
  }

  function clipboardImages(data) {
    const out = [];
    if (!data) return out;
    try {
      for (const item of Array.from(data.items || [])) {
        if (item && item.kind === "file") {
          const file = typeof item.getAsFile === "function" ? item.getAsFile() : null;
          if (isImageFile(file)) out.push(file);
        }
      }
    } catch (e) {
      /* 某些浏览器读 items 会抛错，继续走 files 兜底 */
    }
    if (!out.length) {
      try {
        for (const file of Array.from(data.files || [])) {
          if (isImageFile(file)) out.push(file);
        }
      } catch (e) {
        /* 忽略 */
      }
    }
    return out;
  }

  function isEditableTarget(target) {
    return target instanceof HTMLTextAreaElement ||
      (target instanceof HTMLElement && target.isContentEditable) ||
      (target instanceof HTMLInputElement && !["button", "checkbox", "file", "hidden", "image", "radio", "range", "reset", "submit"].includes(target.type));
  }

  // 优先级：当前悬停/选中的本节点 > 鼠标停留过面板的本节点 > 被选中的本节点。
  // 若当前节点是别的图片节点（如 LoadImage），交回前端默认粘贴逻辑，不抢它的图。
  function pasteTargetNode() {
    const nodes = graphNodes();
    const cur = app.canvas?.current_node;
    if (cur && cur.type !== NODE_TYPE) {
      const otherImage = cur.previewMediaType === "image" || (Array.isArray(cur.imgs) && cur.imgs.length > 0);
      if (otherImage) return null;
    }
    if (cur && cur.type === NODE_TYPE && nodes.includes(cur)) return cur;
    if (hoveredNode && nodes.includes(hoveredNode)) return hoveredNode;
    const selected = Object.values(app.canvas?.selected_nodes || {}).filter((n) => n && n.type === NODE_TYPE && nodes.includes(n));
    return selected.length ? selected[selected.length - 1] : null;
  }

  async function ingestImageFile(node, file, source = "粘贴") {
    const widget = getWidget(node, "image");
    if (!widget) {
      setStatus(node, `${source}失败：节点缺少 image 控件`, "err");
      return;
    }
    if (node.isUploading) {
      setStatus(node, `正在上传另一张图片，${source}已忽略`, "");
      return;
    }
    // A pending upload belongs to this graph and selection, not just a reusable node id.
    const graph = app.graph;
    const workflow = app.workflowManager?.activeWorkflow;
    const original = widget.value;
    const current = () => graph === app.graph && workflow === app.workflowManager?.activeWorkflow &&
      graphNodes().includes(node) && getWidget(node, 'image') === widget && widget.value === original;
    node.isUploading = true;
    setStatus(node, `正在上传${source}图片…`, "");
    try {
      const body = new FormData();
      body.append("image", file, file.name || "clipboard.png");
      body.append("type", "input");
      const res = await api.fetchApi("/upload/image", { method: "POST", body });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json().catch(() => ({}));
      if (!current()) return;
      if (!data?.name) throw new Error("上传响应缺少文件名");
      const path = data.subfolder ? `${data.subfolder}/${data.name}` : data.name;
      const values = widget.options?.values;
      if (Array.isArray(values) && !values.includes(path)) values.push(path);
      const old = widget.value;
      widget.value = path;
      try {
        widget.callback?.call(widget, path);
      } catch (e) {
        console.warn("[ImageMetaInspector] image widget callback failed:", e);
      }
      try {
        node.onWidgetChanged?.(widget.name, path, old, widget);
        if (app.workflowManager?.activeWorkflow === workflow) workflow?.changeTracker?.captureCanvasState?.();
      } catch (e) {
        /* 记录工作流改动失败不影响解析 */
      }
      setStatus(node, `已${source}图片：${data.name}`, "ok");
    } catch (e) {
      if (current()) setStatus(node, `${source}图片失败：${e?.message || e}`, "err");
    } finally {
      node.isUploading = false;
    }
  }

  function handlePaste(event) {
    if (!event || event.defaultPrevented || event.__imiHandled) return;
    const data = event.clipboardData;
    const files = clipboardImages(data);
    if (!files.length) return;
    const node = pasteTargetNode();
    if (!node) return;
    // 可编辑控件里如果剪贴板同时带文本（例如从网页复制图文），让浏览器走普通文本粘贴。
    let text = "";
    try {
      text = String(data.getData?.("text/plain") || "").trim();
    } catch (e) {
      text = "";
    }
    if (isEditableTarget(event.target) && text) return;
    event.__imiHandled = true;
    event.preventDefault();
    event.stopImmediatePropagation?.();
    void ingestImageFile(node, files[0], "粘贴");
  }

  function bindNodeSurface(node) {
    const wrap = node.__imiWrap;
    if (!wrap || wrap.__imiBound) return;
    wrap.__imiBound = true;
    wrap.addEventListener("pointerenter", () => { hoveredNode = node; });
    wrap.addEventListener("pointerleave", () => { if (hoveredNode === node) hoveredNode = null; });
    wrap.addEventListener("dragover", (event) => {
      const types = Array.from(event.dataTransfer?.types || []);
      if (!types.includes("Files")) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
    });
    wrap.addEventListener("drop", (event) => {
      const files = Array.from(event.dataTransfer?.files || []).filter(isImageFile);
      if (!files.length) return;
      event.preventDefault();
      event.stopPropagation();
      hoveredNode = node;
      void ingestImageFile(node, files[0], "拖入");
    });
  }

  // ---------------------------------------------------------------- 推送

  function resolveNodes(nodeId) {
    const all = graphNodes().filter((n) => n && n.type === NODE_TYPE);
    if (nodeId !== undefined && nodeId !== null && nodeId !== "") {
      const hit = all.find((n) => String(n.id) === String(nodeId));
      if (hit) return [hit];
    }
    const selected = Object.values(app.canvas?.selected_nodes || {}).filter((n) => n && n.type === NODE_TYPE);
    if (selected.length) return selected;
    const hover = app.canvas?.node_over;
    if (hover && hover.type === NODE_TYPE) return [hover];
    if (all.length === 1) return all;
    return all.length ? [all[all.length - 1]] : [];
  }

  function applyPush(node, detail) {
    clearTimeout(node.__metaInspectorTimer);
    bumpToken(node);
    invalidateScan(node);
    const fields = (detail && detail.fields) || {};
    let tab = null;
    if (typeof fields.image === "string" && fields.image) {
      const widget = getWidget(node, "image");
      const values = widget?.options?.values;
      if (!Array.isArray(values) || values.includes(fields.image)) {
        if (widget && widget.value !== fields.image) {
          widget.value = fields.image;
          for (const [key] of VIEWS) setView(node, key, '');
          if (Object.keys(fields).length === 1) scheduleRead(node);
        }
      }
    }
    if (typeof fields.extra_metadata === "string") {
      const widget = getWidget(node, "extra_metadata");
      if (widget) widget.value = fields.extra_metadata;
      scheduleRead(node, 250);
    }
    if (typeof fields.overview === "string") {
      setView(node, "report_view", fields.overview);
      tab = tab || "report_view";
    }
    if (typeof fields.positive === "string") {
      setView(node, "positive_view", fields.positive);
      tab = "positive_view";
    }
    if (typeof fields.negative === "string") {
      setView(node, "negative_view", fields.negative);
      tab = tab || "negative_view";
    }
    if (typeof fields.lora_rows === "string") {
      setView(node, "lora_view", fields.lora_rows);
      tab = tab || "lora_view";
    }
    if (typeof fields.settings === "string") {
      setView(node, "settings_view", fields.settings);
      tab = tab || "settings_view";
    }
    if (tab) setTab(node, tab);
    else renderPanel(node);

    const source = detail?.source ? `${detail.source} ` : "";
    const title = detail?.title ? `：${detail.title}` : "";
    const keys = Object.keys(fields);
    setStatus(node, `收到${source}推送${title}（${keys.join(" / ")}）`, "ok");
  }

  function handlePush(detail) {
    const nodes = resolveNodes(detail?.node_id);
    if (!nodes.length) {
      console.warn("[ImageMetaInspector] 收到推送但没有可接收的节点");
      return 0;
    }
    for (const node of nodes) {
      try {
        applyPush(node, detail || {});
      } catch (e) {
        console.warn("[ImageMetaInspector] 应用推送失败：", e);
      }
    }
    return nodes.length;
  }

  // ---------------------------------------------------------------- 节点装配

  function markDisplayOnly(view, label) {
    if (!view) return;
    view.serialize = false;
    if (view.options) {
      view.options.serialize = false;
      view.options.hidden = true;
    }
    view.hidden = true;
    view.serializeValue = async () => undefined;
    view.label = label;
  }

  function hideNative(view) {
    if (!view) return;
    if (view.options) view.options.hidden = true;
    view.hidden = true; // 值照常序列化 / 照常发给 /prompt，只是不画出来
  }

  function showNative(view) {
    if (!view) return;
    if (view.options) view.options.hidden = false;
    view.hidden = false;
  }

  function buildPanel(node) {
    ensureStyles();
    const wrap = el("div", { class: "imi-wrap" });
    const tabs = el("div", { class: "imi-tabs" });
    const body = el("div", { class: "imi-body" });
    const dot = el("button", { class: "imi-dot off", title: "点一下重新探活", onclick: () => runProbe(node, true) });
    const status = el('div', { class: 'imi-status', role: 'status', 'aria-live': 'polite' });
    const upload = el('button', { class: 'imi-btn primary', text: '扫描入库', title: '临时扫描，确认后才写入资源库',
      onclick: () => stateOf(node).scan ? setTab(node, INTAKE_TAB) : doScan(node) });
    const openBtn = el('button', { class: 'imi-btn', text: 'Studio ↗', title: '打开 Bridge Studio',
      onclick: () => window.open(loadSettings().base || studioAddress(stateOf(node).probe?.base) || STUDIO, '_blank', 'noopener,noreferrer') });
    const gear = el('button', { class: 'imi-btn', text: '设置', title: '连接设置和热重载',
      onclick: () => setTab(node, stateOf(node).tab === SETTINGS_TAB ? 'report_view' : SETTINGS_TAB) });
    wrap.append(tabs, body, el('div', { class: 'imi-foot' }, [dot, status, openBtn, gear, upload]));
    node.__imiTabs = tabs;
    node.__imiBody = body;
    node.__imiDot = dot;
    node.__imiStatus = status;
    node.__imiUploadBtn = upload;
    node.__imiWrap = wrap;
  }

  function attachPanel(node) {
    buildPanel(node);
    bindNodeSurface(node);
    let widget = null;
    try {
      widget = node.addDOMWidget?.("imi_panel", "IMI_PANEL", node.__imiWrap, {
        serialize: false,
        hideOnZoom: true,
        getMinHeight: () => PANEL_HEIGHT,
        getMaxHeight: () => 480,
        margin: 4,
      });
    } catch (e) {
      widget = null;
    }
    if (!widget) {
      node.__imiFallback = true;
      for (const [name] of VIEWS) showNative(getWidget(node, name));
      showNative(getWidget(node, "extra_metadata"));
      showNative(getWidget(node, "prompt_chars"));
      try {
        const btn = node.addWidget('button', '打开 Studio 入库', null,
          () => window.open(loadSettings().base || STUDIO, '_blank', 'noopener,noreferrer'), { serialize: false });
        if (btn) {
          btn.serialize = false;
          btn.__imiFallbackButton = true;
        }
      } catch (e) {
        /* 连按钮都加不上就只剩原生框 */
      }
      return;
    }
    widget.serialize = false;
    renderPanel(node);
    // DOM 控件的外层宽度由前端在挂载时按默认节点宽度量一次，之后不随节点缩放；
    // 这里把内容层显式撑到节点宽度，并在节点 resize 时同步（否则面板永远是 min-content 宽）。
    const prevResize = node.__imiPrevResize = node.onResize;
    node.onResize = node.__imiResize = function (...args) {
      prevResize?.apply(this, args);
      syncPanelSize(this);
    };
    syncPanelSize(node);
  }

  function dropWidget(node, widget) {
    if (!widget) return;
    try {
      if (typeof node.ensureWidgetRemoved === "function") {
        node.ensureWidgetRemoved(widget); // removeWidget + 清理 widgetValueStore
        return;
      }
      if (typeof node.removeWidget === "function") {
        node.removeWidget(widget);
        return;
      }
    } catch (e) {
      /* 老前端没有这两个方法，走下面的兜底 */
    }
    const list = node.widgets || [];
    const index = list.indexOf(widget);
    if (index >= 0) list.splice(index, 1);
    try {
      widget.onRemove?.();
    } catch (e) {
      /* 忽略 */
    }
  }

  function unmount(node) {
    clearTimeout(node.__imiMountTimer);
    clearTimeout(node.__imiSizeTimer);
    if (hoveredNode === node) hoveredNode = null;
    if (node.__imiResize && node.onResize === node.__imiResize) node.onResize = node.__imiPrevResize;
    node.__imiResize = node.__imiPrevResize = node.__imiUploadBtn = null;
    clearTimeout(node.__metaInspectorTimer);
    bumpToken(node);
    const widgets = node.widgets || [];
    const panel = widgets.find((w) => w && w.name === "imi_panel");
    if (panel) dropWidget(node, panel);
    for (const widget of widgets.slice()) {
      if (widget?.__imiFallbackButton) dropWidget(node, widget);
    }
    const wrap = node.__imiWrap;
    if (wrap?.parentNode) wrap.parentNode.removeChild(wrap);
    node.__imiWrap = null;
    node.__imiTabs = null;
    node.__imiBody = null;
    node.__imiStatus = null;
    node.__imiDot = null;
    node.__imi = null;
    node.__imiVersion = "";
    node.__imiFallback = false;
    node.setDirtyCanvas?.(true, true);
  }

  function mount(node, force = false, note = "") {
    if (!node) return;
    if (!force && node.__imiVersion === VERSION) return;
    const previousTab = node.__imi?.tab || "";
    unmount(node);
    const st = stateOf(node);
    if (previousTab && tabsFor(node).some(([key]) => key === previousTab)) st.tab = previousTab;
    markDisplayOnly(getWidget(node, "report_view"), "概览");
    markDisplayOnly(getWidget(node, "positive_view"), "正向");
    markDisplayOnly(getWidget(node, "negative_view"), "负向");
    markDisplayOnly(getWidget(node, "lora_view"), "LoRA");
    markDisplayOnly(getWidget(node, "settings_view"), "参数");
    attachPanel(node);
    if (!node.__imiFallback) {
      hideNative(getWidget(node, "extra_metadata"));
      hideNative(getWidget(node, "prompt_chars"));
    }
    hookWidgets(node);
    node.__imiVersion = VERSION;
    clampHeight(node);
    node.__imiMountTimer = setTimeout(() => {
      syncPanelSize(node);
      runProbe(node);
    }, 300);
    if (currentImage(node)) scheduleRead(node);
    if (note) setStatus(node, note, "ok");
  }

  function syncPanelSize(node) {
    const wrap = node?.__imiWrap;
    if (!wrap) return;
    const width = Math.max(260, Math.round((node.size ? node.size[0] : 460) - 14));
    const px = `${width}px`;
    if (wrap.style.width !== px) wrap.style.width = px;
  }

  function clampHeight(node) {
    try {
      const computed = node.computeSize?.();
      if (!computed) return;
      // 面板加高后节点最小尺寸要跟着抬，否则面板会被裁掉；最小宽度也顺手拉到 520。
      const current = node.size || [0, 0];
      const minH = Math.ceil(computed[1] || 0);
      const wantW = Math.max(current[0] || 0, 380, Math.ceil(computed[0] || 0));
      const wantH = Math.max(current[1] || 0, minH);
      if (wantW !== current[0] || wantH !== current[1]) {
        node.setSize?.([wantW, wantH]);
      }
      syncPanelSize(node);
    } catch (e) {
      /* 尺寸算不出来就按默认 */
    }
  }

  function onConfigure(node) {
    if (!node.__imiVersion) mount(node);
    else { invalidateScan(node); renderPanel(node); }
    clearTimeout(node.__imiSizeTimer);
    node.__imiSizeTimer = setTimeout(() => syncPanelSize(node), 60);
    if (currentImage(node)) scheduleRead(node, 60);
  }

  function onExecuted(node, message) {
    clearTimeout(node.__metaInspectorTimer);
    const token = bumpToken(node);
    let sections = null;
    try {
      const raw = message?.sections?.[0];
      sections = raw ? JSON.parse(raw) : null;
    } catch (e) {
      sections = null;
    }
    const executedSignature = message?.request_signature?.[0];
    if (!sections || typeof executedSignature !== "string" || !executedSignature) {
      clearContentViews(node);
      scheduleRead(node);
      return;
    }
    sha256Hex(signatureText(node))
      .then((current) => {
        if (token !== node.__metaInspectorToken) return;
        if (current && current === executedSignature) {
          if (!fillViews(node, sections)) scheduleRead(node);
        } else {
          scheduleRead(node);
        }
      })
      .catch(() => scheduleRead(node));
  }

  return {
    version: VERSION,
    mount,
    unmount,
    onConfigure,
    onExecuted,
    onWidgetChanged,
    handlePush,
    handlePaste,
    resolveNodes,
    // 纯逻辑入口同时暴露给离线回归测试与面板调试。
    isImageFile,
    pasteTargetNode,
    bindNodeSurface,
  };
}

// ---------------------------------------------------------------- bootstrap

window[RUNTIME_KEY] = createRuntime();
window.__imiVersion = VERSION;

if (!window.__imiPasteBound) {
  window.__imiPasteBound = true;
  // 捕获阶段先于 ComfyUI 核心的粘贴处理：只有剪贴板里是图片、且目标是本节点时才接管，
  // 其余情况原样放行（文本、工作流 JSON、别的图片节点都不受影响）。
  window.addEventListener("paste", (event) => {
    window[RUNTIME_KEY]?.handlePaste?.(event);
  }, true);
}

if (!window.__imiBound) {
  window.__imiBound = true;

  api.addEventListener(PUSH_EVENT, (event) => {
    window[RUNTIME_KEY]?.handlePush?.(event?.detail || {});
  });

  app.registerExtension({
    name: "ImageMetaInspector.Display",
    async beforeRegisterNodeDef(nodeType, nodeData) {
      if (nodeData.name !== NODE_TYPE) return;

      const onNodeCreated = nodeType.prototype.onNodeCreated;
      nodeType.prototype.onNodeCreated = function () {
        onNodeCreated?.apply(this, arguments);
        try {
          this.color = "#40385d";
          this.bgcolor = "#242432";
        } catch (e) {
          /* 主题不支持就跳过 */
        }
        window[RUNTIME_KEY]?.mount?.(this);
      };

      const onConfigure = nodeType.prototype.onConfigure;
      nodeType.prototype.onConfigure = function () {
        onConfigure?.apply(this, arguments);
        window[RUNTIME_KEY]?.onConfigure?.(this);
      };

      const onExecuted = nodeType.prototype.onExecuted;
      nodeType.prototype.onExecuted = function (message) {
        onExecuted?.apply(this, arguments);
        window[RUNTIME_KEY]?.onExecuted?.(this, message);
      };

      const onRemoved = nodeType.prototype.onRemoved;
      nodeType.prototype.onRemoved = function () {
        onRemoved?.apply(this, arguments);
        window[RUNTIME_KEY]?.unmount?.(this);
      };
    },
  });
} else {
  // 热重载：新 runtime 已就位，把图里已有的本类型节点重挂一遍
  setTimeout(() => {
    const runtime = window[RUNTIME_KEY];
    const note = window.__imiReloadNote || "";
    window.__imiReloadNote = "";
    for (const node of graphNodes()) {
      if (node && node.type === NODE_TYPE) runtime.mount(node, true, note);
    }
  }, 30);
}
