// Shared safe URL, relative time, tool error/JSON, and gzip payload helpers.
import { btn as makeBtn, el as makeEl, on } from './dom.js';
const MAX_LOGO_CHARS = 65_536;
const LOGO_RE = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/]+=*$/;

export function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function hasControlChar(text) {
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code < 32 || code === 127) return true;
  }
  return false;
}

export function safeHubSpotUrl(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  try {
    const u = new URL(raw.trim());
    if (u.protocol !== 'https:' || u.origin !== 'https://app.hubspot.com') return null;
    if (u.username || u.password) return null;
    return u.href;
  } catch {
    return null;
  }
}

export function safeInviteUrl(raw) {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || /[\s"'<>]/.test(trimmed)) return null;
  try {
    const u = new URL(trimmed);
    if (u.username || u.password || u.search || u.hash || !u.hostname) return null;
    if (u.protocol !== 'https:' && !(u.protocol === 'http:' && u.hostname === 'localhost')) return null;
    return /^\/invite\/[A-Za-z0-9_-]{1,256}$/.test(u.pathname) ? u.href : null;
  } catch {
    return null;
  }
}

export function safeLogoDataUri(raw) {
  if (typeof raw !== 'string' || !raw || raw.length > MAX_LOGO_CHARS || hasControlChar(raw)) return null;
  return LOGO_RE.test(raw) ? raw : null;
}

export function formatRelativeTime(iso, fallback = '') {
  if (typeof iso === 'string' && iso.trim()) {
    const ms = Date.parse(iso);
    if (Number.isFinite(ms)) {
      const sec = Math.max(0, Math.round((Date.now() - ms) / 1000));
      if (sec < 60) return 'Just now';
      const mins = Math.floor(sec / 60);
      if (mins < 60) return mins === 1 ? '1 minute ago' : `${mins} minutes ago`;
      const hours = Math.floor(mins / 60);
      if (hours < 24) return hours === 1 ? '1 hour ago' : `${hours} hours ago`;
      const days = Math.floor(hours / 24);
      return days === 1 ? '1 day ago' : `${days} days ago`;
    }
  }
  return typeof fallback === 'string' && fallback.trim() ? fallback.trim() : '';
}

export function errDetail(err, fallback) {
  return (err && typeof err === 'object' && 'message' in err && String(err.message).trim().slice(0, 200)) || fallback;
}

export function extractToolError(res, fallback) {
  const text = (Array.isArray(res?.content) ? res.content : [])
    .map(c => (typeof c?.text === 'string' ? c.text : '')).filter(Boolean).join(' ').trim();
  if (!text) {
    const sc = res?.structuredContent, m = typeof sc?.message === 'string' ? sc.message : sc?.error;
    return typeof m === 'string' && m.trim() ? m.trim().slice(0, 220) : fallback;
  }
  try {
    const parsed = JSON.parse(text);
    const msg = typeof parsed?.message === 'string' ? parsed.message : parsed?.error;
    if (typeof msg === 'string' && msg.trim()) return msg.trim().slice(0, 220);
  } catch { /* plain text */ }
  return text.slice(0, 220);
}

export function isBackgroundSyncOutcome(outcome) {
  const status = typeof outcome?.status === 'string' ? outcome.status : '';
  return status === 'in_flight' || status === 'timed_out';
}

export function formatRefreshNotice(outcome) {
  if (!outcome || typeof outcome !== 'object') return '';
  const status = typeof outcome.status === 'string' ? outcome.status : '';
  if (status === 'rate_limited') {
    const rawSec = Number(outcome.retry_after_seconds);
    const sec = Number.isFinite(rawSec) && rawSec > 0 ? Math.ceil(rawSec) : 0;
    if (sec > 0) {
      const mins = Math.floor(sec / 60);
      const rem = sec % 60;
      const wait = mins > 0 ? (rem > 0 ? `${mins}m ${rem}s` : `${mins}m`) : `${rem}s`;
      return `Synced recently — next live refresh available in ${wait}.`;
    }
    return 'Synced recently — live refresh is temporarily rate-limited.';
  }
  if (status === 'in_flight') {
    return 'Syncing in background — updating automatically…';
  }
  if (status === 'timed_out') {
    return 'Syncing latest HubSpot changes — updating automatically…';
  }
  return '';
}

export function extractToolJson(res, fallback = 'Unexpected response.') {
  if (!res || typeof res !== 'object') throw new Error(fallback);
  if (res.isError) throw new Error(extractToolError(res, fallback));
  const sc = res.structuredContent;
  if (sc && typeof sc === 'object' && !Array.isArray(sc)) return sc;
  for (const item of Array.isArray(res.content) ? res.content : []) {
    if (typeof item?.text === 'string' && item.text.trim()) {
      try {
        const parsed = JSON.parse(item.text);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed;
      } catch { /* scan next */ }
    }
  }
  return {};
}

export async function gunzipBase64Json(b64, maxDecoded = 30_000_000, tooLargeMsg = 'Payload too large') {
  let bytes;
  if (typeof Uint8Array.fromBase64 === 'function') {
    bytes = Uint8Array.fromBase64(b64);
  } else {
    const binary = atob(b64);
    bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  }
  const reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let size = 0;
  let text = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxDecoded) throw new Error(tooLargeMsg);
      text += decoder.decode(value, { stream: true });
    }
    text += decoder.decode();
    return JSON.parse(text);
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}

export async function copyTextToClipboard(doc, text) {
  const v = String(text ?? '');
  if (!v) return false;
  try {
    if (doc?.defaultView?.navigator?.clipboard?.writeText) {
      await doc.defaultView.navigator.clipboard.writeText(v);
      return true;
    }
  } catch {}
  try {
    if (doc?.body && typeof doc.execCommand === 'function') {
      const ta = doc.createElement('textarea');
      ta.value = v; ta.readOnly = true; ta.style.cssText = 'position:fixed;left:-9999px;opacity:0';
      doc.body.append(ta); ta.select();
      const ok = doc.execCommand('copy');
      ta.remove();
      if (ok) return true;
    }
  } catch {}
  return false;
}

export function createHostMessenger(app, doc) {
  if (typeof app?.sendMessage !== 'function') return undefined;
  let blocked = false;
  const canDirectSend = () => {
    if (blocked) return false;
    const caps = typeof app.getHostCapabilities === 'function' ? app.getHostCapabilities() : null;
    if (caps && typeof caps === 'object' && !caps.message) return (blocked = true, false);
    return true;
  };
  const send = async (text) => {
    const msg = String(text ?? '').trim();
    if (!msg) throw new Error('Empty message.');
    if (canDirectSend()) {
      let res;
      try { res = await app.sendMessage({ role: 'user', content: [{ type: 'text', text: msg }] }); } catch { res = { isError: true }; }
      if (!res?.isError) return { delivery: 'sent' };
      blocked = true;
    }
    return (await copyTextToClipboard(doc, msg)) ? { delivery: 'copied', text: msg } : { delivery: 'manual', text: msg };
  };
  send.canDirectSend = canDirectSend;
  return send;
}

export function showPromptCopyBox(doc, hostEl, text) {
  const msg = String(text ?? '').trim();
  if (!doc || !hostEl || !msg) return null;
  hostEl.querySelector('.fo-copy-prompt')?.remove();
  const box = makeEl(doc, 'div', '', 'fo-copy-prompt', { role: 'region', 'aria-label': 'Copy prompt for Claude' });
  const bar = makeEl(doc, 'div', '', 'fo-copy-prompt__bar'), acts = makeEl(doc, 'div', '', 'fo-copy-prompt__acts');
  const copyBtn = makeBtn(doc, 'Copy', 'fo-copy-prompt__btn'), closeBtn = makeBtn(doc, 'Dismiss', 'fo-copy-prompt__btn');
  const ta = makeEl(doc, 'textarea', '', 'fo-copy-prompt__text');
  ta.readOnly = true; ta.rows = 3; ta.value = msg;
  on(copyBtn, 'click', async () => {
    if (await copyTextToClipboard(doc, msg)) copyBtn.textContent = 'Copied ✓';
    else { ta.focus?.(); ta.select?.(); copyBtn.textContent = 'Press ⌘C / Ctrl+C'; }
  });
  on(closeBtn, 'click', () => box.remove());
  acts.append(copyBtn, closeBtn);
  bar.append(makeEl(doc, 'span', 'Copy and paste in Claude chat:', 'fo-copy-prompt__label'), acts);
  box.append(bar, ta); hostEl.append(box);
  ta.focus?.(); ta.select?.();
  return box;
}

export async function dispatchChatPrompt({
  doc, sendMessage, prompt, triggerBtn, labelEl, busyLabel, origLabel, sentLabel,
  lockOnSent = false, copyHost, announce, sentNotice, copiedNotice, manualNotice, errNotice, onTimer, onCopiedNoBtn,
}) {
  if (triggerBtn?.disabled) return;
  const lblNode = labelEl || triggerBtn;
  if (triggerBtn) triggerBtn.disabled = true;
  if (lblNode && busyLabel) lblNode.textContent = busyLabel;
  let resetNow = true;
  try {
    const out = await sendMessage(prompt);
    if (out?.isError) throw new Error('Host rejected message');
    const mode = out?.delivery || 'sent';
    if (mode === 'manual') {
      if (lblNode) lblNode.textContent = labelEl ? 'Copy below ↓' : origLabel;
      showPromptCopyBox(doc, copyHost, out?.text || prompt);
      if (announce) announce.textContent = manualNotice || 'Copy the prompt below and paste it in Claude chat.';
      return;
    }
    const copied = mode === 'copied';
    const doneLbl = copied ? 'Copied · Paste in chat' : sentLabel;
    if (announce) announce.textContent = copied ? (copiedNotice || 'Copied prompt — paste in Claude chat.') : (sentNotice || doneLbl);
    if (lblNode && lblNode.isConnected) {
      lblNode.textContent = doneLbl;
      lblNode.classList.add('is-sent');
      if (!copied && lockOnSent) { resetNow = false; return; }
      resetNow = false;
      const tid = setTimeout(() => {
        if (lblNode.isConnected) {
          lblNode.textContent = origLabel;
          lblNode.classList.remove('is-sent');
        }
        if (triggerBtn?.isConnected) triggerBtn.disabled = false;
      }, copied ? 3500 : 2500);
      tid?.unref?.();
      onTimer?.(tid);
    } else if (copied) {
      onCopiedNoBtn?.();
    }
  } catch (err) {
    if (announce) announce.textContent = typeof errNotice === 'function' ? errNotice(err) : (errNotice || 'Could not send prompt to chat.');
  } finally {
    if (resetNow) {
      if (triggerBtn?.isConnected) triggerBtn.disabled = false;
      if (lblNode?.isConnected && lblNode.textContent === busyLabel) lblNode.textContent = origLabel;
    }
  }
}
