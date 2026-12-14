const $ = s => document.querySelector(s);
const state = {wf:null, detail:null, job:null, timer:null, galOffset:0, loraWf:null, jobTicks:0,
               loraStack:null, loraDirty:false};
window.state = state;  // exposed for selftest.html

function esc(s){
  return String(s==null?'':s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function safeMediaURL(url){
  const raw = String(url == null ? '' : url).trim();
  if(!raw) return '';
  if(/^(data:image\/(?:png|jpeg|webp|gif);base64,|blob:)/i.test(raw)) return raw;
  try{
    const u = new URL(raw, location.origin);
    if(u.origin !== location.origin) return '';
    return u.pathname + u.search + u.hash;
  }catch(e){ return ''; }
}

function toast(msg, ms=2200){
  const t=$('#toast'); t.textContent=msg; t.classList.add('on');
  clearTimeout(t._t); t._t=setTimeout(()=>t.classList.remove('on'), ms);
}
async function api(path, opts={}){
  const {timeout=45000, ...fetchOpts} = opts || {};
  let timer = 0, controller = null, signal = fetchOpts.signal;
  if(!signal && timeout > 0 && typeof AbortController !== 'undefined'){
    controller = new AbortController();
    signal = controller.signal;
    timer = setTimeout(()=>controller.abort(), timeout);
  }
  try{
    const r = await fetch(path, {headers:{'Content-Type':'application/json'}, ...fetchOpts, signal});
    const j = await r.json().catch(()=>({ok:false,error:{message:'响应不是 JSON'}}));
    if(!j.ok){
      const err = new Error([j.error?.message||'请求失败', j.error?.hint].filter(Boolean).join(' · '));
      err.status = r.status;
      err.code = j.error?.code || '';
      throw err;
    }
    return j.data;
  }catch(err){
    if(err && err.name === 'AbortError'){
      const e = new Error('请求超时，请稍后重试');
      e.code = 'timeout';
      throw e;
    }
    throw err;
  }finally{
    if(timer) clearTimeout(timer);
  }
}
window.addEventListener('unhandledrejection', event=>toast(event.reason?.message || '操作失败'));
function updateSubmit(){
  $('#preflight').disabled = $('#go').disabled = !state.detail || state.loading || !!state.sending;
}

function pickFile(){
  return new Promise(resolve=>{
    const inp=document.createElement('input');
    inp.type='file'; inp.accept='image/*';
    inp.style.display='none';
    document.body.appendChild(inp);
    let done=false;
    const finish=v=>{
      if(done) return;
      done=true;
      inp.remove();
      resolve(v);
    };
    inp.onchange=()=>finish((inp.files&&inp.files[0])||null);
    inp.addEventListener('cancel', ()=>finish(null), {once:true});
    // 老浏览器不支持 cancel：窗口重新聚焦后判空
    const onFocus=()=>setTimeout(()=>finish(null), 300);
    window.addEventListener('focus', onFocus, {once:true});
    inp.click();
  });
}

function fileToBase64(file){
  return new Promise((resolve,reject)=>{
    const r=new FileReader();
    r.onload=()=>{ const s=String(r.result||''); resolve(s.includes(',')?s.split(',')[1]:s); };
    r.onerror=()=>reject(new Error('读取文件失败'));
    r.readAsDataURL(file);
  });
}

