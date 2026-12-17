// Unified Source Deals / Evidence drawer supporting inline records & paginated get_package_deals.
import { currencySymbol } from './currency.js';
import { btn, el, on, safeFocus, ap, isArr, pd, rc, sa } from './dom.js';
import { errDetail, safeHubSpotUrl } from './format.js';

const PAGE_SIZE = 50;
const MAX_DEAL_IDS = 5000;

function initDealsDrawer(doc, detail, opts) {
  const {
    ariaLabel, headingText = 'Source deals', eyebrow, selectedPairs, openLink, announce, onClose,
    mountAfter, scrollTo, reveal,
  } = opts;

  const h = (t, txt, c, a) => el(doc, t, txt, c, a);
  const div = (c, a) => h('div', '', c, a);
  const pEl = (t, c, a) => h('p', t, c, a);

  rc(detail);
  sa(detail, 'aria-label', ariaLabel || headingText);

  const heading = h('h3', headingText);
  heading.tabIndex = -1;
  const close = btn(doc, 'Close sources', 'text-button', { 'aria-keyshortcuts': 'Escape' });
  on(close, 'click', () => onClose?.());
  const top = div('evidence-header'), dismiss = div('evidence-dismiss');
  ap(dismiss, close, h('kbd', 'Esc'));
  ap(top, heading, dismiss); ap(detail, top);

  if (eyebrow) ap(detail, pEl(eyebrow, 'eyebrow'));
  if (selectedPairs?.length) {
    const values = h('dl', '', 'selected-values');
    for (const [k, v] of selectedPairs) ap(values, h('dt', k), h('dd', v));
    ap(detail, values);
  }

  const mountAndFocus = (msg) => {
    if (mountAfter && detail.parentElement !== mountAfter) ap(mountAfter, detail);
    detail.hidden = false;
    safeFocus(heading, { preventScroll: true });
    scrollTo?.(detail, 'nearest');
    reveal?.(detail);
    if (announce && msg) announce.textContent = msg;
  };

  const makeSearch = () => {
    const searchLabel = h('label', '', 'source-search');
    const search = h('input', '', '', { type: 'search', placeholder: 'Deal, owner, stage or close date', 'aria-label': 'Find a source deal' });
    ap(searchLabel, h('span', 'Find a source deal'), search);
    return { searchLabel, search };
  };

  const makeSearchTable = (headers) => {
    const wrapper = div('table-scroll'), table = h('table'), thead = h('thead'), tr = h('tr'), tbody = h('tbody');
    for (const lbl of headers) ap(tr, h('th', lbl, '', { scope: 'col' }));
    ap(thead, tr); ap(table, thead, tbody); ap(wrapper, table);
    return { wrapper, tbody, empty: pEl('No source deals match this search.', 'search-empty'), showAll: btn(doc, '', 'show-all') };
  };

  const appendDealRows = (tbody, rows, firstUrlFn, cellsFn) => {
    rc(tbody);
    for (const r of rows) {
      const tr = h('tr'), vals = cellsFn(r), url = firstUrlFn(r), td0 = h('td');
      if (url) {
        const a = h('a', vals[0], 'deal-link', { href: url, target: '_blank', rel: 'noopener noreferrer' });
        if (typeof openLink === 'function') on(a, 'click', e => { pd(e); openLink(url); });
        ap(td0, a);
      } else td0.textContent = vals[0];
      ap(tr, td0);
      for (let i = 1; i < vals.length; i++) ap(tr, h('td', vals[i]));
      ap(tbody, tr);
    }
  };

  return { h, div, pEl, heading, mountAndFocus, makeSearch, makeSearchTable, appendDealRows };
}

// Mode A: Dashboard card evidence groups (records or record_ids + recordsMap)
export function openEvidenceDealsDrawer(doc, detail, opts) {
  const { view, eyebrow, groups, recordsMap, announce } = opts;
  const { pEl, mountAndFocus, makeSearch, makeSearchTable, appendDealRows } = initDealsDrawer(doc, detail, opts);
  const { searchLabel, search } = makeSearch();
  ap(detail, searchLabel);

  const groupPopulators = [];
  for (const group of groups || []) {
    ap(detail, pEl(group.title, 'evidence-title'));
    const sourceRecords = group.record_ids ? group.record_ids.map(id => recordsMap[id]) : group.records;
    if (!sourceRecords.length) { ap(detail, pEl('No contributing deals in this cohort.', 'muted')); continue; }
    const isMovement = group.columns === 'movement';
    const baseCols = ['Deal', 'Amount', 'Stage', 'Close date (CT)', 'Owner'];
    const baseKeys = ['name', 'amount', 'stage', 'closed', 'owner'];
    const colLabels = isMovement ? ['Deal', 'Impact', ...baseCols.slice(1)] : baseCols;
    const colKeys = isMovement ? ['name', 'impact', ...baseKeys.slice(1)] : baseKeys;
    const { wrapper, tbody, empty, showAll } = makeSearchTable(colLabels);
    const records = sourceRecords.map(rec => {
      const fields = colKeys.map(k => String(rec[k] ?? '—'));
      return { fields, url: safeHubSpotUrl(rec.url), text: fields.join(' ').toLowerCase() };
    });
    const state = { expanded: false };
    const populate = () => {
      const term = search.value.trim().toLowerCase();
      const matching = records.filter(r => r.text.includes(term));
      appendDealRows(tbody, state.expanded ? matching : matching.slice(0, PAGE_SIZE), r => r.url, r => r.fields);
      empty.hidden = matching.length !== 0;
      showAll.hidden = state.expanded || matching.length <= PAGE_SIZE;
      showAll.textContent = 'Show all ' + matching.length + ' deals';
    };
    on(showAll, 'click', () => {
      state.expanded = true; populate(); wrapper.tabIndex = -1; safeFocus(wrapper, { preventScroll: true });
      if (announce) announce.textContent = 'All matching source deals shown.';
    });
    groupPopulators.push(() => { state.expanded = false; populate(); });
    ap(detail, wrapper, empty, showAll);
    populate();
  }

  let scheduled = false;
  on(search, 'input', () => {
    if (scheduled) return;
    scheduled = true;
    const update = () => {
      scheduled = false;
      if (detail.hidden || !search.isConnected) return;
      for (const p of groupPopulators) p();
      if (announce) announce.textContent = 'Source deals filtered across all records.';
    };
    if (view?.requestAnimationFrame) view.requestAnimationFrame(update); else update();
  });
  mountAndFocus('Source deals for ' + eyebrow + '. Showing up to 50 matching deals per cohort.');
}

// Mode B: Package v2 Source Deals (inline deals_by_id OR lazy paginated get_package_deals)
export function openPackageDealsDrawer(doc, detail, opts) {
  const { headingText = 'Source deals', hubspotIds, dealsById, dealsTruncated = false, fetchDealsPage, announce } = opts;
  const { h, div, pEl, heading, mountAndFocus, makeSearch, makeSearchTable, appendDealRows } = initDealsDrawer(doc, detail, opts);
  let activeReq = 0;
  const cleanIds = [], seen = new Set(), rawList = isArr(hubspotIds) ? hubspotIds : [], limit = Math.min(rawList.length, MAX_DEAL_IDS);
  for (let i = 0; i < limit; i++) {
    const rawId = rawList[i];
    if (typeof rawId !== 'string' && typeof rawId !== 'number') continue;
    const id = String(rawId).trim();
    if (id && !seen.has(id)) { seen.add(id); cleanIds.push(id); }
  }

  const map = dealsById || {}, hasAllInline = cleanIds.length > 0 && cleanIds.every(id => Object.hasOwn(map, id) && map[id] && typeof map[id] === 'object');
  const shouldFetchPaged = typeof fetchDealsPage === 'function' && cleanIds.length > 0 && (dealsTruncated || !hasAllInline);
  const strOr = (v, fb) => typeof v === 'string' && v ? v : fb;

  const fmtAmt = (n) => {
    const s = currencySymbol(), r = Math.round(n);
    return r < 0 ? '-' + s + Math.abs(r).toLocaleString('en-US') : s + r.toLocaleString('en-US');
  };
  const formatDeal = (id, deal) => ({
    hubspot_id: id,
    name: strOr(deal.name, id),
    amount_display: strOr(deal.amount_display, typeof deal.amount === 'number' && Number.isFinite(deal.amount) ? fmtAmt(deal.amount) : '—'),
    stage: strOr(deal.stage, '—'),
    close_date: strOr(deal.close_date, '—'),
    owner: strOr(deal.owner, 'Unassigned'),
    url: safeHubSpotUrl(deal.url),
  });

  const renderDealsTable = (deals, { serverPagination } = {}) => {
    const { searchLabel, search } = makeSearch();
    const { wrapper, tbody, empty, showAll: showAllBtn } = makeSearchTable(['Deal', 'Amount', 'Stage', 'Close date', 'Owner']);
    const indexed = deals.map(d => ({ d, s: (d.name + ' ' + d.amount_display + ' ' + d.stage + ' ' + d.close_date + ' ' + d.owner).toLowerCase() }));
    const state = { expanded: Boolean(serverPagination) };
    const populate = () => {
      const term = search.value.trim().toLowerCase();
      const matching = term ? indexed.filter(x => x.s.includes(term)) : indexed;
      appendDealRows(tbody, state.expanded ? matching : matching.slice(0, PAGE_SIZE), x => x.d.url, x => [x.d.name, x.d.amount_display, x.d.stage, x.d.close_date, x.d.owner]);
      empty.hidden = matching.length !== 0;
      showAllBtn.hidden = Boolean(serverPagination) || state.expanded || matching.length <= PAGE_SIZE;
      if (!serverPagination) showAllBtn.textContent = 'Show all ' + matching.length + ' deals';
    };
    on(showAllBtn, 'click', () => { state.expanded = true; populate(); if (announce) announce.textContent = 'All matching source deals shown.'; });
    on(search, 'input', () => { if (!serverPagination) state.expanded = false; populate(); });
    populate();
    return { searchLabel, wrapper, empty, showAllBtn };
  };

  if (!shouldFetchPaged) {
    const validDeals = [];
    for (const id of cleanIds) if (Object.hasOwn(map, id) && map[id] && typeof map[id] === 'object') validDeals.push(formatDeal(id, map[id]));
    heading.textContent = headingText + ' (' + validDeals.length + ')';
    if (!validDeals.length) { ap(detail, pEl('No matching governed source deals found.', 'muted')); return void mountAndFocus(); }
    const { searchLabel, wrapper, empty, showAllBtn } = renderDealsTable(validDeals);
    ap(detail, searchLabel, wrapper, empty, showAllBtn);
    return void mountAndFocus('Showing up to ' + PAGE_SIZE + ' matching source deals.');
  }

  // Server-paginated mode via get_package_deals
  const bodyHost = div('deals-page-host');
  ap(detail, bodyHost);
  mountAndFocus('Loading source deals…');

  const loadPage = async (pageNum) => {
    const reqId = ++activeReq;
    rc(bodyHost, pEl('Loading source deals…', 'muted', { role: 'status' }));
    try {
      const res = await fetchDealsPage(cleanIds, pageNum);
      if (reqId !== activeReq || detail.hidden || !detail.isConnected) return;
      const dealsRaw = isArr(res?.deals) ? res.deals : [];
      const curPage = typeof res?.page === 'number' && res.page >= 1 ? res.page : pageNum;
      const pageSize = typeof res?.page_size === 'number' && res.page_size >= 1 ? res.page_size : PAGE_SIZE;
      const total = typeof res?.total === 'number' && res.total >= 0 ? res.total : dealsRaw.length;
      const hasMore = Boolean(res?.has_more), totalPages = Math.max(1, Math.ceil(total / pageSize));

      heading.textContent = headingText + ' (' + total + ')';
      rc(bodyHost);
      if (!dealsRaw.length && total === 0) return void ap(bodyHost, pEl('No matching governed source deals found.', 'muted'));
      const formatted = dealsRaw.map((d, idx) => formatDeal(String(d?.hubspot_id || idx), d || {}));
      const { searchLabel, wrapper, empty } = renderDealsTable(formatted, { serverPagination: true });
      const pager = div('deals-pagination'), prevBtn = btn(doc, 'Prev', 'deals-page-btn'), nextBtn = btn(doc, 'Next', 'deals-page-btn');
      prevBtn.disabled = curPage <= 1; nextBtn.disabled = !hasMore;
      on(prevBtn, 'click', () => { void loadPage(curPage - 1); });
      on(nextBtn, 'click', () => { void loadPage(curPage + 1); });
      ap(pager, prevBtn, h('span', `Page ${curPage} of ${totalPages}`, 'deals-page-info'), nextBtn);

      ap(bodyHost, searchLabel, wrapper, empty, pager);
      if (announce) announce.textContent = `Showing page ${curPage} of ${totalPages} (${total} source deals).`;
    } catch (err) {
      if (reqId !== activeReq || detail.hidden || !detail.isConnected) return;
      rc(bodyHost, pEl(errDetail(err, 'Could not load source deals.'), 'drawer-error', { role: 'alert' }));
    }
  };
  void loadPage(1);
}

export function openDealsDrawer(doc, detail, opts) {
  return isArr(opts?.groups)
    ? openEvidenceDealsDrawer(doc, detail, opts)
    : openPackageDealsDrawer(doc, detail, opts);
}
