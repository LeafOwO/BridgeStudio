// 创作统计只在进入时装载。带 ?tab=activity 重开时，面板权限可能还未返回。
const syncStatsAccess = (() => {
  const tab = $('#tab-activity'), status = $('#activityStatus');
  let stats, stylesheet, statsModule, pending, waiting = false, retries = 0;
  const visible = () => tab.classList.contains('active') && !$('main').hidden;
  function styles() {
    return new Promise((resolve, reject) => {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = '/static/creation-stats.css';
      link.onload = resolve;
      link.onerror = () => {
        link.remove();
        stylesheet = null;
        reject(Error('统计样式加载失败'));
      };
      document.head.append(link);
    });
  }
  function script() {
    // 浏览器会缓存失败的模块 URL；只为失败后的重试更换地址。
    const suffix = retries ? '?retry=' + retries : '';
    return import('/static/creation-stats.js' + suffix).catch(error => {
      statsModule = null;
      retries++;
      throw error;
    });
  }
  async function start() {
    status.textContent = '正在加载创作统计…';
    try {
      stylesheet ??= styles();
      statsModule ??= script();
      const [, {mountStats}] = await Promise.all([stylesheet, statsModule]);
      if (!visible() || !window.agentBridgePanels.localAdmin()) return;
      stats = mountStats({api, el:id => document.getElementById(id), reload:load});
    } catch (error) {
      if (window.agentBridgePanels.localAdmin()) status.textContent = '创作统计加载失败，请点击刷新重试。' + error.message;
      return;
    } finally {
      pending = null;
    }
    return stats.load();
  }
  function deny() {
    stats?.stop();
    $('#activityData').hidden = true;
    $('#activityView').disabled = $('#shelfDateOpen').disabled = $('#shelfCalendarYear').disabled = true;
    status.textContent = '请使用本机管理员面板查看创作统计。';
  }
  async function load() {
    const panels = window.agentBridgePanels;
    waiting = !panels?.ready();
    if (waiting) {
      status.textContent = '正在确认工作台权限…';
      return;
    }
    if (!panels.localAdmin()) {
      waiting = true;
      return deny();
    }
    if (stats) return stats.load();
    pending ??= start();
    return pending;
  }
  $('#activityRefresh').onclick = load;
  window.CreationStats = {load};
  return panels => {
    if (!panels.localAdmin()) {
      waiting = visible();
      if (stats || visible()) deny();
    } else if (waiting && visible()) load();
  };
})();

// ---------- 导航 ----------
function activateStudioTab(tab) {
  $('main').scrollTop = 0;
  watchQueue(tab === 'queue' || !$('#taskDrawer').hidden);
  if (tab === 'lora' && state.defaultLoraWorkflows && !state.loraWf) openDefaultLora();
  if (tab === 'gal') loadGallery(true);
  if (tab === 'stat') loadExtras();
  if (tab === 'activity') window.CreationStats.load();
  if (tab === 'set') { loadConfig(); loadDev(); feLoadWfList(); loadUpdate(); window.agentBridgePluginManage?.load(); window.GalleryShortcuts?.renderSettings?.(); }
}

$('#copies').before(window.BridgeHelp.button('本机管理员可将 1 到 20 个独立任务交给后台。从其他设备登录的管理员可由本页逐项提交 1 到 16 个任务，请保持页面打开。点底栏「任务」查看进度或停止后续提交。每个任务按工作流的「每批张数」出图。','生成次数'));
$('#seedPlan').after(window.BridgeHelp.button('固定会复用种子，随机会为每次任务换种子，逐张递增会从当前种子开始每次加一。标为「已固定」的节点沿用原值。','种子策略'));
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
$('#galRefresh').onclick = ()=>loadGallery(true, {rescan:true});
document.addEventListener('keydown',e=>{
  if(e.key==='Enter' && (e.ctrlKey||e.metaKey) && !e.isComposing && !e.repeat &&
     $('#tab-gen').classList.contains('active') && !e.defaultPrevented && !e.target.closest('nav,#taskDrawer') &&
     !document.querySelector('.setup-mask.on,.share-mask.on,body.panel-open,dialog[open]')){
    e.preventDefault(); $('#go').click();
  }
});
refreshStatus();
loadPresets('prompt',null);
// 空安装可以直接管理资源；配置工作流时再打开目录选择器。
const initialWorkflows = loadWorkflows().catch(e=>toast(e.message)).finally(() => {
  checkSetup();
});

// panel.js publishes each accepted plugin snapshot and also calls us on every route change.
const syncWorkspaceStartup = (() => {
  const notice = $('#workspaceNotice'), retry = $('#workspaceRetry');
  let session;
  function report(message, action) {
    notice.textContent = message;
    retry.hidden = !action;
    retry.onclick = action || null;
  }
  async function refreshIdentity() {
    report('正在读取插件列表…');
    const ok = await window.agentBridgePanels.refresh();
    if (!ok && !window.agentBridgePanels.ready()) report('未能读取插件列表，无法确认工作台权限。', refreshIdentity);
  }
  const pending = setTimeout(() => {
    if (!window.agentBridgePanels?.ready()) report('插件列表尚未就绪，等待确认工作台权限。', refreshIdentity);
  }, 8000);

  async function restore(current) {
    if (session !== current || current.busy) return;
    current.busy = true;
    report('');
    let step = '加载工作流';
    try {
      await initialWorkflows;
      if (session !== current) return;
      if (!current.draftReady) {
        if (current.reloadWorkflows && !state.loading) await loadWorkflows(null, true);
        if (session !== current) return;
        // An empty installation is ready too. selectWf reports detail failures via toast.
        current.reloadWorkflows = !state.defaultLoraWorkflows || (!state.detail && !!$('#wfChips .chip'));
        if (current.reloadWorkflows || state.loading) {
          throw Error('请先完成工作流加载');
        }
        if (!window.MimiDraft && !window.MimiJobs) return;
        step = '恢复草稿';
        if (!window.MimiDraft?.ready) throw Error('草稿服务尚未就绪');
        await window.MimiDraft.ready();
        if (session !== current) return;
        current.draftReady = true;
      }
      step = '恢复任务';
      if (!window.MimiJobs?.restore) throw Error('任务服务尚未就绪');
      await window.MimiJobs.restore();
    } catch (error) {
      if (session === current) report(step + '失败：' + error.message, () => restore(current));
    } finally {
      current.busy = false;
    }
  }
  return () => {
    const panels = window.agentBridgePanels;
    if (!panels?.ready()) return;
    syncStatsAccess(panels);
    clearTimeout(pending);
    window.MimiJobs?.syncPanel?.();
    if (panels.localAdmin() !== true) {
      session = null;
      report('');
      return;
    }
    if (session) return;
    report('');
    session = {busy:false, draftReady:false};
    return restore(session);
  };
})();

// 来源受当前素材面板及其代际约束。草稿票据留在宿主，确认时只交回原对象。
window.beginRecipeDraft = doc => {
  const panels = window.agentBridgePanels, draft = window.MimiDraft;
  const panel = activeEditPanel(doc), detail = state.detail, workflow = state.wf;
  if (panel?.id !== 'intake' || !panels.localAdmin()) throw Error('请从本机管理员工作台打开画风库');
  if (!draft?.snapshot || !draft.apply) throw Error('创作草稿服务尚未就绪');
  if (!workflow || detail?.id !== workflow || state.loading) throw Error('请先在创作台选择工作流');
  const preview = draft.snapshot(), content = preview.content;
  if (content.workflow !== workflow) throw Error('创作草稿与当前工作流不匹配');
  const variant = currentVariant(detail), turn = selection;
  const fields = detail.fields.filter(f => !f.hidden && fieldVisibleInVariant(f, variant));
  const groups = visibleLoraFields(detail).filter(f => !f.hidden && !f.lora_model_only);
  const instance = $('#instanceSel')?.value;
  let used = false;
  function current() {
    const live = activeEditPanel(doc);
    return !used && live?.id === 'intake' && live.generation === panel.generation && panels.localAdmin() &&
      !state.loading && !state.sending && state.detail === detail && turn === selection &&
      instance === $('#instanceSel')?.value && currentVariant(detail) === variant && draft === window.MimiDraft;
  }
  function check() {
    if (!current()) throw Error('面板、工作流或实例已变化，请重新预览');
    used = true;
  }
  function apply(patch, recipe, image) {
    check();
    if (recipe) {
      const {scope, recipe_id, version} = recipe;
      const selected = content.selected;
      // 作品索引从 selected 读配方版本，原先选中的资源引用随素材一起保留。
      patch.selected = {scope, recipe_id, version};
      const materials = [...(content.materials || [])];
      for (const item of [selected, image]) {
        if (!item?.resource_id || !item.scope || !item.version) continue;
        const {scope, resource_id, version, last_status} = item;
        const ref = {scope, resource_id, version};
        if (last_status) ref.last_status = last_status;
        const index = materials.findIndex(r => r.scope === scope && r.resource_id === resource_id && r.version === version);
        if (index < 0) materials.push(ref);
        else if (last_status) materials[index] = ref;
      }
      if (materials.length) patch.materials = materials;
      if (selected && typeof selected === 'object' && !selected.resource_id) {
        patch.selected = {...selected, ...patch.selected};
      }
    }
    draft.apply(patch, preview);
    panels.openTab('gen');
    toast('已填入创作草稿 · 可撤回');
  }
  function applyArchive(patch, firstGroup, recipe, image) {
    apply(patch, recipe, image);
    if (firstGroup) activateLoraField(firstGroup, detail);
    const target = firstGroup ? 'loraCard' : 'promptBox';
    $('#quickSections [data-jump="' + target + '"]')?.click();
  }
  function compare({params, loraDrafts}, axis) {
    check();
    if (!window.LoRASweep?.open || $('#sweepDialog').open) throw Error('请先确认测试中心对照实验可用');
    if (JSON.stringify(draft.snapshot()) !== JSON.stringify(preview)) throw Error('创作草稿有变化，请重新预览');
    // 用实际提交参数保证角色、种子和未改动的分组一致。替换组不沿用上一组的触发词。
    const base = {...collectParams(true), ...params};
    if (loraDrafts) {
      for (const [key, group] of Object.entries(loraDrafts)) {
        base[key] = draft.loraGroups === 1 ? draft.loraParams(group) : checkedLoraStack(group.stack);
      }
      if (base.__studio_words) {
        const kept = visibleLoraFields(detail).flatMap(f => {
          const group = content.loraDrafts[f.key];
          return loraDrafts[f.key] || group.active === false ? [] : group.stack;
        });
        const words = window.StudioEdits.activeWords(kept);
        if (words.length) base.__studio_words = words;
        else delete base.__studio_words;
      }
    }
    return window.LoRASweep.open({...axis, workflow, params:base});
  }
  return {workflow, revision:preview.revision, prompt:detail.prompt_slot, negative:detail.negative_slot || 'negative',
    model:detail.model_slot, variantField:detail.variant_field, params:structuredClone(content.params),
    fixed:content.fixed || [], seedPlan:content.seedPlan, loraGroups:draft.loraGroups,
    fields:fields.map(({key,label,type,input}) => ({key,label,type,input})),
    groups:groups.map(({key,label}) => ({key,label})), current, applyArchive, apply, compare};
};
