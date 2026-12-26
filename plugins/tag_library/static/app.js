/* 画师与图鉴 · 页面逻辑（无 innerHTML；所有节点用 DOM API 创建）。 */
'use strict';

var L = window.TagLibraryLogic;
if (!L) {
  document.body.textContent = '逻辑脚本未加载';
  throw new Error('TagLibraryLogic 未加载');
}

function $(sel, root) { return (root || document).querySelector(sel); }

function el(tag, attrs) {
  var node = document.createElement(tag);
  if (attrs) {
    Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v == null || v === false) return;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = String(v);
      else if (k === 'dataset') { Object.keys(v).forEach(function (d) { node.dataset[d] = String(v[d]); }); }
      else if (k === 'onclick' || k === 'ondblclick' || k === 'onchange' || k === 'oninput' || k === 'onsubmit') {
        node.addEventListener(k.slice(2), v);
      } else node.setAttribute(k, String(v));
    });
  }
  for (var i = 2; i < arguments.length; i++) appendChild(node, arguments[i]);
  return node;
}

function appendChild(node, child) {
  if (child == null || child === false) return;
  if (Array.isArray(child)) { child.forEach(function (c) { appendChild(node, c); }); return; }
  if (child instanceof Node) node.appendChild(child);
  else node.appendChild(document.createTextNode(String(child)));
}

function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }

function setText(sel, text) { var n = typeof sel === 'string' ? $(sel) : sel; if (n) n.textContent = text == null ? '' : String(text); }

var toastTimer = null;
function toast(msg, ms) {
  var t = $('#toast');
  if (!t) return;
  t.textContent = msg == null ? '' : String(msg);
  t.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function () { t.classList.remove('on'); }, ms || 2200);
}

function showNotice(message) {
  var n = $('#notice');
  if (!n) return;
  if (!message) { n.hidden = true; n.textContent = ''; return; }
  n.hidden = false;
  n.textContent = message;
}

function api(path, opts) {
  opts = opts || {};
  var options = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts);
  if (options.body !== undefined) {
    options.method = options.method || 'POST';
    options.headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
    options.body = JSON.stringify(options.body);
  }
  var url = '/api/tag_library/v1/' + path;
  if (window.BridgeSDK && typeof window.BridgeSDK.api === 'function') {
    return window.BridgeSDK.api(url, options);
  }
  return fetch(url, options).then(function (res) {
    return res.json().then(function (payload) {
      if (!res.ok || !payload || !payload.ok) {
        var info = (payload && payload.error) || {};
        var err = new Error(info.message || ('HTTP ' + res.status));
        err.code = info.code || '';
        err.status = res.status;
        err.hint = info.hint || '';
        throw err;
      }
      return payload.data;
    });
  });
}

function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise(function (resolve, reject) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      if (ok) resolve(); else reject(new Error('复制失败'));
    } catch (e) { reject(e); }
  });
}

var S = {
  status: null,
  category: '1', offset: 0, searchTimer: null,
  structure: null,
  anima: null,
  primaryKind: 'tag',
  primary: null,
  subs: [],
  subScope: null,
  activeSub: null,
  animaSection: null,
  animaField: '__all__',
  rows: [],
  scope: null,
  rankingType: null,
  shouldRefreshRanking: false,
  searchTerm: '',
  subFilter: '',
  selected: new Map(),
  generation: 0,
  rowCache: new Map(),
  reviewCache: new Map(),
  reviewTimer: null,
  renderList: [],
  renderOffset: 0,
  gridObserver: null,
  picker: null,
  sendTags: [],
  sendLibraries: [],
  jobTimer: null,
  jobId: null,
  animaConfirmUntil: 0,
  importFileText: '',
  animaFileText: ''
};

function pickerMode() { return !!S.picker; }

function statusCanWrite() { return !!(S.status && S.status.can_write); }

function setTopStatus(message) { setText('#topStatus', message); }

function updateStatusCounts(rows) {
  if (!S.status) return;
  setText('#statusCounts', '标签 ' + S.status.total_tags + ' · 译文 ' + S.status.total_translations +
    ' · 已校对 ' + rows.filter(function (row) { var r = S.reviewCache.get(row.name); return r && r.reviewed; }).length);
}

function renderBadges(rows) {
  var host = $('#statusBadges');
  if (!host) return;
  clear(host);
  var summary = L.badgeSummary(rows);
  summary.visible.forEach(function (item) {
    host.appendChild(el('span', { class: 'badge', text: item.label + ' ' + item.count }));
  });
  if (summary.overflow.length) {
    host.appendChild(el('span', { class: 'badge', text: '+' + summary.overflow.length }));
  }
}

function renderTop() {
  if (!S.status) return;
  setTopStatus('标签 ' + S.status.total_tags + ' · 译文 ' + S.status.total_translations +
    ' · 画师 ' + S.status.total_artists + ' · 角色 ' + S.status.total_characters +
    (S.status.anima_imported ? ' · Anima 已导入' : ''));
  var importBtn = $('#btnImport');
  if (importBtn) {
    importBtn.hidden = !statusCanWrite();
    importBtn.disabled = !statusCanWrite();
  }
  var sendTop = $('#btnSendTop');
  if (sendTop) {
    sendTop.hidden = pickerMode() || !statusCanWrite();
    sendTop.disabled = !statusCanWrite() || S.selected.size === 0;
  }
  var local = S.status.local_admin && statusCanWrite();
  $('#hfPanel').hidden = !local;
  setText('#hfState', S.status.hf_ready ? '已合并 · 3819f834' : '只补充缺少的标签');
  if (local && S.status.hf_job && S.status.hf_job !== S.jobId) startJobPolling(S.status.hf_job, $('#hfMsg'));
  var panel = $('#pathPanel');
  if (panel) panel.hidden = !S.status.local_admin;
}

function renderNav() {
  var tree = $('#navTree');
  if (!tree) return;
  clear(tree);
  tree.appendChild(el('button', {
    type: 'button', class: 'nav-item' + (S.primaryKind === 'catalog' ? ' active' : ''),
    onclick: function () { openCatalog(); }
  }, el('span', { text: '全库搜索' }), el('span', { class: 'nav-sub', text: S.status.hf_ready ? 'Anima' : '本地' })));
  if (S.status.local_admin && statusCanWrite()) tree.appendChild(el('button', {
    type: 'button', class: 'nav-item', text: 'Anima 在线标签库', onclick: openImportDialog
  }));
  var groups = (S.structure && S.structure.groups) || [];
  groups.forEach(function (group) {
    tree.appendChild(el('div', { class: 'nav-group-title', text: group.group }));
    (group.items || []).forEach(function (item) {
      var active = S.primaryKind === 'tag' && S.primary && S.primary.id === item.id;
      tree.appendChild(el('button', {
        type: 'button', class: 'nav-item' + (active ? ' active' : ''), title: item.label,
        onclick: function () { selectPrimary(item); }
      }, el('span', { text: item.label }),
        el('span', { class: 'nav-sub', text: item.id })));
    });
  });
  tree.appendChild(el('div', { class: 'nav-group-title', text: 'Anima 词库' }));
  var anima = S.anima;
  if (!anima || !anima.imported) {
    if (!statusCanWrite()) return;
    tree.appendChild(el('button', {
      type: 'button', class: 'nav-item',
      onclick: function () { openImportDialog(); }
    }, el('span', { text: '衣橱预设 · 未导入' })));
  } else {
    (anima.sections || []).forEach(function (section) {
      var active = S.primaryKind === 'anima' && S.animaSection && S.animaSection.id === section.id;
      tree.appendChild(el('button', {
        type: 'button', class: 'nav-item' + (active ? ' active' : ''), title: section.title,
        onclick: function () { selectAnimaSection(section); }
      }, el('span', { text: section.title }), el('span', { class: 'nav-sub', text: section.id })));
    });
  }
}

function renderSubs() {
  var list = $('#subList');
  if (!list) return;
  clear(list);
  if (S.primaryKind === 'catalog') {
    setText('#subHeadTitle', '标签分类');
    setText('#subNote', '');
    var counts = S.status.by_category || {};
    CATEGORIES.forEach(function (pair) {
      var count = pair[0] ? counts[pair[0]] || 0 : S.status.total_tags;
      list.appendChild(el('button', {
        type:'button', class:'sub-item' + (pair[0] === S.category ? ' active' : ''),
        onclick: function () { S.category = pair[0]; renderSubs(); loadCatalog(0); }
      }, el('span',{text:pair[1]}), el('span',{class:'sub-query',text:count.toLocaleString()})));
    });
    return;
  }
  var title = $('#subHeadTitle');
  var note = $('#subNote');
  if (S.primaryKind === 'anima' && S.animaSection) {
    setText(title, '核心分类');
    setText(note, '本段字段');
    var filter = S.subFilter.toLowerCase();
    var items = [{ key: '__all__', label: '本段全部', sub: S.animaSection.fields.length + ' 个字段' }];
    (S.animaSection.fields || []).forEach(function (field) {
      items.push({ key: field.key, label: field.lab, sub: field.key + ' · ' + field.options.length + ' 项' });
    });
    items.forEach(function (item) {
      if (filter && item.label.toLowerCase().indexOf(filter) < 0 && item.key.toLowerCase().indexOf(filter) < 0) return;
      list.appendChild(el('button', {
        type: 'button', class: 'sub-item' + (S.animaField === item.key ? ' active' : ''),
        onclick: function () { S.animaField = item.key; renderSubs(); renderCards(); }
      }, el('span', { text: item.label }), el('span', { class: 'sub-query', text: item.sub })));
    });
    return;
  }
  setText(title, '核心分类');
  setText(note, S.subs.length ? ('共 ' + S.subs.length + ' 个子分类') : '');
  var term = S.subFilter.toLowerCase();
  S.subs.forEach(function (sub) {
    if (term) {
      var hay = ((sub.name || '') + ' ' + (sub.query || '')).toLowerCase();
      if (hay.indexOf(term) < 0) return;
    }
    var active = S.activeSub && S.activeSub.name === sub.name && S.activeSub.query === sub.query;
    list.appendChild(el('button', {
      type: 'button', class: 'sub-item' + (active ? ' active' : ''),
      onclick: function () { selectSub(sub); }
    }, el('span', { text: sub.name }),
      sub.query ? el('span', { class: 'sub-query', text: sub.query }) : null));
  });
}

function cacheKeyFor(sub) {
  return [S.primary ? S.primary.id : '', sub.name || '', sub.taxonomyCategory || '', sub.query || ''].join('|');
}

var CATEGORIES = [['1','画师'],['4','角色'],['3','作品'],['0','通用'],['5','元标签'],['','全部']];

function resetSearch(catalog) {
  clearTimeout(S.searchTimer);
  S.searchTerm = '';
  $('#poolFilter').value = '';
  $('#poolFilter').placeholder = catalog ? '搜索当前分类…' : '池内过滤…';
  $('#poolFilter').maxLength = catalog ? 120 : 4096;
  $('#subFilter').hidden = catalog;
  $('#catalogPager').hidden = true;
}

async function openCatalog() {
  stopReviewTimer();
  S.primaryKind = 'catalog';
  S.primary = S.activeSub = S.animaSection = null;
  S.category = S.status.total_artists || !S.status.total_tags ? '1' : '';
  resetSearch(true);
  renderNav();
  renderSubs();
  await loadCatalog(0);
}

async function loadCatalog(offset) {
  if (S.primaryKind !== 'catalog') return;
  var gen = ++S.generation;
  S.offset = Math.max(0, offset);
  var group = CATEGORIES.find(function (pair) { return pair[0] === S.category; });
  showNotice('');
  setText('#mainTitle', group[1]);
  setText('#mainScope', S.status.hf_ready ? '本地 · Anima' : '本地');
  setText('#mainMeta', '查询中…');
  $('#catalogPager').hidden = true;
  $('#emptyState').hidden = true;
  $('#gridSentinel').hidden = true;
  S.rows = S.renderList = [];
  clear($('#cardGrid'));
  try {
    var data = await api('search?' + new URLSearchParams({
      category:S.category, query:S.searchTerm.trim().replace(/^@/,''), offset:String(S.offset)
    }));
    if (gen !== S.generation) return;
    S.rows = data.items;
    var count = data.total;
    setText('#mainMeta', count.toLocaleString() + ' 条');
    setText('#statusText','就绪');
    $('#catalogPager').hidden = !count;
    $('#catalogPrev').disabled = !S.offset;
    $('#catalogNext').disabled = S.offset + data.limit >= count;
    setText('#catalogPage', (1 + Math.floor(S.offset / data.limit)) + ' / ' + Math.ceil(count / data.limit));
    renderCards();
    updateStatusCounts(S.rows);
    renderBadges(S.rows);
  } catch (e) {
    if (gen === S.generation) setServiceError(e);
  }
}

async function selectPrimary(item) {
  if (S.primaryKind === 'catalog') resetSearch(false);
  S.primaryKind = 'tag';
  S.primary = item;
  S.animaSection = null;
  S.activeSub = null;
  S.subs = [];
  S.subScope = null;
  S.rows = [];
  S.scope = null;
  S.generation++;
  S.subFilter = '';
  setText('#subFilter', '');
  if ($('#subFilter')) $('#subFilter').value = '';
  showNotice('');
  renderNav();
  setText('#mainTitle', item.label);
  setText('#mainMeta', '读取子分类…');
  setText('#mainScope', '');
  clear($('#cardGrid'));
  var empty = $('#emptyState');
  if (empty) empty.hidden = true;
  stopReviewTimer();
  try {
    var data = await api('subcategories?primary=' + encodeURIComponent(item.id));
    if (!S.primary || S.primary.id !== item.id || S.primaryKind !== 'tag') return;
    S.subs = data.subs || [];
    S.subScope = data.scope || null;
    renderSubs();
    if (S.subs.length) await selectSub(S.subs[0]);
    else setText('#mainMeta', '该分类没有可用子分类');
  } catch (e) {
    setServiceError(e);
  }
}

async function selectSub(sub) {
  S.activeSub = sub;
  renderSubs();
  await loadTags();
}

function setServiceError(e) {
  var message = (e && e.message) || '请求失败';
  setText('#mainMeta', '读取失败：' + message);
  showNotice(message);
}

async function loadTags(force) {
  if (!S.primary || !S.activeSub) return;
  var gen = ++S.generation;
  var primary = S.primary;
  var sub = S.activeSub;
  var key = cacheKeyFor(sub);
  var cached = S.rowCache.get(key);
  if (cached && !force) {
    applyTagsResult(cached, sub, primary, gen);
    if (cached.shouldRefreshRanking && cached.rankingType) refreshRanking(primary, sub, gen);
    return;
  }
  setText('#statusText', '加载中…');
  try {
    var params = new URLSearchParams();
    params.set('primary', primary.id);
    params.set('sub', sub.name || '');
    if (sub.taxonomyCategory) params.set('taxonomyCategory', sub.taxonomyCategory);
    params.set('isPredefined', sub.isPredefined ? '1' : '0');
    var data = await api('tags?' + params.toString());
    if (gen !== S.generation) return;
    S.rowCache.set(key, data);
    applyTagsResult(data, sub, primary, gen);
    if (data.shouldRefreshRanking && data.rankingType) {
      refreshRanking(primary, sub, gen);
    }
  } catch (e) {
    if (gen !== S.generation) return;
    setText('#statusText', '加载失败');
    setServiceError(e);
  }
}

function applyTagsResult(data, sub, primary, gen) {
  if (gen !== S.generation) return;
  S.rows = data.items || [];
  S.scope = data.scope || null;
  S.rankingType = data.rankingType || null;
  S.shouldRefreshRanking = !!data.shouldRefreshRanking;
  S.activeSub = sub;
  setText('#mainTitle', sub.name || primary.label);
  setText('#mainMeta', '子分类：' + (sub.name || '') + ' · 共 ' + S.rows.length + ' 条');
  setText('#mainScope', L.scopeNote(S.scope, S.scope && S.scope.limit === null ? '固定榜单' : '当前结果'));
  setText('#statusText', '就绪');
  renderCards();
  updateStatusCounts(filteredRows());
  renderBadges(filteredRows());
  startReviewLoop();
}

async function refreshRanking(primary, sub, gen) {
  try {
    var data = await api('ranking/refresh', { body: {
      primary: primary.id, sub: sub.name || '', taxonomyCategory: sub.taxonomyCategory || '',
      isPredefined: sub.isPredefined
    }});
    if (gen !== S.generation) return;
    S.rows = data.items || [];
    S.scope = data.scope || S.scope;
    var key = cacheKeyFor(sub);
    var cached = S.rowCache.get(key);
    if (cached) {
      cached.items = S.rows;
      cached.scope = S.scope;
      cached.shouldRefreshRanking = false;
      S.rowCache.set(key, cached);
    }
    setText('#mainMeta', '子分类：' + (sub.name || '') + ' · 共 ' + S.rows.length + ' 条');
    setText('#mainScope', L.scopeNote(S.scope, '固定榜单'));
    renderCards();
    updateStatusCounts(filteredRows());
    renderBadges(filteredRows());
  } catch (e) {
    if (e && e.status === 401) return;
  }
}

function selectAnimaSection(section) {
  if (S.primaryKind === 'catalog') resetSearch(false);
  S.primaryKind = 'anima';
  S.animaSection = section;
  S.animaField = '__all__';
  S.primary = null;
  S.activeSub = null;
  S.subs = [];
  S.subScope = null;
  S.rows = [];
  S.scope = null;
  S.generation++;
  S.subFilter = '';
  if ($('#subFilter')) $('#subFilter').value = '';
  showNotice('');
  stopReviewTimer();
  renderNav();
  renderSubs();
  setText('#mainTitle', section.title);
  var optionCount = 0;
  (section.fields || []).forEach(function (field) { optionCount += field.options.length; });
  setText('#mainMeta', section.id + ' · ' + section.fields.length + ' 个字段 · ' + optionCount + ' 个选项');
  setText('#mainScope', '');
  setText('#statusText', '就绪');
  renderCards();
  updateStatusCounts([]);
  renderBadges([]);
}

function animaOptions() {
  if (!S.animaSection) return [];
  var out = [];
  var fields = S.animaSection.fields || [];
  fields.forEach(function (field) {
    if (S.animaField !== '__all__' && field.key !== S.animaField) return;
    field.options.forEach(function (option, optionIndex) {
      if (!L.animaMatches(option, field, S.animaSection, S.searchTerm)) return;
      out.push({ key: 'anima:' + S.animaSection.id + ':' + field.key + ':' + optionIndex,
        label: option.label, value: option.value, raw: option.raw,
        placeholder: option.placeholder === true, presetMissing: option.preset_missing === true,
        field: field, optionIndex: optionIndex });
    });
  });
  return out;
}

function filteredRows() {
  if (S.primaryKind === 'catalog') return S.rows;
  if (S.primaryKind === 'anima') return [];
  return L.filterPool(S.rows, S.searchTerm);
}

function renderCards() {
  var grid = $('#cardGrid');
  var sentinel = $('#gridSentinel');
  var empty = $('#emptyState');
  if (!grid) return;
  clear(grid);
  S.renderOffset = 0;
  if (S.primaryKind === 'anima') {
    S.renderList = animaOptions();
    if (!S.renderList.length) {
      if (empty) { empty.hidden = false; empty.textContent = '没有匹配的选项'; }
      if (sentinel) sentinel.hidden = true;
      return;
    }
    if (empty) empty.hidden = true;
    appendAnimaChunk();
  } else {
    S.renderList = filteredRows();
    if (!S.renderList.length) {
      if (empty) {
        empty.hidden = false;
        empty.textContent = S.rows.length || S.searchTerm ? '没有匹配的标签' : '该分类暂无标签';
        if (S.status && !S.status.total_tags) {
          empty.textContent = '本地标签库为空';
          if (statusCanWrite()) empty.appendChild(el('button', {class:'btn btn-primary',type:'button',
            text:S.status.local_admin ? '导入 Anima 或本地词库' : '数据导入', onclick:openImportDialog}));
        }
      }
      if (sentinel) sentinel.hidden = true;
      return;
    }
    if (empty) empty.hidden = true;
    appendTagChunk();
  }
  setupGridObserver();
}

var CARD_CHUNK = 120;

function setupGridObserver() {
  var sentinel = $('#gridSentinel');
  if (!sentinel) return;
  if (S.gridObserver) { S.gridObserver.disconnect(); S.gridObserver = null; }
  if (S.renderOffset < S.renderList.length) {
    sentinel.hidden = false;
    if (typeof IntersectionObserver !== 'undefined') {
      S.gridObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            if (S.primaryKind === 'anima') appendAnimaChunk();
            else appendTagChunk();
            if (S.renderOffset >= S.renderList.length && S.gridObserver) {
              S.gridObserver.disconnect(); S.gridObserver = null;
            }
          }
        });
      });
      S.gridObserver.observe(sentinel);
    }
  } else {
    sentinel.hidden = true;
  }
}

function appendTagChunk() {
  var grid = $('#cardGrid');
  var start = S.renderOffset;
  var end = Math.min(S.renderList.length, start + CARD_CHUNK);
  for (var i = start; i < end; i++) grid.appendChild(buildTagCard(S.renderList[i]));
  S.renderOffset = end;
  var sentinel = $('#gridSentinel');
  if (sentinel) sentinel.hidden = S.renderOffset >= S.renderList.length;
  if (S.renderOffset < S.renderList.length && !S.gridObserver) setupGridObserver();
}

function appendAnimaChunk() {
  var grid = $('#cardGrid');
  var start = S.renderOffset;
  var end = Math.min(S.renderList.length, start + CARD_CHUNK);
  for (var i = start; i < end; i++) grid.appendChild(buildAnimaCard(S.renderList[i]));
  S.renderOffset = end;
  var sentinel = $('#gridSentinel');
  if (sentinel) sentinel.hidden = S.renderOffset >= S.renderList.length;
  if (S.renderOffset < S.renderList.length && !S.gridObserver) setupGridObserver();
}

function cardSelectionClass(key) { return S.selected.has(key) ? ' selected' : ''; }

function buildTagCard(tag) {
  var key = tag.name;
  var selected = S.selected.has(key);
  var badge = L.badgeFor(tag);
  var top = el('div', { class: 'card-top' });
  if (badge) top.appendChild(el('span', { class: 'cat-badge', text: badge.label }));
  var review = S.reviewCache.get(tag.name);
  if (review && review.reviewed) {
    top.appendChild(el('button', {
      type: 'button', class: 'cat-badge reviewed', text: '已校对',
      onclick: function (ev) { ev.stopPropagation(); openDecision(review.decisionId, tag.name); }
    }));
  }
  if (tag.category === 1 && tag.artistStyle && Array.isArray(tag.artistStyle.styles)) {
    tag.artistStyle.styles.slice(0, 2).forEach(function (style) {
      top.appendChild(el('span', { class: 'cat-badge artist-style', text: style }));
    });
  }
  var checkbox = el('input', {
    type: 'checkbox', class: 'card-check', 'aria-label': '选择 ' + tag.name,
    onchange: function (ev) { ev.stopPropagation(); toggleTagSelection(tag.name, ev.target.checked); },
    onclick: function (ev) { ev.stopPropagation(); }
  });
  checkbox.checked = selected;
  var card = el('div', {
    class: 'card' + (selected ? ' selected' : ''), dataset: { key: key, name: tag.name },
    onclick: function (ev) {
      if (ev.ctrlKey || ev.metaKey) {
        ev.preventDefault();
        toggleTagSelection(tag.name, !S.selected.has(key));
      }
    },
    ondblclick: function () {
      var value = outputTag(tag);
      copyText(value).then(function () { toast('已复制：' + value); }, function () { toast('复制失败'); });
    }
  },
    top,
    el('div', { class: 'card-title', text: L.displayName(tag.name, tag.translated) }),
    el('div', { class: 'card-name', text: tag.name }),
    el('div', { class: 'card-foot' }, el('span', { text: L.formatPostCount(tag.post_count) }), checkbox)
  );
  return card;
}

function buildAnimaCard(item) {
  var selected = S.selected.has(item.key);
  var placeholder = item.placeholder;
  var top = el('div', { class: 'card-top' },
    el('span', { class: 'cat-badge', text: item.field.lab })
  );
  if (item.presetMissing) top.appendChild(el('span', { class: 'cat-badge preset-missing', text: 'canon 缺失，已回退 raw' }));
  if (placeholder) top.appendChild(el('span', { class: 'cat-badge', text: '空值' }));
  var checkbox = el('input', {
    type: 'checkbox', class: 'card-check', disabled: placeholder ? true : null,
    'aria-label': '选择 ' + item.label,
    onchange: function (ev) { ev.stopPropagation(); toggleAnimaSelection(item, ev.target.checked); },
    onclick: function (ev) { ev.stopPropagation(); }
  });
  checkbox.checked = selected;
  var children = [
    top,
    el('div', { class: 'card-title', text: placeholder ? (item.label + '（不指定）') : item.label }),
    el('div', { class: 'card-value', text: item.value || '（空值）' })
  ];
  if (item.raw && item.raw !== item.value) {
    children.push(el('div', { class: 'card-name', text: 'raw: ' + item.raw }));
  }
  children.push(el('div', { class: 'card-foot' },
    el('span', { text: item.optionIndex + 1 }),
    placeholder ? el('span', { class: 'muted', text: '不可发送' }) : checkbox
  ));
  var card = el('div', {
    class: 'card' + (placeholder ? ' placeholder' : '') + (selected && !placeholder ? ' selected' : ''),
    dataset: { key: item.key },
    onclick: function (ev) {
      if (placeholder) return;
      if (ev.ctrlKey || ev.metaKey) {
        ev.preventDefault();
        toggleAnimaSelection(item, !S.selected.has(item.key));
      }
    },
    ondblclick: function () {
      if (placeholder) return;
      if (!item.value) return;
      copyText(item.value).then(function () { toast('已复制：' + item.value); }, function () { toast('复制失败'); });
    }
  }, children);
  return card;
}

function outputTag(tag) {
  return S.primaryKind === 'catalog' && tag.category === 1 && $('#catalogAt').checked
    ? '@' + tag.name.replace(/^@/, '') : tag.name;
}

function toggleTagSelection(name, checked) {
  if (checked) S.selected.set(name, outputTag(S.rows.find(function (t) { return t.name === name; }) || {name:name}));
  else S.selected.delete(name);
  syncSelectionUI();
}

function toggleAnimaSelection(item, checked) {
  if (checked) S.selected.set(item.key, { label: item.label, value: item.value });
  else S.selected.delete(item.key);
  syncSelectionUI();
}

function syncSelectionUI() {
  $('#selError').textContent = '';
  var grid = $('#cardGrid');
  if (grid) {
    Array.prototype.forEach.call(grid.querySelectorAll('.card'), function (card) {
      var key = card.dataset.key;
      var selected = S.selected.has(key);
      card.classList.toggle('selected', selected && !card.classList.contains('placeholder'));
      var check = card.querySelector('.card-check');
      if (check && !check.disabled) check.checked = selected;
    });
  }
  renderSelectionBar();
}

function selectionSendStrings() {
  var out = [];
  S.selected.forEach(function (value, key) {
    if (key.indexOf('anima:') === 0) {
      if (value && typeof value.value === 'string' && value.value) out.push(value.value);
    } else if (typeof value === 'string' && value) {
      out.push(value);
    }
  });
  return out;
}

function renderSelectionBar() {
  var bar = $('#selBar');
  if (!bar) return;
  var count = S.selected.size;
  bar.hidden = count === 0;
  setText('#selCount', '已选 ' + count + ' 个');
  var chips = $('#selChips');
  if (chips) {
    clear(chips);
    S.selected.forEach(function (value, key) {
      var label = typeof value === 'string' ? value : (value && value.label) || key;
      chips.appendChild(el('span', { class: 'chip' },
        el('span', { text: label }),
        el('button', {
          type: 'button', 'aria-label': '移除 ' + label,
          onclick: function () { S.selected.delete(key); syncSelectionUI(); }
        }, '×')
      ));
    });
  }
  var sendSel = $('#btnSendSel');
  var pickSel = $('#btnPickSel');
  if (pickerMode()) {
    if (sendSel) sendSel.hidden = true;
    if (pickSel) pickSel.hidden = false;
  } else {
    if (sendSel) {
      sendSel.hidden = !statusCanWrite();
      sendSel.disabled = !statusCanWrite();
    }
    if (pickSel) pickSel.hidden = true;
  }
  var sendTop = $('#btnSendTop');
  if (sendTop) sendTop.disabled = !statusCanWrite() || count === 0;
  var copyBtn = $('#btnCopyAll');
  if (copyBtn) copyBtn.disabled = count === 0;
}

function copySelected() {
  var values = selectionSendStrings();
  if (!values.length) { toast('没有可复制的标签'); return; }
  var text = values.join(', ');
  copyText(text).then(function () { toast('已复制 ' + values.length + ' 个标签'); }, function () { toast('复制失败'); });
}

/* ---------------- 校对状态 ---------------- */

function stopReviewTimer() {
  if (S.reviewTimer) { clearTimeout(S.reviewTimer); S.reviewTimer = null; }
}

function startReviewLoop() {
  stopReviewTimer();
  fetchReviewStates();
}

async function fetchReviewStates() {
  if (S.primaryKind !== 'tag' || !S.rows.length) return;
  var names = [];
  var seen = new Set();
  var now = Date.now();
  S.rows.slice(0, 2000).forEach(function (row) {
    if (seen.has(row.name)) return;
    seen.add(row.name);
    var cached = S.reviewCache.get(row.name);
    if (!cached || now - cached.fetchedAt >= 10000) names.push(row.name);
  });
  var gen = S.generation;
  for (var i = 0; i < names.length; i += 400) {
    var chunk = names.slice(i, i + 400);
    try {
      var params = new URLSearchParams();
      chunk.forEach(function (name) { params.append('name', name); });
      var data = await api('review-states?' + params.toString());
      if (gen !== S.generation) return;
      var byName = new Map();
      (data.items || []).forEach(function (item) { byName.set(item.tagName, item); });
      var stamp = Date.now();
      chunk.forEach(function (name) {
        var item = byName.get(name);
        var reviewed = !!(item && (item.reviewed === true || item.routeReason === 'decision-intact'));
        S.reviewCache.set(name, {
          reviewed: reviewed,
          decisionId: item && item.decisionId != null ? item.decisionId : null,
          fetchedAt: stamp
        });
      });
      syncReviewedBadges();
    } catch (e) {
      if (e && e.status === 401) { stopReviewTimer(); return; }
    }
  }
  if (gen !== S.generation) return;
  syncReviewedBadges();
  stopReviewTimer();
  if (S.primaryKind === 'tag' && S.rows.length) {
    S.reviewTimer = setTimeout(fetchReviewStates, 10000);
  }
}

function syncReviewedBadges() {
  var grid = $('#cardGrid');
  if (!grid) return;
  Array.prototype.forEach.call(grid.querySelectorAll('.card'), function (card) {
    var name = card.dataset.name;
    if (!name) return;
    var cached = S.reviewCache.get(name);
    var top = card.querySelector('.card-top');
    if (!top) return;
    var existing = top.querySelector('.reviewed');
    if (cached && cached.reviewed) {
      if (!existing) {
        top.appendChild(el('button', {
          type: 'button', class: 'cat-badge reviewed', text: '已校对',
          onclick: function (ev) { ev.stopPropagation(); openDecision(cached.decisionId, name); }
        }));
      }
    } else if (existing) {
      existing.parentNode.removeChild(existing);
    }
  });
  updateStatusCounts(filteredRows());
}

var DECISION_STATUS_LABEL = {
  pending: '待审', adopted: '已采纳', kept: '保留原值', rejected: '已驳回',
  undecided: '未决', cancelled: '已取消', expired: '已过期', conflict: '冲突', missing: '未找到记录'
};

function formatTime(ms) {
  if (ms == null || ms === '') return '未记录';
  var d = new Date(Number(ms));
  if (isNaN(d.getTime())) return '未记录';
  return d.toLocaleString('zh-CN', { hour12: false });
}

function openDecision(decisionId, tagName) {
  var dialog = $('#decisionDialog');
  var title = $('#decisionTitle');
  var body = $('#decisionBody');
  clear(body);
  if (title) title.textContent = (tagName || '') + ' · 校对详情';
  if (!decisionId) {
    body.appendChild(el('p', { class: 'hint', text: '未找到记录：这条裁决可能已被清理，或从未写入。' }));
    if (dialog) dialog.showModal();
    return;
  }
  body.appendChild(el('p', { class: 'hint', text: '读取中...' }));
  if (dialog && !dialog.open) dialog.showModal();
  api('decision?id=' + encodeURIComponent(decisionId)).then(function (data) {
    clear(body);
    if (!data || !data.found || !data.decision) {
      body.appendChild(el('p', { class: 'hint', text: '未找到记录：这条裁决可能已被清理，或从未写入。' }));
      return;
    }
    var d = data.decision;
    var rows = [
      ['状态', DECISION_STATUS_LABEL[d.status] || d.status || '未记录'],
      ['规则版本', d.rules_version == null ? '未记录' : d.rules_version],
      ['原因', d.reason == null || d.reason === '' ? '未填写' : d.reason],
      ['解决时间', formatTime(d.resolved_at)]
    ];
    rows.forEach(function (pair) {
      body.appendChild(el('div', { class: 'decision-row' },
        el('span', { class: 'k', text: pair[0] }), el('span', { text: pair[1] })));
    });
  }).catch(function (err) {
    clear(body);
    body.appendChild(el('p', { class: 'hint', text: '读取失败：' + ((err && err.message) || '未知错误') }));
    body.appendChild(el('button', {
      type: 'button', class: 'btn', text: '重试',
      onclick: function () { openDecision(decisionId, tagName); }
    }));
  });
}

/* ---------------- 发送到抽取器 / picker ---------------- */

var SEND_LIB_KEY = 'tag-library.send-library.v1';

async function openSendDialog() {
  if (!statusCanWrite()) { toast('只读账号不能发送'); return; }
  var values = selectionSendStrings();
  var normalized = L.normalizeTagList(values);
  if (!normalized.ok) {
    $('#selError').textContent = L.pickerErrorMessage(normalized.error);
    return;
  }
  S.sendTags = normalized.tags;
  var dialog = $('#sendDialog');
  var msg = $('#sendMsg');
  if (msg) msg.textContent = '';
  var preview = $('#sendPreview');
  if (preview) preview.textContent = S.sendTags.join(', ');
  var select = $('#sendLibrary');
  if (select) clear(select);
  try {
    var data = await api('extractor/libraries');
    S.sendLibraries = data.libraries || [];
    if (select) {
      S.sendLibraries.forEach(function (lib) {
        var option = el('option', { value: lib.id, text: (lib.name || lib.id) + '（' + (lib.count != null ? lib.count : '') + '）' });
        select.appendChild(option);
      });
      if (!S.sendLibraries.length) {
        select.appendChild(el('option', { value: '', text: '默认库' }));
      }
      var saved = '';
      try { saved = window.localStorage.getItem(SEND_LIB_KEY) || ''; } catch (e) { saved = ''; }
      if (saved && S.sendLibraries.some(function (lib) { return lib.id === saved; })) select.value = saved;
    }
    if (dialog) dialog.showModal();
  } catch (e) {
    if ($('#selError')) $('#selError').textContent = (e && e.message) || '抽取器不可用';
  }
}

async function confirmSend() {
  var select = $('#sendLibrary');
  var libraryId = select && select.value ? select.value : undefined;
  var msg = $('#sendMsg');
  if (msg) msg.textContent = '正在发送…';
  if (libraryId) { try { window.localStorage.setItem(SEND_LIB_KEY, libraryId); } catch (e) { /* ignore */ } }
  try {
    var data = await api('send-to-extractor', { body: { tags: S.sendTags, library_id: libraryId } });
    if (msg) {
      msg.textContent = data.duplicate ? ('已存在，定位到 ' + data.id) : ('已保存条目 ' + data.id);
    }
  } catch (e) {
    if (msg) msg.textContent = '发送失败：' + ((e && e.message) || '未知错误');
  }
}

function pickerSend() {
  var errorNode = $('#selError');
  if (S.picker && S.picker.ticketValid === false) {
    if (errorNode) errorNode.textContent = '请在抽取器内通过「从图鉴加入」打开本页';
    return;
  }
  if (!S.picker || !S.picker.ticket) {
    if (errorNode) errorNode.textContent = '缺少 picker ticket，无法加入抽取器';
    return;
  }
  if (window.parent === window) {
    if (errorNode) errorNode.textContent = '当前不在抽取器内，无法加入';
    return;
  }
  var candidates = selectionSendStrings();
  var normalized = L.normalizeTagList(candidates);
  if (!normalized.ok) {
    if (errorNode) errorNode.textContent = L.pickerErrorMessage(normalized.error);
    return;
  }
  var message = L.buildPickerMessage(S.picker.ticket, normalized.tags);
  if (message === null) {
    if (errorNode) errorNode.textContent = '标签列表不合法，无法加入抽取器';
    return;
  }
  try {
    window.parent.postMessage(message, location.origin);
    if (errorNode) errorNode.textContent = '';
    toast('已发送 ' + normalized.tags.length + ' 个标签到抽取器');
  } catch (e) {
    if (errorNode) errorNode.textContent = '加入抽取器失败';
  }
}

/* ---------------- 导入与 Anima ---------------- */

function openImportDialog() {
  if (!statusCanWrite()) { toast('只读账号不能导入'); return; }
  var dialog = $('#importDialog');
  renderAnimaMeta();
  if (dialog) {
    dialog.showModal();
    dialog.querySelector('.dialog-body').scrollTop = 0;
  }
}

async function importHf(offline) {
  var msg = $('#hfMsg');
  var body = {};
  if (offline) body.path = $('#hfPath').value.trim();
  else if ($('#hfPort').value) body.proxy_port = Number($('#hfPort').value);
  if (S.jobId) { msg.textContent = '已有导入任务'; return; }
  msg.textContent = '准备中…';
  $('#hfFetch').disabled = $('#hfOffline').disabled = true;
  try {
    var data = await api('anima-tags', {body:body});
    startJobPolling(data.job_id, msg);
  } catch (e) {
    msg.textContent = e.message || '启动失败';
    $('#hfFetch').disabled = $('#hfOffline').disabled = false;
  }
}

function closeDialogById(id) {
  var dialog = document.getElementById(id);
  if (dialog && dialog.open) dialog.close();
}

function renderAnimaMeta() {
  var host = $('#animaMeta');
  if (!host) return;
  clear(host);
  var anima = S.anima;
  if (!anima || !anima.imported) {
    host.appendChild(el('div', { class: 'hint', text: '当前未导入 Anima 词库。' }));
    return;
  }
  var meta = anima.meta || {};
  var counters = meta.counters || {};
  host.appendChild(el('div', { class: 'hint', text: '当前导入：' + (meta.source_file || '未知文件') + ' · ' + (meta.schema || '') }));
  host.appendChild(el('div', { class: 'hint', text: '段 ' + (counters.sections || 0) + ' · 字段 ' + (counters.fields || 0) +
    ' · 选项 ' + (counters.options || 0) + '（空值 ' + (counters.empty_options || 0) + '） · canon ' + (counters.canon_presets || 0) +
    ' · 导入时间 ' + formatTime(meta.imported_at) }));
  if (meta.generated_by) host.appendChild(el('div', { class: 'hint', text: 'generated_by：' + meta.generated_by }));
}

function readFileInto(input, textarea, limitBytes, errNode) {
  var file = input && input.files && input.files[0];
  if (!file) return;
  if (file.size > limitBytes) {
    if (errNode) errNode.textContent = '文件过大（上限 ' + Math.round(limitBytes / 1024 / 1024) + 'MB）';
    input.value = '';
    return;
  }
  var reader = new FileReader();
  reader.onload = function () {
    if (textarea) textarea.value = typeof reader.result === 'string' ? reader.result : '';
    if (errNode) errNode.textContent = '已读取文件：' + file.name;
  };
  reader.onerror = function () { if (errNode) errNode.textContent = '文件读取失败'; };
  reader.readAsText(file);
}

function formatStatsMessage(data) {
  if (!data) return '';
  if (data.target === 'anima_pools') {
    var c = data.counters || {};
    var lines = [
      (data.applied ? '已导入' : '预演') + ' Anima 词库：' + data.schema,
      '段 ' + (c.sections || 0) + ' · 字段 ' + (c.fields || 0) + ' · 选项 ' + (c.options || 0) +
        ' · 空值 ' + (c.empty_options || 0) + ' · canon ' + (c.canon_presets || 0)
    ];
    if (data.errors && data.errors.length) lines.push('提示：' + data.errors.join('；'));
    if (data.warnings && data.warnings.length) {
      lines.push('警告：' + data.warnings.map(function (w) { return (w.section_id || '') + '/' + (w.field_key || '') + ' ' + (w.label || ''); }).join('；'));
    }
    return lines.join('\n');
  }
  var s = data.stats || {};
  var out = [
    (data.applied ? '已导入' : '预演') + ' ' + (data.target || 'tags') + '（' + (data.format || '') + ' / ' + (data.mode || '') + '）',
    '标签 ' + (s.tags_processed || 0) + '（新增 ' + (s.new_tags || 0) + '，跳过 ' + (s.skipped_tags || 0) + '）',
    '译文 ' + (s.translations_processed || 0) + '（新增 ' + (s.new_translations || 0) + '，跳过 ' + (s.skipped_translations || 0) +
      '，丢弃占位 ' + (s.dropped_translations || 0) + '）',
    '裁决 ' + (s.decisions_processed || 0) + '（新增 ' + (s.new_decisions || 0) + '，跳过 ' + (s.skipped_decisions || 0) + '）'
  ];
  if (data.errors && data.errors.length) out.push('提示：' + data.errors.join('；'));
  return out.join('\n');
}

async function submitTagImport(dryRun, viaPath) {
  var msg = $(viaPath ? '#pathMsg' : '#importMsg');
  var format = $('#importFormat') ? $('#importFormat').value : 'auto';
  var mode = $('#importMode') ? $('#importMode').value : 'merge';
  var confirmReplace = $('#importConfirmReplace') ? $('#importConfirmReplace').checked : false;
  var body;
  if (viaPath) {
    body = { path: $('#importPath').value.trim(), format: format, mode: mode,
      confirm_replace: confirmReplace, dry_run: dryRun };
  } else {
    var text = $('#importText').value;
    if (!text.trim()) { if (msg) msg.textContent = '请先选择文件或粘贴文本'; return; }
    body = { text: text, format: format, mode: mode, confirm_replace: confirmReplace, dry_run: dryRun };
  }
  if (msg) msg.textContent = dryRun ? '正在预演…' : '正在提交导入…';
  try {
    var data = await api(viaPath ? 'import-path' : 'import', { body: body });
    if (msg) msg.textContent = formatStatsMessage(data);
    if (data.target === 'anima_pools' && data.applied) {
      clearAnimaSelection();
      await reloadAfterDataChange();
    } else if (data.job_id) {
      startJobPolling(data.job_id, msg);
    }
  } catch (e) {
    if (msg) msg.textContent = '失败：' + ((e && e.message) || '未知错误');
  }
}

async function submitAnimaImport(dryRun) {
  var msg = $('#animaMsg');
  var text = $('#animaText').value;
  if (!text.trim()) { if (msg) msg.textContent = '请先选择文件或粘贴 Anima JSON'; return; }
  if (!dryRun) {
    var now = Date.now();
    if (now > S.animaConfirmUntil) {
      S.animaConfirmUntil = now + 8000;
      if (msg) msg.textContent = '将替换当前 Anima 词库；请在 8 秒内再次点击「导入替换 Anima 词库」确认。';
      return;
    }
    S.animaConfirmUntil = 0;
  }
  if (msg) msg.textContent = dryRun ? '正在预演 Anima 词库…' : '正在导入 Anima 词库…';
  try {
    var data = await api('import', { body: { text: text, format: 'anima-pools', dry_run: dryRun } });
    if (msg) msg.textContent = formatStatsMessage(data);
    if (!dryRun && data.applied) {
      clearAnimaSelection();
      await reloadAfterDataChange();
    }
  } catch (e) {
    if (msg) msg.textContent = '失败：' + ((e && e.message) || '未知错误');
  }
}

function clearAnimaSelection() {
  var remove = [];
  S.selected.forEach(function (_v, key) { if (key.indexOf('anima:') === 0) remove.push(key); });
  remove.forEach(function (key) { S.selected.delete(key); });
  syncSelectionUI();
}

function stopJobTimer() {
  if (S.jobTimer) { clearTimeout(S.jobTimer); S.jobTimer = null; }
  S.jobId = null;
  $('#hfFetch').disabled = $('#hfOffline').disabled = false;
}

function startJobPolling(jobId, msgNode) {
  stopJobTimer();
  S.jobId = jobId;
  var box = $('#jobBox');
  var hf = msgNode === $('#hfMsg');
  if (box) {
    msgNode.after(box);
    box.hidden = false;
  }
  $('#hfFetch').disabled = $('#hfOffline').disabled = hf;
  function tick() {
    if (S.jobId !== jobId) return;
    api('jobs?id=' + encodeURIComponent(jobId)).then(function (job) {
      if (S.jobId !== jobId) return;
      var progress = $('#jobProgress');
      var text = $('#jobText');
      if (progress) {
        progress.max = Math.max(1, job.total || 1);
        progress.value = Math.min(progress.max, job.processed || 0);
      }
      if (text) text.textContent = '任务 ' + job.kind + '：' + job.status + ' / ' + job.phase +
        ' ' + (job.processed || 0) + '/' + (job.total || 0);
      if (hf && text) {
        var phase = {downloading:'读取词库',writing:'合并',indexing:'建立索引'}[job.phase] || '准备中';
        text.textContent = phase + (job.total > 1 ? ' ' + Math.floor(job.processed * 100 / job.total) + '%' : '…');
      }
      if (job.status === 'done' || job.status === 'error' || job.status === 'cancelled') {
        stopJobTimer();
        if (box) box.hidden = true;
        if (job.status === 'done' && hf) {
          msgNode.textContent = '已合并，新增 ' + job.result.new_tags.toLocaleString() + ' 条';
          toast(msgNode.textContent);
          S.primaryKind = 'catalog';
          closeDialogById('importDialog');
          reloadAfterDataChange();
        } else if (job.status === 'done') {
          if (msgNode) msgNode.textContent = formatStatsMessage(Object.assign({ applied: true, target: 'tags' }, job.result || {}));
          reloadAfterDataChange();
        } else if (job.status === 'error') {
          if (msgNode) msgNode.textContent = '任务失败：' + (job.error && job.error.message ? job.error.message : '未知错误');
          if (hf) { $('#hfNetwork').open = true; toast(msgNode.textContent); }
        } else if (msgNode) {
          msgNode.textContent = '任务已取消';
        }
        return;
      }
      S.jobTimer = setTimeout(tick, 500);
    }).catch(function (err) {
      if (S.jobId !== jobId) return;
      if (err && err.status === 401) { stopJobTimer(); return; }
      if (msgNode) msgNode.textContent = '读取任务失败：' + ((err && err.message) || '未知错误');
      S.jobTimer = setTimeout(tick, 500);
    });
  }
  tick();
}

async function cancelJob() {
  if (!S.jobId) return;
  try {
    await api('jobs/cancel', { body: { id: S.jobId } });
  } catch (e) {
    var msg = $('#importMsg');
    if (msg) msg.textContent = '取消失败：' + ((e && e.message) || '');
  }
}

async function reindex() {
  var msg = $('#pathMsg');
  try {
    var data = await api('reindex', { body: {} });
    startJobPolling(data.job_id, msg);
  } catch (e) {
    if (msg) msg.textContent = '失败：' + ((e && e.message) || '未知错误');
  }
}

async function reloadAfterDataChange() {
  try {
    var results = await Promise.all([api('status'), api('structure'), api('anima')]);
    S.status = results[0]; S.structure = results[1]; S.anima = results[2];
    S.rowCache.clear();
    S.reviewCache.clear();
    renderTop();
    renderNav();
    renderAnimaMeta();
    renderSelectionBar();
    if (S.primaryKind === 'catalog') {
      await openCatalog();
    } else if (S.primaryKind === 'anima') {
      var sectionId = S.animaSection && S.animaSection.id;
      var found = S.anima && S.anima.imported && S.anima.sections.find(function (s) { return s.id === sectionId; });
      if (found) selectAnimaSection(found); else renderSubs();
    } else if (S.primary) {
      await selectPrimary(S.primary);
    }
  } catch (e) {
    showNotice((e && e.message) || '刷新失败');
  }
}

function clearTagCache() {
  S.rowCache.clear();
  S.reviewCache.clear();
  S.rows = [];
  S.scope = null;
  S.generation++;
  stopReviewTimer();
  if (S.primaryKind === 'catalog') loadCatalog(0);
  else if (S.primaryKind === 'anima') {
    renderCards();
    setText('#statusText', '已清除缓存');
  } else if (S.primary && S.activeSub) {
    setText('#statusText', '已清除缓存');
    loadTags(true);
  }
}

function bindEvents() {
  var pickerParams = new URLSearchParams(location.search);
  if (pickerParams.get('picker') === 'extractor') {
    var ticket = pickerParams.get('ticket') || '';
    var valid = typeof ticket === 'string' && ticket.length >= 1 && ticket.length <= 64;
    S.picker = { ticket: ticket, ticketValid: valid };
    var bar = $('#pickerBar');
    if (bar) { bar.hidden = false; bar.textContent = valid ? '从「画师与图鉴」选择标签后点击「加入抽取器」，将加入抽取器编辑框。' : 'picker ticket 不合法：请在抽取器内通过「从图鉴加入」重新打开。'; }
    var sendTop = $('#btnSendTop');
    if (sendTop) sendTop.hidden = true;
    var sendSel = $('#btnSendSel');
    if (sendSel) sendSel.hidden = true;
    var pickSel = $('#btnPickSel');
    if (pickSel) pickSel.hidden = false;
  }

  $('#btnReload').addEventListener('click', function () {
    S.rowCache.clear();
    S.reviewCache.clear();
    reloadAfterDataChange();
  });
  $('#btnImport').addEventListener('click', openImportDialog);
  $('#hfFetch').addEventListener('click', function () { importHf(false); });
  $('#hfOffline').addEventListener('click', function () { importHf(true); });
  $('#catalogPrev').addEventListener('click', function () { loadCatalog(S.offset - 60); });
  $('#catalogNext').addEventListener('click', function () { loadCatalog(S.offset + 60); });
  $('#btnSendTop').addEventListener('click', openSendDialog);
  $('#btnSendSel').addEventListener('click', openSendDialog);
  $('#btnPickSel').addEventListener('click', pickerSend);
  $('#btnCopyAll').addEventListener('click', copySelected);
  $('#btnClearSel').addEventListener('click', function () {
    S.selected.clear();
    $('#selError').textContent = '';
    syncSelectionUI();
  });
  $('#btnClearCache').addEventListener('click', clearTagCache);
  $('#subFilter').addEventListener('input', function (ev) { S.subFilter = ev.target.value; renderSubs(); });
  $('#poolFilter').addEventListener('input', function (ev) {
    S.searchTerm = ev.target.value;
    if (S.primaryKind === 'catalog') {
      ++S.generation;
      clearTimeout(S.searchTimer);
      S.searchTimer = setTimeout(function () { loadCatalog(0); }, 230);
      return;
    }
    renderCards();
    if (S.primaryKind !== 'anima') {
      updateStatusCounts(filteredRows());
      renderBadges(filteredRows());
    }
  });
  var importFile = $('#importFile');
  if (importFile) importFile.addEventListener('change', function () {
    readFileInto(importFile, $('#importText'), 8 * 1024 * 1024, $('#importMsg'));
  });
  var animaFile = $('#animaFile');
  if (animaFile) animaFile.addEventListener('change', function () {
    readFileInto(animaFile, $('#animaText'), 4 * 1024 * 1024, $('#animaMsg'));
  });
  $('#btnImportDry').addEventListener('click', function () { submitTagImport(true, false); });
  $('#btnImportApply').addEventListener('click', function () { submitTagImport(false, false); });
  $('#btnPathDry').addEventListener('click', function () { submitTagImport(true, true); });
  $('#btnPathApply').addEventListener('click', function () { submitTagImport(false, true); });
  $('#btnReindex').addEventListener('click', reindex);
  $('#btnJobCancel').addEventListener('click', cancelJob);
  $('#btnAnimaDry').addEventListener('click', function () { submitAnimaImport(true); });
  $('#btnAnimaApply').addEventListener('click', function () { submitAnimaImport(false); });
  $('#btnSendConfirm').addEventListener('click', confirmSend);

  Array.prototype.forEach.call(document.querySelectorAll('[data-close]'), function (btn) {
    btn.addEventListener('click', function () { closeDialogById(btn.dataset.close); });
  });
  ['importDialog', 'sendDialog', 'decisionDialog'].forEach(function (id) {
    var dialog = document.getElementById(id);
    if (dialog) dialog.addEventListener('click', function (ev) {
      if (ev.target === dialog) dialog.close();
    });
  });
  window.addEventListener('beforeunload', function () {
    stopReviewTimer();
    stopJobTimer();
  });
}

async function boot() {
  bindEvents();
  try {
    var results = await Promise.all([api('status'), api('structure'), api('anima')]);
    S.status = results[0]; S.structure = results[1]; S.anima = results[2];
    renderTop();
    renderNav();
    renderAnimaMeta();
    renderSelectionBar();
    await openCatalog();
  } catch (e) {
    var message = (e && e.message) || '加载失败';
    showNotice(message);
    setTopStatus('加载失败：' + message);
    setText('#statusText', '加载失败：' + message);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}
