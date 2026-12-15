// Zero-dependency In-App Owner Prompt-First & Manual Edit Shell (AC-PLT-32).
// Default view: compact floating Prompt + Relevant Tweaks bar (BYO-token host handoff + instant deterministic tweaks).
// Power view: 'All controls' toggle reveals full 4-tab manual Inspector (Block | Tabs | Assumptions | Add).
import { btn, el, on } from '../shared/dom.js';
import { getAdjacentLooks } from '../studio/adjacent-looks.js';
import { renderAssumptionsTab } from './edit-assumptions.js';
import { mountEditCanvasOverlay, resolveCanvasTarget } from './edit-canvas.js';
import {
  FMT_KINDS,
  KPI_FMTS,
  NUM_FMTS,
  blkLabel,
  buildFlipLookOp,
  buildReorderViewOps,
  buildStarterChips,
  inferTweakControls,
  isSalesTrendsBlock,
  renderRelevantTweaks,
} from './edit-tweaks.js';

export { buildFlipLookOp, buildReorderViewOps };

const DOCK_W = 980;

export function buildReorderOps(view, blockId, delta) {
  const blks = Array.isArray(view?.blocks) ? view.blocks : [];
  const idx = blks.findIndex(b => b?.id === blockId), nxt = idx + delta;
  if (idx < 0 || nxt < 0 || nxt >= blks.length) return null;
  const order = blks.map(b => b.id);
  order.splice(nxt, 0, order.splice(idx, 1)[0]);
  return [{ op: 'reorder_blocks', view_id: view.id, order }];
}

export function mountEditInspector(doc, { root, topbarHost, workspaceHost, canvasHost, inspectorHost, controller, getDisplayMode = () => 'inline', getDatasetFallback = () => null, onSwitchView, onAskClaude, onAnnounce, showTopbarDone = true } = {}) {
  const win = doc.defaultView;
  let drawerOpen = true, backdropEl = null, lastDocked = null, lastAnchorTop = 8, posRaf = 0, pendingDeleteViewId = '', draftPrompt = '';
  const isDocked = () => getDisplayMode() === 'fullscreen' || (workspaceHost?.getBoundingClientRect?.()?.width || root?.getBoundingClientRect?.()?.width || win?.innerWidth || 0) >= DOCK_W;
  const rmBackdrop = () => { backdropEl?.remove(); backdropEl = null; };
  const clearPos = () => {
    inspectorHost.style.removeProperty('--edit-drawer-top');
    inspectorHost.style.marginTop = '';
    workspaceHost.style.minHeight = '';
  };

  function syncInspectorPosition() {
    const active = Boolean(controller.getState().active);
    if (!active) { lastAnchorTop = 8; return clearPos(); }
    const docked = isDocked(), open = docked || drawerOpen;
    if (!open) { workspaceHost.style.minHeight = ''; return; }
    const wsRect = workspaceHost?.getBoundingClientRect?.();
    const selEl = canvasHost?.querySelector?.('[data-edit-selected="true"]');
    const sRect = selEl?.getBoundingClientRect?.();
    const docEl = doc.documentElement;
    const vpH = win?.innerHeight || docEl?.clientHeight || 0;
    const docH = Math.max(docEl?.scrollHeight || 0, doc.body?.scrollHeight || 0);
    const hostAutoSized = !vpH || docH <= vpH + 40;
    const canvasH = Math.max(canvasHost?.offsetHeight || 0, Math.round(canvasHost?.getBoundingClientRect?.()?.height || 0));
    const panelH = Math.max(inspectorHost.offsetHeight || 0, Math.round(inspectorHost.getBoundingClientRect?.()?.height || 0));

    if (docked) {
      inspectorHost.style.removeProperty('--edit-drawer-top');
      workspaceHost.style.minHeight = '';
      if (!hostAutoSized || !wsRect || !sRect) { inspectorHost.style.marginTop = ''; return; }
      const raw = Math.round(sRect.top - wsRect.top);
      const maxTop = canvasH > 0 ? Math.max(12, canvasH - panelH - 8) : Math.max(12, raw);
      inspectorHost.style.marginTop = `${Math.min(Math.max(12, raw), maxTop)}px`;
      return;
    }

    inspectorHost.style.marginTop = '';
    let top = lastAnchorTop;
    if (wsRect && sRect) {
      if (hostAutoSized) {
        top = Math.round(sRect.top - wsRect.top);
      } else {
        const effH = Math.min(panelH || 420, Math.max(240, vpH - 24));
        const visTop = Math.min(Math.max(12, sRect.top), Math.max(12, vpH - effH - 12));
        top = Math.round(visTop - wsRect.top);
      }
    }
    const maxTop = canvasH > 0 ? Math.max(8, canvasH - panelH - 8) : Math.max(8, top);
    top = Math.min(Math.max(8, top), maxTop);
    lastAnchorTop = top;
    inspectorHost.style.setProperty('--edit-drawer-top', `${top}px`);
    workspaceHost.style.minHeight = (panelH > 0 && top + panelH + 16 > canvasH) ? `${top + panelH + 16}px` : '';
  }

  const schedulePos = () => {
    syncInspectorPosition();
    if (!win?.requestAnimationFrame) return;
    if (posRaf) win.cancelAnimationFrame?.(posRaf);
    posRaf = win.requestAnimationFrame(() => { posRaf = 0; syncInspectorPosition(); });
  };

  const addBackdrop = () => {
    if (backdropEl?.isConnected) return;
    backdropEl = el(doc, 'div', '', 'edit-backdrop', { 'aria-hidden': 'true' });
    on(backdropEl, 'click', (e) => {
      if (typeof doc.elementsFromPoint === 'function' && (e?.clientX || e?.clientY)) {
        const st = controller.getState();
        const under = doc.elementsFromPoint(e.clientX, e.clientY).find(n => n !== backdropEl && canvasHost?.contains?.(n));
        const hit = under && resolveCanvasTarget(under, canvasHost, st.editorState, st.selectedViewId);
        if (hit && (hit.blockId !== st.selectedBlockId || hit.viewId !== st.selectedViewId || !st.blockScoped)) {
          drawerOpen = true; controller.selectBlock(hit.viewId, hit.blockId, { focusTab: st.uiMode === 'all' }); syncLayout(); renderTopbar(); schedulePos(); return;
        }
      }
      drawerOpen = false; syncLayout(); renderTopbar();
    });
    root.append(backdropEl);
  };

  function syncLayout() {
    const st = controller.getState();
    const active = Boolean(st.active), docked = active && isDocked(), showDrawer = active && !docked && drawerOpen;
    root?.classList?.toggle?.('is-edit-mode', active);
    workspaceHost?.classList?.toggle?.('is-edit-docked', docked);
    workspaceHost?.classList?.toggle?.('is-edit-drawer', active && !docked);
    if (!active) {
      inspectorHost.hidden = true; inspectorHost.classList.remove('is-docked', 'is-drawer', 'is-prompt-mode');
      inspectorHost.removeAttribute('data-edit-layout'); inspectorHost.removeAttribute('data-edit-ui-mode');
      lastAnchorTop = 8; clearPos();
      return rmBackdrop();
    }
    inspectorHost.classList.toggle('is-docked', docked);
    inspectorHost.classList.toggle('is-drawer', !docked);
    inspectorHost.classList.toggle('is-prompt-mode', st.uiMode !== 'all');
    inspectorHost.setAttribute('data-edit-layout', docked ? 'docked' : 'drawer');
    inspectorHost.setAttribute('data-edit-ui-mode', st.uiMode === 'all' ? 'all' : 'prompt');
    inspectorHost.hidden = docked ? false : !showDrawer;
    if (showDrawer) addBackdrop(); else rmBackdrop();
    if (!showDrawer && !docked) workspaceHost.style.minHeight = '';
  }

  const patchBlk = (vid, bid, patch, label = '') => { if (vid && bid && patch) void controller.applyOps([{ op: 'patch_block', view_id: vid, block_id: bid, patch }], { undoLabel: label }); };
  const moveBlk = (vid, bid, d) => {
    const ops = buildReorderOps((controller.getState().editorState?.views || []).find(v => v?.id === vid), bid, d);
    if (ops) void controller.applyOps(ops, { undoLabel: d < 0 ? 'Move up' : 'Move down' });
  };

  const overlay = mountEditCanvasOverlay(doc, canvasHost, {
    controller,
    onSelectFromCanvas: (vid, bid) => {
      const st = controller.getState();
      drawerOpen = true;
      controller.selectBlock(vid, bid, { focusTab: st.uiMode === 'all' });
      syncLayout(); renderTopbar(); schedulePos();
    },
    onCommitInlineText: (vid, bid, f, v) => patchBlk(vid, bid, { [f]: v || null }, 'Edit ' + f),
    onQuickSpan: (vid, bid, sp) => patchBlk(vid, bid, { span: sp }, `Width ${sp}/12`),
    onQuickMove: moveBlk,
    onQuickHide: (vid, bid) => patchBlk(vid, bid, { hidden: true }, 'Hide block'),
  });

  const addClaudeFoot = (box, st, v, b, showAllLink = false) => {
    const ask = onAskClaude || controller.askClaude;
    if (typeof ask !== 'function' && !showAllLink) return;
    const foot = el(doc, 'div', '', 'edit-claude-footer');
    if (typeof ask === 'function') {
      const lk = btn(doc, 'Need custom SQL or chat context? Ask Claude →', 'edit-claude-link', { 'data-edit-action': 'ask-claude' });
      on(lk, 'click', () => void Promise.resolve(ask(`In ForkOps package '${st.editorState?.package?.name || 'my package'}'${v?.id ? ` on view '${v.id}'` : ''}${b?.id ? ` (block '${b.id}')` : ''}, help me add custom SQL or narrative using patch_package.`, lk)));
      foot.append(lk);
    }
    if (showAllLink) {
      const allBtn = btn(doc, 'All controls →', 'edit-claude-link edit-all-link', { 'data-edit-action': 'open-all-controls' });
      on(allBtn, 'click', () => controller.setUiMode('all'));
      foot.append(allBtn);
    }
    box.append(foot);
  };

  function renderTopbar() {
    topbarHost.replaceChildren();
    const st = controller.getState();
    if (!st.active) { topbarHost.hidden = true; return; }
    topbarHost.hidden = false;
    const left = el(doc, 'div', '', 'edit-topbar__left'), right = el(doc, 'div', '', 'edit-topbar__actions');
    const pkg = st.editorState?.package, hasDraft = Boolean(pkg?.has_draft);
    const lbl = st.prompting ? 'Updating with AI…' : st.saving ? 'Saving…' : st.loading ? 'Loading…' : (st.statusText || (hasDraft ? 'Draft pending' : 'Editing'));
    left.append(el(doc, 'span', lbl, 'edit-status-pill' + (hasDraft ? ' is-draft' : lbl.startsWith('Auto-saved') ? ' is-saved' : ''), { 'data-edit-status': lbl, role: 'status', 'aria-live': 'polite' }));
    if (pkg?.title) left.append(el(doc, 'span', pkg.title + (pkg.version ? ' · ' + pkg.version : ''), 'edit-topbar__pkg'));

    const addBarBtn = (txt, cls, act, dis, fn, title) => {
      const b = btn(doc, txt, 'edit-bar-btn' + cls, { 'data-edit-action': act, ...(title ? { title } : {}) });
      b.disabled = Boolean(dis); on(b, 'click', fn); right.append(b);
    };
    if (!isDocked() && !drawerOpen) addBarBtn('Edit bar', '', 'open-inspector', false, () => { drawerOpen = true; syncLayout(); renderTopbar(); schedulePos(); });
    addBarBtn('Undo', '', 'undo', st.saving || st.loading || !st.undoStack.length, () => { void controller.undo(); }, st.undoStack.length ? 'Undo: ' + (st.undoStack.at(-1).label || 'edit') : 'Nothing to undo');
    if (hasDraft) {
      addBarBtn('Publish Draft', ' is-primary', 'publish', st.saving, () => { void controller.publishDraft(); });
      addBarBtn('Discard', ' is-danger', 'discard', st.saving, () => { void controller.discardDraft(); });
    }
    if (showTopbarDone) addBarBtn('Done', ' is-done', 'done', false, () => { controller.exit(); onAnnounce?.('Exited edit mode.'); });
    topbarHost.append(left, right);
  }

  function renderPromptMode(body, st, v, b) {
    const busy = st.saving, es = st.editorState || {};
    const views = Array.isArray(es.views) ? es.views : [];
    const extendsRp = es.package?.extends === 'revenue_pulse@v1';
    const isScopedBlk = Boolean(st.blockScoped && b);

    // Quiet inline scope label (no pill box)
    const scopeRow = el(doc, 'div', '', 'edit-scope-row');
    const scopeText = isScopedBlk
      ? blkLabel(b)
      : `${v?.title || es.package?.title || 'Whole view'}${views.length > 1 ? ` · ${views.filter(x => !x.hidden).length} tabs` : ''}`;
    scopeRow.append(el(doc, 'span', scopeText, 'edit-scope-text', { 'data-edit-scope': isScopedBlk ? 'block' : 'view' }));
    if (isScopedBlk) {
      const clr = btn(doc, 'Switch to whole view', 'edit-scope-clear', { 'data-edit-action': 'clear-scope', title: 'Apply edits across the whole dashboard or tabs' });
      clr.disabled = busy;
      on(clr, 'click', () => controller.clearBlockScope());
      scopeRow.append(clr);
    }
    body.append(scopeRow);

    // Single unified editorial prompt composer
    const form = el(doc, 'form', '', 'edit-prompt-form', { 'data-edit-prompt-form': 'true' });
    const composer = el(doc, 'div', '', 'edit-prompt-composer');
    const ta = el(doc, 'textarea', '', 'edit-prompt-input', {
      rows: '2',
      'data-edit-prompt-input': 'true',
      'aria-label': 'Describe what to change',
      maxlength: '1000',
      placeholder: isScopedBlk
        ? `Change ${blkLabel(b)}… e.g. stack vertically, half width, switch to table`
        : 'Describe any change… e.g. remove Win Matrix, 25/30/45 pacing, add US state map',
    });
    ta.value = draftPrompt;
    ta.disabled = busy;
    on(ta, 'input', () => { draftPrompt = ta.value; });

    const submitPrompt = async (text, triggerEl = null) => {
      const clean = (typeof text === 'string' ? text : ta.value).trim();
      if (!clean || st.saving) return;
      draftPrompt = '';
      ta.value = '';
      await controller.promptEdit(clean, {
        viewId: v?.id || '',
        blockId: isScopedBlk ? b.id : '',
        triggerBtn: triggerEl,
      });
    };

    on(ta, 'keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        void submitPrompt(ta.value, subBtn);
      }
    });
    const subRow = el(doc, 'div', '', 'edit-prompt-actions');
    const subBtn = btn(doc, st.prompting ? 'Updating…' : 'Apply ↵', 'edit-prompt-submit', {
      type: 'submit', 'data-edit-prompt-submit': 'true',
    });
    subBtn.disabled = busy;
    subRow.append(el(doc, 'span', 'Click any card to focus it', 'edit-prompt-hint'), subBtn);
    on(subBtn, 'click', e => { e.preventDefault(); void submitPrompt(ta.value, subBtn); });
    on(form, 'submit', e => { e.preventDefault(); void submitPrompt(ta.value, subBtn); });
    composer.append(ta, subRow);
    form.append(composer);
    body.append(form);

    // Quiet inline editorial suggestions (no pill bubbles)
    const chips = buildStarterChips({ block: b, views, blockScoped: isScopedBlk, extendsRp });
    if (chips.length) {
      const chipRow = el(doc, 'div', '', 'edit-prompt-chips', { role: 'group', 'aria-label': 'Quick edit ideas' });
      for (const ch of chips) {
        const cb = btn(doc, `› ${ch.label}`, 'edit-chip-btn', { 'data-prompt-chip': ch.label });
        cb.disabled = busy;
        on(cb, 'click', () => { if (!busy) void submitPrompt(ch.prompt, cb); });
        chipRow.append(cb);
      }
      body.append(chipRow);
    }

    // Quiet hairline result strip (no neon green alert box)
    if (st.lastAiResult) {
      const r = st.lastAiResult;
      const card = el(doc, 'div', '', 'edit-ai-result' + (r.mode === 'handoff' ? ' is-handoff' : ' is-applied'), {
        'data-ai-result': r.mode, role: 'status', 'aria-live': 'polite',
      });
      const rTop = el(doc, 'div', '', 'edit-ai-result__top');
      const rLead = el(doc, 'div', '', 'edit-ai-result__lead');
      rLead.append(el(doc, 'span', '', 'recent-edit-dot' + (r.mode === 'handoff' ? ' is-handoff' : ''), { 'aria-hidden': 'true' }));
      rLead.append(el(doc, 'strong', r.mode === 'handoff' ? (r.sent ? 'Sent to Claude' : 'Hand off to Claude') : (r.summary || 'Updated'), 'edit-ai-result__title'));
      rTop.append(rLead);
      if (r.mode === 'apply' && st.undoStack.length) {
        const uBtn = btn(doc, 'Undo', 'recent-edit-link', { 'data-edit-action': 'result-undo' });
        uBtn.disabled = busy;
        on(uBtn, 'click', () => { void controller.undo(); });
        rTop.append(uBtn);
      } else if (r.mode === 'handoff' && r.claudePrompt && typeof (onAskClaude || controller.askClaude) === 'function') {
        const askFn = onAskClaude || controller.askClaude;
        const sBtn = btn(doc, r.sent ? 'Send again' : 'Send to Claude', 'recent-edit-link', { 'data-edit-action': 'resend-handoff' });
        on(sBtn, 'click', () => void Promise.resolve(askFn(r.claudePrompt, sBtn)));
        rTop.append(sBtn);
      }
      card.append(rTop);
      const detail = r.mode === 'handoff' ? r.reason : r.explanation;
      if (detail) card.append(el(doc, 'p', detail, 'edit-ai-result__desc'));
      body.append(card);
    }

    // Contextual Relevant Tweaks (ONLY the 2-4 controls relevant to this edit or selected card)
    const rec = st.recentEdit;
    const useRecScope = Boolean(rec && st.lastAiResult?.mode === 'apply');
    const effScope = useRecScope ? rec.scope : (isScopedBlk ? 'block' : 'view');
    const effView = (useRecScope && rec.view_id ? views.find(x => x?.id === rec.view_id) : null) || v;
    const effBlk = effScope === 'block'
      ? ((useRecScope && rec.block_id ? effView?.blocks?.find(x => x?.id === rec.block_id) : null) || b)
      : null;
    const controls = inferTweakControls({ scope: effScope, block: effBlk, recentEdit: useRecScope ? rec : null });
    const tweakSec = el(doc, 'section', '', 'edit-section edit-tweaks-section');
    const rendered = renderRelevantTweaks(doc, tweakSec, {
      viewId: effView?.id || '',
      block: effBlk,
      views,
      config: es.config || {},
      controls,
      busy,
      compact: false,
      extendsRp,
      pendingDeleteId: pendingDeleteViewId,
      onPendingDeleteChange: (id) => { pendingDeleteViewId = id; renderInspector(); },
      getDatasetFallback: (dsName) => effView?.datasets_meta?.[dsName] || getDatasetFallback(dsName) || null,
      onPatchBlock: patchBlk,
      onApplyOps: (ops, meta) => void controller.applyOps(ops, meta),
      onSwitchView: (vid) => onSwitchView?.(vid),
    });
    if (rendered > 0) body.append(tweakSec);

    addClaudeFoot(body, st, v, isScopedBlk ? b : null, false);
  }

  function renderBlockTab(body, st, v, b) {
    const busy = st.saving;
    if (!v || (v.mode !== 'blocks' && !Array.isArray(v.blocks))) {
      body.append(el(doc, 'p', v ? `“${v.title || v.id}” uses ${v.mode || 'custom'} layout.` : 'No editable views found.', 'edit-empty'));
      return addClaudeFoot(body, st, v, null);
    }
    const blks = Array.isArray(v.blocks) ? v.blocks : [];
    if (!blks.length) {
      const box = el(doc, 'div', '', 'edit-empty-box'), g = btn(doc, '+ Add a starter block', 'edit-primary-btn');
      on(g, 'click', () => controller.setTab('add')); box.append(el(doc, 'p', 'No blocks on this view yet.', 'edit-empty'), g);
      body.append(box); return addClaudeFoot(body, st, v, null);
    }

    const mkSel = (lbl, attr, opts, cur, fn) => {
      const w = el(doc, 'label', '', 'edit-field'), s = el(doc, 'select', '', 'edit-select', { ...attr, 'aria-label': lbl });
      s.disabled = busy;
      for (const [val, txt] of opts) { const o = el(doc, 'option', txt); o.value = String(val); if (String(cur) === String(val)) o.selected = true; s.append(o); }
      on(s, 'change', () => fn(s.value)); w.append(el(doc, 'span', lbl, 'edit-field-label'), s);
      return w;
    };
    const mkCheck = (lbl, field, checked, fn) => {
      const r = el(doc, 'label', '', 'edit-check-row'), cb = el(doc, 'input', '', 'edit-checkbox', { type: 'checkbox', 'data-edit-field': field });
      cb.checked = Boolean(checked); cb.disabled = busy; on(cb, 'change', () => fn(Boolean(cb.checked)));
      r.append(cb, el(doc, 'span', lbl, 'edit-check-label')); return r;
    };

    body.append(mkSel('Selected block', { 'data-edit-block-picker': 'true' }, blks.filter(x => x?.id).map(x => [x.id, blkLabel(x) + (x.hidden ? ' (hidden)' : '')]), b?.id || '', id => {
      controller.selectBlock(v.id, id, { focusTab: true });
      canvasHost?.querySelector?.('[data-edit-selected="true"]')?.scrollIntoView?.({ block: 'nearest' });
    }));
    if (!b) return;
    const idx = blks.findIndex(x => x?.id === b.id);

    const tSec = el(doc, 'section', '', 'edit-section');
    for (const [f, lbl, name, max, ph] of [['title', 'Title', 'edit-block-title', '128', blkLabel(b)], ['subtitle', 'Subtitle', 'edit-block-subtitle', '240', 'Optional subtitle']]) {
      const w = el(doc, 'label', '', 'edit-field');
      const inp = el(doc, 'input', '', 'edit-input', { type: 'text', name, 'data-edit-field': f, 'aria-label': 'Block ' + f, maxlength: max, placeholder: ph });
      inp.value = typeof b[f] === 'string' ? b[f] : ''; inp.disabled = busy;
      const commit = () => { const nv = inp.value.trim(), pv = typeof b[f] === 'string' ? b[f].trim() : ''; if (nv !== pv) patchBlk(v.id, b.id, { [f]: nv || null }, 'Update ' + f); };
      on(inp, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); commit(); } });
      on(inp, 'change', commit);
      w.append(el(doc, 'span', lbl, 'edit-field-label'), inp); tSec.append(w);
    }
    body.append(tSec);

    const lSec = el(doc, 'section', '', 'edit-section'), curSp = Number.isInteger(b.span) ? b.span : 12;
    const spSeg = el(doc, 'div', '', 'edit-seg', { role: 'group', 'aria-label': 'Block width' });
    for (const [sv, sl] of [[4, '⅓ (4)'], [6, '½ (6)'], [8, '⅔ (8)'], [12, 'Full (12)']]) {
      const sb = btn(doc, sl, 'edit-seg-btn', { 'data-edit-span': String(sv), 'aria-pressed': String(curSp === sv) });
      sb.disabled = busy; on(sb, 'click', () => { if (!busy && curSp !== sv) patchBlk(v.id, b.id, { span: sv }, `Width ${sv}/12`); });
      spSeg.append(sb);
    }
    const oRow = el(doc, 'div', '', 'edit-order-row');
    const mkOrd = (txt, act, dis, fn, extra = '') => { const ob = btn(doc, txt, 'edit-mini-btn' + extra, { 'data-edit-action': act }); ob.disabled = dis; on(ob, 'click', () => { if (!ob.disabled) fn(); }); oRow.append(ob); };
    mkOrd('↑ Up', 'move-up', busy || idx <= 0, () => moveBlk(v.id, b.id, -1));
    mkOrd('↓ Down', 'move-down', busy || idx < 0 || idx >= blks.length - 1, () => moveBlk(v.id, b.id, 1));
    mkOrd(b.hidden ? 'Show' : 'Hide', 'toggle-hidden', busy, () => patchBlk(v.id, b.id, { hidden: !b.hidden }, b.hidden ? 'Show block' : 'Hide block'));
    mkOrd('Remove', 'remove-block', busy || blks.length <= 1, () => void controller.applyOps([{ op: 'remove_block', view_id: v.id, block_id: b.id }], { undoLabel: 'Remove ' + blkLabel(b) }), ' is-danger');
    lSec.append(el(doc, 'h4', 'Layout & Order', 'edit-section-title'), spSeg, oRow);
    body.append(lSec);

    const dsMeta = (b.dataset && (v.datasets_meta?.[b.dataset] || getDatasetFallback(b.dataset))) || null;
    const looks = getAdjacentLooks(b, dsMeta);
    if (looks.visual?.length) {
      const aSec = el(doc, 'section', '', 'edit-section'), grid = el(doc, 'div', '', 'edit-looks-grid', { role: 'group', 'aria-label': 'Visual types' });
      for (const opt of looks.visual.slice(0, 12)) {
        const lb = btn(doc, opt.label, 'edit-look-btn' + (opt.isCurrent ? ' is-current' : ''), {
          'data-flip-look': opt.id, 'data-flip-kind': opt.kind, 'data-flip-variant': opt.variant || 'default',
          'aria-pressed': String(Boolean(opt.isCurrent)), title: opt.description || opt.label,
        });
        lb.disabled = busy;
        on(lb, 'click', () => { if (!busy && !opt.isCurrent) { const op = buildFlipLookOp(v.id, b, opt); if (op) void controller.applyOps([op], { undoLabel: 'Flip to ' + opt.label }); } });
        grid.append(lb);
      }
      aSec.append(el(doc, 'h4', 'Adjacent Looks', 'edit-section-title'), grid);
      body.append(aSec);
    }

    const fSec = el(doc, 'section', '', 'edit-section');
    fSec.append(el(doc, 'h4', 'Formatting', 'edit-section-title'));
    if (looks.organization.sort.supported) {
      fSec.append(mkSel('Sort', { 'data-edit-field': 'sort' }, looks.organization.sort.options.map(o => [o.value, o.label]), typeof b.sort === 'string' ? b.sort : 'none', val => patchBlk(v.id, b.id, { sort: val === 'none' ? null : val }, 'Change sort')));
    }
    fSec.append(mkSel('Density', { 'data-edit-field': 'density' }, [['comfortable', 'Comfortable'], ['compact', 'Compact']], b.density === 'compact' ? 'compact' : 'comfortable', val => patchBlk(v.id, b.id, { density: val === 'comfortable' ? null : val }, 'Change density')));
    if (looks.organization.display.supported) {
      fSec.append(mkSel('Display', { 'data-edit-field': 'display' }, [['chart', 'Chart'], ['both', 'Chart + Table'], ['table', 'Table']], looks.organization.display.current, val => patchBlk(v.id, b.id, { display: val }, 'Change display')));
    }
    if (isSalesTrendsBlock(b)) {
      const curLay = ['stacked', 'side_by_side'].includes(b.layout) ? b.layout : 'auto';
      fSec.append(mkSel('Chart layout', { 'data-edit-field': 'layout' }, [['auto', 'Auto (stack inline)'], ['stacked', 'Stacked (1 per row)'], ['side_by_side', 'Side by side']], curLay, val => patchBlk(v.id, b.id, { layout: val === 'auto' ? null : val }, 'Change chart layout')));
    }
    if (looks.formatting.variants.length) {
      const curV = b.variant || (b.kind === 'bar' && b.orientation === 'vertical' ? 'vertical' : looks.formatting.variants[0].value);
      fSec.append(mkSel('Variant', { 'data-edit-field': 'variant' }, looks.formatting.variants.map(x => [x.value, x.label]), curV, val => {
        const p = { variant: val === 'default' ? null : val };
        if (b.kind === 'bar') {
          if (/^(horizontal|ranked|bullet)$/.test(val)) p.orientation = 'horizontal'; else if (val === 'vertical') p.orientation = 'vertical';
          if (val === 'stacked') p.stack = true; else if (val === 'stacked_100') p.stack = '100%'; else if (b.stack) p.stack = null;
        }
        patchBlk(v.id, b.id, p, 'Change variant');
      }));
    }
    if (looks.formatting.number_format.supported) {
      if (FMT_KINDS.has(b.kind)) fSec.append(mkSel('Number format', { 'data-edit-field': 'number_format' }, KPI_FMTS, b.format || '', val => patchBlk(v.id, b.id, { format: val || null, number_format: null }, 'Change format')));
      else fSec.append(mkSel('Number format', { 'data-edit-field': 'number_format' }, NUM_FMTS, b.number_format || 'auto', val => patchBlk(v.id, b.id, { number_format: val === 'auto' ? null : val }, 'Change format')));
    }
    if (looks.organization.supportsLimit) {
      const lw = el(doc, 'label', '', 'edit-field'), li = el(doc, 'input', '', 'edit-input', { type: 'number', 'data-edit-field': 'limit', 'aria-label': 'Limit (Top N)', min: '1', max: '50', placeholder: 'All' });
      li.value = Number.isInteger(b.limit) ? String(b.limit) : ''; li.disabled = busy;
      on(li, 'change', () => { const s = li.value.trim(), n = s ? parseInt(s, 10) : null; if (s === '' || (Number.isInteger(n) && n >= 1 && n <= 50)) patchBlk(v.id, b.id, { limit: n }, 'Update limit'); });
      lw.append(el(doc, 'span', 'Limit (Top N)', 'edit-field-label'), li); fSec.append(lw);
    }
    if (looks.formatting.show_values.supported) fSec.append(mkCheck('Show data values', 'show_values', b.show_values === true, c => patchBlk(v.id, b.id, { show_values: c }, 'Toggle show values')));
    fSec.append(mkCheck('Allow collapsing block', 'collapsible', b.collapsible, c => patchBlk(v.id, b.id, { collapsible: c }, 'Toggle collapsible')));
    body.append(fSec);
    addClaudeFoot(body, st, v, b);
  }

  function renderAddTab(body, st, v) {
    const busy = st.saving, recipes = Array.isArray(st.editorState?.recipes) ? st.editorState.recipes : [];
    const tv = (v && (v.mode === 'blocks' || Array.isArray(v.blocks))) ? v : (st.editorState?.views || []).find(x => x && (x.mode === 'blocks' || Array.isArray(x.blocks)));
    if (!tv || !recipes.length) {
      body.append(el(doc, 'p', !tv ? 'Switch to a blocks view to add starter recipes.' : 'No starter recipes available.', 'edit-empty'));
      return addClaudeFoot(body, st, tv || v, null);
    }
    const grps = new Map();
    for (const r of recipes) if (r?.id) { const c = r.category || 'Starter Recipes'; if (!grps.has(c)) grps.set(c, []); grps.get(c).push(r); }
    for (const [cat, list] of grps) {
      const sec = el(doc, 'section', '', 'edit-section'), cards = el(doc, 'div', '', 'edit-recipe-list');
      for (const r of list) {
        const card = el(doc, 'div', '', 'edit-recipe-card', { 'data-recipe-id': r.id }), head = el(doc, 'div', '', 'edit-recipe-head'), info = el(doc, 'div', '', 'edit-recipe-info');
        info.append(el(doc, 'strong', r.title || r.id, 'edit-recipe-title'));
        const meta = [r.kind, r.span ? `${r.span}/12` : ''].filter(Boolean).join(' · ');
        if (meta) info.append(el(doc, 'span', meta, 'edit-recipe-meta'));
        const ab = btn(doc, '+ Add', 'edit-add-btn', { 'data-add-recipe': r.id, 'aria-label': 'Add ' + (r.title || r.id) });
        ab.disabled = busy;
        on(ab, 'click', () => { if (!busy) void controller.applyOps([{ op: 'add_recipe', view_id: tv.id, recipe: r.id }], { undoLabel: 'Add ' + (r.title || r.id) }); });
        head.append(info, ab); card.append(head);
        if (r.description) card.append(el(doc, 'p', r.description, 'edit-recipe-desc'));
        cards.append(card);
      }
      sec.append(el(doc, 'h4', cat, 'edit-section-title'), cards); body.append(sec);
    }
    addClaudeFoot(body, st, tv, null);
  }

  function renderTabsTab(body, st) {
    const busy = st.saving, views = Array.isArray(st.editorState?.views) ? st.editorState.views : [];
    if (!views.length) {
      body.append(el(doc, 'p', 'No tabs found on this package.', 'edit-empty'));
      return addClaudeFoot(body, st, null, null);
    }
    const visCount = views.filter(x => x && !x.hidden).length;
    const isExtRp = st.editorState?.package?.extends === 'revenue_pulse@v1';
    const curVid = st.selectedViewId || st.editorState?.active_view || '';
    const list = el(doc, 'div', '', 'edit-tab-list');

    views.forEach((v, idx) => {
      if (!v?.id) return;
      const isCur = v.id === curVid, isBase = Boolean(v.is_virtual_overview || (isExtRp && v.id === 'revenue_pulse'));
      const isLastVis = !v.hidden && visCount <= 1, confirming = pendingDeleteViewId === v.id;
      const card = el(doc, 'div', '', 'edit-tab-card' + (isCur ? ' is-current' : '') + (v.hidden ? ' is-hidden' : ''), { 'data-edit-view-card': v.id });

      const top = el(doc, 'div', '', 'edit-tab-top');
      const inp = el(doc, 'input', '', 'edit-input edit-tab-title-input', {
        type: 'text', 'data-tab-title': v.id, 'aria-label': `Tab title for ${v.title || v.id}`, maxlength: '80', placeholder: v.id,
      });
      inp.value = v.title || v.id; inp.disabled = busy;
      const commitTitle = () => {
        const nv = inp.value.trim(), pv = (v.title || v.id).trim();
        if (nv && nv !== pv) { pendingDeleteViewId = ''; void controller.applyOps([{ op: 'upsert_view', view: { id: v.id, title: nv } }], { undoLabel: `Rename ${pv}` }); }
        else inp.value = pv;
      };
      on(inp, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); commitTitle(); } });
      on(inp, 'change', commitTitle);
      top.append(inp);

      const meta = el(doc, 'div', '', 'edit-tab-meta');
      const tags = [isBase ? 'base' : (v.mode || 'blocks')];
      if (Array.isArray(v.blocks) && v.blocks.length) tags.push(`${v.blocks.length} block${v.blocks.length === 1 ? '' : 's'}`);
      if (v.hidden) tags.push('hidden');
      else if (isCur) tags.push('active');
      meta.append(el(doc, 'span', tags.join(' · '), 'edit-recipe-meta'));
      if (!v.hidden && !isCur && typeof onSwitchView === 'function') {
        const ob = btn(doc, 'Open', 'edit-tab-open', { 'data-tab-action': 'open', 'data-tab-id': v.id });
        ob.disabled = busy;
        on(ob, 'click', () => { pendingDeleteViewId = ''; onSwitchView(v.id); });
        meta.append(ob);
      }

      const acts = el(doc, 'div', '', 'edit-order-row');
      const mkAct = (txt, act, dis, fn, extra = '', title = '') => {
        const b = btn(doc, txt, 'edit-mini-btn' + extra, { 'data-tab-action': act, 'data-tab-id': v.id, ...(title ? { title } : {}) });
        b.disabled = dis;
        on(b, 'click', () => { if (!b.disabled) fn(); });
        acts.append(b);
      };
      const moveTab = (d) => {
        const ops = buildReorderViewOps(views, v.id, d);
        if (ops) { pendingDeleteViewId = ''; void controller.applyOps(ops, { undoLabel: `Move ${v.title || v.id}` }); }
      };
      mkAct('↑', 'move-up', busy || idx <= 0, () => moveTab(-1), '', 'Move tab left');
      mkAct('↓', 'move-down', busy || idx >= views.length - 1, () => moveTab(1), '', 'Move tab right');
      mkAct(v.hidden ? 'Show' : 'Hide', 'toggle-hidden', busy || isLastVis, () => {
        pendingDeleteViewId = '';
        void controller.applyOps([{ op: 'upsert_view', view: { id: v.id, hidden: !v.hidden } }], { undoLabel: `${v.hidden ? 'Show' : 'Hide'} ${v.title || v.id}` });
      }, '', isLastVis ? 'Keep at least one visible tab' : (v.hidden ? 'Show tab' : 'Hide tab'));
      mkAct(confirming ? 'Confirm' : 'Delete', 'delete', busy || isBase || isLastVis, () => {
        if (!confirming) { pendingDeleteViewId = v.id; renderInspector(); return; }
        pendingDeleteViewId = '';
        void controller.applyOps([{ op: 'remove_view', id: v.id }], { undoLabel: `Delete ${v.title || v.id}` });
      }, confirming ? ' is-confirm' : ' is-danger', isBase ? 'Hide the base Revenue Pulse tab instead of deleting it' : isLastVis ? 'Keep at least one visible tab' : (confirming ? `Click again to permanently delete ${v.title || v.id}` : `Delete ${v.title || v.id}`));

      card.append(top, meta, acts);
      list.append(card);
    });
    body.append(list);
    addClaudeFoot(body, st, controller.getSelectedView(), null);
  }

  function renderInspector() {
    inspectorHost.replaceChildren();
    const st = controller.getState();
    if (!st.active) return;
    const isAll = st.uiMode === 'all';
    const head = el(doc, 'header', '', 'edit-inspector-head');
    head.append(el(doc, 'h3', isAll ? 'All controls' : 'Edit', 'edit-inspector-title'));
    const hActs = el(doc, 'div', '', 'edit-head-actions');
    const modeBtn = btn(doc, isAll ? '← Prompt' : 'All controls', 'edit-mode-toggle', {
      'data-edit-mode-toggle': isAll ? 'prompt' : 'all',
    });
    on(modeBtn, 'click', () => { pendingDeleteViewId = ''; controller.setUiMode(isAll ? 'prompt' : 'all'); });
    hActs.append(modeBtn);
    if (!isDocked()) {
      const cb = btn(doc, '×', 'recent-edit-dismiss', { 'data-edit-action': 'close-drawer', 'aria-label': 'Close editor panel' });
      on(cb, 'click', () => { drawerOpen = false; syncLayout(); renderTopbar(); });
      hActs.append(cb);
    }
    head.append(hActs);

    const body = el(doc, 'div', '', 'edit-inspector-body');
    if (st.error) body.append(el(doc, 'p', st.error, 'edit-error', { role: 'alert' }));
    if (st.loading && !st.editorState) {
      body.append(el(doc, 'p', 'Loading editor state…', 'edit-empty', { role: 'status' }));
      inspectorHost.append(head, body);
      return;
    }

    const v = controller.getSelectedView(), b = controller.getSelectedBlock();
    if (!isAll) {
      renderPromptMode(body, st, v, b);
      inspectorHost.append(head, body);
      return;
    }

    const nav = el(doc, 'nav', '', 'edit-tabs', { role: 'tablist', 'aria-label': 'Editor sections' });
    for (const [id, lbl] of [['block', 'Block'], ['tabs', 'Tabs'], ['assumptions', 'Assumptions'], ['add', 'Add']]) {
      const tb = btn(doc, lbl, 'edit-tab', { role: 'tab', 'data-edit-tab': id, 'aria-selected': String(st.activeTab === id) });
      on(tb, 'click', () => { pendingDeleteViewId = ''; controller.setTab(id); }); nav.append(tb);
    }
    if (st.activeTab === 'block') renderBlockTab(body, st, v, b);
    else if (st.activeTab === 'tabs') renderTabsTab(body, st);
    else if (st.activeTab === 'assumptions') {
      renderAssumptionsTab(doc, body, {
        config: st.editorState?.config || {}, configOverrides: st.editorState?.config_overrides || {},
        configSchema: st.editorState?.config_schema || {}, busy: st.saving,
        onApply: cfg => void controller.applyOps([{ op: 'set_config', config: cfg }], { undoLabel: 'Update assumptions' }),
        onReset: () => void controller.applyOps([{ op: 'set_config', config: null, replace: true }], { undoLabel: 'Reset assumptions' }),
      });
      addClaudeFoot(body, st, v, b);
    } else renderAddTab(body, st, v);
    inspectorHost.append(head, nav, body);
  }

  function renderAll() {
    const st = controller.getState();
    if (st.active && !st.loading && !st.saving && !inspectorHost.hasAttribute('data-edit-layout')) drawerOpen = true;
    syncLayout(); renderTopbar(); renderInspector(); overlay.sync(); schedulePos();
  }
  const unsub = controller.subscribe(st => { pendingDeleteViewId = ''; if (!st.active) { drawerOpen = true; draftPrompt = ''; } renderAll(); });
  const onResize = () => {
    if (!controller.getState().active) return;
    const nd = isDocked(); syncLayout();
    if (nd !== lastDocked) { lastDocked = nd; renderTopbar(); renderInspector(); }
    schedulePos();
  };
  const onScroll = () => {
    if (controller.getState().active && !isDocked() && drawerOpen) syncInspectorPosition();
  };
  win?.addEventListener?.('resize', onResize);
  win?.addEventListener?.('scroll', onScroll, { passive: true });
  lastDocked = isDocked(); renderAll();

  return {
    syncLayout: onResize,
    syncCanvas: () => { overlay.sync(); schedulePos(); },
    handleEscape: () => {
      if (overlay.hasActiveInlineEdit()) { overlay.cancelInlineEdit(); return true; }
      if (pendingDeleteViewId) { pendingDeleteViewId = ''; renderInspector(); return true; }
      if (!controller.getState().active) return false;
      if (!isDocked() && drawerOpen) { drawerOpen = false; syncLayout(); renderTopbar(); return true; }
      controller.exit(); return true;
    },
    isDrawerOpen: () => controller.getState().active && !isDocked() && drawerOpen,
    openDrawer: () => { drawerOpen = true; syncLayout(); renderTopbar(); schedulePos(); },
    destroy() {
      if (posRaf) { win?.cancelAnimationFrame?.(posRaf); posRaf = 0; }
      unsub(); win?.removeEventListener?.('resize', onResize); win?.removeEventListener?.('scroll', onScroll); overlay.destroy(); rmBackdrop(); clearPos();
      topbarHost.replaceChildren(); topbarHost.hidden = true;
      inspectorHost.replaceChildren(); inspectorHost.hidden = true;
      root?.classList?.remove?.('is-edit-mode'); workspaceHost?.classList?.remove?.('is-edit-docked', 'is-edit-drawer');
    },
  };
}

export function mountStandaloneEditor(doc, root, { createController, displayMode, canvasHost, getPackageName, getSelection, callServerTool, updateModelContext, sendMessage, onPayload, onEditStateChange } = {}) {
  const topbarHost = el(doc, 'div', '', 'edit-topbar'); topbarHost.hidden = true;
  const workspaceHost = el(doc, 'div', '', 'edit-workspace');
  const inspectorHost = el(doc, 'aside', '', 'edit-inspector', { role: 'complementary', 'aria-label': 'Package editor' }); inspectorHost.hidden = true;
  workspaceHost.append(canvasHost, inspectorHost); root.append(topbarHost, workspaceHost);

  const controller = createController({
    callServerTool, updateModelContext, sendMessage, getPackageName, getActiveViewId: () => 'revenue_pulse',
    getParams: () => ({}), getSelection, onPayload, onStateChange: onEditStateChange,
  });
  const inspector = mountEditInspector(doc, {
    root, topbarHost, workspaceHost, canvasHost, inspectorHost, controller,
    getDisplayMode: () => displayMode?.getMode?.() || 'inline', onAskClaude: sendMessage,
  });
  const unsubDm = displayMode?.subscribe?.(() => inspector.syncLayout());
  const onEsc = e => { if (e.key === 'Escape' && !e.defaultPrevented && inspector.handleEscape()) { e.preventDefault(); e.stopPropagation(); } };
  doc.addEventListener('keydown', onEsc);
  return { controller, inspector, toggle: () => controller.toggle(), destroy: () => { unsubDm?.(); doc.removeEventListener('keydown', onEsc); inspector.destroy(); } };
}
