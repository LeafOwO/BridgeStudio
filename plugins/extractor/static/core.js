/* 抽取器终端 · 纯逻辑核心（无 DOM、无网络）。
 *
 * 这个文件只做可单测的纯函数：筛条目、去重合并、参数收集、发送载荷、
 * 画幅映射、错误归一、模式判定。页面渲染在 app.js，二者用 window.ExtractorCore
 * 连接；node 下可以直接 require 做单元测试。
 *
 * 公开契约（冻结，后端/独立适配器按此返回）：
 *   capabilities -> {mode:'plugin'|'standalone', api_version, version, can_write,
 *                    data_root_writable, comfy_up, limits}
 *   libraries    -> {libraries:[{id,name,count,volumes?}], default?}
 *   entries      -> {items:[{id,name?,tag?,volume?,chars?,favorite?,preview?}], next_cursor, total}
 *   entry        -> {id,text,library_id?,name?,tag?,meta?}
 *   save         -> {entry:{id,...}, added:bool, library_id?}
 *   favorite     -> {library_id,entry_id,on,favorites?:[]}
 *   history      -> {items:[{ts,library_id,entry_id,workflow,aspect,prompt_id,status,error_code}]}
 *   settings     -> {settings:{...}, writable:bool, keys?:[{key,label,type,options,min,max,step}]}
 *   options      -> {workflows:[{id,name,prompt_slot,fields:[{key,label,type,options,min,max,step,default}],
 *                    aspect?:{kind:'field'|'size'|'none',field?,width_key?,height_key?}}],
 *                    aspects?:[string|{id,label,width,height}], slot_profiles?:[], aspect?:{...}}
 *   send         -> {prompt_id,workflow,status}
 *
 * 发送体严格为：
 *   {library_id, entry_id, workflow, params, render:{character, slot_seed, slot_profile}}
 * params 永不包含 prompt_slot，客户端没有覆盖正文的通道。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ExtractorCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var DEFAULT_SLOT_PROFILE = 'default';
  var MAX_PARAM_TEXT = 200000;

  function str(v, max) {
    var s = v == null ? '' : String(v);
    s = s.replace(/\u0000/g, '');
    return max && s.length > max ? s.slice(0, max) : s;
  }

  function lower(v) {
    return str(v).toLowerCase();
  }

  function isPlainObject(v) {
    return !!v && typeof v === 'object' && !Array.isArray(v);
  }

  function entryKey(libraryId, entryId) {
    return str(libraryId) + '\u0000' + str(entryId);
  }

  /* ---------- 筛选 ---------- */

  // 只匹配元数据（id/name/tag/volume/preview），不依赖正文。
  function matchesEntry(entry, query) {
    var q = lower(query).trim();
    if (!q) return true;
    if (!entry) return false;
    var hay = [
      entry.id, entry.name, entry.tag, entry.volume, entry.range, entry.preview
    ].map(lower).join(' ');
    return hay.indexOf(q) >= 0;
  }

  function isFavorite(entry, favSet, libraryId) {
    if (!entry) return false;
    // A list response is authoritative, including an explicit removal. Detail
    // responses may omit favorite; only those need the per-library cache.
    if (typeof entry.favorite === 'boolean') return entry.favorite;
    if (!favSet || !favSet.has) return false;
    var lib = str(libraryId) || str(entry.library_id) || str(entry.library);
    if (favSet.has(entryKey(lib, entry.id))) return true;
    return favSet.has(entryKey(entry.library_id, entry.id));
  }

  // scope: 'all' | 'favorites' | volume 字符串
  function filterEntries(items, opts) {
    opts = opts || {};
    var scope = str(opts.scope || 'all');
    var favSet = opts.favorites || null;
    var library = str(opts.library);
    var out = [];
    var list = Array.isArray(items) ? items : [];
    for (var i = 0; i < list.length; i++) {
      var e = list[i];
      if (!e || !e.id) continue;
      if (!matchesEntry(e, opts.query)) continue;
      if (scope === 'favorites') {
        if (!isFavorite(e, favSet, library)) continue;
      } else if (scope && scope !== 'all') {
        var vol = str(e.volume || e.range || '');
        if (vol !== scope) continue;
      }
      out.push(e);
    }
    return out;
  }

  function volumeList(items) {
    var seen = Object.create(null);
    var out = [];
    (Array.isArray(items) ? items : []).forEach(function (e) {
      var v = str(e && (e.volume || e.range));
      if (v && !seen[v]) { seen[v] = 1; out.push(v); }
    });
    out.sort(function (a, b) {
      var na = parseInt(a.replace(/[^0-9]/g, ''), 10);
      var nb = parseInt(b.replace(/[^0-9]/g, ''), 10);
      if (!isNaN(na) && !isNaN(nb) && na !== nb) return na - nb;
      return a < b ? -1 : a > b ? 1 : 0;
    });
    return out;
  }

  /* ---------- 合并 ---------- */

  function mergeEntries(existing, incoming) {
    var out = [];
    var seen = Object.create(null);
    function push(e) {
      if (!e || !e.id) return;
      var k = str(e.id);
      if (seen[k]) return;
      seen[k] = 1;
      out.push(e);
    }
    (Array.isArray(existing) ? existing : []).forEach(push);
    (Array.isArray(incoming) ? incoming : []).forEach(push);
    return out;
  }

  function upsertEntry(list, entry, position) {
    var arr = Array.isArray(list) ? list.slice() : [];
    if (!entry || !entry.id) return arr;
    var k = str(entry.id);
    var idx = -1;
    for (var i = 0; i < arr.length; i++) {
      if (arr[i] && str(arr[i].id) === k) { idx = i; break; }
    }
    if (idx >= 0) {
      arr[idx] = Object.assign({}, arr[idx], entry);
      return arr;
    }
    if (position === 'top') arr.unshift(entry);
    else arr.push(entry);
    return arr;
  }

  /* ---------- 参数 ---------- */

  function findField(workflow, key) {
    var fields = (workflow && workflow.fields) || [];
    for (var i = 0; i < fields.length; i++) {
      if (fields[i] && fields[i].key === key) return fields[i];
    }
    return null;
  }

  function coerceFieldValue(field, raw) {
    var type = str(field && field.type || 'text');
    var v = raw;
    if (v == null) return undefined;
    if (type === 'bool') {
      if (typeof v === 'boolean') return v;
      var s = lower(v);
      return s === '1' || s === 'true' || s === 'on' || s === 'yes';
    }
    if (type === 'int' || type === 'seed') {
      var n = Number(v);
      if (!isFinite(n)) return undefined;
      n = Math.trunc(n);
      if (field.min != null && n < Number(field.min)) n = Number(field.min);
      if (field.max != null && n > Number(field.max)) n = Number(field.max);
      return n;
    }
    if (type === 'float' || type === 'number') {
      var f = Number(v);
      if (!isFinite(f)) return undefined;
      if (field.min != null && f < Number(field.min)) f = Number(field.min);
      if (field.max != null && f > Number(field.max)) f = Number(field.max);
      return f;
    }
    if (type === 'select' || type === 'choice') {
      var sv = str(v);
      if (!sv) return undefined;
      var opts = Array.isArray(field.options) ? field.options : [];
      if (opts.length) {
        var hit = null;
        for (var i = 0; i < opts.length; i++) {
          var o = opts[i];
          var oid = isPlainObject(o) ? str(o.value != null ? o.value : o.id) : str(o);
          if (oid === sv) { hit = oid; break; }
        }
        if (hit == null) return undefined; // 静态 select 不在选项里就丢弃
        return hit;
      }
      return sv;
    }
    if (type === 'loras' || type === 'lora_stack') {
      // LoRA 栈按工作流约定是 "name:weight, name2:weight" 字符串，原样交给服务端校验
      var lora = str(v, MAX_PARAM_TEXT).trim();
      return lora === '' ? undefined : lora;
    }
    var text = str(v, MAX_PARAM_TEXT);
    return text.trim() === '' ? undefined : text;
  }

  // values: {key: raw}。prompt_slot 永远剔除；未在 fields 里的键丢弃。
  function collectParams(workflow, values, extra) {
    var out = {};
    if (!workflow || !isPlainObject(values)) return out;
    var slotKey = str(workflow.prompt_slot);
    var fields = Array.isArray(workflow.fields) ? workflow.fields : [];
    fields.forEach(function (f) {
      if (!f || !f.key) return;
      if (f.key === slotKey) return;                 // 正文只能由服务端 entry 渲染
      if (f.key === 'text' || f.key === 'prompt') return;
      if (!Object.prototype.hasOwnProperty.call(values, f.key)) return;
      var v = coerceFieldValue(f, values[f.key]);
      if (v !== undefined) out[f.key] = v;
    });
    if (isPlainObject(extra)) {
      Object.keys(extra).forEach(function (k) {
        if (k === slotKey || k === 'text' || k === 'prompt') return;
        if (out[k] === undefined && extra[k] !== undefined) out[k] = extra[k];
      });
    }
    return out;
  }

  /* ---------- 画幅 ---------- */

  // 支持三种映射：field（aspect_ratio）、size（width/height）、none。
  function resolveAspect(options, workflow) {
    var cand = (workflow && workflow.aspect) || (options && options.aspect) || null;
    if (isPlainObject(cand)) {
      var kind = str(cand.kind || cand.mode || '').toLowerCase();
      if (kind === 'field' || kind === 'size' || kind === 'none') {
        return { kind: kind, field: str(cand.field), widthKey: str(cand.width_key), heightKey: str(cand.height_key) };
      }
    }
    // 后端 v1 options 的显式声明：aspect_mode + aspect_fields
    var mode = str((workflow && (workflow.aspect_mode || workflow.aspectMode)) || '').toLowerCase();
    var af = (workflow && (workflow.aspect_fields || workflow.aspectFields)) || [];
    if (mode === 'none') return { kind: 'none' };
    if (mode === 'field' && af.length) return { kind: 'field', field: str(af[0]) };
    if (mode === 'size') {
      var wk = '', hk = '';
      af.forEach(function (k) {
        if (/width/i.test(str(k))) wk = str(k);
        if (/height/i.test(str(k))) hk = str(k);
      });
      if (!wk) wk = 'width';
      if (!hk) hk = 'height';
      return { kind: 'size', widthKey: wk, heightKey: hk };
    }
    var f = findField(workflow, 'aspect_ratio') || findField(workflow, 'aspect');
    if (!f) {
      var fields = (workflow && workflow.fields) || [];
      for (var i = 0; i < fields.length; i++) {
        var candF = fields[i];
        if (candF && candF.type === 'select' && /aspect|ratio/i.test(str(candF.key))) { f = candF; break; }
      }
    }
    if (f && f.type === 'select') {
      return { kind: 'field', field: f.key, values: (f.options || []).map(String) };
    }
    if (findField(workflow, 'width') && findField(workflow, 'height')) {
      return { kind: 'size', widthKey: findField(workflow, 'width').key, heightKey: findField(workflow, 'height').key };
    }
    return { kind: 'none' };
  }

  function aspectValues(options, workflow, target) {
    if (target && Array.isArray(target.values) && target.values.length) return target.values.slice();
    var raw = (options && Array.isArray(options.aspects)) ? options.aspects : [];
    var out = [];
    raw.forEach(function (a) {
      var id = isPlainObject(a) ? str(a.id != null ? a.id : a.value) : str(a);
      if (id) out.push(id);
    });
    return out;
  }

  function aspectSize(options, aspectId) {
    var raw = (options && Array.isArray(options.aspects)) ? options.aspects : [];
    for (var i = 0; i < raw.length; i++) {
      var a = raw[i];
      if (!isPlainObject(a)) continue;
      var id = str(a.id != null ? a.id : a.value);
      if (id !== str(aspectId)) continue;
      var w = Number(a.width), h = Number(a.height);
      if (isFinite(w) && isFinite(h) && w > 0 && h > 0) return { width: Math.round(w), height: Math.round(h) };
      var m = /^\s*(\d+(?:\.\d+)?)\s*[:x/]\s*(\d+(?:\.\d+)?)\s*$/.exec(id);
      if (m) {
        var rw = Number(m[1]), rh = Number(m[2]);
        if (rw > 0 && rh > 0) return { width: Math.round(1024 * rw / rh), height: 1024 };
      }
    }
    var m2 = /^\s*(\d+(?:\.\d+)?)\s*[:x/]\s*(\d+(?:\.\d+)?)/.exec(str(aspectId));
    if (m2 && Number(m2[1]) > 0 && Number(m2[2]) > 0) {
      return { width: Math.round(1024 * Number(m2[1]) / Number(m2[2])), height: 1024 };
    }
    return null;
  }

  function aspectParams(target, aspectId, options) {
    var out = {};
    if (!target || target.kind === 'none' || !aspectId) return out;
    if (target.kind === 'field' && target.field) {
      out[target.field] = str(aspectId);
      return out;
    }
    if (target.kind === 'size' && target.widthKey && target.heightKey) {
      var size = aspectSize(options, aspectId);
      if (size) {
        out[target.widthKey] = size.width;
        out[target.heightKey] = size.height;
      }
    }
    return out;
  }

  /* ---------- 发送体 ---------- */

  function normalizeRender(render) {
    render = isPlainObject(render) ? render : {};
    var seed = Number(render.slot_seed);
    if (!isFinite(seed) || seed < 0) seed = 0;
    seed = Math.trunc(seed);
    return {
      character: str(render.character, 200),
      slot_seed: seed,
      slot_profile: str(render.slot_profile) || DEFAULT_SLOT_PROFILE
    };
  }

  function buildSendPayload(input) {
    input = input || {};
    var libraryId = str(input.library_id);
    var entryId = str(input.entry_id);
    var workflow = str(input.workflow);
    if (!libraryId) throw new Error('缺少 library_id');
    if (!entryId) throw new Error('缺少 entry_id');
    if (!workflow) throw new Error('缺少 workflow');
    var params = isPlainObject(input.params) ? Object.assign({}, input.params) : {};
    delete params.text;
    delete params.prompt;
    delete params.prompt_slot;
    return {
      library_id: libraryId,
      entry_id: entryId,
      workflow: workflow,
      params: params,
      render: normalizeRender(input.render)
    };
  }

  /* ---------- 错误 / 模式 ---------- */

  var ERROR_TEXT = {
    EMPTY: '提示词为空',
    PLACEHOLDER: '还有未替换的占位符或缺少槽位',
    BAD_ASPECT: '画幅不在支持列表里',
    BAD_PARAM: '参数不合法',
    WF_MISSING: '没有配置工作流，请先在设置里指定',
    COMFY_DOWN: 'ComfyUI 不在线',
    COMFY_TIMEOUT: 'ComfyUI 响应超时',
    UNAUTHORIZED: '登录已失效，请刷新页面重新登录',
    FORBIDDEN: '只读账号，不能写入或发送',
    NOT_FOUND: '条目不存在或已被删除',
    DATA_ROOT_UNWRITABLE: '数据目录不可写，请检查数据根设置',
    DUPLICATE: '这条已经存在',
    RATE_LIMITED: '操作太频繁，稍后再试'
  };

  function parseApiError(status, json) {
    var body = isPlainObject(json) ? json : {};
    var err = isPlainObject(body.error) ? body.error : null;
    var code = str((err && err.code) || body.code || '');
    var message = str((err && err.message) || body.message || body.msg || '');
    if (!message) {
      if (status === 401) message = ERROR_TEXT.UNAUTHORIZED;
      else if (status === 403) message = ERROR_TEXT.FORBIDDEN;
      else if (status === 404) message = ERROR_TEXT.NOT_FOUND;
      else if (status === 413) message = '内容太大，超出限制';
      else if (status === 422) message = '参数或内容不合法';
      else if (status === 429) message = ERROR_TEXT.RATE_LIMITED;
      else if (status >= 500) message = '服务出错了（' + status + '）';
      else message = '请求失败（' + status + '）';
    }
    if (code && ERROR_TEXT[code] && !str((err && err.message) || body.message)) {
      message = ERROR_TEXT[code];
    }
    return {
      code: code || (status === 401 ? 'UNAUTHORIZED' : status === 403 ? 'FORBIDDEN' : 'HTTP_' + status),
      message: message,
      hint: str((err && err.hint) || body.hint || ''),
      status: status
    };
  }

  function errorText(code) {
    return ERROR_TEXT[str(code)] || '提交失败（' + str(code || 'unknown') + '）';
  }

  // 模式只由协议 + capabilities 决定；不靠 fetch 失败猜。
  function modeFrom(protocol, caps) {
    if (str(protocol) === 'file:') return 'offline';
    if (!caps || !isPlainObject(caps)) return 'unknown';
    var mode = str(caps.mode).toLowerCase();
    if (mode === 'plugin' || mode === 'standalone') return mode;
    return 'unknown';
  }

  function canWrite(mode, caps) {
    if (mode === 'offline') return false;
    return !!(caps && caps.can_write);
  }

  function comfyReady(mode, caps) {
    if (mode === 'offline') return false;
    return !!(caps && caps.comfy_up);
  }

  function apiBase(origin) {
    return str(origin).replace(/\/+$/, '') + '/api/extractor/v1/';
  }

  // 状态大小写归一：插件后端小写（queued/done），独立后端大写（QUEUED/DONE）。
  // UI 只认大写键，避免两种模式各写一套判断。
  function normalizeStatus(v) {
    var s = str(v).trim().toUpperCase();
    return s || 'UNKNOWN';
  }

  function historyLabel(item) {
    if (!item) return '';
    var st = normalizeStatus(item.status);
    var map = { QUEUED: '已入队', RUNNING: '生成中', DONE: '完成', ERROR: '失败', CANCELLED: '已中断', UNKNOWN: '未知' };
    var label = map[st] || ('未知（' + st + '）');
    if (item.error_code) label += ' · ' + str(item.error_code);
    return label;
  }

  /* ---------- 图鉴 picker 联动（共享标签归一化规则） ---------- */

  var TAG_TRIM_CHARS = '\t\n\u000b\u000c\r \u00a0\u1680' +
    '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a' +
    '\u2028\u2029\u202f\u205f\u3000\ufeff';

  var TAG_TRIM_LEAD_RE = new RegExp('^[' + TAG_TRIM_CHARS + ']+');
  var TAG_TRIM_TRAIL_RE = new RegExp('[' + TAG_TRIM_CHARS + ']+$');

  function tagTrim(value) {
    var s = value == null ? '' : String(value);
    return s.replace(TAG_TRIM_LEAD_RE, '').replace(TAG_TRIM_TRAIL_RE, '');
  }

  function codePointLength(value) {
    return Array.from(String(value == null ? '' : value)).length;
  }

  function normalizeTagList(values) {
    if (!Array.isArray(values)) return { ok: false, error: 'empty' };
    var tags = [];
    var seen = Object.create(null);
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (typeof v !== 'string') continue;
      var t = tagTrim(v);
      if (!t || seen[t]) continue;
      seen[t] = 1;
      tags.push(t);
    }
    if (tags.length === 0) return { ok: false, error: 'empty' };
    if (tags.length > 200) return { ok: false, error: 'too_many' };
    for (var j = 0; j < tags.length; j++) {
      if (codePointLength(tags[j]) > 256) return { ok: false, error: 'too_long_item' };
    }
    if (codePointLength(tags.join(', ')) > 200000) return { ok: false, error: 'too_long_total' };
    return { ok: true, tags: tags };
  }

  function validateTagPickerMessage(data, expectedTicket, sourceWindow, origin, active, dialogOpen) {
    if (!isPlainObject(data) || data.type !== 'bridge.taglibrary.pick') return { ok: false, error: 'bad_message' };
    if (typeof expectedTicket !== 'string' || expectedTicket.length < 1 || expectedTicket.length > 64) {
      return { ok: false, error: 'bad_ticket' };
    }
    if (!isPlainObject(active) || active.active !== true) return { ok: false, error: 'inactive' };
    if (active.ticket !== expectedTicket) return { ok: false, error: 'ticket_mismatch' };
    if (!active.frame || !active.frame.contentWindow || active.frame.contentWindow !== sourceWindow) {
      return { ok: false, error: 'source_mismatch' };
    }
    var expectedOrigin = (typeof location !== 'undefined' && location && location.origin) ? location.origin : '';
    if (!expectedOrigin || origin !== expectedOrigin) return { ok: false, error: 'origin_mismatch' };
    if (!dialogOpen) return { ok: false, error: 'dialog_closed' };
    if (data.ticket !== expectedTicket) return { ok: false, error: 'ticket_mismatch' };
    if (!Array.isArray(data.tags)) return { ok: false, error: 'bad_tags' };
    var normalized = normalizeTagList(data.tags);
    if (!normalized.ok) return { ok: false, error: normalized.error };
    return { ok: true, tags: normalized.tags };
  }

  function appendTagText(current, tags) {
    var cur = current == null ? '' : String(current);
    var normalized = normalizeTagList(tags);
    if (!normalized.ok) return cur;
    var joined = normalized.tags.join(', ');
    var base = cur.replace(TAG_TRIM_TRAIL_RE, '');
    return base ? base + ', ' + joined : joined;
  }

  return {
    DEFAULT_SLOT_PROFILE: DEFAULT_SLOT_PROFILE,
    MAX_PARAM_TEXT: MAX_PARAM_TEXT,
    str: str,
    isPlainObject: isPlainObject,
    entryKey: entryKey,
    matchesEntry: matchesEntry,
    isFavorite: isFavorite,
    filterEntries: filterEntries,
    volumeList: volumeList,
    mergeEntries: mergeEntries,
    upsertEntry: upsertEntry,
    coerceFieldValue: coerceFieldValue,
    collectParams: collectParams,
    resolveAspect: resolveAspect,
    aspectValues: aspectValues,
    aspectSize: aspectSize,
    aspectParams: aspectParams,
    buildSendPayload: buildSendPayload,
    parseApiError: parseApiError,
    errorText: errorText,
    modeFrom: modeFrom,
    canWrite: canWrite,
    comfyReady: comfyReady,
    apiBase: apiBase,
    normalizeStatus: normalizeStatus,
    historyLabel: historyLabel,
    normalizeTagList: normalizeTagList,
    validateTagPickerMessage: validateTagPickerMessage,
    appendTagText: appendTagText
  };
});
