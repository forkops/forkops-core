// Scatter & Bubble primitive: 2D/3D (size_col, color_col, label_col, color_map, tooltip_cols),
// interactive legend toggles, hover crosshairs/spotlight, labeled geometric medians,
// deterministic collision micro-jitter, drag-brush selection, and deal drilldown.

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
  el,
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
  resolveCountCol,
  resolveFormat,
  resolveSeriesColor,
  svgEl,
  triggerMarkAction,
} from './dom.js';
import { prepChart } from './controls.js';
import { inferFormat, toFinite } from './format.js';

const median = (nums) => {
  if (!nums.length) return null;
  const s = [...nums].sort((a, b) => a - b), m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

export function scatter(containerEl, specOrBlock, ctxOrRows) {
  const hiddenGroups = new Set();
  let cleanupBrushEsc = null;

  const render = () => {
    cleanupBrushEsc?.();
    cleanupBrushEsc = null;
    const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);

    const xCol = block.x || 'x';
    const yCol = block.y || 'y';
    const sizeCol = block.size_col || null;
    const colorCol = block.color_col || null;
    const labelCol = block.label_col || null;
    const colorMap = block.color_map || null;
    const xFmt = block._fieldFormats?.x || inferFormat(xCol, ds?.colMap?.get(xCol));
    const yFmt = resolveFormat(block, yCol, ds, 'y');
    const countCol = resolveCountCol(block, ds);
    const minSample = getMinSample(block);

    const pts = [];
    rows.forEach((r, origIdx) => {
      const xv = toFinite(r?.[xCol]);
      const yv = toFinite(r?.[yCol]);
      if (xv === null || yv === null) return;
      const grp = colorCol ? String(r?.[colorCol] ?? 'Other') : '_all';
      pts.push({ row: r, origIdx, xv, yv, grp, sv: sizeCol ? toFinite(r?.[sizeCol]) : null });
    });

    if (pts.length === 0) return void renderEmptyState(doc, containerEl);

    const groups = colorCol ? [...new Set(pts.map((p) => p.grp))] : ['_all'];
    const groupCounts = new Map(groups.map((g) => [g, 0]));
    for (const p of pts) groupCounts.set(p.grp, (groupCounts.get(p.grp) || 0) + 1);
    const groupColor = new Map(groups.map((g, i) => [g, resolveSeriesColor(g, i, colorMap)]));

    // Keep axis domain anchored to full dataset so toggling legend groups never jumps dots.
    const [xMin, xMax] = niceDomain(pts.map((p) => p.xv), false);
    const [yMin, yMax] = niceDomain(pts.map((p) => p.yv), true);
    const xTicks = niceTicks(xMin, xMax, 4, xFmt);
    const yTicks = niceTicks(yMin, yMax, 4);

    const visiblePts = colorCol && hiddenGroups.size > 0
      ? pts.filter((p) => !hiddenGroups.has(p.grp))
      : pts;
    const showMedians = block.show_medians !== false && visiblePts.length >= 2;
    const xMed = showMedians ? median(visiblePts.map((p) => p.xv)) : null;
    const yMed = showMedians ? median(visiblePts.map((p) => p.yv)) : null;

    const sizeVals = pts.map((p) => p.sv).filter((v) => v !== null && v > 0);
    const sMax = sizeVals.length ? Math.max(...sizeVals) : 1;

    const w = 620;
    const h = block.x_label ? 324 : 306;
    const padL = block.y_label ? 80 : 68;
    const padR = 28;
    const padT = 26;
    const padB = block.x_label ? 54 : 42;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const xScale = linearScale(xMin, xMax, padL, padL + plotW);
    const yScale = linearScale(yMin, yMax, padT + plotH, padT);

    if (colorCol && groups.length > 1) {
      renderLegend(doc, containerEl, groups.map((g) => ({
        key: g, label: g, color: groupColor.get(g), count: groupCounts.get(g),
      })), { position: 'top', ariaLabel: `${colorCol} series`, hiddenSet: hiddenGroups, onRender: render });
    }

    const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${yCol} vs ${xCol}`);
    drawYGrid(doc, svg, yTicks, yScale, padL, plotW, yFmt);
    for (const tv of xTicks) {
      const px = xScale(tv);
      const anchor = px <= padL + 16 ? 'start' : (px >= padL + plotW - 16 ? 'end' : 'middle');
      svg.appendChild(svgEl(doc, 'line', { x1: px, y1: padT, x2: px, y2: padT + plotH, class: 'fv-grid-line' }));
      svg.appendChild(svgEl(doc, 'text', { x: px, y: padT + plotH + 18, 'text-anchor': anchor, class: 'fv-axis-text' }, formatAxis(tv, xFmt)));
    }
    drawAxisLabels(doc, svg, block, padL, padT, plotW, plotH, h);

    if (xMed !== null) {
      const mx = clamp(xScale(xMed), padL, padL + plotW), txt = `Med ${formatAxis(xMed, xFmt)}`, half = Math.max(24, (txt.length * 6.1 + 10) / 2);
      svg.appendChild(svgEl(doc, 'line', { x1: mx, y1: padT, x2: mx, y2: padT + plotH, class: 'fv-ref-line', opacity: 0.45 }));
      drawPill(doc, svg, clamp(mx, padL + half, padL + plotW - half), padT - 10, txt);
    }
    if (yMed !== null) {
      const my = clamp(yScale(yMed), padT, padT + plotH), txt = `Med ${formatAxis(yMed, yFmt)}`, half = Math.max(24, (txt.length * 6.1 + 10) / 2);
      svg.appendChild(svgEl(doc, 'line', { x1: padL, y1: my, x2: padL + plotW, y2: my, class: 'fv-ref-line', opacity: 0.45 }));
      drawPill(doc, svg, padL + plotW - half - 2, clamp(my, padT + 12, padT + plotH - 12), txt);
    }

    const tooltip = createTooltip(doc, containerEl);
    const marks = [];
    let hasLow = false;
    const baseR = visiblePts.length > 120 ? 4.5 : (visiblePts.length > 40 ? 5.2 : 6);
    const baseOpacity = visiblePts.length > 60 ? 0.72 : 0.86;
    const prio = (g) => {
      const col = groupColor.get(g), cnt = groupCounts.get(g) || 0;
      return (col === C.bad || col === C.muted ? -1e6 : (col === C.good || col === C.accent ? 1e6 : 0)) - cnt;
    };
    const drawOrder = colorCol && groups.length > 1 ? [...visiblePts].sort((a, b) => prio(a.grp) - prio(b.grp)) : visiblePts;

    // Deterministic collision detection for overplotted identical pixel coords (max +/-2.5px micro-jitter)
    const coordCounts = new Map();
    const baseCoords = drawOrder.map((p) => {
      const bx = clamp(Math.round(xScale(p.xv)), padL, padL + plotW);
      const by = clamp(Math.round(yScale(p.yv)), padT, padT + plotH);
      const key = `${bx},${by}`;
      coordCounts.set(key, (coordCounts.get(key) || 0) + 1);
      return { bx, by, key };
    });
    const coordSeen = new Map();

    const hoverLayer = createHoverLayer(doc, svg);
    const xTipLbl = block.x_label || xCol;
    const yTipLbl = block.y_label || yCol;
    const renderedDots = [];
    let brushBar = null;
    let suppressClick = false;

    const applyBrush = (selected, triggerDeals) => {
      for (const d of renderedDots) d.dot.classList.remove('is-brushed');
      brushBar?.remove?.();
      brushBar = null;
      cleanupBrushEsc?.();
      cleanupBrushEsc = null;
      if (!selected.length) {
        svg.classList.remove('has-brush');
        return;
      }
      svg.classList.add('has-brush');
      const onEsc = (ev) => {
        if (ev.key === 'Escape') applyBrush([], false);
      };
      doc.addEventListener?.('keydown', onEsc);
      cleanupBrushEsc = () => doc.removeEventListener?.('keydown', onEsc);
      const dealIds = [];
      const seenIds = new Set();
      for (const d of selected) {
        d.dot.classList.add('is-brushed');
        for (const id of extractDealIds(d.p.row, block, ds)) {
          if (!seenIds.has(id)) { seenIds.add(id); dealIds.push(id); }
        }
      }
      brushBar = el(doc, 'div', { className: 'fv-brush-bar', attrs: { 'data-brush-count': selected.length } },
        el(doc, 'span', { text: `${selected.length} ${selected.length === 1 ? 'point' : 'points'} selected` }),
        dealIds.length > 0 && typeof ctx.onOpenDeals === 'function' && el(doc, 'button', {
          className: 'fv-btn',
          text: `Inspect deals (${dealIds.length})`,
          on: { click: () => ctx.onOpenDeals(dealIds, `${block.title || 'Selected'} (${selected.length})`) },
        }),
        el(doc, 'button', {
          className: 'fv-btn',
          text: 'Clear selection',
          on: { click: () => applyBrush([], false) },
        }),
      );
      if (svg.nextSibling) containerEl.insertBefore(brushBar, svg.nextSibling);
      else containerEl.appendChild(brushBar);
      if (triggerDeals && dealIds.length > 0 && typeof ctx.onOpenDeals === 'function') {
        ctx.onOpenDeals(dealIds, `${block.title || 'Selected'} (${selected.length})`);
      }
    };

    drawOrder.forEach((p, idx) => {
      const { bx, by, key } = baseCoords[idx];
      let cx = bx;
      let cy = by;
      const totalAtCoord = coordCounts.get(key) || 1;
      if (totalAtCoord > 1) {
        const slot = coordSeen.get(key) || 0;
        coordSeen.set(key, slot + 1);
        const angle = (slot / totalAtCoord) * Math.PI * 2 + (p.origIdx % 7) * 0.21;
        const dist = totalAtCoord === 2 ? 2.2 : 2.5;
        cx = clamp(Math.round((bx + Math.cos(angle) * dist) * 10) / 10, padL, padL + plotW);
        cy = clamp(Math.round((by + Math.sin(angle) * dist) * 10) / 10, padT, padT + plotH);
      }
      const r = sizeCol && p.sv !== null && p.sv > 0
        ? Math.max(5, Math.min(16, Math.round(5 + Math.sqrt(p.sv / sMax) * 11)))
        : baseR;
      const fill = groupColor.get(p.grp) || C.ink;

      const dot = svgEl(doc, 'circle', {
        cx, cy, r, fill, 'fill-opacity': baseOpacity, stroke: C.surf, 'stroke-width': 1.2,
      });
      if (isRowLowSample(p.row, block, ds, countCol)) { hasLow = true; applyLowSample(dot, true); }

      const title = labelCol && p.row?.[labelCol] ? String(p.row[labelCol]) : (p.row?.dealname ? String(p.row.dealname) : `${xTipLbl}: ${p.xv}`);
      const lines = [title, `${xTipLbl}: ${formatMeasure(p.xv, xFmt)}`, `${yTipLbl}: ${formatMeasure(p.yv, yFmt)}`];
      if (colorCol && p.row?.[colorCol] !== undefined) lines.push(`${colorCol.replace(/_/g, ' ')}: ${p.row[colorCol]}`);
      if (sizeCol && p.sv !== null) lines.push(`${sizeCol.replace(/_/g, ' ')}: ${formatMeasure(p.sv, block._fieldFormats?.size_col || inferFormat(sizeCol, ds?.colMap?.get(sizeCol)))}`);
      appendTooltipCols(lines, p.row, block, ds, [xCol, yCol, colorCol, sizeCol, labelCol]);

      attachMarkInteractions(dot, {
        doc, tooltip, lines, label: `${title} (${formatMeasure(p.xv, xFmt)}, ${formatMeasure(p.yv, yFmt)})`,
        allMarks: marks, block, row: p.row, ctx, ds,
        onActivate: () => {
          if (suppressClick) return;
          triggerMarkAction(block, p.row, ctx, ds);
        },
        onEscape: () => {
          applyBrush([], false);
          ctx.onCrossFilterChange?.(null);
        },
        onHover: (_node, entering) => (entering ? hoverLayer.crosshair(cx, cy, padL, padT, plotW, plotH, Math.max(r, 5.5), fill) : hoverLayer.clear()),
      });
      svg.insertBefore(dot, hoverLayer.el);
      renderedDots.push({ dot, p, cx, cy });
    });

    // Drag-brush selection marquee (non-destructive: >=6px drag threshold preserves single-dot clicks)
    const toSvgPt = (e) => {
      const br = svg.getBoundingClientRect?.();
      if (br && br.width > 0 && br.height > 0) {
        return {
          x: clamp(((e.clientX - br.left) / br.width) * w, padL, padL + plotW),
          y: clamp(((e.clientY - br.top) / br.height) * h, padT, padT + plotH),
        };
      }
      return {
        x: clamp(Number(e.clientX) || 0, padL, padL + plotW),
        y: clamp(Number(e.clientY) || 0, padT, padT + plotH),
      };
    };

    let dragStart = null;
    let dragTarget = null;
    let dragging = false;
    let marquee = null;

    const onMove = (e) => {
      if (!dragStart) return;
      const cur = toSvgPt(e);
      if (!dragging && (Math.abs(cur.x - dragStart.x) >= 6 || Math.abs(cur.y - dragStart.y) >= 6)) {
        dragging = true;
        hoverLayer.clear();
        tooltip.hide();
        marquee = svgEl(doc, 'rect', { class: 'fv-brush-box', x: dragStart.x, y: dragStart.y, width: 0, height: 0 });
        hoverLayer.el.appendChild(marquee);
      }
      if (dragging && marquee) {
        e.preventDefault?.();
        const x0 = Math.min(dragStart.x, cur.x);
        const y0 = Math.min(dragStart.y, cur.y);
        marquee.setAttribute('x', String(Math.round(x0)));
        marquee.setAttribute('y', String(Math.round(y0)));
        marquee.setAttribute('width', String(Math.round(Math.abs(cur.x - dragStart.x))));
        marquee.setAttribute('height', String(Math.round(Math.abs(cur.y - dragStart.y))));
      }
    };

    const onUp = (e) => {
      if (!dragStart) return;
      const start = dragStart;
      const startTarget = dragTarget;
      const wasDrag = dragging;
      const cur = toSvgPt(e);
      dragStart = null;
      dragTarget = null;
      dragging = false;
      marquee?.remove?.();
      marquee = null;
      doc.removeEventListener?.('mousemove', onMove);
      doc.removeEventListener?.('mouseup', onUp);
      if (!wasDrag) return;
      if (e.target === startTarget && startTarget?.classList?.contains?.('fv-mark')) {
        suppressClick = true;
        Promise.resolve().then(() => { suppressClick = false; });
      }
      const minX = Math.min(start.x, cur.x);
      const maxX = Math.max(start.x, cur.x);
      const minY = Math.min(start.y, cur.y);
      const maxY = Math.max(start.y, cur.y);
      const captured = renderedDots.filter((d) => d.cx >= minX && d.cx <= maxX && d.cy >= minY && d.cy <= maxY);
      applyBrush(captured, true);
    };

    svg.addEventListener('mousedown', (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      const br = svg.getBoundingClientRect?.();
      if (br && br.width > 0 && br.height > 0) {
        const rawX = ((e.clientX - br.left) / br.width) * w;
        const rawY = ((e.clientY - br.top) / br.height) * h;
        if (rawX < padL - 6 || rawX > padL + plotW + 6 || rawY < padT - 6 || rawY > padT + plotH + 6) return;
      }
      dragStart = toSvgPt(e);
      dragTarget = e.target;
      dragging = false;
      doc.addEventListener?.('mousemove', onMove);
      doc.addEventListener?.('mouseup', onUp);
    });

    containerEl.appendChild(svg);
    if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
  };

  render();
}
