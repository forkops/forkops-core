// Lightweight background sync auto-poller and calm status notice renderer for ForkOps MCP Apps.
import { btn as makeBtn, el as makeEl, on } from './dom.js';
import { formatRefreshNotice, isBackgroundSyncOutcome } from './format.js';

export const DEFAULT_POLL_SCHEDULE_MS = [3000, 4000, 5000, 8000, 10000, 10000, 10000, 10000, 10000, 10000, 10000];
export const UPDATED_DISMISS_MS = 3500;
export const RATE_LIMIT_DISMISS_MS = 6000;

export function renderRefreshNotice(doc, node, state) {
  if (!node) return;
  const kind = state?.kind || 'none', text = typeof state?.text === 'string' ? state.text.trim() : '';
  node.replaceChildren();
  node.classList.toggle('is-syncing', kind === 'syncing');
  node.classList.toggle('is-updated', kind === 'updated');
  if (!text || kind === 'none') return void (node.hidden = true);
  node.hidden = false;
  if (kind === 'syncing') node.append(makeEl(doc, 'span', undefined, 'refresh-notice__dot', { 'aria-hidden': 'true' }));
  node.append(makeEl(doc, 'span', text, 'refresh-notice__text'));
  if (state.actionLabel && typeof state.onAction === 'function') {
    const b = makeBtn(doc, state.actionLabel, 'refresh-notice__btn');
    on(b, 'click', state.onAction);
    node.append(b);
  }
}

export function createSyncPoller({
  checkStatus, onComplete, onStateChange,
  scheduleMs = DEFAULT_POLL_SCHEDULE_MS,
  updatedDismissMs = UPDATED_DISMISS_MS,
  infoDismissMs = RATE_LIMIT_DISMISS_MS,
} = {}) {
  const steps = Array.isArray(scheduleMs) && scheduleMs.length ? scheduleMs : DEFAULT_POLL_SCHEDULE_MS;
  const NONE = { kind: 'none', text: '', syncing: false };
  let gen = 0, timer = null, state = NONE;

  const stop = () => { if (timer !== null) { clearTimeout(timer); timer = null; } };
  const emit = next => { state = next; onStateChange?.(state); };
  const arm = (ms, fn) => { stop(); timer = setTimeout(() => { timer = null; fn(); }, Math.max(0, Number(ms) || 0)); timer?.unref?.(); };

  const cancel = ({ clearNotice = false } = {}) => {
    gen++; stop();
    if (clearNotice && state.kind !== 'none') emit(NONE);
    else if (state.syncing) emit({ ...state, syncing: false });
  };

  const showUpdated = (text = 'Updated just now.') => {
    const tok = ++gen; stop();
    emit({ kind: 'updated', text, syncing: false });
    if (updatedDismissMs > 0) arm(updatedDismissMs, () => { if (tok === gen) emit(NONE); });
  };

  const showInfo = (text, { autoDismiss = false } = {}) => {
    const tok = ++gen, clean = typeof text === 'string' ? text.trim() : ''; stop();
    if (!clean) return emit(NONE);
    emit({ kind: 'info', text: clean, syncing: false });
    if (autoDismiss && infoDismissMs > 0) arm(infoDismissMs, () => { if (tok === gen) emit(NONE); });
  };

  const startFromOutcome = (outcome) => {
    const tok = ++gen; stop();
    if (!outcome || typeof outcome !== 'object') { emit(NONE); return false; }
    const msg = formatRefreshNotice(outcome);
    if (isBackgroundSyncOutcome(outcome)) {
      if (typeof checkStatus !== 'function') { emit({ kind: 'info', text: 'Syncing in background…', syncing: false }); return false; }
      const runId = typeof outcome.run_id === 'string' && outcome.run_id ? outcome.run_id : undefined;
      let errs = 0;
      const onTimeout = () => emit({ kind: 'timeout', text: 'Still syncing in background.', actionLabel: 'Check now', onAction: () => { void tick(0, true); }, syncing: false });
      const tick = async (i, now = false) => {
        if (tok !== gen) return;
        if (now) emit({ kind: 'syncing', text: msg || 'Syncing in background — updating automatically…', syncing: true });
        try {
          const res = await checkStatus(runId);
          if (tok !== gen) return;
          errs = 0;
          if (res?.status === 'completed' || res?.status === 'idle') {
            emit({ kind: 'syncing', text: 'Sync finished — updating view…', syncing: true });
            try { await onComplete?.(res); } catch { if (tok === gen) onTimeout(); return; }
            if (tok === gen) showUpdated('Updated just now.');
            return;
          }
          if (i + 1 < steps.length) arm(steps[i + 1], () => { void tick(i + 1); });
          else onTimeout();
        } catch {
          if (tok !== gen) return;
          if (++errs < 2 && i + 1 < steps.length) arm(steps[i + 1], () => { void tick(i + 1); });
          else onTimeout();
        }
      };
      emit({ kind: 'syncing', text: msg, syncing: true });
      arm(steps[0], () => { void tick(0); });
      return true;
    }
    if (outcome.status === 'rate_limited') { showInfo(msg, { autoDismiss: true }); return false; }
    emit(NONE);
    return false;
  };

  return { startFromOutcome, showUpdated, showInfo, cancel, getState: () => state, isSyncing: () => Boolean(state.syncing) };
}
