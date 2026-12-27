/* Same-origin request channel for the active workshop only. */
(function(){
  'use strict';
  let ticket='', snapshot='', generation=-1;
  const frame=document.getElementById('panelFrame');
  let pending='';
  function deliver(){
    if(!pending||window.agentBridgePanels?.current()!=='creative_studio')return;
    frame.contentWindow.postMessage({type:'creative.mode',mode:pending},location.origin);pending='';
  }
  window.BridgeWorkshop={open(mode){
    const ready=frame?.dataset.panelUrl==='/plugin/creative_studio/';
    pending=mode;
    if(!window.agentBridgePanels?.open('creative_studio')){pending='';return false;}
    if(ready)deliver();
    return true;
  }};
  window.addEventListener('message',e=>{
    if(e.origin===location.origin&&e.source===frame?.contentWindow&&e.data?.type==='creative.ready')deliver();
  });
  window.addEventListener('message',async event=>{
    const bus=window.agentBridgePanels, m=event.data;
    if(!frame || !bus || bus.current()!=='creative_studio' || event.origin!==location.origin ||
       event.source!==frame.contentWindow || frame.contentWindow.location.pathname!=='/plugin/creative_studio/' ||
       m?.type!=='bridge.request' || !['creative.inspect','creative.fill','creative.choose','creative.lora','creative.current'].includes(m.action)) return;
    function reply(data,error){
      event.source.postMessage({type:'bridge.reply',id:m.id,ok:!error,data,error},location.origin);
    }
    try {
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
