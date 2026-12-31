'use strict';
const M=CreativeModel,$=id=>document.getElementById(id),modal=$('modal');
const bridge=new BridgeSDK.BridgeChannel(window.parent);
const testCenter=window.parent.agentBridgePanels?.list().some(p=>p.id==='extractor')&&window.parent.TestCenter;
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
  if(S.s!==s){S.attachment=null;S.side=false;S.sideChat=null;}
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
  if(!M.validPrompt(t))return notify('正文无效或超过 100 万字');
  if(!t.trim())return;
  S.p.sections.push(M.section(title,t));S.mode='写词';change('添加段落',true);
}
function testButton(positive){
  if(!testCenter)return null;
  return btn('发到测试中心',async()=>{
    if(S.task)throw Error('请先结束当前 AI 对话');
    const page=S.p;
    await flush();
    if(page!==S.p)throw Error('页面已变化，请重新选择');
    const data=positive==null?{positive:M.positive(S.s,page),negative:page.negative}:{positive};
    if(!testCenter.open(data))throw Error('请检查测试中心是否已启用');
  });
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
  const generate=S.runAvailable===false
    ?btn('出图 · 缺少 run',()=>send(true),'danger','请在插件管理中启用 run，点击重新检查')
    :btn(count?'选中出图 · '+count:'本页出图',()=>send(true),'primary');
  const test=S.mode==='写词'&&testButton();
  $('actions').replaceChildren(btn('工作流',()=>workflowPicker()),btn('复制',async()=>{await navigator.clipboard.writeText(output());notify('已复制');}),
    btn('导出',()=>download(S.p.title+(S.mode==='区域'?'.json':'.txt'),output())),
    ...(test?[test]:[]),
    ...(workflowEnabled()?[btn('发到工作流',()=>workflowDestination())]:[]),
    btn('写入创作台',()=>send(false)),generate);
}
function editor(){
  const pg=S.p,root=$('editor');root.replaceChildren();
  if(S.mode==='区域'||S.mode==='分镜')return drawCanvas(root,S.mode==='分镜');
  if(S.mode==='反推')return visionView(root);
  root.append(row(el('strong','grow','正向提示词'),btn('＋ 分段',()=>{pg.sections.push(M.section());change('新建段落',true);}),
    btn('合并',()=>{
      if(pg.sections.some(x=>x.locked))throw Error('请先解锁各段');
      pg.sections=[M.section('正文',M.paragraphs(pg.sections).join('\n'))];change('合并段落',true);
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
        let l=a.selectionStart,r=a.selectionEnd;
        // textarea 把导入稿中的 CRLF 视为一个字符，切片时用原文偏移。
        if(a.value!==x.text){
          for(const match of x.text.matchAll(/\r\n/g)){
            if(match.index<l)l++;
            if(match.index<r)r++;
          }
        }
        if(!x.locked&&l<r&&(l||r<x.text.length)){
          const parts=[x.text.slice(0,l),x.text.slice(l,r),x.text.slice(r)].map((text,index)=>({
            ...M.section(x.title,text),fragment:x.fragment||x.id,locked:index===1
          })).filter(v=>v.text);
          if(pg.sections.length-1+parts.length>250)throw Error('局部锁定后将超过 250 段，请先合并段落');
          pg.sections.splice(i,1,...parts);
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
async function checkRun(){
  const {runAvailable}=await api('availability');
  if(typeof runAvailable!=='boolean')throw Error('无法确认出图插件状态，请重试');
  if(runAvailable!==S.runAvailable){S.runAvailable=runAvailable;preview();}
  if(!runAvailable)throw Error('出图需要 run.submit，请在设置的插件管理中启用 run 后重试。仍可编辑、回填或导出文稿。');
}
async function submitPage(payload){
  const result=await api('submit',payload);
  if(result.code==='capability_not_found'){S.runAvailable=false;preview();}
  return result;
}
async function send(generating){
  await flush();const rev=S.rev;
  if(generating)await checkRun();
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
    try{await checkRun();}catch(e){commit.disabled=false;throw e;}
    try{
      await flush();if(S.rev!==rev)throw Error('请重新预览');
      const now=await bridge.request('creative.inspect',{});
      if(now.workflow!==wf||JSON.stringify(now.params)!==JSON.stringify(params))throw Error('创作台已变化，请重新预览');
      for(const [i,p] of plan.entries()){
        const result=await submitPage(p);
        $('body').append(div(p.title+' · '+jobLabel(result.status)));
        if(result.code==='capability_not_found'){
          await jobsView();
          const remaining=plan.length-i-1;
          notify('出图插件 run 不可用，已停止提交。'+(remaining?'后续 '+remaining+' 页尚未发送。':''));
          return;
        }
      }
      await jobsView();
    }catch(e){notify(e.message+'，请先核对出图记录');}
  },'primary');
  dialog('出图确认 · '+wf,hint('按页序提交，使用下列参数。真实节点和模型尚未验证。'),
    ...plan.map(x=>el('pre','',x.title+'\n'+JSON.stringify(x.params,null,2))),commit);
}
const jobReasons=new Map([
  ['comfy_timeout','提交超时'],['comfy_down','与 ComfyUI 的连接异常'],
  ['comfy_http_error','ComfyUI 响应异常'],['capability_failed','出图能力调用异常'],
  ['invalid_receipt','回执缺少有效的任务编号'],['submit_unknown','提交时发生异常']
]);
function jobAdvice(job){
  if(job.status==='failed' && job.code==='capability_not_found')
    return '出图能力不可用，请在插件管理中检查 run。';
  if(job.status!=='uncertain')return '';
  const reason=jobReasons.get(job.code)||'未确认是否已入队';
  return reason+'。请先在任务中心核对队列和历史，避免重复提交。';
}
const jobLabel=k=>({queued:'已排队',uncertain:'回执未知，请先核对',failed:'未提交',error:'失败',done:'已完成',cancelled:'已取消'})[k]||k;
async function jobsView(offset=0,previous=[]){
  const {items,next}=await api('jobs',{offset});
  dialog('出图记录',...items.map(j=>{
    const advice=jobAdvice(j);
    const line=el('details','',el('summary','',j.title+'  ·  '+jobLabel(j.status)+'  ·  '+j.workflow+'   #'+j.rev),
      Number.isFinite(j.stamp)?hint('提交时间 '+new Date(j.stamp*1000).toLocaleString()):null,
      hint('本地记录 '+j.id),
      advice?div(advice):null,
      j.status==='uncertain'&&j.stage?hint(j.stage==='receipt'?'核对提交回执时未能确认任务编号':'提交时未能确认结果'):null,
      Number.isFinite(j.last_checked_at)?hint('最近核对 '+new Date(j.last_checked_at*1000).toLocaleString()):null,
      el('pre','',JSON.stringify(j.params,null,2)));
    if(j.status==='uncertain')line.append(btn('打开任务中心',()=>bridge.request('creative.jobs',{})));
    if(j.prompt_id)line.append(hint(j.prompt_id),btn('更新结果',async()=>{await api('refresh',{id:j.id});await jobsView(offset,previous);}));
    if(!j.retry_id&&['failed','error'].includes(j.status)){
      const retry=btn('重试本页',async()=>{
        if(!confirm('确认使用原参数再次提交？'))return;
        retry.disabled=true;
        try{await checkRun();}catch(e){retry.disabled=false;throw e;}
        await submitPage({id:M.id(),retry:j.id,confirm:true});await jobsView();
      });
      line.append(retry);
    }
    for(const path of j.outputs){const a=el('a','line',path);a.href='/api/image?path='+encodeURIComponent(path);a.target='_blank';a.rel='noopener';
      if(/\.(png|jpe?g|webp|gif)$/i.test(path))a.onclick=e=>{
        if(e.ctrlKey||e.metaKey||window===parent)return;
        try{if(parent.StudioImages){e.preventDefault();parent.StudioImages.open(a.href,path);}}catch{}
      };
      line.append(a);
      if(workflowEnabled()&&/\.(png|jpe?g|webp)$/i.test(path))line.append(btn('工作流反查',()=>workflowResult(path,j.workflow)));
    }
    if(workflowEnabled())line.append(btn('复用到工作流',()=>workflowDestination({workflow:j.workflow,title:j.title,
      positive:j.text||j.params.positive||'',negative:j.params.negative,params:j.params})));
    line.append(btn('恢复为新页',()=>{modal.close();const p=M.page(j.title+' · 记录');p.sections=[M.section('当时的提示词',j.text||j.params.positive||'')];p.negative=j.params.negative||'';S.s.pages.push(p);S.mode='写词';go(S.s,p);change('恢复出图稿');}));
    return line;
  }),!items.length?hint('暂无记录'):div(),row(
    previous.length?btn('上一页',()=>jobsView(previous.at(-1),previous.slice(0,-1))):null,
    next?btn('下一页',()=>jobsView(next,[...previous,offset])):null));
}
function install(r){
  S.doc=r.doc;S.rev=r.rev;S.inbox=r.suggestions||S.inbox;S.selection.clear();
  if(r.global_skills){S.globalSkills=r.global_skills;S.skillVersion=r.skill_version;}
  S.preset='通用';
  if(typeof r.runAvailable==='boolean')S.runAvailable=r.runAvailable;
  go(S.doc.series.find(s=>!s.archived)||S.doc.series[0]);status('已保存 · '+S.rev);
}
async function boot(){
  const [config,data]=await Promise.all([api('settings'),api('state')]);
  S.config=config;await discoverCreativeTools(data);install(data);
  window.resumeWorkflow=run(receiveWorkflow);
  bridge.post('creative.ready',{});
  $('commands').replaceChildren(btn('资料',()=>document.body.classList.toggle('toggleLeft')),
    btn('历史',revisions),btn('出图记录',()=>jobsView()),btn('AI',()=>document.body.classList.toggle('toggleRight')),
    btn('设置',settingsView));
  await window.resumeWorkflow();
}
window.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();run(flush)();}
});
const ready=boot().catch(e=>{status('未连接');$('editor').append(hint(e.message),btn('重试',()=>location.reload()));});
window.receivePanelData=run(async({target,items})=>{
  await ready;
  if(!S.doc||!['ai','prompt'].includes(target)||!Array.isArray(items)||!items.length||
     items.some(x=>!M.validPrompt(x?.text)||!x.text.trim()))throw Error('请重新选择有效的素材文字');
  const rows=items.map(({text,title})=>({text,title:String(title||'素材').slice(0,256)}));
  const text=rows.map(x=>x.text).join('\n'),page=S.p,chat=conversation();
  const addToChat=target==='ai';
  dialog('核对素材 · '+(addToChat?(S.side?'临时副聊':'AI 对话'):page.title),el('pre','',text),
    btn(addToChat?'追加到 AI 输入框':'追加到正文',()=>{
      if(S.p!==page||chat!==conversation())throw Error('页面或对话已变化，请重新选择');
      if(addToChat){
        const key=chat?.id||S.s.id;
        const draft=[S.drafts[key],text].filter(Boolean).join('\n');
        if(draft.length>65536&&[...draft].length>65536)throw Error('消息超过 65536 字，请减少所选素材');
        S.drafts[key]=draft;showChat();
      }else{
        if(conflict)throw Error('请先解决工程版本冲突');
        M.importPrompts(S.doc,S.s,page,rows,false);
        S.mode='写词';modal.close();change('导入素材',true);
      }
    },'primary'));
});
