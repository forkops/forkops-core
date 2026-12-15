// Minimal safe DOM creation helpers shared across ForkOps MCP App modules.
export function el(doc, tag, text, className, attrs) {
  const node = doc.createElement(tag);
  if (text !== '' && text != null) node.textContent = String(text);
  if (className) node.className = className;
  if (attrs) for (const [k, v] of Object.entries(attrs)) if (v != null) node.setAttribute(k, String(v));
  return node;
}

export function btn(doc, text, className, attrs) {
  const node = el(doc, 'button', text, className, attrs);
  node.type = 'button';
  return node;
}

export const on = (node, ev, fn) => node.addEventListener(ev, fn);

export function safeFocus(node, opts) {
  const ua = node?.ownerDocument?.defaultView?.navigator?.userActivation;
  if (ua && !ua.isActive) return;
  node?.focus?.(opts);
}

/**
 * Horizontally align an absolutely positioned popover/menu to its trigger while
 * keeping it strictly inside [pad, viewportWidth - pad] on both sides.
 */
export function positionPopover(trigger, menu, { pad = 8, preferAlign = 'left' } = {}) {
  if (!trigger || !menu || menu.hidden) return;
  const doc = menu.ownerDocument;
  const view = doc?.defaultView;
  const getRect = node => node?.getBoundingClientRect?.();
  const tRect = getRect(trigger);
  if (!tRect) return;
  const vp = view?.visualViewport;
  const vpLeft = vp?.offsetLeft || 0;
  const docW = doc?.documentElement?.clientWidth || 0;
  const winW = vp?.width || view?.innerWidth || 0;
  const vpW = docW > 0 && winW > 0 ? Math.min(docW, winW) : (docW || winW);
  if (!vpW) return;

  const minLeft = vpLeft + pad;
  const maxRight = vpLeft + vpW - pad;
  const availW = Math.max(0, maxRight - minLeft);

  menu.style.left = '';
  menu.style.right = '';
  menu.style.maxWidth = '';
  let mRect = getRect(menu);
  if (!mRect || !mRect.width) return;

  if (availW > 0 && mRect.width > availW) {
    menu.style.maxWidth = `${Math.floor(availW)}px`;
    mRect = getRect(menu) || mRect;
  }

  const parent = menu.offsetParent || menu.parentElement || trigger.parentElement;
  const pRect = getRect(parent);
  const originLeft = (pRect && pRect.width ? pRect.left : tRect.left) + (parent?.clientLeft || 0);

  const place = (mw) => {
    const leftOpt = tRect.left;
    const rightOpt = tRect.right - mw;
    const fits = x => x >= minLeft && x + mw <= maxRight;
    const [first, second] = preferAlign === 'right' ? [rightOpt, leftOpt] : [leftOpt, rightOpt];
    const targetLeft = fits(first)
      ? first
      : (fits(second) ? second : Math.max(minLeft, Math.min(first, maxRight - mw)));
    menu.style.right = 'auto';
    menu.style.left = `${Math.round((targetLeft - originLeft) * 100) / 100}px`;
  };

  place(mRect.width);
  const after = getRect(menu);
  if (after && after.width && (after.right > maxRight + 0.5 || after.left < minLeft - 0.5)) {
    place(after.width);
  }
}

export function getOverflowTooltipText(node) {
  if (!node) return '';
  const full = (node.getAttribute?.('data-full-text') || node.textContent || '').trim();
  if (!full) return '';
  const vis = (node.textContent || '').trim();
  if (vis && full !== vis) return full;
  const cw = Number(node.clientWidth || 0);
  return cw > 0 && Number(node.scrollWidth || 0) > cw + 1 ? full : '';
}

export function bindOverflowTooltips(root, { show, hide, skipSelector = '' } = {}) {
  if (!root || typeof show !== 'function' || typeof hide !== 'function') return () => {};
  let active = null, byFocus = false;
  const clear = () => { if (active) { active = null; byFocus = false; hide(); } };
  const skip = n => Boolean(skipSelector && n?.closest?.(skipSelector));
  const showIf = (el, focus) => {
    const t = getOverflowTooltipText(el);
    if (!t) return !focus && active && !byFocus && clear();
    active = el; byFocus = focus; show(el, t);
  };
  const onOver = e => {
    const t = e.target?.closest?.('[data-full-text]');
    if (!t || skip(t)) { if (active && !byFocus) clear(); return; }
    if (t !== active) showIf(t, false);
  };
  const onOut = e => { if (active && !byFocus && (!e.relatedTarget || !active.contains?.(e.relatedTarget))) clear(); };
  const onFocusIn = e => {
    const n = e.target;
    if (!n || skip(n)) return;
    if (n.classList?.contains('fo-drow')) {
      const clipped = [...(n.querySelectorAll?.('[data-full-text]') || [])].map(getOverflowTooltipText).filter(Boolean);
      if (clipped.length) { active = n; byFocus = true; show(n, clipped.join(' · ')); }
      return;
    }
    const t = n.closest?.('[data-full-text]');
    if (t && !skip(t)) showIf(t, true);
  };
  const onFocusOut = () => { if (byFocus) clear(); };
  const onDown = () => clear();
  const pairs = [['mouseover', onOver], ['mouseout', onOut], ['focusin', onFocusIn], ['focusout', onFocusOut], ['pointerdown', onDown]];
  for (const [ev, fn] of pairs) on(root, ev, fn);
  return () => { clear(); for (const [ev, fn] of pairs) root.removeEventListener?.(ev, fn); };
}
