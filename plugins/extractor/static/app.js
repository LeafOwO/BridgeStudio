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
    if (job.sources) {
      for (const [role,label] of [['prompt','提示词'],['style','画风']]) {
        const source=job.sources[role];
        if (!source) continue;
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
    } else if (notes && job.batch) {
      box.appendChild(el('div',{class:'hint',text:'旧批次没有索引标识，未关联当前库。'}));
    }
    if (job.workflow_models && job.workflow_models.length) {
      box.appendChild(el('div',{class:'hint',text:'工作流模型：'+job.workflow_models.join(' / ')}));
    }
    box.appendChild(el('pre',{text:job.params ? JSON.stringify(job.params,null,2) : '旧记录未保存参数'}));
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
        const title=`${state} · 第 ${position} 项 · 提示词 #${row.prompt_asset} × 画风 #${row.style_asset}`;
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
  function reset(){generation++;ticket=null;submit.disabled=true;jobs.replaceChildren();msg.textContent='';msg.className='';}
  form.oninput=reset;
  open.onclick=async()=>{
    if(sending){dialog.showModal();return;}
    reset();dialog.showModal();loadBatches();
    const wf=$('#mixWf');wf.replaceChildren();
    for(const w of S.workflows) wf.add(new Option(w.name||w.id,w.id,false,w.id===S.wfId));
    preview.disabled=true;
    try {
      const sources=await request('mix/sources');
      for (const [sel,type] of [['#mixPrompt','prompt-json'],['#mixStyle','style-md']]) {
        const node=$(sel);node.replaceChildren(new Option('全部已入库资源',''));
        for(const lib of sources.libraries.filter(x=>x.type===type && x.enabled!==false)) node.add(new Option(lib.name,lib.id));
      }
      preview.disabled=!wf.value;
      if(!wf.value) msg.textContent='请先在主面板导入并配置工作流。';
    }catch(e){msg.textContent=e.message;}
  };
  form.onsubmit=async e=>{
    e.preventDefault();if(sending)return; reset();const id=generation;
    preview.disabled=true;msg.textContent='正在生成预览，不会提交到队列…';
    try {
      const body={workflow:$('#mixWf').value,count:Number($('#mixCount').value),seed:$('#mixSeed').value.trim(),
        prompt_library:$('#mixPrompt').value,style_library:$('#mixStyle').value,prompt_tag:$('#mixPt').value.trim(),
        style_tag:$('#mixSt').value.trim(),unique:$('#mixUnique').checked,include_style_text:$('#mixText').checked};
      const data=await request('mix/preview',{body}); if(id!==generation)return;
      for(const [i,j] of data.jobs.entries()){
        jobs.appendChild(details(j,`${i+1}. 提示词 #${j.prompt_asset} × 画风 #${j.style_asset}`,i===0));
      }
      ticket=data.preview_id;submit.disabled=false;msg.textContent=`${data.jobs.length} 张 · 组合种子 ${data.seed} · 尚未提交，预览 15 分钟有效`;
    }catch(e){if(id===generation)msg.textContent=e.message;}finally{preview.disabled=false;}
  };
  submit.onclick=async()=>{
    if(!ticket||sending)return;
    sending=true;submit.disabled=true;preview.disabled=true;const ref=ticket;ticket=null;
    for(const field of form.querySelectorAll('input,select'))field.disabled=true;
    msg.textContent='正在预检和提交，请勿重复操作…';
    try{
      const data=await request('mix/submit',{body:{preview_id:ref,confirm:true}});
      const failed=data.items.find(r=>r.status==='failed');
      msg.textContent=`已排队 ${data.queued}/${data.total} 张`+(failed?` · 第 ${failed.position} 项停止：${failed.message}`:'');
      if(failed)msg.className='mix-error';
      if(data.items.some(r=>r.history_error))msg.textContent+=' · 部分历史写入失败';
    }catch(e){
      msg.className='mix-error';msg.textContent=e.message;
    }finally{
      for(const field of form.querySelectorAll('input,select'))field.disabled=false;
      sending=false;preview.disabled=false;loadBatches();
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
