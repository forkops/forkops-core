import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import {
  buildBulkEditPrompt,
  buildGoalsCsv,
  changeKey,
  computeReconciliation,
  createGoalsDrawer,
  formatGoalAmount,
  parseGoalInput,
} from './goals-drawer.js';

function makeDom() {
  const { window } = parseHTML(
    '<!doctype html><html><body><div id="split" class="fo-gd-split"><div id="side" class="fo-gd-side"><button id="trigger">Goals</button></div><div id="mount" hidden></div></div></body></html>',
  );
  const doc = window.document;
  const copied = [];
  Object.defineProperty(doc, 'defaultView', {
    value: {
      Event: window.Event,
      CustomEvent: window.CustomEvent,
      navigator: {
        clipboard: {
          writeText: async (text) => {
            copied.push(text);
          },
        },
      },
    },
    configurable: true,
  });
  return {
    window,
    doc,
    copied,
    split: doc.getElementById('split'),
    side: doc.getElementById('side'),
    mount: doc.getElementById('mount'),
    trigger: doc.getElementById('trigger'),
  };
}

function fire(node, type, init = {}) {
  const win = node.ownerDocument?.defaultView || node.defaultView || globalThis;
  const Ev = win.Event || globalThis.Event;
  const ev = new Ev(type, { bubbles: true, cancelable: true, ...init });
  Object.assign(ev, init);
  node.dispatchEvent(ev);
  return ev;
}

function setInput(inp, value) {
  inp.value = value;
  return fire(inp, 'input');
}

function setSelect(selEl, value) {
  for (const opt of selEl.querySelectorAll('option')) {
    if (opt.value === String(value)) opt.setAttribute('selected', '');
    else opt.removeAttribute('selected');
  }
  return fire(selEl, 'change');
}

function makeOwnerPayload(overrides = {}) {
  const base = {
    can_edit: true,
    view_only: false,
    demo_public: false,
    package_name: 'sales_analytics',
    supports_hierarchy: false,
    active: {
      period: 'FY27 Q4',
      period_label: 'FY27 Q4',
      next_period: 'FY28 Q1',
      next_period_label: 'FY28 Q1',
      pipeline_id: 'new_business',
      pipeline_label: 'New Business',
      metric: 'closed_won',
      metric_label: 'Closed won',
      unit: '$',
      is_additive: true,
      max_value: null,
      max_decimals: 4,
      whole_only: false,
    },
    catalogs: {
      periods: [
        { period: 'FY27 Q4', label: 'FY27 Q4' },
        { period: 'FY28 Q1', label: 'FY28 Q1' },
      ],
      pipelines: [
        { id: 'new_business', pipeline_id: 'new_business', label: 'New Business', is_default: true },
        { id: 'expansion', label: 'Expansion', is_default: false },
      ],
      metrics: [
        { metric: 'closed_won', label: 'Closed won', unit: '$', is_additive: true, max_value: null, placeholder: '$500,000', max_decimals: 4, whole_only: false },
        { metric: 'pipeline_created', label: 'Pipeline created', unit: '$', is_additive: true, max_value: null, placeholder: '$2,000,000', max_decimals: 4, whole_only: false },
        { metric: 'win_rate', label: 'Win rate', unit: '%', is_additive: false, max_value: 100, placeholder: '30%', max_decimals: 4, whole_only: false },
        { metric: 'nrr', label: 'NRR', unit: '%', is_additive: false, max_value: null, placeholder: '110%', max_decimals: 4, whole_only: false },
        { metric: 'acv', label: 'ACV', unit: '$', is_additive: false, max_value: null, placeholder: '$80,000', max_decimals: 4, whole_only: false },
        { metric: 'deals_won', label: 'Deals won', unit: '#', is_additive: true, max_value: null, placeholder: '55', max_decimals: 0, whole_only: true },
      ],
      dimensions: [
        { dimension_type: 'segment', dimension_key: '', label: 'Segment', values: ['Enterprise', 'Mid-Market', 'SMB'] },
        { dimension_type: 'custom', dimension_key: 'region', label: 'Region', values: ['NA', 'EMEA', 'APAC'] },
      ],
    },
    hero: {
      label: 'Team target',
      explicit_target: 5_000_000,
      effective_target: 5_000_000,
      is_sample: false,
      sample_target: null,
      provenance: { kind: 'confirmed', label: 'Confirmed · v3', version: 3, is_confirmed: true },
      actual: { value: 3_250_000, verb: 'won' },
      reconciliation: {
        mode: 'none',
        assigned_count: 0,
        assigned_sum: null,
        buffer_amount: null,
        buffer_pct: null,
        manager_rollup_total: null,
        org_buffer_amount: null,
      },
    },
    next_quarter: {
      period: 'FY28 Q1',
      period_label: 'FY28 Q1',
      explicit_target: null,
      effective_target: null,
      provenance: { kind: 'none', label: 'No target', version: null, is_confirmed: false },
    },
    owners: [
      { owner_id: '101', email: 'maya@acme.com', display_name: 'Maya Chen', is_active_default: true, prior_q_actual: 1_100_000, quota: null, effective_quota: null, source: null, has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
      { owner_id: '102', email: 'david@acme.com', display_name: 'David Patel', is_active_default: true, prior_q_actual: 980_000, quota: null, effective_quota: null, source: null, has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
      { owner_id: '103', email: 'nina@acme.com', display_name: 'Nina Brooks', is_active_default: true, prior_q_actual: 1_240_000, quota: null, effective_quota: null, source: null, has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
      { owner_id: '104', email: 'leo@acme.com', display_name: 'Leo Rivera', is_active_default: true, prior_q_actual: 850_000, quota: null, effective_quota: null, source: null, has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
    ],
    total_owner_count: 14,
    active_owner_count: 4,
    hierarchy: null,
    other_slices: {
      dimensions: [
        {
          dimension_type: 'segment',
          dimension_key: '',
          label: 'Segment',
          rows: [
            { dimension_value: 'Enterprise', amount: 3_000_000 },
            { dimension_value: 'Mid-Market', amount: 2_000_000 },
          ],
        },
      ],
      other_metrics: [
        { metric: 'win_rate', label: 'Win rate', unit: '%', amount: 31 },
      ],
    },
    versions: [
      { version: 3, version_id: 'v3', date_label: 'Mar 12', actor_name: 'Brett', via_channel: 'drawer', active_slice_target: 5_000_000, is_current: true },
      { version: 2, version_id: 'v2', date_label: 'Feb 04', actor_name: 'Brett', via_channel: 'claude', active_slice_target: 4_800_000, is_current: false },
      { version: 1, version_id: 'v1', date_label: 'Jan 10', actor_name: 'HubSpot', via_channel: 'hubspot', active_slice_target: 4_500_000, is_current: false },
    ],
  };
  return {
    ...base,
    ...overrides,
    active: { ...base.active, ...(overrides.active || {}) },
    hero: { ...base.hero, ...(overrides.hero || {}) },
    next_quarter: overrides.next_quarter === null ? null : { ...base.next_quarter, ...(overrides.next_quarter || {}) },
    other_slices: { ...base.other_slices, ...(overrides.other_slices || {}) },
  };
}

function makeRepsPayload(extra = {}) {
  return makeOwnerPayload({
    hero: {
      label: 'Team target',
      explicit_target: 5_000_000,
      effective_target: 5_000_000,
      is_sample: false,
      sample_target: null,
      provenance: { kind: 'confirmed', label: 'Confirmed · v3', version: 3, is_confirmed: true },
      actual: { value: 3_250_000, verb: 'won' },
      reconciliation: {
        mode: 'reps',
        assigned_count: 4,
        assigned_sum: 4_600_000,
        buffer_amount: 400_000,
        buffer_pct: 8.6957,
        manager_rollup_total: null,
        org_buffer_amount: null,
      },
    },
    owners: [
      { owner_id: '101', email: 'maya@acme.com', display_name: 'Maya Chen', is_active_default: true, prior_q_actual: 1_100_000, quota: 1_200_000, effective_quota: 1_200_000, source: 'drawer', has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
      { owner_id: '102', email: 'david@acme.com', display_name: 'David Patel', is_active_default: true, prior_q_actual: 980_000, quota: 1_100_000, effective_quota: 1_100_000, source: 'drawer', has_hubspot_default: true, hubspot_amount: 1_000_000, is_tombstoned: false },
      { owner_id: '103', email: 'nina@acme.com', display_name: 'Nina Brooks', is_active_default: true, prior_q_actual: 1_240_000, quota: 1_300_000, effective_quota: 1_300_000, source: 'hubspot', has_hubspot_default: true, hubspot_amount: 1_300_000, is_tombstoned: false },
      { owner_id: '104', email: 'leo@acme.com', display_name: 'Leo Rivera', is_active_default: true, prior_q_actual: 850_000, quota: 1_000_000, effective_quota: 1_000_000, source: 'drawer', has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false },
    ],
    ...extra,
  });
}

function makeHierarchyPayload(flat = false) {
  const flatNodes = [
    { node_key: 'org_root', parent_node_key: null, display_name: 'CRO', role_label: 'CRO', node_type: 'rollup', explicit_target: null },
    { node_key: 'vp_east', parent_node_key: 'org_root', display_name: 'Elena Vance', role_label: 'VP East', node_type: 'manager', explicit_target: null },
    { node_key: 'rep_maya', parent_node_key: 'vp_east', display_name: 'Maya Chen', role_label: 'AE', node_type: 'rep', owner_email: 'maya@acme.com', explicit_target: 1_300_000 },
    { node_key: 'rep_david', parent_node_key: 'vp_east', display_name: 'David Patel', role_label: 'AE', node_type: 'rep', owner_email: 'david@acme.com', explicit_target: 1_100_000 },
    { node_key: 'vp_west', parent_node_key: 'org_root', display_name: 'Marcus Cole', role_label: 'VP West', node_type: 'manager', explicit_target: 2_300_000 },
    { node_key: 'rep_nina', parent_node_key: 'vp_west', display_name: 'Nina Brooks', role_label: 'AE', node_type: 'rep', owner_email: 'nina@acme.com', explicit_target: 1_200_000 },
    { node_key: 'rep_leo', parent_node_key: 'vp_west', display_name: 'Leo Rivera', role_label: 'AE', node_type: 'rep', owner_email: 'leo@acme.com', explicit_target: 1_000_000 },
  ];
  const nestedNodes = [
    {
      node_key: 'vp_east',
      parent_node_key: null,
      display_name: 'Elena Vance',
      role_label: 'VP East',
      node_type: 'manager',
      explicit_target: null,
      children: [
        { node_key: 'rep_maya', parent_node_key: 'vp_east', display_name: 'Maya Chen', role_label: 'AE', node_type: 'rep', owner_email: 'maya@acme.com', explicit_target: 1_300_000 },
        { node_key: 'rep_david', parent_node_key: 'vp_east', display_name: 'David Patel', role_label: 'AE', node_type: 'rep', owner_email: 'david@acme.com', explicit_target: 1_100_000 },
      ],
    },
    {
      node_key: 'vp_west',
      parent_node_key: null,
      display_name: 'Marcus Cole',
      role_label: 'VP West',
      node_type: 'manager',
      explicit_target: 2_300_000,
      children: [
        { node_key: 'rep_nina', parent_node_key: 'vp_west', display_name: 'Nina Brooks', role_label: 'AE', node_type: 'rep', owner_email: 'nina@acme.com', explicit_target: 1_200_000 },
        { node_key: 'rep_leo', parent_node_key: 'vp_west', display_name: 'Leo Rivera', role_label: 'AE', node_type: 'rep', owner_email: 'leo@acme.com', explicit_target: 1_000_000 },
      ],
    },
  ];
  return makeOwnerPayload({
    package_name: 'human_forecast',
    supports_hierarchy: true,
    hero: {
      label: 'Org target',
      explicit_target: 5_000_000,
      effective_target: 5_000_000,
      is_sample: false,
      sample_target: null,
      provenance: { kind: 'confirmed', label: 'Confirmed · v3', version: 3, is_confirmed: true },
      actual: { value: 3_250_000, verb: 'won' },
      reconciliation: {
        mode: 'hierarchy',
        assigned_count: 4,
        assigned_sum: 4_600_000,
        buffer_amount: null,
        buffer_pct: null,
        manager_rollup_total: 4_700_000,
        org_buffer_amount: 300_000,
      },
    },
    owners: [
      { owner_id: '101', email: 'maya@acme.com', display_name: 'Maya Chen', is_active_default: true, quota: 1_300_000, effective_quota: 1_300_000 },
      { owner_id: '102', email: 'david@acme.com', display_name: 'David Patel', is_active_default: true, quota: 1_100_000, effective_quota: 1_100_000 },
      { owner_id: '103', email: 'nina@acme.com', display_name: 'Nina Brooks', is_active_default: true, quota: 1_200_000, effective_quota: 1_200_000 },
      { owner_id: '104', email: 'leo@acme.com', display_name: 'Leo Rivera', is_active_default: true, quota: 1_000_000, effective_quota: 1_000_000 },
    ],
    hierarchy: {
      program_slug: 'fy27-sales',
      nodes: flat ? flatNodes : nestedNodes,
    },
  });
}

// ── Pure helpers ───────────────────────────────────────────────────────────────

test('formatGoalAmount handles currency, short suffixes, U+2212 negatives, percent, and count', () => {
  assert.equal(formatGoalAmount(5_000_000, '$'), '$5,000,000');
  assert.equal(formatGoalAmount(5_200_000, '$', { short: true }), '$5.2M');
  assert.equal(formatGoalAmount(1_250_000_000, '$', { short: true }), '$1.25B');
  assert.equal(formatGoalAmount(400_000, '$', { short: true }), '$400K');
  assert.equal(formatGoalAmount(-600_000, '$'), '−$600,000');
  assert.equal(formatGoalAmount(-600_000, '$', { short: true }), '−$600K');
  assert.equal(formatGoalAmount(31.5, '%'), '31.5%');
  assert.equal(formatGoalAmount(112, '%', { short: true }), '112%');
  assert.equal(formatGoalAmount(55, '#'), '55');
  assert.equal(formatGoalAmount(1500, '#', { short: true }), '1.5K');
  assert.equal(formatGoalAmount(5_000_000, '$', { currencyCode: 'EUR' }), '€5,000,000');
  assert.equal(formatGoalAmount(null, '$'), '—');
  assert.equal(formatGoalAmount('', '$'), '—');
});

test('parseGoalInput enforces positive-only, <1e14, <=4 decimals, whole_only, max_value, and unit rules', () => {
  assert.deepEqual(parseGoalInput(''), { val: null });
  assert.deepEqual(parseGoalInput('   '), { val: null });
  assert.deepEqual(parseGoalInput('5m', { unit: '$' }), { val: 5_000_000 });
  assert.deepEqual(parseGoalInput('$5.2M', { unit: '$' }), { val: 5_200_000 });
  assert.deepEqual(parseGoalInput('$5,000,000', { unit: '$' }), { val: 5_000_000 });
  assert.deepEqual(parseGoalInput('1.25k', { unit: '$' }), { val: 1250 });
  assert.deepEqual(parseGoalInput('0.5b', { unit: '$' }), { val: 500_000_000 });
  assert.deepEqual(parseGoalInput('1.23456m', { unit: '$' }), { val: 1_234_560 });
  assert.deepEqual(parseGoalInput('€2.5M', { unit: '$', currencyCode: 'EUR' }), { val: 2_500_000 });
  assert.deepEqual(parseGoalInput('31%', { unit: '%', max_value: 100, label: 'Win rate' }), { val: 31 });
  assert.deepEqual(parseGoalInput('100%', { unit: '%', max_value: 100, label: 'Win rate' }), { val: 100 });
  assert.deepEqual(parseGoalInput('112%', { unit: '%', max_value: null, label: 'NRR' }), { val: 112 });
  assert.deepEqual(parseGoalInput('55', { unit: '#', whole_only: true }), { val: 55 });
  assert.deepEqual(parseGoalInput('1.5k', { unit: '#', whole_only: true }), { val: 1500 });

  // Decision #1: reject <= 0 and >= 1e14
  assert.equal(parseGoalInput('0', { unit: '$' }).error, 'Enter a positive value under 100 trillion.');
  assert.equal(parseGoalInput('-5', { unit: '$' }).error, 'Enter a positive value under 100 trillion.');
  assert.equal(parseGoalInput('-$500', { unit: '$' }).error, 'Enter a positive value under 100 trillion.');
  assert.equal(parseGoalInput('100000b', { unit: '$' }).error, 'Enter a positive value under 100 trillion.');
  assert.equal(parseGoalInput('0%', { unit: '%' }).error, 'Enter a positive value under 100 trillion.');

  // Decimals, whole numbers, ceilings, syntax
  assert.equal(parseGoalInput('5.12345', { unit: '$' }).error, 'Use up to four decimal places.');
  assert.equal(parseGoalInput('12.5', { unit: '#', whole_only: true }).error, 'Enter a whole number.');
  assert.equal(parseGoalInput('100.1%', { unit: '%', max_value: 100, label: 'Win rate' }).error, 'Win rate cannot exceed 100%.');
  assert.equal(parseGoalInput('$30%', { unit: '%' }).error, 'Enter a percentage, like 30%.');
  assert.equal(parseGoalInput('50k%', { unit: '%' }).error, 'Enter a percentage, like 30%.');
  assert.equal(parseGoalInput('five', { unit: '$' }).error, 'Try $5M or 5,000,000.');
  assert.equal(parseGoalInput('50%', { unit: '$' }).error, 'Try $5M or 5,000,000.');
});

test('buildGoalsCsv escapes RFC-4180 quotes and uses CRLF', () => {
  const csv = buildGoalsCsv([['FY27 Q4', 'New "Core" Biz', 'Closed won', 'Team', '', 5000000, '$']]);
  assert.equal(
    csv,
    '"Period","Pipeline","Metric","Scope","Member","Amount","Unit"\r\n"FY27 Q4","New ""Core"" Biz","Closed won","Team","","5000000","$"',
  );
});

test('buildBulkEditPrompt scopes main, dimension slice, and other metric slice prompts', () => {
  const main = buildBulkEditPrompt({ periodLabel: 'FY27 Q4', pipelineLabel: 'New Business', packageLabel: 'Sales Analytics', metricLabel: 'Closed won' });
  assert.match(main, /Update the FY27 Q4 goals for New Business in Sales Analytics\. Focus on Closed won\./);
  assert.match(main, /Keep unrelated goals intact\. Wait for my approval before saving\./);

  const dim = buildBulkEditPrompt({ periodLabel: 'FY27 Q4', pipelineLabel: 'New Business', packageLabel: 'Sales Analytics', metricLabel: 'Closed won', sliceLabel: 'Segment', isDimensionSlice: true });
  assert.match(dim, /Focus on Segment · Closed won\./);

  const other = buildBulkEditPrompt({ periodLabel: 'FY27 Q4', pipelineLabel: 'New Business', packageLabel: 'Sales Analytics', metricLabel: 'Closed won', sliceLabel: 'Win rate', isOtherMetricSlice: true });
  assert.match(other, /Focus on Win rate\./);
});

test('computeReconciliation handles positive/negative buffers, auto-sum, hierarchy non-double-counting, and non-additive metrics', () => {
  const pos = computeReconciliation({ explicitTeam: 5_000_000, repValues: [1_200_000, 1_100_000, 1_300_000, 1_000_000] });
  assert.equal(pos.mode, 'reps');
  assert.equal(pos.assignedCount, 4);
  assert.equal(pos.assignedSum, 4_600_000);
  assert.equal(pos.bufferAmount, 400_000);
  assert.ok(Math.abs(pos.bufferPct - 8.69565) < 0.001);

  const neg = computeReconciliation({ explicitTeam: 4_000_000, repValues: [1_200_000, 1_100_000, 1_300_000, 1_000_000] });
  assert.equal(neg.bufferAmount, -600_000);
  assert.ok(Math.abs(neg.bufferPct + 13.04348) < 0.001);

  const auto = computeReconciliation({ explicitTeam: null, repValues: [1_200_000, 1_100_000] });
  assert.equal(auto.effectiveTarget, 2_300_000);
  assert.equal(auto.bufferAmount, null);

  const nonAdd = computeReconciliation({ isAdditive: false, explicitTeam: 31, repValues: [30, 32] });
  assert.equal(nonAdd.mode, 'none');
  assert.equal(nonAdd.effectiveTarget, 31);

  const roots = [
    { nodeKey: 'east', isLeaf: false, children: [{ nodeKey: 'r1', isLeaf: true, v: 1_300_000 }, { nodeKey: 'r2', isLeaf: true, v: 1_100_000 }] },
    { nodeKey: 'west', isLeaf: false, children: [{ nodeKey: 'r3', isLeaf: true, v: 1_200_000 }, { nodeKey: 'r4', isLeaf: true, v: 1_000_000 }] },
  ];
  const hier = computeReconciliation({
    hierarchyMode: true,
    explicitTeam: 5_000_000,
    hierarchyRoots: roots,
    getNodeExplicit: (n) => (n.nodeKey === 'west' ? 2_300_000 : null),
    getLeafValue: (n) => n.v,
  });
  assert.equal(hier.mode, 'hierarchy');
  // East auto-sums 2.4M, West explicit 2.3M (no double-counting West reps!) -> rollup 4.7M, org buffer +300K
  assert.equal(hier.managerRollupTotal, 4_700_000);
  assert.equal(hier.orgBufferAmount, 300_000);
  assert.equal(hier.nodeStats.get('east').autoSum, 2_400_000);
  assert.equal(hier.nodeStats.get('east').explicit, null);
  assert.equal(hier.nodeStats.get('west').bufferDelta, 100_000);
});

// ── Drawer owner flows ─────────────────────────────────────────────────────────

test('Owner team-only state: 40-tick gauge, shorthand live preview, Enter format, and Escape field revert', async () => {
  const { doc, mount, split, side } = makeDom();
  let heightCalls = 0;
  const drawer = createGoalsDrawer(doc, mount, {
    splitContainer: split,
    sideEl: side,
    onHeightChange: () => { heightCalls++; },
    blurClearDelayMs: 0,
  });

  await drawer.open({ initialPayload: makeOwnerPayload(), focus: 'team' });
  assert.equal(drawer.isOpen(), true);
  assert.equal(split.classList.contains('is-open'), true);
  assert.equal(split.classList.contains('is-viewer'), false);
  assert.equal(side.getAttribute('aria-hidden'), 'true');
  assert.ok(heightCalls >= 1);

  assert.equal(mount.querySelector('.source').textContent, 'Confirmed · v3');
  assert.equal(mount.querySelector('.source').classList.contains('ok'), true);
  assert.equal(mount.querySelectorAll('.measure svg rect').length, 40);
  assert.equal(mount.querySelector('.measure .mono.good').textContent, '65%');
  assert.equal(mount.querySelector('.repcount').textContent, 'None set · Optional');

  const teamInp = mount.querySelector('.num.big');
  assert.equal(teamInp.value, '$5,000,000');

  // Focus captures start baseline; shorthand input shows live preview + live gauge + Edited badge
  fire(teamInp, 'focus');
  setInput(teamInp, '5.2m');
  assert.equal(mount.querySelector('.field.big .feedback').textContent, '→ $5,200,000');
  assert.equal(mount.querySelector('.measure .mono.good').textContent, '63%');
  assert.equal(mount.querySelector('.source').textContent, 'Edited');
  assert.equal(mount.querySelector('.state').textContent, 'Unsaved changes');
  assert.equal(drawer.getState().dirty, true);

  // Escape inside input reverts to start value without closing drawer
  fire(teamInp, 'keydown', { key: 'Escape' });
  assert.equal(drawer.isOpen(), true);
  assert.equal(teamInp.value, '$5,000,000');
  assert.equal(drawer.getState().dirty, false);
  assert.equal(mount.querySelector('.source').textContent, 'Confirmed · v3');

  // Re-type 5.2m and blur formats cleanly
  fire(teamInp, 'focus');
  setInput(teamInp, '5.2m');
  fire(teamInp, 'blur');
  assert.equal(teamInp.value, '$5,200,000');
  assert.equal(drawer.getState().stagedCount, 1);

  drawer.destroy();
});

test('Sample target state and Next quarter quick-edit persist across Period switch while Pipeline switch isolates targets', async () => {
  const { doc, mount } = makeDom();
  const fetches = [];
  const drawer = createGoalsDrawer(doc, mount, {
    fetchDrawer: async (params) => {
      fetches.push(params);
      if (params.period === 'FY28 Q1') {
        return makeOwnerPayload({
          active: { period: 'FY28 Q1', period_label: 'FY28 Q1', next_period: 'FY28 Q2', next_period_label: 'FY28 Q2', pipeline_id: params.pipeline_id, pipeline_label: params.pipeline_id === 'expansion' ? 'Expansion' : 'New Business' },
          hero: { label: 'Team target', explicit_target: null, effective_target: null, is_sample: false, provenance: { kind: 'none', label: 'No target' }, actual: { value: null, verb: 'won' } },
          next_quarter: { period: 'FY28 Q2', period_label: 'FY28 Q2', explicit_target: null, effective_target: null },
        });
      }
      if (params.pipeline_id === 'expansion') {
        return makeOwnerPayload({
          active: { pipeline_id: 'expansion', pipeline_label: 'Expansion' },
          hero: { label: 'Team target', explicit_target: 1_500_000, effective_target: 1_500_000, is_sample: false, provenance: { kind: 'confirmed', label: 'Confirmed · v3', is_confirmed: true }, actual: { value: 900_000, verb: 'won' } },
        });
      }
      return makeOwnerPayload({
        hero: { label: 'Team target', explicit_target: null, effective_target: null, is_sample: true, sample_target: 5_000_000, provenance: { kind: 'sample', label: 'Sample — not saved', is_confirmed: false }, actual: { value: 3_250_000, verb: 'won' } },
      });
    },
  });

  await drawer.open({ period: 'FY27 Q4', pipelineId: 'new_business', focus: 'next' });
  assert.equal(mount.querySelector('.source').textContent, 'Sample — not saved');
  assert.equal(mount.querySelector('.num.big').placeholder, '$5,000,000');
  assert.equal(mount.querySelector('.save').disabled, true);

  // Stage FY28 Q1 via Next quarter quick-edit
  const nqInp = mount.querySelector('.num.secondary');
  setInput(nqInp, '5.5m');
  assert.equal(mount.querySelector('.save').disabled, false);

  // Switch Period to FY28 Q1 -> staged FY28 Q1 target appears in hero!
  const [periodSel] = mount.querySelectorAll('.contexts select');
  setSelect(periodSel, 'FY28 Q1');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(mount.querySelector('.num.big').value, '$5,500,000');
  assert.equal(mount.querySelector('.source').textContent, 'Edited');

  // Switch Pipeline to expansion -> targets are strictly isolated by pipeline_id, dirty draft retained
  const pipeSel2 = mount.querySelectorAll('.contexts select')[1];
  setSelect(pipeSel2, 'expansion');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(mount.querySelector('.num.big').value, '');
  assert.equal(drawer.getState().dirty, true);
  assert.equal(fetches.at(-1).pipeline_id, 'expansion');

  drawer.destroy();
});

test('Rep quotas: buffer math, negative buffer, auto-sum, search, Show all owners, and HubSpot revert vs tombstone + Undo', async () => {
  const { doc, mount } = makeDom();
  const fetchCalls = [];
  const drawer = createGoalsDrawer(doc, mount, {
    fetchDrawer: async (params) => {
      fetchCalls.push(params);
      const base = makeRepsPayload();
      if (params.include_all_owners) {
        base.owners.push({
          owner_id: '199', email: 'alex@acme.com', display_name: 'Alex Former',
          is_active_default: false, prior_q_actual: null, quota: null, effective_quota: null,
          source: null, has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false,
        });
      }
      return base;
    },
  });

  await drawer.open({ initialPayload: makeRepsPayload(), focus: 'reps' });
  // Positive buffer: $5M vs $4.6M -> +$400,000 (+8.7%)
  assert.match(mount.querySelector('.recon').textContent, /Sum of 4 reps/);
  assert.match(mount.querySelector('.recon').textContent, /\$4,600,000/);
  assert.match(mount.querySelector('.recon').textContent, /\+\$400,000 \(\+8\.7%\)/);
  assert.equal(mount.querySelector('.repcount').textContent, '4 set');

  // Negative buffer: $4M vs $4.6M -> −$600,000 (−13.0%)
  const teamInp = mount.querySelector('.num.big');
  setInput(teamInp, '4m');
  assert.match(mount.querySelector('.recon').textContent, /−\$600,000 \(−13\.0%\)/);
  assert.ok(mount.querySelector('.recon .risk'));

  // Blank team target falls back to Auto-sum
  setInput(teamInp, '');
  assert.match(mount.querySelector('.recon').textContent, /Team target uses the sum of 4 reps/);
  assert.equal(mount.querySelector('.source').textContent, 'Sum of quotas');
  assert.equal(teamInp.placeholder, 'Auto-sum');
  setInput(teamInp, '5m');

  // Decision #2a: Clearing local override atop HubSpot default (David Patel: $1.1M override over $1M HubSpot) -> revert_to_hubspot
  const clearDavid = mount.querySelector('[aria-label="Clear David Patel"]');
  clearDavid.click();
  let stagedDavid = drawer.getState().staged.find((c) => c.dimension_value === 'david@acme.com');
  assert.equal(stagedDavid.amount, null);
  assert.equal(stagedDavid.clear_mode, 'revert_to_hubspot');
  assert.equal(mount.querySelector('[aria-label="David Patel quota"]').value, '$1,000,000');
  assert.match(mount.querySelector('.undo').textContent, /David Patel reverted to HubSpot/);
  // Clicking Clear a second time on the reverted HubSpot row now tombstones it
  mount.querySelector('[aria-label="Clear David Patel"]').click();
  stagedDavid = drawer.getState().staged.find((c) => c.dimension_value === 'david@acme.com');
  assert.equal(stagedDavid.amount, null);
  assert.equal(stagedDavid.clear_mode, 'tombstone');
  assert.equal(mount.querySelector('[aria-label="David Patel quota"]').value, '');
  // Undo restores previous reverted state
  mount.querySelector('.undo button').click();
  assert.equal(mount.querySelector('[aria-label="David Patel quota"]').value, '$1,000,000');

  // Decision #2b: Clearing raw HubSpot row (Nina Brooks) -> tombstone + empty input + Undo
  const ninaRow = [...mount.querySelectorAll('.rep.row')].find((r) => r.textContent.includes('Nina Brooks'));
  assert.ok(ninaRow.querySelector('.import'));
  mount.querySelector('[aria-label="Clear Nina Brooks"]').click();
  const stagedNina = drawer.getState().staged.find((c) => c.dimension_value === 'nina@acme.com');
  assert.equal(stagedNina.amount, null);
  assert.equal(stagedNina.clear_mode, 'tombstone');
  assert.equal(mount.querySelector('[aria-label="Nina Brooks quota"]').value, '');
  mount.querySelector('.undo button').click();
  assert.equal(mount.querySelector('[aria-label="Nina Brooks quota"]').value, '$1,300,000');

  // Clearing non-HubSpot manual rep (Maya Chen) -> amount: null, NO clear_mode
  mount.querySelector('[aria-label="Clear Maya Chen"]').click();
  const stagedMaya = drawer.getState().staged.find((c) => c.dimension_value === 'maya@acme.com');
  assert.equal(stagedMaya.amount, null);
  assert.equal(stagedMaya.clear_mode, undefined);
  mount.querySelector('.undo button').click();

  // Search filter + empty state
  const searchInp = mount.querySelector('.filter');
  setInput(searchInp, 'zzzzz');
  assert.match(mount.querySelector('.replist .empty').textContent, /No matching owners/);
  setInput(searchInp, '');

  // Show all HubSpot owners triggers server fetch with include_all_owners: true
  const showAllCb = mount.querySelector('.tools input[type="checkbox"]');
  showAllCb.checked = true;
  fire(showAllCb, 'change');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(fetchCalls.at(-1).include_all_owners, true);
  assert.ok([...mount.querySelectorAll('.rep.row')].some((r) => r.textContent.includes('Alex Former')));

  drawer.destroy();
});

test('Validation lock blocks non-exempt clicks and Discard guard preserves invalid raw text on Keep editing', async () => {
  const { doc, mount } = makeDom();
  const drawer = createGoalsDrawer(doc, mount);
  await drawer.open({ initialPayload: makeOwnerPayload() });

  const teamInp = mount.querySelector('.num.big');
  setInput(teamInp, 'five');
  assert.equal(teamInp.getAttribute('aria-invalid'), 'true');
  assert.equal(mount.querySelector('.field.big').classList.contains('invalid'), true);
  assert.equal(mount.querySelector('.state').textContent, 'Check the highlighted value');
  assert.equal(mount.querySelector('.save').disabled, true);
  assert.equal(mount.querySelector('.contexts select').disabled, true);

  // Non-exempt click on Rep quotas fold is blocked while invalid
  const repsFold = mount.querySelector('.fold');
  fire(repsFold, 'click');
  assert.equal(drawer.getState().expanded, '');

  // Exempt Close × opens Discard guard and marks body/mast inert
  mount.querySelector('[aria-label="Close goals"]').click();
  assert.match(mount.querySelector('.foot.guard').textContent, /Discard unsaved changes\?/);
  assert.equal(mount.querySelector('.body').hasAttribute('inert'), true);
  assert.equal(mount.querySelector('.mast').hasAttribute('inert'), true);

  // Keep editing restores the invalid raw text ("five") so user can fix it
  const keepBtn = mount.querySelector('.guard .link');
  keepBtn.click();
  const teamInp2 = mount.querySelector('.num.big');
  assert.equal(teamInp2.value, 'five');
  assert.equal(mount.querySelector('.field.big').classList.contains('invalid'), true);

  // Close × -> Discard clears staged and closes drawer
  mount.querySelector('[aria-label="Close goals"]').click();
  mount.querySelector('.guard .danger').click();
  assert.equal(drawer.isOpen(), false);
  assert.equal(drawer.getState().dirty, false);

  drawer.destroy();
});

test('Other slices, slice deletion + Undo, and + Add target duplicate detection + Metric addition', async () => {
  const { doc, mount } = makeDom();
  const drawer = createGoalsDrawer(doc, mount);
  await drawer.open({ initialPayload: makeOwnerPayload() });

  // Open Other slices accordion
  const folds = mount.querySelectorAll('.fold');
  folds[1].click();
  const chips = [...mount.querySelectorAll('.chip')];
  assert.equal(chips.length, 2);
  assert.match(chips[0].textContent, /Segment/);
  assert.match(chips[1].textContent, /Win rate/);

  // Click Segment chip -> opens slice detail
  chips[0].click();
  assert.equal(drawer.getState().subview, 'slice');
  assert.equal(mount.querySelectorAll('.row.slice').length, 2);

  // Delete Mid-Market with Undo
  mount.querySelector('[aria-label="Delete Mid-Market"]').click();
  assert.equal(mount.querySelectorAll('.row.slice').length, 1);
  assert.match(mount.querySelector('.undo').textContent, /Mid-Market removed/);
  mount.querySelector('.undo button').click();
  assert.equal(mount.querySelectorAll('.row.slice').length, 2);

  // Open + Add target from Segment slice -> defaults to first unset member (SMB)
  mount.querySelector('.heading .link').click();
  assert.equal(drawer.getState().subview, 'add');
  const [, valSel] = mount.querySelectorAll('.newrow select');
  assert.equal(valSel.value, 'SMB');

  // Selecting already-set member (Enterprise) hides amount input and switches CTA to "Edit existing target"
  setSelect(valSel, 'Enterprise');
  assert.equal(mount.querySelector('.newAmount'), null);
  assert.match(mount.querySelector('.addFoot .primary').textContent, /Edit existing target/);
  mount.querySelector('.addFoot .primary').click();
  assert.equal(drawer.getState().subview, 'slice');

  // Switch to Metric mode in + Add target and add NRR = 112% (uncapped)
  mount.querySelector('.heading .link').click();
  const [, metricTab] = mount.querySelectorAll('.switch button');
  metricTab.click();
  const metSel = mount.querySelector('.newrow select');
  setSelect(metSel, 'nrr');
  const amt = mount.querySelector('.newAmount');
  setInput(amt, '112%');
  assert.equal(mount.querySelector('.addFoot .primary').disabled, false);
  mount.querySelector('.addFoot .primary').click();
  assert.equal(drawer.getState().subview, 'slice');
  const stagedNrr = drawer.getState().staged.find((c) => c.metric === 'nrr');
  assert.equal(stagedNrr.amount, 112);

  drawer.destroy();
});

test('Org hierarchy mode: flat+nested trees, Auto-sum vs manager override without double-counting, and hierarchy save key', async () => {
  for (const flat of [false, true]) {
    const { doc, mount } = makeDom();
    const saved = [];
    const drawer = createGoalsDrawer(doc, mount, {
      saveSlice: async (body) => {
        saved.push(body);
        return { ok: true, version: 4, drawer: makeHierarchyPayload(flat) };
      },
    });
    await drawer.open({ initialPayload: makeHierarchyPayload(flat) });

    // Org root unwrapped cleanly; VP East auto-sums 2.4M, VP West explicit 2.3M (+100K buffer)
    assert.match(mount.querySelector('.recon').textContent, /Manager rollup/);
    assert.match(mount.querySelector('.recon').textContent, /\$4,700,000/);
    assert.match(mount.querySelector('.recon').textContent, /Org buffer/);
    assert.match(mount.querySelector('.recon').textContent, /\+\$300,000/);

    const eastInp = mount.querySelector('[aria-label="Elena Vance quota"]');
    assert.equal(eastInp.value, '');
    assert.equal(eastInp.placeholder, '$2.4M');

    // Enter explicit manager target $2.6M on VP East -> +$200K buffer, Manager rollup 4.9M, Org buffer +$100K
    setInput(eastInp, '2.6m');
    assert.match(mount.querySelector('.recon').textContent, /\$4,900,000/);
    assert.match(mount.querySelector('.recon').textContent, /\+\$100,000/);
    const eastRow = [...mount.querySelectorAll('.treeline')].find((r) => r.textContent.includes('Elena Vance'));
    assert.equal(eastRow.querySelector('.auto').textContent, '+$200K buffer');

    // Collapse VP East branch hides its leaf reps
    const eastToggle = eastRow.querySelector('.treeBtn');
    assert.equal(eastToggle.getAttribute('aria-expanded'), 'true');
    eastToggle.click();
    assert.equal(mount.querySelector('[aria-label="Maya Chen quota"]'), null);

    // Save emits canonical hierarchy dimension key
    mount.querySelector('.save').click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(saved.length, 1);
    assert.deepEqual(saved[0].changes, [
      {
        period: 'FY27 Q4',
        pipeline_id: 'new_business',
        metric: 'closed_won',
        dimension_type: 'custom',
        dimension_key: 'hierarchy:fy27-sales',
        dimension_value: 'vp_east',
        amount: 2_600_000,
      },
    ]);
    drawer.destroy();
  }
});

test('Version history restore, Cmd/Ctrl+Enter save, onAfterSave refresh, error recovery, Copy CSV, and Bulk edit', async () => {
  const { doc, mount, copied, trigger } = makeDom();
  let afterSaveCount = 0;
  let failNext = true;
  const saveBodies = [];
  const sentMessages = [];
  const chatDrafts = [];
  doc.addEventListener('forkops:chat-draft', (e) => chatDrafts.push(e.detail));

  const drawer = createGoalsDrawer(doc, mount, {
    returnFocusEl: trigger,
    toastDurationMs: 10,
    sendMessage: async (text) => {
      sentMessages.push(text);
      return { delivery: 'sent' };
    },
    saveSlice: async (body) => {
      saveBodies.push(body);
      if (failNext) {
        failNext = false;
        throw new Error('Network blip');
      }
      return { ok: true, version: 4, drawer: makeOwnerPayload() };
    },
    onAfterSave: async () => { afterSaveCount++; },
  });

  await drawer.open({ initialPayload: makeRepsPayload() });

  // Copy CSV in main view
  const [csvBtn, bulkBtn] = mount.querySelectorAll('.foot .quiet');
  csvBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(copied.length, 1);
  assert.match(copied[0], /"Period","Pipeline","Metric","Scope","Member","Amount","Unit"/);
  assert.match(copied[0], /"Rep","Maya Chen","1200000","\$"/);

  // Bulk edit in Claude dispatches forkops:chat-draft and sends edited prompt via sendMessage
  bulkBtn.click();
  assert.equal(drawer.getState().subview, 'bulk');
  assert.equal(chatDrafts.length, 1);
  assert.equal(chatDrafts[0].method, 'ui/message');
  const ta = mount.querySelector('textarea.draft');
  ta.value = `${ta.value} Include EMEA.`;
  mount.querySelector('.body .primary').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(sentMessages.length, 1);
  assert.match(sentMessages[0], /Include EMEA\./);
  mount.querySelector('.back').click();

  // Copy CSV inside an open slice view exports ONLY that slice's rows
  mount.querySelectorAll('.fold')[1].click();
  mount.querySelector('.chip').click();
  mount.querySelector('.foot .quiet').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(copied.length, 2);
  assert.match(copied[1], /"Segment","Enterprise","3000000","\$"/);
  assert.doesNotMatch(copied[1], /"Rep","Maya Chen"/);
  mount.querySelector('.back').click();

  // Edit team target -> first save fails -> draft stays intact & Retry works
  setInput(mount.querySelector('.num.big'), '5.4m');
  fire(doc, 'keydown', { key: 'Enter', metaKey: true });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(drawer.isOpen(), true);
  assert.equal(drawer.getState().dirty, true);
  assert.match(mount.querySelector('.errbar').textContent, /Network blip/);

  // Click Retry -> succeeds, runs onAfterSave, closes, shows confirmation toast
  mount.querySelector('.errbar .link').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(drawer.isOpen(), false);
  assert.equal(afterSaveCount, 1);
  assert.equal(saveBodies.at(-1).action, 'save');
  assert.equal(saveBodies.at(-1).changes.length, 1);
  assert.match(doc.querySelector('.fo-gd-toast').textContent, /Goals saved · v4 · Dashboard refreshed/);

  // Re-open, dirty a field, go to History, click Restore v2 -> triggers guard -> confirms restore
  await drawer.open({ initialPayload: makeOwnerPayload() });
  setInput(mount.querySelector('.num.big'), '6m');
  mount.querySelector('.history').click();
  assert.equal(drawer.getState().subview, 'history');
  assert.equal(mount.querySelectorAll('.version.row').length, 3);
  mount.querySelector('.version.row .link').click();
  assert.match(mount.querySelector('.guard .danger').textContent, /Restore v2/);
  mount.querySelector('.guard .danger').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(saveBodies.at(-1).action, 'restore');
  assert.equal(saveBodies.at(-1).restore_version, 2);
  assert.equal(drawer.isOpen(), false);
  assert.match(doc.querySelector('.fo-gd-toast').textContent, /Restored as v4 · Dashboard refreshed/);

  drawer.destroy();
});

test('Strict Viewer mode: workspace-wide (2-col) vs scoped owner (single-col, no team target, zero peer data)', async () => {
  const { doc, mount, split, side } = makeDom();
  const drawer = createGoalsDrawer(doc, mount, { splitContainer: split, sideEl: side });

  // Workspace-wide viewer receives team_target + viewer_quota only
  await drawer.open({
    initialPayload: {
      can_edit: false,
      view_only: true,
      demo_public: false,
      package_name: 'sales_analytics',
      active: { period: 'FY27 Q4', period_label: 'FY27 Q4', pipeline_id: 'new_business', pipeline_label: 'New Business', metric: 'closed_won', metric_label: 'Closed won', unit: '$' },
      team_target: { effective: 5_000_000, formatted: '$5,000,000', provenance_label: 'Confirmed · v3', version: 3 },
      viewer_quota: { amount: 1_200_000, formatted: '$1,200,000', source: 'drawer' },
      viewer_name: 'Maya Chen',
    },
  });
  assert.equal(drawer.getState().isStrictViewer, true);
  assert.equal(split.classList.contains('is-viewer'), true);
  assert.equal(side.hasAttribute('inert'), false);
  assert.equal(mount.querySelector('.foot'), null);
  assert.equal(mount.querySelector('.history'), null);
  assert.match(mount.querySelector('.mast').textContent, /View only/);
  assert.equal(mount.querySelector('.private').classList.contains('single'), false);
  assert.match(mount.querySelector('.private').textContent, /Team target\$5,000,000/);
  assert.match(mount.querySelector('.private').textContent, /Your quota\$1,200,000/);
  assert.match(mount.querySelector('.viewerBottom').textContent, /Only your own quota is visible\./);
  assert.match(mount.querySelector('.viewerBottom').textContent, /Maya Chen/);

  // Scoped viewer (team_target: null) omits Team target column completely
  await drawer.open({
    initialPayload: {
      can_edit: false,
      view_only: true,
      demo_public: false,
      package_name: 'sales_analytics',
      active: { period: 'FY27 Q4', period_label: 'FY27 Q4', pipeline_id: 'new_business', pipeline_label: 'New Business', metric: 'closed_won', metric_label: 'Closed won', unit: '$' },
      team_target: null,
      viewer_quota: { amount: 1_200_000, formatted: '$1,200,000', source: 'drawer' },
      viewer_name: 'Maya Chen',
    },
  });
  assert.equal(mount.querySelector('.private').classList.contains('single'), true);
  assert.doesNotMatch(mount.querySelector('.private').textContent, /Team target/);
  assert.match(mount.querySelector('.private').textContent, /Your quota\$1,200,000/);

  drawer.destroy();
});

test('Public /demo mode (demo_public: true): full read-only showcase, every write triggers guardrail with zero save/send calls', async () => {
  const { doc, mount, copied } = makeDom();
  const guardrails = [];
  let saveCalls = 0;
  let sendCalls = 0;

  const drawer = createGoalsDrawer(doc, mount, {
    onDemoGuardrail: (reason) => guardrails.push(reason),
    saveSlice: async () => { saveCalls++; return { ok: true }; },
    sendMessage: async () => { sendCalls++; return { delivery: 'sent' }; },
  });

  await drawer.open({
    initialPayload: makeRepsPayload({ can_edit: false, view_only: true, demo_public: true }),
    focus: 'reps',
  });
  assert.equal(drawer.getState().isDemo, true);
  assert.equal(drawer.getState().canEdit, false);
  assert.match(mount.querySelector('.mast').textContent, /Demo · View only/);
  assert.ok(mount.querySelector('.demoBar'));

  // Inputs are readOnly; typing triggers demo guardrail
  const teamInp = mount.querySelector('.num.big');
  assert.equal(teamInp.readOnly, true);
  fire(teamInp, 'keydown', { key: '9' });
  assert.equal(guardrails.at(-1), 'edit_input');

  // Clear rep, Save, Cmd+Enter, Bulk edit, Add target, Restore all trigger guardrail, never save/send
  mount.querySelector('[aria-label="Clear Maya Chen"]').click();
  assert.equal(guardrails.at(-1), 'clear_rep');

  mount.querySelector('.save').click();
  assert.equal(guardrails.at(-1), 'save');

  fire(doc, 'keydown', { key: 'Enter', ctrlKey: true });
  assert.equal(guardrails.at(-1), 'save');

  const [csvBtn, bulkBtn] = mount.querySelectorAll('.foot .quiet');
  csvBtn.click(); // Copy CSV IS allowed in demo!
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(copied.length, 1);

  bulkBtn.click();
  assert.equal(guardrails.at(-1), 'bulk_edit');

  // Inspect Other slices & History are allowed; Add target & Restore trigger guardrail
  mount.querySelectorAll('.fold')[1].click();
  mount.querySelector('.add').click();
  assert.equal(guardrails.at(-1), 'add_target');

  mount.querySelector('.history').click();
  assert.equal(drawer.getState().subview, 'history');
  mount.querySelector('.version.row .link').click();
  assert.equal(guardrails.at(-1), 'restore_version');

  assert.equal(saveCalls, 0);
  assert.equal(sendCalls, 0);
  drawer.destroy();
});

test('Bulk edit copy-only fallback, Escape subview/guard unwind, non-additive metric view, and clean no-op Save', async () => {
  const { doc, mount, copied } = makeDom();
  const drawer = createGoalsDrawer(doc, mount, { toastDurationMs: 10 });

  // Open non-additive metric view (Win rate %) — must NOT show rep reconciliation or sum reps
  await drawer.open({
    initialPayload: makeOwnerPayload({
      active: { metric: 'win_rate', metric_label: 'Win rate', unit: '%', is_additive: false, max_value: 100 },
      hero: {
        label: 'Win rate target',
        explicit_target: 31,
        effective_target: 31,
        is_sample: false,
        provenance: { kind: 'confirmed', label: 'Confirmed · v3', is_confirmed: true },
        actual: { value: 29.4, verb: 'actual' },
        reconciliation: { mode: 'none', assigned_count: 0, assigned_sum: null },
      },
    }),
  });
  assert.equal(mount.querySelector('.num.big').value, '31%');
  assert.equal(mount.querySelector('.recon').textContent, '');

  // Without sendMessage option, Bulk edit primary button is "Copy prompt"
  mount.querySelectorAll('.foot .quiet')[1].click();
  assert.equal(drawer.getState().subview, 'bulk');
  const primaryBtn = mount.querySelector('.body .primary');
  assert.match(primaryBtn.textContent, /Copy prompt/);
  primaryBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(copied.length, 1);
  assert.match(copied[0], /Focus on Win rate\./);

  // Escape unwinds bulk -> team; second Escape on clean team closes drawer
  fire(doc, 'keydown', { key: 'Escape' });
  assert.equal(drawer.getState().subview, 'team');
  assert.equal(drawer.isOpen(), true);

  // Clicking Save when clean with confirmed target closes and toasts "Goals are up to date"
  mount.querySelector('.save').click();
  assert.equal(drawer.isOpen(), false);
  assert.match(doc.querySelector('.fo-gd-toast').textContent, /Goals are up to date/);

  // Reopen, dirty field, press Escape -> opens guard, press Escape again -> Keep editing
  await drawer.open({ initialPayload: makeOwnerPayload() });
  setInput(mount.querySelector('.num.big'), '5.1m');
  fire(doc, 'keydown', { key: 'Escape' });
  assert.ok(mount.querySelector('.foot.guard'));
  fire(doc, 'keydown', { key: 'Escape' });
  assert.equal(mount.querySelector('.foot.guard'), null);
  assert.equal(drawer.isOpen(), true);

  drawer.destroy();
});

test('Theme toggle, load error retry, and static zero-innerHTML / strict CSP security invariants', async () => {
  const { doc, mount } = makeDom();
  let attempts = 0;
  const drawer = createGoalsDrawer(doc, mount, {
    fetchDrawer: async () => {
      attempts++;
      if (attempts === 1) throw new Error('Backend timeout');
      return makeOwnerPayload();
    },
  });

  drawer.setTheme('dark');
  assert.equal(mount.getAttribute('data-theme'), 'dark');
  await drawer.open();
  assert.match(mount.querySelector('.errbar').textContent, /Backend timeout/);
  mount.querySelector('.errbar .link').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(mount.querySelector('.num.big').value, '$5,000,000');

  drawer.destroy();
  assert.equal(drawer.isOpen(), false);

  // Static security & contract checks on source files
  const jsSrc = readFileSync(new URL('./goals-drawer.js', import.meta.url), 'utf8');
  const cssSrc = readFileSync(new URL('../design-system/goals-drawer.css', import.meta.url), 'utf8');
  for (let i = 0; i < 20; i++) assert.ok(cssSrc.includes(`.gd-i-${i} path`), `Missing CSS icon path .gd-i-${i}`);
  for (const forbidden of [
    'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'fetch(', 'eval(', 'new Function',
    'XMLHttpRequest', 'WebSocket', 'sendBeacon', 'allow-same-origin',
    'forkops:open_goals', 'openGoalsSheet', 'goals_worksheet_url', 'get_goals_worksheet_url',
    '</script', '</style',
  ]) {
    assert.equal(jsSrc.includes(forbidden), false, `goals-drawer.js must not contain ${forbidden}`);
    assert.equal(cssSrc.includes(forbidden), false, `goals-drawer.css must not contain ${forbidden}`);
  }
  assert.equal(changeKey('FY27 Q4', 'nb', 'closed_won').split('\u001f').length, 6);
});

test('PR 4 regressions: clean reopen loading state, HubSpot live revert/pill accuracy, and sample placeholder auto-sum', async () => {
  // 1) Reopen after close shows .loading while fetchDrawer is pending (no stale data / empty base flash)
  const { doc, mount } = makeDom();
  let resolveFetch = null;
  let fetchCount = 0;
  const drawer = createGoalsDrawer(doc, mount, {
    fetchDrawer: () => {
      fetchCount++;
      if (fetchCount === 1) return Promise.resolve(makeOwnerPayload({ can_edit: false, demo_public: true }));
      return new Promise((r) => { resolveFetch = r; });
    },
  });
  await drawer.open();
  assert.equal(drawer.getState().isDemo, true);
  drawer.close();
  assert.equal(drawer.isOpen(), false);

  const pendingOpen = drawer.open();
  assert.ok(mount.querySelector('.loading'), 'Reopen must render .loading while fetchDrawer is in flight');
  assert.equal(mount.querySelector('.num.big'), null, 'Reopen must not flash stale inputs with empty base');
  assert.equal(drawer.getState().isDemo, false, 'Stale demo flag must be cleared on close');
  resolveFetch(makeOwnerPayload());
  await pendingOpen;
  assert.equal(mount.querySelector('.num.big').value, '$5,000,000');
  drawer.destroy();

  // 2) HubSpot edge cases: live edit of raw HubSpot row + × reverts to HubSpot; reverting override then retyping old override hides HubSpot pill
  const d2 = makeDom();
  const dr2 = createGoalsDrawer(d2.doc, d2.mount);
  await dr2.open({
    initialPayload: makeOwnerPayload({
      owners: [
        { owner_id: '2', email: 'jordan@acme.com', display_name: 'Jordan Patel', prior_q_actual: 1120000, quota: 1150000, source: 'hubspot', has_hubspot_default: true, hubspot_amount: 1150000, is_active_default: true },
        { owner_id: '5', email: 'override@acme.com', display_name: 'Sam Override', prior_q_actual: 900000, quota: 1300000, source: 'manual', has_hubspot_default: true, hubspot_amount: 1150000, is_active_default: true },
      ],
    }),
    expanded: 'reps',
  });
  // Edit raw HubSpot row (Jordan) to $1.4M without saving, then click × -> MUST revert to HubSpot ($1.15M, revert_to_hubspot), not tombstone
  const jInp = d2.mount.querySelector('[aria-label="Jordan Patel quota"]');
  setInput(jInp, '1.4M');
  d2.mount.querySelector('[aria-label="Clear Jordan Patel"]').click();
  const jStage = dr2.getState().staged.find((c) => c.dimension_value === 'jordan@acme.com');
  assert.equal(jStage.clear_mode, 'revert_to_hubspot');
  assert.equal(d2.mount.querySelector('[aria-label="Jordan Patel quota"]').value, '$1,150,000');

  // Revert saved manual override (Sam: $1.3M -> HubSpot $1.15M), then type old override ($1.3M) back -> HubSpot pill must hide
  d2.mount.querySelector('[aria-label="Clear Sam Override"]').click();
  const sRow = [...d2.mount.querySelectorAll('.rep.row')].find((r) => r.textContent.includes('Sam Override'));
  const sPill = sRow.querySelector('.import');
  assert.ok(sPill && !sPill.hidden, 'HubSpot pill visible after reverting override to HubSpot');
  setInput(d2.mount.querySelector('[aria-label="Sam Override quota"]'), '1.3M');
  assert.equal(sPill.hidden, true, 'Typing old manual override back must hide HubSpot pill');
  dr2.destroy();

  // 3) Sample team placeholder switches from $5,000,000 to Auto-sum once a rep quota sets eff != null
  const d3 = makeDom();
  const dr3 = createGoalsDrawer(d3.doc, d3.mount);
  await dr3.open({
    initialPayload: makeOwnerPayload({
      hero: { explicit_target: null, effective_target: null, is_sample: true, sample_target: 5000000, actual: { value: 2100000, verb: 'won' } },
      owners: [{ owner_id: '1', email: 'maya@acme.com', display_name: 'Maya Chen', prior_q_actual: 900000, quota: null, source: 'none', has_hubspot_default: false, is_active_default: true }],
    }),
    expanded: 'reps',
  });
  assert.equal(d3.mount.querySelector('.num.big').placeholder, '$5,000,000');
  setInput(d3.mount.querySelector('[aria-label="Maya Chen quota"]'), '1.2M');
  assert.equal(d3.mount.querySelector('.source').textContent, 'Sum of quotas');
  assert.equal(d3.mount.querySelector('.num.big').placeholder, 'Auto-sum');
  dr3.destroy();

  // 4) v1.1.1: Org quotas & Rep quotas render modern .fo-av--sm avatars, split Name/Segment cleanly, and wire Manage team link
  const d4 = makeDom();
  let teamClicks = 0;
  const dr4 = createGoalsDrawer(d4.doc, d4.mount, {
    canOpenTeam: () => true,
    onOpenTeam: () => { teamClicks += 1; },
  });
  await dr4.open({
    initialPayload: makeOwnerPayload({
      supports_hierarchy: true,
      hierarchy: {
        mode: 'multi_layer',
        program_slug: 'default',
        nodes: [{
          node_id: 'n1', node_key: 'vp_comm', parent_node_key: null,
          display_name: 'Ellis Park · Commercial & Strategic', role_label: 'VP',
          node_type: 'manager', explicit_target: 2600000, auto_sum: 1200000, effective_target: 2600000, buffer_delta: 1400000,
          children: [{
            node_id: 'n2', node_key: 'rep_1', parent_node_key: 'vp_comm',
            display_name: 'Maya Chen', role_label: 'AE', node_type: 'rep', owner_email: 'maya@acme.com',
            explicit_target: 1200000, auto_sum: null, effective_target: 1200000, buffer_delta: null, children: [],
          }],
        }],
      },
    }),
  });
  assert.equal(d4.mount.querySelector('.nodeLabel .fo-av--sm .fo-av-t')?.textContent, 'EP');
  assert.equal(d4.mount.querySelector('.nodeTxt > span:first-child')?.textContent, 'Ellis Park');
  assert.equal(d4.mount.querySelector('.nodeTxt .small')?.textContent, 'Commercial & Strategic');
  const mBtn = [...d4.mount.querySelectorAll('.treeHead button')].find((b) => b.textContent.includes('Manage team'));
  assert.ok(mBtn, 'Manage team button must appear in Org quotas header when canOpenTeam() is true');
  mBtn.click();
  assert.equal(teamClicks, 1);
  assert.equal(dr4.isOpen(), false, 'Clicking Manage team must close clean drawer and open Team view');
  dr4.destroy();
});

test('Goals Drawer: collapsible 3-month breakdown in Quarterly view (live rollup & save) + native Monthly mode', async () => {
  const { doc, mount } = makeDom();
  const fetches = [];
  const saves = [];
  const qPayload = makeOwnerPayload({
    active: { period: 'FY27 Q4', period_label: 'FY27 Q4', period_unit: 'quarter' },
    catalogs: {
      periods: [
        { period: 'FY27 Q3', label: 'FY27 Q3', unit: 'quarter', group: 'Quarters' },
        { period: 'FY27 Q4', label: 'FY27 Q4', unit: 'quarter', group: 'Quarters' },
        { period: 'FY28 Q1', label: 'FY28 Q1', unit: 'quarter', group: 'Quarters' },
        { period: 'FY27 Nov', label: 'FY27 Nov', unit: 'month', group: 'FY27 Q4 months' },
        { period: 'FY27 Dec', label: 'FY27 Dec', unit: 'month', group: 'FY27 Q4 months' },
        { period: 'FY27 Jan', label: 'FY27 Jan', unit: 'month', group: 'FY27 Q4 months' },
      ],
    },
    hero: { explicit_target: null, effective_target: null, is_sample: false, provenance: { kind: 'none', label: 'No target', is_confirmed: false }, actual: { value: 2100000, verb: 'won' } },
    monthly_breakdown: {
      quarter: 'FY27 Q4',
      set_count: 0,
      monthly_sum: null,
      rolls_up_to_quarter: false,
      months: [
        { period: 'FY27 Nov', label: 'Nov', full_label: 'FY27 Nov', explicit_target: null, effective_target: null, actual: 900000, actual_verb: 'won', has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false, provenance: { kind: 'none', label: 'No target' } },
        { period: 'FY27 Dec', label: 'Dec', full_label: 'FY27 Dec', explicit_target: null, effective_target: null, actual: 1200000, actual_verb: 'won', has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false, provenance: { kind: 'none', label: 'No target' } },
        { period: 'FY27 Jan', label: 'Jan', full_label: 'FY27 Jan', explicit_target: null, effective_target: null, actual: 0, actual_verb: 'won', has_hubspot_default: false, hubspot_amount: null, is_tombstoned: false, provenance: { kind: 'none', label: 'No target' } },
      ],
    },
  });
  const mPayload = makeOwnerPayload({
    active: { period: 'FY27 Dec', period_label: 'FY27 Dec', period_unit: 'month', enclosing_quarter: 'FY27 Q4', next_period: 'FY27 Jan', next_period_label: 'FY27 Jan' },
    next_quarter: { period: 'FY27 Jan', period_label: 'FY27 Jan', explicit_target: 1800000, effective_target: 1800000, provenance: { kind: 'confirmed', label: 'Confirmed · v2', is_confirmed: true } },
    monthly_breakdown: null,
    catalogs: {
      periods: [
        { period: 'FY27 Nov', label: 'FY27 Nov', unit: 'month', group: 'Months' },
        { period: 'FY27 Dec', label: 'FY27 Dec', unit: 'month', group: 'Months' },
        { period: 'FY27 Jan', label: 'FY27 Jan', unit: 'month', group: 'Months' },
        { period: 'FY27 Q4', label: 'FY27 Q4', unit: 'quarter', group: 'Quarter' },
      ],
    },
  });

  const drawer = createGoalsDrawer(doc, mount, {
    fetchDrawer: async (r) => { fetches.push(r); return r.period === 'FY27 Dec' ? mPayload : qPayload; },
    saveSlice: async (b) => { saves.push(b); return { ok: true, version: 5, drawer: qPayload }; },
  });
  await drawer.open({ initialPayload: qPayload });

  // 1. Period select groups Quarters & FY27 Q4 months via <optgroup>
  const optgroups = [...mount.querySelectorAll('.contexts select optgroup')].map((g) => g.getAttribute('label'));
  assert.deepEqual(optgroups, ['Quarters', 'FY27 Q4 months']);

  // 2. Collapsible Monthly breakdown fold starts collapsed with "Optional" summary
  const moFoldBtn = [...mount.querySelectorAll('.fold')].find((b) => b.textContent.includes('Monthly breakdown'));
  assert.ok(moFoldBtn);
  assert.equal(mount.querySelector('.mocount').textContent, 'Optional');
  moFoldBtn.click();

  // 3. Enter all 3 months -> live rollup note + enables Save + sends 3 monthly changes to save_goals_slice
  setInput(mount.querySelector('[aria-label="FY27 Nov target"]'), '1.2M');
  setInput(mount.querySelector('[aria-label="FY27 Dec target"]'), '1.5M');
  setInput(mount.querySelector('[aria-label="FY27 Jan target"]'), '1.8M');
  assert.equal(mount.querySelector('.mocount').textContent, '$4.5M · 3/3 mo');
  assert.match(mount.querySelector('.morecon').textContent, /Rolls up to FY27 Q4/);
  assert.equal(mount.querySelector('.save').disabled, false);

  mount.querySelector('.save').click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(saves.length, 1);
  assert.deepEqual(saves[0].changes.map((c) => [c.period, c.amount]), [
    ['FY27 Nov', 1200000],
    ['FY27 Dec', 1500000],
    ['FY27 Jan', 1800000],
  ]);

  // 4. Native Monthly mode shows "Next month", "Prior mo", omits Monthly breakdown fold, and offers Quarter optgroup
  await drawer.open({ initialPayload: mPayload, expanded: 'reps' });
  assert.match(mount.querySelector('.next').textContent, /Next month/);
  assert.match(mount.querySelector('.columns.rep').textContent, /Prior mo/);
  assert.equal([...mount.querySelectorAll('.fold')].some((b) => b.textContent.includes('Monthly breakdown')), false);
  const mGroups = [...mount.querySelectorAll('.contexts select optgroup')].map((g) => g.getAttribute('label'));
  assert.deepEqual(mGroups, ['Months', 'Quarter']);
  drawer.destroy();
});
