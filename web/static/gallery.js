let galleryVersion=0, gallerySearch;
async function loadGallery(reset=false){
  if(window.MediaShelf?.load){
    const handled=await window.MediaShelf.load(reset);
    if(handled!==false)return;
  }
  return loadGalleryLegacy(reset);
}

// Legacy output-only renderer. It remains the no-plugin / old-host fallback.
async function loadGalleryLegacy(reset=false){
  if(!reset&&$('#more').disabled)return;
  // Consume a video deep link once. Refresh/search must resume normal pagination.
  const jump=reset && galleryVersion===0 && window.BridgeAnnotations?.target?.();
  const video=jump?.type==='gallery' ? jump.parts : null;
  const version=++galleryVersion;$('#more').disabled=true;
  if(video) $('#more').hidden=true;
  const query=video ? new URLSearchParams({file:video[1],kind:'video',limit:2}) : new URLSearchParams({limit:24,offset:reset?0:state.galOffset,q:$('#galQuery').value.trim(),kind:$('#galKind').value,fav:$('#onlyFavorites').ariaPressed==='true'?'1':'0'});
  try{
    const d=await api('/api/images?'+query);
    if(version!==galleryVersion)return;
    const host=$('#gal');if(reset)host.replaceChildren();
    if(video){
      const [scope,relative]=video, item=d.items[0];
      if(!scope || d.scope!==scope || (item && item.scope!==scope))
        throw new Error('输出目录已切换或标识不匹配，请切回原输出目录后重新定位。');
      if(!relative || d.items.length!==1 || item.kind!=='video' || item.relative!==relative)
        throw new Error('标记的视频已移动或不存在，请刷新图库查看当前作品。');
    }
    for(const item of d.items){
      const figure=document.createElement('figure');
      const mediaUrl=(typeof safeMediaURL==='function')?safeMediaURL(item.url):item.url;
      if(!mediaUrl) continue;
      const media=document.createElement(item.kind==='video'?'video':'img');media.src=mediaUrl;
      if(media.tagName==='IMG'){
        media.alt=item.name;media.loading='lazy';media.tabIndex=0;
        media.onclick=()=>openViewer(mediaUrl,item.name);media.onkeydown=e=>{if(e.key==='Enter')media.click();};
      }else{media.controls=true;media.preload='metadata';}
      const bar=document.createElement('figcaption');
      const label=document.createElement('span');label.textContent=item.name;label.title=item.relative;
      const star=document.createElement('button');star.textContent=item.favorite?'★':'☆';star.title='切换收藏';
      star.onclick=async()=>{
        star.disabled=true;
        try{
          const data=await post('/api/images/favorite',{file:item.relative,enabled:!item.favorite});
          item.favorite=data.favorite;star.textContent=data.favorite?'★':'☆';
          if($('#onlyFavorites').ariaPressed==='true')loadGallery(true);
        }finally{star.disabled=false;}
      };
      bar.append(label);
      const notes = window.BridgeAnnotations;
      if(notes && d.scope){
        const tools=document.createElement('div');
        tools.className='gallery-notes';
        notes.mount(tools, {
          type:'gallery', id:notes.key(d.scope,item.relative), title:item.name,
          getText:async()=>{
            if(item.kind!=='image')return item.name;
            const meta=await post('/api/intake/scan',{path:item.path});
            const text=[meta.positive,meta.negative].filter(x=>typeof x==='string'&&x.trim()).join('\n');
            if(!text)throw new Error('这张图片没有可翻译的提示词');
            return text;
          },
          getFavorite:()=>item.favorite,
          onFavorite:async enabled=>{
            const saved=await post('/api/images/favorite',{file:item.relative,enabled,scope:d.scope});
            item.favorite=saved.favorite;
            if($('#onlyFavorites').ariaPressed==='true')loadGallery(true);
            return item.favorite;
          },
          onJump:()=>item.kind==='video'?media.focus():openImagePanel(item.relative)
        });
        figure.append(media,bar,tools);
      }else{bar.append(star);figure.append(media,bar);}
      if(item.kind==='image'){
        const inspect=document.createElement('button');inspect.textContent='详情';inspect.onclick=()=>openImagePanel(item.relative);
        const ref=document.createElement('button');ref.textContent='参考图';ref.onclick=()=>useReference(item.relative);bar.append(inspect,ref);
      }
      host.append(figure);
      if(video && media.getClientRects?.().length){
        media.focus({preventScroll:true});
        figure.scrollIntoView({block:'center'});
      }
    }
    state.galOffset=(reset?0:state.galOffset)+d.items.length;
    if(video){
      $('#galMeta').textContent=`已定位视频：${video[1]} · 刷新图库返回列表`;
      return;
    }
    $('#galMeta').textContent=d.count?`已显示 ${state.galOffset} / ${d.count}`:'没有匹配的作品';
    $('#more').hidden=state.galOffset>=d.count;
  }catch(e){if(version===galleryVersion)$('#galMeta').textContent=e.message;}
  finally{if(version===galleryVersion)$('#more').disabled=false;}
}
$('#galQuery').oninput=()=>{clearTimeout(gallerySearch);gallerySearch=setTimeout(()=>loadGallery(true),220);};
$('#galKind').onchange=()=>loadGallery(true);
$('#onlyFavorites').onclick=e=>{e.currentTarget.ariaPressed=String(e.currentTarget.ariaPressed!=='true');loadGallery(true);};
function openViewer(url,name){
  $('#vimg').src=url;$('#vname').textContent=name;$('#viewer').classList.add('on');
  const file=new URL(url,location.origin).searchParams.get('path');
  $('#viewTools').hidden=!file;
  $('#viewTools').onclick=()=>{$('#vclose').click();openImagePanel(file);};
}
$('#vclose').onclick=()=>$('#viewer').classList.remove('on');
