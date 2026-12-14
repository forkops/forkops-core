// Heatmap primitive: 2D x * y cohort matrix, color_scale (neutral|good|diverging), legend bar,
// row/column cross-highlighting, dual cell labels (value + n), min_sample dimming & disclosure.

import {
  C,
  appendLowSampleNote,
  appendTooltipCols,
  applyLowSample,
  attachMarkInteractions,
  clamp,
  createTooltip,
  el,
  formatAxis,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  makeSvg,
  measureLeftPad,
  renderColorLegend,
  renderEmptyState,
  resolveCountCol,
  resolveFormat,
  resolveHeatColor,
  sortBy,
  svgEl,
  svgTruncText,
  truncateLabel,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';

export function heatmap(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block, ctx, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
  if (rows.length === 0) return void renderEmptyState(doc, containerEl);

  const xCol = block.x || 'x';
  const yCol = block.y || 'y';
  const valCol = block.value_col || 'value';
  const colorScale = block.color_scale || 'neutral';
  const countCol = resolveCountCol(block, ds);
  const minSample = getMinSample(block);
  const valFmt = resolveFormat(block, valCol, ds, 'value_col');

  const xs = [...new Set(rows.map((r) => String(r?.[xCol] ?? 'Unavailable')))];
  const ys = [...new Set(rows.map((r) => String(r?.[yCol] ?? 'Unavailable')))];
  const yRawMap = new Map();
  const cellMap = new Map();
  const nums = [];

  for (const r of rows) {
    const xv = String(r?.[xCol] ?? 'Unavailable');
    const yv = String(r?.[yCol] ?? 'Unavailable');
    if (!yRawMap.has(yv) && r?.[yCol] !== undefined && r?.[yCol] !== null) yRawMap.set(yv, r[yCol]);
    cellMap.set(`${xv}\0${yv}`, r);
    const n = toFinite(r?.[valCol]);
    if (n !== null) nums.push(n);
  }

  if (block.sort && block.sort !== 'none') {
    const means = new Map(ys.map(y => {
      let s = 0, c = 0;
      for (const xv of xs) { const n = toFinite(cellMap.get(`${xv}\0${y}`)?.[valCol]); if (n !== null) { s += n; c++; } }
      return [y, c ? s / c : null];
    }));
    ys.splice(0, ys.length, ...sortBy(ys, block.sort, y => y, y => means.get(y)));
  }

  const minV = nums.length ? Math.min(...nums) : 0;
  const maxV = nums.length ? Math.max(...nums) : 0;

  const leftMeta = measureLeftPad(ys, { min: 80, max: 196, charPx: 6.3, pad: 14 });
  const padL = leftMeta.padL;
  const targetW = 720;
  const padT = 26;
  const padR = 6;
  const padB = 8;
  const rawCellW = Math.floor((targetW - padL - padR) / Math.max(1, xs.length));
  const cellW = xs.length <= 3 ? clamp(rawCellW, 76, 170) : Math.max(72, rawCellW);
  const cellH = ys.length > 10 ? (countCol ? 36 : 32) : (ys.length > 6 ? (countCol ? 40 : 34) : (countCol ? 44 : 38));
  const w = padL + xs.length * cellW + padR;
  const h = padT + ys.length * cellH + padB;

  const svg = makeSvg(doc, `0 0 ${w} ${h}`, block.title || `${valCol} by ${yCol} and ${xCol}`);

  const headerChars = Math.max(5, Math.floor((cellW - 8) / 6.4));
  const colHeaders = xs.map((xv, xi) => {
    const node = svgTruncText(doc, {
      x: padL + xi * cellW + cellW / 2,
      y: 15,
      'text-anchor': 'middle',
      class: 'fv-axis-text',
      'data-col-idx': xi,
    }, xv, headerChars);
    svg.appendChild(node);
    return node;
  });

  const tooltip = createTooltip(doc, containerEl);
  const marks = [];
  let hasLow = false;
  const canRowCf = block.cross_filter?.field === yCol && typeof ctx?.onCrossFilterChange === 'function';

  const exact = block.number_format === 'exact';
  ys.forEach((yv, yi) => {
    const cy = padT + yi * cellH, rowCfVal = yRawMap.has(yv) ? yRawMap.get(yv) : null;
    const rowLbl = svgTruncText(doc, {
      x: padL - 10, y: cy + cellH / 2 + 4, 'text-anchor': 'end',
      class: canRowCf && rowCfVal !== null ? 'fv-label-text fv-row-label-cf' : 'fv-label-text', 'data-row-idx': yi,
      ...(canRowCf && rowCfVal !== null ? { tabindex: '0', role: 'button', 'aria-label': 'Filter by ' + yv } : {}),
    }, yv, leftMeta.fit);
    if (canRowCf && rowCfVal !== null) {
      const fire = () => ctx.onCrossFilterChange({ field: yCol, value: rowCfVal, blockId: block.id });
      rowLbl.addEventListener('click', fire);
      rowLbl.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fire(); } });
    }
    svg.appendChild(rowLbl);

    xs.forEach((xv, xi) => {
      const cx = padL + xi * cellW, row = cellMap.get(`${xv}\0${yv}`) || null;
      const numVal = row ? toFinite(row[valCol]) : null, countVal = row && countCol ? toFinite(row[countCol]) : null;
      const isLow = Boolean(row && (isRowLowSample(row, block, ds, countCol) || (countVal !== null && countVal < minSample)));
      if (isLow) hasLow = true;
      const { fill, dark } = resolveHeatColor(numVal, minV, maxV, colorScale), darkCell = dark && !isLow;
      const rect = svgEl(doc, 'rect', { x: cx + 2.5, y: cy + 2.5, width: cellW - 5, height: cellH - 5, rx: 5, fill, class: 'fv-heat-cell', 'data-col-idx': xi, 'data-row-idx': yi });
      if (isLow) {
        applyLowSample(rect, true);
        for (const [k, v] of [['fill-opacity', '0.26'], ['opacity', '0.9'], ['stroke', C.line], ['stroke-width', '1'], ['stroke-dasharray', '2 2']]) rect.setAttribute(k, v);
      }
      const dispVal = row ? formatMeasure(row[valCol], valFmt) : 'Unavailable';
      const lines = [`${yv} \u00d7 ${xv}`, `${valCol}: ${dispVal}`];
      if (countCol && row?.[countCol] !== undefined) lines.push('n=' + formatMeasure(row[countCol], 'count'));
      appendTooltipCols(lines, row, block, ds, [xCol, yCol, valCol, countCol]);
      if (isLow) lines.push(`Low sample (n < ${minSample})`);
      if (row) attachMarkInteractions(rect, {
        doc, tooltip, lines, label: `${yv} ${xv}: ${dispVal}`, allMarks: marks, block, row, ctx, ds, cfValue: row[block.cross_filter?.field || xCol],
        onHover: (_n, entering) => { colHeaders[xi]?.classList?.toggle?.('is-axis-hl', entering); rowLbl?.classList?.toggle?.('is-axis-hl', entering); },
      });
      svg.appendChild(rect);
      if (block.show_values !== false) {
        const textFill = isLow ? C.muted : (darkCell ? C.surf : C.ink);
        const cellDisp = !exact && row && numVal !== null && /money/i.test(valFmt) ? formatAxis(numVal, valFmt) : dispVal;
        svg.appendChild(svgEl(doc, 'text', {
          x: cx + cellW / 2, y: countCol ? cy + Math.round(cellH * 4.4) / 10 + 1 : cy + cellH / 2 + 4,
          'text-anchor': 'middle', 'font-size': cellDisp.length > 8 ? 10 : (cellH <= 36 ? 11.5 : 12),
          'font-weight': isLow ? 500 : 600, fill: textFill, 'pointer-events': 'none', 'data-value-label': 'true',
        }, exact ? cellDisp : truncateLabel(cellDisp, Math.max(11, Math.floor((cellW - 6) / 5.8)))));
        if (countCol && row && row[countCol] !== undefined) {
          svg.appendChild(svgEl(doc, 'text', {
            x: cx + cellW / 2, y: cy + Math.round(cellH * 7.8) / 10 + 1, 'text-anchor': 'middle',
            'font-size': cellH <= 36 ? 9.5 : 10, fill: isLow ? C.muted : (darkCell ? C.surf : (numVal !== null ? C.ink : C.muted)),
            'fill-opacity': isLow ? 0.85 : (darkCell ? 0.84 : (numVal !== null ? 0.68 : 0.85)), 'pointer-events': 'none',
          }, 'n=' + formatMeasure(row[countCol], 'count')));
        }
      }
    });
  });

  if (w > 760) {
    svg.style.minWidth = `${Math.min(w, 1200)}px`;
    containerEl.appendChild(el(doc, 'div', { className: 'fv-table-wrap' }, svg));
  } else {
    containerEl.appendChild(svg);
  }
  if (nums.length > 0) renderColorLegend(doc, containerEl, { scale: colorScale, minV, maxV, fmt: valFmt });
  if (hasLow) appendLowSampleNote(doc, containerEl, minSample);
}
