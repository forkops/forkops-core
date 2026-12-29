// Native Sales Analytics delegation primitives — zero coupling to dashboard.js internals.

import { clear, el, resolveBlockAndContext } from './dom.js';

function delegateNative(containerEl, specOrBlock, ctxOrRows, fnName, fallbackText) {
  const { doc, block, ctx } = resolveBlockAndContext(containerEl, specOrBlock, ctxOrRows);
  clear(containerEl);
  if (typeof ctx[fnName] === 'function') {
    ctx[fnName](containerEl, block, ctx);
    return;
  }
  containerEl.appendChild(el(doc, 'div', { className: 'fv-empty', text: fallbackText(block) }));
}

export function nativeCard(containerEl, specOrBlock, ctxOrRows) {
  delegateNative(
    containerEl, specOrBlock, ctxOrRows, 'renderNativeCard',
    (b) => `Native card (${b.card || b.metric || 'starter'}) unavailable in standalone preview.`,
  );
}

export function nativeStory(containerEl, specOrBlock, ctxOrRows) {
  delegateNative(
    containerEl, specOrBlock, ctxOrRows, 'renderNativeStory',
    () => 'Native Story Block unavailable in standalone preview.',
  );
}

export function nativeKpiStrip(containerEl, specOrBlock, ctxOrRows) {
  delegateNative(
    containerEl, specOrBlock, ctxOrRows, 'renderNativeKpiStrip',
    () => 'Native KPI strip unavailable in standalone preview.',
  );
}
