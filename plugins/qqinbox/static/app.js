(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const split = value => [...new Set(value.split(/[,，、;；\n]/).map(s => s.trim()).filter(Boolean))];
  function node(tag, text, css) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (css) element.className = css;
    return element;
  }
  function notify(message = '', error = false) {
    $('notice').textContent = message;
    $('notice').classList.toggle('error', error);
  }
  const failure = err => notify(err.message || '连接失败，请刷新后重试。', true);
  let pollTimer = 0, authStopped = false;
  function stopPollingForAuth() {
    authStopped = true;
    if (pollTimer) {
      try { if (typeof clearInterval === 'function') clearInterval(pollTimer); } catch (e) { /* ignore */ }
      pollTimer = 0;
    }
  }
  async function api(name, data) {
    const opts = {cache: 'no-store', credentials: 'same-origin'};
    if (data !== undefined) Object.assign(opts, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
    if (window.BridgeSDK && typeof window.BridgeSDK.api === 'function') {
      try {
        return await window.BridgeSDK.api('/api/qqinbox/' + name, opts);
      } catch (err) {
        const e = new Error((err && err.message) || '请在本机登录管理员账号。');
        e.status = (err && err.status) || 0;
        e.code = (err && err.code) || '';
        if (e.status === 401 || e.code === 'unauthorized') stopPollingForAuth();
        throw e;
      }
    }
    const response = await fetch('/api/qqinbox/' + name, opts);
    const reply = await response.json();
    if (!response.ok || !reply.ok) {
      const e = new Error(reply.error?.message || '请在本机登录管理员账号。');
      e.status = response.status || 0;
      e.code = reply.error?.code || '';
      if (e.status === 401 || e.code === 'unauthorized') stopPollingForAuth();
      throw e;
    }
    return reply.data;
  }

  let running = false, switching = false, refreshing = false, request = 0;
  let rows = [], revision = -1, page = 0, draft = null, saving = false;
  let selection = 0, mediaVersion = 0, libVersion = 0;
  let knownFilters = null;
  const pageSize = 10;
  const fields = ['positive', 'negative', 'model', 'slug', 'tags'];
  function configure(open) {
    $('connect').hidden = !open;
    $('configure').setAttribute('aria-expanded', String(open));
  }
  $('configure').onclick = () => configure($('connect').hidden);
  $('generate').onclick = () => {
    const data = crypto.getRandomValues(new Uint8Array(32));
    $('secret').value = Array.from(data, v => v.toString(16).padStart(2, '0')).join('');
    notify('已生成。请先复制到同机 AstrBot 插件的 secret，再开启采集。');
  };
  $('copy').onclick = async () => {
    if (!$('secret').value) return notify('请先生成或填写配对密钥。', true);
    try { await navigator.clipboard.writeText($('secret').value); notify('已复制配对密钥，仅粘贴到同机配套插件。'); }
    catch { $('secret').select(); notify('浏览器未允许自动复制，请按 Ctrl+C。', true); }
  };
  function showFilters(state) {
    const sig = JSON.stringify([state.blacklist || [], state.starred || []]);
    if (sig === knownFilters) return;
    knownFilters = sig;
    $('blacklistQ').value = (state.blacklist || []).join(', ');
    $('starredQ').value = (state.starred || []).join(', ');
  }
  function showStatus(state) {
    running = state.running;
    showFilters(state);
    $('status').textContent = running ? `接收中 · ${state.port}` : '已停用';
    $('status').classList.toggle('on', running);
    $('toggle').textContent = running ? '停止采集' : '开启采集';
    $('toggle').disabled = switching;
    for (const id of ['groups','port','generate','secret','copy']) $(id).disabled = running || switching;
    if (running || !$('groups').value) $('groups').value = state.groups.join(', ');
    if (running) $('port').value = state.port;
    const c = state.counts, t = state.transport;
    $('stats').textContent = `待审 ${state.pending}/${state.max_items} · 原图 ${(state.media_bytes/1048576).toFixed(1)}/${state.max_bytes/1048576} MiB · 收到 ${c.received||0} · 重复 ${c.duplicate||0} · 闲聊 ${c.ignored||0} · 无元数据 ${c.no_metadata||0} · 取图失败 ${c.unavailable||0} · 黑名单 ${c.blacklisted||0} · 解析失败 ${(c.failed||0)+(c.oversize||0)} · 已满 ${c.full||0}` +
      (running ? ` · 准入 ${t.permits||0} · 拒绝 ${t.rejected||0} · 繁忙 ${t.busy||0}` : '');
  }
  async function applyFilters() {
    const clean = value => split(value.replace(/\s+/g, ','));
    try {
      const state = await api('filters', {
        blacklist: clean($('blacklistQ').value), starred: clean($('starredQ').value)});
      knownFilters = null;
      showStatus(state);
      notify('黑名单与特别关心已保存。');
      await refresh(true);
    } catch (err) { failure(err); }
  }
  $('applyFilters').onclick = applyFilters;
  async function refresh(force = false) {
    if (authStopped || switching || (!force && refreshing)) return;
    const stamp = ++request;
    refreshing = true;
    try {
      const state = await api('status');
      if (stamp !== request) return;
      showStatus(state);
      if (!force && revision === state.revision) return;
      const list = await api('items');
      if (stamp !== request) return;
      revision = list.revision;
      rows = list.items;
      const filter = $('filterGroup'), value = filter.value;
      filter.replaceChildren(new Option('全部群', ''));
      for (const g of new Set(rows.map(r => r.group))) filter.add(new Option(g, g));
      if (rows.some(r => r.group === value)) filter.value = value;
      if (draft?.id && !saving && !rows.some(r => r.id === draft.id)) {
        draft.expired = true;
        notify('此候选已被其他窗口处理，草稿仅供复制。', true);
      }
      render(); controls();
    } catch (err) { if (stamp === request) failure(err); }
    finally { if (stamp === request) refreshing = false; }
  }
  $('refresh').onclick = () => { notify(); refresh(true); };
  $('toggle').onclick = async () => {
    if (switching) return;
    if (!running && $('connect').hidden) { configure(true); $('groups').focus(); return; }
    const groups = split($('groups').value.replace(/\s+/g, ',')), secret = $('secret').value.trim();
    if (!running && (!groups.length || !groups.every(g => /^[1-9]\d{0,19}$/.test(g)))) return notify('请输入要接收的完整数字群号。', true);
    if (!running && !/^[0-9a-f]{64}$/.test(secret)) return notify('请生成密钥并复制到配套插件，或填写原密钥。', true);
    switching = true; ++request;
    $('toggle').disabled = true;
    try {
      const state = running ? await api('stop', {}) : await api('start', {groups, secret, port: Number($('port').value)});
      $('secret').value = '';
      configure(false);
      showStatus(state);
      notify(state.running ? '接收已开启。关闭本面板不会停止采集。' : '已停止接收，待审内容仍可处理。');
    } catch (err) { failure(err); }
    finally { switching = false; $('toggle').disabled = false; refresh(true); }
  };
  function render() {
    const group = $('filterGroup').value, kind = $('filterKind').value, term = $('search').value.toLowerCase().trim();
    const onlyStar = $('filterStar').checked;
    const filtered = rows.filter(r => (!group || group === r.group) &&
      (!kind || (kind === 'style' ? r.has_style : kind === r.kind)) &&
      (!onlyStar || r.starred) &&
      `${r.group} ${r.sender || ''} ${r.title} ${r.reason}`.toLowerCase().includes(term));
    const pages = Math.max(1, Math.ceil(filtered.length/pageSize));
    page = Math.min(Math.max(0,page), pages - 1);
    $('count').textContent = filtered.length === rows.length ? rows.length : `${filtered.length}/${rows.length}`;
    $('pager').hidden = pages === 1;
    $('pages').textContent = `${page+1} / ${pages}`;
    $('prev').disabled = !page; $('next').disabled = page+1 === pages;
    const list = $('rows'); list.replaceChildren();
    if (!filtered.length) list.append(node('p', rows.length ? '没有符合筛选条件的候选。' : running ? '等待指定群的新素材…' : '暂无候选，可直接手动新建。', 'empty'));
    for (const r of filtered.slice(page*pageSize, (page+1)*pageSize)) {
      const button = node('button', undefined, 'item' + (r.id === draft?.id ? ' selected' : ''));
      const time = new Date(r.created * 1000).toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit'});
      button.append(node('small', `${r.starred ? '★ ' : ''}${r.group} · QQ ${r.sender || '未知'} · ${r.has_image?'图':'词'}${r.has_style?' + LoRA':''} · ${time}`), node('b', r.title), node('small', r.reason));
      button.onclick = () => choose(r.id);
      list.append(button);
    }
  }
  for (const key of ['filterGroup','filterKind','search']) $(key).oninput = () => { page = 0; render(); };
  $('filterStar').onchange = () => { page = 0; render(); };
  $('prev').onclick = () => { --page; render(); };
  $('next').onclick = () => { ++page; render(); };

  function targets() { return Array.from($('targets').querySelectorAll('input:checked'), e => e.value); }
  function controls() {
    $('editor').disabled = saving;
    $('clear').disabled = saving || !rows.length;
    $('approve').disabled = !draft || saving || draft.expired || draft.loading || draft.parsing || !targets().length;
    $('discard').disabled = saving || !!draft?.expired;
    $('new').disabled = saving;
  }
  function dirty() {
    if (draft) {
      draft.dirty = true;
      ++selection; // Editing the visible draft cancels a pending switch.
    }
  }
  $('editor').addEventListener('input', dirty);
  $('targets').onchange = controls;
  for (const type of ['dragover', 'drop']) document.addEventListener(type, e => e.preventDefault());
  async function libraries() {
    const stamp = ++libVersion;
    const previous = targets();
    $('targets').replaceChildren(node('small', '正在读取目标库…')); controls();
    try {
      const result = await api('libraries');
      if (stamp !== libVersion) return;
      $('targets').replaceChildren();
      for (const lib of result.libraries) {
        if (!lib.enabled || !['style-md','prompt-json'].includes(lib.type)) continue;
        const label = node('label', undefined, 'check'), input = node('input');
        input.type = 'checkbox'; input.value = lib.id; input.checked = previous.includes(lib.id);
        label.append(input, node('span', `${lib.type === 'style-md' ? '画风' : '提示词'} · ${lib.name || lib.id}`));
        $('targets').append(label);
      }
      if (!$('targets').children.length) $('targets').textContent = '没有可用目标，请先在图片入库插件中启用资源库。';
    } catch (err) { if (stamp === libVersion) $('targets').textContent = err.message; }
    controls();
  }
  $('reloadLibs').onclick = libraries;
  function paintLoras(groups) {
    const area = $('loras'); area.replaceChildren();
    groups.forEach((group, index) => group.loras.forEach(l => addLora(l, index)));
    $('loracount').textContent = area.children.length;
  }
  function addLora(l = {}, index = 0) {
    const row = node('div', undefined, 'lora'); row.dataset.group = index;
    const active = node('input'); active.type = 'checkbox'; active.checked = l.active !== false; active.setAttribute('aria-label', '启用 LoRA');
    row.append(active);
    for (const [key, title, value] of [['name','名称',l.name || ''],['model_weight','Model',l.model_weight ?? 1],['clip_weight','CLIP',l.clip_weight ?? l.model_weight ?? 1]]) {
      const label = node('label',title), input = node('input');
      if (key !== 'name') { input.type = 'number'; input.step = 'any'; }
      input.value = value; input.dataset.field = key;
      label.append(input); row.append(label);
    }
    const del = node('button','移除'); del.onclick = () => { row.remove(); draft.lorasEdited = true; dirty(); $('loracount').textContent = $('loras').children.length; };
    row.append(del); $('loras').append(row); $('loracount').textContent = $('loras').children.length;
  }
  function readLoras() {
    const groups = new Map();
    for (const row of $('loras').children) {
      const index = row.dataset.group;
      const [active, name, model, clip] = row.querySelectorAll('input');
      if (!name.value.trim() || !Number.isFinite(model.valueAsNumber) || !Number.isFinite(clip.valueAsNumber)) throw new Error('请检查 LoRA 名称和两项权重。');
      if (!groups.has(index)) groups.set(index, {loras: []});
      groups.get(index).loras.push({name:name.value.trim(), model_weight:model.valueAsNumber, clip_weight:clip.valueAsNumber, active:active.checked});
    }
    return Array.from(groups.values());
  }
  $('add').onclick = () => { dirty(); addLora(); };
  $('parse').onclick = async () => {
    const current = draft, text = $('positive').value;
    if (current.parsing || !text.trim()) return;
    current.parsing = true; controls();
    try {
      const meta = await api('inspect', {text});
      if (draft !== current || current.expired || text !== $('positive').value) return;
      if (!meta.groups.length) return notify('没有识别到 LoRA 标签，已有列表未修改。');
      if ($('loras').children.length && !confirm('用提取结果替换当前 LoRA 列表？')) return;
      paintLoras(meta.groups); dirty(); notify('已更新 LoRA，归库以列表为准。');
    } catch (err) { if (draft === current) failure(err); }
    finally { current.parsing = false; controls(); }
  };
  function picture(type, meta = {}, data = '') {
    draft.media = type; draft.attachment = data;
    const has = type !== 'none', original = has && meta.has_metadata;
    $('thumb').hidden = !has;
    if (has) $('thumb').src = 'data:image/webp;base64,' + meta.preview_b64;
    else $('thumb').removeAttribute('src');
    $('dropText').textContent = has ? '拖入或点击替换' : '拖入或选择例图';
    $('mediaHint').textContent = !has ? '可不带图入库' : original ? '已识别绘图元数据' : '无绘图元数据 · 仅保存微型预览';
    $('mediaHelp').textContent = has ? '例图不会覆盖已编辑的文字。' : 'PNG / JPEG / WebP · 最大 8 MiB';
    $('remove').hidden = !has;
    $('keepWrap').hidden = !original;
    $('keep').checked = false;
  }
  function reset() {
    ++selection; ++mediaVersion; ++libVersion;
    draft = null;
    $('editor').hidden = true; $('welcome').hidden = false;
    $('targets').replaceChildren(); $('loras').replaceChildren(); $('thumb').removeAttribute('src');
    for (const id of fields) $(id).value = '';
    controls(); render();
  }
  async function choose(id) {
    if (saving) return;
    if (id && id === draft?.id) { ++selection; return; }
    if (draft?.dirty && !confirm('离开当前草稿？未确认的编辑将丢失。')) return;
    const stamp = ++selection;
    notify();
    try {
      const row = id ? await api('detail',{id}) : {id:null, meta:{}};
      if (stamp !== selection || saving || row.id !== id || (id && !rows.some(r => r.id === id))) return;
      reset();
      const m = row.meta, s = m.sampler || {};
      draft = {id, dirty:false};
      $('editor').hidden = false; $('welcome').hidden = true;
      $('title').textContent = id ? '复核素材' : '手动新建';
      $('origin').textContent = id ? `群 ${row.group} · QQ ${row.sender || '未知'} · ${m.reason} · ${m.source}` : '不需要启动采集。粘贴含 LoRA 的文字后可点击「从正向词提取」。';
      $('discard').textContent = id ? '忽略此条' : '取消新建';
      for (const key of fields) $(key).value = m[key] || '';
      $('params').textContent = [m.size?.[0] ? m.size.join(' × ') : '', s.steps && `${s.steps} 步`, s.cfg != null && `CFG ${s.cfg}`, s.sampler, s.scheduler, s.seed_text && `Seed ${s.seed_text}`].filter(Boolean).join(' · ');
      paintLoras(m.groups || []); picture(m.preview_b64 ? 'candidate' : 'none', m);
      render(); libraries();
      if (window.innerWidth < 791) $('editor').scrollIntoView({block:'start'});
    } catch (err) { if (stamp === selection) failure(err); }
  }
  $('new').onclick = $('create').onclick = () => choose(null);
  async function attach(file) {
    if (!file || !draft || saving) return;
    const stamp = ++mediaVersion, current = draft;
    dirty(); current.loading = true; controls();
    picture('none'); $('mediaHint').textContent = '正在解析例图…';
    try {
      if (!(file.size > 0 && file.size <= 8*1024*1024)) throw new Error('请选择不超过 8 MiB 的非空图片。');
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = () => reject(new Error('图片读取失败。'));
        reader.readAsDataURL(file);
      });
      if (stamp !== mediaVersion) return;
      const meta = await api('inspect', {image_b64:data});
      if (stamp !== mediaVersion) return;
      picture('attachment', meta, data); notify();
    } catch (err) { if (stamp === mediaVersion) { picture('none'); failure(err); } }
    finally { if (stamp === mediaVersion) { current.loading = false; controls(); } }
  }
  $('drop').onclick = () => $('file').click();
  $('file').onchange = () => { const file = $('file').files[0]; $('file').value = ''; attach(file); };
  $('drop').ondragover = e => { e.preventDefault(); $('drop').classList.add('drag'); };
  $('drop').ondragleave = () => $('drop').classList.remove('drag');
  $('drop').ondrop = e => { e.preventDefault(); $('drop').classList.remove('drag'); attach(e.dataTransfer.files[0]); };
  $('remove').onclick = () => { ++mediaVersion; draft.loading = false; picture('none'); dirty(); controls(); };
  async function mutate(action, data) {
    if (saving) return;
    ++selection; ++request; saving = true; controls();
    try {
      const result = await api(action, data);
      if (action !== 'clear' || draft?.id) reset();
      if (action === 'approve') notify(`${result.duplicate ? '已复用' : '已入库'} · 资源 #${result.id} · ${result.has_original?'已保存原图':'无原图'} · ${result.preview_ready?'有微型预览':'无例图'} · 未写旧库`);
      else notify(action === 'clear' ? '已清空全部待审项。' : '已忽略，未入库。');
    } catch (err) { failure(err); }
    finally { saving = false; controls(); refresh(true); }
  }
  $('approve').onclick = async () => {
    if ($('approve').disabled) return;
    try {
      const data = {id:draft.id, confirm:true, targets:targets(), groups:readLoras(), media:draft.media, keep_original:$('keep').checked};
      for (const key of fields) data[key] = $(key).value.trim();
      data.tags = split(data.tags);
      if (draft.media === 'attachment') data.image_b64 = draft.attachment;
      if (!data.groups.length && !draft.lorasEdited && /<lora:/i.test(data.positive)) {
        const current = draft, stamp = selection, libs = libVersion;
        current.parsing = true; controls();
        try {
          const result = await api('inspect',{text:data.positive});
          if (draft !== current || stamp !== selection || libs !== libVersion || data.positive !== $('positive').value.trim() || $('loras').children.length) return;
          if (result.groups.length) {
            paintLoras(result.groups); dirty();
            return notify('已识别正向词中的 LoRA，请检查权重后再次确认。');
          }
        } finally { current.parsing = false; controls(); }
      }
      if (draft && !saving && !$('approve').disabled) await mutate('approve', data);
    } catch (err) { failure(err); }
  };
  $('discard').onclick = () => {
    if (draft.dirty && !confirm('丢弃未确认的编辑？')) return;
    if (draft.id) mutate('discard',{id:draft.id}); else { reset(); notify(); }
  };
  $('clear').onclick = () => {
    if (confirm(`清空全部 ${rows.length} 条待审项？包括筛选隐藏的内容，无法撤销。`)) mutate('clear',{confirm:true});
  };
  function visible() { return !document.hidden && (!window.frameElement || window.frameElement.getClientRects().length > 0); }
  document.addEventListener('visibilitychange', () => { if (visible()) refresh(true); });
  if (window.frameElement && typeof IntersectionObserver !== 'undefined') {
    new IntersectionObserver(entries => { if (entries[0].isIntersecting && visible()) refresh(true); }).observe(document.body);
  }
  pollTimer = setInterval(() => { if (!authStopped && running && visible()) refresh(); }, 5000);
  if (window.BridgeSDK && window.BridgeSDK.registerPoller) {
    window.BridgeSDK.registerPoller({stop: stopPollingForAuth});
  }
  refresh(true);
})();
