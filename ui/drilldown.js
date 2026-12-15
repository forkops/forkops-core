// ForkOps in-place 2-level drill-down (Pipeline Movement + Story -> Reps -> Deals)
// and Option A in-App full-list view ("Open all N as a view").
// Strictly DOM APIs (textContent only), zero client metric math, exact server tie-out.

import { btn as makeBtn, el as makeEl, on, safeFocus } from './shared/dom.js';
import { safeHubSpotUrl } from './shared/format.js';

const MAX_INLINE_ROWS = 8;

export { safeHubSpotUrl };

export function readInitialDrill(view) {
  try {
    const loc = view?.location;
    if (!loc) return null;
    if (typeof loc.search === 'string' && loc.search) {
      const val = new URLSearchParams(loc.search).get('drill');
      if (val) return val;
    }
    if (typeof loc.hash === 'string' && loc.hash.startsWith('#drill=')) {
      return decodeURIComponent(loc.hash.slice(7));
    }
  } catch { /* opaque origin */ }
  return null;
}

export function syncDrillUrl(view, drillPath) {
  try {
    const loc = view?.location, hist = view?.history;
    if (!loc || !hist?.replaceState || loc.origin === 'null' || loc.protocol === 'about:' || loc.protocol === 'data:') return;
    const u = new URL(loc.href);
    if (drillPath) u.searchParams.set('drill', drillPath);
    else u.searchParams.delete('drill');
    hist.replaceState(null, '', u.pathname + u.search + u.hash);
  } catch { /* sandbox */ }
}

const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
const col = (key, label, numeric = 0, extra) => ({ key, label, numeric: !!numeric, ...extra });
const cell = (doc, tx, c) => makeEl(doc, 'span', tx === '' ? undefined : tx, c, { 'data-full-text': tx });
const extLink = (doc, label, rawUrl, openLink) => {
  const safe = safeHubSpotUrl(rawUrl);
  if (!safe) return null;
  const a = makeEl(doc, 'a', label, 'fo-link', { href: safe, target: '_blank', rel: 'noopener noreferrer' });
  on(a, 'click', e => { if (typeof openLink === 'function') { e.preventDefault(); openLink(safe); } });
  return a;
};
const unfurlWrap = (doc, open, id) => {
  const u = makeEl(doc, 'div', undefined, open ? 'fo-unfurl is-open' : 'fo-unfurl', id ? { id } : undefined);
  const i = makeEl(doc, 'div', undefined, 'fo-unfurl__inner');
  u.append(i);
  return [u, i];
};
const headRow = (doc, cls, cols) => {
  const r = makeEl(doc, 'div', undefined, cls);
  for (const h of cols) r.append(makeEl(doc, 'span', h));
  return r;
};
const moreRow = (doc, count, openFullView, specFn) => {
  const m = makeEl(doc, 'div', undefined, 'fo-panel__more'), b = makeBtn(doc, 'Open all ' + count + ' as a view', 'fo-link');
  on(b, 'click', () => openFullView(specFn()));
  m.append(b, makeEl(doc, 'span', ' · top ' + MAX_INLINE_ROWS + ' shown', 'fo-prov'));
  return m;
};

function renderSlashCrumbs(doc, container, items) {
  container.replaceChildren();
  items.forEach((item, idx) => {
    if (idx > 0) container.append(makeEl(doc, 'i', '/'));
    if (item.onClick && !item.current) {
      const b = makeBtn(doc, item.label, item.role ? 'fo-crumb fo-crumb--root' : 'fo-crumb');
      on(b, 'click', item.onClick);
      container.append(b);
    } else if (item.role) {
      container.append(makeEl(doc, 'b', item.label));
    } else container.append(makeEl(doc, 'span', item.label, item.current ? 'fo-crumb is-current' : 'fo-crumb'));
  });
}

// ---------------------------------------------------------------------------
// 1. Pipeline Movement interactive bridge + 2-level inline drill-down
// ---------------------------------------------------------------------------
const PRESET_ORDER = ['day', 'yesterday', 'week', 'mtd', 'qtd'];
const WIN_LABELS = { day: 'today', yesterday: 'yesterday', week: 'this week', mtd: 'mtd', qtd: 'qtd', custom: 'custom' };
const ISO_DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

function formatShortIso(iso) {
  if (typeof iso !== 'string' || !ISO_DAY_RE.test(iso)) return '';
  const [y, m, d] = iso.split('-').map(Number);
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  if (!m || m < 1 || m > 12 || !d) return iso;
  return months[m - 1] + ' ' + d;
}

export function mountPipelineBridge({
  document: doc, view, host, bridgeData, defaultWindow = 'week',
  headlineEl, supportEl, provEl, crumbsEl, windowSegEl,
  openLink, openFullView, announce, attachTooltip, onOpenChange, onWindowChange, initialDrill,
  movementBounds, loadCustomRange, onCustomLoaded, rootLabel, customSupport,
}) {
  const rootLbl = rootLabel || 'Pipeline movement';
  const el = (t, tx, c, a) => makeEl(doc, t, tx === '' ? undefined : tx, c, a);
  const btn = (tx, c, a) => makeBtn(doc, tx, c, a);
  const windowsMap = { ...(bridgeData || {}) };
  const wins = PRESET_ORDER.filter(k => windowsMap[k]);
  const hasCustom = typeof loadCustomRange === 'function';
  const st = {
    win: wins.includes(defaultWindow) ? defaultWindow : (wins[0] || 'week'),
    l1: null,
    l2: null,
    customOpen: false,
    loading: false,
  };
  let reqSeq = 0;
  const customCache = new Map();

  if (typeof initialDrill === 'string' && initialDrill.startsWith('pipeline_movement/')) {
    const parts = initialDrill.split('/');
    if (parts[1] && windowsMap[parts[1]]) {
      st.win = parts[1];
      const matchB = (windowsMap[st.win].buckets || []).find(b => b.key === parts[2] && b.count > 0);
      if (matchB) {
        st.l1 = matchB.key;
        if (parts[3] && (matchB.deals || []).some(d => d.id === parts[3])) st.l2 = parts[3];
      }
    }
  }

  const W = () => windowsMap[st.win];
  const bucketOf = k => (W()?.buckets || []).find(b => b.key === k) || null;

  let dateBar = null, fromInput = null, toInput = null, applyBtn = null, dateNote = null;
  const defaultHint = () => (
    movementBounds?.earliest_history_date
      ? 'History starts ' + formatShortIso(movementBounds.earliest_history_date)
      : ''
  );
  const setDateNote = (msg, isError = false) => {
    if (!dateNote) return;
    dateNote.textContent = msg || defaultHint();
    dateNote.classList.toggle('is-error', Boolean(isError && msg));
  };
  const syncInputsFromActive = () => {
    if (!fromInput || !toInput) return;
    const cur = W();
    const fallbackEnd = cur?.end_date || movementBounds?.max_date || '';
    const fallbackFrom = cur?.from_date || cur?.start_date || fallbackEnd;
    if (!fromInput.value && fallbackFrom) fromInput.value = fallbackFrom;
    if (!toInput.value && fallbackEnd) toInput.value = fallbackEnd;
    if (movementBounds?.max_date) {
      fromInput.max = movementBounds.max_date;
      toInput.max = movementBounds.max_date;
    }
  };

  const segButtons = [];
  if (windowSegEl) {
    windowSegEl.replaceChildren();
    for (const wKey of wins) {
      const b = btn(WIN_LABELS[wKey] || wKey, '', { role: 'radio', 'data-w': wKey, 'aria-checked': String(wKey === st.win) });
      on(b, 'click', () => {
        st.customOpen = false;
        if (dateBar) dateBar.hidden = true;
        if (st.win === wKey) { updateSegChecked(); return; }
        reqSeq++;
        st.loading = false;
        if (applyBtn) { applyBtn.disabled = false; applyBtn.textContent = 'Apply'; }
        st.win = wKey;
        const nextB = st.l1 ? bucketOf(st.l1) : null;
        if (!nextB || !nextB.count) { st.l1 = null; st.l2 = null; }
        else if (st.l2 && !(nextB.deals || []).some(d => d.id === st.l2)) st.l2 = null;
        render(true);
        onWindowChange?.(wKey);
      });
      segButtons.push({ key: wKey, btn: b });
      windowSegEl.append(b);
    }
    if (hasCustom) {
      const cb = btn(WIN_LABELS.custom, '', { role: 'radio', 'data-w': 'custom', 'aria-checked': 'false' });
      on(cb, 'click', () => {
        if (st.customOpen && st.win === 'custom') {
          st.customOpen = false;
          if (dateBar) dateBar.hidden = true;
          return;
        }
        st.customOpen = true;
        syncInputsFromActive();
        setDateNote('', false);
        if (dateBar) dateBar.hidden = false;
        if (windowsMap.custom && st.win !== 'custom') {
          st.win = 'custom';
          const nextB = st.l1 ? bucketOf(st.l1) : null;
          if (!nextB || !nextB.count) { st.l1 = null; st.l2 = null; }
          else if (st.l2 && !(nextB.deals || []).some(d => d.id === st.l2)) st.l2 = null;
          render(true);
        } else {
          updateSegChecked();
        }
        safeFocus(fromInput, { preventScroll: true });
      });
      segButtons.push({ key: 'custom', btn: cb });
      windowSegEl.append(cb);
    }
  }

  function updateSegChecked() {
    for (const item of segButtons) {
      const checked = item.key === 'custom' ? (st.win === 'custom' || st.customOpen) : (item.key === st.win && !st.customOpen);
      item.btn.setAttribute('aria-checked', String(checked));
    }
  }

  async function applyCustomDates(e) {
    if (e && typeof e.preventDefault === 'function') e.preventDefault();
    if (!hasCustom || !fromInput || !toInput) return;
    const fromVal = String(fromInput.value || '').trim();
    const toVal = String(toInput.value || '').trim();
    if (!ISO_DAY_RE.test(fromVal) || !ISO_DAY_RE.test(toVal)) {
      return setDateNote('Choose both start and end dates.', true);
    }
    if (fromVal > toVal) {
      return setDateNote('Start date must be on or before end date.', true);
    }
    if (movementBounds?.max_date && toVal > movementBounds.max_date) {
      return setDateNote('End date cannot be after ' + formatShortIso(movementBounds.max_date) + '.', true);
    }
    const cacheKey = fromVal + '|' + toVal;
    const cached = customCache.get(cacheKey);
    if (cached) {
      windowsMap.custom = cached.window;
      st.win = 'custom';
      st.l1 = st.l2 = null;
      setDateNote('', false);
      render(true);
      onCustomLoaded?.(cached);
      if (announce) announce.textContent = 'Custom pipeline movement loaded: ' + (cached.window.range || '');
      return;
    }
    const seq = ++reqSeq;
    st.loading = true;
    if (applyBtn) { applyBtn.disabled = true; applyBtn.textContent = 'Loading…'; }
    setDateNote('Computing bridge…', false);
    try {
      const res = await loadCustomRange({
        start_date: fromVal,
        end_date: toVal,
        period: movementBounds?.period || undefined,
      });
      if (seq !== reqSeq) return;
      customCache.set(cacheKey, res);
      windowsMap.custom = res.window;
      st.win = 'custom';
      st.l1 = st.l2 = null;
      st.loading = false;
      if (applyBtn) { applyBtn.disabled = false; applyBtn.textContent = 'Apply'; }
      setDateNote('', false);
      render(true);
      onCustomLoaded?.(res);
      if (announce) announce.textContent = 'Custom pipeline movement loaded: ' + (res.window.range || '');
    } catch (err) {
      if (seq !== reqSeq) return;
      st.loading = false;
      if (applyBtn) { applyBtn.disabled = false; applyBtn.textContent = 'Apply'; }
      const msg = String(err?.message || 'Could not load custom date range.').slice(0, 180);
      setDateNote(msg, true);
      if (announce) announce.textContent = msg;
    }
  }

  if (hasCustom) {
    dateBar = el('form', '', 'fo-date-bar', { 'aria-label': 'Custom date range' });
    dateBar.hidden = true;
    const fromLbl = el('label', '', 'fo-date-field');
    fromLbl.append(el('span', 'from'));
    fromInput = el('input', '', 'fo-date-input', { type: 'date', name: 'from', 'aria-label': 'Start date' });
    fromLbl.append(fromInput);
    const toLbl = el('label', '', 'fo-date-field');
    toLbl.append(el('span', 'to'));
    toInput = el('input', '', 'fo-date-input', { type: 'date', name: 'to', 'aria-label': 'End date' });
    toLbl.append(toInput);
    applyBtn = el('button', 'Apply', 'fo-date-apply', { type: 'submit' });
    dateNote = el('span', defaultHint(), 'fo-date-note', { role: 'status', 'aria-live': 'polite' });
    dateBar.append(fromLbl, el('span', '–', 'fo-date-sep', { 'aria-hidden': 'true' }), toLbl, applyBtn, dateNote);
    on(dateBar, 'submit', applyCustomDates);
  }

  const bridgeWrap = el('div', '', 'fo-bridge-wrap');
  host.replaceChildren(...(dateBar ? [dateBar, bridgeWrap] : [bridgeWrap]));

  const syncUrl = () => {
    if (!st.l1 || st.win === 'custom') return syncDrillUrl(view, null);
    syncDrillUrl(view, ['pipeline_movement', st.win, st.l1, ...(st.l2 ? [st.l2] : [])].join('/'));
  };

  function updateCrumbs() {
    if (!crumbsEl) return;
    const items = [];
    if (!st.l1) items.push({ label: rootLbl, role: true, current: true });
    else {
      items.push({ label: rootLbl, role: true, onClick: () => { const p = st.l1; st.l1 = st.l2 = null; render(false); safeFocus(host.querySelector('[data-bucket="' + p + '"]')); } });
      const b = bucketOf(st.l1), bLabel = b?.label || st.l1;
      if (!st.l2) items.push({ label: bLabel, current: true });
      else {
        items.push({ label: bLabel, onClick: () => { const p = st.l2; st.l2 = null; render(false); safeFocus(host.querySelector('[data-deal="' + p + '"]')); } });
        const d = (b?.deals || []).find(x => x.id === st.l2);
        if (d) items.push({ label: d.co || d.name, current: true });
      }
    }
    renderSlashCrumbs(doc, crumbsEl, items);
  }

  function buildBucketPanel(b, w) {
    const panel = el('div', '', 'fo-panel', { 'data-panel': b.key });
    panel.append(headRow(doc, 'fo-panel__head', ['deal', 'owner', 'what changed', 'stage', 'impact', '']));
    for (const d of (b.deals || []).slice(0, MAX_INLINE_ROWS)) {
      const isOpen = st.l2 === d.id, uid = 'fo-u-d-' + st.win + '-' + d.id;
      const drow = btn('', 'fo-drow', { 'data-deal': d.id, 'aria-expanded': String(isOpen), 'aria-controls': uid });
      drow.append(cell(doc, d.name), cell(doc, d.owner, 'm'), cell(doc, d.change, 'm'), cell(doc, d.stage, 'm'), cell(doc, d.impact, 'n'), el('span', '›', 'fo-chev', { 'aria-hidden': 'true' }));
      on(drow, 'click', () => { st.l2 = st.l2 === d.id ? null : d.id; render(false); if (st.l2 && announce) announce.textContent = d.name + ' details opened.'; });

      const [unfurl, inner] = unfurlWrap(doc, isOpen, uid), dl = el('dl', '', 'fo-detail');
      for (const [label, fromVal, toVal] of d.fields || []) {
        const box = el('div'), dd = el('dd');
        if (fromVal === toVal) dd.append(el('span', toVal, 'same'));
        else dd.append(el('span', fromVal, 'from'), el('span', '→', 'arrow'), el('span', toVal));
        box.append(el('dt', String(label).toLowerCase()), dd); dl.append(box);
      }
      const linkBox = el('div'), hsLink = extLink(doc, 'Open in HubSpot ↗', d.url, openLink);
      if (hsLink) linkBox.append(hsLink);
      dl.append(linkBox); inner.append(dl); panel.append(drow, unfurl);
    }

    const totalRow = el('div', '', 'fo-panel__total');
    totalRow.append(el('span', plural(b.count, 'deal')), el('span', b.exact, 'n'));
    panel.append(totalRow);

    const excl = w.excluded_missing_amount || {}, exclCount = (excl.start || 0) + (excl.end || 0);
    if (exclCount > 0) panel.append(el('div', plural(exclCount, 'deal') + ' excluded: missing amount', 'fo-panel__excluded'));

    if ((b.deals || []).length > MAX_INLINE_ROWS && typeof openFullView === 'function') {
      panel.append(moreRow(doc, b.count, openFullView, () => ({
        kind: 'movement_bucket',
        crumbs: [rootLbl, b.label],
        title: b.label + ' · ' + w.label,
        subtitle: w.range + ' · ' + b.count + ' deals · ' + b.exact,
        columns: [col('name', 'deal', 0, { isLink: true }), col('owner', 'owner'), col('change', 'what changed'), col('stage', 'stage'), col('impact', 'impact', 1, { sortKey: 'imp' })],
        rows: b.deals || [], totalLabel: plural(b.count, 'deal'), totalValue: b.exact,
        excludedNote: exclCount > 0 ? (exclCount + ' excluded: missing amount') : '',
      })));
    }
    return panel;
  }

  const totalBridgeRow = (label, count, disp, cls, trackChild) => {
    const r = el('div', '', cls, { role: 'presentation' });
    const tr = el('span', '', 'fo-brow__track');
    if (trackChild) tr.append(trackChild);
    r.append(el('span', label), el('span', plural(count, 'deal'), 'fo-brow__count'), tr, el('span', disp, 'fo-brow__val'), el('span', '', 'fo-chev'));
    return r;
  };

  function buildFlowSummary(fs, buckets) {
    const bar = el('div', '', 'fo-bridge-summary', { role: 'group', 'aria-label': 'Pipeline movement summary' });
    const read = el('div', '', 'fo-bridge-summary__read');
    read.append(
      el('span', fs.read_label, 'fo-status fo-status--quiet fo-status--' + (fs.verdict || 'neutral')),
      el('span', fs.read_detail, 'fo-bridge-summary__detail'),
    );
    const hasSlipped = buckets.some(b => b.key === 'slipped' && (b.count || 0) > 0);
    const hasLost = buckets.some(b => (b.key === 'closed_lost' || b.key === 'downsized') && (b.count || 0) > 0);
    const dragMod = hasSlipped && !hasLost ? 'slipped' : 'erosion';
    const legend = el('div', '', 'fo-bridge-summary__legend', { 'aria-label': 'Flow totals' });
    for (const [chipMod, lbl, val] of [
      ['inflow', 'Added', fs.added_disp],
      ['won', 'Won', fs.won_disp],
      [dragMod, 'Slipped & lost', fs.erosion_disp],
    ]) {
      const item = el('span', '', 'fo-bsw');
      item.append(el('i', '', 'fo-bsw__chip fo-bsw__chip--' + chipMod, { 'aria-hidden': 'true' }), el('b', lbl), el('span', val, 'fo-bsw__val'));
      legend.append(item);
    }
    bar.append(read, legend);
    return bar;
  }

  function render(windowChanged) {
    const w = W();
    if (!w) return;
    if (headlineEl) headlineEl.textContent = w.headline || '';
    if (supportEl) { const sup = customSupport || w.support || ''; supportEl.textContent = sup; supportEl.hidden = !sup; }
    if (provEl) { provEl.textContent = w.range || ''; provEl.hidden = !w.range; }
    updateSegChecked();

    bridgeWrap.replaceChildren();
    if (w.state === 'syncing') {
      const box = el('div', '', 'fo-syncing-field', { role: 'status', 'aria-live': 'polite' });
      const lbl = el('span', '', 'fo-syncing-label');
      lbl.append(el('span', '', 'fo-syncing-dot', { 'aria-hidden': 'true' }), el('span', 'Building pipeline history…'));
      box.append(lbl, el('p', w.support || 'Deal property history is finishing its initial backfill. Refresh shortly for the full bridge.'));
      bridgeWrap.append(box); updateCrumbs(); onOpenChange?.(false); return syncUrl();
    }
    if (w.state === 'cant_compute') {
      const cc = el('div', '', 'fo-cc-field');
      cc.append(el('span', 'can’t compute', 'fo-cc'), el('p', w.support || 'Pipeline movement history is unavailable for this window.'));
      bridgeWrap.append(cc); updateCrumbs(); onOpenChange?.(false); return syncUrl();
    }

    const buckets = w.buckets || [];
    if (w.flow_summary) bridgeWrap.append(buildFlowSummary(w.flow_summary, buckets));

    const bridge = el('div', '', 'fo-bridge');
    const axis = el('span', '', 'fo-brow__axis', { 'aria-hidden': 'true' });
    axis.append(el('span', '← outflows', 'fo-brow__axis-l'), el('span', 'inflows →', 'fo-brow__axis-r'));
    bridge.append(totalBridgeRow('Start open', w.start_count, w.start_disp, 'fo-brow fo-brow--total', axis));
    const maxAbs = Math.max(1, ...buckets.map(b => Math.abs(b.signed || 0))), namedSet = new Set(w.named || []);

    for (const b of buckets) {
      const has = (b.count || 0) > 0, isNamed = namedSet.has(b.key), isOpen = st.l1 === b.key && has;
      const cat = b.category || (b.good ? ((b.signed || 0) < 0 ? 'won' : 'inflow') : (b.key === 'slipped' ? 'slipped' : 'erosion'));
      const item = el('div', '', 'fo-bitem'), rowBtn = btn('', 'fo-brow', { 'data-bucket': b.key, 'data-category': cat, 'aria-expanded': String(isOpen), 'aria-controls': 'fo-u-' + st.win + '-' + b.key });
      rowBtn.disabled = !has;
      const track = el('span', '', 'fo-brow__track'), bar = el('span', '', 'fo-brow__bar fo-brow__bar--' + cat + (isNamed ? ' is-subject' : '') + (has ? '' : ' is-zero'));
      const widthPct = has ? (Math.abs(b.signed || 0) / maxAbs * 50) : 0;
      bar.style.width = has ? (Math.round(widthPct * 100) / 100) + '%' : '1px';
      bar.style.left = !has ? '50%' : ((b.signed || 0) > 0 ? '50%' : (Math.round((50 - widthPct) * 100) / 100) + '%');
      track.append(bar);
      const valCls = !has ? '' : isNamed ? (cat === 'won' ? ' t-good' : cat === 'erosion' ? ' t-bad' : '') : '';
      rowBtn.append(
        el('span', b.label, 'fo-brow__label'), el('span', has ? plural(b.count, 'deal') : '', 'fo-brow__count'), track,
        el('span', b.disp, 'fo-brow__val' + valCls), el('span', '›', 'fo-chev', { 'aria-hidden': 'true' }),
      );
      if (attachTooltip && b.tooltip) attachTooltip(rowBtn, () => b.tooltip, { tapToggle: false });
      if (has) on(rowBtn, 'click', () => {
        st.l1 = st.l1 === b.key ? null : b.key; st.l2 = null; render(false);
        if (announce) announce.textContent = st.l1 ? (b.label + ' opened: ' + b.count + ' deals totaling ' + b.exact) : (b.label + ' closed.');
      });
      const [unfurl, inner] = unfurlWrap(doc, isOpen, 'fo-u-' + st.win + '-' + b.key);
      if (isOpen) inner.append(buildBucketPanel(b, w));
      item.append(rowBtn, unfurl); bridge.append(item);
    }

    let netNode = null;
    if (w.net_disp && w.net_disp !== '—') {
      const netVerdict = w.flow_summary?.verdict || ((w.net || 0) > 0 ? 'good' : (w.net || 0) < 0 ? 'bad' : 'neutral');
      const netText = 'Net ' + w.net_disp + (w.flow_summary?.net_pct_disp ? ' · ' + w.flow_summary.net_pct_disp : '');
      netNode = el('span', netText, 'fo-bridge-net fo-bridge-net--' + netVerdict);
    }
    bridge.append(totalBridgeRow('End open', w.end_count, w.end_disp, 'fo-brow fo-brow--total fo-brow--end', netNode));
    if (windowChanged) bridge.classList.add('is-tick');
    bridgeWrap.append(bridge); updateCrumbs(); onOpenChange?.(Boolean(st.l1)); syncUrl();
  }

  const handleEscape = () => {
    if (st.l2) { const p = st.l2; st.l2 = null; render(false); safeFocus(host.querySelector('[data-deal="' + p + '"]')); return true; }
    if (st.l1) { const p = st.l1; st.l1 = null; render(false); safeFocus(host.querySelector('[data-bucket="' + p + '"]')); return true; }
    if (st.customOpen) { st.customOpen = false; if (dateBar) dateBar.hidden = true; updateSegChecked(); safeFocus(windowSegEl?.querySelector('[data-w="custom"]')); return true; }
    return false;
  };
  const reset = () => {
    reqSeq++;
    st.loading = false;
    st.customOpen = false;
    if (dateBar) dateBar.hidden = true;
    if (applyBtn) { applyBtn.disabled = false; applyBtn.textContent = 'Apply'; }
    st.win = wins.includes(defaultWindow) ? defaultWindow : (wins[0] || 'week');
    st.l1 = st.l2 = null;
    render(false);
    onWindowChange?.(st.win);
  };
  render(false);
  return { handleEscape, reset, isOpen: () => Boolean(st.l1) };
}

// ---------------------------------------------------------------------------
// 2. Story Number inline 2-level drill-down (Total -> Reps -> Rep's Deals)
// ---------------------------------------------------------------------------
export function mountStoryDrill({
  document: doc, view, triggerBtn, panelHost, drillData, periodLabel,
  openLink, openFullView, addRepBtn, announce, initialDrill,
}) {
  const el = (t, tx, c, a) => makeEl(doc, t, tx === '' ? undefined : tx, c, a);
  const btn = (tx, c, a) => makeBtn(doc, tx, c, a);
  const st = { open: false, repId: null };
  if (typeof initialDrill === 'string' && initialDrill.startsWith('story')) {
    const parts = initialDrill.split('/');
    st.open = true;
    if (parts[1] && (drillData.reps || []).some(r => r.id === parts[1])) st.repId = parts[1];
  }
  const syncUrl = () => syncDrillUrl(view, !st.open ? null : (st.repId ? ('story/' + encodeURIComponent(st.repId)) : 'story'));

  function buildRepDeals(rep) {
    const box = el('div', '', 'fo-rep-deals');
    box.append(headRow(doc, 'fo-rep-deals__head', ['deal', 'closed', 'stage', 'amount', '']));
    for (const d of (rep.deals || []).slice(0, MAX_INLINE_ROWS)) {
      const row = el('div', '', 'fo-rep-deals__row'), linkCell = el('span'), a = extLink(doc, 'HubSpot ↗', d.url, openLink);
      if (a) linkCell.append(a);
      row.append(cell(doc, d.name), el('span', d.closed, 'm'), cell(doc, d.stage, 'm'), cell(doc, d.amount_exact, 'n'), linkCell);
      box.append(row);
    }
    const total = el('div', '', 'fo-rep-deals__total');
    total.append(el('span', plural(rep.deal_count, 'deal')), el('span', rep.closed_won_exact, 'n'));
    box.append(total);
    if ((rep.deals || []).length > MAX_INLINE_ROWS && typeof openFullView === 'function') {
      box.append(moreRow(doc, rep.deal_count, openFullView, () => ({
        kind: 'story_rep_deals', crumbs: [periodLabel || 'QTD', rep.name],
        title: rep.name + ' · Closed won', subtitle: rep.deal_count + ' deals · ' + rep.closed_won_exact,
        columns: [col('name', 'deal', 0, { isLink: true }), col('closed', 'closed'), col('stage', 'stage'), col('amount_exact', 'amount', 1, { sortKey: 'amount' })],
        rows: rep.deals || [], totalLabel: plural(rep.deal_count, 'deal'), totalValue: rep.closed_won_exact,
      })));
    }
    return box;
  }

  function render() {
    triggerBtn.setAttribute('aria-expanded', String(st.open));
    panelHost.hidden = !st.open; panelHost.classList.toggle('is-open', st.open); panelHost.replaceChildren();
    const [unfurl, inner] = unfurlWrap(doc, st.open);
    if (st.open) {
      const panel = el('div', '', 'fo-panel fo-story__panel');
      panel.append(headRow(doc, 'fo-panel__head', ['rep', 'deals', 'goal', 'pace', 'closed won', '']));
      const reps = drillData.reps || [];
      for (const rep of reps.slice(0, MAX_INLINE_ROWS)) {
        const hasDeals = (rep.deals || []).length > 0, isOpen = st.repId === rep.id && hasDeals;
        const drow = btn('', 'fo-drow', { 'data-rep': rep.id, 'aria-expanded': String(isOpen) });
        drow.disabled = !hasDeals;
        drow.append(cell(doc, rep.name), el('span', String(rep.deal_count), 'n m'), el('span', rep.quota_disp, 'n m'), el('span', rep.pace_disp, 'n' + (rep.verdict === 'good' ? ' t-good' : rep.verdict === 'bad' ? ' t-bad' : '')), cell(doc, rep.closed_won_exact, 'n'), el('span', hasDeals ? '›' : '', 'fo-chev', { 'aria-hidden': 'true' }));
        if (hasDeals) on(drow, 'click', () => { st.repId = st.repId === rep.id ? null : rep.id; render(); if (announce) announce.textContent = st.repId ? (rep.name + ' deals opened.') : (rep.name + ' deals closed.'); });
        const [repUnfurl, repInner] = unfurlWrap(doc, isOpen);
        if (isOpen) repInner.append(buildRepDeals(rep));
        panel.append(drow, repUnfurl);
      }
      const totalRow = el('div', '', 'fo-panel__total');
      totalRow.append(el('span', plural(drillData.rep_count, 'rep') + ' · ' + plural(drillData.deal_count, 'deal')), el('span', drillData.total_exact, 'n'));
      panel.append(totalRow);
      if (addRepBtn) panel.append(addRepBtn());
      if (drillData.excluded_missing_amount > 0) panel.append(el('div', drillData.excluded_missing_amount + ' excluded: missing amount', 'fo-panel__excluded'));
      if (reps.length > MAX_INLINE_ROWS && typeof openFullView === 'function') {
        panel.append(moreRow(doc, reps.length, openFullView, () => ({
          kind: 'story_reps', crumbs: [periodLabel || 'QTD', 'Reps'],
          title: 'Closed won by rep', subtitle: drillData.rep_count + ' reps · ' + drillData.deal_count + ' deals · ' + drillData.total_exact,
          columns: [col('name', 'rep'), col('deal_count', 'deals', 1), col('quota_disp', 'goal', 1), col('pace_disp', 'pace', 1), col('closed_won_exact', 'closed won', 1, { sortKey: 'closed_won' })],
          rows: reps, totalLabel: drillData.rep_count + ' reps · ' + drillData.deal_count + ' deals', totalValue: drillData.total_exact,
        })));
      }
      inner.append(panel);
    }
    panelHost.append(unfurl); syncUrl();
  }

  on(triggerBtn, 'click', () => {
    st.open = !st.open; if (!st.open) st.repId = null; render();
    if (announce) announce.textContent = st.open ? ('Closed won breakdown opened: ' + drillData.rep_count + ' reps totaling ' + drillData.total_exact) : 'Closed won breakdown closed.';
  });

  const handleEscape = () => {
    if (st.repId) { const p = st.repId; st.repId = null; render(); safeFocus(panelHost.querySelector('[data-rep="' + p + '"]')); return true; }
    if (st.open) { st.open = false; render(); safeFocus(triggerBtn); return true; }
    return false;
  };
  const reset = () => { st.open = false; st.repId = null; render(); };
  render();
  return { handleEscape, reset, isOpen: () => st.open };
}

// ---------------------------------------------------------------------------
// 3. Option A: Full-List In-App View ("Open all N as a view")
// ---------------------------------------------------------------------------
export function mountFullListView({ document: doc, host, spec, openLink, onBack, announce }) {
  const el = (t, tx, c, a) => makeEl(doc, t, tx === '' ? undefined : tx, c, a);
  const btn = (tx, c, a) => makeBtn(doc, tx, c, a);
  host.replaceChildren();
  const wrap = el('section', '', 'fo-fullview', { 'aria-label': spec.title || 'Full view' });
  const bar = el('div', '', 'fo-fullview__bar'), crumbs = el('nav', '', 'fo-label fo-crumbs', { 'aria-label': 'View path' });
  const crumbList = spec.crumbs || [];
  renderSlashCrumbs(doc, crumbs, crumbList.map((c, idx) => ({ label: c, role: idx === 0, current: idx === crumbList.length - 1, onClick: idx === 0 && crumbList.length > 1 ? onBack : undefined })));
  const backBtn = btn('← Back to overview', 'fo-btn');
  on(backBtn, 'click', onBack);
  bar.append(crumbs, backBtn);
  wrap.append(bar, el('h2', spec.title || '', 'fo-headline'));
  if (spec.subtitle) wrap.append(el('p', spec.subtitle, 'fo-support'));

  const controls = el('div', '', 'fo-fullview__controls'), search = el('input', '', 'fo-fullview__search', { 'aria-label': 'Filter rows' });
  search.type = 'search'; search.placeholder = 'Filter by name, owner, stage…';
  const matchCount = el('span', '', 'fo-prov');
  controls.append(search, matchCount); wrap.append(controls);

  const tableWrap = el('div', '', 'fo-fullview__table-wrap'), table = el('table', '', 'fo-table'), thead = el('thead'), headTr = el('tr'), tbody = el('tbody');
  let sortCol = null, asc = false;
  const cols = spec.columns || [], ths = [];
  for (const c of cols) {
    const th = el('th', '', c.numeric ? 'n' : '', { 'aria-sort': 'none', scope: 'col' }), sb = btn(c.label);
    on(sb, 'click', () => {
      asc = sortCol === c ? !asc : !c.numeric; sortCol = c;
      for (const h of ths) h.setAttribute('aria-sort', 'none');
      th.setAttribute('aria-sort', asc ? 'ascending' : 'descending'); populate();
    });
    ths.push(th); th.append(sb); headTr.append(th);
  }
  thead.append(headTr); table.append(thead, tbody); tableWrap.append(table); wrap.append(tableWrap);

  const rawRows = [...(spec.rows || [])];
  function populate() {
    const term = search.value.trim().toLowerCase();
    const filtered = term ? rawRows.filter(r => cols.some(c => String(r[c.key] ?? '').toLowerCase().includes(term))) : [...rawRows];
    if (sortCol) {
      const k = sortCol.sortKey || sortCol.key;
      filtered.sort((a, b) => {
        const av = a[k], bv = b[k];
        return (av === bv ? 0 : av == null ? 1 : bv == null ? -1 : (av < bv ? -1 : 1) * (asc ? 1 : -1));
      });
    }
    tbody.replaceChildren();
    for (const r of filtered) {
      const tr = el('tr');
      for (const c of cols) {
        const td = el('td', '', c.numeric ? 'n' : ''), text = String(r[c.key] ?? '—');
        const a = c.isLink && r.url ? extLink(doc, text, r.url, openLink) : null;
        if (a) td.append(a); else td.textContent = text;
        tr.append(td);
      }
      tbody.append(tr);
    }
    if (!term && spec.totalLabel) {
      const totalTr = el('tr', '', 'fo-total');
      for (let i = 0; i < cols.length; i++) totalTr.append(el('td', i === 0 ? spec.totalLabel : i === cols.length - 1 ? (spec.totalValue || '') : '', i === cols.length - 1 ? 'n' : ''));
      tbody.append(totalTr);
    }
    matchCount.textContent = filtered.length + ' of ' + rawRows.length + ' shown';
  }

  on(search, 'input', populate);
  populate();
  if (spec.excludedNote) wrap.append(el('p', spec.excludedNote, 'fo-prov'));
  host.append(wrap);
  safeFocus(backBtn, { preventScroll: true });
  if (announce) announce.textContent = 'Opened full view: ' + (spec.title || '') + '.';
}
