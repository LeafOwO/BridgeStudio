const test=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
const origin='https://example.invalid', path='/plugin/lora_hub/';
const item={name:'ink/blue.safetensors',strength:0,clipStrength:-0.125,active:false};
function harness(){
  const h={generation:1,now:0,replies:[],panel:'lora_hub',clicks:0};
  const controls={}, elements={}, listeners={};
  const row={dataset:{i:'0'},querySelector:key=>controls[key]??={}};
  const el=id=>elements[id]??={style:{},value:'',hidden:false,dataset:{},querySelectorAll:()=>[row],click(){h.clicks++;}};
  const frame=el('#panelFrame');frame.dataset.panelUrl=path;frame.contentDocument={URL:origin+path};
  const source=frame.contentWindow={postMessage(data,target){assert.equal(target,origin);h.replies.push(structuredClone(data));}};
  const seed={dataset:{k:'seed'},value:'18446744073709551615'};
  const field={type:'loras',key:'weights',node:'2',input:'loras',default:['old:1'],
    default_items:[{name:'old',strength:1,clipStrength:0,active:true}]};
  const state={wf:'demo',detail:{id:'demo',prompt_slot:'positive',fields:[field]}};
  const ctx=vm.createContext({state,$:el,esc:String,structuredClone,crypto:webcrypto,Date:{now:()=>h.now},location:{origin},toast(){},
    document:{querySelector:el,querySelectorAll:()=>[seed]},window:{addEventListener:(k,v)=>listeners[k]=v,
      agentBridgePanels:{current:()=>h.panel,generation:()=>h.generation}}});
  for(const name of ['workflow','desk']) vm.runInContext(readFileSync(join(__dirname,'..','web','static',name+'.js'),'utf8'),ctx);
  ctx.renderLoraMini(state.detail);el('#positive').value='sky';el('#negative').value='fog';
  function send(data,override={}){listeners.message({origin,source,data,...override});return h.replies.at(-1);}
  const request=()=>send({type:'bridge.lora.request'});
  const apply=(ready,extra={})=>send({type:'bridge.lora',workflow:ready.workflow,nonce:ready.nonce,items:[item],mode:'append',...extra});
  return Object.assign(h,{ctx,state,send,request,apply,field,frame,el,controls});
}
test('append, independent edits, undo, replace, no implicit API',()=>{
  const h=harness(), ready=h.request();assert.equal(ready.type,'bridge.lora.ready');assert.match(ready.nonce,/^[a-f0-9]{32}$/);
  assert.equal(h.apply(ready).ok,true);assert.equal(h.clicks,1);
  assert.deepEqual(structuredClone(h.ctx.collectParams()),{positive:'sky',negative:'fog',seed:'18446744073709551615',weights:[...h.field.default_items,item]});
  h.controls['[data-role=strength]'].oninput({target:{value:'0'}});
  h.controls['[data-role=clipStrength]'].oninput({target:{value:'-0.3'}});
  assert.equal(h.ctx.collectParams().weights[0].clipStrength,-0.3);assert.equal(h.ctx.collectParams().weights[0].strength,0);
  assert.equal(h.apply(ready).ok,false);h.el('#undoDraft').onclick();assert.equal(h.state.loraDirty,false);
  assert.equal(h.ctx.collectParams().weights,undefined);assert.equal(h.state.loraStack[0].strength,1);
  assert.equal(h.apply(h.request(),{mode:'replace'}).ok,true);assert.deepEqual(structuredClone(h.state.loraStack),[item]);
});
test('only active same-origin hub document can request',()=>{
  const h=harness(), msg={type:'bridge.lora.request'};
  h.send(msg,{origin:'https://other.invalid'});h.send(msg,{source:{}});h.panel='style';h.send(msg);
  h.panel='lora_hub';h.el('#panelHost').hidden=true;h.send(msg);h.el('#panelHost').hidden=false;
  h.frame.contentDocument.URL=origin+'/plugin/style/';h.send(msg);assert.equal(h.replies.length,0);
});
test('navigation, reload, selection, expiry and workflow invalidate ticket',()=>{
  for(const mutate of [h=>h.generation++,h=>h.now+=31000,h=>h.frame.contentDocument={URL:origin+path},
    h=>vm.runInContext('selection++',h.ctx),h=>h.state.wf='other',h=>h.state.loading=true]){
    const h=harness(), ready=h.request();mutate(h);assert.equal(h.apply(ready).ok,false);assert.equal(h.clicks,0);
  }
});
test('invalid group consumes ticket but changes nothing',()=>{
  for(const bad of [{strength:NaN},{clipStrength:Infinity},{active:1},{url:'bad'},
    ...['/a','../a','x/../a','C'+':/a','a//b','a./b','CON','bad\\name','a\x00b'].map(name=>({name:name+'.safetensors'}))]){
    const h=harness(), ready=h.request();assert.equal(h.apply(ready,{items:[item,{...item,...bad}]}).ok,false);
    assert.equal(h.apply(ready).ok,false);assert.equal(h.state.loraDirty,false);assert.equal(h.clicks,0);assert.equal(h.el('#undoDraft').disabled,true);
  }
});
test('missing, duplicate or unsupported mapping refuses handshake',()=>{
  for(const fields of [f=>[],f=>[f,{...f,key:'more'}],f=>[{...f,input:'other'}],f=>[{...f,lora_draft_error:'missing'}]]){
    const h=harness();h.state.detail.fields=fields(h.field);assert.ok(h.request().error);assert.equal(h.state.loraDirty,false);
  }
});
function triggerHarness(){
  const h=harness(),{ctx,state,el}=h;
  ctx.document.addEventListener=()=>{};
  ctx.document.querySelectorAll=()=>[];
  el('#tab-gen').addEventListener=()=>{};
  ctx.clearTimeout=()=>{};
  ctx.drafts=new Map();
  ctx.window=ctx;
  ctx.addEventListener=()=>{};
  vm.runInContext(readFileSync(join(__dirname,'..','web','static','studio-edits.js'),'utf8'),ctx);
  ctx.StudioEdits.enter({},'demo');
  return {...h,edits:ctx.StudioEdits};
}
test('shared trigger ownership, per-word state, prompt preview and wire format',()=>{
  const {state,edits,ctx,el}=triggerHarness();
  const first=state.loraStack[0],second={...item,active:true};
  state.loraStack.push(second);state.loraDirty=true;
  edits.seed(first,['blue_hair，Sky',' SHARED ', 'shared'],true);
  edits.seed(second,'shared, forest',true);
  first.trigger.disabled=['blue_hair'];
  edits.render();
  assert.equal(el('#triggerPreview').textContent,'提交时追加 · SHARED, forest');
  for(let i=0;i<3;i++){
    const params=structuredClone(ctx.collectParams());
    assert.deepEqual(params.__studio_words,['Sky','SHARED','forest']);
    assert.equal(params.positive,'sky');
    assert.ok(!params.weights.some(x=>'trigger' in x));
  }
  first.active=false;
  assert.deepEqual([...ctx.collectParams().__studio_words],['shared','forest']);
  state.loraStack.pop();
  assert.equal(ctx.collectParams().__studio_words,undefined);
  assert.equal(el('#positive').value,'sky');
  assert.throws(()=>ctx.checkedLoraStack([{...item,trigger:first.trigger}],true));
});
test('per-stack trigger snapshots survive group switches and skip hidden variants',()=>{
  const {state,ctx,edits,field}=triggerHarness();
  const other={...field,key:'other',node:'4'};
  state.detail.fields.push(other);ctx.renderLoraMini(state.detail);
  edits.seed(state.loraStack[0],'first',true);
  ctx.activateLoraField('other',state.detail);
  edits.seed(state.loraStack[0],'second',true);
  assert.deepEqual([...ctx.collectParams().__studio_words],['first','second']);
  const saved=ctx.draft();
  other.variants=['elsewhere'];ctx.refreshLoraForVariant(state.detail);
  assert.deepEqual([...ctx.collectParams().__studio_words],['first']);
  delete other.variants;
  ctx.applyDraft(saved);
  assert.deepEqual([...ctx.collectParams().__studio_words],['first','second']);
  assert.equal(state.loraActiveKey,'other');
});
test('late trigger result cannot repopulate a removed row',async()=>{
  const {ctx,state,edits}=triggerHarness();
  let finish;
  ctx.studio=()=>new Promise(resolve=>finish=resolve);
  state.autoTriggers=true;edits.render();
  assert.throws(()=>ctx.collectParams(),/同步中/);
  const old=state.loraStack.pop();
  finish({items:[{words:['old']} ]});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(old.trigger,undefined);
  assert.equal(ctx.collectParams().__studio_words,undefined);
});
