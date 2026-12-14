// Geo Map primitive: bundled US 50-state+DC Albers SVG + 0ms Hex toggle + color_scale + legend + lazy server geo packs.

import {
  C,
  appendLowSampleNote,
  appendTooltipCols,
  applyLowSample,
  attachMarkInteractions,
  createTooltip,
  el,
  formatMeasure,
  getMinSample,
  isRowLowSample,
  makeSvg,
  renderColorLegend,
  renderEmptyState,
  resolveBlockAndContext,
  resolveCountCol,
  resolveFormat,
  resolveHeatColor,
  svgEl,
} from './dom.js';
import { prepChart } from './controls.js';
import { toFinite } from './format.js';
import { US_ALBERS_REGIONS, US_VIEW_BOX, buildUsHexPack } from './us_geo.js';

const GEO_ALIASES = { world_countries: 'world', global: 'world', eu: 'europe', emea: 'europe', ca_provinces: 'canada', ca: 'canada', na: 'north_america', asia_pacific: 'apac', asia: 'apac', latin_america: 'latam', south_america: 'latam' };
const US_NAMES = new Set(['us_states', 'us', 'us_states_hex']);
const normalizeMapName = (raw) => { const c = typeof raw === 'string' ? raw.trim().toLowerCase() : ''; return c ? (GEO_ALIASES[c] || c) : 'us_states'; };

export function geoMap(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block: rawBlock, ctx } = resolveBlockAndContext(containerEl, specOrBlock, ctxOrRows);
  const rawMapName = String(rawBlock.map || 'us_states').trim(), normMap = normalizeMapName(rawMapName), isUs = US_NAMES.has(normMap);
  let isHex = normMap === 'us_states_hex' || rawBlock.mode === 'hex' || rawBlock.layout === 'hex', loadedPack = null, loadRequested = false;

  const render = () => {
    const { block, ds, rows } = prepChart(containerEl, specOrBlock, ctxOrRows);
    const regionCol = block.region_col || 'state', valueCol = block.value_col || 'value', colorScale = block.color_scale || 'neutral';
    const valFmt = resolveFormat(block, valueCol, ds, 'value_col'), countCol = resolveCountCol(block, ds), minSample = getMinSample(block);

    let pack = isUs ? (isHex ? buildUsHexPack() : { viewBox: US_VIEW_BOX, regions: US_ALBERS_REGIONS })
      : (loadedPack || ctx.geoPacks?.[rawMapName] || ctx.geoPacks?.[normMap] || ctx.geoPacks?.[rawMapName.toLowerCase()] || null);
    if (!isUs && !pack && !loadRequested && typeof ctx.onLoadGeoPack === 'function') {
      loadRequested = true;
      containerEl.appendChild(el(doc, 'div', { className: 'fv-empty', text: `Loading ${rawMapName} map...` }));
      Promise.resolve(ctx.onLoadGeoPack(rawMapName)).then((res) => { if (res?.regions) loadedPack = res; render(); }, () => render());
      return;
    }

    if (isUs) {
      containerEl.appendChild(el(doc, 'div', { className: 'fv-actions', attrs: { style: 'margin-bottom:6px' } }, el(doc, 'button', {
        className: 'fv-btn', text: 'Hex', attrs: { 'aria-pressed': String(isHex), 'aria-label': 'Toggle Hex tile map' },
        on: { click: () => { isHex = !isHex; render(); } },
      })));
    }

    const rowByCode = new Map();
    const numericVals = [];
    for (const r of rows) {
      if (!r || r[regionCol] === null || r[regionCol] === undefined) continue;
      const code = String(r[regionCol]).trim().toUpperCase();
      if (!code) continue;
      rowByCode.set(code, r);
      const n = toFinite(r[valueCol]);
      if (n !== null) numericVals.push(n);
    }

    if (!pack || !pack.regions) {
      if (rows.length === 0) return void renderEmptyState(doc, containerEl, `Map "${rawMapName}" unavailable.`);
      const tb = el(doc, 'tbody');
      for (const r of rows.slice(0, 12)) tb.appendChild(el(doc, 'tr', null, el(doc, 'td', { text: r[regionCol] ?? 'Unavailable' }), el(doc, 'td', { className: 'fv-num', text: formatMeasure(r[valueCol], valFmt) })));
      containerEl.appendChild(el(doc, 'div', 'fv-table-wrap', el(doc, 'table', 'fv-table', tb)));
      return;
    }

    const minV = numericVals.length ? Math.min(...numericVals) : 0, maxV = numericVals.length ? Math.max(...numericVals) : 0;
    const svg = makeSvg(doc, pack.viewBox || US_VIEW_BOX, block.title || rawMapName + ' map');
    const tooltip = createTooltip(doc, containerEl), marks = [];
    let hasLowSample = false;

    for (const [code, reg] of Object.entries(pack.regions)) {
      const row = rowByCode.get(code.toUpperCase()) || null, rawVal = row ? row[valueCol] : null;
      const { fill, dark } = row ? resolveHeatColor(toFinite(rawVal), minV, maxV, colorScale) : { fill: C.grid, dark: false };
      const isLow = Boolean(row && isRowLowSample(row, block, ds, countCol));
      if (isLow) hasLowSample = true;

      const useHex = isUs && isHex && reg.points;
      const shape = svgEl(doc, useHex ? 'polygon' : 'path', {
        [useHex ? 'points' : 'd']: useHex ? reg.points : reg.d,
        fill, stroke: C.surf, 'stroke-width': useHex ? 2 : 1.25, 'data-region': code,
      });
      if (isLow) applyLowSample(shape, true);

      const disp = row ? formatMeasure(rawVal, valFmt) : 'No data', rn = reg.name || code;
      const lines = [rn + ' (' + code + ')', valueCol + ': ' + disp];
      appendTooltipCols(lines, row, block, ds, [valueCol, regionCol]);
      if (isLow) lines.push('Low sample (n < ' + minSample + ')');
      if (row) attachMarkInteractions(shape, { doc, tooltip, lines, label: rn + ': ' + disp, allMarks: marks, block, row, ctx, ds });
      svg.appendChild(shape);

      if (isUs && isHex && Number.isFinite(reg.cx) && Number.isFinite(reg.cy)) {
        svg.appendChild(svgEl(doc, 'text', { x: reg.cx, y: reg.cy + 4, 'text-anchor': 'middle', 'font-size': 10, 'font-weight': 600, fill: row && !isLow && dark ? C.surf : C.ink, 'pointer-events': 'none' }, code));
      }
    }

    containerEl.appendChild(svg);
    if (numericVals.length > 0) renderColorLegend(doc, containerEl, { scale: colorScale, minV, maxV, fmt: valFmt });
    if (hasLowSample) appendLowSampleNote(doc, containerEl, minSample);
  };

  render();
}
