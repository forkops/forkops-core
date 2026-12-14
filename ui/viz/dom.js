// Safe DOM/SVG helpers, dataset normalization, ARIA tooltip/keyboard manager, and chart scales.
// Strictly uses textContent / setAttribute / addEventListener — zero innerHTML or eval.

import { ensureVizStyles } from './styles.js';
import { formatTick, formatValue, inferFormat, toFinite } from './format.js';

export const SVG_NS = 'http://www.w3.org/2000/svg';

export const C = {
  ink: 'var(--ink, #0C0E12)',
  surf: 'var(--surface, #F6F5F1)',
  muted: 'var(--muted, #5C5F66)',
  grid: 'var(--grid, #E7E5DF)',
  line: 'var(--line, #D6D3CB)',
  good: 'var(--good, #007240)',
  mod: 'var(--moderate, #BA8200)',
  bad: 'var(--bad, #BE260B)',
  accent: 'var(--accent, #0C0E12)',
};

const COLOR_TOKENS = { ...C, moderate: C.mod, warn: C.mod, neutral: C.muted };
const COLOR_HEX_RE = /^#[0-9a-f]{6}$/i;

export function resolveSeriesColor(name, idx, colorMap) {
  if (colorMap && typeof colorMap === 'object') {
    const k0 = String(name ?? ''), low = k0.trim().toLowerCase();
    const raw = Object.hasOwn(colorMap, k0) ? colorMap[k0] : Object.entries(colorMap).find(([k]) => k.trim().toLowerCase() === low)?.[1];
    if (typeof raw === 'string') {
      const norm = raw.trim().toLowerCase();
      if (COLOR_TOKENS[norm]) return COLOR_TOKENS[norm];
      if (COLOR_HEX_RE.test(norm)) return norm;
    }
  }
  return SERIES_COLORS[Math.max(0, idx) % SERIES_COLORS.length];
}

export function appendTooltipCols(lines, row, block, ds, skipCols = []) {
  const cols = block?.tooltip_cols;
  if (!row || !Array.isArray(cols) || !cols.length) return;
  const skip = new Set(skipCols);
  cols.forEach((tc, i) => {
    if (tc && !skip.has(tc) && row[tc] !== undefined) {
      lines.push(tc.replace(/_/g, ' ') + ': ' + formatValue(row[tc], block._fieldFormats?.['tooltip_cols.' + i] || inferFormat(tc, ds?.colMap?.get(tc))));
    }
  });
}

export function drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h, skipY = false, w = 620) {
  const cy = padT + plotH / 2, rx = w - 12;
  const add = (a, t) => svg.appendChild(svgEl(doc, 'text', { 'text-anchor': 'middle', class: 'fv-axis-title', ...a }, t));
  if (block?.x_label) add({ x: padL + plotW / 2, y: h - 5 }, block.x_label);
  if (!skipY && block?.y_label) add({ x: 13, y: cy, transform: `rotate(-90 13 ${cy})` }, block.y_label);
  if (!skipY && block?.y2_label) add({ x: rx, y: cy, transform: `rotate(90 ${rx} ${cy})` }, block.y2_label);
}

export function drawPill(doc, parent, cx, cy, text, opts = {}) {
  const h = opts.h || 16, w = Math.max(opts.minW || 44, text.length * 6.1 + 10), r = opts.rx ?? 3, x = cx - w / 2, y = cy - h / 2;
  parent.appendChild(svgEl(doc, 'path', { d: `M${x + r},${y}H${x + w - r}A${r},${r} 0 0 1 ${x + w},${y + r}V${y + h - r}A${r},${r} 0 0 1 ${x + w - r},${y + h}H${x + r}A${r},${r} 0 0 1 ${x},${y + h - r}V${y + r}A${r},${r} 0 0 1 ${x + r},${y}Z`, class: opts.pillClass || 'fv-med-pill', ...(opts.pillAttrs || {}) }));
  parent.appendChild(svgEl(doc, 'text', { x: cx, y: cy + 3.5, 'text-anchor': 'middle', class: opts.textClass || 'fv-med-txt', ...(opts.textAttrs || {}) }, text));
  return { w, h };
}

export function createHoverLayer(doc, svg) {
  const g = svgEl(doc, 'g', { class: 'fv-hover-layer', 'pointer-events': 'none' });
  svg.appendChild(g);
  const dot = (cx, cy, r, fill = C.ink) => {
    g.appendChild(svgEl(doc, 'circle', { cx, cy, r: r + 3, class: 'fv-hover-ring', stroke: fill }));
    g.appendChild(svgEl(doc, 'circle', { cx, cy, r, fill, stroke: C.surf, 'stroke-width': 1.5 }));
  };
  return {
    el: g,
    clear: () => g.replaceChildren(),
    crosshair(x, y, padL, padT, plotW, plotH, r, fill, showY = true) {
      g.replaceChildren();
      g.appendChild(svgEl(doc, 'line', { x1: x, y1: padT, x2: x, y2: padT + plotH, class: 'fv-xhair' }));
      if (showY) g.appendChild(svgEl(doc, 'line', { x1: padL, y1: y, x2: padL + plotW, y2: y, class: 'fv-xhair' }));
      dot(x, y, r, fill);
    },
    multiCrosshair(x, padT, plotH, points = []) {
      g.replaceChildren();
      g.appendChild(svgEl(doc, 'line', { x1: x, y1: padT, x2: x, y2: padT + plotH, class: 'fv-xhair' }));
      for (const pt of points) dot(pt.x ?? x, pt.y, pt.r || 4.5, pt.fill);
    },
  };
}

export const SERIES_COLORS = [C.ink, C.good, C.mod, C.bad, '#4A6FA5', '#7A5AF8'];

export const HEAT_STOPS = [1, 2, 3, 4, 5].map((n, i) => `var(--heat-${n}, #${'B1ADA6 8F8C84 6D6A63 4D4A43 2E2B25'.split(' ')[i]})`);
export const GOOD_STOPS = ['#E6F6EC', '#AEE5C5', '#62C393', C.good, '#004B2A'];
export const DIVERGING_STOPS = [C.bad, '#F3B7AD', '#ECEAE3', '#AEE5C5', C.good];

export function getColorStops(scale) {
  if (scale === 'good') return GOOD_STOPS;
  if (scale === 'diverging') return DIVERGING_STOPS;
  return HEAT_STOPS;
}

export function resolveHeatColor(val, minV, maxV, scale = 'neutral') {
  if (val === null || !Number.isFinite(val)) return { fill: C.grid, dark: false, stopIdx: -1 };
  const stops = getColorStops(scale);
  if (scale === 'diverging') {
    const m = Math.max(Math.abs(minV), Math.abs(maxV));
    if (!m) return { fill: stops[2], dark: false, stopIdx: 2 };
    const n = clamp(val / m, -1, 1);
    const i = n <= -0.55 ? 0 : n < -0.08 ? 1 : n <= 0.08 ? 2 : n < 0.55 ? 3 : 4;
    return { fill: stops[i], dark: i === 0 || i === 4, stopIdx: i };
  }
  const i = Math.min(4, Math.floor((maxV > minV ? clamp((val - minV) / (maxV - minV), 0, 1) : 0.5) * 5));
  return { fill: stops[i], dark: scale === 'good' ? i >= 3 : i >= 2, stopIdx: i };
}

export function renderColorLegend(doc, container, { scale = 'neutral', minV, maxV, fmt } = {}) {
  if (!Number.isFinite(minV) || !Number.isFinite(maxV)) return null;
  const ramp = el(doc, 'span', { className: 'fv-color-ramp', attrs: { 'aria-hidden': 'true' } });
  for (const col of getColorStops(scale)) { const sw = el(doc, 'span', 'fv-color-stop'); sw.style.background = col; ramp.appendChild(sw); }
  let lo = formatTick(minV, fmt), hi = formatTick(maxV, fmt), mid = 0;
  if (scale === 'diverging') {
    const m = Math.max(Math.abs(minV), Math.abs(maxV));
    if (m > 0) { lo = formatTick(-m, fmt); const p = formatTick(m, fmt); hi = p.startsWith('+') ? p : '+' + p; mid = 1; }
  }
  const bar = el(doc, 'div', {
    className: 'fv-color-legend',
    attrs: { 'data-color-scale': scale === 'good' || scale === 'diverging' ? scale : 'neutral', 'aria-label': 'Color scale ' + lo + ' to ' + hi },
  }, el(doc, 'span', { text: lo }), ramp, el(doc, 'span', { text: mid ? hi + ' (0 center)' : hi }));
  container.appendChild(bar);
  return bar;
}

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

export const makeSvg = (doc, vb, label) => svgEl(doc, 'svg', {
  class: 'fv-svg',
  viewBox: vb,
  role: 'img',
  'aria-label': label,
});

export function xLabelMeta(n, plotW, maxChars = 12) {
  const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 54))));
  const chars = Math.max(5, Math.min(maxChars, Math.floor(((plotW / Math.max(1, n)) * step - 6) / 6.5)));
  return {
    step,
    chars,
    show: (i) => i === n - 1 || (i % step === 0 && (step === 1 || (n - 1 - i) >= step * 0.6)),
  };
}

export const SMALL_SAMPLE_COUNT_COLS = 'count cnt deal_count n closed_count n_deals total_deals deals'.split(' ');

function setAttrs(node, attrs) {
  if (!attrs) return;
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
}

export function el(doc, tag, opts, ...children) {
  const node = doc.createElement(tag);
  if (typeof opts === 'string') node.className = opts;
  else if (opts && typeof opts === 'object') {
    if (opts.className) node.className = opts.className;
    if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
    setAttrs(node, opts.attrs);
    if (opts.on) for (const [ev, fn] of Object.entries(opts.on)) if (typeof fn === 'function') node.addEventListener(ev, fn);
    if (tag === 'button' && (!opts.attrs || !opts.attrs.type)) node.type = 'button';
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === 'string' || typeof child === 'number' ? doc.createTextNode(String(child)) : child);
  }
  return node;
}

export function svgEl(doc, tag, attrs, text) {
  const node = doc.createElementNS(SVG_NS, tag);
  setAttrs(node, attrs);
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export const svgValLabel = (doc, x, y, text, extra) => svgEl(doc, 'text', { x, y, class: 'fv-axis-text', 'data-value-label': 'true', ...extra }, text);

export function clear(node) {
  if (node) node.replaceChildren();
}

export function safeHubSpotUrl(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  try {
    const u = new URL(raw.trim());
    return u.protocol === 'https:' && u.origin === 'https://app.hubspot.com' && !u.username && !u.password ? u.href : null;
  } catch { return null; }
}

export function normalizeDataset(raw) {
  if (!raw) return { columns: [], colMap: new Map(), rows: [], row_count: 0, truncated: false, error: null };
  if (Array.isArray(raw)) return normalizeDataset({ rows: raw });
  const rows = Array.isArray(raw.rows) ? raw.rows : [];
  let columns = [];
  const inf = n => (typeof rows.find(r => r?.[n] != null)?.[n] === 'number' ? 'numeric' : 'text');
  if (Array.isArray(raw.columns) && raw.columns.length) {
    const types = Array.isArray(raw.column_types) ? raw.column_types : [];
    columns = raw.columns.map((c, i) => {
      const name = String(typeof c === 'string' ? c : (c?.name || c?.field || ''));
      return { name, type: String((typeof c === 'string' ? types[i] : c?.type) || inf(name)) };
    }).filter(c => c.name);
  } else if (rows[0] && typeof rows[0] === 'object') {
    columns = Object.keys(rows[0]).map(name => ({ name, type: inf(name) }));
  }
  return {
    columns, colMap: new Map(columns.map(c => [c.name, c.type])), rows,
    row_count: Number.isFinite(raw.row_count) ? raw.row_count : rows.length,
    truncated: Boolean(raw.truncated), lineage_col: raw.lineage_col || null,
    execution_ms: raw.execution_ms ?? null, error: raw.error || null,
  };
}

export function resolveBlockAndContext(containerEl, specOrBlock, ctxOrRows) {
  const doc = containerEl?.ownerDocument || globalThis.document;
  ensureVizStyles(doc);
  const inlineDs = Array.isArray(ctxOrRows) ? { rows: ctxOrRows }
    : (ctxOrRows && Array.isArray(ctxOrRows.rows) && !ctxOrRows.datasets && !ctxOrRows.queries) ? ctxOrRows
    : (!ctxOrRows && specOrBlock && Array.isArray(specOrBlock.rows)) ? { rows: specOrBlock.rows } : null;
  if (inlineDs) {
    const dsName = specOrBlock?.dataset || '_inline';
    return { doc, block: { id: specOrBlock?.id || 'viz', ...(specOrBlock || {}), dataset: dsName }, ctx: { datasets: { [dsName]: inlineDs } } };
  }
  return { doc, block: specOrBlock || {}, ctx: ctxOrRows || {} };
}

export function getDatasetForBlock(block, ctx) {
  const name = block?.dataset;
  if (!name) return normalizeDataset(null);
  const raw = ctx?.datasets?.[name] ?? ctx?.queries?.[name] ?? null;
  return normalizeDataset(raw);
}

export function createTooltip(doc, hostEl) {
  let tip = hostEl.querySelector?.(':scope > .fv-tooltip[role="tooltip"]');
  if (!tip) {
    tip = el(doc, 'div', { className: 'fv-tooltip', attrs: { role: 'tooltip', hidden: '', 'aria-hidden': 'true' } });
    hostEl.appendChild(tip);
  }
  return {
    el: tip,
    show(targetEl, lines, opts = {}) {
      tip.replaceChildren();
      for (const line of lines) if (line !== null && line !== undefined && line !== '') tip.appendChild(el(doc, 'div', { className: 'fv-tooltip-row', text: String(line) }));
      tip.hidden = false; tip.removeAttribute('hidden'); tip.setAttribute('aria-hidden', 'false');
      try {
        const hr = hostEl.getBoundingClientRect?.(), tr = targetEl?.getBoundingClientRect?.();
        if (hr && tr && (tr.width > 0 || tr.height > 0)) {
          const w = tip.offsetWidth || 180, h = tip.offsetHeight || 44, maxL = Math.max(4, hr.width - w - 4), maxT = Math.max(4, hr.height - h - 4);
          const ax = tr.left - hr.left + tr.width / 2;
          let left, top;
          if (opts.preferSide) {
            left = ax + 14 + w <= hr.width - 4 ? ax + 14 : (ax - w - 14 >= 4 ? ax - w - 14 : clamp(ax - w / 2, 4, maxL));
            top = clamp(tr.top - hr.top + Math.min(tr.height / 3, 40) - h / 2, 4, maxT);
          } else {
            left = clamp(ax - w / 2, 4, maxL);
            top = tr.top - hr.top - h - 8;
            if (top < 4) top = Math.min(maxT, tr.bottom - hr.top + 8);
          }
          tip.style.left = Math.round(left) + 'px'; tip.style.top = Math.round(top) + 'px';
        }
      } catch {}
    },
    hide() { tip.hidden = true; tip.setAttribute('hidden', ''); tip.setAttribute('aria-hidden', 'true'); },
  };
}

export function attachMarkInteractions(node, { tooltip, tooltipOpts, lines, label, onActivate, allMarks, onEscape, block, row, ctx, ds, cfValue, onHover }) {
  const cur = node.getAttribute('class') || '';
  setAttrs(node, { tabindex: '0', role: 'button', 'aria-label': label ? String(label) : null, class: cur.includes('fv-mark') ? null : (cur ? cur + ' fv-mark' : 'fv-mark') });
  const act = onActivate || (block && ctx ? () => triggerMarkAction(block, row, ctx, ds, cfValue) : null);
  const esc = onEscape || (ctx ? () => ctx.onCrossFilterChange?.(null) : null);
  const setH = (on) => {
    node.classList?.toggle?.('is-hovered', on);
    (node.ownerSVGElement || node.closest?.('svg'))?.classList?.toggle?.('has-hover', on);
    onHover?.(node, on);
  };
  const show = () => { setH(true); tooltip?.show(node, lines || [label || ''], tooltipOpts); };
  const hide = () => { setH(false); tooltip?.hide(); };
  const ev = (e, fn) => node.addEventListener(e, fn);
  ev('mouseenter', show); ev('focus', show); ev('mouseleave', hide); ev('blur', hide); ev('click', e => act?.(e));
  ev('keydown', e => {
    const k = e.key;
    if (k === 'Enter' || k === ' ') { e.preventDefault(); act?.(e); }
    else if (k === 'Escape') { hide(); esc?.(e); }
    else if (/^Arrow(Right|Down|Left|Up)$/.test(k) && allMarks?.length > 1) {
      e.preventDefault();
      const i = allMarks.indexOf(node);
      if (i !== -1) allMarks[(i + (k === 'ArrowRight' || k === 'ArrowDown' ? 1 : -1) + allMarks.length) % allMarks.length]?.focus?.();
    }
  });
  if (allMarks && !allMarks.includes(node)) allMarks.push(node);
}

export function extractDealIds(row, block, ds) {
  if (!row || typeof row !== 'object') return [];
  const col = block?.deal_ids_col || block?.deal_id_col || ds?.lineage_col;
  const raw = col ? row[col] : (row.deal_ids ?? row.record_ids ?? row.hubspot_id ?? row.deal_id ?? row.deal_hubspot_id);
  if (Array.isArray(raw)) return raw.map(String).filter(Boolean);
  if (typeof raw === 'string' && raw.trim()) return [raw.trim()];
  return typeof raw === 'number' && Number.isFinite(raw) ? [String(raw)] : [];
}

export function triggerMarkAction(block, row, ctx, ds, cfValue) {
  const cf = block?.cross_filter?.field;
  if (cf && typeof ctx?.onCrossFilterChange === 'function') {
    const val = row?.__isOtherRollup ? undefined : (row && Object.hasOwn(row, cf) ? row[cf] : cfValue);
    if (val !== undefined && val !== null) return void ctx.onCrossFilterChange({ field: cf, value: val, blockId: block.id });
  }
  const ids = extractDealIds(row, block, ds);
  if (ids.length && typeof ctx?.onOpenDeals === 'function') ctx.onOpenDeals(ids, block?.title || 'Source Deals');
}

export function resolveCountCol(block, ds) {
  if (block?.count_col) return block.count_col;
  if (block?.min_sample === 0 || block?.min_sample === false) return null;
  return SMALL_SAMPLE_COUNT_COLS.find(c => ds?.colMap?.has(c) || (ds?.rows?.[0] && Object.hasOwn(ds.rows[0], c))) || null;
}

export const getMinSample = block => { const n = block?.min_sample != null ? Number(block.min_sample) : NaN; return Number.isFinite(n) && n >= 1 ? n : 5; };
export const isRowLowSample = (row, block, ds, countCol) => { const n = countCol && row ? toFinite(row[countCol]) : null; return n !== null && n < getMinSample(block); };

export function applyLowSample(node, isLow) {
  if (!isLow || !node) return;
  const cur = node.getAttribute('class') || '';
  setAttrs(node, { class: cur.includes('low-sample') ? null : (cur ? cur + ' low-sample' : 'low-sample'), 'data-low-sample': 'true', 'fill-opacity': '0.45', opacity: '0.72' });
}

export const appendLowSampleNote = (doc, container, minSample = 5) => container.appendChild(el(doc, 'div', { className: 'fv-low-sample-note', text: 'Low sample disclosure: dimmed marks represent cohorts with n < ' + minSample + '.' }));

export function linearScale(domainMin, domainMax, rangeMin, rangeMax) {
  const span = domainMax - domainMin || 1;
  return (v) => rangeMin + ((v - domainMin) / span) * (rangeMax - rangeMin);
}

function niceStep(span, count = 4) {
  const raw = Math.abs(span) / Math.max(1, count) || 1;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  return (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag;
}

export function niceDomain(values, includeZero = true, tickCount = 4) {
  const nums = values.filter(v => v !== null && Number.isFinite(v));
  if (!nums.length) return [0, 1];
  let min = includeZero ? Math.min(0, ...nums) : Math.min(...nums);
  let max = includeZero ? Math.max(0, ...nums) : Math.max(...nums);
  if (min === max) {
    if (min === 0) return [0, 1];
    const pad = Math.abs(min) * 0.2;
    min = includeZero ? (min > 0 ? 0 : min * 1.2) : min - pad;
    max = includeZero ? (max > 0 ? max * 1.2 : 0) : max + pad;
  }
  let step = niceStep(max - min, tickCount), dMin = 0, dMax = 1;
  for (let pass = 0; pass < 2; pass++) {
    const eps = step * 1e-9;
    dMin = Math.floor((min + eps) / step) * step;
    dMax = Math.ceil((max - eps) / step) * step;
    if (includeZero && min >= 0) dMin = Math.max(0, dMin);
    if (includeZero && max <= 0) dMax = Math.min(0, dMax);
    if (dMin === dMax) dMax = dMin + step;
    step = niceStep(dMax - dMin, tickCount);
  }
  return [Number(dMin.toPrecision(10)), Number(dMax.toPrecision(10))];
}

const INT_FMTS = new Set('count integer days money signedMoney'.split(' '));
const onlyIntTicks = (ticks, fmt) => {
  if (!fmt || !INT_FMTS.has(fmt)) return ticks;
  const ints = ticks.filter((v) => Math.abs(v - Math.round(v)) < 1e-6);
  return ints.length >= 2 ? ints : ticks;
};

export function niceTicks(min, max, count = 4, fmt = null) {
  const step = niceStep(max - min || 1, count);
  const eps = step * 1e-6;
  const ticks = [];
  for (let v = Math.ceil((min - eps) / step) * step; v <= max + eps && ticks.length < 12; v += step) {
    const val = Math.abs(v) < eps ? 0 : Number(v.toPrecision(10));
    if (val >= min - eps && val <= max + eps) ticks.push(val);
  }
  return onlyIntTicks(ticks.length ? ticks : [min, max], fmt);
}

const NF_SWAP = { money: 'compactMoney', signedMoney: 'compactSignedMoney', compactMoney: 'money', compactSignedMoney: 'signedMoney' };
const KEEP_NF = /^(money|signedMoney|compactMoney|compactSignedMoney|pct|pts|multiple|days)$/;
export const applyNumberFormat = (b, nf) => !nf || nf === 'auto' ? b : nf === 'percent' ? 'pct' : nf === 'integer' ? 'integer'
  : nf === 'compact' ? (b === 'money' || b === 'signedMoney' ? NF_SWAP[b] : KEEP_NF.test(b) ? b : 'compactNumber')
  : nf === 'exact' ? (b === 'compactMoney' || b === 'compactSignedMoney' ? NF_SWAP[b] : KEEP_NF.test(b) ? b : 'number') : b;

export function resolveFormat(block, fieldName, ds, fieldKey) {
  return applyNumberFormat((fieldKey && block?._fieldFormats?.[fieldKey]) || block?.format || inferFormat(fieldName, ds?.colMap?.get(fieldName)), block?.number_format);
}

export function sortBy(list, sort, getLbl, getVal, pinLast) {
  if (!sort || sort === 'none' || typeof sort !== 'string' || list.length < 2) return list;
  const d = sort.endsWith('_desc') ? -1 : 1, byV = sort.startsWith('value_');
  if (!byV && !sort.startsWith('label_')) return list;
  return [...list].sort((a, b) => {
    if (pinLast) { const pa = pinLast(a), pb = pinLast(b); if (pa !== pb) return pa ? 1 : -1; }
    if (byV) { const av = getVal(a), bv = getVal(b); return av === null && bv === null ? 0 : av === null ? 1 : bv === null ? -1 : (av - bv) * d; }
    return String(getLbl(a) ?? '').localeCompare(String(getLbl(b) ?? '')) * d;
  });
}

export function findBlockDatasetError(block, ctx) {
  const names = block?.dataset ? [block.dataset] : [];
  if (block?.kind === 'callout' && typeof block.template === 'string') {
    for (const m of block.template.matchAll(/\{\{\s*((?:base:)?[a-zA-Z_][a-zA-Z0-9_]*)(?:\[\s*\d+\s*\])?\.[a-zA-Z_][a-zA-Z0-9_]*(?:\s*\|\s*[a-zA-Z0-9_]+)?\s*\}\}/g)) {
      if (!names.includes(m[1])) names.push(m[1]);
    }
  }
  for (const name of names) {
    const ds = normalizeDataset(ctx?.datasets?.[name] ?? ctx?.queries?.[name]);
    if (ds.error) return { name, ds, error: ds.error };
  }
  return null;
}

export function renderDatasetError(doc, body, block, err, ctx = {}, errDsName = null) {
  const e = typeof err === 'string' ? { message: err } : (err || {}), dsName = errDsName || block?.dataset;
  let det = null;
  const box = el(doc, 'div', { className: 'fv-error', attrs: { role: 'alert' } },
    el(doc, 'div', { text: e.message || 'Dataset query failed.' }),
    e.hint && el(doc, 'div', { className: 'fv-error-hint', text: e.hint }),
  );
  box.appendChild(el(doc, 'div', { className: 'fv-error-actions' },
    el(doc, 'button', {
      className: 'fv-btn', text: 'Show governed data',
      on: {
        click: () => {
          if (typeof ctx.onShowGovernedData === 'function') return void ctx.onShowGovernedData(block, e);
          if (det) return void (det.hidden = !det.hidden);
          const ds = dsName ? normalizeDataset(ctx?.datasets?.[dsName] ?? ctx?.queries?.[dsName]) : getDatasetForBlock(block, ctx);
          det = el(doc, 'div', { className: 'fv-error-hint', text: `Dataset: ${dsName || 'unknown'} | Code: ${e.code || 'error'} | Columns: ${ds.columns.map(c => `${c.name} (${c.type})`).join(', ') || 'none'}` });
          box.appendChild(det);
        },
      },
    }),
    typeof ctx.onFixWithClaude === 'function' && el(doc, 'button', {
      className: 'fv-btn', text: 'Fix with Claude',
      on: { click: () => ctx.onFixWithClaude?.(dsName && block?.dataset !== dsName ? { ...block, dataset: dsName } : block, e) },
    }),
  ));
  body.appendChild(box);
}

export const formatMeasure = (v, f = 'text', o = {}) => (f === 'compactNumber' ? (toFinite(v) === null ? 'Unavailable' : formatTick(v, 'number')) : formatValue(v, f, o));
export const formatAxis = (v, f) => formatTick(v, f === 'compactNumber' ? 'number' : f);

export function renderEmptyState(doc, container, message = 'No matching data available.') {
  container.appendChild(el(doc, 'div', { className: 'fv-empty', text: message }));
}

export function renderUnavailableState(doc, container) {
  renderEmptyState(doc, container, 'Unavailable — no computable numeric values.');
}

export function renderLegend(doc, container, items, opts = {}) {
  if (!items?.length) return null;
  const hidden = opts.hiddenSet, keys = items.map(it => it.key ?? it.label);
  const onToggle = opts.onToggle || (hidden && opts.onRender ? (k) => {
    if (hidden.has(k)) hidden.delete(k); else { hidden.add(k); if (keys.every(x => hidden.has(x))) hidden.clear(); }
    opts.onRender();
  } : null);
  const wrap = el(doc, 'div', { className: 'fv-legend' + (opts.position === 'top' ? ' is-top' : ''), attrs: onToggle ? { role: 'group', 'aria-label': opts.ariaLabel || 'Series legend' } : undefined });
  items.forEach((it, i) => {
    const sw = el(doc, 'span', 'fv-swatch'); sw.style.background = it.color;
    const cnt = it.count != null ? el(doc, 'span', { className: 'fv-legend-cnt', text: '\u00b7 ' + it.count }) : null, key = keys[i];
    wrap.appendChild(onToggle
      ? el(doc, 'button', { className: 'fv-legend-btn', attrs: { 'aria-pressed': String(hidden ? !hidden.has(key) : it.active !== false), 'data-series-key': key }, on: { click: () => onToggle(key) } }, sw, it.label, cnt)
      : el(doc, 'span', 'fv-legend-item', sw, it.label, cnt));
  });
  container.appendChild(wrap);
  return wrap;
}

export function truncateLabel(str, max = 14) {
  const s = String(str ?? '');
  return s.length > max ? s.slice(0, max - 1).trimEnd() + '\u2026' : s;
}

const charUnits = c => 'ilIjtfr1.,:;\'"|!() '.includes(c) ? 0.56 : 'MWmw@%&'.includes(c) ? 1.32 : (c >= 'A' && c <= 'Z' ? 1.12 : 1);
const approxUnits = s => { let u = 0; for (const c of String(s ?? '')) u += charUnits(c); return u; };

export function measureLeftPad(labels, { min = 80, max = 196, charPx = 6.3, pad = 14 } = {}) {
  let maxU = 0;
  for (const r of labels || []) { const u = approxUnits(r); if (u > maxU) maxU = u; }
  const padL = clamp(Math.ceil(maxU * charPx + pad), min, max), avail = Math.max(8, (padL - pad) / charPx);
  return {
    padL, maxChars: Math.max(10, Math.floor(avail + 1e-9)),
    fit(raw) {
      const s = String(raw ?? '');
      if (approxUnits(s) <= avail + 0.4) return s;
      let acc = 0, cut = 0;
      for (const ch of s) { const w = charUnits(ch); if (acc + w > avail - 1) break; acc += w; cut += ch.length; }
      return s.slice(0, Math.max(1, cut)).trimEnd() + '\u2026';
    },
  };
}

export function svgTruncText(doc, a, raw, max = 14) {
  const f = String(raw ?? '');
  const s = typeof max === 'function' ? max(f) : truncateLabel(f, max);
  const n = svgEl(doc, 'text', a, s);
  if (s !== f) n.appendChild(svgEl(doc, 'title', 0, f));
  return n;
}

export function drawYGrid(doc, svg, ticks, yScale, padL, plotW, fmt) {
  for (const tv of onlyIntTicks(ticks, fmt)) {
    const py = yScale(tv);
    svg.appendChild(svgEl(doc, 'line', { x1: padL, y1: py, x2: padL + plotW, y2: py, class: 'fv-grid-line' }));
    svg.appendChild(svgEl(doc, 'text', { x: padL - 8, y: py + 4, 'text-anchor': 'end', class: 'fv-axis-text' }, formatTick(tv, fmt)));
  }
}
