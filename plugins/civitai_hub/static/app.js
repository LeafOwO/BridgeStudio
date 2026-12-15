(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const base = '/api/civitai_hub/';
  const list = x => Array.isArray(x) ? x : [];
  const text = x => ['string','number'].includes(typeof x) ? String(x) : '';
  const site = x => x === 'com' ? '官方 · civitai.com' : x === 'red' ? '镜像 · civitai.red' : '来源未知';
  const known = x => x === 'com' || x === 'red';
  const value = id => $(id).value.trim();
  function el(tag, content, cls) {
    const n = document.createElement(tag);
    if (content != null) n.textContent = String(content);
    if (cls) n.className = cls;
    return n;
  }
  function note(id, message = '', tone = '') {
    const n = $(id);
    n.textContent = message; n.hidden = !message; n.dataset.tone = tone;
  }
  function button(label, action) {
    const n = el('button', label); n.type = 'button'; n.onclick = action; return n;
  }
  function info(rows) {
    const dl = el('dl');
    for (const [k,v] of rows) if (text(v)) dl.append(el('dt', k), el('dd', v));
    return dl;
  }
  function choice(label, disabled = false) {
    const line = el('label', null, 'check'), box = el('input');
    box.type = 'checkbox'; box.disabled = disabled; box.checked = false;
    line.append(box, el('span', label)); return {line, box};
  }
  function visible() {
    if (window.parent === window) return true;
    try {
      const panels = parent.agentBridgePanels;
      return !panels || panels.current() === 'civitai_hub';
    } catch { return false; }
  }
  function expired(t) {
    if (t == null || t === '') return false;
    const ms = Number.isFinite(+t) ? +t * (+t < 1e12 ? 1000 : 1) : Date.parse(t);
    return !Number.isFinite(ms) || ms <= Date.now();
  }
  // Never propagate a provider's raw error, submitted body or credentials into the UI.
  const errors = {forbidden:'仅本机管理员可操作', unauthorized:'请重新登录工作台',
    stale_preview:'预览已失效，请重新预览', expired:'票据已过期，请重新获取',
    bad_param:'参数不符合要求，请检查输入', unavailable:'依赖服务或插件不可用',
    not_found:'未找到指定资源或接口', upstream_busy:'上游繁忙', blocked:'操作已被阻断',
    comfy_down:'ComfyUI 离线', invalid_key:'官方 API Key 验证失败，未保存。', mapping_missing:'工作流缺少所需字段映射，请检查工作流或改用仅正向模式。',
    stale:'检索结果或索引已变化，请重新选择。', ticket_invalid:'图片票据失效，请重新选择。', rate_limited:'请求受限，请稍后再试'};
  async function request(path, body) {
    const opts = {credentials:'same-origin', mode:'same-origin', cache:'no-store', redirect:'error',
      referrerPolicy:'no-referrer', signal:AbortSignal.timeout(45000)};
    if (body !== undefined) Object.assign(opts, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    let response, envelope;
    try {
      response = await fetch(path === 'workflows' ? '/api/workflows' : base + path, opts);
      envelope = await response.json();
    } catch { throw new Error('本机请求中断、超时或响应异常'); }
    if (!response.ok || envelope?.ok !== true || envelope.data == null) {
      const code = envelope?.error?.code;
      // Render only short, sanitized public messages. Never reflect account errors or diagnostics.
      const msg = text(envelope?.error?.message);
      const fixed = /[\u3400-\u9fff]/u.test(msg) && msg.length <= 180 &&
        !/[<>\/\r\n]|(?:bearer|authorization|token|password)\b|[a-z0-9_-]{20,}/i.test(msg);
      const fallback = Object.hasOwn(errors,code) ? errors[code] : `请求未成功（HTTP ${response.status}），请核对插件状态`;
      throw new Error(fixed && !['settings','status','workflows'].includes(path) ? msg : fallback);
    }
    return envelope.data;
  }
  let page = 'explore', account = null, accountVersion = 0, saving = false;
  let searchVersion = 0, detailVersion = 0, planVersion = 0, styleVersion = 0;
  let selected = null, preview = null, nextSearch = null, lastPick = null;
  let scan = null, choices = [], run = '', ticket = '', buzzBusy = false, running = false;
  let buzzVersion = 0, cancelSent = false;
  function show(name) {
    $('accountKey').value = ''; $('remember').checked = false;
    page = name;
    for (const tab of ['explore','styles','buzz','account']) {
      $(tab === 'styles' ? 'stylesPage' : tab).hidden = name !== tab;
      const btn = $('open' + tab[0].toUpperCase() + tab.slice(1));
      if (name === tab) btn.setAttribute('aria-current','page'); else btn.removeAttribute('aria-current');
    }
    if (name === 'account') refreshAccount();
    window.scrollTo(0,0);
  }
  $('openExplore').onclick = () => show('explore');
  $('openStyles').onclick = () => show('styles');
  $('openBuzz').onclick = () => show('buzz');
  $('openAccount').onclick = () => show('account');
  window.addEventListener('message', e => {
    if (e.origin === location.origin && e.source === parent && parent !== window && visible() && e.data?.type === 'bridge.civitai.account') show('account');
  });
  function clearInput() { $('accountKey').value = ''; }
  window.addEventListener('pagehide', clearInput);
  document.addEventListener('visibilitychange', () => { if (document.hidden) clearInput(); });
  try {
    const host = window.frameElement?.closest('#panelHost');
    if (host) new MutationObserver(() => { if (host.hidden) clearInput(); }).observe(host,{attributes:true,attributeFilter:['hidden']});
  } catch { /* standalone document */ }
  function resetResults() {
    ++searchVersion; closeDetail(); $('cards').replaceChildren(); $('empty').hidden = false;
    $('next').hidden = true; nextSearch = null; $('resultSource').textContent = '';
    $('searchImages').disabled = $('searchModels').disabled = false; note('searchNote');
    resetBuzz();
  }
  const local = location.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
  const proxyInput = $('proxyPort'), proxyButton = $('saveProxy');
  const hasProxyControls = proxyInput && proxyButton && $('proxyNote');
  function validProxyPort(port) {
    return Number.isInteger(port) && (port === 0 || (port >= 1024 && port <= 65535));
  }
  function accountBusy(busy) {
    $('refreshAccount').disabled = busy;
    $('credentials').disabled = busy || !local || !account;
    if (hasProxyControls) proxyInput.disabled = proxyButton.disabled = busy || !local || !account;
  }
  function renderAccount(a) {
    if (account && (account.revision !== a.revision || account.account_id !== a.account_id || account.verified !== a.verified)) resetResults();
    account = {revision:a.revision, verified:a.verified === true && a.host === 'com', account_id:a.account_id};
    const proxyLabel = !validProxyPort(a.proxy_port) ? '未知' : a.proxy_port ? `127.0.0.1:${a.proxy_port}` : '直连';
    const label = site('com');
    $('site').textContent = '账号 · ' + label; $('buzzSource').textContent = label;
    const stamp = a.verified_at;
    const time = !stamp ? null : new Date(typeof stamp === 'number' && stamp < 1e12 ? stamp * 1000 : stamp);
    $('accountState').replaceChildren(info([
      ['账号站点',label],['用户名',text(a.username) || '未提供'],['Key',a.configured ? '已配置' : '未配置'],
      ['验证',account.verified ? '已验证' : '未验证'],['验证时间',time && Number.isFinite(time.getTime()) ? time.toLocaleString() : '暂无'],
      ['本机记住',a.remembered ? '是' : '否'],['保存状态',a.fallback ? '持久化不可用，仅本进程有效' : a.remembered ? '已记住' : a.configured ? '仅本进程有效' : '未保存'],
      ['连接代理',proxyLabel]
    ]));
    note('notice');
  }
  async function refreshAccount() {
    if (saving) return;
    const version = ++accountVersion;
    clearInput(); accountBusy(true);
    if (hasProxyControls) note('proxyNote');
    $('accountState').replaceChildren(); note('accountNote','正在读取本机账号状态…');
    try {
      const a = await request('status');
      if (version !== accountVersion) return;
      renderAccount(a);
      if (hasProxyControls) proxyInput.value = validProxyPort(a.proxy_port) ? String(a.proxy_port) : '';
      if (!local) note('accountNote','请从本机回环地址的管理员面板设置账号。','warn');
      else if (a.configured && !account.verified) note('accountNote','请输入官方 Key 重新验证。','warn');
      else note('accountNote');
    } catch (err) {
      if (version !== accountVersion) return;
      account = null; resetResults(); $('site').textContent = '账号状态未知'; $('buzzSource').textContent = site('com');
      note('notice',`账号状态不可用：${err.message}`,'error'); note('accountNote','请刷新状态后再操作。','warn');
    } finally { if (version === accountVersion) accountBusy(false); }
  }
  async function saveAccount(clear) {
    if (saving || !local || $('credentials').disabled || !visible() || page !== 'account') return;
    if (clear && !window.confirm('确认清除本机插件使用的 Key？')) return;
    const body = {host:'com', key:clear ? '' : value('accountKey'), remember:!clear && $('remember').checked, clear_key:clear};
    clearInput(); $('remember').checked = false;
    if (!clear && !body.key) return note('accountNote','请输入官方 Key。','warn');
    saving = true; accountBusy(true);
    note('accountNote','正在提交到本机插件…');
    try {
      const pending = request('settings',body); body.key = '';
      const result = await pending;
      renderAccount(result);
      if (!clear && !account.verified) note('accountNote','验证未通过，请重新输入官方 Key 后重试。','warn');
      else note('accountNote',clear ? '已清除本机 Key。' : '官方 Key 已验证。','ok');
    } catch (err) {
      note('accountNote',`${err.message} 请核对账号状态后重新输入，不会自动重发。`,'error');
    } finally { saving = false; clearInput(); accountBusy(false); }
  }
  $('saveAccount').onclick = () => saveAccount(false);
  $('clearAccount').onclick = () => saveAccount(true);
  $('refreshAccount').onclick = () => refreshAccount();
  if (hasProxyControls) proxyButton.onclick = async () => {
    if (saving || proxyButton.disabled || !local || !visible() || page !== 'account') return;
    const raw = proxyInput.value.trim(), port = Number(raw);
    if (!/^[0-9]{1,5}$/.test(raw) || !validProxyPort(port)) {
      return note('proxyNote','请输入 0（直连）或 1024–65535 之间的整数端口。','warn');
    }
    saving = true; accountBusy(true); note('proxyNote','正在保存连接方式…');
    try {
      const result = await request('settings',{proxy_port:port});
      if (result.proxy_port !== port) return note('proxyNote','返回的端口与提交值不一致，请刷新状态核对。','warn');
      renderAccount(result);
      proxyInput.value = String(port);
      note('proxyNote',port ? '代理端口已保存，尚未测试连接。' : '已保存为直连。','ok');
    } catch (err) {
      note('proxyNote',`${err.message} 请刷新状态核对，不会自动重发。`,'error');
    } finally { saving = false; accountBusy(false); }
  };

  function original(item) {
    if (known(item.source_site) && typeof item.source_url === 'string') {
      try {
        const u = new URL(item.source_url);
        if (u.origin === 'https://civitai.' + item.source_site && !u.username && !u.password && !u.hash &&
            /^\/(images|models)\/\d+(?:\/[\w-]+)?\/?$/.test(u.pathname) && (!u.search || /^\?modelVersionId=\d+$/.test(u.search))) {
          const link = el('a','查看原站 ↗'); link.href = u.href; link.target = '_blank'; link.rel = 'noopener noreferrer'; return link;
        }
      } catch { /* do not expose untrusted URLs */ }
    }
    return el('span','原站链接不可用','muted');
  }
  function media(item) {
    const box = el('span',null,'media');
    if (!item.preview_ticket || expired(item.expires_at)) { box.textContent = '预览不可用 · 点击查看详情'; return box; }
    const img = el('img'); img.alt = text(item.title) || '作品预览'; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
    img.onerror = () => box.replaceChildren(el('span','预览加载失败或票据已过期'));
    img.src = base + 'preview?ticket=' + encodeURIComponent(item.preview_ticket);
    box.append(img); return box;
  }
  function tile(item, models) {
    const card = el('article',null,'tile');
    if (models) {
      if (item.preview_ticket) card.append(media(item));
      card.append(el('h3',text(item.name) || `模型 #${item.id}`,'title'),el('span',text(item.type),'caption'));
      const versions = el('div',null,'versions');
      for (const v of list(item.versions)) {
        const row = el('div',null,'result');
        row.append(el('strong',v.name || `版本 #${v.version_id}`),el('p',text(v.base_model) || '基础模型未知','muted'));
        const words = list(v.words).map(text).filter(Boolean);
        if (words.length) row.append(el('p',`触发词：${words.join(' · ')}`,'muted'));
        const b = button('按此版本筛图',() => {
          $('modelId').value = text(item.model_id ?? item.id); $('versionId').value = text(v.version_id);
          $('query').value = ''; $('searchForm').querySelector('details').open = true;
          return search(false);
        });
        b.disabled = !positiveId(v.version_id) || !positiveId(item.model_id ?? item.id);
        row.append(b); versions.append(row);
      }
      if (!versions.childElementCount) versions.append(el('p','暂无可用版本','muted'));
      card.append(versions);
    } else {
      const pick = button('', () => { lastPick = pick; return openDetail(item); });
      pick.className = 'pick';
      pick.append(media(item),el('span',text(item.title) || `#${text(item.id)}`,'title'),
        el('span', text(item.creator) || '作者未提供', 'caption'));
      card.append(pick);
    }
    const footer = el('div',null,'row'); footer.append(el('span',site(item.source_site),'muted'),original(item));
    card.append(footer); return card;
  }
  function positiveId(x) { return /^[1-9]\d*$/.test(text(x)) && Number.isSafeInteger(Number(x)); }
  function more(data, body) {
    const filters = {...body}; delete filters.page; delete filters.cursor;
    if (text(data.next_cursor)) return {...filters,cursor:data.next_cursor};
    if (positiveId(data.next_page)) return {...filters,page:Number(data.next_page)};
    return null;
  }
  async function search(models, previous) {
    const type = value('modelType'), allow_mirror = $('allowMirror')?.checked === true;
    const body = previous ? {...previous,allow_mirror} : {q:value('query'),page:1,allow_mirror};
    if (!previous && models) body.types = type ? [type] : [];
    if (!previous && !models) {
      Object.assign(body,{username:value('username'),sort:value('sort'),period:value('period'),has_prompt:$('hasPrompt').checked});
      for (const [id,key] of [['modelId','model_id'],['versionId','version_id']]) {
        if (!value(id)) continue;
        if (!positiveId(value(id))) return note('searchNote','模型和版本 ID 必须是正整数。','warn');
        body[key] = Number(value(id));
      }
    }
    const version = ++searchVersion; closeDetail(); nextSearch = null;
    $('next').hidden = true; $('empty').hidden = true; $('cards').replaceChildren();
    $('resultTitle').textContent = models ? '模型候选' : '作品'; $('resultSource').textContent = '';
    $('searchImages').disabled = $('searchModels').disabled = true; note('searchNote','正在查询…');
    try {
      const data = await request(models ? 'models' : 'images',body);
      if (version !== searchVersion) return;
      const items = list(data.items);
      const origin = items[0]?.source_site || data.source || data.site;
      if (!body.allow_mirror && (origin === 'red' || items.some(x=>x.source_site === 'red'))) {
        note('searchNote','镜像搜索未开启，已阻断镜像结果。','warn'); return;
      }
      $('resultSource').textContent = site(origin) + ` · ${items.length} 项`;
      for (const item of items) $('cards').append(tile(item,models));
      const empty = !models && body.has_prompt
        ? '本页没有符合“仅含提示词”的图片。站点可能未公开作品参数。可翻页、验证账号后再试，或取消此筛选。验证账号后也不一定能看到参数。'
        : '本页没有匹配结果，请调整筛选条件或翻页。';
      note('searchNote',items.length ? '' : empty);
      const next = more(data,body);
      nextSearch = next && {models,body:next}; $('next').hidden = !nextSearch;
    } catch (err) { if (version === searchVersion) note('searchNote',err.message,'error'); }
    finally { if (version === searchVersion) $('searchImages').disabled = $('searchModels').disabled = false; }
  }
  $('searchForm').onsubmit = e => { e.preventDefault(); return search(false); };
  $('searchModels').onclick = () => search(true);
  $('next').onclick = () => nextSearch && search(nextSearch.models,nextSearch.body);
  $('allowMirror').onchange = () => {
    ++searchVersion; nextSearch = null; $('next').hidden = true;
    $('searchImages').disabled = $('searchModels').disabled = false;
    note('searchNote','来源偏好已变更，下次搜索生效。');
  };
  function promptBox(label, content) {
    const section = el('div',null,'prompt'), row = el('div',null,'row'), pre = el('pre',text(content) || '未提供');
    row.append(el('h3',label));
    if (text(content)) row.append(button('复制',async e => {
      const btn = e.currentTarget;
      try { await navigator.clipboard.writeText(content); btn.textContent = '已复制'; }
      catch { const r = document.createRange(); r.selectNodeContents(pre); const s = window.getSelection(); s.removeAllRanges(); s.addRange(r); btn.textContent = '已选中，请手动复制'; }
    }));
    section.append(row,pre); return section;
  }
  function warnings(items) { return list(items).map(text).filter(Boolean).join('；'); }
  function closeDetail() {
    ++detailVersion; $('quickPreview').disabled = true; $('mode').value = 'prompt'; selected = null; invalidate();
    $('workspace').classList.remove('inspecting'); $('detail').hidden = $('detailBody').hidden = true;
    for (const id of ['artwork','metadata','libraries','credit']) $(id).replaceChildren();
    for (const id of ['archiveNote','detailNote']) note(id);
    for (const id of ['slug','tags']) $(id).value = '';
    $('archive').hidden = true; $('contribute').disabled = false;
  }
  $('closeDetail').onclick = () => { closeDetail(); lastPick?.focus(); };
  async function openDetail(item) {
    closeDetail(); const version = detailVersion;
    $('workspace').classList.add('inspecting'); $('detail').hidden = false; $('detail').focus(); $('detail').scrollTop = 0;
    note('detailNote','正在读取作品信息…');
    try {
      const data = await request('image',{id:item.id,source:item.source,image_ticket:item.image_ticket});
      if (version !== detailVersion) return;
      const image = data.image || data;
      selected = {image, ticket:data.image_ticket || image.image_ticket};
      $('detailBody').hidden = false; $('artwork').append(media(image));
      $('credit').append(el('span',site(image.source_site),'badge'),original(image));
      const m = image.model || {}, s = image.sampler || {};
      $('metadata').append(el('h3',text(image.title) || `作品 #${image.id}`),
        info([['作者',image.creator],['创建时间',image.created_at],['尺寸',list(image.size).join(' × ')],['模型候选',m.name || '未知'],
          ['基础模型',m.base_model],['模型 ID',m.model_id],['版本 ID',m.version_id],['种子',s.seed_text],['步数',s.steps],['CFG',s.cfg],['采样器',s.sampler_name || s.sampler],['调度器',s.scheduler]]),
        promptBox('正向提示词',image.positive),promptBox('负向提示词',image.negative));
      for (const group of list(image.groups)) for (const l of list(group.loras)) {
        $('metadata').append(el('p',`LoRA · ${l.name} · Model ${l.model_weight ?? '未知'} / CLIP ${l.clip_weight ?? '未知'}${l.active === false ? ' · 停用' : ''}`,'muted'));
      }
      const blocked = !selected.ticket || !known(image.source_site) || expired(image.expires_at);
      $('quickPreview').disabled = $('preview').disabled = $('loadLibraries').disabled = blocked;
      note('detailNote',blocked ? '来源或票据无效，已阻断生成与入库。' : warnings(image.warnings),'warn');
      $('detail').scrollIntoView({block:'start'});
      loadWorkflows();
    } catch (err) { if (version === detailVersion) note('detailNote',err.message,'error'); }
  }
  function invalidate() {
    ++planVersion; preview = null; $('plan').replaceChildren(); $('submitJob').disabled = true;
    note('generateNote','尚未排队 · 修改选项后需重新预览');
  }
  async function loadWorkflows() {
    invalidate(); const version = detailVersion, select = $('workflow');
    select.replaceChildren(new Option('请选择工作流',''));
    try {
      const data = await request('workflows'); if (version !== detailVersion) return;
      for (const w of list(data.workflows)) select.add(new Option(w.name || w.id,w.id));
      if (select.options.length === 2) {
        select.value = select.options[1].value;
        note('generateNote','已选中唯一可用的工作流，请预览核对。尚未排队。');
      } else if (select.options.length < 2) note('generateNote','没有可用工作流，尚未排队。','warn');
    } catch (err) { if (version === detailVersion) note('generateNote',`${err.message} · 尚未排队`,'error'); }
  }
  $('mode').onchange = invalidate; $('workflow').onchange = invalidate; $('loadWorkflows').onclick = loadWorkflows;
  $('quickPreview').onclick = () => {
    if (!selected || $('preview').disabled) return;
    $('workflow').scrollIntoView({block:'center'});
    if (value('workflow')) return $('preview').onclick();
    note('generateNote','请先选择工作流，再预览参数。尚未排队。','warn');
  };
  $('preview').onclick = async () => {
    invalidate(); const version = planVersion, workflow = value('workflow'), mode = value('mode');
    if (!['prompt','full'].includes(mode)) return note('generateNote','生成模式无效，尚未排队。','error');
    if (!selected?.ticket || !workflow) return note('generateNote','请先选择工作流，尚未排队。','warn');
    note('generateNote','正在预览 · 尚未排队');
    try {
      const p = await request('generate/preview',{image_ticket:selected.ticket,workflow,options:{mode}});
      if (version !== planVersion) return;
      if (p.submitted !== false || !p.preview_id || p.workflow !== workflow || !p.effective_params || expired(p.expires_at)) {
        note('generateNote','预览无效或已过期，已阻断确认。','warn'); return;
      }
      if (!Object.keys(p.effective_params).length) return note('generateNote',errors.mapping_missing,'error');
      $('plan').append(el('h3',`实际参数 · ${workflow}`),el('pre',JSON.stringify(p.effective_params,null,2)));
      $('plan').scrollIntoView({block:'center'});
      preview = {...p,mode}; $('submitJob').disabled = false; note('generateNote', ['尚未排队，请核对后确认。',warnings(p.warnings)].filter(Boolean).join('\n'),'warn');
    } catch (err) { if (version === planVersion) note('generateNote',`${err.message} · 尚未排队`,'error'); }
    finally { if (version === planVersion) $('generateNote').scrollIntoView({block:'nearest'}); }
  };
  $('submitJob').onclick = async () => {
    const p = preview, version = planVersion;
    if (!p || !visible() || page !== 'explore') return;
    if (expired(p.expires_at) || p.workflow !== value('workflow') || p.mode !== value('mode')) { invalidate(); return note('generateNote','预览失效，请重新预览。','warn'); }
    preview = null; $('submitJob').disabled = true; note('generateNote','正在提交…');
    let message = '提交结果未知，请先核对任务中心，不会自动重试。', tone = 'warn';
    try {
      const result = await request('generate/submit',{preview_id:p.preview_id,confirm:true});
      if (result.status === 'queued' && result.prompt_id) { message = `已排队 · ${result.prompt_id}（不代表已出图）`; tone = 'ok'; }
      else if (result.status === 'failed' || result.status === 'blocked') { message = '提交失败或被阻断，请检查任务中心。'; tone = 'error'; }
    } catch (err) { message = err.message + '。' + message; }
    note(version === planVersion ? 'generateNote' : 'notice',message,tone);
    if (version === planVersion) $('generateNote').scrollIntoView({block:'nearest'});
  };

  async function styleSearch(q, offset = 0) {
    const version = ++styleVersion;
    $('styles').replaceChildren(); $('candidates').replaceChildren(); $('nextStyles').hidden = true;
    note('styleNote','正在读取本地画风…');
    try {
      const data = await request('styles',{q,offset,limit:30});
      if (version !== styleVersion) return;
      const rows = list(data.items);
      note('styleNote', rows.length ? '' : '本页没有画风。');
      for (const row of rows) {
        const line = el('div',null,'result');
        const scope = row.scope ?? data.scope;
        const pick = button('查找画风候选', () => styleCandidates(row,scope));
        pick.disabled = !positiveId(row.id) || typeof scope !== 'string' || !scope;
        line.append(el('strong',text(row.name) || `画风 #${row.id}`),pick);
        $('styles').append(line);
      }
      if (Number.isSafeInteger(data.next_offset) && data.next_offset > offset) {
        $('nextStyles').hidden = false;
        $('nextStyles').onclick = () => styleSearch(q,data.next_offset);
      }
    } catch (err) { if (version === styleVersion) note('styleNote',err.message,'error'); }
  }
  async function styleCandidates(row,scope) {
    const version = ++styleVersion;
    const box = $('candidates'); box.replaceChildren(); note('styleNote','正在读取候选…');
    try {
      const data = await request('style_candidates',{asset_id:row.id,scope});
      if (version !== styleVersion) return;
      for (const item of list(data.items)) {
        const name = text(item.name).trim();
        if (!name) continue;
        const line = el('div',null,'result');
        line.append(el('span',`${item.type === 'lora' ? 'LoRA' : '画风'} · ${name}`),button('按名称查模型',() => {
          show('explore'); $('query').value = name; $('modelType').value = item.type === 'lora' ? 'LORA' : '';
          return search(true);
        }));
        box.append(line);
      }
      note('styleNote',box.childElementCount ? `${row.name} · 请选择要检索的名称` : '没有可用候选。');
      if (page === 'styles') $('styleNote').scrollIntoView({block:'nearest'});
    } catch (err) { if (version === styleVersion) note('styleNote',err.message,'error'); }
  }
  $('styleForm').onsubmit = e => { e.preventDefault(); return styleSearch(value('styleQuery')); };
  let libraries = [];
  $('loadLibraries').onclick = async () => {
    const version = detailVersion; $('archive').hidden = true; libraries = []; $('libraries').replaceChildren();
    note('archiveNote','正在读取目标库…');
    try {
      const data = await request('libraries'); if (version !== detailVersion) return;
      for (const lib of list(data.libraries || data.items || data)) {
        if (lib.enabled !== true || !lib.id) continue;
        const {line,box} = choice(lib.name || lib.id); libraries.push({box,id:lib.id}); $('libraries').append(line);
      }
      $('archive').hidden = !libraries.length; note('archiveNote',libraries.length ? '请勾选目标库，尚未写入。' : '没有可用的目标库。');
    } catch (err) { if (version === detailVersion) note('archiveNote',err.message,'error'); }
  };
  $('contribute').onclick = async () => {
    if ($('contribute').disabled || page !== 'explore' || !visible()) return;
    const targets = libraries.filter(x => x.box.checked).map(x => x.id);
    if (!targets.length || !selected?.ticket) return note('archiveNote','请先选择目标库。','warn');
    if (!window.confirm(`确认将本作品的提示词和画风参数写入选中的 ${targets.length} 个库？`)) return;
    const version = detailVersion, fields = {};
    for (const k of ['positive','negative','model','sampler','size','groups']) if (selected.image[k] != null) fields[k] = selected.image[k];
    const body = {image_ticket:selected.ticket,targets,tags:value('tags').split(/[,，]/).map(s=>s.trim()).filter(Boolean),slug:value('slug'),fields,confirm:true};
    $('contribute').disabled = true; note('archiveNote','正在写入…');
    try {
      const r = await request('contribute',body);
      const where = version === detailVersion ? 'archiveNote' : 'notice';
      if (!positiveId(r.id)) return note(where,'未收到资源编号，请先核对资源库，不要重复提交。','warn');
      const saved = r.source_record?.saved === true;
      note(where,`${r.duplicate ? '已存在，复用' : '已入库'} · 资源 #${r.id} · ${saved ? '来源已记录' : '来源记录未保存，请核对，勿重复入库。'}`,saved ? 'ok' : 'warn');
    } catch (err) { note(version === detailVersion ? 'archiveNote' : 'notice',`${err.message} · 写入结果待核对，不会自动重试。`,'warn'); }
  };

  const reasons = {
    state_unknown:'无法确认目标当前状态', already_set:'今日已完成或目标已有此状态',
    transactions_incomplete:'今日交易记录不完整', side_effects_disabled:'插件未开放写入能力',
    identity_unknown:'无法核实账号', identity_changed:'账号已变化', revision_unavailable:'无法核实账号版本',
    scan_changed:'扫描条件已变化', invalid_scan_or_target:'扫描过期或目标不可用',
    invalid_ticket:'运行记录不可用', invalid_or_used_ticket:'票据无效或已使用',
    auth:'官方账号授权失效', timeout:'官方站响应超时', disconnected:'官方站连接中断',
    rate_limit:'官方站请求受限', upstream_error:'官方接口不可用', capability_unavailable:'当前能力不可用',
    unavailable:'当前能力不可用', unsupported:'当前接口不支持此操作', ledger_conflict:'存在历史操作，需对账'
  };
  const kinds = {claim:'每日领取',react:'图片反应',follow:'关注作者'};
  const states = {succeeded:'成功',partial:'部分完成',blocked:'已阻断',expired:'已过期',canceled:'已取消',unknown:'结果未知',
    running:'执行中',confirmed:'已确认',planned:'待执行',failed:'失败',skipped:'已跳过'};
  const terminal = ['succeeded','partial','blocked','expired','canceled','unknown','failed'];
  function reason(b) {
    const code = text(b?.reason || b?.code || b);
    return Object.hasOwn(reasons,code) ? reasons[code] : /[\u3400-\u9fff]/u.test(code) ? code : '该操作当前不可用';
  }
  function manual(lines) {
    $('manual').hidden = !lines.length;
    $('blockedReason').textContent = [...new Set(lines)].join('\n');
  }
  function readTargets() {
    const targets = {}, images = value('targetImages'), authors = value('targetAuthors');
    if (images) {
      const ids = images.split(/[\s,，]+/);
      if (!ids.every(positiveId) || new Set(ids).size !== ids.length) throw new Error('图片 ID 应为不重复的正整数。');
      targets.images = ids.map(Number);
    }
    if (authors) {
      const ids = new Set(), names = new Set();
      targets.authors = authors.split(/\r?\n/).filter(s=>s.trim()).map(line => {
        const m = /^(\d+)[ \t,，]+(.{1,64})$/u.exec(line.trim());
        if (!m || !positiveId(m[1]) || !m[2].trim()) throw new Error('每行填写一个作者的正整数 ID 和用户名。');
        const username = m[2].trim(), id = Number(m[1]);
        if (ids.has(id) || names.has(username.toLowerCase())) throw new Error('作者 ID 或用户名重复。');
        ids.add(id); names.add(username.toLowerCase()); return {id,username};
      });
    }
    if (list(targets.images).length + list(targets.authors).length > 64) throw new Error('每次最多指定 64 个目标。');
    return targets;
  }
  function selectedTasks() { return choices.filter(x => !x.box.disabled && x.box.checked); }
  function updateBuzz() {
    const n = selectedTasks().length;
    $('execute').textContent = `确认执行（${n}）`;
    $('execute').disabled = buzzBusy || running || !scan || !n;
    $('scan').disabled = $('targets').disabled = buzzBusy || running;
    $('cancelBuzz').disabled = !ticket || !running || cancelSent;
    $('checkBuzz').disabled = buzzBusy; $('runId').readOnly = running || buzzBusy;
    $('reconcileBuzz').disabled = buzzBusy || running;
  }
  function invalidateScan() {
    scan = null; choices = []; $('tasks').replaceChildren(); $('rewards').replaceChildren(); manual([]);
    updateBuzz();
  }
  function resetBuzz() {
    ++buzzVersion; ticket = run = ''; running = buzzBusy = cancelSent = false;
    $('runId').value = $('targetImages').value = $('targetAuthors').value = '';
    $('receipt').replaceChildren(); invalidateScan(); note('buzzNote','请重新扫描。');
  }
  $('targetImages').oninput = $('targetAuthors').oninput = () => {
    if (!buzzBusy && !running && scan) { invalidateScan(); note('buzzNote','目标已修改，请重新扫描。'); }
  };
  function renderScan(data) {
    const rewards = data.rewards || {}, rows = [['Blue Buzz 余额',text(data.balance_blue) || '未知']];
    for (const [key,amount] of Object.entries(rewards.by_action || {})) {
      rows.push([Object.hasOwn(kinds,key) ? kinds[key] : key, text(amount) || '未知']);
    }
    $('rewards').replaceChildren(info(rows));
    const tasks = list(data.tasks), ids = new Set(), blocked = list(data.blocked);
    const issues = blocked.map(reason);
    if (rewards.complete === false) issues.push(reasons.transactions_incomplete);
    const valid = data.scan_id && data.status !== 'blocked' && data.account_revision === account?.revision && !expired(data.expires_at);
    if (!valid && !issues.length) issues.push('扫描不可用、已过期或账号发生变化，请核对。');
    scan = valid ? data : null;
    for (const task of tasks) {
      const kind = task.type || task.kind, title = task.label || kinds[kind] || '未命名操作';
      const denied = task.blocked || blocked.find(b => b?.action_id === task.action_id);
      const disabled = !valid || !task.action_id || ids.has(task.action_id) || task.doable !== true || !!denied || data.capabilities?.[kind] === false;
      ids.add(task.action_id);
      const {line,box} = choice(`${title} · ${task.planned_count ?? '数量未知'}`,disabled);
      const row = el('div',null,'task'); row.append(line);
      for (const s of [task.target_summary,task.side_effect]) if (text(s)) row.append(el('p',s,'muted'));
      if (disabled) {
        const why = reason(task.reason || (denied === true ? blocked.find(b=>b?.action_id === task.action_id) : denied));
        row.append(el('p',why,'danger')); issues.push(`${title}：${why}`);
      }
      box.onchange = updateBuzz; choices.push({box,task}); $('tasks').append(row);
    }
    for (const [kind,label] of Object.entries(kinds)) {
      if (data.capabilities?.[kind] === false && !tasks.some(t=>(t.type || t.kind) === kind)) issues.push(`${label}：未提供目标或该能力不可用`);
    }
    if (!choices.some(x=>!x.box.disabled) && !issues.length) issues.push('没有可执行的操作。');
    manual(issues);
    note('buzzNote',`${data.utc_day ? 'UTC ' + text(data.utc_day) + ' · ' : ''}${tasks.length} 项 · ${valid ? '尚未执行，请逐项勾选' : '已阻断，未执行'}`,valid ? '' : 'warn');
  }
  $('scan').onclick = async () => {
    if (buzzBusy || running || page !== 'buzz' || !visible()) return;
    invalidateScan();
    if (!account?.verified || !account.account_id) {
      manual(['需要已验证的官方账号。']); return note('buzzNote','请在账号设置中验证官方 Key。','warn');
    }
    const version = ++buzzVersion; buzzBusy = true; updateBuzz(); note('buzzNote','只读扫描中…');
    try {
      const targets = readTargets();
      const data = await request('buzz/scan',{account_id:account.account_id,host:'com',targets});
      if (version === buzzVersion) renderScan(data);
    } catch (err) {
      if (version === buzzVersion) { note('buzzNote',err.message,'error'); manual(['扫描未完成，未发起执行。']); }
    } finally { if (version === buzzVersion) { buzzBusy = false; updateBuzz(); } }
  };
  function receipt(data) {
    if (data.run_id && text(data.run_id) !== run) throw new Error('运行 ID 不一致，请重新对账。');
    const rows = list(data.tasks), status = data.status || (data.unknown === true ? 'unknown' : '');
    $('receipt').replaceChildren();
    for (const t of rows) {
      const title = t.label || t.type || t.action_id;
      $('receipt').append(el('p',`${title} · ${states[t.status] || '状态未知'}${t.reason ? ' · ' + reason(t.reason) : ''}`,'result'));
    }
    running = !terminal.includes(status);
    if (!running) ticket = '';
    const uncertain = status === 'unknown' || data.unknown === true || list(data.unknown).length || rows.some(t=>t.status === 'unknown');
    if (status === 'blocked') manual(list(data.blocked).length ? data.blocked.map(reason) : ['执行被阻断，请核对官方账号与能力。']);
    const label = states[status] || '状态待核实';
    note('buzzNote',`运行状态：${label}${uncertain || !status ? ' · 请查询状态对账，切勿重复执行。' : ''}`,status === 'succeeded' && !uncertain ? 'ok' : 'warn');
  }
  const validRun = id => typeof id === 'string' && /^[\w.-]{1,160}$/.test(id);
  $('execute').onclick = async () => {
    const picked = selectedTasks(), plan = scan;
    if (!plan || !picked.length || buzzBusy || running || !visible() || page !== 'buzz') return;
    if (expired(plan.expires_at) || plan.account_revision !== account?.revision) {
      invalidateScan(); return note('buzzNote','扫描已过期或账号已变化，请重新扫描。','warn');
    }
    if (!window.confirm('确认执行以下操作？\n' + picked.map(({task:t}) => [t.label || t.type,t.planned_count,t.target_summary,t.side_effect].map(text).filter(Boolean).join(' · ')).join('\n'))) return;
    const actions = picked.map(({task})=>({action_id:task.action_id,checked:true}));
    const version = ++buzzVersion;
    buzzBusy = true; scan = null; choices.forEach(x => x.box.disabled = true); updateBuzz();
    ticket = ''; cancelSent = false; note('buzzNote','正在确认所选操作…');
    try {
      const ack = await request('buzz/confirm',{scan_id:plan.scan_id,actions,confirm:true});
      if (version !== buzzVersion) return;
      const confirmed = list(ack.tasks);
      if (!ack.ticket || !validRun(ack.run_id) || ack.ticket === ack.run_id || expired(ack.expires_at) || !visible() || page !== 'buzz' ||
          plan.account_revision !== account?.revision || (ack.status && ack.status !== 'confirmed') ||
          confirmed.length !== actions.length || !picked.every(({task}) => confirmed.some(t =>
            t.action_id === task.action_id && !t.blocked && t.doable !== false &&
            ['type','planned_count','target_summary','side_effect'].every(k => t[k] == null || t[k] === task[k])))) {
        manual(list(ack.blocked).map(reason));
        note('buzzNote','确认信息已变化，已阻断执行，请重新扫描。','warn'); return;
      }
      ticket = ack.ticket; run = ack.run_id; $('runId').value = run; $('receipt').replaceChildren();
      running = true; updateBuzz(); note('buzzNote','执行中，可请求取消。');
      const result = await request('buzz/execute',{ticket});
      if (version === buzzVersion && running) receipt(result);
    } catch (err) {
      if (version === buzzVersion && (running || !cancelSent)) note('buzzNote',`${err.message} · ${ticket ? '执行结果未知，请对账，不会重试。' : '尚未发起执行，请重新扫描。'}`,'warn');
    } finally { if (version === buzzVersion) { buzzBusy = false; updateBuzz(); } }
  };
  $('cancelBuzz').onclick = async () => {
    if (!running || !ticket || cancelSent || !visible() || !window.confirm('请求取消剩余任务？已执行的操作不会撤销。')) return;
    const version = buzzVersion;
    cancelSent = true; updateBuzz();
    try {
      const result = await request('buzz/cancel',{ticket});
      if (version !== buzzVersion || !running) return;
      if (terminal.includes(result.status)) receipt(result);
      else note('buzzNote','已发送取消请求，请对账确认最终状态。','warn');
    } catch (err) { if (version === buzzVersion && running) note('buzzNote',`${err.message} · 取消结果未知，请对账。`,'warn'); }
    finally { updateBuzz(); }
  };
  $('reconcileBuzz').onclick = async () => {
    if (buzzBusy || running || !visible() || page !== 'buzz') return;
    if (!account?.verified || !account.account_id) return note('buzzNote','需要已验证的官方账号。','warn');
    let targets;
    try { targets = readTargets(); }
    catch (err) { return note('buzzNote',err.message,'warn'); }
    if (!window.confirm('用只读查询核对陈旧账本记录？只更新本地账本状态，绝不重发任何社交操作。')) return;
    const version = ++buzzVersion;
    buzzBusy = true; updateBuzz(); note('buzzNote','正在只读核对陈旧账本记录…');
    try {
      const data = await request('buzz/reconcile',{account_id:account.account_id,host:'com',targets});
      if (version !== buzzVersion) return;
      const remaining = Number(data.remaining || 0), updated = Number(data.updated || 0), checked = Number(data.checked || 0);
      note('buzzNote',`核对完成：检查 ${checked} 项，更新 ${updated} 项，剩余 ${remaining} 项待核实。`, remaining ? 'warn' : 'ok');
    } catch (err) {
      if (version === buzzVersion) note('buzzNote',`${err.message} · 账本未改动，请核对后重试。`,'warn');
    } finally { if (version === buzzVersion) { buzzBusy = false; updateBuzz(); } }
  };
  $('checkBuzz').onclick = async () => {
    if (buzzBusy) return;
    const id = value('runId');
    if (!validRun(id) || (running && run && id !== run)) return note('buzzNote','请填写本次运行 ID。','warn');
    invalidateScan(); const version = ++buzzVersion;
    if (id !== run) ticket = '';
    run = id; buzzBusy = true; updateBuzz();
    try {
      const result = await request('buzz/status?run_id=' + encodeURIComponent(id));
      if (version === buzzVersion) receipt(result);
    } catch (err) { if (version === buzzVersion) note('buzzNote',`${err.message} · 状态未知，不会自动重试。`,'warn'); }
    finally { if (version === buzzVersion) { buzzBusy = false; updateBuzz(); } }
  };
  refreshAccount();
})();
