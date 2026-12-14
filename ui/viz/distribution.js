// Distribution primitive: ungrouped histogram (+ micro-rug, median pill, P25-P75 IQR band, bin deal drilldown)
// and grouped horizontal strip + IQR box comparison when group_col is set (or mode === 'strip').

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
  drawYGrid,
  el,
  extractDealIds,
  formatAxis,
  formatMeasure,
  getMinSample,
  linearScale,
  makeSvg,
  measureLeftPad,
  niceDomain,
  niceTicks,
  renderEmptyState,
  renderLegend,
  renderUnavailableState,
  resolveFormat,
  resolveSeriesColor,
  svgEl,
  svgTruncText,
  truncateLabel,
} from './dom.js';
import { prepChart, resolveControlRef } from './controls.js';
import { toFinite } from './format.js';

function cleanLabel(col) {
  return String(col || '').replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function quantile(sorted, p) {
  if (!sorted.length) return null;
  if (sorted.length === 1) return sorted[0];
  const pos = (sorted.length - 1) * p;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

function computeStats(vals) {
  if (!vals.length) return null;
  const s = [...vals].sort((a, b) => a - b);
  return {
    n: s.length,
    min: s[0],
    q25: quantile(s, 0.25),
    med: quantile(s, 0.5),
    q75: quantile(s, 0.75),
    max: s[s.length - 1],
  };
}

function drawMedPill(doc, svg, x, y, text) {
  const tw = Math.max(46, Math.round(text.length * 6.1 + 12));
  svg.appendChild(svgEl(doc, 'rect', { x: x - tw / 2, y: y - 8, width: tw, height: 16, rx: 3, class: 'fv-med-pill' }));
  svg.appendChild(svgEl(doc, 'text', { x, y: y + 3.5, 'text-anchor': 'middle', class: 'fv-med-txt' }, text));
}

function chooseBinCount(stats, explicitBins) {
  const eb = toFinite(explicitBins);
  if (eb !== null) return clamp(Math.round(eb), 4, 30);
  if (!stats || stats.n < 2) return 6;
  const span = stats.max - stats.min;
  const iqr = stats.q75 - stats.q25;
  if (span > 0 && iqr > 0 && stats.n >= 4) {
    const fdWidth = (2 * iqr) / Math.cbrt(stats.n);
    if (fdWidth > 0) return clamp(Math.ceil(span / fdWidth), 6, 16);
  }
  return clamp(Math.ceil(Math.log2(stats.n) + 1), 6, 16);
}

function collectDealIds(rows, block, ds) {
  const seen = new Set();
  const out = [];
  for (const r of rows) {
    for (const id of extractDealIds(r, block, ds)) {
      if (!seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
  }
  return out;
}

function buildSyntheticRow(dealIds, block, ds, extra = null) {
  const dealCol = block.deal_ids_col || block.deal_id_col || ds?.lineage_col || 'deal_ids';
  return { ...(extra || {}), [dealCol]: dealIds };
}

function renderSummaryKey(doc, containerEl, items) {
  const wrap = el(doc, 'div', { className: 'fv-legend is-top' });
  for (const it of items) {
    if (!it) continue;
    const sw = it.kind === 'line'
      ? el(doc, 'span', { attrs: { style: `display:inline-block;width:12px;height:0;border-top:2px dashed ${it.color || C.ink};flex-shrink:0` } })
      : it.kind === 'tick'
        ? el(doc, 'span', { attrs: { style: `display:inline-block;width:2.5px;height:11px;border-radius:1px;background:${it.color || C.ink};flex-shrink:0` } })
        : it.kind === 'box'
          ? el(doc, 'span', { attrs: { style: `display:inline-block;width:12px;height:8px;border-radius:2px;background:${it.color || C.ink};opacity:.22;border:1px solid ${it.color || C.ink};flex-shrink:0` } })
          : it.color
            ? el(doc, 'span', { className: 'fv-swatch', attrs: { style: `background:${it.color}` } })
            : null;
    wrap.appendChild(el(doc, 'span', { className: 'fv-legend-item' }, sw, it.text));
  }
  containerEl.appendChild(wrap);
}

function drawXAxis(doc, svg, xTicks, xScale, padL, padT, plotW, plotH, valFmt, labelY) {
  for (const tv of xTicks) {
    const px = clamp(xScale(tv), padL, padL + plotW);
    const anchor = px <= padL + 18 ? 'start' : (px >= padL + plotW - 18 ? 'end' : 'middle');
    svg.appendChild(svgEl(doc, 'line', { x1: px, y1: padT, x2: px, y2: padT + plotH, class: 'fv-grid-line' }));
    svg.appendChild(svgEl(doc, 'text', { x: px, y: labelY, 'text-anchor': anchor, class: 'fv-axis-text' }, formatAxis(tv, valFmt)));
  }
}

function renderHistogram(doc, containerEl, block, ctx, ds, items, groupCol, valCol, valFmt, hiddenGroups, onRender) {
  const colorMap = block.color_map || null;
  const labelCol = block.label_col || null;
  const groups = groupCol ? [...new Set(items.map((p) => p.grp))] : ['_all'];
  const groupCounts = new Map(groups.map((g) => [g, 0]));
  for (const p of items) groupCounts.set(p.grp, (groupCounts.get(p.grp) || 0) + 1);
  const groupColor = new Map(groups.map((g, i) => [g, resolveSeriesColor(g === '_all' ? valCol : g, i, colorMap)]));

  const visibleItems = groupCol && hiddenGroups.size > 0
    ? items.filter((p) => !hiddenGroups.has(p.grp))
    : items;
  const visibleGroups = groupCol && hiddenGroups.size > 0
    ? groups.filter((g) => !hiddenGroups.has(g))
    : groups;

  const allVals = items.map((p) => p.val);
  const allStats = computeStats(allVals);
  const visStats = computeStats(visibleItems.map((p) => p.val));
  const includeZero = allStats.min >= 0 && allStats.min <= (allStats.max - allStats.min) * 0.25;
  const [xMin, xMax] = niceDomain(allVals, includeZero);
  const xTicks = niceTicks(xMin, xMax, 5, valFmt);

  const binCount = chooseBinCount(allStats, block.bins);
  const binSpan = (xMax - xMin) / binCount;
  const bins = Array.from({ length: binCount }, (_, i) => ({
    i,
    x0: xMin + i * binSpan,
    x1: i === binCount - 1 ? xMax : xMin + (i + 1) * binSpan,
    items: [],
    byGroup: new Map(),
  }));

  for (const p of visibleItems) {
    const idx = clamp(Math.floor(((p.val - xMin) / (xMax - xMin || 1)) * binCount), 0, binCount - 1);
    const b = bins[idx];
    b.items.push(p);
    if (!b.byGroup.has(p.grp)) b.byGroup.set(p.grp, []);
    b.byGroup.get(p.grp).push(p);
  }

  const maxCount = Math.max(1, ...bins.map((b) => b.items.length));
  const [, yMax] = niceDomain([0, maxCount], true, 4);
  const yTicks = niceTicks(0, yMax, 4, 'count');

  if (groupCol && groups.length > 1) {
    renderLegend(doc, containerEl, groups.map((g) => ({
      key: g, label: g, color: groupColor.get(g), count: groupCounts.get(g),
    })), { position: 'top', ariaLabel: `${groupCol} series`, hiddenSet: hiddenGroups, onRender });
  } else if (visStats) {
    const keyItems = [{ kind: 'line', color: C.ink, text: `Median ${formatMeasure(visStats.med, valFmt)}` }];
    if (visStats.n >= 4 && visStats.q75 > visStats.q25) {
      keyItems.push({ kind: 'box', color: C.ink, text: `IQR ${formatAxis(visStats.q25, valFmt)}\u2013${formatAxis(visStats.q75, valFmt)}` });
    }
    keyItems.push({ text: `n=${formatMeasure(visStats.n, 'count')}` });
    renderSummaryKey(doc, containerEl, keyItems);
  }

  const w = 620;
  const rugH = 10;
  const padL = block.y_label ? 68 : 62;
  const padR = 24;
  const padT = 34;
  const padB = (block.x_label ? 54 : 38) + rugH;
  const h = 290 + (block.x_label ? 14 : 0);
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const baseY = padT + plotH;

  const xScale = linearScale(xMin, xMax, padL, padL + plotW);
  const yScale = linearScale(0, yMax, baseY, padT);

  const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `Distribution of ${valCol}`);
  drawYGrid(doc, svg, yTicks, yScale, padL, plotW, 'count');
  drawXAxis(doc, svg, xTicks, xScale, padL, padT, plotW, plotH, valFmt, baseY + rugH + 15);
  drawAxisLabels(doc, svg, { ...block, y_label: block.y_label || 'Count' }, padL, padT, plotW, plotH, h);

  // Subtle P25-P75 IQR band behind bars
  if (visStats && visStats.n >= 4 && visStats.q75 > visStats.q25) {
    const q25x = clamp(xScale(visStats.q25), padL, padL + plotW);
    const q75x = clamp(xScale(visStats.q75), padL, padL + plotW);
    const iqrW = Math.max(0, q75x - q25x);
    if (iqrW >= 2) {
      svg.appendChild(svgEl(doc, 'rect', {
        x: q25x, y: padT, width: iqrW, height: plotH, fill: C.ink, 'fill-opacity': 0.06, 'pointer-events': 'none',
      }));
      for (const ex of [q25x, q75x]) {
        svg.appendChild(svgEl(doc, 'line', {
          x1: ex, y1: padT, x2: ex, y2: baseY, stroke: C.ink, 'stroke-opacity': 0.14, 'stroke-width': 1, 'pointer-events': 'none',
        }));
      }
    }
  }

  // Zero reference line when spanning negative & positive
  if (xMin < 0 && xMax > 0) {
    const zx = clamp(xScale(0), padL, padL + plotW);
    svg.appendChild(svgEl(doc, 'line', { x1: zx, y1: padT, x2: zx, y2: baseY, stroke: C.muted, 'stroke-width': 1, 'stroke-opacity': 0.4 }));
  }

  // Baseline rule
  svg.appendChild(svgEl(doc, 'line', { x1: padL, y1: baseY, x2: padL + plotW, y2: baseY, stroke: C.muted, 'stroke-width': 1, 'stroke-opacity': 0.45 }));

  const tooltip = createTooltip(doc, containerEl);
  const marks = [];
  const barLabels = [];
  const totalVis = Math.max(1, visibleItems.length);

  for (const b of bins) {
    if (b.items.length === 0) continue;
    const rawX0 = clamp(xScale(b.x0), padL, padL + plotW);
    const rawX1 = clamp(xScale(b.x1), padL, padL + plotW);
    const gap = (rawX1 - rawX0) > 6 ? 1 : 0;
    const bx = clamp(rawX0 + gap, padL, padL + plotW - 2);
    const bw = Math.max(2, Math.min(padL + plotW - bx, rawX1 - rawX0 - gap * 2));
    const rangeLabel = `${formatAxis(b.x0, valFmt)} \u2013 ${formatAxis(b.x1, valFmt)}`;

    let accCount = 0;
    for (const grp of visibleGroups) {
      const grpItems = b.byGroup.get(grp);
      if (!grpItems || grpItems.length === 0) continue;
      const yBottom = clamp(yScale(accCount), padT, baseY);
      accCount += grpItems.length;
      const yTop = clamp(yScale(accCount), padT, baseY);
      const bh = Math.min(baseY - yTop, Math.max(2, yBottom - yTop));
      const fill = groupColor.get(grp) || C.ink;

      const rect = svgEl(doc, 'rect', {
        x: bx, y: yTop, width: bw, height: bh, rx: 2, fill, 'fill-opacity': 0.86,
      });

      const grpRows = grpItems.map((p) => p.row);
      const binDealIds = collectDealIds(grpRows, block, ds);
      const sharePct = ((grpItems.length / totalVis) * 100).toFixed(1);
      const lines = [rangeLabel];
      if (groupCol && grp !== '_all') lines.push(`${cleanLabel(groupCol)}: ${grp}`);
      lines.push(`Count: ${formatMeasure(grpItems.length, 'count')} (${sharePct}%)`);

      if (labelCol) {
        const samples = grpRows.map((r) => r?.[labelCol]).filter((v) => v != null && String(v).trim() !== '').slice(0, 3);
        if (samples.length) lines.push(`${cleanLabel(labelCol)}: ${samples.map((s) => truncateLabel(s, 22)).join(', ')}${grpItems.length > samples.length ? '\u2026' : ''}`);
      }
      if (Array.isArray(block.tooltip_cols) && block.tooltip_cols.length) {
        for (const tc of block.tooltip_cols) {
          if (!tc || tc === valCol || tc === groupCol || tc === labelCol) continue;
          const uniq = [...new Set(grpRows.map((r) => r?.[tc]).filter((v) => v !== undefined && v !== null && String(v).trim() !== ''))];
          if (uniq.length > 0) {
            const shown = uniq.slice(0, 3).map((v) => truncateLabel(v, 18)).join(', ');
            lines.push(`${tc.replace(/_/g, ' ')}: ${shown}${uniq.length > 3 ? '\u2026' : ''}`);
          }
        }
      }
      if (binDealIds.length > 0) {
        lines.push(`Source records: ${binDealIds.length}`);
      }

      const rawGrp = groupCol && grp !== '_all' && grpItems.every((p) => p.rawGrp != null) ? grpItems[0].rawGrp : null;
      const extra = groupCol && rawGrp != null ? { [groupCol]: rawGrp } : null;
      const synRow = buildSyntheticRow(binDealIds, block, ds, extra);
      attachMarkInteractions(rect, {
        doc, tooltip, lines,
        label: `${rangeLabel}${groupCol && grp !== '_all' ? ' ' + grp : ''}: ${grpItems.length}`,
        allMarks: marks, block, row: synRow, ctx, ds,
        cfValue: undefined,
      });
      svg.appendChild(rect);
    }

    // Queue crisp count above bar (rendered above median hairline with surface halo)
    if (bw >= 24 && b.items.length > 0) {
      const topY = clamp(yScale(b.items.length), padT, baseY);
      if (topY >= padT + 8) {
        barLabels.push({ x: bx + bw / 2, y: topY - 4, text: String(b.items.length) });
      }
    }
  }

  // Micro-rug ticks below baseline (downsampled deterministically if > 240)
  const rugStep = visibleItems.length > 240 ? Math.ceil(visibleItems.length / 240) : 1;
  for (let i = 0; i < visibleItems.length; i += rugStep) {
    const rx = clamp(xScale(visibleItems[i].val), padL, padL + plotW);
    svg.appendChild(svgEl(doc, 'line', {
      x1: rx, y1: baseY + 2, x2: rx, y2: baseY + rugH - 2,
      stroke: C.ink, 'stroke-opacity': 0.35, 'stroke-width': 1, 'pointer-events': 'none',
    }));
  }

  // Vertical dashed Median line (with subtle surface casing for contrast over dark bars) + pill
  if (visStats && visStats.med !== null) {
    const mx = clamp(xScale(visStats.med), padL, padL + plotW);
    const txt = `Med ${formatAxis(visStats.med, valFmt)}`;
    const half = Math.max(24, (txt.length * 6.1 + 12) / 2);
    svg.appendChild(svgEl(doc, 'line', {
      x1: mx, y1: padT, x2: mx, y2: baseY,
      stroke: C.surf, 'stroke-width': 2.5, 'stroke-opacity': 0.55, 'pointer-events': 'none',
    }));
    svg.appendChild(svgEl(doc, 'line', { x1: mx, y1: padT, x2: mx, y2: baseY, class: 'fv-ref-line', opacity: 0.78, 'pointer-events': 'none' }));
    drawMedPill(doc, svg, clamp(mx, padL + half, padL + plotW - half), 14, txt);
  }

  for (const bl of barLabels) {
    svg.appendChild(svgEl(doc, 'text', {
      x: bl.x, y: bl.y, 'text-anchor': 'middle', class: 'fv-axis-text', 'pointer-events': 'none',
      style: `paint-order:stroke;stroke:${C.surf};stroke-width:3px;stroke-linejoin:round`,
    }, bl.text));
  }

  containerEl.appendChild(svg);
}

function renderGroupedStrip(doc, containerEl, block, ctx, ds, items, groupCol, valCol, valFmt) {
  const colorMap = block.color_map || null;
  const labelCol = block.label_col || null;
  const minSample = getMinSample(block);
  const checkLowSample = block.min_sample !== 0 && block.min_sample !== false;

  const groupOrder = [];
  const byGroup = new Map();
  for (const p of items) {
    const g = groupCol ? p.grp : (block.x_label || cleanLabel(valCol));
    if (!byGroup.has(g)) {
      groupOrder.push(g);
      byGroup.set(g, []);
    }
    byGroup.get(g).push(p);
  }

  const allVals = items.map((p) => p.val);
  const overallStats = computeStats(allVals);
  const includeZero = overallStats.min >= 0 && overallStats.min <= (overallStats.max - overallStats.min) * 0.25;
  const [xMin, xMax] = niceDomain(allVals, includeZero);
  const xTicks = niceTicks(xMin, xMax, 4, valFmt);

  renderSummaryKey(doc, containerEl, [
    { kind: 'box', color: C.ink, text: 'Box: P25\u2013P75 IQR' },
    { kind: 'tick', color: C.ink, text: 'Tick: Median' },
    { text: `n=${formatMeasure(items.length, 'count')}` },
  ]);

  const w = 620;
  const laneH = 44;
  const leftMeta = measureLeftPad(groupOrder, { min: 88, max: 188, charPx: 6.3, pad: 14 });
  const padL = leftMeta.padL;
  const padR = 96;
  const padT = 26;
  const padB = block.x_label ? 50 : 34;
  const h = Math.max(140, padT + padB + groupOrder.length * laneH);
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const effLaneH = plotH / groupOrder.length;
  const xScale = linearScale(xMin, xMax, padL, padL + plotW);

  const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${valCol} distribution${groupCol ? ` by ${groupCol}` : ''}`);
  drawXAxis(doc, svg, xTicks, xScale, padL, padT, plotW, plotH, valFmt, padT + plotH + 18);
  drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h, true);

  // Subtle right column header
  svg.appendChild(svgEl(doc, 'text', {
    x: w - 6, y: 15, 'text-anchor': 'end', 'font-size': 10, fill: C.muted,
  }, 'Med \u00b7 n'));

  // Zero reference line when spanning negative & positive
  if (xMin < 0 && xMax > 0) {
    const zx = clamp(xScale(0), padL, padL + plotW);
    svg.appendChild(svgEl(doc, 'line', { x1: zx, y1: padT, x2: zx, y2: padT + plotH, stroke: C.muted, 'stroke-width': 1, 'stroke-opacity': 0.35 }));
  }

  // Overall dashed median line when comparing multiple groups
  if (groupOrder.length > 1 && overallStats && overallStats.med !== null) {
    const omx = clamp(xScale(overallStats.med), padL, padL + plotW);
    const txt = `All Med ${formatAxis(overallStats.med, valFmt)}`;
    const half = Math.max(28, (txt.length * 6.1 + 12) / 2);
    svg.appendChild(svgEl(doc, 'line', { x1: omx, y1: padT, x2: omx, y2: padT + plotH, class: 'fv-ref-line', opacity: 0.35, 'pointer-events': 'none' }));
    drawMedPill(doc, svg, clamp(omx, padL + half, padL + plotW - half), 12, txt);
  }

  const tooltip = createTooltip(doc, containerEl);
  const hoverLayer = createHoverLayer(doc, svg);
  const marks = [];
  const valTipLbl = block.x_label || cleanLabel(valCol);
  let hasLow = false;

  groupOrder.forEach((grp, gi) => {
    const gItems = byGroup.get(grp);
    const stats = computeStats(gItems.map((p) => p.val));
    const cy = padT + gi * effLaneH + effLaneH / 2;
    const color = resolveSeriesColor(grp, gi, colorMap);
    const isLow = checkLowSample && stats.n < minSample;
    if (isLow) hasLow = true;

    // Horizontal lane baseline
    svg.appendChild(svgEl(doc, 'line', {
      x1: padL, y1: cy, x2: padL + plotW, y2: cy, stroke: C.grid, 'stroke-width': 1, 'stroke-opacity': 0.75,
    }));

    // Left group label
    svg.appendChild(svgTruncText(doc, {
      x: padL - 10, y: cy + 4, 'text-anchor': 'end', class: 'fv-label-text',
    }, grp, leftMeta.fit));

    // Whisker min-max hairline
    if (stats.max > stats.min) {
      svg.appendChild(svgEl(doc, 'line', {
        x1: clamp(xScale(stats.min), padL, padL + plotW),
        y1: cy,
        x2: clamp(xScale(stats.max), padL, padL + plotW),
        y2: cy,
        stroke: color, 'stroke-opacity': isLow ? 0.22 : 0.35, 'stroke-width': 1.5, 'pointer-events': 'none',
      }));
    }

    // IQR box (P25-P75)
    if (stats.n >= 2 && stats.q75 > stats.q25) {
      const bx0 = clamp(xScale(stats.q25), padL, padL + plotW);
      const bx1 = clamp(xScale(stats.q75), padL, padL + plotW);
      const box = svgEl(doc, 'rect', {
        x: bx0, y: cy - 10, width: Math.max(2, bx1 - bx0), height: 20, rx: 3,
        fill: color, 'fill-opacity': 0.16, stroke: color, 'stroke-opacity': 0.55, 'stroke-width': 1,
      });
      if (isLow) applyLowSample(box, true);
      const grpDealIds = collectDealIds(gItems.map((p) => p.row), block, ds);
      const boxLines = [
        grp,
        `Median: ${formatMeasure(stats.med, valFmt)}`,
        `IQR: ${formatMeasure(stats.q25, valFmt)} \u2013 ${formatMeasure(stats.q75, valFmt)}`,
        `Range: ${formatMeasure(stats.min, valFmt)} \u2013 ${formatMeasure(stats.max, valFmt)}`,
        `n=${formatMeasure(stats.n, 'count')}`,
      ];
      if (isLow) boxLines.push(`Low sample (n < ${minSample})`);
      const rawGrp = groupCol && gItems.every((p) => p.rawGrp != null) ? gItems[0].rawGrp : null;
      const synRow = buildSyntheticRow(grpDealIds, block, ds, groupCol && rawGrp != null ? { [groupCol]: rawGrp } : null);
      attachMarkInteractions(box, {
        doc, tooltip, lines: boxLines,
        label: `${grp}: median ${formatMeasure(stats.med, valFmt)} (n=${stats.n})`,
        allMarks: marks, block, row: synRow, ctx, ds,
        cfValue: undefined,
      });
      svg.insertBefore(box, hoverLayer.el);
    }

    // Crisp vertical median tick
    const mx = clamp(xScale(stats.med), padL, padL + plotW);
    svg.insertBefore(svgEl(doc, 'line', {
      x1: mx, y1: cy - 12, x2: mx, y2: cy + 12,
      stroke: color, 'stroke-width': 2.5, 'stroke-linecap': 'round', 'pointer-events': 'none',
    }), hoverLayer.el);

    // Individual deterministically-jittered observation dots
    const dotR = gItems.length > 80 ? 3.2 : (gItems.length > 30 ? 3.8 : 4.4);
    const maxJitter = Math.min(11, effLaneH * 0.28);
    gItems.forEach((p, idx) => {
      const cx = clamp(Math.round(xScale(p.val) * 10) / 10, padL, padL + plotW);
      const jitter = gItems.length === 1 ? 0 : ((((idx * 0.61803398875 + gi * 0.317) % 1) - 0.5) * 2 * maxJitter);
      const py = clamp(Math.round((cy + jitter) * 10) / 10, padT + dotR, padT + plotH - dotR);

      const dot = svgEl(doc, 'circle', {
        cx, cy: py, r: dotR, fill: color, 'fill-opacity': isLow ? 0.45 : 0.72, stroke: C.surf, 'stroke-width': 1,
      });
      if (isLow) applyLowSample(dot, true);

      const title = labelCol && p.row?.[labelCol] != null && String(p.row[labelCol]).trim() !== ''
        ? String(p.row[labelCol])
        : (p.row?.dealname ? String(p.row.dealname) : grp);
      const lines = [title, `${valTipLbl}: ${formatMeasure(p.val, valFmt)}`];
      if (groupCol) lines.push(`${cleanLabel(groupCol)}: ${grp}`);
      appendTooltipCols(lines, p.row, block, ds, [valCol, groupCol, labelCol]);

      attachMarkInteractions(dot, {
        doc, tooltip, lines,
        label: `${title}: ${formatMeasure(p.val, valFmt)}`,
        allMarks: marks, block, row: p.row, ctx, ds,
        cfValue: undefined,
        onHover: (_n, entering) => (entering
          ? hoverLayer.crosshair(cx, py, padL, padT, plotW, plotH, Math.max(dotR, 4.8), color, false)
          : hoverLayer.clear()),
      });
      svg.insertBefore(dot, hoverLayer.el);
    });

    // Right-aligned median + count readout
    const rightTxt = truncateLabel(`${formatAxis(stats.med, valFmt)} \u00b7 n=${stats.n}`, 15);
    svg.appendChild(svgEl(doc, 'text', {
      x: w - 6, y: cy + 4, 'text-anchor': 'end', class: 'fv-axis-text', style: 'font-variant-numeric:tabular-nums',
    }, rightTxt));
  });

  containerEl.appendChild(svg);
  if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
}

export function distribution(containerEl, specOrBlock, ctxOrRows) {
  const hiddenGroups = new Set();

  const render = () => {
    const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
    if (rows.length === 0) return void renderEmptyState(doc, containerEl);

    const valCol = block.value_col || 'value';
    const rawGroupCol = block.group_col || null;
    const groupCol = typeof rawGroupCol === 'string' && rawGroupCol.startsWith('$control.')
      ? resolveControlRef(rawGroupCol, ctx.localControls, ctx.controlState).field
      : rawGroupCol;
    const valFmt = resolveFormat(block, valCol, ds, 'value_col');

    const items = [];
    for (const r of rows) {
      const val = toFinite(r?.[valCol]);
      if (val === null) continue;
      const rawGrp = groupCol ? r?.[groupCol] : undefined;
      const grp = groupCol ? String(rawGrp ?? 'Unavailable') : '_all';
      items.push({ row: r, val, grp, rawGrp });
    }

    if (items.length === 0) return void renderUnavailableState(doc, containerEl);

    const rawMode = String(block.mode || 'auto').toLowerCase();
    const useStrip = rawMode === 'strip' || (rawMode !== 'histogram' && Boolean(groupCol));

    if (useStrip) {
      renderGroupedStrip(doc, containerEl, block, ctx, ds, items, groupCol, valCol, valFmt);
    } else {
      renderHistogram(doc, containerEl, block, ctx, ds, items, groupCol, valCol, valFmt, hiddenGroups, render);
    }
  };

  render();
}
