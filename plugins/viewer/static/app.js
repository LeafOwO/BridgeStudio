/* 内置图库查看器：输出目录 + 画风库/上传图，前后切换 / 缩放 / 旋转。 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }
  function setText(node, text) { if (node) node.textContent = text == null ? '' : String(text); }
  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }

  // 令牌只用于服务端换取 HttpOnly cookie；页面不再保留或扩散 URL 里的 ?t=。
  var TOKEN = '';
  try {
    var bootUrl = new URL(location.href);
    if (bootUrl.searchParams.has('t')) {
      bootUrl.searchParams.delete('t');
      history.replaceState(history.state || null, '', bootUrl.pathname + (bootUrl.search || '') + bootUrl.hash);
    }
  } catch (e) { /* 忽略旧浏览器 */ }

  function withToken(url) {
    if (!url) return '';
    if (!TOKEN || /^(data:|blob:)/i.test(url)) return url;
    try {
      var u = new URL(url, location.origin);
      if (u.origin !== location.origin) return url;
      if (!u.searchParams.has('t')) u.searchParams.set('t', TOKEN);
      return u.pathname + '?' + u.searchParams.toString() + u.hash;
    } catch (e) { return url; }
  }

  function revokeLocalUrls() {
    if (!state || !Array.isArray(state.items)) return;
    state.items.forEach(function (row) {
      if (row && row.localFile && typeof row.url === 'string' && row.url.indexOf('blob:') === 0) {
        try { URL.revokeObjectURL(row.url); } catch (e) { /* ignore */ }
      }
    });
  }
  window.addEventListener('beforeunload', revokeLocalUrls);

  function toast(msg) {
    var t = $('toast');
    if (!t) return;
    t.textContent = msg == null ? '' : String(msg);
    t.classList.add('on');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { t.classList.remove('on'); }, 2400);
  }

  function status(msg, bad) {
    var node = $('status');
    if (!node) return;
    node.textContent = msg == null ? '' : String(msg);
    node.classList.toggle('bad', !!bad);
  }

  function apiJson(path) {
    return fetch(path, { credentials: 'same-origin', cache: 'no-store' }).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (json) {
        if (!res.ok || !json || json.ok === false) {
          var err = (json && json.error) || {};
          var e = new Error(err.message || ('HTTP ' + res.status));
          e.code = err.code || ('http_' + res.status);
          throw e;
        }
        return json.data;
      });
    });
  }

  function apiPost(path, body, signal) {
    return fetch(path, {
      signal,
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (json) {
        if (!res.ok || !json || json.ok === false) {
          var err = (json && json.error) || {};
          var e = new Error(err.message || ('HTTP ' + res.status));
          e.code = err.code || ('http_' + res.status);
          e.data = json && json.data;
          throw e;
        }
        return json.data;
      });
    });
  }

  function baseName(path) {
    var text = String(path || '').replace(/\\/g, '/');
    return text.split('/').pop() || text;
  }

  function sourceLabel(src) {
    return src === 'output' ? '出图输出' : src === 'vault' ? '画风库' : src === 'upload' ? '上传图' : '链接';
  }

  function isVideo(name, url) {
    return /\.(mp4|webm|mkv|mov)(\?|$)/i.test(String(name || url || ''));
  }

  function normalizeOutput(row) {
    return {
      name: row.name || baseName(row.path),
      url: row.url,
      path: row.path,
      relative: row.relative || '', scope: row.scope, favorite: !!row.favorite,
      vault_path: '',
      source: 'output',
      kind: isVideo(row.name, row.url) ? 'video' : 'image',
      mtime: Number(row.mtime || 0)
    };
  }

  function normalizeVault(row) {
    return {
      name: row.name || baseName(row.path),
      url: row.url,
      path: row.path,
      scope: row.scope,
      vault_path: row.vault_path || '',
      source: row.kind === 'upload' ? 'upload' : 'vault',
      kind: isVideo(row.name, row.url) ? 'video' : 'image',
      mtime: Number(row.mtime || 0)
    };
  }

  var state = {
    items: [],
    filtered: [],
    index: -1,
    fit: true,
    zoom: 1,
    rotate: 0,
    queryPath: ''
  };

  const notes = window.BridgeAnnotations;
  const noteSlot = document.createElement('span');
  if (notes) {
    $('btnFit').parentNode.append(noteSlot);
    notes.indexLink($('sourceFilter').parentNode,'gallery');
  }
  function tools(item) {
    if (!notes || !item.scope || item.localFile) return;
    const getText = async () => {
      const meta = (metaState.item === item && metaState.data) ||
        await apiPost(withToken('/api/intake/scan'),{path:item.path});
      return [meta.positive,meta.negative].filter(Boolean).join(String.fromCharCode(10));
    };
    const onJump = () => applyFilter(item);
    if (item.source === 'output' && item.relative) return notes.gallery(item,getText,onJump);
    if (['vault','upload'].includes(item.source)) return {type:item.source,
      id:notes.key(item.scope,item.path),title:item.name,getText,onJump};
  }
  async function jumpToNote(jump, turn) {
    const [scope,file] = jump.parts;
    try {
      let item;
      if (jump.type === 'gallery') {
        const data = await apiJson(withToken('/api/images?file='+encodeURIComponent(file)));
        const row = data.items.find(r=>r.relative===file && (r.scope||data.scope)===scope);
        if (row?.kind==='image') item=normalizeOutput({...row,scope});
      } else if (['vault','upload'].includes(jump.type)) {
        const query = new URLSearchParams({type:jump.type,library:scope,key:file});
        item=normalizeVault(await apiJson(withToken('/api/intake/locate?'+query)));
      }
      if(turn!==listVersion) return;
      if (!item) return status('图片已移动、输出根已切换或此媒体不支持预览',true);
      const existing=state.items.find(i=>tools(i)?.id===jump.id && tools(i)?.type===jump.type);
      if (!existing) state.items.unshift(item);
      $('sourceFilter').value='all'; $('findImage').value=''; $('metaPanel').hidden=false;
      applyFilter(existing || item);
      document.querySelector('.item.active')?.scrollIntoView({block:'nearest'});
    } catch (e) { if(turn===listVersion) status(e.message,true); }
  }

  function itemElement(item, idx) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'item' + (idx === state.index ? ' active' : '');
    btn.dataset.index = String(idx);
    btn.title = item.name + '\n' + sourceLabel(item.source);

    var img = document.createElement('img');
    img.className = 'thumb';
    img.alt = '';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.src = withToken(item.thumb || item.url);
    img.addEventListener('error', function () {
      img.style.visibility = 'hidden';
    });
    btn.appendChild(img);

    var meta = document.createElement('span');
    meta.className = 'item-meta';
    var name = document.createElement('span');
    name.className = 'item-name';
    name.textContent = item.name;
    var src = document.createElement('span');
    src.className = 'item-src';
    src.textContent = sourceLabel(item.source);
    meta.appendChild(name);
    meta.appendChild(src);
    const info = tools(item);
    if (info) notes.mount(meta,{...info,badge:true});
    btn.appendChild(meta);

    btn.addEventListener('click', function () { select(idx); });
    return btn;
  }

  function renderList() {
    var list = $('list');
    if (!list) return;
    clear(list);
    if (!state.filtered.length) {
      if ($('empty')) $('empty').hidden = false;
      setText($('countBadge'), '0 张');
      return;
    }
    if ($('empty')) $('empty').hidden = true;
    setText($('countBadge'), state.filtered.length + ' 张');
    var fragment = document.createDocumentFragment();
    state.filtered.forEach(function (item, idx) {
      fragment.appendChild(itemElement(item, idx));
    });
    list.appendChild(fragment);
  }

  function applyFilter(wanted) {
    const previous = wanted?.url ? wanted : current();
    const filter = $('sourceFilter').value;
    const text = $('findImage').value.trim().toLowerCase();
    state.filtered = state.items.filter(item => (filter === 'all' || item.source === filter) &&
      (item.relative || item.name || '').toLowerCase().includes(text));
    const index = previous ? state.filtered.findIndex(item => item.url === previous.url) : -1;
    state.index = index >= 0 ? index : state.filtered.length ? 0 : -1;
    renderList();
    if (state.index >= 0) select(state.index, true);
    else {
      // 空筛选时别把上一张图的元数据留在侧栏
      invalidateMeta();
      metaState.item = null;
      metaState.data = null;
      if (typeof renderMeta === 'function') renderMeta();
      showEmpty('没有可显示的图片');
    }
  }

  function showEmpty(msg) {
    noteSlot.replaceChildren();
    var img = $('photo');
    if (img) { img.hidden = true; img.removeAttribute('src'); }
    if ($('stageEmpty')) {
      $('stageEmpty').hidden = false;
      $('stageEmpty').textContent = msg || '选择左侧图片，或把图片拖进来';
    }
    setText($('fileName'), '-');
    setText($('fileInfo'), '');
    setText($('posLabel'), '0 / 0');
  }

  function applyTransform() {
    var stage = $('stage');
    if (!stage) return;
    stage.classList.toggle('fit', state.fit);
    stage.classList.toggle('actual', !state.fit);
    var scale = state.zoom;
    var transform = 'scale(' + scale + ') rotate(' + state.rotate + 'deg)';
    var photo = $('photo');
    if (photo) photo.style.transform = transform;
    setText($('zoomLabel'), Math.round(scale * 100) + '%');
  }

  function select(index, silent) {
    if (index < 0 || index >= state.filtered.length) return;
    state.index = index;
    var item = state.filtered[index];
    state.zoom = 1;
    state.rotate = 0;
    state.fit = true;
    applyTransform();

    var img = $('photo');
    var stageEmpty = $('stageEmpty');
    if (stageEmpty) stageEmpty.hidden = true;

    if (img) {
      img.hidden = false;
      img.alt = item.name;
      img.src = withToken(item.url);
    }

    setText($('fileName'), item.name);
    noteSlot.replaceChildren();
    const info = tools(item);
    if (info) notes.mount(noteSlot,info);
    var bits = [sourceLabel(item.source)];
    if (item.mtime) {
      try { bits.push(new Date(item.mtime * 1000).toLocaleString()); } catch (e) {}
    }
    if (item.localFile) bits.push('临时查看 · 点击导入才归档');
    else if (item.path) bits.push(item.path);
    setText($('fileInfo'), bits.join(' · '));
    setText($('posLabel'), (index + 1) + ' / ' + state.filtered.length);
    var dl = $('btnDownload');
    if (dl) {
      var dlHref = safeMediaUrl(withToken(item.url));
      if (dlHref) {
        dl.href = dlHref;
        dl.setAttribute('download', item.name);
      } else {
        dl.removeAttribute('href');
        dl.removeAttribute('download');
      }
    }
    var prev = $('btnPrev');
    var next = $('btnNext');
    if (prev) prev.disabled = index <= 0;
    if (next) next.disabled = index >= state.filtered.length - 1;
    var rows = document.querySelectorAll('.item');
    Array.prototype.forEach.call(rows, function (node) {
      node.classList.toggle('active', Number(node.dataset.index) === index);
    });
    status('');
    var panel = $('metaPanel');
    if (panel && !panel.hidden) loadMeta(item);
    else { invalidateMeta(); metaState.item = item; metaState.data = null; }
    if (!silent) {
      var active = document.querySelector('.item.active');
      if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
    }
  }

  function step(delta) {
    if (!state.filtered.length) return;
    var next = state.index + delta;
    if (next < 0) next = 0;
    if (next >= state.filtered.length) next = state.filtered.length - 1;
    select(next);
    renderList();
    var active = document.querySelector('.item.active');
    if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
  }

  function safeMediaUrl(raw) {
    var text = String(raw == null ? '' : raw).trim();
    if (!text) return '';
    if (window.BridgeSDK && typeof window.BridgeSDK.safeUrl === 'function') {
      return String(window.BridgeSDK.safeUrl(text, { allowData: true, allowBlob: true, allowExternal: false }) || '');
    }
    if (/^blob:/i.test(text) || /^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(text)) return text;
    if (/^\/(?!\/)/.test(text) && !/[\u0000-\u001f\\]/.test(text)) return text;
    return '';
  }

  function directItem(pathOrUrl) {
    var value = String(pathOrUrl || '').trim();
    if (!value) return null;
    var url;
    if (/^https?:/i.test(value) || /^\/(?!\/)/.test(value)) {
      url = safeMediaUrl(value);
      if (!url) return null;
    } else {
      url = /(^|\/)(libraries|uploads|@style-image)\//i.test(value)
        ? '/api/intake/file?path=' + encodeURIComponent(value)
        : '/api/image?path=' + encodeURIComponent(value);
    }
    var name = baseName(value);
    if (isVideo(name, url)) return null;  // 查看器只处理图片
    return {
      name: name, url: url, path: value, vault_path: '',
      source: 'link', kind: 'image', mtime: 0
    };
  }

  function findQueryItem(items) {
    var params = new URLSearchParams(location.search);
    var direct = params.get('url');
    if (direct) {
      var item = directItem(direct);
      if (item) items.unshift(item);
      return item;
    }
    var path = params.get('path');
    if (!path) return null;
    state.queryPath = path;
    var key = String(path).replace(/\\/g, '/').toLowerCase();
    var hit = items.filter(function (item) {
      return [item.path, item.vault_path, item.name].some(function (v) {
        return String(v || '').replace(/\\/g, '/').toLowerCase() === key;
      });
    })[0];
    if (hit) return hit;
    var fallback = directItem(path);
    if (fallback) items.unshift(fallback);
    return fallback;
  }

  function mergeItems(output, vault) {
    var items = [];
    var seen = Object.create(null);
    (output || []).forEach(function (row) {
      var item = normalizeOutput(row);
      if (item.kind === 'video') return;
      var key = metaKey(item);
      if (!seen[key]) { seen[key] = 1; items.push(item); }
    });
    (vault || []).forEach(function (row) {
      var item = normalizeVault(row);
      if (item.kind === 'video') return;
      var key = metaKey(item);
      if (!seen[key]) { seen[key] = 1; items.push(item); }
    });
    items.sort(function (a, b) { return b.mtime - a.mtime; });
    return items;
  }

  let listVersion = 0, locateVersion = 0, pendingFile = '', loading = false, firstLoad = true;
  async function locate(file) {
    const request = ++locateVersion;
    pendingFile = file;
    if (loading) return;
    pendingFile = '';
    let hit = state.items.find(item => item.relative === file);
    if (!hit) {
      try {
        const data = await apiJson(withToken('/api/images?file=' + encodeURIComponent(file)));
        if (request !== locateVersion) return;
        const row = data.items.find(row => row.relative === file && row.kind === 'image');
        if (!row) return status('输出图已移动或不存在', true);
        hit = normalizeOutput(row);
        state.items.unshift(hit);
      } catch (e) { if (request === locateVersion) status(e.message, true); return; }
    }
    $('sourceFilter').value = 'all';
    $('findImage').value = '';
    $('metaPanel').hidden = false;
    applyFilter(hit);
    document.querySelector('.item.active')?.scrollIntoView({block:'nearest'});
  }

  function load() {
    const turn = ++listVersion;
    loading = true;
    ++locateVersion;
    invalidateMeta();
    metaState.cache = Object.create(null);
    status('加载中…');
    var tasks = [
      apiJson(withToken('/api/images?limit=200')).then(function (d) {
        return (d?.items || []).map(row => ({...row,scope:row.scope || d.scope}));
      }).catch(function (e) {
        if (e.code !== 'forbidden' && e.code !== 'unauthorized' && e.code !== 'http_403' && e.code !== 'http_401') {
          status('输出目录读取失败：' + e.message, true);
        }
        return [];
      }),
      apiJson(withToken('/api/intake/gallery?limit=200')).then(function (d) {
        return (d && d.items) || [];
      }).catch(function () { return []; })
    ];
    Promise.all(tasks).then(function (rows) {
      if (turn !== listVersion) return;
      loading = false;
      state.items = state.items.filter(row => row.localFile).concat(mergeItems(rows[0], rows[1]));
      const wanted = firstLoad ? findQueryItem(state.items) : null;
      const initial = firstLoad;
      firstLoad = false;
      if (pendingFile) return locate(pendingFile);
      applyFilter(wanted);
      const jump = initial && notes?.target();
      if (jump) jumpToNote(jump,turn);
      if (!state.items.length) status('没有图片：出图目录为空，画风库也没有样图');
      else status('共 ' + state.items.length + ' 张');
      try {
        var params = new URLSearchParams(location.search);
        if (initial && $('metaPanel').hidden && params.get('meta') === '1') {
          toggleMeta();
          var tab = params.get('metatab');
          if (tab) setMetaTab(tab);
        }
      } catch (e) { /* ignore */ }
    }).catch(function (e) {
      if (turn !== listVersion) return;
      loading = false;
      status('加载失败：' + (e.message || e), true);
      showEmpty('加载失败');
    });
  }

  function copyText(text, label) {
    if (!text) { toast('没有可复制的' + (label || '内容')); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast('已复制' + (label || '')); })
        .catch(function () { toast('复制失败'); });
      return;
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('已复制' + (label || '')); } catch (e) { toast('复制失败'); }
    document.body.removeChild(ta);
  }

  function current() {
    return state.index >= 0 ? state.filtered[state.index] : null;
  }

  /* ---------------- 元数据（intake / Image Meta Inspector 同源解析） ---------------- */

  var metaState = { item: null, data: null, tab: 'overview', cache: Object.create(null), seq: 0 };

  function stripLora(text) {
    return String(text || '')
      .replace(/<lora:[^>]*>/gi, ' ')
      .replace(/[ \t]+/g, ' ')
      .replace(/\s+,/g, ',')
      .trim();
  }

  function loraTags(meta) {
    var out = [];
    (meta && Array.isArray(meta.groups) ? meta.groups : []).forEach(function (group) {
      (group && Array.isArray(group.loras) ? group.loras : []).forEach(function (lora) {
        if (!lora || lora.active === false) return;
        var name = String(lora.name || '').trim();
        if (!name) return;
        var mw = Number(lora.model_weight);
        var cw = Number(lora.clip_weight);
        var tag = '<lora:' + name + ':' + (Number.isFinite(mw) ? mw.toFixed(2) : '1.00');
        if (Number.isFinite(cw) && Number.isFinite(mw) && Math.abs(cw - mw) > 1e-9) {
          tag += ':' + cw.toFixed(2);
        }
        out.push(tag + '>');
      });
    });
    return out.join(' ');
  }

  function loraRows(meta) {
    var out = [];
    (meta && Array.isArray(meta.groups) ? meta.groups : []).forEach(function (group) {
      (group && Array.isArray(group.loras) ? group.loras : []).forEach(function (lora) {
        if (!lora || lora.active === false) return;
        var name = String(lora.name || '').trim();
        if (!name) return;
        var mw = Number(lora.model_weight);
        var cw = Number(lora.clip_weight);
        var row = name + ':' + (Number.isFinite(mw) ? mw.toFixed(2) : '1.00');
        if (Number.isFinite(cw) && Number.isFinite(mw) && Math.abs(cw - mw) > 1e-9) {
          row += ':' + cw.toFixed(2);
        }
        out.push(row);
      });
    });
    return out.join('\n');
  }

  function metaOverview(meta) {
    if (!meta) return '';
    var lines = [];
    lines.push('来源: ' + (meta.source || 'unknown'));
    var size = Array.isArray(meta.size) ? meta.size : [];
    var orient = size.length === 2 ? (size[0] > size[1] ? '横版' : size[0] < size[1] ? '竖版' : '方图') : '';
    lines.push('尺寸: ' + (size.length === 2 ? size[0] + ' × ' + size[1] + (orient ? '（' + orient + '）' : '') : '未知'));
    var model = meta.model && typeof meta.model === 'object' ? meta.model : {};
    lines.push('底模: ' + (model.unet || model.clip || '未标注'));
    var groups = Array.isArray(meta.groups) ? meta.groups : [];
    var loraCount = groups.reduce(function (n, g) {
      return n + (g && Array.isArray(g.loras) ? g.loras.filter(function (l) { return l && l.active !== false; }).length : 0);
    }, 0);
    lines.push('LoRA: ' + loraCount + ' 个' + (groups.length ? '（' + groups.length + ' 段）' : ''));
    var sampler = meta.sampler && typeof meta.sampler === 'object' ? meta.sampler : {};
    var s = [];
    ['steps', 'cfg', 'sampler', 'scheduler', 'seed'].forEach(function (key) {
      const value = key === 'seed' ? sampler.seed_text ?? sampler.seed : sampler[key];
      if (value != null && value !== '') s.push(key + '=' + value);
    });
    lines.push('采样: ' + (s.length ? s.join(' ') : '未解析'));
    var warnings = Array.isArray(meta.warnings) ? meta.warnings : [];
    if (warnings.length) lines.push('警告: ' + warnings.join('; '));
    return lines.join('\n');
  }

  function metaTextFor(tab) {
    var meta = metaState.data;
    if (!meta) return '';
    if (tab === 'overview') return metaOverview(meta);
    if (tab === 'positive') return stripLora(meta.positive) || '（空）';
    if (tab === 'negative') return String(meta.negative || '') || '（空）';
    if (tab === 'lora') return loraTags(meta) || '（无 LoRA）';
    if (tab === 'params') {
      return JSON.stringify({
        source: meta.source,
        model: meta.model,
        sampler: meta.sampler,
        size: meta.size,
        warnings: meta.warnings
      }, null, 2);
    }
    return JSON.stringify(meta, null, 2);
  }

  function renderMeta() {
    var text = $('metaText');
    var hint = $('metaHint');
    var meta = metaState.data;
    if (!meta) {
      if (text) text.textContent = metaState.item ? '正在解析元数据…' : '选择左侧图片';
      if (hint) hint.textContent = '';
      return;
    }
    if (text) text.textContent = metaTextFor(metaState.tab);
    if (hint) {
      var labels = { overview: '概览', positive: '正向', negative: '负向', lora: 'LoRA', params: '参数', json: '完整 JSON' };
      var base = '分类：' + (labels[metaState.tab] || metaState.tab);
      base += meta.ok === false ? ' · 解析未完成/无元数据' : ' · 点「复制当前」复制本页';
      hint.textContent = base;
    }
  }

  function metaKey(item) {
    if (item?.scope) return JSON.stringify([item.source, item.scope, item.path || item.url]);
    return String(item?.source || '') + '::' + String(item?.path || item?.url || '');
  }

  function invalidateMeta() {
    ++metaState.seq;
    metaState.request?.abort();
    metaState.request = null;
    return metaState.seq;
  }
  function loadMeta(item) {
    const seq = invalidateMeta();
    metaState.item = item || null;
    metaState.data = null;
    if (!item) { renderMeta(); return; }
    if (item.meta) {
      if (item.meta.sampler?.seed_text != null) item.meta.sampler.seed = item.meta.sampler.seed_text;
      metaState.data = item.meta;
      renderMeta();
      return;
    }
    if (!item.path) {
      metaState.data = { ok: false, source: 'url', warnings: ['没有本地路径，无法解析元数据'], positive: '', negative: '', groups: [], size: [] };
      renderMeta();
      return;
    }
    var path = String(item.path);
    var key = metaKey(item) + ':' + item.mtime;
    if (metaState.cache[key]) {
      metaState.data = metaState.cache[key];
      renderMeta();
      return;
    }
    metaState.request = new AbortController();
    renderMeta();
    apiPost(withToken('/api/intake/scan'), { path: path }, metaState.request.signal).then(function (data) {
      if (seq !== metaState.seq) return;
      metaState.data = data || { ok: false, warnings: ['空响应'], positive: '', negative: '', groups: [], size: [] };
      if (data && data.ok !== false) {
        if (data.sampler?.seed_text) data.sampler.seed = data.sampler.seed_text;
        const keys = Object.keys(metaState.cache);
        if (keys.length >= 48) delete metaState.cache[keys[0]];
        metaState.cache[key] = data;
      }
      renderMeta();
    }).catch(function (error) {
      if (seq !== metaState.seq) return;
      metaState.data = {
        ok: false, source: 'error', warnings: [String(error.message || error)],
        positive: '', negative: '', groups: [], size: []
      };
      renderMeta();
      if ($('metaHint')) $('metaHint').textContent = '元数据解析失败：' + (error.message || error);
    });
  }

  function setMetaTab(tab) {
    metaState.tab = tab || 'overview';
    Array.prototype.forEach.call(document.querySelectorAll('.metatab'), function (btn) {
      btn.classList.toggle('active', btn.dataset.metatab === metaState.tab);
    });
    renderMeta();
  }

  function toggleMeta() {
    var panel = $('metaPanel');
    if (!panel) return;
    panel.hidden = !panel.hidden;
    if (panel.hidden) invalidateMeta();
    if (!panel.hidden) {
      if (metaState.data && metaState.data.ok !== false && metaState.item === current()) renderMeta();
      else loadMeta(current());
    }
  }

  function currentMeta() {
    return metaState.data && metaState.item === current() ? metaState.data : null;
  }

  function downloadText(name, text, mime) {
    var blob = new Blob([text], { type: mime || 'text/plain;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function exportJson() {
    var meta = currentMeta();
    if (!meta) { toast('还没有元数据'); return; }
    var item = current();
    downloadText((item && item.name || 'metadata') + '.json', JSON.stringify(meta, null, 2), 'application/json;charset=utf-8');
  }

  function exportTxt() {
    var meta = currentMeta();
    if (!meta) { toast('还没有元数据'); return; }
    var parts = [];
    var p = stripLora(meta.positive);
    var n = String(meta.negative || '');
    var l = loraTags(meta);
    if (p) parts.push('正向提示词\n' + p);
    if (n) parts.push('负向提示词\n' + n);
    if (l) parts.push('LoRA\n' + l);
    if (!parts.length) parts.push('（没有提示词）');
    var item = current();
    downloadText((item && item.name || 'prompt') + '.txt', parts.join('\n\n'), 'text/plain;charset=utf-8');
  }

  function pushNode() {
    var meta = currentMeta();
    var item = current();
    if (!meta || !item) { toast('还没有元数据'); return; }
    var fields = {
      positive: meta.positive || '',
      negative: meta.negative || '',
      lora_rows: loraRows(meta),
      settings: metaTextFor('params'),
      overview: metaOverview(meta),
      extra_metadata: JSON.stringify(meta, null, 2)
    };
    apiPost(withToken('/api/intake/push-node'), { source: 'viewer', title: item.name, fields: fields })
      .then(function (data) {
        var names = data && Array.isArray(data.fields) ? data.fields.join(' / ') : '';
        toast('已推到 Image Meta Inspector' + (names ? '：' + names : ''));
      })
      .catch(function (error) {
        toast('推送失败：' + (error.message || error));
      });
  }

  function updateImportButtons() {
    [['btnImportPrompt', 'promptLibSelect'], ['btnImportStyle', 'styleLibSelect']].forEach(function (pair) {
      var btn = $(pair[0]);
      var select = $(pair[1]);
      if (btn) btn.disabled = !(select && select.value);
    });
  }

  function fillLibSelect(sel, libs, defaults, type) {
    if (!sel) return;
    var current = String(sel.value || '');
    clear(sel);
    if (!libs.length) {
      var empty = document.createElement('option');
      empty.value = '';
      empty.textContent = type === 'style-md' ? '（没有可用画风库）' : '（没有可用提示词库）';
      sel.appendChild(empty);
      updateImportButtons();
      return;
    }
    libs.forEach(function (lib) {
      var option = document.createElement('option');
      option.value = String(lib.id || '');
      option.textContent = String(lib.name || lib.id || '') +
        (String((defaults || {})[type] || '') === String(lib.id || '') ? '（默认）' : '');
      sel.appendChild(option);
    });
    var keep = libs.filter(function (lib) { return String(lib.id || '') === current; })[0];
    var fallback = String((defaults || {})[type] || '') || String(libs[0].id || '');
    sel.value = keep ? current : fallback;
    updateImportButtons();
  }

  function loadIntakeLibraries() {
    return apiJson(withToken('/api/intake/libraries')).then(function (data) {
      var libs = (data && data.libraries) || [];
      var defaults = (data && data.defaults) || {};
      fillLibSelect($('promptLibSelect'), libs.filter(function (lib) {
        return lib && lib.type === 'prompt-json' && lib.enabled !== false;
      }), defaults, 'prompt-json');
      fillLibSelect($('styleLibSelect'), libs.filter(function (lib) {
        return lib && lib.type === 'style-md' && lib.enabled !== false;
      }), defaults, 'style-md');
    }).catch(function (error) {
      // 独立/旧版框架没有 /api/intake/libraries：保留 prompt / style 默认落点；
      // 401/5xx 不能静默，否则用户只看到空下拉不知道为什么
      updateImportButtons();
      if (error && error.code !== 'not_found' && error.code !== 'http_404') {
        toast('库清单加载失败：' + (error.message || error));
      }
    });
  }

  function importMeta(target) {
    var item = current();
    if (!item || !item.path) { toast('没有可导入的本地路径'); return; }
    const targets = (target === 'both' ? ['prompt', 'style'] : [target]).map(kind => {
      const select = $(kind + 'LibSelect');
      return select && select.value;
    });
    if (targets.some(id => !id)) return toast('请先选择可用的目标库');
    const libName = target === 'both' ? '提示词和画风库' : $(target + 'LibSelect').selectedOptions[0].textContent;
    const source = item.localFile ? readFileBase64(item.localFile).then(data_b64 => ({data_b64}))
      : Promise.resolve(item.upload ? {upload:item.upload} : {path:item.path});
    source.then(body => apiPost(withToken('/api/intake/import'), {...body, targets}))
      .then(function (data) {
        var results = data && Array.isArray(data.results) ? data.results : [];
        if (data.asset && results.some(r => !r.ok && !r.duplicate)) {
          toast('资源 #' + data.asset.id + ' 已归档，部分目标或兼容导出失败');
          return;
        }
        var added = results.filter(function (r) {
          return r && r.ok && !r.skipped && !r.updated;
        }).length;
        var changed = results.filter(function (r) { return r && r.updated; })[0];
        var first = results[0] || {};
        if (added) toast('已导入' + (libName ? '「' + libName + '」' : (target === 'style' ? '画风库' : '提示词库')));
        else if (changed) toast(changed.message || '已存在，仅补上缺失样图');
        else if (first.duplicate) toast(first.message || '与现有库完全一致，已跳过录入');
        else if (results.some(function (r) { return r && r.ok; })) {
          toast('已存在，跳过录入');
        } else toast('导入失败：' + (first.error || '未知错误'));
      })
      .catch(function (error) {
        toast('导入失败：' + (error.message || error));
      });
  }

  /* ---------------- 拖入图片：上传 → intake 解析 → 直接入库 ---------------- */

  var DROP_MAX_BYTES = 11 * 1024 * 1024;  // intake /api/intake/scan 的 data_b64 上限
  var dragDepth = 0;

  function isImageFile(file) {
    if (!file) return false;
    var type = String(file.type || '').toLowerCase();
    var name = String(file.name || '').toLowerCase();
    return /^image\/(png|jpeg|webp)$/.test(type) || /\.(png|jpe?g|webp)$/.test(name);
  }

  function hasFileDrag(ev) {
    var dt = ev && ev.dataTransfer;
    if (!dt) return false;
    var types = dt.types;
    if (!types) return false;
    for (var i = 0; i < types.length; i += 1) {
      if (types[i] === 'Files') return true;
    }
    return false;
  }

  function showDropOverlay(show) {
    var overlay = $('dropOverlay');
    if (overlay) overlay.hidden = !show;
  }

  function readFileBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var text = String(reader.result || '');
        var comma = text.indexOf(',');
        if (comma < 0) { reject(new Error('读取图片失败')); return; }
        resolve(text.slice(comma + 1));
      };
      reader.onerror = function () { reject(new Error('读取图片失败')); };
      reader.readAsDataURL(file);
    });
  }

  function ingestDropped(file) {
    if (!isImageFile(file)) {
      toast('只支持 png / jpg / webp 图片');
      return Promise.resolve();
    }
    if (file.size > DROP_MAX_BYTES) {
      toast('图片超过 11 MiB：请先复制到图库目录，再用路径导入');
      return Promise.resolve();
    }
    status('正在解析拖入图片：' + (file.name || '图片'));
    return readFileBase64(file).then(function (b64) {
      return apiPost('/api/intake/scan', {name:file.name || '', data_b64:b64, temporary:true});
    }).then(function (meta) {
      meta = meta || {};
      if (!meta.content_id) throw new Error('当前服务不支持临时查看');
      const existing = state.items.find(row => row.localFile && row.path === meta.content_id);
      const item = existing || {
        name:file.name || '临时图片', url:URL.createObjectURL(file), path:meta.content_id,
        localFile:file, vault_path:'', source:'upload', kind:'image', thumb:''
      };
      item.meta = meta;
      item.mtime = Date.now() / 1000;
      state.items = [item].concat(state.items.filter(row => row !== item));
      if ($('sourceFilter')) $('sourceFilter').value = 'all';
      $('findImage').value = '';
      applyFilter();
      var idx = state.filtered.indexOf(item);
      if (idx >= 0) select(idx);
      var panel = $('metaPanel');
      if (panel && panel.hidden) toggleMeta();
      var parsed = meta.ok === false ? '未解析到元数据' : '元数据已解析';
      status('拖入图片：' + item.name + ' · ' + parsed + '；右侧可直接入库');
      toast((existing ? '已刷新列表中的图片：' : '') + parsed + '：' + item.name);
    }).catch(function (error) {
      status('拖入图片失败：' + (error.message || error), true);
      toast('拖入图片失败：' + (error.message || error));
    });
  }

  function handleDroppedFiles(files) {
    var list = Array.prototype.slice.call(files || []);
    if (!list.length) { toast('没有可导入的图片'); return; }
    var images = list.filter(isImageFile);
    if (!images.length) { toast('只支持 png / jpg / webp 图片'); return; }
    if (images.length !== list.length) toast('已忽略非 png / jpg / webp 文件');
    var chain = Promise.resolve();
    images.forEach(function (file) {
      chain = chain.then(function () { return ingestDropped(file); });
    });
  }

  function wireDrop() {
    document.addEventListener('dragenter', function (ev) {
      if (!hasFileDrag(ev)) return;
      ev.preventDefault();
      dragDepth += 1;
      showDropOverlay(true);
    });
    document.addEventListener('dragover', function (ev) {
      if (!hasFileDrag(ev)) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'copy';
    });
    document.addEventListener('dragleave', function (ev) {
      if (!dragDepth && !hasFileDrag(ev)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth || !ev.relatedTarget) {
        dragDepth = 0;
        showDropOverlay(false);
      }
    });
    document.addEventListener('dragend', function () {
      dragDepth = 0;
      showDropOverlay(false);
    });
    document.addEventListener('drop', function (ev) {
      if (!hasFileDrag(ev)) return;
      ev.preventDefault();
      dragDepth = 0;
      showDropOverlay(false);
      handleDroppedFiles(ev.dataTransfer && ev.dataTransfer.files);
    });
    window.addEventListener('blur', function () { dragDepth = 0; showDropOverlay(false); });
    document.addEventListener('paste', function (ev) {
      var files = ev.clipboardData && ev.clipboardData.files;
      if (files && files.length) {
        ev.preventDefault();
        handleDroppedFiles(files);
      }
    });
  }

  function wire() {
    var photo = $('photo');
    if (photo) photo.addEventListener('error', function () {
      if (!photo.hidden) status('图片加载失败：' + (photo.getAttribute('src') || ''), true);
    });
    $('btnPick').addEventListener('click', function () {
      var picker = $('filePick');
      if (picker) picker.click();
    });
    $('filePick').addEventListener('change', function (ev) {
      var picker = ev.target;
      handleDroppedFiles(picker.files);
      picker.value = '';
    });
    $('btnRefresh').addEventListener('click', load);
    $('sourceFilter').addEventListener('change', applyFilter);
    $('findImage').addEventListener('input', applyFilter);
    $('sendStudio').hidden = window.parent === window;
    $('sendStudio').onclick = () => {
      const meta = currentMeta();
      if (!meta || meta.ok === false) return toast('暂无可用的元数据');
      const {steps, cfg, scheduler, seed, seed_text, denoise, sampler, sampler_name} = meta.sampler || {};
      const [width, height] = meta.size || [];
      const ticket = parent.beginBridgeEdit?.(document);
      if (!ticket) return;
      parent.postMessage({type:'bridge.edit', ticket, positive:meta.positive, negative:meta.negative,
        settings:{width,height,steps,cfg,scheduler,seed:seed_text ?? seed,denoise,sampler_name:sampler_name || sampler}}, location.origin);
    };
    window.addEventListener('message', e => {
      if (e.origin === location.origin && e.source === parent && e.data?.type === 'bridge.view' && e.data.file) locate(e.data.file);
    });
    $('stage').addEventListener('wheel', e => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      $(e.deltaY < 0 ? 'btnZoomIn' : 'btnZoomOut').click();
    }, {passive:false});
    $('btnPrev').addEventListener('click', function () { step(-1); });
    $('btnNext').addEventListener('click', function () { step(1); });
    $('btnFit').addEventListener('click', function () { state.fit = true; applyTransform(); });
    $('btnActual').addEventListener('click', function () { state.fit = false; applyTransform(); });
    $('btnZoomIn').addEventListener('click', function () {
      state.zoom = Math.min(8, Math.round((state.zoom + 0.1) * 10) / 10);
      state.fit = false; applyTransform();
    });
    $('btnZoomOut').addEventListener('click', function () {
      state.zoom = Math.max(0.1, Math.round((state.zoom - 0.1) * 10) / 10);
      state.fit = false; applyTransform();
    });
    $('btnRotate').addEventListener('click', function () {
      state.rotate = (state.rotate + 90) % 360;
      applyTransform();
    });
    $('btnMeta').addEventListener('click', toggleMeta);
    $('btnMetaClose').addEventListener('click', function () {
      var panel = $('metaPanel');
      if (panel && !panel.hidden) toggleMeta();
    });
    Array.prototype.forEach.call(document.querySelectorAll('.metatab'), function (btn) {
      btn.addEventListener('click', function () { setMetaTab(btn.dataset.metatab); });
    });
    $('btnMetaCopy').addEventListener('click', function () { copyText(metaTextFor(metaState.tab), '这类元数据'); });
    $('btnPushNode').addEventListener('click', pushNode);
    $('btnImportPrompt').addEventListener('click', function () { importMeta('prompt'); });
    $('btnImportBoth').addEventListener('click', function () { importMeta('both'); });
    $('btnImportStyle').addEventListener('click', function () { importMeta('style'); });
    if ($('promptLibSelect')) $('promptLibSelect').addEventListener('change', updateImportButtons);
    if ($('styleLibSelect')) $('styleLibSelect').addEventListener('change', updateImportButtons);
    updateImportButtons();
    $('btnExportJson').addEventListener('click', exportJson);
    $('btnExportTxt').addEventListener('click', exportTxt);
    $('btnOpen').addEventListener('click', function () {
      var item = current();
      if (!item) return;
      var target = withToken(item.url);
      if (window.BridgeSDK && window.BridgeSDK.safeOpen) window.BridgeSDK.safeOpen(target);
      else window.open(target, '_blank', 'noopener,noreferrer');
    });
    $('btnCopyPath').addEventListener('click', function () {
      var item = current();
      if (item && item.localFile) return toast('临时图片没有本地路径');
      if (item) copyText(item.path || item.url, '路径');
    });
    $('btnFullscreen').addEventListener('click', function () {
      if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(function () { toast('全屏失败'); });
      } else {
        document.exitFullscreen().catch(function () {});
      }
    });
    document.addEventListener('keydown', function (ev) {
      var tag = (ev.target && ev.target.tagName) || '';
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      if (ev.key === 'ArrowLeft') { ev.preventDefault(); step(-1); }
      else if (ev.key === 'ArrowRight') { ev.preventDefault(); step(1); }
      else if (ev.key === 'Home') { ev.preventDefault(); select(0); renderList(); }
      else if (ev.key === 'End') { ev.preventDefault(); select(state.filtered.length - 1); renderList(); }
      else if (ev.key.toLowerCase() === 'f') { state.fit = true; applyTransform(); }
      else if (ev.key === '+' || ev.key === '=') { state.zoom = Math.min(8, state.zoom + 0.1); state.fit = false; applyTransform(); }
      else if (ev.key === '-') { state.zoom = Math.max(0.1, state.zoom - 0.1); state.fit = false; applyTransform(); }
      else if (ev.key.toLowerCase() === 'r') { state.rotate = (state.rotate + 90) % 360; applyTransform(); }
    });
  }

  wire();
  wireDrop();
  applyTransform();
  load();
  loadIntakeLibraries();
})();
