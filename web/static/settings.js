// ---------- 插件 / 网络 ----------
// 分组由 manifest 的 group 字段驱动（core / 缺省 extension），未来新插件自动归组。
let extrasSeq=0;
async function loadExtras(snapshot){
  const seq=++extrasSeq;
  try{
    const p=Array.isArray(snapshot?.plugins) ? snapshot : await api('/api/plugins');
    if(seq!==extrasSeq)return;
    const box=$('#pluginBox');
    box.replaceChildren();
    const plugins = Array.isArray(p.plugins) ? p.plugins : [];
    const isCore = x => x.group === 'core';
    const groups = [
      [`核心底座模块（${plugins.filter(isCore).length}）`, isCore],
      [`扩展工作台（${plugins.filter(x => !isCore(x)).length}）`, x => !isCore(x)]
    ];
    for (const [label, match] of groups){
      const rows = plugins.filter(match);
      if(!rows.length) continue;
      const head=document.createElement('div'); head.className='hint'; head.textContent=label;
      box.append(head);
      for (const x of rows){
        const row=document.createElement('div');row.className='kv';
        const title=document.createElement('span'), info=document.createElement('span');
        title.textContent=x.name||x.id;
        info.textContent=`v${x.version} · ${x.commands} 命令`;
        const w=x.worker;
        if(w){
          info.textContent+=` · 独立进程 · ${w.disabled?'已停用':`占用 ${w.active}/${w.max_concurrency}`} · 连续失败 ${w.failures} 次`;
          if(p.can_reset_workers){
            const reset=document.createElement('button');reset.className='link';reset.textContent='重置进程';
            reset.disabled=!!w.active;
            reset.onclick=async()=>{
              reset.disabled=true;
              try{
                await api('/api/meta/restart-worker',{method:'POST',body:JSON.stringify({plugin:x.id})});
                toast('已重置，下次调用将重新启动该插件');
              }catch(e){ toast(e.message); }
              finally{ await loadExtras(); }
            };
            info.append(' ',reset);
          }
        }
        row.append(title,info);box.append(row);
      }
    }
    for (const failure of (Array.isArray(p.errors) ? p.errors : [])){
      const line=document.createElement('div');line.className='hint';line.style.color='var(--err)';
      line.textContent=`${failure.dir}：${failure.error}`;box.append(line);
    }
    if(!box.childElementCount)box.textContent='没有插件';
  }catch(e){
    if(seq!==extrasSeq)return;
    $('#pluginBox').textContent=`读取插件信息失败：${e.message}`;
  }
  try{
    const n=await api('/api/net');
    if(seq!==extrasSeq)return;
    $('#netBox').innerHTML=`<div class="kv"><span>手机地址</span><span>${esc(n.url)}</span></div>`;
  }catch(e){}
}

// ---------- 分享到手机 ----------
async function openShare(){
  const box=$('#share'), body=$('#shareBody');
  box.classList.add('on'); document.body.style.overflow='hidden';
  body.innerHTML='<div class="hint">加载中…</div>';
  try{
    const q=await api('/api/qr');
    const isPngData = typeof q.png === 'string' && /^data:image\/(?:png|webp);base64,[A-Za-z0-9+/=\r\n]+$/.test(q.png);
    const isLocalPath = typeof q.png === 'string' && /^\/(?!\/)[A-Za-z0-9_\-./?=&%]*$/.test(q.png);
    const pngSrc = (isPngData || isLocalPath) ? q.png : '';
    const img = pngSrc
      ? `<img src="${esc(pngSrc)}" alt="手机访问二维码">`
      : `<div class="hint" style="color:var(--warn)">${esc(q.hint||'二维码不可用')}</div>`;
    body.innerHTML = img +
      `<div class="share-url"><input value="${esc(q.lan_url)}" readonly id="shareUrl">
         <button id="shareCopy">复制</button></div>
       <div class="hint">手机连同一个 WiFi，扫码或打开上面的地址即可。这是${q.expires_in||120} 秒内有效的一次性配对链接，用过即失效，别发到公开场合。</div>`;
    const btn=$('#shareCopy');
    if(btn) btn.onclick=async()=>{
      const v=$('#shareUrl').value;
      try{ await navigator.clipboard.writeText(v); toast('已复制'); }
      catch(e){ $('#shareUrl').select(); toast('已选中，按 Ctrl+C'); }
    };
  }catch(e){
    body.innerHTML=`<div class="hint" style="color:var(--err)">${esc(e.message)}</div>`;
  }
}
$('#shareBtn').onclick=openShare;
$('#shareClose').onclick=()=>{ $('#share').classList.remove('on'); document.body.style.overflow=''; };
$('#share').onclick=(e)=>{ if(e.target.id==='share'){ $('#share').classList.remove('on'); document.body.style.overflow=''; } };

// ---------- 版本与更新 ----------
// 只更新设置卡片文本，不弹更新提示或失败弹窗；手动检查与启动检查由服务端单飞合并。
const UPDATE_PROJECT_URL = 'https://github.com/LeafOwO/BridgeStudio';
let updateBusy = false;
let updatePollTimer = 0;
let updatePollCount = 0;

function renderUpdate(d){
  if(!d || typeof d !== 'object') return;
  const status = d.status || 'idle';
  let latest = '尚未检查';
  let hint = '';
  if(status === 'checking'){
    latest = '检查中…';
    hint = '正在检查更新…';
  } else if(status === 'unreachable'){
    latest = '无法链接至 GitHub';
    hint = '暂时无法连接 GitHub；可稍后点击“检查更新”重试。';
  } else if(status === 'ok'){
    latest = d.latest_version || '—';
    hint = d.has_update ? '发现新版本，可到项目主页查看。' : '已是最新版本。';
  }
  const curEl = $('#curVersion'), latestEl = $('#latestVersion'), hintEl = $('#updateHint');
  if(curEl) curEl.textContent = d.current_version || curEl.textContent || '—';
  if(latestEl) latestEl.textContent = latest;
  if(hintEl) hintEl.textContent = hint;
  const releaseEl = $('#updateRelease');
  const notesEl = $('#updateNotes');
  const stepsEl = $('#updateSteps');
  const nameEl = $('#updateReleaseName');
  const mirrorEl = $('#updateMirrorHint');
  const dlBtn = $('#updateDownload');
  if(releaseEl){
    const hasRelease = status === 'ok' && !!(d.release_name || d.release_notes || (Array.isArray(d.manual_steps) && d.manual_steps.length));
    releaseEl.hidden = !hasRelease;
    if(nameEl) nameEl.textContent = d.release_name || (d.latest_version ? ('v' + d.latest_version) : '');
    if(notesEl) notesEl.textContent = d.release_notes || '';
    if(mirrorEl) mirrorEl.textContent = d.mirror_hint || '';
    if(stepsEl && typeof document.createElement === 'function' && typeof stepsEl.replaceChildren === 'function'){
      stepsEl.replaceChildren();
      (Array.isArray(d.manual_steps) ? d.manual_steps : []).forEach(text => {
        const li = document.createElement('li');
        li.textContent = text;
        stepsEl.append(li);
      });
    }
    if(dlBtn) dlBtn.hidden = !(status === 'ok' && d.download_url);
  }
  const btn = $('#updateCheck');
  if(btn){
    btn.disabled = updateBusy || status === 'checking';
    btn.textContent = status === 'checking' ? '检查中…' : '检查更新';
  }
}

async function loadUpdate(trigger=false){
  clearTimeout(updatePollTimer); updatePollTimer = 0;
  if(updateBusy) return;
  if(trigger) updatePollCount = 0;
  updateBusy = true;
  const btn = $('#updateCheck');
  if(btn){ btn.disabled = true; btn.textContent = '检查中…'; }
  let data = null;
  try{
    data = trigger
      ? await api('/api/update/check', {method:'POST', body:'{}', timeout:15000})
      : await api('/api/update/status', {timeout:8000});
  }catch(e){
    data = {status:'unreachable'};
  }finally{
    updateBusy = false;
  }
  if(!data.current_version){
    const curEl = $('#curVersion');
    data.current_version = curEl ? curEl.textContent : '';
  }
  renderUpdate(data);
  if(data && data.download_url) updateDownloadUrl = data.download_url;
  if(data.status === 'checking'){
    updatePollCount += 1;
    if(updatePollCount <= 20) updatePollTimer = setTimeout(()=>loadUpdate(false), 700);
  } else {
    updatePollCount = 0;
  }
}

function openProjectPage(){
  const url = UPDATE_PROJECT_URL;
  if(window.BridgeSDK && typeof window.BridgeSDK.safeOpen === 'function'){
    if(window.BridgeSDK.safeOpen(url, {allowExternal:true})) return;
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

let updateDownloadUrl = UPDATE_PROJECT_URL;
function openUpdateDownloadPage(){
  const url = updateDownloadUrl || UPDATE_PROJECT_URL;
  if(window.BridgeSDK && typeof window.BridgeSDK.safeOpen === 'function'){
    if(window.BridgeSDK.safeOpen(url, {allowExternal:true})) return;
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

const updateCheckBtn = $('#updateCheck');
if(updateCheckBtn) updateCheckBtn.onclick = () => loadUpdate(true);
const updateProjectBtn = $('#updateOpenProject');
if(updateProjectBtn) updateProjectBtn.onclick = openProjectPage;
const updateDownloadBtn = $('#updateDownload');
if(updateDownloadBtn) updateDownloadBtn.onclick = openUpdateDownloadPage;

// ---------- 设置页 ----------
// 等宿主完成面板注册；只用本机权限信号，不查询插件的账号接口。
function renderPanelSettings(panels, localAdmin){
  const card=$('#civitaiAccountCard'), open=$('#openCivitaiAccount');
  if(!card || !open) return;
  const list = Array.isArray(panels) ? panels : [];
  card.hidden=!list.some(p=>p.id==='civitai_hub');
  const local=location.protocol==='http:' && ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
  open.hidden=card.hidden || !local || !localAdmin;
  open.onclick=open.hidden ? null : ()=>sendToPanel('civitai_hub','openAccount',{type:'bridge.civitai.account'});
}

async function loadDev(){
  try{
    const d = await api('/api/dev/status');
    $('#devToggle').checked = !!d.enabled;
    $('#devStats').textContent = d.enabled
      ? `${(d.total_bytes/1024).toFixed(1)} KB · ${d.dir}`
      : '关闭中（不会写任何日志）';
    if(d.enabled) loadLogs();
  }catch(e){}
}
async function loadLogs(){
  try{
    const d = await api('/api/logs?tail=80');
    $('#logBox').textContent = (d.items||[]).map(i => `${i.ts} ${String(i.level).padEnd(5)} [${i.src}] ${i.msg}${i.ctx?(' '+JSON.stringify(i.ctx)):''}`).join(String.fromCharCode(10)) || '(没有日志)';
  }catch(e){ $('#logBox').textContent = '读取失败: ' + e.message; }
}
async function loadLm(status){
  const state = status?.lora_state;
  if (state === "unset" || state === "missing") {
    $("#lmStats").textContent = state === "unset" ? "尚未设置 LoRA 目录" : "LoRA 目录不存在或无法访问";
    return;
  }
  try{
    const d = await api('/api/lora-list?grep=__none__');
    const on = d.manager;
    $('#lmToggle').checked = !!on;
    $('#lmStats').textContent = on
      ? '已检测到 ComfyUI-Lora-Manager，开启后可用封面 / 标签 / 收藏'
      : '没检测到 LoraManager（装好节点后重开本页会自动识别）';
  }catch(e){ $('#lmStats').textContent = 'LoRA 状态读取失败，请重试'; }
}
let defaultWorkflowDraft;
$('#defWfSel').onchange = event => { defaultWorkflowDraft = event.target.value; };
async function loadConfig(){
  try{
    const s = await api('/api/setup/status');
    loadLm(s);
    $('#cfgBox').innerHTML = [
      ['ComfyUI 目录', s.comfy_dir || '（未设置）'],
      ['ComfyUI 状态', s.comfy_up ? '在线' : '离线'],
      ['已注册工作流', s.workflows + ' 个'],
      ['默认工作流', s.default_workflow || '（未设置）']
    ].map(([k,v]) => `<div class="kv"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
    // 默认工作流下拉：当前已注册的工作流
    const r = await api('/api/workflows');
    const sel = $('#defWfSel');
    const cur = s.default_workflow || '';
    sel.innerHTML = '<option value="">（不设默认）</option>' + (r.workflows || [])
      .map(w => `<option value="${esc(w.id)}"${w.id === cur ? ' selected' : ''}>`
        + `${esc(w.name || w.id)}${w.source === 'builtin' ? ' · 内置' : ' · ' + esc(SRC_LABEL[w.source] || w.source || '')}`
        + `${w.prompt_slot ? '' : ' · 无提示词槽位'}`
        + `</option>`).join('') +
      (cur && !(r.workflows || []).some(w => w.id === cur)
        ? `<option value="${esc(cur)}" selected>${esc(cur)} · 当前配置（未列出）</option>` : '');
    if (defaultWorkflowDraft === '' || r.workflows?.some(w => w.id === defaultWorkflowDraft)) {
      sel.value = defaultWorkflowDraft;
    }
    $('#defWfHint').textContent = cur ? '当前默认 · ' + cur : '未设置默认工作流';
  }catch(e){}
}

async function saveDefaultWf(){
  const v = $('#defWfSel').value;
  try{
    await api('/api/config', {method:'POST', body: JSON.stringify({default_workflow: v})});
    if (defaultWorkflowDraft === v) defaultWorkflowDraft = undefined;
    toast(v ? `默认工作流已设为 ${v}` : '已取消默认工作流');
    await loadConfig();
    await loadWorkflows(v);
  }catch(e){ toast(e.message); }
}

$('#saveSetup').onclick = saveSetup;
$('#offlineSetup').onclick = $('#skipSetup').onclick = () => $('#setup').classList.remove('on');
$('#rescan').onclick = () => scanSetup(setupState.picked || '');
$('#selAll').onclick = () => { visibleWfs().forEach(w => setupState.selected.add(w.path)); renderWfList(); };
$('#selNone').onclick = () => { setupState.selected = new Set(); setupState.defaultPath=''; setupState.defaultId=''; renderWfList(); renderDefaultWf(); };
$('#wfSearch').oninput = renderWfList;
$('#wfFolder').onchange = renderWfList;
$('#wfOnlyNew').onchange = renderWfList;
$('#wfImport').onclick = importWfPath;
$('#defaultWf').onchange = () => {
  const v = $('#defaultWf').value || '';
  if(v.startsWith('path:')){ setupState.defaultPath = v.slice(5); setupState.defaultId = ''; }
  else { setupState.defaultId = v; setupState.defaultPath = ''; }
  renderWfList();
};
$('#rerunSetup').onclick = openSetup;
$('#freeVram').onclick = async ()=>{
  const b=$('#freeVram'); b.disabled=true; b.textContent='释放中…';
  try{ await api('/api/free',{method:'POST'}); toast('已请求释放显存'); await refreshStatus(); }
  catch(e){ toast(e.message); }
  finally{ b.disabled=false; b.textContent='释放显存（卸载模型）'; }
};
$('#defWfSave').onclick = saveDefaultWf;
$('#devToggle').onchange = async e => {
  const on = e.target.checked;
  try{
    await api('/api/dev/toggle', {method:'POST', body: JSON.stringify({enabled: on})});
    toast(on ? '开发者模式已开启' : '开发者模式已关闭');
    loadDev();
  }catch(err){
    e.target.checked = !on;
    toast(err.message);
  }
};
$('#logRefresh').onclick = loadLogs;
$('#logClear').onclick = async () => {
  if(!window.confirm('清空所有日志？')) return;
  try{
    await api('/api/logs/clear', {method:'POST'});
    toast('日志已清空'); loadLogs(); loadDev();
  }catch(err){ toast(err.message); }
};
$('#lmToggle').onchange = async e => {
  const on = e.target.checked;
  try{
    await api('/api/config', {method:'POST', body: JSON.stringify({lora_manager: on})});
    toast(on ? '已接管 LoraManager' : '已切回文件扫描');
    loadLm();
  }catch(err){
    e.target.checked = !on;
    toast(err.message);
  }
};

// ---------- 工作流字段编辑 ----------
const FE_TYPES = ['text','textarea','int','float','bool','select','seed','loras','image'];
let feFields = [];
let feSlot = null;
let feLoadedWf = null;
let feLoadSeq = 0;
const fieldDrafts = new Map();

function feResetState(message){
  feFields = [];
  feSlot = null;
  feLoadedWf = null;
  const rows = $('#feRows'); if(rows) rows.innerHTML = '';
  const save = $('#feSave'); if(save) save.disabled = true;
  const msg = $('#feMsg'); if(msg && message !== undefined) msg.textContent = message;
}

function feWfChanged(){
  const wf = $('#feWf').value;
  feLoadSeq += 1;
  const draft = fieldDrafts.get(wf);
  if (draft) {
    feLoadedWf = wf;
    feFields = draft.fields;
    feSlot = draft.slot;
    feRender();
    $('#feSave').disabled = false;
    $('#feMsg').textContent = '已恢复本次编辑的字段';
    return;
  }
  feResetState(wf ? '工作流已切换，尚未载入：请点“载入”后再编辑/保存。' : '先选工作流并点“载入”。');
}

async function feLoadWfList(){
  try{
    const r = await api('/api/workflows');
    const list = (r && Array.isArray(r.workflows)) ? r.workflows : [];
    const sel = $('#feWf');
    const cur = sel.value;
    sel.innerHTML = list.map(w=>`<option value="${esc(w.id)}">${esc(w.name||w.id)}</option>`).join('');
    if(feLoadedWf){
      if(list.some(w=>w.id===feLoadedWf) && sel.value !== feLoadedWf){
        sel.value = feLoadedWf;
      }else if(!list.some(w=>w.id===feLoadedWf)){
        feResetState('已载入的工作流不在列表中，请重新选择并载入。');
      }
    }else if(cur){
      sel.value = cur;
    }
  }catch(e){ $('#feMsg').textContent = '工作流列表加载失败：' + (e && e.message ? e.message : e); }
}

async function feLoad(){
  const wf = $('#feWf').value;
  if(!wf) return;
  const seq = ++feLoadSeq;
  $('#feMsg').textContent = '载入中…';
  try{
    const d = await api('/api/workflow/fields?id='+encodeURIComponent(wf));
    if(seq !== feLoadSeq || $('#feWf').value !== wf) return;
    feFields = (d.fields||[]).map(f=>({...f}));
    fieldDrafts.delete(wf);
    feSlot = d.prompt_slot || null;
    feLoadedWf = wf;
    feRender();
    $('#feSave').disabled = false;
    $('#feMsg').textContent = `${feFields.length} 个字段；prompt_slot = ${feSlot||'（未设置）'}`;
  }catch(e){
    if(seq !== feLoadSeq) return;
    feResetState('载入失败：'+e.message);
  }
}

function rememberFields(){
  if (feLoadedWf) fieldDrafts.set(feLoadedWf, {fields:feFields, slot:feSlot});
}

function feRender(){
  const host = $('#feRows');
  if(!feFields.length){ host.innerHTML = '<div class="hint">这个工作流还没有字段，点“添加字段”。</div>'; return; }
  host.innerHTML = feFields.map((f,i)=>`
    <div class="loraitem" data-i="${i}" style="align-items:flex-start;flex-wrap:wrap">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;flex:1;min-width:0">
        <input data-f="key"  value="${esc(f.key||'')}"  placeholder="key">
        <input data-f="label" value="${esc(f.label||'')}" placeholder="显示名">
        <input data-f="node" value="${esc(f.node||'')}" placeholder="节点 id">
        <input data-f="input" value="${esc(f.input||'')}" placeholder="输入名">
        <select data-f="type">${FE_TYPES.map(t=>`<option ${t===f.type?'selected':''}>${t}</option>`).join('')}</select>
        <input data-f="min" type="number" value="${f.min!==undefined?esc(f.min):''}" placeholder="min（可选）">
        <input data-f="max" type="number" value="${f.max!==undefined?esc(f.max):''}" placeholder="max（可选）">
        <input data-f="step" type="number" value="${f.step!==undefined?esc(f.step):''}" placeholder="step（可选）">
      </div>
      <button class="x" data-role="del">✕</button>
    </div>`).join('');
  host.querySelectorAll('.loraitem').forEach(el=>{
    const i = +el.dataset.i;
    el.querySelectorAll('[data-f]').forEach(inp=>{
      inp.oninput = () => {
        rememberFields();
        const k = inp.dataset.f;
        if(inp.value === '') delete feFields[i][k];
        else feFields[i][k] = (inp.type==='number') ? Number(inp.value) : inp.value;
      };
    });
    el.querySelector('[data-role=del]').onclick = () => { rememberFields(); feFields.splice(i,1); feRender(); };
  });
}

async function feSave(){
  const wf = $('#feWf').value;
  if(!wf) return toast('先选工作流');
  if(!feLoadedWf || wf !== feLoadedWf){
    const msg = '当前工作流尚未载入，已取消保存：请先点“载入”，避免把其他工作流的字段写到这里。';
    $('#feMsg').textContent = msg;
    toast('先载入当前工作流的字段');
    return;
  }
  const fields = feFields.filter(f => (f.key||'').trim());
  const draft = fieldDrafts.get(wf);
  try{
    await api('/api/workflow/fields', {method:'POST', body: JSON.stringify({
      workflow: wf, fields, prompt_slot: feSlot
    })});
    toast('字段已保存');
    if (fieldDrafts.get(wf) === draft) fieldDrafts.delete(wf);
    $('#feMsg').textContent = `已保存 ${fields.length} 个字段`;
    await loadWorkflows();
  }catch(e){ $('#feMsg').textContent = '保存失败：'+e.message; toast(e.message); }
}

$('#feLoad').onclick = feLoad;
$('#feAdd').onclick = () => {
  if(!feLoadedWf || $('#feWf').value !== feLoadedWf){ toast('先载入当前工作流的字段'); return; }
  rememberFields();
  feFields.push({key:'', type:'text', node:'', input:''}); feRender();
};
$('#feSave').onclick = feSave;
$('#feWf').onchange = feWfChanged;
feResetState('先选择工作流并点“载入”，再编辑/保存字段。');
$('#feOpenToolflow').onclick = () => {
  const panels = window.agentBridgePanels;
  const okApi = panels && typeof panels.list === 'function' && typeof panels.open === 'function';
  if (okApi) {
    if (typeof panels.ready === 'function' && !panels.ready()) return toast('插件列表尚未加载完成，请稍后重试');
    if (!panels.list().some(p => p.id === 'toolflow')) return toast('该插件未加载，请查看状态页');
    if (panels.open('toolflow') === false) return toast('该插件未加载，请查看状态页');
    return;
  }
  if (window.BridgeSDK && typeof window.BridgeSDK.safeOpen === 'function') {
    window.BridgeSDK.safeOpen('/plugin/toolflow/');
  } else {
    window.open('/plugin/toolflow/', '_blank', 'noopener,noreferrer');
  }
};


(function groupSettings(){
  const nav = document.getElementById?.('settingsGroups');
  if (!nav?.parentElement?.querySelectorAll) return;
  const sections = [
    ['常规', ['envHealthCard','instanceManagerCard','gitMirrorCard','experience','themePicker','updateCard']],
    ['工作流与模型', ['defWfSel','lmToggle','feOpenToolflow']],
    ['图库', ['shortcutCard']],
    ['插件与账号', ['pluginManageCard','pluginSettingsCard','civitaiAccountCard']],
    ['维护', ['cfgBox','devToggle']]
  ];
  const buttons = sections.map(([label, ids], index) => {
    const button = document.createElement('button');
    button.type = 'button'; button.textContent = label;
    button.onclick = () => {
      buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(i === index)));
      for (const [,group] of sections) for (const id of group) {
        document.getElementById(id)?.closest('.card')?.classList.toggle('settings-away', !ids.includes(id));
      }
    };
    nav.append(button); return button;
  });
  buttons[0].click();
  const exit = document.getElementById('studioExit');
  if (exit && ['localhost','127.0.0.1','[::1]'].includes(location.hostname)) {
    exit.hidden = false;
    exit.onclick = async () => {
      if (!confirm('确认退出 Bridge Studio 后台服务？连接的面板将断开，正在运行的 ComfyUI 保持独立运行。')) return;
      exit.disabled = true;
      try {
        await api('/api/service/exit',{method:'POST',body:JSON.stringify({confirm:'exit-bridge-studio'})});
        exit.textContent = '服务正在退出';
      } catch (error) { exit.disabled = false; toast(error.message); }
    };
  }
  document.getElementById('shelfKeysOpen').onclick = () => {
    document.getElementById('headerSettings').click();
    buttons[2].click(); buttons[2].focus();
  };
})();

