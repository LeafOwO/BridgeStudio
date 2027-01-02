(() => {
  'use strict';
  let active;
  const usable = target => typeof target === 'function' ||
    (target?.isConnected && !target.matches(':disabled') && !target.closest('[hidden],[inert]'));

  function show(event, card, entries) {
    if (event.defaultPrevented || event.shiftKey || !HTMLElement.prototype.showPopover ||
        event.target.closest('input,textarea,select,[contenteditable],a')) return;
    const actions = entries.filter(([label, target]) => label && usable(target));
    if (!actions.length) return;
    event.preventDefault();
    active?.hidePopover();
    const menu = document.createElement('div');
    menu.popover = 'auto';
    menu.className = 'studio-actions';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', '快捷操作');
    const trigger = event.target.closest('button,[tabindex]') || card.querySelector('button');
    const bounds = card.getBoundingClientRect();
    const x = event.clientX || bounds.left;
    const y = event.clientY || bounds.top;
    function dismiss() {
      menu.hidePopover();
      trigger?.focus({preventScroll:true});
    }
    for (const [label, target] of actions) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.setAttribute('role', 'menuitem');
      button.onclick = () => {
        dismiss();
        if (!card.isConnected || !card.getClientRects().length || !usable(target)) return;
        if (typeof target === 'function') target();
        else target.click();
      };
      menu.append(button);
    }
    menu.onkeydown = key => {
      const buttons = Array.from(menu.children);
      const index = buttons.indexOf(document.activeElement);
      const move = {ArrowDown:index + 1, ArrowUp:index - 1, Home:0, End:buttons.length - 1};
      if (Object.hasOwn(move, key.key)) buttons[(move[key.key] + buttons.length) % buttons.length].focus();
      else if (key.key === 'Escape' || key.key === 'Tab') dismiss();
      else return;
      key.preventDefault();
      key.stopPropagation();
    };
    const events = new AbortController();
    const close = () => menu.hidePopover();
    menu.onbeforetoggle = change => {
      if (change.newState !== 'closed') return;
      events.abort();
      active = null;
      queueMicrotask(() => {
        const exit = document.documentElement.dataset.studioTheme &&
          menu.getAnimations?.().find(a => a.transitionProperty === 'display');
        if (exit) exit.finished.then(() => menu.remove(), () => menu.remove());
        else menu.remove();
      });
    };
    document.body.append(menu);
    active = menu;
    menu.showPopover();
    menu.style.left = Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 4)) + 'px';
    menu.style.top = Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 4)) + 'px';
    menu.firstElementChild.focus({preventScroll:true});
    window.addEventListener('resize', close, {signal:events.signal});
    window.addEventListener('blur', close, {signal:events.signal});
    document.addEventListener('scroll', e => {
      if (!menu.contains(e.target)) close();
    }, {capture:true, signal:events.signal});
  }
  window.StudioActions = {show};
})();
