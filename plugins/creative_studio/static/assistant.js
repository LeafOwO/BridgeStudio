'use strict';
function settingsView(){
  const c=S.config;
  const model=field('','模型名称',()=>{}),url=field('http://127.0.0.1:1234/v1','兼容服务根地址',()=>{}),
    key=field('','API Key，可留空',()=>{},'password');
  key.autocomplete='new-password';
  async function config(data){
    S.config=await api('configure',data);key.value='';assistant();settingsView();
  }
  const mem=area(c.memory,'明确保存的跨会话偏好',()=>{});let on=c.enabled;
  dialog('AI 设置',el('strong','','模型与后备顺序'),
    ...c.models.map(m=>row(el('span','grow',m.model+' · '+m.url+(m.keyed?' · 已设密钥':'')),
      btn('移除',()=>confirm('移除此模型及本地密钥？')&&config({remove:m.id}),'danger'))),
    url,model,key,btn('添加模型',()=>config({model:model.value,url:url.value,key:key.value}),'primary'),
    el('hr'),check('启用长期记忆',c.enabled,v=>on=v),mem,
    row(btn('保存偏好',async()=>{await config({enabled:on,memory:mem.value});notify('已保存');}),
    btn('清除偏好',()=>config({memory:'',enabled:false}),'danger')));
}
function conversation(){
  const chats=S.s.chats;
  return chats.find(c=>c.id===S.chat[S.s.id])||chats[0];
}
function newChat(){
  S.attachment=null;
  const chat={id:M.id(),title:'对话 '+(S.s.chats.length+1),messages:[]};
  S.s.chats.push(chat);S.chat[S.s.id]=chat.id;change('新建会话');assistant();return chat;
}
async function inbox(){
  S.inbox=(await api('state')).suggestions;assistant();
  if(!S.inbox.length)notify('暂无待审建议');
  else dialog('网关待审建议',...S.inbox.map(x=>{
    const group=S.doc.series.find(s=>s.pages.some(p=>p.id===x.page)),page=group?.pages.find(p=>p.id===x.page);
    return div(row(el('strong','grow',(page?.title||'页面已移除')+' · '+x.title),
      btn('查看',()=>{if(!page)return;modal.close();go(group,page);}),
      btn('忽略',async()=>{S.inbox=(await api('dismiss',{id:x.id})).suggestions;modal.close();assistant();})),
      el('pre','',x.text));
  }));
}
function reviewPatches(){
  const p=S.p,items=[...(p.pending||[]),...S.inbox.filter(x=>x.page===p.id)];
  const container=div();
  async function resolve(list,accept){
    if(accept){
      const copy=structuredClone(p);
      for(const item of list)M.apply(copy,item);
      p.sections=copy.sections;change('采纳 AI 建议',true);await flush();
    }
    for(const x of list){
      if(x.id)S.inbox=(await api('dismiss',{id:x.id})).suggestions;
      else p.pending=(p.pending||[]).filter(t=>t!==x);
    }
    change('更新待审建议');assistant();
  }
  if(items.length>1)container.append(row(btn('全部采纳',()=>resolve(items,true),'primary'),btn('全部拒绝',()=>resolve(items,false))));
  for(const patch of items)container.append(el('section','diff',el('strong','',patch.title),
    el('del','',patch.original||'空段落'),el('ins','',patch.text),
    row(btn(patch.translate?'保留译文':'采纳',()=>resolve([patch],true),'primary'),btn('拒绝',()=>resolve([patch],false)))));
  return container;
}
function assistant(){
  const c=conversation(),key=c?.id||S.s.id,conf=S.config,root=$('assistant');
  const model=select(conf.models.map(m=>[m.id,m.model]),S.model||conf.models[0]?.id,v=>S.model=v,'对话模型');
  if(!model.value&&conf.models.length)model.selectedIndex=0;
  S.model=model.value;
  const messages=el('div','messages');
  for(const m of c?.messages||[]){
    const block=el('div','message '+m.role,el('strong','',m.role==='user'?'我':m.model||'助手'),el('p','',m.content));
    if(m.role==='assistant')block.append(btn('追加到正文',()=>addText(m.content,'AI 草稿')));
    if(m.role==='user')block.append(btn('记住偏好',async()=>{
      const value=prompt('确认要长期保存的文字',m.content);
      if(!value?.trim())return;
      S.config=await api('configure',{memory:[S.config.memory,value.trim()].filter(Boolean).join('\n'),enabled:S.config.enabled});
      notify(S.config.enabled?'已记住偏好':'已保存，长期记忆尚未开启');
    }));
    messages.append(block);
  }
  if(S.task?.chat===key)messages.append(el('p','message',S.task.partial||'正在生成…'));
  if(!c?.messages.length&&!S.task)messages.append(el('div','empty',el('strong','','创作助手'),
    ...['为当前场景设计三个镜头','检查角色外貌是否一致','让光影更有层次'].map(t=>btn(t,()=>{promptBox.value=t;S.drafts[key]=t;promptBox.focus();},'line'))));
  const promptBox=area(S.drafts[key]||'','描述想法或 @技能',v=>S.drafts[key]=v);
  const preset=select(['通用','MOSS 英文写实','动漫标签','视频运镜',...S.doc.skills.map(x=>'@'+x.title)],S.preset||'通用',v=>S.preset=v,'写作预设');
  const send=mode=>ask(mode,promptBox.value);
  const controls=row(btn('附件',()=>pick('image/*,.txt,.md',attachFile)),btn('改稿',()=>send('edit')),
    S.task?btn('停止',stopAI,'danger'):btn('发送',()=>send('chat'),'primary'));
  if(!S.task&&c?.messages.some(m=>m.role==='user')){
    controls.prepend(btn('重发',()=>ask('chat',c.messages.slice().reverse().find(m=>m.role==='user').content)));
  }
  root.replaceChildren(row(el('strong','grow','AI 对话'),btn('待审 '+S.inbox.length,inbox),btn('＋',newChat,'','新对话')),
    row(c?select(S.s.chats.map(t=>[t.id,t.title]),c.id,id=>{S.attachment=null;S.chat[S.s.id]=id;assistant();},'会话'):hint('新对话'),
      conf.models.length?model:btn('配置模型',settingsView,'active')),
    row(preset,check('后备',S.fallback,v=>S.fallback=v)),messages,reviewPatches(),
    S.attachment?row(hint(S.attachment.name),btn('×',()=>{S.attachment=null;assistant();},'','移除附件')):div(),
    promptBox,controls);
  messages.scrollTop=messages.scrollHeight;
}
function assistSection(x,a,translate){
  if(x.locked)return notify('请先解锁本段');
  const l=a.selectionStart,r=a.selectionEnd;
  return ask(translate?'translate':'polish',translate?'中英文互译，保留原意':'润色并补充视觉细节',{x,l,r});
}
async function stopAI(){
  const task=S.task;if(!task)return;
  task.cancel=true;
  if(task.id)await api('poll',{id:task.id,stop:true});notify('已停止');
}
function jsonReply(t){
  return JSON.parse(t.trim().replace(/^\x60{3}(json)?\s*|\s*\x60{3}$/gi,''));
}
async function ask(mode,request,focus){
  if(S.task)return notify('上一条回复尚未结束');
  const first=S.config.models.find(m=>m.id===S.model);
  if(!first)return settingsView();
  const chain=[first,...(S.fallback?S.config.models.filter(m=>m!==first).slice(0,7):[])];
  const pg=S.p,s=S.s,oldKey=conversation()?.id||s.id;
  const base=structuredClone(pg.sections),source=structuredClone(pg);
  const skills=S.doc.skills.filter(t=>request.includes('@'+t.title)||S.preset==='@'+t.title);
  const actors=S.doc.characters.filter(c=>[c.title,c.alias].some(n=>n&&(request+M.positive(s,pg)).includes(n)));
  const ctx={page:pg.title,style:s.style,sections:base.map(x=>[x.title,x.text,x.locked]),characters:actors.map(a=>[a.title,a.traits,a.clothes]),
    story:s.notes,layout:pg.boxes,panels:pg.panels};
  const ways={chat:'以创作助手身份回答。',edit:'只返回 JSON 数组，每项包含 index（从 0 开始）和 text，给出需要修改的未锁定段落全文。',
    translate:'仅返回译文。',polish:'仅返回润色后的片段。',vision:'描述图中主体、风格、镜头和光影，输出可直接用于绘图的提示词。',
    manga:'只返回 JSON 数组，每格含 text、shot、dialogue 三个字符串。',layout:'只返回 JSON 数组，每项含 text、x、y、w、h，左上角为原点，坐标和尺寸在 0 到 1 之间。'};
  const instruction=[ways[mode],'写作预设 '+(S.preset||'通用'),...skills.map(x=>x.text)].join('\n');
  const part=focus?(focus.l<focus.r?focus.x.text.slice(focus.l,focus.r):focus.x.text):'';
  const attachment=S.attachment;
  const promptText=[request,part,attachment?.text||'',JSON.stringify(ctx)].join('\n');
  const history=conversation()?.messages.slice(-16).map(({role,content})=>({role,content}))||[];
  if(!request.trim())return notify('请输入创作要求');
  if(!confirm('发送给以下模型\n'+chain.map(m=>m.model+' · '+m.url).join('\n')+
    '\n\n包含当前页、系列笔记、匹配角色、写作预设、最近 '+history.length+' 条消息'+
    (S.config.enabled?'、长期偏好':'')+(attachment?'、附件 '+attachment.name:'')+
    (S.fallback?'\n首选无输出时将依次尝试后备模型。':'')))return;
  const c=conversation()||newChat(),task={chat:c.id};S.task=task;
  c.messages.push({role:'user',content:request});
  S.drafts[oldKey]='';S.attachment=null;change('AI 对话');assistant();
  try{
    const result=await api('start',{models:chain.map(m=>m.id),history,instruction,prompt:promptText,image:attachment?.image,
      include_memory:S.config.enabled,memory_version:S.config.memory_version,confirm:true});
    task.id=result.id;
    for(;;){
      await new Promise(resolve=>setTimeout(resolve,320));
      const r=await api('poll',{id:task.id,stop:!!task.cancel});
      if(task.cancel)break;
      task.partial=r.text;
      if(r.status==='running'){
        if(conversation()===c){
          const live=$('assistant').querySelector('.messages>p.message');
          if(live){live.textContent=r.text||'正在生成…';live.parentElement.scrollTop=live.parentElement.scrollHeight;}
        }
        continue;
      }
      if(r.text)c.messages.push({role:'assistant',content:r.text,model:r.model});
      if(r.status!=='done')throw Error(r.error);
      const patches=[];
      const patch=(x,t)=>{
        if(!x||x.locked||typeof t!=='string'||t===x.text)return;
        if(t.length>32000||t.includes('\0')||patches.some(a=>a.section===x.id))
          throw Error('建议过长或重复，已保留对话原文');
        patches.push({section:x.id,original:x.text,text:t,title:x.title,translate:mode==='translate'});
      };
      if(!S.doc.series.includes(s)||!s.pages.includes(pg))break;
      if(mode==='edit'){
        const edits=jsonReply(r.text);
        if(!Array.isArray(edits)||edits.length>base.length)throw Error('建议格式不符，已保留原文');
        for(const item of edits){
          if(!Number.isInteger(item?.index)||!base[item.index])throw Error('段落编号无效，已保留原文');
          patch(base[item.index],item.text);
        }
      }else if(focus){
        const {x,l,r:end}=focus,orig=base.find(a=>a.id===x.id);
        patch(orig,l<end&&mode!=='translate'?orig.text.slice(0,l)+r.text+orig.text.slice(end):r.text);
      }else if(mode==='layout'||mode==='manga'){
        const rows=jsonReply(r.text);if(!Array.isArray(rows)||!rows.length)throw Error('模型未给出有效分镜');
        const name=mode==='layout'?'boxes':'panels';
        if(S.p===pg&&JSON.stringify(pg[name])===JSON.stringify(source[name])&&
           confirm('应用 '+rows.length+' 条建议？锁定项保留。\n'+r.text.slice(0,900))){
          const next=rows.slice(0,60).map((item,i)=>{
            const b=name==='panels'?panelGrid(i,Math.min(rows.length,60)):M.rect();
            if(name==='boxes'){
              b.x=M.clamp(Number(item.x)||0,0,.95);b.y=M.clamp(Number(item.y)||0,0,.95);
              b.w=M.clamp(Number(item.w)||.25,.02,1-b.x);b.h=M.clamp(Number(item.h)||.25,.02,1-b.y);
            }
            return {...b,...M.sceneText(item)};
          });
          pg[name].forEach((x,i)=>{if(x.locked){if(i<next.length)next[i]=x;else next.push(x);}});
          pg[name]=next;editor();
        }
      }
      if(patches.length){
        if((pg.pending||[]).length+patches.length>500)throw Error('请先处理待审建议');
        pg.pending=[...(pg.pending||[]),...patches];
      }
      break;
    }
  }finally{S.task=null;change('AI 回复');assistant();}
}
