// Strict schema validator for ForkOps native Sales Analytics dashboard payloads.
import { ATTRS, COLORS, DASH_PATTERNS, PATH_D_RE, POINTS_RE, SVG_CLASSES, TAGS } from './dashboard-core.js';
import { COLOR_TOKENS, HEX_RE, LOGO_RE, THEME_PRESETS } from './design-system/theme.js';
import { hasControlChar, isPlainObject, safeHubSpotUrl } from './shared/format.js';

export { ATTRS, COLORS, DASH_PATTERNS, PATH_D_RE, POINTS_RE, SVG_CLASSES, TAGS };
const S = s => new Set(s.split(' '));
export const METRICS = S('pacing pipeline_movement sales_trends coverage where_we_win win_rate_by_rep median_deal_size');
const VERDICTS = S('good moderate bad');
const FLOW_VERDICTS = S('good moderate bad neutral');
const BUCKET_CATEGORIES = S('inflow won slipped erosion');
const CHART_STATES = S('ready zero empty cant_compute syncing');
const LEGEND_KINDS = S('current compare compare2 goal');
const BRIDGE_WINDOWS = S('day yesterday week mtd qtd custom');
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const WIN_LENSES = S('momentum mix alignment');
const WIN_UNITS = S('dollars deals');
const SCORECARD_CELL_KINDS = S('plain delta cc status spark');
const RECORD_KEYS = 'id name amount stage closed owner'.split(' ');
const RECORD_KEY_SET = new Set([...RECORD_KEYS, 'url']);
const MAX_LOGO_URI = 65536;
const TONES = S('positive adverse caution neutral unavailable');
const SECTION_IDS = S('goal_pacing quarterly_bookings rep_detail');
const SWATCHES = S('accent accent-soft goal');
const SERIES_IDS = S('current previous_quarter same_quarter_last_year goal linear_ref run implied');
const REC_PRIMITIVES = S('waterfall combo line bar dumbbell distribution scatter funnel heatmap');
const REC_CATEGORIES = S('forecast_risk deal_rescue next_quarter_cliff operating_leverage strategic_shift');
const REC_HORIZONS = S('this_quarter next_quarter structural');

function fail(m = 'Invalid dashboard') { throw new Error(m); }
function obj(v) { if (!isPlainObject(v)) fail(); }
function arr(v, max, min = 0) { if (!Array.isArray(v) || v.length < min || v.length > max) fail(); return v; }
function fin(...vals) { for (const v of vals) if (!Number.isFinite(v)) fail(); }
const keysOf = k => (typeof k === 'string' ? k.split(' ') : k);
function optStr(o, keys, max = 4000) { for (const k of keysOf(keys)) if (o[k] != null) string(o[k], max); }
function reqStr(o, keys, max = 4000) { for (const k of keysOf(keys)) string(o[k], max); }
function optUrl(u) { if (u != null && !safeHubSpotUrl(u)) fail(); }
function optIso(o, keys) { for (const k of keysOf(keys)) if (o[k] != null && (typeof o[k] !== 'string' || !ISO_DATE_RE.test(o[k]))) fail(); }
function string(v, max = 4000) { if (typeof v !== 'string' || v.length > max) fail(); return v; }
function noControl(v, max) { const t = string(v, max); if (hasControlChar(t)) fail(); return t; }
function verdict(v) { if (v != null && !VERDICTS.has(v)) fail(); }
function tone(v) { if (v != null && !TONES.has(v)) fail(); }
function percent(v) { if (!Number.isFinite(v) || v < 0 || v > 100) fail(); }

function validateTheme(t) {
  obj(t);
  if (t.preset != null && (typeof t.preset !== 'string' || !Object.hasOwn(THEME_PRESETS, t.preset))) fail();
  if (t.colors != null) {
    obj(t.colors);
    for (const [k, v] of Object.entries(t.colors)) if (!COLOR_TOKENS.includes(k) || typeof v !== 'string' || !HEX_RE.test(v)) fail();
  }
  if (t.css_vars != null) {
    obj(t.css_vars);
    for (const [k, v] of Object.entries(t.css_vars)) if (!k.startsWith('--') || !COLOR_TOKENS.includes(k.slice(2)) || typeof v !== 'string' || !HEX_RE.test(v)) fail();
  }
  for (const k of COLOR_TOKENS) if (t[k] != null && (typeof t[k] !== 'string' || !HEX_RE.test(t[k]))) fail();
  if (t.brand_name != null) noControl(t.brand_name, 64);
  if (t.subtitle != null) noControl(t.subtitle, 120);
  if (t.logo_data_uri != null && !LOGO_RE.test(noControl(t.logo_data_uri, MAX_LOGO_URI))) fail();
}

function validateStatus(s) {
  if (s == null) return;
  obj(s);
  string(s.label, 60); tone(s.tone); verdict(s.verdict);
  optStr(s, ['tooltip', 'title'], 400);
}

function validateLines(lines, max) {
  for (const l of arr(lines, max)) {
    obj(l);
    string(l.label, 120); string(l.value, 80); tone(l.tone); verdict(l.verdict);
    if (l.sub != null) string(l.sub, 80);
    if (l.tooltip != null) string(l.tooltip, 600);
    if (l.action != null && l.action !== 'drill') fail();
  }
}

function validateExecutiveKpis(kpis) {
  for (const kpi of arr(kpis, 6)) {
    obj(kpi);
    string(kpi.id, 64); reqStr(kpi, ['label', 'value'], 80); string(kpi.context, 600);
    optStr(kpi, ['delta'], 80); optStr(kpi, ['detail'], 200);
    if (kpi.tone != null && !['neutral', 'positive', 'adverse', 'caution'].includes(kpi.tone)) fail();
    if (kpi.metric != null && !METRICS.has(kpi.metric)) fail();
    if (kpi.rows != null) validateLines(kpi.rows, 2);
    if (kpi.spark != null) { validateCharts([kpi.spark], new Set()); optStr(kpi.spark, ['tooltip'], 200); }
    optStr(kpi, 'label_role label_subject meta_text cant_compute value_suffix', 160);
    if (kpi.bar != null) {
      obj(kpi.bar);
      percent(kpi.bar.fill_pct); percent(kpi.bar.target_pct);
      verdict(kpi.bar.verdict);
    }
    validateStatus(kpi.status);
    if (kpi.delta_pill != null) { obj(kpi.delta_pill); string(kpi.delta_pill.value, 40); string(kpi.delta_pill.base, 60); verdict(kpi.delta_pill.verdict); }
  }
}

function validateAttentionSignals(signals) {
  for (const sig of arr(signals, 6)) {
    obj(sig);
    reqStr(sig, ['id', 'label'], 64); string(sig.title, 200); string(sig.detail, 400);
    if (!['risk', 'watch', 'highlight'].includes(sig.severity)) fail();
    if (sig.deal_ids != null) for (const id of arr(sig.deal_ids, 5000)) string(id, 128);
    for (const rec of arr(sig.records, 5000)) {
      obj(rec);
      for (const k of Object.keys(rec)) if (!RECORD_KEY_SET.has(k)) fail();
      reqStr(rec, RECORD_KEYS, 400); optUrl(rec.url);
    }
  }
}

function validateStoryDrill(drill) {
  obj(drill); fin(drill.total, drill.rep_count, drill.deal_count); string(drill.total_exact, 60);
  for (const rep of arr(drill.reps, 500)) {
    obj(rep); reqStr(rep, 'id name quota_disp pace_disp closed_won_exact', 200);
    fin(rep.deal_count, rep.closed_won); verdict(rep.verdict);
    for (const d of arr(rep.deals, 5000)) { reqStr(d, 'id name closed stage amount_exact', 400); fin(d.amount); optUrl(d.url); }
  }
}

export function validateBridgeWindow(w) {
  obj(w);
  if (!['ready', 'zero', 'cant_compute', 'syncing'].includes(w.state)) fail();
  reqStr(w, 'label headline support start_disp end_disp net_disp range', 600);
  optIso(w, 'from_date start_date end_date history_starts_date');
  if (w.history_anchored != null && typeof w.history_anchored !== 'boolean') fail();
  for (const n of arr(w.named, 10)) string(n, 40);
  if (w.flow_summary != null) {
    const fs = w.flow_summary; obj(fs);
    reqStr(fs, 'added_disp won_disp slipped_disp erosion_disp read_label', 80);
    string(fs.read_detail, 400);
    optStr(fs, 'net_pct_disp', 40);
    if (!FLOW_VERDICTS.has(fs.verdict)) fail();
  }
  for (const b of arr(w.buckets, 12)) {
    reqStr(b, 'key label disp exact', 120); fin(b.signed, b.count); if (b.count < 0) fail();
    if (b.category != null && !BUCKET_CATEGORIES.has(b.category)) fail();
    optStr(b, 'tooltip', 600);
    for (const d of arr(b.deals, 5000)) {
      reqStr(d, 'id name co owner change stage impact', 400); fin(d.imp); optUrl(d.url);
      for (const f of arr(d.fields, 8)) { if (!Array.isArray(f) || f.length !== 3) fail(); for (const p of f) string(p, 200); }
    }
  }
  return w;
}

export function validateMovementRangeResponse(resp) {
  obj(resp); validateBridgeWindow(resp.window);
  if (resp.callout != null) string(resp.callout, 200);
  if (resp.period != null) string(resp.period, 40);
  optIso(resp, ['earliest_history_date']);
  if (resp.meta != null) validateMeta(resp.meta);
  return resp;
}

function validateMovementBounds(bounds) {
  obj(bounds);
  if (bounds.period != null) string(bounds.period, 40);
  optIso(bounds, ['max_date', 'quarter_start', 'earliest_history_date']);
}

function validateBridge(bridge) {
  obj(bridge);
  for (const [k, w] of Object.entries(bridge)) { if (!BRIDGE_WINDOWS.has(k)) fail(); validateBridgeWindow(w); }
}

function validateCoverageLedger(ledger, rows) {
  obj(ledger); string(ledger.compare_label, 80);
  for (const r of arr(ledger.rows, 500)) {
    reqStr(r, ['row_id', 'name', 'open_disp', 'remaining_disp', 'coverage_disp'], 200);
    if (rows.size && !rows.has(r.row_id)) fail();
    optStr(r, ['delta_disp', 'status_label', 'reason'], 300);
    verdict(r.verdict); verdict(r.delta_verdict);
  }
}

function validateWinView(view, choiceRows, cardRecords) {
  string(view.headline, 600); optStr(view, ['support', 'provenance'], 600);
  validateCharts(view.charts, choiceRows);
  if (view.scorecard != null) {
    const sc = view.scorecard; obj(sc);
    for (const col of arr(sc.columns, 8, 2)) string(col.label, 60);
    if (sc.note != null) string(sc.note, 300);
    for (const r of arr(sc.rows, 50)) {
      string(r.name, 200);
      if (r.row_id != null && !choiceRows.has(string(r.row_id, 64))) fail();
      if (r.open_ids !== undefined && arr(r.open_ids, 5000).some(id => typeof id !== 'string' || !Object.hasOwn(cardRecords, id))) fail();
      if (!Array.isArray(r.cells) || r.cells.length !== sc.columns.length - 1) fail();
      for (const c of r.cells) {
        string(c.text, 160);
        if (c.sub != null) string(c.sub, 80);
        if (c.kind !== undefined && !SCORECARD_CELL_KINDS.has(c.kind)) fail();
        verdict(c.verdict);
        if (c.points != null && (typeof c.points !== 'string' || c.points.length > 400 || !POINTS_RE.test(c.points))) fail();
        if (c.tooltip != null) string(c.tooltip, 400);
      }
    }
  }
}

function validateWinLenses(lenses, choiceRows, cardRecords) {
  const seenIds = new Set();
  for (const lens of arr(lenses, 4, 1)) {
    if (!isPlainObject(lens) || !WIN_LENSES.has(lens.id) || seenIds.has(lens.id)) fail();
    seenIds.add(lens.id);
    string(lens.label, 80);
    validateWinView(lens, choiceRows, cardRecords);
    if (lens.default_unit != null && !WIN_UNITS.has(lens.default_unit)) fail();
    if (lens.units != null) {
      obj(lens.units);
      const keys = Object.keys(lens.units);
      if (!keys.length || keys.some(k => !WIN_UNITS.has(k))) fail();
      for (const k of keys) {
        const u = lens.units[k]; obj(u);
        string(u.label, 24);
        validateWinView(u, choiceRows, cardRecords);
      }
    }
  }
}

function validateHero(hero) {
  obj(hero); reqStr(hero, 'eyebrow value context', 200);
  optStr(hero, 'summary note tooltip label_role label_subject value_exact headline provenance verdict_detail', 600);
  tone(hero.note_tone);
  if (hero.action !== undefined && hero.action !== 'goals') fail();
  for (const [f, lm, tm] of [[hero.sample, 40, 400], [hero.assumptions, 60, 1200]]) if (f != null) { string(f.label, lm); string(f.text, tm); }
  if (hero.primary_stat != null) {
    const ps = hero.primary_stat; obj(ps);
    reqStr(ps, 'value label', 80);
    optStr(ps, 'elapsed_value elapsed_label booked_value booked_context', 200);
  }
  validateStatus(hero.status);
  validateStatus(hero.verdict_pill);
  if (hero.momentum_badge != null) {
    const mb = hero.momentum_badge; obj(mb);
    string(mb.label, 80); verdict(mb.verdict);
    optStr(mb, 'tooltip', 400);
  }
  if (hero.progress) {
    obj(hero.progress);
    percent(hero.progress.fill_pct); percent(hero.progress.marker_pct);
    reqStr(hero.progress, 'marker_label marker_value end_label', 80);
    optStr(hero.progress, 'booked_label start_label aria_label', 200);
    optStr(hero.progress, 'fill_tooltip marker_tooltip remaining_tooltip', 600);
    verdict(hero.progress.verdict);
    if (hero.progress.gap != null) {
      const g = hero.progress.gap; obj(g);
      percent(g.left_pct); percent(g.width_pct);
      if (!['ahead', 'behind'].includes(g.kind)) fail();
      optStr(g, ['tooltip'], 600);
    }
    if (hero.progress.projection != null) {
      const pr = hero.progress.projection; obj(pr);
      percent(pr.pct);
      if (pr.over_target !== undefined && typeof pr.over_target !== 'boolean') fail();
      optStr(pr, ['label'], 80);
      optStr(pr, ['tooltip'], 600);
    }
  }
  if (hero.ledger !== undefined) validateLines(hero.ledger, 6);
  if (hero.drill != null) validateStoryDrill(hero.drill);
  validateLines(hero.side || [], 6);
}

function validateSections(sections) {
  for (const s of arr(sections, 4)) {
    if (!SECTION_IDS.has(s.id) || !['before', 'after'].includes(s.placement)) fail();
    string(s.title, 120); string(s.subtitle, 600);
    if (s.stats != null) validateLines(s.stats, 4);
    if (s.chart != null) validateCharts([s.chart], new Set());
    if (s.legend != null) for (const it of arr(s.legend, 4)) { string(it.label, 60); if (!SWATCHES.has(it.swatch)) fail(); }
    if (s.footer) { reqStr(s.footer, ['label', 'value', 'context'], 200); tone(s.footer.tone); validateStatus(s.footer.status); }
    if (s.rows != null) {
      if (!Array.isArray(s.columns) || s.columns.length !== 7) fail();
      for (const col of s.columns) string(col, 40);
      for (const r of arr(s.rows, 300)) {
        string(r.name, 200); tone(r.pace_tone); validateStatus(r.status);
        if (!Array.isArray(r.cells) || r.cells.length !== 5) fail();
        for (const c of r.cells) string(c, 40);
        if (r.bar) { percent(r.bar.fill_pct); percent(r.bar.marker_pct); }
      }
    }
  }
}

function chartAttributes(shape) {
  if (!TAGS.has(shape.kind) || !shape.attrs) fail();
  for (const [k, v] of Object.entries(shape.attrs)) {
    if (ATTRS.has(k) && Number.isFinite(v) && v >= -100000 && v <= 100000) continue;
    if (k === 'opacity' && Number.isFinite(v) && v >= 0 && v <= 1) continue;
    if (['fill', 'stroke'].includes(k) && COLORS.has(v)) continue;
    if (k === 'stroke-dasharray' && DASH_PATTERNS.has(v)) continue;
    if (k === 'text-anchor' && ['start', 'middle', 'end'].includes(v)) continue;
    if (k === 'class' && typeof v === 'string' && v.trim() && v.trim().split(/\s+/).every(t => SVG_CLASSES.has(t))) continue;
    if (k === 'points' && shape.kind === 'polyline' && typeof v === 'string' && v.length <= 16000 && POINTS_RE.test(v)) continue;
    if (k === 'd' && shape.kind === 'path' && typeof v === 'string' && v.length <= 4000 && PATH_D_RE.test(v)) continue;
    fail();
  }
  if (shape.text != null) string(shape.text);
  if (shape.tooltip != null) string(shape.tooltip);
  if (shape.series != null && !SERIES_IDS.has(shape.series)) fail();
  if (shape.legend != null && !SERIES_IDS.has(shape.legend)) fail();
}

function validateCharts(charts, rows, narrow = false) {
  for (const c of arr(charts, 12)) {
    if (!Number.isFinite(c.width) || !Number.isFinite(c.height) || c.width <= 0 || c.height <= 0) fail();
    optStr(c, 'title note value period comparison empty');
    if (c.svg_class != null && c.svg_class !== 'fo-chart') fail();
    if (c.legend_items != null) for (const it of arr(c.legend_items, 8)) { if (!SERIES_IDS.has(it.series) || !LEGEND_KINDS.has(it.kind)) fail(); string(it.label, 80); }
    for (const s of arr(c.shapes, 2000)) {
      chartAttributes(s);
      if (s.interaction !== undefined) {
        if (!['row', 'scrub', 'column'].includes(s.interaction) || s.kind !== 'rect' || !s.tooltip) fail();
        for (const it of arr(s.highlight, 4)) chartAttributes(it);
        if (s.anchor) chartAttributes({ kind: 'rect', attrs: s.anchor });
      }
      if (s.toggle_series !== undefined) {
        if (!SERIES_IDS.has(s.toggle_series) || s.kind !== 'rect') fail();
        if (s.toggle_label !== undefined) string(s.toggle_label, 80);
      }
      if (s.row !== undefined && !rows.has(s.row)) fail();
    }
    if (c.narrow !== undefined) { if (narrow) fail(); validateCharts([c.narrow], rows, true); }
  }
}

function validateStats(stats) {
  for (const s of arr(stats, 3)) { reqStr(s, ['label', 'value', 'context']); optStr(s, ['detail', 'tooltip']); }
}

function validateMeta(meta) {
  obj(meta); optStr(meta, 'source as_of pipeline n lineage', 1000);
  if (meta.caveats !== undefined) for (const it of arr(meta.caveats, 32)) string(it, 1000);
}

function validateCalibration(cal) {
  obj(cal);
  if (typeof cal.show_banner !== 'boolean') fail();
  if (cal.status != null) noControl(cal.status, 32);
  if (cal.summary != null) noControl(cal.summary, 300);
  if (cal.prompt != null) noControl(cal.prompt, 400);
  if (cal.question_count != null && (!Number.isInteger(cal.question_count) || cal.question_count < 0 || cal.question_count > 20)) fail();
  if (cal.fiscal_year_start_month != null && (!Number.isInteger(cal.fiscal_year_start_month) || cal.fiscal_year_start_month < 1 || cal.fiscal_year_start_month > 12)) fail();
  if (cal.assumptions != null) for (const it of arr(cal.assumptions, 8)) noControl(it, 180);
  if (cal.questions != null) for (const q of arr(cal.questions, 4)) {
    obj(q); noControl(q.id, 48); noControl(q.topic, 80);
    for (const o of arr(q.options, 6)) { obj(o); noControl(o.label, 80); obj(o.patch); }
  }
}

function validateRecommendedViews(recs) {
  for (const r of arr(recs, 3)) {
    obj(r);
    noControl(r.id, 64); noControl(r.title, 80); noControl(r.why_now, 280); noControl(r.prompt, 520);
    if (!REC_PRIMITIVES.has(r.suggested_primitive)) fail();
    if (r.category != null && !REC_CATEGORIES.has(r.category)) fail();
    if (r.horizon != null && !REC_HORIZONS.has(r.horizon)) fail();
    for (const [k, max] of [['eyebrow', 32], ['outlook', 180], ['driver', 200], ['lever', 220], ['impact_label', 32], ['cta_label', 28]]) {
      if (r[k] != null) noControl(r[k], max);
    }
  }
}

export function validate(data) {
  if (data?.schema_version !== 1 || !['pulse-grid', 'pulse-stack'].includes(data.template?.layout)
      || data.template.language !== 'forkops-slots@v1' || !Array.isArray(data.template.slots)
      || (!data.template.slots.length && !data.hero && !data.executive_kpis) || data.template.slots.length > METRICS.size
      || data.contract?.schema_version !== 1 || !data.contract.metrics) fail();
  if (data.theme != null) validateTheme(data.theme);
  if (data.calibration != null) validateCalibration(data.calibration);
  if (data.executive_kpis !== undefined) validateExecutiveKpis(data.executive_kpis);
  if (data.attention_signals !== undefined) validateAttentionSignals(data.attention_signals);
  if (data.recommended_views !== undefined) validateRecommendedViews(data.recommended_views);
  if (data.hero != null) validateHero(data.hero);
  if (data.overview_sections !== undefined) validateSections(data.overview_sections);
  if (data.header) optStr(data.header, 'period_detail citation as_of_short parent', 120);
  if (data.header?.sample_goals != null) { string(data.header.sample_goals.label, 40); string(data.header.sample_goals.tooltip, 400); }
  const seen = new Set();
  for (const slot of data.template.slots) {
    const card = data.cards?.[slot.metric];
    if (!METRICS.has(slot.metric) || seen.has(slot.metric) || !['chart', 'table', 'both'].includes(slot.display)
        || (slot.layout != null && !['auto', 'stacked', 'side_by_side'].includes(slot.layout))
        || !data.contract.metrics[slot.metric] || card?.id !== slot.metric) fail();
    seen.add(slot.metric);
    if (card.callout != null) string(card.callout, 200);
    optStr(card, ['label_role', 'label_subject', 'support', 'provenance'], 600);
    if (card.default_lens != null && !WIN_LENSES.has(card.default_lens)) fail();
    if (card.chart_state != null && !CHART_STATES.has(card.chart_state)) fail();
    if (card.meta != null) validateMeta(card.meta);
    if (card.details !== undefined) for (const d of arr(card.details, 16)) string(d);
    if (card.stats !== undefined) validateStats(card.stats);
    if (!Array.isArray(card.table?.rows) || !Array.isArray(card.table.columns)) fail();
    const rows = new Set(card.table.rows.map(r => string(r.id)));
    if (rows.size !== card.table.rows.length) fail();
    validateCharts(card.charts, rows);
    if (card.bridge != null) validateBridge(card.bridge);
    if (card.movement_bounds != null) validateMovementBounds(card.movement_bounds);
    if (card.coverage_ledger != null) validateCoverageLedger(card.coverage_ledger, rows);
    for (const r of card.table.rows) for (const g of r.evidence || []) {
      if (g.columns !== undefined && g.columns !== 'movement') fail();
      if (g.record_ids !== undefined && (!Array.isArray(g.record_ids)
          || g.record_ids.some(id => typeof id !== 'string' || !Object.hasOwn(card.records || {}, id)))) fail();
    }
    if (card.explorer) {
      const choices = arr(card.explorer.choices, 32, 1), ids = new Set();
      for (const ch of choices) {
        string(ch.id); string(ch.label);
        optStr(ch, 'headline full_headline support scope tooltip callout quality table_label');
        if (ch.meta != null) validateMeta(ch.meta);
        if (ch.stats !== undefined) validateStats(ch.stats);
        if (ch.notes !== undefined) for (const n of arr(ch.notes, 16)) string(n);
        if (ids.has(ch.id) || !Array.isArray(ch.row_ids) || ch.row_ids.some(id => !rows.has(id))) fail();
        ids.add(ch.id);
        const crs = new Set(ch.row_ids);
        validateCharts(ch.charts, crs);
        if (ch.lenses != null) validateWinLenses(ch.lenses, crs, card.records || {});
      }
      if (!ids.has(card.explorer.default)) fail();
      if (card.explorer.control === 'toggle') {
        const ok = (slot.metric === 'pacing' && choices.length === 2 && ids.has('elapsed_days') && ids.has('days_remaining'))
          || (slot.metric === 'pipeline_movement' && ((choices.length === 3 && ids.has('day') && ids.has('week') && ids.has('qtd'))
            || (choices.length === 5 && ids.has('day') && ids.has('yesterday') && ids.has('week') && ids.has('mtd') && ids.has('qtd'))));
        if (!ok) fail();
      }
    }
  }
  const canonical = '<main class="' + data.template.layout + '">' + data.template.slots.map(s => '<section data-metric="' + s.metric + '" data-display="' + s.display + '"></section>').join('') + '</main>';
  if (data.template.html !== canonical) fail();
  return data;
}
