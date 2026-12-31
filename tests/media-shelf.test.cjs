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
  addEventListener(name,fn) { this['on'+name]=fn; }
  set className(v) { for (const c of v.split(' ')) this.classList.add(c); }
  setAttribute(k,v) {this.attributes[k] = String(v);}
  getAttribute(k) {return this.attributes[k] ?? null;}
  removeAttribute(k) {delete this.attributes[k]; if (k === 'src') this.src = '';}
  get ariaPressed() {return this.getAttribute('aria-pressed');}
  set ariaPressed(v) {this.setAttribute('aria-pressed',v);}
  set selectedIndex(index) {this.value = this.children[index]?.value ?? '';}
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
  querySelector(selector) {
    assert.equal(selector, 'button[tabindex="0"]');
    return this.querySelectorAll('button').find(item => item.tabIndex === 0);
  }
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
  $('tab-activity').closest = () => main;
  $('tab-gal').classList.add('active'); $('tab-gal').closest = () => main;
  const log = {reads:[],writes:[],refs:[],drafts:[],copies:[],drag:[],notes:[],details:[],released:[]};
  const h = {items, $, main, log, confirm:true, sources:[{scope:'A',name:'Output',default:true,available:true},
    {scope:'B',name:'Files',default:false,available:true}]};
  const doc = {body:new Element('body'),getElementById:$, createElementNS:(_,tag) => new Element(tag), createElement:tag => new Element(tag), addEventListener:(type,fn) => {events[type] = fn;}};
  const context = {
    requestAnimationFrame:fn => {h.paint=fn;return 1;}, cancelAnimationFrame:()=>{h.paint=null;},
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
  const files = withoutShelf ? ['gallery.js'] : [...(shortcuts ? ['shelf-keys.js'] : []),
    'creation-stats.js','gallery.js','media-shelf.js'];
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

function calendarHarness() {
  const h = harness();
  const daily = {'2023-12-31':21, '2024-01-01':2, '2024-02-29':3, '2024-12-30':4,
    '2024-12-31':5, '2025-01-01':1, '2025-01-06':99};
  const hours = {};
  for (const [date, count] of Object.entries(daily)) {
    hours[date] = Array(24).fill(0);
    hours[date][19] = count;
  }
  h.$('activityKind').value = 'image';
  h.$('shelfDateOpen').getBoundingClientRect = () => ({left:15,bottom:30});
  h.get = (name,q) => {
    if (name === 'list') return {items:h.items, snapshot:'p1', more:q.offset === '0', count:4};
    if (name === 'calendar') return {hours, today:'2025-01-05', snapshot:'p1'};
  };
  h.context.agentBridgePanels = {openTab(tab) {
    assert.equal(tab, 'gal');
    h.loading = h.load(true);
    return true;
  }};
  h.day = (key,grid='shelfHeatmap') => h.$(grid).children.find(cell=>cell.dataset.date === key);
  h.stats = h.context.CreationStats.load;
  return h;
}

test('creation statistics live under Run, load independently, and drill down by day across pages', async () => {
  const {directory} = require('../web/static/workspaces.js');
  const group = directory([{key:'activity'}], '日历');
  assert.equal(group[0].title, '运行');
  assert.ok(html.split('id="tab-activity"')[1].split('</section>')[0].includes('shelfHeatmap'));
  assert.ok(!html.split('id="tab-gal"')[1].split('</section>')[0].includes('shelfCalendar'));
  const h = calendarHarness(), {$,log} = h;
  $('galQuery').value = 'lake'; $('shelfTag').value = 'sky'; $('shelfFamily').value = 'MOSS';
  $('shelfColor').value = 'red'; $('shelfMatch').value = 'any'; $('shelfSort').value = 'name';
  for (const id of ['onlyFavorites', 'shelfMeta', 'shelfMarked', 'shelfTagged', 'shelfNoted']) $(id).ariaPressed = 'true';
  await h.load(true);
  assert.deepEqual(log.reads.map(entry=>entry.name), ['sources','list']);
  await h.stats();
  assert.deepEqual(log.reads.at(-1).q, {scope:'',kind:'image'});
  const year = $('shelfCalendarYear'), grid = $('shelfHeatmap');
  assert.deepEqual(year.children.map(o=>o.value), ['', '2025','2024','2023']);
  assert.equal(grid.querySelectorAll('button').length,371);
  assert.equal(h.day('2025-01-06'), undefined);
  assert.equal(h.day('2025-01-05').getAttribute('aria-current'), 'date');
  year.value='2024'; year.onchange();
  assert.equal(grid.querySelectorAll('button').length,366);
  assert.equal(h.day('2023-12-31'),undefined);
  assert.deepEqual(['Total','Active','Peak','Run','BestDay'].map(id=>$('activity'+id).textContent),
    ['14','4','5','3 天','2024-12-31']);
  assert.equal($('activityDial').firstElementChild.firstElementChild.textContent,'19:00');
  assert.equal(h.day('2024-12-31').dataset.level, '4');
  h.day('2024-02-29').click(); await h.loading; await h.load(false);
  const page = log.reads.at(-1).q;
  assert.deepEqual([page.date_from,page.date_to,page.q,page.fav,page.kind,page.scope,page.snapshot,page.offset],
    ['2024-02-29','2024-02-29','','0','image','','p1','2']);
  for (const key of ['tag','family','color','sort','match','marked','tagged','noted','meta']) assert.ok(!page[key], key);
  assert.equal($('shelfDateChip').hidden,false);
  await $('shelfTrash').click();
  assert.equal($('shelfDateChip').hidden,true);
  assert.deepEqual(log.reads.at(-1).q,{scope:''});
  await $('shelfTrash').click();
  assert.equal($('shelfDateChip').hidden,false);
  await $('shelfDateReset').click();
  assert.equal($('shelfDateChip').hidden,true);
  assert.ok(!('date_from' in log.reads.at(-1).q));
});

test('trend points cover exact calendar periods and open the chosen source and media type', async () => {
  const h = calendarHarness(), {$,log} = h;
  $('activitySource').value='A'; $('activityKind').value='video';
  await h.stats();
  const points = () => $('activityChart').querySelectorAll('button');
  assert.equal(points().length,13);
  $('activityDay').click(); assert.equal(points().length,371);
  $('activityWeek').click(); assert.equal(points().length,53);
  points().at(-1).click(); await h.loading;
  const q = log.reads.at(-1).q;
  assert.deepEqual([q.scope,q.kind,q.date_from,q.date_to],['A','video','2024-12-30','2025-01-05']);
  assert.equal($('activitySlots').children[3].children[2].textContent,'100%');
});

test('month picker drafts survive month changes, support reverse ranges, reset after a third tap and cancel cleanly', async () => {
  const h = calendarHarness(), {$,log} = h;
  await h.stats();
  const picker = $('shelfDatePicker'), day = key=>h.day(key,'shelfDateDays');
  const open = () => picker.onbeforetoggle({newState:'open'});
  picker.hidePopover = () => {};
  open();
  assert.equal($('shelfDateDays').children.length,42);
  assert.ok(day('2025-01-06').disabled && day('2024-12-31').disabled && $('shelfDateClear').disabled);
  day('2025-01-04').click(); day('2025-01-04').click();
  assert.equal($('shelfDateDraft').textContent,'2025-01-04');
  $('shelfDatePrev').click(); day('2024-12-30').click();
  assert.equal($('shelfDateDraft').textContent,'2024-12-30 至 2025-01-04');
  day('2024-12-31').click(); assert.ok($('shelfDateApply').disabled);
  day('2024-12-31').click(); $('shelfDateNext').click(); day('2025-01-04').click();
  $('shelfDateApply').click();
  assert.equal($('activityTotal').textContent,'6');
  assert.equal($('activityDays').textContent,'共 5 天');
  assert.equal($('activityChart').querySelectorAll('button').length,5);
  assert.equal($('shelfCalendarYear').value,'custom');
  assert.equal(h.day('2025-01-01').ariaPressed,'true');
  $('activityView').click(); await h.loading;
  const q = log.reads.at(-1).q;
  assert.deepEqual([q.date_from,q.date_to],['2024-12-31','2025-01-04']);
  open(); day('2024-12-29').click(); $('shelfDateCancel').click(); open();
  assert.equal($('shelfDateDraft').textContent,'2024-12-31 至 2025-01-04');
  $('shelfDateClear').click();
  assert.equal($('activityRange').textContent,'日期范围');
});

test('late responses cannot replace a new source, and retrieval failures hide old statistics', async () => {
  const h = calendarHarness(), {$,log} = h, respond = h.get, slow = deferred();
  h.get = (name,q) => name === 'calendar' && !q.scope ? slow.promise : respond(name,q);
  const previous = h.stats(); await turn();
  const signal = log.reads.at(-1).signal;
  $('activitySource').value = 'B'; await $('activitySource').onchange();
  assert.ok(signal.aborted);
  slow.resolve({today:'2025-01-05', hours:{}}); await previous;
  assert.match(h.day('2025-01-01').getAttribute('aria-label'),/，1 件/);
  h.get = (name,q) => name === 'calendar' ? Promise.reject(Error('无法读取')) : respond(name,q);
  await h.stats();
  assert.ok($('activityData').hidden && $('activityView').disabled);
  assert.match($('activityStatus').textContent,/刷新/);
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
  assert.ok(h.card(0).children[1].hidden);
  $('shelfSelectMode').click();
  assert.ok(!h.card(0).children[1].hidden);
  h.frame(0).click(); frame.click();
  assert.ok(!$('shelfLightbox').open);
  assert.equal(log.drag[0].getItems().length,2); assert.equal(log.drag[1].element,video);
  assert.equal(log.drag[0].parent, h.frame(0)); assert.equal(log.drag[1].parent, frame);
  $('shelfSelectMode').click();
  assert.equal(log.drag[0].getItems().length,0);
  assert.ok(h.card(0).children[1].hidden);
  assert.equal(h.frame(0).firstElementChild.src,'/preview'); await h.frame(0).click();
  const stage = $('shelfLightboxStage'), image = stage.firstElementChild;
  assert.equal(image.src,h.items[0].url); assert.equal(log.drag.at(-1).element,image);
  h.key('Numpad8'); assert.equal(image.style.transform.split('scale(').pop(),'1.25)');
  h.key('Numpad2'); assert.equal(image.style.transform.split('scale(').pop(),'1)');
  h.key('Numpad2'); assert.equal(image.style.transform.split('scale(').pop(),'0.75)');
  $('shelfZoomReset').click(); assert.equal(image.style.transform.split('scale(').pop(),'1)');
  await $('shelfNext').click(); const playing = stage.firstElementChild;
  assert.equal(playing.playCount,1); assert.ok(playing.controls); assert.equal(log.drag.at(-1).getItems().length,0);
  h.doc.hidden = true; h.events.visibilitychange(); assert.equal(playing.released,1); assert.equal(stage.firstElementChild,null);
  h.doc.hidden = false; await frame.click(); const last = stage.firstElementChild;
  h.main.hidden = true; h.observe(); assert.equal(last.released,1); assert.equal(video.released,1); assert.equal($('gal').children.length,0);
  assert.ok(log.released.includes(image)); assert.equal($('shelfLightbox').open,false);
});

test('tone pagination detects a shifted boundary after other images finish indexing', async () => {
  const h = harness(), {$} = h;
  $('shelfTone').value = 'red';
  const all = Array.from({length:100}, (_,i) => row(i + '.png'));
  let first = true;
  h.get = (name, q) => {
    if (name !== 'list') return;
    const list = first ? all.slice(36) : all;
    first = false;
    const offset = Number(q.offset), end = offset + Number(q.limit);
    return {items:list.slice(offset,end),offset,more:end < list.length,count:list.length,
      pending:100 - list.length,snapshot:'same'};
  };
  await h.load(true);
  for (let i = 0; i < 4 && !$('more').hidden; ++i) await h.load(false);
  assert.equal($('gal').children.length,100);
  assert.equal($('shelfPendingBuild').hidden,true);
});

test('original prompts retain tags for copy and transfer while an empty override wins', async () => {
  const original = {positive:'sky <lora:ink:.7>',negative:'noise <lyco:other:0>'};
  const h = harness({items:[row('ink.png',{auto:{positive:'sky',negative:'noise',original},manual:{negative:''}})]});
  const {$,log} = h;
  await h.load(true); await h.frame(0).click();
  assert.equal($('shelf-positive').textContent,'sky');
  assert.equal($('shelf-auto-positive').textContent,original.positive);
  await $('shelfCopyAuto').click();
  assert.deepEqual(log.copies,[original.positive+'\n\n'+original.negative]);
  $('shelfDetailTransfer').click();
  assert.equal(log.drafts[0].positive,original.positive);
  assert.equal(log.drafts[0].negative,'');
});

test('gallery keeps unsaved overrides per file version and clears stale LoRA cards', async () => {
  const loras = [{name:'ink',model_weight:-.6,clip_weight:0}];
  const h = harness({items:[row('one.png',{auto:{loras,positive:'sky'}}),row('two.png')]});
  const {$} = h, lookup = deferred();
  h.post = name => { assert.equal(name,'lora-info'); return lookup.promise; };
  await h.load(true);
  await h.frame(0).click();
  const stack = $('shelfLoras');
  assert.equal(stack.hidden,false);
  assert.equal(stack.querySelectorAll('small')[0].textContent,'CLIP 0');
  const enabled = $('shelf-override-positive'), field = $('shelf-manual-positive');
  enabled.checked = true;
  enabled.onchange({target:enabled});
  field.value = 'unsaved'; field.oninput();
  await $('shelfNext').click();
  lookup.resolve({items:[{name:'late'}]});
  await turn();
  assert.equal(stack.hidden,true);
  assert.equal(field.value,'');
  await $('shelfPrev').click();
  assert.equal(field.value,'unsaved');
  assert.equal(enabled.checked,true);
  $('shelfClose').click();
  h.items[0].version = 'v-2';
  await h.load(true);
  await h.frame(0).click();
  assert.equal(field.value,'');
});

test('recorder buttons follow the current image and preserve tag order', async () => {
  const moss = '<lora:ink:-0.75:0> <lora:ink:0.333:0.3335>', k2 = '<lora:k:1>';
  const moss_all = '<lora:boost:1> ' + moss;
  const h = harness({items:[row('dual.png',{auto:{bridge_style:{moss,moss_all,k2}}}),
    row('single.png',{auto:{bridge_style:{moss:'',k2}}})]});
  await h.load(true);
  await h.frame(0).click();
  const buttons = () => h.$('shelfModelInfo').querySelectorAll('button');
  for (const btn of buttons()) await btn.click();
  assert.deepEqual(h.log.copies, [moss,moss_all,k2]);
  await h.frame(1).click();
  assert.equal(buttons().length, 1);
  await buttons()[0].click();
  assert.deepEqual(h.log.copies, [moss,moss_all,k2,k2]);
});

test('send only effective prompt fields to the enabled local test center', async () => {
  const h = harness({items:[row('one.png', {manual:{positive:'revised', negative:''}}),
    row('two.png', {manual:{positive:'',negative:''}})]});
  const {$, context} = h, received = [];
  let admin = false, accepted = false;
  context.agentBridgePanels = {localAdmin:()=>admin, list:()=>[{id:'extractor'}]};
  context.TestCenter = {open:payload=>{received.push(plain(payload));return accepted;}};
  await h.load(true); await h.frame(0).click();
  assert.equal($('shelfDetailTest').hidden,true);
  admin = true;
  await h.frame(1).click();
  assert.equal($('shelfDetailTest').hidden,true);
  await h.frame(0).click();
  assert.equal($('shelfDetailTest').hidden,false);
  $('shelfDetailTest').click();
  assert.equal($('shelfLightbox').open,true);
  accepted = true;
  $('shelfDetailTest').click();
  assert.equal($('shelfLightbox').open,false);
  assert.deepEqual(received.at(-1),{positive:'revised',negative:''});
  assert.equal(h.log.writes.length,0);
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
    h.context.safeMediaURL = url => url;
    h.get = name => {if (name === 'sources') throw Error('旧版只读');};
    await h.load(true); assert.equal(h.log.reads.at(-1).name,'images');
    assert.equal(h.$('tab-gal').classList.contains('ms-active'),false);
    assert.deepEqual(h.card(0).querySelectorAll('button').map(b=>b.textContent),['☆','详情','参考图']);
    await h.frame(0).click();
    assert.ok(h.$('shelfLightbox').open);
    assert.equal(h.$('shelfLightboxStage').firstElementChild.src, h.frame(0).src);
    h.$('shelfClose').click();
    assert.equal(h.$('shelfLightboxStage').firstElementChild, null);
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
  const [wipe,blend,layout,,a,b,swap,follow,slider]=tools.children;
  assert.equal(wipe.ariaPressed,'true');
  assert.equal(follow.ariaPressed,'true');
  assert.equal($('shelfLightbox').classList.contains('ms-full'),false);
  stage.onpointermove({clientX:300,pointerType:'mouse',target:left});
  stage.onpointermove({clientX:100,pointerType:'mouse',target:left});
  assert.equal(+slider.value,50);
  h.paint();
  assert.equal(+slider.value,25);
  follow.click();
  stage.onpointermove({clientX:300,pointerType:'mouse',target:left});
  assert.equal(+slider.value,25);
  blend.click();
  assert.equal(right.style.clipPath,'');
  assert.equal(right.style.opacity,'0.5');
  assert.equal(follow.hidden,true);
  slider.value=84;slider.oninput();
  assert.equal(right.style.opacity,'0.84');
  wipe.click();
  assert.equal(+slider.value,25);
  assert.equal(right.style.opacity,'');
  assert.equal(right.style.clipPath,'inset(0 0 0 25%)');
  layout.click();
  stage.onwheel({target:right.firstElementChild,deltaY:-100,preventDefault(){}});
  assert.notEqual(right.firstElementChild.style.transform.split('scale(').pop(),'1)');
  assert.equal(left.firstElementChild.style.transform.split('scale(').pop(),'1)');
  stage.onwheel({target:left.firstElementChild,deltaY:50,preventDefault(){}});
  assert.notEqual(left.firstElementChild.style.transform,right.firstElementChild.style.transform);
  b.click();assert.ok(left.hidden&&!right.hidden&&slider.hidden);
  a.click();assert.ok(!left.hidden&&right.hidden);
  swap.click();assert.equal(left.firstElementChild.style.transform.split('scale(').pop(),'1)');
  h.shelf.close();
  h.shelf.compareImages([row('a.png'),row('b.png')]);
  assert.equal(+stage.children[3].children[8].value,50);
});

test('selection keeps comparison and the current page in sync, workflow titles are independent of model family', async()=>{
  const h = harness({items:[row('a.png',{workflow_name:'双采样',families:['MOSS','K2']}),row('b.png')]});
  const {$} = h;
  await h.load(true);
  assert.equal(h.frame(0).children[1].textContent,'MOSS → K2');
  assert.equal(h.frame(1).children[1].textContent,'ComfyUI');
  $('shelfCompare').click();
  h.frame(0).click();h.frame(1).click();
  assert.equal($('shelfCompare').textContent,'双图对比 · 2');
  $('shelfCompare').click();
  assert.ok($('shelfLightbox').open);
  $('shelfFullscreen').click();
  assert.ok($('shelfLightbox').classList.contains('ms-full'));
  $('shelfLightbox').oncancel({preventDefault(){}});
  assert.ok(!$('shelfLightbox').classList.contains('ms-full'));
  h.shelf.close();
  $('shelfSelectAll').click();
  assert.equal($('shelfCompare').textContent,'双图对比');
  $('shelfSelectAll').click();
  await h.load(true);
  assert.equal($('shelfCompare').textContent,'双图对比');
});

test('grid arrows use figure rows and Escape dismisses gallery tools before selection', async () => {
  const h = harness({items:Array.from({length:6}, (_,i) => row(i+'.png'))});
  const {$,doc,events} = h;
  await h.load(true);
  const frames = $('gal').children.map((figure, i) => {
    figure.offsetTop = Math.floor(i / 3) * 240;
    const frame = h.frame(i);
    frame.offsetTop = 0;
    frame.focus = () => { doc.activeElement = frame; };
    return frame;
  });
  $('gal').querySelectorAll = selector => selector === '.ms-frame' ? frames : [];
  const press = code => events.keydown({key:code, code, target:doc.activeElement, preventDefault(){}});
  frames[1].focus();
  press('ArrowDown');
  assert.equal(doc.activeElement, frames[4]);
  press('ArrowUp');
  assert.equal(doc.activeElement, frames[1]);
  $('shelfSelectMode').click();
  frames[1].click();
  const menu = $('shelfMenu');
  menu.matches = selector => selector === ':popover-open' && menu.open;
  menu.hidePopover = () => { menu.open = false; };
  menu.open = true;
  press('Escape');
  assert.equal(frames[1].ariaPressed, 'true');
  menu.hidePopover();
  const search = new Element('input'), nav = new Element('nav');
  events.keydown({key:'Escape', target:search, composedPath:() => [search,nav,doc], preventDefault(){}});
  assert.equal(frames[1].ariaPressed, 'true');
  press('Escape');
  assert.equal($('shelfSelectMode').ariaPressed, 'false');
});

test('marquee covers intersecting thumbnails, cancel rolls back, normal mode leaves file drag alone', async()=>{
  const h=harness({items:[row('a.png'),row('b.png'),row('c.png')]});
  const {$}=h, grid=$('gal'), results=$('shelfResults');
  await h.load(true);
  results.scrollTop=80;
  results.getBoundingClientRect=()=>({left:0,right:400,top:0,bottom:400});
  grid.setPointerCapture=()=>{};
  for(let i=0;i<3;i++) h.card(i).getBoundingClientRect=()=>({left:100*i,right:100*i+95,top:10,bottom:140});
  let intercepted=0;
  const e={pointerId:1,button:0,buttons:1,pointerType:'mouse',target:{closest:()=>null},
    preventDefault(){},stopPropagation(){intercepted++},clientX:10,clientY:40};
  grid.onpointerdown(e);
  assert.equal(intercepted,0);
  $('shelfSelectMode').click();
  grid.onpointerdown(e);
  assert.equal(intercepted,1);
  const end={...e,clientX:135,clientY:80};
  grid.onpointermove(end);grid.onpointerup(end);
  assert.equal($('shelfCompare').textContent,'双图对比 · 2');
  assert.equal(h.card(2).children[1].checked,false);
  grid.onpointerdown(e);grid.onpointermove({...end,clientX:260});h.paint();
  assert.equal(h.card(2).children[1].checked,true);
  grid.onpointercancel(e);
  assert.equal(h.card(2).children[1].checked,false);
  assert.equal(h.doc.body.children.length,0);
  assert.equal($('shelfLightbox').open,false);
});

test('move dialog distinguishes selected refs from confirmed unfiltered folder snapshots', async()=>{
  const h=harness({items:[row('a.png')]});
  const {$}=h, payloads=[];
  const api=h.context.api;
  h.context.api=(url,opts)=>{
    if (!url.endsWith('/files')) return api(url,opts);
    payloads.push(JSON.parse(opts.body));
    return {success:1,failed:0,results:[]};
  };
  h.post=()=>({folders:['收纳']});
  h.get=name=>name==='list'?{items:h.items,count:1,snapshot:'page',folder_media_count:135}:undefined;
  await h.load(true);
  $('shelfSelectMode').click();h.frame(0).click();
  await $('shelfBatchMove').click();
  $('shelfMoveSource').value='B';await $('shelfMoveSource').onchange();
  await $('shelfMoveFolders').firstElementChild.click();
  assert.equal(payloads.length,0);
  await $('shelfMoveForm').onsubmit({preventDefault(){}});
  assert.deepEqual(payloads[0],{action:'move',confirm:true,target_scope:'B',target_rel:'收纳',
    items:[{scope:'A',relative:'a.png',version:'v-1'}]});
  await $('shelfMoveFolder').click();
  await $('shelfMoveForm').onsubmit({preventDefault(){}});
  assert.deepEqual(payloads[1],{action:'move',confirm:true,target_scope:'B',target_rel:'',
    scope:'A',folder:'',snapshot:'page',count:135});
});
test('preview pans at fit and below fit, leaving Alt-drag to file export', async () => {
  const h = harness(), {$} = h;
  await h.load(true);
  await h.frame(0).click();
  const stage = $('shelfLightboxStage'), image = stage.firstElementChild;
  const captures = [];
  stage.setPointerCapture = id => captures.push(id);
  const start = {pointerId:3, button:0, pointerType:'mouse', clientX:200, clientY:150,
    target:{closest:() => null}, preventDefault(){}};
  const end = {...start, clientX:280, clientY:110};
  stage.onpointerdown({...start, altKey:true});
  stage.onpointermove(end);
  assert.deepEqual(captures, []);
  assert.ok(image.style.transform.includes('translate3d(0px,0px,0)'));
  for (const factor of [1, 0.75]) {
    if (factor < 1) $('shelfZoomOut').click();
    stage.onpointerdown(start);
    stage.onpointercancel({...start, pointerId:4});
    stage.onpointermove(end);
    stage.onpointerup(end);
    image.onload?.();
    assert.equal(image.style.transform, 'translate(-50%, -50%) translate3d(80px,-40px,0) scale(' + factor + ')');
    $('shelfZoomReset').click();
    assert.ok(image.style.transform.endsWith('translate3d(0px,0px,0) scale(1)'));
  }
  assert.deepEqual(captures, [3, 3]);
});
test('preview clamps visible pixels, pans back immediately and zooms beyond 16x', async () => {
  const h = harness(), {$} = h;
  await h.load(true);
  await h.frame(0).click();
  const stage = $('shelfLightboxStage'), image = stage.firstElementChild;
  Object.assign(stage,{clientWidth:1000,clientHeight:800,setPointerCapture(){}});
  Object.assign(image,{naturalWidth:2000,naturalHeight:1000});
  const start = {pointerId:7,button:0,target:{closest:()=>null},clientX:0,clientY:0,preventDefault(){}};
  stage.onpointerdown(start);
  stage.onpointermove({...start,clientX:5000,clientY:-5000});
  assert.ok(image.style.transform.includes('translate3d(120px,-210px,0)'));
  stage.onpointermove({...start,clientX:4999,clientY:-4999});
  assert.ok(image.style.transform.includes('translate3d(119px,-209px,0)'));
  h.shelf.beginExport(7);
  stage.onpointermove(start);
  assert.ok(image.style.transform.includes('translate3d(119px,-209px,0)'));
  for (let i=0; i<10; i++) $('shelfZoomOut').click();
  assert.ok(image.style.transform.endsWith('scale(0.75)'));
  for (let i=0; i<100; i++) $('shelfZoomIn').click();
  assert.ok(image.style.transform.endsWith('scale(25.75)'));
  $('shelfZoomReset').click();
  image.naturalWidth = 100; image.naturalHeight = 50;
  $('shelfActual').click();
  assert.ok(image.style.transform.endsWith('scale(0.1)'));
});
test('gallery and preview use the same export mode, with separate versioned copies', async () => {
  const h = harness(), {$} = h;
  h.get = name => name === 'copies' ? {count:0,items:[]} : undefined;
  h.post = (name,body) => row('copy.png',{scope:body.mode});
  await h.load(true);
  $('shelfSelectMode').click();
  h.frame(0).click();
  await $('cleanShare').toggle(true);
  assert.equal(h.log.writes[0].mode,'share');
  assert.equal($('previewExport').value,'share');
  $('previewExport').value = 'encrypted';
  await $('previewExport').onchange({target:$('previewExport')});
  assert.equal($('shelfExport').value,'encrypted');
  assert.equal($('cleanShare').checked,false);
  assert.equal($('encryptedShare').checked,true);
  const item = h.items[0];
  assert.equal((await h.shelf.shareFor(item,'share')).scope,'share');
  await Promise.all([h.shelf.shareFor(item,'encrypted'),h.shelf.shareFor(item,'encrypted')]);
  await h.shelf.shareFor({...item,version:'v2'},'encrypted');
  assert.deepEqual(h.log.writes.map(x=>[x.mode,x.version]),[['share','v-1'],['encrypted','v-1'],['encrypted','v2']]);
  await $('encryptedShare').toggle(false);
  assert.equal(h.shelf.exportMode(),'original');
});
test('zoomed photo follows full pointer distance and stops on release',async()=>{
  const h=harness(),{$}=h;
  await h.load(true);await h.frame(0).click();
  const stage=$('shelfLightboxStage'),img=stage.firstElementChild;
  stage.setPointerCapture=()=>{};
  $('shelfZoomIn').click();
  const event={pointerId:3,button:0,pointerType:'mouse',clientX:200,clientY:150,
    target:{closest:()=>null},preventDefault(){}};
  stage.onpointerdown(event);
  stage.onpointermove({...event,clientX:330,clientY:220});
  assert.match(img.style.transform,/translate3d\(130px,70px,0\) scale\(1.25\)/);
  assert.equal(img.style.transition,'none');
  stage.onpointerup(event);
  stage.onpointermove(event);
  assert.match(img.style.transform,/translate3d\(130px,70px,0\)/);
});
test('image preview from another workspace never gets library actions',async()=>{
  const h=harness(),{$,log}=h;
  await h.context.StudioImages.open('/media/photo.png','photo.png');
  assert.ok($('shelfLightbox').classList.contains('ms-preview-only'));
  assert.equal(log.drag.length+log.notes.length+log.reads.length+log.writes.length,0);
  assert.ok($('shelfDetailPanel').hidden);
  h.key('Escape');
  assert.ok(!$('shelfLightbox').classList.contains('ms-preview-only'));
});
