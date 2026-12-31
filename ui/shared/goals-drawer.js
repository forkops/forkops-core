// Zero-dependency Native Goals Drawer for ForkOps MCP Apps (get_goals_drawer / save_goals_slice).
import { currencySymbol } from './currency.js';
import { btn as dBtn, createAvatar, el as dEl, on, splitPersonLabel } from './dom.js';
import { copyTextToClipboard, errDetail } from './format.js';

const [N, SEP, TM, CW, RPS, AH, MT, MD, PR, AT, KD, TL, ST, BE, HI, QT, SCLS, METL, TTR, TR, SUBC, AEXP, AINV, PD, RVH, TMB, HIER, ASUM, HS, DSC, RST, EMP, ENT, CLK, ESC, CUST, STAT, FLD, TH, CG, LBL, CELL, REP, ADD, NONE, PTH] =
  [null, '\u001f', ...'team|closed_won|reps|aria-hidden|muted|medium|primary|Add target|keydown|Team|Set target|Bulk edit in Claude|history|quiet|slices|Metric|Team target|Team & reps|subcontext|aria-expanded|aria-invalid|pointerdown|revert_to_hubspot|tombstone|hierarchy|Auto-sum|hubspot|Discard|restore|empty|Enter|click|Escape|custom|status|filled|fo-gd-toast-host|Close goals|label|cell|rep|add|none|path'.split('|')];
const LIVE = { 'aria-live': 'polite' }, BI = '.invalid input', f0 = () => N;
let fid = 0;
const r4 = (n) => +(+n).toFixed(4);
const sumN = (a) => a.reduce((s, n) => (n == N ? s : r4((s ?? 0) + n)), N);
const num = (v) => (v == N || v === '' || !isFinite(v) ? N : r4(v));
const sub = (a, b) => (a != N && b != N ? r4(a - b) : N);
const cSym = (o) => o.symbol || currencySymbol(o.currencyCode) || '$';
const foc = (n) => n?.focus?.({ preventScroll: true });
const pd = (e, s) => (e.preventDefault(), s && e.stopPropagation());
const pl = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const attrs = (k) => (k[0]?.constructor === Object ? k.shift() : 0);
const dT = (d) => { const dt = d.dimension_type || CUST, dk = d.dimension_key || ''; return [`${dt}|${dk}`, d.label || dk || dt, dt, dk, d.values || []]; };
const wireAll = (st) => [...st].map(([k, [amount, clear_mode]]) => {
  const [period, b, metric, dimension_type, dimension_key, dimension_value] = k.split(SEP);
  return { period, pipeline_id: b || N, metric, dimension_type, dimension_key, dimension_value, amount, ...(clear_mode && { clear_mode }) };
});
function buildTree(hr, ck, sb, br, seeded) {
  if (!hr?.nodes?.length) return [];
  const sl0 = hr.program_slug || 'default', by = new Map();
  const w = (x) => {
    const nk = x.node_key || '', lf = x.node_type === REP || x.is_leaf, key = lf ? ck(REP, '', x.owner_email || x.owner_id || nk) : ck(CUST, `${HIER}:${sl0}`, nk);
    sb(key, x.explicit_target);
    const n = [nk, x.display_name || nk, x.role_label, lf, key, (x.children || []).map(w), x.parent_node_key, x.node_type];
    return by.set(nk, n), n;
  };
  const rts = hr.nodes.map(w).filter((n) => !by.get(n[6])?.[5].push(n)), r0 = rts[0];
  const out = rts.length === 1 && r0[5].length && (r0[7] === 'org' || /^(org(_root)?|team)$/.test(r0[0])) ? r0[5] : rts;
  if (!seeded) { const sd = (l, dp) => { for (const n of l) n[3] || (dp < 3 && br.add(n[0]), sd(n[5], dp + 1)); }; sd(out, 0); }
  return out;
}

export const changeKey = (p, b, m, dt = TM, dk = '', dv = '') =>
  [p || '', b || '', m || CW, dt || TM, dk || '', dv || ''].join(SEP);

export function formatGoalAmount(val, u = '$', o = {}) {
  const v = num(val);
  if (v == N) return '—';
  let n = Math.abs(v), s = '';
  if (o.short && u !== '%') for (const [d, k] of [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']]) if (n >= d) { n /= d; s = k; break; }
  return (v < 0 ? '−' : '') + (u === '$' ? cSym(o) : '') + n.toLocaleString('en-US', { maximumFractionDigits: o.short ? 2 : 4 }) + s + (u === '%' ? u : '');
}

export function parseGoalInput(raw, m = {}) {
  let s = String(raw ?? '').trim().toLowerCase();
  if (!s) return { val: N };
  const u = m.unit || '$', isD = u === '$', isP = u === '%', sym = cSym(m).toLowerCase(), wh = m.whole_only || u === '#';
  const bad = isD ? 'Try $5M or 5,000,000.' : isP ? 'Enter a percentage, like 30%.' : 'Enter a whole number.';
  const neg = s[0] === '-'; if (neg) s = s.slice(1).trim();
  const cur = s[0] === '$' ? 1 : s.startsWith(sym) ? sym.length : 0;
  if (cur) s = s.slice(cur).trim();
  const r = /^((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\s*([kmb%]?)$/.exec(s);
  if (!r || (cur && !isD) || (r[2] && isP !== (r[2] === '%'))) return { error: bad };
  const d = r[1].replace(/,/g, ''), sc = { k: 3, m: 6, b: 9 }[r[2]] || 0, v = neg ? -1 : +(d + 'e' + sc);
  const e = !(v > 0 && v < 1e14) ? 'Enter a positive value under 100 trillion.'
    : wh && v % 1 ? bad
    : (d.match(/\.(\d*[1-9])/)?.[1].length || 0) > (m.max_decimals ?? 4) + sc ? 'Use up to four decimal places.'
    : m.max_value != N && v > +m.max_value ? `${m.label || 'Value'} cannot exceed ${m.max_value}${isP ? u : ''}.` : 0;
  return e ? { error: e } : { val: r4(v) };
}

const mkPrompt = (p, b, pk, f) =>
  `Update the ${p} goals for ${b} in ${pk}. Focus on ${f}. Read the plan I attach (CSV, Excel or board deck), match owners and show proposed changes and any gap to the team target. Keep unrelated goals intact. Wait for my approval before saving.`;

export const buildBulkEditPrompt = (o = {}) => {
  const ml = o.metricLabel || 'Closed won', sl = o.sliceLabel || '';
  return mkPrompt(o.periodLabel || '', o.pipelineLabel || '', o.packageLabel || 'Sales Analytics', o.isDimensionSlice ? `${sl} · ${ml}` : o.isOtherMetricSlice ? sl : ml);
};

export const buildGoalsCsv = (rows = []) =>
  [['Period', 'Pipeline', 'Metric', 'Scope', 'Member', 'Amount', 'Unit'], ...rows]
    .map((r) => r.map((c) => `"${String(c ?? '').replace(/"/g, '""')}"`).join(',')).join('\r\n');

function calcRecon(add, hm, t, rv, rts, gE, gL = gE) {
  const ns = new Map();
  if (!add) return [ns, NONE, t];
  if (hm && rts.length) {
    const w = (n) => {
      if (n[3]) return gL(n);
      const as = sumN(n[5].map(w)), ex = gE(n);
      ns.set(n[0], [ex, as, sub(ex, as), ex ?? as]);
      return ex ?? as;
    };
    const tot = sumN(rts.map(w));
    return [ns, HIER, t ?? tot, 0, tot, sub(t, tot)];
  }
  const rs = rv.filter((v) => v != N), s = sumN(rs), d = sub(t, s);
  return [ns, rs.length ? RPS : NONE, t ?? s, rs.length, s, d, d != N && s ? (d / s) * 100 : N];
}

export function computeReconciliation({ isAdditive = 1, hierarchyMode, explicitTeam = N, repValues = [], hierarchyRoots = [], getNodeExplicit: gE = f0, getLeafValue: gL = f0 } = {}) {
  const wr = (n) => (Array.isArray(n) ? n : [n.nodeKey, 0, 0, !!n.isLeaf, 0, (n.children || []).map(wr), n]);
  const [raw, mode, effectiveTarget, assignedCount = 0, s = N, d = N, p = N] =
    calcRecon(isAdditive, hierarchyMode, explicitTeam, repValues, hierarchyRoots.map(wr), (n) => gE(n[6] || n), (n) => gL(n[6] || n));
  const h = mode === HIER;
  return { mode, effectiveTarget, assignedCount, assignedSum: h ? N : s, bufferAmount: h ? N : d, bufferPct: h ? N : p, managerRollupTotal: h ? s : N, orgBufferAmount: h ? d : N, nodeStats: new Map([...raw].map(([k, [explicit, autoSum, bufferDelta, effective]]) => [k, { explicit, autoSum, bufferDelta, effective }])) };
}

export function createGoalsDrawer(doc, mountEl, o = {}) {
  // Hot bindings first so esbuild assigns 1-char minified slots in the full IIFE bundle.
  let Z = null, render, view, ad, sl, per, met, u0, ow, data, exp, isDemo, canEd, isVw, hier;
  const put = (n, k, r) => (n[r ? 'replaceChildren' : 'append'](...k.flat(3).filter(Boolean)), n);
  const el = (t, c, ...k) => put(dEl(doc, t, '', c, attrs(k)), k);
  const div = (c, ...k) => el('div', c, ...k), sp = (c, ...k) => el('span', c, ...k);
  const sa = (n, k, v) => (v == Z ? n.removeAttribute(k) : n.setAttribute(k, String(v)));
  const sv = (t, a, ...k) => { const x = doc.createElementNS('http://www.w3.org/2000/svg', t); t[0] === 's' && sa(x, AH, true); for (const p in a) sa(x, p, a[p]); return put(x, k); };
  const ic = (i) => sv('svg', { class: `gd-ic gd-i-${i}`, viewBox: '0 0 20 20' }, sv(PTH));
  const btn = (c, fn, ...k) => { const x = put(dBtn(doc, '', c, attrs(k)), k); on(x, CLK, (e) => blockBad(e) || fn(e)); return x; };
  const qs = (s, r = mountEl) => r.querySelector(s), staged = new Map(), base = new Map();
  const val = (k) => (staged.has(k) ? staged.get(k)[0] : base.get(k) ?? Z);
  const fmt = (v, u = u0, short = false) => formatGoalAmount(v, u, { short, symbol: sym });
  const ck = (dt = TM, dk = '', dv = '', p = per, m = met) => changeKey(p, pip, m, dt, dk, dv);
  const ckT = (p = per, m = met) => ck(TM, '', '', p, m), go = (v, f) => { view = v; render(f); };
  const [SL, SM, LN, M2, BW, AL, INP, MN, LK] = 'slice|small muted|line|meta|between|aria-label|input|mono|link'.split('|');
  const cl = (n, c, v) => n.classList.toggle(c, !!v), tc = (n, s) => n && (n.textContent = s);
  let open, hero, tree = [], seq = 0, loading, lErr, sErr, busy, savedV;
  let prev, showAll, q, seeded, gd, un, tTid, toastEl, perL, pip, pipL, metL, add0, nPer, nPerL, isMo, mRows = [], mRoll, ms, ds, od, vers, pLbl;
  const win = doc.defaultView || globalThis, sym = cSym(o), branches = new Set(), bTids = new Set();
  const req = { period: o.initialPeriod ?? Z, pipeline_id: o.initialPipelineId ?? Z, metric: o.initialMetric || CW, package_name: o.packageName || 'sales_analytics', include_all_owners: false };

  const qsa = (s, r = mountEl) => [...r.querySelectorAll(s)];
  const inert = (n, v) => n && (sa(n, 'inert', v ? '' : Z), n.inert = !!v);
  const badInp = () => qs(BI), byK = (k) => qsa('[data-key]').find((x) => x.dataset.key === k);
  const ico = (i, l, fn) => btn('icon', fn, { [AL]: l, title: l }, ic(i));
  const tx = (c, l, ph, v = '', a) => el(INP, c, { [AL]: l, autocomplete: 'off', spellcheck: 'false', placeholder: ph, value: v, ...a });
  const cols = (c, ...xs) => div(c + ' columns', xs.map((x) => sp(0, x)));
  const sel = (nm, xs, v, fn) => {
    const grps = new Map(), mkO = (i) => {
      const [k, l] = Array.isArray(i) ? i : i.trim ? [i, i] : [i.period ?? i.pipeline_id ?? i.id ?? i.metric ?? '', i.label];
      return el('option', 0, { value: k, ...(k + '' === (v ?? '') + '' && { selected: '' }) }, l || k);
    };
    const hasG = xs.some((i) => i && typeof i === 'object' && !Array.isArray(i) && i.group);
    let opts;
    if (hasG) {
      for (const i of xs) { const g = i.group || ''; (grps.get(g) || grps.set(g, []).get(g)).push(mkO(i)); }
      opts = grps.size > 1 ? [...grps].map(([g, os]) => (g ? el('optgroup', 0, { label: g }, os) : os)) : [...grps.values()].flat();
    } else opts = xs.map(mkO);
    const x = el('select', 0, { [AL]: nm }, opts);
    on(x, 'change', () => fn(x.value));
    return el(LBL, 'select context', sp(M2, nm), x, ic(2));
  };

  const tHost = () => o.toastHost || (toastEl ||= doc.body && (qs('.' + TH, doc) || doc.body.appendChild(div(TH, { role: STAT, ...LIVE }))));
  const toast = (m, t = 2200) => { const h = tHost(); if (!h) return; clearTimeout(tTid); put(h, [div('fo-gd-toast', ic(6), m)], 1); tTid = setTimeout(() => put(h, [], 1), t); tTid?.unref?.(); };
  const copy = async (s, ok) => toast((await copyTextToClipboard(doc, s)) ? ok : 'Clipboard unavailable');
  const errBar = (m, fn) => div('errbar', sp(0, m), btn(LK, fn, 'Retry'));

  const clr = (all) => { gd = un = Z; sErr = ''; all && staged.clear(); };
  const demoMsg = (r) => (o.onDemoGuardrail ? o.onDemoGuardrail(r) : toast('Public demo is read-only · Connect HubSpot to edit goals', 2600));
  const editOr = (tag, fn) => () => (isDemo ? demoMsg(tag) : canEd && fn());
  const fmt0 = (v, u) => (v != Z ? fmt(v, u) : '');
  const mGet = (k = met) => ms.find((x) => x.metric === k) || { metric: k, label: metL || k, unit: u0 || '$', is_additive: u0 !== '%' };
  const stage = (k, v, cm = Z) => { const n = num(v); n === (base.get(k) ?? Z) && !cm ? staged.delete(k) : staged.set(k, [n, cm]); un = Z; sErr = ''; };

  const oSt = (x) => {
    const k = x[0], e = staged.get(k);
    return e ? (e[1] === RVH ? [k, x[6], x[6] != Z] : [k, e[0]]) : [k, base.get(k) ?? Z, x[4] && base.has(k)];
  };
  const oVis = (x) => showAll || x[3] || oSt(x)[1] != Z;
  const dimRows = (dt, dk) => { const p = ck(dt, dk), r = []; for (const k of new Set([...base.keys(), ...staged.keys()])) { const dv = k.startsWith(p) && k.slice(p.length), v = dv ? val(k) : Z; v != Z && r.push([dv, k, v]); } return r; };
  const askGuard = (fn, act = DSC) => (!staged.size && !badInp() ? fn() : (gd = [fn, act, qsa(BI).map((x) => [x.dataset.key, x.value])], render(), foc(qs('.guard button'))));
  const keepEdit = () => { const bad = gd[2]; gd = 0; render(); for (const [k, raw] of bad) { const x = byK(k); x && (x.value = raw, x.dispatchEvent(new win.Event(INP, { bubbles: 1 })), foc(x)); } };
  const undoStage = (k, cap, cm) => { const pv = staged.get(k); stage(k, Z, cm); un = [k, pv, cap]; render(); };

  const sync = () => {
    const rv = ow.map((x) => oSt(x)[1]).filter((v) => v != Z), k0 = ck(), tVal = val(k0);
    const [ns, mode, eff, n, s, d, pct] = calcRecon(add0, hier, tVal, rv, tree, (nd) => val(nd[4]));
    const inv = !!badInp(), sb = qs('.save');
    if (view === TM) {
      const pr0 = hero.provenance || {}, smp = hero.is_sample, st0 = hero.sample_target, pr = qs('.source'), msEl = qs('.measure');
      const [pt, ok] = tVal == Z
        ? [smp && eff == Z ? 'Sample — not saved' : eff != Z ? 'Sum of quotas' : staged.has(k0) ? 'Target removed' : 'No target']
        : staged.has(k0) ? ['Edited']
        : pr0.label ? [pr0.label, pr0.is_confirmed ?? pr0.kind === 'confirmed'] : ['Confirmed', 1];
      tc(pr, pt); cl(pr, 'ok', ok);
      const hm = mode === HIER && s != Z, uw = `of ${pl(n, REP)}`, sg = d > 0 ? '+' : '';
      put(qs('.recon'), !hm && mode !== RPS ? [] : [
        sp(MT, tVal == Z ? (hm ? 'Org target uses manager rollups' : `Team target uses the sum ${uw}`) : hm ? 'Manager rollup' : `Sum ${uw}`),
        sp(MN, fmt(s)),
        tVal != Z && [sp('sep', '·'), sp(MT, (hm ? 'Org' : TL) + ' buffer'), sp(`${MN} ${d < 0 ? 'risk' : 'good'}`, `${sg}${fmt(d)}${hm ? '' : ` (${pct < 0 ? '−' : sg}${Math.abs(pct || 0).toFixed(1)}%)`}`)],
      ], 1);
      const mv = eff ?? (smp ? num(st0) : Z), ac = hero.actual, av = num(ac?.value), lb = `${fmt(av, u0, 1)} ${ac?.verb || (met === CW ? 'won' : 'actual')}`;
      if (av == Z || !mv) put(msEl, [sp(M2, av != Z ? lb : 'No actuals yet')], 1);
      else {
        const lit = Math.round(av / mv * 40), g = sv('svg', { viewBox: '0 0 200 26', preserveAspectRatio: NONE });
        for (let i = 0; i < 40; i++) g.append(sv('rect', { x: 1 + i * 5, ...(i < lit && { class: 'lit' }) }));
        put(msEl, [div(BW, sp(SM, lb), sp(`${MN} good`, `${Math.round(100 * av / mv)}%`)), g], 1);
      }
      qs('.num.big').placeholder = smp && eff == Z ? fmt(st0 ?? 5e6) : eff != Z ? ASUM : ST;
      tc(qs('.repcount'), rv.length ? `${rv.length} set` : 'None set · Optional');
      if (mRows.length) {
        const mv0 = mRows.map((x) => val(x[0])).filter((v) => v != Z), mSum = sumN(mv0);
        tc(qs('.mocount'), mv0.length === 3 && mSum != Z ? `${fmt(mSum, u0, 1)} · 3/3 mo` : mv0.length ? `${mv0.length} of 3 set` : 'Optional');
        const mrEl = qs('.morecon');
        if (mrEl) {
          const dM = tVal != Z && mSum != Z ? sub(tVal, mSum) : Z;
          put(mrEl, mv0.length === 3 && (tVal == Z || (mRoll && !staged.has(k0)))
            ? [sp(MT, '3 months sum to'), sp(MN, fmt(mSum)), sp('sep', '·'), sp('good', `Rolls up to ${perL}`)]
            : mv0.length && tVal != Z
              ? [sp(MT, `Sum of ${pl(mv0.length, 'month')}`), sp(MN, fmt(mSum)), sp('sep', '·'), sp(dM === 0 ? 'good' : dM < 0 ? 'risk' : MT, dM === 0 ? 'Matches quarter' : dM > 0 ? `${fmt(dM)} unallocated` : `+${fmt(Math.abs(dM))} above quarter`)]
              : mv0.length
                ? [sp(MT, `${pl(mv0.length, 'month')} set (`), sp(MN, fmt(mSum)), sp(MT, `) · set all 3 to roll up to ${perL}`)]
                : [sp(MT, `Set all 3 months to roll up into ${perL}, or open a month for rep quotas.`)], 1);
        }
      }
      for (const row of qsa('.treeline')) {
        const st = ns.get(row._k);
        if (st) {
          const [ex, as, bf] = st, inp = qs(INP, row);
          tc(qs('.auto', row), ex == Z ? ASUM : bf != Z ? `${bf >= 0 ? '+' : ''}${fmt(bf, u0, 1)} buffer` : 'Set');
          inp.placeholder = fmt(as, u0, 1);
          sa(inp, 'aria-description', ex == Z ? `Automatic sum ${fmt(as)}` : 'Explicit manager target');
        }
      }
    }
    tc(qs('.state'), inv ? 'Check the highlighted value' : staged.size ? 'Unsaved changes' : '');
    for (const x of qsa('.contexts select,.tools input')) x.disabled = inv;
    sb && canEd && (sb.disabled = inv || busy || (eff == Z && !staged.size));
    un || qs('.undo')?.remove();
  };

  const field = (k, label, c, hsD, cur = val(k), clrB, bdg, hsA) => {
    const m = mGet(k.split(SEP)[2]), u = m.unit, hid = 'gd-w-' + (++fid), big = c !== CELL;
    const x = tx('num ' + c, label, big ? ST : '—', fmt0(cur, u), { 'data-key': k, 'aria-describedby': hid }), hp = sp('feedback', { id: hid, ...LIVE });
    const box = div('field ' + c, x, big && ic(13), hp);
    if (!canEd) {
      x.readOnly = true;
      const blk = (e) => (e.type[0] === 'b' || (e.key.length === 1 && !e.metaKey && !e.ctrlKey)) && (pd(e), demoMsg('edit_input'));
      on(x, 'beforeinput', blk); on(x, KD, blk);
      return box;
    }
    let st = x.value, f1, bad;
    const rev = () => {
      const p = parseGoalInput(x.value, { ...m, symbol: sym }), fm = fmt0(p.val, u), msg = p.error || (p.val != Z && x.value !== fm ? `→ ${fm}` : '');
      bad = !!p.error; sa(x, AINV, bad); tc(hp, msg);
      cl(box, 'invalid', bad); cl(box, FLD, msg);
      bad || stage(k, p.val, p.val == Z && hsD ? TMB : Z);
      clrB && (clrB.hidden = !x.value);
      bdg && (bdg.hidden = bad || p.val !== hsA);
      sync();
    };
    on(x, PD, () => { f1 = doc.activeElement !== x; });
    on(x, 'focus', () => { bad || (st = x.value); x.select?.(); });
    on(x, CLK, () => { f1 && x.selectionStart === x.selectionEnd && x.select?.(); f1 = 0; });
    on(x, INP, rev);
    on(x, 'blur', () => {
      if (bad) return;
      x.value = fmt0(val(k), u); tc(hp, '');
      const t = setTimeout(() => { bTids.delete(t); hp.textContent || cl(box, FLD, 0); }, o.blurClearDelayMs ?? 250);
      t?.unref?.(); bTids.add(t);
    });
    on(x, KD, (e) => e.key === ENT ? (pd(e), x.blur?.()) : e.key === ESC && (e.stopPropagation(), x.value = st, rev(), x.blur?.()));
    return box;
  };

  const subHead = (backL, backFn, tail, title, right, ...more) => [
    btn('back', backFn, ic(0), `Back to ${backL}`),
    tail != Z && div(SUBC, `${perL}  ·  ${pipL}  ·  ${tail}`),
    right ? div(`${BW} heading`, el('h2', 'title', title), right) : el('h2', 'title', title),
    more,
  ];
  const openAdd = (m, t, k) => (isDemo ? demoMsg('add_target') : canEd && (ad = [view, m ? 0 : 1, m ? t : t ? `${t}|${k}` : '', '', ''], go(ADD)));
  const bulkText = () => mkPrompt(perL || per, pipL || pip || '', pLbl, prev === SL ? (sl[0] ? sl[3] : `${sl[3]} · ${metL}`) : metL);
  const reload = () => load();

  const commit = async (rv = Z) => {
    if (busy) return;
    if (isDemo) return demoMsg(rv ? RST : 'save');
    if (!canEd || (!rv && badInp())) return;
    if (!rv && !staged.size) return closeNow(), toast('Goals are up to date');
    busy = 1; savedV = Z; clr(); render();
    try {
      const res = await o.saveSlice?.({ action: rv ? RST : 'save', ...(rv ? { restore_version: rv } : { changes: wireAll(staged) }), active_context: { ...req } });
      if (!res || res.ok === false) throw new Error(res?.error || 'Could not save goals.');
      savedV = res.version ?? (vers[0]?.version || 0) + 1;
      clr(1); res.drawer && apply(res.drawer); render();
      await o.onAfterSave?.({ version: savedV, restoredFrom: rv, drawer: res.drawer || data });
      closeNow();
      toast(`${rv ? 'Restored as' : 'Goals saved ·'} v${savedV} · Dashboard refreshed`, o.toastDurationMs ?? 2800);
    } catch (e) { busy = 0; sErr = errDetail(e, 'Could not save goals. Your draft is still here.'); render(); }
  };

  const syncSplit = () => {
    const sc = o.splitContainer, sd = o.sideEl, ov = open && !isVw;
    sc && (cl(sc, 'is-open', open), cl(sc, 'is-viewer', open && isVw));
    sd && (inert(sd, ov), sa(sd, AH, ov ? true : Z));
  };

  render = (fk = Z) => {
    if (!open) return;
    syncSplit();
    const t0 = qs('.scroll')?.scrollTop || 0, isM = view === TM || view === SL;
    const hb = (canEd || isDemo) && isM && btn(`${QT} ${HI}`, () => { prev = view; go(HI); }, ic(7), 'History');
    const mast = div('mast', el('h1', 'brand', { tabindex: -1 }, sv('svg', { class: 'gd-logo', viewBox: '0 0 16 21' }, sv(PTH, { class: 'p1' }), sv(PTH, { class: 'p2' })), 'Goals'), sp(`${SM} package`, pLbl), sp('push'), !canEd && data && sp(`${M2} ${LN}`, ic(12), (isDemo ? 'Demo · ' : '') + 'View only'), hb, ico(4, CG, closeReq));

    let kids;
    if (!data) kids = [loading ? div('loading', 'Loading goals…') : errBar(lErr, reload)];
    else if (isVw) {
      const tt = data.team_target, vq = data.viewer_quota, tv = tt?.formatted || fmt0(tt?.effective);
      const col = (l, v) => div(0, sp(MT, l), div('num viewerNum', v));
      kids = [
        div(SUBC, `${perL}   ·   ${pipL}   ·   ${metL}`),
        div('private' + (tv ? '' : ' single'), tv && col(TTR, tv), col('Your quota', vq?.formatted || fmt(vq?.amount))),
        div(`${BW} viewerBottom`, sp(LN, ic(12), 'Only your own quota is visible.'), sp(M2, data.viewer_name || '')),
      ];
    } else if (view === HI) {
      kids = subHead('goals', () => go(prev), metL, 'Version history', 0,
        el('p', SM, 'Restore a full plan as a new version. Older versions stay available.'),
        vers.slice(0, 5).map((v, i) => {
          const vn = v.version;
          return div('version row', sp(MN, `v${vn}`), div(0, sp(MD, `${v.date_label || ''} · ${v.actor_name || ''}`), div(SM, `via ${v.via_channel || 'drawer'}`)), sp(MN, fmt(v.active_slice_target)), (v.is_current ?? !i) ? sp('good small', 'Current') : btn(LK, editOr('restore_version', () => askGuard(() => commit(vn), `Restore v${vn}`)), 'Restore', ic(7)));
        }),
        !vers.length && div(EMP, 'No saved versions yet.'),
      );
    } else if (view === 'bulk') {
      const ta = el('textarea', 'draft', { [AL]: 'Claude prompt' }, bulkText());
      const send = !isDemo && o.sendMessage, cp = (c) => btn(c, () => copy(ta.value, 'Prompt copied'), ic(8), 'Copy prompt');
      kids = subHead('goals', () => go(prev), Z, BE, 0,
        el('p', MT, 'Attach a spreadsheet or board deck in chat. Review the changes before saving.'),
        ta,
        div(BW, send ? cp(QT) : sp(SM, 'Paste in Claude chat with your file attached'), send ? btn(PR, async () => {
          let d; try { d = (await send(ta.value))?.delivery; } catch {}
          const pm = 'Prompt copied — paste in chat', m = { sent: 'Sent to Claude', copied: pm, manual: 'Copy the prompt above and paste in Claude' }[d];
          m ? toast(m) : copy(ta.value, pm);
        }, 'Send to Claude', ic(15)) : cp(PR)),
      );
    } else if (view === SL) {
      const [slM, slT, slK, slL] = sl, k0 = ckT(per, slT), v0 = val(k0);
      const rows = slM ? (v0 != Z ? [[TL, k0]] : []) : dimRows(slT, slK);
      kids = subHead(TR, () => { exp = SCLS; go(TM); }, slM ? TL : metL, slL, btn(LK, () => openAdd(slM, slT, slK), ic(5), AT),
        cols(SL, slM ? 'Scope' : slL, 'Target', ''),
        rows.map(([lbl, k]) => div('row slice', sp(MD, lbl), field(k, `${lbl} target`, CELL), ico(17, `Delete ${lbl}`, editOr('delete_slice', () => undoStage(k, `${lbl} removed`))))),
        !rows.length && div(EMP, 'No targets in this slice.'),
      );
    } else if (view === ADD) {
      const [aFr, aDim] = ad, oms = ms.filter((m) => m.metric !== met);
      const dd = aDim && (ds.find((d) => d[0] === ad[2]) || ds[0] || ['segment|', 'Segment', 'segment', '', []]);
      const [did, dl, dt, dk, vs] = dd || [];
      if (dd) { ad[2] = did; vs.includes(ad[3]) || (ad[3] = vs.find((x) => val(ck(dt, dk, x)) == Z) || vs[0] || ''); }
      else ad[2] ||= (oms.find((m) => val(ckT(per, m.metric)) == Z) || oms[0])?.metric || 'pipeline_created';
      const tM = aDim ? met : ad[2], mr = mGet(tM), u = mr.unit, k = aDim ? ck(dt, dk, ad[3]) : ckT(per, tM), exV = val(k), ex = exV != Z;
      const back = () => go(aFr), setA = (i, v) => { ad[i] = v; while (++i < 5) ad[i] = ''; render(); }, tip = sp(SM, ex && `Already set at ${fmt(exV, u)}`);
      let pv, inp;
      const subB = btn(PR, () => {
        sl = [!aDim, aDim ? dt : tM, aDim ? dk : '', aDim ? dl : mr.label];
        if (!ex) { if (pv?.val == Z) return foc(inp); stage(k, pv.val); }
        go(SL, ex ? k : Z); ex || toast('Target added to draft');
      }, ex ? 'Edit existing target' : AT, ic(ex ? 13 : 5));
      if (!ex) {
        inp = tx('newAmount num', 'Target value', mr.placeholder || '$500,000', ad[4]);
        const chk = () => {
          pv = parseGoalInput(inp.value, { ...mr, symbol: sym }); ad[4] = inp.value;
          tc(tip, pv.error || (pv.val != Z ? `→ ${fmt(pv.val, u)}` : ''));
          tip.className = 'small ' + (pv.error ? 'risk' : MT); sa(inp, AINV, !!pv.error);
          subB.disabled = pv.val == Z || (aDim && !ad[3]);
        };
        on(inp, INP, chk); on(inp, KD, (e) => e.key === ENT && (pd(e), subB.click())); chk();
      }
      kids = subHead(aFr === SL ? sl[3] : TR, back, aDim ? metL : TL, AT, 0,
        div('switch', [[1, 'Dimension'], [0, METL]].map(([v, l]) => btn(v === aDim ? 'selected' : '', () => setA(1, v), l))),
        div('newrow', sel(aDim ? 'CRM field' : METL, aDim ? ds : oms, ad[2], (g) => setA(2, g)), aDim && sel('Value', vs, ad[3], (v) => setA(3, v)), !ex && el(LBL, 'amountWrap', sp(M2, `Target (${{ '#': 'count', '%': '%' }[u] || sym})`), inp)),
        div(`${BW} addFoot`, tip, div(LN, btn(LK, back, 'Cancel'), subB)),
      );
    } else {
      const chips = [], seen = new Set(), isHs = (x) => x?.provenance?.kind === HS, ct = data.catalogs || {};
      const tl = hero.label || (hier && met === CW ? 'Org target' : met === CW ? TTR : `${metL} target`);
      for (const [id, dl, dt, dk] of [...ds, ...od]) {
        if (!seen.has(id) && seen.add(id)) { const n = dimRows(dt, dk).length; n && chips.push([0, dt, dk, dl, n]); }
      }
      for (const m of ms) { const k = m.metric; k !== met && val(ckT(per, k)) != Z && chips.push([1, k, '', m.label || k, 1]); }
      const fold = (k, mark, lbl, det, bodyFn) => {
        const isO = exp === k;
        return div('ruled', btn('fold', () => { exp = isO ? '' : k; q = ''; render(); }, { [AEXP]: isO }, ic(mark), sp(MD, lbl), sp(`${SM} push` + (!det ? ' repcount' : ''), det), ic(isO ? 3 : 2)), isO && bodyFn());
      };
      let sec;
      if (hier) {
        const pane = div('orglist scroll');
        const addN = (n, lvl) => {
          const [nk, name, role, lf, key, kids0] = n, isO = branches.has(nk), [pn, seg] = splitPersonLabel(name, role);
          const lbl = div(`${LN} nodeLabel`, createAvatar(doc, pn, { sm: true }), div('nodeTxt', sp(0, pn), !lf && seg && sp(SM, seg)));
          const tog = lf ? lbl : btn(`${LN} treeBtn`, () => { isO ? branches.delete(nk) : branches.add(nk); render(); }, { [AEXP]: isO }, ic(isO ? 2 : 1), lbl);
          tog.style.paddingLeft = `${Math.min(5, lvl) * 14 + (lf ? 21 : 0)}px`;
          const row = div('row treeline', tog, sp(`auto ${M2}`), field(key, `${pn} quota`, CELL));
          lf || (row._k = nk);
          pane.append(row);
          if (!lf && isO) for (const c of kids0) addN(c, lvl + 1);
        };
        for (const r of tree) addN(r, 0);
        const tmBtn = o.onOpenTeam && (!o.canOpenTeam || o.canOpenTeam()) && (canEd || isDemo) && btn(`${LK} push`, () => askGuard(() => { closeNow(); o.onOpenTeam(); }, 'Leave unsaved goals'), isDemo ? 'View team' : 'Manage team', ic(1));
        sec = div(`ruled ${HIER}`, div(`${LN} treeHead`, ic(16), el('h2', 0, 'Org quotas'), tmBtn || sp(`push ${SM}`, 'Leave a manager blank to use the sum.')), tmBtn && el('p', `${SM} treeHint`, 'Leave a manager blank to use the sum.'), pane);
      } else {
        sec = fold(RPS, 10, 'Rep quotas', '', () => {
          const tot = data.total_owner_count || ow.length, ul = div('replist scroll');
          const srch = el(INP, 'filter', { [AL]: 'Search reps', type: 'search', placeholder: 'Find a rep', value: q });
          const cb = el(INP, 0, { type: 'checkbox' }); cb.checked = !!showAll;
          const fill = () => {
            const term = q.toLowerCase().trim(), vis = ow.filter((x) => oVis(x) && x[1].toLowerCase().includes(term));
            put(ul, vis.length ? vis.map((x) => {
              const [k, v, hs] = oSt(x), nm = x[1], hd = x[5];
              const cb0 = ico(4, `Clear ${nm}`, editOr('clear_rep', () => { const rv = hd && !oSt(x)[2] && x[6] != Z; undoStage(k, `${nm} ${rv ? 'reverted to HubSpot' : 'cleared'}`, rv ? RVH : hd ? TMB : Z); }));
              cb0.hidden = v == Z;
              const bdg = hs && sp(`import ${M2}`, 'HubSpot');
              return div('rep row', div(LN, createAvatar(doc, nm, { sm: true }), sp(0, nm), bdg), sp(`${MN} prior`, fmt(x[2], u0, 1)), field(k, `${nm} quota`, CELL, hd, v, cb0, bdg, x[6]), div('remove', cb0));
            }) : [div(EMP, 'No matching owners. Try a different name.')], 1);
            ul.scrollTop = 0;
          };
          on(srch, INP, () => { q = srch.value; fill(); });
          on(cb, 'change', () => { req.include_all_owners = showAll = cb.checked; showAll && ow.length < tot ? reload() : fill(); });
          fill();
          return div('repbody', div(`${BW} tools`, tot > 10 || ow.length > 10 ? el(LBL, 'find', ic(14), srch) : sp(0), el(LBL, `${LN} ${SM}`, cb, 'Show all HubSpot owners')), cols(REP, 'Rep', isMo ? 'Prior mo' : 'Prior Q', 'Quota', ''), ul);
        });
      }
      const nLbl = isMo ? 'Next month' : 'Next quarter';
      const moFold = mRows.length && fold('months', 19, 'Monthly breakdown', '', () => {
        const ul = div('molist');
        put(ul, mRows.map((x) => {
          const [k, sL, fL, actV, hsI, hd, hsA] = x;
          const bdg = hsI && sp(`import ${M2}`, 'HubSpot');
          const opB = ico(1, `Open ${fL} quotas`, () => askGuard(() => load({ period: fL }), 'Leave unsaved goals'));
          return div('mo row', div(LN, sp(MD, sL), sp(SM, fL), bdg), sp(`${MN} prior`, fmt(actV, u0, 1)), field(k, `${fL} target`, CELL, hd, val(k), Z, bdg, hsA), div('remove', opB));
        }), 1);
        return div('mobody', cols('mo', 'Month', 'Actual', 'Target', ''), ul, div('morecon'));
      });
      if (moFold) { const mc = qs('.repcount', moFold); if (mc) mc.className = `${SM} push mocount`; }
      kids = [
        div('contexts', [
          ['Period', ct.periods || [[per, perL]], per, 'period'],
          ['Pipeline', ct.pipelines || [[pip ?? '', pipL]], pip ?? '', 'pipeline_id'],
          [METL, ms, met, 'metric'],
        ].map(([l, xs, v, k]) => sel(l, xs, v, (x) => { exp = q = ''; un = Z; view = TM; load({ [k]: x || Z }); }))),
        div('hero', div(`${BW} heroLabel`, el('h2', 0, tl), sp('source')), div('baseline', field(ck(), tl, 'big', isHs(hero)), div('measure')), div('recon')),
        nPer && div(`next ${BW}`, div(LN, ic(19), sp(MD, nLbl), sp(M2, nPerL)), field(ckT(nPer), `${nLbl} ${nPerL}`, 'secondary', isHs(data.next_quarter))),
        moFold,
        sec,
        fold(SCLS, 11, 'Other slices', chips.length ? pl(chips.length, 'group') : 'None set', () => div('chips', chips.map(([m, t, k, l, n]) => btn('chip', () => { sl = [!!m, t, k, l]; go(SL); }, l, sp(MN, n), ic(1))), btn(`${LK} ${ADD}`, () => openAdd(), ic(5), AT))),
      ];
    }

    const body = div('body', isDemo && div('demoBar', 'Public demo preview · Connect HubSpot to edit and save goals.'), lErr && data && errBar(lErr, reload), sErr && errBar(sErr, () => commit()), kids);
    const ft = data && (gd ? div('foot guard', sp(MD, 'Discard unsaved changes?'), btn(`${LK} push`, keepEdit, 'Keep editing'), btn('danger', () => { const fn = gd[0]; clr(1); fn(); }, gd[1] || DSC))
      : busy ? div('foot confirmation', { role: STAT }, ic(18), savedV != Z ? `Saved · v${savedV}` : 'Saving…', sp(`push ${MT}`, savedV != Z ? 'Refreshing dashboard…' : 'Updating plan…'))
      : isM && !isVw && div('foot', btn(QT, () => {
        const rows = [], push = (sc, mem, v, p = perL, ml = metL, u = u0) => v != Z && rows.push([p, pipL, ml, sc, mem, v, u]);
        if (view === SL) {
          if (sl[0]) { const mr = mGet(sl[1]); push(TL, '', val(ckT(per, sl[1])), perL, mr.label, mr.unit); }
          else for (const [dv, , v] of dimRows(sl[1], sl[2])) push(sl[3], dv, v);
        } else {
          push(TL, '', val(ck())); nPer && push(TL, '', val(ckT(nPer)), nPerL);
          for (const x of mRows) push(TL, '', val(x[0]), x[2]);
          if (hier) { const w = (n) => { push(n[3] ? 'Rep' : 'Manager', n[1], val(n[4])); n[5].forEach(w); }; tree.forEach(w); }
          else for (const x of ow) push('Rep', x[1], oSt(x)[1]);
        }
        copy(buildGoalsCsv(rows), 'CSV copied');
      }, ic(8), 'Copy CSV'), btn(QT, editOr('bulk_edit', () => {
        prev = view; go('bulk');
        const text = bulkText();
        doc.dispatchEvent(new win.CustomEvent('forkops:chat-draft', { detail: { text, method: 'ui/message', params: { role: 'user', content: [{ type: 'text', text }] } } }));
      }), ic(15), BE), sp('push state', LIVE), btn(`${PR} save`, () => commit(), 'Save & refresh', ic(9))));
    const uEl = un && isM && div('undo', un[2], btn(LK, () => { un[1] ? staged.set(un[0], un[1]) : staged.delete(un[0]); un = Z; render(); }, 'Undo'));
    const sheet = el('section', 'sheet' + (!isVw && view === TM && (exp === RPS || hier) ? ' long' : ''), { [AL]: 'Goals' }, mast, body, uEl, ft);
    if (busy || gd) for (const n of [body, mast, uEl]) inert(n, 1);
    cl(mountEl, 'fo-gd', 1); mountEl.hidden = false; put(mountEl, [sheet], 1);
    data && !isVw && sync();
    const sc = qs('.scroll'); sc && t0 && (sc.scrollTop = t0);
    if (fk) { const n = byK(fk); n && (foc(n), n.select?.(), n.scrollIntoView?.({ block: 'nearest' })); }
    o.onHeightChange?.();
  };

  const apply = (d) => {
    data = d; const a = d.active || {}, os = d.other_slices || {}, ct = d.catalogs || {}, nq = d.next_quarter || {};
    hero = d.hero || {}; isDemo = !!d.demo_public; canEd = !!d.can_edit && !isDemo; isVw = !canEd && !isDemo;
    ms = ct.metrics || []; ds = (ct.dimensions || []).map(dT); vers = d.versions || [];
    met = a.metric || CW; const dm = ms.find((x) => x.metric === met) || {};
    per = a.period || ''; perL = a.period_label || per; pip = a.pipeline_id ?? Z; pipL = a.pipeline_label || pip || '';
    isMo = a.period_unit === 'month' || (!!per && !/\bQ[1-4]\b/i.test(per) && /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b/i.test(per));
    mRoll = hero.provenance?.kind === 'monthly_rollup';
    metL = a.metric_label || dm.label || met; u0 = a.unit || dm.unit || '$'; add0 = a.is_additive ?? dm.is_additive ?? u0 !== '%';
    nPer = nq.period || a.next_period; nPerL = nq.period_label || a.next_period_label || '';
    if (d.package_name) req.package_name = d.package_name;
    pLbl = d.package_label || o.packageLabel || req.package_name.replace(/(^|_)(\w)/g, (_, x, b) => (x && ' ') + b.toUpperCase());
    Object.assign(req, { period: per, pipeline_id: pip, metric: met });
    base.clear();
    const sb = (k, v) => (v = num(v)) != Z && base.set(k, v);
    sb(ck(), hero.explicit_target); nPer && sb(ckT(nPer), nq.explicit_target);
    mRows = (d.monthly_breakdown?.months || []).map((x) => {
      const k = ckT(x.period);
      sb(k, x.explicit_target);
      return [k, x.label || x.period, x.full_label || x.period, x.actual, x.provenance?.kind === HS && !x.is_tombstoned, !!x.has_hubspot_default, num(x.hubspot_amount)];
    });
    ow = (d.owners || []).map((x) => { const dn = x.display_name, r = '' + (x.email || x.owner_id || dn || ''), k = ck(REP, '', r); sb(k, x.quota ?? x.effective_quota); return [k, dn || r, x.prior_q_actual, x.is_active_default !== false, x.source === HS && !x.is_tombstoned, x.has_hubspot_default, num(x.hubspot_amount)]; });
    od = (os.dimensions || []).map((g) => { const t = dT(g); for (const x of g.rows || []) sb(ck(t[2], t[3], x.dimension_value || ''), x.amount); return t; });
    for (const m of os.other_metrics || []) sb(ckT(per, m.metric), m.amount);
    tree = buildTree(d.hierarchy, ck, sb, branches, seeded);
    if (tree.length) seeded = 1;
    hier = !!(d.supports_hierarchy && tree.length && add0);
  };
  const focusFor = (w) => (w && !isVw ? (w === TM ? ck() : w === 'next' && nPer ? ckT(nPer) : w === RPS ? ow.find(oVis)?.[0] ?? Z : Z) : Z);
  const load = async (r, fw) => {
    const id = ++seq; r && Object.assign(req, r); loading = 1; lErr = ''; open && render();
    let res;
    try { res = await o.fetchDrawer({ ...req }); } catch (e) { if (id === seq) lErr = errDetail(e, 'Could not load goals.'); }
    if (id === seq && open) { loading = 0; res && apply(res); render(res && focusFor(fw)); }
  };
  const closeNow = () => { open = busy = isDemo = canEd = isVw = hier = 0; data = Z; ow = tree = []; exp = lErr = q = ''; view = TM; clr(1); base.clear(); put(mountEl, [], 1); mountEl.hidden = true; syncSplit(); o.onClose?.(); o.onHeightChange?.(); const rf = o.returnFocusEl; foc(rf?.call ? rf() : rf); };
  const closeReq = () => {
    if (!open || busy) return;
    if (gd) return keepEdit();
    if (view !== TM) return go(view === ADD ? ad[0] : view === SL ? (exp = SCLS, TM) : prev);
    askGuard(closeNow);
  };
  const blockBad = (e) => {
    const t = e.target, b = badInp();
    if (!open || gd || !b || !t?.closest?.('.fo-gd') || t.matches?.('input.num') || t.closest?.('.remove')?.parentElement?.contains(b) || t.closest?.(`[${AL}="${CG}"],.guard`)) return;
    pd(e, 1); foc(b); return 1;
  };
  const evs = [[KD, (e) => { if (open) e.key === ESC ? (pd(e), closeReq()) : (e.metaKey || e.ctrlKey) && e.key === ENT && (pd(e), qs('.save')?.click()); }], [PD, blockBad, 1], [CLK, blockBad, 1]];
  const bind = (rm) => { for (const [e, f, c] of evs) doc[(rm ? 'remove' : 'add') + 'EventListener'](e, f, !!c); };
  bind();

  return {
    async open(p = {}) {
      open = 1; view = p.view || TM; exp = p.focus === RPS ? RPS : p.expanded || ''; lErr = q = ''; clr(); seeded = 0; branches.clear();
      if (p.period != Z) req.period = p.period;
      if (p.pipelineId !== undefined) req.pipeline_id = p.pipelineId;
      if (p.metric) req.metric = p.metric;
      if (p.packageName) req.package_name = p.packageName;
      req.include_all_owners = showAll = !!(p.includeAllOwners ?? showAll);
      return p.initialPayload ? (apply(p.initialPayload), render(focusFor(p.focus)), data) : load(0, p.focus);
    },
    close: closeReq, forceClose: closeNow, isOpen: () => !!open,
    setTheme(t) { for (const n of [mountEl, tHost()]) n && sa(n, 'data-theme', t === 'dark' ? 'dark' : 'light'); },
    getState: () => ({ opened: !!open, subview: view || TM, expanded: exp || '', dirty: !!staged.size, stagedCount: staged.size, staged: wireAll(staged), busy: !!busy, canEdit: !!canEd, isDemo: !!isDemo, isStrictViewer: !!isVw }),
    destroy() { bind(1); [tTid, ...bTids].forEach(clearTimeout); bTids.clear(); toastEl && !o.toastHost && toastEl.remove(); toastEl = Z; open && closeNow(); },
  };
}
