'use strict';
const workflowLink=window.parent.BridgeWorkshop?.workflow;
const workflowEnabled=()=>!!workflowLink?.available(document);

function workflowPage(){
  const layout=S.mode==='区域'?M.layout(S.s,S.p):null;
  const params={};
  if(layout||S.p.width)params.width=layout?.width??S.p.width;
  if(layout||S.p.height)params.height=layout?.height??S.p.height;
  return {title:S.p.title,positive:layout?M.positive(S.s,S.p):output(),negative:S.p.negative,layout,params};
}

async function workflowDestination(data){
  if(S.task)throw Error('请先等 AI 对话结束或停止对话');
  const page=S.p,mode=S.mode;
  const {items}=await BridgeSDK.api('/api/toolflow/v1/adapt',{method:'POST',body:JSON.stringify({op:'list'})});
  if(!items.length)throw Error('请先在工作流工具台导入工作流');
  const requested=data?.workflow||S.consoleTarget||(await bridge.request('creative.current',{})).workflow;
  if(S.p!==page||S.mode!==mode||!workflowEnabled())return;
  data??=workflowPage();
  const target=select([['','请选择工作流'],...items.map(x=>[x.id,x.name+' · '+x.id])],requested,()=>{},'目标工作流');
  if(!target.value)target.value='';
  const send=async(button,open=false)=>{
    if(!target.value)throw Error('请选择目标工作流');
    const workflow=target.value;
    button.disabled=target.disabled=true;
    try{
      await flush();
      if(!modal.open||!target.isConnected||page!==S.p||mode!==S.mode||S.task)throw Error('页面已切换，请重新发送');
      workflowLink.send(document,open?{workflow,open:true}:{...data,workflow}, {page:S.p.id,mode:S.mode});
      modal.close();
    }finally{button.disabled=target.disabled=false;}
  };
  const next=btn(data.file?(data.reference?'选择参考图输入':'打开工作流反查'):data.items||data.archive?'选择画风管理器':'预览回填',()=>send(next),'primary');
  const back=btn('仅打开控制台',()=>send(back,true));
  const detail=data.file?data.file.name:[data.positive,data.negative].filter(Boolean).join('\n');
  const help=window.BridgeHelp.button('控制台按当前分支匹配正负提示词、画幅和首轮采样参数。空白提示词会跳过。区域可送往支持 MOSS 构图的工作流。预览后勾选需要的内容，再应用到草稿。','发送到工作流');
  const actions=row(next,back);
  if(S.consoleDraft)actions.append(btn('查看带入的内容',()=>reviewWorkflow(S.consoleDraft)));
  dialog('发到工作流',row(el('strong','','目标工作流'),help),target,hint(data.title||''),
    detail?el('pre','',detail):null,actions);
}

function workflowImage(file,reference=false,workflow){
  if(!file||!file.size||file.size>(reference?10:8)*1024*1024)throw Error('图片上限为 '+(reference?10:8)+' MiB');
  if(!/\.(png|jpe?g|webp)$/i.test(file.name))throw Error('请选择 PNG、JPEG 或 WebP 图片');
  return workflowDestination({file,reference,workflow,title:reference?'用作参考图':'工作流反查'});
}
async function workflowResult(path,workflow){
  const response=await fetch('/api/image?path='+encodeURIComponent(path));
  if(!response.ok)throw Error('作品读取失败');
  const image=await response.blob();
  if(!modal.open)return;
  return workflowImage(new File([image],path.split(/[\\/]/).at(-1),{type:image.type}),false,workflow);
}

function workflowAsset(name,it,d,value){
  const title=it.name||it.title||it.slug||name;
  if(name==='画风档案')return {title,archive:d};
  if(name==='LoRA 预设')return {title,workflow:d.workflow,items:d.items.map(item=>({...item,
    clipStrength:item.clipStrength??item.clip_strength??item.strength??1}))};
  return {title,workflow:d.workflow,positive:value,negative:d.negative,params:d.params};
}

function reviewWorkflow(data){
  const {title,positive='',negative='',groups=[],params={}}=data;
  const display=[positive,negative&&'负向 · '+negative].filter(Boolean).join('\n');
  const summary=Object.values(params).map(x=>x.label+' · '+x.value).join('\n');
  const sections=[];
  function useSeries(){
    if(conflict)throw Error('请先解决工程版本冲突');
    if(S.doc.series.length>=300)throw Error('系列已满，请先整理工程');
    if(!M.validPrompt(positive)||!M.validPrompt(negative))throw Error('正向或负向正文超过可用长度');
    const series=M.series(title.slice(0,256)),page=series.pages[0];
    page.sections=[M.section('工作流正文',positive)];page.negative=negative;
    for(const field of Object.values(params)){
      if(!['width','height'].includes(field.name))continue;
      const size=Number(field.value);
      if(Number.isInteger(size)&&size>=64&&size<=8192)page[field.name]=size;
    }
    const doc={...S.doc,series:[...S.doc.series,series]};
    if(new TextEncoder().encode(JSON.stringify(doc)).length>8*1024*1024)throw Error('导入后工程超过 8 MiB，请先整理工程');
    S.doc.series.push(series);S.mode='写词';S.selection.clear();modal.close();go(series);change('从工作流新建系列');
  }
  if(display){
    const actions=row(btn('新建系列',useSeries,'primary'));
    if(positive.trim())actions.append(btn('追加正文',()=>{
      if(conflict)throw Error('请先解决工程版本冲突');
      M.importPrompts(S.doc,S.s,S.p,[{text:positive,title:'工作流正文'}],false);
      S.mode='写词';modal.close();change('追加工作流正文',true);
    }));
    sections.push(el('pre','',display),actions);
  }
  if(summary)sections.push(el('details','',el('summary','','画幅与采样参数'),el('pre','',summary)));
  for(const group of groups){
    const lines=group.rows.map(item=>(item.active===false?'已停用 · ':'')+item.name+' · '+item.strength+' / '+(item.clipStrength??item.strength));
    sections.push(el('details','',el('summary','',group.name+' · '+group.rows.length+' 条 LoRA'),
      el('pre','',lines.join('\n')),row(btn('发回工作流编辑',()=>workflowDestination({title:group.name,items:group.rows,workflow:data.workflow})),
        btn('在创作台编辑',()=>workflowPicker(group.rows)))));
  }
  const actions=row(btn('返回工作流',()=>workflowDestination({workflow:data.workflow,open:true,title})));
  if(display||summary||groups.length)actions.prepend(btn('作为 AI 附件',()=>{
    const text=JSON.stringify({positive,negative,params,groups},null,2);
    if(text.length>40000)throw Error('附件超过 4 万字，请减少画风条目后再试');
    if(S.attachment&&!confirm('替换对话里现有的附件？'))return;
    S.attachment={name:'工作流草稿.txt',text};showChat();
  }));
  dialog('来自工作流 · '+title,...sections,actions);
}

function showChat(){
  modal.close();
  document.body.classList.toggle('toggleRight',matchMedia('(max-width:760px)').matches);
  assistant();$('assistant').querySelector('.chatCompose textarea')?.focus();
}

async function receiveWorkflow(){
  if(!workflowEnabled())return;
  const cursor=workflowLink.cursor(document);
  if(cursor?.workflow)S.consoleTarget=cursor.workflow;
  if(cursor?.page&&(cursor.page!==S.p.id||cursor.mode!==S.mode)){
    const series=S.doc.series.find(s=>s.pages.some(p=>p.id===cursor.page));
    if(series){
      S.mode=cursor.mode==='构图'&&!S.pre.available?'写词':cursor.mode;
      go(series,series.pages.find(p=>p.id===cursor.page));
    }
  }
  const data=workflowLink.take(document);
  if(!data)return;
  S.consoleTarget=data.workflow;
  if(data.file)return inspectImage(data.file);
  if(data.open)return;
  S.consoleDraft=data;
  reviewWorkflow(data);
}
