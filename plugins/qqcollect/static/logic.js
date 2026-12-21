/* 群聊采集器（独立版）纯前端逻辑：无 DOM 依赖，Node 可测。 */
(function (root) {
  'use strict';

  function pad2(n) { return String(n).padStart(2, '0'); }

  function formatTime(ms) {
    var value = Number(ms || 0);
    if (!isFinite(value) || value <= 0) return '';
    var d = new Date(value);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function formatSize(bytes) {
    var n = Number(bytes || 0);
    if (!isFinite(n) || n <= 0) return '0 B';
    if (n < 1024) return Math.round(n) + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(2) + ' MB';
  }

  function shortModel(name, max) {
    var text = String(name || '');
    if (!text) return '未知底模';
    var base = text.replace(/^.*[\\/]/, '');
    var limit = Number(max) || 28;
    return base.length > limit ? base.slice(0, limit - 1) + '…' : base;
  }

  function normWeight(value) {
    var n = Number(value);
    if (!isFinite(n)) return '?';
    return String(Math.round(n * 1000) / 1000);
  }

  function loraLine(lora) {
    if (!lora || typeof lora !== 'object') return '';
    var name = String(lora.name || '').replace(/^.*[\\/]/, '');
    if (!name) return '';
    var w = normWeight(lora.model_weight);
    var clip = normWeight(lora.clip_weight);
    return name + ':' + w + (clip !== w ? ':' + clip : '');
  }

  function flattenLoras(meta) {
    var out = [];
    var groups = meta && Array.isArray(meta.groups) ? meta.groups : [];
    for (var i = 0; i < groups.length; i++) {
      var rows = groups[i] && Array.isArray(groups[i].loras) ? groups[i].loras : [];
      for (var j = 0; j < rows.length; j++) {
        var row = rows[j];
        if (!row || typeof row !== 'object' || !row.name) continue;
        if (row.active === false) continue;
        out.push(row);
      }
    }
    return out;
  }

  function recipeLines(item) {
    if (!item || typeof item !== 'object') return [];
    var lines = [];
    var pos = String(item.positive != null ? item.positive : (item.preview || '')).trim();
    var neg = String(item.negative || '').trim();
    if (pos) lines.push('正向: ' + pos);
    if (neg) lines.push('负向: ' + neg);
    var meta = item.meta || {};
    var model = item.model || meta.model || '';
    if (model) lines.push('模型: ' + model);
    var sampler = meta.sampler || {};
    var params = [];
    if (sampler.steps != null) params.push('Steps ' + sampler.steps);
    if (sampler.cfg != null) params.push('CFG ' + sampler.cfg);
    if (sampler.sampler) params.push('Sampler ' + sampler.sampler);
    if (sampler.scheduler) params.push('Scheduler ' + sampler.scheduler);
    if (sampler.seed != null) params.push('Seed ' + sampler.seed);
    if (params.length) lines.push('参数: ' + params.join(', '));
    var loras = flattenLoras(meta);
    if (!loras.length && Array.isArray(item.loras)) {
      loras = item.loras.map(function (name) { return { name: name, model_weight: 1, clip_weight: 1 }; });
    }
    if (loras.length) {
      lines.push('LoRA:');
      for (var i = 0; i < loras.length; i++) lines.push('  ' + loraLine(loras[i]));
    }
    return lines;
  }

  function recipeText(item) {
    return recipeLines(item).join('\n');
  }

  function joinRecipes(items) {
    var rows = Array.isArray(items) ? items : [];
    return rows.map(function (item) { return recipeText(item); }).filter(Boolean).join('\n\n---\n\n');
  }

  function loraTagsText(item) {
    var meta = item && item.meta ? item.meta : {};
    var loras = flattenLoras(meta);
    if (!loras.length && item && Array.isArray(item.loras)) {
      return item.loras.map(function (name) { return '<lora:' + name + ':1>'; }).join(' ');
    }
    return loras.map(function (l) {
      var w = normWeight(l.model_weight);
      var clip = normWeight(l.clip_weight);
      return '<lora:' + l.name + ':' + w + (clip !== w ? ':' + clip : '') + '>';
    }).join(' ');
  }

  function jaccard(a, b) {
    var left = Object.create(null), right = Object.create(null);
    var la = Array.isArray(a) ? a : [], lb = Array.isArray(b) ? b : [];
    la.forEach(function (x) { left[String(x)] = 1; });
    lb.forEach(function (x) { right[String(x)] = 1; });
    var all = la.map(String).concat(lb.map(String)).filter(function (v, i, arr) { return arr.indexOf(v) === i; });
    if (!all.length) return 0;
    var same = 0;
    all.forEach(function (k) { if (left[k] && right[k]) same++; });
    return same / all.length;
  }

  function itemLoraNames(item) {
    if (!item) return [];
    if (Array.isArray(item.loras) && item.loras.length) {
      return item.loras.map(function (x) { return typeof x === 'string' ? x : (x && x.name); }).filter(Boolean);
    }
    return flattenLoras(item.meta).map(function (x) { return x.name; }).filter(Boolean);
  }

  function similarItems(current, pool, limit) {
    if (!current || !Array.isArray(pool)) return [];
    var base = itemLoraNames(current);
    var model = current.model || '';
    var out = [];
    pool.forEach(function (item) {
      if (!item || item.md5 === current.md5) return;
      var names = itemLoraNames(item);
      var score = jaccard(base, names);
      if ((item.model || '') === model) score += 0.15;
      if (score <= 0) return;
      out.push({ item: item, score: score });
    });
    out.sort(function (a, b) { return b.score - a.score || (a.item.md5 < b.item.md5 ? -1 : 1); });
    return out.slice(0, Number(limit) || 8).map(function (row) { return row.item; });
  }

  function parseGroups(rows) {
    var out = [];
    var seen = Object.create(null);
    (rows || []).forEach(function (row) {
      var code = String(row && row.code != null ? row.code : '').trim();
      if (!/^[1-9][0-9]{0,19}$/.test(code) || seen[code]) return;
      seen[code] = 1;
      var name = String(row && row.name != null ? row.name : '').trim() || code;
      if (name.length > 64) name = name.slice(0, 64);
      out.push({ code: code, name: name, nsfw: !!(row && row.nsfw) });
    });
    return out;
  }

  function parseKeywords(text) {
    var out = [];
    String(text || '').split(/[,，、;\n]/).forEach(function (part) {
      var value = part.trim();
      if (value && value.length <= 20 && out.indexOf(value) < 0) out.push(value);
    });
    return out.slice(0, 20);
  }

  function pageCount(total, limit) {
    var t = Number(total) || 0, l = Number(limit) || 1;
    return Math.max(1, Math.ceil(t / l));
  }

  function escapeLoraName(name) {
    return String(name || '').replace(/\x1f/g, '');
  }

  function parseQQList(text) {
    var out = [];
    String(text || '').split(/[,，、;；\s]+/).forEach(function (part) {
      var value = part.trim();
      if (value && /^[1-9][0-9]{0,19}$/.test(value) && out.indexOf(value) < 0) out.push(value);
    });
    return out.slice(0, 64);
  }

  function jobEnded(previous, next) {
    var active = { running: true, cancelling: true };
    return !!(previous && active[previous] && next && !active[next]);
  }

  function jobTerminal(state) {
    return state === 'done' || state === 'error' || state === 'cancelled';
  }

  var exported = {
    formatTime: formatTime, formatSize: formatSize, shortModel: shortModel, normWeight: normWeight,
    loraLine: loraLine, flattenLoras: flattenLoras, recipeLines: recipeLines, recipeText: recipeText, joinRecipes: joinRecipes,
    loraTagsText: loraTagsText, jaccard: jaccard, itemLoraNames: itemLoraNames, similarItems: similarItems,
    parseGroups: parseGroups, parseKeywords: parseKeywords, pageCount: pageCount, escapeLoraName: escapeLoraName,
    parseQQList: parseQQList, jobEnded: jobEnded, jobTerminal: jobTerminal,
  };
  if (root) root.QQCollectLogic = exported;
  if (typeof module !== 'undefined' && module.exports) module.exports = exported;
})(typeof window === 'undefined' ? globalThis : window);
