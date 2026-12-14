// Callout primitive: strict {{dataset[idx].col}}, {{dataset.col}}, {{col}}, {{param}} textContent interpolation.

import { clear, el, findBlockDatasetError, formatMeasure, normalizeDataset, renderDatasetError, resolveBlockAndContext } from './dom.js';
import { applyCrossFilter, applyLocalControls } from './controls.js';
import { inferFormat, isUnavailable } from './format.js';

function formatTokenValue(val, colName, ds, fmt) {
  if (isUnavailable(val)) return 'Unavailable';
  if (fmt) return formatMeasure(val, fmt);
  if (typeof val === 'number') {
    const inferred = inferFormat(colName, ds?.colMap?.get(colName));
    return formatMeasure(val, ['money', 'pct', 'multiple', 'days'].includes(inferred) ? inferred : 'number');
  }
  return String(val);
}

export function callout(containerEl, specOrBlock, ctxOrRows) {
  const { doc, block: rawBlock, ctx } = resolveBlockAndContext(containerEl, specOrBlock, ctxOrRows);
  clear(containerEl);

  const dsErr = findBlockDatasetError({ ...rawBlock, kind: 'callout' }, ctx);
  if (dsErr) {
    renderDatasetError(doc, containerEl, rawBlock, dsErr.error, ctx, dsErr.name);
    return;
  }

  const dsCache = new Map();
  const getFilteredDs = (name) => {
    if (dsCache.has(name)) return dsCache.get(name);
    const rawDs = normalizeDataset(ctx.datasets?.[name] ?? ctx.queries?.[name]);
    const { block, rows: c } = applyLocalControls(rawBlock, rawDs.rows, ctx.localControls, ctx.controlState);
    const out = { ...rawDs, rows: applyCrossFilter(block, c, ctx.crossFilter) };
    dsCache.set(name, out);
    return out;
  };
  const boundDs = rawBlock.dataset ? getFilteredDs(rawBlock.dataset) : normalizeDataset(null);

  const resolvedText = String(rawBlock.template || '').replace(/\{\{\s*([^}]+?)\s*\}\}/g, (_, rawExpr) => {
    const expr = rawExpr.trim();
    const dsM = /^((?:base:)?[a-zA-Z_][a-zA-Z0-9_]*)(?:\[\s*(\d+)\s*\])?\.([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\|\s*([a-zA-Z0-9_]+))?$/.exec(expr);
    if (dsM) {
      const ds = getFilteredDs(dsM[1]), row = ds.rows?.[dsM[2] ? Number(dsM[2]) : 0], col = dsM[3];
      return row && Object.hasOwn(row, col) ? formatTokenValue(row[col], col, ds, dsM[4]) : 'Unavailable';
    }
    const bareM = /^([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\|\s*([a-zA-Z0-9_]+))?$/.exec(expr);
    if (bareM) {
      const [, col, fmt] = bareM, r0 = boundDs.rows[0];
      if (r0 && Object.hasOwn(r0, col)) return formatTokenValue(r0[col], col, boundDs, fmt);
      if (ctx.params && Object.hasOwn(ctx.params, col)) {
        const pv = ctx.params[col];
        return fmt ? formatMeasure(pv, fmt) : (isUnavailable(pv) ? 'Unavailable' : String(pv));
      }
    }
    return 'Unavailable';
  });

  containerEl.appendChild(el(doc, 'div', { className: 'fv-callout' + (rawBlock.tone ? ' is-' + rawBlock.tone : ''), text: resolvedText }));
}
