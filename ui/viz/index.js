// ForkOps zero-dependency modular SVG visualization engine (apps/mcp/ui/viz).
// Public API for Tier-1 unified shell (PR 4B) and Tier-2 window.forkops.viz.* (PR 4C).

import { ensureVizStyles } from './styles.js';
import { formatValue } from './format.js';
import { clear, el, extractDealIds, findBlockDatasetError, normalizeDataset, renderDatasetError } from './dom.js';
import {
  applyCrossFilter,
  applyLocalControls,
  initControlState,
  renderCrossFilterPill,
  renderLocalControls,
  resolveControlRef,
} from './controls.js';
import { kpiStrip } from './kpi_strip.js';
import { geoMap } from './geo_map.js';
import { funnel } from './funnel.js';
import { bar } from './bar.js';
import { area, line } from './line_area.js';
import { waterfall } from './waterfall.js';
import { heatmap } from './heatmap.js';
import { scatter } from './scatter.js';
import { combo } from './combo.js';
import { distribution } from './distribution.js';
import { dumbbell } from './dumbbell.js';
import { table } from './table.js';
import { callout } from './callout.js';
import { nativeCard, nativeKpiStrip, nativeStory } from './native_card.js';

const NATIVE_KINDS = new Set(['native_card', 'native_story', 'native_kpi_strip']);
const NON_CHART_DISP = new Set(['table', 'kpi_strip', 'callout', 'custom_sandbox', 'editorial_html', ...NATIVE_KINDS]);

const companionTableSpec = (b, both) => ({
  ...b, kind: 'table', columns: undefined, search: both ? false : b.search, page_size: both ? 10 : (b.page_size || 25),
  _omitLineageCols: 1,
  _cat: b.x || b.stage_col || b.step_col || b.category_col || b.region_col,
  _val: b.y || b.value_col || b.bar_y || b.end_col,
});

const RENDERERS = {
  kpi_strip: kpiStrip,
  geo_map: geoMap,
  funnel,
  bar,
  line,
  area,
  waterfall,
  heatmap,
  scatter,
  combo,
  distribution,
  dumbbell,
  table,
  callout,
  native_story: nativeStory,
  native_kpi_strip: nativeKpiStrip,
  native_card: nativeCard,
};

const gridCleanups = new WeakMap();
let collapseSeq = 0;

function renderBlockBody(doc, body, block, ctx, isUpdate) {
  if (block.kind === 'custom_sandbox' || block.kind === 'editorial_html') {
    if (isUpdate) {
      if (typeof ctx.updateCustomSandbox === 'function') return void ctx.updateCustomSandbox(body, block, ctx);
      if (body.querySelector?.('iframe')) return;
    }
    clear(body);
    if (typeof ctx.renderCustomSandbox === 'function') ctx.renderCustomSandbox(body, block, ctx);
    else body.appendChild(el(doc, 'div', { className: 'fv-empty', text: block.title ? block.title + ' (custom sandbox)' : 'Custom sandbox block' }));
    return;
  }
  if (isUpdate && NATIVE_KINDS.has(block.kind) && body.firstChild) return;

  clear(body);
  const dsErr = findBlockDatasetError(block, ctx);
  if (dsErr) return void renderDatasetError(doc, body, block, dsErr.error, ctx, dsErr.name);

  const fn = RENDERERS[block.kind];
  if (typeof fn !== 'function') return void body.appendChild(el(doc, 'div', { className: 'fv-empty', text: 'Unsupported block kind: ' + String(block.kind || 'unknown') }));
  const v = block.variant;
  const eff = block.kind === 'geo_map' && (v === 'hex' || v === 'albers')
    ? { ...block, mode: v, ...(v === 'albers' && block.map === 'us_states_hex' ? { map: 'us_states' } : {}) }
    : (block.kind === 'distribution' && v === 'dot' ? { ...block, mode: 'strip' } : block);
  const disp = !NON_CHART_DISP.has(block.kind) && (block.display === 'table' || block.display === 'both') ? block.display : 'chart';
  if (disp === 'table') table(body, companionTableSpec(block, false), ctx);
  else if (disp === 'both') {
    const cs = el(doc, 'div', 'fv-chart-slot'), ts = el(doc, 'div', 'fv-companion-table');
    body.appendChild(cs); body.appendChild(ts);
    fn(cs, eff, ctx); table(ts, companionTableSpec(block, true), ctx);
  } else fn(body, eff, ctx);
}

export function renderBlock(containerEl, blockSpec, ctx = {}) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  ensureVizStyles(doc);
  const block = blockSpec || {};
  const span = Number.isInteger(block.span) && block.span >= 1 && block.span <= 12 ? block.span : 12;
  const blockKey = typeof block.id === 'string' ? block.id : '';
  const isNative = NATIVE_KINDS.has(block.kind);
  const isCollapsible = block.collapsible === true || (block.default_collapsed === true && block.collapsible !== false);
  let collapsed = isCollapsible
    ? Boolean(ctx.collapsedState && blockKey && Object.hasOwn(ctx.collapsedState, blockKey) ? ctx.collapsedState[blockKey] : block.default_collapsed)
    : false;

  const showTitle = !isNative && Boolean(block.title || block.subtitle);
  const flushBlock = (block.kind === 'callout' || block.kind === 'kpi_strip' || isNative) && !showTitle && !isCollapsible;
  const densCls = block.density === 'compact' ? ' fv-density-compact' : (block.density === 'spacious' ? ' fv-density-spacious' : '');
  const card = el(doc, 'section', {
    className: 'fv-block fv-span-' + span + densCls + (flushBlock ? ' is-callout-flush' : ''),
    attrs: {
      'data-block-id': blockKey,
      style: 'grid-column:span ' + span + '/span ' + span,
      ...(block.variant && block.variant !== 'default' ? { 'data-variant': block.variant } : {}),
      ...(block.display && !NON_CHART_DISP.has(block.kind) ? { 'data-display': block.display } : {}),
      ...(block.density && block.density !== 'comfortable' ? { 'data-density': block.density } : {}),
    },
  });
  const bodyId = isCollapsible ? 'fv-body-' + (++collapseSeq) : '';
  const body = el(doc, 'div', { className: 'fv-body', attrs: bodyId ? { id: bodyId } : undefined });

  if (showTitle || isCollapsible) {
    const head = el(doc, 'div', 'fv-head'), titleWrap = el(doc, 'div');
    const heading = block.title || (!isNative && isCollapsible && !block.subtitle ? (blockKey || 'Section') : '');
    if (heading) titleWrap.appendChild(el(doc, 'h3', { className: 'fv-title', text: heading }));
    if (showTitle && block.subtitle) titleWrap.appendChild(el(doc, 'p', { className: 'fv-sub', text: block.subtitle }));
    head.appendChild(titleWrap);

    if (isCollapsible) {
      const labelText = block.title || block.card || block.metric || blockKey || 'section';
      const toggleBtn = el(doc, 'button', { className: 'fv-btn fv-collapse-btn', attrs: { type: 'button', 'aria-controls': bodyId, 'data-collapse-toggle': blockKey } });
      const syncCollapse = () => {
        card.classList.toggle('is-collapsed', collapsed);
        body.hidden = collapsed;
        if (collapsed) body.setAttribute('hidden', ''); else body.removeAttribute('hidden');
        toggleBtn.setAttribute('aria-expanded', String(!collapsed));
        toggleBtn.setAttribute('aria-label', (collapsed ? 'Expand ' : 'Collapse ') + labelText);
        toggleBtn.textContent = collapsed ? '\u25b8 Show' : '\u25be Hide';
      };
      syncCollapse();
      toggleBtn.addEventListener('click', () => {
        collapsed = !collapsed; syncCollapse();
        ctx.onCollapseChange?.(blockKey, collapsed);
        ctx.onStateChange?.({ type: 'collapse', blockId: blockKey, collapsed });
      });
      head.appendChild(el(doc, 'div', 'fv-actions', toggleBtn));
    }
    card.appendChild(head);
  }

  card.appendChild(body);
  containerEl.appendChild(card);
  renderBlockBody(doc, body, block, ctx, false);
  return card;
}

export function renderBlocksGrid(containerEl, blocksOrView, ctx = {}) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  ensureVizStyles(doc);
  containerEl?.classList?.add?.('fv-canvas');
  gridCleanups.get(containerEl)?.();

  const isViewObj = blocksOrView && !Array.isArray(blocksOrView) && typeof blocksOrView === 'object';
  const blocks = (isViewObj ? (blocksOrView.blocks || []) : (Array.isArray(blocksOrView) ? blocksOrView : [])).filter((b) => b && !b.hidden);
  const localControls = isViewObj ? (blocksOrView.local_controls || ctx.localControls || []) : (ctx.localControls || []);

  let curCtx = { ...ctx };
  let controlState = initControlState(localControls, curCtx.controlState);
  let collapsedState = { ...(curCtx.collapsedState || {}) };
  let internalCf = curCtx.crossFilter ?? null;
  const isControlledCf = () => Object.hasOwn(curCtx, 'crossFilter') && curCtx.crossFilter !== undefined && typeof curCtx.onCrossFilterChange === 'function';
  const getActiveCf = () => (isControlledCf() ? curCtx.crossFilter : internalCf);

  const handleCollapseChange = (blockId, isCollapsed) => {
    if (blockId) collapsedState = { ...collapsedState, [blockId]: Boolean(isCollapsed) };
    curCtx.onCollapseChange?.(blockId, Boolean(isCollapsed), collapsedState);
  };

  let controlsNode = null;
  let pillNode = null;
  let gridNode = null;
  let mountedItems = [];

  const setCrossFilter = (next) => {
    const cur = getActiveCf();
    const resolved = next && cur && cur.field === next.field && String(cur.value) === String(next.value) ? null : next;
    if (!isControlledCf()) internalCf = resolved;
    curCtx.onCrossFilterChange?.(resolved);
    if (!isControlledCf()) renderAll(true);
  };

  const onLocalCtrl = (ctrlId, val) => {
    controlState = { ...controlState, [ctrlId]: val };
    curCtx.onLocalControlChange?.(ctrlId, val, controlState);
    renderAll(true);
  };

  const renderAll = (isUpdate) => {
    const activeCf = getActiveCf();
    const blockCtx = {
      ...curCtx,
      localControls,
      controlState,
      collapsedState,
      onCollapseChange: handleCollapseChange,
      crossFilter: activeCf,
      onCrossFilterChange: setCrossFilter,
    };

    if (!isUpdate || !gridNode || gridNode.parentNode !== containerEl) {
      clear(containerEl);
      mountedItems = [];
      gridNode = el(doc, 'div', 'fv-grid');
      for (const blk of blocks) mountedItems.push({ blk, body: renderBlock(gridNode, blk, blockCtx).querySelector('.fv-body') });
      containerEl.appendChild(gridNode);
    } else {
      controlsNode?.remove?.();
      pillNode?.remove?.();
      for (const item of mountedItems) if (item.body) renderBlockBody(doc, item.body, item.blk, blockCtx, true);
    }
    const tmp = el(doc, 'div');
    controlsNode = renderLocalControls(doc, tmp, localControls, controlState, onLocalCtrl);
    pillNode = renderCrossFilterPill(doc, tmp, activeCf, () => setCrossFilter(null));
    if (controlsNode) containerEl.insertBefore(controlsNode, gridNode);
    if (pillNode) containerEl.insertBefore(pillNode, gridNode);
  };

  const onKeyDown = (e) => {
    if (e.key !== 'Escape') return;
    for (const t of containerEl.querySelectorAll?.('[role="tooltip"]') || []) {
      t.hidden = true;
      t.setAttribute('hidden', '');
      t.setAttribute('aria-hidden', 'true');
    }
    if (getActiveCf()) setCrossFilter(null);
  };

  doc.addEventListener?.('keydown', onKeyDown);
  gridCleanups.set(containerEl, () => doc.removeEventListener?.('keydown', onKeyDown));
  renderAll(false);

  return {
    update(patchCtx = {}) {
      curCtx = { ...curCtx, ...patchCtx };
      if (patchCtx.controlState) controlState = initControlState(localControls, patchCtx.controlState);
      if (patchCtx.collapsedState) collapsedState = { ...patchCtx.collapsedState };
      if (Object.hasOwn(patchCtx, 'crossFilter') && !isControlledCf()) internalCf = patchCtx.crossFilter ?? null;
      renderAll(true);
    },
  };
}

export {
  kpiStrip,
  geoMap,
  funnel,
  bar,
  line,
  area,
  waterfall,
  heatmap,
  scatter,
  combo,
  distribution,
  dumbbell,
  table,
  callout,
  nativeStory,
  nativeKpiStrip,
  nativeCard,
  applyLocalControls,
  applyCrossFilter,
  extractDealIds,
  initControlState,
  renderLocalControls,
  renderCrossFilterPill,
  resolveControlRef,
  formatValue,
  normalizeDataset,
  ensureVizStyles,
};
