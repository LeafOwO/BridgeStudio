'use strict';
const replyInfo=new WeakMap();
const effortChoices=[['default','接口默认'],['off','关闭思考'],['low','较低'],['medium','中等'],['high','较高'],['xhigh','极高']];
async function tuneModel(m,patch){
  S.config=await api('configure',{tune:m.id,effort:m.effort||'default',...patch});
}
function updateTrace(container,r){
  const searches=r.lookups||[],refs=r.refs||[];
  const summary=container.querySelector('summary');
  container.hidden=!r.thinking&&!searches.length&&!refs.length&&!r.note;
  summary.textContent=[searches.length?'已查 '+searches.length+' 组':'',refs.length?'参考卡 '+refs.length+' 张':'',
    r.thinking?'模型思考':'',r.note?'兼容提示':''].filter(Boolean).join(' · ');
  container.querySelector('pre').textContent=[r.note,...searches.map(x=>x.source+' · '+x.query+' · '+x.count+' 条'),
    ...refs.map(x=>'prompt-craft · '+x),r.thinking].filter(Boolean).join('\n');
}
function trace(r={}){
  const details=el('details','aiTrace',el('summary'),el('pre'));
  updateTrace(details,r);return details;
}
function optionCard(card,chat,message){
  const box=el('fieldset','optionCard'),pg=S.p;
  const usable=()=>!S.task&&S.p===pg&&chat===conversation()&&chat.messages.at(-1)===message&&message.page===pg.id;
  box.disabled=!usable();
  const answer=(value,ids)=>{
    if(!usable())return;
    if(!value.trim())return notify('请先选择或填写内容');
    return ask(ids?'edit':'chat',value,undefined,ids);
  };
  const picks=[];
  if(card.mode==='sections'){
    box.append(el('legend','','选择要调整的段落'));
    for(const x of pg.sections){
      const input=el('input');input.type='checkbox';input.disabled=x.locked;
      picks.push({x,input});
      box.append(el('label','pick',input,'【'+x.title+'】'+(x.locked?'已锁定 · ':'')+x.text.slice(0,30)));
    }
    box.append(btn('仅改所选段落',()=>{
      const targets=picks.filter(p=>p.input.checked&&!p.x.locked).map(p=>p.x);
      if(!targets.length)return notify('请至少选一个未锁定段落');
      return answer('本次只调整：'+targets.map(x=>x.title).join('、'),targets.map(x=>x.id));
    },'primary'));
  }else if(card.mode==='form'){
    for(const [i,g] of card.groups.entries()){
      const label=g.title||'问题 '+(i+1);
      const input=select(g.items,g.items[0],()=>{},label);
      picks.push({label,input});box.append(el('label','',label,input));
    }
    box.append(btn('提交问卷',()=>answer(picks.map(x=>x.label+'：'+x.input.value).join('\n')),'primary'));
  }else{
    const group=card.groups[0],multi=card.mode==='multi';
    if(group.title)box.append(el('legend','',group.title));
    for(const value of group.items){
      if(!multi){box.append(btn(value,()=>answer(value),'line'));continue;}
      const input=el('input');input.type='checkbox';
      picks.push({value,input});box.append(el('label','pick',input,value));
    }
    const custom=field('','自定义回答',()=>{});custom.maxLength=200;
    const submit=btn(multi?'确认选择':'发送回答',()=>answer([...picks.filter(x=>x.input.checked).map(x=>x.value),
      custom.value.trim()].filter(Boolean).join('、')),'primary');
    custom.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)submit.click();};
    box.append(custom,row(multi?btn('全选 / 清空',()=>{
      const on=!picks.every(x=>x.input.checked);for(const p of picks)p.input.checked=on;
    }):null,submit));
  }
  if(box.disabled)box.append(hint('只读 · 仅当前页最新问题可回答'));
  return box;
}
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
    ...c.models.map(m=>div(row(el('span','grow',m.model+' · '+m.url+(m.keyed?' · 已设密钥':'')),
      btn('移除',()=>confirm('移除此模型及本地密钥？')&&config({remove:m.id}),'danger')),
      check('通用接口关闭思考时传 chat_template_kwargs',m.template,
        v=>config({tune:m.id,effort:m.effort||'default',template:v})))),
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
  const model=select(conf.models.map(m=>[m.id,m.model]),S.model||conf.models[0]?.id,v=>{S.model=v;assistant();},'对话模型');
  if(!model.value&&conf.models.length)model.selectedIndex=0;
  S.model=model.value;
  const current=conf.models.find(m=>m.id===S.model);
  const effort=select(effortChoices,current?.effort||'default',async v=>{
    try{await tuneModel(current,{effort:v});}finally{assistant();}
  },'思考强度');
  effort.disabled=!current||!!S.task;
  const messages=el('div','messages');
  for(const m of c?.messages||[]){
    const card=m.role==='assistant'&&!m.failed&&CreativeReplies.options(m.content);
    const structured=m.role==='assistant'&&!card&&(m.structured||/<(?:draft|options)\b/i.test(m.content));
    const body=structured?el('details','aiTrace',el('summary','','查看模型原文'),el('pre','',m.content)):
      el('p','',card?card.prose:m.content);
    const block=el('div','message '+m.role,el('strong','',m.role==='user'?'我':m.model||'助手'),
      replyInfo.has(m)?trace(replyInfo.get(m)):null,body);
    if(card)block.append(optionCard(card,c,m));
    else if(m.role==='assistant'&&!m.failed&&!structured)block.append(btn('追加到正文',()=>addText(m.content,'AI 草稿')));
    if(m.role==='assistant'&&['edit','layout','manga'].includes(m.retry)&&m.page===S.p.id&&m===c.messages.at(-1)&&!S.task)
      block.append(btn('重试格式化',()=>ask(m.retry,'请按要求重新整理上一条回复的格式，保留原意。',undefined,m.targets)));
    if(m.role==='user')block.append(btn('记住偏好',async()=>{
      const value=prompt('确认要长期保存的文字',m.content);
      if(!value?.trim())return;
      S.config=await api('configure',{memory:[S.config.memory,value.trim()].filter(Boolean).join('\n'),enabled:S.config.enabled});
      notify(S.config.enabled?'已记住偏好':'已保存，长期记忆尚未开启');
    }));
    messages.append(block);
  }
  if(S.task?.chat===key)messages.append(el('div','message aiLive',trace(S.task.latest),
    el('p','',S.task.latest?.text||'正在生成…')));
  if(!c?.messages.length&&!S.task)messages.append(el('div','empty',el('strong','','创作助手'),
    ...['为当前场景设计三个镜头','检查角色外貌是否一致','让光影更有层次'].map(t=>btn(t,()=>{promptBox.value=t;S.drafts[key]=t;promptBox.focus();},'line'))));
  const promptBox=area(S.drafts[key]||'','描述想法或 @技能',v=>S.drafts[key]=v);
  const preset=select(['通用','MOSS 英文写实','动漫标签','视频运镜',...S.doc.skills.map(x=>'@'+x.title)],S.preset||'通用',v=>S.preset=v,'写作预设');
  const send=mode=>ask(mode,promptBox.value);
  const controls=row(btn('附件',()=>pick('image/*,.txt,.md',attachFile)),btn('改稿',()=>send('edit')),
    S.task?null:btn('先提问',()=>ask('question',promptBox.value||'先帮我确定当前画面的创作方向')),
    S.task?btn('停止',stopAI,'danger'):btn('发送',()=>send('chat'),'primary'));
  if(!S.task&&c?.messages.some(m=>m.role==='user')){
    controls.prepend(btn('重发',()=>ask('chat',c.messages.slice().reverse().find(m=>m.role==='user').content)));
  }
  root.replaceChildren(row(el('strong','grow','AI 对话'),btn('待审 '+S.inbox.length,inbox),btn('＋',newChat,'','新对话')),
    row(c?select(S.s.chats.map(t=>[t.id,t.title]),c.id,id=>{S.attachment=null;S.chat[S.s.id]=id;assistant();},'会话'):hint('新对话'),
      conf.models.length?model:btn('配置模型',settingsView,'active')),
    row(preset,check('后备',S.fallback,v=>S.fallback=v)),
    row(hint('思考'),effort,check('本地查词',S.lookup,v=>S.lookup=v),check('提示词技能',S.craft!==false,v=>{S.craft=v;assistant();})),messages,reviewPatches(),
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
async function ask(mode,request,focus,targets){
  if(S.task)return notify('上一条回复尚未结束');
  const first=S.config.models.find(m=>m.id===S.model);
  if(!first)return settingsView();
  const chain=[first,...(S.fallback?S.config.models.filter(m=>m!==first).slice(0,7):[])];
  const pg=S.p,s=S.s,oldKey=conversation()?.id||s.id;
  const base=structuredClone(pg.sections),source=structuredClone(pg);
  const skills=S.doc.skills.filter(t=>request.includes('@'+t.title)||S.preset==='@'+t.title);
  const actors=CreativeReplies.actors(S.doc.characters,request+'\n'+M.positive(s,pg));
  const lookup=!!S.lookup,craft=S.craft!==false;
  const ctx={page:pg.title,style:s.style,sections:base.map(x=>[x.title,x.text,x.locked]),characters:actors.map(a=>[a.title,a.traits,a.clothes]),
    story:s.notes,layout:pg.boxes,panels:pg.panels};
  const question='只提出一个简短问题和一张选项卡。单选用 <options>，多选用 <options multi>，'+
    '分组问卷用 <options form> 并用 # 标题分组，每项独立一行，最后以 </options> 结束。'+
    '如需用户选段改稿，仅附 <options sections></options>，无需列段落。';
  const ways={chat:'以创作助手身份回答。若用户已回答选项，请直接按选择创作。需要修改原稿时可用 <draft> 包裹含 index 和 text 的 JSON 数组，编号从 0 开始。',
    question,edit:'只返回 JSON 数组，每项包含 index（从 0 开始）和 text，给出需要修改的未锁定段落全文。',
    translate:'仅返回译文。',polish:'仅返回润色后的片段。',vision:'描述图中主体、风格、镜头和光影，输出可直接用于绘图的提示词。',
    manga:'只返回 JSON 数组，每格含 text、shot、dialogue 三个字符串。',layout:'只返回 JSON 数组，每项含 text、x、y、w、h，左上角为原点，坐标和尺寸在 0 到 1 之间。'};
  const instruction=[ways[mode],'写作预设 '+(S.preset||'通用'),...skills.map(x=>x.text)].join('\n');
  const part=focus?(focus.l<focus.r?focus.x.text.slice(focus.l,focus.r):focus.x.text):'';
  const attachment=S.attachment;
  const promptText=[request,part,attachment?.text||'',JSON.stringify(ctx)].join('\n');
  const history=conversation()?.messages.filter(m=>!m.failed).slice(-16).map(({role,content})=>({role,content}))||[];
  if(!request.trim())return notify('请输入创作要求');
  if(!confirm('发送给以下模型\n'+chain.map(m=>m.model+' · '+m.url).join('\n')+
    '\n\n包含当前页、系列笔记、写作预设、最近 '+history.length+' 条消息'+
    (actors.length?'、匹配角色（'+actors.map(x=>x.title).join('、')+'）':'')+
    (S.config.enabled?'、长期偏好':'')+(attachment?'、附件 '+attachment.name:'')+
    (lookup?'\n已允许本地查词。命中的标签、译文、作品及上述角色特征将发给所选模型，最多 4 轮请求。':'')+
    (craft?'\n已启用内置 prompt-craft 提示词技能（随包，离线）；模型可按需读取其中的参考卡。':'')+
    (S.fallback?'\n首选无输出时将依次尝试后备模型。':'')))return;
  const c=conversation()||newChat(),task={chat:c.id};S.task=task;
  let reply=null;
  c.messages.push({role:'user',content:request});
  S.drafts[oldKey]='';S.attachment=null;change('AI 对话');assistant();
  try{
    if(lookup||targets)await flush();
    if(task.cancel)return;
    const result=await api('start',{models:chain.map(m=>m.id),history,instruction,prompt:promptText,image:attachment?.image,
      lookup,craft,actors:actors.map(x=>x.id),page:pg.id,rev:S.rev,sections:targets,
      include_memory:S.config.enabled,memory_version:S.config.memory_version,confirm:true});
    task.id=result.id;
    for(;;){
      await new Promise(resolve=>setTimeout(resolve,320));
      const r=await api('poll',{id:task.id,stop:!!task.cancel});
      if(task.cancel)break;
      task.latest=r;
      if(r.status==='running'){
        if(conversation()===c){
          const live=$('assistant').querySelector('.aiLive');
          if(live){
            updateTrace(live.querySelector('details'),r);
            live.querySelector('p').textContent=r.text||'正在生成…';
            live.parentElement.scrollTop=live.parentElement.scrollHeight;
          }
        }
        continue;
      }
      if(r.text||r.thinking){
        reply={role:'assistant',content:r.text,model:r.model,page:pg.id,failed:r.status!=='done',
          structured:['edit','layout','manga','polish','translate'].includes(mode)};
        c.messages.push(reply);
        replyInfo.set(reply,{thinking:r.thinking,lookups:r.lookups,refs:r.refs,note:r.note});
      }
      if(r.status!=='done')throw Error(r.error);
      if(CreativeReplies.options(r.text))break;
      const patches=[];
      const patch=(x,t)=>{
        if(!x||x.locked||typeof t!=='string'||t===x.text)return;
        if(t.length>32000||t.includes('\0')||patches.some(a=>a.section===x.id))
          throw Error('建议过长或重复，已保留对话原文');
        patches.push({section:x.id,original:x.text,text:t,title:x.title,translate:mode==='translate'});
      };
      if(!S.doc.series.includes(s)||!s.pages.includes(pg))break;
      if(mode==='edit'||(mode==='chat'&&/<draft\s*>/i.test(r.text))){
        for(const {x,text} of CreativeReplies.edits(r.text,base,targets))patch(x,text);
        if(!patches.length)notify('没有符合所选范围的未锁定修改');
      }else if(focus){
        const {x,l,r:end}=focus,orig=base.find(a=>a.id===x.id);
        const clean=CreativeReplies.draft(r.text);
        patch(orig,mode==='translate'?clean.replace(/^(?:〔[译譯]〕|[译譯][：:])\s*/,''):
          l<end?orig.text.slice(0,l)+clean+orig.text.slice(end):clean);
      }else if(mode==='layout'||mode==='manga'){
        const rows=CreativeReplies.json(r.text);if(!Array.isArray(rows)||!rows.length)throw Error('模型未给出有效分镜');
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
  }catch(error){
    if(reply&&!reply.failed&&['chat','edit','layout','manga'].includes(mode)){
      reply.retry=mode==='chat'?'edit':mode;
      if(targets)reply.targets=targets;
    }
    notify(error.message||'回复处理失败，原文已保留');
  }finally{S.task=null;change('AI 回复');assistant();}
}
