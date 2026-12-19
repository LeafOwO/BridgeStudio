'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..', 'plugins');
const read = file => fs.readFileSync(path.join(root,file),'utf8');
const src = read('annotations/static/annotations.js');
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.value='';this.open=false;}
  appendChild(node){this.append(node);return node;}
  get firstChild(){return this.children[0];}
  removeChild(node){node.remove();}
  append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}}
  insertBefore(n,r){n.parent=this;this.children.splice(this.children.indexOf(r),0,n);}
  remove(){this.parent.children=this.parent.children.filter(n=>n!==this);}
  setAttribute(k,v){this.attrs[k]=v;}
  addEventListener(){}
  get all(){return [this,...this.children.flatMap(n=>n.all)];}
  showModal(){this.open=true;}
  focus(){}
  async click(){await this.onclick({stopPropagation(){},preventDefault(){}});}
}
function client(){
  const body = new Node('body'), requests=[], events=[];
  const document = {body,createElement:t=>new Node(t),querySelectorAll:q=>body.all.filter(n=>q.includes('.'+n.className))};
  const context = {document,URLSearchParams,queueMicrotask,location:{pathname:'/plugin/style/',hash:''},
    CustomEvent:class {constructor(name,d){this.name=name;this.detail=d.detail;}},dispatchEvent:e=>events.push(e),
    fetch:async (url, init)=>{
      const p=init.body?JSON.parse(init.body):null;requests.push({url,p});
      const data=url.endsWith('/query')?{items:[]}:url.endsWith('/settings')?
        {base_url:'http://127.0.0.1/v1',target:'zh',model:'mock',revision:'r1',configured:true}:
        url.endsWith('/translate')?{type:p.type,id:p.id,translation:'已译'}:p;
      return {ok:true,json:async()=>({ok:true,data})};
    }};
  vm.runInNewContext(src,context);
  return {A:context.BridgeAnnotations,context,body,requests,events};
}

test('all public entrypoints load optional, syntactically valid JS and CSS',()=>{
  for (const plugin of ['style','intake','extractor','viewer','annotations']) {
    const html=read(plugin+'/static/index.html');
    for (const ext of ['js','css']) assert.ok(html.includes('annotations.'+ext));
    for (const match of html.matchAll(/<script(?: [^>]*)?>([\s\S]*?)<\/script>/gi)) new vm.Script(match[1]);
    if(!['style','annotations'].includes(plugin)) new vm.Script(read(plugin+'/static/app.js'));
  }
});

test('compound keys, scoped links and invalid fragments',()=>{
  const {A,context}=client();
  assert.equal(A.key('库:a',12),'["库:a","12"]');
  assert.notEqual(A.key('a:b','c'),A.key('a','b:c'));
  for(const type of Object.keys(A.names)){
    const id=type==='style'?A.key('画风'):A.key('库','a/b&c#1');
    const destination=A.destination({type,id,note:'never include',text:'never include'});
    assert.ok(!destination.includes('never'));
    context.location.hash=destination.slice(destination.indexOf('#'));
    assert.equal(A.target().id,id);
  }
  context.location.hash='#annotation=%00bad';assert.equal(A.target(),undefined);
});

test('single native star uses final source bool, never writes a second favorite',async()=>{
  const {A,body,requests,events}=client(); let count=0;
  const o={type:'gallery',id:A.key('root','img.png'),title:'img.png',getFavorite:()=>false,
    onFavorite:async enabled=>{count++;assert.equal(enabled,true);return count===2;}};
  A.mount(body,o); const bar=A.mount(body,o);
  assert.equal(body.children.length,1);
  await bar.children[0].click();assert.equal(bar.children[0].textContent,'☆');
  await bar.children[0].click();assert.equal(bar.children[0].textContent,'★');
  assert.equal(events[1].name,'bridge:annotations-changed');
  assert.ok(!requests.some(r=>r.url.endsWith('/update')));
});

test('Promise text requires explicit selection, no automatic translation or item data sent',async()=>{
  const {A,body,requests}=client(); let reads=0;
  const options={type:'style',id:A.key('A'),title:'private label',getText:async()=>{reads++;return 'only/hidden';}};
  const b=A.mount(body,options);assert.equal(reads,0);
  await b.children[2].click();assert.equal(reads,1);
  const input=body.all.find(n=>n.tag==='textarea');assert.equal(input.value,'only/hidden');
  assert.ok(!requests.some(r=>r.url.endsWith('/translate')));
  input.selectionStart=0;input.selectionEnd=4;
  await body.all.find(n=>n.textContent==='翻译选文').click();
  const calls=requests.filter(r=>r.url.endsWith('/translate'));
  assert.deepEqual(calls,[{url:'/api/annotations/translate',p:{type:'style',id:'["A"]',text:'only',revision:'r1'}}]);
});

test('batch splits at 100 and deduplicates references without sending raw objects',async()=>{
  const {A,requests}=client();
  const keys=Array.from({length:211},(_,i)=>({type:'asset',id:A.key('index',i),text:'private'}));
  await A.batch([...keys,keys[0]]);
  assert.deepEqual(requests.map(r=>r.p.keys.length),[100,100,11]);
  assert.ok(!JSON.stringify(requests).includes('private'));
});

function presetPage(workflow,name) {
  const {A,context}=client();
  const select=new Node('select'), host=new Node('div'), details=new Node('details');
  const mounted=[], notices=[];
  host.replaceChildren=()=>{host.children=[];};
  select.closest=()=>details;
  select.scrollIntoView=()=>{select.scrolled=true;};
  select.focus=()=>{select.focused=true;};
  Object.defineProperty(select,'innerHTML',{set(){select.selectedIndex=0;}});
  const url=A.destination({type:'preset',id:A.key(workflow,name)});
  context.location.hash=url.slice(url.indexOf('#'));
  context.location.pathname='/';
  context.window=context;
  context.$=id=>id==='#promptPresetSel'?select:host;
  context.toast=message=>notices.push(message);
  context.esc=String;
  A.mount=(_,o)=>mounted.push(o);
  vm.runInNewContext(read('../web/static/presets-lora.js'),context);
  const load=async items=>{
    context.api=async url=>{assert.equal(url,'/api/presets?type=prompt');return {items};};
    await context.loadPresets('prompt');
  };
  return {load,select,host,details,mounted,notices,context};
}

test('stale preset [A,X] never selects or mounts [B,X], even as the only option',async()=>{
  const p=presetPage('A','X');
  await p.load([{workflow:'B',name:'X'}]);
  assert.equal(p.select.selectedIndex,-1);
  assert.equal(p.host.hidden,true);assert.equal(p.mounted.length,0);
  assert.equal(p.notices.length,1);assert.ok(!p.select.focused && !p.select.scrolled);
  assert.equal(p.details.open,false);
  p.select.selectedIndex=0;p.select.onchange();
  assert.equal(p.mounted[0].id,'["B","X"]');
});

test('preset jump uses the full key and selected row, including workflow-less presets',async()=>{
  for(const workflow of ['A','']) {
    const p=presetPage(workflow,'X');
    await p.load([{workflow:'B',name:'X'},{workflow:workflow||undefined,name:'X'}]);
    assert.equal(p.select.selectedIndex,1);assert.equal(p.notices.length,0);
    assert.ok(p.select.focused && p.select.scrolled && p.details.open);
    assert.deepEqual(p.mounted.map(o=>o.id),[JSON.stringify([workflow,'X'])]);
    p.context.api=async()=>({preset:{workflow:'B',name:'X',positive:'wrong'}});
    await assert.rejects(p.mounted[0].getText(),/预设已更新/);
  }
});

test('late preset list cannot retarget a completed jump',async()=>{
  const p=presetPage('A','X');let resolve;
  p.context.api=()=>new Promise(done=>{resolve=done;});
  const stale=p.context.loadPresets('prompt');
  await p.load([{workflow:'B',name:'X'},{workflow:'A',name:'X'}]);
  resolve({items:[{workflow:'B',name:'X'}]});await stale;
  assert.equal(p.select.selectedIndex,1);assert.deepEqual(p.mounted.map(o=>o.id),['["A","X"]']);
});

const core=require(path.join(root,'extractor/static/core.js'));
test('explicit favorite=false wins over a stale cache, missing favorite falls back by library',()=>{
  const cached=new Set([core.entryKey('A','x')]);
  const row={id:'x',library_id:'A',favorite:false};
  assert.equal(core.isFavorite(row,cached),false);
  assert.deepEqual(core.filterEntries([row],{scope:'favorites',favorites:cached}),[]);
  assert.equal(core.isFavorite({...row,favorite:true},new Set()),true);
  delete row.favorite;
  assert.equal(core.isFavorite(row,cached),true);
  assert.equal(core.isFavorite({...row,library_id:'B'},cached),false);
});

function extractorPage() {
  const {context,A,body}=client(), controls=new Map(), calls=[];
  const el=id=>{
    if(!controls.has(id)){const n=new Node('div');controls.set(id,n);body.append(n);}
    return controls.get(id);
  };
  const replies=[];
  context.window=context;context.ExtractorCore=core;context.Node=Node;
  context.document.readyState='loading';context.document.addEventListener=()=>{};
  context.document.querySelector=el;
  context.fetch=async(url,init)=>{
    if(url==='/api/annotations/query')return {ok:true,json:async()=>({ok:true,data:{items:[]}})};
    calls.push({url,body:init.body && JSON.parse(init.body)});
    return {ok:true,json:async()=>({ok:true,data:replies.shift()})};
  };
  const app=['app-core.js','app-render.js','app-actions.js','app-import.js','app-pick.js','app.js']
    .map(name=>read('extractor/static/'+name)).join('\n;\n');
  vm.runInNewContext(app+`
    renderEntries=()=>{};
    globalThis.page={S,loadEntries,extractorNote,renderPreviewHeader,saveEntry,saveSettings,toggleFavorite};
  `,context);
  const {S}=context.page;
  Object.assign(S,{mode:'plugin',base:'/api/extractor/v1/',canWrite:true,libId:'A',libIds:['A']});
  const load=async (items,reset=true)=>{
    replies.push({items,total:items.length,next_cursor:1});
    await context.page.loadEntries(reset);
  };
  return {A,el,calls,replies,load,context,...context.page};
}

test('extractor duplicate save keeps existing favorite flag and refetches filtered view when needed',async()=>{
  const p=extractorPage();
  p.context.toast=()=>{};
  await p.load([{id:'e1',library_id:'A',length:4,favorite:true}]);
  p.S.selected=p.S.entries[0];
  p.S.textCache={};
  p.el('#composeText').value='same';
  const selected=[];
  p.context.selectEntry=async id=>{ selected.push(id); };
  p.replies.push({id:'e1',library_id:'A',added:false,duplicate:true,count:1});
  await p.saveEntry();
  const row=p.S.entries.find(e=>e.id==='e1');
  assert.equal(row.favorite,true);
  assert.ok(p.S.favSet.has(core.entryKey('A','e1')));
  assert.deepEqual(selected,['e1']);
  assert.equal(p.el('#composeMsg').textContent,'已存在，已定位到 e1');
  assert.equal(p.calls.filter(c=>c.url==='/api/extractor/v1/save').length,1);

  const q=extractorPage();
  q.context.toast=()=>{};
  await q.load([{id:'e2',library_id:'A',length:4,favorite:true}]);
  q.S.scope='favorites';
  q.replies.push({favorite:false});
  q.replies.push({items:[],total:0,next_cursor:null});
  await q.toggleFavorite('e2');
  assert.equal(q.S.entries.length,0);
  const last=q.calls.at(-1);
  assert.match(last.url,/^\/api\/extractor\/v1\/entries\?/);
  assert.match(last.url,/favorite=1/);
});

test('extractor settings save sends empty text values and resets cleared numeric field',async()=>{
  const p=extractorPage();
  p.context.toast=()=>{};
  p.S.settingsWritable=true;p.S.canWrite=true;
  p.S.settings={scan_dirs:'old/path',page_size:50,default_workflow:'demo',default_aspect:'1:1',slot_profile:'default'};
  p.S.settingsKeys=[];
  const inputs=[
    {dataset:{settingKey:'scan_dirs'},type:'textarea',value:''},
    {dataset:{settingKey:'default_workflow'},type:'text',value:''},
    {dataset:{settingKey:'default_aspect'},type:'text',value:''},
    {dataset:{settingKey:'page_size'},type:'number',value:''},
  ];
  p.context.document.querySelectorAll=sel=>sel==='#settingsRows [data-setting-key]'?inputs:[];
  p.replies.push({scan_dirs:'',default_workflow:'',default_aspect:'',page_size:50,slot_profile:'default'});
  await p.saveSettings();
  const call=p.calls.find(c=>c.url==='/api/extractor/v1/settings');
  assert.deepEqual(call.body,{scan_dirs:'',default_workflow:'',default_aspect:'',page_size:null});
  assert.equal(p.S.settings.page_size,50);
  assert.equal(p.S.settings.scan_dirs,'');
  assert.equal(p.el('#settingsMsg').textContent,'已保存');

  const before=p.calls.length;
  inputs[3].value='abc';
  await p.saveSettings();
  assert.equal(p.calls.length,before);
  assert.match(p.el('#settingsMsg').textContent,/必须是数字/);
});

test('extractor refresh reconciles another page’s cancellation with list, preview and original favorite API',async()=>{
  const p=extractorPage(), row={id:'x',library_id:'A'}, other=core.entryKey('B','x');
  p.S.favSet.add(other);
  await p.load([{...row,favorite:true}]);
  const selected=p.S.selected=p.S.entries[0];
  assert.ok(p.S.favSet.has(core.entryKey('A','x')));
  await p.load([{...row,favorite:false}]);
  assert.equal(p.S.favSet.has(core.entryKey('A','x')),false);assert.ok(p.S.favSet.has(other));
  assert.equal(core.isFavorite(row,p.S.favSet),false);
  assert.equal(selected.favorite,false);assert.equal(p.extractorNote(p.S.entries[0]).getFavorite(),false);
  assert.equal(p.el('#btnFav').attrs['aria-pressed'],'false');
  const star=p.el('#prevMeta').all.find(n=>n.attrs['aria-pressed']!=null);
  assert.equal(star.attrs['aria-pressed'],'false');
  p.replies.push({favorite:true});await star.click();
  assert.deepEqual(p.calls.at(-1),{url:'/api/extractor/v1/favorite',body:{library_id:'A',entry_id:'x',on:true}});
  assert.equal(p.S.entries[0].favorite,true);assert.equal(selected.favorite,true);
  await p.load([{...row,favorite:false}],false);
  assert.equal(p.S.entries[0].favorite,false);assert.equal(selected.favorite,false);
  assert.equal(p.S.favSet.has(core.entryKey('A','x')),false);assert.ok(p.S.favSet.has(other));
});



test('gallery index routes images and videos to the shelf, keeping old library identities',()=>{
  const {A,context}=client();
  for(const file of ['新 目录/片段 #1&2+.MP4','ab.webm','folder/x.MkV','a.mov','a.mp4.png','b.mov/img.webp','ab.jpg']){
    const id=A.key('scope-A',file), url=A.destination({type:'gallery',id});
    const [base,fragment]=url.split('#');
    assert.equal(base,'/?tab=gal');
    context.location.hash='#'+fragment;
    assert.equal(A.target().id,id);
  }
  assert.ok(A.destination({type:'vault',id:A.key('scope-A','x.mov')}).startsWith('/plugin/viewer/'));
});

function videoPage(){
  const {A,context}=client(), elements=new Map(), calls=[], mounts=[];
  const make=tag=>{
    const n=new Node(tag); n.tagName=tag.toUpperCase();n.replaceChildren=()=>{n.children=[];};
    n.getClientRects=()=>[{}];n.focus=()=>{n.focused=true;};n.scrollIntoView=()=>{n.scrolled=true;};
    return n;
  };
  const $=selector=>{
    if(!elements.has(selector))elements.set(selector,make('div'));
    return elements.get(selector);
  };
  const scope='a'.repeat(24), relative='目录/第 90 项 #&+%.MOV';
  const row={scope,relative,kind:'video',name:'片段.MOV',url:'/api/image?path='+encodeURIComponent(relative),favorite:false};
  const url=new URL(A.destination({type:'gallery',id:A.key(scope,relative)}),'https://example.invalid');
  context.location=url;context.window=context;context.$=$;context.document.createElement=make;
  context.state={galOffset:0};context.URL=URL;
  context.api=async path=>{
    const query=new URL(path,url).searchParams; calls.push(query);return page.fetch(query);
  };
  A.mount=(host,opts)=>mounts.push(opts);
  const page={context,$,row,calls,mounts};
  vm.runInNewContext(read('../web/static/gallery.js'),context);
  return page;
}

test('non-first-page video uses exact file, offers controls and refresh restores pagination',async()=>{
  const p=videoPage(),{row,context,$}=p;
  const rows=Array.from({length:89},(_,i)=>({...row,relative:'other/'+i+'.MOV'}));
  rows.push(row);
  p.fetch=q=>{
    const hits=q.has('file')?rows.filter(x=>x.relative===q.get('file')):rows;
    const offset=Number(q.get('offset'));
    return {scope:row.scope,count:hits.length,items:hits.slice(offset,offset+Number(q.get('limit')))};
  };
  await context.loadGallery(true);
  assert.equal(p.calls.length,1);assert.equal(p.calls[0].get('file'),row.relative);
  assert.equal(p.calls[0].get('kind'),'video');assert.equal($('#gal').children.length,1);
  const figure=$('#gal').children[0],media=figure.children[0];
  assert.equal(media.tag,'video');assert.equal(media.src,row.url);assert.equal(media.controls,true);
  assert.ok(media.focused && figure.scrolled);assert.ok(!media.autoplay);
  assert.equal(p.mounts[0].id,JSON.stringify([row.scope,row.relative]));
  assert.equal($('#more').hidden,true);assert.ok($('#galMeta').textContent.includes(row.relative));
  await context.loadGallery(true);assert.equal(p.calls[1].has('file'),false);
  assert.equal($('#gal').children.length,24);assert.equal($('#more').hidden,false);
  await context.loadGallery(false);assert.equal(p.calls[2].get('offset'),'24');assert.equal($('#gal').children.length,48);
});

test('video jump refuses a changed root, missing file, same name elsewhere, or wrong media type',async()=>{
  for(const variant of ['root','itemScope','missing','relative','image','duplicate']){
    const p=videoPage(),{row,context,$}=p;
    const item={...row};
    if(variant==='itemScope')item.scope='other';
    if(variant==='relative')item.relative='other/'+row.relative.split('/').pop();
    if(variant==='image')item.kind='image';
    p.fetch=()=>({scope:variant==='root'?'other':row.scope,items:variant==='missing'?[]:variant==='duplicate'?[item,item]:[item]});
    await context.loadGallery(true);
    assert.equal($('#gal').children.length,0,variant);assert.equal(p.mounts.length,0,variant);
    assert.match($('#galMeta').textContent, ['root','itemScope'].includes(variant)?/输出目录/:/不存在/);
    assert.equal($('#more').disabled,false);
  }
});

test('late video lookup cannot replace a newer gallery search',async()=>{
  const p=videoPage(),{context,row,$}=p;
  let finish;
  p.fetch=()=>new Promise(done=>{finish=done;});
  const first=context.loadGallery(true);
  p.fetch=()=>({scope:row.scope,items:[],count:0});
  await context.loadGallery(true);
  finish({scope:row.scope,items:[row],count:1});await first;
  assert.equal($('#gal').children.length,0);assert.equal(p.mounts.length,0);
  assert.match($('#galMeta').textContent,/没有匹配/);
});

test('qqcollect source type is registered with scoped destination',()=>{
  const {A,context}=client();
  assert.equal(A.names.qqcollect,'群聊图库');
  const id=A.key('12345678','a'.repeat(32));
  const url=A.destination({type:'qqcollect',id,title:'never include'});
  assert.equal(url,'/plugin/qqcollect/#annotation='+encodeURIComponent(JSON.stringify({type:'qqcollect',id})));
  context.location.hash=url.slice(url.indexOf('#'));
  const parsed=A.target();
  assert.equal(parsed.type,'qqcollect');
  assert.equal(parsed.id,id);
  assert.equal(parsed.parts[0],'12345678');
  assert.equal(parsed.parts[1],'a'.repeat(32));
});
