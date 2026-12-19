(function (root) {
  'use strict';
  if (root.BridgeAnnotations) return;
  const names = {gallery:'输出图库',vault:'库内图片',upload:'已上传图片',asset:'统一资源',
    'intake-style':'画风档案',prompt:'提示词',style:'切换画风',extractor:'抽取器',preset:'提示词预设',
    qqcollect:'群聊图库'};
  const colors = {'':'无颜色',red:'红色',orange:'橙色',green:'绿色',blue:'蓝色',purple:'紫色'};
  const native = type => type === 'gallery' || type === 'extractor';
  const key = (...parts) => JSON.stringify(parts.map(String));
  const ref = ({type,id}) => ({type,id});
  const token = x => key(x.type, x.id);
  const EVENT = 'bridge:annotations-changed';
  const home = '/plugin/annotations/';
  const doc = root.document;
  const el = (tag, text, cls) => {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function button(label, action, title) {
    const node = el('button', label);
    node.type = 'button'; node.title = title || label;
    node.onclick = async e => {
      e.stopPropagation(); e.preventDefault();
      if (node.disabled) return;
      node.disabled = true;
      try { await action(node); }
      catch (err) { notice(err.message || '操作未完成'); }
      finally { node.disabled = false; }
    };
    return node;
  }
  function notice(text) {
    const node = el('div', text, 'an-notice'); node.setAttribute('role', 'status');
    (Array.from(doc.querySelectorAll('dialog[open]')).pop() || doc.body).append(node);
    root.setTimeout(() => node.remove(), 4500);
  }
  function choice(values, title) {
    const node = el('select'); node.setAttribute('aria-label', title);
    for (const [value, name] of Object.entries(values)) node.add(new Option(name, value));
    return node;
  }
  function field(title, control) {
    const label = el('label', title); label.append(control); return label;
  }
  function link(label, url) {
    const anchor = el('a', label); anchor.href = url; anchor.target = '_blank'; anchor.rel = 'noopener noreferrer';
    return anchor;
  }
  async function request(path, body) {
    const init = {credentials:'same-origin',cache:'no-store',redirect:'error',mode:'same-origin'};
    if (body !== undefined) Object.assign(init,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const response = await root.fetch(path, init);
    const json = await response.json().catch(() => null);
    if (!response.ok || !json || json.ok === false) throw new Error(json?.error?.message || '当前来源或标记插件不可用');
    return json.data;
  }
  const api = (action, body) => request('/api/annotations/' + action, body);
  const query = (filter = {}) => api('query', filter);
  async function batch(keys) {
    const items = [], unique = [...new Map(keys.map(k => [token(k),ref(k)])).values()];
    for (let i=0; i<unique.length; i+=100) items.push(...(await query({keys:unique.slice(i,i+100)})).items);
    return items;
  }
  const bindings = new WeakMap();
  let pending = new Set(), queued = false;
  function hydrate(binding) {
    pending.add(binding);
    if (queued) return;
    queued = true;
    queueMicrotask(async () => {
      const group = [...pending]; pending.clear(); queued = false;
      try {
        const rows = new Map((await batch(group.map(b => b.options))).map(i => [token(i), i]));
        for (const b of group) if (!b.changed) b.render(rows.get(token(b.options)) || {});
      } catch (_) { /* Source controls must remain usable without this service. */ }
    });
  }
  function publish(item) {
    root.dispatchEvent(new CustomEvent(EVENT, {detail:item}));
    for (const node of doc.querySelectorAll('.an-tools,.an-badge')) {
      const b = bindings.get(node);
      if (!b || token(item) !== token(b.options)) continue;
      b.changed = true;
      b.render({...b.item, ...item, favorite:item.favorite ?? b.item.favorite});
    }
  }
  async function update(data) {
    const row = await api('update', data); publish(row); return row;
  }
  function dialog(title) {
    const box = el('dialog', null, 'an-box'); box.setAttribute('aria-label',title);
    const bar = el('div', null, 'an-row');
    bar.append(el('strong',title), button('关闭', () => box.close())); box.append(bar);
    box.addEventListener('keydown', e => e.stopPropagation());
    box.addEventListener('click', e => e.stopPropagation());
    box.addEventListener('close', () => box.remove(), {once:true});
    doc.body.append(box); box.showModal(); return box;
  }
  async function edit(options) {
    const [item = {}] = await batch([options]);
    const box = dialog('标记 · ' + (options.title || names[options.type]));
    const color = choice(colors,'颜色'), tags = el('input'), note = el('textarea');
    color.value = item.color || ''; tags.value = (item.tags || []).join('，');
    tags.placeholder = '多个标签用逗号分开'; note.rows = 4; note.maxLength = 2000; note.value = item.note || '';
    const actions = el('div',null,'an-row');
    actions.append(button('保存标记', async () => {
      await update({...ref(options),color:color.value,note:note.value,tags:tags.value.split(/[,，]/).map(x=>x.trim()).filter(Boolean)});
      box.close();
    }),button('清空标记', async () => {
      await update({...ref(options),color:'',tags:[],note:''}); box.close();
    }),link('筛选与定位', home + '?type=' + options.type));
    box.append(field('颜色',color), field('标签 · 最多 16 个',tags), field('备注',note),actions);
  }
  function selected(input) {
    return input.value.slice(input.selectionStart, input.selectionEnd);
  }
  async function translate(options) {
    const box = dialog('翻译 · ' + (options.title || names[options.type]));
    const status = el('p','正在读取本机设置…'), output = el('pre'), source = el('textarea');
    status.setAttribute('role','status'); source.rows = 7; source.spellcheck = false;
    const settings = link('翻译设置',home + '#settings');
    box.append(status,settings,output);
    let config, item;
    try {
      [item] = await batch([options]);
      if (item?.translation) {
        output.textContent = '上次译文 · ' + item.target + '\n' + item.translation;
        box.append(button('清除译文', async btn => {
          await update({...ref(options),clear_translation:true}); output.textContent='';btn.remove();
        }));
      }
      config = await api('settings');
      if (config.unavailable) { status.textContent='本进程没有可用密钥，请在本机重新设置。'; return; }
      if (!config.configured) { status.textContent = '尚未配置翻译，请先在本机设置 API 基址、模型和目标语言。'; return; }
      status.textContent = '读取所选项目的文字…';
      const value = await options.getText();
      if (!box.open) return;
      if (typeof value !== 'string' || !value.trim()) throw new Error('这条记录没有可翻译的文字。');
      source.value = value;
    } catch (err) { status.textContent = err.message; return; }
    status.textContent = '只发送下框选中的文字至 ' + config.base_url + ' · ' + config.model + ' → ' + config.target + (config.has_key?'':' · 当前未设可用密钥');
    const feedback = el('p'); feedback.setAttribute('role','status');
    const actions = el('div', null, 'an-row');
    actions.append(button('全选文字', () => {source.focus(); source.select();}), button('翻译选文', async () => {
      const text = selected(source);
      if (!text.trim() || Array.from(text).length > 6000) { feedback.textContent = '请先在原文框选中 1–6000 字。'; return; }
      feedback.textContent = '正在翻译…';
      try {
        const result = await api('translate',{...ref(options),text,revision:config.revision});
        publish(result); output.textContent=result.translation; feedback.textContent = '已保存译文 · ' + result.target;
      } catch (err) { feedback.textContent=err.message; }
    }));
    box.insertBefore(field('原文 · 可先编辑再选择',source),output);
    box.insertBefore(actions,output); box.insertBefore(feedback,output); source.focus();
  }
  function mount(host, options) {
    if (!host || !options?.id || !Object.hasOwn(names,options.type)) return;
    const badge = !!options.badge;
    const bar = el('span',null,badge ? 'an-badge' : 'an-tools');
    for (const child of Array.from(host.children)) if (bindings.has(child)) child.remove();
    const original = native(options.type);
    let favorite = !!options.getFavorite?.();
    const star = button('☆', async () => {
      if (original) {
        const result = await options.onFavorite(!favorite);
        if (typeof result !== 'boolean') throw new Error('来源未返回收藏状态');
        publish({...ref(options),favorite:result});
      } else await update({...ref(options),favorite:!favorite});
    });
    const mark = button('标记', () => edit(options));
    const trans = button('翻译', () => translate(options));
    const binding = {options,item:{},render(item) {
      this.item = item;
      favorite = item.favorite ?? favorite;
      const marked = !!(item.color || item.note || item.tags?.length);
      const title = [colors[item.color],...(item.tags || []),item.note].filter(Boolean).join(' · ');
      bar.dataset.color = item.color || '';
      if (badge) {
        bar.textContent = (favorite?'★ ':'') + (marked?'● ':'') + (item.translation?'译':'');
        bar.title=title; return;
      }
      star.textContent = favorite?'★':'☆'; star.setAttribute('aria-pressed',String(favorite));
      star.title = favorite?'取消收藏':'收藏'; star.setAttribute('aria-label',star.title);
      mark.title = title || '编辑颜色、标签与备注'; mark.textContent = marked?'● 标记':'标记';
      trans.textContent = item.translation?'译文':'翻译';
    }};
    if (!badge) {
      for (const name of ['click','keydown','pointerdown']) bar.addEventListener(name,e=>e.stopPropagation());
      if (!original || (options.getFavorite && options.onFavorite)) bar.append(star);
      bar.append(mark);
      if (options.getText) bar.append(trans);
      if (options.showJump && options.onJump) bar.append(button('定位',options.onJump));
    }
    bindings.set(bar,binding); host.append(bar);
    binding.render(options.item || {});
    if (!options.item) hydrate(binding);
    return bar;
  }
  function destination(item) {
    const page = {gallery:'viewer',vault:'viewer',upload:'viewer',asset:'intake',prompt:'intake',
      'intake-style':'intake',style:'style',extractor:'extractor',preset:'',qqcollect:'qqcollect'}[item.type];
    const fragment = '#annotation=' + encodeURIComponent(JSON.stringify(ref(item)));
    if (item.type === 'gallery') return '/?tab=gal' + fragment;
    return (page ? '/plugin/' + page + '/' : '/?tab=gen') + fragment;
  }
  function target() {
    try {
      const data = JSON.parse(new URLSearchParams(root.location.hash.slice(1)).get('annotation'));
      if (!data || !Object.hasOwn(names,data.type) || typeof data.id !== 'string') return;
      const parts = JSON.parse(data.id);
      if (!Array.isArray(parts) || parts.some(p=>typeof p !== 'string') || parts.length!==(data.type==='style'?1:2)) return;
      return {...ref(data),parts};
    } catch (_) { return; }
  }
  function indexLink(host,type) {
    if (host) { const a=link('收藏与标记',home+'?type='+type); a.className='an-link'; host.append(a); }
  }
  function gallery(item, getText, onJump) {
    return {type:'gallery',id:key(item.scope,item.relative),title:item.name,getText,onJump,
      getFavorite:()=>item.favorite, onFavorite:async enabled=> {
        const data = await request('/api/images/favorite',{file:item.relative,scope:item.scope,enabled});
        item.favorite=data.favorite; return item.favorite;
      }};
  }
  const shared = {key, mount, query, batch, update, destination, target, indexLink, gallery, names, colors,
    notice,request,api,el,button,choice,field,link,EVENT};
  if (typeof module !== 'undefined' && module.exports) module.exports = {...shared,selected};
  root.BridgeAnnotations = shared;
})(typeof window === 'undefined' ? globalThis : window);
