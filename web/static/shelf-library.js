// Adapt intake's read-only sources to the shelf. A drop is not an import.
(() => {
  'use strict';
  const tab = $('#tab-gal');
  const maxBytes = 11 * 1024 * 1024;
  const scanLimit = 8 * 1024 * 1024;
  const scanHint = '超过 8 MiB 的图片仅显示本地缩略图，无法反查。';
  const shelf = () => window.MediaShelf;
  const notes = window.BridgeAnnotations;
  let detailRevision = 0;
  const active = (revision, node) => revision===detailRevision && node.isConnected &&
    (!node.closest || !node.closest('dialog') || node.closest('dialog').open) && visible();
  const action = (name, fn) => {
    const el = document.createElement('button');
    el.type = 'button'; el.textContent = name;
    el.onclick = async () => {
      if (el.disabled) return;
      el.disabled = true;
      try { await fn(); } catch (e) { toast(e.message); }
      finally { el.disabled = false; }
    };
    return el;
  };
  if (!tab || !shelf()) return;
  const ui = document.createElement('dialog');
  ui.className = 'shelf-library';
  ui.setAttribute('aria-labelledby', 'libraryTitle');
  ui.innerHTML = `<div class="row"><h2 id="libraryTitle">库内与临时图片</h2><button type="button" data-close>关闭</button></div>
    <div class="row"><select aria-label="查看来源"><option value="all">全部库内图片</option><option value="vault">画风库</option><option value="upload">已上传</option><option value="temporary">临时查看</option></select>
    <input type="search" aria-label="筛选图片" placeholder="筛选已载入的图片"><span class="hint" role="status"></span></div>
    <div class="library-grid"></div><div class="row" data-bottom></div>`;
  document.body.append(ui);
  ui.querySelector('[data-close]').onclick = () => { generation++; ui.close(); };
  const picker = ui.querySelector('select'), query = ui.querySelector('input');
  const message = ui.querySelector('[role=status]'), grid = ui.querySelector('.library-grid');
  let generation = 0, offset = 0, total = 0, library = [];
  const dropped = [];
  const say = value => { message.textContent = value; };
  const visible = () => tab.classList.contains('active') && !$('main').hidden && !document.hidden;
  // Close a pending import/inspection when navigation hides the gallery.
  if (typeof MutationObserver === 'function') {
    const leave = new MutationObserver(() => {
      if (!tab.classList.contains('active') || $('main').hidden) {
        generation++;
        if (ui.open) ui.close();
      }
    });
    leave.observe(tab,{attributes:true,attributeFilter:['class']});
    leave.observe($('main'),{attributes:true,attributeFilter:['hidden']});
  }
  const local = item => item.source === 'temporary';
  const previewOnly = item => local(item) && item.size > scanLimit;
  const file64 = async file => {
    if (file.size > maxBytes) throw new Error('入库解析每张图片最多 11 MiB。');
    return fileToBase64(file);
  };
  function toShelf(row) {
    if (!row.scope || !row.path || !['vault','upload'].includes(row.kind)) throw new Error('图片来源缺少标识。');
    return {external:true, name:row.name, source:row.kind, scope:row.scope, relative:row.path,
      kind:'image', size:row.size, mtime:row.mtime, url:'/api/intake/file?path='+encodeURIComponent(row.path)};
  }
  async function readItem(item) {
    const request = ++generation;
    if (previewOnly(item)) return say(scanHint);
    say('正在提取生成参数…');
    try {
      if (!local(item)) {
        const params = new URLSearchParams({type:item.source,library:item.scope,key:item.relative});
        const fresh = toShelf(await api('/api/intake/locate?'+params));
        if (fresh.scope!==item.scope || fresh.relative!==item.relative || fresh.source!==item.source ||
            fresh.mtime!==item.mtime || fresh.size!==item.size) throw new Error('来源或图片已变化，请刷新。');
      }
      const body = local(item) ? {temporary:true, name:item.name, data_b64:await file64(item.file)} : {path:item.relative};
      const meta = await post('/api/intake/scan', {...body, gallery:true});
      if (request !== generation || !visible()) return;
      const settings = {...meta.sampler};
      if (settings.seed_text!=null) settings.seed = settings.seed_text;
      if (settings.sampler) settings.sampler_name = settings.sampler;
      if (Array.isArray(meta.size) && meta.size[0] && meta.size[1]) [settings.width,settings.height]=meta.size;
      for (const key of ['width','height']) if (meta[key]) settings[key]=meta[key];
      const auto = {positive:meta.positive || '', negative:meta.negative || '', original:meta.original, settings,
        source:meta.source || meta.format || '', loras:meta.loras || (meta.groups || []).flatMap(group => group.loras || [])};
      ui.close();
      shelf().open({...item, ...auto, auto, manual:{}, source:item.source, missingLoras:meta.missing_loras});
    } catch (error) {
      if (request === generation) { say(error.message); toast(error.message); }
    }
  }
  window.openShelfNote = async jump => {
    if (!visible() || !['vault','upload'].includes(jump.type) || jump.parts?.length !== 2) return;
    const [scope,path] = jump.parts, request = ++generation;
    try {
      const q = new URLSearchParams({type:jump.type,library:scope,key:path});
      const row = toShelf(await api('/api/intake/locate?'+q));
      if (request !== generation || !visible()) return;
      if (row.scope !== scope || row.relative !== path || row.source !== jump.type) throw Error('库内图片已变更');
      await readItem(row);
    } catch (e) { if (request === generation && visible()) toast(e.message); }
  };
  const more = action('加载更多', () => fetchPage(false));
  function render() {
    const term = query.value.trim().toLowerCase();
    const items = (picker.value==='temporary' ? dropped : library).filter(x =>
      (picker.value==='all' || x.source===picker.value) && x.name.toLowerCase().includes(term));
    const frag = document.createDocumentFragment();
    for (const item of items) {
      const btn = action('', () => readItem(item));
      const img = new Image(); img.loading = 'lazy'; img.alt = ''; img.src = item.url;
      const label = document.createElement('span'); label.textContent = item.name;
      btn.append(img, label);
      btn.title = previewOnly(item) ? item.name + ' · ' + scanHint : item.name;
      frag.append(btn);
    }
    grid.replaceChildren(frag);
    more.hidden = picker.value==='temporary' || offset>=total;
    if (items.some(previewOnly)) return say(scanHint);
    say(picker.value==='temporary' ? `临时查看 ${items.length} 张 · 仅在点击入库后保存` : `当前 ${items.length} 张 · 已载入 ${offset} / ${total}`);
  }
  async function fetchPage(reset) {
    const turn=++generation;
    if (reset) { offset=total=0; library=[]; grid.replaceChildren(); }
    say('正在读取图片…');
    try {
      const res = await api('/api/intake/gallery?limit=100&offset='+offset);
      if (turn!==generation || !ui.open) return;
      library.push(...res.items.map(toShelf)); offset+=res.items.length; total=res.total; render();
    } catch (error) { if (turn===generation) say(error.message); }
  }
  function browse(temporary=false) {
    if (!ui.open) ui.showModal();
    picker.value=temporary?'temporary':'all'; query.value='';
    if (temporary) render(); else fetchPage(true);
  }
  picker.onchange=()=>{ if (picker.value!=='temporary' && !library.length) fetchPage(true); else render(); };
  let renderTimer=0;
  query.oninput=()=>{ clearTimeout(renderTimer); renderTimer=setTimeout(render, 180); };
  ui.addEventListener('cancel',()=>{generation++;});
  ui.addEventListener('close',()=>{if (!ui.open) generation++;});
  ui.querySelector('[data-bottom]').append(more,action('清空临时图片',()=>{
    generation++;
    for(const item of dropped) URL.revokeObjectURL(item.url);
    dropped.length=0;render();
  }));
  const input=document.createElement('input'); input.type='file';input.multiple=true;input.accept='image/png,image/jpeg,image/webp';
  function addFiles(files) {
    const incoming = [...files].filter(file => file.size > 0 && (/\.(png|webp|jpe?g)$/i.test(file.name) ||
      /^image\/(png|jpeg|webp)$/i.test(file.type)) && file.size <= maxBytes);
    if (!incoming.length) return toast('请选择 PNG、JPEG 或 WebP，单张不超过 11 MiB。');
    generation++;
    const selected = incoming.slice(0, Math.max(0, 48-dropped.length));
    for (const file of selected) dropped.unshift({source:'temporary', external:true, kind:'image', name:file.name,
      file, size:file.size, scope:'temporary', relative:file.name, url:URL.createObjectURL(file)});
    browse(true);
    if (selected.length!==files.length) say('已跳过不支持、超过 11 MiB 或超过临时上限（48 张）的图片。' +
      (selected.some(file => file.size > scanLimit) ? scanHint : ''));
    else if (selected.length===1) readItem(dropped[0]);
  }
  window.openGalleryFiles = addFiles;
  input.onchange=()=>{addFiles(input.files);input.value='';};
  for (const el of [tab,ui]) {
    el.addEventListener('dragover',e=>{if(e.dataTransfer?.types.includes('Files')) e.preventDefault();});
    el.addEventListener('drop',e=>{
      if (e.defaultPrevented || !e.dataTransfer?.files.length || !visible()) return;
      if (el === tab && window.StudioImageDrop) return;
      e.preventDefault();addFiles(e.dataTransfer.files);
    });
  }
  const libraryTools = $('#shelfLibraryTools');
  if (libraryTools) libraryTools.append(action('库内图片',()=>browse()),action('临时查看',()=>input.click()));
  const dataFor = item => ({positive:item.positive || '',negative:item.negative || '',settings:item.settings || {},
    model:item.auto?.model || '',loras:item.auto?.loras || []});
  function save(item, json) {
    const d = dataFor(item);
    const body=json ? JSON.stringify(d,null,2) : `正向提示词\n${d.positive}\n\n负向提示词\n${d.negative}\n\n参数\n${JSON.stringify(d.settings,null,2)}\n\nLoRA\n${JSON.stringify(d.loras)}`;
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([body],{type:json?'application/json':'text/plain;charset=utf-8'}));
    a.download=item.name+(json?'.json':'.txt');a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  async function importSource(item) {
    if (local(item)) return {data_b64:await file64(item.file)};
    if (item.external) {
      const params=new URLSearchParams({type:item.source,library:item.scope,key:item.relative});
      const row=toShelf(await api('/api/intake/locate?'+params));
      if(row.scope!==item.scope || row.relative!==item.relative || row.mtime!==item.mtime || row.size!==item.size)
        throw new Error('库内文件已更换，请刷新。');
      return {path:item.relative};
    }
    if (item.size>maxBytes) throw new Error('入库每张图片最多 11 MiB。');
    const res=await fetch(item.url,{cache:'no-store'});
    if (!res.ok) throw new Error('图片已变更或移除，请刷新。');
    return {data_b64:await file64(await res.blob())};
  }
  function showMissingLoras(warning, names) {
    warning.hidden = !names?.length;
    warning.textContent = warning.hidden ? '' : '本地缺少 LoRA：' + names.join('、');
  }
  async function chooseLibrary(item,box,revision,warning) {
    const {libraries,defaults}=await api('/api/intake/libraries');
    if (!active(revision,box)) return;
    const choices=document.createElement('select');choices.setAttribute('aria-label','选择入库目标');
    for (const lib of libraries) {
      if(lib.enabled===false || !['prompt-json','style-md'].includes(lib.type)) continue;
      const type=lib.type==='prompt-json'?'提示词':'画风';
      choices.add(new Option(`${type} · ${lib.name||lib.id}${defaults?.[lib.type]===lib.id?'（默认）':''}`,lib.id));
    }
    if(!choices.options.length) throw new Error('请先在图片入库工作台启用提示词库或画风库。');
    const send=action('确认入库',async()=>{
      const target=choices.value;
      if(!target) return;
      const source=await importSource(item);
      if(!active(revision,box) || target!==choices.value) return;
      const result=await post('/api/intake/import',{...source,targets:[target]});
      if (active(revision,box) && result.lora_checked) showMissingLoras(warning, result.missing_loras);
      const first=result.results?.[0];
      toast(first?.duplicate?'目标库已有该图片':first?.ok?'已导入所选库':first?.error||'入库未完成，请检查目标库');
    });
    const info=document.createElement('small'); info.textContent='导入原图及内嵌参数，图库补录不会改写原图。';
    box.replaceChildren(choices,send,info);
  }
  async function useAsInput(item, element, revision) {
    const slots = activeImageSlots();
    if (!slots.length || state.loading) throw new Error('请先在创作台选择带有图像输入的工作流。');
    const slot = await chooseImageSlot(slots,'把图库作品填入哪个输入？');
    if (!slot) return;
    const live = imageSlotSnapshot(slot.input);
    const current = () => live() && active(revision,element);
    if (!current()) return;
    if (item.size>maxBytes) throw new Error('参考图超过上传大小限制。');
    const file=local(item)?item.file:await fetch(item.url,{cache:'no-store'}).then(r=>{
      if(!r.ok) throw new Error('素材已移动或变更。');
      return r.blob();
    });
    const [data,preview]=await Promise.all([file64(file),imageThumbnail(file).catch(()=>'')]);
    if (!current()) return;
    const ref=await post('/api/upload',{filename:item.name,data});
    if (!current()) return toast('输入或详情已变化，未填入参考图。');
    fillImageSlot(slot.input,ref.ref,preview);
    element.closest('dialog')?.close();switchPage('gen');toast('已填入 '+(slot.f.label||slot.f.key)+' · 可撤回');
  }
  window.addEventListener('shelf:detail',({detail:item})=>{
    const revision=++detailRevision;
    const el=$('#shelfExtraActions'); if(!el || !item) return;
    el.replaceChildren();
    if (item.external && !local(item) && notes) {
      const slot=document.createElement('div'); el.append(slot);
      notes.mount(slot,{type:item.source,id:notes.key(item.scope,item.relative),title:item.name,
        getText:async()=>[item.positive,item.negative].filter(Boolean).join('\n'),onJump:()=>readItem(item)});
    }
    el.append(action('导出 TXT',()=>save(item,false)),action('导出 JSON',()=>save(item,true)),
      action('推送到参数节点',async()=>{
        const d=dataFor(item);
        await post('/api/intake/push-node',{source:'gallery',title:item.name,fields:{positive:d.positive,negative:d.negative,
          settings:JSON.stringify(d.settings),extra_metadata:JSON.stringify(d)}});
        toast('已推送到 Image Meta Inspector');
      }));
    if(item.kind==='image') {
      const warning=document.createElement('small');
      showMissingLoras(warning, item.missingLoras);
      el.append(warning);
      if(!item.external && item.trash_id==null && item.version && item.auto?.loras?.length){
        el.append(action('以此图做 LoRA 实验',()=>window.LoRASweep.fromGallery(item,()=>active(revision,el))));
      }
      const box=document.createElement('div');
      if(!item.default && /\.(png|jpe?g|webp)$/i.test(item.name)) el.append(action('用作参考图',()=>useAsInput(item,box,revision)));
      box.append(action('选择入库目标',()=>chooseLibrary(item,box,revision,warning)));el.append(box);
    }
  });
})();
