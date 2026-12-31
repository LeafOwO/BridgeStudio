(() => {
  'use strict';
  const testing = typeof module !== 'undefined' && module.exports;
  const layouts = testing ? require('./layout.js') : window.ToolflowLayout;
  const images = testing ? require('./image-review.js') : window.ToolflowImages;
  const channels = {standard:'透视参考图', depth:'深度图', lineart:'线稿', normal:'法线图', bbox:'编号框截图'};

  function controlMode(name) {
    const text = String(name || '').toLowerCase();
    if (/depth|深度/.test(text)) return 'depth';
    if (/line[ _-]?art|线稿/.test(text)) return 'lineart';
    if (/normal|法线/.test(text)) return 'normal';
    if (/openpose|dwpose|canny|scribble|segmentation|inpaint|softedge|tile|\bpose\b|姿势/.test(text)) return 'other';
    return '';
  }

  function imageTargets(slots, value) {
    const result = Object.fromEntries(Object.keys(channels).map(key => [key,[]]));
    for (const slot of slots) {
      if (slot.role === 'mask') continue;
      const controls = slot.controls || [];
      const types = new Set(controls.map(c => c.preprocessor ? 'standard' :
        controlMode(c.key ? value(c.key) : c.name)).filter(Boolean));
      if (types.size > 1 || types.has('other')) continue;
      const processor = controls.find(c => c.preprocessor)?.preprocessor;
      const mode = [...types][0] || controlMode(slot.hint);
      const label = slot.label + (processor ? ' → ' + processor + ' 预处理' : '');
      if (mode) {
        if (result[mode]) result[mode].push({...slot,label});
      } else {
        const control = controls.length || slot.label.includes('控制图');
        if (!control) {
          result.standard.push(slot);
          result.bbox.push(slot);
        }
        if (control || slot.label.startsWith('图片 ')) {
          for (const name of ['depth','lineart','normal']) {
            result[name].push({...slot,label:label+' · 请核对类型',manual:true});
          }
        }
      }
    }
    return result;
  }

  function destinations(current, fields, tools, value, id) {
    const byKey = new Map(fields.map(f => [f.key,f]));
    const visible = slot => byKey.has(slot.key);
    const mimi = current.kind === 'mimi';
    const prompts = (tools.prompts || []).filter(p => visible(p) &&
      ['textarea','string','text'].includes(byKey.get(p.key).type));
    const primary = mimi ? '76.value' : current.prompt_slot;
    if (['textarea','string','text'].includes(byKey.get(primary)?.type) && !prompts.some(p => p.key === primary)) {
      prompts.unshift({key:primary, node:mimi ? '76' : '', title:byKey.get(primary).label});
    }
    const camera = prompts.map(p => ({key:p.key, label:(p.node ? '#' + p.node + ' · ' : '') + p.title}));
    const layout = [];
    const names = {moss:'MOSS 布局',kj:'KJ 提示词',core:'区域框'};
    for (const spec of tools.layouts || []) {
      if (mimi ? !byKey.has('use_layout') || value('mode') === 'K2 单采' : !visible(spec)) continue;
      if (spec.kind !== 'moss' && (!byKey.has(spec.width) || !byKey.has(spec.height))) continue;
      if (spec.kind === 'kj' && spec.mode && value(spec.mode) === 'always' &&
          (spec.linked_import || spec.imported && value(spec.imported))) continue;
      layout.push({...spec, prompt:byKey.has(spec.prompt) ? spec.prompt : null, label:'#' + spec.node + ' · ' + names[spec.kind]});
    }
    const variant = current.variant && value(current.variant);
    const native = id === 'moss' || /^mimi_moss_k2(_native)?$/.test(id) && variant === 'moss';
    const models = fields.filter(f => ['unet_name','ckpt_name','diffusion_model'].includes(f.input || f.key));
    const mossModel = models.length && models.every(f => /moss/i.test(value(f.key)));
    if (!mimi && !['dual','k2'].includes(variant) && (models.length ? mossModel : native)) {
      for (const p of camera) {
        if (native && p.key !== primary) continue;
        layout.push({...p, kind:'prompt', label:p.label + ' · BBox 正向词'});
      }
    }
    const sizes = (tools.sizes || []).filter(s => s.ratio ? byKey.has(s.ratio) && byKey.has(s.megapixels) :
      byKey.has(s.width) && byKey.has(s.height));
    if (mimi && byKey.has('19.aspect_ratio') && byKey.has('19.megapixels')) {
      sizes.push({node:'19',ratio:'19.aspect_ratio',megapixels:'19.megapixels',multiple:'19.multiple'});
    }
    const inputs = (tools.images || []).filter(s => byKey.get(s.key)?.type === 'image');
    return {camera,layout,sizes,byKey, ...imageTargets(inputs,value)};
  }

  // ComfyUI ResolutionSelector defines 1 MP as 1024² pixels and rounds each side to a multiple.
  const megapixel = 1024 * 1024;
  function sizeEdits(target, fields, width, height) {
    const edits = {};
    function set(key, raw) {
      const field = fields.get(key);
      const next = images.matchOption(field, raw);
      if (next === undefined) throw Error(field.label + ' 不支持当前画幅，请调整分辨率');
      edits[key] = next;
    }
    if (target.ratio) {
      const gcd = (a,b) => b ? gcd(b,a % b) : a;
      const unit = gcd(width,height);
      const equivalent = fields.get(target.ratio).options?.find(option => {
        const ratio = String(option).match(/^(\d+):(\d+)\b/);
        return ratio && width * Number(ratio[2]) === height * Number(ratio[1]);
      });
      set(target.ratio, equivalent ?? (width / unit) + ':' + (height / unit));
      set(target.megapixels, width * height / megapixel);
    } else {
      set(target.width,width);
      set(target.height,height);
    }
    return edits;
  }

  function outputSize(size, value, layout, sync) {
    if (!size) return layout;
    if (!size.ratio) return sync ? layout : {width:Number(value(size.width)),height:Number(value(size.height))};
    const multiple = Number(size.multiple && value(size.multiple) || 8);
    const align = pixels => {
      const units = pixels / multiple;
      const floor = Math.floor(units);
      // Match Python round() on exact ties.
      return (units - floor === 0.5 && floor % 2 === 0 ? floor : Math.round(units)) * multiple;
    };
    if (sync) return {width:align(layout.width),height:align(layout.height)};
    const match = String(value(size.ratio)).match(/^(\d+):(\d+)\b/);
    if (!match) throw Error('请检查工作流画幅比例');
    const scale = Math.sqrt(value(size.megapixels) * megapixel / (match[1] * match[2]));
    return {width:align(match[1] * scale),height:align(match[2] * scale)};
  }

  // The model consumes centered yxyx. Layout editors consume absolute xyxy or normalized xywh.
  function spatialPrompt(layout, width, height) {
    const items = layout.items.map(({label,caption,text,bbox}) => {
      const [x1,y1,x2,y2] = bbox;
      const x = n => Math.round(n * width / layout.width) - Math.floor(width / 2);
      const y = n => Math.round(n * height / layout.height) - Math.floor(height / 2);
      const box = [y(y1),x(x1),y(y2),x(x2)];
      if (box[0] >= box[2] || box[1] >= box[3]) throw Error('缩放后区域过小，请调整画框');
      return {label,caption,bbox:box,...(label === 'text' ? {text} : {})};
    });
    return JSON.stringify({width,height,summary:layout.summary,items,bbox_coord_space:'abs_centralized',bbox_format:'yxyx'});
  }

  function layoutEdits(spec, value, layout, sync, size, mimi) {
    if (spec.kind === 'prompt') {
      if (value('quality_prefix')) throw Error('发送 BBox 正向词前请清空外部质量前缀');
      const {width,height} = outputSize(size,value,layout,sync);
      if (![width,height].every(v => Number.isInteger(v) && v > 0)) throw Error('请检查当前工作流画幅');
      return {[spec.key]:spatialPrompt(layout,width,height)};
    }
    const targetSize = mimi && !sync && !value('use_layout') && size ? outputSize(size,value,layout,false) : null;
    const {edits} = layouts.fromCreative(spec,value,layout,{syncSize:sync,targetSize});
    if (mimi) edits.use_layout = true;
    if (spec.prompt) edits[spec.prompt] = layout.summary.caption;
    return edits;
  }

  function withCamera(text, camera) {
    // Replace our previous generated camera line when the shot changes.
    const lines = text.split('\n').filter(line => !line.startsWith('[Camera & Perspective Reference] Projection:'));
    const base = lines.join('\n');
    return base.includes(camera) ? base : [base,camera].filter(Boolean).join('\n');
  }

  function promptText(raw) {
    if (!raw.trim().startsWith('{')) return raw;
    try { return JSON.parse(raw).summary?.caption ?? raw; }
    catch { return raw; } // Freeform prompts may also begin with a brace.
  }

  if (testing) {
    module.exports = {destinations, sizeEdits, spatialPrompt, layoutEdits, withCamera};
    return;
  }

  function connect({state,$,value,edit,render,el,select,input,line,button,guard,modal,dialog,notify,
                    tools,activeFields,references,run,draftStamp}) {
    const preferences = new Map();
    let repeat;
    $('undo-scene').onclick = guard(() => {
      const previous = state.current?.sceneUndo;
      if (state.busy || !previous) return;
      if (previous.some(row => value(row.key) !== row.next)) throw Error('构图字段已被修改，无法整组撤回');
      for (const {key,before,edited} of previous) {
        edit(key,before);
        if (!edited) delete state.draft[key];
      }
      state.current.sceneUndo = null;
      repeat = null;
      render();
      notify('已撤回构图填入');
    });

    return async function openScene(scene, sent, quick) {
      if (!state.current || state.loading) throw Error('请先在专属控制台选择工作流');
      if (state.busy || modal.open) throw Error('请先完成当前操作');
      if (state.pendingReceipt) throw Error('请先在专属控制台核对上次提交回执');
      const current = state.current, mimi = current.kind === 'mimi';
      const variant = mimi ? value('mode') : current.variant && value(current.variant);
      const key = JSON.stringify([state.id,current.version,variant]);
      const targets = destinations(current, activeFields(), tools(), value, state.id);
      const config = preferences.get(key) || {routes:{}, regions:new Map()};
      preferences.set(key,config);
      const {width,height,items} = scene.layout;
      const form = el('div','tf-send');
      const header = el('div','tf-scene-info');
      const workflow = $('select').selectedOptions[0]?.text || state.id;
      header.append(el('strong','', workflow),el('span','',width+' × '+height));
      const routes = [], pictures = new Map();
      const image = el('img','tf-scene-preview');
      image.alt = '构图输出预览';
      function preview(mode) {
        if (!pictures.has(mode)) pictures.set(mode,scene.preview(mode));
        image.src = pictures.get(mode);
      }
      const routesBox = el('div','tf-routes');
      const outputTypes = {...channels, layout:'BBox 布局',camera:'镜头提示词'};
      for (const [mode,label] of Object.entries(outputTypes)) {
        const slots = targets[mode];
        if (!slots.length) continue;
        const saved = config.routes[mode];
        const auto = slots.length === 1 && !slots[0].manual ? slots[0].key : '';
        const destination = slots.find(s => s.key === saved?.target)?.key || auto;
        const pick = select([['','请选择目标节点'], ...slots.map(s => [s.key,s.label])],destination,label+'目标');
        const enabled = input('',label,'checkbox');
        const autoEnable = mode === 'layout' ? items.length > 0 : mode !== 'bbox' && (mode !== 'camera' || !routes.length);
        enabled.checked = scene.output && !quick ? scene.output === mode : saved?.enabled ?? (autoEnable && !!auto);
        const caption = el('label');
        caption.append(enabled,label);
        const row = line(caption,pick);
        const update = () => {
          config.routes[mode] = {enabled:enabled.checked, target:pick.value};
          if (mode in channels && enabled.checked && pick.value) {
            for (const other of routes) {
              if (other.mode === mode || !(other.mode in channels) || other.pick.value !== pick.value) continue;
              other.enabled.checked = false;
              config.routes[other.mode] = {enabled:false, target:pick.value};
            }
          }
          refresh();
          if (mode in channels) preview(mode);
          if (mode === 'layout') preview('bbox');
        };
        enabled.onchange = update;
        pick.onchange = () => { enabled.checked = true; update(); };
        if (mode in channels) {
          const view = button('预览', () => preview(mode));
          view.setAttribute('aria-label','预览'+label);
          row.append(view);
        }
        routes.push({mode,enabled,pick,slots,label});
        routesBox.append(row);
      }
      const grid = el('div','tf-scene-grid');
      grid.append(image,routesBox);
      form.append(header,grid);
      preview(routes.find(r => r.enabled.checked && r.mode in channels)?.mode || 'bbox');
      if (!routes.length) routesBox.append(el('p','bad','当前分支没有可写的图片、布局或正向提示词节点。'));
      else if (scene.output && !targets[scene.output].length) {
        form.append(el('small','bad','当前分支没有兼容的'+outputTypes[scene.output]+'输入，请选择其他输出或切换工作流。'));
      }
      const sync = input('','同步分辨率','checkbox');
      const sizeLabel = el('label');
      sizeLabel.append(sync,'同步分辨率');
      const sizeChoices = targets.sizes.map(s => [s.node, '#' + s.node + (s.ratio ? ' · 画幅比例与百万像素' : ' · 宽高')]);
      const size = select([['','选择尺寸节点'], ...sizeChoices],config.size || (sizeChoices.length === 1 ? sizeChoices[0][0] : ''),'尺寸节点');
      sync.checked = config.sync ?? false;
      sync.onchange = () => {config.sync = sync.checked;refresh();};
      size.onchange = () => {config.size = size.value;refresh();};
      const hint = el('small');
      const status = el('small','bad');
      form.append(line(sizeLabel,size),hint,status);
      const camera = el('textarea');
      camera.setAttribute('aria-label','追加镜头提示词');
      camera.value = config.cameraSource === scene.camera ? config.camera : scene.camera;
      camera.oninput = () => {config.cameraSource = scene.camera;config.camera = camera.value;};
      const details = el('div','tf-regions');
      const summary = el('textarea');
      summary.setAttribute('aria-label','全局描述');
      summary.placeholder = '全局描述';
      const primary = mimi ? '76.value' : current.prompt_slot || targets.camera[0]?.key;
      const main = primary ? String(value(primary) || '') : '';
      summary.value = config.main === main ? config.caption : promptText(main);
      summary.oninput = () => {config.main = main;config.caption = summary.value;};
      details.append(el('strong','','区域描述 · '+items.length),summary);
      const regions = items.map((item,i) => {
        // Depth sorting and 2D layer changes can reorder the same objects between shots.
        const ident = JSON.stringify([item.sourceId ?? i,item.name,item.label,item.text]);
        const record = config.regions.get(ident) || {label:item.label, caption:item.caption || item.name, text:item.text};
        const type = select([['object','物体'],['character','人物'],['text','文字']],record.label,'区域类型 '+(i+1));
        const caption = input(record.caption,'区域描述 '+(i+1));
        const text = input(record.text,'画面文字 '+(i+1));
        text.hidden = type.value !== 'text';
        type.onchange = caption.oninput = text.oninput = () => {
          text.hidden = type.value !== 'text';
          Object.assign(record,{label:type.value, caption:caption.value, text:text.value});
          config.regions.set(ident,record);
        };
        const number = el('span','',item.number ? '#' + item.number : '2D');
        number.title = item.name;
        details.append(line(number,type,caption,text));
        return {item,type,caption,text};
      });
      const selected = mode => {
        const row = routes.find(r => r.mode === mode && r.enabled.checked);
        return row?.slots.find(s => s.key === row.pick.value);
      };
      const sizeTarget = () => targets.sizes.find(s => s.node === size.value);
      function refresh() {
        const spec = selected('layout');
        status.hidden = !spec?.upstream && !spec?.linked_characters;
        status.textContent = spec?.upstream ? '上游连接了 bboxes，更新时可能重置画框。' : '人物编号由上游控制，请核对。';
        const nativeSize = spec?.kind === 'moss' || spec?.edit_size;
        sync.disabled = !nativeSize && !sizeChoices.length;
        size.hidden = !sizeChoices.length || mimi && !!spec;
        size.disabled = !sync.checked && spec?.kind !== 'prompt';
        details.hidden = !routes.some(r => r.mode === 'layout' && r.enabled.checked);
        camera.hidden = !routes.some(r => r.mode === 'camera' && r.enabled.checked);
        if (sync.disabled) hint.textContent = '当前分支没有可写的尺寸节点';
        else if (!sync.checked) hint.textContent = '沿用当前节点尺寸，图片按构图分辨率发送';
        else if (!size.hidden && sizeTarget()?.ratio) hint.textContent = '按比例和像素总量回填，节点将按倍数对齐尺寸';
        else hint.textContent = '使用构图画幅 '+width+' × '+height;
      }
      form.append(camera,details);
      refresh();
      const layout = () => {
        if (!items.length) throw Error('画面中没有可用区域，请添加物体或画框');
        if (!summary.value.trim()) throw Error('请填写全局描述或主提示词');
        const boxes = regions.map(({item,type,caption,text},i) => {
          if (!caption.value.trim() || type.value === 'text' && !text.value.trim()) throw Error('请填写区域 '+(i+1)+' 的描述和文字');
          return {label:type.value, caption:caption.value, bbox:item.bbox, ...(type.value === 'text' ? {text:text.value} : {})};
        });
        return {width,height,summary:{canvas:'single',caption:summary.value},items:boxes};
      };
      const copy = button('复制 BBox',async () => {
        await images.copy(spatialPrompt(layout(),width,height));
        notify('已复制 BBox 正向提示词');
      });
      details.append(copy);

      function plan() {
        const edits = Object.create(null), files = [], used = new Set();
        for (const {mode,label,enabled,pick} of routes) {
          if (!enabled.checked) continue;
          if (!pick.value) throw Error('请为'+label+'选择目标节点');
          if (mode in channels) {
            if (used.has(pick.value)) throw Error('同一个图片节点只能接收一张图');
            used.add(pick.value);
            files.push({mode,key:pick.value});
          }
        }
        const spec = selected('layout');
        const prompt = selected('camera');
        if (!spec && !prompt && !files.length) throw Error('请至少选择一种输出');
        const resize = sync.checked && !sync.disabled;
        if (spec?.kind === 'prompt' && sizeChoices.length && !sizeTarget()) throw Error('请选择 BBox 对应的出图尺寸节点');
        if (resize && !size.hidden) {
          if (!sizeTarget()) throw Error('请选择要同步的尺寸节点');
          Object.assign(edits,sizeEdits(sizeTarget(),targets.byKey,width,height));
        }
        if (prompt && !camera.value.trim()) throw Error('请填写镜头提示词');
        const combined = spec && prompt && (spec.key === prompt.key || spec.prompt === prompt.key || mimi);
        if (prompt && !combined) {
          const text = String(value(prompt.key) || '');
          if (text.trim().startsWith('{')) throw Error('正向词已包含 JSON，请选择 BBox 布局后一起发送镜头描述');
          edits[prompt.key] = withCamera(text,camera.value.trim());
        }
        if (spec) {
          const data = layout();
          if (combined) data.summary.caption = withCamera(data.summary.caption,camera.value.trim());
          Object.assign(edits,layoutEdits(spec,value,data,resize,sizeTarget(),mimi));
        }
        return {edits,files};
      }

      const cache = new Map();
      const apply = button('仅填入',() => send(false));
      const generate = button('发送并生图',() => send(true),'ac-primary');
      apply.disabled = generate.disabled = !routes.length;
      const actions = line(button('取消',() => modal.close()),apply,generate);
      let sending = false;
      const host = window.parent.agentBridgePanels;
      let generation;
      const live = () => modal.open && form.isConnected && current === state.current &&
        (!host || host.current() === 'toolflow' && host.localAdmin() && host.generation() === generation);
      const signature = () => JSON.stringify([key, routes.map(r => [r.mode,r.enabled.checked,r.pick.value]),
        sync.checked,size.value,selected('camera') && camera.value !== scene.camera ? camera.value : null,
        selected('layout') && [summary.value,regions.map(r => [r.item.sourceId,r.item.name,r.type.value,r.caption.value,r.text.value])]]);
      async function send(submit) {
        if (sending || state.busy) return;
        generation = host?.generation();
        if (!live()) throw Error('页面已切换，请重新发送构图');
        if (state.pendingReceipt) throw Error('请先在专属控制台核对上次提交回执');
        const {edits,files} = plan();
        sending = form.inert = actions.inert = true;
        try {
          const stamp = await draftStamp();
          const rows = [];
          for (const {mode} of files) {
            if (!cache.has(mode)) {
              const file = await scene.file(mode);
              const img = {src:await references.thumbnail(file)};
              cache.set(mode,{file,img});
            }
            rows.push(cache.get(mode));
          }
          if (!live()) throw Error('页面已切换，请重新发送构图');
          await references.upload(rows,live);
          if (stamp !== await draftStamp() || state.busy || !live()) throw Error('工作流草稿已变化，请重新发送');
          files.forEach(({key},i) => { edits[key] = rows[i].ref; });
          const changes = Object.entries(edits).filter(([k,next]) => value(k) !== next);
          if (changes.length) current.sceneUndo = changes.map(([k,next]) =>
            ({key:k,next,before:value(k),edited:Object.hasOwn(state.draft,k)}));
          for (const [k,next] of changes) edit(k,next);
          if (rows.length) references.remember(rows);
          render();
          for (const row of routes) config.routes[row.mode] = {enabled:row.enabled.checked,target:row.pick.value};
          config.main = primary ? String(value(primary) || '') : '';
          config.caption = summary.value;
          let message = '构图已填入，可在专属控制台撤回';
          if (submit) {
            notify('正在提交…');
            const result = await run(true,false,true);
            message = '已提交 · '+result.prompt_id.slice(0,8)+' · 在专属控制台查看结果';
          }
          if (!live()) return;
          repeat = sent && {signature:signature(),stamp:await draftStamp()};
          modal.close();
          notify(message);
          sent?.(message,scene.output);
        } catch (error) {
          if (form.isConnected && modal.open) notify(error.message,true);
        } finally {
          sending = form.inert = actions.inert = false;
        }
      }
      dialog('发送到工作流',form,actions);
      if (quick && repeat?.signature === signature() && repeat.stamp === await draftStamp()) await guard(() => send(true))();
    };
  }
  window.ToolflowPreviz = {connect};
})();
