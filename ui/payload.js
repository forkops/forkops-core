// Lossless transport decoding only. No network requests or metric calculations.
import { gunzipBase64Json } from './shared/format.js';

const MAX_ENCODED = 4_000_000;
const MAX_DECODED = 30_000_000;

export async function unpackPayload(meta) {
  if (!meta?.dashboard_payload) return meta; // Previously returned App results.
  const payload = meta.dashboard_payload;
  if (payload.encoding !== 'gzip+base64' || typeof payload.data !== 'string'
      || payload.data.length > MAX_ENCODED) throw new Error('Invalid dashboard payload');
  return gunzipBase64Json(payload.data, MAX_DECODED, 'Dashboard payload too large');
}

// Hosts may reorder JSON object keys in structuredContent. Compression preserves
// the embedded contract's original key order, so compare its meaning, not order.
export function sameContract(left, right) {
  const canonical = value => Array.isArray(value) ? value.map(canonical)
    : value !== null && typeof value === 'object'
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]))
      : value;
  return JSON.stringify(canonical(left)) === JSON.stringify(canonical(right));
}
