// Zero-dependency Native Goals Drawer for ForkOps MCP Apps (get_goals_drawer / save_goals_slice).
import { currencySymbol } from './currency.js';
import { copyTextToClipboard, errDetail } from './format.js';

const NS = 'http://www.w3.org/2000/svg', SEP = '\u001f';
const TM = 'team', CW = 'closed_won', RP = 'rep', SL = 'slice', HK = 'hierarchy:';
const AL = 'aria-label', AH = 'aria-hidden', SM = 'small muted', MT = 'muted', MN = 'mono', MD = 'medium', AT = 'Add target', INP = 'input', KD = 'keydown', LNK = 'link';

export const GOALS_ICON_PATHS = {
  back: 'M16 10H4m5 5-5-5 5-5',
  right: 'm7 4 6 6-6 6',
  down: 'm5 8 5 5 5-5',
  up: 'm5 12 5-5 5 5',
  close: 'M5 5l10 10M5 15 15 5',
  plus: 'M4 10h12M10 4v12',
  check: 'm3.5 10 4.5 4.5L17 5.5',
  clock: 'M3 6v-4M3 6h4M3 6a8 8 0 1 1-1 7M10 5.5V10l3 2',
  copy: 'M7 7h10v11H7zM4 13H2V2h10v2',
  refresh: 'M17 2v5h-5M3 18v-5h5M17 7a7.5 7.5 0 0 0-14-1M3 13a7.5 7.5 0 0 0 14 1',
  users: 'M9.6 6a3.1 3.1 0 1 1-6.2 0 3.1 3.1 0 0 1 6.2 0ZM1.3 17v-1a5.2 4.1 0 0 1 10.4 0v1m1-14a3.1 3.1 0 0 1 0 6m1 3a5.5 4 0 0 1 4.7 4v1',
  slices: 'm10 2 8.5 4.5L10 11 1.5 6.5 10 2Zm-8.5 8L10 14.5l8.5-4.5m-17 3.5L10 18l8.5-4.5',
  lock: 'M4 9h12v9H4zM6 9V6a4 4 0 0 1 8 0v3m-4 4v1.5',
  edit: 'm3 14 10.8-10.8a1.5 1.5 0 0 1 2.1 0l1 1a1.5 1.5 0 0 1 0 2.1L6 17l-4 1zM12 5l3 3',
  search: 'M14 8.5a5.8 5.8 0 1 1-11.6 0 5.8 5.8 0 0 1 11.6 0Zm-1.6 4.1 5 5',
  chat: 'M6 3h8a4 4 0 0 1 4 4v4a4 4 0 0 1-4 4h-4l-5 3v-3a4 4 0 0 1-3-4V7a4 4 0 0 1 4-4Z',
  org: 'M7 2h6v4H7zM2 14h6v4H2zm10 0h6v4h-6zM5 14v-4h10v4M10 6v4',
  trash: 'M2.5 5h15M7 5V2h6v3M5 5l.8 13h8.4L15 5M8.5 9v5m3-5v5',
  save: 'M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0Zm4 0 2 2 4-4',
  calendar: 'M3 5h14v12H3zM3 9h14M7 3v4m6-4v4',
};

const MDEF = new Map(
  'closed_won|Closed won|$|1||$500,000;pipeline_created|Pipeline created|$|1||$2,000,000;win_rate|Win rate|%|0|100|30%;nrr|NRR|%|0||110%;acv|ACV|$|0||$80,000;deals_won|Deals won|#|1||55'
    .split(';').map((r) => { const [k, l, u, a, x, p] = r.split('|'); return [k, [k, l, u, a === '1', x ? +x : null, p, u === '#' ? 0 : 4, u === '#']]; }),
);
const pkgTitle = (r) => ({ ml_forecast: 'ML Forecast', mbr_qbr: 'MBR / QBR' }[r] || String(r || 'Revenue Pulse').replace(/(^|_)\w/g, (m) => (m[0] === '_' ? ' ' : '') + m.at(-1).toUpperCase()));
const r4 = (n) => +Number(n).toFixed(4);
const sumN = (a) => (a.length ? r4(a.reduce((s, n) => s + n, 0)) : null);
const num = (v) => (v == null || v === '' || !Number.isFinite(+v) ? null : r4(+v));

export const changeKey = (p, b, m, dt = TM, dk = '', dv = '') =>
  [p || '', b || '', m || CW, dt || TM, dk || '', dv || ''].join(SEP);

export function formatGoalAmount(val, unit = '$', o = {}) {
  const v = num(val);
  if (v == null) return '—';
  let n = Math.abs(v), sfx = '';
  if (o.short && unit !== '%') for (const [d, s] of [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']]) if (n >= d) { n /= d; sfx = s; break; }
  return (v < 0 ? '−' : '') + (unit === '$' ? (o.symbol || currencySymbol(o.currencyCode) || '$') : '') + n.toLocaleString('en-US', { maximumFractionDigits: o.short ? 2 : 4 }) + sfx + (unit === '%' ? '%' : '');
}

export function parseGoalInput(raw, meta = {}) {
  let s = String(raw ?? '').trim().toLowerCase();
  if (!s) return { val: null };
  const u = meta.unit || '$', sym = (meta.symbol || currencySymbol(meta.currencyCode) || '$').trim().toLowerCase();
  const wh = !!(meta.whole_only || u === '#'), maxD = wh ? 0 : (Number.isInteger(meta.max_decimals) ? meta.max_decimals : 4);
  const bad = () => ({ error: u === '$' ? 'Try $5M or 5,000,000.' : u === '%' ? 'Enter a percentage, like 30%.' : 'Enter a whole number.' });
  const neg = s[0] === '-'; if (neg) s = s.slice(1).trim();
  const cur = s[0] === '$' || (sym && s.startsWith(sym));
  if (cur) s = s.slice(s[0] === '$' ? 1 : sym.length).trim();
  const m = /^((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\s*([kmb%]?)$/.exec(s);
  if (!m || (cur && u !== '$') || (m[2] === '%' && u !== '%') || (u === '%' && /[kmb]/.test(m[2]))) return bad();
  const d = m[1].replaceAll(',', ''), sc = { k: 3, m: 6, b: 9 }[m[2]] || 0, v = (neg ? -1 : 1) * Number(d + 'e' + sc);
  if (!Number.isFinite(v) || v <= 0 || v >= 1e14) return { error: 'Enter a positive value under 100 trillion.' };
  if (wh && !Number.isInteger(v)) return bad();
  if (!wh && (d.split('.')[1] || '').replace(/0+$/, '').length > maxD + sc) return { error: 'Use up to four decimal places.' };
  if (meta.max_value != null && v > +meta.max_value) return { error: `${meta.label || 'Value'} cannot exceed ${meta.max_value}${u === '%' ? '%' : ''}.` };
  return { val: r4(v) };
}

export const buildBulkEditPrompt = ({ periodLabel = '', pipelineLabel = '', packageLabel = 'Revenue Pulse', metricLabel = 'Closed won', sliceLabel = '', isDimensionSlice = false, isOtherMetricSlice = false } = {}) =>
  `Update the ${periodLabel} goals for ${pipelineLabel} in ${packageLabel}. Focus on ${isDimensionSlice ? `${sliceLabel} · ${metricLabel}` : isOtherMetricSlice ? sliceLabel : metricLabel}. Read the plan I attach (CSV, Excel or board deck), match owners and show proposed changes and any gap to the team target. Keep unrelated goals intact. Wait for my approval before saving.`;

export const buildGoalsCsv = (rows) =>
  [['Period', 'Pipeline', 'Metric', 'Scope', 'Member', 'Amount', 'Unit'], ...(rows || [])]
    .map((r) => r.map((c) => '"' + String(c ?? '').replaceAll('"', '""') + '"').join(',')).join('\r\n');

function calcRecon(add, hm, t, rv, roots, getE, getL) {
  const ns = new Map();
  if (!add) return ['none', t, 0, null, null, null, null, null, ns];
  if (hm && roots.length) {
    const w = (n) => {
      if (n[4]) return getL(n);
      const as = sumN(n[7].map(w).filter((x) => x != null)), ex = getE(n);
      ns.set(n[0], [ex, as, ex != null && as != null ? r4(ex - as) : null, ex ?? as]);
      return ex ?? as;
    };
    const tot = sumN(roots.map(w).filter((x) => x != null));
    return ['hierarchy', t ?? tot, 0, null, null, null, tot, t != null && tot != null ? r4(t - tot) : null, ns];
  }
  const rs = rv.filter((v) => v != null), s = sumN(rs), d = t != null && s != null ? r4(t - s) : null;
  return [rs.length ? 'reps' : 'none', t ?? s, rs.length, s, d, d != null && s ? (d / s) * 100 : null, null, null, ns];
}

export function computeReconciliation({ isAdditive = true, hierarchyMode = false, explicitTeam = null, repValues = [], hierarchyRoots = [], getNodeExplicit = () => null, getLeafValue = () => null } = {}) {
  const wrap = (n) => (Array.isArray(n) ? n : [n.nodeKey, null, '', '', !!n.isLeaf, '', null, (n.children || []).map(wrap), n]);
  const [mode, effectiveTarget, assignedCount, assignedSum, bufferAmount, bufferPct, managerRollupTotal, orgBufferAmount, rawNs] =
    calcRecon(isAdditive, hierarchyMode, explicitTeam, repValues, hierarchyRoots.map(wrap), (n) => getNodeExplicit(n[8] || n), (n) => getLeafValue(n[8] || n));
  const nodeStats = new Map();
  for (const [k, [explicit, autoSum, bufferDelta, effective]] of rawNs) nodeStats.set(k, { explicit, autoSum, bufferDelta, effective });
  return { mode, effectiveTarget, assignedCount, assignedSum, bufferAmount, bufferPct, managerRollupTotal, orgBufferAmount, nodeStats };
}

function normTree(h) {
  if (!h?.nodes?.length) return null;
  const w = (x) => [String(x.node_key || ''), x.parent_node_key ?? null, String(x.display_name || x.node_key || ''), String(x.role_label || ''), x.node_type === RP || !!x.is_leaf, String(x.owner_email || x.owner_id || x.node_key || ''), num(x.explicit_target), (x.children || []).map(w), x.node_type || ''];
  const a = h.nodes.map(w), m = new Map(a.map((n) => [n[0], n])), r = a.filter((n) => { const p = n[1] && m.get(n[1]); if (p) p[7].push(n); return !p; });
  return [h.program_slug || 'default', r.length === 1 && (r[0][8] === 'org' || r[0][0] === TM || r[0][0] === 'org_root') && r[0][7].length ? r[0][7] : r];
}

const toWire = ([k, [v, cm]]) => {
  const [p, b, m, dt, dk, dv] = k.split(SEP);
  return { period: p, pipeline_id: b || null, metric: m, dimension_type: dt, dimension_key: dk, dimension_value: dv, amount: v, ...(cm ? { clear_mode: cm } : {}) };
};
const inert = (el, v) => { if (!el) return; try { el.inert = !!v; } catch {} v ? el.setAttribute('inert', '') : el.removeAttribute('inert'); };

export function createGoalsDrawer(doc, mountEl, o = {}) {
  const win = doc?.defaultView, sym = currencySymbol(o.currencyCode) || '$';
  let open = false, data = null, tree = null, seq = 0, fid = 0, loading = false, lErr = '', sErr = '', busy = false, savedV = null;
  let view = TM, prev = TM, slc = null, exp = '', showAll = false, q = '', branches = new Set(), seeded = false;
  let guard = null, undo = null, addSt = null, tTid = null, toastEl = null;
  let per = '', perL = '', pip = null, pipL = '', met = CW, metL = 'Closed won', u0 = '$', add0 = true;
  let nPer = null, nPerL = '', hHs = false, nqHs = false, mMap = new Map(MDEF), dRows = [];
  const bTids = new Set(), base = new Map(), staged = new Map();
  let req = { period: o.initialPeriod ?? null, pipeline_id: o.initialPipelineId ?? null, metric: o.initialMetric || CW, package_name: o.packageName || 'revenue_pulse', include_all_owners: false };

  const qs = (s) => mountEl.querySelector(s), qsa = (s) => [...mountEl.querySelectorAll(s)];
  const on = (n, e, f, c) => n.addEventListener(e, f, c), sa = (n, k, v) => n.setAttribute(k, String(v)), foc = (n) => n?.focus?.({ preventScroll: true });
  const mk = (t, c, ...k) => { const x = doc.createElement(t); if (c) x.className = c; x.append(...k.flat().filter((i) => i != null && i !== false)); return x; };
  const div = (c, ...k) => mk('div', c, ...k), sp = (c, ...k) => mk('span', c, ...k);
  const sv = (t, a) => { const x = doc.createElementNS(NS, t); for (const [k, v] of Object.entries(a)) sa(x, k, v); return x; };
  const ic = (n, w = 16) => { const x = sv('svg', { class: 'gd-ic', viewBox: '0 0 20 20', width: w, height: w, [AH]: true }); x.append(sv('path', { d: GOALS_ICON_PATHS[n] || '' })); return x; };
  const logo = () => { const x = sv('svg', { viewBox: '0 0 16 21', width: 17, height: 22, [AH]: true }); x.append(sv('path', { d: 'M2.5 2 12 .5Q14.5 0 14.6 2.5L16 17q.1 2-2 2.2L4 20.6q-2 .3-2.3-2L0 4q-.2-1.6 2.5-2Z', fill: '#C6F135' }), sv('path', { d: 'm9 4.3 2.4-.3-4 12.8L5 17Z', fill: '#0C0E12' })); return x; };
  const btn = (c, fn, ...k) => { const x = mk('button', c, ...k); x.type = 'button'; on(x, 'click', (e) => { if (!guard && invalid() && !isExempt(x)) { e.preventDefault(); e.stopPropagation(); foc(qs('.field.invalid input')); return; } fn(e); }); return x; };
  const ico = (n, l, fn) => { const b = btn('icon', fn, ic(n, 17)); sa(b, AL, l); b.title = l; return b; };
  const tx = (c, l, ph, v = '') => { const x = Object.assign(mk(INP, c), { type: 'text', autocomplete: 'off', spellcheck: false, placeholder: ph, value: v }); sa(x, AL, l); return x; };
  const sel = (name, items, v, fn) => {
    const x = mk('select'), sv0 = String(v ?? ''); sa(x, AL, name);
    for (const [iv, il] of items) { const o0 = mk('option', '', il); o0.value = String(iv); if (o0.value === sv0) { o0.selected = true; sa(o0, 'selected', ''); } x.append(o0); }
    on(x, 'change', () => fn(x.value));
    return mk('label', 'select context', sp('meta', name), x, ic('down', 14));
  };

  const tHost = () => o.toastHost || (toastEl ||= doc.body && (doc.querySelector('.fo-gd-toast-host') || (() => { const x = div('fo-gd-toast-host'); sa(x, 'role', 'status'); sa(x, 'aria-live', 'polite'); doc.body.append(x); return x; })()));
  const toast = (msg, ms = 2200) => { const h = tHost(); if (!h) return; clearTimeout(tTid); h.replaceChildren(div('fo-gd-toast', ic('check'), msg)); tTid = setTimeout(() => { tTid = null; h.replaceChildren(); }, ms); tTid?.unref?.(); };
  const copy = async (s, ok) => toast((await copyTextToClipboard(doc, s)) ? ok : 'Clipboard unavailable');
  const errBar = (m, fn) => div('errbar', sp('', m), btn(LNK, fn, 'Retry'));

  const demo = () => !!data?.demo_public, edit = () => !!data?.can_edit && !demo(), viewer = () => !!data && !data.can_edit && !demo();
  const dirty = () => staged.size > 0, invalid = () => !!qs('.field.invalid'), isSub = () => view === 'add' || view === 'bulk' || view === 'history';
  const demoMsg = (r) => (o.onDemoGuardrail ? o.onDemoGuardrail(r) : toast('Public demo is read-only · Connect HubSpot to edit goals', 2600));
  const editOr = (tag, fn) => () => (demo() ? demoMsg(tag) : edit() && fn());
  const fmt = (v, u = u0, short = false) => formatGoalAmount(v, u, { short, symbol: sym });
  const sm = (v, u = u0) => fmt(v, u, true);
  const mGet = (k = met) => mMap.get(k) || [k, metL || k, u0, add0, null, '', 4, u0 === '#'];
  const parseV = (raw, m) => { const r = mGet(m); return parseGoalInput(raw, { label: r[1], unit: r[2], max_value: r[4], max_decimals: r[6], whole_only: r[7], symbol: sym }); };
  const hOn = () => !!(data?.supports_hierarchy && tree?.[1]?.length && add0);
  const ck = (dt, dk, dv, p = per, m = met) => changeKey(p, pip, m, dt, dk, dv);
  const val = (k) => (staged.has(k) ? staged.get(k)[0] : (base.get(k) ?? null));
  const stage = (k, v, cm = null) => { const n = num(v), ob = staged.has(k) ? staged.get(k)[2] : (base.get(k) ?? null); n === ob && !cm ? staged.delete(k) : staged.set(k, [n, cm, ob]); undo = null; sErr = ''; };

  const owners = () => data?.owners || [];
  const oKey = (x) => String(x.email || x.owner_id || x.display_name || '');
  const oSt = (x) => {
    const k = ck(RP, '', oKey(x)), e = staged.get(k), hv = num(x.hubspot_amount);
    return !e ? [k, base.get(k) ?? null, x.source === 'hubspot' && !x.is_tombstoned && base.has(k)] : e[1] === 'revert_to_hubspot' ? [k, hv, hv != null] : [k, e[0], false];
  };
  const repCnt = () => { const n = owners().filter((x) => oSt(x)[1] != null).length; return n ? `${n} set` : 'None set · Optional'; };
  const nodeMeta = (s) => (s[0] == null ? 'Auto-sum' : s[2] != null ? `${s[2] >= 0 ? '+' : ''}${sm(s[2])} buffer` : 'Set');
  const nodeDesc = (s) => (s[0] == null ? `Automatic sum ${fmt(s[1])}` : 'Explicit manager target');

  const recon = () => {
    const hm = hOn(), r = data?.hero?.reconciliation, rm = new Map(), rv = [], slug = tree?.[0] || 'default';
    for (const x of owners()) { const [, v] = oSt(x); rm.set(oKey(x), v); if (x.owner_id) rm.set(String(x.owner_id), v); if (v != null) rv.push(v); }
    if (!dirty() && !hm && r && r.assigned_count > rv.length) return [r.mode || 'reps', num(data.hero.effective_target), r.assigned_count, num(r.assigned_sum), num(r.buffer_amount), r.buffer_pct != null ? +r.buffer_pct : null, null, null, new Map()];
    return calcRecon(add0, hm, val(ck(TM, '', '')), rv, tree?.[1] || [], (n) => val(ck('custom', HK + slug, n[0])), (n) => (rm.has(n[5]) ? rm.get(n[5]) : val(ck(RP, '', n[5]))));
  };

  const provOf = (rec) => {
    const h = data?.hero || {}, pr = h.provenance || {}, k = ck(TM, '', ''), d = val(k);
    if (h.is_sample && d == null && rec[1] == null) return ['Sample — not saved', false];
    if (staged.has(k) && d !== (base.get(k) ?? null)) return [d == null ? (rec[1] != null ? 'Sum of quotas' : 'Target removed') : 'Edited', false];
    if (d == null) return [rec[1] != null ? 'Sum of quotas' : 'No target', false];
    return pr.label ? [pr.label, !!(pr.is_confirmed ?? pr.kind === 'confirmed')] : [data?.versions?.[0]?.version ? `Confirmed · v${data.versions[0].version}` : 'Confirmed', true];
  };
  const teamLbl = () => data?.hero?.label || (hOn() && met === CW ? 'Org target' : met === CW ? 'Team target' : `${metL} target`);

  const measureNodes = (rec) => {
    const h = data?.hero || {}, v = rec[1] ?? (h.is_sample ? num(h.sample_target) : null), av = num(h.actual?.value), verb = h.actual?.verb || (met === CW ? 'won' : 'actual');
    if (av == null || !v) return [sp('meta', av != null ? `${sm(av)} ${verb}` : 'No actuals yet')];
    const g = sv('svg', { viewBox: '0 0 200 26', width: '100%', height: 26, preserveAspectRatio: 'none', [AH]: true }), lit = Math.round(Math.min(1, Math.max(0, av / v)) * 40);
    for (let i = 0; i < 40; i++) { const bh = i % 5 ? 13 : 19; g.append(sv('rect', { x: 1 + i * 5, y: 13 - bh / 2, width: 2.7, height: bh, rx: 1.35, fill: i < lit ? 'var(--good)' : 'var(--line)' })); }
    return [div('between', sp(SM, `${sm(av)} ${verb}`), sp(`${MN} good`, `${Math.round(100 * av / v)}%`)), g];
  };
  const reconNodes = ([mode, , n, s, d, pct, tot, c]) => {
    const t = val(ck(TM, '', '')), hm = mode === 'hierarchy' && tot != null, rp = mode === 'reps' && n && s != null;
    if (!hm && !rp) return [];
    const v = hm ? tot : s, uw = n === 1 ? 'rep' : 'reps';
    if (t == null) return [sp(MT, hm ? 'Org target uses manager rollups' : `Team target uses the sum of ${n} ${uw}`), sp(MN, fmt(v))];
    const df = hm ? c : d, sg = df > 0 ? '+' : '';
    return [sp(MT, hm ? 'Manager rollup' : `Sum of ${n} ${uw}`), sp(MN, fmt(v)), sp('sep', '·'), sp(MT, hm ? 'Org buffer' : 'Team buffer'), sp(`${MN} ${df < 0 ? 'risk' : 'good'}`, `${sg}${fmt(df)}${hm ? '' : ` (${sg || (df < 0 ? '−' : '')}${Math.abs(pct || 0).toFixed(1)}%)`}`)];
  };

  const dimRows = (dt, dk) => {
    const pfx = ck(dt, dk, ''), out = [];
    for (const k of new Set([...base.keys(), ...staged.keys()])) { const v = k.startsWith(pfx) ? val(k) : null; if (v != null && k.length > pfx.length) out.push([k.slice(pfx.length), k, v]); }
    return out;
  };
  const chipsList = () => {
    const out = [], seen = new Set(), addD = (dt, dk, l) => { const id = dt + '|' + dk; if (!seen.has(id)) { seen.add(id); const n = dimRows(dt, dk).length; if (n) out.push(['d', dt, dk, l, n]); } };
    for (const d of dRows) addD(d[0], d[1], d[2]);
    for (const d of data?.other_slices?.dimensions || []) addD(d.dimension_type, d.dimension_key || '', d.label || d.dimension_type);
    for (const m of mMap.values()) if (m[0] !== met && val(ck(TM, '', '', per, m[0])) != null) out.push(['m', m[0], '', m[1], 1]);
    return out;
  };

  const askGuard = (fn, actL = 'Discard') => (!dirty() && !invalid() ? fn() : (guard = [fn, actL, qsa('.field.invalid input').map((x) => [x.dataset.key, x.value])], render(), foc(qs('.guard button'))));
  const keepEdit = () => {
    const bad = guard?.[2] || []; guard = null; render();
    for (const [k, raw] of bad) { const x = qsa('input[data-key]').find((n) => n.dataset.key === k); if (x) { x.value = raw; x.dispatchEvent(new (win?.Event || globalThis.Event)(INP, { bubbles: true })); foc(x); } }
  };
  const undoStage = (k, cap, cm = null) => { const p = staged.has(k) ? [...staged.get(k)] : null; stage(k, null, cm); undo = [k, p, cap]; render(); };

  const sync = () => {
    if (!data || viewer()) return;
    const rec = recon(), [pt, pok] = provOf(rec), pr = qs('.source'), inv = invalid();
    if (pr) { pr.textContent = pt; pr.classList.toggle('ok', pok); }
    qs('.recon')?.replaceChildren(...reconNodes(rec));
    qs('.measure')?.replaceChildren(...measureNodes(rec));
    const big = qs('.num.big'); if (big && !data.hero?.is_sample) big.placeholder = rec[1] != null ? 'Auto-sum' : 'Set target';
    const rc = qs('.repcount'); if (rc) rc.textContent = repCnt();
    const st = qs('.state'); if (st) st.textContent = inv ? 'Check the highlighted value' : dirty() ? 'Unsaved changes' : '';
    for (const x of qsa('.contexts select, .tools input')) x.disabled = inv;
    const sb = qs('.save'); if (sb && edit()) sb.disabled = inv || busy || (rec[1] == null && !dirty());
    if (!undo) qs('.undo')?.remove();
    if (qs('.orglist')) for (const row of qsa('.treeline')) {
      const n = row._n, s = n && !n[4] && rec[8].get(n[0]), inp = s && row.querySelector(INP), ae = s && row.querySelector('.auto');
      if (ae) { ae.textContent = nodeMeta(s); inp.placeholder = s[1] != null ? sm(s[1]) : '—'; sa(inp, 'aria-description', nodeDesc(s)); }
    }
  };

  const field = (k, label, cls = '', ph = '—', opt = []) => {
    const [pen, curO, clr, badge, hsDef, hsRaw] = opt, mKey = k.split(SEP)[2], u = mGet(mKey)[2], cur = curO !== undefined ? curO : val(k);
    const inp = tx('num ' + cls, label, ph, cur != null ? fmt(cur, u) : ''), help = sp('feedback');
    inp.dataset.key = k; help.id = 'gd-w-' + (++fid); sa(inp, 'aria-describedby', help.id); sa(help, 'aria-live', 'polite');
    const box = div('field ' + cls, inp, pen ? ic('edit', 14) : null, help);
    if (!edit()) {
      inp.readOnly = true;
      const blk = (e) => { if (e.type === 'beforeinput' || (e.key.length === 1 && !e.metaKey && !e.ctrlKey)) { e.preventDefault(); demo() && demoMsg('edit_input'); } };
      on(inp, 'beforeinput', blk); on(inp, KD, blk);
      return box;
    }
    let start = inp.value, first = false;
    on(inp, 'pointerdown', () => { first = doc.activeElement !== inp; });
    on(inp, 'focus', () => { if (!box.classList.contains('invalid')) start = inp.value; inp.select?.(); });
    on(inp, 'click', () => { if (first && inp.selectionStart === inp.selectionEnd) inp.select?.(); first = false; });
    const rev = () => {
      const p = parseV(inp.value, mKey), err = !!p.error, fm = p.val != null ? fmt(p.val, u) : '';
      sa(inp, 'aria-invalid', err); help.textContent = p.error || (p.val != null && inp.value !== fm ? `→ ${fm}` : '');
      box.classList.toggle('invalid', err); box.classList.toggle('filled', !!help.textContent);
      if (!err) stage(k, p.val, p.val == null && hsDef ? 'tombstone' : null);
      if (clr) clr.hidden = !inp.value;
      if (badge) badge.hidden = err || !hsRaw || p.val !== (base.get(k) ?? null);
      sync();
    };
    on(inp, INP, rev);
    on(inp, 'blur', () => {
      if (box.classList.contains('invalid')) return;
      const v = val(k); inp.value = v != null ? fmt(v, u) : ''; help.textContent = '';
      const t = setTimeout(() => { bTids.delete(t); !help.textContent && box.classList.remove('filled'); }, o.blurClearDelayMs ?? 250);
      t?.unref?.(); bTids.add(t);
    });
    on(inp, KD, (e) => {
      if (e.key === 'Enter') { e.preventDefault(); inp.blur?.(); }
      if (e.key === 'Escape') { e.stopPropagation(); const fb = val(k); inp.value = start ?? (fb != null ? fmt(fb, u) : ''); rev(); inp.blur?.(); }
    });
    return box;
  };

  const subHead = (backL, backFn, tail, title, right = null) => [
    btn('back', backFn, ic('back', 15), `Back to ${backL}`),
    tail != null ? div('subcontext', `${perL}  ·  ${pipL}  ·  ${tail}`) : null,
    right ? div('between heading', mk('h2', 'title', title), right) : mk('h2', 'title', title),
  ];
  const defGrp = (isD) => isD ? (dRows[0] ? `${dRows[0][0]}|${dRows[0][1]}` : 'segment|') : (([...mMap.values()].filter((m) => m[0] !== met).find((m) => val(ck(TM, '', '', per, m[0])) == null) || [...mMap.values()].find((m) => m[0] !== met))?.[0] || 'pipeline_created');
  const openAdd = (preset = null) => editOr('add_target', () => {
    const isD = !preset || preset[0] === 'd';
    addSt = [view, isD ? 'Dimension' : 'Metric', preset ? (isD ? `${preset[1]}|${preset[2]}` : preset[1]) : defGrp(isD), '', ''];
    view = 'add'; render();
  })();

  const repsBody = () => {
    const list = owners(), tot = +(data?.total_owner_count || list.length);
    const srch = Object.assign(mk(INP, 'filter'), { type: 'search', value: q, placeholder: 'Find a rep' }); sa(srch, AL, 'Search reps');
    const cb = Object.assign(mk(INP), { type: 'checkbox', checked: showAll }), ul = div('replist scroll');
    const fill = () => {
      const term = q.toLowerCase().trim(), vis = list.filter((x) => (showAll || x.is_active_default !== false || oSt(x)[1] != null) && String(x.display_name || '').toLowerCase().includes(term));
      ul.replaceChildren(...vis.map((x) => {
        const [k, v, hs] = oSt(x), nm = x.display_name || oKey(x), hd = !!x.has_hubspot_default;
        const clr = ico('close', `Clear ${nm}`, editOr('clear_rep', () => hd && !hs && x.hubspot_amount != null ? undoStage(k, `${nm} reverted to HubSpot`, 'revert_to_hubspot') : undoStage(k, `${nm} cleared`, hd ? 'tombstone' : null)));
        clr.hidden = v == null;
        const badge = hs ? sp('import meta', 'HubSpot') : null;
        return div('rep row', div('line', nm, badge), sp(`${MN} prior`, x.prior_q_actual != null ? sm(x.prior_q_actual) : '—'), field(k, `${nm} quota`, 'cell', '—', [0, v, clr, badge, hd, hs]), div('remove', clr));
      }));
      if (!vis.length) ul.append(div('empty', 'No matching owners. Try a different name.'));
      ul.scrollTop = 0;
    };
    on(srch, INP, () => { q = srch.value; fill(); });
    on(cb, 'change', () => { showAll = cb.checked; showAll && list.length < tot ? void load({ ...req, include_all_owners: true }) : fill(); });
    fill();
    return div('repbody', div('between tools', tot > 10 || list.length > 10 ? mk('label', 'find', ic('search', 15), srch) : sp(''), mk('label', 'line ' + SM, cb, 'Show all HubSpot owners')), div('rep columns', sp('', 'Rep'), sp('', 'Prior Q'), sp('', 'Quota'), sp('')), ul);
  };

  const treeView = (rec) => {
    const pane = div('orglist scroll'), slug = tree[0];
    const addN = (n, lvl) => {
      const [nk, , name, role, lf, ok, , kids] = n, isO = branches.has(nk), row = div('row treeline'); row._n = n;
      const lbl = div('line nodeLabel', sp('', name), !lf && role ? sp(SM, role) : null);
      const tog = lf ? lbl : btn('line treeBtn', () => { isO ? branches.delete(nk) : branches.add(nk); render(); }, ic(isO ? 'down' : 'right', 14), lbl);
      if (!lf) sa(tog, 'aria-expanded', isO);
      tog.style.paddingLeft = `${Math.min(5, lvl) * 14 + (lf ? 21 : 0)}px`;
      const st = rec[8].get(nk), fld = field(lf ? ck(RP, '', ok) : ck('custom', HK + slug, nk), `${name} quota`, 'cell', !lf && st?.[1] != null ? sm(st[1]) : '—');
      if (!lf && st) sa(fld.querySelector(INP), 'aria-description', nodeDesc(st));
      row.append(tog, sp('auto meta', lf ? '' : st ? nodeMeta(st) : ''), fld);
      pane.append(row);
      if (!lf && isO) for (const c of kids) addN(c, lvl + 1);
    };
    for (const r of tree[1]) addN(r, 0);
    return div('ruled hierarchy', div('line treeHead', ic('org', 18), mk('h2', '', 'Org quotas'), sp('push ' + SM, 'Leave a manager blank to use the sum.')), pane);
  };

  const fold = (k, mark, lbl, det, bodyFn) => {
    const isO = exp === k, b = btn('fold', () => { exp = isO ? '' : k; q = ''; render(); }, ic(mark, 18), sp(MD, lbl), sp(`${SM} push` + (k === 'reps' ? ' repcount' : ''), det), ic(isO ? 'up' : 'down'));
    sa(b, 'aria-expanded', isO); return div('ruled', b, isO ? bodyFn() : null);
  };

  const mainView = (rec) => {
    const h = data?.hero || {}, [pt, pok] = provOf(rec), chips = chipsList();
    const onC = (p) => { exp = ''; undo = null; q = ''; view = TM; void load({ ...req, ...p, include_all_owners: showAll }); };
    return [
      div('contexts',
        sel('Period', (data?.catalogs?.periods || [{ period: per, label: perL }]).map((p) => { const v = p.period ?? p.id ?? ''; return [v, p.label || v]; }), per, (v) => onC({ period: v })),
        sel('Pipeline', (data?.catalogs?.pipelines || [{ pipeline_id: pip, label: pipL }]).map((p) => { const v = p.pipeline_id ?? p.id ?? ''; return [v, p.label || v]; }), pip ?? '', (v) => onC({ pipeline_id: v || null })),
        sel('Metric', [...mMap.values()].map((m) => [m[0], m[1]]), met, (v) => onC({ metric: v }))),
      div('hero', div('between heroLabel', mk('h2', '', teamLbl()), sp('source' + (pok ? ' ok' : ''), pt)), div('baseline', field(ck(TM, '', ''), teamLbl(), 'big', h.is_sample ? fmt(h.sample_target ?? 5e6) : rec[1] != null ? 'Auto-sum' : 'Set target', [1, undefined, 0, 0, hHs, hHs]), div('measure', ...measureNodes(rec))), div('recon', ...reconNodes(rec))),
      nPer ? div('next between', div('line', ic('calendar', 17), sp(MD, 'Next quarter'), sp('meta', nPerL)), field(ck(TM, '', '', nPer), `Next quarter ${nPerL}`, 'secondary', 'Set target', [1, undefined, 0, 0, nqHs, nqHs])) : null,
      hOn() ? treeView(rec) : fold('reps', 'users', 'Rep quotas', repCnt(), repsBody),
      fold('slices', 'slices', 'Other slices', chips.length ? `${chips.length} ${chips.length === 1 ? 'group' : 'groups'}` : 'None set', () => div('chips', chips.map((c) => btn('chip', () => { slc = c; view = SL; render(); }, c[3], sp(MN, c[4]), ic('right', 13))), btn(`${LNK} add`, () => openAdd(), ic('plus'), AT))),
    ];
  };

  const sliceView = () => {
    const sl = slc || ['d', 'segment', '', 'Segment'], isM = sl[0] === 'm';
    const rows = isM ? (() => { const k = ck(TM, '', '', per, sl[1]), v = val(k); return v != null ? [['Team', k, v]] : []; })() : dimRows(sl[1], sl[2]);
    return [
      ...subHead('Team & reps', () => { view = TM; exp = 'slices'; render(); }, isM ? 'Team' : metL, sl[3], btn(LNK, () => openAdd(sl), ic('plus'), AT)),
      div('slice columns', sp('', isM ? 'Scope' : sl[3]), sp('', 'Target'), sp('')),
      ...rows.map(([lbl, k, v]) => div('row slice', sp(MD, lbl), field(k, `${lbl} target`, 'cell', '—', [0, v]), ico('trash', `Delete ${lbl}`, editOr('delete_slice', () => undoStage(k, `${lbl} removed`))))),
      !rows.length ? div('empty', 'No targets in this slice.') : null,
    ];
  };

  const addView = () => {
    const isD = addSt[1] === 'Dimension', dd = isD && (dRows.find((d) => `${d[0]}|${d[1]}` === addSt[2]) || dRows[0] || ['segment', '', 'Segment', []]);
    if (dd) { addSt[2] = `${dd[0]}|${dd[1]}`; if (!dd[3].includes(addSt[3])) addSt[3] = dd[3].find((x) => val(ck(dd[0], dd[1], x)) == null) || dd[3][0] || ''; }
    const tM = isD ? met : addSt[2], mr = mGet(tM), k = isD ? ck(dd[0], dd[1], addSt[3]) : ck(TM, '', '', per, tM), exV = val(k), ex = exV != null;
    const back = () => { view = addSt[0]; addSt = null; render(); }, setG = (g) => { addSt[2] = g; addSt[3] = ''; addSt[4] = ''; render(); };
    const inp = tx('newAmount num', 'Target value', mr[5] || (mr[2] === '%' ? '30%' : mr[2] === '#' ? '55' : '$500,000'), addSt[4]);
    const tip = sp(SM), sub = btn('primary', () => {
      slc = isD ? ['d', dd[0], dd[1], dd[2]] : ['m', tM, '', mr[1]];
      if (ex) { view = SL; addSt = null; render(k); return; }
      const p = parseV(inp.value, tM); if (p.error || p.val == null) return void foc(inp);
      stage(k, p.val); view = SL; addSt = null; render(); toast('Target added to draft');
    }, ex ? 'Edit existing target' : AT, ic(ex ? 'edit' : 'plus'));
    const chk = () => {
      const p = parseV(inp.value, tM); addSt[4] = inp.value;
      tip.textContent = ex ? `Already set at ${fmt(exV, mr[2])}` : p.error || (p.val != null ? `→ ${fmt(p.val, mr[2])}` : '');
      tip.className = 'small ' + (p.error ? 'risk' : MT); sa(inp, 'aria-invalid', !!p.error);
      sub.disabled = !ex && (!!p.error || p.val == null || (isD && !addSt[3]));
    };
    on(inp, INP, chk); on(inp, KD, (e) => { if (e.key === 'Enter') { e.preventDefault(); sub.click(); } }); chk();
    return [
      ...subHead(addSt[0] === SL && slc ? slc[3] : 'Team & reps', back, isD ? metL : 'Team', AT),
      div('switch', ...['Dimension', 'Metric'].map((kind) => btn(kind === addSt[1] ? 'selected' : '', () => { addSt[1] = kind; setG(defGrp(kind === 'Dimension')); }, kind))),
      div('newrow', sel(isD ? 'CRM field' : 'Metric', isD ? dRows.map((d) => [`${d[0]}|${d[1]}`, d[2]]) : [...mMap.values()].filter((m) => m[0] !== met).map((m) => [m[0], m[1]]), addSt[2], setG), isD ? sel('Value', dd[3].map((v) => [v, v]), addSt[3], (v) => { addSt[3] = v; addSt[4] = ''; render(); }) : null, !ex ? mk('label', 'amountWrap', sp('meta', `Target (${mr[2] === '%' ? '%' : mr[2] === '#' ? 'count' : sym})`), inp) : null),
      div('between addFoot', tip, div('line', btn(LNK, back, 'Cancel'), sub)),
    ];
  };

  const viewerView = () => {
    const tt = data?.team_target, vq = data?.viewer_quota, hasT = tt != null && (tt.effective != null || tt.formatted);
    return [
      div('subcontext', `${perL}   ·   ${pipL}   ·   ${metL}`),
      div('private' + (hasT ? '' : ' single'), hasT ? div('', sp(MT, 'Team target'), div('num viewerNum', tt.formatted || fmt(tt.effective))) : null, div('', sp(MT, 'Your quota'), div('num viewerNum', vq && (vq.amount != null || vq.formatted) ? (vq.formatted || fmt(vq.amount)) : '—'))),
      div('between viewerBottom', sp('line', ic('lock', 15), 'Only your own quota is visible.'), sp('meta', data?.viewer_name || '')),
    ];
  };

  const historyView = () => {
    const vs = (data?.versions || []).slice(0, 5);
    return [
      ...subHead('goals', () => { view = prev; render(); }, metL, 'Version history'),
      mk('p', SM, 'Restore a full plan as a new version. Older versions stay available.'),
      ...vs.map((h, i) => div('version row', sp(MN, `v${h.version}`), div('', sp(MD, `${h.date_label || ''} · ${h.actor_name || ''}`), div(SM, `via ${h.via_channel || 'drawer'}`)), sp(MN, h.active_slice_target != null ? fmt(h.active_slice_target) : '—'), (h.is_current ?? i === 0) ? sp('good small', 'Current') : btn(LNK, editOr('restore_version', () => askGuard(() => void commit(h.version), `Restore v${h.version}`)), 'Restore', ic('clock', 14)))),
      !vs.length ? div('empty', 'No saved versions yet.') : null,
    ];
  };

  const pkgLbl = () => data?.package_label || o.packageLabel || pkgTitle(data?.package_name || req.package_name);
  const bulkText = () => { const sl = prev === SL ? slc : null; return buildBulkEditPrompt({ periodLabel: perL || per, pipelineLabel: pipL || pip || '', packageLabel: pkgLbl(), metricLabel: metL, sliceLabel: sl?.[3] || '', isDimensionSlice: sl?.[0] === 'd', isOtherMetricSlice: sl?.[0] === 'm' }); };
  const bulkView = () => {
    const ta = Object.assign(mk('textarea', 'draft'), { value: bulkText() }); sa(ta, AL, 'Claude prompt');
    const canSend = typeof o.sendMessage === 'function' && !demo(), cpMsg = 'Prompt copied — paste in chat';
    const cpBtn = (c) => btn(c, () => void copy(ta.value, 'Prompt copied'), ic('copy', 15), 'Copy prompt');
    const doSend = async () => {
      if (demo()) return void demoMsg('bulk_edit');
      try { const r = await o.sendMessage(ta.value); toast(r?.delivery === 'sent' ? 'Sent to Claude' : r?.delivery === 'copied' ? cpMsg : 'Copy the prompt above and paste in Claude'); }
      catch { await copy(ta.value, cpMsg); }
    };
    return [...subHead('goals', () => { view = prev; render(); }, null, 'Bulk edit in Claude'), mk('p', MT, 'Attach a spreadsheet or board deck in chat. Review the changes before saving.'), ta, div('between', canSend ? cpBtn('quiet') : sp(SM, 'Paste in Claude chat with your file attached'), canSend ? btn('primary', () => void doSend(), 'Send to Claude', ic('chat', 15)) : cpBtn('primary'))];
  };

  const csvRows = () => {
    const rows = [], push = (sc, mem, v, p = perL, ml = metL, u = u0) => v != null && rows.push([p, pipL, ml, sc, mem, v, u]);
    if (view === SL && slc) {
      if (slc[0] === 'm') { const mr = mGet(slc[1]); push('Team', '', val(ck(TM, '', '', per, slc[1])), perL, mr[1], mr[2]); }
      else for (const [dv, , v] of dimRows(slc[1], slc[2])) push(slc[3], dv, v);
      return rows;
    }
    push('Team', '', val(ck(TM, '', ''))); if (nPer) push('Team', '', val(ck(TM, '', '', nPer)), nPerL);
    if (hOn()) {
      const slug = tree[0], walk = (n) => { push(n[4] ? 'Rep' : 'Manager', n[2], val(n[4] ? ck(RP, '', n[5]) : ck('custom', HK + slug, n[0]))); for (const c of n[7]) walk(c); };
      for (const r of tree[1]) walk(r);
    } else for (const x of owners()) push('Rep', x.display_name || oKey(x), oSt(x)[1]);
    return rows;
  };

  const commit = async (rv = null) => {
    if (busy) return;
    if (demo()) return void demoMsg(rv ? 'restore' : 'save');
    if (!edit() || (rv == null && invalid())) return;
    if (rv == null && !dirty()) { closeNow(); toast('Goals are up to date'); return; }
    busy = true; sErr = ''; undo = null; guard = null; savedV = null; render();
    const body = rv != null ? { action: 'restore', restore_version: rv, active_context: { ...req } } : { action: 'save', changes: [...staged.entries()].map(toWire), active_context: { ...req } };
    try {
      if (typeof o.saveSlice !== 'function') throw new Error('Save handler unavailable.');
      const res = await o.saveSlice(body);
      if (!res || res.ok === false) throw new Error(res?.error || 'Could not save goals.');
      const v = res.version ?? ((data?.versions?.[0]?.version || 0) + 1);
      savedV = v; staged.clear(); if (res.drawer) apply(res.drawer); render();
      if (o.onAfterSave) await o.onAfterSave({ version: v, restoredFrom: rv, drawer: res.drawer || data });
      busy = false; closeNow();
      toast(rv != null ? `Restored as v${v} · Dashboard refreshed` : `Goals saved · v${v} · Dashboard refreshed`, o.toastDurationMs ?? 2800);
    } catch (err) { busy = false; savedV = null; sErr = errDetail(err, 'Could not save goals. Your draft is still here.'); render(); }
  };

  const footer = (rec) => {
    if (guard) return div('foot guard', sp(MD, 'Discard unsaved changes?'), btn(`${LNK} push`, keepEdit, 'Keep editing'), btn('danger', () => { const fn = guard[0]; guard = null; staged.clear(); undo = null; sErr = ''; fn(); }, guard[1] || 'Discard'));
    if (busy) { const f = div('foot confirmation', ic('save', 19), savedV != null ? `Saved · v${savedV}` : 'Saving…', sp(`push ${MT}`, savedV != null ? 'Refreshing dashboard…' : 'Updating plan…')); sa(f, 'role', 'status'); return f; }
    if (isSub() || viewer()) return null;
    const sb = btn('primary save', () => void commit(null), 'Save & refresh', ic('refresh', 15)), st = sp('push state');
    if (edit()) sb.disabled = invalid() || busy || (rec[1] == null && !dirty());
    sa(st, 'aria-live', 'polite');
    return div('foot', btn('quiet', () => void copy(buildGoalsCsv(csvRows()), 'CSV copied'), ic('copy', 15), 'Copy CSV'), btn('quiet', () => {
      if (demo()) return void demoMsg('bulk_edit');
      prev = view; view = 'bulk'; render();
      const text = bulkText(), CE = win?.CustomEvent || globalThis.CustomEvent;
      CE && doc.dispatchEvent(new CE('forkops:chat-draft', { detail: { text, method: 'ui/message', params: { role: 'user', content: [{ type: 'text', text }] } } }));
    }, ic('chat', 16), 'Bulk edit in Claude'), st, sb);
  };

  const syncSplit = () => {
    const v = viewer();
    o.splitContainer?.classList.toggle('is-open', open);
    o.splitContainer?.classList.toggle('is-viewer', open && v);
    if (o.sideEl) { inert(o.sideEl, open && !v); open && !v ? sa(o.sideEl, AH, true) : o.sideEl.removeAttribute(AH); }
  };

  const render = (focusKey = null) => {
    if (!open) return;
    syncSplit();
    const top0 = qs('.replist, .orglist')?.scrollTop || 0, h1 = Object.assign(mk('h1', 'brand', logo(), 'Goals'), { tabIndex: -1 });
    const hb = (edit() || demo()) && !isSub() ? btn('quiet history', () => { prev = view; view = 'history'; render(); }, ic('clock'), 'History') : null;
    const mast = div('mast', h1, sp(SM + ' package', pkgLbl()), sp('push'), viewer() ? sp('meta line', ic('lock', 14), 'View only') : demo() ? [sp('meta line', ic('lock', 14), 'Demo · View only'), hb] : hb, ico('close', 'Close goals', closeReq));
    let kids, rec = null;
    if (loading && !data) kids = [div('loading', 'Loading goals…')];
    else if (lErr && !data) kids = [errBar(lErr, () => void load(req))];
    else if (viewer()) kids = viewerView();
    else { rec = recon(); kids = ({ history: historyView, add: addView, [SL]: sliceView, bulk: bulkView }[view] || mainView)(rec); }
    const body = div('body', demo() ? div('demoBar', sp('', 'Public demo preview · Connect HubSpot to edit and save goals.')) : null, lErr && data ? errBar(lErr, () => void load(req)) : null, sErr ? errBar(sErr, () => void commit(null)) : null, kids);
    const sheet = mk('section', 'sheet' + (!viewer() && view === TM && (exp === 'reps' || hOn()) ? ' long' : ''), mast, body); sa(sheet, AL, 'Goals');
    if (undo && (view === TM || view === SL)) sheet.append(div('undo', undo[2], btn(LNK, () => { undo[1] ? staged.set(undo[0], undo[1]) : staged.delete(undo[0]); undo = null; render(); }, 'Undo')));
    const foot = data ? footer(rec) : null; foot && sheet.append(foot);
    if (busy || guard) for (const n of [body, mast, sheet.querySelector('.undo')]) inert(n, 1);
    mountEl.classList.add('fo-gd'); mountEl.hidden = false; mountEl.replaceChildren(sheet);
    if (data && !viewer()) sync();
    const sc = qs('.replist, .orglist'); if (sc && top0) sc.scrollTop = top0;
    if (focusKey) { const n = qsa('input[data-key]').find((x) => x.dataset.key === focusKey); if (n) { foc(n); n.select?.(); n.scrollIntoView?.({ block: 'nearest' }); } }
    o.onHeightChange?.();
  };

  const apply = (d) => {
    data = d; base.clear();
    const a = d?.active || {}, h = d?.hero || {}, nq = d?.next_quarter || {}, dm = MDEF.get(a.metric || CW) || [];
    per = a.period || ''; perL = a.period_label || per; pip = a.pipeline_id ?? null; pipL = a.pipeline_label || pip || '';
    met = a.metric || CW; metL = a.metric_label || dm[1] || met; u0 = a.unit || dm[2] || '$'; add0 = a.is_additive ?? (dm[3] ?? u0 !== '%');
    nPer = nq.period || a.next_period || null; nPerL = nq.period_label || a.next_period_label || '';
    hHs = h.provenance?.kind === 'hubspot'; nqHs = nq.provenance?.kind === 'hubspot';
    req = { period: per, pipeline_id: pip, metric: met, package_name: d?.package_name || req.package_name, include_all_owners: showAll };
    const setB = (k, v) => { const n = num(v); if (n != null) base.set(k, n); };
    setB(ck(TM, '', ''), h.explicit_target); if (nPer) setB(ck(TM, '', '', nPer), nq.explicit_target);
    for (const x of owners()) setB(ck(RP, '', oKey(x)), x.quota ?? x.effective_quota);
    for (const g of d?.other_slices?.dimensions || []) for (const r of g.rows || []) setB(ck(g.dimension_type, g.dimension_key || '', r.dimension_value || ''), r.amount);
    for (const m of d?.other_slices?.other_metrics || []) setB(ck(TM, '', '', per, m.metric), m.amount);
    const ms = d?.catalogs?.metrics;
    mMap = ms?.length ? new Map(ms.map((m) => { const f = MDEF.get(m.metric) || [], u = m.unit || f[2] || '$'; return [m.metric, [m.metric, m.label || f[1] || m.metric, u, m.is_additive ?? (f[3] ?? u !== '%'), m.max_value ?? f[4] ?? null, m.placeholder || f[5] || '', m.max_decimals ?? (u === '#' ? 0 : 4), !!(m.whole_only ?? u === '#')]]; })) : new Map(MDEF);
    dRows = (d?.catalogs?.dimensions || []).map((x) => [x.dimension_type || 'custom', x.dimension_key || '', x.label || x.dimension_key || x.dimension_type, x.values || []]);
    tree = normTree(d?.hierarchy);
    if (tree) {
      const slug = tree[0], seed = (l, dep) => { for (const n of l) { setB(n[4] ? ck(RP, '', n[5]) : ck('custom', HK + slug, n[0]), n[6]); if (!n[4]) { if (!seeded && dep < 3) branches.add(n[0]); seed(n[7], dep + 1); } } };
      if (!seeded) branches = new Set();
      seed(tree[1], 0); seeded = true;
    }
  };
  const focusFor = (w) => (!data || viewer() ? null : w === TM ? ck(TM, '', '') : w === 'next' ? (nPer ? ck(TM, '', '', nPer) : null) : w === 'reps' ? (() => { const f = owners().find((x) => showAll || x.is_active_default !== false || oSt(x)[1] != null); return f ? ck(RP, '', oKey(f)) : null; })() : null);
  const load = async (r, fw = null) => {
    const id = ++seq; req = { ...req, ...r }; loading = true; lErr = ''; if (open) render();
    try {
      if (typeof o.fetchDrawer !== 'function') throw new Error('Goals loader unavailable.');
      const res = await o.fetchDrawer({ ...req }); if (id !== seq || !open) return;
      loading = false; apply(res); render(focusFor(fw));
    } catch (e) { if (id !== seq || !open) return; loading = false; lErr = errDetail(e, 'Could not load goals.'); render(); }
  };
  const closeNow = () => {
    open = false; busy = false; guard = null; undo = null; sErr = ''; lErr = ''; exp = ''; view = TM; addSt = null; staged.clear();
    mountEl.replaceChildren(); mountEl.hidden = true; syncSplit(); o.onClose?.(); o.onHeightChange?.();
    foc(typeof o.returnFocusEl === 'function' ? o.returnFocusEl() : o.returnFocusEl);
  };
  const closeReq = () => {
    if (!open || busy) return;
    if (guard) return void keepEdit();
    if (view !== TM) { view = view === 'add' ? addSt?.[0] || TM : view === SL ? (exp = 'slices', TM) : prev; addSt = null; render(); return; }
    askGuard(closeNow, 'Discard');
  };
  const onKey = (e) => { if (!open) return; if (e.key === 'Escape') { e.preventDefault(); closeReq(); } else if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); qs('.save')?.click(); } };
  const isExempt = (el) => {
    const bad = qs('.field.invalid input');
    return !bad || el.matches?.('input.num') || el === bad || el.closest?.('.remove')?.parentElement?.contains(bad) || el.closest?.('[aria-label="Close goals"], .guard');
  };
  const blockBad = (e) => {
    if (!open || guard || !e.target?.closest?.('.fo-gd') || isExempt(e.target)) return;
    e.stopPropagation(); e.preventDefault(); foc(qs('.field.invalid input'));
  };
  const evs = [[KD, onKey, 0], ['pointerdown', blockBad, 1], ['click', blockBad, 1]];
  for (const [e, f, c] of evs) on(doc, e, f, !!c);

  return {
    open(p = {}) {
      open = true; view = p.view || TM; exp = p.focus === 'reps' ? 'reps' : (p.expanded || '');
      q = ''; guard = null; undo = null; sErr = ''; lErr = ''; seeded = false;
      const next = { period: p.period ?? req.period, pipeline_id: p.pipelineId !== undefined ? p.pipelineId : req.pipeline_id, metric: p.metric || req.metric || CW, package_name: p.packageName || req.package_name, include_all_owners: Boolean(p.includeAllOwners ?? showAll) };
      if (p.initialPayload) { req = { ...req, ...next }; apply(p.initialPayload); render(focusFor(p.focus || null)); return Promise.resolve(data); }
      return load(next, p.focus || null);
    },
    close: closeReq, forceClose: closeNow, isOpen: () => open,
    setTheme(t) { const v = t === 'dark' ? 'dark' : 'light'; sa(mountEl, 'data-theme', v); tHost() && sa(tHost(), 'data-theme', v); },
    getState: () => ({ opened: open, subview: view, expanded: exp, dirty: dirty(), stagedCount: staged.size, staged: [...staged.entries()].map(toWire), busy, canEdit: edit(), isDemo: demo(), isStrictViewer: viewer() }),
    destroy() {
      for (const [e, f, c] of evs) doc.removeEventListener(e, f, !!c);
      clearTimeout(tTid); for (const t of bTids) clearTimeout(t); bTids.clear();
      if (toastEl && !o.toastHost) toastEl.remove(); toastEl = null; if (open) closeNow();
    },
  };
}
