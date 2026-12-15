import assert from 'node:assert/strict';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import {
  area,
  bar,
  callout,
  combo,
  funnel,
  heatmap,
  line,
  renderBlock,
  renderBlocksGrid,
  table,
  waterfall,
} from './index.js';

function makeHost() {
  const { document } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return { document, root: document.getElementById('root') };
}

test('kpi_strip formats money/pct/multiple, renders sparkline, auto-derives items, and opens deals', () => {
  const { root } = makeHost();
  let opened = null;
  renderBlock(root, {
    id: 'kpis',
    kind: 'kpi_strip',
    dataset: 'kpi_ds',
    items: [
      { label: 'Closed Won', field: 'closed_won', format: 'money', delta: '+14.2%', tone: 'good', deal_ids_col: 'won_ids', sparkline: [10, 20, 35] },
      { label: 'Win Rate', field: 'win_rate', format: 'pct', tone: 'moderate' },
      { label: 'Coverage', field: 'coverage', format: 'multiple' },
    ],
  }, {
    datasets: {
      kpi_ds: {
        columns: [{ name: 'closed_won', type: 'numeric' }, { name: 'win_rate', type: 'numeric' }, { name: 'coverage', type: 'numeric' }, { name: 'won_ids', type: 'text[]' }],
        rows: [{ closed_won: 420000, win_rate: 32.5, coverage: 3.4, won_ids: ['d-101'] }],
      },
    },
    onOpenDeals: (ids) => { opened = ids; },
  });

  assert.match(root.textContent, /\$420,000/);
  assert.match(root.textContent, /32\.5%/);
  assert.match(root.textContent, /3\.4x/);
  assert.ok(root.querySelector('svg.fv-spark[aria-hidden="true"]'));
  root.querySelector('button.fv-kpi-tile').click();
  assert.deepEqual(opened, ['d-101']);

  // Auto-derive items when omitted
  const { root: r2 } = makeHost();
  renderBlock(r2, { id: 'auto_kpi', kind: 'kpi_strip', dataset: 'ds' }, {
    datasets: { ds: { columns: ['rep', 'won_amount'], column_types: ['text', 'numeric'], rows: [{ rep: 'Alex', won_amount: 150000 }] } },
  });
  assert.match(r2.textContent, /\$150,000/);

  // Informational tone ('info') without explicit delta does NOT fabricate a "Watch" badge,
  // while 'info' WITH an explicit delta renders the delta text cleanly.
  const { root: r3 } = makeHost();
  renderBlock(r3, {
    id: 'info_kpi',
    kind: 'kpi_strip',
    dataset: 'ds',
    items: [
      { label: 'Model Tier', field: 'tier', format: 'text', tone: 'info' },
      { label: 'Sample Size', field: 'n', format: 'count', tone: 'info', delta: '142 closed' },
      { label: 'Watch Metric', field: 'n', format: 'count', tone: 'moderate' },
    ],
  }, {
    datasets: { ds: { rows: [{ tier: 'Tier 2', n: 142 }] } },
  });
  const infoTiles = [...r3.querySelectorAll('.fv-kpi-tile')];
  assert.equal(infoTiles[0].querySelector('.fv-kpi-delta'), null);
  assert.doesNotMatch(infoTiles[0].textContent, /Watch/);
  assert.equal(infoTiles[1].querySelector('.fv-kpi-delta')?.textContent, '142 closed');
  assert.equal(infoTiles[2].querySelector('.fv-kpi-delta')?.textContent, 'Watch');
});

test('funnel sorts by order_col, falls back to count_col, and renders step %', () => {
  const { root } = makeHost();
  renderBlock(root, {
    id: 'f1',
    kind: 'funnel',
    dataset: 'f_ds',
    stage_col: 'stage',
    order_col: 'ord',
    count_col: 'cnt',
    days_col: 'days',
  }, {
    datasets: {
      f_ds: {
        rows: [
          { stage: 'Proposal', ord: 2, cnt: 10, days: 12 },
          { stage: 'Discovery', ord: 1, cnt: 20, days: 8 },
        ],
      },
    },
  });
  const texts = Array.from(root.querySelectorAll('.fv-label-text')).map((n) => n.textContent);
  assert.deepEqual(texts, ['Discovery', 'Proposal']);
  assert.match(root.textContent, /50\.0%/);
});

test('bar renders vertical, horizontal, auto-flipped horizontal, stacked, limit+Other, target, and Tier-2 3-arg call', () => {
  const { root } = makeHost();
  renderBlock(root, {
    id: 'b_horiz',
    kind: 'bar',
    orientation: 'horizontal',
    dataset: 'b_ds',
    x: 'won',
    y: 'rep',
    limit: 2,
    target: 200000,
  }, {
    datasets: {
      b_ds: {
        columns: ['rep', 'won'],
        column_types: ['text', 'numeric'],
        rows: [
          { rep: 'Alex', won: 260000 },
          { rep: 'Jordan', won: 190000 },
          { rep: 'Sam', won: 50000 },
        ],
      },
    },
  });
  assert.equal(root.querySelectorAll('svg:not([aria-hidden="true"]) rect').length, 3);
  assert.match(root.textContent, /Other/);
  assert.match(root.textContent, /\$260,000/);
  assert.ok(root.querySelector('line.fv-ref-line'));

  // Stacked 100% vertical bar
  const { root: r2 } = makeHost();
  renderBlock(r2, {
    id: 'b_stack',
    kind: 'bar',
    dataset: 's_ds',
    x: 'q',
    y: 'amt',
    series: 'seg',
    stack: '100%',
  }, {
    datasets: {
      s_ds: {
        rows: [
          { q: 'Q1', seg: 'Ent', amt: 75 },
          { q: 'Q1', seg: 'MM', amt: 25 },
        ],
      },
    },
  });
  assert.equal(r2.querySelectorAll('rect').length, 2);
  assert.match(r2.textContent, /Ent/);

  // Tier-2 3-arg convenience call: viz.bar(host, { x: 'age_days', y: 'dealname' }, rows)
  const { root: r3 } = makeHost();
  bar(r3, { x: 'age_days', y: 'dealname' }, [
    { dealname: 'Acme', age_days: 45 },
    { dealname: 'Beacon', age_days: 19 },
  ]);
  assert.equal(r3.querySelectorAll('svg rect').length, 2);
  assert.match(r3.textContent, /Acme/);

  // Tier-2 2-arg convenience call: viz.bar(host, { rows, x: 'segment', y: 'total' })
  const { root: r4 } = makeHost();
  bar(r4, {
    rows: [
      { segment: 'Enterprise', total: 310000 },
      { segment: 'SMB', total: 85000 },
    ],
    x: 'segment',
    y: 'total',
  });
  assert.equal(r4.querySelectorAll('svg rect').length, 2);
  assert.match(r4.textContent, /Enterprise/);
  assert.match(r4.textContent, /310,000/);
});

test('line, area, waterfall, heatmap, scatter, and combo render accurately with low-sample & drilldown', () => {
  const { root } = makeHost();
  let openedDeals = null;
  renderBlocksGrid(root, {
    blocks: [
      {
        id: 'l1',
        kind: 'line',
        span: 6,
        dataset: 'ts',
        x: 'm',
        y: 'v',
        benchmark_col: 'b',
      },
      {
        id: 'a1',
        kind: 'area',
        span: 6,
        dataset: 'ts',
        x: 'm',
        y: 'v',
      },
      {
        id: 'w1',
        kind: 'waterfall',
        span: 6,
        dataset: 'wf',
        category_col: 'step',
        value_col: 'amt',
        type_col: 't',
      },
      {
        id: 'h1',
        kind: 'heatmap',
        span: 6,
        dataset: 'hm',
        x: 'src',
        y: 'seg',
        value_col: 'wr',
        count_col: 'n',
        min_sample: 5,
      },
      {
        id: 's1',
        kind: 'scatter',
        span: 6,
        dataset: 'sc',
        x: 'days',
        y: 'amt',
        size_col: 'amt',
        color_col: 'seg',
        label_col: 'name',
        deal_id_col: 'id',
      },
      {
        id: 'c1',
        kind: 'combo',
        span: 6,
        dataset: 'cb',
        x: 'q',
        bar_y: 'deals',
        line_y: 'rate',
      },
    ],
  }, {
    datasets: {
      ts: { rows: [{ m: 'Jan', v: 100, b: 90 }, { m: 'Feb', v: null, b: 95 }, { m: 'Mar', v: 140, b: 110 }] },
      wf: { rows: [{ step: 'Start', amt: 100, t: 'subtotal' }, { step: 'Won', amt: 50, t: 'positive' }, { step: 'Lost', amt: -20, t: 'negative' }, { step: 'End', amt: 130, t: 'total' }] },
      hm: { rows: [{ seg: 'Ent', src: 'In', wr: 42, n: 12 }, { seg: 'Ent', src: 'Out', wr: 20, n: 3 }] },
      sc: { rows: [{ id: 'd-9', name: 'Apex', days: 22, amt: 150000, seg: 'Ent' }, { id: 'd-10', name: 'Beta', days: 40, amt: 90000, seg: 'MM' }] },
      cb: { rows: [{ q: 'Q1', deals: 12, rate: 28.5 }, { q: 'Q2', deals: 18, rate: 33.0 }] },
    },
    onOpenDeals: (ids) => { openedDeals = ids; },
  });

  // Null gap in line creates two M segments
  const linePaths = root.querySelectorAll('[data-block-id="l1"] svg path');
  assert.ok(linePaths.length >= 2);
  assert.ok(linePaths[1].getAttribute('d').split('M').length - 1 >= 2);

  // Area renders fill + stroke
  assert.ok(root.querySelectorAll('[data-block-id="a1"] svg path').length >= 2);

  // Waterfall renders 4 bars + connectors
  assert.equal(root.querySelectorAll('[data-block-id="w1"] svg rect').length, 4);

  // Heatmap low-sample dimming & disclosure
  const hmBlock = root.querySelector('[data-block-id="h1"]');
  assert.ok(hmBlock.querySelector('rect.low-sample[data-low-sample="true"]'));
  assert.match(hmBlock.textContent, /Low sample.*n < 5/i);
  assert.match(hmBlock.textContent, /n=12/);

  // Scatter click opens deal
  const scCircle = root.querySelector('[data-block-id="s1"] svg circle[tabindex="0"]');
  assert.ok(Number(scCircle.getAttribute('r')) >= 5);
  scCircle.dispatchEvent(new root.ownerDocument.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(openedDeals, ['d-9']);

  // Combo renders rect + path
  assert.equal(root.querySelectorAll('[data-block-id="c1"] svg rect').length, 2);
  assert.ok(root.querySelectorAll('[data-block-id="c1"] svg path').length >= 1);
});

test('table supports inferred columns, sort aria-sort, search, summary_row, pagination, and deal_link', () => {
  const { root } = makeHost();
  let openedUrl = null;
  renderBlock(root, {
    id: 't1',
    kind: 'table',
    dataset: 't_ds',
    page_size: 2,
    summary_row: { dealname: 'Total', amount: 305000 },
    columns: [
      { field: 'dealname', label: 'Deal', format: 'deal_link' },
      { field: 'stage', label: 'Stage', format: 'badge' },
      { field: 'score', label: 'Score', format: 'bar' },
      { field: 'amount', label: 'Amount', format: 'money', align: 'right' },
    ],
  }, {
    datasets: {
      t_ds: {
        rows: [
          { hubspot_id: 'd-1', dealname: 'Alpha', stage: 'Proposal', score: 80, amount: 95000 },
          { hubspot_id: 'd-2', dealname: 'Zeta', stage: 'Negotiation', score: 95, amount: 210000 },
          { hubspot_id: 'd-3', dealname: 'Gamma', stage: 'Demo', score: 40, amount: 50000 },
        ],
      },
    },
    dealsById: {
      'd-2': { hubspot_id: 'd-2', url: 'https://app.hubspot.com/contacts/999/record/0-3/d-2' },
    },
    onOpenLink: (u) => { openedUrl = u; },
  });

  // 2 paged rows + 1 summary row = 3 tr
  assert.equal(root.querySelectorAll('tbody tr').length, 3);
  root.querySelector('button[aria-label]')?.click();

  // Sort by Amount
  const amtBtn = Array.from(root.querySelectorAll('thead th button')).find((b) => b.textContent.includes('Amount'));
  amtBtn.click();
  assert.equal(root.querySelector('thead th[aria-sort]').getAttribute('aria-sort'), 'ascending');

  // Search filters rows
  const search = root.querySelector('input[type="search"]');
  search.value = 'Zeta';
  search.dispatchEvent(new root.ownerDocument.defaultView.Event('input'));
  assert.equal(root.querySelectorAll('tbody tr:not(.fv-summary-row)').length, 1);

  const link = root.querySelector('a.deal-link');
  assert.ok(link);
  link.click();
  assert.equal(openedUrl, 'https://app.hubspot.com/contacts/999/record/0-3/d-2');
});

test('callout interpolates tokens safely, handles Unavailable, and native_card + dataset errors isolate cleanly', () => {
  const { root } = makeHost();
  let fixedBlock = null;
  let nativeCalled = false;

  renderBlocksGrid(root, [
    {
      id: 'c_ok',
      kind: 'callout',
      span: 4,
      dataset: 'top',
      tone: 'good',
      template: '{{top[0].state}} won {{top[0].won}} ({{missing_col}} / {{owner_param}}).',
    },
    {
      id: 'n_ok',
      kind: 'native_card',
      span: 4,
      card: 'revenue_pulse:pacing',
    },
    {
      id: 'bad_blk',
      kind: 'table',
      span: 4,
      title: 'Broken Block',
      dataset: 'broken_ds',
    },
  ], {
    params: { owner_param: 'FY27' },
    datasets: {
      top: { columns: ['state', 'won'], column_types: ['text', 'numeric'], rows: [{ state: 'California', won: 325000 }] },
      broken_ds: {
        columns: ['dealname'],
        rows: [],
        error: { code: 'undefined_column', message: 'missing_col does not exist', hint: 'Try dealname' },
      },
    },
    renderNativeCard: (el) => {
      nativeCalled = true;
      el.textContent = 'Pacing 55%';
    },
    onFixWithClaude: (blk) => { fixedBlock = blk.id; },
  });

  const cText = root.querySelector('[data-block-id="c_ok"]').textContent;
  assert.match(cText, /California won \$325,000 \(Unavailable \/ FY27\)\./);
  assert.equal(cText.includes('{{'), false);
  assert.equal(nativeCalled, true);

  const errEl = root.querySelector('[data-block-id="bad_blk"]');
  assert.match(errEl.textContent, /missing_col/);
  const btns = Array.from(errEl.querySelectorAll('button'));
  btns.find((b) => b.textContent === 'Show governed data').click();
  assert.match(errEl.textContent, /broken_ds/);
  btns.find((b) => b.textContent === 'Fix with Claude').click();
  assert.equal(fixedBlock, 'bad_blk');
});

test('heatmap omits tabindex/role on null cells and all-null charts render honest Unavailable state', () => {
  const { root: hmHost } = makeHost();
  heatmap(hmHost, { x: 'src', y: 'seg', value_col: 'wr' }, [
    { seg: 'Ent', src: 'In', wr: 42 },
    { seg: 'MM', src: 'Out', wr: 18 },
  ]);
  // 2x2 matrix = 4 rects, only 2 populated cells get tabindex="0" & role="button"
  assert.equal(hmHost.querySelectorAll('svg rect').length, 4);
  assert.equal(hmHost.querySelectorAll('svg rect[tabindex="0"]').length, 2);
  assert.equal(hmHost.querySelectorAll('svg rect[role="button"]').length, 2);

  // All-null / cannot_compute / NaN across waterfall, funnel, bar, bar 100%, line, area, combo
  const cases = [
    [waterfall, { category_col: 's', value_col: 'v', type_col: 't', format: 'money' }, [{ s: 'S1', v: null, t: 'subtotal' }, { s: 'S2', v: 'cannot_compute', t: 'positive' }]],
    [funnel, { stage_col: 's', value_col: 'v' }, [{ s: 'A', v: null }, { s: 'B', v: 'cannot_compute' }]],
    [bar, { x: 's', y: 'v', format: 'money', target: 100 }, [{ s: 'A', v: null }, { s: 'B', v: 'cannot_compute' }]],
    [bar, { x: 's', y: 'v', series: 'g', stack: '100%' }, [{ s: 'A', g: 'X', v: null }, { s: 'A', g: 'Y', v: NaN }]],
    [line, { x: 's', y: 'v', format: 'money' }, [{ s: 'Jan', v: null }, { s: 'Feb', v: NaN }]],
    [area, { x: 's', y: 'v', format: 'money' }, [{ s: 'Jan', v: 'cannot_compute' }, { s: 'Feb', v: null }]],
    [combo, { x: 's', bar_y: 'amt', line_y: 'rate' }, [{ s: 'Jan', amt: null, rate: 'cannot_compute' }, { s: 'Feb', amt: NaN, rate: null }]],
  ];
  for (const [fn, spec, rows] of cases) {
    const { root } = makeHost();
    fn(root, spec, rows);
    assert.equal(root.querySelector('svg'), null, `${fn.name} should not render fake SVG axes`);
    assert.match(root.textContent, /Unavailable/);
    assert.equal(root.textContent.includes('$0'), false);
    assert.equal(root.textContent.includes('$1'), false);
    assert.equal(root.textContent.includes('0.0%'), false);
  }

  // Partial null waterfall keeps running balance and labels null step as Unavailable (not $0)
  const { root: wfHost } = makeHost();
  waterfall(wfHost, { category_col: 's', value_col: 'v', type_col: 't', format: 'money' }, [
    { s: 'Start', v: 100, t: 'subtotal' },
    { s: 'Gap', v: 'cannot_compute', t: 'positive' },
    { s: 'Add', v: 40, t: 'positive' },
  ]);
  const barLabels = Array.from(wfHost.querySelectorAll('svg text.fv-axis-text[text-anchor="middle"]')).map((n) => n.textContent);
  assert.deepEqual(barLabels, ['$100', 'Unavailable', '$40']);
  const gapMark = wfHost.querySelectorAll('svg rect[tabindex="0"]')[1];
  assert.match(gapMark.getAttribute('aria-label'), /Gap: Unavailable/);

  // Partial null funnel with null stage 0 must NOT render 100.0% on stage 0
  const { root: fnHost } = makeHost();
  funnel(fnHost, { stage_col: 's', value_col: 'v' }, [
    { s: 'Lead', v: null },
    { s: 'Opp', v: 25 },
  ]);
  assert.equal(fnHost.textContent.includes('100.0%'), false);
  assert.match(fnHost.textContent, /Unavailable \(Unavailable\)/);
});

test('table supports snake_case deals_by_id, summary_row fv-num alignment, and null-tie sort', () => {
  const { root } = makeHost();
  table(root, {
    id: 't_snake',
    dataset: 'ds',
    summary_row: { dealname: 'Total', amount: 150000 },
    columns: [
      { field: 'dealname', label: 'Deal', format: 'deal_link' },
      { field: 'amount', label: 'Amount', format: 'money' },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { hubspot_id: 'd-1', dealname: 'Alpha', amount: null },
          { hubspot_id: 'd-2', dealname: 'Beta', amount: undefined },
          { hubspot_id: 'd-3', dealname: 'Gamma', amount: 150000 },
        ],
      },
    },
    deals_by_id: {
      'd-1': { hubspot_id: 'd-1', url: 'https://app.hubspot.com/contacts/1/record/0-3/d-1' },
    },
  });

  assert.ok(root.querySelector('a.deal-link[href="https://app.hubspot.com/contacts/1/record/0-3/d-1"]'));
  const summaryCells = root.querySelectorAll('tr.fv-summary-row td');
  assert.equal(summaryCells[0].className, '');
  assert.equal(summaryCells[1].className, 'fv-num');

  // Sort by Amount with two null/undefined rows (should not throw and keep tie stable)
  const amtBtn = Array.from(root.querySelectorAll('thead th button')).find((b) => b.textContent.includes('Amount'));
  amtBtn.click();
  assert.equal(root.querySelector('thead th[aria-sort]').getAttribute('aria-sort'), 'ascending');
  const names = Array.from(root.querySelectorAll('tbody tr:not(.fv-summary-row) td:first-child')).map((td) => td.textContent);
  assert.deepEqual(names, ['Gamma', 'Alpha', 'Beta']);
});

test('bar stack 100% renders Unavailable (never 0.0%) for mixed valid and null/cannot_compute rows', () => {
  const mixedRows = [
    { s: 'Q1', seg: 'Ent', v: 100 },
    { s: 'Q1', seg: 'SMB', v: null },
    { s: 'Q2', seg: 'Ent', v: 'cannot_compute' },
    { s: 'Q2', seg: 'SMB', v: null },
  ];

  // Vertical multi-series 100% stacked
  const { root: vHost } = makeHost();
  bar(vHost, { x: 's', y: 'v', series: 'seg', stack: '100%' }, mixedRows);
  const vMarks = Array.from(vHost.querySelectorAll('svg rect[tabindex="0"]'));
  assert.deepEqual(
    vMarks.map((m) => m.getAttribute('aria-label')),
    ['Q1 Ent: 100.0%', 'Q1 SMB: Unavailable', 'Q2 Ent: Unavailable', 'Q2 SMB: Unavailable'],
  );
  assert.equal(vMarks[1].getAttribute('height'), '0');
  assert.equal(vMarks[2].getAttribute('height'), '0');
  assert.equal(vHost.textContent.includes('0.0%'), false);

  // Horizontal multi-series 100% stacked
  const { root: hHost } = makeHost();
  bar(hHost, { x: 's', y: 'v', series: 'seg', stack: '100%', orientation: 'horizontal' }, mixedRows);
  const hMarks = Array.from(hHost.querySelectorAll('svg rect[tabindex="0"]'));
  assert.deepEqual(
    hMarks.map((m) => m.getAttribute('aria-label')),
    ['Q1 Ent: 100.0%', 'Q1 SMB: Unavailable', 'Q2 Ent: Unavailable', 'Q2 SMB: Unavailable'],
  );
  assert.equal(hMarks[1].getAttribute('width'), '0');
  assert.equal(hMarks[2].getAttribute('width'), '0');
  assert.equal(hHost.textContent.includes('0.0%'), false);

  // Single-series 100% stacked (vertical & horizontal)
  const singleRows = [{ s: 'Q1', v: 100 }, { s: 'Q2', v: null }];
  for (const orientation of ['vertical', 'horizontal']) {
    const { root: sHost } = makeHost();
    bar(sHost, { x: 's', y: 'v', stack: '100%', orientation }, singleRows);
    const axisTexts = Array.from(sHost.querySelectorAll('svg text.fv-axis-text')).map((n) => n.textContent);
    assert.ok(axisTexts.includes('100.0%'), `${orientation} should include 100.0%`);
    assert.ok(axisTexts.includes('Unavailable'), `${orientation} should include Unavailable`);
    assert.equal(axisTexts.includes('0.0%'), false, `${orientation} must not leak 0.0%`);
    assert.deepEqual(
      Array.from(sHost.querySelectorAll('svg rect[tabindex="0"]')).map((m) => m.getAttribute('aria-label')),
      ['Q1: 100.0%', 'Q2: Unavailable'],
    );
  }
});

test('bar 100% stack with all-zero category reports Unavailable instead of 0.0% (vertical & horizontal)', () => {
  const zeroRows = [
    { cat: 'Q1', ser: 'Won', val: 0 },
    { cat: 'Q1', ser: 'Lost', val: 0 },
  ];
  for (const orientation of ['vertical', 'horizontal']) {
    const { root } = makeHost();
    bar(root, { x: 'cat', y: 'val', series: 'ser', stack: '100%', orientation }, zeroRows);
    const aria = Array.from(root.querySelectorAll('rect')).map((r) => r.getAttribute('aria-label') || '').join(' ');
    assert.match(aria, /Unavailable/, `${orientation} all-zero 100% stack must report Unavailable`);
    assert.doesNotMatch(aria, /0\.0%/, `${orientation} all-zero 100% stack must not invent 0.0%`);
  }
});

test('funnel null value stage does not draw a non-zero width bar rect', () => {
  const { root } = makeHost();
  funnel(root, { stage_col: 'stage', value_col: 'val' }, [
    { stage: 'S1', val: 100 },
    { stage: 'S2', val: null },
  ]);
  const s2 = Array.from(root.querySelectorAll('rect')).find((r) => (r.getAttribute('aria-label') || '').includes('S2'));
  assert.ok(!s2 || Number(s2.getAttribute('width')) === 0);
});

test('table resolves $control.<id> on columns[].field with option format and updates on control change', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    local_controls: [
      {
        id: 'metric_col',
        type: 'segmented',
        label: 'Metric',
        default: 'won_amt',
        options: [
          { value: 'won_amt', label: 'Won Amount', format: 'money' },
          { value: 'deal_cnt', label: 'Deal Count', format: 'count' },
        ],
      },
    ],
    blocks: [
      {
        id: 't_ctrl',
        kind: 'table',
        dataset: 'ds',
        span: 12,
        columns: [
          { field: 'owner_name', label: 'Owner' },
          { field: '$control.metric_col', label: 'Selected Metric' },
        ],
      },
    ],
  }, {
    datasets: {
      ds: {
        columns: [
          { name: 'owner_name', type: 'text' },
          { name: 'won_amt', type: 'numeric' },
          { name: 'deal_cnt', type: 'integer' },
        ],
        rows: [{ owner_name: 'Maya Lin', won_amt: 75000, deal_cnt: 2 }],
      },
    },
  });

  let cells = Array.from(root.querySelectorAll('tbody tr td')).map((td) => td.textContent);
  assert.deepEqual(cells, ['Maya Lin', '$75,000']);

  const cntBtn = Array.from(root.querySelectorAll('.fv-controls button')).find((b) => b.textContent === 'Deal Count');
  assert.ok(cntBtn);
  cntBtn.click();

  cells = Array.from(root.querySelectorAll('tbody tr td')).map((td) => td.textContent);
  assert.deepEqual(cells, ['Maya Lin', '2']);
});

test('BUG-22: waterfall and scatter do not fabricate cross_filter values from display labels on sparse missing-key rows', () => {
  const { root } = makeHost();
  const cfEvents = [];
  const dealEvents = [];
  renderBlocksGrid(root, [
    {
      id: 'wf_sparse',
      kind: 'waterfall',
      span: 6,
      dataset: 'wf_ds',
      step_col: 'step',
      value_col: 'amt',
      type_col: 't',
      cross_filter: { field: 'cf_key' },
    },
    {
      id: 'sc_sparse',
      kind: 'scatter',
      span: 6,
      dataset: 'sc_ds',
      x: 'x',
      y: 'y',
      color_col: 'grp',
      cross_filter: { field: 'cf_key' },
    },
  ], {
    datasets: {
      wf_ds: {
        rows: [
          { step: 'SparseStep', amt: 50, t: 'positive', deal_ids: ['d-wf-sparse'] },
          { step: 'OwnedStep', amt: 80, t: 'positive', cf_key: 'OwnedWF' },
        ],
      },
      sc_ds: {
        rows: [
          { x: 30, y: 40, grp: 'B', deal_ids: ['d-sc-sparse'] },
          { x: 60, y: 90, grp: 'A', cf_key: 'OwnedSC' },
        ],
      },
    },
    onCrossFilterChange: (cf) => { cfEvents.push(cf); },
    onOpenDeals: (ids) => { dealEvents.push(ids); },
  });

  const clickEv = () => new root.ownerDocument.defaultView.Event('click', { bubbles: true });
  const wfMarks = root.querySelectorAll('[data-block-id="wf_sparse"] svg rect[tabindex="0"]');
  assert.equal(wfMarks.length, 2);
  wfMarks[0].dispatchEvent(clickEv());
  assert.equal(cfEvents.length, 0);
  assert.deepEqual(dealEvents, [['d-wf-sparse']]);

  wfMarks[1].dispatchEvent(clickEv());
  assert.deepEqual(cfEvents, [{ field: 'cf_key', value: 'OwnedWF', blockId: 'wf_sparse' }]);

  const scMarks = root.querySelectorAll('[data-block-id="sc_sparse"] svg circle[tabindex="0"]');
  assert.equal(scMarks.length, 2);
  scMarks[0].dispatchEvent(clickEv());
  assert.equal(cfEvents.length, 1);
  assert.deepEqual(dealEvents, [['d-wf-sparse'], ['d-sc-sparse']]);

  scMarks[1].dispatchEvent(clickEv());
  assert.deepEqual(cfEvents, [
    { field: 'cf_key', value: 'OwnedWF', blockId: 'wf_sparse' },
    { field: 'cf_key', value: 'OwnedSC', blockId: 'sc_sparse' },
  ]);
});

test('Finding 3: callout without block.dataset applies local_controls and cross_filter to {{ds.col}}', () => {
  const { root } = makeHost();
  const dsRows = [
    { dealname: 'Acme Ent', segment: 'Enterprise', effective_amount: 1000 },
    { dealname: 'Beta SMB', segment: 'SMB', effective_amount: 500 },
  ];
  // 1. local_controls filters {{ds_deals.dealname}} when block.dataset is omitted
  callout(root, {
    id: 'c_multi',
    kind: 'callout',
    template: 'Top: {{ds_deals.dealname}} ({{ds_deals.effective_amount}})',
  }, {
    datasets: { ds_deals: { rows: dsRows } },
    localControls: [{ id: 'seg', type: 'select', label: 'Seg', field: 'segment', default: 'all', options: [{ value: 'all', label: 'All' }, { value: 'SMB', label: 'SMB' }] }],
    controlState: { seg: 'SMB' },
  });
  assert.equal(root.querySelector('.fv-callout').textContent, 'Top: Beta SMB ($500)');

  // 2. cross_filter filters {{ds_deals.dealname}} when filter_by matches
  callout(root, {
    id: 'c_cf',
    kind: 'callout',
    filter_by: ['segment'],
    template: 'Top: {{ds_deals.dealname}}',
  }, {
    datasets: { ds_deals: { rows: dsRows } },
    crossFilter: { field: 'segment', value: 'SMB' },
  });
  assert.equal(root.querySelector('.fv-callout').textContent, 'Top: Beta SMB');
});

test('Finding 4: table deal_link renders interactive button invoking onOpenDeals when deals_truncated/safeUrl missing and supports deal_ids_col', () => {
  const { root } = makeHost();
  const opened = [];
  table(root, {
    id: 't_trunc',
    dataset: 'ds',
    deal_ids_col: 'matching_deals',
    columns: [
      { field: 'dealname', label: 'Deal', format: 'deal_link' },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { matching_deals: ['d-101'], dealname: 'Truncated Deal A' },
          { matching_deals: ['d-201', 'd-202'], dealname: 'Cohort Deals B' },
        ],
      },
    },
    dealsById: {},
    onOpenDeals: (ids, title) => { opened.push({ ids, title }); },
  });

  const btns = root.querySelectorAll('.fv-table tbody td button.deal-link');
  assert.equal(btns.length, 2);
  assert.equal(btns[0].textContent, 'Truncated Deal A');
  btns[0].click();
  btns[1].click();
  assert.deepEqual(opened, [
    { ids: ['d-101'], title: 'Truncated Deal A' },
    { ids: ['d-201', 'd-202'], title: 'Cohort Deals B' },
  ]);
});

test('Finding 2 (Chl-12): $control.<id> resolves deal_ids_col, deal_id_col, items[].deal_ids_col, and cross_filter.field on switch', () => {
  const { document, root } = makeHost();
  const opened = [];
  const cfEvents = [];

  renderBlocksGrid(root, {
    local_controls: [
      {
        id: 'ids',
        type: 'segmented',
        label: 'Cohort',
        default: 'ids_a',
        options: [
          { value: 'ids_a', label: 'Cohort A' },
          { value: 'ids_b', label: 'Cohort B' },
        ],
      },
      {
        id: 'cf_dim',
        type: 'select',
        label: 'Filter By',
        default: 'segment',
        options: [
          { value: 'segment', label: 'Segment' },
          { value: 'region', label: 'Region' },
        ],
      },
    ],
    blocks: [
      {
        id: 'k_ctrl',
        kind: 'kpi_strip',
        span: 12,
        dataset: 'ds',
        items: [
          { label: 'Active Cohort', field: 'amt', format: 'money', deal_ids_col: '$control.ids' },
        ],
      },
      {
        id: 'b_ctrl_cf',
        kind: 'bar',
        span: 6,
        dataset: 'ds',
        x: '$control.cf_dim',
        y: 'amt',
        cross_filter: { field: '$control.cf_dim' },
      },
      {
        id: 't_ctrl_ids',
        kind: 'table',
        span: 6,
        dataset: 'ds',
        deal_ids_col: '$control.ids',
        filter_by: ['$control.cf_dim'],
        columns: [
          { field: 'dealname', label: 'Deal', format: 'deal_link' },
          { field: 'segment', label: 'Segment' },
          { field: 'region', label: 'Region' },
        ],
      },
      {
        id: 's_ctrl_id',
        kind: 'scatter',
        span: 12,
        dataset: 'ds',
        x: 'days',
        y: 'amt',
        deal_id_col: '$control.ids',
      },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { dealname: 'Alpha', segment: 'Enterprise', region: 'West', amt: 120000, days: 10, ids_a: ['d-a1'], ids_b: ['d-b1', 'd-b2'] },
          { dealname: 'Beta', segment: 'SMB', region: 'East', amt: 50000, days: 20, ids_a: ['d-a2'], ids_b: ['d-b3'] },
        ],
      },
    },
    onOpenDeals: (ids, title) => opened.push({ ids, title }),
    onCrossFilterChange: (cf) => cfEvents.push(cf),
  });

  // Initial state: ids_a + segment
  const kpiBtn1 = root.querySelector('[data-block-id="k_ctrl"] button.fv-kpi-tile');
  assert.ok(kpiBtn1, 'kpi_strip tile renders as clickable button when $control.ids resolves to ids_a');
  kpiBtn1.click();
  const tblBtn1 = root.querySelector('[data-block-id="t_ctrl_ids"] button.deal-link');
  assert.ok(tblBtn1, 'table deal_link renders as button when $control.ids resolves to ids_a');
  tblBtn1.click();
  const scDot1 = root.querySelector('[data-block-id="s_ctrl_id"] svg circle[tabindex="0"]');
  scDot1.dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.deepEqual(opened, [
    { ids: ['d-a1'], title: 'Active Cohort' },
    { ids: ['d-a1'], title: 'Alpha' },
    { ids: ['d-a1'], title: 's_ctrl_id' === 's_ctrl_id' ? 'Source Deals' : '' },
  ]);

  // Initial cross_filter uses segment
  root.querySelector('[data-block-id="b_ctrl_cf"] svg rect[tabindex="0"]').dispatchEvent(
    new document.defaultView.Event('click', { bubbles: true }),
  );
  assert.deepEqual(cfEvents[0], { field: 'segment', value: 'Enterprise', blockId: 'b_ctrl_cf' });
  assert.equal(root.querySelectorAll('[data-block-id="t_ctrl_ids"] tbody tr').length, 1);

  // Clear cross-filter
  root.querySelector('[data-cross-filter-pill] button').click();
  assert.equal(root.querySelectorAll('[data-block-id="t_ctrl_ids"] tbody tr').length, 2);

  // Switch Cohort control -> Cohort B (ids_b) and Filter By -> Region (region)
  const cohortBBtn = Array.from(root.querySelectorAll('.fv-controls button')).find((b) => b.textContent === 'Cohort B');
  cohortBBtn.click();
  const sel = root.querySelector('.fv-controls select.fv-select');
  sel.options[1].selected = true;
  sel.dispatchEvent(new document.defaultView.Event('change'));

  opened.length = 0;
  root.querySelector('[data-block-id="k_ctrl"] button.fv-kpi-tile').click();
  root.querySelector('[data-block-id="t_ctrl_ids"] button.deal-link').click();
  assert.deepEqual(opened, [
    { ids: ['d-b1', 'd-b2'], title: 'Active Cohort' },
    { ids: ['d-b1', 'd-b2'], title: 'Alpha' },
  ]);

  // Cross-filter now emits region instead of segment and filters sibling table
  root.querySelector('[data-block-id="b_ctrl_cf"] svg rect[tabindex="0"]').dispatchEvent(
    new document.defaultView.Event('click', { bubbles: true }),
  );
  assert.deepEqual(cfEvents[cfEvents.length - 1], { field: 'region', value: 'West', blockId: 'b_ctrl_cf' });
  assert.equal(root.querySelectorAll('[data-block-id="t_ctrl_ids"] tbody tr').length, 1);
  assert.ok(root.querySelector('[data-cross-filter-pill="region:West"]'));
});

test('Gap 1 (Chl-13): callout passes resolved block from applyLocalControls to applyCrossFilter for filter_by: ["$control.<id>"]', () => {
  const { root } = makeHost();
  const rows1 = [
    { segment: 'Enterprise', region: 'East', total: 500 },
    { segment: 'Mid-Market', region: 'West', total: 200 },
  ];
  const rows2 = [
    { segment: 'Enterprise', region: 'East', total: 900 },
    { segment: 'Mid-Market', region: 'West', total: 350 },
  ];
  const localControls = [
    {
      id: 'dim',
      type: 'segmented',
      label: 'Dim',
      default: 'segment',
      options: [
        { value: 'segment', label: 'Segment' },
        { value: 'region', label: 'Region' },
      ],
    },
  ];

  // Single-dataset AND multi-dataset callout with filter_by: ['$control.dim']
  renderBlocksGrid(root, {
    local_controls: localControls,
    blocks: [
      { id: 'c_single', kind: 'callout', span: 6, dataset: 'ds1', filter_by: ['$control.dim'], template: 'Single: {{segment}} = {{total}}' },
      { id: 'c_multi', kind: 'callout', span: 6, filter_by: ['$control.dim'], template: 'Multi: {{ds2.segment}} = {{ds2.total}}' },
    ],
  }, {
    datasets: { ds1: { rows: rows1 }, ds2: { rows: rows2 } },
    crossFilter: { field: 'segment', value: 'Mid-Market' },
  });

  assert.equal(root.querySelector('[data-block-id="c_single"] .fv-callout').textContent, 'Single: Mid-Market = 200');
  assert.equal(root.querySelector('[data-block-id="c_multi"] .fv-callout').textContent, 'Multi: Mid-Market = 350');

  // Switch $control.dim -> region: segment crossFilter no longer matches, so unfiltered row 0 appears
  const regBtn = Array.from(root.querySelectorAll('.fv-controls button')).find((b) => b.textContent === 'Region');
  regBtn.click();
  assert.equal(root.querySelector('[data-block-id="c_single"] .fv-callout').textContent, 'Single: Enterprise = 500');
  assert.equal(root.querySelector('[data-block-id="c_multi"] .fv-callout').textContent, 'Multi: Enterprise = 900');

  // Direct callout() with crossFilter on region
  const { root: r2 } = makeHost();
  callout(r2, { id: 'c_direct', kind: 'callout', filter_by: ['$control.dim'], template: 'Direct: {{ds2.region}} = {{ds2.total}}' }, {
    datasets: { ds2: { rows: rows2 } },
    localControls,
    controlState: { dim: 'region' },
    crossFilter: { field: 'region', value: 'West' },
  });
  assert.equal(r2.querySelector('.fv-callout').textContent, 'Direct: West = 350');
});

test('Gap 2 (Chl-13): callout without block.dataset surfaces ds.error diagnostics via renderDatasetError instead of Unavailable', () => {
  const { root } = makeHost();
  let fixedBlock = null;
  renderBlocksGrid(root, [
    {
      id: 'c_err_multi',
      kind: 'callout',
      title: 'Multi-DS Callout',
      template: 'Result: {{failing_ds.total}} / {{healthy_ds.total}}',
    },
    {
      id: 'c_err_mixed',
      kind: 'callout',
      dataset: 'healthy_ds',
      title: 'Mixed Callout',
      template: 'Base={{total}} Second={{failing_obj.amt|money}}',
    },
  ], {
    datasets: {
      healthy_ds: { columns: ['total'], rows: [{ total: 100 }] },
      failing_ds: { columns: [], rows: [], error: 'column "bad_col" does not exist' },
      failing_obj: {
        columns: [{ name: 'dealname', type: 'text' }],
        rows: [],
        error: { code: 'undefined_column', message: 'amt does not exist', hint: 'Try effective_amount' },
      },
    },
    onFixWithClaude: (blk, err) => { fixedBlock = { id: blk.id, dataset: blk.dataset, msg: err.message }; },
  });

  const c1 = root.querySelector('[data-block-id="c_err_multi"]');
  assert.ok(c1.querySelector('.fv-error[role="alert"]'), 'renderBlock shows .fv-error alert for multi-ds callout');
  assert.match(c1.textContent, /column "bad_col" does not exist/);
  assert.equal(c1.textContent.includes('Unavailable'), false);
  const gov1 = Array.from(c1.querySelectorAll('button')).find((b) => b.textContent === 'Show governed data');
  assert.ok(gov1);
  gov1.click();
  assert.match(c1.textContent, /Dataset: failing_ds/);

  const fix1 = Array.from(c1.querySelectorAll('button')).find((b) => b.textContent === 'Fix with Claude');
  assert.ok(fix1);
  fix1.click();
  assert.deepEqual(fixedBlock, { id: 'c_err_multi', dataset: 'failing_ds', msg: 'column "bad_col" does not exist' });

  const c2 = root.querySelector('[data-block-id="c_err_mixed"]');
  assert.ok(c2.querySelector('.fv-error[role="alert"]'), 'renderBlock shows .fv-error when template secondary ds fails');
  assert.match(c2.textContent, /amt does not exist/);
  assert.match(c2.textContent, /Try effective_amount/);

  // Direct callout() invocation also renders renderDatasetError
  const { root: directRoot } = makeHost();
  callout(directRoot, { id: 'c_direct_err', template: 'Result: {{failing_ds.total}}' }, {
    datasets: { failing_ds: { columns: [], rows: [], error: 'column "bad_col" does not exist' } },
  });
  assert.ok(directRoot.querySelector('.fv-error[role="alert"]'));
  assert.equal(directRoot.textContent.includes('Unavailable'), false);
});

test('Gap 3 (Chl-13): combo and scatter preserve independent per-field $control.<id> formats without cross-clobbering', () => {
  const { root } = makeHost();
  const comboBlk = { id: 'cb_ctrl', kind: 'combo', span: 6, dataset: 'cb_ds', x: 'q', bar_y: '$control.m1', line_y: '$control.m2' };
  const scatterBlk = { id: 'sc_ctrl', kind: 'scatter', span: 6, dataset: 'sc_ds', x: '$control.xc', y: '$control.yc', label_col: 'name' };
  const scatterPlainY = { id: 'sc_plain', kind: 'scatter', span: 6, dataset: 'sc_ds', x: '$control.xc', y: 'amount', label_col: 'name' };
  const lineWithXCtrl = { id: 'ln_xctrl', kind: 'line', span: 6, dataset: 'cb_ds', x: '$control.xc_period', y: 'amount' };

  renderBlocksGrid(root, {
    local_controls: [
      { id: 'm1', type: 'select', label: 'Bar', default: 'metric_a', options: [{ value: 'metric_a', label: 'Win Rate', format: 'pct' }] },
      { id: 'm2', type: 'select', label: 'Line', default: 'metric_b', options: [{ value: 'metric_b', label: 'Revenue', format: 'money' }] },
      { id: 'xc', type: 'select', label: 'X', default: 'metric_x', options: [{ value: 'metric_x', label: 'Cycle', format: 'days' }] },
      { id: 'yc', type: 'select', label: 'Y', default: 'metric_y', options: [{ value: 'metric_y', label: 'Deal Size', format: 'money' }] },
      { id: 'xc_period', type: 'select', label: 'Period', default: 'q', options: [{ value: 'q', label: 'Quarter', format: 'days' }] },
    ],
    blocks: [comboBlk, scatterBlk, scatterPlainY, lineWithXCtrl],
  }, {
    datasets: {
      cb_ds: {
        rows: [
          { q: 'Q1', metric_a: 20, metric_b: 50000, amount: 50000 },
          { q: 'Q2', metric_a: 40, metric_b: 150000, amount: 150000 },
        ],
      },
      sc_ds: {
        rows: [
          { name: 'A', metric_x: 14, metric_y: 50000, amount: 50000 },
          { name: 'B', metric_x: 30, metric_y: 125000, amount: 125000 },
        ],
      },
    },
  });

  // Input block objects were not mutated and JSON.stringify does not leak _fieldFormats
  assert.equal(Object.hasOwn(comboBlk, '_fieldFormats'), false);
  assert.equal(Object.hasOwn(comboBlk, 'format'), false);

  // Combo: bar_y uses pct (20.0% / 40.0%) and line_y uses money ($50K / $150,000)
  const cbText = root.querySelector('[data-block-id="cb_ctrl"]').textContent;
  assert.match(cbText, /20\.0%/);
  assert.match(cbText, /\$50K|\$100K|\$150K/);
  const cbMark0 = root.querySelector('[data-block-id="cb_ctrl"] svg rect[tabindex="0"]').getAttribute('aria-label');
  assert.match(cbMark0, /20\.0%/);
  assert.match(cbMark0, /\$50,000/);

  // Scatter: x uses days (14d / 30d) and y uses money ($50,000 / $125,000), NEVER 50,000d
  const scDots = root.querySelectorAll('[data-block-id="sc_ctrl"] svg circle[tabindex="0"]');
  assert.equal(scDots[0].getAttribute('aria-label'), 'A (14d, $50,000)');
  assert.equal(scDots[1].getAttribute('aria-label'), 'B (30d, $125,000)');
  const scText = root.querySelector('[data-block-id="sc_ctrl"]').textContent;
  assert.equal(scText.includes('50,000d'), false);
  assert.equal(scText.includes('100,000d'), false);

  // Scatter with $control x (days) + plain y ('amount'): y stays money ($50,000), not clobbered by x's days!
  const scPlainDots = root.querySelectorAll('[data-block-id="sc_plain"] svg circle[tabindex="0"]');
  assert.equal(scPlainDots[0].getAttribute('aria-label'), 'A (14d, $50,000)');

  // Line with $control x (days) + plain y ('amount'): y stays money ($50,000), not clobbered by x's days!
  const lnDot0 = root.querySelector('[data-block-id="ln_xctrl"] svg circle[tabindex="0"]').getAttribute('aria-label');
  assert.match(lnDot0, /\$50,000/);
  assert.equal(lnDot0.includes('50,000d'), false);
});

test('Gap 1 (Chl-14): callout formats {{ds.col|fmt}}, {{ds[idx].col|fmt}}, and {{col|fmt}} without degrading to Unavailable', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, [
    {
      id: 'c_fmt',
      kind: 'callout',
      dataset: 'q_main',
      template: 'Plain={{q_main.rev}} Money={{q_main.rev|money}} Compact={{q_main[0].rev|compactMoney}} Bare={{rev|money}} Pct={{q_main.rate|pct}} Date={{q_main.dt|date}} Param={{goal|money}} Null={{q_main.missing_val|money}}',
    },
  ], {
    params: { goal: 250000 },
    datasets: {
      q_main: {
        columns: ['rev', 'rate', 'dt', 'missing_val'],
        rows: [{ rev: 120000, rate: 42.5, dt: '2026-11-18', missing_val: 'cannot_compute' }],
      },
    },
  });

  const txt = root.querySelector('[data-block-id="c_fmt"] .fv-callout').textContent;
  assert.equal(
    txt,
    'Plain=120,000 Money=$120,000 Compact=$120K Bare=$120,000 Pct=42.5% Date=18 Nov 2026 Param=$250,000 Null=Unavailable',
  );
});

test('Gap 2 (Chl-14): table ignores invalid array summary_row and renders column-keyed summary_row map', () => {
  const { root: r1 } = makeHost();
  table(r1, {
    id: 't_bad_sr',
    columns: [{ field: 'grp', label: 'Group' }, { field: 'rev', label: 'Rev', format: 'money' }],
    summary_row: ['Total', 150],
  }, { datasets: { ds: { rows: [{ grp: 'Ent', rev: 150 }] } } });
  assert.equal(r1.querySelectorAll('tr.fv-summary-row').length, 0);

  const { root: r2 } = makeHost();
  table(r2, {
    id: 't_good_sr',
    columns: [{ field: 'grp', label: 'Group' }, { field: 'rev', label: 'Rev', format: 'money' }],
    summary_row: { grp: 'Total', rev: 150 },
  }, { datasets: { ds: { rows: [{ grp: 'Ent', rev: 150 }] } } });
  const srCells = Array.from(r2.querySelectorAll('tr.fv-summary-row td')).map((td) => td.textContent);
  assert.deepEqual(srCells, ['Total', '$150']);
});

test('Gap 2 (Chl-15): table.summary_row with $control.<id> column uses concrete option keys and updates dynamically on toggle', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    id: 'v_sr_ctrl',
    title: 'Summary Control',
    mode: 'blocks',
    local_controls: [
      {
        id: 'metric',
        type: 'pills',
        label: 'Metric',
        default: 'rev',
        options: [
          { value: 'rev', label: 'Revenue', format: 'money' },
          { value: 'cnt', label: 'Count', format: 'number' },
        ],
      },
    ],
    blocks: [
      {
        id: 't_ctrl_sr',
        kind: 'table',
        dataset: 'ds',
        columns: [
          { field: 'owner_name', label: 'Owner' },
          { field: '$control.metric', label: 'Value' },
        ],
        summary_row: { owner_name: 'Total', rev: 250000, cnt: 5 },
      },
    ],
  }, {
    datasets: {
      ds: {
        columns: ['owner_name', 'rev', 'cnt'],
        rows: [
          { owner_name: 'Alice', rev: 150000, cnt: 3 },
          { owner_name: 'Bob', rev: 100000, cnt: 2 },
        ],
      },
    },
  });

  const getSrCells = () => Array.from(root.querySelectorAll('[data-block-id="t_ctrl_sr"] tr.fv-summary-row td')).map((td) => td.textContent);
  assert.deepEqual(getSrCells(), ['Total', '$250,000']);

  const cntBtn = Array.from(root.querySelectorAll('.fv-controls button.fv-btn')).find((b) => b.textContent === 'Count');
  assert.ok(cntBtn);
  cntBtn.click();
  assert.deepEqual(getSrCells(), ['Total', '5']);
});

test('Chl-16 GAP-1: viz local_controls trims whitespace on option values, defaults, field, and controlState', () => {
  const { document, root } = makeHost();
  renderBlocksGrid(root, {
    id: 'v_trim',
    title: 'Trimmed Controls',
    mode: 'blocks',
    local_controls: [
      {
        id: 'metric',
        type: 'pills',
        label: 'Metric',
        default: ' rev ',
        options: [
          { value: ' rev ', label: 'Revenue', format: 'money' },
          { value: ' cnt ', label: 'Count', format: 'number' },
        ],
      },
      {
        id: 'seg',
        type: 'select',
        label: 'Segment',
        field: ' segment ',
        default: ' all ',
        options: [
          { value: ' all ', label: 'All' },
          { value: ' Enterprise ', label: 'Enterprise' },
        ],
      },
    ],
    blocks: [
      {
        id: 't_trim',
        kind: 'table',
        dataset: 'ds',
        columns: [
          { field: 'segment', label: 'Segment' },
          { field: '$control.metric', label: 'Value' },
        ],
        summary_row: { segment: 'Total', rev: 250000, cnt: 5 },
      },
    ],
  }, {
    datasets: {
      ds: {
        columns: ['segment', 'rev', 'cnt'],
        rows: [
          { segment: 'Enterprise', rev: 150000, cnt: 3 },
          { segment: 'SMB', rev: 100000, cnt: 2 },
        ],
      },
    },
  });

  const rowsText = () => Array.from(root.querySelectorAll('[data-block-id="t_trim"] tbody tr:not(.fv-summary-row)'))
    .map((tr) => Array.from(tr.querySelectorAll('td')).map((td) => td.textContent));
  const srText = () => Array.from(root.querySelectorAll('[data-block-id="t_trim"] tr.fv-summary-row td'))
    .map((td) => td.textContent);

  assert.deepEqual(rowsText(), [['Enterprise', '$150,000'], ['SMB', '$100,000']]);
  assert.deepEqual(srText(), ['Total', '$250,000']);
  assert.equal(root.textContent.includes('Unavailable'), false);

  const sel = root.querySelector('.fv-controls select.fv-select');
  sel.options[1].selected = true;
  sel.dispatchEvent(new document.defaultView.Event('change'));
  assert.deepEqual(rowsText(), [['Enterprise', '$150,000']]);

  const cntBtn = Array.from(root.querySelectorAll('.fv-controls button.fv-btn')).find((b) => b.textContent === 'Count');
  cntBtn.click();
  assert.deepEqual(rowsText(), [['Enterprise', '3']]);
  assert.deepEqual(srText(), ['Total', '5']);
});

test('Chl-16 GAP-3: local_controls[].field filters datasets owning field while preserving sibling datasets lacking it', () => {
  const { document, root } = makeHost();
  renderBlocksGrid(root, {
    id: 'v_siblings',
    title: 'Sibling Datasets',
    mode: 'blocks',
    local_controls: [
      {
        id: 'seg',
        type: 'select',
        label: 'Segment',
        field: 'segment',
        default: 'all',
        options: [
          { value: 'all', label: 'All' },
          { value: 'Enterprise', label: 'Enterprise' },
        ],
      },
    ],
    blocks: [
      { id: 'b_bar', kind: 'bar', dataset: 'by_seg', x: 'segment', y: 'amt', span: 6 },
      { id: 'b_kpi', kind: 'kpi_strip', dataset: 'totals', items: [{ label: 'Total Deals', field: 'total_deals', format: 'count' }], span: 6 },
      { id: 'b_null_seg', kind: 'kpi_strip', dataset: 'null_seg_ds', items: [{ label: 'Null Seg', field: 'amt', format: 'money' }], span: 6 },
      { id: 'b_empty', kind: 'table', dataset: 'empty_ds', columns: [{ field: 'segment', label: 'Seg' }], span: 6 },
    ],
  }, {
    datasets: {
      by_seg: {
        columns: ['segment', 'amt'],
        rows: [
          { segment: 'Enterprise', amt: 100000 },
          { segment: 'SMB', amt: 50000 },
        ],
      },
      totals: {
        columns: ['total_deals'],
        rows: [{ total_deals: 25 }],
      },
      null_seg_ds: {
        columns: ['segment', 'amt'],
        rows: [{ segment: null, amt: 100 }],
      },
      empty_ds: {
        columns: ['segment'],
        rows: [],
      },
    },
  });

  assert.equal(root.querySelectorAll('[data-block-id="b_bar"] svg rect').length, 2);
  assert.match(root.querySelector('[data-block-id="b_kpi"]').textContent, /25/);

  const sel = root.querySelector('.fv-controls select.fv-select');
  sel.options[1].selected = true;
  sel.dispatchEvent(new document.defaultView.Event('change'));

  // Sibling owning 'segment' is filtered to Enterprise
  assert.equal(root.querySelectorAll('[data-block-id="b_bar"] svg rect').length, 1);
  // Sibling lacking 'segment' is preserved (25, never collapsed to Unavailable)
  const kpiText = root.querySelector('[data-block-id="b_kpi"]').textContent;
  assert.match(kpiText, /25/);
  assert.equal(kpiText.includes('Unavailable'), false);
  // Sibling owning 'segment' with value null is filtered out (empty/Unavailable)
  assert.match(root.querySelector('[data-block-id="b_null_seg"]').textContent, /Unavailable/);
  // Empty dataset stays empty
  assert.equal(root.querySelectorAll('[data-block-id="b_empty"] tbody tr').length, 0);
});

test('PR2 upgrades: line/area scrub & reference_line, combo y2_label & scrub, bar target_col/pill/stacked totals', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  renderBlocksGrid(root, {
    local_controls: [
      {
        id: 'tcol', type: 'segmented', label: 'Quota', default: 'q_base',
        options: [
          { value: 'q_base', label: 'Base', format: 'money' },
          { value: 'q_stretch', label: 'Stretch', format: 'money' },
        ],
      },
    ],
    blocks: [
      {
        id: 'l_up', kind: 'line', dataset: 'ts', x: 'm', y: 'v', series: 's', benchmark_col: 'b', format: 'money',
        reference_line: { value: 250000, label: 'Quota' }, tooltip_cols: ['note'],
      },
      {
        id: 'c_up', kind: 'combo', dataset: 'cb', x: 'q', bar_y: 'rev', line_y: 'rate',
        y_label: 'Revenue', y2_label: 'Win Rate', tooltip_cols: ['note'],
      },
      {
        id: 'b_bullet', kind: 'bar', orientation: 'horizontal', dataset: 'reps',
        x: 'won', y: 'rep', target_col: '$control.tcol', target: 200000,
      },
      {
        id: 'b_stack_tot', kind: 'bar', dataset: 'stk', x: 'q', y: 'amt', series: 'cat', stack: true,
      },
      {
        id: 'b_stack_pct', kind: 'bar', dataset: 'stk', x: 'q', y: 'amt', series: 'cat', stack: '100%',
      },
    ],
  }, {
    datasets: {
      ts: {
        rows: [
          { m: 'Jan', s: 'Ent', v: 180000, b: 170000, note: 'Steady' },
          { m: 'Jan', s: 'SMB', v: 90000, b: 170000, note: 'Steady' },
          { m: 'Feb', s: 'Ent', v: 210000, b: 190000, note: 'Up' },
          { m: 'Feb', s: 'SMB', v: 110000, b: 190000, note: 'Up' },
        ],
      },
      cb: {
        rows: [
          { q: 'Q1', rev: 300000, rate: 28.5, note: 'Base' },
          { q: 'Q2', rev: 420000, rate: 34.2, note: 'Peak' },
        ],
      },
      reps: {
        rows: [
          { rep: 'Maya', won: 240000, q_base: 220000, q_stretch: 300000 },
          { rep: 'Liam', won: 160000, q_base: 190000, q_stretch: 260000 },
        ],
      },
      stk: {
        rows: [
          { q: 'Q1', cat: 'Won', amt: 150000 },
          { q: 'Q1', cat: 'Commit', amt: 50000 },
          { q: 'Q2', cat: 'Won', amt: 200000 },
          { q: 'Q2', cat: 'Commit', amt: 100000 },
        ],
      },
    },
  });

  // 1. Line reference_line + full-column multi-series hover scrub
  const lBlk = root.querySelector('[data-block-id="l_up"]');
  assert.ok(lBlk.querySelector('line[data-reference-line="true"]'));
  assert.match(lBlk.querySelector('[data-reference-pill="true"]').textContent, /Quota \$250K/);
  const lStrip = lBlk.querySelector('.fv-scrub-strip[data-col-idx="1"]');
  lStrip.dispatchEvent(new Ev('mouseenter'));
  assert.equal(lBlk.querySelectorAll('.fv-hover-layer line.fv-xhair').length, 1);
  assert.equal(lBlk.querySelectorAll('.fv-hover-layer circle.fv-hover-ring').length, 3, 'Highlights both series + benchmark');
  const lTip = lBlk.querySelector('[role="tooltip"]').textContent;
  assert.match(lTip, /Feb/);
  assert.match(lTip, /Ent: \$210,000/);
  assert.match(lTip, /SMB: \$110,000/);
  assert.match(lTip, /b: \$190,000/);
  assert.match(lTip, /note: Up/);
  lStrip.dispatchEvent(new Ev('mouseleave'));
  assert.equal(lBlk.querySelectorAll('.fv-hover-layer *').length, 0);

  // 2. Combo y2_label + full-column scrub
  const cBlk = root.querySelector('[data-block-id="c_up"]');
  const axisTitles = [...cBlk.querySelectorAll('.fv-axis-title')].map((n) => n.textContent);
  assert.ok(axisTitles.includes('Revenue') && axisTitles.includes('Win Rate'));
  const cStrip = cBlk.querySelector('.fv-scrub-strip[data-col-idx="0"]');
  cStrip.dispatchEvent(new Ev('mouseenter'));
  assert.equal(cBlk.querySelectorAll('.fv-hover-layer line.fv-xhair').length, 1);
  assert.equal(cBlk.querySelectorAll('.fv-hover-layer circle.fv-hover-ring').length, 1);
  assert.match(cBlk.querySelector('[role="tooltip"]').textContent, /Q1.*300,000.*28\.5%/);

  // 3. Bar target_col bullet ticks ($control.* wired), global target pill, and stacked total labels
  const bBlk = root.querySelector('[data-block-id="b_bullet"]');
  assert.equal(bBlk.querySelectorAll('line[data-target-tick="true"]').length, 2);
  assert.match(bBlk.textContent, /Target \$200K/);
  bBlk.querySelector('rect.fv-mark').dispatchEvent(new Ev('mouseenter'));
  assert.match(bBlk.querySelector('[role="tooltip"]').textContent, /q base: \$220,000/);
  // Toggle $control.tcol -> Stretch updates target_col domain & tooltip
  [...root.querySelectorAll('.fv-controls button')].find((b) => b.textContent === 'Stretch').click();
  root.querySelector('[data-block-id="b_bullet"] rect.fv-mark').dispatchEvent(new Ev('mouseenter'));
  assert.match(root.querySelector('[data-block-id="b_bullet"] [role="tooltip"]').textContent, /q stretch: \$300,000/);

  // 4. Stacked total labels rendered on stack:true, omitted on stack:'100%'
  const stkTotals = [...root.querySelectorAll('[data-block-id="b_stack_tot"] [data-stack-total="true"]')].map((n) => n.textContent);
  assert.deepEqual(stkTotals, ['$200,000', '$300,000']);
  assert.equal(root.querySelectorAll('[data-block-id="b_stack_pct"] [data-stack-total="true"]').length, 0);
});

test('PR2 upgrades: heatmap/geo_map color_scale + legends + cross-highlight, funnel trapezoids/bottlenecks, waterfall hatch/zero/net pill, table sparkline/deltas, scatter jitter', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  renderBlocksGrid(root, {
    blocks: [
      {
        id: 'hm_div', kind: 'heatmap', dataset: 'hds', x: 'ch', y: 'seg', value_col: 'delta',
        color_scale: 'diverging', format: 'pts',
      },
      {
        id: 'gm_good', kind: 'geo_map', dataset: 'gds', map: 'us_states', region_col: 'st', value_col: 'won',
        color_scale: 'good', format: 'money',
      },
      {
        id: 'fn_up', kind: 'funnel', dataset: 'fds', stage_col: 's', order_col: 'o', value_col: 'n', days_col: 'd',
      },
      {
        id: 'wf_up', kind: 'waterfall', dataset: 'wds', step_col: 's', value_col: 'v', type_col: 't', format: 'money',
      },
      {
        id: 'tb_up', kind: 'table', dataset: 'tds',
        summary_row: { name: 'Total', sm: 50000, csm: -15000, dp: 2.5 },
        columns: [
          { field: 'name', label: 'Name' },
          { field: 'sm', label: 'Signed', format: 'signedMoney' },
          { field: 'csm', label: 'Compact', format: 'compactSignedMoney' },
          { field: 'dp', label: 'Pts', format: 'pts' },
          { field: 'sp', label: 'Trend', format: 'sparkline' },
        ],
      },
      {
        id: 'sc_jit', kind: 'scatter', dataset: 'sds', x: 'x', y: 'y',
      },
    ],
  }, {
    datasets: {
      hds: {
        rows: [
          { seg: 'Ent', ch: 'In', delta: 10 },
          { seg: 'Ent', ch: 'Out', delta: -10 },
          { seg: 'SMB', ch: 'In', delta: 0 },
        ],
      },
      gds: { rows: [{ st: 'CA', won: 500000 }, { st: 'TX', won: 100000 }] },
      fds: {
        rows: [
          { s: 'Lead', o: 1, n: 100, d: 4 },
          { s: 'Demo', o: 2, n: 80, d: 15 },
          { s: 'Negotiation', o: 3, n: 20, d: 8 },
        ],
      },
      wds: {
        rows: [
          { s: 'Start', v: 200000, t: 'subtotal' },
          { s: 'Won', v: 80000, t: 'positive' },
          { s: 'Lost', v: -30000, t: 'negative' },
          { s: 'End', v: 250000, t: 'total' },
        ],
      },
      tds: {
        rows: [
          { name: 'Up', sm: 25000, csm: 25000, dp: 4.2, sp: [10, 20, 35] },
          { name: 'Down', sm: -12000, csm: -12000, dp: -3.1, sp: [40, 25, 10] },
          { name: 'Flat', sm: 0, csm: 0, dp: 0, sp: [5] },
        ],
      },
      sds: {
        rows: [
          { x: 30, y: 100 },
          { x: 30, y: 100 },
          { x: 30, y: 100 },
          { x: 80, y: 200 },
        ],
      },
    },
  });

  // 1. Heatmap diverging scale + legend + row/col cross-highlight
  const hmBlk = root.querySelector('[data-block-id="hm_div"]');
  assert.ok(hmBlk.querySelector('.fv-color-legend[data-color-scale="diverging"]'));
  assert.equal(hmBlk.querySelectorAll('.fv-color-stop').length, 5);
  const hmCells = [...hmBlk.querySelectorAll('rect.fv-heat-cell[tabindex="0"]')];
  assert.match(hmCells[0].getAttribute('fill'), /--good/);
  assert.match(hmCells[1].getAttribute('fill'), /--bad/);
  hmCells[1].dispatchEvent(new Ev('mouseenter'));
  assert.deepEqual([...hmBlk.querySelectorAll('.is-axis-hl')].map((n) => n.textContent), ['Out', 'Ent']);
  hmCells[1].dispatchEvent(new Ev('mouseleave'));
  assert.equal(hmBlk.querySelectorAll('.is-axis-hl').length, 0);

  // 2. Geo map emerald good scale + legend
  const gmBlk = root.querySelector('[data-block-id="gm_good"]');
  assert.ok(gmBlk.querySelector('.fv-color-legend[data-color-scale="good"]'));
  assert.equal(gmBlk.querySelector('path[data-region="CA"]').getAttribute('fill'), '#004B2A');

  // 3. Funnel trapezoids + bottleneck indicators
  const fnBlk = root.querySelector('[data-block-id="fn_up"]');
  const fnFlows = [...fnBlk.querySelectorAll('polygon.fv-funnel-flow')];
  assert.equal(fnFlows.length, 2);
  assert.match(fnFlows[0].getAttribute('fill') || '', /--line/, 'Non-bottleneck flow trapezoid must use warm stone --line token');
  assert.match(fnFlows[1].getAttribute('fill') || '', /--bad/, 'Largest drop-off flow trapezoid must use --bad token');
  assert.ok(fnBlk.querySelector('polygon[data-bottleneck-flow="dropoff"]'));
  assert.ok(fnBlk.querySelector('circle[data-bottleneck="dropoff"]'));
  assert.ok(fnBlk.querySelector('circle[data-bottleneck="days"]'));

  // 4. Waterfall zero-baseline, anchor hatch, and Net pill
  const wfBlk = root.querySelector('[data-block-id="wf_up"]');
  assert.ok(wfBlk.querySelector('line[data-zero-line="true"]'));
  assert.equal(wfBlk.querySelectorAll('path[data-anchor-hatch="true"]').length, 2);
  assert.ok(wfBlk.querySelector('path[data-net-pill="true"]'));
  assert.match(wfBlk.textContent, /Net \+\$50K/);

  // 5. Table semantic delta coloring + sparklines
  const tbBlk = root.querySelector('[data-block-id="tb_up"]');
  const bodyRows = [...tbBlk.querySelectorAll('tbody tr:not(.fv-summary-row)')];
  assert.ok(bodyRows[0].querySelectorAll('td.fv-tone-good').length === 3);
  assert.ok(bodyRows[1].querySelectorAll('td.fv-tone-bad').length === 3);
  assert.equal(bodyRows[2].querySelectorAll('td.fv-tone-good, td.fv-tone-bad').length, 0);
  const sp0 = bodyRows[0].querySelector('svg.fv-spark');
  const sp1 = bodyRows[1].querySelector('svg.fv-spark');
  assert.ok(sp0 && sp0.getAttribute('viewBox') === '0 0 72 18' && sp0.querySelector('polyline'));
  assert.ok(sp1 && sp1.getAttribute('viewBox') === '0 0 72 18' && sp1.querySelector('polyline'));
  assert.equal(bodyRows[2].querySelector('svg.fv-spark'), null);
  assert.match(bodyRows[2].textContent, /Unavailable/);
  const srRow = tbBlk.querySelector('tr.fv-summary-row');
  assert.ok(srRow.querySelectorAll('td.fv-tone-good').length === 2);
  assert.ok(srRow.querySelectorAll('td.fv-tone-bad').length === 1);

  // 6. Scatter deterministic micro-jitter separates colliding dots within +/-2.5px without moving non-colliding dots
  const scDots = [...root.querySelectorAll('[data-block-id="sc_jit"] svg circle.fv-mark')];
  const coords = scDots.slice(0, 3).map((d) => `${d.getAttribute('cx')},${d.getAttribute('cy')}`);
  assert.equal(new Set(coords).size, 3, 'All 3 identical-coord dots should separate into distinct pixel coords');
  const cx0 = Number(scDots[0].getAttribute('cx'));
  const cx1 = Number(scDots[1].getAttribute('cx'));
  assert.ok(Math.abs(cx0 - cx1) <= 5.1, 'Jitter stays strictly within +/-2.5px radius');
});

test('P1-5: table renders intentionally null/empty cells as em-dash while preserving Unavailable for explicit cannot_compute', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    id: 'null_tbl_view',
    mode: 'blocks',
    blocks: [
      {
        id: 't_nulls',
        kind: 'table',
        dataset: 'ds',
        columns: [
          { field: 'rep', label: 'Rep' },
          { field: 'quota', label: 'Quota', format: 'money' },
          { field: 'status', label: 'Status', format: 'badge' },
          { field: 'note', label: 'Note' },
        ],
      },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { rep: 'Maya', quota: null, status: null, note: '' },
          { rep: 'Sam', quota: 'cannot_compute', status: 'cannot_compute', note: 'cannot_compute' },
        ],
      },
    },
  });
  const trs = [...root.querySelectorAll('tbody tr')];
  assert.equal(trs.length, 2);
  const r0Cells = [...trs[0].querySelectorAll('td')].map((c) => c.textContent);
  assert.deepEqual(r0Cells, ['Maya', '\u2014', '\u2014', '\u2014']);
  const r1Cells = [...trs[1].querySelectorAll('td')].map((c) => c.textContent);
  assert.deepEqual(r1Cells, ['Sam', 'Unavailable', 'Unavailable', 'Unavailable']);
});
