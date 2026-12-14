// Local controls ($control.<id> binding + row filtering) and sibling cross_filter helpers.

import { clear, el, getDatasetForBlock, resolveBlockAndContext } from './dom.js';

const trimStr = (v) => (v == null ? '' : String(v).trim());

export function initControlState(controls, provided = {}) {
  const state = { ...(provided || {}) };
  for (const ctrl of controls || []) {
    if (!ctrl?.id) continue;
    state[ctrl.id] = trimStr(state[ctrl.id] ?? ctrl.default ?? ctrl.options?.[0]?.value);
  }
  return state;
}

export function resolveControlRef(rawVal, controls, controlState) {
  if (typeof rawVal !== 'string' || !rawVal.startsWith('$control.')) {
    return { field: rawVal, format: undefined };
  }
  const cid = rawVal.slice(9);
  const ctrl = (controls || []).find((c) => c.id === cid);
  const selectedVal = trimStr(controlState?.[cid] ?? ctrl?.default ?? ctrl?.options?.[0]?.value);
  const opt = ctrl?.options?.find((o) => trimStr(o?.value) === selectedVal);
  return {
    field: selectedVal || rawVal,
    format: opt?.format,
  };
}

export function applyLocalControls(block, rows, controls = [], controlState = {}) {
  const list = Array.isArray(controls) ? controls : [];
  const state = initControlState(list, controlState);
  const fieldFormats = {};
  const isCtrl = (v) => typeof v === 'string' && v.startsWith('$control.');
  const resolveRef = (v, key) => {
    if (!isCtrl(v)) return v;
    const res = resolveControlRef(v, list, state);
    if (key && res.format) fieldFormats[key] = res.format;
    return res.field;
  };

  const resolved = { ...block };
  for (const k of 'x y series benchmark_col target_col region_col value_col stage_col order_col count_col days_col category_col step_col type_col size_col color_col label_col bar_y line_y group_col start_col end_col'.split(' ')) {
    if (resolved[k]) resolved[k] = resolveRef(resolved[k], k);
  }
  for (const k of ['deal_ids_col', 'deal_id_col']) {
    if (resolved[k]) resolved[k] = resolveRef(resolved[k]);
  }
  if (isCtrl(resolved.cross_filter?.field)) {
    resolved.cross_filter = { ...resolved.cross_filter, field: resolveRef(resolved.cross_filter.field) };
  }
  if (Array.isArray(resolved.tooltip_cols)) {
    resolved.tooltip_cols = resolved.tooltip_cols.map((c, i) => resolveRef(c, 'tooltip_cols.' + i));
  }
  if (Array.isArray(resolved.filter_by)) resolved.filter_by = resolved.filter_by.map((c) => resolveRef(c));
  const resolveFieldArr = (arr) => arr.map((item) => {
    if (!item || typeof item !== 'object') return item;
    const fCtrl = isCtrl(item.field);
    const dCtrl = isCtrl(item.deal_ids_col);
    if (!fCtrl && !dCtrl) return item;
    const next = { ...item };
    if (fCtrl) {
      const res = resolveControlRef(item.field, list, state);
      next.field = res.field;
      next.format = res.format || item.format;
    }
    if (dCtrl) next.deal_ids_col = resolveRef(item.deal_ids_col);
    return next;
  });
  if (Array.isArray(resolved.items)) resolved.items = resolveFieldArr(resolved.items);
  if (Array.isArray(resolved.columns)) resolved.columns = resolveFieldArr(resolved.columns);
  Object.defineProperty(resolved, '_fieldFormats', { value: fieldFormats, enumerable: false, configurable: true });

  // Client-side row filtering when control.field is declared, owned by rows, and not 'all'/'__all__'
  let filteredRows = Array.isArray(rows) ? rows : [];
  for (const ctrl of list) {
    const field = trimStr(ctrl?.field);
    if (!field) continue;
    const val = trimStr(state[ctrl.id]);
    if (!val || val === 'all' || val === '__all__') continue;
    if (filteredRows.some((r) => r && Object.hasOwn(r, field))) {
      filteredRows = filteredRows.filter((r) => r && trimStr(r[field]) === val);
    }
  }

  return { block: resolved, rows: filteredRows };
}

export function applyCrossFilter(block, rows, crossFilter) {
  const list = Array.isArray(rows) ? rows : [];
  if (!crossFilter || !crossFilter.field || crossFilter.value === undefined || crossFilter.value === null) {
    return list;
  }
  const filterBy = Array.isArray(block?.filter_by) ? block.filter_by : [];
  if (!filterBy.includes(crossFilter.field)) return list;
  const target = String(crossFilter.value);
  return list.filter((r) => r && String(r[crossFilter.field]) === target);
}

export function prepChart(containerEl, specOrBlock, ctxOrRows, keep = false) {
  const { doc, block: rawBlock, ctx } = resolveBlockAndContext(containerEl, specOrBlock, ctxOrRows);
  if (!keep) clear(containerEl);
  const ds = getDatasetForBlock(rawBlock, ctx);
  const { block, rows: ctrlRows } = applyLocalControls(rawBlock, ds.rows, ctx.localControls, ctx.controlState);
  return { doc, block, ctx, ds, rows: applyCrossFilter(block, ctrlRows, ctx.crossFilter) };
}

export function renderLocalControls(doc, container, controls, controlState, onChange) {
  if (!Array.isArray(controls) || controls.length === 0) return null;
  const state = initControlState(controls, controlState);
  const bar = el(doc, 'div', 'fv-controls');

  for (const ctrl of controls) {
    const grp = el(doc, 'div', 'fv-ctrl-group');
    if (ctrl.label) grp.appendChild(el(doc, 'span', { className: 'fv-ctrl-label', text: ctrl.label }));
    const curVal = trimStr(state[ctrl.id]);
    if (ctrl.type === 'select') {
      const sel = el(doc, 'select', { className: 'fv-select', attrs: { 'aria-label': ctrl.label || ctrl.id } });
      for (const opt of ctrl.options || []) {
        const ov = trimStr(opt.value), o = el(doc, 'option', { text: opt.label ?? ov, attrs: { value: ov } });
        if (ov === curVal) o.selected = true;
        sel.appendChild(o);
      }
      sel.addEventListener('change', () => onChange?.(ctrl.id, sel.value));
      grp.appendChild(sel);
    } else {
      const wrap = el(doc, 'div', { className: ctrl.type === 'pills' ? 'fv-pills' : 'fv-seg', attrs: { role: 'group', 'aria-label': ctrl.label || ctrl.id } });
      for (const opt of ctrl.options || []) {
        const ov = trimStr(opt.value);
        wrap.appendChild(el(doc, 'button', { className: 'fv-btn', text: opt.label ?? ov, attrs: { 'aria-pressed': String(ov === curVal) }, on: { click: () => onChange?.(ctrl.id, ov) } }));
      }
      grp.appendChild(wrap);
    }
    bar.appendChild(grp);
  }
  container.appendChild(bar);
  return bar;
}

export function renderCrossFilterPill(doc, container, crossFilter, onClear) {
  if (!crossFilter?.field || crossFilter.value == null) return null;
  const pill = el(doc, 'div', { className: 'cross-filter-pill', attrs: { 'data-cross-filter-pill': `${crossFilter.field}:${crossFilter.value}` } },
    el(doc, 'span', { text: `${crossFilter.field}: ${crossFilter.value}` }),
    el(doc, 'button', { text: '\u00d7', attrs: { type: 'button', 'aria-label': `Clear ${crossFilter.field} filter` }, on: { click: () => onClear?.() } }),
  );
  container.appendChild(pill);
  return pill;
}
