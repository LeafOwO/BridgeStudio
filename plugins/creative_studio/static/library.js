'use strict';
function library(){
  const box=$('library'),s=S.s;
  box.replaceChildren(row(el('strong','grow','资料库'),btn('导入',()=>pick('.json',importFile)),
    btn('导出',()=>download('Bridge-创作工程.json',JSON.stringify(S.doc,null,2)))),
    el('div','subtabs',...['系列','角色','技能','素材'].map(t=>btn(t,()=>{S.tool=t;library();},t===S.tool?'active':''))));
  if(S.tool==='素材'){
    box.append(btn('随机搭配',promptPreview,'line'),btn('画师与图鉴',tagsView,'line'),btn('图库选图',galleryView,'line'),
      unifiedAssets(),
      btn('导入创作台正文',async()=>{
        const info=await bridge.request('creative.inspect',{});addText(info.params[info.slot]||'','创作台');
      },'line'));
    return;
  }
  const list=el('div','list');
  const key=S.tool==='系列'?'series':S.tool==='角色'?'characters':'skills',arr=S.doc[key];
  function draw(q=''){
    list.replaceChildren();
    const sorted=key==='series'?[...arr].sort((a,b)=>Number(!!a.archived)-Number(!!b.archived)):arr;
    for(const x of sorted.filter(x=>[x.title,x.alias,x.ip,x.notes,x.text,...(x.pages||[]).map(pg=>pg.title+' '+M.positive(x,pg))].join(' ').toLowerCase().includes(q.toLowerCase()))){
      if(key==='series'){
        const entry=btn((x.archived?'存档 · ':'')+x.title,()=>go(x),'line '+(x===s?'active':''));
        entry.prepend(glyph('folder-open'));entry.append(el('span','counter',x.pages.length));
        list.append(entry);
      }else list.append(row(btn(x.title,()=>key==='characters'?useCharacter(x):editResource(key,x),'grow line'),
        btn('⋯',()=>editResource(key,x),'','编辑'+x.title)));
    }
  }
  draw();
  box.append(row(field('','搜索'+S.tool,draw),btn('＋',key==='series'?newSeries:()=>editResource(key),'','新建'+S.tool)),list);
  if(key==='series'){
    box.append(row(btn('重命名',()=>{const t=prompt('系列名称',s.title);if(t){s.title=t;change('系列名称',true);}}),
      btn(s.archived?'取消归档':'归档',()=>{s.archived=!s.archived;change('系列归档',true);})),
      el('strong','sub','系列画风'),area(s.style,'共用画风',v=>{s.style=v;change('画风');}),
      el('strong','sub','设定与笔记'),area(s.notes,'世界观、人物或剧情',v=>{s.notes=v;change('笔记');}),
      btn('全选页面',()=>{S.selection=new Set(s.pages.map(p=>p.id));drawPages();preview();}),
      btn('清除选择',()=>{S.selection.clear();drawPages();preview();}));
  }else if(key==='skills') box.append(btn('导入 Markdown',()=>pick('.md,.txt',async f=>{
    if(f.size>32000)throw Error('技能文件过大');
    editResource('skills',null,{title:f.name,text:await f.text()});
  })));
}
async function importFile(f){
  if(f.size>8388608)throw Error('文件超过 8 MiB');
  const data=JSON.parse(await f.text());
  if(data?.version===1&&Array.isArray(data.series)){
    if(!confirm('将本地工程切换为导入的工程？可从版本记录恢复，锁定内容受保护。'))return;
    await flush();const r=await api('save',{doc:data,rev:S.rev,label:'导入工程'});install({...r,doc:data});return;
  }
  const {projects,characters}=M.penna(data);
  const names=new Set([...S.doc.characters,...S.doc.series].map(x=>x.title));
  const duplicates=[...projects,...characters].filter(x=>names.has(x.title));
  if(!confirm('将新增 '+characters.length+' 个角色、'+projects.length+' 个系列。同名 '+duplicates.length+' 项将另存。\n图片路径不会导入。斜线、灯光和人偶参数可能简化，保留源布局文本。'))return;
  for(const x of duplicates)x.title+=' · 导入';
  await flush();const doc=structuredClone(S.doc);
  doc.series.push(...projects);doc.characters.push(...characters);
  const {rev}=await api('save',{rev:S.rev,doc,label:'导入 Penna'});install({doc,rev});
  if(projects.length)go(projects[0]);else {S.tool='角色';library();}
}
function editResource(key,x,seed={}){
  const o=structuredClone(x||{id:M.id(),...seed}),char=key==='characters',fields=char?
    [['title','名称'],['alias','别名'],['ip','所属作品'],['info','简介'],['traits','外貌与特征'],['outfits','服装，每行一套'],['lora','LoRA 名称与权重']]:
    [['title','技能名称'],['text','写作说明']];
  o.outfits=(o.clothes||[]).join('\n');
  dialog(char?'角色资料':'写作技能',...fields.map(([k,t],i)=>div(hint(t),field(o[k],t,v=>o[k]=v,i===0?'text':'area'))),
    char?btn('添加参考图',()=>pick('image/*',async f=>{o.image=await previewImage(f,320);notify('已附图');})):div(),
    row(btn('保存',()=>{
      if(!o.title?.trim()||(!char&&!o.text))throw Error('请补全名称和内容');
      if(char)o.clothes=o.outfits.split('\n').filter(Boolean);
      delete o.outfits;
      if(x)Object.assign(x,o);else S.doc[key].push(o);
      modal.close();change('更新资料',true);
    },'primary'),x?btn('删除',()=>{if(confirm('移除此条？')){S.doc[key].splice(S.doc[key].indexOf(x),1);modal.close();change('删除资料',true);}},'danger'):null));
}
function useCharacter(x){
  const dress=select(['',...(x.clothes||[])],'',()=>{},'本页服装'),pic=el('img','photo');
  if(/^data:image\/(png|jpeg|webp);base64,/.test(x.image))pic.src=x.image;
  dialog(x.title,pic.src?pic:div(),hint([x.ip,x.info].filter(Boolean).join(' · ')),el('p','',x.traits),dress,
    hint(x.lora||''),row(btn('插入本页',()=>{modal.close();addText([x.title,x.traits,dress.value].filter(Boolean).join(', '),'角色');},'primary'),
      btn('加入系列设定',()=>{S.s.notes+='\n'+[x.title,x.traits,dress.value].join(' ');modal.close();change('角色设定',true);}),
      btn('编辑',()=>editResource('characters',x))));
}
async function promptPreview(){
  const page=S.p;
  const request=(op,data)=>BridgeSDK.api('/api/prompt/v1/'+op,{method:'POST',body:JSON.stringify(data)});
  const {pools}=await request('sources',{});
  if(S.p!==page||modal.open)return;
  const options=[...pools.map((p,i)=>[String(i),'本地池 · '+p.label]),['wardrobe','Anima 衣橱 V6']];
  const source=select(options,options[0][0],reset,'提示词来源');
  const seed=field('','抽词种子，留空随机',reset);
  seed.inputMode='numeric';
  const info=hint(''),status=hint(''),text=area('','预览结果');
  text.readOnly=true;text.rows=7;
  status.setAttribute('aria-live','polite');
  let result=null;
  function reset(){
    result=null;insert.disabled=true;text.value='';status.textContent='';
    info.textContent=source.value==='wardrobe'
      ?'需本机 ComfyUI 已安装衣橱 V6。仅请求 SFW，不自动选角。请核对结果。'
      :'从本地提示词池抽取，保留原有占位符。';
  }
  const insert=btn('追加到本页',()=>{
    if(!result||!modal.open||!insert.isConnected)return;
    if(S.p!==page)throw Error('当前页面已切换，请重新预览');
    if(page.sections.length>=250)throw Error('本页段落已满');
    const item=result;
    result=null;modal.close();
    addText(item.text,item.source==='wardrobe'?'衣橱搭配':'随机池');
  },'primary');
  const draw=btn('抽取预览',async()=>{
    reset();
    const data=source.value==='wardrobe'?{source:'wardrobe'}:{source:'pool',pool:pools[Number(source.value)].id};
    if(seed.value.trim()){
      if(!/^\d+$/.test(seed.value.trim())||!Number.isSafeInteger(Number(seed.value))){
        status.textContent='请填写非负安全整数，或留空随机抽取';return;
      }
      data.seed=Number(seed.value);
    }
    draw.disabled=seed.disabled=source.disabled=true;
    status.textContent='正在抽取…';
    try{
      const item=await request('preview',data);
      if(!modal.open||!draw.isConnected||S.p!==page)return;
      result=item;text.value=item.text;
      status.textContent=[item.version&&('V'+item.version),'抽词种子 '+item.seed,item.summary].filter(Boolean).join(' · ');
      insert.disabled=false;
    }catch(error){
      status.textContent=error.message;
    }finally{
      draw.disabled=seed.disabled=source.disabled=false;
    }
  });
  reset();
  dialog('随机搭配',source,info,seed,row(draw,insert),status,text);
}

function tagsView(){
  const frame=el('iframe'),ticket=M.id();
  frame.src='/plugin/tag_library/?picker=extractor&ticket='+ticket;
  function receive(e){
    if(!modal.open||!frame.isConnected||e.origin!==location.origin||e.source!==frame.contentWindow||
      e.data?.type!=='bridge.taglibrary.pick'||e.data.ticket!==ticket||!Array.isArray(e.data.tags))return;
    addText(e.data.tags.join(', '),'图鉴');modal.close();
  }
  window.addEventListener('message',receive);modal.addEventListener('close',()=>window.removeEventListener('message',receive),{once:true});
  dialog('画师与图鉴',frame);
}
async function assetSource(name){
  const get=path=>BridgeSDK.api('/api/'+path);
  const type=name==='LoRA 预设'?'lora':'prompt';
  let data;
  if(name==='抽取器'){
    const libs=await get('extractor/v1/libraries');
    data=libs.libraries.length?await get('extractor/v1/entries?limit=80&library='+encodeURIComponent(libs.libraries.map(x=>x.id).join(','))):{};
  }else data=await get(name==='画风档案'?'intake/styles?limit=100':'presets?type='+type);
  return data.items||[];
}
async function assets(name,it){
    const get=path=>BridgeSDK.api('/api/'+path);
    const type=name==='LoRA 预设'?'lora':'prompt';
    let d=it;
    if(name==='抽取器')d=await get('extractor/v1/entry?library='+encodeURIComponent(it.library_id)+'&id='+encodeURIComponent(it.id));
    if(name.endsWith('预设'))d=(await get('presets?type='+type+'&name='+encodeURIComponent(it.name))).preset;
    const value=d.positive||d.prompt||d.text||d.content||d.entry?.text||d.prompt_text||d.trigger||'';
    if(type==='lora'&&Array.isArray(d.items))return workflowPicker(d.items);
    dialog(name,el('pre','',JSON.stringify(d,null,2)),row(
      value?btn('追加到正文',()=>{modal.close();addText(value,name);}):null,
      value?btn('设为系列画风',()=>{S.s.style=value;modal.close();change('系列画风',true);}):null,
      btn('存入本系列笔记',()=>{S.s.notes+='\n'+JSON.stringify(d);modal.close();change('记录素材',true);})));
}
async function galleryView(){
  const data=await BridgeSDK.api('/api/images?limit=60&offset=0');
  const list=el('div','gallery');
  for(const x of data.items||[]){
    const path=x.relative||x.rel||x.file||x.path;if(!path||!/\.(png|jpeg|jpg|webp)$/i.test(path))continue;
    const img=el('img');img.src='/api/image?path='+encodeURIComponent(path);img.loading='lazy';
    const b=btn('',async()=>{
      const r=await fetch(img.src);if(!r.ok)throw Error('图片读取失败');
      modal.close();await inspectImage(new File([await r.blob()],path,{type:r.headers.get('Content-Type')||'image/png'}));
    },'',path);b.append(img);list.append(b);
  }
  dialog('图库',list.children.length?list:hint('未找到可用图片'));
}
function dataURL(f){
  return new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result);r.onerror=reject;r.readAsDataURL(f);});
}
function scaledCanvas(img,size,white=false){
  const c=el('canvas'),k=Math.min(1,size/Math.max(img.width,img.height));
  c.width=Math.max(1,Math.round(img.width*k));c.height=Math.max(1,Math.round(img.height*k));
  const ctx=c.getContext('2d');
  if(white){ctx.fillStyle='white';ctx.fillRect(0,0,c.width,c.height);}
  ctx.drawImage(img,0,0,c.width,c.height);
  return c;
}
async function previewImage(f,size=1536){
  const img=await createImageBitmap(f);
  try{return scaledCanvas(img,size,true).toDataURL('image/jpeg',.87);}
  finally{img.close();}
}
async function tagImage(f){
  const img=await createImageBitmap(f);
  try{
    // Preserve alpha while staying under the existing attachment limit.
    for(let size=2048;size>=512;size=Math.floor(size*.75)){
      const png=scaledCanvas(img,size).toDataURL('image/png');
      if(png.startsWith('data:image/png;base64,')&&png.length<=Math.ceil(4*1024*1024/3)*4+22)return png;
    }
    throw Error('图片无法转换为打标用 PNG');
  }finally{img.close();}
}
async function attachFile(f){
  const s=S.s,chat=conversation(),seq=S.fileRequest=(S.fileRequest||0)+1;
  let attachment;
  if(f.type.startsWith('image/'))attachment={name:f.name,image:await previewImage(f)};
  else {if(f.size>40000)throw Error('文本附件过大');attachment={name:f.name,text:await f.text()};}
  if(s!==S.s||chat!==conversation()||seq!==S.fileRequest)return;
  S.attachment=attachment;assistant();
}
async function inspectImage(f){
  const seq=S.inspectRequest=(S.inspectRequest||0)+1;
  const img=await createImageBitmap(f);
  const useOriginal=f.size<4100000&&img.width*img.height<=24000000&&/^image\/(png|jpeg|webp)$/.test(f.type);
  let image;
  try{image=scaledCanvas(img,1536,true).toDataURL('image/jpeg',.87);}
  finally{img.close();}
  if(seq!==S.inspectRequest)return;
  S.image={name:f.name,image,file:f,small:!useOriginal};S.mode='反推';render();
  const current=S.image;
  if(useOriginal){
    current.original=await dataURL(f);
    current.metadata=(await api('inspect',{image:current.original})).metadata;
  }
  current.models=(await api('models')).items;
  if(S.image===current&&S.mode==='反推')editor();
}
function visionView(root){
  const source=S.image;
  root.append(row(btn('导入图片',()=>pick('image/*',inspectImage),'primary'),btn('从图库选择',galleryView)));
  const drop=el('div','drop',source?source.name:'拖入或粘贴图片');
  drop.ondragover=e=>e.preventDefault();drop.ondrop=run(e=>{e.preventDefault();return inspectImage(e.dataTransfer.files[0]);});
  root.append(drop);if(!source)return;
  const img=el('img','photo');img.src=source.image;
  const attachment={name:source.name,image:source.image};
  root.append(img,row(btn('视觉模型反推',()=>{S.attachment=attachment;return ask('vision','反推画面');}),
    btn('添加到对话',()=>{S.attachment=attachment;assistant();})));
  if(source.small)root.append(hint('未提取原图元数据，打标时会单独转换为 PNG'));
  for(const [k,v] of Object.entries(source.metadata||{})){
    const box=area(v,'原图参数');root.append(el('strong','sub',k),box,btn('加入文稿',()=>addText(box.value.slice(0,32000),'原图参数')));
  }
  const model=select(source.models||[],source.model,v=>source.model=v,'本地打标模型');
  const device=select([['cpu','CPU'],['auto','自动选择'],['cuda','CUDA'],['dml','DirectML']],S.tagDevice||'cpu',v=>S.tagDevice=v,'打标设备');
  const start=btn(source.busy?'打标中…':'运行打标',async()=>{
    if(source.busy)return;
    source.busy=true;source.model=model.value;start.disabled=model.disabled=device.disabled=true;
    start.textContent='打标中…';
    try{
      const input=source.original||await tagImage(source.file);
      const result=await api('inspect',{image:input,model:model.value,device:device.value});
      source.result={...result,model:model.value,device:device.value};
    }finally{
      source.busy=false;
      if(S.image===source&&S.mode==='反推')editor();
    }
  });
  start.disabled=model.disabled=device.disabled=!!source.busy;
  root.append(el('strong','sub','本地打标'),source.models?.length?row(model,device,start):hint('未检测到本地 WD14 模型'));
  if(source.result){
    const result=source.result;
    const fallback=['cuda','dml'].includes(result.device)&&result.provider_used==='CPUExecutionProvider';
    root.append(hint(result.model+' · '+result.provider_used+(fallback?'（所选设备不可用，已改用 CPU）':'')+
      (result.has_transparency?' · 检测到透明像素':'')));
    const tags=div(),chosen=new Set(),controls=row();
    function filter(){
      chosen.clear();tags.replaceChildren();
      for(const t of result.items){
        if(t.score<(t.character?character:general))continue;
        if(skipBackground&&/^(white|black|gray|grey|simple|transparent)_background$/i.test(t.name))continue;
        chosen.add(t.name);tags.append(check(t.name+' '+t.score.toFixed(2),true,on=>on?chosen.add(t.name):chosen.delete(t.name)));
      }
    }
    let general=.35,character=.85,skipBackground=false;
    if(result.has_transparency)controls.append(check('排除常见背景标签',false,v=>{skipBackground=v;filter();}));
    for(const c of [false,true]){
      const a=field(c?character:general,'置信阈值',v=>{if(c)character=+v;else general=+v;filter();},'range');
      a.min=0;a.max=1;a.step=.01;a.value=c?character:general;controls.append(hint(c?'角色':'普通'),a);
    }
    filter();root.append(controls,tags,btn('加入选中标签',()=>addText([...chosen].join(', '),'反推标签')));
  }
}
window.addEventListener('paste',e=>{
  if(S.mode==='反推'&&e.clipboardData.files.length)run(inspectImage)(e.clipboardData.files[0]);
});
