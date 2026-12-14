/* Shared browser / offline test logic. No network or storage on import. */
(function (root) {
  'use strict';
  const PAGE_SIZE = 40;
  const MAX_FILE = 4 * 1024 ** 3;
  const CHUNK = 2 * 1024 ** 2;
  const MAX_STACK = 100;
  const routes = new Set(('status list edit scan job preview begin chunk finish install cancel sync manager search link styles style bind resolve').split(' '));
  const slow = new Set(['scan', 'sync', 'finish', 'install', 'search', 'manager', 'link']);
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

  const logic = {PAGE_SIZE, MAX_FILE, MAX_STACK, CHUNK, sha, array, check, relative, managerUrl, https, searchUrl, previewUrl,
    listQuery, localItem, fromGroup, stackPayload, resolveResult, exportStack, managerAction, client, validateFile, stageFile, bridge};
  if (typeof module === 'object' && module.exports) module.exports = logic;
  else root.LoRAHubLogic = logic;
})(globalThis);
