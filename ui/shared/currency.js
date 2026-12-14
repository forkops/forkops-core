const CUR = { EUR: '€', GBP: '£', CAD: 'CA$', AUD: 'A$', NZD: 'NZ$', JPY: '¥', CHF: 'CHF ' };
let curDef = null;

export function setDefaultCurrency(code) {
  curDef = typeof code === 'string' && /^[A-Za-z]{3}$/.test(code.trim()) ? code.trim().toUpperCase() : null;
}

export function currencySymbol(code) {
  const raw = code ?? curDef;
  const u = typeof raw === 'string' ? raw.trim().toUpperCase() : '';
  return !u || u === 'USD' ? '$' : CUR[u] || (/^[A-Z]{3}$/.test(u) ? u + ' ' : '$');
}
