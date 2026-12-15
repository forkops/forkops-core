// Core ForkOps Design System dashboard renderer (Story Block, 4 KPIs, 5 native cards, bridge & coverage drill-down).
import {
  COLOR_TOKENS,
  DEFAULT_HEX_TO_TOKEN,
  DEFAULT_THEME_PRESET,
  LOGO_RE,
  THEME_PRESETS,
  applyThemeSvgTokens,
  isDefaultForkopsColors,
  mapThemeColor,
  resolvedThemeColors,
} from './design-system/theme.js';
import { mountFullListView, mountPipelineBridge, mountStoryDrill, readInitialDrill } from './drilldown.js';
import { mountPackageSwitcher } from './package-switcher.js';
import { openEvidenceDealsDrawer } from './shared/deals-drawer.js';
import { bindOverflowTooltips, btn as makeBtn, el as makeEl, on, positionPopover, safeFocus } from './shared/dom.js';
import { formatRefreshNotice, dispatchChatPrompt } from './shared/format.js';
import { createEditButton, createFeedbackItem, createFullscreenButton, createMoreMenu, createRefreshButton, normalizeDisplayModeControl, readWordmarkUri, renderCustomOrForkOpsBrand } from './shared/header.js';
import { createSyncPoller, renderRefreshNotice } from './shared/sync-poller.js';

const NS = 'http://www.w3.org/2000/svg';
const [AL, AH, AP, AE, CLK] = 'aria-label|aria-hidden|aria-pressed|aria-expanded|click'.split('|');
const cleanups = new WeakMap();
const S = s => new Set(s.split(' '));
export const TAGS = S('rect circle line text polyline path');
export const ATTRS = S('x y x1 x2 y1 y2 width height rx cx cy r font-size stroke-width');
export const COLORS = S(
  '#18231d #68716c #cbd1cd #e8ece8 #587a28 #b44a3a #007240 #ba8200 #0c0e12 #be260b #107c10 #a86a00 #5a3fd6 '
  + 'none white var(--ink) var(--muted) var(--ghost) var(--grid) var(--line) var(--surface) var(--good) var(--moderate) var(--bad) var(--accent) var(--adverse) url(#fo-hatch) url(#fo-hatch-na)',
);
export const DASH_PATTERNS = new Set(['1 3', '2 2', '2 3', '3 3', '4 3', '5 4']);
export const SVG_CLASSES = S(
  't-ink t-surface t-sans t-good t-bad grid base ref s s-compare s-compare2 goal dot bar bar-ink bar-partial hatch-line zero-tick annot heat-0 heat-1 heat-2 heat-3 heat-4 heat-5 heat-na',
);
export const POINTS_RE = /^[\d.,\s-]+$/;
export const PATH_D_RE = /^[MmLlHhVvCcSsQqTtAaZz0-9.,\s-]+$/;

function string(value, max = 4000) {
  if (typeof value !== 'string' || value.length > max) throw new Error('Invalid display data');
  return value;
}

export function tooltipPosition(anchor, bounds, size, preferAbove = false) {
  const gap = 10;
  const clamp = (n, lo, hi) => Math.max(lo, Math.min(n, hi));
  const x = clamp(anchor.left, bounds.left, bounds.right - size.width);
  const y = clamp(anchor.top, bounds.top, bounds.bottom - size.height);
  const options = [
    { left: anchor.right + gap, top: y, room: bounds.right - anchor.right - gap, axis: 'width' },
    { left: anchor.left - gap - size.width, top: y, room: bounds.left - anchor.left - gap, axis: 'width' },
    { left: x, top: anchor.top - gap - size.height, room: anchor.top - bounds.top - gap, axis: 'height' },
    { left: x, top: anchor.bottom + gap, room: bounds.bottom - anchor.bottom - gap, axis: 'height' },
  ];
  if (preferAbove) options.unshift(...options.splice(2));
  const best = options.find(p => p.room >= size[p.axis]) || options.sort((a, b) => b.room / size[b.axis] - a.room / size[a.axis])[0];
  const width = best.axis === 'width' ? Math.min(size.width, Math.max(0, best.room)) : size.width;
  const height = best.axis === 'height' ? Math.min(size.height, Math.max(0, best.room)) : size.height;
  return { left: clamp(best.left, bounds.left, bounds.right - width), top: clamp(best.top, bounds.top, bounds.bottom - height), width, height };
}

function resolveThemeState(raw) {
  const preset = raw?.preset && Object.hasOwn(THEME_PRESETS, raw.preset) ? raw.preset : DEFAULT_THEME_PRESET;
  return {
    preset,
    colors: resolvedThemeColors({ ...raw, preset }),
    brand_name: typeof raw?.brand_name === 'string' ? raw.brand_name : '',
    subtitle: typeof raw?.subtitle === 'string' ? raw.subtitle : '',
    logo_data_uri: typeof raw?.logo_data_uri === 'string' && LOGO_RE.test(raw.logo_data_uri) ? raw.logo_data_uri : '',
  };
}

export function renderDashboardCore(document, root, data, actions = {}) {
  cleanups.get(root)?.();
  root.replaceChildren();
  root.classList.remove('is-focused');
  for (const k of COLOR_TOKENS) root.style?.removeProperty?.('--' + k);

  const view = document.defaultView;
  const reducedMotion = () => view?.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  const scrollTo = (node, block) => node.scrollIntoView?.({ block, behavior: reducedMotion() ? 'instant' : 'smooth' });
  const motionChange = () => {
    if (reducedMotion()) for (const animation of root.getAnimations?.({ subtree: true }) || []) animation.cancel();
  };
  const reveal = node => {
    if (reducedMotion()) { motionChange(); return; }
    node.animate?.([{ opacity: .65, transform: 'translateY(3px)' }, { opacity: 1, transform: 'translateY(0)' }], { duration: 150, easing: 'ease-out' });
  };

  const el = (tag, text, className, attrs) => {
    if (text !== undefined) string(text);
    return makeEl(document, tag, text === '' ? undefined : text, className, attrs);
  };
  const button = (text, className, attrs) => {
    if (text !== undefined) string(text);
    return makeBtn(document, text, className, attrs);
  };
  const div = (c, a) => el('div', '', c, a);
  const sp = (t, c, a) => el('span', t, c, a);
  const pEl = (t, c, a) => el('p', t, c, a);

  let focusedTooltip, visibleTooltip, activeHighlight, activeTouchMark = null, activePopoverClose = null, activePopoverReposition = null, pinnedUiTipTrigger = null;

  const uiTip = el('p', '', 'tooltip ui-tooltip', { role: 'tooltip', [AH]: 'true' });
  const hideUiTip = () => { uiTip.classList.remove('is-visible'); uiTip.setAttribute(AH, 'true'); pinnedUiTipTrigger = null; };
  const hideTooltips = () => {
    visibleTooltip?.classList.remove('is-visible'); activeHighlight?.classList.remove('is-active');
    visibleTooltip = activeHighlight = undefined; activeTouchMark = null; hideUiTip();
  };
  const closePopovers = () => activePopoverClose?.();

  const setTooltipLines = (tipEl, text) => {
    const lines = String(text || '').split('\n');
    tipEl.replaceChildren();
    if (lines.length <= 1) { tipEl.textContent = lines[0] || ''; return; }
    lines.forEach((ln, idx) => {
      if (idx) tipEl.append('\n');
      tipEl.append(sp(ln, idx === 0 ? 'tooltip__title' : 'tooltip__line'));
    });
  };

  const placeTooltip = (tipEl, container, anchor, preferAbove, maxW) => {
    tipEl.style.maxHeight = tipEl.style.width = tipEl.style.maxWidth = tipEl.style.left = tipEl.style.top = '';
    const rect = container.getBoundingClientRect?.(), target = anchor.getBoundingClientRect?.();
    if (!rect || !target) return true;
    const vp = view?.visualViewport, vpL = vp?.offsetLeft || 0, vpT = vp?.offsetTop || 0;
    const vpW = vp?.width || view?.innerWidth || rect.width || 800, vpH = vp?.height || view?.innerHeight || rect.height || 600;
    if (container !== root && (target.bottom < 0 || target.top > (view?.innerHeight || vpH))) return false;
    const bounds = { left: Math.max(rect.left, vpL) + 4, right: Math.min(rect.right, vpL + vpW) - 4, top: Math.max(rect.top, vpT) + 4, bottom: Math.min(rect.bottom, vpT + vpH) - 4 };
    tipEl.style.maxWidth = Math.max(120, Math.min(maxW, Math.floor(bounds.right - bounds.left))) + 'px';
    const tipRect = tipEl.getBoundingClientRect();
    const pos = tooltipPosition(target, bounds, tipRect, preferAbove);
    const left = Math.max(bounds.left, Math.min(pos.left, Math.max(bounds.left, bounds.right - tipRect.width)));
    const top = Math.max(bounds.top, Math.min(pos.top, Math.max(bounds.top, bounds.bottom - tipRect.height)));
    tipEl.style.left = (left - rect.left) + 'px'; tipEl.style.top = (top - rect.top) + 'px';
    return true;
  };

  const showUiTip = (trigger, text, { pin = false } = {}) => {
    if (!trigger?.isConnected) return;
    const content = typeof text === 'string' ? text.trim() : '';
    if (!content) return;
    hideTooltips();
    setTooltipLines(uiTip, content);
    placeTooltip(uiTip, root, trigger, true, 360);
    uiTip.classList.add('is-visible'); uiTip.setAttribute(AH, 'false');
    pinnedUiTipTrigger = pin ? trigger : null;
  };

  const attachTooltip = (trigger, getText, { tapToggle = false } = {}) => {
    let ptrType = '';
    on(trigger, 'pointerdown', e => { ptrType = e.pointerType || ''; });
    on(trigger, 'mouseenter', () => { if (ptrType !== 'touch') showUiTip(trigger, getText()); });
    on(trigger, 'mouseleave', () => { if (pinnedUiTipTrigger !== trigger && document.activeElement !== trigger) hideUiTip(); });
    on(trigger, 'focus', () => { const show = () => showUiTip(trigger, getText()); focusedTooltip = show; show(); });
    on(trigger, 'blur', () => { focusedTooltip = undefined; if (pinnedUiTipTrigger !== trigger) hideUiTip(); });
    on(trigger, CLK, e => {
      if (tapToggle) {
        e.stopPropagation();
        if (pinnedUiTipTrigger === trigger) hideUiTip(); else showUiTip(trigger, getText(), { pin: true });
      } else if (ptrType === 'touch') showUiTip(trigger, getText(), { pin: true });
    });
  };

  const themeStateObj = {
    activeTheme: resolveThemeState(data.theme),
    customTitle: data.header?.title || 'Revenue Pulse',
    hasThemeApplied: Boolean(data.theme),
  };
  let headerBrandRow, headerTitleEl, headerSubtitleEl, activeDrawerClose = null, pkgSwitcher = null, storyDrillCtrl = null;
  const bridgeCtrls = [], extraCleanups = [];
  extraCleanups.push(bindOverflowTooltips(root, {
    show: (node, text) => showUiTip(node, text, { pin: false }),
    hide: () => { if (!pinnedUiTipTrigger) hideUiTip(); },
  }));
  let fullViewActive = false, fullViewRestoreFocus = null, currentFocusMetric = null;
  const initialDrill = readInitialDrill(view);

  const svgEl = (tag, attrs = {}) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    return n;
  };
  let hatchMounted = false;
  const ensureHatchDefs = () => {
    if (hatchMounted) return;
    hatchMounted = true;
    const svg = svgEl('svg', { [AH]: 'true', width: 0, height: 0 });
    svg.style.position = 'absolute';
    const defs = svgEl('defs');
    for (const [id, stroke] of [['fo-hatch', 'var(--muted)'], ['fo-hatch-na', 'var(--ghost)']]) {
      const pat = svgEl('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' });
      pat.append(svgEl('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke, 'stroke-width': 1 }));
      defs.append(pat);
    }
    svg.append(defs);
    root.prepend(svg);
  };

  const LEGACY_ROLES = new Set(['story', 'trend', 'drivers', 'health']);
  function buildRoleLabel(roleText, subjectText, className = 'fo-label') {
    const lbl = sp('', className);
    const role = typeof roleText === 'string' ? roleText.trim() : '';
    const sub = typeof subjectText === 'string' ? subjectText.trim() : '';
    if (LEGACY_ROLES.has(role.toLowerCase()) && sub) {
      lbl.append(el('b', sub));
      return lbl;
    }
    lbl.append(el('b', role || sub));
    if (role && sub) lbl.append(el('i', '·'), sp(sub));
    return lbl;
  }

  const isStoryBlock = Boolean(data.hero && Array.isArray(data.hero.ledger));
  const canEditGoals = data.is_owner !== false && !data.demo_public;
  const gBtn = typeof actions.openGoals === 'function' ? (lbl, cls, f = 'team') => {
    const b = button(lbl, cls, { 'aria-haspopup': 'dialog' }), ep = data.goals_entry_points;
    on(b, CLK, () => actions.openGoals({ period: ep?.period, pipelineId: ep?.pipeline_id, metric: ep?.metric || 'closed_won', focus: f, ...(f === 'reps' ? { expanded: 'reps' } : {}), returnFocusEl: b }));
    return b;
  } : null;
  const gEdit = canEditGoals ? gBtn : null;
  const mkQ1 = () => {
    const ep = data.goals_entry_points, tp = ep.target_period || 'next quarter', q1 = div('fo-q1-goal-callout', { role: 'status' });
    q1.append(sp(ep.missing_q1_callout || `No ${tp} goal configured`), gEdit(`Set ${tp} target →`, 'fo-q1-goal-btn', 'next'));
    return q1;
  };
  function applyThemeVisuals(themeState, titleOverride) {
    if (themeStateObj.hasThemeApplied || themeState !== themeStateObj.activeTheme) {
      const isDef = isDefaultForkopsColors(themeState.colors);
      for (const k of COLOR_TOKENS) {
        if (isDef) root.style?.removeProperty?.('--' + k);
        else root.style?.setProperty?.('--' + k, themeState.colors[k]);
      }
    }
    applyThemeSvgTokens(root, themeState.colors);
    const effectiveTitle = typeof titleOverride === 'string' && titleOverride.trim() ? titleOverride.trim() : themeStateObj.customTitle;
    if (pkgSwitcher) pkgSwitcher.setTitle(effectiveTitle);
    else if (headerTitleEl) headerTitleEl.textContent = effectiveTitle;
    if (headerBrandRow) {
      headerBrandRow.replaceChildren();
      renderCustomOrForkOpsBrand(document, headerBrandRow, {
        logoUri: themeState.logo_data_uri && LOGO_RE.test(themeState.logo_data_uri) ? themeState.logo_data_uri : '',
        brandName: themeState.brand_name, wordmarkUri: readWordmarkUri(document, actions.wordmarkUri),
        logoClass: 'brand-logo', brandClass: 'brand-custom-name', wordmarkAlt: 'forkops',
      });
      headerBrandRow.append(sp('/', 'fo-masthead__sep', { [AH]: 'true' }));
      if (pkgSwitcher) headerBrandRow.append(pkgSwitcher.element);
      else if (headerTitleEl) { headerTitleEl.className = 'fo-masthead__title'; headerBrandRow.append(headerTitleEl); }
      const h = data.header;
      if (h?.is_demo) headerBrandRow.append(sp('Demo', 'badge', { title: 'Sample demo data from HubSpot' }));
      if (h?.stale) headerBrandRow.append(sp('Stale', 'badge is-stale freshness-note', { title: h.updated ? 'Source data is stale · ' + h.updated : 'Source data is stale' }));
      if (h?.run_label) headerBrandRow.append(sp(h.run_label, 'badge is-run'));
      if (h?.sample_goals && !isStoryBlock) {
        const sb = gEdit ? gEdit(h.sample_goals.label, 'badge is-sample') : sp(h.sample_goals.label, 'badge is-sample', { tabindex: '0' });
        attachTooltip(sb, () => h.sample_goals.tooltip, { tapToggle: !gEdit });
        headerBrandRow.append(sb);
      }
    }
    if (headerSubtitleEl) { headerSubtitleEl.textContent = themeState.subtitle || ''; headerSubtitleEl.hidden = !themeState.subtitle; }
  }

  const chartMark = shape => {
    if (!TAGS.has(shape?.kind) || !shape.attrs) throw new Error('Invalid shape');
    const mark = document.createElementNS(NS, shape.kind);
    for (const [k, v] of Object.entries(shape.attrs)) {
      const ok = (ATTRS.has(k) && Number.isFinite(v) && v >= -1e5 && v <= 1e5)
        || (k === 'opacity' && Number.isFinite(v) && v >= 0 && v <= 1)
        || ((k === 'fill' || k === 'stroke') && COLORS.has(v))
        || (k === 'stroke-dasharray' && DASH_PATTERNS.has(v))
        || (k === 'text-anchor' && ['start', 'middle', 'end'].includes(v))
        || (k === 'class' && typeof v === 'string' && v.trim() && v.trim().split(/\s+/).every(t => SVG_CLASSES.has(t)))
        || (k === 'points' && shape.kind === 'polyline' && typeof v === 'string' && v.length <= 16000 && POINTS_RE.test(v))
        || (k === 'd' && shape.kind === 'path' && typeof v === 'string' && v.length <= 4000 && PATH_D_RE.test(v));
      if (!ok) throw new Error('Invalid shape attribute');
      if ((k === 'fill' || k === 'stroke') && Object.hasOwn(DEFAULT_HEX_TO_TOKEN, v)) {
        mark.setAttribute('data-' + k + '-token', DEFAULT_HEX_TO_TOKEN[v]);
        mark.setAttribute(k, mapThemeColor(v, themeStateObj.activeTheme.colors));
      } else mark.setAttribute(k, String(v));
    }
    if (shape.text !== undefined) mark.textContent = string(shape.text);
    if (shape.series) mark.setAttribute('data-series', shape.series);
    if (shape.legend) mark.setAttribute('data-legend-series', shape.legend);
    return mark;
  };

  const foStatusBadge = status => {
    const v = status.verdict || (status.tone === 'positive' ? 'good' : status.tone === 'caution' ? 'moderate' : status.tone === 'neutral' ? 'neutral' : 'bad');
    const titleText = status.title || status.tooltip || '';
    const badge = el('span', status.label, 'fo-status fo-status--' + v, titleText ? { title: titleText } : undefined);
    if (status.tooltip) { badge.tabIndex = 0; attachTooltip(badge, () => status.tooltip, { tapToggle: true }); }
    return badge;
  };

  const announce = el('p', '', 'sr-only', { role: 'status', 'aria-live': 'polite' });
  const grid = el('div', '', data.template.layout);
  const fullViewHost = el('div', '', 'fo-fullview-host'); fullViewHost.hidden = true;
  const detail = el('section', '', 'evidence'); detail.hidden = true;
  let detailTrigger;
  const closeDetails = (restore = true) => {
    detail.hidden = true;
    if (restore) safeFocus(detailTrigger);
  };

  function openEvidenceDrawer({ mountAfter, ariaLabel, eyebrow, selectedPairs, groups, recordsMap, trigger }) {
    hideTooltips();
    detailTrigger = trigger;
    openEvidenceDealsDrawer(document, detail, {
      view,
      ariaLabel,
      headingText: 'Source deals',
      eyebrow,
      selectedPairs,
      groups,
      recordsMap,
      openLink: actions.openLink,
      announce,
      onClose: () => closeDetails(),
      mountAfter,
      scrollTo,
      reveal,
    });
  }

  let closeFullView = () => {};
  root.onkeydown = event => {
    if (event.key === 'Escape') {
      hideTooltips();
      if (activePopoverClose) { event.preventDefault(); activePopoverClose(true); }
      else if (activeDrawerClose) { event.preventDefault(); activeDrawerClose(); }
      else if (fullViewActive) { event.preventDefault(); closeFullView(true); }
      else if (bridgeCtrls.some(c => c.handleEscape())) { event.preventDefault(); }
      else if (storyDrillCtrl?.handleEscape()) { event.preventDefault(); }
      else if (!detail.hidden) { event.preventDefault(); closeDetails(); }
    }
  };

  const refreshError = el('p', '', 'refresh-error', { role: 'alert' });
  refreshError.hidden = true;
  const refreshNotice = el('p', '', 'refresh-notice', { role: 'status' });
  refreshNotice.hidden = true;
  let refreshBtn = null;
  let refreshInFlight = false;
  const syncPoller = createSyncPoller({
    checkStatus: actions.checkSyncStatus,
    onComplete: actions.reloadData,
    onStateChange: (nextState) => {
      renderRefreshNotice(document, refreshNotice, nextState);
      if (refreshBtn) {
        const busy = refreshInFlight || Boolean(nextState.syncing);
        if (busy) refreshBtn.setAttribute('aria-busy', 'true');
        else refreshBtn.removeAttribute('aria-busy');
        refreshBtn.setAttribute(AL, refreshInFlight ? 'Refreshing…' : nextState.syncing ? 'Syncing in background…' : 'Refresh');
      }
      if (nextState.text) announce.textContent = nextState.text;
    },
    ...(actions.pollScheduleMs ? { scheduleMs: actions.pollScheduleMs } : {}),
    ...(actions.updatedDismissMs !== undefined ? { updatedDismissMs: actions.updatedDismissMs } : {}),
    ...(actions.infoDismissMs !== undefined ? { infoDismissMs: actions.infoDismissMs } : {}),
  });
  extraCleanups.push(() => syncPoller.cancel());

  let mastRight = null;
  if (data.header) {
    const header = el('header', '', 'dashboard-header'), masthead = el('div', '', 'fo-masthead');
    headerBrandRow = el('div', '', 'fo-masthead__left brand-row');
    if (!actions.embedded && typeof actions.listPackages === 'function' && typeof actions.selectPackage === 'function') {
      pkgSwitcher = mountPackageSwitcher(document, {
        currentSlug: actions.currentSlug || 'revenue_pulse', listPackages: actions.listPackages, onSelect: actions.selectPackage,
        onOpenLibrary: actions.openLibrary, buttonLabel: themeStateObj.customTitle,
        onError: (msg) => { refreshError.textContent = msg; refreshError.hidden = false; },
        registerCleanup: (fn) => extraCleanups.push(fn),
      });
      headerTitleEl = pkgSwitcher.heading;
    } else headerTitleEl = el('h1', themeStateObj.customTitle, 'fo-masthead__title');
    mastRight = el('div', '', 'fo-masthead__right header-actions');
    masthead.append(headerBrandRow, mastRight);
    headerSubtitleEl = el('p', themeStateObj.activeTheme.subtitle || '', 'report-subtitle');
    headerSubtitleEl.hidden = !themeStateObj.activeTheme.subtitle;
    header.append(masthead, headerSubtitleEl);
    root.append(header);
  }

  const toolbar = el('div', '', 'dashboard-toolbar'), nav = el('nav', '', 'view-nav', { [AL]: actions.hasParentTabs ? 'Revenue Pulse views' : 'Dashboard views' });
  const overview = button('Overview', 'view-button', { [AP]: 'true' }); nav.append(overview);
  const reset = button('Reset view', 'reset-button');
  const controls = mastRight || el('div', '', 'view-actions');

  if (!actions.embedded && typeof actions.onToggleEdit === 'function') {
    const editBtnCtrl = createEditButton(document, {
      active: Boolean(actions.isEditActive?.()),
      onClick: () => actions.onToggleEdit(),
    });
    controls.append(editBtnCtrl.button);
    actions.onRegisterEditBtn?.(editBtnCtrl);
  }

  if (!actions.embedded && !actions.singleCard && gBtn) {
    const ep = data.goals_entry_points;
    controls.append(gBtn(canEditGoals && (ep?.is_sample || ep?.goal_basis === 'sample' || ep?.goal_basis === 'missing' || data.header?.sample_goals || data.hero?.sample || data.hero?.action === 'goals') ? 'Add goals' : 'Goals', 'ghost-action goals-toolbar-button'));
  }

  if (!actions.embedded && typeof actions.refresh === 'function') {
    const refreshTip = data.header?.updated ? 'Refresh · ' + data.header.updated : 'Sync latest HubSpot changes';
    refreshBtn = createRefreshButton(document, 'Refresh', false, refreshTip, async () => {
      if (refreshBtn.disabled) return;
      syncPoller.cancel({ clearNotice: true });
      refreshInFlight = true;
      refreshBtn.disabled = true; refreshBtn.setAttribute('aria-busy', 'true'); refreshBtn.setAttribute(AL, 'Refreshing…');
      refreshError.hidden = true; refreshError.textContent = '';
      announce.textContent = 'Refreshing Revenue Pulse with latest synced data…';
      try {
        const res = await actions.refresh();
        refreshInFlight = false;
        if (refreshBtn.isConnected) {
          refreshBtn.disabled = false; refreshBtn.removeAttribute('aria-busy'); refreshBtn.setAttribute(AL, 'Refresh');
          const outcome = res && typeof res === 'object' ? (res.refresh_outcome ?? (typeof res.status === 'string' ? res : null)) : null;
          if (outcome) {
            syncPoller.startFromOutcome(outcome);
            if (!formatRefreshNotice(outcome)) announce.textContent = 'Revenue Pulse refreshed.';
          } else if (typeof res === 'string' && res) {
            syncPoller.showInfo(res);
          } else {
            announce.textContent = 'Revenue Pulse refreshed.';
          }
        }
      }
      catch (err) {
        refreshInFlight = false;
        if (refreshBtn.isConnected) {
          refreshBtn.disabled = false; refreshBtn.removeAttribute('aria-busy'); refreshBtn.setAttribute(AL, 'Refresh');
          const msg = typeof err?.message === 'string' && err.message ? err.message : 'Could not refresh Revenue Pulse. Ask Claude to run it again.';
          refreshError.textContent = msg; refreshError.hidden = false; announce.textContent = msg;
        }
      }
    }, { iconOnly: true });
    controls.append(refreshBtn);
  }
  const initialOutcome = actions.refreshOutcome || data.refresh_outcome || null;
  if (initialOutcome) syncPoller.startFromOutcome(initialOutcome);
  else if (typeof actions.updatedNotice === 'string' && actions.updatedNotice) syncPoller.showUpdated(actions.updatedNotice);
  else if (typeof actions.refreshNotice === 'string' && actions.refreshNotice) syncPoller.showInfo(actions.refreshNotice);

  const closeActiveDrawer = () => activeDrawerClose?.();
  const chromeCtx = (trigger) => ({
    document, root, view, el, button, announce, actions, pkgSwitcher, trigger,
    state: themeStateObj, applyThemeVisuals,
    beforeOpen: () => { closeActiveDrawer(); closeDetails(false); hideTooltips(); },
    setDrawerClose: (fn) => { activeDrawerClose = fn; },
  });
  const makeChromeBtn = (label, cls, fn) => {
    const b = button(label, 'toolbar-action ' + cls, { 'aria-haspopup': 'dialog' });
    on(b, CLK, () => fn(chromeCtx(b)));
    return b;
  };
  const customizeBtn = (!actions.singleCard && typeof actions.customize === 'function' && actions.chrome?.openCustomizeDrawer)
    ? makeChromeBtn('Customize', 'customize-button', actions.chrome.openCustomizeDrawer) : null;
  const shareBtn = (!actions.singleCard && typeof actions.share === 'function' && actions.chrome?.openShareDrawer)
    ? makeChromeBtn('Share', 'share-button', actions.chrome.openShareDrawer) : null;

  const hdr = data.header;
  let more = null;
  const displayModeCtrl = !actions.embedded ? normalizeDisplayModeControl(document, actions.displayMode) : null;
  let fullscreenBtnCtrl = null;
  if (!actions.embedded) {
    if (displayModeCtrl?.canFullscreen()) fullscreenBtnCtrl = createFullscreenButton(document, displayModeCtrl, { menuItem: true });
    more = createMoreMenu(document, {
      items: [fullscreenBtnCtrl?.button, customizeBtn, shareBtn, reset, createFeedbackItem(document, actions.openLink)],
      meta: hdr ? {
        updated: hdr.updated, updatedAt: hdr.updated_at, updatedRelative: hdr.updated_relative, stale: Boolean(hdr.stale),
        parts: [hdr.citation, hdr.parent ? 'from ' + hdr.parent : '', hdr.pipeline, hdr.as_of ? 'As of ' + hdr.as_of : '', hdr.scope, hdr.source],
      } : null,
    });
    if (more.hasContent) controls.append(more.wrap);
    extraCleanups.push(more.close);
  }
  const syncFullscreenControl = () => {
    if (!displayModeCtrl) return;
    displayModeCtrl.syncDoc();
    const canFs = displayModeCtrl.canFullscreen();
    if (canFs && !fullscreenBtnCtrl) {
      fullscreenBtnCtrl = createFullscreenButton(document, displayModeCtrl, { menuItem: true });
      fullscreenBtnCtrl.button.setAttribute('role', 'menuitem');
      fullscreenBtnCtrl.button.classList.add('menu-item');
      if (more?.menu) {
        more.menu.prepend(fullscreenBtnCtrl.button);
        if (!more.wrap.parentNode) controls.append(more.wrap);
      } else {
        controls.append(fullscreenBtnCtrl.button);
      }
      if (!mastRight && !controls.parentNode && controls.childElementCount) toolbar.append(controls);
    } else if (!canFs && fullscreenBtnCtrl) {
      fullscreenBtnCtrl.button.remove();
      fullscreenBtnCtrl = null;
    } else {
      fullscreenBtnCtrl?.sync();
    }
  };
  if (displayModeCtrl) {
    syncFullscreenControl();
    extraCleanups.push(displayModeCtrl.subscribe(syncFullscreenControl));
    const onDocEsc = (event) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (more && !more.menu.hidden) { event.preventDefault(); more.close(true); return; }
      if (activePopoverClose || activeDrawerClose || fullViewActive || !detail.hidden) return;
      if (displayModeCtrl.isFullscreen()) {
        event.preventDefault();
        void displayModeCtrl.exit();
      }
    };
    document.addEventListener('keydown', onDocEsc);
    extraCleanups.push(() => document.removeEventListener('keydown', onDocEsc));
  }
  toolbar.append(nav);
  if (!mastRight && controls.childElementCount) toolbar.append(controls);
  if (!actions.singleCard) {
    root.append(toolbar, refreshError, refreshNotice, announce);
  } else root.append(announce);

  if (data.calibration?.show_banner === true && data.calibration.summary) {
    const cal = data.calibration, calBar = el('section', '', 'fo-calibration-bar', { role: 'status', [AL]: 'Workspace calibration' });
    const copy = div('fo-calibration-bar__copy');
    copy.append(sp('Assumptions', 'fo-calibration-bar__eyebrow'), sp(cal.summary, 'fo-calibration-bar__summary'));
    if (Array.isArray(cal.assumptions) && cal.assumptions.length) {
      const details = sp('Details', 'fo-calibration-bar__details', { tabindex: '0' });
      attachTooltip(details, () => cal.assumptions.join(' · '), { tapToggle: true });
      copy.append(details);
    }
    const calActions = div('fo-calibration-bar__actions');
    const canSave = typeof actions.saveCalibration === 'function';
    if (canSave) {
      const curFy = Number.isInteger(cal.fiscal_year_start_month) ? cal.fiscal_year_start_month : (data.semantic_profile?.fiscal_year_start_month || 2);
      const pending = { fiscal_year_start_month: curFy };
      const quick = div('fo-cal-quick');
      const fyGrp = div('fo-cal-grp');
      fyGrp.append(sp('Fiscal year:', 'fo-cal-lbl'));
      const fyOpts = [[1, 'Jan 1'], [2, 'Feb 1'], [4, 'Apr 1']];
      if (!fyOpts.some(([m]) => m === curFy)) fyOpts.push([curFy, 'M' + curFy]);
      const fyBtns = fyOpts.map(([m, lbl]) => {
        const b = button(lbl, 'fo-cal-pill' + (m === curFy ? ' is-active' : ''), { [AP]: String(m === curFy) });
        on(b, CLK, () => {
          pending.fiscal_year_start_month = m;
          for (const x of fyBtns) { x.classList.toggle('is-active', x === b); x.setAttribute(AP, String(x === b)); }
        });
        fyGrp.append(b);
        return b;
      });
      quick.append(fyGrp);
      const topQ = Array.isArray(cal.questions) ? cal.questions[0] : null;
      if (topQ?.options?.length) {
        const qGrp = div('fo-cal-grp');
        qGrp.append(sp(topQ.topic + ':', 'fo-cal-lbl'));
        const qBtns = topQ.options.slice(0, 2).map((o) => {
          const b = button(o.label, 'fo-cal-pill', { [AP]: 'false' });
          on(b, CLK, () => {
            Object.assign(pending, o.patch);
            for (const x of qBtns) { x.classList.toggle('is-active', x === b); x.setAttribute(AP, String(x === b)); }
          });
          qGrp.append(b);
          return b;
        });
        quick.append(qGrp);
      }
      const confirmBtn = button('Confirm', 'fo-cal-confirm');
      on(confirmBtn, CLK, async () => {
        if (confirmBtn.disabled) return;
        confirmBtn.disabled = true; confirmBtn.textContent = 'Saving…';
        try {
          await actions.saveCalibration({ ...pending, confirm: true });
          announce.textContent = 'Workspace calibration saved.';
        } catch (err) {
          announce.textContent = (err?.message || 'Could not save calibration.').slice(0, 180);
          if (confirmBtn.isConnected) { confirmBtn.disabled = false; confirmBtn.textContent = 'Confirm'; }
        }
      });
      quick.append(confirmBtn);
      copy.append(quick);
    }
    if (typeof actions.sendMessage === 'function' && cal.prompt) {
      const btnText = canSave ? 'Tailor further with Claude →' : 'Calibrate with Claude';
      const calBtn = button(btnText, 'fo-calibrate-btn');
      on(calBtn, CLK, () => dispatchChatPrompt({
        doc: document, sendMessage: actions.sendMessage, prompt: cal.prompt, triggerBtn: calBtn,
        busyLabel: 'Opening in Claude…', origLabel: btnText, sentLabel: 'Sent to chat ↓',
        copyHost: calBar, announce, errNotice: 'Could not send calibration request. Ask Claude to calibrate your workspace.',
        onTimer: tid => extraCleanups.push(() => clearTimeout(tid)),
      }));
      calActions.append(calBtn);
    }
    const dismissBtn = button('×', 'fo-calibrate-dismiss', { [AL]: 'Dismiss calibration note' });
    on(dismissBtn, CLK, () => { calBar.hidden = true; announce.textContent = 'Calibration note dismissed for this view.'; });
    calActions.append(dismissBtn); calBar.append(copy, calActions); root.append(calBar);
  }

  let openFullView = () => {};

  const legacyCtx = {
    doc: document,
    root,
    el,
    button,
    on,
    chartMark,
    ensureHatchDefs,
    placeTooltip,
    attachTooltip,
    hideUiTip,
    hideTooltips,
    getState: () => ({ visibleTooltip, activeHighlight, focusedTooltip, activeTouchMark }),
    setState: (patch) => {
      if ('visibleTooltip' in patch) visibleTooltip = patch.visibleTooltip;
      if ('activeHighlight' in patch) activeHighlight = patch.activeHighlight;
      if ('focusedTooltip' in patch) focusedTooltip = patch.focusedTooltip;
      if ('activeTouchMark' in patch) activeTouchMark = patch.activeTouchMark;
    },
  };

  let heroCard = null;
  if (data.hero && isStoryBlock) {
    const hero = data.hero;
    heroCard = el('section', '', 'fo-story', { [AL]: hero.eyebrow });
    const top = div('fo-story__top');
    top.append(buildRoleLabel(hero.label_role || hero.context || hero.eyebrow || '', hero.label_subject || ''));
    for (const [f, c] of [[hero.assumptions, 'fo-assumptions-flag'], [hero.sample, 'fo-sample-flag']]) {
      if (!f) continue;
      const isSmp = c === 'fo-sample-flag' && gEdit;
      const n = isSmp ? gEdit(f.label.toLowerCase(), c + ' is-sample') : sp(f.label.toLowerCase(), c, { tabindex: '0' });
      attachTooltip(n, () => f.text, { tapToggle: !isSmp });
      top.append(n);
    }
    heroCard.append(top);

    const storyGrid = div('fo-story__grid'), leftCol = div('fo-story__main');
    const leadBadge = hero.status || hero.verdict_pill || null;
    if (leadBadge || hero.verdict_detail || hero.momentum_badge) {
      const vRow = div('fo-story__verdict');
      if (leadBadge) vRow.append(foStatusBadge(leadBadge));
      if (hero.verdict_detail) vRow.append(sp(hero.verdict_detail, 'fo-story__verdict-detail'));
      if (hero.momentum_badge) {
        const mb = hero.momentum_badge;
        const mbMod = mb.verdict === 'good' ? ' fo-delta--good' : mb.verdict === 'bad' ? ' fo-delta--bad' : '';
        const mbEl = sp(mb.label, 'fo-delta fo-story__momentum' + mbMod);
        if (mb.tooltip) { mbEl.tabIndex = 0; attachTooltip(mbEl, () => mb.tooltip, { tapToggle: true }); }
        vRow.append(mbEl);
      }
      leftCol.append(vRow);
    }

    const fillHeroContent = (container, isInteractive) => {
      const ps = hero.primary_stat;
      if (ps) {
        const pair = sp('', 'fo-hero__pair');
        const main = sp('', 'fo-hero__primary');
        main.append(sp(ps.value, 'fo-hero__value'), sp(ps.label, 'fo-hero__of'));
        pair.append(main);
        if (ps.elapsed_value) {
          pair.append(sp('', 'fo-hero__div', { [AH]: 'true' }));
          const elap = sp('', 'fo-hero__elapsed');
          elap.append(sp(ps.elapsed_value, 'fo-hero__elapsed-val'));
          if (ps.elapsed_label) elap.append(sp(ps.elapsed_label, 'fo-hero__elapsed-lbl'));
          pair.append(elap);
        }
        container.append(pair);
        if (ps.booked_value || ps.booked_context) {
          const booked = sp('', 'fo-hero__booked');
          if (ps.booked_value) booked.append(sp(ps.booked_value, 'fo-hero__booked-val'));
          if (ps.booked_context) booked.append(sp(ps.booked_context, 'fo-hero__booked-ctx'));
          if (isInteractive) booked.append(sp('›', 'fo-hero__chev', { [AH]: 'true' }));
          container.append(booked);
        } else if (isInteractive) {
          pair.append(sp('›', 'fo-hero__chev', { [AH]: 'true' }));
        }
      } else {
        container.append(sp(hero.value, 'fo-hero__value'), sp(hero.context, 'fo-hero__of'));
        if (isInteractive) container.append(sp('›', 'fo-hero__chev', { [AH]: 'true' }));
      }
    };

    let drillTrigger = null;
    const heroAriaLabel = hero.primary_stat
      ? (hero.primary_stat.value + ' ' + hero.primary_stat.label + ', ' + hero.value + ' ' + hero.context + ': show the reps behind it')
      : (hero.value + ' ' + hero.context + ': show the reps behind it');
    if (hero.drill) {
      drillTrigger = button('', hero.primary_stat ? 'fo-hero fo-hero--primary' : 'fo-hero', { [AE]: 'false', [AL]: heroAriaLabel });
      fillHeroContent(drillTrigger, true);
      if (hero.tooltip) attachTooltip(drillTrigger, () => hero.tooltip, { tapToggle: false });
      leftCol.append(drillTrigger);
    } else {
      const heroRow = div(hero.primary_stat ? 'fo-hero fo-hero--primary fo-hero--static' : 'fo-hero fo-hero--static');
      fillHeroContent(heroRow, false);
      if (hero.tooltip) { heroRow.tabIndex = 0; attachTooltip(heroRow, () => hero.tooltip, { tapToggle: true }); }
      leftCol.append(heroRow);
    }
    if (hero.headline && !hero.primary_stat) leftCol.append(el('h2', hero.headline, 'fo-story__headline'));

    const ledger = el('dl', '', 'fo-ledger');
    for (const line of hero.ledger) {
      const cls = !line.cant_compute && (line.verdict === 'good' ? 't-good' : line.verdict === 'bad' ? 't-bad' : line.verdict === 'moderate' ? 't-moderate' : '');
      const dd = el('dd', '', cls || '');
      if (line.action === 'drill' && drillTrigger) {
        const lbtn = button('', 'fo-ledger__btn' + (cls ? ' ' + cls : ''), { [AL]: line.label + ': ' + line.value + ' — open rep breakdown' });
        lbtn.append(string(line.value));
        if (line.sub) lbtn.append(el('small', line.sub));
        lbtn.append(sp('›', 'fo-ledger__chev', { [AH]: 'true' }));
        if (line.tooltip) attachTooltip(lbtn, () => line.tooltip, { tapToggle: false });
        on(lbtn, CLK, () => drillTrigger.click());
        dd.append(lbtn);
      } else {
        dd.append(line.cant_compute ? sp(line.value, 'fo-cc') : string(line.value));
        if (line.sub) dd.append(el('small', line.sub));
        if (line.tooltip) { dd.tabIndex = 0; attachTooltip(dd, () => line.tooltip, { tapToggle: true }); }
      }
      const row = div('fo-ledger__row');
      row.append(el('dt', line.label), dd);
      ledger.append(row);
    }
    storyGrid.append(leftCol, ledger); heroCard.append(storyGrid);

    const addRepBtn = gEdit && (data.goals_entry_points?.team_only_no_rep_quotas || (hero.drill?.reps?.length && hero.drill.reps.every(r => r.quota_disp === '—')))
      ? () => gEdit('+ Add rep quotas', 'fo-add-rep-quotas', 'reps') : undefined;
    if (hero.drill && drillTrigger) {
      const drillHost = div('fo-story__drill'); drillHost.hidden = true; heroCard.append(drillHost);
      storyDrillCtrl = mountStoryDrill({
        document, view, triggerBtn: drillTrigger, panelHost: drillHost, drillData: hero.drill,
        periodLabel: data.header?.period || 'qtd', openLink: actions.openLink,
        openFullView: spec => openFullView(spec), addRepBtn, announce, initialDrill,
      });
    } else if (addRepBtn) heroCard.append(addRepBtn());

    if (hero.progress) {
      const p = hero.progress;
      const isInteractivePace = Boolean(p.fill_tooltip || p.marker_tooltip || p.gap || p.projection || p.remaining_tooltip);
      const pace = div('fo-pace' + (isInteractivePace ? ' fo-pace--interactive' : ''), {
        role: isInteractivePace ? 'group' : 'img',
        [AL]: p.aria_label || hero.summary || hero.context,
      });
      const track = div('fo-pace__track');
      for (const qPct of [25, 50, 75]) {
        const qt = div('fo-pace__qtick', { [AH]: 'true' });
        qt.style.left = qPct + '%';
        track.append(qt);
      }

      const remStart = Math.max(p.fill_pct, p.marker_pct);
      if (p.remaining_tooltip && remStart < 99.5) {
        const rem = div('fo-pace__rem', { tabindex: '0', [AL]: p.remaining_tooltip });
        rem.style.left = remStart + '%';
        rem.style.width = (100 - remStart) + '%';
        attachTooltip(rem, () => p.remaining_tooltip, { tapToggle: true });
        track.append(rem);
      }

      const nearMark = Math.abs(p.fill_pct - p.marker_pct) < 1.8;
      const fillMod = (p.verdict === 'moderate' ? ' fo-pace__fill--moderate' : p.verdict === 'bad' ? ' fo-pace__fill--bad' : p.verdict === null ? ' fo-pace__fill--neutral' : '') + (nearMark ? ' is-near-mark' : '');
      const fill = (drillTrigger && p.fill_tooltip)
        ? button('', 'fo-pace__fill fo-pace__fill--btn' + fillMod, { [AL]: p.fill_tooltip })
        : div('fo-pace__fill' + fillMod, p.fill_tooltip ? { tabindex: '0', [AL]: p.fill_tooltip } : undefined);
      fill.style.width = p.fill_pct + '%';
      if (p.fill_tooltip) attachTooltip(fill, () => p.fill_tooltip, { tapToggle: !drillTrigger });
      if (drillTrigger && p.fill_tooltip) on(fill, CLK, () => drillTrigger.click());
      track.append(fill);

      if (p.gap) {
        const gapCls = 'fo-pace__gap fo-pace__gap--' + p.gap.kind + (p.verdict === 'bad' ? ' is-bad' : p.verdict === 'moderate' ? ' is-moderate' : p.verdict === null ? ' is-neutral' : '');
        const gapEl = div(gapCls, p.gap.tooltip ? { tabindex: '0', [AL]: p.gap.tooltip } : { [AH]: 'true' });
        gapEl.style.left = p.gap.left_pct + '%';
        gapEl.style.width = p.gap.width_pct + '%';
        if (p.gap.tooltip) attachTooltip(gapEl, () => p.gap.tooltip, { tapToggle: true });
        track.append(gapEl);
      }

      let projLbl = null;
      if (p.projection) {
        const proj = div('fo-pace__proj' + (p.projection.over_target ? ' is-over' : ''), p.projection.tooltip ? { tabindex: '0', [AL]: p.projection.tooltip } : { [AH]: 'true' });
        proj.style.left = 'clamp(6px, ' + p.projection.pct + '%, calc(100% - 6px))';
        proj.append(sp('', 'fo-pace__proj-line', { [AH]: 'true' }), sp('', 'fo-pace__proj-pip', { [AH]: 'true' }));
        if (p.projection.tooltip) attachTooltip(proj, () => p.projection.tooltip, { tapToggle: true });
        track.append(proj);
        const projText = p.projection.label || (() => {
          const rr = (hero.ledger || []).find(item => /run[- ]rate/i.test(item?.label || ''))?.value;
          return rr && rr !== '—' ? rr + ' pace' : '';
        })();
        if (projText) {
          projLbl = sp(projText, 'fo-prov fo-pace__projlabel');
          projLbl.style.left = p.projection.pct + '%';
          track.append(projLbl);
        }
      }

      const markHit = div('fo-pace__mark-hit', p.marker_tooltip ? { tabindex: '0', [AL]: p.marker_tooltip } : undefined);
      markHit.style.left = p.marker_pct + '%';
      markHit.append(div('fo-pace__mark', { [AH]: 'true' }));
      if (p.marker_tooltip) attachTooltip(markHit, () => p.marker_tooltip, { tapToggle: true });
      const markLbl = sp(p.marker_label, 'fo-prov fo-pace__marklabel'); markLbl.style.left = p.marker_pct + '%';
      if (p.marker_tooltip) attachTooltip(markLbl, () => p.marker_tooltip, { tapToggle: true });
      const bookedText = typeof p.booked_label === 'string' ? p.booked_label : '';
      const booked = bookedText ? sp(bookedText, 'fo-prov fo-pace__booked' + (p.fill_pct < 18 ? ' fo-pace__booked--start' : '')) : null;
      if (booked) booked.style.left = p.fill_pct + '%';
      const startLbl = p.start_label ? sp(p.start_label, 'fo-prov fo-pace__start') : null, endLbl = sp(p.end_label, 'fo-prov fo-pace__end');
      track.append(markHit, markLbl); if (booked) track.append(booked); if (startLbl) track.append(startLbl); track.append(endLbl);
      pace.append(track); heroCard.append(pace);

      const fitPaceLabels = () => {
        const tr = track.getBoundingClientRect?.();
        if (!tr?.width) return;
        const tw = tr.width;
        markLbl.style.left = p.marker_pct + '%'; markLbl.style.transform = '';
        if (booked) { booked.style.left = p.fill_pct + '%'; booked.style.transform = booked.style.marginLeft = ''; }
        if (startLbl) startLbl.style.visibility = ''; endLbl.style.visibility = '';
        const ml = markLbl.getBoundingClientRect();
        if (ml.width) {
          const half = ml.width / 2, nat = (p.marker_pct / 100) * tw, cx = Math.max(half, Math.min(tw - half, nat));
          if (Math.abs(cx - nat) > 0.5) markLbl.style.left = cx + 'px';
        }
        if (projLbl) {
          projLbl.style.left = p.projection.pct + '%'; projLbl.style.transform = ''; projLbl.style.visibility = '';
          const pl = projLbl.getBoundingClientRect();
          if (pl.width) {
            const half = pl.width / 2, nat = (p.projection.pct / 100) * tw, cx = Math.max(half, Math.min(tw - half, nat));
            if (Math.abs(cx - nat) > 0.5) projLbl.style.left = cx + 'px';
            const ml2 = markLbl.getBoundingClientRect(), pl2 = projLbl.getBoundingClientRect();
            if (ml2.width && !(pl2.right + 10 < ml2.left || pl2.left - 10 > ml2.right)) projLbl.style.visibility = 'hidden';
          }
        }
        if (booked) {
          const br = booked.getBoundingClientRect(), sr = startLbl?.getBoundingClientRect(), er = endLbl.getBoundingClientRect();
          const minL = sr ? sr.width + 8 : 0, maxR = tw - (er.width ? er.width + 8 : 0);
          if (br.width && (br.left < tr.left + minL || br.right > tr.left + maxR)) {
            const avail = maxR - minL;
            if (avail >= br.width) booked.style.left = Math.max(minL, Math.min(maxR - br.width, (p.fill_pct / 100) * tw - br.width)) + 'px';
            else { if (startLbl) startLbl.style.visibility = 'hidden'; booked.style.left = Math.max(0, Math.min(maxR - br.width, 0)) + 'px'; }
            booked.style.transform = 'none'; booked.style.marginLeft = '0';
          }
        }
      };
      if (typeof view?.ResizeObserver === 'function') {
        const ro = new view.ResizeObserver(fitPaceLabels); ro.observe(track); extraCleanups.push(() => ro.disconnect());
      }
      view?.requestAnimationFrame?.(fitPaceLabels);
    } else if (hero.action === 'goals') {
      const cc = div('fo-cc-field');
      cc.append(sp('can’t compute', 'fo-cc'), pEl(hero.note || 'Add goals to track attainment, pace to plan, and coverage.'));
      if (gEdit) cc.append(gEdit('Add goals →', 'fo-goals-cta'));
      heroCard.append(cc);
    }
    if (hero.provenance) heroCard.append(el('div', hero.provenance, 'fo-prov'));
    root.append(heroCard);
  } else if (data.hero && actions.legacy?.renderLegacyHero) {
    heroCard = actions.legacy.renderLegacyHero(legacyCtx, data.hero, actions);
    root.append(heroCard);
  }

  let execStrip = null;
  if (Array.isArray(data.executive_kpis) && data.executive_kpis.length) {
    const isFlatKpis = Boolean(data.executive_kpis[0]?.label_role);
    if (isFlatKpis) {
      execStrip = el('section', '', 'fo-kpis', { [AL]: 'Key metrics', 'data-count': String(data.executive_kpis.length) });
      for (const kpi of data.executive_kpis) {
        const canFocus = Boolean(kpi.metric && (data.cards[kpi.metric] || (actions.onFocusMetric && (!actions.canFocusMetric || actions.canFocusMetric(kpi.metric)))));
        const tile = canFocus ? button('', 'fo-kpi fo-kpi-btn', { 'data-kpi-id': kpi.id }) : div('fo-kpi', { 'data-kpi-id': kpi.id });
        tile.append(buildRoleLabel(kpi.label_role, kpi.label_subject));
        const valRow = div('fo-kpi__valrow');
        valRow.append(sp(kpi.value, 'fo-kpi__value' + (kpi.value_none ? ' fo-kpi__value--none' : '')));
        if (kpi.value_suffix) valRow.append(sp(kpi.value_suffix, 'fo-kpi__suffix'));
        tile.append(valRow);
        if (kpi.bar) {
          const bar = div('fo-kpi__bar', { [AH]: 'true' });
          const fillMod = kpi.bar.verdict === 'good' ? ' is-good' : kpi.bar.verdict === 'moderate' ? ' is-moderate' : kpi.bar.verdict === 'bad' ? ' is-bad' : '';
          const barFill = div('fo-kpi__bar-fill' + fillMod);
          barFill.style.width = kpi.bar.fill_pct + '%';
          const barTarget = div('fo-kpi__bar-target');
          barTarget.style.left = kpi.bar.target_pct + '%';
          bar.append(barFill, barTarget);
          tile.append(bar);
        }
        const meta = div('fo-kpi__meta');
        if (kpi.status) {
          const stBadge = foStatusBadge(kpi.status);
          stBadge.classList.add('fo-status--quiet');
          meta.append(stBadge);
        }
        if (kpi.delta_pill) {
          const dp = kpi.delta_pill, mod = dp.verdict === 'good' ? ' fo-delta--good' : dp.verdict === 'bad' ? ' fo-delta--bad' : '';
          const pill = sp('', 'fo-delta' + mod);
          pill.append(sp(dp.value), el('i', '/'), sp(dp.base));
          meta.append(pill);
        }
        if (kpi.cant_compute) meta.append(sp(kpi.cant_compute, 'fo-cc'));
        if (kpi.meta_text) meta.append(sp(kpi.meta_text));
        tile.append(meta);
        if (kpi.context) attachTooltip(tile, () => kpi.context, { tapToggle: !canFocus });
        if (canFocus) on(tile, CLK, () => (actions.onFocusMetric ? actions.onFocusMetric(kpi.metric) : focusView(kpi.metric)));
        execStrip.append(tile);
      }
    } else {
      execStrip = el('section', '', 'exec-kpi-strip', { [AL]: 'Executive KPIs', 'data-count': String(data.executive_kpis.length) });
      for (const kpi of data.executive_kpis) {
        const canFocus = Boolean(kpi.metric && data.cards[kpi.metric]), tone = kpi.tone || 'neutral';
        const item = button('', canFocus ? 'exec-kpi is-interactive' : 'exec-kpi', { 'data-kpi-id': kpi.id, 'data-tone': tone });
        item.append(sp(kpi.label, 'exec-kpi-label'));
        const valRow = div('exec-kpi-row'), detailed = Array.isArray(kpi.rows);
        valRow.append(el('strong', kpi.value, kpi.value === 'Unavailable' ? 'exec-kpi-value unavailable-value' : 'exec-kpi-value'));
        if (kpi.delta && !detailed) valRow.append(sp(kpi.delta, 'exec-kpi-delta is-' + tone));
        item.append(valRow);
        if (detailed) actions.legacy?.renderDetailedKpi?.(legacyCtx, item, kpi);
        const kpiTip = (detailed ? [kpi.detail, kpi.spark?.tooltip] : [kpi.context, kpi.detail]).filter(Boolean).join('\n');
        if (kpiTip) attachTooltip(item, () => kpiTip, { tapToggle: !canFocus });
        if (canFocus) on(item, CLK, () => focusView(kpi.metric));
        execStrip.append(item);
      }
    }
    root.append(execStrip);
  }

  let attentionStrip = null;
  if (Array.isArray(data.attention_signals) && data.attention_signals.length) {
    if (isStoryBlock) {
      attentionStrip = el('section', '', 'fo-signals', { [AL]: 'Watchouts' });
      attentionStrip.append(sp('Watchouts', 'fo-signals__lead'));
      const sigRow = div('fo-signals__list');
      for (const sig of data.attention_signals.slice(0, 3)) {
        const count = sig.records.length;
        const chip = button('', 'fo-signal is-' + sig.severity, { 'data-signal-id': sig.id });
        chip.append(
          sp('', 'fo-signal__dot', { [AH]: 'true' }),
          sp(sig.title, 'fo-signal__title'),
          sp('›', 'fo-signal__chev', { [AH]: 'true' }),
        );
        const sigTip = sig.label + ' · ' + sig.detail + '\n' + count + (count === 1 ? ' deal · Click to inspect' : ' deals · Click to inspect');
        attachTooltip(chip, () => sigTip, { tapToggle: false });
        on(chip, CLK, () => openEvidenceDrawer({
          mountAfter: attentionStrip, ariaLabel: sig.label + ' source deals', eyebrow: sig.label,
          selectedPairs: [['Signal', sig.title], ['Summary', sig.detail]],
          groups: [{ title: sig.title, records: sig.records }], recordsMap: {}, trigger: chip,
        }));
        sigRow.append(chip);
      }
      attentionStrip.append(sigRow);
    } else {
      attentionStrip = el('section', '', 'attention-strip', { [AL]: 'Attention needed' });
      const sigGrid = div('attention-grid');
      for (const sig of data.attention_signals) {
        const cardBtn = button('', 'attention-card is-' + sig.severity, { 'data-signal-id': sig.id }), count = sig.records.length;
        cardBtn.append(sp(sig.label, 'attention-pill is-' + sig.severity), el('strong', sig.title, 'attention-title'));
        const sigTip = sig.detail + '\n' + count + (count === 1 ? ' deal · Click to inspect' : ' deals · Click to inspect');
        attachTooltip(cardBtn, () => sigTip, { tapToggle: false });
        on(cardBtn, CLK, () => openEvidenceDrawer({
          mountAfter: attentionStrip, ariaLabel: sig.label + ' source deals', eyebrow: sig.label,
          selectedPairs: [['Signal', sig.title], ['Summary', sig.detail]],
          groups: [{ title: sig.title, records: sig.records }], recordsMap: {}, trigger: cardBtn,
        }));
        sigGrid.append(cardBtn);
      }
      attentionStrip.append(sigGrid);
    }
    root.append(attentionStrip);
  }

  let recStrip = null;
  if (data.is_owner !== false && typeof actions.sendMessage === 'function'
      && Array.isArray(data.recommended_views) && data.recommended_views.length) {
    const recTone = { forecast_risk: 'risk', deal_rescue: 'risk', next_quarter_cliff: 'watch', operating_leverage: 'good', strategic_shift: 'shift' };
    const tr = v => v?.trim() || '';
    recStrip = el('section', '', 'fo-recs', { [AL]: 'Outlook and levers' });
    const recHead = div('fo-recs__bar');
    recHead.append(sp('Outlook & levers', 'fo-recs__lead'));
    if (data.header?.sample_goals) recHead.append(sp('· Sample goals', 'fo-recs__note'));
    const recRow = div('fo-recs__list');
    for (const rec of data.recommended_views.slice(0, 3)) {
      const tone = recTone[rec.category] || '';
      const btn = button('', 'fo-rec' + (tone ? ' is-' + tone : ''), { 'data-rec-id': rec.id });
      if (rec.category) btn.setAttribute('data-category', rec.category);
      const rawCta = tr(rec.cta_label) || 'Model levers';
      const ctaLabel = rawCta.endsWith('↗') ? rawCta : rawCta + ' ↗';
      const act = sp(ctaLabel, 'fo-rec__act');
      btn.append(sp('', 'fo-rec__dot', { [AH]: 'true' }), sp(tr(rec.outlook) || rec.title, 'fo-rec__title'));
      const lever = tr(rec.lever) || tr(rec.why_now);
      if (lever) {
        const sub = sp('', 'fo-rec__lever');
        sub.append(sp('→', 'fo-rec__arr', { [AH]: 'true' }), string(lever));
        btn.append(sub);
      }
      btn.append(act);
      const driver = tr(rec.driver), tipHead = [tr(rec.eyebrow), tr(rec.impact_label)].filter(Boolean).join(' · ');
      attachTooltip(btn, () => (tipHead ? tipHead + '\n' : '') + (driver ? 'Driver: ' + driver : rec.why_now) + '\nClick to build this decision view', { tapToggle: false });
      on(btn, CLK, () => dispatchChatPrompt({
        doc: document, sendMessage: actions.sendMessage, prompt: rec.prompt, triggerBtn: btn, labelEl: act,
        busyLabel: 'Sending…', origLabel: ctaLabel, sentLabel: 'Sent ✓', lockOnSent: true,
        copyHost: recStrip, announce, sentNotice: 'Requested view: ' + rec.title,
        copiedNotice: 'Prompt copied — paste in Claude chat to build ' + rec.title + '.',
        errNotice: 'Could not send prompt. Ask Claude to build ' + rec.title + '.',
        onTimer: tid => extraCleanups.push(() => clearTimeout(tid)),
      }));
      recRow.append(btn);
    }
    recStrip.append(recHead, recRow);
    root.append(recStrip);
  }

  let toolbarVisible = true;
  const observer = view?.IntersectionObserver ? new view.IntersectionObserver(entries => {
    toolbarVisible = entries[0].isIntersecting;
  }) : null;
  if (!actions.singleCard) observer?.observe(toolbar);
  const resizeTooltip = () => {
    for (const tip of root.querySelectorAll('.tooltip')) { tip.style.left = ''; tip.style.top = ''; tip.style.width = ''; }
    hideTooltips(); focusedTooltip?.();
    more?.place();
    activePopoverReposition?.();
  };
  const onOutsideClick = event => {
    const target = event.target;
    if (activePopoverClose && !target?.closest?.('.info-wrap')) closePopovers();
    if (more && !target?.closest?.('.more-wrap') && !more.menu.hidden) more.close();
    if (pinnedUiTipTrigger && target !== pinnedUiTipTrigger && !pinnedUiTipTrigger.contains?.(target)) hideUiTip();
    if (activeTouchMark && target !== activeTouchMark) hideTooltips();
  };
  document.addEventListener?.(CLK, onOutsideClick);
  const motion = view?.matchMedia?.('(prefers-reduced-motion: reduce)');
  motion?.addEventListener?.('change', motionChange);
  view?.addEventListener?.('scroll', resizeTooltip, true);
  view?.addEventListener?.('resize', resizeTooltip);
  cleanups.set(root, () => {
    closePopovers();
    closeActiveDrawer();
    for (const fn of extraCleanups) fn();
    observer?.disconnect();
    document.removeEventListener?.(CLK, onOutsideClick);
    view?.removeEventListener?.('scroll', resizeTooltip, true);
    view?.removeEventListener?.('resize', resizeTooltip);
    motion?.removeEventListener?.('change', motionChange);
  });

  const { before: overviewBefore, after: overviewAfter } = actions.legacy?.renderOverviewSections
    ? actions.legacy.renderOverviewSections(legacyCtx, data.overview_sections)
    : { before: [], after: [] };
  if (overviewBefore.length) root.append(...overviewBefore);

  const hasCovSlot = actions.hasCoverageCard || (data.template?.slots || []).some(s => s?.metric === 'coverage' && data.cards?.[s.metric]);
  let q1Callout = null;
  if (gEdit && data.goals_entry_points?.missing_q1_goal && !hasCovSlot) {
    const anchor = actions.singleCard ? heroCard : (execStrip || heroCard);
    if (anchor) { q1Callout = mkQ1(); anchor.after(q1Callout); }
  }

  const hideOverview = (hidden) => {
    for (const node of [execStrip, q1Callout, attentionStrip, recStrip, heroCard, ...overviewBefore, ...overviewAfter]) if (node) node.hidden = hidden;
  };
  const states = [];
  function focusView(metric) {
    currentFocusMetric = metric || null;
    if (fullViewActive) { fullViewActive = false; fullViewHost.hidden = true; fullViewHost.replaceChildren(); }
    grid.hidden = false;
    const align = !toolbarVisible || toolbar.getBoundingClientRect?.().top < 0;
    hideTooltips(); closePopovers(); closeDetails(false);
    for (const s of states) {
      s.section.hidden = !!metric && s.metric !== metric;
      s.nav.setAttribute(AP, String(s.metric === metric));
      s.focus.textContent = s.metric === metric ? '← Overview' : 'Explore ↗';
      s.focus.setAttribute(AL, s.metric === metric ? 'Back to overview' : 'Explore ' + s.card.title);
    }
    hideOverview(!!metric);
    if (align) scrollTo(toolbar, 'start');
    reveal(grid);
    overview.setAttribute(AP, String(!metric));
    root.classList.toggle('is-focused', !!metric);
    announce.textContent = metric ? ('Exploring ' + data.cards[metric].title + '. Same saved run and metric definitions.') : 'Showing the complete dashboard.';
  }

  closeFullView = (restoreFocus = true) => {
    if (!fullViewActive) return;
    fullViewActive = false; fullViewHost.hidden = true; fullViewHost.replaceChildren();
    focusView(currentFocusMetric);
    if (restoreFocus) safeFocus(fullViewRestoreFocus, { preventScroll: true });
    fullViewRestoreFocus = null;
  };

  openFullView = (spec) => {
    hideTooltips(); closePopovers(); closeActiveDrawer(); closeDetails(false);
    fullViewRestoreFocus = document.activeElement; fullViewActive = true;
    hideOverview(true); grid.hidden = true; fullViewHost.hidden = false;
    mountFullListView({ document, host: fullViewHost, spec, openLink: actions.openLink, onBack: () => closeFullView(true), announce });
    scrollTo(toolbar, 'start');
  };

  on(overview, CLK, () => focusView(null));
  on(reset, CLK, () => {
    closePopovers(); closeActiveDrawer();
    if (fullViewActive) closeFullView(false);
    storyDrillCtrl?.reset();
    for (const ctrl of bridgeCtrls) ctrl.reset();
    refreshError.hidden = true; refreshError.textContent = '';
    for (const state of states) state.reset();
    focusView(null); announce.textContent = 'View reset. The saved data has not changed.';
  });

  function resolvePopoverMeta(card, choice, activeCharts) {
    if (choice?.meta) return choice.meta;
    const caveats = [], push = t => { const s = typeof t === 'string' && t.trim(); if (s && !caveats.includes(s)) caveats.push(s); };
    if (card.meta) {
      for (const x of [...(card.meta.caveats || []), choice?.quality, ...(choice?.notes || [])]) push(x);
      return { ...card.meta, caveats };
    }
    const fh = choice?.full_headline, ch = choice?.headline;
    if (fh && fh !== ch) push(fh); else if (card.full_headline && card.full_headline !== card.headline) push(card.full_headline);
    for (const x of [...((choice?.notes !== undefined ? choice.notes : card.notes) || []), choice?.quality, ...(card.quality || []), ...(activeCharts || []).map(c => c.note), ...(card.details || [])]) push(x);
    const hdr = data.header || {};
    return {
      source: hdr.source || (card.source_basis === 'reconstructed' ? 'HubSpot · reconstructed from history' : 'HubSpot · read-only'),
      as_of: [hdr.as_of, hdr.updated].filter(Boolean).join(' · '),
      pipeline: [hdr.pipeline, card.period_label].filter(Boolean).join(' · '),
      n: '', lineage: card.footer || '', caveats,
    };
  }

  for (const slot of data.template.slots) {
    const card = data.cards[slot.metric], rowsById = new Map(card.table.rows.map(r => [r.id, r]));
    const hasBridge = Boolean(card.bridge && slot.display !== 'table');
    const hasCoverageLedger = Boolean(card.coverage_ledger && card.state !== 'no_goals' && card.chart_state === 'ready' && slot.display !== 'table');
    const hasWinLenses = Boolean(slot.metric === 'where_we_win' && slot.display !== 'table' && card.explorer?.choices?.some(c => c.lenses?.length));
    const section = el('section', '', 'pulse-card', { 'data-metric': slot.metric, 'data-state': card.state });
    const navButton = button(card.title, 'view-button', { [AP]: 'false', 'data-nav-metric': slot.metric });
    on(navButton, CLK, () => focusView(slot.metric)); nav.append(navButton);

    const heading = div('section-top card-heading');
    let bridgeCrumbs = null, bridgeSeg = null, lensSeg = null, unitSeg = null, activeLensId = card.default_lens || 'momentum', activeChoice = null;
    const lensBtns = [], unitByLens = {};
    if (hasBridge) heading.append(bridgeCrumbs = el('nav', '', 'fo-label fo-crumbs', { [AL]: 'Pipeline movement path' }));
    else if (card.label_role) heading.append(buildRoleLabel(card.label_role, card.label_subject || ''));
    else { const lbl = div('card-labels'); lbl.append(pEl(card.title, 'card-label')); heading.append(lbl); }

    const topRight = div('section-top__right');
    if (hasBridge) topRight.append(bridgeSeg = div('fo-seg', { role: 'radiogroup', [AL]: 'Timeframe' }));
    else if (hasWinLenses) topRight.append(lensSeg = div('fo-seg fo-win-seg', { role: 'radiogroup', [AL]: 'Analyst lens' }));
    const focus = button('Explore ↗', 'focus-button', { [AL]: 'Explore ' + card.title });
    on(focus, CLK, () => focusView(navButton.getAttribute(AP) === 'true' ? null : slot.metric));
    if (!actions.singleCard) topRight.append(focus);
    heading.append(topRight); section.append(heading);

    const headlineRow = div('headline-row'), headline = el('h2', card.headline);
    const infoWrap = div('info-wrap'), popoverId = 'info-popover-' + slot.metric;
    const infoBtn = button('ⓘ', 'info-trigger', { [AL]: 'About ' + card.title, [AE]: 'false', 'aria-haspopup': 'dialog', 'aria-controls': popoverId });
    const popover = div('info-popover', { id: popoverId, role: 'dialog', [AL]: 'About ' + card.title }); popover.hidden = true;
    let popoverPinned = false, suppressFocusOpen = false, infoPtrType = '';
    const closeThisPopover = (restore = false) => {
      popover.hidden = true; popover.style.left = popover.style.right = popover.style.maxWidth = '';
      popoverPinned = false; infoBtn.setAttribute(AE, 'false');
      if (activePopoverClose === closeThisPopover) { activePopoverClose = null; activePopoverReposition = null; }
      if (restore) { suppressFocusOpen = true; safeFocus(infoBtn, { preventScroll: true }); suppressFocusOpen = false; }
    };
    const openThisPopover = (pin = false) => {
      hideTooltips();
      if (activePopoverClose && activePopoverClose !== closeThisPopover) activePopoverClose();
      popover.hidden = false;
      const align = () => positionPopover(infoBtn, popover, { preferAlign: 'right' });
      align();
      if (pin) popoverPinned = true;
      infoBtn.setAttribute(AE, 'true');
      activePopoverClose = closeThisPopover;
      activePopoverReposition = align;
    };
    on(infoBtn, 'pointerdown', e => { infoPtrType = e.pointerType || ''; });
    on(infoWrap, 'mouseenter', () => { if (infoPtrType !== 'touch') openThisPopover(false); });
    on(infoWrap, 'mouseleave', () => { if (!popoverPinned && document.activeElement !== infoBtn) closeThisPopover(); });
    on(infoBtn, 'focus', () => { if (!suppressFocusOpen) openThisPopover(false); });
    on(infoBtn, 'blur', () => { if (!popoverPinned) closeThisPopover(); });
    on(infoBtn, CLK, e => { e.stopPropagation(); popoverPinned && !popover.hidden ? closeThisPopover() : openThisPopover(true); });
    const fillPopover = (meta) => {
      popover.replaceChildren();
      const dl = el('dl', '', 'info-dl');
      for (const [k, v] of [['Source', meta.source], ['As of', meta.as_of], ['Pipeline', meta.pipeline], ['Sample', meta.n]]) if (v) dl.append(el('dt', k), el('dd', v));
      if (dl.childElementCount) popover.append(dl);
      if (meta.caveats?.length) { const ul = el('ul', '', 'info-caveats'); for (const x of meta.caveats) ul.append(el('li', x)); popover.append(ul); }
      if (meta.lineage) popover.append(pEl(meta.lineage, 'info-lineage'));
    };
    infoWrap.append(infoBtn, popover); headlineRow.append(headline, infoWrap); section.append(headlineRow);

    const supportLine = pEl(card.support || '', 'fo-support'); supportLine.hidden = !card.support;
    const callout = pEl('', 'card-callout'); callout.hidden = true;
    section.append(supportLine, callout);

    const stats = div(slot.metric === 'coverage' || slot.metric === 'pipeline_movement' ? 'kpi-strip' : 'metric-stats');
    const suppressInlineStats = hasBridge || hasCoverageLedger || Boolean(card.label_role);
    const fillStats = (items) => {
      stats.replaceChildren();
      if (suppressInlineStats) return void (stats.hidden = true);
      for (const st of items || []) {
        const chip = button('', 'kpi-chip metric-stat' + (st.value === 'Unavailable' || st.value === '—' ? ' unavailable-value' : ''));
        chip.append(sp(st.label, 'stat-label'), el('strong', st.value, 'stat-value'));
        const tip = st.tooltip || [st.context, st.detail].filter(Boolean).join('\n');
        if (tip) { chip.setAttribute(AL, st.label + ' ' + st.value + ' — ' + tip.replace(/\n/g, ' · ')); attachTooltip(chip, () => tip, { tapToggle: true }); }
        stats.append(chip);
      }
      stats.hidden = !stats.childElementCount;
    };
    fillStats(card.stats);
    if (!suppressInlineStats && (stats.childElementCount || card.explorer?.choices?.some(c => c.stats?.length))) section.append(stats);

    const chartBar = div('chart-bar'), barLeft = div('chart-bar-left'), toggles = [];
    let selector;
    if (card.explorer && !hasBridge) {
      if (card.explorer.control === 'toggle') {
        if (card.explorer.choices.length > 1) {
          const toggle = div('alignment-toggle', { role: 'group', [AL]: card.explorer.label || 'View options' });
          for (const choice of card.explorer.choices) {
            const opt = button(choice.label, '', { [AP]: String(choice.id === card.explorer.default) });
            const tip = choice.tooltip || choice.scope || '';
            if (tip) attachTooltip(opt, () => tip, { tapToggle: false });
            on(opt, CLK, () => {
              choose(choice);
              for (const x of toggles) x.button.setAttribute(AP, String(x.id === choice.id));
              announce.textContent = card.title + ': ' + choice.label + '. Server-computed view and headline selected.';
            });
            toggles.push({ id: choice.id, button: opt }); toggle.append(opt);
          }
          barLeft.append(toggle);
        }
      } else {
        const wrap = div('breakdown-control');
        selector = el('select', '', '', { [AL]: card.title + ': ' + card.explorer.label });
        for (const c of card.explorer.choices) { const o = el('option', c.label); o.value = c.id; o.selected = c.id === card.explorer.default; selector.append(o); }
        wrap.append(selector); barLeft.append(wrap);
      }
    }
    if (hasWinLenses) {
      unitSeg = div('fo-seg fo-unit-seg', { role: 'radiogroup', [AL]: 'Measure by' });
      unitSeg.hidden = true;
      barLeft.append(unitSeg);
    }
    let currentDealsTooltip = card.table_label || '';
    const dealsBtn = button('Table', 'deals-toggle', { [AE]: 'false' });
    dealsBtn.hidden = slot.display !== 'both' || hasBridge || hasCoverageLedger;
    attachTooltip(dealsBtn, () => currentDealsTooltip, { tapToggle: false });
    if (barLeft.childElementCount > 0) {
      chartBar.append(barLeft, dealsBtn);
      if (!hasBridge) section.append(chartBar);
    } else if (!dealsBtn.hidden) {
      topRight.append(dealsBtn);
    }

    const showDetails = (row, trigger) => openEvidenceDrawer({
      mountAfter: section, ariaLabel: card.title + ' source deals', eyebrow: card.title,
      selectedPairs: card.table.columns.map(col => [col.label, row.cells[col.key].display]),
      groups: row.evidence || [], recordsMap: card.records || {}, trigger,
    });
    const sectionProv = (card.provenance || hasBridge || hasWinLenses)
      ? el('p', card.provenance || '', 'fo-prov section-prov')
      : null;
    if (sectionProv) sectionProv.hidden = !card.provenance;

    if (card.state === 'no_goals' && (card.empty_heading || card.empty)) {
      const box = el('div', '', 'goals-empty-card fo-cc-field');
      box.append(el('span', 'can’t compute', 'fo-cc'), el('h3', card.empty_heading && card.empty_heading !== card.headline ? card.empty_heading : 'Set goals with set_goals or goals.yaml to unlock quota coverage', 'empty-heading'));
      if (card.empty) box.append(el('p', card.empty, 'empty-state'));
      if (gEdit) box.append(gEdit('Add goals →', 'fo-goals-cta'));
      section.append(box);
    } else if (!hasBridge && card.chart_state === 'syncing' && !card.charts.length) {
      const box = el('div', '', 'fo-syncing-field', { role: 'status', 'aria-live': 'polite' });
      const lbl = el('span', '', 'fo-syncing-label');
      lbl.append(el('span', '', 'fo-syncing-dot', { [AH]: 'true' }), el('span', 'Building pipeline history…'));
      box.append(lbl, el('p', card.empty || card.support || 'Deal property history is finishing its initial backfill. Refresh shortly for the full bridge.'));
      section.append(box);
    } else if (!hasBridge && card.chart_state === 'cant_compute' && !card.charts.length) {
      const box = el('div', '', 'fo-cc-field');
      box.append(el('span', 'can’t compute', 'fo-cc'), el('p', card.empty || card.support || 'This metric cannot be computed from current history.'));
      section.append(box);
    } else if (!hasBridge && card.chart_state === 'empty' && !card.charts.length) {
      section.append(el('div', card.empty || 'No data in this window.', 'fo-empty'));
    } else {
      if (card.empty_heading) section.append(el('h3', card.empty_heading, 'empty-heading'));
      if (card.empty) section.append(el('p', card.empty, 'empty-state'));
    }

    if (hasBridge) {
      const bridgeHost = el('div', '', 'bridge-host');
      section.append(bridgeHost);
      const loadCustomRange = typeof actions.loadMovementRange === 'function'
        ? async (req) => {
            const res = await actions.loadMovementRange(req);
            if (!res || typeof res !== 'object' || !res.window || !['ready', 'zero', 'cant_compute', 'syncing'].includes(res.window.state) || !Array.isArray(res.window.buckets)) {
              throw new Error('Invalid custom movement range response.');
            }
            return res;
          }
        : undefined;
      bridgeCtrls.push(mountPipelineBridge({
        document, view, host: bridgeHost, bridgeData: card.bridge, defaultWindow: card.explorer?.default || 'week',
        headlineEl: headline, supportEl: supportLine, provEl: sectionProv, crumbsEl: bridgeCrumbs, windowSegEl: bridgeSeg,
        openLink: actions.openLink, openFullView: (spec) => openFullView(spec), announce,
        attachTooltip,
        movementBounds: card.movement_bounds,
        loadCustomRange,
        onOpenChange: (isOpen) => { section.classList.toggle('has-open-drill', isOpen); },
        onWindowChange: (winKey) => {
          const matchChoice = card.explorer?.choices?.find(c => c.id === winKey);
          if (matchChoice) {
            const ct = matchChoice.callout !== undefined ? matchChoice.callout : (card.callout || '');
            callout.textContent = string(ct); callout.hidden = !ct;
            fillPopover(resolvePopoverMeta(card, matchChoice, []));
          }
        },
        onCustomLoaded: (res) => {
          const ct = typeof res?.callout === 'string' ? res.callout : '';
          callout.textContent = ct; callout.hidden = !ct;
          if (res?.meta) fillPopover(res.meta);
        },
        rootLabel: card.custom_title,
        customSupport: card.custom_support,
        initialDrill,
      }));
    }

    if (hasCoverageLedger) {
      const ledgerWrap = div('table-scroll'), covTable = el('table', '', 'fo-table fo-coverage-table');
      const covHead = el('thead'), headRow = el('tr'), covBody = el('tbody');
      for (const [colLbl, isNum] of [['rep', 0], ['open pipeline', 1], ['left to close', 1], ['coverage', 1], [card.coverage_ledger.compare_label, 1], ['status', 0]]) {
        headRow.append(el('th', colLbl, isNum ? 'n' : '', { scope: 'col' }));
      }
      covHead.append(headRow);
      for (const r of card.coverage_ledger.rows) {
        const tr = el('tr', '', r.is_team ? 'fo-total is-team' : ''), nameTd = el('td'), boundRow = rowsById.get(r.row_id);
        if (boundRow?.evidence?.length) {
          const rbtn = button(r.name, 'row-button', { [AL]: 'Source deals for ' + r.name });
          on(rbtn, CLK, () => showDetails(boundRow, rbtn)); nameTd.append(rbtn);
        } else nameTd.textContent = r.name;
        const deltaTd = el('td', '', 'n'), statusTd = el('td');
        deltaTd.append(r.delta_disp ? sp(r.delta_disp, 'fo-delta fo-delta--bare' + (r.delta_material && r.delta_verdict ? ' t-' + r.delta_verdict : '')) : sp('can’t compute', 'fo-cc'));
        if (r.status_label) statusTd.append(sp(r.status_label, 'fo-status fo-status--' + (r.verdict || 'good')));
        else { const cc = sp('can’t compute', 'fo-cc'); if (r.reason) { cc.tabIndex = 0; attachTooltip(cc, () => r.reason, { tapToggle: true }); } statusTd.append(cc); }
        tr.append(nameTd, el('td', r.open_disp, 'n'), el('td', r.remaining_disp, 'n'), el('td', r.coverage_disp, 'n'), deltaTd, statusTd);
        covBody.append(tr);
      }
      covTable.append(covHead, covBody); ledgerWrap.append(covTable); section.append(ledgerWrap);
    }

    const charts = div('charts');
    const drawCharts = (items) => {
      const isPaired = items.length === 2;
      charts.replaceChildren();
      charts.classList.toggle('paired-charts', isPaired);
      charts.classList.toggle('is-layout-stacked', isPaired && slot.layout === 'stacked');
      charts.classList.toggle('is-layout-side-by-side', isPaired && slot.layout === 'side_by_side');
      charts.hidden = slot.display === 'table' || hasBridge || hasCoverageLedger || !items.length;
      if (charts.hidden) return;
      for (const chart of items) {
        const figure = el('figure');
        if (chart.title && (items.length > 1 || !card.label_role)) {
          const title = div('chart-heading'); title.append(el('h3', chart.title));
          if (chart.period) title.append(sp(chart.period, 'chart-period')); figure.append(title);
        }
        if (chart.value && (!card.label_role || items.length > 1)) {
          const stat = div(chart.value === 'Unavailable' ? 'chart-stat unavailable-value' : 'chart-stat');
          stat.append(el('strong', chart.value)); if (chart.comparison) stat.append(sp(chart.comparison)); figure.append(stat);
        }
        if (chart.empty) { figure.append(pEl(chart.empty, 'chart-empty')); charts.append(figure); continue; }
        const tooltip = pEl('', 'tooltip', { role: 'tooltip', [AH]: 'true' });
        const drawSvg = (layout, className) => {
          if (layout.hatch) ensureHatchDefs();
          const svgCls = [layout.svg_class, className].filter(Boolean).join(' ');
          const svg = svgEl('svg', { viewBox: `0 0 ${layout.width} ${layout.height}`, ...(svgCls ? { class: svgCls } : {}), role: 'group', [AL]: card.title });
          const interactive = [], hiddenSeries = new Set(), seriesMarks = new Map(), legendMarks = new Map();
          const track = (map, key, node) => { if (key) (map.get(key) || map.set(key, []).get(key)).push(node); };
          const toggleSeriesById = (id, label, triggerEl) => {
            const hidden = !hiddenSeries.has(id);
            if (hidden) hiddenSeries.add(id); else hiddenSeries.delete(id);
            triggerEl?.setAttribute(AP, String(!hidden));
            for (const n of seriesMarks.get(id) || []) n.classList.toggle('is-series-hidden', hidden);
            for (const n of legendMarks.get(id) || []) n.classList.toggle('is-legend-hidden', hidden);
            announce.textContent = label + (hidden ? ' hidden.' : ' shown.');
          };
          if (layout.legend_items?.length) {
            const bar = div('fo-legend-bar', { role: 'group', [AL]: 'Chart series' });
            for (const item of layout.legend_items) {
              const lbtn = button('', 'fo-legend-btn', { [AP]: 'true', 'data-legend-series': item.series });
              const sw = svgEl('svg', { viewBox: '0 0 18 8', [AH]: 'true', class: 'fo-chart' });
              const cls = item.kind === 'current' ? 's' : item.kind === 'compare' ? 's-compare' : item.kind === 'compare2' ? 's-compare2' : 'goal';
              sw.append(svgEl('line', { x1: 0, x2: 18, y1: 4, y2: 4, class: cls }));
              lbtn.append(sw, sp(item.label)); on(lbtn, CLK, () => toggleSeriesById(item.series, item.label, lbtn)); bar.append(lbtn);
            }
            figure.append(bar);
          }
          for (const shape of layout.shapes) {
            const mark = chartMark(shape);
            track(seriesMarks, shape.series, mark);
            if (shape.legend && !shape.toggle_series) track(legendMarks, shape.legend, mark);
            let highlight, anchor = mark;
            if (shape.interaction) {
              mark.setAttribute('class', 'hit-target ' + shape.interaction + '-target');
              highlight = svgEl('g', { class: `chart-highlight ${shape.interaction}-highlight`, [AH]: 'true' });
              for (const item of shape.highlight) { const hMark = chartMark(item); track(seriesMarks, item.series, hMark); highlight.append(hMark); }
              if (shape.interaction === 'row' || shape.interaction === 'column') svg.prepend(highlight); else svg.append(highlight);
              if (shape.anchor) { anchor = chartMark({ kind: 'rect', attrs: shape.anchor }); anchor.setAttribute('class', 'tooltip-anchor'); svg.append(anchor); }
            }
            if (shape.toggle_series) {
              const id = shape.toggle_series, label = shape.toggle_label || id;
              for (const [k, v] of [['class', 'hit-target legend-toggle'], ['role', 'button'], ['tabindex', 0], [AP, 'true'], [AL, 'Toggle ' + label]]) mark.setAttribute(k, String(v));
              on(mark, CLK, e => { e.stopPropagation(); toggleSeriesById(id, label, mark); });
              on(mark, 'keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleSeriesById(id, label, mark); } });
            }
            if (shape.tooltip) {
              mark.setAttribute('tabindex', '0'); mark.setAttribute(AL, shape.tooltip);
              let markPtrType = '';
              on(mark, 'pointerdown', e => { markPtrType = e.pointerType || ''; });
              const show = () => {
                if (!mark.isConnected) { focusedTooltip = undefined; return; }
                hideUiTip();
                if (visibleTooltip !== tooltip) visibleTooltip?.classList.remove('is-visible');
                activeHighlight?.classList.remove('is-active');
                setTooltipLines(tooltip, shape.tooltip);
                if (!placeTooltip(tooltip, figure, anchor, shape.interaction === 'row' || shape.interaction === 'scrub' || shape.interaction === 'column', 360)) return hideTooltips();
                visibleTooltip = tooltip; activeHighlight = highlight;
                tooltip.classList.add('is-visible'); highlight?.classList.add('is-active');
              };
              const hide = () => { tooltip.classList.remove('is-visible'); highlight?.classList.remove('is-active'); if (activeTouchMark === mark) activeTouchMark = null; };
              on(mark, 'mouseenter', () => { if (markPtrType !== 'touch') show(); });
              on(mark, 'focus', () => { focusedTooltip = show; show(); });
              on(mark, 'mouseleave', () => { if (document.activeElement !== mark && activeTouchMark !== mark) hide(); });
              on(mark, 'blur', () => { focusedTooltip = undefined; if (activeTouchMark !== mark) hide(); });
              const row = rowsById.get(shape.row);
              if (row) {
                mark.setAttribute('role', 'button');
                on(mark, CLK, e => {
                  if (markPtrType === 'touch') {
                    e.stopPropagation();
                    if (activeTouchMark !== mark) { show(); activeTouchMark = mark; return; }
                    activeTouchMark = null;
                  }
                  showDetails(row, mark);
                });
                on(mark, 'keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); showDetails(row, mark); } });
              } else {
                on(mark, CLK, e => { e.stopPropagation(); if (activeTouchMark === mark) hide(); else { show(); activeTouchMark = mark; } });
              }
            }
            if (shape.interaction || shape.toggle_series) interactive.push(mark); else svg.append(mark);
          }
          svg.append(...interactive); figure.append(svg);
        };
        drawSvg(chart, chart.narrow ? 'chart-wide' : '');
        if (chart.narrow) drawSvg(chart.narrow, 'chart-narrow');
        figure.append(tooltip); charts.append(figure);
      }
    };
    if (slot.display !== 'table') section.append(charts);
    const winLedgerHost = div('fo-win-ledger');
    winLedgerHost.hidden = true;
    if (hasWinLenses) section.append(winLedgerHost);

    function drawWinScorecard(scorecard, choiceLabel) {
      winLedgerHost.replaceChildren();
      winLedgerHost.hidden = slot.display === 'table' || !scorecard?.rows?.length;
      if (winLedgerHost.hidden) return;
      const scWrap = div('table-scroll'), scTable = el('table', '', 'fo-table fo-scorecard-table');
      const scHead = el('thead'), scHr = el('tr'), scBody = el('tbody');
      for (const col of scorecard.columns) scHr.append(el('th', col.label, col.numeric ? 'n' : '', { scope: 'col' }));
      scHead.append(scHr);
      for (const r of scorecard.rows) {
        const rowEl = el('tr', '', r.is_total ? 'fo-total is-team' : ''), nameTd = el('td');
        const boundRow = r.row_id ? rowsById.get(r.row_id) : null;
        const openIds = Array.isArray(r.open_ids) ? r.open_ids : [];
        const hasOpen = openIds.length > 0, hasClosed = Boolean(boundRow?.evidence?.length);
        if (!r.is_total && (hasOpen || hasClosed)) {
          const rbtn = button(r.name, 'row-button', { [AL]: 'Source deals for ' + r.name });
          on(rbtn, CLK, () => {
            const groups = [];
            if (hasOpen) groups.push({ title: 'Current open pipeline · ' + openIds.length + (openIds.length === 1 ? ' deal' : ' deals'), record_ids: openIds });
            if (hasClosed) groups.push(...boundRow.evidence);
            const pairs = [[choiceLabel || card.title, r.name]];
            scorecard.columns.slice(1).forEach((c, idx) => {
              const cell = r.cells[idx];
              const tx = [cell?.text, cell?.sub].filter(Boolean).join(' ');
              if (tx) pairs.push([c.label, tx]);
            });
            openEvidenceDrawer({ mountAfter: section, ariaLabel: card.title + ' source deals', eyebrow: card.title, selectedPairs: pairs, groups, recordsMap: card.records || {}, trigger: rbtn });
          });
          nameTd.append(rbtn);
        } else nameTd.textContent = string(r.name);
        rowEl.append(nameTd);
        scorecard.columns.slice(1).forEach((col, idx) => {
          const c = r.cells[idx], td = el('td', '', col.numeric ? 'n' : '');
          if (c.kind === 'cc') td.append(sp(c.text, 'fo-cc'));
          else if (c.kind === 'delta') td.append(sp(c.text, 'fo-delta fo-delta--bare' + (c.verdict ? ' t-' + c.verdict : '')));
          else if (c.kind === 'status') td.append(sp(c.text, 'fo-status fo-status--' + (c.verdict || 'good')));
          else if (c.kind === 'spark' && c.points) {
            const spSvg = svgEl('svg', { viewBox: '0 0 48 16', class: 'fo-chart fo-spark', [AH]: 'true' });
            spSvg.append(svgEl('polyline', { points: c.points, class: 's' + (c.verdict === 'good' ? ' is-good' : c.verdict === 'bad' ? ' is-bad' : '') }));
            td.append(spSvg);
          } else {
            td.textContent = string(c.text);
            if (c.sub) td.append(sp(' ' + string(c.sub), 'fo-cell-sub'));
          }
          if (c.tooltip) { td.tabIndex = 0; attachTooltip(td, () => c.tooltip, { tapToggle: true }); }
          rowEl.append(td);
        });
        scBody.append(rowEl);
      }
      scTable.append(scHead, scBody); scWrap.append(scTable); winLedgerHost.append(scWrap);
      if (scorecard.note) winLedgerHost.append(pEl(scorecard.note, 'fo-prov fo-scorecard-note'));
    }

    let tableRows = [...card.table.rows], searchTerm = '', sortKey, ascending = true;
    const headings = [], disclosure = el('details', '', 'data-table');
    disclosure.open = slot.display === 'table'; disclosure.hidden = slot.display !== 'table';
    const tableSummary = el('summary', card.table_label, 'sr-only'), tableHeadBar = div('deals-panel-head');
    const tableTitle = sp(card.table_label, 'deals-panel-title'), tableClose = button('Close', 'deals-close');
    tableHeadBar.append(tableTitle, tableClose);
    disclosure.append(tableSummary);
    if (slot.display === 'both') disclosure.append(tableHeadBar);
    const tableSearch = el('input', '', 'table-search', { [AL]: 'Search ' + card.title + ' rows' });
    tableSearch.type = 'search'; tableSearch.placeholder = 'Find a row…';
    const wrapper = div('table-scroll'), table = el('table'), caption = el('caption', 'Select a row to inspect source deals.');
    const thead = el('thead'), tr = el('tr'), tbody = el('tbody'), noRows = pEl('No rows match this search.', 'search-empty');
    noRows.hidden = true;
    let tablePopulated = false;
    function fillTable() {
      tbody.replaceChildren();
      if (!disclosure.open) return void (tablePopulated = false);
      tablePopulated = true;
      for (const row of tableRows) {
        if (!card.table.columns.some(c => row.cells[c.key].display.toLowerCase().includes(searchTerm))) continue;
        const rowEl = el('tr');
        for (const [i, col] of card.table.columns.entries()) {
          const td = el('td');
          if (i === 0) {
            const disp = row.cells[col.key].display;
            const show = button(disp, 'row-button', { [AL]: 'Source deals for ' + disp + (row.cells.value ? ' · ' + row.cells.value.display : '') });
            on(show, CLK, () => showDetails(row, show)); td.append(show);
          } else td.textContent = string(row.cells[col.key].display);
          rowEl.append(td);
        }
        tbody.append(rowEl);
      }
      noRows.hidden = !!tbody.childElementCount;
    }
    const setDealsOpen = (isOpen) => {
      disclosure.open = isOpen; disclosure.hidden = slot.display === 'table' ? false : !isOpen;
      dealsBtn.setAttribute(AE, String(isOpen));
      if (isOpen ? !tablePopulated : true) fillTable();
    };
    on(dealsBtn, CLK, () => { hideUiTip(); setDealsOpen(!disclosure.open); if (disclosure.open) reveal(disclosure); });
    on(tableClose, CLK, () => { setDealsOpen(false); safeFocus(dealsBtn, { preventScroll: true }); });
    on(disclosure, 'toggle', () => {
      if (slot.display !== 'table') disclosure.hidden = !disclosure.open;
      dealsBtn.setAttribute(AE, String(disclosure.open));
      if (disclosure.open && !tablePopulated) fillTable();
    });
    on(tableSearch, 'input', () => { searchTerm = tableSearch.value.trim().toLowerCase(); fillTable(); });
    for (const col of card.table.columns) {
      const th = el('th', '', '', { 'aria-sort': 'none', scope: 'col' }), sort = button(col.label, '', { [AL]: col.label });
      on(sort, CLK, () => {
        ascending = sortKey === col.key ? !ascending : true; sortKey = col.key;
        tableRows.sort((a, b) => {
          const l = a.cells[sortKey].value, r = b.cells[sortKey].value;
          return l === r ? 0 : l === null ? 1 : r === null ? -1 : (l < r ? -1 : 1) * (ascending ? 1 : -1);
        });
        for (const h of headings) h.setAttribute('aria-sort', 'none');
        th.setAttribute('aria-sort', ascending ? 'ascending' : 'descending'); fillTable();
      });
      headings.push(th); th.append(sort); tr.append(th);
    }
    thead.append(tr); table.append(caption, thead, tbody); wrapper.append(table); disclosure.append(tableSearch, wrapper, noRows);
    if (slot.display !== 'chart') section.append(disclosure);
    if (slot.metric === 'coverage' && gEdit && data.goals_entry_points?.missing_q1_goal) section.append(mkQ1());
    if (sectionProv) section.append(sectionProv);

    const choose = (choice) => {
      activeChoice = choice;
      closeDetails(false); closeThisPopover();
      const lens = hasWinLenses && choice?.lenses?.length ? (choice.lenses.find(l => l.id === activeLensId) || choice.lenses[0]) : null;
      if (lensSeg && choice?.lenses?.length) {
        if (!lensBtns.length) {
          for (const l of choice.lenses) {
            const lb = button(l.label, '', { role: 'radio', 'data-lens': l.id, 'aria-checked': String(l.id === (lens?.id || activeLensId)) });
            on(lb, CLK, () => {
              if (activeLensId === l.id) return;
              activeLensId = l.id;
              choose(activeChoice);
              announce.textContent = card.title + ': ' + l.label + ' lens selected.';
            });
            lensBtns.push({ id: l.id, btn: lb }); lensSeg.append(lb);
          }
        } else for (const item of lensBtns) item.btn.setAttribute('aria-checked', String(item.id === (lens?.id || activeLensId)));
      }
      const hasUnits = Boolean(lens?.units && (lens.units.dollars || lens.units.deals));
      const activeUnit = hasUnits
        ? (unitByLens[lens.id] && lens.units[unitByLens[lens.id]] ? unitByLens[lens.id] : (lens.default_unit && lens.units[lens.default_unit] ? lens.default_unit : Object.keys(lens.units)[0]))
        : null;
      const activeView = (activeUnit && lens.units[activeUnit]) || lens;
      if (unitSeg) {
        unitSeg.replaceChildren();
        unitSeg.hidden = !hasUnits;
        if (hasUnits) {
          for (const key of ['dollars', 'deals']) {
            const u = lens.units[key];
            if (!u) continue;
            const ub = button(u.label, '', { role: 'radio', 'data-unit': key, 'aria-checked': String(key === activeUnit) });
            on(ub, CLK, () => {
              if (activeUnit === key) return;
              unitByLens[lens.id] = key;
              choose(activeChoice);
              announce.textContent = card.title + ': measured by ' + u.label + '.';
            });
            unitSeg.append(ub);
          }
        }
      }
      if (!hasBridge) {
        headline.textContent = string(activeView?.headline || choice?.headline || card.headline);
        const supText = card.custom_support || (activeView?.support !== undefined ? activeView.support : (choice?.support !== undefined ? choice.support : (card.support || '')));
        supportLine.textContent = string(supText); supportLine.hidden = !supText;
        if (sectionProv) {
          const provText = string(activeView?.provenance !== undefined ? activeView.provenance : (card.provenance || ''));
          sectionProv.textContent = provText; sectionProv.hidden = !provText;
        }
      }
      const calloutText = choice?.callout !== undefined ? choice.callout : (card.callout || '');
      callout.textContent = string(calloutText); callout.hidden = !calloutText;
      if (choice?.stats !== undefined) fillStats(choice.stats);
      tableRows = card.table.rows.filter(row => !choice || choice.row_ids.includes(row.id));
      const tblLabel = string(choice?.table_label || card.table_label || ''), rowWord = tableRows.length + (tableRows.length === 1 ? ' row' : ' rows');
      tableSummary.textContent = tblLabel; tableTitle.textContent = tblLabel || 'Table · ' + rowWord; currentDealsTooltip = tblLabel || rowWord;
      dealsBtn.textContent = 'Table';
      const canShowDeals = slot.display === 'both' && !hasBridge && !hasCoverageLedger && tableRows.length > 0 && card.state !== 'no_goals';
      dealsBtn.hidden = !canShowDeals;
      if (!canShowDeals && slot.display !== 'table') setDealsOpen(false);
      chartBar.hidden = hasBridge || (!barLeft.childElementCount && dealsBtn.hidden);
      searchTerm = ''; tableSearch.value = ''; sortKey = undefined;
      for (const h of headings) h.setAttribute('aria-sort', 'none');
      caption.textContent = choice?.scope ? (choice.label + ' · Select a row to inspect source deals.') : 'Select a row to inspect source deals.';
      const activeCharts = activeView?.charts || choice?.charts || card.charts;
      drawCharts(activeCharts); if (hasWinLenses) drawWinScorecard(activeView?.scorecard, choice?.label);
      fillPopover(resolvePopoverMeta(card, choice, activeCharts)); fillTable();
      if (section.isConnected) reveal(charts);
    };
    if (selector) on(selector, 'change', () => {
      const choice = card.explorer.choices.find(c => c.id === selector.value);
      choose(choice); announce.textContent = card.title + ': ' + choice.label + '. Supplied chart and rows selected; overall totals unchanged.';
    });
    const resetCard = () => {
      activeLensId = card.default_lens || 'momentum';
      for (const k of Object.keys(unitByLens)) delete unitByLens[k];
      for (const item of toggles) item.button.setAttribute(AP, String(item.id === card.explorer.default));
      if (selector) {
        for (const o of selector.options) o.selected = false;
        [...selector.options].find(o => o.value === card.explorer.default).selected = true;
      }
      setDealsOpen(slot.display === 'table'); closeThisPopover();
      choose(card.explorer?.choices.find(c => c.id === card.explorer.default));
    };
    states.push({ metric: slot.metric, card, section, nav: navButton, focus, reset: resetCard }); resetCard(); grid.append(section);
  }
  if (data.template.slots.length) root.append(grid);
  root.append(...overviewAfter, fullViewHost, uiTip);
  applyThemeVisuals(themeStateObj.activeTheme, themeStateObj.customTitle);
}
