// Unit, interactivity, XSS, adversarial edge-case, and strict SVG geometry tests
// for native Tier-1 visualization primitives: distribution and dumbbell.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import { distribution } from './distribution.js';
import { dumbbell } from './dumbbell.js';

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

function assertSvgGeometryValid(root, label = 'chart') {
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
        assert.equal(/\bNaN\b|\bInfinity\b|\bundefined\b/.test(v), false,
          `${label}: bad attr ${attr.name}="${v}" on <${node.tagName}>`);
      }
      const tag = node.tagName.toLowerCase();
      if (tag === 'rect') {
        const x = Number(node.getAttribute('x') ?? 0);
        const y = Number(node.getAttribute('y') ?? 0);
        const w = Number(node.getAttribute('width') ?? 0);
        const h = Number(node.getAttribute('height') ?? 0);
        assert.ok(w >= 0 && h >= 0, `${label}: negative rect w=${w} h=${h}`);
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
          `${label}: line X overflow (${x1}, ${x2}) vs [${minX}, ${maxX}]`);
        assert.ok(y1 >= minY - 1 && y2 >= minY - 1 && y1 <= maxY + 1 && y2 <= maxY + 1,
          `${label}: line Y overflow (${y1}, ${y2}) vs [${minY}, ${maxY}]`);
      } else if (tag === 'circle') {
        const cx = Number(node.getAttribute('cx') ?? 0);
        const cy = Number(node.getAttribute('cy') ?? 0);
        const r = Number(node.getAttribute('r') ?? 0);
        assert.ok(r >= 0, `${label}: negative radius r=${r}`);
        assert.ok(cx - r >= minX - 1 && cx + r <= maxX + 1,
          `${label}: circle X overflow cx=${cx} r=${r} vs [${minX}, ${maxX}]`);
        assert.ok(cy - r >= minY - 1 && cy + r <= maxY + 1,
          `${label}: circle Y overflow cy=${cy} r=${r} vs [${minY}, ${maxY}]`);
      } else if (tag === 'text') {
        const x = Number(node.getAttribute('x') ?? 0);
        const y = Number(node.getAttribute('y') ?? 0);
        assert.ok(x >= minX - 1 && x <= maxX + 1,
          `${label}: text X overflow x=${x} vs [${minX}, ${maxX}] ("${node.textContent}")`);
        assert.ok(y >= minY && y <= maxY + 2,
          `${label}: text Y overflow y=${y} vs [${minY}, ${maxY}] ("${node.textContent}")`);
      }
    }
  }
}

// ---------- distribution: ungrouped histogram ----------

test('distribution ungrouped histogram bins values, renders median pill + IQR band + rug, and opens all bin deals', () => {
  const { document, root } = makeHost();
  const rows = [
    { hubspot_id: 'd-1', dealname: 'Alpha', amount: 12000, segment: 'SMB' },
    { hubspot_id: 'd-2', dealname: 'Beta', amount: 15000, segment: 'SMB' },
    { hubspot_id: 'd-3', dealname: 'Gamma', amount: 18000, segment: 'SMB' },
    { hubspot_id: 'd-4', dealname: 'Delta', amount: 28000, segment: 'Mid-Market' },
    { hubspot_id: 'd-5', dealname: 'Epsilon', amount: 35000, segment: 'Mid-Market' },
    { hubspot_id: 'd-6', dealname: 'Zeta', amount: 42000, segment: 'Mid-Market' },
    { hubspot_id: 'd-7', dealname: 'Eta', amount: 48000, segment: 'Mid-Market' },
    { hubspot_id: 'd-8', dealname: 'Theta', amount: 64000, segment: 'Enterprise' },
    { hubspot_id: 'd-9', dealname: 'Iota', amount: 78000, segment: 'Enterprise' },
    { hubspot_id: 'd-10', dealname: 'Kappa', amount: 95000, segment: 'Enterprise' },
  ];

  let opened = null;
  distribution(root, {
    id: 'dist_hist',
    kind: 'distribution',
    dataset: 'deals',
    title: 'Deal Size Distribution',
    value_col: 'amount',
    bins: 5,
    x_label: 'Deal Amount',
    y_label: 'Deals',
    label_col: 'dealname',
    deal_id_col: 'hubspot_id',
    tooltip_cols: ['segment'],
  }, {
    datasets: { deals: { rows } },
    onOpenDeals: (ids, title) => { opened = { ids, title }; },
  });

  assertSvgGeometryValid(root, 'distribution-histogram');

  // Median pill & reference line
  const medPill = root.querySelector('.fv-med-pill');
  const medTxt = root.querySelector('.fv-med-txt');
  assert.ok(medPill && medTxt, 'Expected median pill');
  assert.match(medTxt.textContent, /^Med \$/);
  assert.ok(root.querySelector('line.fv-ref-line'), 'Expected vertical dashed median line');

  // Summary key includes Median, IQR, and n=10
  assert.match(root.textContent, /Median \$38,500/);
  assert.match(root.textContent, /IQR/);
  assert.match(root.textContent, /n=10/);

  // Axis titles
  const axisTitles = Array.from(root.querySelectorAll('.fv-axis-title')).map((n) => n.textContent);
  assert.deepEqual(axisTitles, ['Deal Amount', 'Deals']);

  // Interactive histogram bars (non-empty bins)
  const bars = Array.from(root.querySelectorAll('rect.fv-mark'));
  assert.ok(bars.length >= 3 && bars.length <= 5, `Expected 3..5 non-empty bins, got ${bars.length}`);

  // Hover first bar shows tooltip with range, count, sample label, tooltip_cols
  bars[0].dispatchEvent(new document.defaultView.Event('mouseenter'));
  const tip = root.querySelector('[role="tooltip"]');
  assert.ok(tip && !tip.hidden);
  assert.match(tip.textContent, /Count: 3/);
  assert.match(tip.textContent, /Alpha/);
  assert.match(tip.textContent, /SMB/);
  bars[0].dispatchEvent(new document.defaultView.Event('mouseleave'));
  assert.ok(tip.hidden);

  // Clicking first bar opens ALL 3 deals in that bin
  bars[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.ok(opened, 'Expected onOpenDeals to fire on bar click');
  assert.deepEqual(opened.ids, ['d-1', 'd-2', 'd-3']);
  assert.equal(opened.title, 'Deal Size Distribution');
});

test('distribution histogram clamps explicit bins to 4..30 and supports deal_ids_col arrays + deduplication', () => {
  const { document, root } = makeHost();
  const rows = [
    { amount: 10000, deal_ids: ['a-1', 'a-2'] },
    { amount: 11000, deal_ids: ['a-2', 'a-3'] },
    { amount: 90000, deal_ids: ['b-1'] },
    { amount: 95000, deal_ids: ['b-2'] },
  ];
  let opened = null;
  distribution(root, {
    id: 'dist_clamp',
    dataset: 'ds',
    value_col: 'amount',
    bins: 1, // should clamp up to 4
    deal_ids_col: 'deal_ids',
  }, {
    datasets: { ds: { rows } },
    onOpenDeals: (ids) => { opened = ids; },
  });

  assertSvgGeometryValid(root, 'distribution-clamp-low');
  const bars = Array.from(root.querySelectorAll('rect.fv-mark'));
  assert.equal(bars.length, 2);
  bars[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(opened, ['a-1', 'a-2', 'a-3']);

  // Also test upper clamp (bins: 99 -> 30)
  const { root: r2 } = makeHost();
  const many = Array.from({ length: 60 }, (_, i) => ({ amount: i * 1000 }));
  distribution(r2, { value_col: 'amount', bins: 99 }, many);
  assertSvgGeometryValid(r2, 'distribution-clamp-high');
  assert.ok(r2.querySelectorAll('rect.fv-mark').length <= 30);
});

test('distribution explicit mode=histogram with group_col renders stacked bars with legend toggle and color_map', () => {
  const { root } = makeHost();
  const rows = [
    { cycle_days: 15, outcome: 'Won', hubspot_id: 'w1' },
    { cycle_days: 18, outcome: 'Won', hubspot_id: 'w2' },
    { cycle_days: 22, outcome: 'Won', hubspot_id: 'w3' },
    { cycle_days: 45, outcome: 'Lost', hubspot_id: 'l1' },
    { cycle_days: 55, outcome: 'Lost', hubspot_id: 'l2' },
    { cycle_days: 62, outcome: 'Lost', hubspot_id: 'l3' },
  ];
  let cf = null;
  distribution(root, {
    id: 'dist_stacked_hist',
    dataset: 'ds',
    value_col: 'cycle_days',
    group_col: 'outcome',
    mode: 'histogram',
    bins: 6,
    color_map: { Won: 'good', Lost: 'bad' },
    cross_filter: { field: 'outcome' },
  }, {
    datasets: { ds: { rows } },
    onCrossFilterChange: (next) => { cf = next; },
  });

  assertSvgGeometryValid(root, 'distribution-stacked-hist');
  const legendBtns = Array.from(root.querySelectorAll('.fv-legend-btn'));
  assert.equal(legendBtns.length, 2);
  const fills = Array.from(root.querySelectorAll('rect.fv-mark')).map((r) => r.getAttribute('fill'));
  assert.ok(fills.includes('var(--good, #007240)'));
  assert.ok(fills.includes('var(--bad, #BE260B)'));

  // Toggle 'Lost' off via legend button
  legendBtns.find((b) => b.getAttribute('data-series-key') === 'Lost').click();
  const fillsAfter = Array.from(root.querySelectorAll('rect.fv-mark')).map((r) => r.getAttribute('fill'));
  assert.equal(fillsAfter.includes('var(--bad, #BE260B)'), false);

  // Clicking remaining 'Won' bar triggers cross_filter
  root.querySelector('rect.fv-mark').dispatchEvent(new root.ownerDocument.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(cf, { field: 'outcome', value: 'Won', blockId: 'dist_stacked_hist' });
});

// ---------- distribution: grouped strip + IQR box ----------

test('distribution grouped strip+box renders lanes, IQR boxes, deterministic dots, color_map, and single-deal + group drilldown', () => {
  const { document, root } = makeHost();
  const rows = [
    { hubspot_id: 'e1', dealname: 'Acme', segment: 'Enterprise', amount: 80000, owner: 'Maya' },
    { hubspot_id: 'e2', dealname: 'Globex', segment: 'Enterprise', amount: 95000, owner: 'Maya' },
    { hubspot_id: 'e3', dealname: 'Initech', segment: 'Enterprise', amount: 110000, owner: 'Liam' },
    { hubspot_id: 'e4', dealname: 'Umbrella', segment: 'Enterprise', amount: 140000, owner: 'Liam' },
    { hubspot_id: 'e5', dealname: 'Wayne', segment: 'Enterprise', amount: 175000, owner: 'Maya' },
    { hubspot_id: 's1', dealname: 'Beta Co', segment: 'SMB', amount: 14000, owner: 'Noah' },
    { hubspot_id: 's2', dealname: 'Gamma Co', segment: 'SMB', amount: 18000, owner: 'Noah' },
    { hubspot_id: 's3', dealname: 'Delta Co', segment: 'SMB', amount: 22000, owner: 'Ava' },
  ];

  const opened = [];
  const spec = {
    id: 'dist_strip',
    kind: 'distribution',
    dataset: 'ds',
    title: 'Deal Size by Segment',
    value_col: 'amount',
    group_col: 'segment',
    label_col: 'dealname',
    deal_id_col: 'hubspot_id',
    x_label: 'Deal Amount',
    color_map: { Enterprise: 'good', SMB: '#4A6FA5' },
    tooltip_cols: ['owner'],
  };
  const ctx = {
    datasets: { ds: { rows } },
    onOpenDeals: (ids) => opened.push(ids),
  };

  distribution(root, spec, ctx);
  assertSvgGeometryValid(root, 'distribution-grouped-strip');

  // Group labels & right-aligned readouts
  const labels = Array.from(root.querySelectorAll('.fv-label-text')).map((n) => n.textContent);
  assert.deepEqual(labels, ['Enterprise', 'SMB']);
  assert.ok(root.querySelector('.fv-med-pill'), 'Expected overall median pill for multi-group comparison');

  // IQR boxes (2 groups) + 8 individual dots
  const boxes = Array.from(root.querySelectorAll('rect.fv-mark'));
  const dots = Array.from(root.querySelectorAll('circle.fv-mark'));
  assert.equal(boxes.length, 2);
  assert.equal(dots.length, 8);

  // color_map applied
  assert.equal(boxes[0].getAttribute('fill'), 'var(--good, #007240)');
  assert.equal(boxes[1].getAttribute('fill'), '#4a6fa5');

  // SMB has n=3 < default min_sample=5 -> low sample dimmed & note shown
  assert.equal(boxes[0].getAttribute('data-low-sample'), null);
  assert.equal(boxes[1].getAttribute('data-low-sample'), 'true');
  assert.ok(root.querySelector('.fv-low-sample-note'));

  // Hovering first dot opens tooltip with label_col + tooltip_cols and activates hover crosshair
  dots[0].dispatchEvent(new document.defaultView.Event('mouseenter'));
  const tip = root.querySelector('[role="tooltip"]');
  assert.ok(tip && !tip.hidden);
  assert.match(tip.textContent, /Acme/);
  assert.match(tip.textContent, /\$80,000/);
  assert.match(tip.textContent, /owner: Maya/);
  assert.ok(root.querySelector('.fv-hover-layer .fv-xhair'));
  dots[0].dispatchEvent(new document.defaultView.Event('mouseleave'));
  assert.equal(root.querySelector('.fv-hover-layer .fv-xhair'), null);

  // Clicking first dot opens single deal; clicking first IQR box opens all 5 Enterprise deals
  dots[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  boxes[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(opened, [['e1'], ['e1', 'e2', 'e3', 'e4', 'e5']]);

  // Determinism check: rendering again yields exact same dot coordinates
  const coords1 = dots.map((d) => `${d.getAttribute('cx')},${d.getAttribute('cy')}`);
  const { root: r2 } = makeHost();
  distribution(r2, spec, ctx);
  const coords2 = Array.from(r2.querySelectorAll('circle.fv-mark')).map((d) => `${d.getAttribute('cx')},${d.getAttribute('cy')}`);
  assert.deepEqual(coords1, coords2);
});

test('distribution supports mode=strip without group_col and $control.* resolution on value_col and group_col', () => {
  const { root } = makeHost();
  const rows = [
    { cycle_days: 18, amount: 25000, segment: 'SMB', rep: 'Maya' },
    { cycle_days: 32, amount: 65000, segment: 'Mid-Market', rep: 'Liam' },
    { cycle_days: 45, amount: 120000, segment: 'Enterprise', rep: 'Maya' },
  ];
  distribution(root, {
    id: 'dist_strip_single',
    dataset: 'ds',
    value_col: 'cycle_days',
    mode: 'strip',
    min_sample: 0,
  }, { datasets: { ds: { rows } } });
  assertSvgGeometryValid(root, 'distribution-strip-ungrouped');
  assert.equal(root.querySelectorAll('circle.fv-mark').length, 3);
  assert.equal(root.querySelector('.fv-low-sample-note'), null);

  // $control.* on value_col & group_col
  const { root: r2 } = makeHost();
  distribution(r2, {
    id: 'dist_ctrl',
    dataset: 'ds',
    value_col: '$control.metric',
    group_col: '$control.cut',
    min_sample: 0,
  }, {
    datasets: { ds: { rows } },
    localControls: [
      { id: 'metric', type: 'segmented', default: 'amount', options: [{ value: 'amount', format: 'money' }] },
      { id: 'cut', type: 'select', default: 'rep', options: [{ value: 'rep' }] },
    ],
    controlState: { metric: 'amount', cut: 'rep' },
  });
  assertSvgGeometryValid(r2, 'distribution-control-ref');
  const labels = Array.from(r2.querySelectorAll('.fv-label-text')).map((n) => n.textContent);
  assert.deepEqual(labels, ['Maya', 'Liam']);
});

test('BUG-22: distribution never fabricates Unavailable cross_filter values or leaks group_col into mismatched cross_filter.field', () => {
  // 1. Sparse null/undefined group_col in grouped strip & stacked histogram
  const sparseRows = [
    { amount: 20000, segment: null, owner: 'Maya', hubspot_id: 'u1' },
    { amount: 40000, segment: undefined, owner: 'Maya', hubspot_id: 'u2' },
    { amount: 60000, segment: 'Enterprise', owner: 'Liam', hubspot_id: 'e1' },
    { amount: 90000, segment: 'Enterprise', owner: 'Liam', hubspot_id: 'e2' },
  ];
  const cfEvents = [];
  const opened = [];

  // Grouped strip with cross_filter on segment: clicking Unavailable IQR box must NOT emit segment='Unavailable'
  const { document: d1, root: r1 } = makeHost();
  distribution(r1, {
    id: 'dist_bug22_strip',
    dataset: 'ds',
    value_col: 'amount',
    group_col: 'segment',
    deal_id_col: 'hubspot_id',
    cross_filter: { field: 'segment' },
  }, {
    datasets: { ds: { rows: sparseRows } },
    onCrossFilterChange: (next) => cfEvents.push(next),
    onOpenDeals: (ids) => opened.push(ids),
  });
  const stripBoxes = Array.from(r1.querySelectorAll('rect.fv-mark'));
  assert.equal(stripBoxes.length, 2);
  // First group is Unavailable (null/undefined): should NOT emit cross-filter, falls through to onOpenDeals
  stripBoxes[0].dispatchEvent(new d1.defaultView.Event('click', { bubbles: true }));
  assert.equal(cfEvents.length, 0);
  assert.deepEqual(opened, [['u1', 'u2']]);
  // Second group is Enterprise (non-null): emits cross-filter cleanly
  stripBoxes[1].dispatchEvent(new d1.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(cfEvents, [{ field: 'segment', value: 'Enterprise', blockId: 'dist_bug22_strip' }]);

  // Stacked histogram with cross_filter on segment: Unavailable bar must NOT emit segment='Unavailable'
  const cfHist = [];
  const openedHist = [];
  const { document: d2, root: r2 } = makeHost();
  distribution(r2, {
    id: 'dist_bug22_hist',
    dataset: 'ds',
    value_col: 'amount',
    group_col: 'segment',
    mode: 'histogram',
    bins: 4,
    deal_id_col: 'hubspot_id',
    cross_filter: { field: 'segment' },
  }, {
    datasets: { ds: { rows: sparseRows } },
    onCrossFilterChange: (next) => cfHist.push(next),
    onOpenDeals: (ids) => openedHist.push(ids),
  });
  const histBars = Array.from(r2.querySelectorAll('rect.fv-mark'));
  // First bar contains u1 (amount 20000, segment: null)
  histBars[0].dispatchEvent(new d2.defaultView.Event('click', { bubbles: true }));
  assert.equal(cfHist.length, 0);
  assert.deepEqual(openedHist, [['u1']]);

  // 2. Mismatched cross_filter.field ('owner') while group_col is 'segment':
  //    clicking Enterprise IQR box or Enterprise histogram bar must NOT leak 'Enterprise' into 'owner'
  const cfMismatch = [];
  const { document: d3, root: r3 } = makeHost();
  distribution(r3, {
    id: 'dist_bug22_mismatch_strip',
    dataset: 'ds',
    value_col: 'amount',
    group_col: 'segment',
    cross_filter: { field: 'owner' },
  }, {
    datasets: { ds: { rows: sparseRows } },
    onCrossFilterChange: (next) => cfMismatch.push(next),
  });
  // Clicking IQR box must NOT emit owner='Enterprise'
  r3.querySelectorAll('rect.fv-mark')[1].dispatchEvent(new d3.defaultView.Event('click', { bubbles: true }));
  assert.equal(cfMismatch.length, 0);
  // Clicking an individual dot WITH owner='Maya' DOES emit owner='Maya'
  r3.querySelectorAll('circle.fv-mark')[0].dispatchEvent(new d3.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(cfMismatch, [{ field: 'owner', value: 'Maya', blockId: 'dist_bug22_mismatch_strip' }]);

  const cfMismatchHist = [];
  const { document: d4, root: r4 } = makeHost();
  distribution(r4, {
    id: 'dist_bug22_mismatch_hist',
    dataset: 'ds',
    value_col: 'amount',
    group_col: 'segment',
    mode: 'histogram',
    bins: 4,
    cross_filter: { field: 'owner' },
  }, {
    datasets: { ds: { rows: sparseRows } },
    onCrossFilterChange: (next) => cfMismatchHist.push(next),
  });
  for (const bar of r4.querySelectorAll('rect.fv-mark')) {
    bar.dispatchEvent(new d4.defaultView.Event('click', { bubbles: true }));
  }
  assert.equal(cfMismatchHist.length, 0);
});

// ---------- dumbbell ----------

test('dumbbell renders positive/negative/zero/null deltas, semantic colors, custom legend, tooltip_cols, and cross-filter', () => {
  const { document, root } = makeHost();
  const rows = [
    { rep: 'Maya', prior_win_rate: 24.0, current_win_rate: 32.4, closed_count: 14, segment: 'Enterprise', deal_ids: ['d1', 'd2'] },
    { rep: 'Liam', prior_win_rate: 31.5, current_win_rate: 26.0, closed_count: 10, segment: 'Mid-Market', deal_ids: ['d3'] },
    { rep: 'Noah', prior_win_rate: 28.0, current_win_rate: 28.0, closed_count: 8, segment: 'SMB', deal_ids: ['d4'] },
    { rep: 'Ava', prior_win_rate: 22.0, current_win_rate: null, closed_count: 3, segment: 'SMB', deal_ids: ['d5'] },
    { rep: 'Zoe', prior_win_rate: null, current_win_rate: 36.0, closed_count: 9, segment: 'Enterprise', deal_ids: ['d6'] },
  ];

  let cf = null;
  dumbbell(root, {
    id: 'db_wr',
    kind: 'dumbbell',
    dataset: 'ds',
    title: 'Win Rate Shift by Rep',
    category_col: 'rep',
    start_col: 'prior_win_rate',
    end_col: 'current_win_rate',
    start_label: 'Prior Quarter',
    end_label: 'Current Quarter',
    x_label: 'Win Rate (%)',
    tooltip_cols: ['segment'],
    cross_filter: { field: 'rep' },
  }, {
    datasets: { ds: { rows } },
    onCrossFilterChange: (next) => { cf = next; },
  });

  assertSvgGeometryValid(root, 'dumbbell-win-rate');

  // Legend displays start_label & end_label
  const legendItems = Array.from(root.querySelectorAll('.fv-legend-item')).map((n) => n.textContent);
  assert.deepEqual(legendItems, ['Prior Quarter', 'Current Quarter']);

  // Preserve order when sort='none'
  const cats = Array.from(root.querySelectorAll('.fv-label-text')).map((n) => n.textContent);
  assert.deepEqual(cats, ['Maya', 'Liam', 'Noah', 'Ava', 'Zoe']);

  // Delta readouts & semantic fills
  const rowGroups = Array.from(root.querySelectorAll('g.fv-mark'));
  assert.equal(rowGroups.length, 5);
  const deltaTexts = rowGroups.map((g) => g.querySelector('text').textContent);
  const deltaFills = rowGroups.map((g) => g.querySelector('text').getAttribute('fill'));
  assert.deepEqual(deltaTexts, ['+8.4 pts', '\u22125.5 pts', '0.0 pts', 'Unavailable', 'Unavailable']);
  assert.equal(deltaFills[0], 'var(--good, #007240)');
  assert.equal(deltaFills[1], 'var(--bad, #BE260B)');
  assert.equal(deltaFills[2], 'var(--muted, #5C5F66)');
  assert.equal(deltaFills[3], 'var(--muted, #5C5F66)');

  // Zero delta (Noah) renders distinct coincident ring (6.5) + dot (3.5)
  const noahCircles = Array.from(rowGroups[2].querySelectorAll('circle')).map((c) => Number(c.getAttribute('r')));
  assert.deepEqual(noahCircles, [6.5, 3.5]);

  // Partial nulls render only the finite endpoint (1 circle, 0 connector lines)
  assert.equal(rowGroups[3].querySelectorAll('circle').length, 1);
  assert.equal(rowGroups[3].querySelectorAll('line').length, 0);
  assert.equal(rowGroups[4].querySelectorAll('circle').length, 1);
  assert.equal(rowGroups[4].querySelectorAll('line').length, 0);

  // Low sample (Ava closed_count=3 < 5)
  assert.equal(rowGroups[3].getAttribute('data-low-sample'), 'true');
  assert.ok(root.querySelector('.fv-low-sample-note'));

  // Hover row 0 highlights hover layer and displays rich tooltip including tooltip_cols
  rowGroups[0].dispatchEvent(new document.defaultView.Event('mouseenter'));
  const tip = root.querySelector('[role="tooltip"]');
  assert.ok(tip && !tip.hidden);
  assert.match(tip.textContent, /Maya/);
  assert.match(tip.textContent, /Prior Quarter: 24\.0%/);
  assert.match(tip.textContent, /Current Quarter: 32\.4%/);
  assert.match(tip.textContent, /Change: \+8\.4 pts/);
  assert.match(tip.textContent, /segment: Enterprise/);
  assert.ok(root.querySelector('.fv-hover-layer .fv-xhair'));
  assert.ok(root.querySelector('svg').classList.contains('has-hover'));
  rowGroups[0].dispatchEvent(new document.defaultView.Event('mouseleave'));
  assert.equal(root.querySelector('.fv-hover-layer .fv-xhair'), null);

  // Clicking row 1 triggers cross_filter
  rowGroups[1].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(cf, { field: 'rep', value: 'Liam', blockId: 'db_wr' });
});

test('dumbbell supports sorting (delta_desc, end_desc), money/days/multiple delta formats, color_map, deal drilldown, and $control.*', () => {
  const rows = [
    { channel: 'Outbound', prior_arr: 100000, current_arr: 85000, deal_ids: ['o1'] },
    { channel: 'Inbound', prior_arr: 120000, current_arr: 162000, deal_ids: ['i1', 'i2'] },
    { channel: 'Partner', prior_arr: 200000, current_arr: 215000, deal_ids: ['p1'] },
    { channel: 'Events', prior_arr: 50000, current_arr: null, deal_ids: ['e1'] },
  ];

  // sort: delta_desc
  const { document, root } = makeHost();
  let opened = null;
  dumbbell(root, {
    id: 'db_delta',
    dataset: 'ds',
    category_col: 'channel',
    start_col: 'prior_arr',
    end_col: 'current_arr',
    sort: 'delta_desc',
    deal_ids_col: 'deal_ids',
    color_map: { Partner: '#7A5AF8' },
  }, {
    datasets: { ds: { rows } },
    onOpenDeals: (ids) => { opened = ids; },
  });
  assertSvgGeometryValid(root, 'dumbbell-delta-desc');
  assert.deepEqual(
    Array.from(root.querySelectorAll('.fv-label-text')).map((n) => n.textContent),
    ['Inbound', 'Partner', 'Outbound', 'Events'],
  );
  const deltas = Array.from(root.querySelectorAll('g.fv-mark text')).map((n) => n.textContent);
  assert.deepEqual(deltas, ['+$42K', '+$15K', '\u2212$15K', 'Unavailable']);

  // color_map applied to Partner row (index 1 after delta_desc sort)
  const partnerCircles = root.querySelectorAll('g.fv-mark')[1].querySelectorAll('circle');
  assert.equal(partnerCircles[1].getAttribute('fill'), '#7a5af8');

  // Clicking Inbound row opens its source deal_ids
  root.querySelectorAll('g.fv-mark')[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(opened, ['i1', 'i2']);

  // sort: end_desc
  const { root: r2 } = makeHost();
  dumbbell(r2, {
    category_col: 'channel',
    start_col: 'prior_arr',
    end_col: 'current_arr',
    sort: 'end_desc',
  }, rows);
  assertSvgGeometryValid(r2, 'dumbbell-end-desc');
  assert.deepEqual(
    Array.from(r2.querySelectorAll('.fv-label-text')).map((n) => n.textContent),
    ['Partner', 'Inbound', 'Outbound', 'Events'],
  );

  // Days format + $control.* resolution
  const { root: r3 } = makeHost();
  dumbbell(r3, {
    dataset: 'ds',
    category_col: 'seg',
    start_col: '$control.s',
    end_col: '$control.e',
  }, {
    datasets: { ds: { rows: [{ seg: 'Mid-Market', prior_cycle_days: 52, current_cycle_days: 38 }] } },
    localControls: [
      { id: 's', type: 'select', default: 'prior_cycle_days', options: [{ value: 'prior_cycle_days', format: 'days' }] },
      { id: 'e', type: 'select', default: 'current_cycle_days', options: [{ value: 'current_cycle_days', format: 'days' }] },
    ],
    controlState: { s: 'prior_cycle_days', e: 'current_cycle_days' },
  });
  assertSvgGeometryValid(r3, 'dumbbell-days-control');
  assert.equal(r3.querySelector('g.fv-mark text').textContent, '\u221214d');
});

// ---------- Edge Cases, Extreme Numerics, XSS Fuzz & Security ----------

test('EDGE CASES: empty, all-null/NaN/Infinity, single-row, identical values, negative spans, and high-cardinality geometry', () => {
  // 1. Empty rows
  for (const [name, fn, spec] of [
    ['distribution-empty', distribution, { value_col: 'v' }],
    ['dumbbell-empty', dumbbell, { category_col: 'c', start_col: 's', end_col: 'e' }],
  ]) {
    const { root } = makeHost();
    fn(root, spec, []);
    assert.ok(root.querySelector('.fv-empty'), `${name}: expected .fv-empty`);
    assert.equal(root.querySelector('svg'), null);
  }

  // 2. All-null / NaN / Infinity / cannot_compute / boolean
  const badRows = [
    { c: 'A', v: null, s: null, e: undefined },
    { c: 'B', v: NaN, s: 'cannot_compute', e: Infinity },
    { c: 'C', v: -Infinity, s: '', e: true },
  ];
  for (const [name, fn, spec] of [
    ['distribution-unavail', distribution, { value_col: 'v' }],
    ['distribution-strip-unavail', distribution, { value_col: 'v', group_col: 'c' }],
    ['dumbbell-unavail', dumbbell, { category_col: 'c', start_col: 's', end_col: 'e' }],
  ]) {
    const { root } = makeHost();
    fn(root, spec, badRows);
    assert.ok(root.querySelector('.fv-empty'), `${name}: expected unavailable empty state`);
    assert.match(root.textContent, /Unavailable/);
  }

  // 3. Single row & identical flat values (including zero and negative)
  for (const [label, fn, spec, rows] of [
    ['dist-single-zero', distribution, { value_col: 'v' }, [{ v: 0 }]],
    ['dist-single-neg', distribution, { value_col: 'v' }, [{ v: -45000 }]],
    ['dist-flat-5', distribution, { value_col: 'v' }, Array.from({ length: 5 }, () => ({ v: 50000 }))],
    ['dist-strip-single', distribution, { value_col: 'v', group_col: 'g' }, [{ g: 'Only', v: 42000 }]],
    ['db-single-flat', dumbbell, { category_col: 'c', start_col: 's', end_col: 'e' }, [{ c: 'Solo', s: 50, e: 50 }]],
    ['db-single-zero', dumbbell, { category_col: 'c', start_col: 's', end_col: 'e' }, [{ c: 'Zero', s: 0, e: 0 }]],
    ['db-mixed-sign', dumbbell, { category_col: 'c', start_col: 's', end_col: 'e', format: 'money' }, [
      { c: 'Net Contraction', s: 80000, e: -25000 },
      { c: 'Recovery', s: -40000, e: 60000 },
    ]],
    ['dist-mixed-sign', distribution, { value_col: 'v', format: 'money', x_label: 'Net ARR Delta' }, [
      { v: -120000 }, { v: -30000 }, { v: 0 }, { v: 45000 }, { v: 180000 }, { v: 320000 },
    ]],
    ['dist-tiny-decimals', distribution, { value_col: 'v', format: 'number' }, [
      { v: 0.001 }, { v: 0.0025 }, { v: 0.004 }, { v: 0.0072 }, { v: 0.0091 },
    ]],
    ['dist-huge-300', distribution, { value_col: 'amount', x_label: 'Deal Size' },
      Array.from({ length: 300 }, (_, i) => ({ amount: ((i * 7919) % 500000) + 5000, hubspot_id: `d-${i}` })),
    ],
    ['dist-strip-high-card', distribution, { value_col: 'amount', group_col: 'rep' },
      Array.from({ length: 120 }, (_, i) => ({ rep: `Rep ${i % 10} SuperLongNameOverflowTest`, amount: ((i * 3571) % 200000) + 10000 })),
    ],
    ['db-20-categories', dumbbell, { category_col: 'rep', start_col: 'prior', end_col: 'curr', format: 'pct', sort: 'delta_desc' },
      Array.from({ length: 20 }, (_, i) => ({ rep: `Account Executive Number ${i + 1}`, prior: 15 + i, curr: 10 + ((i * 7) % 40) })),
    ],
  ]) {
    const { root } = makeHost();
    fn(root, spec, rows);
    assertSvgGeometryValid(root, label);
  }
});

test('SECURITY & XSS: hostile strings stay inert text and source files contain zero forbidden patterns', () => {
  const xss = '<script>window.__xss=1</script><img src=x onerror=alert(1)>';
  const rows = [
    { group: xss, label: xss, note: xss, val: 42000, start: 20, end: 35, hubspot_id: 'x1' },
    { group: 'Safe', label: 'Deal "quote" <svg onload=alert(1)>', note: xss, val: 65000, start: 30, end: 25, hubspot_id: 'x2' },
  ];

  for (const [label, fn, spec] of [
    ['dist-hist-xss', distribution, { value_col: 'val', label_col: 'label', x_label: xss, y_label: xss, tooltip_cols: ['note'], title: xss }],
    ['dist-strip-xss', distribution, { value_col: 'val', group_col: 'group', label_col: 'label', x_label: xss, tooltip_cols: ['note'], title: xss }],
    ['dumbbell-xss', dumbbell, { category_col: 'group', start_col: 'start', end_col: 'end', start_label: xss, end_label: xss, x_label: xss, tooltip_cols: ['note'], title: xss }],
  ]) {
    const { document, root } = makeHost();
    fn(root, spec, rows);
    assertSvgGeometryValid(root, label);
    assert.equal(root.querySelectorAll('script').length, 0, `${label}: injected <script>`);
    assert.equal(root.querySelectorAll('img').length, 0, `${label}: injected <img>`);
    // Also trigger hover tooltip with hostile data
    const firstMark = root.querySelector('.fv-mark');
    assert.ok(firstMark);
    firstMark.dispatchEvent(new document.defaultView.Event('mouseenter'));
    assert.equal(root.querySelectorAll('script').length, 0, `${label}: tooltip injected <script>`);
    assert.equal(root.querySelectorAll('img').length, 0, `${label}: tooltip injected <img>`);
  }

  // Static CSP/security check on both new primitive files
  const forbidden = [
    /\beval\s*\(/,
    /\bnew\s+Function\b/,
    /\.innerHTML\b/,
    /\.outerHTML\b/,
    /insertAdjacentHTML\b/,
    /\bfetch\s*\(/,
    /\bXMLHttpRequest\b/,
    /\bWebSocket\b/,
    /<\/script/i,
    /https?:\/\//i,
  ];
  for (const file of ['distribution.js', 'dumbbell.js']) {
    const src = readFileSync(new URL(`./${file}`, import.meta.url), 'utf8');
    // Strip single-line comments only for the URL check (keep all code checked for everything)
    for (const re of forbidden) {
      assert.equal(re.test(src), false, `Forbidden pattern ${re} found in viz/${file}`);
    }
  }
});
