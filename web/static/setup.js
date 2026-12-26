// ---------- 首次设置 ----------
const setupState = {dirs:[], loras:null, wfs:[], loaders:[], picked:null, selected:new Set(),
                    defaultPath:'', defaultId:'', scanTruncated:false, scanScanned:null,
                    scanLimit:null, importingFiles:false, wfResults:[], pathImports:[]};

function setupScanNotice(){
  if(!setupState.scanTruncated) return '';
  const extra = [];
  if(setupState.scanScanned != null) extra.push(`已扫描 ${setupState.scanScanned} 个`);
  if(setupState.scanLimit != null) extra.push(`上限 ${setupState.scanLimit} 个`);
  return '扫描已达上限，列表可能不完整' + (extra.length ? `（${extra.join('，')}）` : '');
}

function wfMetaText(listCount){
  const notice = setupScanNotice();
  return `显示 ${listCount} / ${setupState.wfs.length} · 已选 ${setupState.selected.size}` +
    (setupState.defaultPath ? ' · 默认已标记' : '') +
    (notice ? ' · ' + notice : '');
}

async function checkSetup(){
  try{
    const s = await api('/api/setup/status');
    if(s.needs_setup || new URLSearchParams(location.search).get('setup') === '1') await openSetup();
  }catch(e){}
}

async function openSetup(){
  try{
    if(typeof history !== 'undefined' && history && typeof history.replaceState === 'function' && typeof location !== 'undefined'){
      const url = new URL(location.href);
      if(url.searchParams.has('setup')){
        url.searchParams.delete('setup');
        history.replaceState(history.state || null, '', url.pathname + url.search + url.hash);
      }
    }
  }catch(e){ /* 地址栏清理失败不影响向导打开 */ }
  $('#setup').classList.add('on');
  await scanSetup('');
}

let setupScanSeq = 0;
async function scanSetup(comfy){
  const seq = ++setupScanSeq;
  $('#setupMsg').textContent = '扫描中…';
  $('#comfyList').innerHTML = '';
  $('#wfList').innerHTML = '';
  $('#wfMeta').textContent = '';
  setupState.scanTruncated = false;
  setupState.scanScanned = null;
  setupState.scanLimit = null;
  try{
    const d = await api('/api/setup/scan' + (comfy ? '?comfy_dir=' + encodeURIComponent(comfy) : ''));
    if(seq !== setupScanSeq) return;
    setupState.dirs = d.comfy_dirs || [];
    setupState.loras = d.loras || {};
    setupState.wfs = d.workflows || [];
    setupState.loaders = d.lora_loaders || [];
    setupState.scanTruncated = !!d.workflows_truncated;
    setupState.scanScanned = d.workflows_scanned != null ? d.workflows_scanned : null;
    setupState.scanLimit = d.workflows_limit != null ? d.workflows_limit : null;
    setupState.selected = new Set(setupState.wfs.filter(w => w.registered && w.source !== 'framework').map(w => w.path));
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
    await renderDefaultWf();
    if(!setupState.defaultPath && setupState.defaultId){
      const hit = setupState.wfs.find(w => w.id === setupState.defaultId || w.name === setupState.defaultId);
      if(hit){ setupState.defaultPath = hit.path; renderWfList(); }
    }
    const notice = setupScanNotice();
    $('#setupMsg').textContent = `找到 ${setupState.dirs.length} 个 ComfyUI、${setupState.wfs.length} 个工作流、${setupState.loras.count || 0} 个 LoRA` +
      (notice ? `；${notice}` : '');
  }catch(e){
    if(seq === setupScanSeq) $('#setupMsg').textContent = '扫描失败：' + e.message;
  }
}

async function scanSetupManual(){
  const input = $('#comfyManual');
  const p = input ? input.value.trim() : '';
  if(!p){
    $('#setupMsg').textContent = '先填 ComfyUI 目录，再扫描';
    if(input && input.focus) input.focus();
    return;
  }
  const btn = $('#comfyManualScan');
  if(btn && btn.disabled) return;
  if(btn) btn.disabled = true;
  try{
    await scanSetup(p);
  }finally{
    if(btn) btn.disabled = false;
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
  if(!setupState.wfs.length){ host.innerHTML = '<div class="hint">没扫到工作流（先选 ComfyUI 目录）</div>'; $('#wfCount').textContent='0'; $('#wfMeta').textContent=setupScanNotice(); return; }
  const list = visibleWfs();
  if(!list.length){
    host.innerHTML = '<div class="hint">没有匹配的工作流；清空搜索或切回“全部文件夹”。</div>';
  }else{
    host.innerHTML = list.map(w => {
      const isDefault = setupState.defaultPath === w.path;
      return `<div class="pick ${setupState.selected.has(w.path)?'on':''}" data-path="${esc(w.path)}">
        <span class="nm">${esc(w.name)}</span>
        <span class="tag">${esc(w.source === 'framework' ? (w.folder || '框架内置') : (w.folder || '根目录'))} · ${w.nodes} 节点${w.source === 'framework' ? ' · 框架内置' : ''}${w.registered?' · 已注册':''}</span>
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
      if(!setupState.selected.has(pth) && setupState.defaultPath === pth){
        setupState.defaultPath = ''; setupState.defaultId = '';
      }
      if(!setupState.selected.size){ setupState.defaultPath=''; setupState.defaultId=''; }
      $('#wfCount').textContent = setupState.selected.size;
      $('#wfMeta').textContent = wfMetaText(list.length);
      renderDefaultWf();
    };
  });
  $('#wfCount').textContent = setupState.selected.size;
  $('#wfMeta').textContent = wfMetaText(list.length);
}

const WF_FILE_LIMIT = 20 * 1024 * 1024;

function readWfFileText(file){
  if(file && typeof file.text === 'function') return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsText(file);
  });
}

function renderWfImportResults(){
  const host = $('#wfImportResults');
  if(!host) return;
  host.innerHTML = '';
  (setupState.wfResults || []).forEach(r => {
    const row = document.createElement('div');
    row.style.cssText = 'border:1px solid var(--line);border-radius:8px;padding:8px 10px;background:var(--panel2);font-size:13px;overflow-wrap:anywhere';
    const head = document.createElement('div');
    head.style.cssText = 'display:flex;gap:8px;align-items:baseline;flex-wrap:wrap';
    const name = document.createElement('strong');
    name.textContent = r.filename || '(未命名文件)';
    head.appendChild(name);
    const st = document.createElement('span');
    st.style.color = r.pending ? 'var(--dim)' : (r.ok ? 'var(--ok)' : 'var(--err)');
    st.textContent = r.pending ? '导入中…' : (r.ok ? '成功' : '失败');
    head.appendChild(st);
    row.appendChild(head);
    (r.lines || []).forEach(line => {
      const d = document.createElement('div');
      d.style.cssText = 'margin-top:3px;color:var(--dim)';
      d.textContent = line;
      row.appendChild(d);
    });
    host.appendChild(row);
  });
}

function setWfUploadBusy(busy){
  setupState.importingFiles = busy;
  ['wfFilePick', 'wfImport', 'wfFile', 'saveSetup'].forEach(id => {
    const el = $('#' + id);
    if(el) el.disabled = busy;
  });
}

async function importWfFiles(fileList){
  if(setupState.importingFiles) return;
  const pathBtn = $('#wfImport');
  const saveBtn = $('#saveSetup');
  if((pathBtn && pathBtn.disabled) || (saveBtn && saveBtn.disabled)) return; // 其他导入/保存进行中
  const files = Array.from(fileList || []);
  if(!files.length) return;
  setupState.wfResults = [];
  const results = setupState.wfResults;
  setWfUploadBusy(true);
  $('#setupMsg').textContent = '正在导入工作流文件（转换可能需要一些时间）…';
  let okCount = 0, failCount = 0, lastId = '';
  try{
    for(const file of files){
      const filename = (file && file.name) || '未命名文件';
      const entry = {filename, ok:false, pending:true, lines:[]};
      results.push(entry);
      renderWfImportResults();
      try{
        if(!/\.json$/i.test(filename)) throw new Error('只接受 .json 工作流文件');
        if(file.size > WF_FILE_LIMIT){
          throw new Error(`文件超过 20MB 限制（${Math.ceil(file.size / 1024 / 1024)}MB）`);
        }
        $('#setupMsg').textContent = `读取 ${results.length}/${files.length} · ${filename}`;
        const text = await readWfFileText(file);
        $('#setupMsg').textContent = `校验与转换 ${results.length}/${files.length} · ${filename}`;
        const body = {
          text,
          filename,
          overwrite: $('#wfOverwrite').checked,
        };
        const loader = ($('#loraLoader') && $('#loraLoader').value) || '';
        if(loader) body.lora_loader = loader;
        const r = await api('/api/setup/import', {method:'POST', timeout:165000, body: JSON.stringify(body)});
        if(!r || !r.id) throw new Error('导入响应缺少 id');
        entry.ok = true;
        entry.pending = false;
        const notes = Array.isArray(r.notes) ? r.notes.filter(Boolean) : (r.notes ? [String(r.notes)] : []);
        entry.lines = [
          `id：${r.id}`,
          `节点数：${r.nodes != null ? r.nodes : '?'}`,
          ...(notes.length ? ['注意：' + notes.join('；')] : []),
          ...(Array.isArray(r.fields) && r.fields.length ? ['字段：' + r.fields.join(', ')] : []),
          ...(r.prompt_slot ? [`提示词槽位：${r.prompt_slot}`] : []),
        ];
        lastId = r.id;
        okCount++;
      }catch(e){
        entry.pending = false;
        entry.ok = false;
        entry.lines = [];
        if(e && e.code) entry.lines.push(`错误码：${e.code}`);
        entry.lines.push(`原因：${(e && e.message) || String(e)}`);
        failCount++;
      }
      renderWfImportResults();
    }
    if(lastId){
      setupState.defaultId = lastId;
      setupState.defaultPath = '';
      await renderDefaultWf();
    }
    $('#setupMsg').textContent = `文件导入完成：成功 ${okCount} 个，失败 ${failCount} 个` +
      (lastId ? `；默认工作流已选 ${lastId}` : '') +
      (failCount ? '；失败原因见上方结果' : '');
  }finally{
    setWfUploadBusy(false);
  }
}

function bindSetupExtras(){
  const wfPick = $('#wfFilePick');
  const wfInput = $('#wfFile');
  if(wfPick && wfInput) wfPick.onclick = () => {
    if(!setupState.importingFiles) wfInput.click();
  };
  if(wfInput) wfInput.onchange = () => {
    const files = Array.from(wfInput.files || []);
    wfInput.value = '';
    if(files.length) importWfFiles(files);
  };
  const drop = $('#wfDrop');
  if(drop){
    const clearDrop = () => { drop.style.borderColor = 'var(--line)'; drop.style.background = ''; };
    const markDrop = () => {
      if(setupState.importingFiles) return;
      drop.style.borderColor = 'var(--accent)';
      drop.style.background = 'var(--accent-soft)';
    };
    drop.addEventListener('dragenter', e => {
      e.preventDefault(); e.stopPropagation(); markDrop();
    });
    drop.addEventListener('dragover', e => {
      e.preventDefault(); e.stopPropagation();
      if(e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
      markDrop();
    });
    drop.addEventListener('dragleave', e => {
      e.preventDefault(); e.stopPropagation(); clearDrop();
    });
    drop.addEventListener('drop', e => {
      e.preventDefault(); e.stopPropagation(); clearDrop();
      if(setupState.importingFiles){
        $('#setupMsg').textContent = '正在导入文件，请稍候…';
        return;
      }
      const all = e.dataTransfer && e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
      const jsonFiles = all.filter(f => /\.json$/i.test((f && f.name) || ''));
      if(!jsonFiles.length){
        $('#setupMsg').textContent = all.length ? '请拖入 .json 工作流文件' : '没有取到拖入的文件';
        return;
      }
      if(jsonFiles.length !== all.length){
        $('#setupMsg').textContent = `已忽略 ${all.length - jsonFiles.length} 个非 .json 文件`;
      }
      importWfFiles(jsonFiles);
    });
  }
  const manualInput = $('#comfyManual');
  const manualBtn = $('#comfyManualScan');
  if(manualInput && manualBtn){
    manualBtn.onclick = () => scanSetupManual();
    manualInput.addEventListener('keydown', e => {
      if(e.key === 'Enter'){ e.preventDefault(); scanSetupManual(); }
    });
  }
}

async function importWfPath(){
  if(setupState.importingFiles){ $('#setupMsg').textContent = '正在导入文件，请稍候…'; return; }
  const p = ($('#wfPath').value || '').trim();
  if(!p){ $('#setupMsg').textContent = '先填工作流 .json 的完整路径'; return; }
  const btn = $('#wfImport');
  btn.disabled = true;
  $('#setupMsg').textContent = '导入中（要转换工作流，可能十几秒）…';
  try{
    const r = await api('/api/setup/import', {method:'POST', timeout:165000, body: JSON.stringify({
      path: p, overwrite: $('#wfOverwrite').checked, lora_loader: $('#loraLoader').value || undefined
    })});
    const label = r.name || r.id || p;
    setupState.defaultId = r.id || '';
    setupState.defaultPath = '';
    if(r.id){
      setupState.pathImports = (setupState.pathImports || []).filter(x => x.id !== r.id);
      setupState.pathImports.push({id: r.id, name: label, path: p});
    }
    const notes = Array.isArray(r.notes) ? r.notes.filter(Boolean) : (r.notes ? [String(r.notes)] : []);
    setupState.wfResults = Array.isArray(setupState.wfResults) ? setupState.wfResults : [];
    setupState.wfResults.push({
      filename: label,
      ok: true,
      pending: false,
      lines: [
        `id：${r.id || '?'}`,
        `节点数：${r.nodes != null ? r.nodes : '?'}`,
        ...(r.prompt_slot ? [`提示词槽位：${r.prompt_slot}`] : ['无提示词槽位']),
        ...(notes.length ? ['注意：' + notes.join('；')] : []),
      ],
    });
    renderWfImportResults();
    await scanSetup(setupState.picked || '');
    await renderDefaultWf();
    // scanSetup 会重写 #setupMsg；导入结果需要保留在最终提示里。
    const scanMsg = ($('#setupMsg').textContent || '').trim();
    const importMsg = `已导入 ${label}（${r.nodes != null ? r.nodes : '?'} 节点${r.id ? `，id：${r.id}` : ''}）`;
    $('#setupMsg').textContent = scanMsg ? `${importMsg}；${scanMsg}` : importMsg;
  }catch(e){
    $('#setupMsg').textContent = '导入失败：' + e.message;
  }finally{
    btn.disabled = false;
  }
}

bindSetupExtras();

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
    const allRows = [...setupState.selected].map(path => {
      const w = (setupState.wfs || []).find(x => x.path === path) || {};
      const framework = w.source === 'framework';
      return {
        path,
        id: w.id || w.name || undefined,
        source: w.source || undefined,
        // 已注册的默认不重复导入，否则会“已存在”失败；勾了覆盖才重导；框架内置始终跳过
        skip: framework || (!!w.registered && !overwrite),
        overwrite: !framework && !!w.registered && overwrite
      };
    });
    const rows = allRows.filter(x => !x.skip);
    const skipped = allRows.length - rows.length;
    const frameworkSkipped = allRows.filter(x => x.source === 'framework').length;
    // default_workflow 先留空：导入成功后再用 /api/config 设置，
    // 这样旧版后端（先校验后导入）也能一次完成。
    const payload = {
      comfy_dir: comfy,
      lora_dir: $('#loraManual').value.trim() || undefined,
      lora_loader: $('#loraLoader').value || undefined,
      default_workflow: '',
      workflows: rows.map(({skip, ...rest}) => rest)
    };
    const importedRows = [];
    let r;
    for(let i = 0; i < Math.max(1, rows.length); i++){
      const current = payload.workflows.slice(i, i + 1);
      if(current.length) $('#setupMsg').textContent = `正在导入 ${i+1}/${rows.length} · ${current[0].path.split(/[\\/]/).pop()}`;
      r = await api('/api/setup/save', {method:'POST', timeout:170000, body: JSON.stringify({...payload, workflows:current})});
      importedRows.push(...(r.imported || []));
      if(!current.length) break;
    }
    r.imported = importedRows;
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
    const prior = Array.isArray(setupState.pathImports) ? setupState.pathImports : [];
    let importedText;
    if(!rows.length){
      importedText = '没有需要新导入的工作流';
      if(skipped){
        if(!frameworkSkipped) importedText += `（所选 ${skipped} 个均已注册，无需重复导入）`;
        else {
          const parts = [];
          if(skipped - frameworkSkipped) parts.push(`已注册 ${skipped - frameworkSkipped} 个`);
          if(frameworkSkipped) parts.push(`框架内置 ${frameworkSkipped} 个`);
          importedText += `（所选 ${skipped} 个均已跳过：${parts.join('，')}）`;
        }
      }
      if(prior.length){
        importedText += `；此前已通过路径导入 ${prior.length} 个：` +
          prior.map(x => x.id || x.name).filter(Boolean).join('、').slice(0, 120);
      }
    }else{
      importedText = `成功导入 ${imported.length - failed.length} 个`;
      if(prior.length) importedText += `；此前已通过路径导入 ${prior.length} 个`;
    }
    $('#setupMsg').textContent = `已保存。${importedText}` +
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

