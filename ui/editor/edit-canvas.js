// Direct canvas selection, quick-action bar, and inline title/subtitle editing for Edit Mode (AC-PLT-32).
import { btn, el, on } from '../shared/dom.js';

const SKIP = '.edit-quickbar,.edit-inline-input,.edit-inspector,.edit-topbar,.pkg-tabs,.pkg-filters,.dashboard-toolbar,.view-nav,.evidence,.manage-backdrop,.drawer-backdrop';

function titleAndSub(node) {
  if (!node?.querySelector) return { titleEl: null, subEl: null };
  for (const [ts, ss] of [
    ['.fv-head .fv-title', '.fv-head .fv-sub'],
    ['.fo-story__top .fo-label', '.fo-story__custom-sub'],
    ['.fo-native-head .fo-label', '.fo-native-head .fo-support'],
    ['.section-top .fo-label,h2', '.fo-support'],
  ]) {
    const t = node.querySelector(ts), s = node.querySelector(ss);
    if (t || s) return { titleEl: t, subEl: s };
  }
  return { titleEl: null, subEl: null };
}

export function resolveCanvasTarget(node, canvasHost, editorState, fallbackViewId = '') {
  if (!node?.closest || !canvasHost?.contains?.(node) || node.closest(SKIP)) return null;
  const fv = node.closest('.fv-block[data-block-id]');
  if (fv && canvasHost.contains(fv)) {
    const bid = fv.getAttribute('data-block-id') || '';
    const vid = fv.closest('[data-view-id]')?.getAttribute('data-view-id') || fallbackViewId || editorState?.active_view || '';
    return bid ? { node: fv, viewId: vid, blockId: bid } : null;
  }
  const rpV = (editorState?.views || []).find(v => v && (v.id === 'sales_analytics' || v.is_virtual_overview));
  const rpId = rpV?.id || fallbackViewId || 'sales_analytics';
  const story = node.closest('.fo-story');
  if (story && canvasHost.contains(story)) return { node: story, viewId: rpId, blockId: rpV?.blocks?.find(b => b?.kind === 'native_story' || b?.id === 'story')?.id || 'story' };
  const kpis = node.closest('.fo-kpis,.exec-kpi-strip');
  if (kpis && canvasHost.contains(kpis)) return { node: kpis, viewId: rpId, blockId: rpV?.blocks?.find(b => b?.kind === 'native_kpi_strip' || b?.id === 'kpis')?.id || 'kpis' };
  const pc = node.closest('.pulse-card[data-metric]');
  if (pc && canvasHost.contains(pc)) {
    const m = pc.getAttribute('data-metric') || '';
    if (m) return { node: pc, viewId: rpId, blockId: rpV?.blocks?.find(b => b && (b.id === m || b.metric === m || b.card === 'sales_analytics:' + m))?.id || m };
  }
  return null;
}

export function findCanvasNodeForBlock(canvasHost, viewId, blockId, editorState) {
  if (!canvasHost || !blockId) return null;
  for (const b of canvasHost.querySelectorAll?.('.fv-block[data-block-id]') || []) {
    if (b.getAttribute('data-block-id') !== blockId) continue;
    const vid = b.closest('[data-view-id]')?.getAttribute('data-view-id') || '';
    if (!viewId || !vid || vid === viewId) return b;
  }
  const blk = (editorState?.views || []).find(v => v?.id === viewId)?.blocks?.find(b => b?.id === blockId);
  if (blockId === 'story' || blk?.kind === 'native_story') return canvasHost.querySelector?.('.fo-story') || null;
  if (blockId === 'kpis' || blk?.kind === 'native_kpi_strip') return canvasHost.querySelector?.('.fo-kpis,.exec-kpi-strip') || null;
  const m = blk?.metric || (typeof blk?.card === 'string' ? blk.card.replace(/^sales_analytics:/, '') : '') || blockId;
  return canvasHost.querySelector?.(`.pulse-card[data-metric="${m}"]`) || null;
}

export function mountEditCanvasOverlay(doc, canvasHost, { controller, onSelectFromCanvas, onCommitInlineText, onQuickSpan, onQuickMove, onQuickHide } = {}) {
  let selNode = null, qbEl = null, inline = null;

  const cancelInlineEdit = () => {
    if (!inline) return false;
    const { input, targetEl, restoreText } = inline;
    inline = null; input.remove();
    if (targetEl) { targetEl.hidden = false; if (restoreText !== undefined) targetEl.textContent = restoreText; }
    return true;
  };
  const clearSel = () => {
    cancelInlineEdit(); qbEl?.remove(); qbEl = null;
    if (!selNode) return;
    selNode.removeAttribute('data-edit-selected'); selNode.classList.remove('is-edit-selected');
    const { titleEl, subEl } = titleAndSub(selNode);
    titleEl?.classList.remove('is-edit-inline-target'); subEl?.classList.remove('is-edit-inline-target');
    selNode = null;
  };

  function startInline(node, vid, bid, field, targetEl) {
    if (!targetEl || !node) return;
    cancelInlineEdit();
    const blk = (controller.getState().editorState?.views || []).find(v => v?.id === vid)?.blocks?.find(b => b?.id === bid);
    const prevTxt = targetEl.textContent || '', initVal = (typeof blk?.[field] === 'string' && blk[field]) ? blk[field] : prevTxt.trim();
    const input = el(doc, 'input', '', 'edit-inline-input', {
      type: 'text', 'data-edit-inline': field, 'aria-label': 'Edit block ' + field, maxlength: field === 'title' ? '128' : '240',
    });
    input.value = initVal; targetEl.hidden = true;
    targetEl.parentNode?.insertBefore(input, targetEl.nextSibling);

    let done = false;
    const finish = (commit) => {
      if (done) return;
      done = true;
      const nv = input.value.trim();
      inline = null; input.remove(); targetEl.hidden = false;
      if (!commit) { targetEl.textContent = prevTxt; return; }
      if (nv !== initVal.trim()) { if (nv) targetEl.textContent = nv; onCommitInlineText?.(vid, bid, field, nv); }
    };
    inline = { input, targetEl, restoreText: prevTxt };
    on(input, 'keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
    });
    on(input, 'blur', () => finish(true));
    on(input, 'click', e => e.stopPropagation());
    input.focus?.({ preventScroll: true }); input.select?.();
  }

  function buildQuickbar(v, b, busy) {
    const blks = Array.isArray(v?.blocks) ? v.blocks : [], idx = blks.findIndex(x => x?.id === b?.id), curSp = Number.isInteger(b?.span) ? b.span : 12;
    const bar = el(doc, 'div', '', 'edit-quickbar', { role: 'toolbar', 'aria-label': 'Block quick actions', 'data-quickbar-block': b?.id || '' });
    const add = (txt, cls, attrs, dis, fn) => {
      const k = btn(doc, txt, 'edit-qb-btn' + cls, attrs); k.disabled = dis;
      on(k, 'click', e => { e.preventDefault(); e.stopPropagation(); if (!k.disabled) fn(); });
      bar.append(k);
    };
    for (const sp of [4, 6, 8, 12]) add(String(sp), curSp === sp ? ' is-active' : '', { 'data-quick-span': String(sp), 'aria-pressed': String(curSp === sp), title: `Width ${sp}/12` }, busy, () => { if (curSp !== sp) onQuickSpan?.(v.id, b.id, sp); });
    add('↑', '', { 'data-quick-action': 'move-up', 'aria-label': 'Move up', title: 'Move up' }, busy || idx <= 0, () => onQuickMove?.(v.id, b.id, -1));
    add('↓', '', { 'data-quick-action': 'move-down', 'aria-label': 'Move down', title: 'Move down' }, busy || idx < 0 || idx >= blks.length - 1, () => onQuickMove?.(v.id, b.id, 1));
    add('Hide', ' edit-qb-hide', { 'data-quick-action': 'hide', title: 'Hide block' }, busy, () => onQuickHide?.(v.id, b.id));
    return bar;
  }

  function sync() {
    const st = controller.getState();
    canvasHost?.classList?.toggle?.('is-edit-canvas', Boolean(st.active));
    if (!st.active) return clearSel();
    const v = controller.getSelectedView(), b = controller.getSelectedBlock();
    if (!v || !b) return clearSel();
    const node = findCanvasNodeForBlock(canvasHost, v.id, b.id, st.editorState);
    if (selNode && selNode !== node) clearSel();
    if (!node) return;
    selNode = node; node.setAttribute('data-edit-selected', 'true'); node.classList.add('is-edit-selected');
    const { titleEl, subEl } = titleAndSub(node);
    if (titleEl) { titleEl.classList.add('is-edit-inline-target'); if (!titleEl.title) titleEl.title = 'Click to edit title'; }
    if (subEl) { subEl.classList.add('is-edit-inline-target'); if (!subEl.title) subEl.title = 'Click to edit subtitle'; }
    qbEl?.remove(); qbEl = buildQuickbar(v, b, st.saving); node.prepend(qbEl);
  }

  const editableHit = (tgt, node) => {
    const { titleEl, subEl } = titleAndSub(node);
    if (titleEl && (tgt === titleEl || titleEl.contains?.(tgt))) return { field: 'title', el: titleEl };
    if (subEl && (tgt === subEl || subEl.contains?.(tgt))) return { field: 'subtitle', el: subEl };
    return null;
  };
  const onClick = e => {
    const st = controller.getState();
    if (!st.active || e.target?.closest?.(SKIP)) return;
    const hit = resolveCanvasTarget(e.target, canvasHost, st.editorState, st.selectedViewId);
    if (!hit) return;
    e.preventDefault(); e.stopPropagation();
    if (st.selectedViewId === hit.viewId && st.selectedBlockId === hit.blockId) {
      const ed = editableHit(e.target, hit.node);
      if (ed) return startInline(hit.node, hit.viewId, hit.blockId, ed.field, ed.el);
    }
    onSelectFromCanvas?.(hit.viewId, hit.blockId);
  };
  const onDbl = e => {
    const st = controller.getState();
    if (!st.active || e.target?.closest?.(SKIP)) return;
    const hit = resolveCanvasTarget(e.target, canvasHost, st.editorState, st.selectedViewId);
    const ed = hit && editableHit(e.target, hit.node);
    if (!ed) return;
    e.preventDefault(); e.stopPropagation();
    onSelectFromCanvas?.(hit.viewId, hit.blockId);
    startInline(hit.node, hit.viewId, hit.blockId, ed.field, ed.el);
  };

  canvasHost.addEventListener('click', onClick, true);
  canvasHost.addEventListener('dblclick', onDbl, true);
  return {
    sync, cancelInlineEdit, hasActiveInlineEdit: () => Boolean(inline),
    destroy() { clearSel(); canvasHost?.classList?.remove?.('is-edit-canvas'); canvasHost.removeEventListener('click', onClick, true); canvasHost.removeEventListener('dblclick', onDbl, true); },
  };
}
