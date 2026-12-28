'use strict';
// Execute the real ordered classic scripts with synthetic UI, media and host responses only.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const src = name => readFileSync(join(__dirname, '..', 'web', 'static', name), 'utf8');
const html = src('index.html');
const parsed = [...html.matchAll(/<(\w+)\b([^>]*?\bid="([^"]+)"[^>]*)>/g)];
const plain = value => JSON.parse(JSON.stringify(value));
const turn = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(done => {resolve = done;});
  return {resolve,promise};
}
class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.value = ''; this.textContent = ''; this.children = [];
    this.dataset = {}; this.attributes = {}; this.hidden = this.disabled = this.open = false;
    this.style = {setProperty(k,v) {this[k] = v;}};
    const classes = new Set();
    this.classList = {contains:k => classes.has(k), add:k => classes.add(k), remove:k => classes.delete(k),
      toggle:(k,v) => v ? classes.add(k) : classes.delete(k)};
    this.playCount = this.pauseCount = this.released = 0;
  }
  set className(v) { for (const c of v.split(' ')) this.classList.add(c); }
  setAttribute(k,v) {this.attributes[k] = String(v);}
  getAttribute(k) {return this.attributes[k] ?? null;}
  removeAttribute(k) {delete this.attributes[k]; if (k === 'src') this.src = '';}
  get ariaPressed() {return this.getAttribute('aria-pressed');}
  set ariaPressed(v) {this.setAttribute('aria-pressed',v);}
  get firstElementChild() {return this.children[0] || null;}
  append(...items) {for (const item of items) {item.parentNode = item.parentElement = this; this.children.push(item);}}
  contains(target) {for (let node = target; node; node = node.parentElement) if (node === this) return true; return false;}
  replaceChildren(...items) {this.children.length = 0; this.append(...items);}
  remove() {if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this);}
  showModal() {assert.equal(this.open,false); this.open = true;}
  close() {this.open = false; this.onclose?.();}
  click(options = {}) {if (!this.disabled) return this.onclick?.({target:this,currentTarget:this,...options});}
  toggle(checked) {this.checked = checked; return this.onchange?.({target:this});}
  focus() {this.focused = true;}
  play() {this.playCount++; return Promise.resolve();}
  pause() {this.pauseCount++;}
  load() {this.released++;}
  querySelectorAll(tag) {return this.children.flatMap(c => [...(c.tagName === tag.toUpperCase() ? [c] : []), ...c.querySelectorAll(tag)]);}
}
function row(relative = '子目录/a + #.png', patch = {}) {
  const kind = relative.endsWith('mp4') ? 'video' : 'image';
  return {scope:'A',relative,name:relative.split('/').pop(),version:'v-1',default:true,kind,
    url:'/file/' + encodeURIComponent(relative),thumb:'/preview',size:12345,mtime:42,
    favorite:false,tags:['夏日'],source:'comfyui',auto:{positive:'sky',negative:'noise',source:'comfyui'},
    positive:'sky',negative:'noise',manual:{},settings:{seed_text:'18446744073709551615',seed:1,steps:21},...patch};
}
function harness({items = [row(),row('video.mp4')], target, noNotes, withoutShelf, shortcuts = true} = {}) {
  const ids = {}, events = {}, winEvents = {}, main = new Element('main');
  const store = new Map();
  const localStorage = {getItem:k => store.has(k) ? store.get(k) : null,
    setItem:(k,v) => store.set(k,String(v)), removeItem:k => store.delete(k)};
  for (const [,tag,attrs,id] of parsed) {
    const n = ids[id] = new Element(tag); n.id = id;
    n.hidden = /\shidden\b/.test(attrs); n.disabled = /\sdisabled\b/.test(attrs);
    if (attrs.includes('aria-pressed="false"')) n.ariaPressed = 'false';
  }
  const $ = id => {assert.ok(ids[id], 'Missing DOM ID '+id); return ids[id];};
  $('tab-gal').classList.add('active'); $('tab-gal').closest = () => main;
  const log = {reads:[],writes:[],refs:[],drafts:[],copies:[],drag:[],notes:[],details:[],released:[]};
  const h = {items, $, main, log, confirm:true, sources:[{scope:'A',name:'Output',default:true,available:true},
    {scope:'B',name:'Files',default:false,available:true}]};
  const doc = {getElementById:$, createElement:tag => new Element(tag), addEventListener:(type,fn) => {events[type] = fn;}};
  const context = {
    document:doc, URL, URLSearchParams, AbortController, setTimeout, clearTimeout, localStorage,
    location:new URL('https://studio.invalid/?tab=gal'), state:{galOffset:0}, $:s => $(s.slice(1)),
    CustomEvent:class {constructor(type, init){this.type = type; this.detail = init.detail;}},
    MutationObserver:class {constructor(fn){h.observe=fn;} observe(){}},
    addEventListener:(type,fn) => {winEvents[type] = fn;},
    dispatchEvent:e => {if (e.type === 'shelf:detail') log.details.push(e.detail); winEvents[e.type]?.(e);},
    confirm:() => h.confirm, navigator:{clipboard:{writeText:async text => log.copies.push(text)}},
    bindShelfDrag:(element, item, getItems) => {
      log.drag.push({element,item,getItems,parent:element.parentElement});
      return () => log.released.push(element);
    },
    transferEdit:data => log.drafts.push(plain(data)), useReference:file => log.refs.push(file),
    BridgeAnnotations:noNotes ? undefined : {target:() => target, key:(...parts) => JSON.stringify(parts), mount:(_,opts) => log.notes.push(opts)},
    api:async (url, opts) => {
      const u = new URL(url,context.location.href), name = u.pathname.split('/').pop();
      const q = Object.fromEntries(u.searchParams); log.reads.push({name,q,signal:opts?.signal});
      if (h.get) {const response = h.get(name,q); if (response !== undefined) return response;}
      if (name === 'sources') return {items:h.sources};
      if (name === 'list') {
        const filtered = h.items.filter(i => (!q.scope || i.scope === q.scope) && (!q.file || i.relative === q.file));
        return {items:filtered,count:filtered.length,more:false,pending:0,annotations:!noNotes};
      }
      if (name === 'detail') return h.items.find(i => i.scope === q.scope && i.relative === q.relative);
      if (name === 'trash') return {items:h.trash || [],count:h.trash?.length || 0};
      if (name === 'images') return {scope:'A',items:[row()],count:1};
      throw Error('Unexpected GET '+url);
    },
    post:async (url,body) => {
      const name = url.split('/').pop(); log.writes.push({name,...plain(body)});
      if (h.post) return h.post(name,body);
      if (name === 'batch') return {results:body.items.map(() => ({ok:true})),success:body.items.length,failed:0};
      throw Error('Unexpected POST '+url);
    }
  };
  context.window = context;
  vm.createContext(context);
  const files = withoutShelf ? ['gallery.js'] : (shortcuts ? ['shelf-keys.js','gallery.js','media-shelf.js'] : ['gallery.js','media-shelf.js']);
  for (const f of files) vm.runInContext(src(f),context,{filename:f});
  return Object.assign(h,{doc,events,winEvents,context,storage:store,shortcuts:context.GalleryShortcuts,
    load:context.loadGallery,shelf:context.MediaShelf,
    card:i => $('gal').children[i], frame:i => $('gal').children[i].firstElementChild,
    key:(k,extra={}) => $('shelfLightbox').onkeydown({target:$('shelfClose'), key:k, preventDefault(){}, ...extra})});
}

test('markup exposes both stable extension slots; classic scripts ordered; shelf uses only host requests', () => {
  const names = parsed.map(m => m[3]); assert.equal(names.length, new Set(names).size);
  const scripts = [...html.matchAll(/<script src="([^']+?)" defer>/g)].map(m => m[1]);
  assert.equal(scripts.indexOf('/static/media-shelf.js'), scripts.indexOf('/static/gallery.js')+1);
  for (const id of ['shelfLibraryTools','shelfExtraActions','shelfLightbox']) assert.ok(names.includes(id));
  assert.match(html,/href="\/static\/media-shelf.css"/);
  assert.doesNotMatch(src('media-shelf.js'),/\bfetch\s*\(|\/api\/(?:run|intake)|postMessage\(|innerHTML|shelfLibraryTools/);
});

test('filters, continuation, pagination and source add/remove use only documented payloads', async () => {
  const h = harness(), {$,log} = h;
  h.get = (name,q) => name === 'list' ? {items:[row(q.offset+'.png',{scope:q.scope})],count:2,
    pending:3,annotations:true,more:q.offset === '0',offset:Number(q.offset)} : undefined;
  $('galKind').value = 'image'; $('onlyFavorites').ariaPressed = 'true'; $('galQuery').value = ' a+b & # '; $('shelfTag').value = ' 雨 ';
  await h.load(true);
  assert.deepEqual(log.reads[1].q,{scope:'A',folder:'',kind:'image',fav:'1',tag:'雨',q:'a+b & #',offset:'0',limit:'48'});
  assert.equal($('shelfPendingBuild').hidden,false); await h.load(false);
  assert.equal(log.reads.at(-1).q.offset,'1'); assert.equal($('gal').children.length,2);
  assert.equal($('more').hidden,true); await $('shelfPendingBuild').click(); assert.equal(log.reads.at(-1).q.offset,'0');
  h.post = () => ({scope:'B'}); $('shelfSourceAdd').click(); $('shelfPath').value = '  drive'+':/synthetic  ';
  await $('shelfFolderForm').onsubmit({preventDefault(){}});
  assert.deepEqual(log.writes[0],{name:'source',action:'add',path:'drive'+':/synthetic'});
  assert.equal($('shelfSource').value,'B'); h.confirm = false; await $('shelfSourceRemove').click(); assert.equal(log.writes.length,1);
  h.confirm = true; h.post = () => {h.sources = h.sources.filter(s => s.scope !== 'B'); return {};}; await $('shelfSourceRemove').click();
  assert.deepEqual(log.writes[1],{name:'source',action:'remove',scope:'B'}); assert.equal($('shelfSourceRemove').disabled,true);
});

test('gallery mark resolves by exact scope and name for images and videos, only once', async () => {
  for (const file of ['sub/测试&+ #.png','sub/短片.mp4']) {
    const item = row(file,{scope:'B',default:false});
    const h = harness({items:[row(file),item],target:{type:'gallery',parts:['B',file]}});
    await h.load(true); await turn();
    assert.deepEqual(h.log.reads[1].q,{file,scope:'B',offset:'0',limit:'2'});
    assert.deepEqual(h.log.reads[2].q,{scope:'B',relative:file,version:'v-1'});
    assert.equal(h.log.details[0].scope,'B'); assert.equal(h.$('shelfDetailReference').hidden,true);
    assert.equal(h.log.writes.length+h.log.drafts.length,0); h.shelf.close(); await h.load(true);
    assert.ok(!('file' in h.log.reads.at(-1).q));
  }
});

test('stale roots, wrong identities and failed detail never fall back to the wrong file', async () => {
  for (const kind of ['scope','relative','duplicated','missing-root','version']) {
    const h = harness({target:{type:'gallery',parts:[kind === 'missing-root'?'X':'A','a.png']},items:[row('a.png')]});
    h.get = name => {
      if (kind==='version' && name==='detail') return row('a.png',{version:'new'});
      if (name !== 'list' || kind==='version') return;
      return {items:kind === 'duplicated' ? [row('a.png'),row('a.png')] : [row('a.png',{[kind]:'wrong'})]};
    };
    await h.load(true); await turn();
    assert.equal(h.log.details.length,0,kind); assert.equal(h.log.reads.some(r => r.name==='images'),false);
    assert.equal(h.$('shelfDetailPanel').hidden,true);
    if (kind !== 'version') assert.equal(h.$('gal').children.length,0);
  }
});

test('external read-only paging keeps library IDs, blob URLs and extension slots without gallery operations', async () => {
  const h = harness(), {$,log} = h;
  const tools = new Element('button'); $('shelfLibraryTools').append(tools);
  const list = Object.freeze(['vault','upload','temporary'].map(source => Object.freeze(row('same.png',{
    external:true,source,url:source === 'temporary' ? 'blob:https://studio.invalid/demo' : '/image/'+source
  }))));
  h.context.addEventListener('shelf:detail', () => {
    assert.equal($('shelfExtraActions').children.length,0); $('shelfExtraActions').append(new Element('button'));
  });
  await h.shelf.open(list[1],list);
  assert.equal(log.details[0],list[1]); assert.equal($('shelfDetailReference').hidden,true);
  assert.equal($('shelfEditFields').hidden,true); assert.equal($('shelfDetailRecycle').hidden,true);
  $('shelfDetailReference').click(); await $('shelfDetailSave').click(); await $('shelfDetailRecycle').click();
  await $('shelfNext').click(); assert.equal($('shelfLightboxStage').firstElementChild.src,list[2].url);
  h.key('Numpad4'); h.key('Numpad4'); assert.equal(log.details.at(-1),list[0]);
  assert.equal(log.notes.length+log.writes.length+log.refs.length+log.reads.length,0);
  assert.equal($('shelfLibraryTools').firstElementChild,tools); h.key('Escape');
  assert.equal($('shelfExtraActions').children.length,0); assert.equal($('shelfLightbox').open,false);
});

test('hover, drag selection, full resolution, zoom, navigation and lifecycle dispose only owned media', async () => {
  const h = harness(), {$,log} = h; await h.load(true);
  const frame = h.frame(1), video = frame.firstElementChild;
  assert.equal(video.muted && video.playsInline && !video.controls,true);
  frame.onpointerenter({pointerType:'touch'}); assert.equal(video.playCount,0);
  frame.onpointerenter({pointerType:'mouse'}); assert.equal(video.playCount,1);
  frame.onpointerleave(); assert.equal(video.pauseCount,1);
  h.card(0).children[1].toggle(true); frame.click({ctrlKey:true});
  assert.equal(log.drag[0].getItems().length,2); assert.equal(log.drag[1].element,video);
  assert.equal(log.drag[0].parent, h.frame(0)); assert.equal(log.drag[1].parent, frame);
  assert.equal(h.frame(0).firstElementChild.src,'/preview'); await h.frame(0).click();
  const stage = $('shelfLightboxStage'), image = stage.firstElementChild;
  assert.equal(image.src,h.items[0].url); assert.equal(log.drag.at(-1).element,image);
  h.key('Numpad8'); assert.equal(image.style.width,'125%');
  h.key('Numpad2'); assert.equal(image.style.width,'100%');
  h.key('Numpad2'); assert.equal(image.style.width,'75%');
  $('shelfZoomReset').click(); assert.equal(image.style.width,'100%');
  await $('shelfNext').click(); const playing = stage.firstElementChild;
  assert.equal(playing.playCount,1); assert.ok(playing.controls); assert.equal(log.drag.at(-1).getItems().length,2);
  h.doc.hidden = true; h.events.visibilitychange(); assert.equal(playing.released,1); assert.equal(stage.firstElementChild,null);
  h.doc.hidden = false; await frame.click(); const last = stage.firstElementChild;
  h.main.hidden = true; h.observe(); assert.equal(last.released,1); assert.equal(video.released,1); assert.equal($('gal').children.length,0);
  assert.ok(log.released.includes(image)); assert.equal($('shelfLightbox').open,false);
});

test('null vs empty overrides, copy, default reference and decimal seed transfer are explicit', async () => {
  const h = harness(), {$,log} = h; await h.load(true); await h.frame(0).click();
  assert.equal($('shelfDetailReference').hidden,false); assert.equal(log.writes.length+log.refs.length+log.drafts.length,0);
  h.post = (name,body) => {
    h.items[0] = {...row(),manual:{positive:body.positive,negative:body.negative},version:'v-2'};
    return h.items[0];
  };
  $('shelf-override-positive').toggle(true); $('shelf-manual-positive').value = '';
  await $('shelfDetailSave').click();
  assert.deepEqual(log.writes[0],{name:'edit',scope:'A',relative:h.items[0].relative,version:'v-1',positive:'',negative:null});
  assert.equal($('shelf-positive').textContent,'（空）'); assert.equal($('shelf-auto-positive').textContent,'sky');
  assert.equal($('shelf-negative').textContent,'noise'); await $('shelf-copy-negative').click();assert.deepEqual(log.copies,['noise']);
  await $('shelfDetailClear').click(); assert.equal(log.writes[1].version,'v-2'); assert.equal(log.writes[1].positive,null);
  $('shelfDetailTransfer').click(); assert.equal(log.drafts[0].positive,'sky');
  assert.equal(log.drafts[0].settings.seed,'18446744073709551615'); assert.equal($('shelfLightbox').open,false);
  await h.frame(0).click(); $('shelfDetailReference').click(); assert.deepEqual(log.refs,[h.items[0].relative]);
});

test('partial recycle/restore preserves failures with original versions and distinguishes duplicate trash names', async () => {
  const h = harness(), {$,log} = h; await h.load(true); $('shelfSelectAll').click();
  h.post = () => ({results:[{ok:true},{ok:false,error:'已变更'}],failed:1,success:1});
  h.confirm = false; await $('shelfBatchRecycle').click(); assert.equal(log.writes.length,0);
  h.confirm = true; await $('shelfBatchRecycle').click();
  assert.deepEqual(log.writes[0].items,h.items.map(({scope,relative,version}) => ({scope,relative,version})));
  assert.equal($('gal').children.length,1); assert.equal(h.card(0).children[1].checked,true);
  assert.equal(h.card(0).children[2].children.at(-1).textContent,'已变更');
  h.trash = [row('same.jpg',{trash_id:'t1'}),row('same.jpg',{trash_id:'t2'})]; await $('shelfTrash').click();
  assert.equal($('gal').children.length,2); assert.equal($('shelfNormalActions').hidden,true);
  $('shelfSelectAll').click(); await $('shelfBatchRestore').click();
  assert.deepEqual(log.writes[1].items.map(i => i.trash_id),['t1','t2']);
  assert.equal(h.card(0).firstElementChild.checked,true);
  h.post = () => ({results:[{ok:true}]}); await h.card(0).querySelectorAll('button')[0].click();
  assert.equal(log.writes.at(-1).items[0].trash_id,'t2'); assert.equal($('gal').children.length,0);
});

test('maximum 100, failed transport and incomplete ordered receipts never count as success', async () => {
  const h = harness({items:Array.from({length:101},(_,i) => row(i+'.jpg'))}), {$,log} = h;
  await h.load(true); $('shelfSelectAll').click(); h.post = () => {throw Error('offline');};
  await $('shelfBatchFavorite').click(); assert.equal(log.writes[0].items.length,100); assert.equal(log.writes[0].enabled,true);
  assert.equal(log.drag[0].getItems().length,100); assert.equal(h.card(100).children[1].checked,false);
  h.post = () => ({results:[{ok:true}]}); $('shelfTagMode').value = 'add'; $('shelfTags').value = '晴天, 天空，晴天';
  await $('shelfBatchTags').click(); assert.deepEqual(log.writes[1].tags,['晴天','天空']);
  assert.equal(log.drag[0].getItems().length,99); assert.equal(h.card(0).children[1].checked,false);
  assert.match(h.card(0).children[2].children[2].textContent,/夏日.*晴天/);
});

test('stale search/detail, close during a read and delayed save cannot replace current item', async () => {
  const h = harness(), {$,log} = h, a = deferred(), b = deferred(), c = deferred();
  h.get = (name,q) => name === 'list' && q.q === 'old' ? a.promise : undefined;
  $('galQuery').value = 'old'; const pending = h.load(true); await turn(); $('galQuery').value = ''; await h.load(true);
  a.resolve({items:[]}); await pending; assert.equal($('gal').children.length,2); assert.equal(log.reads[1].signal.aborted,true);
  h.get = (name,q) => name === 'detail' && q.relative.endsWith('png') ? b.promise : undefined;
  const first = h.frame(0).click(); await $('shelfNext').click(); b.resolve(row()); await first;
  assert.equal(log.details.length,1); assert.equal(log.details[0].kind,'video');
  h.post = () => c.promise; const save = $('shelfDetailSave').click(); await $('shelfPrev').click();
  c.resolve(row('video.mp4')); await save; assert.equal(log.details.at(-1).kind,'image');
  const d = deferred(); h.get = () => d.promise; const later = $('shelfNext').click(); h.shelf.close();
  d.resolve(row('video.mp4')); await later; assert.equal($('shelfLightbox').open,false); assert.equal(log.details.at(-1).kind,'image');
});

test('annotation identity, translation text and native favorite use scoped batch; optional plugin may be absent', async () => {
  const h = harness(); await h.load(true); await h.frame(0).click();
  const tools = h.log.notes.at(-1); assert.equal(tools.type,'gallery');
  assert.deepEqual(JSON.parse(tools.id),['A',h.items[0].relative]); assert.equal(await tools.getText(),'sky\nnoise');
  assert.equal(await tools.onFavorite(true),true); assert.equal(h.log.writes[0].action,'favorite');
  assert.equal(h.log.writes[0].items[0].version,'v-1');
  const old = harness({noNotes:true}); await old.load(true); await old.frame(0).click();
  assert.equal(old.log.notes.length,0); await old.$('shelfDetailNotes').firstElementChild.click();
  assert.equal(old.log.writes.length,1); assert.equal(old.$('shelfDetailReference').hidden,false);
});

test('legacy renderer survives either missing script or unavailable API', async () => {
  for (const withoutShelf of [true,false]) {
    const h = harness({withoutShelf,noNotes:true});
    h.get = name => {if (name === 'sources') throw Error('旧版只读');};
    await h.load(true); assert.equal(h.log.reads.at(-1).name,'images');
    assert.equal(h.$('tab-gal').classList.contains('ms-active'),false);
    assert.deepEqual(h.card(0).querySelectorAll('button').map(b=>b.textContent),['☆','详情','参考图']);
  }
});

test('all folders can select identically named media without dropping either identity', async () => {
  const h = harness({items:[row('shared.png'),row('shared.png',{scope:'B',default:false})]});
  await h.load(true);
  const picker=h.$('shelfSource');
  assert.ok(picker.children.some(option=>option.textContent==='全部目录'));
  picker.value='*'; await picker.onchange();
  assert.equal(h.$('gal').children.length,2);
  h.$('shelfSelectAll').click(); await h.$('shelfBatchFavorite').click();
  assert.deepEqual(h.log.writes[0].items.map(it=>it.scope),['A','B']);
  assert.equal(h.$('shelfSourceRemove').disabled,true);
  await h.load(true); assert.equal(picker.value,'*');
});

test('gallery shortcuts navigate, zoom, favorite and delete only after Enter confirmation', async () => {
  const h = harness({noNotes:true}), {$,log} = h;
  const settle = async () => { for (let i = 0; i < 4; i++) await turn(); };
  await h.load(true);
  await h.frame(0).click();
  assert.equal($('shelfLightbox').open,true);
  h.key('Numpad6'); await settle();
  assert.equal(log.details.at(-1).kind,'video');
  h.key('Numpad4'); await settle();
  assert.equal(log.details.at(-1).kind,'image');
  // Unbound actions do nothing until the user records a key.
  h.key('KeyF',{code:'KeyF',key:'f'}); await settle();
  assert.equal(log.writes.length,0);
  const binding = h.shortcuts.setKey('favorite','KeyF');
  assert.equal(binding.ok,true); assert.equal(binding.combo,'KeyF');
  h.key('KeyF',{code:'KeyF'}); await settle();
  assert.deepEqual([log.writes.at(-1).action,log.writes.at(-1).enabled],[ 'favorite', true]);
  assert.equal($('shelfDetailNotes').firstElementChild.textContent,'★');
  h.key('KeyF',{code:'KeyF'}); await settle();
  assert.deepEqual([log.writes.at(-1).action,log.writes.at(-1).enabled],[ 'favorite', false]);
  assert.equal($('shelfDetailNotes').firstElementChild.textContent,'☆');
  // Delete opens the in-dialog confirmation; Escape cancels and Enter confirms.
  const before = log.writes.length;
  h.key('Delete',{code:'Delete'});
  assert.equal($('shelfConfirm').hidden,false);
  assert.match($('shelfConfirmText').textContent,/移入回收站/);
  h.key('Escape'); assert.equal($('shelfConfirm').hidden,true);
  assert.equal($('shelfLightbox').open,true); assert.equal(log.writes.length,before);
  h.key('Delete',{code:'Delete'});
  h.key('Enter'); await settle();
  assert.equal($('shelfConfirm').hidden,true);
  const recycle = log.writes.at(-1);
  assert.equal(recycle.action,'recycle'); assert.equal(recycle.confirmed,undefined);
  assert.equal(recycle.items.length,1); assert.equal($('shelfLightbox').open,false);
});

test('delete confirmation respects focus, Tab trap and cancel button', async () => {
  const h = harness({noNotes:true}), {$,log} = h;
  const settle = async () => { for (let i = 0; i < 4; i++) await turn(); };
  await h.load(true); await h.frame(0).click();
  const ok = $('shelfConfirmOk'), cancel = $('shelfConfirmCancel');
  h.key('Delete',{code:'Delete'});
  assert.equal($('shelfConfirm').hidden,false);
  assert.equal(ok.focused,true);
  // Tab cycles back to Cancel; Enter on Cancel must cancel, not recycle.
  h.key('Tab',{target:ok});
  assert.equal(cancel.focused,true);
  h.key('Enter',{target:cancel}); await settle();
  assert.equal($('shelfConfirm').hidden,true);
  assert.equal($('shelfLightbox').open,true);
  assert.equal(log.writes.length,0);
  // Clicking Cancel also cancels.
  h.key('Delete',{code:'Delete'}); cancel.click();
  assert.equal($('shelfConfirm').hidden,true);
  assert.equal(log.writes.length,0);
  // Enter on the focused OK button confirms.
  h.key('Delete',{code:'Delete'}); h.key('Enter',{target:ok}); await settle();
  assert.equal(log.writes.at(-1).action,'recycle');
  assert.equal(log.writes.at(-1).confirmed,undefined);
  assert.equal($('shelfLightbox').open,false);
});

test('annotation events synchronize the open detail favorite control', async () => {
  const h = harness({noNotes:true}), {$,log} = h;
  await h.load(true); await h.frame(0).click();
  assert.equal($('shelfDetailNotes').firstElementChild.textContent,'☆');
  h.winEvents['bridge:annotations-changed']({
    detail:{type:'gallery',id:JSON.stringify([h.items[0].scope,h.items[0].relative]),favorite:true,tags:['新']},
  });
  assert.equal($('shelfDetailNotes').firstElementChild.textContent,'★');
  assert.equal(log.writes.length,0);
});

test('external items ignore delete/favorite shortcuts but still page and zoom', async () => {
  const h = harness({noNotes:true}), {$,log} = h;
  const list = Object.freeze([row('a.png',{external:true,source:'vault'}),row('b.png',{external:true,source:'upload'})]);
  await h.shelf.open(list[0],list);
  assert.equal($('shelfDetailRecycle').hidden,true);
  h.key('Numpad6'); await turn();
  assert.equal(log.details.at(-1),list[1]);
  h.key('Delete',{code:'Delete'}); await turn();
  assert.equal($('shelfConfirm').hidden,true);
  assert.equal(log.writes.length,0);
});

test('fallback shortcut matching keeps defaults working without the customization script', async () => {
  const h = harness({noNotes:true,shortcuts:false}), {$,log} = h;
  await h.load(true); await h.frame(0).click();
  h.key('Numpad6'); await turn();
  assert.equal(log.details.at(-1).kind,'video');
  h.key('Numpad4'); await turn();
  assert.equal(log.details.at(-1).kind,'image');
});
test('comparison follows pointer until locked and resets independent panes',()=>{
  const h=harness(), {$}=h;
  h.shelf.compareImages([row('a.png'),row('b.png')]);
  const stage=$('shelfLightboxStage'),[left,right,,tools]=stage.children;
  stage.getBoundingClientRect=()=>({left:0,width:400});
  const [layout,swap,a,b,follow,slider]=tools.children;
  follow.click();
  stage.onpointermove({clientX:100,pointerType:'mouse',target:left});
  assert.equal(+slider.value,25);
  follow.click();
  stage.onpointermove({clientX:300,pointerType:'mouse',target:left});
  assert.equal(+slider.value,25);
  layout.click();
  stage.onwheel({target:right.firstElementChild,deltaY:-100,preventDefault(){}});
  assert.notEqual(right.firstElementChild.style.width,'100%');
  assert.equal(left.firstElementChild.style.width,'100%');
  stage.onwheel({target:left.firstElementChild,deltaY:50,preventDefault(){}});
  assert.notEqual(left.firstElementChild.style.width,right.firstElementChild.style.width);
  b.click();assert.ok(left.hidden&&!right.hidden&&slider.hidden);
  a.click();assert.ok(!left.hidden&&right.hidden);
  swap.click();assert.equal(left.firstElementChild.style.width,'100%');
  h.shelf.close();
  h.shelf.compareImages([row('a.png'),row('b.png')]);
  assert.equal(+stage.children[3].children[5].value,50);
});
