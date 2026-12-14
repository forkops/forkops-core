// Waterfall bridge primitive: subtotal/total hatched anchors, zero-baseline rule,
// positive/negative floating bars, connectors, and net-change pill.

import {
  C,
  appendLowSampleNote,
  appendTooltipCols,
  applyLowSample,
  attachMarkInteractions,
  clamp,
  createTooltip,
  drawAxisLabels,
  drawPill,
  drawYGrid,
  formatAxis,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  linearScale,
  makeSvg,
  niceDomain,
  niceTicks,
  renderEmptyState,
  renderUnavailableState,
  resolveCountCol,
  resolveFormat,
  svgEl,
  svgTruncText,
  svgValLabel,
  xLabelMeta,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';

let wfHatchSeq = 0;

export function waterfall(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
  if (rows.length === 0) return void renderEmptyState(doc, containerEl);

  const labelCol = block.category_col || block.step_col || 'step';
  const valCol = block.value_col || 'amount';
  const typeCol = block.type_col || 'step_type';
  const valFmt = resolveFormat(block, valCol, ds, 'value_col');
  const countCol = resolveCountCol(block, ds);
  const minSample = getMinSample(block);

  let running = 0;
  let hasFinite = false;
  const steps = rows.map((row) => {
    const label = String(row?.[labelCol] ?? 'Step');
    const rawFinite = toFinite(row?.[valCol]);
    if (rawFinite !== null) hasFinite = true;
    const kind = String(row?.[typeCol] || '').toLowerCase();
    let start;
    let end;
    let tone = 'ink';
    if (rawFinite === null) {
      start = running;
      end = running;
      tone = 'ink';
    } else if (kind === 'subtotal' || kind === 'total') {
      start = 0;
      end = rawFinite;
      running = rawFinite;
      tone = 'ink';
    } else if (kind === 'negative') {
      const delta = rawFinite > 0 ? -rawFinite : rawFinite;
      start = running;
      end = running + delta;
      running = end;
      tone = 'bad';
    } else {
      const delta = kind === 'positive' ? Math.abs(rawFinite) : rawFinite;
      start = running;
      end = running + delta;
      running = end;
      tone = delta >= 0 ? 'good' : 'bad';
    }
    return { row, label, rawFinite, kind, start, end, tone };
  });

  if (!hasFinite) {
    renderUnavailableState(doc, containerEl);
    return;
  }

  const isAnchor = (s) => s && s.rawFinite !== null && (s.kind === 'subtotal' || s.kind === 'total');
  const hasAnchor = steps.some(isAnchor);
  const hasNetPill = steps.length >= 2 && isAnchor(steps[0]) && isAnchor(steps[steps.length - 1]);

  const bounds = [];
  for (const s of steps) bounds.push(s.start, s.end);
  const [dMin, dMax] = niceDomain(bounds, true);
  const ticks = niceTicks(dMin, dMax, 4);

  const w = 620;
  const h = 280 + (block.x_label ? 14 : 0);
  const padL = block.y_label ? 78 : 66;
  const padR = 24;
  const padT = hasNetPill ? 30 : 22;
  const padB = 48 + (block.x_label ? 14 : 0);
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const yScale = linearScale(dMin, dMax, padT + plotH, padT);
  const yCl = v => clamp(yScale(v), padT, padT + plotH);

  const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || 'Waterfall bridge');
  const add = (t, a, s) => svg.appendChild(svgEl(doc, t, a, s));
  let hatchId = null;
  if (hasAnchor) {
    hatchId = 'fv-wf-h-' + (++wfHatchSeq);
    const defs = add('defs'), pat = svgEl(doc, 'pattern', { id: hatchId, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' });
    pat.appendChild(svgEl(doc, 'line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: C.surf, 'stroke-width': 1.2, 'stroke-opacity': 0.24 }));
    defs.appendChild(pat);
  }

  drawYGrid(doc, svg, ticks, yScale, padL, plotW, valFmt);
  const zeroY = yCl(0);
  add('line', { x1: padL, y1: zeroY, x2: padL + plotW, y2: zeroY, class: 'fv-zero-line', 'data-zero-line': 'true' });
  drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h);

  const tooltip = createTooltip(doc, containerEl), marks = [];
  let hasLow = false;
  const band = plotW / steps.length, barW = clamp(band * 0.56, 12, 56), xl = xLabelMeta(steps.length, plotW, 12);
  const showStepVal = block.show_values === false ? false : (block.show_values === true || band >= 44);

  steps.forEach((s, i) => {
    const bx = padL + i * band + (band - barW) / 2, y0 = yCl(Math.max(s.start, s.end)), y1 = yCl(Math.min(s.start, s.end));
    const fill = s.tone === 'good' ? C.good : s.tone === 'bad' ? C.bad : C.ink;

    if (i > 0) {
      const py = yCl(steps[i - 1].end);
      add('line', { x1: padL + (i - 1) * band + (band + barW) / 2, y1: py, x2: bx, y2: py, stroke: C.muted, 'stroke-width': 1, 'stroke-dasharray': '2 2' });
    }

    const rectH = Math.min(padT + plotH - y0, Math.max(3, y1 - y0));
    const rect = svgEl(doc, 'rect', { x: bx, y: y0, width: barW, height: rectH, rx: 2, fill });
    if (isRowLowSample(s.row, block, ds, countCol)) { hasLow = true; applyLowSample(rect, true); }

    const disp = formatMeasure(s.row?.[valCol], valFmt);
    const axisLabel = s.rawFinite === null ? 'Unavailable' : (block.number_format === 'exact' ? disp : formatAxis(s.rawFinite, valFmt));
    if (block.show_values !== false && (showStepVal || s.rawFinite === null)) {
      const isNeg = s.end < s.start && s.kind !== 'subtotal' && s.kind !== 'total';
      const lblY = isNeg && y0 + rectH + 12 <= padT + plotH - 2 ? y0 + rectH + 12 : Math.max(hasNetPill ? 24 : 12, y0 - 4);
      svg.appendChild(svgValLabel(doc, bx + barW / 2, lblY, axisLabel, { 'text-anchor': 'middle' }));
    }
    if (xl.show(i)) svg.appendChild(svgTruncText(doc, { x: bx + barW / 2, y: padT + plotH + 18, 'text-anchor': 'middle', class: 'fv-label-text' }, s.label, xl.chars));
    const tipLines = [s.label, `${valCol}: ${disp}`, `End: ${formatMeasure(s.end, valFmt)}`];
    appendTooltipCols(tipLines, s.row, block, ds, [labelCol, valCol, typeCol]);
    attachMarkInteractions(rect, { doc, tooltip, lines: tipLines, label: `${s.label}: ${disp}`, allMarks: marks, block, row: s.row, ctx, ds });
    svg.appendChild(rect);
    if (hatchId && isAnchor(s)) add('path', { d: `M${bx},${y0}H${bx + barW}V${y0 + rectH}H${bx}Z`, fill: `url(#${hatchId})`, 'pointer-events': 'none', 'data-anchor-hatch': 'true' });
  });

  if (hasNetPill) {
    const netDelta = steps[steps.length - 1].end - steps[0].end;
    const rawNet = valFmt === 'pct'
      ? formatMeasure(netDelta, 'pts')
      : (netDelta > 0 ? `+${formatAxis(netDelta, valFmt).replace(/^\+/, '')}` : formatAxis(netDelta, valFmt));
    const netTone = netDelta > 0 ? C.good : netDelta < 0 ? C.bad : C.muted;
    drawPill(doc, svg, padL + plotW / 2, 12, `Net ${rawNet}`, {
      pillAttrs: { 'data-net-pill': 'true', stroke: netTone },
      textAttrs: { fill: netTone },
    });
  }

  containerEl.appendChild(svg);
  if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
}
