// Unified outer shell for ForkOps Core SEP-1865 MCP App.
// Renders branded header, Refresh/Edit/Manage controls, native Sales Analytics views,
// 12-column declarative blocks via ./viz/index.js, lazy run_package_view tabs, Views ▾ menu,
// global vs view-scoped filters, unified Source Deals drawer (with get_package_deals pagination),
// and opaque-origin <iframe sandbox="allow-scripts" referrerpolicy="no-referrer"> for Tier-2 sandbox views.
import { renderDashboardCore, tooltipPosition } from './dashboard-core.js';
import {
  DEFAULT_THEME_PRESET,
  HEX_RE,
  THEME_PRESETS,
  applyThemeVars,
  resolvedThemeColors,
  themeCssRule,
} from './design-system/theme.js';
import { INNER_BOOTSTRAP, INNER_BOOTSTRAP_HASH, VIZ_BUNDLE_HASH } from './package-v2-inner.generated.js';
import {
  safeLogoDataUri,
  unpackPackageV2Payload,
} from './package-v2-payload.js';
import { mountPackageSwitcher } from './package-switcher.js';
import { LAYOUT_LABELS, PROMO_KINDS, baseSectionFlips, createLayoutContextMenu, createUndoToast, tweakPrompt } from './shared/context-menu.js';
import { openPackageDealsDrawer } from './shared/deals-drawer.js';
import { AE, AH, AL, AP, bindOverflowTooltips, btn as makeBtn, el as makeEl, isArr, on, positionPopover, sa, safeFocus, ap, clT, pd, rc, stp } from './shared/dom.js';
import {
  buildLogoControls,
  buildPresetAndColorControls,
  copyToClipboardOrFallback,
  mountSlideDrawer,
} from './shared/drawers.js';
import {
  dispatchChatPrompt,
  errDetail,
  extractToolError,
  extractToolJson,
  formatRefreshNotice,
  safeHubSpotUrl,
  safeInviteUrl,
} from './shared/format.js';
import { createEditController } from './editor/edit-controller.js';
import { mountEditInspector } from './editor/edit-inspector.js';
import { inferTweakControls, renderRelevantTweaks } from './editor/edit-tweaks.js';
import { createEditButton, createFeedbackItem, createFullscreenButton, createMoreMenu, createRefreshButton, normalizeDisplayModeControl, readWordmarkUri, renderCustomOrForkOpsBrand } from './shared/header.js';
import { createSyncPoller, renderRefreshNotice } from './shared/sync-poller.js';
import { renderForecastSurface, shouldUseForecastSurface } from './shared/forecast-surface.js';
import { createGoalsDrawer } from './shared/goals-drawer.js';
import { setDefaultCurrency } from './viz/format.js';
import { applyCrossFilter, applyLocalControls, ensureVizStyles, initControlState, renderBlocksGrid, renderCrossFilterPill, renderLocalControls } from './viz/index.js';

const MIN_IFRAME_HEIGHT = 200;
const MIN_INLINE_IFRAME_HEIGHT = 50;
const MAX_IFRAME_HEIGHT = 12000;
const VERSION_RE = /^v[1-9]\d*$/;
const cleanups = new WeakMap();
const [CLK, T_STR, T_FN, RP_SLUG] = 'click|string|function|sales_analytics'.split('|');
const RP_EXT = `${RP_SLUG}@v1`, RP_PFX = `${RP_SLUG}:`;

export { THEME_PRESETS, safeHubSpotUrl, safeInviteUrl, safeLogoDataUri };

export function mountGoalsHost(document, root, sideNodes, cfg) {
  const side = makeEl(document, 'div', '', 'fo-gd-side'), mount = makeEl(document, 'div', '', 'fo-gd');
  mount.hidden = true;
  if (sideNodes?.length) ap(side, ...sideNodes);
  root.classList.add('fo-gd-split');
  ap(root, side, mount);
  let rf = null, ro = null;
  const setExp = (v) => { for (const b of root.querySelectorAll('.goals-toolbar-button')) sa(b, AE, String(v)); };
  const call = async (name, args) => {
    const d = extractToolJson(await cfg.callServerTool({ name, arguments: args }));
    if (d?.ok === false) throw new Error(d.error || d.message);
    return d;
  };
  const drawer = createGoalsDrawer(document, mount, {
    ...cfg, splitContainer: root, sideEl: side, returnFocusEl: () => rf,
    onClose: () => setExp(false),
    fetchDrawer: (r) => call('get_goals_drawer', r),
    saveSlice: (b) => call('save_goals_slice', b),
  });
  const win = document.defaultView;
  if (typeof win?.ResizeObserver === T_FN && cfg.onHeightChange) {
    ro = new win.ResizeObserver(() => drawer.isOpen() && cfg.onHeightChange());
    ro.observe(mount);
  }
  return {
    side, isOpen: drawer.isOpen, close: drawer.close,
    open(opts = {}) {
      const m = { ...(cfg.getDefaults?.() || {}), ...opts };
      rf = m.returnFocusEl || document.activeElement || null;
      setExp(true);
      return drawer.open(m);
    },
    destroy() { ro?.disconnect?.(); drawer.destroy(); root.classList.remove('fo-gd-split', 'is-open', 'is-viewer'); },
  };
}

export function innerCsp(bootstrapHash = INNER_BOOTSTRAP_HASH, vizHash = VIZ_BUNDLE_HASH) {
  const hashes = vizHash ? `'sha256-${vizHash}' 'sha256-${bootstrapHash}'` : `'sha256-${bootstrapHash}'`;
  return (
    "default-src 'none'; connect-src 'none'; img-src data:; font-src data:; "
    + "style-src 'unsafe-inline'; script-src " + hashes + " 'strict-dynamic'; "
    + "base-uri 'none'; form-action 'none'"
  );
}

// Neutralize any "</" inside CSS so user styles can never close <style> or inject HTML tags.
export function escapeStyleCss(css) {
  if (typeof css !== T_STR || !css) return '';
  return css.replace(/<\//g, '\\3c /');
}

// Build strict sandbox srcdoc. User HTML and JS are NEVER interpolated into raw srcdoc;
// they are delivered over postMessage only after the SHA-256-pinned bootstrap freezes window.forkops.
export function buildSandboxSrcdoc(view = {}, options = {}) {
  const fontCss = typeof options.fontCss === T_STR ? escapeStyleCss(options.fontCss) : '';
  const dsCss = typeof options.dsCss === T_STR ? escapeStyleCss(options.dsCss) : '';
  const vizCss = typeof options.vizCss === T_STR ? escapeStyleCss(options.vizCss) : '';
  const innerCss = typeof options.innerCss === T_STR ? escapeStyleCss(options.innerCss) : '';
  const themeCss = themeCssRule(options.theme);
  const userCss = escapeStyleCss(view?.css || '');
  const bootstrapHash = options.bootstrapHash || INNER_BOOTSTRAP_HASH;
  const bootstrap = typeof options.bootstrap === T_STR ? options.bootstrap : INNER_BOOTSTRAP;
  const vizSource = typeof options.vizSource === T_STR ? options.vizSource : '';
  const vizHash = options.vizHash !== undefined ? options.vizHash : (vizSource ? VIZ_BUNDLE_HASH : '');
  if (/<\/script/i.test(vizSource) || /<\/script/i.test(bootstrap)) {
    throw new Error('Sandbox runtime script must not contain closing script tags');
  }
  const csp = innerCsp(bootstrapHash, vizHash);
  const scripts = (vizSource ? '<script>' + vizSource + '</scr' + 'ipt>' : '')
    + '<script>' + bootstrap + '</scr' + 'ipt>';
  return (
    '<!doctype html><html><head><meta charset="utf-8">'
    + '<meta http-equiv="Content-Security-Policy" content="' + csp + '">'
    + '<style>' + fontCss + dsCss + vizCss + innerCss + themeCss + userCss + '</style>'
    + '</head><body><div id="forkops-view-root"></div>'
    + scripts + '</body></html>'
  );
}

function canManagePackage(pkg) {
  return Boolean(pkg && pkg.role === 'owner' && pkg.preview === false && pkg.manage_enabled === true);
}

function formatManageTimestamp(raw) {
  if (typeof raw !== T_STR || !raw.trim()) return '';
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
}

function formatUpdatedLabel(freshness) {
  if (typeof freshness?.updated_label === T_STR && freshness.updated_label.trim()) return freshness.updated_label.trim();
  const raw = freshness?.hubspot_last_poll_at;
  if (typeof raw !== T_STR || !raw.trim()) return null;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return null;
  const tz = typeof freshness?.timezone === T_STR && freshness.timezone.trim() ? freshness.timezone.trim() : 'America/Chicago';
  const fmt = z => 'Updated ' + new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit', hour12: true, timeZone: z }).format(d);
  try { return fmt(tz); } catch { return fmt('UTC'); }
}

function formatCellValue(value) {
  if (value === null || value === undefined) return '—';
  if (typeof value === T_STR) return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try { return JSON.stringify(value); } catch { return String(value); }
}

function coerceParamValue(schema, control) {
  if (schema.type === 'boolean' && control.type === 'checkbox') return Boolean(control.checked);
  const raw = String(control.value ?? '').trim();
  if (raw === '') {
    if (schema.type === 'date' || schema.type === 'period') return null;
    if (schema.type === 'number' || schema.type === 'boolean') return schema.default ?? null;
    if (isArr(schema.options) && schema.options.length > 0 && schema.default === null) return null;
  }
  if (schema.type === 'number') {
    const n = Number(raw);
    if (!Number.isFinite(n)) throw new Error(schema.label + ' must be a valid number.');
    return n;
  }
  if (schema.type === 'boolean') return raw === 'true';
  return raw;
}

function scopeMapForBlock(pSrc, sSrc, pKeys, fKeys, allowEmpty = false) {
  pSrc = pSrc && typeof pSrc === 'object' ? pSrc : {};
  sSrc = sSrc && typeof sSrc === 'object' ? sSrc : pSrc;
  if (!pKeys.length && !fKeys.length) return allowEmpty ? {} : pSrc;
  const out = {};
  for (const k of pKeys) if (Object.hasOwn(pSrc, k)) out[k] = pSrc[k]; else if (Object.hasOwn(sSrc, k)) out[k] = sSrc[k];
  for (const k of fKeys) if (!Object.hasOwn(out, k)) { if (Object.hasOwn(sSrc, k)) out[k] = sSrc[k]; else if (Object.hasOwn(pSrc, k)) out[k] = pSrc[k]; }
  return out;
}

function filterDatasetsForBlock(rawMap, block, viewCtx) {
  if (!rawMap || typeof rawMap !== 'object' || !viewCtx) return rawMap;
  const controls = isArr(viewCtx.localControls) ? viewCtx.localControls : [], cs = viewCtx.controlState || {}, cf = viewCtx.crossFilter || null;
  if (!controls.length && !cf) return rawMap;
  const out = {};
  for (const [k, ds] of Object.entries(rawMap)) {
    if (!ds || typeof ds !== 'object' || !isArr(ds.rows)) { out[k] = ds; continue; }
    const lc = applyLocalControls(block || {}, ds.rows, controls, cs);
    const rows = cf?.field && lc.rows.some(r => r && Object.hasOwn(r, cf.field)) ? applyCrossFilter(lc.block, lc.rows, cf) : lc.rows;
    out[k] = rows === ds.rows ? ds : { ...ds, rows, row_count: rows.length };
  }
  return out;
}

function innerDataEnvelope(payload, sp = null, extraGeoPacks = null, viewCtx = null) {
  const th = payload.theme, allDs = payload.datasets || payload.queries || {}, allQ = payload.queries || payload.datasets || {};
  let sDs = allDs, sQ = allQ;
  if (sp && typeof sp === 'object') {
    const dK = [], qK = isArr(sp.query_refs) ? sp.query_refs.filter(k => typeof k === T_STR && k) : [];
    const add = (a, k) => { if (typeof k === T_STR && k && !a.includes(k)) a.push(k); };
    add(dK, sp.dataset);
    if (isArr(sp.datasets)) sp.datasets.forEach(k => add(dK, k));
    else if (sp.datasets && typeof sp.datasets === 'object') Object.keys(sp.datasets).forEach(k => { add(dK, k); if (typeof sp.id === T_STR && sp.id) add(dK, `${sp.id}.${k}`); });
    if (typeof sp.html === T_STR && sp.html.includes('<fo-')) {
      for (const [, attrs] of sp.html.matchAll(/<fo-(?:val|viz|table)\b([^>]*)>/gi)) {
        for (const [, ak, v1, v2, v3] of attrs.matchAll(/\b(dataset|query)\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'=<>`]+))/gi)) {
          add(ak.toLowerCase() === 'dataset' ? dK : qK, (v1 ?? v2 ?? v3 ?? '').trim());
        }
      }
    }
    const emptyExplicit = !dK.length && !qK.length && ((isArr(sp.query_refs) && !sp.query_refs.length) || (isArr(sp.datasets) && !sp.datasets.length));
    sDs = scopeMapForBlock(allDs, allQ, dK, qK, emptyExplicit);
    sQ = scopeMapForBlock(allQ, allDs, qK, dK, emptyExplicit);
  }
  const cf = viewCtx?.crossFilter?.field ? { field: viewCtx.crossFilter.field, value: viewCtx.crossFilter.value, ...(viewCtx.crossFilter.blockId ? { blockId: viewCtx.crossFilter.blockId } : {}) } : null;
  return {
    type: 'forkops:data', version: 2, package: payload.package, as_of: payload.as_of, freshness: payload.freshness, is_demo: payload.is_demo,
    semantic_profile: payload.semantic_profile || payload.base_dashboard?.semantic_profile || null,
    params: payload.params, starter_metrics: payload.starter_metrics, starter_cards: payload.starter_cards,
    datasets: filterDatasetsForBlock(sDs, sp, viewCtx), queries: filterDatasetsForBlock(sQ, sp, viewCtx), raw_datasets: sDs,
    cross_filter: cf, control_state: viewCtx?.controlState && typeof viewCtx.controlState === 'object' ? { ...viewCtx.controlState } : {},
    local_controls: isArr(viewCtx?.localControls) ? viewCtx.localControls : [],
    outputs: payload.outputs || [], deals_by_id: payload.deals_by_id,
    geo_packs: { ...(extraGeoPacks || {}), ...(payload.geo_packs || {}) },
    theme: th?.preset && !Object.keys(th.colors || {}).length ? { ...th, colors: resolvedThemeColors(th) } : (th || null),
  };
}

export function renderPackageV2(document, root, initialPayload, actions = {}) {
  cleanups.get(root)?.();
  document.body?.classList?.remove('is-package-launcher');
  rc(root);
  ensureVizStyles(document);

  let payload = initialPayload;
  const syncCurrency = (p) => setDefaultCurrency(p?.semantic_profile?.currency_code || p?.base_dashboard?.semantic_profile?.currency_code || null);
  syncCurrency(payload);
  let activeViewId = initialActiveView(payload);
  let activeIframe = null;
  let activeFrameId = null;
  let iframeMounted = false;
  let iframeReady = false;
  let inlineFrameSeq = 0;
  const inlineIframes = new Map();
  const viewCache = new Map();
  let loadedGeoPacks = { ...(payload.geo_packs || {}) };
  const perViewLocalControls = new Map();
  const perViewCrossFilter = new Map();
  const perViewCollapsed = new Map();
  let activeBlocksCtrl = null;
  let activeBlocksSetCf = null;
  let activeEditorialSetCf = null;
  let activeFrameViewCtxFn = null;
  let activeForecastCtrl = null;
  let wasEditActive = Boolean(actions.initialEditState?.active);

  let refreshToken = 0;
  let viewLoadToken = 0;
  let headerRefreshing = false;
  let headerRefreshError = '';
  let refreshNoticeState = { kind: 'none', text: '', syncing: false };
  let refreshBtnEl = null;
  const sentTimers = new Set();
  let rawDataVisible = false;
  let filterError = '';
  let filterLoading = false;
  let diffOpen = false;
  let viewsMenuOpen = false;
  let viewsMenuWrapEl = null;
  let viewsMenuBtnEl = null;
  let viewsMenuEl = null;

  let manageOpen = false;
  let manageBackdrop = null;
  let manageBtnEl = null;
  let manageTitleEl = null;
  let manageSubEl = null;
  let manageRenameInEl = null;
  let manageTabBtns = null;
  let manageBodyEl = null;
  let manageTab = 'people';
  let manageLoading = false;
  let manageBusy = false;
  let manageError = '';
  let manageNotice = '';
  let manageMembers = [];
  let manageVersions = [];
  let manageActiveVersion = '';
  let manageInvite = null;
  let manageDraftEmail = '';
  let manageDraftRole = 'viewer';
  let manageDraftTitle = '';
  let appearPreset = DEFAULT_THEME_PRESET;
  let appearAccent = THEME_PRESETS[DEFAULT_THEME_PRESET].accent;
  let appearInk = THEME_PRESETS[DEFAULT_THEME_PRESET].ink;
  let appearSurface = THEME_PRESETS[DEFAULT_THEME_PRESET].surface;
  let appearSubtitle = '';
  let appearBrandName = '';
  let appearLogo = null;
  let appearLogoDirty = false;
  let layoutDraft = null;
  let layoutBusy = false;
  let manageToken = 0;
  let manageReturnFocus = null;

  const view = document.defaultView;
  const el = (tag, text, className, attrs) => makeEl(document, tag, text === '' ? undefined : text, className, attrs);
  const div = (cls, attrs) => el('div', '', cls, attrs);
  const sp = (t, cls, attrs) => el('span', t, cls, attrs);
  const pEl = (t, cls, attrs) => el('p', t, cls, attrs);
  const button = (text, className, attrs) => makeBtn(document, text, className, attrs);
  const mkInp = (cls, props, attrs) => Object.assign(el('input', '', cls, attrs), props);
  const str = (v, fb = '') => (typeof v === T_STR && v ? v : fb);
  const trimStr = (v, max = 220) => (typeof v === T_STR ? v.trim().slice(0, max) : '');
  const hasTool = () => typeof actions.callServerTool === T_FN;
  const hasMsg = () => typeof actions.sendMessage === T_FN;
  const hasLink = () => typeof actions.openLink === T_FN;

  const announce = pEl('', 'sr-only', { role: 'status', 'aria-live': 'polite' });
  const mkSec = (cls, attrs) => { const n = el('section', '', cls, attrs); n.hidden = true; return n; };
  const headerHost = el('header', '', 'pkg-header');
  const editTopbarHost = div('edit-topbar');
  editTopbarHost.hidden = true;
  const draftBanner = mkSec('draft-banner', { role: 'status' });
  const workflowsBar = mkSec('workflows-bar', { [AL]: 'Package workflows' });
  const scenariosBar = mkSec('scenarios-bar', { [AL]: 'What-if scenarios' });
  const refreshErrorEl = pEl('', 'refresh-error', { role: 'alert' });
  refreshErrorEl.hidden = true;
  const refreshNoticeEl = pEl('', 'refresh-notice', { role: 'status' });
  refreshNoticeEl.hidden = true;
  const tabsHost = el('nav', '', 'pkg-tabs', { role: 'tablist', [AL]: 'Package views' });
  const filterHost = el('section', '', 'pkg-filters');
  const driftBanner = mkSec('drift-banner', { role: 'status' });
  const errorBanner = mkSec('runtime-error-banner', { role: 'alert' });
  const rawDataHost = mkSec('governed-raw-data');
  const promptCopyHost = div('prompt-copy-host');
  const recentEditBar = mkSec('recent-edit-bar', { role: 'region', [AL]: 'Recent edit tweaks' });
  const stageHost = div('sandbox-stage');
  const dealsDrawer = mkSec('evidence');
  const editWorkspaceHost = div('edit-workspace');
  const editCanvasCol = div('edit-canvas-col');
  const editInspectorHost = el('aside', '', 'edit-inspector', { role: 'complementary', [AL]: 'Package editor' });
  editInspectorHost.hidden = true;
  ap(editCanvasCol, tabsHost, filterHost, driftBanner, errorBanner, rawDataHost, promptCopyHost, recentEditBar, stageHost, dealsDrawer);
  ap(editWorkspaceHost, editCanvasCol, editInspectorHost);
  const shellTip = pEl('', 'tooltip ui-tooltip', { role: 'tooltip', [AH]: 'true' });
  const shellNodes = [headerHost, editTopbarHost, draftBanner, workflowsBar, scenariosBar, refreshErrorEl, refreshNoticeEl, editWorkspaceHost];
  const goalsHost = hasTool() && payload.package.preview !== true ? mountGoalsHost(document, root, shellNodes, {
    callServerTool: actions.callServerTool, sendMessage: hasMsg() ? actions.sendMessage : undefined,
    onHeightChange: actions.onHeightChange, currencyCode: payload.semantic_profile?.currency_code,
    packageName: payload.package?.name || RP_SLUG, packageLabel: payload.package?.title,
    getDefaults: () => {
      const ep = payload.base_dashboard?.goals_entry_points || {}, pm = payload.params || {};
      return { period: ep.period ?? pm.period ?? payload.period, pipelineId: ep.pipeline_id ?? pm.pipeline_id ?? payload.pipeline_id, metric: ep.metric || 'closed_won', packageName: payload.package?.name || RP_SLUG };
    },
    canOpenTeam: () => Boolean(isForecastSurfaceActive(payload) && activeForecastCtrl?.canTeam?.()),
    onOpenTeam: () => Boolean(isForecastSurfaceActive(payload) && activeForecastCtrl?.openTeam?.()),
    onAfterSave: async () => {
      if (isForecastSurfaceActive(payload)) {
        try { const np = await refreshForecastPayload({ force: false }); if (np) activeForecastCtrl?.updatePayload(np); } catch {}
      } else await runHeaderRefresh(false, { silentAutoReload: true });
    },
  }) : null;
  if (!goalsHost) ap(root, ...shellNodes);
  ap(root, shellTip, announce);
  const openGoals = goalsHost ? (o) => goalsHost.open(o) : undefined;

  const hideShellTip = () => { shellTip.classList.remove('is-visible'); sa(shellTip, AH, 'true'); };
  const showShellTip = (anchor, text) => {
    if (!anchor?.isConnected || !text) return;
    shellTip.textContent = text;
    shellTip.style.maxHeight = shellTip.style.width = '';
    const rect = root.getBoundingClientRect?.(), target = anchor.getBoundingClientRect?.();
    if (rect && target) {
      const vp = view?.visualViewport, vpL = vp?.offsetLeft || 0, vpT = vp?.offsetTop || 0;
      const vpW = vp?.width || view?.innerWidth || rect.width || 800, vpH = vp?.height || view?.innerHeight || rect.height || 600;
      const bounds = { left: Math.max(rect.left, vpL) + 4, right: Math.min(rect.right, vpL + vpW) - 4, top: Math.max(rect.top, vpT) + 4, bottom: Math.min(rect.bottom, vpT + vpH) - 4 };
      shellTip.style.width = Math.max(0, Math.min(320, bounds.right - bounds.left)) + 'px';
      const pos = tooltipPosition(target, bounds, shellTip.getBoundingClientRect(), true);
      shellTip.style.left = (pos.left - rect.left) + 'px';
      shellTip.style.top = (pos.top - rect.top) + 'px';
      shellTip.style.width = pos.width + 'px';
      shellTip.style.maxHeight = pos.height + 'px';
    }
    shellTip.classList.add('is-visible');
    sa(shellTip, AH, 'false');
  };
  const cleanupOverflowTips = bindOverflowTooltips(root, {
    skipSelector: '.native-dashboard-host',
    show: showShellTip,
    hide: hideShellTip,
  });

  let draftBusy = false;
  let scenarioBusy = false;
  let lastRuntimeError = '';
  let dismissedRecentEditId = '';
  let recentDeleteViewId = '';

  function renderRecentEditBar() {
    rc(recentEditBar);
    const rec = payload?.recent_edit;
    const edSt = editCtrl?.getState?.();
    if (!canEditPackage(payload) || !editCtrl || edSt?.active || !rec || typeof rec !== 'object' || !rec.id || rec.id === dismissedRecentEditId) {
      recentEditBar.hidden = true;
      return;
    }
    const busy = Boolean(edSt?.saving || edSt?.prompting);
    recentEditBar.hidden = false;
    sa(recentEditBar, 'data-recent-edit-source', rec.source || 'manual');

    const head = div('recent-edit-head');
    const info = div('recent-edit-info');
    ap(info, 
      sp('', 'recent-edit-dot', { [AH]: 'true' }),
      el('strong', rec.summary || 'Updated view', 'recent-edit-summary'),
      sp(rec.source === 'claude' ? 'Updated by Claude' : 'Just updated', 'recent-edit-meta'),
    );
    const headActs = div('recent-edit-actions');
    if (edSt?.undoStack?.length) {
      const ub = button('Undo', 'recent-edit-link', { 'data-recent-action': 'undo' });
      ub.disabled = busy;
      on(ub, CLK, () => { void editCtrl.undo(); });
      ap(headActs, ub);
    }
    const allB = button('All controls', 'recent-edit-link', { 'data-recent-action': 'all-controls' });
    allB.disabled = busy;
    on(allB, CLK, () => { void editCtrl.enter({ uiMode: 'all', blockId: rec.block_id || '' }); });
    const disB = button('×', 'recent-edit-dismiss', { 'data-recent-action': 'dismiss', [AL]: 'Dismiss edit tweaks' });
    on(disB, CLK, () => { dismissedRecentEditId = rec.id; renderRecentEditBar(); });
    ap(headActs, allB, disB);
    ap(head, info, headActs);
    ap(recentEditBar, head);

    if (edSt?.error) ap(recentEditBar, pEl(edSt.error, 'edit-error recent-edit-err', { role: 'alert' }));
    if (edSt?.lastAiResult?.mode === 'handoff') {
      const hNote = pEl(`↗ ${edSt.lastAiResult.sent ? 'Sent to Claude: ' : ''}${edSt.lastAiResult.reason || 'Handing off to Claude.'}`, 'recent-edit-handoff', { role: 'status' });
      ap(recentEditBar, hNote);
    }

    const rForm = el('form', '', 'recent-edit-form');
    const rInp = mkInp('recent-edit-input', {
      type: 'text',
      disabled: busy,
      placeholder: 'Refine this… e.g. switch to table, half width, 25/30/45 pacing',
    }, { 'data-recent-refine-input': 'true', [AL]: 'Refine this change with AI', maxlength: '1000' });
    const rSub = button(edSt?.prompting ? 'Updating…' : 'Apply ↵', 'recent-edit-submit', { type: 'submit', 'data-recent-refine-submit': 'true' });
    rSub.disabled = busy;
    const submitRefine = (e) => {
      pd(e);
      const val = rInp.value.trim();
      if (!val || busy) return;
      rInp.value = '';
      void editCtrl.promptEdit(val, {
        viewId: rec.view_id || activeViewId || '',
        blockId: rec.scope === 'block' ? (rec.block_id || '') : '',
        triggerBtn: rSub,
      });
    };
    on(rSub, CLK, submitRefine);
    on(rForm, 'submit', submitRefine);
    ap(rForm, rInp, rSub);
    ap(recentEditBar, rForm);

    const ctx = rec.context || {};
    const viewsList = isArr(ctx.views) && ctx.views.length
      ? ctx.views
      : (isArr(payload.views) ? payload.views.map(v => ({ id: v.id, title: v.title || v.id, hidden: Boolean(v.hidden), is_base: v.id === RP_SLUG && payload.extends === RP_EXT })) : []);
    const controls = inferTweakControls({ scope: rec.scope, block: ctx.block || null, recentEdit: rec });
    renderRelevantTweaks(document, recentEditBar, {
      viewId: rec.view_id || activeViewId || '',
      block: ctx.block || null,
      views: viewsList,
      config: ctx.pacing_curve ? { pacing: { curve: ctx.pacing_curve } } : {},
      controls,
      busy,
      compact: true,
      extendsRp: payload.extends === RP_EXT,
      pendingDeleteId: recentDeleteViewId,
      onPendingDeleteChange: (id) => { recentDeleteViewId = id; renderRecentEditBar(); },
      getDatasetFallback: (dsName) => {
        const vd = activeViewData();
        return vd?.datasets?.[dsName] || vd?.queries?.[dsName] || payload?.datasets?.[dsName] || payload?.queries?.[dsName] || null;
      },
      onPatchBlock: (vid, bid, patch, label) => {
        if (vid && bid && patch) void editCtrl.applyOps([{ op: 'patch_block', view_id: vid, block_id: bid, patch }], { undoLabel: label });
      },
      onApplyOps: (ops, meta) => { void editCtrl.applyOps(ops, meta); },
      onSwitchView: (vid) => { const t = allTabs().find(x => x.id === vid); if (t) void selectTab(t); },
    });
  }

  const isOwnerLive = (p = payload) => Boolean(p?.package?.role === 'owner' && p?.package?.preview !== true);
  const canEditPackage = (p = payload) => Boolean(isOwnerLive(p) && hasTool());

  function viewHealth(viewId, p = payload) {
    if (!isOwnerLive(p) || !viewId) return null;
    const vh = p.views?.find(v => v.id === viewId)?.health || p.health?.views?.[viewId];
    if (vh?.issues?.length) return vh;
    const matching = (isArr(p.health?.issues) ? p.health.issues : []).filter(i => i && (i.view_id === viewId || i.view_ids?.includes?.(viewId)));
    return matching.length ? { status: matching.some(i => i.severity === 'error') ? 'broken' : 'warning', issues: matching } : null;
  }

  function packageLevelIssues(p = payload) {
    if (!isOwnerLive(p) || !isArr(p.health?.issues)) return [];
    const tabIds = new Set(allTabs(p).map(t => t.id));
    return p.health.issues.filter(i => i && !(i.view_id && tabIds.has(i.view_id)) && !i.view_ids?.some?.(id => tabIds.has(id)));
  }

  function makeDriftBadge(vh) {
    if (!vh) return null;
    const st = vh.status === 'broken' ? 'broken' : 'warning';
    return sp('Drift', 'drift-badge is-' + st, {
      'data-drift-badge': st,
      title: `${vh.issues.length} schema drift issue${vh.issues.length === 1 ? '' : 's'}`,
    });
  }

  function renderDriftBanner() {
    rc(driftBanner); driftBanner.classList.remove('is-broken');
    if (!isOwnerLive()) return void (driftBanner.hidden = true);
    const activeVh = viewHealth(activeViewId), issues = activeVh?.issues?.length ? activeVh.issues : packageLevelIssues();
    if (!issues.length) return void (driftBanner.hidden = true);
    const isBroken = activeVh ? activeVh.status === 'broken' : issues.some(i => i.severity === 'error');
    driftBanner.hidden = false;
    if (isBroken) driftBanner.classList.add('is-broken');
    const top = div('drift-banner-top'), info = div('drift-banner-info');
    ap(info, sp(isBroken ? 'Schema drift' : 'Drift warning', 'drift-badge is-' + (isBroken ? 'broken' : 'warning'), { 'data-drift-badge': isBroken ? 'broken' : 'warning' }), el('strong', issues[0].message || 'Schema or stage drift detected.', 'drift-banner-summary'));
    const issueText = issues.slice(0, 6).map(i => `[${i.code || 'drift'}]${i.target ? ` (${i.target})` : ''}: ${i.message || ''}${i.hint ? ` Hint: ${i.hint}` : ''}`).join('; ');
    const fixBtn = makeFixBtn(`Fix schema/stage drift in view '${activeViewId || 'package'}' of ForkOps package '${payload.package.name}' using inspect_workspace and patch_package. Issues: ${issueText}`, 'fix-with-claude-btn');
    ap(top, info);
    if (fixBtn) { const acts = div('drift-banner-actions'); ap(acts, fixBtn); ap(top, acts); }
    ap(driftBanner, top);
    const ul = el('ul', '', 'drift-issue-list');
    for (const iss of issues.slice(0, 6)) {
      const li = el('li', '', 'drift-issue-item');
      if (iss.code) ap(li, sp(iss.code, 'drift-issue-code'));
      if (iss.target) ap(li, sp(iss.target, 'drift-issue-target'));
      const desc = [iss.message, iss.hint].filter(Boolean).join(' — ');
      if (desc) ap(li, sp(desc, 'drift-issue-text'));
      ap(ul, li);
    }
    ap(driftBanner, ul);
  }

  function mergeHealthFromResponse(nextSrc) {
    if (!isOwnerLive() || !nextSrc || nextSrc.health === undefined) return;
    const nextViewHealth = new Map((nextSrc.views || []).filter(v => v && v.id).map(v => [v.id, v.health || null]));
    const nextViews = payload.views.map(v => {
      if (!nextViewHealth.has(v.id)) return v;
      const nh = nextViewHealth.get(v.id);
      if (nh) return { ...v, health: nh };
      const copy = { ...v };
      delete copy.health;
      return copy;
    });
    payload = { ...payload, views: nextViews, health: nextSrc.health };
  }

  function viewCacheKey(viewId, p = payload) {
    const ver = p.draft?.is_draft ? 'draft' : (p.package?.version || '');
    const scen = p.active_scenario || '';
    return `${viewId}|${JSON.stringify(p.params || {})}|${ver}|${scen}`;
  }

  function mergeParamsSchema(cur = [], next = []) {
    if (!isArr(next) || !next.length) return cur || [];
    const byName = new Map(next.map(p => [p.name, p]));
    const out = (cur || []).map(p => {
      const inc = byName.get(p.name);
      if (!inc) return p;
      return {
        ...p,
        ...inc,
        options: isArr(inc.options) ? inc.options : (p.options ?? null),
        views: isArr(inc.views) ? inc.views : (p.views ?? null),
      };
    });
    const seen = new Set(out.map(p => p.name));
    for (const inc of next) if (!seen.has(inc.name)) out.push(inc);
    return out;
  }

  function extractViewSlice(src) {
    const queries = src.queries || src.datasets || {}, datasets = src.datasets || queries;
    return {
      package: src.package, as_of: src.as_of, freshness: src.freshness, is_demo: src.is_demo,
      semantic_profile: src.semantic_profile || null, params_schema: src.params_schema || [], params: src.params || {},
      starter_metrics: src.starter_metrics || {}, starter_cards: src.starter_cards || {}, datasets, queries,
      outputs: src.outputs || [], deals_by_id: src.deals_by_id || {}, deals_truncated: Boolean(src.deals_truncated),
      deal_count: src.deal_count ?? null, geo_packs: src.geo_packs || {}, base_dashboard: src.base_dashboard || null, theme: src.theme || null,
    };
  }

  function seedCacheFromPayload(p) {
    const slice = extractViewSlice(p);
    if (isArr(p.loaded_views)) {
      for (const vid of p.loaded_views) {
        if (typeof vid === T_STR && vid) viewCache.set(viewCacheKey(vid, p), slice);
      }
    } else {
      const loadedId = p.view_id || initialActiveView(p);
      if (loadedId) viewCache.set(viewCacheKey(loadedId, p), slice);
    }
    if (hasImplicitBaseTab(p)) {
      for (const ft of baseFlatTabs(p)) viewCache.set(viewCacheKey(ft.id, p), slice);
      if (!p.flat_base_tabs) viewCache.set(viewCacheKey(RP_SLUG, p), slice);
    }
  }

  function activeViewData() {
    return viewCache.get(viewCacheKey(activeViewId)) || payload;
  }

  const BASE_KPI_IDS = ['open_pipeline', 'win_rate', 'avg_deal_size', 'median_cycle'];
  const BASE_SEC_IDS = ['pacing', 'pipeline_movement', 'where_we_win', 'coverage', 'sales_trends'];
  const DEF_SEC_SET = new Set(['pacing', 'pipeline_movement', 'where_we_win']);

  function effectiveBaseLayout(p = payload) {
    const bv = p?.base_views || {};
    const hiddenKpis = new Set(bv.kpi_strip === false ? BASE_KPI_IDS : (bv.hidden_kpis || []));
    const hSec = new Set(bv.hidden || []);
    const visibleSections = new Set((isArr(bv.enabled) ? bv.enabled : [...DEF_SEC_SET]).filter(m => !hSec.has(m)));
    return { storyVisible: bv.story !== false, hiddenKpis, visibleSections };
  }

  function hiddenLayoutSummary(p = payload) {
    const tokens = [];
    let hasCustom = false;
    if (p?.extends === RP_EXT && !hasComposablePulseView(p)) {
      const bl = effectiveBaseLayout(p);
      if (!bl.storyVisible) tokens.push('story');
      for (const k of BASE_KPI_IDS) if (bl.hiddenKpis.has(k)) tokens.push('kpi:' + k);
      for (const m of DEF_SEC_SET) if (!bl.visibleSections.has(m)) tokens.push('section:' + m);
      if (bl.visibleSections.has('coverage') || bl.visibleSections.has('sales_trends')) hasCustom = true;
    }
    for (const v of p?.views || []) {
      if (v.hidden === true) tokens.push('view:' + v.id);
      for (const b of v.blocks || []) {
        if (b?.hidden === true) tokens.push(`block:${v.id}.${b.id}`);
        if (b?.kind === 'kpi_strip' && isArr(b.items)) b.items.forEach((it, i) => { if (it?.hidden === true) tokens.push(`kpi:${v.id}.${b.id}.${i}`); });
      }
    }
    return { count: tokens.length, tokens, hasCustomLayout: hasCustom || tokens.length > 0 };
  }

  const ctxClean = (v, n = 120) => String(v ?? '').replace(/[\r\n\u0000-\u001f\u007f]+/g, ' ').trim().slice(0, n);
  const ctxEnc = (v, n = 120) => JSON.stringify(typeof v === 'number' || typeof v === 'boolean' || v === null ? v : ctxClean(v, n));

  function syncModelContext(hasViewError = false) {
    if (typeof actions.updateModelContext !== T_FN) return;
    const pkg = payload.package, parts = [
      `ForkOps active package: ${ctxEnc(pkg.title, 128)} (${ctxEnc(pkg.citation, 160)})`,
      `role=${ctxEnc(pkg.role, 32)}`, `active_view=${ctxEnc(activeViewId || 'none', 64)}`,
    ];
    if (payload.active_scenario) parts.push(`scenario=${ctxEnc(payload.active_scenario, 64)}`);
    if (payload.draft?.is_draft) parts.push(`draft_of=${ctxEnc(payload.draft.base_version || pkg.version, 32)}`);
    if (payload.params && Object.keys(payload.params).length) {
      parts.push(`params=${JSON.stringify(Object.fromEntries(Object.entries(payload.params).map(([k, v]) => [ctxClean(k, 64), typeof v === T_STR ? ctxClean(v, 160) : v])))}`);
    }
    if (payload.workflows?.length) parts.push(`workflows=${JSON.stringify(payload.workflows.map(w => ctxClean(w.id, 64)))}`);
    const cf = perViewCrossFilter.get(activeViewId);
    if (cf?.field) parts.push(`cross_filter=${JSON.stringify({ field: ctxClean(cf.field, 64), value: typeof cf.value === T_STR ? ctxClean(cf.value, 160) : cf.value })}`);
    const hid = hiddenLayoutSummary();
    if (hid.tokens.length) parts.push(`hidden=${JSON.stringify(hid.tokens.slice(0, 8).map(t => ctxClean(t, 64)))}`);
    if (isOwnerLive()) {
      const hStatus = payload.health?.status, affected = allTabs().map(t => t.id).filter(id => viewHealth(id)), activeIss = viewHealth(activeViewId)?.issues || packageLevelIssues();
      if ((hStatus && hStatus !== 'healthy') || affected.length || activeIss.length) {
        parts.push(`health=${ctxEnc(hStatus || (activeIss.some(i => i.severity === 'error') ? 'broken' : 'warning'), 32)}`);
        if (affected.length) parts.push(`drifted_views=${JSON.stringify(affected.map(id => ctxClean(id, 64)))}`);
        const iss = (activeIss.length ? activeIss : (payload.health?.issues || [])).slice(0, 3).map(i => ctxClean(`${i.code || 'drift'}:${i.target || i.view_id || ''}`, 64));
        if (iss.length) parts.push(`drift_issues=${JSON.stringify(iss)}`);
      }
    }
    if (hasViewError) parts.push('view_error=true');
    try { void actions.updateModelContext(parts.join(' · ')); } catch {}
  }

  function versionedArgs(extra = {}, includeScenario = true, omitVersion = false) {
    const args = { package: payload.package.name, ...extra };
    if (payload.draft?.is_draft) args.draft = true;
    else if (!omitVersion && VERSION_RE.test(payload.package.version)) args.version = payload.package.version;
    if (includeScenario && payload.active_scenario) args.scenario = payload.active_scenario;
    return args;
  }

  function selectionArgs(p = payload) {
    if (p?.extends !== RP_EXT || !p.selection) return {};
    const sel = {};
    for (const k of ['period', 'compare', 'as_of']) if (p.selection[k]) sel[k] = p.selection[k];
    return Object.keys(sel).length ? { selection: sel } : {};
  }

  async function callJsonTool(name, args, fallback) {
    const res = await actions.callServerTool({ name, arguments: args });
    return extractToolJson(res, fallback);
  }

  async function callUnpackedTool(name, args, fallback) {
    const res = await actions.callServerTool({ name, arguments: args });
    if (!res || res.isError) throw new Error(extractToolError(res, fallback));
    const unpacked = await unpackPackageV2Payload(res._meta);
    const refreshOutcome = res._meta?.refresh_outcome ?? res.structuredContent?.refresh_outcome ?? null;
    return refreshOutcome ? { ...unpacked, refresh_outcome: refreshOutcome } : unpacked;
  }

  async function runBusyTool(getBusy, setBusy, argsFn, onDone, onFailRender, fallbackErr, applyOpts) {
    if (getBusy() || typeof actions.callServerTool !== T_FN) return;
    const token = ++refreshToken;
    setBusy(true); onFailRender();
    try {
      const nextPayload = await callUnpackedTool(...argsFn());
      if (token !== refreshToken) return;
      setBusy(false);
      applyPackagePayload(nextPayload, applyOpts);
      onDone?.(nextPayload);
    } catch (err) {
      if (token !== refreshToken) return;
      setBusy(false); headerRefreshError = errDetail(err, fallbackErr);
      renderHeader(); onFailRender();
    }
  }

  const runDraftAction = (toolName) => runBusyTool(
    () => draftBusy,
    v => { draftBusy = v; },
    () => [toolName, { package: payload.package.name }, `Could not run ${toolName}.`],
    () => {
      diffOpen = false;
      announce.textContent = toolName === 'publish_package' ? 'Draft published.' : 'Draft discarded.';
      if (editCtrl?.getState?.().active) void editCtrl.refreshEditorState({ silent: true });
    },
    renderDraftBanner,
    'Could not update draft.',
  );

  function renderDraftBanner() {
    rc(draftBanner);
    const d = payload.draft;
    if (!d || d.is_draft !== true || payload.package.role !== 'owner') return void (draftBanner.hidden = true);
    draftBanner.hidden = false;
    const info = el('div', '', 'draft-banner-info');
    ap(info, 
      el('strong', d.base_version ? `Draft · based on ${d.base_version}` : 'Draft'),
      el('span', d.diff?.summary || d.note || 'Unpublished owner edits (Viewers still see active version).', 'draft-banner-summary'),
    );
    const acts = el('div', '', 'draft-banner-actions');
    const mk = (lbl, cls, fn, attrs) => { const b = button(lbl, cls, attrs); b.disabled = draftBusy; on(b, CLK, fn); ap(acts, b); };
    if (typeof actions.callServerTool === T_FN) {
      mk(draftBusy ? 'Publishing…' : 'Publish', 'draft-publish-btn', () => { void runDraftAction('publish_package'); });
      mk('Diff', 'draft-diff-btn', () => { diffOpen = !diffOpen; renderDraftBanner(); }, { [AE]: String(diffOpen) });
      mk('Discard', 'draft-discard-btn', () => { void runDraftAction('discard_draft'); });
    }
    if (typeof actions.sendMessage === T_FN) {
      const refineBtn = button('Refine with Claude', 'draft-refine-btn');
      refineBtn.disabled = draftBusy;
      on(refineBtn, CLK, () => {
        void sendChatPrompt(
          `Using ForkOps package '${payload.package.name}' (currently viewing draft tab '${activeViewId || 'overview'}'), help me refine this draft before publishing.`,
          refineBtn,
        );
      });
      ap(acts, refineBtn);
    }
    ap(draftBanner, info, acts);
    if (diffOpen) {
      const panel = el('div', '', 'draft-diff-panel'), changes = isArr(d.diff?.changes) ? d.diff.changes : [];
      if (!changes.length) ap(panel, el('span', d.diff?.summary || 'Draft changes are staged against the active version.'));
      else {
        const ul = el('ul');
        for (const ch of changes) ap(ul, el('li', `${ch.action || 'update'} ${ch.kind || ''} ${ch.target || ''}${ch.detail ? ': ' + ch.detail : ''}`.trim()));
        ap(panel, ul);
      }
      ap(draftBanner, panel);
    }
  }

  function renderWorkflowsBar() {
    rc(workflowsBar);
    const wfs = isArr(payload.workflows) ? payload.workflows : [];
    if (!wfs.length || typeof actions.sendMessage !== T_FN) return void (workflowsBar.hidden = true);
    workflowsBar.hidden = false;
    ap(workflowsBar, el('span', 'Workflows', 'workflows-label'));
    const list = el('div', '', 'workflows-list');
    for (const wf of wfs) {
      const b = button(wf.title, 'workflow-btn', { title: wf.description || `Run workflow ${wf.title}`, 'data-workflow-id': wf.id });
      on(b, CLK, () => {
        const pNote = payload.params && Object.keys(payload.params).length ? ` with params ${JSON.stringify(payload.params)}` : '';
        void sendChatPrompt(`Run the ForkOps workflow '${wf.id}' on package '${payload.package.name}'${pNote} using run_workflow and deliver the governed result.`, b);
      });
      ap(list, b);
    }
    ap(workflowsBar, list);
  }

  function runScenarioSwitch(scenarioId) {
    if (payload.package.preview === true) return;
    headerRefreshError = '';
    announce.textContent = 'Running scenario ' + scenarioId + '…';
    return runBusyTool(
      () => scenarioBusy,
      v => { scenarioBusy = v; },
      () => ['run_package', versionedArgs({ view: activeViewId, params: payload.params, ...selectionArgs(), scenario: scenarioId }, false), 'Could not run scenario.'],
      () => { announce.textContent = 'Scenario switched to ' + scenarioId + '.'; },
      renderScenariosBar,
      'Could not switch scenario.',
    );
  }

  function renderScenariosBar() {
    rc(scenariosBar);
    const scens = isArr(payload.scenarios) ? payload.scenarios : [];
    if (!scens.length) return void (scenariosBar.hidden = true);
    scenariosBar.hidden = false;
    ap(scenariosBar, el('span', 'Scenarios', 'scenarios-label'));
    const list = el('div', '', 'scenarios-list'), activeId = payload.active_scenario || scens[0].id;
    const canSwitch = !payload.package.preview && typeof actions.callServerTool === T_FN;
    for (const sc of scens) {
      const isCur = sc.id === activeId;
      const b = button(sc.title, 'scenario-pill', { [AP]: String(isCur), 'data-scenario-id': sc.id, title: sc.description || sc.title });
      b.disabled = scenarioBusy || !canSwitch;
      on(b, CLK, () => { if (!isCur && !scenarioBusy) void runScenarioSwitch(sc.id); });
      ap(list, b);
    }
    ap(scenariosBar, list);
  }

  function hasBaseDashboard(p = payload) {
    return Boolean(p && p.base_dashboard && typeof p.base_dashboard === 'object');
  }

  function hasComposablePulseView(p = payload) {
    return Boolean(isArr(p?.views) && p.views.some(v => v && v.id === RP_SLUG && v.mode === 'blocks'));
  }

  function hasImplicitBaseTab(p = payload) {
    return hasBaseDashboard(p) && !hasComposablePulseView(p);
  }

  function baseFlatTabs(p = payload) {
    if (!hasImplicitBaseTab(p) || p.flat_base_tabs !== true) return [];
    const slots = isArr(p.base_dashboard?.template?.slots) ? p.base_dashboard.template.slots : [];
    const out = [];
    for (const s of slots) {
      const id = s?.metric;
      if (typeof id === T_STR && id && p.base_dashboard?.cards?.[id]) {
        out.push({ id, title: p.base_dashboard.cards[id]?.title || LAYOUT_LABELS[id] || id, native: true, baseMetric: id });
      }
    }
    return out;
  }

  function initialActiveView(p) {
    const visibleViews = (p.views || []).filter(v => v.hidden !== true);
    const flat = baseFlatTabs(p);
    if (flat.length) {
      if (p.package.active_view && (flat.some(t => t.id === p.package.active_view) || visibleViews.some(v => v.id === p.package.active_view))) {
        return p.package.active_view;
      }
      return flat[0].id;
    }
    if (hasImplicitBaseTab(p) && p.package.active_view === RP_SLUG) return RP_SLUG;
    if (p.package.active_view && visibleViews.some(v => v.id === p.package.active_view)) return p.package.active_view;
    if (hasImplicitBaseTab(p)) return RP_SLUG;
    return visibleViews[0]?.id || p.views[0]?.id || '';
  }

  function allTabs(p = payload) {
    const list = [];
    const flat = baseFlatTabs(p);
    if (flat.length) {
      for (const ft of flat) list.push(ft);
    } else if (hasImplicitBaseTab(p)) {
      list.push({ id: RP_SLUG, title: 'Sales Analytics', native: true, baseMetric: null });
    }
    for (const v of p.views) if (v.hidden !== true) list.push({ id: v.id, title: v.title, native: false, baseMetric: null });
    return list;
  }

  function isNativeActive() {
    if (!hasImplicitBaseTab()) return false;
    const flat = baseFlatTabs();
    if (flat.length) return flat.some(t => t.id === activeViewId);
    return activeViewId === RP_SLUG;
  }

  function currentView() {
    if (isNativeActive()) return null;
    return payload.views.find(v => v.id === activeViewId) || payload.views[0] || null;
  }

  function closeDealsDrawer() {
    dealsDrawer.hidden = true;
    rc(dealsDrawer);
  }

  function closeViewsMenu(restoreFocus = false) {
    if (!viewsMenuOpen) return;
    viewsMenuOpen = false;
    if (viewsMenuEl) {
      viewsMenuEl.hidden = true;
      viewsMenuEl.style.left = viewsMenuEl.style.right = viewsMenuEl.style.maxWidth = '';
    }
    viewsMenuBtnEl?.setAttribute(AE, 'false');
    if (restoreFocus) safeFocus(viewsMenuBtnEl);
  }

  function syncAppearanceDraftFromPayload() {
    const t = payload.theme || {};
    const presetKey = typeof t.preset === T_STR && Object.hasOwn(THEME_PRESETS, t.preset) ? t.preset : DEFAULT_THEME_PRESET;
    const colors = resolvedThemeColors(t);
    appearPreset = presetKey;
    appearAccent = colors.accent;
    appearInk = colors.ink;
    appearSurface = colors.surface;
    appearSubtitle = typeof t.subtitle === T_STR ? t.subtitle : '';
    appearBrandName = typeof t.brand_name === T_STR ? t.brand_name : '';
    appearLogo = safeLogoDataUri(t.logo_data_uri);
    appearLogoDirty = false;
  }

  function previewDraftTheme() {
    const base = THEME_PRESETS[appearPreset] || THEME_PRESETS[DEFAULT_THEME_PRESET];
    applyThemeVars(root, {
      preset: appearPreset,
      colors: {
        ...base,
        accent: HEX_RE.test(appearAccent) ? appearAccent : base.accent,
        ink: HEX_RE.test(appearInk) ? appearInk : base.ink,
        surface: HEX_RE.test(appearSurface) ? appearSurface : base.surface,
      },
    });
  }

  function syncRefreshBtnVisual() {
    if (!refreshBtnEl) return;
    const bgSyncing = Boolean(refreshNoticeState.syncing);
    const busy = headerRefreshing || bgSyncing;
    refreshBtnEl.disabled = headerRefreshing;
    if (busy) sa(refreshBtnEl, 'aria-busy', 'true');
    else refreshBtnEl.removeAttribute('aria-busy');
    sa(refreshBtnEl, AL, headerRefreshing ? 'Refreshing…' : bgSyncing ? 'Syncing in background…' : 'Refresh');
  }

  const syncPoller = createSyncPoller({
    checkStatus: !payload.package.preview && hasTool()
      ? (runId) => callJsonTool('get_sync_status', runId ? { run_id: runId } : {}, 'Could not check sync status.')
      : undefined,
    onComplete: async () => {
      await runHeaderRefresh(false, { silentAutoReload: true });
    },
    onStateChange: (nextState) => {
      refreshNoticeState = nextState;
      renderRefreshNotice(document, refreshNoticeEl, refreshNoticeState);
      syncRefreshBtnVisual();
      if (nextState.text) announce.textContent = nextState.text;
    },
    ...(actions.pollScheduleMs ? { scheduleMs: actions.pollScheduleMs } : {}),
    ...(actions.updatedDismissMs !== undefined ? { updatedDismissMs: actions.updatedDismissMs } : {}),
    ...(actions.infoDismissMs !== undefined ? { infoDismissMs: actions.infoDismissMs } : {}),
  });

  function runHeaderRefresh(doRefresh = true, { silentAutoReload = false } = {}) {
    if (payload.package.preview === true) return;
    headerRefreshError = '';
    if (!silentAutoReload) {
      syncPoller.cancel({ clearNotice: true });
      announce.textContent = doRefresh ? 'Refreshing package with latest synced data…' : 'Reloading calibrated package…';
    }
    return runBusyTool(
      () => headerRefreshing,
      v => { headerRefreshing = v; },
      () => {
        const selArgs = selectionArgs();
        const isPinned = actions.pinnedVersion === true || payload.package.pinned_version === true;
        return ['run_package', versionedArgs({ view: activeViewId, params: payload.params, ...selArgs, ...(doRefresh ? { refresh: true } : {}) }, true, !isPinned), 'Could not refresh package.'];
      },
      (nextPayload) => {
        if (silentAutoReload) return;
        const notice = formatRefreshNotice(nextPayload?.refresh_outcome);
        if (!notice) {
          announce.textContent = doRefresh ? 'Package data refreshed.' : 'Calibration applied.';
        }
      },
      renderHeader,
      'Could not refresh package. Ask Claude to run it again.',
      { refreshActiveView: true, preserveSyncNotice: silentAutoReload },
    );
  }

  let headerSwitcherCleanup = null, headerMore = null, fullscreenBtnCtrl = null, editBtnCtrl = null, editCtrl = null, editInspector = null;
  const displayModeCtrl = normalizeDisplayModeControl(document, actions.displayMode);
  displayModeCtrl?.syncDoc();
  let lastCanFullscreen = Boolean(displayModeCtrl?.canFullscreen());

  function renderHeader() {
    headerSwitcherCleanup?.(); headerSwitcherCleanup = null;
    headerMore = null;
    rc(headerHost);
    const pkg = payload.package, theme = payload.theme, logoUri = safeLogoDataUri(theme?.logo_data_uri), brandName = str(theme?.brand_name, null);
    const isDemoPublic = payload.demo_public === true;
    clT(headerHost, 'is-demo-public', isDemoPublic);
    const brandRow = div('fo-masthead'), brandLeft = div('fo-masthead__left brand-row');
    if (!isDemoPublic || logoUri || brandName) {
      renderCustomOrForkOpsBrand(document, brandLeft, { logoUri, brandName, wordmarkUri: readWordmarkUri(document), logoAlt: brandName || pkg.title });
      ap(brandLeft, sp('/', 'fo-masthead__sep', { [AH]: 'true' }));
    }
    if (!pkg.preview && typeof actions.listPackages === T_FN && typeof actions.selectPackage === T_FN) {
      ap(brandLeft, mountPackageSwitcher(document, {
        currentSlug: pkg.name, listPackages: actions.listPackages, onSelect: actions.selectPackage,
        onOpenLibrary: actions.openLibrary, buttonLabel: pkg.title,
        onError: (msg) => { headerRefreshError = msg; renderHeader(); },
        registerCleanup: (fn) => { headerSwitcherCleanup = fn; },
      }).element);
    } else ap(brandLeft, el('h1', pkg.title, 'fo-masthead__title'));
    ap(brandLeft, sp(pkg.preview ? 'Preview' : pkg.version, pkg.preview ? 'version-pill is-preview' : 'version-pill'));
    if (payload.is_demo && !isDemoPublic) ap(brandLeft, sp('Demo', 'badge', { title: 'Sample demo data from HubSpot' }));
    if (payload.freshness?.stale === true) ap(brandLeft, sp('Stale', 'badge is-stale freshness-note', { title: 'Source data is stale' }));
    ap(brandRow, brandLeft);

    const headerActions = div('fo-masthead__right header-actions');

    editBtnCtrl = null;
    if (canEditPackage(payload)) {
      editBtnCtrl = createEditButton(document, {
        active: Boolean(editCtrl?.getState?.().active),
        onClick: () => { void editCtrl?.toggle(); },
      });
      ap(headerActions, editBtnCtrl.button);
    }

    if (openGoals) {
      const bd = payload.base_dashboard, ep = bd?.goals_entry_points || {}, gb = ep.goal_basis || payload.goal_basis;
      const isAdd = isOwnerLive() && !payload.demo_public && (ep.is_sample || gb === 'sample' || gb === 'missing' || bd?.header?.sample_goals || bd?.hero?.sample || bd?.hero?.action === 'goals');
      const gBtn = button(isAdd ? 'Add goals' : 'Goals', 'ghost-action goals-toolbar-button', { 'aria-haspopup': 'dialog', [AE]: String(goalsHost.isOpen()) });
      on(gBtn, CLK, () => { void openGoals({ focus: 'team', returnFocusEl: gBtn }); });
      ap(headerActions, gBtn);
    }

    manageBtnEl = null;
    if (canManagePackage(pkg)) {
      manageBtnEl = button('Manage', 'ghost-action manage-button', { 'aria-haspopup': 'dialog', [AE]: String(manageOpen) });
      on(manageBtnEl, CLK, () => { openManageDrawer(); actions.onManage?.(payload); });
      ap(headerActions, manageBtnEl);
    }

    refreshBtnEl = null;
    const updatedLbl = !pkg.preview ? formatUpdatedLabel(payload.freshness) : '';
    if (!pkg.preview && !payload.demo_public && hasTool()) {
      refreshBtnEl = createRefreshButton(document, headerRefreshing ? 'Refreshing…' : 'Refresh', headerRefreshing, updatedLbl ? 'Refresh · ' + updatedLbl : 'Sync latest HubSpot changes', () => { void runHeaderRefresh(); });
      syncRefreshBtnVisual();
      ap(headerActions, refreshBtnEl);
    }

    fullscreenBtnCtrl = null;
    if (displayModeCtrl?.canFullscreen()) {
      fullscreenBtnCtrl = createFullscreenButton(document, displayModeCtrl, { menuItem: true });
    }

    const more = createMoreMenu(document, {
      items: [fullscreenBtnCtrl?.button, createFeedbackItem(document, hasLink() ? actions.openLink : null)],
      meta: {
        updated: updatedLbl, updatedAt: payload.freshness?.hubspot_last_poll_at, updatedRelative: payload.freshness?.updated_relative,
        stale: payload.freshness?.stale === true,
        parts: [pkg.citation, pkg.parent ? 'from ' + pkg.parent : '', payload.pipeline_label, payload.as_of ? 'As of ' + payload.as_of : '', 'HubSpot · read-only'],
      },
    });
    if (more.hasContent) { ap(headerActions, more.wrap); headerMore = more; }

    if (headerActions.childElementCount) ap(brandRow, headerActions);
    ap(headerHost, brandRow);
    const subtitle = str(theme?.subtitle, null);
    if (subtitle) ap(headerHost, pEl(subtitle, 'pkg-subtitle'));
    refreshErrorEl.textContent = headerRefreshError; refreshErrorEl.hidden = !headerRefreshError;
    renderRefreshNotice(document, refreshNoticeEl, refreshNoticeState);
  }

  const isLazyViewDef = vDef => Boolean(vDef && (vDef.mode === 'blocks' || vDef.mode === 'editorial' || Object.keys(vDef.datasets || {}).length || vDef.query_refs?.length));
  const isViewScopedPayload = (p = payload) => Boolean((p?.views || []).some(isLazyViewDef));
  const needsLazyHydration = (vDef, p = payload) => Boolean(vDef && (isLazyViewDef(vDef) || isViewScopedPayload(p)));
  async function sendChatPrompt(prompt, triggerBtn = null) {
    if (!hasMsg()) return;
    await dispatchChatPrompt({
      doc: document, sendMessage: actions.sendMessage, prompt, triggerBtn,
      origLabel: triggerBtn ? triggerBtn.textContent : '', sentLabel: 'Sent to chat ↓',
      copyHost: promptCopyHost, announce, errNotice: err => errDetail(err, 'Could not send prompt to chat.'),
      onTimer: tid => sentTimers.add(tid),
      onCopiedNoBtn: () => {
        if (refreshNoticeState?.message) return;
        refreshNoticeEl.textContent = 'Copied prompt — paste in Claude chat.';
        refreshNoticeEl.hidden = false;
        const tid = setTimeout(() => {
          sentTimers.delete(tid);
          if (!refreshNoticeState?.message) { refreshNoticeEl.textContent = ''; refreshNoticeEl.hidden = true; }
        }, 3500);
        tid?.unref?.(); sentTimers.add(tid);
      },
    });
  }
  const makeFixBtn = (prompt, cls = 'fix-with-claude-btn') => {
    if (!hasMsg() || !isOwnerLive()) return null;
    const b = button('Fix with Claude', cls);
    on(b, CLK, () => { void sendChatPrompt(prompt, b); });
    return b;
  };
  const buildAlertBox = ({ cls = 'runtime-error-banner', msg, msgCls, actsCls = 'runtime-error-actions', btns = [], detailsMsg = '' }) => {
    const box = div(cls, { role: 'alert' }), acts = div(actsCls);
    ap(box, pEl(msg, msgCls));
    for (const b of btns) if (b) ap(acts, b);
    if (acts.childElementCount) ap(box, acts);
    if (detailsMsg) {
      const det = el('details', '', 'runtime-error-details');
      ap(det, el('summary', 'Error detail'), el('code', String(detailsMsg).slice(0, 300)));
      ap(box, det);
    }
    return box;
  };

  async function loadActiveLazyView(tabId, title, { refresh = false } = {}) {
    const tok = ++viewLoadToken, key = viewCacheKey(tabId);
    inlineIframes.clear(); activeIframe = null; activeFrameId = null; activeBlocksCtrl = null; activeBlocksSetCf = null; activeEditorialSetCf = null; activeFrameViewCtxFn = null;
    stageHost.classList.remove('is-native');
    rc(stageHost, pEl(`Loading ${title}…`, 'muted', { role: 'status' }));
    try {
      const viewArgs = { view_id: tabId, params: payload.params || {}, ...selectionArgs(), ...(refresh ? { refresh: true } : {}) };
      const nextViewPayload = await callUnpackedTool('run_package_view', versionedArgs(viewArgs), `Could not load view ${title}.`);
      if (tok !== viewLoadToken || activeViewId !== tabId) return;
      Object.assign(loadedGeoPacks, nextViewPayload.geo_packs || {});
      if (isArr(nextViewPayload.params_schema) && nextViewPayload.params_schema.length) {
        payload = { ...payload, params_schema: mergeParamsSchema(payload.params_schema, nextViewPayload.params_schema) };
      }
      mergeHealthFromResponse(nextViewPayload);
      viewCache.set(key, extractViewSlice(nextViewPayload));
      renderTabs();
      renderFilters();
      renderDriftBanner();
      mountStage();
      syncModelContext();
    } catch (err) {
      if (tok !== viewLoadToken || activeViewId !== tabId) return;
      const msg = errDetail(err, `Could not load view ${title}.`);
      const retryBtn = button('Retry', 'show-governed-toggle');
      on(retryBtn, CLK, () => { void loadActiveLazyView(tabId, title); });
      rc(stageHost, buildAlertBox({
        msg: `Could not load view '${title}': ${msg}`, msgCls: 'runtime-error-message',
        btns: [retryBtn, makeFixBtn(`Fix the view '${tabId}' in ForkOps package '${payload.package.name}' using patch_package. Error: ${msg}`)],
      }));
    }
  }

  async function selectTab(t) {
    if (activeViewId === t.id) return;
    activeViewId = t.id; viewLoadToken++;
    editCtrl?.syncActiveView(t.id);
    clearRuntimeError(); closeDealsDrawer(); closeViewsMenu(); renderTabs(); renderFilters(); renderDriftBanner(); syncModelContext();
    announce.textContent = 'Switched to view ' + t.title + '.';

    if (isForecastSurfaceActive(payload) && activeForecastCtrl) {
      activeForecastCtrl.setView(t.id);
      return;
    }
    const vDef = !t.native ? payload.views.find(v => v.id === t.id) : null, key = viewCacheKey(t.id);
    if (!t.native && needsLazyHydration(vDef) && !viewCache.has(key) && hasTool() && payload.package.preview !== true) {
      return void loadActiveLazyView(t.id, t.title);
    }
    const cached = viewCache.get(key);
    if (cached?.params_schema?.length) {
      payload = { ...payload, params_schema: mergeParamsSchema(payload.params_schema, cached.params_schema) };
      renderFilters();
    }
    mountStage();
  }

  function renderTabs() {
    rc(tabsHost);
    viewsMenuOpen = false; viewsMenuWrapEl = viewsMenuBtnEl = viewsMenuEl = null;
    const tabs = allTabs();
    if (tabs.length <= 1) return void (tabsHost.hidden = true);
    tabsHost.hidden = false;
    const rail = div('pkg-tabs-rail');
    for (const t of tabs) {
      const tab = button('', 'view-tab', {
        role: 'tab',
        'aria-selected': String(t.id === activeViewId),
        'data-view-id': t.id,
        'data-view-title': t.title,
        ...(t.baseMetric ? { 'data-base-metric': t.baseMetric } : {}),
      });
      ap(tab, sp(t.title));
      const badge = makeDriftBadge(viewHealth(t.id));
      if (badge) {
        tab.classList.add('has-drift');
        tab.title = badge.title;
        ap(tab, badge);
      }
      on(tab, CLK, () => { void selectTab(t); });
      ap(rail, tab);
    }
    ap(tabsHost, rail);

    if (tabs.length > 6) {
      const wrap = div('views-menu-wrap'), menuBtn = button('Views ▾', 'views-menu-btn', { 'aria-haspopup': 'menu', [AE]: 'false' });
      const menu = div('views-menu', { role: 'menu', [AL]: 'All views' });
      menu.hidden = true;
      for (const t of tabs) {
        const isCur = t.id === activeViewId;
        const item = button('', 'views-menu-item' + (isCur ? ' is-active' : ''), {
          role: 'menuitem', 'data-view-id': t.id, ...(isCur ? { 'aria-current': 'true' } : {}),
        });
        ap(item, sp(t.title));
        const mBadge = makeDriftBadge(viewHealth(t.id));
        if (mBadge) ap(item, mBadge);
        if (isCur) ap(item, sp('✓', 'sr-only'));
        on(item, CLK, () => { closeViewsMenu(); void selectTab(t); });
        ap(menu, item);
      }
      on(menuBtn, CLK, e => {
        stp(e);
        menu.hidden = !(viewsMenuOpen = !viewsMenuOpen);
        sa(menuBtn, AE, String(viewsMenuOpen));
        if (viewsMenuOpen) positionPopover(menuBtn, menu, { preferAlign: 'right' });
        else menu.style.left = menu.style.right = menu.style.maxWidth = '';
      });
      on(menuBtn, 'keydown', e => {
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
        pd(e);
        if (!viewsMenuOpen) {
          viewsMenuOpen = true; menu.hidden = false;
          sa(menuBtn, AE, 'true');
          positionPopover(menuBtn, menu, { preferAlign: 'right' });
        }
        const items = [...menu.querySelectorAll('.views-menu-item')];
        if (items.length) (e.key === 'ArrowDown' ? items[0] : items[items.length - 1]).focus?.();
      });
      on(menu, 'keydown', e => {
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return;
        const items = [...menu.querySelectorAll('.views-menu-item')];
        if (!items.length) return;
        pd(e);
        const cur = items.indexOf(items.includes(document.activeElement) ? document.activeElement : e.target);
        const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1
          : e.key === 'ArrowDown' ? (cur + 1) % items.length : (cur <= 0 ? items.length - 1 : cur - 1);
        items[next]?.focus?.();
      });
      ap(wrap, menuBtn, menu); ap(tabsHost, wrap);
      viewsMenuWrapEl = wrap; viewsMenuBtnEl = menuBtn; viewsMenuEl = menu;
    }
    const activeCustom = !isNativeActive() ? currentView() : null;
    if (activeCustom && (activeCustom.mode === 'blocks' || activeCustom.mode === 'editorial') && payload.package.role === 'owner' && !payload.package.preview && hasMsg()) {
      const editBtn = button('Edit with Claude', 'edit-with-claude-btn');
      on(editBtn, CLK, () => { void sendChatPrompt(`Edit view '${activeCustom.id}' in ForkOps package '${payload.package.name}' using patch_package.`, editBtn); });
      ap(tabsHost, editBtn);
    }
  }

  function isParamVisibleInView(param, viewId) {
    if (param.scope !== 'view') return true;
    if (isArr(param.views)) return param.views.includes(viewId);
    const vDef = payload.views.find(v => v.id === viewId);
    if (!vDef) return false;
    if (isArr(vDef.params) && vDef.params.includes(param.name)) return true;
    const token = `%(${param.name})s`, vd = activeViewData(), vDs = vDef.datasets || {};
    const refNames = new Set(isArr(vDef.query_refs) ? vDef.query_refs : []);
    for (const blk of vDef.blocks || []) {
      if (!blk || typeof blk !== 'object') continue;
      if (typeof blk.dataset === T_STR && blk.dataset && !Object.hasOwn(vDs, blk.dataset)) refNames.add(blk.dataset);
      if (isArr(blk.datasets)) for (const d of blk.datasets) if (typeof d === T_STR && d && !Object.hasOwn(vDs, d)) refNames.add(d);
      if (isArr(blk.query_refs)) for (const q of blk.query_refs) if (typeof q === T_STR && q) refNames.add(q);
      if (blk.kind === 'callout' && typeof blk.template === T_STR) {
        for (const m of blk.template.matchAll(/\{\{\s*((?:base:)?[a-zA-Z_][a-zA-Z0-9_]*)(?:\[\s*\d+\s*\])?\.[a-zA-Z_][a-zA-Z0-9_]*(?:\s*\|\s*[a-zA-Z0-9_]+)?\s*\}\}/g)) {
          if (!Object.hasOwn(vDs, m[1])) refNames.add(m[1]);
        }
      }
    }
    const isUnannotatedSandbox = vDef.mode !== 'blocks' && !Object.keys(vDs).length && !(isArr(vDef.query_refs) && vDef.query_refs.length);
    const refs = isUnannotatedSandbox
      ? Object.values({ ...(payload.queries || {}), ...(vd.queries || {}), ...(payload.datasets || {}), ...(vd.datasets || {}) })
      : [...refNames].map(r => vd.queries?.[r] || payload.queries?.[r] || vd.datasets?.[r] || payload.datasets?.[r]);
    return [...Object.values(vDs), ...refs].some(ds => typeof ds?.sql === T_STR && ds.sql.includes(token));
  }

  function renderFilters() {
    rc(filterHost);
    const visibleParams = (payload.params_schema || []).filter(p => isParamVisibleInView(p, activeViewId));
    if (!visibleParams.length) return void (filterHost.hidden = true);
    filterHost.hidden = false;
    const isPreview = payload.package.preview === true, form = el('form', '', 'filter-form');
    const fields = div('filter-fields'), viewGroup = div('filter-view-group'), controls = [];
    const previewNote = 'Save this package to run live filter refreshes';
    for (const param of visibleParams) {
      const field = el('label', '', 'filter-field'); ap(field, sp(param.label, 'filter-label'));
      const cur = Object.hasOwn(payload.params, param.name) ? payload.params[param.name] : param.value;
      let input;
      if (param.options?.length) {
        input = el('select', '', 'filter-input');
        const addOpt = (lbl, val, sel) => { const o = el('option', lbl); o.value = val; if (sel) o.selected = true; ap(input, o); };
        if (param.default === null && !param.options.some(o => o.value === '')) addOpt('Any', '', cur == null || cur === '');
        for (const opt of param.options) addOpt(opt.label, opt.value, cur != null && String(cur) === opt.value);
      } else if (param.type === 'boolean') input = mkInp('filter-checkbox', { type: 'checkbox', checked: Boolean(cur) });
      else input = mkInp('filter-input', { type: param.type === 'date' ? 'date' : param.type === 'number' ? 'number' : 'text', value: cur == null ? '' : String(cur), ...(param.type === 'number' ? { step: 'any' } : {}) });
      input.name = param.name; sa(input, AL, param.label);
      if (isPreview) { input.disabled = true; input.title = previewNote; } else if (filterLoading) input.disabled = true;
      ap(field, input); (param.scope === 'view' ? viewGroup : fields).append(field); controls.push({ param, input });
    }
    if (viewGroup.childElementCount) ap(fields, viewGroup);

    const actionsWrap = div('filter-actions'), applyBtn = button(filterLoading ? 'Refreshing…' : 'Apply', 'filter-apply'), resetBtn = button('Reset', 'filter-reset');
    applyBtn.disabled = resetBtn.disabled = isPreview || filterLoading;
    if (isPreview) { applyBtn.title = resetBtn.title = previewNote; ap(actionsWrap, applyBtn, resetBtn, sp('Preview only', 'filter-preview-note')); }
    else ap(actionsWrap, applyBtn, resetBtn);

    async function runFilterRefresh(nextParams) {
      if (isPreview) return;
      if (!hasTool()) { filterError = 'Live filter refresh is unavailable in this host. Showing current governed data.'; return renderFilters(); }
      const token = ++refreshToken;
      filterLoading = true; filterError = ''; renderFilters(); announce.textContent = 'Refreshing governed data…';
      try {
        const nextPayload = await callUnpackedTool('run_package', versionedArgs({ view: activeViewId, params: nextParams, ...selectionArgs() }), 'Server returned an error refreshing filters.');
        if (token !== refreshToken) return;
        applyPackagePayload(nextPayload); announce.textContent = 'Governed data refreshed.';
      } catch (err) {
        if (token !== refreshToken) return;
        filterLoading = false;
        const d = errDetail(err, '');
        filterError = (d ? `Could not refresh filters (${d.slice(0, 180)}). ` : 'Could not refresh filters. ') + 'Showing previous governed data.';
        renderFilters();
      }
    }
    function submitFilters() {
      if (isPreview || filterLoading) return;
      const updated = { ...(payload.params || {}) };
      try { for (const { param, input } of controls) updated[param.name] = coerceParamValue(param, input); }
      catch (err) { filterError = String(err?.message || 'Invalid filter value.'); return renderFilters(); }
      void runFilterRefresh(updated);
    }
    for (const { param, input } of controls) if (!isPreview) {
      if (param.options?.length || param.type === 'boolean') on(input, 'change', submitFilters);
      else on(input, 'keydown', e => { if (e.key === 'Enter') { pd(e); submitFilters(); } });
    }
    on(applyBtn, CLK, submitFilters);
    on(form, 'submit', e => { pd(e); submitFilters(); });
    on(resetBtn, CLK, () => { if (!isPreview && !filterLoading) { const d = {}; for (const p of payload.params_schema) d[p.name] = p.default; void runFilterRefresh(d); } });
    ap(form, fields, actionsWrap); ap(filterHost, form);
    if (filterError) ap(filterHost, pEl(filterError, 'filter-error', { role: 'alert' }));
  }

  function renderRawGovernedData(srcPayload = activeViewData()) {
    rc(rawDataHost, el('h2', 'Governed data tables', 'raw-data-heading'));
    const mEnt = Object.entries(srcPayload.starter_metrics || payload.starter_metrics || {});
    const qEnt = Object.entries({ ...payload.queries, ...srcPayload.queries, ...payload.datasets, ...srcPayload.datasets });
    const addSec = (t, items) => { if (items.length) { const s = div('raw-section'); ap(s, el('h3', t), ...items); ap(rawDataHost, s); } };
    addSec('Starter metrics', mEnt.map(([id, val]) => {
      const b = div('raw-block'); ap(b, el('h4', val?.title || id));
      if (typeof val?.headline === T_STR) ap(b, pEl(val.headline, 'raw-headline'));
      if (val?.rows?.length) ap(b, buildPlainTable(Object.keys(val.rows[0]).filter(k => k !== 'deal_ids' && k !== 'lineage'), val.rows));
      else if (val && typeof val === 'object') {
        const sr = Object.entries(val).filter(([k, v]) => k !== 'lineage' && k !== 'lineage_by_rep' && (typeof v !== 'object' || v === null)).map(([field, value]) => ({ field, value }));
        if (sr.length) ap(b, buildPlainTable(['field', 'value'], sr));
      }
      return b;
    }));
    addSec('Governed queries', qEnt.map(([name, q]) => {
      const b = div('raw-block'), rows = isArr(q?.rows) ? q.rows : [], n = typeof q?.row_count === 'number' ? q.row_count : rows.length;
      ap(b, el('h4', `${name} (${n} ${n === 1 ? 'row' : 'rows'}${q?.truncated ? ', truncated' : ''})`));
      const cols = q?.columns?.length ? q.columns : (rows[0] && typeof rows[0] === 'object' ? Object.keys(rows[0]) : []);
      ap(b, cols.length && rows.length ? buildPlainTable(cols, rows) : pEl('No rows returned.', 'muted'));
      return b;
    }));
    if (!mEnt.length && !qEnt.length) ap(rawDataHost, pEl('No governed metric or query rows were attached to this run.', 'muted'));
  }

  function buildPlainTable(columns, rows) {
    const scroll = div('table-scroll'), table = el('table'), thead = el('thead'), headRow = el('tr'), tbody = el('tbody');
    for (const col of columns) ap(headRow, el('th', String(col), '', { scope: 'col' }));
    ap(thead, headRow);
    for (const row of rows) {
      const tr = el('tr');
      for (const col of columns) ap(tr, el('td', formatCellValue(row && typeof row === 'object' ? row[col] : null)));
      ap(tbody, tr);
    }
    ap(table, thead, tbody); ap(scroll, table);
    return scroll;
  }

  function showRuntimeError(message) {
    lastRuntimeError = typeof message === T_STR ? message : '';
    syncModelContext(true);
    errorBanner.hidden = false;
    const toggle = button(rawDataVisible ? 'Hide governed data' : 'Show governed data', 'show-governed-toggle', { [AE]: String(rawDataVisible) });
    on(toggle, CLK, () => {
      rawDataVisible = !rawDataVisible;
      toggle.textContent = rawDataVisible ? 'Hide governed data' : 'Show governed data';
      sa(toggle, AE, String(rawDataVisible));
      rawDataHost.hidden = !rawDataVisible;
      if (rawDataVisible) renderRawGovernedData();
    });
    const box = buildAlertBox({
      cls: '',
      msg: 'This custom view hit a display error on current data. Ask Claude to fix it — your governed numbers are intact.',
      msgCls: 'runtime-error-message',
      btns: [toggle, makeFixBtn(`Fix the custom view '${activeViewId || 'unknown'}' in ForkOps package '${payload.package.name}' using patch_package.${lastRuntimeError ? ` Error: ${lastRuntimeError.slice(0, 240)}` : ''}`)],
      detailsMsg: message,
    });
    rc(errorBanner, ...box.childNodes);
  }

  function clearRuntimeError() {
    lastRuntimeError = ''; errorBanner.hidden = true; rc(errorBanner);
    rawDataVisible = false; rawDataHost.hidden = true; rc(rawDataHost);
  }

  function openSourceDeals(hubspotIds, title, viewData = activeViewData()) {
    const headingText = trimStr(title, 200) || 'Source deals';
    const fetchDealsPage = hasTool() && payload.package.preview !== true
      ? async (cleanIds, page) => extractToolJson(
          await actions.callServerTool({ name: 'get_package_deals', arguments: versionedArgs({ hubspot_ids: cleanIds, page }, false) }),
          'Could not load source deals.',
        )
      : undefined;

    openPackageDealsDrawer(document, dealsDrawer, {
      view, ariaLabel: headingText, headingText, hubspotIds,
      dealsById: viewData.deals_by_id || payload.deals_by_id || {},
      dealsTruncated: Boolean(viewData.deals_truncated ?? payload.deals_truncated),
      fetchDealsPage, openLink: actions.openLink, announce, onClose: closeDealsDrawer,
    });
  }

  const isForecastSurfaceActive = (p = payload) => shouldUseForecastSurface(p, {
    editModeActive: Boolean(editCtrl?.getState?.().active),
  });

  async function refreshForecastPayload({ force = false, scenario, params: nextParams } = {}) {
    if (!hasTool() || payload.package.preview === true) return null;
    const isPinned = actions.pinnedVersion === true || payload.package.pinned_version === true;
    const hasScenario = scenario !== undefined;
    const mergedParams = { ...(payload.params || {}), ...(nextParams || {}) };
    for (const k of Object.keys(mergedParams)) {
      if (mergedParams[k] === null || mergedParams[k] === undefined || mergedParams[k] === '') delete mergedParams[k];
    }
    const nextPayload = await callUnpackedTool(
      'run_package',
      versionedArgs(
        {
          view: activeViewId,
          params: mergedParams,
          ...selectionArgs(),
          ...(force ? { refresh: true } : {}),
          ...(hasScenario && scenario ? { scenario } : {}),
        },
        !hasScenario,
        !isPinned,
      ),
      'Could not refresh forecast.',
    );
    payload = nextPayload;
    syncCurrency(payload);
    viewCache.clear();
    loadedGeoPacks = { ...(payload.geo_packs || {}) };
    seedCacheFromPayload(payload);
    return nextPayload;
  }

  async function applyForecastEditedMeta(res) {
    if (!res?._meta?.package_v2_payload) return null;
    const nextPayload = await unpackPackageV2Payload(res._meta);
    if (!nextPayload) return null;
    payload = nextPayload;
    syncCurrency(payload);
    viewCache.clear();
    loadedGeoPacks = { ...(payload.geo_packs || {}) };
    seedCacheFromPayload(payload);
    return nextPayload;
  }

  function applyPackagePayload(nextPayload, { refreshActiveView = false, preserveSyncNotice = false, skipModelContext = false } = {}) {
    const prevWasNative = isNativeActive(), prevView = currentView();
    viewLoadToken++;
    const prevViewId = activeViewId, prevReqView = payload?.view_id || null;
    payload = nextPayload; syncCurrency(payload); viewCache.clear(); loadedGeoPacks = { ...(payload.geo_packs || {}) };
    const validTabIds = new Set(allTabs(payload).map(t => t.id));
    if (isForecastSurfaceActive(payload) && nextPayload?.view_id && nextPayload.view_id !== prevReqView && validTabIds.has(nextPayload.view_id)) {
      activeViewId = nextPayload.view_id;
    } else if (!validTabIds.has(activeViewId)) {
      activeViewId = initialActiveView(payload);
    }
    seedCacheFromPayload(payload);

    const nextIsNative = isNativeActive(), nextView = currentView();
    filterLoading = headerRefreshing = false; filterError = headerRefreshError = '';
    if (nextPayload?.refresh_outcome) syncPoller.startFromOutcome(nextPayload.refresh_outcome);
    else if (!preserveSyncNotice) syncPoller.cancel({ clearNotice: true });
    applyThemeVars(root, payload.theme);
    if (manageOpen && !canManagePackage(payload.package)) closeManageDrawer();
    if (editCtrl?.getState?.().active && !canEditPackage(payload)) editCtrl.exit();
    renderHeader(); renderDraftBanner(); renderWorkflowsBar(); renderScenariosBar(); renderTabs(); renderFilters(); renderDriftBanner(); renderRecentEditBar();
    if (!skipModelContext) syncModelContext();
    if (manageOpen) {
      manageDraftTitle = payload.package.title;
      if (manageRenameInEl) manageRenameInEl.value = payload.package.title;
      if (manageSubEl) manageSubEl.textContent = payload.package.title + ' · ' + payload.package.version;
      syncAppearanceDraftFromPayload();
      syncLayoutDraftFromPayload();
      syncManageLayoutTabLabel();
      if (manageTab === 'layout') renderManageBody();
    }
    if (rawDataVisible) renderRawGovernedData();
    if (isForecastSurfaceActive(payload)) {
      if (activeForecastCtrl) {
        activeForecastCtrl.updatePayload(payload);
        if (activeViewId !== prevViewId) activeForecastCtrl.setView(activeViewId);
      } else {
        clearRuntimeError();
        mountStage();
      }
      return;
    }
    if (!nextIsNative && nextView && needsLazyHydration(nextView, payload) && !viewCache.has(viewCacheKey(activeViewId, payload))
      && hasTool() && payload.package.preview !== true) {
      clearRuntimeError();
      void loadActiveLazyView(nextView.id, nextView.title || nextView.id, { refresh: refreshActiveView });
      return;
    }
    const normMode = v => (v?.mode === 'blocks' || v?.mode === 'editorial' ? v.mode : (isArr(v?.blocks) ? 'blocks' : 'sandbox'));
    const same = !nextIsNative && normMode(nextView) !== 'blocks' && !prevWasNative && prevView && nextView && normMode(prevView) !== 'blocks'
      && normMode(prevView) === normMode(nextView)
      && prevView.id === nextView.id && prevView.html === nextView.html && prevView.css === nextView.css && prevView.js === nextView.js
      && JSON.stringify(prevView.local_controls || []) === JSON.stringify(nextView.local_controls || []);
    if (same && activeIframe && iframeReady) activeIframe.contentWindow?.postMessage(innerDataEnvelope(activeViewData(), nextView, loadedGeoPacks, activeFrameViewCtxFn ? activeFrameViewCtxFn() : null), '*');
    else { clearRuntimeError(); mountStage(); }
  }

  function closeManageDrawer() {
    manageToken++;
    manageOpen = manageLoading = manageBusy = false;
    manageBackdrop?.remove();
    manageBackdrop = manageTitleEl = manageSubEl = manageRenameInEl = manageTabBtns = manageBodyEl = null;
    applyThemeVars(root, payload.theme);
    manageBtnEl?.setAttribute(AE, 'false');
    const target = manageReturnFocus?.isConnected ? manageReturnFocus : manageBtnEl;
    manageReturnFocus = null;
    safeFocus(target, { preventScroll: true });
  }

  async function callManageTool(name, args) {
    if (typeof actions.callServerTool !== T_FN) throw new Error('Unavailable in this host.');
    return extractToolJson(await actions.callServerTool({ name, arguments: args }));
  }

  async function runManageTask(isList, fallbackErr, fn) {
    if (!canManagePackage(payload.package) || !manageOpen) return;
    const tok = ++manageToken, stale = () => !manageOpen || tok !== manageToken;
    if (isList) manageLoading = true; else { manageBusy = true; manageNotice = ''; }
    manageError = ''; renderManageBody();
    try { await fn(stale); if (!stale()) { manageLoading = manageBusy = false; renderManageBody(); } }
    catch (err) { if (!stale()) { manageLoading = manageBusy = false; manageError = errDetail(err, fallbackErr); renderManageBody(); } }
  }

  const runManageAccess = (action, extra = {}) => runManageTask(action === 'list', 'Could not update access.', async (stale) => {
    const data = await callManageTool('manage_package_access', { package: payload.package.name, action, ...extra });
    if (stale()) return;
    if (isArr(data.members)) manageMembers = data.members;
    if (isArr(data.versions)) manageVersions = data.versions;
    if (str(data.active_version)) manageActiveVersion = data.active_version;
    const msg = trimStr(data.message);
    if (action === 'add') {
      const url = safeInviteUrl(data.invite_url);
      manageInvite = url ? { url, emailSent: data.email_sent === true, email: extra.email || '', copied: false, fallback: false } : null;
      manageNotice = url ? '' : (msg || ('Added ' + extra.email + '.'));
      manageDraftEmail = ''; manageDraftRole = 'viewer';
    } else if (action !== 'list') {
      if (action === 'remove' && manageInvite?.email === extra.email) manageInvite = null;
      manageNotice = msg;
    }
    if (action !== 'list') announce.textContent = manageNotice || 'Access updated.';
  });

  function runRename(nextTitle) {
    if (manageBusy) return;
    const cleaned = String(nextTitle || '').trim();
    if (!cleaned || cleaned.length > 128) { manageError = 'Package title must be 1–128 characters.'; return renderManageBody(); }
    return runManageTask(false, 'Could not rename package.', async (stale) => {
      const data = await callManageTool('rename_package', { package: payload.package.name, title: cleaned });
      if (stale()) return;
      const updatedTitle = str(data.title, cleaned);
      payload = { ...payload, package: { ...payload.package, title: updatedTitle } };
      manageDraftTitle = updatedTitle;
      if (manageRenameInEl) manageRenameInEl.value = updatedTitle;
      if (manageSubEl) manageSubEl.textContent = updatedTitle + ' · ' + payload.package.version;
      renderHeader();
      manageNotice = trimStr(data.message) || ('Renamed to ' + updatedTitle + '.');
      announce.textContent = manageNotice;
    });
  }

  function runSaveAppearance() {
    if (manageBusy) return;
    return runManageTask(false, 'Could not save appearance.', async (stale) => {
      if (!hasTool()) throw new Error('Unavailable in this host.');
      const base = THEME_PRESETS[appearPreset] || THEME_PRESETS[DEFAULT_THEME_PRESET];
      const norm = (h, b) => HEX_RE.test(h) && h.toLowerCase() !== b ? h.toLowerCase() : null;
      const nextPayload = await callUnpackedTool('customize_package', {
        package: payload.package.name,
        theme: {
          preset: appearPreset, accent: norm(appearAccent, base.accent), ink: norm(appearInk, base.ink), surface: norm(appearSurface, base.surface),
          subtitle: trimStr(appearSubtitle, 120) || null, brand_name: trimStr(appearBrandName, 64) || null,
          ...(appearLogoDirty ? { logo_data_uri: appearLogo || null } : {}),
        },
      }, 'Could not save appearance.');
      if (stale()) return;
      applyPackagePayload(nextPayload);
      manageActiveVersion = nextPayload.package.version;
      manageNotice = 'Appearance saved as ' + nextPayload.package.version + '.';
      announce.textContent = manageNotice;
    });
  }

  function runSetVersion(version) {
    if (manageBusy || !version) return;
    return runManageTask(false, 'Could not switch version.', async (stale) => {
      const data = await callManageTool('set_package_version', { package: payload.package.name, version });
      if (stale()) return;
      const nextVer = str(data.active_version, version);
      manageActiveVersion = nextVer;
      manageVersions = isArr(data.versions) ? data.versions : manageVersions.map(v => ({ ...v, is_active: v.version === nextVer }));
      manageNotice = trimStr(data.message) || ('Active version set to ' + nextVer + '.');
      renderManageBody();
      const runTok = ++refreshToken, runPkg = extra => actions.callServerTool({ name: 'run_package', arguments: { package: payload.package.name, version: nextVer, ...selectionArgs(), ...extra } });
      let runRes = await runPkg({ view: activeViewId });
      if (runTok !== refreshToken) return;
      if (runRes?.isError && activeViewId) { runRes = await runPkg({}); if (runTok !== refreshToken) return; }
      if (!runRes || runRes.isError) throw new Error(extractToolError(runRes, 'Set ' + nextVer + ', but refresh failed.'));
      const nextPayload = await unpackPackageV2Payload(runRes._meta);
      if (runTok !== refreshToken) return;
      applyPackagePayload(nextPayload);
      announce.textContent = 'Switched to ' + nextVer + '.';
    });
  }

  function renderAppearanceTab() {
    const form = el('form', '', 'appear-form'); form.noValidate = true;
    const { paletteWrap, colorWrap } = buildPresetAndColorControls(document, {
      preset: appearPreset, colors: { accent: appearAccent, ink: appearInk, surface: appearSurface }, busy: manageBusy, cls: { radioRole: true },
      onPreset: (k, p) => { appearPreset = k; appearAccent = p.accent; appearInk = p.ink; appearSurface = p.surface; previewDraftTheme(); renderManageBody(); },
      onColor: (t, hex) => { if (t === 'accent') appearAccent = hex; else if (t === 'ink') appearInk = hex; else if (t === 'surface') appearSurface = hex; previewDraftTheme(); },
    });
    const logoCtrl = buildLogoControls(document, view, {
      logoUri: appearLogo, busy: manageBusy, previewClass: '', rowClass: 'logo-upload-row', removeClass: 'logo-remove-btn',
      onUri: (uri) => { if (manageOpen) { manageError = ''; appearLogo = uri; appearLogoDirty = true; renderManageBody(); } },
      onError: (err) => { if (manageOpen) { manageError = errDetail(err, 'Could not load logo image.'); renderManageBody(); } },
      onRemove: () => { appearLogo = null; appearLogoDirty = true; renderManageBody(); },
    });
    if (appearLogo) logoCtrl.row.prepend(el('img', '', 'appear-logo-preview', { src: appearLogo, alt: 'Current logo' }));
    const mkTextField = (lbl, name, maxLength, placeholder, value, onCh) => {
      const f = el('label', '', 'appear-text-field'), i = mkInp('filter-input', { type: 'text', name, maxLength, placeholder, value, disabled: manageBusy }, { [AL]: lbl });
      on(i, 'input', () => onCh(i.value));
      on(i, 'keydown', e => { if (e.key === 'Enter') { pd(e); void runSaveAppearance(); } });
      ap(f, sp(lbl + ' (optional)', 'filter-label'), i);
      return f;
    };
    const saveBtn = button(manageBusy ? 'Saving…' : 'Save appearance', 'filter-apply manage-save-appearance');
    saveBtn.disabled = manageBusy;
    on(saveBtn, CLK, () => { void runSaveAppearance(); });
    on(form, 'submit', e => { pd(e); void runSaveAppearance(); });
    ap(form, 
      paletteWrap, colorWrap, pEl('Logo (PNG, JPEG, or WebP, max 48 KB)', 'appear-label'), logoCtrl.row,
      mkTextField('Brand label', 'brand_name', 64, 'e.g. Acme Revenue', appearBrandName, v => { appearBrandName = v; }),
      mkTextField('Subtitle', 'subtitle', 120, 'e.g. Q4 Board Briefing', appearSubtitle, v => { appearSubtitle = v; }),
      saveBtn,
    );
    ap(manageBodyEl, form);
  }

  const syncLayoutDraftFromPayload = () => { layoutDraft = new Map(); };

  function collectLayoutItems(p = payload) {
    const items = [], isRp = p.extends === RP_EXT && !hasComposablePulseView(p);
    if (isRp) {
      const bl = effectiveBaseLayout(p);
      items.push({ grp: 'Overview', key: 'base_story', label: 'Story summary', vis: bl.storyVisible, ch: v => ({ kind: 'base_story', hidden: !v }) });
      for (const k of BASE_KPI_IDS) items.push({ grp: 'Overview', key: 'base_kpi:' + k, label: LAYOUT_LABELS[k], vis: !bl.hiddenKpis.has(k), ch: v => ({ kind: 'base_kpi', id: k, hidden: !v }) });
      for (const m of BASE_SEC_IDS) {
        const vis = bl.visibleSections.has(m);
        items.push({ grp: 'Sections & views', key: 'base_section:' + m, label: LAYOUT_LABELS[m], vis, isView: true, tag: (m === 'coverage' || m === 'sales_trends') && !vis ? 'optional' : '', ch: v => ({ kind: 'base_section', id: m, hidden: !v }) });
      }
    }
    const vGrp = isRp ? 'Sections & views' : 'Views';
    for (const v of p.views || []) {
      items.push({ grp: vGrp, key: 'view:' + v.id, label: v.title, vis: v.hidden !== true, isView: true, tag: isRp ? 'custom' : '', ch: val => ({ kind: 'view', id: v.id, hidden: !val }) });
      if (v.mode !== 'blocks' || !v.blocks?.length) continue;
      for (const b of v.blocks) {
        if (!b?.id) continue;
        const bk = `${v.id}::${b.id}`;
        const bLabel = b.title || (b.kind === 'native_story' ? 'Story summary' : b.kind === 'native_kpi_strip' ? 'Key metrics' : LAYOUT_LABELS[b.metric] || b.card || b.metric || b.id);
        items.push({ grp: 'Blocks · ' + v.title, key: 'block:' + bk, label: bLabel, vis: b.hidden !== true, ch: val => ({ kind: 'block', view_id: v.id, id: b.id, hidden: !val }) });
        if (b.kind === 'kpi_strip' && isArr(b.items) && b.items.some((it, i) => it?.hidden === true || layoutDraft?.get(`block_kpi:${bk}::${i}`) === false)) {
          b.items.forEach((it, i) => items.push({
            grp: 'Blocks · ' + v.title, key: `block_kpi:${bk}::${i}`, label: it?.label || it?.field || `KPI ${i + 1}`,
            vis: it?.hidden !== true, indent: true, ch: val => ({ kind: 'block_kpi', view_id: v.id, block_id: b.id, index: i, hidden: !val }),
          }));
        }
      }
    }
    return items;
  }

  function syncManageLayoutTabLabel() {
    const tb = manageTabBtns?.find(b => b.getAttribute('data-manage-tab') === 'layout');
    if (!tb) return;
    const n = hiddenLayoutSummary().count;
    tb.textContent = n > 0 ? `Layout (${n})` : 'Layout';
  }

  const buildLayoutChange = (t, hidden) => (
    t.kind === 'base_story' ? { kind: 'base_story', hidden }
      : t.kind === 'block' ? { kind: 'block', view_id: t.view_id, id: t.id, hidden }
      : t.kind === 'block_kpi' ? { kind: 'block_kpi', view_id: t.view_id, block_id: t.block_id, index: t.index, hidden }
      : { kind: t.kind, id: t.id, hidden }
  );

  function canHideLayoutTarget(t) {
    if (!isOwnerLive() || !hasTool()) return false;
    const visCustom = (payload.views || []).filter(v => v.hidden !== true).length;
    if (t.kind === 'base_section') return visCustom > 0 || effectiveBaseLayout().visibleSections.size > 1;
    if (t.kind === 'view') return visCustom + (hasImplicitBaseTab() ? 1 : 0) > 1;
    return ['base_story', 'base_kpi', 'block', 'block_kpi'].includes(t.kind);
  }

  const layoutToast = createUndoToast(document, root);

  async function runLayoutUpdate({ changes = null, reset = false, label = '', undoChanges = null, optimisticNode = null, fromManage = false, toastMsg = '' } = {}) {
    if (layoutBusy || !isOwnerLive() || !hasTool() || (!reset && !changes?.length)) return;
    const tok = ++refreshToken;
    layoutBusy = true;
    if (fromManage) { manageBusy = true; manageError = manageNotice = ''; renderManageBody(); } else headerRefreshError = '';
    const prevH = optimisticNode ? optimisticNode.hidden : null;
    if (optimisticNode) optimisticNode.hidden = true;
    try {
      const res = await actions.callServerTool({
        name: 'update_package_layout',
        arguments: { package: payload.package.name, ...(reset ? { reset: true } : { changes }), view: activeViewId, params: payload.params || {}, ...selectionArgs() },
      });
      if (tok !== refreshToken) return;
      if (!res || res.isError) throw new Error(extractToolError(res, 'Could not update layout.'));
      const nextPayload = await unpackPackageV2Payload(res._meta);
      if (tok !== refreshToken) return;
      layoutBusy = false; if (fromManage) manageBusy = false;
      applyPackagePayload(nextPayload);
      const isDraft = nextPayload.draft?.is_draft === true, scNote = trimStr(res.structuredContent?.note);
      if (fromManage) {
        manageActiveVersion = nextPayload.package.version;
        if (!isDraft && res.structuredContent?.changed === true && VERSION_RE.test(manageActiveVersion)) {
          manageVersions = [
            { version: manageActiveVersion, note: scNote || 'Updated layout', created_at: new Date().toISOString(), is_active: true },
            ...manageVersions.filter(v => v && v.version !== manageActiveVersion).map(v => ({ ...v, is_active: false })),
          ];
        }
        manageNotice = isDraft ? `${scNote || 'Layout changes'} · Staged to draft.` : `${scNote || 'Layout saved'} (${nextPayload.package.version}).`;
        renderManageBody(); announce.textContent = manageNotice;
      } else if (undoChanges) {
        const msg = `${toastMsg || `Hid “${label}”`}${isDraft ? ' · Staged to draft' : ''}`;
        layoutToast.show({ message: msg, onUndo: () => { void runLayoutUpdate({ changes: undoChanges, label }); }, onManage: canManagePackage(nextPayload.package) ? () => openManageDrawer('layout') : undefined });
        announce.textContent = msg;
      } else {
        const msg = toastMsg ? `${toastMsg}${isDraft ? ' · Staged to draft' : ''}` : (reset ? 'Restored default layout.' : `Restored “${label}”`);
        layoutToast.show({ message: msg, durationMs: 3500 }); announce.textContent = msg;
      }
    } catch (err) {
      if (tok !== refreshToken) return;
      layoutBusy = false;
      if (optimisticNode && prevH !== null) optimisticNode.hidden = prevH;
      const msg = errDetail(err, 'Could not update layout.');
      if (fromManage) { manageBusy = false; manageError = msg; renderManageBody(); } else { headerRefreshError = msg; renderHeader(); }
      announce.textContent = msg;
    }
  }

  function renderLayoutTab() {
    if (!layoutDraft) syncLayoutDraftFromPayload();
    const form = el('form', '', 'layout-form'); form.noValidate = true;
    const items = collectLayoutItems(), groups = new Map();
    for (const it of items) (groups.get(it.grp) || groups.set(it.grp, []).get(it.grp)).push(it);
    const curVal = it => (layoutDraft.has(it.key) ? layoutDraft.get(it.key) : it.vis);
    for (const [titleText, list] of groups) {
      const grp = div('layout-group'); ap(grp, el('h3', titleText, 'layout-group-title'));
      for (const it of list) {
        const row = el('label', '', 'layout-toggle-row' + (it.indent ? ' is-indented' : ''));
        const cb = mkInp('filter-checkbox', { type: 'checkbox', checked: curVal(it), disabled: manageBusy || layoutBusy });
        sa(cb, 'data-layout-key', it.key);
        on(cb, 'change', () => { layoutDraft.set(it.key, Boolean(cb.checked)); renderManageBody(); });
        ap(row, cb, sp(it.label, 'layout-toggle-label'));
        if (it.tag) ap(row, sp(it.tag, 'layout-toggle-tag'));
        ap(grp, row);
      }
      ap(form, grp);
    }
    const pending = items.filter(it => curVal(it) !== it.vis).map(it => it.ch(curVal(it)));
    const validVis = items.filter(it => it.isView).some(curVal);
    if (!validVis) ap(form, pEl('At least one view or section must stay visible.', 'manage-error', { role: 'alert' }));
    const acts = div('layout-actions');
    const saveBtn = button(manageBusy ? 'Saving…' : 'Save layout', 'filter-apply manage-save-layout');
    saveBtn.disabled = manageBusy || layoutBusy || !pending.length || !validVis;
    const submitSave = () => { if (!saveBtn.disabled) void runLayoutUpdate({ changes: pending, fromManage: true }); };
    on(saveBtn, CLK, submitSave); on(form, 'submit', e => { pd(e); submitSave(); });
    ap(acts, saveBtn);
    if (hiddenLayoutSummary().hasCustomLayout) {
      const resetBtn = button('Restore defaults', 'filter-reset manage-reset-layout');
      resetBtn.disabled = manageBusy || layoutBusy;
      on(resetBtn, CLK, () => { if (!resetBtn.disabled) void runLayoutUpdate({ reset: true, fromManage: true }); });
      ap(acts, resetBtn);
    }
    ap(form, acts, pEl('Tip: Right-click any metric, section, block, or tab to hide or tweak it directly.', 'muted layout-tip'));
    ap(manageBodyEl, form);
  }

  function renderManageBody() {
    if (!manageOpen || !manageBodyEl) return;
    rc(manageBodyEl);
    syncManageLayoutTabLabel();
    for (const tb of manageTabBtns || []) sa(tb, 'aria-selected', String(tb.getAttribute('data-manage-tab') === manageTab));
    if (manageError) ap(manageBodyEl, pEl(manageError, 'manage-error', { role: 'alert' }));
    if (manageNotice) ap(manageBodyEl, pEl(manageNotice, 'manage-notice', { role: 'status' }));
    if (manageLoading && manageTab !== 'appearance' && manageTab !== 'layout') return void ap(manageBodyEl, pEl('Loading…', 'muted'));
    if (manageTab === 'appearance') return void renderAppearanceTab();
    if (manageTab === 'layout') return void renderLayoutTab();

    const mBtn = (label, cls, attrs, locked, tip, fn) => {
      const b = button(label, cls, attrs); b.disabled = manageBusy || locked;
      if (locked && tip) b.title = tip;
      on(b, CLK, fn);
      return b;
    };

    if (manageTab === 'people') {
      const form = el('form', '', 'manage-add-form'); form.noValidate = true;
      const emailIn = mkInp('filter-input', { type: 'email', name: 'email', placeholder: 'name@company.com', autocomplete: 'off', value: manageDraftEmail, disabled: manageBusy }, { [AL]: 'Email address' });
      on(emailIn, 'input', () => { manageDraftEmail = emailIn.value; });
      const roleSel = el('select', '', 'filter-input', { [AL]: 'Role' });
      roleSel.name = 'role'; roleSel.disabled = manageBusy;
      for (const [val, label] of [['viewer', 'Viewer'], ['owner', 'Owner']]) {
        const opt = el('option', label); opt.value = val; opt.selected = manageDraftRole === val; ap(roleSel, opt);
      }
      on(roleSel, 'change', () => { manageDraftRole = roleSel.value === 'owner' ? 'owner' : 'viewer'; });

      const submitAdd = () => {
        if (manageBusy) return;
        const email = emailIn.value.trim().toLowerCase(), role = roleSel.value === 'owner' ? 'owner' : 'viewer';
        manageDraftEmail = emailIn.value; manageDraftRole = role;
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { manageError = 'Enter a valid email address.'; return renderManageBody(); }
        void runManageAccess('add', { email, role });
      };
      on(emailIn, 'keydown', e => { if (e.key === 'Enter') { pd(e); submitAdd(); } });
      const addBtn = mBtn(manageBusy ? 'Working…' : 'Add', 'filter-apply manage-add-btn', {}, false, '', submitAdd);
      on(form, 'submit', e => { pd(e); submitAdd(); });
      ap(form, emailIn, roleSel, addBtn);
      ap(manageBodyEl, form);

      if (manageInvite) {
        const inv = manageInvite, strip = div('manage-invite-strip', { role: 'status' }), head = div();
        ap(head, el('strong', inv.emailSent ? 'Invite sent' : 'Invite link ready'));
        if (inv.email) ap(head, sp(inv.email, 'muted'));
        const copyBtn = button(inv.copied ? 'Copied' : 'Copy invite link', 'manage-copy-btn');
        on(copyBtn, CLK, () => copyToClipboardOrFallback(
          view, inv.url,
          () => { if (manageOpen && manageInvite === inv) { inv.copied = true; inv.fallback = false; announce.textContent = 'Invite link copied.'; renderManageBody(); } },
          () => { if (manageOpen && manageInvite === inv) { inv.copied = false; inv.fallback = true; renderManageBody(); const box = manageBodyEl?.querySelector('.manage-copy-input'); safeFocus(box, { preventScroll: true }); box?.select?.(); } },
        ));
        ap(strip, head, copyBtn);
        if (inv.fallback) ap(strip, pEl('Copy link below:', 'muted'), mkInp('manage-copy-input', { type: 'text', readOnly: true, value: inv.url }, { [AL]: 'Invite link' }));
        ap(manageBodyEl, strip);
      }

      if (!manageMembers.length) return void ap(manageBodyEl, pEl('No members yet.', 'muted'));
      const activeOwners = manageMembers.filter(m => m?.role === 'owner' && m.status === 'active').length, list = el('ul', '', 'manage-members-list');
      for (const m of manageMembers) {
        if (!m || typeof m !== 'object') continue;
        const email = str(m.email), isOwner = m.role === 'owner', isPending = m.status === 'pending', isCreator = m.is_workspace_creator === true;
        const locked = isCreator || (isOwner && !isPending && activeOwners <= 1);
        const tip = isCreator ? 'Workspace creator' : 'Last active owner', nextRole = isOwner ? 'viewer' : 'owner';
        const row = el('li', '', 'manage-row'), meta = div(), badges = div(), acts = div();
        ap(badges, sp(isOwner ? 'Owner' : 'Viewer', isOwner ? 'badge is-owner' : 'badge'));
        if (isPending) ap(badges, sp('Pending', 'badge is-pending'));
        if (isCreator) ap(badges, sp('Creator', 'badge'));
        ap(meta, sp(email, 'manage-email'), badges);
        ap(acts, 
          mBtn(isOwner ? 'Make viewer' : 'Make owner', 'manage-role-toggle', { 'data-email': email, 'data-next-role': nextRole, [AL]: 'Change ' + email + ' to ' + nextRole }, locked, tip, () => { if (!manageBusy && !locked && email) void runManageAccess('update_role', { email, role: nextRole }); }),
          mBtn('Remove', 'is-danger manage-remove-btn', { 'data-email': email, [AL]: 'Remove ' + email }, locked, tip, () => { if (!manageBusy && !locked && email) void runManageAccess('remove', { email }); }),
        );
        ap(row, meta, acts); ap(list, row);
      }
      return void ap(manageBodyEl, list);
    }

    if (!manageVersions.length) return void ap(manageBodyEl, pEl('No saved versions.', 'muted'));
    const vList = el('ul', '', 'manage-versions-list');
    for (const v of manageVersions) {
      if (!v || typeof v !== 'object') continue;
      const ver = str(v.version), isActive = v.is_active === true || (v.is_active === undefined && ver === manageActiveVersion);
      const row = el('li', '', 'manage-row'), meta = div(), head = div(), acts = div();
      ap(head, el('strong', ver));
      const stamp = formatManageTimestamp(v.created_at);
      if (stamp) ap(head, sp(stamp, 'muted'));
      ap(meta, head);
      if (typeof v.note === T_STR && v.note.trim()) ap(meta, pEl(v.note.trim()));
      ap(acts, isActive ? sp('Active', 'version-pill is-preview manage-active-pill') : mBtn('Set active', 'manage-set-active', { 'data-version': ver }, false, '', () => { if (!manageBusy && ver) void runSetVersion(ver); }));
      ap(row, meta, acts); ap(vList, row);
    }
    ap(manageBodyEl, vList);
  }

  function openManageDrawer(initialTab = 'people') {
    if (!canManagePackage(payload.package)) return;
    const targetTab = ['people', 'appearance', 'layout', 'versions'].includes(initialTab) ? initialTab : 'people';
    if (manageOpen) {
      if (manageTab !== targetTab) { manageTab = targetTab; manageError = manageNotice = ''; renderManageBody(); }
      return void safeFocus(manageTitleEl, { preventScroll: true });
    }
    manageReturnFocus = document.activeElement;
    manageTab = targetTab; manageLoading = true; manageBusy = false;
    manageError = manageNotice = manageDraftEmail = '';
    manageDraftRole = 'viewer'; manageDraftTitle = payload.package.title;
    manageMembers = []; manageVersions = []; manageActiveVersion = payload.package.version; manageInvite = null;
    syncAppearanceDraftFromPayload();
    syncLayoutDraftFromPayload();

    const { backdrop, drawer, heading, sub } = mountSlideDrawer(document, root, {
      backdropClass: 'manage-backdrop', drawerClass: 'manage-drawer', headTag: 'header',
      titleId: 'manage-drawer-title', titleTag: 'h2', titleText: 'Manage', subTag: 'span', subClass: 'muted',
      subText: payload.package.title + ' · ' + payload.package.version, closeClass: 'text-button manage-close', onClose: closeManageDrawer,
    });

    const renameForm = el('form', '', 'manage-rename-form'); renameForm.noValidate = true;
    const renameIn = mkInp('filter-input manage-rename-input', { type: 'text', name: 'title', maxLength: 128, value: manageDraftTitle }, { [AL]: 'Package title' });
    on(renameIn, 'input', () => { manageDraftTitle = renameIn.value; });
    const renameBtn = button('Rename', 'manage-rename-btn');
    const submitRename = () => { void runRename(renameIn.value); };
    on(renameIn, 'keydown', e => { if (e.key === 'Enter') { pd(e); submitRename(); } });
    on(renameBtn, CLK, submitRename);
    on(renameForm, 'submit', e => { pd(e); submitRename(); });
    ap(renameForm, renameIn, renameBtn);

    const tabs = el('nav', '', '', { role: 'tablist', [AL]: 'Manage sections' });
    const hidCount = hiddenLayoutSummary().count;
    const tabBtns = [
      ['people', 'People'],
      ['appearance', 'Appearance'],
      ['layout', hidCount > 0 ? `Layout (${hidCount})` : 'Layout'],
      ['versions', 'Versions'],
    ].map(([id, label]) => {
      const tb = button(label, 'view-tab manage-tab', { role: 'tab', 'data-manage-tab': id, 'aria-selected': String(id === manageTab) });
      on(tb, CLK, () => {
        if (manageTab !== id) {
          manageTab = id; manageError = manageNotice = '';
          if (id === 'layout') syncLayoutDraftFromPayload();
          renderManageBody();
        }
      });
      ap(tabs, tb);
      return tb;
    });

    const body = el('section');
    ap(drawer, renameForm, tabs, body);
    manageBackdrop = backdrop; manageTitleEl = heading; manageSubEl = sub;
    manageRenameInEl = renameIn; manageTabBtns = tabBtns; manageBodyEl = body;
    manageOpen = true; ap(root, backdrop);
    manageBtnEl?.setAttribute(AE, 'true');
    renderManageBody();
    safeFocus(heading, { preventScroll: true });
    void runManageAccess('list');
  }

  function resolvedNativeTheme() {
    if (!payload.theme) return payload.base_dashboard?.theme || null;
    return {
      preset: Object.hasOwn(THEME_PRESETS, payload.theme.preset) ? payload.theme.preset : DEFAULT_THEME_PRESET,
      colors: resolvedThemeColors(payload.theme),
      brand_name: str(payload.theme.brand_name, null) || null,
      subtitle: str(payload.theme.subtitle, null) || null,
      logo_data_uri: safeLogoDataUri(payload.theme.logo_data_uri),
    };
  }

  const loadNativeMovementRange = !payload.package.preview && hasTool()
    ? async ({ start_date, end_date, period }) => {
        const toolArgs = { start_date, end_date, package: payload.package.name };
        if (typeof period === T_STR && period) toolArgs.period = period;
        return callJsonTool('get_pipeline_movement_range', toolArgs, 'Could not load custom date range.');
      }
    : undefined;

  const mountNativeDash = (containerEl, extraData, extraActions) => {
    const h = div('native-dashboard-host');
    rc(containerEl, h);
    renderDashboardCore(document, h, {
      schema_version: 1, contract: { schema_version: 1, metrics: {} },
      template: { language: 'forkops-slots@v1', layout: 'pulse-grid', slots: [] },
      cards: {}, header: undefined, theme: resolvedNativeTheme(), is_owner: payload.package.role === 'owner', demo_public: payload.demo_public === true, goals_entry_points: payload.base_dashboard?.goals_entry_points, ...extraData,
    }, { embedded: true, singleCard: true, openLink: actions.openLink, openGoals, ...extraActions });
  };

  function mountNativeStoryBlock(containerEl, block, viewData, viewDef = null) {
    const baseDash = viewData.base_dashboard || payload.base_dashboard;
    if (!baseDash?.hero) return void ap(containerEl, el('div', 'Story summary unavailable.', 'fv-empty'));
    const ct = trimStr(block?.title, 128), cs = trimStr(block?.subtitle, 500);
    const hasCov = isArr(viewDef?.blocks) && viewDef.blocks.some(b => b && !b.hidden && b.kind === 'native_card' && ((str(b.card) || b.metric || '').startsWith(RP_PFX) ? (str(b.card) || b.metric || '').slice(16) : (str(b.card) || b.metric || '')) === 'coverage');
    mountNativeDash(containerEl, {
      hero: {
        ...baseDash.hero,
        ...(block?.show_assumptions === false ? { assumptions: undefined } : {}),
        ...(ct ? { label_role: ct, label_subject: '' } : {}),
      },
      ...(block?.show_signals && isArr(baseDash.attention_signals) ? { attention_signals: baseDash.attention_signals } : {}),
      ...(block?.show_recommendations && isOwnerLive() && isArr(baseDash.recommended_views) ? { recommended_views: baseDash.recommended_views } : {}),
      ...(block?.show_calibration !== false && isOwnerLive() && baseDash.calibration ? { calibration: baseDash.calibration } : {}),
      ...(baseDash.semantic_profile ? { semantic_profile: baseDash.semantic_profile } : {}),
    }, {
      hasCoverageCard: hasCov,
      sendMessage: actions.sendMessage,
      ...(isOwnerLive() && hasTool() ? { saveCalibration: async (patch) => { await callJsonTool('save_workspace_profile', { ...patch, confirm: true }, 'Could not save calibration.'); await runHeaderRefresh(false); } } : {}),
    });
    if (cs) containerEl.querySelector('.fo-story__top')?.after(pEl(cs, 'fo-support fo-story__custom-sub'));
  }

  function mountNativeKpiStripBlock(containerEl, block, viewData, viewDef = null) {
    const baseDash = viewData.base_dashboard || payload.base_dashboard;
    let kpis = isArr(baseDash?.executive_kpis) ? baseDash.executive_kpis : [];
    if (isArr(block?.kpis)) { const byId = new Map(kpis.map(k => [k.id, k])); kpis = block.kpis.map(id => byId.get(id)).filter(Boolean); }
    else if (block?.hidden_kpis?.length) { const hide = new Set(block.hidden_kpis); kpis = kpis.filter(k => !hide.has(k.id)); }
    if (!kpis.length) return void ap(containerEl, el('div', 'Key metrics unavailable.', 'fv-empty'));
    const mountedMetrics = new Set();
    for (const b of isArr(viewDef?.blocks) ? viewDef.blocks : []) {
      if (!b || b.hidden === true || b.kind !== 'native_card') continue;
      const raw = str(b.card) || (b.metric || '');
      const m = raw.startsWith(RP_PFX) ? raw.slice(16) : raw;
      if (m) mountedMetrics.add(m);
    }
    mountNativeDash(containerEl, { executive_kpis: kpis }, {
      canFocusMetric: viewDef ? (metric) => mountedMetrics.has(metric) : undefined,
      onFocusMetric: (metric) => {
        const target = stageHost.querySelector(`[data-metric="${metric}"]`);
        if (!target) return;
        target.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
        target.classList.remove('is-kpi-focus');
        void target.offsetWidth;
        target.classList.add('is-kpi-focus');
        sa(target, 'data-kpi-focused', 'true');
        announce.textContent = 'Showing ' + (target.querySelector('h2')?.textContent || metric) + '.';
      },
    });
    const ct = trimStr(block?.title, 128), cs = trimStr(block?.subtitle, 500);
    if (ct || cs) {
      const hdr = div('fo-native-head');
      if (ct) { const lbl = sp('', 'fo-label'); ap(lbl, el('b', ct)); ap(hdr, lbl); }
      if (cs) ap(hdr, pEl(cs, 'fo-support'));
      containerEl.querySelector('.native-dashboard-host')?.prepend(hdr);
    }
  }

  function mountNativeCardBlock(containerEl, block, viewData) {
    const rawId = str(block?.card) || (block?.metric || '');
    const m = rawId.startsWith(RP_PFX) ? rawId.slice(16) : rawId;
    const cardObj = viewData.base_dashboard?.cards?.[m] || viewData.starter_cards?.[m] || payload.base_dashboard?.cards?.[m] || payload.starter_cards?.[m];
    if (!m || !cardObj) return void ap(containerEl, el('div', `Native card (${m || 'starter'}) unavailable.`, 'fv-empty'));
    const disp = block.display || 'both', lay = ['auto', 'stacked', 'side_by_side'].includes(block.layout) ? block.layout : undefined, ct = trimStr(block?.title, 128), cs = trimStr(block?.subtitle, 500);
    mountNativeDash(containerEl, {
      contract: { schema_version: 1, metrics: { [m]: { definition_version: `${RP_EXT}:${m}` } } },
      template: { language: 'forkops-slots@v1', layout: 'pulse-grid', slots: [{ metric: m, display: disp, ...(lay ? { layout: lay } : {}) }], html: `<main class="pulse-grid"><section data-metric="${m}" data-display="${disp}"></section></main>` },
      cards: {
        [m]: {
          charts: [], ...cardObj,
          ...(ct ? { title: ct, label_role: ct, label_subject: '', custom_title: ct } : {}),
          ...(cs ? { support: cs, custom_support: cs } : {}),
          table: isArr(cardObj.table?.rows) ? cardObj.table : { columns: [], rows: [] },
        },
      },
    }, { loadMovementRange: loadNativeMovementRange });
  }

  function readShellCssBundle() {
    const t = id => document.getElementById(id), iEl = t('forkops-inner-css');
    return {
      fontCss: t('forkops-font')?.textContent || '',
      dsCss: t('forkops-ds')?.textContent || '',
      vizCss: t('forkops-viz-css')?.textContent || '',
      innerCss: iEl?.content?.textContent || iEl?.textContent || '',
      vizSource: t('forkops-viz-src')?.textContent || '',
    };
  }

  function makeSandboxFrame(spec, label, isInline = false) {
    const initH = typeof spec?.height === 'number' && Number.isFinite(spec.height)
      ? Math.max(50, Math.min(MAX_IFRAME_HEIGHT, Math.round(spec.height)))
      : 320;
    const iframe = el('iframe', '', 'sandbox-frame', {
      sandbox: 'allow-scripts',
      referrerpolicy: 'no-referrer',
      title: payload.package.title + ' — ' + label,
      ...(isInline && spec?.id ? { 'data-block-id': spec.id } : {}),
    });
    iframe.style.height = initH + 'px';
    iframe.srcdoc = buildSandboxSrcdoc(spec, { ...readShellCssBundle(), theme: payload.theme });
    return iframe;
  }

  function makeBlockViewCtx(blockCtx) {
    return {
      localControls: isArr(blockCtx?.localControls) ? blockCtx.localControls : [],
      controlState: blockCtx?.controlState && typeof blockCtx.controlState === 'object' ? { ...blockCtx.controlState } : {},
      crossFilter: blockCtx?.crossFilter ?? null,
    };
  }

  function mountCustomSandboxBlock(bodyEl, block, viewData, blockCtx = null) {
    const curGrid = bodyEl.closest?.('.fv-grid');
    for (const [f] of inlineIframes) {
      if (!f.isConnected && (!curGrid || f.closest?.('.fv-grid') !== curGrid)) inlineIframes.delete(f);
    }
    const frameId = block.id || `blk_${++inlineFrameSeq}`;
    const iframe = makeSandboxFrame(block, block.title || block.id || 'Custom block', true);
    const errHost = div('fv-block-error-host');
    errHost.hidden = true;
    rc(bodyEl, iframe, errHost);
    inlineIframes.set(iframe, {
      block,
      viewData,
      viewCtx: makeBlockViewCtx(blockCtx),
      errHost,
      mounted: false,
      ready: false,
      frameId,
    });
  }

  function updateCustomSandboxBlock(bodyEl, block, viewData, blockCtx = null) {
    const iframe = bodyEl.querySelector?.('iframe.sandbox-frame');
    const entry = iframe ? inlineIframes.get(iframe) : null;
    if (!entry) return void mountCustomSandboxBlock(bodyEl, block, viewData, blockCtx);
    entry.viewData = viewData;
    entry.viewCtx = makeBlockViewCtx(blockCtx);
    if (entry.ready && iframe.contentWindow) {
      iframe.contentWindow.postMessage(innerDataEnvelope(entry.viewData, entry.block, loadedGeoPacks, entry.viewCtx), '*');
    }
  }

  function mountBlocksStage(viewDef) {
    stageHost.classList.remove('is-native'); rc(stageHost); inlineIframes.clear();
    activeIframe = null; activeFrameId = null; iframeMounted = iframeReady = false;
    activeBlocksCtrl = null; activeBlocksSetCf = null;
    const viewData = activeViewData();
    if (tabsHost.hidden && payload.package.role === 'owner' && !payload.package.preview && !canEditPackage(payload) && hasMsg()) {
      const bar = div('view-toolbar-row'), editBtn = button('Edit with Claude', 'edit-with-claude-btn');
      on(editBtn, CLK, () => { void sendChatPrompt(`Edit view '${viewDef.id}' in ForkOps package '${payload.package.name}' using patch_package.`, editBtn); });
      ap(bar, editBtn); ap(stageHost, bar);
    }
    const gridHost = div('blocks-grid-host', { 'data-view-id': viewDef.id });
    ap(stageHost, gridHost);
    if (isArr(viewDef.blocks) && viewDef.blocks.length && !viewDef.blocks.some(b => b && b.hidden !== true)) {
      const empty = div('fv-empty');
      ap(empty, sp('All blocks on this view are hidden. '));
      if (canManagePackage(payload.package)) {
        const mb = button('Manage layout', 'fv-btn');
        on(mb, CLK, () => openManageDrawer('layout'));
        ap(empty, mb);
      }
      ap(gridHost, empty);
      return;
    }

    const setViewCrossFilter = nextCf => {
      if (nextCf) perViewCrossFilter.set(viewDef.id, nextCf); else perViewCrossFilter.delete(viewDef.id);
      syncModelContext();
      activeBlocksCtrl?.update({ crossFilter: nextCf ?? null });
    };
    activeBlocksSetCf = nextCf => {
      if (!nextCf || !nextCf.field) return setViewCrossFilter(null);
      const cur = perViewCrossFilter.get(viewDef.id) ?? null;
      const resolved = cur && cur.field === nextCf.field && String(cur.value) === String(nextCf.value)
        ? null
        : nextCf;
      setViewCrossFilter(resolved);
    };

    activeBlocksCtrl = renderBlocksGrid(gridHost, viewDef, {
      datasets: viewData.datasets || viewData.queries || payload.datasets || payload.queries || {},
      queries: viewData.queries || viewData.datasets || payload.queries || payload.datasets || {},
      params: payload.params || {},
      dealsById: viewData.deals_by_id || payload.deals_by_id || {},
      geoPacks: { ...loadedGeoPacks, ...(viewData.geo_packs || {}) },
      controlState: perViewLocalControls.get(viewDef.id),
      onLocalControlChange: (_c, _v, nextState) => perViewLocalControls.set(viewDef.id, nextState),
      collapsedState: perViewCollapsed.get(viewDef.id),
      onCollapseChange: (_id, _c, nextState) => perViewCollapsed.set(viewDef.id, nextState),
      crossFilter: perViewCrossFilter.get(viewDef.id) ?? null,
      onCrossFilterChange: setViewCrossFilter,
      theme: payload.theme,
      onOpenDeals: (ids, title) => openSourceDeals(ids, title, viewData),
      onOpenLink: url => { const safe = safeHubSpotUrl(url); if (safe && hasLink()) actions.openLink(safe); },
      onShowGovernedData: () => { rawDataVisible = true; rawDataHost.hidden = false; renderRawGovernedData(viewData); },
      ...(isOwnerLive() && hasMsg() ? {
        onFixWithClaude: (block, err) => {
          const msg = err?.message || 'Dataset or display error';
          syncModelContext(true);
          const dsNote = block?.dataset ? ` (dataset '${block.dataset}')` : '';
          void sendChatPrompt(`Fix block '${block?.id || 'unknown'}'${dsNote} on view '${activeViewId}' in ForkOps package '${payload.package.name}' using patch_package. Error: ${String(msg).slice(0, 220)}`);
        },
      } : {}),
      onLoadGeoPack: async mapKey => {
        const normKey = typeof mapKey === T_STR ? mapKey.trim() : '';
        const cached = loadedGeoPacks[normKey] || loadedGeoPacks[normKey.toLowerCase()];
        if (cached) return cached;
        if (!hasTool() || payload.package.preview) return null;
        try {
          const nextView = await callUnpackedTool('run_package_view', versionedArgs({ view_id: viewDef.id, params: payload.params || {}, geo_pack: normKey }), 'geo');
          Object.assign(loadedGeoPacks, nextView.geo_packs || {});
          return loadedGeoPacks[normKey] || loadedGeoPacks[normKey.toLowerCase()] || null;
        } catch { return null; }
      },
      renderNativeCard: (c, b) => mountNativeCardBlock(c, b, viewData),
      renderNativeStory: (c, b) => mountNativeStoryBlock(c, b, viewData, viewDef),
      renderNativeKpiStrip: (c, b) => mountNativeKpiStripBlock(c, b, viewData, viewDef),
      renderCustomSandbox: (bEl, b, bCtx) => mountCustomSandboxBlock(bEl, b, viewData, bCtx),
      updateCustomSandbox: (bEl, b, bCtx) => updateCustomSandboxBlock(bEl, b, viewData, bCtx),
    });
  }

  function mountEditorialStage(viewDef) {
    stageHost.classList.remove('is-native');
    iframeMounted = iframeReady = false;
    activeFrameId = viewDef.id || 'editorial';
    if (tabsHost.hidden && payload.package.role === 'owner' && !payload.package.preview && !canEditPackage(payload) && hasMsg()) {
      const bar = div('view-toolbar-row'), editBtn = button('Edit with Claude', 'edit-with-claude-btn');
      on(editBtn, CLK, () => { void sendChatPrompt(`Edit view '${viewDef.id}' in ForkOps package '${payload.package.name}' using patch_package.`, editBtn); });
      ap(bar, editBtn); ap(stageHost, bar);
    }
    const controls = isArr(viewDef.local_controls) ? viewDef.local_controls : [];
    let controlState = initControlState(controls, perViewLocalControls.get(viewDef.id));
    if (controls.length) perViewLocalControls.set(viewDef.id, controlState);
    const controlsHost = div('fv-canvas editorial-controls-host', { 'data-view-id': viewDef.id });

    const getViewCtx = () => ({
      localControls: controls,
      controlState: perViewLocalControls.get(viewDef.id) || controlState,
      crossFilter: perViewCrossFilter.get(viewDef.id) ?? null,
    });
    activeFrameViewCtxFn = getViewCtx;

    const pushEditorialData = () => {
      if (activeIframe?.contentWindow && iframeReady) {
        activeIframe.contentWindow.postMessage(innerDataEnvelope(activeViewData(), viewDef, loadedGeoPacks, getViewCtx()), '*');
      }
    };

    const syncControls = () => {
      rc(controlsHost);
      const curState = perViewLocalControls.get(viewDef.id) || controlState;
      const curCf = perViewCrossFilter.get(viewDef.id) ?? null;
      const ctrlNode = renderLocalControls(document, controlsHost, controls, curState, (ctrlId, val) => {
        controlState = { ...(perViewLocalControls.get(viewDef.id) || controlState), [ctrlId]: val };
        perViewLocalControls.set(viewDef.id, controlState);
        syncControls();
        pushEditorialData();
      });
      const pillNode = renderCrossFilterPill(document, controlsHost, curCf, () => {
        activeEditorialSetCf?.(null);
      });
      controlsHost.hidden = !ctrlNode && !pillNode;
    };

    activeEditorialSetCf = (nextCf) => {
      if (!nextCf || !nextCf.field) {
        perViewCrossFilter.delete(viewDef.id);
      } else {
        const cur = perViewCrossFilter.get(viewDef.id) ?? null;
        const resolved = cur && cur.field === nextCf.field && String(cur.value) === String(nextCf.value) ? null : nextCf;
        if (resolved) perViewCrossFilter.set(viewDef.id, resolved);
        else perViewCrossFilter.delete(viewDef.id);
      }
      syncModelContext();
      syncControls();
      pushEditorialData();
    };

    syncControls();
    activeIframe = makeSandboxFrame(viewDef, viewDef.title, false);
    sa(activeIframe, 'data-view-mode', 'editorial');
    ap(stageHost, controlsHost, activeIframe);
  }

  function mountStage() {
    if (activeForecastCtrl) {
      activeForecastCtrl.destroy();
      activeForecastCtrl = null;
    }
    rc(stageHost); inlineIframes.clear();
    activeBlocksCtrl = activeBlocksSetCf = activeEditorialSetCf = activeFrameViewCtxFn = null;
    if (isForecastSurfaceActive(payload)) {
      activeIframe = activeFrameId = null; iframeMounted = iframeReady = false;
      stageHost.classList.remove('is-native');
      activeForecastCtrl = renderForecastSurface(document, stageHost, payload, {
        initialView: activeViewId,
        callServerTool: hasTool() ? actions.callServerTool : undefined,
        openLink: hasLink() ? actions.openLink : undefined,
        sendMessage: hasMsg() ? (prompt) => sendChatPrompt(prompt) : undefined,
        updateModelContext: actions.updateModelContext,
        refreshPackage: hasTool() && payload.package.preview !== true ? refreshForecastPayload : undefined,
        applyEditedMeta: hasTool() && payload.package.preview !== true ? applyForecastEditedMeta : undefined,
        autoSync: payload.is_demo !== true && payload.demo_public !== true,
        selectPackage: typeof actions.selectPackage === T_FN ? actions.selectPackage : undefined,
        openLibrary: typeof actions.openLibrary === T_FN ? actions.openLibrary : undefined,
        openManage: canManagePackage(payload.package) ? () => openManageDrawer('people') : undefined,
        openEdit: canEditPackage(payload) ? () => { void editCtrl?.enter(); } : undefined,
        openGoals,
      });
      return;
    }
    if (isNativeActive()) {
      activeIframe = activeFrameId = null; iframeMounted = iframeReady = false;
      stageHost.classList.add('is-native');
      const hasParentTabs = allTabs().length > 1, nativeHost = div(hasParentTabs ? 'native-dashboard-host has-parent-tabs' : 'native-dashboard-host');
      ap(stageHost, nativeHost);
      const flatTab = baseFlatTabs().find(t => t.id === activeViewId), baseDash = payload.base_dashboard;
      const scopedTemplate = flatTab && baseDash.template ? {
        ...baseDash.template, slots: (baseDash.template.slots || []).filter(s => s?.metric === flatTab.baseMetric),
        html: `<main class="pulse-grid"><section data-metric="${flatTab.baseMetric}" data-display="both"></section></main>`,
      } : baseDash.template;
      renderDashboardCore(document, nativeHost, {
        ...baseDash, template: scopedTemplate,
        ...(flatTab && flatTab.id !== baseFlatTabs()[0]?.id ? { executive_kpis: undefined, attention_signals: undefined } : {}),
        ...(payload.package.role !== 'owner' ? { calibration: undefined } : {}),
        is_owner: payload.package.role === 'owner', demo_public: payload.demo_public === true,
        header: undefined, theme: resolvedNativeTheme(),
      }, {
        embedded: true, hasParentTabs,
        ...(hasLink() ? { openLink: actions.openLink } : {}), ...(hasMsg() ? { sendMessage: actions.sendMessage } : {}),
        ...(!payload.package.preview && hasTool() ? { refresh: () => runHeaderRefresh(true) } : {}),
        ...(isOwnerLive() && hasTool() ? { saveCalibration: async (patch) => { await callJsonTool('save_workspace_profile', { ...patch, confirm: true }, 'Could not save calibration.'); await runHeaderRefresh(false); } } : {}),
        ...(loadNativeMovementRange ? { loadMovementRange: loadNativeMovementRange } : {}),
        ...(openGoals ? { openGoals } : {}),
      });
      editInspector?.syncCanvas();
      return;
    }
    const viewDef = currentView();
    if (!viewDef) { activeIframe = activeFrameId = null; editInspector?.syncCanvas(); return; }
    if (viewDef.mode === 'blocks') { mountBlocksStage(viewDef); editInspector?.syncCanvas(); return; }
    if (viewDef.mode === 'editorial') { mountEditorialStage(viewDef); editInspector?.syncCanvas(); return; }
    stageHost.classList.remove('is-native'); iframeMounted = iframeReady = false;
    activeFrameId = viewDef.id || 'sandbox';
    activeIframe = makeSandboxFrame(viewDef, viewDef.title, false);
    ap(stageHost, activeIframe);
    editInspector?.syncCanvas();
  }

  function findInlineIframe(sourceWin) {
    for (const [iframe, entry] of inlineIframes.entries()) {
      if (iframe.contentWindow && sourceWin === iframe.contentWindow) return { iframe, entry };
    }
    return null;
  }

  function handleFrameMsg(iframe, msg, mountSpec, viewData, isMounted, setMounted, onReady, onErr, blockSpec = null, expectedFrameId = null, getViewCtx = null, onSetCrossFilter = null) {
    const t = msg.type;
    if (expectedFrameId) {
      // F-36: Fail closed when frameId is missing or mismatched. Only the initial
      // pre-mount forkops:ready handshake may omit frameId before forkops:mount binds it.
      const allowInitialReady = t === 'forkops:ready' && !isMounted() && msg.frameId === undefined;
      if (!allowInitialReady && msg.frameId !== expectedFrameId) return;
    }
    if (t === 'forkops:ready') {
      onReady?.();
      const spec = mountSpec();
      if (!isMounted()) {
        setMounted();
        if (spec) {
          const isEditorial = spec.mode === 'editorial' || spec.kind === 'editorial_html';
          const jsDisabled = payload.custom_view_js_disabled === true || spec.custom_view_js_disabled === true;
          iframe.contentWindow.postMessage({
            type: 'forkops:mount',
            ...(expectedFrameId ? { frameId: expectedFrameId } : {}),
            ...(blockSpec ? { inline: true } : {}),
            ...(isEditorial ? { editorial: true } : {}),
            html: spec.html || '',
            js: (isEditorial || jsDisabled) ? '' : (spec.js || ''),
          }, '*');
        }
      }
      iframe.contentWindow.postMessage(innerDataEnvelope(viewData, blockSpec || spec, loadedGeoPacks, typeof getViewCtx === T_FN ? getViewCtx() : null), '*');
    } else if (t === 'forkops:resize' && typeof msg.height === 'number' && Number.isFinite(msg.height)) {
      iframe.style.height = Math.max(blockSpec ? MIN_INLINE_IFRAME_HEIGHT : MIN_IFRAME_HEIGHT, Math.min(MAX_IFRAME_HEIGHT, Math.ceil(msg.height))) + 'px';
    } else if (t === 'forkops:open_deals') openSourceDeals(msg.hubspot_ids, msg.title, viewData);
    else if (t === 'forkops:open_link') { const safe = safeHubSpotUrl(msg.url); if (safe && hasLink()) actions.openLink(safe); }
    else if (t === 'forkops:set_cross_filter' && typeof onSetCrossFilter === T_FN) {
      if (!msg.field) onSetCrossFilter(null);
      else if (typeof msg.field === T_STR) {
        const field = msg.field.trim().slice(0, 128);
        if (!field || /^(?:__proto__|constructor|prototype)$/.test(field)) return;
        if (msg.value == null) onSetCrossFilter(null);
        else if (typeof msg.value === T_STR || (typeof msg.value === 'number' && Number.isFinite(msg.value)) || typeof msg.value === 'boolean') {
          onSetCrossFilter({ field, value: typeof msg.value === T_STR ? msg.value.slice(0, 200) : msg.value, ...(blockSpec?.id ? { blockId: blockSpec.id } : {}) });
        }
      }
    } else if (t === 'forkops:load_geo_pack') {
      const mapKey = typeof (msg.map ?? msg.mapKey) === T_STR ? (msg.map ?? msg.mapKey).trim() : '', reqId = msg.request_id ?? msg.requestId ?? null;
      const reply = pack => iframe.contentWindow?.postMessage({ type: 'forkops:geo_pack_result', request_id: reqId, requestId: reqId, map: mapKey, mapKey, pack: pack || null }, '*');
      if (!/^[a-z0-9_]{1,32}$/i.test(mapKey)) return reply(null);
      const cached = loadedGeoPacks[mapKey] || loadedGeoPacks[mapKey.toLowerCase()];
      if (cached) return reply(cached);
      if (!hasTool() || payload.package.preview === true) return reply(null);
      void callUnpackedTool('run_package_view', versionedArgs({ view_id: activeViewId, params: payload.params || {}, geo_pack: mapKey }), 'geo')
        .then(nv => { Object.assign(loadedGeoPacks, nv.geo_packs || {}); reply(loadedGeoPacks[mapKey] || loadedGeoPacks[mapKey.toLowerCase()] || null); })
        .catch(() => reply(null));
    } else if (t === 'forkops:runtime_error') onErr(typeof msg.message === T_STR ? msg.message : '');
  }

  // Strictly validate event.source === activeIframe.contentWindow (or active inline custom_sandbox)
  // and enforce the strict message allowlist + frameId binding.
  const onMessage = event => {
    const msg = event.data;
    if (!msg || typeof msg !== 'object' || typeof msg.type !== T_STR) return;
    if (activeIframe?.contentWindow && event.source === activeIframe.contentWindow) {
      return handleFrameMsg(
        activeIframe, msg, () => currentView(), activeViewData(),
        () => iframeMounted, () => { iframeMounted = true; }, () => { iframeReady = true; },
        m => showRuntimeError(m), null, activeFrameId,
        activeFrameViewCtxFn,
        cf => activeEditorialSetCf?.(cf),
      );
    }
    const inlineMatch = findInlineIframe(event.source);
    if (!inlineMatch) return;
    const { iframe, entry } = inlineMatch;
    handleFrameMsg(
      iframe, msg, () => entry.block, entry.viewData,
      () => entry.mounted, () => { entry.mounted = true; }, () => { entry.ready = true; },
      rawMsg => {
        const errMsg = rawMsg || 'Custom block error';
        syncModelContext(true);
        entry.errHost.hidden = false;
        entry.errHost.replaceChildren(buildAlertBox({
          cls: 'fv-error runtime-error-banner', msg: errMsg, actsCls: 'fv-error-actions',
          btns: [makeFixBtn(`Fix custom block '${entry.block.id || 'unknown'}' on view '${activeViewId}' in ForkOps package '${payload.package.name}' using patch_package. Error: ${errMsg.slice(0, 220)}`, 'fv-btn')],
        }));
      },
      entry.block,
      entry.frameId,
      () => entry.viewCtx,
      cf => activeBlocksSetCf?.(cf),
    );
  };

  const onDocClick = e => {
    if (viewsMenuOpen && viewsMenuWrapEl && !viewsMenuWrapEl.contains(e.target)) closeViewsMenu();
    if (headerMore && !headerMore.menu.hidden && !headerMore.wrap.contains(e.target)) headerMore.close();
  };

  const FLIP_C = new Set('bar line area combo waterfall funnel heatmap scatter distribution dumbbell geo_map'.split(' '));
  const getQuickFlips = t => {
    if (!isOwnerLive() || !hasTool()) return null;
    const go = (ch, undo) => void runLayoutUpdate({ changes: [ch], label: t.label, undoChanges: undo ? [undo] : null, toastMsg: 'Updated “' + t.label + '”' });
    if (t.kind === 'block') {
      const b = payload.views?.find(v => v.id === t.view_id)?.blocks?.find(x => x.id === t.id), isNC = b?.kind === 'native_card';
      if (!b || (!isNC && !FLIP_C.has(b.kind))) return null;
      const cur = b.display || (isNC ? 'both' : 'chart'), st = p => ({ kind: 'block_style', view_id: t.view_id, id: t.id, patch: p });
      const items = [['chart', 'Chart'], ['both', 'Both'], ['table', 'Table']].map(([d, l]) => ({ label: l, action: 'display-' + d, active: cur === d, onClick: () => go(st({ display: d }), st({ display: cur })) }));
      const m = isNC ? (b.metric || (str(b.card).startsWith(RP_PFX) ? str(b.card).slice(16) : str(b.card)) || b.id) : '';
      if (isNC && PROMO_KINDS[m]) items.push({ label: 'Reshape', action: 'promote', onClick: () => go({ kind: 'promote_native_card', view_id: t.view_id, id: m, target_kind: PROMO_KINDS[m] }) });
      else if (b.kind === 'bar') {
        const isH = /^(horizontal|ranked|bullet)$/.test(b.variant || '') || b.orientation === 'horizontal', nxt = isH ? 'vertical' : 'horizontal', prev = isH ? 'horizontal' : 'vertical';
        items.push({ label: isH ? 'Vertical' : 'Horizontal', action: 'flip-orient', onClick: () => go(st({ orientation: nxt, variant: nxt }), st({ orientation: prev, variant: prev })) });
      }
      return items;
    }
    return baseSectionFlips(t, ch => go(ch));
  };

  const layoutCtxMenu = createLayoutContextMenu(document, root, {
    isDisabled: () => !isOwnerLive() || layoutBusy || manageOpen || Boolean(goalsHost?.isOpen()) || Boolean(editCtrl?.getState?.().active),
    canHideTarget: canHideLayoutTarget,
    getQuickFlips,
    onHide: (target) => {
      void runLayoutUpdate({
        changes: [buildLayoutChange(target, true)],
        label: target.label,
        undoChanges: [buildLayoutChange(target, false)],
        optimisticNode: target.node,
      });
    },
    onTweak: hasMsg() ? (target, note) => sendChatPrompt(tweakPrompt(`ForkOps package '${payload.package.name}'`, target, note)) : undefined,
    onManageLayout: () => openManageDrawer('layout'),
    getHiddenCount: () => hiddenLayoutSummary().count,
  });

  const onKeydown = e => {
    if (e.key === 'Escape') {
      hideShellTip();
      if (e.defaultPrevented) return;
      if (layoutCtxMenu.isOpen()) { pd(e); layoutCtxMenu.close(true); }
      else if (headerMore && !headerMore.menu.hidden) { pd(e); headerMore.close(true); }
      else if (viewsMenuOpen) { pd(e); closeViewsMenu(true); }
      else if (manageOpen) { pd(e); closeManageDrawer(); }
      else if (goalsHost?.isOpen()) { return; }
      else if (!dealsDrawer.hidden) { pd(e); closeDealsDrawer(); }
      else if (editInspector?.handleEscape?.()) { pd(e); }
      else if (activeEditorialSetCf && perViewCrossFilter.get(activeViewId)) { pd(e); activeEditorialSetCf(null); }
      else if (displayModeCtrl?.isFullscreen()) { pd(e); void displayModeCtrl.exit(); }
      return;
    }
    if (e.key === 'Tab' && manageOpen && manageBackdrop) {
      const f = [...manageBackdrop.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled)')];
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !manageBackdrop.contains(document.activeElement))) { pd(e); last.focus?.(); }
      else if (!e.shiftKey && document.activeElement === last) { pd(e); first.focus?.(); }
    }
  };

  const onResize = () => {
    hideShellTip();
    if (viewsMenuOpen && viewsMenuBtnEl && viewsMenuEl) {
      positionPopover(viewsMenuBtnEl, viewsMenuEl, { preferAlign: 'right' });
    }
    headerMore?.place();
  };

  const unsubDisplayMode = displayModeCtrl?.subscribe(() => {
    displayModeCtrl.syncDoc();
    const canFs = displayModeCtrl.canFullscreen();
    if (canFs !== lastCanFullscreen) {
      lastCanFullscreen = canFs;
      renderHeader();
    } else {
      fullscreenBtnCtrl?.sync();
    }
    editInspector?.syncLayout();
  });

  view?.addEventListener?.('message', onMessage);
  view?.addEventListener?.('resize', onResize);
  view?.addEventListener?.('scroll', hideShellTip, true);
  document.addEventListener(CLK, onDocClick);
  document.addEventListener('keydown', onKeydown);

  cleanups.set(root, () => {
    refreshToken++;
    viewLoadToken++;
    manageToken++;
    syncPoller.cancel();
    unsubDisplayMode?.();
    for (const tid of sentTimers) clearTimeout(tid);
    sentTimers.clear();
    cleanupOverflowTips();
    editInspector?.destroy();
    editInspector = null;
    editCtrl = null;
    layoutCtxMenu.destroy();
    layoutToast.destroy();
    headerSwitcherCleanup?.();
    headerSwitcherCleanup = null;
    manageBackdrop?.remove();
    manageBackdrop = null;
    manageOpen = false;
    goalsHost?.destroy();
    inlineIframes.clear();
    activeForecastCtrl?.destroy();
    activeForecastCtrl = null;
    activeBlocksCtrl = null;
    activeBlocksSetCf = null;
    activeEditorialSetCf = null;
    activeFrameViewCtxFn = null;
    view?.removeEventListener?.('message', onMessage);
    view?.removeEventListener?.('resize', onResize);
    view?.removeEventListener?.('scroll', hideShellTip, true);
    document.removeEventListener(CLK, onDocClick);
    document.removeEventListener('keydown', onKeydown);
    activeIframe = null;
    activeFrameId = null;
  });

  if (canEditPackage(payload) || actions.initialEditState) {
    editCtrl = createEditController({
      callServerTool: actions.callServerTool,
      updateModelContext: actions.updateModelContext,
      sendMessage: hasMsg() ? (prompt, triggerBtn) => sendChatPrompt(prompt, triggerBtn) : undefined,
      getPackageName: () => payload.package.name,
      getActiveViewId: () => activeViewId,
      getParams: () => payload.params || {},
      getSelection: () => selectionArgs().selection || {},
      onPayload: (nextPayload) => {
        applyPackagePayload(nextPayload, { skipModelContext: true });
      },
      onStateChange: (st) => {
        editBtnCtrl?.sync(st.active, st.loading);
        renderRecentEditBar();
        const nowActive = Boolean(st.active);
        if (nowActive !== wasEditActive) {
          wasEditActive = nowActive;
          if (shouldUseForecastSurface(payload, { editModeActive: false })) {
            mountStage();
          }
        }
      },
      initialState: canEditPackage(payload) ? actions.initialEditState || null : null,
    });
    editInspector = mountEditInspector(document, {
      root,
      topbarHost: editTopbarHost,
      workspaceHost: editWorkspaceHost,
      canvasHost: editCanvasCol,
      inspectorHost: editInspectorHost,
      controller: editCtrl,
      getDisplayMode: () => displayModeCtrl?.getMode?.() || 'inline',
      getDatasetFallback: (dsName) => {
        const vd = activeViewData();
        return vd?.datasets?.[dsName] || vd?.queries?.[dsName] || payload?.datasets?.[dsName] || payload?.queries?.[dsName] || null;
      },
      onSwitchView: (vid) => { const t = allTabs().find(x => x.id === vid); if (t) void selectTab(t); },
      onAskClaude: hasMsg() ? (prompt, triggerBtn) => sendChatPrompt(prompt, triggerBtn) : undefined,
      onAnnounce: (msg) => { announce.textContent = msg; },
      showTopbarDone: false,
    });
  }

  seedCacheFromPayload(payload);
  applyThemeVars(root, payload.theme);
  renderHeader();
  if (initialPayload?.refresh_outcome) syncPoller.startFromOutcome(initialPayload.refresh_outcome);
  else if (typeof actions.refreshNotice === T_STR && actions.refreshNotice) syncPoller.showInfo(actions.refreshNotice);
  renderDraftBanner();
  renderWorkflowsBar();
  renderScenariosBar();
  renderTabs();
  renderFilters();
  renderDriftBanner();
  renderRecentEditBar();
  mountStage();
  syncModelContext();
  if (actions.initialToast?.message) {
    layoutToast.show({
      message: actions.initialToast.message,
      onUndo: isArr(actions.initialToast.undoChanges)
        ? () => { void runLayoutUpdate({ changes: actions.initialToast.undoChanges, label: actions.initialToast.label || 'element' }); }
        : undefined,
      onManage: canManagePackage(payload.package) ? () => openManageDrawer('layout') : undefined,
    });
  }
}

renderPackageV2.cleanup = (root) => { cleanups.get(root)?.(); cleanups.delete(root); };
