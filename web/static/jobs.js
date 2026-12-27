function renderOutputs(items){
  const html = (items||[]).map(o=>{
    if(!o) return '';
    if(o.kind==='text') return `<pre class="outtext">${esc((o.content||'').slice(0,4000))}</pre>`;
    const kind=o.kind||'image';
    if(!['image','video','audio'].includes(kind)) return '';
    const url = (typeof safeMediaURL==='function') ? safeMediaURL(o.url) : o.url;
    if(!url) return '';
    if(kind==='video') return `<video src="${esc(url)}" controls playsinline style="width:100%;border-radius:10px;margin-top:8px"></video>`;
    if(kind==='audio') return `<audio src="${esc(url)}" controls preload="metadata" style="width:100%;margin-top:8px"></audio>`;
    return `<img src="${esc(url)}" style="width:100%;border-radius:10px;margin-top:8px;cursor:pointer" data-url="${esc(url)}" data-name="${esc(o.filename||o.name||'')}" class="resimg">`;
  }).join('');
  return html || '<div class="hint">完成但没有可显示的输出（支持 SaveImage / PreviewImage / SaveImageKJ / SaveVideo 等；若仍为空请检查工作流输出节点）</div>';
}

const sessionJobs = new Map();
const jobLabels={queued:'等待中',running:'执行中',done:'完成',success:'完成',error:'失败',cancelled:'已取消',unknown:'等待确认'};
function mediaURL(file){return '/api/image?path='+encodeURIComponent(file);}
function jobButtons(){
  const box=$('#recentJobs');box.replaceChildren();
  for(const job of [...sessionJobs.values()].reverse()){
    const b=document.createElement('button');b.classList.toggle('active',job.id===state.job);
    b.textContent=`${job.id.slice(0,7)} · ${jobLabels[job.status]||job.status}`;
    b.title=job.workflow; b.onclick=()=>followJob(job.id);box.append(b);
  }
}
async function generate(){
  if(!state.detail||state.sending||state.loading)return;
  const params=collectParams(), wf=state.wf, slot=state.detail.prompt_slot;
  if(slot&&!params[slot]&&!params.__studio_words?.length)return toast('请先填写画面描述');
  const count=Number($('#copies').value), plan=$('#seedPlan').value;
  if(!Number.isInteger(count)||count<1||count>16)return toast('次数范围为 1 至 16');
  const seeds=[...document.querySelectorAll('[data-seed]')].map(el=>el.dataset.k);
  if(seeds.some(key=>params[key]!=null&&!/^-?\d+$/.test(params[key])))return toast('种子必须是整数');
  const batch=[];
  for(let i=0;i<count;i++){
    const copy={...params};
    for(const k of seeds){
      if(plan==='random')copy[k]=randomSeed();
      if(plan==='step')copy[k]=String(BigInt(params[k]||0)+BigInt(i));
    }
    batch.push(copy);
  }
  await enqueue(wf,batch);
}
async function enqueue(wf,batch){
  if(state.sending)return;
  state.sending=true;updateSubmit();let sent=0;
  try{
    for(const params of batch){
      $('#go').textContent=`提交 ${sent+1}/${batch.length}`;
      const {prompt_id:id}=await post('/api/run',{workflow:wf,params});
      sessionJobs.set(id,{id,workflow:wf,params,status:'queued'});
      if(sessionJobs.size>32)sessionJobs.delete(sessionJobs.keys().next().value);
      if(!sent++)followJob(id);
      jobButtons();
    }
    toast(`已提交 ${sent} 个任务`);
  }catch(e){toast(`已提交 ${sent}/${batch.length} · ${e.message}`,4500);}
  finally{state.sending=false;updateSubmit();$('#go').textContent='✦ 生成';refreshStatus();}
}
let watchVersion=0, resumeJob=null;
function followJob(id){
  const version=++watchVersion;
  resumeJob=null;
  state.job=id;clearTimeout(state.timer);jobButtons();
  const job=sessionJobs.get(id), box=$('#result');
  $('#renderState').textContent='等待状态';box.textContent='正在获取任务…';$('#jobActions').replaceChildren();
  let missed=0;
  let liveBox=null, liveLabel=null, liveBar=null, liveImg=null, liveRev=null, liveAttached=false;
  function ensureLive(){
    if(liveBox) return liveBox;
    liveBox=document.createElement('div'); liveBox.className='tracking';
    liveLabel=document.createElement('strong');
    liveBar=document.createElement('progress'); liveBar.hidden=true;
    liveImg=document.createElement('img'); liveImg.className='livepreview';
    liveImg.alt='生成预览'; liveImg.hidden=true;
    liveImg.onerror=()=>{ liveImg.hidden=true; };
    liveBox.append(liveLabel, liveBar, liveImg);
    return liveBox;
  }
  async function tick(){
    if(version!==watchVersion)return;
    if(document.hidden){resumeJob=tick;return;}
    try{
      const d=await api('/api/job?id='+encodeURIComponent(id));
      if(version!==watchVersion)return;
      if(job){job.status=d.status;jobButtons();}
      $('#renderState').textContent=`${id.slice(0,7)} · ${jobLabels[d.status]||d.status}`;
      const done=['done','error','cancelled'].includes(d.status);
      if(done){
        if(d.status==='done'){
          const out=d.outputs?.length?d.outputs:(d.images||[]);
          box.innerHTML=renderOutputs(out);
          box.querySelectorAll('.resimg').forEach(el=>el.onclick=()=>openViewer(el.dataset.url,el.dataset.name));
          const image=out.find(item=>item.kind==='image'&&item.url);
          if(image){
            const file=new URL(image.url,location.origin).searchParams.get('path');
            if(file){addAction('查看元数据',()=>openImagePanel(file));addAction('用作参考图',()=>useReference(file));}
          }
          if($('#tab-gal').classList.contains('active'))loadGallery(true);
        }else box.textContent=d.status==='cancelled'?'任务已取消':[d.failure?.type,d.failure?.message||d.detail||'任务失败',d.hint].filter(Boolean).join(' · ');
        if(job)addAction('用相同参数再生成',()=>enqueue(job.workflow,[job.params]));
        refreshStatus();return;
      }
      let progress=null;
      if(d.status==='running')progress=await api('/api/progress?id='+encodeURIComponent(id)).catch(()=>null);
      if(version!==watchVersion)return;
      missed=d.status==='unknown'?missed+1:0;
      const label=progress?.max ? `采样 ${progress.value} / ${progress.max}` : d.queue_pos!=null?`排队位置 ${d.queue_pos}`:jobLabels[d.status];
      const wrap=ensureLive();
      if(!liveAttached){box.replaceChildren(wrap);liveAttached=true;}
      liveLabel.textContent=String(label);
      if(progress?.max){
        liveBar.hidden=false;
        liveBar.setAttribute('max',String(Number(progress.max)));
        liveBar.setAttribute('value',String(Number(progress.value)||0));
      }else liveBar.hidden=true;
      const pv=progress && progress.preview;
      if(pv && pv.rev!=null){
        if(liveRev!==pv.rev){
          liveRev=pv.rev;
          liveImg.src='/api/progress/preview?id='+encodeURIComponent(id)+'&rev='+encodeURIComponent(pv.rev);
          liveImg.hidden=false;
        }
      }else{
        liveRev=null;liveImg.hidden=true;
      }
    }catch(e){
      if(version!==watchVersion)return;
      if(e && (e.status===401 || e.unauthorized)){box.textContent='登录已过期，请重新登录';return;}
      liveAttached=false;
      box.textContent=e.message;missed++;
    }
    if(missed>=10){box.textContent='暂时找不到该任务，已暂停跟踪。';addAction('重新查询',()=>followJob(id));return;}
    if(typeof window!=='undefined' && window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost()){
      box.textContent='登录已过期，请重新登录';return;
    }
    state.timer=setTimeout(tick,document.hidden?10000:1600);
  }
  tick();
}
function addAction(title,fn){const btn=document.createElement('button');btn.textContent=title;btn.onclick=fn;$('#jobActions').append(btn);}

// Task center: keep expanded rows stable across list polls. No prompt data lives
// in localStorage, sessionJobs or a shared cache; it belongs to one open row.
let queueTimer, queueVersion=0, queueActive=false;
const taskLists=new Map(), removingJobs=new Set();

// A receipt is not a generation draft. Never put its parameters in sessionJobs,
// change the tracked job, or offer the creator's replay action for a reroll.
const rerollRows = new Map();
function showRerollReceipt(ticket, query) {
  const host = $('#queueRerollReceipts');
  if (!host) return;
  let line = rerollRows.get(ticket);
  if (!line) {
    line = taskElement('div','taskLine job-row');
    rerollRows.set(ticket,line);
    if (rerollRows.size > 32) {
      const oldest = rerollRows.keys().next().value;
      rerollRows.get(oldest).remove(); rerollRows.delete(oldest);
    }
    host.append(line);
  }
  $('#queueRerolls').hidden = false;
  const label = {sending:'发送中',queued:'已入队',unknown:'待核实',ready:'未确认入队',preview_required:'缺少预览，待核实',failed:'发送失败'}[ticket.status];
  line.replaceChildren(taskElement('strong','',label),taskElement('span','',ticket.name));
  if (ticket.promptId) {
    line.append(taskElement('code','',ticket.promptId), taskCopy('复制任务 ID',ticket.promptId));
  } else if (ticket.requestId) line.append(taskElement('code','',ticket.requestId));
  if (query) {
    const button = taskButton(ticket.checking ? '查询中…' : '查询结果','',query);
    button.disabled = ticket.checking; line.append(button);
  }
}
const taskGroups={positive:'正面提示',negative:'负面提示',unassigned:'未确定正负的提示',
  parameters:'生成参数',models:'模型',seeds:'种子',loras:'LoRA'};
const taskFields={steps:'步数',cfg:'CFG',cfg_scale:'CFG',sampler_name:'采样器',scheduler:'调度器',
  width:'宽度',height:'高度',batch_size:'批量',denoise:'降噪',seed:'种子',noise_seed:'噪声种子',
  lora_name:'LoRA',strength_model:'模型权重',strength_clip:'CLIP 权重',ckpt_name:'检查点',
  unet_name:'UNet',vae_name:'VAE',strength:'权重',active:'启用'};
const removeLabels={removed:'已从等待队列移除',running:'任务已开始，未中断',finished:'任务已结束',
  pending:'任务仍在等待，未确认移除',not_found:'未找到该任务，请刷新核对',
  uncertain:'状态不确定，请刷新核对，不要重复提交'};

function taskElement(tag,cls,text){
  const el=document.createElement(tag);
  if(cls)el.className=cls;
  if(text!=null)el.textContent=text;
  return el;
}
function taskButton(text,cls,click){
  const b=taskElement('button',cls,text);b.type='button';b.onclick=click;return b;
}
function taskValueText(value){
  if(value===null||value===undefined)return '';
  return typeof value==='string'?value:JSON.stringify(value);
}
function taskCopy(label,value){
  const text=taskValueText(value);
  return taskButton(label,'job-copy',async()=>{
    try{await navigator.clipboard.writeText(text);toast('已复制');}
    catch{toast('剪贴板不可用，请选中文字手动复制');}
  });
}
function showTaskDetail(box,data){
  const text=[`任务 ID：${data.prompt_id}`];
  const tools=taskElement('div','job-tools');
  tools.append(taskElement('strong','',data.source==='history'?'执行记录':data.source==='queue'?'提交参数':data.source==='memory'?'任务记忆':'未找到任务'),
    taskCopy('复制 ID',data.prompt_id));
  box.replaceChildren(tools);
  if(data.limited)box.append(taskElement('p','job-notice','部分字段过大或格式不支持，已省略。'));
  const grid=taskElement('div','job-grid');
  for(const [group,label] of Object.entries(taskGroups)){
    const rows=data.summary[group]||[];
    if(!rows.length&&group==='unassigned')continue;
    const section=taskElement('section','job-group');
    section.append(taskElement('h4','',label));text.push(`\n${label}`);
    if(!rows.length){section.append(taskElement('p','job-missing','未提供或无法解析'));text.push('未提供或无法解析');}
    for(const row of rows){
      const source=`#${row.node_id} ${row.class_type||'未知节点'}`;
      section.append(taskElement('div','job-source',source));text.push(source);
      for(const [key,value] of Object.entries(row.values)){
        const item=taskElement('div','job-value');
        const name=taskFields[key]||key;
        const copy=taskCopy('复制',value);copy.setAttribute('aria-label',`复制${label} ${source} ${name}`);
        item.append(taskElement('span','job-key',name),taskElement('pre','',value),copy);
        section.append(item);text.push(`${name}：${value}`);
      }
    }
    grid.append(section);
  }
  tools.append(taskCopy('复制全部',text.join('\n')));box.append(grid);
}
async function toggleTaskDetail(view){
  const {id,box,toggle}=view;
  if(!box.hidden){
    view.request?.abort();view.request=null;box.hidden=true;box.replaceChildren();
    toggle.textContent='查看详情';toggle.setAttribute('aria-expanded','false');return;
  }
  const request=new AbortController();view.request=request;
  toggle.setAttribute('aria-expanded','true');toggle.textContent='收起详情';
  box.hidden=false;box.textContent='正在读取任务参数…';
  try{
    const data=await api('/api/job?id='+encodeURIComponent(id)+'&detail=1',{cache:'no-store',signal:request.signal});
    if(request.signal.aborted)return;
    if(data?.prompt_id!==id||!data.summary)throw Error('任务响应不匹配，请刷新');
    showTaskDetail(box,data);
  }catch(e){
    if(request.signal.aborted)return;
    box.textContent=`详情读取失败：${e.message} `;
    box.append(taskButton('重试','',()=>{box.hidden=true;return toggleTaskDetail(view);}));
  }finally{if(view.request===request)view.request=null;}
}

function markRemoved(id){
  const job=sessionJobs.get(id);
  if(job){job.status='cancelled';jobButtons();}
  if(state.job===id){
    watchVersion++;clearTimeout(state.timer);resumeJob=null;
    $('#renderState').textContent='已移除';$('#result').textContent='该任务已从等待队列移除。';
  }
}
async function removeWaiting(view){
  const {id,remove}=view;
  if(!queueActive||document.hidden||removingJobs.has(id)||!remove||
     taskLists.get($('#liveJobs'))?.get(id)!==view)return;
  removingJobs.add(id);remove.disabled=true;
  let submitted=false;
  try{
    // Check again before showing the confirmation. The server independently checks
    // the raw queue after confirmation, immediately before sending delete:[id].
    const live=await studio('queue');
    if(!queueActive||document.hidden)return;
    if(live.running.some(r=>r.prompt_id===id))return toast(removeLabels.running);
    if(live.pending.filter(r=>r.prompt_id===id).length!==1){
      const d=await api('/api/job?id='+encodeURIComponent(id)+'&detail=1',{cache:'no-store'});
      const status=d?.prompt_id!==id?'uncertain':d.source==='history'?'finished':
        d.status==='running'?'running':d.status==='unknown'?'not_found':'uncertain';
      return toast(removeLabels[status],4200);
    }
    if(taskLists.get($('#liveJobs'))?.get(id)!==view)return;
    if(!confirm(`仅移除这一条等待任务？\n\n${id}\n\n如果已经开始，不会中断执行。`))return;
    submitted=true;
    const result=await post('/api/queue/cancel_pending',{prompt_id:id});
    let status=result?.prompt_id===id?result.state:'uncertain';
    if(!Object.hasOwn(removeLabels,status)||result.cancelled!==(status==='removed'))status='uncertain';
    if(status==='removed')markRemoved(id);
    toast(removeLabels[status],4500);
  }catch(e){toast(submitted?removeLabels.uncertain:`未发送移除请求：${e.message}`,4500);}
  finally{
    if(queueActive&&!document.hidden)await refreshQueue();
    removingJobs.delete(id);remove.disabled=false;
    const current=taskLists.get($('#liveJobs'))?.get(id);
    if(current?.remove)current.remove.disabled=false;
  }
}
function taskView(row,live){
  const id=row.prompt_id, line=taskElement('article','taskLine job-row');
  const box=taskElement('div','job-detail');box.hidden=true;
  const view={id,line,box,status:row.status};
  const track=()=>{switchPage('gen');followJob(id);};
  const pick=taskButton(id,'job-id',track);pick.title='在创作台跟踪此任务';
  const badge=taskElement('span','job-status',jobLabels[row.status]||row.status);
  badge.dataset.status=row.status;
  view.toggle=taskButton('查看详情','job-toggle',()=>toggleTaskDetail(view));
  view.toggle.setAttribute('aria-expanded','false');
  line.append(badge,pick,view.toggle);
  if(live&&row.status==='queued'){
    view.remove=taskButton('移除等待任务','danger job-remove',()=>removeWaiting(view));
    view.remove.disabled=removingJobs.has(id);line.append(view.remove);
  }
  if(!live)for(const o of (row.outputs||[]).slice(0,6)){
    const btn=taskButton('视频','job-preview',track);btn.title=o.file;
    if(o.kind==='image'){
      const img=taskElement('img');img.loading='lazy';img.src=mediaURL(o.file);img.alt='查看输出';
      btn.replaceChildren(img);btn.onclick=()=>openViewer(img.src,o.file);
    }
    line.append(btn);
  }
  line.append(box);return view;
}
function renderTasks(target,rows,live,error=''){
  const previous=taskLists.get(target)||new Map(), next=new Map();
  for(const row of rows){
    const id=row.prompt_id;
    if(typeof id!=='string'||!id||next.has(id))continue;
    const existing=previous.get(id);
    const view=existing?.status===row.status?existing:taskView(row,live);
    next.set(id,view);
    const job=sessionJobs.get(id);if(job)job.status=row.status;
  }
  for(const [id,view] of previous)if(next.get(id)!==view)view.request?.abort();
  taskLists.set(target,next);
  if(!next.size){target.textContent=error||(live?'队列空闲':'还没有执行记录');return;}
  // Avoid destroying focus, selected text or open panels on an unchanged poll.
  const order=[...next.values()].map(view=>view.line);
  if(target.children.length!==order.length||order.some((el,i)=>target.children[i]!==el))target.replaceChildren(...order);
}
function watchQueue(active){
  $('#clearQueue').disabled=true;
  queueActive=active;clearTimeout(queueTimer);queueVersion++;
  if(active){if(!document.hidden)return refreshQueue();return;}
  for(const [target,views] of taskLists){
    for(const view of views.values())view.request?.abort();
    target.replaceChildren();
  }
  taskLists.clear();
  clearMemoryRows();memoryState=null;
  const memoryMeta=$('#memoryMeta');if(memoryMeta)memoryMeta.textContent='';
  const memoryNotice=$('#memoryNotice');if(memoryNotice){memoryNotice.hidden=true;memoryNotice.textContent='';}
  updateMemoryControls();
}
async function refreshQueue(){
  clearTimeout(queueTimer);const ver=++queueVersion;
  if(!queueActive||document.hidden)return;
  if(typeof window!=='undefined' && window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost())return;
  const clear=$('#clearQueue'),notice=$('#queueNotice');
  const failures=[];
  const draw=async(op,selector,live)=>{
    try{
      const d=await studio(op);if(ver!==queueVersion)return;
      const rows=live?['running','pending'].flatMap(k=>d[k].map(row=>({...row,status:k==='pending'?'queued':'running'}))):d.items;
      renderTasks($(selector),rows,live);jobButtons();
      if(live)clear.disabled=false;
    }catch(e){
      if(ver!==queueVersion)return;
      if(live)clear.disabled=true;
      failures.push(e.message);
      renderTasks($(selector),[],live,'暂时无法读取');
    }
  };
  await Promise.all([draw('queue','#liveJobs',true),draw('history','#pastJobs',false),refreshMemory()]);
  if(ver===queueVersion && notice){
    notice.hidden=!failures.length;
    notice.textContent=[...new Set(failures)].join(' · ');
  }
  if(ver===queueVersion&&queueActive&&!document.hidden &&
     !(typeof window!=='undefined' && window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost()))
    queueTimer=setTimeout(refreshQueue,7000);
}
document.addEventListener?.('visibilitychange',()=>{
  if(document.hidden){clearTimeout(queueTimer);queueVersion++;return;}
  if(queueActive)refreshQueue();
  if(resumeJob){const tick=resumeJob;resumeJob=null;tick();}
});
$('#refreshQueue').onclick=refreshQueue;
$('#clearQueue').onclick=()=>globalAction('clear','清空所有等待中的任务？不会打断正在生成的任务。');
$('#rerunUnfinished').onclick=()=>rerunMemory();

// Task memory: records queued task parameters (max 100) and lets unfinished
// tasks be resubmitted after ComfyUI closes or restarts.
const memoryLabels={queued:'等待中',running:'运行中',done:'已完成',error:'失败',cancelled:'已取消',lost:'未完成·已丢失',rerunning:'重跑提交中',uncertain:'重跑待核实'};
const memoryRows=new Map();
let memoryBusy=false, memoryState=null;
function updateMemoryControls(){
  const button=$('#rerunUnfinished');
  if(button)button.disabled=memoryBusy||!memoryState?.enabled||!(Number(memoryState?.unfinished)>0);
}
function memoryView(row){
  const id=row.prompt_id, line=taskElement('article','taskLine job-row');
  const box=taskElement('div','job-detail');box.hidden=true;
  const view={id,line,box,request:null,key:''};
  const badge=taskElement('span','job-status',memoryLabels[row.status]||row.status);
  badge.dataset.status=row.status;
  const when=row.created_at?new Date(Number(row.created_at)*1000).toLocaleString():'';
  const source=row.source==='framework'?'框架提交':row.source==='comfyui'?'ComfyUI 前端':'其它来源';
  const toggle=taskButton('查看参数','job-toggle',()=>toggleMemoryDetail(view));
  toggle.setAttribute('aria-expanded','false');
  view.toggle=toggle;
  line.append(badge,taskElement('code','job-id',id),
    taskElement('span','job-source',[source,when,row.run_count>1?('第 '+row.run_count+' 次提交'):'',row.output_count?('输出 '+row.output_count):''].filter(Boolean).join(' · ')),toggle);
  if(row.can_rerun)line.append(taskButton('重跑','',()=>rerunMemory(id)));
  if(row.error)line.append(taskElement('p','job-notice','失败/取消原因：'+row.error));
  if(row.preview)line.append(taskElement('p','job-notice','提示词：'+row.preview));
  line.append(box);
  return view;
}
async function toggleMemoryDetail(view){
  const {id,box,toggle}=view;
  if(!box.hidden){
    view.request?.abort();view.request=null;box.hidden=true;box.replaceChildren();
    toggle.textContent='查看参数';toggle.setAttribute('aria-expanded','false');return;
  }
  const request=new AbortController();view.request=request;
  toggle.setAttribute('aria-expanded','true');toggle.textContent='收起参数';
  box.hidden=false;box.textContent='正在读取任务参数…';
  try{
    const data=await api('/api/queue/memory/detail?id='+encodeURIComponent(id),{cache:'no-store',signal:request.signal});
    if(request.signal.aborted)return;
    if(data?.prompt_id!==id||!data.summary)throw Error('任务响应不匹配，请刷新');
    showTaskDetail(box,data);
  }catch(e){
    if(request.signal.aborted)return;
    box.textContent='详情读取失败：'+e.message+' ';
    box.append(taskButton('重试','',()=>{box.hidden=true;return toggleMemoryDetail(view);}));
  }finally{if(view.request===request)view.request=null;}
}

function clearMemoryRows(){
  for(const view of memoryRows.values())view.request?.abort();
  memoryRows.clear();
  const box=$('#memoryJobs');if(box)box.replaceChildren();
}
function renderMemory(){
  const target=$('#memoryJobs'),meta=$('#memoryMeta'),notice=$('#memoryNotice');
  if(!target)return;
  const data=memoryState;
  if(!data){
    clearMemoryRows();
    if(meta)meta.textContent='';
    updateMemoryControls();return;
  }
  const limit=document.getElementById?.('memoryLimit');
  if(limit) limit.hidden=!data.enabled;
  if(!data.enabled){
    clearMemoryRows();
    target.textContent='任务记忆已关闭';
    if(meta)meta.textContent='';
    if(notice){notice.hidden=true;notice.textContent='';}
    updateMemoryControls();return;
  }
  const rows=Array.isArray(data.items)?data.items:[];
  const next=new Map();
  for(const row of rows){
    const id=row.prompt_id;
    if(typeof id!=='string'||!id||next.has(id))continue;
    const key=[row.status,row.source,row.run_count,row.output_count,row.can_rerun,row.error||'',row.preview||''].join('|');
    let view=memoryRows.get(id);
    if(!view||view.key!==key){
      view?.request?.abort();
      view=memoryView(row);view.key=key;
    }
    next.set(id,view);
  }
  for(const [id,view] of memoryRows)if(next.get(id)!==view)view.request?.abort();
  memoryRows.clear();
  for(const [id,view] of next)memoryRows.set(id,view);
  const order=[...next.values()].map(view=>view.line);
  if(target.children.length!==order.length||order.some((el,i)=>target.children[i]!==el))target.replaceChildren(...order);
  if(!order.length)target.textContent='还没有记录到任务';
  if(meta){
    const watcher=data.watcher||{};
    const bits=[`已记录 ${data.count} / ${data.limit}`,`未完成 ${data.unfinished}`];
    if(watcher.comfy_up===false)bits.push('ComfyUI 离线，未完成状态等待恢复后核对');
    meta.textContent=bits.join(' · ');
  }
  updateMemoryControls();
}
async function refreshMemory(){
  if(!queueActive||document.hidden)return;
  if(typeof window!=='undefined'&&window.BridgeSDK&&window.BridgeSDK.isAuthLost&&window.BridgeSDK.isAuthLost())return;
  const ver=queueVersion;
  let data;
  try{
    data=await api('/api/queue/memory',{cache:'no-store'});
  }catch(e){
    if(ver!==queueVersion||!queueActive||document.hidden)return;
    if(e&&(e.status===401||e.unauthorized))return;
    memoryState=null;clearMemoryRows();
    const target=$('#memoryJobs'),meta=$('#memoryMeta'),notice=$('#memoryNotice');
    if(notice){notice.hidden=false;notice.textContent='';}
    if(meta)meta.textContent='';
    if(target)target.textContent=e.status===403?'仅管理员可查看任务记忆与重跑。':'任务记忆读取失败：'+e.message;
    updateMemoryControls();return;
  }
  if(ver!==queueVersion||!queueActive||document.hidden)return;
  memoryState=data;
  const notice=$('#memoryNotice');
  if(notice){notice.hidden=true;notice.textContent='';}
  renderMemory();
}
async function rerunMemory(pid){
  if(memoryBusy)return;
  if(!memoryState?.enabled)return toast('任务记忆功能已关闭');
  const question=pid?`按原参数重跑这条未完成任务？\n\n${pid}`:'按原参数重跑所有未完成任务？\n\n仍在排队/运行或已结束的会自动跳过。';
  if(!confirm(question))return;
  memoryBusy=true;updateMemoryControls();
  const notice=$('#memoryNotice');
  try{
    const result=await post('/api/queue/memory/rerun',pid?{prompt_id:pid}:{});
    const reran=Array.isArray(result?.reran)?result.reran.length:0;
    const failed=Array.isArray(result?.failed)?result.failed:[];
    const skipped=Number(result?.skipped)||0;
    const parts=[];
    if(reran)parts.push(`已重跑 ${reran} 条`);
    if(skipped)parts.push(`跳过 ${skipped} 条`);
    if(failed.length)parts.push(`失败 ${failed.length} 条`);
    toast(parts.join(' · ')||'没有需要重跑的任务',4500);
    if(notice){
      notice.hidden=!failed.length;
      notice.textContent=failed.length?'部分任务重跑失败：'+failed.map(item=>`${item.prompt_id} · ${item.message||item.code||'失败'}`).join('；'):'';
    }
    await refreshQueue();
  }catch(e){
    toast('重跑失败：'+e.message,4500);
    if(notice){notice.hidden=false;notice.textContent='重跑失败：'+e.message;}
  }finally{memoryBusy=false;updateMemoryControls();}
}
