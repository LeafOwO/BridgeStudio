/* The gallery owns the source and player. Only this panel owns editable values.
 * A submission outlives the panel, but its receipt contains no prompts or graph. */
(function (win, doc) {
  'use strict';
  const byId = id => doc.getElementById(id);
  const ui = suffix => byId('shelfReroll' + suffix);
  const panel = ui(''), box = byId('shelfLightbox');
  if (!panel || !box || !win.MediaShelf) return;
  const groups = ui('Groups'), picker = ui('Workflow'), accept = ui('Accept');
  const has = (o, k) => Object.hasOwn(o, k);
  const text = v => typeof v === 'string' ? v : JSON.stringify(v, null, 2);
  const token = v => typeof v === 'string' && !!v.trim();
  const same = (a, b) => a === b || !!(a && b && typeof a === 'object' && typeof b === 'object' &&
    Array.isArray(a) === Array.isArray(b) && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(k => has(b, k) && same(a[k], b[k])));
  let current = null;

  function node(tag, cls, value) {
    const n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (value != null) n.textContent = value;
    return n;
  }
  function button(label, title, fn) {
    const b = node('button', '', label);
    b.type = 'button'; b.title = title; b.setAttribute('aria-label', title); b.onclick = fn;
    return b;
  }
  function status(value, error = false) {
    const n = ui('Status'); n.textContent = value; n.classList.toggle('ms-error', error);
  }
  // core.api discards the distinction between a rejected request and a lost reply.
  // Only a parsed ok:false is a definitive rejection. Never replay a POST.
  async function call(action, body, signal) {
    const response = await win.fetch('/api/gallery/reroll/' + action, {
      method:'POST', credentials:'same-origin', cache:'no-store', redirect:'error', signal,
      headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    const result = await response.json();
    if (result?.ok === false) {
      const error = new Error([result.error?.message || '请求被拒绝',result.error?.hint].filter(Boolean).join(' · '));
      error.rejected = true; throw error;
    }
    if (response.ok === false || result?.ok !== true || !result.data) throw Error('未收到有效响应');
    return result.data;
  }
  const active = s => current === s && box.open && !panel.hidden && !doc.hidden;
  function copyButton(s, label, read) {
    return button('复制', '复制' + label, () => {
      if (!active(s)) return;
      try { return copy(s,label,read()); }
      catch (e) { ui('Feedback').textContent = e.message; }
    });
  }
  async function copy(s, label, value) {
    if (!active(s)) return;
    const revision = s.revision, feedback = ui('Feedback');
    const content = text(value);
    try {
      if (win.navigator.clipboard?.writeText) await win.navigator.clipboard.writeText(content);
      else {
        const temp = node('textarea','ms-clipboard'), previous = doc.activeElement;
        temp.value = content; box.append(temp);
        try { temp.select(); if (!doc.execCommand('copy')) throw Error(); }
        finally { temp.remove(); previous?.focus({preventScroll:true}); }
      }
      if (active(s) && revision === s.revision) feedback.textContent = '已复制：' + label;
    } catch {
      if (!active(s) || revision !== s.revision) return;
      const manual = node('textarea'); manual.readOnly = true; manual.value = content;
      manual.setAttribute('aria-label','手动复制' + label);
      feedback.textContent = '剪贴板不可用，请手动复制'; feedback.append(manual);
      manual.focus(); manual.select();
    }
  }
  function valueLine(s, name, value) {
    const row = node('div','rr-value');
    const pre = node('pre','',text(value)); pre.tabIndex = 0;
    row.append(node('span','',name),copyButton(s,name,()=>value),pre);
    return row;
  }
  function invalidate(s) {
    s.revision++; clearTimeout(s.timer); s.request?.abort(); s.request = null;
    s.preview = null; accept.checked = false; ui('Consent').hidden = true;
    ui('Queue').disabled = true; ui('Preview').hidden = true;
    ui('PreviewBox').hidden = true; ui('Payload').textContent = '';
    ui('Diff').replaceChildren(); ui('Feedback').replaceChildren();
    panel.setAttribute('aria-busy','false');
  }
  function clear() {
    if (!current) return;
    invalidate(current); current = null;
    groups.replaceChildren(); picker.replaceChildren();
    for (const k of ['Warnings','Mode','Receipt','Source','Status']) ui(k).replaceChildren();
    ui('Open').setAttribute('aria-expanded','false'); panel.hidden = true;
    box.classList.remove('ms-reroll');
  }
  function back() {
    if (!current) return false;
    clear(); byId('shelfDetailPanel').hidden = false; ui('Open').focus(); return true;
  }
  function open(source, kind) {
    if (current || !box.open || doc.hidden) return;
    const s = current = {source, revision:0, rows:new Map(), view:null, ticket:null};
    byId('shelfDetailPanel').hidden = true; panel.hidden = false;
    ui('Open').setAttribute('aria-expanded','true'); box.classList.add('ms-reroll');
    ui('Source').textContent = (kind === 'video' ? '视频' : '图片') + ' · 只读取原件参数，不使用手动补录。';
    byId('shelfDetailScroll').scrollTop = 0; ui('Title').focus({preventScroll:true});
    return prepare(s,'');
  }

  function fieldGroup(field) {
    if (field.type === 'seed') return '种子';
    if (field.type === 'lora_stack' || /model|ckpt|checkpoint|unet|vae|clip_name/i.test(field.key)) return '模型与 LoRA';
    if (['text','textarea'].includes(field.type)) return '提示词与文本';
    if (/width|height|size|frames?|fps|duration/i.test(field.key)) return '尺寸与时序';
    return '采样与微调';
  }
  function seedValue(field, old, original) {
    // Never parse decimal seeds through Number. Randomize within declared bounds.
    const lo = BigInt(field.min ?? 0);
    const hi = field.max == null || !Number.isSafeInteger(Number(field.max)) ? (1n << 64n) - 1n : BigInt(field.max);
    const step = BigInt(field.step ?? 1);
    if (hi < lo || step < 1n) throw Error('当前种子范围无效');
    const span = (hi - lo) / step + 1n;
    const words = win.crypto.getRandomValues(new Uint32Array(2));
    let i = ((BigInt(words[0]) << 32n) | BigInt(words[1])) % span;
    for (let count = 0; count < 3; count++) {
      const value = String(lo + i * step);
      if (value !== old && value !== original) return value;
      i = (i + 1n) % span;
    }
    throw Error('当前范围没有其他可选种子');
  }
  function scalar(s, field, initial, name) {
    const {options, min, max, step} = field;
    // Older schema adapters expose textarea or omit the dynamic choice list.
    const type = field.type === 'textarea' || (field.type === 'select' && !options?.length) ? 'text' : field.type;
    const input = node(type === 'text' ? 'textarea' : type === 'select' ? 'select' : 'input');
    input.setAttribute('aria-label',name);
    if (type === 'select') {
      for (const value of options || []) {
        const option = node('option','',value); option.value = value; input.append(option);
      }
    } else if (type === 'seed') {
      input.type = 'text'; input.inputMode = 'numeric'; input.autocomplete = 'off';
    } else if (type === 'bool') input.type = 'checkbox';
    else if (type === 'int' || type === 'float') {
      input.type = 'number'; input.step = step ?? (type === 'int' ? 1 : 'any');
      if (min != null) input.min = min;
      if (max != null) input.max = max;
      input.title = [min != null ? `最小 ${min}` : '', max != null ? `最大 ${max}` : '',
        step != null ? `步长 ${step}` : ''].filter(Boolean).join(' · ');
    } else input.rows = /positive|negative|prompt/i.test(field.key) ? 4 : 2;
    // Textareas expose LF even for a CRLF original. Preserve the exact string
    // while its displayed value is unchanged, including after a field reset.
    let originalText, displayedText;
    const write = value => {
      if (type === 'bool') input.checked = value === true;
      else input.value = value == null ? '' : String(value);
      if (type === 'text') { originalText = value; displayedText = input.value; }
    };
    function read() {
      let v = input.value, valid = true;
      if (type === 'text' && v === displayedText) return originalText;
      if (type === 'bool') v = input.checked;
      if (type === 'int' || type === 'float') {
        const number = Number(v);
        valid = v !== '' && Number.isFinite(number) && (type !== 'int' || Number.isSafeInteger(number)) &&
          (min == null || number >= min) && (max == null || number <= max) && !input.validity?.stepMismatch;
        v = number;
      }
      if (type === 'select') valid = options?.includes(v);
      if (type === 'seed') valid = /^(?:-1|\d{1,20})$/.test(v) && BigInt(v) >= BigInt(min ?? -1) &&
        BigInt(v) <= BigInt(max ?? '18446744073709551615') && BigInt(v) < (1n << 64n);
      input.setAttribute('aria-invalid',String(!valid));
      if (!valid) throw Error('请检查' + name + (type === 'seed' ? '（十进制整数）' : '的可选值或范围'));
      return v;
    }
    write(initial);
    const update = () => { if (active(s) && groups.contains(input)) changed(s); };
    if (type === 'bool' || type === 'select') input.onchange = update;
    else input.oninput = update;
    return {input,read,write};
  }
  function loraEditor(s, root, initial, label) {
    const host = node('div','rr-stack'); root.append(host);
    let sequence = 0;
    const rows = [];
    function write(values) {
      rows.length = sequence = 0; host.replaceChildren();
      for (const item of values) appendItem(item);
    }
    function appendItem(item) {
      const n = ++sequence, row = node('div','rr-lora'), fields = {};
      for (const [key, title] of [['name','名称'],['strength','Model 权重'],['clipStrength','CLIP 权重']]) {
        const name = `${label} ${n} · ${title}`;
        const field = scalar(s,{key,type:key === 'name' ? 'text' : 'float'},item[key],name);
        fields[key] = field;
        const line = node('div','rr-part');
        line.append(node('span','',title),copyButton(s,name,()=>field.input.value),field.input);
        row.append(line);
      }
      const remove = button('移除',`移除 ${label} ${n}`,()=>{
        if (!active(s) || s.ticket || !host.contains(row)) return;
        rows.splice(rows.findIndex(x=>x.fields === fields),1); row.remove(); add.focus(); changed(s);
      });
      row.append(remove); rows.push({fields}); host.append(row);
    }
    const add = button('添加 LoRA','添加 LoRA',()=>{
      if (!active(s) || s.ticket || !groups.contains(add)) return;
      appendItem({name:'',strength:1,clipStrength:1});
      rows.at(-1).fields.name.input.focus(); changed(s);
    });
    function read() {
      return rows.map(({fields})=>({name:fields.name.read(), strength:fields.strength.read(),
        clipStrength:fields.clipStrength.read()}));
    }
    root.append(add); write(initial);
    return {read,write};
  }

  function renderFields(s) {
    const view = s.view, sections = new Map();
    groups.replaceChildren(); s.rows.clear();
    for (const f of view.fields) {
      const {key, type} = f, name = f.label || key, group = fieldGroup(f);
      if (!sections.has(group)) {
        const section = node('fieldset','rr-section'); section.dataset.rerollGroup = group;
        section.append(node('legend','',group)); sections.set(group, section);
      }
      const row = node('div','rr-row'), tools = node('div','ms-line rr-label');
      row.dataset.paramKey = key;
      const label = node('label','',name); tools.append(label); row.append(tools);
      const value = view.params[key];
      const control = type === 'lora_stack' ? loraEditor(s,row,value,name) : scalar(s,f,value,name);
      if (control.input) {
        const input = control.input; input.id = 'rr-field-' + s.rows.size;
        input.dataset.rerollField = key; label.htmlFor = input.id;
        if (type === 'bool') label.append(input); else row.append(input);
      }
      function apply(v) {
        if (!active(s) || s.ticket || !groups.contains(row)) return;
        control.write(v); changed(s);
      }
      const copy = copyButton(s,name,control.read);
      copy.dataset.copyParam = key; tools.append(copy);
      if (type === 'seed') {
        tools.append(button('换种','换一个新种子 · ' + name,()=>{
          try { apply(seedValue(f,control.input.value,view.original[key])); }
          catch (e) { status(e.message,true); }
        }));
      }
      if (has(view.original,key) && view.original[key] != null) {
        const original = view.original[key];
        tools.append(button(type === 'seed' ? '用原种' : '复原','恢复原件 · ' + name,()=>apply(original)));
      } else tools.append(button('复原','恢复预填 · ' + name,()=>apply(value)));
      s.rows.set(key,control); sections.get(group).append(row);
    }
    for (const title of ['种子','提示词与文本','尺寸与时序','采样与微调','模型与 LoRA']) {
      if (sections.has(title)) groups.append(sections.get(title));
    }
  }
  function values(s) {
    return Object.fromEntries([...s.rows].map(([k,control]) => [k,control.read()]));
  }
  function validateView(v) {
    if (!v || !Array.isArray(v.workflows) || !Array.isArray(v.fields) || !v.params || !v.original ||
        !['exact','mapped','unavailable'].includes(v.mode)) throw Error('预填信息不完整');
    if (v.mode === 'unavailable' || v.blocked || !v.workflow) return;
    const seen = new Set();
    for (const f of v.fields) {
      const value = v.params[f.key];
      if (!token(f.key) || seen.has(f.key) || !has(v.params,f.key) ||
          !['seed','select','text','textarea','bool','int','float','lora_stack'].includes(f.type) ||
          (f.type === 'lora_stack' && !Array.isArray(value)) ||
          (f.type === 'seed' && typeof value !== 'string')) throw Error('参数类型或字段与工作流不符');
      seen.add(f.key);
    }
    if (seen.size !== Object.keys(v.params).length) throw Error('工作流含未展示的发送参数');
  }
  function differences(s, v) {
    const diff = ui('Diff'), warnings = ui('Warnings');
    diff.replaceChildren(); warnings.replaceChildren();
    for (const msg of v.warnings || []) warnings.append(node('div','rr-warning',msg));
    for (const [key,value] of Object.entries(v.unmapped || {})) {
      warnings.append(valueLine(s,'未映射 · ' + key,value));
    }
    const changes = [];
    for (const f of v.fields) {
      const k = f.key, name = f.label || k, value = v.params[k];
      if (v.defaults?.includes(k)) warnings.append(node('div','rr-warning',`工作流默认 · ${name}`));
      if (!has(v.params,k) || (has(v.original,k) && same(v.original[k],value))) continue;
      const card = node('div','rr-change');
      card.append(node('strong','',name));
      if (has(v.original,k)) card.append(valueLine(s,'原件 · ' + name,v.original[k]));
      else card.append(node('span','','原件未提供'));
      card.append(valueLine(s,'本次 · ' + name,value)); changes.push(card);
    }
    diff.append(node('div','rr-summary',changes.length ? `与原件不同：${changes.length} 项` : '已映射的值与原件相同'),...changes);
  }
  function enableSend(s) {
    const allowed = active(s) && !s.ticket && s.preview && (s.preview.mode !== 'mapped' || accept.checked);
    ui('Queue').disabled = !allowed;
    if (s.preview && !s.ticket) status(allowed ? '已预览，尚未入队' : '请先核对并确认映射差异');
  }
  function showPreview(s,v) {
    differences(s,v);
    ui('Mode').textContent = {exact:'精确匹配',mapped:'映射工作流 · 请核对差异',unavailable:'暂无可用匹配'}[v.mode];
    if (v.blocked || v.mode === 'unavailable' || !v.workflow || !token(v.draft_id)) {
      const reason = new Map([
        ['workflow_required','未找到精确匹配，请选择工作流'], ['workflow_ambiguous','存在多个匹配，请选择工作流'],
        ['metadata_unavailable','未提取到生成参数'], ['workflow_not_found','工作流已移除，请重新选择'],
        ['workflow_invalid','工作流不可用'], ['seed_target_missing','缺少可用的种子字段'],
        ['external_file_unbound','工作流需要另行绑定输入文件'], ['model_not_found','找不到原模型或选项'],
        ['model_ambiguous','模型或选项存在多个匹配']
      ]);
      status(reason.get(v.blocked) || v.blocked || '请选择可用的工作流',true); return;
    }
    if (!token(v.preview_id) || !same(values(s),v.params)) throw Error('参数与预览不一致，请重新预览');
    ui('Payload').textContent = JSON.stringify(v.params,null,2);
    ui('PreviewBox').hidden = false; ui('Consent').hidden = v.mode !== 'mapped';
    s.preview = v; enableSend(s);
  }

  function chooseWorkflow(v, selected) {
    const empty = node('option','','请选择工作流'); empty.value = '';
    picker.replaceChildren(empty);
    for (const w of v.workflows) {
      const option = node('option','',w.title || w.id); option.value = w.id;
      picker.append(option);
    }
    picker.value = selected;
  }
  function lock(s) {
    const sent = !!s.ticket;
    groups.disabled = sent || s.preparing || !s.view?.draft_id;
    picker.disabled = sent || !picker.children.length;
    ui('Reset').disabled = sent || s.preparing;
    accept.disabled = sent;
    ui('Cancel').textContent = sent ? '返回详情' : '取消';
    ui('Queue').hidden = sent;
    ui('Tasks').hidden = !sent;
    ui('Query').hidden = !sent || !queryable(s.ticket);
    ui('Query').disabled = !!s.ticket?.checking;
  }
  async function prepare(s, workflow) {
    if (!active(s) || s.ticket) return;
    invalidate(s); s.preparing = true; lock(s);
    const revision = s.revision, req = s.request = new AbortController();
    let reseed = false;
    panel.setAttribute('aria-busy','true'); status('正在读取原件并预览…');
    try {
      const v = await call('prepare',{source:s.source,workflow},req.signal);
      if (!active(s) || revision !== s.revision) return;
      validateView(v);
      if (workflow && v.workflow && workflow !== v.workflow) throw Error('返回的工作流不匹配');
      const chosen = workflow || (v.mode === 'exact' ? v.workflow : '');
      chooseWorkflow(v,chosen);
      if (chosen && picker.value !== chosen) throw Error('工作流不在可选列表内');
      s.view = v; s.rows.clear(); groups.replaceChildren();
      ui('Warnings').replaceChildren(); ui('Mode').textContent = '';
      if (!chosen && v.mode === 'mapped') {
        s.view = null; differences(s,v); status('请选择要映射的工作流'); return;
      }
      if (v.workflow && v.draft_id && !v.blocked && v.mode !== 'unavailable') {
        renderFields(s);
        // Rare random collision: never silently reuse the original decimal seed.
        for (const field of v.fields) {
          const k = field.key;
          if (field.type !== 'seed' || !has(v.original,k) || v.original[k] !== v.params[k]) continue;
          s.rows.get(k).write(seedValue(field,v.params[k],v.original[k])); reseed = true;
        }
      }
      if (!reseed) showPreview(s,v);
    } catch (e) {
      if (!active(s) || revision !== s.revision) return;
      picker.value = s.view?.workflow || '';
      ui('Preview').hidden = !s.view?.draft_id;
      status('预填未完成 · ' + e.message,true);
    } finally {
      if (active(s) && revision === s.revision) {
        s.request = null; s.preparing = false; lock(s); panel.setAttribute('aria-busy','false');
        if (reseed) changed(s);
      }
    }
  }
  function changed(s, immediate = false) {
    if (!active(s) || s.preparing || s.ticket || !s.view?.draft_id) return;
    invalidate(s); ui('Warnings').replaceChildren();
    let params;
    try { params = values(s); } catch (e) { status(e.message,true); return; }
    status('参数已修改，正在更新预览…');
    const revision = s.revision;
    async function preview() {
      if (!active(s) || s.revision !== revision) return;
      const req = s.request = new AbortController(), view = s.view;
      panel.setAttribute('aria-busy','true');
      try {
        const v = await call('preview',{draft_id:view.draft_id,params},req.signal);
        if (!active(s) || s.revision !== revision) return;
        validateView(v);
        if (view.draft_id !== v.draft_id || view.workflow !== v.workflow || !same(view.fields,v.fields)) {
          throw Error('预览与当前工作流不一致，请重新预填');
        }
        showPreview(s,v);
      } catch (e) {
        if (!active(s) || s.revision !== revision) return;
        status('预览未完成 · ' + e.message,true); ui('Preview').hidden = false;
      } finally {
        if (active(s) && s.revision === revision) {
          s.request = null; panel.setAttribute('aria-busy','false');
        }
      }
    }
    if (immediate) return preview();
    s.timer = setTimeout(preview,300);
  }

  // Receipts are keyed by object identity, not filename, workflow, or current dialog.
  const queryable = t => ['unknown','ready','preview_required'].includes(t.status);
  function paint(ticket) {
    if (typeof showRerollReceipt === 'function') {
      showRerollReceipt(ticket,queryable(ticket) ? () => query(ticket) : null);
    }
    const s = current;
    if (!s || !active(s) || s.ticket !== ticket) return;
    lock(s); const host = ui('Receipt'); host.replaceChildren();
    if (ticket.requestId) host.append(valueLine(s,'请求 ID',ticket.requestId));
    if (ticket.promptId) host.append(valueLine(s,'任务 ID',ticket.promptId));
    const msg = {sending:'正在校验并发送，请勿重复操作',queued:'已入队',failed:'发送失败，已保留本次参数',
      preview_required:'当前草稿缺少有效预览，尚未确认入队，请核对任务中心',
      unknown:'发送结果未知，请查询结果，勿重复发送',ready:'尚未查到入队回执，请稍后再查询'}[ticket.status];
    status(ticket.checking ? '正在查询回执…' : [msg,ticket.message].filter(Boolean).join(' · '),
      ticket.status === 'failed' || queryable(ticket));
  }
  function receive(t, result, fromQuery) {
    if (fromQuery && ['ready','preview_required'].includes(result.status) && !t.requestId) {
      t.status = result.status; t.message = ''; return;
    }
    if (!token(result.request_id) || (t.requestId && result.request_id !== t.requestId)) {
      t.status = 'unknown'; t.message = '请求回执缺失或不匹配'; return;
    }
    t.requestId = result.request_id;
    t.message = typeof result.message === 'string' ? result.message : '';
    if (result.status === 'queued' && typeof result.prompt_id === 'string' && /^[\w-]{1,200}$/.test(result.prompt_id)) {
      t.status = 'queued'; t.promptId = result.prompt_id;
    } else t.status = result.status === 'failed' ? 'failed' : 'unknown';
  }
  async function query(ticket) {
    if (!queryable(ticket) || ticket.checking) return;
    ticket.checking = true; paint(ticket);
    try { receive(ticket,await call('status',{draft_id:ticket.draftId}),true); }
    catch (e) { ticket.status = 'unknown'; ticket.message = e.message; }
    finally { ticket.checking = false; paint(ticket); }
  }

  async function send() {
    const s = current;
    if (!s || !active(s) || s.ticket || !s.preview || ui('Queue').disabled ||
        !byId('tab-gal').classList.contains('active') || byId('tab-gal').closest('main')?.hidden) return;
    const v = s.preview, mapped = v.mode === 'mapped';
    if (mapped && !accept.checked) return;
    if (picker.value !== v.workflow) return;
    let params;
    try { params = values(s); } catch (e) { invalidate(s); status(e.message,true); return; }
    if (!same(params,v.params)) return changed(s);
    const ticket = s.ticket = {draftId:v.draft_id, status:'sending', checking:false,
      name:`${s.source.scope} · ${s.source.relative} · ${v.workflow}`};
    s.preview = null; ui('Queue').disabled = true; paint(ticket);
    // Do not attach the editor's abort signal. Closing a dialog cannot cancel a write.
    try {
      const result = await call('submit',{draft_id:v.draft_id, preview_id:v.preview_id,
        params,confirm:true,accept_mapped:mapped});
      receive(ticket,result,false);
    } catch (e) {
      ticket.status = e.rejected ? 'failed' : 'unknown'; ticket.message = e.message;
      // A definitive pre-claim rejection leaves this draft editable, but never
      // re-enable the original send button without a fresh server preview.
      if (e.rejected && active(s)) {
        s.ticket = null; invalidate(s); lock(s); ui('Preview').hidden = false;
        status('发送失败，已保留草稿 · ' + e.message,true);
      }
    }
    paint(ticket);
  }
  picker.onchange = () => current && prepare(current,picker.value);
  accept.onchange = () => { if (current) enableSend(current); };
  ui('Cancel').onclick = back;
  ui('Reset').onclick = () => current && prepare(current,picker.value);
  ui('Preview').onclick = () => current && changed(current,true);
  ui('Copy').onclick = () => current && copy(current,'全部参数',ui('Payload').textContent);
  ui('Queue').onclick = send;
  ui('Query').onclick = () => current?.ticket && query(current.ticket);
  ui('Tasks').onclick = () => {
    if (!current?.ticket) return;
    win.MediaShelf.close(); switchPage('queue');
  };
  win.ShelfReroll = {open,clear,back};
})(window,document);
