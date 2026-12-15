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
  const min = Math.min(...nums), span = Math.max(...nums) - min || 1;
  const pts = nums.map((v, i) => `${Math.round((i / (nums.length - 1)) * 76) + 2},${Math.round(18 - ((v - min) / span) * 14)}`).join(' ');
  const svg = svgEl(doc, 'svg', { class: 'fv-spark', viewBox: '0 0 80 20', width: 80, height: 20, 'aria-hidden': 'true' });
  svg.appendChild(svgEl(doc, 'polyline', { fill: 'none', stroke: C.ink, 'stroke-width': 1.5, points: pts }));
  return svg;
}

function formatKpiLabel(raw) {
  let s = String(raw ?? '').trim().replace(/\s+/g, ' ');
  if (!s) return '';
  s = s.replace(/([$€£¥]?\d[\d.,]*[KMBkmb%]?)\s*([\u2013\u2014-])\s*([$€£¥]?\d[\d.,]*[KMBkmb%]?)/g, (_, a, d, b) => (d === '-' ? `${a}\u2011${b}` : `${a}\u2060${d}\u2060${b}`));
  const p = s.split(' '), n = p.length;
  if (n > 2 && p[n - 1].length < 8) p.splice(n - 2, 2, `${p[n - 2]}\u00A0${p[n - 1]}`);
  return p.join(' ');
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
  const badgeTone = (t) => t && t !== 'neutral' && t !== 'info';
  const hasAnyDelta = visible.some(({ it }) => (it.delta != null && it.delta !== '') || badgeTone(it.tone));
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
    const hasD = it.delta != null && it.delta !== '';
    if (hasD || badgeTone(it.tone)) foot.appendChild(el(doc, 'span', { className: `fv-kpi-delta${it.tone ? ' fv-tone-' + it.tone : ''}`, text: hasD ? String(it.delta) : it.tone === 'good' ? 'On track' : it.tone === 'bad' ? 'At risk' : 'Watch' }));
    else if (hasAnyDelta) foot.appendChild(el(doc, 'span', { className: 'fv-kpi-spacer', attrs: { 'aria-hidden': 'true' }, text: '\u00A0' }));
    const spark = Array.isArray(it.sparkline) ? renderSparkline(doc, it.sparkline) : null;
    if (spark) foot.appendChild(spark);
    tile.appendChild(foot);
    strip.appendChild(tile);
  }
  containerEl.appendChild(visible.length ? strip : el(doc, 'div', { className: 'fv-empty', text: 'No KPI metrics available.' }));
}
