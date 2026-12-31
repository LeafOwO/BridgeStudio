// The shell supplies the route, including cached panels which never reload.
const jobPerformance = (() => {
  const key = 'bridge.interface.performance';
  let route = 'gen', mode = 'standard', away = false, stopped = false, previewOverride;
  try { if(localStorage.getItem(key) === 'priority') mode = 'priority'; } catch { /* Session only. */ }

  function policy(visible){
    const priority = mode === 'priority';
    return Object.freeze({mode, visible, route,
      preview:visible && route === 'gen' && (previewOverride ?? !priority) && !$('#resultCard')?.closest?.('.wb-hidden'),
      backgroundConcurrency:visible ? (priority ? 1 : 4) : 0,
      deferModelLoads:!visible || priority});
  }
  const visible = () => !document.hidden && !away && !stopped;
  let current = policy(visible());
  function deliver(doc, detail){
    for(const video of doc.querySelectorAll('video')){
      if(!video.paused && (!detail.visible || !video.getClientRects().length)) video.pause();
    }
    const target = doc.defaultView;
    target.dispatchEvent(new target.CustomEvent('mimi:performance',{detail}));
  }
  function notifyPanel(frame){
    if(frame.contentDocument?.defaultView){
      const visible = current.visible && !frame.hidden && !$('#panelHost').hidden;
      deliver(frame.contentDocument,policy(visible));
    }
  }
  function update(){
    const next = policy(visible());
    if(Object.keys(next).every(k=>current[k] === next[k])) return;
    const visibilityChanged = next.visible !== current.visible;
    current = next;
    if(visibilityChanged){
      if(!current.visible){clearTimeout(queueTimer);queueVersion++;}
      else if(queueActive)refreshQueue();
    }
    liveWatch?.update();
    if(document.defaultView){
      deliver(document,current);
      document.querySelectorAll('#panelHost iframe').forEach(notifyPanel);
    }
  }
  function serviceStopped(){
    stopped = true;
    update();
  }
  function select(value){
    mode = value === 'priority' ? 'priority' : 'standard';
    previewOverride = undefined;
    update();
  }
  function activate(name){
    route = name;
    update();
  }
  function preview(value){
    previewOverride = value;
    update();
  }
  const snapshot = () => current;
  if(typeof window !== 'undefined'){
    window.MimiPerformance = Object.freeze({snapshot});
    window.addEventListener?.('storage',e=>{if(e.key === key || e.key === null) select(e.newValue);});
    window.addEventListener?.('pagehide',()=>{away = true;update();});
    window.addEventListener?.('pageshow',()=>{away = false;update();});
    window.addEventListener?.('bridge:unauthorized',()=>{
      if(!liveWatch)return;
      stopTracking();
      $('#result').textContent='登录已过期，请重新登录';
    });
  }
  return {key,snapshot,visible,select,activate,preview,update,notifyPanel,serviceStopped};
})();

function renderOutputs(items){
  const policy = jobPerformance.snapshot();
  const conserve = policy.mode === 'priority' || !policy.preview;
  const html = (items||[]).map(o=>{
    if(!o) return '';
    if(o.kind==='text') return `<pre class="outtext">${esc((o.content||'').slice(0,4000))}</pre>`;
    const kind=o.kind||'image';
    if(!['image','video','audio'].includes(kind)) return '';
    const url = (typeof safeMediaURL==='function') ? safeMediaURL(o.url) : o.url;
    if(!url) return '';
    if(kind==='video') return `<video src="${esc(url)}" controls playsinline preload="${conserve?'none':'metadata'}" style="width:100%;border-radius:10px;margin-top:8px"></video>`;
    if(kind==='audio') return `<audio src="${esc(url)}" controls preload="${conserve?'none':'metadata'}" style="width:100%;margin-top:8px"></audio>`;
    return `<img src="${esc(url)}" ${conserve?'loading="lazy" decoding="async" ':''}style="width:100%;border-radius:10px;margin-top:8px;cursor:pointer" data-url="${esc(url)}" data-name="${esc(o.filename||o.name||'')}" class="resimg">`;
  }).join('');
  return html || '<div class="hint">完成但没有可显示的输出（支持 SaveImage / PreviewImage / SaveImageKJ / SaveVideo 等；若仍为空请检查工作流输出节点）</div>';
}

const sessionJobs = new Map();
const jobLabels={queued:'等待中',running:'执行中',done:'完成',success:'完成',error:'失败',cancelled:'已取消',unknown:'等待确认'};
const finishedJob=status=>['done','success','error','cancelled'].includes(status);
const backgroundJob=job=>!job.batch && job.id!==state.job && !finishedJob(job.status) && (job.missed||0)<10;
let checkingJobs=false;
// Piggyback on status refresh, rotating through at most four other session jobs per tick.
async function refreshSessionJobs(){
  if(checkingJobs||!jobPerformance.visible()||window.BridgeSDK?.isAuthLost?.())return;
  const refreshing = batchJobs.refresh();
  const pending=[...sessionJobs.values()].filter(backgroundJob);
  if(!pending.length)return refreshing;
  checkingJobs=true;
  let changed=false;
  try{
    pending.sort((a,b)=>(a.checked||0)-(b.checked||0));
    if(jobPerformance.snapshot().mode === 'priority') await refreshing;
    for(const job of pending.slice(0,jobPerformance.snapshot().backgroundConcurrency)){
      if(!jobPerformance.visible()||window.BridgeSDK?.isAuthLost?.())break;
      if(sessionJobs.get(job.id)!==job||job.id===state.job||finishedJob(job.status))continue;
      job.checked=Date.now();
      const before=job.status;
      try{
        const d=await api('/api/job?id='+encodeURIComponent(job.id));
        if(sessionJobs.get(job.id)!==job||job.id===state.job||job.status!==before)continue;
        job.missed=d.status==='unknown'?(job.missed||0)+1:0;
        if(d.status!==before&&!(before==='running'&&d.status==='queued')){
          job.status=d.status;changed=true;
        }
      }catch(e){
        if(e?.status===401||e?.unauthorized)break;
        job.missed=(job.missed||0)+1;
      }
    }
    if(changed)jobButtons();
    batchJobs.signal();
  }finally{checkingJobs=false;}
  return refreshing;
}
function mediaURL(file){return '/api/image?path='+encodeURIComponent(file);}
function jobButtons(){
  const box=$('#recentJobs');box.replaceChildren();
  batchJobs.recent(box);
  for(const job of [...sessionJobs.values()].reverse()){
    if(job.target && job.target!==$('#instanceSel')?.value)continue;
    const b=document.createElement('button');b.classList.toggle('active',job.id===state.job);
    b.textContent=`${job.id.slice(0,7)} · ${jobLabels[job.status]||job.status}`;
    b.title=job.workflow||job.id; b.onclick=()=>followJob(job.id,job.target);box.append(b);
  }
}
async function generate(){
  if(!state.detail||state.sending||state.loading||!batchJobs.canSubmit())return;
  let params;
  try{params=collectParams(true);}catch(e){return toast(e.message);}
  const wf=state.wf, slot=state.detail.prompt_slot;
  if(slot&&!params[slot]&&!params.__studio_words?.length)return toast('请先填写画面描述');
  const count=Number($('#copies').value), plan=$('#seedPlan').value;
  if(!batchJobs.validCount(count))return;
  if(!['fixed','random','step'].includes(plan))return toast('请选择种子策略');
  const inputs=activeSeedInputs();
  const seeds=inputs.map(el=>el.dataset.k);
  if(seeds.some(key=>params[key]!=null&&!/^-?\d+$/.test(params[key])))return toast('种子必须是整数');
  const batch=[];
  for(let i=0;i<count;i++){
    const copy={...params};
    for(const el of inputs){
      if(el.dataset.fixed==='1')continue;
      const k=el.dataset.k;
      if(plan==='random')copy[k]=randomSeed();
      if(plan==='step')copy[k]=String(BigInt(params[k]||0)+BigInt(i));
    }
    batch.push(copy);
  }
  await enqueue(wf,batch);
}
function enqueue(workflow, batch){
  return batchJobs.submit(workflow, batch);
}

const batchJobs = (() => {
  const labels = {accepted:'待派发', submitting:'投递中', submitted:'已投递', running:'运行中',
    receipt_unknown:'回执待核对', completed:'已完成', failed:'失败', cancelled:'已取消'};
  const terminal = item => ['completed','failed','cancelled'].includes(item.status);
  const active = batch => batch.items.some(item => !terminal(item));
  const currentTarget = () => $('#instanceSel')?.value;
  function localAdmin(){
    const panels = typeof window !== 'undefined' && window.agentBridgePanels;
    return panels?.ready?.() && panels.localAdmin?.();
  }
  const batches = new Map(), views = new Map(), replay = new Map(), controls = new Map();
  const receiptKey = 'mimi.pendingOperation';
  let section, heading, notice, rows, reading, sending, closing;
  let pending, pendingVersion, autoFollow, rejected, failure = '', readError = '';
  let checkedStorage = false, missing = false;
  let tracked = {}, lastSignal, failedOperation;
  const runKey = 'mimi.pendingRun';
  let sequence, unconfirmedRun, checkedRun = false;

  function maxCopies(){return localAdmin() ? 20 : 16;}
  function validCount(count){
    const limit = maxCopies();
    if(Number.isInteger(count) && count >= 1 && count <= limit) return true;
    toast('次数范围为 1 至 ' + limit);
    return false;
  }

  // /api/run has no operation ID. Only counts survive a reload, never a replayable plan.
  function markRun(progress){
    unconfirmedRun = progress;
    try{
      if(progress) window.sessionStorage?.setItem(runKey,progress);
      else window.sessionStorage?.removeItem(runKey);
    }catch{
      toast('无法保存本页提交状态，刷新前请先核对任务中心');
    }
  }

  function checkRun(){
    if(checkedRun || !window.agentBridgePanels?.ready?.() || localAdmin()) return;
    checkedRun = true;
    try{unconfirmedRun = window.sessionStorage?.getItem(runKey);}
    catch{toast('无法读取本页提交状态，请先核对任务中心');}
    if(unconfirmedRun){
      failure = '上次提交回执待核对 · 已确认 ' + unconfirmedRun + ' · 请查看任务中心';
      render();
    }
  }

  function syncPanel(){
    $('#copies').max = String(maxCopies());
    if(localAdmin()) stopSequence('面板身份已变化');
    checkRun();
  }

  // Use the same prompt and ledger snapshots as the creator. Never include job data in the event.
  function signal(replay = false){
    if(typeof window === 'undefined' || !window.dispatchEvent || !window.CustomEvent) return;
    const target = currentTarget();
    const status = (!tracked.target || tracked.target === target) && tracked.status;
    const live = status && !finishedJob(status);
    const detail = {
      active: !!(sending || sequence?.running || pending || live),
      error: !!(failure || readError || status === 'error')
    };
    let progress = live ? tracked.progress : undefined;
    for(const batch of batches.values()){
      if(target && batch.target !== target) continue;
      if(batch.operation_id === failedOperation) detail.error = true;
      if(!active(batch)) continue;
      if(batch.items.some(item=>item.status === 'failed' || item.status === 'receipt_unknown')) detail.error = true;
      // /api/job can finish before the worker reconciles the same prompt.
      if(!live){
        const selected = status && batch.items.find(item=>item.prompt_id === state.job);
        const done = batch.items.filter(item=>item === selected || terminal(item)).length;
        if(done === batch.items.length) continue;
        if(!detail.active || selected) progress = done ? done / batch.items.length : undefined;
      }
      detail.active = true;
      if(batch.blocked) detail.error = true;
    }
    if(!detail.active) detail.active = [...sessionJobs.values()].some(backgroundJob);
    if(!detail.error && detail.active && progress !== undefined) detail.progress = progress;
    if(!replay && lastSignal?.active === detail.active && lastSignal.error === detail.error &&
       lastSignal.progress === detail.progress) return;
    lastSignal = Object.freeze(detail);
    window.dispatchEvent(new window.CustomEvent('mimi:taskstatus',{detail:lastSignal}));
  }

  function track(status, target, sample){
    if(!status){
      tracked = {};
      signal();
      return;
    }
    if(tracked.id !== state.job) failedOperation = null;
    const job = sessionJobs.get(state.job);
    if(job?.batch && finishedJob(job.status) && !finishedJob(status)) status = job.status;
    tracked = {id:state.job,status,target};
    if(status === 'running' && sample?.state !== 'unknown' && Number.isFinite(sample?.value) &&
       Number.isFinite(sample.max) && sample.max > 0){
      tracked.progress = Math.max(0,Math.min(1,sample.value / sample.max));
    }
    signal();
  }

  // Only an opaque ID survives a reload during POST. Parameters stay in this page until takeover.
  function remember(request){
    pending = request;
    missing = false;
    try{
      if(request) window.sessionStorage?.setItem(receiptKey,request.operation_id);
      else window.sessionStorage?.removeItem(receiptKey);
    }catch{
      toast('本页无法保存接管标识，请在确认接管后再刷新');
    }
  }

  function recoverOperation(){
    if(checkedStorage || !localAdmin()) return;
    checkedStorage = true;
    try{
      const operation_id = window.sessionStorage?.getItem(receiptKey);
      if(operation_id){
        pending = {operation_id};
        failure = '接管待核对 · ' + operation_id;
      }
    }catch{
      toast('无法读取本页接管标识，请核对任务中心');
    }
  }

  function validate(batch, expected){
    const id = value => typeof value === 'string' && value.trim();
    if(!id(batch?.operation_id) || !id(batch.batch_id) || !id(batch.target) ||
       !Array.isArray(batch.items) || !batch.items.length ||
       batch.items.some(item => !id(item?.job_id) || !Object.hasOwn(labels,item.status) ||
         (item.prompt_id != null && !id(item.prompt_id)) ||
         (['submitted','running','completed'].includes(item.status) && !id(item.prompt_id))) ||
       new Set(batch.items.map(item=>item.job_id)).size !== batch.items.length ||
       !(Object.hasOwn(labels,batch.status) || ['paused','cancel_requested'].includes(batch.status))){
      throw Error('批次回执不完整，请重新核对');
    }
    if(expected && expected.operation_id !== batch.operation_id) throw Error('批次操作 ID 不匹配');
    if(expected?.items && (expected.target !== batch.target ||
       expected.items.length !== batch.items.length || (expected.batch_id && expected.batch_id !== batch.batch_id) ||
       expected.items.some((item,i) => (item.job_id && item.job_id !== batch.items[i].job_id) ||
         (item.workflow && batch.items[i].workflow && item.workflow !== batch.items[i].workflow)))){
      throw Error('批次回执与原请求不匹配');
    }
    return batch;
  }

  function describe(batch){
    const counts = new Map();
    for(const item of batch.items) counts.set(item.status,(counts.get(item.status)||0)+1);
    const done = batch.items.filter(terminal).length;
    const name = batch.items[0].workflow || replay.get(batch.items[0].job_id)?.workflow;
    const parts = [name, batch.batch_id.slice(0,8), batch.target, '已结束 ' + done + '/' + batch.items.length].filter(Boolean);
    if(batch.paused && counts.has('accepted')) parts.push('已暂停派发');
    if(batch.cancel_requested && active(batch)) parts.push('已请求取消');
    if(batch.blocked) parts.push('派发受阻 · ' + batch.blocked);
    for(const [status,count] of counts) parts.push(labels[status] + ' ' + count);
    return parts.join(' · ');
  }

  function itemRow(batch, item, index){
    const row = taskElement('li','batch-item');
    const label = taskElement('span','job-status',labels[item.status]);
    label.dataset.status = item.status;
    row.append(taskElement('span','',String(index+1)), label,
      taskElement('code','',item.job_id));
    if(item.prompt_id && item.status === 'receipt_unknown'){
      row.append(taskElement('code','',item.prompt_id));
    }else if(item.prompt_id){
      const track = taskButton(item.prompt_id,'job-id',()=>{
        if(batch.target !== currentTarget()) return toast('请先切回实例 ' + batch.target);
        switchPage('gen');
        followJob(item.prompt_id,batch.target);
      });
      track.title = '在创作台跟踪此任务';
      row.append(track);
    }
    const info = [item.workflow, item.cancel_requested && !terminal(item) && '已请求取消',
      item.code, ...(item.outputs||[]).map(output => output.filename)].filter(Boolean);
    if(info.length) row.append(taskElement('span','batch-info',info.join(' · ')));
    return row;
  }

  function batchRow(batch){
    const op = batch.operation_id;
    const key = JSON.stringify(batch);
    const previous = views.get(op);
    if(previous?.key === key) return previous.row;
    const row = taskElement('article','batch-row');
    const details = taskElement('details','');
    details.open = previous?.details.open ?? false;
    details.append(taskElement('summary','',describe(batch)),
      taskElement('code','batch-info','批次 ' + batch.batch_id + ' · 操作 ' + op));
    details.ontoggle = ()=>{
      if(!details.open) return;
      const list = taskElement('ol','batch-items');
      batch.items.forEach((item,i)=>list.append(itemRow(batch,item,i)));
      details.append(list);
      details.ontoggle = null;
    };
    if(details.open) details.ontoggle();
    row.append(details);
    const buttons = taskElement('div','job-tools');
    if(active(batch) && !batch.cancel_requested){
      if(batch.items.some(item => item.status === 'accepted')){
        const action = batch.paused ? 'resume' : 'pause';
        buttons.append(taskButton(batch.paused ? '继续派发' : '暂停派发','',()=>control(batch,action)));
      }
      buttons.append(taskButton('取消批次','danger',()=>control(batch,'cancel')));
      for(const button of buttons.children) button.disabled = controls.has(op);
      row.append(buttons);
    }
    views.set(op,{key,row,details,buttons});
    return row;
  }

  function sequenceActions(box,plan){
    if(plan.running){
      if(plan.stopped || plan.sent + 1 >= plan.items.length) return;
      box.append(taskButton('停止后续提交','',()=>{
        if(sequence !== plan || !plan.running) return;
        stopSequence('已停止后续提交');
        render();
      }));
      return;
    }
    box.append(taskButton('继续未提交项','',()=>{
      if(sequence !== plan) return;
      return run(()=>sendSequence(plan));
    }),taskButton('放弃剩余项','',()=>{
      if(sequence !== plan || state.sending || !confirm('放弃本页剩余计划？已提交的任务仍会执行。')) return;
      sequence = null;
      failure = '';
      render();
    }));
  }

  function recoveryActions(box){
    if(sequence) return sequenceActions(box,sequence);
    if(sending) return;
    if(unconfirmedRun){
      if(box !== notice){
        box.append(taskButton('查看任务中心','',()=>switchPage('queue')));
        return;
      }
      box.append(taskButton('已在任务中心核对','',()=>{
        if(!unconfirmedRun || state.sending || !confirm('已核对队列、执行记录和输出？再次生成会从第一项开始，可能重复。')) return;
        markRun(null);
        failure = '';
        render();
      }));
    }else if(pending){
      box.append(taskButton('核对接管','',()=>retry(false)));
      if(pending.items) box.append(taskButton('重试原批次','',()=>retry(true)));
      if(missing) box.append(taskButton('结束核对','',()=>{
        if(sending || closing || !pending || !missing) return;
        if(!confirm('后台暂未查到本次操作。若仍在接管中，再次生成可能重复。确认结束本页核对？')) return;
        remember(null);
        failure = '';
        render();
      }));
    }else if(rejected){
      box.append(taskButton('放弃本次提交','',()=>{
        rejected = null;
        failure = '';
        render();
      }));
    }
  }

  function submissionNotice(){
    if(!sequence?.running) return failure;
    return '本页已提交 ' + sequence.sent + '/' + sequence.items.length + ' · ' +
      (sequence.stopped || '逐项提交中，请保持页面打开');
  }

  function render(){
    if(!section){
      section = taskElement('section','card generation-batches');
      heading = taskElement('h2','');
      notice = taskElement('div','job-notice');
      notice.setAttribute('role','status');
      rows = taskElement('div','');
      section.append(heading,notice,rows);
      $('#queueNotice').after(section);
    }
    heading.textContent = localAdmin() ? '生成批次' : '本页提交';
    notice.textContent = [submissionNotice(),readError].filter(Boolean).join(' · ');
    recoveryActions(notice);
    notice.hidden = !notice.textContent;
    section.hidden = !batches.size && notice.hidden;
    const order = Array.from(batches.values(),batchRow);
    if(order.length !== rows.children.length || order.some((row,i)=>rows.children[i] !== row)){
      rows.replaceChildren(...order);
    }
    jobButtons();
    signal();
  }

  function recent(box){
    const message = submissionNotice() || readError;
    if(message) box.append(taskElement('span','batch-alert',message));
    recoveryActions(box);
    const latest = [...batches.values()].find(active) || batches.values().next().value;
    if(latest) box.append(taskButton(describe(latest),'batch-link',()=>switchPage('queue')));
  }

  function project(){
    // Rebuild the current instance's receipt shortcuts. Reopen never reconstructs input from a receipt.
    const previous = new Map(sessionJobs);
    for(const [id,job] of sessionJobs) if(job.batch) sessionJobs.delete(id);
    for(const batch of [...batches.values()].reverse()){
      if(batch.target !== currentTarget()) continue;
      for(const item of batch.items){
        const id = item.prompt_id;
        if(!id) continue;
        if(item.status === 'receipt_unknown'){
          if(state.job === id && previous.get(id)?.batch === batch.batch_id){
            stopTracking();
            tracked = {};
            $('#renderState').textContent = labels.receipt_unknown;
            $('#result').textContent = '等待后台在原实例核对投递记录';
            $('#jobActions').replaceChildren();
          }
          continue;
        }
        const status = {submitted:'queued',completed:'done',failed:'error'}[item.status] || item.status;
        if(tracked.id === id && terminal(item)) tracked = {id,status,target:batch.target};
        const old = previous.get(id);
        const job = old?.batch === batch.batch_id ? old : {id,batch:batch.batch_id,target:batch.target};
        job.status = status;
        job.workflow = item.workflow || replay.get(item.job_id)?.workflow;
        job.params = replay.get(item.job_id)?.params;
        sessionJobs.set(id,job);
      }
    }
    while(sessionJobs.size > 32) sessionJobs.delete(sessionJobs.keys().next().value);
    render();
    if(autoFollow){
      const batch = batches.get(autoFollow.op);
      const item = batch?.items.find(item=>item.prompt_id && item.status !== 'receipt_unknown');
      if(!batch || autoFollow.version !== watchVersion || !active(batch) || item){
        const follow = item && autoFollow.version === watchVersion && batch.target === currentTarget();
        autoFollow = null;
        if(follow) followJob(item.prompt_id,batch.target);
      }
    }
  }

  function applyBatch(batch){
    reading = null;
    batches.set(batch.operation_id,batch);
    project();
  }

  function accepted(request,batch){
    if(!localAdmin()) throw Error('面板身份已变化，请重新核对');
    remember(null);
    failure = '';
    failedOperation = batch.status === 'failed' ? batch.operation_id : null;
    if(request.items){
      batch.items.forEach((item,i)=>replay.set(item.job_id,request.items[i]));
      while(replay.size > 32) replay.delete(replay.keys().next().value);
      autoFollow = {op:batch.operation_id,version:pendingVersion};
    }
    const older = [...batches];
    batches.clear();
    batches.set(batch.operation_id,batch);
    for(const [id,other] of older) if(id !== batch.operation_id) batches.set(id,other);
    reading = null;
    project();
    toast('后台已接管 ' + batch.items.length + ' 个任务');
  }

  async function readList(replayStatus = false){
    if(!localAdmin()) throw Error('请从本机管理员面板查询批次');
    recoverOperation();
    const request = reading = api('/api/batches',{cache:'no-store'});
    try{
      const data = await request;
      if(reading !== request) return;
      if(!localAdmin()) throw Error('面板身份已变化，请重新打开任务中心');
      if(!Array.isArray(data?.batches)) throw Error('批次列表不完整');
      const next = new Map();
      for(const batch of data.batches){
        validate(batch,batches.get(batch?.operation_id));
        if(next.has(batch.operation_id)) throw Error('批次列表包含重复的操作 ID');
        next.set(batch.operation_id,batch);
      }
      let match = !sending && pending && next.get(pending.operation_id);
      if(!match && pending && !pending.items && !sending && !missing){
        try{match = await lookup(pending);}
        catch(e){
          if(reading !== request) return;
          missing = e.code === 'batch_not_found';
          failure = '接管待核对 · ' + pending.operation_id + ' · ' + e.message;
        }
        if(reading !== request) return;
      }
      if(match) validate(match,pending);
      // Ignore historical failures on reopen, and retire the last error when new work arrives.
      if(!next.has(failedOperation)) failedOperation = null;
      const target = currentTarget();
      for(const [op,batch] of next){
        if(target && batch.target !== target) continue;
        if(!batches.has(op) && active(batch)) failedOperation = null;
        if(batch.status === 'failed' && batches.has(op) && active(batches.get(op))) failedOperation = op;
      }
      batches.clear();
      for(const [op,batch] of next) batches.set(op,batch);
      for(const op of views.keys()) if(!next.has(op)) views.delete(op);
      readError = '';
      if(replayStatus) lastSignal = null;
      if(match) accepted(pending,match);
      else project();
    }catch(e){
      if(reading !== request) return;
      readError = '批次读取失败 · ' + e.message;
      render();
      throw e;
    }finally{
      if(reading === request) reading = null;
    }
  }

  async function restore(){
    if(controls.size) await Promise.allSettled(controls.values());
    if(!closing) return readList(true);
    const previous = lastSignal;
    const result = await closing;
    if(previous === lastSignal) signal(true);
    return result;
  }

  function refresh(){
    if(localAdmin() && !reading && !closing && !sending && !controls.size &&
       jobPerformance.visible() && !window.BridgeSDK?.isAuthLost?.() &&
       (queueActive || pending || [...batches.values()].some(active) || readError)){
      return readList().catch(e=>toast('无法刷新生成批次 · ' + e.message));
    }
  }

  async function control(batch,action){
    const op = batch.operation_id;
    if(!localAdmin()) return toast('请从本机管理员面板操作批次');
    if(controls.has(op) || closing || views.get(op)?.key !== JSON.stringify(batch)) return;
    if(action === 'cancel' && !confirm('取消此批次的待派发任务，并请求取消已投递任务？运行中的任务可能仍会完成。')) return;
    reading = null;
    const request = post('/api/batches/control',{operation_id:op,action});
    controls.set(op,request);
    const view = views.get(op);
    for(const button of view.buttons.children) button.disabled = true;
    try{
      const result = validate(await request,batch);
      if(!localAdmin()) throw Error('面板身份已变化，请重新核对');
      readError = '';
      applyBatch(result);
    }catch(e){
      readError = '批次操作未确认 · ' + e.message;
      render();
      toast(readError,4500);
    }finally{
      controls.delete(op);
      for(const button of views.get(op)?.buttons.children||[]) button.disabled = false;
    }
  }

  async function lookup(request){
    const url = '/api/batches?operation_id=' + encodeURIComponent(request.operation_id);
    return validate(await api(url,{cache:'no-store'}),request);
  }

  async function deliver(request){
    if(!localAdmin()) throw Error('面板身份已变化，请重新核对');
    if(currentTarget() && currentTarget() !== request.target) throw Error('请先切回实例 ' + request.target);
    remember(request);
    $('#go').textContent = '等待后台接管…';
    let result;
    try{
      result = validate(await post('/api/batches',request),request);
    }catch(e){
      // The service rejects invalid input or a failed upstream preflight before ledger commit.
      if(['operation_conflict','comfy_down','comfy_timeout','comfy_http_error'].includes(e.code) ||
         [400,401,403,404,409,413,422,429].includes(e.status)){
        remember(null);
        rejected = e;
        throw e;
      }
      // A transport error can occur after commit. Only a read is safe without a user retry.
      try{result = await lookup(request);}
      catch(check){throw Object.assign(Error(e.message + ' · ' + check.message),{code:check.code});}
    }
    accepted(request,result);
  }

  function stopSequence(reason){
    if(sequence?.running) sequence.stopped = reason;
  }
  if(typeof window !== 'undefined'){
    window.addEventListener?.('pagehide',()=>stopSequence('页面已关闭'));
    window.addEventListener?.('bridge:unauthorized',()=>stopSequence('登录已过期'));
  }

  function checkSequence(plan){
    if(plan.stopped) throw Error(plan.stopped);
    const panels = window.agentBridgePanels;
    if(!panels?.ready?.() || panels.localAdmin() !== false || window.BridgeSDK?.isAuthLost?.()){
      throw Error('请重新确认面板身份');
    }
    if(currentTarget() !== plan.picker) throw Error('实例已切换，请先切回原实例');
  }

  async function submitRun(workflow,params,progress){
    markRun(progress);
    let reply;
    try{
      reply = await post('/api/run',{workflow,params});
    }catch(error){
      // A disconnected /prompt may look like an upstream outage after enqueue.
      const denied = [400,401,403,404,409,413,422,429].includes(error.status) ||
        ['prompt_rejected','plugin_unavailable'].includes(error.code);
      if(denied && error.code !== 'receipt_unknown') markRun(null);
      throw error;
    }
    const id = reply?.prompt_id;
    if(typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,200}$/.test(id) || sessionJobs.has(id) ||
       (reply.workflow != null && reply.workflow !== workflow) || (reply.status != null && reply.status !== 'queued')){
      throw Error('任务回执无效或重复');
    }
    markRun(null);
    return id;
  }

  async function sendSequence(plan){
    const {items,workflow} = plan;
    const version = watchVersion;
    plan.stopped = '';
    plan.running = true;
    try{
      while(plan.sent < items.length){
        checkSequence(plan);
        const progress = plan.sent + '/' + items.length;
        $('#go').textContent = '提交 ' + (plan.sent + 1) + '/' + items.length;
        if(items.length > 1){
          render();
          // Remote panels have no instance picker. Check the host again before each write.
          const {active} = await api('/api/instances',{cache:'no-store'});
          checkSequence(plan);
          if(typeof active !== 'string' || !active.trim() || (plan.target && active !== plan.target)){
            throw Error('请核对原实例，已停止后续提交');
          }
          plan.target = active;
        }
        const params = items[plan.sent];
        const id = await submitRun(workflow,params,progress);
        plan.sent++;
        sessionJobs.set(id,{id,workflow,params,status:'queued',target:plan.picker});
        if(sessionJobs.size > 32) sessionJobs.delete(sessionJobs.keys().next().value);
        if(plan.sent === 1 && version === watchVersion && !plan.stopped) followJob(id,plan.picker);
      }
      sequence = null;
      toast('已提交 ' + plan.sent + ' 个任务');
    }catch(error){
      const summary = '已提交 ' + plan.sent + '/' + items.length;
      if(unconfirmedRun){
        sequence = null;
        throw Error(summary + ' · 第 ' + (plan.sent+1) + ' 项回执待核对，请先查看任务中心');
      }
      if(items.length === 1 || plan.sent === items.length) sequence = null;
      throw Error(summary + ' · ' + error.message);
    }finally{
      plan.running = false;
    }
  }

  async function prepare(workflow,batch){
    const panels = window.agentBridgePanels;
    if(!panels?.ready?.()) throw Error('面板身份尚未确认');
    if(!panels.localAdmin()){
      sequence = {workflow,items:structuredClone(batch),sent:0,picker:currentTarget()};
      return sendSequence(sequence);
    }
    if(!window.MimiDraft?.save) throw Error('草稿服务尚未就绪');
    pendingVersion = watchVersion;
    const items = structuredClone(batch).map(params=>({workflow,params}));
    const selected = currentTarget();
    $('#go').textContent = '保存草稿…';
    const saved = await window.MimiDraft.save();
    if(!saved?.draft_id || !Number.isSafeInteger(saved.revision) || saved.revision < 1){
      throw Error('未确认草稿保存结果');
    }
    const target = selected || (await api('/api/instances')).active;
    if(!target) throw Error('请核对当前计算实例');
    await deliver({operation_id:crypto.randomUUID(),target,draft_id:saved.draft_id,revision:saved.revision,items});
  }

  async function run(action){
    if(sending || closing || state.sending) return;
    state.sending = true;
    updateSubmit();
    failure = '';
    rejected = null;
    failedOperation = null;
    if(finishedJob(tracked.status)) tracked = {};
    sending = action();
    signal();
    try{
      await sending;
    }catch(e){
      if(pending){
        missing = e.code === 'batch_not_found';
        failure = '接管待核对 · ' + pending.operation_id + ' · ' + e.message;
      }else failure = sequence || unconfirmedRun ? e.message : '生成失败 · ' + e.message;
      toast(failure,5000);
    }finally{
      sending = null;
      state.sending = false;
      updateSubmit();
      $('#go').textContent = '✦ 生成';
      render();
      refreshStatus();
    }
  }

  function retry(resend){
    const request = pending;
    if(!request) return;
    if(!localAdmin()) return toast('请从本机管理员面板核对批次');
    return run(async()=>{
      reading = null;
      let result;
      try{result = await lookup(request);}
      catch(e){
        if(!resend || !request.items || e.code !== 'batch_not_found') throw e;
        return deliver(request);
      }
      accepted(request,result);
    });
  }

  function canSubmit(){
    recoverOperation();
    checkRun();
    if(sequence || unconfirmedRun){
      toast(unconfirmedRun ? '请先到任务中心核对上次提交' : '请先在任务中心处理剩余项');
      return false;
    }
    if(pending){
      render();
      toast('上次提交状态不明，请先核对接管');
    }
    return !pending && !closing;
  }

  function submit(workflow,batch){
    if(state.sending || !canSubmit()) return;
    if(!validCount(Array.isArray(batch) ? batch.length : 0)) return;
    return run(()=>prepare(workflow,batch));
  }

  async function checkClose(){
    reading = null;
    recoverOperation();
    stopSequence('正在关闭页面');
    try{await sending;}
    catch(e){if(!pending) throw e;}
    if(rejected) throw rejected;
    if(sequence || unconfirmedRun) throw Error('请先到任务中心核对本页提交');
    if(pending){
      const request = pending;
      accepted(request,await lookup(request));
    }
    await Promise.all(controls.values());
    await readList();
    return {accepted:true,active:[...batches.values()].some(active)};
  }

  function beforeClose(){
    if(!closing) closing = checkClose().finally(()=>{closing = null;});
    return closing;
  }
  return {submit,canSubmit,validCount,syncPanel,restore,beforeClose,refresh,recent,track,signal};
})();
if(typeof window !== 'undefined'){
  window.MimiJobs = {restore:batchJobs.restore,beforeClose:batchJobs.beforeClose,syncPanel:batchJobs.syncPanel};
}
let watchVersion=0, liveWatch=null;
let viewerId, viewerSequence=0;
function progressPath(id, preview){
  viewerId ??= Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
  return '/api/progress?id='+encodeURIComponent(id)+'&viewer='+viewerId+
    '&seq='+(++viewerSequence)+'&preview='+(preview?'1':'0');
}
function stopTracking(){
  watchVersion++;
  clearTimeout(state.timer);
  liveWatch?.release();
  liveWatch=null;
  jobPerformance.preview(undefined);
}
function followJob(id,target){
  if(target && target!==$('#instanceSel')?.value)return toast('请先切回实例 '+target);
  const instance = target || $('#instanceSel')?.value;
  if(liveWatch && state.job === id && liveWatch.instance === instance)return;
  stopTracking();
  const version=watchVersion;
  state.job=id;jobButtons();
  const job=sessionJobs.get(id), box=$('#result');
  batchJobs.track(job?.status || 'unknown',target);
  function canTrack(){
    if(version!==watchVersion)return false;
    if(!instance || instance===$('#instanceSel')?.value)return true;
    stopTracking();
    $('#renderState').textContent='已暂停跟踪';
    box.textContent='请切回实例 '+instance+' 查看任务';
    batchJobs.track();
    return false;
  }
  $('#renderState').textContent='等待状态';box.textContent='正在获取任务…';$('#jobActions').replaceChildren();
  let missed=0, subscribed=false, paused=false, running=false, toggle;
  let liveBox=null, liveLabel=null, liveBar=null, liveImg=null, liveRev=null, liveAttached=false;
  function clearImage(){
    if(!liveImg)return;
    liveImg.hidden=true;
    if(liveRev!==null)liveImg.removeAttribute('src');
    liveRev=null;
  }
  function release(){
    clearImage();
    if(!subscribed)return;
    subscribed=false;
    // The server lease also expires if the page closes before keepalive is delivered.
    api(progressPath(id,false)+'&release=1',{keepalive:true}).catch(()=>{
      if(version===watchVersion && !subscribed && toggle) toggle.title='预览订阅将在到期后自动释放';
    });
  }
  function update(){
    const {visible,preview}=jobPerformance.snapshot();
    if(!preview)release();
    if(toggle){
      toggle.hidden=!running;
      if(preview)toggle.title='';
      toggle.textContent=preview?'关闭中间预览':'查看中间预览';
      toggle.setAttribute('aria-pressed',String(preview));
    }
    if(!visible){
      clearTimeout(state.timer);
      paused=true;
    }else if(paused){
      paused=false;
      tick();
    }
  }
  liveWatch={instance,release,update};
  function ensureLive(){
    if(liveBox) return liveBox;
    liveBox=document.createElement('div'); liveBox.className='tracking';
    liveLabel=document.createElement('strong');
    liveBar=document.createElement('progress'); liveBar.hidden=true;
    liveImg=document.createElement('img'); liveImg.className='livepreview';
    liveImg.alt='生成预览'; liveImg.hidden=true;
    liveImg.decoding='async';
    liveImg.onerror=clearImage;
    toggle=taskButton('','',()=>jobPerformance.preview(!jobPerformance.snapshot().preview));
    liveBox.append(liveLabel, liveBar, toggle, liveImg);
    return liveBox;
  }
  let request=0;
  async function tick(){
    if(!canTrack())return;
    if(!jobPerformance.visible()){paused=true;return;}
    const ticket=++request;
    const current=()=>ticket===request && !paused && canTrack();
    try{
      const d=await api('/api/job?id='+encodeURIComponent(id));
      if(!current())return;
      if(job&&!finishedJob(job.status)){job.status=d.status;job.missed=0;jobButtons();}
      $('#renderState').textContent=`${id.slice(0,7)} · ${jobLabels[d.status]||d.status}`;
      const done=finishedJob(d.status);
      if(done){
        release();
        liveWatch=null;
        jobPerformance.preview(undefined);
        batchJobs.track(d.status,target);
        if(d.status==='done'||d.status==='success'){
          const out=d.outputs?.length?d.outputs:(d.images||[]);
          box.innerHTML=renderOutputs(out);
          showStyleRecords(box,d.style_records);
          box.querySelectorAll('.resimg').forEach(el=>el.onclick=()=>openViewer(el.dataset.url,el.dataset.name));
          const image=out.find(item=>item.kind==='image'&&item.url);
          if(image){
            const file=new URL(image.url,location.origin).searchParams.get('path');
            if(file){addAction('查看元数据',()=>openImagePanel(file));addAction('用作参考图',()=>useReference(file));}
          }
          if(jobPerformance.snapshot().route === 'gal')loadGallery(true);
        }else box.textContent=d.status==='cancelled'?'任务已取消':[d.failure?.type,d.failure?.message||d.detail||'任务失败',d.hint].filter(Boolean).join(' · ');
        if(job?.params)addAction('用相同参数再生成',()=>{
          if(canTrack())return enqueue(job.workflow,[job.params]);
        });
        refreshStatus();return;
      }
      let progress=null;
      running=d.status==='running';
      const preview=running && jobPerformance.snapshot().preview;
      if(running){
        subscribed=preview;
        try{
          progress=await api(progressPath(id,preview),{timeout:5000});
        }catch(error){
          if(error?.status===401 || error?.unauthorized)throw error;
          // /api/job remains authoritative when the optional progress feed is down.
          if(current())release();
        }
      }else release();
      if(!current())return;
      if(progress?.prompt_id && progress.prompt_id!==id)progress=null;
      missed=d.status==='unknown'?missed+1:0;
      const failed = missed>=10 || progress?.state==='error';
      if(failed)release();
      batchJobs.track(failed?'error':d.status,target,progress);
      const label=progress?.max ? `采样 ${progress.value} / ${progress.max}` : d.queue_pos!=null?`排队位置 ${d.queue_pos}`:jobLabels[d.status];
      const wrap=ensureLive();
      update();
      if(!liveAttached){box.replaceChildren(wrap);liveAttached=true;}
      liveLabel.textContent=String(label);
      if(progress?.max){
        liveBar.hidden=false;
        liveBar.setAttribute('max',String(Number(progress.max)));
        liveBar.setAttribute('value',String(Number(progress.value)||0));
      }else liveBar.hidden=true;
      const pv=preview && subscribed && !failed && progress?.preview;
      if(pv && pv.rev!=null){
        if(liveRev!==pv.rev){
          liveRev=pv.rev;
          liveImg.src='/api/progress/preview?id='+encodeURIComponent(id)+'&rev='+encodeURIComponent(pv.rev);
          liveImg.hidden=false;
        }
      }else clearImage();
    }catch(e){
      if(!current())return;
      release();
      batchJobs.track('error',target);
      if(e && (e.status===401 || e.unauthorized)){stopTracking();box.textContent='登录已过期，请重新登录';return;}
      liveAttached=false;
      box.textContent=e.message;missed++;
    }
    if(missed>=10){stopTracking();box.textContent='暂时找不到该任务，已暂停跟踪。';addAction('重新查询',()=>followJob(id,target));return;}
    if(typeof window!=='undefined' && window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost()){
      stopTracking();box.textContent='登录已过期，请重新登录';return;
    }
    state.timer=setTimeout(tick,1600);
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
function showStyleRecords(box,records){
  for(const record of records||[]){
    const section=taskElement('section','job-group');
    section.append(taskElement('h4','', '画风记录 · #'+record.node));
    if(record.unavailable)section.append(taskElement('p','job-notice','本次无法确认画风，请检查记录节点。'));
    for(const side of ['moss','k2']){
      const style=record[side], all=record[side+'_all'];
      if(!style&&!all)continue;
      const title=side.toUpperCase();
      const row=taskElement('div','job-tools');
      if(style)row.append(taskCopy('复制 '+title+' 画风',style));
      if(all)row.append(taskCopy('复制 '+title+' 含固定加速',all));
      section.append(row,taskElement('pre','outtext',style||all));
    }
    box.append(section);
  }
}
function showTaskDetail(box,data){
  const text=[`任务 ID：${data.prompt_id}`];
  const tools=taskElement('div','job-tools');
  tools.append(taskElement('strong','',data.source==='history'?'执行记录':data.source==='queue'?'提交参数':data.source==='memory'?'任务记忆':'未找到任务'),
    taskCopy('复制 ID',data.prompt_id));
  box.replaceChildren(tools);
  showStyleRecords(box,data.style_records);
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
    stopTracking();
    batchJobs.track('cancelled',job?.target);
    $('#renderState').textContent='已移除';$('#result').textContent='该任务已从等待队列移除。';
  }else if(job) batchJobs.signal();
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
    const job=sessionJobs.get(id);if(job&&!finishedJob(job.status))job.status=row.status;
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
  if(!queueActive||!jobPerformance.visible())return;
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
  const reads=[()=>draw('queue','#liveJobs',true),()=>draw('history','#pastJobs',false),refreshMemory,batchJobs.refresh];
  if(jobPerformance.snapshot().mode==='priority'){
    for(const read of reads){
      if(ver!==queueVersion || document.hidden || window.BridgeSDK?.isAuthLost?.())return;
      await read();
    }
  }else await Promise.all(reads.map(read=>read()));
  if(ver===queueVersion) batchJobs.signal();
  if(ver===queueVersion && notice){
    notice.hidden=!failures.length;
    notice.textContent=[...new Set(failures)].join(' · ');
  }
  if(ver===queueVersion&&queueActive&&!document.hidden &&
     !(typeof window!=='undefined' && window.BridgeSDK && window.BridgeSDK.isAuthLost && window.BridgeSDK.isAuthLost()))
    queueTimer=setTimeout(refreshQueue,7000);
}
document.addEventListener?.('visibilitychange',jobPerformance.update);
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
