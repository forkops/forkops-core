// KPI Strip primitive (1..8 flat editorial KPI tiles, $control.* support, inline sparkline, deal drilldown).

import {
  C,
  el,
  extractDealIds,
  formatMeasure,
  svgEl,
} from './dom.js';
import { prepChart } from './controls.js';
import { inferFormat, isUnavailable, toFinite } from './format.js';

function renderSparkline(doc, values) {
  const nums = values.map(toFinite).filter((n) => n !== null);
  if (nums.length < 2) return null;
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min || 1;
  const pts = nums.map((v, i) => {
    const x = Math.round((i / (nums.length - 1)) * 76) + 2;
    const y = Math.round(18 - ((v - min) / span) * 14);
    return `${x},${y}`;
  }).join(' ');
  const svg = svgEl(doc, 'svg', {
    class: 'fv-spark',
    viewBox: '0 0 80 20',
    width: 80,
    height: 20,
    'aria-hidden': 'true',
  });
  svg.appendChild(svgEl(doc, 'polyline', {
    fill: 'none',
    stroke: C.ink,
    'stroke-width': 1.5,
    points: pts,
  }));
  return svg;
}

function formatKpiLabel(raw) {
  let s = String(raw ?? '').trim().replace(/\s+/g, ' ');
  if (!s) return '';
  // Keep numeric/currency ranges (e.g. "$50–100K", "$10-25k") together on one line.
  s = s.replace(/([$€£¥]?\d[\d.,]*[KMBkmb%]?)\s*([\u2013\u2014-])\s*([$€£¥]?\d[\d.,]*[KMBkmb%]?)/g, (_, a, dash, b) => (
    dash === '-' ? `${a}\u2011${b}` : `${a}\u2060${dash}\u2060${b}`
  ));
  // Prevent a lone short token (e.g. "$", "4Q)", "overall") from dangling on its own line in multi-word labels.
  const parts = s.split(' ');
  if (parts.length >= 3 && parts[parts.length - 1].length <= 7) {
    const tail = parts.pop();
    parts[parts.length - 1] = `${parts[parts.length - 1]}\u00A0${tail}`;
    s = parts.join(' ');
  }
  return s;
}

export function kpiStrip(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
  const row0 = rows[0] || null;

  const explicit = Array.isArray(block.items) && block.items.length > 0;
  let items = explicit ? block.items : null;
  if (!items && row0) {
    items = [];
    for (const col of ds.columns) {
      if (/^(hubspot_id|deal_id|deal_ids|id|display_order|order)$/i.test(col.name)) continue;
      const val = row0[col.name];
      if ((toFinite(val) !== null || isUnavailable(val)) && (/int|num|double|real|float/i.test(col.type) || typeof val === 'number' || val === null || val === 'cannot_compute')) {
        items.push({ label: col.name.replace(/_/g, ' '), field: col.name, format: inferFormat(col.name, col.type) });
      }
      if (items.length >= 6) break;
    }
  }
  const visible = [];
  for (let i = 0; items && i < items.length && visible.length < 8; i++) {
    const it = items[i];
    if (!it || it.hidden) continue;
    visible.push({ it, i });
  }
  const hasAnyDelta = visible.some(({ it }) => (it.delta != null && it.delta !== '') || (it.tone && it.tone !== 'neutral'));
  const strip = el(doc, 'div', { className: 'fv-kpi-strip' });
  for (const { it, i } of visible) {
    const f = it.field;
    const val = formatMeasure(f ? (row0 ? row0[f] : null) : it.value, it.format || block.format || (f ? inferFormat(f, ds.colMap.get(f)) : 'text'));
    const dealIds = extractDealIds(row0, { ...block, deal_ids_col: it.deal_ids_col || block.deal_ids_col }, ds);
    const click = dealIds.length > 0 && typeof ctx.onOpenDeals === 'function';
    const tile = el(doc, click ? 'button' : 'div', {
      className: 'fv-kpi-tile',
      attrs: explicit ? { 'data-kpi-index': i } : undefined,
      on: click ? { click: () => ctx.onOpenDeals(dealIds, it.label || block.title || 'Source Deals') } : undefined,
    });
    tile.appendChild(el(doc, 'span', { className: 'fv-kpi-lbl', text: formatKpiLabel(it.label || f || '') }));
    const foot = el(doc, 'div', { className: 'fv-kpi-foot' });
    foot.appendChild(el(doc, 'span', { className: 'fv-kpi-val', text: val }));
    if (it.delta != null && it.delta !== '') foot.appendChild(el(doc, 'span', { className: `fv-kpi-delta${it.tone ? ' fv-tone-' + it.tone : ''}`, text: String(it.delta) }));
    else if (it.tone && it.tone !== 'neutral') foot.appendChild(el(doc, 'span', { className: `fv-kpi-delta fv-tone-${it.tone}`, text: it.tone === 'good' ? 'On track' : it.tone === 'bad' ? 'At risk' : 'Watch' }));
    else if (hasAnyDelta) foot.appendChild(el(doc, 'span', { className: 'fv-kpi-spacer', attrs: { 'aria-hidden': 'true' }, text: '\u00A0' }));
    const spark = Array.isArray(it.sparkline) ? renderSparkline(doc, it.sparkline) : null;
    if (spark) foot.appendChild(spark);
    tile.appendChild(foot);
    strip.appendChild(tile);
  }
  containerEl.appendChild(visible.length ? strip : el(doc, 'div', { className: 'fv-empty', text: 'No KPI metrics available.' }));
}
