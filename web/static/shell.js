(() => {
  const root = document.documentElement;
  const control = (id, key, initial) => {
    const input = document.getElementById(id);
    const stored = 'bridge.interface.'+key;
    function apply(on) {
      input.checked = on;
      root.dataset[key] = on?'on':'off';
      const frame = document.getElementById('panelFrame');
      window.BridgeTheme?.applyFrame(frame);
      if (key==='expert' && !on && frame?.dataset.panelUrl==='/plugin/toolflow/') {
        try {
          const doc=frame.contentDocument;
          if(doc?.querySelector('#tab-link.active')) doc.querySelector('[data-tab=lib]')?.click();
        } catch {}
      }
    }
    let pref;
    try { pref=localStorage.getItem(stored); } catch {}
    apply(pref==null ? initial : pref==='on');
    input.onchange=()=>{
      apply(input.checked);
      try{ localStorage.setItem(stored,root.dataset[key]); } catch{toast('当前页面已切换，偏好未保存');}
    };
    window.addEventListener('storage',e=>{if(e.key===stored)apply(e.newValue==='on');});
  };
  control('expertMode','expert',false);
  const motion = document.getElementById('motionMode');
  const motionKey = 'bridge.interface.motion';
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  function syncMotion(value) {
    motion.value = ['on','off'].includes(value) ? value : 'system';
    const enabled = motion.value === 'system' ? !reduce.matches : motion.value === 'on';
    root.dataset.motion = enabled ? 'on' : 'off';
    motion.options[0].textContent = reduce.matches ? '跟随系统（关闭）' : '跟随系统（开启）';
    window.BridgeTheme?.applyFrame(document.getElementById('panelFrame'));
  }
  let savedMotion;
  try { savedMotion = localStorage.getItem(motionKey); } catch {}
  syncMotion(savedMotion);
  motion.onchange = () => {
    syncMotion(motion.value);
    try { localStorage.setItem(motionKey,motion.value); } catch { toast('本页已切换，无法保存偏好'); }
  };
  reduce.addEventListener('change',()=>syncMotion(motion.value));
  window.addEventListener('storage', e=>{if(e.key===motionKey)syncMotion(e.newValue);});
  if(!['localhost','127.0.0.1','[::1]'].includes(location.hostname)) return;
  const cpuMode=$('#cpuMode');
  const rendering=body=>api('/api/status/renderer',{method:'POST',body:JSON.stringify(body)});
  rendering({}).then(data=>{
    cpuMode.checked=data.cpu;
    $('#cpuPreference').hidden=false;
    cpuMode.onchange=async()=>{
      cpuMode.disabled=true;
      try {
        const result=await rendering({cpu:cpuMode.checked});
        cpuMode.checked=result.cpu;
        $('#cpuNotice').textContent='重启桌面端后生效';
      } catch(error) {cpuMode.checked=!cpuMode.checked;toast(error.message);}
      finally{cpuMode.disabled=false;}
    };
  }).catch(()=>{});
  const dialog=$('#machinePanel'), trigger=$('#machineTrigger'), charts=$('#machineCharts');
  const samples = [];
  let paused=false, busy=false, timer;
  const pct=(a,b)=>a!=null&&b>0?100*a/b:null;
  const amount=(n,scale)=> (n/scale).toFixed(1)+' GB';
  const pair=(item,scale)=>item?.total && item.used!=null ? amount(item.used,scale)+' / '+amount(item.total,scale):'不可用';
  const percent=n=>n==null?'不可用':Math.round(n)+'%';
  function plot(title, key, description, color){
    const end=samples.at(-1), value=end[key];
    const coords=[];
    const span=Math.max(2500,end.time-samples[0].time);
    let prev=null;
    for(const row of samples){
      if(row[key]==null){prev=null;continue;}
      const x=(1-(end.time-row.time)/span)*400, y=64-Math.min(100,Math.max(0,row[key]))*.59;
      coords.push((prev==null?'M':'L')+x.toFixed(2)+' '+y.toFixed(2));prev=row;
    }
    const meter=document.createElement('section');
    meter.className='meter';
    meter.style.setProperty('--ink-line','var(--'+color+')');
    const add=(to,tag,text='')=>{
      const node=document.createElement(tag);node.textContent=text;to.append(node);return node;
    };
    const head=add(meter,'div');
    add(head,'h3',title);add(head,'strong',percent(value));
    const bar=add(meter,'div');bar.className='usage-line';
    add(bar,'i').style.width=Math.min(100,Math.max(0,value||0))+'%';
    const svg=(to,tag,props)=>{
      const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
      for(const [name,value] of Object.entries(props)) node.setAttribute(name,String(value));
      to.append(node);return node;
    };
    const graph=svg(meter,'svg',{viewBox:'0 0 400 68',preserveAspectRatio:'none',role:'img','aria-label':title+' '+percent(value)});
    svg(graph,'path',{class:'ticks',d:'M0 5H400 M0 34H400 M0 64H400'});
    svg(graph,'path',{class:'trace',d:coords.join(' ')});
    if(value!=null) svg(graph,'circle',{cx:398,cy:64-value*.59,r:2.5});
    add(meter,'span',description);
    return meter;
  }
  function render(data){
    const now=Date.now(), gpu=data.gpus?.[0];
    const row={time:now,cpu:data.cpu,ram:pct(data.memory?.used,data.memory?.total),gpu:gpu?.usage,
      vram:pct(gpu?.used,gpu?.total),disk:pct(data.disk?.used,data.disk?.total)};
    samples.push(row);
    while(samples[0].time<now-120000) samples.shift();
    $('#machineClock').nextElementSibling.textContent='最近 '+ Math.max(1,Math.round((now-samples[0].time)/1000))+' 秒';
    trigger.hidden=false;
    $('#cpuBrief').textContent='CPU '+(row.cpu==null?'…':percent(row.cpu));
    $('#gpuBrief').textContent=gpu?'GPU '+percent(row.gpu):'内存 '+percent(row.ram);
    const rows=[plot('CPU','cpu',(data.cores||'?')+' 个逻辑处理器','accent'),
                plot('内存','ram',pair(data.memory,1073741824),'accent2')];
    if(gpu) rows.push(plot('GPU','gpu',gpu.name+(gpu.temp!=null?' · '+gpu.temp+' °C':''),'ok'),
                      plot('显存','vram',pair(gpu,1024),'warn'));
    rows.push(plot('磁盘','disk',pair(data.disk,1073741824),'dim'));
    charts.replaceChildren(...rows);
    $('#machineClock').textContent='更新于 '+new Date(now).toLocaleTimeString();
  }
  function schedule(){
    clearTimeout(timer);
    if(!document.hidden && !paused)timer=setTimeout(refresh,dialog.open||samples.length<2?2100:10000);
  }
  async function refresh(){
    if(busy || paused || document.hidden) return;
    busy=true;
    try{
      const data=await api('/api/status/metrics',{cache:'no-store',timeout:5500});
      if (!paused) render(data);
    }catch{
      $('#machineClock').textContent='暂时无法读取';
      $('#cpuBrief').textContent='离线';$('#gpuBrief').textContent='';
    }finally{busy=false;schedule();}
  }
  trigger.onclick=()=>{dialog.showModal();refresh();};
  $('#machineClose').onclick=()=>dialog.close();
  dialog.onclick=e=>{if(e.target===dialog)dialog.close();};
  dialog.onclose=schedule;
  $('#machinePause').onclick=e=>{
    paused=!paused;e.currentTarget.textContent=paused?'继续':'暂停';
    if(paused){clearTimeout(timer);$('#machineClock').textContent='已暂停';}
    else refresh();
  };
  document.addEventListener('visibilitychange',()=>document.hidden?clearTimeout(timer):refresh());
  refresh();
})();
