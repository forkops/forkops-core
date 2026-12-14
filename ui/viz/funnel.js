// Funnel primitive: stage_col, order_col asc sort, value_col (fallback count_col), step & cumulative %,
// connecting trapezoid flow polygons, and pure-numeric bottleneck indicator.

import {
  C,
  appendLowSampleNote,
  appendTooltipCols,
  applyLowSample,
  attachMarkInteractions,
  createTooltip,
  el,
  formatAxis,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  makeSvg,
  measureLeftPad,
  renderEmptyState,
  renderUnavailableState,
  resolveCountCol,
  resolveFormat,
  sortBy,
  svgEl,
  svgTruncText,
  svgValLabel,
  truncateLabel,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';

export function funnel(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
  if (rows.length === 0) return void renderEmptyState(doc, containerEl);

  const stageCol = block.stage_col || 'stage';
  const valueCol = block.value_col || block.count_col || 'value';
  const valKey = block.value_col ? 'value_col' : 'count_col';
  const countCol = resolveCountCol(block, ds) || block.count_col;
  const daysCol = block.days_col;
  const daysFmt = block._fieldFormats?.days_col || 'days';
  const valFmt = resolveFormat(block, valueCol, ds, valKey);
  const minSample = getMinSample(block);

  const sorted = block.sort && block.sort !== 'none'
    ? sortBy(rows, block.sort, r => r?.[stageCol], r => toFinite(r?.[valueCol]))
    : (block.order_col
      ? [...rows].sort((a, b) => (toFinite(a?.[block.order_col]) ?? 0) - (toFinite(b?.[block.order_col]) ?? 0))
      : rows);
  const isRanked = block.variant === 'ranked' || block.variant === 'horizontal';

  const finiteVals = sorted.map((r) => toFinite(r?.[valueCol])).filter((v) => v !== null);
  if (finiteVals.length === 0) return void renderUnavailableState(doc, containerEl);

  const posVals = finiteVals.filter((v) => v > 0);
  const maxVal = posVals.length ? Math.max(...posVals) : 1;
  const firstVal = toFinite(sorted[0]?.[valueCol]);
  const topVal = firstVal !== null && firstVal > 0 ? firstVal : maxVal;
  const nonMonotonic = sorted.some((r, i) => {
    if (!i) return false;
    const v = toFinite(r?.[valueCol]);
    const p = toFinite(sorted[i - 1]?.[valueCol]);
    return v !== null && p !== null && v > p;
  });

  const leftMeta = measureLeftPad(sorted.map((r) => r?.[stageCol] ?? 'Unavailable'), { min: 96, max: 188, charPx: 6.3, pad: 14 });
  const padL = leftMeta.padL;
  const rowH = 42, padT = 12, padR = daysCol ? 204 : 178, w = 640, barAreaW = w - padL - padR;
  const svg = makeSvg(doc, '0 0 ' + w + ' ' + (padT + sorted.length * rowH + 10), block.title || 'Stage funnel');
  const tooltip = createTooltip(doc, containerEl), marks = [];
  let hasLow = false, maxDropIdx = -1, maxDropRatio = 0, maxDaysIdx = -1, maxDaysVal = -Infinity, minDaysVal = Infinity, daysCount = 0;

  const stages = sorted.map((row, idx) => {
    const val = toFinite(row?.[valueCol]), prevVal = idx > 0 ? toFinite(sorted[idx - 1]?.[valueCol]) : val;
    const rawDays = daysCol ? toFinite(row?.[daysCol]) : null;
    if (sorted.length >= 3) {
      if (idx > 0 && prevVal > 0 && val !== null && val >= 0 && val < prevVal) {
        const drop = 1 - val / prevVal;
        if (drop > maxDropRatio) { maxDropRatio = drop; maxDropIdx = idx; }
      }
      if (rawDays > 0) { daysCount++; if (rawDays > maxDaysVal) { maxDaysVal = rawDays; maxDaysIdx = idx; } if (rawDays < minDaysVal) minDaysVal = rawDays; }
    }
    const y = padT + idx * rowH, pos = val !== null ? Math.max(0, val) : 0;
    const bw = val === null ? 0 : Math.min(barAreaW, pos > 0 ? Math.max(4, Math.round((pos / maxVal) * barAreaW)) : 0);
    return { row, idx, val, prevVal, rawDays, y, bw, bx: isRanked ? padL : padL + Math.round((barAreaW - bw) / 2), yTop: y + 5, yBot: y + 31 };
  });
  if (daysCount < 2 || maxDaysVal <= minDaysVal) maxDaysIdx = -1;

  if (!isRanked) {
    for (let i = 0; i < stages.length - 1; i++) {
      const a = stages[i], b = stages[i + 1];
      if (a.bw <= 0 || b.bw <= 0) continue;
      const isDrop = i + 1 === maxDropIdx;
      svg.appendChild(svgEl(doc, 'polygon', {
        class: 'fv-funnel-flow', points: `${a.bx},${a.yBot} ${a.bx + a.bw},${a.yBot} ${b.bx + b.bw},${b.yTop} ${b.bx},${b.yTop}`,
        fill: isDrop ? C.bad : C.line, 'fill-opacity': isDrop ? 0.18 : 0.62, 'pointer-events': 'none', ...(isDrop ? { 'data-bottleneck-flow': 'dropoff' } : {}),
      }));
    }
  }

  stages.forEach(({ row, idx, val, prevVal, rawDays, y, bw, bx }) => {
    const cumPct = val !== null && topVal > 0 ? ((val / topVal) * 100).toFixed(1) + '%' : 'Unavailable';
    const stepPct = idx === 0 ? (val !== null ? '100.0%' : 'Unavailable') : (val !== null && prevVal > 0 ? ((val / prevVal) * 100).toFixed(1) + '%' : 'Unavailable');
    svg.appendChild(svgTruncText(doc, { x: padL - 10, y: y + 21.5, 'text-anchor': 'end', class: 'fv-label-text' }, row?.[stageCol] ?? 'Unavailable', leftMeta.fit));
    const rect = svgEl(doc, 'rect', { x: bx, y: y + 5, width: bw, height: 26, rx: 3, fill: C.ink, opacity: Math.max(0.45, 1 - idx * 0.08) });
    if (isRowLowSample(row, block, ds, countCol)) { hasLow = true; applyLowSample(rect, true); }
    const dispVal = formatMeasure(row?.[valueCol], valFmt);
    const compactVal = block.number_format === 'exact' ? dispVal : (val !== null && (valFmt === 'money' || valFmt === 'signedMoney') ? formatAxis(val, valFmt) : dispVal);
    const metaParts = [dispVal, stepPct + ' step', cumPct + ' vs first'];
    if (countCol && row?.[countCol] !== undefined) metaParts.push('n=' + formatMeasure(row[countCol], 'count'));
    const dispDays = daysCol && row?.[daysCol] !== undefined ? formatMeasure(row[daysCol], daysFmt) : null;
    if (dispDays !== null) metaParts.push(dispDays);
    let badge = ' (' + stepPct + ')';
    if (val !== null && idx === 0 && nonMonotonic) badge = '';
    else if (val !== null && idx > 0 && prevVal > 0 && val > prevVal) {
      const jump = ((val - prevVal) / prevVal) * 100;
      badge = ' (+' + (jump >= 100 ? Math.round(jump) : jump.toFixed(1)) + '%)';
    }
    const rightText = truncateLabel(compactVal + badge + (rawDays !== null && dispDays ? ' \u00b7 ' + dispDays : ''), daysCol ? 28 : 26);
    if (idx === maxDropIdx || idx === maxDaysIdx) {
      const isDrop = idx === maxDropIdx;
      const pip = svgEl(doc, 'circle', { cx: padL + barAreaW + 5, cy: y + 18, r: 2.8, fill: isDrop ? C.bad : C.mod, class: 'fv-bottleneck-pip', 'data-bottleneck': isDrop ? 'dropoff' : 'days' });
      pip.appendChild(svgEl(doc, 'title', 0, isDrop ? 'Largest step drop-off' : 'Longest stage duration'));
      svg.appendChild(pip);
    }
    if (block.show_values !== false) svg.appendChild(svgValLabel(doc, padL + barAreaW + 12, y + 21.5, rightText));
    const tipLines = [String(row?.[stageCol] ?? ''), ...metaParts];
    appendTooltipCols(tipLines, row, block, ds, [stageCol, valueCol, countCol, daysCol]);
    attachMarkInteractions(rect, { doc, tooltip, lines: tipLines, label: String(row?.[stageCol] ?? '') + ': ' + metaParts.join(', '), allMarks: marks, block, row, ctx, ds });
    svg.appendChild(rect);
  });

  containerEl.appendChild(svg);
  if (nonMonotonic) containerEl.appendChild(el(doc, 'div', { className: 'fv-low-sample-note', text: 'Non-monotonic stages (mid-funnel entries); bars scaled to peak stage.' }));
  if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
}
