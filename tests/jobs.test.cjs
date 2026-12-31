// Offline classic-script tests. No DOM package, network, credentials or live services.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const test=require('node:test');
const source=readFileSync(join(__dirname,'../web/static/jobs.js'),'utf8');
const binding=readFileSync(join(__dirname,'../web/static/app.js'),'utf8').split('\n').find(line=>line.includes("$('#go').onclick"));
const id='same-prefix-123456-01', other='same-prefix-123456-02';
const flush=()=>new Promise(setImmediate);
function deferred(){let resolve;const promise=new Promise(done=>resolve=done);return {promise,resolve};}
function pending(){return {running:[],pending:[{prompt_id:id},{prompt_id:other}]};}
function details(pid){return {prompt_id:pid,source:'queue',status:'queued',summary:{
  positive:[{node_id:'1',class_type:'CLIPTextEncode',values:{text:'<b>literal</b>\n  '+pid}}],
  seeds:[{node_id:'3',class_type:'KSampler',values:{seed:'18446744073709551615'}},
         {node_id:'4',class_type:'RandomNoise',values:{noise_seed:'9007199254740993'}}]
}};}
class Element {
  constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.dataset={};this._text='';this.classList={toggle(){},remove(){},contains(){return false;}};}
  closest(){return null;}
  click(){return this.onclick();}
  set innerHTML(_){throw Error('task detail must not use innerHTML');}
  get textContent(){return this._text+this.children.map(e=>e.textContent).join('');}
  set textContent(text){this.children=[];this._text=String(text);}
  append(...items){this.children.push(...items);}
  after(el){this.nextElementSibling=el;}
  replaceChildren(...items){this._text='';this.children=items;}
  setAttribute(k,v){this.attrs[k]=v;}
  removeAttribute(k){delete this.attrs[k];delete this[k];}
  all(){return [this,...this.children.flatMap(e=>e.all())];}
  buttons(label){return this.all().filter(e=>e.tag==='button'&&e.textContent===label);}
  button(label){const result=this.buttons(label);assert.equal(result.length,1,label);return result[0];}
}
function harness(){
  const elements=new Map(),events={},timers=new Map();let seq=0;
  const $=key=>{if(!elements.has(key))elements.set(key,new Element('div'));return elements.get(key);};
  const calls=[],writes=[],copied=[],toasts=[],questions=[],statuses=[];
  const window={
    addEventListener(key,fn){(events[key] ??= []).push(fn);},
    CustomEvent:class {constructor(type,{detail}){this.type=type;this.detail=detail;}},
    dispatchEvent(event){
      if(event.type==='mimi:taskstatus')statuses.push(event.detail);
      for(const listener of events[event.type]||[])listener(event);
    }
  };
  const state={};
  const document={hidden:false,createElement:tag=>new Element(tag),addEventListener:window.addEventListener,
    defaultView:window,querySelectorAll:()=>[],getElementById:id=>$('#'+id)};
  const h={live:pending(),history:[{prompt_id:'past',status:'success',outputs:[]}],confirm:true,
    memory:{enabled:true,limit:100,count:0,unfinished:0,statuses:{},items:[],watcher:{comfy_up:true}},
    detail:async pid=>details(pid),remove:async pid=>({prompt_id:pid,state:'removed',cancelled:true})};
  const esc=value=>String(value==null?'':value).replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const safeMediaURL=url=>{const raw=String(url==null?'':url).trim();return raw.startsWith('/')&&!raw.startsWith('//')?raw:'';};
  const context=vm.createContext({$,state,document,AbortController,URL,esc,safeMediaURL,window,structuredClone,crypto:require('node:crypto').webcrypto,
    navigator:{clipboard:{writeText:async text=>copied.push(text)}},toast:s=>toasts.push(s),
    confirm:q=>{questions.push(q);return h.confirm;},
    setTimeout:(fn,ms)=>{timers.set(++seq,{fn,ms});return seq;},clearTimeout:key=>timers.delete(key),
    studio:async op=>{calls.push(op);if(op==='queue')return h.live;if(op==='history')return {items:h.history};throw Error('unexpected '+op);},
    api:async(path,opts)=>{calls.push(path);const url=new URL(path,'https://offline.invalid');
      if(h.apiImpl)return h.apiImpl(path,url,opts);
      if(url.pathname==='/api/queue/memory'){if(h.memory instanceof Error)throw h.memory;return h.memory;}
      if(url.pathname==='/api/queue/memory/detail')return h.memoryDetail(url.searchParams.get('id'),opts);
      if(url.searchParams.get('detail')==='1')return h.detail(url.searchParams.get('id'),opts);
      return {status:'cancelled'};},
    post:async(path,body)=>{writes.push([path,JSON.parse(JSON.stringify(body))]);
      if(h.postImpl)return h.postImpl(path,body);
      if(path==='/api/queue/memory/rerun')return h.rerun?h.rerun(body):{reran:[],skipped:0,failed:[],unfinished:0};
      return h.remove(body.prompt_id);},
    refreshStatus(){},switchPage(){},globalAction(){throw Error('unexpected global action');}
  });
  vm.runInContext(source,context);
  vm.runInContext(binding,context);
  return Object.assign(h,{$,calls,writes,copied,toasts,questions,timers,context,statuses,
    event:(name,data)=>window.dispatchEvent({type:name,...data}),
    policy:vm.runInContext('jobPerformance',context),
    show:()=>context.watchQueue(true),hide:()=>context.watchQueue(false),refresh:()=>context.refreshQueue(),
    visibility:hidden=>{document.hidden=hidden;window.dispatchEvent({type:'visibilitychange'});},
    row:(pid=id,past=false)=>$(past?'#pastJobs':'#liveJobs').children.find(r=>r.buttons(pid).length),
    removeButton:()=>h.row().button('移除等待任务')});
}

function receipt(request){
  const {operation_id,target,items}=request;
  return {operation_id,target,batch_id:'batch-'+operation_id,status:'accepted',
    items:items.map((_,i)=>({job_id:operation_id+'-'+i,status:'accepted',prompt_id:null}))};
}
function generation(){
  const h=harness(), {$,context}=h;
  $('#copies').value='20';$('#seedPlan').value='step';$('#instanceSel').value='local';
  h.params={seed:'9223372036854775807',fixed:'9007199254740993',stack:[{weight:0.25}]};
  h.saves=h.seeds=h.operations=0;
  context.state.detail={};context.state.wf='moss';
  context.window.MimiDraft={save:async()=>({draft_id:'main',revision:++h.saves})};
  context.window.agentBridgePanels={ready:()=>true,localAdmin:()=>true};
  context.updateSubmit=()=>{$('#go').disabled=context.state.sending;};
  context.activeSeedInputs=()=>[{dataset:{k:'seed'}},{dataset:{k:'fixed',fixed:'1'}}];
  context.collectParams=()=>h.params;
  context.randomSeed=()=>String(++h.seeds);
  context.crypto={randomUUID:()=>'op'+(++h.operations),getRandomValues:array=>array};
  h.postImpl=async(path,body)=>receipt(body);
  h.apiImpl=async()=>({batches:[]});
  h.jobs=context.window.MimiJobs;
  h.click=()=>$('#go').onclick();
  h.section=()=>$('#queueNotice').nextElementSibling;
  return h;
}

test('generate saves once before a single ordered 20-item accept, freezing inputs across double clicks',async()=>{
  const h=generation(),saved=deferred();
  h.context.window.MimiDraft.save=()=>{h.saves++;return saved.promise;};
  const first=h.click();await h.click();h.params.stack[0].weight=1;
  assert.equal(h.$('#go').disabled,true);assert.equal(h.saves,1);assert.deepEqual(h.writes,[]);
  saved.resolve({draft_id:'d1',revision:3});await first;
  assert.equal(h.$('#go').disabled,false);
  const items=Array.from({length:20},(_,i)=>({workflow:'moss',params:{
    seed:String(9223372036854775807n+BigInt(i)),fixed:'9007199254740993',stack:[{weight:0.25}]}}));
  assert.deepEqual(h.writes,[['/api/batches',{operation_id:'op1',target:'local',draft_id:'d1',revision:3,items}]]);
  assert.match(h.$('#recentJobs').textContent,/待派发 20/);
  await h.context.enqueue('moss',[{seed:'9'}]);
  assert.equal(h.writes[1][1].operation_id,'op2');assert.equal(h.writes[1][1].items.length,1);
});

test('invalid plan, count, switched target, failed save and unconfirmed revision never dispatch',async()=>{
  const h=generation();
  for(const count of ['0','-1','2.5','21','invalid']){h.$('#copies').value=count;await h.click();}
  await h.context.enqueue('moss',Array(21).fill({}));
  h.$('#copies').value='1';h.$('#seedPlan').value='other';await h.click();
  assert.equal(h.saves,0);
  h.$('#seedPlan').value='fixed';
  h.context.window.MimiDraft.save=async()=>{throw Error('草稿冲突');};
  await h.click();assert.match(h.section().textContent,/草稿冲突/);
  h.context.window.MimiDraft.save=async()=>({draft_id:'main',revision:0});
  await h.click();assert.match(h.toasts.at(-1),/未确认草稿/);
  h.context.window.MimiDraft.save=async()=>{
    h.$('#instanceSel').value='other';return {draft_id:'main',revision:3};
  };
  await h.click();assert.match(h.toasts.at(-1),/实例/);assert.deepEqual(h.writes,[]);
});

test('lost accept is checked by operation ID and close shares the in-flight handoff',async()=>{
  const h=generation(),gate=deferred();let batch;
  h.postImpl=async(path,body)=>{batch=receipt(body);await gate.promise;throw Error('lost response');};
  h.apiImpl=async path=>path==='/api/batches'?{batches:[batch]}:batch;
  const first=h.click(),close=h.jobs.beforeClose();assert.equal(h.jobs.beforeClose(),close);
  await flush();assert.deepEqual(h.calls,[]);gate.resolve();await first;
  assert.deepEqual(structuredClone(await close),{accepted:true,active:true});
  assert.deepEqual(h.calls,['/api/batches?operation_id=op1','/api/batches']);
  assert.equal(h.writes.length,1);assert.match(h.toasts.at(-1),/接管 20/);
});

test('unconfirmed handoff prevents closing and fresh submission, explicit retry preserves ID and random input',async()=>{
  const h=generation();h.$('#seedPlan').value='random';
  h.postImpl=async()=>{throw Error('timeout');};
  h.apiImpl=async()=>{throw Error('offline');};
  await h.click();await h.click();await assert.rejects(h.jobs.beforeClose(),/offline/);
  assert.match(h.section().textContent,/接管待核对.*op1/);
  await h.section().button('重试原批次').onclick();assert.equal(h.writes.length,1);
  h.apiImpl=async()=>{throw Object.assign(Error('missing'),{status:404,code:'batch_not_found'});};
  await h.section().button('核对接管').onclick();assert.equal(h.writes.length,1);
  h.$('#instanceSel').value='other';await h.section().button('重试原批次').onclick();
  assert.equal(h.writes.length,1);assert.match(h.toasts.at(-1),/切回实例 local/);
  h.$('#instanceSel').value='local';
  h.params.stack[0].weight=1;h.context.state.wf='new';
  h.postImpl=async(path,body)=>receipt(body);
  const retry=h.$('#recentJobs').button('重试原批次');await Promise.all([retry.onclick(),retry.onclick()]);
  assert.equal(h.writes.length,2);assert.deepEqual(h.writes[0],h.writes[1]);
  assert.equal(h.saves,1);assert.equal(h.seeds,20);assert.equal(h.operations,1);
  assert.doesNotMatch(h.section().textContent,/待核对/);
});

test('reload during acceptance checks the original opaque ID before allowing another submission',async()=>{
  const storage=new Map();
  const sessionStorage={setItem:(k,v)=>storage.set(k,v),getItem:k=>storage.get(k),removeItem:k=>storage.delete(k)};
  const a=generation();a.context.window.sessionStorage=sessionStorage;
  a.postImpl=async()=>{throw Error('network');};a.apiImpl=async()=>{throw Error('offline');};
  await a.click();assert.deepEqual([...storage.values()],['op1']);
  const b=generation();b.context.window.sessionStorage=sessionStorage;
  b.apiImpl=async path=>{
    if(path==='/api/batches')return {batches:[]};
    throw Object.assign(Error('missing'),{code:'batch_not_found'});
  };
  await b.jobs.restore();await b.click();
  assert.deepEqual(b.calls,['/api/batches','/api/batches?operation_id=op1']);
  assert.equal(b.section().buttons('重试原批次').length,0);assert.equal(b.writes.length,0);
  await assert.rejects(b.jobs.beforeClose(),/missing/);
  const batch=receipt(a.writes[0][1]);
  b.apiImpl=async path=>path==='/api/batches'?{batches:[batch]}:batch;
  await b.section().button('核对接管').onclick();assert.match(b.section().textContent,/待派发 20/);
  assert.equal(storage.size,0);assert.equal(b.writes.length,0);assert.equal(b.saves,0);
  assert.equal((await b.jobs.beforeClose()).active,true);
});

test('conflicts are explicit rejections and mismatched receipts cannot acknowledge a handoff',async()=>{
  const h=generation();
  h.postImpl=async()=>{throw Object.assign(Error('operation_conflict'),{status:409});};
  const sending=h.click();await assert.rejects(h.jobs.beforeClose(),/operation_conflict/);await sending;
  assert.deepEqual(h.calls,[]);assert.match(h.section().textContent,/operation_conflict/);
  await assert.rejects(h.jobs.beforeClose(),/operation_conflict/);
  h.section().button('放弃本次提交').onclick();
  assert.equal((await h.jobs.beforeClose()).active,false);
  let valid;
  h.postImpl=async(path,body)=>{valid=receipt(body);return {...valid,target:'other'};};
  h.apiImpl=async()=>({...valid,items:valid.items.slice(0,1)});
  await h.click();await assert.rejects(h.jobs.beforeClose(),/不匹配/);
  h.apiImpl=async()=>({batches:[valid]});await h.jobs.restore();
  assert.doesNotMatch(h.section().textContent,/接管待核对/);assert.equal(h.writes.length,2);
});

test('reopen projects 2 submitted, 1 unknown and 17 waiting, controls serialize without resubmitting',async()=>{
  const h=generation();let batch=receipt({target:'local',operation_id:'op1',items:Array(20).fill({})});
  batch.status='receipt_unknown';
  for(const i of [0,1])Object.assign(batch.items[i],{status:'submitted',prompt_id:'p'+i});
  batch.items[2].status='receipt_unknown';
  h.apiImpl=async path=>path.startsWith('/api/job?')?{status:'cancelled'}:{batches:[batch]};
  await h.jobs.restore();const section=h.section();
  assert.match(section.textContent,/已投递 2.*回执待核对 1.*待派发 17/);
  const details=section.all().find(el=>el.tag==='details');details.open=true;details.ontoggle();
  assert.match(section.textContent,/op1-19/);
  assert.deepEqual(structuredClone(await h.jobs.beforeClose()),{accepted:true,active:true});
  assert.deepEqual(h.writes,[]);assert.equal(h.saves,0);
  h.$('#instanceSel').value='other';section.button('p0').onclick();assert.match(h.toasts.at(-1),/切回实例/);
  h.$('#instanceSel').value='local';section.button('p0').onclick();await flush();
  assert.equal(h.$('#jobActions').buttons('用相同参数再生成').length,0);
  h.postImpl=async(path,body)=>{
    batch={...batch,paused:body.action==='pause',cancel_requested:body.action==='cancel'};return batch;
  };
  const pause=section.button('暂停派发');await Promise.all([pause.onclick(),pause.onclick()]);
  assert.match(section.textContent,/已暂停派发/);assert.ok(section.all().find(el=>el.tag==='details').open);
  await section.button('继续派发').onclick();assert.doesNotMatch(section.textContent,/已暂停派发/);
  h.confirm=false;await section.button('取消批次').onclick();h.confirm=true;
  await section.button('取消批次').onclick();assert.match(section.textContent,/已请求取消/);
  assert.doesNotMatch(section.textContent,/已取消/);
  assert.deepEqual(h.writes,['pause','resume','cancel'].map(action=>['/api/batches/control',{operation_id:'op1',action}]));
  for(const item of batch.items)item.status='cancelled';batch.status='cancelled';
  assert.deepEqual(structuredClone(await h.jobs.beforeClose()),{accepted:true,active:false});
  assert.match(section.textContent,/已结束 20\/20.*已取消 20/);
});

test('stale lists cannot replace new receipts, hidden pauses refresh, failed reads preserve rows and block close',async()=>{
  const h=generation(),old=deferred();
  assert.deepEqual(structuredClone(await h.jobs.beforeClose()),{accepted:true,active:false});
  h.apiImpl=()=>old.promise;const first=h.jobs.restore();await h.click();
  old.resolve({batches:[]});await first;assert.match(h.section().textContent,/待派发 20/);
  h.visibility(true);await h.context.refreshSessionJobs();assert.equal(h.calls.length,2);
  h.apiImpl=async()=>({});await assert.rejects(h.jobs.beforeClose(),/列表不完整/);
  assert.match(h.section().textContent,/批次读取失败.*待派发 20/);
  const batch=receipt(h.writes[0][1]);Object.assign(batch.items[0],{prompt_id:'now',status:'submitted'});
  h.apiImpl=async path=>path==='/api/batches'?{batches:[batch]}:{status:'queued'};
  h.visibility(false);await h.context.refreshSessionJobs();
  assert.equal(h.context.state.job,'now');assert.doesNotMatch(h.section().textContent,/批次读取失败/);
  assert.match(h.section().textContent,/待派发 19/);
});

test('the local drawer can recover tasks even while the initial editor load is blocked',async()=>{
  const h=generation();delete h.context.window.MimiDraft;
  const batch=receipt({operation_id:'op1',target:'local',items:[{}]});
  h.apiImpl=async path=>path==='/api/batches'?{batches:[batch]}:h.memory;
  await h.show();assert.match(h.section().textContent,/待派发 1/);
  h.context.window.agentBridgePanels.localAdmin=()=>false;
  await assert.rejects(h.jobs.restore(),/管理员/);
  await h.section().button('暂停派发').onclick();assert.equal(h.writes.length,0);
});

test('a lost prompt receipt stops live tracking and never submits a replacement',async()=>{
  const h=generation();h.$('#copies').value='1';
  let batch;
  h.postImpl=async(path,body)=>{
    batch=receipt(body);
    Object.assign(batch.items[0],{prompt_id:'check',status:'submitted'});
    return batch;
  };
  const result=deferred();
  h.apiImpl=path=>path==='/api/batches'?{batches:[batch]}:result.promise;
  await h.click();assert.equal(h.context.state.job,'check');
  batch=structuredClone(batch);batch.status=batch.items[0].status='receipt_unknown';
  await h.jobs.restore();result.resolve({status:'running'});await flush();
  assert.match(h.$('#renderState').textContent,/回执待核对/);assert.equal(h.timers.size,0);
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:true});
  assert.equal(h.writes.length,1);assert.equal(h.calls.filter(path=>path.startsWith('/api/job')).length,1);
});

test('non-local single caller keeps the original run route only after panel identity is ready',async()=>{
  const h=generation();h.context.window.agentBridgePanels.localAdmin=()=>false;
  h.postImpl=async()=>({prompt_id:'single'});h.apiImpl=async()=>({status:'queued'});
  await h.click();assert.equal(h.writes.length,0);
  h.context.window.agentBridgePanels.ready=()=>false;await h.context.enqueue('moss',[{}]);
  assert.equal(h.writes.length,0);h.context.window.agentBridgePanels.ready=()=>true;
  await h.context.enqueue('moss',[{seed:'3'}]);assert.equal(h.saves,0);
  assert.deepEqual(h.writes,[['/api/run',{workflow:'moss',params:{seed:'3'}}]]);
  assert.equal(h.context.state.job,'single');
});

function remoteGeneration(count=3){
  const h=generation();
  h.context.window.agentBridgePanels.localAdmin=()=>false;
  h.$('#instanceSel').value=''; // The instance picker is only populated on local panels.
  h.$('#copies').value=String(count);
  h.apiImpl=async path=>path==='/api/instances'?{active:'local'}:{status:'queued'};
  h.postImpl=async()=>({prompt_id:'p'+h.writes.length});
  return h;
}

test('remote generation freezes sixteen planned runs, waits for each receipt and tracks only the first',async()=>{
  const h=remoteGeneration(16), first=deferred();
  h.postImpl=async()=>h.writes.length===1?first.promise:{prompt_id:'p'+h.writes.length};
  const sending=h.click();await flush();
  assert.equal(h.writes.length,1);
  assert.match(h.$('#go').textContent,/1\/16/);
  await h.click();await h.context.enqueue('another',[{}]);
  h.params.stack[0].weight=1;h.context.state.wf='new';
  h.policy.activate('gal');h.visibility(true);
  first.resolve({prompt_id:'p1'});await sending;
  assert.equal(h.writes.length,16);
  assert.deepEqual(h.writes,Array.from({length:16},(_,i)=>['/api/run',{workflow:'moss',params:{
    seed:String(9223372036854775807n+BigInt(i)),fixed:'9007199254740993',stack:[{weight:0.25}]}}]));
  assert.equal(h.saves,0);assert.equal(h.operations,0);
  assert.equal(h.context.state.job,'p1');assert.equal(h.$('#recentJobs').children.length,16);
  assert.ok(h.calls.every(path=>path==='/api/instances'));
  h.visibility(false);await flush();
  assert.equal(h.calls.at(-1),'/api/job?id=p1');
  assert.match(h.toasts.at(-1),/已提交 16/);
  h.$('#copies').value='17';await h.click();await h.context.enqueue('moss',Array(17).fill({}));
  assert.match(h.toasts.at(-1),/1 至 16/);assert.equal(h.writes.length,16);
});

test('remote denial preserves accepted jobs and an explicit retry uses only the original remaining seeds',async()=>{
  const h=remoteGeneration();
  h.jobs.syncPanel();assert.equal(h.$('#copies').max,'16');
  h.$('#seedPlan').value='random';
  h.postImpl=async()=>{
    if(h.writes.length===2)throw Object.assign(Error('只读账号'),{status:403,code:'forbidden'});
    return {prompt_id:'p'+h.writes.length};
  };
  await h.click();await h.click();
  assert.match(h.section().textContent,/已提交 1\/3.*只读账号/);
  assert.equal(h.writes.length,2);assert.equal(h.context.state.job,'p1');
  assert.equal(h.statuses.at(-1).error,true);
  h.params.stack[0].weight=2;h.context.state.wf='another';
  const retry=h.section().button('继续未提交项');
  await Promise.all([retry.onclick(),retry.onclick()]);await retry.onclick();
  assert.equal(h.seeds,3);assert.deepEqual(h.writes.map(([,body])=>body.params.seed),['1','2','2','3']);
  assert.deepEqual(h.writes[1],h.writes[2]);assert.equal(h.section().hidden,true);
  assert.equal(h.statuses.at(-1).error,false);
  h.context.window.agentBridgePanels.localAdmin=()=>true;
  h.jobs.syncPanel();assert.equal(h.$('#copies').max,'20');
});

test('stop waits for the pending response and discard never cancels submitted jobs',async()=>{
  const h=remoteGeneration(), reply=deferred();
  h.$('#seedPlan').value='fixed';h.postImpl=()=>reply.promise;
  const sending=h.click();await flush();
  h.section().button('停止后续提交').onclick();
  assert.equal(h.$('#go').disabled,true);
  reply.resolve({prompt_id:id});await sending;
  assert.match(h.section().textContent,/已提交 1\/3.*已停止/);
  assert.match(h.$('#recentJobs').textContent,/same-pr/);
  assert.equal(h.writes[0][1].params.seed,h.params.seed);
  h.confirm=false;h.section().button('放弃剩余项').onclick();
  await h.click();assert.equal(h.writes.length,1);
  h.confirm=true;h.section().button('放弃剩余项').onclick();
  assert.equal(h.section().hidden,true);assert.equal(h.writes.length,1);
  assert.match(h.$('#recentJobs').textContent,/same-pr/);
});

test('identity, target and document changes stop the next write, even across a delayed instance read',async()=>{
  for(const change of [h=>h.event('pagehide'),h=>h.event('bridge:unauthorized'),
    h=>{h.context.window.agentBridgePanels.localAdmin=()=>true;},
    h=>{h.context.window.agentBridgePanels.ready=()=>false;},h=>{h.$('#instanceSel').value='other';},
    h=>{h.active='other';}]){
    const h=remoteGeneration(2), gate=deferred();
    h.active='local';
    h.apiImpl=async path=>{
      if(path!=='/api/instances')return {status:'queued'};
      if(h.writes.length)await gate.promise;
      return {active:h.active};
    };
    const sending=h.click();await flush();change(h);gate.resolve();await sending;
    h.event('pageshow');await flush();
    assert.deepEqual(h.writes.map(([path])=>path),['/api/run']);
    assert.match(h.section().textContent,/已提交 1\/2/);
    assert.equal(h.saves,0);
  }
});

test('uncertain run responses freeze generation and replay until manual task-center review',async()=>{
  for(const bad of [null,{}, {prompt_id:'p1'}, {prompt_id:'  '}, {prompt_id:'p2',workflow:'other'},
    Object.assign(Error('disconnect'),{code:'comfy_down',status:503}),
    Object.assign(Error('unknown'),{code:'receipt_unknown',status:400}),Error('timeout')]){
    const h=remoteGeneration();
    h.postImpl=async()=>{
      if(h.writes.length===1)return {prompt_id:'p1'};
      if(bad instanceof Error)throw bad;
      return bad;
    };
    await h.click();await h.click();await h.context.enqueue('moss',[{}]);
    assert.match(h.section().textContent,/已提交 1\/3.*第 2 项回执待核对/);
    assert.equal(h.section().buttons('继续未提交项').length,0);
    await assert.rejects(h.jobs.beforeClose(),/核对/);
    assert.equal(h.writes.length,2);assert.equal(h.context.state.job,'p1');
    assert.equal(h.statuses.at(-1).error,true);
  }
});

test('page reload remembers only submission counts and a close cannot advance the plan',async()=>{
  const data=new Map(), gate=deferred();
  const storage={getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)};
  const a=remoteGeneration(2);a.context.window.sessionStorage=storage;
  a.postImpl=()=>gate.promise;
  const sending=a.click();await flush();
  assert.deepEqual([...data.values()],['0/2']);
  const close=a.jobs.beforeClose();assert.equal(a.jobs.beforeClose(),close);
  gate.resolve({});await sending;await assert.rejects(close,/核对/);
  const b=remoteGeneration(1);b.context.window.sessionStorage=storage;
  b.jobs.syncPanel();await b.click();
  assert.match(b.section().textContent,/回执待核对.*0\/2/);
  b.confirm=false;b.section().button('已在任务中心核对').onclick();await b.click();
  assert.equal(b.writes.length,0);assert.equal(b.calls.length,0);
  b.confirm=true;b.section().button('已在任务中心核对').onclick();
  assert.equal(data.size,0);assert.equal(b.writes.length,0);
  await b.click();assert.equal(b.writes.length,1);assert.equal(data.size,0);
  assert.equal(a.writes.length,1);
});

test('pending/running/history load only on expansion, preserve open rows, copy precise node values',async()=>{
  const h=harness();h.live.running=[{prompt_id:'active'}];await h.show();
  assert.deepEqual(h.calls,['queue','history','/api/queue/memory']);
  for(const [pid,past] of [[id,false],['active',false],['past',true]]){
    const row=h.row(pid,past);assert.ok(row);
    assert.equal(row.buttons('移除等待任务').length,Number(pid===id));
    const toggle=row.button('查看详情');await toggle.onclick();
    assert.equal(toggle.attrs['aria-expanded'],'true');
    assert.equal(h.calls.at(-1),`/api/job?id=${pid}&detail=1`);
    assert.match(row.textContent,/<b>literal<\/b>/);assert.match(row.textContent,/未提供或无法解析/);
    assert.match(row.textContent,/#4 RandomNoise/);
    await row.button('复制 ID').onclick();assert.equal(h.copied.at(-1),pid);
    await row.button('复制全部').onclick();assert.match(h.copied.at(-1),/18446744073709551615/);
    await row.buttons('复制').at(-1).onclick();assert.equal(h.copied.at(-1),'9007199254740993');
  }
  const open=h.row();h.live.pending.reverse();await h.refresh();
  assert.equal(h.row(),open);assert.equal(h.calls.filter(c=>c.includes('detail=1')).length,3);
  await open.button('收起详情').onclick();assert.doesNotMatch(open.textContent,/literal/);
  assert.equal(h.row(other).buttons('查看详情').length,1);
});

test('history copies each recorder side independently and keeps the full ordered stack',async()=>{
  const h=harness(), moss='<lora:ink:-0.75:0> <lora:ink:0.333:0.3335>', k2='<lora:wash:0.1>';
  const moss_all='<lora:boost:1> '+moss;
  h.detail=async pid=>({...details(pid),source:'history',style_records:[{node:'10',moss,k2,moss_all}]});
  await h.show();
  const row=h.row('past',true);
  await row.button('查看详情').onclick();
  for(const name of ['复制 MOSS 画风','复制 MOSS 含固定加速','复制 K2 画风'])await row.button(name).onclick();
  assert.deepEqual(h.copied,[moss,moss_all,k2]);
  assert.equal(row.buttons('复制 K2 含固定加速').length,0);
});

test('late detail cannot replace reopened, changed, or detached rows',async()=>{
  const h=harness(),old=deferred();let signal;
  await h.show();const row=h.row();
  h.detail=(_,opts)=>{signal=opts.signal;return old.promise;};
  const first=row.button('查看详情').onclick();await row.button('收起详情').onclick();assert.ok(signal.aborted);
  h.detail=async()=>details(id);await row.button('查看详情').onclick();
  old.resolve(details(other));await first;assert.ok(!row.textContent.includes(other));
  await row.button('收起详情').onclick();const late=deferred();
  h.detail=(_,opts)=>{signal=opts.signal;return late.promise;};const second=row.button('查看详情').onclick();
  h.live={running:[{prompt_id:id}],pending:[]};await h.refresh();assert.ok(signal.aborted);
  late.resolve(details(id));await second;assert.notEqual(h.row(),row);
  assert.equal(h.row().buttons('移除等待任务').length,0);assert.doesNotMatch(h.row().textContent,/literal/);
  h.hide();assert.equal(h.$('#liveJobs').children.length,0);
});

test('wrong ID, permission error and detail retry stay local to the row',async()=>{
  const h=harness();await h.show();h.detail=async()=>details(other);
  await h.row().button('查看详情').onclick();assert.match(h.row().textContent,/不匹配/);
  h.detail=async()=>{throw Error('只允许管理员');};await h.row().button('重试').onclick();
  assert.match(h.row().textContent,/只允许管理员/);assert.doesNotMatch(h.row(other).textContent,/失败/);
  h.detail=async()=>details(id);await h.row().button('重试').onclick();assert.match(h.row().textContent,/literal/);
  assert.deepEqual(h.writes,[]);
});

test('cancellation uses full ID with confirmation and a single POST despite double click',async()=>{
  const h=harness();await h.show();h.confirm=false;
  await h.removeButton().onclick();assert.equal(h.writes.length,0);assert.ok(h.questions[0].includes(id));
  h.confirm=true;const gate=deferred();h.remove=()=>gate.promise;
  const button=h.removeButton(), first=button.onclick();await button.onclick();await flush();
  assert.equal(button.disabled,true);assert.equal(h.questions.length,2);
  assert.deepEqual(h.writes,[['/api/queue/cancel_pending',{prompt_id:id}]]);
  h.live={running:[],pending:[{prompt_id:other}]};gate.resolve({prompt_id:id,state:'removed',cancelled:true});
  await first;assert.match(h.toasts.at(-1),/已从等待队列移除/);assert.equal(h.row(),undefined);assert.ok(h.row(other));
});

test('preflight changes, duplicate ID, and stale view never trigger a write',async()=>{
  for(const [live,source,pattern] of [
    [{running:[{prompt_id:id}],pending:[]},'queue',/已开始/],
    [{running:[],pending:[]},'history',/已结束/],
    [{running:[],pending:[{prompt_id:id},{prompt_id:id}]},'queue',/不确定/]]){
    const h=harness();await h.show();const btn=h.removeButton();h.live=live;
    h.detail=async()=>({...details(id),source});await btn.onclick();assert.match(h.toasts[0],pattern);
    h.hide();await btn.onclick();assert.deepEqual(h.questions,[]);assert.deepEqual(h.writes,[]);
  }
});

test('post-confirmation races, missing acknowledgement and transport errors are never replayed',async()=>{
  for(const [result,pattern] of [[{state:'running'},/已开始/],[{state:'finished'},/已结束/],
    [{state:'pending'},/仍在等待/],[{state:'uncertain'},/不确定/],[{state:'not_found'},/未找到/],
    [{state:'removed',prompt_id:other,cancelled:true},/不确定/],[{state:'removed'},/不确定/],[null,/不确定/]]){
    const h=harness();await h.show();h.remove=async()=>{
      if(!result)throw Error('network timeout');return {prompt_id:id,cancelled:false,...result};};
    await h.removeButton().onclick();assert.equal(h.writes.length,1);assert.match(h.toasts.at(-1),pattern);
    assert.equal(h.removeButton().disabled,false);
  }
});

test('inactive and hidden pages pause polling, visible resumes once, old list responses ignored',async()=>{
  const h=harness();await h.refresh();assert.equal(h.calls.length,0);
  await h.show();assert.equal(h.timers.size,1);
  const old=deferred();h.live=old.promise;const pendingRefresh=h.refresh();
  h.visibility(true);await h.refresh();assert.equal(h.timers.size,0);
  const count=h.calls.length;h.context.followJob(id);assert.equal(h.calls.length,count);
  h.live={running:[],pending:[{prompt_id:other}]};h.visibility(false);await flush();
  assert.deepEqual(h.calls.slice(count),['queue','history','/api/queue/memory','/api/job?id='+id]);
  old.resolve(pending());await pendingRefresh;assert.equal(h.row(id),undefined);assert.ok(h.row(other));
  assert.equal(h.timers.size,1);h.hide();assert.equal(h.timers.size,0);
  h.visibility(true);h.visibility(false);await flush();assert.equal(h.timers.size,0);
});

test('renderOutputs handles text/image/video/audio and skips unsupported kinds',()=>{
  const h=harness();
  const text=h.context.renderOutputs([{kind:'text',content:'<b>x</b>'}]);
  assert.match(text,/<pre class="outtext">&lt;b&gt;x&lt;\/b&gt;<\/pre>/);
  const img=h.context.renderOutputs([{kind:'image',url:'/api/image?path=a.png',filename:'a.png'}]);
  assert.match(img,/<img /);assert.match(img,/class="resimg"/);
  assert.match(h.context.renderOutputs([{kind:'video',url:'/api/job/file?x=1'}]),/<video /);
  const audio=h.context.renderOutputs([{kind:'audio',url:'/api/job/file?x=1'}]);
  assert.match(audio,/<audio /);assert.doesNotMatch(audio,/<img /);
  assert.doesNotMatch(h.context.renderOutputs([{kind:'3d',url:'/api/x'}]),/<img |<audio /);
  const hint='<div class="hint">完成但没有可显示的输出（支持 SaveImage / PreviewImage / SaveImageKJ / SaveVideo 等；若仍为空请检查工作流输出节点）</div>';
  assert.equal(h.context.renderOutputs([{kind:'3d',url:'/api/x'},{kind:'file',url:'/api/x'}]),hint);
  assert.equal(h.context.renderOutputs([{kind:'image',url:''}]),hint);
  assert.equal(h.context.renderOutputs([]),hint);
});

test('task status follows the selected prompt only, with bounded progress, unknown values and terminal states',async()=>{
  const h=harness(),old=deferred();
  let status='running',progress={prompt_id:id,value:9,max:20,preview:{rev:1}};
  h.apiImpl=async(path,url)=>{
    if(url.pathname==='/api/job')return {status};
    return url.searchParams.get('id')===other?old.promise:progress;
  };
  const tick=async()=>{
    assert.equal(h.timers.size,1);
    const [[key,timer]] = h.timers;
    h.timers.delete(key);await timer.fn();
  };
  h.context.followJob(other);await flush();
  assert.deepEqual(structuredClone(h.statuses),[{active:true,error:false}]);
  h.context.followJob(id);await flush();
  const sample={active:true,error:false,progress:0.45};
  assert.deepEqual({...h.statuses.at(-1)},sample);
  assert.ok(Object.isFrozen(h.statuses.at(-1)));
  const count=h.statuses.length;
  old.resolve({value:8,max:10});await flush();await tick();
  assert.equal(h.statuses.length,count);
  assert.equal(h.calls.filter(path=>!path.includes('release=1')).length,6);
  assert.equal(h.calls.filter(path=>path.includes('release=1')).length,1);
  progress={value:5,max:4};await tick();assert.equal(h.statuses.at(-1).progress,1);
  progress={value:0,max:4};await tick();assert.equal(h.statuses.at(-1).progress,0);
  progress={prompt_id:other,state:'error',value:2,max:4};await tick();
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
  progress={prompt_id:id,state:'error',value:2,max:4};await tick();
  assert.deepEqual({...h.statuses.at(-1)},{active:false,error:true});
  progress={state:'unknown',value:3,max:4};await tick();assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
  progress={value:4,max:0};await tick();assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
  status='error';await tick();assert.deepEqual({...h.statuses.at(-1)},{active:false,error:true});
  status='queued';h.context.followJob(other);await flush();assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
  status='cancelled';await tick();assert.deepEqual({...h.statuses.at(-1)},{active:false,error:false});
  assert.equal(h.timers.size,0);
});

test('task status replays batch progress, prioritizes live errors and clears when work finishes',async()=>{
  const h=generation();
  const batch=receipt({target:'local',operation_id:'a',items:[{},{}]});
  const past=receipt({target:'local',operation_id:'past',items:[{}]});
  past.items[0].status=past.status='failed';
  Object.assign(batch.items[0],{status:'completed',prompt_id:'p1'});
  h.apiImpl=async()=>({batches:structuredClone([past,batch])});
  await h.jobs.restore();await h.jobs.restore();
  const half={active:true,error:false,progress:0.5};
  assert.deepEqual(structuredClone(h.statuses),[half,half]);
  await h.context.refreshSessionJobs();assert.equal(h.statuses.length,2);
  batch.blocked='target_changed';await h.context.refreshSessionJobs();
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:true});
  delete batch.blocked;await h.context.refreshSessionJobs();assert.deepEqual({...h.statuses.at(-1)},half);
  Object.assign(batch.items[1],{status:'completed',prompt_id:'p2'});batch.status='completed';
  await h.context.refreshSessionJobs();assert.deepEqual({...h.statuses.at(-1)},{active:false,error:false});
  assert.equal(h.calls.length,6);assert.equal(h.timers.size,0);assert.equal(h.writes.length,0);
});

test('a superseded restore never replays the previous state while a newer read is pending',async()=>{
  const h=generation(),old=deferred(),latest=deferred();
  await h.jobs.restore();
  const replies=[old,latest];h.apiImpl=()=>replies.shift().promise;
  const first=h.jobs.restore(),second=h.jobs.restore();
  old.resolve({batches:[]});await first;
  assert.deepEqual(structuredClone(h.statuses),[{active:false,error:false}]);
  latest.resolve({batches:[receipt({target:'local',operation_id:'next',items:[{}]})]});await second;
  assert.deepEqual(structuredClone(h.statuses),[{active:false,error:false},{active:true,error:false}]);
});

test('a finished prompt reports the remaining batch until the ledger catches up',async()=>{
  const h=generation();
  const batch=receipt({target:'local',operation_id:'a',items:[{},{}]});
  Object.assign(batch.items[0],{status:'running',prompt_id:id});
  h.apiImpl=async path=>path==='/api/batches'?{batches:structuredClone([batch])}:{status:'done'};
  Object.defineProperty(h.$('#result'),'innerHTML',{writable:true});
  h.$('#result').querySelectorAll=()=>[];
  await h.jobs.restore();h.context.followJob(id,'local');await flush();
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false,progress:0.5});
  const count=h.statuses.length;
  batch.items[0].status='completed';await h.context.refreshSessionJobs();
  assert.equal(h.statuses.length,count);
  batch.items[1].status=batch.status='failed';await h.context.refreshSessionJobs();
  assert.deepEqual({...h.statuses.at(-1)},{active:false,error:true});
  h.apiImpl=async()=>({status:'queued'});h.context.followJob(other);await flush();
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
});

test('a fresh handoff clears the selected failure even when the previous receipt is still listed',async()=>{
  const h=generation();
  const past=receipt({target:'local',operation_id:'past',items:[{}]});
  past.items[0].prompt_id=id;
  past.items[0].status=past.status='failed';
  h.apiImpl=async path=>path==='/api/batches'?{batches:[past]}:{status:'error'};
  await h.jobs.restore();h.context.followJob(id,'local');await flush();
  assert.deepEqual({...h.statuses.at(-1)},{active:false,error:true});
  await h.click();assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
});

test('the task event clears a rejected handoff on dismissal and a removed task on cancellation',async()=>{
  const h=generation();
  h.postImpl=async()=>{throw Object.assign(Error('private failure'),{status:409});};
  await h.click();assert.deepEqual({...h.statuses.at(-1)},{active:false,error:true});
  h.section().button('放弃本次提交').onclick();assert.deepEqual({...h.statuses.at(-1)},{active:false,error:false});
  h.apiImpl=async()=>({status:'queued'});h.context.followJob(id);await flush();
  h.context.markRemoved(id);assert.deepEqual({...h.statuses.at(-1)},{active:false,error:false});
});

test('a background single submission keeps the task active until its existing session refresh finishes',async()=>{
  const h=generation();h.context.window.agentBridgePanels.localAdmin=()=>false;
  h.postImpl=async()=>({prompt_id:h.writes.length===1?id:other});
  h.apiImpl=async()=>({status:'queued'});
  await h.context.enqueue('moss',[{}]);await h.context.enqueue('moss',[{}]);
  h.context.markRemoved(other);
  assert.deepEqual({...h.statuses.at(-1)},{active:true,error:false});
  h.apiImpl=async()=>({status:'done'});await h.context.refreshSessionJobs();
  assert.deepEqual({...h.statuses.at(-1)},{active:false,error:false});
  assert.deepEqual(h.calls,[id,other,id].map(pid=>'/api/job?id='+pid));
  assert.equal(h.timers.size,0);
});

test('running job shows live preview image and updates on new revision',async()=>{
  const h=harness();
  let step=0;
  h.apiImpl=async(path,url)=>{
    if(url.pathname==='/api/job')return {status:'running'};
    if(url.pathname==='/api/progress'){
      step+=1;
      return step>=3?{value:step,max:10,preview:null}:{value:step,max:10,preview:{rev:step,node:'n1'}};
    }
    return {status:'cancelled'};
  };
  h.context.followJob(id);
  await flush();await flush();
  const box=h.$('#result');
  const wrap=box.children[0];
  assert.equal(wrap.className,'tracking');
  const label=wrap.children.find(e=>e.tag==='strong');
  const bar=wrap.children.find(e=>e.tag==='progress');
  const img=wrap.children.find(e=>e.tag==='img');
  assert.match(label.textContent,/采样 1 \/ 10/);
  assert.equal(bar.hidden,false);assert.equal(bar.attrs.max,'10');assert.equal(bar.attrs.value,'1');
  assert.equal(img.hidden,false);
  assert.equal(img.src,'/api/progress/preview?id='+encodeURIComponent(id)+'&rev=1');
  const runTick=async()=>{
    const keys=[...h.timers.keys()];
    assert.ok(keys.length);
    const key=Math.max(...keys);
    const timer=h.timers.get(key);h.timers.delete(key);
    timer.fn();
    await flush();await flush();
  };
  await runTick();
  assert.equal(box.children[0],wrap);
  assert.match(label.textContent,/采样 2 \/ 10/);
  assert.equal(img.src,'/api/progress/preview?id='+encodeURIComponent(id)+'&rev=2');
  img.onerror();
  assert.equal(img.hidden,true);
  await runTick();
  assert.match(label.textContent,/采样 3 \/ 10/);
  assert.equal(img.hidden,true);
});

function tracking(){
  const h=harness();
  h.sample={value:2,max:8,preview:{rev:1}};
  h.apiImpl=async(path,url,opts)=>{
    if(url.pathname==='/api/job')return {status:h.status||'running'};
    if(url.searchParams.has('release'))assert.equal(opts.keepalive,true);
    return h.sample;
  };
  h.tick=async()=>{
    const key=h.context.state.timer;
    const timer=h.timers.get(key);
    h.timers.delete(key);
    await timer.fn();
  };
  h.requests=()=>h.calls.filter(path=>path.startsWith('/api/progress?'))
    .map(path=>new URL(path,'https://offline.invalid').searchParams);
  h.result=h.$('#result');
  h.img=()=>h.result.all().find(node=>node.tag==='img');
  return h;
}

test('priority keeps sampling, permits a single task preview and releases its image on close',async()=>{
  const h=tracking();
  h.policy.select('priority');
  h.context.followJob(id);await flush();
  assert.match(h.result.textContent,/采样 2 \/ 8/);
  assert.equal(h.statuses.at(-1).progress,0.25);
  assert.equal(h.img().src,undefined);
  assert.equal(h.requests()[0].get('preview'),'0');
  h.result.button('查看中间预览').onclick();await h.tick();
  assert.match(h.img().src,/rev=1/);
  h.result.button('关闭中间预览').onclick();
  assert.equal(h.img().src,undefined);
  assert.equal(h.requests().at(-1).get('release'),'1');
  h.result.button('查看中间预览').onclick();await h.tick();
  h.context.followJob(other);await flush();
  const paths=h.requests();
  assert.equal(paths.at(-2).get('id'),id);
  assert.equal(paths.at(-2).get('release'),'1');
  assert.equal(paths.at(-1).get('preview'),'0');
  assert.deepEqual(paths.map(q=>Number(q.get('seq'))),[1,2,3,4,5,6]);
  assert.equal(new Set(paths.map(q=>q.get('viewer'))).size,1);
  assert.match(paths[0].get('viewer'),/^[a-f0-9]{32}$/);
  h.status='cancelled';await h.tick();assert.equal(h.timers.size,0);
  const output=h.context.renderOutputs([{kind:'image',url:'/a'},{kind:'video',url:'/b'}]);
  assert.match(output,/loading="lazy"/);assert.match(output,/preload="none"/);
});

test('late frames cannot reattach on route, visibility, page or instance changes',async()=>{
  const h=tracking(),late=deferred();
  h.$('#instanceSel').value='local';
  h.context.followJob(id,'local');await flush();
  const image=h.img();assert.ok(image.src);
  const sample=h.sample;h.sample=late.promise;
  const pending=h.tick();await flush();h.policy.activate('gal');
  assert.equal(h.requests().at(-1).get('release'),'1');
  assert.equal(image.src,undefined);
  h.policy.activate('gen');late.resolve(sample);await pending;
  assert.equal(image.src,undefined);
  h.sample=sample;await h.tick();assert.ok(image.src);
  h.visibility(true);h.event('pagehide');
  assert.equal(h.timers.size,0);assert.equal(image.src,undefined);
  const count=h.calls.length;
  h.visibility(false);assert.equal(h.calls.length,count);
  h.event('pageshow');await flush();assert.ok(image.src);assert.equal(h.timers.size,1);
  h.$('#instanceSel').value='other';await h.tick();
  assert.equal(image.src,undefined);assert.equal(h.timers.size,0);
  assert.equal(h.requests().at(-1).get('release'),'1');
});

test('the last visible frame is dropped on a terminal status or a shared mode change',async()=>{
  const h=tracking();h.context.followJob(id);await flush();
  const image=h.img();
  h.event('storage',{key:h.policy.key,newValue:'priority'});
  assert.equal(image.src,undefined);
  const snapshot=h.context.window.MimiPerformance.snapshot();
  assert.ok(Object.isFrozen(snapshot));assert.equal(snapshot.backgroundConcurrency,1);
  assert.equal(snapshot.deferModelLoads,true);
  h.event('storage',{key:h.policy.key,newValue:'standard'});
  await h.tick();assert.ok(image.src);
  h.status='error';await h.tick();
  assert.equal(image.src,undefined);assert.equal(h.requests().at(-1).get('release'),'1');
  h.visibility(true);h.visibility(false);assert.equal(h.timers.size,0);
});

test('priority serializes task center reads and abandons pending steps when hidden',async()=>{
  const h=harness(),gate=deferred();h.live=gate.promise;
  h.policy.select('priority');const first=h.show();await flush();
  assert.deepEqual(h.calls,['queue']);h.visibility(true);
  assert.equal(h.policy.snapshot().backgroundConcurrency,0);
  gate.resolve(pending());await first;assert.deepEqual(h.calls,['queue']);
  h.visibility(false);await flush();
  assert.deepEqual(h.calls,['queue','queue','history','/api/queue/memory']);
});

test('a closed or unauthorized progress request cannot retain a preview or restart polling',async()=>{
  const h=tracking();h.context.followJob(id);await flush();
  const image=h.img();
  h.apiImpl=async(path,url)=>{
    if(url.pathname==='/api/job')return {status:'running'};
    if(url.searchParams.has('release'))throw Error('offline');
    throw Object.assign(Error('login'),{status:401});
  };
  await h.tick();await flush();
  assert.equal(image.src,undefined);assert.match(h.result.textContent,/登录已过期/);
  h.visibility(true);h.visibility(false);assert.equal(h.timers.size,0);
});

test('same-origin cached panels receive their own visibility and hidden videos pause',()=>{
  const h=harness(),events=[];
  const video={paused:false,getClientRects:()=>[{}],pause(){this.paused=true;}};
  const frame={hidden:false,contentDocument:{querySelectorAll:()=>[video],
    defaultView:{CustomEvent:h.context.window.CustomEvent,dispatchEvent:event=>events.push(event)}}};
  h.policy.activate('previz');h.policy.notifyPanel(frame);
  assert.equal(video.paused,false);assert.equal(events.at(-1).detail.visible,true);
  frame.hidden=true;h.policy.notifyPanel(frame);
  assert.equal(video.paused,true);assert.equal(events.at(-1).type,'mimi:performance');
  assert.equal(events.at(-1).detail.deferModelLoads,true);
  frame.hidden=false;h.$('#panelHost').hidden=true;h.policy.notifyPanel(frame);
  assert.equal(events.at(-1).detail.visible,false);
  h.$('#panelHost').hidden=false;h.policy.notifyPanel(frame);
  assert.equal(events.at(-1).detail.visible,true);
});

test('the workspace mounts progress, gallery and settings before the route dispatcher',()=>{
  const html=readFileSync(join(__dirname,'../web/static/index.html'),'utf8');
  const required=['status','jobs','gallery','media-shelf','settings','composer','shell','workspaces','panel'];
  const mounted=[...html.matchAll(/<script src="[/]static[/]([^"/]+)[.]js" defer>/g)].map(m=>m[1]);
  assert.deepEqual(mounted.filter(name=>required.includes(name)),required);
  for(const id of ['resultCard','monitorCard','composerTools','cpuPreference','studioExit','panelHost']){
    assert.equal(html.split('id="'+id+'"').length,2,id);
  }
});

test('gallery receives real task and resource events, including recovery behind a cached panel',async()=>{
  const h=tracking(), {window}=h.context;
  window.ShelfGrid=()=>({});
  window.MutationObserver=class {observe(){}};
  h.context.CustomEvent=window.CustomEvent;
  vm.runInContext(readFileSync(join(__dirname,'../web/static/media-shelf.js'),'utf8'),h.context);
  const shelf=window.MediaShelf;
  let reloads=0, changes=0;
  h.context.loadGallery=()=>reloads++;
  window.addEventListener('shelf:outputchange',()=>changes++);
  h.policy.select('priority');
  assert.equal(shelf.indexLimit(),4);
  h.context.followJob(id);await flush();
  assert.equal(shelf.indexLimit(),0);
  assert.equal(shelf.indexLimit(true),1);
  h.policy.activate('gal');
  h.$('#tab-gal').classList.contains=name=>name==='active';
  h.policy.activate('intake');
  Object.defineProperty(h.result,'innerHTML',{writable:true});
  h.result.querySelectorAll=()=>[];
  h.status='done';await h.tick();
  assert.equal(changes,1);assert.equal(reloads,0);
  assert.equal(shelf.indexLimit(),4);
  h.event('pagehide');assert.equal(shelf.indexLimit(),0);
  h.event('pageshow');assert.equal(shelf.indexLimit(),4);
  h.policy.select('standard');assert.equal(shelf.indexLimit(),200);
  h.policy.activate('gal');h.context.followJob(other);await flush();
  assert.equal(reloads,1);
});

test('hiding the preview tile or selecting the same task preserves its manual override',async()=>{
  const h=tracking();
  h.$('#instanceSel').value='local';
  h.context.followJob(id,'local');await flush();
  h.result.button('关闭中间预览').onclick();
  h.context.followJob(id);await flush();
  assert.equal(h.requests().length,2);
  assert.equal(h.policy.snapshot().preview,false);
  h.result.button('查看中间预览').onclick();await h.tick();
  h.$('#resultCard').closest=()=>({});h.policy.update();
  assert.equal(h.img().src,undefined);
  assert.equal(h.requests().at(-1).get('release'),'1');
  await h.tick();assert.equal(h.requests().at(-1).get('preview'),'0');
  h.$('#resultCard').closest=()=>null;h.policy.update();
  await h.tick();assert.ok(h.img().src);
  assert.equal(h.timers.size,1);
});

test('only confirmed service exit stops polling permanently across route and page restores',async()=>{
  const h=tracking();
  h.context.location={hostname:'localhost'};
  h.$('#settingsGroups').parentElement={querySelectorAll:()=>[]};
  const settings=readFileSync(join(__dirname,'../web/static/settings.js'),'utf8');
  vm.runInContext(settings.slice(settings.indexOf('(function groupSettings()')),h.context);
  h.context.followJob(id);await flush();
  const exit=h.$('#studioExit');
  h.confirm=false;await exit.click();
  assert.ok(h.img().src);assert.equal(h.calls.length,2);
  h.confirm=true;
  const api=h.apiImpl;
  let stopping=false;
  h.apiImpl=async(path,url,opts)=>{
    if(path!=='/api/service/exit')return api(path,url,opts);
    if(!stopping)throw Error('请在主窗口确认退出');
    return {stopping:true};
  };
  await exit.click();assert.equal(exit.disabled,false);assert.ok(h.img().src);
  stopping=true;await exit.click();assert.equal(h.img().src,undefined);
  assert.equal(h.requests().at(-1).get('release'),'1');
  const count=h.calls.length;
  h.policy.activate('set');h.event('pagehide');h.event('pageshow');h.policy.activate('gen');
  await h.show();await flush();
  assert.equal(h.calls.length,count);assert.equal(h.timers.size,0);
  assert.equal(h.policy.snapshot().backgroundConcurrency,0);
});

test('monitor avoids image scans in priority and ignores in-flight results outside creation',async()=>{
  const h=harness(),gate=deferred();
  vm.runInContext(readFileSync(join(__dirname,'../web/static/status.js'),'utf8'),h.context);
  h.$('#monitorCard').style={};
  h.apiImpl=async()=>gate.promise;
  h.policy.select('priority');const waiting=h.context.refreshMonitor();
  assert.deepEqual(h.calls,['/api/monitor?preview=0']);
  h.policy.activate('set');
  gate.resolve({current:{state:'running'},latest:[{url:'/image'}]});await waiting;
  await h.context.refreshMonitor();
  assert.equal(h.calls.length,1);assert.equal(h.timers.size,0);
  assert.equal(h.$('#monitorCard').style.display,'none');
  h.apiImpl=async()=>({current:null});
  vm.runInContext('pollMon.queued=true',h.context);
  h.policy.select('standard');
  h.$('#monitorCard').closest=()=>({});
  h.policy.activate('gen');await flush();
  assert.equal(h.calls[1],'/api/monitor?preview=0');
  h.$('#monitorCard').closest=()=>null;
  await h.context.refreshMonitor();
  assert.equal(h.calls[2],'/api/monitor');
});

test('task memory lists unfinished tasks, opens saved params and reruns once',async()=>{
  const lost='lost-1',done='done-1';
  const h=harness();
  h.memory={enabled:true,limit:100,count:2,unfinished:1,statuses:{lost:1,done:1},watcher:{comfy_up:false},items:[
    {prompt_id:lost,status:'lost',source:'comfyui',created_at:1700000000,run_count:1,preview:'a prompt',can_rerun:true,output_count:0},
    {prompt_id:done,status:'done',source:'framework',created_at:1700000000,run_count:1,preview:'b prompt',can_rerun:false,output_count:1}
  ]};
  h.memoryDetail=async pid=>({...details(pid),source:'memory'});
  await h.show();
  assert.match(h.$('#memoryMeta').textContent,/已记录 2 \/ 100/);
  assert.match(h.$('#memoryMeta').textContent,/未完成 1/);
  assert.match(h.$('#memoryMeta').textContent,/离线/);
  assert.equal(h.$('#rerunUnfinished').disabled,false);
  const lostRow=h.$('#memoryJobs').children.find(row=>row.buttons('查看参数').length&&row.textContent.includes(lost));
  assert.ok(lostRow);assert.match(lostRow.textContent,/未完成·已丢失/);
  assert.match(lostRow.textContent,/提示词：a prompt/);
  assert.equal(lostRow.buttons('重跑').length,1);
  const doneRow=h.$('#memoryJobs').children.find(row=>row.buttons('查看参数').length&&row.textContent.includes(done));
  assert.equal(doneRow.buttons('重跑').length,0);
  const toggle=lostRow.button('查看参数');await toggle.onclick();
  assert.equal(h.calls.at(-1),`/api/queue/memory/detail?id=${lost}`);
  assert.match(lostRow.textContent,/任务记忆/);
  await lostRow.button('收起参数').onclick();assert.doesNotMatch(lostRow.textContent,/任务记忆/);

  h.confirm=false;await h.$('#rerunUnfinished').onclick();
  assert.equal(h.writes.length,0);assert.ok(h.questions[0].includes('所有未完成任务'));
  h.confirm=true;const gate=deferred();
  h.rerun=body=>gate.promise;
  const pendingRerun=h.$('#rerunUnfinished').onclick();await flush();
  assert.equal(h.$('#rerunUnfinished').disabled,true);
  assert.deepEqual(h.writes,[['/api/queue/memory/rerun',{}]]);
  gate.resolve({reran:[{prompt_id:'new-1',previous_prompt_id:lost}],skipped:0,failed:[],unfinished:0});
  await pendingRerun;
  assert.match(h.toasts.at(-1),/已重跑 1 条/);

  h.rerun=async body=>({reran:[{prompt_id:'new-2',previous_prompt_id:body.prompt_id}],skipped:0,failed:[],unfinished:0});
  await lostRow.button('重跑').onclick();
  assert.deepEqual(h.writes.at(-1),['/api/queue/memory/rerun',{prompt_id:lost}]);
});
