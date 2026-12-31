(() => {
  'use strict';
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  const clamp = (n, min, max) => Math.max(min, Math.min(n, max));
  const clean = n => Math.round(n * 1e9) / 1e9;
  const types = [['object','物体'], ['character','人物'], ['text','文字']];
  function checkSize(width, height) {
    if (![width, height].every(n => Number.isInteger(n) && n > 0 && n <= 16384)) {
      throw Error('请先确认画布宽高（1 至 16384 像素），动态尺寸请在原节点编辑');
    }
  }
  function checkBox(box, width, height, index) {
    const {x,y,w,h} = box;
    if (![x,y,w,h].every(Number.isFinite) || x < 0 || y < 0 || w <= 0 || h <= 0 ||
        clean(x + w) > width || clean(y + h) > height) throw Error('区域 ' + (index + 1) + ' 坐标无效或越界');
  }
  function decode(spec, value) {
    const raw = value(spec.key);
    const moss = spec.kind === 'moss', core = spec.kind === 'core';
    let source;
    try { source = raw?.trim() ? JSON.parse(raw) : moss ? {} : []; }
    catch { throw Error('布局 JSON 无法解析，请在原字段修正后再打开画框'); }
    const data = source?.moss_draft_skeleton ?? source;
    if (moss && (!object(data) || data.canvas || (data.bbox_format ?? 'xyxy') !== 'xyxy' ||
        (data.bbox_coord_space ?? 'abs') !== 'abs')) throw Error('画框需要原节点绝对像素 xyxy 布局，其他格式可保留在原字段');
    const rows = moss ? (Object.keys(data).length ? data.items : []) : data;
    if (!Array.isArray(rows)) throw Error('请检查布局元素数组');
    const width = moss ? data.width ?? 1024 : Number(spec.width && value(spec.width));
    const height = moss ? data.height ?? 1024 : Number(spec.height && value(spec.height));
    checkSize(width, height);
    const prompt = moss ? (object(data.summary) ? data.summary.caption : data.summary) : spec.prompt && value(spec.prompt);
    if (prompt != null && typeof prompt !== 'string') throw Error('请检查全局描述格式');
    const characters = new Set((spec.characters && value(spec.characters)?.match(/\d+/g) || []).map(Number));
    const boxes = [];
    rows.forEach((row, index) => {
      if (!object(row)) throw Error('请检查第 ' + (index + 1) + ' 个元素');
      if (spec.kind === 'kj' && row.nobbox) return;
      const meta = core ? row.metadata ?? {} : row;
      const type = moss ? row.label : meta.type;
      if (!object(meta) || (type && !['obj','object','character','text'].includes(type))) throw Error('请在原字段检查区域类型');
      const person = core ? characters.has(index+1) : type === 'character';
      const label = type === 'text' ? 'text' : person ? 'character' : 'object';
      const caption = moss ? row.caption ?? row.name : meta.desc;
      const box = {index, label, caption:caption ?? '', text:meta.text ?? ''};
      if (typeof box.caption !== 'string' || typeof box.text !== 'string') throw Error('请检查区域描述和文字格式');
      if (moss) {
        if (!Array.isArray(row.bbox) || row.bbox.length !== 4 || !row.bbox.every(Number.isFinite)) throw Error('请检查 bbox 坐标');
        const [x,y,right,bottom] = row.bbox;
        Object.assign(box, {x,y,w:right-x,h:bottom-y});
      } else if (core) {
        Object.assign(box, {x:row.x,y:row.y,w:row.width,h:row.height});
      } else {
        if (![row.x,row.y,row.w,row.h].every(Number.isFinite)) throw Error('请检查 KJ 归一化坐标');
        Object.assign(box, {x:clean(row.x*width), y:clean(row.y*height), w:clean(row.w*width), h:clean(row.h*height)});
      }
      checkBox(box,width,height,index);
      boxes.push(box);
    });
    return {source, data, rows, width, height, boxes, prompt:prompt ?? '', originalPrompt:prompt ?? '',
      originalWidth:width, originalHeight:height, characters:[...characters]};
  }

  function resize(model, width, height) {
    checkSize(width,height);
    for (const box of model.boxes) {
      const right = clean((box.x + box.w) * width / model.width);
      const bottom = clean((box.y + box.h) * height / model.height);
      box.x = clean(box.x * width / model.width);
      box.y = clean(box.y * height / model.height);
      box.w = clean(right - box.x);
      box.h = clean(bottom - box.y);
    }
    Object.assign(model, {width,height});
  }

  function encode(spec, model) {
    const {width,height,boxes,rows,source,data,prompt} = model;
    checkSize(width,height);
    const edits = {};
    const moss = spec.kind === 'moss', core = spec.kind === 'core';
    if (moss && (width % 16 || height % 16)) throw Error('MOSS 画布宽高须为 16 的倍数');
    if (moss && !boxes.length) throw Error('请至少添加一个区域');
    const items = [], characters = [];
    let cursor = 0;
    boxes.forEach((box, index) => {
      checkBox(box,width,height,index);
      const {label,caption,text,x,y,w,h} = box;
      if (moss && !caption.trim()) throw Error('请填写区域 ' + (index + 1) + ' 的描述');
      if (label === 'text' && !text.trim()) throw Error('请填写区域 ' + (index + 1) + ' 的文字');
      const row = {...rows[box.index]};
      if (moss) {
        Object.assign(row, {label, caption, bbox:[x,y,clean(x+w),clean(y+h)]});
      } else if (core) {
        if (label === 'character') characters.push(index+1);
        Object.assign(row, {x,y,width:w,height:h,metadata:{...row.metadata,type:label === 'text' ? 'text' : 'obj',desc:caption}});
      } else {
        // KJ keeps non-spatial entries interleaved with the editable boxes.
        while (cursor < (box.index ?? rows.length)) {
          if (rows[cursor].nobbox) items.push(rows[cursor]);
          cursor++;
        }
        const type = label === 'object' && row.type === 'obj' ? 'obj' : label;
        Object.assign(row, {type,desc:caption,x:clean(x/width),y:clean(y/height),w:clean(w/width),h:clean(h/height)});
      }
      if (label === 'text') (core ? row.metadata : row).text = text;
      items.push(row);
    });
    if (spec.kind === 'kj') items.push(...rows.slice(cursor).filter(row => row.nobbox));
    if (moss) {
      const summary = object(data.summary) ? {...data.summary,caption:prompt} : prompt;
      const layout = {version:1,...data,width,height,summary,items};
      edits[spec.key] = JSON.stringify(source.moss_draft_skeleton ? {...source,moss_draft_skeleton:layout} : layout);
    } else {
      edits[spec.key] = JSON.stringify(items);
      if (spec.prompt && prompt !== model.originalPrompt) edits[spec.prompt] = prompt;
      if (spec.characters && characters.join() !== model.characters.join()) edits[spec.characters] = characters.join(', ');
      if (width !== model.originalWidth) edits[spec.width] = width;
      if (height !== model.originalHeight) edits[spec.height] = height;
    }
    return edits;
  }
  function fromCreative(spec, value, layout, {syncSize = spec.kind === 'moss', targetSize} = {}) {
    const model = decode(spec,value);
    const count = model.boxes.length;
    model.boxes = layout.items.map(({bbox,label,caption,text}) => {
      const [left,top,right,bottom] = bbox;
      return {x:left, y:top, w:right-left, h:bottom-top, label, caption, text:text || ''};
    });
    if (spec.kind === 'core' && !spec.characters && model.boxes.some(b => b.label === 'character')) {
      throw Error('人物编号无法写入，请先核对 character_boxes');
    }
    if (spec.kind === 'moss' && layout.summary?.caption) model.prompt = layout.summary.caption;
    const {width,height} = targetSize || model;
    model.width = layout.width;
    model.height = layout.height;
    if (!syncSize) resize(model,width,height);
    else if (spec.kind !== 'moss' && !spec.edit_size) throw Error('布局画布由上游控制，请关闭同步分辨率');
    return {edits:encode(spec,model), count};
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {decode, encode, resize, fromCreative};
    return;
  }

  function open(spec, {state, value, edit, render, el, line, button, input, select, dialog, modal, notify, guard}) {
    const current = state.current;
    const mimi = current.kind === 'mimi';
    const model = decode(spec, value);
    const {boxes} = model;
    const board = el('div', 'tf-board');
    const panel = el('div','tf-inspector');
    const body = el('div','tf-layout');
    const stage = el('div','tf-stage');
    stage.append(board);
    body.append(stage,panel);
    let active = boxes[0], drag;
    const number = (label, n, fn) => {
      const field = input(n,label,'number');
      field.step = 'any';
      field.onchange = guard(() => fn(field.valueAsNumber));
      const wrap = el('label','tf-number',label);
      wrap.append(field);
      return wrap;
    };
    const sizes = line();
    function dimensions() {
      sizes.replaceChildren();
      if (spec.kind === 'moss' || spec.edit_size) {
        for (const [key,title] of [['width','画布宽'],['height','画布高']]) {
          sizes.append(number(title, model[key], n => {
            const next = {...model,[key]:n};
            try { resize(model, next.width, next.height); }
            catch (error) { dimensions(); throw error; }
            paint();
          }));
        }
      } else sizes.append(el('strong','',model.width + ' × ' + model.height + ' px'));
      sizes.append(button('＋ 添加区域', () => {
        const {width,height} = model;
        add(Math.round(width/3),Math.round(height/3),Math.max(1,Math.round(width/3)),Math.max(1,Math.round(height/3)));
        paint();
      }));
    }
    function add(x,y,w,h) {
      active = {x,y,w,h,label:'object',caption:'',text:''};
      boxes.push(active);
    }
    function draw() {
      const {width,height} = model;
      board.style.aspectRatio = width + ' / ' + height;
      board.style.width = 'min(100%, ' + (52 * width / height) + 'dvh)';
      board.replaceChildren();
      boxes.forEach((box,index) => {
        const rect = el('div','tf-box',index + 1);
        rect.dataset.index = index;
        rect.classList.toggle('selected',box === active);
        Object.assign(rect.style, {left:100*box.x/width+'%',top:100*box.y/height+'%',
          width:100*box.w/width+'%',height:100*box.h/height+'%'});
        rect.append(el('i','tf-grip'));
        board.append(rect);
      });
    }
    function paint() {
      draw();
      panel.replaceChildren();
      if (!active) {
        panel.append(el('small','','在画布上拖出第一个区域，或点「添加区域」。'));
        return;
      }
      const list = select(boxes.map((b,i) => [i,(i+1) + ' · ' + (b.caption || '未命名')]), boxes.indexOf(active),'选择区域');
      list.onchange = () => { active = boxes[list.value]; paint(); };
      const type = select(types.filter(([key]) => key !== 'character' || spec.kind !== 'core' || spec.characters),active.label,'区域类型');
      type.onchange = () => { active.label = type.value; paint(); };
      const desc = el('textarea');
      desc.placeholder = '区域描述';
      desc.value = active.caption;
      desc.oninput = () => {
        active.caption = desc.value;
        list.selectedOptions[0].text = (list.selectedIndex+1) + ' · ' + (desc.value || '未命名');
      };
      panel.append(list, type, desc);
      if (active.label === 'text') {
        const text = input(active.text,'画面文字');
        text.oninput = () => { active.text = text.value; };
        panel.append(text);
      }
      const grid = el('div','tf-coords');
      for (const [key,title] of [['x','左'],['y','上'],['w','宽'],['h','高']]) {
        grid.append(number(title,active[key], n => {
          const next = {...active,[key]:n};
          try { checkBox(next,model.width,model.height,boxes.indexOf(active)); }
          catch (error) { grid.querySelector('[aria-label="'+title+'"]').value = active[key]; throw error; }
          active[key] = n;
          draw();
          notify('');
        }));
      }
      panel.append(grid, button('删除区域', () => {
        const index = boxes.indexOf(active);
        boxes.splice(index,1);
        active = boxes[index] || boxes.at(-1);
        paint();
      }));
    }
    function point(event) {
      const rect = board.getBoundingClientRect();
      return ['x','y'].map(key => {
        const horizontal = key === 'x';
        const n = horizontal ? (event.clientX-rect.left)/rect.width : (event.clientY-rect.top)/rect.height;
        return Math.round(clamp(n,0,1) * (horizontal ? model.width : model.height));
      });
    }
    board.onpointerdown = event => {
      if (drag || event.button !== 0) return;
      const rect = event.target.closest('.tf-box');
      const [x,y] = point(event);
      const previous = active;
      if (rect) active = boxes[rect.dataset.index];
      else add(Math.min(x,model.width-1),Math.min(y,model.height-1),1,1);
      drag = {id:event.pointerId, x,y, base:{...active}, previous, create:!rect, size:event.target.matches('.tf-grip')};
      board.setPointerCapture(event.pointerId);
      draw();
    };
    board.onpointermove = event => {
      if (drag?.id !== event.pointerId) return;
      const [x,y] = point(event);
      const {base} = drag, {width,height} = model;
      if (drag.create) {
        active.x = Math.min(x,drag.x,width-1);
        active.y = Math.min(y,drag.y,height-1);
        active.w = Math.max(1,Math.abs(x-drag.x));
        active.h = Math.max(1,Math.abs(y-drag.y));
      } else if (drag.size) {
        active.w = clamp(base.w+x-drag.x,1,width-base.x);
        active.h = clamp(base.h+y-drag.y,1,height-base.y);
      } else {
        active.x = clamp(base.x+x-drag.x,0,width-base.w);
        active.y = clamp(base.y+y-drag.y,0,height-base.h);
      }
      draw();
    };
    board.onpointerup = board.onpointercancel = event => {
      if (drag?.id !== event.pointerId) return;
      if (event.type === 'pointercancel' || (drag.create && active.w === 1 && active.h === 1)) {
        if (drag.create) boxes.pop();
        else Object.assign(active,drag.base);
        active = drag.previous;
      }
      drag = null;
      paint();
    };
    const notes = [el('small','','拖动空白处新建，拖动区域移动，拖右下角缩放。坐标从画布左上角起算，单位为像素。')];
    if (spec.upstream) notes.push(el('small','bad','已连接 bboxes。上游数据变化时可能重新初始化画框。'));
    if (spec.linked_characters) notes.push(el('small','bad','人物编号由上游控制，删除区域后请核对编号。'));
    if (spec.kind === 'kj' && (spec.linked_import || spec.imported && value(spec.imported))) {
      const message = spec.mode && value(spec.mode) === 'always' ? '当前为 always，导入布局优先。请先将 import_mode 改为 when empty。' : '已设置 import_json。画框为空时节点可采用导入布局。';
      notes.push(el('small','bad',message));
    }
    if (spec.kind === 'moss' || spec.prompt) {
      const prompt = el('textarea','tf-prompt');
      prompt.placeholder = mimi ? '全局描述（留空沿用主提示词）' : '全局描述';
      prompt.value = model.prompt;
      prompt.oninput = () => { model.prompt = prompt.value; };
      notes.push(prompt);
    }
    const save = button(mimi ? '应用并启用构图' : '应用画框', () => {
      if (current !== state.current || !body.isConnected) throw Error('工作流已变化，请重新打开画框');
      if (!mimi && spec.kind === 'moss' && !model.prompt.trim()) throw Error('请填写全局描述');
      const edits = encode(spec,model);
      if (mimi) edits.use_layout = true;
      for (const [key,next] of Object.entries(edits)) edit(key,next);
      modal.close();
      render();
      notify('已写入画框 · ' + boxes.length + ' 个区域');
    }, 'ac-primary');
    dimensions();
    paint();
    dialog('MOSS 画框 · #' + spec.node, sizes, body, ...notes, line(save, button('取消', () => modal.close())));
  }
  window.ToolflowLayout = {open,fromCreative};
})();
