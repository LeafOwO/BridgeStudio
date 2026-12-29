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
test('prompt-craft reference trace is visible and stays bounded',()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const ctx={};vm.runInNewContext(fs.readFileSync(require.resolve('../plugins/creative_studio/static/assistant.js'),'utf8'),ctx);
  const summary={},pre={},container={hidden:true,querySelector:s=>s==='summary'?summary:pre};
  ctx.updateTrace(container,{refs:['director-core.md','moss-layout.md']});
  assert.equal(container.hidden,false);
  assert.match(summary.textContent,/参考卡 2 张/);
  assert.match(pre.textContent,/prompt-craft · moss-layout\.md/);
  const none={hidden:true,querySelector:s=>s==='summary'?{textContent:''}:{textContent:''}};
  ctx.updateTrace(none,{refs:[]});
  assert.equal(none.hidden,true);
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
test('spatial captions are opt-in, repeatable and follow canvas order',()=>{
  const p=m.page(),s={style:'rain'};
  const back={...m.rect(.1,.1,.6,.8),text:'girl',label:'character'};
  const front={...m.rect(.1,.1,.15,.2),label:'text',dialogue:'雨'};
  p.boxes=[back,{...m.rect(),hidden:true},front,m.rect(1.1,0,.2,.3)];
  const plain=m.layout(s,p);
  assert.equal(plain.items.length,2);
  assert.equal(plain.items[0].caption,'girl');
  p.autoSpatial=true;
  const before=structuredClone(p),j=m.layout(s,p);
  assert.equal(j.summary.caption,'rain\nRegion 3 covers Region 1 (upper left)');
  assert.match(j.items[0].caption,/^girl\nRegion 1: center, 48% of frame, frame-filling full shot, 80% of frame height, upper left covered by Region 3$/);
  assert.match(j.items[1].caption,/covers Region 1/);
  assert.equal(j.items[1].text,'雨');
  assert.deepEqual(m.layout(s,p),j);
  assert.deepEqual(p,before);
  p.boxes=[front,back];
  assert.equal(m.layout(s,p).summary.caption,'rain\nRegion 2 covers Region 1 (entire area)');
});
test('shot thresholds, manual framing, cropping and approximate intersections',()=>{
  for(const [h,shot] of [[.29,'long shot'],[.30,'full shot'],[.69,'full shot'],[.70,'frame-filling full shot']]){
    const {regions}=m.spatialNotes([{...m.rect(.3,.1,.3,h),label:'character'}]);
    assert.ok(regions[0].notes.includes(shot));
  }
  const ellipse={...m.rect(.25,.4,.5,.6),shape:'ellipse',label:'character'};
  const p={...m.page(),autoSpatial:true,boxes:[m.rect(),ellipse]};
  const j=m.layout({},p);
  assert.match(j.items[1].caption,/medium or close shot, 60% of frame height, cropped at bottom edge/);
  assert.match(j.summary.caption,/overlaps Region 1 .*bounding boxes/);
  ellipse.shot='close-up';
  assert.doesNotMatch(m.layout({},p).items[1].caption,/medium or close shot/);
});
test('touches and small overlaps stay quiet, dense descriptions are bounded',()=>{
  for(const x of [.4,.38])assert.deepEqual(m.spatialNotes([m.rect(0,0,.4,.5),m.rect(x,0,.4,.5)]).summary,[]);
  const dense=m.spatialNotes(Array.from({length:250},()=>m.rect()));
  assert.equal(dense.limited,true);
  assert.equal(dense.summary.length,64);
});
test('tagging resizes large images as PNG and keeps the chat preview separate',async()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  let closed=0;
  const calls=[],img={width:5000,height:2500,close(){closed++;}};
  let white=0;
  const ctx={window:{addEventListener(){}},createImageBitmap:async()=>img,
    el:()=>({getContext:()=>({drawImage(){},fillRect(){white++;}}),toDataURL(type){
      calls.push([type,this.width,this.height]);
      return 'data:'+type+';base64,'+(this.width>1536?'a'.repeat(6000000):'ok');
    }})};
  vm.runInNewContext(fs.readFileSync(require.resolve('../plugins/creative_studio/static/library.js'),'utf8'),ctx);
  assert.equal(await ctx.tagImage({}),'data:image/png;base64,ok');
  assert.equal(white,0);
  assert.equal(await ctx.previewImage({}),'data:image/jpeg;base64,ok');
  assert.equal(white,1);
  assert.deepEqual(calls,[['image/png',2048,1024],['image/png',1536,768],['image/jpeg',1536,768]]);
  assert.equal(closed,2);
});
const replies=require('../plugins/creative_studio/static/replies.js');
test('JSON draft parser respects quotes, escaped strings and markdown wrappers',()=>{
  const rows=[{index:0,text:'sky "}" [rain]'}];
  const raw='以下是改稿\n\x60\x60\x60json\n'+JSON.stringify(rows)+'\n\x60\x60\x60\n结束';
  assert.deepEqual(replies.json(raw),rows);
  assert.deepEqual(replies.json('<draft>'+raw+'</draft>'),rows);
  assert.deepEqual(replies.json('前言 [注] '+JSON.stringify(rows)+' 后记'),rows);
  for(const bad of ['plain','<draft>[1]', '[1,2'])assert.throws(()=>replies.json(bad));
});
test('section review filters locked and unselected changes',()=>{
  const base=[{id:'a',locked:true},{id:'b'},{id:'c'}];
  const raw=JSON.stringify({edits:base.map((x,index)=>({index,text:x.id}))});
  assert.deepEqual(replies.edits(raw,base,['a','c']),[{x:base[2],text:'c'}]);
  assert.throws(()=>replies.edits('[{"index":3,"text":"bad"}]',base));
});
test('last complete options only, bounded choices and groups',()=>{
  const parse=replies.options;
  assert.equal(parse('前言<options>海边'),null);
  assert.equal(parse('<options>a</options><options multi>b'),null);
  const items=Array.from({length:30},(_,i)=>'- 镜头'+i).join('\n');
  const single=parse('选一个<options>'+items+'</options>尾声');
  assert.equal(single.prose,'选一个尾声');
  assert.equal(single.groups[0].items.length,7);
  assert.equal(single.groups[0].items.at(-1),'让 AI 决定');
  assert.equal(parse('<options>1. 你定</options>').groups[0].items.length,1);
  assert.equal(parse('<options multi>'+items+'</options>').groups[0].items.length,12);
  assert.equal(parse('<options sections>fake</options>').mode,'sections');
  const form=parse('<options form>\n'+('# 光影\n'+items+'\n').repeat(10)+'</options>');
  assert.equal(form.groups.length,6);
  assert.equal(form.groups[0].items.length,5);
});
test('character aliases match whole English words and at most three cards',()=>{
  const actors=[{title:'Ann'},{title:'Emma',alias:'艾玛，Emilia'},{title:'星空'},{title:'旅人'},{title:'万物'}];
  assert.deepEqual(replies.actors(actors,'annual 艾玛 星空 旅人 万物'),actors.slice(1,4));
  assert.deepEqual(replies.actors(actors,'EMILIA'),[actors[1]]);
});

function previewHarness(){
  const fs=require('node:fs'),vm=require('node:vm'),buttons={},calls=[],added=[];
  const modal={open:false,close(){this.open=false;}};
  const ctx={S:{p:{sections:[]}},modal,window:{addEventListener(){}},
    BridgeSDK:{api:async(path,options)=>{
      calls.push([path,JSON.parse(options.body)]);
      if(path.endsWith('/sources'))return {pools:[{id:'local',label:'Local'}]};
      return ctx.reply();
    }},
    btn:(label,click)=>buttons[label]={click,isConnected:true},hint:()=>({setAttribute(){}}),
    area:()=>({}),row:()=>{},select:(opts,value,change)=>({value,change}),
    field:(value,title,change)=>({value,change}),
    dialog:(title,source,info,seed,actions,status,text)=>{
      modal.open=true;Object.assign(ctx,{source,seed,status,text});
    },addText:t=>added.push(t)};
  vm.runInNewContext(fs.readFileSync(require.resolve('../plugins/creative_studio/static/library.js'),'utf8'),ctx);
  return {ctx,buttons,calls,added};
}

test('preview is opt-in and appends only the confirmed draw',async()=>{
  const {ctx,buttons,calls,added}=previewHarness();
  await ctx.promptPreview();
  const draw=buttons['抽取预览'],insert=buttons['追加到本页'];
  assert.equal(calls.length,1);
  ctx.reply=()=>({text:'sky',source:'pool',seed:0});
  ctx.seed.value='0';
  await draw.click();
  assert.deepEqual(calls[1],['/api/prompt/v1/preview',{source:'pool',pool:'local',seed:0}]);
  assert.equal(ctx.text.value,'sky');
  assert.deepEqual(added,[]);
  ctx.source.value='wardrobe';ctx.source.change();
  assert.equal(insert.disabled,true);
  assert.equal(ctx.text.value,'');
  ctx.reply=()=>({text:'forest',source:'wardrobe',seed:0});
  await draw.click();
  assert.deepEqual(calls[2][1],{source:'wardrobe',seed:0});
  insert.click();insert.click();
  assert.deepEqual(added,['forest']);
});

test('preview rejects unsafe seeds, recovers on error and ignores late replies',async()=>{
  const {ctx,buttons,calls,added}=previewHarness();
  await ctx.promptPreview();
  const draw=buttons['抽取预览'],insert=buttons['追加到本页'];
  ctx.seed.value='9007199254740992';
  await draw.click();
  assert.equal(calls.length,1);
  ctx.seed.value='';
  ctx.reply=()=>{throw Error('offline');};
  await draw.click();
  assert.equal(ctx.status.textContent,'offline');
  assert.equal(draw.disabled,false);
  let finish;
  ctx.reply=()=>new Promise(resolve=>finish=resolve);
  const pending=draw.click();
  ctx.S.p={sections:[]};
  finish({text:'late'});
  await pending;
  assert.equal(insert.disabled,true);
  insert.click();
  assert.deepEqual(added,[]);
});
