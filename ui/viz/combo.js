// Combo dual-axis primitive: bars (bar_y left axis) + line (line_y right axis) + y2_label + full-column scrub.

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
  resolveSeriesColor,
  svgEl,
  svgTruncText,
  triggerMarkAction,
  xLabelMeta,
} from './dom.js';
import { prepChart } from './controls.js';
import { inferFormat, toFinite } from './format.js';

export function combo(containerEl, specOrBlock, ctxOrRows) {
  const hiddenSeries = new Set();

  const render = () => {
    const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
    if (rows.length === 0) return void renderEmptyState(doc, containerEl);

    const xCol = block.x || 'x';
    const barCol = block.bar_y || 'bar_y';
    const lineCol = block.line_y || 'line_y';
    const colorMap = block.color_map || null;
    const barColor = resolveSeriesColor(barCol, 0, colorMap);
    const lineColor = resolveSeriesColor(lineCol, 1, colorMap);
    const barFmt = block._fieldFormats?.bar_y || inferFormat(barCol, ds?.colMap?.get(barCol));
    const lineFmt = block._fieldFormats?.line_y || inferFormat(lineCol, ds?.colMap?.get(lineCol));
    const countCol = resolveCountCol(block, ds);
    const minSample = getMinSample(block);

    const barVals = rows.map((r) => toFinite(r?.[barCol])).filter((v) => v !== null);
    const lineVals = rows.map((r) => toFinite(r?.[lineCol])).filter((v) => v !== null);
    if (barVals.length === 0 && lineVals.length === 0) return void renderUnavailableState(doc, containerEl);

    renderLegend(doc, containerEl, [
      { key: 'bar', label: barCol, color: barColor },
      { key: 'line', label: lineCol, color: lineColor },
    ], { position: 'top', ariaLabel: 'Combo series', hiddenSet: hiddenSeries, onRender: render });

    const showBar = !hiddenSeries.has('bar');
    const showLine = !hiddenSeries.has('line');
    const [bMin, bMax] = niceDomain(barVals, true);
    const [lMin, lMax] = niceDomain(lineVals, true);
    const bTicks = niceTicks(bMin, bMax, 4);

    const w = 620;
    const h = 280 + (block.x_label ? 14 : 0);
    const padL = block.y_label ? 78 : 66;
    const padR = block.y2_label ? 76 : 60;
    const padT = 22;
    const padB = 46 + (block.x_label ? 14 : 0);
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    const yLeft = linearScale(bMin, bMax, padT + plotH, padT);
    const yRight = linearScale(lMin, lMax, padT + plotH, padT);
    const zeroBarY = yLeft(0);

    const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${barCol} and ${lineCol} by ${xCol}`);
    if (barVals.length > 0 && showBar) drawYGrid(doc, svg, bTicks, yLeft, padL, plotW, barFmt);
    if (lineVals.length > 0 && showLine) {
      for (const tv of niceTicks(lMin, lMax, 4, lineFmt)) {
        const py = yRight(tv);
        svg.appendChild(svgEl(doc, 'text', { x: padL + plotW + 8, y: py + 4, class: 'fv-axis-text' }, formatAxis(tv, lineFmt)));
      }
    }
    drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h, false, w);

    const tooltip = createTooltip(doc, containerEl);
    const hoverLayer = createHoverLayer(doc, svg);
    const marks = [];
    let hasLow = false;
    const band = plotW / rows.length;
    const barW = clamp(band * 0.52, 10, 48);
    const xl = xLabelMeta(rows.length, plotW, 12);
    const linePts = [];

    rows.forEach((row, i) => {
      const xc = String(row?.[xCol] ?? '');
      const cx = padL + i * band + band / 2;
      const px = Math.round(cx);
      const bx = cx - barW / 2;
      const bv = toFinite(row?.[barCol]);
      const lv = toFinite(row?.[lineCol]);
      const bDisp = formatMeasure(row?.[barCol], barFmt);
      const lDisp = formatMeasure(row?.[lineCol], lineFmt);
      const lines = [xc, `${barCol}: ${bDisp}`, `${lineCol}: ${lDisp}`];
      appendTooltipCols(lines, row, block, ds, [xCol, barCol, lineCol]);
      const ariaLabel = `${xc}: ${bDisp}, ${lDisp}`;
      const cfValue = row?.[block.cross_filter?.field || xCol];
      const lpy = showLine && lv !== null ? clamp(Math.round(yRight(lv)), padT, padT + plotH) : null;

      let barRect = null;
      let dotNode = null;
      const hlCol = () => {
        barRect?.classList.add('is-hovered');
        dotNode?.classList.add('is-hovered');
        const hlPts = lpy !== null ? [{ x: px, y: lpy, r: 4.5, fill: lineColor }] : [];
        hoverLayer.multiCrosshair(px, padT, plotH, hlPts);
      };
      const unhlCol = () => {
        barRect?.classList.remove('is-hovered');
        dotNode?.classList.remove('is-hovered');
        hoverLayer.clear();
      };

      if ((showBar && bv !== null) || lpy !== null) {
        const x0 = Math.round(padL + i * band);
        const x1 = Math.round(padL + (i + 1) * band);
        const strip = svgEl(doc, 'polygon', {
          class: 'fv-scrub-strip',
          points: `${x0},${padT} ${x1},${padT} ${x1},${padT + plotH} ${x0},${padT + plotH}`,
          fill: 'transparent',
          'data-col-idx': i,
        });
        strip.addEventListener('mouseenter', () => {
          svg.classList.add('has-hover');
          hlCol();
          tooltip.show(barRect || dotNode || strip, lines, { preferSide: true });
        });
        strip.addEventListener('mouseleave', () => {
          svg.classList.remove('has-hover');
          unhlCol();
          tooltip.hide();
        });
        strip.addEventListener('click', () => triggerMarkAction(block, row, ctx, ds, cfValue));
        svg.insertBefore(strip, hoverLayer.el);
      }

      if (showBar && bv !== null) {
        const yA = clamp(yLeft(bv), padT, padT + plotH);
        const yB = clamp(zeroBarY, padT, padT + plotH);
        const y0 = Math.min(yA, yB);
        const bh = Math.min(padT + plotH - y0, Math.max(2, Math.abs(yB - yA)));
        barRect = svgEl(doc, 'rect', { x: bx, y: y0, width: barW, height: bh, rx: 2, fill: barColor, 'fill-opacity': 0.85 });
        if (isRowLowSample(row, block, ds, countCol)) { hasLow = true; applyLowSample(barRect, true); }
        attachMarkInteractions(barRect, {
          doc, tooltip, tooltipOpts: { preferSide: true }, lines, label: ariaLabel, allMarks: marks, block, row, ctx, ds, cfValue,
          onHover: (_n, entering) => (entering ? hlCol() : unhlCol()),
        });
        svg.insertBefore(barRect, hoverLayer.el);
      }
      if (lpy !== null) {
        linePts.push({ px, py: lpy, row, bv: showBar ? bv : null, lines, ariaLabel, cfValue, hlCol, unhlCol, setDot: (d) => { dotNode = d; } });
      }
      if (xl.show(i)) svg.appendChild(svgTruncText(doc, { x: cx, y: padT + plotH + 18, 'text-anchor': 'middle', class: 'fv-axis-text' }, xc, xl.chars));
    });

    if (linePts.length > 0) {
      svg.insertBefore(svgEl(doc, 'path', { d: 'M' + linePts.map((p) => `${p.px},${p.py}`).join('L'), fill: 'none', stroke: lineColor, 'stroke-width': 2.2, 'pointer-events': 'none' }), hoverLayer.el);
      for (const p of linePts) {
        const dot = svgEl(doc, 'circle', {
          cx: p.px, cy: p.py, r: p.bv === null ? 4.5 : 3.5, fill: lineColor, stroke: C.surf, 'stroke-width': 1.2,
          ...(p.bv !== null ? { 'pointer-events': 'none' } : {}),
        });
        p.setDot(dot);
        if (p.bv === null) {
          attachMarkInteractions(dot, {
            doc, tooltip, tooltipOpts: { preferSide: true }, lines: p.lines, label: p.ariaLabel, allMarks: marks, block, row: p.row, ctx, ds, cfValue: p.cfValue,
            onHover: (_n, entering) => (entering ? p.hlCol() : p.unhlCol()),
          });
        }
        svg.insertBefore(dot, hoverLayer.el);
      }
    }

    containerEl.appendChild(svg);
    if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
  };

  render();
}
