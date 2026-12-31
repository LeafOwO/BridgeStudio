const test = require('node:test');
const assert = require('node:assert/strict');
const {decode,encode,resize} = require('../plugins/toolflow/static/layout.js');
const {review} = require('../plugins/toolflow/static/creative.js');
const {assignmentOrder,uploadRows} = require('../plugins/toolflow/static/references.js');
const scene = require('../plugins/toolflow/static/previz.js');

function receiptFixture() {
  const nodes = {}, sent = [], storage = new Map();
  const noop = () => {};
  const element = () => ({dataset:{}, classList:{add:noop}, selectedOptions:[], append:noop,
    replaceWith:noop, addEventListener:noop, setAttribute:noop, replaceChildren:noop});
  const document = {createElement:element, getElementById:id => nodes[id] ||= element()};
  const sessionStorage = {getItem:key => storage.get(key), setItem:(k,v) => storage.set(k,v),
    removeItem:key => storage.delete(key)};
  const fixture = {version:'v1', revision:1, bindings:{}, layout:{fields:[]}, notes:[], fields:[
    {key:'1.seed',type:'seed',default:'4321'}, {key:'1.seed.action',type:'text',default:'increment'}
  ]};
  async function api(path, {body}) {
    const request = JSON.parse(body);
    if (request.op === 'list') return {items:[{id:'mock'}]};
    if (request.op === 'open') return {...fixture};
    sent.push(request);
    if (sent.length === 1) throw Error('connection lost');
    return {prompt_id:'task', seeds:{'1.seed':request.edits?.['1.seed'] || '4321'}};
  }
  let controls, renders = 0;
  const window = {BridgeSDK:{api, createPoller:() => ({stop:noop})}, BridgeHelp:{field:noop},
    ToolflowChat:{connect:noop}, ToolflowPreviz:{connect:noop}, ToolflowCreative:{connect:noop, snapshot:noop, loaded:noop},
    ToolflowStyles:{connect:() => ({refresh:noop, reset:noop, receive:noop})},
    ToolflowImages:{connect:api => { controls = api; }}, ToolflowReferences:{connect:() => ({update:noop})},
    WorkbenchGrid:{mount:() => { renders++; return {destroy:noop}; }}};
  const source = require('node:fs').readFileSync(require.resolve('../plugins/toolflow/static/adapter.js'), 'utf8');
  require('node:vm').runInNewContext(source, {window, document, Option:function(){}, sessionStorage,
    localStorage:sessionStorage, crypto:require('node:crypto').webcrypto, TextEncoder, btoa});
  const load = () => { window.ToolflowAdapter.activate(true); return controls.state.pending; };
  return {controls, load, sent, fixture, renders:() => renders, submit:() => nodes['ac-submit'].onclick()};
}

test('a recovered receipt advances seeds once, redraws and supplies the next submission', async () => {
  const h = receiptFixture();
  await h.load();
  await h.submit();
  await h.load();
  const before = h.renders();
  await Promise.all([h.submit(), h.submit()]);
  assert.equal(h.controls.value('1.seed'), '4322');
  assert.equal(h.renders(), before + 1);
  await h.submit();
  assert.deepEqual(h.sent.map(r => r.op), ['submit','receipt','submit']);
  assert.equal(h.sent[1].request_id, h.sent[0].request_id);
  assert.equal(h.sent[2].edits['1.seed'], '4322');
  assert.equal(h.controls.value('1.seed'), '4323');
});

test('late receipts preserve changed seeds, actions and workflow versions', async () => {
  for (const change of ['seed','action','version']) {
    const h = receiptFixture();
    await h.load();
    await h.submit();
    if (change === 'seed') h.controls.edit('1.seed','9000');
    if (change === 'action') h.controls.edit('1.seed.action','decrement');
    if (change === 'version') { h.fixture.version = 'v2'; await h.load(); }
    await h.submit();
    assert.equal(h.controls.value('1.seed'), change === 'seed' ? '9000' : '4321');
    assert.equal(h.controls.state.pendingReceipt, null);
  }
});

test('multi-select wraps from the requested image before assigning masks', () => {
  const targets = ['a','b','c','m'].map(key => ({key, role:key === 'm' ? 'mask' : 'image'}));
  const order = start => assignmentOrder(targets,start).map(t => t.key).join('');
  assert.equal(order('c'),'cabm');
  assert.equal(order('m'),'mabc');
  assert.equal(order(),'abcm');
});

test('retry reuses only successful uploads and ignores results after cancellation', async () => {
  const rows = ['a','b','c'].map(name => ({file:{name}}));
  const sent = [];
  let live = true;
  const post = async (path,{filename}) => {
    assert.equal(path,'upload');
    sent.push(filename);
    if (sent.length === 2) throw Error('offline');
    if (filename === 'c') live = false;
    return {ref:filename + '.png'};
  };
  const upload = () => uploadRows(rows,()=>live,async f=>f.name,post,()=>{});
  await assert.rejects(upload(),/offline/);
  await upload();
  assert.deepEqual(sent,['a','b','b','c']);
  assert.deepEqual(rows.map(row=>row.ref),['a.png','b.png',undefined]);
});

const moss = {kind:'moss',key:'raw'};
const kj = {kind:'kj',key:'raw',width:'w',height:'h',prompt:'body'};
const core = {...kj,kind:'core',characters:'people'};
const read = (rows,params={}) => key => ({raw:JSON.stringify(rows),w:1000,h:500,...params})[key];

test('preview routes every matching control, respects changed model and excludes masks and inactive inputs', () => {
  const slot = (key,name,extra) => ({key,label:key,role:'image',controls:[{name,...extra}]});
  const images = [slot('one','depth'),slot('two','normal',{key:'model'}),slot('line','lineart'),
    slot('source','depth',{preprocessor:'DepthAnythingPreprocessor'}),slot('hidden','normal'),
    slot('pose','openpose'),{key:'mask',label:'mask',role:'mask'},slot('normal','normal_map')];
  const fields = images.filter(s=>s.key!=='hidden').map(s=>({key:s.key,type:'image'}));
  const out = scene.destinations({},fields,{images},read([],{model:'depth_v3'}),'test');
  assert.deepEqual(out.depth.map(s=>s.key),['one','two']);
  assert.deepEqual(out.lineart.map(s=>s.key),['line']);
  assert.deepEqual(out.normal.map(s=>s.key),['normal']);
  assert.deepEqual(out.standard.map(s=>s.key),['source']);
  assert.match(out.standard[0].label,/预处理/);
});

test('MOSS prompt and native layout use distinct coordinates, and optional size changes are paired', () => {
  const layout = {width:1024,height:512,summary:{caption:'city'},
    items:[{label:'text',caption:'title',bbox:[256,64,768,192],text:'DAWN'}]};
  const value = read({width:512,height:1024,items:[]},{w:512,h:1024});
  const spec = {kind:'prompt',key:'positive'};
  const raw = scene.layoutEdits(spec,value,layout,false,{width:'w',height:'h'});
  const prompt = JSON.parse(raw.positive);
  assert.equal(prompt.bbox_coord_space,'abs_centralized');
  assert.deepEqual(prompt.items[0].bbox,[-384,-128,-128,128]);
  assert.equal(prompt.items[0].text,'DAWN');
  const resized = scene.layoutEdits(moss,value,layout,false,null,true);
  assert.equal(resized.use_layout,true);
  assert.deepEqual(JSON.parse(resized.raw).items[0].bbox,[128,128,384,384]);
  const direct = scene.layoutEdits(moss,value,layout,true);
  assert.deepEqual(JSON.parse(direct.raw).items[0].bbox,[256,64,768,192]);
  assert.throws(()=>scene.layoutEdits(spec,read([],{quality_prefix:'prefix'}),layout,true),/质量前缀/);
  const fields = new Map([['w',{type:'int',max:1536}],['h',{type:'int',max:1024}]]);
  const size = {width:'w',height:'h'};
  assert.deepEqual(scene.sizeEdits(size,fields,1024,512),{w:1024,h:512});
  assert.throws(()=>scene.sizeEdits(size,fields,1024,2048),/画幅/);
  const selector = {ratio:'ratio',megapixels:'mp'};
  const choices = new Map([['ratio',{input:'aspect_ratio',options:['21:9 (Ultrawide)','2:3 (Portrait Photo)']}],
    ['mp',{type:'float',min:0.1,max:16}]]);
  assert.deepEqual(scene.sizeEdits(selector,choices,1024,1536),{ratio:'2:3 (Portrait Photo)',mp:1.5});
  assert.equal(scene.sizeEdits(selector,choices,1344,576).ratio,'21:9 (Ultrawide)');
  assert.throws(()=>scene.sizeEdits(selector,choices,1024,1024),/画幅/);
  const portrait = read({width:512,height:512,items:[]},{ratio:'2:3 (Portrait Photo)',mp:1.5});
  const unchanged = JSON.parse(scene.layoutEdits(spec,portrait,layout,false,selector).positive);
  assert.deepEqual([unchanged.width,unchanged.height],[1024,1536]);
  const enabled = JSON.parse(scene.layoutEdits(moss,portrait,layout,false,selector,true).raw);
  assert.deepEqual([enabled.width,enabled.height],[1024,1536]);
});

test('K2 does not receive MOSS JSON, and changing the camera replaces the previous camera line', () => {
  const fields = [{key:'positive',type:'textarea'},{key:'use_layout',type:'bool'}];
  const target = {variant:'mode',prompt_slot:'positive'};
  for (const variant of ['dual','k2','moss']) {
    const out=scene.destinations(target,fields,{},read([],{mode:variant}),'mimi_moss_k2_native');
    assert.equal(out.layout.length, variant==='moss'?1:0);
  }
  const first = scene.withCamera('base','[Camera & Perspective Reference] Projection: first');
  assert.equal(scene.withCamera(first,'second'),'base\nsecond');
});

test('absolute editor scales non-square canvases and keeps caption, dialogue and extensions', () => {
  const state = {width:1024,height:512,summary:{caption:'scene',canvas:'single'},extra:9,
    items:[{id:'a',label:'text',caption:'sign',text:'hi',tags:['one'],bbox:[128,128,384,256]}]};
  const model = decode(moss,read({moss_draft_skeleton:state,other:1}));
  resize(model,512,1024);
  assert.deepEqual(JSON.parse(encode(moss,model).raw),{other:1,moss_draft_skeleton:{version:1,...state,
    width:512,height:1024,items:[{...state.items[0],bbox:[64,256,192,512]}]}});
  assert.deepEqual(state.items[0].bbox,[128,128,384,256]);
});

test('KJ fractions round-trip alongside non-spatial items and independent prompt', () => {
  const rows = [{nobbox:true,desc:'keep'},{type:'obj',x:.1,y:.2,w:.2,h:.4,desc:'box',tags:'one'},
    {nobbox:true,desc:'end'}];
  const model = decode(kj,read(rows,{body:'scene'}));
  assert.deepEqual(model.boxes[0],{index:1,x:100,y:100,w:200,h:200,label:'object',caption:'box',text:''});
  model.boxes[0].x = 400;
  resize(model,500,1000);
  const edits = encode(kj,model);
  assert.deepEqual(JSON.parse(edits.raw),[rows[0],{...rows[1],x:.4},rows[2]]);
  assert.equal(edits.body,undefined);
  model.boxes.length = 0;
  assert.deepEqual(JSON.parse(encode(kj,model).raw),[rows[0],rows[2]]);
});

test('core pixel dimensions and one-based character positions follow deletion', () => {
  const row = {x:100,y:100,width:200,height:100,metadata:{type:'obj',desc:'keep',palette:['#abcdff']}};
  const model = decode(core,read([row,{...row,x:500}],{people:'2'}));
  model.boxes.shift();
  resize(model,2000,250);
  const edits = encode(core,model);
  assert.equal(edits.people,'1');
  assert.deepEqual(JSON.parse(edits.raw),[{...row,x:1000,y:50,width:400,height:50}]);
  assert.equal(edits.w,2000);
  assert.equal(edits.h,250);
});

test('empty canvas supports first region and malformed layouts stay untouched', () => {
  const model = decode(moss,()=>'');
  assert.throws(()=>encode(moss,model),/至少/);
  model.boxes.push({label:'object',caption:'box',x:0,y:0,w:100,h:120});
  assert.deepEqual(JSON.parse(encode(moss,model).raw).items[0].bbox,[0,0,100,120]);
  assert.throws(()=>decode(moss,()=>'{'),/解析/);
  assert.throws(()=>decode(moss,read({bbox_format:'yxyx',items:[]})),/xyxy/);
  assert.throws(()=>decode(kj,read([{x:.9,y:0,w:.2,h:.2}])),/越界/);
  assert.throws(()=>decode(core,read([],{w:0})),/画布/);
});

test('creative center regions use centered yxyx and fit the target grid after explicit selection', () => {
  const fields = [{key:'raw',type:'textarea'}];
  const current = {kind:'generic',fields,input_tools:[{variant:null,layouts:[{...core,node:'3'}]}]};
  const layout = {width:1024,height:512,items:[{label:'character',caption:'one',bbox:[-128,-256,128,256]}]};
  const {changes} = review(current,fields,read([]),{layout});
  assert.equal(changes[0].checked,false);
  const edits = changes[0].edits;
  assert.deepEqual(JSON.parse(edits.raw),[{x:250,y:125,width:500,height:250,metadata:{type:'obj',desc:'one'}}]);
  assert.equal(edits.people,'1');
});
