// Shared masthead, ghost icon controls, More menu, and updated-stamp helpers for ForkOps MCP Apps.
import { btn, el, on, positionPopover } from './dom.js';
import { formatRelativeTime } from './format.js';

const NS = 'http://www.w3.org/2000/svg';
const mk = (doc, t, a) => {
  const n = doc.createElementNS(NS, t);
  for (const [k, v] of Object.entries(a)) n.setAttribute(k, String(v));
  return n;
};

const iconSvg = (doc, fill) => mk(doc, 'svg', { viewBox: '0 0 16 16', width: 15, height: 15, fill, 'aria-hidden': 'true' });

export function createRefreshIcon(doc) {
  const s = iconSvg(doc, 'none');
  s.append(mk(doc, 'path', {
    d: 'M13.2 8a5.2 5.2 0 1 1-1.35-3.5M12.8 2.4v2.7h-2.7',
    stroke: 'currentColor', 'stroke-width': 1.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
  }));
  return s;
}

export function createMoreIcon(doc) {
  const s = iconSvg(doc, 'currentColor');
  for (const cx of [3.5, 8, 12.5]) s.append(mk(doc, 'circle', { cx, cy: 8, r: 1.15 }));
  return s;
}

export function createFullscreenIcon(doc, isFullscreen = false) {
  const s = iconSvg(doc, 'none');
  s.append(mk(doc, 'path', {
    d: isFullscreen
      ? 'M13.5 6.5h-4v-4M9.5 6.5L14 2M2.5 9.5h4v4M6.5 9.5L2 14'
      : 'M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9',
    stroke: 'currentColor', 'stroke-width': 1.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
  }));
  return s;
}

export function createPencilIcon(doc) {
  const s = iconSvg(doc, 'none');
  s.append(mk(doc, 'path', {
    d: 'M11.3 2.5l2.2 2.2-7.8 7.8-2.9.7.7-2.9 7.8-7.8z',
    stroke: 'currentColor', 'stroke-width': 1.35, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
  }));
  return s;
}

export function createEditButton(doc, { active = false, onClick } = {}) {
  const b = btn(doc, '', 'ghost-action edit-mode-button', {
    'aria-pressed': String(Boolean(active)),
    title: 'Edit layout, visuals, and assumptions',
  });
  const lbl = el(doc, 'span', active ? 'Done' : 'Edit', 'edit-mode-button__label');
  b.append(createPencilIcon(doc), lbl);
  const sync = (isActive, busy = false) => {
    const onState = Boolean(isActive);
    b.classList.toggle('is-active', onState);
    b.setAttribute('aria-pressed', String(onState));
    lbl.textContent = onState ? 'Done' : 'Edit';
    b.title = onState ? 'Exit edit mode (Esc)' : 'Edit layout, visuals, and assumptions';
    b.disabled = Boolean(busy);
  };
  sync(active);
  if (typeof onClick === 'function') on(b, 'click', onClick);
  return { button: b, sync };
}

export function applyDisplayModeToDocument(doc, mode = 'inline', safeAreaInsets = null) {
  if (!doc) return;
  const norm = typeof mode === 'string' && mode ? mode : 'inline';
  const isFs = norm === 'fullscreen';
  for (const node of [doc.documentElement, doc.body]) {
    if (!node) continue;
    node.classList?.toggle?.('is-fullscreen', isFs);
    node.setAttribute?.('data-display-mode', norm);
  }
  if (safeAreaInsets && typeof safeAreaInsets === 'object' && doc.documentElement?.style?.setProperty) {
    for (const side of ['top', 'right', 'bottom', 'left']) {
      const n = Number(safeAreaInsets[side]);
      doc.documentElement.style.setProperty('--fo-safe-' + side, (Number.isFinite(n) && n > 0 ? Math.round(n) : 0) + 'px');
    }
  }
}

export function normalizeDisplayModeControl(doc, spec) {
  if (!spec || typeof spec !== 'object') return null;
  let localMode = typeof spec.getMode === 'function' ? spec.getMode() : (typeof spec.mode === 'string' ? spec.mode : 'inline');
  let localAvailable = typeof spec.getAvailableModes === 'function'
    ? spec.getAvailableModes()
    : (Array.isArray(spec.availableDisplayModes) ? spec.availableDisplayModes : []);
  let localInsets = typeof spec.getSafeAreaInsets === 'function' ? spec.getSafeAreaInsets() : (spec.safeAreaInsets || null);
  const subs = new Set();
  const notify = () => {
    for (const fn of [...subs]) {
      try { fn(); } catch {}
    }
  };
  const getMode = () => (typeof spec.getMode === 'function' ? spec.getMode() : localMode);
  const getAvailableModes = () => (typeof spec.getAvailableModes === 'function' ? spec.getAvailableModes() : localAvailable);
  const getSafeAreaInsets = () => (typeof spec.getSafeAreaInsets === 'function' ? spec.getSafeAreaInsets() : localInsets);
  const canFullscreen = () => (
    typeof spec.canFullscreen === 'function'
      ? Boolean(spec.canFullscreen())
      : (Array.isArray(getAvailableModes()) && getAvailableModes().includes('fullscreen') && (typeof spec.requestDisplayMode === 'function' || typeof spec.toggle === 'function'))
  );
  const syncDoc = () => applyDisplayModeToDocument(doc, getMode(), getSafeAreaInsets());
  const requestMode = async (mode) => {
    if (typeof spec.requestDisplayMode === 'function') {
      const res = await spec.requestDisplayMode({ mode });
      if (typeof res?.mode === 'string' && res.mode) localMode = res.mode;
      syncDoc();
      notify();
      return res;
    }
    if (typeof spec.setMode === 'function') {
      const res = await spec.setMode(mode);
      if (typeof res === 'string' && res) localMode = res;
      else if (typeof res?.mode === 'string' && res.mode) localMode = res.mode;
      syncDoc();
      notify();
      return res;
    }
    if (typeof spec.toggle === 'function') {
      const res = await spec.toggle();
      if (typeof res === 'string' && res) localMode = res;
      else if (typeof res?.mode === 'string' && res.mode) localMode = res.mode;
      syncDoc();
      notify();
      return res;
    }
    return { mode: getMode() };
  };
  return {
    getMode,
    getAvailableModes,
    getSafeAreaInsets,
    canFullscreen,
    isFullscreen: () => getMode() === 'fullscreen',
    syncDoc,
    toggle: () => requestMode(getMode() === 'fullscreen' ? 'inline' : 'fullscreen'),
    exit: () => (getMode() === 'fullscreen' ? requestMode('inline') : Promise.resolve({ mode: getMode() })),
    subscribe: (fn) => {
      subs.add(fn);
      const extUnsub = typeof spec.subscribe === 'function'
        ? spec.subscribe((next) => {
          if (next && typeof next === 'object') {
            if (typeof next.mode === 'string') localMode = next.mode;
            if (Array.isArray(next.availableDisplayModes)) localAvailable = next.availableDisplayModes;
            if (next.safeAreaInsets && typeof next.safeAreaInsets === 'object') localInsets = next.safeAreaInsets;
          }
          fn();
        })
        : null;
      return () => {
        subs.delete(fn);
        extUnsub?.();
      };
    },
  };
}

export function createFullscreenButton(doc, ctrl, { menuItem = false } = {}) {
  let busy = false;
  const b = btn(doc, '', menuItem ? 'fullscreen-button' : 'icon-btn fullscreen-button', {
    'aria-pressed': 'false',
    'aria-label': 'Enter fullscreen',
    title: 'Fullscreen',
  });
  const sync = () => {
    const isFs = Boolean(ctrl?.isFullscreen?.());
    b.classList.toggle('is-active', isFs);
    b.setAttribute('aria-pressed', String(isFs));
    b.setAttribute('aria-label', isFs ? 'Exit fullscreen' : 'Enter fullscreen');
    b.title = isFs ? 'Exit fullscreen (Esc)' : 'Fullscreen';
    if (menuItem) {
      b.replaceChildren(el(doc, 'span', isFs ? 'Exit fullscreen' : 'Fullscreen'), createFullscreenIcon(doc, isFs));
    } else {
      b.replaceChildren(createFullscreenIcon(doc, isFs));
    }
  };
  sync();
  on(b, 'click', async () => {
    if (busy || !ctrl) return;
    busy = true;
    b.disabled = true;
    try {
      await ctrl.toggle();
    } catch {
      // Host may decline display mode change; keep current state calm.
    } finally {
      busy = false;
      if (b.isConnected) {
        b.disabled = false;
        sync();
      }
    }
  });
  return { button: b, sync };
}

export function readWordmarkUri(doc, fb = '') {
  const t = doc.getElementById('forkops-wordmark');
  return t?.content?.textContent || t?.textContent || fb || '';
}

export function appendUpdatedStamp(doc, box, label, iso, fbRel, cls = 'updated-stamp') {
  if (!label) return null;
  const s = el(doc, 'span', label, cls);
  const set = () => { const r = formatRelativeTime(iso, fbRel); if (r) s.title = r; };
  set();
  on(s, 'mouseenter', set);
  on(s, 'focus', set);
  box.append(s);
  return s;
}

export function renderCustomOrForkOpsBrand(doc, target, {
  logoUri, brandName, wordmarkUri, logoClass = 'custom-logo', brandClass = 'custom-brand-name',
  logoAlt = 'Workspace logo', wordmarkAlt = 'fork/ops',
}) {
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
  const b = btn(doc, iconOnly ? '' : label, iconOnly ? 'icon-btn refresh-button' : 'refresh-button', {
    title, ...(iconOnly ? { 'aria-label': label || 'Refresh' } : {}),
  });
  if (iconOnly) b.append(createRefreshIcon(doc));
  b.disabled = Boolean(busy);
  if (busy) b.setAttribute('aria-busy', 'true');
  on(b, 'click', onClick);
  return b;
}

export const FEEDBACK_URL = 'mailto:help@forkops.ai?subject=ForkOps%20feedback';

export function createFeedbackItem(doc, openLink) {
  if (typeof openLink !== 'function') return null;
  const b = btn(doc, 'Feedback / Report an issue', 'feedback-button', {
    title: 'Send feedback or report an issue to ForkOps',
  });
  on(b, 'click', () => openLink(FEEDBACK_URL));
  return b;
}

export function createMoreMenu(doc, { items = [], meta } = {}) {
  const wrap = el(doc, 'div', '', 'more-wrap');
  const trigger = btn(doc, '', 'icon-btn more-button', {
    'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': 'More actions', title: 'More actions',
  });
  trigger.append(createMoreIcon(doc));
  const menu = el(doc, 'div', '', 'more-menu', { role: 'menu', 'aria-label': 'More actions' });
  menu.hidden = true;
  for (const item of items) {
    if (!item) continue;
    item.setAttribute('role', 'menuitem');
    item.classList.add('menu-item');
    menu.append(item);
  }
  if (meta) {
    const clean = (meta.parts || []).filter(p => typeof p === 'string' && p.trim());
    if (meta.updated || meta.stale || clean.length) {
      const box = el(doc, 'div', '', 'more-menu__meta', { role: 'none' });
      if (meta.updated) appendUpdatedStamp(doc, box, meta.updated, meta.updatedAt, meta.updatedRelative, 'updated-stamp' + (meta.stale ? ' is-stale' : ''));
      else if (meta.stale) box.append(el(doc, 'span', 'Source data is stale', 'updated-stamp is-stale'));
      if (clean.length) box.append(el(doc, 'span', clean.join(' · '), 'more-menu__ctx'));
      menu.append(box);
    }
  }
  const close = (focus = false) => {
    menu.hidden = true;
    menu.style.left = menu.style.right = menu.style.maxWidth = '';
    trigger.setAttribute('aria-expanded', 'false');
    if (focus) trigger.focus?.();
  };
  const place = () => { if (!menu.hidden) positionPopover(trigger, menu, { preferAlign: 'right' }); };
  on(trigger, 'click', e => {
    e.stopPropagation();
    if (!menu.hidden) return close();
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    place();
  });
  on(menu, 'click', () => close());
  on(wrap, 'keydown', e => { if (e.key === 'Escape' && !menu.hidden) { e.stopPropagation(); close(true); } });
  wrap.append(trigger, menu);
  return { wrap, trigger, menu, close, place, hasContent: menu.childElementCount > 0 };
}
