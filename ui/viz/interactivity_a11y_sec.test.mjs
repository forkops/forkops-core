import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import test from 'node:test';
import esbuild from 'esbuild';
import { parseHTML } from 'linkedom';
import { renderBlocksGrid } from './index.js';

function makeHost() {
  const { document } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return { document, root: document.getElementById('root') };
}

test('0ms local_controls update $control.* field + format override and filter control.field rows', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    local_controls: [
      {
        id: 'metric',
        type: 'segmented',
        label: 'Metric',
        default: 'won',
        options: [
          { value: 'won', label: 'Won ($)', format: 'money' },
          { value: 'rate', label: 'Win Rate', format: 'pct' },
        ],
      },
      {
        id: 'seg_filter',
        type: 'select',
        label: 'Segment',
        default: 'all',
        field: 'segment',
        options: [
          { value: 'all', label: 'All' },
          { value: 'Enterprise', label: 'Enterprise' },
        ],
      },
    ],
    blocks: [
      { id: 'b1', kind: 'bar', orientation: 'horizontal', dataset: 'ds', x: '$control.metric', y: 'segment' },
    ],
  }, {
    datasets: {
      ds: {
        columns: [{ name: 'segment', type: 'text' }, { name: 'won', type: 'numeric' }, { name: 'rate', type: 'numeric' }],
        rows: [
          { segment: 'Enterprise', won: 320000, rate: 41.5 },
          { segment: 'Mid-Market', won: 180000, rate: 29.0 },
        ],
      },
    },
  });

  assert.match(root.textContent, /\$320,000/);
  const rateBtn = Array.from(root.querySelectorAll('button')).find((b) => b.textContent === 'Win Rate');
  rateBtn.click();
  assert.match(root.textContent, /41\.5%/);
  assert.equal(root.textContent.includes('$320,000'), false);

  const sel = root.querySelector('select.fv-select');
  sel.options[1].selected = true;
  sel.dispatchEvent(new root.ownerDocument.defaultView.Event('change'));
  assert.equal(root.querySelectorAll('svg rect').length, 1);
});

test('cross_filter filters sibling blocks, renders clear pill, and Escape clears tooltip & filter', () => {
  const { document, root } = makeHost();
  renderBlocksGrid(root, {
    blocks: [
      { id: 'cf_bar', kind: 'bar', dataset: 'ds', x: 'region', y: 'amt', cross_filter: { field: 'region' } },
      { id: 'cf_tbl', kind: 'table', dataset: 'ds', filter_by: ['region'], columns: [{ field: 'region', label: 'Region' }, { field: 'amt', label: 'Amt', format: 'money' }] },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { region: 'West', amt: 200000 },
          { region: 'East', amt: 120000 },
        ],
      },
    },
  });

  assert.equal(root.querySelectorAll('tbody tr').length, 2);
  const marks = root.querySelectorAll('svg:not([aria-hidden="true"]) [tabindex="0"]');
  assert.equal(marks.length, 2);
  assert.ok(marks[0].getAttribute('aria-label'));

  // Focus opens tooltip, ArrowRight navigates, Enter activates cross-filter
  marks[0].dispatchEvent(new document.defaultView.Event('focus'));
  const tip = root.querySelector('[role="tooltip"]');
  assert.ok(tip && !tip.hidden);

  marks[0].dispatchEvent(Object.assign(new document.defaultView.Event('keydown', { bubbles: true }), { key: 'ArrowRight' }));
  marks[0].dispatchEvent(Object.assign(new document.defaultView.Event('keydown', { bubbles: true }), { key: 'Enter' }));
  assert.equal(root.querySelectorAll('tbody tr').length, 1);
  assert.ok(root.querySelector('[data-cross-filter-pill].cross-filter-pill'));

  // Escape dismisses tooltip and clears active cross-filter
  document.dispatchEvent(Object.assign(new document.defaultView.Event('keydown', { bubbles: true }), { key: 'Escape' }));
  assert.equal(root.querySelectorAll('tbody tr').length, 2);
  assert.equal(root.querySelector('[data-cross-filter-pill]'), null);
});

test('renderBlocksGrid treats crossFilter: null without onCrossFilterChange as uncontrolled', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    blocks: [
      { id: 'cf_bar2', kind: 'bar', dataset: 'ds', x: 'region', y: 'amt', cross_filter: { field: 'region' } },
      { id: 'cf_tbl2', kind: 'table', dataset: 'ds', filter_by: ['region'], columns: [{ field: 'region', label: 'Region' }, { field: 'amt', label: 'Amt', format: 'money' }] },
    ],
  }, {
    crossFilter: null,
    datasets: {
      ds: {
        rows: [
          { region: 'West', amt: 200000 },
          { region: 'East', amt: 120000 },
        ],
      },
    },
  });

  const mark = root.querySelector('svg:not([aria-hidden="true"]) [tabindex="0"]');
  mark.dispatchEvent(new root.ownerDocument.defaultView.Event('click', { bubbles: true }));
  assert.equal(root.querySelectorAll('tbody tr').length, 1);
  assert.ok(root.querySelector('[data-cross-filter-pill].cross-filter-pill'));
});

test('XSS payloads and javascript: URLs are neutralized cleanly', () => {
  const { root } = makeHost();
  renderBlocksGrid(root, {
    blocks: [
      {
        id: 't_xss',
        kind: 'table',
        dataset: 'ds',
        columns: [
          { field: 'dealname', label: 'Deal', format: 'deal_link' },
          { field: 'notes', label: 'Notes' },
        ],
      },
    ],
  }, {
    datasets: {
      ds: {
        rows: [{ hubspot_id: 'bad-1', dealname: '<script>window.__xss=1</script>Acme', notes: '<img src=x onerror=alert(1)>' }],
      },
    },
    dealsById: {
      'bad-1': { hubspot_id: 'bad-1', url: 'javascript:alert(1)' },
    },
  });

  assert.equal(root.querySelectorAll('script').length, 0);
  assert.equal(root.querySelectorAll('img').length, 0);
  assert.equal(root.querySelectorAll('a[href^="javascript:"]').length, 0);
  assert.equal(root.querySelectorAll('a.deal-link').length, 0);
  assert.match(root.textContent, /<script>window\.__xss=1<\/script>Acme/);
});

test('viz modules contain zero forbidden CSP/XSS patterns and bundle <= 108,000 B minified', async () => {
  const vizDir = new URL('./', import.meta.url);
  const files = readdirSync(vizDir).filter((f) => f.endsWith('.js'));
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
  ];
  for (const f of files) {
    const src = readFileSync(new URL(f, vizDir), 'utf8');
    for (const re of forbidden) {
      assert.equal(re.test(src), false, `Forbidden pattern ${re} found in viz/${f}`);
    }
  }

  const res = await esbuild.build({
    entryPoints: [new URL('./index.js', vizDir).pathname],
    bundle: true,
    format: 'esm',
    minify: true,
    charset: 'utf8',
    supported: { 'template-literal': false },
    write: false,
  });
  const bytes = res.outputFiles[0].contents.byteLength;
  assert.ok(bytes <= 108000, `Minified viz/index.js (${bytes} B) exceeded 108,000 B ceiling`);
});

test('PR2 interactivity: table row cross-filter, line/combo scrub click (BUG-22 safe), and scatter drag-brush selection', () => {
  const { document, root } = makeHost();
  const Ev = document.defaultView.Event;
  const cfEvents = [];
  const openedDeals = [];

  renderBlocksGrid(root, {
    blocks: [
      {
        id: 't_cf', kind: 'table', dataset: 'tds', cross_filter: { field: 'segment' },
        columns: [
          { field: 'dealname', label: 'Deal', format: 'deal_link' },
          { field: 'segment', label: 'Segment' },
        ],
      },
      {
        id: 't_sib', kind: 'table', dataset: 'tds', filter_by: ['segment'],
        columns: [{ field: 'segment', label: 'Segment' }],
      },
      {
        id: 'l_scrub', kind: 'line', dataset: 'lds', x: 'm', y: 'v', series: 'seg',
        deal_ids_col: 'deal_ids', cross_filter: { field: 'missing_key' },
      },
      {
        id: 's_brush', kind: 'scatter', dataset: 'sds', x: 'd', y: 'amt', deal_id_col: 'id',
      },
    ],
  }, {
    datasets: {
      tds: {
        rows: [
          { hubspot_id: 'd1', dealname: 'Alpha', segment: 'Enterprise' },
          { hubspot_id: 'd2', dealname: 'Beta', segment: 'SMB' },
          { hubspot_id: 'd3', dealname: 'Gamma' }, // sparse row missing segment
        ],
      },
      lds: {
        rows: [
          { m: 'Jan', seg: 'Ent', v: 100, deal_ids: ['ld-1'] },
          { m: 'Jan', seg: 'SMB', v: 60, deal_ids: ['ld-2'] },
          { m: 'Feb', seg: 'Ent', v: 140, deal_ids: ['ld-3'], missing_key: 'RealVal' },
        ],
      },
      sds: {
        rows: [
          { id: 'sd-1', d: 20, amt: 100000 },
          { id: 'sd-2', d: 25, amt: 120000 },
          { id: 'sd-3', d: 90, amt: 200000 },
        ],
      },
    },
    dealsById: { d1: { hubspot_id: 'd1', url: 'https://app.hubspot.com/contacts/1/record/0-3/d1' } },
    onCrossFilterChange: (cf) => cfEvents.push(cf),
    onOpenDeals: (ids, title) => openedDeals.push({ ids, title }),
  });

  // 1. Table row-click cross-filter (only rows owning segment are clickable; deal_link click does not cross-filter)
  const clickableRows = root.querySelectorAll('[data-block-id="t_cf"] tbody tr.fv-row-clickable');
  assert.equal(clickableRows.length, 2, 'Sparse row missing segment should not be row-clickable');
  const link = clickableRows[0].querySelector('a.deal-link');
  link.dispatchEvent(new Ev('click', { bubbles: true }));
  assert.equal(cfEvents.length, 0, 'Clicking nested deal_link must not trigger row cross-filter');

  clickableRows[0].dispatchEvent(new Ev('click', { bubbles: true }));
  assert.deepEqual(cfEvents[0], { field: 'segment', value: 'Enterprise', blockId: 't_cf' });
  assert.equal(root.querySelectorAll('[data-block-id="t_sib"] tbody tr').length, 1);
  assert.ok(root.querySelector('[data-block-id="t_cf"] tbody tr.is-cf-active'));
  root.querySelector('[data-cross-filter-pill] button').click();

  // 2. Line scrub strip click: Jan lacks missing_key -> BUG-22 must NOT fabricate 'Jan', falls through to deal_ids!
  const beforeCf = cfEvents.length;
  const janStrip = root.querySelector('[data-block-id="l_scrub"] .fv-scrub-strip[data-col-idx="0"]');
  assert.ok(janStrip);
  janStrip.dispatchEvent(new Ev('click', { bubbles: true }));
  assert.equal(cfEvents.length, beforeCf, 'Scrub strip must not fabricate cross_filter from X label');
  assert.deepEqual(openedDeals.at(-1).ids, ['ld-1', 'ld-2']);

  // Feb owns missing_key -> emits RealVal cleanly
  const febStrip = root.querySelector('[data-block-id="l_scrub"] .fv-scrub-strip[data-col-idx="1"]');
  febStrip.dispatchEvent(new Ev('click', { bubbles: true }));
  assert.deepEqual(cfEvents.at(-1), { field: 'missing_key', value: 'RealVal', blockId: 'l_scrub' });

  // 3. Scatter drag-brush captures dots in marquee, invokes onOpenDeals, and clears on Clear / Escape
  const scSvg = root.querySelector('[data-block-id="s_brush"] svg');
  const dots = [...scSvg.querySelectorAll('circle.fv-mark')];
  const x0 = Math.min(Number(dots[0].getAttribute('cx')), Number(dots[1].getAttribute('cx'))) - 10;
  const y0 = Math.min(Number(dots[0].getAttribute('cy')), Number(dots[1].getAttribute('cy'))) - 10;
  const x1 = Math.max(Number(dots[0].getAttribute('cx')), Number(dots[1].getAttribute('cx'))) + 10;
  const y1 = Math.max(Number(dots[0].getAttribute('cy')), Number(dots[1].getAttribute('cy'))) + 10;
  scSvg.dispatchEvent(Object.assign(new Ev('mousedown', { bubbles: true }), { button: 0, clientX: x0, clientY: y0 }));
  document.dispatchEvent(Object.assign(new Ev('mousemove', { bubbles: true }), { clientX: x1, clientY: y1 }));
  assert.ok(scSvg.querySelector('.fv-brush-box'), 'Marquee should appear while dragging');
  document.dispatchEvent(Object.assign(new Ev('mouseup', { bubbles: true }), { clientX: x1, clientY: y1 }));
  assert.equal(scSvg.querySelector('.fv-brush-box'), null, 'Marquee should clear after mouseup');
  assert.equal(scSvg.querySelectorAll('circle.is-brushed').length, 2);
  assert.deepEqual(openedDeals.at(-1).ids, ['sd-1', 'sd-2']);
  assert.ok(root.querySelector('[data-block-id="s_brush"] .fv-brush-bar'));

  // Escape clears brush highlight
  document.dispatchEvent(Object.assign(new Ev('keydown', { bubbles: true }), { key: 'Escape' }));
  assert.equal(scSvg.querySelectorAll('circle.is-brushed').length, 0);
  assert.equal(root.querySelector('[data-block-id="s_brush"] .fv-brush-bar'), null);

  // Normal single-dot click still works cleanly
  dots[2].dispatchEvent(new Ev('click', { bubbles: true }));
  assert.deepEqual(openedDeals.at(-1).ids, ['sd-3']);
});

test('BUG-18: geo_map, funnel, waterfall, and scatter emit block.cross_filter.field value and filter sibling table', () => {
  const rows = [
    { state: 'CA', stage: 'Discovery', step: 'Start', step_type: 'subtotal', segment: 'Enterprise', days: 12, amt: 200000, region_group: 'West' },
    { state: 'NY', stage: 'Negotiation', step: 'Churn', step_type: 'negative', segment: 'SMB', days: 24, amt: 80000, region_group: 'East' },
  ];

  const cases = [
    {
      name: 'geo_map',
      block: { id: 'gm_cf', kind: 'geo_map', dataset: 'ds', map: 'us_states', region_col: 'state', value_col: 'amt', cross_filter: { field: 'region_group' } },
      markSelector: 'svg [data-region="CA"]',
    },
    {
      name: 'funnel',
      block: { id: 'fn_cf', kind: 'funnel', dataset: 'ds', stage_col: 'stage', value_col: 'amt', cross_filter: { field: 'region_group' } },
      markSelector: 'svg rect[tabindex="0"]',
    },
    {
      name: 'waterfall',
      block: { id: 'wf_cf', kind: 'waterfall', dataset: 'ds', step_col: 'step', value_col: 'amt', type_col: 'step_type', cross_filter: { field: 'region_group' } },
      markSelector: 'svg rect[tabindex="0"]',
    },
    {
      name: 'scatter',
      block: { id: 'sc_cf', kind: 'scatter', dataset: 'ds', x: 'days', y: 'amt', color_col: 'segment', cross_filter: { field: 'region_group' } },
      markSelector: 'svg circle[tabindex="0"]',
    },
  ];

  for (const c of cases) {
    const { document, root } = makeHost();
    const events = [];
    let currentCf = null;
    const render = () => {
      renderBlocksGrid(root, {
        blocks: [
          c.block,
          {
            id: 'sib_tbl',
            kind: 'table',
            dataset: 'ds',
            filter_by: ['region_group'],
            columns: [
              { field: 'region_group', label: 'Group' },
              { field: 'amt', label: 'Amount', format: 'money' },
            ],
          },
        ],
      }, {
        crossFilter: currentCf,
        onCrossFilterChange: (next) => {
          events.push(next);
          currentCf = next;
          render();
        },
        datasets: { ds: { rows } },
      });
    };
    render();
    assert.equal(root.querySelectorAll('tbody tr').length, 2, `${c.name}: initial sibling table rows`);

    const mark = root.querySelector(c.markSelector);
    assert.ok(mark, `${c.name}: expected mark for ${c.markSelector}`);
    mark.dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));

    assert.deepEqual(events[0], { field: 'region_group', value: 'West', blockId: c.block.id }, `${c.name}: emitted cross_filter`);
    assert.equal(root.querySelectorAll('tbody tr').length, 1, `${c.name}: filtered sibling table rows`);
    assert.equal(root.querySelector('tbody tr td').textContent, 'West', `${c.name}: filtered sibling table value`);
  }
});

test('Finding 1 (Chl-12): bar limit "Other" rollup does not emit bogus cross_filter "Other" (vertical & horizontal) while preserving deal_ids drill-down', () => {
  const rows = [
    { segment: 'Enterprise', amt: 100, deal_ids: ['d-ent'] },
    { segment: 'Mid-Market', amt: 80, deal_ids: ['d-mm'] },
    { segment: 'SMB', amt: 20, deal_ids: ['d-smb'] },
    { segment: 'Startup', amt: 10, deal_ids: ['d-start'] },
  ];

  for (const orientation of ['vertical', 'horizontal']) {
    const { document, root } = makeHost();
    const cfEvents = [];
    const openedDeals = [];
    renderBlocksGrid(root, {
      blocks: [
        {
          id: 'b_bar',
          kind: 'bar',
          orientation,
          dataset: 'ds',
          x: orientation === 'horizontal' ? 'amt' : 'segment',
          y: orientation === 'horizontal' ? 'segment' : 'amt',
          limit: 2,
          deal_ids_col: 'deal_ids',
          cross_filter: { field: 'segment' },
        },
        {
          id: 'b_tbl',
          kind: 'table',
          dataset: 'ds',
          filter_by: ['segment'],
          columns: [
            { field: 'segment', label: 'Segment' },
            { field: 'amt', label: 'Amount', format: 'money' },
          ],
        },
      ],
    }, {
      datasets: { ds: { rows } },
      onCrossFilterChange: (cf) => cfEvents.push(cf),
      onOpenDeals: (ids) => openedDeals.push(ids),
    });

    assert.equal(root.querySelectorAll('[data-block-id="b_tbl"] tbody tr').length, 4, `${orientation}: initial table rows`);
    const bars = root.querySelectorAll('[data-block-id="b_bar"] svg rect[tabindex="0"]');
    assert.equal(bars.length, 3, `${orientation}: 2 top bars + 1 Other bar`);
    assert.match(bars[2].getAttribute('aria-label') || '', /^Other:/, `${orientation}: 3rd bar is Other`);

    // 1. Clicking real bar "Enterprise" filters sibling table to 1 row
    bars[0].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
    assert.deepEqual(cfEvents[0], { field: 'segment', value: 'Enterprise', blockId: 'b_bar' }, `${orientation}: Enterprise cf`);
    assert.equal(root.querySelectorAll('[data-block-id="b_tbl"] tbody tr').length, 1, `${orientation}: filtered table rows`);
    assert.ok(root.querySelector('[data-cross-filter-pill="segment:Enterprise"]'));

    // 2. Clear pill restores 4 rows
    root.querySelector('[data-cross-filter-pill] button').click();
    assert.equal(root.querySelectorAll('[data-block-id="b_tbl"] tbody tr').length, 4, `${orientation}: restored table rows`);
    assert.equal(root.querySelector('[data-cross-filter-pill]'), null);

    // 3. Clicking synthetic "Other" bar must NOT emit { field: 'segment', value: 'Other' } or empty table,
    //    and must still fall back to opening the rolled-up tail's deal_ids!
    const barsAfterClear = root.querySelectorAll('[data-block-id="b_bar"] svg rect[tabindex="0"]');
    const beforeCfLen = cfEvents.length;
    barsAfterClear[2].dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
    assert.equal(cfEvents.length, beforeCfLen, `${orientation}: Other must not emit cross_filter`);
    assert.equal(root.querySelector('[data-cross-filter-pill]'), null, `${orientation}: no bogus Other pill`);
    assert.equal(root.querySelectorAll('[data-block-id="b_tbl"] tbody tr').length, 4, `${orientation}: sibling table stays at 4 rows`);
    assert.deepEqual(openedDeals, [['d-smb', 'd-start']], `${orientation}: Other preserves deal_ids drill-down`);
  }
});

test('Universal collapsible / default_collapsed toggles aria-expanded, persists across cross-filter & local_controls, and keeps custom_sandbox iframe mounted', () => {
  const { document, root } = makeHost();
  const collapseEvents = [];
  const sandboxUpdates = [];
  let mountCount = 0;

  renderBlocksGrid(root, {
    local_controls: [
      {
        id: 'seg',
        type: 'pills',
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
      { id: 'b_bar', kind: 'bar', dataset: 'ds', title: 'By Region', x: 'region', y: 'amt', cross_filter: { field: 'region' } },
      {
        id: 'b_tbl',
        kind: 'table',
        dataset: 'ds',
        title: 'Region Table',
        filter_by: ['region'],
        collapsible: true,
        default_collapsed: true,
        columns: [{ field: 'region', label: 'Region' }, { field: 'amt', label: 'Amount', format: 'money' }],
      },
      {
        id: 'b_cs',
        kind: 'custom_sandbox',
        title: 'Custom Panel',
        collapsible: true,
        html: '<div></div>',
        css: '',
        js: '',
      },
    ],
  }, {
    datasets: {
      ds: {
        rows: [
          { region: 'West', segment: 'Enterprise', amt: 200000 },
          { region: 'East', segment: 'SMB', amt: 90000 },
        ],
      },
    },
    onCollapseChange: (id, collapsed, state) => collapseEvents.push({ id, collapsed, state: { ...state } }),
    renderCustomSandbox: (body, blk) => {
      mountCount += 1;
      const frame = document.createElement('iframe');
      frame.setAttribute('data-block-id', blk.id);
      body.replaceChildren(frame);
    },
    updateCustomSandbox: (body, blk, bCtx) => {
      sandboxUpdates.push({ id: blk.id, cf: bCtx.crossFilter, ctrl: { ...bCtx.controlState } });
    },
  });

  // Non-collapsible block has no toggle button
  assert.equal(root.querySelector('[data-block-id="b_bar"] [data-collapse-toggle]'), null);

  // Table starts collapsed with accessible ARIA state
  const tblCard = root.querySelector('[data-block-id="b_tbl"]');
  const tblBtn = tblCard.querySelector('[data-collapse-toggle="b_tbl"]');
  const tblBody = tblCard.querySelector('.fv-body');
  assert.ok(tblBtn && tblBody);
  assert.equal(tblCard.classList.contains('is-collapsed'), true);
  assert.equal(tblBody.hidden, true);
  assert.equal(tblBtn.getAttribute('aria-expanded'), 'false');
  assert.equal(tblBtn.getAttribute('aria-controls'), tblBody.getAttribute('id'));
  assert.match(tblBtn.textContent, /Show/);

  // Custom sandbox starts expanded and mounted once
  const csCard = root.querySelector('[data-block-id="b_cs"]');
  const csFrame = csCard.querySelector('iframe');
  assert.equal(mountCount, 1);
  assert.equal(csCard.classList.contains('is-collapsed'), false);
  assert.equal(csCard.querySelector('[data-collapse-toggle="b_cs"]').getAttribute('aria-expanded'), 'true');

  // Expand table -> click bar to cross-filter -> table stays expanded AND filtered, sandbox stays mounted & receives update
  tblBtn.click();
  assert.equal(tblCard.classList.contains('is-collapsed'), false);
  assert.equal(tblBody.hidden, false);
  assert.equal(tblBtn.getAttribute('aria-expanded'), 'true');
  assert.equal(collapseEvents.at(-1).id, 'b_tbl');
  assert.equal(collapseEvents.at(-1).collapsed, false);

  const barMark = root.querySelector('[data-block-id="b_bar"] svg rect[tabindex="0"]');
  barMark.dispatchEvent(new document.defaultView.Event('click', { bubbles: true }));
  assert.equal(tblCard.classList.contains('is-collapsed'), false);
  assert.equal(tblCard.querySelectorAll('tbody tr').length, 1);
  assert.equal(mountCount, 1);
  assert.equal(csCard.querySelector('iframe'), csFrame);
  assert.deepEqual(sandboxUpdates.at(-1).cf, { field: 'region', value: 'West', blockId: 'b_bar' });

  // Collapse table -> toggle local control -> table stays collapsed & sandbox stays mounted
  tblBtn.click();
  assert.equal(tblCard.classList.contains('is-collapsed'), true);
  const entBtn = [...root.querySelectorAll('.fv-controls button')].find((b) => b.textContent === 'Enterprise');
  entBtn.click();
  assert.equal(tblCard.classList.contains('is-collapsed'), true);
  assert.equal(tblBody.hidden, true);
  assert.equal(mountCount, 1);
  assert.equal(sandboxUpdates.at(-1).ctrl.seg, 'Enterprise');
});
