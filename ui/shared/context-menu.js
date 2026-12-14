// Shared right-click layout menu & Undo toast (owner-only, zero resting chrome).
import { btn, el, on } from './dom.js';

const SKIP = 'a,input,textarea,select,[contenteditable],.ctx-menu,.manage-backdrop,.drawer-backdrop';
const F = { preventScroll: true };
export const LAYOUT_LABELS = {
  open_pipeline: 'Open Pipeline', win_rate: 'Win Rate', avg_deal_size: 'Avg Deal Size', median_cycle: 'Median Cycle',
  pacing: 'Pacing', pipeline_movement: 'What moved', coverage: 'Coverage', sales_trends: 'Sales cycle & deal size', where_we_win: 'Where we win',
};

export const PROMO_KINDS = { pacing: 'area', pipeline_movement: 'waterfall', coverage: 'bar', sales_trends: 'combo', where_we_win: 'bar' };

export const baseSectionFlips = (t, run) => (
  t.kind === 'base_section' && PROMO_KINDS[t.id]
    ? [
        { label: 'Reshape', action: 'promote-chart', onClick: () => run({ kind: 'promote_native_card', view_id: 'revenue_pulse', id: t.id, target_kind: PROMO_KINDS[t.id] }) },
        { label: 'Table', action: 'promote-table', onClick: () => run({ kind: 'promote_native_card', view_id: 'revenue_pulse', id: t.id, target_kind: 'table' }) },
      ]
    : null
);

export const tweakPrompt = (pkg, t, note) => (
  note
    ? `In ${pkg}, tweak ${t.subject}: ${note}`
    : `I'd like to tweak ${t.subject} in ${pkg}. Ask me what I want to change or suggest 2-3 quick adjustments.`
);

export function resolveContextTarget(node, root) {
  if (!node?.closest || (root && !root.contains?.(node))) return null;
  const hit = s => { const m = node.closest(s); return m && root.contains(m) ? m : null; };
  const ga = (m, k) => m.getAttribute(k) || '';
  let m, id, lbl;
  if ((m = hit('.fo-kpi[data-kpi-id],.exec-kpi[data-kpi-id]'))) {
    if ((id = ga(m, 'data-kpi-id'))) {
      lbl = m.querySelector?.('.fo-label b,.exec-kpi-label')?.textContent?.trim() || LAYOUT_LABELS[id] || id;
      return { kind: 'base_kpi', id, label: lbl, node: m, subject: `the '${lbl}' KPI tile` };
    }
  }
  if ((m = hit('.fo-story'))) return { kind: 'base_story', id: 'story', label: 'Story summary', node: m, subject: 'the Story summary block' };
  if ((m = hit('.pulse-card[data-metric],.view-button[data-nav-metric]'))) {
    if ((id = ga(m, 'data-metric') || ga(m, 'data-nav-metric'))) {
      lbl = LAYOUT_LABELS[id] || m.textContent?.trim() || id;
      return { kind: 'base_section', id, label: lbl, node: m, subject: `the '${lbl}' section` };
    }
  }
  if ((m = hit('.fv-kpi-tile[data-kpi-index]'))) {
    const b = m.closest('.fv-block[data-block-id]'), bid = b ? ga(b, 'data-block-id') : '';
    const vHost = b?.closest?.('[data-view-id]'), vid = vHost ? ga(vHost, 'data-view-id') : '';
    const idx = Number(ga(m, 'data-kpi-index'));
    if (bid && vid && Number.isInteger(idx) && idx >= 0) {
      lbl = m.querySelector?.('.fv-kpi-lbl')?.textContent?.trim() || `KPI ${idx + 1}`;
      return { kind: 'block_kpi', view_id: vid, block_id: bid, index: idx, label: lbl, node: m, subject: `the '${lbl}' KPI in '${bid}'` };
    }
  }
  if ((m = hit('.fv-block[data-block-id]'))) {
    const vHost = m.closest('[data-view-id]'), vid = vHost ? ga(vHost, 'data-view-id') : '';
    if ((id = ga(m, 'data-block-id')) && vid) {
      lbl = m.querySelector?.('.fv-title')?.textContent?.trim() || id;
      return { kind: 'block', view_id: vid, id, label: lbl, node: m, subject: `the '${lbl}' block on '${vid}'` };
    }
  }
  if ((m = hit('.view-tab[data-view-id]'))) {
    const vid = ga(m, 'data-view-id'), bm = ga(m, 'data-base-metric');
    lbl = m.firstChild?.textContent?.trim() || m.textContent?.trim() || vid;
    if (bm) return { kind: 'base_section', id: bm, label: lbl, node: m, subject: `the '${lbl}' section` };
    if (vid && vid !== 'revenue_pulse') return { kind: 'view', id: vid, label: lbl, node: m, subject: `the '${lbl}' view (${vid})` };
  }
  return null;
}

export function createLayoutContextMenu(doc, root, opts = {}) {
  const win = doc.defaultView;
  let menu = null, prev = null;
  const close = (rf = false) => { if (menu) { menu.remove(); menu = null; const p = prev; prev = null; if (rf) p?.focus?.(F); } };
  const place = (x, y) => {
    if (!menu) return;
    const r = menu.getBoundingClientRect?.();
    menu.style.left = Math.max(8, Math.min(x, (win?.innerWidth || 960) - (r?.width > 0 ? r.width : 230) - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, (win?.innerHeight || 720) - (r?.height > 0 ? r.height : 140) - 8)) + 'px';
  };
  const open = (t, x, y) => {
    close(); prev = doc.activeElement;
    menu = el(doc, 'div', undefined, 'ctx-menu', { role: 'menu', 'aria-label': 'Customize ' + t.label, 'data-ctx-kind': t.kind, ...(t.id ? { 'data-ctx-id': t.id } : {}) });
    menu.append(el(doc, 'div', t.label, 'ctx-menu__head'));
    const flips = opts.getQuickFlips?.(t);
    if (Array.isArray(flips) && flips.length) {
      const row = el(doc, 'div', undefined, 'ctx-flip-row', { role: 'group', 'aria-label': 'Quick display' });
      for (const fl of flips) {
        const fb = btn(doc, fl.label, 'ctx-flip-btn' + (fl.active ? ' is-active' : ''), { 'data-ctx-flip': fl.action || fl.label.toLowerCase(), 'aria-pressed': String(Boolean(fl.active)) });
        on(fb, 'click', e => { e.stopPropagation(); if (!fl.active) { close(); fl.onClick?.(); } });
        row.append(fb);
      }
      menu.append(row);
    }
    const mk = (txt, act, extra = '') => btn(doc, txt, 'ctx-menu__item' + extra, { role: 'menuitem', 'data-ctx-action': act });
    const hb = mk('Hide ' + t.label, 'hide');
    if (opts.canHideTarget && !opts.canHideTarget(t)) { hb.disabled = true; hb.title = 'At least one view must stay visible'; }
    on(hb, 'click', e => { e.stopPropagation(); if (!hb.disabled) { close(); opts.onHide?.(t); } });
    menu.append(hb);
    if (opts.onTweak) {
      const tb = mk('Tweak with Claude…', 'tweak');
      const fm = el(doc, 'form', undefined, 'ctx-tweak-form'); fm.hidden = true;
      const inp = el(doc, 'input', undefined, 'ctx-tweak-input', { type: 'text', placeholder: 'What should change? (optional)', 'aria-label': 'Tweak ' + t.label, maxlength: '240' });
      const sb = btn(doc, 'Send', 'ctx-tweak-send', { 'data-ctx-action': 'tweak-send' });
      const go = () => { const note = inp.value.trim(); close(); opts.onTweak(t, note); };
      on(sb, 'click', e => { e.stopPropagation(); go(); });
      on(fm, 'submit', e => { e.preventDefault(); e.stopPropagation(); go(); });
      on(inp, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); go(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); } });
      fm.append(inp, sb);
      on(tb, 'click', e => { e.stopPropagation(); tb.hidden = true; fm.hidden = false; place(x, y); inp.focus?.(F); });
      menu.append(tb, fm);
    }
    const n = opts.getHiddenCount ? Number(opts.getHiddenCount() || 0) : 0;
    if (opts.onManageLayout && n > 0) {
      menu.append(el(doc, 'div', undefined, 'ctx-menu__sep', { role: 'separator' }));
      const mb = mk(`Manage layout (${n} hidden)…`, 'manage', ' ctx-menu__item--muted');
      on(mb, 'click', e => { e.stopPropagation(); close(); opts.onManageLayout(); });
      menu.append(mb);
    }
    on(menu, 'click', e => e.stopPropagation());
    on(menu, 'keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); return close(true); }
      if ((e.key !== 'ArrowDown' && e.key !== 'ArrowUp') || doc.activeElement?.tagName === 'INPUT') return;
      const its = [...menu.querySelectorAll('.ctx-menu__item:not([hidden]):not(:disabled)')];
      if (!its.length) return;
      e.preventDefault();
      const i = its.indexOf(doc.activeElement);
      its[e.key === 'ArrowDown' ? (i + 1) % its.length : (i <= 0 ? its.length - 1 : i - 1)]?.focus?.(F);
    });
    root.append(menu); place(x, y);
    menu.querySelector('.ctx-menu__item:not(:disabled)')?.focus?.(F);
  };
  const binds = [
    [root, 'contextmenu', e => {
      if (opts.isDisabled?.() || e.shiftKey || win?.getSelection?.()?.toString?.()?.trim?.() || e.target?.closest?.(SKIP)) return;
      const t = resolveContextTarget(e.target, root);
      if (t) { e.preventDefault(); e.stopPropagation(); open(t, Number(e.clientX) || 24, Number(e.clientY) || 24); }
    }],
    [root, 'keydown', e => {
      if (e.key === 'Escape' && menu) { e.preventDefault(); return close(true); }
      if ((e.key !== 'ContextMenu' && !(e.shiftKey && e.key === 'F10')) || opts.isDisabled?.()) return;
      const t = resolveContextTarget(e.target, root);
      if (t) { e.preventDefault(); const r = t.node.getBoundingClientRect?.(); open(t, r ? r.left + 12 : 24, r ? r.top + 12 : 24); }
    }],
    [doc, 'click', e => { if (menu && !menu.contains(e.target)) close(); }],
    ...(win ? [[win, 'scroll', () => close(), true], [win, 'resize', () => close()], [win, 'blur', () => close()]] : []),
  ];
  for (const [t, ev, fn, c] of binds) t.addEventListener?.(ev, fn, c);
  return { close, isOpen: () => Boolean(menu), destroy() { close(); for (const [t, ev, fn, c] of binds) t.removeEventListener?.(ev, fn, c); } };
}

export function createUndoToast(doc, root) {
  const win = doc.defaultView, sT = win?.setTimeout?.bind(win) || globalThis.setTimeout, cT = win?.clearTimeout?.bind(win) || globalThis.clearTimeout;
  let box = null, tid = null, paused = false, dur = 6500;
  const stop = () => { if (tid !== null) { cT(tid); tid = null; } };
  const hide = () => { stop(); box?.remove(); box = null; };
  const arm = ms => { stop(); dur = ms; if (ms > 0 && !paused) tid = sT(hide, ms); };
  return {
    show({ message, onUndo, onManage, durationMs = 6500 } = {}) {
      hide(); if (!message) return;
      paused = false;
      box = el(doc, 'div', undefined, 'layout-toast', { role: 'status', 'aria-live': 'polite' });
      box.append(el(doc, 'span', message, 'layout-toast__msg'));
      const add = (txt, cls, act, fn) => { const b = btn(doc, txt, cls, act ? { 'data-toast-action': act } : { 'aria-label': 'Dismiss' }); on(b, 'click', () => { hide(); fn?.(); }); box.append(b); };
      if (onUndo) add('Undo', 'layout-toast__btn', 'undo', onUndo);
      if (onManage) add('Manage', 'layout-toast__link', 'manage', onManage);
      add('×', 'layout-toast__close');
      for (const ev of ['mouseenter', 'focusin']) on(box, ev, () => { paused = true; stop(); });
      for (const ev of ['mouseleave', 'focusout']) on(box, ev, () => { paused = false; arm(Math.min(dur, 3500)); });
      root.append(box); arm(durationMs);
    },
    hide,
    destroy: hide,
  };
}
