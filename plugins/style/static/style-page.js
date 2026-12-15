/* 工作流配方（参数快照）独立页：从 index.html 外置，满足 CSP script-src 'self'。 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = { items: [], workflows: [], current: {}, filter: '', q: '', lastWf: '' };

  function toast(msg, bad) {
    var t = $('toast');
    t.textContent = msg;
    t.classList.toggle('bad', !!bad);
    t.classList.add('on');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { t.classList.remove('on'); }, 2600);
  }

  function api(path, opts) {
    if (window.BridgeSDK && typeof window.BridgeSDK.api === 'function') {
      return window.BridgeSDK.api(path, opts || {});
    }
    return fetch(path, Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {}))
      .then(function (res) {
        return res.json().then(function (j) {
          if (!res.ok || !j.ok) {
            var e = new Error((j.error && j.error.message) || ('HTTP ' + res.status));
            e.hint = j.error && j.error.hint;
            throw e;
          }
          return j.data;
        });
      });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  const notes = window.BridgeAnnotations;
  notes?.indexLink(document.querySelector('header'),'style');
  let jump = notes?.target();
  function load() {
    return api('/api/style/list').then(function (d) {
      state.items = d.items || [];
      state.workflows = d.workflows || [];
      state.current = d.current || {};
      render();
      if (jump?.type === 'style') {
        const card = Array.from($('grid').children).find(node => node.dataset.name === jump.parts[0]);
        if (card) { card.classList.add('an-focus'); card.scrollIntoView({block:'center'}); }
        else toast('原配方不存在或已改名', true);
        jump = null;
      }
    }).catch(function (e) {
      toast('加载失败：' + e.message, true);
    });
  }

  function render() {
    var q = state.q.toLowerCase();
    var rows = state.items.filter(function (it) {
      if (state.filter && it.workflow !== state.filter) return false;
      if (!q) return true;
      return (String(it.name) + ' ' + String(it.workflow) + ' ' + (it.param_keys || []).join(','))
        .toLowerCase().indexOf(q) >= 0;
    });

    $('count').textContent = state.items.length + ' 条配方';
    $('empty').hidden = rows.length > 0;
    $('empty').innerHTML = state.items.length
      ? '没有匹配的配方'
      : '还没有工作流配方。用命令行把当前栈存成一条参数快照：<br>' +
        '<code>CC style save 你的配方名 --wf moss2 --keys positive,steps,cfg</code>';

    var chips = [''].concat(state.workflows).map(function (w) {
      var on = state.filter === w;
      return '<div class="chip' + (on ? ' active' : '') + '" data-wf="' + esc(w) + '">' +
        esc(w || '全部') + '</div>';
    }).join('');
    $('wfChips').innerHTML = chips;
    Array.prototype.forEach.call($('wfChips').children, function (c) {
      c.onclick = function () { state.filter = c.dataset.wf; render(); };
    });

    $('grid').innerHTML = rows.map(function (it) {
      var cur = (state.current[it.workflow] || []).indexOf(it.name) >= 0;
      var params = (it.param_keys || []).join(' · ');
      return '<div class="card' + (cur ? ' cur' : '') + '" data-name="' + esc(it.name) + '">' +
        (cur ? '<span class="tag">当前</span>' : '') +
        '<p class="nm">' + esc(it.name) + '</p>' +
        '<div class="meta"><span>▸ <b>' + esc(it.workflow || '未绑定') + '</b></span>' +
        '<span>LoRA <b>' + (it.lora_count == null ? '?' : it.lora_count) + '</b></span></div>' +
        (params ? '<div class="params">' + esc(params) + '</div>' : '') +
        (it.error ? '<div class="params" style="color:#ffb3b3">' + esc(it.error) + '</div>' : '') +
        '</div>';
    }).join('');

    Array.prototype.forEach.call($('grid').children, function (card) {
      card.onclick = function () { use(card.dataset.name); };
      const name = card.dataset.name;
      notes?.mount(card,{type:'style',id:notes.key(name),title:name,
        getText:async () => (await api('/api/style/text?name=' + encodeURIComponent(name))).text,
        onJump:() => card.scrollIntoView({block:'center'})});
    });
  }

  function use(name) {
    var item = state.items.filter(function (x) { return x.name === name; })[0] || {};
    toast('切换中…');
    api('/api/style/use', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name })
    }).then(function (r) {
      state.lastWf = r.workflow;
      toast('已切换到「' + name + '」→ ' + r.workflow + '（' + r.lora_count + ' 条 LoRA），下次出图生效');
      if ($('syncParent').checked) syncParent(r, item);
      return load();
    }).catch(function (e) {
      toast('切换失败：' + e.message + (e.hint ? '（' + e.hint + '）' : ''), true);
    });
  }

  function parentChannel() {
    if (!window.BridgeSDK || typeof window.BridgeSDK.BridgeChannel !== 'function') return null;
    if (!parentChannel._channel) parentChannel._channel = new window.BridgeSDK.BridgeChannel(window.parent);
    return parentChannel._channel;
  }

  /* 同源 iframe：把「配方已写入工作流」通知宿主，由宿主重读字段并保留用户提示词。
     不直接访问宿主文档；无 SDK 时退回同源 postMessage。 */
  function syncParent(applied, item) {
    if (!applied || !applied.workflow) return;
    var params = applied.params || (item && item.params) || {};
    var payload = {
      action: 'style-applied',
      workflow: String(applied.workflow),
      param_keys: Object.keys(params)
    };
    var channel = parentChannel();
    if (channel) {
      channel.post('bridge.host', payload);
      return;
    }
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage(Object.assign({ type: 'bridge.host' }, payload), location.origin);
      }
    } catch (e) { /* 跨源 / 旧宿主：静默降级为手动刷新 */ }
  }

  function undo() {
    var wf = state.lastWf;
    if (!wf) { toast('不知道要撤销哪个工作流（先切一次）', true); return; }
    api('/api/style/undo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ workflow: wf })
    }).then(function (r) {
      toast('已撤销 ' + wf + ' 的上一次切换');
      var channel = parentChannel();
      if (channel) channel.post('bridge.host', { action: 'style-select', workflow: wf });
      else {
        try {
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: 'bridge.host', action: 'style-select', workflow: wf }, location.origin);
          }
        } catch (e) {}
      }
      return load();
    }).catch(function (e) {
      toast('撤销失败：' + e.message, true);
    });
  }

  $('search').addEventListener('input', function (e) { state.q = e.target.value.trim(); render(); });
  $('btnRefresh').onclick = load;
  $('btnUndo').onclick = undo;
  load();
})();
