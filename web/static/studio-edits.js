/* Opt-in desk edits. UI metadata stays outside the LoRA node payload. */
window.StudioEdits=(()=>{
  'use strict';
  const key=s=>s.replace(/[\s_]+/g,' ').trim().toLowerCase();
  function normalize(raw){
    const seen=new Set(), words=[];
    for(const line of [].concat(raw||[])){
      if(typeof line!=='string')continue;
      for(const part of line.split(/[,，\r\n]/)){
        const word=part.trim(),k=key(word);
        if(k&&!seen.has(k)&&word.length<=256&&!word.includes('\0')){words.push(word);seen.add(k);}
        if(words.length===128)return words;
      }
    }
    return words;
  }
  function seed(item,raw,enabled=!!state.autoTriggers){
    const words=normalize(raw), old=new Set((item.trigger?.disabled||[]).map(key));
    item.trigger={enabled,words,disabled:words.filter(w=>old.has(key(w)))};
  }
  function activeWords(rows){
    return normalizeAll(rows.flatMap(item=>{
      const t=item.trigger;
      return item.active&&t?.enabled?t.words.filter(w=>!t.disabled.includes(w)):[];
    }));
  }
  function normalizeAll(words,existing=[]){
    const seen=new Set(existing.map(key));
    return words.filter(w=>{
      if(seen.has(key(w)))return false;
      seen.add(key(w));return true;
    });
  }
  function visibleRows(){
    return visibleLoraFields(state.detail).flatMap(f=>
      (f.key===state.loraActiveKey?state.loraStack:state.loraDrafts?.[f.key]?.stack)||[]);
  }
  function allRows(){
    return Object.values(state.loraDrafts||{}).flatMap(group=>group.stack);
  }
  function currentSlots(){
    const variant=currentVariant(state.detail);
    return (record?.slots||[]).filter(x=>!x.variant||x.variant===variant);
  }
  const pending=new WeakMap(), problems=new WeakMap();
  function collect(params){
    const rows=visibleRows();
    if(rows.some(x=>x.active&&x.trigger?.enabled!==false&&pending.has(x)))throw Error('触发词同步中，请稍候');
    const words=activeWords(rows), slot=state.detail?.prompt_slot;
    if(words.length>1024)throw Error('联动触发词超过 1024 个，请减少选择');
    if(slot&&words.length&&typeof params[slot]==='string')params.__studio_words=words;
    for(const f of currentSlots()){
      if(!f.mapped&&Object.hasOwn(state.componentChanges,f.key))params[f.key]=state.componentChanges[f.key];
    }
  }
  function preview(){
    const box=$('#triggerPreview'), words=activeWords(visibleRows());
    box.hidden=!words.length;
    if(!words.length)return;
    const prompt=$('#positive').value.trim();
    if(!state.detail?.prompt_slot){box.textContent='当前工作流没有正向输入';return;}
    if(prompt.startsWith('{')||prompt.startsWith('[')){
      try{JSON.parse(prompt);box.textContent='结构化提示词保留原文，跳过触发词';return;}catch{}
    }
    const extra=normalizeAll(words,prompt.split(/[,，\r\n]/));
    box.textContent=extra.length?'提交时追加 · '+extra.join(', '):'触发词已包含在正文中';
  }
  async function sync(rows,enable=!!state.autoTriggers){
    rows=rows.filter(x=>!pending.has(x));
    if(!rows.length)return;
    const token={}, owner=record;
    for(const row of rows){
      pending.set(row,token);problems.delete(row);
    }
    drawRows();
    try{
      const {items}=await studio('triggers',{names:rows.map(x=>x.name)});
      rows.forEach((row,i)=>{
        if(record!==owner||pending.get(row)!==token||!allRows().includes(row))return;
        if(items[i]?.words?.length)seed(row,items[i].words,row.trigger?.enabled??enable);
        else{
          if(!row.trigger)seed(row,[],enable);
          problems.set(row,items[i]?.ambiguous?'存在同名模型，请用完整相对路径':'未找到触发词');
        }
      });
    }catch{
      for(const row of rows)if(pending.get(row)===token)problems.set(row,'同步失败，保留已有词');
    }finally{
      for(const row of rows)if(pending.get(row)===token)pending.delete(row);
      if(owner===record){drawRows();preview();schedule();}
    }
  }
  function button(text,fn){
    const b=document.createElement('button');
    b.type='button';b.textContent=text;b.onclick=fn;return b;
  }
  function drawRows(){
    const stack=state.loraStack||[];
    $('#triggerTools').hidden=!state.loraActiveKey;
    $('#autoTriggers').checked=!!state.autoTriggers;
    $('#syncTriggers').disabled=!stack.length||stack.some(row=>pending.has(row));
    for(const el of document.querySelectorAll('#loraMini .loraitem')){
      const item=stack[+el.dataset.i];
      el.querySelector('.lm-triggers')?.remove();
      if(!item?.active)continue;
      const host=document.createElement('div');host.className='lm-triggers';el.append(host);
      const t=item.trigger, busy=pending.has(item);
      const change=()=>{drawRows();preview();schedule();};
      const toggle=button('联动',()=>{
        if(busy&&!t){pending.delete(item);seed(item,[],false);change();return;}
        if(!t){sync([item],true);return;}
        t.enabled=!t.enabled;change();
      });
      toggle.setAttribute('aria-pressed',String(t?.enabled??busy));
      toggle.setAttribute('aria-label','联动 '+item.name+' 的触发词');
      const refresh=button(busy?'同步中…':'同步触发词',()=>sync([item]));
      refresh.disabled=busy;
      host.append(toggle,refresh,button('编辑',()=>{
        const raw=prompt('编辑本条 LoRA 的触发词，用逗号或换行分隔。留空可清除。',(t?.words||[]).join(', '));
        if(raw===null)return;
        pending.delete(item);problems.delete(item);seed(item,raw,!!raw.trim());change();
      }));
      if(t?.words.length){
        host.append(button('全选',()=>{t.disabled=[];t.enabled=true;change();}),
          button('清空',()=>{pending.delete(item);problems.delete(item);seed(item,[],false);change();}));
        const chips=document.createElement('div');chips.className='trigger-chips';
        for(const word of t.words){
          const chip=button(word,()=>{
            if(!t.enabled){t.enabled=true;t.disabled=t.words.filter(w=>w!==word);}
            else if(t.disabled.includes(word))t.disabled=t.disabled.filter(w=>w!==word);
            else t.disabled.push(word);
            change();
          });
          chip.setAttribute('aria-pressed',String(t.enabled&&!t.disabled.includes(word)));
          chip.title=word;chips.append(chip);
        }
        host.append(chips);
      }
      if(problems.has(item)||(!busy&&t?.enabled&&!t.words.length)){
        const note=document.createElement('span');note.className='hint';
        note.textContent=problems.get(item)||'未找到触发词，可手动编辑';host.append(note);
      }
    }
  }
  $('#autoTriggers').onchange=e=>{
    state.autoTriggers=e.target.checked;
    for(const item of allRows()){
      if(!state.autoTriggers)pending.delete(item);
      if(item.trigger)item.trigger.enabled=state.autoTriggers;
    }
    render();
  };
  $('#syncTriggers').onclick=()=>sync(state.loraStack||[]);

  let record=null,timer;
  const writes=new Map();
  function render(){
    if(!record)return;
    syncActiveLoraDraft();
    const rows=visibleRows().filter(x=>x.active&&!x.trigger&&!problems.has(x)&&state.autoTriggers);
    for(let i=0;i<rows.length;i+=128)sync(rows.slice(i,i+128));
    drawRows();preview();componentStatus();schedule();
  }
  function snapshot(){
    const {positive,negative,fields,loraActiveKey,loraDrafts,autoTriggers,components}=draft();
    const images=new Set(state.detail.fields.filter(f=>f.type==='image').map(f=>f.key));
    const safe=fields.filter(([k,v])=>!images.has(k)||!(/[:\\]|^\/|(?:^|\/)\.\.(?:\/|$)/.test(v)));
    const groups=Object.fromEntries(Object.entries(loraDrafts||{}).map(([k,{dirty,stack}])=>[k,{dirty,stack}]));
    return {positive,negative,fields:safe,loraActiveKey,loraDrafts:groups,autoTriggers,components};
  }
  const status=text=>$('#draftStatus').textContent=text;
  function store(action,keepalive=false){
    const r=record;
    if(!r?.fingerprint||r.blocked||(!r.enabled&&action==='save'))return;
    const data=action==='save'?snapshot():undefined;
    const json=JSON.stringify(data);
    if(action==='save'&&json===r.last)return;
    r.last=json;
    status(action==='clear'?'清除中…':'保存中…');
    const send=async()=>{
      if(r.blocked)return;
      try{
        const body=JSON.stringify({workflow:r.id,action,data,rev:r.rev,fingerprint:r.fingerprint});
        const res=await api('/api/studio/draft',{method:'POST',body,keepalive:keepalive&&new Blob([body]).size<60000});
        r.rev=res.rev;r.data=data;r.stale=false;
        if(record===r){
          $('#forgetDraft').hidden=!data;$('#recoverDraft').hidden=true;
          status(data?'草稿已保存':'存档已清除');
        }
      }catch(e){
        r.last=null;r.blocked=e.code==='conflict';
        if(record===r)status('未保存 · '+e.message);
        else toast(r.id+' 草稿未保存 · '+e.message);
      }
    };
    const job=(writes.get(r.id)||Promise.resolve()).then(send);
    writes.set(r.id,job);
    job.finally(()=>{if(writes.get(r.id)===job)writes.delete(r.id);});
  }
  function schedule(){
    clearTimeout(timer);
    if(!record?.enabled||record.blocked)return;
    timer=setTimeout(()=>store('save'),500);
  }
  async function read(id){
    if(id===state.wf)store('save');
    await writes.get(id);
    try{return await studio('draft',{workflow:id});}
    catch(e){
      if(e.code!=='forbidden'&&e.status!==404)toast('本机草稿暂不可用 · '+e.message);
      return {};
    }
  }
  function leave(){
    clearTimeout(timer);
    if(record){
      store('save');
      const previous=drafts.get(record.id);
      if(previous){previous.fingerprint=record.fingerprint;previous.rev=record.rev;}
    }
    record=null;
    state.autoTriggers=false;state.componentChanges={};
    $('#componentDialog').close();
  }
  function prepare(r,id){
    const cached=drafts.get(id);
    if(cached&&r.fingerprint&&(cached.fingerprint!==r.fingerprint||
       (cached.rev!==r.rev&&!writes.has(id)))){
      drafts.delete(id);undoEdits.delete(id);
    }
  }
  function enter(r,id){
    r.id=id;r.enabled=!!r.data&&!r.stale;
    if(r.enabled&&!drafts.has(id))applyDraft(r.data);
    record=r;
    $('#draftTools').hidden=!r.fingerprint;
    $('#rememberDraft').checked=r.enabled;
    $('#forgetDraft').hidden=!r.data;
    $('#recoverDraft').hidden=!r.stale;
    status(r.stale?'工作流已变更，未套用旧草稿':r.enabled?'已恢复本机草稿':'仅本页保留');
    r.last=r.enabled?JSON.stringify(snapshot()):null;
    render();
  }
  $('#rememberDraft').onchange=e=>{
    if(!record)return;
    const enable=e.target.checked;
    if((!enable||record.stale)&&!confirm(enable?'用当前草稿覆盖旧存档？':'关闭记忆并清除本机存档？当前编辑仍保留。')){
      e.target.checked=!enable;return;
    }
    record.enabled=enable;
    store(enable?'save':'clear');
  };
  $('#forgetDraft').onclick=()=>{
    if(!record||!confirm('清除此工作流的本机存档并关闭记忆？当前编辑仍保留。'))return;
    record.enabled=$('#rememberDraft').checked=false;store('clear');
  };
  $('#recoverDraft').onclick=()=>{
    if(!record?.stale||!confirm('恢复正反向提示词及仍匹配的普通字段？旧 LoRA、图像与模型组件不会恢复。'))return;
    saveUndo();
    const old=record.data;
    if(state.detail.prompt_slot)$('#positive').value=old.positive;
    if(!$('#negative').hidden)$('#negative').value=old.negative;
    for(const [k,v] of old.fields){
      const f=state.detail.fields.find(x=>x.key===k),el=fieldFor(k);
      if(!el||!f||f.type==='image'||k===state.detail.variant_field||f.lookup||el.closest('[hidden]'))continue;
      if(el.options&&![...el.options].some(o=>o.value===String(v)))continue;
      if(el.type==='number'&&!Number.isFinite(Number(v)))continue;
      setField(el,v);
    }
    status('已恢复兼容字段，勾选记忆可覆盖旧存档');preview();
  };
  $('#defaultDraft').onclick=()=>{
    saveUndo();state.autoTriggers=false;state.componentChanges={};
    renderParams(state.detail);renderLoraMini(state.detail);render();
  };
  function componentStatus(){
    const slots=currentSlots();
    $('#componentTools').hidden=!slots.length;
    const count=slots.filter(f=>!f.mapped&&Object.hasOwn(state.componentChanges,f.key)).length;
    $('#componentStatus').textContent=count?'临时替换 '+count+' 个组件':slots.length+' 个组件';
  }
  $('#cancelComponents').onclick=()=>$('#componentDialog').close();
  $('#editComponents').onclick=async()=>{
    const r=record, variant=currentVariant(state.detail), open=$('#editComponents');
    open.disabled=true;
    try{
      const {items}=await studio('components',{workflow:r.id,variant});
      if(record!==r||currentVariant(state.detail)!==variant)return;
      const box=$('#componentRows');box.replaceChildren();
      const group=visibleLoraFields(state.detail).find(f=>f.key===state.loraActiveKey);
      if(group){
        const tip=document.createElement('p');tip.className='hint';
        tip.textContent=(group.label||group.key)+(group.lora_model_only?' · LoRA 仅作用于模型':' · LoRA 可分别调整模型与 CLIP 权重');
        box.append(tip);
      }
      const entries=[];
      for(const slot of items){
        const field=slot.mapped?fieldFor(slot.key):null;
        if(slot.mapped&&!field)continue;
        const current=field?field.value:state.componentChanges[slot.key]??slot.default;
        const title=document.createElement('label'),select=document.createElement('select');
        const label=slot.input.startsWith('clip')?'文本编码器':slot.input==='vae_name'?'VAE':'主模型';
        title.textContent=label+' · '+slot.loader+' · #'+slot.node+' · '+slot.input;
        const allowed=field?.options?new Set([...field.options].map(o=>o.value)):null;
        const options=allowed?slot.options.filter(v=>allowed.has(v)):slot.options;
        for(const v of new Set([current,...options]))select.add(new Option(v+(v===slot.default?'（图中默认）':''),v));
        select.disabled=!options.length;
        title.append(select);box.append(title);
        if(!options.length)title.append(' 暂无可用选项');
        entries.push({slot,field,current,select});
      }
      $('#applyComponents').onclick=()=>{
        if(record!==r||currentVariant(state.detail)!==variant)return $('#componentDialog').close();
        saveUndo();
        for(const {slot,field,current,select} of entries){
          if(select.disabled||select.value===current)continue;
          if(field)setField(field,select.value);
          else if(select.value===slot.default)delete state.componentChanges[slot.key];
          else state.componentChanges[slot.key]=select.value;
        }
        $('#componentDialog').close();componentStatus();schedule();
      };
      $('#componentDialog').showModal();
    }finally{open.disabled=false;}
  };
  for(const event of ['input','change','click'])$('#tab-gen').addEventListener(event,e=>{
    if(!record)return;
    if(e.target.dataset?.k===state.detail.variant_field&&event==='change')render();
    else{preview();schedule();}
  });
  window.addEventListener('pagehide',()=>store('save',true));
  document.addEventListener('visibilitychange',()=>{if(document.hidden)store('save',true);});
  return {read,leave,prepare,enter,render,collect,seed,activeWords};
})();
