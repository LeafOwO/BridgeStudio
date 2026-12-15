const $ = s => document.querySelector(s);
const state = {wf:null, detail:null, job:null, timer:null, galOffset:0, loraWf:null, jobTicks:0,
               loraStack:null, loraDirty:false};
window.state = state;  // exposed for selftest.html

const BridgeSDK = window.BridgeSDK;

function esc(s){
  return BridgeSDK.esc(s);
}

function safeMediaURL(url){
  return BridgeSDK.safeUrl(url, {allowData: true, allowBlob: true});
}

function toast(msg, ms=2200){
  const t=$('#toast'); t.textContent=msg; t.classList.add('on');
  clearTimeout(t._t); t._t=setTimeout(()=>t.classList.remove('on'), ms);
}
async function api(path, opts={}){
  try { return await BridgeSDK.api(path, opts); }
  catch(err){
    if(err && err.hint && err.message && err.message.indexOf(err.hint) < 0){
      err.message = err.message + ' · ' + err.hint;
    }
    throw err;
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

