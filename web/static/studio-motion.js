/* Progressive enhancement. Native scrollbars keep hit testing, scrolling and keyboard input. */
(() => {
  'use strict';
  const root = document.documentElement;
  const nav = document.querySelector('nav[aria-label="工作区"]');
  const main = document.querySelector('main');
  if (!nav || !main || !window.CSSScopeRule || !window.ResizeObserver) return;
  const desktop = matchMedia('(min-width:901px)');
  const fine = matchMedia('(pointer:fine) and (forced-colors:none)');
  let dispose;
  function sync() {
    if (root.dataset.studioTheme && fine.matches) {
      dispose ??= mount();
    } else if (dispose) {
      dispose();
      dispose = null;
    }
  }
  window.addEventListener('bridge:themechange', sync);
  fine.addEventListener('change', sync);
  sync();

  function mount() {
    const events = new AbortController();
    const options = {signal:events.signal, capture:true, passive:true};
    const bars = new Map();
    let list, mark, last, drag, frame = 0, x = -1, y = -1;
    const schedule = () => { if (!frame) frame = requestAnimationFrame(paint); };
    const resize = new ResizeObserver(schedule);
    // The scrollport stays fixed when a prompt or its surrounding section grows.
    for (const section of main.children) resize.observe(section);
    // Track group height after layout, before the browser paints the marker.
    const regions = new ResizeObserver(() => { paintMark(); schedule(); });
    function watchGroups() {
      regions.disconnect();
      for (const region of nav.querySelectorAll('.toolRegion')) regions.observe(region);
    }
    const groups = new MutationObserver(watchGroups);
    groups.observe(nav, {childList:true, subtree:true});
    watchGroups();
    const changes = new MutationObserver(schedule);
    const motion = new MutationObserver(() => {
      if (root.dataset.motion !== 'on') mark?.getAnimations().forEach(a => a.cancel());
      schedule();
    });
    motion.observe(root, {attributes:true, attributeFilter:['data-motion']});
    changes.observe(nav, {childList:true, subtree:true, attributes:true, attributeFilter:['class','aria-current','hidden']});
    changes.observe(main, {childList:true, subtree:true, attributes:true, attributeFilter:['hidden','open']});
    changes.observe(document.body, {subtree:true,attributes:true,attributeFilter:['open']});
    const context = document.querySelector('#workspaceContext');
    if (context) changes.observe(context, {subtree:true,childList:true,attributes:true,attributeFilter:['hidden','open']});
    function resetMark() {
      list?.classList.remove('hasStudioMark');
      mark?.remove();
      mark = last = null;
    }
    function paintMark() {
      const current = desktop.matches ? nav.querySelector('.toolList') : null;
      if (list !== current) { resetMark(); list = current; }
      if (!list) return;
      const active = list.querySelector('.toolEntry.chosen');
      const a = active?.getBoundingClientRect();
      if (!a?.height || !active.closest('.expanded')) {
        if (mark && !mark.hidden) {
          mark.getAnimations().forEach(t => t.cancel());
          mark.hidden = true;
          last = null;
        }
        return;
      }
      if (!mark?.isConnected) {
        mark = document.createElement('span');
        mark.className = 'studioMark';
        mark.setAttribute('aria-hidden','true');
        list.append(mark);
        last = null;
      }
      const r = list.getBoundingClientRect();
      const top = a.top - r.top + list.scrollTop + a.height/2 - 9;
      if (last !== active.dataset.key) {
        const rect = mark.getBoundingClientRect();
        const dy = rect.top + rect.height/2 - (a.top + a.height/2);
        mark.getAnimations().forEach(t => t.cancel());
        if (last && root.dataset.motion === 'on' && Math.abs(dy) < r.height && Math.abs(dy) > 1) {
          const travel = Math.min(1, Math.abs(dy)/300);
          mark.animate([
            {transform:`translateY(${dy}px) scaleY(${rect.height/18})`},
            {transform:`translateY(${dy*.54}px) scaleY(${1.06+.22*travel})`,offset:.46},
            {transform:'translateY(0px) scaleY(1)'}
          ], {duration:150+90*travel, easing:'cubic-bezier(.23,.42,.24,1)'});
        }
        last = active.dataset.key;
      }
      mark.hidden = false;
      mark.style.translate = `${a.left-r.left+18.5}px ${top}px`;
      list.classList.toggle('hasStudioMark', true);
    }
    function detach(el) {
      resize.unobserve(el);
      bars.get(el).node.remove();
      bars.delete(el);
      el.classList.remove('studioScroll','studioPaint');
      if (drag === el) drag = null;
    }
    function hit(bar) {
      return !bar.node.hidden && x >= bar.left && x < bar.left+12 && y >= bar.top && y < bar.bottom;
    }
    function highlight() {
      for (const [el,bar] of bars) {
        bar.node.classList.toggle('hot',drag === el || (!drag && hit(bar)));
        bar.node.classList.toggle('pressed',drag === el);
      }
    }
    function paint() {
      frame = 0;
      paintMark();
      if (!CSS.supports('selector(::-webkit-scrollbar)')) return;
      const targets = [main,list,context?.querySelector('.contextBody')].filter(Boolean);
      for (const el of bars.keys()) if (!targets.includes(el)) detach(el);
      const modal = document.querySelector('dialog[open]');
      for (const el of targets) {
        if (!bars.has(el)) {
          const node = document.createElement('div');
          node.className = 'studioThumb';
          node.classList.toggle('onRail',el !== main);
          node.setAttribute('aria-hidden','true');
          document.body.append(node);
          bars.set(el,{node});
          el.classList.add('studioScroll');
          resize.observe(el);
        }
        const bar = bars.get(el);
        const h = el.clientHeight, max = el.scrollHeight-h;
        const visible = h > 0 && max > 0 && el.offsetWidth-el.clientWidth >= 12 && !modal;
        bar.node.hidden = !visible;
        el.classList.toggle('studioPaint',visible);
        if (!visible) continue;
        const r = el.getBoundingClientRect();
        const size = Math.max(18,h*h/el.scrollHeight);
        bar.left = r.left+el.clientLeft+el.clientWidth;
        bar.top = r.top+el.clientTop+(h-size)*el.scrollTop/max;
        bar.bottom = bar.top+size;
        Object.assign(bar.node.style,{height:size+'px',left:bar.left+'px',top:bar.top+'px'});
      }
      highlight();
    }
    function pointer(e) {
      x = e.clientX; y = e.clientY;
      if (e.type === 'pointerdown' && e.button === 0) {
        const bar = bars.get(e.target);
        if (bar && hit(bar)) drag = e.target;
      } else if (e.type === 'pointercancel' || !(e.buttons & 1)) drag = null;
      highlight();
    }
    for (const name of ['resize','load','scroll','transitionend','transitioncancel']) window.addEventListener(name,schedule,options);
    for (const name of ['pointermove','pointerdown','pointerup','pointercancel']) window.addEventListener(name,pointer,options);
    // Losing focus on an input while starting a drag is not window blur.
    window.addEventListener('blur',()=>{drag=null; x=y=-1; highlight();},{signal:events.signal});
    document.addEventListener('pointerleave',()=>{x=y=-1; highlight();},{signal:events.signal});
    schedule();
    return () => {
      events.abort(); changes.disconnect(); motion.disconnect(); resize.disconnect();
      groups.disconnect(); regions.disconnect();
      cancelAnimationFrame(frame);
      resetMark();
      for (const el of bars.keys()) detach(el);
    };
  }
})();
