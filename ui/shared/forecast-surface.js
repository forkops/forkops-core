// Five-Primitive Forecast Surface for ForkOps Sales Analytics MCP Apps.
// Pure DOM APIs only, zero client business logic (reads canonical server outputs),
// live manage_forecast (submit / lock / configure / link_thread) + run_package refresh wiring.
import { copyTextToClipboard, errDetail, extractToolJson, safeHubSpotUrl } from './format.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const O = Object, VIEW_ORDER = [1, 0, 2];
const VERDICTS = ['Commit', 'Most Likely', 'Best Case', 'Slip Risk', 'Omit'];
const LEVELS = VERDICTS.slice(0, 3);
const SCENARIOS = VIEW_ORDER.map(i => VERDICTS[i]);
const CODE_VERDICT = { bestcase: 'Best Case', omitted: 'Omit' };
VERDICTS.forEach(v => { CODE_VERDICT[v.toLowerCase().replace(' ', '_')] = v; });
const INSIGHT_TAGS = ['general', 'competitor', 'pricing', 'product', 'timing'];
const PRESETS = ['Current', 'Reps → Founder', 'Reps → Managers → CRO'];
const WDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const CH = ['Email', 'Text'];
const TIMES = Array.from({ length: 12 }, (_, i) => { const h = i + 8; return [`${h < 10 ? '0' : ''}${h}:00`, `${h % 12 || 12} ${h >= 12 ? 'PM' : 'AM'}`]; });
const kv = s => O.fromEntries(s.split('|').map(x => x.split(':')));
const TZ_SHORT = kv('America/Chicago:CT|America/New_York:ET|America/Denver:MT|America/Los_Angeles:PT|UTC:UTC'), TZS = O.entries(TZ_SHORT);
const CURR = kv('USD:$|EUR:€|GBP:£|CAD:CA$|AUD:A$|JPY:¥');
const FALLBACK_CLAUDE_URL = 'https://claude.ai/new?q=Open%20my%20weekly%20forecast%20in%20ForkOps';
const STALE_MSG = 'A direct report updated after your call — review your judgment.';
const OWN_R = 'Only an owner can replace it.';
const LBL_PM = 'Pipeline movement', LBL_SC = 'Stage calibration', LBL_IOD = 'Inspect open deals', LBL_ASK = 'Ask Claude', LBL_PN = 'Preview nudge', LBL_WS = 'Weekly schedule', LBL_ML = 'ML forecast', LBL_FC = 'Weekly forecast call', LBL_AC = 'Forecast accuracy', LBL_SW = 'Switch scenario', LBL_FN = 'Field notes', LBL_BF = 'Back to forecast';
const K_BK = 'back', K_ED = 'edit', K_LK = 'lock', K_MD = 'model', K_SD = 'send', K_CH = 'chart', K_HM = 'home', K_ND = 'nudge', K_RL = 'roll', K_DN = 'done', K_CV = 'chev', K_MT = 'meta', K_PR = 'primary', K_LF = 'left', K_FT = 'between rule foot', K_SV = 'Saving…', K_GN = 'general';
const STOCK_VIEWS = {
  forecast_call: /^(?:call_command_center|call_ledger_and_accuracy)$/,
  human_forecast: /^(?:rollup_overview|accuracy_ledger)$/,
  ml_forecast: /^(?:forecast_overview|model_diagnostics)$/,
  mbr_qbr: /^(?:executive_summary|pipeline_and_funnel|mix_and_win_loss|team_and_accuracy|next_period_outlook)$/,
  play_calling: /^play_board$/,
};
const VIEW_SCR = kv('call_command_center:home|call_ledger_and_accuracy:call_ledger|rollup_overview:home|accuracy_ledger:accuracy|forecast_overview:model|model_diagnostics:stages|executive_summary:mbr|pipeline_and_funnel:mbr_funnel|mix_and_win_loss:mbr_mix|team_and_accuracy:mbr_team|next_period_outlook:mbr_outlook|play_board:plays');
const STATUS_TXT = kv('submitted_on_time:Submitted on time|submitted_late:Submitted late|stale_rollup:Stale roll-up|waiting_on_children:Waiting on children|due_soon:Due soon|overdue:Overdue|locked:Locked');
const MOVE_LBL = kv('start_open:Started|starting_open:Started|new:New|new_created:Created|expanded:Expanded|amount_expanded:Expanded|pulled_in:Pulled in|slipped_out:Slipped out|contracted:Contracted|amount_contracted:Contracted|closed_lost:Closed lost|closed_won:Won|end_open:Still open|ending_open:Still open');
const DIM_LBL = kv('segment:Segment|dealtype:Deal type|company_industry:Industry|company_state_code:State');
const CAT_LBL = kv('close_now:Close Now|de_risk:De-Risk|pipe_gen:Pipe Gen|coach:Coach|accelerate:Accelerate');
const SEV_CLS = kv('critical:bad|high:warn|medium:|low:good');
const RISK_LBL = kv('past_due:Past due|stage_stalled:Stalled|serial_slipper:Serial slipper|concentration_risk:Concentration|commit_vs_model_audit:Commit audit|stalled_commit_rescue:Stalled commit|slip_risk:Slip risk');
const LED_LBL = kv('call_override:Override|forecast_rationale:Rationale|deal_verdict:Verdict|call_action:Action|field_insight:Note');
const TIER_LBL = kv('full_stage_slip:Full stage + slip|stage_only:Stage calibration|simple_win_rate:Historical win rate|insufficient_history:Insufficient history');
const NARROW_SCR = /^(?:edit|saved|lock|recap|nudge|thread|ask|discard|options|flows|scenario|setup_team|setup_schedule|schedule|notes|new_deals|deal_detail)$/;
const PAGES = kv('home:Weekly call|roll:Roll-up|model:ML forecast|flows:Switch view|mbr:Business review|mbr_score:Scorecard|mbr_funnel:Stage funnel|mbr_mix:Segment mix|mbr_team:Team & accuracy|mbr_outlook:Next outlook|plays:Play calling|play_list:Ranked plays|play_detail:Play detail|play_cats:By category|rep_plays:By rep|detail:Details|deal_detail:Deal details|won_deals:Won deals|new_deals:New deals|range:Landing range|odds:Deal odds|compare:Comparison|bridge:Movement|saved:Saved changes|lock:Lock snapshot|recap:Locked recap|setup_team:Team setup|setup_schedule:Schedule setup|notes:Field notes|thread:Claude thread|accuracy:Accuracy|call_ledger:Call ledger|stages:Diagnostics');
const SUITE_FLOWS = [
  ['forecast_call', LBL_FC, 'Team roll-up, deal inspection & weekly lock'],
  ['human_forecast', 'Human forecast', 'Submit & adjust calls up the hierarchy'],
  ['ml_forecast', LBL_ML, 'Model landing range, distribution & deal odds'],
  ['play_calling', 'Play calling', 'Ranked pipeline risks, upside & coaching plays'],
  ['mbr_qbr', 'MBR / QBR', 'Executive scorecard, revenue bridge & funnel'],
];
const DSORTS = { odds: [['a', 'Size'], ['iso', 'Close date'], ['wp', 'Win odds']], won: [['a', 'Size'], ['iso', 'Close date']], pds: [['a', 'Size'], ['iso', 'Close date']] };
const ICONS = kv('more:c5,12,1.25,1;c12,12,1.25,1;c19,12,1.25,1|right:pM4 12h16m-7-7 7 7-7 7|back:pM20 12H4m7-7-7 7 7 7|down:pm6 9 6 6 6-6|chev:pm9 6 6 6-6 6|up:pM6 18 18 6M7 6h11v11|clock:c12,12,9;pM12 7v5l3 2|send:pm3 9 18-6-6 18-4-8-8-4Zm8 4L21 3|calendar:r3,5,18,16,2;pM7 3v4m10-4v4M3 10h18|tree:pM5 4v10q0 4 4 4h4M5 7h8;c16,7,3;c16,18,3|lock:r5,10,14,11,2;pM8 10V7a4 4 0 0 1 8 0v3m-4 5v2|sliders:pM4 7h5m4 0h7M4 17h10m4 0h2;c11,7,2;c16,17,2|check:pm5 12 5 5L20 6|done:c12,12,10;pm7 12 3 3 7-7|chart:pM2 18h20M4 15V9m4 6V6m4 9V3m4 12V6m4 9V9|swap:pM3 8h17l-4-4M21 16H4l4 4|restore:pM4 11a8 8 0 1 1 1 6M4 5v6h6|drag:pM12 5v14M7 8l-4 4 4 4M17 8l4 4-4 4|edit:pm4 16 13-13 4 4-13 13-5 1 1-5ZM14 6l4 4|close:pm6 6 12 12M18 6 6 18|note:r4,4,16,16,2;pM8 9h8M8 13h5|link:pM10 13a5 5 0 0 0 7.5.5l2-2a5 5 0 0 0-7-7l-1.5 1.5M14 11a5 5 0 0 0-7.5-.5l-2 2a5 5 0 0 0 7 7l1.5-1.5|plus:pM12 5v14M5 12h14');

const arr = x => (Array.isArray(x) ? x : []);
const obj = x => (x && typeof x === 'object' ? x : null);
const num = (v, fb = 0) => { const n = Number(v); return Number.isFinite(n) ? n : fb; };
const numOpt = v => (v == null || v === '' ? null : (Number.isFinite(Number(v)) ? Number(v) : null));
const str = (v, fb = '') => String(v ?? fb).trim();
const lo = (v, fb = '') => str(v, fb).toLowerCase();
const cap = s => (s ? s[0].toUpperCase() + s.slice(1) : '');
const fw = s => str(s).split(/\s+/)[0] || '';
const fmtPct = v => (v == null ? '—' : `${v.toFixed(1).replace(/\.0$/, '')}%`);
const fmtPct1 = v => (v == null ? '—' : `${v.toFixed(1)}%`);
const sNm = n => (n ? (n.ru ? n.l : fw(n.l)) : '');
const highConc = (s, cpct) => (cpct != null && cpct >= 25) || /(\d+(?:\.\d+)?)%\s+of\s+remaining/i.test(str(s)) && +RegExp.$1 >= 50;
const fmtDelta = (v, u = '%') => (v == null ? '' : `${v > 0 ? '+' : (v < 0 ? '\u2212' : '')}${abs(v).toFixed(1).replace(/\.0$/, '')}${u}`);
const fmtDays = v => (v == null ? '—' : `${round(v)}d`);
const isRiskCat = c => c === 'close_now' || c === 'de_risk';
const isStr = v => typeof v === 'string' && v.length > 0;
const pl = (n, s, p = `${s}s`) => `${n} ${n === 1 ? s : p}`;
const pushM = (mp, k, v) => (mp.get(k) || mp.set(k, []).get(k)).push(v);
const { max, min, abs, round } = Math;

export function detectForecastEngine(p) {
  if (!obj(p)) return null;
  const n = lo(p.package?.name);
  if (n in STOCK_VIEWS) return n;
  const e = lo(('' + (p.extends || '')).split('@')[0]);
  return e in STOCK_VIEWS ? e : null;
}

function collectOutputs(p) {
  const m = {};
  for (const o of arr(p?.outputs)) if (isStr(o?.id) && Array.isArray(o.rows)) m[o.id] = o.rows;
  for (const [k, v] of O.entries(p?.datasets || p?.queries || {})) if (!m[k] && Array.isArray(v?.rows)) m[k] = v.rows;
  return m;
}

export function shouldUseForecastSurface(p, opt = {}) {
  if (opt.editModeActive || p?.stock_views_modified === true) return false;
  const eng = detectForecastEngine(p);
  if (!eng || (p.package?.preview === true && !opt.allowPreview)) return false;
  const re = STOCK_VIEWS[eng];
  for (const v of arr(p.views)) if (!v || !re.test(v.id || '') || /^(?:sandbox|editorial)$/.test(v.mode) || v.custom === true) return false;
  const o = collectOutputs(p);
  return eng === 'forecast_call' ? !!(o.call_brief?.length && o.agenda_queue !== undefined)
    : (eng === 'human_forecast' ? !!(o.rollup_summary?.length && o.hierarchy_rollup !== undefined)
      : (eng === 'ml_forecast' ? !!o.forecast_summary?.length
        : (eng === 'mbr_qbr' ? !!o.exec_scorecard?.length : !!o.play_summary?.length)));
}

export function fmtMoney(val, sym = '$') {
  const n = num(val), a = abs(n), sg = n < 0 ? '\u2212' : '';
  if (a >= 1e6) return `${sg}${sym}${(a / 1e6).toFixed(2).replace(/\.?0+$/, '')}M`;
  if (a >= 1e3) return `${sg}${sym}${(a / 1e3).toFixed(1).replace(/\.0$/, '')}K`;
  return `${sg}${sym}${round(a).toLocaleString('en-US')}`;
}

const fmtSigned = (v, sym) => (num(v) > 0 ? `+${fmtMoney(v, sym)}` : (num(v) < 0 ? fmtMoney(v, sym) : `${sym}0`));
const toK = v => '' + round(num(v)) / 1000;
const vsModel = (c, m, sym) => { const d = num(c) - num(m); return abs(d) < 1 ? ['In line', 'with model'] : [fmtMoney(abs(d), sym), d > 0 ? 'above model' : 'below model']; };

const dtf = (d, o, tz) => new Intl.DateTimeFormat('en-US', { ...o, ...(tz ? { timeZone: tz } : {}) }).format(d);
function fmtDt(iso, tz, o, fb = '') {
  if (!isStr(iso)) return fb;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return fb;
  try { return dtf(d, o, tz); } catch { return dtf(d, o, 'UTC'); }
}
const fmtDay = (iso, tz) => fmtDt(iso, tz, { weekday: 'short', month: 'short', day: 'numeric' });
function fmtCutoff(iso, tz) {
  const t = fmtDt(iso, tz, { hour: 'numeric', minute: '2-digit', hour12: true });
  return t ? `${t.replace(':00 ', ' ')} ${TZ_SHORT[tz] || fmtDt(iso, tz, { timeZoneName: 'short' }).split(/\s+/).pop() || 'CT'}` : '';
}
function fmtClose(iso) {
  const m = isStr(iso) && /^\s*(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? fmtDt(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toISOString(), 'UTC', { month: 'short', day: 'numeric' }, iso) : (isStr(iso) ? iso : 'TBD');
}

function buildWaterfall(raw, sym) {
  let run = 0, peak = 0;
  const out = [];
  arr(raw).forEach((r, i) => {
    const id = str(r.step_id), tot = !id && lo(r.step_type) === 'total', amt = num(r.amount), g = abs(num(r.gross_amount ?? amt));
    const isS = id === 'start_open' || id === 'starting_open' || lo(r.step_type) === 'start' || (tot && !i);
    const isE = id === 'end_open' || id === 'ending_open' || (tot && i);
    if (!isS && !isE && g < 0.01) return;
    let s = 0, e = 0, col = 'ink', vL = fmtMoney(g, sym);
    if (isS) { e = run = g; col = 'track'; }
    else if (isE) e = g;
    else if (amt >= 0) { s = run; e = run += g; col = /won/i.test(str(r.step || id)) ? 'won' : 'ink'; vL = '+' + vL; }
    else { e = run; s = run = max(0, run - g); col = id === 'closed_won' ? 'won' : 'bad'; if (id !== 'closed_won') vL = '\u2212' + vL; }
    peak = max(peak, s, e);
    out.push({ id: id || `s${i}`, l: MOVE_LBL[id] || cap(id) || str(r.step || id), vL, g, s, e, col });
  });
  const sc = peak || 1;
  return out.map(({ s, e, ...x }) => ({ ...x, xP: (s / sc) * 100, wP: e > s ? max(0.8, ((e - s) / sc) * 100) : 0 }));
}

export function buildForecastModel(payload) {
  const engine = detectForecastEngine(payload) || 'forecast_call', outs = collectOutputs(payload);
  const diag = obj(payload?.diagnostics) || {}, sym = CURR[str(payload?.semantic_profile?.currency_code || diag.currency_code || 'USD').toUpperCase()] || '$';
  const br = outs.call_brief?.[0], hf = outs.rollup_summary?.[0], mlS = outs.forecast_summary?.[0], mS0 = outs.exec_scorecard?.[0], pS0 = outs.play_summary?.[0];
  const sum = br || hf || mlS || mS0 || pS0 || {};
  const scns = arr(payload?.scenarios).filter(x => x && isStr(x.id)), actS = str(payload?.active_scenario);
  const sg = k => sum[k] ?? diag[k], s = (k, fb = '') => str(sg(k), fb), pk = (a, c = a) => numOpt(br?.[a] ?? hf?.[a] ?? mlS?.[c]);
  const pr = s('fiscal_period') || s('period') || str(payload?.period);
  const wkD = numOpt(sum.cycle_week_index), wkM = /(?:Week|Wk)\s*(\d+)/i.exec(str(sum.cycle_label || diag.cycle_key));
  const wk = wkD > 0 ? round(wkD) : (wkM ? +wkM[1] : null);
  const ck = s('cycle_key'), cl = str(sum.cycle_label || ck), sl = s('program_slug', 'default'), tz = s('timezone', 'America/Chicago');
  const da = sg('final_due_at') || null, lk = lo(s('cycle_status', 'open')) === 'locked';
  const pCat = lo(s('primary_call_category', 'most_likely')), pi = pCat === 'commit' ? 0 : (pCat === 'best_case' ? 2 : 1);
  const dQ = numOpt(sg('day_of_quarter')), tQ = numOpt(sg('total_days_in_quarter'));
  const mCad = lo(mS0?.review_cadence, 'qbr'), mSt = lo(mS0?.period_status, 'completed'), aScn = scns.find(x => x.id === actS);
  const mL = engine === 'mbr_qbr' ? `${pr} · ${mSt === 'in_flight' ? 'In flight' : 'Completed'}`
    : (engine === 'play_calling' ? `${pr}${aScn && actS !== 'standard' ? ` · ${aScn.title}` : ''}`
      : (wk ? `${pr} · Week ${wk}` : (cl ? `${pr} · ${cl}` : pr)));
  const mS = engine === 'mbr_qbr' ? `${pr} · ${mCad.toUpperCase()}` : (wk ? `${pr} · W${wk}` : pr);
  const qd = engine === 'mbr_qbr' || engine === 'play_calling' ? mL : (dQ && tQ ? `${pr} · Day ${round(dQ)} of ${round(tQ)}` : pr);

  const pickA = (a, b) => (a?.length ? a : arr(b));
  const hvmMap = new Map(arr(outs.human_vs_model).map(r => [str(r.node_key), r]));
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
      p50, diff: num(r.human_vs_model_delta ?? hvm.variance_dollars ?? (ml - p50)),
      p10: mf('p10'), med: mf('median'), p90: mf('p90'), ts: numOpt(r.top_deal_share_pct), oc: numOpt(r.open_deal_count), sh: str(r.range_shape),
      th: r.claude_thread_url || null, ins: arr(r.field_insights), nt: str(r.rationale),
      sl: STATUS_TXT[st] || 'Pending',
      ov: st === 'overdue', st: st === 'stale_rollup', late: st === 'submitted_late', sub, fb, ass: !!r.has_assessment,
      ver: max(0, round(num(r.submission_version))), dd: fmtDay(r.due_at, tz), ds: [], ks: [],
      risk: num(r.dollars_at_risk), plays: num(r.active_play_count), wow: numOpt(r.wow_delta), focus: str(r.top_inspection_focus), gap: numOpt(r.gap_to_quota),
    };
  });

  const ns = norm.sort((a, b) => a.dfs - b.dfs), byPri = [...ns].sort((a, b) => a.pri - b.pri);
  const bk = new Map(ns.map(n => [n.k, n]));
  const rT = lo(sg('actor_scope_tier')), io = (payload?.package?.role || 'owner') === 'owner' && diag.can_write !== false;
  const tier = /^(?:org|manager|rep)$/.test(rT) ? rT : (io ? 'org' : (ns.some(n => n.ru) ? 'manager' : 'rep')), isO = tier === 'org';
  let ak = str(sg('actor_node_key'));
  if (!ak || !bk.has(ak)) ak = ns[0]?.k || '';
  const an = bk.get(ak) || null;

  const ds = pickA(outs.deal_inspection_docket, pickA(outs.deal_predictions, outs.open_deals)).map(d => {
    const p = str(d.owner_name || d.owner_email || 'Unassigned'), cN = lo(d.hubspot_category, 'pipeline').replace(/\s+/g, '_');
    const pts = [d.what_moved_note, d.signal_detail].filter(x => x && x !== 'No material change' && x !== 'On track').map(String);
    const u = pts.length > 1 && pts[0].includes(pts[1]) ? [pts[0]] : (pts.length ? pts : (d.primary_risk_reason ? [String(d.primary_risk_reason)] : []));
    const wp = numOpt(d.win_probability_pct);
    return {
      id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id || 'Open deal'), p, sh: fw(p) || p, em: lo(d.owner_email),
      a: num(d.amount), ev: numOpt(d.expected_value), sg: str(d.dealstage || d.stage, 'Open'), iso: str(d.close_date), cl: fmtClose(d.close_date),
      wp, od: fmtPct(wp), od1: fmtPct1(wp),
      rf: str(d.risk_flag), slp: numOpt(d.slip_count), dw: numOpt(d.days_in_stage), rsn: str(d.primary_risk_reason),
      cr: CODE_VERDICT[cN] || cN.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()),
      v: CODE_VERDICT[lo(d.human_category)] || '', vn: str(d.human_verdict_note),
      f: u.join('. ') || `Expected landing ${fmtMoney(d.expected_value, sym)}.`,
      iq: str(d.inspection_question), ra: str(d.recommended_action), pt: str(d.play_type), mb: str(d.what_moved_bucket),
      cpct: numOpt(d.concentration_pct), cb: str(d.calibration_basis), url: safeHubSpotUrl(d.hubspot_url || d.url),
    };
  });

  const km = new Map();
  for (const n of ns) if (n.pK) pushM(km, n.pK, n);
  const subE = (nk, ems = new Set()) => {
    const n = bk.get(nk);
    if (!n) return ems;
    if (n.em) ems.add(n.em);
    for (const ch of km.get(nk) || []) subE(ch.k, ems);
    return ems;
  };
  for (const n of ns) { n.ks = km.get(n.k) || []; n.ct = n.ct ?? n.ks.length; n.sb = n.sb ?? n.ks.filter(x => x.sub).length; const ems = subE(n.k); n.ds = ds.filter(d => d.em && ems.has(d.em)); }

  const mv = buildWaterfall(engine === 'mbr_qbr' ? outs.revenue_bridge : pickA(outs.call_movement_summary, outs.wow_waterfall), sym);
  const outRows = arr(outs.forward_outlook), covRow = outRows.find(r => /coverage/i.test(str(r.item_type))) || null;
  const mbr = mS0 ? { sc: mS0, cad: mCad, st: mSt, fn: arr(outs.funnel_conversion), mx: arr(outs.segment_and_win_loss), rp: arr(outs.rep_dispersion), cov: covRow, op: outRows.filter(r => r !== covRow && isStr(r.headline)) } : null;
  const pc = pS0 ? { s: pS0, ps: arr(outs.ranked_plays), ds: arr(outs.play_deals), rp: arr(outs.rep_play_matrix), ct: arr(outs.plays_by_category) } : null;
  const [p10, p50, med, p90, cp, cp10, cp90] = ['p10', 'p50', 'median', 'p90', 'composite_p50', 'composite_p10', 'composite_p90'].map(k => pk(`model_${k}`, k.includes('_') ? k : `${k}_landing`));
  const won = arr(diag.won_deals).map(d => ({
    id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id || 'Closed Won deal'),
    p: str(d.owner_name || d.owner_email || 'Unassigned'), em: lo(d.owner_email),
    a: num(d.amount), iso: str(d.close_date), cl: fmtClose(d.close_date),
  }));
  const ov = ns.filter(n => n.ov), ot = byPri.filter(n => n.k !== ak), os = ns.filter(n => n.k !== ak && (n.ov || n.st));
  const top = ot.find(n => n.ov && n.ru) || ot.find(n => n.ov || n.st) || ot[0] || an;
  const due = isO && da ? [fmtDay(da, tz), fmtCutoff(da, tz)].filter(Boolean).join(' · ') : (an?.dd || (da ? fmtDay(da, tz) : ''));
  const ct = { sub: num(sum.submitted_nodes, ns.filter(n => n.sub).length), tot: max(ns.length, num(sum.total_nodes)), ov: num(sum.overdue_nodes, ov.length), st: num(sum.stale_nodes, ns.filter(n => n.st).length) };
  const rD = an ? an.ml - an.p50 : 0;
  const ht = engine === 'mbr_qbr' && mS0
    ? `Draft a concise executive ${mCad.toUpperCase()} memo for ${pr} (${fmtMoney(mS0.closed_won, sym)} closed won${mS0.attainment_pct != null ? `, ${fmtPct(numOpt(mS0.attainment_pct))} of plan` : ''}) with key risks and next-period actions.`
    : (engine === 'play_calling' && pS0
      ? (num(pS0.active_play_count) > 0
        ? `Walk me through the top ${min(3, num(pS0.active_play_count))} plays for ${pr} (${fmtMoney(pS0.dollars_at_risk, sym)} at risk, ${fmtMoney(pS0.upside_dollars, sym)} upside) and draft 1:1 coaching actions.`
        : `Pipeline looks clean for ${pr} with 0 active risk plays. What proactive pipe-gen or expansion plays should we run next?`)
      : (lk ? `Recap locked ${mL} (${fmtMoney(an?.ml ?? p50, sym)}).`
        : (tier === 'rep' && an?.ds[0] ? `What should I confirm with ${an.ds[0].t}?`
          : (tier === 'manager' && os[0]?.ds[0] ? `Draft a question for ${fw(os[0].l)} on ${os[0].ds[0].t}.`
            : (abs(rD) >= 1000 ? `Where does the ${fmtMoney(abs(rD), sym)} gap vs model come from?` : `Summarize key risks for ${mL}.`)))));
  const rawDr = isO ? obj(diag.roster_drift) : null, su = isO ? obj(diag.program_setup) : null, rd = obj(diag.range_distribution);

  return {
    engine, sym, sl, pr, wk, ck, cl, tz, da, due, mL, mS, qd, lk, pi, tier, ak, an, ns, byPri, bk, ds, won, mv, scns, actS, mbr, pc,
    mn: str(diag.movement_window?.window_label || br?.movement_window_label).replace(/->/g, '→'),
    led: arr(outs.call_decisions_ledger), tap: arr(outs.trailing_accuracy_panel), hvm: arr(outs.human_vs_model),
    fc: {
      risk: num(br?.dollars_at_risk), plays: num(br?.active_play_count), topPlay: str(br?.top_play_headline),
      wow: numOpt(br?.wow_call_delta ?? hf?.wow_delta), netMv: numOpt(br?.net_pipeline_movement),
      ovD: numOpt(hf?.total_manager_override_delta ?? an?.od), qGap: numOpt(br?.human_vs_quota_gap ?? hf?.gap_to_quota),
    },
    ml: {
      ok: p50 != null && p10 != null && p90 != null, p10, p50, med, p90, ts: pk('top_deal_share_pct'), oc: pk('open_deal_count'),
      sh: str(br?.range_shape || hf?.range_shape || mlS?.range_shape || rd?.range_shape), cp,
      cp10: cp10 ?? (cp != null && p10 != null && p50 != null ? p10 + (cp - p50) : null),
      cp90: cp90 ?? (cp != null && p90 != null && p50 != null ? p90 + (cp - p50) : null),
      cc: pk('model_create_and_close_est', 'create_and_close_est'),
      wo: pk('model_weighted_open', 'weighted_open_forecast'),
      wc: numOpt(mlS?.qtd_won_deals ?? diag.won_deal_count ?? mS0?.closed_won_deals) ?? (won.length || null),
      hc: cp != null && p50 != null && abs(cp - p50) >= 100,
      w: num(pk('closed_won_qtd') ?? an?.w), q: pk('quota', 'quota_plan') ?? an?.q,
      op: num(pk('model_open_pipeline', 'open_pipeline') ?? hf?.open_pipeline ?? ds.reduce((a, d) => a + d.a, 0)),
      sg: pickA(outs.stage_calibration, diag.ml_stage_calibration), cl: an ? an.ml : null,
      mc: pickA(outs.model_comparison, diag.ml_model_comparison), bt: pickA(outs.model_backtest, diag.ml_backtest),
      st: lo(mlS?.status || diag.status || payload?.status), hcN: numOpt(diag.historical_closed_deals),
      hd: str(payload?.headline), hs: diag.history_syncing === true,
      tier: str(mlS?.model_tier || diag.model_tier), brier: numOpt(mlS?.brier_score ?? diag.brier_score),
      wr: numOpt(mlS?.overall_win_rate_pct ?? diag.overall_win_rate_pct), atRisk: numOpt(mlS?.at_risk_pipeline),
      btMape: numOpt(mlS?.backtest_mape_pct ?? diag.backtest_mape_pct), btBias: numOpt(mlS?.backtest_bias_pct ?? diag.backtest_bias_pct),
      dist: rd ? { sh: str(rd.range_shape), bins: arr(rd.bins), oBins: arr(rd.open_bins), hqPct: numOpt(rd.prob_hit_quota_pct), oHqPct: numOpt(rd.open_prob_hit_quota_pct), vis: obj(rd.visual) } : null,
    },
    ct, ov, os, top, sc: arr(diag.schedule_layers), hm: s('hierarchy_mode', 'configured'),
    th: diag.actor_claude_thread_url || an?.th || null,
    ins: arr(diag.field_insights_rollup), nr: arr(rawDr?.new_hubspot_reps), hr: arr(rawDr?.hubspot_reps || su?.hubspot_reps), su,
    acc: {
      mp: numOpt(diag.overall_mape_pct), bi: numOpt(diag.overall_bias_pct), hi: numOpt(diag.commit_hit_rate_pct),
      va: numOpt(diag.avg_override_value_add_pct), n: num(diag.completed_checkpoints),
      rs: pickA(outs.forecast_accuracy, diag.forecast_accuracy_rows),
    },
    hl: isO ? 'Team call' : (tier === 'manager' ? `${sNm(an) || 'Team'} ${an?.fb && !an?.sub ? 'fallback' : 'call'}` : 'Your call'),
    ht, io, pkg: str(payload?.package?.name || engine),
  };
}

export function renderForecastSurface(document, host, initialPayload, actions = {}) {
  const view = document.defaultView, { callServerTool: callT, refreshPackage: refP, selectPackage: selPkg, openLibrary: openLib, sendMessage: sendM, openManage: openM, openEdit: openE, openLink: openL, updateModelContext: updC } = actions;
  let m = buildForecastModel(initialPayload);
  const homeScr = () => (m.engine === 'ml_forecast' ? K_MD : (m.engine === 'mbr_qbr' ? 'mbr' : (m.engine === 'play_calling' ? 'plays' : K_HM)));
  const viewScr = v => (v && VIEW_SCR[lo(v)]) || homeScr();
  const isHome = () => scr === K_HM || scr === K_MD || scr === 'mbr' || scr === 'plays';
  let scr = viewScr(actions.initialView || initialPayload?.view_id || initialPayload?.package?.active_view), inM = scr === K_MD || scr === 'stages';
  let sc = 0, stack = [], mKey = m.ak, eKey = null, lastSv = null;
  const saved = {};
  let dr = {}, vds = {}, dIdx = 0, iTag = K_GN, nFlt = 'all', dirty = false, busy = false, err = '', errC = false;
  let ch = 0, nKey = m.os[0]?.k || m.top?.k || '', copied = false, nMsg = '', nOk = true;
  let comp = '', lTrig = '', dead = false, thInp = m.th || '';
  let sd = null, notice = '', sQ = '', rFlt = 0, rSort = 0, lFlt = 0, rScp = null, exp = {};
  let mDim = '', pCat = 'all', pRep = '', pId = '', dId = '', loadKey = '', loadLbl = '';
  let mlMenu = null, activeClr = null, svgUid = 0;
  const df = { odds: { q: '', rep: '', by: 'a', dir: -1 }, won: { q: '', rep: '', by: 'a', dir: -1 }, pds: { q: '', rep: '', by: 'a', dir: -1 } };

  const root = document.createElement('div');
  root.className = 'fo-fc';
  root.setAttribute('data-forecast-surface', m.engine);
  const stage = document.createElement('div');
  stage.className = 'fo-fc-stage';
  stage.setAttribute('aria-live', 'polite');
  root.append(stage);
  host.replaceChildren(root);

  const h = (tag, cls, at, ...k) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (at) for (const a in at) if (at[a] != null && at[a] !== false) n.setAttribute(a, '' + at[a]);
    for (const c of k) if (c) n.append(typeof c === 'object' ? c : document.createTextNode('' + c));
    return n;
  };
  const cx = (a, b) => (b ? `${a} ${b}` : a);
  const D = (c, ...k) => h('div', c, 0, ...k), S = (c, ...k) => h('span', c, 0, ...k), H2 = t => h('h2', '', 0, t), SEC = (c, ...k) => h('section', c, 0, ...k);
  const B = t => h('b', '', 0, t), E = (t, c = '') => h('em', c, 0, t), P = (t, c = '') => (t ? h('p', c, 0, t) : null);
  const V = (t, c = '') => S(cx('value', c), t), A = (...k) => D('actions', ...k), L = (...k) => D('list', ...k), R = (...k) => D('row', ...k);
  const FL = (...k) => D('flex', ...k), BW = (...k) => D('between wrap', ...k), GR = (...k) => D('grow', ...k), FCT = (...k) => D('facts', ...k);
  const qs = s => stage.querySelector(s), by = k => m.bk.get(k), isOrg = () => m.tier === 'org', canOrgW = () => isOrg() && m.io, roViewer = () => isOrg() && !m.io;
  const isFc = () => m.engine === 'forecast_call', isHf = () => m.engine === 'human_forecast', isMl = () => m.engine === 'ml_forecast', notMl = () => !isMl(), edN = () => by(eKey) || m.an;
  const canFocus = () => !view?.navigator?.userActivation || view.navigator.userActivation.isActive;
  const noMl = () => isMl() && (m.ml.st === 'cannot_compute' || (!m.ml.ok && m.ml.w === 0 && !m.ds.length));
  const sec = (t, ...k) => D('', D('sec-head', t), ...k);
  const dgR = (a, b, c, d, cl = '') => D('row diag-grid', GR(B(a), E(b)), V(c), S(cx(K_MT, cl), d));
  const scnL = (xs, aId, sDis) => L(...xs.map(x => { const ld = busy && loadKey === x.id; return btn(`scn:${x.id}`, cx('row', ld ? 'is-loading' : ''), sDis(), GR(B(x.title), E(ld ? 'Loading…' : x.description)), ld ? S('spin') : ic(aId === x.id ? 'check' : K_CV)); }));
  const subOf = () => `${m.ct.sub} of ${m.ct.tot} submitted`, sdn = r => r.name || r.email, stNote = n => n.st && nt(STALE_MSG, 'note warn-note');
  const al = l => ({ 'aria-label': l }), dis = () => (busy ? { disabled: 'true' } : 0), revGo = k => `${m.lk || roViewer() ? 'detail' : K_ED}:${k}`;
  const btn = (g, c, a, ...k) => h('button', c, { type: 'button', 'data-go': g, ...(a || {}) }, ...k), B2 = (g, c, ...k) => btn(g, c, 0, ...k);
  const ib = (g, l, i, a) => btn(g, 'icon', { ...al(l), ...(a || {}) }, ic(i));
  const act = (g, t, i = '', c = '', a = 0) => btn(g, cx('act', c), a, i && ic(i), t);
  const sAct = (g, t, i = '', c = '', a = 0) => act(g, t, i, cx('subtle', c), a);
  const nxt = (g, t, c = '', a = 0) => btn(g, cx('act next', c), a, t, ic('right'));
  const hd = (t, s = '', r = null) => D('between title', D('', H2(t), P(s)), r);
  const nt = (t, c = 'note') => P(t, c), okB = (g, t, i = '') => (i ? act(g, t, i, K_PR, dis()) : nxt(g, t, K_PR, dis()));
  const opt = (g, l, i, d = '') => B2(g, 'flex option', ic(i), S('', l), d && S(K_MT, d), i !== 'up' && ic(K_CV));
  const ft = (r, ask = true, x = '') => D(cx('actions', x), ask && sAct('ask', LBL_ASK, 'up', K_LF), r);
  const rList = ps => L(...ps.map(([l, r]) => R(GR(l), V(r))));
  const moreB = (c, g, n) => c && D('more-row', sAct(g, `Show all ${n}`));
  const lkLbl = () => (m.wk ? `Lock week ${m.wk}` : 'Lock snapshot');
  const inp = (nm, val, ph, mx, lbl = ph) => { const e = h('input', 'line-input', { name: nm, maxlength: mx, ...al(lbl), placeholder: ph }); e.value = val || ''; return e; };
  const sel = (nm, os, val, lbl) => {
    const e = h('select', 'line-select', { name: nm, ...al(lbl) });
    os.forEach(([v, t]) => { const o = h('option', '', { value: v }, t); if ('' + v === '' + val) o.selected = true; e.append(o); });
    return e;
  };
  const mkN = (k, p, ru, l, rl, em = '') => ({ k, p, ru, l, rl, em });
  const sdCur = d => sd.sm.get(d) || { wd: max(0, (sd.fW - d + 7) % 7), tm: sd.fT };
  const unmap = d => { const u = new Set(d.ns.map(x => lo(x.em)).filter(Boolean)); return m.hr.filter(r => r.email && !u.has(lo(r.email))); };
  const recs = () => (m.os.length ? [...m.os].sort((a, b) => b.ov - a.ov) : (m.top && m.top.k !== m.ak ? [m.top] : []));
  const nRec = () => { const rs = recs(); return [rs, rs.find(r => r.k === nKey) || rs[0]]; };
  const clr = () => { err = ''; errC = false; };
  const errP = (all = false, x = null) => (all || err ? h('p', 'msg bad', { role: 'alert', id: 'fo-fc-err' }, err, x && ' ', x) : null);
  const clrErr = () => { if (err) { err = ''; const e = qs('#fo-fc-err'); if (e) e.textContent = ''; } };
  const cancelB = (g = K_BK) => sAct(g, 'Cancel', '', '', dis());
  const pageLbl = s => (s === K_HM ? (m.engine === 'human_forecast' ? 'Human forecast' : 'Weekly call') : (PAGES[s] || cap(s)));
  const push = tr => stack.push([scr, mKey, inM, sc, rScp, rFlt, pRep, tr, pageLbl(scr)]);
  const $ = v => fmtMoney(v, m.sym), $s = v => fmtSigned(v, m.sym), $v = (a, b) => vsModel(a, b, m.sym);
  const dLbl = () => { const l = max(m.ds.length, num(m.ml.oc)); return l === 2 ? 'See both deals' : (l === 1 ? 'See open deal' : `See ${l} deals`); };
  const cyc = () => ({ ...(m.pr ? { fiscal_period: m.pr } : {}), ...(m.ck ? { cycle_key: m.ck } : {}) });
  const edOf = n => (n ? n.ds.slice(0, 5) : []);
  const curD = () => { const e = edOf(edN()); return e[max(0, min(e.length - 1, dIdx))] || null; };
  const tagOf = x => x.tag || K_GN;
  const catLbl = c => CAT_LBL[c] || cap(str(c).replace(/_/g, ' '));
  const sevTag = s => S(cx('tag', SEV_CLS[lo(s)] || ''), cap(lo(s)));
  const playCats = () => ['all', ...new Set([...(m.pc?.ct || []).map(c => str(c.category)), ...(m.pc?.ps || []).map(p => str(p.category))].filter(Boolean))];
  const mixDims = () => [...new Set((m.mbr?.mx || []).map(r => str(r.dimension)).filter(Boolean))];
  const fFacts = xs => xs.length && FCT(...xs.map(([a, b, c, cl]) => S('', a, h('b', cl || '', 0, b), c || null)));
  const dealTag = d => {
    const fl = d.rf && !/^(?:on_track|none|ok|healthy)$/i.test(d.rf);
    const k = fl ? d.rf : (d.pt || (d.mb && !/^(?:unchanged|none)$/i.test(d.mb) ? d.mb : ''));
    if (!k) return null;
    const lbl = RISK_LBL[lo(k)] || MOVE_LBL[lo(k)] || cap(k.replace(/_/g, ' '));
    const cls = /^(?:past_due|serial_slipper|slipped_out|contracted)$/i.test(k) ? 'bad' : (/^(?:pulled_in|new|expanded)$/i.test(k) ? 'good' : (d.pt && !fl ? 'model' : ''));
    return S(cx('risk-pill', cls), lbl);
  };
  const dealRow = (dk, d) => {
    if (dk === 'odds') {
      const tg = dealTag(d), ev = d.ev != null ? ` · Exp ${$(d.ev)}` : '';
      return B2(`deal_detail:${d.id}`, 'row odds-row',
        S('grow', B(d.t), tg && S('deal-tags', tg), E(`${d.p} · ${d.sg} · Close ${d.cl}${ev}`)),
        V($(d.a)), D(`odds-col ${K_MD}`, V(d.od1), ' win odds'), ic(K_CV));
    }
    if (dk === 'won') return B2(`ask_won:${d.id}`, 'row', GR(B(d.t), E(`${d.p} · Closed ${d.cl}`)), V($(d.a), 'good'), ic('up'));
    return R(GR(B(d.t), E(`${d.p} · ${d.sg} · Close ${d.cl}${d.rf ? ` · ${d.rf}` : ''}`)), V($(d.a)));
  };
  const liveJ = n => {
    const v = n?.cr ? numOpt(dr[`n${m.pi}`]) : null;
    if (v == null || v < 0) return ['', 'judg-line muted'];
    const d = v * 1000 - n.cr[m.pi];
    return abs(d) < 1 ? ['Judgment: Matching team', 'judg-line muted']
      : [`Judgment: ${d > 0 ? '+' : '\u2212'}${$(abs(d))} ${d > 0 ? 'above' : 'below'} team`, `judg-line ${d > 0 ? 'good' : 'bad'}`];
  };

  const vr = c => `var(--${c})`;
  const svg = (t, a, ...k) => {
    const n = document.createElementNS(SVG_NS, t);
    if (t === 'svg' && !a?.interactive) n.setAttribute('aria-hidden', 'true');
    if (a) for (const x in a) if (a[x] != null && x !== 'interactive') n.setAttribute(x, '' + a[x]);
    for (const c of k) if (c) n.append(c);
    return n;
  };
  const pth = (d, st, sw, x) => svg('path', { d, ...(st ? { stroke: st } : {}), ...(sw ? { 'stroke-width': sw } : {}), ...(x || {}) });
  const cir = (cx, cy, r, x) => svg('circle', { cx, cy, r, ...(x || {}) });
  const vln = (x, y, ht, col, sw, xtr) => pth(`M${x} ${y}v${ht}`, vr(col), sw, xtr);
  const dsh = (x, y, ht) => vln(x, y, ht, 'muted', 1.5, { 'stroke-dasharray': '2 2' });
  const tri = (x, y) => pth(`M${x} ${y}l-5-8h10Z`, 0, 0, { fill: vr('ink') });
  const dia = (x, y, r, st) => pth(`M${x} ${y}l${r} ${r}-${r} ${r}-${r}-${r}Z`, st, 0, { fill: vr(K_MD) });
  const hRect = (x, wd) => svg('rect', { x: max(0, round(x)), y: 0, width: max(14, round(wd)), height: 41, fill: 'transparent' });
  const zRect = (x, wd) => svg('rect', { x: max(0, round(x)), y: 4, width: max(12, round(wd)), height: 33, rx: 3, class: 'g-zone' });
  const gHit = (g, tip, tx, ...k) => svg('g', { class: 'g-hit', tabindex: 0, ...(g ? { role: 'button', 'data-g': g } : {}), 'aria-label': tip, 'data-tip': tip, 'data-tx': round(tx) }, ...k);
  const gauge = (l, w, els, ...ts) => h('div', 'gauge', { role: 'group', ...al(l) },
    h('div', 'g-tip', { role: 'tooltip' }),
    svg('svg', { interactive: true, width: w, height: 41, viewBox: `0 0 ${w} 41`, preserveAspectRatio: 'none' }, ...els), ...ts);
  const tklB = (g, c, st, ...k) => (g ? btn(g, `tick-label ${c}`, st ? { style: st } : 0, ...k) : h('span', `tick-label ${c}`, st ? { style: st } : 0, ...k));
  const bar = (l, cls, x, w, y, ht, col, v, qP = null, dl = '') => D(cx('bridge', qP != null || dl ? 'has-delta' : ''),
    Array.isArray(l) ? S(cls, ...l) : S(cls, l),
    svg('svg', { height: 12 },
      svg('rect', { ...(x != null ? { x: `${x.toFixed(2)}%` } : {}), width: `${w.toFixed(2)}%`, y, height: ht, rx: 1, fill: vr(col) }),
      qP != null && svg('line', { x1: `${qP.toFixed(2)}%`, x2: `${qP.toFixed(2)}%`, y1: 0, y2: 12, stroke: vr('muted'), 'stroke-width': 1.5, 'stroke-dasharray': '2 2' })),
    Array.isArray(v) ? S('value', ...v) : (dl ? S('value', v, S('b-delta', dl)) : V(v)));

  function ic(id, cls = 'ic') {
    const sh = (ICONS[id] || '').split(';').filter(Boolean).map(t => {
      const k = t[0], r = t.slice(1);
      if (k === 'p') return pth(r);
      const a = r.split(',');
      return k === 'c' ? cir(a[0], a[1], a[2], a[3] && { fill: 'currentColor' })
        : svg('rect', { x: a[0], y: a[1], width: a[2], height: a[3], rx: a[4] });
    });
    return svg('svg', { class: cls, width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.7, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, ...sh);
  }

  const stamp = () => svg('svg', { class: 'stamp', viewBox: '0 0 16 21', width: 16, height: 21 },
    pth('M2.5 2 12 .5Q14.5 0 14.6 2.5L16 17q.1 2-2 2.2L4 20.6q-2 .3-2.3-2L0 4q-.2-1.6 2.5-2Z', 0, 0, { fill: '#C6F135' }),
    pth('m9 4.3 2.4-.3-4 12.8L5 17Z', 0, 0, { fill: '#0C0E12' }));

  function rad(nm, os, sl, pf, cls = 'choices') {
    return h('div', cls, { role: 'radiogroup', ...al(nm) }, ...os.map((o, i) => {
      const ck = sl === o;
      const dot = pf === 'vote' ? svg('svg', { viewBox: '0 0 16 16' },
        cir(8, 8, 6, { stroke: 'currentColor', fill: 'none' }), ck && cir(8, 8, 3.5, { fill: 'currentColor' })) : null;
      return btn(`${pf}${i}`, '', { role: 'radio', 'aria-checked': ck, tabindex: (sl || os[0]) === o ? 0 : -1 }, dot, o);
    }));
  }
  const rTab = (nm, os, sl, pf) => rad(nm, os, sl, pf, 'radio');

  const gw = () => { const rw = root.getBoundingClientRect?.().width || document.body?.getBoundingClientRect?.().width || 860, w = rw > 0 ? min(860, rw) : 700; return max(230, round(w - (w <= 355 ? 24 : w <= 590 ? 32 : 48))); };
  const rCtx = () => {
    try {
      const xs = [`ForkOps: ${m.pkg}`, m.mL || m.pr];
      if (m.engine === 'mbr_qbr' && m.mbr) {
        const s = m.mbr.sc;
        xs.push(scr, `won=${$(s.closed_won)}`, s.attainment_pct != null && `${fmtPct(numOpt(s.attainment_pct))} of plan`);
      } else if (m.engine === 'play_calling' && m.pc) {
        const s = m.pc.s;
        xs.push(scr, `${num(s.active_play_count)} plays`, `risk=${$(s.dollars_at_risk)}`, `upside=${$(s.upside_dollars)}`);
      } else {
        xs.push(m.tier, scr, m.an && `call=${$(m.an.ml)}`, m.ml.p50 != null && `p50=${$(m.ml.p50)}`, m.lk && 'locked');
      }
      updC?.(xs.filter(Boolean).join(' · '));
    } catch {}
  };

  const flagTitle = () => (inM ? LBL_ML : (m.engine === 'human_forecast' ? 'Human forecast'
    : (m.engine === 'mbr_qbr' ? (m.mbr?.cad === 'mbr' ? 'Monthly review' : 'Quarterly review')
      : (m.engine === 'play_calling' ? 'Play calling' : LBL_FC))));
  const actMbrScn = () => m.actS || (m.mbr ? `${m.mbr.st === 'in_flight' ? 'in_flight' : 'last'}_${m.mbr.cad}` : '');
  const backHomeLbl = () => (m.engine === 'mbr_qbr' ? 'Back to review' : (m.engine === 'play_calling' ? 'Back to plays' : LBL_BF));

  function mast() {
    if (isHome()) {
      const ttl = selPkg ? btn('flows', 'flag-btn', al('Switch ForkOps view'), flagTitle(), ic('down')) : flagTitle();
      return D('mast between', D('flex flag', stamp(), ttl, m.mL && S(`${K_MT} long`, m.mL), m.mS && S(`${K_MT} short`, m.mS)),
        FL(m.due && m.engine !== 'mbr_qbr' && m.engine !== 'play_calling' && btn('schedule', 'time-link', al('View schedule'), D('flex deadline', ic('clock'), m.due)), ib('options', 'More options', 'more')));
    }
    return D('mast between', act(K_BK, stack.length ? stack[stack.length - 1][8] : pageLbl(homeScr()), K_BK, K_BK),
      FL(m.mL && S(K_MT, m.mL), ib(K_HM, 'Close', 'close')));
  }

  const ticks = (w, cols, bFn) => {
    const X = p => round(((w - 4) * p) / 100) + 2, nT = w < 450 ? 60 : 100;
    return [X, cols.map((col, b) => {
      let d = '';
      for (let i = 0; i < nT; i++) { const p = ((i + 0.5) / nT) * 100; if (bFn(p) === b) { const v = i % 5 === 0 ? 11 : 8; d += `M${X(p)} ${21 - v}v${v * 2}`; } }
      return d && pth(d, vr(col), w < 450 ? 2.2 : 3, { fill: 'none', 'stroke-linecap': 'round' });
    })];
  };

  function meter(n) {
    const call = n.cs[VIEW_ORDER[sc] ?? 1] ?? n.ml, hq = n.q > 0, rVal = hq ? n.q : n.cs[2];
    const den = max(rVal, call, n.p50, n.w, 1) * 1.06, at = v => max(1.5, min(98.5, (v / den) * 100));
    const won = at(n.w), mid = at(n.p50), cP = at(call), qP = at(rVal), w = gw(), wGo = m.won.length ? 'won_deals' : 'compare';
    const [X, els] = ticks(w, ['won', 'ink', 'track'], p => (p <= won ? 0 : (p < cP ? 1 : 2)));
    const wX = X(won), qX = X(qP), cxP = X(cP), mX = X(mid);
    if (n.w > 0) els.push(gHit(wGo, `Won · ${$(n.w)}${m.won.length ? ` (${pl(m.won.length, 'deal')})` : ''}`, won / 2, zRect(0, max(18, wX))));
    if (cxP > wX + 6) els.push(gHit('compare', `Call to-go · +${$(max(0, call - n.w))} still to close`, (won + cP) / 2, zRect(wX, cxP - wX)));
    if (w > cxP + 8) els.push(gHit('compare', hq ? (n.q > call ? `Gap to quota · ${$(n.q - call)}` : `Above quota · +${$(call - n.q)}`) : `Best case headroom · +${$(max(0, n.cs[2] - call))}`, (cP + 100) / 2, zRect(cxP, w - cxP)));
    if (hq) els.push(gHit('compare', `Quota · ${$(n.q)}`, qP, dsh(qX, abs(cxP - qX) < 8 ? 3 : 6, abs(cxP - qX) < 8 ? 34 : 29), hRect(qX - 10, 20)));
    if (n.p50 > 0) els.push(gHit('compare', `Model · ${$(n.p50)}`, mid, cir(mX, 13, 11, { fill: vr(K_MD), class: 'g-halo' }), vln(mX, 12, 26, 'paper', 5), vln(mX, 13, 25, K_MD, 1.5), svg('g', { class: 'g-mark' }, dia(mX, 8, 5, vr('paper'))), hRect(mX - 12, 24)));
    els.push(gHit('compare', `Call · ${$(call)}`, cP, vln(cxP, 5, 30, 'ink', 2), svg('g', { class: 'g-mark' }, tri(cxP, 9)), hRect(cxP - 12, 24)));
    const marks = [
      ...(n.p50 > 0 ? [[mid, K_MD, $(n.p50), K_MD]] : []),
      [qP, '', $(rVal), hq ? 'quota' : 'best case'],
    ].sort((a, b) => a[0] - b[0]);
    const rightM = marks.pop(), midM = marks[0], loC = w < 450 ? 44 : 36, hiC = w < 450 ? 60 : 72;
    return gauge('Compare forecast vs plan', w, els,
      tklB(wGo, 't-l good', 0, V($(n.w)), hq ? `won · ${round((n.w / n.q) * 100)}%` : 'won'),
      midM && tklB('compare', cx('center', midM[1]), `left:${max(loC, min(hiC, midM[0]))}%`, V(midM[2]), midM[3]),
      rightM && tklB('compare', cx('t-r', rightM[1]), 0, V(rightM[2]), rightM[3]));
  }

  function applyDeals(items, st) {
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
  }

  function dSortTabs(key, st) {
    return h('div', 'radio', { role: 'radiogroup', ...al('Sort deals') }, ...DSORTS[key].map(([c, lb]) => {
      const ck = st.by === c;
      return btn(`dsort:${key}:${c}`, '', { role: 'radio', 'aria-checked': ck, tabindex: ck ? 0 : -1 }, `${lb}${ck ? (st.dir < 0 ? ' ↓' : ' ↑') : ''}`);
    }));
  }

  function dealParts(key, items, rowFn, capN, expK, emptyTxt, capD = false) {
    const st = df[key], [flt, sumA] = applyDeals(items, st), hasF = !!(st.q || st.rep);
    const lim = exp[expK] || flt.length <= capN ? flt : flt.slice(0, capN);
    const rows = lim.length ? lim.map(rowFn) : [nt(hasF ? 'No deals match this filter.' : emptyTxt)];
    const cnt = hasF ? `${flt.length} of ${items.length} · ${$(sumA)}` : `${pl(items.length, 'deal')}${items.length ? ` · ${$(sumA)}` : ''}`;
    const mLbl = capD && !hasF ? `${flt.length} on docket` : flt.length;
    return [rows, cnt, flt.length > capN && !exp[expK] ? moreB(true, expK, mLbl) : null, hasF];
  }

  function dealBar(key, items, ph, cntTxt, hasF) {
    const st = df[key], rMap = new Map();
    for (const d of items) if (d.p) rMap.set(d.p, (rMap.get(d.p) || 0) + 1);
    const reps = [...rMap.keys()].sort((a, b) => a.localeCompare(b));
    return D('deal-ctrl',
      D('deal-qbar', inp(`dq:${key}`, st.q, ph, 60, ph),
        reps.length > 1 && sel(`drep:${key}`, [['', 'All reps'], ...reps.map(r => [r, `${r} (${rMap.get(r)})`])], st.rep, 'Filter by rep')),
      D('deal-sbar', dSortTabs(key, st),
        FL(S(`${K_MT} deal-count`, cntTxt), hasF && sAct(`dclear:${key}`, 'Clear', '', 'small'))));
  }

  const on = (el, evs) => { for (const k in evs) el.addEventListener(k, evs[k]); };
  const sA = (n, o) => { for (const k in o) n.setAttribute(k, '' + o[k]); return n; };
  const sTxt = (x, y, t, cls = '', c = 'ink', an = 'middle') => { const n = svg('text', { x, y, class: cls, fill: vr(c), 'text-anchor': an }); n.textContent = t; return n; };
  const mlP = (d, c, w = 1, a) => pth(d, vr(c), w, { fill: 'none', ...(a || {}) });
  const mlL = (x, y, X, Y, c = 'track', t = 1, a) => mlP(`M${x} ${y}L${X} ${Y}`, c, t, a);
  const mlDia = (x, y, r = 6) => pth(`M${x} ${y - r}l${r} ${r}-${r} ${r}-${r}-${r}Z`, vr('paper'), 1.5, { fill: vr(K_MD) });

  function mlCurve(pts) {
    const sl = pts.slice(1).map(([x, y], i) => (y - pts[i][1]) / (x - pts[i][0] || 1));
    const tg = pts.map((_, i) => { const a = sl[i - 1], b = sl[i]; return a * b > 0 ? (2 * a * b) / (a + b) : 0; });
    const f = x => x.toFixed(2);
    return pts.slice(1).reduce((cmd, [x, y], i) => {
      const [xx, yy] = pts[i], dx = (x - xx) / 3;
      return `${cmd}C${[xx + dx, yy + dx * tg[i], x - dx, y - dx * tg[i + 1], x, y].map(f).join(' ')}`;
    }, `M${pts[0].map(f).join(' ')}`);
  }

  function dismissMlMenu(fb = false) {
    if (!mlMenu) return;
    const { list, b } = mlMenu;
    mlMenu = null; list.remove(); b.setAttribute('aria-expanded', 'false');
    if (fb) b.focus?.({ preventScroll: true });
  }

  function mlView(base) {
    const ml = m.ml, vis = ml.dist?.vis;
    if (vis) { const pk = base ? vis.baseline : (vis.open || vis.baseline); if (pk) return pk; }
    const cc = base && ml.hc ? max(0, num(ml.cc)) : 0, expV = base && ml.hc ? num(ml.cp) : num(ml.p50);
    const p10V = base && ml.hc && ml.cp10 != null ? ml.cp10 : num(ml.p10, ml.w), p90V = base && ml.hc && ml.cp90 != null ? ml.cp90 : num(ml.p90, expV);
    const openV = ml.wo != null ? num(ml.wo) : max(0, num(ml.p50) - ml.w), qV = ml.q > 0 ? ml.q : null;
    const sh = { won: $(ml.w), expected: $(expV), open: $(openV), new: $(cc), left: $(max(0, expV - ml.w)), p10: $(p10V), p90: $(p90V), pipe: $(ml.op) };
    const rt = max(p90V, expV, qV || 0, ml.w, 1) * 1.018, pos = {};
    [['won', ml.w], ['mean', expV], ['p10', p10V], ['p90', p90V], ['quota', qV || 0]].forEach(([k, v]) => { pos[k] = max(0, min(1, v / rt)); });
    return {
      kind: 'none', scenario: base ? 'Forecast' : 'Open deals only', short: sh, display: sh,
      deals: pl(max(m.ds.length, num(ml.oc)), 'deal'), wins: pl(max(m.won.length, num(ml.wc)), 'deal'),
      gauge: { positions: pos, quota: qV ? $(qV) : null, quota_long: qV ? $(qV) : null, gap: qV ? $(abs(qV - expV)) : null, gap_above: qV != null && qV > expV, hit: null },
      chart: { p10: 0, mean: 0.5, p90: 1, quota: null }, slices: [],
    };
  }

  function mlGauge(d, base) {
    const s = d.short, v = d.display, g = d.gauge, p = g.positions, w = gw(), mob = w < 530, hasQ = !!g.quota;
    const X = k => 3 + num(p[k]) * (w - 6), a = X('won'), b = X('mean'), lo = X('p10'), hi = X('p90'), q = X('quota');
    const zn = (goK, cls, lbl, ...c) => btn(goK, `zone ${cls}`, { ...al(lbl), 'data-z': cls }, ...c);
    const won = zn('won_deals', 'bank', `${v.won} won${d.wins ? `. See ${d.wins}` : ''}`, V(s.won), B('won'));
    const left = b > a + 8 ? zn('range', 'add', `${v.left} still to close. See sources`, V(`+${s.left}`), B('still to close')) : null;
    const qAnchored = hasQ && q <= w - (mob ? 96 : 130);
    const plan = hasQ ? zn('range', cx('plan', qAnchored ? 'is-anchored' : ''), `${g.quota_long} quota`, V(g.quota), S('thin-hide', 'quota')) : null;
    const rng = btn('range', 'rLbl', { ...al(`Explore landing range, ${v.p10} to ${v.p90}`), 'data-z': 'range' }, '80% likely range', V(`${s.p10}–${s.p90}`), ic(K_CV));
    const desc = D('gread');
    desc.hidden = true;
    const art = svg('svg', { class: 'scale', viewBox: `0 0 ${w} 86`, width: w, height: 86 });
    const tot = Math.floor((w - 6) / (mob ? 5.5 : 6.4)), mks = ['', ''];
    for (let i = 0; i < tot; i++) {
      const x = 3 + ((i + 0.5) * (w - 6)) / tot;
      if (x > b - 3 || abs(x - a) < 2.2) continue;
      const u = i % 5 === 0 ? 10 : 7;
      mks[x < a ? 0 : 1] += `M${x.toFixed(1)} ${37 - u}v${u * 2}`;
    }
    const guide = mlL(0, 70, max(0, lo - 7), 70, K_MD, 1, { opacity: 0.38 });
    const ndl = svg('g', { class: 'needle', opacity: 0 }, mlL(0, 26, 0, 49, 'paper', 4), mlL(0, 24, 0, 50, K_MD, 1.5), cir(0, 24, 2.5, { fill: vr(K_MD) }));
    art.append(...[
      mks[0] && mlP(mks[0], 'won', mob ? 2.5 : 3), mks[1] && mlP(mks[1], 'ink', mob ? 2.2 : 2.8),
      a > 5 && mlL(a, 24, a, 50, 'won', 1.4), hasQ && mlL(q, 26, q, 54, 'muted', 1.4, { 'stroke-dasharray': '2 3' }),
      guide, svg('rect', { x: lo, y: 64, width: max(2, hi - lo), height: 12, fill: vr('tint') }),
      mlL(lo, 62, lo, 78, K_MD, 1.4), mlL(hi, 62, hi, 78, K_MD, 1.4), mlL(b, 36, b, 77, K_MD, 1.5), mlDia(b, 37, 7), ndl,
    ].filter(Boolean));
    const z = h('div', 'ms', { role: 'group', ...al('Closed won, revenue still to close and the 80% likely range') }, art, won, left, plan, rng, desc);
    const qPos = qAnchored ? max(mob ? 116 : 152, min(w - (mob ? 76 : 108), q)) : w;
    if (qAnchored) z.style.setProperty('--qpos', `${round(qPos)}px`);
    let ctr = max(mob ? 142 : 172, min(hasQ && !qAnchored ? w - (mob ? 112 : 162) : w - 82, mob ? (hasQ ? w * 0.526 : w * 0.61) : (a + b) / 2));
    if (qAnchored && abs(ctr - qPos) < (mob ? 105 : 148)) {
      const rightGap = w - qPos, leftGap = qPos - max(a, 96);
      ctr = rightGap >= leftGap
        ? min(w - (mob ? 84 : 112), max(qPos + (mob ? 108 : 148), (qPos + max(b, qPos + 120)) / 2))
        : max(mob ? 132 : 164, min(qPos - (mob ? 108 : 148), (a + qPos) / 2));
    }
    z.style.setProperty('--add', `${round(ctr)}px`);
    let key = '', last = null;
    const align = () => {
      const ew = (desc.hidden ? rng : desc).offsetWidth || 0, edge = ew > 0 ? ew + 12 : min(lo - 7, mob ? 225 : 268);
      const stacked = ew > 0 ? lo < ew + 18 : lo < (mob ? 205 : 250);
      z.classList.toggle('is-stacked', stacked);
      guide.setAttribute('d', `M${min(lo - 7, edge)} 70H${max(0, lo - 7)}`);
      guide.style.visibility = stacked || edge > lo - 11 ? 'hidden' : 'visible';
    };
    view?.requestAnimationFrame?.(align); document.fonts?.ready?.then?.(align); align();
    const clear = () => {
      key = ''; desc.hidden = true; rng.style.opacity = ''; ndl.setAttribute('opacity', 0);
      last?.removeAttribute('data-current'); last = null;
      if (activeClr === clear) activeClr = null;
      align();
    };
    const area = (x, y) => (y < 23 ? (hasQ && (qAnchored ? abs(x - qPos) <= 58 : x > w - (mob ? 81 : 115)) ? 'plan' : (x < a ? 'bank' : 'add'))
      : (y >= 54 ? (x >= lo - 8 && x <= lo + 8 ? 'p10' : (x >= hi - 8 ? 'p90' : (abs(x - b) < 9 ? 'mean' : 'range')))
        : (hasQ && abs(x - q) <= 10 ? 'plan' : (abs(x - b) < 11 ? 'mean' : (x > b ? (hasQ && x < q ? 'gap' : 'range') : (x < a ? 'bank' : 'add'))))));
    const read = (k, x) => {
      if (activeClr && activeClr !== clear) activeClr();
      activeClr = clear;
      sA(ndl, { opacity: k === 'bank' || k === 'add' || k === 'gap' ? 1 : 0, transform: `translate(${max(2, min(w - 2, x))},0)` });
      if (k === key) return;
      key = k; last?.removeAttribute('data-current');
      last = { bank: won, add: left, plan }[k] || null;
      last?.setAttribute('data-current', '');
      const hn = base && m.ml.hc;
      const ch = {
        bank: [B('Won'), V(v.won), d.wins && `· ${d.wins}`],
        add: hn ? [V(v.left), '=', V(v.open), 'open +', V(v.new), 'new'] : [V(v.open), 'from open deals'],
        mean: [B('Expected'), V(v.expected)],
        p10: [B('P10'), '· 90% chance ≥', V(v.p10)],
        p90: [B('P90'), '· 10% chance ≥', V(v.p90)],
        plan: [B('Quota'), V(g.quota_long), g.hit && `· ${g.hit} hit`],
        gap: [V(g.gap), g.gap_above ? 'above forecast to hit quota' : 'above quota'],
        range: [V(`${v.p10} – ${v.p90}`)],
      };
      rng.style.opacity = '0'; desc.hidden = false;
      desc.replaceChildren(...(ch[k] || ch.range).filter(Boolean));
      if (k === 'add' && hn && desc.offsetWidth > 0 && desc.offsetWidth > lo - 7) desc.replaceChildren(V(v.left), '=', V(v.open), '+', V(v.new));
      align();
    };
    const pt = e => {
      const r = z.getBoundingClientRect?.() || { left: 0, top: 0 }, x = e.clientX - r.left, y = e.clientY - r.top, t = e.target?.closest?.('button[data-z]');
      return [t && y < 22 ? t.dataset.z : area(x, y), x];
    };
    const mv = e => { if (e.pointerType !== 'touch') read(...pt(e)); };
    on(z, {
      pointermove: mv, pointerenter: mv, pointerleave: clear, focusout: clear,
      focusin: e => {
        const k = e.target?.dataset?.z;
        if (!k) return;
        let vis = true;
        if (view?.getComputedStyle && e.target.matches) try { vis = e.target.matches(':focus-visible'); } catch {}
        if (vis) read(k, { bank: a / 2, add: ctr, plan: q, range: b }[k] ?? b);
      },
    });
    z.addEventListener('click', e => { if (!e.detail) return; e.stopPropagation(); const [k] = pt(e); clear(); go(k === 'bank' ? 'won_deals' : 'range', false); }, true);
    return z;
  }

  function mlBuildTree(d, base, mX, w, spikes) {
    const s = d.short, srcs = [['won_deals', s.won, 'Won', d.wins, 'good'], ['odds', `+${s.open}`, 'From open', d.deals, ''], !spikes && base && m.ml.hc && ['new_deals', `+${s.new}`, 'From new', 'Create & close', K_MD]].filter(Boolean);
    const tr = svg('svg', { viewBox: `0 0 ${w} 49`, width: w, height: 49 }), mid = w / 2, x0 = (w * 0.5) / srcs.length, xL = (w * (srcs.length - 0.5)) / srcs.length;
    tr.append(
      mlP(`M${mX} 0 C${mX} 16 ${mid} 4 ${mid} 19`, 'track'),
      mlP(`M${x0} 48 V37 Q${x0} 29 ${x0 + 8} 29 H${mid - 44} M${mid + 44} 29 H${xL - 8} Q${xL} 29 ${xL} 37 V48`, 'track'),
      sTxt(mid, 33, 'How it’s built', 'cap', 'muted'),
      ...(srcs.length === 3 ? [mlL(mid, 40, mid, 48)] : []),
    );
    return D('mlb', tr, D('mlbr', ...srcs.map(([gk, v, t, sb, st]) => btn(gk, 'mlsrc', al(`${t} ${v}, ${sb}. View details`), V(v, st), S('mlsl', t, ic(K_CV)), S('mlss', sb)))));
  }

  function mlRange(d, base) {
    const spikes = d.kind === 'spikes', g = d.gauge, hasQ = !!g.quota, sls = d.slices;
    const w = gw(), sm = w < 530, rm = sm ? 116 : 145, y = 40 + rm, H = y + 59, X = x => 3 + x * (w - 6);
    const lo = X(d.chart.p10), hi = X(d.chart.p90), mX = X(d.chart.mean);
    const lead = D('mlo'), det = D('mls'), ro = h('div', 'mlrd', { 'aria-live': 'polite', 'aria-atomic': 'true' }, lead, det);
    const hint = S('mlh', ic('drag'), S('showHint', 'Drag for odds'), S('shortHint', 'Scrub'));
    const rst = h('button', 'mlrs', { type: 'button', ...al('Reset selection') }, ic('restore'), 'Reset');
    rst.hidden = true;
    const topbar = D('mlr', H2('Where the quarter could land'), hint, rst);
    if (d.kind === 'none' || !sls.length) {
      lead.replaceChildren(B(d.short.expected), 'projected for the period.');
      det.replaceChildren('All projected revenue is already closed won.');
      return D('', topbar, ro, mlBuildTree(d, base, w / 2, w, true));
    }
    const art = svg('svg', { class: 'chart', width: w, height: H, viewBox: `0 0 ${w} ${H}` });
    const plot = h('div', 'mlp', { role: 'slider', tabindex: 0, ...al(spikes ? 'Inspect each possible landing' : 'Inspect outcomes by threshold'), 'aria-valuemin': 0, 'aria-valuemax': sls.length - 1, 'aria-orientation': 'horizontal' }, art);
    const cid = `fo-ml-${++svgUid}-`, url = s => `url(#${cid}${s})`, defs = svg('defs');
    const px = sls.map(v => [X(v.x), y - v.h * rm]), anc = svg('g'), slG = svg('g', { visibility: 'hidden' }), ndl = svg('g');
    let pMk = null, bOd = null, sBx = null;
    art.append(defs);

    if (!spikes) {
      const dp = mlCurve([[3, px[0][1]], ...px, [w - 3, px[px.length - 1][1]]]), ar = `${dp}L${w - 3} ${y}H3Z`;
      const gt = (nm, l, r) => svg('clipPath', { id: cid + nm }, svg('rect', { x: l, y: 0, width: max(0, r - l), height: y + 1 }));
      const fl = (c, op = 1) => pth(ar, 0, 0, { fill: vr(c), opacity: op });
      defs.append(gt('in', lo, hi), svg('clipPath', { id: `${cid}ar` }, pth(ar)));
      const gap = sm ? 53 : 66, mid = (lo + hi) / 2;
      art.append(...[
        sTxt(lo / 2, 17, sm ? '10%' : '10% below', 'cap', 'muted'),
        sTxt(mid, 17, '80% likely range', 'mid', K_MD),
        sTxt((hi + w) / 2, 17, sm ? '10%' : '10% above', 'cap', 'muted'),
        mid - lo > gap + 6 && mlP(`M${lo} 18v-2q0-4 4-4H${mid - gap}M${hi} 18v-2q0-4-4-4H${mid + gap}`, K_MD, 1, { opacity: 0.54 }),
        fl('stone'), mlP(dp, 'track', 1.5),
        svg('g', { 'clip-path': url('in') }, fl('tint'), mlP(dp, K_MD, 2.2)),
        mlL(lo, 23, lo, y + 5, K_MD, 1, { 'stroke-dasharray': '2 3', opacity: 0.66 }),
        mlL(hi, 23, hi, y + 5, K_MD, 1, { 'stroke-dasharray': '2 3', opacity: 0.66 }),
      ].filter(Boolean));
      if (hasQ && d.chart.quota != null) {
        const xq = X(d.chart.quota), nearM = abs(xq - mX) < 55;
        defs.append(gt('qt', xq, w));
        pMk = svg('g', 0, svg('g', { 'clip-path': url('qt') }, fl('won', 0.22), mlP(dp, 'won', 2)));
        const sd = w - xq < (sm ? 53 : 102) ? 'end' : 'start', lx = sd === 'end' ? xq - 7 : (xq > hi - 40 && xq < hi + 6 ? hi + 6 : xq + 7);
        pMk.append(mlL(xq, 34, xq, y, 'won', 1.5, { 'stroke-dasharray': '2 4' }), cir(xq, 34, 3, { fill: vr('won') }), sTxt(lx, nearM ? 52 : 38, g.quota + (sm ? '' : ' quota'), 'tick', 'won', sd));
        art.append(pMk);
      } else if (hasQ && d.chart.quota_below) {
        pMk = svg('g', 0, sTxt(6, 36, `← ${g.quota} quota below range`, 'tick', 'won', 'start'));
        art.append(pMk);
      }
      bOd = svg('rect', { x: 0, y: 0, width: 1, height: y, fill: vr(K_MD), opacity: 0.19 });
      sBx = svg('rect', { x: 0, y: 0, width: 1, height: y, fill: vr(K_MD), opacity: 0.64 });
      slG.append(svg('g', { 'clip-path': url('ar') }, bOd, sBx));
      anc.append(mlL(mX, 32, mX, y + 4, K_MD, 1.5), mlDia(mX, 32, 6.7));
      [[max(52, min(lo, mX - (sm ? 52 : 68))), d.short.p10, sm ? 'P10' : 'P10 · Downside', 0], [mX, d.short.expected, 'Expected', 1], [min(w - 52, max(hi, mX + (sm ? 52 : 68))), d.short.p90, sm ? 'P90' : 'P90 · Upside', 0]].forEach(([tx, tv, tl, em]) => {
        anc.append(sTxt(tx, y + 24, tv, em ? 'mean' : 'pNum', em ? K_MD : 'ink'), sTxt(tx, y + 42, tl, 'cap', em ? K_MD : 'muted'));
      });
    } else {
      sls.forEach((sl, i) => {
        const [sx, sy] = px[i];
        art.append(mlL(sx, sy + 5, sx, y - 1, 'tint', sm ? 10 : 14), cir(sx, sy, 5, { fill: vr(K_MD) }), sTxt(sx, sy - 13, sl.chance, 'pNum', K_MD), sTxt(sx, y + 23, sl.compact, 'pNum'), ...(sl.outcome ? [sTxt(sx, y + 41, sl.outcome, 'cap', 'muted')] : []));
      });
      anc.append(mlL(mX, 48, mX, y, K_MD, 1.4, { 'stroke-dasharray': '2 4' }), mlDia(mX, 47, 6), sTxt(mX, 17, d.short.expected, 'mean', K_MD), sTxt(mX, 33, 'Mean', 'cap', 'muted'));
    }
    slG.append(ndl); art.append(mlL(3, y, w - 3, y, 'track'), anc, slG);

    let cur = null, pin = false, hld = false;
    const defI = spikes ? min(1, sls.length - 1) : max(0, sls.findIndex(sl => sl.b >= (d.chart.quota ?? d.chart.mean)));
    const utter = el => Array.from(el.childNodes, c => c.textContent).join(' ');
    const baseSub = () => (base && m.ml.hc ? `Includes ${d.short.new} from new deals expected to close this quarter.` : 'Only deals already open can add to won revenue.');

    const rest = () => {
      cur = null; rst.hidden = true; hint.hidden = false; slG.setAttribute('visibility', 'hidden'); pMk?.setAttribute('opacity', 1);
      if (spikes) {
        const sc0 = d.spikes_copy || { lead_em: `${sls.length} possible finishes`, lead_rest: `from ${d.deals}.`, detail: `${d.short.expected} is the average.` };
        lead.replaceChildren(B(sc0.lead_em), sc0.lead_rest); det.replaceChildren(sc0.detail);
      } else if (hasQ && g.hit) {
        lead.replaceChildren(h('b', 'good', 0, g.hit), 'chance of hitting the', V(g.quota), 'quota.');
        det.replaceChildren(d.chart.quota != null ? 'The green tail shows outcomes at or above quota.'
          : (d.chart.quota_below ? `Every simulated outcome exceeds the ${g.quota} quota.` : baseSub()));
      } else {
        lead.replaceChildren(h('b', K_MD, 0, '80% likely'), 'between', V(d.short.p10), 'and', V(d.short.p90));
        det.replaceChildren(baseSub());
      }
      sA(plot, { 'aria-valuenow': defI, 'aria-valuetext': `${utter(lead)} ${utter(det)}` });
    };
    const clear = () => { pin = false; hld = false; rest(); if (activeClr === clear) activeClr = null; };
    const inspect = i => {
      if (i < 0 || i >= sls.length || cur === i) return;
      if (activeClr && activeClr !== clear) activeClr();
      activeClr = clear; cur = i;
      const sl = sls[i], x = X(sl.a), rX = X(sl.b), [cx, cy] = px[i];
      pMk?.setAttribute('opacity', 0); slG.setAttribute('visibility', 'visible'); hint.hidden = true; rst.hidden = false;
      ndl.replaceChildren(...(!spikes
        ? (sA(bOd, { x, width: max(0, w - 3 - x) }), sA(sBx, { x, width: max(1, rX - x) }), [mlL(x, 29, x, y, 'ink', 1.3), cir(cx, cy, 4.8, { stroke: vr('paper'), 'stroke-width': 2, fill: vr('ink') })])
        : [mlL(cx, cy + 4, cx, y - 2, K_MD, sm ? 10 : 14), cir(cx, cy, 6, { fill: vr('ink'), stroke: vr('paper'), 'stroke-width': 1.5 })]));
      if (!spikes && !i) lead.replaceChildren(B(sl.odds), 'of outcomes, including the lower tail.');
      else lead.replaceChildren(h('b', K_MD, 0, sl.odds), 'chance of at least', V(sl.threshold));
      det.replaceChildren(V(sl.label), '·', B(sl.chance), spikes ? 'exactly' : 'in slice');
      sA(plot, { 'aria-valuenow': i, 'aria-valuetext': `${sl.odds} at or above ${sl.threshold}, ${sl.chance} in ${sl.label}` });
    };
    const lkp = e => { const r = plot.getBoundingClientRect?.(), p = r && r.width > 0 ? (e.clientX - r.left - 3) / (w - 6) : 0.5, i = sls.findIndex(sl => p < sl.b); return i < 0 ? sls.length - 1 : i; };
    rst.addEventListener('click', clear);
    const t0 = Date.now(), mvP = e => { if (hld || (!pin && e.pointerType !== 'touch' && Date.now() - t0 > 150)) inspect(lkp(e)); };
    on(plot, {
      pointerdown: e => { if (e.button != null && e.button !== 0) return; hld = true; pin = false; try { plot.setPointerCapture?.(e.pointerId); } catch {} inspect(lkp(e)); },
      pointermove: mvP,
      pointerup: e => { if (hld) { inspect(lkp(e)); hld = false; pin = true; } },
      pointerleave: () => { if (cur != null && !hld && !pin) clear(); },
      pointercancel: clear,
      keydown: e => {
        const hr = cur ?? defI, v = { ArrowLeft: hr - 1, ArrowDown: hr - 1, ArrowRight: hr + 1, ArrowUp: hr + 1, Home: 0, End: sls.length - 1, Enter: hr, ' ': hr }[e.key];
        if (v != null) { e.preventDefault(); e.stopPropagation(); pin = true; inspect(min(sls.length - 1, max(0, v))); }
      },
    });
    rest();
    return D('', topbar, ro, plot, mlBuildTree(d, base, mX, w, spikes));
  }

  function dots() {
    const nT = max(1, m.ct.tot), nS = max(0, min(nT, m.ct.sub - m.ct.st)), nW = max(0, min(nT - nS, m.ct.ov + m.ct.st));
    let tot = nT, sub = nS, wrn = nW;
    if (nT > 12) {
      tot = 7;
      sub = nS <= 0 ? 0 : (nS >= nT ? 7 : max(1, min(6, round((nS / nT) * 7))));
      const rem = 7 - sub, pnd = max(0, nT - nS - nW);
      wrn = nW <= 0 || rem <= 0 ? 0 : (pnd === 0 ? rem : max(1, min(rem > 1 ? rem - 1 : rem, round((nW / nT) * 7))));
    }
    const sw = 10 + (tot - 1) * 12, els = [pth(`M5 7h${max(0, (tot - 1) * 12)}`, vr('line'))];
    if (sub > 1) els.push(pth(`M5 7h${(sub - 1) * 12}`, vr('won')));
    for (let i = 0; i < tot; i++) {
      const c = 5 + i * 12;
      els.push(i < sub ? cir(c, 7, 4.5, { fill: vr('won') })
        : cir(c, 7, 4.2, { fill: vr('paper'), stroke: vr(i < sub + wrn ? 'watch' : 'track'), 'stroke-width': 1.5 }));
    }
    return svg('svg', { width: sw, height: 14, viewBox: `0 0 ${sw} 14` }, ...els);
  }

  const rNote = (p10, med, p90, sh, oc, ts) => ((sh === 'binary' || sh === 'lumpy') && oc && p10 != null && p90 != null
    ? nt(`${cap(sh)} book (${oc} open${ts != null ? ` · top deal ${round(ts)}%` : ''}): range ${$(p10)}–${$(p90)}${med != null ? `, median ${$(med)}` : ''}.`) : null);

  const rollSub = (n, flat) => {
    const base = n.cr && (n.sub || n.ass)
      ? `${n.st ? 'Stale' : (n.late ? 'Submitted late' : (n.sub ? 'Submitted' : 'Assessed'))} · ${abs(n.od) >= 1 ? `${$s(n.od)} judgment` : 'Matching team'}`
      : (n.cr && n.ct > 0 ? `${n.sl} · ${n.sb}/${n.ct} in` : (flat ? `${n.rl} · ${n.sl}` : n.sl));
    return m.engine === 'forecast_call' && n.focus && !flat ? `${base} · ${n.focus}` : base;
  };

  function rDeal(d, ed, dv = null, list = []) {
    const log = ed && list.length > 1 ? list.filter(x => vds[x.id]?.v).length : 0;
    const warnC = highConc(d.f, d.cpct);
    return SEC('block deal',
      ed && list.length > 1 && D('deal-nav between wrap',
        S(K_MT, `${dIdx + 1} of ${list.length} · ${d.t}${log ? ` · ${log} logged` : ''}`),
        FL(ib('dprev', 'Prev deal', K_BK, { disabled: !dIdx }), ib('dnext', 'Next deal', 'right', { disabled: dIdx >= list.length - 1 }))),
      D('between', h('h3', '', 0, d.t), V($(d.a))),
      FCT(S('', `${d.sh} · ${d.sg}`), S('', `Close ${d.cl}`), S('', `CRM · ${d.cr}`), S(K_MD, `${d.od} win odds`)),
      P(d.f, warnC ? 'note warn-note' : ''),
      ...(ed ? [D('form-label', 'Your verdict'), rad('Deal verdict', VERDICTS, dv?.v || '', 'vote'), inp('why', dv?.why || '', 'Deal note (optional)', 240)]
        : [d.v && nt(`Verdict: ${d.v}${d.vn ? ` — ${d.vn}` : ''}`)]));
  }

  function startEd(nk) {
    const n = by(nk) || m.an;
    if (!n) return;
    eKey = n.k; dIdx = 0;
    const sn = saved[n.k], fi = n.ins[0];
    dr = sn ? { ...sn } : { n0: toK(n.cs[0]), n1: toK(n.ml), n2: toK(n.cs[2]), note: n.nt || '', insight: fi?.note || '' };
    vds = {};
    edOf(n).forEach(d => { const sv = sn?.vs?.[d.id]; vds[d.id] = sv ? { ...sv } : { v: d.v || '', why: d.vn || '', dirty: false }; });
    iTag = sn ? (sn.tg || K_GN) : (fi?.tag || K_GN);
    dirty = false; clr();
  }

  function initSd(pre = 0) {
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
    sd = { pre, ti: s.title || 'Sales Forecast', cad: s.cadence || 'weekly', tz: s.timezone || m.tz || 'America/Chicago', fW: s.final_due_weekday ?? 2, fT: String(s.final_due_time_local || '17:00').slice(0, 5), ns, sm };
    sQ = ''; exp = {}; err = '';
  }

  function dDepths(ns) {
    const bk = new Map(ns.map(n => [n.k, n])), o = new Map();
    const dp = (k, sn = new Set()) => { if (o.has(k)) return o.get(k); if (sn.has(k)) return 0; sn.add(k); const p = bk.get(k)?.p, d = !p || !bk.has(p) ? 0 : dp(p, sn) + 1; o.set(k, d); return d; };
    ns.forEach(n => dp(n.k));
    return [o, bk];
  }

  function sdLayers(d) {
    const [dp] = dDepths(d.ns), b = new Map();
    d.ns.forEach(n => pushM(b, dp.get(n.k) || 0, n));
    return b;
  }

  function sdRows(d) {
    const [dp, bk] = dDepths(d.ns), ru = d.ns.filter(n => n.ru);
    const ord = [...d.ns].sort((a, b) => (dp.get(a.k) - dp.get(b.k)) || a.l.localeCompare(b.l)), cm = new Map();
    d.ns.forEach(n => { if (n.p) pushM(cm, n.p, n.k); });
    const q = lo(sQ), fl = q ? ord.filter(n => lo(`${n.l}\0${n.rl}\0${n.em}\0${bk.get(n.p)?.l || ''}`).includes(q)) : ord;
    const capR = !q && !exp.sallnodes && fl.length > 10;
    const els = (capR ? fl.slice(0, 10) : fl).map(n => {
      const ds = new Set([n.k]), st = [n.k];
      while (st.length) for (const c of cm.get(st.pop()) || []) if (!ds.has(c)) { ds.add(c); st.push(c); }
      const po = [...(n.ru ? [['', 'Top level']] : []), ...ru.filter(r => !ds.has(r.k)).map(r => [r.k, r.l])];
      return D('setup-row', inp(`sr:${n.k}`, n.rl, 'Level', 40), inp(`sn:${n.k}`, n.l, 'Name', 80), sel(`sp:${n.k}`, po, n.p || '', `Parent for ${n.l}`),
        dp.get(n.k) || n.p ? ib(`srm:${n.k}`, `Archive ${n.l}`, 'close') : S('', ''));
    });
    return [els.length ? els : [nt('No matching team members.')], ord.length, sQ ? `${fl.length} of ${ord.length}` : `${ord.length} people`, capR];
  }

  function nDraft(t) {
    const ir = !t.ru, p = t.l || 'Team member', fn = fw(p), td = t.ds[0], cut = m.da ? fmtCutoff(m.da, m.tz) : '5 PM CT';
    const lk = !!t.th, u = t.th || FALLBACK_CLAUDE_URL, lnk = lk ? u.replace(/^https:\/\//, '') : 'claude.ai/new · Week-1 link';
    const sb = ir && td ? `A quick check on ${td.t}` : `Your ${p} forecast`;
    const cp = ir && ch ? `${td ? `is ${fw(td.t)} still in? Confirm your` : 'confirm your forecast'} call in Claude by ${cut}.`
      : (ir ? `Using your ${$(t.w)} won. Confirm your call in Claude${td ? ` and ${fw(td.t)}` : ''}?`
        : `Review the ${p} roll-up in Claude and confirm before we lock?`);
    return [p, fn, sb, cp, cut, lnk, lk, ch ? `${fn}, ${cp} ${u} Reply STOP to opt out.` : `${sb}\n\nHi ${fn},\n\n${cp} We lock today at ${cut}.\n\n${u}`];
  }

  const SCR = {
    home() {
      const n = m.an;
      if (!n) return D('contents', hd('Forecast unavailable', 'No nodes in scope.'));
      const val = n.cs[VIEW_ORDER[sc] ?? 1] ?? n.ml, [dA, dW] = $v(val, n.p50), { sub, tot, ov, st } = m.ct;
      const wT = ov > 0 ? `${ov} overdue` : (st > 0 ? `${st} stale` : '');
      const prog = () => B2(K_RL, 'flex progress', dots(), S('', subOf()), wT && S('over', S('sm-hide', '· \u00a0'), wT));
      let fL, fR;
      if (isOrg()) {
        fL = prog();
        if (roViewer()) {
          fR = FL(
            m.engine === 'forecast_call' && m.ds.length ? sAct('odds', `Docket (${m.ds.length})`, 'sliders') : sAct('compare', 'Compare', K_CH),
            nxt(K_RL, m.engine === 'forecast_call' ? 'View agenda' : 'View roll-up'),
          );
        } else {
          const t = m.top;
          fR = FL(m.lk ? act('recap', 'Locked', K_LK) : (m.os.some(x => x.ov) ? sAct(K_ND, 'Nudge', K_SD) : sAct(K_LK, 'Lock', K_LK)),
            nxt(t && t.k !== m.ak ? revGo(t.k) : K_RL, `Review ${t ? sNm(t) : 'team'}`));
        }
      } else if (m.tier === 'manager') {
        const o1 = m.os[0];
        fL = tot > 7 ? prog() : B2(K_RL, 'flex progress', ic('tree'), o1 ? `${sNm(o1)} is ${o1.ov ? 'overdue' : 'stale'}` : subOf());
        fR = FL(o1 && !m.lk && sAct(K_ND, m.os.length > 1 ? 'Nudge' : `Nudge ${sNm(o1)}`, K_SD), nxt(revGo(n.k), `Review ${sNm(n)}`));
      } else {
        fL = D(n.ov ? 'flex bad' : (n.sub ? 'flex good' : 'flex muted'), ic(n.sub ? K_DN : 'clock'), n.sl);
        const td = n.ds[0];
        fR = FL(!m.lk && sAct(`${K_ED}:${n.k}`, n.sub ? 'Update call' : 'Submit call', K_ED), nxt(`detail:${n.k}`, td ? `Review ${fw(td.t)}` : 'See details'));
      }
      let strip = null;
      if (m.engine === 'forecast_call') {
        const ps = [
          m.fc.risk > 0 && B2(K_RL, 'cmd-pill', V($(m.fc.risk), 'bad'), `at risk${m.fc.plays ? ` · ${pl(m.fc.plays, 'play')}` : ''}`),
          m.fc.wow != null && B2('bridge', 'cmd-pill', V($s(m.fc.wow), m.fc.wow >= 0 ? 'good' : 'bad'), 'WoW'),
          m.ds.length > 0 && B2('odds', 'cmd-pill', V('' + m.ds.length), 'on docket'),
          m.led.length > 0 && B2('call_ledger', 'cmd-pill', V('' + m.led.length), 'decisions'),
        ].filter(Boolean);
        if (ps.length) strip = D('cmd-strip', ...ps);
      } else if (m.engine === 'human_forecast') {
        const ps = [
          ...SCENARIOS.map((l, i) => btn(`case:${i}`, cx('cmd-pill', sc === i ? 'is-active' : ''), { 'aria-pressed': sc === i }, l, V($(n.cs[VIEW_ORDER[i]] ?? n.ml)))),
          m.fc.wow != null && B2('bridge', 'cmd-pill', V($s(m.fc.wow), m.fc.wow >= 0 ? 'good' : 'bad'), 'WoW'),
          abs(n.od) >= 1 && B2(`detail:${n.k}`, 'cmd-pill', V($s(n.od), n.od > 0 ? 'good' : 'watch'), 'judgment'),
          n.q > 0 && B2('compare', 'cmd-pill', V($s(val - n.q), val >= n.q ? 'good' : 'bad'), 'vs quota'),
        ].filter(Boolean);
        strip = D('cmd-strip', ...ps);
      }
      const sv = lastSv && saved[lastSv] ? by(lastSv) : null, nr = m.nr;
      const bT = notice || !canOrgW() || !notMl() ? ''
        : (m.hm === 'auto_derived' ? 'HubSpot draft · Set up team'
          : (nr.length === 1 ? `1 new HubSpot rep (${nr[0].name}) · Add` : (nr.length ? `${nr.length} new HubSpot reps · Review` : '')));
      return D('', D('hero', S('read', $(val)), B2('scenario', 'act', sc ? SCENARIOS[sc] : m.hl, ic('down')), B2('compare', 'delta', V(dA), ` ${dW}`, ic(K_CV))),
        meter(n), strip, D(K_FT, fL, fR),
        notice ? D('msg good', notice) : (bT && B2('setup_team', 'banner-link', S('', bT), ic(K_CV))),
        sv && D('msg', act('saved', `Saved · ${sv.l} · ${saved[lastSv].v || 'Call'} · Review`, K_DN)));
    },
    model() {
      const ml = m.ml;
      if (noMl()) {
        const fs = [[`${ml.hcN ?? 0} of 5`, 'Closed deals required '], ml.op > 0 && [$(ml.op), 'Open pipeline '], ml.w > 0 && [$(ml.w), 'Won ']].filter(Boolean);
        return D('contents', hd('Insufficient closed-deal history', ml.hd || 'At least 5 closed deals are needed to calibrate win odds.'),
          FCT(...fs.map(([v, l]) => S('', l, B(v)))),
          nt('Once 5+ closed deals sync from HubSpot, stage + slip calibration runs automatically.'),
          ft(m.ds.length ? nxt('odds', dLbl()) : null));
      }
      const base = sc !== 3 && ml.hc, d = mlView(base), s = d.short, hasDeals = m.ds.length > 0 || ml.op > 0;
      const hsNt = ml.hs && nt('Deal history is backfilling — slip estimates tighten once sync completes.');
      const foot = D(K_FT, m.mv.length ? sAct('bridge', LBL_PM, K_CH) : sAct('stages', LBL_SC, K_CH),
        hasDeals ? nxt('odds', dLbl()) : (m.ns.length ? nxt(K_RL, 'View roll-up') : nxt('stages', LBL_SC)));
      if (d.kind === 'spikes' && num(ml.oc, m.ds.length) <= 2) {
        return D('',
          D('hero', S('read', s.expected), S(K_MT, 'Expected'), B2('range', 'delta', `Explore ${pl(d.slices.length, 'outcome')}`, ic(K_CV))),
          D('mlbr ml-rep',
            btn('won_deals', 'mlsrc', al(`Won ${s.won}, ${d.wins}`), V(s.won, 'good'), S('mlsl', 'Won', ic(K_CV)), S('mlss', d.wins)),
            btn('odds', 'mlsrc', al(`Open pipeline ${s.pipe}, ${d.deals}`), V(s.pipe), S('mlsl', 'Open pipeline', ic(K_CV)), S('mlss', d.deals))),
          hsNt, foot);
      }
      const srvScns = isMl() && refP ? m.scns.filter(x => x.id !== 'open_pipe_only' && (x.id !== 'base' || (m.actS && m.actS !== 'base'))) : [];
      const activeSrv = isMl() && m.actS && m.actS !== 'base' && m.actS !== 'open_pipe_only' ? m.scns.find(x => x.id === m.actS) : null;
      const openMenu = b => {
        if (mlMenu) return dismissMlMenu();
        const items = [
          ...[ml.hc && [0, 'Forecast', base && !activeSrv], [3, 'Open deals only', !base && !activeSrv]].filter(Boolean)
            .map(([ci, lbl, ck]) => btn(`case:${ci}`, '', { role: 'menuitemradio', 'aria-checked': ck }, lbl, ck && ic('check'))),
          ...srvScns.map(x => { const ck = m.actS === x.id; return btn(`scn:${x.id}`, '', { role: 'menuitemradio', 'aria-checked': ck }, x.title, ck && ic('check')); }),
        ];
        const list = h('div', 'mlsw', { role: 'menu', ...al('Forecast basis') }, ...items);
        b.parentElement.append(list);
        b.setAttribute('aria-expanded', 'true');
        mlMenu = { b, list };
        if (canFocus()) list.querySelector('[aria-checked="true"]')?.focus?.({ preventScroll: true });
      };
      const scLbl = activeSrv ? activeSrv.title : d.scenario;
      let scEl = S(K_MT, scLbl);
      if (ml.hc || srvScns.length) {
        const b = h('button', 'act', { type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'data-ml-scen': '1' }, scLbl, ic('down'));
        b.addEventListener('click', () => openMenu(b));
        b.addEventListener('keydown', e => { if (e.key === 'ArrowDown') { e.preventDefault(); e.stopPropagation(); openMenu(b); } });
        scEl = S('mlsc', b);
      }
      const dEl = hasDeals
        ? B2('odds', 'delta', V(s.pipe), ' open pipeline', ic(K_CV))
        : (m.an ? B2('compare', 'delta', V($(m.an.ml)), ' team call', ic(K_CV)) : null);
      return D('', D('hero', S('read', s.expected), scEl, dEl), mlGauge(d, base), hsNt, foot);
    },
    compare() {
      const n = m.an;
      if (!n) return hd('Comparison unavailable');
      const its = [['Won this quarter', n.w, 'won'], ...(n.p50 > 0 ? [['Model · P50', n.p50, K_MD]] : []),
        ...LEVELS.map((l, i) => [l, n.cs[i], 'ink']), ...(n.q > 0 ? [['Quota', n.q, 'muted']] : [])];
      const mx = max(...its.map(x => x[1]), 1), qP = n.q > 0 ? (n.q / mx) * 100 : null, [dA, dW] = $v(n.ml, n.p50);
      const flags = m.hvm.filter(r => r.flag && r.flag !== 'aligned' && r.flag !== 'cannot_compute' && r.variance_dollars != null);
      return D('', hd('Call against plan', isOrg() ? `Most likely call is ${dA} ${dW}${n.q > 0 ? ` · ${$s(n.ml - n.q)} vs quota` : ''}.` : `${n.l} · ${n.sl}`),
        D('water', ...its.map(([l, v, c]) => bar(l, '', null, max(0.8, (v / mx) * 100), 3, 6, c, $(v), qP, n.q > 0 && l !== 'Quota' && l !== 'Won this quarter' ? `${$s(v - n.q)} vs plan` : ''))),
        flags.length > 0 && sec('Human vs Model variance',
          L(...flags.slice(0, 8).map(r => {
            const vp = numOpt(r.variance_pct), isBad = lo(r.flag) === 'optimistic_gap';
            return D('row diag-grid', GR(B(str(r.display_name || r.node_key)), E(`${str(r.layer_label)} · ${str(r.flag).replace(/_/g, ' ')}`)),
              V($s(num(r.variance_dollars)), isBad ? 'bad' : 'watch'),
              S(K_MT, vp != null ? `${vp > 0 ? '+' : (vp < 0 ? '\u2212' : '')}${abs(vp).toFixed(1)}%` : ''));
          }))),
        ft(isOrg() && m.ml.ok ? nxt(K_MD, 'See landing range') : nxt(`detail:${n.k}`, 'See my book'), true, 'rule'));
    },
    range() { return noMl() ? SCR.model() : mlRange(mlView(sc !== 3 && m.ml.hc), sc !== 3 && m.ml.hc); },
    new_deals() {
      const db = mlView(true), dop = mlView(false);
      const ccNote = m.ml.mc.find(r => r.model_id === 'composite_landing')?.calibration_note;
      return D('',
        hd('Expected from new deals', `Forecast includes ${db.short.new} in new revenue.`),
        nt('This is the expected value of deals that have yet to enter the pipeline and could still close this quarter. The model adds it to each outcome from open deals.'),
        ccNote && nt(`Calibration basis: ${ccNote}`),
        L(
          R(GR('Open deals only'), V(dop.short.expected)),
          R(GR('Create and close'), V(`+${db.short.new}`)),
          R(GR(B('Forecast')), V(db.short.expected, K_MD)),
        ),
        A(nxt('ml_open_only', 'Show open deals only')));
    },
    won_deals() {
      const totW = m.engine === 'mbr_qbr' && m.mbr ? num(m.mbr.sc.closed_won) : (m.an ? m.an.w : m.ml.w);
      const totC = max(m.won.length, num(m.ml.wc));
      const [rows, cnt, more, hasF] = dealParts('won', m.won, d => dealRow('won', d), 15, 'wonall', totW > 0 ? 'Refresh data to load individual closed-won deal rows.' : 'No closed-won deals yet this period.');
      return D('', hd('Won deals', `${pl(totC, 'deal')} · ${$(totW)} closed won${m.pr ? ` in ${m.pr}` : ''}`),
        m.won.length > 0 && dealBar('won', m.won, 'Search won deals…', cnt, hasF),
        D('list deal-list-host', ...rows), D('deal-more-host', more),
        ft(null));
    },
    odds() {
      const dk = m.ds.length, tot = max(dk, num(m.ml.oc)), capD = tot > dk, lg = dk > 12, opS = `${$(m.ml.op)} pipeline`;
      const [rows, cnt, more, hasF] = dealParts('odds', m.ds, d => dealRow('odds', d), 12, 'oddsall', 'No open deals in scope.', capD);
      const topN = lg && !exp.oddsall && !hasF ? 12 : (capD ? dk : 0);
      const sub = topN ? `Showing top ${topN} of ${tot} open deals${capD ? (topN === 12 ? ` (${dk} on docket)` : ' on docket') : ''} · ${opS}` : `${opS} · Select a deal.`;
      return D('', hd(tot === 2 ? 'Two deals still open' : (tot === 1 ? 'One deal still open' : `${tot} deals still open`), sub),
        dk > 0 && dealBar('odds', m.ds, 'Search deals…', cnt, hasF),
        D('list deal-list-host', ...rows), D('deal-more-host', more),
        ft(m.mv.length ? nxt('bridge', m.engine === 'human_forecast' ? 'WoW call bridge' : LBL_PM) : nxt('stages', LBL_SC)));
    },
    deal_detail() {
      const d = m.ds.find(x => x.id === dId) || m.ds[0];
      if (!d) return D('', hd('Deal unavailable', 'No open deal selected.'), A(act(K_BK, 'Back', K_BK)));
      const ow = m.ns.find(n => !n.ru && n.em && n.em === d.em) || m.ns.find(n => n.ds.some(x => x.id === d.id));
      const flagged = d.rf && !/^(?:on_track|none|ok|healthy)$/i.test(d.rf), badge = dealTag(d);
      const warnC = flagged || highConc(d.rsn || d.f, d.cpct);
      const canVerdict = !m.lk && !roViewer() && ow && (canOrgW() || ow.k === m.ak);
      const facts = [
        ['Amount ', $(d.a)], ['Win odds ', d.od], d.ev != null && ['Expected ', $(d.ev)],
        ['Close ', d.cl], d.dw != null && ['Stage dwell ', fmtDays(d.dw)], d.slp > 0 && ['Slips ', '' + round(d.slp)],
        d.cpct != null && d.cpct >= 10 && ['Pipe share ', fmtPct(d.cpct)],
      ].filter(Boolean);
      return D('',
        hd(d.t, `${d.p} · ${d.sg}`, badge || (flagged && S('tag warn', d.rf.replace(/_/g, ' ')))),
        fFacts(facts),
        nt(d.rsn || d.f, warnC ? 'note warn-note' : 'note'),
        d.iq && D('prompt-box', S('prompt-lbl', 'Inspection question'), d.iq),
        d.ra && nt(`Recommended action: ${d.ra}`),
        d.v && nt(`Forecast verdict: ${d.v}${d.vn ? ` — ${d.vn}` : ''}`),
        d.cb && nt(`Calibration: ${d.cb}`),
        A(
          !stack.length && sAct('odds', 'All deals', K_BK, K_LF),
          openL && d.url && sAct(`open_url:${d.url}`, 'Open in HubSpot', 'up', stack.length ? K_LF : ''),
          ow && sAct(`detail:${ow.k}`, `${sNm(ow)}’s book`, 'tree'),
          canVerdict && sAct(`${K_ED}:${ow.k}`, 'Log verdict', K_ED),
          okB(`ask_deal:${d.id}`, 'Inspect deal in Claude'),
        ));
    },
    bridge() {
      if (m.engine === 'human_forecast') {
        const s0 = m.mv[0], sL = m.mv[m.mv.length - 1];
        const sub = s0 && sL && s0 !== sL ? `Prior cycle ${$(s0.g)} → Current ${$(sL.g)} (${$s(sL.g - s0.g)})` : m.qd;
        const deltas = m.mv.slice(1, -1).map(st => `${st.l} ${st.vL}`).join(' · ');
        return D('', hd('Week-over-week call bridge', sub),
          D('water', ...m.mv.map(st => bar(st.l, st.col === 'won' ? 'good' : '', st.xP, st.wP, 0, 12, st.col, st.vL))),
          nt(deltas ? `${deltas}.` : m.mn), ft(nxt('compare', 'Compare vs model')));
      }
      const keys = m.engine === 'mbr_qbr' ? [['new_created', 'Created'], ['amount_expanded', 'Expanded'], ['closed_won', 'Won'], ['slipped_out', 'Slipped']]
        : [['new', 'New'], ['pulled_in', 'Pulled in'], ['expanded', 'Expanded'], ['closed_won', 'Won'], ['slipped_out', 'Slipped'], ['contracted', 'Contracted'], ['closed_lost', 'Lost']];
      const ps = keys.map(([id, l]) => { const x = m.mv.find(y => y.id === id); return x && `${l} ${$(x.g)}.`; }).filter(Boolean);
      const nxtB = m.engine === 'mbr_qbr'
        ? (m.mbr?.fn.length ? nxt('mbr_funnel', 'Stage funnel') : nxt('mbr_mix', 'Segment mix'))
        : nxt('odds', LBL_IOD);
      return D('', hd('Where the pipeline went', m.engine === 'forecast_call' && m.mn ? m.mn : m.qd),
        D('water', ...m.mv.map(st => bar(st.l, st.col === 'won' ? 'good' : '', st.xP, st.wP, 0, 12, st.col, st.vL))),
        nt(ps.join(' ') || m.mn), ft(nxtB));
    },
    mbr() {
      const mb = m.mbr;
      if (!mb) return D('contents', hd('Review unavailable', 'No scorecard outputs in scope.'));
      const s = mb.sc, won = num(s.closed_won), q = num(s.quota), hq = q > 0, inf = mb.st === 'in_flight';
      const op = num(s.ending_open_pipeline), att = numOpt(s.attainment_pct), pD = numOpt(s.prior_period_delta_pct), wr = numOpt(s.win_rate_pct);
      const den = hq ? q : max(won + (inf ? op : 0), won, 1) * 1.15;
      const totP = ((won + (inf ? op : 0)) / den) * 100, sC = totP > 100 ? totP * 1.05 : 100, at = p => max(0, min(100, (p / sC) * 100));
      const wP = at((won / den) * 100), eP = at(totP), w = gw();
      const [X, els] = ticks(w, ['won', 'ink', 'track'], p => (p <= wP ? 0 : (inf && op > 0 && p < eP ? 1 : 2)));
      const bGo = m.mv.length ? 'bridge' : 'mbr_score', wGo = m.won.length ? 'won_deals' : bGo;
      const wX = X(wP), mP = inf && op > 0 ? eP : wP, mX = X(mP);
      if (won > 0) els.push(gHit(wGo, `Won · ${$(won)}${num(s.closed_won_deals) ? ` (${pl(num(s.closed_won_deals), 'deal')})` : ''}`, wP / 2, zRect(0, max(18, wX))));
      if (inf && op > 0 && mX > wX + 6) els.push(gHit(bGo, `Ending open pipeline · ${$(op)}`, (wP + eP) / 2, zRect(wX, mX - wX)));
      if (w > mX + 8) els.push(gHit('mbr_score', hq ? (q > won ? `Remaining to quota · ${$(q - won)}` : `Above quota · +${$(won - q)}`) : `Pipeline created · ${$(s.pipeline_created)}`, (mP + 100) / 2, zRect(mX, w - mX)));
      if (hq) { const qP = at(100), qX = X(qP); els.push(gHit('mbr_score', `Quota · ${$(q)}`, qP, dsh(qX, 6, 29), hRect(qX - 10, 20))); }
      els.push(gHit(bGo, inf && op > 0 ? `Won + open · ${$(won + op)}` : `Closed won · ${$(won)}`, mP, vln(mX, 5, 30, 'ink', 2), svg('g', { class: 'g-mark' }, tri(mX, 9)), hRect(mX - 12, 24)));
      const aId = actMbrScn(), scObj = m.scns.find(x => x.id === aId);
      const swLbl = scObj ? scObj.title.replace(/\s*\([^)]+\)\s*$/, '') : (mb.cad === 'mbr' ? 'Monthly review' : 'Quarterly review');
      const dEl = hq && att != null ? B2('mbr_score', 'delta', V(fmtPct(att)), ' of plan', ic(K_CV))
        : (pD != null ? B2('mbr_score', 'delta', V(fmtDelta(pD)), ' vs prior', ic(K_CV))
          : B2('mbr_score', 'delta', V(pl(num(s.closed_won_deals), 'deal')), ' won', ic(K_CV)));
      const midLbl = inf && op > 0 ? tklB(bGo, 'center', 'left:50%', V($(op)), 'open') : (wr != null ? tklB('mbr_score', 'center', 'left:50%', V(fmtPct(wr)), 'win rate') : null);
      const rLbl = hq ? tklB('mbr_score', 't-r', 0, V($(q)), 'quota') : (op > 0 ? tklB(bGo, 't-r', 0, V($(op)), 'ending open') : tklB(bGo, 't-r', 0, V($(s.pipeline_created)), 'pipe created'));
      return D('',
        D('hero', S('read', $(won)), m.scns.length > 1 ? B2('scenario', 'act', swLbl, ic('down')) : S(K_MT, swLbl), dEl),
        gauge('Inspect revenue bridge', w, els,
          tklB(wGo, 't-l good', 0, V($(won)), hq && att != null ? `won · ${fmtPct(att)}` : `${pl(num(s.closed_won_deals), 'deal')} won`), midLbl, rLbl),
        D(K_FT, m.mv.length ? sAct('bridge', 'Revenue bridge', K_CH) : sAct('mbr_score', 'Scorecard', K_CH),
          FL(sAct('mbr_team', 'Team', 'tree'), nxt('mbr_outlook', 'Next outlook'))),
        errP());
    },
    mbr_score() {
      const mb = m.mbr;
      if (!mb) return hd('Scorecard unavailable');
      const s = mb.sc, wr = numOpt(s.win_rate_pct), wrD = numOpt(s.win_rate_delta_pts), acv = numOpt(s.avg_acv), acvD = numOpt(s.acv_delta_pct);
      const cyc = numOpt(s.median_cycle_days), cycD = numOpt(s.cycle_delta_days), rp = numOpt(s.pct_reps_at_plan);
      const hM = numOpt(s.prior_human_call_mape_pct), mM = numOpt(s.prior_model_mape_pct);
      const facts = [
        wr != null && ['Win rate ', fmtPct(wr), wrD != null ? ` (${fmtDelta(wrD, ' pts')})` : ''],
        acv != null && ['Avg ACV ', $(acv), acvD != null ? ` (${fmtDelta(acvD)})` : ''],
        cyc != null && ['Cycle ', fmtDays(cyc), cycD != null ? ` (${fmtDelta(cycD, 'd')})` : ''],
        rp != null && ['Reps at plan ', fmtPct(rp), ''],
      ].filter(Boolean);
      const rows = [
        [`Closed won (${pl(num(s.closed_won_deals), 'deal')})`, $(s.closed_won)],
        num(s.quota) > 0 && ['Quota', $(s.quota)],
        s.variance_to_plan != null && ['Variance to plan', $s(s.variance_to_plan)],
        s.prior_period_delta_pct != null && [`vs ${s.prior_period || 'prior period'}`, fmtDelta(numOpt(s.prior_period_delta_pct))],
        s.yoy_delta_pct != null && [`vs ${s.yoy_period || 'prior year'}`, fmtDelta(numOpt(s.yoy_delta_pct))],
        ['Pipeline created', $(s.pipeline_created)],
        ['Ending open pipeline', $(s.ending_open_pipeline)],
      ].filter(Boolean);
      const accTxt = [hM != null && `Human ${fmtPct(hM)} MAPE`, mM != null && `Model ${fmtPct(mM)} MAPE`].filter(Boolean).join(' · ');
      return D('', hd('Executive scorecard', `${m.pr} · ${mb.cad.toUpperCase()} (${mb.st === 'in_flight' ? 'in flight' : 'completed'})`),
        fFacts(facts), rList(rows), accTxt && nt(`Prior forecast accuracy: ${accTxt}.`),
        ft(m.mv.length ? nxt('bridge', 'Revenue bridge') : nxt('mbr_funnel', 'Stage funnel')));
    },
    mbr_funnel() {
      const fn = m.mbr?.fn || [];
      return D('', hd('Stage funnel & dwell', `${m.mL} · Stage-to-stage conversion`),
        fn.length ? D('water', ...fn.map(r => {
          const cv = numOpt(r.stage_to_next_pct), cvD = numOpt(r.conversion_delta_pts), dw = numOpt(r.median_dwell_days);
          const col = cvD != null && cvD <= -5 ? 'bad' : (cvD != null && cvD >= 5 ? 'won' : 'ink');
          const sub = `${pl(num(r.deals_entered), 'deal')}${dw != null ? ` · ${fmtDays(dw)} dwell` : ''}`;
          return bar([B(str(r.stage_label, 'Stage')), E(sub)], '', null, cv != null ? max(0.8, min(100, cv)) : 0, 2, 8, col, cvD != null ? [fmtPct(cv), E(fmtDelta(cvD, ' pts'))] : fmtPct(cv));
        })) : nt('No stage transition history available for this period.'),
        ft(nxt('mbr_mix', 'Segment mix')));
    },
    mbr_mix() {
      const all = m.mbr?.mx || [], dims = mixDims();
      if (!dims.includes(mDim)) mDim = dims[0] || '';
      const rows = mDim ? all.filter(r => str(r.dimension) === mDim) : all;
      const sh = exp.mixall || rows.length <= 10 ? rows : rows.slice(0, 10);
      const tabLbls = dims.map(d => DIM_LBL[d] || cap(d.replace(/_/g, ' ')));
      return D('', hd('Segment & win/loss mix', `${m.mL} · Bookings share & win rate`),
        dims.length > 1 && D('roll-filter', rTab('Dimension', tabLbls, tabLbls[max(0, dims.indexOf(mDim))], 'mdim')),
        sh.length ? L(...sh.map(r => {
          const wr = numOpt(r.win_rate_pct), wrD = numOpt(r.win_rate_delta_pts), bSh = numOpt(r.bookings_share_pct);
          const sub = `${num(r.won_deals)}/${num(r.closed_deals)} won${r.avg_acv != null ? ` · ${$(r.avg_acv)} ACV` : ''}${bSh != null ? ` · ${fmtPct(bSh)} share` : ''}${r.low_sample ? ' · low sample' : ''}`;
          const wrCls = cx(K_MT, wrD != null && wrD <= -5 ? 'bad' : (wrD != null && wrD >= 5 ? 'good' : ''));
          return R(GR(B(str(r.bucket, 'Other')), E(sub)), V($(r.closed_won)), S(wrCls, `${fmtPct(wr)}${wrD != null ? ` (${fmtDelta(wrD, ' pts')})` : ''}`));
        })) : nt('No closed-deal segment breakdown for this period.'),
        moreB(rows.length > 10 && !exp.mixall, 'mixall', rows.length),
        ft(nxt('mbr_team', 'Team & accuracy')));
    },
    mbr_team() {
      const mb = m.mbr, s = mb?.sc || {}, rp = mb?.rp || [], sh = exp.teamall || rp.length <= 10 ? rp : rp.slice(0, 10);
      const hM = numOpt(s.prior_human_call_mape_pct), mM = numOpt(s.prior_model_mape_pct);
      const facts = [
        s.pct_reps_at_plan != null && ['At plan ', fmtPct(numOpt(s.pct_reps_at_plan))],
        s.top_20_pct_concentration != null && ['Top 20% share ', fmtPct(numOpt(s.top_20_pct_concentration))],
        hM != null && ['Human MAPE ', fmtPct(hM)],
        mM != null && ['Model MAPE ', fmtPct(mM)],
      ].filter(Boolean);
      const bTone = b => (b === '>=100%' ? 'good' : (b === '80-99%' ? 'warn' : (b === '<80%' ? 'bad' : '')));
      return D('', hd('Team & accuracy', `${m.mL} · ${pl(rp.length, 'rep')}`), fFacts(facts),
        sh.length ? L(...sh.map(r => {
          const att = numOpt(r.attainment_pct), wr = numOpt(r.win_rate_pct), b = str(r.attainment_band, 'no_quota');
          const sub = `${b === 'no_quota' ? 'No quota' : b}${wr != null ? ` · ${fmtPct(wr)} win` : ''}${r.avg_acv != null ? ` · ${$(r.avg_acv)} ACV` : ''}`;
          return R(GR(B(str(r.owner_name || r.owner_email, 'Rep')), E(sub)),
            V(num(r.quota) > 0 ? `${$(r.closed_won)} / ${$(r.quota)}` : $(r.closed_won)),
            S(cx('tag', bTone(b)), att != null ? fmtPct(att) : 'No quota'));
        })) : nt('No rep closed-won dispersion for this period.'),
        moreB(rp.length > 10 && !exp.teamall, 'teamall', rp.length),
        hM == null && mM == null && nt('Forecast accuracy populates once locked checkpoints close for this period.'),
        ft(nxt('mbr_outlook', 'Next outlook')));
    },
    mbr_outlook() {
      const cov = m.mbr?.cov, ops = m.mbr?.op || [];
      const facts = cov ? [
        ['Open pipe ', $(cov.open_pipeline)],
        ['Open deals ', '' + num(cov.open_deals)],
        num(cov.next_period_goal) > 0 && ['Goal ', $(cov.next_period_goal)],
        cov.coverage_multiple != null && ['Coverage ', `${Number(cov.coverage_multiple).toFixed(2).replace(/\.?0+$/, '')}×`],
      ].filter(Boolean) : [];
      return D('', hd(cov?.next_period ? `${cov.next_period} outlook` : 'Next-period outlook', cov?.headline || 'Forward pipeline coverage & top active plays.'),
        fFacts(facts), ops.length ? L(...ops.map(p => R(GR(B(p.headline), E(p.recommended_action)), V($(p.dollar_impact)), sevTag(p.severity))))
          : nt('No active risk or pipeline plays flagged for next period.'),
        ft(act(K_HM, 'Back to review', K_BK)));
    },
    plays() {
      const pc = m.pc;
      if (!pc) return D('contents', hd('Play calling unavailable', 'No play summary in scope.'));
      const s = pc.s, risk = num(s.dollars_at_risk), up = num(s.upside_dollars), cnt = num(s.active_play_count), crit = num(s.critical_play_count);
      const isUp = sc === 1, clean = cnt === 0 || (risk <= 0 && up <= 0), w = gw();
      let gEl;
      if (clean) {
        const [, els] = ticks(w, ['won'], () => 0);
        els.push(gHit('play_list', 'Clean pipeline · 0 active plays', 50, hRect(0, w)));
        gEl = gauge('Inspect plays', w, els, tklB('play_list', 't-l good', 0, V(`${m.sym}0`), 'at risk'), tklB('play_list', 't-r good', 0, V('Clean'), 'pipeline'));
      } else {
        const tot = max(1, risk + up), rP = (risk / tot) * 100;
        const [X, els] = ticks(w, ['bad', 'won'], p => (p <= rP ? 0 : 1));
        if (risk > 0) els.push(gHit('play_list', `At risk · ${$(risk)}`, rP / 2, zRect(0, max(18, X(rP)))));
        if (up > 0) els.push(gHit('play_list', `Upside · ${$(up)}`, (rP + 100) / 2, zRect(X(rP), max(18, w - X(rP)))));
        if (risk > 0 && up > 0) { const mx = X(rP); els.push(gHit('play_cats', `${$(risk)} at risk · ${$(up)} upside`, rP, vln(mx, 5, 30, 'ink', 2), svg('g', { class: 'g-mark' }, tri(mx, 9)), hRect(mx - 12, 24))); }
        const mid = (num(s.affected_deal_count) > 0 || num(s.affected_rep_count) > 0)
          ? tklB('play_list', 'center', 'left:50%', V('' + num(s.affected_deal_count)), `deals · ${pl(num(s.affected_rep_count), 'rep')}`) : null;
        gEl = gauge('Inspect ranked plays', w, els, tklB('play_list', 't-l bad', 0, V($(risk)), 'at risk'), mid, tklB('play_list', 't-r good', 0, V($(up)), 'upside'));
      }
      const dEl = cnt === 0 ? B2('play_cats', 'delta', V('0 plays'), ' · Clean pipeline', ic(K_CV))
        : (isUp ? B2('play_cats', 'delta', V($(risk)), ' at risk', ic(K_CV)) : B2('play_cats', 'delta', V($(up)), ' upside', ic(K_CV)));
      const fL = B2('play_list', 'flex progress', ic('sliders'), S('', pl(cnt, 'active play')), crit > 0 && S('over', S('sm-hide', '· \u00a0'), `${crit} critical`));
      const fR = pc.ps.length
        ? FL(pc.rp.length && sAct('rep_plays', 'By rep', 'tree'), nxt(`play_detail:${pc.ps[0].play_id}`, 'Inspect top play'))
        : FL(sAct('ask', LBL_ASK, 'up'), m.scns.length > 1 && nxt('scenario', 'Switch playbook'));
      return D('', D('hero', S('read', $(isUp ? up : risk)), B2('scenario', 'act', isUp ? 'Upside' : 'At risk', ic('down')), dEl), gEl, D(K_FT, fL, fR), errP());
    },
    play_list() {
      const pc = m.pc;
      if (!pc) return hd('Plays unavailable');
      const all = pc.ps, cats = playCats();
      if (!cats.includes(pCat)) pCat = 'all';
      const flt = all.filter(p => (pCat === 'all' || str(p.category) === pCat) && (!pRep || lo(p.owner_name) === lo(pRep)));
      const sh = exp.playall || flt.length <= 10 ? flt : flt.slice(0, 10);
      const tabLbls = cats.map(c => (c === 'all' ? 'All' : catLbl(c)));
      const sub = pRep ? `Filtered to ${pRep} · ${pl(flt.length, 'play')}`
        : `${pl(num(pc.s.active_play_count), 'active play')}${num(pc.s.critical_play_count) > 0 ? ` · ${pc.s.critical_play_count} critical` : ''}`;
      return D('', hd('Ranked plays', sub, pRep && sAct('pc_clear_rep', 'All reps', 'close')),
        cats.length > 2 && D('roll-filter', rTab('Filter category', tabLbls, tabLbls[max(0, cats.indexOf(pCat))], 'pcat')),
        sh.length ? L(...sh.map(p => {
          const subR = `${p.owner_name || p.owner_scope || 'Team'} · ${catLbl(p.category)}${num(p.deal_count) > 0 ? ` · ${pl(num(p.deal_count), 'deal')}` : ''}`;
          return B2(`play_detail:${p.play_id}`, 'row', GR(B(p.headline), E(subR)), V($(p.dollar_impact)), sevTag(p.severity), ic(K_CV));
        })) : nt(pRep || pCat !== 'all' ? 'No plays match this filter.' : 'No active plays flagged — pipeline looks clean.'),
        moreB(flt.length > 10 && !exp.playall, 'playall', flt.length),
        ft(pc.rp.length ? nxt('rep_plays', 'By rep') : nxt('play_cats', 'By category')));
    },
    play_detail() {
      const pc = m.pc, p = pc?.ps.find(x => x.play_id === pId) || pc?.ps[0];
      if (!p) return D('', hd('Play unavailable', 'No active play selected.'), A(act(K_BK, 'Back', K_BK)));
      const pdsRaw = pc.ds.filter(d => d.play_id === p.play_id).map(d => ({
        id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id, 'Deal'), p: str(d.owner_name, 'Unassigned'),
        sg: str(d.dealstage, 'Open'), iso: str(d.close_date), cl: fmtClose(d.close_date), a: num(d.amount), rf: str(d.signal_detail),
      }));
      const pRow = d => R(GR(B(d.t), E(`${d.p} · ${d.sg} · Close ${d.cl}${d.rf ? ` · ${d.rf}` : ''}`)), V($(d.a)));
      const [pRows, pCnt, pMore, pHasF] = dealParts('pds', pdsRaw, pRow, 8, 'pdealsall', 'No affected deals.');
      const facts = [
        ['Impact ', $(p.dollar_impact)],
        num(p.deal_count) > 0 && ['Deals ', '' + num(p.deal_count)],
        ['Owner ', p.owner_name || p.owner_scope || 'Team'],
        p.backing_type && ['Backing ', cap(str(p.backing_type).replace(/_/g, ' '))],
      ].filter(Boolean);
      return D('', hd(p.headline, `${catLbl(p.category)} · ${cap(lo(p.severity))} · ${p.owner_name || p.owner_scope || 'Team'}`), fFacts(facts),
        p.recommended_action && SEC('block', D('form-label', 'Recommended action'), P(p.recommended_action)),
        p.inspection_question && nt(`Ask on the call: “${p.inspection_question}”`, 'note warn-note'),
        p.evidence_summary && SEC('block', D('form-label', 'Evidence'), P(p.evidence_summary, 'muted small')),
        pdsRaw.length && SEC('block', D('form-label', `Affected deals (${pdsRaw.length})`),
          pdsRaw.length > 3 && dealBar('pds', pdsRaw, 'Search deals…', pCnt, pHasF),
          D('list deal-list-host', ...pRows), D('deal-more-host', pMore)),
        A(sAct('play_list', 'All plays', K_BK, K_LF), okB(`run_play:${p.play_id}`, 'Run play in Claude')));
    },
    play_cats() {
      const pc = m.pc, ct = pc?.ct || [], mx = max(...ct.map(c => num(c.dollar_impact)), 1);
      return D('', hd('Plays by category', `${$(pc?.s?.dollars_at_risk)} at risk · ${$(pc?.s?.upside_dollars)} upside`),
        ct.length ? D('water', ...ct.map(c => {
          const rk = isRiskCat(c.category);
          return bar([B(c.category_label || catLbl(c.category)), E(pl(num(c.play_count), 'play'))], rk ? 'bad' : 'good', null, max(0.8, (num(c.dollar_impact) / mx) * 100), 2, 8, rk ? 'bad' : 'won', $(c.dollar_impact));
        })) : nt('No active plays across any category.'),
        ft(nxt('play_list', 'All ranked plays')));
    },
    rep_plays() {
      const rp = m.pc?.rp || [], sh = exp.rplaysall || rp.length <= 10 ? rp : rp.slice(0, 10);
      return D('', hd('Plays by rep', `${pl(rp.length, 'rep')} with active plays · Select to filter`),
        sh.length ? L(...sh.map(r => {
          const sub = `${pl(num(r.active_plays), 'play')}${num(r.critical_plays) > 0 ? ` · ${r.critical_plays} critical` : ''}${r.top_action ? ` · ${r.top_action}` : ''}`;
          return B2(`pc_rep:${r.owner_name}`, 'row', GR(B(str(r.owner_name || r.owner_email, 'Rep')), E(sub)),
            num(r.dollars_at_risk) > 0 && V($(r.dollars_at_risk), 'bad'),
            num(r.upside_dollars) > 0 && S(`${K_MT} good`, `+${$(r.upside_dollars)}`), ic(K_CV));
        })) : nt('No rep-attributed plays for this period.'),
        moreB(rp.length > 10 && !exp.rplaysall, 'rplaysall', rp.length),
        ft(nxt('play_list', 'All ranked plays')));
    },
    stages() {
      const ml = m.ml, facts = [
        ml.tier && ['Tier ', TIER_LBL[ml.tier] || cap(ml.tier.replace(/_/g, ' '))],
        ml.brier != null && ['Brier ', ml.brier.toFixed(3)],
        ml.wr != null && ['Win rate ', fmtPct(ml.wr)],
        ml.btMape != null && ['Backtest MAPE ', fmtPct(ml.btMape)],
        ml.atRisk > 0 && ['At-risk pipe ', $(ml.atRisk), '', 'bad'],
      ].filter(Boolean);
      const sgRows = ml.sg.map(s => {
        const oa = numOpt(s.open_amount), slp = numOpt(s.avg_slip_count), dw = numOpt(s.median_dwell_days);
        const sub = [pl(num(s.open_deals), 'deal'), slp > 0 && `${slp.toFixed(1)} slips`, dw != null && `${round(dw)}d dwell`].filter(Boolean).join(' · ');
        return dgR(str(s.stage, 'Open'), sub, oa != null ? `${$(oa)} → ${$(s.expected_amount)}` : $(s.expected_amount), fmtPct1(numOpt(s.avg_win_probability_pct)), K_MD);
      });
      return D('', hd('Model diagnostics', m.qd), fFacts(facts),
        ml.mc.length > 0 && sec('Model comparison', L(...ml.mc.map(c => {
          const vd = numOpt(c.vs_primary_delta);
          return dgR(str(c.model_name || c.model_id), str(c.calibration_note), $(c.landing_estimate), vd ? $s(vd) : 'Primary', vd ? (vd > 0 ? 'good' : 'bad') : '');
        }))),
        sec(LBL_SC, D('cols diag-grid', S('', 'Stage'), S('', 'Open → Expected'), S('', 'Win odds')), sgRows.length ? L(...sgRows) : nt('No stage calibration data.')),
        ml.bt.length > 0 && sec('Trailing backtest', L(...ml.bt.map(b => {
          const errP = numOpt(b.error_pct), inB = lo(b.in_band) === 'yes';
          return dgR(str(b.quarter), `Day ${num(b.checkpoint_day)} · ${inB ? 'In P10–P90' : 'Outside P10–P90'}`, `${$(b.predicted_p50)} / ${$(b.actual_bookings)}`, errP != null ? `${errP.toFixed(1)}% err` : '—', inB ? 'good' : 'watch');
        }))),
        ft(nxt('odds', LBL_IOD)));
    },
    roll() {
      const scp = rScp ? by(rScp) : null, lg = !scp && m.ns.length > 12;
      const isFc = m.engine === 'forecast_call', isHf = m.engine === 'human_forecast';
      const hasPri = isFc && !scp && m.ns.some(x => x.risk > 0 || x.focus);
      const lds = m.ns.filter(n => n.ru), ovV = m.ov.length ? m.ov : m.ns.filter(n => n.st);
      const flt = lg ? rFlt : 2, priMode = hasPri && rSort === 1, flat = !!scp || flt === 1 || priMode;
      const baseVis = scp ? scp.ks : (!flt ? (lds.length ? lds : m.ns) : (flt === 1 ? ovV : m.ns));
      const vis = priMode ? [...baseVis].sort((a, b) => a.pri - b.pri) : baseVis;
      const { sub, tot, ov } = m.ct;
      const cIdx = isHf ? (VIEW_ORDER[sc] ?? 1) : 1, callCol = isHf && sc ? SCENARIOS[sc] : 'Call';
      const sb = scp ? `${scp.rl} · ${scp.sb} of ${scp.ct} direct reports submitted`
        : (isOrg() ? `${sub} of ${tot} calls in.${ov > 0 ? ` ${ov} overdue at fallback.` : ''}`
          : (m.os.length > 1 ? `${subOf()} · ${m.os.length} need review.`
            : (m.os.length ? `${sNm(m.os[0])}’s call is still due.` : `${subOf()}.`)));
      const tabs = [`Leaders (${lds.length})`, `Overdue (${ovV.length})`, `All (${m.ns.length})`];
      const rollCls = isHf ? 'roll--hf' : (isFc ? 'roll--wide' : '');
      const hdrs = isHf
        ? [[scp ? 'Direct report' : 'Forecast', ''], ['Won', ''], [callCol, ''], ['Model', ''], ['Quota', 'col-wide'], ['Gap', 'col-wide'], ['WoW Δ', 'col-wide'], ['', '']]
        : (isFc
          ? [[scp ? 'Direct report' : (priMode ? 'Agenda priority' : 'Forecast'), ''], ['Won', ''], [callCol, ''], ['Model', ''], ['At risk', 'col-wide'], ['WoW Δ', 'col-wide'], ['', '']]
          : [[scp ? 'Direct report' : 'Forecast', ''], ['Won', ''], [callCol, ''], ['Model', ''], ['', '']]);
      return D('',
        hd(scp ? scp.l : (isFc ? 'Call agenda & roll-up' : (isOrg() ? 'Team roll-up' : (m.an?.l || 'Roll-up'))), sb,
          !m.lk && !roViewer() && (scp ? scp.ks.some(k => k.ov || k.st) : m.os.length) && act(K_ND, 'Nudge', K_SD)),
        (lg || hasPri) && D('roll-filter between wrap',
          lg && rTab('Filter roll-up', tabs, tabs[flt], 'rflt'),
          hasPri && rTab('Order agenda', ['Hierarchy', 'Priority'], priMode ? 'Priority' : 'Hierarchy', 'rsort')),
        D(cx('roll cols', rollCls), ...hdrs.map(([t, c]) => S(c, t))),
        vis.length ? D('rows', ...vis.map(n => {
          const cv = n.cs[cIdx] ?? n.ml, gV = n.q > 0 ? cv - n.q : null;
          return B2(`detail:${n.k}`, cx(`roll row level${flat ? 0 : n.lv}`, cx(rollCls, n.ru ? 'is-rollup' : '')),
            S('who', priMode && S('pri-badge', `#${n.pri}`), B(n.l), E(rollSub(n, flat), n.ov || n.st ? 'warn' : (n.od < -0.5 ? 'watch' : (n.od > 0.5 ? 'good' : '')))),
            V($(n.w)), V($(cv)), V($(n.p50)),
            ...(isHf ? [
              V(n.q > 0 ? $(n.q) : '—', 'col-wide'),
              V(gV != null ? $s(gV) : '—', cx('col-wide', gV > 0 ? 'good' : (gV < 0 ? 'bad' : K_MT))),
              V(n.wow != null ? $s(n.wow) : '—', cx('col-wide', n.wow > 0 ? 'good' : (n.wow < 0 ? 'bad' : K_MT))),
            ] : (isFc ? [
              V(n.risk > 0 ? $(n.risk) : '—', cx('col-wide', n.risk > 0 ? 'bad' : '')),
              V(n.wow != null ? $s(n.wow) : '—', cx('col-wide', n.wow > 0 ? 'good' : (n.wow < 0 ? 'bad' : K_MT))),
            ] : [])),
            ic(K_CV));
        }))
          : nt(scp ? 'No direct reports.' : 'No matching calls.'),
        ft(scp ? sAct('roll_root', 'Full roll-up', 'tree') : (isFc && m.ds.length ? nxt('odds', `Deal docket (${m.ds.length})`) : nxt('schedule', 'View schedule'))));
    },
    detail() {
      const n = by(mKey) || m.an;
      if (!n) return hd('Details unavailable');
      const own = n.k === m.ak, canE = !m.lk && !roViewer() && (own || canOrgW()), lr = !own && canOrgW(), rV = lr && !n.ru, td = n.ds[0], nrp = m.tier !== 'rep';
      const jDir = n.ru && n.ks.length && (!own || m.ns.length > 12), exD = [...n.ds.slice(1)].sort((a, b) => b.a - a.a).slice(0, 4), nTot = max(n.ds.length, num(n.oc)), shw = (td ? 1 : 0) + exD.length;
      const facts = [['Won ', $(n.w), n.q > 0 ? ` of ${$(n.q)}` : ''], n.p50 > 0 && ['Model ', $(n.p50)],
        n.p10 != null && n.p90 != null && n.p90 > n.p10 && ['Range ', `${$(n.p10)}–${$(n.p90)}`],
        n.p50 > 0 && ['Call vs. model ', $s(n.diff), '', n.diff > 0 ? 'good' : (n.diff < 0 ? 'watch' : '')],
        n.cr && ['Team sum ', $(n.cr[3])],
        n.cr && ['Judgment ', abs(n.od) >= 1 ? $s(n.od) : 'Matching team', '', n.od > 0 ? 'good' : (n.od < 0 ? 'bad' : '')]].filter(Boolean);
      return D('',
        hd(n.l, `${n.rl} · ${n.sl}${n.fb && !n.sub ? ` · ${n.ru ? 'Team sum' : 'Closed won'} fallback` : ''}`, canE && !rV && act(`${K_ED}:${n.k}`, lr ? 'Add your read' : 'Edit call', K_ED)),
        fFacts(facts),
        D('trio block', ...LEVELS.map((l, i) => D('field', l, D('money', V($(n.cs[i])))))),
        stNote(n), rNote(n.p10, n.med, n.p90, n.sh, n.oc, n.ts), nt(n.nt),
        n.ins[0] && nt(`${cap(n.ins[0].tag || 'field')}: ${n.ins[0].note}`), td && rDeal(td, false),
        exD.length && L(...exD.map(d => B2(`deal_detail:${d.id}`, 'row', GR(B(d.t), E(`${d.sg}${d.v ? ` · ${d.v}` : ''}`)), V($(d.a)), S(`${K_MT} ${K_MD}`, d.od1), ic(K_CV)))),
        nTot > shw && (!n.ru && n.ds.length > shw
          ? D('more-row', sAct(`odds_rep:${n.l}`, `See all ${n.ds.length} open deals`))
          : (m.ds.length > 0 && n.ru
            ? D('more-row', sAct('odds', `${shw ? '+' : ''}${pl(nTot - shw, shw ? 'more open deal' : 'open deal')} in pipeline.`))
            : nt(`${shw ? '+' : ''}${pl(nTot - shw, shw ? 'more open deal' : 'open deal')} in pipeline.`))),
        A(sAct('ask', LBL_ASK, 'up', K_LF), !m.lk && !roViewer() && !own && (n.ov || n.st) && nrp && act(K_ND, LBL_PN, K_SD),
          jDir ? nxt(`subroll:${n.k}`, `View ${pl(n.ct, 'direct report')}`)
            : (own && nrp ? nxt(K_RL, 'Review team') : (canE && rV && td && nxt(`${K_ED}:${n.k}`, 'Log verdict')))));
    },
    edit() {
      const n = edN();
      if (!n) return hd('Cannot edit', 'Select a node first.');
      const own = n.k === m.ak, vO = !own && !n.ru, ed = edOf(n), td = curD(), lj = n.cr && liveJ(n), nTot = max(n.ds.length, num(n.oc));
      return D('',
        hd(own ? 'Your forecast' : (vO ? 'Your verdict' : `Your read on ${n.l}`),
          own ? `${n.l} · ${n.fb && !n.sub ? `Starting from ${n.ru ? 'team sum' : 'closed won'}` : n.sl}` : (vO ? 'Rep’s call stays intact.' : `${sNm(n)} is ${lo(n.sl)}. Add your read.`)),
        ...(!vO ? [
          stNote(n),
          n.cr && D('ref-bar between wrap', S(K_MT, `Direct reports sum · ${n.cr.slice(0, 3).map($).join(' / ')}`), sAct('match_sum', 'Match team sum', '', 'small')),
          D('trio', ...LEVELS.map((l, i) => {
            const vs = '' + (dr[`n${i}`] ?? ''), el = h('input', '', { name: `n${i}`, inputmode: 'decimal', maxlength: 9, ...al(`${l} ($K)`), style: `--digits:${max(1, vs.length)}` });
            el.value = vs;
            return h('label', 'field', 0, l, S('money', m.sym, el, 'K'));
          })),
          lj && h('p', lj[1], { id: 'fo-fc-judg' }, lj[0]),
          S('field-lbl', 'Rationale'),
          inp('note', dr.note, 'Rationale (optional)', 240),
        ] : []),
        td && rDeal(td, true, vds[td.id], ed),
        td && nTot > ed.length && P(`Showing top ${ed.length} of ${nTot} open deals.`, K_MT),
        SEC('block', BW(S('form-label', 'Field note'), rTab('Field note tag', INSIGHT_TAGS.map(cap), cap(iTag || K_GN), 'itag')),
          inp('insight', dr.insight, 'Deal or market intel (optional)', 280, 'Field note')),
        errP(true, errC && refP && sAct('refresh', 'Refresh now', 'restore')),
        A(cancelB('cancel'), okB('save', busy ? K_SV : (own ? (n.sub ? 'Update call' : 'Submit call') : (vO ? 'Save verdict' : 'Save adjustment')))));
    },
    saved() {
      const k = lastSv || eKey || m.ak, z = saved[k], n = by(k) || m.an;
      if (!z || !n) return SCR.home();
      const own = k === m.ak, vO = !own && !n.ru;
      return D('confirmed', ic(K_DN, 'confirm-icon'), H2(own ? 'Your call is in.' : (vO ? 'Verdict saved.' : 'Adjustment saved.')),
        !vO && B(`${n.l} · ${[0, 1, 2].map(i => $(num(z[`n${i}`]) * 1000)).join(' / ')}`), !vO && nt(z.note),
        ...(z.sv || []).flatMap(x => [P(`${x.t} · ${x.v}`), nt(x.w)]),
        !own && P('Statuses update when each owner submits.'),
        !m.lk && sAct(`${K_ED}:${k}`, 'Edit again', K_ED), act(K_HM, backHomeLbl(), K_BK));
    },
    schedule() {
      const rs = m.sc.length ? m.sc.map(l => R(D(K_MT, fmtDay(l.due_at, m.tz) || l.weekday_label || ''), GR(B(l.layer_label), E(l.time_label ? `${l.status_summary} · ${l.time_label}` : l.status_summary))))
        : (m.an ? [R(D(K_MT, m.an.dd || m.due || 'Weekly'), GR(B(m.an.l), E(m.an.sl)))] : []);
      return D('', hd(m.wk ? `Week ${m.wk} schedule` : LBL_WS, m.qd, canOrgW() && notMl() && act('setup_schedule', 'Edit', K_ED)),
        L(...rs), nt('Reminders open each person’s Claude thread on schedule.'),
        m.tier !== 'rep' && !m.lk && !roViewer() && m.os.length && A(nxt(K_ND, LBL_PN)));
    },
    flows() {
      const fDis = () => (busy ? { disabled: 'true' } : 0);
      return D('', hd('Switch view', busy && loadLbl ? `Loading ${loadLbl}…` : 'Move across the Sales Analytics suite without leaving the app.'),
        L(...SUITE_FLOWS.map(([slug, title, desc]) => {
          const ld = busy && loadKey === slug;
          return btn(`flow:${slug}`, cx('row', ld ? 'is-loading' : ''), fDis(), GR(B(title), E(ld ? 'Loading live view…' : desc)), ld ? S('spin') : ic(m.engine === slug ? 'check' : K_CV));
        })),
        errP(),
        openLib && ft(sAct('all_pkgs', 'All packages', 'sliders'), false));
    },
    options() {
      const nm = notMl(), og = isOrg(), ow = canOrgW(), ro = roViewer(), isFc = m.engine === 'forecast_call', isHf = m.engine === 'human_forecast';
      const mkO = xs => xs.filter(Boolean).map(x => opt(...x));
      const grp = (lbl, xs) => { const ms = mkO(xs); return ms.length ? [D('opt-head', lbl), ...ms] : []; };
      let is;
      if (m.engine === 'mbr_qbr') {
        const aScn = m.scns.find(x => x.id === actMbrScn());
        is = mkO([
          m.scns.length > 1 && ['scenario', 'Switch review', 'sliders', aScn ? aScn.title.replace(/\s*\([^)]+\)\s*$/, '') : ''],
          ['mbr_score', 'Executive scorecard', K_CH],
          m.won.length && ['won_deals', 'Won deals', K_CH, '' + m.won.length],
          m.mv.length && ['bridge', 'Revenue bridge', K_CH],
          m.mbr?.fn.length && ['mbr_funnel', 'Stage funnel & dwell', K_CH],
          m.mbr?.mx.length && ['mbr_mix', 'Segment & win/loss mix', 'sliders'],
          ['mbr_team', 'Team & accuracy', 'tree'],
          ['mbr_outlook', 'Next-period outlook', 'calendar'],
          selPkg && ['flows', 'Switch suite view', 'swap'],
          ['ask', LBL_ASK, 'up'],
        ]);
      } else if (m.engine === 'play_calling') {
        is = mkO([
          ['scenario', 'Switch view & playbook', 'sliders', sc === 1 ? 'Upside' : 'At risk'],
          ['play_list', 'All ranked plays', 'sliders', '' + num(m.pc?.s?.active_play_count)],
          ['play_cats', 'Plays by category', K_CH],
          m.pc?.rp.length && ['rep_plays', 'By rep', 'tree', '' + m.pc.rp.length],
          selPkg && ['flows', 'Switch suite view', 'swap'],
          ['ask', LBL_ASK, 'up'],
        ]);
      } else {
        const homeReturn = isHf ? 'Human forecast' : LBL_FC;
        is = [
          ...grp('Views', [
            ['scenario', LBL_SW, 'sliders', inM ? (sc === 3 ? 'Open deals only' : 'Forecast') : SCENARIOS[sc]],
            !nm && ['range', 'Landing range', K_CH],
            !nm && m.won.length && ['won_deals', 'Won deals', K_CH, '' + max(m.won.length, num(m.ml.wc))],
            !nm && ['odds', 'Open deals', 'sliders', '' + max(m.ds.length, num(m.ml.oc))],
            !nm && m.ml.sg.length && ['stages', LBL_SC, K_CH],
            isFc && m.ds.length > 0 && ['odds', 'Deal inspection docket', 'sliders', '' + m.ds.length],
            isFc && (m.led.length > 0 || m.tap.length > 0) && ['call_ledger', 'Call decisions & ledger', 'note', m.led.length ? '' + m.led.length : ''],
            og && nm && (m.mv.length ? ['bridge', isHf ? 'Week-over-week bridge' : LBL_PM, K_CH, isHf && m.fc.wow != null ? $s(m.fc.wow) : ''] : (m.ml.sg.length && ['stages', LBL_SC, K_CH])),
            nm && ['accuracy', LBL_AC, K_CH, m.acc.mp != null ? `${m.acc.mp}% MAPE` : (m.acc.n ? `${m.acc.n} wks` : '')],
            og && m.ml.ok && nm && [inM ? 'weekly' : K_MD, inM ? homeReturn : LBL_ML, 'swap'],
          ]),
          ...grp('Cadence & setup', [
            nm && ['schedule', LBL_WS, 'calendar'],
            nm && ['notes', LBL_FN, 'note', m.ins.length ? `${m.ins.length}` : ''],
            nm && !ro && ['thread', 'Link Claude thread', 'link', m.th ? 'Linked' : 'Set once'],
            ow && nm && ['setup_team', 'Team & schedule', 'tree', m.hm === 'auto_derived' ? 'Setup' : `${new Set(m.ns.map(n => n.lv)).size} layers`],
            (ow || m.lk) && nm && [m.lk ? 'recap' : K_LK, m.lk ? 'Locked recap' : lkLbl(), K_LK],
            O.keys(saved).length && ['saved', 'Saved changes', K_DN],
          ]),
          ...grp('Workspace', [
            !nm && selPkg && ['flow:forecast_call', LBL_FC, 'swap'],
            selPkg && ['flows', 'Switch suite view', 'swap'],
            ['ask', LBL_ASK, 'up'],
          ]),
        ];
      }
      const ts = mkO([refP && ['refresh', 'Refresh data', 'restore'], m.io && openM && ['manage', 'Package settings', 'sliders'],
        m.io && openE && ['customize', 'Customize view', K_ED]]);
      return D('options', ...is, ts.length && D('options-sub', ...ts));
    },
    scenario() {
      const sDis = () => (busy || !refP ? { disabled: 'true' } : 0);
      if (m.engine === 'mbr_qbr') return D('', hd('Switch review', busy ? 'Loading review…' : 'Reloads live period scorecard & bridge.'), scnL(m.scns, actMbrScn(), sDis), errP());
      if (m.engine === 'play_calling') {
        const s = m.pc?.s || {};
        return D('', hd('View & playbook', busy ? 'Loading playbook…' : 'Toggle headline focus or switch playbook preset.'),
          L(B2('case:0', 'row', S('grow', 'Dollars at risk'), V($(s.dollars_at_risk)), ic(!sc ? 'check' : K_CV)),
            B2('case:1', 'row', S('grow', 'Upside opportunity'), V($(s.upside_dollars)), ic(sc === 1 ? 'check' : K_CV))),
          m.scns.length > 1 && SEC('block', D('form-label', 'Playbook presets'), scnL(m.scns, m.actS || 'standard', sDis)), errP());
      }
      const os = inM ? [[0, 'Forecast', mlView(true).short.expected], ...(m.ml.hc ? [[3, 'Open deals only', mlView(false).short.expected]] : [])]
        : (m.an ? SCENARIOS.map((l, i) => [i, l, $(m.an.cs[VIEW_ORDER[i]] ?? m.an.ml)]) : []);
      const srvMl = isMl() && m.scns.length > 1 ? m.scns.filter(x => x.id !== 'open_pipe_only') : [];
      return D('', hd(LBL_SW, inM ? 'Baseline includes expected in-quarter new deals.' : 'Preview only — call stays intact.'),
        L(...os.map(([i, l, v]) => B2(`case:${i}`, 'row', S('grow', l), V(v), ic(sc === i ? 'check' : K_CV)))),
        srvMl.length > 0 && SEC('block', D('form-label', 'Model scenarios'), scnL(srvMl, m.actS || 'base', sDis)), errP());
    },
    nudge() {
      const [rs, t] = nRec();
      if (!t) return D('', hd('Everyone is submitted', 'No overdue calls to nudge.'), A(act(K_BK, 'Back', K_BK)));
      nKey = t.k;
      const [p, fn, sb, cp, cut, lnk, lk] = nDraft(t), ovR = rs.filter(r => r.ov), stN = rs.length - ovR.length, gm = {};
      (ovR.length ? ovR : rs).forEach(r => { const k = r.ru ? (lo(r.rl) || 'leader') : 'rep'; gm[k] = (gm[k] || 0) + 1; });
      const brk = O.entries(gm).map(([k, c]) => `${c} ${k}${c === 1 || k.endsWith('s') ? '' : 's'}`).join(', ');
      const sub = rs.length > 1
        ? (ovR.length ? `${ovR.length} overdue · ${brk}${stN ? ` · ${stN} stale` : ''}` : `${stN} stale · ${brk}`)
        : (lk ? `Reopens ${p}’s Claude thread.` : `Opens Claude for ${p}’s check-in.`);
      const pk = rs.length > 4 ? D('grow nudge-pick', sel('ntarget', rs.map(r => [r.k, `${r.l} · ${r.rl}${r.st ? ' (stale)' : ''}`]), t.k, 'Recipient'))
        : (rs.length > 1 ? rTab('Recipient', rs.map(r => r.l), t.l, 'target') : B(t.l));
      const sL = s => (busy ? 'Sending…' : s);
      return D('', hd(LBL_PN, sub), BW(pk, rTab('Delivery', CH, CH[ch], 'channel')),
        D('draft', ...(!ch ? [D('sender', B(sb)), P(`Hi ${fn},`), P(`${cp} We lock today at ${cut}.`), P(lnk, 'mono')] : [h('p', '', 0, `${fn}, ${cp} `, S('mono', lnk), ' (Reply STOP to opt out)')])),
        nt(ch ? 'SMS links to Claude.' : 'Emails link to their Claude thread (4h cooldown).'),
        nMsg && D(nOk ? 'msg good' : 'msg', nMsg), errP(),
        A(cancelB(),
          ch ? (copied ? S('flex good', ic('check'), 'Draft copied') : nxt('copy_nudge', 'Copy text draft', K_PR))
            : FL(rs.length > 1 && sAct('send_all_nudge', sL(`Nudge all ${rs.length}`), K_SD, '', dis()), okB('send_nudge', sL('Send email nudge'), K_SD))));
    },
    accuracy() {
      const a = m.acc, sh = exp.accall || a.rs.length <= 10 ? a.rs : a.rs.slice(0, 10), sg = (v, u) => `${v > 0 ? '+' : ''}${v}${u}`;
      const fs = [[a.mp, 'MAPE ', '%'], [a.bi, 'Bias ', '%', 1], [a.hi, 'Commit hit ', '%'], [a.va, 'Judgment ', ' pts', 1]]
        .filter(x => x[0] != null).map(([v, l, u, s]) => S('', l, B(s ? sg(v, u) : `${v}${u}`)));
      const hasHit = sh.some(r => r.commit_hit && r.commit_hit !== 'n/a');
      return D('', hd(LBL_AC, a.n ? `${pl(a.n, 'completed checkpoint')}.` : 'Builds as quarters close.'),
        fs.length && FCT(...fs),
        sh.length > 0 && D(cx('cols acc-grid', !hasHit ? 'no-hit' : ''), S('', 'Node'), S('', 'Call / Actual'), S('', 'Err / Bias'), hasHit && S('', 'Commit')),
        sh.length ? L(...sh.map(r => {
          const va = r.override_value_add_pct, errN = numOpt(r.abs_error_pct), biasN = numOpt(r.signed_bias_pct);
          const hit = r.commit_hit && r.commit_hit !== 'n/a' ? lo(r.commit_hit) === 'yes' : null;
          const vaCls = va != null ? (va > 0 ? 'good' : (va < 0 ? 'bad' : '')) : '';
          return D(cx('row acc-grid', !hasHit ? 'no-hit' : ''),
            GR(B(str(r.display_name || r.node_key)),
              E(`${r.fiscal_period} · Wk ${r.cycle_week_index}${va != null ? ` · ${sg(va, ' pts')} judgment` : ''}`, vaCls)),
            V(`${$(r.submitted_call)} / ${$(r.actual_closed_won)}`),
            S(cx(K_MT, errN != null && errN >= 12 ? 'bad' : (errN != null && errN <= 5 ? 'good' : '')),
              errN != null ? `${errN.toFixed(1)}% err${biasN != null ? ` (${biasN > 0 ? '+' : '\u2212'}${abs(biasN).toFixed(1)}%)` : ''}` : '—'),
            hasHit && (hit == null ? S(K_MT, '—') : S(cx('tag', hit ? 'good' : 'bad'), hit ? 'Hit' : 'Miss')),
          );
        })) : nt('Lock calls weekly; accuracy metrics appear once a quarter closes.'),
        moreB(a.rs.length > 10 && !exp.accall, 'accall', a.rs.length),
        ft(m.engine === 'human_forecast' || roViewer() ? nxt(K_RL, 'View roll-up') : (!m.lk && canOrgW() && nxt(K_LK, lkLbl()))));
    },
    call_ledger() {
      const fMap = [['all', 'All'], ['call_override', 'Overrides'], ['deal_verdict', 'Verdicts'], ['call_action', 'Actions']];
      const match = (x, c) => c === 'all' || x.entry_type === c || (c === 'call_override' && x.entry_type === 'forecast_rationale');
      const fLed = m.led.filter(x => match(x, fMap[lFlt]?.[0] || 'all')), sh = exp.ledall || fLed.length <= 10 ? fLed : fLed.slice(0, 10);
      const wkRows = m.tap.filter(r => r.panel_section === 'weekly_stability'), bm = m.tap.find(r => r.panel_section === 'overall_benchmark');
      const bmFacts = bm ? [
        bm.human_mape_pct != null && ['Human MAPE ', fmtPct1(num(bm.human_mape_pct)), '', 'good'],
        bm.model_mape_pct != null && ['Model MAPE ', fmtPct1(num(bm.model_mape_pct))],
        bm.human_bias_pct != null && ['Human bias ', fmtDelta(num(bm.human_bias_pct))],
        bm.commit_hit_rate_pct != null && ['Commit hit ', fmtPct(num(bm.commit_hit_rate_pct))],
      ].filter(Boolean) : [];
      const tabs = fMap.map(([c, lb]) => `${lb} (${m.led.filter(x => match(x, c)).length})`);
      return D('',
        hd('Call ledger & accuracy', `${pl(m.led.length, 'decision')} recorded this cycle${m.acc.n ? ` · ${pl(m.acc.n, 'completed checkpoint')}` : ''}.`),
        m.led.length > 4 && D('roll-filter', rTab('Filter decisions', tabs, tabs[lFlt], 'lflt')),
        sh.length ? L(...sh.map(it => {
          const et = str(it.entry_type), tLbl = LED_LBL[et] || cap(et.replace(/_/g, ' '));
          const tCls = et === 'call_action' ? 'warn' : (et === 'deal_verdict' ? 'good' : (et === 'call_override' ? 'model' : ''));
          const dealN = it.hubspot_id ? (m.ds.find(d => d.id === it.hubspot_id)?.t || '') : '';
          const meta = [it.display_name, dealN, et === 'call_action' && it.owner_email ? it.owner_email.split('@')[0] : ''].filter(Boolean).join(' · ');
          const right = it.amount != null ? V($s(it.amount), num(it.amount) < 0 ? 'bad' : 'good')
            : (it.due_date ? S('tag warn', `Due ${fmtClose(it.due_date)}`) : S('tag', cap(str(it.category || it.status).replace(/_/g, ' '))));
          return D('row led-row', S(cx('tag', tCls), tLbl), GR(B(str(it.detail || tLbl)), E(meta)), right);
        })) : nt('No call decisions for this filter yet.'),
        moreB(fLed.length > 10 && !exp.ledall, 'ledall', fLed.length),
        wkRows.length > 0 && sec('Weekly call stability', L(...wkRows.map(w => dgR(
          str(w.cycle_label), `${cap(str(w.cycle_status))}${w.commit_amount != null ? ` · Commit ${$(w.commit_amount)}` : ''}`,
          w.human_call != null ? $(w.human_call) : '—', w.wow_delta != null ? `${$s(w.wow_delta)} WoW` : 'Baseline',
          num(w.wow_delta) > 0 ? 'good' : (num(w.wow_delta) < 0 ? 'bad' : ''),
        )))),
        bmFacts.length > 0 && sec('Trailing accuracy benchmark', fFacts(bmFacts)),
        ft(nxt('accuracy', 'Full accuracy ledger')));
    },
    lock() {
      const n = m.an, wk = m.wk ? `week ${m.wk}` : 'this cycle', ov = m.ov, fb = ov.reduce((a, x) => a + (x.ru ? 0 : x.w), 0), fws = k => ov.slice(0, k).map(x => sNm(x));
      const who = ov.length > 3 ? `${ov.length} calls overdue (${fws(2).join(', ')} +${ov.length - 2} more).`
        : `${fws(3).join(' and ')} ${ov.length === 1 ? 'is' : 'are'} overdue.`;
      const pre = n ? [['Commit ', $(n.cs[0])], ['Most Likely ', $(n.cs[1])], ['Best Case ', $(n.cs[2])], ['Submitted ', `${m.ct.sub}/${m.ct.tot}`], abs(n.od) >= 1 && ['Judgment ', $s(n.od)]].filter(Boolean) : [];
      return D('', hd(`Lock ${wk} at ${$(n?.ml ?? 0)}?`, ov.length ? `${who} Uses ${$(fb || ov[0].w)} fallback.` : 'All calls in. Locking freezes this snapshot.'),
        fFacts(pre),
        nt(`Freezes the roll-up and fallbacks. ${OWN_R}`), errP(),
        A(act(K_BK, 'Keep open', '', '', dis()), okB('seal', busy ? 'Locking…' : 'Lock snapshot', K_LK)));
    },
    recap() {
      const n = m.an, [dA, dW] = n ? $v(n.ml, n.p50) : ['', ''];
      return D('', hd(`${m.wk ? `Week ${m.wk}` : (m.cl || 'Cycle')} is locked`, `${m.due ? m.due.split('·')[0].trim() + ' · ' : ''}${m.pr}`),
        rList([['Commit / Most Likely / Best Case', n ? n.cs.map($).join(' / ') : '—'], [`Won${n && n.q > 0 ? ` · ${round((n.w / n.q) * 100)}% of quota` : ''}`, $(n?.w ?? 0)]]),
        nt(`Finished ${dA} ${dW}. ${OWN_R}`), ft(act(K_HM, 'View snapshot', K_LK)));
    },
    setup_team() {
      if (!sd) initSd();
      const [els, tot, cntT, capR] = sdRows(sd), un = unmap(sd), uV = exp.sunmapall || un.length <= 6 ? un : un.slice(0, 6);
      return D('', hd('Your forecast team', 'Edit layers or archive reps safely.'),
        rTab('Team shape', PRESETS, PRESETS[sd.pre], 'spreset'),
        D('between wrap tool-row', sAct('saddmgr', 'Add leader', 'plus'), sAct('ask_org', 'Paste org chart in Claude', 'up')),
        un.length && SEC('block',
          BW(S('form-label', `New in HubSpot (${un.length})`), un.length > 1 && sAct('saddall', `Add all (${un.length})`, 'plus')),
          L(...uV.map((r, i) => R(GR(B(sdn(r)), E(`${r.email}${r.open_deal_count ? ` · ${r.open_deal_count} open` : ''}`)), sAct(`saddrep:${i}`, 'Add', 'plus')))),
          moreB(un.length > 6 && !exp.sunmapall, 'sunmapall', un.length)),
        tot > 10 && D('search-bar', inp('sflt', sQ, 'Filter team…', 60, 'Filter team'), S(`${K_MT} setup-count`, cntT)),
        D('rows setup-rows', ...els), D('setup-more', moreB(capR, 'sallnodes', tot)),
        errP(), A(cancelB(), okB('setup_schedule', 'Next: Schedule')));
    },
    setup_schedule() {
      if (!sd) initSd();
      const b = sdLayers(sd);
      const rs = [...b.keys()].sort((x, y) => y - x).map(d => {
        const g = b.get(d), lb = g.length > 1 && !g[0].rl.endsWith('s') ? `${g[0].rl}s` : g[0].rl, c = sdCur(d);
        sd.sm.set(d, c);
        return D('sched-row', D('', B(lb), E(d ? pl(g.length, 'person', 'people') : 'Final call')),
          sel(`swd:${d}`, WDAYS.map((w, i) => [i, w]), c.wd, `${lb} day`), sel(`stm:${d}`, TIMES, c.tm, `${lb} time`));
      });
      return D('', hd('Submission schedule', 'Set day and local time per layer.'),
        D('sched-row', S('muted', 'Cadence & TZ'), sel('scad', ['weekly', 'biweekly', 'monthly'].map(x => [x, cap(x)]), sd.cad, 'Cadence'), sel('stz', TZS, sd.tz, 'Timezone')),
        D('rows', ...rs), errP(), A(sAct('setup_team', 'Back', K_BK, K_LF), okB('save_setup', busy ? K_SV : 'Save team & schedule')));
    },
    notes() {
      const all = m.ins, ts = ['all', ...new Set(all.map(tagOf))];
      if (!ts.includes(nFlt)) nFlt = 'all';
      const vis = nFlt === 'all' ? all : all.filter(x => tagOf(x) === nFlt), sh = exp.nall || vis.length <= 8 ? vis : vis.slice(0, 8);
      return D('', hd(LBL_FN, all.length ? `${all.length} surfaced this cycle.` : 'None recorded this cycle.'),
        ts.length > 2 && rTab('Filter notes', ts.map(cap), cap(nFlt), 'nflt'),
        sh.length ? L(...sh.map(it => {
          const dn = it.deal_hubspot_id ? (m.ds.find(d => d.id === it.deal_hubspot_id)?.t || '') : '';
          return R(GR(B(it.note), E(`${it.display_name} · ${it.layer_label}${dn ? ` · ${dn}` : ''}`)), S('tag', cap(tagOf(it))));
        })) : nt('Add market or deal notes when submitting.'),
        moreB(vis.length > 8 && !exp.nall, 'nall', vis.length),
        A(all.length > 0 && sAct('ask_notes', 'Synthesize in Claude', 'up', K_LF), !m.lk && !roViewer() && m.an && nxt(`${K_ED}:${m.ak}`, 'Add note')));
    },
    thread() {
      return D('', hd('Weekly Claude thread', 'Save once so reminders reopen this thread.'),
        inp('thread_url', thInp, 'https://claude.ai/chat/…', 200, 'Claude thread URL'),
        nt('Paste claude.ai/chat/ or /project/, or clear.'), errP(), A(cancelB(), okB('save_thread', busy ? K_SV : 'Save link')));
    },
    ask() { const t = h('textarea', 'line-input', { name: 'prompt', ...al('Question for Claude') }); t.value = comp; return D('', hd('Continue in Claude', 'Review before handing off.'), t, A(cancelB(), okB('handoff', 'Hand off to Claude'))); },
    handed: () => D('', hd('Sent to Claude'), nt(comp), A(act(K_HM, backHomeLbl(), K_BK))),
    discard: () => D('', hd('Discard your changes?', 'The saved call stays.'), A(act('stay', 'Keep editing'), act('discarded', 'Discard', '', 'bad'))),
  };

  function paint(f = false) {
    if (dead) return;
    activeClr = null;
    dismissMlMenu();
    const body = (SCR[scr] || SCR[homeScr()] || SCR.home)();
    stage.replaceChildren(D(cx('panel', NARROW_SCR.test(scr) ? 'panel--narrow' : ''), busy && (scr === 'flows' || scr === 'scenario') && D('load-bar'), mast(), isHome() ? body : D('contents', body)));
    if (f && canFocus()) {
      const e = (typeof f === 'string' && [...stage.querySelectorAll('button')].find(b => b.dataset.go === f)) || qs('h2') || qs('button');
      if (e) { if (e.tagName === 'H2') e.tabIndex = -1; e.focus?.({ preventScroll: true }); }
    }
    rCtx();
  }

  const reset = (tm = null) => { const hS = tm === true ? K_MD : (tm === false ? K_HM : homeScr()); stack = []; inM = hS === K_MD; sc = 0; scr = hS; mKey = m.ak; rScp = null; rFlt = 0; pRep = ''; dirty = false; clr(); };
  const pop = () => { const p = stack.pop(); if (!p) return reset(); [scr, mKey, inM, sc, rScp, rFlt, pRep, lTrig] = p; clr(); };

  async function sync(force = false, scenario) {
    if (!refP) return;
    const hasS = scenario !== undefined;
    if (hasS) { if (busy) return; busy = true; loadKey = scenario || ''; clr(); paint(); }
    try {
      const np = await refP({ force, silent: !force && !hasS, ...(hasS ? { scenario } : {}) });
      if (hasS) { busy = false; loadKey = ''; }
      if (np && !dead) {
        m = buildForecastModel(np);
        if (hasS) reset();
        else if (force && scr === K_ED && eKey) startEd(eKey);
        paint(hasS);
      } else if (hasS) paint();
    } catch (e) {
      if (hasS) { busy = false; loadKey = ''; err = errDetail(e, 'Could not switch scenario.'); paint(); }
    }
  }

  async function write(action, payload, fb) {
    clr();
    if (!callT) return true;
    busy = true; paint();
    try { const r = extractToolJson(await callT({ name: 'manage_forecast', arguments: { action, program: m.sl, payload } }), fb); busy = false; return r || true; }
    catch (e) { busy = false; err = errDetail(e, fb); errC = /version conflict|expected version/i.test(err); paint(); return false; }
  }

  async function sendNudge(bulk) {
    const [, t] = nRec();
    if (busy || !t) return;
    nMsg = ''; nOk = true;
    if (!callT) return cpDraft(nDraft(t)[7], true);
    const pl = { ...(bulk ? { mode: 'all_overdue', include_stale: true } : { target_node_keys: [t.k] }), channel: 'email', ...cyc() };
    const res = await write(K_ND, pl, 'Nudge failed.');
    if (!res) return;
    if (res.delivery_mode === 'copy_fallback') { nOk = false; nMsg = res.message || 'Email off — draft copied.'; return cpDraft(nDraft(t)[7], true); }
    nOk = res.status === 'sent' || num(res.sent_count) > 0;
    nMsg = str(res.message) || (nOk ? 'Claude reminder sent.' : 'No overdue recipients.');
    paint(true);
  }

  async function subEdit() {
    if (busy) return;
    const n = by(eKey);
    if (!n) return;
    const own = n.k === m.ak, vO = !own && !n.ru, ed = edOf(n), cd = curD();
    const fail = (mg, s) => { err = mg; const e = qs('#fo-fc-err'); if (e) e.textContent = mg; qs(s)?.focus?.(); };
    let c, ml, bc;
    if (!vO) {
      const rw = [0, 1, 2].map(i => str(dr[`n${i}`])), b = rw.findIndex(v => !/^\d+(\.\d{1,3})?$/.test(v));
      if (b !== -1) return fail('Enter a number >= 0 (in $K).', `[name="n${b}"]`);
      [c, ml, bc] = rw.map(v => v * 1000);
      if (c > ml || ml > bc) return fail('Most Likely must sit between Commit and Best Case.', '[name="n1"]');
    }
    const df = ed.filter(d => vds[d.id]?.dirty && vds[d.id]?.v);
    const chD = ed.length === 1 ? (vds[ed[0].id]?.v ? [ed[0]] : []) : (df.length ? df : (vO && cd && vds[cd.id]?.v ? [cd] : []));
    const needV = ed.find(d => str(vds[d.id]?.why) && !vds[d.id]?.v) || ((ed.length === 1 || vO) && ed.length && !chD.length ? (cd || ed[0]) : null);
    if (needV) { const ni = ed.indexOf(needV); if (ni !== -1 && ni !== dIdx) { dIdx = ni; paint(); } return fail(`Choose a verdict for ${needV.t}.`, '[role="radio"]'); }
    const oV = [], sv = [];
    chD.forEach(d => { const v = vds[d.id], w = str(v.why); oV.push({ hubspot_id: d.id, category: lo(v.v).replace(' ', '_'), ...(w ? { note: w } : {}) }); sv.push({ t: d.t, v: v.v, w }); });
    const iT = str(dr.insight);
    if (!await write('submit', {
      node_key: n.k, submission_kind: own ? 'submission' : 'assessment', expected_version: n.ver, ...cyc(),
      ...(!vO ? { commit_amount: c, most_likely_amount: ml, best_case_amount: bc } : {}),
      ...(dr.note ? { rationale: str(dr.note) } : {}), ...(oV.length ? { deal_verdicts: oV } : {}),
      ...(iT ? { field_insights: [{ tag: iTag || K_GN, note: iT, ...(cd ? { deal_hubspot_id: cd.id } : {}) }] } : {}),
    }, 'Save failed.')) return;
    const vs = {};
    for (const k in vds) vs[k] = { ...vds[k] };
    lastSv = n.k;
    saved[n.k] = { ...dr, vs, sv, v: sv.length > 1 ? `${sv.length} verdicts` : (sv[0]?.v || ''), tg: iTag };
    dirty = false; stack = []; scr = 'saved'; paint(true);
    void sync();
  }

  async function subSetup() {
    if (busy || !sd) return;
    const b = sdLayers(sd), ls = [...b.keys()].sort((x, y) => x - y).map(d => {
      const c = sdCur(d);
      return { layer_depth: d, layer_label: b.get(d)[0].rl, due_weekday: c.wd, due_time_local: c.tm };
    }), d0 = ls[0] || { due_weekday: sd.fW, due_time_local: sd.fT };
    if (!await write('configure', {
      title: sd.ti, cadence: sd.cad, final_due_weekday: d0.due_weekday, final_due_time_local: d0.due_time_local, timezone: sd.tz, layer_schedules: ls,
      nodes: sd.ns.map(n => ({ node_key: n.k, parent_key: n.p || null, node_type: n.ru ? 'rollup' : 'rep', display_name: str(n.l || n.k), layer_label: str(n.rl || 'AE'), ...(n.em ? { owner_email: n.em } : {}), is_active: true })),
    }, 'Setup failed.')) return;
    sd = null; notice = 'Team & schedule saved.'; reset(); paint(true);
    void sync(true);
  }

  async function subThread() {
    if (busy) return;
    const v = thInp.trim();
    if (v && !/^https:\/\/claude\.ai\/(?:chat|project)\/[A-Za-z0-9_-]{8,128}(?:[/?#].*)?$/.test(v)) { err = 'Use a https://claude.ai/chat/ or /project/ link.'; return paint(); }
    if (!await write('link_thread', { node_key: m.ak, claude_thread_url: v || null }, 'Save failed.')) return;
    m.th = v || null; notice = v ? 'Claude thread linked.' : 'Claude thread cleared.'; reset(); paint(true);
    void sync();
  }

  function cpDraft(txt, f) {
    Promise.resolve(copyTextToClipboard(document, txt)).finally(() => { if (!dead) { copied = true; paint(f); } });
  }

  async function openFlow(slug, title) {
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

  function go(key, f = true) {
    lTrig = '';
    const ix = key.indexOf(':'), a = ix === -1 ? key : key.slice(0, ix), g = ix === -1 ? '' : key.slice(ix + 1);
    if (m.lk && /^(?:save|edit|nudge|seal|lock)$/.test(a)) return;
    if (roViewer() && /^(?:save|edit|nudge|seal|lock|setup_team|setup_schedule|save_setup|thread|save_thread|send_nudge|send_all_nudge)$/.test(a)) return;
    if (/^(?:nall|oddsall|sunmapall|sallnodes|accall|ledall|mixall|teamall|playall|pdealsall|rplaysall|wonall)$/.test(a)) { exp[a] = 1; return paint(); }
    const pm = /^(vote|itag|rflt|rsort|lflt|nflt|spreset|channel|target|mdim|pcat)(\d+)$/.exec(a);
    if (pm) {
      const k = pm[1], i = +pm[2];
      if (k === 'vote') { const d = curD(); if (d) vds[d.id] = { ...(vds[d.id] || { why: '' }), v: VERDICTS[i] || '', dirty: true }; dirty = true; err = ''; }
      else if (k === 'itag') { iTag = INSIGHT_TAGS[i] || K_GN; dirty = true; }
      else if (k === 'rflt') rFlt = i;
      else if (k === 'rsort') rSort = i;
      else if (k === 'lflt') { lFlt = i; exp.ledall = 0; }
      else if (k === 'nflt') { nFlt = ['all', ...new Set(m.ins.map(tagOf))][i] || 'all'; exp.nall = 0; }
      else if (k === 'spreset') initSd(i);
      else if (k === 'channel') { ch = i; copied = false; nMsg = ''; }
      else if (k === 'mdim') { const ds = mixDims(); mDim = ds[i] || ds[0] || ''; exp.mixall = 0; }
      else if (k === 'pcat') { const cs = playCats(); pCat = cs[i] || 'all'; exp.playall = 0; }
      else { const r = recs()[i]; if (r) nKey = r.k; copied = false; nMsg = ''; }
      return paint(key);
    }
    switch (a) {
      case 'open_url': { const u = safeHubSpotUrl(g); if (u) openL?.(u); return; }
      case 'save': return void subEdit();
      case 'save_setup': return void subSetup();
      case 'save_thread': return void subThread();
      case 'refresh': return void sync(true);
      case 'scn': return void sync(false, g);
      case 'flow': { const f0 = SUITE_FLOWS.find(x => x[0] === g); return void openFlow(g, f0 ? f0[1] : g); }
      case 'all_pkgs': return void openLib?.();
      case 'dsort': {
        const [dk, col] = g.split(':'), st = df[dk];
        if (!st || !col) return;
        if (st.by === col) st.dir = -st.dir;
        else { st.by = col; st.dir = dk === 'odds' && col === 'iso' ? 1 : -1; }
        exp[dk === 'odds' ? 'oddsall' : (dk === 'won' ? 'wonall' : 'pdealsall')] = 0;
        return paint(key);
      }
      case 'dclear': {
        const st = df[g];
        if (!st) return;
        st.q = ''; st.rep = '';
        exp[g === 'odds' ? 'oddsall' : (g === 'won' ? 'wonall' : 'pdealsall')] = 0;
        return paint(f);
      }
      case 'odds_rep': push(key); df.odds.rep = g; df.odds.q = ''; exp.oddsall = 0; scr = 'odds'; return paint(f);
      case 'pc_clear_rep': pRep = ''; exp.playall = 0; return paint(f);
      case 'pc_rep': push(key); pRep = g; pCat = 'all'; exp = {}; scr = 'play_list'; return paint(f);
      case 'run_play': {
        const p = m.pc?.ps.find(x => x.play_id === g) || m.pc?.ps[0];
        if (!p) return;
        const pds = m.pc.ds.filter(d => d.play_id === p.play_id).slice(0, 3).map(d => `${d.dealname} (${$(d.amount)})`).join(', ');
        comp = `Run GTM play “${p.headline}” (${$(p.dollar_impact)} impact, ${p.owner_name || p.owner_scope || 'Team'}). Action: ${p.recommended_action}${p.inspection_question ? ` Forecast question: ${p.inspection_question}` : ''}${pds ? ` Key deals: ${pds}.` : ''}`;
        push(key); scr = 'ask'; return paint(true);
      }
      case 'manage': return void openM?.();
      case 'customize': return void openE?.();
      case 'dprev': case 'dnext': dIdx = max(0, min(edOf(edN()).length - 1, dIdx + (a === 'dnext' ? 1 : -1))); return paint();
      case 'match_sum': { const n = edN(); if (n?.cr) { [dr.n0, dr.n1, dr.n2] = n.cr.slice(0, 3).map(toK); dirty = true; err = ''; paint(); } return; }
      case 'roll_root': rScp = null; return paint(f);
      case 'subroll': push(key); rScp = g || null; scr = K_RL; return paint(f);
      case 'saddmgr': if (sd) { let i = sd.ns.length + 1; while (sd.ns.some(n => n.k === `leader_${i}`)) i++; sd.ns.push(mkN(`leader_${i}`, sd.ns.find(n => !n.p)?.k || null, true, 'New Manager', 'Manager')); paint(); } return;
      case 'saddrep': case 'saddall': if (sd) { const un = unmap(sd), [dp] = dDepths(sd.ns), p = sd.ns.filter(n => n.ru).sort((x, y) => dp.get(y.k) - dp.get(x.k))[0]?.k || null; (a === 'saddall' ? un : (un[+g] ? [un[+g]] : [])).forEach(r => sd.ns.push(mkN(r.email, p, false, sdn(r), 'AE', r.email))); paint(); } return;
      case 'srm': if (sd) { const tg = sd.ns.find(n => n.k === g); if (tg) sd.ns = sd.ns.filter(n => n.k !== g).map(n => (n.p === g ? { ...n, p: tg.p } : n)); paint(); } return;
      case 'ask_deal': {
        const d = m.ds.find(x => x.id === g) || m.ds[0];
        if (!d) return;
        comp = `Inspect open deal “${d.t}” (${$(d.a)}, ${d.sg}, ${d.od} win odds, close ${d.cl}, owner ${d.p}).${d.rsn ? ` Signal: ${d.rsn}` : ''} What specific actions or questions move this to close?`;
        push(key); scr = 'ask'; return paint(true);
      }
      case 'ask_won': {
        const d = m.won.find(x => x.id === g) || m.won[0];
        if (!d) return;
        comp = `Review closed-won deal “${d.t}” (${$(d.a)}, closed ${d.cl}, owner ${d.p}). What win patterns, repeatable plays, or expansion angles stand out?`;
        push(key); scr = 'ask'; return paint(true);
      }
      case 'ask_notes': case 'ask_org':
        comp = a === 'ask_notes' ? `Synthesize ${m.ins.length} field notes for ${m.mL}.`
          : `Configure ${m.sl} via manage_forecast(action='configure') from the org chart I paste next.`;
        push(key); scr = 'ask'; return paint(true);
      case 'seal': if (!busy && !m.lk) write(K_LK, cyc(), 'Lock failed.').then(ok => { if (ok) { m.lk = true; reset(); scr = 'recap'; paint(true); void sync(); } }); return;
      case 'copy_nudge': { const [, t] = nRec(); if (t) cpDraft(nDraft(t)[7], f); return; }
      case 'send_nudge': case 'send_all_nudge': return void sendNudge(a === 'send_all_nudge');
      case 'cancel': case 'discarded': dirty = false; err = ''; pop(); return paint(a === 'cancel' ? (f ? (lTrig || true) : false) : true);
      case 'stay': scr = K_ED; return paint(true);
      case K_BK: case K_HM:
        if (scr === 'discard' || (dirty && scr === K_ED)) { scr = scr === 'discard' ? K_ED : 'discard'; return paint(true); }
        return a === K_BK ? (pop(), paint(f ? (lTrig || true) : false)) : (reset(), paint(f));
      case 'weekly': case K_MD: reset(a === K_MD); return paint(f);
      case 'ml_open_only': { const p = stack.pop(); sc = 3; scr = p ? p[0] : 'range'; clr(); return paint(f); }
      case 'case': { const mf = inM; reset(m.engine === 'play_calling' ? null : mf); sc = +g || 0; return paint(f); }
      case 'handoff': { const q = comp.trim(); if (!q) return void qs('textarea')?.focus?.(); sendM?.(q); stack = []; scr = 'handed'; return paint(true); }
    }
    push(key);
    exp = {}; copied = false; nMsg = '';
    if (a === 'detail') mKey = g || m.ak;
    else if (a === 'odds') { df.odds.rep = ''; df.odds.q = ''; }
    else if (a === 'won_deals') { df.won.rep = ''; df.won.q = ''; }
    else if (a === 'deal_detail') dId = g || m.ds[0]?.id || '';
    else if (a === 'play_detail') { pId = g || m.pc?.ps[0]?.play_id || ''; df.pds.rep = ''; df.pds.q = ''; }
    else if (a === 'play_list') pRep = '';
    else if (a === K_RL) rScp = null;
    else if (a === K_ND) {
      const cu = scr === 'detail' ? by(mKey) : (scr === K_RL && rScp ? by(rScp)?.ks.find(k => k.k !== m.ak && (k.ov || k.st)) : null);
      if (cu && cu.k !== m.ak && (cu.ov || cu.st)) nKey = cu.k;
    }
    else if (a === 'ask') comp = m.ht;
    else if (a === K_ED) startEd(g || m.top?.k || m.ak);
    else if (a === 'thread') { thInp = m.th || ''; err = ''; }
    notice = ''; scr = a; paint(f);
  }

  const onClick = e => { const b = e.target?.closest?.('[data-go], [data-g]'); if (b && root.contains(b)) go(b.dataset.go || b.dataset.g, e.detail === 0); };
  const onInput = e => {
    const t = e.target;
    if (!t) return;
    const nm = t.name, val = t.value;
    if (t.inputMode === 'decimal') t.style.setProperty('--digits', '' + max(1, val.length));
    if (nm === 'prompt') return void (comp = val);
    if (nm === 'thread_url') return void ((thInp = val), (err = ''));
    if (nm === 'ntarget') { if (val !== nKey) { nKey = val; copied = false; nMsg = ''; paint(); } return; }
    if (nm === 'sflt' && sd) {
      if (val === sQ) return;
      sQ = val;
      const [els, tot, cntT, capR] = sdRows(sd), ce = qs('.setup-count');
      qs('.setup-rows')?.replaceChildren(...els);
      if (ce) ce.textContent = cntT;
      qs('.setup-more')?.replaceChildren(...(capR ? [moreB(true, 'sallnodes', tot)] : []));
      return;
    }
    if (nm && /^(?:dq|drep):/.test(nm)) {
      const [pk, dk] = nm.split(':'), st = df[dk];
      if (!st) return;
      const expK = dk === 'odds' ? 'oddsall' : (dk === 'won' ? 'wonall' : 'pdealsall');
      if (pk === 'drep') { if (val !== st.rep) { st.rep = val; exp[expK] = 0; paint(); } return; }
      if (val === st.q) return;
      st.q = val; exp[expK] = 0;
      const items = dk === 'odds' ? m.ds : (dk === 'won' ? m.won : (m.pc?.ds.filter(d => d.play_id === (pId || m.pc?.ps[0]?.play_id)).map(d => ({
        id: str(d.hubspot_id), t: str(d.dealname || d.hubspot_id, 'Deal'), p: str(d.owner_name, 'Unassigned'),
        sg: str(d.dealstage, 'Open'), iso: str(d.close_date), cl: fmtClose(d.close_date), a: num(d.amount), rf: str(d.signal_detail),
      })) || []));
      const [rows, cnt, more] = dealParts(dk, items, d => dealRow(dk, d), dk === 'odds' ? 12 : (dk === 'won' ? 15 : 8), expK, 'No deals in scope.');
      qs('.deal-list-host')?.replaceChildren(...rows);
      const ce = qs('.deal-count'); if (ce) ce.textContent = cnt;
      qs('.deal-more-host')?.replaceChildren(...(more ? [more] : []));
      return;
    }
    if (sd && nm) {
      const [p, k] = nm.split(':'), mf = { sr: 'rl', sn: 'l', sp: 'p' }[p];
      if (p === 'scad' || p === 'stz') return void (sd[p === 'scad' ? 'cad' : 'tz'] = val);
      if (mf) { const nd = sd.ns.find(x => x.k === k), nv = p === 'sp' ? (val || null) : val; if (nd && nd[mf] !== nv) { nd[mf] = nv; if (p === 'sp') paint(); } return; }
      if (p === 'swd' || p === 'stm') { const c = sdCur(+k); c[p === 'swd' ? 'wd' : 'tm'] = p === 'swd' ? +val : val; return void sd.sm.set(+k, c); }
    }
    if (nm === 'why') { const d = curD(); if (d) vds[d.id] = { ...(vds[d.id] || { v: '' }), why: val, dirty: true }; dirty = true; return clrErr(); }
    if (nm) {
      dirty = true; dr[nm] = val;
      if (/^n[012]$/.test(nm)) { const j = qs('#fo-fc-judg'), n = edN(); if (j && n) [j.textContent, j.className] = liveJ(n); }
      clrErr();
    }
  };
  function setTip(hit, on) {
    const g = hit?.closest?.('.gauge'), tip = g?.querySelector?.('.g-tip');
    if (!tip) return;
    if (!on) { tip.classList.remove('on'); return; }
    const txt = hit.getAttribute('data-tip');
    if (!txt) return;
    tip.textContent = txt;
    const p = num(hit.getAttribute('data-tx')), gw0 = g.clientWidth || 0;
    if (gw0 > 0) {
      const tw = tip.offsetWidth || min(220, txt.length * 7.5 + 18), pad = min(48, (tw / 2 / gw0) * 100 + 1);
      tip.style.left = `${max(pad, min(100 - pad, p))}%`;
    } else {
      tip.style.left = `${max(15, min(85, p))}%`;
    }
    tip.classList.add('on');
  }
  const hitOf = e => e.target?.closest?.('.g-hit[data-tip]');
  const onOver = e => { const h0 = hitOf(e); if (h0 && root.contains(h0)) setTip(h0, true); };
  const onOut = e => {
    const h0 = hitOf(e);
    if (!h0 || !root.contains(h0)) return;
    const rel = e.relatedTarget?.closest?.('.g-hit[data-tip]');
    if (rel !== h0 && (!rel || rel.closest?.('.gauge') !== h0.closest?.('.gauge'))) setTip(h0, false);
  };
  const onFocus = e => {
    if (e.target?.inputMode === 'decimal') try { e.target.select(); } catch {}
    const h0 = hitOf(e);
    if (h0 && root.contains(h0)) setTip(h0, true);
  };
  const onBlur = e => { const h0 = hitOf(e); if (h0 && root.contains(h0)) setTip(h0, false); };
  const onOutMl = e => { if (mlMenu && !mlMenu.b.parentElement?.contains(e.target)) dismissMlMenu(); };
  const onKey = e => {
    if (dead) return;
    const k = e.key, tg = e.target;
    if (mlMenu) {
      if (k === 'Escape') { e.preventDefault(); return dismissMlMenu(true); }
      if (/^(?:ArrowUp|ArrowDown|Home|End)$/.test(k)) {
        e.preventDefault();
        const bs = [...mlMenu.list.children];
        bs[k === 'Home' ? 0 : (k === 'End' ? bs.length - 1 : 1 - max(0, bs.indexOf(document.activeElement)))]?.focus?.({ preventScroll: true });
      }
      return;
    }
    if ((k === 'Enter' || k === ' ') && tg?.matches?.('.g-hit[data-g]') && root.contains(tg)) { e.preventDefault(); return go(tg.dataset.g, true); }
    if (k === 'Escape') {
      if (activeClr) { e.preventDefault(); return activeClr(); }
      if (!isHome()) { e.preventDefault(); return go(K_BK, true); }
      return;
    }
    if (k === 'Enter' && tg?.tagName === 'INPUT' && root.contains(tg) && scr === K_ED) { e.preventDefault(); return go('save', true); }
    if (!k.startsWith('Arrow')) return;
    const g = tg?.closest?.('[role="radiogroup"], .options, .list, .rows');
    if (!g || !root.contains(g)) return;
    const bs = [...g.querySelectorAll('button:not(:disabled)')], i = bs.indexOf(tg);
    if (i === -1) return;
    e.preventDefault();
    const nx = bs[(i + (/Right|Down/.test(k) ? 1 : bs.length - 1)) % bs.length];
    if (nx.getAttribute('role') === 'radio') go(nx.dataset.go, true);
    else nx.focus?.();
  };

  const evs = op => [['click', onClick], ['input', onInput], ['change', onInput], ['focusin', onFocus], ['focusout', onBlur], ['pointerover', onOver], ['pointerout', onOut]].forEach(([t, fn]) => root[`${op}EventListener`](t, fn));
  evs('add');
  document.addEventListener('keydown', onKey);
  document.addEventListener('pointerdown', onOutMl, true);
  document.addEventListener('focusin', onOutMl, true);

  let lastW = 0, ro = null;
  if (typeof view?.ResizeObserver === 'function') {
    ro = new view.ResizeObserver(() => { const w = gw(); if (w !== lastW) { lastW = w; if (isHome() || scr === 'range') paint(); } });
    ro.observe(root);
  }

  const bCls = on => document.body?.classList?.toggle('is-forecast-surface', on);
  bCls(true);
  paint();

  return {
    setView(v) { if (!dead) { stack = []; scr = viewScr(v); inM = scr === K_MD || scr === 'stages'; clr(); paint(); } },
    updatePayload(p) { if (!dead) { m = buildForecastModel(p); paint(); } },
    destroy() { dead = true; activeClr = null; dismissMlMenu(); ro?.disconnect?.(); evs('remove'); document.removeEventListener('keydown', onKey); document.removeEventListener('pointerdown', onOutMl, true); document.removeEventListener('focusin', onOutMl, true); bCls(false); root.remove(); },
  };
}
