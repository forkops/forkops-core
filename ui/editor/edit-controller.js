// Zero-dependency state & RPC controller for ForkOps Prompt-First In-App Edit Mode (AC-PLT-32).
// Runs strictly in the outer MCP App shell (NEVER imported by package-v2-inner.js or viz/).
import { unpackPackageV2Payload } from '../package-v2-payload.js';
import { errDetail, extractToolError, extractToolJson } from '../shared/format.js';

const MAX_UNDO = 25;
const clone = (v) => (Array.isArray(v) ? v.map(clone) : (v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, clone(x)])) : v));
const parseSc = (res) => (res?.structuredContent && typeof res.structuredContent === 'object' ? res.structuredContent : (() => { try { return extractToolJson(res, ''); } catch { return {}; } })());
const pkgSlug = (sc, fb = '') => (typeof sc?.package === 'string' && sc.package) || sc?.package?.name || sc?.editor_state?.package?.name || fb || '';
const firstVisBlk = (v) => (Array.isArray(v?.blocks) ? (v.blocks.find(b => b && b.hidden !== true && b.id)?.id || v.blocks[0]?.id || '') : '');

function findView(es, viewId) {
  const vs = Array.isArray(es?.views) ? es.views : [];
  if (!vs.length) return null;
  return (viewId && vs.find(v => v?.id === viewId))
    || (es?.active_view && vs.find(v => v?.id === es.active_view))
    || vs.find(v => v && v.hidden !== true)
    || vs[0] || null;
}

function summarizeOp(op) {
  if (!op || typeof op !== 'object') return 'Applied edit';
  if (op.op === 'patch_block') return `Updated ${op.block_id || 'block'} (${Object.keys(op.patch || {}).join(', ') || 'props'})`;
  if (op.op === 'reorder_blocks') return `Reordered blocks on ${op.view_id || 'view'}`;
  if (op.op === 'flip_look') return `Changed ${op.block_id || 'block'} to ${op.type || 'look'}`;
  if (op.op === 'add_recipe') return `Added recipe ${op.recipe || 'block'}`;
  if (op.op === 'remove_block') return `Removed ${op.block_id || 'block'}`;
  if (op.op === 'upsert_block') return `Restored ${op.block?.id || 'block'}`;
  if (op.op === 'remove_view') return `Removed tab ${op.id || 'view'}`;
  if (op.op === 'reorder_views') return 'Reordered tabs';
  if (op.op === 'upsert_view') {
    const v = op.view || {};
    if ('hidden' in v) return `${v.hidden ? 'Hid' : 'Restored'} tab ${v.id || 'view'}`;
    if (typeof v.title === 'string' && v.title.trim()) return `Renamed tab ${v.id || 'view'} to ${v.title.trim()}`;
    return `Updated tab ${v.id || 'view'}`;
  }
  if (op.op === 'set_config') {
    const c = op.config?.pacing?.curve;
    if (c?.type === 'monthly_weights' && Array.isArray(c.weights)) return `Updated pacing curve to Monthly Weights [${c.weights.map(w => `${w}%`).join(', ')}]`;
    if (c?.type === 'linear') return 'Updated pacing curve to Linear';
    return op.config === null ? 'Reset package assumptions' : 'Updated package assumptions';
  }
  return `Applied ${op.op || 'edit'}`;
}

export function buildAutoUndoOps(es, ops) {
  if (!es || !Array.isArray(ops) || !ops.length) return null;
  const inv = [];
  for (let i = ops.length - 1; i >= 0; i--) {
    const op = ops[i];
    if (!op || typeof op !== 'object') continue;
    const v = findView(es, op.view_id);
    const bid = op.block_id || op.id;
    if (op.op === 'patch_block' && v && op.patch) {
      const blk = v.blocks?.find(b => b?.id === bid);
      if (!blk) continue;
      const rev = {};
      for (const k of Object.keys(op.patch)) rev[k] = Object.hasOwn(blk, k) ? clone(blk[k]) : null;
      inv.push({ op: 'patch_block', view_id: v.id, block_id: blk.id, patch: rev });
    } else if (op.op === 'reorder_blocks' && v) {
      const prev = (v.blocks || []).map(b => b?.id).filter(Boolean);
      if (prev.length) inv.push({ op: 'reorder_blocks', view_id: v.id, order: prev });
    } else if (op.op === 'flip_look' && v) {
      const blk = v.blocks?.find(b => b?.id === bid);
      if (blk) inv.push({ op: 'upsert_block', view_id: v.id, block: clone(blk), replace: true });
    } else if (op.op === 'remove_block' && v) {
      const idx = (v.blocks || []).findIndex(b => b?.id === bid);
      if (idx >= 0) inv.push({ op: 'upsert_block', view_id: v.id, block: clone(v.blocks[idx]), index: idx });
    } else if (op.op === 'reorder_views') {
      const prev = (es.views || []).map(x => x?.id).filter(Boolean);
      if (prev.length) inv.push({ op: 'reorder_views', order: prev });
    } else if (op.op === 'upsert_view' && op.view?.id) {
      const prevV = (es.views || []).find(x => x?.id === op.view.id);
      if (prevV) {
        const rev = { id: prevV.id };
        for (const k of Object.keys(op.view)) {
          if (k === 'id') continue;
          rev[k] = k === 'hidden' ? Boolean(prevV.hidden) : (Object.hasOwn(prevV, k) ? clone(prevV[k]) : null);
        }
        inv.push({ op: 'upsert_view', view: rev });
      }
    } else if (op.op === 'set_config') {
      const po = es.config_overrides && Object.keys(es.config_overrides).length ? clone(es.config_overrides) : null;
      inv.push({ op: 'set_config', config: po, replace: true });
    }
  }
  return inv.length ? inv : null;
}

export function createEditController(opts = {}) {
  const {
    callServerTool, updateModelContext, sendMessage,
    getPackageName = () => '', getActiveViewId = () => '',
    getParams = () => ({}), getSelection = () => ({}),
    onPayload, onStateChange, initialState = null,
  } = opts;

  let opToken = 0;
  const subs = new Set();
  const st = {
    active: Boolean(initialState?.active),
    loading: false,
    saving: false,
    prompting: false,
    error: '',
    statusText: initialState?.statusText || (initialState?.editorState?.package?.has_draft ? 'Draft pending' : 'Editing'),
    editorState: initialState?.editorState ? clone(initialState.editorState) : null,
    selectedViewId: initialState?.selectedViewId || '',
    selectedBlockId: initialState?.selectedBlockId || '',
    blockScoped: initialState?.blockScoped !== undefined ? Boolean(initialState.blockScoped) : true,
    uiMode: initialState?.uiMode === 'all' ? 'all' : 'prompt',
    activeTab: initialState?.activeTab || 'block',
    recentEdit: initialState?.recentEdit ? clone(initialState.recentEdit) : null,
    lastAiResult: initialState?.lastAiResult ? clone(initialState.lastAiResult) : null,
    undoStack: Array.isArray(initialState?.undoStack) ? clone(initialState.undoStack) : [],
  };

  const getState = () => ({ ...st, undoStack: st.undoStack.slice() });
  const notify = () => {
    const snap = getState();
    try { onStateChange?.(snap); } catch {}
    for (const fn of [...subs]) { try { fn(snap); } catch {} }
  };
  const pkgName = () => st.editorState?.package?.name || getPackageName() || 'revenue_pulse';
  const getSelectedView = () => findView(st.editorState, st.selectedViewId || getActiveViewId());
  const getSelectedBlock = () => {
    const v = getSelectedView();
    if (!Array.isArray(v?.blocks)) return null;
    return (st.selectedBlockId && v.blocks.find(b => b?.id === st.selectedBlockId)) || v.blocks.find(b => b && b.hidden !== true) || v.blocks[0] || null;
  };
  const reconcile = (prefV = '', prefB = '') => {
    const v = findView(st.editorState, prefV || st.selectedViewId || getActiveViewId());
    st.selectedViewId = v?.id || '';
    const cand = prefB || st.selectedBlockId;
    st.selectedBlockId = v?.blocks?.some(b => b?.id === cand) ? cand : firstVisBlk(v);
  };
  const emitCtx = async (summary, sc = null) => {
    if (typeof updateModelContext !== 'function' || !summary) return;
    const pkg = st.editorState?.package || {};
    const slug = pkgSlug(sc, pkgName());
    const ver = sc?.version || pkg.version || '';
    const hasDraft = Boolean(sc?.has_draft ?? pkg.has_draft);
    const txt = [
      `ForkOps in-app edit: ${slug}${ver ? '@' + ver : ''}`,
      `active_view=${st.selectedViewId || getActiveViewId() || 'none'}`,
      hasDraft ? 'draft=pending' : 'saved=published',
      summary,
    ].filter(Boolean).join(' · ');
    try { await updateModelContext(txt); } catch {}
  };
  const exportHandoff = () => ({
    active: st.active, editorState: st.editorState ? clone(st.editorState) : null,
    selectedViewId: st.selectedViewId, selectedBlockId: st.selectedBlockId,
    blockScoped: st.blockScoped, uiMode: st.uiMode, activeTab: st.activeTab,
    recentEdit: st.recentEdit ? clone(st.recentEdit) : null,
    lastAiResult: st.lastAiResult ? clone(st.lastAiResult) : null,
    undoStack: clone(st.undoStack), statusText: st.statusText,
  });

  async function fetchEditorState({ silent = false } = {}) {
    if (typeof callServerTool !== 'function') { st.error = 'Editing unavailable in this host.'; notify(); return null; }
    const tok = ++opToken;
    if (!silent) { st.loading = true; st.error = ''; st.statusText = 'Loading…'; notify(); }
    try {
      const p = getPackageName() || st.editorState?.package?.name || '';
      const data = extractToolJson(await callServerTool({ name: 'get_package_editor_state', arguments: p ? { package: p } : {} }), 'Could not load editor state.');
      if (tok !== opToken) return null;
      st.editorState = data; st.loading = false; st.error = '';
      st.statusText = data?.package?.has_draft ? 'Draft pending' : 'Editing';
      reconcile(getActiveViewId() || data?.active_view || '');
      notify();
      return data;
    } catch (err) {
      if (tok !== opToken) return null;
      st.loading = false; st.error = errDetail(err, 'Could not load editor state.'); st.statusText = 'Error';
      notify();
      return null;
    }
  }

  async function applyOps(ops, { undoOps = null, undoLabel = '', note = '', publish = false, isUndo = false, selectBlockId = '' } = {}) {
    if (typeof callServerTool !== 'function') { st.error = 'Editing unavailable in this host.'; notify(); return null; }
    if (!Array.isArray(ops) || !ops.length || st.saving) return null;

    const prevSnap = st.editorState ? clone(st.editorState) : null;
    const prevV = st.selectedViewId, prevB = st.selectedBlockId;
    const targetView = ops[0]?.view_id || prevV || getActiveViewId() || '';
    const prevIds = (findView(prevSnap, targetView)?.blocks || []).map(b => b?.id).filter(Boolean);
    const autoUndo = !isUndo ? (undoOps || buildAutoUndoOps(prevSnap, ops)) : null;

    const tok = ++opToken;
    st.saving = true; st.error = ''; st.statusText = 'Saving…'; notify();
    try {
      const p = pkgName(), params = getParams(), sel = getSelection();
      const args = {
        ...(p ? { package: p } : {}), ops,
        ...(targetView ? { view: targetView } : {}),
        ...(params && Object.keys(params).length ? { params } : {}),
        ...(sel && Object.keys(sel).length ? { selection: sel } : {}),
        ...(note ? { note } : {}), ...(publish ? { publish: true } : {}),
      };
      const res = await callServerTool({ name: 'apply_package_edit', arguments: args });
      if (tok !== opToken) return null;
      if (!res || res.isError) throw new Error(extractToolError(res, 'Could not apply package edit.'));
      const sc = parseSc(res);
      const nextPayload = res._meta?.package_v2_payload ? await unpackPackageV2Payload(res._meta) : null;
      if (tok !== opToken) return null;

      if (sc?.editor_state && typeof sc.editor_state === 'object') st.editorState = sc.editor_state;

      let finalUndo = autoUndo, addedId = '';
      if (!isUndo && !finalUndo && Array.isArray(sc?.undo_ops) && sc.undo_ops.length) finalUndo = sc.undo_ops;
      if (!isUndo && !finalUndo && ops.length === 1 && ops[0].op === 'add_recipe') {
        const nv = findView(st.editorState, targetView), prevSet = new Set(prevIds);
        const added = (nv?.blocks || []).find(b => b?.id && !prevSet.has(b.id));
        if (added?.id && nv?.id) { addedId = added.id; finalUndo = [{ op: 'remove_block', view_id: nv.id, block_id: added.id }]; }
      }
      const summary = sc?.edit_summary || (isUndo ? (note || 'Undid edit') : summarizeOp(ops[0]));
      if (!isUndo && finalUndo?.length) {
        st.undoStack = [...st.undoStack.slice(-(MAX_UNDO - 1)), {
          label: undoLabel || summary, undoOps: finalUndo, selectedViewId: prevV, selectedBlockId: prevB,
        }];
      }

      const rec = sc?.recent_edit || nextPayload?.recent_edit || null;
      if (rec) st.recentEdit = clone(rec);
      st.lastAiResult = isUndo
        ? { mode: 'apply', summary: 'Undid last change', explanation: '', recentEdit: st.recentEdit }
        : { mode: 'apply', summary, explanation: rec?.explanation || '', recentEdit: st.recentEdit };

      const hasDraft = Boolean(sc?.has_draft ?? (sc?.saved_to ? sc.saved_to === 'draft' : st.editorState?.package?.has_draft));
      st.saving = false; st.error = '';
      st.statusText = isUndo ? (hasDraft ? 'Draft pending' : 'Undone') : (hasDraft ? 'Draft pending' : (sc?.auto_forked ? 'Auto-saved · Forked' : 'Auto-saved'));
      const nextV = rec?.view_id || targetView || st.selectedViewId;
      const nextB = selectBlockId || addedId || rec?.block_id || st.selectedBlockId;
      reconcile(nextV, nextB);
      notify();

      if (nextPayload) onPayload?.(nextPayload, { structuredContent: sc, rawResult: res, editorHandoff: exportHandoff() });
      await emitCtx(summary, sc);
      return { payload: nextPayload, structuredContent: sc };
    } catch (err) {
      if (tok !== opToken) return null;
      st.saving = false; st.error = errDetail(err, 'Could not apply package edit.');
      st.statusText = st.editorState?.package?.has_draft ? 'Draft pending' : 'Editing';
      notify();
      return null;
    }
  }

  async function promptEdit(promptText, { viewId = '', blockId = '', triggerBtn = null } = {}) {
    const clean = typeof promptText === 'string' ? promptText.trim() : '';
    if (!clean || st.saving) return null;

    const prevV = st.selectedViewId, prevB = st.selectedBlockId;
    const effV = viewId || prevV || getActiveViewId() || '';
    const effB = blockId !== '' ? blockId : (st.blockScoped ? (prevB || '') : '');
    const p = pkgName() || 'revenue_pulse';
    const scopeDesc = effB ? `block '${effB}' on view '${effV || 'current'}'` : (effV ? `view '${effV}'` : 'this package');
    const handoffPrompt = `In ForkOps package '${p}' (${scopeDesc}), apply this edit using patch_package or apply_package_edit: ${clean}`;
    const tok = ++opToken;
    st.saving = false;
    st.prompting = false;
    st.error = '';
    st.statusText = st.editorState?.package?.has_draft ? 'Draft pending' : 'Editing';
    st.lastAiResult = {
      mode: 'handoff',
      reason: 'Handed off to your host assistant (BYO-token) to apply with full context and governed SQL.',
      claudePrompt: handoffPrompt,
      sent: false,
    };
    notify();
    if (typeof sendMessage === 'function') {
      try {
        await Promise.resolve(sendMessage(handoffPrompt, triggerBtn));
        if (tok === opToken && st.lastAiResult?.mode === 'handoff') {
          st.lastAiResult = { ...st.lastAiResult, sent: true };
          notify();
        }
      } catch {}
    }
    return { mode: 'handoff', structuredContent: { mode: 'handoff', claude_prompt: handoffPrompt } };
  }

  async function runDraft(tool) {
    if (typeof callServerTool !== 'function' || st.saving) return null;
    const tok = ++opToken, isPub = tool === 'publish_package';
    st.saving = true; st.error = ''; st.statusText = isPub ? 'Publishing…' : 'Discarding…'; notify();
    try {
      const p = pkgName();
      const res = await callServerTool({ name: tool, arguments: { package: p } });
      if (tok !== opToken) return null;
      if (!res || res.isError) throw new Error(extractToolError(res, isPub ? 'Could not publish draft.' : 'Could not discard draft.'));
      const sc = parseSc(res);
      const nextPayload = res._meta?.package_v2_payload ? await unpackPackageV2Payload(res._meta) : null;
      if (tok !== opToken) return null;
      if (sc?.editor_state && typeof sc.editor_state === 'object') st.editorState = sc.editor_state;
      else if (st.editorState?.package) {
        st.editorState = {
          ...st.editorState,
          package: { ...st.editorState.package, has_draft: false, ...(nextPayload?.package?.version ? { version: nextPayload.package.version, active_version: nextPayload.package.version } : {}) },
        };
      }
      if (!isPub) st.undoStack = [];
      st.saving = false; st.error = ''; st.statusText = isPub ? 'Published' : 'Editing';
      reconcile(st.selectedViewId);
      notify();
      if (nextPayload) onPayload?.(nextPayload, { structuredContent: sc, rawResult: res, editorHandoff: exportHandoff() });
      const ver = nextPayload?.package?.version || sc?.version || st.editorState?.package?.version || '';
      await emitCtx(isPub ? `Published draft for ${p}${ver ? ' (' + ver + ')' : ''}` : `Discarded draft for ${p}`, { ...sc, has_draft: false, version: ver });
      if (!isPub && !sc?.editor_state) void fetchEditorState({ silent: true });
      return { payload: nextPayload, structuredContent: sc };
    } catch (err) {
      if (tok !== opToken) return null;
      st.saving = false; st.error = errDetail(err, isPub ? 'Could not publish draft.' : 'Could not discard draft.');
      st.statusText = st.editorState?.package?.has_draft ? 'Draft pending' : 'Editing';
      notify();
      return null;
    }
  }

  return {
    getState,
    subscribe: (fn) => { subs.add(fn); return () => subs.delete(fn); },
    getSelectedView,
    getSelectedBlock,
    enter: async ({ uiMode, tab, blockId } = {}) => {
      if (uiMode === 'prompt' || uiMode === 'all') st.uiMode = uiMode;
      if (tab && ['block', 'tabs', 'assumptions', 'add'].includes(tab)) { st.activeTab = tab; st.uiMode = 'all'; }
      if (blockId) { st.selectedBlockId = blockId; st.blockScoped = true; }
      if (st.active && st.editorState) { notify(); return st.editorState; }
      st.active = true; st.error = '';
      notify();
      return fetchEditorState();
    },
    exit: () => { opToken++; st.active = st.loading = st.saving = st.prompting = false; st.error = ''; st.lastAiResult = null; notify(); },
    toggle: async () => { if (st.active) { opToken++; st.active = st.loading = st.saving = st.prompting = false; st.error = ''; st.lastAiResult = null; notify(); return false; } st.active = true; st.uiMode = 'prompt'; st.error = ''; notify(); await fetchEditorState(); return st.active; },
    syncActiveView: (vid) => { const m = vid && st.editorState?.views?.find(v => v?.id === vid); if (!m || st.selectedViewId === vid) return; st.selectedViewId = m.id; st.selectedBlockId = firstVisBlk(m); notify(); },
    selectBlock: (vid, bid, { focusTab = false } = {}) => {
      if (vid) st.selectedViewId = vid;
      if (bid !== undefined) { st.selectedBlockId = bid || ''; st.blockScoped = Boolean(bid); }
      if (focusTab && st.uiMode === 'all') st.activeTab = 'block';
      notify();
    },
    clearBlockScope: () => { if (st.blockScoped) { st.blockScoped = false; notify(); } },
    setUiMode: (m) => { if ((m === 'prompt' || m === 'all') && st.uiMode !== m) { st.uiMode = m; notify(); } },
    setTab: (t) => { if (['block', 'tabs', 'assumptions', 'add'].includes(t) && (st.activeTab !== t || st.uiMode !== 'all')) { st.activeTab = t; st.uiMode = 'all'; notify(); } },
    clearLastResult: () => { if (st.lastAiResult) { st.lastAiResult = null; notify(); } },
    applyOps,
    promptEdit,
    undo: async () => {
      if (st.saving || !st.undoStack.length) return null;
      const entry = st.undoStack.pop();
      const out = await applyOps(entry.undoOps, { isUndo: true, note: 'Undo: ' + (entry.label || 'edit'), selectBlockId: entry.selectedBlockId || '' });
      if (!out) { st.undoStack.push(entry); notify(); }
      return out;
    },
    publishDraft: () => runDraft('publish_package'),
    discardDraft: () => runDraft('discard_draft'),
    refreshEditorState: fetchEditorState,
    exportHandoff,
    askClaude: typeof sendMessage === 'function' ? sendMessage : null,
  };
}
