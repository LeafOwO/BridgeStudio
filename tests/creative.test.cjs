const test=require('node:test'),assert=require('node:assert/strict');
const m=require('../plugins/creative_studio/static/model.js');
const {directory}=require('../web/static/workspaces.js');
test('bounded scene fields',()=>{
  for(const key of ['text','shot','dialogue']){
    for(const v of ['x'.repeat(32001),'a\0b',{}])assert.throws(()=>m.sceneText({[key]:v}));
  }
});
test('late attachments are scoped to the originating chat',async()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  let finish,chat={};
  const S={s:{}},ctx={S,window:{addEventListener(){}},conversation:()=>chat,assistant(){}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../plugins/creative_studio/static/library.js'),'utf8'),ctx);
  const pending=ctx.attachFile({type:'text/plain',name:'sample',text:()=>new Promise(done=>finish=done)});
  chat={};finish('private');await pending;assert.equal(S.attachment,undefined);
});
test('grouped navigation keeps plugins independent',()=>{
  const src=['creative_studio','previz','gen','workflow','toolflow','lora','lora_hub','sample_extension'].map(key=>({key,title:key}));
  const result=directory(src);
  assert.deepEqual(result.map(g=>g.title),['创作','工作流','模型','更多']);
  assert.deepEqual(result[0].list.map(x=>x.key),['creative_studio','gen']);
  assert.equal(directory(src,'构图')[0].list[0].key,'previz');
  assert.equal(directory(src.slice(1))[0].list.some(x=>x.key==='previz'),true);
});
test('checked proposals and scenes stay independent when duplicating',()=>{
  const src=m.page();src.pending=[{text:'draft'}];src.scene={scene:{yaw:18}};
  const copy=m.duplicate(src);copy.scene.scene.yaw=24;
  assert.equal(copy.pending,undefined);assert.equal(src.scene.scene.yaw,18);
});
test('layout coordinates and text',()=>{
  const p=m.page();p.boxes=[{...m.rect(64/1024,160/1536,384/1024,640/1536),label:'text',text:'雨'}];
  const j=m.layout(m.series('a'),p);assert.deepEqual(j.items[0].bbox,[-608,-448,32,-64]);
  assert.equal(j.items[0].text,'雨');
  assert.equal(m.importLayout(j,p).boxes[0].x,64/1024);
});
test('previz absolute coordinates only converted once',()=>{
  const pg=m.page();
  Object.assign(pg,m.importLayout({moss_draft_skeleton:{width:1024,height:1536,items:[{bbox:[64,160,448,800]}]}},pg));
  assert.deepEqual(m.layout({},pg).items[0].bbox,[-608,-448,32,-64]);
});
test('locked and stale changes fail closed',()=>{
  const p=m.page(),x=p.sections[0],proposal={section:x.id,original:'',text:'a'};
  x.locked=true;assert.throws(()=>m.apply(p,proposal));x.locked=false;m.apply(p,proposal);
  assert.throws(()=>m.apply(p,proposal));assert.equal(x.text,'a');
});
test('translations excluded from positive',()=>{
  const p=m.page();p.sections=m.splitSections('【人】traveler\n【景】station');p.sections[0].translation='旅客';
  assert.equal(m.positive({style:'ink'},p),'ink\ntraveler\nstation');
});
test('duplicate page has independent ids',()=>{
  const p=m.page(),p2=m.duplicate(p);
  assert.notEqual(p.id,p2.id);assert.notEqual(p.sections[0].id,p2.sections[0].id);
});
test('Penna wardrobe and archive',()=>{
  const r=m.penna([{Name:'test',Clothing:'coat','Clothing-2':'jacket'},{kind:'prompt',text:'abc'}]);
  assert.equal(r.characters[0].clothes.length,2);assert.equal(r.projects[0].pages[0].sections[0].text,'abc');
});
test('Penna manga tree',()=>{
  const src={pages:[{root:{axis:'x',ratio:0.4,first:{panel:'a'},second:{panel:'b'}},panels:[{id:'a',action:'wave'}]}]};
  const pg=m.penna([{kind:'manga',text:JSON.stringify(src)}]).projects[0].pages[0];
  assert.equal(pg.panels[0].w,.4);assert.equal(pg.panels[0].text,'wave');
});
