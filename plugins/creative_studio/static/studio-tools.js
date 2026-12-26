'use strict';
const commandGlyphs=new Map(Object.entries({
  写词:'pen-line',构图:'box',区域:'frame',分镜:'panels-top-left',反推:'scan-eye',资料:'panel-left',AI:'panel-right',工作流:'workflow',
  设置:'settings-2',历史:'history',出图记录:'images',导入:'upload',导出:'download',复制:'copy',附件:'paperclip',
  '＋':'plus','×':'x','···':'ellipsis','⋯':'ellipsis','↑':'arrow-up','↓':'arrow-down',锁定:'lock-keyhole-open',已锁定:'lock-keyhole',
  翻译:'languages',润色:'wand-sparkles',重发:'rotate-ccw',停止:'square',发送:'send',改稿:'sparkles',重命名:'pencil',
  '＋ 分段':'plus',合并:'merge',拆分:'split',抽镜头:'dice-5',刷新:'refresh-cw',写入创作台:'bring-to-front',
  本页出图:'arrow-right',删除:'trash-2',图库选图:'image',导入图片:'upload',保存:'save',待审:'check',全屏:'maximize-2',退出全屏:'minimize-2',
  '3D 构图':'box',提取镜头:'camera',转区域:'frame',保存场景:'save',撤销:'undo-2',重做:'redo-2'
}));
const quietTools=new Set(['资料','AI','设置','历史','导入','导出','复制','＋','×','···','⋯','↑','↓','锁定','已锁定','附件','重发','重命名','刷新','全屏','退出全屏','撤销','重做']);
function glyph(name){
  const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','glyph');svg.setAttribute('aria-hidden','true');
  for(const [tag,attrs] of StudioIcons[name]||[]){
    const n=document.createElementNS(ns,tag);
    for(const [key,val] of Object.entries(attrs))n.setAttribute(key,val);
    svg.append(n);
  }
  return svg;
}
function dressButton(b,t,label){
  if(b.classList.contains('line'))return;
  const icon=commandGlyphs.get(t);
  if(!icon||!StudioIcons[icon])return;
  const titles={锁定:'锁定段落或选区',已锁定:'解锁段落',资料:'显示或隐藏资料',AI:'显示或隐藏对话',历史:'历史版本',设置:'AI 设置',附件:'添加附件'};
  b.setAttribute('aria-label',t);b.title=titles[t]||label;
  if(quietTools.has(t)||t==='润色'||t==='翻译'){b.classList.add('iconOnly');b.replaceChildren();}
  b.prepend(glyph(icon));
}
async function discoverCreativeTools(){
  const panels=await BridgeSDK.api('/api/plugins');
  const ids=(panels.panels||panels.plugins?.flatMap(v=>v.panels||[])||[]).map(x=>x.id);
  S.pre={available:ids.includes('previz'),ticket:M.id(),ready:false};
  bridge.on('creative.mode',m=>{if(m.mode==='构图'&&S.pre.available)switchMode('构图');});
  installResize();
}
function installResize(){
  for(const [name,side] of [['left',1],['right',-1]]){
    const grip=el('div','sizer '+name);grip.setAttribute('role','separator');grip.tabIndex=0;
    const set=w=>document.body.style.setProperty('--'+name+'-size',M.clamp(w,195,435)+'px');
    grip.onpointerdown=e=>{
      const old=$(name).offsetWidth;
      grip.setPointerCapture(e.pointerId);
      grip.onpointermove=ev=>set(old+(ev.clientX-e.clientX)*side);
      grip.onlostpointercapture=()=>grip.onpointermove=null;
    };
    grip.ondblclick=()=>document.body.style.removeProperty('--'+name+'-size');
    grip.onkeydown=e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft')set($(name).offsetWidth+side*(e.key==='ArrowRight'?15:-15));};
    $(name)[name==='left'?'after':'before'](grip);
  }
}
function switchMode(t){
  if(S.mode==='构图'&&S.pre?.active)sceneRequest('scene.flush');
  S.mode=t;S.picked=null;render();
}
function sceneRequest(type,extra={}){
  const a=S.pre;
  if(!a.frame?.contentWindow||!a.ready)return;
  a.frame.contentWindow.postMessage({type,page:a.active,ticket:a.ticket,...extra},location.origin);
}
function loadScenePage(){
  const a=S.pre;
  if(!a.ready||a.loading||a.current===S.p)return;
  a.loading=S.p;
  a.frame.style.visibility='hidden';
  sceneRequest('scene.load',{page:S.p.id,project:S.p.scene||null});
}
function syncSceneDesk(){
  const active=S.mode==='构图',a=S.pre,desk=$('sceneDesk');
  document.body.classList.toggle('sceneMode',active);
  desk.hidden=!active;
  if(!active)return;
  if(!a.frame){
    const frame=el('iframe','integrated');a.frame=frame;
    frame.title='构图预演';
    frame.referrerPolicy='no-referrer';
    frame.src='/plugin/previz/?creative='+a.ticket;
    const fail=()=>{if(!a.ready&&S.mode==='构图')notify('构图预演不可用，请检查插件状态');};
    frame.onerror=fail;setTimeout(fail,7000);
    const capture=what=>{
      if(!a.ready||a.loading||a.current!==S.p)throw Error('正在载入本页场景');
      a.capture={what,page:S.p};
      sceneRequest('scene.capture',{width:S.p.width||1024,height:S.p.height||1536});
    };
    const full=btn('全屏',()=>{if(document.fullscreenElement)document.exitFullscreen();else return desk.requestFullscreen();});
    desk.append(row(hint('构图预演'),el('span','grow'),btn('保存场景',()=>sceneRequest('scene.flush')),
      btn('提取镜头',()=>capture('text')),btn('转区域',()=>capture('layout'),'primary'),full),frame);
  }
  loadScenePage();
}
window.addEventListener('message',e=>{
  const a=S.pre,m=e.data;
  if(!a?.frame||e.source!==a.frame.contentWindow||e.origin!==location.origin||m?.ticket!==a.ticket)return;
  if(m.type==='scene.ready'){a.ready=true;loadScenePage();return;}
  if(m.type==='scene.error'){a.loading=null;a.capture=null;a.current=null;notify('场景载入或转换失败，已保留原稿');return;}
  if(m.type==='scene.loaded'&&a.loading?.id===m.page){
    a.active=m.page;a.current=a.loading;a.loading=null;
    a.frame.style.visibility='visible';
    if(a.current!==S.p)loadScenePage();
    return;
  }
  if(m.page!==a.active||!a.current||!S.doc.series.some(s=>s.pages.includes(a.current)))return;
  if(m.type==='scene.save'&&m.project?.scene&&JSON.stringify(m.project)!==JSON.stringify(a.current.scene)){
    a.current.scene=m.project;change('构图预演');return;
  }
  if(m.type==='scene.layout'&&a.capture?.page===S.p&&a.current===S.p&&S.mode==='构图'){
    const {what}=a.capture;a.capture=null;
    if(what==='text')return addText(m.caption,'镜头');
    run(()=>{
      const incoming=M.importLayout(m.layout,S.p);
      const keep=S.p.boxes.filter(x=>!x.fromScene||x.locked);
      const boxes=incoming.boxes.filter(x=>!keep.some(k=>k.fromScene&&k.title===x.title));
      if(!boxes.length)throw Error('画面内没有可更新的区域');
      for(const x of boxes){
        const old=S.p.boxes.find(k=>k.fromScene&&k.title===x.title);
        x.fromScene=true;x.text=old?.text||x.text||x.title;
      }
      S.p.boxes=keep.concat(boxes);S.p.width=incoming.width;S.p.height=incoming.height;
      switchMode('区域');change('构图转区域');
    })();
  }
});
function unifiedAssets(){
  const root=el('div','unified'),items=div(),sources=['抽取器','画风档案','提示词预设','LoRA 预设'];
  let all=[],current='',offline=[];
  const filter=field('','检索名称、画风或关键词',renderList,'search');
  const type=select([['','全部来源'],...sources],'',v=>{current=v;renderList();});
  function renderList(){
    const q=filter.value.trim().toLowerCase();
    const shown=all.filter(x=>(!current||x.name===current)&&x.search.includes(q));
    items.replaceChildren(hint(shown.length+' 项'+(offline.length?' · '+offline.length+' 个来源未加载':'')));
    for(const x of shown){
      const b=btn(x.title,()=>assets(x.name,x.data),'line assetLine');b.append(hint(x.name));items.append(b);
    }
    if(!shown.length)items.append(hint('暂无匹配记录'));
  }
  function refresh(){
    all=[];offline=[];items.replaceChildren(hint('正在读取…'));
    Promise.all(sources.map(async name=>{
      try{
        const rows=await assetSource(name);
        for(const data of rows){
          const title=String(data.name||data.title||data.preview||data.id);
          all.push({data,name,title,search:[title,data.positive,data.text,data.preview].join(' ').toLowerCase()});
        }
      }catch(_){offline.push(name);}
    })).then(()=>{all.sort((a,b)=>a.title.localeCompare(b.title,'zh'));renderList();});
  }
  root.append(filter,row(type,btn('刷新',refresh)),items);refresh();
  return root;
}

async function workflowPicker(preset=null){
  const catalog=await BridgeSDK.api('/api/workflows');
  const current=await bridge.request('creative.current',{});
  const editor=div(),listing=el('div','pickerList');
  const query=field('','按名称或标识筛选工作流',paint,'search');
  const pick=async wf=>{
    const result=await bridge.request('creative.choose',{workflow:wf.id},15000);
    current.workflow=result.workflow;paint();await draft();
  };
  function paint(){
    const q=query.value.trim().toLowerCase();
    listing.replaceChildren(...catalog.workflows.filter(w=>[w.id,w.name].join(' ').toLowerCase().includes(q))
      .map(w=>btn(w.name||w.id,()=>pick(w),'line '+(w.id===current.workflow?'active':''))));
  }
  async function draft(){
    editor.replaceChildren();
    const info=await bridge.request('creative.inspect',{});
    editor.append(el('strong','sub',info.workflow),hint('  ·  '+info.slot));
    if(!Array.isArray(info.stack)){
      editor.append(div(hint('此工作流没有可调的 LoRA 栈')));return;
    }
    const stack=(preset||info.stack).map(x=>({name:x.name||'',strength:Number(x.strength??1),
      clipStrength:Number(x.clipStrength??x.clip_strength??x.strength??1),active:x.active!==false}));
    const rows=el('div','stackRows');
    const refresh=()=>rows.replaceChildren(...stack.map((x,i)=>{
      const weight=k=>{const v=field(x[k],k,n=>x[k]=Number(n),'number');v.step='.1';return v;};
      return row(check('',x.active,on=>x.active=on),field(x.name,'LoRA 文件名',v=>x.name=v),
        weight('strength'),weight('clipStrength'),btn('×',()=>{stack.splice(i,1);refresh();},'','移除 LoRA'));
    }));
    refresh();editor.append(el('p','',info.stackName+' · LoRA / 模型权重 / 文本权重'),rows,
      row(btn('＋ LoRA',()=>{stack.push({name:'',strength:1,clipStrength:1,active:true});refresh();}),
      btn('应用到当前草稿',async()=>{
        await bridge.request('creative.lora',{ticket:info.ticket,items:stack});
        modal.close();notify('已更新本次出图的 LoRA 栈');
      },'primary')));
  }
  dialog('工作流与 LoRA',query,listing,editor);paint();
  if(current.workflow)await draft();
}
