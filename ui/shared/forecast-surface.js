// Five-Primitive Forecast Surface for ForkOps Sales Analytics MCP Apps.
// Pure DOM APIs only, zero client business logic (reads canonical server outputs),
// live manage_forecast (submit / lock / configure / link_thread) + run_package refresh wiring.
import { AE, AH, AL, AP, ap, clT, createAvatar, isArr, pd, rc, sa, splitPersonLabel, stp } from './dom.js';
import { copyTextToClipboard, errDetail, extractToolJson, safeHubSpotUrl } from './format.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const O = Object, VIEW_ORDER = [1, 0, 2];
const [K_GD, K_BD, K_WT, K_MU, K_IN, K_PP, K_TR, K_WN, K_OD, K_RG, K_CP, K_BR, K_SG, K_SC, K_WD, K_ST, K_SS, K_SL, K_CW, K_SF, K_CK, K_RS, K_SW, K_DA, K_CL, L_FR, L_OO, K_RW, K_GR, K_BL, K_NT, K_DT, K_SV2, K_RC, K_CLG, K_DD, K_ACC, K_BW, K_FL, K_VL, K_SM, K_STN, K_OP, K_VIS, K_HID, K_BC, K_MLY, K_WC, K_CMT, K_VR, K_RGT, K_DWN, K_TGD, K_RAD, K_BP, K_BPI, K_TRB, K_RNW, K_AVN, K_AVT, K_AOR, K_ALV, K_ADS, K_FSZ, K_PDN, K_PMV, K_PCN, K_KDN, K_HZ, K_AVM, K_AVX, K_SLR, K_GRP, K_BTN, DH, K_OPN, K_DON, K_LDG, K_FRM, K_DG, K_WN2, K_MR, K_TCH, K_RGP, K_TT, K_TR2, K_FL2, K_PLV, K_FIN, K_FOU, K_PUP, K_AL, K_AR, K_AU, K_AD, K_ON, K_PPK, L_CW, L_M50, K_RP, K_DTG, K_AM, K_FC, K_WP, K_BLN, K_SQS, K_TRQ] = 'good|bad|watch|muted|ink|paper|track|won|odds|range|compare|bridge|stages|schedule|won_deals|setup_team|setup_schedule|sliders|col-wide|sales_forecast|check|restore|stroke-width|stroke-dasharray|clip-path|Forecast|Open deals only|row|grow|block|note|detail|saved|recap|call_ledger|deal_detail|accuracy|between|flex|value|small|stone|opacity|visibility|hidden|Best Case|Most Likely|Worst Case|Commit|View roll-up|right|down|tag|radio|bp-box|bp-box-in|between wrap|rows|aria-valuenow|aria-valuetext|aria-orientation|aria-live|aria-disabled|font-size|pointerdown|pointermove|pointercancel|keydown|horizontal|aria-valuemin|aria-valuemax|slider|group|button|—|is-open|is-done|is-loading|form-label|row diag-grid|note warn-note|more-row|touch|radiogroup|true|false|disabled|pointerleave|focusin|focusout|pointerup|ArrowLeft|ArrowRight|ArrowUp|ArrowDown|is-on|period_pick|Closed won|Model P50|risk-pill|deal-tags|amount|forecast_category|win_probability|baseline|sql_slot|.tr-pop, [data-trace]'.split('|');
const VERDICTS = [K_CMT, K_MLY, K_BC, 'Slip Risk', 'Omit'];
const DEF_CLB = [K_WC, K_MLY, K_BC];
const CLB_PRE = [DEF_CLB, [K_WC, K_CMT, K_BC], [K_CMT, K_MLY, K_BC]];
const CODE_VERDICT = { bestcase: K_BC, omitted: 'Omit' };
VERDICTS.forEach(v => { CODE_VERDICT[v.toLowerCase().replace(' ', '_')] = v; });
const PRESETS = ['Current', 'Reps → Founder', 'Reps → Managers → CRO'];
const WDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const CH = ['Email', 'Text'];
const TIMES = Array.from({ length: 12 }, (_, i) => { const h = i + 8; return [`${h < 10 ? '0' : ''}${h}:00`, `${h % 12 || 12} ${h >= 12 ? 'PM' : 'AM'}`]; });
const kv = s => O.fromEntries(s.split('|').map(x => x.split(':')));
const TZ_PFX = kv('A:America/|E:Europe/|S:Asia/|U:Australia/|P:Pacific/|Z:');
const TZ_SHORT = O.fromEntries('A:Los_Angeles:PT|A:Denver:MT|A:Chicago:CT|A:New_York:ET|A:Toronto:ET|A:Sao_Paulo:BRT|E:London:GMT/BST|E:Dublin:IST/GMT|E:Paris:CET|E:Berlin:CET|E:Amsterdam:CET|S:Dubai:GST|S:Kolkata:IST|S:Singapore:SGT|S:Tokyo:JST|U:Sydney:AEST|P:Auckland:NZST|Z:UTC:UTC'.split('|').map(x => { const [p, k, s] = x.split(':'); return [TZ_PFX[p] + k, s]; }));
const TZS = O.entries(TZ_SHORT).map(([k, s]) => [k, `${k.replace(/_/g, ' ')} (${s})`]);
const CURR = kv('USD:$|EUR:€|GBP:£|CAD:CA$|AUD:A$|JPY:¥');
const FALLBACK_CLAUDE_URL = 'https://claude.ai/new?q=Open%20my%20weekly%20forecast%20in%20ForkOps';
const STALE_MSG = 'A direct report updated after your call — review your judgment.';
const OWN_R = 'Only an owner can replace it.';
const [LBL_PM, LBL_SC, LBL_IOD, LBL_ASK, LBL_PN, LBL_WS, LBL_ML, LBL_SF, LBL_AC, LBL_SW, LBL_FN, LBL_BF] = 'Pipeline movement|Stage calibration|Inspect open deals|Ask Claude|Preview nudge|Weekly schedule|Model forecast|Sales Forecast|Forecast accuracy|Switch scenario|Field notes|Back to forecast'.split('|');
const [K_BK, K_ED, K_LK, K_MD, K_SD, K_CH, K_HM, K_ND, K_RL, K_DN, K_CV, K_MT, K_PR, K_LF, K_FT, K_SV, K_GN, K_AC] = 'back|edit|lock|model|send|chart|home|nudge|roll|done|chev|meta|primary|left|between rule foot|Saving…|general|aria-checked'.split('|'), PSC = { preventScroll: true };
const STOCK_RE = /^(?:forecast_command_center|model_forecast|decisions_and_accuracy)$/;
const VIEW_SCR = kv('forecast_command_center:home|model_forecast:model|decisions_and_accuracy:call_ledger');
const STATUS_TXT = kv('submitted_on_time:Submitted on time|submitted_late:Submitted late|stale_rollup:Stale roll-up|waiting_on_children:Waiting on children|due_soon:Due soon|overdue:Overdue|locked:Locked');
const MOVE_LBL = kv('start_open:Started|starting_open:Started|new:New|new_created:Created|expanded:Expanded|amount_expanded:Expanded|pulled_in:Pulled in|slipped_out:Slipped out|contracted:Contracted|amount_contracted:Contracted|closed_lost:Closed lost|closed_won:Won|end_open:Still open|ending_open:Still open');
const RISK_LBL = kv('past_due:Past due|stage_stalled:Stalled|serial_slipper:Serial slipper|concentration_risk:Concentration|commit_vs_model_audit:Commit audit|stalled_commit_rescue:Stalled commit|slip_risk:Slip risk');
const LED_LBL = kv('call_override:Override|forecast_rationale:Rationale|deal_verdict:Verdict|call_action:Action|field_insight:Note');
const TIER_LBL = kv('full_stage_slip:Full stage + slip|stage_only:Stage calibration|simple_win_rate:Historical win rate|insufficient_history:Insufficient history');
const STEP_LBL = kv('amount:Amount|forecast_category:Forecast category|win_probability:Win probability');
const SRC_LBL = kv('baseline:Base|sql_slot:SQL slot|rule:Rule');
const TR_STEPS = [K_AM, K_FC, K_WP];
const NARROW_SCR = /^(?:saved|lock|recap|nudge|thread|ask|discard|options|flows|scenario|period_pick|setup_team|setup_schedule|schedule|notes|new_deals|deal_detail|model_rules)$/;
const PAGES = kv('home:Sales Forecast|roll:Roll-up|model:Model forecast|flows:Switch view|period_pick:Quarter trajectory|detail:Details|deal_detail:Deal details|won_deals:Won deals|new_deals:New deals|range:Landing range|odds:Deal odds|compare:Comparison|bridge:Movement|saved:Saved changes|lock:Lock snapshot|recap:Locked recap|setup_team:Team setup|setup_schedule:Schedule setup|notes:Field notes|thread:Claude thread|accuracy:Accuracy|call_ledger:Call ledger|stages:Diagnostics|model_rules:Model & rules');
const K_MRU = 'model_rules';
const MR_DEF = {
  forecast_period: 'quarterly',
  include_create_and_close: true, current_quarter_only: true, lookback_days: 365, min_deal_amount: null, exclude_deal_types: [],
  win_rate_multiplier: 1, slip_discount_pct: 0, stage_prior_strength: 5, slip_prior_strength: 5, min_stage_sample: 3,
  past_due_factor: 0.7, stagnation_multiplier: 2, stagnation_penalty: 0.8, backtest_quarters: 4,
  stagnation_days: 21, min_push_count: 2, model_gap_pct: 15, concentration_pct: 35, variance_gap_threshold_pct: 10,
  max_docket_deals: 25, min_docket_deal_amount: null, movement_window_mode: 'since_last_locked_cycle',
  'agenda_weights.model_gap_weight': 1, 'agenda_weights.wow_drop_weight': 1.5, 'agenda_weights.risk_weight': 1,
};
const MR_ADV = [
  ['Model tilt & statistical priors', [
    ['win_rate_multiplier', 'Win-rate tilt', 'Global conversion multiplier (1.0 = neutral).', '×', 0.5, 1.5, 0.05],
    ['slip_discount_pct', 'Extra slip haircut', 'Extra % haircut on open odds & new deals.', '%', 0, 80, 1],
    ['stage_prior_strength', 'Stage prior weight', 'EB shrinkage on small stage buckets.', '', 0, 50, 0.5],
    ['slip_prior_strength', 'Slip prior weight', 'EB shrinkage for cross-quarter slip decay.', '', 0, 50, 0.5],
    ['min_stage_sample', 'Min stage sample', 'Closed deals needed per stage bucket.', '', 1, 100, 1],
    ['past_due_factor', 'Past-due factor', 'Multiplier on deals past close date.', '×', 0.1, 1, 0.05],
    ['stagnation_multiplier', 'Stagnation threshold', 'Multiple of won stage dwell before stalled.', '×', 1.1, 5, 0.1],
    ['stagnation_penalty', 'Stagnation penalty', 'Probability multiplier on stalled deals.', '×', 0.2, 1, 0.05],
    ['backtest_quarters', 'Backtest quarters', 'Completed quarters scored in backtest.', '', 0, 8, 1],
  ]],
  ['Risk & variance thresholds', [
    ['stagnation_days', 'Stalled commit days', 'Days in stage before stalled-commit alert.', 'd', 5, 180, 1],
    ['min_push_count', 'Serial slipper pushes', 'Close-date pushes to flag a slipper.', '', 1, 10, 1],
    ['model_gap_pct', 'Optimism gap trigger', 'Human > Model P50 % to flag audit.', '%', 1, 100, 1],
    ['concentration_pct', 'Whale concentration', 'Single-deal share of remaining gap.', '%', 10, 90, 1],
    ['variance_gap_threshold_pct', 'Roll-up variance gap', 'Human vs. Model % flag threshold.', '%', 1, 50, 1],
  ]],
  ['Inspection docket & agenda ranking', [
    ['max_docket_deals', 'Max docket deals', 'Cap on deals shown on the call docket.', '', 5, 100, 1],
    ['min_docket_deal_amount', 'Min docket amount', 'Blank adapts to team median (max $25K).', '$', 0, 1e8, 1000, 1],
    ['movement_window_mode', 'Movement window', 'Pipeline bridge comparison window.', 'sel', [['since_last_locked_cycle', 'Since lock'], ['trailing_7d', 'Trailing 7d']]],
    ['agenda_weights.model_gap_weight', 'Model-gap weight', 'Agenda rank weight on Human vs. P50 gap.', '', 0, 20, 0.1],
    ['agenda_weights.wow_drop_weight', 'WoW-drop weight', 'Agenda rank weight on downward call shifts.', '', 0, 20, 0.1],
    ['agenda_weights.risk_weight', 'Risk-pipe weight', 'Agenda rank weight on flagged pipeline.', '', 0, 20, 0.1],
  ]],
];
const SUITE_FLOWS = [
  ['sales_analytics', 'Sales Analytics', 'Bookings pacing, pipeline movement, coverage & where we win'],
  ['sales_forecast', LBL_SF, 'Team call, Model Forecast, deal inspection & weekly lock'],
];
const DSORTS = { odds: [['a', 'Size'], ['iso', 'Close date'], ['wp', 'Win odds']], won: [['a', 'Size'], ['iso', 'Close date']] };

const arr = x => (isArr(x) ? x : []);
const obj = x => (x && typeof x === 'object' ? x : null);
const num = (v, fb = 0) => { const n = Number(v); return Number.isFinite(n) ? n : fb; };
const numOpt = v => (v == null || v === '' ? null : (Number.isFinite(Number(v)) ? Number(v) : null));
const str = (v, fb = '') => String(v ?? fb).trim();
const lo = (v, fb = '') => str(v, fb).toLowerCase();
const cap = s => (s ? s[0].toUpperCase() + s.slice(1) : '');
const fw = s => str(s).split(/\s+/)[0] || '';
const f1 = v => v.toFixed(1).replace(/\.0$/, '');
const fmtPct = v => (v == null ? DH : `${f1(v)}%`);
const fmtPct1 = v => (v == null ? DH : `${v.toFixed(1)}%`);
const sNm = n => { if (!n) return ''; const nm = splitPersonLabel(n.l, '')[0] || n.l; return n.ru ? nm : fw(nm); };
const highConc = (s, cpct) => (cpct != null && cpct >= 25) || /(\d+(?:\.\d+)?)%\s+of\s+remaining/i.test(str(s)) && +RegExp.$1 >= 50;
const fmtDelta = (v, u = '%') => (v == null ? '' : `${v > 0 ? '+' : (v < 0 ? '\u2212' : '')}${f1(abs(v))}${u}`);
const fmtDays = v => (v == null ? DH : `${round(v)}d`);
const isStr = v => typeof v === 'string' && v.length > 0;
const pl = (n, s, p = `${s}s`) => `${n} ${n === 1 ? s : p}`;
const pushM = (mp, k, v) => (mp.get(k) || mp.set(k, []).get(k)).push(v);
const ok = a => a.filter(Boolean), un = s => str(s).replace(/_/g, ' '), fc0 = el => el?.focus?.(PSC);
const sgnC = (v, neg = K_BD, z = K_MT) => (v > 0 ? K_GD : (v < 0 ? neg : z));
const { max, min, abs, round, floor, ceil } = Math;

export function detectForecastEngine(p) {
  if (!obj(p)) return null;
  return lo(p.package?.name) === K_SF || lo(('' + (p.extends || '')).split('@')[0]) === K_SF ? K_SF : null;
}

const collectOutputs = p => {
  const m = {};
  for (const o of arr(p?.outputs)) if (isStr(o?.id) && isArr(o.rows)) m[o.id] = o.rows;
  for (const [k, v] of O.entries(p?.datasets || p?.queries || {})) if (!m[k] && isArr(v?.rows)) m[k] = v.rows;
  return m;
};

export function shouldUseForecastSurface(p, opt = {}) {
  if (opt.editModeActive || p?.stock_views_modified === true || !detectForecastEngine(p) || (p.package?.preview === true && !opt.allowPreview)) return false;
  for (const v of arr(p.views)) if (!v || !STOCK_RE.test(v.id || '') || /^(?:sandbox|editorial)$/.test(v.mode) || v.custom === true) return false;
  const o = collectOutputs(p);
  return !!(o.call_brief?.length && o.agenda_queue !== undefined);
}

export function fmtMoney(val, sym = '$') {
  const n = num(val), a = abs(n), sg = n < 0 ? '\u2212' : '';
  if (a >= 1e6) return `${sg}${sym}${(a / 1e6).toFixed(2).replace(/\.?0+$/, '')}M`;
  if (a >= 1e3) return `${sg}${sym}${f1(a / 1e3)}K`;
  return `${sg}${sym}${round(a).toLocaleString('en-US')}`;
}

const fm = fmtMoney, fmtSigned = (v, sym) => (num(v) > 0 ? `+${fm(v, sym)}` : (num(v) < 0 ? fm(v, sym) : `${sym}0`));
const toK = v => '' + round(num(v)) / 1000;
const vsModel = (c, m, sym) => { const d = num(c) - num(m); return abs(d) < 1 ? ['In line', 'with model'] : [fm(abs(d), sym), d > 0 ? 'above model' : 'below model']; };

const dtf = (d, o, tz) => new Intl.DateTimeFormat('en-US', { ...o, ...(tz ? { timeZone: tz } : {}) }).format(d);
const fmtDt = (iso, tz, o, fb = '') => {
  if (!isStr(iso)) return fb;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return fb;
  try { return dtf(d, o, tz); } catch { return dtf(d, o, 'UTC'); }
};
const fmtDay = (iso, tz) => fmtDt(iso, tz, { weekday: 'short', month: 'short', day: 'numeric' });
const fmtCutoff = (iso, tz) => {
  const t = fmtDt(iso, tz, { hour: 'numeric', minute: '2-digit', hour12: true });
  return t ? `${t.replace(':00 ', ' ')} ${TZ_SHORT[tz] || fmtDt(iso, tz, { timeZoneName: 'short' }).split(/\s+/).pop() || 'CT'}` : '';
};
const fmtClose = iso => {
  const m = isStr(iso) && /^\s*(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? fmtDt(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toISOString(), 'UTC', { month: 'short', day: 'numeric' }, iso) : (isStr(iso) ? iso : 'TBD');
};

const buildWaterfall = (raw, sym) => {
  let run = 0, peak = 0;
  const out = [];
  arr(raw).forEach((r, i) => {
    const id = str(r.step_id), tot = !id && lo(r.step_type) === 'total', amt = num(r.amount), g = abs(num(r.gross_amount ?? amt));
    const isS = id === 'start_open' || id === 'starting_open' || lo(r.step_type) === 'start' || (tot && !i);
    const isE = id === 'end_open' || id === 'ending_open' || (tot && i);
    if (!isS && !isE && g < 0.01) return;
    let s = 0, e = 0, col = K_IN, vL = fm(g, sym);
    if (isS) { e = run = g; col = K_TR; }
    else if (isE) e = g;
    else if (amt >= 0) { s = run; e = run += g; col = /won/i.test(str(r.step || id)) ? K_WN : K_IN; vL = '+' + vL; }
    else { e = run; s = run = max(0, run - g); col = id === 'closed_won' ? K_WN : K_BD; if (id !== 'closed_won') vL = '\u2212' + vL; }
    peak = max(peak, s, e);
    out.push({ id: id || `s${i}`, l: MOVE_LBL[id] || cap(id) || str(r.step || id), vL, g, s, e, col });
  });
  const sc = peak || 1;
  return out.map(({ s, e, ...x }) => ({ ...x, xP: (s / sc) * 100, wP: e > s ? max(0.8, ((e - s) / sc) * 100) : 0 }));
}

export function buildForecastModel(payload) {
  const engine = detectForecastEngine(payload) || K_SF, outs = collectOutputs(payload);
  const diag = obj(payload?.diagnostics) || {}, sym = CURR[str(payload?.semantic_profile?.currency_code || diag.currency_code || 'USD').toUpperCase()] || '$';
  const br = outs.call_brief?.[0], hf = outs.rollup_summary?.[0], mlS = outs.forecast_summary?.[0];
  const sum = br || hf || mlS || {};
  const scns = arr(payload?.scenarios).filter(x => x && isStr(x.id)), actS = str(payload?.active_scenario);
  const sg = k => sum[k] ?? diag[k], s = (k, fb = '') => str(sg(k), fb), pk = (a, c = a) => numOpt(br?.[a] ?? hf?.[a] ?? mlS?.[c]);
  const pr = s('fiscal_period') || s('period') || str(payload?.period);
  const pUnit = lo(s('period_unit')) === 'month' || (pr && !/\bQ[1-4]\b/i.test(pr) && /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b/i.test(pr)) ? 'month' : 'quarter';
  const isMo = pUnit === 'month', fPer = isMo ? 'monthly' : 'quarterly';
  const pid = s('pipeline_id') || str(payload?.params?.pipeline_id) || str(payload?.pipeline_id) || null;
  const wkD = numOpt(sum.cycle_week_index), wkM = /(?:Week|Wk)\s*(\d+)/i.exec(str(sum.cycle_label || diag.cycle_key));
  const wk = wkD > 0 ? round(wkD) : (wkM ? +wkM[1] : null);
  const ck = s('cycle_key'), cl = str(sum.cycle_label || ck), sl = s('program_slug', 'default'), tz = s('timezone', 'America/Chicago');
  const da = sg('final_due_at') || null, lk = lo(s('cycle_status', 'open')) === 'locked';
  const pCat = lo(s('primary_call_category', 'most_likely')), pi = pCat === 'commit' || pCat === 'worst_case' ? 0 : (pCat === 'best_case' ? 2 : 1);
  const dQ = numOpt(sg('day_of_quarter')), tQ = numOpt(sg('total_days_in_quarter'));
  const mL = wk ? `${pr} · Week ${wk}` : (cl ? `${pr} · ${cl}` : pr);
  const availP = arr(diag.available_periods), curP = availP.find(p => p.is_selected), isCurQ = !curP || curP.is_current !== false;
  const shQ = pr.replace(/^FY\d+\s*/i, '');
  const wkL = wk ? (isCurQ ? `Week ${wk}` : `${shQ} · Wk ${wk}`) : (cl || pr);
  const wkS = wk ? (isCurQ ? `Wk ${wk}` : `${shQ} · W${wk}`) : pr;
  const qd = dQ && tQ ? `${pr} · Day ${round(dQ)} of ${round(tQ)}` : pr;

  const pickA = (a, b) => (a?.length ? a : arr(b));
  const hvmMap = new Map(pickA(outs.human_vs_model, diag.human_vs_model).map(r => [str(r.node_key), r]));
  const rawNodes = pickA(outs.agenda_queue, outs.hierarchy_rollup);
  const baseD = rawNodes.length ? min(...rawNodes.map(r => num(r.layer_depth))) : 0;

  const norm = rawNodes.map((r, i) => {
    const k = str(r.node_key), hvm = hvmMap.get(k) || {}, st = lo(r.submission_status, 'pending'), dep = num(r.layer_depth);
    const ru = lo(r.node_type || (dep === baseD ? 'rollup' : 'rep')) === 'rollup';
    const call = num(r.human_call ?? r.submitted_call ?? r.most_likely_amount), ml = num(r.most_likely_amount ?? call);
    const p50 = num(r.model_p50 ?? hvm.model_p50), crF = x => numOpt(r[`children_rollup_${x}`]), mf = x => numOpt(r[`model_${x}`]);
    const crM = crF('most_likely'), crK = crF('call'), crB = crM ?? crK, cr = ru && crB != null ? [crF('commit') ?? crB, crB, crF('best_case') ?? crB, crK ?? crM] : null;
    const sub = !!(r.has_submission ?? /submitted|stale/.test(st)), fb = !!(r.is_fallback ?? /children_rollup|hubspot_baseline/.test(r.call_source || ''));
    return {
      k, pK: str(r.parent_node_key) || null, ru,
      lv: max(0, min(4, dep - baseD)), dfs: num(r.dfs_order, i), pri: num(r.priority_rank, i + 1),
      l: str(r.display_name || k), rl: str(r.layer_label) || (ru ? 'Leader' : 'AE'), em: lo(r.owner_email),
      q: num(r.quota), w: num(r.closed_won_qtd), ml, cs: [num(r.commit_amount ?? call), ml, num(r.best_case_amount ?? ml)], cr,
      od: num(r.manager_override_delta), sb: numOpt(r.children_submitted_count), ct: numOpt(r.children_total_count),
      p50, p10: mf('p10'), med: mf('median'), p90: mf('p90'), ts: numOpt(r.top_deal_share_pct), oc: numOpt(r.open_deal_count), sh: str(r.range_shape),
      th: r.claude_thread_url || null, ins: arr(r.field_insights), nt: str(r.rationale), sl: STATUS_TXT[st] || 'Pending',
      ov: st === 'overdue', st: st === 'stale_rollup', late: st === 'submitted_late', sub, fb, ass: !!r.has_assessment,
      ver: max(0, round(num(r.submission_version))), dd: fmtDay(r.due_at, tz), ds: [], ks: [],
      risk: num(r.dollars_at_risk), wow: numOpt(r.wow_delta), focus: str(r.top_inspection_focus),
    };
  });

  const ns = norm.sort((a, b) => a.dfs - b.dfs), byPri = [...ns].sort((a, b) => a.pri - b.pri);
  const bk = new Map(ns.map(n => [n.k, n]));
  const rT = lo(sg('actor_scope_tier')), pkgRole = lo(payload?.package?.role || diag.actor_role || 'owner');
  const demo = payload?.demo_public === true || payload?.is_demo === true;
  const canW = !demo && (diag.can_write !== undefined ? diag.can_write === true : pkgRole === 'owner');
  const canSub = !demo && (diag.can_submit !== undefined ? diag.can_submit === true : (pkgRole === 'owner' || pkgRole === 'member'));
  const canNudge = !demo && (diag.can_nudge !== undefined ? diag.can_nudge === true : (pkgRole === 'owner' || (pkgRole === 'member' && ns.some(n => n.ru))));
  const io = canW;
  const tier = /^(?:org|manager|rep)$/.test(rT) ? rT : (io ? 'org' : (ns.some(n => n.ru) ? 'manager' : 'rep')), isO = tier === 'org';
  let ak = str(sg('actor_node_key'));
  if (!ak || !bk.has(ak)) ak = ns[0]?.k || '';
  const an = bk.get(ak) || null;

  const normTr = xs => arr(xs).filter(x => obj(x) && STEP_LBL[lo(x.step)]).map(x => ({
    step: lo(x.step), src: lo(x.source, 'rule'), id: str(x.rule_id), l: str(x.label || x.rule_id || x.source || 'Adjustment'), b: x.before, a: x.after,
  }));
  const normCrf = xs => arr(xs).filter(obj).map(x => ({
    src: lo(x.source, 'rule'), cat: str(x.category), sev: lo(x.severity, 'watch'), t: str(x.title || x.category), d: str(x.detail),
  }));
  const mapDeal = d => {
    const p = str(d.owner_name || d.owner_email || 'Unassigned'), cN = lo(d.hubspot_category, 'pipeline').replace(/\s+/g, '_');
    const pts = [d.what_moved_note, d.signal_detail].filter(x => x && x !== 'No material change' && x !== 'On track').map(String);
    const u = pts.length > 1 && pts[0].includes(pts[1]) ? [pts[0]] : (pts.length ? pts : (d.primary_risk_reason ? [String(d.primary_risk_reason)] : []));
    const wp = numOpt(d.win_probability_pct);
    return {
      id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id || 'Open deal'), p, sh: fw(p) || p, em: lo(d.owner_email),
      a: num(d.amount), ev: numOpt(d.expected_value), sg: str(d.dealstage || d.stage, 'Open'), iso: str(d.close_date), cl: fmtClose(d.close_date),
      wp, od: fmtPct(wp), od1: fmtPct1(wp),
      rf: str(d.risk_flag), slp: numOpt(d.slip_count), dw: numOpt(d.days_in_stage), rsn: str(d.primary_risk_reason),
      cr: CODE_VERDICT[cN] || un(cN).replace(/\b\w/g, c => c.toUpperCase()),
      v: CODE_VERDICT[lo(d.human_category)] || '', vn: str(d.human_verdict_note),
      f: u.join('. ') || `Expected landing ${fm(d.expected_value, sym)}.`,
      iq: str(d.inspection_question), ra: str(d.recommended_action), pt: str(d.play_type), mb: str(d.what_moved_bucket),
      cpct: numOpt(d.concentration_pct), cb: str(d.calibration_basis), url: safeHubSpotUrl(d.hubspot_url || d.url),
      tr: normTr(d.calculation_trace), crf: normCrf(d.custom_risk_flags),
    };
  };
  const ds = pickA(outs.deal_inspection_docket, pickA(outs.ml_deal_predictions, outs.deal_predictions)).map(mapDeal);
  const dkById = new Map(ds.map(d => [d.id, d]));
  const rawMlDs = pickA(outs.ml_deal_predictions, outs.deal_predictions);
  const mlDs = rawMlDs.length ? rawMlDs.map(r => {
    const d0 = dkById.get(str(r.hubspot_id));
    if (!d0) return mapDeal(r);
    if (!d0.tr.length && arr(r.calculation_trace).length) d0.tr = normTr(r.calculation_trace);
    if (!d0.crf.length && arr(r.custom_risk_flags).length) d0.crf = normCrf(r.custom_risk_flags);
    return d0;
  }) : ds;

  const km = new Map();
  for (const n of ns) if (n.pK) pushM(km, n.pK, n);
  const subE = (nk, s0 = new Set()) => { const n = bk.get(nk); if (n?.em) s0.add(n.em); for (const c of km.get(nk) || []) subE(c.k, s0); return s0; };
  for (const n of ns) { n.ks = km.get(n.k) || []; n.ct = n.ct ?? n.ks.length; n.sb = n.sb ?? n.ks.filter(x => x.sub).length; const s0 = subE(n.k); n.ds = ds.filter(d => d.em && s0.has(d.em)); }

  const mv = buildWaterfall(pickA(outs.call_movement_summary, diag.wow_waterfall), sym);
  const [p10, p50, med, p90, cp, cp10, cp90] = ['p10', 'p50', 'median', 'p90', 'composite_p50', 'composite_p10', 'composite_p90'].map(k => pk(`model_${k}`, k.includes('_') ? k : `${k}_landing`));
  const won = arr(diag.won_deals).map(d => ({
    id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id || 'Closed Won deal'),
    p: str(d.owner_name || d.owner_email || 'Unassigned'), em: lo(d.owner_email),
    a: num(d.amount), iso: str(d.close_date), cl: fmtClose(d.close_date),
  }));
  const ov = ns.filter(n => n.ov), ot = byPri.filter(n => n.k !== ak), os = ns.filter(n => n.k !== ak && (n.ov || n.st));
  const top = ot.find(n => n.ov && n.ru) || ot.find(n => n.ov || n.st) || ot[0] || an;
  const due = isO && da ? ok([fmtDay(da, tz), fmtCutoff(da, tz)]).join(' · ') : (an?.dd || (da ? fmtDay(da, tz) : ''));
  const ct = { sub: num(sum.submitted_nodes, ns.filter(n => n.sub).length), tot: max(ns.length, num(sum.total_nodes)), ov: num(sum.overdue_nodes, ov.length), st: num(sum.stale_nodes, ns.filter(n => n.st).length) };
  const rD = an ? an.ml - an.p50 : 0;
  const ht = lk ? `Recap locked ${mL} (${fm(an?.ml ?? p50, sym)}).`
    : (tier === 'rep' && an?.ds[0] ? `What should I confirm with ${an.ds[0].t}?`
      : (tier === 'manager' && os[0]?.ds[0] ? `Draft a question for ${fw(os[0].l)} on ${os[0].ds[0].t}.`
        : (abs(rD) >= 1000 ? `Where does the ${fm(abs(rD), sym)} gap vs model come from?` : `Summarize key risks for ${mL}.`)));
  const rawDr = isO ? obj(diag.roster_drift) : null, su = isO ? obj(diag.program_setup) : null, rd = obj(diag.range_distribution);
  const rClb = arr(diag.category_labels || su?.category_labels), clb = rClb.length === 3 && rClb.every(isStr) ? rClb.map(x => str(x)) : DEF_CLB;

  const ms = (a, b = a) => numOpt(br?.[a] ?? mlS?.[a] ?? diag[b]);
  const oP = num(pk('model_open_pipeline', 'open_pipeline') ?? hf?.open_pipeline ?? mlDs.reduce((a, d) => a + d.a, 0));
  const cW = num(pk('closed_won_qtd') ?? an?.w), cQ = pk('quota', 'quota_plan') ?? an?.q, cR = cQ > cW ? cQ - cW : 0;
  const mapT = r => ({
    k: str(r.cycle_key, 'cur'), wi: round(num(r.week_index, 1)), st: lo(r.status, 'open'), cur: !!r.is_current, dt: str(r.date_label), dy: numOpt(r.day),
    w: numOpt(r.won), op: numOpt(r.open_pipeline), q: numOpt(r.quota), wp: numOpt(r.won_pct), cv: numOpt(r.coverage_ratio),
    c: numOpt(r.human_call), wc: numOpt(r.worst_case), bc: numOpt(r.best_case),
    m: numOpt(r.model_p50), d: numOpt(r.wow_delta), sb: num(r.submitted_count), tt: num(r.total_count), ls: arr(r.leaders),
  });
  const rT0 = arr(diag.weekly_trajectory);
  const traj = rT0.length ? rT0.map(mapT) : (an ? [{
    k: ck || 'cur', wi: wk || 1, st: lk ? 'locked' : 'open', cur: true, dt: lk ? '' : 'Live', dy: null,
    w: cW, op: oP, q: cQ || null, wp: cQ > 0 ? round((cW / cQ) * 1e3) / 10 : null, cv: cR > 0 ? round((oP / cR) * 100) / 100 : null,
    c: an.ml, wc: an.cs[0], bc: an.cs[2],
    m: p50 ?? (an.p50 || null), d: numOpt(br?.wow_call_delta ?? hf?.wow_delta), sb: ct.sub, tt: ct.tot, ls: [],
  }] : []);
  const wonS = arr(diag.won_steps).map(r => ({ dy: num(r.day), dt: str(r.date_label), dl: num(r.delta), cm: num(r.cum), ct: max(1, round(num(r.count, 1))), tp: str(r.top) }));
  const callS = arr(diag.call_steps).map(r => ({ dy: num(r.day), dt: str(r.date_label), wi: round(num(r.week_index, 1)), k: str(r.cycle_key), c: num(r.call), dl: numOpt(r.delta), kd: str(r.kind, 'week'), nt: str(r.rationale) }));
  const psw0 = obj(diag.prior_same_week);
  const psw = psw0 ? { fp: str(psw0.fiscal_period), w: numOpt(psw0.won), wp: numOpt(psw0.won_pct), cv: numOpt(psw0.coverage_ratio) } : null;
  const pt0 = obj(diag.prior_trajectory);
  const pt = pt0 ? {
    fp: str(pt0.fiscal_period),
    ws: arr(pt0.won_steps).map(r => ({ dy: num(r.day), cm: num(r.cum) })),
    cv: arr(pt0.weeks).flatMap(r => { const cv = numOpt(r.coverage_ratio); return cv != null ? [{ dy: num(r.day), cv }] : []; }),
  } : null;
  return {
    engine, sym, sl, pr, pUnit, isMo, fPer, pid, wk, ck, cl, tz, da, due, mL, wkL, wkS, qd, lk, pi, clb, tier, ak, an, ns, byPri, bk, ds, mlDs, won, mv, scns, actS,
    availP, traj, wonS, callS, psw, pt,
    mn: str(diag.movement_window?.window_label || br?.movement_window_label).replace(/->/g, '→'),
    led: arr(outs.call_decisions_ledger), tap: arr(outs.trailing_accuracy_panel), hvm: pickA(outs.human_vs_model, diag.human_vs_model),
    ml: {
      ok: p50 != null && p10 != null && p90 != null, p10, p50, med, p90, ts: pk('top_deal_share_pct'), oc: pk('open_deal_count'),
      sh: str(br?.range_shape || hf?.range_shape || mlS?.range_shape || rd?.range_shape), cp,
      cp10: cp10 ?? (cp != null && p10 != null && p50 != null ? p10 + (cp - p50) : null),
      cp90: cp90 ?? (cp != null && p90 != null && p50 != null ? p90 + (cp - p50) : null),
      cc: pk('model_create_and_close_est', 'create_and_close_est'),
      wo: pk('model_weighted_open', 'weighted_open_forecast'),
      wc: ms('qtd_won_deals', 'won_deal_count') ?? (won.length || null),
      hc: cp != null && p50 != null && abs(cp - p50) >= 100,
      w: cW, q: cQ, op: oP,
      sg: pickA(outs.stage_calibration, diag.ml_stage_calibration),
      mc: pickA(outs.model_comparison, diag.ml_model_comparison), bt: pickA(outs.model_backtest, diag.ml_backtest),
      st: lo(diag.ml_status || mlS?.status || diag.status || payload?.status), hcN: numOpt(diag.historical_closed_deals),
      hd: str(payload?.headline), hs: diag.history_syncing === true,
      tier: str(br?.model_tier || mlS?.model_tier || diag.model_tier), brier: ms('brier_score'),
      wr: ms('overall_win_rate_pct'), atRisk: numOpt(diag.at_risk_pipeline ?? mlS?.at_risk_pipeline),
      btMape: ms('overall_model_mape_pct', 'backtest_mape_pct'),
      dist: rd ? { vis: obj(rd.visual) } : null,
    },
    ct, ov, os, top, sc: arr(diag.schedule_layers), hm: s('hierarchy_mode', 'configured'),
    th: diag.actor_claude_thread_url || an?.th || null,
    ins: arr(diag.field_insights_rollup), nr: arr(rawDr?.new_hubspot_reps), hr: arr(rawDr?.hubspot_reps || su?.hubspot_reps), su,
    acc: {
      mp: numOpt(diag.overall_mape_pct), bi: numOpt(diag.overall_bias_pct), hi: numOpt(diag.commit_hit_rate_pct),
      va: numOpt(diag.avg_override_value_add_pct), n: num(diag.completed_checkpoints),
      rs: pickA(outs.forecast_accuracy, diag.forecast_accuracy_rows),
    },
    ht, canW, canSub, canNudge, demo, isOwner: !demo && pkgRole === 'owner' && canW, pkg: str(payload?.package?.name || engine), ver: str(payload?.package?.version),
    cfg: obj(payload?.config) || {},
    cust: {
      bc: obj(diag.base_comparison), ars: obj(diag.active_rules_summary), ri: obj(diag.rule_impacts),
      rb: obj(diag.overrides_rulebook), bt: obj(diag.backtest_status),
      on: diag.base_comparison?.has_customizations === true,
    },
  };
}

export function renderForecastSurface(document, host, initialPayload, actions = {}) {
  const bM = buildForecastModel, view = document.defaultView, { callServerTool: callT, refreshPackage: refP, applyEditedMeta: applyEdM, selectPackage: selPkg, openLibrary: openLib, sendMessage: sendM, openManage: openM, openEdit: openE, openGoals: openG, openLink: openL, updateModelContext: updC } = actions;
  let m = bM(initialPayload);
  const viewScr = v => (v && VIEW_SCR[lo(v)]) || K_HM;
  const isHome = () => scr === K_HM || (scr === K_MD && !m.an);
  let scr = viewScr(actions.initialView || initialPayload?.view_id || initialPayload?.package?.active_view), inM = scr === K_MD || scr === K_SG;
  let sc = 0, stack = [], mKey = m.ak, eKey = null, lastSv = null;
  const saved = {}, sy = { at: Date.now(), q: 0, b: 0, ev: null, c: null, g: Date.parse(initialPayload?.generated_at || ''), tw: null, tt: 0, tq: 0, tm: 0, pc: new Map(), sp: m.pr };
  const putP = p => { if (m.pr) sy.pc.set(`${m.actS || ''}|${m.pr}`, { at: Date.now(), p }); };
  putP(initialPayload);
  let dr = {}, vds = {}, dIdx = 0, nFlt = 'all', dirty = false, busy = false, err = '';
  let ch = 0, nKey = m.os[0]?.k || m.top?.k || '', copied = false, nMsg = '', nOk = true;
  let comp = '', lTrig = '', dead = false, thInp = m.th || '';
  let sd = null, mr = null, mrAdv = false, notice = '', sQ = '', rFlt = 0, rSort = 0, lFlt = 0, rScp = null, rExp = {}, exp = {};
  let dId = '', loadKey = '', loadLbl = '', pendC = null;
  let newAct = { text: '', owner: '', due: '' };
  let mlMenu = null, activeClr = null, capFit = null, capClr = null, svgUid = 0, custOpen = false, tracePop = null;
  const df = { odds: { q: '', rep: '', by: 'a', dir: -1 }, won: { q: '', rep: '', by: 'a', dir: -1 } };

  const root = document.createElement('div');
  root.className = 'fo-fc';
  sa(root, 'data-forecast-surface', m.engine);
  const stage = document.createElement('div');
  stage.className = 'fo-fc-stage';
  sa(stage, K_ALV, 'polite');
  ap(root, stage);
  const gr = n => n?.getBoundingClientRect?.(), tx = (n, s) => { if (n.textContent !== s) n.textContent = s; }, sp = (n, k, v) => n.style.setProperty(k, '' + v);
  rc(host, root);

  const h = (tag, cls, at, ...k) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (at) for (const a in at) if (at[a] != null && at[a] !== false) sa(n, a, '' + at[a]);
    for (const c of k) if (c) ap(n, typeof c === 'object' ? c : document.createTextNode('' + c));
    return n;
  };
  const cx = (...xs) => ok(xs).join(' ');
  const D = (c, ...k) => h('div', c, 0, ...k), D0 = (...k) => D('', ...k), S = (c, ...k) => h('span', c, 0, ...k), S0 = (...k) => S('', ...k), H2 = t => h('h2', '', 0, t), SEC = (c, ...k) => h('section', c, 0, ...k);
  const B = t => h('b', '', 0, t), E = (t, c = '') => h('em', c, 0, t), P = (t, c = '') => (t ? h('p', c, 0, t) : null);
  const V = (t, c = '') => S(cx(K_VL, c), t), A = (...k) => D('actions', ...k), L = (...k) => D('list', ...k), R = (...k) => D(K_RW, ...k);
  const FL = (...k) => D(K_FL, ...k), BW = (...k) => D(K_TRB, ...k), GR = (...k) => D(K_GR, ...k), FCT = (...k) => D('facts', ...k);
  const qs = s => stage.querySelector(s), by = k => m.bk.get(k), isOrg = () => m.tier === 'org', canOrgW = () => isOrg() && m.canW, canSubmit = () => !m.lk && m.canSub, canNudge = () => !m.lk && m.canNudge, roViewer = () => !m.canSub, canEd = () => canSubmit(), canTeam = () => canOrgW() || m.demo;
  const edN = () => by(eKey) || m.an, activeDeals = () => (inM ? m.mlDs : m.ds);
  const canFocus = () => !view?.navigator?.userActivation || view.navigator.userActivation.isActive;
  const noMl = () => m.ml.st === 'cannot_compute' || (!m.ml.ok && m.ml.w === 0 && !m.mlDs.length);
  const mrSnap = (cfg = {}) => {
    const out = {}, aw = obj(cfg.agenda_weights) || {};
    for (const k in MR_DEF) {
      const def = MR_DEF[k], raw = k.startsWith('agenda_weights.') ? aw[k.slice(15)] : cfg[k];
      if (k === 'exclude_deal_types') out[k] = isArr(raw) ? raw.join(', ') : (isStr(raw) ? raw : '');
      else if (typeof def === 'boolean') out[k] = raw === undefined ? def : Boolean(raw);
      else if (k === 'movement_window_mode' || k === 'forecast_period') out[k] = isStr(raw) ? lo(raw) : def;
      else out[k] = raw === undefined ? def : (raw === null || raw === '' ? null : numOpt(raw));
    }
    return out;
  };
  const mrNorm = (k, raw) => {
    const def = MR_DEF[k];
    if (k === 'exclude_deal_types') return (isArr(raw) ? raw : str(raw).split(',')).map(x => lo(x)).filter(Boolean);
    if (typeof def === 'boolean') return Boolean(raw);
    if (k === 'movement_window_mode' || k === 'forecast_period') return lo(raw) || def;
    if (raw === '' || raw == null) return def === null ? null : NaN;
    const n = Number(raw);
    return Number.isFinite(n) ? n : NaN;
  };
  const mrEq = (k, a, b) => {
    const x = mrNorm(k, a), y = mrNorm(k, b);
    if (isArr(x) && isArr(y)) return x.length === y.length && x.every((v, i) => v === y[i]);
    return x === y;
  };
  const mrHasNonDef = snap => O.keys(MR_DEF).some(k => !mrEq(k, snap[k], MR_DEF[k]));
  const mrDiffCount = (base, cur) => O.keys(MR_DEF).filter(k => !mrEq(k, base[k], cur[k])).length;
  const mrBuildPatch = (base, cur) => {
    const patch = {}, aw = {};
    for (const k in MR_DEF) {
      if (mrEq(k, base[k], cur[k])) continue;
      const v = mrNorm(k, cur[k]);
      if (typeof v === 'number' && !Number.isFinite(v)) return { error: `Enter a valid number for ${un(k.split('.').at(-1))}.` };
      if (typeof v === 'number' && v < 0) return { error: `${cap(un(k.split('.').at(-1)))} must be >= 0.` };
      if (k.startsWith('agenda_weights.')) aw[k.slice(15)] = v;
      else patch[k] = v;
    }
    if (O.keys(aw).length) patch.agenda_weights = aw;
    return { patch: O.keys(patch).length ? patch : null };
  };
  const mrSyncSaveBar = () => {
    if (!mr) return;
    const dCnt = mrDiffCount(mrSnap(m.cfg), mr), sb = qs('#mr-save-btn'), dl = qs('#mr-dirty');
    if (sb) sb.disabled = busy || dCnt === 0;
    if (dl) tx(dl, dCnt ? pl(dCnt, 'unsaved change') : '');
  };
  const custSections = (showRi = true) => {
    const { ars, ri, rb } = m.cust, aRules = arr(ars?.rules), aSlots = arr(ars?.slots);
    const dSec = (a, t, ...k) => h('div', 'diag-cust', { [a]: '1' }, sec(t, ...k));
    const evV = v => (v != null ? V(`${$s(v)} EV`, sgnC(v, K_WT, K_MT)) : V(DH, K_MT));
    const riFacts = showRi && ri ? ok([
      ri.base_p50 != null && ['Base P50 ', $(ri.base_p50)], ri.final_p50 != null && ['Active P50 ', $(ri.final_p50)],
      ri.p50_delta != null && ['P50 Δ ', $s(ri.p50_delta), '', sgnC(num(ri.p50_delta), K_WT, '')],
      ri.total_delta_expected_amount != null && ['EV Δ ', $s(ri.total_delta_expected_amount), '', sgnC(num(ri.total_delta_expected_amount), K_WT, '')],
    ]) : [];
    const rulesSec = aRules.length && dSec('data-diag-rules', 'Active rules', riFacts.length && fFacts(riFacts), L(...aRules.map(r => {
      const dEv = numOpt(r.delta_expected_amount), cs = obj(r.category_shifts), rds = arr(r.rollup_deltas), flg = num(r.flags_added);
      const { review_by: rby, review_overdue: rov, deals_affected: da0, impact_summary: imp } = r;
      const vEl = dEv != null ? evV(dEv) : V(cs ? `${pl(num(cs.deals_shifted), 'deal')} shifted` : (rds.length ? pl(rds.length, 'node') : (flg > 0 ? pl(flg, 'flag') : DH)), dEv == null && !cs && !rds.length && !flg ? K_MT : '');
      const sub = ok([str(r.reason), str(r.owner), da0 != null && pl(num(da0), 'deal'), !rov && isStr(rby) && `Review by ${rby}`]).join(' · ');
      return D(K_DG, GR(S0(B(str(r.label || r.id)), S(K_DTG, isStr(r.step) && rp(un(r.step)), r.source === 'rulebook' && rp('Rulebook', K_MD), rov && rp(`Review overdue${isStr(rby) ? ` (${rby})` : ''}`))), E(sub)), vEl, S(K_MT, str(imp) || (cs?.dollars_shifted != null ? $(cs.dollars_shifted) : '')));
    })));
    const slotsSec = aSlots.length && dSec('data-diag-slots', 'Active SQL slots', L(...aSlots.map(sl => {
      const { slot_name: sn, deals_affected: da0, impact_summary: imp, query_ref: qr, sql_preview: spv } = sl;
      const row = D(K_DG, GR(S0(B(str(sl.summary || un(sn))), S(K_DTG, isStr(sl.step) && rp(un(sl.step), K_MD), sl.supports_point_in_time === false && rp('Live only'))), E(ok([un(sn), da0 != null && pl(num(da0), 'deal')]).join(' · '))), evV(numOpt(sl.delta_expected_amount)), S(K_MT, str(imp)));
      const sqlBlk = m.isOwner && (isStr(qr) || isStr(spv)) ? h('div', 'slot-sql-wrap', { 'data-slot-sql': '1' }, isStr(qr) && S(K_MT, `Query: ${qr}`), isStr(spv) && h('code', 'slot-sql', 0, str(spv))) : null;
      return sqlBlk ? D0(row, sqlBlk) : row;
    })));
    const { rulebook_version: rv, overrides_rulebook: rbOv, inherited_shared_rule_ids: inh, overridden_keys: ovK, overridden_rule_ids: ovR, summary: rbSum } = rb || {};
    const rbSec = rb && (rv != null || rbOv || arr(ovK).length || arr(ovR).length || arr(inh).length || isStr(rbSum)) && dSec('data-diag-rulebook', 'Workspace Rulebook',
      fFacts(ok([rv != null && ['Version ', `v${rv}`], ['Status ', rbOv ? 'Overrides rulebook' : 'Inherits rulebook', '', rbOv ? K_WT : K_GD], arr(inh).length && ['Shared rules ', arr(inh).join(', ')], arr(ovK).length && ['Overridden definitions ', arr(ovK).join(', ')], arr(ovR).length && ['Overridden rules ', arr(ovR).join(', ')]])),
      isStr(rbSum) && nt(rbSum));
    return { rulesSec, slotsSec, rbSec, hasCust: !!(aRules.length || aSlots.length) };
  };
  const confirmBox = expAct => (pendC && pendC.act === expAct ? D('confirm-card',
    D('confirm-body', B('Confirm action'), P(pendC.sum)),
    D('confirm-acts', sAct('cancel_confirm', 'Cancel', '', '', dis()), okB('confirm_write', busy ? 'Working…' : pendC.lbl, pendC.ic || K_CK))) : null);
  const sec = (t, ...k) => D0(D('sec-head', t), ...k);
  const dgR = (a, b, c, d, cl = '') => D(K_DG, GR(B(a), E(b)), V(c), S(cx(K_MT, cl), d));
  const pickRow = (g, lk, t, sb, ck, d) => { const ld = busy && loadKey === lk; return btn(g, cx(K_RW, ld ? K_LDG : ''), d, GR(B(t), sb && E(ld ? 'Loading…' : sb)), ld ? S('spin') : ic(ck ? K_CK : K_CV)); };
  const scnL = (xs, aId, sDis) => L(...xs.map(x => pickRow(`scn:${x.id}`, x.id, x.title, x.description, aId === x.id, sDis())));
  const subOf = () => `${m.ct.sub} of ${m.ct.tot} submitted`, sdn = r => r.name || r.email, stNote = n => n.st && nt(STALE_MSG, K_WN2);
  const al = l => ({ [AL]: l }), dis = () => (busy ? { [K_FL2]: K_TT } : 0), revGo = k => `${m.lk || roViewer() ? K_DT : K_ED}:${k}`;
  const btn = (g, c, a, ...k) => h(K_BTN, c, { type: K_BTN, 'data-go': g, ...(a || {}) }, ...k), B2 = (g, c, ...k) => btn(g, c, 0, ...k);
  const ib = (g, l, i, a) => btn(g, 'icon', { ...al(l), ...(a || {}) }, ic(i));
  const act = (g, t, i = '', c = '', a = 0) => btn(g, cx('act', c), a, i && ic(i), t);
  const sAct = (g, t, i = '', c = '', a = 0) => act(g, t, i, cx('subtle', c), a);
  const nxt = (g, t, c = '', a = 0) => btn(g, cx('act next', c), a, t, ic(K_RGT));
  const lvls = () => m.clb, scns = () => VIEW_ORDER.map(i => m.clb[i]);
  const spN = (n, r = '') => splitPersonLabel(n.l, r), pName = n => spN(n)[0] || n.l, dtG = k => `${K_DT}:${k}`, edG = k => `${K_ED}:${k}`;
  const edBtn = n => btn(edG(n.k), `act ${K_PR}`, dis(), n.sub ? 'Edit forecast' : 'Submit forecast');
  const hd = (t, s = '', r = null) => D('between title', D0(H2(t), P(s)), r), pg = (t, s, ...k) => D0(hd(t, s), ...k);
  const avHd = (n, t, s = '', r = null) => D('between title', D('flex av-title', createAvatar(document, pName(n), { lg: true, dot: avDot(n) }), D(K_GR, H2(t), P(s))), r);
  const bp = (c, ic0, ...k) => D(cx(K_BP, c), D(cx(K_BPI, ic0), ...k));
  const rcR = (l, r) => D('between rcpt-row', S(K_MT, l), r);
  const seal = lk => D(cx('bp-seal', lk ? 'is-lock' : ''), ic(lk ? K_LK : K_CK, 'seal-ic'));
  const nt = (t, c = K_NT) => P(t, c), okB = (g, t, i = '') => (i ? act(g, t, i, K_PR, dis()) : nxt(g, t, K_PR, dis()));
  const opt = (g, l, i, d = '') => B2(g, 'flex option', ic(i), S0(l), d && S(K_MT, d), i !== 'up' && ic(K_CV));
  const ft = (r, ask = true, x = '') => D(cx('actions', x), ask && sAct('ask', LBL_ASK, 'up', K_LF), r);
  const moreB = (c, g, n) => c && D(K_MR, sAct(g, `Show all ${n}`));
  const lkLbl = () => (m.wk ? `Lock week ${m.wk}` : 'Lock snapshot');
  const inp = (nm, val, ph, mx, lbl = ph) => { const e = h('input', 'line-input', { name: nm, maxlength: mx, ...al(lbl), placeholder: ph }); e.value = val || ''; return e; };
  const sel = (nm, os, val, lbl) => {
    const e = h('select', 'line-select', { name: nm, ...al(lbl) });
    os.forEach(([v, t]) => { const o = h('option', '', { value: v }, t); if ('' + v === '' + val) o.selected = true; ap(e, o); });
    return e;
  };
  const mkN = (k, p, ru, l, rl, em = '') => { const [nm, sg] = splitPersonLabel(l, ''); return { k, p, ru, l, nm, sg: lo(sg) === lo(rl) ? '' : sg, rl, em }; };
  const sdCur = d => sd.sm.get(d) || { wd: max(0, (sd.fW - d + 7) % 7), tm: sd.fT };
  const unmap = d => { const u = new Set(ok(d.ns.map(x => lo(x.em)))); return m.hr.filter(r => r.email && !u.has(lo(r.email))); };
  const recs = () => (m.os.length ? [...m.os].sort((a, b) => b.ov - a.ov) : (m.top && m.top.k !== m.ak ? [m.top] : []));
  const nRec = () => { const rs = recs(); return [rs, rs.find(r => r.k === nKey) || rs[0]]; };
  const clr = () => { err = ''; sy.c = null; };
  const errP = (all = false, x = null) => (all || err ? h('p', 'msg bad', { role: 'alert', id: 'fo-fc-err' }, err, x && ' ', x) : null);
  const clrErr = () => { if (err && !sy.c) { err = ''; const e = qs('#fo-fc-err'); if (e) tx(e, ''); } }, mkD = () => { dirty = true; clrErr(); };
  const cancelB = (g = K_BK) => sAct(g, 'Cancel', '', '', dis());
  const pageLbl = s => (s === K_HM ? LBL_SF : (PAGES[s] || cap(s)));
  const push = tr => stack.push([scr, mKey, inM, sc, rScp, rFlt, tr, pageLbl(scr)]);
  const $ = v => fm(v, m.sym), $s = v => fmtSigned(v, m.sym), $v = (a, b) => vsModel(a, b, m.sym);
  const $c = val => {
    const v = num(val), a = round(abs(v)), sg = v < 0 ? '\u2212' : '';
    if (!a) return `${m.sym}0`;
    if (a < 1e3) return `${sg}${m.sym}${a.toLocaleString('en-US')}`;
    if (a < 999950) return `${sg}${m.sym}${+(a / 1e3).toFixed(1)}K`;
    return `${sg}${m.sym}${(a / 1e6).toFixed(2)}M`;
  };
  const $cs = v => (num(v) > 0 ? `+${$c(v)}` : (num(v) < 0 ? $c(v) : `${m.sym}0`));
  const $cp = d => (d >= 999950 ? $c(d) : (d >= 1e4 && d % 100 ? $c(round(d / 100) * 100) : $c(d)));
  const rate = (v, b) => {
    if (!(b > 0)) return DH;
    const p = (v * 100) / b;
    return p > 0 && p < 0.5 ? '<1%' : (p < 100 && p >= 99.5 ? '<100%' : (p > 100 && p < 100.5 ? '>100%' : `${round(p)}%`));
  };
  const dLbl = () => { const l = max(m.ds.length, num(m.ml.oc)); return l === 2 ? 'See both deals' : (l === 1 ? 'See open deal' : `See ${l} deals`); };
  const cyc = () => ({ ...(m.pr ? { fiscal_period: m.pr } : {}), ...(m.ck ? { cycle_key: m.ck } : {}) });
  const edOf = n => (n ? n.ds.slice(0, 5) : []);
  const curD = () => { const e = edOf(edN()); return e[max(0, min(e.length - 1, dIdx))] || null; };
  const tagOf = x => x.tag || K_GN;
  const fFacts = xs => xs.length && FCT(...xs.map(([a, b, c, cl]) => S0(a, h('b', cl || '', 0, b), c || null)));
  const rp = (t, c = '') => S(cx(K_RP, c), t);
  const dealTag = d => {
    const fl = d.rf && !/^(?:on_track|none|ok|healthy)$/i.test(d.rf);
    const k = fl ? d.rf : (d.pt || (d.mb && !/^(?:unchanged|none)$/i.test(d.mb) ? d.mb : ''));
    if (!k) return null;
    const lbl = RISK_LBL[lo(k)] || MOVE_LBL[lo(k)] || cap(un(k));
    const cls = /^(?:past_due|serial_slipper|slipped_out|contracted)$/i.test(k) ? K_BD : (/^(?:pulled_in|new|expanded)$/i.test(k) ? K_GD : (d.pt && !fl ? K_MD : ''));
    return rp(lbl, cls);
  };
  const fmtTrV = (st, v) => {
    if (v == null || v === '') return DH;
    if (st === K_AM) return $(v);
    if (st === K_WP) { const n = num(v); return fmtPct1(n <= 1 && n >= 0 ? n * 100 : n); }
    const c = lo(v).replace(/\s+/g, '_');
    return CODE_VERDICT[c] || cap(un(c));
  };
  const buildChain = (tr, st) => {
    const xs = tr.filter(x => x.step === st);
    return !xs.length ? [] : (xs[0].src !== K_BLN && xs[0].b != null ? [{ src: K_BLN, l: 'Base', b: null, a: xs[0].b }, ...xs] : xs);
  };
  const chainRows = (st, ch) => ch.map(x => D('tr-step',
    S(cx(K_TGD, x.src === K_SQS ? K_MD : (x.src === 'rule' ? K_GD : '')), SRC_LBL[x.src] || cap(x.src)),
    S(K_GR, x.l),
    V(x.src === K_BLN || x.b == null ? fmtTrV(st, x.a) : `${fmtTrV(st, x.b)} → ${fmtTrV(st, x.a)}`)));
  const dismissTrace = (fb = false) => {
    if (!tracePop) return;
    const p = tracePop;
    tracePop = null;
    paint();
    if (fb && canFocus()) fc0(qs(`[data-trace="${p.id}:${p.step}"]`));
  };
  const dealRow = (dk, d) => {
    if (dk === K_OD) {
      const tg = dealTag(d), ev = d.ev != null ? ` · Exp ${$(d.ev)}` : '', sub = `${d.p} · ${d.sg} · Close ${d.cl}${ev}`;
      if (!d.tr.length) {
        return B2(`${K_DD}:${d.id}`, 'row odds-row', S(K_GR, B(d.t), tg && S(K_DTG, tg), E(sub)), V($(d.a)), D(`odds-col ${K_MD}`, V(d.od1), ' win odds'), ic(K_CV));
      }
      const hasS = st => d.tr.some(x => x.step === st);
      const trB = (st, cls, ...kids) => {
        const op = tracePop?.id === d.id && tracePop?.step === st;
        return h(K_BTN, cx('tr-trig', cls, op && K_OPN), {
          type: K_BTN, 'data-trace': `${d.id}:${st}`, 'aria-haspopup': 'dialog', [AE]: '' + op,
          ...al(`Inspect ${lo(STEP_LBL[st])} trace for ${d.t}`),
        }, ...kids, S('tr-dot'));
      };
      const catLast = hasS(K_FC) ? d.tr.filter(x => x.step === K_FC).at(-1)?.a : null;
      const catEl = catLast != null ? trB(K_FC, 'tr-cat', fmtTrV(K_FC, catLast)) : null;
      const rowEl = h('div', 'row odds-row has-trace', { 'data-go': `${K_DD}:${d.id}`, role: K_BTN, tabindex: 0 },
        S(K_GR, B(d.t), (tg || catEl) && S(K_DTG, tg, catEl), E(sub)),
        hasS(K_AM) ? trB(K_AM, K_VL, $(d.a)) : V($(d.a)),
        D(`odds-col ${K_MD}`, hasS(K_WP) ? trB(K_WP, K_VL, d.od1) : V(d.od1), ' win odds'), ic(K_CV));
      const pop = tracePop?.id === d.id && (() => {
        const st = tracePop.step;
        return h('div', 'tr-pop', { role: 'dialog', 'data-trace-pop': `${d.id}:${st}`, ...al(`${STEP_LBL[st]} trace for ${d.t}`) },
          D('between tr-pop-hd', B(`${STEP_LBL[st]} trace`), btn('tr_close', 'icon tr-x', al('Close trace'), ic('close'))),
          D('tr-chain', ...chainRows(st, buildChain(d.tr, st))),
          D('tr-pop-ft', btn(`${K_DD}:${d.id}`, 'act subtle small', 0, 'Deal details', ic(K_CV))));
      })();
      return D('tr-row-wrap', rowEl, pop);
    }
    if (dk === K_WN) return B2(`ask_won:${d.id}`, K_RW, GR(B(d.t), E(`${d.p} · Closed ${d.cl}`)), V($(d.a), K_GD), ic('up'));
    return R(GR(B(d.t), E(`${d.p} · ${d.sg} · Close ${d.cl}${d.rf ? ` · ${d.rf}` : ''}`)), V($(d.a)));
  };

  const vr = c => `var(--${c})`;
  const svg = (t, a, ...k) => {
    const n = document.createElementNS(SVG_NS, t);
    if (t === 'svg' && !a?.interactive) sa(n, AH, 'true');
    if (a) for (const x in a) if (a[x] != null && x !== 'interactive') sa(n, x, '' + a[x]);
    for (const c of k) if (c) ap(n, c);
    return n;
  };
  const sG = (a, ...k) => svg('g', a, ...k), sR = a => svg('rect', a);
  const pth = (d, st, sw, x) => svg('path', { d, ...(st ? { stroke: st } : {}), ...(sw ? { [K_SW]: sw } : {}), ...(x || {}) });
  const cir = (cx, cy, r, x) => svg('circle', { cx, cy, r, ...(x || {}) });
  const bar = (l, cls, x, w, y, ht, col, v, qP = null, dl = '') => D(cx(K_BR, qP != null || dl ? 'has-delta' : ''),
    isArr(l) ? S(cls, ...l) : S(cls, l),
    svg('svg', { height: 12 },
      sR({ ...(x != null ? { x: `${x.toFixed(2)}%` } : {}), width: `${w.toFixed(2)}%`, y, height: ht, rx: 1, fill: vr(col) }),
      qP != null && svg('line', { x1: `${qP.toFixed(2)}%`, x2: `${qP.toFixed(2)}%`, y1: 0, y2: 12, stroke: vr(K_MU), [K_SW]: 1.5, [K_DA]: '2 2' })),
    isArr(v) ? S(K_VL, ...v) : (dl ? S(K_VL, v, S('b-delta', dl)) : V(v)));

  const ic = (id, cls = 'ic') => svg('svg', { class: `${cls} ic-${id}`, viewBox: '0 0 24 24' }, svg('path'));
  const stamp = () => svg('svg', { class: 'stamp', viewBox: '0 0 16 21' }, svg('path', { class: 'p1' }), svg('path', { class: 'p2' }));
  const avDot = n => (n.ov ? K_BD : (n.st || n.late ? 'warn' : (n.sub ? 'ok' : 'pend')));

  const rad = (nm, os, sl, pf, cls = 'choices') => h('div', cls, { role: K_RGP, ...al(nm) }, ...os.map((o, i) => {
    const ck = sl === o;
    const dot = pf === 'vote' ? svg('svg', { viewBox: '0 0 16 16' },
      cir(8, 8, 6, { stroke: 'currentColor', fill: 'none' }), ck && cir(8, 8, 3.5, { fill: 'currentColor' })) : null;
    return btn(`${pf}${i}`, '', { role: K_RAD, [K_AC]: ck, tabindex: (sl || os[0]) === o ? 0 : -1 }, dot, o);
  }));
  const rTab = (nm, os, sl, pf) => rad(nm, os, sl, pf, K_RAD);

  const gw = () => { const rw = gr(root)?.width || gr(document.body)?.width || 860, w = rw > 0 ? min(860, rw) : 700; return max(230, round(w - (w <= 355 ? 24 : w <= 590 ? 32 : 48))); };
  const rCtx = () => {
    try {
      const xs = [`ForkOps: ${m.pkg}`, m.mL || m.pr, m.tier, scr, m.an && `call=${$(m.an.ml)}`, m.ml.p50 != null && `p50=${$(m.ml.p50)}`, m.lk && 'locked'];
      updC?.(ok(xs).join(' · '));
    } catch {}
  };

  const pN = () => (m.isMo ? 'month' : 'quarter'), pPl = () => (m.isMo ? 'months' : 'quarters');
  const canPickP = () => m.traj.length > 0 || (!!refP && m.availP.length > 1);

  const mast = () => {
    if (isHome()) {
      const ttl = selPkg ? btn('flows', 'flag-btn', al('Switch ForkOps view'), LBL_SF, ic(K_DWN)) : LBL_SF;
      const per = m.wkL ? (canPickP()
        ? btn('period_pick', 'period-btn', al(`View ${pN()} trajectory`), S('long', m.wkL), S('short', m.wkS), ic(K_DWN))
        : FL(S(`${K_MT} long`, m.wkL), S(`${K_MT} short`, m.wkS))) : null;
      return D('mast between', D('flex flag', stamp(), ttl, per),
        FL(m.due && btn(K_SC, 'time-link', al('View schedule'), D('flex deadline', ic('clock'), m.due)), ib('options', 'More options', 'more')));
    }
    return D('mast between', act(K_BK, stack.length ? stack[stack.length - 1][7] : LBL_SF, K_BK, K_BK),
      FL(m.wkL && S(K_MT, m.wkL), scr === K_MD && ib('options', 'More options', 'more'), ib(K_HM, 'Close', 'close')));
  };

  const applyDeals = (items, st) => {
    const q = lo(st.q), rp = st.rep;
    const flt = items.filter(d => (!rp || d.p === rp) && (!q || lo(`${d.t}\0${d.p}\0${d.sg || ''}\0${d.cl || ''}\0${d.rf || ''}`).includes(q)));
    flt.sort((a, b) => {
      if (st.by === 'wp') return ((num(a.wp, -1) - num(b.wp, -1)) * st.dir) || (b.a - a.a);
      if (st.by === 'iso') {
        const ai = a.iso || '', bi = b.iso || '';
        return !ai && !bi ? (b.a - a.a) : (!ai ? 1 : (!bi ? -1 : ai.localeCompare(bi) * st.dir || (b.a - a.a)));
      }
      return (a.a - b.a) * st.dir || a.t.localeCompare(b.t);
    });
    return [flt, flt.reduce((s, d) => s + d.a, 0)];
  };

  const dSortTabs = (key, st) => h('div', K_RAD, { role: K_RGP, ...al('Sort deals') }, ...DSORTS[key].map(([c, lb]) => {
    const ck = st.by === c;
    return btn(`dsort:${key}:${c}`, '', { role: K_RAD, [K_AC]: ck, tabindex: ck ? 0 : -1 }, `${lb}${ck ? (st.dir < 0 ? ' ↓' : ' ↑') : ''}`);
  }));

  const dealParts = (key, items, rowFn, capN, expK, emptyTxt, capD = false) => {
    const st = df[key], [flt, sumA] = applyDeals(items, st), hasF = !!(st.q || st.rep);
    const lim = exp[expK] || flt.length <= capN ? flt : flt.slice(0, capN);
    const rows = lim.length ? lim.map(rowFn) : [nt(hasF ? 'No deals match this filter.' : emptyTxt)];
    const cnt = hasF ? `${flt.length} of ${items.length} · ${$(sumA)}` : `${pl(items.length, 'deal')}${items.length ? ` · ${$(sumA)}` : ''}`;
    const mLbl = capD && !hasF ? `${flt.length} on docket` : flt.length;
    return [rows, cnt, flt.length > capN && !exp[expK] ? moreB(true, expK, mLbl) : null, hasF];
  };

  const dealBar = (key, items, ph, cntTxt, hasF) => {
    const st = df[key], rMap = new Map();
    for (const d of items) if (d.p) rMap.set(d.p, (rMap.get(d.p) || 0) + 1);
    const reps = [...rMap.keys()].sort((a, b) => a.localeCompare(b));
    return D('deal-ctrl',
      D('deal-qbar', inp(`dq:${key}`, st.q, ph, 60, ph),
        reps.length > 1 && sel(`drep:${key}`, [['', 'All reps'], ...reps.map(r => [r, `${r} (${rMap.get(r)})`])], st.rep, 'Filter by rep')),
      D('deal-sbar', dSortTabs(key, st),
        FL(S(`${K_MT} deal-count`, cntTxt), hasF && sAct(`dclear:${key}`, 'Clear', '', K_SM))));
  };

  const on = (el, evs) => { for (const k in evs) el.addEventListener(k, evs[k]); };
  const sA = (n, o) => { for (const k in o) sa(n, k, '' + o[k]); return n; };
  const sTxt = (x, y, t, cls = '', c = K_IN, an = 'middle') => { const n = svg('text', { x, y, class: cls, fill: vr(c), 'text-anchor': an }); tx(n, t); return n; };
  const mlP = (d, c, w = 1, a) => pth(d, vr(c), w, { fill: 'none', ...(a || {}) });
  const mlL = (x, y, X, Y, c = K_TR, t = 1, a) => mlP(`M${x} ${y}L${X} ${Y}`, c, t, a);
  const mlDia = (x, y, r = 6) => pth(`M${x} ${y - r}l${r} ${r}-${r} ${r}-${r}-${r}Z`, vr(K_PP), 1.5, { fill: vr(K_MD) });

  const mlCurve = pts => {
    const sl = pts.slice(1).map(([x, y], i) => (y - pts[i][1]) / (x - pts[i][0] || 1));
    const tg = pts.map((_, i) => { const a = sl[i - 1], b = sl[i]; return a * b > 0 ? (2 * a * b) / (a + b) : 0; });
    const f = x => x.toFixed(2);
    return pts.slice(1).reduce((cmd, [x, y], i) => {
      const [xx, yy] = pts[i], dx = (x - xx) / 3;
      return `${cmd}C${[xx + dx, yy + dx * tg[i], x - dx, y - dx * tg[i + 1], x, y].map(f).join(' ')}`;
    }, `M${pts[0].map(f).join(' ')}`);
  };

  const dismissMlMenu = (fb = false) => {
    if (!mlMenu) return;
    const { list, b } = mlMenu;
    mlMenu = null; list.remove(); sa(b, AE, K_TR2);
    if (fb) fc0(b);
  };

  const mlView = base => {
    const ml = m.ml, vis = ml.dist?.vis;
    if (vis) { const pk = base ? vis.baseline : (vis.open || vis.baseline); if (pk) return pk; }
    const cc = base && ml.hc ? max(0, num(ml.cc)) : 0, expV = base && ml.hc ? num(ml.cp) : num(ml.p50);
    const p10V = base && ml.hc && ml.cp10 != null ? ml.cp10 : num(ml.p10, ml.w), p90V = base && ml.hc && ml.cp90 != null ? ml.cp90 : num(ml.p90, expV);
    const qV = ml.q > 0 ? ml.q : null, sh = { won: $(ml.w), expected: $(expV), open: $(ml.wo != null ? num(ml.wo) : max(0, num(ml.p50) - ml.w)), new: $(cc), left: $(max(0, expV - ml.w)), p10: $(p10V), p90: $(p90V), pipe: $(ml.op) };
    const rt = max(p90V, expV, qV || 0, ml.w, 1) * 1.018, pos = {};
    [[K_WN, ml.w], ['mean', expV], ['p10', p10V], ['p90', p90V], ['quota', qV || 0]].forEach(([k, v]) => { pos[k] = max(0, min(1, v / rt)); });
    return {
      kind: 'none', scenario: base ? L_FR : L_OO, short: sh, display: sh,
      deals: pl(max(m.ds.length, num(ml.oc)), 'deal'), wins: pl(max(m.won.length, num(ml.wc)), 'deal'),
      gauge: { positions: pos, quota: qV && $(qV), quota_long: qV && $(qV), gap: qV && $(abs(qV - expV)), gap_above: qV > expV, hit: null },
      chart: { p10: 0, mean: 0.5, p90: 1, quota: null }, slices: [],
    };
  }

  const mlGauge = (d, base) => {
    const s = d.short, v = d.display, g = d.gauge, p = g.positions, w = gw(), mob = w < 530, hasQ = !!g.quota;
    const X = k => 3 + num(p[k]) * (w - 6), a = X(K_WN), b = X('mean'), lo = X('p10'), hi = X('p90'), q = X('quota');
    const zn = (goK, cls, lbl, ...c) => btn(goK, `zone ${cls}`, { ...al(lbl), 'data-z': cls }, ...c);
    const won = zn(K_WD, 'bank', `${v.won} won${d.wins ? `. See ${d.wins}` : ''}`, V(s.won), B(K_WN));
    const left = b > a + 8 ? zn(K_RG, 'add', `${v.left} still to close. See sources`, V(`+${s.left}`), B('still to close')) : null;
    const qAnchored = hasQ && q <= w - (mob ? 96 : 130);
    const plan = hasQ ? zn(K_RG, cx('plan', qAnchored ? 'is-anchored' : ''), `${g.quota_long} quota`, V(g.quota), S('thin-hide', 'quota')) : null;
    const rng = btn(K_RG, 'rLbl', { ...al(`Explore landing range, ${v.p10} to ${v.p90}`), 'data-z': K_RG }, '80% likely range', V(`${s.p10}–${s.p90}`), ic(K_CV));
    const desc = D('gread');
    desc.hidden = true;
    const art = svg('svg', { class: 'scale', viewBox: `0 0 ${w} 86`, width: w, height: 86 });
    const tot = floor((w - 6) / (mob ? 5.5 : 6.4)), mks = ['', ''];
    for (let i = 0; i < tot; i++) {
      const x = 3 + ((i + 0.5) * (w - 6)) / tot;
      if (x > b - 3 || abs(x - a) < 2.2) continue;
      const u = i % 5 === 0 ? 10 : 7;
      mks[x < a ? 0 : 1] += `M${x.toFixed(1)} ${37 - u}v${u * 2}`;
    }
    const guide = mlL(0, 70, max(0, lo - 7), 70, K_MD, 1, { opacity: 0.38 });
    const ndl = sG({ class: 'needle', opacity: 0 }, mlL(0, 26, 0, 49, K_PP, 4), mlL(0, 24, 0, 50, K_MD, 1.5), cir(0, 24, 2.5, { fill: vr(K_MD) }));
    ap(art, ...ok([
      mks[0] && mlP(mks[0], K_WN, mob ? 2.5 : 3), mks[1] && mlP(mks[1], K_IN, mob ? 2.2 : 2.8),
      a > 5 && mlL(a, 24, a, 50, K_WN, 1.4), hasQ && mlL(q, 26, q, 54, K_MU, 1.4, { [K_DA]: '2 3' }),
      guide, sR({ x: lo, y: 64, width: max(2, hi - lo), height: 12, fill: vr('tint') }),
      ...[lo, hi].map(x => mlL(x, 62, x, 78, K_MD, 1.4)), mlL(b, 36, b, 77, K_MD, 1.5), mlDia(b, 37, 7), ndl,
    ]));
    const z = h('div', 'ms', { role: K_GRP, ...al('Closed won, revenue still to close and the 80% likely range') }, art, won, left, plan, rng, desc);
    const qPos = qAnchored ? max(mob ? 116 : 152, min(w - (mob ? 76 : 108), q)) : w;
    if (qAnchored) sp(z, '--qpos', `${round(qPos)}px`);
    let ctr = max(mob ? 142 : 172, min(hasQ && !qAnchored ? w - (mob ? 112 : 162) : w - 82, mob ? (hasQ ? w * 0.526 : w * 0.61) : (a + b) / 2));
    if (qAnchored && abs(ctr - qPos) < (mob ? 105 : 148)) {
      const rightGap = w - qPos, leftGap = qPos - max(a, 96);
      ctr = rightGap >= leftGap
        ? min(w - (mob ? 84 : 112), max(qPos + (mob ? 108 : 148), (qPos + max(b, qPos + 120)) / 2))
        : max(mob ? 132 : 164, min(qPos - (mob ? 108 : 148), (a + qPos) / 2));
    }
    sp(z, '--add', `${round(ctr)}px`);
    let key = '', last = null;
    const align = () => {
      const ew = (desc.hidden ? rng : desc).offsetWidth || 0, edge = ew > 0 ? ew + 12 : min(lo - 7, mob ? 225 : 268);
      const stacked = ew > 0 ? lo < ew + 18 : lo < (mob ? 205 : 250);
      clT(z, 'is-stacked', stacked);
      sa(guide, 'd', `M${min(lo - 7, edge)} 70H${max(0, lo - 7)}`);
      guide.style.visibility = stacked || edge > lo - 11 ? K_HID : 'visible';
    };
    view?.requestAnimationFrame?.(align); document.fonts?.ready?.then?.(align); align();
    const clear = () => {
      key = ''; desc.hidden = true; rng.style.opacity = ''; sa(ndl, K_OP, 0);
      last?.removeAttribute('data-current'); last = null;
      if (activeClr === clear) activeClr = null;
      align();
    };
    const area = (x, y) => (y < 23 ? (hasQ && (qAnchored ? abs(x - qPos) <= 58 : x > w - (mob ? 81 : 115)) ? 'plan' : (x < a ? 'bank' : 'add'))
      : (y >= 54 ? (x >= lo - 8 && x <= lo + 8 ? 'p10' : (x >= hi - 8 ? 'p90' : (abs(x - b) < 9 ? 'mean' : K_RG)))
        : (hasQ && abs(x - q) <= 10 ? 'plan' : (abs(x - b) < 11 ? 'mean' : (x > b ? (hasQ && x < q ? 'gap' : K_RG) : (x < a ? 'bank' : 'add'))))));
    const read = (k, x) => {
      if (activeClr && activeClr !== clear) activeClr();
      activeClr = clear;
      sA(ndl, { opacity: k === 'bank' || k === 'add' || k === 'gap' ? 1 : 0, transform: `translate(${max(2, min(w - 2, x))},0)` });
      if (k === key) return;
      key = k; last?.removeAttribute('data-current');
      last = { bank: won, add: left, plan }[k] || null;
      if (last) sa(last, 'data-current', '');
      const hn = base && m.ml.hc;
      const ch = {
        bank: [B('Won'), V(v.won), d.wins && `· ${d.wins}`],
        add: hn ? [V(v.left), '=', V(v.open), 'open +', V(v.new), 'new'] : [V(v.open), 'from open'],
        mean: [B('Expected'), V(v.expected)],
        p10: [B('P10'), '· 90% ≥', V(v.p10)],
        p90: [B('P90'), '· 10% ≥', V(v.p90)],
        plan: [B('Quota'), V(g.quota_long), g.hit && `· ${g.hit} hit`],
        gap: [V(g.gap), g.gap_above ? 'to quota' : 'above quota'],
        range: [V(`${v.p10} – ${v.p90}`)],
      };
      rng.style.opacity = '0'; desc.hidden = false;
      rc(desc, ...ok(ch[k] || ch.range));
      if (k === 'add' && hn && desc.offsetWidth > 0 && desc.offsetWidth > lo - 7) rc(desc, V(v.left), '=', V(v.open), '+', V(v.new));
      align();
    };
    const pt = e => {
      const r = gr(z) || { left: 0, top: 0 }, x = e.clientX - r.left, y = e.clientY - r.top, t = e.target?.closest?.('button[data-z]');
      return [t && y < 22 ? t.dataset.z : area(x, y), x];
    };
    const mv = e => { if (e.pointerType !== K_TCH) read(...pt(e)); };
    on(z, {
      [K_PMV]: mv, pointerenter: mv, [K_PLV]: clear, [K_FOU]: clear,
      [K_FIN]: e => {
        const k = e.target?.dataset?.z;
        if (!k) return;
        let vis = true;
        if (view?.getComputedStyle && e.target.matches) try { vis = e.target.matches(':focus-visible'); } catch {}
        if (vis) read(k, { bank: a / 2, add: ctr, plan: q, range: b }[k] ?? b);
      },
    });
    z.addEventListener('click', e => { if (!e.detail) return; stp(e); const [k] = pt(e); clear(); go(k === 'bank' ? K_WD : K_RG, false); }, true);
    return z;
  }

  const mlBuildTree = (d, base, mX, w, spikes) => {
    const s = d.short, srcs = ok([[K_WD, s.won, 'Won', d.wins, K_GD], [K_OD, `+${s.open}`, 'From open', d.deals, ''], !spikes && base && m.ml.hc && ['new_deals', `+${s.new}`, 'From new', 'Create & close', K_MD]]);
    const tr = svg('svg', { viewBox: `0 0 ${w} 49`, width: w, height: 49 }), mid = w / 2, x0 = (w * 0.5) / srcs.length, xL = (w * (srcs.length - 0.5)) / srcs.length;
    ap(tr,
      mlP(`M${mX} 0 C${mX} 16 ${mid} 4 ${mid} 19`, K_TR),
      mlP(`M${x0} 48 V37 Q${x0} 29 ${x0 + 8} 29 H${mid - 44} M${mid + 44} 29 H${xL - 8} Q${xL} 29 ${xL} 37 V48`, K_TR),
      sTxt(mid, 33, 'How it’s built', 'cap', K_MU),
      ...(srcs.length === 3 ? [mlL(mid, 40, mid, 48)] : []));
    return D('mlb', tr, D('mlbr', ...srcs.map(([gk, v, t, sb, st]) => btn(gk, 'mlsrc', al(`${t} ${v}, ${sb}. View details`), V(v, st), S('mlsl', t, ic(K_CV)), S('mlss', sb)))));
  }

  const mlRange = (d, base) => {
    const spikes = d.kind === 'spikes', g = d.gauge, hasQ = !!g.quota, sls = d.slices;
    const w = gw(), sm = w < 530, rm = sm ? 116 : 145, y = 40 + rm, H = y + 59, X = x => 3 + x * (w - 6);
    const lo = X(d.chart.p10), hi = X(d.chart.p90), mX = X(d.chart.mean);
    const lead = D('mlo'), det = D('mls'), ro = h('div', 'mlrd', { [K_ALV]: 'polite', 'aria-atomic': K_TT }, lead, det);
    const hint = S('mlh', ic('drag'), S('showHint', 'Drag for odds'), S('shortHint', 'Scrub'));
    const rst = h(K_BTN, 'mlrs', { type: K_BTN, ...al('Reset selection') }, ic(K_RS), 'Reset');
    rst.hidden = true;
    const topbar = D('mlr', H2(`Where the ${pN()} could land`), hint, rst);
    if (d.kind === 'none' || !sls.length) {
      rc(lead, B(d.short.expected), 'projected.');
      rc(det, 'All projected revenue is closed won.');
      return D0(topbar, ro, mlBuildTree(d, base, w / 2, w, true));
    }
    const art = svg('svg', { class: 'chart', width: w, height: H, viewBox: `0 0 ${w} ${H}` });
    const plot = h('div', 'mlp', { role: K_SLR, tabindex: 0, ...al(spikes ? 'Inspect each possible landing' : 'Inspect outcomes by threshold'), [K_AVM]: 0, [K_AVX]: sls.length - 1, [K_AOR]: K_HZ }, art);
    const cid = `fo-ml-${++svgUid}-`, url = s => `url(#${cid}${s})`, defs = svg('defs');
    const px = sls.map(v => [X(v.x), y - v.h * rm]), anc = sG(), slG = sG({ visibility: K_HID }), ndl = sG();
    let pMk = null, bOd = null, sBx = null;
    ap(art, defs);

    if (!spikes) {
      const dp = mlCurve([[3, px[0][1]], ...px, [w - 3, px[px.length - 1][1]]]), ar = `${dp}L${w - 3} ${y}H3Z`;
      const gt = (nm, l, r) => svg('clipPath', { id: cid + nm }, sR({ x: l, y: 0, width: max(0, r - l), height: y + 1 }));
      const fl = (c, op = 1) => pth(ar, 0, 0, { fill: vr(c), opacity: op });
      ap(defs, gt('in', lo, hi), svg('clipPath', { id: `${cid}ar` }, pth(ar)));
      const gap = sm ? 53 : 66, mid = (lo + hi) / 2;
      ap(art, ...ok([
        sTxt(lo / 2, 17, sm ? '10%' : '10% below', 'cap', K_MU),
        sTxt(mid, 17, '80% likely range', 'mid', K_MD),
        sTxt((hi + w) / 2, 17, sm ? '10%' : '10% above', 'cap', K_MU),
        mid - lo > gap + 6 && mlP(`M${lo} 18v-2q0-4 4-4H${mid - gap}M${hi} 18v-2q0-4-4-4H${mid + gap}`, K_MD, 1, { opacity: 0.54 }),
        fl(K_STN), mlP(dp, K_TR, 1.5),
        sG({ [K_CL]: url('in') }, fl('tint'), mlP(dp, K_MD, 2.2)),
        ...[lo, hi].map(x => mlL(x, 23, x, y + 5, K_MD, 1, { [K_DA]: '2 3', opacity: 0.66 })),
      ]));
      if (hasQ && d.chart.quota != null) {
        const xq = X(d.chart.quota), nearM = abs(xq - mX) < 55;
        ap(defs, gt('qt', xq, w));
        pMk = sG(0, sG({ [K_CL]: url('qt') }, fl(K_WN, 0.22), mlP(dp, K_WN, 2)));
        const sd = w - xq < (sm ? 53 : 102) ? 'end' : 'start', lx = sd === 'end' ? xq - 7 : (xq > hi - 40 && xq < hi + 6 ? hi + 6 : xq + 7);
        ap(pMk, mlL(xq, 34, xq, y, K_WN, 1.5, { [K_DA]: '2 4' }), cir(xq, 34, 3, { fill: vr(K_WN) }), sTxt(lx, nearM ? 52 : 38, g.quota + (sm ? '' : ' quota'), 'tick', K_WN, sd));
        ap(art, pMk);
      } else if (hasQ && d.chart.quota_below) {
        pMk = sG(0, sTxt(6, 36, `← ${g.quota} quota below range`, 'tick', K_WN, 'start'));
        ap(art, pMk);
      }
      bOd = sR({ x: 0, y: 0, width: 1, height: y, fill: vr(K_MD), opacity: 0.19 });
      sBx = sR({ x: 0, y: 0, width: 1, height: y, fill: vr(K_MD), opacity: 0.64 });
      ap(slG, sG({ [K_CL]: url('ar') }, bOd, sBx));
      ap(anc, mlL(mX, 32, mX, y + 4, K_MD, 1.5), mlDia(mX, 32, 6.7));
      [[max(52, min(lo, mX - (sm ? 52 : 68))), d.short.p10, sm ? 'P10' : 'P10 · Downside', 0], [mX, d.short.expected, 'Expected', 1], [min(w - 52, max(hi, mX + (sm ? 52 : 68))), d.short.p90, sm ? 'P90' : 'P90 · Upside', 0]].forEach(([tx, tv, tl, em]) => {
        ap(anc, sTxt(tx, y + 24, tv, em ? 'mean' : 'pNum', em ? K_MD : K_IN), sTxt(tx, y + 42, tl, 'cap', em ? K_MD : K_MU));
      });
    } else {
      sls.forEach((sl, i) => {
        const [sx, sy] = px[i];
        ap(art, mlL(sx, sy + 5, sx, y - 1, 'tint', sm ? 10 : 14), cir(sx, sy, 5, { fill: vr(K_MD) }), sTxt(sx, sy - 13, sl.chance, 'pNum', K_MD), sTxt(sx, y + 23, sl.compact, 'pNum'), ...(sl.outcome ? [sTxt(sx, y + 41, sl.outcome, 'cap', K_MU)] : []));
      });
      ap(anc, mlL(mX, 48, mX, y, K_MD, 1.4, { [K_DA]: '2 4' }), mlDia(mX, 47, 6), sTxt(mX, 17, d.short.expected, 'mean', K_MD), sTxt(mX, 33, 'Mean', 'cap', K_MU));
    }
    ap(slG, ndl); ap(art, mlL(3, y, w - 3, y, K_TR), anc, slG);

    let cur = null, pin = false, hld = false;
    const defI = spikes ? min(1, sls.length - 1) : max(0, sls.findIndex(sl => sl.b >= (d.chart.quota ?? d.chart.mean)));
    const utter = el => Array.from(el.childNodes, c => c.textContent).join(' ');
    const baseSub = () => (base && m.ml.hc ? `Includes ${d.short.new} from new deals.` : 'Open deals only.');

    const rest = () => {
      cur = null; rst.hidden = true; hint.hidden = false; sa(slG, K_VIS, K_HID); if (pMk) sa(pMk, K_OP, 1);
      if (spikes) {
        const sc0 = d.spikes_copy || { lead_em: `${sls.length} finishes`, lead_rest: `from ${d.deals}.`, detail: `${d.short.expected} average.` };
        rc(lead, B(sc0.lead_em), sc0.lead_rest); rc(det, sc0.detail);
      } else if (hasQ && g.hit) {
        rc(lead, h('b', K_GD, 0, g.hit), 'chance of hitting', V(g.quota), 'quota.');
        rc(det, d.chart.quota != null ? 'Green tail shows outcomes at or above quota.'
          : (d.chart.quota_below ? `All outcomes exceed ${g.quota} quota.` : baseSub()));
      } else {
        rc(lead, h('b', K_MD, 0, '80% likely'), K_BW, V(d.short.p10), 'and', V(d.short.p90));
        rc(det, baseSub());
      }
      sA(plot, { [K_AVN]: defI, [K_AVT]: `${utter(lead)} ${utter(det)}` });
    };
    const clear = () => { pin = false; hld = false; rest(); if (activeClr === clear) activeClr = null; };
    const inspect = i => {
      if (i < 0 || i >= sls.length || cur === i) return;
      if (activeClr && activeClr !== clear) activeClr();
      activeClr = clear; cur = i;
      const sl = sls[i], x = X(sl.a), rX = X(sl.b), [cx, cy] = px[i];
      if (pMk) sa(pMk, K_OP, 0); sa(slG, K_VIS, 'visible'); hint.hidden = true; rst.hidden = false;
      rc(ndl, ...(!spikes
        ? (sA(bOd, { x, width: max(0, w - 3 - x) }), sA(sBx, { x, width: max(1, rX - x) }), [mlL(x, 29, x, y, K_IN, 1.3), cir(cx, cy, 4.8, { stroke: vr(K_PP), [K_SW]: 2, fill: vr(K_IN) })])
        : [mlL(cx, cy + 4, cx, y - 2, K_MD, sm ? 10 : 14), cir(cx, cy, 6, { fill: vr(K_IN), stroke: vr(K_PP), [K_SW]: 1.5 })]));
      if (!spikes && !i) rc(lead, B(sl.odds), 'of outcomes, including the lower tail.');
      else rc(lead, h('b', K_MD, 0, sl.odds), 'chance of at least', V(sl.threshold));
      rc(det, V(sl.label), '·', B(sl.chance), spikes ? 'exactly' : 'in slice');
      sA(plot, { [K_AVN]: i, [K_AVT]: `${sl.odds} at or above ${sl.threshold}, ${sl.chance} in ${sl.label}` });
    };
    const lkp = e => { const r = gr(plot), p = r && r.width > 0 ? (e.clientX - r.left - 3) / (w - 6) : 0.5, i = sls.findIndex(sl => p < sl.b); return i < 0 ? sls.length - 1 : i; };
    on(rst, { click: clear });
    const t0 = Date.now(), mvP = e => { if (hld || (!pin && e.pointerType !== K_TCH && Date.now() - t0 > 150)) inspect(lkp(e)); };
    on(plot, {
      [K_PDN]: e => { if (e.button != null && e.button !== 0) return; hld = true; pin = false; try { plot.setPointerCapture?.(e.pointerId); } catch {} inspect(lkp(e)); },
      [K_PMV]: mvP,
      [K_PUP]: e => { if (hld) { inspect(lkp(e)); hld = false; pin = true; } },
      [K_PLV]: () => { if (cur != null && !hld && !pin) clear(); },
      [K_PCN]: clear,
      [K_KDN]: e => {
        const hr = cur ?? defI, v = { [K_AL]: hr - 1, [K_AD]: hr - 1, [K_AR]: hr + 1, [K_AU]: hr + 1, Home: 0, End: sls.length - 1, Enter: hr, ' ': hr }[e.key];
        if (v != null) { pd(e); stp(e); pin = true; inspect(min(sls.length - 1, max(0, v))); }
      },
    });
    rest();
    return D0(topbar, ro, plot, mlBuildTree(d, base, mX, w, spikes));
  }

  const avStack = () => {
    const xs = m.ns.length > 6 ? [...m.ov, ...m.ns.filter(x => !x.ov)] : m.ns, ls = xs.slice(0, 6), ex = max(0, max(m.ct.tot, m.ns.length) - ls.length);
    return S('av-stack', ...ls.map(n => {
      const a = createAvatar(document, pName(n), { sm: true, dot: n.ov ? K_BD : '' });
      if (n.ov) clT(a, 'is-overdue');
      return a;
    }), ex > 0 && S('av-more', `+${ex}`));
  };

  const buildBenchCard = (n, isEd, saveB = null, opts = {}) => {
    const { isHome: homeCard = false, previewIdx = null, cta = null } = opts;
    const ls = lvls(), loL = ls[0], midL = lo(ls[1]) === 'most likely' ? L_FR : ls[1], hiL = ls[2];
    const isPrev = !isEd && previewIdx != null && previewIdx !== 1;
    const callLbl = isPrev ? ls[previewIdx] : midL, callSub = isPrev ? 'Preview' : '50/50 call';
    const hasQ = n.q > 0, hasM = n.p50 > 0, hasTeam = !!n.cr, teamV = hasTeam ? n.cr[m.pi] : null;
    const hasR = !hasTeam && n.p10 != null && n.p90 != null && n.p90 > n.p10, wonPct = hasQ ? rate(n.w, n.q) : '';
    const d0 = isEd ? { w: round(num(dr.n0) * 1e3), c: round(num(dr.n1) * 1e3), b: round(num(dr.n2) * 1e3) } : { w: n.cs[0], c: isPrev ? (n.cs[previewIdx] ?? n.ml) : n.ml, b: n.cs[2] };
    const DC = 'data-cap', Q = 'quota', C = 'call', LO = 'lo', HI = 'hi', TM = 'team', JG = 'judg', ND = 'need', OQ = ' of quota', VM = ' vs model', TH = 'in thousands of dollars';
    let valid = true, active = '', pinned = C, showUsd = false, drag = null, dMax = 0, prof = {};
    const lenses = hasM ? [K_WN, C, K_MD] : [K_WN, C];
    const lensLbl = { [C]: callSub, [K_WN]: 'Booked QTD', [K_MD]: 'Model median' };
    const metricEl = S('metric', callLbl);
    const sepEl = h('span', 'cap-sep', { [AH]: 'true' });
    const fiftyEl = h(K_BTN, 'fifty', { type: K_BTN, title: 'Switch between Forecast, Model P50, and Closed won' }, callSub);
    const lblEl = S('cap-lbl', metricEl, sepEl, fiftyEl);
    const amtEl = S('cap-hero'), delVal = S('cap-del-v'), delSp = document.createTextNode(''), delQual = S('cap-del-q');
    const delEl = h(K_BTN, 'cap-del', { type: K_BTN }, delVal, delSp, delQual);
    const subRow = D('cap-sub-row', delEl);
    const goA = g => (homeCard && g ? { role: K_BTN, 'data-go': g } : {});
    const spC = (c, ck, goK, ...k) => h('span', c, { [DC]: ck, ...(homeCard && goK ? { 'data-go': goK } : {}) }, ...k);
    const dvC = (c, ck, a, ...k) => h('div', c, { tabindex: 0, [DC]: ck, ...(a || {}) }, ...k), setL = (el, s) => sa(el, AL, s);
    const qValEl = h('b', K_VL, 0, hasQ ? $c(n.q) : ''), targEl = dvC('target', Q, { hidden: !hasQ }, S('quota-label', 'Quota ', qValEl), S('plumb'));
    const earnedEl = dvC('earned', K_WN, { ...al(`Closed won ${$c(n.w)}${hasQ ? `, ${wonPct}${OQ}` : ''}`), ...goA(K_WD) }, S('won-base'), S('won-solid'));
    const tailEl = dvC('tail', ND, { tabindex: false }, S0()), stillEl = V('', 'still'), stillCopy = S('still-copy'), readEl = dvC('reading', ND, 0, stillEl, ' ', stillCopy);
    const intEl = dvC('interval', K_RG, { tabindex: isEd ? -1 : 0 }, S('band'));
    const endA = isEd ? { role: K_SLR, [K_AOR]: K_HZ, tabindex: 0 } : { tabindex: 0 };
    const loMk = dvC('end-cap end-lo', LO, endA, S('tick')), hiMk = dvC('end-cap end-hi', HI, endA, S('tick'));
    const callMk = dvC('call-mark', C, { tabindex: isEd ? -1 : 0 }, S('dot')), modMk = dvC('model-mark', K_MD, { hidden: !hasM, ...goA(K_MD) }, S('diamond'));
    const scrubEl = h('div', 'scrub', { hidden: !isEd, role: K_SLR, tabindex: 0, ...al(`${midL}, 50/50 call ${TH}`), [K_AOR]: K_HZ });
    const plotEl = D('plot', h('span', 'axis-start', { [AH]: 'true' }, `${m.sym}0`), h('span', 'axis-mid', { [AH]: 'true', hidden: !hasQ }, '50%'), h('div', 'register', { [AH]: 'true', hidden: !hasQ }, S0(), S0(), S0()), earnedEl, tailEl, readEl, D('guide top-guide'), D('guide bottom-guide'), intEl, loMk, hiMk, targEl, callMk, modMk, scrubEl);
    const wonPc = spC(`${K_GD} won-pc`, K_WN, K_WD, wonPct), callPc = spC('call-pc', C, ''), modPc = spC(cx('model-pc', hasM ? K_MD : K_MT), K_MD, K_MD);
    const wName = spC(`${K_GD} won-name`, K_WN, K_WD, L_CW), cName = spC('call-name', C, '', midL), mName = spC('model model-name', K_MD, K_MD, L_M50);
    const benchEl = h('figure', 'bench', { role: K_GRP }, D('lane-titles', wName, cName, mName), plotEl, h('div', `percents ${K_VL}`, { hidden: !hasQ }, wonPc, callPc, modPc));
    const c3k = hasTeam ? TM : (hasQ ? Q : (hasR ? TM : Q)), CV = `${K_VL} cap-v`;
    const c3Go = hasTeam ? K_RL : (hasQ ? (openG ? 'goals' : K_CP) : (hasR ? K_RG : (openG ? 'goals' : K_CP)));
    const mkCell = (ck, k, vEl, cls = '', goK = '') => {
      const link = homeCard && goK;
      const kEl = S('cap-k', `${k} `, link && ic(K_CV, 'ic cap-chev'));
      return link ? btn(goK, cx('cap-cell is-link', cls), { [DC]: ck }, kEl, vEl) : dvC(cx('cap-cell', cls), ck, 0, kEl, vEl);
    };
    const c1V = D(`${CV} ${K_GD}`, S('banked', $c(n.w)), wonPct && ' ', wonPct && S('cap-sub', wonPct));
    const c2V = D(cx(CV, hasM ? K_MD : K_MT), hasM ? $c(n.p50) : DH);
    const c3V = D(CV, hasTeam ? $c(teamV) : (hasQ ? $c(n.q) : (hasR ? `${$c(n.p10)}–${$c(n.p90)}` : DH)));
    const c4V = h('div', CV, isEd ? { id: 'fo-fc-judg' } : 0);
    const ledger = [
      mkCell(K_WN, 'Won', c1V, '', K_WD), mkCell(K_MD, 'Model', c2V, '', K_MD),
      mkCell(c3k, hasTeam ? 'Team sum' : (hasQ ? 'Quota' : (hasR ? 'Range' : 'Quota')), c3V, 'third', c3Go),
      mkCell(JG, hasTeam ? 'Judgment' : 'vs. model', c4V, 'fourth', K_CP),
    ], marks = [wName, cName, mName, earnedEl, tailEl, readEl, intEl, loMk, hiMk, targEl, callMk, modMk, wonPc, callPc, modPc], lVs = [c1V, c2V, c3V, c4V];

    let edWrap = null, matchB = null, errEl = null, fineEl = null, fineRail = null, fineKnob = null, inps = [];
    if (isEd) {
      matchB = btn('match_sum', 'act match', { hidden: !hasTeam }, hasTeam ? `Match team (${$c(teamV)})` : '');
      fineKnob = h('i', 'fine-knob'); fineRail = D('fine-rail', fineKnob);
      fineEl = h('div', 'fine-track', { role: K_SLR, [K_AOR]: K_HZ, tabindex: 0, ...al(`Fine-tune ${lo(midL)} from ${loL} to ${hiL} in thousands`) }, fineRail);
      const mkI = (i, lbl) => {
        const vs = '' + (dr[`n${i}`] ?? ''), el = h('input', '', { name: `n${i}`, inputmode: 'decimal', maxlength: 9, autocomplete: 'off', ...al(`${lbl}${i === 1 ? ', 50/50 call' : ''} ${TH}`), style: `--digits:${max(1, vs.length)}` });
        el.value = vs; inps.push(el);
        return h('label', cx('field ul-field', i === 1 ? 'is-hero' : ''), 0, S('ul-lbl', lbl, i === 1 && ' ', i === 1 && S0('(50/50)')), S('money snug-money', m.sym, el, 'K'));
      };
      errEl = h('p', 'error cap-err small bad', { role: 'alert', hidden: true });
      edWrap = D('editor',
        D('between wrap cap-edit-hd', S('small muted', 'Fine-tune forecast'), matchB), D('fine-wrap', fineEl),
        D('trio cap-trio', mkI(0, loL), mkI(1, midL), mkI(2, hiL)),
        errEl);
    }

    const capTop = D('cap-top', h('div', 'cap-head', { [K_ALV]: 'polite', 'aria-atomic': 'true' }, lblEl, amtEl, subRow), cta);
    const capBox = bp('cap-wrap is-lively', cx('cap-card has-dim', isEd ? 'cap-edit' : (homeCard ? 'is-home' : '')),
      capTop, benchEl, edWrap, D('cap-ledger-wrap', D('cap-ledger', ...ledger)));
    const card = capBox.firstChild;

    const cut = (el, px) => { el.style.fontSize = `${px}px`; }, rmF = el => el.style.removeProperty(K_FSZ), ow = el => el.offsetWidth, cw = el => el.clientWidth;
    const pf = (el, k) => parseFloat(view.getComputedStyle(el)[k]) || 0, sz = el => pf(el, 'fontSize') || 14, shr = (el, r, mn = 10) => cut(el, max(mn, floor(sz(el) * r)));
    const fit = () => {
      if (!ow(card) || !view?.getComputedStyle) return;
      [amtEl, subRow, ...lVs].forEach(rmF);
      const topW = cw(capTop), sp0 = topW - (cta ? ow(cta) + 12 : 0);
      if (sp0 > 0 && ow(amtEl) > sp0) shr(amtEl, sp0 / ow(amtEl), 14);
      if (topW > 0 && subRow.scrollWidth > topW + 1) shr(subRow, topW / subRow.scrollWidth, 11);
      const av = cw(card) - pf(card, 'paddingLeft') * 2;
      for (const c of lVs) if (cw(c) > 0 && c.scrollWidth > cw(c) + 1) shr(c, cw(c) / c.scrollWidth);
      const pw = cw(plotEl);
      if (pw > 0) {
        const px = k => (pw * (parseFloat(plotEl.style.getPropertyValue(`--${k}`)) || 0)) / 100;
        const q = hasQ ? px('q') : -1, w = px('earned'), c = px(C), mob = (cw(root) || ow(card)) <= 570;
        clT(plotEl, 'no-mid', !hasQ || q < 145); clT(plotEl, 'no-origin', hasQ && q < 64);
        clT(benchEl, 'no-elbow', hasQ && abs(c - q) < 2); clT(benchEl, 'small-range', px('hi') - px('lo') < 32); clT(benchEl, 'below', mob);
        rmF(readEl); rmF(stillEl);
        if (mob && av > 0 && ow(readEl) > av) { cut(readEl, 10); cut(stillEl, 10); }
        if (!mob) {
          const mg = ow(readEl) / 2 + 5, lf = min(w, c), rt = max(w, c), pref = (lf + rt) / 2;
          const sls = [[lf, rt], [0, lf], [rt, pw]].flatMap(([a, b]) => (hasQ && q > a && q < b ? [[a, q], [q, b]] : [[a, b]])).filter(([a, b]) => b - a >= 2 * mg);
          sp(plotEl, '--annotation', `${sls.map(([a, b]) => min(b - mg, max(a + mg, pref))).sort((a, b) => abs(a - pref) - abs(b - pref))[0] ?? (hasQ && q < pw / 2 ? pw - mg : mg)}px`);
        }
      }
      if (!isEd) return;
      for (const el of inps) {
        rmF(el);
        const w0 = (cw(el.parentElement) || 0) - 23;
        if (w0 > 0) { const mx0 = floor(w0 / (max(2.5, el.value.length) * 0.6 + 0.17)); if (sz(el) > mx0) cut(el, max(11, mx0)); }
      }
    }

    const pulse = el => { clT(el, 'is-swap', false); void el.offsetWidth; clT(el, 'is-swap', true); };
    const REL = { [C]: [C, K_RG, LO, HI, ND], [K_RG]: [K_RG, LO, HI], [LO]: [LO, K_RG], [HI]: [HI, K_RG], [Q]: [Q], [K_WN]: [K_WN], [ND]: [K_WN, ND, C], [K_MD]: [K_MD], [TM]: [K_RG, LO, HI, C], [JG]: hasTeam ? [C] : [C, K_MD] };
    const spotlight = (k = '', force = false, resetPin = false) => {
      if (resetPin) pinned = C;
      if (!force && active === k) return;
      active = k;
      const shown = k || pinned, hiKey = k || (pinned !== C ? pinned : '');
      if (hiKey) card.dataset.hi = hiKey; else card.removeAttribute('data-hi');
      const [lb, vl, st = [], tn = '', stn = K_MT, tog = false] = prof[shown] || prof[C];
      const [dv = '', dq = ''] = tog ? (showUsd ? st[1] : st[0]) : st;
      tx(metricEl, lb); tx(amtEl, vl);
      tx(delVal, dv); delSp.data = dv && dq ? ' ' : ''; tx(delQual, dq); delQual.hidden = !dq;
      delEl.hidden = !dv && !dq;
      delEl.disabled = !tog;
      delEl.title = tog ? (showUsd ? 'Show % of quota' : 'Show dollar variance vs quota') : '';
      if (tog) sa(delEl, AP, '' + showUsd); else delEl.removeAttribute(AP);
      const showLens = !isPrev && lenses.includes(shown);
      const rangeSub = shown === K_RG ? `${loL} – ${hiL}` : '';
      const hasSub = showLens || !!rangeSub;
      fiftyEl.hidden = !hasSub;
      sepEl.hidden = !hasSub;
      fiftyEl.disabled = !showLens;
      if (hasSub) {
        tx(fiftyEl, showLens ? (lensLbl[shown] || callSub) : rangeSub);
        fiftyEl.className = cx('fifty', showLens ? (shown === K_MD ? K_MD : (shown === K_WN ? K_GD : '')) : 'is-static');
        fiftyEl.title = showLens ? 'Switch between Forecast, Model P50, and Closed won' : '';
      }
      lblEl.className = cx('cap-lbl', tn);
      amtEl.className = cx('cap-hero', tn);
      delEl.className = cx(tog ? 'cap-del is-tog' : 'cap-del is-static', stn);
      const col = hiKey === ND ? K_WN : (hiKey === K_RG || hiKey === LO || hiKey === HI ? '' : (hiKey === C ? JG : hiKey));
      ledger.forEach(c => clT(c, 'is-on', !!hiKey && c.dataset.cap === col));
      const onL = REL[hiKey] || [];
      marks.forEach(x => clT(x, 'lit', onL.includes(x.dataset.cap)));
      activeClr = (hiKey && !isEd) ? () => spotlight('', true, true) : null;
      fit();
    }

    on(delEl, {
      click: e => {
        if (delEl.disabled) return;
        stp(e);
        showUsd = !showUsd;
        spotlight(active, true);
        pulse(delEl);
      },
    });
    on(fiftyEl, {
      click: e => {
        if (fiftyEl.disabled) return;
        stp(e);
        const cur = lenses.indexOf(active || pinned);
        pinned = lenses[(cur + 1) % lenses.length];
        spotlight('', true);
        pulse(amtEl); pulse(delEl); pulse(fiftyEl);
      },
    });

    const syncM = () => { if (matchB && hasTeam) { const outR = m.pi === 1 && (teamV < d0.w || teamV > d0.b); matchB.disabled = !valid || outR; matchB.title = outR ? 'Team sum is outside the current range' : ''; } };
    const refresh = () => {
      const { w: wr, c: cl, b: bs } = d0, left = cl - n.w, rem = left < 0 ? 'above forecast' : 'to reach forecast';
      const gap = cl - n.p50, toQ = cl - n.q, pVal = m.pi === 0 ? wr : (m.pi === 2 ? bs : cl), adj = hasTeam ? (pVal - teamV) : gap;
      const tn = (hasTeam || hasM) ? sgnC(adj, K_WT) : K_MT;
      const same = hasQ && hasM && abs(cl - n.p50) >= 0.5 && rate(cl, n.q) === rate(n.p50, n.q);
      const asPct = v => { if (!hasQ) return DH; const d = (abs(v - n.q) * 100) / n.q; return (same || d < 0.5) && abs(v - n.q) >= 0.5 && d >= 0.05 ? `${((v * 100) / n.q).toFixed(1)}%` : rate(v, n.q); };
      const qTone = v => (v >= n.q - 0.5 ? K_GD : K_WT);
      const qPair = (v, uq = 'vs quota') => [[asPct(v), 'of quota'], abs(v - n.q) < 0.5 ? ['At quota', ''] : [$cs(v - n.q), uq]];
      const qTxt = v => (!hasQ ? '' : (abs(v - n.q) < 0.5 ? '100% · At quota' : `${asPct(v)} · ${$cs(v - n.q)}`));
      const gapP = !hasM ? ['', ''] : (abs(gap) < 0.5 ? ['At model', ''] : [$cs(gap), 'vs model']);
      const gapT = !hasM ? '' : (abs(gap) < 0.5 ? 'At model' : `${$cs(gap)}${VM}`), exGap = !hasM ? DH : (abs(gap) < 0.5 ? `${m.sym}0` : $cs(gap));
      const dTeam = hasTeam ? $c(teamV) : '', defSub = hasQ ? qTxt(cl) : gapT;
      const eSub = v => (hasQ ? qTxt(v) : (abs(v - cl) < 0.5 ? `Matches ${lo(midL)}` : `${$cs(v - cl)} vs ${lo(midL)}`));
      const loSub = eSub(wr), hiSub = eSub(bs);
      const relP = v => (abs(v - cl) < 0.5 ? [`Matches ${lo(midL)}`, ''] : [$cs(v - cl), `vs ${lo(midL)}`]);
      const qRow = (lb, v, fb, fc = K_MT) => [lb, $c(v), hasQ ? qPair(v) : fb, '', hasQ ? qTone(v) : fc, hasQ];
      const spW = max(0, bs - wr);
      prof = {
        [C]: qRow(callLbl, cl, gapP, hasM && gap >= 0 ? K_GD : K_MT),
        [LO]: qRow(loL, wr, relP(wr)),
        [HI]: qRow(hiL, bs, relP(bs)),
        [Q]: ['Quota target', hasQ ? $c(n.q) : DH, hasQ ? [[asPct(cl), 'call attainment'], abs(toQ) < 0.5 ? ['Call at quota', ''] : [$cs(toQ), 'call vs quota']] : ['No quota set', ''], '', hasQ ? qTone(cl) : K_MT, hasQ],
        [K_MD]: [L_M50, hasM ? $c(n.p50) : DH, hasM ? (hasQ ? qPair(n.p50) : gapP) : ['', ''], hasM ? K_MD : K_MT, hasM && hasQ ? qTone(n.p50) : K_MT, hasM && hasQ],
        [K_WN]: ['Closed Won', $c(n.w), hasQ ? qPair(n.w, n.w < n.q ? 'to quota' : 'above quota') : ['Closed won QTD', ''], K_GD, K_GD, hasQ],
        [ND]: left >= 0 ? ['Still to close', $c(left), [$c(cl), 'forecast'], '', K_MT, false] : ['Won above forecast', $c(-left), [$c(cl), 'forecast'], K_GD, K_MT, false],
        [K_RG]: ['Forecast range', `${$c(wr)}–${$c(bs)}`, hasQ ? [`${asPct(wr)}–${asPct(bs)}`, `of quota · ${$c(spW)} spread`] : [$c(spW), cl > 0 ? `spread · ${rate(spW, cl)} of forecast` : 'spread'], '', '', false],
        [TM]: hasTeam ? ['Team sum', dTeam, abs(adj) >= 0.5 ? [$cs(adj), 'judgment'] : ['Matching team', ''], '', K_MT, false] : ['Model P10–P90', hasR ? `${$c(n.p10)}–${$c(n.p90)}` : DH, n.med != null ? ['Median', $c(n.med)] : ['', ''], K_MD, K_MT, false],
        [JG]: hasTeam ? ['Manager judgment', abs(adj) >= 0.5 ? $cs(adj) : 'Matching', [$c(pVal), `vs ${dTeam} sum`], tn, K_MT, false] : ['Forecast vs model', exGap, hasM ? [$c(cl), `vs ${$c(n.p50)}`] : ['', ''], tn, K_MT, false],
      };
      tx(c4V, hasTeam ? (abs(adj) < 0.5 ? 'Matching' : $cs(adj)) : exGap); c4V.className = cx(CV, tn);
      tx(stillEl, $cp(abs(left))); tx(stillCopy, rem); setL(readEl, `${$c(abs(left))} ${rem}`);
      const cP = asPct(cl), mP = hasM ? asPct(n.p50) : DH;
      tx(callPc, cP); tx(modPc, mP);
      if (hasQ) { setL(callPc, `${cP}${OQ}`); setL(modPc, hasM ? `${mP}${OQ}` : 'Model unavailable'); }
      const up = max(hasQ ? n.q : 0, n.w, bs, hasM ? n.p50 : 0);
      if (!drag) dMax = hasQ ? (n.q * max(12, ceil((10 * up) / n.q))) / 10 : up;
      const hiD = drag && !drag.fine ? drag.high : dMax, pc = v => (hiD ? `${min(100, max(0, (v * 100) / hiD))}%` : '50%');
      sp(card, '--fine-position', bs === wr ? '50%' : `${((cl - wr) * 100) / (bs - wr)}%`);
      sp(plotEl, '--earned', hiD ? pc(n.w) : '0%'); clT(plotEl, 'empty', n.w <= 0); tailEl.hidden = left <= 0;
      for (const [k, v] of [[LO, wr], [HI, bs], [C, cl], ...(hasM ? [['ml', n.p50]] : []), ...(hasQ ? [['q', n.q]] : [])]) sp(plotEl, `--${k}`, pc(v));
      setL(benchEl, `Won ${$c(n.w)}, ${loL} ${$c(wr)}, ${midL} ${$c(cl)}, ${hiL} ${$c(bs)}${hasM ? `, P50 ${$c(n.p50)}` : ''}${hasQ ? `, Quota ${$c(n.q)}` : ''}.`);
      setL(intEl, `Forecast range ${$c(wr)} to ${$c(bs)}, ${hasQ ? `${asPct(wr)} to ${asPct(bs)} of quota, ` : ''}${$c(spW)} spread`);
      setL(loMk, `${loL} ${$c(wr)}${loSub ? `, ${loSub}` : ''}`);
      setL(hiMk, `${hiL} ${$c(bs)}${hiSub ? `, ${hiSub}` : ''}`);
      setL(callMk, `${midL} ${$c(cl)}${defSub ? `, ${defSub}` : ''}`);
      if (hasM) setL(modMk, `Model P50 ${$c(n.p50)}${hasQ ? `, ${qTxt(n.p50)}` : ''}`);
      if (isEd) {
        const sAt = { [K_AVM]: wr / 1e3, [K_AVX]: bs / 1e3, [K_AVN]: cl / 1e3, [K_AVT]: `${$c(cl)}${defSub ? `, ${defSub}` : ''}${gapT ? `, ${gapT}` : ''}` };
        sA(scrubEl, sAt); sA(fineEl, sAt);
        sA(loMk, { [K_AVM]: 0, [K_AVX]: cl / 1e3, [K_AVN]: wr / 1e3, [K_AVT]: `${loL} ${$c(wr)}${loSub ? `, ${loSub}` : ''}` });
        sA(hiMk, { [K_AVM]: cl / 1e3, [K_AVX]: 99999.999, [K_AVN]: bs / 1e3, [K_AVT]: `${hiL} ${$c(bs)}${hiSub ? `, ${hiSub}` : ''}` });
        syncM();
      }
      spotlight(active, true);
    }

    const midX = el => { const b = gr(el); return b.left + b.width / 2; };
    const hitH = (x, fb) => {
      const wX = midX(loMk), cX = midX(callMk), bX = midX(hiMk), dW = abs(x - wX), dC = abs(x - cX), dB = abs(x - bX);
      if (fb === C) return x < wX || (dW <= 14 && (dW < dC || (dW === dC && x < cX)) && dW <= dB) ? LO : (x > bX || (dB <= 14 && (dB < dC || (dB === dC && x > cX))) ? HI : C);
      return dC <= 14 && dC <= dW && dC <= dB ? C : (dW <= 14 && dW <= dB ? LO : (dB <= 14 ? HI : fb));
    };
    if (isEd) {
      const digs = el => sp(el, '--digits', max(1, el.value.length));
      const fillInps = () => [d0.w, d0.c, d0.b].forEach((v, i) => { const s = '' + v / 1e3; dr[`n${i}`] = s; if (inps[i]) { inps[i].value = s; digs(inps[i]); } });
      const setVal = (msg, bads = []) => {
        valid = !msg;
        inps.forEach((el, i) => { const bd = bads.includes(i); sa(el, 'aria-invalid', '' + bd); clT(el.closest('label'), 'invalid', bd); });
        errEl.hidden = valid; tx(errEl, msg);
        if (saveB) saveB.disabled = busy || !valid;
        syncM(); [scrubEl, fineEl, loMk, hiMk].forEach(el => sa(el, K_ADS, '' + !valid));
      };
      const readInps = () => {
        const vs = [];
        for (let i = 0; i < 3; i++) {
          const t0 = inps[i].value.trim(); dr[`n${i}`] = t0;
          if (!/^(?:\d{1,5}(?:\.\d{0,3})?|\.\d{1,3})$/.test(t0)) return setVal(`Enter ${[loL, midL, hiL][i]} in ${m.sym}K, up to 99,999.999.`, [i]);
          vs.push(round(Number(t0) * 1e3));
        }
        if (vs[0] > vs[2]) return setVal(`${loL} must be at or below ${hiL}.`, [0, 2]);
        if (vs[1] < vs[0] || vs[1] > vs[2]) return setVal(`Keep ${midL} between ${loL} and ${hiL}.`, [1]);
        setVal(''); [d0.w, d0.c, d0.b] = vs; refresh();
      };
      const setBound = (who, v) => {
        if (!valid) return;
        const [loB, hiB, k0] = who === LO ? [0, d0.c, 'w'] : (who === HI ? [d0.c, 99999999, 'b'] : [d0.w, d0.b, 'c']);
        const nx = min(hiB, max(loB, v));
        if (nx === d0[k0]) return;
        d0[k0] = nx; mkD(); fillInps(); refresh();
      };
      const hiDrag = who => inps.forEach((el, i) => clT(el.closest('label'), 'is-drag', who === [LO, C, HI][i]));
      card._match = () => { if (!hasTeam || !valid) return; spotlight('', true, true); if (m.pi === 1) setBound(C, teamV); else { [d0.w, d0.c, d0.b] = n.cr.slice(0, 3); mkD(); fillInps(); refresh(); } };
      inps.forEach(el => on(el, {
        focus: () => { spotlight('', true, true); try { el.select(); } catch {} },
        input: () => { mkD(); digs(el); readInps(); fit(); },
        blur: () => { if (valid) fillInps(); },
        [K_KDN]: e => {
          if (valid && (e.key === K_AU || e.key === K_AD)) {
            pd(e); el.value = '' + max(0, round((Number(el.value) + (e.key === K_AU ? 1 : -1) * (e.shiftKey ? 10 : 1)) * 1e3) / 1e3);
            mkD(); digs(el); readInps();
          }
        },
      }));
      const moveX = x => {
        if (!drag || x === drag.last) return;
        drag.last = x;
        const { who } = drag, v = drag.low + ((x - drag.left + drag.offset) / max(1, drag.width)) * (drag.high - drag.low);
        const loB = who === C ? d0.w : (who === HI ? d0.c : 0), hiB = who === C ? d0.b : (who === LO ? d0.c : 99999999);
        const st = (who === C ? d0.b - d0.w : dMax) < 2e5 ? 100 : 1e3;
        setBound(who, v <= loB || v >= hiB ? v : round(v / st) * st);
      };
      const endDrag = e => {
        if (!drag || e.pointerId !== drag.id) return;
        const { who, start } = drag;
        drag = null; hiDrag('');
        if (e.type === K_PCN) setBound(who, start); else refresh();
        spotlight('', true, true);
      };
      const kMove = (e, who, loB, hiB) => {
        if (!valid) return;
        const st = e.altKey ? 100 : (e.shiftKey ? 1e4 : 1e3), v = who === LO ? d0.w : (who === HI ? d0.b : d0.c);
        const mv = { [K_AR]: v + st, [K_AU]: v + st, [K_AL]: v - st, [K_AD]: v - st, PageUp: v + 1e4, PageDown: v - 1e4, Home: loB, End: hiB };
        if (O.hasOwn(mv, e.key)) { pd(e); spotlight(who === C ? '' : who, true, who === C); setBound(who, mv[e.key]); }
      };
      for (const hdl of [scrubEl, fineEl]) {
        const isF = hdl === fineEl;
        on(hdl, {
          [K_PDN]: e => {
            if (!valid || drag || e.button !== 0 || !e.isPrimary) return;
            pd(e);
            const who = isF || gr(plotEl).width <= 0 ? C : hitH(e.clientX, C);
            const bx = gr(isF ? fineRail : plotEl), mk = isF ? fineKnob : (who === LO ? loMk : (who === HI ? hiMk : callMk));
            const off = midX(mk) - e.clientX;
            drag = { fine: isF, who, low: isF ? d0.w : 0, high: isF ? d0.b : dMax, id: e.pointerId, left: bx.left, width: bx.width, offset: abs(off) <= 14 ? off : 0, start: who === LO ? d0.w : (who === HI ? d0.b : d0.c) };
            try { hdl.setPointerCapture(e.pointerId); } catch {}
            fc0(hdl); hiDrag(who); spotlight(who === C ? '' : who, true, who === C);
            if (abs(off) > 14) moveX(e.clientX);
          },
          [K_PMV]: e => { if (drag && drag.id === e.pointerId) moveX(e.clientX); else if (!isF) fromP(e); },
          [K_PCN]: endDrag, lostpointercapture: endDrag, [K_PUP]: endDrag,
          [K_KDN]: e => kMove(e, C, d0.w, d0.b),
        });
      }
      on(loMk, { [K_KDN]: e => kMove(e, LO, 0, d0.c) });
      on(hiMk, { [K_KDN]: e => kMove(e, HI, d0.c, max(d0.b, dMax)) });
    }

    const hitC = nd => nd?.closest?.(`[${DC}]`), inX = (el, x) => { const b = gr(el); return x >= b.left && x <= b.right; };
    const fromP = e => {
      if (drag || e.pointerType === K_TCH) return;
      spotlight(isEd && e.target === scrubEl ? hitH(e.clientX, hasQ && inX(targEl, e.clientX) ? Q : (inX(intEl, e.clientX) ? K_RG : '')) : (hitC(e.target)?.dataset.cap || ''));
    };
    on(card, {
      pointerover: fromP,
      [K_PLV]: e => { if (!drag && e.pointerType !== K_TCH) spotlight(''); },
      [K_FIN]: e => {
        try { if (view?.CSS?.supports?.('selector(:focus-visible)') && !e.target.matches(':focus-visible')) return; } catch {}
        const h0 = hitC(e.target); if (h0) spotlight(h0.dataset.cap);
      },
      [K_FOU]: e => { if (!drag && !hitC(e.relatedTarget)) spotlight(''); },
      [K_PDN]: e => { if (e.pointerType !== K_TCH || e.target === scrubEl || fineEl?.contains(e.target) || e.target?.closest?.('[data-go],.cap-del,.fifty')) return; const k = hitC(e.target)?.dataset.cap || ''; spotlight(active === k ? '' : k); },
    });
    capFit = fit;
    capClr = () => { if (!drag) spotlight('', true, true); };
    refresh();
    return capBox;
  }

  const rNote = (p10, med, p90, sh, oc, ts) => ((sh === 'binary' || sh === 'lumpy') && oc && p10 != null && p90 != null
    ? nt(`${cap(sh)} book (${oc} open${ts != null ? ` · top deal ${round(ts)}%` : ''}): range ${$(p10)}–${$(p90)}${med != null ? `, median ${$(med)}` : ''}.`) : null);

  const rollSub = (n, flat) => {
    const base = n.cr && (n.sub || n.ass)
      ? `${n.st ? 'Stale' : (n.late ? 'Submitted late' : (n.sub ? 'Submitted' : 'Assessed'))} · ${abs(n.od) >= 1 ? `${$s(n.od)} judgment` : 'Matching team'}`
      : (n.cr && n.ct > 0 ? `${n.sl} · ${n.sb}/${n.ct} in` : (flat ? `${n.rl} · ${n.sl}` : n.sl));
    return n.focus && !flat ? `${base} · ${n.focus}` : base;
  };

  const rDeal = (d, ed, dv = null, list = []) => {
    const log = ed && list.length > 1 ? list.filter(x => vds[x.id]?.v).length : 0;
    const warnC = highConc(d.f, d.cpct);
    const b = D(K_BW, h('h3', '', 0, d.t), V($(d.a)));
    return SEC('block deal',
      ed && list.length > 1 && D(`deal-nav ${K_TRB}`,
        S(K_MT, `${dIdx + 1} of ${list.length} · ${d.t}${log ? ` · ${log} logged` : ''}`),
        FL(ib('dprev', 'Prev deal', K_BK, { [K_FL2]: !dIdx }), ib('dnext', 'Next deal', K_RGT, { [K_FL2]: dIdx >= list.length - 1 }))),
      b,
      FCT(S0(`${d.sh} · ${d.sg}`), S0(`Close ${d.cl}`), S0(`CRM · ${d.cr}`), S(K_MD, `${d.od} win odds`)),
      P(d.f, warnC ? K_WN2 : ''),
      ...(ed ? [D(K_FRM, 'Your verdict'), rad('Deal verdict', VERDICTS, dv?.v || '', 'vote'), inp('why', dv?.why || '', 'Deal note (optional)', 240)]
        : [d.v && nt(`Verdict: ${d.v}${d.vn ? ` — ${d.vn}` : ''}`)]));
  }

  const startEd = (nk, freshOnly = false) => {
    const n = by(nk) || m.an;
    if (!n) return;
    eKey = n.k; sy.ev = n.ver; dIdx = 0;
    const sn = !freshOnly && saved[n.k]?.ver === n.ver ? saved[n.k] : null;
    dr = sn ? { ...sn } : { n0: toK(n.cs[0]), n1: toK(n.ml), n2: toK(n.cs[2]), note: n.nt || '' };
    vds = {};
    edOf(n).forEach(d => { const sv = sn?.vs?.[d.id]; vds[d.id] = sv ? { ...sv } : { v: d.v || '', why: d.vn || '', dirty: false }; });
    dirty = false; clr();
  }

  const initSd = (pre = 0) => {
    const s = m.su || {};
    let ns;
    if (pre) {
      const pk = pre === 1 ? 'root' : 'mgr_1';
      ns = pre === 1 ? [mkN('root', null, true, 'Leadership', 'Founder')] : [mkN('cro', null, true, 'All Sales', 'CRO'), mkN('mgr_1', 'cro', true, 'Sales Team', 'Manager')];
      m.hr.forEach((r, i) => ns.push(mkN(r.email || `rep_${i}`, pk, false, sdn(r), 'AE', r.email || '')));
    } else {
      ns = s.nodes?.length ? s.nodes.map(n => mkN(n.node_key, n.parent_key ?? null, n.node_type === 'rollup', n.display_name || n.node_key, n.layer_label || 'AE', n.owner_email ?? ''))
        : m.ns.map(n => mkN(n.k, n.pK, n.ru, n.l, n.rl, n.em));
    }
    const sm = new Map(arr(s.layer_schedules).map(x => [x.layer_depth, { wd: x.due_weekday, tm: String(x.due_time_local || '17:00').slice(0, 5) }]));
    if (!sm.size) m.sc.forEach(l => sm.set(l.layer_depth, { wd: l.due_weekday ?? 2, tm: l.due_time_local || '17:00' }));
    sd = { pre, ti: s.title || 'Sales Forecast', cad: s.cadence || 'weekly', tz: s.timezone || m.tz || 'America/Chicago', fW: s.final_due_weekday ?? 2, fT: String(s.final_due_time_local || '17:00').slice(0, 5), clb: [...(s.category_labels?.length === 3 ? s.category_labels : m.clb)], ns, sm };
    sQ = ''; exp = {}; err = '';
  }

  const dDepths = ns => {
    const bk = new Map(ns.map(n => [n.k, n])), o = new Map();
    const dp = (k, sn = new Set()) => { if (o.has(k)) return o.get(k); if (sn.has(k)) return 0; sn.add(k); const p = bk.get(k)?.p, d = !p || !bk.has(p) ? 0 : dp(p, sn) + 1; o.set(k, d); return d; };
    ns.forEach(n => dp(n.k));
    return [o, bk];
  }

  const sdLayers = d => {
    const [dp] = dDepths(d.ns), b = new Map();
    d.ns.forEach(n => pushM(b, dp.get(n.k) || 0, n));
    return b;
  }

  const sdRows = d => {
    const [dp, bk] = dDepths(d.ns), ru = d.ns.filter(n => n.ru);
    const ord = [...d.ns].sort((a, b) => (dp.get(a.k) - dp.get(b.k)) || a.l.localeCompare(b.l)), cm = new Map();
    d.ns.forEach(n => { if (n.p) pushM(cm, n.p, n.k); });
    const q = lo(sQ), fl = q ? ord.filter(n => lo(`${n.l}\0${n.rl}\0${n.em}\0${bk.get(n.p)?.l || ''}`).includes(q)) : ord;
    const capR = !q && !exp.sallnodes && fl.length > 10;
    const els = (capR ? fl.slice(0, 10) : fl).map(n => {
      const ds = new Set([n.k]), st = [n.k];
      while (st.length) for (const c of cm.get(st.pop()) || []) if (!ds.has(c)) { ds.add(c); st.push(c); }
      const po = [...(n.ru ? [['', 'Top level']] : []), ...ru.filter(r => !ds.has(r.k)).map(r => [r.k, r.nm || r.l])];
      return D('setup-row', createAvatar(document, n.nm || n.l, { sm: true }), inp(`sr:${n.k}`, n.rl, 'Level', 40), inp(`sn:${n.k}`, n.nm, 'Name', 60), inp(`ss:${n.k}`, n.sg, 'Segment', 50), sel(`sp:${n.k}`, po, n.p || '', `Parent for ${n.nm || n.l}`),
        dp.get(n.k) || n.p ? ib(`srm:${n.k}`, `Archive ${n.nm || n.l}`, 'close') : S0(''));
    });
    return [els.length ? els : [nt('No matching team members.')], ord.length, sQ ? `${fl.length} of ${ord.length}` : `${ord.length} people`, capR];
  }

  const nDraft = t => {
    const ir = !t.ru, p = t.l || 'Team member', fn = fw(p), td = t.ds[0], cut = m.da ? fmtCutoff(m.da, m.tz) : '5 PM CT';
    const lk = !!t.th, u = t.th || FALLBACK_CLAUDE_URL, lnk = lk ? u.replace(/^https:\/\//, '') : 'claude.ai/new · Week-1 link';
    const sb = ir && td ? `A quick check on ${td.t}` : `Your ${p} forecast`;
    const cp = ir && ch ? `${td ? `is ${fw(td.t)} still in? Confirm your` : 'confirm your'} call in Claude by ${cut}.`
      : (ir ? `Confirm your call in Claude${td ? ` and ${fw(td.t)}` : ''} (${$(t.w)} won)?`
        : `Review the ${p} roll-up in Claude before lock?`);
    return [p, fn, sb, cp, cut, lnk, lk, ch ? `${fn}, ${cp} ${u} STOP to opt out.` : `${sb}\n\nHi ${fn},\n\n${cp} Lock at ${cut}.\n\n${u}`];
  }

  const SCR = {
    home() {
      const n = m.an;
      if (!n) return D('contents', hd('Forecast unavailable', 'No nodes in scope.'));
      const { sub, tot, ov, st } = m.ct;
      const [pn, seg] = spN(n, n.rl);
      const roleSub = seg && lo(seg) !== lo(pn) ? seg : (lo(n.rl) !== lo(pn) ? n.rl : '');
      const subMeta = ok([roleSub, n.sl, n.fb && !n.sub ? `${n.ru ? 'Team sum' : 'Closed won'} fallback` : '']).join(' · ');
      const ownCta = m.lk ? act(K_RC, 'Locked', K_LK) : (canSubmit() ? edBtn(n) : null);
      const wT = ov > 0 ? `${ov} overdue` : (st > 0 ? `${st} stale` : '');
      const prog = () => B2(K_RL, 'flex progress', avStack(), S0(subOf()), wT && S('over', S('sm-hide', '· \u00a0'), wT));
      let fL, fR;
      if (isOrg()) {
        fL = prog();
        if (roViewer()) {
          fR = FL(
            m.ds.length ? sAct(K_OD, `Docket (${m.ds.length})`, K_SL) : sAct(K_CP, 'Compare', K_CH),
            nxt(K_RL, 'View agenda'),
          );
        } else {
          const t = m.top;
          fR = FL(
            !m.lk && (canNudge() && m.os.some(x => x.ov) ? sAct(K_ND, 'Nudge', K_SD) : (canOrgW() && sAct(K_LK, 'Lock', K_LK))),
            nxt(t && t.k !== m.ak ? revGo(t.k) : K_RL, `Review ${t && t.k !== m.ak ? sNm(t) : 'team'}`),
          );
        }
      } else if (m.tier === 'manager') {
        const o1 = m.os[0];
        fL = tot > 7 ? prog() : B2(K_RL, 'flex progress', ic('tree'), o1 ? `${sNm(o1)} is ${o1.ov ? 'overdue' : 'stale'}` : subOf());
        fR = FL(o1 && canNudge() && sAct(K_ND, m.os.length > 1 ? 'Nudge' : `Nudge ${sNm(o1)}`, K_SD), nxt(K_RL, K_VR));
      } else {
        fL = D(n.ov ? 'flex bad' : (n.sub ? 'flex good' : 'flex muted'), ic(n.sub ? K_DN : 'clock'), n.sl);
        const td = n.ds[0];
        fR = FL(n.ds.length > 1 && sAct(K_OD, `Docket (${n.ds.length})`, K_SL), nxt(dtG(n.k), td ? `Review ${fw(td.t)}` : 'See details'));
      }
      const sv = lastSv && saved[lastSv] ? by(lastSv) : null, nr = m.nr;
      const autoCta = !notice && m.hm === 'auto_derived'
        ? (canOrgW()
          ? D('setup-cta-card',
            D0(B('Set up your team'), P('Auto-derived from HubSpot reps. Configure layers to match your org.')),
            okB(K_ST, 'Set up team', 'tree'))
          : (!m.demo && nt('Forecast team not configured yet.')))
        : null;
      const bT = notice || !canOrgW() || m.hm === 'auto_derived' ? ''
        : (nr.length === 1 ? `1 new HubSpot rep (${nr[0].name}) · Add` : (nr.length ? `${nr.length} new HubSpot reps · Review` : ''));
      return D0(
        D('home-head', avHd(n, pn, subMeta)),
        buildBenchCard(n, false, null, { isHome: true, previewIdx: sc ? VIEW_ORDER[sc] : null, cta: ownCta }),
        stNote(n),
        D(K_FT, fL, fR),
        autoCta,
        notice ? D('msg good', notice) : (bT && B2(K_ST, 'banner-link', S0(bT), ic(K_CV))),
        sv && D('msg', act(K_SV2, `Saved · ${sv.l} · ${saved[lastSv].v || 'Call'} · Review`, K_DN)));
    },
    model() {
      const ml = m.ml, subView = !!m.an;
      if (noMl()) {
        const fs = ok([[`${ml.hcN ?? 0} of 5`, 'Closed deals required '], ml.op > 0 && [$(ml.op), 'Open pipeline '], ml.w > 0 && [$(ml.w), 'Won ']]);
        const inner = D0(hd('Insufficient closed-deal history', ml.hd || 'Need 5+ closed deals to calibrate win odds.'),
          FCT(...fs.map(([v, l]) => S0(l, B(v)))),
          nt('Stage + slip calibration starts automatically once 5+ closed deals sync.'),
          ft(m.mlDs.length ? nxt(K_OD, dLbl()) : null));
        return subView ? inner : D('contents', inner);
      }
      const base = sc !== 3 && ml.hc, d = mlView(base), s = d.short, hasDeals = m.mlDs.length > 0 || ml.op > 0;
      const hsNt = ml.hs && nt('Deal history is backfilling — slip estimates tighten after sync.');
      const custBar = () => {
        if (!m.cust.on) return null;
        const bc = m.cust.bc || {}, rN = num(bc.active_rule_count), sN = num(bc.active_slot_count), rb = m.cust.rb;
        const pts = ok([rN > 0 && pl(rN, 'rule'), sN > 0 && pl(sN, 'SQL slot')]);
        const useC = base && bc.composite_delta_vs_base != null;
        const dV = useC ? numOpt(bc.composite_delta_vs_base) : numOpt(bc.delta_vs_base);
        const bV = useC ? numOpt(bc.base_composite_p50) : numOpt(bc.base_p50);
        return D('cust-bar',
          btn('cust_tog', cx('cust-tog', custOpen && K_OPN), { [AE]: '' + custOpen, ...al(custOpen ? 'Hide active model customizations' : 'Show active model customizations') },
            S0('Model adjustments'), ic(K_DWN)),
          custOpen && D('cust-panel',
            D('cust-meta',
              S0(pts.join(' · ') || 'Custom logic active'),
              dV != null && S(cx(K_VL, sgnC(dV, K_WT, K_MT)), `${$s(dV)} vs base${bV != null ? ` (${$(bV)})` : ''}`),
              rb?.overrides_rulebook && S(K_MT, `Overrides Rulebook${rb.rulebook_version != null ? ` v${rb.rulebook_version}` : ''}`)),
            btn(K_SG, 'act subtle small', 0, 'Diagnostics', ic(K_CV))));
      };
      const foot = D(K_FT, FL(sAct(K_SG, 'Diagnostics', K_CH), m.mv.length && sAct(K_BR, LBL_PM, K_CH)),
        hasDeals ? nxt(K_OD, dLbl()) : (m.ns.length ? nxt(K_RL, K_VR) : nxt(K_SG, LBL_SC)));
      const topHd = subView ? hd(LBL_ML, m.qd) : null;
      if (d.kind === 'spikes' && num(ml.oc, m.mlDs.length) <= 2) {
        return D0(topHd,
          D('hero', S('read', s.expected), S(K_MT, 'Expected'), B2(K_RG, 'delta', `Explore ${pl(d.slices.length, 'outcome')}`, ic(K_CV))),
          D('mlbr ml-rep',
            btn(K_WD, 'mlsrc', al(`Won ${s.won}, ${d.wins}`), V(s.won, K_GD), S('mlsl', 'Won', ic(K_CV)), S('mlss', d.wins)),
            btn(K_OD, 'mlsrc', al(`Open pipeline ${s.pipe}, ${d.deals}`), V(s.pipe), S('mlsl', 'Open pipeline', ic(K_CV)), S('mlss', d.deals))),
          hsNt, custBar(), foot);
      }
      const srvScns = refP ? m.scns.filter(x => x.id !== 'open_pipe_only' && (x.id !== 'base' || (m.actS && m.actS !== 'base'))) : [];
      const activeSrv = m.actS && m.actS !== 'base' && m.actS !== 'open_pipe_only' ? m.scns.find(x => x.id === m.actS) : null;
      const openMenu = b => {
        if (mlMenu) return dismissMlMenu();
        const items = [
          ...ok([ml.hc && [0, L_FR, base && !activeSrv], [3, L_OO, !base && !activeSrv]])
            .map(([ci, lbl, ck]) => btn(`case:${ci}`, '', { role: 'menuitemradio', [K_AC]: ck }, lbl, ck && ic(K_CK))),
          ...srvScns.map(x => { const ck = m.actS === x.id; return btn(`scn:${x.id}`, '', { role: 'menuitemradio', [K_AC]: ck }, x.title, ck && ic(K_CK)); }),
        ];
        const list = h('div', 'mlsw', { role: 'menu', ...al('Forecast basis') }, ...items);
        ap(b.parentElement, list);
        sa(b, AE, 'true');
        mlMenu = { b, list };
        if (canFocus()) fc0(list.querySelector('[aria-checked="true"]'));
      };
      const scLbl = activeSrv ? activeSrv.title : d.scenario;
      let scEl = S(K_MT, scLbl);
      if (ml.hc || srvScns.length) {
        const b = h(K_BTN, 'act', { type: K_BTN, 'aria-haspopup': 'menu', [AE]: K_TR2, 'data-ml-scen': '1' }, scLbl, ic(K_DWN));
        on(b, { click: () => openMenu(b), [K_KDN]: e => { if (e.key === K_AD) { pd(e); stp(e); openMenu(b); } } });
        scEl = S('mlsc', b);
      }
      const dEl = hasDeals
        ? B2(K_OD, 'delta', V(s.pipe), ' open pipeline', ic(K_CV))
        : (m.an ? B2(K_CP, 'delta', V($(m.an.ml)), ' team call', ic(K_CV)) : null);
      return D0(topHd, D('hero', S('read', s.expected), scEl, dEl), mlGauge(d, base), hsNt, custBar(), foot);
    },
    compare() {
      const n = m.an;
      if (!n) return hd('Comparison unavailable');
      const wonL = `Won this ${pN()}`;
      const its = [[wonL, n.w, K_WN], ...(n.p50 > 0 ? [['Model · P50', n.p50, K_MD]] : []),
        ...lvls().map((l, i) => [l, n.cs[i], K_IN]), ...(n.q > 0 ? [['Quota', n.q, K_MU]] : [])];
      const mx = max(...its.map(x => x[1]), 1), qP = n.q > 0 ? (n.q / mx) * 100 : null, [dA, dW] = $v(n.ml, n.p50);
      const flags = m.hvm.filter(r => r.flag && r.flag !== 'aligned' && r.flag !== 'cannot_compute' && r.variance_dollars != null);
      return pg('Call against plan', isOrg() ? `Most likely call is ${dA} ${dW}${n.q > 0 ? ` · ${$s(n.ml - n.q)} vs quota` : ''}.` : `${n.l} · ${n.sl}`,
        D('water', ...its.map(([l, v, c]) => bar(l, '', null, max(0.8, (v / mx) * 100), 3, 6, c, $(v), qP, n.q > 0 && l !== 'Quota' && l !== wonL ? `${$s(v - n.q)} vs plan` : ''))),
        flags.length && sec('Human vs Model variance',
          L(...flags.slice(0, 8).map(r => {
            const vp = numOpt(r.variance_pct), isBad = lo(r.flag) === 'optimistic_gap';
            return D(K_DG, GR(B(str(r.display_name || r.node_key)), E(`${str(r.layer_label)} · ${un(r.flag)}`)),
              V($s(num(r.variance_dollars)), isBad ? K_BD : K_WT),
              S(K_MT, vp != null ? `${vp > 0 ? '+' : (vp < 0 ? '\u2212' : '')}${abs(vp).toFixed(1)}%` : ''));
          }))),
        ft(isOrg() && m.ml.ok ? nxt(K_MD, 'See landing range') : nxt(dtG(n.k), 'See my book'), true, 'rule'));
    },
    range() { return noMl() ? SCR.model() : mlRange(mlView(sc !== 3 && m.ml.hc), sc !== 3 && m.ml.hc); },
    new_deals() {
      const db = mlView(true), dop = mlView(false);
      const ccNote = m.ml.mc.find(r => r.model_id === 'composite_landing')?.calibration_note;
      return pg('Expected from new deals', `Forecast includes ${db.short.new} in new revenue.`,
        nt(`Expected value of new deals created and closed this ${pN()}, added to open-deal outcomes.`),
        ccNote && nt(`Calibration: ${ccNote}`),
        L(R(GR(L_OO), V(dop.short.expected)), R(GR('Create and close'), V(`+${db.short.new}`)), R(GR(B(L_FR)), V(db.short.expected, K_MD))),
        A(nxt('ml_open_only', 'Show open deals only')));
    },
    won_deals() {
      const totW = m.an ? m.an.w : m.ml.w;
      const totC = max(m.won.length, num(m.ml.wc));
      const [rows, cnt, more, hasF] = dealParts(K_WN, m.won, d => dealRow(K_WN, d), 15, 'wonall', totW > 0 ? 'Refresh to load closed-won deals.' : 'No closed-won deals yet.');
      return pg('Won deals', `${pl(totC, 'deal')} · ${$(totW)} closed won${m.pr ? ` in ${m.pr}` : ''}`,
        m.won.length && dealBar(K_WN, m.won, 'Search won deals…', cnt, hasF),
        D('list deal-list-host', ...rows), D('deal-more-host', more),
        ft(null));
    },
    odds() {
      const items = activeDeals(), dk = items.length, tot = max(dk, num(m.ml.oc)), capD = tot > dk, lg = dk > 12, opS = `${$(m.ml.op)} pipeline`;
      const [rows, cnt, more, hasF] = dealParts(K_OD, items, d => dealRow(K_OD, d), 12, 'oddsall', 'No open deals in scope.', capD);
      const topN = lg && !exp.oddsall && !hasF ? 12 : (capD ? dk : 0);
      const sub = topN ? `Top ${topN} of ${tot} open${capD ? (topN === 12 ? ` (${dk} on docket)` : ' on docket') : ''} · ${opS}` : `${opS} · Select a deal.`;
      return pg(`${pl(tot, 'deal')} still open`, sub,
        dk > 0 && dealBar(K_OD, items, 'Search deals…', cnt, hasF),
        D('list deal-list-host', ...rows), D('deal-more-host', more),
        ft(m.mv.length ? nxt(K_BR, LBL_PM) : nxt(K_SG, LBL_SC)));
    },
    deal_detail() {
      const d = m.ds.find(x => x.id === dId) || m.mlDs.find(x => x.id === dId) || activeDeals()[0];
      if (!d) return pg('Deal unavailable', 'No open deal selected.', A(act(K_BK, 'Back', K_BK)));
      const ow = m.ns.find(n => !n.ru && n.em && n.em === d.em) || m.ns.find(n => n.ds.some(x => x.id === d.id));
      const flagged = d.rf && !/^(?:on_track|none|ok|healthy)$/i.test(d.rf), badge = dealTag(d);
      const warnC = flagged || highConc(d.rsn || d.f, d.cpct);
      const canVerdict = canSubmit() && ow && (canOrgW() || ow.k === m.ak);
      const facts = ok([
        ['Amount ', $(d.a)], ['Win odds ', d.od], d.ev != null && ['Expected ', $(d.ev)],
        ['Close ', d.cl], d.dw != null && ['Stage dwell ', fmtDays(d.dw)], d.slp > 0 && ['Slips ', '' + round(d.slp)],
        d.cpct != null && d.cpct >= 10 && ['Pipe share ', fmtPct(d.cpct)],
      ]);
      const calcSteps = TR_STEPS.map(st => [st, buildChain(d.tr, st)]).filter(([, ch]) => ch.length > 0);
      const calcSec = calcSteps.length ? h('div', 'calc-trace', { 'data-calc-breakdown': '1' },
        sec('How this deal was calculated', ...calcSteps.map(([st, ch]) => D('calc-step',
          D('between calc-step-hd', B(STEP_LBL[st]), V(`${fmtTrV(st, ch[0].b ?? ch[0].a)} → ${fmtTrV(st, ch.at(-1).a)}`, K_MD)),
          D('tr-chain', ...chainRows(st, ch)))))) : null;
      const crfSec = d.crf.length ? sec('Custom risk signals', L(...d.crf.map(rf => R(
        GR(B(rf.t), rf.d && E(rf.d)), rp(cap(un(rf.cat || rf.sev)), /^(?:high|critical)$/.test(rf.sev) ? K_BD : ''))))) : null;
      return D0(
        hd(d.t, `${d.p} · ${d.sg}`, badge || (flagged && S('tag warn', un(d.rf)))),
        fFacts(facts),
        nt(d.rsn || d.f, warnC ? K_WN2 : K_NT),
        calcSec, crfSec,
        d.iq && D('prompt-box', S('prompt-lbl', 'Inspection question'), d.iq),
        d.ra && nt(`Recommended action: ${d.ra}`),
        d.v && nt(`Forecast verdict: ${d.v}${d.vn ? ` — ${d.vn}` : ''}`),
        d.cb && nt(`Calibration: ${d.cb}`),
        A(
          !stack.length && sAct(K_OD, 'All deals', K_BK, K_LF),
          openL && d.url && sAct(`open_url:${d.url}`, 'Open in HubSpot', 'up', stack.length ? K_LF : ''),
          ow && sAct(dtG(ow.k), `${sNm(ow)}’s book`, 'tree'),
          canVerdict && sAct(edG(ow.k), 'Log verdict', K_ED),
          okB(`ask_deal:${d.id}`, 'Inspect deal in Claude'),
        ));
    },
    bridge() {
      const wt = D('water', ...m.mv.map(st => bar(st.l, st.col === K_WN ? K_GD : '', st.xP, st.wP, 0, 12, st.col, st.vL)));
      const ps = ok(O.entries(kv('new:New|pulled_in:Pulled in|expanded:Expanded|closed_won:Won|slipped_out:Slipped|contracted:Contracted|closed_lost:Lost')).map(([id, l]) => { const x = m.mv.find(y => y.id === id); return x && `${l} ${$(x.g)}.`; }));
      return pg('Where the pipeline went', m.mn || m.qd, wt, nt(ps.join(' ') || m.mn), ft(nxt(K_OD, LBL_IOD)));
    },
    stages() {
      const ml = m.ml, facts = ok([
        ml.tier && ['Tier ', TIER_LBL[ml.tier] || cap(un(ml.tier))],
        ml.brier != null && ['Brier ', ml.brier.toFixed(3)],
        ml.wr != null && ['Win rate ', fmtPct(ml.wr)],
        ml.btMape != null && ['Backtest MAPE ', fmtPct(ml.btMape)],
        ml.atRisk > 0 && ['At-risk pipe ', $(ml.atRisk), '', K_BD],
      ]);
      const sgRows = ml.sg.map(s => {
        const oa = numOpt(s.open_amount), slp = numOpt(s.avg_slip_count), dw = numOpt(s.median_dwell_days);
        const sub = ok([pl(num(s.open_deals), 'deal'), slp > 0 && `${slp.toFixed(1)} slips`, dw != null && `${round(dw)}d dwell`]).join(' · ');
        return dgR(str(s.stage, 'Open'), sub, oa != null ? `${$(oa)} → ${$(s.expected_amount)}` : $(s.expected_amount), fmtPct1(numOpt(s.avg_win_probability_pct)), K_MD);
      });
      const { ars, ri, rb, bt } = m.cust, aRules = arr(ars?.rules), aSlots = arr(ars?.slots);
      const { rulesSec, slotsSec, rbSec } = custSections(true);
      const par = xs => { const s = arr(xs).join(', '); return s ? ` (${s})` : ''; };
      const { status: btSt0, basis: bb, quarters_evaluated: bq, uses_static_deal_attributes: bsa, static_fields: bsf, approximate_field_not_snapshotted: bap, un_snapshotted_fields: buf, live_sql_slots: bls, explanation: bex, suggested_prompt: bsp } = bt || {};
      const btSt = lo(btSt0), btNote = bt && btSt && (() => {
        if (btSt === 'backtest_unavailable_live_sql_slot') {
          return h('div', 'bt-status', { 'data-bt-status': btSt },
            nt(str(bex) || `Backtest unavailable — live SQL slot${par(bls)} cannot run point-in-time.`, K_WN2),
            isStr(bsp) && h('div', 'prompt-box', { 'data-bt-prompt': '1' }, S('prompt-lbl', 'Suggested Claude prompt'), P(bsp), sAct('ask_bt', 'Open prompt in Claude', 'up', K_SM)));
        }
        const bLbl = bb === 'v_deals_as_of' ? 'Point-in-time backtest via v_deals_as_of' : (isStr(bb) ? `Backtest basis: ${un(bb)}` : '');
        const bUnit = lo(bt?.period_unit) === 'month' || m.isMo ? 'month' : 'quarter';
        const bTxt = bLbl ? `${bLbl}${bq ? ` (${pl(num(bq), bUnit)})` : ''}.` : str(bex);
        return h('div', 'bt-status', { 'data-bt-status': btSt },
          bTxt && nt(bTxt),
          bsa === true && nt(`Evaluates static deal attributes${par(bsf)}.`),
          bap === true && h('p', K_WN2, { 'data-bt-approx': '1' }, `Approximate backtest — mutable field${arr(buf).length > 1 ? 's' : ''} not snapshotted${par(buf)}.`));
      })();
      return pg('Model diagnostics', m.qd, fFacts(facts),
        rulesSec, slotsSec, rbSec,
        ml.mc.length && sec('Model comparison', L(...ml.mc.map(c => {
          const vd = numOpt(c.vs_primary_delta);
          return dgR(str(c.model_name || c.model_id), str(c.calibration_note), $(c.landing_estimate), vd ? $s(vd) : 'Primary', vd ? (vd > 0 ? K_GD : K_BD) : '');
        }))),
        sec(LBL_SC, D('cols diag-grid', S0('Stage'), S0('Open → Expected'), S0('Win odds')), sgRows.length ? L(...sgRows) : nt('No stage calibration data.')),
        (ml.bt.length || btNote) && sec('Trailing backtest', btNote, ml.bt.length && L(...ml.bt.map(b => {
          const errP = numOpt(b.error_pct), inB = lo(b.in_band) === 'yes';
          return dgR(str(b.quarter), `Day ${num(b.checkpoint_day)} · ${inB ? 'In P10–P90' : 'Outside P10–P90'}`, `${$(b.predicted_p50)} / ${$(b.actual_bookings)}`, errP != null ? `${errP.toFixed(1)}% err` : DH, inB ? K_GD : K_WT);
        }))),
        ft(nxt(K_OD, LBL_IOD)));
    },
    roll() {
      const scp = rScp ? by(rScp) : null, lg = !scp && m.ns.length > 12;
      const hasPri = !scp && m.ns.some(x => x.risk > 0 || x.focus);
      const lds = m.ns.filter(n => n.ru), ovV = m.ov.length ? m.ov : m.ns.filter(n => n.st);
      const flt = lg ? rFlt : 2, priMode = hasPri && rSort === 1, flat = !!scp || flt === 1 || priMode;
      const baseVis = scp ? scp.ks : (!flt ? (lds.length ? lds : m.ns) : (flt === 1 ? ovV : m.ns));
      const vis = priMode ? [...baseVis].sort((a, b) => a.pri - b.pri) : baseVis;
      const { sub, tot, ov } = m.ct;
      const cIdx = VIEW_ORDER[sc] ?? 1, callCol = sc ? scns()[sc] : 'Call';
      const sb = scp ? `${scp.rl} · ${scp.sb} of ${scp.ct} direct reports submitted`
        : (isOrg() ? `${sub} of ${tot} calls in.${ov > 0 ? ` ${ov} overdue at fallback.` : ''}`
          : (m.os.length > 1 ? `${subOf()} · ${m.os.length} need review.`
            : (m.os.length ? `${sNm(m.os[0])}’s call is still due.` : `${subOf()}.`)));
      const tabs = [`Leaders (${lds.length})`, `Overdue (${ovV.length})`, `All (${m.ns.length})`];
      const hdrs = [scp ? 'Direct report' : (priMode ? 'Agenda priority' : L_FR), 'Won', callCol, 'Model', 'At risk', 'WoW Δ', ''];
      const canNd = canNudge() && (scp ? scp.ks.some(k => k.ov || k.st) : m.os.length);
      const treeM = !flat && !flt, visSet = treeM ? new Set(baseVis.map(x => x.k)) : null, rows = [];
      const addR = (n, isCh) => {
        const hid = treeM ? n.ks.filter(c => !visSet.has(c.k)) : [], open = hid.length > 0 && !!rExp[n.k];
        rows.push([n, hid.length, open, isCh]);
        if (open) hid.forEach(c => addR(c, true));
      };
      vis.forEach(n => addR(n, false));
      const hasTog = rows.some(r => r[1] > 0);
      return D0(hd(scp ? spN(scp)[0] : 'Call agenda & roll-up', sb,
          (canTeam() || canNd) ? FL(canTeam() && sAct(K_ST, m.demo ? 'Team' : 'Edit team', 'tree'), canNd && act(K_ND, 'Nudge', K_SD)) : null),
        (lg || hasPri) && D(`roll-filter ${K_TRB}`,
          lg && rTab('Filter roll-up', tabs, tabs[flt], 'rflt'),
          hasPri && rTab('Order agenda', ['Hierarchy', 'Priority'], priMode ? 'Priority' : 'Hierarchy', 'rsort')),
        D('roll cols roll--wide', ...hdrs.map((t, i) => S(i === 4 || i === 5 ? K_CW : '', t))),
        rows.length ? D(K_RNW, ...rows.map(([n, hc, open, isCh]) => {
          const cv = n.cs[cIdx] ?? n.ml, [pn, seg] = spN(n, n.rl);
          const lvC = isCh ? 'is-child' : `level${flat || hasTog ? 0 : n.lv}`;
          const rCls = cx(`roll row ${lvC} roll--wide`, open ? K_OPN : (!hasTog && n.ru ? 'is-rollup' : ''));
          const who = S('who',
            !isCh && (hc ? btn(`rtog:${n.k}`, cx('rtog', open ? K_OPN : ''), { [AE]: open, ...al(`${open ? 'Collapse' : 'Expand'} ${pl(hc, 'direct report')}`) }, ic(K_CV)) : (hasTog && S('rtog-sp'))),
            createAvatar(document, pn, { dot: avDot(n) }),
            S('who-txt', h('b', '', 0, priMode && S('pri-badge', `#${n.pri}`), pn, hc > 0 && S('rcnt', '' + hc)), !isCh && seg && S('who-role', seg), E(rollSub(n, flat || isCh), n.ov || n.st ? 'warn' : (n.od < -0.5 ? K_WT : (n.od > 0.5 ? K_GD : '')))));
          const cells = [
            who, V($(n.w)), V($(cv)), V($(n.p50)),
            V(n.risk > 0 ? $(n.risk) : DH, cx(K_CW, n.risk > 0 ? K_BD : '')),
            V(n.wow != null ? $s(n.wow) : DH, cx(K_CW, sgnC(n.wow))),
            ic(K_CV),
          ];
          return hc ? h('div', rCls, { 'data-go': dtG(n.k), role: K_BTN, tabindex: 0 }, ...cells) : B2(dtG(n.k), rCls, ...cells);
        }))
          : nt(scp ? 'No direct reports.' : 'No matching calls.'),
        ft(scp ? sAct('roll_root', 'Full roll-up', 'tree') : (m.ds.length ? nxt(K_OD, `Deal docket (${m.ds.length})`) : nxt(K_SC, 'View schedule'))));
    },
    detail() {
      const n = by(mKey) || m.an;
      if (!n) return hd('Details unavailable');
      const own = n.k === m.ak, canE = canSubmit() && (own || canOrgW()), lr = !own && canOrgW(), rV = lr && !n.ru, td = n.ds[0], nrp = m.tier !== 'rep';
      const jDir = n.ru && n.ks.length && (!own || m.ns.length > 12), exD = [...n.ds.slice(1)].sort((a, b) => b.a - a.a).slice(0, 4), nTot = max(n.ds.length, num(n.oc)), shw = (td ? 1 : 0) + exD.length;
      const [pn, seg] = spN(n, n.rl);
      const cta = canE && !rV ? (lr ? okB(edG(n.k), 'Add your read') : edBtn(n)) : null;
      return D0(
        avHd(n, pn, `${seg || n.rl} · ${n.sl}${n.fb && !n.sub ? ` · ${n.ru ? 'Team sum' : 'Closed won'} fallback` : ''}`),
        buildBenchCard(n, false, null, { cta }),
        stNote(n), rNote(n.p10, n.med, n.p90, n.sh, n.oc, n.ts), nt(n.nt),
        n.ins[0] && nt(`${cap(n.ins[0].tag || 'field')}: ${n.ins[0].note}`), td && rDeal(td, false),
        exD.length && L(...exD.map(d => B2(`deal_detail:${d.id}`, K_RW, GR(B(d.t), E(`${d.sg}${d.v ? ` · ${d.v}` : ''}`)), V($(d.a)), S(`${K_MT} ${K_MD}`, d.od1), ic(K_CV)))),
        nTot > shw && (() => { const tx0 = `${shw ? '+' : ''}${pl(nTot - shw, shw ? 'more open deal' : 'open deal')} in pipeline.`; return !n.ru && n.ds.length > shw ? D(K_MR, sAct(`odds_rep:${n.l}`, `See all ${n.ds.length} open deals`)) : (m.ds.length > 0 && n.ru ? D(K_MR, sAct(K_OD, tx0)) : nt(tx0)); })(),
        A(sAct('ask', LBL_ASK, 'up', K_LF), canNudge() && !own && (n.ov || n.st) && nrp && act(K_ND, LBL_PN, K_SD),
          jDir ? nxt(`subroll:${n.k}`, `View ${pl(n.ct, 'direct report')}`)
            : (own && nrp ? nxt(K_RL, 'Review team') : (canE && rV && td && nxt(edG(n.k), 'Log verdict')))));
    },
    edit() {
      const n = edN();
      if (!n) return hd('Cannot edit', 'Select a node first.');
      const own = n.k === m.ak, vO = !own && !n.ru, ed = edOf(n), td = curD();
      const [pn, seg] = spN(n, n.rl);
      const saveLbl = busy ? K_SV : (own ? (n.sub ? 'Update forecast' : 'Submit forecast') : (vO ? 'Save verdict' : 'Save adjustment'));
      const saveB = btn('save', `act ${K_PR}`, dis(), saveLbl);
      const confCard = sy.c ? D('confirm-card',
        D('confirm-body', B('Forecast updated elsewhere'),
          h('p', '', { role: 'alert', id: 'fo-fc-err' }, sy.c.ml != null ? `Latest saved call is ${$c(sy.c.ml)}.` : 'A newer call was saved elsewhere.')),
        D('confirm-acts', refP && sAct('load_latest', 'Load latest', K_RS, '', dis()), btn('save_force', `act ${K_PR}`, dis(), busy ? K_SV : 'Save anyway'))) : null;
      if (!vO) {
        return D0(
          avHd(n, own ? 'Your forecast' : `Your read on ${pn}`,
            own ? `${seg || n.rl} · ${n.fb && !n.sub ? `Starting from ${n.ru ? 'team sum' : 'closed won'}` : n.sl}` : `${seg || n.rl} · ${n.sl}`),
          confCard,
          stNote(n),
          buildBenchCard(n, true, saveB, { cta: D('cap-acts', cancelB('cancel'), !sy.c && saveB) }),
          S('field-lbl', 'Rationale'),
          inp(K_NT, dr.note, 'Rationale (optional)', 240),
          !sy.c && errP(true));
      }
      return D0(
        avHd(n, 'Your verdict', 'Rep’s call stays intact.'),
        confCard,
        td && rDeal(td, true, vds[td.id], ed),
        !sy.c && errP(true),
        A(cancelB('cancel'), !sy.c && saveB));
    },
    saved() {
      const k = lastSv || eKey || m.ak, z = saved[k], n = by(k) || m.an;
      if (!z || !n) return SCR.home();
      const own = k === m.ak, vO = !own && !n.ru, [pn, seg] = spN(n, n.rl);
      return D('confirmed', seal(false), H2(own ? 'Your call is in.' : (vO ? 'Verdict saved.' : 'Adjustment saved.')),
        !vO && P(`Saved for ${pn}${seg ? ` · ${seg}` : ''}.`),
        bp('is-won rcpt-wrap', 'rcpt',
          !vO && rcR(lvls().join(' / '), B([0, 1, 2].map(i => $(num(z[`n${i}`]) * 1e3)).join(' / '))),
          !vO && rcR('Won', V(`${$(n.w)}${n.q > 0 ? ` of ${$(n.q)}` : ''}`, K_GD)),
          !vO && z.note && D('rcpt-note', z.note),
          ...(z.sv || []).map(x => D('rcpt-note', B(`${x.t} · ${x.v}`), x.w && ` — ${x.w}`))),
        !own && P('Statuses update when each owner submits.'),
        D('flex conf-acts', !m.lk && sAct(edG(k), 'Edit again', K_ED), okB(K_HM, LBL_BF, K_BK)));
    },
    schedule() {
      const card = (dueT, lbl, subT, ps) => bp('', 'sched-card',
        D('flex sched-main', S('meta sched-due', dueT), GR(B(lbl), E(subT))),
        ps.length && D('sched-avs', ...ps.map(p => B2(dtG(p.k), 'sched-av-btn', createAvatar(document, pName(p), { sm: true, dot: avDot(p) })))));
      const rs = m.sc.length ? m.sc.map(l => card(
        ok([fmtDay(l.due_at, m.tz) || l.weekday_label || '', l.time_label]).join(' · '),
        l.layer_label, l.status_summary,
        m.ns.filter(n => n.lv === l.layer_depth || lo(n.rl) === lo(l.layer_label)).slice(0, 5)))
        : (m.an ? [card(m.an.dd || m.due || 'Weekly', m.an.l, m.an.sl, [m.an])] : []);
      return D0(hd(m.wk ? `Week ${m.wk} schedule` : LBL_WS, m.qd, canOrgW() && act(K_SS, 'Edit', K_ED)),
        D('sched-cards', ...rs), nt('Reminders open each person’s forecast in Claude on schedule.'),
        m.tier !== 'rep' && canNudge() && m.os.length && A(nxt(K_ND, LBL_PN)));
    },
    flows() {
      return pg('Switch view', busy && loadLbl ? `Loading ${loadLbl}…` : 'Move between Sales Analytics and Sales Forecast.',
        L(...SUITE_FLOWS.map(([slug, title, desc]) => pickRow(`flow:${slug}`, slug, title, desc, m.engine === slug, dis()))),
        errP(), openLib && ft(sAct('all_pkgs', 'All packages', K_SL), false));
    },
    period_pick() {
      const wks = m.traj, cur = wks.find(w => w.cur) || wks.at(-1), cvT = v => (v != null ? `${v.toFixed(1)}×` : DH), $o = v => (v != null ? $c(v) : DH);
      const pendP = busy && loadKey.startsWith('p:') ? loadKey.slice(2) : '';
      const qO = refP && m.availP.length > 1 ? [...m.availP.slice(0, 3)].reverse() : [];
      const qT = qO.length > 1 ? D('tj-qt', ...qO.map(p => {
        const ld = pendP === p.period;
        return btn(`pick_p:${p.period}`, cx('tj-qb', (pendP ? ld : p.is_selected) && K_ON, ld && K_LDG), dis(), ld && S('spin tj-sp'), p.period);
      })) : null;
      const rM = new Map();
      let card = null;
      if (wks.length >= 2) {
        const hasDy = wks.every(x => x.dy != null) && wks.at(-1).dy > wks[0].dy, hasCv = wks.some(r => r.cv != null), hasP50 = wks.some(r => r.m != null);
        const isCv = hasCv && sy.tt === 1, pt = m.pt, psw = m.psw, pFp = pt?.fp || psw?.fp || '', pSh = pFp ? pFp.split(' ').at(-1) : '';
        const pqW = pt?.ws || [], pqC = pt?.cv || [];
        const canQ3 = isCv ? !!(pqC.length || psw?.cv != null) : !!(pqW.length || psw?.w != null || psw?.wp != null);
        const onQ3 = canQ3 && !!sy.tq, onP50 = !isCv && hasP50 && !!sy.tm;
        const w = max(260, min(650, gw() - 36)), pL = 8, pR = isCv ? 26 : 14, pT = 12, pH = 152, pB = pT + pH, ht = pB + 22;
        const xEnd = w - pR, xNow = xEnd - max(24, min(42, round((xEnd - pL) * 0.08))), pW = max(120, xNow - pL);
        const t0 = hasDy ? wks[0].dy : 0, t1 = hasDy ? max(wks.at(-1).dy, ...m.wonS.map(x => x.dy), ...m.callS.map(x => x.dy)) : wks.length - 1;
        const X = t => pL + ((max(t0, min(t1, t)) - t0) / max(1, t1 - t0)) * pW, xOf = (r, i) => X(hasDy ? r.dy : i), f = x => x.toFixed(1);
        const stP = ps => (!ps.length ? '' : ps.reduce((a, p, i) => `${a}${i ? `H${f(p.x)}V${f(p.y)}` : `M${f(p.x)} ${f(p.y)}`}`, '') + (xEnd > ps.at(-1).x + 0.2 ? `H${f(xEnd)}` : ''));
        const hLn = (c, y) => svg('line', { class: c, x1: pL, x2: xEnd, y1: y, y2: y });
        const mv = (v, u, c = '') => S('tj-mv', V(v, c), S(K_MU, u)), lastAt = (xs, dy, k) => [...xs].reverse().find(x => x.dy <= dy)?.[k] ?? null;
        const hiRow = k => { for (const [rk, el] of rM) clT(el, 'is-hi', rk === k); };
        const cu = svg('line', { class: 'tj-cu', x1: xNow, x2: xNow, y1: pT - 4, y2: pB }), actMk = cir(xNow, pT, 4.5, { class: 'tj-act', style: 'display:none' });
        const art = svg('svg', { class: 'tj-s', viewBox: `0 0 ${w} ${ht}`, width: w, height: ht, interactive: 1 });
        let prevLx = -99;
        const lbls = wks.flatMap((r, i) => {
          const x = xOf(r, i), last = i === wks.length - 1;
          if (i && !last && (x - prevLx < 36 || xNow - x < 36)) return [];
          prevLx = x;
          return [svg('text', { x, y: ht - 5, 'text-anchor': !i ? 'start' : 'middle' }, `Wk ${r.wi}`)];
        });
        const rN = B(''), rD = S('tj-d', ''), rS = S(K_MT, ''), rV = D('tj-vs');
        const setH = (cls, n, d, sub) => {
          const ok0 = d != null && abs(d) >= 500;
          rN.className = cls; tx(rN, n); tx(rD, ok0 ? $cs(d) : ''); rD.className = cx('tj-d', ok0 ? sgnC(d, K_WT, '') : ''); rD.hidden = !ok0; tx(rS, sub);
        };
        const mkQ3 = (xs, k, fb, Y) => {
          if (!onQ3) return '';
          const pIn = hasDy ? xs.filter(x => x.dy > t0 && x.dy <= t1) : [], b0 = hasDy ? lastAt(xs, t0, k) : null;
          if (pIn.length || b0 != null) return stP([...(b0 != null ? [{ x: X(t0), y: Y(b0) }] : []), ...pIn.map(x => ({ x: X(x.dy), y: Y(x[k]) }))]);
          return fb != null ? stP([{ x: pL, y: Y(fb) }, { x: xEnd, y: Y(fb) }]) : '';
        };
        const sgnN = (v, u, dp = 1) => `${v >= 0 ? '+' : '\u2212'}${dp ? abs(v).toFixed(dp) : abs(v)}${u}`;
        const apP = (c, d) => { if (d) ap(art, svg('path', { class: c, d })); };
        const apA = (c, ps, ln) => apP(c, ps.length ? `${ln}V${f(pB)}H${f(ps[0].x)}Z` : '');
        const pBtn = (g, cls, on0, lbl) => btn(g, cx(cls, on0 && K_ON), { [AP]: '' + on0 }, lbl);
        const wkSub = r => `Week ${r.wi} · ${r.dt || cap(r.st)}`, mkDf = (c, s) => S(cx('tj-df', c), `${s} since Wk ${wks[0].wi}`);
        const qAt = (xs, k, fb, r) => (onQ3 ? (lastAt(xs, r.dy ?? 999, k) ?? fb ?? null) : null);
        let evts, defI, onEv, leg, drfEl;

        if (isCv) {
          const cvRaw = wks.flatMap((r, i) => (r.cv != null ? [{ x: xOf(r, i), v: r.cv, r }] : []));
          const cHi = max(3.3, ...cvRaw.map(p => p.v), ...(onQ3 ? [...pqC.map(x => x.cv), num(psw?.cv)] : [])) * 1.16, Y = v => pB - (max(0, v) / cHi) * pH;
          const cvPts = cvRaw.map(p => ({ ...p, y: Y(p.v) })), cvLn = stP(cvPts), cvDots = cvPts.map(p => cir(p.x, p.y, 3, { class: 'tj-vd' }));
          ap(art, hLn('tj-b', pB), hLn('tj-vq', Y(3)), svg('text', { class: 'tj-vlb', x: xEnd + 5, y: Y(3) + 3.5 }, '3×'));
          apP('tj-pq', mkQ3(pqC, 'cv', psw?.cv, Y)); apA('tj-va', cvPts, cvLn); apP('tj-vl', cvLn);
          ap(art, cu, ...lbls, ...cvDots);
          evts = cvPts.map(p => ({ x: p.x, r: p.r })); defI = max(0, evts.length - 1);
          const dV = cvPts.length > 1 ? cvPts.at(-1).v - cvPts[0].v : null;
          onEv = ev => {
            const r = ev.r, qv = qAt(pqC, 'cv', psw?.cv, r), dq = qv != null && r.cv != null ? r.cv - qv : null;
            cvDots.forEach((d, j) => sa(d, 'r', abs(cvPts[j].x - ev.x) < 1 ? 4.8 : 3));
            setH('cov', cvT(r.cv), null, wkSub(r));
            rc(rV, ...ok([dq != null ? mv(sgnN(dq, '×'), `vs ${pSh} (${cvT(qv)})`, dq >= 0 ? K_GD : K_WT) : (r.op != null && mv($c(r.op), 'open'))]));
            hiRow(r.k);
          };
          leg = ok([['v', 'Pipeline coverage'], onQ3 && ['q', pFp]]);
          drfEl = dV != null && mkDf(dV >= 0 ? K_GD : K_WT, sgnN(dV, '×'));
        } else {
          const wIn = hasDy ? m.wonS.filter(s => s.dy > t0 && s.dy <= t1) : [], cIn = hasDy ? m.callS.filter(s => s.dy >= t0 && s.dy <= t1) : [];
          const baseW = (hasDy && m.wonS.length ? lastAt(m.wonS, t0, 'cm') : null) ?? wks[0].w ?? 0, qV = max(...wks.map(x => num(x.q)), num(cur?.q), 0);
          const hi = max(qV, baseW, ...wks.flatMap(x => [num(x.c), onP50 ? num(x.m) : 0, num(x.w)]), ...wIn.map(x => x.cm), ...cIn.map(x => x.c), ...(onQ3 ? [...pqW.map(x => x.cm), num(psw?.w)] : []), 1) * 1.1;
          const Y = v => pB - (max(0, num(v)) / hi) * pH;
          const wPts = wIn.length ? [{ x: X(t0), y: Y(baseW) }, ...wIn.map(s => ({ x: X(s.dy), y: Y(s.cm) }))] : wks.flatMap((r, i) => (r.w != null ? [{ x: xOf(r, i), y: Y(r.w) }] : []));
          const cPts0 = cIn.length >= 2 ? cIn.map(s => ({ x: X(s.dy), y: Y(s.c), v: s.c, kd: s.kd, s })) : wks.flatMap((r, i) => (r.c != null ? [{ x: xOf(r, i), y: Y(r.c), v: r.c, kd: 'week' }] : []));
          const cPts = [];
          for (const p of cPts0) { const pr = cPts.at(-1); if (pr && abs(p.x - pr.x) < 8) cPts[cPts.length - 1] = pr.kd === 'week' && p.kd === 'edit' ? pr : p; else cPts.push(p); }
          const mPts = onP50 ? wks.flatMap((r, i) => (r.m != null ? [{ x: xOf(r, i), y: Y(r.m) }] : [])) : [], wLn = stP(wPts);
          const risers = cPts.slice(1).flatMap((p, i) => (abs(p.y - cPts[i].y) >= 0.6 ? [svg('line', { class: cx('tj-rs', p.v > cPts[i].v ? 'up' : 'dn'), x1: p.x, x2: p.x, y1: cPts[i].y, y2: p.y })] : []));
          const cDots = cPts.map(p => cir(p.x, p.y, p.kd === 'edit' ? 2.3 : 2.8, { class: cx('tj-dc', p.kd === 'edit' && 'is-ed') }));
          ap(art, hLn('tj-b', pB), qV > 0 && hLn('tj-q', Y(qV)));
          apP('tj-pq', mkQ3(pqW, 'cm', psw?.w, Y)); apA('tj-a', wPts, wLn); apP('tj-lw', wLn); apP('tj-lm', stP(mPts)); apP('tj-lc', stP(cPts));
          ap(art, ...risers, cu, ...lbls, ...mPts.map(p => svg('rect', { class: 'tj-dm', x: p.x - 3.2, y: p.y - 3.2, width: 6.4, height: 6.4, rx: 1, transform: `rotate(45 ${f(p.x)} ${f(p.y)})` })), ...cDots, actMk);
          evts = wks.map((r, i) => ({ kd: 'wk', x: xOf(r, i), r }));
          const addEv = (x, o) => { if (!evts.some(e => abs(e.x - x) < 4)) evts.push({ x, ...o }); };
          wIn.forEach(s => addEv(X(s.dy), { kd: 'won', s }));
          cPts.forEach(p => { if (p.kd === 'edit') addEv(p.x, { kd: 'edit', s: p.s, aw: lastAt(m.wonS, p.s.dy, 'cm') ?? baseW }); });
          evts.sort((a, b) => a.x - b.x); defI = max(0, evts.findLastIndex(e => e.kd === 'wk'));
          const drf = cPts.length > 1 ? cPts.at(-1).v - cPts[0].v : null;
          onEv = ev => {
            cDots.forEach((d, j) => sa(d, 'r', abs(cPts[j].x - ev.x) < 1 && ev.kd !== 'won' ? 4.4 : (cPts[j].kd === 'edit' ? 2.3 : 2.8)));
            actMk.style.display = ev.kd === 'won' ? '' : 'none';
            if (ev.kd === 'won') {
              sa(actMk, 'cx', ev.x); sa(actMk, 'cy', Y(ev.s.cm));
              setH(K_GD, `+${$c(ev.s.dl)}`, null, `${ev.s.dt} · ${ev.s.ct > 1 ? `${ev.s.tp} +${ev.s.ct - 1}` : ev.s.tp}`);
              rc(rV, mv($c(ev.s.cm), 'won', K_GD)); hiRow('');
            } else if (ev.kd === 'edit') {
              setH('', $c(ev.s.c), ev.s.dl, ev.s.nt ? `${ev.s.dt} · ${ev.s.nt}` : `${ev.s.dt || `Week ${ev.s.wi}`} · Call edit`);
              rc(rV, ...ok([ev.aw != null && mv($c(ev.aw), 'won', K_GD)])); hiRow(ev.s.k);
            } else {
              const r = ev.r, qw = qAt(pqW, 'cm', psw?.w, r), dw = qw != null && r.w != null ? r.w - qw : null;
              const dPts = onQ3 && dw == null && r.wp != null && psw?.wp != null ? round(r.wp - psw.wp) : null;
              setH('', $o(r.c), r.d, wkSub(r));
              rc(rV, ...ok([
                dw != null ? mv($cs(dw), `won vs ${pSh}`, dw >= 0 ? K_GD : K_WT)
                  : (dPts != null ? mv(sgnN(dPts, ' pts', 0), `won vs ${pSh}`, dPts >= 0 ? K_GD : K_WT)
                    : (r.w != null && mv($c(r.w), r.wp != null ? `won (${round(r.wp)}%)` : 'won', K_GD))),
                onP50 && r.m != null && mv($c(r.m), 'model', K_MD),
              ]));
              hiRow(r.k);
            }
          };
          leg = ok([['c', L_FR], ['w', L_CW], qV > 0 && ['q', `Quota ${$c(qV)}`], onP50 && ['m', L_M50], onQ3 && ['q', `${pFp} won`]]);
          drfEl = drf != null && mkDf(sgnC(drf, K_WT, K_MT), $cs(drf));
        }
        const setI = i => { const ev = evts[i] || evts[defI]; sa(cu, 'x1', ev.x); sa(cu, 'x2', ev.x); onEv(ev); };
        let ci = defI; setI(ci);
        const pX = e => { const r0 = gr(art) || { left: 0, width: w }, x = ((e.clientX - r0.left) / (r0.width || w)) * w; return evts.reduce((b, ev, i) => (abs(ev.x - x) < abs(evts[b].x - x) ? i : b), 0); };
        const bx = h('div', 'tj-p', { tabindex: 0, role: K_GRP, ...al(`Weekly ${isCv ? 'coverage' : 'forecast'} trajectory chart`) }, art);
        on(bx, {
          [K_PMV]: e => { if (e.pointerType !== K_TCH) setI(ci = pX(e)); }, [K_PDN]: e => setI(ci = pX(e)), [K_PLV]: () => setI(ci = defI),
          [K_KDN]: e => { if (e.key === K_AL || e.key === K_AR) { pd(e); setI(ci = max(0, min(evts.length - 1, ci + (e.key === K_AR ? 1 : -1)))); } },
        });
        const hasP = !isCv && hasP50;
        const tBar = (hasCv || hasP || canQ3) ? D('tj-tb',
          hasCv ? D('tj-qt tj-tabs', pBtn('tj_t:0', 'tj-qb', !isCv, 'Bookings & call'), pBtn('tj_t:1', 'tj-qb', isCv, 'Coverage')) : S0(''),
          (hasP || canQ3) && D('tj-tgs', hasP && pBtn('tj_m', 'tj-tg', onP50, L_M50), canQ3 && pBtn('tj_q', 'tj-tg', onQ3, `vs ${pSh}`))) : null;
        card = bp('tj-w', 'tj-c', tBar, D('tj-h', D('tj-wk', rN, rD, rS), rV), bx, D('tj-lg', ...leg.map(([c, l]) => S('tj-li', S(`tj-sw ${c}`), l)), drfEl));
      } else if (cur) {
        const cl0 = (k, v, c = '', sb = '') => D('cap-cell', S('cap-k', k), D(cx(`${K_VL} cap-v`, c), v, sb && ' ', sb && S('cap-sub', sb)));
        card = bp('tj-w', 'tj-c', D('cap-ledger',
          cl0('Won', $o(cur.w), K_GD, cur.wp != null ? `${round(cur.wp)}%` : ''),
          cl0('Coverage', cvT(cur.cv)), cl0(L_FR, $o(cur.c)),
          cl0('Model P50', $o(cur.m), cur.m != null ? K_MD : K_MT)),
          nt('Lock each weekly call to track how bookings, coverage, and calls evolve week over week.'));
      }
      const tbl = wks.length ? D0(
        D('cols tj-hd', S0('Week'), S0('Won'), S0('Cov'), S0(L_FR), S('col-mod', 'Model'), S0('')),
        D('rows', ...[...wks].reverse().map(r => {
          const op = sy.tw === r.k, ww = r.d != null ? $cs(r.d) : (r === wks[0] && wks.length > 1 ? 'Base' : '');
          const rb = btn(`tw:${r.k}`, cx('row tj-r', op ? K_OPN : ''), { [AE]: op },
            GR(B(`Week ${r.wi}`), E(r.cur && r.st !== 'locked' ? 'Live' : (r.dt ? `Locked · ${r.dt}` : cap(r.st)))),
            S('tj-td', V($o(r.w), K_GD), r.wp != null && E(`${round(r.wp)}%`)),
            V(cvT(r.cv)),
            S('tj-td', V($o(r.c)), ww && E(ww, r.d != null ? sgnC(r.d, K_BD, '') : '')),
            V($o(r.m), cx('col-mod', r.m != null ? K_MD : K_MT)), ic(K_CV));
          rM.set(r.k, rb);
          if (!op) return rb;
          const fs = ok([
            r.wc != null && r.bc != null && [`${lvls()[0]}–${lvls()[2]} `, `${$c(r.wc)} – ${$c(r.bc)}`],
            r.op != null && ['Open ', $c(r.op)], r.m != null && ['Model ', $c(r.m), '', K_MD],
            r.tt > 0 && ['Submitted ', `${r.sb}/${r.tt}`],
          ]);
          return D0(rb, D('tj-ex', fs.length && fFacts(fs),
            r.ls.length ? D('tj-ls', ...r.ls.map(ld => D('tj-l', GR(B(ld.name), ld.role && E(ld.role), ld.rationale && P(`“${ld.rationale}”`, 'tj-q2')), V($o(ld.call)))))
              : nt('No individual leader submissions captured for this week.')));
        })),
      ) : nt(`No weekly snapshots yet for this ${pN()}.`);
      return D0(hd(m.isMo ? 'Month trajectory' : 'Quarter trajectory', pendP ? `Loading ${pendP}…` : m.qd, qT), D(cx('tj-body', pendP ? 'is-busy' : ''), card, tbl), errP(),
        D('actions', sAct('ask_traj', LBL_ASK, 'up', K_LF), canOrgW() && !m.lk ? nxt(K_LK, lkLbl()) : nxt(K_ACC, 'Full accuracy')));
    },
    options() {
      const mkO = xs => ok(xs).map(x => opt(...x));
      const { ars } = m.cust, rN = arr(ars?.rules).length, sN = arr(ars?.slots).length, cSnap = mrSnap(m.cfg);
      const isMoCfg = cSnap.forecast_period === 'monthly';
      const mrMeta = (rN || sN)
        ? ok([isMoCfg && 'Monthly', rN && pl(rN, 'rule'), sN && pl(sN, 'slot')]).join(' · ')
        : (isMoCfg ? 'Monthly' : (mrHasNonDef(cSnap) ? 'Custom knobs' : 'Standard'));
      const is = mkO([
        [K_SC, LBL_WS, 'calendar'],
        canTeam() && [K_ST, m.demo ? 'Team roster' : 'Team', 'tree', m.hm === 'auto_derived' ? 'Setup' : `${new Set(m.ns.map(n => n.lv)).size} layers`],
        openG && ['goals', 'Goals & quotas', K_SL, m.ml.q ? $(m.ml.q) : 'Set'],
        [K_MRU, 'Model & rules', K_SL, mrMeta],
      ]);
      const ts = mkO([refP && ['refresh', 'Refresh data', K_RS]]);
      return D('options', ...is, ts.length && D('options-sub', ...ts));
    },
    model_rules() {
      if (!mr) mr = mrSnap(m.cfg);
      const base = mrSnap(m.cfg), ed = m.isOwner && !!callT, dCnt = mrDiffCount(base, mr), nonDef = mrHasNonDef(mr);
      const moSel = mr.forecast_period === 'monthly', mrN = moSel ? 'month' : 'quarter', mrPl = moSel ? 'months' : 'quarters';
      const { rulesSec, slotsSec, rbSec, hasCust } = custSections(false);
      const rbVer = m.cust.rb?.rulebook_version;
      const sub = ok([`${m.pkg}${m.ver ? `@${m.ver}` : ''}`, rbVer != null && `Rulebook v${rbVer}`, 'Cadence & deadlines live in Weekly schedule.']).join(' · ');
      const bRow = (l, h0, ctl) => D('mr-row', GR(B(l), E(h0)), ctl);
      const bPer = () => bRow('Forecast period', 'Target horizon for forecast calls, model landing, and backtests.', ed
        ? D('mr-seg', ...[['quarterly', 'Quarterly'], ['monthly', 'Monthly']].map(([v, t]) => btn(`mrtog:forecast_period:${v}`, cx('mr-sb', mr.forecast_period === v && K_ON), { [AP]: '' + (mr.forecast_period === v) }, t)))
        : V(cap(mr.forecast_period || 'quarterly')));
      const bTog = (k, l, h0) => bRow(l, h0, ed
        ? D('mr-seg', ...[[true, 'On'], [false, 'Off']].map(([v, t]) => btn(`mrtog:${k}:${v ? 1 : 0}`, cx('mr-sb', mr[k] === v && K_ON), { [AP]: '' + (mr[k] === v) }, t)))
        : V(mr[k] ? 'On' : 'Off'));
      const bLook = () => {
        const cur = num(mr.lookback_days, 365), ps = [[180, '180d'], [365, '365d'], [730, '2yr']];
        if (!ed) return bRow('Historical calibration lookback', 'Trailing closed deals used to calibrate stage & slip odds.', V(`${cur}d`));
        const inP = ps.some(([v]) => v === cur);
        return bRow('Historical calibration lookback', 'Trailing closed deals used to calibrate stage & slip odds.',
          D('mr-seg', ...ps.map(([v, t]) => btn(`mrtog:lookback_days:${v}`, cx('mr-sb', cur === v && K_ON), { [AP]: '' + (cur === v) }, t)),
            !inP && V(`${cur}d`, 'mr-cur')));
      };
      const bInp = (k, l, h0, ph, pfx = '', isTxt = false) => bRow(l, h0, ed
        ? D('mr-iw', pfx && S(K_MT, pfx), h('input', cx('line-input mr-in', isTxt && 'mr-in--w'), { name: `mr:${k}`, type: isTxt ? 'text' : 'number', placeholder: ph, ...(isTxt ? {} : { min: 0, step: 'any' }), ...al(l), value: mr[k] == null ? '' : '' + mr[k] }))
        : V(mr[k] === '' || mr[k] == null ? 'None' : `${pfx}${mr[k]}`));
      const advEl = h('details', 'mr-adv', { 'data-mr-adv': '1', ...(mrAdv ? { open: '' } : {}) },
        h('summary', 'mr-adv-sum', 0, S0(S('mr-adv-ch', '▸'), ' Advanced calibration & call triggers'), S(K_MT, '20 settings')),
        D('mr-adv-body', ...MR_ADV.map(([gt, fs]) => D('mr-grp', S('mr-gl', gt), D('mr-grid', ...fs.map(f0 => {
          const [k, l0, h00, u, a1, a2, a3] = f0, cur = mr[k];
          const l = k === 'backtest_quarters' ? `Backtest ${mrPl}` : l0;
          const h0 = k === 'backtest_quarters' ? `Completed ${mrPl} scored in backtest.` : (k === 'slip_prior_strength' ? `EB shrinkage for cross-${mrN} slip decay.` : h00);
          let ctl;
          if (!ed) ctl = V(u === 'sel' ? (a1.find(x => x[0] === cur)?.[1] || str(cur)) : (cur === '' || cur == null ? 'Auto' : (u === '$' ? `${m.sym}${cur}` : `${cur}${u}`)));
          else if (u === 'sel') ctl = sel(`mr:${k}`, a1, cur, l);
          else ctl = D('mr-iw mr-iw--s', u === '$' && S(K_MT, m.sym), h('input', 'line-input mr-in', { name: `mr:${k}`, type: 'number', min: a1, max: a2, step: a3, placeholder: 'Auto', ...al(l), value: cur == null ? '' : '' + cur }), u && u !== '$' && S(K_MT, u));
          return D('mr-cell', D('mr-ct', B(l), ctl), E(h0));
        }))))));
      advEl.addEventListener('toggle', () => { mrAdv = advEl.open; });
      const askRuleB = ed && sAct('ask_rule', hasCust ? '+ Add or edit in Claude' : 'Ask Claude to add a rule', 'up', K_SM);
      const custBlk = hasCust
        ? D0(rulesSec, slotsSec, askRuleB && D('mr-ask', askRuleB))
        : sec('Custom rules & SQL slots', D('mr-empty', GR(B('No custom rules or SQL slots active'), E('Running standard sales_forecast defaults. Add conditional rules (partner boosts, Commit gates, deal caps) or SQL slots via Claude or Git.')), askRuleB));
      const cBox = confirmBox(K_MRU);
      const saveDis = busy || dCnt === 0 ? { [K_FL2]: K_TT } : 0;
      return D0(
        hd('Model & rules', sub, ed && nonDef ? sAct('mr_reset', 'Reset knobs', '', K_SM, dis()) : null),
        !ed && nt('Read-only view — Workspace Owners can adjust model settings and custom rules.'),
        sec('Model basics', D('mr-list',
          bPer(),
          bTog('include_create_and_close', 'Include create-and-close velocity', `Add expected revenue from deals created and won before ${mrN} end.`),
          bTog('current_quarter_only', `Current ${mrN} pipeline only`, `Limit open pipeline to current-${mrN}, past-due, and undated deals.`),
          bLook(),
          bInp('min_deal_amount', 'Minimum deal size floor', 'Ignore deals smaller than this amount (blank = no floor).', 'None', m.sym),
          bInp('exclude_deal_types', 'Excluded deal types', 'Comma-separated CRM deal types excluded from this forecast.', 'e.g. renewal, services', '', true))),
        advEl,
        custBlk,
        rbSec || sec('Workspace Rulebook', nt('Inherits active workspace defaults.')),
        cBox,
        notice && D('msg good', notice),
        errP(),
        !cBox && (ed
          ? A(cancelB(), h('span', 'mr-dirty', { id: 'mr-dirty' }, dCnt ? `${pl(dCnt, 'unsaved change')}` : ''), btn('mr_save', cx('act', K_PR), { id: 'mr-save-btn', ...saveDis }, busy ? K_SV : 'Save settings'))
          : A(sAct(K_BK, 'Back', K_BK))));
    },
    scenario() {
      const sDis = () => (busy || !refP ? { disabled: 'true' } : 0);
      const os = inM ? [[0, L_FR, mlView(true).short.expected], ...(m.ml.hc ? [[3, L_OO, mlView(false).short.expected]] : [])]
        : (m.an ? scns().map((l, i) => [i, l, $(m.an.cs[VIEW_ORDER[i]] ?? m.an.ml)]) : []);
      const srvMl = m.scns.length > 1 ? m.scns.filter(x => x.id !== 'open_pipe_only') : [];
      return pg(LBL_SW, inM ? `Baseline includes expected in-${pN()} new deals.` : 'Preview only — call stays intact.',
        L(...os.map(([i, l, v]) => B2(`case:${i}`, K_RW, S(K_GR, l), V(v), ic(sc === i ? K_CK : K_CV)))),
        srvMl.length && SEC(K_BL, D(K_FRM, 'Forecast scenarios'), scnL(srvMl, m.actS || 'base', sDis)), errP());
    },
    nudge() {
      const [rs, t] = nRec();
      if (!t) return pg('Everyone is submitted', 'No overdue calls to nudge.', A(act(K_BK, 'Back', K_BK)));
      nKey = t.k;
      const [p, fn, sb, cp, cut, lnk, lk] = nDraft(t), ovR = rs.filter(r => r.ov), stN = rs.length - ovR.length, gm = {};
      (ovR.length ? ovR : rs).forEach(r => { const k = r.ru ? (lo(r.rl) || 'leader') : 'rep'; gm[k] = (gm[k] || 0) + 1; });
      const brk = O.entries(gm).map(([k, c]) => `${c} ${k}${c === 1 || k.endsWith('s') ? '' : 's'}`).join(', ');
      const sub = rs.length > 1
        ? (ovR.length ? `${ovR.length} overdue · ${brk}${stN ? ` · ${stN} stale` : ''}` : `${stN} stale · ${brk}`)
        : (lk ? `Reopens ${p}’s Claude thread.` : `Opens Claude for ${p}’s check-in.`);
      const pk = rs.length > 4 ? D('grow nudge-pick', sel('ntarget', rs.map(r => [r.k, `${r.l} · ${r.rl}${r.st ? ' (stale)' : ''}`]), t.k, 'Recipient'))
        : (rs.length > 1 ? rTab('Recipient', rs.map(r => r.l), t.l, 'target') : B(t.l));
      const sL = s => (busy ? 'Sending…' : s), cBox = confirmBox(K_ND);
      return pg(LBL_PN, sub, BW(pk, rTab('Delivery', CH, CH[ch], 'channel')),
        D('draft', ...(!ch ? [D('sender', B(sb)), P(`Hi ${fn},`), P(`${cp} Lock at ${cut}.`), P(lnk, 'mono')] : [h('p', '', 0, `${fn}, ${cp} `, S('mono', lnk), ' (STOP to opt out)')])),
        nt(ch ? 'SMS links to Claude.' : 'Emails link to Claude (4h cooldown).'),
        cBox, nMsg && D(nOk ? 'msg good' : 'msg', nMsg), errP(),
        !cBox && A(cancelB(),
          ch ? (copied ? S('flex good', ic(K_CK), 'Draft copied') : nxt('copy_nudge', 'Copy text draft', K_PR))
            : FL(rs.length > 1 && sAct('send_all_nudge', sL(`Nudge all ${rs.length}`), K_SD, '', dis()), okB('send_nudge', sL('Send email nudge'), K_SD))));
    },
    accuracy() {
      const a = m.acc, sh = exp.accall || a.rs.length <= 10 ? a.rs : a.rs.slice(0, 10), sg = (v, u) => `${v > 0 ? '+' : ''}${v}${u}`;
      const fs = [[a.mp, 'MAPE ', '%'], [a.bi, 'Bias ', '%', 1], [a.hi, `${lvls()[0]} hit `, '%'], [a.va, 'Judgment ', ' pts', 1]]
        .filter(x => x[0] != null).map(([v, l, u, s]) => S0(l, B(s ? sg(v, u) : `${v}${u}`)));
      const hasHit = sh.some(r => r.commit_hit && r.commit_hit !== 'n/a');
      return pg(LBL_AC, a.n ? `${pl(a.n, 'checkpoint')}.` : `Builds as ${pPl()} close.`,
        fs.length && FCT(...fs),
        sh.length && D(cx('cols acc-grid', !hasHit ? 'no-hit' : ''), S0('Node'), S0('Call / Actual'), S0('Err / Bias'), hasHit && S0(lvls()[0])),
        sh.length ? L(...sh.map(r => {
          const va = r.override_value_add_pct, errN = numOpt(r.abs_error_pct), biasN = numOpt(r.signed_bias_pct);
          const hit = r.commit_hit && r.commit_hit !== 'n/a' ? lo(r.commit_hit) === 'yes' : null;
          return D(cx('row acc-grid', !hasHit ? 'no-hit' : ''),
            GR(B(str(r.display_name || r.node_key)), E(`${r.fiscal_period} · Wk ${r.cycle_week_index}${va != null ? ` · ${sg(va, ' pts')}` : ''}`, va > 0 ? K_GD : (va < 0 ? K_BD : ''))),
            V(`${$(r.submitted_call)} / ${$(r.actual_closed_won)}`),
            S(cx(K_MT, errN >= 12 ? K_BD : (errN != null && errN <= 5 ? K_GD : '')), errN != null ? `${errN.toFixed(1)}%${biasN != null ? ` (${biasN > 0 ? '+' : '\u2212'}${abs(biasN).toFixed(1)}%)` : ''}` : DH),
            hasHit && (hit == null ? S(K_MT, DH) : S(cx(K_TGD, hit ? K_GD : K_BD), hit ? 'Hit' : 'Miss')));
        })) : nt(`Lock calls weekly; accuracy appears once a ${pN()} closes.`),
        moreB(a.rs.length > 10 && !exp.accall, 'accall', a.rs.length),
        ft(roViewer() ? nxt(K_RL, K_VR) : (!m.lk && canOrgW() && nxt(K_LK, lkLbl()))));
    },
    call_ledger() {
      const fMap = [['all', 'All'], ['call_override', 'Overrides'], ['deal_verdict', 'Verdicts'], ['call_action', 'Actions']];
      const match = (x, c) => c === 'all' || x.entry_type === c || (c === 'call_override' && x.entry_type === 'forecast_rationale');
      const fLed = m.led.filter(x => match(x, fMap[lFlt]?.[0] || 'all')), sh = exp.ledall || fLed.length <= 10 ? fLed : fLed.slice(0, 10);
      const wkRows = m.tap.filter(r => r.panel_section === 'weekly_stability'), bm = m.tap.find(r => r.panel_section === 'overall_benchmark');
      const bmFacts = bm ? ok([
        bm.human_mape_pct != null && ['Human MAPE ', fmtPct1(num(bm.human_mape_pct)), '', K_GD],
        bm.model_mape_pct != null && ['Model MAPE ', fmtPct1(num(bm.model_mape_pct))],
        bm.human_bias_pct != null && ['Human bias ', fmtDelta(num(bm.human_bias_pct))],
        bm.commit_hit_rate_pct != null && [`${lvls()[0]} hit `, fmtPct(num(bm.commit_hit_rate_pct))],
      ]) : [];
      const tabs = fMap.map(([c, lb]) => `${lb} (${m.led.filter(x => match(x, c)).length})`);
      const ownerOpts = [['', 'Owner (optional)'], ...m.ns.filter(x => x.em).map(x => [x.em, `${pName(x)} (${x.em.split('@')[0]})`])];
      return pg('Call ledger & accuracy', `${pl(m.led.length, 'decision')} this cycle${m.acc.n ? ` · ${pl(m.acc.n, 'checkpoint')}` : ''}.`,
        m.led.length > 4 && D('roll-filter', rTab('Filter decisions', tabs, tabs[lFlt], 'lflt')),
        sh.length ? L(...sh.map(it => {
          const et = str(it.entry_type), tLbl = LED_LBL[et] || cap(un(et)), isAct = et === 'call_action', isDone = isAct && lo(it.status) === K_DN;
          const tCls = isAct ? (isDone ? K_GD : 'warn') : (et === 'deal_verdict' ? K_GD : (et === 'call_override' ? K_MD : ''));
          const dealN = it.hubspot_id ? ((m.ds.find(d => d.id === it.hubspot_id) || m.mlDs.find(d => d.id === it.hubspot_id))?.t || '') : '';
          const meta = ok([it.display_name, dealN, isAct && it.owner_email ? it.owner_email.split('@')[0] : '', isAct && it.due_date ? `Due ${fmtClose(it.due_date)}` : '']).join(' · ');
          const aid = str(it.action_id), canTog = isAct && aid && canSubmit() && (canOrgW() || str(it.node_key) === m.ak);
          const right = canTog
            ? btn(`act_tog:${str(it.node_key)}:${aid}:${isDone ? 'open' : K_DN}`, cx('act-chk', isDone ? K_DON : ''), dis(), isDone ? ic(K_CK) : null, isDone ? 'Done' : 'Mark done')
            : (it.amount != null ? V($s(it.amount), num(it.amount) < 0 ? K_BD : K_GD)
              : (it.due_date ? S('tag warn', `Due ${fmtClose(it.due_date)}`) : S(K_TGD, cap(un(it.category || it.status)))));
          return D(cx('row led-row', isDone ? K_DON : ''), S(cx(K_TGD, tCls), tLbl), GR(B(str(it.detail || tLbl)), E(meta)), right);
        })) : nt('No call decisions yet.'),
        moreB(fLed.length > 10 && !exp.ledall, 'ledall', fLed.length),
        canSubmit() && m.an && D('act-add-row',
          inp('act_text', newAct.text, 'Add action…', 240, 'Follow-up action'),
          sel('act_owner', ownerOpts, newAct.owner, 'Action owner'),
          inp('act_due', newAct.due, 'YYYY-MM-DD', 10, 'Due date'),
          okB('act_add', busy ? 'Adding…' : 'Add', 'plus')),
        errP(),
        wkRows.length && sec('Weekly call stability', L(...wkRows.map(w => dgR(
          str(w.cycle_label), `${cap(str(w.cycle_status))}${w.commit_amount != null ? ` · ${lvls()[0]} ${$(w.commit_amount)}` : ''}`,
          w.human_call != null ? $(w.human_call) : DH, w.wow_delta != null ? `${$s(w.wow_delta)} WoW` : 'Baseline',
          sgnC(num(w.wow_delta), K_BD, ''),
        )))),
        bmFacts.length && sec('Trailing accuracy', fFacts(bmFacts)),
        ft(nxt(K_ACC, 'Full accuracy ledger')));
    },
    lock() {
      const n = m.an, wk = m.wk ? `week ${m.wk}` : 'this cycle', ov = m.ov, fb = ov.reduce((a, x) => a + (x.ru ? 0 : x.w), 0), fws = k => ov.slice(0, k).map(x => sNm(x));
      const who = ov.length > 3 ? `${ov.length} calls overdue (${fws(2).join(', ')} +${ov.length - 2} more).`
        : `${fws(3).join(' and ')} ${ov.length === 1 ? 'is' : 'are'} overdue.`;
      const pre = n ? ok([...lvls().map((l, i) => [`${l} `, $(n.cs[i])]), ['Submitted ', `${m.ct.sub}/${m.ct.tot}`], abs(n.od) >= 1 && ['Judgment ', $s(n.od)]]) : [];
      const cBox = confirmBox(K_LK);
      return pg(`Lock ${wk} at ${$(n?.ml ?? 0)}?`, ov.length ? `${who} Uses ${$(fb || ov[0].w)} fallback.` : 'All calls in. Freezes this snapshot.',
        fFacts(pre), nt(`Freezes roll-up and fallbacks. ${OWN_R}`), cBox, errP(),
        !cBox && A(act(K_BK, 'Keep open', '', '', dis()), okB('seal', busy ? 'Locking…' : 'Lock snapshot', K_LK)));
    },
    recap() {
      const n = m.an, [dA, dW] = n ? $v(n.ml, n.p50) : ['', ''];
      return D('confirmed', seal(true), H2(`${m.wk ? `Week ${m.wk}` : (m.cl || 'Cycle')} is locked`),
        P(`${m.due ? m.due.split('·')[0].trim() + ' · ' : ''}${m.pr}`),
        bp('rcpt-wrap', 'rcpt',
          rcR(lvls().join(' / '), B(n ? n.cs.map($).join(' / ') : DH)),
          rcR(`Won${n && n.q > 0 ? ` · ${round((n.w / n.q) * 100)}% of quota` : ''}`, V($(n?.w ?? 0), K_GD)),
          D('rcpt-note', `Finished ${dA} ${dW}. ${OWN_R}`)),
        ft(okB(K_HM, 'View snapshot', K_LK)));
    },
    setup_team() {
      if (m.demo) {
        return D0(
          hd('Team roster', `${m.ns.length} people · ${new Set(m.ns.map(n => n.lv)).size} layers`, openG && sAct('goals', 'Goals', K_SL)),
          D('demo-banner', 'Read-only demo roster · Connect HubSpot to customize.'),
          D(K_RNW, ...m.ns.map(n => {
            const [pn, seg] = spN(n, n.rl);
            return D(cx(`roster-row row level${n.lv}`, n.ru ? 'is-rollup' : ''),
              S('who', createAvatar(document, pn, { dot: avDot(n) }), S('who-txt', B(pn), seg && S('who-role', seg))),
              S('roster-meta', n.ru ? pl(n.ct, 'report') : (n.q > 0 ? $(n.q) : n.rl)));
          })),
          A(sAct(K_BK, 'Back', K_BK, K_LF), openG && okB('goals', 'View goals', K_SL)));
      }
      if (!sd) initSd();
      const [els, tot, cntT, capR] = sdRows(sd), un = unmap(sd), uV = exp.sunmapall || un.length <= 6 ? un : un.slice(0, 6);
      const cBox = confirmBox('configure');
      return D0(hd('Your forecast team', 'Edit layers, segments, or archive reps.', openG && sAct('goals', 'Goals', K_SL)),
        rTab('Team shape', PRESETS, PRESETS[sd.pre], 'spreset'),
        D(`tool-row ${K_TRB}`, sAct('saddmgr', 'Add leader', 'plus'), sAct('ask_org', 'Paste org chart in Claude', 'up')),
        un.length && SEC(K_BL,
          BW(S(K_FRM, `New in HubSpot (${un.length})`), un.length > 1 && sAct('saddall', `Add all (${un.length})`, 'plus')),
          L(...uV.map((r, i) => R(GR(B(sdn(r)), E(`${r.email}${r.open_deal_count ? ` · ${r.open_deal_count} open` : ''}`)), sAct(`saddrep:${i}`, 'Add', 'plus')))),
          moreB(un.length > 6 && !exp.sunmapall, 'sunmapall', un.length)),
        tot > 10 && D('search-bar', inp('sflt', sQ, 'Filter team…', 60, 'Filter team'), S(`${K_MT} setup-count`, cntT)),
        D('setup-cols', ...'|Level|Name|Segment|Reports to|'.split('|').map(x => S0(x))),
        D('rows setup-rows', ...els), D('setup-more', moreB(capR, 'sallnodes', tot)),
        cBox, errP(), !cBox && A(cancelB(), okB('save_setup', busy ? K_SV : 'Save team')));
    },
    setup_schedule() {
      if (!sd) initSd();
      const b = sdLayers(sd);
      const rs = [...b.keys()].sort((x, y) => y - x).map(d => {
        const g = b.get(d), lb = g.length > 1 && !g[0].rl.endsWith('s') ? `${g[0].rl}s` : g[0].rl, c = sdCur(d);
        sd.sm.set(d, c);
        return D('sched-row', D0(B(lb), E(d ? pl(g.length, 'person', 'people') : 'Final call')),
          sel(`swd:${d}`, WDAYS.map((w, i) => [i, w]), c.wd, `${lb} day`), sel(`stm:${d}`, TIMES, c.tm, `${lb} time`));
      });
      const cKey = sd.clb.join('|'), cOpts = CLB_PRE.map(p => [p.join('|'), p.join(' / ')]);
      if (!cOpts.some(([v]) => v === cKey)) cOpts.push([cKey, sd.clb.join(' / ')]);
      const tzOpts = TZS.some(([v]) => v === sd.tz) ? TZS : [...TZS, [sd.tz, sd.tz]];
      const cBox = confirmBox('configure');
      const cadOpts = (m.isMo ? ['weekly', 'biweekly'] : ['weekly', 'biweekly', 'monthly']).map(x => [x, cap(x)]);
      if (m.isMo && sd.cad === 'monthly') sd.cad = 'weekly';
      return pg('Submission schedule', 'Set day and local time per layer.',
        D('sched-row', S(K_MU, 'Cadence & TZ'), sel('scad', cadOpts, sd.cad, 'Cadence'), sel('stz', tzOpts, sd.tz, 'Timezone')),
        D('sched-row sched-lbl', S(K_MU, 'Labels'), sel('sclb', cOpts, cKey, 'Forecast category labels')),
        D(K_RNW, ...rs), cBox, errP(),
        !cBox && A(cancelB(), okB('save_setup', busy ? K_SV : 'Save schedule')));
    },
    notes() {
      const all = m.ins, ts = ['all', ...new Set(all.map(tagOf))];
      if (!ts.includes(nFlt)) nFlt = 'all';
      const vis = nFlt === 'all' ? all : all.filter(x => tagOf(x) === nFlt), sh = exp.nall || vis.length <= 8 ? vis : vis.slice(0, 8);
      return pg(LBL_FN, all.length ? `${all.length} surfaced this cycle.` : 'None recorded this cycle.',
        ts.length > 2 && rTab('Filter notes', ts.map(cap), cap(nFlt), 'nflt'),
        sh.length ? L(...sh.map(it => {
          const dn = it.deal_hubspot_id ? (m.ds.find(d => d.id === it.deal_hubspot_id)?.t || '') : '';
          return R(GR(B(it.note), E(`${it.display_name} · ${it.layer_label}${dn ? ` · ${dn}` : ''}`)), S(K_TGD, cap(tagOf(it))));
        })) : nt('Add market or deal notes when submitting.'),
        moreB(vis.length > 8 && !exp.nall, 'nall', vis.length),
        A(all.length && sAct('ask_notes', 'Synthesize in Claude', 'up', K_LF), canEd() && m.an && nxt(edG(m.ak), 'Add note')));
    },
    thread() {
      return pg('Weekly Claude thread', 'Reminders reopen this thread.',
        inp('thread_url', thInp, 'https://claude.ai/chat/…', 200, 'Claude thread URL'),
        nt('Paste claude.ai/chat/ or /project/, or clear.'), errP(), A(cancelB(), okB('save_thread', busy ? K_SV : 'Save link')));
    },
    ask() { const t = h('textarea', 'line-input', { name: 'prompt', ...al('Question for Claude') }); t.value = comp; return pg('Continue in Claude', 'Review before handing off.', t, A(cancelB(), okB('handoff', 'Hand off to Claude'))); },
    handed: () => pg('Sent to Claude', '', nt(comp), A(act(K_HM, LBL_BF, K_BK))),
    discard: () => pg('Discard changes?', 'Saved call stays.', A(act('stay', 'Keep editing'), act('discarded', 'Discard', '', K_BD))),
  };

  const paint = (f = false) => {
    if (dead) return;
    activeClr = null; capFit = null; capClr = null;
    dismissMlMenu();
    const body = (SCR[scr] || SCR.home)();
    rc(stage, D(cx('panel', NARROW_SCR.test(scr) ? 'panel--narrow' : ''), busy && /^(?:flows|scenario|period_pick)$/.test(scr) && D('load-bar'), mast(), isHome() ? body : D('contents', body)));
    capFit?.();
    if (f && canFocus()) {
      const e = (typeof f === 'string' && [...stage.querySelectorAll('button, [role="button"][data-go]')].find(b => b.dataset.go === f)) || qs('h2') || qs('button');
      if (e) { if (e.tagName === 'H2') e.tabIndex = -1; fc0(e); }
    }
    rCtx();
  };

  const reset = (tm = null) => { const hS = tm === true || (tm !== false && !m.an) ? K_MD : K_HM; stack = []; inM = hS === K_MD; sc = 0; scr = hS; mKey = m.ak; rScp = null; rFlt = 0; rExp = {}; dirty = false; pendC = null; sd = null; mr = null; custOpen = false; tracePop = null; clr(); };
  const pop = () => { const p = stack.pop(); pendC = null; tracePop = null; if (!p) return reset(); [scr, mKey, inM, sc, rScp, rFlt, lTrig] = p; clr(); };

  const sync = async (force = false, scenario, nextParams = null, keyTag = '', reloadEd = false) => {
    if (!refP) return;
    const hasS = scenario !== undefined, hasP = nextParams !== null, vis = hasS || hasP || reloadEd, silent = !force && !vis;
    if (silent && sy.b) return;
    if (force || hasS) sy.pc.clear();
    if (vis) { if (busy) return; busy = true; loadKey = keyTag || scenario || ''; clr(); paint(); }
    const effP = hasP ? nextParams : (m.pr && sy.sp && m.pr !== sy.sp ? { period: m.pr, cycle_key: null } : null);
    const seq = ++sy.q;
    sy.b = 1;
    try {
      const np = await refP({ force, silent, ...(hasS ? { scenario } : {}), ...(effP ? { params: effP } : {}) });
      if (seq === sy.q) sy.b = 0;
      if (vis) { busy = false; loadKey = ''; }
      if (np && !dead && seq === sy.q) {
        sy.at = Date.now();
        m = bM(np);
        sy.sp = m.pr;
        putP(np);
        if (hasS || hasP) {
          if (scr === 'period_pick' && hasP) { sy.tw = null; clr(); }
          else reset(inM);
        }
        else if (scr === K_ED && eKey && (force || reloadEd || !dirty)) startEd(eKey, true);
        paint(vis);
      } else if (vis && !dead) paint();
    } catch (e) {
      if (seq === sy.q) sy.b = 0;
      if (vis && !dead) { busy = false; loadKey = ''; err = errDetail(e, hasP ? 'Could not switch period.' : (hasS ? 'Could not switch scenario.' : 'Could not refresh forecast.')); paint(); }
    }
  };

  const write = async (action, payload, fb, tok = null) => {
    clr();
    if (!callT) return { ok: true };
    busy = true; paint();
    try {
      const args = { action, program: m.sl, payload, ...(tok ? { confirmation_token: tok } : {}) };
      const r = extractToolJson(await callT({ name: 'manage_forecast', arguments: args }), fb);
      busy = false; sy.pc.clear();
      return r || { ok: true };
    } catch (e) {
      busy = false; err = errDetail(e, fb);
      if (/version conflict|expected version/i.test(err)) {
        const vm = /(?:current(?:\s+version)?(?:\s+is)?|version\s+is)\s+(\d+)/i.exec(err), mm = /most_likely=([0-9]+(?:\.[0-9]+)?)/i.exec(err);
        sy.c = { ver: vm ? +vm[1] : null, ml: mm ? +mm[1] : null };
      }
      paint(!!sy.c); return false;
    }
  };

  const isConfReq = r => !!(r && typeof r === 'object' && r.status === 'confirmation_required' && isStr(r.confirmation_token));

  const writeConfirm = async (act0, pl, fb, lbl, ic0, defSum, done) => {
    pendC = null;
    const res = await write(act0, pl, fb);
    if (!res) return;
    if (isConfReq(res)) {
      pendC = { act: act0, pl, tok: res.confirmation_token, sum: str(res.summary, defSum), lbl, ic: ic0, fb, done };
      return paint(true);
    }
    done(res);
  };

  const writeEdit = async (args, fb) => {
    clr();
    if (!callT) return { raw: null, data: { ok: true } };
    busy = true; paint();
    try {
      const raw = await callT({ name: 'apply_package_edit', arguments: args });
      const data = extractToolJson(raw, fb);
      busy = false; sy.pc.clear();
      return { raw, data: data || { ok: true } };
    } catch (e) {
      busy = false; err = errDetail(e, fb); paint(); return false;
    }
  };

  const subModelRules = async () => {
    if (busy || !m.isOwner || !mr) return;
    const { patch, error } = mrBuildPatch(mrSnap(m.cfg), mr);
    if (error) { err = error; return paint(); }
    if (!patch) return;
    const args = { package: m.pkg, ops: [{ op: 'set_config', config: patch }], publish: true };
    pendC = null;
    const out = await writeEdit(args, 'Could not save model settings.');
    if (!out) return;
    const finish = async ({ raw, data }) => {
      if (patch.forecast_period) { sy.pc.clear(); sy.sp = ''; }
      const np = raw && applyEdM ? await applyEdM(raw) : null;
      if (np && !dead) { sy.at = Date.now(); m = bM(np); sy.sp = m.pr; putP(np); }
      else if (data?.package) { m.cfg = { ...m.cfg, ...patch }; }
      mr = mrSnap(m.cfg);
      notice = data?.auto_forked && isStr(data.package)
        ? `Saved to ${data.package}${isStr(data.version) ? `@${data.version}` : ''}.`
        : 'Model settings saved.';
      paint(true);
      if (!np && refP) void sync(true, undefined, patch.forecast_period ? { period: null, cycle_key: null } : null);
    };
    if (isConfReq(out.data)) {
      pendC = { act: K_MRU, tool: 'apply_package_edit', pl: args, tok: out.data.confirmation_token, sum: str(out.data.summary, `Publish updated model settings for '${m.pkg}'.`), lbl: 'Confirm & save', ic: K_CK, fb: 'Could not save model settings.', done: finish };
      return paint(true);
    }
    await finish(out);
  };

  const runConfirmed = async () => {
    if (busy || !pendC) return;
    const pc = pendC;
    if (pc.tool === 'apply_package_edit') {
      const out = await writeEdit({ ...pc.pl, confirmation_token: pc.tok }, pc.fb);
      if (!out) return;
      if (isConfReq(out.data)) { pendC = { ...pc, tok: out.data.confirmation_token, sum: str(out.data.summary, pc.sum) }; return paint(true); }
      pendC = null;
      await pc.done(out);
      return;
    }
    const res = await write(pc.act, pc.pl, pc.fb, pc.tok);
    if (!res) return;
    if (isConfReq(res)) {
      pendC = { ...pc, tok: res.confirmation_token, sum: str(res.summary, pc.sum) };
      return paint(true);
    }
    pendC = null;
    pc.done(res);
  };

  const sendNudge = async bulk => {
    const [, t] = nRec();
    if (busy || !t) return;
    nMsg = ''; nOk = true;
    if (!callT) return cpDraft(nDraft(t)[7], true);
    const pl = { ...(bulk ? { mode: 'all_overdue', include_stale: true } : { target_node_keys: [t.k] }), channel: 'email', dry_run: false, ...cyc() };
    const res = await writeConfirm(K_ND, pl, 'Nudge failed.', 'Confirm & send', K_SD, 'Send reminder email(s).', res => {
      if (res.delivery_mode === 'copy_fallback') { nOk = false; nMsg = res.message || 'Email off — draft copied.'; return cpDraft(nDraft(t)[7], true); }
      nOk = res.status === 'sent' || num(res.sent_count) > 0;
      nMsg = str(res.message) || (nOk ? 'Reminder sent.' : 'No overdue recipients.');
      paint(true);
    });
    return res;
  };

  const subLock = async () => {
    if (busy || m.lk) return;
    await writeConfirm(K_LK, cyc(), 'Lock failed.', 'Confirm & lock', K_LK, 'Lock cycle snapshot.', () => { m.lk = true; reset(); scr = K_RC; paint(true); void sync(); });
  };

  const toggleCallAction = async (nk, aid, nextSt) => {
    if (busy || !nk || !aid) return;
    const res = await write('submit', { node_key: nk, call_actions: [{ id: aid, status: nextSt }], ...cyc() }, 'Could not update action.');
    if (!res) return;
    for (const row of m.led) if (row.entry_type === 'call_action' && str(row.action_id) === aid) row.status = nextSt;
    paint();
    void sync();
  };

  const addCallAction = async () => {
    if (busy || !m.an) return;
    const addA = a => { const s = str(newAct[a]); return s; };
    const txt = addA('text');
    if (!txt) { err = 'Enter action text.'; return paint(); }
    const due = addA('due');
    if (due && !/^\d{4}-\d{2}-\d{2}$/.test(due)) { err = 'Use YYYY-MM-DD.'; return paint(); }
    if (!await write('submit', { node_key: m.an.k, call_actions: [{ action: txt, status: 'open', ...(newAct.owner ? { owner_email: newAct.owner } : {}), ...(due ? { due_date: due } : {}) }], ...cyc() }, 'Add failed.')) return;
    newAct = { text: '', owner: '', due: '' };
    paint(); void sync();
  };

  const subEdit = async (forceVer = null) => {
    if (busy) return;
    const n = by(eKey);
    if (!n) return;
    const own = n.k === m.ak, vO = !own && !n.ru, ed = edOf(n), cd = curD();
    const fail = (mg, s) => { err = mg; const e = qs('#fo-fc-err'); if (e) tx(e, mg); qs(s)?.focus?.(); };
    let c, ml, bc;
    if (!vO) {
      const rw = [0, 1, 2].map(i => str(dr[`n${i}`])), b = rw.findIndex(v => !/^\d+(\.\d{1,3})?$/.test(v));
      if (b !== -1) return fail('Enter >= 0 ($K).', `[name="n${b}"]`);
      [c, ml, bc] = rw.map(v => v * 1000);
      if (c > ml || ml > bc) return fail(`${lvls()[1]} must sit between ${lvls()[0]} and ${lvls()[2]}.`, '[name="n1"]');
    }
    const oV = [], sv = [];
    if (vO) {
      const df = ed.filter(d => vds[d.id]?.dirty && vds[d.id]?.v);
      const chD = ed.length === 1 ? (vds[ed[0].id]?.v ? [ed[0]] : []) : (df.length ? df : (cd && vds[cd.id]?.v ? [cd] : []));
      const needV = ed.find(d => str(vds[d.id]?.why) && !vds[d.id]?.v) || (ed.length && !chD.length ? (cd || ed[0]) : null);
      if (needV) { const ni = ed.indexOf(needV); if (ni !== -1 && ni !== dIdx) { dIdx = ni; paint(); } return fail(`Pick a verdict for ${needV.t}.`, '[role="radio"]'); }
      chD.forEach(d => { const v = vds[d.id], w = str(v.why); oV.push({ hubspot_id: d.id, category: lo(v.v).replace(' ', '_'), ...(w ? { note: w } : {}) }); sv.push({ t: d.t, v: v.v, w }); });
    }
    const res = await write('submit', {
      node_key: n.k, submission_kind: own ? 'submission' : 'assessment', expected_version: forceVer != null ? forceVer : (sy.ev ?? n.ver), ...cyc(),
      ...(!vO ? { commit_amount: c, most_likely_amount: ml, best_case_amount: bc } : {}),
      ...(dr.note ? { rationale: str(dr.note) } : {}), ...(oV.length ? { deal_verdicts: oV } : {}),
    }, 'Save failed.');
    if (!res) return;
    const nv = numOpt(res.version ?? res.submission_version);
    if (nv != null) n.ver = max(0, round(nv));
    sy.ev = n.ver;
    if (!vO) { n.cs = [c, ml, bc]; n.ml = ml; n.sub = true; n.fb = false; n.nt = str(dr.note); }
    const vs = {};
    for (const k in vds) vs[k] = { ...vds[k] };
    lastSv = n.k;
    saved[n.k] = { ...dr, ver: n.ver, vs, sv, v: sv.length > 1 ? `${sv.length} verdicts` : (sv[0]?.v || '') };
    dirty = false; stack = []; scr = K_SV2; sy.b = 0; sy.q++; paint(true);
    void sync();
  };

  const subSetup = async () => {
    if (busy || !sd) return;
    const isTeam = scr === K_ST;
    const b = sdLayers(sd), ls = [...b.keys()].sort((x, y) => x - y).map(d => {
      const c = sdCur(d);
      return { layer_depth: d, layer_label: b.get(d)[0].rl, due_weekday: c.wd, due_time_local: c.tm };
    }), d0 = ls[0] || { due_weekday: sd.fW, due_time_local: sd.fT };
    const pl = {
      title: sd.ti, cadence: sd.cad, final_due_weekday: d0.due_weekday, final_due_time_local: d0.due_time_local, timezone: sd.tz, category_labels: sd.clb, layer_schedules: ls,
      nodes: sd.ns.map(n => { const nm = str(n.nm || n.l || n.k), sg = str(n.sg), rl = str(n.rl || 'AE'); return { node_key: n.k, parent_key: n.p || null, node_type: n.ru ? 'rollup' : 'rep', display_name: sg && lo(sg) !== lo(rl) ? `${nm} · ${sg}` : nm, layer_label: rl, ...(n.em ? { owner_email: n.em } : {}), is_active: true }; }),
    };
    const done = () => { sd = null; notice = isTeam ? 'Team saved.' : 'Schedule saved.'; reset(); paint(true); void sync(true); };
    await writeConfirm('configure', pl, 'Setup failed.', 'Confirm & save', K_CK, isTeam ? 'Save team.' : 'Save schedule.', done);
  };

  const subThread = async () => {
    if (busy) return;
    const v = thInp.trim();
    if (v && !/^https:\/\/claude\.ai\/(?:chat|project)\/[A-Za-z0-9_-]{8,128}(?:[/?#].*)?$/.test(v)) { err = 'Use a https://claude.ai/chat/ or /project/ link.'; return paint(); }
    if (!await write('link_thread', { node_key: m.ak, claude_thread_url: v || null }, 'Save failed.')) return;
    m.th = v || null; notice = v ? 'Claude thread linked.' : 'Claude thread cleared.'; reset(); paint(true);
    void sync();
  };

  const cpDraft = (txt, f) => {
    Promise.resolve(copyTextToClipboard(document, txt)).finally(() => { if (!dead) { copied = true; paint(f); } });
  };

  const openFlow = async (slug, title) => {
    if (slug === m.engine) { reset(); return paint(true); }
    if (!selPkg) {
      if (sendM) { comp = `Open ForkOps ${title || slug}.`; sendM(comp); stack = []; scr = 'handed'; paint(true); }
      return;
    }
    if (busy) return;
    busy = true; loadKey = slug; loadLbl = title || slug; clr(); paint();
    try {
      await selPkg({ name: slug, title: title || slug });
      if (!dead) { busy = false; loadKey = loadLbl = ''; paint(); }
    } catch (e) {
      if (!dead) { busy = false; loadKey = loadLbl = ''; err = errDetail(e, `Could not open ${title || slug}.`); paint(); }
    }
  }

  const go = (key, f = true) => {
    lTrig = '';
    const ix = key.indexOf(':'), a = ix === -1 ? key : key.slice(0, ix), g = ix === -1 ? '' : key.slice(ix + 1);
    if (a === 'cancel_confirm') { pendC = null; return paint(true); }
    if (a === 'confirm_write') { runConfirmed(); return; }
    if (m.lk && /^(?:save|edit|nudge|seal|lock|act_add|act_tog)$/.test(a)) return;
    if (!canSubmit() && /^(?:save|edit|thread|save_thread|act_add|act_tog)$/.test(a)) return;
    if (!canNudge() && /^(?:nudge|send_nudge|send_all_nudge)$/.test(a)) return;
    if (!canOrgW() && /^(?:seal|lock|setup_schedule|save_setup|saddmgr|saddrep|saddall|srm)$/.test(a)) return;
    if (a === K_ST && !canTeam()) return;
    if (/^(?:nall|oddsall|sunmapall|sallnodes|accall|ledall|wonall)$/.test(a)) { exp[a] = 1; return paint(); }
    const pm = /^(vote|rflt|rsort|lflt|nflt|spreset|channel|target)(\d+)$/.exec(a);
    if (pm) {
      const k = pm[1], i = +pm[2];
      if (k === 'vote') { const d = curD(); if (d) vds[d.id] = { ...(vds[d.id] || { why: '' }), v: VERDICTS[i] || '', dirty: true }; dirty = true; err = ''; }
      else if (k === 'rflt') rFlt = i;
      else if (k === 'rsort') rSort = i;
      else if (k === 'lflt') { lFlt = i; exp.ledall = 0; }
      else if (k === 'nflt') { nFlt = ['all', ...new Set(m.ins.map(tagOf))][i] || 'all'; exp.nall = 0; }
      else if (k === 'spreset') { initSd(i); pendC = null; }
      else if (k === 'channel') { ch = i; copied = false; nMsg = ''; pendC = null; }
      else { const r = recs()[i]; if (r) nKey = r.k; copied = false; nMsg = ''; pendC = null; }
      return paint(key);
    }
      const toAsk = txt => { comp = txt; push(key); scr = 'ask'; return paint(true); };
      const actMap = {
        open_url: () => { const u = safeHubSpotUrl(g); if (u) openL?.(u); },
        save: () => subEdit(),
        save_force: async () => {
          if (busy) return;
          let v = sy.c?.ver;
          if (v == null && refP) {
            busy = true; paint();
            try { const np = await refP({ force: false, silent: true }); if (np && !dead) { sy.at = Date.now(); m = bM(np); v = by(eKey)?.ver ?? null; } } catch {}
            busy = false;
          }
          await subEdit(v);
        },
        save_setup: subSetup, save_thread: subThread, act_add: addCallAction, seal: subLock,
        refresh: () => sync(true), load_latest: () => sync(false, undefined, null, '', true), scn: () => sync(false, g),
        pick_p: () => {
          if (g === m.pr) return;
          const hit = sy.pc.get(`${m.actS || ''}|${g}`);
          if (hit && Date.now() - hit.at < 60_000) { sy.q++; sy.b = 0; sy.tw = null; clr(); m = bM(hit.p); return paint(); }
          sync(false, undefined, { period: g, cycle_key: null }, `p:${g}`);
        },
        tj_t: () => { sy.tt = +g; paint(); }, tj_q: () => { sy.tq = sy.tq ? 0 : 1; paint(); }, tj_m: () => { sy.tm = sy.tm ? 0 : 1; paint(); },
        cust_tog: () => { custOpen = !custOpen; paint(f ? 'cust_tog' : false); },
        tr_close: () => { dismissTrace(true); },
        ask_bt: () => { if (isStr(m.cust.bt?.suggested_prompt)) toAsk(m.cust.bt.suggested_prompt); },
        ask_rule: () => toAsk(m.cust.on
          ? `Show our active rules and SQL slots in ${m.pkg}, and help me adjust or add a rule.`
          : `Add a custom rule to ${m.pkg} (e.g. boost partner deals >= $25k by 1.5x on win_probability, or downgrade Commit deals before Negotiation to Best Case).`),
        mr_reset: () => { if (!m.isOwner) return; mr = mrSnap(MR_DEF); pendC = null; notice = ''; err = ''; paint(true); },
        mr_save: () => { void subModelRules(); },
        mrtog: () => {
          if (!m.isOwner || !mr) return;
          const [k, v] = g.split(':');
          if (!(k in MR_DEF)) return;
          mr[k] = k === 'forecast_period' ? (v === 'monthly' ? 'monthly' : 'quarterly') : (typeof MR_DEF[k] === 'boolean' ? v === '1' : +v);
          pendC = null; notice = ''; clrErr(); paint(key);
        },
        flow: () => { const f0 = SUITE_FLOWS.find(x => x[0] === g); openFlow(g, f0 ? f0[1] : g); },
        all_pkgs: () => openLib?.(), manage: () => openM?.(), customize: () => openE?.(),
        goals: () => openG?.({ period: m.pr || undefined, pipelineId: m.pid, metric: 'closed_won', packageName: m.engine, returnFocusEl: qs('[data-go="goals"]') || undefined }),
        match_sum: () => qs('.cap-card')?._match?.(),
        send_nudge: () => sendNudge(false), send_all_nudge: () => sendNudge(true),
        act_tog: () => toggleCallAction(...g.split(':')),
        copy_nudge: () => { const [, t] = nRec(); if (t) cpDraft(nDraft(t)[7], f); },
      };
      if (actMap[a]) { actMap[a](); return; }
      switch (a) {
        case 'dsort': {
          const [dk, col] = g.split(':'), st = df[dk];
          if (!st || !col) return;
          if (st.by === col) st.dir = -st.dir;
          else { st.by = col; st.dir = dk === K_OD && col === 'iso' ? 1 : -1; }
          exp[dk === K_OD ? 'oddsall' : 'wonall'] = 0;
          return paint(key);
        }
        case 'dclear': {
          const st = df[g];
          if (!st) return;
          st.q = ''; st.rep = '';
          exp[g === K_OD ? 'oddsall' : 'wonall'] = 0;
          return paint(f);
        }
        case 'odds_rep': push(key); df.odds.rep = g; df.odds.q = ''; exp.oddsall = 0; scr = K_OD; return paint(f);
        case 'dprev': case 'dnext': dIdx = max(0, min(edOf(edN()).length - 1, dIdx + (a === 'dnext' ? 1 : -1))); return paint();
        case 'roll_root': rScp = null; return paint(f);
        case 'tw': sy.tw = sy.tw === g ? null : g; return paint(key);
        case 'rtog': rExp[g] = !rExp[g]; return paint(key);
        case 'subroll': push(key); rScp = g || null; scr = K_RL; return paint(f);
        case 'saddmgr': if (sd) { let i = sd.ns.length + 1; while (sd.ns.some(n => n.k === `leader_${i}`)) i++; sd.ns.push(mkN(`leader_${i}`, sd.ns.find(n => !n.p)?.k || null, true, 'New Manager', 'Manager')); pendC = null; paint(); } return;
        case 'saddrep': case 'saddall': if (sd) { const un0 = unmap(sd), [dp] = dDepths(sd.ns), p = sd.ns.filter(n => n.ru).sort((x, y) => dp.get(y.k) - dp.get(x.k))[0]?.k || null; (a === 'saddall' ? un0 : (un0[+g] ? [un0[+g]] : [])).forEach(r => sd.ns.push(mkN(r.email, p, false, sdn(r), 'AE', r.email))); pendC = null; paint(); } return;
        case 'srm': if (sd) { const tg = sd.ns.find(n => n.k === g); if (tg) sd.ns = sd.ns.filter(n => n.k !== g).map(n => (n.p === g ? { ...n, p: tg.p } : n)); pendC = null; paint(); } return;
        case 'ask_deal': { const d = m.ds.find(x => x.id === g) || m.mlDs.find(x => x.id === g) || activeDeals()[0]; return d && toAsk(`Inspect “${d.t}” (${$(d.a)}, ${d.sg}, ${d.od}, close ${d.cl}, ${d.p}).${d.rsn ? ` Signal: ${d.rsn}` : ''} What moves this to close?`); }
        case 'ask_won': { const d = m.won.find(x => x.id === g) || m.won[0]; return d && toAsk(`Review won deal “${d.t}” (${$(d.a)}, ${d.cl}, ${d.p}). What win patterns stand out?`); }
        case 'ask_traj': return toAsk(`Analyze our ${m.pr} week-by-week trajectory (bookings, coverage, forecast, model P50) and compare against same time last ${pN()}.`);
        case 'ask_notes': case 'ask_org': return toAsk(a === 'ask_notes' ? `Synthesize ${m.ins.length} field notes for ${m.mL}.` : `Configure ${m.sl} via manage_forecast(action='configure') from the org chart I paste next.`);
      case 'cancel': case 'discarded': dirty = false; err = ''; pop(); return paint(a === 'cancel' ? (f ? (lTrig || true) : false) : true);
      case 'stay': scr = K_ED; return paint(true);
      case K_BK: case K_HM:
        if (scr === 'discard' || (dirty && scr === K_ED)) { scr = scr === 'discard' ? K_ED : 'discard'; return paint(true); }
        return a === K_BK ? (pop(), paint(f ? (lTrig || true) : false)) : (reset(!m.an), paint(f));
      case 'weekly': reset(false); return paint(f);
      case K_MD:
        if (scr === K_MD) return;
        push(key); exp = {}; copied = false; nMsg = ''; pendC = null; inM = true; sc = 0; notice = ''; scr = K_MD; return paint(f);
      case 'ml_open_only': { const p = stack.pop(); sc = 3; scr = p ? p[0] : K_RG; clr(); return paint(f); }
      case 'case': {
        if (inM && scr === K_MD) { sc = +g || 0; return paint(f); }
        const mf = inM; reset(mf); sc = +g || 0; return paint(f);
      }
      case 'handoff': { const q = comp.trim(); if (!q) return void qs('textarea')?.focus?.(); sendM?.(q); stack = []; scr = 'handed'; return paint(true); }
    }
    push(key);
    exp = {}; copied = false; nMsg = ''; pendC = null; tracePop = null;
    if (a === K_DT) mKey = g || m.ak;
    else if (a === K_OD) { df.odds.rep = ''; df.odds.q = ''; }
    else if (a === K_WD) { df.won.rep = ''; df.won.q = ''; }
    else if (a === K_DD) dId = g || activeDeals()[0]?.id || '';
    else if (a === K_RL) rScp = null;
    else if (a === K_ND) {
      const cu = scr === K_DT ? by(mKey) : (scr === K_RL && rScp ? by(rScp)?.ks.find(k => k.k !== m.ak && (k.ov || k.st)) : null);
      if (cu && cu.k !== m.ak && (cu.ov || cu.st)) nKey = cu.k;
    }
    else if (a === 'ask') comp = m.ht;
    else if (a === K_ED) {
      startEd(g || m.top?.k || m.ak);
      if (refP && !m.demo && (actions.autoSync || Number.isFinite(sy.g)) && Date.now() - sy.at > 30_000) void sync(false);
    }
    else if (a === 'thread') { thInp = m.th || ''; err = ''; }
    else if (a === K_ST || a === K_SS) sd = null;
    else if (a === K_MRU) { mr = mrSnap(m.cfg); mrAdv = false; }
    notice = ''; scr = a; paint(f);
  }

  const onClick = e => {
    const tr = e.target?.closest?.('[data-trace]');
    if (tr && root.contains(tr)) {
      stp(e);
      const [id, st] = tr.dataset.trace.split(':');
      tracePop = tracePop?.id === id && tracePop?.step === st ? null : { id, step: st };
      paint();
      return;
    }
    const b = e.target?.closest?.('[data-go]');
    if (b && root.contains(b)) go(b.dataset.go, e.detail === 0);
  };
  const onInput = e => {
    const t = e.target;
    if (!t) return;
    const nm = t.name, val = t.value;
    if (t.inputMode === 'decimal') sp(t, '--digits', max(1, val.length));
    if (nm === 'prompt') return void (comp = val);
    if (nm === 'thread_url') return void ((thInp = val), (err = ''));
    if (nm?.startsWith('mr:') && mr && m.isOwner) {
      const k = nm.slice(3);
      if (k in MR_DEF) { mr[k] = k === 'exclude_deal_types' || k === 'movement_window_mode' ? val : (val === '' ? null : val); pendC = null; notice = ''; clrErr(); mrSyncSaveBar(); }
      return;
    }
    if (nm?.startsWith('act_')) return void ((newAct[nm.slice(4)] = val), clrErr());
    if (nm === 'ntarget') { if (val !== nKey) { nKey = val; copied = false; nMsg = ''; pendC = null; paint(); } return; }
    if (nm === 'sflt' && sd) {
      if (val === sQ) return;
      sQ = val;
      const [els, tot, cntT, capR] = sdRows(sd), ce = qs('.setup-count');
      rc(qs('.setup-rows'), ...els);
      if (ce) tx(ce, cntT);
      rc(qs('.setup-more'), ...(capR ? [moreB(true, 'sallnodes', tot)] : []));
      return;
    }
    if (nm && /^(?:dq|drep):/.test(nm)) {
      const [pk, dk] = nm.split(':'), st = df[dk];
      if (!st) return;
      const expK = dk === K_OD ? 'oddsall' : 'wonall';
      if (pk === 'drep') { if (val !== st.rep) { st.rep = val; exp[expK] = 0; paint(); } return; }
      if (val === st.q) return;
      st.q = val; exp[expK] = 0; tracePop = null;
      const items = dk === K_OD ? activeDeals() : m.won;
      const [rows, cnt, more] = dealParts(dk, items, d => dealRow(dk, d), dk === K_OD ? 12 : 15, expK, 'No deals in scope.');
      rc(qs('.deal-list-host'), ...rows);
      const ce = qs('.deal-count'); if (ce) tx(ce, cnt);
      rc(qs('.deal-more-host'), ...(more ? [more] : []));
      return;
    }
    if (sd && nm) {
      const [p, k] = nm.split(':'), mf = { sr: 'rl', sn: 'nm', ss: 'sg', sp: 'p' }[p];
      if (p === 'scad' || p === 'stz') return void ((sd[p === 'scad' ? 'cad' : 'tz'] = val), (pendC = null));
      if (p === 'sclb') return void ((sd.clb = val.split('|')), (pendC = null));
      if (mf) { const nd = sd.ns.find(x => x.k === k), nv = p === 'sp' ? (val || null) : val; if (nd && nd[mf] !== nv) { nd[mf] = nv; pendC = null; if (p === 'sn' || p === 'ss') nd.l = nd.sg ? `${nd.nm} · ${nd.sg}` : nd.nm; if (p === 'sp') paint(); } return; }
      if (p === 'swd' || p === 'stm') { const c = sdCur(+k); c[p === 'swd' ? 'wd' : 'tm'] = p === 'swd' ? +val : val; pendC = null; return void sd.sm.set(+k, c); }
    }
    if (nm === 'why') { const d = curD(); if (d) vds[d.id] = { ...(vds[d.id] || { v: '' }), why: val, dirty: true }; dirty = true; return clrErr(); }
    if (nm && !/^n[012]$/.test(nm)) {
      dirty = true; dr[nm] = val;
      clrErr();
    }
  };
  const onOutMl = e => {
    if (mlMenu && !mlMenu.b.parentElement?.contains(e.target)) dismissMlMenu();
    if (tracePop && !e.target?.closest?.(K_TRQ)) dismissTrace(false);
    if (capClr && !qs('.cap-card')?.contains(e.target)) capClr();
  };
  const onDocClick = e => { if (tracePop && !e.target?.closest?.(K_TRQ)) dismissTrace(false); };
  const onKey = e => {
    if (dead || root.closest?.('.fo-gd-split.is-open')) return;
    const k = e.key, tg = e.target;
    if (mlMenu) {
      if (k === 'Escape') { pd(e); return dismissMlMenu(true); }
      if (/^(?:ArrowUp|ArrowDown|Home|End)$/.test(k)) {
        pd(e);
        const bs = [...mlMenu.list.children];
        fc0(bs[k === 'Home' ? 0 : (k === 'End' ? bs.length - 1 : 1 - max(0, bs.indexOf(document.activeElement)))]);
      }
      return;
    }
    if ((k === 'Enter' || k === ' ') && tg?.matches?.('[role="button"][data-go]') && root.contains(tg)) { pd(e); return go(tg.dataset.go, true); }
    if (k === 'Escape') {
      if (tracePop) { pd(e); return dismissTrace(true); }
      if (activeClr) { pd(e); return activeClr(); }
      if (!isHome()) { pd(e); return go(K_BK, true); }
      return;
    }
    if (k === 'Enter' && tg?.tagName === 'INPUT' && root.contains(tg) && scr === K_ED) { pd(e); return go('save', true); }
    if (!k.startsWith('Arrow')) return;
    const g = tg?.closest?.('[role="radiogroup"], .options, .list, .rows');
    if (!g || !root.contains(g)) return;
    const bs = [...g.querySelectorAll('button:not(:disabled)')], i = bs.indexOf(tg);
    if (i === -1) return;
    pd(e);
    const nx = bs[(i + (/Right|Down/.test(k) ? 1 : bs.length - 1)) % bs.length];
    if (nx.getAttribute('role') === K_RAD) go(nx.dataset.go, true);
    else nx.focus?.();
  };

  const onVis = () => {
    if (!dead && refP && !m.demo && !busy && !dirty && scr !== K_ED && document.visibilityState === 'visible' && Date.now() - sy.at > 30_000) void sync(false);
  };
  const evs = op => {
    [['click', onClick], ['input', onInput], ['change', onInput]].forEach(([t, fn]) => root[`${op}EventListener`](t, fn));
    [[K_KDN, onKey], [K_PDN, onOutMl, true], [K_FIN, onOutMl, true], ['click', onDocClick], ['visibilitychange', onVis]].forEach(([t, fn, c]) => document[`${op}EventListener`](t, fn, c));
  };
  evs('add');

  let lastW = 0, ro = null;
  if (typeof view?.ResizeObserver === 'function') {
    ro = new view.ResizeObserver(() => { const w = gw(); if (w !== lastW) { lastW = w; if (scr === K_MD || scr === K_RG || scr === 'period_pick') paint(); } capFit?.(); });
    ro.observe(root);
  }
  document.fonts?.ready?.then?.(() => { if (!dead) capFit?.(); });

  const bCls = on => document.body?.classList?.toggle('is-forecast-surface', on);
  bCls(true);
  paint();
  if (refP && !m.demo && (Number.isFinite(sy.g) ? Date.now() - sy.g > 30_000 : !!(actions.autoSync && initialPayload?.freshness))) void sync(false);

  return {
    setView(v) { if (!dead) { stack = []; scr = viewScr(v); inM = scr === K_MD || scr === K_SG; custOpen = false; tracePop = null; clr(); paint(); } },
    canTeam: () => !dead && canTeam(),
    openTeam() { if (dead || !canTeam()) return false; go(K_ST, true); return true; },
    updatePayload(p) { if (!dead) { sy.at = Date.now(); sy.b = 0; sy.q++; sy.pc.clear(); m = bM(p); sy.sp = m.pr; putP(p); custOpen = false; tracePop = null; paint(); } },
    destroy() { dead = true; activeClr = null; tracePop = null; dismissMlMenu(); ro?.disconnect?.(); evs('remove'); bCls(false); root.remove(); },
  };
}
