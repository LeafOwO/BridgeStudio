// 切页缓存和撤回快照。可选的本机存档由 studio-edits.js 管理。
const drafts = new Map(), undoEdits = new Map();
const draftFields=()=>[...document.querySelectorAll('#params [data-k]'),...document.querySelectorAll('#promptParts [data-k]')];
const fieldFor = key => draftFields().find(el=>el.dataset.k===key);
function setField(el,value){
  if(el.type==='checkbox') el.checked = value===true || value==='true' || value===1;
  else el.value = value ?? '';
}
function draft(){
  if(typeof syncActiveLoraDraft==='function') syncActiveLoraDraft();
  return {positive:$('#positive').value, negative:$('#negative').value,
    fields:draftFields().map(el=>[el.dataset.k, el.type==='checkbox'?el.checked:el.value]),
    target:state.loraTarget, stack:state.loraDirty ? structuredClone(state.loraStack) : null,
    loraActiveKey:state.loraActiveKey || null,
    autoTriggers:!!state.autoTriggers,components:{...state.componentChanges},
    loraDrafts:state.loraDrafts ? structuredClone(state.loraDrafts) : null};
}
function keepDraft(){ if(state.wf && state.detail) drafts.set(state.wf,draft()); }
function applyDraft(data){
  state.autoTriggers=!!data.autoTriggers;
  state.componentChanges={...data.components};
  $('#positive').value=data.positive;
  $('#negative').value=data.negative;
  for(const [key,val] of data.fields){
    const el=fieldFor(key);
    if(el&&(!el.options||[...el.options].some(o=>o.value===String(val))))setField(el,val);
  }
  if(typeof applyVariantVisibility==='function' && state.detail) applyVariantVisibility(state.detail);
  if(data.loraDrafts && state.loraDrafts && state.loraDetail===state.detail){
    for(const [key,dr] of Object.entries(data.loraDrafts)){
      if(!state.loraDrafts[key] || !dr || !Array.isArray(dr.stack)) continue;
      state.loraDrafts[key].stack=structuredClone(dr.stack);
      state.loraDrafts[key].dirty=!!dr.dirty;
    }
    const visible=typeof visibleLoraFields==='function' ? visibleLoraFields(state.detail) : [];
    const want=visible.find(f=>f.key===data.loraActiveKey) || visible[0];
    if(want && typeof activateLoraField==='function'){
      state.loraActiveKey=null; state.loraStack=null; state.loraDirty=false; state.loraTarget=null;
      activateLoraField(want.key, state.detail);
    }
  }else if(data.stack && data.target===state.loraTarget && state.loraStack){
    state.loraStack=structuredClone(data.stack);state.loraDirty=true;renderLoraEditor();
  }
  window.StudioEdits?.render();
}
function restoreDraft(id){
  if(drafts.has(id)) applyDraft(drafts.get(id));
  $('#undoDraft').disabled=!undoEdits.has(id);
}
function saveUndo(){undoEdits.set(state.wf,draft());$('#undoDraft').disabled=false;}
$('#undoDraft').disabled=true;
$('#undoDraft').onclick=()=>{
  const old=undoEdits.get(state.wf); if(!old)return;
  renderLoraMini(state.detail);applyDraft(old);undoEdits.delete(state.wf);$('#undoDraft').disabled=true;
};
$('#clearDraft').onclick=()=>{ if(!state.detail)return; saveUndo();$('#positive').value='';$('#negative').value='';document.querySelectorAll('#promptParts textarea').forEach(el=>{ if(!el.closest('[hidden]'))el.value=''; }); };
$('#resetFields').onclick=()=>{
  if(!state.detail)return;
  saveUndo();
  const {positive,negative}=undoEdits.get(state.wf);
  state.componentChanges={};
  const parts=new Map([...document.querySelectorAll('#promptParts [data-k]')].map(el=>[el.dataset.k,el.value]));
  renderParams(state.detail);renderLoraMini(state.detail);
  $('#positive').value=positive;$('#negative').value=negative;
  document.querySelectorAll('#promptParts [data-k]').forEach(el=>{
    if(parts.has(el.dataset.k)) el.value=parts.get(el.dataset.k);
  });
};
function randomSeed(){return String(crypto.getRandomValues(new Uint32Array(1))[0]);}
$('#dimensions').onclick=e=>{
  const button=e.target.closest('button');if(!button)return;
  const w=fieldFor('width'), h=fieldFor('height');if(!w||!h)return;
  const area=(Number(w.value)*Number(h.value))||1024**2;
  if(button.id==='swapSize'){[w.value,h.value]=[h.value,w.value];return;}
  const [a,b]=button.dataset.ratio.split(':').map(Number);
  const round=(x,el)=>{const step=Number(el.step)>1?Number(el.step):8;return Math.round(x/step)*step;};
  w.value=round(Math.sqrt(area*a/b),w);h.value=round(Math.sqrt(area*b/a),h);
};
function switchPage(tab){
  const button=document.querySelector(`nav button[data-tab="${tab}"]`) || (tab==='set'?document.getElementById('headerSettings'):null);
  if(button) button.click();
}
function openPanelById(id){
  const panels=window.agentBridgePanels;
  if(!(panels && typeof panels.list==='function' && typeof panels.open==='function')) return toast('面板服务尚未就绪，请稍后重试');
  if(typeof panels.ready==='function' && !panels.ready()) return toast('插件列表尚未加载完成，请稍后重试');
  if(!panels.list().some(p=>p.id===id)) return toast('该插件未加载，请查看状态页');
  if(panels.open(id)===false) return toast('该插件未加载，请查看状态页');
}
$('#openQueue').onclick=()=>switchPage('queue');
$('#showOutputs').onclick=()=>switchPage('gal');
$('#toolEdit').onclick=()=>sendToPanel('toolflow','wf-select',{type:'bridge.workflow',workflow:state.wf});
function post(path,body={}){return api(path,{method:'POST',body:JSON.stringify(body)});}
function studio(op,data){return post('/api/studio/'+op,data);}
async function globalAction(op,question){
  if(!confirm(question))return;
  await post('/api/'+op);toast('请求已发送');refreshStatus();
  if($('#tab-queue').classList.contains('active')) refreshQueue();
}
const checkLabels={unknown_node:'节点未安装或已更名',broken_link:'上游连线失效',bad_node:'节点格式不正确',unexpected_input:'节点未声明这个输入',missing_node_type:'缺少节点类型',missing_class:'缺少节点类型',missing_node:'节点未安装',missing_input:'缺少输入',bad_option:'选项不可用',out_of_range:'数值超出范围',unknown_class:'节点类型不可用',missing_required:'缺少必填输入',invalid_choice:'选项不可用'};
$('#preflight').onclick=async()=>{
  if(!state.detail)return;
  const wf=state.wf, box=$('#validation');box.hidden=false;box.textContent='正在核对节点与输入…';
  $('#preflight').disabled=true;
  try{
    const report=await studio('check',{workflow:wf,params:collectParams()});
    if(wf!==state.wf)return;
    box.className=report.valid?'good':'bad';
    box.textContent=[`已检查 ${report.checked_nodes}/${report.total_nodes} 个节点 · ${report.error_count} 错误 · ${report.warning_count} 提醒`,
      ...[...report.errors,...report.warnings].slice(0,8).map(x=>`#${x.node} ${x.class_type} ${x.input||x.field||''} · ${checkLabels[x.code]||x.code}`)].join('\n');
  }catch(e){if(wf===state.wf){box.className='bad';box.textContent=e.message;}}
  finally{updateSubmit(); if(wf===state.wf)box.scrollIntoView({block:'nearest'});}
};
async function useReference(file){
  const refs=(state.detail?.fields||[]).filter(f=>f.type==='image');
  if(!refs.length)return toast('先选择带有图像输入的工作流');
  const wf=state.wf;
  const key=refs.length===1?refs[0].key:prompt('选择图像字段：'+refs.map(f=>f.key).join('、'),refs[0].key);
  if(!refs.some(f=>f.key===key))return;
  const data=await studio('reference',{file});
  if(wf!==state.wf)return toast('工作流已切换，未填入参考图');
  saveUndo();setField(fieldFor(key),data.ref);switchPage('gen');toast('已填入参考图 · '+key);
}
// A cached iframe keeps the same WindowProxy across closes and navigations.
// Issue one ticket at the initiating click, not when the message is delivered.
let editTicket=null;
function activeEditPanel(doc){
  const panels=window.agentBridgePanels, id=panels?.current();
  const frame=$('#panelFrame'), host=$('#panelHost');
  if(!['viewer','intake','extractor'].includes(id) || document.hidden || !host || host.hidden ||
     !frame || frame.hidden || !doc || frame.contentDocument!==doc)return null;
  const path=`/plugin/${id}/`;
  if(frame.dataset.panelUrl!==path || doc.URL!==location.origin+path)return null;
  return {id,generation:panels.generation()};
}
window.beginBridgeEdit=doc=>{
  const panel=activeEditPanel(doc);
  if(!panel)return null;
  if(!state.detail || state.loading){toast('先在创作台选择工作流');return null;}
  const nonce=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
  editTicket={...panel,doc,selection,workflow:state.wf,detail:state.detail,nonce,expires:Date.now()+30000};
  return nonce;
};
function receiveEdit(data){
  const ticket=editTicket;
  if(!ticket || data.ticket!==ticket.nonce)return;
  editTicket=null;
  const panel=activeEditPanel(ticket.doc);
  if(!panel || panel.id!==ticket.id || panel.generation!==ticket.generation ||
     ticket.selection!==selection || ticket.workflow!==state.wf || ticket.detail!==state.detail ||
     Date.now()>=ticket.expires)return;
  transferEdit(data);
}
function transferEdit(data){
  if(!state.detail||state.loading)return toast('先在创作台选择工作流');
  const fields=data.settings||{};
  const allowed=['width','height','steps','seed','cfg','sampler_name','scheduler','denoise'];
  const pairs=Object.entries(fields).filter(([k,v])=>{
    if(!allowed.includes(k)||v==null||v==='')return false;
    const el=fieldFor(k);
    return el && (!el.options || [...el.options].some(o=>o.value===String(v)));
  });
  const pos=state.detail.prompt_slot && data.positive;
  const neg=!$('#negative').hidden && data.negative;
  if(!pos&&!neg&&!pairs.length)return toast('与当前工作流没有匹配字段');
  saveUndo();if(pos)$('#positive').value=pos;if(neg)$('#negative').value=neg;
  for(const [k,v] of pairs){
    setField(fieldFor(k),v);
  }
  switchPage('gen');toast('已填入匹配字段，未提交 · 可撤回');
}
// WindowProxy 在导航后可复用；票据同时绑定实际文档、面板代际和工作流选择代际。
let loraTicket=null;
function receiveLora(source,data){
  const panels=window.agentBridgePanels, frame=$('#panelFrame');
  const path='/plugin/lora_hub/';
  if(panels?.current()!=='lora_hub' || $('#panelHost').hidden || frame.dataset.panelUrl!==path ||
     !frame.contentDocument || frame.contentDocument.URL!==location.origin+path) return;
  const generation=panels.generation(), workflow=state.wf;
  const field=draftLoraField(state.detail);
  const variant=typeof currentVariant==='function' ? currentVariant(state.detail) : undefined;
  const reply=message=>source.postMessage(message,location.origin);
  let error='';
  if(!workflow || state.loading || state.sending || state.detail?.id!==workflow) error='请先在创作台选定工作流';
  else if(!field || !Array.isArray(state.loraStack) || state.loraTarget!==loraTarget(field, variant)) error='当前工作流缺少唯一可用的 LoRA 映射';
  else if(field.lora_model_only) error='原生节点不支持 CLIP 权重，请使用双路加载器';
  if(data.type==='bridge.lora.request'){
    loraTicket=null;
    if(error) return reply({type:'bridge.lora.ready',nonce:'',workflow,error});
    const nonce=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
    loraTicket={nonce,workflow,selection,generation,doc:frame.contentDocument,detail:state.detail,expires:Date.now()+30000};
    return reply({type:'bridge.lora.ready',nonce,workflow});
  }
  const ticket=loraTicket;
  const reject=error=>reply({type:'bridge.lora.result',ok:false,error});
  if(!ticket || ticket.nonce!==data.nonce) return reject('请求已失效，请重新发送');
  loraTicket=null;
  if(error) return reject(error);
  if(ticket.generation!==generation || ticket.doc!==frame.contentDocument || ticket.selection!==selection ||
     ticket.detail!==state.detail || ticket.workflow!==workflow || data.workflow!==workflow || Date.now()>=ticket.expires)
    return reject('页面或工作流已变化，或请求已过期');
  if(!['append','replace'].includes(data.mode) || Object.keys(data).some(k=>!['type','nonce','workflow','items','mode'].includes(k)))
    return reject('LoRA 消息格式无效');
  let stack;
  try{
    const incoming=checkedLoraStack(data.items,true);
    stack=data.mode==='append' ? state.loraStack.concat(incoming) : incoming;
    checkedLoraStack(stack);
  }catch(e){return reject(e.message);}
  saveUndo();
  state.loraStack=stack; state.loraDirty=true;
  renderLoraEditor(); $('#validation').hidden=true;
  switchPage('gen'); toast('LoRA 已填入草稿，未提交 · 可撤回');
  reply({type:'bridge.lora.result',ok:true});
}
function receiveHost(data){
  const panels=window.agentBridgePanels, frame=$('#panelFrame'), host=$('#panelHost');
  if(!panels || panels.current()!=='style' || !frame || frame.hidden || !host || host.hidden)return;
  const path='/plugin/style/';
  if(frame.dataset.panelUrl!==path || !frame.contentDocument ||
     frame.contentDocument.URL!==location.origin+path)return;
  const workflow=data && typeof data.workflow==='string' ? data.workflow.trim() : '';
  if(!workflow || workflow.length>128)return;
  const select=typeof selectWf==='function' ? selectWf : window.selectWf;
  if(typeof select!=='function')return;
  const keys=Array.isArray(data.param_keys)
    ? data.param_keys.filter(k=>typeof k==='string').slice(0,200) : [];
  const posEl=$('#positive'), negEl=$('#negative');
  const keepPos=posEl?posEl.value:null, keepNeg=negEl?negEl.value:null;
  Promise.resolve(select(workflow)).then(()=>{
    try{
      const slot=(state.detail && state.detail.prompt_slot) || 'positive';
      if(posEl && keepPos && keys.indexOf(slot)<0)posEl.value=keepPos;
      if(negEl && keepNeg && keys.indexOf('negative')<0)negEl.value=keepNeg;
    }catch(e){/* 主面板结构变化：忽略 */}
  }).catch(()=>{});
}
window.addEventListener('message',e=>{
  if(e.origin!==location.origin || e.source!==$('#panelFrame').contentWindow)return;
  if(e.data?.type==='bridge.host')receiveHost(e.data);
  if(e.data?.type==='bridge.edit')receiveEdit(e.data);
  if(e.data?.type==='bridge.lora.request' || e.data?.type==='bridge.lora') receiveLora(e.source,e.data);
});
let panelRequest=0;
function sendToPanel(id,readyId,message){
  const version=++panelRequest;
  openPanelById(id);
  const frame=$('#panelFrame');
  const send=()=>{
    if(version!==panelRequest || window.agentBridgePanels?.current()!==id)return;
    frame.contentWindow.postMessage(message,location.origin);
  };
  if(frame.contentDocument?.readyState==='complete' && frame.contentDocument.getElementById(readyId))send();
  else frame.addEventListener('load',send,{once:true});
}
let galleryJump=0;
async function openImagePanel(file){
  const legacy=()=>sendToPanel('viewer','sourceFilter',{type:'bridge.view',file});
  if(!window.MediaShelf)return legacy();
  const jump=++galleryJump;
  switchPage('gal');
  const stamp=window.agentBridgePanels?.generation();
  try{
    const data=await api('/api/gallery/sources');
    const scope=data.items.find(x=>x.default)?.scope;
    if(!scope)throw new Error('未找到输出目录');
    const page=await api('/api/gallery/list?'+new URLSearchParams({scope,file,limit:1}));
    if(jump!==galleryJump || stamp!==window.agentBridgePanels?.generation())return;
    const item=page.items.find(row=>row.relative===file && row.scope===scope);
    if(!item)return toast('这张作品已移动或不存在');
    return window.MediaShelf.open(item);
  }catch(e){
    if(jump===galleryJump && stamp===window.agentBridgePanels?.generation())legacy();
  }
}
