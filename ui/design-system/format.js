// ForkOps number formatting: reference implementation of design-system/02-type.md.
// Formatting only. It never computes a metric; pass it values ForkOps returned.
const MINUS = '−';
const CURRENCY_SYMS = { USD: '$', EUR: '€', GBP: '£', CAD: 'CA$', AUD: 'A$', NZD: 'NZ$', JPY: '¥', CHF: 'CHF ' };

export function currencySymbol(code) {
  if (typeof code !== 'string') return '$';
  const up = code.trim().toUpperCase();
  if (!up || up === 'USD') return '$';
  return CURRENCY_SYMS[up] || (/^[A-Z]{3}$/.test(up) ? up + ' ' : '$');
}

function halfUp(x, digits) {
  const f = Math.pow(10, digits);
  return Math.round((x + Number.EPSILON) * f) / f;
}

// Display money: under $10K exact; otherwise 3 significant figures with K/M/B.
// unit forces a shared unit for figures compared in one sentence ($1.33M vs $0.90M).
export function money(v, { exact = false, unit = null, currencyCode = null } = {}) {
  const sign = v < 0 ? MINUS : '';
  const sym = currencySymbol(currencyCode);
  const a = Math.abs(v);
  if (exact || (a < 10000 && !unit)) return sign + sym + Math.round(a).toLocaleString('en-US');
  if (unit) {
    const div = { K: 1e3, M: 1e6, B: 1e9 }[unit], d = unit === 'K' ? 0 : 2;
    return sign + sym + halfUp(a / div, d).toFixed(d) + unit;
  }
  for (const [div, suf] of [[1e3, 'K'], [1e6, 'M'], [1e9, 'B']]) {
    const x = a / div;
    if (x >= 1000 && suf !== 'B') continue;
    const d = x < 10 ? 2 : x < 100 ? 1 : 0;
    const r = halfUp(x, d);
    if (r >= 1000 && suf !== 'B') continue;
    return sign + sym + r.toFixed(d) + suf;
  }
}

export const signedMoney = (v, o) => (v > 0 ? '+' : '') + money(v, o);
export const pct = (v, signed = false) => (signed ? (v > 0 ? '+' : v < 0 ? MINUS : '') : v < 0 ? MINUS : '') + Math.abs(v).toFixed(1) + '%';
export const pts = (v) => (v > 0 ? '+' : v < 0 ? MINUS : '') + Math.abs(v).toFixed(1) + ' pts';
export const multiple = (v) => v.toFixed(1) + 'x';
export const count = (n) => n.toLocaleString('en-US');

// Expected:
// money(482250) → "$482K"      money(85650) → "$85.7K"     money(902500) → "$903K"
// money(1331850) → "$1.33M"    money(7200000) → "$7.20M"   money(7500) → "$7,500"
// money(999600) → "$1.00M"     money(902500, {unit:'M'}) → "$0.90M"
// money(482250, {exact:true}) → "$482,250"   signedMoney(-234600) → "−$235K"
// pct(47.57) → "47.6%"         pct(28.849, true) → "+28.8%"   multiple(2.6) → "2.6x"
