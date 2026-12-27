'use strict';
function panelGrid(i,n){
  const rows=Math.max(1,Math.round(Math.sqrt(n*1.4))),col=Math.ceil(n/rows),nr=Math.ceil(n/col);
  const count=Math.floor(i/col)===nr-1?n-(nr-1)*col:col;
  return M.rect((i%col)/count,Math.floor(i/col)/nr,1/count,1/nr);
}
function drawCanvas(root,manga){
  const p=S.p,key=manga?'panels':'boxes',items=p[key];
  const b=items.find(x=>x.id===S.picked)||items[0];
  S.picked=b?.id;
  const cv=el('canvas','board'),wrap=el('div','canvasWrap',cv),side=div(),tools=row();
  cv.width=p.width||1024;cv.height=p.height||1536;
  const W=cv.width,H=cv.height,c=cv.getContext('2d');
  const commit=t=>{change(t);editor();};
  function allow(){if(!b||b.locked)throw Error('请先选择并解锁');}
  function add(x){items.push(x);S.picked=x.id;commit('添加区域');}
  function replace(rows){
    if(items.some(x=>x.locked))throw Error('请先解锁页面');
    if(items.length&&!confirm('替换本页现有布局？'))return;
    p[key]=rows;S.picked=null;commit('替换布局');
  }
  function split(horizontal){
    allow();const axis=horizontal?'x':'y',size=horizontal?'w':'h';
    if(b[size]<.08)return;
    b[size]/=2;const next={...b,id:M.id(),[axis]:b[axis]+b[size],text:'',dialogue:''};
    items.splice(items.indexOf(b)+1,0,next);commit('拆分格子');
  }
  function merge(){
    allow();
    const v=items.find(t=>t!==b&&!t.locked&&((t.y===b.y&&t.h===b.h&&Math.abs(t.x-b.x-b.w)<.0001)||
      (t.x===b.x&&t.w===b.w&&Math.abs(t.y-b.y-b.h)<.0001)));
    if(!v)throw Error('右方或下方没有同边相邻格');
    b.w=Math.max(b.x+b.w,v.x+v.w)-b.x;b.h=Math.max(b.y+b.h,v.y+v.h)-b.y;
    b.text=[b.text,v.text].filter(Boolean).join(' ');b.dialogue=[b.dialogue,v.dialogue].filter(Boolean).join(' ');
    items.splice(items.indexOf(v),1);commit('合并格子');
  }
  function figure(x,y,w,h,pose){
    const r=Math.min(w/5,h/8),cx=x+w*.5,cy=y+h*.5;
    c.save();c.translate(cx,cy);c.scale(r,r);c.lineCap='round';c.lineWidth=.12;c.strokeStyle='#364151';c.fillStyle='#fcfbf7';
    c.beginPath();c.ellipse(0,-1.9,.65,.83,0,0,Math.PI*2);c.fill();c.stroke();
    function path(...points){c.beginPath();points.forEach(([a,v])=>c.lineTo(a,v));c.stroke();}
    path([0,-1],[0,.9]);path([-.7,-.65],[.7,-.65]);path([-.4,.9],[.4,.9]);
    path([-.7,-.65],[-1,.2],[-.8,.95]);path([.7,-.65],[1.15,pose==='挥手'?-1.2:.1],[1.3,pose==='挥手'?-2:.9]);
    for(const k of [-1,1])path([k*.38,.9],[k*(pose==='跑步'?1.1:.55),pose==='坐姿'?.9:1.9],[k*.72,pose==='坐姿'?2:2.9]);
    c.restore();
  }
  function draw(clean=false){
    c.fillStyle='#fcfbf8';c.fillRect(0,0,W,H);
    const font=Math.max(12,Math.round(W/40));
    items.forEach((a,i)=>{
      if(a.hidden)return;
      const pad=manga&&!a.bleed?W*.009:0,x=a.x*W+pad,y=a.y*H+pad,w=Math.max(1,a.w*W-2*pad),h=Math.max(1,a.h*H-2*pad);
      const tilt=(a.tilt||0)*w/100;
      c.save();c.beginPath();
      if(a.shape==='ellipse')c.ellipse(x+w/2,y+h/2,w/2,h/2,0,0,Math.PI*2);
      else if(a.points)for(const [u,v] of a.points)c.lineTo(x+u*w,y+v*h);
      else {c.moveTo(x+Math.max(tilt,0),y);c.lineTo(x+w+Math.min(tilt,0),y);c.lineTo(x+w-Math.max(tilt,0),y+h);c.lineTo(x-Math.min(tilt,0),y+h);}
      c.closePath();c.fillStyle=manga?'#ebeeee':['#6c9cdb60','#80c8aa60','#f8b67b60'][i%3];c.fill();
      c.strokeStyle=!clean&&a===b?'#008b83':'#303d4b';c.lineWidth=W*(!clean&&a===b?.006:.003);c.stroke();c.clip();
      if(a.pose&&a.pose!=='无')figure(x+(a.fx??.5)*w-w/2,y+(a.fy??.5)*h-h/2,w,h,a.pose);
      c.fillStyle='#233346';c.font='bold '+font+'px sans-serif';
      c.fillText((p.rtl&&manga?items.length-i:i+1)+'  '+(a.shot||a.title),x+font*.6,y+font*1.4,w-font);
      c.font=font+'px sans-serif';c.fillText(a.text||'',x+font*.6,y+h-font*.55,w-font);
      if(a.dialogue){
        const length=Math.min(w*.9,c.measureText(a.dialogue).width+font*2);
        c.fillStyle='white';c.beginPath();c.ellipse(x+w*.5,y+h*.29,length/2,font*1.1,0,0,Math.PI*2);c.fill();c.stroke();
        c.fillStyle='#253140';c.textAlign='center';c.fillText(a.dialogue,x+w*.5,y+h*.29+font*.3,Math.max(1,length-font));
      }
      c.restore();
      if(!clean&&a===b&&!a.locked){c.fillStyle='#008b83';c.fillRect(x+w-20,y+h-20,20,20);}
    });
  }
  const relations=el('div','spatialPreview');
  function showRelations(){
    relations.hidden=manga||!p.autoSpatial;
    if(relations.hidden)return;
    const {regions,summary,limited}=M.spatialNotes(items);
    const current=regions.find(r=>r.box===b);
    relations.replaceChildren(hint('编号对应图层，列表下方的图层在前。'+
      (limited?'重叠较多，仅描述最前面的 64 组。':'')),
      el('div','',current?current.name+' · '+current.notes.join(', '):'请选择可见区域'),
      el('div','hint',summary.join('. ')));
  }
  const update=()=>{draw();showRelations();change('编辑画面');};
  function coord(e){const r=cv.getBoundingClientRect();return [M.clamp((e.clientX-r.left)/r.width),M.clamp((e.clientY-r.top)/r.height)];}
  let drag=null;
  cv.onpointerdown=e=>{
    const [x,y]=coord(e);
    let hit=items.slice().reverse().find(a=>!a.hidden&&x>=a.x&&y>=a.y&&x<=a.x+a.w&&y<=a.y+a.h);
    if(hit?.locked)return;
    if(hit&&hit!==b){S.picked=hit.id;editor();return;}
    if(!hit) {if(!manga)add(M.rect(Math.min(.9,x),Math.min(.9,y),.1,.1));return;}
    drag={x,y,base:{...b},scale:b.x+b.w-x<.06&&b.y+b.h-y<.06};cv.setPointerCapture(e.pointerId);
  };
  cv.onpointermove=e=>{
    if(!drag)return;
    const [x,y]=coord(e),{base}=drag;
    if(drag.scale){b.w=M.clamp(base.w+x-drag.x,.02,1-b.x);b.h=M.clamp(base.h+y-drag.y,.02,1-b.y);}
    else {b.x=M.clamp(base.x+x-drag.x,0,1-b.w);b.y=M.clamp(base.y+y-drag.y,0,1-b.h);}
    draw();showRelations();preview();
  };
  cv.onpointerup=cv.onpointercancel=()=>{if(drag){drag=null;commit('移动或缩放');}};
  function dimension(key,n){
    const a=field(n,key==='width'?'宽度':'高度',()=>{},'number');a.min=64;a.max=8192;
    a.onchange=()=>{p[key]=Math.round(M.clamp(+a.value,64,8192));commit('画布尺寸');};return a;
  }
  tools.append(dimension('width',W),hint('×'),dimension('height',H),btn('PNG',()=>{
    draw(true);cv.toBlob(blob=>download(p.title+'.png',blob));draw();
  }),btn('AI 排版',()=>ask(manga?'manga':'layout',prompt('画面要求',S.s.notes)||'')));
  if(manga){
    for(const count of [1,3,4,6])tools.append(btn(count+' 格',()=>{
      const arr=Array.from({length:count},(_,i)=>({...panelGrid(i,count),title:'分镜',pose:'站姿',text:items[i]?.text||'',dialogue:items[i]?.dialogue||''}));
      replace(arr);
    }));
    tools.append(btn('左右拆分',()=>split(true)),btn('上下拆分',()=>split(false)),btn('合并',merge),
      check('右起',p.rtl,v=>{p.rtl=v;update();}),btn('抽镜头',()=>{
        for(const x of items)if(!x.locked)x.shot=['远景','全景','中景','近景','特写'][Math.floor(Math.random()*5)];
        commit('抽镜头');
      }),btn('转区域',()=>{
        if(p.boxes.some(x=>x.locked))throw Error('区域仍有锁定内容');
        if(p.boxes.length&&!confirm('替换本页区域？'))return;
        p.boxes=items.flatMap(x=>[{...x,id:M.id()},...(x.dialogue?[{...M.rect(x.x+x.w*.1,x.y+x.h*.1,x.w*.8,x.h*.25),label:'text',text:x.dialogue}]:[])]);
        S.mode='区域';S.picked=null;change('分镜转区域',true);
      }),btn('逐格转页',()=>{
        const copy=p.rtl?[...items].reverse():items;
        for(const [i,x] of copy.entries()){
          const pg=M.page(p.title+' · '+(i+1));pg.sections=[M.section('分镜',[x.shot,x.character,x.text,x.dialogue].filter(Boolean).join(' '))];
          S.s.pages.push(pg);
        }
        change('逐格转页',true);
      }));
  }else{
    for(const [name,shape] of [['矩形','rect'],['椭圆','ellipse'],['多边形','poly']])tools.append(btn('＋ '+name,()=>{
      const x={...M.rect(.15,.2,.45,.4),title:name,shape};
      if(shape==='poly')x.points=[[0,.2],[.6,0],[1,.45],[.7,1],[.1,.8]];
      add(x);
    }));
    tools.append(btn('导入预演 / 布局',()=>pick('.json',async f=>{
      const data=M.importLayout(JSON.parse(await f.text()),p);
      if(items.some(x=>x.locked))throw Error('请先解锁');
      if(!items.length||confirm('替换布局及尺寸？')){Object.assign(p,data);commit('导入布局');}
    })));
    if(S.pre?.available)tools.append(btn('3D 构图',()=>switchMode('构图')));
    tools.append(check('包含自动空间关系',p.autoSpatial,v=>{p.autoSpatial=v;update();}));
  }
  side.append(el('strong','sub',manga?'分镜':'图层'),...items.map((x,i)=>btn((i+1)+'  '+x.title+(x.locked?' · 已锁定':''),()=>{S.picked=x.id;editor();},'line '+(x===b?'active':''))));
  if(b){
    const index=items.indexOf(b);
    side.append(row(btn(b.locked?'解锁':'锁定',async()=>{await flush();b.locked=!b.locked;commit('切换锁定');await flush();}),
      btn('↑',()=>move(items,index,-1)),btn('↓',()=>move(items,index,1)),
      btn('删除',()=>{allow();items.splice(index,1);commit('删除区域');})));
    if(!b.locked){
      const edit=(k,v)=>{b[k]=v;update();};
      side.append(field(b.title,'图层名称',v=>edit('title',v)),area(b.text,'画面描述',v=>edit('text',v)),
        field(b.dialogue,'对白',v=>edit('dialogue',v)),field(b.shot,'镜头',v=>edit('shot',v)),
        select([['','角色'],...S.doc.characters.map(x=>[x.title+', '+x.traits,x.title])],b.character||'',v=>{b.character=v;b.label=v?'character':'object';update();},'绑定角色'),
        select(['无','站姿','挥手','跑步','坐姿'],b.pose||'无',v=>edit('pose',v),'人偶姿势'),
        check('隐藏',b.hidden,v=>edit('hidden',v)));
      if(manga)side.append(check('出血',b.bleed,v=>edit('bleed',v)));
      else side.append(select([['object','物体'],['character','人物'],['text','文字']],b.label,v=>edit('label',v),'区域类型'));
      const slider=(title,value,min,max,fn)=>{
        const a=field(value,title,v=>{fn(+v);update();},'range');a.min=min;a.max=max;a.value=value;side.append(hint(title),a);
      };
      slider('斜切',b.tilt||0,-30,30,v=>b.tilt=v);
      slider('人偶横向',(b.fx??.5)*100,0,100,v=>b.fx=v/100);
      slider('人偶纵向',(b.fy??.5)*100,0,100,v=>b.fy=v/100);
      if(b.points)for(const [i,point] of b.points.entries()){
        slider('顶点 '+(i+1)+' X',point[0]*100,0,100,v=>point[0]=v/100);
        slider('顶点 '+(i+1)+' Y',point[1]*100,0,100,v=>point[1]=v/100);
      }
    }
  }
  side.className='inspector';root.append(tools,relations,el('div','drawing',wrap,side));draw();showRelations();
}
