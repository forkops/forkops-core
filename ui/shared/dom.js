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
export const isArr = Array.isArray;
export const sa = (node, k, v) => node.setAttribute(k, v);
export const ap = (node, ...c) => node.append(...c);
export const rc = (node, ...c) => node?.replaceChildren(...c);
export const pd = e => e.preventDefault();
export const stp = e => e.stopPropagation();
export const clT = (node, k, v) => (v === undefined ? node.classList.add(k) : node.classList.toggle(k, v));
export const [AL, AH, AP, AE] = 'aria-label|aria-hidden|aria-pressed|aria-expanded'.split('|');

export function splitPersonLabel(l, r = '') {
  const s = `${l ?? ''}`.trim(), m = /^(.+?)\s*[·•—–|]\s*(.+)$/.exec(s);
  return m ? [m[1].trim(), m[2].trim()] : [s, `${r ?? ''}`.trim()];
}

export function createAvatar(doc, name, o) {
  const s = `${name || '?'}`.trim(), w = s.split(/\s+/), n = w.length;
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 6;
  const a = el(doc, 'span', '', o?.sm ? 'fo-av fo-av--sm' : (o?.lg ? 'fo-av fo-av--lg' : 'fo-av'), { 'data-av': h, 'aria-hidden': 'true' });
  a.append(el(doc, 'span', (n > 1 ? w[0][0] + w[n - 1][0] : s.slice(0, 2)).toUpperCase(), 'fo-av-t'));
  if (o?.dot) a.append(el(doc, 'span', '', 'fo-av-dot is-' + o.dot));
  return a;
}

export function safeFocus(node, opts) {
  const ua = node?.ownerDocument?.defaultView?.navigator?.userActivation;
  if (ua && !ua.isActive) return;
  node?.focus?.(opts);
}

/**
 * Horizontally align an absolutely positioned popover/menu to its trigger while
 * keeping it strictly inside [pad, viewportWidth - pad] on both sides.
 */
export function positionPopover(tr, m, { pad = 8, preferAlign = 'left' } = {}) {
  if (!tr || !m || m.hidden) return;
  const d = m.ownerDocument, v = d?.defaultView, gr = n => n?.getBoundingClientRect?.(), tR = gr(tr);
  if (!tR) return;
  const vp = v?.visualViewport, vpL = vp?.offsetLeft || 0, dW = d?.documentElement?.clientWidth || 0, wW = vp?.width || v?.innerWidth || 0;
  const vpW = dW > 0 && wW > 0 ? Math.min(dW, wW) : (dW || wW);
  if (!vpW) return;
  const mnL = vpL + pad, mxR = vpL + vpW - pad, avW = Math.max(0, mxR - mnL);
  m.style.left = m.style.right = m.style.maxWidth = '';
  let mR = gr(m);
  if (!mR || !mR.width) return;
  if (avW > 0 && mR.width > avW) { m.style.maxWidth = `${Math.floor(avW)}px`; mR = gr(m) || mR; }
  const p = m.offsetParent || m.parentElement || tr.parentElement, pR = gr(p);
  const oL = (pR && pR.width ? pR.left : tR.left) + (p?.clientLeft || 0);
  const pl = (mw) => {
    const lO = tR.left, rO = tR.right - mw, ok = x => x >= mnL && x + mw <= mxR;
    const [a, b] = preferAlign === 'right' ? [rO, lO] : [lO, rO];
    m.style.right = 'auto';
    m.style.left = `${Math.round(((ok(a) ? a : (ok(b) ? b : Math.max(mnL, Math.min(a, mxR - mw)))) - oL) * 100) / 100}px`;
  };
  pl(mR.width);
  const af = gr(m);
  if (af && af.width && (af.right > mxR + 0.5 || af.left < mnL - 0.5)) pl(af.width);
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
