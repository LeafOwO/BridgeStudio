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
// A direct LoRA chip choice wins over an older workflow detail response.
let loraChoiceSeq = 0;
async function loadWorkflows(preferred, keepSelection=false){
  const seq = ++workflowListSeq;
  const r = await api('/api/workflows');
  if(seq !== workflowListSeq) return;
  const list = r.workflows || [];
  const pref = preferred || state.wf || r.default || '';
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
    globalThis.ComposerLayout?.sync();
    updateSubmit();
  }
  const editable = list.filter(w=>w.has_default_lora);
  state.defaultLoraWorkflows = new Map(editable.map(w=>[w.id, w.name || w.id]));
  const tab = $('#defaultLoraTab');
  if(tab.hidden !== !editable.length){
    tab.hidden = !editable.length;
    globalThis.BridgeDirectory?.refreshTabs();
  }
  if(!state.defaultLoraWorkflows.has(state.loraWf)) state.loraWf = null;
  $('#loraWfChips').innerHTML = editable.map(w=>
    `<button class="chip" data-id="${esc(w.id)}">${esc(w.name||w.id)}</button>`).join('');
  $('#loraWfChips').querySelectorAll('.chip').forEach(c=>{
    c.onclick = ()=>{
      loraChoiceSeq++;
      return loadStack(c.dataset.id);
    };
  });
  if(!state.loraWf && $('#tab-lora').classList.contains('active') && (!list.length || keepSelection)){
    openDefaultLora();
  }
  // A tool panel may have imported a workflow while the editor holds unsaved changes.
  if(keepSelection && list.some(w=>w.id===state.wf)){
    for(const [selector,id] of [['#wfChips',state.wf],['#loraWfChips',state.loraWf]]){
      $(selector).querySelectorAll('.chip').forEach(c=>{
        c.classList.toggle('active',c.dataset.id===id);
        c.setAttribute('aria-pressed',String(c.dataset.id===id));
      });
    }
    return;
  }
  if(list.length) await selectWf(list.some(w=>w.id===pref) ? pref : list[0].id);
}

let selection = 0;
async function selectWf(id){
  const request = ++selection;
  const loraChoice = loraChoiceSeq;
  const caption=$('#flowTitle');
  if(caption) caption.textContent='正在加载工作流…';
  state.loading = true;
  updateSubmit();
  try{
    const d = await api('/api/workflows?id='+encodeURIComponent(id));
    if(request !== selection) return;
    const record = await globalThis.StudioEdits?.read(id);
    if(request !== selection) return;
    keepDraft();
    globalThis.StudioEdits?.leave();
    state.wf = id;
    state.detail = d;
    imagePreviews.clear();
    const title=$('#flowTitle');
    if(title) title.textContent=d.name || id;
    const browser=$('#modelBrowser');
    if(browser) {browser.hidden=true;$('#addModel')?.setAttribute?.('aria-expanded','false');}
    loraAddSearchSeq++;
    if(typeof loadPresets === 'function') loadPresets('prompt', id);
    document.querySelectorAll('#wfChips .chip').forEach(c=>{
      c.classList.toggle('active', c.dataset.id===id);
      c.setAttribute('aria-pressed', String(c.dataset.id===id));
    });
    $('#wfDesc').textContent = d.description || '';
    renderParams(d);
    renderLoraMini(d);
    globalThis.StudioEdits?.prepare(record,id);
    restoreDraft(id);
    globalThis.StudioEdits?.enter(record,id);
    $('#activeName').textContent = d.name || id;
    $('#validation').hidden = true;
    globalThis.ComposerLayout?.sync();
    if(loraChoice === loraChoiceSeq){
      state.loraWf=null;
      if($('#tab-lora').classList.contains('active')) openDefaultLora();
    }
  }catch(e){ if(request===selection){ if(caption) caption.textContent=state.detail?.name || '选择工作流';toast(e.message); } }
  finally{ if(request===selection){ state.loading=false; updateSubmit(); } }
}

// ---------- 参数区（字段 / 分组 / 变体 / 隐藏） ----------
function currentVariant(d){
  const vf = d && d.variant_field;
  if(!vf) return '';
  const el = [...document.querySelectorAll('#params [data-k]')].find(x=>x.dataset.k===vf);
  if(el) return String(el.value ?? '');
  const f = (d.fields||[]).find(x=>x.key===vf);
  return String((f && f.default) ?? d.default_variant ?? '');
}
function fieldVisibleInVariant(f, variant){
  if(!f) return false;
  if(!Array.isArray(f.variants) || !f.variants.length) return true;
  return f.variants.map(String).includes(String(variant||''));
}

// 缩略图仅来自本次明确选取的文件或图库项，工作流里的文件名不能直接用作 URL。
const imagePreviews = new Map();
function activeImageSlots(){
  const d=state.detail, variant=currentVariant(d);
  const controls=new Map([...document.querySelectorAll('#params .imgpick [data-k]')].map(el=>[el.dataset.k,el]));
  return (d?.fields||[]).filter(f=>f.type==='image'&&!f.hidden&&fieldVisibleInVariant(f,variant))
    .map(f=>({f,input:controls.get(f.key)})).filter(s=>s.input&&!s.input.closest('[hidden]'));
}
function refreshImageSlots(){
  const slots=activeImageSlots();
  for(const {f,input} of slots){
    const row=input.closest('.imgpick');
    const preview=row.querySelector('img');
    const src=imagePreviews.get(input.value);
    preview.hidden=!src;
    if(!src)preview.removeAttribute('src');
    else if(preview.getAttribute('src')!==src)preview.src=src;
    row.querySelector('.swap').hidden=!f.image_role||
      !slots.some(s=>s.f!==f&&s.f.image_role===f.image_role);
  }
}
function imageSlotSnapshot(input){
  const d=state.detail, rev=selection, variant=currentVariant(d), value=input.value;
  const instance=$('#instanceSel')?.value;
  return ()=>rev===selection&&state.detail===d&&!state.loading&&input.isConnected&&
    instance===$('#instanceSel')?.value&&currentVariant(d)===variant&&
    !input.closest('[hidden]')&&input.value===value;
}
function chooseImageSlot(slots,title){
  if(slots.length<2)return Promise.resolve(slots[0]);
  return new Promise(resolve=>{
    const dialog=document.createElement('dialog');
    dialog.className='imageTargets';
    dialog.setAttribute('aria-label',title);
    const heading=document.createElement('strong');
    heading.textContent=title;
    dialog.append(heading);
    let selected;
    for(const slot of slots){
      const button=document.createElement('button');
      button.type='button';
      button.textContent=(slot.f.label||slot.f.key)+' · '+(slot.input.value||'尚未选图');
      button.onclick=()=>{selected=slot;dialog.close();};
      dialog.append(button);
    }
    const cancel=document.createElement('button');
    cancel.type='button';cancel.textContent='取消';cancel.onclick=()=>dialog.close();
    dialog.append(cancel);
    dialog.onclose=()=>{dialog.remove();resolve(selected);};
    document.body.append(dialog);dialog.showModal();
  });
}
async function swapImageSlot(input,role){
  const live=imageSlotSnapshot(input);
  const others=activeImageSlots().filter(s=>s.input!==input&&s.f.image_role===role);
  const target=await chooseImageSlot(others,'与哪个输入交换？');
  if(!target||!live()||!target.input.isConnected||target.input.closest('[hidden]'))return;
  if(!input.value.trim()||!target.input.value.trim())return toast('请先为两个输入选图');
  saveUndo();
  [input.value,target.input.value]=[target.input.value,input.value];
  for(const el of [input,target.input])el.dispatchEvent(new Event('input',{bubbles:true}));
  toast('已交换图片 · 可撤回');
}
function fillImageSlot(input,ref,src){
  saveUndo();
  if(src){
    imagePreviews.set(ref,src);
    if(imagePreviews.size>32)imagePreviews.delete(imagePreviews.keys().next().value);
  }else imagePreviews.delete(ref);
  input.value=ref;
  input.dispatchEvent(new Event('input',{bubbles:true}));
}
async function imageThumbnail(file, limit=128){
  const bitmap=await createImageBitmap(file);
  try{
    const canvas=document.createElement('canvas');
    const scale=Math.min(1,limit/Math.max(bitmap.width,bitmap.height));
    canvas.width=Math.max(1,Math.round(bitmap.width*scale));
    canvas.height=Math.max(1,Math.round(bitmap.height*scale));
    canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
    return canvas.toDataURL('image/png');
  }finally{bitmap.close();}
}

// Preserve the graph or draft value even when the browser would select option 0.
function setLookupValue(control,value){
  const v=String(value??'');
  if(v&&![...control.options].some(o=>o.value===v)){
    const missing=new Option('不可用 · '+v,v);
    missing.dataset.missing='1';control.add(missing);
  }
  control.value=v;
  control.onchange();
}
function makeParamField(f, d){
  const wrap=document.createElement('div');
  wrap.dataset.fkey=f.key;
  if(Array.isArray(f.variants) && f.variants.length){
    wrap.dataset.variants=JSON.stringify(f.variants.map(String));
  }
  const label=`<label class="f">${esc(f.label||f.key)}</label>`;
  const val = f.default!==undefined&&f.default!==null ? f.default : '';
  const choices = Array.isArray(f.choices) ? f.choices.filter(c=>c && typeof c==='object') : [];
  if(choices.length){
    wrap.innerHTML = label + `<select data-k="${esc(f.key)}">` +
      choices.map(c=>{
        const v = String(c.value);
        return `<option value="${esc(v)}" ${v===String(val)?'selected':''}>${esc(c.label ?? v)}</option>`;
      }).join('') + '</select>';
    const sel = wrap.querySelector('[data-k]');
    const typeList = choices.map(c=>typeof c.value);
    if(typeList.length && typeList.every(t=>t==='boolean')) sel.dataset.bool='1';
    else if((typeList.length && typeList.every(t=>t==='number')) || ['int','float','seed'].includes(f.type)) sel.dataset.numeric='1';
  }else if(f.type==='bool'){
    wrap.innerHTML = label + `<input type="checkbox" data-k="${esc(f.key)}" ${['true','1','yes','on'].includes(String(val).toLowerCase())?'checked':''}>`;
  }else if(f.type==='textarea'){
    wrap.className='wide';
    wrap.innerHTML=label+`<textarea data-k="${esc(f.key)}">${esc(val)}</textarea>`;
  }else if(f.type==='seed'){
    wrap.className='wide';
    wrap.innerHTML=label+`<div class="seedRow"><input type="text" inputmode="numeric" data-seed data-k="${esc(f.key)}" value="${esc(val)}"><button title="换一个种子" aria-label="换一个种子">⤨</button></div>`;
    const seed=wrap.querySelector('input');
    wrap.querySelector('button').onclick=()=>{
      seed.value=randomSeed();seed.dispatchEvent(new Event('input',{bubbles:true}));
    };
    if(d.fields.filter(x=>x.type==='seed'&&!x.hidden).length>1){
      const lock=document.createElement('button');
      lock.type='button';lock.className='seedLock';lock.textContent='随策略';
      lock.title='固定此种子，批量时忽略随机和递增策略。重新加载工作流后重置';
      lock.setAttribute('aria-pressed','false');
      lock.onclick=()=>{
        const fixed=seed.dataset.fixed!=='1';
        seed.dataset.fixed=fixed?'1':'0';
        lock.textContent=fixed?'已固定':'随策略';
        lock.setAttribute('aria-pressed',String(fixed));
      };
      seed.parentElement.append(lock);
    }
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
    wrap.className='wide';
    wrap.innerHTML = label + `<div class="imgpick"><img hidden alt="已选图片预览">
      <input data-k="${esc(f.key)}" value="${esc(val)}" placeholder="${f.image_role?'请选择图片或填写 input 文件名':'本地路径，或已上传的文件名'}">
      <button type="button" class="pick">选图</button><button type="button" class="swap" hidden>交换</button></div>`;
    const input = wrap.querySelector('input[data-k]');
    if(f.image_role)input.dataset.imageRole=f.image_role;
    input.addEventListener('input',refreshImageSlots);
    wrap.querySelector('img').onerror=e=>{e.target.hidden=true;};
    wrap.querySelector('.swap').onclick=()=>swapImageSlot(input,f.image_role);
    const btn = wrap.querySelector('.pick');
    btn.onclick = async ()=>{
      const live=imageSlotSnapshot(input);
      const file = await pickFile();
      if(!file||!live()) return;
      if(file.size > 10*1024*1024){ toast('图片太大（上限 10MB）'); return; }
      btn.disabled = true; const old = btn.textContent; btn.textContent = '上传中';
      try{
        const b64 = await fileToBase64(file);
        if(!live())return;
        const r = await api('/api/upload', {method:'POST', body:JSON.stringify({filename:file.name, data:b64})});
        const src = await imageThumbnail(file).catch(()=>'');
        if(!live())return toast('输入已变化，未填入上传结果');
        fillImageSlot(input,r.ref,src);
        btn.textContent = '已上传';
      }catch(e){ btn.textContent = '失败'; toast('上传失败：'+e.message); }
      finally{ btn.disabled = false; setTimeout(()=>{ btn.textContent = old; }, 1500); }
    };
  }else{
    wrap.innerHTML = label + `<input data-k="${esc(f.key)}" value="${esc(val)}">`;
  }
  const control=wrap.querySelector('[data-k]');
  control.setAttribute('aria-label',f.label||f.key);
  if(f.sampler_index&&f.default_source==='graph'){
    control.dataset.samplerDefault=String(val);
    if(control.options&&control.value!==String(val))control.add(new Option(String(val),String(val),true,true));
  }else if(f.type==='select' && !choices.length && control.options){
    control.dataset.lookup='1';
    const warn=document.createElement('div');warn.className='bad hint';
    wrap.append(warn);
    control.onchange=()=>{
      $('#validation').hidden=true;
      const missing=control.selectedOptions[0]?.dataset.missing;
      warn.hidden=!missing;
      warn.textContent=missing?'当前实例未提供 '+control.value+'，请改选可用项。':'';
      control.setAttribute('aria-invalid',String(!!missing));
    };
    if(val!=='')setLookupValue(control,val);
    else control.onchange();
  }
  const help=window.BridgeHelp.field(f);
  if(help)wrap.querySelector('label').after(help);
  return wrap;
}

function renderParams(d){
  const host=$('#params'); host.innerHTML='';
  const fields=(d.fields||[]).filter(f=>f.type!=='loras' && !f.hidden);
  const parts=$('#promptParts');
  const isPart=f=>parts && f.type==='textarea' && !f.advanced && f.key!==d.prompt_slot && f.key!=='negative'
    && (f.section==='提示词' || (!f.section && /^(?:positive_|negative_|prompt_|quality_prefix$)/.test(f.key)));
  if(parts){
    parts.innerHTML='';
    for(const f of fields.filter(isPart)){
      const title=(/^negative_/.test(f.key) && !/^反向/.test(f.label||'')?'反向 · ':'')+(f.label||f.key);
      parts.appendChild(makeParamField({...f,label:title+(f.node?' · #'+f.node+'.'+f.input:'')},d));
    }
  }
  const normal=fields.filter(f=>f.key!==d.prompt_slot && f.key!=='negative' && !f.advanced && !isPart(f));
  const advanced=fields.filter(f=>f.key!==d.prompt_slot && f.key!=='negative' && f.advanced);
  let curSec=null, group=null;
  const samplerGroups=[];
  for(const f of normal){
    const sec=f.section||'';
    if(!group || sec!==curSec){
      curSec=sec; group=document.createElement('div'); group.className='fsecGroup';
      if(f.sampler_index)samplerGroups.push({group,f});
      if(sec){ const h=document.createElement('div'); h.className='fsec'; h.textContent=sec; group.appendChild(h); }
      host.appendChild(group);
    }
    group.appendChild(makeParamField(f, d));
  }
  if(samplerGroups.length>1){
    const bar=document.createElement('div');bar.className='row wide samplerTabs';
    for(const {group,f} of samplerGroups){
      const b=document.createElement('button'); b.type='button';b.textContent='K'+f.sampler_index+' · #'+f.node;
      b.title=f.section;
      b.onclick=()=>{
        for(const x of samplerGroups)x.group.classList.toggle('inactiveSampler',x.group!==group);
        for(const item of bar.children)item.setAttribute('aria-pressed',String(item===b));
      };
      bar.append(b);
    }
    samplerGroups[0].group.before(bar);bar.firstElementChild.click();
  }
  if(advanced.length){
    const det=document.createElement('details'); det.className='fadv';
    const sum=document.createElement('summary'); sum.textContent='高级参数（显存清理等）'; det.appendChild(sum);
    const g=document.createElement('div'); g.className='grid2';
    for(const f of advanced) g.appendChild(makeParamField(f, d));
    det.appendChild(g); host.appendChild(det);
  }
  if(d.variant_field){
    const vf=[...host.querySelectorAll('[data-k]')].find(el=>el.dataset.k===d.variant_field);
    if(vf && typeof vf.addEventListener==='function') vf.addEventListener('change', ()=>applyVariantVisibility(d));
  }
  // 提示词默认值：正向填上，反向留空（留空=用工作流默认）
  const pos = (d.fields||[]).find(f=>f.key===d.prompt_slot);
  const target=$('#promptTarget');
  if(target)target.textContent=pos ? (pos.label||pos.key)+(pos.node?' · #'+pos.node+'.'+pos.input:'') : '未识别到正向输入';
  $('#positive').value = pos?.default ?? '';
  $('#positive').disabled=!d.prompt_slot;
  $('#positive').placeholder=d.prompt_slot?'描述画面、光线与构图…':'该工作流未绑定正向输入';
  $('#negative').value='';
  setEmptyNegative();
  applyVariantVisibility(d);
}

function mappedPrompts(data){
  const d=state.detail, variant=currentVariant(d);
  const pos=d.prompt_slot, neg=d.negative_slot||'negative';
  const prompts={};
  for(const [key,expected,text,side] of [[pos,data.positiveSlot,data.positive,'正向'],[neg,data.negativeSlot,data.negative,'反向']]){
    if(typeof text!=='string')continue;
    if(expected&&key!==expected)throw Error(side+'提示词映射已变化，请重新选择工作流');
    const field=d.fields.find(f=>f.key===key);
    if(!field||field.hidden||field.virtual||!fieldVisibleInVariant(field,variant)||
       !['text','textarea','string'].includes(field.type||'text')||pos===neg){
      if(text||side==='正向')throw Error('当前工作流没有可用'+side+'提示词槽位');
      continue;
    }
    prompts[key]=text;
  }
  return prompts;
}

// 手动留空沿用工作流默认。实验明确覆盖为空时，仅标记对应的反向槽位。
function setEmptyNegative(key){
  state.emptyNegative=key;
  const neg=state.detail?.fields?.find(f=>f.key==='negative');
  $('#negative').placeholder=key==='negative'?'已明确清空反向提示词':neg?.default
    ? `留空则用工作流默认（${String(neg.default).length} chars）`
    : '留空则用默认';
}

function applyVariantVisibility(d){
  const variant=currentVariant(d);
  const fmap={};
  for(const f of d.fields||[]) fmap[f.key]=f;
  const wrappers=[...document.querySelectorAll('#params [data-fkey]'),...document.querySelectorAll('#promptParts [data-fkey]')];
  wrappers.forEach(el=>{
    const f=fmap[el.dataset.fkey];
    el.hidden=!f || !!f.hidden || !fieldVisibleInVariant(f, variant);
    if(f && f.variant_defaults && typeof f.variant_defaults==='object'){
      const input=typeof el.querySelector==='function' ? el.querySelector('[data-k]') : null;
      const want=f.variant_defaults[variant];
      if(input){
        if(input.dataset.vdefault===undefined) input.dataset.vdefault=String(input.value ?? '');
        if(want!==undefined){
          if(String(input.value ?? '')===input.dataset.vdefault){
            if(input.dataset.lookup)setLookupValue(input,want);
            else input.value=String(want);
          }
          input.dataset.vdefault=String(want);
        }
      }
    }
  });
  document.querySelectorAll('#params .fsecGroup').forEach(g=>{
    if(!g || typeof g.querySelectorAll!=='function') return;
    const any=[...g.querySelectorAll('[data-fkey]')].some(el=>!el.hidden);
    g.hidden=!any;
  });
  document.querySelectorAll('#params .fadv').forEach(det=>{
    if(!det || typeof det.querySelectorAll!=='function') return;
    const any=[...det.querySelectorAll('[data-fkey]')].some(el=>!el.hidden);
    det.hidden=!any;
  });
  const neg=fmap['negative'];
  const negShow=!!(neg && !neg.hidden && fieldVisibleInVariant(neg, variant));
  $('#negative').hidden=$('#negativeLabel').hidden=!negShow;
  $('#negativeLabel').textContent='反向提示词 · 可选'+(neg?.node?' · #'+neg.node+'.'+neg.input:'');
  const dims=$('#dimensions');
  if(dims){
    const w=fmap['width'], h=fmap['height'];
    dims.hidden=!(w && h && !w.hidden && !h.hidden &&
      fieldVisibleInVariant(w, variant) && fieldVisibleInVariant(h, variant));
  }
  $('#seedPlan').disabled=!activeSeedInputs().length;
  refreshImageSlots();
  if(typeof refreshLoraForVariant==='function') refreshLoraForVariant(d);
}

function activeSeedInputs(){
  return [...document.querySelectorAll('[data-seed]')].filter(el=>!el.hidden&&!el.closest?.('[hidden]'));
}

function collectParams(validate=false, incomingImage=null){
  const p={};
  const slot = state.detail && state.detail.prompt_slot;
  if(slot) p[slot] = $('#positive').value.trim();
  const negEl = $('#negative');
  if(!negEl.hidden && (negEl.value.trim()||state.emptyNegative==='negative')) p.negative=negEl.value.trim();
  // 插件面板打开时整个 main 暂时隐藏，只有字段自己的模式开关决定是否参与提交。
  document.querySelectorAll('#promptParts [data-k]').forEach(el=>{
    if(!el.hidden && !el.closest?.('[data-fkey][hidden]')) p[el.dataset.k]=el.value;
  });
  document.querySelectorAll('#params [data-k]').forEach(el=>{
    if(el.hidden || el.closest?.('[data-fkey][hidden]')) return;
    const k=el.dataset.k;
    if(k===incomingImage && el.closest('.imgpick')) return;
    if(validate && el.selectedOptions?.[0]?.dataset.missing){
      throw Error((el.getAttribute('aria-label')||k)+' 不可用：'+el.value+'。请先选择当前实例支持的选项。');
    }
    if(el.dataset.samplerDefault!==undefined&&el.value===el.dataset.samplerDefault&&
       !(el.dataset.seed!==undefined&&$('#seedPlan').value!=='fixed'))return;
    let v=el.type==='checkbox' ? el.checked : el.value;
    if(el.dataset.imageRole&&!v.trim())throw Error('请先选图 · '+(el.getAttribute('aria-label')||k));
    if(el.dataset.fixed==='1'&&!v.trim())throw Error('请填写要固定的种子');
    if(el.dataset.bool==='1' && v!=='') v = String(v)==='true';
    else if((el.type==='number' || el.dataset.numeric==='1') && v!=='') v = Number(v);
    if((v!==''||k===state.emptyNegative) && !Number.isNaN(v)) p[k]=v;
  });
  // 出图页改过的 LoRA 栈才把整栈带上；没动就保持图里的原样（内部图默认值不被重写）
  const d=state.detail;
  if(d){
    const variant=currentVariant(d);
    for(const f of visibleLoraFields(d)){
      let dirty=false, stack=null;
      if(f.key===state.loraActiveKey && state.loraDirty){ dirty=true; stack=state.loraStack; }
      else {
        const dr=state.loraDrafts && state.loraDrafts[f.key];
        if(dr && dr.dirty){ dirty=true; stack=dr.stack; }
      }
      if(!dirty) continue;
      if(f.key===state.loraActiveKey && state.loraTarget!==loraTarget(f, variant)){
        throw Error('LoRA 映射已改变，请重新选择工作流');
      }
      p[f.key] = checkedLoraStack(stack);
    }
  }
  globalThis.StudioEdits?.collect(p);
  return p;
}

// 字段表里的 LoRA 落点必须逐个有效且互不重复；多栈工作流（如 MIMI）按组分别编辑。
function loraFieldError(d, f){
  if(!f || f.lora_draft_error || typeof f.key!=='string' || !f.key.trim() ||
     ['__proto__','prototype','constructor','negative',d.prompt_slot].includes(f.key) ||
     !String(f.node??'').trim() || !['loras','lora_name'].includes(f.input)) return 'invalid';
  return '';
}
function loraFields(d){
  const fields=(d && d.fields) || [];
  const arr=fields.filter(f=>f.type==='loras');
  if(!arr.length) return [];
  for(const f of arr){ if(loraFieldError(d, f)) return []; }
  for(let i=0;i<arr.length;i++){
    for(let j=i+1;j<arr.length;j++){
      const a=arr[i], b=arr[j];
      if(a.key===b.key || (String(a.node)===String(b.node) && a.input===b.input)) return [];
    }
  }
  return arr;
}
function draftLoraField(d){
  const arr=loraFields(d);
  if(arr.length===1) return arr[0];
  if(arr.length>1 && state.loraActiveKey){
    return arr.find(f=>f.key===state.loraActiveKey) || null;
  }
  return null;
}
function loraTarget(f, variant){
  const t=f && f.targets && variant ? f.targets[variant] : null;
  const node=(t && t.node) || (f && f.node);
  const input=(t && t.input) || (f && f.input);
  return JSON.stringify([f.key, String(node), input]);
}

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
       Object.keys(item).some(key=>!['name','strength','clipStrength','active'].includes(key) &&
         (fromHub || key!=='trigger')) ||
       !validLoraName(item.name) || !Number.isFinite(item.strength) || !Number.isFinite(item.clipStrength) ||
       typeof item.active!=='boolean') throw Error('LoRA 条目无效，请核对相对名、双权重和启用状态');
    const {name,strength,clipStrength,active}=item;
    if(fromHub && (name.includes(String.fromCharCode(92)) || !name.toLowerCase().endsWith('.safetensors'))) throw Error('需要完整的 LoRA 相对文件名');
    result.push({name,strength,clipStrength,active});
  }
  return result;
}

function parseLoraDefault(f){
  const arr = f.default_items ?? (Array.isArray(f.default) ? f.default : String(f.default??'').split(',').filter(Boolean));
  return arr.map(x => {
    if (typeof x === 'string') {
      const i = x.lastIndexOf(':');
      const n = i > 0 ? x.slice(0, i) : x;
      const strength = i > 0 ? Number(x.slice(i + 1)) : 1;
      return {name:n.trim(), strength, clipStrength:strength, active:true};
    }
    const strength = Number(x?.strength ?? 1);
    return {name:x?.name || '', strength, clipStrength:Number(x?.clipStrength ?? strength), active:x?.active!==false};
  });
}
function visibleLoraFields(d){
  const v=currentVariant(d);
  return loraFields(d).filter(f=>fieldVisibleInVariant(f, v));
}
function syncActiveLoraDraft(){
  if(!state.loraActiveKey || !state.loraDrafts) return;
  const dr=state.loraDrafts[state.loraActiveKey];
  if(!dr) return;
  dr.stack=state.loraStack; dr.dirty=state.loraDirty; dr.target=state.loraTarget;
}
function renderLoraSelector(d){
  const bar=$('#loraStackBar'), sel=$('#loraStackSelect'), nameEl=$('#loraStackName');
  const visible=visibleLoraFields(d);
  const active=visible.find(f=>f.key===state.loraActiveKey) || visible[0];
  if(bar){
    bar.hidden=!visible.length || (visible.length===1 && active?.virtual && !active.lora_model_only);
    if(nameEl){
      nameEl.hidden=!active;
      if(active) nameEl.textContent=visible.length>1 ? 'LoRA 组' : (active.label||active.key);
    }
  }
  if(sel){
    sel.hidden=visible.length<=1;
    sel.innerHTML=visible.map(f=>{
      const v=String(f.key);
      return `<option value="${esc(v)}" ${active && active.key===f.key?'selected':''}>${esc(f.label||f.key)}</option>`;
    }).join('');
    sel.onchange=()=>activateLoraField(sel.value, d);
  }
}
function activateLoraField(key, d){
  const visible=visibleLoraFields(d);
  const f=visible.find(x=>x.key===key) || visible[0];
  if(!f){
    state.loraActiveKey=null; state.loraStack=null; state.loraDirty=false; state.loraTarget=null;
    const host=$('#loraCard'); if(host) host.style.display='none';
    return;
  }
  if(state.loraActiveKey!==f.key){
    syncActiveLoraDraft();
    state.loraActiveKey=f.key;
    const dr=state.loraDrafts && state.loraDrafts[f.key];
    // Keep row identity while switching groups so pending metadata stays with its own LoRA.
    state.loraStack=dr?.stack || parseLoraDefault(f);
    state.loraDirty=!!(dr && dr.dirty);
  }
  state.loraTarget=loraTarget(f, currentVariant(d));
  renderLoraSelector(d);
  renderLoraEditor();
}
function renderLoraMini(d){
  const host=$('#loraCard');
  if(!host) return;
  const arr=loraFields(d);
  if(!arr.length){
    host.style.display='';
    if($('#addModel')) $('#addModel').disabled=true;
    $('#loraCount').textContent='0 / 0';
    if($('#loraBatch')) $('#loraBatch').hidden=true;
    if($('#loraStackBar')) $('#loraStackBar').hidden=true;
    $('#loraMini').textContent=(d.fields||[]).find(f=>f.lora_draft_error)?.lora_draft_error || '未找到可连接的模型输入';
    state.loraFields=[]; state.loraDrafts={}; state.loraDetail=null;
    state.loraActiveKey=null; state.loraStack=null; state.loraDirty=false; state.loraTarget=null;
    return;
  }
  if($('#addModel')) $('#addModel').disabled=false;
  const variant=currentVariant(d);
  const drafts={};
  for(const f of arr){
    drafts[f.key]={target:loraTarget(f, variant), stack:parseLoraDefault(f), dirty:false};
  }
  state.loraDrafts=drafts;
  state.loraFields=arr;
  state.loraDetail=d;
  state.loraActiveKey=null;
  const visible=visibleLoraFields(d);
  if(!visible.length){ host.style.display='none'; state.loraStack=null; state.loraDirty=false; state.loraTarget=null; return; }
  host.style.display='';
  activateLoraField(visible[0].key, d);
}
function refreshLoraForVariant(d){
  if(state.loraDetail!==d || !state.loraDrafts || !state.loraFields || !state.loraFields.length) return;
  const host=$('#loraCard');
  const visible=visibleLoraFields(d);
  if(!visible.length){
    syncActiveLoraDraft();
    if(host) host.style.display='none';
    state.loraActiveKey=null; state.loraStack=null; state.loraDirty=false; state.loraTarget=null;
    return;
  }
  if(host) host.style.display='';
  const keep=visible.find(f=>f.key===state.loraActiveKey);
  if(!keep){
    syncActiveLoraDraft();
    state.loraActiveKey=null;
    activateLoraField(visible[0].key, d);
  }else{
    state.loraTarget=loraTarget(keep, currentVariant(d));
    renderLoraSelector(d);
  }
}

const loraInfo = new Map();
function loraPreviewUrl(it) {
  let path = String(it?.preview || '');
  if (path.includes('?')) path = new URLSearchParams(path.split('?')[1]).get('path') || '';
  if (!path || /^(?:[a-z]+:|[\\/])/i.test(path)) return '';
  return '/api/lora-preview?path=' + encodeURIComponent(path);
}
function loraCover(it) {
  const url = loraPreviewUrl(it);
  if (!url) return '<span class="lm-cover"><svg class="ico" aria-hidden="true"><use href="#bi-lora"/></svg></span>';
  return '<img loading="lazy" class="lm-cover" alt="LoRA" src="'+url+'">';
}
function renderLoraEditor(){
  const st = state.loraStack || [];
  const host = $('#loraMini');
  $('#loraCount').textContent = st.filter(x=>x.active).length + ' / ' + st.length;
  const field=(state.loraFields||[]).find(f=>f.key===state.loraActiveKey);
  const modelOnly=field?.lora_model_only;
  host.innerHTML = st.map((it,i) =>
    `<div class="loraitem ${it.active?'':'muted-layer'}" data-i="${i}">
       <div class="lm-top">
         ${loraCover(loraInfo.get(it.name))}
         <span class="nm" title="${esc(it.name)}">${esc(it.name.split(/[\\/]/).pop())}</span>
         <button type="button" data-move="-1" aria-label="上移" title="上移" ${i===0?'disabled':''}><svg class="ico" aria-hidden="true"><use href="#st-arrow-up"/></svg></button>
         <button type="button" data-move="1" aria-label="下移" title="下移" ${i===st.length-1?'disabled':''}><svg class="ico" aria-hidden="true"><use href="#st-arrow-down"/></svg></button>
         <input type="checkbox" role="switch" aria-label="启用 ${esc(it.name)}" title="启用或停用" data-role="active" ${it.active?'checked':''}>
         <button type="button" data-role="del" aria-label="移除" title="移除"><svg class="ico" aria-hidden="true"><use href="#st-trash-2"/></svg></button>
       </div>
       <div class="lm-weights">${[['strength','模型'],['clipStrength','CLIP']].map(([role,label])=>
         `<label ${modelOnly&&role==='clipStrength'?'hidden':''}><span>${label}</span>
           <input type="range" min="-2" max="2" step=".01" data-slide="${role}" aria-label="${label}权重" value="${esc(it[role]??1)}">
           <input type="number" data-role="${role}" aria-label="${esc(it.name)} ${label}" value="${esc(it[role]??'')}" step="any">
         </label>`).join('')}</div>
     </div>`).join('') || '<button type="button" class="empty-stack"><svg class="ico" aria-hidden="true"><use href="#st-plus"/></svg> 添加 LoRA</button>';
  host.querySelectorAll('.loraitem').forEach(el => {
    const i = +el.dataset.i;
    el.querySelectorAll?.('button[data-move]').forEach(button => button.onclick=()=>{
      const j=i+Number(button.dataset.move);
      if (j<0 || j>=st.length) return;
      [st[i],st[j]]=[st[j],st[i]];
      state.loraDirty=true; renderLoraEditor();
    });
    el.querySelector('[data-role=active]').onchange = e => {
      state.loraStack[i].active = e.target.checked; state.loraDirty = true; renderLoraEditor();
    };
    // oninput：边输边记，不等失焦（失焦在手机上经常不触发）
    for(const role of ['strength','clipStrength']){
      const number=el.querySelector(`[data-role=${role}]`);
      const slider=el.querySelector(`[data-slide=${role}]`);
      if(slider) slider.oninput=()=>{number.value=slider.value;number.oninput({target:number});};
      number.oninput = e => {
        const value=e.target.value;
        state.loraStack[i][role]=value==='' ? null : Number(value);
        if(slider && value!=='') slider.value=value;
        state.loraDirty=true;
      };
    }
    el.querySelector('[data-role=del]').onclick = () => {
      state.loraStack.splice(i,1); state.loraDirty = true; renderLoraEditor();
    };
  });
  const batch=$('#loraBatch');
  if(batch) batch.hidden=!st.length && !state.loraDirty;
  if(batch) batch.onclick=e=>{
    const op=e.target.closest?.('[data-op]')?.dataset.op || e.target.dataset.op;
    if(!op || (['clear','restore'].includes(op) && st.length && !confirm('确认更改当前 LoRA 草稿？'))) return;
    if(op==='restore') {
      const field=visibleLoraFields(state.loraDetail).find(f=>f.key===state.loraActiveKey);
      if(!field) return;
      state.loraStack=parseLoraDefault(field);
    } else if(op==='clear') state.loraStack=[];
    else for(const item of st) item.active=op==='enable';
    state.loraDirty=op!=='restore';renderLoraEditor();
  };
  syncActiveLoraDraft();
  globalThis.StudioEdits?.render();
}

function loraSearchName(item){
  return (item.rel || item.file || item.name).replaceAll('\\', '/');
}

function loraSearchKeys(stack){
  const names = new Set((stack || []).map(item => item.name.trim().replaceAll('\\', '/').toLowerCase()));
  return name => {
    const path = name.toLowerCase();
    return names.has(path) || names.has(path.replace(/\.(safetensors|pt|ckpt|bin)$/i, ''));
  };
}

let loraAddSearchSeq = 0;
function loraPages(box, count, offset, limit, load){
  if(count<=limit && !offset) return;
  const nav=document.createElement('div');
  nav.className='row';
  for(const [title,next] of [['上一页',offset-limit],['下一页',offset+limit]]){
    const button=document.createElement('button');
    button.type='button'; button.textContent=title;
    button.disabled=next<0 || next>=count;
    button.onclick=()=>load(next);
    nav.append(button);
  }
  nav.append('共 '+count+' 项 · 第 '+(offset/limit+1)+' 页');
  box.prepend(nav);
  box.scrollTop=0;
}
async function searchLoraToAdd(offset=0){
  if(!Number.isInteger(offset)) offset=0;
  const g = $('#loraAddSearch').value.trim();
  const box = $('#loraAddResults');
  const seq = ++loraAddSearchSeq;
  box.innerHTML = '<div class="hint">搜索中…</div>';
  try{
    let d={items:[]}, note='';
    const fullName = validLoraName(g) && /\.(safetensors|ckpt|pt)$/i.test(g) && !$('#loraFavOnly')?.checked;
    try {if(!fullName) d=await api('/api/lora-list?grep=' + encodeURIComponent(g)+'&offset='+offset+'&limit=40&favorites='+($('#loraFavOnly')?.checked?'1':'0'));}
    catch(e){note=e.message;}
    if(seq !== loraAddSearchSeq) return;
    const inStack = loraSearchKeys(state.loraStack);
    const items=(d.items||[]).filter(i=>!$('#loraFavOnly')?.checked || i.favorite).slice(0, 40);
    for(const item of items) loraInfo.set(loraSearchName(item),item);
    if(!items.length && !$('#loraFavOnly')?.checked && validLoraName(g) && /\.(safetensors|ckpt|pt)$/i.test(g)){
      items.push({name:g,dir:'按文件名添加'});
    }
    box.innerHTML = items.map(i => {
      const has = inStack(loraSearchName(i));
      const base = i.base_model ? ` · ${esc(i.base_model)}` : '';
      const words = [].concat(i.trigger_words||[]).join(', ');
      return `<div class="loraitem">${loraCover(i)}<span class="nm" title="${esc(i.note||'')}">${i.favorite?'★ ':''}${esc(i.name)}<div class="hint">${esc(i.dir||'')}${base}</div>
        <div class="hint">${esc((i.tags||[]).slice(0,6).join(' · '))}</div>
        ${words?'<div class="hint" title="'+esc(words)+'">触发词 · '+esc(words.slice(0,80))+'</div>':''}</span>
        ${words?`<button data-words="${esc(words)}" title="${esc(words)}">复制触发词</button>`:''}` + `
        <button data-name="${esc(loraSearchName(i))}" ${has?'disabled':''}>${has?'已添加':'添加'}</button></div>`;
    }).join('') || '<div class="hint">'+esc(note || '没有匹配的 LoRA')+'</div>';
    loraPages(box,d.count||0,offset,40,searchLoraToAdd);
    box.querySelectorAll('button[data-words]').forEach(b=>b.onclick=async()=>{
      try { await navigator.clipboard.writeText(b.dataset.words); toast('已复制触发词'); }
      catch { toast('剪贴板不可用'); }
    });
    box.querySelectorAll('button[data-name]').forEach(b => {
      b.onclick = () => {
        if(!state.loraActiveKey || state.loading || seq!==loraAddSearchSeq) return;
        if((state.loraStack||[]).length>=128) return toast('每组最多 128 条 LoRA');
        state.loraStack = state.loraStack || [];
        const row={name:b.dataset.name, strength:0.7, clipStrength:0.7, active:true};
        const matches=items.filter(x=>loraSearchName(x)===row.name);
        const metadata=matches[0];
        if(metadata?.trigger_words?.length && matches.length===1)
          globalThis.StudioEdits?.seed(row,metadata.trigger_words);
        state.loraStack.push(row);
        state.loraDirty = true; renderLoraEditor();
        $('#modelBrowser').hidden=true; $('#addModel').setAttribute('aria-expanded','false');
        $('#loraAddSearch').value='';
      };
    });
  }catch(e){ if(seq === loraAddSearchSeq) box.innerHTML = `<div class="hint">${esc(e.message)}</div>`; }
}
