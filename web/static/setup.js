// ---------- 首次设置 ----------
const setupState = {dirs:[], loras:null, wfs:[], loaders:[], picked:null, selected:new Set(),
                    defaultPath:'', defaultId:''};

async function checkSetup(){
  try{
    const s = await api('/api/setup/status');
    if(s.needs_setup || new URLSearchParams(location.search).get('setup') === '1') await openSetup();
  }catch(e){}
}

async function openSetup(){
  $('#setup').classList.add('on');
  await scanSetup('');
}

let setupScanSeq = 0;
async function scanSetup(comfy){
  const seq = ++setupScanSeq;
  $('#setupMsg').textContent = '扫描中…';
  $('#comfyList').innerHTML = '';
  $('#wfList').innerHTML = '';
  try{
    const d = await api('/api/setup/scan' + (comfy ? '?comfy_dir=' + encodeURIComponent(comfy) : ''));
    if(seq !== setupScanSeq) return;
    setupState.dirs = d.comfy_dirs || [];
    setupState.loras = d.loras || {};
    setupState.wfs = d.workflows || [];
    setupState.loaders = d.lora_loaders || [];
    setupState.selected = new Set(setupState.wfs.filter(w => w.registered).map(w => w.path));
    if(!setupState.picked && setupState.dirs.length) setupState.picked = setupState.dirs[0].path;

    $('#comfyList').innerHTML = setupState.dirs.map(dd =>
      `<div class="pick ${dd.path===setupState.picked?'on':''}" data-path="${esc(dd.path)}">
         <span class="nm">${esc(dd.path)}</span><span class="tag">${esc(dd.source)}</span></div>`).join('')
      || '<div class="hint">没找到 ComfyUI，手动输入下面的路径</div>';
    $('#comfyList').querySelectorAll('.pick').forEach(el => {
      el.onclick = async () => {
        setupState.picked = el.dataset.path;
        await scanSetup(el.dataset.path);
      };
    });

    renderWfList();
    renderLoraInfo();
    renderLoaders();
    // 文件夹筛选：保留用户已选值
    const fsel = $('#wfFolder');
    const curFolder = fsel.value;
    const folders = [...new Set(setupState.wfs.map(w => w.folder || ''))].filter(Boolean)
      .sort((a,b) => a.localeCompare(b, 'zh-CN'));
    fsel.innerHTML = '<option value="">全部文件夹</option>' +
      folders.map(f => `<option value="${esc(f)}">${esc(f)}</option>`).join('');
    if(folders.includes(curFolder)) fsel.value = curFolder;
    if(!setupState.defaultPath && setupState.defaultId){
      const hit = setupState.wfs.find(w => w.name === setupState.defaultId);
      if(hit) setupState.defaultPath = hit.path;
    }
    await renderDefaultWf();
    $('#setupMsg').textContent = `找到 ${setupState.dirs.length} 个 ComfyUI、${setupState.wfs.length} 个工作流、${setupState.loras.count || 0} 个 LoRA`;
  }catch(e){
    if(seq === setupScanSeq) $('#setupMsg').textContent = '扫描失败：' + e.message;
  }
}

function visibleWfs(){
  const q = ($('#wfSearch').value || '').trim().toLowerCase();
  const folder = $('#wfFolder').value || '';
  const onlyNew = $('#wfOnlyNew').checked;
  return (setupState.wfs || []).filter(w => {
    if(folder && (w.folder || '') !== folder) return false;
    if(onlyNew && w.registered) return false;
    if(q){
      const hay = [w.name, w.folder, w.path].join(' ').toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderWfList(){
  const host = $('#wfList');
  if(!setupState.wfs.length){ host.innerHTML = '<div class="hint">没扫到工作流（先选 ComfyUI 目录）</div>'; $('#wfCount').textContent='0'; $('#wfMeta').textContent=''; return; }
  const list = visibleWfs();
  if(!list.length){
    host.innerHTML = '<div class="hint">没有匹配的工作流；清空搜索或切回“全部文件夹”。</div>';
  }else{
    host.innerHTML = list.map(w => {
      const isDefault = setupState.defaultPath === w.path;
      return `<div class="pick ${setupState.selected.has(w.path)?'on':''}" data-path="${esc(w.path)}">
        <span class="nm">${esc(w.name)}</span>
        <span class="tag">${esc(w.folder||'根目录')} · ${w.nodes} 节点${w.registered?' · 已注册':''}</span>
        <button class="star ${isDefault?'on':''}" data-def="${esc(w.path)}">${isDefault?'默认':'设为默认'}</button>
      </div>`;
    }).join('');
  }
  host.querySelectorAll('.pick').forEach(el => {
    const star = el.querySelector('.star');
    if(star) star.onclick = (e) => {
      e.preventDefault(); e.stopPropagation();
      setupState.defaultPath = el.dataset.path;
      setupState.defaultId = '';
      setupState.selected.add(el.dataset.path);
      renderWfList();
      renderDefaultWf();
    };
    el.onclick = () => {
      const pth = el.dataset.path;
      if(setupState.selected.has(pth)) setupState.selected.delete(pth);
      else setupState.selected.add(pth);
      el.classList.toggle('on');
      if(!setupState.selected.size){ setupState.defaultPath=''; setupState.defaultId=''; renderDefaultWf(); }
      $('#wfCount').textContent = setupState.selected.size;
      $('#wfMeta').textContent = `显示 ${list.length} / ${setupState.wfs.length} · 已选 ${setupState.selected.size}`;
    };
  });
  $('#wfCount').textContent = setupState.selected.size;
  $('#wfMeta').textContent = `显示 ${list.length} / ${setupState.wfs.length} · 已选 ${setupState.selected.size}` +
    (setupState.defaultPath ? ' · 默认已标记' : '');
}

async function importWfPath(){
  const p = ($('#wfPath').value || '').trim();
  if(!p){ $('#setupMsg').textContent = '先填工作流 .json 的完整路径'; return; }
  const btn = $('#wfImport');
  btn.disabled = true;
  $('#setupMsg').textContent = '导入中（要转换工作流，可能十几秒）…';
  try{
    const r = await api('/api/setup/import', {method:'POST', timeout:130000, body: JSON.stringify({
      path: p, overwrite: $('#wfOverwrite').checked, lora_loader: $('#loraLoader').value || undefined
    })});
    setupState.defaultId = r.id || '';
    setupState.defaultPath = '';
    setupState.selected.add(p);
    $('#setupMsg').textContent = `已导入 ${r.name || r.id}（${r.nodes || '?'} 节点）`;
    await scanSetup(setupState.picked || '');
    await renderDefaultWf();
  }catch(e){
    $('#setupMsg').textContent = '导入失败：' + e.message;
  }finally{
    btn.disabled = false;
  }
}

function renderLoraInfo(){
  const l = setupState.loras || {};
  $('#loraInfo').textContent = l.exists
    ? `${l.path}（${l.count} 个${l.dirs && l.dirs.length ? '，' + l.dirs.length + ' 个子目录' : ''}）`
    : '没找到 models/loras 目录';
}

function renderLoaders(){
  const sel = $('#loraLoader');
  const list = setupState.loaders || [];
  sel.innerHTML = list.length
    ? list.map(x => `<option>${esc(x.class_type)}</option>`).join('')
    : '<option>Lora Loader (LoraManager)</option>';
}

async function renderDefaultWf(){
  const sel = $('#defaultWf');
  try{
    const r = await api('/api/workflows');
    const list = (r.workflows || []);
    const missingSlot = list.filter(w => !w.prompt_slot).length;
    $('#defaultWfWarn').textContent = missingSlot
      ? `有 ${missingSlot} 个已注册工作流未识别到提示词槽位（已列出）；选它作默认前请先确认 fields/prompt_slot。`
      : '';
    setupState.defaultId = setupState.defaultId || r.default || '';
    const regNames = new Set(list.map(w => w.name || w.id));
    const pending = (setupState.wfs || []).filter(w =>
      setupState.selected.has(w.path) && !w.registered && !regNames.has(w.name));
    const label = w => {
      const n = w.name || w.id;
      // 名字里已经写了「非加速」就不再追加，避免出现「非加速（非加速）」
      const kind = /非加速/.test(n) ? '' : (/双采样|原版全节点/.test(n) ? '（加速）' : '');
      return esc(n) + kind + (w.source === 'builtin' ? ' · 内置' : '') +
        (w.prompt_slot ? '' : ' · 无提示词槽位');
    };
    let opts = '<option value="">稍后再说（不设默认）</option>';
    pending.forEach(w => {
      opts += `<option value="path:${esc(w.path)}">${esc(w.name)}（待导入）</option>`;
    });
    opts += list.map(w => `<option value="${esc(w.id)}">${label(w)}</option>`).join('');
    sel.innerHTML = opts;

    let cur = '';
    if(setupState.defaultPath){
      const w = (setupState.wfs || []).find(x => x.path === setupState.defaultPath);
      if(w && w.registered){
        const hit = list.find(rw => rw.id === w.name || rw.name === w.name);
        cur = hit ? hit.id : (w.id || w.name);
      }
      if(!cur) cur = 'path:' + setupState.defaultPath;
    }else if(setupState.defaultId){
      cur = setupState.defaultId;
    }
    if(cur && Array.prototype.some.call(sel.options, o => o.value === cur)) sel.value = cur;
  }catch(e){
    sel.innerHTML = '<option value="">读取失败</option>';
  }
}

async function saveSetup(){
  const comfy = ($('#comfyManual').value.trim() || setupState.picked || '').trim();
  if(!comfy){ $('#setupMsg').textContent = '请先选或填 ComfyUI 目录'; return; }
  $('#setupMsg').textContent = '保存中（要逐个转换工作流，可能几十秒）…';
  $('#saveSetup').disabled = true;
  try{
    const choice = $('#defaultWf').value || '';
    const overwrite = $('#wfOverwrite').checked;
    const rows = [...setupState.selected].map(path => {
      const w = (setupState.wfs || []).find(x => x.path === path) || {};
      return {
        path,
        id: w.id || w.name || undefined,
        // 已注册的默认不重复导入，否则会“已存在”失败；勾了覆盖才重导
        skip: !!w.registered && !overwrite,
        overwrite: !!w.registered && overwrite
      };
    }).filter(x => !x.skip);
    // default_workflow 先留空：导入成功后再用 /api/config 设置，
    // 这样旧版后端（先校验后导入）也能一次完成。
    const payload = {
      comfy_dir: comfy,
      lora_dir: $('#loraManual').value.trim() || undefined,
      lora_loader: $('#loraLoader').value || undefined,
      default_workflow: '',
      workflows: rows.map(({skip, ...rest}) => rest)
    };
    const r = await api('/api/setup/save', {method:'POST', body: JSON.stringify(payload)});
    const imported = r.imported || [];
    const failed = imported.filter(x => x.error);
    let defaultError = '';
    let wantId = '';
    if(choice.startsWith('path:')){
      const target = choice.slice(5);
      const same = a => String(a || '').replace(/\\/g, '/').toLowerCase() ===
                        String(target || '').replace(/\\/g, '/').toLowerCase();
      const idx = rows.findIndex(x => same(x.path));
      const hit = (idx >= 0 ? imported[idx] : null) ||
                  imported.find(x => !x.error && same(x.path));
      if(hit && !hit.error && hit.id) wantId = hit.id;
      else defaultError = '默认工作流导入失败，未设置；请修好该工作流后在设置页重选';
    }else if(choice){
      wantId = choice;
    }
    if(wantId){
      try{
        await api('/api/config', {method:'POST', body: JSON.stringify({default_workflow: wantId})});
        setupState.defaultId = wantId;
      }catch(e){
        defaultError = '设置默认工作流失败：' + e.message;
      }
    }else if(!choice){
      setupState.defaultId = '';
    }
    $('#setupMsg').textContent = `已保存。成功导入 ${imported.length - failed.length} 个` +
      (failed.length ? `，${failed.length} 个失败：${failed.map(f=>f.error).join('；').slice(0,200)}` : '') +
      (defaultError ? `；${defaultError}` : '');
    if(!failed.length && !defaultError){
      setTimeout(() => { $('#setup').classList.remove('on'); loadWorkflows(); refreshStatus(); }, 900);
    }
  }catch(e){
    $('#setupMsg').textContent = '保存失败：' + e.message;
  }finally{
    $('#saveSetup').disabled = false;
  }
}

