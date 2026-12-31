(() => {
  'use strict';
  const images = typeof module !== 'undefined' && module.exports ? require('./image-review.js') : window.ToolflowImages;
  const layouts = typeof module !== 'undefined' && module.exports ? require('./layout.js') : window.ToolflowLayout;
  const controls = new Set(['width','height','aspect_ratio','megapixels','seed','noise_seed',
    'steps','cfg','sampler','sampler_name','scheduler','denoise']);

  function prompts(current, fields, value) {
    const mimi = current.kind === 'mimi';
    const text = fields.filter(f => ['text','textarea','string'].includes(f.type));
    const keys = mimi ? ['76.value'] : current.prompt_slot ? [current.prompt_slot] : ['positive','prompt'];
    const main = keys.map(key => text.find(f => f.key === key)).find(Boolean);
    const negatives = [];
    if (mimi) {
      for (const [side, key, zero] of [['MOSS','26.text','on475'], ['K2','454.text','on474']]) {
        if (value('mode') !== '双采' && value('mode') !== side + ' 单采') continue;
        if (fields.some(f => f.key === zero) && current.fields.some(f => f.key === key)) {
          negatives.push({key, zero, label:side + ' 负向'});
        }
      }
    } else if (text.some(f => f.key === 'negative' && f !== main)) {
      negatives.push({key:'negative', label:'负向提示词'});
    }
    return {main, negatives};
  }

  function mossLayout(layout) {
    const {width, height} = layout;
    if (width % 16 || height % 16) throw Error('MOSS 构图宽高须为 16 的倍数');
    if (!layout.items.length) throw Error('MOSS 构图至少需要一个可见区域');
    const items = layout.items.map(item => {
      const [top, left, bottom, right] = item.bbox;
      const bbox = [left + width / 2, top + height / 2, right + width / 2, bottom + height / 2];
      if (bbox[0] < 0 || bbox[1] < 0 || bbox[2] > width || bbox[3] > height ||
          bbox[2] <= bbox[0] || bbox[3] <= bbox[1]) throw Error('MOSS 构图区域超出画幅或过小');
      if (!item.caption.trim() || (item.label === 'text' && !item.text.trim())) throw Error('请补充构图区域描述和文字');
      return {...item, bbox};
    });
    return {width, height, summary:layout.summary, items, bbox_format:'xyxy', bbox_coord_space:'abs'};
  }

  function matchingParams(fields, params) {
    const candidates = fields.filter(f => controls.has(f.input || f.key) || f.key.endsWith('.action'));
    const seed = params.seed ?? params.noise_seed;
    const sampler = {seed, seed_text:typeof seed === 'string' ? seed : '', steps:params.steps, cfg:params.cfg,
      sampler:params.sampler_name ?? params.sampler, scheduler:params.scheduler, denoise:params.denoise};
    const result = images.parameters({size:[params.width,params.height], sampler}, candidates);
    for (const f of candidates) {
      const name = f.input || f.key;
      if (!['megapixels','aspect_ratio'].includes(name)) continue;
      const next = images.matchOption(f, params[name]);
      if (next !== undefined) result[f.key] = next;
    }
    return result;
  }

  function review(current, fields, value, data) {
    const {main, negatives} = prompts(current, fields, value);
    const changes = [], notes = [];
    const add = (label, edits, checked = true) => changes.push({label, edits, checked});
    if (data.positive?.trim()) {
      if (main) add(main.label || '主提示词', {[main.key]:data.positive});
      else notes.push('当前分支缺少可编辑的主提示词');
    }
    if (data.negative?.trim()) {
      if (!negatives.length) notes.push('当前分支缺少负向输入');
      for (const {key, label, zero} of negatives) {
        add(label + (zero && value(zero) ? ' · 关闭负向置零' : ''), {[key]:data.negative, ...(zero ? {[zero]:false} : {})});
      }
    }
    const supportsLayout = current.kind === 'mimi' && fields.some(f => f.key === 'use_layout') &&
      current.fields.some(f => f.key === 'layout_json') && value('mode') !== 'K2 单采';
    if (data.layout) {
      if (supportsLayout) {
        try {
          const layout = mossLayout(data.layout);
          const body = changes.find(item => Object.hasOwn(item.edits, '76.value'));
          const withText = JSON.stringify(layout);
          const withoutText = JSON.stringify({...layout, summary:{...layout.summary, caption:''}});
          add('启用 MOSS 构图 · 区域与画幅，正文跟随主提示词勾选', {
            use_layout:true,
            get layout_json() { return body?.checked ? withText : withoutText; }
          });
        }
        catch (error) { notes.push(error.message); }
      } else {
        const variant = current.variant ? value(current.variant) : null;
        const targets = current.input_tools?.find(group => group.variant === variant)?.layouts || [];
        const active = targets.filter(spec => fields.some(f => f.key === spec.key));
        if (!active.length) notes.push('当前分支无法导入 MOSS 区域，可单独使用正文或画幅');
        for (const spec of active) {
          try {
            const {edits,count} = layouts.fromCreative(spec,value,mossLayout(data.layout));
            const size = spec.kind === 'moss' ? '使用创作画幅和构图描述' : '按当前画布换算';
            add('MOSS 构图 #' + spec.node + ' · 替换原有 ' + count + ' 个区域，' + size, edits, false);
          } catch (error) { notes.push('#' + spec.node + ' · ' + error.message); }
        }
      }
    } else if (supportsLayout && value('use_layout') && data.positive) {
      add('关闭 MOSS 构图，改用主提示词', {use_layout:false}, false);
    }
    if (data.params && Object.keys(data.params).length) {
      const params = matchingParams(fields, data.params);
      for (const [key, next] of Object.entries(params)) {
        if (key.endsWith('.action')) continue;
        const f = fields.find(item => item.key === key);
        const edits = {[key]:next};
        if (params[key + '.action']) edits[key + '.action'] = 'fixed';
        add([f.section, f.label || key].filter(Boolean).join(' · '), edits, false);
      }
      if (!Object.keys(params).length) notes.push('没有可匹配的画幅或采样参数');
    }
    return {changes, notes};
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {review};
    return;
  }
  const link = window.parent.BridgeWorkshop?.workflow;
  let incoming;
  const available = () => !!link?.available(document);
  function requested() {
    incoming = link?.take(document);
    return incoming?.workflow;
  }

  function connect({state, styles, $, edit, render, value, activeFields:fields, recipeKeys, references,
      el, select, dialog, modal, button, guard, line, code, input, notify}) {
    const workflowName = () => $('select').selectedOptions[0]?.text || state.id;
    function snapshot() {
      const current = state.current;
      if (!current || state.loading) return null;
      const draft = {version:current.version, revision:current.revision, edits:state.draft,
        styles:state.draftStyles, info:state.draftInfo, picked:state.picked, preview:state.preview,
        uploads:current.uploads, thumbnails:current.thumbnails, imageUndo:current.imageUndo, sceneUndo:current.sceneUndo};
      return {workflow:state.id, draft};
    }
    function send(data) {
      if (!available()) throw Error('请在主界面启用创作中心后重试');
      if (state.busy || state.loading) throw Error('工作流正忙，请稍后再试');
      const current = state.current;
      link.send(document, {workflow:current && state.id, title:current && workflowName(), ...data});
      if (modal.open) modal.close();
    }

    function exportDraft() {
      const visibleFields = fields();
      const {main, negatives} = prompts(state.current, visibleFields, value);
      const positive = main && value(main.key);
      const options = negatives.filter(f => (!f.zero || !value(f.zero)) && value(f.key));
      const negative = select(options.map(f => [f.key, f.label]), options[0]?.key, '随稿带入的负向提示词');
      const params = {}, groups = [];
      for (const f of visibleFields) {
        const name = f.input || f.key;
        if (controls.has(name)) params[f.key] = {name, label:[f.section, f.label].join(' · '), value:value(f.key)};
        if (f.type === 'loras' && value(f.key)?.length) groups.push({name:f.label, rows:value(f.key)});
      }
      const stacks = [];
      if (state.current.kind === 'mimi') {
        for (const [side, name] of [['m','MOSS'], ['k','K2']]) {
          if (value('mode') !== '双采' && value('mode') !== name + ' 单采') continue;
          const keys = recipeKeys(side).map(value).filter(Boolean);
          if (keys.length) stacks.push({name, keys});
        }
      }
      const include = input('', '附带画风', 'checkbox');
      include.checked = true;
      const sections = [el('small', '', '正向正文、所选负向、画幅和采样参数将送至创作中心预览。')];
      if (positive) sections.push(code(positive));
      if (options.length) {
        const preview = code(value(negative.value));
        negative.onchange = () => { preview.textContent = value(negative.value); };
        sections.push(line(negative), preview);
      }
      if (stacks.length || groups.length) {
        const label = el('label', 'ac-line');
        label.append(include, '附带画风与 LoRA · ' + [...groups,...stacks].map(x => x.name).join('、'));
        sections.push(label);
      }
      const current = state.current;
      const deliver = button('送往创作中心', async () => {
        deliver.disabled = true;
        try {
          const stylesToSend = include.checked ? [...groups] : [];
          if (include.checked) {
            for (const {name, keys} of stacks) stylesToSend.push({name, rows:(await styles.read(keys)).flat()});
          }
          if (!modal.open || !deliver.isConnected || state.current !== current) return;
          send({positive, negative:negative.value ? value(negative.value) : '', params, groups:stylesToSend});
        } finally { deliver.disabled = false; }
      }, 'ac-primary');
      dialog('创作中心 · ' + workflowName(), ...sections, line(deliver, button('只打开创作中心', () => send({open:true}))));
    }

    function previewDraft(data) {
      const {changes, notes} = review(state.current, fields(), value, data);
      const previews = [];
      const items = changes.map(item => {
        const box = input('', item.label, 'checkbox');
        box.checked = item.checked;
        box.onchange = () => {
          item.checked = box.checked;
          for (const refresh of previews) refresh();
        };
        const label = el('label', 'ac-line');
        label.append(box, item.label);
        const preview = code('');
        const refresh = () => {
          const details = Object.entries(item.edits).map(([key, next]) => key + ' · ' + (value(key) ?? '') + ' → ' + next);
          preview.textContent = details.join('\n');
        };
        refresh();
        if (item.edits.layout_json) previews.push(refresh);
        const block = el('div');
        block.append(label, preview);
        return block;
      });
      const apply = button('应用所选项', () => {
        const selected = changes.filter(x => x.checked);
        if (!selected.length) throw Error('请先勾选要应用的内容');
        for (const item of selected) for (const [key, next] of Object.entries(item.edits)) edit(key, next);
        render();
        modal.close();
        notify('已写入当前草稿 · ' + selected.map(x => x.label).join('、'));
      }, 'ac-primary');
      apply.disabled = !changes.length;
      dialog('创作中心 → ' + workflowName(), el('strong', '', data.title),
        ...notes.map(note => el('small', '', note)), ...items, line(apply, button('取消', () => modal.close())));
    }

    function loaded(previous) {
      const saved = link?.restore(document, state.id) || previous;
      if (saved) {
        if (state.current.version === saved.version && state.current.revision === saved.revision) {
          Object.assign(state.draft, saved.edits);
          Object.assign(state.draftStyles, saved.styles);
          Object.assign(state.draftInfo, saved.info);
          state.picked = Object.assign(Object.create(null), saved.picked);
          state.preview = saved.preview;
          state.current.uploads = saved.uploads;
          state.current.thumbnails = saved.thumbnails;
          state.current.imageUndo = saved.imageUndo;
          state.current.sceneUndo = saved.sceneUndo;
          render();
          notify('已恢复离开前的工作流草稿');
        } else notify('工作流版本或画风已更新，旧草稿未自动恢复', true);
      }
      if (!incoming) return;
      const data = incoming;
      incoming = null;
      if (data.workflow !== state.id) return notify('目标工作流已不可用，请回创作中心重新选择', true);
      if (data.open) return;
      if (data.archive) return guard(() => styles.importArchive(data.archive))();
      if (data.items) return styles.importRows(data.items, data.title);
      if (data.file) return data.reference ? references.review([data.file]) : images.inspect([data.file], true);
      previewDraft(data);
    }

    $('creative').onclick = guard(exportDraft);
    Object.assign(window.ToolflowCreative, {loaded, snapshot, image:file => send({file}), async output(item) {
      const current = state.current;
      const url = window.BridgeSDK.safeUrl(item.url);
      if (!url) throw Error('图片地址不可用');
      const response = await fetch(url);
      if (!response.ok) throw Error('生成图片读取失败');
      const blob = await response.blob();
      if (current !== state.current) throw Error('工作流已切换，请重新选择作品');
      send({file:new File([blob], item.filename || 'result.png', {type:blob.type})});
    }});
  }
  window.ToolflowCreative = {connect, requested, available};
})();
