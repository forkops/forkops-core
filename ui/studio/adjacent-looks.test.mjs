import test from 'node:test';
import assert from 'node:assert/strict';
import { parseHTML } from 'linkedom';

import {
  BASE_DATASET_SCHEMAS,
  STARTER_RECIPES,
  applyAdjacentLook,
  getAdjacentLooks,
  promoteNativeCardToBlock,
} from './adjacent-looks.js';
import { renderBlock } from '../viz/index.js';

const EXPECTED_BASE_IDS = [
  'base:pacing',
  'base:pipeline_movement',
  'base:coverage',
  'base:sales_trends',
  'base:where_we_win',
];

const SAMPLE_BASE_ROWS = {
  'base:pacing': [
    { day: 1, date: '2026-10-01', days_remaining: 90, bookings: 50000, won_count: 1, prior_quarter_bookings: 40000, prior_year_bookings: 35000, plan_target: 45000, deal_ids: ['d1'] },
    { day: 15, date: '2026-10-15', days_remaining: 76, bookings: 210000, won_count: 4, prior_quarter_bookings: 185000, prior_year_bookings: 160000, plan_target: 200000, deal_ids: ['d1', 'd2'] },
  ],
  'base:pipeline_movement': [
    { key: 'start', label: 'Start', kind: 'anchor', waterfall_type: 'total', amount: 1000000, signed_amount: 1000000, count: 20, running_start: 0, running_end: 1000000, deal_ids: ['d1'] },
    { key: 'created', label: 'Created', kind: 'inflow', waterfall_type: 'positive', amount: 300000, signed_amount: 300000, count: 6, running_start: 1000000, running_end: 1300000, deal_ids: ['d2'] },
    { key: 'lost', label: 'Closed Lost', kind: 'outflow', waterfall_type: 'negative', amount: 150000, signed_amount: -150000, count: 3, running_start: 1300000, running_end: 1150000, deal_ids: ['d3'] },
    { key: 'end', label: 'Ending', kind: 'anchor', waterfall_type: 'total', amount: 1150000, signed_amount: 1150000, count: 23, running_start: 0, running_end: 1150000, deal_ids: ['d1', 'd2'] },
  ],
  'base:coverage': [
    { rep: 'r1', name: 'Alice', scope: 'rep', quota: 500000, closed_won_to_date: 200000, remaining_quota: 300000, open_pipeline: 1050000, coverage: 3.5, comparison_coverage: 2.8, coverage_delta: 0.7, implied_attainment_pct: 112.0, status: 'on_track', deal_ids: ['d1'] },
    { rep: 'r2', name: 'Bob', scope: 'rep', quota: 500000, closed_won_to_date: 150000, remaining_quota: 350000, open_pipeline: 700000, coverage: 2.0, comparison_coverage: 2.4, coverage_delta: -0.4, implied_attainment_pct: 84.0, status: 'behind', deal_ids: ['d2'] },
  ],
  'base:sales_trends': [
    { quarter: 'FY26 Q4', start: '2025-11-01', end: '2026-01-31', quarter_to_date: false, won_count: 14, won_amount: 700000, average_deal_size: 50000, median_deal_size: 42000, median_cycle_days: 38, deal_ids: ['d1'] },
    { quarter: 'FY27 Q1', start: '2026-02-01', end: '2026-04-30', quarter_to_date: true, won_count: 18, won_amount: 1080000, average_deal_size: 60000, median_deal_size: 48000, median_cycle_days: 34, deal_ids: ['d2'] },
  ],
  'base:where_we_win': [
    { dimension: 'segment', value: 'Enterprise', closed_count: 20, won_count: 9, won_amount: 900000, win_rate_pct: 45.0, dollar_win_rate_pct: 52.0, share_of_won_pct: 60.0, average_deal_size: 100000, median_cycle_days: 48, open_amount: 1200000, open_count: 12, win_rate_delta_pts: 4.5, deal_ids: ['d1'] },
    { dimension: 'segment', value: 'Mid-Market', closed_count: 30, won_count: 10, won_amount: 600000, win_rate_pct: 33.3, dollar_win_rate_pct: 36.0, share_of_won_pct: 40.0, average_deal_size: 60000, median_cycle_days: 29, open_amount: 800000, open_count: 15, win_rate_delta_pts: -1.2, deal_ids: ['d2'] },
  ],
};

test('BASE_DATASET_SCHEMAS matches the 5 canonical Revenue Pulse base datasets and lineage_col', () => {
  assert.deepEqual(Object.keys(BASE_DATASET_SCHEMAS), EXPECTED_BASE_IDS);
  for (const id of EXPECTED_BASE_IDS) {
    const schema = BASE_DATASET_SCHEMAS[id];
    assert.equal(schema.id, id);
    assert.equal(schema.lineage_col, 'deal_ids');
    assert.ok(schema.columns.some((c) => c.name === 'deal_ids' && c.type === 'text[]'));
    assert.equal(schema.default_promotion.dataset, id);
    assert.equal(schema.default_promotion.deal_ids_col, 'deal_ids');
  }
  assert.deepEqual(
    BASE_DATASET_SCHEMAS['base:pacing'].columns.map((c) => c.name),
    ['day', 'date', 'days_remaining', 'bookings', 'won_count', 'prior_quarter_bookings', 'prior_year_bookings', 'plan_target', 'deal_ids'],
  );
  assert.deepEqual(
    BASE_DATASET_SCHEMAS['base:pipeline_movement'].columns.map((c) => c.name),
    ['key', 'label', 'kind', 'waterfall_type', 'amount', 'signed_amount', 'count', 'running_start', 'running_end', 'deal_ids'],
  );
  assert.deepEqual(
    BASE_DATASET_SCHEMAS['base:coverage'].columns.map((c) => c.name),
    ['rep', 'name', 'scope', 'quota', 'closed_won_to_date', 'remaining_quota', 'open_pipeline', 'coverage', 'comparison_coverage', 'coverage_delta', 'implied_attainment_pct', 'status', 'deal_ids'],
  );
  assert.deepEqual(
    BASE_DATASET_SCHEMAS['base:sales_trends'].columns.map((c) => c.name),
    ['quarter', 'start', 'end', 'quarter_to_date', 'won_count', 'won_amount', 'average_deal_size', 'median_deal_size', 'median_cycle_days', 'deal_ids'],
  );
  assert.deepEqual(
    BASE_DATASET_SCHEMAS['base:where_we_win'].columns.map((c) => c.name),
    ['dimension', 'value', 'closed_count', 'won_count', 'won_amount', 'win_rate_pct', 'dollar_win_rate_pct', 'share_of_won_pct', 'average_deal_size', 'median_cycle_days', 'open_amount', 'open_count', 'win_rate_delta_pts', 'deal_ids'],
  );
});

test('STARTER_RECIPES includes both base:* and forkops_query.v_* governed block & view recipes', () => {
  const blockRecipes = STARTER_RECIPES.filter((r) => r.scope === 'block');
  const viewRecipes = STARTER_RECIPES.filter((r) => r.scope === 'view');
  assert.ok(blockRecipes.length >= 8);
  assert.ok(viewRecipes.length >= 2);
  assert.ok(blockRecipes.some((r) => r.block.dataset?.startsWith('base:')));
  assert.ok(blockRecipes.some((r) => r.datasets && Object.values(r.datasets).some((d) => d.sql.includes('forkops_query.v_deals'))));

  // Every SQL recipe must be read-only SELECT using calibrated effective_amount and is_excluded_deal_type
  for (const r of STARTER_RECIPES) {
    const dsMap = r.datasets || r.view?.datasets || {};
    for (const ds of Object.values(dsMap)) {
      assert.equal(ds.kind, 'sql');
      assert.match(ds.sql, /^SELECT\b/i);
      assert.doesNotMatch(ds.sql, /\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE)\b/i);
      if (ds.sql.includes('forkops_query.v_deals')) {
        assert.match(ds.sql, /effective_amount/);
        assert.match(ds.sql, /is_excluded_deal_type/);
      }
    }
  }
});

test('promoteNativeCardToBlock matches Python base_datasets.py 1:1 for all 5 native cards and overrides', () => {
  const expectedDefaults = {
    pacing: { kind: 'area', x: 'day', y: 'bookings', benchmark_col: 'prior_quarter_bookings', format: 'compactMoney' },
    pipeline_movement: { kind: 'waterfall', step_col: 'label', value_col: 'signed_amount', type_col: 'waterfall_type', format: 'compactMoney' },
    coverage: { kind: 'bar', x: 'name', y: 'coverage', orientation: 'horizontal', target: 3.0, format: 'multiple' },
    sales_trends: { kind: 'combo', x: 'quarter', bar_y: 'average_deal_size', line_y: 'median_cycle_days' },
    where_we_win: { kind: 'bar', x: 'value', y: 'win_rate_pct', orientation: 'horizontal', format: 'pct' },
  };

  for (const [metric, exp] of Object.entries(expectedDefaults)) {
    const nativeBlk = { id: `nc_${metric}`, kind: 'native_card', card: `sales_analytics:${metric}`, span: 6, density: 'compact' };
    const promoted = promoteNativeCardToBlock(nativeBlk);
    assert.equal(promoted.id, `nc_${metric}`);
    assert.equal(promoted.span, 6);
    assert.equal(promoted.density, 'compact');
    assert.equal(promoted.dataset, `base:${metric}`);
    assert.equal(promoted.deal_ids_col, 'deal_ids');
    assert.equal(promoted.card, undefined);
    assert.equal(promoted.metric, undefined);
    for (const [k, v] of Object.entries(exp)) assert.equal(promoted[k], v);

    // Promote to table preserves curated columns and lineage
    const tbl = promoteNativeCardToBlock(nativeBlk, 'table', { density: 'spacious' });
    assert.equal(tbl.kind, 'table');
    assert.equal(tbl.dataset, `base:${metric}`);
    assert.equal(tbl.density, 'spacious');
    assert.ok(Array.isArray(tbl.columns) && tbl.columns.length >= 4);
  }

  assert.throws(() => promoteNativeCardToBlock({ id: 'bad', kind: 'native_card', card: 'sales_analytics:nonexistent' }));
});

test('getAdjacentLooks filters visual options strictly by dataset column types', () => {
  // 1. Simple 1-dim + 1-measure schema: offers bar/line/area/funnel/table, NOT geo_map, heatmap, combo, or scatter
  const simpleSchema = {
    columns: [
      { name: 'stage', type: 'text' },
      { name: 'amount', type: 'numeric' },
    ],
  };
  const simpleLooks = getAdjacentLooks({ id: 'b1', kind: 'bar', dataset: 'd', x: 'stage', y: 'amount' }, simpleSchema);
  const simpleKinds = new Set(simpleLooks.visual.map((v) => v.kind));
  assert.equal(simpleKinds.has('bar'), true);
  assert.equal(simpleKinds.has('table'), true);
  assert.equal(simpleKinds.has('funnel'), true);
  assert.equal(simpleKinds.has('geo_map'), false);
  assert.equal(simpleKinds.has('heatmap'), false);
  assert.equal(simpleKinds.has('combo'), false);
  assert.equal(simpleKinds.has('scatter'), false);
  assert.equal(simpleLooks.organization.display.supported, true);
  assert.equal(simpleLooks.formatting.show_values.supported, true);

  // 2. Geo + multi-dim + multi-measure schema unlocks geo_map, heatmap, combo, scatter, dumbbell
  const richSchema = {
    columns: [
      { name: 'state', type: 'text' },
      { name: 'segment', type: 'text' },
      { name: 'won_amount', type: 'numeric' },
      { name: 'win_rate_pct', type: 'numeric' },
    ],
  };
  const richLooks = getAdjacentLooks({ id: 'b2', kind: 'bar', dataset: 'r', x: 'state', y: 'won_amount' }, richSchema);
  const richKinds = new Set(richLooks.visual.map((v) => v.kind));
  assert.equal(richKinds.has('geo_map'), true);
  assert.equal(richKinds.has('heatmap'), true);
  assert.equal(richKinds.has('combo'), true);
  assert.equal(richKinds.has('scatter'), true);
  assert.equal(richKinds.has('dumbbell'), true);

  // 3. native_card offers editorial display modes AND 1-click promoted base:* looks
  const nativeLooks = getAdjacentLooks({ id: 'cov', kind: 'native_card', card: 'sales_analytics:coverage' });
  assert.ok(nativeLooks.visual.some((v) => v.isNative && v.patch?.display === 'both'));
  assert.ok(nativeLooks.visual.some((v) => v.promoteFromNative && v.kind === 'bar' && v.dataset === 'base:coverage'));
  assert.ok(nativeLooks.visual.some((v) => v.promoteFromNative && v.kind === 'dumbbell'));

  // 4. dumbbell preserves its own sort enum
  const dbLooks = getAdjacentLooks({ id: 'db', kind: 'dumbbell', dataset: 'r', category_col: 'state', start_col: 'won_amount', end_col: 'win_rate_pct' }, richSchema);
  assert.deepEqual(dbLooks.organization.sort.options.map((o) => o.value), ['none', 'delta_desc', 'end_desc']);
});

test('applyAdjacentLook is pure, cleans obsolete fields, and every compatible look renders cleanly at 0ms', () => {
  const { document } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  const root = document.getElementById('root');

  // Test across ALL 5 base:* datasets: every visual look produced by getAdjacentLooks renders via viz/index.js with zero crash!
  for (const dsId of EXPECTED_BASE_IDS) {
    const schema = BASE_DATASET_SCHEMAS[dsId];
    const startBlock = promoteNativeCardToBlock({ id: `blk_${schema.metric}`, kind: 'native_card', card: `sales_analytics:${schema.metric}`, span: 12 });
    const snapshot = JSON.stringify(startBlock);
    const looks = getAdjacentLooks(startBlock, schema);
    assert.ok(looks.visual.length >= 5, `Expected >=5 adjacent looks for ${dsId}`);

    for (const vis of looks.visual) {
      const next = applyAdjacentLook(startBlock, vis, schema);
      // Pure: original block never mutated
      assert.equal(JSON.stringify(startBlock), snapshot);
      assert.equal(next.kind, vis.kind);
      assert.equal(next.dataset, dsId);

      // 0ms live preview render check via exact shared viz engine!
      root.replaceChildren();
      const card = renderBlock(root, next, {
        datasets: {
          [dsId]: {
            columns: schema.columns.map((c) => c.name),
            column_types: schema.columns.map((c) => c.type),
            rows: SAMPLE_BASE_ROWS[dsId],
            lineage_col: 'deal_ids',
          },
        },
      });
      assert.ok(card.querySelector('.fv-body').childElementCount > 0, `Expected rendered DOM for ${dsId} -> ${vis.id}`);
    }
  }

  // Test native_card promotion through applyAdjacentLook
  const nc = { id: 'nc_cov', kind: 'native_card', card: 'sales_analytics:coverage', span: 12 };
  const promoted = applyAdjacentLook(nc, { kind: 'bar', variant: 'bullet', promoteFromNative: true });
  assert.equal(promoted.kind, 'bar');
  assert.equal(promoted.dataset, 'base:coverage');
  assert.equal(promoted.variant, 'bullet');
  assert.equal(promoted.orientation, 'horizontal');
  assert.equal(promoted.card, undefined);

  // Test formatting / organization patches normalize defaults cleanly
  const styled = applyAdjacentLook(promoted, { density: 'compact', display: 'both', show_values: true, number_format: 'exact', sort: 'value_desc' }, BASE_DATASET_SCHEMAS['base:coverage']);
  assert.equal(styled.density, 'compact');
  assert.equal(styled.display, 'both');
  assert.equal(styled.show_values, true);
  assert.equal(styled.number_format, 'exact');
  assert.equal(styled.sort, 'value_desc');

  const reset = applyAdjacentLook(styled, { density: 'comfortable', display: 'chart', number_format: 'auto', sort: 'none', variant: 'default' }, BASE_DATASET_SCHEMAS['base:coverage']);
  assert.equal(reset.density, undefined);
  assert.equal(reset.display, undefined);
  assert.equal(reset.number_format, undefined);
  assert.equal(reset.sort, undefined);
  assert.equal(reset.variant, undefined);

  // US State Heatmap starter recipe exists and binds geo_map cleanly to us_state_bookings
  const usMap = STARTER_RECIPES.find((r) => r.id === 'sql_us_state_map');
  assert.ok(usMap, 'Expected sql_us_state_map in STARTER_RECIPES');
  assert.equal(usMap.block.kind, 'geo_map');
  assert.equal(usMap.block.map, 'us_states');
  assert.equal(usMap.block.region_col, 'state');
  assert.match(usMap.datasets.us_state_bookings.sql, /company_state_code/);
});
