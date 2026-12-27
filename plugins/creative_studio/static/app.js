'use strict';
const M=CreativeModel,$=id=>document.getElementById(id),modal=$('modal');
const bridge=new BridgeSDK.BridgeChannel(window.parent);
const S={rev:0,doc:null,mode:'写词',selection:new Set(),config:{models:[]},picked:null,inbox:[],drafts:{},pending:{},chat:{},tool:'系列'};
let dirty=false,saving=null,delay,toastTime,reason='编辑',conflict=false;
const run=fn=>async(...args)=>{try{return await fn(...args);}catch(e){notify(e.message||String(e));}};
function el(tag,cls='',...children){
  const n=document.createElement(tag);n.className=cls;
  for(const c of children.flat())if(c!=null&&c!==false)n.append(c);
  return n;
}
const div=(...a)=>el('div','',...a),row=(...a)=>el('div','row',...a),hint=t=>el('span','hint',t);
function btn(t,fn,cls='',title=t){
  const b=el('button',cls,t);b.title=title;b.type='button';b.onclick=run(fn);dressButton(b,t,title);return b;
}
function field(value,placeholder,fn,type='text'){
  const a=el(type==='area'?'textarea':'input');
  if(type!=='area')a.type=type;
  a.value=value??'';a.placeholder=placeholder;a.setAttribute('aria-label',placeholder);
  a.oninput=()=>fn(a.value,a);return a;
}
const area=(v,h,f=()=>{})=>field(v,h,f,'area');
function select(options,value,fn,label='选择'){
  const a=el('select');a.setAttribute('aria-label',label);
  for(const item of options){
    const [v,t]=Array.isArray(item)?item:[item,item];
    const op=el('option','',t);op.value=v;a.append(op);
  }
  if(value!=null) a.value=value;
  a.onchange=run(()=>fn(a.value));return a;
}
function check(title,value,fn){
  const box=el('input');box.type='checkbox';box.checked=!!value;box.onchange=run(()=>fn(box.checked));
  return el('label','row',box,title);
}
function notify(t){
  if(modal.open){
    let alert=$('dialogAlert');
    if(!alert){alert=el('div','dialogAlert');alert.id='dialogAlert';$('body').prepend(alert);}
    alert.textContent=t;return;
  }
  $('toast').hidden=false;$('toast').textContent=t;clearTimeout(toastTime);
  toastTime=setTimeout(()=>$('toast').hidden=true,5000);
}
function dialog(t,...nodes){
  $('caption').textContent=t;$('body').replaceChildren(...nodes);
  if(!modal.open)modal.showModal();
}
$('close').onclick=()=>modal.close();
function download(filename,value){
  const a=el('a');a.download=filename;
  a.href=URL.createObjectURL(value instanceof Blob?value:new Blob([value],{type:'application/json'}));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),6000);
}
function pick(accept,fn){
  const f=el('input');f.type='file';f.accept=accept;
  f.onchange=run(async()=>{if(f.files[0]) await fn(f.files[0]);});f.click();
}
const api=(op,p={})=>BridgeSDK.api('/api/creative_studio/'+op,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});
const status=t=>$('status').textContent=t;
function change(label='编辑',rerender=false){
  dirty=true;reason=label;status('保存中');clearTimeout(delay);delay=setTimeout(run(flush),650);
  if(rerender)render();else preview();
}
async function flush(){
  clearTimeout(delay);
  while(saving)await saving;
  if(conflict)throw Error('版本冲突，请先导出当前副本');
  if(!dirty)return;
  dirty=false;
  const payload={doc:S.doc,rev:S.rev,label:reason};
  saving=api('save',payload).then(r=>{S.rev=r.rev;status(dirty?'保存中':'已保存 · '+S.rev);}).catch(e=>{
    dirty=true;conflict=e.code==='conflict';status('未保存');throw e;
  }).finally(()=>saving=null);
  await saving;
  if(dirty)await flush();
}
window.addEventListener('beforeunload',e=>{if(dirty||saving){e.preventDefault();e.returnValue='';}});
function go(s,p){
  if(S.s!==s)S.attachment=null;
  S.s=s;S.p=p||s.pages[0];S.picked=null;
  if(!s.pages.some(x=>S.selection.has(x.id)))S.selection.clear();
  render();
}
function newSeries(){
  const title=prompt('系列名称','新系列');if(!title)return;
  const s=M.series(title);S.doc.series.push(s);go(s);change('新建系列');
}
function newPage(copy=false){
  const s=S.s,pg=copy?M.duplicate(S.p):M.page('第 '+(s.pages.length+1)+' 页');
  s.pages.push(pg);go(s,pg);change('新增页面');
}
function move(arr,index,delta){
  const j=index+delta;if(j<0||j>=arr.length)return;
  arr.splice(j,0,arr.splice(index,1)[0]);change('调整顺序',true);
}
function draggable(node,arr,index){
  node.draggable=true;
  node.ondragstart=e=>{S.drag={arr,index};e.dataTransfer.setData('text/plain',String(index));};
  node.ondragover=e=>{if(S.drag?.arr===arr)e.preventDefault();};
  node.ondrop=e=>{if(S.drag?.arr===arr){e.preventDefault();move(arr,S.drag.index,index-S.drag.index);S.drag=null;}};
  node.ondragend=()=>S.drag=null;
}
function pageMenu(){
  const s=S.s,p=S.p;
  const name=field(p.title,'页面名称',v=>{p.title=v;change('重命名');drawPages();});
  const dest=select(S.doc.series.map(t=>[t.id,t.title]),s.id,()=>{});
  dialog('页面管理',name,row(btn('复制本页',()=>{modal.close();newPage(true);}),btn('删除本页',()=>{
    if(s.pages.length<2 || [...p.sections,...p.boxes,...p.panels].some(x=>x.locked))throw Error('请保留一页并先解锁内容');
    if(confirm('确认移除此页？')){s.pages.splice(s.pages.indexOf(p),1);modal.close();go(s);change('删除页面');}
  },'danger')),row(dest,btn('移入此系列',()=>{
    if(dest.value===s.id || s.pages.length<2)return notify('需要不同系列，且当前系列至少留一页');
    const to=S.doc.series.find(x=>x.id===dest.value);s.pages.splice(s.pages.indexOf(p),1);to.pages.push(p);
    modal.close();go(to,p);change('移动页面');
  })));
}
function drawPages(){
  const s=S.s;
  const tabs=s.pages.map((p,i)=>{
    const b=btn(p.title||'未命名',e=>{
      if(e.ctrlKey||e.metaKey){S.selection.has(p.id)?S.selection.delete(p.id):S.selection.add(p.id);drawPages();preview();}
      else go(s,p);
    },(p===S.p?'active ':'')+(S.selection.has(p.id)?'checked':''));
    b.ondblclick=pageMenu;draggable(b,s.pages,i);return b;
  });
  $('pages').replaceChildren(...tabs,btn('＋',()=>newPage(),'','新建页面'),btn('···',pageMenu,'','管理当前页面'));
}
function addText(t,title='补充'){
  if(!t.trim())return;
  S.p.sections.push(M.section(title,t));S.mode='写词';change('添加段落',true);
}
function output(){
  if(S.mode==='区域')return JSON.stringify(M.layout(S.s,S.p),null,2);
  if(S.mode==='分镜')return storyboard(S.s,S.p);
  return M.positive(S.s,S.p);
}
function preview(){
  if(!S.p)return;
  $('preview').textContent=output()||'最终提示词';
  const count=S.s.pages.filter(p=>S.selection.has(p.id)).length;
  $('actions').replaceChildren(btn('工作流',()=>workflowPicker()),btn('复制',async()=>{await navigator.clipboard.writeText(output());notify('已复制');}),
    btn('导出',()=>download(S.p.title+(S.mode==='区域'?'.json':'.txt'),output())),
    btn('写入创作台',()=>send(false)),btn(count?'选中出图 · '+count:'本页出图',()=>send(true),'primary'));
}
function editor(){
  const pg=S.p,root=$('editor');root.replaceChildren();
  if(S.mode==='区域'||S.mode==='分镜')return drawCanvas(root,S.mode==='分镜');
  if(S.mode==='反推')return visionView(root);
  root.append(row(el('strong','grow','正向提示词'),btn('＋ 分段',()=>{pg.sections.push(M.section());change('新建段落',true);}),
    btn('合并',()=>{
      if(pg.sections.some(x=>x.locked))throw Error('请先解锁各段');
      pg.sections=[M.section('正文',pg.sections.map(x=>x.text).join('\n'))];change('合并段落',true);
    }),btn('自动分段',()=>{
      if(pg.sections.some(x=>x.locked))throw Error('请先解锁各段');
      pg.sections=pg.sections.flatMap(x=>/^【/m.test(x.text)?M.splitSections(x.text):[x]);change('分段',true);
    })));
  pg.sections.forEach((x,i)=>{
    const a=area(x.text,'输入'+x.title+'描述…',v=>{x.text=v;delete x.translation;change();});
    a.readOnly=x.locked;
    const title=field(x.title,'段名',v=>{x.title=v;change();});title.disabled=x.locked;
    const tools=row(title,btn('↑',()=>move(pg.sections,i,-1),'','上移'),btn('↓',()=>move(pg.sections,i,1),'','下移'),
      btn(x.locked?'已锁定':'锁定',async()=>{
        await flush();
        const {selectionStart:l,selectionEnd:r}=a;
        if(!x.locked&&l<r&&(l||r<x.text.length)){
          const parts=[M.section(x.title,x.text.slice(0,l)),{...M.section(x.title,x.text.slice(l,r)),locked:true},M.section(x.title,x.text.slice(r))];
          pg.sections.splice(i,1,...parts.filter(v=>v.text));
        }else x.locked=!x.locked;
        change('更新锁定',true);await flush();
      },x.locked?'active':''),btn('润色',()=>assistSection(x,a,false)),btn('翻译',()=>assistSection(x,a,true)),
      btn('×',()=>{if(x.locked||pg.sections.length<2)return notify('保留一段并先解锁');
        pg.sections.splice(i,1);change('删除段落',true);},'','删除段落'));
    draggable(tools,pg.sections,i);
    const box=el('section','segment',tools,a);
    if(x.translation)box.append(el('div','translation',x.translation));
    root.append(box);
  });
  root.append(el('strong','sub','反向提示词'),area(pg.negative,'留空时沿用创作台设置',v=>{pg.negative=v;change();}));
}
function render(){
  $('modes').replaceChildren(...['写词',...(S.pre?.available?['构图']:[]),'区域','分镜','反推'].map(t=>btn(t,()=>switchMode(t),S.mode===t?'active':'')));
  syncSceneDesk();
  drawPages();library();editor();assistant();preview();
}
async function revisions(){
  await flush();const data=await api('history');
  dialog('版本记录',...data.items.map(x=>btn('#'+x.id+'  ←  '+x.parent+'    '+x.title+'    '+new Date(x.stamp*1000).toLocaleString(),async()=>{
    if(confirm('切回这个版本？现有记录将保留。')){
      const r=await api('save',{restore:x.id,rev:S.rev});modal.close();install(r);
    }
  },x.id===S.rev?'active line':'line')));
}
function storyboard(s,p){
  const rows=p.panels.filter(x=>!x.hidden);
  if(p.rtl)rows.reverse();
  return [M.positive(s,p),...rows.map((x,i)=>[i+1,x.shot,x.character,x.text,x.dialogue].filter(Boolean).join(' '))].join('\n');
}
async function send(generating){
  await flush();const rev=S.rev;
  const info=await bridge.request('creative.inspect',{}),pg=S.p,s=S.s,mode=S.mode;
  const params=structuredClone(info.params),wf=info.workflow;
  if(mode==='区域'&&params.quality_prefix)throw Error('发送布局前请在创作台清空外部质量前缀');
  if(!generating){
    if(confirm('将当前内容写入 '+wf+' 的本次草稿？'))await bridge.request('creative.fill',{ticket:info.ticket,text:output(),negative:pg.negative});
    return;
  }
  const chosen=s.pages.filter(p=>S.selection.has(p.id));
  if(!info.online)throw Error('ComfyUI 离线，当前可以保存、回填或导出文稿');
  const plan=(chosen.length?chosen:[pg]).map(p=>{
    const layout=mode==='区域'?JSON.stringify(M.layout(s,p)):null;
    const prompt=mode==='分镜'?storyboard(s,p):null;
    const value=layout||prompt||M.positive(s,p);
    if(!value.trim())throw Error(p.title+' 没有可用的提示词');
    const args={...params,[info.slot]:value};
    if(layout)delete args.__studio_words;
    if(p.negative&&info.negative)args.negative=p.negative;
    return {id:M.id(),page:p.id,rev,workflow:wf,params:args,layout,prompt,title:p.title,confirm:true};
  });
  const commit=btn('确认提交 '+plan.length+' 页',async()=>{
    commit.disabled=true;
    try{
      await flush();if(S.rev!==rev)throw Error('请重新预览');
      const now=await bridge.request('creative.inspect',{});
      if(now.workflow!==wf||JSON.stringify(now.params)!==JSON.stringify(params))throw Error('创作台已变化，请重新预览');
      for(const p of plan){
        const result=await api('submit',p);
        $('body').append(div(p.title+' · '+jobLabel(result.status)));
      }
      await jobsView();
    }catch(e){notify(e.message+'，请先核对出图记录');}
  },'primary');
  dialog('出图确认 · '+wf,hint('按页序提交，使用下列参数。真实节点和模型尚未验证。'),
    ...plan.map(x=>el('pre','',x.title+'\n'+JSON.stringify(x.params,null,2))),commit);
}
const jobLabel=k=>({queued:'已排队',uncertain:'回执未知，请先核对',failed:'未提交',error:'失败',done:'已完成',cancelled:'已取消'})[k]||k;
async function jobsView(offset=0){
  const {items}=await api('jobs',{offset});
  dialog('出图记录',...items.map(j=>{
    const line=el('details','',el('summary','',j.title+'  ·  '+jobLabel(j.status)+'  ·  '+j.workflow+'   #'+j.rev),
      el('pre','',JSON.stringify(j.params,null,2)));
    if(j.prompt_id)line.append(hint(j.prompt_id),btn('更新结果',async()=>{await api('refresh',{id:j.id});await jobsView(offset);}));
    if(!j.retry_id&&['failed','error'].includes(j.status))line.append(btn('重试本页',async()=>{
      if(confirm('确认使用原参数再次提交？')){await api('submit',{id:M.id(),retry:j.id,confirm:true});await jobsView();}
    }));
    for(const path of j.outputs){const a=el('a','line',path);a.href='/api/image?path='+encodeURIComponent(path);a.target='_blank';a.rel='noopener';line.append(a);}
    line.append(btn('恢复为新页',()=>{modal.close();const p=M.page(j.title+' · 记录');p.sections=[M.section('当时的提示词',j.text||j.params.positive||'')];p.negative=j.params.negative||'';S.s.pages.push(p);S.mode='写词';go(S.s,p);change('恢复出图稿');}));
    return line;
  }),!items.length?hint('暂无记录'):div(),row(offset?btn('上一页',()=>jobsView(offset-100)):null,items.length===100?btn('下一页',()=>jobsView(offset+100)):null));
}
function install(r){
  S.doc=r.doc;S.rev=r.rev;S.inbox=r.suggestions||S.inbox;S.selection.clear();
  go(S.doc.series.find(s=>!s.archived)||S.doc.series[0]);status('已保存 · '+S.rev);
}
async function boot(){
  S.config=await api('settings');await discoverCreativeTools();install(await api('state'));
  bridge.post('creative.ready',{});
  $('commands').replaceChildren(btn('资料',()=>document.body.classList.toggle('toggleLeft')),
    btn('历史',revisions),btn('出图记录',()=>jobsView()),btn('AI',()=>document.body.classList.toggle('toggleRight')),
    btn('设置',settingsView));
}
window.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();run(flush)();}
});
boot().catch(e=>{status('未连接');$('editor').append(hint(e.message),btn('重试',()=>location.reload()));});
