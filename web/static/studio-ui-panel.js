// Loaded by the active preview. Controls never retain image records or fetch details.
function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text) item.textContent = text;
  return item;
}

function button(label, click, title = label) {
  const item = node('button', '', label);
  item.type = 'button';
  item.title = title;
  item.setAttribute('aria-label', title);
  item.onclick = click;
  return item;
}

function select(title, choices) {
  const control = node('select');
  control.setAttribute('aria-label', title);
  for (const [value, label] of Object.entries(choices)) control.add(new Option(label, value));
  return control;
}

function check(title, change) {
  const label = node('label', 'sui-check');
  const input = node('input');
  input.type = 'checkbox';
  input.onchange = () => change(input.checked);
  label.append(input, title);
  return {label, input};
}

const scenes = {gallery:'图库', character:'角色', wardrobe:'衣柜', style:'画风', material:'素材', task:'任务',
  history:'历史作品', workspace:'创作台', plugin:'插件', preview:'图片预览'};

export function openSettings(viewer, options, onClose) {
  const {trigger, capabilities = {}} = options;
  const dialog = node('dialog', 'studio-ui-settings');
  dialog.setAttribute('aria-label', '自定义图片预览');
  const header = node('div', 'sui-header');
  const body = node('div', 'sui-body');
  const footer = node('div', 'sui-footer');
  const status = node('div', 'sui-status');
  status.setAttribute('role', 'status');
  const done = button('完成', () => dialog.close());
  done.className = 'primary';
  done.autofocus = true;
  header.append(node('h2', '', '自定义预览'));
  if (window.BridgeHelp) {
    header.append(window.BridgeHelp.button('全局默认用于所有预览。当前场景只保存改过的项目，其他项目跟随全局。' +
      '拖动模块标题或按上下方向键排序。另存会记录当前布局，修改已有预设时请用原名另存。', '预览布局'));
  }
  header.append(done);
  const scopeBar = node('div', 'sui-scope');
  const sceneButton = button(scenes[options.scene] || '当前场景', () => changeScope('scene'));
  const globalButton = button('全局默认', () => changeScope('global'));
  scopeBar.append(sceneButton, globalButton);
  const scopeHint = node('p', 'sui-hint');
  const reset = button('恢复全局设置', () => {
    if (scope === 'global' && !window.confirm('恢复全局默认布局？各场景的单独设置和预设会保留。')) return;
    clearChoice();
    viewer.reset(options, scope);
  });
  footer.append(status, reset);
  const presets = node('div', 'sui-presets');
  const picker = select('切换预设', {});
  const name = node('input');
  name.placeholder = '预设名称';
  name.setAttribute('aria-label', '预设名称');
  name.maxLength = 64;
  const save = button('另存', () => {
    const title = name.value.trim();
    if (!title) { name.focus(); return; }
    if (viewer.savePreset(options, title, scope)) {
      picker.value = name.value = title;
      remove.disabled = !picker.value;
    }
  }, '另存布局预设');
  const remove = button('删除', () => {
    if (viewer.removePreset(picker.value)) {
      name.value = '';
      clearChoice();
    }
  }, '删除选中的预设');
  picker.onchange = () => {
    name.value = picker.value;
    if (picker.value) viewer.applyPreset(options, picker.value, scope);
    remove.disabled = !picker.value;
  };
  name.onkeydown = event => {
    if (event.key === 'Enter' && !event.isComposing) save.click();
  };
  presets.append(picker, remove, name, save);
  const controls = new Map();
  const fields = node('div', 'sui-fields');
  function field(key, title, choices) {
    const control = select(title, choices);
    control.onchange = () => edit(key, control.value);
    const label = node('label', 'sui-field');
    label.append(title, control);
    fields.append(label);
    controls.set(key, control);
  }
  field('sidebar', '侧栏位置', {right:'右侧', left:'左侧', hidden:'隐藏'});
  const width = node('input');
  Object.assign(width, {type:'range', min:240, max:640, step:1});
  width.setAttribute('aria-label', '侧栏宽度');
  const pixels = node('output');
  width.oninput = () => { pixels.textContent = width.value + ' px'; };
  width.onchange = () => edit('width', width.valueAsNumber);
  const slider = node('label', 'sui-field sui-slider');
  const caption = node('span', '', '侧栏宽度 · ');
  caption.append(pixels);
  slider.append(caption, width);
  fields.append(slider);
  controls.set('width', width);
  field('openMode', '打开方式', {fit:'适应窗口',actual:'实际像素 1:1',fullscreen:'全屏'});
  field('wheel', '滚轮操作', {zoom:'缩放图片',page:'切换图片',scroll:'滚动图片'});
  field('promptStyle', '提示词', {color:'分色显示',plain:'纯文本'});
  const switches = node('div', 'sui-switches');
  for (const [key, label] of [['toolbar','工具栏'], ['thumbnails','缩略条']]) {
    const toggle = check(label, on => edit(key, on));
    controls.set(key, toggle.input);
    switches.append(toggle.label);
  }
  fields.append(switches);
  const moduleList = node('div', 'sui-modules');
  const moduleHeading = node('div', 'sui-module-title');
  moduleHeading.append(node('h3', '', '侧栏模块'), node('span', '', '拖动标题排序'));
  const rows = new Map();
  const builtins = options.modules.filter(item => !item.plugin);
  const titles = new Map(options.modules.map(item => [item.id, item.title]));
  let scope = 'scene', layout, drag;

  function syncModules() {
    const plugins = viewer.modules({scene:options.scene, capabilities});
    for (const item of plugins) titles.set(item.id, item.title);
    options = {...options, modules:[...builtins, ...plugins]};
  }

  function clearChoice() {
    picker.value = '';
    remove.disabled = true;
  }
  function changeScope(next) {
    scope = next;
    name.value = '';
    clearChoice();
    render();
  }
  function edit(key, value) {
    clearChoice();
    viewer.update(options, {[key]:value}, scope);
  }
  function toggleFlag(key, id, on) {
    const ids = new Set(layout[key]);
    if (on) ids.add(id);
    else ids.delete(id);
    edit(key, [...ids]);
  }
  function move(id, index) {
    const order = layout.order.filter(item => item !== id);
    if (index < 0 || index > order.length || layout.order[index] === id) return;
    order.splice(index, 0, id);
    edit('order', order);
    rows.get(id).handle.focus({preventScroll:true});
    rows.get(id).row.scrollIntoView({block:'nearest'});
  }
  function start(event, id) {
    if (drag || event.button !== 0 || !event.isPrimary) return;
    const handle = event.currentTarget;
    const pointer = event.pointerId;
    handle.setPointerCapture(pointer);
    const {row} = rows.get(id);
    const life = new AbortController();
    const signal = life.signal;
    const from = layout.order.indexOf(id);
    let to = from;
    function track(e) {
      if (e.pointerId !== pointer) return;
      const bounds = body.getBoundingClientRect();
      if (e.clientY < bounds.top + 24) body.scrollTop -= 16;
      if (e.clientY > bounds.bottom - 24) body.scrollTop += 16;
      to = 0;
      for (const key of layout.order) {
        const other = rows.get(key).row;
        other.classList.remove('sui-before', 'sui-after');
        const rect = other.getBoundingClientRect();
        if (key !== id && e.clientY > rect.top + rect.height / 2) to++;
      }
      row.classList.add('sui-moving');
      if (to !== from) rows.get(layout.order[to]).row.classList.add(to < from ? 'sui-before' : 'sui-after');
    }
    function end() {
      life.abort();
      if (handle.hasPointerCapture(pointer)) handle.releasePointerCapture(pointer);
      for (const item of rows.values()) item.row.classList.remove('sui-moving', 'sui-before', 'sui-after');
      drag = null;
    }
    drag = {end};
    handle.addEventListener('pointermove', track, {signal});
    handle.addEventListener('pointerup', e => {
      if (e.pointerId !== pointer) return;
      end();
      move(id, to);
    }, {signal});
    handle.addEventListener('pointercancel', end, {signal});
    handle.addEventListener('lostpointercapture', end, {signal});
    window.addEventListener('blur', end, {signal});
  }

  function makeRow(id) {
    const title = titles.get(id) || id;
    const row = node('div', 'sui-module');
    const handle = button(title, null, '移动' + title + '（拖动或按上下方向键）');
    handle.className = 'sui-handle';
    handle.onpointerdown = event => start(event, id);
    handle.onkeydown = event => {
      if (!['ArrowUp','ArrowDown'].includes(event.key)) return;
      event.preventDefault();
      move(id, layout.order.indexOf(id) + (event.key === 'ArrowUp' ? -1 : 1));
    };
    const visible = check('显示', on => toggleFlag('hidden', id, !on));
    const fold = check('折叠', on => toggleFlag('collapsed', id, on));
    visible.input.setAttribute('aria-label', '显示' + title);
    fold.input.setAttribute('aria-label', '折叠' + title);
    row.append(handle, visible.label, fold.label);
    return {row, handle, visible:visible.input, fold:fold.input};
  }

  function showStatus() {
    status.textContent = viewer.notice() || '更改自动保存到此浏览器';
    status.classList.toggle('sui-warning', !!viewer.notice());
  }

  function render() {
    drag?.end();
    layout = viewer.resolve(options, scope);
    dialog.classList.toggle('sui-left', viewer.resolve(options).sidebar === 'right');
    const local = viewer.overrides(options);
    const global = scope === 'global';
    sceneButton.setAttribute('aria-pressed', String(!global));
    globalButton.setAttribute('aria-pressed', String(global));
    reset.textContent = global ? '重置全局默认' : '恢复全局设置';
    reset.setAttribute('aria-label', reset.textContent);
    reset.title = reset.textContent;
    reset.disabled = !global && !local.length;
    scopeHint.textContent = global ? '各场景单独调整的项目优先。' :
      local.length ? '已单独调整的项目优先，其余跟随全局。' : '当前跟随全局，修改只应用到此场景。';
    showStatus();
    const names = viewer.presetNames();
    const selected = picker.value;
    picker.replaceChildren(new Option('切换预设', ''), ...names.map(title => new Option(title, title)));
    picker.disabled = !names.length;
    picker.value = names.includes(selected) ? selected : '';
    remove.disabled = !picker.value;
    for (const [key, control] of controls) {
      if (control.type === 'checkbox') control.checked = layout[key];
      else control.value = layout[key];
      control.disabled = capabilities[key] === false || (key === 'width' && layout.sidebar === 'hidden');
      control.closest('label').classList.toggle('sui-override', !global && local.includes(key));
    }
    pixels.textContent = layout.width + ' px';
    moduleHeading.hidden = !layout.order.length;
    moduleList.hidden = !layout.order.length;
    for (const [id, item] of rows) {
      if (!layout.order.includes(id)) { item.row.remove(); rows.delete(id); }
    }
    for (const [index, id] of layout.order.entries()) {
      if (!rows.has(id)) rows.set(id, makeRow(id));
      const item = rows.get(id);
      item.visible.checked = !layout.hidden.includes(id);
      item.fold.checked = layout.collapsed.includes(id);
      item.fold.disabled = !item.visible.checked;
      if (moduleList.children[index] !== item.row) moduleList.insertBefore(item.row, moduleList.children[index] || null);
    }
  }

  body.append(scopeBar, scopeHint, fields, moduleHeading, moduleList, node('h3', '', '布局预设'), presets);
  dialog.append(header, body, footer);
  dialog.onkeydown = event => {
    event.stopPropagation();
    if (drag && event.key === 'Escape') {
      event.preventDefault();
      drag.end();
    }
  };
  render();
  document.body.append(dialog);
  let closed = false;
  function close() {
    if (closed) return;
    closed = true;
    drag?.end();
    if (dialog.open) dialog.close();
    const exit = document.documentElement.dataset.studioTheme &&
      dialog.getAnimations?.().find(a => a.transitionProperty === 'display');
    if (exit) exit.finished.then(() => dialog.remove(), () => dialog.remove());
    else dialog.remove();
    onClose();
    if (trigger?.isConnected) trigger.focus({preventScroll:true});
  }
  dialog.onclose = close;
  try { dialog.showModal(); }
  catch (error) { close(); throw error; }
  return {close, render, syncModules, showStatus};
}
