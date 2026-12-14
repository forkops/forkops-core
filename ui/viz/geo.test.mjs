import assert from 'node:assert/strict';
import test from 'node:test';
import { parseHTML } from 'linkedom';
import { geoMap, renderBlock } from './index.js';

function makeHost() {
  const { document } = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return { document, root: document.getElementById('root') };
}

test('us_states renders 50 states + DC Albers paths at 0ms and toggles to Hex grid at 0ms', () => {
  const { root } = makeHost();
  let calls = 0;
  renderBlock(root, {
    id: 'us_geo',
    kind: 'geo_map',
    title: 'Revenue by State',
    map: 'us_states',
    dataset: 'by_state',
    region_col: 'state',
    value_col: 'won',
    tooltip_cols: ['won', 'cnt'],
    deal_ids_col: 'deal_ids',
  }, {
    datasets: {
      by_state: {
        rows: [
          { state: 'CA', won: 250000, cnt: 8, deal_ids: ['d-1'] },
          { state: 'DC', won: 90000, cnt: 3, deal_ids: ['d-2'] },
        ],
      },
    },
    onLoadGeoPack: () => { calls++; },
  });

  const svg = root.querySelector('svg:not([aria-hidden="true"])');
  assert.ok(svg);
  assert.equal(svg.getAttribute('viewBox'), '0 0 960 600');
  const albersPaths = svg.querySelectorAll('path');
  assert.equal(albersPaths.length, 51);
  assert.ok(svg.querySelector('path[data-region="DC"][tabindex="0"]'));
  assert.equal(svg.querySelectorAll('[tabindex="0"]').length, 2);
  assert.equal(svg.querySelector('path[data-region="WA"]').getAttribute('tabindex'), null);
  assert.equal(svg.querySelector('path[data-region="WA"]').getAttribute('role'), null);
  assert.equal(calls, 0);

  // Low sample note for DC (cnt = 3 < 5)
  assert.ok(svg.querySelector('path[data-region="DC"].low-sample[data-low-sample="true"]'));
  assert.match(root.textContent, /Low sample/i);

  const albersMarkup = svg.innerHTML;
  const hexBtn = Array.from(root.querySelectorAll('button')).find((b) => b.textContent === 'Hex');
  assert.ok(hexBtn);
  hexBtn.click();

  const hexBtnAfter = Array.from(root.querySelectorAll('button')).find((b) => b.textContent === 'Hex');
  assert.equal(hexBtnAfter.getAttribute('aria-pressed'), 'true');
  const svgAfter = root.querySelector('svg:not([aria-hidden="true"])');
  assert.notEqual(svgAfter.innerHTML, albersMarkup);
  assert.equal(svgAfter.querySelectorAll('polygon').length, 51);
  assert.equal(calls, 0);
});

test('non-US geo packs resolve from ctx.geoPacks or lazy onLoadGeoPack and unknown/unmapped render calmly', async () => {
  const { root } = makeHost();
  const pack = {
    viewBox: '0 0 1000 500',
    regions: {
      CA: { name: 'Canada', d: 'M10,10L50,10L50,50L10,50Z', cx: 30, cy: 30 },
      GB: { name: 'United Kingdom', d: 'M60,10L90,10L90,50L60,50Z', cx: 75, cy: 30 },
    },
  };

  let requested = null;
  geoMap(root, {
    id: 'w_map',
    map: 'world',
    dataset: 'world_ds',
    region_col: 'country',
    value_col: 'amt',
  }, {
    datasets: { world_ds: { rows: [{ country: 'CA', amt: 180000 }, { country: 'ZZ', amt: 10000 }, { country: null, amt: 5000 }] } },
    onLoadGeoPack: async (name) => {
      requested = name;
      return pack;
    },
  });

  assert.equal(requested, 'world');
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(root.querySelectorAll('svg path').length, 2);

  // Unknown geo pack falls back calmly with title visible and zero crashes
  const { root: r2 } = makeHost();
  renderBlock(r2, {
    id: 'unk',
    kind: 'geo_map',
    title: 'Unknown Map',
    map: 'atlantis_custom',
    dataset: 'ds',
    region_col: 'country',
    value_col: 'amt',
  }, {
    datasets: { ds: { rows: [{ country: 'ZZ', amt: 45000 }] } },
  });
  assert.match(r2.textContent, /Unknown Map/);
  assert.match(r2.textContent, /\$45,000/);
});
