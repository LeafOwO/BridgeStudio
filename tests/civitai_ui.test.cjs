'use strict';
// Offline UI contract tests. Execute the actual classic script; no network or user data.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const read = name => readFileSync(join(__dirname,'..','plugins','civitai_hub','static',name),'utf8');
const html = read('index.html'), js = read('app.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
const status = {host:'com',configured:true,verified:true,username:'Example',account_id:'7',revision:'rev',verified_at:1730000000,remembered:false,fallback:true};
const image = {id:41,source:{site:'civitai.com'},source_site:'com',source_url:'https://civitai.com/images/41',
  image_ticket:'image-41',preview_ticket:'p/1',positive:'<img src=x onerror=alert(0)>',negative:'test',model:{name:'A'},sampler:{seed_text:'18446744073709551615'}};
const task = {action_id:'one',label:'领取',type:'claim',doable:true,blocked:false,planned_count:1,side_effect:'领取奖励',target_summary:'当前账号'};
const scan = {scan_id:'scan',account_revision:'rev',utc_day:'2026-12-14',capabilities:{claim:true},tasks:[task],balance_blue:75,rewards:{by_action:{claim:12}}};
const ack = {ticket:'write-ticket',run_id:'r-19',tasks:[task]};

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {}; this.value = ''; this.own = '';
    this.checked = this.disabled = this.hidden = false; this.classList = {add(){},remove(){}};
  }
  set textContent(v) { this.own = String(v); this.children = []; }
  get textContent() { return this.own + this.children.map(c => c.textContent).join(' '); }
  get childElementCount() { return this.children.length; }
  get options() { return this.children; }
  setAttribute(k,v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  append(...nodes) { this.children.push(...nodes); }
  add(option) { this.append(option); }
  replaceChildren(...nodes) { this.own = ''; this.children = nodes; }
  querySelector(selector) { assert.equal(selector,'details'); return this.details ||= {}; }
  find(tag) { return this.children.flatMap(n => [...(n.tag === tag ? [n] : []),...n.find(tag)]); }
  focus() {}
  scrollIntoView() {}
}
async function ui(routes = {}) {
  const elements = new Map(), calls = [], unexpected = [], listeners = {};
  for (const [tag,kind,id] of html.matchAll(/<(\w+)\b[^>]*\bid="([\w-]+)"[^>]*>/g)) {
    const node = new Element(kind);
    for (const a of ['checked','disabled','hidden']) node[a] = new RegExp(`\\b${a}\\b`).test(tag);
    elements.set(id,node);
  }
  const $ = id => { assert.ok(elements.has(id),'unknown element '+id); return elements.get(id); };
  for (const id of ['mode','sort','period','modelType']) $(id).value = html.split(`id="${id}"`)[1].match(/<option value="([^"]*)"/)[1];
  const parent = {agentBridgePanels:{current:()=> 'civitai_hub'}};
  const document = {createElement:t=>new Element(t),getElementById:$,addEventListener(){}};
  const location = new URL('http://127.0.0.1:9988/plugin/civitai_hub/');
  const window = {parent,scrollTo(){},confirm:()=>true,addEventListener:(type,fn)=>{listeners[type]=fn;}};
  const handlers = {status, ...routes};
  async function fetch(url,opts) {
    const path = url === '/api/workflows' ? 'workflows' : url.replace(/^\/api\/civitai_hub\//,'');
    const body = opts.body === undefined ? undefined : JSON.parse(opts.body);
    calls.push({url,path,body,opts,keyAtSend:$('accountKey').value});
    if (!Object.hasOwn(handlers,path)) { unexpected.push(path); throw Error('unmocked request'); }
    const handler = handlers[path];
    const data = typeof handler === 'function' ? await handler(body) : handler;
    return {ok:!data.error,status:data.error ? 400 : 200,json:async()=>data.error ? {ok:false,error:data.error} : {ok:true,data}};
  }
  function Option(label,val) { const n = new Element('option'); n.value = val; n.textContent = label; return n; }
  vm.runInNewContext(js,{document,window,location,parent,URL,Option,fetch,AbortSignal},{filename:'civitai_hub/app.js'});
  await tick();
  const click = id => $(id).onclick();
  const send = id => $(id).onsubmit({preventDefault(){}});
  const check = () => {
    assert.deepEqual(unexpected,[]);
    for (const {url,opts} of calls) {
      assert.match(url,/^\/api\/(?:civitai_hub\/|workflows$)/);
      assert.equal(opts.mode,'same-origin'); assert.equal(opts.credentials,'same-origin');
      assert.equal(opts.cache,'no-store'); assert.equal(opts.redirect,'error');
    }
  };
  return {$,click,send,calls,handlers,check,last:()=>calls.at(-1),parent,location,listeners,window};
}

test('static: unique controls, no storage or unsafe HTML, self-only media, responsive theme', () => {
  const ids = [...html.matchAll(/\bid="([\w-]+)"/g)].map(m=>m[1]);
  assert.equal(ids.length,new Set(ids).size);
  for (const m of js.matchAll(/(?:\$|value|note)\('([\w-]+)'(?=\s*[,\)])/g)) assert.ok(ids.includes(m[1]),m[1]);
  for (const tab of ['Explore','Styles','Buzz','Account']) assert.ok(ids.includes('open'+tab),tab);
  assert.match(html,/type="password" id="accountKey"/); assert.doesNotMatch(html,/id="host"|<img\b/);
  assert.match(html,/img-src 'self'; connect-src 'self'/);
  assert.doesNotMatch(js,/innerHTML|outerHTML|insertAdjacentHTML|localStorage|sessionStorage|indexedDB|document\.cookie|eval\(/);
  assert.match(read('app.css'),/@media \(max-width:640px\)/); assert.match(read('app.css'),/var\(--accent\)/);
});

test('account: trusted parent, official only, immediate clear, rejected key can be retried without reflecting it', async () => {
  const h = await ui({settings:{error:{code:'invalid_key',message:'错误 fake-input'}}});
  const {$,click,parent,location,listeners} = h;
  const message = {origin:location.origin,source:parent,data:{type:'bridge.civitai.account'}};
  listeners.message({...message,origin:'https://example.invalid'}); listeners.message({...message,source:{}});
  assert.equal($('account').hidden,true);
  listeners.message(message); await tick(); assert.equal($('account').hidden,false);
  assert.match($('accountState').textContent,/Example.*已验证.*验证时间.*仅本进程/);
  $('accountKey').value = 'fake-input'; $('remember').checked = true;
  const pending = click('saveAccount'); assert.equal($('accountKey').value,''); assert.equal(h.last().keyAtSend,'');
  await pending;
  assert.equal(h.last().path,'settings'); assert.equal(h.last().opts.method,'POST');
  assert.deepEqual(h.last().body,{host:'com',key:'fake-input',remember:true,clear_key:false});
  assert.equal($('credentials').disabled,false); assert.doesNotMatch($('accountNote').textContent,/fake-input/);
  h.handlers.settings = {...status,remembered:true,fallback:false,key_mask:'not-for-display'};
  $('accountKey').value = 'replacement'; await click('saveAccount');
  assert.match($('accountState').textContent,/已记住/); assert.doesNotMatch($('accountState').textContent,/replacement|not-for-display/);
  $('accountKey').value = 'discard'; await click('clearAccount');
  assert.deepEqual(h.last().body,{host:'com',key:'',remember:false,clear_key:true});
  assert.ok(h.calls.every(c=>!c.url.includes('fake-input'))); h.check();
});

test('search: mirror opt-in, prompt defaults, exclusive cursor/page and version-specific filters', async () => {
  const h = await ui({images:{items:[],next_cursor:'abc',next_page:2},models:{items:[{id:8,name:'Model',source_site:'red',versions:[{version_id:9,name:'new',base_model:'XL',words:['trigger']}]}],next_page:3}});
  const {$,click,send,last} = h;
  $('query').value = 'needle'; await send('searchForm');
  assert.equal(last().body.q,'needle'); assert.equal(last().body.has_prompt,true); assert.equal(last().body.allow_mirror,false);
  assert.equal(last().body.page,1); assert.ok(!('cursor' in last().body));
  h.handlers.images = {items:[image],next_page:4}; await click('next');
  assert.equal(last().body.cursor,'abc'); assert.ok(!('page' in last().body));
  await click('next'); assert.equal(last().body.page,4); assert.ok(!('cursor' in last().body));
  $('modelType').value = 'LORA'; await click('searchModels');
  assert.equal(last().body.allow_mirror,false); assert.equal($('cards').childElementCount,0);
  $('allowMirror').checked = true; $('allowMirror').onchange(); await click('searchModels');
  assert.deepEqual(last().body,{types:['LORA'],q:'needle',allow_mirror:true,page:1});
  assert.match($('cards').textContent,/new.*XL.*trigger.*镜像/);
  await click('next'); assert.equal(last().body.page,3);
  await $('cards').find('button')[0].onclick();
  assert.equal(last().path,'images'); assert.equal(last().body.model_id,8); assert.equal(last().body.version_id,9);
  assert.equal(last().body.q,''); assert.equal(last().body.allow_mirror,true); h.check();
});

async function detail(routes = {}) {
  const h = await ui({images:{items:[image]},image,workflows:{workflows:[{id:'wf'}]},...routes});
  await h.send('searchForm'); await h.$('cards').find('button')[0].onclick(); await tick();
  h.$('workflow').value = 'wf'; return h;
}
test('image ticket, plain metadata, default prompt and full mapping rejection invalidate previous confirmation', async () => {
  const preview = {preview_id:'plan',workflow:'wf',effective_params:{positive:'line'},submitted:false};
  const h = await detail({'generate/preview':preview,'generate/submit':{status:'unknown'}});
  assert.equal(h.$('workflow').value,'wf');
  const {$,click,last} = h;
  assert.deepEqual(h.calls.find(c=>c.path==='image').body,{id:41,source:image.source,image_ticket:'image-41'});
  assert.equal($('artwork').find('img')[0].src,'/api/civitai_hub/preview?ticket=p%2F1');
  assert.match($('metadata').textContent,/18446744073709551615.*<img src=x/); assert.equal($('metadata').find('img').length,0);
  await click('quickPreview'); assert.deepEqual(last().body,{workflow:'wf',image_ticket:'image-41',options:{mode:'prompt'}});
  assert.equal($('submitJob').disabled,false);
  $('mode').value='full'; $('mode').onchange(); assert.equal($('submitJob').disabled,true);
  h.handlers['generate/preview'] = {error:{code:'mapping_missing',message:'工作流缺少负向提示词映射'}};
  await click('preview'); assert.deepEqual(last().body.options,{mode:'full'});
  assert.match($('generateNote').textContent,/缺少负向提示词映射/); assert.equal($('submitJob').disabled,true);
  h.handlers['generate/preview'] = preview; await click('preview'); await click('submitJob'); await click('submitJob');
  assert.deepEqual(last().body,{preview_id:'plan',confirm:true}); assert.equal(h.calls.filter(c=>c.path==='generate/submit').length,1);
  assert.match($('generateNote').textContent,/未知/); h.check();
});

test('styles work without images, use opaque scope and next_offset; model lookup requires explicit click',async () => {
  const h = await ui({styles:{items:[],next_offset:30},style_candidates:{items:[{type:'lora',name:'Ink'}]},models:{items:[]}});
  const {$,click,last} = h;
  click('openStyles'); assert.equal($('stylesPage').hidden,false);
  $('styleQuery').value='local'; await h.send('styleForm'); assert.equal($('nextStyles').hidden,false);
  h.handlers.styles = {items:[{id:3,name:'Study'}],scope:'opaque/scope'};
  await click('nextStyles'); assert.deepEqual(last().body,{q:'local',offset:30,limit:30});
  const pick = $('styles').find('button')[0]; assert.equal(pick.disabled,false); await pick.onclick();
  assert.deepEqual(last().body,{asset_id:3,scope:'opaque/scope'});
  assert.equal(h.calls.some(c=>['images','models'].includes(c.path)),false);
  await $('candidates').find('button')[0].onclick(); assert.equal(last().path,'models'); assert.equal(last().body.q,'Ink');
  assert.equal(last().body.allow_mirror,false); assert.equal($('explore').hidden,false); h.check();
});

test('contribution requires a selected enabled library and distinguishes duplicate from source record failure',async () => {
  const h = await detail({libraries:{libraries:[{id:'x',enabled:false},{id:'lib',enabled:true}]},contribute:{id:25,duplicate:true,source_record:{saved:false}}});
  await h.click('loadLibraries'); const boxes = h.$('libraries').find('input'); assert.equal(boxes.length,1);
  await h.click('contribute'); assert.equal(h.last().path,'libraries');
  boxes[0].checked=true; await h.click('contribute'); assert.deepEqual(h.last().body.targets,['lib']);
  assert.equal(h.last().body.confirm,true); assert.match(h.$('archiveNote').textContent,/已存在.*#25.*来源记录未保存/); h.check();
});

async function buzz(handlers={}) {
  const h = await ui({'buzz/scan':scan,'buzz/confirm':ack,'buzz/execute':{status:'unknown'},...handlers});
  h.click('openBuzz'); await h.click('scan'); return h;
}
function pick(h) { const box = h.$('tasks').find('input')[0]; assert.equal(box.checked,false); assert.equal(box.disabled,false); box.checked = true; box.onchange(); }
test('Blue Buzz scans empty by default, validates manual targets and surfaces reasons with a manual official link',async () => {
  const h = await buzz(); const {$,click,last} = h;
  assert.deepEqual(last().body,{account_id:'7',host:'com',targets:{}}); assert.equal($('execute').disabled,true);
  assert.match($('rewards').textContent,/75.*12/); pick(h);
  $('targetImages').value='1 2'; $('targetImages').oninput(); assert.equal($('execute').disabled,true);
  $('targetAuthors').value='10 Ada\n20 Lin'; await click('scan');
  assert.deepEqual(last().body.targets,{images:[1,2],authors:[{id:10,username:'Ada'},{id:20,username:'Lin'}]});
  const count=h.calls.length; $('targetImages').value='-1'; await click('scan'); assert.equal(h.calls.length,count);
  $('targetImages').value=''; h.handlers['buzz/scan'] = {status:'blocked',blocked:['identity_unknown']}; await click('scan');
  assert.equal($('manual').hidden,false); assert.match($('blockedReason').textContent,/核实账号/);
  assert.match(html,/href="https:\/\/civitai\.com\/" target="_blank" rel="noopener noreferrer"/); h.check();
});

test('Blue Buzz binds confirmation to checked actions, stores run ID before execute and never replays an unknown result',async () => {
  const h = await buzz({'buzz/status?run_id=r-19':{status:'succeeded',run_id:'r-19'}});
  const {$,click} = h; pick(h); h.window.confirm = () => false; await click('execute'); assert.equal(h.last().path,'buzz/scan');
  h.window.confirm = () => true; await click('execute');
  assert.deepEqual(h.calls.at(-2).body,{scan_id:'scan',actions:[{action_id:'one',checked:true}],confirm:true});
  assert.deepEqual(h.last().body,{ticket:'write-ticket'}); assert.equal($('runId').value,'r-19');
  assert.equal($('cancelBuzz').disabled,true); assert.equal($('scan').disabled,false); assert.match($('buzzNote').textContent,/未知/);
  await click('execute'); assert.equal(h.calls.filter(c=>c.path==='buzz/execute').length,1);
  await click('checkBuzz'); assert.equal(h.last().body,undefined); assert.equal(h.last().path,'buzz/status?run_id=r-19');
  assert.equal(h.calls.some(c=>c.url.includes('write-ticket')),false); assert.match($('buzzNote').textContent,/成功/); h.check();
});

test('cancel uses the ticket once; a late response does not undo cancellation',async () => {
  let finish;
  const h = await buzz({'buzz/execute':()=>new Promise(resolve=>{finish=resolve;}),'buzz/cancel':{status:'canceled'}});
  pick(h); const pending = h.click('execute'); await tick();
  assert.equal(h.$('runId').value,'r-19'); assert.equal(h.$('cancelBuzz').disabled,false);
  await h.click('cancelBuzz'); await h.click('cancelBuzz'); assert.deepEqual(h.last().body,{ticket:'write-ticket'});
  assert.equal(h.calls.filter(c=>c.path==='buzz/cancel').length,1);
  finish({status:'running'}); await pending; assert.match(h.$('buzzNote').textContent,/取消/); assert.equal(h.$('scan').disabled,false); h.check();
});

test('invalid confirmation is blocked and all documented terminal states unlock new scans, not resubmission',async () => {
  const h = await buzz({'buzz/confirm':{...ack,tasks:[{...task,action_id:'changed'}]}});
  pick(h); await h.click('execute'); assert.equal(h.last().path,'buzz/confirm'); assert.match(h.$('buzzNote').textContent,/阻断/);
  h.handlers['buzz/confirm'] = ack;
  for (const state of ['succeeded','partial','blocked','expired','canceled','unknown']) {
    h.handlers['buzz/execute'] = {status:state}; await h.click('scan'); pick(h); await h.click('execute');
    assert.equal(h.last().path,'buzz/execute'); assert.equal(h.$('execute').disabled,true);
    assert.equal(h.$('scan').disabled,false); assert.equal(h.$('cancelBuzz').disabled,true);
  }
  h.check();
});
