/* intake 前端 · 多库管理与启动 */
'use strict';

/* ---------------- 多库：列表 / 选择 / 管理 ---------------- */

function storeGet(key) {
  try { return localStorage.getItem(key) || ''; } catch (error) { return ''; }
}

function storeSet(key, value) {
  try { localStorage.setItem(key, String(value || '')); } catch (error) { /* 隐私模式忽略 */ }
}

function describeTargets() {
  const states = [], paths = [];
  for (const [label, sel] of [['提示词',targetPromptLib], ['画风',targetStyleLib]]) {
    const lib = libraryData.libraries.find(x => x.id === sel.value && x.enabled !== false);
    const mode = lib ? (sel.dataset.manual ? '手选' : '跟随默认') : '无可用库';
    states.push(label + '：' + mode);
    if (lib) paths.push(`${label}（${mode}）：${lib.name} [${lib.id}]` + (lib.path ? ' · ' + lib.path : ''));
  }
  byId('target-mode').textContent = states.join(' / ');
  byId('follow-defaults').disabled = !targetPromptLib.dataset.manual && !targetStyleLib.dataset.manual;
  byId('settings-selection').textContent = '入库页当前选择（手选优先）\n' + paths.join('\n');
}

function libsOfType(type, enabledOnly) {
  return (libraryData.libraries || []).filter(function (lib) {
    return lib && lib.type === type && (!enabledOnly || lib.enabled !== false);
  });
}

function fillLibSelect(sel, libs, type, fallback, storageKey) {
  if (!sel) return;
  const saved = sel.dataset.manual ?? (storageKey ? storeGet(storageKey) : '');
  const choice = LOGIC.libraryChoice(libs, saved);
  sel.dataset.manual = saved === choice ? saved : '';
  if (storageKey && saved && !sel.dataset.manual) storeSet(storageKey, '');
  clear(sel);
  if (!libs.length) {
    var empty = document.createElement('option');
    empty.value = fallback || '';
    empty.textContent = type === 'prompt-json'
      ? '（没有可用的提示词库）'
      : (type === 'style-md' ? '（没有可用的画风库）' : '（没有可用库）');
    sel.appendChild(empty);
    return;
  }
  libs.forEach(function (lib) {
    var option = document.createElement('option');
    option.value = String(lib.id || '');
    option.textContent = String(lib.name || lib.id || '未命名') + (lib.default ? '（默认）' : '');
    sel.appendChild(option);
  });
  sel.value = choice;
}

function renderLibMeta(libs) {
  var suffix = IS_STANDALONE ? ' · 独立模式' : '';
  if (libraryData.hint === 'vault_not_found') {
    libMeta.textContent = '未找到 vault（vault_not_found）' + suffix;
  } else if (!libs.length) {
    libMeta.textContent = '库：未配置' + suffix;
  } else {
    var names = libs.map(function (lib) {
      var name = String(lib.name || lib.id || '未命名');
      var type = lib.type === 'prompt-json' ? '提示词' : (lib.type === 'style-md' ? '画风' : String(lib.type || ''));
      return name + (type ? '（' + type + '）' : '') + (lib.enabled === false ? '[停用]' : '');
    });
    libMeta.textContent = '库：' + names.join(' · ') + suffix;
  }
  libMeta.title = libMeta.textContent;
}

function applyLibraryData(data) {
  var next = data && typeof data === 'object' ? data : {};
  libraryData = {
    libraries: Array.isArray(next.libraries) ? next.libraries : [],
    defaults: next.defaults && typeof next.defaults === 'object' ? next.defaults : {},
    hint: next.hint || ''
  };
  var libs = libraryData.libraries;
  promptLibs = libs.filter(function (lib) {
    return lib && lib.type === 'prompt-json' && lib.enabled !== false;
  });
  fillLibSelect(targetPromptLib, promptLibs, 'prompt-json', 'prompt', 'intake.target.prompt');
  fillLibSelect(targetStyleLib, libsOfType('style-md', true), 'style-md', 'style', 'intake.target.style');
  fillLibSelect(promptLibSelect, promptLibs, 'prompt-json', '', '');
  renderLibraryManager();
  renderLibMeta(libs);
  describeTargets();
}

function setLibraryStatus(text, kind) {
  if (!libraryStatus) return;
  libraryStatus.textContent = text == null ? '' : String(text);
  libraryStatus.className = 'status' + (kind ? ' ' + kind : '');
}

function libraryRow(lib) {
  var row = el('div', 'library-row');
  row.dataset.id = String(lib.id || '');
  var head = el('div', 'library-row-head');
  var enabledLabel = el('label', 'lib-enabled');
  var enabled = document.createElement('input');
  enabled.type = 'checkbox';
  enabled.checked = lib.enabled !== false;
  enabled.setAttribute('aria-label', '启用库');
  enabledLabel.appendChild(enabled);
  enabledLabel.appendChild(document.createTextNode('启用'));
  head.appendChild(enabledLabel);

  var nameInput = document.createElement('input');
  nameInput.type = 'text';
  nameInput.className = 'lib-name';
  nameInput.value = String(lib.name || lib.id || '');
  nameInput.setAttribute('aria-label', '库名称');
  head.appendChild(nameInput);

  var typeBadge = el('span', 'library-badge', String(lib.type_name || (lib.type === 'prompt-json' ? '提示词库' : '画风库')));
  head.appendChild(typeBadge);
  if (lib.default) head.appendChild(el('span', 'library-badge on', '默认'));
  if (lib.external) head.appendChild(el('span', 'library-badge', '外部路径'));
  if (lib.settings_override) head.appendChild(el('span', 'library-badge', '来自设置'));
  row.appendChild(head);

  var pathInput = document.createElement('input');
  pathInput.type = 'text';
  pathInput.className = 'lib-path';
  pathInput.value = String(lib.path || '');
  pathInput.placeholder = '库路径';
  pathInput.setAttribute('aria-label', '库路径');
  row.appendChild(pathInput);

  var actions = el('div', 'library-row-actions');
  var save = el('button', 'btn', '保存');
  save.type = 'button';
  save.addEventListener('click', function () {
    libraryAction({
      action: 'update',
      id: lib.id,
      name: nameInput.value.trim(),
      path: pathInput.value.trim(),
      enabled: !!enabled.checked
    }).catch(function (error) {
      setLibraryStatus('保存失败：' + errText(error), 'err');
    });
  });
  actions.appendChild(save);
  var makeDefault = el('button', 'btn', '设为默认');
  makeDefault.type = 'button';
  makeDefault.disabled = lib.enabled === false || !!lib.default;
  makeDefault.addEventListener('click', function () {
    libraryAction({ action: 'set_default', id: lib.id }).catch(function (error) {
      setLibraryStatus('设置默认失败：' + errText(error), 'err');
    });
  });
  actions.appendChild(makeDefault);
  var remove = el('button', 'btn', '删除');
  remove.type = 'button';
  remove.addEventListener('click', function () {
    if (!window.confirm('只移除「' + (lib.name || lib.id) + '」的登记，不删除磁盘文件。确定？')) return;
    libraryAction({ action: 'remove', id: lib.id }).catch(function (error) {
      setLibraryStatus('删除失败：' + errText(error), 'err');
    });
  });
  actions.appendChild(remove);
  row.appendChild(actions);
  return row;
}

function renderLibraryManager() {
  if (!libraryList) return;
  clear(libraryList);
  var libs = libraryData.libraries || [];
  if (libraryCount) libraryCount.textContent = libs.length + ' 个库';
  if (!libs.length) {
    libraryList.appendChild(el('div', 'library-empty',
      libraryData.hint === 'vault_not_found'
        ? 'vault 不存在：先配置 vault，或直接添加绝对路径的库。'
        : '还没有库：展开「＋ 添加库」新建一个。'));
    return;
  }
  var writable = libs.some(function (lib) { return lib && lib.path !== undefined; });
  if (libraryAdd) libraryAdd.disabled = !writable;
  if (!writable) {
    libraryList.appendChild(el('div', 'library-empty', '当前账号只读：可浏览库清单，不能改路径/增删库。'));
    libs.forEach(function (lib) {
      var row = el('div', 'library-row');
      row.appendChild(el('div', 'library-row-head', String(lib.name || lib.id || '未命名')));
      libraryList.appendChild(row);
    });
    return;
  }
  libs.forEach(function (lib) { libraryList.appendChild(libraryRow(lib)); });
}

async function libraryAction(body) {
  setLibraryStatus('处理中…', 'busy');
  try {
    var data = await api('/api/intake/libraries', { method: 'POST', body: body });
    applyLibraryData(data);
    invalidateLibraries();
    stylesLoaded = false;
    promptsLoaded = false;
    await loadSettings();
    setLibraryStatus('已更新；列表已刷新。', 'ok');
    toast('库设置已更新', 'ok');
    return data;
  } catch (error) {
    setLibraryStatus('操作失败：' + errText(error), 'err');
    throw error;
  }
}

async function addLibraryFromForm() {
  var name = libraryName ? libraryName.value.trim() : '';
  var path = libraryPath ? libraryPath.value.trim() : '';
  var type = libraryType ? libraryType.value : 'prompt-json';
  if (!name) { setLibraryStatus('先给库起个名字。', 'warn'); return; }
  if (!path) { setLibraryStatus('填库文件夹（或 prompts.json）路径。', 'warn'); return; }
  try {
    await libraryAction({ action: 'add', name: name, type: type, path: path });
    if (libraryName) libraryName.value = '';
    if (libraryPath) libraryPath.value = '';
  } catch (error) { /* 状态已写 */ }
}

function boot() {
  if (IS_STANDALONE) {
    var genTab = byId('tab-gen');
    if (genTab) genTab.hidden = true;
    setStatus(genStatus, '独立模式不支持生图（没有框架 / ComfyUI）。', 'warn');
    if (galSource) galSource.textContent = '图库来源：vault + uploads（独立模式）';
  }
  wire();
  // 首屏是普通列表：同步按钮的 ghost / aria-pressed，别让「去重」看起来是选中态。
  setStyleMode('normal');
  selectTab('ingest');
  if (notes) {
    for (const [id,type] of [['asset-list','asset'],['style-list','intake-style'],['prompt-list','prompt'],['gal-status','gallery']]) {
      const slot=document.createElement('span'); byId(id).before(slot); notes.indexLink(slot,type);
    }
  }
  bootstrap().then(jumpToNote);
  loadViewerStatus();
}

boot();
