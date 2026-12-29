/* 目录、可选的本机预览图和单抽微调。 */
'use strict';

function wardMatches(row, group, terms) {
  if (group && row.group !== group) return false;
  const haystack = [row.label, row.group, row.id, row.alias].join(' ').toLowerCase().replace(/_/g, ' ');
  return terms.every(term => haystack.includes(term));
}

function wardImages(list, api) {
  let observer, pending = new Map(), running = false, revision = 0;
  function stop() {
    revision++;
    observer?.disconnect();
    pending.clear();
  }
  async function pump() {
    if (running || !pending.size) return;
    running = true;
    const current = revision;
    const batch = [...pending].slice(0, 6);
    for (const [node] of batch) {
      pending.delete(node);
      observer?.unobserve(node);
    }
    try {
      const {images} = await api('thumbnails', {kind:batch[0][1].kind, ids:batch.map(([, row]) => row.id)});
      if (current !== revision) return;
      for (const [node, row] of batch) {
        const src = images[row.id];
        if (typeof src === 'string' && src.startsWith('data:image/jpeg;base64,') && list.contains(node)) {
          node.replaceChildren(el('img', {src, alt:'', decoding:'async'}));
        }
      }
    } catch {
      // 缺图或节点不可用时仍可操作文字卡片。
    } finally {
      running = false;
      pump();
    }
  }
  function watch(kind) {
    const current = revision;
    const slots = list.querySelectorAll('[data-thumb]');
    if (!slots.length || !window.IntersectionObserver) return;
    function update(node, visible) {
      if (visible) pending.set(node, {kind, id:node.dataset.thumb});
      else pending.delete(node);
    }
    observer = new IntersectionObserver(entries => {
      if (current !== revision) return;
      for (const entry of entries) update(entry.target, entry.isIntersecting);
      pump();
    }, {root:list});
    slots.forEach(node => observer.observe(node));
  }
  return {stop, watch};
}

function bindWardrobe(api, reset, reroll) {
  const directory = $('#wardDirectory'), search = $('#wardSearch'), group = $('#wardGroup');
  const list = $('#wardList'), count = $('#wardCount'), back = $('#wardBack'), next = $('#wardNext');
  const thumbs = $('#wardThumbs'), multi = $('#wardMulti'), apply = $('#wardApply'), chips = $('#wardChips');
  const images = wardImages(list, api);
  const labels = {characters:'角色', scenes:'场景', outfits:'服装'};
  const pageSize = 24;
  let category = '', rows = [], page = 0, revision = 0, roles = [], draft = [], scene;
  function selectionChanged() {
    for (const [kind, items] of [['characters', roles], ['scenes', scene ? [scene] : []]]) {
      const field = $('#ward-' + kind);
      field.textContent = items.map(x => x.label).join('、') || '选择' + labels[kind];
      field.title = items.map(x => [x.label, x.group, x.id].join(' · ')).join('\n') || field.textContent;
      $('#clear-' + kind).hidden = !items.length;
    }
    reset();
  }
  function syncChoices() {
    const many = category === 'characters' && multi.checked;
    chips.hidden = apply.hidden = !many;
    chips.replaceChildren();
    if (many) {
      apply.textContent = '确定选用 ' + draft.length + ' / 4';
      apply.disabled = !draft.length;
      for (const item of draft) {
        chips.appendChild(el('button', {class:'btn', text:item.label + ' ×', title:'移除 ' + item.label,
          onclick:() => toggleRole(item)}));
      }
    }
    for (const card of list.querySelectorAll('button.ward-card')) {
      const chosen = category === 'scenes' ? scene?.id === card.title :
        (many ? draft : roles).some(item => item.id === card.title);
      card.setAttribute('aria-pressed', String(chosen));
      card.disabled = many && !chosen && draft.length >= 4;
    }
  }
  function toggleRole(item) {
    if (draft.some(x => x.id === item.id)) draft = draft.filter(x => x.id !== item.id);
    else if (draft.length < 4) draft.push(item);
    syncChoices();
  }
  function render() {
    images.stop();
    const terms = search.value.toLowerCase().split(/[\s_]+/).filter(Boolean);
    const matches = rows.filter(x => wardMatches(x, group.value, terms));
    const pages = Math.ceil(matches.length / pageSize);
    page = Math.min(page, Math.max(0, pages - 1));
    count.textContent = matches.length ? matches.length + ' 项 · ' + (page + 1) + ' / ' + pages : '没有匹配项';
    back.disabled = !page;
    next.disabled = page + 1 >= pages;
    list.replaceChildren();
    for (const x of matches.slice(page * pageSize, (page + 1) * pageSize)) {
      const readOnly = category === 'outfits';
      const card = el(readOnly ? 'div' : 'button', {class:'ward-card', title:x.id});
      if (thumbs.checked) {
        const tile = el('div', {class:'ward-photo', 'aria-hidden':'true', text:Array.from(x.label)[0]});
        if (x.thumb) tile.dataset.thumb = x.id;
        card.appendChild(tile);
      }
      card.append(el('strong', {text:(x.active ? '当前启用 · ' : '') + x.label}),
        el('span', {text:[x.group, x.no_role && '不保留角色'].filter(Boolean).join(' · ') || x.alias || x.id}));
      if (x.label !== x.id && x.group) card.appendChild(el('small', {text:x.id}));
      if (!readOnly) {
        card.type = 'button';
        card.onclick = () => {
          if (category === 'characters' && multi.checked) return toggleRole(x);
          if (category === 'characters') roles = [x];
          else scene = x;
          selectionChanged();
          directory.close();
        };
      }
      list.appendChild(card);
    }
    syncChoices();
    list.scrollTop = 0;
    images.watch(category);
  }

  async function load(kind) {
    const id = ++revision;
    images.stop();
    category = kind;
    rows = [];
    page = 0;
    search.value = '';
    group.replaceChildren(new Option('全部分组', ''));
    multi.parentElement.hidden = kind !== 'characters';
    multi.checked = roles.length > 1;
    draft = [...roles];
    $('#wardTitle').textContent = labels[kind] + '目录';
    $('#wardHint').textContent = kind === 'outfits' ? '仅展示 0 级服装。启用状态由衣橱管理，此处不会修改全局设置。' :
      kind === 'characters' ? '单选即生效。多选可跨页选 4 位。角色图可能来自本机自定义内容。' :
      '仅列出 0 级场景。选择后用于本轮单抽及批量搭配。';
    list.replaceChildren();
    chips.hidden = apply.hidden = true;
    count.textContent = '正在读取本机衣橱…';
    search.disabled = group.disabled = back.disabled = next.disabled = multi.disabled = thumbs.disabled = true;
    if (!directory.open) directory.showModal();
    try {
      const data = await api('directory', {kind});
      if (id !== revision || !directory.open) return;
      rows = data.items;
      draft = roles.map(r => rows.find(x => x.id === r.id)).filter(Boolean);
      const groups = [...new Set(rows.map(x => x.group).filter(Boolean))].sort((a,b) => a.localeCompare(b,'zh'));
      for (const name of groups) group.add(new Option(name,name));
      search.disabled = group.disabled = multi.disabled = thumbs.disabled = false;
      render();
      search.focus();
    } catch (err) {
      if (id === revision) count.textContent = err.message;
    }
  }
  directory.onclose = () => {
    revision++;
    images.stop();
    rows = [];
    draft = [];
    list.replaceChildren();
    chips.replaceChildren();
    group.replaceChildren();
    search.value = '';
  };
  for (const kind of Object.keys(labels)) $('#ward-' + kind).onclick = () => load(kind);
  $('#clear-characters').onclick = () => { roles = []; selectionChanged(); };
  $('#clear-scenes').onclick = () => { scene = null; selectionChanged(); };
  search.oninput = group.onchange = () => { page = 0; render(); };
  back.onclick = () => { page--; render(); };
  next.onclick = () => { page++; render(); };
  $('#wardRefresh').onclick = () => load(category);
  thumbs.onchange = render;
  multi.onchange = syncChoices;
  apply.onclick = () => { roles = [...draft]; selectionChanged(); directory.close(); };

  const tune = $('#wardTune'), panel = $('#wardTuning'), fields = $('#wardFields');
  let snapshot = '';
  function clearTuning() {
    snapshot = '';
    panel.hidden = true;
    fields.replaceChildren();
  }
  tune.onchange = clearTuning;
  $('#wardReset').onclick = () => { clearTuning(); reset(); };
  $('#wardReroll').onclick = reroll;
  function options(single) {
    const out = {};
    if (roles.length === 1) out.character = roles[0].id;
    if (roles.length > 1) out.characters = roles.map(x => x.id);
    if (scene) out.scene = scene.id;
    if (!tune.checked) return out;
    if (single) out.tune = true;
    const keys = [], weights = {};
    for (const row of fields.children) {
      const key = row.dataset.key;
      const weight = Number(row.querySelector('select').value);
      if (row.querySelector('input')?.checked) keys.push(key);
      else if (weight !== 1) weights[key] = weight;
    }
    if (keys.length) out.locks = {id:snapshot, fields:keys};
    if (Object.keys(weights).length) out.weights = weights;
    return out;
  }
  function showTuning(data, previous) {
    clearTuning();
    if (!data) return;
    snapshot = data.id;
    panel.hidden = false;
    for (const {key, label, value} of data.fields) {
      const isLocked = previous.locks?.fields.includes(key);
      const row = el('div', {class:'ward-field', dataset:{key}});
      const weight = el('select', {'aria-label':label + '权重'});
      for (const n of [0, 0.5, 1, 1.5, 2, 2.5, 3]) weight.add(new Option(n + '×', n));
      weight.value = String(previous.weights?.[key] ?? 1);
      const title = el('label', {title:value || '本次未抽到该字段'});
      if (value) {
        const lock = el('input', {type:'checkbox', checked:isLocked, 'aria-label':'锁定' + label});
        lock.onchange = () => { if (lock.checked) weight.value = '1'; weight.disabled = lock.checked; };
        title.appendChild(lock);
      }
      title.append(' ' + label, el('small', {text:value || '未抽到'}));
      row.append(title, weight);
      fields.appendChild(row);
    }
  }
  function sync(busy) {
    for (const row of fields.children) {
      row.querySelector('select').disabled = busy || !!row.querySelector('input')?.checked;
    }
  }
  function clear() {
    roles = [];
    scene = null;
    tune.checked = thumbs.checked = false;
    clearTuning();
    selectionChanged();
  }
  return {clear, options, showTuning, sync};
}
