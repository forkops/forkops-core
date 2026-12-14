// Line & Area primitives: multi-series, dashed benchmark_col, reference_line, null gaps, full-column scrub.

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
  drawPill,
  drawYGrid,
  extractDealIds,
  formatAxis,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  linearScale,
  makeSvg,
  niceDomain,
  niceTicks,
  renderEmptyState,
  renderLegend,
  renderUnavailableState,
  resolveCountCol,
  resolveFormat,
  resolveSeriesColor,
  svgEl,
  svgTruncText,
  svgValLabel,
  truncateLabel,
  xLabelMeta,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';

function segCurve(pts, mode) {
  let d = pts[0].px + ',' + pts[0].py;
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1], b = pts[i], mx = (a.px + b.px) >> 1;
    d += mode === 'stepped' ? 'H' + b.px + 'V' + b.py : mode === 'smooth' ? 'C' + mx + ',' + a.py + ' ' + mx + ',' + b.py + ' ' + b.px + ',' + b.py : 'L' + b.px + ',' + b.py;
  }
  return d;
}

function buildSegmentedPaths(pts, baseY, mode = 'default') {
  let lineD = '', areaD = '', seg = [];
  const flush = () => {
    if (!seg.length) return;
    const fwd = segCurve(seg, mode);
    lineD += 'M' + fwd;
    if (baseY !== undefined) {
      areaD += baseY === 'per_point'
        ? 'M' + fwd + 'L' + segCurve([...seg].reverse().map(p => ({ px: p.px, py: p.basePy })), mode) + 'Z'
        : 'M' + seg[0].px + ',' + baseY + 'L' + fwd + 'L' + seg.at(-1).px + ',' + baseY + 'Z';
    }
    seg = [];
  };
  for (const p of pts) p.py === null ? flush() : seg.push(p);
  flush();
  return { lineD, areaD };
}

function renderTimeSeries(containerEl, specOrBlock, ctxOrRows, isArea) {
  const hiddenSeries = new Set();

  const render = () => {
    const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
    if (rows.length === 0) return void renderEmptyState(doc, containerEl);

    const xCol = block.x || 'x';
    const yCol = block.y || 'y';
    const seriesCol = block.series || null;
    const benchCol = block.benchmark_col || null;
    const colorMap = block.color_map || null;
    const refSpec = block.reference_line && typeof block.reference_line === 'object' ? block.reference_line : null;
    const refVal = refSpec ? toFinite(refSpec.value) : null;
    const valFmt = resolveFormat(block, yCol, ds, 'y');
    const benchFmt = benchCol ? (block._fieldFormats?.benchmark_col || valFmt) : valFmt;
    const countCol = resolveCountCol(block, ds);
    const minSample = getMinSample(block);

    const xCats = [...new Set(rows.map((r) => String(r?.[xCol] ?? '')))];
    const seriesNames = seriesCol ? [...new Set(rows.map((r) => String(r?.[seriesCol] ?? 'Series')))] : [yCol];
    const bySeriesX = new Map();
    const benchByX = new Map();
    const vals = [];

    for (const r of rows) {
      const xv = String(r?.[xCol] ?? '');
      const sv = seriesCol ? String(r?.[seriesCol] ?? 'Series') : yCol;
      bySeriesX.set(`${sv}\0${xv}`, r);
      const yn = toFinite(r?.[yCol]);
      if (yn !== null) vals.push(yn);
      if (benchCol && r?.[benchCol] !== undefined) {
        const bn = toFinite(r[benchCol]);
        if (bn !== null) {
          vals.push(bn);
          benchByX.set(xv, bn);
        }
      }
    }

    if (vals.length === 0) return void renderUnavailableState(doc, containerEl);
    if (refVal !== null) vals.push(refVal);

    const seriesColor = new Map(seriesNames.map((s, i) => [s, resolveSeriesColor(s, i, colorMap)]));
    const hasBench = Boolean(benchCol && benchByX.size > 0);
    const showBench = hasBench && !hiddenSeries.has(`__bench:${benchCol}`);
    const legendItems = seriesNames.map((s) => ({ key: s, label: s, color: seriesColor.get(s) }));
    if (hasBench) legendItems.push({ key: `__bench:${benchCol}`, label: benchCol, color: C.muted });
    if (legendItems.length > 1) {
      renderLegend(doc, containerEl, legendItems, { position: 'top', hiddenSet: hiddenSeries, onRender: render });
    }

    const curveMode = block.variant === 'stepped' || block.variant === 'smooth' ? block.variant : 'default';
    const stackAreaMode = isArea && seriesCol && (block.variant === 'stacked' || block.variant === 'stacked_100') ? block.variant : null;
    const visibleSeries = seriesNames.filter(sn => !hiddenSeries.has(sn));
    const useStack = Boolean(stackAreaMode && visibleSeries.length > 1);
    const stackTotals = new Map();
    if (useStack) for (const xc of xCats) stackTotals.set(xc, visibleSeries.reduce((s, sn) => s + Math.max(0, toFinite(bySeriesX.get(`${sn}\0${xc}`)?.[yCol]) || 0), 0));
    const [dMin, dMax] = niceDomain(stackAreaMode === 'stacked_100' ? [0, 100] : (useStack ? [...vals, ...stackTotals.values()] : vals), true);
    const ticks = niceTicks(dMin, dMax, 4);

    const w = 620, h = 270 + (block.x_label ? 14 : 0), padL = block.y_label ? 78 : 66, padR = 24, padT = 20, padB = 42 + (block.x_label ? 14 : 0);
    const plotW = w - padL - padR, plotH = h - padT - padB;
    const yScale = linearScale(dMin, dMax, padT + plotH, padT);
    const yCl = v => clamp(Math.round(yScale(v)), padT, padT + plotH);
    const xPos = idx => xCats.length <= 1 ? padL + plotW / 2 : padL + (idx / (xCats.length - 1)) * plotW;

    const svg = makeSvg(doc, '0 0 ' + w + ' ' + h, block.title || yCol + ' over ' + xCol);
    drawYGrid(doc, svg, ticks, yScale, padL, plotW, stackAreaMode === 'stacked_100' ? 'pct' : valFmt);
    drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h);

    const xl = xLabelMeta(xCats.length, plotW, 11);
    xCats.forEach((xc, idx) => {
      if (!xl.show(idx)) return;
      const anchor = xCats.length <= 1 ? 'middle' : (idx === 0 ? 'start' : (idx === xCats.length - 1 ? 'end' : 'middle'));
      svg.appendChild(svgTruncText(doc, { x: xPos(idx), y: padT + plotH + 18, 'text-anchor': anchor, class: 'fv-axis-text' }, xc, xl.chars));
    });

    if (showBench) {
      const { lineD } = buildSegmentedPaths(xCats.map((xc, idx) => { const bv = benchByX.get(xc); return { px: Math.round(xPos(idx)), py: bv !== undefined ? Math.round(yScale(bv)) : null }; }));
      if (lineD) svg.appendChild(svgEl(doc, 'path', { d: lineD, fill: 'none', stroke: C.muted, 'stroke-width': 1.5, 'stroke-dasharray': '4 3', 'pointer-events': 'none' }));
    }

    const tooltip = createTooltip(doc, containerEl);
    const hoverLayer = createHoverLayer(doc, svg);
    const add = (tag, a, t) => svg.insertBefore(svgEl(doc, tag, a, t), hoverLayer.el);
    const marks = [];
    let hasLow = false;
    const zeroY = yCl(0), dotR = xCats.length > 35 ? 2.5 : 4;

    const buckets = xCats.map((xc, idx) => {
      const bv = showBench && benchByX.has(xc) ? benchByX.get(xc) : null;
      return { idx, xc, px: Math.round(xPos(idx)), pts: [], benchVal: bv, benchPy: bv !== null ? yCl(bv) : null };
    });

    const stackAcc = new Map();
    visibleSeries.forEach((sn) => {
      const color = seriesColor.get(sn);
      const pts = xCats.map((xc, idx) => {
        const row = bySeriesX.get(`${sn}\0${xc}`) || null, yn = row ? toFinite(row[yCol]) : null;
        let plotVal = yn, basePy = zeroY;
        if (useStack && yn !== null) {
          const prev = stackAcc.get(xc) || 0, tot = stackTotals.get(xc) || 0;
          const next = prev + (stackAreaMode === 'stacked_100' ? (tot > 0 ? (Math.max(0, yn) / tot) * 100 : 0) : Math.max(0, yn));
          stackAcc.set(xc, next);
          basePy = yCl(prev);
          plotVal = next;
        }
        const py = plotVal !== null ? yCl(plotVal) : null;
        const pt = { sn, color, xc, row, yn, px: Math.round(xPos(idx)), py, basePy, dot: null };
        if (py !== null && row) buckets[idx].pts.push(pt);
        return pt;
      });
      const { lineD, areaD } = buildSegmentedPaths(pts, isArea ? (useStack ? 'per_point' : zeroY) : undefined, curveMode);
      if (isArea && areaD) add('path', { d: areaD, fill: color, 'fill-opacity': useStack ? 0.24 : 0.14, 'pointer-events': 'none' });
      if (lineD) add('path', { d: lineD, fill: 'none', stroke: color, 'stroke-width': 2, 'pointer-events': 'none' });
    });

    if (refVal !== null) {
      const ry = yCl(refVal);
      add('line', { x1: padL, y1: ry, x2: padL + plotW, y2: ry, class: 'fv-ref-line', 'data-reference-line': 'true' });
      const rawLbl = typeof refSpec.label === 'string' ? refSpec.label.trim() : '', fmtRef = formatAxis(refVal, valFmt);
      const refText = truncateLabel(rawLbl ? (/\d/.test(rawLbl) ? rawLbl : `${rawLbl} ${fmtRef}`) : fmtRef, 24);
      const half = Math.max(22, (refText.length * 6.1 + 10) / 2);
      const pillGrp = add('g', { 'data-reference-pill': 'true', 'pointer-events': 'none' });
      drawPill(doc, pillGrp, clamp(padL + plotW - half - 2, padL + half, padL + plotW - half), clamp(ry, padT + 10, padT + plotH - 10), refText);
    }

    // Full-column scrub strips (behind dots) + unified multi-series hover/click
    buckets.forEach((b, idx) => {
      if (!b.pts.length && b.benchVal === null) return;
      const x0 = idx === 0 ? padL : Math.round((xPos(idx - 1) + xPos(idx)) / 2);
      const x1 = idx === xCats.length - 1 ? padL + plotW : Math.round((xPos(idx) + xPos(idx + 1)) / 2);
      const colLines = [b.xc, ...b.pts.map(p => `${p.sn}: ${formatMeasure(p.row[yCol], valFmt)}`)];
      if (b.benchVal !== null) colLines.push(`${benchCol}: ${formatMeasure(b.benchVal, benchFmt)}`);
      const seenExtra = new Set(colLines);
      for (const p of b.pts) {
        const extra = [];
        appendTooltipCols(extra, p.row, block, ds, [xCol, yCol, seriesCol, benchCol]);
        for (const ln of extra) if (!seenExtra.has(ln)) { seenExtra.add(ln); colLines.push(ln); }
      }
      b.colLines = colLines;
      b.highlightCol = () => {
        for (const p of b.pts) p.dot?.classList.add('is-hovered');
        const hlPts = b.pts.map(p => ({ x: b.px, y: p.py, r: Math.max(dotR, 4.5), fill: p.color }));
        if (b.benchPy !== null) hlPts.push({ x: b.px, y: b.benchPy, r: 3.5, fill: C.muted });
        hoverLayer.multiCrosshair(b.px, padT, plotH, hlPts);
      };
      b.unhighlightCol = () => { for (const p of b.pts) p.dot?.classList.remove('is-hovered'); hoverLayer.clear(); };

      const strip = add('polygon', { class: 'fv-scrub-strip', points: `${x0},${padT} ${x1},${padT} ${x1},${padT + plotH} ${x0},${padT + plotH}`, fill: 'transparent', 'data-col-idx': idx });
      strip.addEventListener('mouseenter', () => { svg.classList.add('has-hover'); b.highlightCol(); tooltip.show(b.pts[0]?.dot || strip, colLines, { preferSide: true }); });
      strip.addEventListener('mouseleave', () => { svg.classList.remove('has-hover'); b.unhighlightCol(); tooltip.hide(); });
      strip.addEventListener('click', () => {
        if (!b.pts.length) return;
        const cfField = block.cross_filter?.field;
        if (cfField && typeof ctx?.onCrossFilterChange === 'function') {
          const cfRow = b.pts.find(p => p.row && Object.hasOwn(p.row, cfField) && p.row[cfField] != null)?.row;
          if (cfRow) return void ctx.onCrossFilterChange({ field: cfField, value: cfRow[cfField], blockId: block.id });
        }
        const ids = [...new Set(b.pts.flatMap(p => extractDealIds(p.row, block, ds)))];
        if (ids.length && typeof ctx?.onOpenDeals === 'function') ctx.onOpenDeals(ids, block.title || 'Source Deals');
      });
    });

    // Interactive focusable dots on top of scrub strips
    for (const b of buckets) {
      for (const p of b.pts) {
        const dot = add('circle', { cx: p.px, cy: p.py, r: dotR, fill: p.color, stroke: C.surf, 'stroke-width': 1.5 });
        p.dot = dot;
        if (isRowLowSample(p.row, block, ds, countCol)) { hasLow = true; applyLowSample(dot, true); }
        const disp = formatMeasure(p.row[yCol], valFmt);
        attachMarkInteractions(dot, {
          doc, tooltip, tooltipOpts: { preferSide: true }, lines: b.colLines, label: `${p.xc} ${p.sn}: ${disp}`, allMarks: marks, block, row: p.row, ctx, ds,
          cfValue: p.row[block.cross_filter?.field || xCol],
          onHover: (_n, entering) => (entering ? b.highlightCol() : b.unhighlightCol()),
        });
        if (block.show_values === true && (xCats.length <= 14 || xl.show(b.idx))) {
          const anchor = xCats.length <= 1 ? 'middle' : (b.idx === 0 ? 'start' : (b.idx === xCats.length - 1 ? 'end' : 'middle'));
          svg.insertBefore(svgValLabel(doc, p.px, Math.max(12, p.py - 8), block.number_format !== 'exact' && /money/i.test(valFmt) ? formatAxis(p.yn, valFmt) : disp, { 'text-anchor': anchor, class: 'fv-axis-text fv-bar-val' }), hoverLayer.el);
        }
      }
    }

    containerEl.appendChild(svg);
    if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
  };

  render();
}

export function line(containerEl, specOrBlock, ctxOrRows) {
  return renderTimeSeries(containerEl, specOrBlock, ctxOrRows, false);
}

export function area(containerEl, specOrBlock, ctxOrRows) {
  return renderTimeSeries(containerEl, specOrBlock, ctxOrRows, true);
}
