(() => {
  const tab = $('#tab-gen'), chooser = $('#flowChooser'), toggle = $('#flowToggle');
  const menus = [$('#flowManage'), $('#flowInfo')];
  const close = () => { chooser.hidden = true; toggle.setAttribute('aria-expanded','false'); };
  function closeOutside(target){
    if (!chooser.hidden && !target.closest('.flow-select')) close();
    for (const menu of menus) if (menu.open && !menu.contains(target)) menu.open = false;
  }
  toggle.onclick = () => {
    if(!chooser.hidden) return close();
    closeOutside(toggle);
    chooser.hidden = false; toggle.setAttribute('aria-expanded','true');
    const search = $('#workflowSearch');
    const first = chooser.querySelector('.chip.active:not([hidden])') || chooser.querySelector('button');
    (search.hidden ? first : search)?.focus();
  };
  document.addEventListener('pointerdown', e=>closeOutside(e.target));
  document.addEventListener('focusin', e=>closeOutside(e.target));
  chooser.addEventListener('click',e=>{ if(e.target.closest('.chip')){
      close();toggle.focus();
      const search=$('#workflowSearch');
      search.value='';search.dispatchEvent(new Event('input'));
    } });
  document.addEventListener('keydown',e=>{
    if(e.key!=='Escape' || !tab.classList.contains('active')) return;
    const menu=menus.find(item=>item.open);
    if(menu) {menu.open=false;menu.querySelector('summary').focus();}
    else if(!chooser.hidden) {close();toggle.focus();}
    else if(!$('#modelBrowser').hidden) {$('#addModel').click();$('#addModel').focus();}
  });
  const overlay = $('#flowDrop'), picker = $('#flowOpenFile'), hint = $('#wfHint');
  let busy=false, depth=0;
  async function loadFile(file){
    if (!file || busy || state.sending) return;
    close();
    busy=true;
    $('#flowImport').disabled=true;
    hint.classList.remove('failed');
    try {
      if(!/\.json$/i.test(file.name)) throw Error('请选择 ComfyUI 工作流 JSON');
      if(file.size>20*1024*1024) throw Error('文件超过 20 MiB，请拆分工作流。');
      hint.textContent='加载中 · '+file.name;
      const text=await readWfFileText(file);
      const result=await api('/api/setup/import',{method:'POST',timeout:165000,body:JSON.stringify({filename:file.name,text,overwrite:false})});
      if(!result.id) throw Error('工作流登记失败');
      await loadWorkflows(result.id);
      if(state.wf!==result.id) throw Error('已导入，加载详情失败，请在工作流列表中重新选择');
      hint.textContent=(result.skipped?'已加载现有工作流':'已导入')+' · '+file.name+' · '+(result.nodes??'?')+' 个节点';
      if(result.notes?.length&&!result.skipped) hint.textContent+=' · '+result.notes.join(' · ').slice(0,350);
    } catch(error) {
      hint.classList.add('failed');hint.textContent=error.message || '加载失败';
    } finally {
      busy=false;$('#flowImport').disabled=false;$('#flowBar').scrollIntoView({block:'nearest'});
    }
  }
  window.importStudioWorkflow = file => {
    if (!window.agentBridgePanels.openTab('gen')) return toast('无法打开出图参数');
    return loadFile(file);
  };
  $('#flowImport').onclick=()=>picker.click();
  picker.onchange=()=>{if(picker.files.length)window.importStudioWorkflow(picker.files[0]);picker.value='';};
  const files=e=>e.dataTransfer?.types.includes('Files') && !window.StudioImageDrop?.hasImage(e.dataTransfer)
    && tab.classList.contains('active') && !document.querySelector('dialog[open]');
  const main=tab.closest('main');
  main.addEventListener('dragenter',e=>{if(files(e)){e.preventDefault();depth++;overlay.hidden=false;}});
  main.addEventListener('dragover',e=>{if(files(e)){e.preventDefault();e.dataTransfer.dropEffect='copy';}});
  main.addEventListener('dragleave',()=>{if(--depth<=0){depth=0;overlay.hidden=true;}});
  main.addEventListener('drop',e=>{
    overlay.hidden=true;depth=0;
    if(!files(e) || window.StudioImageDrop?.hasLoRA(e.dataTransfer)) return;
    e.preventDefault();
    if(e.dataTransfer.files.length!==1){hint.textContent='一次请选择一个工作流 JSON';return;}
    loadFile(e.dataTransfer.files[0]);
  });
  const modules = [
    {id:'promptBox', label:'提示词正文', x:0, w:4, medium:{x:0, w:6}},
    {id:'promptPresets', label:'提示词预设', x:0, w:4, medium:{x:0, w:6}},
    {id:'renderOptions', label:'生成参数', x:4, w:4, medium:{x:6, w:6}},
    {id:'loraCard', label:'LoRA', x:0, w:8, medium:{x:0, w:6}},
    {id:'resultCard', label:'预览', x:8, w:4, medium:{x:6, w:6}},
    {id:'monitorCard', label:'当前任务', x:0, w:12}
  ].map(item => ({...item, node:document.getElementById(item.id)}));
  let grid, workflow;
  function syncLayout(){
    if(grid && workflow===state.wf) return;
    grid=window.WorkbenchGrid.mount($('#composerGrid'), {
      key:'params/'+(state.wf || ''), toolbar:$('#composerTools'), items:modules
    });
    workflow=state.wf;
  }
  window.ComposerLayout={sync:syncLayout, reveal:id=>grid.reveal(id)};
  syncLayout();

  const jumps=[...document.querySelectorAll('#quickSections button')];
  function target(id){
    if(id!=='seed') return document.getElementById(id);
    const seed=activeSeedInputs().find(el=>el.closest('#params') && !el.closest('.inactiveSampler'));
    return seed?.closest('[data-fkey]');
  }
  for(const b of jumps) b.onclick=()=>{
    const dest=target(b.dataset.jump);
    if(dest && !dest.hidden){
      const details=dest.closest('details');
      if(details) details.open=true;
      grid.reveal(dest.closest('.card')?.id);
    }
    if(!dest || !dest.getClientRects().length){toast('当前工作流没有该参数');return;}
    jumps.forEach(x=>x.setAttribute('aria-current',String(b===x)));
    dest.scrollIntoView({block:'start',behavior:document.documentElement.dataset.motion==='on'?'smooth':'instant'});
    dest.classList.remove('composer-focus');
    requestAnimationFrame(()=>dest.classList.add('composer-focus'));
    dest.setAttribute('tabindex','-1');dest.focus({preventScroll:true});
  };
  const browser=$('#modelBrowser'), add=$('#addModel'), input=$('#loraAddSearch');
  let timer;
  add.onclick=()=>{
    browser.hidden=!browser.hidden;add.setAttribute('aria-expanded',String(!browser.hidden));
    if(!browser.hidden){input.focus();searchLoraToAdd();}
  };
  input.oninput=()=>{clearTimeout(timer);timer=setTimeout(searchLoraToAdd,250);};
  $('#loraFavOnly').onchange=searchLoraToAdd;
  $('#loraMini').addEventListener('click',e=>{if(e.target.closest('.empty-stack')){if(browser.hidden)add.click();else input.focus();}});
  $('#loraCard').addEventListener('error', e=>{
    if(e.target.matches('img.lm-cover')) e.target.replaceWith(document.createRange().createContextualFragment(loraCover()));
  }, true);
})();
