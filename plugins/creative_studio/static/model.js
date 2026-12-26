'use strict';
const CreativeModel=(()=>{
  const id=()=>crypto.randomUUID().replaceAll('-','');
  const section=(title='新段落',text='')=>({id:id(),title,text,locked:false});
  const page=(title='第 1 页')=>({id:id(),title,negative:'',sections:['主体','环境','镜头与光影'].map(t=>section(t)),boxes:[],panels:[]});
  const series=title=>({id:id(),title,pages:[page()],chats:[],notes:'',style:''});
  const positive=(s,p)=>[s.style,...p.sections.map(x=>x.text)].map(x=>x?.trim()).filter(Boolean).join('\n');
  function duplicate(pg){
    const p=structuredClone(pg);
    p.id=id();p.title+=' · 副本';delete p.pending;
    for(const x of [...p.sections,...p.boxes,...p.panels]) x.id=id();
    return p;
  }
  function splitSections(s){
    const rows=[];
    for(const line of s.split('\n')){
      const m=line.match(/^【([^】]+)】(.*)$/);
      if(m) rows.push(section(m[1],m[2]));
      else if(!rows.length) rows.push(section('正文',line));
      else rows.at(-1).text+=(rows.at(-1).text?'\n':'')+line;
    }
    return rows;
  }
  function apply(pg,patch){
    const x=pg.sections.find(t=>t.id===patch.section);
    if(!x || x.locked || x.text!==patch.original || typeof patch.text!=='string')
      throw Error('段落已锁定或原文有变化，未覆盖新稿');
    if(patch.translate) x.translation=patch.text;
    else {x.text=patch.text;delete x.translation;}
  }
  const rect=(x=0,y=0,w=1,h=1)=>({id:id(),title:'画面',text:'',label:'object',x,y,w,h,locked:false});
  const clamp=(v,a=0,b=1)=>Math.min(b,Math.max(v,a));
  function layout(s,p,items=p.boxes){
    const W=p.width||1024,H=p.height||1536,X=Math.floor(W/2),Y=Math.floor(H/2);
    return {summary:{canvas:'single',caption:positive(s,p)},items:items.filter(b=>!b.hidden).map(b=>{
      const bbox=[Math.round(b.y*H)-Y,Math.round(b.x*W)-X,Math.round((b.y+b.h)*H)-Y,Math.round((b.x+b.w)*W)-X];
      const caption=[b.shape==='ellipse'?'ellipse':b.points?'polygon':'',b.character,b.shot,b.text].filter(Boolean).join(', ');
      return {label:b.label||'object',caption,bbox,...(b.label==='text'?{text:b.dialogue||b.text}:{})};
    }),bbox_coord_space:'abs_centralized',bbox_format:'yxyx'};
  }
  function importLayout(data,pg){
    const j=data.moss_draft_skeleton||data;
    const width=Number(j.width||pg.width||1024), height=Number(j.height||pg.height||1536);
    const boxes=(j.items||j.boxes).map(b=>{
      let [a,c,d,e]=(b.bbox||b.box).map(Number);
      if(j.bbox_format==='yxyx') [a,c,d,e]=[c,a,e,d];
      if(j.bbox_coord_space==='abs_centralized'){
        a+=width>>1;d+=width>>1;c+=height>>1;e+=height>>1;
      }
      const x=clamp(a/width),y=clamp(c/height),w=clamp(d/width)-x,h=clamp(e/height)-y;
      if(!(w>0&&h>0)) throw Error('布局区域无效');
      return {...rect(x,y,w,h),title:b.name||b.label||'区域',text:b.caption||'',dialogue:b.text||'',label:b.label||'object'};
    });
    return {width,height,boxes};
  }
  function mangaPage(src,i){
    const pg=page('第 '+(i+1)+' 页');
    const nodes=src.panels||[];
    function parse(t,r,depth){
      if(depth>24) throw Error('分格嵌套过深');
      if(t.panel!=null){
        const b=nodes.find(x=>x.id===t.panel)||{};
        pg.panels.push({...r,text:b.action||'',shot:[b.framing,b.angle].filter(Boolean).join(' '),
          dialogue:(b.lines||[]).map(l=>[l.speaker,l.text].filter(Boolean).join(' ')).join('\n'),bleed:!!t.bleed});
        return;
      }
      const x=t.axis==='x',k=x?'w':'h',v=x?'x':'y',ratio=clamp(Number(t.ratio),.02,.98);
      const a={...r,[k]:r[k]*ratio},b={...r,id:id(),[k]:r[k]-a[k],[v]:r[v]+a[k]};
      parse(t.first,a,depth+1);parse(t.second,b,depth+1);
    }
    if(src.root) parse(src.root,rect(),0);
    return pg;
  }
  function penna(data){
    const rows=Array.isArray(data)?data:(data.entries||data.items||[data]),characters=[],projects=[];
    for(const r of rows){
      if(r.Name){
        const clothes=Object.keys(r).filter(k=>/^Clothing(-\d+)?$/.test(k)&&r[k]).map(k=>
          [r[k+'-name'],r[k]].filter(Boolean).join(' · '));
        characters.push({id:id(),title:String(r.Name),ip:String(r.ip||''),alias:String(r.Alias||''),
          info:String(r.Intro||''),traits:String(r.Traits||''),clothes});
      }else if(typeof r.text==='string'){
        const s=series(r.title||r.category||'导入的系列'),pg=s.pages[0];
        if(r.kind==='layout'){
          const j=JSON.parse(r.text);
          Object.assign(pg,importLayout(j,pg));pg.sections=[section('画面',j.caption||j.summary?.caption||'')];s.original=r.text;
        }else if(r.kind==='manga'){
          const j=JSON.parse(r.text);
          s.pages=j.pages.map(mangaPage);s.original=r.text;s.style=j.style||'';s.notes=j.world||'';
        }else pg.sections=splitSections(r.text);
        projects.push(s);
      }
    }
    if(!projects.length&&!characters.length) throw Error('未找到支持的角色或档案条目');
    return {projects,characters};
  }
  function sceneText(item){
    const out={};
    for(const key of ['text','shot','dialogue']){
      const v=item?.[key]??'';
      if(typeof v!=='string'||v.length>32000||v.includes('\0'))throw Error('分镜或布局文字无效，原画面已保留');
      out[key]=v;
    }
    return out;
  }
  return {id,section,page,series,positive,duplicate,splitSections,apply,rect,clamp,layout,importLayout,penna,sceneText};
})();
if(typeof module!=='undefined') module.exports=CreativeModel;
