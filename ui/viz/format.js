// Null-safe formatters for ForkOps viz-engine.
// Matches package-v2-inner.js fmt.* semantics (including exact comma-grouped integer money)
// and enforces honesty: null, undefined, NaN, Infinity, or "cannot_compute" -> "Unavailable".

import { currencySymbol, setDefaultCurrency } from '../shared/currency.js';

export { currencySymbol, setDefaultCurrency };

const MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
const MINUS = '\u2212';

export function isUnavailable(value) {
  if (value === null || value === undefined) return true;
  if (typeof value === 'number') return !Number.isFinite(value);
  if (typeof value === 'string') {
    const t = value.trim().toLowerCase();
    return t === 'cannot_compute' || t === 'nan' || t === 'infinity' || t === '-infinity';
  }
  return false;
}

export function toFinite(value) {
  if (value === null || value === undefined || typeof value === 'boolean') return null;
  if (typeof value === 'string') {
    const t = value.trim();
    if (!t || t.toLowerCase() === 'cannot_compute') return null;
  }
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function normZero(n) {
  return Object.is(n, -0) || n === 0 ? 0 : n;
}

function commaInt(absInt) {
  return String(Math.round(absInt)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function halfUp(x, digits) {
  const f = Math.pow(10, digits);
  return Math.round((x + Number.EPSILON) * f) / f;
}

export function compactMoney(value, opts = {}) {
  const n = toFinite(value);
  if (n === null) return 'Unavailable';
  const v = normZero(n);
  const sign = v < 0 ? MINUS : '';
  const sym = currencySymbol(opts.currencyCode);
  const a = Math.abs(v);
  if (opts.exact || (a < 10000 && !opts.unit)) return sign + sym + commaInt(a);
  if (opts.unit) {
    const div = { K: 1e3, M: 1e6, B: 1e9 }[opts.unit];
    const d = opts.unit === 'K' ? 0 : 2;
    if (!div) return sign + sym + commaInt(a);
    return sign + sym + halfUp(a / div, d).toFixed(d) + opts.unit;
  }
  for (const [div, suf] of [[1e3, 'K'], [1e6, 'M'], [1e9, 'B']]) {
    const x = a / div;
    if (x >= 1000 && suf !== 'B') continue;
    const d = x < 10 ? 2 : x < 100 ? 1 : 0;
    const r = halfUp(x, d);
    if (r >= 1000 && suf !== 'B') continue;
    return sign + sym + r.toFixed(d) + suf;
  }
  return sign + sym + commaInt(a);
}

export function formatDate(value) {
  if (value === null || value === undefined) return 'Unavailable';
  if (value instanceof Date) {
    if (!Number.isFinite(value.getTime())) return 'Unavailable';
    return `${value.getUTCDate()} ${MONTHS[value.getUTCMonth()]} ${value.getUTCFullYear()}`;
  }
  if (typeof value !== 'string') return 'Unavailable';
  const t = value.trim();
  if (!t || t.toLowerCase() === 'cannot_compute') return 'Unavailable';
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:$|T)/.exec(t);
  if (!m) return t;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return 'Unavailable';
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) {
    return 'Unavailable';
  }
  return `${d} ${MONTHS[mo - 1]} ${y}`;
}

const NUM_V_FMTS = new Set('money signedMoney compactSignedMoney pct pts multiple days integer count number'.split(' '));
const signedInt = (v) => (v < 0 ? '-' + commaInt(-v) : commaInt(v));

export function formatValue(value, fmtName = 'text', opts = {}) {
  if (isUnavailable(value)) return 'Unavailable';
  const fmt = fmtName || 'text';
  if (fmt === 'date') return formatDate(value);
  if (fmt === 'compactMoney') return compactMoney(value, opts);
  if (!NUM_V_FMTS.has(fmt)) return String(value);
  const n = toFinite(value);
  if (n === null) return 'Unavailable';
  const z = normZero(n), r = normZero(Math.round(n));
  if (fmt === 'money') { const s = currencySymbol(opts.currencyCode); return r < 0 ? `-${s}${commaInt(-r)}` : `${s}${commaInt(r)}`; }
  if (fmt === 'signedMoney') { const s = currencySymbol(opts.currencyCode); return r > 0 ? `+${s}${commaInt(r)}` : r < 0 ? `-${s}${commaInt(-r)}` : `${s}0`; }
  if (fmt === 'compactSignedMoney') return (z > 0 ? '+' : '') + compactMoney(z, opts);
  if (fmt === 'pct') return `${normZero(Number(n.toFixed(1))).toFixed(1)}%`;
  if (fmt === 'pts') { const p = normZero(Number(n.toFixed(1))); return `${p > 0 ? '+' : p < 0 ? MINUS : ''}${Math.abs(p).toFixed(1)} pts`; }
  if (fmt === 'multiple') return `${normZero(Number(n.toFixed(1))).toFixed(1)}x`;
  if (fmt === 'days') return `${commaInt(r)}d`;
  if (fmt === 'integer' || fmt === 'count') return signedInt(r);
  return Number.isInteger(z) ? signedInt(z) : z.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

export function formatTick(value, fmtName) {
  if (fmtName === 'money' || fmtName === 'signedMoney' || fmtName === 'compactMoney' || fmtName === 'compactSignedMoney') {
    const n = toFinite(value);
    const prefix = (fmtName === 'compactSignedMoney' && n !== null && n > 0) ? '+' : '';
    return prefix + compactMoney(value).replace(/(\.\d*?[1-9])0+(?=[KMB]$)/, '$1').replace(/\.0+(?=[KMB]$)/, '');
  }
  if ('pct pts multiple days integer count'.split(' ').includes(fmtName)) return formatValue(value, fmtName);
  const n = toFinite(value);
  if (n === null) return '';
  const a = Math.abs(n);
  if (a >= 1e6) return `${(n / 1e6).toFixed(1).replace(/\.0$/, '')}M`;
  if (a >= 1e4) return `${(n / 1e3).toFixed(1).replace(/\.0$/, '')}K`;
  return formatValue(n, 'number');
}

export function inferFormat(colName, colType) {
  const c = String(colName || '').toLowerCase();
  const t = String(colType || '').toLowerCase();
  if (!c && !t) return 'text';
  if (/(pct|percent|rate|attainment|conversion|ratio)/.test(c) && !/multiple|coverage/.test(c)) return 'pct';
  if (/(coverage|multiple)/.test(c)) return 'multiple';
  if (/(days|age_days|cycle_days)/.test(c)) return 'days';
  if (/(count|cnt|n_deals|total_deals|deals_won|^n$)/.test(c)) return 'count';
  if (/(amount|amt|revenue|won|quota|pipeline|arr|mrr|bookings|price|budget|value)/.test(c) && !/count|cnt/.test(c)) {
    return 'money';
  }
  if (/(closedate|date$|^date_|_at$)/.test(c) || t === 'date' || t.startsWith('timestamp')) return 'date';
  if (t === 'integer' || t === 'bigint' || t === 'smallint') return 'count';
  if (t === 'numeric' || t === 'double precision' || t === 'real') return 'number';
  return 'text';
}

export function escapeCsvCell(value) {
  const s = value === null || value === undefined ? '' : String(value);
  const safe = /^[\t\r\n ]*[=+\-@]/.test(s) ? "'" + s : s;
  if (/[",\n\r]/.test(safe)) return '"' + safe.replace(/"/g, '""') + '"';
  return safe;
}
