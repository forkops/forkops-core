// Zero-dependency Assumptions & Quarterly Pacing Curve Editor for In-App Edit Mode (AC-PLT-32).
import { btn, el, on } from '../shared/dom.js';

export const PACING_PRESETS = [
  { id: '33-33-34', label: '33 / 33 / 34', weights: [33, 33, 34] },
  { id: '20-20-60', label: '20 / 20 / 60', weights: [20, 20, 60] },
  { id: '25-30-45', label: '25 / 30 / 45', weights: [25, 30, 45] },
  { id: '25-25-50', label: '25 / 25 / 50', weights: [25, 25, 50] },
];

export function validateMonthlyWeights(raw) {
  if (!Array.isArray(raw) || raw.length !== 3) return { ok: false, sum: 0, roundedSum: 0, weights: [33, 33, 34], error: 'Enter 3 monthly weights totaling 100%.' };
  const nums = raw.map(w => { const s = typeof w === 'string' ? w.trim() : w; return s === '' || s == null ? NaN : Number(s); });
  if (nums.some(n => !Number.isFinite(n) || n < 0)) return { ok: false, sum: NaN, roundedSum: NaN, weights: nums, error: 'Each month must be a non-negative percentage.' };
  const sum = nums[0] + nums[1] + nums[2], roundedSum = Math.round(sum * 100) / 100;
  if (Math.abs(sum - 100) > 0.05) return { ok: false, sum, roundedSum, weights: nums, error: `Weights must total 100% (currently ${roundedSum}%).` };
  return { ok: true, sum, roundedSum, weights: nums.map(n => Math.round(n * 1e4) / 1e4), error: '' };
}

const getPath = (o, p) => p.reduce((c, k) => (c && typeof c === 'object' ? c[k] : undefined), o);
const setPath = (o, p, v) => { let c = o; for (let i = 0; i < p.length - 1; i++) c = (c[p[i]] && typeof c[p[i]] === 'object') ? c[p[i]] : (c[p[i]] = {}); c[p[p.length - 1]] = v; };
const labelOf = k => String(k || '').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
const eq = (a, b) => a === b || (Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => v === b[i]));

const SKIP = new Set('pacing.curve scope.deal_filter_query scope.revenue_field coverage.stage_weights coverage.stage_weights_query where_we_win.deal_size_bands where_we_win.company_size_bands'.split(' '));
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

function collectFields(schema, cfg, pfx = [], out = []) {
  for (const [k, prop] of Object.entries(schema?.properties || {})) {
    if (!prop || typeof prop !== 'object') continue;
    const path = [...pfx, k], key = path.join('.');
    if (SKIP.has(key)) continue;
    const t = Array.isArray(prop.enum) ? 'enum' : ((Array.isArray(prop.type) ? prop.type.find(x => x !== 'null') : prop.type) || 'string');
    const normT = t === 'array' && prop.items?.type === 'string' ? 'string_list' : t;
    if (normT === 'object' && prop.properties) { collectFields(prop, cfg, path, out); continue; }
    if (!['number', 'integer', 'boolean', 'enum', 'string_list'].includes(normT)) continue;
    const cur = getPath(cfg, path);
    out.push({
      key, section: path[0], path, label: LABELS[key] || labelOf(k), type: normT,
      nullable: Array.isArray(prop.type) && prop.type.includes('null'),
      enum: prop.enum, min: prop.minimum, max: prop.maximum, defaultVal: prop.default,
      value: cur !== undefined ? cur : prop.default,
    });
  }
  return out;
}

export function buildConfigPatchFromForm({ curveType, weights, curveDirty, dynamicFields, dynamicValues }) {
  const patch = {};
  const curveVal = curveType === 'monthly_weights'
    ? { type: 'monthly_weights', weights: validateMonthlyWeights(weights).weights }
    : { type: 'linear' };
  let changed = false;
  if (curveDirty) { setPath(patch, ['pacing', 'curve'], curveVal); changed = true; }
  for (const f of dynamicFields || []) {
    if (Object.hasOwn(dynamicValues, f.key) && !eq(dynamicValues[f.key], f.value)) {
      setPath(patch, f.path, dynamicValues[f.key]); changed = true;
    }
  }
  if (!changed) setPath(patch, ['pacing', 'curve'], curveVal);
  return patch;
}

export function renderAssumptionsTab(doc, container, { config = {}, configOverrides = {}, configSchema = {}, busy = false, onApply, onReset } = {}) {
  container.replaceChildren();
  const initCurve = config?.pacing?.curve || { type: 'linear' };
  let curveType = initCurve.type === 'monthly_weights' ? 'monthly_weights' : 'linear';
  let rawWeights = (Array.isArray(initCurve.weights) && initCurve.weights.length === 3 ? initCurve.weights : [33, 33, 34]).map(String);
  let curveDirty = false;

  const fields = collectFields(configSchema, config);
  const vals = Object.fromEntries(fields.map(f => [f.key, Array.isArray(f.value) ? [...f.value] : f.value]));

  const form = el(doc, 'form', '', 'edit-assumptions-form'); form.noValidate = true;
  const cSec = el(doc, 'section', '', 'edit-section');
  cSec.append(el(doc, 'h4', 'Quarterly Pacing Curve', 'edit-section-title'), el(doc, 'p', 'Shape expected quarterly plan across Months 1–3.', 'edit-hint'));

  const seg = el(doc, 'div', '', 'edit-seg', { role: 'group', 'aria-label': 'Pacing curve mode' });
  const linBtn = btn(doc, 'Linear', 'edit-seg-btn', { 'data-curve-type': 'linear', 'aria-pressed': String(curveType === 'linear') });
  const wBtn = btn(doc, 'Monthly Weights', 'edit-seg-btn', { 'data-curve-type': 'monthly_weights', 'aria-pressed': String(curveType === 'monthly_weights') });
  linBtn.disabled = wBtn.disabled = busy;
  seg.append(linBtn, wBtn); cSec.append(seg);

  const wBox = el(doc, 'div', '', 'edit-weights-box');
  const pRow = el(doc, 'div', '', 'edit-presets', { role: 'group', 'aria-label': 'Pacing curve presets' });
  const pBtns = PACING_PRESETS.map(p => {
    const b = btn(doc, p.label, 'edit-preset-btn', { 'data-pacing-preset': p.id }); b.disabled = busy; pRow.append(b);
    return { p, b };
  });

  const wGrid = el(doc, 'div', '', 'edit-weights-grid');
  const wIns = ['Month 1', 'Month 2', 'Month 3'].map((lbl, i) => {
    const wrap = el(doc, 'label', '', 'edit-weight-field'), iw = el(doc, 'div', '', 'edit-pct-input-wrap');
    const inp = el(doc, 'input', '', 'edit-input edit-weight-input', {
      type: 'number', name: `weight_m${i + 1}`, 'data-weight-index': String(i), 'aria-label': `${lbl} weight (%)`, min: '0', max: '100', step: 'any',
    });
    inp.value = rawWeights[i]; inp.disabled = busy;
    iw.append(inp, el(doc, 'span', '%', 'edit-pct-suffix', { 'aria-hidden': 'true' }));
    wrap.append(el(doc, 'span', lbl, 'edit-field-label'), iw); wGrid.append(wrap);
    return inp;
  });
  const sumBadge = el(doc, 'div', '', 'edit-sum-badge', { 'data-weights-sum': 'true', role: 'status', 'aria-live': 'polite' });
  wBox.append(pRow, wGrid, sumBadge); cSec.append(wBox); form.append(cSec);

  const acts = el(doc, 'div', '', 'edit-form-actions');
  const applyBtn = btn(doc, busy ? 'Applying…' : 'Apply Assumptions', 'edit-primary-btn', { 'data-edit-action': 'apply-assumptions' });
  const resetBtn = btn(doc, 'Reset', 'edit-secondary-btn', { 'data-edit-action': 'reset-assumptions' });
  const hasOv = Boolean(configOverrides && Object.keys(configOverrides).length);
  resetBtn.disabled = busy || !hasOv;
  acts.append(applyBtn, resetBtn);

  function syncCurve() {
    linBtn.setAttribute('aria-pressed', String(curveType === 'linear'));
    wBtn.setAttribute('aria-pressed', String(curveType === 'monthly_weights'));
    wBox.hidden = curveType !== 'monthly_weights';
    if (curveType !== 'monthly_weights') { applyBtn.disabled = busy; return; }
    const v = validateMonthlyWeights(rawWeights);
    sumBadge.classList.toggle('is-valid', v.ok); sumBadge.classList.toggle('is-invalid', !v.ok);
    sumBadge.setAttribute('data-valid', String(v.ok));
    sumBadge.textContent = v.ok ? `Total: ${v.roundedSum}%` : (Number.isFinite(v.roundedSum) ? `Total: ${v.roundedSum}% — must equal 100%` : 'Invalid weights — must equal 100%');
    applyBtn.disabled = busy || !v.ok;
    for (const { p, b } of pBtns) {
      const act = v.ok && p.weights.every((x, i) => Math.abs(v.weights[i] - x) < 0.01);
      b.classList.toggle('is-active', act); b.setAttribute('aria-pressed', String(act));
    }
  }

  on(linBtn, 'click', () => { if (!busy) { curveType = 'linear'; curveDirty = true; syncCurve(); } });
  on(wBtn, 'click', () => { if (!busy) { curveType = 'monthly_weights'; curveDirty = true; syncCurve(); } });
  for (const { p, b } of pBtns) on(b, 'click', () => {
    if (busy) return;
    curveType = 'monthly_weights'; rawWeights = p.weights.map(String);
    wIns.forEach((inp, i) => { inp.value = rawWeights[i]; }); curveDirty = true; syncCurve();
  });
  wIns.forEach((inp, i) => on(inp, 'input', () => { rawWeights[i] = inp.value; curveDirty = true; syncCurve(); }));

  const mkCtrl = (f) => {
    if (f.type === 'boolean') {
      const row = el(doc, 'label', '', 'edit-check-row'), cb = el(doc, 'input', '', 'edit-checkbox', { type: 'checkbox', 'data-config-field': f.key });
      cb.checked = Boolean(vals[f.key]); cb.disabled = busy;
      on(cb, 'change', () => { vals[f.key] = Boolean(cb.checked); });
      row.append(cb, el(doc, 'span', f.label, 'edit-check-label'));
      return row;
    }
    const wrap = el(doc, 'label', '', 'edit-field'); wrap.append(el(doc, 'span', f.label, 'edit-field-label'));
    if (f.type === 'enum') {
      const sel = el(doc, 'select', '', 'edit-select', { 'data-config-field': f.key, 'aria-label': f.label }); sel.disabled = busy;
      for (const o of f.enum || []) { const op = el(doc, 'option', labelOf(o)); op.value = String(o); if (String(vals[f.key]) === String(o)) op.selected = true; sel.append(op); }
      on(sel, 'change', () => { vals[f.key] = sel.value; }); wrap.append(sel);
    } else if (f.type === 'number' || f.type === 'integer') {
      const inp = el(doc, 'input', '', 'edit-input', {
        type: 'number', 'data-config-field': f.key, 'aria-label': f.label, step: f.type === 'integer' ? '1' : 'any',
        ...(f.min !== undefined ? { min: String(f.min) } : {}), ...(f.max !== undefined ? { max: String(f.max) } : {}), ...(f.nullable ? { placeholder: 'None' } : {}),
      });
      inp.value = vals[f.key] == null ? '' : String(vals[f.key]); inp.disabled = busy;
      on(inp, 'input', () => {
        const s = inp.value.trim();
        if (s === '') { vals[f.key] = f.nullable ? null : f.defaultVal; return; }
        const n = f.type === 'integer' ? parseInt(s, 10) : Number(s);
        if (Number.isFinite(n)) vals[f.key] = n;
      });
      wrap.append(inp);
    } else {
      const inp = el(doc, 'input', '', 'edit-input', { type: 'text', 'data-config-field': f.key, 'aria-label': f.label, placeholder: 'Comma-separated' });
      inp.value = Array.isArray(vals[f.key]) ? vals[f.key].join(', ') : ''; inp.disabled = busy;
      on(inp, 'input', () => { vals[f.key] = inp.value.split(',').map(s => s.trim()).filter(Boolean); });
      wrap.append(inp);
    }
    return wrap;
  };

  const groups = new Map();
  for (const f of fields.filter(x => PRIMARY.has(x.section))) {
    const g = f.section === 'thresholds' || f.section === 'coverage' ? 'Coverage & Thresholds' : f.section === 'scope' ? 'Scope & Exclusions' : 'Pacing Options';
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(f);
  }
  for (const [title, list] of groups) {
    const sec = el(doc, 'section', '', 'edit-section');
    sec.append(el(doc, 'h4', title, 'edit-section-title'), ...list.map(mkCtrl));
    form.append(sec);
  }
  const adv = fields.filter(x => !PRIMARY.has(x.section));
  if (adv.length) {
    const det = el(doc, 'details', '', 'edit-advanced'), ab = el(doc, 'div', '', 'edit-advanced-body');
    ab.append(...adv.map(mkCtrl));
    det.append(el(doc, 'summary', 'Advanced assumptions', 'edit-advanced-summary'), ab);
    form.append(det);
  }

  const submit = () => {
    if (busy || (curveType === 'monthly_weights' && !validateMonthlyWeights(rawWeights).ok)) return syncCurve();
    onApply?.(buildConfigPatchFromForm({ curveType, weights: rawWeights, curveDirty, dynamicFields: fields, dynamicValues: vals }));
  };
  on(applyBtn, 'click', submit);
  on(form, 'submit', e => { e.preventDefault(); submit(); });
  on(resetBtn, 'click', () => { if (!busy && hasOv) onReset?.(); });
  form.append(acts);
  syncCurve();
  container.append(form);
}
