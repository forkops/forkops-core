import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import { renderPackageV2 } from '../package-v2-shell.js';
import {
  buildForecastModel,
  detectForecastEngine,
  fmtMoney,
  renderForecastSurface,
  shouldUseForecastSurface,
} from './forecast-surface.js';

function makeDom() {
  const { window } = parseHTML('<!doctype html><html><body class="fo"><main><div id="root"></div></main></body></html>');
  const doc = window.document;
  const host = doc.getElementById('root');
  return { window, doc, host };
}

function makeForecastCallPayload(tier = 'org', extra = {}) {
  const allNodes = [
    {
      node_key: 'org_root', parent_node_key: null, node_type: 'rollup', layer_depth: 0, dfs_order: 0,
      priority_rank: 3, display_name: 'CRO', layer_label: 'CRO', owner_email: 'cro@acme.com',
      quota: 450000, closed_won_qtd: 180000, commit_amount: 280000, most_likely_amount: 360000, best_case_amount: 470000,
      human_call: 360000, model_p50: 289100, human_vs_model_delta: 70900,
      submission_status: 'waiting_on_children', has_submission: false, is_fallback: false, submission_version: 2,
      rationale: 'Holding at $360K while East finalizes Northstar.', due_at: '2026-12-09T23:00:00Z',
    },
    {
      node_key: 'west', parent_node_key: 'org_root', node_type: 'rollup', layer_depth: 1, dfs_order: 1,
      priority_rank: 4, display_name: 'West Region', layer_label: 'Manager', owner_email: 'west@acme.com',
      quota: 250000, closed_won_qtd: 100000, commit_amount: 160000, most_likely_amount: 200000, best_case_amount: 240000,
      human_call: 200000, model_p50: 152100, human_vs_model_delta: 47900,
      submission_status: 'submitted_on_time', has_submission: true, is_fallback: false, submission_version: 1,
      rationale: 'Apex procurement signed off.', due_at: '2026-12-08T23:00:00Z',
    },
    {
      node_key: 'rep_maya', parent_node_key: 'west', node_type: 'rep', layer_depth: 2, dfs_order: 2,
      priority_rank: 5, display_name: 'Maya Lin', layer_label: 'AE', owner_email: 'maya@acme.com',
      quota: 250000, closed_won_qtd: 100000, commit_amount: 160000, most_likely_amount: 170000, best_case_amount: 200000,
      human_call: 170000, model_p50: 152100, human_vs_model_delta: 17900,
      submission_status: 'submitted_on_time', has_submission: true, is_fallback: false, submission_version: 1,
      rationale: 'Legal redlines complete.', due_at: '2026-12-07T23:00:00Z',
    },
    {
      node_key: 'east', parent_node_key: 'org_root', node_type: 'rollup', layer_depth: 1, dfs_order: 3,
      priority_rank: 1, display_name: 'East Region', layer_label: 'Manager', owner_email: 'east@acme.com',
      quota: 200000, closed_won_qtd: 80000, commit_amount: 80000, most_likely_amount: 80000, best_case_amount: 80000,
      human_call: 80000, model_p50: 137000, human_vs_model_delta: -57000,
      submission_status: 'overdue', has_submission: false, is_fallback: true, submission_version: 0,
      rationale: '', due_at: '2026-12-08T23:00:00Z',
    },
    {
      node_key: 'rep_sam', parent_node_key: 'east', node_type: 'rep', layer_depth: 2, dfs_order: 4,
      priority_rank: 2, display_name: 'Sam Patel', layer_label: 'AE', owner_email: 'sam@acme.com',
      quota: 200000, closed_won_qtd: 80000, commit_amount: 80000, most_likely_amount: 80000, best_case_amount: 80000,
      human_call: 80000, model_p50: 137000, human_vs_model_delta: -57000,
      submission_status: 'overdue', has_submission: false, is_fallback: true, submission_version: 0,
      rationale: '', due_at: '2026-12-07T23:00:00Z',
    },
  ];

  const allDeals = [
    {
      hubspot_id: 'd_apex', dealname: 'Apex Health Platform', owner_name: 'Maya Lin', owner_email: 'maya@acme.com',
      dealstage: 'Contract Sent', amount: 70000, close_date: '2026-12-18', hubspot_category: 'commit',
      human_category: 'commit', human_verdict_note: 'Redlines cleared', win_probability_pct: 74.4,
      expected_value: 52100, what_moved_note: 'Pulled into December', signal_detail: 'On track',
    },
    {
      hubspot_id: 'd_northstar', dealname: 'Northstar Logistics Suite', owner_name: 'Sam Patel', owner_email: 'sam@acme.com',
      dealstage: 'Proposal', amount: 120000, close_date: '2026-12-22', hubspot_category: 'best_case',
      human_category: '', human_verdict_note: '', win_probability_pct: 47.5,
      expected_value: 57000, what_moved_note: 'Pushed 2 weeks', signal_detail: 'No buyer reply in 11 days',
    },
  ];

  const scopedNodes = tier === 'org'
    ? allNodes
    : (tier === 'manager' ? allNodes.filter(n => n.node_key === 'east' || n.node_key === 'rep_sam') : allNodes.filter(n => n.node_key === 'rep_maya'));
  const scopedDeals = tier === 'org'
    ? allDeals
    : (tier === 'manager' ? allDeals.filter(d => d.hubspot_id === 'd_northstar') : allDeals.filter(d => d.hubspot_id === 'd_apex'));
  const actorKey = tier === 'org' ? 'org_root' : (tier === 'manager' ? 'east' : 'rep_maya');

  return {
    schema_version: 2,
    package: {
      name: 'sales_forecast', title: 'Sales Forecast', version: 'v1', citation: 'sales_forecast@v1',
      role: tier === 'org' ? 'owner' : 'member', preview: false, manage_enabled: tier === 'org', active_view: 'forecast_command_center',
    },
    extends: 'sales_forecast@v1',
    semantic_profile: { currency_code: 'USD' },
    views: [
      { id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', blocks: [] },
      { id: 'model_forecast', title: 'Model Forecast', mode: 'blocks', blocks: [] },
      { id: 'decisions_and_accuracy', title: 'Decisions & Accuracy', mode: 'blocks', blocks: [] },
    ],
    datasets: {
      call_brief: {
        rows: [{
          program_slug: 'default', fiscal_period: '2026-Q4', cycle_key: '2026-Q4-W06', cycle_label: 'Week 6',
          cycle_week_index: 6, cycle_status: extra.locked ? 'locked' : 'open', timezone: 'America/Chicago',
          final_due_at: '2026-12-09T23:00:00Z', day_of_quarter: 41, total_days_in_quarter: 92,
          actor_scope_tier: tier, actor_node_key: actorKey,
          closed_won_qtd: tier === 'org' ? 180000 : (tier === 'manager' ? 80000 : 100000),
          quota: tier === 'org' ? 450000 : (tier === 'manager' ? 200000 : 250000),
          submitted_nodes: tier === 'org' ? 2 : (tier === 'manager' ? 0 : 1),
          total_nodes: scopedNodes.length,
          overdue_nodes: tier === 'org' ? 3 : (tier === 'manager' ? 2 : 0),
          stale_nodes: 0,
          model_p10: 210000, model_p50: 289100, model_p90: 368000, model_composite_p50: 312000,
          model_open_pipeline: 190000,
        }],
      },
      agenda_queue: { rows: scopedNodes },
      deal_inspection_docket: { rows: scopedDeals },
      call_movement_summary: {
        rows: [
          { step_id: 'start_open', step: 'Started', amount: 310000, gross_amount: 310000 },
          { step_id: 'expanded', step: 'Expanded', amount: 60000, gross_amount: 60000 },
          { step_id: 'pulled_in', step: 'Pulled in', amount: 0, gross_amount: 0 },
          { step_id: 'closed_won', step: 'Won', amount: -180000, gross_amount: 180000 },
          { step_id: 'end_open', step: 'Still open', amount: 190000, gross_amount: 190000 },
        ],
      },
    },
    diagnostics: {
      can_write: tier === 'org',
      can_submit: true,
      can_nudge: tier !== 'rep',
      schedule_layers: [
        { layer_depth: 2, layer_label: 'AEs', due_at: '2026-12-07T23:00:00Z', status_summary: '1 of 2 submitted', is_final_layer: false, time_label: null },
        { layer_depth: 1, layer_label: 'Managers', due_at: '2026-12-08T23:00:00Z', status_summary: '1 of 2 submitted', is_final_layer: false, time_label: null },
        { layer_depth: 0, layer_label: 'CRO', due_at: '2026-12-09T23:00:00Z', status_summary: 'Waiting on children', is_final_layer: true, time_label: '5 PM CT' },
      ],
    },
    ...extra,
  };
}

function makeMlPayload() {
  return {
    schema_version: 2,
    package: { name: 'sales_forecast', title: 'Sales Forecast', version: 'v1', citation: 'sales_forecast@v1', role: 'owner', preview: false, active_view: 'model_forecast' },
    view_id: 'model_forecast',
    views: [
      { id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', blocks: [] },
      { id: 'model_forecast', title: 'Model Forecast', mode: 'blocks', blocks: [] },
      { id: 'decisions_and_accuracy', title: 'Decisions & Accuracy', mode: 'blocks', blocks: [] },
    ],
    datasets: {
      call_brief: {
        rows: [{
          fiscal_period: '2026-Q4', closed_won_qtd: 180000, model_open_pipeline: 190000, quota: 450000,
          model_p10: 210000, model_p50: 289100, model_p90: 368000, model_composite_p50: 312000,
          day_of_quarter: 41, total_days_in_quarter: 92,
        }],
      },
      agenda_queue: { rows: [] },
      ml_deal_predictions: {
        rows: [
          { hubspot_id: 'd1', dealname: 'Apex Health', owner_name: 'Maya Lin', owner_email: 'maya@acme.com', dealstage: 'Contract Sent', amount: 70000, close_date: '2026-12-18', win_probability_pct: 74.4, expected_value: 52100 },
          { hubspot_id: 'd2', dealname: 'Northstar', owner_name: 'Sam Patel', owner_email: 'sam@acme.com', dealstage: 'Proposal', amount: 120000, close_date: '2026-12-22', win_probability_pct: 47.5, expected_value: 57000 },
        ],
      },
      stage_calibration: {
        rows: [{ stage: 'Contract Sent', open_deals: 1, avg_win_probability_pct: 74.4, expected_amount: 52100 }],
      },
    },
  };
}

test('zero raw HTML injection sinks exist in forecast-surface.js or package-v2-shell.js', () => {
  for (const rel of ['./forecast-surface.js', '../package-v2-shell.js']) {
    const src = readFileSync(new URL(rel, import.meta.url), 'utf8');
    for (const sink of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write']) {
      assert(!src.includes(sink), `Forbidden HTML sink ${sink} found in ${rel}`);
    }
  }
});

test('shouldUseForecastSurface gates strictly to stock/clean sales_forecast and excludes custom/edit/sales_analytics', () => {
  const fc = makeForecastCallPayload('org');
  assert.equal(detectForecastEngine(fc), 'sales_forecast');
  assert.equal(shouldUseForecastSurface(fc), true);
  assert.equal(shouldUseForecastSurface(fc, { editModeActive: true }), false);
  assert.equal(shouldUseForecastSurface({ ...fc, package: { ...fc.package, preview: true } }), false);
  assert.equal(shouldUseForecastSurface({ ...fc, views: [...fc.views, { id: 'custom_exec', mode: 'blocks' }] }), false);
  assert.equal(shouldUseForecastSurface({ ...fc, views: [{ id: 'forecast_command_center', mode: 'sandbox' }] }), false);
  assert.equal(shouldUseForecastSurface({ package: { name: 'sales_analytics' }, extends: 'sales_analytics@v1' }), false);
  assert.equal(shouldUseForecastSurface(makeMlPayload()), true);
  assert.equal(fmtMoney(360000), '$360K');
  assert.equal(fmtMoney(289100), '$289.1K');
  assert.equal(fmtMoney(1250000), '$1.25M');
  assert.equal(fmtMoney(-57000), '\u2212$57K');
});

test('Org resting Weekly Call renders One Scale card, direct Edit call, movement bridge, and minimal v1 More menu', () => {
  const { doc, host } = makeDom();
  const payload = makeForecastCallPayload('org');
  const ctrl = renderForecastSurface(doc, host, payload, {
    refreshPackage: async () => payload,
    openGoals: () => {},
    openManage: () => {},
    openEdit: () => {},
  });

  assert(doc.body.classList.contains('is-forecast-surface'));
  assert.equal(host.querySelector('.cap-card.is-home .cap-hero').textContent, '$360K');
  assert.equal(host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '+$70.9K');
  assert.equal(host.querySelector('.cap-flank'), null, 'Worst/Best flank text must be omitted from card header');
  assert.equal(host.querySelector('.comparison'), null, 'vs model callout must be omitted from card');
  assert(host.querySelector('.cap-top [data-go="edit:org_root"]').textContent.includes('Submit forecast'));
  assert(host.querySelector('.progress').textContent.includes('2 of 5 submitted'));
  assert(host.querySelector('.progress').textContent.includes('3 overdue'));
  assert(!host.querySelector('.gauge'), 'Legacy tick gauge must not render on home');
  assert(!host.querySelector('.mode-seg'), 'Top segmented mode bar must not render on home');
  assert(!host.querySelector('.cmd-strip'), 'Legacy 5-pill command strip must not render on home');
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av').length, 5);
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av.is-overdue .fo-av-dot.is-bad').length, 2);
  assert(host.querySelector('[data-go="edit:east"]').textContent.includes('Review East'));

  // Minimal v1 More menu contains Weekly schedule, Team, Goals & quotas, Model & rules, and Refresh data
  host.querySelector('[data-go="options"]').click();
  const optGo = [...host.querySelectorAll('.option')].map(b => b.getAttribute('data-go'));
  assert.deepEqual(optGo, ['schedule', 'setup_team', 'goals', 'model_rules', 'refresh']);
  const optTexts = [...host.querySelectorAll('.option')].map(b => b.textContent);
  assert(optTexts[0].includes('Weekly schedule'));
  assert(optTexts[1].includes('Team') && !optTexts[1].includes('schedule'));
  assert(optTexts[2].includes('Goals & quotas'));
  assert(optTexts[3].includes('Model & rules'));
  assert(optTexts[4].includes('Refresh data'));
  assert.equal(host.querySelector('.opt-head'), null, 'Minimal v1 menu omits section eyebrow headers');

  // Schedule shows cutoff time ONLY on final depth-0 CRO layer
  host.querySelector('[data-go="schedule"]').click();
  const schedCards = [...host.querySelectorAll('.sched-cards .sched-card')].map(c => c.textContent);
  assert(!schedCards[0].includes('5 PM CT'));
  assert(!schedCards[1].includes('5 PM CT'));
  assert(schedCards[2].includes('5 PM CT'));

  // Movement bridge via Model forecast card cell omits $0 Pulled in and renders Won in green (.good)
  host.querySelector('[data-go="home"]').click();
  host.querySelector('.cap-cell[data-go="model"]').click();
  host.querySelector('[data-go="bridge"]').click();
  const bridgeLabels = [...host.querySelectorAll('.bridge > span:first-child')].map(s => s.textContent);
  assert.deepEqual(bridgeLabels, ['Started', 'Expanded', 'Won', 'Still open']);
  assert(host.querySelector('.bridge .good').textContent === 'Won');

  ctrl.destroy();
  assert(!doc.body.classList.contains('is-forecast-surface'));
});

test('3-tier role scoping isolates Manager (East) and Rep (Maya) with zero cross-region leakage', () => {
  // Manager tier: East Region only
  const mgr = makeDom();
  const mgrCtrl = renderForecastSurface(mgr.doc, mgr.host, makeForecastCallPayload('manager'));
  assert.equal(mgr.host.querySelector('.cap-hero').textContent, '$80K');
  assert(mgr.host.querySelector('.cap-top [data-go="edit:east"]').textContent.includes('Submit forecast'));
  assert(mgr.host.querySelector('.progress').textContent.includes('Sam is overdue'));
  mgr.host.querySelector('[data-go="roll"]').click();
  const mgrRollText = mgr.host.textContent;
  assert(mgrRollText.includes('East Region') && mgrRollText.includes('Sam Patel'));
  assert(!mgrRollText.includes('West Region') && !mgrRollText.includes('Maya Lin'));
  mgr.host.querySelector('[data-go="home"]').click();
  mgr.host.querySelector('[data-go="options"]').click();
  const mgrMenu = mgr.host.textContent;
  assert(!mgrMenu.includes('Lock week') && !mgrMenu.includes('Package settings'));
  mgrCtrl.destroy();

  // Rep tier: Maya only
  const rep = makeDom();
  const repCtrl = renderForecastSurface(rep.doc, rep.host, makeForecastCallPayload('rep'));
  assert.equal(rep.host.querySelector('.cap-hero').textContent, '$170K');
  assert(rep.host.textContent.includes('Submitted on time'));
  assert(rep.host.querySelector('[data-go="edit:rep_maya"]').textContent.includes('Edit forecast'));
  assert(rep.host.querySelector('[data-go="detail:rep_maya"]').textContent.includes('Review Apex'));
  assert(!rep.host.textContent.includes('Northstar'));
  repCtrl.destroy();
});

test('Edit flow validates ordering & verdict, handles Cancel vs dirty Discard, submits live manage_forecast with expected_version & assessment, and surfaces conflict refresh', async () => {
  const { window, doc, host } = makeDom();
  const calls = [];
  let shouldConflict = false;
  let refreshed = 0;
  const payload = makeForecastCallPayload('org');
  const ctrl = renderForecastSurface(doc, host, payload, {
    callServerTool: async req => {
      calls.push(req);
      if (shouldConflict) {
        return { isError: true, content: [{ type: 'text', text: JSON.stringify({ error: 'Version conflict: expected version 0 but current is 1.' }) }] };
      }
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ ok: true, submission_version: 1 }) }] };
    },
    refreshPackage: async () => { refreshed++; return payload; },
  });

  // Review East opens leader assessment edit on East Region
  host.querySelector('[data-go="edit:east"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Your read on East Region');

  // Ordering violation rejected client-side before any server tool call
  const n0 = host.querySelector('[name="n0"]');
  const n1 = host.querySelector('[name="n1"]');
  const n2 = host.querySelector('[name="n2"]');
  n0.value = '150'; n0.dispatchEvent(new window.Event('input', { bubbles: true }));
  n1.value = '120'; n1.dispatchEvent(new window.Event('input', { bubbles: true }));
  n2.value = '200'; n2.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('[data-go="save"]').click();
  assert(host.querySelector('#fo-fc-err').textContent.includes('between Worst Case and Best Case'));
  assert.equal(calls.length, 0);

  // Back while dirty triggers Discard confirmation; Keep editing returns to Edit
  host.querySelector('[data-go="back"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Discard changes?');
  host.querySelector('[data-go="stay"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Your read on East Region');

  // Fix ordering on the freshly rendered inputs -> Cancel + Save adjustment sit top-right inside .cap-top with zero deal verdict noise; test version conflict preserves draft + exposes Refresh now
  const n0b = host.querySelector('[name="n0"]');
  const n1b = host.querySelector('[name="n1"]');
  const n2b = host.querySelector('[name="n2"]');
  assert.ok(host.querySelector('.cap-top [data-go="save"]'), 'Save CTA must sit top-right inside One Scale card');
  assert.ok(host.querySelector('.cap-top [data-go="cancel"]'), 'Cancel must sit beside Save CTA top-right');
  assert.equal(host.querySelector('[data-go="vote0"]'), null, 'Forecast edit omits deal verdict noise');
  assert.equal(host.querySelector('[name="insight"]'), null, 'Forecast edit omits field note noise');
  n0b.value = '90'; n0b.dispatchEvent(new window.Event('input', { bubbles: true }));
  n1b.value = '120'; n1b.dispatchEvent(new window.Event('input', { bubbles: true }));
  n2b.value = '200'; n2b.dispatchEvent(new window.Event('input', { bubbles: true }));
  shouldConflict = true;
  host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, 'manage_forecast');
  assert.equal(calls[0].arguments.action, 'submit');
  assert.equal(calls[0].arguments.payload.submission_kind, 'assessment');
  assert.equal(calls[0].arguments.payload.expected_version, 0);
  assert.equal(calls[0].arguments.payload.most_likely_amount, 120000);
  assert.equal(calls[0].arguments.payload.deal_verdicts, undefined);
  assert(host.querySelector('.confirm-card'), 'Version conflict must render calm conflict card');
  assert(host.querySelector('.confirm-card b').textContent.includes('Forecast updated elsewhere'));
  assert(host.querySelector('[data-go="load_latest"]'), 'Version conflict must surface Load latest');
  assert(host.querySelector('[data-go="save_force"]'), 'Version conflict must surface Save anyway');

  // 1-click Save anyway sends parsed current version (1), transitions to Saved confirmation, and triggers background refresh
  shouldConflict = false;
  host.querySelector('[data-go="save_force"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.at(-1).arguments.payload.expected_version, 1);
  assert.equal(host.querySelector('h2').textContent, 'Adjustment saved.');
  assert.equal(refreshed, 1);

  // Lock flow via Quarter trajectory calls manage_forecast(action='lock') and shows locked recap
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="period_pick"]').click();
  host.querySelector('[data-go="lock"]').click();
  assert(host.querySelector('h2').textContent.includes('Lock week 6'));
  host.querySelector('[data-go="seal"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls[calls.length - 1].arguments.action, 'lock');
  assert.equal(host.querySelector('h2').textContent, 'Week 6 is locked');
  ctrl.destroy();
});

test('ML Forecast landing renders full-quarter baseline P10-P90 range SVG, Open-deals-only toggle, and Escape return', () => {
  const { window, doc, host } = makeDom();
  const ctrl = renderForecastSurface(doc, host, makeMlPayload());
  assert.equal(host.querySelector('.hero .read').textContent, '$312K');
  assert(host.querySelector('.ms svg rect'), 'P10-P90 shaded band rect must render');

  // Switch to Open deals only ($289.1K) via inline Forecast popover
  host.querySelector('[data-ml-scen]').click();
  host.querySelector('[data-go="case:3"]').click();
  assert.equal(host.querySelector('.hero .read').textContent, '$289.1K');

  // Open Deal odds then Escape back to ML landing
  host.querySelector('[data-go="odds"]').click();
  assert.equal(host.querySelector('h2').textContent, '2 deals still open');
  const escEv = Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
  doc.dispatchEvent(escEv);
  assert.equal(host.querySelector('.hero .read').textContent, '$289.1K');
  ctrl.destroy();
});

test('renderPackageV2 mounts Forecast Surface seamlessly and clears body.is-forecast-surface when switching to non-forecast package', () => {
  const { doc, host } = makeDom();
  const fcPayload = makeForecastCallPayload('org');
  renderPackageV2(doc, host, fcPayload, { callServerTool: async () => ({ isError: false, content: [{ type: 'text', text: '{}' }] }) });
  assert(doc.body.classList.contains('is-forecast-surface'));
  assert(host.querySelector('.fo-fc'));
  assert.equal(host.querySelector('.fo-fc .cap-hero').textContent, '$360K');

  // Re-rendering a non-forecast package cleanly tears down Forecast Surface and removes body class
  renderPackageV2(doc, host, {
    schema_version: 2,
    package: { name: 'custom_board', title: 'Custom Board', version: 'v1', citation: 'custom_board@v1', role: 'owner', preview: false },
    views: [{ id: 'overview', title: 'Overview', mode: 'blocks', blocks: [] }],
    datasets: {},
  });
  assert(!doc.body.classList.contains('is-forecast-surface'));
  assert(!host.querySelector('.fo-fc'));

  const m = buildForecastModel(fcPayload);
  assert.equal(m.engine, 'sales_forecast');
  assert.equal(m.tier, 'org');
});

test('PR 2 flows: Day-1 Setup, HubSpot drift, Field notes capture & roll-up, Claude thread link, and lumpy range display', async () => {
  const { window, doc, host } = makeDom();
  const calls = [];
  const base = makeForecastCallPayload('org');
  base.datasets.agenda_queue.rows[2].model_p10 = 100000;
  base.datasets.agenda_queue.rows[2].model_median = 170000;
  base.datasets.agenda_queue.rows[2].model_p90 = 170000;
  base.datasets.agenda_queue.rows[2].top_deal_share_pct = 100.0;
  base.datasets.agenda_queue.rows[2].open_deal_count = 1;
  base.datasets.agenda_queue.rows[2].range_shape = 'binary';
  base.datasets.agenda_queue.rows[2].field_insights = [{ tag: 'competitor', note: 'Acme Corp discounting 25% on renewals.' }];
  base.datasets.agenda_queue.rows[3].claude_thread_url = 'https://claude.ai/chat/11111111-2222-3333-4444-555555555555';
  base.diagnostics.hierarchy_mode = 'configured';
  base.diagnostics.actor_claude_thread_url = null;
  base.diagnostics.field_insights_rollup = [
    { node_key: 'rep_maya', display_name: 'Maya Lin', layer_label: 'AE', tag: 'competitor', note: 'Acme Corp discounting 25% on renewals.', deal_hubspot_id: 'd_apex' },
    { node_key: 'west', display_name: 'West Region', layer_label: 'Manager', tag: 'pricing', note: 'Multi-year upfront terms landing well.' },
  ];
  base.diagnostics.roster_drift = {
    hubspot_reps: [
      { email: 'maya@acme.com', name: 'Maya Lin', open_deal_count: 1, open_pipeline: 70000, in_hierarchy: true },
      { email: 'sam@acme.com', name: 'Sam Patel', open_deal_count: 1, open_pipeline: 120000, in_hierarchy: true },
      { email: 'jordan@acme.com', name: 'Jordan Lee', open_deal_count: 3, open_pipeline: 145000, in_hierarchy: false },
    ],
    new_hubspot_reps: [
      { email: 'jordan@acme.com', name: 'Jordan Lee', open_deal_count: 3, open_pipeline: 145000, was_archived: false },
    ],
    inactive_nodes: [],
  };
  base.diagnostics.program_setup = {
    hierarchy_mode: 'configured',
    program_slug: 'default',
    title: 'Sales Forecast',
    cadence: 'weekly',
    final_due_weekday: 2,
    final_due_time_local: '17:00',
    timezone: 'America/Chicago',
    layer_schedules: [
      { layer_depth: 0, layer_label: 'CRO', due_weekday: 2, due_time_local: '17:00' },
      { layer_depth: 1, layer_label: 'Manager', due_weekday: 1, due_time_local: '15:00' },
      { layer_depth: 2, layer_label: 'AE', due_weekday: 0, due_time_local: '17:00' },
    ],
    nodes: base.datasets.agenda_queue.rows.map(r => ({
      node_key: r.node_key, parent_key: r.parent_node_key, node_type: r.node_type,
      display_name: r.display_name, layer_label: r.layer_label, owner_email: r.owner_email,
    })),
    hubspot_reps: base.diagnostics.roster_drift.hubspot_reps,
  };

  const ctrl = renderForecastSurface(doc, host, base, {
    callServerTool: async req => {
      calls.push(req);
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'ok' }) }] };
    },
    refreshPackage: async () => base,
  });

  // 1. Resting screen surfaces quiet 1-line HubSpot roster-drift prompt for Owner
  const driftBanner = host.querySelector('.banner-link');
  assert(driftBanner && driftBanner.textContent.includes('Jordan Lee'));

  // 2. Click banner -> Team setup, add Jordan Lee (1 click), and save team directly (preserving existing schedule)
  driftBanner.click();
  assert.equal(host.querySelector('h2').textContent, 'Your forecast team');
  assert(host.textContent.includes('Jordan Lee'));
  assert.equal(host.querySelector('[data-go="setup_schedule"]'), null, 'Team setup saves directly instead of chaining into Schedule');
  host.querySelector('[data-go="saddrep:0"]').click();
  assert.equal(host.querySelector('[data-go="save_setup"]').textContent, 'Save team');
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const cfgCall = calls.find(c => c.arguments.action === 'configure');
  assert(cfgCall, 'Expected manage_forecast configure call');
  assert(cfgCall.arguments.payload.nodes.some(n => n.node_key === 'jordan@acme.com'));
  assert.equal(cfgCall.arguments.payload.layer_schedules.length, 3);
  assert(host.textContent.includes('Team saved.'));

  // 3. Field notes and Link Claude thread stay out of the minimal v1 More menu
  host.querySelector('[data-go="options"]').click();
  assert.equal(host.querySelector('[data-go="notes"]'), null);
  assert.equal(host.querySelector('[data-go="thread"]'), null);
  host.querySelector('[data-go="home"]').click();

  // 4. Preview nudge links directly back to Claude (standing thread when linked, never forkops.ai/c/)
  host.querySelector('[data-go="nudge"]').click();
  assert(host.textContent.includes('claude.ai/chat/11111111-2222-3333-4444-555555555555'));
  assert(!host.textContent.includes('forkops.ai/c/'));

  // 6. Rep detail displays binary/lumpy range note & field note
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="detail:rep_maya"]').click();
  assert(host.textContent.includes('Binary book'));
  assert(host.textContent.includes('Acme Corp discounting 25%'));

  // 7. Edit submits rationale cleanly alongside numbers with top-right Save CTA (no deal verdict/field note clutter)
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="edit:east"]').click();
  const noteInp = host.querySelector('[name="note"]');
  noteInp.value = 'CFO wants Q1 start date on Northstar.';
  noteInp.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('.cap-top [data-go="save"]').click();
  await new Promise(r => setTimeout(r, 10));
  const subCall = calls.find(c => c.arguments.action === 'submit');
  assert.equal(subCall.arguments.payload.rationale, 'CFO wants Q1 start date on Northstar.');

  ctrl.destroy();
});

function make60PersonOrgPayload({ tier = 'org', submitted = 10, overdue = 18, stale = 1 } = {}) {
  const nodes = [];
  let dfs = 0;
  // 1 CRO (depth 0)
  nodes.push({
    node_key: 'cro', parent_node_key: null, node_type: 'rollup', layer_depth: 0, dfs_order: dfs++,
    priority_rank: 20, display_name: 'Elena Vance (CRO)', layer_label: 'CRO', owner_email: 'cro@scale.io',
    quota: 10000000, closed_won_qtd: 4200000, commit_amount: 8100000, most_likely_amount: 9280000, best_case_amount: 10800000,
    human_call: 9280000, model_p50: 8900000, human_vs_model_delta: 380000,
    children_rollup_commit: 8000000, children_rollup_most_likely: 9200000, children_rollup_best_case: 10600000, children_rollup_call: 9200000,
    manager_override_delta: 80000, children_submitted_count: 2, children_total_count: 2,
    submission_status: 'submitted_on_time', has_submission: true, is_fallback: false, submission_version: 2,
    rationale: 'Holding +$80K on enterprise pull-ins.', due_at: '2026-12-09T23:00:00Z',
  });

  // 2 Directors (depth 1): East (4 managers) & West (3 managers)
  const dirSpecs = [
    { key: 'dir_east', name: 'East Directorate', mgrs: 4, st: 'stale_rollup', sub: true, ovD: -50000, crC: 4400000, crM: 5250000, crB: 6100000, ml: 5200000 },
    { key: 'dir_west', name: 'West Directorate', mgrs: 3, st: 'submitted_on_time', sub: true, ovD: 0, crC: 3600000, crM: 4000000, crB: 4500000, ml: 4000000 },
  ];
  let mgrIdx = 0;
  let repIdx = 0;
  let ovMgrLeft = 3;
  let ovRepLeft = 15;
  for (const ds of dirSpecs) {
    nodes.push({
      node_key: ds.key, parent_node_key: 'cro', node_type: 'rollup', layer_depth: 1, dfs_order: dfs++,
      priority_rank: ds.st === 'stale_rollup' ? 1 : 15, display_name: ds.name, layer_label: 'Director', owner_email: `${ds.key}@scale.io`,
      quota: 5000000, closed_won_qtd: 2100000, commit_amount: ds.crC, most_likely_amount: ds.ml, best_case_amount: ds.crB,
      human_call: ds.ml, model_p50: 4950000, human_vs_model_delta: ds.ml - 4950000,
      children_rollup_commit: ds.crC, children_rollup_most_likely: ds.crM, children_rollup_best_case: ds.crB, children_rollup_call: ds.crM,
      manager_override_delta: ds.ovD, children_submitted_count: ds.mgrs - (ds.key === 'dir_east' ? 2 : 1), children_total_count: ds.mgrs,
      submission_status: ds.st, has_submission: ds.sub, is_fallback: false, submission_version: 1,
      rationale: '', due_at: '2026-12-08T23:00:00Z',
    });
    // 7 Managers total (4 + 3), 50 Reps total (7*7 + 1 = 50)
    for (let m = 0; m < ds.mgrs; m++) {
      mgrIdx++;
      const mKey = `mgr_${mgrIdx}`;
      const isOvMgr = ovMgrLeft > 0;
      if (isOvMgr) ovMgrLeft--;
      const repCount = mgrIdx === 1 ? 8 : 7;
      const mSub = !isOvMgr;
      const mOvD = mgrIdx === 4 ? 80000 : (mgrIdx === 5 ? -120000 : 0);
      const mCrM = 1420000;
      nodes.push({
        node_key: mKey, parent_node_key: ds.key, node_type: 'rollup', layer_depth: 2, dfs_order: dfs++,
        priority_rank: isOvMgr ? mgrIdx + 1 : 25 + mgrIdx, display_name: `Manager ${mgrIdx}`, layer_label: 'Manager', owner_email: `${mKey}@scale.io`,
        quota: 1500000, closed_won_qtd: 600000, commit_amount: 1150000, most_likely_amount: mCrM + (mSub ? mOvD : 0), best_case_amount: 1780000,
        human_call: mCrM + (mSub ? mOvD : 0), model_p50: 1350000, human_vs_model_delta: (mCrM + (mSub ? mOvD : 0)) - 1350000,
        children_rollup_commit: 1150000, children_rollup_most_likely: mCrM, children_rollup_best_case: 1780000, children_rollup_call: mCrM,
        manager_override_delta: mSub ? mOvD : 0, children_submitted_count: isOvMgr ? 4 : repCount, children_total_count: repCount,
        submission_status: isOvMgr ? 'overdue' : 'submitted_on_time', has_submission: mSub, is_fallback: isOvMgr, submission_version: mSub ? 1 : 0,
        rationale: '', due_at: '2026-12-08T17:00:00Z',
      });
      for (let r = 0; r < repCount; r++) {
        repIdx++;
        const rKey = `rep_${repIdx}`;
        const isOvRep = ovRepLeft > 0;
        if (isOvRep) ovRepLeft--;
        const rSub = !isOvRep && repIdx <= 20;
        nodes.push({
          node_key: rKey, parent_node_key: mKey, node_type: 'rep', layer_depth: 3, dfs_order: dfs++,
          priority_rank: isOvRep ? 10 + repIdx : 40 + repIdx, display_name: `Rep ${repIdx}`, layer_label: 'AE', owner_email: `${rKey}@scale.io`,
          quota: 200000, closed_won_qtd: 80000, commit_amount: 140000, most_likely_amount: 180000, best_case_amount: 240000,
          human_call: 180000, model_p50: 165000, human_vs_model_delta: 15000,
          children_rollup_commit: null, children_rollup_most_likely: null, children_rollup_best_case: null, children_rollup_call: null,
          manager_override_delta: 0, children_submitted_count: 0, children_total_count: 0,
          submission_status: isOvRep ? 'overdue' : (rSub ? 'submitted_on_time' : 'due_soon'), has_submission: rSub, is_fallback: !rSub, submission_version: rSub ? 1 : 0,
          rationale: '', due_at: '2026-12-07T23:00:00Z',
        });
      }
    }
  }
  assert.equal(nodes.length, 60);

  // 25 open deals in docket (first 4 belong to rep_1 for multi-deal check-in!)
  const dealNames = ['Apex Health', 'Northstar Freight', 'Meridian Bio', 'Cobalt Cloud'];
  const deals = Array.from({ length: 25 }, (_, i) => ({
    hubspot_id: `d_${i + 1}`,
    dealname: i < 4 ? dealNames[i] : `Enterprise Deal ${i + 1}`,
    owner_name: i < 4 ? 'Rep 1' : `Rep ${(i % 50) + 1}`,
    owner_email: i < 4 ? 'rep_1@scale.io' : `rep_${(i % 50) + 1}@scale.io`,
    dealstage: i % 2 === 0 ? 'Contract Sent' : 'Proposal',
    amount: 50000 + i * 5000,
    close_date: '2026-12-20',
    hubspot_category: 'most_likely',
    human_category: '',
    human_verdict_note: '',
    win_probability_pct: 60 + (i % 25),
    expected_value: 35000 + i * 3000,
    what_moved_note: 'No material change',
    signal_detail: 'On track',
  }));

  // 32 field notes across tags
  const tags = ['competitor', 'pricing', 'product', 'timing', 'general'];
  const fieldInsights = Array.from({ length: 32 }, (_, i) => ({
    node_key: `rep_${(i % 50) + 1}`,
    display_name: `Rep ${(i % 50) + 1}`,
    layer_label: 'AE',
    tag: tags[i % tags.length],
    note: `Field note #${i + 1} from customer call`,
    deal_hubspot_id: i < 4 ? `d_${i + 1}` : null,
  }));

  // 10 unmapped HubSpot reps for Day-1 setup scale test
  const newReps = Array.from({ length: 10 }, (_, i) => ({
    email: `newrep_${i + 1}@scale.io`,
    name: `New Rep ${i + 1}`,
    open_deal_count: i + 1,
    open_pipeline: (i + 1) * 40000,
    in_hierarchy: false,
  }));
  const hubReps = [
    ...nodes.filter(n => n.node_type === 'rep').map(n => ({ email: n.owner_email, name: n.display_name, open_deal_count: 2, in_hierarchy: true })),
    ...newReps,
  ];

  const scopedNodes = tier === 'rep' ? nodes.filter(n => n.node_key === 'rep_1') : nodes;
  const scopedDeals = tier === 'rep' ? deals.filter(d => d.owner_email === 'rep_1@scale.io') : deals;

  return {
    schema_version: 2,
    package: {
      name: 'sales_forecast', title: 'Sales Forecast', version: 'v1', citation: 'sales_forecast@v1',
      role: tier === 'org' ? 'owner' : 'member', preview: false, manage_enabled: tier === 'org', active_view: 'forecast_command_center',
    },
    extends: 'sales_forecast@v1',
    semantic_profile: { currency_code: 'USD' },
    views: [{ id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', blocks: [] }],
    datasets: {
      call_brief: {
        rows: [{
          program_slug: 'scale-org', fiscal_period: '2026-Q4', cycle_key: '2026-Q4-W08', cycle_label: 'Week 8',
          cycle_week_index: 8, cycle_status: 'open', timezone: 'America/Chicago', final_due_at: '2026-12-09T23:00:00Z',
          day_of_quarter: 55, total_days_in_quarter: 92, actor_scope_tier: tier, actor_node_key: tier === 'rep' ? 'rep_1' : 'cro',
          closed_won_qtd: tier === 'rep' ? 80000 : 4200000, quota: tier === 'rep' ? 200000 : 10000000,
          submitted_nodes: submitted, total_nodes: scopedNodes.length, overdue_nodes: overdue, stale_nodes: stale,
          model_p10: 7800000, model_p50: 8900000, model_p90: 9950000, model_open_pipeline: 2750000,
        }],
      },
      agenda_queue: { rows: scopedNodes },
      deal_inspection_docket: { rows: scopedDeals },
      call_movement_summary: { rows: [] },
    },
    diagnostics: {
      hierarchy_mode: 'configured',
      field_insights_rollup: fieldInsights,
      roster_drift: { hubspot_reps: hubReps, new_hubspot_reps: newReps, inactive_nodes: [] },
      program_setup: {
        hierarchy_mode: 'configured', program_slug: 'scale-org', title: 'Scale Forecast', cadence: 'weekly',
        final_due_weekday: 2, final_due_time_local: '17:00', timezone: 'America/Chicago',
        layer_schedules: [
          { layer_depth: 0, layer_label: 'CRO', due_weekday: 2, due_time_local: '17:00' },
          { layer_depth: 1, layer_label: 'Director', due_weekday: 1, due_time_local: '17:00' },
          { layer_depth: 2, layer_label: 'Manager', due_weekday: 1, due_time_local: '12:00' },
          { layer_depth: 3, layer_label: 'AE', due_weekday: 0, due_time_local: '17:00' },
        ],
        nodes: nodes.map(r => ({
          node_key: r.node_key, parent_key: r.parent_node_key, node_type: r.node_type,
          display_name: r.display_name, layer_label: r.layer_label, owner_email: r.owner_email,
        })),
        hubspot_reps: hubReps,
      },
    },
  };
}

test('60-person 4-layer scale: stacked Home avatars + overflow, layered judgment UX, Leaders/Overdue/All roll-up & subtree drill-in', () => {
  // 1. Stacked Soft Backplate avatars cap at 6 + "+54" overflow badge and surface overdue dots first
  const { window, doc, host } = makeDom();
  const payload = make60PersonOrgPayload({ submitted: 10, overdue: 18, stale: 1 });
  const ctrl = renderForecastSurface(doc, host, payload);
  const avs = [...host.querySelectorAll('.progress .av-stack .fo-av')];
  assert.equal(avs.length, 6, '60-person team caps stacked avatars at 6');
  assert.equal(host.querySelector('.progress .av-more')?.textContent, '+54');
  assert.equal(avs.filter(a => a.classList.contains('is-overdue')).length, 6, 'Overdue members prioritized into visible 6-avatar cluster');

  // Boundary checks: clearing overdue on rows clears red dots while preserving 6-avatar cap + "+54" overflow
  const oneOv = make60PersonOrgPayload({ submitted: 59, overdue: 1, stale: 0 });
  oneOv.datasets.agenda_queue.rows.forEach((r, idx) => { r.submission_status = idx === 1 ? 'overdue' : 'submitted_on_time'; });
  ctrl.updatePayload(oneOv);
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av.is-overdue').length, 1);
  const zeroOv = make60PersonOrgPayload({ submitted: 60, overdue: 0, stale: 0 });
  zeroOv.datasets.agenda_queue.rows.forEach(r => { r.submission_status = 'submitted_on_time'; });
  ctrl.updatePayload(zeroOv);
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av.is-overdue').length, 0);
  ctrl.updatePayload(payload);

  // 2. Team Roll-Up defaults to Leaders (10 rollup rows) and shows layered judgment subtitles
  host.querySelector('[data-go="roll"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 10, 'Default Leaders view must show 10 rollup nodes (1 CRO + 2 Directors + 7 Managers)');
  const rollTxt = host.textContent;
  assert(rollTxt.includes('Submitted · +$80K judgment'), 'CRO & Manager positive judgment shown in roll-up subtitle');
  assert(rollTxt.includes('Stale · \u2212$50K judgment'), 'Stale Director negative judgment shown in roll-up subtitle');
  assert(rollTxt.includes('Submitted · Matching team'), 'Matching team shown for zero-override leader');

  // Toggle Overdue -> 18 rows; toggle All -> 60 rows
  host.querySelector('[data-go="rflt1"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 18, 'Overdue filter must show all 18 overdue nodes');
  host.querySelector('[data-go="rflt2"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 60, 'All filter must show all 60 nodes');
  host.querySelector('[data-go="rflt0"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 10);

  // 3. Detail on stale Director shows Team sum, Judgment, stale hairline notice, and View 4 direct reports jump
  host.querySelector('[data-go="detail:dir_east"]').click();
  const detTxt = host.textContent;
  assert(detTxt.includes('Team sum $5.25M'), 'Detail facts must show Team sum');
  assert(detTxt.includes('Judgment \u2212$50K'), 'Detail facts must show Judgment delta');
  assert(detTxt.includes('A direct report updated after your call'), 'Stale rollup hairline notice must appear');
  const jumpBtn = host.querySelector('[data-go="subroll:dir_east"]');
  assert(jumpBtn && jumpBtn.textContent.includes('View 4 direct reports'));

  // Drill into Director -> 4 Managers -> Manager 1 -> 8 direct reports
  jumpBtn.click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 4);
  host.querySelector('[data-go="detail:mgr_1"]').click();
  const mgrJump = host.querySelector('[data-go="subroll:mgr_1"]');
  assert(mgrJump && mgrJump.textContent.includes('View 8 direct reports'));
  mgrJump.click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 8);

  // 4. Manager Edit View shows Match team ($1.42M), live Judgment readout on typing, and 1-click Match team sum
  host.querySelector('[data-go="back"]').click(); // back to Manager 1 detail
  host.querySelector('[data-go="edit:mgr_1"]').click();
  assert(host.textContent.includes('Match team ($1.42M)'));
  assert.equal(host.querySelector('#fo-fc-judg').textContent, 'Matching');
  const n1 = host.querySelector('[name="n1"]');
  n1.value = '1300';
  n1.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelector('#fo-fc-judg').textContent, '\u2212$120K');
  n1.value = '1500';
  n1.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelector('#fo-fc-judg').textContent, '+$80K');
  host.querySelector('[data-go="match_sum"]').click();
  assert.equal(host.querySelector('[name="n0"]').value, '1150');
  assert.equal(host.querySelector('[name="n1"]').value, '1420');
  assert.equal(host.querySelector('[name="n2"]').value, '1780');
  assert.equal(host.querySelector('#fo-fc-judg').textContent, 'Matching');

  ctrl.destroy();
});

test('60-person scale: Setup search + Add all + Claude org-chart handoff, >4 overdue Nudge <select>, and >12 Deal Odds cap', async () => {
  const { window, doc, host } = makeDom();
  const calls = [];
  const payload = make60PersonOrgPayload({ submitted: 10, overdue: 18, stale: 1 });
  const ctrl = renderForecastSurface(doc, host, payload, {
    callServerTool: async req => {
      calls.push(req);
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'ok' }) }] };
    },
  });

  // 1. Setup Team: above-the-fold toolbar + New in HubSpot, Filter team… search, initial 10-row cap, Add all (10) -> deepest Manager parent, Claude org-chart handoff
  host.querySelector('[data-go="options"]').click();
  host.querySelector('[data-go="setup_team"]').click();
  const flt = host.querySelector('[name="sflt"]');
  assert(flt, '60-node setup must render inline Filter team… search');
  assert.equal(host.querySelectorAll('.setup-row').length, 10, 'Unfiltered 60-node setup paginates initial 10 rows');
  const htmlOrder = host.innerHTML;
  assert(htmlOrder.indexOf('Paste org chart in Claude') < htmlOrder.indexOf('Filter team'), 'Setup toolbar must render above the fold before team table');
  assert(htmlOrder.indexOf('New in HubSpot (10)') < htmlOrder.indexOf('Filter team'), 'New in HubSpot section must render above the fold before team table');
  flt.value = 'Manager 5';
  flt.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert(host.querySelectorAll('.setup-row').length >= 1 && host.querySelectorAll('.setup-row').length < 15);
  // Real-browser regression (#60): blur-triggered change with identical sflt value must NOT detach .setup-rows mid-click
  const rmBtnBeforeChange = host.querySelector('[data-go="srm:mgr_5"]');
  assert(rmBtnBeforeChange);
  flt.dispatchEvent(new window.Event('change', { bubbles: true }));
  assert.strictEqual(host.querySelector('[data-go="srm:mgr_5"]'), rmBtnBeforeChange, 'Same-value change on sflt must not replace DOM nodes mid-click');
  flt.value = '';
  flt.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('[data-go="sallnodes"]').click();
  assert.equal(host.querySelectorAll('.setup-row').length, 60);

  // Unmapped HubSpot reps (10): Show all 10 toggle & Add all (10) -> parents under Manager (depth 2), keeping 4 clean layers
  assert(host.querySelector('[data-go="sunmapall"]').textContent.includes('Show all 10'));
  assert(host.querySelector('[data-go="saddall"]').textContent.includes('Add all (10)'));
  host.querySelector('[data-go="sunmapall"]').click();
  assert.equal(host.querySelectorAll('[data-go^="saddrep:"]').length, 10);
  host.querySelector('[data-go="saddall"]').click();
  assert.equal(host.querySelectorAll('[data-go^="saddrep:"]').length, 0);
  assert.equal(host.querySelectorAll('.setup-row').length, 70);

  // Paste org chart in Claude handoff pre-fills configure prompt, and Cancel returns with unsaved Team additions intact
  host.querySelector('[data-go="ask_org"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Continue in Claude');
  assert(host.querySelector('textarea[name="prompt"]').value.includes("manage_forecast(action='configure')"));
  host.querySelector('.actions [data-go="back"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Your forecast team');
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const cfg60 = calls.find(c => c.arguments.action === 'configure');
  assert(cfg60, 'Save team must submit configure payload directly');
  const mgrKeys = new Set(cfg60.arguments.payload.nodes.filter(n => n.layer_label === 'Manager').map(n => n.node_key));
  const aeNodes = cfg60.arguments.payload.nodes.filter(n => n.node_type === 'rep');
  assert.equal(aeNodes.length, 60);
  assert(aeNodes.every(n => mgrKeys.has(n.parent_key)),
    'Add all in 4-layer org must parent new reps under Manager (depth 2 -> 60 AEs, 7 Managers, 2 Directors)');
  assert.equal(cfg60.arguments.payload.layer_schedules.length, 4);

  // 2. Nudge Preview with 18 overdue (3 managers, 15 reps) + 1 stale uses honest summary + <select> picker
  host.querySelector('[data-go="nudge"]').click();
  assert(host.textContent.includes('18 overdue · 3 managers, 15 reps · 1 stale'));
  const picker = host.querySelector('select[name="ntarget"]');
  assert(picker, 'Must render <select> picker when >4 recipients');
  assert.equal(picker.querySelectorAll('option').length, 19);
  assert([...picker.querySelectorAll('option')].some(o => o.textContent.includes('East Directorate · Director (stale)')));
  const opt15 = [...picker.querySelectorAll('option')].find(o => o.getAttribute('value') === 'rep_15');
  assert(opt15, '15th overdue rep must be reachable in <select>');
  picker.querySelectorAll('option').forEach(o => o.removeAttribute('selected'));
  opt15.selected = true;
  picker.dispatchEvent(new window.Event('change', { bubbles: true }));
  assert(host.textContent.includes('Hi Rep'));
  assert(host.textContent.includes('A quick check on Enterprise Deal 15'));
  assert.equal(host.querySelector('select[name="ntarget"]').value, 'rep_15');

  // 3. Deal Odds (25 open deals) via Model forecast card cell shows honest "Top 12 of 25 open" + Show all 25 toggle
  host.querySelector('[data-go="home"]').click();
  host.querySelector('.cap-cell[data-go="model"]').click();
  host.querySelector('[data-go="odds"]').click();
  assert(host.textContent.includes('Top 12 of 25 open'));
  assert.equal(host.querySelectorAll('.list .row').length, 12);
  host.querySelector('[data-go="oddsall"]').click();
  assert.equal(host.querySelectorAll('.list .row').length, 25);

  ctrl.destroy();
});

test('Multi-deal verdict-only review switches across 4 closing deals and submits dirty verdicts; Rep own forecast edit stays focused without deal noise', async () => {
  // 1. Rep own forecast edit is focused (One Scale card + top-right Submit forecast + Rationale, zero deal verdicts)
  const repDom = makeDom();
  const repPayload = make60PersonOrgPayload({ tier: 'rep', submitted: 0, overdue: 1, stale: 0 });
  const repCtrl = renderForecastSurface(repDom.doc, repDom.host, repPayload, { refreshPackage: async () => repPayload });
  repDom.host.querySelector('[data-go="edit:rep_1"]').click();
  assert.ok(repDom.host.querySelector('.cap-top [data-go="save"]').textContent.includes('Submit forecast'));
  assert.equal(repDom.host.querySelector('[data-go="vote0"]'), null);
  assert.equal(repDom.host.querySelector('[name="insight"]'), null);
  repCtrl.destroy();

  // 2. Leader verdict-only review on rep_1 switches across 4 closing deals and submits all dirty verdicts
  const { window, doc, host } = makeDom();
  const calls = [];
  const orgPayload = make60PersonOrgPayload({ tier: 'org', submitted: 10, overdue: 18, stale: 1 });
  const ctrl = renderForecastSurface(doc, host, orgPayload, {
    callServerTool: async req => {
      calls.push(req);
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'submitted', version: 1 }) }] };
    },
    refreshPackage: async () => orgPayload,
  });

  // Navigate to rep_1 detail via All tab -> Log verdict opens verdict-only screen (1 of 4 · Apex Health)
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="rflt2"]').click();
  host.querySelector('[data-go="detail:rep_1"]').click();
  host.querySelector('[data-go="edit:rep_1"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Your verdict');
  assert(host.textContent.includes('1 of 4 · Apex Health'));
  assert(host.querySelector('[data-go="dprev"]').hasAttribute('disabled'));
  assert(!host.querySelector('[data-go="dnext"]').hasAttribute('disabled'));

  // Log verdict Commit + note on Deal 1 (Apex Health)
  host.querySelector('[data-go="vote0"]').click();
  const why1 = host.querySelector('[name="why"]');
  why1.value = 'MSA redlines complete';
  why1.dispatchEvent(new window.Event('input', { bubbles: true }));

  // Switch to Deal 2 (Northstar Freight) and log Best Case + note
  host.querySelector('[data-go="dnext"]').click();
  assert(host.textContent.includes('2 of 4 · Northstar Freight · 1 logged'));
  host.querySelector('[data-go="vote2"]').click();
  const why2 = host.querySelector('[name="why"]');
  why2.value = 'Waiting on procurement';
  why2.dispatchEvent(new window.Event('input', { bubbles: true }));

  // Switch to Deal 3 without touching it, then back to Deal 2 to confirm draft persisted
  host.querySelector('[data-go="dnext"]').click();
  assert(host.textContent.includes('3 of 4 · Meridian Bio · 2 logged'));
  host.querySelector('[data-go="dprev"]').click();
  assert.equal(host.querySelector('[name="why"]').value, 'Waiting on procurement');

  // Submit -> single manage_forecast(action='submit') carrying both dirty verdicts (leaving deals 3 & 4 untouched)
  host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].arguments.action, 'submit');
  assert.deepEqual(calls[0].arguments.payload.deal_verdicts, [
    { hubspot_id: 'd_1', category: 'commit', note: 'MSA redlines complete' },
    { hubspot_id: 'd_2', category: 'best_case', note: 'Waiting on procurement' },
  ]);
  assert.equal(host.querySelector('h2').textContent, 'Verdict saved.');
  assert(host.textContent.includes('Apex Health · Commit'));
  assert(host.textContent.includes('Northstar Freight · Best Case'));

  ctrl.destroy();
});

test('Scale & critic regressions: no self-nudge, stale/subroll nudge targeting, honest 250-deal counts, unique leader keys, rollup fallback copy, orphan deal note, primary_call_category & stale dots', async () => {
  // 1. No self-nudge for overdue Manager
  const mDom = makeDom();
  const mgrPayload = makeForecastCallPayload('manager');
  const mCtrl = renderForecastSurface(mDom.doc, mDom.host, mgrPayload);
  mDom.host.querySelector('[data-go="roll"]').click();
  mDom.host.querySelector('[data-go="detail:east"]').click();
  assert(!mDom.host.querySelector('[data-go="nudge"]'), 'Own overdue node detail must not show Preview nudge');
  assert(mDom.host.textContent.includes('Team sum fallback'), 'Overdue rollup detail must say Team sum fallback, not Closed won fallback');
  mDom.host.querySelector('[data-go="edit:east"]').click();
  assert(mDom.host.textContent.includes('Starting from team sum'), 'Own overdue rollup edit must say Starting from team sum');
  mDom.host.querySelector('[data-go="home"]').click();
  mDom.host.querySelector('[data-go="nudge"]').click();
  assert(mDom.host.textContent.includes('Sam Patel'), 'Manager nudge must target overdue report Sam Patel');
  assert(!mDom.host.textContent.includes('Your East Region forecast'), 'Manager nudge must never target self');
  mCtrl.destroy();

  // 2. Stale-node detail nudge pre-selection (no hijack), subroll nudge scoping, honest 250-deal counts, stale dots, primary_call_category='commit', unique leader keys
  const { window, doc, host } = makeDom();
  const calls = [];
  const p = make60PersonOrgPayload({ submitted: 60, overdue: 0, stale: 2 });
  p.datasets.call_brief.rows[0].open_deal_count = 250;
  p.datasets.call_brief.rows[0].primary_call_category = 'commit';
  const dirEast = p.datasets.agenda_queue.rows.find(r => r.node_key === 'dir_east');
  dirEast.open_deal_count = 120;
  const rep40 = p.datasets.agenda_queue.rows.find(r => r.node_key === 'rep_40');
  rep40.open_deal_count = 12;
  const ctrl = renderForecastSurface(doc, host, p, {
    callServerTool: async req => {
      calls.push(req);
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'ok' }) }] };
    },
  });

  // Stacked avatars cap at 6 + "+54" overflow with 0 overdue dots when 60/60 submitted (2 stale surfaced in text)
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av').length, 6);
  assert.equal(host.querySelector('.progress .av-more')?.textContent, '+54');
  assert(host.querySelector('.progress').textContent.includes('2 stale'));

  // Stale Director detail -> Preview nudge pre-selects dir_east (not hijacked)
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="detail:dir_east"]').click();
  assert(host.textContent.includes('+115 more open deals in pipeline.'), 'Detail must use server open_deal_count when > shown deals');
  host.querySelector('[data-go="nudge"]').click();
  assert.equal(host.querySelector('select[name="ntarget"]').value, 'dir_east', 'Stale detail nudge must pre-select dir_east');
  assert(host.textContent.includes('Your East Directorate forecast'));

  // Subroll nudge pre-selects scoped Manager 2's first overdue rep (rep_9)
  host.querySelector('[data-go="back"]').click(); // back to dir_east detail
  host.querySelector('[data-go="subroll:dir_east"]').click();
  host.querySelector('[data-go="detail:mgr_2"]').click();
  host.querySelector('[data-go="subroll:mgr_2"]').click();
  host.querySelector('[data-go="nudge"]').click();
  assert.equal(host.querySelector('select[name="ntarget"]').value, 'rep_9', 'Subroll nudge must pre-select scoped subtree overdue rep');

  // Detail with 0 docket deals but open_deal_count=12 says "12 open deals in pipeline." (no "+12 more")
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="rflt2"]').click();
  host.querySelector('[data-go="detail:rep_40"]').click();
  assert(host.textContent.includes('12 open deals in pipeline.'));
  assert(!host.textContent.includes('+12 more'));

  // Edit on dir_east stays focused without deal verdict noise and liveJ diffs against primary_call_category ('commit')
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="detail:dir_east"]').click();
  host.querySelector('[data-go="edit:dir_east"]').click();
  assert(!host.textContent.includes('Showing top 5 of 120 open deals.'));
  const n0 = host.querySelector('[name="n0"]');
  n0.value = '4500'; // dir_east children_rollup_commit is 4400000 -> +$100K above team
  n0.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelector('#fo-fc-judg').textContent, '+$100K');

  // Honest 250-deal counts on Model CTA & Deal Odds screen
  host.querySelector('[data-go="cancel"]').click();
  host.querySelector('[data-go="home"]').click();
  host.querySelector('.cap-cell[data-go="model"]').click();
  assert(host.querySelector('.foot [data-go="odds"]').textContent.includes('See 250 deals'));
  host.querySelector('.foot [data-go="odds"]').click();
  assert.equal(host.querySelector('h2').textContent, '250 deals still open');
  assert(host.textContent.includes('Top 12 of 250 open'));
  assert(host.querySelector('[data-go="oddsall"]').textContent.includes('Show all 25'));
  host.querySelector('[data-go="oddsall"]').click();
  assert(host.textContent.includes('Top 25 of 250 open'));

  // Unique leader keys after add -> add -> archive first -> add via direct Save team
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="options"]').click();
  host.querySelector('[data-go="setup_team"]').click();
  host.querySelector('[data-go="saddmgr"]').click();
  host.querySelector('[data-go="saddmgr"]').click();
  host.querySelector('[data-go="srm:leader_61"]').click();
  host.querySelector('[data-go="saddmgr"]').click();
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const cfg = calls.find(c => c.arguments.action === 'configure');
  const keys = cfg.arguments.payload.nodes.map(n => n.node_key);
  assert.equal(new Set(keys).size, keys.length, 'Every configured node_key must be unique after add/archive/add');
  ctrl.destroy();

  // 3. Orphan deal note without verdict fails validation and focuses the orphan deal in verdict-only mode
  const rDom = makeDom();
  const repCalls = [];
  const orgVPayload = make60PersonOrgPayload({ tier: 'org', submitted: 10, overdue: 18, stale: 1 });
  const rCtrl = renderForecastSurface(rDom.doc, rDom.host, orgVPayload, {
    callServerTool: async req => { repCalls.push(req); return { isError: false, content: [{ type: 'text', text: '{}' }] }; },
  });
  rDom.host.querySelector('[data-go="roll"]').click();
  rDom.host.querySelector('[data-go="rflt2"]').click();
  rDom.host.querySelector('[data-go="detail:rep_1"]').click();
  rDom.host.querySelector('[data-go="edit:rep_1"]').click();
  const why = rDom.host.querySelector('[name="why"]');
  why.value = 'Champion left company';
  why.dispatchEvent(new rDom.window.Event('input', { bubbles: true }));
  rDom.host.querySelector('[data-go="dnext"]').click(); // move to Deal 2
  rDom.host.querySelector('[data-go="vote0"]').click(); // log Commit on Deal 2
  rDom.host.querySelector('[data-go="save"]').click();
  assert(rDom.host.querySelector('#fo-fc-err').textContent.includes('verdict for Apex Health.'));
  assert(rDom.host.textContent.includes('1 of 4 · Apex Health'), 'Validation error must jump switcher back to orphan deal');
  assert.equal(repCalls.length, 0);
  rCtrl.destroy();
});

test('PR 3: live single & bulk email nudges, copy_fallback when Resend unconfigured, and SMS Reply STOP copy draft', async () => {
  const { doc, host } = makeDom();
  const calls = [];
  let copiedText = '';
  Object.defineProperty(doc, 'defaultView', { value: { navigator: { clipboard: { writeText: async txt => { copiedText = txt; } } } }, configurable: true });
  let mode = 'sent';
  const payload = makeForecastCallPayload('org');
  payload.datasets.agenda_queue.rows[3].claude_thread_url = 'https://claude.ai/chat/11111111-2222-3333-4444-555555555555';

  const ctrl = renderForecastSurface(doc, host, payload, {
    callServerTool: async req => {
      calls.push(req);
      if (mode === 'fallback') {
        return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'copy_fallback', delivery_mode: 'copy_fallback', message: 'Email delivery is not configured on this server; copied Claude draft.' }) }] };
      }
      const isBulk = req.arguments.payload.mode === 'all_overdue';
      return {
        isError: false,
        content: [{
          type: 'text',
          text: JSON.stringify({
            status: 'sent',
            delivery_mode: 'resend',
            sent_count: isBulk ? 2 : 1,
            message: isBulk ? 'Sent 2 Claude check-in emails.' : 'Sent Claude check-in email to East Region.',
          }),
        }],
      };
    },
  });

  // Open Nudge -> default Email tab shows Send email nudge + Nudge all 2
  host.querySelector('[data-go="nudge"]').click();
  assert(host.querySelector('[data-go="send_nudge"]').textContent.includes('Send email nudge'));
  assert(host.querySelector('[data-go="send_all_nudge"]').textContent.includes('Nudge all 2'));

  // 1. Live single email nudge calls manage_forecast(action='nudge', target_node_keys=['east'])
  host.querySelector('[data-go="send_nudge"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, 'manage_forecast');
  assert.equal(calls[0].arguments.action, 'nudge');
  assert.deepEqual(calls[0].arguments.payload, {
    target_node_keys: ['east'],
    channel: 'email',
    dry_run: false,
    fiscal_period: '2026-Q4',
    cycle_key: '2026-Q4-W06',
  });
  assert(host.querySelector('.msg.good').textContent.includes('Sent Claude check-in email to East Region.'));

  // 2. Live bulk nudge calls manage_forecast(action='nudge', mode='all_overdue', include_stale=true, dry_run=false)
  host.querySelector('[data-go="send_all_nudge"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].arguments.payload, {
    mode: 'all_overdue',
    include_stale: true,
    channel: 'email',
    dry_run: false,
    fiscal_period: '2026-Q4',
    cycle_key: '2026-Q4-W06',
  });
  assert(host.querySelector('.msg.good').textContent.includes('Sent 2 Claude check-in emails.'));

  // 3. When Resend is unconfigured, copy_fallback copies the Claude draft and surfaces honest notice
  mode = 'fallback';
  host.querySelector('[data-go="send_nudge"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert(host.querySelector('.msg').textContent.includes('Email delivery is not configured'));
  assert(copiedText.includes('https://claude.ai/chat/11111111-2222-3333-4444-555555555555'));
  assert(!copiedText.includes('forkops.ai/c/'));

  // 4. Text tab renders STOP to opt out and copies SMS draft with STOP + Claude link
  copiedText = '';
  host.querySelector('[data-go="channel1"]').click();
  assert(host.textContent.includes('STOP to opt out'));
  host.querySelector('[data-go="copy_nudge"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert(copiedText.includes('https://claude.ai/chat/11111111-2222-3333-4444-555555555555'));
  assert(copiedText.includes('STOP to opt out.'));
  assert(host.textContent.includes('Draft copied'));
  ctrl.destroy();
});

test('PR 3: More -> Forecast accuracy renders longitudinal metrics, leader judgment value-add, pagination, and honest empty state', () => {
  // 1. Populated multi-quarter state via diagnostics.forecast_accuracy_rows (forecast_call@v1)
  const { doc, host } = makeDom();
  const payload = makeForecastCallPayload('org');
  payload.diagnostics.overall_mape_pct = 4.8;
  payload.diagnostics.overall_bias_pct = 1.2;
  payload.diagnostics.commit_hit_rate_pct = 88.5;
  payload.diagnostics.avg_override_value_add_pct = 3.4;
  payload.diagnostics.completed_checkpoints = 12;
  payload.diagnostics.forecast_accuracy_rows = Array.from({ length: 12 }, (_, i) => ({
    node_key: i % 2 === 0 ? 'org_root' : 'west',
    display_name: i % 2 === 0 ? 'CRO' : 'West Region',
    fiscal_period: i < 6 ? '2026-Q3' : '2026-Q2',
    cycle_week_index: (i % 6) + 1,
    submitted_call: 360000 - i * 5000,
    actual_closed_won: 348000,
    abs_error_pct: Number((3.4 + i * 0.2).toFixed(1)),
    override_value_add_pct: i === 0 ? 3.4 : null,
  }));

  const ctrl = renderForecastSurface(doc, host, payload);
  ctrl.setView('decisions_and_accuracy');
  const accBtn = host.querySelector('[data-go="accuracy"]');
  assert(accBtn && accBtn.textContent.includes('Full accuracy ledger'));

  accBtn.click();
  assert.equal(host.querySelector('h2').textContent, 'Forecast accuracy');
  const txt = host.textContent;
  assert(txt.includes('12 checkpoints.'));
  assert(txt.includes('MAPE 4.8%'));
  assert(txt.includes('Bias +1.2%'));
  assert(txt.includes('Worst Case hit 88.5%'));
  assert(txt.includes('Judgment +3.4 pts'));
  assert(txt.includes('+3.4 pts'));
  assert(txt.includes('$360K / $348K'));
  assert(txt.includes('3.4%'));
  assert.equal(host.querySelectorAll('.list .row').length, 10, 'Should paginate to 10 checkpoints initially');

  host.querySelector('[data-go="accall"]').click();
  assert.equal(host.querySelectorAll('.list .row').length, 12, 'Show all 12 must reveal all checkpoints');
  ctrl.destroy();

  // 2. Empty state when 0 quarters have closed
  const eDom = makeDom();
  const emptyPayload = makeForecastCallPayload('org');
  const eCtrl = renderForecastSurface(eDom.doc, eDom.host, emptyPayload);
  eCtrl.setView('decisions_and_accuracy');
  eDom.host.querySelector('[data-go="accuracy"]').click();
  assert.equal(eDom.host.querySelector('h2').textContent, 'Forecast accuracy');
  assert(eDom.host.textContent.includes('Builds as quarters close.'));
  assert(eDom.host.textContent.includes('Lock calls weekly; accuracy appears once a quarter closes.'));
  assert.equal(eDom.host.querySelectorAll('.facts').length, 0, 'Empty state must not show bogus 0% accuracy metrics');
  eCtrl.destroy();
});

test('Suite switcher strictly exposes sales_analytics and sales_forecast only, with zero retired or Coming soon entries', () => {
  for (const slug of ['mbr_qbr', 'play_calling', 'territory_design', 'revenue_pulse', 'ml_forecast', 'human_forecast', 'forecast_call']) {
    const p = {
      schema_version: 2,
      package: { name: slug, title: slug, version: 'v1', citation: `${slug}@v1`, role: 'owner', preview: false },
      extends: `${slug}@v1`,
      views: [{ id: 'overview', title: 'Overview', mode: 'blocks', blocks: [] }],
      datasets: { exec_scorecard: { rows: [{ closed_won: 100 }] }, play_summary: { rows: [{ active_play_count: 1 }] } },
    };
    assert.equal(shouldUseForecastSurface(p), false, `shouldUseForecastSurface must return false for ${slug}`);
  }
  const { doc, host } = makeDom();
  const ctrl = renderForecastSurface(doc, host, makeMlPayload(), { selectPackage: async () => {} });
  host.querySelector('[data-go="flows"]').click();
  const btns = [...host.querySelectorAll('[data-go^="flow:"]')].map(b => b.getAttribute('data-go'));
  assert.deepEqual(btns, ['flow:sales_analytics', 'flow:sales_forecast']);
  assert(!host.textContent.includes('Coming soon'));
  ctrl.destroy();
});

test('ML Forecast handoff Visual A & B: dual-lane gauge + in-place hover, Hermite distribution + scrub/quota/spikes, connected tree, new-deals drill-in, deal filters & suite switcher', async () => {
  const { window, doc, host } = makeDom();
  const sent = [];
  const switched = [];
  const wonDeals = [
    { hubspot_id: 'w_1', dealname: 'Beacon Logistics — Enterprise', owner_name: 'Maya Chen', owner_email: 'maya@fairharbor.io', amount: 310000, close_date: '2026-11-02' },
    { hubspot_id: 'w_2', dealname: 'Apex Health — Annual Renewal', owner_name: 'Alex Rivera', owner_email: 'alex@fairharbor.io', amount: 245000, close_date: '2026-12-09' },
    { hubspot_id: 'w_3', dealname: 'Northstar Freight — Expansion', owner_name: 'Jordan Hale', owner_email: 'jordan@fairharbor.io', amount: 95000, close_date: '2026-12-11' },
    ...Array.from({ length: 15 }, (_, i) => ({
      hubspot_id: `w_ex_${i + 1}`, dealname: `Mid-Market Win ${i + 1}`, owner_name: 'Jo Patel', owner_email: 'jo@fairharbor.io',
      amount: 60000 + i * 2000, close_date: `2026-11-${String(10 + i).padStart(2, '0')}`,
    })),
  ];
  const makeSlices = (shift = 0) => Array.from({ length: 16 }, (_, i) => {
    const a = i / 16, b = (i + 1) / 16, x = (a + b) / 2;
    const lo = 3900000 + shift + i * 90000, hi = lo + 90000, z = (lo + 45000 - (4380000 + shift)) / 310000;
    const h = Number(Math.exp(-0.5 * z * z).toFixed(4));
    const chance = `${Number((h * 8.6).toFixed(1))}%`;
    const odds = `${Number(Math.max(1, 100 - i * 6.2).toFixed(1))}%`;
    return {
      x, a, b, h,
      label: !i ? `Below $${hi.toLocaleString('en-US')}` : (i === 15 ? `From $${lo.toLocaleString('en-US')}` : `$${lo.toLocaleString('en-US')} – $${hi.toLocaleString('en-US')}`),
      threshold: !i ? 'all outcomes' : `$${lo.toLocaleString('en-US')}`,
      compact: `$${((lo + 45000) / 1e6).toFixed(2)}M`,
      chance, odds, outcome: '',
    };
  });
  const baseVis = {
    kind: 'continuous', scenario: 'Forecast', deals: '234 deals', wins: '18 deals',
    short: { won: '$1.72M', expected: '$4.60M', open: '$2.66M', new: '$213K', left: '$2.87M', p10: '$4.15M', p90: '$5.03M', pipe: '$9.85M' },
    display: { won: '$1,724,757.08', expected: '$4,595,673.31', open: '$2,657,916.23', new: '$213,000', left: '$2,870,916.23', p10: '$4,154,021.09', p90: '$5,025,079.18', pipe: '$9,850,000' },
    gauge: { positions: { won: 0.337, mean: 0.898, p10: 0.812, p90: 0.982, quota: 0 }, quota: null, quota_long: null, gap: null, gap_above: false, hit: null },
    chart: { p10: 0.188, mean: 0.426, p90: 0.658, quota: null, quota_below: false, quota_above: false },
    slices: makeSlices(213000),
  };
  const openVis = {
    kind: 'continuous', scenario: 'Open deals only', deals: '234 deals', wins: '18 deals',
    short: { won: '$1.72M', expected: '$4.38M', open: '$2.66M', new: '$0', left: '$2.66M', p10: '$3.94M', p90: '$4.81M', pipe: '$9.85M' },
    display: { won: '$1,724,757.08', expected: '$4,382,673.31', open: '$2,657,916.23', new: '$0', left: '$2,657,916.23', p10: '$3,941,021.09', p90: '$4,812,079.18', pipe: '$9,850,000' },
    gauge: { positions: { won: 0.352, mean: 0.895, p10: 0.805, p90: 0.982, quota: 0 }, quota: null, quota_long: null, gap: null, gap_above: false, hit: null },
    chart: { p10: 0.188, mean: 0.426, p90: 0.658, quota: null, quota_below: false, quota_above: false },
    slices: makeSlices(0),
  };
  const mlNoQuota = {
    schema_version: 2,
    package: { name: 'sales_forecast', title: 'Sales Forecast', version: 'v1', citation: 'sales_forecast@v1', role: 'owner', preview: false, active_view: 'model_forecast' },
    extends: 'sales_forecast@v1',
    view_id: 'model_forecast',
    period: 'FY27 Q4',
    views: [
      { id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', blocks: [] },
      { id: 'model_forecast', title: 'Model Forecast', mode: 'blocks', blocks: [] },
    ],
    datasets: {
      call_brief: {
        rows: [{
          fiscal_period: 'FY27 Q4', day_of_quarter: 74, total_days_in_quarter: 92,
          quota: null, closed_won_qtd: 1724757.08, qtd_won_deals: 18, model_open_pipeline: 9850000, open_deal_count: 234,
          model_weighted_open: 2657916.23,
          model_p10: 3941021.09, model_p50: 4382673.31, model_median: 4375000, model_p90: 4812079.18,
          model_composite_p10: 4154021.09, model_composite_p50: 4595673.31, model_composite_p90: 5025079.18, model_create_and_close_est: 213000, range_shape: 'diversified',
        }],
      },
      agenda_queue: { rows: [] },
      ml_deal_predictions: {
        rows: [
          {
            hubspot_id: 'hs_delta_3', dealname: 'Delta Services — Fairharbor Connect (3)',
            owner_name: 'Jordan Hale', owner_email: 'jordan@fairharbor.io', dealstage: 'Qualification',
            close_date: '2026-12-28', amount: 150200, win_probability_pct: 24.5, expected_value: 36799,
            risk_flag: 'stage_stalled', slip_count: 2, days_in_stage: 26,
            primary_risk_reason: '26d in Qualification (2.4x won median) and pushed 2 quarters.',
          },
          {
            hubspot_id: 'hs_cobalt_1', dealname: 'Cobalt Stack — Fairharbor Platform',
            owner_name: 'Jo Patel', owner_email: 'jo@fairharbor.io', dealstage: 'Negotiation',
            close_date: '2026-12-16', amount: 81000, win_probability_pct: 72.0, expected_value: 58320,
            risk_flag: 'on_track', slip_count: 0, days_in_stage: 9,
            primary_risk_reason: 'Healthy stage velocity.',
          },
          {
            hubspot_id: 'hs_timber_2', dealname: 'Timber Advisory — Insights',
            owner_name: 'Theo Park', owner_email: 'theo@fairharbor.io', dealstage: 'Proposal',
            close_date: '2026-12-20', amount: 42000, win_probability_pct: 51.0, expected_value: 21420,
            risk_flag: 'on_track', slip_count: 0, days_in_stage: 6,
            primary_risk_reason: 'Healthy stage velocity.',
          },
        ],
      },
      stage_calibration: {
        rows: [{ stage: 'Qualification', open_deals: 62, avg_win_probability_pct: 24.5, expected_amount: 820000 }],
      },
    },
    diagnostics: {
      currency_code: 'USD', won_deals: wonDeals, won_deal_count: 18,
      range_distribution: { range_shape: 'diversified', bins: [], open_bins: [], visual: { baseline: baseVis, open: openVis } },
    },
  };
  const ctrl = renderForecastSurface(doc, host, mlNoQuota, {
    sendMessage: q => sent.push(q),
    selectPackage: async pkg => { switched.push(pkg); },
  });

  // 1. Visual A: Resting home leads with $4.60M, inline Forecast popover, $9.85M open pipeline -> odds, dual-lane .ms gauge
  assert.equal(host.querySelector('.hero .read').textContent, '$4.60M');
  assert(host.querySelector('[data-ml-scen]').textContent.includes('Forecast'));
  assert(host.querySelector('.hero .delta[data-go="odds"]').textContent.includes('$9.85M') && host.querySelector('.hero .delta[data-go="odds"]').textContent.includes('open pipeline'));
  assert(host.querySelector('.ms .zone.bank').textContent.includes('$1.72M') && host.querySelector('.ms .zone.bank').textContent.includes('won'));
  assert(host.querySelector('.ms .zone.add').textContent.includes('+$2.87M') && host.querySelector('.ms .zone.add').textContent.includes('still to close'));
  assert(!host.querySelector('.ms .zone.plan'), 'No quota label when quota is unconfigured');
  assert(host.querySelector('.ms .rLbl').textContent.includes('80% likely range') && host.querySelector('.ms .rLbl').textContent.includes('$4.15M–$5.03M'));

  // 2. Visual A hover: delegated .ms focusin/pointermove swaps in-place .gread caption, activates vertical purple needle, underlines zone, and Escape clears
  const addBtn = host.querySelector('.ms .zone.add');
  addBtn.dispatchEvent(new window.Event('focusin', { bubbles: true }));
  const gread = host.querySelector('.ms .gread');
  assert(!gread.hidden, 'Focusing/hovering still-to-close zone reveals in-place .gread breakdown');
  assert(gread.textContent.includes('$2,870,916.23') && gread.textContent.includes('$2,657,916.23') && gread.textContent.includes('$213,000'));
  assert.equal(host.querySelector('.ms .needle').getAttribute('opacity'), '1');
  assert(addBtn.hasAttribute('data-current'));
  doc.dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
  assert(gread.hidden, 'Escape clears active gauge hover readout');
  assert.equal(host.querySelector('.ms .needle').getAttribute('opacity'), '0');

  // 3. Clicking "$1.72M won" opens Won deals with Rep filter, High/Low Size & Close date toggle sort, live search, and 15-row pagination
  host.querySelector('[data-go="won_deals"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Won deals');
  assert(host.textContent.includes('18 deals · $1.72M closed won'));
  assert.equal(host.querySelectorAll('.list .row').length, 15, 'Won deals paginates cleanly at 15 rows');
  assert(host.querySelector('.list .row').textContent.includes('Beacon Logistics — Enterprise'), 'Default Size ↓ shows $310K top deal first');
  host.querySelector('[data-go="dsort:won:a"]').click();
  assert(host.querySelector('.list .row').textContent.includes('Mid-Market Win 1'), 'Size ↑ puts $60K deal first');
  host.querySelector('[data-go="dsort:won:iso"]').click();
  assert(host.querySelector('.list .row').textContent.includes('Northstar Freight — Expansion'), 'Close date ↓ puts Dec 11 win first');
  const wRepSel = host.querySelector('[name="drep:won"]');
  wRepSel.querySelector('option[value="Alex Rivera"]').selected = true;
  wRepSel.dispatchEvent(new window.Event('change', { bubbles: true }));
  assert.equal(host.querySelectorAll('.list .row').length, 1, 'Rep filter isolates Alex Rivera won deals');
  host.querySelector('[data-go="dclear:won"]').click();
  host.querySelector('[data-go="wonall"]').click();
  assert.equal(host.querySelectorAll('.list .row').length, 18, 'Show all expands all 18 won deals');
  const wSrch = host.querySelector('[name="dq:won"]');
  wSrch.value = 'apex';
  wSrch.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelectorAll('.list .row').length, 1, 'Live search narrows won deals without full re-render');
  host.querySelector('[data-go="ask_won:w_2"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Continue in Claude');
  assert(host.querySelector('textarea[name="prompt"]').value.includes('Apex Health — Annual Renewal'));
  host.querySelector('[data-go="home"]').click();

  // 4. Inline Forecast popover switches to "Open deals only" ($4.38M, $3.94M–$4.81M) and back to Forecast ($4.60M)
  host.querySelector('[data-ml-scen]').click();
  assert(host.querySelector('.mlsw'), 'Inline scenario popover must open');
  host.querySelector('.mlsw [data-go="case:3"]').click();
  assert.equal(host.querySelector('.hero .read').textContent, '$4.38M');
  assert(host.querySelector('[data-ml-scen]').textContent.includes('Open deals only'));
  assert(host.querySelector('.ms .rLbl').textContent.includes('$3.94M–$4.81M'));
  host.querySelector('[data-ml-scen]').click();
  host.querySelector('.mlsw [data-go="case:0"]').click();
  assert.equal(host.querySelector('.hero .read').textContent, '$4.60M');

  // 5. Visual B: Where the quarter could land renders monotone Hermite spline, overhead bracket, keyboard scrubbing + Escape reset, connected tree, and From new drill-in
  host.querySelector('.ms [data-go="range"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Where the quarter could land');
  assert(host.querySelector('.mlp svg.chart path'), 'Monotone cubic Hermite curve SVG must render');
  assert(host.querySelector('.mlo').textContent.includes('80% likely') && host.querySelector('.mlo').textContent.includes('$4.15M'));
  assert(host.querySelector('.mls').textContent.includes('Includes $213K from new deals'));
  assert(host.querySelector('.mlb svg'), 'Connected How it’s built SVG tree must render');
  assert(host.querySelectorAll('.mlbr .mlsrc').length === 3, 'Baseline tree renders Won, From open, and From new columns');

  // Keyboard scrub moves slider, reveals Reset button, updates live readout, and first Escape resets without leaving screen
  const plot = host.querySelector('.mlp[role="slider"]');
  plot.dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'ArrowRight' }));
  assert(!host.querySelector('.mlrs').hidden, 'Scrubbing reveals Reset button');
  assert(host.querySelector('.mlo').textContent.includes('chance of at least'));
  assert(host.querySelector('.mls').textContent.includes('in slice'));
  doc.dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
  assert(host.querySelector('.mlrs').hidden, 'First Escape clears pinned scrub readout');
  assert.equal(host.querySelector('h2').textContent, 'Where the quarter could land', 'First Escape stays on Landing range');

  // Clicking "From new >" opens Expected from new deals drill-in and "Show open deals only" flips mode
  host.querySelector('.mlbr [data-go="new_deals"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Expected from new deals');
  assert(host.textContent.includes('Forecast includes $213K in new revenue.'));
  host.querySelector('[data-go="ml_open_only"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Where the quarter could land');
  assert.equal(host.querySelectorAll('.mlbr .mlsrc').length, 2, 'Open-only tree omits From new column');
  assert(host.querySelector('.mls').textContent.includes('Open deals only.'));

  // Clicking "Won >" in tree drills into Won deals and Back returns
  host.querySelector('.mlbr [data-go="won_deals"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Won deals');
  host.querySelector('[data-go="back"]').click();

  // 6. Open deals list supports Rep filter, High/Low Size / Close date / Win odds sort, live search, and Deal Detail navigation
  host.querySelector('.mlbr [data-go="odds"]').click();
  assert.equal(host.querySelector('h2').textContent, '234 deals still open');
  assert(host.querySelector('.list .row').textContent.includes('Delta Services'), 'Default Size ↓ puts $150.2K first');
  host.querySelector('[data-go="dsort:odds:wp"]').click();
  assert(host.querySelector('.list .row').textContent.includes('Cobalt Stack'), 'Win odds ↓ puts 72% deal first');
  host.querySelector('[data-go="dsort:odds:wp"]').click();
  assert(host.querySelector('.list .row').textContent.includes('Delta Services'), 'Win odds ↑ puts 24.5% deal first');
  host.querySelector('[data-go="dsort:odds:iso"]').click();
  assert(host.querySelector('.list .row').textContent.includes('Cobalt Stack'), 'Close date ↑ puts Dec 16 deal first');
  const oRepSel = host.querySelector('[name="drep:odds"]');
  oRepSel.querySelector('option[value="Jordan Hale"]').selected = true;
  oRepSel.dispatchEvent(new window.Event('change', { bubbles: true }));
  assert.equal(host.querySelectorAll('.list .row').length, 1);
  host.querySelector('[data-go="dclear:odds"]').click();
  const oSrch = host.querySelector('[name="dq:odds"]');
  oSrch.value = 'timber';
  oSrch.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelectorAll('.list .row').length, 1);
  oSrch.value = '';
  oSrch.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('[data-go="deal_detail:hs_delta_3"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Delta Services — Fairharbor Connect (3)');
  const dt = host.textContent;
  assert(dt.includes('Jordan Hale · Qualification') && dt.includes('$150.2K') && dt.includes('24.5%') && dt.includes('Slips 2'));
  host.querySelector('[data-go="ask_deal:hs_delta_3"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Continue in Claude');
  host.querySelector('[data-go="handoff"]').click();
  assert.equal(sent.length, 1);

  // 7. Quota-configured Visual A & B renders quota guide, green tail, and exact quota hit odds; Lumpy 2-deal rep renders discrete stems
  const mlQuota = structuredClone(mlNoQuota);
  mlQuota.datasets.call_brief.rows[0].quota = 4950000;
  mlQuota.diagnostics.range_distribution.visual.baseline.gauge = {
    positions: { won: 0.337, mean: 0.898, p10: 0.812, p90: 0.982, quota: 0.968 },
    quota: '$4.95M', quota_long: '$4,950,000', gap: '$354,326.69', gap_above: true, hit: '14%',
  };
  mlQuota.diagnostics.range_distribution.visual.baseline.chart.quota = 0.617;
  const qCtrl = renderForecastSurface(doc, host, mlQuota);
  assert(host.querySelector('.ms .zone.plan').textContent.includes('$4.95M'), 'Quota caption renders on Visual A');
  host.querySelector('.ms [data-go="range"]').click();
  assert(host.querySelector('.mlo').textContent.includes('14%') && host.querySelector('.mlo').textContent.includes('$4.95M'));
  assert(host.querySelector('.mls').textContent.includes('Green tail shows outcomes at or above quota'));
  assert(host.querySelector('.mlp svg.chart text.tick').textContent.includes('$4.95M quota'));
  qCtrl.destroy();

  const mlLumpy = structuredClone(mlNoQuota);
  mlLumpy.datasets.call_brief.rows[0].open_deal_count = 2;
  mlLumpy.datasets.call_brief.rows[0].model_create_and_close_est = 0;
  mlLumpy.datasets.call_brief.rows[0].model_composite_p50 = 215000;
  mlLumpy.datasets.call_brief.rows[0].model_p50 = 215000;
  mlLumpy.diagnostics.range_distribution.visual = {
    baseline: {
      kind: 'spikes', scenario: 'Forecast', deals: '2 deals', wins: '2 deals',
      short: { won: '$80K', expected: '$215K', open: '$135K', new: '$0', left: '$135K', p10: '$80K', p90: '$360K', pipe: '$280K' },
      display: { won: '$80,000', expected: '$215,000', open: '$135,000', new: '$0', left: '$135,000', p10: '$80,000', p90: '$360,000', pipe: '$280,000' },
      gauge: { positions: { won: 0.218, mean: 0.587, p10: 0.218, p90: 0.982, quota: 0 }, quota: null, quota_long: null, gap: null, gap_above: false, hit: null },
      chart: { p10: 0.102, mean: 0.486, p90: 0.898, quota: null, quota_below: false, quota_above: false },
      slices: [
        { x: 0.102, a: 0, b: 0.188, h: 0.667, label: '$80,000', threshold: '$80,000', compact: '$80K', chance: '22%', odds: '100%', outcome: 'Neither' },
        { x: 0.273, a: 0.188, b: 0.5, h: 1, label: '$140,000', threshold: '$140,000', compact: '$140K', chance: '33%', odds: '78%', outcome: 'Small only' },
        { x: 0.727, a: 0.5, b: 0.813, h: 0.545, label: '$300,000', threshold: '$300,000', compact: '$300K', chance: '18%', odds: '45%', outcome: 'Large only' },
        { x: 0.898, a: 0.813, b: 1, h: 0.818, label: '$360,000', threshold: '$360,000', compact: '$360K', chance: '27%', odds: '27%', outcome: 'Both' },
      ],
      spikes_copy: { lead_em: 'Four possible finishes', lead_rest: 'from two open deals.', detail: '$215K is the average. No combination lands there.' },
    },
  };
  const lCtrl = renderForecastSurface(doc, host, mlLumpy);
  assert.equal(host.querySelector('.hero .read').textContent, '$215K');
  assert(host.querySelector('.hero .delta[data-go="range"]').textContent.includes('Explore 4 outcomes'));
  host.querySelector('.hero .delta[data-go="range"]').click();
  assert(host.querySelector('.mlo').textContent.includes('Four possible finishes'));
  assert(host.querySelector('.mls').textContent.includes('No combination lands there.'));
  assert(host.querySelector('.mlp svg.chart').textContent.includes('Small only') && host.querySelector('.mlp svg.chart').textContent.includes('Both'));
  host.querySelector('.mlp[role="slider"]').dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'Home' }));
  assert(host.querySelector('.mls').textContent.includes('exactly'));
  lCtrl.destroy();

  // 8. Masthead switcher exposes strictly Sales Analytics & Sales Forecast with active loading spinner + top progress bar
  let resolveSwitch;
  const pendingCtrl = renderForecastSurface(doc, host, mlNoQuota, {
    sendMessage: q => sent.push(q),
    selectPackage: pkg => { switched.push(pkg); return new Promise(r => { resolveSwitch = r; }); },
  });
  host.querySelector('[data-go="flows"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Switch view');
  assert(host.textContent.includes('Sales Analytics') && host.textContent.includes('Sales Forecast'));
  assert(!host.textContent.includes('Coming soon'));
  assert.equal(host.querySelector('[data-go="flow:play_calling"]'), null);
  assert.equal(host.querySelector('[data-go="flow:mbr_qbr"]'), null);
  host.querySelector('[data-go="flow:sales_analytics"]').click();
  assert(host.querySelector('.load-bar'), 'Top loading bar must render while switching views');
  assert(host.querySelector('[data-go="flow:sales_analytics"].is-loading .spin'), 'Clicked row must show active spinner while loading');
  assert(host.textContent.includes('Loading Sales Analytics…'), 'Header subtitle must name the view being loaded');
  resolveSwitch();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(switched.length, 1);
  assert.equal(switched[0].name, 'sales_analytics');

  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="options"]').click();
  assert(host.textContent.includes('Weekly schedule'));
  assert(!host.textContent.includes('Landing range') && !host.textContent.includes('Won deals') && !host.textContent.includes('Scored open deals') && !host.textContent.includes('Team call'));

  // Escape pops cleanly back to Model Forecast ($4.60M baseline)
  doc.dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
  assert.equal(host.querySelector('.hero .read').textContent, '$4.60M');
  pendingCtrl.destroy();
  ctrl.destroy();
});

test('P1-1: stock_views_modified disables forecast-surface hijack; view_id & outer tab switches map to forecast-surface screens', () => {
  const fc = makeForecastCallPayload('org');
  assert.equal(shouldUseForecastSurface(fc), true);
  assert.equal(shouldUseForecastSurface({ ...fc, stock_views_modified: true }), false);
  assert.equal(
    shouldUseForecastSurface({
      ...fc,
      views: [{ id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', custom: true, blocks: [] }],
    }),
    false,
  );

  // Direct open with view_id='model_forecast' lands on Model Forecast lens immediately
  const { doc, host } = makeDom();
  const modelCtrl = renderForecastSurface(doc, host, { ...fc, view_id: 'model_forecast' });
  assert.equal(host.querySelector('.hero .read').textContent, '$312K');
  modelCtrl.setView('forecast_command_center');
  assert.equal(host.querySelector('.cap-hero').textContent, '$360K');
  modelCtrl.destroy();

  // Outer renderPackageV2 tab click switches forecast-surface screen live without destroying controller
  const dom2 = makeDom();
  renderPackageV2(dom2.doc, dom2.host, {
    ...fc,
    package: { ...fc.package, active_view: 'forecast_command_center' },
  });
  assert.equal(dom2.host.querySelector('.cap-hero').textContent, '$360K');
  const modelTab = dom2.host.querySelector('.view-tab[data-view-id="model_forecast"]');
  assert(modelTab, 'Outer model_forecast tab must exist in DOM');
  modelTab.click();
  assert.equal(dom2.host.querySelector('.hero .read').textContent, '$312K', 'Clicking outer model_forecast tab switches to Model Forecast lens');
});

test('Tracks 1-4 Visual Polish: meter monotonic labels, dots<=12, Org Viewer RBAC, focus guard, call_ledger, agenda priority, deal inspection & openLink', () => {
  const { window, doc, host } = makeDom();
  const openedUrls = [];
  let focusCalls = 0;
  // Simulate Chrome iframe where userActivation.isActive is false (synthetic click / async render)
  Object.defineProperty(doc, 'defaultView', { value: { navigator: { userActivation: { isActive: false } } }, configurable: true });
  const origFocus = window.HTMLElement.prototype.focus;
  window.HTMLElement.prototype.focus = function () { focusCalls++; return origFocus?.apply(this, arguments); };

  const fc = makeForecastCallPayload('org');
  // Set FairHarbor-style numbers where Model P50 ($975.7K) > Quota ($750K) and 9 of 9 submitted
  fc.datasets.call_brief.rows[0] = {
    ...fc.datasets.call_brief.rows[0],
    quota: 750000, closed_won_qtd: 269000, human_call: 758000, human_commit: 650000, human_best_case: 925000,
    model_p50: 975654.93, model_p10: 687000, model_p90: 1249000, wow_call_delta: 48000,
    submitted_nodes: 9, total_nodes: 9, overdue_nodes: 0, stale_nodes: 0,
    dollars_at_risk: 1460000, active_play_count: 9, movement_window_label: 'Since locked cycle 2026-W46 (2026-11-11 -> 2026-11-18)',
  };
  fc.datasets.agenda_queue.rows[0] = {
    ...fc.datasets.agenda_queue.rows[0],
    quota: 750000, closed_won_qtd: 269000, commit_amount: 650000, most_likely_amount: 758000, best_case_amount: 925000,
    human_call: 758000, model_p50: 975654.93, dollars_at_risk: 1460000, active_play_count: 9, wow_delta: 48000,
    top_inspection_focus: '$217.7K below Model P50 · $1.46M at risk (9 plays)', submission_status: 'submitted_on_time', has_submission: true,
  };
  fc.datasets.agenda_queue.rows[3] = {
    ...fc.datasets.agenda_queue.rows[3],
    priority_rank: 1, dollars_at_risk: 789000, active_play_count: 3, wow_delta: 29000,
    top_inspection_focus: '$159.7K below Model P50', submission_status: 'submitted_late', has_submission: true,
  };
  fc.datasets.deal_inspection_docket.rows[0] = {
    ...fc.datasets.deal_inspection_docket.rows[0],
    play_type: 'commit_vs_model_audit', what_moved_bucket: 'pulled_in', concentration_pct: 32.0,
    inspection_question: 'What backup path covers this deal if legal slips?',
    recommended_action: 'Assign exec sponsor by Friday.',
    hubspot_url: 'https://app.hubspot.com/contacts/12345/record/0-3/990006',
  };
  fc.datasets.call_movement_summary.rows = [
    { step_id: 'start_open', step: 'Started', amount: 1260000, gross_amount: 1260000, step_type: 'start' },
    { step_id: 'new', step: 'New', amount: 358000, gross_amount: 358000, step_type: 'delta' },
    { step_id: 'pulled_in', step: 'Pulled in', amount: 94000, gross_amount: 94000, step_type: 'delta' },
    { step_id: 'closed_won', step: 'Won', amount: -156000, gross_amount: 156000, step_type: 'delta' },
    { step_id: 'end_open', step: 'Still open', amount: 1554000, gross_amount: 1554000, step_type: 'total' },
  ];
  fc.datasets.call_decisions_ledger = {
    rows: [
      { entry_type: 'call_override', node_key: 'east', display_name: 'East Region', owner_email: 'east@acme.com', amount: -8000, category: 'call_override', status: 'recorded', detail: 'Haircut East -$8K on legal timing.' },
      { entry_type: 'deal_verdict', node_key: 'east', display_name: 'East Region', owner_email: 'east@acme.com', hubspot_id: 'd_apex', amount: null, category: 'commit', status: 'confirmed', detail: 'Hold in commit with exec sponsor call.' },
      { entry_type: 'call_action', node_key: 'west', display_name: 'West Region', owner_email: 'marcus@acme.com', due_date: '2026-11-25', category: 'action', status: 'open', detail: 'Lock executive sponsor ROI review.' },
    ],
  };
  fc.datasets.trailing_accuracy_panel = {
    rows: [
      { panel_section: 'weekly_stability', fiscal_period: 'FY27 Q4', cycle_label: 'Wk 2 · Nov 11', cycle_status: 'locked', human_call: 710000, commit_amount: 595000, wow_delta: null },
      { panel_section: 'weekly_stability', fiscal_period: 'FY27 Q4', cycle_label: 'Wk 3 · Nov 18', cycle_status: 'open', human_call: 758000, commit_amount: 650000, wow_delta: 48000 },
      { panel_section: 'overall_benchmark', fiscal_period: 'All Completed', cycle_label: 'Benchmark', cycle_status: 'ok', human_mape_pct: 7.1, human_bias_pct: 2.9, model_mape_pct: 79.5, commit_hit_rate_pct: 100 },
    ],
  };

  const ctrl = renderForecastSurface(doc, host, fc, { openLink: u => openedUrls.push(u) });

  // 1. Unified One Scale card renders Quota ($750K) and higher Model P50 ($975.7K) cleanly on one linear scale
  const cardPlot = host.querySelector('.cap-card.is-home .bench .plot');
  assert(cardPlot, 'Unified One Scale card must render on home');
  assert(parseFloat(cardPlot.style.getPropertyValue('--q')) < parseFloat(cardPlot.style.getPropertyValue('--ml')), 'Quota ($750K) must sit left of higher Model P50 ($975.7K)');
  assert.equal(host.querySelector('.cap-cell[data-cap="model"] .cap-v').textContent, '$975.7K');

  // 2. Stacked Soft Backplate avatars render 5 real rows + "+4" overflow when total_nodes=9
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av').length, 5);
  assert.equal(host.querySelector('.progress .av-more')?.textContent, '+4');

  // 3. Home omits legacy command strip and Options stays minimal (no Views dump)
  assert.equal(host.querySelector('.cmd-strip'), null, 'Legacy command strip must stay off home');
  host.querySelector('[data-go="options"]').click();
  assert.equal(host.querySelector('[data-go="odds"]'), null);
  assert.equal(host.querySelector('[data-go="call_ledger"]'), null);

  // 5. Bridge via Model forecast shows movement window subtitle & New + Pulled in + Won summary
  host.querySelector('[data-go="home"]').click();
  host.querySelector('.cap-cell[data-go="model"]').click();
  host.querySelector('[data-go="bridge"]').click();
  assert(host.textContent.includes('Since locked cycle 2026-W46'));
  assert(host.textContent.includes('New $358K') && host.textContent.includes('Pulled in $94K') && host.textContent.includes('Won $156K'));

  // 6. Agenda Queue supports Priority toggle with #1 rank badge & focus text
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="roll"]').click();
  assert(host.textContent.includes('$217.7K below Model P50'));
  host.querySelector('[data-go="rsort1"]').click();
  assert.equal(host.querySelector('.pri-badge')?.textContent, '#1');

  // 7. Deal detail via Roll-up docket shows inspection_question, recommended_action, and live Open in HubSpot link
  host.querySelector('[data-go="odds"]').click();
  host.querySelector('[data-go="deal_detail:d_apex"]').click();
  assert(host.textContent.includes('What backup path covers this deal if legal slips?'));
  assert(host.textContent.includes('Assign exec sponsor by Friday.'));
  const hsBtn = host.querySelector('[data-go^="open_url:"]');
  assert(hsBtn && hsBtn.textContent.includes('Open in HubSpot'));
  hsBtn.click();
  assert.deepEqual(openedUrls, ['https://app.hubspot.com/contacts/12345/record/0-3/990006']);

  // 8. decisions_and_accuracy view renders all 3 decisions + weekly stability + Human vs Model MAPE benchmark
  ctrl.setView('decisions_and_accuracy');
  assert.equal(host.querySelector('h2').textContent, 'Call ledger & accuracy');
  assert(host.textContent.includes('Haircut East -$8K on legal timing.'));
  assert(host.textContent.includes('Lock executive sponsor ROI review.'));
  assert(host.textContent.includes('Due Nov 25'));
  assert(host.textContent.includes('Wk 2 · Nov 11') && host.textContent.includes('+$48K WoW'));
  assert(host.textContent.includes('Human MAPE 7.1%') && host.textContent.includes('Model MAPE 79.5%'));

  // 9. Focus guard: zero programmatic .focus() calls occurred while userActivation.isActive === false
  assert.equal(focusCalls, 0, 'Synthetic navigation must not call .focus() when userActivation.isActive is false');
  ctrl.destroy();

  // 11. Org-scoped Viewer RBAC gate: ZERO Lock / Edit / Nudge / Setup controls
  const vPayload = structuredClone(fc);
  vPayload.package.role = 'viewer';
  vPayload.diagnostics.can_write = false;
  vPayload.diagnostics.can_submit = false;
  vPayload.diagnostics.can_nudge = false;
  const vCtrl = renderForecastSurface(doc, host, vPayload);
  assert(!host.querySelector('[data-go="lock"]'), 'Org Viewer must never see Lock button');
  assert(!host.querySelector('[data-go^="edit:"]'), 'Org Viewer must never see Edit CTA');
  assert(!host.querySelector('[data-go="nudge"]'), 'Org Viewer must never see Nudge button');
  assert(host.querySelector('[data-go="roll"]'), 'Org Viewer gets read-only roll-up CTA');
  host.querySelector('[data-go="options"]').click();
  assert(!host.querySelector('[data-go="lock"]') && !host.querySelector('[data-go="setup_team"]') && !host.querySelector('[data-go="thread"]'));
  vCtrl.destroy();
  window.HTMLElement.prototype.focus = origFocus;
});

test('Tracks 2 & 3 Visual Polish: Model cannot_compute, diagnostics, quota_below, no duplicate Stage calibration, Compare hvm variance & accuracy', () => {
  const { doc, host } = makeDom();

  // 1. Model Forecast cannot_compute honesty (never fabricates $0 Forecast)
  const ccMl = makeMlPayload();
  ccMl.status = 'cannot_compute';
  ccMl.headline = 'Cannot compute ML forecast: 2 closed deals found (5 required).';
  ccMl.datasets.call_brief.rows = [{ fiscal_period: 'FY27 Q4', closed_won_qtd: 0, model_open_pipeline: 120000, model_p10: null, model_p50: null, model_p90: null }];
  ccMl.datasets.ml_deal_predictions.rows = [];
  ccMl.diagnostics = { ...(ccMl.diagnostics || {}), ml_status: 'cannot_compute', historical_closed_deals: 2 };
  const ccCtrl = renderForecastSurface(doc, host, ccMl);
  assert.equal(host.querySelector('h2').textContent, 'Insufficient closed-deal history');
  assert(host.textContent.includes('2 of 5'));
  assert(!host.querySelector('.hero .read'), 'cannot_compute must not render bogus $0 hero');
  ccCtrl.destroy();

  // 2. Model Forecast: no duplicate Stage calibration in Options, full Model Diagnostics, quota_below clean purple curve, anchored interior quota, calibration_note & history_syncing
  const ml = makeMlPayload();
  ml.datasets.call_brief.rows[0] = {
    ...ml.datasets.call_brief.rows[0],
    quota: 750000, closed_won_qtd: 269000, model_open_pipeline: 1460000,
    model_p10: 687000, model_p50: 975654.93, model_p90: 1249000,
    model_composite_p10: 1230739, model_composite_p50: 1519394, model_composite_p90: 1792739, model_create_and_close_est: 543739,
    model_tier: 'full_stage_slip', brier_score: 0.2387, overall_win_rate_pct: 49.3, overall_model_mape_pct: 79.5,
  };
  ml.datasets.model_comparison = {
    rows: [
      { model_id: 'stage_slip_eb', model_name: 'Empirical Stage + Slip-Age', landing_estimate: 975654.93, vs_primary_delta: 0, calibration_note: 'EB priors (5/5)' },
      { model_id: 'composite_landing', model_name: 'Open Pipe + Create-and-Close', landing_estimate: 1519394.06, vs_primary_delta: 543739.13, calibration_note: 'Avg 1 prior Q × 74/92d remaining.' },
    ],
  };
  ml.datasets.stage_calibration = {
    rows: [{ stage: 'Negotiation', open_deals: 3, open_amount: 455000, avg_win_probability_pct: 61.6, expected_amount: 280369.72, avg_slip_count: 0, median_dwell_days: 12 }],
  };
  ml.datasets.model_backtest = {
    rows: [{ quarter: 'FY27 Q3', checkpoint_day: 18, actual_bookings: 1180000, predicted_p50: 2117750, error_pct: 79.5, in_band: 'no' }],
  };
  ml.scenarios = [
    { id: 'base', title: 'Base Case', description: 'Baseline.' },
    { id: 'conservative', title: 'Conservative (-15% slip)', description: 'Extra slippage.' },
    { id: 'upside', title: 'Upside (+10% win rate)', description: 'Higher conversion.' },
  ];
  ml.diagnostics = {
    ...(ml.diagnostics || {}),
    history_syncing: true,
    range_distribution: {
    range_shape: 'diversified',
    visual: {
      baseline: {
        kind: 'continuous', scenario: 'Forecast', deals: '11 deals', wins: '10 deals',
        short: { won: '$269K', expected: '$1.52M', open: '$707K', new: '$544K', left: '$1.25M', p10: '$1.23M', p90: '$1.79M', pipe: '$1.46M' },
        display: { won: '$269,000', expected: '$1,519,394', open: '$706,655', new: '$543,739', left: '$1,250,394', p10: '$1,230,739', p90: '$1,792,739', pipe: '$1,460,000' },
        gauge: { positions: { won: 0.147, mean: 0.832, p10: 0.674, p90: 0.982, quota: 0.411 }, quota: '$750K', quota_long: '$750,000', gap: '$769K', gap_above: false, hit: '100%' },
        chart: { p10: 0.18, mean: 0.49, p90: 0.78, quota: null, quota_below: true, quota_above: false },
        slices: Array.from({ length: 8 }, (_, i) => ({ x: (i + 0.5) / 8, a: i / 8, b: (i + 1) / 8, h: 0.5, label: 'slice', threshold: '$1.2M', compact: '$1.2M', chance: '12%', odds: '80%', outcome: '' })),
      },
    },
    },
  };
  const mlCtrl = renderForecastSurface(doc, host, ml, { refreshPackage: async () => ml });
  assert(host.querySelector('.ms .plan.is-anchored'), 'Interior quota ($750K @ 41%) must be anchored to quota tick, not stranded at right: 0');
  assert(host.textContent.includes('Deal history is backfilling'));

  // Range with quota_below: true preserves purple curve (no green wash clipPath) and accurate copy
  host.querySelector('.ms [data-go="range"]').click();
  assert(host.textContent.includes('All outcomes exceed $750K quota.'));
  assert(host.textContent.includes('← $750K quota below range'));
  assert(!host.querySelector('clipPath[id$="qt"]'), 'quota_below must not paint green wash over 100% of curve');

  // New deals surfaces calibration_note
  host.querySelector('.mlbr [data-go="new_deals"]').click();
  assert(host.textContent.includes('Avg 1 prior Q × 74/92d remaining.'));

  // Options stays minimal (no Views section); Diagnostics lives on Model Forecast footer
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="options"]').click();
  assert.equal(host.querySelectorAll('.option[data-go="stages"]').length, 0, 'Minimal v1 Options menu omits Views links');

  // Model diagnostics shows Tier, Brier, Model comparison, Open -> Expected, and Trailing backtest
  host.querySelector('[data-go="back"]').click();
  host.querySelector('[data-go="stages"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Model diagnostics');
  assert(host.textContent.includes('Full stage + slip') && host.textContent.includes('0.239') && host.textContent.includes('Empirical Stage + Slip-Age'));
  assert(host.textContent.includes('$455K → $280.4K') && host.textContent.includes('12d dwell') && host.textContent.includes('Trailing backtest'));

  // Inline Forecast basis popover exposes Conservative & Upside server scenarios
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-ml-scen]').click();
  assert(host.textContent.includes('Conservative (-15% slip)') && host.textContent.includes('Upside (+10% win rate)'));
  mlCtrl.destroy();

  // 3. Unified Sales Forecast: Compare human_vs_model variance, embedded Model lens ($1.46M), Accuracy ledger & Sales Forecast breadcrumb
  const sf = {
    schema_version: 2,
    package: { name: 'sales_forecast', title: 'Sales Forecast', version: 'v1', citation: 'sales_forecast@v1', role: 'owner', preview: false },
    extends: 'sales_forecast@v1',
    views: [
      { id: 'forecast_command_center', title: 'Command Center', mode: 'blocks', blocks: [] },
      { id: 'model_forecast', title: 'Model Forecast', mode: 'blocks', blocks: [] },
      { id: 'decisions_and_accuracy', title: 'Decisions & Accuracy', mode: 'blocks', blocks: [] },
    ],
    datasets: {
      call_brief: {
        rows: [{
          fiscal_period: 'FY27 Q4', cycle_key: '2026-W47', cycle_week_index: 3, cycle_status: 'open',
          actor_scope_tier: 'org', actor_node_key: 'all_sales', closed_won_qtd: 269000, quota: 750000,
          human_call: 758000, human_commit: 650000, human_best_case: 925000, model_p50: 975654.93,
          model_p10: 687000, model_p90: 1249000, model_open_pipeline: 1460000, open_deal_count: 11, wow_call_delta: 48000,
          submitted_nodes: 2, total_nodes: 2, overdue_nodes: 0, stale_nodes: 0,
        }],
      },
      agenda_queue: {
        rows: [
          { node_key: 'all_sales', parent_node_key: null, node_type: 'rollup', layer_depth: 0, dfs_order: 0, display_name: 'CRO Rollup', layer_label: 'Executive', quota: 750000, closed_won_qtd: 269000, commit_amount: 650000, most_likely_amount: 758000, best_case_amount: 925000, human_call: 758000, model_p50: 975654.93, wow_delta: 48000, manager_override_delta: -8000, children_rollup_most_likely: 766000, children_rollup_commit: 658000, children_rollup_best_case: 933000, submission_status: 'submitted_on_time', has_submission: true },
          { node_key: 'east', parent_node_key: 'all_sales', node_type: 'rollup', layer_depth: 1, dfs_order: 1, display_name: 'East Region', layer_label: 'Manager', owner_email: 'east@acme.com', quota: 380000, closed_won_qtd: 149000, commit_amount: 326000, most_likely_amount: 384000, best_case_amount: 470000, human_call: 384000, model_p50: 543735, wow_delta: 29000, manager_override_delta: -8000, children_rollup_most_likely: 392000, submission_status: 'submitted_late', has_submission: true },
        ],
      },
      ml_deal_predictions: {
        rows: [{ hubspot_id: '990006', dealname: 'Beacon Financial — Platform', owner_name: 'East Region', owner_email: 'east@acme.com', dealstage: 'Negotiation', amount: 175000, close_date: '2026-12-28', win_probability_pct: 61.6, expected_value: 107834, risk_flag: 'on_track' }],
      },
    },
    diagnostics: {
      overall_mape_pct: 1.0, overall_bias_pct: 1.0, commit_hit_rate_pct: 100, completed_checkpoints: 1,
      human_vs_model: [
        { node_key: 'east', display_name: 'East Region', layer_label: 'Manager', human_call: 384000, model_p50: 543735, variance_dollars: -159735, variance_pct: -29.4, flag: 'sandbag_gap' },
        { node_key: 'west', display_name: 'West Region', layer_label: 'Manager', human_call: 420000, model_p50: 320000, variance_dollars: 100000, variance_pct: 13, flag: 'optimistic_gap' },
      ],
      forecast_accuracy_rows: [{ fiscal_period: 'FY27 Q3', cycle_week_index: 11, node_key: 'all_sales', display_name: 'CRO Rollup', submitted_call: 1185000, actual_closed_won: 1180000, abs_error_pct: 1.0, signed_bias_pct: 1.0, commit_hit: 'yes', override_value_add_pct: 0.4 }],
    },
  };
  const sfCtrl = renderForecastSurface(doc, host, sf);

  // Roll-up has "← Sales Forecast" breadcrumb & preserves "Submitted late"
  host.querySelector('[data-go="roll"]').click();
  assert.equal(host.querySelector('.mast .back').textContent, 'Sales Forecast');
  assert(host.textContent.includes('Submitted late · \u2212$8K judgment'));

  // Compare shows human_vs_model sandbag_gap (.watch) & optimistic_gap (.bad) in aligned diag-grid with 1dp %
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="compare"]').click();
  assert(host.textContent.includes('Human vs Model variance') && host.textContent.includes('sandbag gap') && host.textContent.includes('optimistic gap'));
  assert(host.querySelector('.list .row.diag-grid .value.bad')?.textContent.includes('+$100K'));
  assert(host.textContent.includes('+13.0%') && host.textContent.includes('\u221229.4%'));
  assert.equal(host.querySelectorAll('.water .bridge.has-delta').length, host.querySelectorAll('.water .bridge').length);

  // Clicking Model cell inside the One Scale card opens Model Forecast lens with $1.46M open pipeline
  host.querySelector('[data-go="home"]').click();
  host.querySelector('.cap-cell[data-go="model"]').click();
  assert(host.textContent.includes('$1.46M') && !host.textContent.includes('$0 open pipeline'));

  // Accuracy screen via Decisions & Accuracy renders column headers, 1.0%, Hit badge
  sfCtrl.setView('decisions_and_accuracy');
  host.querySelector('[data-go="accuracy"]').click();
  assert(host.textContent.includes('Call / Actual') && host.textContent.includes('1.0%') && host.textContent.includes('Hit'));
  sfCtrl.destroy();
});

test('v1.1.1: Modern avatars, Name/Segment split typography, Team toolbar & read-only /demo roster preview', async () => {
  const mkNodes = () => ([
    { node_key: 'cro', parent_node_key: null, layer_depth: 0, dfs_order: 0, node_type: 'rollup', display_name: 'Dana Voss · CRO', layer_label: 'CRO', owner_email: 'cro@acme.io', closed_won_qtd: 1850000, most_likely_amount: 4720000, commit_amount: 4100000, best_case_amount: 5200000, model_p50: 4510000, quota: 5000000, manager_override_delta: -72000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_most_likely: 4792000, children_submitted_count: 2, children_total_count: 2 },
    { node_key: 'vp_comm', parent_node_key: 'cro', layer_depth: 1, dfs_order: 1, node_type: 'rollup', display_name: 'Ellis Park · Commercial & Strategic', layer_label: 'VP', owner_email: 'vp-comm@acme.io', closed_won_qtd: 0, most_likely_amount: 123000, commit_amount: 100000, best_case_amount: 160000, model_p50: 124000, quota: 250000, manager_override_delta: -6000, submission_status: 'overdue', has_submission: false, children_rollup_most_likely: 129000, children_submitted_count: 0, children_total_count: 1 },
    { node_key: 'vp_west', parent_node_key: 'cro', layer_depth: 1, dfs_order: 2, node_type: 'rollup', display_name: 'Leila Okonkwo · Enterprise West', layer_label: 'VP', owner_email: 'vp-west@acme.io', closed_won_qtd: 876200, most_likely_amount: 2410000, commit_amount: 2100000, best_case_amount: 2650000, model_p50: 2210000, quota: 2400000, manager_override_delta: -49000, submission_status: 'stale_rollup', has_submission: true, children_rollup_most_likely: 2459000, children_submitted_count: 1, children_total_count: 1 },
  ]);
  const basePayload = (extra = {}) => ({
    package: { name: 'sales_forecast', version: 'v1', role: 'owner' },
    views: [{ id: 'forecast_command_center', mode: 'native' }],
    outputs: [
      { id: 'call_brief', rows: [{ fiscal_period: 'FY27 Q4', cycle_label: 'Wk 3', submitted_nodes: 2, total_nodes: 3, overdue_nodes: 1, stale_nodes: 1, actor_scope_tier: 'org', actor_node_key: 'cro' }] },
      { id: 'agenda_queue', rows: mkNodes() },
    ],
    diagnostics: { can_write: true, can_submit: true, can_nudge: true },
    ...extra,
  });

  // 1) Owner: Team button sits next to Goals; Roll-up splits bold Name from muted Segment + modern squircle avatar with status dot
  const { window, doc, host } = makeDom();
  const calls = [];
  let goalsOpened = 0;
  const ctrl = renderForecastSurface(doc, host, basePayload(), {
    openGoals: () => { goalsOpened += 1; },
    callServerTool: async req => { calls.push(req); return { isError: false, content: [{ type: 'text', text: '{"ok":true}' }] }; },
  });
  assert.equal(ctrl.canTeam(), true);
  assert.equal(host.querySelector('.mast .team-toolbar-button'), null, 'Team must stay in the More menu rather than cluttering the Home masthead');
  assert.equal(host.querySelector('.mast .goals-toolbar-button'), null, 'Goals must stay in the More menu rather than cluttering the Home masthead');
  // Verify Forecast range hover displays Option A % of quota band + dollar spread
  host.querySelector('.interval').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast range');
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.10M–$5.20M');
  assert.equal(host.querySelector('.cap-del').textContent, '82%–104% of quota · $1.10M spread');
  assert.ok(host.querySelector('.interval').getAttribute('aria-label').includes('82% to 104% of quota, $1.10M spread'));
  host.querySelector('.cap-card').dispatchEvent(new window.Event('pointerleave', { bubbles: true }));

  // Open Roll-up and verify modern avatars + Name / Segment separation
  host.querySelector('[data-go="roll"]').click();
  const rows = [...host.querySelectorAll('.rows .roll.row')];
  assert.equal(rows.length, 3);
  assert.equal(rows[0].querySelector('.who-txt b').textContent, 'Dana Voss');
  assert.equal(rows[0].querySelector('.who-role').textContent, 'CRO');
  assert.equal(rows[0].querySelector('.fo-av-t').textContent, 'DV');
  assert.ok(rows[0].querySelector('.fo-av-dot.is-ok'));
  assert.equal(rows[1].querySelector('.who-txt b').textContent, 'Ellis Park');
  assert.equal(rows[1].querySelector('.who-role').textContent, 'Commercial & Strategic');
  assert.equal(rows[1].querySelector('.fo-av-t').textContent, 'EP');
  assert.ok(rows[1].querySelector('.fo-av-dot.is-bad'));
  assert.equal(rows[2].querySelector('.who-txt b').textContent, 'Leila Okonkwo');
  assert.equal(rows[2].querySelector('.who-role').textContent, 'Enterprise West');
  assert.ok(rows[2].querySelector('.fo-av-dot.is-warn'));

  // Open Team editor via openTeam() controller hook, edit separate Name + Segment inputs, and verify rejoined display_name on save
  assert.equal(ctrl.openTeam(), true);
  assert.equal(host.querySelector('h2').textContent, 'Your forecast team');
  assert.equal(host.querySelector('input[name="sn:vp_comm"]').value, 'Ellis Park');
  assert.equal(host.querySelector('input[name="ss:vp_comm"]').value, 'Commercial & Strategic');
  const segInp = host.querySelector('input[name="ss:vp_comm"]');
  segInp.value = 'Mid-Market';
  segInp.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const cfg = calls.find(c => c.arguments.action === 'configure');
  const vpComm = cfg.arguments.payload.nodes.find(n => n.node_key === 'vp_comm');
  assert.equal(vpComm.display_name, 'Ellis Park · Mid-Market');
  const croN = cfg.arguments.payload.nodes.find(n => n.node_key === 'cro');
  assert.equal(croN.display_name, 'Dana Voss', 'Segment identical to layer_label (CRO) must not duplicate');
  ctrl.destroy();

  // 2) Public /demo: Team button opens read-only Team roster with avatars & blocks writes
  const dDom = makeDom();
  const dCalls = [];
  const dCtrl = renderForecastSurface(dDom.doc, dDom.host, basePayload({
    package: { name: 'human_forecast', version: 'v1', role: 'viewer' },
    demo_public: true,
    diagnostics: { can_write: false },
  }), {
    openGoals: () => { goalsOpened += 1; },
    callServerTool: async req => { dCalls.push(req); return { isError: false, content: [{ type: 'text', text: '{}' }] }; },
  });
  assert.equal(dCtrl.canTeam(), true);
  assert.equal(dDom.host.querySelector('.mast .team-toolbar-button'), null);
  dDom.host.querySelector('[data-go="options"]').click();
  dDom.host.querySelector('[data-go="setup_team"]').click();
  assert.equal(dDom.host.querySelector('h2').textContent, 'Team roster');
  assert.ok(dDom.host.textContent.includes('Read-only demo roster'));
  assert.equal(dDom.host.querySelectorAll('.roster-row .fo-av').length, 3);
  assert.equal(dDom.host.querySelector('input[name="sn:vp_comm"]'), null, 'Demo roster must never render edit inputs');
  dDom.host.querySelector('[data-go="goals"]').click();
  assert.equal(goalsOpened, 1);
  assert.equal(dCalls.length, 0);
  dCtrl.destroy();

  // 3) Restricted non-owner Viewer (non-demo): Team button strictly absent and openTeam() returns false
  const vDom = makeDom();
  const vCtrl = renderForecastSurface(vDom.doc, vDom.host, basePayload({
    package: { name: 'human_forecast', version: 'v1', role: 'viewer' },
    demo_public: false,
    diagnostics: { can_write: false },
  }));
  assert.equal(vCtrl.canTeam(), false);
  assert.equal(vCtrl.openTeam(), false);
  assert.equal(vDom.host.querySelector('.team-toolbar-button'), null);
  vCtrl.destroy();

  // 4) Forecast range hover without quota falls back cleanly to dollar spread + % of forecast
  const nqDom = makeDom();
  const nqNodes = mkNodes(); nqNodes[0].quota = 0;
  const nqCtrl = renderForecastSurface(nqDom.doc, nqDom.host, basePayload({
    outputs: [
      { id: 'call_brief', rows: [{ fiscal_period: 'FY27 Q4', cycle_label: 'Wk 3', submitted_nodes: 2, total_nodes: 3, overdue_nodes: 1, stale_nodes: 1, actor_scope_tier: 'org', actor_node_key: 'cro' }] },
      { id: 'agenda_queue', rows: nqNodes },
    ],
  }));
  nqDom.host.querySelector('.interval').dispatchEvent(new nqDom.window.Event('pointerover', { bubbles: true }));
  assert.equal(nqDom.host.querySelector('.cap-del').textContent, '$1.10M spread · 23% of forecast');
  nqCtrl.destroy();
});

test('v1.1.3: Calibrated Capsule + Live Scrub, Soft Backplate Seals, Schedule cards & configurable category_labels', async () => {
  const mkPayload = (categoryLabels) => ({
    package: { name: 'sales_forecast', version: 'v1', role: 'owner' },
    views: [{ id: 'forecast_command_center', mode: 'native' }],
    outputs: [
      {
        id: 'call_brief',
        rows: [{
          fiscal_period: 'FY27 Q4', cycle_label: 'Week 3', cycle_week_index: 3, final_due_at: '2026-12-10T15:00:00Z',
          submitted_nodes: 2, total_nodes: 3, overdue_nodes: 1, stale_nodes: 0,
          actor_scope_tier: 'org', actor_node_key: 'cro',
        }],
      },
      {
        id: 'agenda_queue',
        rows: [
          { node_key: 'cro', parent_node_key: null, layer_depth: 0, dfs_order: 0, node_type: 'rollup', display_name: 'Dana Voss · CRO', layer_label: 'CRO', owner_email: 'cro@acme.io', closed_won_qtd: 1850000, commit_amount: 4200000, most_likely_amount: 4720000, best_case_amount: 5300000, model_p50: 4510000, model_p10: 4150000, model_p90: 4880000, quota: 5000000, manager_override_delta: -72000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_commit: 4200000, children_rollup_most_likely: 4792000, children_rollup_best_case: 5300000, children_submitted_count: 2, children_total_count: 2 },
          { node_key: 'vp_west', parent_node_key: 'cro', layer_depth: 1, dfs_order: 1, node_type: 'rollup', display_name: 'Leila Okonkwo · Enterprise West', layer_label: 'VP', owner_email: 'vp-west@acme.io', closed_won_qtd: 876000, commit_amount: 2120000, most_likely_amount: 2410000, best_case_amount: 2680000, model_p50: 2210000, model_p10: 1980000, model_p90: 2520000, quota: 2400000, manager_override_delta: -49000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_commit: 2120000, children_rollup_most_likely: 2459000, children_rollup_best_case: 2680000, children_submitted_count: 1, children_total_count: 1 },
          { node_key: 'rep_1', parent_node_key: 'vp_west', layer_depth: 2, dfs_order: 2, node_type: 'rep', display_name: 'Jordan Patel · Enterprise West', layer_label: 'AE', owner_email: 'jp@acme.io', closed_won_qtd: 381000, commit_amount: 1000000, most_likely_amount: 1180000, best_case_amount: 1270000, model_p50: 1030000, quota: 1150000, submission_status: 'overdue', has_submission: false },
        ],
      },
    ],
    diagnostics: {
      can_write: true, can_submit: true, can_nudge: true,
      ...(categoryLabels ? { category_labels: categoryLabels } : {}),
      schedule_layers: [
        { layer_depth: 2, layer_label: 'AE', weekday_label: 'Tue', time_label: '5 PM CT', status_summary: '0 of 1 submitted' },
        { layer_depth: 1, layer_label: 'VP', weekday_label: 'Wed', time_label: '12 PM CT', status_summary: '1 of 1 submitted' },
        { layer_depth: 0, layer_label: 'CRO', weekday_label: 'Thu', time_label: '9 AM CT', status_summary: 'Final call' },
      ],
      program_setup: {
        title: 'Sales Forecast',
        cadence: 'weekly',
        timezone: 'America/Chicago',
        final_due_weekday: 3,
        final_due_time_local: '09:00',
        ...(categoryLabels ? { category_labels: categoryLabels } : {}),
      },
    },
  });

  // 1) Default labels = Worst Case / Most Likely / Best Case + Home stacked avatars + Detail Calibrated Capsule + Live Scrub Edit + Seal + Schedule
  const { window, doc, host } = makeDom();
  const calls = [];
  const ctrl = renderForecastSurface(doc, host, mkPayload(null), {
    callServerTool: async req => { calls.push(req); return { isError: false, content: [{ type: 'text', text: '{"ok":true}' }] }; },
  });

  // Home stacked Soft Backplate avatars + default labels (Worst Case / Most Likely / Best Case) on Detail bench card
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av').length, 3);
  assert.equal(host.querySelectorAll('.progress .av-stack .fo-av.is-overdue').length, 1);

  // Person Detail: 40px Soft Backplate avatar + Two-Lane Bench Card + 4-col micro-ledger
  host.querySelector('[data-go="roll"]').click();
  host.querySelector('[data-go="detail:vp_west"]').click();
  assert.ok(host.querySelector('.av-title .fo-av--lg'));
  assert.ok(host.querySelector('.bp-box .cap-card .bench .plot .call-mark .dot'));
  assert.ok(host.querySelector('.bench .model-mark .diamond'));
  assert.ok(host.querySelector('.bench .target .plumb'));
  assert.ok(host.querySelector('.bench .end-lo') && host.querySelector('.bench .end-hi'));
  assert.equal(host.querySelectorAll('.cap-ledger .cap-cell').length, 4);
  assert(host.querySelector('.bench .end-lo').getAttribute('aria-label').includes('Worst Case'));
  assert(host.querySelector('.bench .end-hi').getAttribute('aria-label').includes('Best Case'));

  // Edit call: Live Direct-Drag / Keyboard Scrub updates Forecast input, bench & live judgment in place
  host.querySelector('[data-go="edit:vp_west"]').click();
  assert.ok(host.querySelector('.av-title .fo-av--lg'));
  const scrub = host.querySelector('.scrub[role="slider"]');
  assert.ok(scrub && !scrub.hidden);
  const kEv = (key, o = {}) => Object.assign(new window.Event('keydown', { bubbles: true }), { key, ...o });
  for (let i = 0; i < 9; i++) scrub.dispatchEvent(kEv('PageUp'));
  assert.equal(host.querySelector('input[name="n1"]').value, '2500');
  assert.equal(host.querySelector('#fo-fc-judg').textContent, '+$41K');

  // Save shows Signature Emerald Soft Backplate Seal + Receipt Card
  host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.ok(host.querySelector('.bp-seal:not(.is-lock)'));
  assert.ok(host.querySelector('.bp-box.is-won .rcpt'));
  assert(host.querySelector('.rcpt').textContent.includes('Worst Case / Most Likely / Best Case'));

  // Schedule renders neutral Soft Backplate layer cards with clickable mini avatars
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="schedule"]').click();
  assert.equal(host.querySelectorAll('.sched-cards .sched-card').length, 3);
  assert(host.querySelectorAll('.sched-card .sched-av-btn .fo-av--sm').length >= 3);

  // Setup Schedule lets owners choose category_labels preset and sends it to manage_forecast(configure)
  host.querySelector('[data-go="setup_schedule"]').click();
  const lblSel = host.querySelector('select[name="sclb"]');
  assert.ok(lblSel, 'Forecast labels selector must render in setup_schedule');
  assert.equal(lblSel.value, 'Worst Case|Most Likely|Best Case');
  [...lblSel.options].forEach(o => { o.selected = o.value === 'Commit|Most Likely|Best Case'; });
  lblSel.dispatchEvent(new window.Event('change', { bubbles: true }));
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const cfg = calls.find(c => c.arguments.action === 'configure');
  assert.deepEqual(cfg.arguments.payload.category_labels, ['Commit', 'Most Likely', 'Best Case']);

  // Lock via Quarter trajectory -> Recap renders Signature Graphite Lock Soft Backplate Seal
  host.querySelector('[data-go="period_pick"]').click();
  host.querySelector('[data-go="lock"]').click();
  assert(host.textContent.includes('Worst Case'));
  host.querySelector('[data-go="seal"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.ok(host.querySelector('.bp-seal.is-lock'));
  assert.ok(host.querySelector('.rcpt'));
  ctrl.destroy();

  // 2) Custom category_labels = ["Worst Case", "Commit", "Best Case"] propagates everywhere
  const cDom = makeDom();
  const cCtrl = renderForecastSurface(cDom.doc, cDom.host, mkPayload(['Worst Case', 'Commit', 'Best Case']));
  cDom.host.querySelector('[data-go="roll"]').click();
  cDom.host.querySelector('[data-go="detail:vp_west"]').click();
  assert.equal(cDom.host.querySelector('.cap-lbl .metric').textContent, 'Commit');
  assert.equal(cDom.host.querySelector('.cap-lbl .fifty').textContent, '50/50 call');
  assert(cDom.host.querySelector('.bench .end-lo').getAttribute('aria-label').includes('Worst Case'));
  assert(cDom.host.querySelector('.bench .end-hi').getAttribute('aria-label').includes('Best Case'));
  cCtrl.destroy();
});

test('v1.1.4: Option 2 inline tree expand in Team roll-up + Two-Lane Bench Card live hero swap & Soft Backplate mini-tile', () => {
  // Build a 14-node org (>12 triggers Leaders/Overdue/All tabs): Dana -> Ellis (6 reps), Leila (2 reps), Nate (2 reps)
  const nodes = [
    { node_key: 'cro', parent_node_key: null, layer_depth: 0, dfs_order: 0, node_type: 'rollup', display_name: 'Dana Voss · CRO', layer_label: 'CRO', owner_email: 'cro@acme.io', closed_won_qtd: 1860000, commit_amount: 4200000, most_likely_amount: 4720000, best_case_amount: 5300000, model_p50: 4630000, quota: 5000000, manager_override_delta: -72000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_most_likely: 4792000, children_submitted_count: 3, children_total_count: 3 },
    { node_key: 'vp_comm', parent_node_key: 'cro', layer_depth: 1, dfs_order: 1, node_type: 'rollup', display_name: 'Ellis Park · Commercial & Strategic', layer_label: 'VP', owner_email: 'ellis@acme.io', closed_won_qtd: 0, commit_amount: 91000, most_likely_amount: 123000, best_case_amount: 174000, model_p50: 124200, quota: 210000, manager_override_delta: -6000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_most_likely: 129000, children_submitted_count: 6, children_total_count: 6 },
    ...['Harper Ruiz', 'Devon Kim', 'Priya Nair', 'Tobias Ward', 'Sienna Brooks', 'Omar Hassan'].map((nm, i) => ({
      node_key: `c_${i}`, parent_node_key: 'vp_comm', layer_depth: 2, dfs_order: 2 + i, node_type: 'rep', display_name: nm, layer_label: 'AE', owner_email: `c${i}@acme.io`, closed_won_qtd: 0, commit_amount: 15000, most_likely_amount: 21500, best_case_amount: 29000, model_p50: 20700, quota: 35000, submission_status: 'submitted_on_time', has_submission: true,
    })),
    { node_key: 'vp_west', parent_node_key: 'cro', layer_depth: 1, dfs_order: 8, node_type: 'rollup', display_name: 'Leila Okonkwo · Enterprise West', layer_label: 'VP', owner_email: 'leila@acme.io', closed_won_qtd: 889700, commit_amount: 2120000, most_likely_amount: 2410000, best_case_amount: 2680000, model_p50: 2300000, quota: 2560000, manager_override_delta: -49000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_most_likely: 2459000, children_submitted_count: 2, children_total_count: 2 },
    { node_key: 'w_1', parent_node_key: 'vp_west', layer_depth: 2, dfs_order: 9, node_type: 'rep', display_name: 'Maya Chen', layer_label: 'Rep', owner_email: 'maya@acme.io', closed_won_qtd: 495000, commit_amount: 1120000, most_likely_amount: 1200000, best_case_amount: 1410000, model_p50: 1180000, quota: 1200000, submission_status: 'submitted_on_time', has_submission: true },
    { node_key: 'w_2', parent_node_key: 'vp_west', layer_depth: 2, dfs_order: 10, node_type: 'rep', display_name: 'Jordan Patel', layer_label: 'AE', owner_email: 'jordan@acme.io', closed_won_qtd: 394700, commit_amount: 1000000, most_likely_amount: 1179000, best_case_amount: 1270000, model_p50: 1120000, quota: 1200000, submission_status: 'submitted_on_time', has_submission: true },
    { node_key: 'vp_east', parent_node_key: 'cro', layer_depth: 1, dfs_order: 11, node_type: 'rollup', display_name: 'Nate Crowley · Enterprise East', layer_label: 'VP', owner_email: 'nate@acme.io', closed_won_qtd: 974300, commit_amount: 1985000, most_likely_amount: 2260000, best_case_amount: 2530000, model_p50: 2210000, quota: 2350000, manager_override_delta: -82000, submission_status: 'submitted_on_time', has_submission: true, children_rollup_most_likely: 2342000, children_submitted_count: 2, children_total_count: 2 },
    { node_key: 'e_1', parent_node_key: 'vp_east', layer_depth: 2, dfs_order: 12, node_type: 'rep', display_name: 'Claire Lin', layer_label: 'AE', owner_email: 'claire@acme.io', closed_won_qtd: 510000, commit_amount: 1020000, most_likely_amount: 1180000, best_case_amount: 1290000, model_p50: 1130000, quota: 1200000, submission_status: 'submitted_on_time', has_submission: true },
    { node_key: 'e_2', parent_node_key: 'vp_east', layer_depth: 2, dfs_order: 13, node_type: 'rep', display_name: 'Marcus Bell', layer_label: 'AE', owner_email: 'marcus@acme.io', closed_won_qtd: 464300, commit_amount: 965000, most_likely_amount: 1162000, best_case_amount: 1240000, model_p50: 1080000, quota: 1150000, submission_status: 'submitted_on_time', has_submission: true },
  ];
  const payload = {
    package: { name: 'sales_forecast', version: 'v1', role: 'owner' },
    views: [{ id: 'forecast_command_center', mode: 'native' }],
    outputs: [
      { id: 'call_brief', rows: [{ fiscal_period: 'FY27 Q4', cycle_label: 'Week 7', cycle_week_index: 7, submitted_nodes: 14, total_nodes: 14, overdue_nodes: 0, stale_nodes: 0, actor_scope_tier: 'org', actor_node_key: 'cro' }] },
      { id: 'agenda_queue', rows: nodes },
    ],
    diagnostics: { can_write: true, can_submit: true, can_nudge: true },
  };
  const { window, doc, host } = makeDom();
  const ctrl = renderForecastSurface(doc, host, payload);

  // 1) Option 2 inline tree expand: Leaders tab shows 4 leaders, NO caret on Dana (her VPs are already visible), carets + counts on Ellis (6), Leila (2), Nate (2)
  host.querySelector('[data-go="roll"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row').length, 4);
  assert.equal(host.querySelector('[data-go="rtog:cro"]'), null, 'Dana Voss must not duplicate already-visible VP rows');
  assert.ok(host.querySelector('[data-go="rtog:vp_comm"]'), 'Ellis Park must expose inline expand caret');
  assert.equal(host.querySelector('[data-go="detail:vp_comm"] .rcnt').textContent, '6');

  // Expand Ellis Park inline -> 4 + 6 = 10 rows with 6 .is-child rows right below Ellis
  host.querySelector('[data-go="rtog:vp_comm"]').click();
  const expRows = [...host.querySelectorAll('.rows .roll.row')];
  assert.equal(expRows.length, 10);
  assert.equal(host.querySelectorAll('.rows .roll.row.is-child').length, 6);
  assert.ok(host.querySelector('[data-go="detail:vp_comm"].is-open'));
  assert.equal(expRows[2].querySelector('.who-txt b').textContent, 'Harper Ruiz');

  // Click into Harper Ruiz detail, then Back -> Ellis stays expanded!
  expRows[2].click();
  assert.equal(host.querySelector('h2').textContent, 'Harper Ruiz');
  // Rep detail Col 3 is Quota (data-cap="quota") and focuses live hero swap
  const qCell = host.querySelector('.cap-cell[data-cap="quota"]');
  assert.ok(qCell);
  qCell.dispatchEvent(new window.Event('focusin', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Quota target');
  assert.equal(host.querySelector('.fifty').hidden, true);
  assert.equal(host.querySelector('.cap-sep').hidden, true);
  assert.equal(host.querySelector('.cap-hero').textContent, '$35K');
  assert.ok(qCell.classList.contains('is-on'));
  assert.ok(host.querySelector('.target.lit'));
  qCell.dispatchEvent(new window.Event('focusout', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast');
  assert.equal(host.querySelector('.fifty').hidden, false);
  assert.equal(host.querySelector('.cap-sep').hidden, false);

  host.querySelector('[data-go="back"]').click();
  assert.equal(host.querySelectorAll('.rows .roll.row.is-child').length, 6, 'Back returns with Ellis still expanded');

  // 2) One Scale three-lane visualization on Ellis Park: Won ($0 empty lane), Forecast (58.6%), Model P50 (59.1%)
  host.querySelector('[data-go="detail:vp_comm"]').click();
  const card = host.querySelector('.cap-card.has-dim');
  assert.ok(card, 'Spotlight-dim cap-card must mount');
  assert.ok(card.querySelector('.bench .earned .won-solid'), 'Closed won lane must render');
  assert.ok(card.querySelector('.bench .plot').classList.contains('empty'), 'Zero Won sets .plot.empty so zero green bar renders');
  assert.equal(card.querySelector('.won-pc').textContent, '0%');
  assert.equal(card.querySelector('.call-pc').textContent, '58.6%', 'Tenths precision distinguishes Forecast vs Model when rounded % ties');
  assert.equal(card.querySelector('.model-pc').textContent, '59.1%');
  assert.equal(card.querySelector('.reading .still').textContent, '$123K');
  assert.equal(card.querySelector('.reading .still-copy').textContent, 'to reach forecast');
  assert.ok(card.querySelector('.bench .call-mark .dot'), 'Forecast ink circular marker must render on middle lane');
  assert.ok(card.querySelector('.bench .model-mark .diamond'), 'Model P50 indigo diamond must render on bottom lane');
  assert.equal(card.querySelector('.cap-svg'), null, 'Stretched SVG capsule must be retired');

  // Hover/focus Model diamond -> swaps Hero to Model P50 ($124.2K) & lights up Model Soft Backplate mini-tile + model %
  const mdHit = card.querySelector('.model-mark[data-cap="model"]');
  mdHit.dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(card.getAttribute('data-hi'), 'model');
  assert.equal(card.querySelector('.cap-lbl .metric').textContent, 'Model P50');
  assert.equal(card.querySelector('.cap-hero').textContent, '$124.2K');
  assert.ok(card.querySelector('.cap-cell[data-cap="model"].is-on'));
  assert.ok(card.querySelector('.model-pc.lit'));

  // Hover Team sum ledger cell -> swaps Hero to Team sum ($129K) & spotlights forecast range
  const tmCell = card.querySelector('.cap-cell[data-cap="team"]');
  tmCell.dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(card.getAttribute('data-hi'), 'team');
  assert.equal(card.querySelector('.cap-lbl .metric').textContent, 'Team sum');
  assert.equal(card.querySelector('.cap-hero').textContent, '$129K');
  assert.ok(tmCell.classList.contains('is-on'));
  assert.ok(card.querySelector('.interval.lit'));

  // Escape clears spotlight without leaving Person Detail
  const kEv = (key, o = {}) => Object.assign(new window.Event('keydown', { bubbles: true }), { key, ...o });
  doc.dispatchEvent(kEv('Escape'));
  assert.equal(card.getAttribute('data-hi'), null);
  assert.equal(card.querySelector('.cap-lbl .metric').textContent, 'Forecast');
  assert.equal(card.querySelector('.cap-hero').textContent, '$123K');
  assert.equal(card.querySelectorAll('.cap-cell.is-on').length, 0);

  // 3) Verify Leila, Dana, and Maya (exact quota tie) stress-test fixtures on One Scale (0..120% quota)
  host.querySelector('[data-go="back"]').click();
  host.querySelector('[data-go="detail:vp_west"]').click(); // Leila
  assert.equal(host.querySelector('.cap-hero').textContent, '$2.41M');
  assert.equal(host.querySelector('.cap-del').textContent, '94% of quota');
  assert.ok(host.querySelector('.cap-del').classList.contains('watch'), 'Sub-100% attainment must use amber watch tone');
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '\u2212$150K vs quota');
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '94% of quota');
  assert.equal(host.querySelector('.won-pc').textContent, '35%');
  assert.equal(host.querySelector('.call-pc').textContent, '94%');
  assert.equal(host.querySelector('.model-pc').textContent, '90%');
  assert.equal(host.querySelector('.reading .still').textContent, '$1.52M');
  assert.equal(host.querySelector('.reading .still-copy').textContent, 'to reach forecast');
  assert.equal(host.querySelector('.cap-cell[data-cap="model"] .cap-v').textContent, '$2.30M');
  assert.equal(host.querySelector('.cap-cell[data-cap="team"] .cap-v').textContent, '$2.46M');
  assert.equal(host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '\u2212$49K');
  assert.equal(host.querySelector('.quota-label .value').textContent, '$2.56M');
  // One Scale common linear domain [0, 1.2 * $2.56M = $3.072M]
  const lPlot = host.querySelector('.bench .plot'), lMax = 2560000 * 1.2;
  assert.equal(lPlot.style.getPropertyValue('--earned'), `${(889700 * 100) / lMax}%`);
  assert.equal(lPlot.style.getPropertyValue('--lo'), `${(2120000 * 100) / lMax}%`);
  assert.equal(lPlot.style.getPropertyValue('--call'), `${(2410000 * 100) / lMax}%`);
  assert.equal(lPlot.style.getPropertyValue('--hi'), `${(2680000 * 100) / lMax}%`);
  assert.equal(lPlot.style.getPropertyValue('--q'), `${(2560000 * 100) / lMax}%`);

  // Spotlight choreography on Closed won and Remaining-to-forecast connector
  host.querySelector('.earned').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Closed Won');
  assert.equal(host.querySelector('.cap-hero').textContent, '$889.7K');
  assert.equal(host.querySelector('.cap-del').textContent, '35% of quota');
  assert.ok(host.querySelector('.earned.lit') && host.querySelector('.won-pc.lit') && host.querySelector('.cap-cell[data-cap="won"].is-on'));
  host.querySelector('.reading').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Still to close');
  assert.equal(host.querySelector('.cap-hero').textContent, '$1.52M', 'Consistent 2-decimal remaining-to-forecast shown in hero on hover');
  assert.equal(host.querySelector('.cap-del').textContent, '$2.41M forecast');
  assert.ok(host.querySelector('.earned.lit') && host.querySelector('.tail.lit') && host.querySelector('.reading.lit') && host.querySelector('.call-mark.lit'));
  doc.dispatchEvent(kEv('Escape'));

  // Edit Leila -> Fine-tune forecast prompt, dual synchronized sliders (.scrub + .fine-track), Forecast (50/50) label, Match team ($2.46M), live validation
  host.querySelector('[data-go="edit:vp_west"]').click();
  assert(host.querySelector('.cap-edit-hd').textContent.includes('Fine-tune forecast'));
  assert(host.querySelector('.ul-field.is-hero .ul-lbl').textContent.includes('Forecast (50/50)'));
  assert.equal(host.querySelector('[data-go="match_sum"]').textContent, 'Match team ($2.46M)');
  const edScrub = host.querySelector('.scrub[role="slider"]');
  const fineTrack = host.querySelector('.fine-track[role="slider"]');
  assert.ok(edScrub && fineTrack, 'Both overview scrub and fine-adjustment slider must mount in Edit Call');
  const wonBefore = host.querySelector('.bench .plot').style.getPropertyValue('--earned');
  const n1 = host.querySelector('input[name="n1"]');
  n1.value = '3000'; // outside [2120, 2680]
  n1.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelector('.cap-err').hidden, false);
  assert.equal(host.querySelector('.cap-err').textContent, 'Keep Forecast between Worst Case and Best Case.');
  assert.equal(host.querySelector('[data-go="save"]').disabled, true);
  assert.equal(edScrub.getAttribute('aria-disabled'), 'true');
  assert.equal(fineTrack.getAttribute('aria-disabled'), 'true');
  assert.equal(host.querySelector('.bench .plot').style.getPropertyValue('--call'), `${(2410000 * 100) / lMax}%`, 'Last valid chart position stays intact while invalid');
  n1.value = '2410';
  n1.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.equal(host.querySelector('.cap-err').hidden, true);
  assert.equal(host.querySelector('[data-go="save"]').disabled, false);
  assert.equal(fineTrack.getAttribute('aria-disabled'), 'false');
  // Synchronized keyboard adjustments across overview scrub & fine-adjustment slider while Closed Won length remains invariant
  edScrub.dispatchEvent(kEv('Home'));
  assert.equal(n1.value, '2120');
  assert.equal(host.querySelector('.cap-card').style.getPropertyValue('--fine-position'), '0%');
  assert.equal(host.querySelector('.reading .still').textContent, '$1.23M');
  assert.equal(host.querySelector('.bench .plot').style.getPropertyValue('--earned'), wonBefore, 'Closed Won visual length stays stable during overview drag');
  fineTrack.dispatchEvent(kEv('End'));
  assert.equal(n1.value, '2680');
  assert.equal(host.querySelector('.cap-card').style.getPropertyValue('--fine-position'), '100%');
  assert.equal(host.querySelector('.cap-del').textContent, '105% of quota');
  assert(host.querySelector('.cap-del').classList.contains('good'));
  assert.equal(host.querySelector('.call-pc').textContent, '105%');
  assert.equal(host.querySelector('.bench .plot').style.getPropertyValue('--earned'), wonBefore, 'Closed Won visual length stays stable during fine slider drag');
  fineTrack.dispatchEvent(kEv('ArrowLeft', { altKey: true }));
  assert.equal(n1.value, '2679.9');
  assert.equal(edScrub.getAttribute('aria-valuenow'), '2679.9');
  assert.equal(fineTrack.getAttribute('aria-valuenow'), '2679.9');
  host.querySelector('[data-go="match_sum"]').click();
  assert.equal(n1.value, '2459');
  assert.equal(host.querySelector('#fo-fc-judg').textContent, 'Matching');
  host.querySelector('[data-go="cancel"]').click();

  // Dana Voss -> own call ("Edit call" CTA without arrow), $5.00M quota, $2.86M remaining, +$90K vs model
  host.querySelector('[data-go="back"]').click();
  host.querySelector('[data-go="detail:cro"]').click();
  assert.equal(host.querySelector('.cap-top .act.primary').textContent, 'Edit forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.72M');
  assert.equal(host.querySelector('.quota-label .value').textContent, '$5.00M');
  assert.equal(host.querySelector('.won-pc').textContent, '37%');
  assert.equal(host.querySelector('.call-pc').textContent, '94%');
  assert.equal(host.querySelector('.model-pc').textContent, '93%');
  assert.equal(host.querySelector('.reading .still').textContent, '$2.86M');

  // Maya Chen -> exact quota tie ("At quota" in emerald, --call === --q, 100%, $705K remaining, +$20K vs model)
  host.querySelector('[data-go="back"]').click();
  host.querySelector('[data-go="rtog:vp_west"]').click();
  host.querySelector('[data-go="detail:w_1"]').click();
  assert.equal(host.querySelector('.cap-hero').textContent, '$1.20M');
  assert.equal(host.querySelector('.cap-del').textContent, '100% of quota');
  assert(host.querySelector('.cap-del').classList.contains('good'));
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, 'At quota');
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '100% of quota');
  assert.equal(host.querySelector('.won-pc').textContent, '41%');
  assert.equal(host.querySelector('.call-pc').textContent, '100%');
  assert.equal(host.querySelector('.model-pc').textContent, '98%');
  assert.equal(host.querySelector('.reading .still').textContent, '$705K');
  assert.equal(host.querySelector('.cap-cell.third .cap-k').textContent.trim(), 'Quota');
  assert.equal(host.querySelector('.cap-cell.fourth .cap-k').textContent.trim(), 'vs. model');
  assert.equal(host.querySelector('.cap-cell.fourth .cap-v').textContent, '+$20K');
  const mPlot = host.querySelector('.bench .plot');
  assert.equal(mPlot.style.getPropertyValue('--call'), mPlot.style.getPropertyValue('--q'), 'Exact quota tie centers Forecast marker directly on quota plumb line');
  ctrl.destroy();
});

test('One Scale bench card handles Taylor Bell (93% won), Robin Diaz (over-quota scaling), Won > Forecast excess, unavailable quota/model, and zero-domain honestly', () => {
  const mkEdgePayload = (nodeOverrides) => ({
    package: { name: 'sales_forecast', version: 'v1', role: 'owner' },
    views: [{ id: 'forecast_command_center', mode: 'native' }],
    outputs: [
      { id: 'call_brief', rows: [{ fiscal_period: 'FY27 Q4', cycle_label: 'Week 7', cycle_week_index: 7, submitted_nodes: 1, total_nodes: 1, overdue_nodes: 0, stale_nodes: 0, actor_scope_tier: 'org', actor_node_key: 'rep_1' }] },
      { id: 'agenda_queue', rows: [{ node_key: 'rep_1', parent_node_key: null, layer_depth: 0, dfs_order: 0, node_type: 'rep', display_name: 'Alex Rivera', layer_label: 'AE', owner_email: 'alex@acme.io', closed_won_qtd: 0, commit_amount: 0, most_likely_amount: 0, best_case_amount: 0, model_p50: 0, quota: 0, submission_status: 'submitted_on_time', has_submission: true, ...nodeOverrides }] },
    ],
    diagnostics: { can_write: true, can_submit: true, can_nudge: true },
  });

  // 1) Taylor Bell: 93% already won, $55K remaining to forecast, 100.4% model precision
  const dT = makeDom();
  const cT = renderForecastSurface(dT.doc, dT.host, mkEdgePayload({
    display_name: 'Taylor Bell · Growth', closed_won_qtd: 930000, commit_amount: 940000, most_likely_amount: 985000, best_case_amount: 1080000, model_p50: 1004000, quota: 1000000,
  }));
  dT.host.querySelector('[data-go="roll"]').click();
  dT.host.querySelector('[data-go="detail:rep_1"]').click();
  assert.equal(dT.host.querySelector('.won-pc').textContent, '93%');
  assert.equal(dT.host.querySelector('.call-pc').textContent, '99%');
  assert.equal(dT.host.querySelector('.model-pc').textContent, '100.4%');
  assert.equal(dT.host.querySelector('.reading .still').textContent, '$55K');
  assert.equal(dT.host.querySelector('.reading .still-copy').textContent, 'to reach forecast');
  assert.equal(dT.host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '\u2212$19K');
  assert.equal(dT.host.querySelector('.tail').hidden, false);
  cT.destroy();

  // 2) Robin Diaz: Closed Won ($2.04M) exceeds $2.00M quota, Best Case $2.62M expands domain to 140% of quota ($2.80M) without clipping
  const dR = makeDom();
  const cR = renderForecastSurface(dR.doc, dR.host, mkEdgePayload({
    display_name: 'Robin Diaz · Strategic', closed_won_qtd: 2040000, commit_amount: 2090000, most_likely_amount: 2300000, best_case_amount: 2620000, model_p50: 2220000, quota: 2000000,
  }));
  dR.host.querySelector('[data-go="roll"]').click();
  dR.host.querySelector('[data-go="detail:rep_1"]').click();
  assert.equal(dR.host.querySelector('.won-pc').textContent, '102%');
  assert.equal(dR.host.querySelector('.call-pc').textContent, '115%');
  assert.equal(dR.host.querySelector('.model-pc').textContent, '111%');
  assert.equal(dR.host.querySelector('.reading .still').textContent, '$260K');
  assert.equal(dR.host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '+$80K');
  const rPlot = dR.host.querySelector('.bench .plot'), rMax = 2800000;
  assert.equal(rPlot.style.getPropertyValue('--q'), `${(2000000 * 100) / rMax}%`);
  assert.equal(rPlot.style.getPropertyValue('--earned'), `${(2040000 * 100) / rMax}%`);
  assert.equal(rPlot.style.getPropertyValue('--hi'), `${(2620000 * 100) / rMax}%`);
  assert(parseFloat(rPlot.style.getPropertyValue('--hi')) < 100, 'Over-quota Best Case fits inside expanded 140% domain without clipping');
  cR.destroy();

  // 3) Closed Won exceeds Forecast -> honest "above forecast" copy & hidden connector
  const dE = makeDom();
  const cE = renderForecastSurface(dE.doc, dE.host, mkEdgePayload({
    closed_won_qtd: 1150000, commit_amount: 1000000, most_likely_amount: 1100000, best_case_amount: 1200000, model_p50: 1120000, quota: 1000000,
  }));
  dE.host.querySelector('[data-go="roll"]').click();
  dE.host.querySelector('[data-go="detail:rep_1"]').click();
  assert.equal(dE.host.querySelector('.tail').hidden, true, 'Connector hides when Closed Won exceeds Forecast');
  assert.equal(dE.host.querySelector('.reading .still').textContent, '$50K');
  assert.equal(dE.host.querySelector('.reading .still-copy').textContent, 'above forecast');
  dE.host.querySelector('.reading').dispatchEvent(new dE.window.Event('pointerover', { bubbles: true }));
  assert.equal(dE.host.querySelector('.cap-lbl .metric').textContent, 'Won above forecast');
  assert.equal(dE.host.querySelector('.cap-hero').textContent, '$50K');
  cE.destroy();

  // 4) Collapsed zero-domain + no quota + no model
  const d1 = makeDom();
  const c1 = renderForecastSurface(d1.doc, d1.host, mkEdgePayload({}));
  d1.host.querySelector('[data-go="roll"]').click();
  d1.host.querySelector('[data-go="detail:rep_1"]').click();
  const p1 = d1.host.querySelector('.bench .plot');
  assert.equal(p1.style.getPropertyValue('--lo'), '50%');
  assert.equal(p1.style.getPropertyValue('--call'), '50%');
  assert.equal(p1.style.getPropertyValue('--hi'), '50%');
  assert.equal(p1.style.getPropertyValue('--earned'), '0%');
  assert.ok(p1.classList.contains('empty'));
  assert.equal(d1.host.querySelector('.target').hidden, true);
  assert.equal(d1.host.querySelector('.register').hidden, true);
  assert.equal(d1.host.querySelector('.axis-mid').hidden, true);
  assert.equal(d1.host.querySelector('.percents').hidden, true);
  assert.equal(d1.host.querySelector('.model-mark').hidden, true);
  assert.equal(d1.host.querySelector('.cap-cell[data-cap="model"] .cap-v').textContent, '—');
  assert.equal(d1.host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '—');
  c1.destroy();

  // 5) Quota missing but Model P50 present -> omits quota guide/percents and uses available dollar amounts
  const d2 = makeDom();
  const c2 = renderForecastSurface(d2.doc, d2.host, mkEdgePayload({ closed_won_qtd: 65000, commit_amount: 180000, most_likely_amount: 210000, best_case_amount: 260000, model_p50: 195000, quota: 0 }));
  d2.host.querySelector('[data-go="roll"]').click();
  d2.host.querySelector('[data-go="detail:rep_1"]').click();
  assert.equal(d2.host.querySelector('.target').hidden, true);
  assert.equal(d2.host.querySelector('.percents').hidden, true);
  assert.equal(d2.host.querySelector('.model-mark').hidden, false);
  assert.equal(d2.host.querySelector('.cap-del').textContent, '+$15K vs model');
  assert.equal(d2.host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '+$15K');
  assert.equal(d2.host.querySelector('.bench .plot').style.getPropertyValue('--earned'), '25%');
  assert.equal(d2.host.querySelector('.bench .plot').style.getPropertyValue('--hi'), '100%');
  c2.destroy();
});

test('Sales Forecast v1 P0/P1 UI: 1-click Team/Model toggle, 2-step F-02 confirm, Day-1 auto_derived CTA, strict RBAC, period/cycle switcher, Call Ledger action toggle/add & global timezones', async () => {
  const { window, doc, host } = makeDom();
  const calls = [];
  const refreshes = [];
  const payload = makeForecastCallPayload('org');
  payload.datasets.ml_deal_predictions = {
    rows: [
      ...payload.datasets.deal_inspection_docket.rows,
      { hubspot_id: 'd_extra', dealname: 'Beacon Cloud Expansion', owner_name: 'Maya Lin', owner_email: 'maya@acme.com', dealstage: 'Qualification', amount: 45000, close_date: '2026-12-29', win_probability_pct: 32.0, expected_value: 14400 },
    ],
  };
  payload.datasets.call_decisions_ledger = {
    rows: [
      { action_id: 'act_beacon_1', entry_type: 'call_action', node_key: 'org_root', display_name: 'CRO', owner_email: 'west@acme.com', due_date: '2026-12-15', category: 'action', status: 'open', detail: 'Confirm Beacon GC redlines.' },
    ],
  };
  payload.diagnostics.hierarchy_mode = 'auto_derived';
  payload.diagnostics.available_periods = [
    { period: '2026-Q3', is_current: false, is_selected: false },
    { period: '2026-Q4', is_current: true, is_selected: true },
    { period: '2027-Q1', is_current: false, is_selected: false },
  ];
  payload.diagnostics.available_cycles = [
    { cycle_key: '2026-Q4-W05', cycle_label: 'Week 5', status: 'locked', is_selected: false, is_scheduled: false },
    { cycle_key: '2026-Q4-W06', cycle_label: 'Week 6', status: 'open', is_selected: true, is_scheduled: true },
  ];
  payload.diagnostics.program_setup = {
    title: 'Sales Forecast', cadence: 'weekly', timezone: 'Europe/Zurich',
    final_due_weekday: 2, final_due_time_local: '17:00',
    nodes: payload.datasets.agenda_queue.rows.map(r => ({
      node_key: r.node_key, parent_key: r.parent_node_key, node_type: r.node_type,
      display_name: r.display_name, layer_label: r.layer_label, owner_email: r.owner_email,
    })),
  };

  let tokenSeq = 0;
  const ctrl = renderForecastSurface(doc, host, payload, {
    callServerTool: async req => {
      calls.push(req);
      const act = req.arguments.action;
      if ((act === 'lock' || act === 'configure' || (act === 'nudge' && req.arguments.payload?.dry_run === false)) && !req.arguments.confirmation_token) {
        return {
          isError: false,
          content: [{ type: 'text', text: JSON.stringify({ status: 'confirmation_required', confirmation_token: `tok_${++tokenSeq}`, summary: `Confirm ${act} write.` }) }],
        };
      }
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: act === 'nudge' ? 'sent' : 'ok', sent_count: 1, message: `${act} confirmed` }) }] };
    },
    refreshPackage: async opts => { refreshes.push(opts); return payload; },
  });

  // 1. P0-4: Day-1 auto_derived owner sees primary Set up team & schedule CTA card
  assert(host.querySelector('.setup-cta-card'), 'Owner in auto_derived mode must see primary setup CTA card');
  assert(host.querySelector('.setup-cta-card [data-go="setup_team"]'));

  // 2. Unified One Scale home -> Model forecast drill-down via card Model cell + full mlDs open deals list (3 deals vs 2 on docket) + Back to Team call
  assert.equal(host.querySelector('.cap-hero').textContent, '$360K');
  host.querySelector('.cap-cell[data-go="model"]').click();
  assert.equal(host.querySelector('.hero .read').textContent, '$312K');
  host.querySelector('[data-go="odds"]').click();
  assert(host.textContent.includes('Beacon Cloud Expansion'), 'Model forecast odds screen must include all ml_deal_predictions rows');
  host.querySelector('[data-go="back"]').click();
  assert.equal(host.querySelector('.hero .read').textContent, '$312K');
  host.querySelector('[data-go="back"]').click();
  assert.equal(host.querySelector('.cap-hero').textContent, '$360K');

  // 3. P1-1: Compact Week X masthead pill opens Quarter trajectory and switches quarters via refreshPackage({ params })
  assert.equal(host.querySelector('.period-btn .long').textContent, 'Week 6');
  host.querySelector('[data-go="period_pick"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Quarter trajectory');
  host.querySelector('[data-go="pick_p:2026-Q3"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.deepEqual(refreshes.at(-1).params, { period: '2026-Q3', cycle_key: null });
  host.querySelector('[data-go="home"]').click();

  // 4. P1-2: Call Ledger toggles open -> done action and adds a new action cleanly
  ctrl.setView('decisions_and_accuracy');
  host.querySelector('[data-go="act_tog:org_root:act_beacon_1:done"]').click();
  await new Promise(r => setTimeout(r, 10));
  const togCall = calls.at(-1);
  assert.equal(togCall.arguments.action, 'submit');
  assert.deepEqual(togCall.arguments.payload.call_actions, [{ id: 'act_beacon_1', status: 'done' }]);
  const actInp = host.querySelector('[name="act_text"]');
  actInp.value = 'Schedule CFO pricing call';
  actInp.dispatchEvent(new window.Event('input', { bubbles: true }));
  const dueInp = host.querySelector('[name="act_due"]');
  dueInp.value = '2026-12-19';
  dueInp.dispatchEvent(new window.Event('input', { bubbles: true }));
  host.querySelector('[data-go="act_add"]').click();
  await new Promise(r => setTimeout(r, 10));
  const addCall = calls.at(-1);
  assert.equal(addCall.arguments.action, 'submit');
  assert.deepEqual(addCall.arguments.payload.call_actions, [{ action: 'Schedule CFO pricing call', status: 'open', due_date: '2026-12-19' }]);

  // 5. P0-1 + P1-4: Decoupled Team & Weekly schedule save with 2-step F-02 confirmation (plus international TZs & preserved Europe/Zurich)
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="setup_team"]').click();
  assert.equal(host.querySelector('[data-go="save_setup"]').textContent, 'Save team');
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert(host.querySelector('.confirm-card'), 'Team save must surface inline F-02 confirmation card');
  assert(host.textContent.includes('Confirm configure write.'));
  host.querySelector('[data-go="confirm_write"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.at(-1).arguments.action, 'configure');
  assert.equal(calls.at(-1).arguments.confirmation_token, 'tok_1');
  assert(host.textContent.includes('Team saved.'));

  // Weekly schedule -> Edit opens decoupled Submission schedule; Cancel returns to Weekly schedule; Save schedule triggers F-02 confirm
  host.querySelector('[data-go="options"]').click();
  host.querySelector('[data-go="schedule"]').click();
  host.querySelector('[data-go="setup_schedule"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Submission schedule');
  const tzSel = host.querySelector('select[name="stz"]');
  const tzVals = [...tzSel.options].map(o => o.value);
  assert(tzVals.includes('Europe/London') && tzVals.includes('Asia/Tokyo') && tzVals.includes('Europe/Zurich'), 'International IANA TZs and custom saved TZ must be available');
  host.querySelector('.actions [data-go="back"]').click();
  assert(host.querySelector('h2').textContent.includes('schedule'), 'Schedule setup Cancel must return to Weekly schedule, not Team');
  host.querySelector('[data-go="setup_schedule"]').click();
  assert.equal(host.querySelector('[data-go="save_setup"]').textContent, 'Save schedule');
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert(host.querySelector('.confirm-card'), 'Schedule save must surface inline F-02 confirmation card');
  host.querySelector('[data-go="confirm_write"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.at(-1).arguments.action, 'configure');
  assert.equal(calls.at(-1).arguments.confirmation_token, 'tok_2');
  assert(host.textContent.includes('Schedule saved.'));

  // Nudge 2-step confirmation (dry_run: false)
  host.querySelector('[data-go="nudge"]').click();
  host.querySelector('[data-go="send_nudge"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert(host.querySelector('.confirm-card'), 'nudge must surface inline F-02 confirmation card');
  assert.equal(calls.at(-1).arguments.payload.dry_run, false);
  host.querySelector('[data-go="confirm_write"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.at(-1).arguments.action, 'nudge');
  assert.equal(calls.at(-1).arguments.confirmation_token, 'tok_3');
  assert(host.textContent.includes('nudge confirmed'));

  // Lock 2-step confirmation via Quarter trajectory
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="period_pick"]').click();
  host.querySelector('[data-go="lock"]').click();
  host.querySelector('[data-go="seal"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert(host.querySelector('.confirm-card'), 'lock must surface inline F-02 confirmation card');
  host.querySelector('[data-go="confirm_write"]').click();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(calls.at(-1).arguments.action, 'lock');
  assert.equal(calls.at(-1).arguments.confirmation_token, 'tok_4');
  assert.equal(host.querySelector('h2').textContent, 'Week 6 is locked');
  ctrl.destroy();

  // 6. P0-5: Strict RBAC matrix — read-only Viewer at manager & rep tiers sees ZERO Submit/Edit/Nudge/Lock/Action buttons
  for (const tier of ['org', 'manager', 'rep']) {
    const vp = makeForecastCallPayload(tier);
    vp.package.role = 'viewer';
    vp.diagnostics.can_write = false;
    vp.diagnostics.can_submit = false;
    vp.diagnostics.can_nudge = false;
    vp.datasets.call_decisions_ledger = {
      rows: [{ action_id: 'act_v', entry_type: 'call_action', node_key: vp.datasets.call_brief.rows[0].actor_node_key, display_name: 'Actor', status: 'open', detail: 'Viewer read-only item' }],
    };
    const vDom = makeDom();
    const vCtrl = renderForecastSurface(vDom.doc, vDom.host, vp);
    assert(!vDom.host.querySelector('[data-go^="edit:"]'), `${tier} viewer must never see Edit`);
    assert(!vDom.host.querySelector('[data-go="nudge"]'), `${tier} viewer must never see Nudge`);
    assert(!vDom.host.querySelector('[data-go="lock"]'), `${tier} viewer must never see Lock`);
    assert(!vDom.host.querySelector('[data-go="setup_team"]'), `${tier} viewer must never see Team setup`);
    vDom.host.querySelector('[data-go="options"]').click();
    assert(!vDom.host.querySelector('[data-go="setup_team"]'), `${tier} viewer must never see Team in Options`);
    assert(!vDom.host.querySelector('[data-go="thread"]'), `${tier} viewer must never see Link thread`);
    vCtrl.setView('decisions_and_accuracy');
    assert(!vDom.host.querySelector('[data-go="act_add"]'), `${tier} viewer must never see Add action`);
    assert(!vDom.host.querySelector('[data-go^="act_tog:"]'), `${tier} viewer must never see action toggle`);
    vCtrl.destroy();
  }
});

test('Unified top-level One Scale home: 2-decimal precision, direct Edit call, 4 card drill-downs + Model P50 lane click, locked state, and desktop period-btn CSS guard', () => {
  const { window, doc, host } = makeDom();
  const payload = makeForecastCallPayload('org');
  payload.datasets.agenda_queue.rows[0] = {
    ...payload.datasets.agenda_queue.rows[0],
    display_name: 'Dana Voss · CRO',
    quota: 4000000, closed_won_qtd: 2039100, commit_amount: 2039100, most_likely_amount: 4300000, best_case_amount: 8000000,
    human_call: 4300000, model_p50: 3909600, human_vs_model_delta: 390400,
    children_rollup_commit: 2039100, children_rollup_most_likely: 2039100, children_rollup_best_case: 2039100, children_rollup_call: 2039100,
    manager_override_delta: 2260900, submission_status: 'submitted_on_time', has_submission: true,
  };
  payload.diagnostics.won_deals = [
    { hubspot_id: 'w1', dealname: 'Beacon Enterprise', owner_name: 'Maya Lin', owner_email: 'maya@acme.com', amount: 2039100, close_date: '2026-12-10' },
  ];

  const ctrl = renderForecastSurface(doc, host, payload, { refreshPackage: async () => payload });

  // 1. Clean 2-decimal currency formatting across hero and all 4 ledger cells, All-Sans hero, % of quota default + click-to-toggle $ delta, thin vertical divider + 3-lens cycle
  assert.equal(host.querySelector('.home-head h2').textContent, 'Dana Voss');
  assert.equal(host.querySelector('.cap-top [data-go="edit:org_root"]').textContent, 'Edit forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.30M');
  assert(!host.querySelector('.cap-hero').classList.contains('value'), 'Hero figure must use All-Sans, not monospace .value');
  assert.equal(host.querySelector('.cap-del').textContent, '108% of quota');
  assert.ok(host.querySelector('.cap-del').classList.contains('good'));
  assert.equal(host.querySelector('.cap-del').getAttribute('aria-pressed'), 'false');
  assert.equal(host.querySelector('.cap-lbl .cap-sep').hidden, false);
  assert.equal(host.querySelector('.cap-lbl .fifty').textContent, '50/50 call');
  assert.equal(host.querySelector('.cap-flank'), null);
  assert.equal(host.querySelector('.comparison'), null);
  assert.equal(host.querySelector('.cap-cell[data-cap="won"] .banked').textContent, '$2.04M');
  assert.equal(host.querySelector('.cap-cell[data-cap="model"] .cap-v').textContent, '$3.91M');
  assert.equal(host.querySelector('.cap-cell[data-cap="team"] .cap-v').textContent, '$2.04M');
  assert.equal(host.querySelector('.cap-cell[data-cap="judg"] .cap-v').textContent, '+$2.26M');
  assert(!host.textContent.includes('2.0391') && !host.textContent.includes('3.9096') && !host.textContent.includes('2.2609'));

  // Clicking % of quota toggles cleanly to dollar delta and back
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '+$300K vs quota');
  assert.equal(host.querySelector('.cap-del').getAttribute('aria-pressed'), 'true');
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '108% of quota');
  assert.equal(host.querySelector('.cap-del').getAttribute('aria-pressed'), 'false');

  // Clicking 50/50 call cycles through Model P50 -> Closed Won -> Forecast (50/50 call) and spotlights each lane
  host.querySelector('.fifty').click();
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Model P50');
  assert.equal(host.querySelector('.cap-hero').textContent, '$3.91M');
  assert.equal(host.querySelector('.cap-del').textContent, '98% of quota');
  assert.ok(host.querySelector('.cap-del').classList.contains('watch'), 'Sub-100% Model P50 uses amber tone');
  assert.equal(host.querySelector('.fifty').textContent, 'Model median');
  assert.equal(host.querySelector('.cap-card').getAttribute('data-hi'), 'model');
  assert.ok(host.querySelector('.model-mark.lit') && host.querySelector('.cap-cell[data-cap="model"].is-on'));

  // Dollar toggle persists cleanly across cycled lenses
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '\u2212$90.4K vs quota');

  host.querySelector('.fifty').click();
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Closed Won');
  assert.equal(host.querySelector('.cap-hero').textContent, '$2.04M');
  assert.equal(host.querySelector('.cap-del').textContent, '\u2212$1.96M to quota');
  assert.equal(host.querySelector('.fifty').textContent, 'Booked QTD');
  assert.equal(host.querySelector('.cap-card').getAttribute('data-hi'), 'won');
  assert.ok(host.querySelector('.earned.lit') && host.querySelector('.cap-cell[data-cap="won"].is-on'));

  // Toggle back to % and cycle back to Forecast
  host.querySelector('.cap-del').click();
  assert.equal(host.querySelector('.cap-del').textContent, '51% of quota');
  host.querySelector('.fifty').click();
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.30M');
  assert.equal(host.querySelector('.cap-del').textContent, '108% of quota');
  assert.equal(host.querySelector('.fifty').textContent, '50/50 call');
  assert.equal(host.querySelector('.cap-card').getAttribute('data-hi'), null);

  // Hovering Worst Case tick, Best Case tick, and range band spotlights exact 2-decimal values in the hero
  host.querySelector('.end-lo').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Worst Case');
  assert.equal(host.querySelector('.cap-hero').textContent, '$2.04M');
  assert.equal(host.querySelector('.cap-del').textContent, '51% of quota');
  assert.ok(host.querySelector('.cap-del').classList.contains('watch'));
  assert.equal(host.querySelector('.fifty').hidden, true);
  assert.ok(host.querySelector('.end-lo.lit') && host.querySelector('.interval.lit'));

  host.querySelector('.end-hi').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Best Case');
  assert.equal(host.querySelector('.cap-hero').textContent, '$8.00M');
  assert.equal(host.querySelector('.cap-del').textContent, '200% of quota');
  assert.ok(host.querySelector('.cap-del').classList.contains('good'));
  assert.ok(host.querySelector('.end-hi.lit') && host.querySelector('.interval.lit'));

  host.querySelector('.interval').dispatchEvent(new window.Event('pointerover', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast range');
  assert.equal(host.querySelector('.cap-lbl .fifty').hidden, false);
  assert.equal(host.querySelector('.cap-lbl .fifty').textContent, 'Worst Case – Best Case');
  assert.equal(host.querySelector('.cap-lbl .fifty').disabled, true);
  assert.equal(host.querySelector('.cap-hero').textContent, '$2.04M–$8.00M');
  assert.equal(host.querySelector('.cap-del').textContent, '51%–200% of quota · $5.96M spread');
  assert.ok(host.querySelector('.interval').getAttribute('aria-label').includes('51% to 200% of quota, $5.96M spread'));
  assert.equal(host.querySelector('.cap-del').disabled, true);
  assert.equal(host.querySelector('.cap-del').getAttribute('aria-pressed'), null);
  assert.ok(host.querySelector('.interval.lit') && host.querySelector('.end-lo.lit') && host.querySelector('.end-hi.lit'));

  host.querySelector('.cap-card').dispatchEvent(new window.Event('pointerleave', { bubbles: true }));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.30M');
  assert.equal(host.querySelector('.fifty').hidden, false);

  // 2. All 4 ledger cells + Model P50 lane + direct Edit call navigate cleanly and return via Back
  host.querySelector('.cap-cell[data-go="won_deals"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Won deals');
  host.querySelector('[data-go="back"]').click();

  host.querySelector('.bench .model-mark[data-go="model"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Model forecast');
  assert.equal(host.querySelector('.mast .back').textContent, 'Sales Forecast');
  host.querySelector('[data-go="back"]').click();
  assert.equal(host.querySelector('.cap-hero').textContent, '$4.30M');

  host.querySelector('.cap-cell[data-go="roll"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Call agenda & roll-up');
  host.querySelector('[data-go="back"]').click();

  host.querySelector('.cap-cell[data-go="compare"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Call against plan');
  host.querySelector('[data-go="back"]').click();

  host.querySelector('.cap-top [data-go="edit:org_root"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Your forecast');
  host.querySelector('[data-go="cancel"]').click();

  ctrl.destroy();

  // 3. Locked state shows single Locked CTA in header and zero Edit/Nudge/duplicate Locked buttons in footer
  const locked = makeForecastCallPayload('org', { locked: true });
  const lDom = makeDom();
  const lCtrl = renderForecastSurface(lDom.doc, lDom.host, locked);
  assert.equal(lDom.host.querySelectorAll('[data-go="recap"]').length, 1, 'Locked cycle must show exactly one Locked CTA');
  assert.equal(lDom.host.querySelector('[data-go^="edit:"]'), null);
  assert.equal(lDom.host.querySelector('[data-go="nudge"]'), null);
  lCtrl.destroy();

  // 4. CSS guards: .period-btn .short hidden on desktop + dotted underline affordance on toggleable .cap-del
  const css = readFileSync(new URL('../design-system/forecast-surface.css', import.meta.url), 'utf8');
  assert(css.includes('.period-btn .short') && css.includes('.period-btn .long'), 'forecast-surface.css must toggle .period-btn .short and .long responsively');
  assert(css.includes('.cap-del.is-tog .cap-del-v') && css.includes('underline dotted'), 'Toggleable %/$ stat must carry dotted underline affordance');
});

test('Edit forecast One Scale bench supports dragging Worst Case and Best Case endcaps as well as center Forecast dot', () => {
  const { window, doc, host } = makeDom();
  const payload = makeForecastCallPayload('org');
  payload.datasets.agenda_queue.rows[0] = {
    ...payload.datasets.agenda_queue.rows[0],
    display_name: 'Dana Voss · CRO',
    quota: 4000000, closed_won_qtd: 2040000, commit_amount: 2040000, most_likely_amount: 4300000, best_case_amount: 8000000,
    human_call: 4300000, model_p50: 3910000, submission_status: 'submitted_on_time', has_submission: true,
  };
  const ctrl = renderForecastSurface(doc, host, payload, { refreshPackage: async () => payload });
  host.querySelector('.cap-top [data-go="edit:org_root"]').click();

  const plot = host.querySelector('.bench .plot');
  const scrub = host.querySelector('.scrub[role="slider"]');
  const loMk = host.querySelector('.end-lo[role="slider"]');
  const hiMk = host.querySelector('.end-hi[role="slider"]');
  const callMk = host.querySelector('.call-mark');
  const n0 = host.querySelector('input[name="n0"]');
  const n1 = host.querySelector('input[name="n1"]');
  const n2 = host.querySelector('input[name="n2"]');
  assert.ok(loMk && hiMk && scrub, 'Edit mode exposes slider roles on Worst Case, Forecast, and Best Case handles');

  // Mock 800px-wide plot geometry matching current CSS percentages (dMax = $8.00M -> $10K/px)
  const rect = (left, width) => ({ left, right: left + width, width, top: 0, bottom: 28, height: 28 });
  const pctX = el => (parseFloat(plot.style.getPropertyValue(el)) || 0) * 8;
  plot.getBoundingClientRect = () => rect(0, 800);
  loMk.getBoundingClientRect = () => rect(pctX('--lo') - 10, 20);
  callMk.getBoundingClientRect = () => rect(pctX('--call') - 16, 32);
  hiMk.getBoundingClientRect = () => rect(pctX('--hi') - 10, 20);

  const pEv = (type, clientX, pointerId = 1) => Object.assign(
    new window.Event(type, { bubbles: true, cancelable: true }),
    { clientX, pointerId, button: 0, isPrimary: true, pointerType: 'mouse' },
  );

  // 1. Drag left endcap (Worst Case at 204px) right to 300px ($3.00M), then try past Forecast -> clamps at $4.30M
  scrub.dispatchEvent(pEv('pointerdown', 204));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Worst Case');
  assert.ok(n0.closest('label').classList.contains('is-drag'));
  scrub.dispatchEvent(pEv('pointermove', 300));
  assert.equal(n0.value, '3000');
  assert.equal(n1.value, '4300', 'Dragging Worst Case must not move Forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$3.00M');
  scrub.dispatchEvent(pEv('pointermove', 500));
  assert.equal(n0.value, '4300', 'Worst Case clamps cleanly at Forecast');
  scrub.dispatchEvent(pEv('pointermove', 250));
  assert.equal(n0.value, '2500');
  scrub.dispatchEvent(pEv('pointerup', 250));
  assert(!n0.closest('label').classList.contains('is-drag'));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Forecast');

  // 2. Drag right endcap (Best Case at 800px) left to 600px ($6.00M), then verify pointercancel rollback on a second drag
  scrub.dispatchEvent(pEv('pointerdown', 800, 2));
  assert.equal(host.querySelector('.cap-lbl .metric').textContent, 'Best Case');
  assert.ok(n2.closest('label').classList.contains('is-drag'));
  scrub.dispatchEvent(pEv('pointermove', 600, 2));
  assert.equal(n2.value, '6000');
  assert.equal(n1.value, '4300', 'Dragging Best Case must not move Forecast');
  assert.equal(host.querySelector('.cap-hero').textContent, '$6.00M');
  scrub.dispatchEvent(pEv('pointerup', 600, 2));
  // After releasing at $6.00M, dMax rescales to $6.00M -> Best Case stays at 100% of rescaled axis
  assert.equal(plot.style.getPropertyValue('--hi'), '100%');

  // Drag Best Case right past the 100% edge (to 960px -> $7.20M) and release -> axis expands to fit $7.20M
  scrub.dispatchEvent(pEv('pointerdown', 800, 3));
  scrub.dispatchEvent(pEv('pointermove', 960, 3));
  assert.equal(n2.value, '7200');
  assert.equal(plot.style.getPropertyValue('--hi'), '100%', 'Visual marker stays clamped inside plot during drag');
  scrub.dispatchEvent(pEv('pointerup', 960, 3));
  assert.equal(n2.value, '7200');
  assert.equal(plot.style.getPropertyValue('--hi'), '100%', 'Rescales cleanly on pointerup');

  // pointercancel rolls back dragged Best Case cleanly
  scrub.dispatchEvent(pEv('pointerdown', 800, 4));
  scrub.dispatchEvent(pEv('pointermove', 550, 4));
  assert.notEqual(n2.value, '7200');
  scrub.dispatchEvent(pEv('pointercancel', 550, 4));
  assert.equal(n2.value, '7200');

  // 3. Drag center dot (Forecast at pctX('--call')) to new value within [Worst, Best]
  const cStart = pctX('--call');
  scrub.dispatchEvent(pEv('pointerdown', cStart, 5));
  assert.ok(n1.closest('label').classList.contains('is-drag'));
  scrub.dispatchEvent(pEv('pointermove', 600, 5));
  assert.equal(n1.value, '5400');
  assert.equal(n0.value, '2500', 'Dragging Forecast leaves Worst Case intact');
  assert.equal(n2.value, '7200', 'Dragging Forecast leaves Best Case intact');
  scrub.dispatchEvent(pEv('pointerup', 600, 5));

  // 4. Keyboard arrows on Worst Case and Best Case endcap sliders adjust n0 and n2 cleanly
  const kEv = (key, o = {}) => Object.assign(new window.Event('keydown', { bubbles: true }), { key, ...o });
  loMk.dispatchEvent(kEv('ArrowRight', { shiftKey: true }));
  assert.equal(n0.value, '2510');
  hiMk.dispatchEvent(kEv('ArrowLeft', { shiftKey: true }));
  assert.equal(n2.value, '7190');

  ctrl.destroy();
});

test('Stale replayed sessions auto-sync DB-only on mount, consecutive saves bump local version, and conflict card offers Load latest & 1-click Save anyway', async () => {
  const mkNodePayload = (ver, ml, genAt = null, withFresh = false) => {
    const p = makeForecastCallPayload('org');
    p.datasets.agenda_queue.rows[0] = {
      ...p.datasets.agenda_queue.rows[0],
      node_key: 'exec_cro',
      display_name: 'Dana Voss · CRO',
      quota: 4000000, closed_won_qtd: 2040000, commit_amount: 3570000, most_likely_amount: ml, best_case_amount: 5014000,
      human_call: ml, model_p50: 3910000, submission_status: 'submitted_on_time', has_submission: true, submission_version: ver,
    };
    p.datasets.call_brief.rows[0].actor_node_key = 'exec_cro';
    if (genAt) p.generated_at = genAt;
    if (withFresh) p.freshness = { status: 'idle', last_poll_at: '2026-12-29T12:00:00Z' };
    return p;
  };

  // 1. Stale replayed session (generated_at > 30s ago) silently syncs DB-only (force: false) on mount and updates to v3 ($4.21M)
  const d1 = makeDom();
  const refOpts1 = [];
  const stale = mkNodePayload(2, 4300000, new Date(Date.now() - 120_000).toISOString());
  const latest = mkNodePayload(3, 4213000, new Date().toISOString());
  const c1 = renderForecastSurface(d1.doc, d1.host, stale, {
    refreshPackage: async opts => { refOpts1.push(opts); return latest; },
  });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(refOpts1.length, 1);
  assert.equal(refOpts1[0].force, false, 'Stale-session auto-sync must be DB-only (no HubSpot CRM sync)');
  assert.equal(d1.host.querySelector('.cap-hero').textContent, '$4.21M');
  c1.destroy();

  // 2. Fresh payload (< 30s old) does NOT fire a redundant refresh on mount; pre-v1.7.4 payload (autoSync + freshness, no generated_at) DOES sync
  const d2 = makeDom();
  let freshCalls = 0;
  const c2 = renderForecastSurface(d2.doc, d2.host, mkNodePayload(3, 4213000, new Date().toISOString()), {
    autoSync: true,
    refreshPackage: async () => { freshCalls++; return latest; },
  });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(freshCalls, 0);
  c2.destroy();

  const d2b = makeDom();
  let legacyCalls = 0;
  const c2b = renderForecastSurface(d2b.doc, d2b.host, mkNodePayload(2, 4300000, null, true), {
    autoSync: true,
    refreshPackage: async opts => { legacyCalls++; assert.equal(opts.force, false); return latest; },
  });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(legacyCalls, 1, 'Pre-v1.7.4 replayed session with freshness must auto-sync on mount');
  assert.equal(d2b.host.querySelector('.cap-hero').textContent, '$4.21M');
  c2b.destroy();

  // 3. Consecutive saves bump n.ver locally immediately (v2 -> v3 -> Edit again -> v4) without waiting for background sync
  const d3 = makeDom();
  const subCalls = [];
  let serverVer = 2;
  const c3 = renderForecastSurface(d3.doc, d3.host, mkNodePayload(2, 4300000, new Date().toISOString()), {
    callServerTool: async req => {
      subCalls.push(req);
      assert.equal(req.arguments.payload.expected_version, serverVer);
      serverVer++;
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'submitted', version: serverVer }) }] };
    },
    refreshPackage: () => new Promise(() => {}), // background sync never resolves
  });
  d3.host.querySelector('[data-go="edit:exec_cro"]').click();
  d3.host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.equal(d3.host.querySelector('h2').textContent, 'Your call is in.');
  d3.host.querySelector('[data-go="edit:exec_cro"]').click();
  d3.host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.equal(subCalls.length, 2);
  assert.equal(subCalls[0].arguments.payload.expected_version, 2);
  assert.equal(subCalls[1].arguments.payload.expected_version, 3);
  assert.equal(d3.host.querySelector('h2').textContent, 'Your call is in.');
  c3.destroy();

  // 4. Version conflict formats backend most_likely cleanly ($4.21M), Load latest does DB-only refresh (force: false), and Save anyway retries with current version
  const d4 = makeDom();
  const calls4 = [], refs4 = [];
  let conflictOnce = true;
  const c4 = renderForecastSurface(d4.doc, d4.host, mkNodePayload(2, 4300000, new Date().toISOString()), {
    callServerTool: async req => {
      calls4.push(req);
      if (conflictOnce) {
        conflictOnce = false;
        return {
          isError: true,
          content: [{ type: 'text', text: "Error executing tool manage_forecast: Forecast version conflict on node 'exec_cro': expected version 2, current version is 3 (most_likely=4213000.0). Refresh before saving." }],
        };
      }
      return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'submitted', version: 4 }) }] };
    },
    refreshPackage: async opts => { refs4.push(opts); return latest; },
  });
  d4.host.querySelector('[data-go="edit:exec_cro"]').click();
  const n1 = d4.host.querySelector('[name="n1"]');
  n1.value = '4400'; n1.dispatchEvent(new d4.window.Event('input', { bubbles: true }));
  d4.host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.equal(d4.host.querySelector('#fo-fc-err').textContent, 'Latest saved call is $4.21M.');
  assert.equal(d4.host.querySelector('[name="n1"]').value, '4400', 'Draft preserved on conflict');

  // Test Save anyway retries with expected_version 3 and preserves $4.40M draft
  d4.host.querySelector('[data-go="save_force"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.equal(calls4.length, 2);
  assert.equal(calls4[1].arguments.payload.expected_version, 3);
  assert.equal(calls4[1].arguments.payload.most_likely_amount, 4400000);
  assert.equal(d4.host.querySelector('h2').textContent, 'Your call is in.');

  // Trigger another conflict and verify Load latest uses force: false and loads $4.21M cleanly
  d4.host.querySelector('[data-go="edit:exec_cro"]').click();
  conflictOnce = true;
  d4.host.querySelector('[data-go="save"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.ok(d4.host.querySelector('[data-go="load_latest"]'));
  d4.host.querySelector('[data-go="load_latest"]').click();
  await new Promise(r => setTimeout(r, 15));
  assert.equal(refs4.at(-1).force, false, 'Load latest must not trigger HubSpot CRM refresh');
  assert.equal(d4.host.querySelector('[name="n1"]').value, '4213', 'Load latest populates server $4.213M cleanly');
  assert.equal(d4.host.querySelector('.confirm-card'), null);
  c4.destroy();
});

test('Compact Week X masthead opens interactive Quarter trajectory with multi-series SVG scrub, same-time QoQ comparison, expandable leader calls, and Day-1 baseline', async () => {
  const { window, doc, host } = makeDom();
  const payload = makeForecastCallPayload('org');
  payload.datasets.call_brief.rows[0].fiscal_period = 'FY27 Q4';
  payload.datasets.call_brief.rows[0].cycle_week_index = 9;
  payload.datasets.call_brief.rows[0].cycle_label = 'Week 9';
  payload.diagnostics.available_periods = [
    { period: 'FY28 Q1', is_current: false, is_selected: false },
    { period: 'FY27 Q4', is_current: true, is_selected: true },
    { period: 'FY27 Q3', is_current: false, is_selected: false },
  ];
  payload.diagnostics.prior_same_week = {
    fiscal_period: 'FY27 Q3', week_index: 9, won_pct: 44.0, coverage_ratio: 2.0, call_pct: 98.0,
  };
  payload.diagnostics.weekly_trajectory = [
    {
      cycle_key: '2026-W49', week_index: 6, status: 'locked', is_current: false, date_label: 'Dec 8',
      won: 1100000, open_pipeline: 9280000, quota: 4000000, won_pct: 27.5, coverage_ratio: 3.2,
      human_call: 4500000, worst_case: 3800000, best_case: 5400000, call_pct: 112.5, model_p50: 4150000, wow_delta: null,
      submitted_count: 6, total_count: 6, leaders: [],
    },
    {
      cycle_key: '2026-W51', week_index: 8, status: 'locked', is_current: false, date_label: 'Dec 22',
      won: 1780000, open_pipeline: 5550000, quota: 4000000, won_pct: 44.5, coverage_ratio: 2.5,
      human_call: 4210000, worst_case: 3570000, best_case: 5010000, call_pct: 105.3, model_p50: 3950000, wow_delta: -290000,
      submitted_count: 6, total_count: 6,
      leaders: [
        { name: 'Dana Voss', role: 'CRO', call: 4210000, rationale: 'Waiting on Acme security review.' },
        { name: 'East Region', role: 'VP', call: 2150000, rationale: '' },
      ],
    },
    {
      cycle_key: '2026-W52', week_index: 9, status: 'open', is_current: true, date_label: 'Live',
      won: 2040000, open_pipeline: 4508000, quota: 4000000, won_pct: 51.0, coverage_ratio: 2.3,
      human_call: 4300000, worst_case: 3600000, best_case: 5100000, call_pct: 107.5, model_p50: 3910000, wow_delta: 90000,
      submitted_count: 5, total_count: 6, leaders: [],
    },
  ];

  const ctrl = renderForecastSurface(doc, host, payload, { refreshPackage: async () => payload });
  // 1. Compact Week 9 masthead pill (no FY27 Q4 clutter on active quarter)
  assert.equal(host.querySelector('.period-btn .long').textContent, 'Week 9');
  assert.equal(host.querySelector('.period-btn .short').textContent, 'Wk 9');

  // 2. Clicking Week 9 opens Quarter trajectory (Option A: zero top gray pill, 2 lens tabs, quiet 1-click toggles, 3 week rows)
  host.querySelector('[data-go="period_pick"]').click();
  assert.equal(host.querySelector('h2').textContent, 'Quarter trajectory');
  assert.equal(host.querySelector('.mast .meta').textContent, 'Week 9', 'Sub-screen masthead also uses compact Week 9');
  assert.equal(host.querySelector('.tj-cm'), null, 'Cluttered top gray comparison pill must be removed');
  assert.ok(host.querySelector('[data-go="tj_t:0"]') && host.querySelector('[data-go="tj_t:1"]'), 'Bookings & call and Coverage lens tabs render');
  assert.ok(host.querySelector('[data-go="tj_m"]'), 'Model P50 ghost toggle renders when model_p50 exists');
  assert.ok(host.querySelector('[data-go="tj_q"]'), 'vs Q3 ghost toggle renders when prior-quarter compare data exists');
  assert.ok(host.querySelector('svg.tj-s'));
  assert.equal(host.querySelectorAll('.tj-r').length, 3);
  assert.equal(host.querySelector('.tj-wk b').textContent, '$4.30M');
  assert(host.querySelector('.tj-wk').textContent.includes('Week 9'));

  // 3. Keyboard ArrowLeft scrubs readout to Week 8 and highlights Week 8 row
  const plot = host.querySelector('.tj-p');
  plot.dispatchEvent(Object.assign(new window.Event('keydown', { bubbles: true }), { key: 'ArrowLeft' }));
  assert.equal(host.querySelector('.tj-wk b').textContent, '$4.21M');
  assert(host.querySelector('.tj-wk').textContent.includes('Week 8'));
  assert(host.querySelector('[data-go="tw:2026-W51"]').classList.contains('is-hi'));

  // 4. Clicking Week 8 row expands inline range, open pipeline, and leader rationales
  host.querySelector('[data-go="tw:2026-W51"]').click();
  assert.ok(host.querySelector('.tj-ex'));
  assert(host.querySelector('.tj-ex').textContent.includes('Waiting on Acme security review.'));
  assert(host.querySelector('.tj-ex').textContent.includes('$5.55M'));
  ctrl.destroy();

  // 5. Honest Day-1 single-week baseline card (no multi-week SVG when only 1 week exists)
  const d1 = makeDom();
  const p1 = makeForecastCallPayload('org');
  p1.diagnostics.weekly_trajectory = [payload.diagnostics.weekly_trajectory[2]];
  const c1 = renderForecastSurface(d1.doc, d1.host, p1, { refreshPackage: async () => p1 });
  d1.host.querySelector('[data-go="period_pick"]').click();
  assert.equal(d1.host.querySelector('svg.tj-s'), null);
  assert(d1.host.textContent.includes('Lock each weekly call to track'));
  c1.destroy();

  // 6. Option A step-after geometry, 1-click Model P50 & vs Q3 ghost overlays, Coverage lens, same-day dedup & right shelf
  const ds = makeDom();
  const ps = structuredClone(payload);
  ps.diagnostics.weekly_trajectory[0].day = 38;
  ps.diagnostics.weekly_trajectory[1].day = 52;
  ps.diagnostics.weekly_trajectory[2].day = 59;
  ps.diagnostics.won_steps = [
    { day: 35, date_label: 'Dec 5', delta: 1100000, cum: 1100000, count: 4, top: 'Prior QTD' },
    { day: 44, date_label: 'Dec 14', delta: 320000, cum: 1420000, count: 1, top: 'Northstar Corp' },
    { day: 51, date_label: 'Dec 21', delta: 360000, cum: 1780000, count: 2, top: 'Helios Bio' },
    { day: 56, date_label: 'Dec 26', delta: 260000, cum: 2040000, count: 1, top: 'Meridian Labs' },
  ];
  ps.diagnostics.call_steps = [
    { day: 38, date_label: 'Dec 8', week_index: 6, cycle_key: '2026-W49', call: 4500000, delta: null, kind: 'week' },
    { day: 52, date_label: 'Dec 22', week_index: 8, cycle_key: '2026-W51', call: 4210000, delta: -290000, kind: 'week' },
    { day: 55, date_label: 'Dec 25', week_index: 9, cycle_key: '2026-W52', call: 4260000, delta: 50000, kind: 'edit', rationale: 'Pull-in upside' },
    { day: 59, date_label: 'Dec 29', week_index: 9, cycle_key: '2026-W52', call: 3500000, delta: -760000, kind: 'edit', rationale: 'Same-day draft' },
    { day: 59, date_label: 'Live', week_index: 9, cycle_key: '2026-W52', call: 4300000, delta: 40000, kind: 'week' },
  ];
  ps.diagnostics.prior_trajectory = {
    fiscal_period: 'FY27 Q3',
    won_steps: [{ day: 36, cum: 980000 }, { day: 48, cum: 1450000 }, { day: 58, cum: 1760000 }],
    weeks: [],
  };
  ps.diagnostics.prior_same_week = null;
  const cs = renderForecastSurface(ds.doc, ds.host, ps, { refreshPackage: async () => ps });
  ds.host.querySelector('[data-go="period_pick"]').click();
  const wPath = ds.host.querySelector('.tj-lw').getAttribute('d');
  const cPath = ds.host.querySelector('.tj-lc').getAttribute('d');
  assert(!wPath.includes('L') && wPath.includes('H') && wPath.includes('V'), 'Closed won must be a pure H/V staircase with zero diagonal slopes');
  assert(!cPath.includes('L') && cPath.includes('H') && cPath.includes('V'), 'Forecast call must be a pure H/V step-after line with zero diagonal slopes');
  assert.ok(ds.host.querySelector('.tj-rs.dn'), 'Call cut renders downward put riser');
  assert.ok(ds.host.querySelector('.tj-rs.up'), 'Call raise renders upward take riser');
  // Model P50 & vs Q3 are OFF by default (whisper-quiet landing), and toggle ON in 1 click
  assert.equal(ds.host.querySelector('.tj-lm'), null, 'Model P50 stays hidden until toggled on');
  assert.equal(ds.host.querySelector('.tj-pq'), null, 'vs Q3 overlay stays hidden until toggled on');
  ds.host.querySelector('[data-go="tj_m"]').click();
  const mPath = ds.host.querySelector('.tj-lm').getAttribute('d');
  assert(!mPath.includes('L') && mPath.includes('H') && mPath.includes('V'), 'Model P50 toggles on cleanly as pure H/V step line');
  ds.host.querySelector('[data-go="tj_q"]').click();
  assert.ok(ds.host.querySelector('.tj-pq'), 'Day-1 Q3 closed-won staircase overlays cleanly on Bookings & call');
  assert(ds.host.querySelector('.tj-vs').textContent.includes('+$280K'), 'Shows exact Day-1 Q3 closed-won variance');
  // Same-day draft at day 59 must collapse so zero dots stack at the same x coordinate
  assert.equal(ds.host.querySelectorAll('.tj-dc').length, 4, 'Same-day duplicate edit collapses to single settled Week 9 dot');
  const svgW = Number(ds.host.querySelector('svg.tj-s').getAttribute('width'));
  const lastDotX = Number([...ds.host.querySelectorAll('.tj-dc')].at(-1).getAttribute('cx'));
  assert(svgW - lastDotX >= 35, `Last dot (${lastDotX}) must leave right shelf + gutter inside SVG width (${svgW})`);
  const qBtns = [...ds.host.querySelectorAll('.tj-qt:not(.tj-tabs) .tj-qb')].map(b => b.textContent);
  assert.deepEqual(qBtns, ['FY27 Q3', 'FY27 Q4', 'FY28 Q1']);
  // Scrub left from Week 9 -> Dec 26 won deal step -> Dec 25 mid-week call edit
  const sPlot = ds.host.querySelector('.tj-p');
  sPlot.dispatchEvent(Object.assign(new ds.window.Event('keydown', { bubbles: true }), { key: 'ArrowLeft' }));
  assert.equal(ds.host.querySelector('.tj-wk b').textContent, '+$260K');
  assert(ds.host.querySelector('.tj-wk').textContent.includes('Meridian Labs'));
  sPlot.dispatchEvent(Object.assign(new ds.window.Event('keydown', { bubbles: true }), { key: 'ArrowLeft' }));
  assert.equal(ds.host.querySelector('.tj-wk b').textContent, '$4.26M');
  assert(ds.host.querySelector('.tj-wk').textContent.includes('Pull-in upside'));
  assert(ds.host.querySelector('.tj-wk').textContent.includes('+$50K'));
  // Switch to Coverage lens: dedicated step chart + 3x guide, and vs Q3 hides honestly when Q3 coverage snapshots don't exist yet!
  ds.host.querySelector('[data-go="tj_t:1"]').click();
  const vPath = ds.host.querySelector('.tj-vl').getAttribute('d');
  assert(!vPath.includes('L') && vPath.includes('H') && vPath.includes('V'), 'Coverage lens renders pure H/V step-after line');
  assert.ok(ds.host.querySelector('.tj-vq'), 'Coverage lens renders 3x target guide');
  assert.equal(ds.host.querySelector('[data-go="tj_q"]'), null, 'vs Q3 hides honestly on Coverage when no Q3 coverage snapshots exist yet');
  assert.equal(ds.host.querySelector('.tj-wk b').textContent, '2.3×');
  cs.destroy();

  // 7. Quarter switcher gives immediate 0ms loading feedback (load-bar, optimistic active tab + spinner, dimmed body) and caches recent quarters for 0ms re-switch
  const dl = makeDom();
  const pq4 = structuredClone(ps);
  const pq3 = structuredClone(ps);
  pq3.period = 'FY27 Q3';
  pq3.datasets.call_brief.rows[0].fiscal_period = 'FY27 Q3';
  pq3.diagnostics.fiscal_period = 'FY27 Q3';
  pq3.diagnostics.available_periods = [
    { period: 'FY28 Q1', is_selected: false },
    { period: 'FY27 Q4', is_current: true, is_selected: false },
    { period: 'FY27 Q3', is_selected: true },
  ];
  let resolveQ3;
  const reqs = [];
  const cl = renderForecastSurface(dl.doc, dl.host, pq4, {
    refreshPackage: opts => new Promise(res => { reqs.push(opts); resolveQ3 = () => res(pq3); }),
  });
  dl.host.querySelector('[data-go="period_pick"]').click();
  // Clicking already-active FY27 Q4 is a no-op
  dl.host.querySelector('[data-go="pick_p:FY27 Q4"]').click();
  assert.equal(reqs.length, 0, 'Clicking active quarter tab must not fire redundant server call');
  // Clicking FY27 Q3 immediately renders top load-bar, optimistic active tab + spinner, Loading subtitle, and dimmed body BEFORE promise resolves
  dl.host.querySelector('[data-go="pick_p:FY27 Q3"]').click();
  assert.equal(reqs.length, 1);
  assert.ok(dl.host.querySelector('.load-bar'), 'Top load-bar appears immediately on quarter switch');
  const q3Btn = dl.host.querySelector('[data-go="pick_p:FY27 Q3"]');
  assert(q3Btn.classList.contains('is-on') && q3Btn.classList.contains('is-loading'), 'Clicked quarter tab highlights optimistically');
  assert.ok(q3Btn.querySelector('.spin'), 'Clicked quarter tab renders inline spinner while fetching');
  assert.equal(dl.host.querySelector('.title p').textContent, 'Loading FY27 Q3…');
  assert(dl.host.querySelector('.tj-body').classList.contains('is-busy'), 'Card and table dim while switching quarters');
  // Resolve server response -> clears loading state and displays FY27 Q3
  resolveQ3();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(dl.host.querySelector('.load-bar'), null);
  assert(!dl.host.querySelector('.tj-body').classList.contains('is-busy'));
  assert(dl.host.querySelector('.title p').textContent.includes('FY27 Q3'));
  // Switching back to FY27 Q4 serves instantaneously from client cache with zero extra server call
  dl.host.querySelector('[data-go="pick_p:FY27 Q4"]').click();
  assert.equal(reqs.length, 1, 'Returning to recently viewed quarter serves from cache in 0ms');
  assert(dl.host.querySelector('.title p').textContent.includes('FY27 Q4'));
  cl.destroy();
});

test('AC-UX-1 unit edges: single-step trace isolation, explicit baseline row dedupe, tr_close dismiss, open-deals-only base delta, non-override rulebook & spikes unfurl', () => {
  // 1. Single-step modified deal: ONLY win_probability gets trace trigger (amount & forecast_category have zero triggers), explicit baseline row is not duplicated, tr_close dismisses cleanly
  const { doc, host } = makeDom();
  const p = makeMlPayload();
  p.datasets.ml_deal_predictions.rows = [
    {
      hubspot_id: 'd_wp', dealname: 'Single Step Deal', owner_name: 'Maya Lin', owner_email: 'maya@acme.com',
      dealstage: 'Proposal', amount: 90000, close_date: '2026-12-20', win_probability_pct: 60.0, expected_value: 54000,
      calculation_trace: [
        { step: 'win_probability', source: 'baseline', label: 'Stage + slip model', before: 0.4, after: 0.4 },
        { step: 'win_probability', source: 'rule', rule_id: 'boost', label: 'Partner boost 1.5x', before: 0.4, after: 0.6 },
      ],
    },
    {
      hubspot_id: 'd_clean', dealname: 'Clean Untouched Deal', owner_name: 'Sam Patel', owner_email: 'sam@acme.com',
      dealstage: 'Negotiation', amount: 50000, close_date: '2026-12-18', win_probability_pct: 70.0, expected_value: 35000,
      calculation_trace: [],
    },
  ];
  p.diagnostics = {
    base_comparison: {
      has_customizations: true, active_rule_count: 1, active_slot_count: 0,
      base_p50: 270000, custom_p50: 289100, delta_vs_base: 19100,
      base_composite_p50: 292900, custom_composite_p50: 312000, composite_delta_vs_base: 19100,
    },
    active_rules_summary: {
      has_customizations: true,
      rules: [{
        id: 'boost', label: 'Partner boost 1.5x', step: 'win_probability', source: 'package',
        reason: 'Partner deals close higher.', owner: 'ops@acme.com',
        review_by: '2027-06-01', review_overdue: false, deals_affected: 1,
        delta_expected_amount: 18000, impact_summary: '+$18K EV', category_shifts: null, rollup_deltas: null, flags_added: 0,
      }],
      slots: [],
    },
    overrides_rulebook: {
      rulebook_version: 2, overrides_rulebook: false,
      inherited_shared_rule_ids: ['global_exclusions'], overridden_keys: [], overridden_rule_ids: [],
      summary: 'Inherits Workspace Rulebook v2 with no overrides.',
    },
    backtest_status: { status: 'ok', basis: 'v_deals_as_of', quarters_evaluated: 4 },
  };
  const ctrl = renderForecastSurface(doc, host, p);
  // Hero hides panel by default, unfurls cleanly, and switches to open_deals_only base_p50 delta when scenario switched
  assert.equal(host.querySelector('.cust-panel'), null);
  host.querySelector('[data-go="cust_tog"]').click();
  assert(host.querySelector('.cust-panel').textContent.includes('1 rule'));
  assert(host.querySelector('.cust-panel').textContent.includes('+$19.1K vs base ($292.9K)'));
  // Switch to Open deals only -> uses base_p50 ($270K)
  host.querySelector('[data-ml-scen]').click();
  host.querySelector('[data-go="case:3"]').click();
  assert(host.querySelector('.cust-panel').textContent.includes('+$19.1K vs base ($270K)'));
  // Collapse back
  host.querySelector('[data-go="cust_tog"]').click();
  assert.equal(host.querySelector('.cust-panel'), null);

  // Open deals: strictly win_probability has trigger; amount & forecast_category have NONE
  host.querySelector('[data-go="odds"]').click();
  assert.ok(host.querySelector('[data-trace="d_wp:win_probability"]'));
  assert.equal(host.querySelector('[data-trace="d_wp:amount"]'), null);
  assert.equal(host.querySelector('[data-trace="d_wp:forecast_category"]'), null);
  host.querySelector('[data-trace="d_wp:win_probability"]').click();
  const steps = host.querySelectorAll('.tr-pop .tr-step');
  assert.equal(steps.length, 2, 'Explicit baseline row must not be duplicated');
  assert(steps[0].textContent.includes('Stage + slip model') && steps[0].textContent.includes('40.0%'));
  assert(steps[1].textContent.includes('Partner boost 1.5x') && steps[1].textContent.includes('40.0% → 60.0%'));
  // Close via X button
  host.querySelector('.tr-pop [data-go="tr_close"]').click();
  assert.equal(host.querySelector('.tr-pop'), null);

  // Deal detail renders ONLY Win probability step (omits Amount & Forecast category)
  host.querySelector('[data-go="deal_detail:d_wp"]').click();
  const calcSteps = host.querySelectorAll('[data-calc-breakdown="1"] .calc-step');
  assert.equal(calcSteps.length, 1);
  assert(calcSteps[0].textContent.includes('Win probability'));
  assert(!calcSteps[0].textContent.includes('Amount'));

  // Diagnostics renders non-overdue review_by metadata + Inherits rulebook v2 cleanly
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="stages"]').click();
  assert(host.querySelector('[data-diag-rules="1"]').textContent.includes('Review by 2027-06-01'));
  assert(!host.querySelector('[data-diag-rules="1"]').textContent.includes('Review overdue'));
  assert(host.querySelector('[data-diag-rulebook="1"]').textContent.includes('Inherits rulebook'));
  assert(host.querySelector('[data-diag-rulebook="1"]').textContent.includes('global_exclusions'));
  assert(host.querySelector('[data-bt-status="ok"]').textContent.includes('v_deals_as_of (4 quarters)'));
  ctrl.destroy();

  // 2. Spikes (<= 2 open deals) hero also preserves hidden-by-default unfurl affordance
  const sp = makeMlPayload();
  sp.diagnostics = {
    base_comparison: { has_customizations: true, active_rule_count: 1, active_slot_count: 0, base_p50: 270000, custom_p50: 289100, delta_vs_base: 19100 },
    range_distribution: {
      range_shape: 'binary',
      visual: {
        baseline: {
          kind: 'spikes', scenario: 'Forecast', deals: '2 deals', wins: '1 deal',
          short: { won: '$180K', expected: '$289.1K', open: '$109.1K', new: '$0', left: '$109.1K', p10: '$180K', p90: '$370K', pipe: '$190K' },
          display: { won: '$180,000', expected: '$289,100', open: '$109,100', new: '$0', left: '$109,100', p10: '$180,000', p90: '$370,000', pipe: '$190,000' },
          gauge: { positions: { won: 0.45, mean: 0.72, p10: 0.45, p90: 0.92, quota: 0 }, quota: null },
          chart: { p10: 0, mean: 0.5, p90: 1, quota: null },
          slices: [{ x: 0.2, a: 0, b: 0.5, h: 0.5, label: '$180K', threshold: '$180K', compact: '$180K', chance: '40%', odds: '100%', outcome: '0 win' }, { x: 0.8, a: 0.5, b: 1, h: 0.6, label: '$370K', threshold: '$370K', compact: '$370K', chance: '60%', odds: '60%', outcome: 'Both' }],
        },
      },
    },
  };
  const spDom = makeDom();
  const spCtrl = renderForecastSurface(spDom.doc, spDom.host, sp);
  assert.equal(spDom.host.querySelector('.cust-panel'), null);
  assert.ok(spDom.host.querySelector('[data-go="cust_tog"]'));
  spDom.host.querySelector('[data-go="cust_tog"]').click();
  assert(spDom.host.querySelector('.cust-panel').textContent.includes('1 rule'));
  spCtrl.destroy();
});

test('Minimal v1 More menu across roles & decoupled Team vs Weekly schedule state isolation', async () => {
  // 1. Live Owner sees strictly Weekly schedule, Team, Goals & quotas, and Refresh data (zero Views/Workspace/admin bloat)
  const { window, doc, host } = makeDom();
  const calls = [];
  const payload = makeForecastCallPayload('org');
  payload.diagnostics.program_setup = {
    title: 'Sales Forecast', cadence: 'weekly', timezone: 'America/Chicago',
    final_due_weekday: 2, final_due_time_local: '17:00',
    layer_schedules: [
      { layer_depth: 0, layer_label: 'CRO', due_weekday: 2, due_time_local: '17:00' },
      { layer_depth: 1, layer_label: 'Manager', due_weekday: 1, due_time_local: '15:00' },
      { layer_depth: 2, layer_label: 'AE', due_weekday: 0, due_time_local: '17:00' },
    ],
    nodes: payload.datasets.agenda_queue.rows.map(r => ({
      node_key: r.node_key, parent_key: r.parent_node_key, node_type: r.node_type,
      display_name: r.display_name, layer_label: r.layer_label, owner_email: r.owner_email,
    })),
  };
  const ctrl = renderForecastSurface(doc, host, payload, {
    callServerTool: async req => { calls.push(req); return { isError: false, content: [{ type: 'text', text: '{"ok":true}' }] }; },
    refreshPackage: async () => payload,
    openGoals: () => {},
    selectPackage: async () => {},
    openManage: () => {},
    openEdit: () => {},
  });

  host.querySelector('[data-go="options"]').click();
  assert.deepEqual([...host.querySelectorAll('.option')].map(b => b.getAttribute('data-go')), ['schedule', 'setup_team', 'goals', 'model_rules', 'refresh']);
  assert.deepEqual([...host.querySelectorAll('.options-sub .option')].map(b => b.getAttribute('data-go')), ['refresh']);

  // 2. Cancelled Team edits must NOT bleed into Weekly schedule -> Edit -> Save schedule
  host.querySelector('[data-go="setup_team"]').click();
  host.querySelector('[data-go="saddmgr"]').click();
  assert(host.querySelector('input[name="sn:leader_6"]'), 'Added leader should exist in draft');
  host.querySelector('.actions [data-go="back"]').click();

  host.querySelector('[data-go="schedule"]').click();
  host.querySelector('[data-go="setup_schedule"]').click();
  const cadSel = host.querySelector('select[name="scad"]');
  cadSel.querySelectorAll('option').forEach(o => o.removeAttribute('selected'));
  [...cadSel.options].find(o => o.value === 'biweekly').selected = true;
  cadSel.dispatchEvent(new window.Event('change', { bubbles: true }));
  host.querySelector('[data-go="save_setup"]').click();
  await new Promise(r => setTimeout(r, 10));
  const schedCfg = calls.find(c => c.arguments.action === 'configure');
  assert(schedCfg, 'Save schedule must invoke configure');
  assert.equal(schedCfg.arguments.payload.cadence, 'biweekly');
  assert(!schedCfg.arguments.payload.nodes.some(n => n.node_key === 'leader_6'), 'Cancelled Team draft must not leak into Schedule save');
  assert(host.textContent.includes('Schedule saved.'));
  ctrl.destroy();

  // 3. Manager & Demo scopes show exact role-appropriate subset
  const mgr = makeDom();
  const mgrCtrl = renderForecastSurface(mgr.doc, mgr.host, makeForecastCallPayload('manager'), {
    refreshPackage: async () => makeForecastCallPayload('manager'),
    openGoals: () => {},
  });
  mgr.host.querySelector('[data-go="options"]').click();
  assert.deepEqual([...mgr.host.querySelectorAll('.option')].map(b => b.getAttribute('data-go')), ['schedule', 'goals', 'model_rules', 'refresh']);
  mgrCtrl.destroy();

  const demo = makeDom();
  const demoPayload = { ...makeForecastCallPayload('org'), demo_public: true };
  const demoCtrl = renderForecastSurface(demo.doc, demo.host, demoPayload, { openGoals: () => {} });
  demo.host.querySelector('[data-go="options"]').click();
  assert.deepEqual([...demo.host.querySelectorAll('.option')].map(b => b.getAttribute('data-go')), ['schedule', 'setup_team', 'goals', 'model_rules']);
  assert(demo.host.querySelector('[data-go="setup_team"]').textContent.includes('Team roster'));
  demoCtrl.destroy();
});

test('Model & rules screen under More menu: 6 basics (incl. Forecast period), collapsed 20 advanced (incl. tilt/slip), 2-step save, stock discovery & Viewer redaction', async () => {
  const { window, doc, host } = makeDom();
  const calls = [];
  const basePayload = {
    ...makeForecastCallPayload('org'),
    config: {
      include_create_and_close: true,
      current_quarter_only: true,
      lookback_days: 365,
      min_deal_amount: 15000,
      exclude_deal_types: ['professional_services'],
      win_rate_multiplier: 1.0,
      slip_discount_pct: 0.0,
      agenda_weights: { model_gap_weight: 1.0, wow_drop_weight: 1.5, risk_weight: 1.0 },
    },
  };
  let appliedMeta = false;
  const ctrl = renderForecastSurface(doc, host, basePayload, {
    callServerTool: async req => {
      calls.push(req);
      if (req.name === 'apply_package_edit' && !req.arguments.confirmation_token) {
        return { isError: false, content: [{ type: 'text', text: JSON.stringify({ status: 'confirmation_required', confirmation_token: 'tok-mr-1', summary: 'Publish updated model settings.' }) }] };
      }
      return {
        isError: false,
        content: [{ type: 'text', text: JSON.stringify({ ok: true, auto_forked: true, package: 'my_sales_forecast', version: 'v1' }) }],
        _meta: { package_v2_payload: { stub: true } },
      };
    },
    applyEditedMeta: async () => {
      appliedMeta = true;
      return { ...basePayload, package: { ...basePayload.package, name: 'my_sales_forecast', version: 'v1' }, config: { ...basePayload.config, lookback_days: 180, win_rate_multiplier: 1.1 } };
    },
    openGoals: () => {},
  });

  // 1. Options menu shows Model & rules with "Custom knobs" (min_deal_amount=15000, exclude_deal_types)
  host.querySelector('[data-go="options"]').click();
  const mrOpt = host.querySelector('[data-go="model_rules"]');
  assert(mrOpt && mrOpt.textContent.includes('Model & rules') && mrOpt.textContent.includes('Custom knobs'));
  mrOpt.click();

  // 2. 6 Basic rows upfront (Forecast period + 5 basics); Advanced collapsed by default containing win_rate_multiplier + slip_discount_pct (20 total)
  assert.equal(host.querySelectorAll('.mr-list .mr-row').length, 6);
  assert(host.querySelector('[data-go="mrtog:forecast_period:quarterly"]'), 'Forecast period Quarterly button must sit in Model basics');
  assert(host.querySelector('[data-go="mrtog:forecast_period:monthly"]'), 'Forecast period Monthly button must sit in Model basics');
  const adv = host.querySelector('[data-mr-adv="1"]');
  assert(adv && !adv.hasAttribute('open'), 'Advanced disclosure must be collapsed by default');
  assert.equal(adv.querySelectorAll('.mr-cell').length, 20);
  assert(adv.querySelector('input[name="mr:win_rate_multiplier"]'), 'win_rate_multiplier must live inside Advanced');
  assert(adv.querySelector('input[name="mr:slip_discount_pct"]'), 'slip_discount_pct must live inside Advanced');
  assert(!host.querySelector('.mr-list input[name="mr:win_rate_multiplier"]'), 'win_rate_multiplier must NOT live in Model basics');

  // 3. Stock empty state shows discovery CTA -> Ask Claude handoff
  assert(host.textContent.includes('No custom rules or SQL slots active'));
  assert(host.querySelector('[data-go="ask_rule"]'));

  // 4. Save disabled until dirty; toggling lookback + editing win_rate_multiplier enables Save and executes 2-step confirmation
  assert(host.querySelector('#mr-save-btn').disabled);
  host.querySelector('[data-go="mrtog:lookback_days:180"]').click();
  const wrm = host.querySelector('input[name="mr:win_rate_multiplier"]');
  wrm.value = '1.1';
  wrm.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert(!host.querySelector('#mr-save-btn').disabled);
  assert(host.querySelector('#mr-dirty').textContent.includes('2 unsaved changes'));

  host.querySelector('#mr-save-btn').click();
  await new Promise(r => setTimeout(r, 10));
  assert(host.querySelector('.confirm-card'), 'First Save click must display confirmation box');
  host.querySelector('[data-go="confirm_write"]').click();
  await new Promise(r => setTimeout(r, 10));

  assert.equal(calls.length, 2);
  assert.equal(calls[0].name, 'apply_package_edit');
  assert.deepEqual(calls[0].arguments.ops, [{ op: 'set_config', config: { lookback_days: 180, win_rate_multiplier: 1.1 } }]);
  assert.equal(calls[1].arguments.confirmation_token, 'tok-mr-1');
  assert(appliedMeta, 'applyEditedMeta should unpack returned payload');
  assert(host.textContent.includes('Saved to my_sales_forecast@v1.'));
  ctrl.destroy();

  // 5. Viewer gets read-only Model & rules with zero save controls and zero raw SQL leakage
  const vw = makeDom();
  const vwPayload = {
    ...makeForecastCallPayload('manager'),
    config: { lookback_days: 180, min_deal_amount: 25000, exclude_deal_types: ['renewal'] },
    diagnostics: {
      ...makeForecastCallPayload('manager').diagnostics,
      base_comparison: { has_customizations: true, active_rule_count: 1, active_slot_count: 1 },
      active_rules_summary: {
        has_customizations: true,
        rules: [{ id: 'p1', label: 'Partner boost', step: 'win_probability', reason: 'Historical lift', owner: 'revops@x.com', deals_affected: 3, delta_expected_amount: 50000 }],
        slots: [{ slot_name: 'win_probability', step: 'win_probability', summary: 'Rep win rate', deals_affected: 4, delta_expected_amount: 4000, query_ref: 'secret_sql', sql_preview: 'SELECT secret FROM private' }],
      },
      overrides_rulebook: { rulebook_version: 2, overrides_rulebook: true, overridden_keys: ['excluded_deal_types'], summary: 'Includes renewals' },
    },
  };
  const vwCtrl = renderForecastSurface(vw.doc, vw.host, vwPayload, { openGoals: () => {} });
  vw.host.querySelector('[data-go="options"]').click();
  assert(vw.host.querySelector('[data-go="model_rules"]').textContent.includes('1 rule · 1 slot'));
  vw.host.querySelector('[data-go="model_rules"]').click();
  assert(vw.host.textContent.includes('Read-only view'));
  assert(!vw.host.querySelector('#mr-save-btn'), 'Viewers must not see Save settings button');
  assert(!vw.host.querySelector('[data-go="mr_reset"]'), 'Viewers must not see Reset knobs button');
  assert(vw.host.textContent.includes('Partner boost'));
  assert(!vw.host.textContent.includes('SELECT secret'), 'Viewers must never see raw SQL preview');
  assert(!vw.host.querySelector('[data-slot-sql="1"]'));
  vwCtrl.destroy();
});

test('Monthly forecast_period: live Model & rules copy update, save patch, monthly surface labels, cadence guardrail & Goals handoff', async () => {
  const { doc, host } = makeDom();
  const calls = [];
  const goalsOpened = [];
  const basePayload = {
    ...makeForecastCallPayload('org'),
    config: { forecast_period: 'quarterly', include_create_and_close: true, current_quarter_only: true, lookback_days: 365 },
  };
  const monthlyRaw = makeForecastCallPayload('org');
  const monthlyPayload = {
    ...monthlyRaw,
    period: 'FY27 Dec',
    config: { forecast_period: 'monthly', include_create_and_close: true, current_quarter_only: true, lookback_days: 365 },
    datasets: {
      ...monthlyRaw.datasets,
      call_brief: {
        rows: [{
          ...monthlyRaw.datasets.call_brief.rows[0],
          fiscal_period: 'FY27 Dec', period_unit: 'month', forecast_period: 'monthly',
          cycle_week_index: 2, cycle_label: 'Wk 2 · Dec 09', day_of_quarter: 11, total_days_in_quarter: 31,
        }],
      },
    },
    diagnostics: {
      ...monthlyRaw.diagnostics,
      fiscal_period: 'FY27 Dec',
      period_unit: 'month',
      forecast_period: 'monthly',
      day_of_quarter: 11,
      total_days_in_quarter: 31,
      available_periods: [
        { period: 'FY27 Jan', is_current: false, is_selected: false },
        { period: 'FY27 Dec', is_current: true, is_selected: true },
        { period: 'FY27 Nov', is_current: false, is_selected: false },
      ],
      backtest_status: { status: 'ok', basis: 'v_deals_as_of', period_unit: 'month', quarters_evaluated: 4 },
    },
  };
  const ctrl = renderForecastSurface(doc, host, basePayload, {
    callServerTool: async req => {
      calls.push(req);
      return {
        isError: false,
        content: [{ type: 'text', text: JSON.stringify({ ok: true, package: 'my_sales_forecast', version: 'v1' }) }],
        _meta: { package_v2_payload: monthlyPayload },
      };
    },
    applyEditedMeta: async () => monthlyPayload,
    openGoals: opts => goalsOpened.push(opts),
  });

  // 1. Open Model & rules, toggle Forecast period -> Monthly, verify instant copy update & save patch
  host.querySelector('[data-go="options"]').click();
  host.querySelector('[data-go="model_rules"]').click();
  assert(host.textContent.includes('before quarter end.'));
  host.querySelector('[data-go="mrtog:forecast_period:monthly"]').click();
  assert(host.textContent.includes('before month end.'));
  assert(host.textContent.includes('Current month pipeline only'));
  assert(host.textContent.includes('Backtest months'));
  assert(host.textContent.includes('cross-month slip decay'));

  host.querySelector('#mr-save-btn').click();
  await new Promise(r => setTimeout(r, 10));
  assert.deepEqual(calls[0].arguments.ops, [{ op: 'set_config', config: { forecast_period: 'monthly' } }]);

  // 2. Options menu shows Monthly badge and Goals handoff passes FY27 Dec
  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="options"]').click();
  assert(host.querySelector('[data-go="model_rules"]').textContent.includes('Monthly'));
  host.querySelector('[data-go="goals"]').click();
  assert.equal(goalsOpened.at(-1).period, 'FY27 Dec');

  // 3. Monthly copy across Trajectory, Compare, Model, Diagnostics, Accuracy & Schedule cadence guardrail
  host.querySelector('[data-go="home"]').click();
  assert.equal(host.querySelector('[data-go="period_pick"]')?.getAttribute('aria-label'), 'View month trajectory');
  host.querySelector('[data-go="period_pick"]').click();
  assert(host.textContent.includes('Month trajectory'));

  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="compare"]').click();
  assert(host.textContent.includes('Won this month'));

  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="model"]').click();
  host.querySelector('[data-go="range"]')?.click();
  if (host.querySelector('.mlr')) assert(host.textContent.includes('Where the month could land'));

  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="model"]').click();
  host.querySelector('[data-go="stages"]').click();
  assert(host.textContent.includes('4 months'));

  host.querySelector('[data-go="home"]').click();
  host.querySelector('[data-go="options"]').click();
  host.querySelector('[data-go="schedule"]').click();
  host.querySelector('[data-go="setup_schedule"]').click();
  const cadOpts = [...host.querySelectorAll('select[name="scad"] option')].map(o => o.value);
  assert.deepEqual(cadOpts, ['weekly', 'biweekly'], 'Monthly forecast period must not allow monthly submission cadence');
  ctrl.destroy();
});
