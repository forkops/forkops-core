import assert from 'node:assert/strict';
import test from 'node:test';
import { currencySymbol, escapeCsvCell, formatTick, formatValue, inferFormat, isUnavailable, setDefaultCurrency } from './format.js';
import { currencySymbol as dsCurrencySymbol, money as dsMoney } from '../design-system/format.js';
import { normalizeDataset } from './dom.js';

test('formatValue formats exact money, compactMoney, pct, multiple, days, count, date', () => {
  assert.equal(formatValue(420000, 'money'), '$420,000');
  assert.equal(formatValue(320000, 'money'), '$320,000');
  assert.equal(formatValue(-1250, 'money'), '-$1,250');
  assert.equal(formatValue(420000, 'signedMoney'), '+$420,000');
  assert.equal(formatValue(0, 'signedMoney'), '$0');
  assert.equal(formatValue(420000, 'compactMoney'), '$420K');
  assert.equal(formatValue(1331850, 'compactMoney'), '$1.33M');
  assert.equal(formatValue(7500, 'compactMoney'), '$7,500');
  assert.equal(formatValue(32.54, 'pct'), '32.5%');
  assert.equal(formatValue(3.42, 'multiple'), '3.4x');
  assert.equal(formatValue(14, 'days'), '14d');
  assert.equal(formatValue(1234, 'count'), '1,234');
  assert.equal(formatValue('2026-11-18', 'date'), '18 Nov 2026');
  assert.equal(formatTick(420000, 'money'), '$420K');
});

test('honesty: null, undefined, NaN, Infinity, and cannot_compute always return Unavailable', () => {
  const bad = [null, undefined, NaN, Infinity, -Infinity, 'cannot_compute', 'NaN'];
  for (const val of bad) {
    assert.equal(isUnavailable(val), true);
    for (const fmt of ['money', 'signedMoney', 'compactMoney', 'pct', 'pts', 'multiple', 'days', 'integer', 'count', 'number', 'date']) {
      assert.equal(formatValue(val, fmt), 'Unavailable', `Expected Unavailable for ${String(val)} as ${fmt}`);
    }
  }
});

test('normalizeDataset handles string[], {name, type}[], derived columns, and raw row arrays', () => {
  const d1 = normalizeDataset({
    columns: ['segment', 'amount'],
    column_types: ['text', 'numeric'],
    rows: [{ segment: 'Enterprise', amount: 100000 }],
  });
  assert.deepEqual(d1.columns, [{ name: 'segment', type: 'text' }, { name: 'amount', type: 'numeric' }]);
  assert.equal(d1.colMap.get('amount'), 'numeric');

  const d2 = normalizeDataset({
    columns: [{ name: 'deal_count', type: 'integer' }],
    rows: [{ deal_count: 8 }],
  });
  assert.equal(d2.colMap.get('deal_count'), 'integer');

  const d3 = normalizeDataset([{ rep: 'Alex', won: 250000 }]);
  assert.equal(d3.colMap.get('rep'), 'text');
  assert.equal(d3.colMap.get('won'), 'numeric');
  assert.equal(d3.row_count, 1);
});

test('inferFormat and escapeCsvCell handle RevOps columns and formula injection safely', () => {
  assert.equal(inferFormat('win_rate', 'numeric'), 'pct');
  assert.equal(inferFormat('closed_won', 'numeric'), 'money');
  assert.equal(inferFormat('coverage', 'numeric'), 'multiple');
  assert.equal(inferFormat('deal_count', 'integer'), 'count');
  assert.equal(escapeCsvCell('=cmd()'), "'=cmd()");
  assert.equal(escapeCsvCell('\t=CMD()'), "'\t=CMD()");
  assert.equal(escapeCsvCell(' =CMD()'), "' =CMD()");
  assert.equal(escapeCsvCell('\r+1+1'), '"\'\r+1+1"');
  assert.equal(escapeCsvCell('Acme, Inc.'), '"Acme, Inc."');
});

test('dynamic currency formatting supports EUR, GBP, CAD, AUD, JPY, CHF, ISO codes, and restores USD default', () => {
  try {
    assert.equal(currencySymbol(null), '$');
    assert.equal(currencySymbol('USD'), '$');
    assert.equal(currencySymbol('EUR'), '€');
    assert.equal(currencySymbol('GBP'), '£');
    assert.equal(currencySymbol('CAD'), 'CA$');
    assert.equal(currencySymbol('AUD'), 'A$');
    assert.equal(currencySymbol('JPY'), '¥');
    assert.equal(currencySymbol('CHF'), 'CHF ');
    assert.equal(currencySymbol('SEK'), 'SEK ');
    assert.equal(dsCurrencySymbol('GBP'), '£');
    assert.equal(dsMoney(482250, { currencyCode: 'EUR' }), '€482K');
    assert.equal(dsMoney(7500, { currencyCode: 'GBP' }), '£7,500');

    setDefaultCurrency('EUR');
    assert.equal(formatValue(420000, 'money'), '€420,000');
    assert.equal(formatValue(-1250, 'money'), '-€1,250');
    assert.equal(formatValue(420000, 'signedMoney'), '+€420,000');
    assert.equal(formatValue(0, 'signedMoney'), '€0');
    assert.equal(formatValue(1331850, 'compactMoney'), '€1.33M');
    assert.equal(formatTick(420000, 'money'), '€420K');

    setDefaultCurrency('GBP');
    assert.equal(formatValue(90000, 'money'), '£90,000');
    assert.equal(formatValue(90000, 'money', { currencyCode: 'CAD' }), 'CA$90,000');
  } finally {
    setDefaultCurrency(null);
  }
  assert.equal(formatValue(420000, 'money'), '$420,000');
});
