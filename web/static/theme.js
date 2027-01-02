/* Synchronous, after URL cleanup and before the first stylesheet. */
(function () {
  'use strict';
  const key = 'bridge.studio.theme';
  const starKey = key + '.star';
  const classic = '#f56b91';
  const starModes = { classic: '经典', theme: '跟随主题', time: '本地时间', custom: '自定义' };
  const appearanceKey = key + '.appearance';
  const bases = {ink:'冷墨', porcelain:'瓷白', dusk:'暮色', ocean:'海夜', sage:'青瓷', linen:'暖纸'};
  const studioThemes = {lotus:'雨荷', bay:'晴湾', cocoa:'可可', harbor:'雾港'};
  const modes = [...Object.keys(bases), ...Object.keys(studioThemes), 'system', 'custom'];
  const guardedDocuments = new WeakSet();
  function guardPicker(doc) {
    if (guardedDocuments.has(doc) || !doc.addEventListener || !window.CSS?.supports('selector(select:open)')) return;
    guardedDocuments.add(doc);
    // Customizable select dispatches keys from OPTION. Keep browser defaults,
    // but do not let Esc or Ctrl+Enter reach drawers or global submission.
    doc.addEventListener('keydown', event => {
      if (doc.documentElement.dataset.studioTheme &&
          (event.key === 'Escape' || (event.key === 'Enter' && (event.ctrlKey || event.metaKey))) &&
          event.target.closest?.('select:open')) {
        event.stopPropagation();
      }
    }, true);
  }
  const fonts = {system:'系统默认', sans:'无衬线', serif:'宋体', mono:'等宽'};
  const fontStacks = {
    sans:'Inter,"Microsoft YaHei UI","PingFang SC",sans-serif',
    serif:'"Source Han Serif SC","Songti SC",SimSun,serif',
    mono:'"IBM Plex Mono",Consolas,"Microsoft YaHei UI",monospace'
  };
  const densities = {compact:'紧凑', normal:'标准', roomy:'宽松'};
  const swatches = {
    bg:'背景', panel:'面板', panel2:'次级面板', card:'卡片', field:'输入区', line:'边框',
    fg:'正文', dim:'辅助文字', accent:'强调色', accent2:'悬停色', 'on-accent':'按钮文字',
    'accent-soft':'选中背景', ok:'成功', warn:'提醒', err:'错误', focus:'键盘焦点'
  };
  const lamps = {'lamp-ready':'已加载', 'lamp-active':'运行中', 'lamp-wait':'等待', 'lamp-off':'已停用', 'lamp-error':'故障'};
  const colorKeys = {...swatches, ...lamps};
  // Legacy palettes remain CSS defaults. Their editable copies use the same token order as the new palettes.
  const studioColors = {
    lotus:'cbb6b9 d9c8c7 cfbdbd dfcecd e6d9d6 b29fa1 203e3e 344a48 155352 234845 fff1ed bdccbf 154733 643609 782537 006663',
    bay:'ccdfe4 ede8cb e0e2cb f2edd5 f6f2dd a1b9c2 233c50 374f62 20506a 25445d fff1ed bde2e5 195472 734615 872e43 166189',
    cocoa:'c6b2a0 d5c3b1 cbb39f dfcdbc eadccd 927b6a 39231d 49342b 542e21 563b2e fff1ed c8aa90 56391d 5a350f 722336 773f20',
    harbor:'cec9c8 e4d9d4 c7d1dc e6e1df f0ebe8 93a2b0 102e46 384958 003b64 123b5b f3f5f7 b6cfe2 174c6a 673910 80263b 075e94'
  };
  const palettes = {
    ink:'0f141b 151c25 25303d 1b242e 111a23 344352 f2f6f5 a7b3b6 65d9bc a7b8ff 07251f 163d3b 80e6a9 ffcb82 ff9a96 99d6ff',
    porcelain:'f1f4f8 fafcfe ecf1f6 ffffff f7f9fa c1ced9 182735 455661 005e55 394ca5 ffffff d5eee9 18603f 804407 9f2935 007363',
    dusk:'211828 2c2037 46334e 34273e 261c2e 594365 fff4ed d1bccf ffad92 cfb3ff 341829 593447 90dfba ffd083 ff9db4 e1c3ff',
    ocean:'091726 102239 1c3450 142b45 0c1e32 3d5673 f0f7ff b2c6de 82cdff b9b3ff 071f35 1c405d 7ee0c1 fcd184 ffaba9 96dbff',
    sage:'eef5f0 f8fcf9 e4efe8 fffffd f4faf6 b2cbbb 163427 405c4e 135840 41499a ffffff ccead9 105737 78410a 9d2544 00624b',
    linen:'f8f2e9 fffaf2 f0e6d8 fffdf9 fbf6ef d6c6af 352b24 605044 843921 554188 ffffff f5dfcd 255838 764006 9f2441 863922'
  };
  const fallback = base => ({ocean:'ink', sage:'porcelain', linen:'porcelain'})[base] || base;
  const chrome = { ink: '#101c23', porcelain: '#fcfcfa', dusk: '#2c2037' };
  const root = document.documentElement;
  const meta = document.querySelector('meta[name="theme-color"]');
  const light = window.matchMedia?.('(prefers-color-scheme: light)');
  let mode, theme;
  let overrides, previewing, editor, fileGeneration = 0;
  let custom = decode(read(appearanceKey));
  const pickers = [];
  let star = starDisplay(parseStarRecord(read(starKey)));
  let pendingStar = {};
  let task = { active: false, error: false };
  let timeBoundary, settings;
  const marks = [];

  function read(name) {
    try { return localStorage.getItem(name); } catch { return null; }
  }

  function preset(base) {
    if (typeof base !== 'string' || !Object.hasOwn(bases, base)) return null;
    const values = palettes[base].split(' ');
    const colors = Object.fromEntries(Object.keys(swatches).map((name, i) => [name, '#' + values[i]]));
    Object.assign(colors, {'lamp-ready':colors.ok, 'lamp-active':colors.accent, 'lamp-wait':colors.warn,
      'lamp-off':colors.dim, 'lamp-error':colors.err});
    return {version:1, base, colors, font:'system', size:14, density:'normal', gap:8, radius:15};
  }

  function luminance(color) {
    const channels = color.slice(1).match(/../g).map(hex => parseInt(hex, 16) / 255);
    return channels.reduce((sum, value, i) => sum + [0.2126, 0.7152, 0.0722][i] *
      (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4), 0);
  }
  function exactKeys(value, keys) {
    return value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length &&
      keys.every(name => Object.hasOwn(value, name));
  }
  function check(profile) {
    const number = (value, low, high) => Number.isInteger(value) && value >= low && value <= high;
    const choice = (options, value) => typeof value === 'string' && Object.hasOwn(options, value);
    if (!exactKeys(profile, ['version','base','colors','font','size','density','gap','radius']) ||
        profile.version !== 1 || !choice(bases, profile.base) || !choice(fonts, profile.font) ||
        !choice(densities, profile.density) || !number(profile.size, 13, 18) || !number(profile.radius, 0, 22) ||
        !number(profile.gap, 4, 18) || !exactKeys(profile.colors, Object.keys(colorKeys)) ||
        Object.values(profile.colors).some(value => typeof value !== 'string' || !/^#[a-f0-9]{6}$/i.test(value))) {
      return {ok:false, message:'外观格式或参数无效，请使用本机导出的第 1 版 JSON。'};
    }
    const lightness = Object.fromEntries(Object.entries(profile.colors).map(([key, hex]) => [key, luminance(hex)]));
    const pairs = [['accent','accent-soft'], ['on-accent','accent'], ['on-accent','accent2']];
    for (const bg of ['bg','panel','panel2','card','field']) {
      for (const fg of ['fg','dim','accent','ok','warn','err']) pairs.push([fg, bg]);
      for (const fg of ['focus', ...Object.keys(lamps)]) pairs.push([fg, bg, 3]);
    }
    for (const [a, b, minimum = 4.5] of pairs) {
      const ratio = (Math.max(lightness[a], lightness[b]) + 0.05) / (Math.min(lightness[a], lightness[b]) + 0.05);
      if (ratio < minimum) return {ok:false, message:colorKeys[a] + '与' + colorKeys[b] + '对比度为 ' +
        ratio.toFixed(2) + '∶1，至少需要 ' + minimum + '∶1。'};
    }
    if ((fallback(profile.base) === 'porcelain') !== (lightness.bg > lightness.fg)) {
      return {ok:false, message:'请选用与背景明暗相符的基础主题。'};
    }
    return {ok:true, message:'对比度通过 · 文字 ≥ 4.5∶1，状态灯与焦点 ≥ 3∶1。'};
  }
  function decode(text) {
    if (typeof text !== 'string' || text.length > 8192) return null;
    try {
      const profile = JSON.parse(text);
      return check(profile).ok ? profile : null;
    } catch { return null; }
  }

  function parseStarRecord(value) {
    let saved;
    try { saved = JSON.parse(value || 'null'); } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
    }
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {};
  }

  function starDisplay(saved) {
    return {
      mode: typeof saved.mode === 'string' && Object.hasOwn(starModes, saved.mode) ? saved.mode : 'classic',
      color: typeof saved.color === 'string' && /^#[0-9a-f]{6}$/i.test(saved.color) ? saved.color : classic,
      feedback: saved.feedback !== false
    };
  }

  function svgElement(tag, attributes) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    return node;
  }

  function drawMark(svg, compact) {
    // The rear right leg is narrower to keep the gap open below the crossing.
    const fenrir = 'M4 229L80 24Q82 18 88 18H111L149 128L201 39Q204 34 209 34H224L256 229H216L185 114L151 204H134L96 110L54 229Z';
    const mimi = 'M60 252L134 49Q136 43 142 43H164L204 151L256 64Q259 59 264 59H284L324 252H274L256 144L202 228H187L149 134L112 252Z';
    // A cutout instead of a stroke preserves the four needle tips at any scale.
    const sparkle = compact
      ? 'M356 1C368 45 371 48 415 60C371 72 368 75 356 129C344 75 341 72 297 60C341 48 344 45 356 1Z'
      : 'M356 1C364 49 367 52 415 60C367 68 364 71 356 129C348 71 345 68 297 60C345 52 348 49 356 1Z';
    const cutout = 'M356 34Q361 55 382 60Q361 65 356 89Q351 65 330 60Q351 55 356 34Z';
    // Keep each SVG self-contained, including when the settings page is hidden.
    const defs = svgElement('defs', {});
    function layer(name, contour) {
      const id = 'mimi-' + name + '-' + marks.length;
      const gradient = svgElement('linearGradient', { id, x1: '22%', y1: '0%', x2: '71%', y2: '100%' });
      gradient.append(
        svgElement('stop', { offset: '0%', 'stop-color': 'var(--' + name + '-start)' }),
        svgElement('stop', { offset: '100%', 'stop-color': 'var(--' + name + '-end)' })
      );
      defs.append(gradient);
      return svgElement('path', { d: contour, fill: 'url(#' + id + ')' });
    }
    svg.setAttribute('viewBox', '0 0 416 264');
    svg.setAttribute('aria-hidden', 'true');
    svg.classList.add('mimi-mark');
    const outline = svgElement('path', { d: sparkle + cutout, fill: 'currentColor', 'fill-rule': 'evenodd' });
    const fill = svgElement('path', { d: cutout, fill: 'currentColor', class: 'mimi-fill' });
    svg.replaceChildren(defs, layer('fenrir', fenrir), layer('mimi', mimi), outline, fill);
    marks.push(svg);
    return svg;
  }

  function renderTask() {
    if (document.hidden || !marks.length) return;
    const error = star.feedback && task.error;
    const active = star.feedback && task.active;
    const known = Number.isFinite(task.progress);
    const progress = active && known ? Math.min(1, Math.max(0, task.progress)) : 0;
    const percent = Math.round(progress * 100);
    let label = '';
    if (error) label = '任务出错';
    else if (active) label = known ? '任务进度 ' + percent + '%' : '任务进行中';
    for (const svg of marks) {
      svg.classList.toggle('mimi-error', error);
      svg.style.setProperty('--star-empty', (error ? 0 : 100 - percent) + '%');
    }
    if (settings) settings.status.textContent = label;
  }

  // Subscribe before the deferred jobs script can restore the current batch.
  window.addEventListener('mimi:taskstatus', ({ detail }) => {
    if (typeof detail?.active !== 'boolean' || typeof detail.error !== 'boolean') return;
    task = { active: detail.active, error: detail.error, progress: detail.progress };
    if (star.feedback) renderTask();
  });

  function renderStar() {
    if (timeBoundary !== undefined) window.clearTimeout(timeBoundary);
    timeBoundary = undefined;
    if (!marks.length || document.hidden) return;
    let color = classic;
    let hint = '固定暖粉色';
    if (star.mode === 'theme') {
      color = 'var(--accent)';
      hint = '随界面主题使用强调色';
    } else if (star.mode === 'time') {
      const now = new Date();
      const periods = [
        [6, '夜间', '#ac8bef'], [10, '清晨', '#ff9975'], [17, '白天', '#179fce'],
        [20, '傍晚', '#f08c52'], [30, '夜间', '#ac8bef']
      ];
      const [end, name, shade] = periods.find(([hour]) => now.getHours() < hour);
      color = shade;
      hint = name + ' · 下次切换 ' + String(end % 24).padStart(2, '0') + ':00';
      const next = new Date(now);
      next.setHours(end, 0, 0, 0);
      timeBoundary = window.setTimeout(renderStar, next - now);
    } else if (star.mode === 'custom') {
      color = star.color;
      hint = star.color.toUpperCase();
    }
    for (const svg of marks) svg.style.setProperty('--star-color', color);
    if (settings) {
      for (const radio of settings.radios) radio.checked = radio.value === star.mode;
      settings.custom.hidden = star.mode !== 'custom';
      settings.custom.value = star.color;
      settings.hint.textContent = hint;
      settings.feedback.checked = star.feedback;
    }
    renderTask();
  }

  function updateStar(change) {
    pendingStar = { ...pendingStar, ...change };
    try {
      // A newer tab may have written extensions before its storage event arrives.
      const saved = { ...parseStarRecord(localStorage.getItem(starKey)), ...pendingStar };
      localStorage.setItem(starKey, JSON.stringify(saved));
      star = starDisplay(saved);
      pendingStar = {};
      settings.warning.hidden = true;
    } catch {
      star = { ...star, ...change };
      settings.warning.hidden = false;
    }
    renderStar();
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function brandSettings(card) {
    const preview = element('div', 'mimi-preview');
    const logo = drawMark(svgElement('svg', { class: 'mimi-hero' }), false);
    const title = element('strong', '', 'MIMI ');
    title.append(element('b', '', 'Studio'));
    const sizes = element('div', 'mimi-sizes');
    for (const size of [16, 24, 36]) {
      sizes.append(drawMark(svgElement('svg', { width: size, height: size }), true), element('span', '', size + ' px'));
    }
    const layers = element('div', 'mimi-layers');
    layers.append(element('span', '', '芬里尔 · 后层'), element('span', '', '米米 · 前层'));
    preview.append(logo, title, layers, sizes);

    const controls = element('div', 'mimi-controls');
    const group = element('fieldset', 'mimi-modes');
    group.append(element('legend', '', '星芒颜色'));
    const radios = [];
    for (const [value, name] of Object.entries(starModes)) {
      const radio = element('input');
      radio.type = 'radio';
      radio.name = 'mimiStar';
      radio.value = value;
      radio.addEventListener('change', () => updateStar({ mode: value }));
      const label = element('label');
      label.append(radio, element('span', '', name));
      group.append(label);
      radios.push(radio);
    }
    const detail = element('div', 'mimi-detail');
    const custom = element('input');
    custom.type = 'color';
    custom.setAttribute('aria-label', '自定义星芒颜色');
    custom.addEventListener('input', () => updateStar({ color: custom.value }));
    const hint = element('span');
    detail.append(custom, hint);
    const toggle = element('label', 'preference mimi-feedback');
    const feedback = element('input');
    feedback.type = 'checkbox';
    feedback.setAttribute('role', 'switch');
    feedback.addEventListener('change', () => updateStar({ feedback: feedback.checked }));
    const status = element('span', 'mimi-status');
    toggle.append('任务状态反馈', status, feedback);
    const warning = element('div', 'hint', '浏览器无法保存，星芒设置仅在本页生效。');
    warning.setAttribute('role', 'status');
    warning.hidden = true;
    controls.append(card.querySelector('label[for="themePicker"]'), document.getElementById('themePicker'),
      group, detail, toggle, element('div', 'hint', '星芒随进度填满，出错时变红，结束后恢复。'), warning);
    const panel = element('div', 'mimi-brand');
    panel.append(preview, controls);
    card.append(panel);
    return { radios, custom, hint, feedback, status, warning };
  }

  // A retained WindowProxy can point at a different document after navigation.
  // Check the live document, not just the initial src or the requested URL.
  function applyFrame(frame) {
    try {
      const doc = frame?.contentDocument;
      const expected = frame?.dataset.panelUrl;
      if (!doc?.head || !expected) return false;
      const url = new URL(doc.URL);
      const match = /^\/plugin\/([A-Za-z0-9][A-Za-z0-9_.-]{0,39})\//.exec(url.pathname);
      if (!match || url.origin !== location.origin || url.pathname !== expected) return false;
      if (!doc.documentElement.dataset.bridgePanel && frame.parentElement?.getAttribute('aria-busy') === 'true') {
        doc.documentElement.dataset.panelPreparing = 'true';
      }
      doc.documentElement.dataset.bridgePanel = match[1];
      window.StudioImages?.install(doc);
      applyTokens(doc.documentElement);
      if (root.dataset.expert) doc.documentElement.dataset.expert = root.dataset.expert;
      if (root.dataset.motion) doc.documentElement.dataset.motion = root.dataset.motion;
      if (match[1] === 'toolflow') {
        for (const element of doc.querySelectorAll('.developer-tool')) element.hidden = root.dataset.expert !== 'on';
      }
      const files = ['theme', 'theme-panel'];
      if (root.dataset.studioTheme) {
        files.push('studio-themes');
        guardPicker(doc);
      }
      for (const file of files) {
        if (doc.head.querySelector(`link[data-bridge-style="${file}"]`)) continue;
        const link = doc.createElement('link');
        link.rel = 'stylesheet';
        link.dataset.bridgeStyle = file;
        link.href = location.origin + '/static/' + file + '.css';
        doc.head.appendChild(link);
      }
      return true;
    } catch { return false; } // inaccessible, detached or mid-navigation
  }

  function applyTokens(target) {
    target.dataset.theme = theme;
    if (!previewing && Object.hasOwn(studioThemes, mode)) target.dataset.studioTheme = mode;
    else delete target.dataset.studioTheme;
    if (!target.style) return;
    if (target.dataset.appearance) {
      for (const token of [...Object.keys(colorKeys), 'ui-font','ui-size','ui-gap','ui-pad','r','r-sm']) {
        target.style.removeProperty('--' + token);
      }
      delete target.dataset.appearance;
    }
    if (!overrides) return;
    target.dataset.appearance = previewing ? 'preview' : mode;
    const tokens = {...overrides.colors};
    if (previewing || mode === 'custom') {
      const {font, size, radius, gap, density} = overrides;
      if (font !== 'system') tokens['ui-font'] = fontStacks[font];
      tokens['ui-size'] = size + 'px';
      tokens['ui-gap'] = gap + 'px';
      tokens['ui-pad'] = {compact:5, normal:9, roomy:12}[density] + 'px';
      tokens.r = radius + 'px';
      tokens['r-sm'] = Math.round(radius * 0.6) + 'px';
    }
    for (const [name, value] of Object.entries(tokens)) target.style.setProperty('--' + name, value);
  }

  function activeProfile() {
    if (mode === 'custom') return custom || preset('ink');
    // Export only the portable palette. Zoned surfaces and motion stay local to the selected mode.
    if (Object.hasOwn(studioThemes, mode)) {
      const profile = preset('porcelain');
      const colors = studioColors[mode].split(' ');
      Object.keys(swatches).forEach((name, i) => { profile.colors[name] = '#' + colors[i]; });
      const c = profile.colors;
      Object.assign(c, {'lamp-ready':c.ok,'lamp-active':c.accent,'lamp-wait':c.warn,'lamp-off':c.dim,'lamp-error':c.err});
      return profile;
    }
    return preset(mode === 'system' ? (light?.matches ? 'porcelain' : 'ink') : mode);
  }
  function render(next, draft = null) {
    mode = next;
    previewing = draft;
    const profile = draft || activeProfile();
    theme = fallback(profile.base);
    overrides = (draft || mode === 'custom' || Object.hasOwn(studioThemes, mode) || theme !== profile.base) ? profile : null;
    if (Object.hasOwn(studioThemes, mode)) guardPicker(document);
    applyTokens(root);
    root.dataset.themeMode = mode;
    if (meta) meta.content = overrides?.colors.panel || chrome[theme];
    for (const picker of pickers) picker.value = mode;
    editor?.fill(profile);
    applyFrame(document.getElementById('panelFrame'));
    window.dispatchEvent(new CustomEvent('bridge:themechange', { detail: { mode, theme } }));
  }

  function set(next) {
    if (!modes.includes(next)) return false;
    fileGeneration++;
    try { localStorage.setItem(key, next); } catch { /* private mode: remember in this page */ }
    render(next);
    editor?.note('');
    return true;
  }

  function preview(profile) {
    const result = check(profile);
    if (result.ok) {
      fileGeneration++;
      render(mode, {...profile, colors:{...profile.colors}});
      editor?.note('正在预览，保存后生效。' + result.message);
    } else editor?.note(result.message, true);
    return result.ok;
  }
  function cancel() {
    fileGeneration++;
    render(mode);
    editor?.note('已恢复当前主题。');
  }
  function persist(text) {
    const before = localStorage.getItem(appearanceKey);
    if (text === null) localStorage.removeItem(appearanceKey);
    else localStorage.setItem(appearanceKey, text);
    try { localStorage.setItem(key, text === null ? 'system' : 'custom'); }
    catch (error) {
      if (before == null) localStorage.removeItem(appearanceKey);
      else localStorage.setItem(appearanceKey, before);
      throw error;
    }
  }
  function save(profile) {
    const result = check(profile);
    if (!result.ok) {
      editor?.note(result.message, true);
      return false;
    }
    const text = JSON.stringify(profile);
    try {
      persist(text);
    } catch {
      editor?.note('浏览器无法保存外观，请导出备份。', true);
      return false;
    }
    fileGeneration++;
    custom = JSON.parse(text);
    render('custom');
    editor?.note('自定义外观已保存。' + result.message);
    return true;
  }
  function reset() {
    try {
      persist(null);
    } catch {
      editor?.note('浏览器无法重置外观。', true);
      return false;
    }
    custom = null;
    fileGeneration++;
    render('system');
    editor?.note('已恢复跟随系统。');
    return true;
  }
  function exportJSON() {
    return JSON.stringify(previewing || activeProfile(), null, 2);
  }
  function importJSON(text) {
    if (typeof text === 'string' && text.length <= 8192) {
      try {
        if (encodeURIComponent(text).replace(/%../g, 'x').length <= 8192) return preview(JSON.parse(text));
      } catch { /* Invalid JSON or malformed Unicode. */ }
    }
    editor?.note('请选择不超过 8 KB 的有效外观 JSON。', true);
    return false;
  }

  function appearanceEditor(container) {
    const byId = id => document.getElementById(id);
    const inputs = {};
    const output = byId('themeResult');
    function note(text, error = false) {
      output.textContent = text;
      output.classList.toggle('appearance-warning', error);
    }
    function field(host, id, title, options) {
      const label = element('label', '', title);
      const input = inputs[id] = element(options && !Array.isArray(options) ? 'select' : 'input');
      if (!options) input.type = 'color';
      else if (Array.isArray(options)) {
        input.type = 'number';
        [input.min, input.max] = options;
      } else {
        for (const [key, name] of Object.entries(options)) {
          const option = element('option', '', name);
          option.value = key;
          input.append(option);
        }
      }
      input.setAttribute('aria-label', title);
      label.append(input);
      host.append(label);
    }
    const layout = byId('themeLayout');
    field(layout, 'base', '基础配色', bases);
    field(layout, 'font', '界面字体', fonts);
    field(layout, 'size', '字号（px）', [13,18]);
    field(layout, 'density', '控件密度', densities);
    field(layout, 'gap', '间距（px）', [4,18]);
    field(layout, 'radius', '圆角（px）', [0,22]);
    for (const [title, tokens] of [['界面色板', swatches], ['插件状态灯', lamps]]) {
      const group = element('fieldset', 'appearance-grid appearance-palette');
      group.append(element('legend', '', title));
      for (const [id, name] of Object.entries(tokens)) field(group, id, name);
      byId('themeColors').append(group);
    }
    function fill(profile) {
      for (const [id, input] of Object.entries(inputs)) input.value = profile.colors[id] ?? profile[id];
    }
    function draft() {
      const data = preset(inputs.base.value);
      for (const id of ['font','density']) data[id] = inputs[id].value;
      for (const id of ['size','gap','radius']) data[id] = Number(inputs[id].value);
      for (const id of Object.keys(colorKeys)) data.colors[id] = inputs[id].value;
      return data;
    }
    container.addEventListener('input', event => {
      if (event.target === byId('themeFile')) return;
      fileGeneration++;
      if (event.target === inputs.base) {
        const palette = preset(inputs.base.value);
        for (const [id, value] of Object.entries(palette.colors)) inputs[id].value = value;
      }
      const result = check(draft());
      note(result.ok ? '修改尚未保存。' + result.message : result.message, !result.ok);
    });
    byId('themePreview').onclick = () => preview(draft());
    byId('themeSave').onclick = () => save(draft());
    byId('themeCancel').onclick = cancel;
    byId('themeReset').onclick = () => {
      if (window.confirm('删除已保存的自定义外观并恢复跟随系统？')) reset();
    };
    const file = byId('themeFile');
    byId('themeImport').onclick = () => file.click();
    file.onchange = async () => {
      const selected = file.files?.[0];
      file.value = '';
      if (!selected) return;
      const ticket = ++fileGeneration;
      if (selected.size > 8192) return note('外观文件不能超过 8 KB。', true);
      try {
        const text = await selected.text();
        if (ticket === fileGeneration) importJSON(text);
      } catch { if (ticket === fileGeneration) note('无法读取外观文件。', true); }
    };
    byId('themeExport').onclick = () => {
      const profile = draft(), result = check(profile);
      if (!result.ok) return note(result.message, true);
      const link = element('a');
      link.href = URL.createObjectURL(new Blob([JSON.stringify(profile, null, 2)], {type:'application/json'}));
      link.download = 'MIMI-theme.json';
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    };
    container.addEventListener('toggle', () => {
      if (container.open) return;
      fileGeneration++;
      if (previewing) cancel();
    });
    fill(activeProfile());
    return {fill, note};
  }

  function bind() {
    for (const id of ['themePicker', 'toolbarTheme']) {
      const picker = document.getElementById(id);
      if (!picker) continue;
      for (const [value, label] of Object.entries(studioThemes)) {
        if (picker.add) picker.add(new Option(label, value));
      }
      pickers.push(picker);
      picker.value = mode;
      picker.addEventListener('change', () => set(picker.value));
    }
    const header = document.querySelector('header .brand > svg');
    if (header) drawMark(header, true);
    const card = document.querySelector('.theme-card');
    if (card) settings = brandSettings(card);
    const container = document.getElementById('themeEditor');
    if (container) {
      card?.append(container);
      editor = appearanceEditor(container);
    }
    document.addEventListener('visibilitychange', renderStar);
    renderStar();
  }

  const appearance = Object.freeze({preset, check, preview, cancel, save, reset, exportJSON, importJSON});
  window.BridgeTheme = Object.freeze({ get: () => mode, set, applyFrame, appearance });
  const saved = read(key);
  render(modes.includes(saved) ? saved : 'system');
  const follow = () => { if (mode === 'system' && !previewing) render('system'); };
  if (light?.addEventListener) light.addEventListener('change', follow);
  else light?.addListener?.(follow);
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === appearanceKey || event.key === null) {
      fileGeneration++;
      editor?.note('其他窗口已更改外观。');
    }
    if (event.key === appearanceKey || event.key === null) {
      custom = decode(event.newValue);
      if (mode === 'custom') render(mode);
    }
    if (event.key === key || event.key === null) render(modes.includes(event.newValue) ? event.newValue : 'system');
    if (event.key === starKey || event.key === null) {
      pendingStar = {};
      star = starDisplay(parseStarRecord(event.newValue));
      if (settings) settings.warning.hidden = true;
      renderStar();
    }
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, { once: true });
  else bind();
})();
