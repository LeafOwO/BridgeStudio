const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.resolve(__dirname, '../web/static/shelf-library.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.events = {};
    this.controls = {};
    this.classList = {contains: () => true};
    this.isConnected = true;
    this.value = '';
    this.options = [];
  }
  addEventListener(k, fn) { this.events[k] = fn; }
  setAttribute(k, v) { this[k] = v; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children.flatMap(child => child.tag==='fragment' ? child.children : [child]); }
  querySelector(k) { return this.controls[k] ||= new Element(k); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  closest() { return null; }
  add(option) { this.options.push(option); this.value = option.value; }
  find(name) {
    if (this.textContent === name) return this;
    for (const child of this.children) {
      const found = child.find?.(name);
      if (found) return found;
    }
  }
}
function harness() {
  const window = new Element('window'), body = new Element('body');
  const tab = new Element('tab'), buttons = new Element('tools'), actions = new Element('actions');
  const nodes = {'#tab-gal':tab,'#shelfLibraryTools':buttons,'#shelfExtraActions':actions,main:body};
  const posts = [], messages = [], opened = [], gets = [];
  const fileInput = new Element('input');
  const record = {kind:'vault',scope:'lib-A',path:'images/one.png',size:140,mtime:7,name:'one.png'};
  const app = {record, locate:record, meta:{positive:'prompt',negative:'noise',sampler:{seed_text:'18446744073709551001',sampler:'euler'},size:[512,768]}};
  const context = {
    window, document:{body,createElement:tag=>tag==='input' ? fileInput : new Element(tag),createDocumentFragment:()=>new Element('fragment')}, $:q=>nodes[q],
    toast:s=>messages.push(s), Image:class extends Element{constructor(){super('image');}},
    URL:{createObjectURL:()=> 'blob:test',revokeObjectURL:()=>{}},URLSearchParams,
    Option:class { constructor(name,value) {this.value=value;} },
    fileToBase64:async()=> 'fixture-base64',
    api:async path=>{
      gets.push(path);
      if (path.startsWith('/api/intake/gallery?')) return {total:1,items:[record]};
      if (path.startsWith('/api/intake/locate?')) return app.locate;
      if (path==='/api/intake/libraries') return {libraries:[{id:'target',type:'prompt-json',name:'库'}]};
      throw Error('unexpected '+path);
    },
    post:async (p,data)=>{
      posts.push([p,data]);
      if (p==='/api/intake/scan') return app.meta;
      if (p==='/api/intake/import') return {results:[{ok:true}]};
      throw Error('unexpected '+p);
    }
  };
  window.MediaShelf = {open(item) {opened.push(item);window.events['shelf:detail']({detail:item});}};
  vm.runInNewContext(source,context);
  const dialog=body.children[0];
  function drop(files){tab.events.drop({dataTransfer:{files},preventDefault(){}});}
  return {dialog,tab,buttons,actions,opened,posts,gets,drop,app,messages,window,context,fileInput};
}

test('temporary drop scans only and sends bytes for import only after choosing a library and confirming',async()=>{
  const h=harness();
  h.app.meta.groups = [{loras:[{name:'Ink',weight:0.8}]}, {loras:[{name:'Brush',weight:0.5}]}];
  h.app.meta.missing_loras = ['Ink', 'Brush'];
  h.app.meta.original = {positive:'prompt <lora:A/Ink:.8>'};
  h.drop([{name:'temp.webp',size:100}]);await tick();
  assert.ok(h.actions.find('本地缺少 LoRA：Ink、Brush'));
  assert.equal(h.opened.length,1);
  const item=h.opened[0];
  assert.equal(item.auto.loras[1].name,'Brush');
  assert.equal(item.auto.original?.positive,h.app.meta.original.positive);
  assert.equal(item.external,true);assert.equal(item.source,'temporary');
  assert.equal(item.settings.seed,'18446744073709551001');
  assert.equal(item.settings.sampler_name,'euler');assert.equal(item.settings.height,768);
  assert.equal(h.posts.length,1);assert.equal(h.posts[0][0],'/api/intake/scan');
  assert.equal(h.posts[0][1].temporary,true);
  await h.actions.find('选择入库目标').onclick();
  assert.equal(h.posts.length,1);
  await h.actions.find('确认入库').onclick();
  assert.equal(h.posts[1][0],'/api/intake/import');assert.equal(h.posts[1][1].targets[0],'target');
  assert.equal(h.posts[1][1].data_b64,'fixture-base64');
});

test('direct import from the gallery shows missing LoRAs without a separate upload or scan',async()=>{
  const h=harness();
  h.context.fetch=async()=>({ok:true,blob:async()=>({})});
  h.context.post=async (path,body)=>{
    h.posts.push([path,body]);
    return {results:[{ok:true}], lora_checked:true, missing_loras:['Ink']};
  };
  h.window.MediaShelf.open({kind:'image',name:'generated.png',size:120,url:'/generated.png'});
  await h.actions.find('选择入库目标').onclick();
  await h.actions.find('确认入库').onclick();
  assert.deepEqual(h.posts.map(row=>row[0]),['/api/intake/import']);
  assert.ok(h.actions.find('本地缺少 LoRA：Ink'));
  assert.equal(h.messages.at(-1),'已导入所选库');
});

test('multi-drop is local only until clicked and rejects unsupported or oversized files',async()=>{
  const h=harness();
  h.drop([{name:'test.mov',size:1},{name:'huge.png',size:15*1024*1024}]);await tick();
  assert.equal(h.posts.length,0);assert.equal(h.messages.length,1);
  h.drop([{name:'a.png',size:100},{name:'b.jpg',size:100}]);await tick();
  assert.equal(h.posts.length,0);assert.equal(h.dialog.querySelector('.library-grid').children.length,2);
});

test('temporary shelf keeps 11 MiB images locally and only scans through 8 MiB', async () => {
  const h = harness();
  const mib = 1024 * 1024;
  const grid = h.dialog.querySelector('.library-grid');
  const status = h.dialog.querySelector('[role=status]');
  h.fileInput.files = [{name:'picked.jpg', size:11*mib}];
  h.fileInput.onchange();
  await tick();
  assert.equal(grid.children.length, 1);
  assert.equal(grid.children[0].children[0].src, 'blob:test');
  assert.match(status.textContent, /8 MiB/);
  await grid.children[0].onclick();
  h.window.openGalleryFiles([{name:'global.png', size:8*mib+1}]);
  await tick();
  assert.match(status.textContent, /8 MiB/);
  h.drop([{name:'large.webp', size:9*mib}, {name:'tiny.png', size:50}]);
  await tick();
  assert.equal(grid.children.length, 4);
  assert.match(status.textContent, /8 MiB/);
  await grid.children[1].onclick();
  assert.equal(h.posts.length, 0);
  assert.equal(h.opened.length, 0);
  h.drop([{name:'too-large.png', size:11*mib+1}]);
  assert.match(h.messages.at(-1), /11 MiB/);
  assert.equal(grid.children.length, 4);
  h.drop([{name:'valid.png', size:8*mib}]);
  await tick();
  assert.deepEqual(h.posts.map(([url]) => url), ['/api/intake/scan']);
  assert.equal(h.opened[0].name, 'valid.png');
});

test('a library with an identically named replacement cannot reuse an old preview',async()=>{
  const h=harness();
  await h.buttons.find('库内图片').onclick();await tick();
  const card=h.dialog.querySelector('.library-grid').children[0];
  h.app.locate={...h.app.record,scope:'lib-B'};
  await card.onclick();
  assert.equal(h.posts.length,0);assert.equal(h.opened.length,0);
  assert.match(h.messages.at(-1),/变化/);
  h.app.locate=h.app.record;
  await card.onclick();assert.equal(h.opened[0].source,'vault');
  assert.equal(h.opened[0].relative,'images/one.png');
  assert.equal(h.posts[0][1].path,'images/one.png');
  assert.ok(h.gets.some(s=>s.includes('library=lib-A')));
});

test('a delayed scan cannot reopen the shelf after navigation',async()=>{
  const h=harness();
  let resolve;
  h.app.meta=new Promise(done=>{resolve=done;});
  h.drop([{name:'one.png',size:200}]);await tick();
  h.tab.classList.contains=()=>false;resolve({positive:'late'});await tick();
  assert.equal(h.opened.length,0);
});

test('a confirmation from an earlier detail cannot import after changing media',async()=>{
  const h=harness();
  h.drop([{name:'first.jpg',size:100}]);await tick();
  await h.actions.find('选择入库目标').onclick();
  const old=h.actions.find('确认入库');
  h.window.MediaShelf.open({...h.opened[0],name:'next.jpg'});
  await old.onclick();
  assert.deepEqual(h.posts.map(r=>r[0]),['/api/intake/scan']);
});

test('temporary reference uses the chosen visible slot and ignores a late upload after edits',async()=>{
  const h=harness(), slots=['image','image_2'].map(key=>({f:{key},input:{value:key}}));
  const filled=[], pages=[];
  let finish;
  Object.assign(h.context,{
    state:{},activeImageSlots:()=>slots,chooseImageSlot:async list=>list[1],
    imageSlotSnapshot:el=>{const value=el.value;return ()=>value===el.value;},
    imageThumbnail:async file=>'preview-'+file.name,
    fillImageSlot:(...args)=>filled.push(args),switchPage:page=>pages.push(page)
  });
  h.drop([{name:'ref.jpg',size:50}]);await tick();
  h.context.post=async path=>{
    assert.equal(path,'/api/upload');
    return new Promise(resolve=>{finish=resolve;});
  };
  const button=h.actions.find('用作参考图');
  let pending=button.onclick();await tick();
  slots[1].input.value='edited.png';
  finish({ref:'late.jpg'});await pending;
  assert.deepEqual(filled,[]);assert.deepEqual(pages,[]);
  pending=button.onclick();await tick();
  finish({ref:'fresh.jpg'});await pending;
  assert.deepEqual(filled,[[slots[1].input,'fresh.jpg','preview-ref.jpg']]);
  assert.deepEqual(pages,['gen']);
});
