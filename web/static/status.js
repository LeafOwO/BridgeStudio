// ---------- 状态（单飞 + 隐藏页退避 + 错误指数退避） ----------
const pollSt = {busy:false, timer:0, fail:0};
let authStopped = false;
if(typeof window !== 'undefined' && window.BridgeSDK && window.BridgeSDK.onUnauthorized){
  window.BridgeSDK.onUnauthorized(() => {
    authStopped = true;
    clearTimeout(pollSt.timer);
    clearTimeout(pollMon.timer);
  });
}
function scheduleStatus(delay){
  clearTimeout(pollSt.timer);
  if(!document.hidden && !authStopped) pollSt.timer = setTimeout(refreshStatus, delay);
}
function statusDelay(){
  if(launcher.busy || launcher.until) return 2000;
  if(pollSt.fail) return Math.min(60000, 5000 * Math.pow(2, pollSt.fail));
  return launcher.online ? 5000 : 15000;
}
async function refreshStatus(){
  if(pollSt.busy) return;              // 上一次没回来就不叠加请求
  pollSt.busy = true;
  try{
    const d = await api('/api/status');
    const dot=$('#dot'), hdr=$('#hdr');
    const running = Number(d.queue && d.queue.running) || 0;
    const pending = Number(d.queue && d.queue.pending) || 0;
    dot.className='dot '+(d.comfy_up?'on':'off');
    hdr.innerHTML = d.comfy_up
      ? `${running} 运行 / ${pending} 排队 <br>${esc(d.vram||'')}`
      : 'ComfyUI 离线';
    $('#jobCount').textContent = running+pending;
    renderStat(d);
    renderLauncher(d);
    if(!launcher.busy && !launcher.online && launcher.link && (launcher.until || !launcher.initialized)) {
      launcher.initialized = true; checkLaunchProgress();
    }
    const jobs = running + pending;
    if(jobs && !pollMon.active) refreshMonitor();
    if(!jobs){ pollMon.active=false; clearTimeout(pollMon.timer); $('#monitorCard').style.display='none'; }
    pollSt.fail = 0;
  }catch(e){
    renderLauncher(null);
    $('#dot').className='dot off';
    if(e && e.status===401){
      authStopped = true;
      clearTimeout(pollSt.timer);
      clearTimeout(pollMon.timer);
      $('#hdr').innerHTML = '<a href="/login">登录已过期，请重新登录</a>';
    }else{
      $('#hdr').textContent = e && e.code==='timeout' ? '框架响应超时' : '连不上框架';
    }
    pollSt.fail = Math.min(6, pollSt.fail + 1);
  }finally{
    pollSt.busy = false;
    scheduleStatus(statusDelay());
  }
}
// 启动是明确的本机操作；轮询永远只读，不自动重试 POST。
const launcher = {online:false, busy:false, until:0, link:'', message:'', visible:false};
function renderLauncher(d){
  const action=$('#comfyAction'), detail=$('#comfyLaunch'), box=$('#comfyLaunchBox');
  if(!action || !box || !detail) return;
  if(d!==undefined){
    launcher.visible=!!d?.local_launcher;
    launcher.online=!!d?.comfy_up;
    launcher.link='';
    try{
      const u=new URL(d?.comfy_url);
      if(['http:','https:'].includes(u.protocol) && ['127.0.0.1','localhost','[::1]'].includes(u.hostname)
          && !u.username && !u.password) launcher.link=u.href;
    }catch{}
  }
  action.hidden=box.hidden=!launcher.visible || !launcher.link;
  if(action.hidden) return;
  if(launcher.online && launcher.until){
    launcher.until=0; launcher.message=''; toast('ComfyUI 已就绪');
  }else if(launcher.until && launcher.until<=Date.now()){
    launcher.until=0; launcher.message='等待超时。请检查启动窗口，确认进程状态后再试。';
  }
  const pending=launcher.busy||!!launcher.until;
  for(const btn of [action, detail]){
    btn.disabled=pending;
    btn.textContent=pending?'正在启动…':launcher.online?'打开 ComfyUI ↗':'启动 ComfyUI';
    btn.onclick=launchComfy;
  }
  $('#comfyLaunchNote').textContent=launcher.online?'已在线，打开原生界面不会启动新进程。':
    launcher.message||'仅在点击后启动。关闭本面板不会停止 ComfyUI。';
}
async function checkLaunchProgress(){
  if(launcher.checking || !launcher.visible) return;
  launcher.checking=true;
  const stamp=launcher.until, link=launcher.link, revision=launcher.revision;
  try{
    const info=await api('/api/status/launcher');
    if(launcher.until!==stamp||launcher.online||launcher.busy||link!==launcher.link||revision!==launcher.revision)return;
    launcher.message=info.message||'';
    launcher.online=!!info.online;
    if(info.starting && !stamp) launcher.until=Date.now()+105000;
    if(stamp && !info.starting && !info.online){launcher.until=0;toast(info.message||'未能启动 ComfyUI',5000);}
    renderLauncher();
  }catch(e){if(stamp && revision===launcher.revision){launcher.message=e.message;renderLauncher();}}
  finally{launcher.checking=false;}
}
async function launchComfy(){
  if(!launcher.visible||!launcher.link||launcher.busy||launcher.until)return;
  if(launcher.online){
    if(window.BridgeSDK && window.BridgeSDK.safeOpen) window.BridgeSDK.safeOpen(launcher.link);
    else { const win=window.open(launcher.link,'_blank','noopener,noreferrer'); if(win) win.opener=null; }
    return;
  }
  launcher.revision=(launcher.revision||0)+1; launcher.busy=true; launcher.message='正在检查启动条件…';renderLauncher();
  try{
    const result=await api('/api/status/launcher',{method:'POST',body:JSON.stringify({action:'start'})});
    launcher.online=!!result.online;
    launcher.until=result.starting&&!result.online?Date.now()+105000:0;
    launcher.message=result.message||(launcher.until?'正在等待 ComfyUI 就绪…':'请检查 ComfyUI 启动配置。');
    toast(launcher.message,4500);
  }catch(e){launcher.message=e.message;toast(e.message,6500);}
  finally{launcher.busy=false;renderLauncher();scheduleStatus(1600);}
}
function renderStat(d){
  const cpu=String(d.device||'').trim().toLowerCase()==='cpu';
  const rows=[
    ['ComfyUI', d.comfy_up?'在线':'离线'],
    ['地址', d.comfy_url],
    ['运算设备', cpu?'CPU':d.device||'-'],
    [cpu?'系统内存':'显存', (d.vram||'-') + (d.vram_used_gb!=null ? `（已用 ${d.vram_used_gb}G）` : '')],
    ['队列', `${d.queue.running} 运行 / ${d.queue.pending} 排队`],
    ['工作流', (d.workflows||[]).join(', ')||'-'],
    ['版本', d.version||'-'],
  ];
  const free=$('#freeVram');
  if(free){
    free.hidden=cpu;
    const hint=free.parentElement?.nextElementSibling;
    if(hint?.classList.contains('hint'))hint.hidden=cpu;
  }
  $('#statBox').innerHTML = rows.map(([k,v])=>`<div class="kv"><span>${k}</span><span>${esc(v)}</span></div>`).join('')
    + ((d.invalid_workflows||[]).length
        ? `<div class="hint" style="color:var(--err)">${d.invalid_workflows.length} 个工作流描述写坏了：${esc(d.invalid_workflows.map(x=>x.file).join(', '))}</div>`
        : '');
}

// ---------- 监控（单飞 + 隐藏页退避 + 错误指数退避） ----------
const pollMon = {busy:false, timer:0, fail:0};
function scheduleMonitor(delay){
  clearTimeout(pollMon.timer);
  if(!document.hidden) pollMon.timer = setTimeout(refreshMonitor, delay);
}
function monitorDelay(){
  if(!pollMon.active) return 15000;
  if(pollMon.fail) return Math.min(60000, 2000 * Math.pow(2, pollMon.fail));
  return 2000;
}
async function refreshMonitor(){
  if(pollMon.busy) return;             // 上一次没回来就不叠加请求
  pollMon.busy = true;
  try{
    const d = await api('/api/monitor');
    const card = $('#monitorCard');
    pollMon.active=!!d.current;
    if(!d.current){ card.style.display = 'none'; pollMon.fail = 0; return; }
    const c = d.current;
    card.style.display = '';
    const isRunning = c.state === 'running';
    $('#monState').className = 'state-badge ' + (isRunning ? 'state-run' : 'state-idle');
    $('#monState').textContent = isRunning ? '运行中' : '排队中';

    const loras = (c.loras || []).map(x => `${x.name}:${x.strength}`).join('  ') || '（无）';
    const prompt = (c.prompts || [])[0] || '';
    const sp = c.sampler || {}, sz = c.size || {};
    const rows = [
      ['模型', c.model || '-'],
      ['LoRA', loras],
      ['采样', `${sp.steps ?? '-'} steps · CFG ${sp.cfg ?? '-'} · ${sp.sampler_name || '-'}/${sp.scheduler || '-'}`],
      ['尺寸', sz.width ? `${sz.width}×${sz.height} ×${sz.batch_size || 1}` : '-']
    ];
    $('#monitor').innerHTML = rows.map(([k,v]) =>
      `<div class="mon-row"><span class="mon-key">${esc(k)}</span><span class="mon-val">${esc(v)}</span></div>`).join('')
      + (prompt ? `<div class="hint" style="margin-top:8px;max-height:70px;overflow:auto">${esc(prompt.slice(0,300))}</div>` : '')
      + `<div class="mon-imgs">${(d.latest||[]).map(i => {
          const safe = (typeof safeMediaURL==='function') ? safeMediaURL(i.url) : i.url;
          return safe ? `<img src="${esc(safe)}" data-url="${esc(safe)}" data-name="${esc(i.name)}" class="monimg" loading="lazy" alt="">` : '';
        }).join('')}</div>`;
    $('#monitor').querySelectorAll('.monimg').forEach(el=>{
      el.onclick=()=>openViewer(el.dataset.url, el.dataset.name);
    });
    pollMon.fail = 0;
  }catch(e){
    if(e && e.status===401){
      authStopped = true;
      clearTimeout(pollSt.timer);
      clearTimeout(pollMon.timer);
    }
    pollMon.fail = Math.min(6, pollMon.fail + 1);
  }finally{
    pollMon.busy = false;
    if((pollMon.active || pollMon.fail) && !authStopped) scheduleMonitor(monitorDelay());
  }
}

document.addEventListener('visibilitychange', ()=>{
  if(!document.hidden && !authStopped){
    pollSt.fail = 0; pollMon.fail = 0;
    refreshStatus();
    refreshMonitor();
  }else if(document.hidden){
    clearTimeout(pollSt.timer);
    clearTimeout(pollMon.timer);
  }
});


(function comfyLogView() {
  const panel=$('#comfyLogs');
  if (!panel?.querySelector) return;
  const view=$('#comfyText'), run=$('#logRun'), feedback=$('#logFeedback'), model=$('#logModel');
  const call=(path,body={})=>api('/api/'+path,{method:'POST',body:JSON.stringify(body)});
  let data='',pending=false,stop=false,timer;
  function render(){
    const query=$('#logFind').value.toLowerCase();
    view.value=data.split('\n').filter(line=>line.toLowerCase().includes(query) &&
      (!$('#logErrors').checked || /error|exception|failed|traceback|错误|失败/i.test(line))).join('\n');
    if($('#logFollow').checked) view.scrollTop=view.scrollHeight;
  }
  async function refresh(clear=false){
    if(pending) return;
    pending=true;
    try {
      const r=await call('status/comfy-log',{name:run.value,clear});
      if(run.dataset.list!==r.batches.join(',')){
        run.replaceChildren(...r.batches.map(x=>new Option(x.slice(10,-4),x)));
        run.dataset.list=r.batches.join(',');
      }
      run.value=r.name;
      data=r.text;
      view.placeholder=r.name?'本批暂无输出':'暂无捕获日志，外部启动的 ComfyUI 请查看原启动终端。';
      render();
    } catch(e){feedback.textContent=e.message;}
    finally {pending=false;}
  }
  panel.ontoggle=()=>{
    clearInterval(timer);
    if(panel.open){
      refresh();
      timer=setInterval(()=>{if(panel.offsetWidth && !document.hidden && $('#logFollow').checked && view.selectionStart===view.selectionEnd) refresh();},2500);
    }
  };
  const selected=()=>view.value.slice(view.selectionStart,view.selectionEnd);
  const copyLog=async text=>{
    try {await navigator.clipboard.writeText(text);feedback.textContent='已复制';}
    catch {feedback.textContent='剪贴板不可用';}
  };
  $('#logFind').oninput=$('#logErrors').onchange=render;
  $('#comfyRefresh').onclick=run.onchange=()=>refresh();
  $('#comfyClear').onclick=()=>{if(run.value && confirm('清空当前批次日志？')) refresh(true);};
  $('#comfyCopy').onclick=()=>copyLog(selected()||view.value);
  $('#copyReply').onclick=()=>copyLog($('#logReply').textContent);
  $('#askLog').onclick=async()=>{
    $('#logQuestion').hidden=false;
    $('#logExcerpt').value=(selected()||view.value.split('\n').filter(x=>/error|exception|failed|traceback|错误|失败/i.test(x)).slice(-20).join('\n')).slice(0,12000);
    try {
      const r=await call('creative_studio/settings');
      model.replaceChildren(...r.models.map(m=>new Option(m.model+' · '+new URL(m.url).host,m.id)));
      feedback.textContent=r.models.length?'':'请在创作中心添加模型';
    } catch(e){feedback.textContent=e.message;}
  };
  $('#logCancel').onclick=()=>{stop=true;};
  $('#logSend').onclick=async()=>{
    if(!model.value) {feedback.textContent='请先选择模型';return;}
    stop=false;$('#logSend').disabled=true;$('#logCancel').disabled=false;
    const reply=$('#logReply'); reply.textContent='';feedback.textContent='正在提问';
    try{
      const task=await call('creative_studio/start',{models:[model.value],diagnose:true,confirm:true,
        include_memory:false,prompt:$('#logAsk').value+'\n\n'+$('#logExcerpt').value});
      for(;;){
        await new Promise(resolve=>setTimeout(resolve,400));
        const r=await call('creative_studio/poll',{id:task.id,stop});
        reply.textContent=r.text;
        if(stop||r.status!=='running'){feedback.textContent=stop?'已停止':r.error||'已完成';break;}
      }
    } catch(e){feedback.textContent=e.message;}
    finally{$('#logSend').disabled=false;$('#logCancel').disabled=true;}
  };
})();

