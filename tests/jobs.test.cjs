// Offline classic-script tests. No DOM package, network, credentials or live services.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const test=require('node:test');
const source=readFileSync(join(__dirname,'../web/static/jobs.js'),'utf8');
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
  constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.dataset={};this._text='';this.classList={toggle(){},contains(){return false;}};}
  set innerHTML(_){throw Error('task detail must not use innerHTML');}
  get textContent(){return this._text+this.children.map(e=>e.textContent).join('');}
  set textContent(text){this.children=[];this._text=String(text);}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this._text='';this.children=items;}
  setAttribute(k,v){this.attrs[k]=v;}
  all(){return [this,...this.children.flatMap(e=>e.all())];}
  buttons(label){return this.all().filter(e=>e.tag==='button'&&e.textContent===label);}
  button(label){const result=this.buttons(label);assert.equal(result.length,1,label);return result[0];}
}
function harness(){
  const elements=new Map(),events={},timers=new Map();let seq=0;
  const $=key=>{if(!elements.has(key))elements.set(key,new Element('div'));return elements.get(key);};
  const calls=[],writes=[],copied=[],toasts=[],questions=[];
  const state={};
  const document={hidden:false,createElement:tag=>new Element(tag),addEventListener:(key,fn)=>events[key]=fn};
  const h={live:pending(),history:[{prompt_id:'past',status:'success',outputs:[]}],confirm:true,
    memory:{enabled:true,limit:100,count:0,unfinished:0,statuses:{},items:[],watcher:{comfy_up:true}},
    detail:async pid=>details(pid),remove:async pid=>({prompt_id:pid,state:'removed',cancelled:true})};
  const esc=value=>String(value==null?'':value).replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const safeMediaURL=url=>{const raw=String(url==null?'':url).trim();return raw.startsWith('/')&&!raw.startsWith('//')?raw:'';};
  const context=vm.createContext({$,state,document,AbortController,URL,esc,safeMediaURL,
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
      if(path==='/api/queue/memory/rerun')return h.rerun?h.rerun(body):{reran:[],skipped:0,failed:[],unfinished:0};
      return h.remove(body.prompt_id);},
    refreshStatus(){},switchPage(){},globalAction(){throw Error('unexpected global action');}
  });
  vm.runInContext(source,context);
  return Object.assign(h,{$,calls,writes,copied,toasts,questions,timers,context,
    show:()=>context.watchQueue(true),hide:()=>context.watchQueue(false),refresh:()=>context.refreshQueue(),
    visibility:hidden=>{document.hidden=hidden;events.visibilitychange();},
    row:(pid=id,past=false)=>$(past?'#pastJobs':'#liveJobs').children.find(r=>r.buttons(pid).length),
    removeButton:()=>h.row().button('移除等待任务')});
}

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
