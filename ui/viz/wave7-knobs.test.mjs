import test from 'node:test';
import assert from 'node:assert/strict';
import { gzipSync } from 'node:zlib';
import { parseHTML } from 'linkedom';

import { renderBlock, renderBlocksGrid } from './index.js';
import { resolveFormat } from './dom.js';
import { validatePackageV2Payload } from '../package-v2-payload.js';
import { renderPackageV2 } from '../package-v2-shell.js';

function makeHost() {
  const { document, window } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return { document, window, root: document.getElementById('root') };
}

function packMeta(payload) {
  return {
    package_v2_payload: {
      encoding: 'gzip+base64',
      data: gzipSync(Buffer.from(JSON.stringify(payload), 'utf8')).toString('base64'),
    },
  };
}

const SEG_DS = {
  columns: ['segment', 'region', 'amount', 'win_rate_pct', 'deal_ids'],
  column_types: ['text', 'text', 'numeric', 'numeric', 'text[]'],
  rows: [
    { segment: 'Mid-Market', region: 'West', amount: 420000, win_rate_pct: 32.5, deal_ids: ['d2'] },
    { segment: 'Enterprise', region: 'East', amount: 1250000, win_rate_pct: 41.2, deal_ids: ['d1'] },
    { segment: 'SMB', region: 'West', amount: 180000, win_rate_pct: 24.8, deal_ids: ['d3'] },
  ],
  lineage_col: 'deal_ids',
};

const TREND_DS = {
  columns: ['quarter', 'series', 'revenue'],
  column_types: ['text', 'text', 'numeric'],
  rows: [
    { quarter: 'Q1', series: 'New', revenue: 300000 },
    { quarter: 'Q1', series: 'Expand', revenue: 100000 },
    { quarter: 'Q2', series: 'New', revenue: 450000 },
    { quarter: 'Q2', series: 'Expand', revenue: 150000 },
    { quarter: 'Q3', series: 'New', revenue: 520000 },
    { quarter: 'Q3', series: 'Expand', revenue: 200000 },
  ],
};

test('Wave 7 knob: density applies fv-density-compact and fv-density-spacious on .fv-block', () => {
  const { root } = makeHost();
  const c1 = renderBlock(root, { id: 'b_cmp', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', density: 'compact' }, { datasets: { seg: SEG_DS } });
  const c2 = renderBlock(root, { id: 'b_spa', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', density: 'spacious' }, { datasets: { seg: SEG_DS } });
  const c3 = renderBlock(root, { id: 'b_def', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', density: 'comfortable' }, { datasets: { seg: SEG_DS } });
  assert.equal(c1.classList.contains('fv-density-compact'), true);
  assert.equal(c1.getAttribute('data-density'), 'compact');
  assert.equal(c2.classList.contains('fv-density-spacious'), true);
  assert.equal(c2.getAttribute('data-density'), 'spacious');
  assert.equal(c3.classList.contains('fv-density-compact'), false);
  assert.equal(c3.classList.contains('fv-density-spacious'), false);
});

test('Wave 7 knob: display (chart | table | both) renders companion/replacement table over identical filtered rows', () => {
  const { root } = makeHost();
  const view = {
    local_controls: [
      { id: 'reg', label: 'Region', type: 'pills', field: 'region', default: 'all', options: [{ value: 'all', label: 'All' }, { value: 'West', label: 'West' }] },
    ],
    blocks: [
      { id: 'b_chart', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', display: 'chart', filter_by: ['region'] },
      { id: 'b_table', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', display: 'table', sort: 'value_desc', filter_by: ['region'] },
      { id: 'b_both', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', display: 'both', sort: 'value_desc', filter_by: ['region'] },
    ],
  };
  renderBlocksGrid(root, view, { datasets: { seg: SEG_DS } });

  const bChart = root.querySelector('[data-block-id="b_chart"]');
  const bTable = root.querySelector('[data-block-id="b_table"]');
  const bBoth = root.querySelector('[data-block-id="b_both"]');

  assert.ok(bChart.querySelector('svg.fv-svg'));
  assert.equal(bChart.querySelector('table.fv-table'), null);

  assert.equal(bTable.querySelector('svg.fv-svg'), null);
  assert.ok(bTable.querySelector('table.fv-table'));
  assert.equal(bTable.querySelectorAll('tbody tr').length, 3);
  // Lineage deal_ids column is excluded from companion table headers
  const headers = [...bTable.querySelectorAll('thead th')].map((th) => th.textContent.toLowerCase());
  assert.equal(headers.some((h) => h.includes('deal_ids')), false);
  // Sorted value_desc -> Enterprise ($1,250,000) first
  assert.match(bTable.querySelector('tbody tr td').textContent, /Enterprise/);

  assert.ok(bBoth.querySelector('.fv-chart-slot svg.fv-svg'));
  assert.ok(bBoth.querySelector('.fv-companion-table table.fv-table'));
  assert.equal(bBoth.querySelectorAll('.fv-companion-table tbody tr').length, 3);

  // Clicking local_control 'West' filters BOTH chart and companion table identically!
  const westBtn = [...root.querySelectorAll('.fv-controls button')].find((b) => b.textContent === 'West');
  westBtn.click();
  assert.equal(bBoth.querySelectorAll('.fv-chart-slot svg rect').length, 2);
  assert.equal(bBoth.querySelectorAll('.fv-companion-table tbody tr').length, 2);
  assert.equal(bTable.querySelectorAll('tbody tr').length, 2);
});

test('Wave 7 knob: sort works on bar, funnel, heatmap, and table (string enum + {field, dir})', () => {
  const { root } = makeHost();

  // 1. bar value_desc vs value_asc vs label_asc
  const bDesc = renderBlock(root, { id: 'bd', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', orientation: 'horizontal', sort: 'value_desc' }, { datasets: { seg: SEG_DS } });
  const descLbls = [...bDesc.querySelectorAll('text.fv-label-text')].map((n) => n.textContent);
  assert.deepEqual(descLbls, ['Enterprise', 'Mid-Market', 'SMB']);

  const bAsc = renderBlock(root, { id: 'ba', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', orientation: 'horizontal', sort: 'value_asc' }, { datasets: { seg: SEG_DS } });
  const ascLbls = [...bAsc.querySelectorAll('text.fv-label-text')].map((n) => n.textContent);
  assert.deepEqual(ascLbls, ['SMB', 'Mid-Market', 'Enterprise']);

  const bLbl = renderBlock(root, { id: 'bl', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', orientation: 'horizontal', sort: 'label_desc' }, { datasets: { seg: SEG_DS } });
  assert.deepEqual([...bLbl.querySelectorAll('text.fv-label-text')].map((n) => n.textContent), ['SMB', 'Mid-Market', 'Enterprise']);

  // 2. funnel sort overrides order_col
  const fDs = {
    columns: ['stage', 'ord', 'amt'],
    column_types: ['text', 'integer', 'numeric'],
    rows: [
      { stage: 'Qualified', ord: 1, amt: 500 },
      { stage: 'Proposal', ord: 2, amt: 200 },
      { stage: 'Negotiation', ord: 3, amt: 350 },
    ],
  };
  const fSorted = renderBlock(root, { id: 'fs', kind: 'funnel', dataset: 'f', stage_col: 'stage', order_col: 'ord', value_col: 'amt', sort: 'value_desc' }, { datasets: { f: fDs } });
  assert.deepEqual([...fSorted.querySelectorAll('text.fv-label-text')].map((n) => n.textContent), ['Qualified', 'Negotiation', 'Proposal']);

  // 3. heatmap sort by value_desc and label_asc
  const hDs = {
    columns: ['q', 'rep', 'val'],
    column_types: ['text', 'text', 'numeric'],
    rows: [
      { q: 'Q1', rep: 'Zoe', val: 10 },
      { q: 'Q1', rep: 'Ada', val: 50 },
      { q: 'Q1', rep: 'Ben', val: 30 },
    ],
  };
  const hVal = renderBlock(root, { id: 'hv', kind: 'heatmap', dataset: 'h', x: 'q', y: 'rep', value_col: 'val', sort: 'value_desc' }, { datasets: { h: hDs } });
  assert.deepEqual([...hVal.querySelectorAll('text.fv-label-text')].map((n) => n.textContent), ['Ada', 'Ben', 'Zoe']);

  const hLbl = renderBlock(root, { id: 'hl', kind: 'heatmap', dataset: 'h', x: 'q', y: 'rep', value_col: 'val', sort: 'label_desc' }, { datasets: { h: hDs } });
  assert.deepEqual([...hLbl.querySelectorAll('text.fv-label-text')].map((n) => n.textContent), ['Zoe', 'Ben', 'Ada']);

  // 4. table sort with {field, dir}
  const tObj = renderBlock(root, { id: 'to', kind: 'table', dataset: 'seg', sort: { field: 'win_rate_pct', dir: 'asc' } }, { datasets: { seg: SEG_DS } });
  assert.equal(tObj.querySelector('th[aria-sort="ascending"]').textContent.includes('win rate'), true);
  assert.equal(tObj.querySelector('tbody tr td').textContent, 'SMB');
});

test('Wave 7 knob: show_values controls SVG data labels on bar, line, area, waterfall, funnel, and heatmap', () => {
  const { root } = makeHost();

  // bar show_values: false suppresses horizontal labels; true forces grouped vertical labels
  const bOff = renderBlock(root, { id: 'boff', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', orientation: 'horizontal', show_values: false }, { datasets: { seg: SEG_DS } });
  assert.equal(bOff.querySelectorAll('[data-value-label="true"]').length, 0);

  const bOn = renderBlock(root, { id: 'bon', kind: 'bar', dataset: 'tr', x: 'quarter', y: 'revenue', series: 'series', orientation: 'vertical', show_values: true }, { datasets: { tr: TREND_DS } });
  assert.equal(bOn.querySelectorAll('[data-value-label="true"]').length, 6);

  // line & area show_values
  const lOff = renderBlock(root, { id: 'loff', kind: 'line', dataset: 'seg', x: 'segment', y: 'amount' }, { datasets: { seg: SEG_DS } });
  assert.equal(lOff.querySelectorAll('[data-value-label="true"]').length, 0);

  const aOn = renderBlock(root, { id: 'aon', kind: 'area', dataset: 'seg', x: 'segment', y: 'amount', show_values: true }, { datasets: { seg: SEG_DS } });
  assert.equal(aOn.querySelectorAll('[data-value-label="true"]').length, 3);

  // waterfall show_values: false hides labels; true shows even with 16 narrow steps
  const wfRows = Array.from({ length: 16 }, (_, i) => ({ step: `S${i + 1}`, amt: i === 0 || i === 15 ? 100 : 10, st: i === 0 || i === 15 ? 'total' : 'positive' }));
  const wfOn = renderBlock(root, { id: 'wfon', kind: 'waterfall', dataset: 'wf', step_col: 'step', value_col: 'amt', type_col: 'st', show_values: true }, { datasets: { wf: { rows: wfRows } } });
  assert.equal(wfOn.querySelectorAll('[data-value-label="true"]').length, 16);

  const wfOff = renderBlock(root, { id: 'wfoff', kind: 'waterfall', dataset: 'wf', step_col: 'step', value_col: 'amt', type_col: 'st', show_values: false }, { datasets: { wf: { rows: wfRows } } });
  assert.equal(wfOff.querySelectorAll('[data-value-label="true"]').length, 0);

  // funnel show_values: false
  const fOff = renderBlock(root, { id: 'foff', kind: 'funnel', dataset: 'seg', stage_col: 'segment', value_col: 'amount', show_values: false }, { datasets: { seg: SEG_DS } });
  assert.equal(fOff.querySelectorAll('[data-value-label="true"]').length, 0);

  // heatmap show_values: false
  const hOff = renderBlock(root, { id: 'hoff', kind: 'heatmap', dataset: 'tr', x: 'quarter', y: 'series', value_col: 'revenue', show_values: false }, { datasets: { tr: TREND_DS } });
  assert.equal(hOff.querySelectorAll('[data-value-label="true"]').length, 0);
});

test('Wave 7 knob: number_format resolves auto, compact, exact, percent, and integer cleanly', () => {
  const ds = { colMap: new Map([['amount', 'numeric'], ['deals', 'integer']]) };
  assert.equal(resolveFormat({ number_format: 'auto' }, 'amount', ds), 'money');
  assert.equal(resolveFormat({ number_format: 'compact' }, 'amount', ds), 'compactMoney');
  assert.equal(resolveFormat({ number_format: 'compact' }, 'deals', ds), 'compactNumber');
  assert.equal(resolveFormat({ format: 'compactMoney', number_format: 'exact' }, 'amount', ds), 'money');
  assert.equal(resolveFormat({ number_format: 'percent' }, 'amount', ds), 'pct');
  assert.equal(resolveFormat({ number_format: 'integer' }, 'amount', ds), 'integer');

  const { root } = makeHost();
  const bCompact = renderBlock(root, { id: 'nc', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', orientation: 'horizontal', number_format: 'compact' }, { datasets: { seg: SEG_DS } });
  const cTexts = [...bCompact.querySelectorAll('[data-value-label="true"]')].map((n) => n.textContent);
  assert.ok(cTexts.some((t) => t.includes('$1.25M')), `Expected compact $1.25M in ${JSON.stringify(cTexts)}`);

  const bExact = renderBlock(root, { id: 'ne', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', format: 'compactMoney', orientation: 'horizontal', number_format: 'exact' }, { datasets: { seg: SEG_DS } });
  const eTexts = [...bExact.querySelectorAll('[data-value-label="true"]')].map((n) => n.textContent);
  assert.ok(eTexts.some((t) => t.includes('$1,250,000')), `Expected exact $1,250,000 in ${JSON.stringify(eTexts)}`);
});

test('Wave 7 knob: variant maps cleanly across bar, line/area, funnel, geo_map, and distribution', () => {
  const { root } = makeHost();

  // bar ranked + bullet + stacked_100
  const bRanked = renderBlock(root, { id: 'vr', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', variant: 'ranked' }, { datasets: { seg: SEG_DS } });
  assert.equal(bRanked.getAttribute('data-variant'), 'ranked');
  assert.deepEqual([...bRanked.querySelectorAll('text.fv-label-text')].map((n) => n.textContent), ['Enterprise', 'Mid-Market', 'SMB']);

  const bBullet = renderBlock(root, { id: 'vb', kind: 'bar', dataset: 'seg', x: 'segment', y: 'amount', variant: 'bullet', target: 1000000 }, { datasets: { seg: SEG_DS } });
  assert.equal(bBullet.querySelectorAll('[data-bullet-track="true"]').length, 3);

  const bPct = renderBlock(root, { id: 'vp', kind: 'bar', dataset: 'tr', x: 'quarter', y: 'revenue', series: 'series', variant: 'stacked_100' }, { datasets: { tr: TREND_DS } });
  assert.ok([...bPct.querySelectorAll('text.fv-axis-text')].some((t) => t.textContent === '100%'));

  // line stepped & smooth + area stacked
  const lStep = renderBlock(root, { id: 'ls', kind: 'line', dataset: 'seg', x: 'segment', y: 'amount', variant: 'stepped' }, { datasets: { seg: SEG_DS } });
  assert.match(lStep.querySelector('path[fill="none"]').getAttribute('d'), /H\d+V\d+/);

  const lSmooth = renderBlock(root, { id: 'lm', kind: 'line', dataset: 'seg', x: 'segment', y: 'amount', variant: 'smooth' }, { datasets: { seg: SEG_DS } });
  assert.match(lSmooth.querySelector('path[fill="none"]').getAttribute('d'), /C\d+,\d+/);

  const aStack = renderBlock(root, { id: 'as', kind: 'area', dataset: 'tr', x: 'quarter', y: 'revenue', series: 'series', variant: 'stacked' }, { datasets: { tr: TREND_DS } });
  assert.equal(aStack.querySelectorAll('path[fill-opacity]').length, 2);

  // funnel ranked skips connecting trapezoids
  const fRank = renderBlock(root, { id: 'fr', kind: 'funnel', dataset: 'seg', stage_col: 'segment', value_col: 'amount', variant: 'ranked' }, { datasets: { seg: SEG_DS } });
  assert.equal(fRank.querySelectorAll('.fv-funnel-flow').length, 0);

  // geo_map variant hex & albers
  const gDs = { rows: [{ state: 'CA', amount: 500000 }, { state: 'TX', amount: 300000 }] };
  const gHex = renderBlock(root, { id: 'gh', kind: 'geo_map', map: 'us_states', dataset: 'g', region_col: 'state', value_col: 'amount', variant: 'hex' }, { datasets: { g: gDs } });
  assert.equal(gHex.querySelector('button[aria-label="Toggle Hex tile map"]').getAttribute('aria-pressed'), 'true');

  const gAlb = renderBlock(root, { id: 'ga', kind: 'geo_map', map: 'us_states_hex', dataset: 'g', region_col: 'state', value_col: 'amount', variant: 'albers' }, { datasets: { g: gDs } });
  assert.equal(gAlb.querySelector('button[aria-label="Toggle Hex tile map"]').getAttribute('aria-pressed'), 'false');
});

test('Wave 7 MCP round-trip: quick-flip context menu, active Refresh, pinnedVersion Refresh, and custom_sandbox CSP', async () => {
  const makePayload = ({ package: pkgOv, ...rest } = {}) => validatePackageV2Payload({
    schema_version: 2,
    as_of: '2026-12-08',
    freshness: {},
    is_demo: false,
    datasets: { seg: SEG_DS },
    queries: { seg: SEG_DS },
    views: [
      {
        id: 'overview',
        title: 'Overview',
        mode: 'blocks',
        blocks: [
          { id: 'b_seg', kind: 'bar', title: 'By Segment', dataset: 'seg', x: 'segment', y: 'amount', span: 12 },
          { id: 'b_sb', kind: 'custom_sandbox', title: 'Custom', html: '<div id="x"></div>', css: '', js: '', span: 12 },
        ],
      },
      { id: 'v2_tab', title: 'Second View', mode: 'blocks', blocks: [{ id: 'c2', kind: 'callout', template: 'Hi', span: 12 }] },
    ],
    ...rest,
    package: {
      name: 'exec_pulse',
      title: 'Exec Pulse',
      summary: 'Summary',
      version: 'v2',
      parent: 'revenue_pulse@v1',
      citation: 'exec_pulse@v2',
      role: 'owner',
      preview: false,
      manage_enabled: true,
      active_view: 'overview',
      ...(pkgOv || {}),
    },
  });

  // 1. Owner live shell supports right-click quick-flip + active Refresh omitting stale version
  const { document, window, root } = makeHost();
  const toolCalls = [];
  const ownerPayload = makePayload();
  const v3Payload = makePayload({ package: { version: 'v3', citation: 'exec_pulse@v3' } });

  renderPackageV2(document, root, ownerPayload, {
    callServerTool: async (req) => {
      toolCalls.push(req);
      return { isError: false, _meta: packMeta(v3Payload), structuredContent: { changed: true, note: 'Updated' } };
    },
  });

  assert.equal(root.querySelector('.studio-button'), null);

  // Right-click on b_seg block opens context menu with quick-flip Chart/Both/Table + Horizontal/Vertical
  const barCard = root.querySelector('[data-block-id="b_seg"]');
  const ctxEv = new window.Event('contextmenu', { bubbles: true, cancelable: true });
  ctxEv.clientX = 40; ctxEv.clientY = 40;
  barCard.dispatchEvent(ctxEv);
  const menu = root.querySelector('.ctx-menu');
  assert.ok(menu);
  assert.equal(menu.querySelector('[data-ctx-action="studio"]'), null);
  const bothFlip = menu.querySelector('[data-ctx-flip="display-both"]');
  assert.ok(bothFlip, 'Expected Both quick-flip button');
  bothFlip.click();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(toolCalls[0].name, 'update_package_layout');
  assert.deepEqual(toolCalls[0].arguments.changes, [{ kind: 'block_style', view_id: 'overview', id: 'b_seg', patch: { display: 'both' } }]);

  // Active-version Refresh omits stale version so vN+1 publishes load immediately!
  root.querySelector('.refresh-button').click();
  await new Promise((r) => setTimeout(r, 20));
  const refreshCall = toolCalls.find((c) => c.name === 'run_package');
  assert.ok(refreshCall);
  assert.equal(refreshCall.arguments.refresh, true);
  assert.equal(Object.hasOwn(refreshCall.arguments, 'version'), false);
  assert.equal(root.querySelector('.version-pill').textContent, 'v3');

  // Explicitly pinned historical version preserves version on Refresh
  const pinnedCalls = [];
  const pHost = makeHost();
  renderPackageV2(pHost.document, pHost.root, makePayload({ package: { version: 'v1', citation: 'exec_pulse@v1' } }), {
    pinnedVersion: true,
    callServerTool: async (req) => {
      pinnedCalls.push(req);
      return { isError: false, _meta: packMeta(makePayload({ package: { version: 'v1', citation: 'exec_pulse@v1' } })) };
    },
  });
  pHost.root.querySelector('.refresh-button').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(pinnedCalls[0].arguments.version, 'v1');

  // custom_sandbox iframe strictly keeps sandbox="allow-scripts" (never allow-same-origin) + strict CSP
  const iframe = root.querySelector('iframe.sandbox-frame');
  assert.ok(iframe);
  assert.equal(iframe.getAttribute('sandbox'), 'allow-scripts');
  assert.equal(iframe.getAttribute('referrerpolicy'), 'no-referrer');
  assert.equal(iframe.srcdoc.includes('allow-same-origin'), false);
  assert.equal(iframe.srcdoc.includes('Content-Security-Policy'), true);
});

test('Wave 7 callout: resolves optional base: dataset tokens with and without row index and formatters', () => {
  const { root } = makeHost();
  const datasets = {
    'base:where_we_win': {
      columns: ['segment', 'win_rate_pct'],
      column_types: ['text', 'numeric'],
      rows: [{ segment: 'Enterprise', win_rate_pct: 41.2 }],
    },
    'base:pacing': {
      columns: ['period', 'bookings'],
      column_types: ['text', 'numeric'],
      rows: [
        { period: 'Q4', bookings: 1250000 },
        { period: 'Q3', bookings: 980000 },
      ],
    },
  };

  const card = renderBlock(
    root,
    {
      id: 'b_base_callout',
      kind: 'callout',
      tone: 'good',
      template: 'Win rate {{ base:where_we_win.win_rate_pct | pct }} with {{ base:pacing[0].bookings | compactMoney }} in {{ base:pacing[0].period }} (prior {{ base:pacing[1].bookings | compactMoney }}).',
    },
    { datasets },
  );
  assert.equal(
    card.querySelector('.fv-callout').textContent,
    'Win rate 41.2% with $1.25M in Q4 (prior $980K).',
  );

  // Error on a referenced base:* dataset propagates via findBlockDatasetError.
  const errHost = makeHost();
  const errCard = renderBlock(
    errHost.root,
    {
      id: 'b_base_callout_err',
      kind: 'callout',
      template: 'Win rate {{ base:where_we_win.win_rate_pct | pct }}',
    },
    { datasets: { 'base:where_we_win': { error: { code: 'base_err', message: 'Base dataset unavailable' } } } },
  );
  assert.ok(errCard.querySelector('.fv-error'));
  assert.match(errCard.querySelector('.fv-error').textContent, /Base dataset unavailable/);

  // Package v2 shell isParamVisibleInView also recognizes base:* callout references.
  const shellHost = makeHost();
  const shellPayload = validatePackageV2Payload({
    schema_version: 2,
    as_of: '2026-12-08',
    freshness: {},
    is_demo: false,
    params_schema: [{ name: 'min_amt', label: 'Min Amt', type: 'number', scope: 'view', default: 0, value: 0 }],
    params: { min_amt: 0 },
    datasets: { 'base:where_we_win': { ...datasets['base:where_we_win'], sql: 'SELECT %(min_amt)s AS win_rate_pct' } },
    queries: { 'base:where_we_win': { ...datasets['base:where_we_win'], sql: 'SELECT %(min_amt)s AS win_rate_pct' } },
    views: [{
      id: 'v_base',
      title: 'Base View',
      mode: 'blocks',
      blocks: [{ id: 'c_base', kind: 'callout', template: 'Win rate {{ base:where_we_win.win_rate_pct | pct }}', span: 12 }],
    }],
    package: {
      name: 'exec_pulse',
      title: 'Exec Pulse',
      summary: 'Summary',
      version: 'v1',
      parent: 'revenue_pulse@v1',
      citation: 'exec_pulse@v1',
      role: 'owner',
      preview: false,
      manage_enabled: true,
      active_view: 'v_base',
    },
  });
  renderPackageV2(shellHost.document, shellHost.root, shellPayload, {});
  assert.deepEqual([...shellHost.root.querySelectorAll('.filter-field .filter-label')].map((n) => n.textContent), ['Min Amt']);
  assert.equal(shellHost.root.querySelector('.fv-callout').textContent, 'Win rate 41.2%');
});

test('normalizeDataset infers numeric columns when raw.columns is string array without column_types', () => {
  const { root } = makeHost();
  const card = renderBlock(
    root,
    {
      id: 'h_bar_str_cols',
      kind: 'bar',
      title: 'Closed-Won by Rep',
      dataset: 'rep_ds',
      x: 'rep',
      y: 'won',
      orientation: 'horizontal',
      format: 'compactMoney',
      show_values: true,
    },
    {
      datasets: {
        rep_ds: {
          columns: ['rep', 'won'],
          rows: [
            { rep: 'Maya Chen', won: 480000 },
            { rep: 'Sam Ortiz', won: 365000 },
          ],
        },
      },
    },
  );
  assert.equal(card.querySelectorAll('.fv-empty').length, 0);
  assert.ok(card.querySelectorAll('svg rect').length >= 2, 'Expected horizontal bars to render when columns omit column_types');
});
