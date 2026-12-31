/* Shared browser / offline test logic. No network or storage on import. */
(function (root) {
  'use strict';
  const PAGE_SIZE = 40;
  const MAX_FILE = 4 * 1024 ** 3;
  const CHUNK = 2 * 1024 ** 2;
  const MAX_STACK = 100;
  const routes = new Set(('status records list edit scan job preview begin chunk finish enrich install cancel sync manager nodes send-node search link styles style bind resolve').split(' '));
  const slow = new Set(['scan', 'sync', 'finish', 'install', 'search', 'manager', 'link', 'enrich', 'nodes', 'send-node']);
  const sha = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  const array = value => Array.isArray(value) ? value : [];
  const clean = (s, n) => typeof s === 'string' && s.length > 0 && s.length <= n && !/[\x00-\x1f\x7f]/.test(s);
  const failure = (message, code = 'bad_param') => Object.assign(new Error(message), {code});
  function check(condition, message) { if (!condition) throw failure(message); }
  function remoteError(error, fallback) {
    const message = typeof error === 'string' ? error : error?.message;
    return failure(clean(message, 500) ? message : fallback, error?.code || 'error');
  }

  function relative(s) {
    return clean(s, 1024) && s.split('/').every(part => part && part.length <= 255 &&
      !/[\\:*?"<>|]|[ .]$/.test(part) && !/^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)/i.test(part));
  }
  function modelFile(name) {
    return relative(name) && !name.includes('/') && /.+\.safetensors$/i.test(name);
  }
  function managerUrl(raw, origin) {
    // Test the literal authority before URL can normalise host aliases or dot segments.
    if (!clean(raw, 128) || !/^http:\/\/(?:127(?:\.\d{1,3}){3}|\[::1\]):[1-9]\d{0,4}\/loras$/.test(raw)) return '';
    try {
      const url = new URL(raw), self = new URL(origin);
      if (url.href !== raw || url.origin === self.origin || url.port === self.port) return '';
      return url.href;
    } catch { return ''; }
  }
  function https(raw) {
    if (!clean(raw, 2048) || !/^https:\/\/[^/\\\s?#]+(?:[/?#]|$)/i.test(raw) || /[\\\s]/.test(raw)) return '';
    try {
      const u = new URL(raw);
      if (u.username || u.password || raw.split('/')[2].includes('@')) return '';
      for (const key of u.searchParams.keys()) {
        if (/^(?:access_token|token|api[-_]?key|auth|authorization|password|signature|x-amz-signature)$/i.test(key)) return '';
      }
      return u.href;
    } catch { return ''; }
  }
  function searchUrl(template, query) {
    const parts = String(template).split('{q}');
    check(parts.length === 2 && /^https:\/\/[^/?#]+[/?][^#]*$/i.test(parts[0]) && !/[{}]/.test(parts.join('')),
      '请在 HTTPS 地址的路径或查询中放置唯一的 {q}');
    check(clean(query, 160) && query.trim(), '请输入检索词');
    const raw = parts.join(encodeURIComponent(query));
    check(https(raw), '模板需为不含凭据的 HTTPS 地址');
    return raw;
  }
  function previewUrl(image) {
    return typeof image === 'string' && image.length <= 3 * 1024 ** 2 &&
      /^data:image\/(?:webp|png|jpeg);base64,[A-Za-z0-9+/]+={0,2}$/i.test(image) ? image : '';
  }
  function profile(row) {
    const source = array(row.sources).find(s => s.provider === 'civitai' && s.matched_by === 'sha256');
    const owner = source || (row.model_id ? row : row.manager);
    const label = row.model_name || source?.title || row.manager?.name || row.name || row.rel || '未命名模型';
    const base = [row.base_model, source?.base_model, row.manager?.base_model].find(
      name => name && !/^(unknown|other)$/i.test(name)) || '';
    const words = [...new Set([...array(row.words), ...array(row.manager?.words), ...array(source?.words)])];
    const valid = id => Number.isSafeInteger(id) && id > 0;
    const url = valid(owner?.model_id) ? 'https://civitai.com/models/' + owner.model_id +
      (valid(owner.version_id) ? '?modelVersionId=' + owner.version_id : '') : '';
    return {label, base, words, url};
  }
  function modelBrief(row) {
    const {label, base, words, url} = profile(row);
    return JSON.stringify({name:label, rel:row.rel, sha256:row.id, base_model:base, trigger_words:words,
      tags:[...new Set([...array(row.tags), ...array(row.sidecar_tags), ...array(row.manager?.tags)])],
      civitai:url}, null, 2);
  }
  function listQuery(filters = {}, offset = 0, limit = PAGE_SIZE) {
    const {q = '', category = '', favorite = false, duplicates = false, missing = false, mode = 'auto'} = filters;
    check(['auto', 'local', 'manager'].includes(mode) && Number.isSafeInteger(offset) && offset >= 0 &&
      Number.isInteger(limit) && limit >= 1 && limit <= 100, '清单参数无效');
    return {q: q.trim(), category, favorite, duplicates, missing, offset, limit, mode};
  }
  function weights(row) {
    const {strength, clipStrength, active} = row;
    check(Number.isFinite(strength) && Number.isFinite(clipStrength) && typeof active === 'boolean', '请填写有效的 Model 和 CLIP 权重');
    return {strength, clipStrength, active};
  }
  function localItem(row) {
    check(row && sha(row.id) && !row.missing && relative(row.rel), '失联或未识别的模型不能加入组合');
    return {id: row.id, name: row.rel, strength: 1, clipStrength: 1, active: true};
  }
  function fromGroup(group) {
    const items = array(group?.items);
    check(items.length && items.length <= MAX_STACK, '请选择有效的画风分组');
    return items.map(item => {
      check(item && !item.error && sha(item.id) && relative(item.rel), '请先完成整组模型的映射');
      const strength = item.model_weight ?? 1;
      return {id: item.id, name: item.rel, ...weights({strength, clipStrength: item.clip_weight ?? strength, active: item.active ?? true})};
    });
  }
  function stackPayload(rows) {
    check(Array.isArray(rows) && rows.length && rows.length <= MAX_STACK, `组合应包含 1–${MAX_STACK} 个模型`);
    return rows.map(item => {
      check(sha(item?.id) && relative(item.name), '模型标识或相对名称无效');
      return {id: item.id, ...weights(item)};
    });
  }
  function resolveResult(result, sent) {
    const items = array(result?.items);
    check(items.length === sent.length && items.length > 0, '解析未返回完整组合，请重新核对');
    return items.map((row, index) => {
      check(relative(row?.name), '工作流相对名称无效');
      const values = weights(row);
      check(Object.keys(values).every(k => values[k] === sent[index][k]), '解析返回的权重或启用状态有变化');
      return {name: row.name, ...values};
    });
  }
  function exportStack(rows) {
    return JSON.stringify({version: 1, items: stackPayload(rows).map((row, i) => ({...row, name: rows[i].name}))}, null, 2);
  }
  function managerAction(manager, action, row) {
    check(manager?.ready === true && manager.snapshot, '请先同步管理器清单');
    const body = {action, snapshot: manager.snapshot, confirm: true};
    if (action === 'scan') return body;
    check(['favorite', 'relink'].includes(action) && row?.manager && sha(row.id) && !row.missing &&
      (!row.manager.id || row.manager.id === row.id), '需要本地已匹配的管理器模型');
    body.id = row.id;
    if (action === 'favorite') {
      check(typeof row.favorite === 'boolean', '请先保存本地收藏状态');
      body.favorite = row.favorite;
    } else {
      check(array(row.sources).some(s => s.provider === 'civitai' && Number(s.model_id) > 0 && Number(s.version_id) > 0 &&
        /^(?:sha256|sha-256|hash|civitai_sha256|file_sha256)$/i.test(s.matched_by)), '需要已按 SHA-256 核对的 Civitai 版本');
    }
    return body;
  }

  function client(fetcher, {timeout = 15000, interval = 450, budget = 10 * 60 * 1000} = {}) {
    async function call(route, body = {}) {
      check(routes.has(route), '未知接口');
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeout);
      const options = {credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal,
        method: 'GET', headers: {Accept: 'application/json'}};
      if (route !== 'status') {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
      try {
        const response = await fetcher('/api/lora_hub/' + route, options);
        const data = await response.json();
        if (!response.ok || data?.ok !== true) throw remoteError(data?.error, '请求失败，请检查本机管理员登录状态');
        return data.data;
      } catch (e) {
        if (controller.signal.aborted) throw failure('请求超时，结果未确认，请刷新核实', 'timeout');
        if (e?.code && typeof e.code === 'string') throw e;
        throw failure('连接中断或响应无效，结果未确认，请刷新核实', 'network');
      } finally { clearTimeout(timer); }
    }
    async function run(route, body = {}, signal) {
      check(slow.has(route), '未知任务');
      const deadline = Date.now() + budget;
      const active = () => {
        if (signal?.aborted) throw failure('已停止等待', 'cancelled');
        if (Date.now() >= deadline) throw failure('任务未在时限内返回，请刷新核实，不会自动重试', 'timeout');
      };
      active();
      const {job} = await call(route, body);
      check(clean(job, 256), '缺少任务编号，结果未知');
      let delay = interval;
      for (;;) {
        active();
        const data = await call('job', {job});
        active();
        if (data?.state === 'done') return data.result;
        if (data?.state === 'error') throw remoteError(data.error, '任务失败');
        check(data?.state === 'running', '任务状态未知，请刷新核实');
        await new Promise(done => setTimeout(done, delay));
        delay = Math.min(delay * 1.4, 1800);
      }
    }
    return {call, run};
  }

  function validateFile(file) {
    check(modelFile(file?.name) && Number.isSafeInteger(file.size) && file.size > 0 && file.size <= MAX_FILE,
      '请选择一个非空且不超过 4 GiB 的 .safetensors 文件');
  }
  function base64(bytes) {
    let binary = '';
    for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
    return btoa(binary);
  }
  async function stageFile(api, file, session, progress) {
    validateFile(file);
    const {name, size} = file;
    const {signal} = session.controller;
    function active() { if (signal.aborted) throw failure('已停止上传', 'cancelled'); }
    active();
    const {upload} = await api.call('begin', {name, size});
    check(clean(upload, 256), '暂存凭据无效');
    session.upload = upload;
    for (let offset = 0; offset < size; offset += CHUNK) {
      active();
      const end = Math.min(offset + CHUNK, size);
      const bytes = new Uint8Array(await file.slice(offset, end).arrayBuffer());
      active();
      check(bytes.length === end - offset, '文件读取不完整');
      await api.call('chunk', {upload, offset, data: base64(bytes)});
      progress(end, size);
    }
    active();
    const result = await api.run('finish', {upload}, signal);
    active();
    check(sha(result?.id) && result.size === size && typeof result.duplicate === 'boolean', '校验结果不完整，不能安装');
    return result;
  }

  // One outstanding handoff. Only the host issues the workflow-bound nonce.
  function bridge(win, timeout = 8000) {
    let active = false;
    const used = new Set();
    return async function send(api, rows, mode, signal) {
      const parent = win.parent, origin = win.location.origin;
      check(parent && parent !== win && origin !== 'null', '请在工作台内打开面板');
      check(!active && ['append', 'replace'].includes(mode), '另一次回填尚未结束或模式无效');
      const sent = stackPayload(rows);
      active = true;
      try {
        const result = await api.call('resolve', {items: sent});
        const items = resolveResult(result, sent);
        check(!signal?.aborted, '已取消发送');
        await new Promise((resolve, reject) => {
          let phase = 'ready';
          const timer = setTimeout(() => finish(failure(phase === 'ready' ? '工作台未响应，已取消发送' : '未收到回执，请在创作台核实', 'timeout')), timeout);
          function finish(error) {
            clearTimeout(timer);
            win.removeEventListener('message', receive);
            signal?.removeEventListener('abort', cancel);
            if (error) reject(error); else resolve();
          }
          function cancel() { finish(failure('已停止等待，请核对工作台草稿', 'cancelled')); }
          function receive(event) {
            if (event.source !== parent || event.origin !== origin) return;
            const d = event.data;
            if (phase === 'ready' && d?.type === 'bridge.lora.ready') {
              if (d.error) return finish(remoteError(d.error, '当前工作流不支持 LoRA'));
              if (!clean(d.nonce, 256) || !clean(d.workflow, 100) || used.has(d.nonce)) return;
              used.add(d.nonce);
              if (used.size > 256) used.delete(used.values().next().value);
              phase = 'result';
              try { parent.postMessage({type: 'bridge.lora', nonce: d.nonce, workflow: d.workflow, items, mode}, origin); }
              catch { finish(failure('工作台连接已断开')); }
            } else if (phase === 'result' && d?.type === 'bridge.lora.result') {
              finish(d.ok === true ? null : remoteError(d.error, '回填未完成，请核对工作流'));
            }
          }
          win.addEventListener('message', receive);
          signal?.addEventListener('abort', cancel, {once: true});
          try { parent.postMessage({type: 'bridge.lora.request'}, origin); }
          catch { finish(failure('工作台未连接')); }
        });
      } finally { active = false; }
    };
  }

  const stem=name=>name.split('/').pop().replace(/\.safetensors$/i,'').toLowerCase();
  function variant(target,loras){
    const expected=target.map(x=>[x.name.split('/').pop().toLowerCase(),x.strength,x.clipStrength]);
    const actual=loras.map(x=>[x.name.toLowerCase(),x.model_weight,x.clip_weight]);
    const ordered=actual.every(([name],i)=>name===expected[i][0]);
    const weights=rows=>JSON.stringify(rows.map(row=>JSON.stringify(row)).sort());
    const order=ordered?'同序':'顺序变体';
    if(actual.some(([,model,clip])=>!Number.isFinite(model)||!Number.isFinite(clip)))return order+' · 权重不全';
    if(weights(actual)!==weights(expected))return order+' · 权重变体';
    return ordered&&JSON.stringify(actual)===JSON.stringify(expected)?'同序同权重':'顺序变体 · 同权重';
  }

  function lensConflicts(rows) {
    const seen=new Map(), conflicts=new Set();
    for(const row of rows){
      const key=stem(row.name), old=seen.get(key);
      if(old&&(old.name!==row.name||(old.hash&&row.hash&&old.hash!==row.hash)))conflicts.add(key);
      if(!old||row.hash)seen.set(key,row);
    }
    return conflicts;
  }
  async function lensFile(file,scan){
    const rows=[];
    function add(raw,model,clip,hash,words){
      if(typeof raw!=='string'||!relative(raw.replaceAll('\\','/')))return;
      check(rows.length<256,'单文件候选过多');
      const name=raw.replaceAll('\\','/');
      const row={name,origin:file.name};
      if(Number.isFinite(model))row.model=model;
      if(Number.isFinite(clip))row.clip=clip;
      if(typeof hash==='string'&&sha(hash.toLowerCase()))row.hash=hash.toLowerCase();
      if(Array.isArray(words))row.words=words.filter(x=>clean(x,128)).slice(0,20);
      rows.push(row);
    }
    function tags(text){
      for(const m of text.matchAll(/<lora:([^:<>\r\n]{1,512}):([-+.\d]+)(?::([-+.\d]+))?>/gi))
        add(m[1],Number(m[2]),Number(m[3]??m[2]));
    }
    function read(x,key='',depth=0){
      check(depth<40,'资料嵌套过深');
      if(typeof x==='string')return tags(x);
      if(!x||typeof x!=='object')return;
      if(Array.isArray(x)){
        for(const child of x)read(child,key,depth+1);
        return;
      }
      if(x.lora_name)add(x.lora_name,x.strength_model,x.strength_clip);
      if(/lora/i.test(x.type)&&Array.isArray(x.widgets_values)){
        const [name,model,clip]=x.widgets_values;
        add(name,model,clip);
      }
      if(x.name&&(['loras','items','__value__','lora_stack'].includes(key)||x.model_weight!=null||x.strength!=null))
        add(x.name,x.model_weight??x.strength,x.clip_weight??x.clipStrength,x.id);
      if(key==='files'&&/\.safetensors$/i.test(x.name))add(x.name,null,null,x.hashes?.SHA256);
      if(x.file_name||x.filename||Array.isArray(x.trainedWords))
        add(x.file_name||x.filename||x.model?.name||x.name,null,null,x.sha256,x.trainedWords);
      for(const [field,child] of Object.entries(x))read(child,field,depth+1);
    }
    if(/\.(png|jpe?g|webp)$/i.test(file.name)){
      check(file.size<=11*1024**2,'图片超过 11 MiB');
      const data_b64=base64(new Uint8Array(await file.arrayBuffer()));
      const data=await scan({temporary:true,name:file.name,data_b64});
      read(data.groups?.length?data.groups:data.loras,'loras');
    }else if(/\.safetensors$/i.test(file.name)){
      validateFile(file);
      const length=Number(new DataView(await file.slice(0,8).arrayBuffer()).getBigUint64(0,true));
      check(length>1&&length<=8*1024**2&&length+8<=file.size,'模型头无效或超过 8 MiB');
      const header=JSON.parse(await file.slice(8,length+8).text());
      check(Object.keys(header).some(k=>/lora_(up|down)|lora_[ab]\.|lora\.(up|down)|hada_w|lokr_w/i.test(k)), '未识别 LoRA 张量');
      const meta=header.__metadata__||{};
      add(file.name,null,null,null,[meta['modelspec.title'],meta.ss_output_name]);
    }else{
      check(file.size<=4*1024**2,'文字资料超过 4 MiB');
      const text=await file.text();
      if(/\.(md|txt)$/i.test(file.name))tags(text);
      else read(JSON.parse(text));
    }
    return rows;
  }
  const logic = {profile, modelBrief, variant, lensFile, lensConflicts, stem, PAGE_SIZE, MAX_FILE, MAX_STACK, CHUNK, sha, array, check, relative, managerUrl, https, searchUrl, previewUrl,
    listQuery, localItem, fromGroup, stackPayload, resolveResult, exportStack, managerAction, client, validateFile, stageFile, bridge};
  if (typeof module === 'object' && module.exports) module.exports = logic;
  else root.LoRAHubLogic = logic;
})(globalThis);
