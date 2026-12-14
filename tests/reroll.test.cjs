// Classic scripts in document order; no browser, services, local files or real media.
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const src = file => readFileSync(join(__dirname,'..','web','static',file),'utf8');
const html = src('index.html');
const scripts = [...html.matchAll(/<script src="\/static\/([^"/]+)" defer>/g)].map(m=>m[1]);
const clean = data => JSON.parse(JSON.stringify(data));
const delayed = () => { let resolve; const promise = new Promise(r=>{resolve=r;}); return {promise,resolve}; };
const media = (name='a.png',patch={}) => ({scope:'demo',relative:name,version:'v1',name,kind:'image',
  url:'/media',default:true,manual:{positive:'manual'},auto:{positive:'raw'},...patch});
const originalSeed = '18446744073709551615';
const prompt = 'raw\r\n  <i>literal</i>\r\n';
function fixture(patch={}) {
  const fields = [
    {key:'positive',type:'text',label:'正向'}, {key:'seed',type:'seed',label:'种子'},
    {key:'steps',type:'int',min:1,max:50,label:'步数'}, {key:'cfg',type:'float',step:0.1,label:'CFG'},
    {key:'sampler',type:'select',options:['a','b'],label:'采样器'}, {key:'fast',type:'bool',label:'快速'},
    {key:'stack',type:'lora_stack',label:'LoRA'}
  ];
  const params = {positive:prompt,seed:'9007199254740993',steps:20,cfg:0,sampler:'a',fast:false,
    stack:[{name:'one',strength:0.7,clipStrength:0.25}]};
  return {draft_id:'draft-A',preview_id:'preview-1',workflows:[{id:'x',title:'A'},{id:'y',title:'B'}],
    workflow:'x',mode:'exact',fields,params,original:{...clean(params),seed:originalSeed},unmapped:{},
    defaults:[],warnings:[],blocked:'',...patch};
}
function harness(items=[media(),media('b.mp4',{kind:'video'})]) {
  let focused, seq=0;
  class El {
    constructor(tag) {
      this.tagName=tag.toUpperCase(); this.children=[]; this.dataset={}; this.attrs={}; this.style={};
      this.hidden=this.open=this.disabled=this.checked=false; this.raw=''; this.value='';
      const classes = new Set();
      this.classList={contains:k=>classes.has(k),add:k=>classes.add(k),remove:k=>classes.delete(k),
        toggle:(k,v)=>v?classes.add(k):classes.delete(k)};
    }
    set innerHTML(x) { throw Error('unexpected HTML'); }
    set value(v) { this.val=this.tagName==='TEXTAREA'?String(v).replace(/\r\n?/g,'\n'):String(v); }
    get value() { return this.val; }
    set textContent(v) { this.replaceChildren(); this.raw=String(v); }
    get textContent() { return this.raw+this.children.map(e=>e.textContent).join(''); }
    setAttribute(k,v) { this.attrs[k]=String(v); }
    getAttribute(k) { return this.attrs[k]??null; }
    removeAttribute(k) { delete this.attrs[k]; }
    get firstElementChild(){ return this.children[0]; }
    append(...nodes){ for(const n of nodes) { n.parentNode=this; this.children.push(n); } }
    replaceChildren(...nodes){ this.raw=''; this.children=[]; this.append(...nodes); }
    remove(){ this.parentNode.children=this.parentNode.children.filter(x=>x!==this); }
    all(){ return [this,...this.children.flatMap(x=>x.all())]; }
    contains(item){ return this.all().includes(item); }
    showModal(){ this.open=true; }
    close(){ this.open=false; this.onclose?.(); }
    click(){ if(!this.disabled)return this.onclick?.({target:this,currentTarget:this}); }
    edit(v){ if(this.type==='checkbox')this.checked=v; else this.value=v; return (this.oninput||this.onchange)?.({target:this}); }
    focus(){ focused=this; }
    select(){ this.selected=true; }
    play(){ return Promise.resolve(); }
    pause(){} load(){}
  }
  const ids = new Map();
  for (const [,tag,attrs,id] of html.matchAll(/<(\w+)\b([^>]*?\bid="([^"]+)"[^>]*)>/g)) {
    const el=new El(tag);el.id=id;el.hidden=/\shidden\b/.test(attrs);el.disabled=/\sdisabled\b/.test(attrs);
    if (attrs.includes('type="checkbox"')) el.type='checkbox';
    assert.ok(!ids.has(id),id);ids.set(id,el);
  }
  const $=k=>{assert.ok(ids.has(k),k);return ids.get(k);};
  const rr=k=>$('shelfReroll'+k), main=new El('main');
  $('tab-gal').classList.add('active');$('tab-gal').closest=()=>main;
  const calls=[],reads=[],writes=[],copied=[],events={},timers=new Map(),pages=[];
  const h={items,respond:({op,body})=>{
    if(op==='prepare')return fixture();
    if(op==='preview')return fixture({params:body.params,preview_id:'preview-2'});
    if(op==='submit')return {request_id:'request',status:'queued',prompt_id:'prompt-123'};
    throw Error('unexpected '+op);
  }};
  const document={hidden:false,getElementById:$,createElement:tag=>new El(tag),addEventListener:(t,fn)=>{events[t]=fn;}};
  const context={document,URL,URLSearchParams,AbortController,location:new URL('https://studio.invalid/'),
    MutationObserver:class{observe(){}},CustomEvent:class{},addEventListener(){},dispatchEvent(){},
    crypto:{getRandomValues:arr=>arr.fill(7)},navigator:{clipboard:{writeText:async v=>copied.push(v)}},
    setTimeout:(fn,ms)=>{timers.set(++seq,{fn,ms});return seq;},clearTimeout:id=>timers.delete(id),
    state:{wf:'untouched',job:'old',detail:{positive:'old'}},$:q=>$(q.slice(1)),confirm:()=>true,
    switchPage:tab=>pages.push(tab),transferEdit:v=>writes.push(v),useReference:()=>writes.push('upload'),
    api:async (path,opts)=>{
      const u=new URL(path,context.location), op=u.pathname.split('/').pop(), q=Object.fromEntries(u.searchParams);
      reads.push({op,q,signal:opts.signal});
      if(op==='sources')return {items:[{scope:'demo',default:true,name:'demo',available:true}]};
      if(op==='list')return h.list?h.list(q):{items,count:items.length,snapshot:'s1'};
      if(op==='detail')return items.find(it=>it.relative===q.relative);
      if(op==='trash')return {items:[]};
      throw Error('unexpected '+path);
    },
    post:async (path,body)=>{writes.push({path,body});return {results:[{ok:true}]};},
    fetch:async (url,opts)=>{
      const call={url,op:url.split('/').pop(),method:opts.method,body:JSON.parse(opts.body),signal:opts.signal};
      calls.push(call);const data=await h.respond(call);
      return {ok:true,json:async()=>data?.ok===false?data:{ok:true,data}};
    }};
  context.window=context;vm.createContext(context);
  for(const file of scripts.filter(x=>['gallery.js','jobs.js','media-shelf.js','shelf-reroll.js'].includes(x))) {
    vm.runInContext(src(file),context,{filename:file});
  }
  const shelf=context.MediaShelf;
  return Object.assign(h,{$,rr,main,context,document,events,calls,reads,writes,copied,pages,shelf,
    field:key=>rr('Groups').all().find(x=>x.dataset.rerollField===key),
    btn:title=>rr('Groups').all().find(x=>x.title===title), focus:()=>focused,
    start:async()=>{await shelf.open(items[0],items);return rr('Open').click();},
    flush:async()=>{const jobs=[...timers.values()];timers.clear();for(const job of jobs)await job.fn();},
    key:(key,target=rr('Title'),opts={})=>$('shelfLightbox').onkeydown({target,key,preventDefault(){},...opts})});
}

test('versioned media only; no implicit writes, old actions and native dialog survive',async()=>{
  const h=harness();
  for(const row of [media('temp',{external:true}),media('missing',{version:''}),media('text',{kind:'text'})]) {
    await h.shelf.open(row); assert.equal(h.rr('Open').hidden,true); h.rr('Open').click();h.shelf.close();
  }
  assert.equal(h.calls.length,0);await h.shelf.open(h.items[0],h.items);
  assert.equal(h.$('shelf-positive').textContent,'manual');assert.equal(h.calls.length,0);
  await h.rr('Open').click(); assert.equal(h.focus(),h.rr('Title'));
  assert.equal(h.rr('Queue').disabled,false); assert.equal(h.rr('Consent').hidden,true);
  assert.equal(h.calls[0].url,'/api/gallery/reroll/prepare');assert.equal(h.calls[0].method,'POST');
  assert.deepEqual(h.calls[0].body,{source:{scope:'demo',relative:'a.png',version:'v1'},workflow:''});
  assert.equal(h.field('positive').value,prompt.replaceAll('\r',''));
  assert.equal(h.field('seed').value,'9007199254740993');assert.ok(h.rr('Diff').textContent.includes(originalSeed));
  h.key('ArrowRight',h.field('positive')); h.key('Enter',h.field('positive'),{ctrlKey:true});
  h.key('Escape',h.field('positive'),{isComposing:true});assert.equal(h.rr('').hidden,false);
  h.key('Escape');assert.equal(h.rr('').hidden,true);assert.equal(h.focus(),h.rr('Open'));
  assert.ok(h.$('shelfLightbox').open);assert.deepEqual(h.writes,[]);assert.equal(h.calls.length,1);
  h.$('shelfDetailTransfer').click();assert.equal(h.writes[0].positive,'manual');
  assert.equal(h.$('shelfLightbox').open,false);
});

test('every field copies verbatim, even zero, false, CRLF, long seeds and LoRA weights',async()=>{
  const h=harness();await h.start();
  for(const [k,v] of Object.entries(fixture().params)) {
    const b=h.rr('Groups').all().find(x=>x.dataset.copyParam===k);assert.ok(b,k);await b.click();
    assert.equal(h.copied.at(-1),typeof v==='string'?v:JSON.stringify(v,null,2));
  }
  await h.btn('复制LoRA 1 · CLIP 权重').click();assert.equal(h.copied.at(-1),'0.25');
  h.context.navigator.clipboard.writeText=async()=>{throw Error('disabled');};
  await h.btn('复制种子').click();assert.ok(h.rr('Feedback').firstElementChild.selected);
  assert.equal(h.calls.length,1);assert.equal(h.rr('Queue').disabled,false);
});

test('typed full preview, debounce, BigInt seed, restore, LoRA edits and exact outgoing payload',async()=>{
  const h=harness();await h.start();const {rr,field}=h;
  h.btn('换一个新种子 · 种子').click();assert.match(field('seed').value,/^\d+$/);
  assert.notEqual(field('seed').value,'9007199254740993');assert.notEqual(field('seed').value,originalSeed);
  h.btn('恢复原件 · 种子').click();assert.equal(field('seed').value,originalSeed);
  field('steps').edit('51');await h.flush();assert.equal(h.calls.length,1);assert.ok(rr('Queue').disabled);
  field('seed').edit('7e10');field('steps').edit('25');await h.flush();assert.equal(h.calls.length,1);
  field('seed').edit('18446744073709551614');field('cfg').edit('4.5');field('sampler').edit('b');field('fast').edit(true);
  const weight=rr('Groups').all().find(x=>x.attrs['aria-label']==='LoRA 1 · CLIP 权重');weight.edit('0.3');
  const payload={...fixture().params,steps:25,seed:'18446744073709551614',cfg:4.5,sampler:'b',fast:true,
    stack:[{name:'one',strength:0.7,clipStrength:0.3}]};
  assert.equal(rr('PreviewBox').hidden,true);await h.flush();assert.equal(h.calls.length,2);
  assert.deepEqual(h.calls[1].body,{draft_id:'draft-A',params:payload});assert.equal(h.calls[1].op,'preview');
  assert.match(rr('Diff').textContent,/步数/);assert.doesNotMatch(rr('Diff').textContent,/只换种/);
  assert.deepEqual(JSON.parse(rr('Payload').textContent),payload);
  await rr('Queue').click();assert.deepEqual(h.calls[2].body,{draft_id:'draft-A',preview_id:'preview-2',params:payload,
    confirm:true,accept_mapped:false});assert.equal(h.calls[2].op,'submit');
  assert.equal(h.writes.length,0);assert.equal(h.context.state.job,'old');assert.equal(h.context.state.wf,'untouched');
  assert.match(rr('Receipt').textContent,/prompt-123/);assert.match(h.$('queueRerollReceipts').textContent,/prompt-123/);
  assert.doesNotMatch(h.$('queueRerollReceipts').textContent,/literal/);rr('Tasks').click();
  assert.deepEqual(h.pages,['queue']);assert.equal(h.calls.length,3);
});

test('mapped selection is explicit, changes clear consent, reset prepares again, blocked cannot send',async()=>{
  const h=harness();const mapped={workflow:'y',mode:'mapped',warnings:['核对模型'],unmapped:{extra:'<a>'},defaults:['cfg']};
  h.respond=({op,body})=>{
    if(op==='prepare' && !body.workflow)return fixture({mode:'unavailable',workflow:'',params:{},fields:[],draft_id:'',preview_id:''});
    if(op==='prepare' && body.workflow==='x')return fixture({blocked:'节点缺失',draft_id:'',preview_id:''});
    if(op==='preview')return fixture({...mapped,params:body.params,preview_id:'mapped-2'});
    if(op==='submit')return {status:'queued',request_id:'q',prompt_id:'p'};
    return fixture(mapped);
  };
  await h.start();const rr=h.rr;assert.equal(rr('Workflow').value,'');assert.ok(rr('Queue').disabled);
  await rr('Workflow').edit('x');assert.match(rr('Status').textContent,/节点缺失/);assert.ok(rr('Queue').disabled);
  await rr('Workflow').edit('y');assert.equal(rr('Consent').hidden,false);assert.ok(rr('Queue').disabled);
  assert.match(rr('Warnings').textContent,/核对模型.*未映射.*<a>.*默认.*CFG/);
  rr('Accept').edit(true);assert.equal(rr('Queue').disabled,false);h.field('steps').edit('33');await h.flush();
  assert.ok(rr('Queue').disabled);assert.equal(rr('Accept').checked,false);
  await rr('Reset').click();assert.equal(h.calls.at(-1).op,'prepare');assert.equal(h.calls.at(-1).body.workflow,'y');
  assert.equal(h.field('steps').value,'20');rr('Accept').edit(true);await rr('Queue').click();
  assert.equal(h.calls.at(-1).body.accept_mapped,true);
});

test('prepare and preview late replies cannot overwrite newer selection, fields or closed dialog',async()=>{
  const h=harness(), first=delayed(), earlier=delayed(), last=delayed();const normal=h.respond;
  h.respond=call=>call.op==='prepare' && call.body.workflow==='y'?first.promise:call.op==='preview' && call.body.params.cfg===2?earlier.promise:
    call.op==='preview' && call.body.params.cfg===4?last.promise:normal(call);
  await h.start();const rr=h.rr;const selecting=rr('Workflow').edit('y');await rr('Workflow').edit('x');
  first.resolve(fixture({workflow:'y',draft_id:'other'}));await selecting;assert.equal(rr('Workflow').value,'x');
  h.field('cfg').edit('2');const old=h.flush();const signal=h.calls.at(-1).signal;
  h.field('cfg').edit('3');assert.ok(signal.aborted);await h.flush();earlier.resolve(fixture());await old;
  assert.equal(JSON.parse(rr('Payload').textContent).cfg,3);assert.equal(rr('Queue').disabled,false);
  h.field('cfg').edit('4');const stale=h.flush();h.key('Escape');h.key('Escape');last.resolve(fixture());await stale;
  assert.equal(rr('Payload').textContent,'');assert.equal(h.$('shelfLightbox').open,false);assert.equal(rr('Groups').children.length,0);
  assert.ok(h.calls.every(c=>c.op!=='submit'));
});

test('one in-flight submit; paging to a video destroys editor, late receipt updates only task center',async()=>{
  const h=harness(), gate=delayed();const normal=h.respond;
  h.respond=c=>c.op==='submit'?gate.promise:c.body.source?.relative==='b.mp4'?fixture({draft_id:'video'}):normal(c);
  await h.start();const rr=h.rr;const first=rr('Queue').click();await rr('Queue').onclick();
  assert.equal(h.calls.filter(c=>c.op==='submit').length,1);assert.equal(h.calls.at(-1).signal,undefined);
  await h.$('shelfNext').click();assert.ok(rr('').hidden);assert.equal(rr('Groups').children.length,0);
  assert.ok(h.$('shelfLightboxStage').firstElementChild.controls);await rr('Open').click();
  assert.match(rr('Source').textContent,/视频/);assert.equal(h.calls.at(-1).body.source.relative,'b.mp4');
  gate.resolve({status:'queued',request_id:'one',prompt_id:'old-task'});await first;
  assert.equal(rr('Receipt').textContent,'');assert.doesNotMatch(rr('Status').textContent,/已入队/);
  assert.match(h.$('queueRerollReceipts').textContent,/a.png.*old-task/);assert.equal(rr('Queue').disabled,false);
  assert.equal(h.context.state.job,'old');assert.equal(h.writes.length,0);
});

test('timeout, incomplete receipt and unknown: no replay, ready and preview_required never mean queued',async()=>{
  for (const result of [null,{status:'queued',request_id:'r'},{status:'unknown',request_id:'r'}]) {
    const h=harness(), normal=h.respond;let reply={status:'ready'};
    h.respond=c=>{
      if(c.op==='submit') { if(!result)throw Error('timeout'); return result; }
      if(c.op==='status')return reply;
      return normal(c);
    };
    await h.start();const rr=h.rr;await rr('Queue').click();assert.match(rr('Status').textContent,/未知/);
    assert.ok(rr('Reset').disabled);assert.ok(rr('Workflow').disabled);assert.equal(rr('Query').hidden,false);
    for(const state of ['ready','preview_required']) {
      reply={status:state};await rr('Query').click();assert.equal(h.calls.at(-1).op,'status');
      assert.deepEqual(h.calls.at(-1).body,{draft_id:'draft-A'});assert.doesNotMatch(rr('Status').textContent,/已入队/);
      if(state==='preview_required' && !result)assert.match(rr('Status').textContent,/预览/);
      await rr('Queue').onclick();await rr('Reset').onclick();assert.ok(rr('Queue').disabled);
    }
    if(result){reply={request_id:'wrong',status:'queued',prompt_id:'other'};await rr('Query').click();assert.ok(rr('Queue').disabled);}
    h.shelf.close();const button=h.$('queueRerollReceipts').all().find(n=>n.textContent==='查询结果');
    reply={request_id:'r',status:'queued',prompt_id:'known'};await button.click();
    assert.match(h.$('queueRerollReceipts').textContent,/已入队.*known/);assert.equal(rr('Receipt').textContent,'');
    assert.equal(h.calls.filter(c=>c.op==='submit').length,1);
  }
});

test('preview error keeps draft; explicit rejection requires new preview; failed receipt is terminal',async()=>{
  for(const rejected of [true,false]) {
    const h=harness(),normal=h.respond;let fail=true;
    h.respond=c=>{
      if(c.op==='preview' && fail)throw Error('offline');
      if(c.op==='submit')return rejected?{ok:false,error:{message:'bad input'}}:{request_id:'r',status:'failed',message:'bad input'};
      return normal(c);
    };
    await h.start();h.field('positive').edit('edited');await h.flush();assert.match(h.rr('Status').textContent,/offline/);
    assert.ok(h.rr('Queue').disabled);fail=false;await h.rr('Preview').click();await h.rr('Queue').click();
    assert.match(h.rr('Status').textContent,/bad input/);assert.ok(h.rr('Queue').disabled);
    assert.equal(h.field('positive').value,'edited');assert.equal(h.rr('Groups').disabled,!rejected);
    assert.equal(h.rr('Preview').hidden,!rejected);assert.equal(h.calls.filter(c=>c.op==='submit').length,1);
  }
});

test('snapshot follows continuation only; filter races, rebuilding, trash and recycling clear it',async()=>{
  const h=harness(), load=h.shelf.load, last=()=>h.reads.at(-1).q;
  h.list=q=>({items:[media('page'+q.offset+'.png')],more:true,count:20,pending:1,snapshot:'snapshot A#1'});
  await load(true);assert.equal(last().snapshot,undefined);await load(false);
  assert.equal(last().snapshot,'snapshot A#1');assert.equal(last().offset,'1');
  h.$('galQuery').value='new';await load(false);assert.equal(last().offset,'0');assert.equal(last().snapshot,undefined);
  await h.$('shelfPendingBuild').click();assert.equal(last().offset,'0');assert.equal(last().snapshot,undefined);
  await h.$('shelfTrash').click();assert.equal(h.reads.at(-1).op,'trash');assert.equal(last().snapshot,undefined);
  await h.$('shelfTrash').click();assert.equal(last().offset,'0');assert.equal(last().snapshot,undefined);
  h.$('shelfSelectAll').click();await h.$('shelfBatchRecycle').click();const before=h.reads.length;
  await load(false);assert.equal(h.reads.length,before);await load(true);assert.equal(last().snapshot,undefined);
});

test('stale snapshots and mismatched page replies never mix generations or fall back to legacy',async()=>{
  for(const expired of [true,false]) {
    const h=harness();h.list=q=>{
      if(q.snapshot && expired)throw Error('图库快照已过期，请重新加载');
      return {items:[media(q.snapshot?'next.png':'old.png')],more:true,snapshot:q.snapshot?'other':'s1'};
    };
    await h.shelf.load();await h.shelf.load(false);assert.equal(h.$('gal').children.length,1);
    assert.ok(h.$('more').hidden);assert.match(h.$('shelfNotice').textContent,/刷新/);
    assert.equal(h.reads.some(r=>r.op==='images'),false);await h.shelf.load(true);
    assert.equal(h.reads.at(-1).q.snapshot,undefined);
  }
});

test('single, explicit queue action and responsive scoped styles',()=>{
  assert.ok(scripts.indexOf('shelf-reroll.js')>scripts.indexOf('media-shelf.js'));
  assert.match(html,/class="rr-footer"[\s\S]*id="shelfRerollQueue"/);
  assert.match(html,/id="shelfRerollStatus" role="status"/);
  assert.match(html,/href="\/static\/shelf-reroll.css"/);
  assert.match(src('shelf-reroll.css'),/max-width:740px/);
  const code=src('shelf-reroll.js');assert.equal(code.match(/call\('submit'/g).length,1);
  assert.doesNotMatch(code,/innerHTML|\/api\/run|transferEdit|localStorage|sessionStorage|\benqueue\(/);
});

test('older textarea and option-less select preserve unedited values; collision gets a new preview',async()=>{
  const h=harness();const fields=fixture().fields;
  fields[0].type='textarea';delete fields.find(f=>f.type==='select').options;
  const original=fixture().original;
  h.respond=c=>fixture({fields,params:c.op==='prepare'?original:c.body.params,preview_id:'refreshed'});
  await h.start();assert.ok(h.rr('Queue').disabled);assert.notEqual(h.field('seed').value,originalSeed);
  await h.flush();assert.equal(h.calls[1].op,'preview');assert.equal(h.calls[1].body.params.positive,prompt);
  assert.equal(h.calls[1].body.params.sampler,'a');assert.equal(h.rr('Queue').disabled,false);
  h.field('positive').edit('test');h.btn('恢复原件 · 正向').click();await h.flush();
  assert.equal(h.calls.at(-1).body.params.positive,prompt);
  h.field('seed').edit('18446744073709551616');await h.flush();assert.ok(h.rr('Queue').disabled);
});

test('preview changing exact to mapped requires fresh consent, even when prepared as exact',async()=>{
  const h=harness(), normal=h.respond;
  h.respond=c=>c.op==='preview'?fixture({mode:'mapped',params:c.body.params,preview_id:'p2'}):normal(c);
  await h.start();h.field('cfg').edit('2.5');await h.flush();assert.ok(h.rr('Queue').disabled);
  assert.equal(h.rr('Consent').hidden,false);h.rr('Accept').edit(true);await h.rr('Queue').click();
  assert.equal(h.calls.at(-1).body.preview_id,'p2');assert.equal(h.calls.at(-1).body.accept_mapped,true);
});

test('pending preparation and debounce do not reopen or submit after dialog teardown',async()=>{
  const h=harness(),gate=delayed(),normal=h.respond;h.respond=()=>gate.promise;
  const attempt=h.start();await new Promise(setImmediate);assert.equal(h.calls[0].op,'prepare');
  h.shelf.close();assert.ok(h.calls[0].signal.aborted);gate.resolve(fixture());await attempt;
  assert.equal(h.rr('Groups').children.length,0);h.respond=normal;await h.start();
  h.field('positive').edit('local-only');h.document.hidden=true;h.events.visibilitychange();await h.flush();
  assert.equal(h.$('shelfLightbox').open,false);assert.deepEqual(h.calls.map(c=>c.op),['prepare','prepare']);
});
