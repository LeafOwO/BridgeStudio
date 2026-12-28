(function () {
  'use strict';
  var state = { root: '', path: '', file: null, roots: [] };
  function el(id) { return document.getElementById(id); }
  function say(text, error) {
    var node = el('status');
    node.textContent = text || '';
    node.style.color = error ? '#ff9a9a' : '';
  }
  async function request(path, body) {
    var opts = { method: 'POST', headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' }, cache: 'no-store' };
    if (body === undefined) { opts.method = 'GET'; delete opts.headers['Content-Type']; }
    else opts.body = JSON.stringify(body);
    var res = await fetch(path, opts);
    var data = await res.json().catch(function () { return {}; });
    if (!res.ok || data.ok === false) {
      throw new Error((data.error && data.error.message) || ('请求失败：' + res.status));
    }
    return data.data;
  }
  function sizeText(size) {
    if (size == null) return '';
    if (size >= 1048576) return (size / 1048576).toFixed(1) + 'M';
    if (size >= 1024) return Math.ceil(size / 1024) + 'K';
    return size + 'B';
  }
  async function loadRoots() {
    var data = await request('/api/console/roots');
    state.roots = data.roots || [];
    var sel = el('root');
    sel.replaceChildren();
    state.roots.forEach(function (r) {
      var opt = document.createElement('option');
      opt.value = r.id; opt.textContent = r.label;
      sel.append(opt);
    });
    if (state.roots.length && !state.root) state.root = state.roots[0].id;
    sel.value = state.root;
    await list(state.path);
  }
  async function list(path) {
    var data = await request('/api/console/list', { root_id: state.root, path: path || '' });
    state.path = data.path || '';
    el('cwd').textContent = '/' + state.path;
    var ul = el('entries');
    ul.replaceChildren();
    (data.entries || []).forEach(function (item) {
      var li = document.createElement('li');
      if (item.kind === 'dir') li.className = 'dir';
      var name = document.createElement('span'); name.textContent = (item.kind === 'dir' ? '📁 ' : '📄 ') + item.name;
      var sz = document.createElement('span'); sz.className = 'sz'; sz.textContent = sizeText(item.size);
      li.append(name, sz);
      li.onclick = function () {
        if (item.kind === 'dir') list(item.path);
        else openFile({ root_id: state.root, path: item.path });
      };
      ul.append(li);
    });
    if (data.truncated) say('目录项过多，只显示前 500 项。');
  }
  async function openFile(ref) {
    try {
      var data = await request('/api/console/read', ref);
      state.file = data;
      el('fileName').textContent = data.path;
      el('fileInfo').textContent = sizeText(data.size) + ' · ' + data.sha256.slice(0, 12);
      el('editor').value = data.content;
      el('confirmSave').checked = false;
      el('save').disabled = false;
      say('已打开；修改后勾选确认并保存。');
    } catch (e) { say(e.message, true); }
  }
  async function save() {
    if (!state.file) return;
    if (!el('confirmSave').checked) { say('请先勾选确认写入。', true); return; }
    try {
      var result = await request('/api/console/save', {
        root_id: state.file.root_id, path: state.file.path,
        content: el('editor').value, expected_sha256: state.file.sha256, confirm: true
      });
      state.file.sha256 = result.sha256;
      state.file.mtime = result.mtime;
      el('fileInfo').textContent = sizeText(result.size) + ' · ' + result.sha256.slice(0, 12);
      el('confirmSave').checked = false;
      say('已保存' + (result.backup ? '（旧版本备份：' + result.backup + '）' : ''));
    } catch (e) { say(e.message, true); }
  }
  el('root').onchange = function () { state.root = el('root').value; state.path = ''; state.file = null; list(''); };
  el('up').onclick = function () {
    if (!state.path) return;
    var parts = state.path.split('/');
    parts.pop();
    list(parts.join('/'));
  };
  el('reload').onclick = function () {
    if (state.file) openFile({ root_id: state.file.root_id, path: state.file.path });
  };
  el('save').onclick = save;
  el('openTerminal').onclick = async function () {
    var dir = state.file ? state.file.path.split('/').slice(0, -1).join('/') : state.path;
    try {
      var res = await request('/api/console/terminal', { root_id: state.root, path: dir, confirm: true });
      say(res.opened ? '已打开系统终端' : '未能打开终端');
    } catch (e) { say(e.message, true); }
  };
  loadRoots().catch(function (e) { say(e.message, true); });
})();
