/* 宿主/插件增强 UI（IIFE）：工作流整理元数据（K-15）与 ComfyUI 原生入口按钮（K-14）。 */
(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  function call(path, opts) {
    return fetch(path, Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {})).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok || data.ok === false) throw new Error((data.error && data.error.message) || ('请求失败：' + res.status));
        return data.data;
      });
    });
  }
  function post(path, body) {
    return call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  }
  function notify(msg, ms) {
    if (typeof window.toast === 'function') window.toast(msg, ms);
  }
  var metaCache = {};
  var filterFav = false;
  var filterTag = '';
  function applyFilter() {
    var chips = document.querySelectorAll('#wfChips .chip');
    for (var i = 0; i < chips.length; i++) {
      var chip = chips[i];
      var meta = metaCache[chip.getAttribute('data-id')] || {};
      var show = true;
      if (filterFav) show = !!meta.favorite;
      if (show && filterTag) show = (meta.tags || []).indexOf(filterTag) >= 0;
      chip.hidden = !show;
    }
  }
  async function refreshMeta() {
    try {
      var data = await call('/api/workflow/meta');
      metaCache = (data && data.meta) || {};
      decorateChips();
    } catch (e) { /* ignore */ }
  }
  function decorateChips() {
    var chips = document.querySelectorAll('#wfChips .chip');
    for (var i = 0; i < chips.length; i++) {
      var chip = chips[i];
      var id = chip.getAttribute('data-id');
      var meta = metaCache[id] || {};
      var old = chip.querySelector('.wf-fav-star');
      if (meta.favorite && !old) {
        var star = document.createElement('span');
        star.className = 'badge wf-fav-star';
        star.textContent = '★';
        chip.appendChild(star);
      } else if (!meta.favorite && old) {
        old.remove();
      }
      var title = [];
      if (meta.tags && meta.tags.length) title.push('标签：' + meta.tags.join('、'));
      if (meta.note) title.push('备注：' + meta.note);
      if (meta.cover) title.push('封面：' + meta.cover);
      if (meta.order != null) title.push('排序：' + meta.order);
      if (title.length) chip.title = title.join('\n');
    }
    applyFilter();
  }
  async function ensureControls() {
    var bar = el('flowBar');
    if (!bar || el('wfMetaTools')) return;
    var box = document.createElement('div');
    box.id = 'wfMetaTools';
    box.className = 'row';
    var buttons = [
      ['wfFavToggle', '收藏工作流', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        var cur = metaCache[id] || {};
        try {
          var res = await post('/api/workflow/meta', { workflow: id, changes: { favorite: !cur.favorite } });
          metaCache[id] = (res && res.meta) || {};
          decorateChips();
          notify(metaCache[id].favorite ? '已收藏工作流' : '已取消收藏');
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfTagsEdit', '编辑标签', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        var cur = metaCache[id] || {};
        var raw = window.prompt('标签（用逗号分隔，留空清除）', (cur.tags || []).join('，'));
        if (raw === null) return;
        var tags = raw.split(/[,，]/).map(function (x) { return x.trim(); }).filter(Boolean);
        try {
          var res = await post('/api/workflow/meta', { workflow: id, changes: { tags: tags } });
          metaCache[id] = (res && res.meta) || {};
          decorateChips();
          notify('标签已保存');
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfNoteEdit', '编辑备注', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        var cur = metaCache[id] || {};
        var raw = window.prompt('备注（留空清除）', cur.note || '');
        if (raw === null) return;
        try {
          var res = await post('/api/workflow/meta', { workflow: id, changes: { note: raw } });
          metaCache[id] = (res && res.meta) || {};
          decorateChips();
          notify('备注已保存');
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfDepsExport', '导出依赖清单', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        try {
          var dep = await call('/api/workflow/dependencies?id=' + encodeURIComponent(id));
          var text = dep.text || '';
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
            notify('依赖清单已复制（' + dep.node_count + ' 个节点）');
          } else {
            window.prompt('复制依赖清单', text);
          }
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfCoverEdit', '编辑封面', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        var cur = metaCache[id] || {};
        var raw = window.prompt('封面路径或 URL（留空清除）', cur.cover || '');
        if (raw === null) return;
        try {
          var res = await post('/api/workflow/meta', { workflow: id, changes: { cover: raw.trim() } });
          metaCache[id] = (res && res.meta) || {};
          decorateChips();
          notify(raw.trim() ? '封面已保存' : '封面已清除');
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfOrderEdit', '设置排序', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        var cur = metaCache[id] || {};
        var raw = window.prompt('排序值（0–100000 的整数，较小者靠前）', cur.order != null ? String(cur.order) : '');
        if (raw === null) return;
        var text = raw.trim();
        if (!/^\d+$/.test(text)) { notify('排序值必须是非负整数', 3000); return; }
        var order = parseInt(text, 10);
        if (order < 0 || order > 100000) { notify('排序值必须在 0 到 100000 之间', 3000); return; }
        try {
          var res = await post('/api/workflow/meta', { workflow: id, changes: { order: order } });
          metaCache[id] = (res && res.meta) || {};
          decorateChips();
          notify('排序已保存：' + order);
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfTrash', '移入回收站', async function () {
        var id = window.state && window.state.wf;
        if (!id) { notify('先选择工作流', 2500); return; }
        if (typeof window.confirm === 'function' && !window.confirm('将工作流「' + id + '」移入备份回收站？')) return;
        try {
          var res = await post('/api/workflow/trash', { id: id, confirm: true });
          if (res && res.deleted === false) {
            var refs = Array.isArray(res.references) ? res.references : [];
            notify('该工作流仍被引用（' + refs.length + ' 处），未移入回收站', 4000);
          } else {
            notify('已移入备份回收站');
            delete metaCache[id];
            var load = window.loadWorkflows;
            if (typeof load === 'function') await load();
            await refreshMeta();
          }
        } catch (e) { notify(e.message, 4000); }
      }],
      ['wfFavFilter', '只看收藏：关', async function () {
        filterFav = !filterFav;
        var btn = el('wfFavFilter');
        if (btn) btn.textContent = '只看收藏：' + (filterFav ? '开' : '关');
        applyFilter();
      }],
      ['wfTagFilter', '按标签筛选', async function () {
        var raw = window.prompt('按标签筛选（留空清除筛选）', filterTag);
        if (raw === null) return;
        filterTag = raw.trim();
        var btn = el('wfTagFilter');
        if (btn) btn.textContent = filterTag ? ('按标签筛选：' + filterTag) : '按标签筛选';
        applyFilter();
      }]
    ];
    buttons.forEach(function (spec) {
      var btn = document.createElement('button');
      btn.type = 'button'; btn.id = spec[0]; btn.textContent = spec[1];
      btn.onclick = spec[2];
      box.appendChild(btn);
    });
    bar.appendChild(box);
    var chips = el('wfChips');
    if (chips && typeof MutationObserver === 'function') {
      var timer = 0;
      new MutationObserver(function () {
        clearTimeout(timer);
        timer = setTimeout(decorateChips, 50);
      }).observe(chips, { childList: true });
    }
    refreshMeta();
  }
  async function addComfyButton() {
    var header = document.querySelector('header');
    if (!header || el('openComfyUIBtn')) return;
    var status;
    try { status = await call('/api/webui/status'); } catch (e) { return; }
    if (!status || !status.url) return;
    var btn = document.createElement('button');
    btn.id = 'openComfyUIBtn';
    btn.type = 'button';
    btn.className = 'hbtn';
    btn.title = status.up ? '在新窗口打开 ComfyUI 原生界面' : 'ComfyUI 未就绪：点击后可按状态重试';
    btn.textContent = 'ComfyUI';
    btn.onclick = function () {
      var url = '';
      try {
        var u = new URL(status.url);
        if (u.protocol === 'http:' || u.protocol === 'https:') url = u.href;
      } catch (e) { url = ''; }
      if (!url) { notify('ComfyUI 地址不可用', 3000); return; }
      window.open(url, '_blank', 'noopener,noreferrer');
    };
    header.insertBefore(btn, el('comfyAction') || null);
  }
  function init() {
    if (el('wfChips') || el('flowBar')) ensureControls();
    addComfyButton();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
