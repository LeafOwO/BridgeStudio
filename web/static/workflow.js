// ---------- 工作流 ----------
const SRC_LABEL = {builtin: '内置', user: '我的', custom: '自定义'};
function chipHtml(w){
  const badge = w.default ? '<b class="badge def">默认</b>'
    : `<b class="badge">${SRC_LABEL[w.source] || '我的'}</b>`;
  const lock = w.source === 'builtin' ? ' title="内置工作流，改的话复制到 workflows/custom/ 用同名覆盖"' : '';
  return `<button class="chip${w.default?' isdef':''}" data-id="${esc(w.id)}"${lock}>`
       + `${esc(w.name||w.id)}${badge}</button>`;
}
let workflowListSeq = 0;
async function loadWorkflows(){
  const seq = ++workflowListSeq;
  const r = await api('/api/workflows');
  if(seq !== workflowListSeq) return;
  const list = r.workflows || [];
  const pref = state.wf || r.default || '';
  $('#wfChips').innerHTML = list.map(chipHtml).join('');
  $('#wfChips').querySelectorAll('.chip').forEach(c=>{
    c.onclick = ()=>selectWf(c.dataset.id);
  });
  $('#workflowSearch').hidden = list.length < 5;
  $('#workflowSearch').value = '';
  $('#wfHint').textContent = list.length ? '' : '暂无工作流。选择「配置工作流」导入第一份文件。';
  if(!list.length){
    selection++; state.loading=false; state.wf = state.detail = null;
    $('#activeName').textContent='还未选择工作流';
    $('#wfDesc').textContent = '';
    $('#params').replaceChildren();
    updateSubmit();
  }
  $('#loraWfChips').innerHTML = list.map(w=>
    `<button class="chip" data-id="${esc(w.id)}">${esc(w.name||w.id)}</button>`).join('');
  $('#loraWfChips').querySelectorAll('.chip').forEach(c=>{
    c.onclick = ()=>loadStack(c.dataset.id);
  });
  if(list.length) await selectWf(list.some(w=>w.id===pref) ? pref : list[0].id);
}

let selection = 0;
async function selectWf(id){
  const request = ++selection;
  state.loading = true;
  updateSubmit();
  try{
    const d = await api('/api/workflows?id='+encodeURIComponent(id));
    if(request !== selection) return;
    keepDraft();
    state.wf = id;
    state.detail = d;
    if(typeof loadPresets === 'function') loadPresets('prompt', id);
    document.querySelectorAll('#wfChips .chip').forEach(c=>{
      c.classList.toggle('active', c.dataset.id===id);
      c.setAttribute('aria-pressed', String(c.dataset.id===id));
    });
    $('#wfDesc').textContent = d.description || '';
    renderParams(d);
    renderLoraMini(d);
    restoreDraft(id);
    $('#activeName').textContent = d.name || id;
    $('#validation').hidden = true;
    if($('#tab-lora').classList.contains('active')) loadStack(id);
    else state.loraWf=null;
  }catch(e){ if(request===selection) toast(e.message); }
  finally{ if(request===selection){ state.loading=false; updateSubmit(); } }
}

function renderParams(d){
  const host=$('#params'); host.innerHTML='';
  const fields=(d.fields||[]).filter(f=>f.type!=='loras');
  for(const f of fields){
    if(f.key===d.prompt_slot || f.key==='negative') continue;
    const wrap=document.createElement('div');
    const label=`<label class="f">${esc(f.label||f.key)}</label>`;
    const val = f.default!==undefined&&f.default!==null ? f.default : '';
    if(f.type==='bool'){
      wrap.innerHTML = label + `<input type="checkbox" data-k="${esc(f.key)}" ${['true','1','yes','on'].includes(String(val).toLowerCase())?'checked':''}>`;
    }else if(f.type==='textarea'){
      wrap.className='wide';
      wrap.innerHTML=label+`<textarea data-k="${esc(f.key)}">${esc(val)}</textarea>`;
    }else if(f.type==='seed'){
      wrap.className='wide';
      wrap.innerHTML=label+`<div class="seedRow"><input type="text" inputmode="numeric" data-seed data-k="${esc(f.key)}" value="${esc(val)}"><button title="换一个种子" aria-label="换一个种子">⤨</button></div>`;
      wrap.querySelector('button').onclick=()=>{wrap.querySelector('input').value=randomSeed();};
    }else if(f.type==='select' && Array.isArray(f.options) && f.options.length){
      wrap.innerHTML = label + `<select data-k="${esc(f.key)}">` +
        f.options.map(o=>`<option ${String(o)===String(val)?'selected':''}>${esc(o)}</option>`).join('') + '</select>';
    }else if(['int','float'].includes(f.type)){
      const num = v => (v!==undefined && v!==null && Number.isFinite(Number(v))) ? Number(v) : null;
      const stepValue = num(f.step);
      const step = stepValue===null ? (f.type==='float'?0.1:1) : stepValue;
      const minValue = num(f.min), maxValue = num(f.max);
      wrap.innerHTML = label + `<input type="number" data-k="${esc(f.key)}" value="${esc(val)}" step="${step}"
        ${minValue!==null?`min="${minValue}"`:''} ${maxValue!==null?`max="${maxValue}"`:''}>`;
    }else if(f.type==='image'){
      wrap.innerHTML = label + `<div class="imgpick"><input data-k="${esc(f.key)}" value="${esc(val)}" placeholder="本地路径，或已上传的文件名">
        <button type="button" class="pick">选图</button></div>`;
      const input = wrap.querySelector('input[data-k]');
      const btn = wrap.querySelector('.pick');
      btn.onclick = async ()=>{
        const file = await pickFile();
        if(!file) return;
        if(file.size > 10*1024*1024){ toast('图片太大（上限 10MB）'); return; }
        btn.disabled = true; const old = btn.textContent; btn.textContent = '上传中';
        try{
          const b64 = await fileToBase64(file);
          const r = await api('/api/upload', {method:'POST', body:JSON.stringify({filename:file.name, data:b64})});
          input.value = r.ref;
          btn.textContent = '已上传';
        }catch(e){ btn.textContent = '失败'; toast('上传失败：'+e.message); }
        finally{ btn.disabled = false; setTimeout(()=>{ btn.textContent = old; }, 1500); }
      };
    }else{
      wrap.innerHTML = label + `<input data-k="${esc(f.key)}" value="${esc(val)}">`;
    }
    // 描述文件里的 hint 直接显示在控件下面，否则只有 agent 读得到，人用面板时全靠猜
    if(f.hint) wrap.insertAdjacentHTML('beforeend', `<div class="hint">${esc(f.hint)}</div>`);
    wrap.querySelector('[data-k]').setAttribute('aria-label',f.label||f.key);
    if(f.type==='image') wrap.className='wide';
    host.appendChild(wrap);
  }
  // 提示词默认值：正向填上，反向留空（留空=用工作流默认）
  const pos = (d.fields||[]).find(f=>f.key===d.prompt_slot);
  $('#positive').value = pos?.default ?? '';
  const neg = (d.fields||[]).find(f=>f.key==='negative');
  $('#positive').disabled=!d.prompt_slot;
  $('#positive').placeholder=d.prompt_slot?'描述画面、光线与构图…':'该工作流未绑定正向输入';
  $('#negative').hidden=$('#negativeLabel').hidden=!neg;
  $('#negative').value='';
  $('#dimensions').hidden=!(fieldFor('width')&&fieldFor('height'));
  $('#seedPlan').disabled=!document.querySelector('[data-seed]');
  $('#negative').placeholder = neg && neg.default
    ? `留空则用工作流默认（${String(neg.default).length} chars)`
    : '留空则用默认';
}

function collectParams(){
  const p={};
  const slot = state.detail && state.detail.prompt_slot;
  if(slot) p[slot] = $('#positive').value.trim();
  const negEl = $('#negative');
  if(!negEl.hidden && negEl.value.trim()) p['negative'] = negEl.value.trim();
  document.querySelectorAll('#params [data-k]').forEach(el=>{
    const k=el.dataset.k;
    let v=el.type==='checkbox' ? el.checked : el.value;
    if(el.type==='number' && v!=='') v = Number(v);
    if(v!=='' && !Number.isNaN(v)) p[k]=v;
  });
  // 出图页改过 LoRA 才把整栈带上；没动就保持图里的原样（内部图默认值不被重写）
  if(state.loraDirty){
    const field = draftLoraField(state.detail);
    if(!field || state.loraTarget!==loraTarget(field)) throw Error('LoRA 映射已改变，请重新选择工作流');
    p[field.key] = checkedLoraStack(state.loraStack);
  }
  return p;
}

// 只支持唯一的 LoRA 落点；不能按字段名猜测或把同一栈发送到多个节点。
function draftLoraField(d){
  const fields=d?.fields || [];
  const candidates=fields.filter(f=>f.type==='loras');
  if(candidates.length!==1) return null;
  const [f]=candidates;
  if(f.lora_draft_error || typeof f.key!=='string' || !f.key.trim() ||
     ['__proto__','prototype','constructor','negative',d.prompt_slot].includes(f.key) ||
     !String(f.node??'').trim() || !['loras','lora_name'].includes(f.input)) return null;
  if(fields.some(x=>x!==f && (x.key===f.key || (String(x.node)===String(f.node) && x.input===f.input)))) return null;
  return f;
}
function loraTarget(f){return JSON.stringify([f.key, String(f.node), f.input]);}

function validLoraName(name){
  if(typeof name!=='string' || !name || name.length>512 || /[\x00-\x1f\x7f-\x9f<>:"|?*]/.test(name)) return false;
  return name.replaceAll(String.fromCharCode(92),'/').split('/').every(part=>part && part.length<=255 && part!=='..' && part!=='.' &&
    !/[ .]$/.test(part) && !/^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *(\.|$)/i.test(part));
}

function checkedLoraStack(items, fromHub=false){
  if(!Array.isArray(items) || (fromHub && !items.length) || items.length>128) throw Error('LoRA 栈条数不合法（最多 128 条）');
  const result=[];
  for(const item of items){
    if(!item || typeof item!=='object' || Array.isArray(item) ||
       Object.keys(item).some(key=>!['name','strength','clipStrength','active'].includes(key)) ||
       !validLoraName(item.name) || !Number.isFinite(item.strength) || !Number.isFinite(item.clipStrength) ||
       typeof item.active!=='boolean') throw Error('LoRA 条目无效，请核对相对名、双权重和启用状态');
    const {name,strength,clipStrength,active}=item;
    if(fromHub && (name.includes(String.fromCharCode(92)) || !name.toLowerCase().endsWith('.safetensors'))) throw Error('需要完整的 LoRA 相对文件名');
    result.push({name,strength,clipStrength,active});
  }
  return result;
}

function renderLoraMini(d){
  const f=draftLoraField(d);
  state.loraTarget=f ? loraTarget(f) : null;
  const host=$('#loraCard');
  if(!f){ host.style.display='none'; state.loraStack=null; state.loraDirty=false; return; }
  host.style.display='';
  const arr = f.default_items ?? (Array.isArray(f.default) ? f.default : String(f.default??'').split(',').filter(Boolean));
  state.loraStack = arr.map(x => {
    if (typeof x === 'string') {
      const i = x.lastIndexOf(':');
      const n = i > 0 ? x.slice(0, i) : x;
      const strength = i > 0 ? Number(x.slice(i + 1)) : 1;
      return {name:n.trim(), strength, clipStrength:strength, active:true};
    }
    const strength = Number(x?.strength ?? 1);
    return {name:x?.name || '', strength, clipStrength:Number(x?.clipStrength ?? strength), active:x?.active!==false};
  });
  state.loraDirty = false;      // 换了工作流就回到「跟随默认」
  renderLoraEditor();
}

function renderLoraEditor(){
  const st = state.loraStack || [];
  const host = $('#loraMini');
  $('#loraCount').textContent = st.filter(x=>x.active).length + ' / ' + st.length;
  host.innerHTML = st.map((it,i) =>
    `<div class="loraitem" data-i="${i}">
       <input type="checkbox" data-role="active" ${it.active?'checked':''} style="width:auto">
       <span class="nm" title="${esc(it.name)}" style="${it.active?'':'opacity:.45'}">${esc(it.name)}</span>
       ${[['strength','Model'],['clipStrength','CLIP']].map(([role,label])=>
         `<label class="st">${label}<input type="number" data-role="${role}" aria-label="${esc(it.name)} ${label}" value="${esc(it[role]??'')}" step="any" style="width:68px;display:block"></label>`).join('')}
       <button class="x" data-role="del">✕</button>
     </div>`).join('') || '<div class="hint">空栈（本次出图不带 LoRA）</div>';
  host.querySelectorAll('.loraitem').forEach(el => {
    const i = +el.dataset.i;
    el.querySelector('[data-role=active]').onchange = e => {
      state.loraStack[i].active = e.target.checked; state.loraDirty = true; renderLoraEditor();
    };
    // oninput：边输边记，不等失焦（失焦在手机上经常不触发）
    for(const role of ['strength','clipStrength']){
      el.querySelector(`[data-role=${role}]`).oninput = e => {
        const value=e.target.value;
        state.loraStack[i][role]=value==='' ? null : Number(value);
        state.loraDirty=true;
      };
    }
    el.querySelector('[data-role=del]').onclick = () => {
      state.loraStack.splice(i,1); state.loraDirty = true; renderLoraEditor();
    };
  });
}

let loraAddSearchSeq = 0;
async function searchLoraToAdd(){
  const g = $('#loraAddSearch').value.trim();
  const box = $('#loraAddResults');
  const seq = ++loraAddSearchSeq;
  box.innerHTML = '<div class="hint">搜索中…</div>';
  try{
    const d = await api('/api/lora-list?grep=' + encodeURIComponent(g));
    if(seq !== loraAddSearchSeq) return;
    const inStack = new Set((state.loraStack||[]).map(x => x.name.toLowerCase()));
    box.innerHTML = (d.items||[]).slice(0, 20).map(i => {
      const has = inStack.has((i.name||'').toLowerCase());
      const base = i.base_model ? ` · ${esc(i.base_model)}` : '';
      return `<div class="loraitem"><span class="nm">${esc(i.name)}<div class="hint">${esc(i.dir||'')}${base}</div></span>
        <button data-name="${esc(i.name)}" ${has?'disabled':''}>${has?'已在栈':'加'}</button></div>`;
    }).join('') || '<div class="hint">没找到</div>';
    box.querySelectorAll('button[data-name]').forEach(b => {
      b.onclick = () => {
        state.loraStack = state.loraStack || [];
        state.loraStack.push({name:b.dataset.name, strength:0.7, clipStrength:0.7, active:true});
        state.loraDirty = true; renderLoraEditor(); searchLoraToAdd();
      };
    });
  }catch(e){ if(seq === loraAddSearchSeq) box.innerHTML = `<div class="hint">${esc(e.message)}</div>`; }
}

