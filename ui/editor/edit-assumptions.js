// Zero-dependency Assumptions & Quarterly Pacing Curve Editor for In-App Edit Mode (AC-PLT-32).
import { btn, el, on, ap, isArr, pd, rc, sa } from '../shared/dom.js';

export const PACING_PRESETS = [
  { id: '33-33-34', label: '33 / 33 / 34', weights: [33, 33, 34] },
  { id: '20-20-60', label: '20 / 20 / 60', weights: [20, 20, 60] },
  { id: '25-30-45', label: '25 / 30 / 45', weights: [25, 30, 45] },
  { id: '25-25-50', label: '25 / 25 / 50', weights: [25, 25, 50] },
];

export function validateMonthlyWeights(raw) {
  if (!isArr(raw) || raw.length !== 3) return { ok: false, sum: 0, roundedSum: 0, weights: [33, 33, 34], error: 'Enter 3 monthly weights totaling 100%.' };
  const nums = raw.map(w => { const s = typeof w === 'string' ? w.trim() : w; return s === '' || s == null ? NaN : Number(s); });
  if (nums.some(n => !Number.isFinite(n) || n < 0)) return { ok: false, sum: NaN, roundedSum: NaN, weights: nums, error: 'Each month must be a non-negative percentage.' };
  const sum = nums[0] + nums[1] + nums[2], roundedSum = Math.round(sum * 100) / 100;
  if (Math.abs(sum - 100) > 0.05) return { ok: false, sum, roundedSum, weights: nums, error: `Weights must total 100% (currently ${roundedSum}%).` };
  return { ok: true, sum, roundedSum, weights: nums.map(n => Math.round(n * 1e4) / 1e4), error: '' };
}

const getPath = (o, p) => p.reduce((c, k) => (c && typeof c === 'object' ? c[k] : undefined), o);
const setPath = (o, p, v) => { let c = o; for (let i = 0; i < p.length - 1; i++) c = (c[p[i]] && typeof c[p[i]] === 'object') ? c[p[i]] : (c[p[i]] = {}); c[p[p.length - 1]] = v; };
const labelOf = k => String(k || '').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
const eq = (a, b) => a === b || (isArr(a) && isArr(b) && a.length === b.length && a.every((v, i) => v === b[i]));

const SKIP = new Set('pacing.curve scope.deal_filter_query scope.revenue_field coverage.stage_weights coverage.stage_weights_query where_we_win.deal_size_bands where_we_win.company_size_bands deal_filter_query'.split(' '));
const PRIMARY = new Set(['thresholds', 'coverage', 'scope', 'pacing']);
const LABELS = {
  'pacing.run_rate_method': 'Run-rate projection',
  'pacing.show_linear_reference': 'Show straight-line reference',
  'pacing.goal_pacing': 'Rep-goal bar pacing mode',
  'thresholds.coverage_thresholds.on_track': 'Coverage on-track target (x)',
  'thresholds.coverage_thresholds.watch': 'Coverage watch floor (x)',
  'thresholds.status_thresholds.on_track': 'Pace on-track ratio',
  'thresholds.status_thresholds.watch': 'Pace watch ratio',
  'coverage.weighting': 'Pipeline weighting',
  'coverage.compare': 'Coverage cadence',
  'scope.min_deal_amount': 'Min deal amount ($)',
  'scope.max_deal_amount': 'Max deal amount ($)',
  'layout.flat_base_tabs': 'Separate tab per section',
};

function collectFields(schema, cfg, pfx = [], out = [], pTier = null) {
  for (const [k, prop] of Object.entries(schema?.properties || {})) {
    if (!prop || typeof prop !== 'object') continue;
    const path = [...pfx, k], key = path.join('.');
    if (SKIP.has(key)) continue;
    const tier = prop.tier === 'basic' || prop.tier === 'advanced' ? prop.tier : pTier;
    const t = isArr(prop.enum) ? 'enum' : ((isArr(prop.type) ? prop.type.find(x => x !== 'null') : prop.type) || 'string');
    const normT = t === 'array' && prop.items?.type === 'string' ? 'string_list' : t;
    if (normT === 'object' && prop.properties) { collectFields(prop, cfg, path, out, tier); continue; }
    if (!['number', 'integer', 'boolean', 'enum', 'string_list', 'string'].includes(normT)) continue;
    if (normT === 'string' && !tier) continue;
    const cur = getPath(cfg, path);
    out.push({
      key, section: path[0], path, label: LABELS[key] || labelOf(k), type: normT, tier,
      description: typeof prop.description === 'string' ? prop.description.trim() : '',
      nullable: isArr(prop.type) && prop.type.includes('null'),
      enum: prop.enum, min: prop.minimum, max: prop.maximum, defaultVal: prop.default,
      value: cur !== undefined ? cur : prop.default,
    });
  }
  return out;
}

export function buildConfigPatchFromForm({ curveType, weights, curveDirty, dynamicFields, dynamicValues, hasCurve = true }) {
  const patch = {};
  const curveVal = curveType === 'monthly_weights'
    ? { type: 'monthly_weights', weights: validateMonthlyWeights(weights).weights }
    : { type: 'linear' };
  let changed = false;
  if (hasCurve && curveDirty) { setPath(patch, ['pacing', 'curve'], curveVal); changed = true; }
  for (const f of dynamicFields || []) {
    if (Object.hasOwn(dynamicValues, f.key) && !eq(dynamicValues[f.key], f.value)) {
      setPath(patch, f.path, dynamicValues[f.key]); changed = true;
    }
  }
  if (!changed && hasCurve) setPath(patch, ['pacing', 'curve'], curveVal);
  return patch;
}

export function renderAssumptionsTab(doc, container, { config = {}, configOverrides = {}, configSchema = {}, busy = false, onApply, onReset } = {}) {
  rc(container);
  const E = (t, tx, c, a) => el(doc, t, tx, c, a), B = (tx, c, a) => btn(doc, tx, c, a), [AL, AP, EF, EI, EH, CK] = 'aria-label|aria-pressed|edit-field|edit-input|edit-hint|click'.split('|');
  const hasCurve = Boolean(!configSchema?.properties || configSchema?.properties?.pacing?.properties?.curve || config?.pacing?.curve);
  const initCurve = config?.pacing?.curve || { type: 'linear' };
  let curveType = initCurve.type === 'monthly_weights' ? 'monthly_weights' : 'linear';
  let rawWeights = (isArr(initCurve.weights) && initCurve.weights.length === 3 ? initCurve.weights : [33, 33, 34]).map(String);
  let curveDirty = false;

  const fields = collectFields(configSchema, config);
  const vals = Object.fromEntries(fields.map(f => [f.key, isArr(f.value) ? [...f.value] : f.value]));

  const form = E('form', '', 'edit-assumptions-form'); form.noValidate = true;
  let linBtn, wBtn, wBox, sumBadge, pBtns = [], wIns = [];
  if (hasCurve) {
    const cSec = E('section', '', 'edit-section');
    ap(cSec, E('h4', 'Quarterly Pacing Curve', 'edit-section-title'), E('p', 'Shape expected quarterly plan across Months 1–3.', EH));

    const seg = E('div', '', 'edit-seg', { role: 'group', [AL]: 'Pacing curve mode' });
    linBtn = B('Linear', 'edit-seg-btn', { 'data-curve-type': 'linear', [AP]: String(curveType === 'linear') });
    wBtn = B('Monthly Weights', 'edit-seg-btn', { 'data-curve-type': 'monthly_weights', [AP]: String(curveType === 'monthly_weights') });
    linBtn.disabled = wBtn.disabled = busy;
    ap(seg, linBtn, wBtn); ap(cSec, seg);

    wBox = E('div', '', 'edit-weights-box');
    const pRow = E('div', '', 'edit-presets', { role: 'group', [AL]: 'Pacing curve presets' });
    pBtns = PACING_PRESETS.map(p => {
      const b = B(p.label, 'edit-preset-btn', { 'data-pacing-preset': p.id }); b.disabled = busy; ap(pRow, b);
      return { p, b };
    });

    const wGrid = E('div', '', 'edit-weights-grid');
    wIns = ['Month 1', 'Month 2', 'Month 3'].map((lbl, i) => {
      const wrap = E('label', '', 'edit-weight-field'), iw = E('div', '', 'edit-pct-input-wrap');
      const inp = E('input', '', `${EI} edit-weight-input`, {
        type: 'number', name: `weight_m${i + 1}`, 'data-weight-index': String(i), [AL]: `${lbl} weight (%)`, min: '0', max: '100', step: 'any',
      });
      inp.value = rawWeights[i]; inp.disabled = busy;
      ap(iw, inp, E('span', '%', 'edit-pct-suffix', { 'aria-hidden': 'true' }));
      ap(wrap, E('span', lbl, 'edit-field-label'), iw); ap(wGrid, wrap);
      return inp;
    });
    sumBadge = E('div', '', 'edit-sum-badge', { 'data-weights-sum': 'true', role: 'status', 'aria-live': 'polite' });
    ap(wBox, pRow, wGrid, sumBadge); ap(cSec, wBox); ap(form, cSec);
  }

  const acts = E('div', '', 'edit-form-actions');
  const applyBtn = B(busy ? 'Applying…' : 'Apply Assumptions', 'edit-primary-btn', { 'data-edit-action': 'apply-assumptions' });
  const resetBtn = B('Reset', 'edit-secondary-btn', { 'data-edit-action': 'reset-assumptions' });
  const hasOv = Boolean(configOverrides && Object.keys(configOverrides).length);
  resetBtn.disabled = busy || !hasOv;
  ap(acts, applyBtn, resetBtn);

  function syncCurve() {
    if (!hasCurve) { applyBtn.disabled = busy; return; }
    sa(linBtn, AP, String(curveType === 'linear'));
    sa(wBtn, AP, String(curveType === 'monthly_weights'));
    wBox.hidden = curveType !== 'monthly_weights';
    if (curveType !== 'monthly_weights') { applyBtn.disabled = busy; return; }
    const v = validateMonthlyWeights(rawWeights);
    sumBadge.classList.toggle('is-valid', v.ok); sumBadge.classList.toggle('is-invalid', !v.ok);
    sa(sumBadge, 'data-valid', String(v.ok));
    sumBadge.textContent = v.ok ? `Total: ${v.roundedSum}%` : (Number.isFinite(v.roundedSum) ? `Total: ${v.roundedSum}% — must equal 100%` : 'Invalid weights — must equal 100%');
    applyBtn.disabled = busy || !v.ok;
    for (const { p, b } of pBtns) {
      const act = v.ok && p.weights.every((x, i) => Math.abs(v.weights[i] - x) < 0.01);
      b.classList.toggle('is-active', act); sa(b, AP, String(act));
    }
  }

  if (hasCurve) {
    on(linBtn, CK, () => { if (!busy) { curveType = 'linear'; curveDirty = true; syncCurve(); } });
    on(wBtn, CK, () => { if (!busy) { curveType = 'monthly_weights'; curveDirty = true; syncCurve(); } });
    for (const { p, b } of pBtns) on(b, CK, () => {
      if (busy) return;
      curveType = 'monthly_weights'; rawWeights = p.weights.map(String);
      wIns.forEach((inp, i) => { inp.value = rawWeights[i]; }); curveDirty = true; syncCurve();
    });
    wIns.forEach((inp, i) => on(inp, 'input', () => { rawWeights[i] = inp.value; curveDirty = true; syncCurve(); }));
  }

  const mkCtrl = (f) => {
    const tierAttr = f.tier ? { 'data-field-tier': f.tier } : {};
    if (f.type === 'boolean') {
      const row = E('label', '', 'edit-check-row', tierAttr), cb = E('input', '', 'edit-checkbox', { type: 'checkbox', 'data-config-field': f.key });
      cb.checked = Boolean(vals[f.key]); cb.disabled = busy;
      on(cb, 'change', () => { vals[f.key] = Boolean(cb.checked); });
      ap(row, cb, E('span', f.label, 'edit-check-label'));
      if (!f.description) return row;
      const box = E('div', '', EF, tierAttr);
      ap(box, row, E('span', f.description, EH));
      return box;
    }
    const wrap = E('label', '', EF, tierAttr); ap(wrap, E('span', f.label, 'edit-field-label'));
    if (f.type === 'enum') {
      const sel = E('select', '', 'edit-select', { 'data-config-field': f.key, [AL]: f.label }); sel.disabled = busy;
      for (const o of f.enum || []) { const op = E('option', labelOf(o)); op.value = String(o); if (String(vals[f.key]) === String(o)) op.selected = true; ap(sel, op); }
      on(sel, 'change', () => { vals[f.key] = sel.value; }); ap(wrap, sel);
    } else if (f.type === 'number' || f.type === 'integer') {
      const inp = E('input', '', EI, {
        type: 'number', 'data-config-field': f.key, [AL]: f.label, step: f.type === 'integer' ? '1' : 'any',
        ...(f.min !== undefined ? { min: String(f.min) } : {}), ...(f.max !== undefined ? { max: String(f.max) } : {}), ...(f.nullable ? { placeholder: 'None' } : {}),
      });
      inp.value = vals[f.key] == null ? '' : String(vals[f.key]); inp.disabled = busy;
      on(inp, 'input', () => {
        const s = inp.value.trim();
        if (s === '') { vals[f.key] = f.nullable ? null : f.defaultVal; return; }
        const n = f.type === 'integer' ? parseInt(s, 10) : Number(s);
        if (Number.isFinite(n)) vals[f.key] = n;
      });
      ap(wrap, inp);
    } else {
      const isStrT = f.type === 'string';
      const inp = E('input', '', EI, { type: 'text', 'data-config-field': f.key, [AL]: f.label, placeholder: isStrT ? (f.nullable ? 'None' : '') : 'Comma-separated' });
      inp.value = isStrT ? (vals[f.key] == null ? '' : String(vals[f.key])) : (isArr(vals[f.key]) ? vals[f.key].join(', ') : '');
      inp.disabled = busy;
      on(inp, 'input', () => {
        if (isStrT) { const s = inp.value.trim(); vals[f.key] = s === '' && f.nullable ? null : s; }
        else vals[f.key] = inp.value.split(',').map(s => s.trim()).filter(Boolean);
      });
      ap(wrap, inp);
    }
    if (f.description) ap(wrap, E('span', f.description, EH));
    return wrap;
  };

  const isBasic = f => (f.tier ? f.tier === 'basic' : PRIMARY.has(f.section));
  const groups = new Map();
  for (const f of fields.filter(isBasic)) {
    const g = f.section === 'thresholds' || f.section === 'coverage' ? 'Coverage & Thresholds' : f.section === 'scope' ? 'Scope & Exclusions' : f.section === 'pacing' ? 'Pacing Options' : 'Basic Settings';
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(f);
  }
  for (const [title, list] of groups) {
    const sec = E('section', '', 'edit-section', { 'data-settings-tier': 'basic' });
    ap(sec, E('h4', title, 'edit-section-title'), ...list.map(mkCtrl));
    ap(form, sec);
  }
  const adv = fields.filter(f => !isBasic(f));
  if (adv.length) {
    const det = E('details', '', 'edit-advanced', { 'data-settings-tier': 'advanced' }), ab = E('div', '', 'edit-advanced-body');
    ap(ab, ...adv.map(mkCtrl));
    ap(det, E('summary', `Advanced settings (${adv.length})`, 'edit-advanced-summary'), ab);
    ap(form, det);
  }

  const submit = () => {
    if (busy || (hasCurve && curveType === 'monthly_weights' && !validateMonthlyWeights(rawWeights).ok)) return syncCurve();
    onApply?.(buildConfigPatchFromForm({ curveType, weights: rawWeights, curveDirty, dynamicFields: fields, dynamicValues: vals, hasCurve }));
  };
  on(applyBtn, CK, submit);
  on(form, 'submit', e => { pd(e); submit(); });
  on(resetBtn, CK, () => { if (!busy && hasOv) onReset?.(); });
  ap(form, acts);
  syncCurve();
  ap(container, form);
}
