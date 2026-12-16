// Shared masthead, ghost icon controls, More menu, and updated-stamp helpers for ForkOps MCP Apps.
import { btn, el, on, positionPopover } from './dom.js';
import { formatRelativeTime } from './format.js';

const NS = 'http://www.w3.org/2000/svg', isFn = f => typeof f === 'function', isStr = s => typeof s === 'string' && s, AP = 'aria-pressed', AL = 'aria-label', AE = 'aria-expanded', RL = 'round';
const mk = (doc, t, a) => {
  const n = doc.createElementNS(NS, t);
  for (const [k, v] of Object.entries(a)) n.setAttribute(k, String(v));
  return n;
};
const iconSvg = (doc, fill) => mk(doc, 'svg', { viewBox: '0 0 16 16', width: 15, height: 15, fill, 'aria-hidden': 'true' });
const strokeIcon = (doc, d, w = 1.4) => {
  const s = iconSvg(doc, 'none');
  s.append(mk(doc, 'path', { d, stroke: 'currentColor', 'stroke-width': w, 'stroke-linecap': RL, 'stroke-linejoin': RL }));
  return s;
};

export const createRefreshIcon = (doc) => strokeIcon(doc, 'M13.2 8a5.2 5.2 0 1 1-1.35-3.5M12.8 2.4v2.7h-2.7');

export function createMoreIcon(doc) {
  const s = iconSvg(doc, 'currentColor');
  for (const cx of [3.5, 8, 12.5]) s.append(mk(doc, 'circle', { cx, cy: 8, r: 1.15 }));
  return s;
}

export const createFullscreenIcon = (doc, fs = false) => strokeIcon(doc, fs ? 'M13.5 6.5h-4v-4M9.5 6.5L14 2M2.5 9.5h4v4M6.5 9.5L2 14' : 'M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9');
export const createPencilIcon = (doc) => strokeIcon(doc, 'M11.3 2.5l2.2 2.2-7.8 7.8-2.9.7.7-2.9 7.8-7.8z', 1.35);

export function createEditButton(doc, { active = false, onClick } = {}) {
  const T = 'Edit layout, visuals, and assumptions';
  const b = btn(doc, '', 'ghost-action edit-mode-button', { [AP]: String(Boolean(active)), title: T });
  const lbl = el(doc, 'span', active ? 'Done' : 'Edit', 'edit-mode-button__label');
  b.append(createPencilIcon(doc), lbl);
  const sync = (isActive, busy = false) => {
    const onS = Boolean(isActive);
    b.classList.toggle('is-active', onS);
    b.setAttribute(AP, String(onS));
    lbl.textContent = onS ? 'Done' : 'Edit';
    b.title = onS ? 'Exit edit mode (Esc)' : T;
    b.disabled = Boolean(busy);
  };
  sync(active);
  if (isFn(onClick)) on(b, 'click', onClick);
  return { button: b, sync };
}

export function applyDisplayModeToDocument(doc, mode = 'inline', ins = null) {
  if (!doc) return;
  const norm = isStr(mode) ? mode : 'inline', isFs = norm === 'fullscreen';
  for (const n of [doc.documentElement, doc.body]) {
    if (!n) continue;
    n.classList?.toggle?.('is-fullscreen', isFs);
    n.setAttribute?.('data-display-mode', norm);
  }
  if (ins && typeof ins === 'object' && doc.documentElement?.style?.setProperty) {
    for (const s of ['top', 'right', 'bottom', 'left']) {
      const v = Number(ins[s]);
      doc.documentElement.style.setProperty('--fo-safe-' + s, (Number.isFinite(v) && v > 0 ? Math.round(v) : 0) + 'px');
    }
  }
}

export function normalizeDisplayModeControl(doc, spec) {
  if (!spec || typeof spec !== 'object') return null;
  let lMode = isFn(spec.getMode) ? spec.getMode() : (isStr(spec.mode) ? spec.mode : 'inline');
  let lAvail = isFn(spec.getAvailableModes) ? spec.getAvailableModes() : (Array.isArray(spec.availableDisplayModes) ? spec.availableDisplayModes : []);
  let lIns = isFn(spec.getSafeAreaInsets) ? spec.getSafeAreaInsets() : (spec.safeAreaInsets || null);
  const subs = new Set(), getMode = () => (isFn(spec.getMode) ? spec.getMode() : lMode);
  const getAvailableModes = () => (isFn(spec.getAvailableModes) ? spec.getAvailableModes() : lAvail);
  const getSafeAreaInsets = () => (isFn(spec.getSafeAreaInsets) ? spec.getSafeAreaInsets() : lIns);
  const canFullscreen = () => (isFn(spec.canFullscreen) ? Boolean(spec.canFullscreen()) : (Array.isArray(getAvailableModes()) && getAvailableModes().includes('fullscreen') && (isFn(spec.requestDisplayMode) || isFn(spec.toggle))));
  const syncDoc = () => applyDisplayModeToDocument(doc, getMode(), getSafeAreaInsets());
  const requestMode = async (mode) => {
    const fn = isFn(spec.requestDisplayMode) ? () => spec.requestDisplayMode({ mode }) : (isFn(spec.setMode) ? () => spec.setMode(mode) : (isFn(spec.toggle) ? () => spec.toggle() : null));
    if (!fn) return { mode: getMode() };
    const res = await fn(), m = isStr(res) ? res : (isStr(res?.mode) ? res.mode : '');
    if (m) lMode = m;
    syncDoc();
    for (const f of [...subs]) try { f(); } catch {}
    return res;
  };
  return {
    getMode, getAvailableModes, getSafeAreaInsets, canFullscreen,
    isFullscreen: () => getMode() === 'fullscreen', syncDoc,
    toggle: () => requestMode(getMode() === 'fullscreen' ? 'inline' : 'fullscreen'),
    exit: () => (getMode() === 'fullscreen' ? requestMode('inline') : Promise.resolve({ mode: getMode() })),
    subscribe: (fn) => {
      subs.add(fn);
      const un = isFn(spec.subscribe) ? spec.subscribe((nx) => {
        if (nx && typeof nx === 'object') {
          if (isStr(nx.mode)) lMode = nx.mode;
          if (Array.isArray(nx.availableDisplayModes)) lAvail = nx.availableDisplayModes;
          if (nx.safeAreaInsets && typeof nx.safeAreaInsets === 'object') lIns = nx.safeAreaInsets;
        }
        fn();
      }) : null;
      return () => { subs.delete(fn); un?.(); };
    },
  };
}

export function createFullscreenButton(doc, ctrl, { menuItem = false } = {}) {
  let busy = false;
  const b = btn(doc, '', menuItem ? 'fullscreen-button' : 'icon-btn fullscreen-button', { [AP]: 'false', [AL]: 'Enter fullscreen', title: 'Fullscreen' });
  const sync = () => {
    const fs = Boolean(ctrl?.isFullscreen?.());
    b.classList.toggle('is-active', fs);
    b.setAttribute(AP, String(fs));
    b.setAttribute(AL, fs ? 'Exit fullscreen' : 'Enter fullscreen');
    b.title = fs ? 'Exit fullscreen (Esc)' : 'Fullscreen';
    b.replaceChildren(...(menuItem ? [el(doc, 'span', fs ? 'Exit fullscreen' : 'Fullscreen'), createFullscreenIcon(doc, fs)] : [createFullscreenIcon(doc, fs)]));
  };
  sync();
  on(b, 'click', async () => {
    if (busy || !ctrl) return;
    busy = b.disabled = true;
    try { await ctrl.toggle(); } catch {} finally {
      busy = false;
      if (b.isConnected) { b.disabled = false; sync(); }
    }
  });
  return { button: b, sync };
}

export const readWordmarkUri = (doc, fb = '') => { const t = doc.getElementById('forkops-wordmark'); return t?.content?.textContent || t?.textContent || fb || ''; };

export function appendUpdatedStamp(doc, box, label, iso, fbRel, cls = 'updated-stamp') {
  if (!label) return null;
  const s = el(doc, 'span', label, cls), set = () => { const r = formatRelativeTime(iso, fbRel); if (r) s.title = r; };
  set(); on(s, 'mouseenter', set); on(s, 'focus', set);
  box.append(s);
  return s;
}

export function renderCustomOrForkOpsBrand(doc, target, { logoUri, brandName, wordmarkUri, logoClass = 'custom-logo', brandClass = 'custom-brand-name', logoAlt = 'Workspace logo', wordmarkAlt = 'fork/ops' }) {
  if (logoUri || brandName) {
    if (logoUri) target.append(el(doc, 'img', undefined, logoClass, { src: logoUri, alt: brandName || logoAlt }));
    if (brandName) target.append(el(doc, 'span', brandName, brandClass));
    target.append(el(doc, 'span', 'Powered by ForkOps', 'powered-by'));
    return false;
  }
  const wm = el(doc, 'img', undefined, 'fo-wordmark', { alt: wordmarkAlt });
  if (wordmarkUri) wm.src = wordmarkUri;
  target.append(wm);
  return true;
}

export function createRefreshButton(doc, label, busy, title, onClick, { iconOnly = true } = {}) {
  const b = btn(doc, iconOnly ? '' : label, iconOnly ? 'icon-btn refresh-button' : 'refresh-button', { title, ...(iconOnly ? { [AL]: label || 'Refresh' } : {}) });
  if (iconOnly) b.append(createRefreshIcon(doc));
  b.disabled = Boolean(busy);
  if (busy) b.setAttribute('aria-busy', 'true');
  on(b, 'click', onClick);
  return b;
}

export const FEEDBACK_URL = 'mailto:help@forkops.ai?subject=ForkOps%20feedback';
export function createFeedbackItem(doc, openLink) {
  if (!isFn(openLink)) return null;
  const b = btn(doc, 'Feedback / Report an issue', 'feedback-button', { title: 'Send feedback or report an issue to ForkOps' });
  on(b, 'click', () => openLink(FEEDBACK_URL));
  return b;
}

export function createMoreMenu(doc, { items = [], meta } = {}) {
  const wrap = el(doc, 'div', '', 'more-wrap'), MA = 'More actions';
  const trigger = btn(doc, '', 'icon-btn more-button', { 'aria-haspopup': 'menu', [AE]: 'false', [AL]: MA, title: MA });
  trigger.append(createMoreIcon(doc));
  const menu = el(doc, 'div', '', 'more-menu', { role: 'menu', [AL]: MA });
  menu.hidden = true;
  for (const it of items) if (it) { it.setAttribute('role', 'menuitem'); it.classList.add('menu-item'); menu.append(it); }
  if (meta) {
    const cl = (meta.parts || []).filter(p => isStr(p) && p.trim());
    if (meta.updated || meta.stale || cl.length) {
      const box = el(doc, 'div', '', 'more-menu__meta', { role: 'none' });
      if (meta.updated) appendUpdatedStamp(doc, box, meta.updated, meta.updatedAt, meta.updatedRelative, 'updated-stamp' + (meta.stale ? ' is-stale' : ''));
      else if (meta.stale) box.append(el(doc, 'span', 'Source data is stale', 'updated-stamp is-stale'));
      if (cl.length) box.append(el(doc, 'span', cl.join(' · '), 'more-menu__ctx'));
      menu.append(box);
    }
  }
  const close = (foc = false) => { menu.hidden = true; menu.style.left = menu.style.right = menu.style.maxWidth = ''; trigger.setAttribute(AE, 'false'); if (foc) trigger.focus?.(); };
  const place = () => { if (!menu.hidden) positionPopover(trigger, menu, { preferAlign: 'right' }); };
  on(trigger, 'click', e => { e.stopPropagation(); if (!menu.hidden) return close(); menu.hidden = false; trigger.setAttribute(AE, 'true'); place(); });
  on(menu, 'click', () => close());
  on(wrap, 'keydown', e => { if (e.key === 'Escape' && !menu.hidden) { e.stopPropagation(); close(true); } });
  wrap.append(trigger, menu);
  return { wrap, trigger, menu, close, place, hasContent: menu.childElementCount > 0 };
}
