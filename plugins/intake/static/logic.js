/* intake 前端逻辑模块（UMD）：浏览器挂 window.IntakeLogic，node 走 module.exports。
 *
 * 这里只放「能脱离 DOM 单测」的纯逻辑：模式判定 / 生图参数拼装 / token 拼装。
 * 页面交互留在 app.js，测试见 tests/web_logic.mjs（V37）。
 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module && module.exports) {
    module.exports = factory();
  } else {
    root.IntakeLogic = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var FALLBACK_ORIGIN = 'http://intake.local';

  function isObject(value) {
    return !!value && typeof value === 'object' && !Array.isArray(value);
  }

  function asText(value) {
    return value === null || value === undefined ? '' : String(value);
  }

  /* 权重文本：与后端 `_fmt_w` 同口径（两位小数，再去掉多余的 0），
   * 这样 `loras` 数组兜底拼出来的串和画风库里的 loras_text 长得一样。 */
  function weightText(value, fallback) {
    var raw = value;
    if (raw === null || raw === undefined || raw === '') raw = fallback;
    var num = Number(raw);
    if (!isFinite(num)) return raw === null || raw === undefined ? '1' : String(raw);
    var fixed = num.toFixed(2).replace(/0+$/, '').replace(/\.$/, '');
    if (fixed === '' || fixed === '-0') fixed = '0';
    return fixed;
  }

  /* 单条 LoRA → `<lora:名:模型权重:CLIP权重>`；CLIP 权重缺失回填模型权重。 */
  function loraTag(entry) {
    if (!isObject(entry)) return '';
    var name = asText(entry.name).trim();
    if (!name) return '';
    var model = weightText(entry.model_weight, 1);
    var clip = weightText(entry.clip_weight, entry.model_weight);
    return '<lora:' + name + ':' + model + ':' + clip + '>';
  }

  /* 一个 group 的可复制串：
   * - 有 `loras` 数组时以数组为准（active=false 不参与，空名字跳过）；
   * - 只有 `loras_text`（`/api/intake/styles` 的常态）时直接用。
   * group.active === false 整组跳过。 */
  function groupText(group) {
    if (!isObject(group) || group.active === false) return '';
    if (Array.isArray(group.loras)) {
      var parts = [];
      group.loras.forEach(function (row) {
        if (!isObject(row) || row.active === false) return;
        var tag = loraTag(row);
        if (tag) parts.push(tag);
      });
      return parts.join(' ');
    }
    return asText(group.loras_text).trim();
  }

  /* 画风档案 → lora_stack：按 groups 顺序、空格 join、跳过空组。 */
  function loraStack(style) {
    var groups = isObject(style) && Array.isArray(style.groups) ? style.groups : [];
    var parts = [];
    groups.forEach(function (group) {
      var chunk = groupText(group);
      if (chunk) parts.push(chunk);
    });
    return parts.join(' ');
  }

  /* 三种运行模式：
   *   standalone = 独立服务（window.INTAKE_STANDALONE）
   *   embedded   = 框架面板 iframe（window.parent !== window）
   *   frame      = 顶层页直开（token 走 query 补票）
   * 判定顺序固定：standalone 优先，其次 parent，最后顶层页。 */
  function detectMode(options) {
    var opts = isObject(options) ? options : {};
    if (opts.standalone === true) return 'standalone';
    if (opts.parent !== null && opts.parent !== undefined && opts.parent !== false) return 'embedded';
    return 'frame';
  }

  /* 画风 → 生图参数。`overrides` 后置覆盖（显式空串也算覆盖）。
   * 只产出通用字段：lora_stack / positive / negative；采样参数由表单各自负责。 */
  function buildRunParams(style, overrides) {
    var src = isObject(style) ? style : {};
    var extra = isObject(overrides) ? overrides : {};
    var params = {
      lora_stack: loraStack(src),
      positive: asText(src.positive)
    };
    var negative = asText(src.negative);
    if (negative) params.negative = negative;
    Object.keys(extra).forEach(function (key) {
      var value = extra[key];
      if (value === undefined || value === null) return;
      params[key] = value;
    });
    return params;
  }

  // 跟随默认时不记下自动选中的 ID；停用或已移除的手选目标不再生效。
  function libraryChoice(libs, saved) {
    const active = libs.filter(lib => lib && lib.enabled !== false);
    return (active.find(lib => lib.id === saved) || active.find(lib => lib.default) || active[0])?.id || '';
  }

  function exactAsset(item) {
    for (const data of [item.prompt, item.style]) {
      const sampler = data?.sampler;
      if (sampler && /^-?\d+$/.test(sampler.seed_text)) sampler.seed = String(sampler.seed_text);
    }
    return item;
  }

  // 与查看器的 bridge.edit 同形，只摘取可回填的标量，绝不展开整个资源或 sampler。
  function studioMessage(item) {
    const data = item.prompt || item.style || {};
    const original = item.variants?.find(v => v.role === 'original');
    const [width, height] = data.size || [];
    const {steps, cfg, scheduler, seed, seed_text, denoise, sampler, sampler_name} = data.sampler || {};
    const settings = {};
    for (const [key, value] of Object.entries({width: width || original?.width, height: height || original?.height,
        steps, cfg, scheduler, seed: seed_text ?? seed, denoise, sampler_name: sampler_name || sampler})) {
      if (typeof value === 'number' && Number.isFinite(value) || typeof value === 'string' && value) settings[key] = value;
    }
    return {type: 'bridge.edit', positive: asText(data.positive), negative: asText(data.negative), settings};
  }

  function archiveStatus(data) {
    const prefix = '资源 #' + data.asset.id + (data.asset.duplicate ? ' 已在库（复用原图）' : ' 已入库');
    const rows = data.results || [];
    const failed = rows.filter(r => r.legacy_status === 'failed').length;
    const skipped = rows.filter(r => r.legacy_status === 'skipped').length;
    const written = rows.filter(r => r.legacy_status === 'written').length;
    const notes = [prefix];
    if (rows.some(r => r.legacy_status === 'disabled')) notes.push('兼容导出已关闭');
    if (written) notes.push('兼容导出成功 ' + written + ' 项');
    if (skipped) notes.push('兼容库已有，跳过 ' + skipped + ' 项');
    if (failed) notes.push('兼容导出失败 ' + failed + ' 项');
    if (rows.some(r => !r.ok && !r.indexed)) notes.push('部分目标或旧总览失败');
    return {message: notes.join('；'), kind: rows.some(r => !r.ok) ? 'warn' : 'ok'};
  }

  /* 同源 → 相对路径（补 `?t=`）；跨源 → 完整 href（绝不带 token）。
   * `origin`/`token` 显式传入是为了 node 单测可注入；浏览器里缺省取 location。 */
  function withToken(url, options) {
    var opts = isObject(options) ? options : {};
    var raw = asText(url);
    if (!raw) return raw;
    var token = asText(opts.token);
    var origin = asText(opts.origin);
    if (!origin && typeof location !== 'undefined' && location && location.origin) {
      origin = asText(location.origin);
    }
    var parsed;
    try {
      parsed = new URL(raw, origin || FALLBACK_ORIGIN);
    } catch (error) {
      return raw;
    }
    if (!origin || parsed.origin === origin) {
      if (token && !parsed.searchParams.get('t')) parsed.searchParams.set('t', token);
      return parsed.pathname + parsed.search + parsed.hash;
    }
    return parsed.href;
  }

  return {
    libraryChoice, exactAsset, studioMessage, archiveStatus,
    detectMode: detectMode,
    buildRunParams: buildRunParams,
    withToken: withToken
  };
});
