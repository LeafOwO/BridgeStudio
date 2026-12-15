/* 收藏与标记独立页：从 index.html 外置，满足 CSP script-src 'self'。 */
(() => {
  'use strict';
  const A = window.BridgeAnnotations, $ = id => document.getElementById(id);
  const {el,choice,link,api,request} = A;
  const type = choice({'':'全部来源',...A.names}, '来源');
  const mode = choice({'':'全部记录',favorite:'仅收藏',marked:'仅标记',translated:'仅译文'}, '筛选');
  const color = choice({...A.colors,'':'全部颜色'}, '颜色');
  const initial = new URLSearchParams(location.search).get('type');
  if (Object.hasOwn(A.names,initial)) type.value=initial;
  $('filters').prepend(type,mode,color);
  let offset=0, version=0;
  const size=24;
  function render(item) {
    const row=el('article',null,'an-rowitem'), body=el('div'), actions=el('div');
    const id=JSON.parse(item.id);
    const label=item.title || (item.type==='style'?id[0]:item.type==='asset'?'资源 #'+id[1]:id.join(' / '));
    const title=el('strong', label, 'an-id'); title.title=label; body.append(title);
    const details=[item.color && A.colors[item.color],...(item.tags||[]).map(t=>'#'+t),item.note].filter(Boolean);
    if (details.length) body.append(el('div',details.join(' · ')));
    if (item.translation) {
      const result=el('details'); result.append(el('summary','译文 · '+item.target),el('pre',item.translation));
      body.append(result);
    }
    A.mount(actions,{...item,item,title:label});
    actions.append(link('定位来源',A.destination(item)));
    row.append(el('span',A.names[item.type],'an-hint'),body,actions); return row;
  }
  async function originals(source,q) {
    const params=new URLSearchParams({limit:size,q});
    let data, items;
    if (source==='gallery') {
      params.set('fav','1'); params.set('offset',offset);
      data=await request('/api/images?'+params);
      items=data.items.map(i=>({...A.gallery(i),favorite:true}));
    } else {
      const libs=(await request('/api/extractor/v1/libraries')).libraries;
      if (!libs.length) return {items:[],total:0};
      params.set('library',libs.map(l=>l.id).join(',')); params.set('favorite','1'); params.set('cursor',offset);
      data=await request('/api/extractor/v1/entries?'+params);
      items=data.items.map(i=>({type:'extractor',id:A.key(i.library_id,i.id),title:i.name||i.preview||i.id,
        favorite:true,getFavorite:()=>true,onFavorite:async on=>(await request('/api/extractor/v1/favorite',
          {library_id:i.library_id,entry_id:i.id,on})).favorite}));
    }
    const notes=new Map((await A.batch(items)).map(n=>[n.id,n]));
    return {items:items.map(i=>({...notes.get(i.id),...i})),total:data.count??data.total};
  }
  async function load(reset=true) {
    const seq=++version;
    if (reset) offset=0;
    const original=mode.value==='favorite' && ['gallery','extractor'].includes(type.value);
    color.disabled=$('tag').disabled=original;
    $('q').placeholder=original?'搜索来源收藏':'搜索标识、标签、备注';
    $('rows').replaceChildren(); $('status').textContent='正在查询…';
    $('prev').disabled=$('next').disabled=true;
    const q=$('q').value.trim();
    try {
      const data=original ? await originals(type.value,q) : await A.query({offset,limit:size,type:type.value,q,
        tag:$('tag').value.trim(),color:color.value,...(mode.value?{[mode.value]:true}:{})});
      if (seq!==version) return;
      if (offset && !data.items.length) {offset=Math.max(0,offset-size);return load(false);}
      const hint=!type.value && mode.value==='favorite'?' · 独立收藏，原收藏请切换到输出图库或抽取器':'';
      $('status').textContent=(data.total?'共 '+data.total+' 条':'暂无匹配记录，请更换筛选条件或去来源添加标记。')+hint;
      $('rows').replaceChildren(...data.items.map(render));
      $('prev').disabled=!offset; $('next').disabled=offset+data.items.length>=data.total;
      $('page').textContent=`第 ${1+offset/size} / ${Math.max(1,Math.ceil(data.total/size))} 页`;
    } catch(e) { if(seq===version) $('status').textContent=e.message; }
  }
  $('filters').onsubmit=e=>{e.preventDefault();load();};
  for (const selector of [type,mode,color]) selector.onchange=()=>load();
  $('prev').onclick=()=>{offset=Math.max(0,offset-size);load(false);};
  $('next').onclick=()=>{offset+=size;load(false);};
  window.addEventListener(A.EVENT,()=>load(false));
  window.addEventListener('focus',()=>load(false));
  async function configure(action) {
    $('save').disabled=$('clear').disabled=true;
    try {
      let payload;
      if(action) {
        payload={base_url:$('base').value,model:$('model').value,target:$('target').value,
                 key:action==='save'?$('secret').value:'',clear_key:action==='clear',remember:$('remember').checked};
        $('secret').value='';
      }
      const data=await api('settings',payload);
      $('base').value=data.base_url; $('model').value=data.model; $('target').value=data.target;
      $('remember').checked=data.remembered;
      $('message').textContent=data.fallback?'DPAPI 不可用，仅本进程保留密钥。':
        data.unavailable?'本进程无法使用密钥，请重新输入或清除。':data.remembered?'已用 Windows DPAPI 加密保存。':
        data.has_key?'密钥仅本进程可用，重启后请重新输入。':data.configured?'已配置 · 未设密钥，仅用于无需认证的接口。':'尚未配置翻译接口。';
    } catch(e) { $('message').textContent=e.message; }
    finally { $('save').disabled=$('clear').disabled=false; }
  }
  $('save').onclick=()=>configure('save'); $('clear').onclick=()=>configure('clear');
  configure(); load();
})();
