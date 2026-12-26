(() => {
  const tab = $('#tab-gen'), chooser = $('#flowChooser'), toggle = $('#flowToggle');
  const close = () => { chooser.hidden = true; toggle.setAttribute('aria-expanded','false'); };
  toggle.onclick = () => {
    if(!chooser.hidden) return close();
    chooser.hidden = false; toggle.setAttribute('aria-expanded','true');
    const search = $('#workflowSearch');
    if(!search.hidden) search.focus(); else chooser.querySelector('.chip.active')?.focus();
  };
  document.addEventListener('pointerdown',e=>{if(!e.target.closest('.flow-select')) close();});
  chooser.addEventListener('click',e=>{ if(e.target.closest('.chip')){
      close();
      const search=$('#workflowSearch');
      search.value='';search.dispatchEvent(new Event('input'));
    } });
  document.addEventListener('keydown',e=>{
    if(e.key!=='Escape' || !tab.classList.contains('active')) return;
    if(!chooser.hidden) {close();toggle.focus();}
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
  $('#flowImport').onclick=()=>picker.click();
  picker.onchange=()=>{loadFile(picker.files[0]);picker.value='';};
  const files=e=>e.dataTransfer?.types.includes('Files') && tab.classList.contains('active') && !document.querySelector('dialog[open]');
  const main=tab.closest('main');
  main.addEventListener('dragenter',e=>{if(files(e)){e.preventDefault();depth++;overlay.hidden=false;}});
  main.addEventListener('dragover',e=>{if(files(e)){e.preventDefault();e.dataTransfer.dropEffect='copy';}});
  main.addEventListener('dragleave',()=>{if(--depth<=0){depth=0;overlay.hidden=true;}});
  main.addEventListener('drop',e=>{
    overlay.hidden=true;depth=0;
    if(!files(e)) return;
    e.preventDefault();
    if(e.dataTransfer.files.length!==1){hint.textContent='一次请选择一个工作流 JSON';return;}
    loadFile(e.dataTransfer.files[0]);
  });
  const jumps=[...document.querySelectorAll('#quickSections button')];
  const target=id=>id==='seed' ? document.querySelector('#params [data-seed]:not([hidden])')?.closest('[data-fkey]') : document.getElementById(id);
  for(const b of jumps) b.onclick=()=>{
    const dest=target(b.dataset.jump);
    if(!dest || !dest.getClientRects().length){toast('当前工作流没有该参数');return;}
    jumps.forEach(x=>x.setAttribute('aria-current',String(b===x)));
    dest.scrollIntoView({block:'start',behavior:document.documentElement.dataset.motion==='on'?'smooth':'instant'});
    dest.classList.remove('composer-focus');void dest.offsetWidth;dest.classList.add('composer-focus');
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
