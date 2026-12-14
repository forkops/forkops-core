// Bar primitive: vertical & horizontal, grouped, stacked, 100%-stacked, limit + Other rollup,
// per-row target_col bullet markers, labeled global target pill, and stacked total labels.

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
  extractDealIds,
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
  renderLegend,
  renderUnavailableState,
  resolveCountCol,
  resolveFormat,
  resolveSeriesColor,
  sortBy,
  svgEl,
  svgTruncText,
  svgValLabel,
  truncateLabel,
  xLabelMeta,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';

function isColNumeric(col, ds, rows) {
  const t = String(ds?.colMap?.get(col) || '').toLowerCase();
  if (/int|num|double|real|float/.test(t)) return true;
  if (/text|char|bool|date|time/.test(t)) return false;
  return rows.some((r) => typeof r?.[col] === 'number');
}

function resolveAxes(block, ds, rows) {
  const x = block.x || 'x';
  const y = block.y || 'y';
  const xNum = isColNumeric(x, ds, rows);
  const yNum = isColNumeric(y, ds, rows);

  const v = block.variant;
  const hVar = v === 'horizontal' || v === 'ranked' || v === 'bullet';
  let horizontal = hVar ? true : (v === 'vertical' ? false : block.orientation === 'horizontal');
  if (!block.orientation && !hVar && v !== 'vertical' && xNum && !yNum) horizontal = true;

  if (horizontal) {
    if (!xNum && yNum) return { horizontal: true, catCol: x, valCol: y, valKey: 'y' };
    return { horizontal: true, catCol: y, valCol: x, valKey: 'x' };
  }
  if (xNum && !yNum) return { horizontal: false, catCol: y, valCol: x, valKey: 'x' };
  return { horizontal: false, catCol: x, valCol: y, valKey: 'y' };
}

function applyLimitRollup(rows, catCol, valCol, seriesCol, limit, block, ds) {
  if (!limit || limit < 1 || rows.length <= limit || seriesCol) return rows;
  const sorted = [...rows].sort((a, b) => (toFinite(b?.[valCol]) ?? -Infinity) - (toFinite(a?.[valCol]) ?? -Infinity));
  const head = sorted.slice(0, limit), tail = sorted.slice(limit);
  if (!tail.length) return head;
  const sumCol = col => tail.some(r => toFinite(r?.[col]) !== null) ? tail.reduce((s, r) => s + (toFinite(r?.[col]) ?? 0), 0) : null;
  const other = { [catCol]: 'Other', [valCol]: sumCol(valCol) };
  if (block.target_col) { const tv = sumCol(block.target_col); if (tv !== null) other[block.target_col] = tv; }
  Object.defineProperty(other, '__isOtherRollup', { value: true });
  const dealCol = block.deal_ids_col || block.deal_id_col || ds?.lineage_col;
  if (dealCol) other[dealCol] = tail.flatMap(r => extractDealIds(r, block, ds));
  return [...head, other];
}

export function bar(containerEl, specOrBlock, ctxOrRows) {
  const hiddenSeries = new Set();

  const render = () => {
    const { doc, block, ctx, ds, rows: rows0 } = prepChart(containerEl, specOrBlock, ctxOrRows);
    if (rows0.length === 0) return void renderEmptyState(doc, containerEl);

    const { horizontal, catCol, valCol, valKey } = resolveAxes(block, ds, rows0);
    const seriesCol = block.series || null;
    const targetCol = block.target_col || null;
    const colorMap = block.color_map || null;
    const stackMode = block.variant === 'stacked_100' ? 'percent'
      : block.variant === 'stacked' ? 'stack'
      : block.variant === 'grouped' ? null
      : (block.stack === '100%' || block.stack === 'percent' ? 'percent' : (block.stack ? 'stack' : null));
    const valFmt = resolveFormat(block, valCol, ds, valKey);
    const targetFmt = targetCol ? (block._fieldFormats?.target_col || valFmt) : valFmt;
    const countCol = resolveCountCol(block, ds);
    const minSample = getMinSample(block);

    const rows = applyLimitRollup(rows0, catCol, valCol, seriesCol, block.limit, block, ds);
    const categories = [...new Set(rows.map((r) => String(r?.[catCol] ?? 'Unavailable')))];
    const allSeries = seriesCol ? [...new Set(rows.map((r) => String(r?.[seriesCol] ?? 'Series')))] : ['_single'];
    const seriesList = seriesCol && hiddenSeries.size > 0
      ? allSeries.filter((s) => !hiddenSeries.has(s))
      : allSeries;
    const seriesColor = new Map(allSeries.map((s, i) => [s, resolveSeriesColor(s, i, colorMap)]));

    const cellMap = new Map();
    for (const r of rows) cellMap.set(String(r?.[catCol] ?? 'Unavailable') + '\0' + (seriesCol ? String(r?.[seriesCol] ?? 'Series') : '_single'), r);

    const totalsByCat = new Map();
    for (const c of categories) {
      let pos = 0, neg = 0, absSum = 0, hasFinite = false;
      for (const s of seriesList) {
        const v = toFinite(cellMap.get(c + '\0' + s)?.[valCol]);
        if (v !== null) { hasFinite = true; if (v >= 0) pos += v; else neg += v; absSum += Math.abs(v); }
      }
      totalsByCat.set(c, { pos, neg, absSum, hasFinite });
    }

    const effSort = block.sort || (block.variant === 'ranked' ? 'value_desc' : null);
    if (effSort && effSort !== 'none') {
      const otherCats = new Set(rows.filter((r) => r?.__isOtherRollup).map((r) => String(r?.[catCol] ?? 'Unavailable')));
      const sortedCats = sortBy(categories, effSort, c => c, c => { const t = totalsByCat.get(c); return t?.hasFinite ? t.pos + t.neg : null; }, c => otherCats.has(c));
      categories.splice(0, categories.length, ...sortedCats);
    }

    if (!rows.some((r) => toFinite(r?.[valCol]) !== null)) {
      renderUnavailableState(doc, containerEl);
      return;
    }

    const allVals = [];
    if (stackMode === 'percent') {
      allVals.push(0, 100);
    } else if (stackMode === 'stack') {
      for (const t of totalsByCat.values()) if (t.hasFinite) allVals.push(t.pos, t.neg);
    } else {
      for (const r of rows) {
        const s = seriesCol ? String(r?.[seriesCol] ?? 'Series') : '_single';
        if (seriesCol && hiddenSeries.has(s)) continue;
        const v = toFinite(r?.[valCol]);
        if (v !== null) allVals.push(v);
      }
    }
    const targetVal = toFinite(block.target);
    if (targetVal !== null && stackMode !== 'percent') allVals.push(targetVal);
    if (targetCol && stackMode !== 'percent') {
      for (const r of rows) {
        const s = seriesCol ? String(r?.[seriesCol] ?? 'Series') : '_single';
        if (seriesCol && hiddenSeries.has(s)) continue;
        const tv = toFinite(r?.[targetCol]);
        if (tv !== null) allVals.push(tv);
      }
    }

    const [dMin, dMax] = niceDomain(allVals, true);
    const ticks = niceTicks(dMin, dMax, 4, stackMode === 'percent' ? null : valFmt);
    const tooltip = createTooltip(doc, containerEl);
    const marks = [];
    let hasLow = false;
    const finalizeBar = (rect, row, cat, ser, dispVal) => {
      if (isRowLowSample(row, block, ds, countCol)) { hasLow = true; applyLowSample(rect, true); }
      const lines = [cat, (seriesCol ? ser : valCol) + ': ' + dispVal];
      if (targetCol && stackMode !== 'percent' && row[targetCol] !== undefined) lines.push(targetCol.replace(/_/g, ' ') + ': ' + formatMeasure(row[targetCol], targetFmt));
      if (countCol && row[countCol] !== undefined) lines.push('n=' + formatMeasure(row[countCol], 'count'));
      appendTooltipCols(lines, row, block, ds, [catCol, valCol, seriesCol, countCol, targetCol]);
      attachMarkInteractions(rect, { doc, tooltip, lines, label: cat + (seriesCol ? ' ' + ser : '') + ': ' + dispVal, allMarks: marks, block, row, ctx, ds, cfValue: row.__isOtherRollup ? undefined : row[block.cross_filter?.field || catCol] });
      svg.appendChild(rect);
    };

    if (seriesCol && allSeries.length > 1) {
      renderLegend(doc, containerEl, allSeries.map((s) => ({ key: s, label: s, color: seriesColor.get(s) })), {
        position: 'top', ariaLabel: `${seriesCol} series`, hiddenSet: hiddenSeries, onRender: render,
      });
    }

    const w = 620;
    const hLeft = horizontal ? measureLeftPad(categories, { min: 88, max: 188, charPx: 6.3, pad: 14 }) : null;
    const padL = horizontal ? hLeft.padL : (block.y_label ? 78 : 66);
    const padR = horizontal ? 86 : 24;
    const padT = horizontal && targetVal !== null && stackMode !== 'percent' ? 28 : 22;
    const padB = (horizontal ? 34 : 52) + (block.x_label ? 14 : 0);
    const h = horizontal ? Math.max(180, padT + padB + categories.length * 36) : (280 + (block.x_label ? 14 : 0));
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${valCol} by ${catCol}`);

    const lo = horizontal ? padL : padT, hi = lo + (horizontal ? plotW : plotH);
    const valScale = horizontal ? linearScale(dMin, dMax, padL, padL + plotW) : linearScale(dMin, dMax, padT + plotH, padT);
    const sc = v => clamp(valScale(v), lo, hi);
    const zeroPx = valScale(0);

    for (const tv of ticks) {
      const p = valScale(tv), lbl = stackMode === 'percent' ? tv + '%' : formatAxis(tv, valFmt);
      svg.appendChild(svgEl(doc, 'line', horizontal ? { x1: p, y1: padT, x2: p, y2: padT + plotH, class: 'fv-grid-line' } : { x1: padL, y1: p, x2: padL + plotW, y2: p, class: 'fv-grid-line' }));
      svg.appendChild(svgEl(doc, 'text', horizontal ? { x: p, y: padT + plotH + 16, 'text-anchor': 'middle', class: 'fv-axis-text' } : { x: padL - 8, y: p + 4, 'text-anchor': 'end', class: 'fv-axis-text' }, lbl));
    }
    drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h, horizontal);

    const band = (horizontal ? plotH : plotW) / categories.length;
    const maxSub = horizontal ? 32 : 64;
    const sub = stackMode ? clamp(band * 0.62, horizontal ? 8 : 10, maxSub) : clamp((band * 0.72) / seriesList.length, horizontal ? 6 : 8, maxSub);
    const grpSpan = stackMode ? sub : sub * seriesList.length;
    const xl = horizontal ? null : xLabelMeta(categories.length, plotW, 13);
    const sv = block.show_values, exact = block.number_format === 'exact';
    const showVertVal = sv !== false && !horizontal && (sv === true ? !stackMode : (!seriesCol && band >= 48));
    const showHorizVal = sv !== false && horizontal && (sv === true ? !stackMode : !seriesCol);
    const targetMarkers = [], valLabels = [];

    if (targetVal !== null && stackMode !== 'percent') {
      const tp = sc(targetVal);
      svg.appendChild(svgEl(doc, 'line', horizontal ? { x1: tp, y1: padT, x2: tp, y2: padT + plotH, class: 'fv-ref-line' } : { x1: padL, y1: tp, x2: padL + plotW, y2: tp, class: 'fv-ref-line' }));
    }

    const oLo = horizontal ? padT : padL, oHi = oLo + (horizontal ? plotH : plotW);
    const queueTargetTick = (tv, spanStart, spanSize) => {
      if (tv === null || stackMode === 'percent') return;
      const tp = sc(tv), a0 = clamp(spanStart - 3, oLo, oHi), a1 = clamp(spanStart + spanSize + 3, oLo, oHi);
      targetMarkers.push(horizontal ? { x1: tp, y1: a0, x2: tp, y2: a1 } : { x1: a0, y1: tp, x2: a1, y2: tp });
    };

    categories.forEach((cat, ci) => {
      const c0 = (horizontal ? padT : padL) + ci * band;
      const grpStart = c0 + (band - grpSpan) / 2;
      if (horizontal || xl.show(ci)) {
        svg.appendChild(svgTruncText(doc, horizontal ? {
          x: padL - 10, y: c0 + band / 2 + 4, 'text-anchor': 'end', class: 'fv-label-text',
        } : {
          x: c0 + band / 2, y: padT + plotH + 18, 'text-anchor': 'middle', class: 'fv-label-text',
        }, cat, horizontal ? hLeft.fit : xl.chars));
      }

      let posAcc = 0, negAcc = 0;
      const tot = totalsByCat.get(cat);
      const absTotal = tot?.absSum ?? 0;

      // Resolve per-category vs per-series target_col values
      const catTargets = [];
      if (targetCol && stackMode !== 'percent') {
        seriesList.forEach((ser, si) => {
          const row = cellMap.get(`${cat}\0${ser}`);
          const tv = row ? toFinite(row[targetCol]) : null;
          if (tv !== null) catTargets.push({ tv, si });
        });
      }
      const uniqueTargets = new Set(catTargets.map((t) => t.tv));
      const sharedCatTarget = catTargets.length > 0 && (stackMode || !seriesCol || uniqueTargets.size === 1)
        ? catTargets[0].tv
        : null;

      if (horizontal && block.variant === 'bullet') {
        svg.appendChild(svgEl(doc, 'rect', {
          x: padL, y: grpStart, width: plotW, height: Math.max(4, grpSpan - 2), rx: 2,
          fill: C.grid, 'data-bullet-track': 'true', 'pointer-events': 'none',
        }));
      }

      seriesList.forEach((ser, si) => {
        const row = cellMap.get(`${cat}\0${ser}`);
        if (!row) return;
        const raw = toFinite(row[valCol]);
        const val = stackMode === 'percent' ? (raw === null || absTotal === 0 ? null : (raw / absTotal) * 100) : raw;
        const o0 = grpStart + (stackMode ? 0 : si * sub);

        let p0 = zeroPx, span = 0;
        if (val !== null) {
          const base = stackMode ? (val >= 0 ? posAcc : negAcc) : 0, next = base + val;
          if (stackMode) { if (val >= 0) posAcc = next; else negAcc = next; }
          const a = stackMode ? sc(base) : clamp(zeroPx, lo, hi), b = sc(next);
          p0 = Math.min(a, b); span = Math.abs(b - a);
        }

        const fill = seriesCol ? seriesColor.get(ser) : resolveSeriesColor(cat, 0, colorMap);
        const barLen = val === null ? 0 : Math.min(hi - p0, Math.max(span, 2)), barThick = Math.max(4, sub - 2);
        const rect = svgEl(doc, 'rect', horizontal ? { x: p0, y: o0, width: barLen, height: barThick, rx: 2, fill } : { x: o0, y: p0, width: barThick, height: barLen, rx: 2, fill });

        const rowTarget = targetCol && stackMode !== 'percent' ? toFinite(row[targetCol]) : null;
        const dispVal = stackMode === 'percent' ? formatMeasure(val, 'pct') : formatMeasure(row[valCol], valFmt);
        const compactVal = val !== null && dispVal.length > (horizontal ? 10 : Math.floor(band / 6.5)) ? (stackMode === 'percent' ? dispVal : formatAxis(row[valCol], valFmt)) : dispVal;
        const labelVal = exact ? dispVal : compactVal;
        if (showHorizVal) {
          const barEnd = val !== null && val < 0 ? zeroPx : p0 + barLen;
          const tickEnd = rowTarget !== null ? sc(rowTarget) : barEnd;
          valLabels.push(svgValLabel(doc, Math.min(w - 6, Math.max(barEnd, tickEnd) + 6), o0 + (seriesCol ? barThick : sub) / 2 + 4, exact ? labelVal : truncateLabel(labelVal, 12), { class: 'fv-axis-text fv-bar-val' }));
        } else if (showVertVal) {
          const topEdge = rowTarget !== null && val !== null && rowTarget > val ? Math.min(p0, sc(rowTarget)) : p0;
          const lblY = val !== null && val < 0 ? Math.min(padT + plotH - 4, p0 + barLen + 11) : Math.max(12, topEdge - 5);
          valLabels.push(svgValLabel(doc, o0 + (seriesCol ? barThick : sub) / 2, lblY, labelVal, { 'text-anchor': 'middle', class: 'fv-axis-text fv-bar-val' }));
        }

        finalizeBar(rect, row, cat, ser, dispVal);
        if (sharedCatTarget === null && rowTarget !== null) {
          queueTargetTick(rowTarget, o0, barThick);
        }
      });

      if (sharedCatTarget !== null) {
        queueTargetTick(sharedCatTarget, grpStart, Math.max(4, grpSpan - 2));
      }

      if (stackMode === 'stack' && tot?.hasFinite && sv !== false) {
        const netTotal = tot.pos + tot.neg, dispTot = formatMeasure(netTotal, valFmt);
        if (!horizontal && (sv === true || band >= 44)) {
          const compactTot = exact ? dispTot : (dispTot.length > Math.floor(band / 6.5) ? formatAxis(netTotal, valFmt) : dispTot);
          const topY = sc(tot.pos), tickTop = sharedCatTarget !== null && sharedCatTarget > tot.pos ? Math.min(topY, sc(sharedCatTarget)) : topY;
          const lblY = tot.pos === 0 && tot.neg < 0 ? Math.min(padT + plotH - 4, sc(tot.neg) + 12) : Math.max(12, tickTop - 5);
          svg.appendChild(svgValLabel(doc, c0 + band / 2, lblY, compactTot, { 'text-anchor': 'middle', class: 'fv-axis-text fv-stack-total', 'data-stack-total': 'true' }));
        } else if (horizontal && (sv === true || band >= 28)) {
          const compactTot = exact ? dispTot : (dispTot.length > 10 ? formatAxis(netTotal, valFmt) : dispTot);
          const barRight = Math.max(zeroPx, sc(tot.pos)), tickRight = sharedCatTarget !== null ? sc(sharedCatTarget) : barRight;
          svg.appendChild(svgValLabel(doc, Math.min(w - 6, Math.max(barRight, tickRight) + 6), c0 + band / 2 + 4, exact ? compactTot : truncateLabel(compactTot, 12), { class: 'fv-axis-text fv-stack-total', 'data-stack-total': 'true' }));
        }
      }
    });

    for (const m of targetMarkers) {
      svg.appendChild(svgEl(doc, 'line', { ...m, class: 'fv-target-halo' }));
      svg.appendChild(svgEl(doc, 'line', { ...m, class: 'fv-target-tick', 'data-target-tick': 'true' }));
    }
    for (const vl of valLabels) svg.appendChild(vl);

    if (targetVal !== null && stackMode !== 'percent') {
      const tp = sc(targetVal), tTxt = 'Target ' + formatAxis(targetVal, valFmt), half = Math.max(22, (tTxt.length * 6.1 + 10) / 2);
      drawPill(doc, svg, horizontal ? clamp(tp, padL + half, w - half - 4) : clamp(padL + plotW - half - 2, padL + half, padL + plotW - half), horizontal ? 12 : clamp(tp, padT + 10, padT + plotH - 10), tTxt, { pillAttrs: { 'data-target-pill': 'true' } });
    }

    containerEl.appendChild(svg);
    if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
  };

  render();
}
