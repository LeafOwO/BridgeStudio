(() => {
  'use strict';
  function assignmentOrder(targets, start) {
    const first = Math.max(0,targets.findIndex(t => t.key === start));
    const ordered = [...targets.slice(first),...targets.slice(0,first)];
    const role = ordered[0]?.role;
    return ordered.sort((a,b) => Number(b.role === role) - Number(a.role === role));
  }

  async function uploadRows(rows, live, read, post, notify) {
    for (const [i,row] of rows.entries()) {
      if (row.ref) continue;
      notify('正在上传 ' + (i+1) + ' / ' + rows.length);
      const data = await read(row.file);
      if (!live()) return;
      const result = await post('upload',{filename:row.file.name,data});
      if (!live()) return;
      if (!result.ref || typeof result.ref !== 'string') throw Error('上传结果缺少图片引用');
      row.ref = result.ref;
    }
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {assignmentOrder,uploadRows};
    return;
  }

  function connect({state, value, edit, render, el, line, button, select, dialog, modal, notify, post, guard, tools}) {
    const images = window.ToolflowImages;
    async function upload(rows, live) {
      await uploadRows(rows,live,images.read,post,notify);
      if (!live()) throw Error('已切换工作流，图片未填入');
    }
    function remember(rows) {
      const current = state.current;
      current.uploads = [...new Set([...rows.map(r => r.ref),...(current.uploads || [])])];
      current.thumbnails ??= new Map();
      for (const row of rows) current.thumbnails.set(row.ref,row.img.src);
      while (current.thumbnails.size > Math.max(32,targets.length)) current.thumbnails.delete(current.thumbnails.keys().next().value);
    }
    let targets = [];
    function update(visible) {
      const fields = new Map(visible.filter(f => f.type === 'image').map(f => [f.key,f]));
      targets = [];
      for (const slot of tools().images) {
        if (!fields.has(slot.key)) continue;
        targets.push(slot);
        fields.delete(slot.key);
      }
      for (const f of fields.values()) {
        if (!f.options?.length && !f.dynamic_image) targets.push({key:f.key, label:f.label, role:f.image_role || 'image'});
      }
      targets.sort((a,b) => Number(a.role === 'mask') - Number(b.role === 'mask'));
    }
    function picker(start, receive) {
      const choose = el('input');
      choose.type = 'file';
      choose.accept = 'image/png,image/jpeg,image/webp';
      choose.multiple = true;
      choose.hidden = true;
      choose.onchange = guard(() => {
        const files = [...choose.files];
        choose.value = '';
        if (files.length && choose.isConnected) receive(files,start);
      });
      return choose;
    }
    function drop(node, receive) {
      node.ondragover = event => {
        if (!event.dataTransfer.types.includes('Files')) return;
        event.preventDefault();
        node.classList.add('tf-over');
      };
      node.ondragleave = () => node.classList.remove('tf-over');
      node.ondrop = guard(event => {
        node.classList.remove('tf-over');
        const files = [...event.dataTransfer.files];
        if (!files.some(images.isImage)) return;
        event.preventDefault();
        event.stopPropagation();
        receive(files);
      });
    }
    function commit(pairs) {
      state.current.imageUndo = pairs.map(([key,next]) => ({key, next, before:value(key), edited:Object.hasOwn(state.draft,key)}));
      for (const [key,next] of pairs) edit(key,next);
      render();
    }
    function undo() {
      const saved = state.current.imageUndo;
      const keys = targets.map(f => f.key);
      if (saved.some(row => !keys.includes(row.key) || value(row.key) !== row.next)) throw Error('图片输入已变化，请核对当前分支');
      for (const row of saved) {
        edit(row.key,row.before);
        if (!row.edited) delete state.draft[row.key];
      }
      state.current.imageUndo = null;
      render();
      notify('已撤回图片填入，上传的文件仍在 ComfyUI input 目录');
    }
    function swap(slot, others) {
      const choices = others.map(f => [f.key, f.label + ' · ' + (value(f.key) || '空')]);
      const other = select(choices,choices[0][0],'交换目标');
      const apply = button('确认交换', () => {
        const a = value(slot.key), b = value(other.value);
        if (!a || !b) throw Error('请先为两个输入选图');
        commit([[slot.key,b],[other.value,a]]);
        modal.close();
        notify('已交换图片');
      },'ac-primary');
      dialog('交换图片',el('strong','',slot.label + ' · ' + (value(slot.key) || '空')), line(other),line(apply,button('取消',() => modal.close())));
    }
    async function thumbnail(file) {
      if (!/\.(png|jpe?g|webp)$/i.test(file.name)) throw Error('请选择 PNG、JPEG 或 WebP 文件');
      if (!file.size || file.size > 8*1024*1024) throw Error('单张图片大小应在 1 字节至 8 MiB 之间');
      const bitmap = await createImageBitmap(file);
      try {
        const canvas = el('canvas');
        const scale = Math.min(1, 192/Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(1,Math.round(bitmap.width*scale));
        canvas.height = Math.max(1,Math.round(bitmap.height*scale));
        canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
        return canvas.toDataURL('image/png');
      } finally { bitmap.close(); }
    }
    function review(files, start) {
      if (!state.current || state.loading || state.busy) return notify('工作流正忙，请稍后重新选图',true);
      const current = state.current;
      const ordered = assignmentOrder(targets,start);
      const old = new Map(targets.map(t => [t.key,value(t.key)]));
      const host = el('div','tf-assign');
      const actions = line();
      const live = () => current === state.current && modal.open && host.isConnected;
      const choices = targets.map(t => [t.key,t.label + ' · ' + (old.get(t.key) || '空')]);
      let sending = false;
      const choose = picker(start,review);
      const again = button('重新选择',() => choose.click());
      const cancel = button('取消',() => modal.close());
      actions.append(choose,again,cancel);
      drop(host, next => { if (!sending) review(next,start); });
      dialog('分配图片 · ' + files.length + ' 张',host,actions);
      if (files.length === 1) actions.prepend(button('工作流反查',() => { modal.close(); return images.inspect(files,true); }));
      if (files.length > targets.length) {
        host.append(el('p','bad',targets.length ? '当前分支只有 ' + targets.length + ' 个可用输入，请减少图片数量。' : '当前分支没有可填入的图片输入'));
        return;
      }
      const rows = files.map((file,i) => {
        const dest = select(choices,ordered[i].key,'图片 ' + (i+1) + ' 的目标');
        const img = el('img');
        img.alt = file.name;
        const info = el('div');
        info.append(el('strong','',(i+1) + ' · ' + file.name),dest);
        host.append(line(img,info));
        return {file,dest,img};
      });
      for (const row of rows) {
        row.previous = row.dest.value;
        row.dest.onchange = () => {
          const other = rows.find(r => r !== row && r.dest.value === row.dest.value);
          if (other) {
            other.dest.value = row.previous;
            other.previous = row.previous;
          }
          row.previous = row.dest.value;
        };
      }
      const upload = button('上传并填入', async () => {
        if (sending || !live()) return;
        sending = true;
        upload.disabled = again.disabled = host.inert = true;
        const assigned = rows.map(r => r.dest.value);
        try {
          if (new Set(assigned).size !== rows.length) throw Error('请为每张图片指定不同输入');
          await upload(rows,live);
          if (assigned.some(key => old.get(key) !== value(key) || !targets.some(slot => slot.key === key))) {
            throw Error('目标已变化，请重新选择图片');
          }
          remember(rows);
          commit(rows.map((row,i) => [assigned[i],row.ref]));
          modal.close();
          notify('已填入 ' + rows.length + ' 张图片，可撤回');
        } catch (error) {
          if (live()) notify(error.message + ' · 草稿未改动，重试会复用已上传的图片',true);
        } finally {
          sending = false;
          upload.disabled = again.disabled = host.inert = false;
        }
      },'ac-primary');
      upload.disabled = true;
      actions.prepend(upload);
      host.append(el('small','','选择另一张图的目标可互换位置。确认后上传到 ComfyUI，取消或撤回会保留已上传的文件。'));
      async function preview() {
        for (const row of rows) {
          row.img.src = await thumbnail(row.file);
          if (!live()) return;
        }
        upload.disabled = false;
      }
      preview().catch(error => { if (live()) notify('无法预览图片 · ' + error.message,true); });
    }
    function decorate(item, field) {
      const available = targets;
      const slot = available.find(t => t.key === field.key);
      if (!slot) return;
      const choose = picker(slot.key,review);
      const actions = line(choose,button(available.length > 1 ? '选图 / 多选' : '选图',() => choose.click()));
      actions.classList.add('tf-actions');
      if (slot.label !== field.label) item.append(el('small','',slot.label));
      const others = available.filter(t => t.key !== slot.key && t.role === slot.role);
      if (others.length) actions.append(button('交换',() => swap(slot,others)));
      if (state.current.imageUndo?.some(row => row.key === slot.key)) actions.append(button('撤回填入',undo));
      const src = state.current.thumbnails?.get(value(slot.key));
      if (src) {
        const img = el('img','tf-thumb');
        img.src = src;
        img.alt = slot.label;
        item.append(img);
      }
      item.classList.add('tf-slot');
      item.append(actions);
      drop(item,files => review(files,slot.key));
    }
    return {decorate,review,update,upload,remember,thumbnail};
  }
  window.ToolflowReferences = {connect};
})();
