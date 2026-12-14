// Adversarial SVG geometry, overflow, collision, and fuzz pressure-tests for ForkOps viz-engine.
// Verifies every primitive mathematically against real-world messy CRM edge cases.

import assert from 'node:assert/strict';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import {
  area,
  bar,
  callout,
  combo,
  funnel,
  geoMap,
  heatmap,
  kpiStrip,
  line,
  renderBlock,
  renderBlocksGrid,
  scatter,
  table,
  waterfall,
} from './index.js';
import { niceDomain, niceTicks } from './dom.js';
import { US_ALBERS_REGIONS, US_VIEW_BOX, buildUsHexPack } from './us_geo.js';
import { renderPackageV2 } from '../package-v2-shell.js';

function makeHost() {
  const { document } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return { document, root: document.getElementById('root') };
}

function parseViewBox(svg) {
  const raw = svg.getAttribute('viewBox') || '';
  const parts = raw.trim().split(/\s+/).map(Number);
  assert.equal(parts.length, 4, `Invalid SVG viewBox: ${raw}`);
  for (const p of parts) assert.ok(Number.isFinite(p), `Non-finite viewBox part in ${raw}`);
  return { x: parts[0], y: parts[1], w: parts[2], h: parts[3] };
}

// Strict mathematical SVG invariant checker: every attribute finite, every rect/circle/line inside viewBox.
function assertSvgGeometryValid(root, label = 'chart', { allowCircleEdgePad = 18 } = {}) {
  const svgs = Array.from(root.querySelectorAll('svg'));
  assert.ok(svgs.length >= 1, `${label}: expected at least one SVG`);
  for (const svg of svgs) {
    const vb = parseViewBox(svg);
    const minX = vb.x;
    const minY = vb.y;
    const maxX = vb.x + vb.w;
    const maxY = vb.y + vb.h;

    for (const node of svg.querySelectorAll('*')) {
      for (const attr of node.attributes || []) {
        const v = String(attr.value ?? '');
        assert.equal(/\bNaN\b|\bInfinity\b|\bundefined\b/.test(v), false, `${label}: bad attr ${attr.name}="${v}" on <${node.tagName}>`);
      }
      const tag = node.tagName.toLowerCase();
      if (tag === 'rect') {
        const x = Number(node.getAttribute('x') ?? 0);
        const y = Number(node.getAttribute('y') ?? 0);
        const w = Number(node.getAttribute('width') ?? 0);
        const h = Number(node.getAttribute('height') ?? 0);
        assert.ok(w >= 0 && h >= 0, `${label}: negative rect dimensions w=${w} h=${h}`);
        assert.ok(x >= minX - 1, `${label}: rect left overflow x=${x} < ${minX}`);
        assert.ok(x + w <= maxX + 1, `${label}: rect right overflow x+w=${x + w} > ${maxX}`);
        assert.ok(y >= minY - 1, `${label}: rect top overflow y=${y} < ${minY}`);
        assert.ok(y + h <= maxY + 1, `${label}: rect bottom overflow y+h=${y + h} > ${maxY}`);
      } else if (tag === 'line') {
        const x1 = Number(node.getAttribute('x1') ?? 0);
        const x2 = Number(node.getAttribute('x2') ?? 0);
        const y1 = Number(node.getAttribute('y1') ?? 0);
        const y2 = Number(node.getAttribute('y2') ?? 0);
        assert.ok(x1 >= minX - 1 && x2 >= minX - 1 && x1 <= maxX + 1 && x2 <= maxX + 1,
          `${label}: line X overflow x1=${x1}, x2=${x2} vs [${minX}, ${maxX}]`);
        assert.ok(y1 >= minY - 1 && y2 >= minY - 1 && y1 <= maxY + 1 && y2 <= maxY + 1,
          `${label}: line Y overflow y1=${y1}, y2=${y2} vs [${minY}, ${maxY}]`);
      } else if (tag === 'circle') {
        const cx = Number(node.getAttribute('cx') ?? 0);
        const cy = Number(node.getAttribute('cy') ?? 0);
        const r = Number(node.getAttribute('r') ?? 0);
        assert.ok(r >= 0, `${label}: negative circle radius r=${r}`);
        assert.ok(cx - r >= minX - allowCircleEdgePad && cx + r <= maxX + allowCircleEdgePad,
          `${label}: circle X overflow cx=${cx} r=${r} vs [${minX}, ${maxX}]`);
        assert.ok(cy - r >= minY - allowCircleEdgePad && cy + r <= maxY + allowCircleEdgePad,
          `${label}: circle Y overflow cy=${cy} r=${r} vs [${minY}, ${maxY}]`);
      } else if (tag === 'text') {
        const x = Number(node.getAttribute('x') ?? 0);
        const y = Number(node.getAttribute('y') ?? 0);
        assert.ok(x >= minX - 1 && x <= maxX + 1, `${label}: text anchor X overflow x=${x} vs [${minX}, ${maxX}] ("${node.textContent}")`);
        assert.ok(y >= minY && y <= maxY + 2, `${label}: text Y overflow y=${y} vs [${minY}, ${maxY}] ("${node.textContent}")`);
      }
    }
  }
}

test('PRESSURE: niceDomain + niceTicks never emit ticks outside [dMin, dMax] across negative, off-zero, and flat ranges', () => {
  const cases = [
    [[10, 83], true],
    [[-12, 83], true],
    [[-500000, -10000], true],
    [[-42, 42], true],
    [[14, 92], false],
    [[30, 30], false],
    [[30, 30], true],
    [[-30, -30], true],
    [[0, 0], true],
    [[0, 100], true],
    [[0.001, 0.0087], false],
    [[1_200_000, 9_800_000], false],
  ];
  for (const [vals, includeZero] of cases) {
    const [dMin, dMax] = niceDomain(vals, includeZero);
    assert.ok(dMin < dMax, `Domain must be non-degenerate for ${JSON.stringify(vals)}: [${dMin}, ${dMax}]`);
    for (const v of vals) {
      assert.ok(v >= dMin - 1e-9 && v <= dMax + 1e-9, `Data value ${v} outside domain [${dMin}, ${dMax}]`);
    }
    const ticks = niceTicks(dMin, dMax, 4);
    assert.ok(ticks.length >= 2, `Expected >=2 ticks for [${dMin}, ${dMax}]`);
    assert.ok(Math.abs(ticks[0] - dMin) < 1e-6, `First tick ${ticks[0]} should align with dMin ${dMin} for ${JSON.stringify(vals)}`);
    assert.ok(Math.abs(ticks[ticks.length - 1] - dMax) < 1e-6, `Last tick ${ticks[ticks.length - 1]} should align with dMax ${dMax} for ${JSON.stringify(vals)}`);
    for (const t of ticks) {
      assert.ok(t >= dMin - 1e-6 && t <= dMax + 1e-6, `Tick ${t} escaped domain [${dMin}, ${dMax}] for ${JSON.stringify(vals)}`);
    }
  }
});

test('PRESSURE: non-monotonic funnel (Fairharbor regression) clamps bars to plot area, shows days_col, and avoids 225% blow-out', () => {
  const { root } = makeHost();
  // Exact real-world Fairharbor dataset that broke funnel.js in Claude!
  const rows = [
    { stage: 'Prospecting', ord: 0, deals: 55, avg_days: 4 },
    { stage: 'Discovery', ord: 1, deals: 124, avg_days: 7 },
    { stage: 'Qualification', ord: 2, deals: 81, avg_days: 11 },
    { stage: 'Demo / Solution', ord: 3, deals: 80, avg_days: 6 },
    { stage: 'Proposal', ord: 4, deals: 83, avg_days: 8 },
    { stage: 'Negotiation', ord: 5, deals: 49, avg_days: 9 },
    { stage: 'Verbal commit', ord: 6, deals: 40, avg_days: 5 },
    { stage: 'Closed won', ord: 7, deals: 11, avg_days: null },
  ];
  funnel(root, {
    id: 'fairharbor_funnel',
    title: 'Stage Velocity & Funnel',
    stage_col: 'stage',
    order_col: 'ord',
    value_col: 'deals',
    days_col: 'avg_days',
  }, rows);

  assertSvgGeometryValid(root, 'fairharbor_funnel');

  const svg = root.querySelector('svg');
  const vb = parseViewBox(svg);
  const leftLabels = Array.from(svg.querySelectorAll('text.fv-label-text'));
  const rightLabels = Array.from(svg.querySelectorAll('text.fv-axis-text'));
  const rects = Array.from(svg.querySelectorAll('rect'));
  assert.equal(rects.length, 8);
  assert.equal(leftLabels.length, 8);
  assert.equal(rightLabels.length, 8);

  const labelRightBound = Math.max(...leftLabels.map((t) => Number(t.getAttribute('x'))));
  const readoutLeftBound = Math.min(...rightLabels.map((t) => Number(t.getAttribute('x'))));
  for (const r of rects) {
    const rx = Number(r.getAttribute('x'));
    const rw = Number(r.getAttribute('width'));
    assert.ok(rx > labelRightBound, `Funnel bar left edge (${rx}) collided with stage labels (${labelRightBound})`);
    assert.ok(rx + rw < readoutLeftBound, `Funnel bar right edge (${rx + rw}) collided with readout (${readoutLeftBound})`);
    assert.ok(rx + rw <= vb.w, `Funnel bar overflowed SVG width (${rx + rw} > ${vb.w})`);
  }

  // Peak stage (Discovery=124) should have the widest bar, strictly larger than Prospecting (55)
  const prospectingW = Number(rects[0].getAttribute('width'));
  const discoveryW = Number(rects[1].getAttribute('width'));
  assert.ok(discoveryW > prospectingW, `Expected Discovery bar (${discoveryW}) > Prospecting (${prospectingW})`);

  // Visible days_col values appear on rows, and mid-funnel increases show +X% instead of bogus 225.5%
  assert.match(rightLabels[1].textContent, /124 \(\+125%\) · 7d/);
  assert.match(rightLabels[2].textContent, /81 \(65\.3%\) · 11d/);
  assert.match(rightLabels[4].textContent, /83 \(\+3\.8%\) · 8d/);
  assert.equal(rightLabels[7].textContent.includes('Unavailable'), false, 'Null days on Closed won should stay clean on tight row label');
  assert.match(root.textContent, /Non-monotonic/);

  // Extreme 500x spike + negative + zero + huge money funnel
  const { root: r2 } = makeHost();
  funnel(r2, { stage_col: 's', value_col: 'amt', days_col: 'd', format: 'money' }, [
    { s: 'Extremely Long Stage Name That Exceeds Twenty Characters', amt: 50000, d: 3 },
    { s: 'Massive Mid Funnel Spike Stage', amt: 45_000_000, d: 18 },
    { s: 'Zero Stage', amt: 0, d: 0 },
    { s: 'Negative Bad Data', amt: -25000, d: 1 },
  ]);
  assertSvgGeometryValid(r2, 'extreme_money_funnel');
  assert.match(r2.textContent, /\$45M/);
});

test('PRESSURE: bar handles negative values, 24 crowded categories, 8-figure money, and target lines without overflow', () => {
  // 1. Negative + positive vertical bars
  const { root: rNeg } = makeHost();
  bar(rNeg, { x: 'month', y: 'net_delta', format: 'signedMoney', target: 50000 }, [
    { month: 'Jan', net_delta: -180000 },
    { month: 'Feb', net_delta: 420000 },
    { month: 'Mar', net_delta: -65000 },
    { month: 'Apr', net_delta: 95000 },
  ]);
  assertSvgGeometryValid(rNeg, 'bar_vertical_negative');

  // 2. 24 crowded vertical bars (checks X-axis label thinning & hidden crowded bar value labels)
  const rows24 = Array.from({ length: 24 }, (_, i) => ({
    period: `FY26-M${String(i + 1).padStart(2, '0')}`,
    rev: (i + 1) * 125_000,
  }));
  const { root: r24 } = makeHost();
  bar(r24, { x: 'period', y: 'rev', format: 'money' }, rows24);
  assertSvgGeometryValid(r24, 'bar_24_vertical');
  const xLabels = Array.from(r24.querySelectorAll('text.fv-label-text'));
  assert.ok(xLabels.length <= 12, `Expected thinned x-axis labels for 24 bars, got ${xLabels.length}`);
  for (let i = 1; i < xLabels.length; i++) {
    const prevX = Number(xLabels[i - 1].getAttribute('x'));
    const curX = Number(xLabels[i].getAttribute('x'));
    assert.ok(curX - prevX >= 36, `Adjacent x-axis labels collided: ${prevX} vs ${curX}`);
  }

  // 3. Horizontal bar with negative values + 8-figure numbers
  const { root: rHoriz } = makeHost();
  bar(rHoriz, { orientation: 'horizontal', x: 'amt', y: 'rep', format: 'money', target: 10_000_000 }, [
    { rep: 'Enterprise North America Mega Team', amt: 18_500_000 },
    { rep: 'Mid-Market Expansion', amt: -2_400_000 },
    { rep: 'SMB Direct', amt: 950_000 },
  ]);
  assertSvgGeometryValid(rHoriz, 'bar_horizontal_negative_huge');
  assert.match(rHoriz.textContent, /\$18\.5M/);

  // 4. Single-bar vertical & horizontal charts cap bar thickness (no 380px fat monoliths!)
  const { root: rOneV } = makeHost();
  bar(rOneV, { x: 'rep', y: 'deals', format: 'count' }, [{ rep: 'Maya', deals: 2 }]);
  assertSvgGeometryValid(rOneV, 'bar_single_vertical_small_count');
  assert.ok(Number(rOneV.querySelector('rect').getAttribute('width')) <= 64, 'Single vertical bar width must be capped');
  // Small integer count ticks (0..2) must not emit duplicate rounded axis labels like 0, 1, 1, 2, 2
  const countTicks = Array.from(rOneV.querySelectorAll('text.fv-axis-text'))
    .filter((t) => Number(t.getAttribute('x')) < 66)
    .map((t) => t.textContent);
  assert.equal(new Set(countTicks).size, countTicks.length, `Duplicate integer axis ticks: ${JSON.stringify(countTicks)}`);

  const { root: rOneH } = makeHost();
  bar(rOneH, { orientation: 'horizontal', x: 'deals', y: 'rep', format: 'count' }, [{ rep: 'Maya', deals: 2 }]);
  assertSvgGeometryValid(rOneH, 'bar_single_horizontal');
  assert.ok(Number(rOneH.querySelector('rect').getAttribute('height')) <= 32, 'Single horizontal bar height must be capped');
});

test('PRESSURE: scatter off-zero axes, flat X values, and max bubbles keep every tick and dot in bounds', () => {
  const { root } = makeHost();
  scatter(root, { x: 'cycle_days', y: 'effective_amount', size_col: 'seats', color_col: 'seg' }, [
    { dealname: 'Alpha', cycle_days: 14, effective_amount: 45000, seats: 25, seg: 'SMB' },
    { dealname: 'Beta', cycle_days: 55, effective_amount: 180000, seats: 200, seg: 'Enterprise' },
    { dealname: 'Gamma', cycle_days: 92, effective_amount: 640000, seats: 1200, seg: 'Enterprise' },
  ]);
  assertSvgGeometryValid(root, 'scatter_off_zero');

  // Verify no X tick crashed left of padL (68) into Y-axis labels
  const xGridLines = Array.from(root.querySelectorAll('line.fv-grid-line')).filter(
    (l) => l.getAttribute('x1') === l.getAttribute('x2'),
  );
  assert.ok(xGridLines.length >= 2);
  for (const l of xGridLines) {
    const lx = Number(l.getAttribute('x1'));
    assert.ok(lx >= 68 - 0.5 && lx <= 592 + 0.5, `Scatter X gridline out of plot bounds: ${lx}`);
  }

  // Flat X / single-point scatter must not produce NaN or zero-span blowup
  const { root: rFlat } = makeHost();
  scatter(rFlat, { x: 'cycle_days', y: 'effective_amount' }, [
    { dealname: 'SameDay1', cycle_days: 30, effective_amount: 100000 },
    { dealname: 'SameDay2', cycle_days: 30, effective_amount: 250000 },
  ]);
  assertSvgGeometryValid(rFlat, 'scatter_flat_x');
});

test('PRESSURE: line, area, waterfall (crossing zero & 14 steps), and combo (16 periods + null bar) stay in bounds', () => {
  // 18-point multi-series area with negative dip + null gap + benchmark
  const tsRows = [];
  for (let i = 0; i < 18; i++) {
    const m = `2026-W${String(i + 1).padStart(2, '0')}`;
    tsRows.push({ wk: m, seg: 'New Business', val: i === 7 ? null : (i - 4) * 45000, target: 250000 });
    tsRows.push({ wk: m, seg: 'Expansion', val: (i + 1) * 18000, target: 250000 });
  }
  const { root: rArea } = makeHost();
  area(rArea, { x: 'wk', y: 'val', series: 'seg', benchmark_col: 'target', format: 'money' }, tsRows);
  assertSvgGeometryValid(rArea, 'area_18_points_negative');
  const { root: rLine } = makeHost();
  line(rLine, { x: 'wk', y: 'val', series: 'seg', benchmark_col: 'target', format: 'money' }, tsRows);
  assertSvgGeometryValid(rLine, 'line_18_points_negative');

  // Edge anchor check on line/area so last label never overflows right edge
  const lineTexts = Array.from(rLine.querySelectorAll('text.fv-axis-text')).filter((t) => Number(t.getAttribute('x')) >= 66);
  assert.equal(lineTexts[0].getAttribute('text-anchor'), 'start');
  assert.equal(lineTexts[lineTexts.length - 1].getAttribute('text-anchor'), 'end');

  // 60-day dense line series shrinks dot radius cleanly and stays in bounds
  const denseRows = Array.from({ length: 60 }, (_, i) => ({ day: `D${i + 1}`, amt: 10000 + i * 2500 }));
  const { root: rDense } = makeHost();
  line(rDense, { x: 'day', y: 'amt', format: 'money' }, denseRows);
  assertSvgGeometryValid(rDense, 'line_60_day_dense');
  assert.equal(Number(rDense.querySelector('circle').getAttribute('r')), 2.5);

  // 14-step waterfall crossing below zero and back up
  const wfRows = [
    { step: 'Start Open', amt: 400000, kind: 'subtotal' },
    { step: 'New Created', amt: 250000, kind: 'positive' },
    { step: 'Slipped Out', amt: -520000, kind: 'negative' },
    { step: 'Closed Lost', amt: -290000, kind: 'negative' },
    { step: 'Pulled In', amt: 310000, kind: 'positive' },
    { step: 'Expanded', amt: 180000, kind: 'positive' },
    { step: 'Downsold', amt: -90000, kind: 'negative' },
    { step: 'Reopened', amt: 75000, kind: 'positive' },
    { step: 'Deferred', amt: -110000, kind: 'negative' },
    { step: 'Upsell', amt: 140000, kind: 'positive' },
    { step: 'Churned', amt: -60000, kind: 'negative' },
    { step: 'Won QTD', amt: -220000, kind: 'negative' },
    { step: 'Adjust', amt: 35000, kind: 'positive' },
    { step: 'End Open', amt: 100000, kind: 'total' },
  ];
  const { root: rWf } = makeHost();
  waterfall(rWf, { step_col: 'step', value_col: 'amt', type_col: 'kind', format: 'money' }, wfRows);
  assertSvgGeometryValid(rWf, 'waterfall_14_crossing_zero');

  // 16-period combo with null-bar/valid-line period (must make dot interactive!)
  const comboRows = Array.from({ length: 16 }, (_, i) => ({
    q: `Q${(i % 4) + 1} '${23 + Math.floor(i / 4)}`,
    revenue: i === 5 ? null : (i - 2) * 150000,
    discount_pct: 5 + i * 1.4,
  }));
  const { root: rCombo } = makeHost();
  combo(rCombo, { x: 'q', bar_y: 'revenue', line_y: 'discount_pct' }, comboRows);
  assertSvgGeometryValid(rCombo, 'combo_16_with_null_bar');
  const interactiveDots = rCombo.querySelectorAll('circle[tabindex="0"]');
  assert.equal(interactiveDots.length, 1, 'Null-bar period should expose interactive line dot');
});

test('PRESSURE: wide 12-col heatmap wraps in horizontal scroll container, compacts 7-figure money, and stays in bounds', () => {
  const cols = Array.from({ length: 12 }, (_, i) => `Very_Long_Industry_Sector_${i + 1}`);
  const segs = ['Enterprise', 'Mid-Market', 'SMB', 'Strategic'];
  const rows = [];
  for (const seg of segs) {
    for (let i = 0; i < cols.length; i++) {
      rows.push({
        industry: cols[i],
        segment: seg,
        revenue: (i + 1) * 1_450_000,
        cnt: i % 3 === 0 ? 2 : 14,
      });
    }
  }
  const { root } = makeHost();
  heatmap(root, { x: 'industry', y: 'segment', value_col: 'revenue', count_col: 'cnt', min_sample: 5, format: 'money' }, rows);
  assertSvgGeometryValid(root, 'heatmap_12x4_wide');
  assert.ok(root.querySelector('.fv-table-wrap svg'), 'Wide heatmap should wrap SVG inside .fv-table-wrap');
  assert.match(root.textContent, /\$1\.45M/);
});

test('PRESSURE: US geo_map Albers & Hex geometries stay inside viewBox and low-sample dark hex keeps dark ink', () => {
  const [, , vw, vh] = US_VIEW_BOX.split(' ').map(Number);
  for (const [code, reg] of Object.entries(US_ALBERS_REGIONS)) {
    assert.ok(reg.cx >= 0 && reg.cx <= vw && reg.cy >= 0 && reg.cy <= vh, `Albers centroid out of bounds for ${code}`);
  }
  const hexPack = buildUsHexPack();
  assert.equal(Object.keys(hexPack.regions).length, 51);

  const { root } = makeHost();
  geoMap(root, { map: 'us_states_hex', region_col: 'state', value_col: 'won', count_col: 'cnt', min_sample: 5 }, [
    { state: 'CA', won: 900000, cnt: 2 }, // high value but low sample -> dimmed hex must NOT get light text
    { state: 'TX', won: 500000, cnt: 15 },
    { state: 'NY', won: 100000, cnt: 10 },
  ]);
  assertSvgGeometryValid(root, 'geo_us_hex_low_sample');
  const caLbl = Array.from(root.querySelectorAll('text')).find((t) => t.textContent === 'CA');
  assert.ok(caLbl);
  assert.match(caLbl.getAttribute('fill'), /--ink/, 'Low-sample dimmed hex tile should keep dark ink text');
});

test('PRESSURE: flush callout avoids double-boxing while titled/collapsible callout preserves header, and Edit with Claude sits inline on tab bar', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    blocks: [
      { id: 'c_flush', kind: 'callout', span: 12, tone: 'warn', template: 'Headline warning.' },
      { id: 'c_titled', kind: 'callout', span: 12, title: 'Notes', tone: 'good', template: 'With header.' },
      { id: 'c_coll', kind: 'callout', span: 12, collapsible: true, template: 'Collapsible.' },
    ],
  }, {});
  assert.ok(root.querySelector('[data-block-id="c_flush"]').classList.contains('is-callout-flush'));
  assert.equal(root.querySelector('[data-block-id="c_titled"]').classList.contains('is-callout-flush'), false);
  assert.equal(root.querySelector('[data-block-id="c_coll"]').classList.contains('is-callout-flush'), false);

  // Multi-tab shell places Edit with Claude inline in .pkg-tabs (no empty .view-toolbar-row)
  const { document: doc2, root: root2 } = makeHost();
  const sent = [];
  renderPackageV2(doc2, root2, {
    schema_version: 2,
    package: { name: 'exec_daily', title: 'Exec Daily', version: 'v4', citation: 'exec_daily@v4', role: 'owner', preview: false, active_view: 'stage_vel' },
    as_of: '2026-12-07',
    params_schema: [],
    params: {},
    datasets: {},
    views: [
      { id: 'overview', title: 'Overview', mode: 'blocks', blocks: [{ id: 'a', kind: 'callout', template: 'A' }] },
      { id: 'stage_vel', title: 'Stage Velocity', mode: 'blocks', blocks: [{ id: 'b', kind: 'callout', template: 'B' }] },
    ],
  }, { sendMessage: async (m) => sent.push(m) });

  assert.ok(root2.querySelector('.pkg-tabs .edit-with-claude-btn'), 'Multi-tab blocks view should inline Edit with Claude in .pkg-tabs');
  assert.equal(root2.querySelector('.view-toolbar-row'), null, 'Multi-tab blocks view should not render dead .view-toolbar-row');
  root2.querySelector('.pkg-tabs .edit-with-claude-btn').click();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /Edit view 'stage_vel'/);

  // Single-tab shell (hidden tab bar) falls back cleanly to .view-toolbar-row
  const { document: doc3, root: root3 } = makeHost();
  renderPackageV2(doc3, root3, {
    schema_version: 2,
    package: { name: 'solo_view', title: 'Solo View', version: 'v1', citation: 'solo_view@v1', role: 'owner', preview: false, active_view: 'only' },
    as_of: '2026-12-07',
    params_schema: [],
    params: {},
    datasets: {},
    views: [{ id: 'only', title: 'Only View', mode: 'blocks', blocks: [{ id: 'x', kind: 'callout', template: 'Solo' }] }],
  }, { sendMessage: async () => {} });
  assert.ok(root3.querySelector('.view-toolbar-row .edit-with-claude-btn'));
});

test('PRESSURE: zero-crash fuzz across all 12 data primitives on empty, single-row, all-null, NaN, Infinity, huge, tiny, and XSS inputs', () => {
  const nastyDatasets = [
    [],
    [{ a: null, b: null, c: null, t: 'subtotal', d: null }],
    [{ a: '<script>alert(1)</script>', b: NaN, c: Infinity, t: 'positive', d: -Infinity }],
    [{ a: 'cannot_compute', b: 'cannot_compute', c: 'cannot_compute', t: 'total', d: 'cannot_compute' }],
    [{ a: 'CA', b: 1e12, c: 0.0001, t: 'subtotal', d: 99999 }],
    [{ a: 'TX', b: -999999999, c: 0, t: 'negative', d: -5 }, { a: 'NY', b: 0, c: 0, t: 'positive', d: 0 }],
  ];

  const blocks = [
    { kind: 'kpi_strip', dataset: 'ds', items: [{ label: 'B', field: 'b', format: 'money' }] },
    { kind: 'geo_map', dataset: 'ds', map: 'us_states', region_col: 'a', value_col: 'b' },
    { kind: 'funnel', dataset: 'ds', stage_col: 'a', value_col: 'b', days_col: 'd' },
    { kind: 'bar', dataset: 'ds', x: 'a', y: 'b' },
    { kind: 'bar', dataset: 'ds', orientation: 'horizontal', x: 'b', y: 'a' },
    { kind: 'bar', dataset: 'ds', x: 'a', y: 'b', series: 't', stack: '100%' },
    { kind: 'line', dataset: 'ds', x: 'a', y: 'b', benchmark_col: 'c' },
    { kind: 'area', dataset: 'ds', x: 'a', y: 'b' },
    { kind: 'waterfall', dataset: 'ds', step_col: 'a', value_col: 'b', type_col: 't' },
    { kind: 'heatmap', dataset: 'ds', x: 'a', y: 't', value_col: 'b', count_col: 'c' },
    { kind: 'scatter', dataset: 'ds', x: 'b', y: 'c', size_col: 'd', color_col: 'a' },
    { kind: 'combo', dataset: 'ds', x: 'a', bar_y: 'b', line_y: 'c' },
    { kind: 'table', dataset: 'ds', columns: [{ field: 'a', label: 'A', format: 'deal_link' }, { field: 'b', label: 'B', format: 'bar' }] },
    { kind: 'callout', dataset: 'ds', template: 'Val: {{b | money}}' },
  ];

  for (let di = 0; di < nastyDatasets.length; di++) {
    const rows = nastyDatasets[di];
    for (const blk of blocks) {
      const { root } = makeHost();
      assert.doesNotThrow(() => {
        renderBlock(root, { id: `fuzz_${di}_${blk.kind}`, ...blk }, { datasets: { ds: { rows } } });
      }, `Primitive ${blk.kind} threw on dataset #${di}`);
      assert.equal(root.querySelectorAll('script').length, 0, `${blk.kind} injected <script> on dataset #${di}`);
      if (root.querySelector('svg:not([aria-hidden="true"])')) {
        assertSvgGeometryValid(root, `fuzz_${di}_${blk.kind}`);
      }
    }
  }
});

test('RICHNESS: scatter color_map layering, interactive legend toggle, hover crosshair/spotlight, tooltip_cols, labeled medians, and clean $50K ticks', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  const rows = [
    { dealname: 'Lost A', days: 120, amt: 50000, outcome: 'Closed lost', owner: 'Jo', segment: 'SMB', hubspot_id: 'd1' },
    { dealname: 'Lost B', days: 140, amt: 100000, outcome: 'Closed lost', owner: 'Jo', segment: 'Mid', hubspot_id: 'd2' },
    { dealname: 'Lost C', days: 100, amt: 150000, outcome: 'Closed lost', owner: 'Sam', segment: 'Ent', hubspot_id: 'd3' },
    { dealname: 'Won Fast', days: 30, amt: 80000, outcome: 'Closed won', owner: 'Jo', segment: 'Ent', hubspot_id: 'd4' },
    { dealname: 'Won Big', days: 60, amt: 120000, outcome: 'Closed won', owner: 'Maya', segment: 'Ent', hubspot_id: 'd5' },
  ];
  renderBlock(root, {
    id: 'vel_scatter',
    kind: 'scatter',
    title: 'Deal Velocity',
    dataset: 'ds',
    x: 'days',
    y: 'amt',
    color_col: 'outcome',
    color_map: { 'Closed won': 'good', 'Closed lost': 'bad' },
    label_col: 'dealname',
    tooltip_cols: ['owner', 'segment'],
    x_label: 'Sales cycle (days)',
    y_label: 'Deal size',
    deal_id_col: 'hubspot_id',
  }, { datasets: { ds: { rows } } });

  assertSvgGeometryValid(root, 'vel_scatter');
  // Clean axis ticks ($50K not $50.0K) + axis titles + labeled median pills
  const svgTxt = root.querySelector('svg').textContent;
  assert.match(svgTxt, /\$50K/);
  assert.doesNotMatch(svgTxt, /\$50\.0K/);
  assert.match(svgTxt, /Sales cycle \(days\)/);
  assert.match(svgTxt, /Deal size/);
  assert.match(svgTxt, /Med 100d/);
  assert.match(svgTxt, /Med \$100K/);

  // Smart draw order: bad (Closed lost) drawn BEFORE good (Closed won) so winners sit on top
  const circles = [...root.querySelectorAll('svg circle.fv-mark')];
  assert.equal(circles.length, 5);
  assert.match(circles[0].getAttribute('fill'), /--bad/);
  assert.match(circles[circles.length - 1].getAttribute('fill'), /--good/);

  // Interactive top legend buttons with counts
  const legBtns = [...root.querySelectorAll('.fv-legend.is-top button.fv-legend-btn')];
  assert.equal(legBtns.length, 2);
  assert.match(legBtns[0].textContent, /Closed lost.*· 3/);
  assert.match(legBtns[1].textContent, /Closed won.*· 2/);

  // Hover triggers spotlight (.has-hover + .is-hovered) + crosshair & halo in .fv-hover-layer + tooltip_cols
  const wonDot = circles[circles.length - 1];
  wonDot.dispatchEvent(new Ev('mouseenter'));
  assert.equal(root.querySelector('svg').classList.contains('has-hover'), true);
  assert.equal(wonDot.classList.contains('is-hovered'), true);
  assert.equal(root.querySelectorAll('.fv-hover-layer line.fv-xhair').length, 2);
  assert.equal(root.querySelectorAll('.fv-hover-layer circle.fv-hover-ring').length, 1);
  const tipTxt = root.querySelector('[role="tooltip"]').textContent;
  assert.match(tipTxt, /Won/);
  assert.match(tipTxt, /owner: (Jo|Maya)/);
  assert.match(tipTxt, /segment: Ent/);
  wonDot.dispatchEvent(new Ev('mouseleave'));
  assert.equal(root.querySelector('svg').classList.contains('has-hover'), false);
  assert.equal(root.querySelectorAll('.fv-hover-layer *').length, 0);

  // Clicking Closed lost legend button hides lost deals, keeps axis domain stable, updates median to Won subset (45d)
  legBtns[0].click();
  assert.equal(root.querySelectorAll('svg circle.fv-mark').length, 2);
  assert.equal(root.querySelector('.fv-legend-btn[data-series-key="Closed lost"]').getAttribute('aria-pressed'), 'false');
  assert.match(root.querySelector('svg').textContent, /Med 45d/);

  // Clicking the last remaining active series restores both (never blanks the chart)
  root.querySelector('.fv-legend-btn[data-series-key="Closed won"]').click();
  assert.equal(root.querySelectorAll('svg circle.fv-mark').length, 5);

  // show_medians: false hides median lines & pills
  const { root: rootNoMed } = makeHost();
  renderBlock(rootNoMed, {
    id: 'sc_nomed', kind: 'scatter', dataset: 'ds', x: 'days', y: 'amt', show_medians: false,
  }, { datasets: { ds: { rows } } });
  assert.equal(rootNoMed.querySelectorAll('.fv-med-pill').length, 0);
});

test('RICHNESS: color_map, interactive legends, and tooltip_cols work across bar, line, and combo', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  renderBlocksGrid(root, {
    blocks: [
      {
        id: 'b_cm', kind: 'bar', dataset: 'bds', x: 'q', y: 'amt', series: 'outcome',
        color_map: { Won: 'good', Lost: '#336699' }, tooltip_cols: ['note'], x_label: 'Quarter', y_label: 'Revenue',
      },
      {
        id: 'l_cm', kind: 'line', dataset: 'bds', x: 'q', y: 'amt', series: 'outcome',
        color_map: { Won: 'good', Lost: 'bad' }, tooltip_cols: ['note'],
      },
      {
        id: 'c_cm', kind: 'combo', dataset: 'cds', x: 'q', bar_y: 'rev', line_y: 'win_rate',
        color_map: { rev: 'ink', win_rate: 'good' }, tooltip_cols: ['note'],
      },
    ],
  }, {
    datasets: {
      bds: {
        rows: [
          { q: 'Q1', outcome: 'Won', amt: 100000, note: 'Strong' },
          { q: 'Q1', outcome: 'Lost', amt: 50000, note: 'Price' },
          { q: 'Q2', outcome: 'Won', amt: 140000, note: 'Upsell' },
          { q: 'Q2', outcome: 'Lost', amt: 40000, note: 'Timing' },
        ],
      },
      cds: {
        rows: [
          { q: 'Q1', rev: 100000, win_rate: 32, note: 'Baseline' },
          { q: 'Q2', rev: 140000, win_rate: 41, note: 'Improved' },
        ],
      },
    },
  });

  // Bar color_map + interactive legend toggle + tooltip_cols
  const barBlk = root.querySelector('[data-block-id="b_cm"]');
  const barRects = [...barBlk.querySelectorAll('rect.fv-mark')];
  assert.ok(barRects.some((r) => r.getAttribute('fill').includes('--good')));
  assert.ok(barRects.some((r) => r.getAttribute('fill') === '#336699'));
  barRects[0].dispatchEvent(new Ev('mouseenter'));
  assert.match(barBlk.querySelector('[role="tooltip"]').textContent, /note: Strong/);
  barBlk.querySelector('.fv-legend-btn[data-series-key="Lost"]').click();
  assert.equal(barBlk.querySelectorAll('rect.fv-mark').length, 2);

  // Line color_map + interactive legend toggle
  const lineBlk = root.querySelector('[data-block-id="l_cm"]');
  assert.equal(lineBlk.querySelectorAll('circle.fv-mark').length, 4);
  lineBlk.querySelector('.fv-legend-btn[data-series-key="Lost"]').click();
  assert.equal(lineBlk.querySelectorAll('circle.fv-mark').length, 2);

  // Combo interactive legend toggles bar off -> line dots become interactive
  const comboBlk = root.querySelector('[data-block-id="c_cm"]');
  assert.equal(comboBlk.querySelectorAll('rect.fv-mark').length, 2);
  comboBlk.querySelector('.fv-legend-btn[data-series-key="bar"]').click();
  assert.equal(comboBlk.querySelectorAll('rect.fv-mark').length, 0);
  assert.equal(comboBlk.querySelectorAll('circle.fv-mark').length, 2);
});

test('PRESSURE PR2: all upgraded features stay strictly within SVG viewBox bounds under extreme values & dense collisions', () => {
  const cases = [
    [line, {
      x: 'm', y: 'v', series: 's', benchmark_col: 'b', format: 'money',
      reference_line: { value: 9_500_000, label: 'Extremely Long Reference Label Exceeding Twenty Four Characters' },
    }, [
      { m: 'Jan', s: 'A', v: 1_200_000, b: 1_000_000 },
      { m: 'Jan', s: 'B', v: -400_000, b: 1_000_000 },
      { m: 'Feb', s: 'A', v: 4_800_000, b: 2_500_000 },
    ]],
    [combo, { x: 'q', bar_y: 'rev', line_y: 'rate', y_label: 'Revenue ($)', y2_label: 'Win Rate (%)' }, [
      { q: 'Q1', rev: 12_500_000, rate: 42.5 },
      { q: 'Q2', rev: -1_800_000, rate: 18.0 },
    ]],
    [bar, { orientation: 'horizontal', x: 'won', y: 'rep', target_col: 'quota', target: 5_000_000, format: 'money' }, [
      { rep: 'Enterprise NA Team', won: 8_200_000, quota: 6_500_000 },
      { rep: 'EMEA Direct', won: -500_000, quota: 2_000_000 },
      { rep: 'Null Quota Rep', won: 1_100_000, quota: null },
    ]],
    [bar, { x: 'q', y: 'amt', series: 'cat', stack: true, target_col: 'goal', format: 'money' }, [
      { q: 'Q1', cat: 'Won', amt: 4_200_000, goal: 7_000_000 },
      { q: 'Q1', cat: 'Commit', amt: 2_100_000, goal: 7_000_000 },
      { q: 'Q2', cat: 'Won', amt: 5_800_000, goal: 6_500_000 },
      { q: 'Q2', cat: 'Commit', amt: 1_900_000, goal: 6_500_000 },
    ]],
    [heatmap, { x: 'c', y: 'r', value_col: 'd', color_scale: 'diverging', format: 'pts' }, [
      { r: 'Ent', c: 'In', d: -18.5 },
      { r: 'Ent', c: 'Out', d: -2.0 },
      { r: 'SMB', c: 'In', d: 0 },
    ]],
    [geoMap, { map: 'us_states_hex', region_col: 'st', value_col: 'd', color_scale: 'diverging', format: 'pts' }, [
      { st: 'CA', d: 14.2 },
      { st: 'NY', d: -9.8 },
      { st: 'TX', d: 0.1 },
    ]],
    [waterfall, { step_col: 's', value_col: 'v', type_col: 't', format: 'money' }, [
      { s: 'Start', v: 1_000_000, t: 'subtotal' },
      { s: 'Drop', v: -1_600_000, t: 'negative' },
      { s: 'Recovery', v: 900_000, t: 'positive' },
      { s: 'End', v: 300_000, t: 'total' },
    ]],
    [scatter, { x: 'd', y: 'amt', color_col: 'g' }, Array.from({ length: 12 }, (_, i) => ({
      d: 45, amt: 125000, g: i % 2 ? 'Won' : 'Lost',
    }))],
  ];

  for (let i = 0; i < cases.length; i++) {
    const [fn, spec, rows] = cases[i];
    const { root } = makeHost();
    fn(root, spec, rows);
    assertSvgGeometryValid(root, `pr2_pressure_${i}_${fn.name}`);
  }
});

test('POLISH: kpi_strip protects ranges/orphans & aligns mixed-delta tiles; heatmap fits full industry names, dashed low-sample, and row-label cross-filter', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  const cfEvents = [];
  const industries = [
    'Unspecified', 'Information Technology', 'Management Consulting', 'Transportation',
    'Computer Software', 'Financial Services', 'Healthcare', 'Manufacturing',
    'Retail & E-Commerce', 'Media & Entertainment', 'Telecommunications', 'Biotechnology',
  ];
  const bands = ['<$10k', '$10–25k', '$25–50k', '$50–100k', '$100k+'];
  const hmRows = [];
  industries.forEach((ind, ri) => {
    bands.forEach((b, ci) => {
      hmRows.push({
        industry: ind,
        size_band: b,
        win_rate: (ri === 1 && ci === 0) ? 100 : (ri === 2 && ci === 0) ? 0 : 15 + ((ri * 7 + ci * 13) % 60),
        n: (ri === 1 && ci === 0) ? 4 : (ri === 2 && ci === 0) ? 2 : 12 + ci * 3,
      });
    });
  });

  renderBlocksGrid(root, {
    blocks: [
      {
        id: 'kpi_mix',
        kind: 'kpi_strip',
        dataset: 'kds',
        items: [
          { label: 'Overall win rate (trailing 4Q)', field: 'wr', format: 'pct', delta: '+2.4 pts', tone: 'good' },
          { label: '$50–100K share of open $', field: 'share', format: 'pct' },
          { label: 'Industries where $50–100K wins at/above overall', field: 'cnt', format: 'text' },
        ],
      },
      {
        id: 'hm_ind',
        kind: 'heatmap',
        dataset: 'hds',
        x: 'size_band',
        y: 'industry',
        value_col: 'win_rate',
        count_col: 'n',
        color_scale: 'good',
        format: 'pct',
        cross_filter: { field: 'industry' },
      },
    ],
  }, {
    datasets: {
      kds: { rows: [{ wr: 30.3, share: 59.7, cnt: '0 of 16' }] },
      hds: { rows: hmRows },
    },
    onCrossFilterChange: (cf) => cfEvents.push(cf),
  });

  // KPI strip: non-breaking ranges + non-breaking orphan prevention + aligned footer & mixed-delta spacers
  const lbls = [...root.querySelectorAll('[data-block-id="kpi_mix"] .fv-kpi-lbl')].map((n) => n.textContent);
  assert.equal(lbls[0], 'Overall win rate (trailing\u00A04Q)');
  assert.equal(lbls[1], '$50\u2060\u2013\u2060100K share of open\u00A0$');
  assert.equal(lbls[2], 'Industries where $50\u2060\u2013\u2060100K wins at/above\u00A0overall');
  assert.equal(root.querySelectorAll('[data-block-id="kpi_mix"] .fv-kpi-foot').length, 3);
  assert.equal(root.querySelectorAll('[data-block-id="kpi_mix"] .fv-kpi-delta').length, 1);
  assert.equal(root.querySelectorAll('[data-block-id="kpi_mix"] .fv-kpi-spacer').length, 2);

  // Heatmap: full industry names (zero premature truncation), dense compact row height, dashed low-sample, high-contrast n=, clickable row label CF
  const hmBlk = root.querySelector('[data-block-id="hm_ind"]');
  assertSvgGeometryValid(hmBlk, 'polish_12row_heatmap');
  const rowLabels = [...hmBlk.querySelectorAll('text.fv-label-text')];
  assert.deepEqual(rowLabels.map((n) => n.textContent), industries);
  assert.ok(rowLabels.every((n) => n.classList.contains('fv-row-label-cf') && n.getAttribute('role') === 'button'));

  const lowRects = [...hmBlk.querySelectorAll('rect.fv-heat-cell.low-sample[data-low-sample="true"]')];
  assert.equal(lowRects.length, 2);
  for (const r of lowRects) {
    assert.equal(r.getAttribute('stroke-dasharray'), '2 2');
    assert.equal(r.getAttribute('fill-opacity'), '0.26');
  }

  // Clicking a row label triggers cross_filter for that industry
  rowLabels[1].dispatchEvent(new Ev('click'));
  assert.deepEqual(cfEvents[0], { field: 'industry', value: 'Information Technology', blockId: 'hm_ind' });
});
