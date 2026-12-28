/* extractor 前端 · 事件绑定与启动入口 */
'use strict';

/* ---------------- 事件 ---------------- */

var bound = false;

function bindMix() {
  const open=$('#mixOpen'), dialog=$('#mixBox'), form=$('#mixForm');
  if (!open || !dialog || S.mode!=='plugin' || !S.canWrite) return;
  open.hidden=false;
  const msg=$('#mixStatus'), jobs=$('#mixJobs'), submit=$('#mixSubmit'), preview=$('#mixPreview');
  let ticket=null, generation=0, sending=false;
  const history=$('#mixHistory'), historyStatus=$('#mixHistoryStatus'), refresh=$('#mixRefresh');
  function labelFor(job){
    const origin=job.sources?.prompt;
    const prompt=job.prompt_asset!=null?'提示词 #'+job.prompt_asset:
      (origin?.source==='wardrobe'?'衣橱 V6':'本地池')+' · 种子 '+origin?.seed;
    return prompt+' × '+(job.style_asset!=null?'画风 #'+job.style_asset:'工作流默认');
  }
  function appendDraft(box,text){
    box.appendChild(el('pre',{class:'mix-caption',text}));
    box.appendChild(el('button',{class:'btn',type:'button',text:'追加到新增草稿',onclick:()=>{
      if(sending)return;
      const draft=$('#composeText');
      draft.value=[draft.value,text].filter(Boolean).join('\n');
      draft.dispatchEvent(new Event('input',{bubbles:true}));
      dialog.close();$('#composer').hidden=false;draft.focus();
    }}));
  }
  function details(job, title, expanded) {
    const scope=job.scope;
    const box=el('details'), summary=el('summary', {text:title});
    box.open=expanded;
    box.appendChild(summary);
    if (job.batch) {
      const time=job.time ? new Date(job.time*1000).toLocaleString() : '';
      box.appendChild(el('div',{class:'hint',text:`${time} · ${job.workflow} · 组合种子 ${job.seed} · 批次 ${job.batch}`}));
      if (job.prompt_id) box.appendChild(el('div',{class:'mix-queued',text:'prompt_id '+job.prompt_id}));
      if (job.error || job.message) box.appendChild(el('div',{class:'mix-error',text:[job.error,job.message].filter(Boolean).join(' · ')}));
    }
    if(job.positive){
      const origin=job.sources?.prompt||{};
      box.appendChild(el('div',{class:'hint',text:[origin.version&&('V'+origin.version),origin.selection?.character?.label,origin.selection?.scene?.label,origin.summary].filter(Boolean).join(' · ')}));
      appendDraft(box,job.positive);
    }
    if (job.sources) {
      for (const [role,label] of [['prompt','提示词'],['style','画风']]) {
        const source=job.sources[role];
        if (!source) continue;
        if(job[role+'_asset']==null) {
          if(role==='prompt'&&source.library)box.appendChild(el('div',{class:'hint',text:'提示词池 · '+source.library}));
          continue;
        }
        const filters=[source.library || '全部库',source.tag && '标签 '+source.tag,source.slug,source.source];
        const meta=[(source.collections || []).join(' / '),(source.tags || []).join(' / '),(source.models || []).join(' / ')];
        box.appendChild(el('div',{class:'hint',text:label+'来源：'+filters.concat(meta).filter(Boolean).join(' · ')}));
      }
    }
    if (notes && scope) {
      for (const [role,label] of [['prompt','提示词'],['style','画风']]) {
        const id=job[role+'_asset'];
        if (!id) continue;
        const slot=el('div',{text:label+' #'+id+' '}); box.appendChild(slot);
        const info={type:'asset',id:notes.key(scope,id),title:label+' #'+id};
        notes.mount(slot,{...info,getText:async()=>{
          const data=await notes.request('/api/intake/assets?'+new URLSearchParams({id,scope}));
          return [data[role]?.positive,data[role]?.negative].filter(Boolean).join(String.fromCharCode(10));
        }});
        slot.appendChild(notes.link('定位来源',notes.destination(info)));
      }
    } else if (notes && job.batch && !job.positive) {
      box.appendChild(el('div',{class:'hint',text:'旧批次没有索引标识，未关联当前库。'}));
    }
    if (job.workflow_models && job.workflow_models.length) {
      box.appendChild(el('div',{class:'hint',text:'工作流模型：'+job.workflow_models.join(' / ')}));
    }
    const params=el('pre',{text:job.params ? JSON.stringify(job.params,null,2) : '旧记录未保存参数'});
    if(job.positive)box.appendChild(el('details',{},el('summary',{text:'工作流参数'}),params));
    else box.appendChild(params);
    return box;
  }
  let historyRequest=0;
  async function loadBatches() {
    const id=++historyRequest;
    refresh.disabled=true;
    historyStatus.textContent='读取中…';
    try {
      const data=await request('mix/history?limit=50');
      if (id!==historyRequest) return;
      history.replaceChildren();
      historyStatus.textContent=data.items.length ? `最近 ${data.items.length} 条，按记录时间倒序` : '暂无随机批次。';
      for (const row of data.items) {
        const state=row.phase==='preflight' ? '预检失败 · 整批未提交' : (row.status==='queued' ? '已排队' : '提交失败');
        const position=row.total ? `${row.position}/${row.total}` : row.position;
        const title=`${state} · 第 ${position} 项 · ${labelFor(row)}`;
        const box=details(row,title,false);
        if (row.status==='failed') box.className='mix-error';
        history.appendChild(box);
      }
    } catch (e) {
      if (id===historyRequest) {
        history.replaceChildren();
        historyStatus.textContent='读取批次历史失败：'+e.message;
      }
    } finally { if(id===historyRequest)refresh.disabled=false; }
  }
  refresh.onclick=loadBatches;
  const provider=$('#mixProvider'), pool=$('#mixPool'), style=$('#mixStyle'), single=$('#mixSingle');
  const wf=$('#mixWf'), defaultStyle=new Option('保留工作流默认值','');
  let loading=false, drawing=false, indexReady=false, session=0;
  function reset(){
    generation++;ticket=null;submit.disabled=true;jobs.replaceChildren();
    msg.textContent='预览不会排队。确认后先核对整批节点、模型和 LoRA。';msg.className='';
  }
  function sync(){
    const generated=provider.value!=='index', local=provider.value==='pool';
    if(generated&&!defaultStyle.parentNode){style.prepend(defaultStyle);style.selectedIndex=0;}
    if(!generated&&defaultStyle.parentNode)defaultStyle.remove();
    $('#mixIndex').hidden=generated;
    $('#wardSelectors').hidden=provider.value!=='wardrobe';
    for(const b of form.querySelectorAll('#wardSelectors button'))b.disabled=drawing||sending||loading;
    $('#mixPoolRow').hidden=!local;
    $('#mixStyleFields').hidden=generated&&style.selectedIndex===0;
    $('#mixUniqueLabel').textContent=generated?'抽取正文不重复':'本批组合不重复';
    single.hidden=!generated;
    const missing=local&&!pool.value;
    single.disabled=loading||drawing||sending||missing;
    preview.disabled=single.disabled||!wf.value||(!generated&&!indexReady);
    $('#mixHelp').textContent=provider.value==='wardrobe'
      ?'访问本机衣橱 V6，仅请求 SFW。未选角色或场景时不自动指定。'
      :local?(missing?'没有可用的本地池，请检查提示词插件和池配置。':'本机抽取。批量从指定种子逐次递增，跳过重复项。')
      :indexReady?'从统一资源库选择提示词和画风，预览无需连接 ComfyUI。':'统一资源库不可用，可切换至本地池或衣橱。';
  }
  function busy(value){
    drawing=value;
    for(const field of form.querySelectorAll('input,select'))field.disabled=value||sending;
    sync();
  }
  form.oninput=()=>{reset();sync();};
  form.onchange=form.oninput;
  dialog.onclose=()=>{if(!sending){session++;reset();}};
  const promptApi=(name,body)=>window.BridgeSDK.api('/api/prompt/v1/'+name,{method:'POST',body:JSON.stringify(body)});
  const directory=$('#wardDirectory'), search=$('#wardSearch'), group=$('#wardGroup');
  const list=$('#wardList'), count=$('#wardCount'), back=$('#wardBack'), next=$('#wardNext');
  const labels={characters:'角色',scenes:'场景',outfits:'服装'};
  const selected={}, pageSize=24;
  let category='', rows=[], page=0, revision=0;
  function selectionChanged(){
    for(const kind of ['characters','scenes']){
      const item=selected[kind], field=$('#ward-'+kind);
      field.textContent=item?item.label:'选择'+labels[kind];
      field.title=item?[item.label,item.group,item.id].join(' · '):field.textContent;
      $('#clear-'+kind).hidden=!item;
    }
    reset();
  }
  function renderDirectory(){
    const query=search.value.trim().toLowerCase();
    const matches=rows.filter(x=>(!group.value||x.group===group.value)&&
      [x.label,x.group,x.id].join(' ').toLowerCase().includes(query));
    const pages=Math.ceil(matches.length/pageSize);
    page=Math.min(page,Math.max(0,pages-1));
    count.textContent=matches.length?matches.length+' 项 · '+(page+1)+' / '+pages:'没有匹配项';
    back.disabled=!page;next.disabled=page+1>=pages;
    list.replaceChildren();
    for(const x of matches.slice(page*pageSize,(page+1)*pageSize)){
      const readOnly=category==='outfits';
      const card=el(readOnly?'div':'button',{class:'ward-card',title:x.id},
        el('strong',{text:(x.active?'当前启用 · ':'')+x.label}),
        el('span',{text:[x.group,x.no_role&&'不保留角色'].filter(Boolean).join(' · ')||x.id}));
      if(!readOnly){
        card.type='button';card.setAttribute('aria-pressed',String(selected[category]?.id===x.id));
        card.onclick=()=>{selected[category]=x;selectionChanged();directory.close();};
      }
      list.appendChild(card);
    }
    list.scrollTop=0;
  }
  async function loadDirectory(kind){
    const id=++revision;
    category=kind;rows=[];page=0;search.value='';group.replaceChildren(new Option('全部分组',''));
    $('#wardTitle').textContent=labels[kind]+'目录';
    $('#wardHint').textContent=kind==='outfits'?'仅展示 0 级服装。启用状态由衣橱管理，此处不会修改全局设置。':
      kind==='characters'?'按名称、标签或作品检索。选择后用于本轮单抽及批量搭配。':'仅列出 0 级场景。选择后用于本轮单抽及批量搭配。';
    list.replaceChildren();count.textContent='正在读取本机衣橱…';
    search.disabled=group.disabled=back.disabled=next.disabled=true;
    if(!directory.open)directory.showModal();
    try{
      const data=await promptApi('directory',{kind});
      if(id!==revision||!directory.open)return;
      rows=data.items;
      const groups=[...new Set(rows.map(x=>x.group).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
      for(const name of groups)group.add(new Option(name,name));
      search.disabled=group.disabled=false;renderDirectory();search.focus();
    }catch(err){if(id===revision)count.textContent=err.message;}
  }
  directory.onclose=()=>{revision++;rows=[];list.replaceChildren();group.replaceChildren();search.value='';};
  for(const kind of Object.keys(labels)){
    $('#ward-'+kind).onclick=()=>loadDirectory(kind);
    if(kind!=='outfits')$('#clear-'+kind).onclick=()=>{delete selected[kind];selectionChanged();};
  }
  search.oninput=group.onchange=()=>{page=0;renderDirectory();};
  back.onclick=()=>{page--;renderDirectory();};
  next.onclick=()=>{page++;renderDirectory();};
  $('#wardRefresh').onclick=()=>loadDirectory(category);

  open.onclick=async()=>{
    if(sending){dialog.showModal();return;}
    const current=++session;
    delete selected.characters;delete selected.scenes;selectionChanged();dialog.showModal();loadBatches();
    wf.replaceChildren();style.replaceChildren();pool.replaceChildren();$('#mixPrompt').replaceChildren();
    for(const w of S.workflows)wf.add(new Option(w.name||w.id,w.id,false,w.id===S.wfId));
    loading=true;indexReady=false;busy(false);
    const [index,local]=await Promise.allSettled([request('mix/sources'),promptApi('sources',{})]);
    if(current!==session)return;
    defaultStyle.remove();
    if(index.status==='fulfilled'&&Array.isArray(index.value?.libraries)){
      indexReady=true;
      for(const [node,type] of [[$('#mixPrompt'),'prompt-json'],[style,'style-md']]){
        node.add(new Option('全部已入库资源',''));
        for(const lib of index.value.libraries.filter(x=>x.type===type&&x.enabled!==false))
          node.add(new Option(lib.name,lib.id));
      }
    }
    if(local.status==='fulfilled'&&Array.isArray(local.value?.pools))for(const item of local.value.pools)pool.add(new Option(item.label,item.id));
    loading=false;sync();
    if(!wf.value)msg.textContent='批量跑图需要工作流。本地池和衣橱可单独抽词。';
  };
  async function draw(onlyText){
    if(sending||drawing||loading)return;
    reset();const id=generation, current=session;
    const generated=provider.value!=='index', seed=$('#mixSeed').value.trim();
    if(generated&&seed&&(!/^\d{1,16}$/.test(seed)||!Number.isSafeInteger(Number(seed)))){
      msg.textContent='种子须为 0 到 9007199254740991 的整数，或留空。';return;
    }
    const source={source:provider.value};
    if(provider.value==='pool')source.pool=pool.value;
    if(provider.value==='wardrobe'){
      if(selected.characters)source.character=selected.characters.id;
      if(selected.scenes)source.scene=selected.scenes.id;
    }
    busy(true);msg.textContent='正在抽取，请稍候…';
    try{
      if(onlyText){
        if(seed)source.seed=Number(seed);
        const item=await promptApi('preview',source);
        if(id!==generation)return;
        msg.textContent=['抽词种子 '+item.seed,item.version&&('V'+item.version),item.summary].filter(Boolean).join(' · ');
        appendDraft(jobs,item.text);
      }else{
        const body={workflow:wf.value,count:Number($('#mixCount').value),seed,
          style_library:style.value,style_tag:$('#mixSt').value.trim(),unique:$('#mixUnique').checked,
          include_style_text:$('#mixText').checked};
        if(generated){
          Object.assign(body,source,{no_style:style.selectedIndex===0});
          if(body.no_style)body.style_tag='';
        }else Object.assign(body,{prompt_library:$('#mixPrompt').value,prompt_tag:$('#mixPt').value.trim()});
        const data=await request(generated?'mix/draw-preview':'mix/preview',{body});
        if(id!==generation)return;
        for(const [i,j] of data.jobs.entries())jobs.appendChild(details(j,(i+1)+'. '+labelFor(j),i===0));
        ticket={id:data.preview_id,generated};submit.disabled=false;
        msg.textContent=data.jobs.length+' 张 · 组合种子 '+data.seed+' · 未提交，预览 15 分钟有效';
      }
      if(window.innerWidth<=630)msg.scrollIntoView({block:'center'});
    }catch(e){if(id===generation){msg.className='mix-error';msg.textContent=e.message;}}
    finally{if(current===session)busy(false);}
  }
  single.onclick=()=>draw(true);
  form.onsubmit=e=>{e.preventDefault();if(!preview.disabled)return draw(false);};
  submit.onclick=async()=>{
    if(!ticket||sending)return;
    sending=true;sync();single.disabled=true;submit.disabled=true;preview.disabled=true;const ref=ticket;ticket=null;
    for(const field of form.querySelectorAll('input,select'))field.disabled=true;
    msg.textContent='正在预检和提交，请勿重复操作…';
    try{
      const data=await request(ref.generated?'mix/draw-submit':'mix/submit',{body:{preview_id:ref.id,confirm:true}});
      const failed=data.items.find(r=>r.status==='failed');
      msg.textContent=`已排队 ${data.queued}/${data.total} 张`+(failed?` · 第 ${failed.position} 项停止：${failed.message}`:'');
      if(failed)msg.className='mix-error';
      if(data.items.some(r=>r.history_error))msg.textContent+=' · 部分历史写入失败';
    }catch(e){
      msg.className='mix-error';msg.textContent=e.message;
    }finally{
      for(const field of form.querySelectorAll('input,select'))field.disabled=false;
      sending=false;sync();loadBatches();
    }
  };
}

function bind() {
  bindMix();
  if (bound) return;
  bound = true;
  var scanFilter = $('#scanFilter');
  if (scanFilter) scanFilter.addEventListener('input', renderScanFiles);

  document.addEventListener('click', function (ev) {
    if (ev.target instanceof Element && ev.target.classList.contains('modal')) {
      ev.target.hidden = true;
      syncScrollLock();
      return;
    }
    var target = ev.target instanceof Element ? ev.target.closest('[data-act]') : null;
    if (!target) {
      if (ev.target === $('#drawerMask')) closePreview();
      return;
    }
    var act = target.dataset.act;
    if (act === 'select-entry') {
      selectEntry(target.dataset.id);
    } else if (act === 'favorite-entry') {
      ev.stopPropagation();
      toggleFavorite(target.dataset.id);
    } else if (act === 'switch-lib') {
      switchLibrary(target.dataset.lib, ev.ctrlKey || ev.metaKey || ev.shiftKey);
    } else if (act === 'toggle-multi') {
      S.multi = !S.multi;
      if (S.multi) {
        if (!S.libIds.length && S.libId) S.libIds = [S.libId];
      } else {
        // 关掉多选必须收回成单库，否则列表/导出仍混着多个库，和按钮状态不一致
        var keep = S.libId || S.libIds[0] || '';
        S.libIds = keep ? [keep] : [];
        S.libId = keep;
        if (S.selected) closePreview();
        S.selected = null;
        S.selectedText = '';
        S.entries = [];
        S.nextCursor = null;
        S.cursorStack = [];
        loadEntries(true);
      }
      renderLibraries();
      savePrefs();
    } else if (act === 'select-all-libs') {
      S.multi = true;
      S.libIds = S.libraries.map(function (lib) { return String(lib.id); });
      S.libId = S.libIds[0] || '';
      S.multi = true;
      renderLibraries();
      savePrefs();
      loadEntries(true);
    } else if (act === 'toggle-compose') {
      var c = $('#composer');
      c.hidden = !c.hidden;
      if (!c.hidden) $('#composeText').focus();
    } else if (act === 'cancel-compose') {
      $('#composer').hidden = true;
    } else if (act === 'close-preview') {
      closePreview();
    } else if (act === 'studio') {
      if (!S.selectedText) return toast('请先选择条目');
      const ticket = parent.beginBridgeEdit?.(document);
      if (ticket) parent.postMessage({type:'bridge.edit', ticket, positive:S.selectedText}, location.origin);
    } else if (act === 'copy') {
      copySelected();
    } else if (act === 'favorite') {
      toggleFavorite();
    } else if (act === 'more') {
      if (S.mode === 'offline') return;
      loadEntries(false);
    } else if (act === 'reload') {
      location.reload();
    } else if (act === 'reload-entries') {
      loadEntries(true);
    } else if (act === 'open-settings') {
      renderSettings();
      openModal('#modalSettings');
    } else if (act === 'close-settings') {
      closeModal('#modalSettings');
    } else if (act === 'save-settings') {
      saveSettings();
    } else if (act === 'save-data-root') {
      saveDataRoot();
    } else if (act === 'open-history') {
      openModal('#modalHistory');
      loadHistory();
    } else if (act === 'close-history') {
      closeModal('#modalHistory');
    } else if (act === 'history-refresh') {
      loadHistory();
    } else if (act === 'history-open') {
      openHistoryEntry(target.dataset.id, target.dataset.lib);
    } else if (act === 'open-import') {
      openImport();
    } else if (act === 'close-import') {
      closeModal('#modalImport');
    } else if (act === 'scan-dirs') {
      scanDirs();
    } else if (act === 'import-submit') {
      submitImport();
    } else if (act === 'export') {
      exportLibrary();
    } else if (act === 'migrate') {
      migrate();
    } else if (act === 'open-tag-picker') {
      if (typeof openTagPicker === 'function') openTagPicker();
    } else if (act === 'close-tag-picker') {
      if (typeof closeTagPicker === 'function') closeTagPicker();
    }
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && closeTopLayer()) ev.preventDefault();
    var t = ev.target;
    if (t && t.classList && t.classList.contains('entry') && (ev.key === 'Enter' || ev.key === ' ')) {
      ev.preventDefault();
      selectEntry(t.dataset.id);
    }
  });

  var filter = $('#filter');
  var timer = null;
  filter.addEventListener('input', function () {
    clearTimeout(timer);
    timer = setTimeout(function () {
      S.query = filter.value.trim();
      if (S.mode === 'offline') renderEntries();
      else loadEntries(true, entriesQuery());
    }, 140);
  });

  $('#scope').addEventListener('change', function (ev) {
    S.scope = ev.target.value;
    if (S.mode === 'offline') renderEntries();
    else if (S.scope !== 'all' && S.scope !== 'favorites') renderEntries(); // 卷过滤只作用于已加载页
    else loadEntries(true, entriesQuery());
  });

  $('#composeText').addEventListener('input', function (ev) {
    setText($('#composeCount'), ev.target.value.length + ' 字');
  });

  $('#composer').addEventListener('submit', function (ev) {
    ev.preventDefault();
    saveEntry();
  });

  $('#sendForm').addEventListener('submit', function (ev) {
    ev.preventDefault();
    sendCurrent();
  });

  $('#demoToggle').addEventListener('change', function (ev) {
    S.demoEnabled = !!ev.target.checked;
    savePrefs();
    rebuildFreeEntries();
    renderEntries();
  });

  // 记住角色 / 种子 / 档案（只存本机偏好，不传服务端）
  document.addEventListener('change', function (ev) {
    var t = ev.target;
    if (!t || !t.dataset || !t.dataset.key) return;
    var k = t.dataset.key;
    if (k === '__character') storeSet('extractor.character', t.value);
    else if (k === '__slot_seed') storeSet('extractor.slot_seed', Number(t.value) || 0);
    else if (k === '__slot_profile') storeSet('extractor.slot_profile', t.value);
    else if (k === '__aspect') { S.aspectValue = t.value; savePrefs(); }
    else if (k === 'workflow') { S.wfId = t.value; savePrefs(); renderWorkflowSelect(); }
  });

  window.addEventListener('beforeunload', function () { clearTimeout(S.sendTimer); });
  window.addEventListener('resize', syncScrollLock);
}

async function switchLibrary(id, additive) {
  id = String(id || '');
  if (!id) return;
  var multi = S.multi || !!additive;
  if (multi) {
    S.multi = true;
    var index = S.libIds.indexOf(id);
    if (index >= 0) {
      if (S.libIds.length <= 1) return;  // 至少保留一个库
      S.libIds.splice(index, 1);
    } else {
      S.libIds.push(id);
    }
    S.libId = S.libIds[0] || '';
  } else {
    if (id === S.libId && S.libIds.length === 1) return;
    S.libIds = [id];
    S.libId = id;
  }
  if (S.selected) closePreview();
  S.selected = null;
  S.selectedText = '';
  S.entries = [];
  S.nextCursor = null;
  S.cursorStack = [];
  S.scope = 'all';
  S.query = '';
  $('#filter').value = '';
  renderLibraries();
  savePrefs();
  if (S.mode === 'offline') {
    rebuildFreeEntries();
    renderEntries();
  } else {
    await loadEntries(true);
  }
}

/* ---------------- 走起 ---------------- */

var jump=notes?.target();
async function jumpEntry([library,id]) {
  if (!S.libraries.some(l=>String(l.id)===library)) throw new Error('原提示词库不存在');
  const q=encodeURIComponent(library);
  const item=await request('entry?library='+q+'&id='+encodeURIComponent(id));
  if (item.id!==id || item.library_id!==library) throw new Error('来源条目不匹配');
  S.libIds=[library]; S.libId=library; S.scope='all'; S.query='';
  $('#filter').value=''; renderLibraries(); renderScopeOptions();
  await loadEntries(true);
  if (!S.entries.some(e=>e.id===id)) {
    // Detail does not carry favorite. Read the source's favorite pages rather than guessing.
    let cursor=0;
    do {
      const page=await request('entries?library='+q+'&limit=200&favorite=1&cursor='+cursor);
      item.favorite=page.items.some(e=>e.id===id);
      cursor=page.next_cursor;
    } while (!item.favorite && cursor);
    S.entries=C.upsertEntry(S.entries,item);
    syncFavorites([item]);
  }
  S.textCache[id]=item.text; await selectEntry(id);
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}
