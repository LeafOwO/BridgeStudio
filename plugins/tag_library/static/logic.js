/* 画师与图鉴 · 纯逻辑（无 DOM、无网络；Node 可直接 require）。 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.TagLibraryLogic = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var TRIM_CHARS = '\t\n\u000b\u000c\r \u00a0\u1680' +
    '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a' +
    '\u2028\u2029\u202f\u205f\u3000\ufeff';
  var TRIM_RE = new RegExp('^[' + TRIM_CHARS + ']+|[' + TRIM_CHARS + ']+$', 'g');

  var CATEGORY_DISPLAY = {
    general: { label: '通用', color: 'text-blue-600', bg: 'bg-blue-50' },
    artist: { label: '画师', color: 'text-rose-600', bg: 'bg-rose-50' },
    copyright: { label: '版权', color: 'text-purple-600', bg: 'bg-purple-50' },
    character: { label: '角色', color: 'text-emerald-600', bg: 'bg-emerald-50' },
    meta: { label: '元数据', color: 'text-slate-500', bg: 'bg-slate-100' },
    hairstyle: { label: '发型', color: 'text-rose-500', bg: 'bg-rose-50' },
    hair_color: { label: '发色', color: 'text-pink-600', bg: 'bg-pink-50' },
    hair_feature: { label: '发饰/特征', color: 'text-fuchsia-500', bg: 'bg-fuchsia-50' },
    eyes: { label: '瞳色/眼部', color: 'text-violet-600', bg: 'bg-violet-50' },
    face: { label: '面部表情', color: 'text-orange-600', bg: 'bg-orange-50' },
    body_features: { label: '身体特征', color: 'text-amber-600', bg: 'bg-amber-50' },
    non_human: { label: '非人特征', color: 'text-teal-600', bg: 'bg-teal-50' },
    clothing_tops: { label: '上装/全身', color: 'text-sky-600', bg: 'bg-sky-50' },
    clothing_bottoms: { label: '下装/腿部', color: 'text-indigo-600', bg: 'bg-indigo-50' },
    swimwear_lingerie: { label: '泳装/内衣', color: 'text-cyan-600', bg: 'bg-cyan-50' },
    theme_outfit: { label: '主题套装', color: 'text-fuchsia-600', bg: 'bg-fuchsia-50' },
    accessories: { label: '饰品/配件', color: 'text-yellow-600', bg: 'bg-yellow-50' },
    pose_standing: { label: '站坐卧姿', color: 'text-lime-600', bg: 'bg-lime-50' },
    pose_arms: { label: '手臂/手势', color: 'text-green-600', bg: 'bg-green-50' },
    gaze: { label: '视线/目光', color: 'text-blue-500', bg: 'bg-blue-50' },
    people_count: { label: '人数/组合', color: 'text-slate-600', bg: 'bg-slate-50' },
    scene_indoor: { label: '室内场景', color: 'text-stone-600', bg: 'bg-stone-50' },
    scene_outdoor: { label: '自然/户外', color: 'text-emerald-500', bg: 'bg-emerald-50' },
    atmosphere: { label: '天气/光照', color: 'text-amber-500', bg: 'bg-amber-50' },
    nature_items: { label: '自然元素', color: 'text-green-500', bg: 'bg-green-50' },
    composition: { label: '镜头/构图', color: 'text-gray-600', bg: 'bg-gray-50' },
    art_style: { label: '画风风格', color: 'text-rose-500', bg: 'bg-rose-50' },
    effects: { label: '特效', color: 'text-purple-500', bg: 'bg-purple-50' },
    meta_tags: { label: '元数据/质量', color: 'text-slate-500', bg: 'bg-slate-100' },
    weapons: { label: '武器', color: 'text-red-600', bg: 'bg-red-50' },
    daily_items: { label: '日常物品', color: 'text-teal-500', bg: 'bg-teal-50' },
    food_drink: { label: '食物/饮品', color: 'text-orange-500', bg: 'bg-orange-50' },
    other: { label: '其他', color: 'text-gray-500', bg: 'bg-gray-50' }
  };
  var CATEGORY_KEY_MAP = { 0: 'general', 1: 'artist', 3: 'copyright', 4: 'character', 5: 'meta' };
  var TOP_LEVEL = { general: 1, artist: 1, copyright: 1, character: 1, meta: 1 };

  function trimShared(value) {
    if (typeof value !== 'string') return '';
    return value.replace(TRIM_RE, '');
  }

  function codePointLength(value) {
    return Array.from(String(value || '')).length;
  }

  function normalizeTagList(values) {
    if (!Array.isArray(values)) return { ok: false, error: 'empty' };
    var tags = [];
    var seen = Object.create(null);
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (typeof v !== 'string') continue;
      var t = trimShared(v);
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

  function pickerErrorMessage(error) {
    var map = {
      empty: '没有可加入抽取器的标签',
      too_many: '标签过多（最多 200 个）',
      too_long_item: '单个标签过长（最多 256 字符）',
      too_long_total: '标签总长度超过 200000 字符'
    };
    return map[error] || '标签列表不合法，无法加入抽取器';
  }

  function buildPickerMessage(ticket, tags) {
    if (typeof ticket !== 'string' || ticket.length < 1 || ticket.length > 64) return null;
    var normalized = normalizeTagList(tags);
    if (!normalized.ok) return null;
    return { type: 'bridge.taglibrary.pick', ticket: ticket, tags: normalized.tags };
  }

  function isGibberish(value) {
    if (typeof value !== 'string') return false;
    var chars = [];
    for (var ch of Array.from(value)) {
      if ((ch >= '\u4e00' && ch <= '\u9fff') || (ch >= 'A' && ch <= 'Z') ||
          (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9')) {
        chars.push(ch);
      }
    }
    if (chars.length < 8) return false;
    var unique = new Set(chars);
    if (unique.size <= 2) return true;
    var run = 1;
    for (var i = 1; i < chars.length; i++) {
      run = chars[i] === chars[i - 1] ? run + 1 : 1;
      if (run >= 6) return true;
    }
    return false;
  }

  function displayName(name, translated) {
    var tr = typeof translated === 'string' ? translated.trim() : '';
    if (tr && !isGibberish(tr)) return tr;
    return String(name == null ? '' : name).replace(/_/g, ' ');
  }

  function resolveCategoryKey(translationCategory, danbooruCategory) {
    var u = translationCategory;
    if (u && CATEGORY_DISPLAY[u] && !TOP_LEVEL[u]) return u;
    var mapped = CATEGORY_KEY_MAP[danbooruCategory];
    return mapped != null ? mapped : u;
  }

  function badgeFor(row) {
    if (!row) return null;
    var key = resolveCategoryKey(row.translationCategory, row.category);
    return key && CATEGORY_DISPLAY[key] ? CATEGORY_DISPLAY[key] : null;
  }

  function categoryCounts(rows) {
    var counts = {};
    (Array.isArray(rows) ? rows : []).forEach(function (row) {
      if (!row) return;
      if (!row.translated && !row.translationCategory) return;
      var key = resolveCategoryKey(row.translationCategory, row.category);
      if (key) counts[key] = (counts[key] || 0) + 1;
    });
    return counts;
  }

  function badgeSummary(rows) {
    var counts = categoryCounts(rows);
    var all = Object.keys(CATEGORY_DISPLAY).map(function (key) {
      return { key: key, label: CATEGORY_DISPLAY[key].label, count: counts[key] || 0 };
    }).filter(function (x) { return x.count > 0; });
    all.sort(function (a, b) { return b.count - a.count; });
    return { visible: all.slice(0, 8), overflow: all.slice(8) };
  }

  function filterPool(rows, term) {
    var list = Array.isArray(rows) ? rows : [];
    if (!term) return list.slice();
    var compact = term.replace(/_/g, '');
    return list.filter(function (tag) {
      if (!tag) return false;
      var name = String(tag.name || '');
      return name.includes(term) ||
        name.replace(/_/g, '').includes(compact) ||
        displayName(name, tag.translated).includes(term) ||
        (tag.translated == null ? '' : String(tag.translated)).includes(term);
    });
  }

  function animaMatches(option, field, section, term) {
    if (!term) return true;
    var termL = String(term).toLowerCase();
    var label = String((option && option.label) || '').toLowerCase();
    var value = String((option && option.value) || '').toLowerCase();
    var fieldLab = String((field && field.lab) || '').toLowerCase();
    var sectionTitle = String((section && section.title) || '').toLowerCase();
    return label.includes(termL) || value.includes(termL) ||
      fieldLab.includes(termL) || sectionTitle.includes(termL);
  }

  function scopeNote(scope, prefix) {
    if (!scope || scope.kind !== 'top') return '';
    if (scope.limit === null) return (prefix || '固定榜单') + ' ' + scope.returned + ' 条';
    return (prefix || '当前结果') + '前 ' + scope.returned + ' 条（单次上限 ' + scope.limit + '）';
  }

  function formatPostCount(value) {
    var n = Number(value) || 0;
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'K';
    return String(n);
  }

  function selectionValues(selectedMap, options) {
    var opts = options || {};
    var out = [];
    if (!selectedMap || typeof selectedMap.forEach !== 'function') return out;
    selectedMap.forEach(function (value, key) {
      if (opts.skipAnima && key.indexOf('anima:') === 0) return;
      if (opts.animaOnly && key.indexOf('anima:') !== 0) return;
      var v = typeof value === 'string' ? value : (value && typeof value.value === 'string' ? value.value : '');
      if (v) out.push(v);
    });
    return out;
  }

  return {
    TRIM_CHARS: TRIM_CHARS,
    CATEGORY_DISPLAY: CATEGORY_DISPLAY,
    CATEGORY_KEY_MAP: CATEGORY_KEY_MAP,
    TOP_LEVEL: TOP_LEVEL,
    trimShared: trimShared,
    codePointLength: codePointLength,
    normalizeTagList: normalizeTagList,
    pickerErrorMessage: pickerErrorMessage,
    buildPickerMessage: buildPickerMessage,
    isGibberish: isGibberish,
    displayName: displayName,
    resolveCategoryKey: resolveCategoryKey,
    badgeFor: badgeFor,
    categoryCounts: categoryCounts,
    badgeSummary: badgeSummary,
    filterPool: filterPool,
    animaMatches: animaMatches,
    scopeNote: scopeNote,
    formatPostCount: formatPostCount,
    selectionValues: selectionValues
  };
});
