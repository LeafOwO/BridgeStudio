const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {groupsOf, plan} = require('../plugins/toolflow/static/image-review.js');

const text = key => ({key, type:'textarea'});
const slot = key => ({key, type:'slot'});
const manager = key => ({key, type:'loras'});
const batch = {key:'batch', type:'int', input:'batch_size', min:1, max:8};
const mimi = {kind:'mimi', fields:[
  ...['76.value','293.value','26.text','454.text'].map(text), slot('MB'), slot('KB'),
  ...['on305','on467','on475','on474','use_layout','save302','compare'].map(key => ({key, type:'bool'})),
  {...batch, key:'22.batch_size'}
]};
function meta() {
  const groups = groupsOf({groups:[
    {stage:'moss', loras:[{name:'A', model_weight:0, clip_weight:-0.25}, {name:'B', active:false}]},
    {stage:'krea', loras:[{name:'C', model_weight:0.5}]}
  ]});
  return {groups, positive:'clouds <lora:A:0>', negative:'blur'};
}

test('one image replaces both MIMI stacks and disables additive prompt paths without mutating the source', () => {
  const data = meta();
  const {edits, stacks} = plan(mimi, mimi.fields, '双采', data, 'single');
  assert.equal(edits['76.value'], 'clouds');
  assert.equal(edits['293.value'], '');
  assert.equal(edits['26.text'], 'blur');
  assert.equal(edits['454.text'], 'blur');
  for (const key of ['on305','on467','on475','on474','use_layout','save302','compare']) assert.equal(edits[key], false);
  assert.deepEqual([edits.bus, edits.m, edits.k, edits['22.batch_size']], ['分侧','B','B',1]);
  assert.deepEqual(stacks.map(row => row.field.key), ['MB','KB']);
  assert.deepEqual(stacks[0].rows[0], {name:'A', strength:0, clipStrength:-0.25, active:true});
  assert.equal(stacks[0].rows[1].active, false);
  assert.equal(stacks[1].rows[0].clipStrength, 0.5);
  assert.deepEqual(data, meta());
  data.groups[1].target = 'skip';
  assert.equal(plan(mimi, mimi.fields, '双采', data, 'single').edits.k, '底模');
});

test('prompt only, style only, disabled groups and incompatible branches have separate outcomes', () => {
  const data = meta();
  data.groups.pop();
  const apply = (mode, action) => plan(mimi, mimi.fields, mode, data, action);
  const prompts = apply('双采', 'prompts');
  assert.equal(prompts.edits.bus, undefined);
  assert.deepEqual(prompts.stacks, []);
  const styles = apply('双采', 'styles');
  assert.equal(styles.edits['76.value'], undefined);
  assert.equal(styles.edits.m, 'B');
  assert.equal(styles.edits.k, '底模');
  assert.throws(() => apply('K2 单采','single'), /当前采样模式/);
  data.groups[0].target = 'k';
  assert.equal(apply('K2 单采','single').stacks[0].field.key, 'KB');
  data.groups[0].target = 'skip';
  assert.throws(() => apply('双采','styles'), /画风组/);
  data.groups = [];
  const clean = apply('双采', 'single');
  assert.deepEqual([clean.edits.m, clean.edits.k], ['底模','底模']);
});

test('generic control honors the prompt slot and active variant, replaces unused stacks and rejects unsafe mappings', () => {
  const fields = [text('custom'), text('positive'), text('negative'), manager('a'), manager('b'), batch];
  const current = {kind:'generic', prompt_slot:'custom', fields:[...fields, manager('inactive')]};
  const data = meta();
  data.groups.pop();
  const {edits, stacks} = plan(current, fields, null, data, 'single');
  assert.deepEqual({...edits}, {custom:'clouds', negative:'blur', batch:1});
  assert.deepEqual(stacks.map(item => item.field.key), ['a','b']);
  assert.deepEqual(stacks[1].rows, []);
  assert.throws(() => plan(current, fields.slice(0, 3), null, data, 'single'), /管理器/);
  assert.throws(() => plan(current, fields.slice(0, 4), null, meta(), 'single'), /组数/);
  assert.throws(() => plan(current, fields.slice(2), null, data, 'single'), /主提示词/);
  assert.throws(() => plan(current, [...fields, {...batch, min:2}], null, data, 'single'), /批量/);
});

test('explicit parameter matching preserves 64-bit seeds, selects the first pass, and respects input limits', () => {
  const fields = [
    {key:'first', type:'seed', input:'noise_seed'},
    {key:'first.action', type:'select', options:['fixed','randomize']},
    {key:'second', type:'seed', input:'seed'},
    {key:'cfg', type:'float', min:0, max:10, step:0.1},
    {key:'stepCount', type:'int', input:'steps', max:50},
    {key:'scheduler', type:'select', options:['karras']},
    {key:'sampler_name', type:'select', options:['euler']},
    {key:'width', type:'int', min:32, step:8},
    {key:'height', type:'int', min:32, step:8}
  ];
  const sampler = {seed_text:'18446744073709551615', seed:18446744073709551615, cfg:4.25, steps:60,
    sampler:'Euler', scheduler:'unsupported'};
  const {edits} = plan({fields}, fields, null, {size:[513,768], sampler}, 'parameters');
  assert.deepEqual({...edits}, {first:sampler.seed_text, 'first.action':'fixed', cfg:4.25, sampler_name:'euler', height:768});
  assert.throws(() => plan({fields}, fields, null, {sampler:{seed:sampler.seed}}, 'parameters'), /没有匹配/);
});

test('host routes actual image files from the shell or a same-origin panel, after specialized drops', () => {
  const events = [];
  const location = {origin:'https://studio.test'};
  let panel = '';
  function makeDoc(id) {
    const doc = {URL:location.origin + '/plugin/' + id + '/', documentElement:{dataset:{bridgePanel:id}},
      addEventListener() {}, querySelectorAll() { return []; }};
    doc.defaultView = {addEventListener(type, fn) { this[type] = fn; }};
    return doc;
  }
  const document = makeDoc('host'), window = document.defaultView;
  const nested = makeDoc('sample');
  nested.defaultView.top = window;
  const frame = {contentDocument:nested, dataset:{panelUrl:'/plugin/toolflow/'},
    contentWindow:{postMessage(data, origin) { events.push([data.type, data.files[0], origin]); }}};
  document.getElementById = id => id === 'panelFrame' ? frame : {classList:{contains:() => false}};
  window.agentBridgePanels = {current:() => panel, openTab(id) { events.push(id); return true; }};
  window.openGalleryFiles = files => events.push(files[0]);
  const code = fs.readFileSync(path.join(__dirname, '../web/static/image-drop.js'), 'utf8');
  const sendToPanel = (id, ready, message) => events.push([id,ready,message.target,message.file]);
  vm.runInNewContext(code, {document, window, location, URL, sendToPanel, toast:text => events.push(text)});
  window.StudioImageDrop.installPanel(frame);
  const file = {name:'test.png', type:'image/png'};
  const drop = {target:{}, preventDefault(){}, dataTransfer:{files:[file]}};
  window.drop({...drop, defaultPrevented:true});
  window.drop({...drop, dataTransfer:{files:[{name:'file.json'}]}});
  assert.equal(events.length, 0);
  window.drop(drop);
  panel = 'sample';
  nested.defaultView.drop(drop);
  assert.deepEqual(events, ['gal',file,'gal',file]);
  panel = 'toolflow';
  window.drop(drop);
  assert.match(events.at(-1), /加载中/);
  frame.contentDocument = makeDoc('toolflow');
  window.drop(drop);
  assert.deepEqual(events.at(-1), ['bridge.workflow.images', file, location.origin]);

  window.agentBridgePanels.localAdmin = () => true;
  window.agentBridgePanels.list = () => [{id:'intake'}, {id:'lora_hub'}];
  const model = {name:'ink.SAFETENSORS'};
  for (const view of [window, nested.defaultView]) {
    view.drop({...drop, dataTransfer:{files:[model]}});
    assert.deepEqual(events.at(-1), ['lora_hub','installDialog',undefined,model]);
  }
  window.drop({...drop, dataTransfer:{files:[model, file]}});
  assert.match(events.at(-1), /一个 LoRA/);
  window.importStudioWorkflow = json => events.push(json);
  const json = {name:'test.JSON'};
  nested.defaultView.drop({...drop, dataTransfer:{files:[json]}});
  assert.equal(events.at(-1), json);
  const buttons = new Map();
  document.body = {append() {}};
  document.createElement = () => ({setAttribute(){}, close(){}, showModal(){},
    append(node){ buttons.set(node.textContent,node); }});
  for (const [label,kind] of [['导入提示词库','prompt'], ['导入画风库','style']]) {
    window.drop(drop);
    assert.ok(buttons.has('导入图片内的工作流'));
    buttons.get(label).onclick();
    assert.deepEqual(events.at(-1), ['intake','dropzone',kind,file]);
  }
});
