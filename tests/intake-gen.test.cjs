// Offline classic-script tests for intake app-gen preview URL handling.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const test=require('node:test');
const source=readFileSync(join(__dirname,'../plugins/intake/static/app-gen.js'),'utf8');

class El {
  constructor(tag){
    this.tag=tag;this.className='';this.children=[];this.parentNode=null;
    this.attrs={};this.listeners={};this.disabled=false;this.title='';this._text='';
    this.src='';
  }
  appendChild(node){node.parentNode=this;this.children.push(node);return node;}
  removeChild(node){const i=this.children.indexOf(node);if(i>=0)this.children.splice(i,1);node.parentNode=null;}
  addEventListener(type,fn){(this.listeners[type]||(this.listeners[type]=[])).push(fn);}
  set textContent(value){this._text=String(value);this.children=[];}
  get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set className(value){this._className=String(value);}
  get className(){return this._className||'';}
  all(){return [this,...this.children.flatMap(c=>c.all())];}
  buttons(label){return this.all().filter(e=>e.tag==='button'&&e.textContent===label);}
}

const ORIGIN='https://studio.invalid';
function harness(){
  const calls={toasts:[],previews:[],downloads:[]};
  const el=(tag,className,text)=>{
    const node=new El(tag);
    if(className)node.className=className;
    if(text!=null)node.textContent=text;
    return node;
  };
  const context=vm.createContext({
    el,URL,location:{origin:ORIGIN},
    baseName:value=>String(value||'').split('/').pop(),
    withToken:url=>String(url||''),
    safePreviewUrl:url=>{
      const raw=String(url||'').trim();
      if(!raw)return '';
      if(raw.startsWith('/'))return raw.startsWith('//')?'':raw;
      try{const parsed=new URL(raw,ORIGIN);return parsed.origin===ORIGIN?parsed.pathname+parsed.search:'';}
      catch(error){return '';}
    },
    document:{createElement:tag=>new El(tag)},
    toast:(message,kind)=>calls.toasts.push([message,kind]),
    openPreview:(url,name)=>calls.previews.push([url,name]),
    downloadViaFetch:(url,name)=>calls.downloads.push([url,name]),
    console,
  });
  vm.runInContext(source,context);
  return {context,calls};
}

test('imageRelPath keeps legacy /api/image paths and rejects new proxy/temp routes',()=>{
  const {context}=harness();
  assert.equal(context.imageRelPath({url:'/api/image?path=album%2Fpic.png'}),'album/pic.png');
  assert.equal(context.imageRelPath({url:'/api/image?path=album%2Fpic.png',type:'output'}),'album/pic.png');
  assert.equal(context.imageRelPath({type:'temp',url:'/api/job/file?type=temp&filename=a.png&subfolder=%2F','filename':'a.png'}),'');
  assert.equal(context.imageRelPath({type:'output',url:'/api/job/file?type=output&filename=missing.png&subfolder=no','filename':'missing.png','subfolder':'no'}),'');
  assert.equal(context.imageRelPath({url:'/api/progress/preview?id=abc&rev=1','filename':'a.png'}),'');
  assert.equal(context.imageRelPath({url:'https://comfy.invalid/view?filename=a.png&type=temp','path':'album/x.png'}),'album/x.png');
  assert.equal(context.imageRelPath({subfolder:'album',filename:'y.png'}),'album/y.png');
});

test('genImageCard renders temp preview URL and disables local import/download',()=>{
  const {context,calls}=harness();
  const url='/api/job/file?type=temp&filename=prev.png&subfolder=';
  const card=context.genImageCard({type:'temp',preview:true,filename:'prev.png',name:'prev.png',url});
  const nodes=card.all();
  const img=nodes.find(e=>e.tag==='img');
  assert.ok(img);
  assert.equal(img.src,url);
  assert.equal(card.buttons('导入画风库')[0].disabled,true);
  assert.equal(card.buttons('导入提示词库')[0].disabled,true);
  assert.equal(card.buttons('下载')[0].disabled,true);
  assert.match(card.buttons('导入画风库')[0].title,/无法导入\/下载/);
  card.buttons('预览')[0].listeners.click[0]();
  assert.deepEqual(calls.previews,[[url,'prev.png']]);
  assert.equal(calls.downloads.length,0);
});

test('genImageCard keeps local output path actions and rejects unsafe external URLs',()=>{
  const {context,calls}=harness();
  const card=context.genImageCard({filename:'pic.png',url:'/api/image?path=album%2Fpic.png'});
  const img=card.all().find(e=>e.tag==='img');
  assert.equal(img.src,'/api/image?path=album%2Fpic.png');
  assert.equal(card.buttons('导入画风库')[0].disabled,false);
  card.buttons('下载')[0].listeners.click[0]();
  assert.deepEqual(calls.downloads,[['/api/intake/export?kind=image&path=album%2Fpic.png','pic.png']]);
  const remote=context.genImageCard({name:'remote',url:'https://evil.invalid/x.png'});
  assert.equal(remote.all().find(e=>e.tag==='img'),undefined);
  remote.buttons('预览')[0].listeners.click[0]();
  assert.equal(calls.previews.length,0);
  assert.match(calls.toasts.at(-1)[0],/没有可用地址/);
});
