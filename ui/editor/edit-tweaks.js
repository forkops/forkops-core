// Shared Prompt-First starter chips & contextual Relevant Tweaks renderer (AC-PLT-32).
// Reused by both the floating Prompt-First Edit bar and the post-assistant recent_edit strip.
import { btn, el, on } from '../shared/dom.js';
import { getAdjacentLooks } from '../studio/adjacent-looks.js';
import { validateMonthlyWeights } from './edit-assumptions.js';

export const FMT_KINDS = new Set('kpi_strip geo_map funnel bar line area waterfall heatmap scatter distribution dumbbell'.split(' '));
export const KPI_FMTS = [['', 'Auto'], ['compactMoney', 'Compact Money ($1.2M)'], ['money', 'Currency ($1,200,000)'], ['pct', 'Percent (42.5%)'], ['integer', 'Integer (1,200)'], ['multiple', 'Multiple (3.0x)']];
export const NUM_FMTS = [['auto', 'Auto'], ['compact', 'Compact ($1.2M)'], ['exact', 'Exact ($1,200,000)'], ['percent', 'Percent (42.5%)'], ['integer', 'Integer (1,200)']];
const CHART_KINDS = new Set('geo_map bar line area funnel waterfall heatmap scatter combo distribution dumbbell'.split(' '));

export const blkLabel = (b) => (typeof b?.title === 'string' && b.title.trim())
  || (b?.kind === 'native_story' ? 'Story summary' : b?.kind === 'native_kpi_strip' ? 'Key metrics'
    : String(b?.metric || (typeof b?.card === 'string' ? b.card.replace(/^revenue_pulse:/, '') : '') || b?.id || 'Block').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()));

export const isSalesTrendsBlock = (b) => b?.kind === 'native_card' && (b.metric === 'sales_trends' || b.card === 'revenue_pulse:sales_trends');

export function buildFlipLookOp(viewId, block, opt) {
  if (!viewId || !block?.id || !opt) return null;
  if (opt.isNative) return { op: 'patch_block', view_id: viewId, block_id: block.id, patch: { display: opt.patch?.display || 'both' } };
  const ov = {};
  if (opt.variant && opt.variant !== 'default') {
    ov.variant = opt.variant;
    if (opt.kind === 'bar') {
      if (/^(horizontal|ranked|bullet)$/.test(opt.variant)) ov.orientation = 'horizontal';
      else if (opt.variant === 'vertical') ov.orientation = 'vertical';
      if (opt.variant === 'stacked') ov.stack = true;
      else if (opt.variant === 'stacked_100') ov.stack = '100%';
      else if (block.stack) ov.stack = null;
    }
  } else if (opt.variant === 'default' && block.variant) ov.variant = null;
  return { op: 'flip_look', view_id: viewId, block_id: block.id, type: opt.kind, ...(Object.keys(ov).length ? { overrides: ov } : {}) };
}

export function buildReorderViewOps(views, viewId, delta) {
  const vs = Array.isArray(views) ? views : [];
  const idx = vs.findIndex(v => v?.id === viewId), nxt = idx + delta;
  if (idx < 0 || nxt < 0 || nxt >= vs.length) return null;
  const order = vs.map(v => v.id);
  order.splice(nxt, 0, order.splice(idx, 1)[0]);
  return [{ op: 'reorder_views', order }];
}

export function buildStarterChips({ block, views, blockScoped, extendsRp } = {}) {
  const visTabs = (Array.isArray(views) ? views : []).filter(v => v && !v.hidden);
  if (blockScoped && block) {
    if (isSalesTrendsBlock(block)) {
      return [
        { label: block.layout === 'stacked' ? 'Put side by side' : 'Stack on separate rows', prompt: block.layout === 'stacked' ? 'Put sales cycle and deal size side by side' : 'Stack sales cycle and deal size on separate rows' },
        { label: 'Chart + table', prompt: 'Show both the chart and table on sales cycle & deal size' },
        { label: 'Hide this card', prompt: `Hide the ${blkLabel(block)} card` },
      ];
    }
    if (block.kind === 'native_card' && (block.metric === 'pacing' || block.card === 'revenue_pulse:pacing')) {
      return [
        { label: '25 / 30 / 45 pacing', prompt: 'Change quarterly pacing assumptions to Month 1 25%, Month 2 30%, Month 3 45%' },
        { label: 'Chart + table', prompt: 'Show chart and table on Bookings Pacing' },
        { label: 'Add US state map', prompt: 'Add a US state heatmap of won revenue' },
      ];
    }
    if (CHART_KINDS.has(block.kind)) {
      return [
        { label: block.kind === 'geo_map' ? 'Switch to bar chart' : 'Switch to table', prompt: block.kind === 'geo_map' ? `Switch ${blkLabel(block)} to a horizontal bar chart` : `Switch ${blkLabel(block)} to a table` },
        { label: block.span === 6 ? 'Full width' : 'Half width', prompt: block.span === 6 ? `Make ${blkLabel(block)} full width` : `Make ${blkLabel(block)} half width` },
        { label: 'Top 10 sorted', prompt: `Sort ${blkLabel(block)} descending and limit to top 10` },
      ];
    }
    if (block.kind === 'table') {
      return [
        { label: 'Switch to bar chart', prompt: `Turn ${blkLabel(block)} into a bar chart` },
        { label: 'Compact density', prompt: `Make ${blkLabel(block)} compact` },
        { label: 'Top 10 rows', prompt: `Show top 10 rows on ${blkLabel(block)}` },
      ];
    }
  }
  const chips = [];
  if (visTabs.length > 1) {
    const extra = visTabs.find(v => v.id !== 'revenue_pulse');
    chips.push({ label: `Remove ${extra?.title || 'a tab'}`, prompt: `Remove the ${extra?.title || extra?.id} tab` });
  }
  if (extendsRp) chips.push({ label: '25 / 30 / 45 pacing', prompt: 'Change quarterly pacing assumptions to Month 1 25%, Month 2 30%, Month 3 45%' });
  chips.push({ label: 'Add US state map', prompt: 'Add a US state heatmap of won revenue' });
  if (chips.length < 3) chips.push({ label: 'Stack trend charts', prompt: 'Put sales cycle and deal size on separate rows' });
  return chips.slice(0, 3);
}

export function inferTweakControls({ scope, block, recentEdit } = {}) {
  if (Array.isArray(recentEdit?.controls) && recentEdit.controls.length) return recentEdit.controls;
  if (scope === 'assumptions') return ['pacing_curve'];
  if (scope === 'tabs') return ['tabs_strip'];
  if (scope === 'block' && block) {
    if (isSalesTrendsBlock(block)) return ['paired_layout', 'span', 'display'];
    if (block.kind === 'native_card') return ['span', 'display'];
    if (CHART_KINDS.has(block.kind)) return ['looks', 'span', 'display', 'format'];
    if (block.kind === 'table' || block.kind === 'kpi_strip') return ['looks', 'span', 'format'];
    return ['title_inline', 'span'];
  }
  return ['tabs_strip'];
}

function pickTopLooks(visual, limit, block) {
  if (!Array.isArray(visual) || visual.length <= limit) return Array.isArray(visual) ? visual : [];
  const picked = [], seenId = new Set(), seenKind = new Set();
  const add = (opt) => { if (opt && !seenId.has(opt.id) && picked.length < limit) { seenId.add(opt.id); picked.push(opt); } };
  const cur = visual.find(o => o?.isCurrent) || (block?.kind ? visual.find(o => o?.kind === block.kind) : null);
  if (cur) { add(cur); seenKind.add(cur.kind); }
  // Include 1 sibling variant of the current kind (e.g. Hex Grid beside US Map)
  if (cur) add(visual.find(o => o && o.kind === cur.kind && !seenId.has(o.id)));
  // Prioritize 1 option per distinct other kind (preferring table as a high-utility flip)
  for (const o of visual) {
    if (picked.length >= limit) break;
    if (o && !seenId.has(o.id) && !seenKind.has(o.kind)) { seenKind.add(o.kind); add(o); }
  }
  const tbl = visual.find(o => o?.kind === 'table' && !seenId.has(o.id));
  if (tbl && picked.length === limit && !picked.some(o => o.kind === 'table')) picked[picked.length - 1] = tbl;
  for (const o of visual) add(o);
  return picked;
}

export function renderRelevantTweaks(doc, container, opts = {}) {
  const {
    viewId = '', block = null, views = [], config = {}, controls = [], busy = false, compact = false,
    extendsRp = false, pendingDeleteId = '', onPendingDeleteChange, getDatasetFallback = () => null,
    onPatchBlock, onFlipLook, onApplyOps, onSwitchView,
  } = opts;
  const wrap = el(doc, 'div', '', 'edit-tweaks' + (compact ? ' is-compact' : ''), { 'data-relevant-tweaks': 'true' });
  let count = 0;

  const mkGroup = (label, ctrlEl, key) => {
    const g = el(doc, 'div', '', 'edit-tweak-group', { 'data-tweak-control': key });
    g.append(el(doc, 'span', label, 'edit-tweak-label'), ctrlEl);
    wrap.append(g);
    count++;
  };

  const dsMeta = (block?.dataset && getDatasetFallback(block.dataset)) || null;
  const looks = block ? getAdjacentLooks(block, dsMeta) : null;

  for (const key of controls) {
    if (key === 'paired_layout' && block && isSalesTrendsBlock(block)) {
      const cur = ['stacked', 'side_by_side'].includes(block.layout) ? block.layout : 'auto';
      const seg = el(doc, 'div', '', 'edit-tweak-choices', { role: 'group', 'aria-label': 'Chart layout' });
      for (const [val, lbl] of [['auto', 'Auto'], ['stacked', 'Stacked'], ['side_by_side', 'Side by side']]) {
        const b = btn(doc, lbl, 'edit-tweak-choice' + (cur === val ? ' is-current' : ''), { 'data-tweak-layout': val, 'aria-pressed': String(cur === val) });
        b.disabled = busy;
        on(b, 'click', () => { if (!busy && cur !== val) onPatchBlock?.(viewId, block.id, { layout: val === 'auto' ? null : val }, 'Chart layout: ' + lbl); });
        seg.append(b);
      }
      mkGroup('Layout', seg, key);
    } else if (key === 'looks' && block && looks?.visual?.length) {
      const row = el(doc, 'div', '', 'edit-tweak-choices', { role: 'group', 'aria-label': 'Visual look' });
      for (const opt of pickTopLooks(looks.visual, compact ? 4 : 6, block)) {
        const isAct = Boolean(opt.isCurrent || (block.kind === 'geo_map' && !block.variant && opt.id === 'geo_albers'));
        const lb = btn(doc, opt.label, 'edit-tweak-choice' + (isAct ? ' is-current' : ''), {
          'data-flip-look': opt.id, 'data-flip-kind': opt.kind, 'aria-pressed': String(isAct),
        });
        lb.disabled = busy;
        on(lb, 'click', () => {
          if (busy || isAct) return;
          const op = buildFlipLookOp(viewId, block, opt);
          if (op) onFlipLook ? onFlipLook(op, opt.label) : onApplyOps?.([op], { undoLabel: 'Switch to ' + opt.label });
        });
        row.append(lb);
      }
      mkGroup('Look', row, key);
    } else if (key === 'span' && block) {
      const curSp = Number.isInteger(block.span) ? block.span : 12;
      const seg = el(doc, 'div', '', 'edit-tweak-choices', { role: 'group', 'aria-label': 'Block width' });
      const optsSp = compact ? [[6, '½'], [12, 'Full']] : [[4, '⅓'], [6, '½'], [8, '⅔'], [12, 'Full']];
      for (const [sv, sl] of optsSp) {
        const sb = btn(doc, sl, 'edit-tweak-choice' + (curSp === sv ? ' is-current' : ''), { 'data-edit-span': String(sv), 'aria-pressed': String(curSp === sv) });
        sb.disabled = busy;
        on(sb, 'click', () => { if (!busy && curSp !== sv) onPatchBlock?.(viewId, block.id, { span: sv }, `Width ${sv}/12`); });
        seg.append(sb);
      }
      mkGroup('Width', seg, key);
    } else if (key === 'display' && block && looks?.organization?.display?.supported) {
      const curD = looks.organization.display.current;
      const seg = el(doc, 'div', '', 'edit-tweak-choices', { role: 'group', 'aria-label': 'Display mode' });
      for (const [dv, dl] of [['chart', 'Chart'], ['both', 'Both'], ['table', 'Table']]) {
        const db = btn(doc, dl, 'edit-tweak-choice' + (curD === dv ? ' is-current' : ''), { 'data-tweak-display': dv, 'aria-pressed': String(curD === dv) });
        db.disabled = busy;
        on(db, 'click', () => { if (!busy && curD !== dv) onPatchBlock?.(viewId, block.id, { display: dv }, 'Display: ' + dl); });
        seg.append(db);
      }
      mkGroup('Display', seg, key);
    } else if (key === 'format' && block && looks?.formatting?.number_format?.supported && !compact) {
      const isKpi = FMT_KINDS.has(block.kind);
      const sel = el(doc, 'select', '', 'edit-select edit-select--sm', { 'data-tweak-format': 'true', 'aria-label': 'Number format' });
      sel.disabled = busy;
      const curF = isKpi ? (block.format || '') : (block.number_format || 'auto');
      for (const [fv, fl] of (isKpi ? KPI_FMTS : NUM_FMTS)) {
        const o = el(doc, 'option', fl); o.value = fv; if (String(curF) === String(fv)) o.selected = true; sel.append(o);
      }
      on(sel, 'change', () => {
        const patch = isKpi ? { format: sel.value || null, number_format: null } : { number_format: sel.value === 'auto' ? null : sel.value };
        onPatchBlock?.(viewId, block.id, patch, 'Change format');
      });
      mkGroup('Format', sel, key);
    } else if (key === 'sort_limit' && block && !compact && (looks?.organization?.sort?.supported || looks?.organization?.supportsLimit)) {
      const row = el(doc, 'div', '', 'edit-tweak-inline-row');
      if (looks.organization.sort.supported) {
        const sel = el(doc, 'select', '', 'edit-select edit-select--sm', { 'data-tweak-sort': 'true', 'aria-label': 'Sort' });
        sel.disabled = busy;
        const curS = typeof block.sort === 'string' ? block.sort : 'none';
        for (const o of looks.organization.sort.options) { const op = el(doc, 'option', o.label); op.value = o.value; if (curS === o.value) op.selected = true; sel.append(op); }
        on(sel, 'change', () => onPatchBlock?.(viewId, block.id, { sort: sel.value === 'none' ? null : sel.value }, 'Change sort'));
        row.append(sel);
      }
      if (looks.organization.supportsLimit) {
        const li = el(doc, 'input', '', 'edit-input edit-input--sm', { type: 'number', 'data-tweak-limit': 'true', 'aria-label': 'Top N', min: '1', max: '50', placeholder: 'Top N' });
        li.value = Number.isInteger(block.limit) ? String(block.limit) : ''; li.disabled = busy;
        on(li, 'change', () => { const s = li.value.trim(), n = s ? parseInt(s, 10) : null; if (s === '' || (Number.isInteger(n) && n >= 1 && n <= 50)) onPatchBlock?.(viewId, block.id, { limit: n }, 'Update limit'); });
        row.append(li);
      }
      mkGroup('Order & Top N', row, key);
    } else if (key === 'title_inline' && block && !compact) {
      const inp = el(doc, 'input', '', 'edit-input edit-input--sm', { type: 'text', 'data-tweak-title': 'true', 'aria-label': 'Card title', maxlength: '128', placeholder: blkLabel(block) });
      inp.value = typeof block.title === 'string' ? block.title : ''; inp.disabled = busy;
      const commit = () => { const nv = inp.value.trim(), pv = typeof block.title === 'string' ? block.title.trim() : ''; if (nv !== pv) onPatchBlock?.(viewId, block.id, { title: nv || null }, 'Rename card'); };
      on(inp, 'keydown', e => { if (e.key === 'Enter') { e.preventDefault(); commit(); } });
      on(inp, 'change', commit);
      mkGroup('Title', inp, key);
    } else if (key === 'pacing_curve') {
      const curve = config?.pacing?.curve || config?.pacing_curve || { type: 'linear' };
      let cType = curve.type === 'monthly_weights' ? 'monthly_weights' : 'linear';
      let rW = (Array.isArray(curve.weights) && curve.weights.length === 3 ? curve.weights : [25, 30, 45]).map(String);
      const box = el(doc, 'div', '', 'edit-tweak-pacing');
      const seg = el(doc, 'div', '', 'edit-tweak-choices', { role: 'group', 'aria-label': 'Pacing mode' });
      const bLin = btn(doc, 'Linear', 'edit-tweak-choice' + (cType === 'linear' ? ' is-current' : ''), { 'data-tweak-curve': 'linear', 'aria-pressed': String(cType === 'linear') });
      const bMon = btn(doc, 'Monthly %', 'edit-tweak-choice' + (cType === 'monthly_weights' ? ' is-current' : ''), { 'data-tweak-curve': 'monthly_weights', 'aria-pressed': String(cType === 'monthly_weights') });
      bLin.disabled = bMon.disabled = busy;
      seg.append(bLin, bMon);

      const wRow = el(doc, 'div', '', 'edit-tweak-weights');
      const wIns = ['M1', 'M2', 'M3'].map((lbl, i) => {
        const inp = el(doc, 'input', '', 'edit-input edit-input--sm edit-tweak-w-in', { type: 'number', 'data-tweak-weight': String(i), 'aria-label': `Month ${i + 1} %`, min: '0', max: '100', step: 'any' });
        inp.value = rW[i]; inp.disabled = busy;
        wRow.append(el(doc, 'span', lbl, 'edit-tweak-w-lbl'), inp);
        return inp;
      });
      const apBtn = btn(doc, 'Apply', 'recent-edit-submit', { 'data-tweak-action': 'apply-pacing' });
      wRow.append(apBtn);
      const syncP = () => {
        bLin.classList.toggle('is-current', cType === 'linear');
        bMon.classList.toggle('is-current', cType === 'monthly_weights');
        bLin.setAttribute('aria-pressed', String(cType === 'linear'));
        bMon.setAttribute('aria-pressed', String(cType === 'monthly_weights'));
        wRow.hidden = cType !== 'monthly_weights';
        if (cType === 'monthly_weights') apBtn.disabled = busy || !validateMonthlyWeights(rW).ok;
      };
      on(bLin, 'click', () => {
        if (busy) return;
        cType = 'linear'; syncP();
        onApplyOps?.([{ op: 'set_config', config: { pacing: { curve: { type: 'linear' } } } }], { undoLabel: 'Set linear pacing' });
      });
      on(bMon, 'click', () => { if (!busy) { cType = 'monthly_weights'; syncP(); } });
      wIns.forEach((inp, i) => on(inp, 'input', () => { rW[i] = inp.value; syncP(); }));
      on(apBtn, 'click', () => {
        const v = validateMonthlyWeights(rW);
        if (!busy && v.ok) onApplyOps?.([{ op: 'set_config', config: { pacing: { curve: { type: 'monthly_weights', weights: v.weights } } } }], { undoLabel: `Pacing ${v.weights.join('/')}` });
      });
      syncP();
      box.append(seg, wRow);
      mkGroup('Pacing curve', box, key);
    } else if (key === 'tabs_strip' && Array.isArray(views) && views.length) {
      const visCount = views.filter(v => v && !v.hidden).length;
      const strip = el(doc, 'div', '', 'edit-tweak-tabs');
      views.forEach((v, idx) => {
        if (!v?.id) return;
        const isBase = Boolean(v.is_base || v.is_virtual_overview || (extendsRp && v.id === 'revenue_pulse'));
        const isLastVis = !v.hidden && visCount <= 1;
        const confirming = pendingDeleteId === v.id;
        const chip = el(doc, 'div', '', 'edit-tweak-tab-chip' + (v.hidden ? ' is-hidden' : '') + (v.id === viewId ? ' is-current' : ''), { 'data-tweak-tab': v.id });
        const nameBtn = btn(doc, v.title || v.id, 'edit-tweak-tab-name', { 'data-tweak-tab-open': v.id });
        nameBtn.disabled = busy || v.hidden;
        on(nameBtn, 'click', () => { if (!v.hidden) onSwitchView?.(v.id); });
        const acts = el(doc, 'span', '', 'edit-tweak-tab-acts');
        if (!compact && views.length > 1) {
          const mvL = btn(doc, '←', 'edit-tweak-tab-act', { 'data-tweak-tab-act': 'left', 'aria-label': `Move ${v.title || v.id} left` });
          mvL.disabled = busy || idx <= 0;
          on(mvL, 'click', () => { const ops = buildReorderViewOps(views, v.id, -1); if (ops) onApplyOps?.(ops, { undoLabel: `Move ${v.title || v.id}` }); });
          acts.append(mvL);
        }
        const hBtn = btn(doc, v.hidden ? 'Show' : 'Hide', 'edit-tweak-tab-act', { 'data-tweak-tab-act': 'toggle-hidden', title: isLastVis ? 'Keep at least one visible tab' : '' });
        hBtn.disabled = busy || isLastVis;
        on(hBtn, 'click', () => {
          onPendingDeleteChange?.('');
          onApplyOps?.([{ op: 'upsert_view', view: { id: v.id, hidden: !v.hidden } }], { undoLabel: `${v.hidden ? 'Show' : 'Hide'} ${v.title || v.id}` });
        });
        acts.append(hBtn);
        if (!isBase) {
          const dBtn = btn(doc, confirming ? 'Confirm' : '×', 'edit-tweak-tab-act' + (confirming ? ' is-confirm' : ' is-danger'), { 'data-tweak-tab-act': 'delete', 'aria-label': confirming ? `Confirm delete ${v.title || v.id}` : `Delete ${v.title || v.id}` });
          dBtn.disabled = busy || isLastVis;
          on(dBtn, 'click', () => {
            if (!confirming) { onPendingDeleteChange?.(v.id); return; }
            onPendingDeleteChange?.('');
            onApplyOps?.([{ op: 'remove_view', id: v.id }], { undoLabel: `Delete ${v.title || v.id}` });
          });
          acts.append(dBtn);
        }
        chip.append(nameBtn, acts);
        strip.append(chip);
      });
      mkGroup('Tabs', strip, key);
    }
  }

  if (count > 0) container.append(wrap);
  return count;
}
