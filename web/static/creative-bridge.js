/* Same-origin request channel for the active workshop only. */
(function(){
  'use strict';
  let ticket='', snapshot='', generation=-1;
  const activeFrame=()=>document.getElementById('panelFrame');
  // A replaced workflow document needs a snapshot. A parked one still owns its live draft.
  const drafts=new Map();
  let transfer=null, cursor=null;
  function active(doc){
    const bus=window.agentBridgePanels;
    if(!doc||!bus?.localAdmin?.()||doc!==activeFrame()?.contentDocument)return '';
    const id=bus.current();
    if(!['toolflow','creative_studio'].includes(id)||doc.location.pathname!=='/plugin/'+id+'/')return '';
    return id;
  }
  const workflow={
    available(doc){
      const source=active(doc);
      if(!source)return false;
      const other=source==='toolflow'?'creative_studio':'toolflow';
      return window.agentBridgePanels.list().some(panel=>panel.id===other);
    },
    beforeOpen(dest,retained){
      transfer=null;
      const frame=activeFrame();
      if(dest!=='creative_studio'||active(frame?.contentDocument)!=='toolflow')return;
      const saved=frame.contentWindow.ToolflowCreative?.snapshot?.();
      if(!saved)return;
      if(!retained)drafts.set(saved.workflow,structuredClone(saved.draft));
      cursor={...cursor,workflow:saved.workflow};
    },
    send(doc,data,draft){
      const source=active(doc),bus=window.agentBridgePanels;
      if(!source)throw Error('请在本机管理员窗口重新打开面板');
      const dest=source==='toolflow'?'creative_studio':'toolflow';
      const copy=structuredClone({data,draft});
      if(!bus.open(dest))throw Error('目标插件不可用，请检查插件设置');
      if(source==='creative_studio')cursor=copy.draft;
      transfer={dest,generation:bus.generation(),data:copy.data};
    },
    cursor(doc){
      if(active(doc)!=='creative_studio')return null;
      const saved=cursor;
      cursor=null;
      return saved;
    },
    take(doc){
      if(!transfer||active(doc)!==transfer.dest)return null;
      const {generation,data}=transfer;
      transfer=null;
      // One load event can occur between open() and plugin initialization.
      return window.agentBridgePanels.generation()<=generation+1?data:null;
    },
    restore(doc,id){
      if(active(doc)!=='toolflow'||!drafts.has(id))return null;
      const draft=drafts.get(id);
      drafts.delete(id);
      return draft;
    }
  };
  let pending='';
  function deliver(){
    if(!pending||window.agentBridgePanels?.current()!=='creative_studio')return;
    activeFrame().contentWindow.postMessage({type:'creative.mode',mode:pending},location.origin);pending='';
  }
  window.BridgeWorkshop={workflow,open(mode){
    pending=mode;
    if(!window.agentBridgePanels?.open('creative_studio')){pending='';return false;}
    if(activeFrame()?.contentWindow.resumeWorkflow)deliver();
    return true;
  }};
  window.addEventListener('message',e=>{
    if(e.origin===location.origin&&e.source===activeFrame()?.contentWindow&&e.data?.type==='creative.ready')deliver();
  });
  window.addEventListener('message',async event=>{
    const bus=window.agentBridgePanels, m=event.data;
    const frame=activeFrame();
    if(!frame || !bus || bus.current()!=='creative_studio' || event.origin!==location.origin ||
       event.source!==frame.contentWindow || frame.contentWindow.location.pathname!=='/plugin/creative_studio/' ||
       m?.type!=='bridge.request' || !['creative.inspect','creative.fill','creative.choose','creative.lora','creative.current','creative.jobs'].includes(m.action)) return;
    function reply(data,error){
      event.source.postMessage({type:'bridge.reply',id:m.id,ok:!error,data,error},location.origin);
    }
    try {
      if(m.action==='creative.jobs'){
        if(!bus.openTab('queue'))throw Error('任务中心暂不可用，请检查队列插件');
        return reply({ok:true});
      }
      if(m.action==='creative.current')return reply({workflow:state.wf});
      if(state.loading||state.sending)throw Error('当前工作流正忙，请稍候');
      if(m.action==='creative.choose'){
        if(typeof m.workflow!=='string'||![...document.querySelectorAll('#wfChips .chip')].some(x=>x.dataset.id===m.workflow))
          throw Error('请刷新可用工作流');
        const gen=bus.generation();
        await selectWf(m.workflow);
        if(gen!==bus.generation()||bus.current()!=='creative_studio')return;
        if(state.wf!==m.workflow)throw Error('切换工作流失败');
        return reply({workflow:state.wf});
      }
      const slot=state.detail?.prompt_slot;
      const input=state.detail?.fields?.find(f=>f.key===slot);
      if(!state.wf || !slot || !input || input.hidden || !fieldVisibleInVariant(input,currentVariant(state.detail)) ||
        document.getElementById('positive').disabled) throw Error('请先在创作台选择有正向输入的工作流');
      const params=collectParams(), current=JSON.stringify([state.wf,params]);
      if(m.action==='creative.inspect'){
        ticket=crypto.randomUUID();snapshot=current;generation=bus.generation();
        return reply({ticket,workflow:state.wf,slot,params,online:typeof launcher!=='undefined'&&launcher.online,negative:!document.getElementById('negative').hidden,
          stack:state.loraStack?checkedLoraStack(state.loraStack):null,stackName:state.loraActiveKey});
      }
      if(!ticket || m.ticket!==ticket || snapshot!==current || generation!==bus.generation()) throw Error('创作台草稿有变化，请重新确认');
      ticket='';
      if(m.action==='creative.lora'){
        const f=visibleLoraFields(state.detail).find(x=>x.key===state.loraActiveKey);
        if(!f||!Array.isArray(state.loraStack)||state.loraTarget!==loraTarget(f,currentVariant(state.detail)))
          throw Error('当前变体没有可编辑的 LoRA 栈');
        const entries=checkedLoraStack(m.items);
        for(const item of entries){
          const old=state.loraStack.find(x=>x.name===item.name);
          if(old?.trigger)item.trigger=structuredClone(old.trigger);
        }
        saveUndo();state.loraStack=entries;state.loraDirty=true;
        renderLoraEditor();keepDraft();return reply({ok:true});
      }
      if(typeof m.text!=='string'||typeof m.negative!=='string') throw Error('提示词格式无效');
      saveUndo();
      document.getElementById('positive').value=m.text;
      const neg=document.getElementById('negative');
      if(!neg.hidden && m.negative) neg.value=m.negative;
      keepDraft();window.StudioEdits?.render(); reply({ok:true}); bus.openTab('gen'); toast('已回填本次草稿，可撤销');
    }catch(e){reply(null,e.message);}
  });
})();
