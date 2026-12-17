// ---------- 导航 ----------
function activateStudioTab(tab) {
  $('main').scrollTop = 0;
  watchQueue(tab === 'queue');
  if (tab === 'lora' && state.wf && !state.loraWf) loadStack(state.wf);
  if (tab === 'gal') loadGallery(true);
  if (tab === 'stat') loadExtras();
  if (tab === 'set') { loadConfig(); loadDev(); loadLm(); feLoadWfList(); loadUpdate(); window.agentBridgePluginManage?.load(); window.GalleryShortcuts?.renderSettings?.(); }
}

$('#go').onclick=generate;
$('#stop').onclick=()=>globalAction('interrupt','中断 ComfyUI 正在执行的任务？这可能包括其他客户端提交的任务。');
$('#more').onclick=()=>loadGallery(false);
$('#loraFind').onclick=searchLora;
$('#loraAddBtn').onclick=searchLoraToAdd;
$('#loraAddSearch').onkeydown=e=>{ if(e.key==='Enter') searchLoraToAdd(); };
$('#loraPresetApply').onclick=()=>applyPreset('lora');
$('#loraPresetSave').onclick=()=>savePreset('lora');
$('#loraPresetDel').onclick=()=>deletePreset('lora');
$('#loraPresetExport').onclick=()=>exportPreset('lora');
$('#loraPresetImport').onclick=()=>$('#loraPresetFile').click();
$('#loraPresetFile').onchange=()=>importPreset('lora');
$('#promptPresetApply').onclick=()=>applyPreset('prompt');
$('#promptPresetSave').onclick=()=>savePreset('prompt');
$('#promptPresetDel').onclick=()=>deletePreset('prompt');
$('#promptPresetExport').onclick=()=>exportPreset('prompt');
$('#promptPresetImport').onclick=()=>$('#promptPresetFile').click();
$('#promptPresetFile').onchange=()=>importPreset('prompt');
$('#loraSearch').addEventListener('keydown',e=>{ if(e.key==='Enter') searchLora(); });



$('#chooseSetup').onclick = openSetup;
$('#galRefresh').onclick = ()=>loadGallery(true);
$('#workflowSearch').oninput = e=>{
  const term=e.target.value.trim().toLowerCase();
  const chips=[...document.querySelectorAll('#wfChips .chip')];
  for(const chip of chips) chip.hidden=!(chip.dataset.id+' '+chip.textContent).toLowerCase().includes(term);
  $('#wfHint').textContent = chips.every(c=>c.hidden) ? '没有匹配项，试试其他名称。' : '';
};
document.addEventListener('keydown',e=>{
  if(e.key==='Escape' && $('#viewer').classList.contains('on')) $('#vclose').click();
  if(e.key==='Enter' && (e.ctrlKey||e.metaKey) && !e.isComposing && !e.repeat &&
     $('#tab-gen').classList.contains('active') && !document.querySelector('.setup-mask.on,.share-mask.on,#viewer.on,body.panel-open,dialog[open]')){
    e.preventDefault(); $('#go').click();
  }
});
refreshStatus();
loadPresets('prompt',null);
// 空安装可以直接管理资源；配置工作流时再打开目录选择器。
loadWorkflows().catch(e=>toast(e.message)).finally(() => {
  checkSetup();
});
