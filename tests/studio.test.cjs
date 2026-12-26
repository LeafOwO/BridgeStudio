// Offline unit tests for the classic scripts; no browser or network required.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
const assert=require('node:assert/strict');
const test=require('node:test');
const src=f=>readFileSync(join(__dirname,'..',f),'utf8');
function harness(){
  const elements=new Map(), listeners={}, fields=[], messages=[];
  function el(id){
    if(!elements.has(id))elements.set(id,{id,hidden:false,value:'',style:{},dataset:{},classList:{toggle(){},contains(){return false;}},
      replaceChildren(){},append(){},click(){this.clicked=true;},addEventListener(){},setAttribute(){}});
    return elements.get(id);
  }
  const document={getElementById:el,querySelector:el,createElement:()=>el(Symbol()),
    querySelectorAll:selector=>selector==='[data-seed]'?fields.filter(f=>'seed' in f.dataset):fields};
  const state={wf:'demo',detail:{prompt_slot:'positive'},loraDirty:false};
  const context=vm.createContext({document,state,location:{origin:'https://example.invalid',search:''},URLSearchParams,URL,
    window:{addEventListener:(k,fn)=>listeners[k]=fn},parent:{postMessage:data=>messages.push(data)},
    AbortController,structuredClone,clearTimeout,toast(){},updateSubmit(){},refreshStatus(){},
    $:s=>el(s.slice(1)),renderLoraMini(){}});
  function run(text){return vm.runInContext(text,context);}
  function studio(){for(const f of ['workflow','desk','jobs'])run(src('web/static/'+f+'.js'));}
  function viewer(){
    const script=src('plugins/viewer/static/app.js');
    const init=script.lastIndexOf('\n  wire();');
    assert.ok(init>0);
    run(script.slice(0,init)+`\n  Object.assign(globalThis, {wire,loadMeta,metaState,invalidateMeta,viewerState:state,mergeItems,metaKey});\n})();`);
  }
  return {context,el,fields,run,studio,viewer,listeners,messages};
}

test('style workflow chips escape both the label and data attribute', () => {
  const script = src('plugins/style/static/style-page.js');
  const start = script.indexOf('  function esc(s)');
  const end = script.indexOf('  function use(name)', start);
  assert.ok(start > 0 && end > start);
  const chips = {children: []};
  const state = {q: '', items: [], current: {}, filter: '', workflows: ['a<b>&"']};
  vm.runInNewContext(script.slice(start, end) + '\nrender();', {
    state, window: {}, $: id => id === 'wfChips' ? chips : {children: []}
  });
  assert.ok(chips.innerHTML.includes('data-wf="a&lt;b&gt;&amp;&quot;">a&lt;b&gt;&amp;&quot;</div>'));
  assert.ok(chips.innerHTML.includes('>全部</div>'));
});

function editHarness(panel='viewer'){
  const h=harness();h.studio();
  const frame=h.el('panelFrame'), host=h.el('panelHost'), origin=h.context.location.origin;
  const nav={panel,generation:1,now:0,clicks:0};
  h.context.crypto=webcrypto;
  h.context.Date={now:()=>nav.now};
  h.context.window.agentBridgePanels={current:()=>nav.panel,generation:()=>nav.generation};
  h.context.switchPage=tab=>{assert.equal(tab,'gen');nav.clicks++;};
  frame.dataset.panelUrl='/plugin/'+panel+'/';
  frame.contentDocument={URL:origin+frame.dataset.panelUrl};
  const source=frame.contentWindow={};
  h.el('positive').value='A';h.el('negative').value='old';
  const issue=()=>h.context.window.beginBridgeEdit(frame.contentDocument);
  const deliver=(ticket,override={})=>h.listeners.message({source,origin,
    data:{type:'bridge.edit',ticket,positive:'B',negative:'new',settings:{seed:'23'}},...override});
  return Object.assign(h,{frame,host,nav,issue,deliver});
}

test('working draft, matching fields, unavailable options and undo',()=>{
  const h=editHarness();
  const input=h.el('seed');input.dataset={k:'seed',seed:''};input.value='42';h.fields.push(input);
  const option=h.el('sampler');option.dataset={k:'sampler_name'};option.options=[{value:'ok'}];option.value='ok';h.fields.push(option);
  const event={source:{},origin:h.context.location.origin,data:{type:'bridge.edit',ticket:h.issue(),positive:'B',settings:{seed:'999999999999999999',sampler_name:'not-an-option'}}};
  h.listeners.message(event);assert.equal(h.el('positive').value,'A');
  event.source=h.frame.contentWindow;h.listeners.message(event);
  assert.equal(h.el('positive').value,'B');assert.equal(input.value,'999999999999999999');assert.equal(option.value,'ok');
  h.el('undoDraft').onclick();assert.equal(h.el('positive').value,'A');assert.equal(input.value,'42');
});

test('hidden, switched, navigated and expired edit messages cannot change draft, undo or tab',()=>{
  const cases={
    hidden:h=>h.host.hidden=true,
    hiddenFrame:h=>h.frame.hidden=true,
    background:h=>h.context.document.hidden=true,
    closed:h=>{h.host.hidden=true;h.nav.panel='';h.nav.generation++;},
    switching:h=>{h.nav.panel='intake';h.frame.dataset.panelUrl='/plugin/intake/';},
    switched:h=>{h.nav.panel='extractor';h.frame.dataset.panelUrl='/plugin/extractor/';
      h.frame.contentDocument={URL:h.context.location.origin+h.frame.dataset.panelUrl};h.nav.generation++;},
    reopened:h=>{h.host.hidden=true;h.nav.panel='';h.nav.generation++;h.host.hidden=false;h.nav.panel='viewer';h.nav.generation++;},
    reload:h=>h.frame.contentDocument={URL:h.frame.contentDocument.URL},
    detached:h=>h.frame.contentDocument=null,
    wrongDocument:h=>h.frame.contentDocument.URL=h.context.location.origin+'/plugin/style/',
    wrongPath:h=>h.frame.dataset.panelUrl='/plugin/intake/',
    workflow:h=>h.context.state.wf='changed',
    reselected:h=>h.run('selection++'),
    detailReplaced:h=>h.context.state.detail={prompt_slot:'positive'},
    expired:h=>h.nav.now=30000
  };
  for(const [label,change] of Object.entries(cases)){
    const h=editHarness(),ticket=h.issue();assert.ok(ticket,label);
    const seed=h.el('seed');seed.dataset.k='seed';seed.value='42';h.fields.push(seed);
    change(h); h.deliver(ticket);
    assert.equal(h.el('positive').value,'A',label);assert.equal(h.el('negative').value,'old',label);
    assert.equal(seed.value,'42',label);assert.equal(h.el('undoDraft').disabled,true,label);
    assert.equal(h.nav.clicks,0,label);
  }
});

test('edit tickets require active sender and current document; wrong source, missing and stale replies are inert',()=>{
  for (const id of ['viewer','intake','extractor']) {
    const h=editHarness(id);
    h.host.hidden=true;assert.equal(h.issue(),null);h.host.hidden=false;
    assert.equal(h.context.window.beginBridgeEdit({URL:h.frame.contentDocument.URL}),null);
    const old=h.issue(),current=h.issue();assert.ok(current);assert.notEqual(old,current);
    h.deliver(undefined);h.deliver(old);h.deliver(current,{source:{}});
    h.deliver(current,{origin:'https://other.invalid'});
    assert.equal(h.nav.clicks,0);assert.equal(h.el('positive').value,'A');
    h.deliver(current);assert.equal(h.el('positive').value,'B');assert.equal(h.nav.clicks,1);
    h.el('undoDraft').onclick();h.deliver(current);
    assert.equal(h.el('positive').value,'A');assert.equal(h.nav.clicks,1);
  }
  assert.equal(editHarness('lora_hub').issue(),null);
});

test('real viewer send queued before close cannot overwrite after reopening the same document',()=>{
  const h=editHarness(), v=harness();v.viewer();v.context.document.addEventListener=()=>{};
  h.frame.contentDocument=v.context.document;v.context.document.URL=h.context.location.origin+'/plugin/viewer/';
  v.context.parent.beginBridgeEdit=h.context.window.beginBridgeEdit;
  v.context.wire();
  const item={meta:{positive:'from viewer',groups:[],size:[]}};
  v.context.viewerState.filtered=[item];v.context.viewerState.index=0;v.context.loadMeta(item);
  v.el('sendStudio').onclick(); assert.ok(v.messages[0].ticket);
  h.host.hidden=true;h.nav.generation++;v.el('sendStudio').onclick();assert.equal(v.messages.length,1);
  h.host.hidden=false;h.nav.generation++;h.deliver(null,{data:v.messages[0]});
  assert.equal(h.el('positive').value,'A');assert.equal(h.nav.clicks,0);
  v.el('sendStudio').onclick();h.deliver(null,{data:v.messages[1]});
  assert.equal(h.el('positive').value,'from viewer');assert.equal(h.nav.clicks,1);
});

test('batch preserves decimal seed precision and stops on a partial failure',async()=>{
  const h=harness();h.studio();h.el('positive').value='example';h.el('copies').value='3';h.el('seedPlan').value='step';
  const seed=h.el('seed');seed.dataset={k:'seed',seed:''};seed.value='9223372036854775807';h.fields.push(seed);
  const sent=[],followed=[];let message;
  h.context.toast=m=>message=m;h.context.followJob=id=>followed.push(id);
  h.context.post=async(path,data)=>{assert.equal(path,'/api/run');sent.push(data.params.seed);if(sent.length===2)throw Error('stop');return {prompt_id:'sample'};};
  await h.context.generate();assert.deepEqual(sent,['9223372036854775807','9223372036854775808']);assert.deepEqual(followed,['sample']);
  assert.match(message,/1\/3/);assert.equal(h.context.state.sending,false);
});

test('invalid count does not submit',async()=>{
  const h=harness();h.studio();h.el('positive').value='example';h.el('copies').value='17';let calls=0;h.context.post=()=>calls++;
  await h.context.generate();assert.equal(calls,0);
});

test('viewer keys separate same-named sources during merge and metadata lookup',()=>{
  const h=harness();h.viewer();
  const row={name:'same.png',path:'same.png',kind:'vault',scope:'one',url:'url1'};
  const second={...row,scope:'two',url:'url2'};
  const list=h.context.mergeItems([row],[row,second,second,{...row,kind:'upload'}]);
  assert.equal(list.length,4);
  assert.equal(new Set(list.map(h.context.metaKey)).size,4);
});

test('viewer ignores a late response even on cache hit',async()=>{
  const h=harness();h.viewer();let complete,signal;
  h.context.fetch=(url,options)=>{signal=options.signal;return new Promise(resolve=>complete=resolve);};
  const cached={positive:'B',groups:[],size:[]};h.context.metaState.cache['output::b:2']=cached;
  h.context.loadMeta({path:'a',source:'output',mtime:1});h.context.loadMeta({path:'b',source:'output',mtime:2});
  assert.equal(signal.aborted,true);assert.equal(h.context.metaState.data,cached);
  complete({ok:true,json:async()=>({ok:true,data:{positive:'stale'}})});await new Promise(setImmediate);
  assert.equal(h.context.metaState.data,cached);
});

test('temporary viewer metadata keeps the original decimal seed',()=>{
  const h=harness();h.viewer();
  const sampler=JSON.parse('{"seed":9007199254740993,"seed_text":"9007199254740993"}');
  h.context.loadMeta({meta:{positive:'A',groups:[],size:[],sampler}});
  assert.equal(h.context.metaState.data.sampler.seed,'9007199254740993');
});

test('viewer sends the exact seed, size and sampler to the editor',()=>{
  const h=harness();h.viewer();h.context.document.addEventListener=()=>{};
  h.context.parent.beginBridgeEdit=doc=>{assert.equal(doc,h.context.document);return 'current';};
  h.context.wire();
  const item={meta:{positive:'B',size:[768,1024],sampler:{seed_text:'18446744073709551615',seed:1,sampler:'sample'},groups:[]}};
  h.context.viewerState.filtered=[item];h.context.viewerState.index=0;h.context.loadMeta(item);h.el('sendStudio').onclick();
  const message=h.messages[0];assert.equal(message.type,'bridge.edit');assert.equal(message.settings.seed,'18446744073709551615');
  assert.equal(message.settings.sampler_name,'sample');assert.equal(message.settings.width,768);assert.equal(message.settings.height,1024);
});

function accountSettingsHarness(origin='http://127.0.0.1:8196'){
  const h=harness(), calls=[], sent=[], opened=[];
  const card=h.el('civitaiAccountCard'), button=h.el('openCivitaiAccount'), frame=h.el('panelFrame');
  const html=src('web/static/index.html').split('<section id="tab-set">')[1].split('</section>')[0];
  assert.match(html,/<div [^>]*id="civitaiAccountCard"[^>]*hidden>/);
  assert.match(html,/Civitai 官方账号.*?<button [^>]*id="openCivitaiAccount"[^>]*hidden>/s);
  card.hidden=button.hidden=true;
  const doc=h.context.document, events=new EventTarget();
  Object.assign(h.el('panelHost').classList,{add(){},remove(){}});
  h.context.setTimeout=(...args)=>setTimeout(...args).unref();
  h.context.requestAnimationFrame=fn=>fn();
  doc.readyState='complete';doc.addEventListener=()=>{};
  doc.body={classList:{add(){},remove(){}}};
  const settingsTab=h.el('settingsTab');settingsTab.dataset.tab='set';
  settingsTab.removeAttribute=()=>{};h.el('tab-set').classList.add=()=>{};
  doc.querySelectorAll=sel=>sel==='nav button[data-tab]'?[settingsTab]:[];
  h.context.activateStudioTab=()=>{};
  doc.querySelector=sel=>sel==='nav'?{querySelectorAll:()=>[],appendChild(){},addEventListener(){}}:null;
  doc.createElementNS=doc.createElement=()=>({setAttribute(){},appendChild(){}});
  doc.createTextNode=()=>({});h.el('pluginBox').closest=()=>null;
  h.el('mobilePanels').appendChild=()=>{};
  frame.addEventListener=events.addEventListener.bind(events);
  frame.contentWindow={location:{replace(){}},postMessage:(message,target)=>sent.push([structuredClone(message),target])};
  h.context.location=new URL(origin);
  h.context.history={pushState:state=>opened.push(state.panel)};
  h.context.watchQueue=()=>{};
  h.context.api=path=>calls.push(path);
  let respond;
  h.context.fetch=path=>{calls.push(path);return new Promise(r=>{respond=r;});};
  for(const name of ['setup','settings','desk','panel'])h.run(src('web/static/'+name+'.js'));
  async function register(installed=true, permissions={local_admin:true}){
    const ids=installed?['viewer','civitai_hub']:['viewer'];
    const panels=ids.map(id=>({id,url:'/plugin/'+id+'/'}));
    respond({ok:true,json:async()=>({ok:true,data:{panels,...permissions}})});
    await new Promise(setImmediate);
  }
  function loaded(){
    frame.contentDocument={readyState:'complete',URL:origin+frame.dataset.panelUrl,
      querySelectorAll:()=>[{sheet:{}},{sheet:{}}],
      documentElement:{getBoundingClientRect(){},removeAttribute(){}},
      getElementById:id=>id==='openAccount'?{}:null};
    events.dispatchEvent(new Event('load'));
  }
  return Object.assign(h,{card,button,calls,sent,opened,register,loaded});
}

test('settings opens the Civitai account page on first load and cached reopen, sending only a locator',async()=>{
  const h=accountSettingsHarness();assert.ok(h.card.hidden);assert.ok(h.button.hidden);
  await h.register();assert.equal(h.card.hidden,false);assert.equal(h.button.hidden,false);
  assert.equal(h.opened.length,0);h.button.onclick();assert.equal(h.sent.length,0);
  h.loaded();h.context.window.agentBridgePanels.openTab('set',{history:'none'});
  assert.ok(h.el('panelHost').hidden);h.button.onclick();
  assert.deepEqual(h.opened,['civitai_hub','civitai_hub']);
  assert.deepEqual(h.sent,Array(2).fill([{type:'bridge.civitai.account'},h.context.location.origin]));
  assert.deepEqual(h.calls,['/api/plugins']);
});

test('account entry is inert for absent panels, remote hosts and missing or denied local admin rights',async()=>{
  const absent=accountSettingsHarness();await absent.register(false);assert.ok(absent.card.hidden);
  assert.ok(absent.button.hidden);assert.equal(absent.button.onclick,null);
  for(const [origin,rights] of [
    ['http://localhost',{}],['http://localhost',{can_reset_workers:true}],['http://localhost',{local_admin:false}],
    ['http://localhost',{local_admin:'true'}],['http://192.0.2.1'],
    ['https://localhost'],['http://localhost.example']
  ]){
    const h=accountSettingsHarness(origin);await h.register(true,rights);
    assert.equal(h.card.hidden,false);assert.ok(h.button.hidden,origin);assert.equal(h.button.onclick,null);
    assert.deepEqual(h.opened,[]);assert.deepEqual(h.sent,[]);assert.deepEqual(h.calls,['/api/plugins']);
  }
});

test('leaving the Civitai panel before its first load cancels account navigation',async()=>{
  const h=accountSettingsHarness('http://[::1]:8196');await h.register();
  h.button.onclick();assert.deepEqual(h.opened,['civitai_hub']);
  h.context.window.agentBridgePanels.open('viewer');h.loaded();assert.deepEqual(h.sent,[]);
});

function launchHarness(){
  const h=harness();
  h.context.document.addEventListener=()=>{};
  h.context.setTimeout=()=>0;
  h.run(src('web/static/status.js'));
  return h;
}
test('local launch is explicit, single-flight and becomes an open link', async()=>{
  const h=launchHarness(), calls=[], opened=[];
  const state={local_launcher:true,comfy_url:'http://127.0.0.1:8188',comfy_up:false};
  h.context.window.open=(...args)=>opened.push(args);
  h.context.api=async (path,opts)=>{calls.push([path,opts]);return {starting:true,online:false};};
  h.context.renderLauncher(state);
  const button=h.el('comfyAction');assert.equal(button.textContent,'启动 ComfyUI');assert.equal(calls.length,0);
  await Promise.all([button.onclick(),h.el('comfyLaunch').onclick()]);
  assert.equal(button.disabled,true);assert.equal(calls.length,1);
  assert.equal(calls[0][0],'/api/status/launcher');assert.deepEqual(JSON.parse(calls[0][1].body),{action:'start'});
  h.context.renderLauncher({...state,comfy_up:true});await button.onclick();
  assert.equal(opened[0][0],state.comfy_url+'/');assert.equal(calls.length,1);
});
test('remote or read-only launch is hidden and errors restore button',async()=>{
  const h=launchHarness(), button=h.el('comfyAction');
  for(const d of [null,{local_launcher:false,comfy_url:'http://127.0.0.1:8188'},{local_launcher:true,comfy_url:'https://example.invalid'}]){
    h.context.renderLauncher(d);assert.equal(button.hidden,true);
  }
  h.context.renderLauncher({local_launcher:true,comfy_url:'http://localhost:8188'});
  h.context.api=async()=>{throw new Error('请先配置启动脚本');};await button.onclick();
  assert.equal(button.disabled,false);assert.match(h.el('comfyLaunchNote').textContent,/配置启动脚本/);
});

test('page reload recovers in-flight startup by GET, including failure recovery',async()=>{
  const h=launchHarness(), calls=[];
  h.context.renderLauncher({local_launcher:true,comfy_up:false,comfy_url:'http://127.0.0.1:8188'});
  h.context.api=async(path, options)=>{
    calls.push([path,options]);
    return {online:false,starting:calls.length===1,message:'模拟进度'};
  };
  await h.context.checkLaunchProgress();
  assert.equal(h.el('comfyAction').disabled,true);
  await h.el('comfyLaunch').onclick();
  await h.context.checkLaunchProgress();
  assert.equal(h.el('comfyAction').disabled,false);
  assert.deepEqual(calls,Array(2).fill(['/api/status/launcher',undefined]));
});

// Run the companion's actual state machine without requiring a ComfyUI process.
function inspectorHarness(base='http://127.0.0.1:8190'){
  const h=harness(), sent=[];
  let settings=JSON.stringify({base,token:'discard'});
  h.context.localStorage={getItem:()=>settings,setItem:(key,x)=>settings=x};
  h.context.setTimeout=()=>0;
  h.context.api={fetchApi:async(path,opts)=>{
    const data=JSON.parse(opts.body), answer=h.answer;sent.push(data);
    return {ok:true,json:async()=>({ok:true,data:await answer(data)})};
  }};
  h.context.app={graph:{_nodes:[]}};
  const file=src('companions/ComfyUI-Image-Meta-Inspector/web/image_meta_inspector.js');
  const part=file.slice(file.indexOf('const NODE_TYPE'),file.indexOf('// ---------------------------------------------------------------- bootstrap'));
  h.run(part.replace('import.meta.url',"'https://example.invalid/ui.js'").replace('    version: VERSION,',
    '    stateOf,doScan,submit,loadSettings,applyPush,studioAddress,version: VERSION,')+'\nglobalThis.imi=createRuntime();');
  const api=h.context.imi,node={widgets:[{name:'image',value:'a.png'}]};
  const scan=image=>({image,temporary:true,content_id:'b'.repeat(64),libraries:[{id:'prompt',default:true}]});
  return Object.assign(h,{api,node,sent,scan,settings:()=>JSON.parse(settings),st:api.stateOf(node)});
}

test('inspector retires the old address and keeps only a valid custom base',()=>{
  for(const [base,expected] of [['localhost:8190',''],['localhost:8741','http://localhost:8741'],['file:///bad','']]){
    const h=inspectorHarness(base);
    assert.equal(h.api.loadSettings().base,expected);
    assert.deepEqual(h.settings(),{base:expected});
  }
});

test('inspector ignores a late scan after switching image, including the same name',async()=>{
  const h=inspectorHarness();let release;
  h.answer=()=>new Promise(resolve=>{release=resolve;});
  const first=h.api.doScan(h.node);
  h.node.widgets[0].value='b.png';h.api.onWidgetChanged(h.node,'image',0);
  h.answer=({image})=>h.scan(image);await h.api.doScan(h.node);
  release(h.scan('a.png'));await first;
  assert.equal(h.st.scan.image,'b.png');
  h.api.onWidgetChanged(h.node,'image',0);
  await h.api.submit(h.node);assert.equal(h.st.scan,null);assert.equal(h.sent.length,2);
});

test('inspector requires selection and sends one explicit digest-bound confirmation',async()=>{
  const h=inspectorHarness();
  h.answer=({action,image})=>action==='scan'?h.scan(image):{
    ok:false,indexed:true,asset_id:31,preview_ready:true,tags_ready:true,tags:['sky','sea'],results:[{indexed:true,ok:false,legacy_status:'failed'}]};
  await h.api.doScan(h.node);assert.equal(h.sent.length,1);
  h.st.targets=[];await h.api.submit(h.node);assert.equal(h.sent.length,1);
  h.st.targets=['prompt'];h.st.tags='sky，sea, sky';
  await Promise.all([h.api.submit(h.node),h.api.submit(h.node)]);
  assert.equal(h.sent.length,2);
  assert.deepEqual(h.sent[1],{action:'import',image:'a.png',content_id:'b'.repeat(64),targets:['prompt'],tags:['sky','sea']});
  assert.equal(h.st.receipt.asset_id,31);assert.match(h.st.note,/已归库/);
  h.api.applyPush(h.node,{fields:{positive:'new'}});assert.equal(h.st.scan,null);
});

test('inspector never replaces unknown existing tags after a failed detail read',async()=>{
  const h=inspectorHarness();
  h.answer=({action,image})=>{
    if(action==='scan')return h.scan(image);
    if(action==='import')return {asset_id:42,indexed:true,tags_ready:false,results:[]};
    throw Error('offline');
  };
  await h.api.doScan(h.node);await h.api.submit(h.node);await h.api.submit(h.node);
  assert.deepEqual(h.sent.map(x=>x.action),['scan','import','asset']);
  assert.equal(h.st.receipt.tags_ready,false);
});

test('draft restores variant visibility and untouched variant defaults',()=>{
  const h=editHarness();
  const mk=key=>{const el=h.el('f_'+key);el.dataset={k:key,fkey:key};el.type='text';el.hidden=false;el.value='';el.querySelector=()=>el;h.fields.push(el);return el;};
  const mode=mk('run_mode'), seed=mk('seed'), moss=mk('moss_only'), dual=mk('dual_only');
  mode.value='dual';seed.value='10';moss.value='m';dual.value='d';
  h.context.state.detail={id:'demo',prompt_slot:'positive',variant_field:'run_mode',fields:[
    {key:'run_mode',type:'select',choices:[{value:'dual',label:'D'},{value:'moss',label:'M'}]},
    {key:'seed',type:'int',default:10,variant_defaults:{dual:10,moss:20}},
    {key:'moss_only',type:'text',variants:['moss'],default:'m'},
    {key:'dual_only',type:'text',variants:['dual'],default:'d'},
  ]};
  h.run("applyDraft({positive:'p',negative:'',fields:[['run_mode','moss']],stack:null,target:null,loraDrafts:null})");
  assert.equal(moss.hidden,false);assert.equal(dual.hidden,true);assert.equal(seed.value,'20');
  const p=h.run('collectParams()');
  assert.equal(p.run_mode,'moss');assert.equal(p.seed,'20');assert.equal(p.moss_only,'m');assert.equal(p.dual_only,undefined);
});
