const $ = s => document.querySelector(s);
const state = {wf:null, detail:null, job:null, timer:null, galOffset:0, loraWf:null, jobTicks:0,
               loraStack:null, loraDirty:false};
window.state = state;  // exposed for selftest.html

function esc(s){
  return String(s==null?'':s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function toast(msg, ms=2200){
  const t=$('#toast'); t.textContent=msg; t.classList.add('on');
  clearTimeout(t._t); t._t=setTimeout(()=>t.classList.remove('on'), ms);
}
async function api(path, opts={}){
  const r = await fetch(path, {headers:{'Content-Type':'application/json'}, ...opts});
  const j = await r.json().catch(()=>({ok:false,error:{message:'响应不是 JSON'}}));
  if(!j.ok) throw new Error([j.error?.message||'请求失败',j.error?.hint].filter(Boolean).join(' · '));
  return j.data;
}
window.addEventListener('unhandledrejection', event=>toast(event.reason?.message || '操作失败'));
function updateSubmit(){
  $('#preflight').disabled = $('#go').disabled = !state.detail || state.loading || !!state.sending;
}

function pickFile(){
  return new Promise(resolve=>{
    const inp=document.createElement('input');
    inp.type='file'; inp.accept='image/*';
    let done=false;
    const finish=v=>{ if(!done){ done=true; resolve(v); } };
    inp.onchange=()=>finish((inp.files&&inp.files[0])||null);
    // 取消选择时 change 不触发：窗口重新聚焦后等一下再判空
    window.addEventListener('focus', function onFocus(){
      setTimeout(()=>finish(null), 600);
      window.removeEventListener('focus', onFocus);
    }, {once:true});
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

