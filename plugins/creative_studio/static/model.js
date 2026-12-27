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
  function position(x,y){
    const col=x<1/3?'left':x>2/3?'right':'center';
    return y<1/3?'upper '+col:y>2/3?'lower '+col:col;
  }
  function region(b,i){
    const left=clamp(b.x),top=clamp(b.y),right=clamp(b.x+b.w),bottom=clamp(b.y+b.h);
    const w=b.x>=0&&b.x+b.w<=1?b.w:right-left,h=b.y>=0&&b.y+b.h<=1?b.h:bottom-top,area=w*h;
    const edges=[];
    if(left<=.01)edges.push('left');
    if(right>=.99)edges.push('right');
    if(top<=.01)edges.push('top');
    if(bottom>=.99)edges.push('bottom');
    const approximate=!!(b.points||b.shape==='ellipse'||b.tilt);
    const notes=[position(left+w/2,top+h/2), (approximate?'bounding box ':'')+Math.round(area*100)+'% of frame'];
    if(w>=.9)notes.push('spans the frame width');
    if(b.label==='character'){
      const shot=edges.length&&h>=.6?'medium or close shot':h<.3?'long shot':h<.7?'full shot':'frame-filling full shot';
      if(!b.shot)notes.push(shot);
      notes.push(Math.round(h*100)+'% of frame height');
    }
    if(edges.length)notes.push('cropped at '+edges.join(' and ')+' edge'+(edges.length>1?'s':''));
    return {name:'Region '+(i+1),notes,left,top,right,bottom,w,h,area,approximate};
  }
  const visibleRegion=b=>!b.hidden&&!b.offscreen&&b.x<1&&b.y<1&&b.x+b.w>0&&b.y+b.h>0;
  function spatialNotes(items){
    const regions=[],summary=[];
    items.forEach((b,i)=>{if(visibleRegion(b))regions.push({...region(b,i),box:b});});
    // Canvas draws later layers on top. Bound dense pages to the foremost pairs.
    for(let i=regions.length-1;i>0;i--){
      const front=regions[i];
      for(let j=i-1;j>=0;j--){
        const back=regions[j];
        const x=Math.max(front.left,back.left),y=Math.max(front.top,back.top);
        const w=Math.min(front.right,back.right)-x,h=Math.min(front.bottom,back.bottom)-y;
        if(w<=0||h<=0||w*h<=.05*Math.min(front.area,back.area)+1e-12)continue;
        if(summary.length===64)return {regions,summary,limited:true};
        const part=position((x+w/2-back.left)/back.w,(y+h/2-back.top)/back.h);
        const where=w>=back.w-1e-12&&h>=back.h-1e-12?'entire area':part;
        const approximate=front.approximate||back.approximate;
        const relation=(approximate?'overlaps ':'covers ')+back.name+' ('+where+(approximate?', bounding boxes':'')+')';
        summary.push(front.name+' '+relation);
        front.notes.push(relation);
        back.notes.push(where+(approximate?' behind the bounding box of ':' covered by ')+front.name);
      }
    }
    return {regions,summary,limited:false};
  }
  function layout(s,p,items=p.boxes){
    const W=p.width||1024,H=p.height||1536,X=Math.floor(W/2),Y=Math.floor(H/2);
    const boxes=items.filter(visibleRegion);
    const auto=p.autoSpatial===true?spatialNotes(items):null;
    const summary=[positive(s,p),auto?.summary.join('. ')].filter(Boolean).join('\n');
    return {summary:{canvas:'single',caption:summary},items:boxes.map((b,i)=>{
      const bbox=[Math.round(b.y*H)-Y,Math.round(b.x*W)-X,Math.round((b.y+b.h)*H)-Y,Math.round((b.x+b.w)*W)-X];
      const caption=[b.shape==='ellipse'?'ellipse':b.points?'polygon':'',b.character,b.shot,b.text].filter(Boolean).join(', ');
      const r=auto?.regions[i];
      const description=r?[caption,r.name+': '+r.notes.join(', ')].filter(Boolean).join('\n'):caption;
      return {label:b.label||'object',caption:description,bbox,...(b.label==='text'?{text:b.dialogue||b.text}:{})};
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
  return {id,section,page,series,positive,duplicate,splitSections,apply,rect,clamp,layout,spatialNotes,importLayout,penna,sceneText};
})();
if(typeof module!=='undefined') module.exports=CreativeModel;
