// Dumbbell (before-vs-after / slope delta) primitive:
// Horizontal category lanes, semantic green/red connector bars, hollow start & solid end markers,
// crisp right-aligned delta readout, hover spotlight, rich tooltip, cross-filter & deal drilldown.

import {
  C,
  appendLowSampleNote,
  appendTooltipCols,
  applyLowSample,
  attachMarkInteractions,
  clamp,
  createHoverLayer,
  createTooltip,
  drawAxisLabels,
  el,
  formatAxis,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  linearScale,
  makeSvg,
  measureLeftPad,
  niceDomain,
  niceTicks,
  renderEmptyState,
  renderUnavailableState,
  resolveCountCol,
  resolveSeriesColor,
  svgEl,
  svgTruncText,
  truncateLabel,
} from './dom.js';
import { prepChart, resolveControlRef } from './controls.js';
import { inferFormat, toFinite } from './format.js';

const MINUS = '\u2212';

function cleanLabel(col) {
  return String(col || '').replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function lookupColorMap(colorMap, keys) {
  if (!colorMap || typeof colorMap !== 'object') return null;
  for (const key of keys) {
    if (key == null || key === '') continue;
    const k0 = String(key);
    const low = k0.trim().toLowerCase();
    const hasMatch = Object.hasOwn(colorMap, k0)
      || Object.keys(colorMap).some((k) => k.trim().toLowerCase() === low);
    if (hasMatch) return resolveSeriesColor(k0, 0, colorMap);
  }
  return null;
}

function formatDelta(delta, fmt) {
  if (delta === null || !Number.isFinite(delta)) return 'Unavailable';
  const z = Object.is(delta, -0) || Math.abs(delta) < 1e-12 ? 0 : delta;
  if (fmt === 'pct') return formatMeasure(z, 'pts');
  if (fmt === 'money' || fmt === 'signedMoney' || fmt === 'compactMoney' || fmt === 'compactSignedMoney') {
    return formatMeasure(z, 'compactSignedMoney')
      .replace(/(\.\d*?[1-9])0+(?=[KMB]$)/, '$1')
      .replace(/\.0+(?=[KMB]$)/, '');
  }
  const sign = z > 0 ? '+' : (z < 0 ? MINUS : '');
  const magFmt = (fmt === 'days' || fmt === 'multiple' || fmt === 'integer' || fmt === 'count') ? fmt : 'number';
  return `${sign}${formatMeasure(Math.abs(z), magFmt)}`;
}

function resolveControlField(raw, ctx, key) {
  if (typeof raw === 'string' && raw.startsWith('$control.')) {
    return resolveControlRef(raw, ctx.localControls, ctx.controlState);
  }
  return { field: raw, format: ctx._fieldFormats?.[key] };
}

export function dumbbell(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
  if (rows.length === 0) return void renderEmptyState(doc, containerEl);

  const catCol = block.category_col || 'category';
  const startRes = resolveControlField(block.start_col || 'start', { ...ctx, _fieldFormats: block._fieldFormats }, 'start_col');
  const endRes = resolveControlField(block.end_col || 'end', { ...ctx, _fieldFormats: block._fieldFormats }, 'end_col');
  const startCol = startRes.field || 'start';
  const endCol = endRes.field || 'end';

  const startLabel = block.start_label ? String(block.start_label) : cleanLabel(startCol);
  const endLabel = block.end_label ? String(block.end_label) : cleanLabel(endCol);
  const colorMap = block.color_map || null;
  const countCol = resolveCountCol(block, ds);
  const minSample = getMinSample(block);

  const inferredEnd = inferFormat(endCol, ds?.colMap?.get(endCol));
  const inferredStart = inferFormat(startCol, ds?.colMap?.get(startCol));
  const valFmt = endRes.format
    || startRes.format
    || block.format
    || (inferredEnd !== 'text' ? inferredEnd : (inferredStart !== 'text' ? inferredStart : 'number'));

  const items = rows.map((row, idx) => {
    const cat = String(row?.[catCol] ?? 'Unavailable');
    const start = toFinite(row?.[startCol]);
    const end = toFinite(row?.[endCol]);
    const delta = start !== null && end !== null ? end - start : null;
    return { row, idx, cat, start, end, delta };
  });

  const allVals = [];
  for (const it of items) {
    if (it.start !== null) allVals.push(it.start);
    if (it.end !== null) allVals.push(it.end);
  }
  if (allVals.length === 0) return void renderUnavailableState(doc, containerEl);

  const sortMode = String(block.sort || 'none').toLowerCase();
  if (sortMode === 'delta_desc') {
    items.sort((a, b) => {
      if (a.delta === null && b.delta === null) return a.idx - b.idx;
      if (a.delta === null) return 1;
      if (b.delta === null) return -1;
      return (b.delta - a.delta) || (a.idx - b.idx);
    });
  } else if (sortMode === 'end_desc') {
    items.sort((a, b) => {
      if (a.end === null && b.end === null) return a.idx - b.idx;
      if (a.end === null) return 1;
      if (b.end === null) return -1;
      return (b.end - a.end) || (a.idx - b.idx);
    });
  }

  const startStrokeDefault = lookupColorMap(colorMap, [startLabel, startCol, 'start']) || C.muted;
  const endOverrideGlobal = lookupColorMap(colorMap, [endLabel, endCol, 'end']);

  // Top legend showing Start (hollow circle) vs End (solid circle)
  const legendWrap = el(doc, 'div', { className: 'fv-legend is-top', attrs: { 'aria-label': 'Dumbbell markers' } },
    el(doc, 'span', { className: 'fv-legend-item' },
      el(doc, 'span', {
        className: 'fv-swatch',
        attrs: { style: `background:${C.surf};border:2px solid ${startStrokeDefault};box-sizing:border-box` },
      }),
      startLabel,
    ),
    el(doc, 'span', { className: 'fv-legend-item' },
      el(doc, 'span', {
        className: 'fv-swatch',
        attrs: { style: `background:${endOverrideGlobal || C.ink}` },
      }),
      endLabel,
    ),
  );
  containerEl.appendChild(legendWrap);

  const [xMin, xMax] = niceDomain(allVals, false);
  const xTicks = niceTicks(xMin, xMax, 4, valFmt);

  const w = 620;
  const rowH = 38;
  const leftMeta = measureLeftPad(items.map((it) => it.cat), { min: 92, max: 188, charPx: 6.3, pad: 14 });
  const padL = leftMeta.padL;
  const padR = 96;
  const padT = 24;
  const padB = block.x_label ? 50 : 34;
  const h = Math.max(140, padT + padB + items.length * rowH);
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const effRowH = plotH / items.length;
  const xScale = linearScale(xMin, xMax, padL, padL + plotW);

  const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${endLabel} vs ${startLabel} by ${catCol}`);

  // Vertical gridlines + X-axis ticks
  for (const tv of xTicks) {
    const px = clamp(xScale(tv), padL, padL + plotW);
    const anchor = px <= padL + 18 ? 'start' : (px >= padL + plotW - 18 ? 'end' : 'middle');
    svg.appendChild(svgEl(doc, 'line', { x1: px, y1: padT, x2: px, y2: padT + plotH, class: 'fv-grid-line' }));
    svg.appendChild(svgEl(doc, 'text', { x: px, y: padT + plotH + 18, 'text-anchor': anchor, class: 'fv-axis-text' }, formatAxis(tv, valFmt)));
  }
  drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h, true);

  // Subtle zero baseline when values span negative & positive
  if (xMin < 0 && xMax > 0) {
    const zx = clamp(xScale(0), padL, padL + plotW);
    svg.appendChild(svgEl(doc, 'line', { x1: zx, y1: padT, x2: zx, y2: padT + plotH, stroke: C.muted, 'stroke-width': 1, 'stroke-opacity': 0.4 }));
  }

  // Right delta column header
  svg.appendChild(svgEl(doc, 'text', {
    x: w - 8, y: 14, 'text-anchor': 'end', 'font-size': 10, fill: C.muted,
  }, '\u0394 Change'));

  const tooltip = createTooltip(doc, containerEl);
  const hoverLayer = createHoverLayer(doc, svg);
  const marks = [];
  let hasLow = false;

  items.forEach((it, i) => {
    const cy = padT + i * effRowH + effRowH / 2;
    const isZero = it.delta !== null && Math.abs(it.delta) < 1e-12;
    const isPos = it.delta !== null && !isZero && it.delta > 0;
    const isNeg = it.delta !== null && !isZero && it.delta < 0;

    const catColor = lookupColorMap(colorMap, [it.cat]);
    const semanticColor = isPos ? C.good : (isNeg ? C.bad : C.muted);
    const connColor = catColor || semanticColor;
    const endFill = catColor || endOverrideGlobal || (isPos ? C.good : (isNeg ? C.bad : C.ink));
    const deltaFill = isPos ? C.good : (isNeg ? C.bad : C.muted);

    // Subtle horizontal guide rail
    svg.insertBefore(svgEl(doc, 'line', {
      x1: padL, y1: cy, x2: padL + plotW, y2: cy, stroke: C.grid, 'stroke-width': 1, 'stroke-opacity': 0.7,
    }), hoverLayer.el);

    // Left category label
    svg.insertBefore(svgTruncText(doc, {
      x: padL - 10, y: cy + 4, 'text-anchor': 'end', class: 'fv-label-text',
    }, it.cat, leftMeta.fit), hoverLayer.el);

    // Full-row interactive group so hover spotlights the entire dumbbell + delta
    const rowGroup = svgEl(doc, 'g', { class: 'fv-mark' });

    // Transparent full-row hit target (covers plot lane + right delta readout)
    const hitH = Math.min(effRowH - 4, 34);
    const hitY = clamp(cy - hitH / 2, padT, padT + plotH - hitH);
    rowGroup.appendChild(svgEl(doc, 'rect', {
      x: padL, y: hitY, width: w - padL - 4, height: hitH, rx: 4, fill: 'transparent',
    }));

    const xStart = it.start !== null ? clamp(xScale(it.start), padL, padL + plotW) : null;
    const xEnd = it.end !== null ? clamp(xScale(it.end), padL, padL + plotW) : null;

    if (xStart !== null && xEnd !== null) {
      rowGroup.appendChild(svgEl(doc, 'line', {
        x1: xStart, y1: cy, x2: xEnd, y2: cy,
        stroke: connColor, 'stroke-width': 3, 'stroke-opacity': isZero ? 0.35 : 0.45, 'stroke-linecap': 'round',
      }));
    }

    const coincident = xStart !== null && xEnd !== null && Math.abs(xEnd - xStart) < 2;
    if (xStart !== null) {
      rowGroup.appendChild(svgEl(doc, 'circle', {
        cx: xStart, cy, r: coincident ? 6.5 : 5, fill: C.surf, stroke: startStrokeDefault, 'stroke-width': 2,
      }));
    }
    if (xEnd !== null) {
      rowGroup.appendChild(svgEl(doc, 'circle', {
        cx: xEnd, cy, r: coincident ? 3.5 : 5.5, fill: endFill, stroke: C.surf, 'stroke-width': 1.5,
      }));
    }

    const deltaText = formatDelta(it.delta, valFmt);
    rowGroup.appendChild(svgEl(doc, 'text', {
      x: w - 8, y: cy + 4, 'text-anchor': 'end', 'font-size': 11.5, 'font-weight': 600,
      fill: deltaFill, style: 'font-variant-numeric:tabular-nums',
    }, truncateLabel(deltaText, 14)));

    const isLow = isRowLowSample(it.row, block, ds, countCol);
    if (isLow) {
      hasLow = true;
      applyLowSample(rowGroup, true);
    }

    const startDisp = formatMeasure(it.row?.[startCol], valFmt);
    const endDisp = formatMeasure(it.row?.[endCol], valFmt);
    const lines = [
      it.cat,
      `${startLabel}: ${startDisp}`,
      `${endLabel}: ${endDisp}`,
      `Change: ${deltaText}`,
    ];
    if (countCol && it.row?.[countCol] !== undefined) lines.push(`n=${formatMeasure(it.row[countCol], 'count')}`);
    if (isLow) lines.push(`Low sample (n < ${minSample})`);
    appendTooltipCols(lines, it.row, block, ds, [catCol, startCol, endCol, countCol]);

    attachMarkInteractions(rowGroup, {
      doc, tooltip, lines,
      label: `${it.cat}: ${startLabel} ${startDisp} to ${endLabel} ${endDisp} (${deltaText})`,
      allMarks: marks, block, row: it.row, ctx, ds,
      cfValue: it.row?.[block.cross_filter?.field || catCol],
      onHover: (_n, entering) => {
        hoverLayer.clear();
        if (!entering) return;
        hoverLayer.el.appendChild(svgEl(doc, 'rect', {
          x: padL, y: hitY, width: plotW, height: hitH, rx: 4, fill: C.ink, 'fill-opacity': 0.04,
        }));
        if (xEnd !== null) {
          hoverLayer.el.appendChild(svgEl(doc, 'line', { x1: xEnd, y1: padT, x2: xEnd, y2: padT + plotH, class: 'fv-xhair' }));
          hoverLayer.el.appendChild(svgEl(doc, 'circle', { cx: xEnd, cy, r: coincident ? 6.5 : 8.5, class: 'fv-hover-ring', stroke: endFill }));
        }
      },
    });
    svg.insertBefore(rowGroup, hoverLayer.el);
  });

  containerEl.appendChild(svg);
  if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
}
