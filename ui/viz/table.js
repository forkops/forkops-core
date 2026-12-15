// Table primitive: auto-inferred columns, search, aria-sort, summary_row, pagination, CSV export,
// semantic delta coloring, inline sparkline cells, optional row-click cross_filter,
// and strict safeHubSpotUrl enforcement on deal_link (stripping javascript: URLs to plain text).

import {
  C,
  applyNumberFormat,
  el,
  extractDealIds,
  formatMeasure,
  safeHubSpotUrl,
  svgEl,
} from './dom.js';
import { prepChart } from './controls.js';
import { escapeCsvCell, inferFormat, isUnavailable, toFinite } from './format.js';

const NUM_FMTS = new Set('money signedMoney compactMoney compactSignedMoney compactNumber pct pts multiple days integer count number'.split(' '));
const DELTA_FMTS = new Set('signedMoney compactSignedMoney pts'.split(' '));

function deltaToneSuffix(fmt, raw) {
  if (!DELTA_FMTS.has(fmt)) return '';
  const n = toFinite(raw);
  if (n === null || n === 0) return '';
  return n > 0 ? ' fv-tone-good' : ' fv-tone-bad';
}

function renderCellSparkline(doc, raw) {
  if (!Array.isArray(raw)) return null;
  const nums = raw.map(toFinite).filter(n => n !== null);
  if (nums.length < 2) return null;
  const min = Math.min(...nums), span = Math.max(...nums) - min;
  const pts = nums.map((v, i) => [Math.round((i / (nums.length - 1)) * 66) + 3, span === 0 ? 9 : Math.round(15 - ((v - min) / span) * 12)]);
  const stroke = nums.at(-1) > nums[0] ? C.good : nums.at(-1) < nums[0] ? C.bad : C.ink;
  const svg = svgEl(doc, 'svg', { class: 'fv-spark', viewBox: '0 0 72 18', width: 72, height: 18, 'aria-hidden': 'true' });
  svg.appendChild(svgEl(doc, 'polyline', { fill: 'none', stroke, 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', points: pts.map(p => p.join(',')).join(' ') }));
  const last = pts.at(-1);
  svg.appendChild(svgEl(doc, 'circle', { cx: last[0], cy: last[1], r: 1.8, fill: stroke }));
  return { svg, first: nums[0], last: nums.at(-1) };
}

export function table(containerEl, specOrBlock, ctxOrRows) {
  let searchQuery = '';
  let sortField = null;
  let sortDir = 'asc';
  let sortInit = false;
  let page = 0;

  const render = () => {
    const { doc, block, ctx, ds, rows: rows0 } = prepChart(containerEl, specOrBlock, ctxOrRows);
    const skipCols = block._omitLineageCols ? new Set(['deal_ids', 'lineage', block.deal_ids_col, block.deal_id_col].filter(Boolean)) : null;

    const cols = Array.isArray(block.columns) && block.columns.length > 0
      ? block.columns
      : ds.columns.filter((c) => !skipCols || !skipCols.has(c.name)).map((c) => ({
          field: c.name,
          label: c.name.replace(/_/g, ' '),
          format: inferFormat(c.name, c.type),
          align: /int|num|double|real|float/i.test(c.type) ? 'right' : 'left',
        }));

    const colFmt = (c) => {
      const raw = c.format || inferFormat(c.field, ds.colMap.get(c.field));
      return NUM_FMTS.has(raw) ? applyNumberFormat(raw, block.number_format) : raw;
    };

    if (!sortInit && block.sort && block.sort !== 'none') {
      sortInit = true;
      const s = block.sort;
      if (typeof s === 'object' && s.field) { sortField = s.field; sortDir = s.dir === 'desc' ? 'desc' : 'asc'; }
      else if (typeof s === 'string') {
        const byV = s.startsWith('value_');
        if (byV || s.startsWith('label_')) {
          const pref = byV ? block._val : block._cat;
          const c = (pref && cols.find(x => x.field === pref)) || cols.find(x => NUM_FMTS.has(colFmt(x)) === byV) || (!byV && cols[0]);
          if (c) { sortField = c.field; sortDir = s.endsWith('_desc') ? 'desc' : 'asc'; }
        }
      }
    }

    if (cols.length === 0 && rows0.length === 0) {
      containerEl.appendChild(el(doc, 'div', { className: 'fv-empty', text: 'No rows available.' }));
      return;
    }

    let filtered = rows0;
    if (searchQuery.trim()) {
      const q = searchQuery.trim().toLowerCase();
      filtered = rows0.filter((r) =>
        cols.some((c) => String(r?.[c.field] ?? '').toLowerCase().includes(q))
      );
    }

    if (sortField) {
      const mult = sortDir === 'asc' ? 1 : -1;
      const isSpark = cols.find(c => c.field === sortField)?.format === 'sparkline';
      const numVal = v => isSpark ? (Array.isArray(v) ? ([...v].reverse().map(toFinite).find(n => n !== null) ?? null) : null) : toFinite(v);
      filtered = [...filtered].sort((a, b) => {
        const av = a?.[sortField], bv = b?.[sortField], an = numVal(av), bn = numVal(bv);
        if (an !== null && bn !== null) return (an - bn) * mult;
        return av == null && bv == null ? 0 : av == null ? 1 : bv == null ? -1 : String(av).localeCompare(String(bv)) * mult;
      });
    }

    const pageSize = Number.isFinite(block.page_size) && block.page_size > 0 ? block.page_size : 50;
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (page >= totalPages) page = totalPages - 1;
    const visible = filtered.slice(page * pageSize, (page + 1) * pageSize);

    const bar = el(doc, 'div', 'fv-table-bar');
    if (block.search !== false) {
      const input = el(doc, 'input', { className: 'fv-search', attrs: { type: 'search', placeholder: 'Filter rows\u2026', 'aria-label': 'Filter table rows', value: searchQuery } });
      input.value = searchQuery;
      input.addEventListener('input', () => {
        searchQuery = input.value; page = 0; render();
        const ni = containerEl.querySelector('input[type="search"]');
        if (ni) { ni.focus(); try { ni.setSelectionRange(searchQuery.length, searchQuery.length); } catch {} }
      });
      bar.appendChild(input);
    }

    const csvBtn = el(doc, 'button', {
      className: 'fv-btn', text: 'Copy CSV',
      on: {
        click: () => {
          const csv = [cols.map(c => escapeCsvCell(c.label || c.field)).join(','), ...filtered.map(r => cols.map(c => { const v = r?.[c.field]; return escapeCsvCell(Array.isArray(v) ? v.join(';') : v); }).join(','))].join('\n');
          try { doc.defaultView?.navigator?.clipboard?.writeText?.(csv); } catch {}
          csvBtn.textContent = 'Copied';
        },
      },
    });
    bar.appendChild(csvBtn);
    containerEl.appendChild(bar);

    const barMax = new Map();
    for (const c of cols) if (c.format === 'bar') {
      const nums = rows0.map(r => toFinite(r?.[c.field])).filter(n => n !== null);
      barMax.set(c.field, nums.length ? Math.max(...nums.map(Math.abs), 1) : 1);
    }

    const wrap = el(doc, 'div', 'fv-table-wrap'), tbl = el(doc, 'table', 'fv-table'), thead = el(doc, 'thead'), htr = el(doc, 'tr');
    for (const c of cols) {
      const isS = sortField === c.field, fmt = colFmt(c);
      htr.appendChild(el(doc, 'th', {
        className: (c.align === 'right' || (!c.align && NUM_FMTS.has(fmt))) ? 'fv-num' : undefined,
        attrs: isS ? { 'aria-sort': sortDir === 'asc' ? 'ascending' : 'descending' } : undefined,
      }, el(doc, 'button', {
        text: `${c.label || c.field}${isS ? (sortDir === 'asc' ? ' \u25b2' : ' \u25bc') : ''}`,
        on: { click: () => { if (sortField === c.field) sortDir = sortDir === 'asc' ? 'desc' : 'asc'; else { sortField = c.field; sortDir = 'asc'; } page = 0; render(); } },
      })));
    }
    thead.appendChild(htr); tbl.appendChild(thead);

    const tbody = el(doc, 'tbody');
    const dealsMap = ctx.dealsById ?? ctx.deals_by_id;
    const cfField = block.cross_filter?.field || null, canRowCf = Boolean(cfField && typeof ctx.onCrossFilterChange === 'function');
    const canRowDrill = !canRowCf && block.drilldown !== false && typeof ctx.onOpenDeals === 'function';
    const numCls = (c, f) => (c.align === 'right' || NUM_FMTS.has(f)) ? 'fv-num' : undefined;
    const DASH = '\u2014', emp = v => v == null || v === '';
    const txt = v => emp(v) ? DASH : isUnavailable(v) ? 'Unavailable' : String(v);
    const cell = (v, f) => emp(v) ? DASH : formatMeasure(v, f);
    for (const row of visible) {
      const hasRowCf = Boolean(canRowCf && row && Object.hasOwn(row, cfField) && row[cfField] != null);
      const cfVal = hasRowCf ? row[cfField] : null;
      const isCfActive = Boolean(hasRowCf && ctx.crossFilter?.field === cfField && String(ctx.crossFilter.value) === String(cfVal));
      const rowIds = !hasRowCf && canRowDrill ? extractDealIds(row, block, ds) : [];
      const rowAct = hasRowCf
        ? () => ctx.onCrossFilterChange({ field: cfField, value: cfVal, blockId: block.id })
        : (rowIds.length ? () => ctx.onOpenDeals(rowIds, row?.dealname || row?.name || block.title || 'Source Deals') : null);
      const tr = el(doc, 'tr', rowAct ? {
        className: 'fv-row-clickable' + (isCfActive ? ' is-cf-active' : ''),
        attrs: hasRowCf ? { tabindex: '0', 'data-cf-value': String(cfVal), 'aria-selected': String(isCfActive) } : { tabindex: '0', role: 'button' },
        on: { click: e => { if (!e?.target?.closest?.('a,button,input,select')) rowAct(); }, keydown: e => { if ((e.key === 'Enter' || e.key === ' ') && e.target === tr) { e.preventDefault(); rowAct(); } } },
      } : undefined);
      for (const c of cols) {
        const fmt = colFmt(c), raw = row?.[c.field];
        const baseCls = fmt === 'sparkline' ? 'fv-spark-cell' : (numCls(c, fmt) || (fmt !== 'bar' && fmt !== 'badge' ? 'fv-cell-trunc' : undefined));
        const tone = deltaToneSuffix(fmt, raw);
        const td = el(doc, 'td', { className: baseCls ? baseCls + tone : (tone ? tone.trim() : undefined) });

        if (fmt === 'deal_link') {
          const dealIds = extractDealIds(row, block, ds), fid = String(row?.deal_id ?? '').trim();
          if (!dealIds.length && fid) dealIds.push(fid);
          const rawUrl = (dealIds.length === 1 ? dealsMap?.[dealIds[0]]?.url : null) ?? row?.url, safeUrl = safeHubSpotUrl(rawUrl), text = txt(raw);
          if (safeUrl || (!rawUrl && dealIds.length && ctx.onOpenDeals)) {
            td.appendChild(el(doc, safeUrl ? 'a' : 'button', {
              className: 'deal-link', text, attrs: safeUrl ? { href: safeUrl, target: '_blank', rel: 'noopener noreferrer' } : undefined,
              on: { click: e => (safeUrl ? ctx.onOpenLink && (e.preventDefault(), ctx.onOpenLink(safeUrl)) : ctx.onOpenDeals(dealIds, text)) },
            }));
          } else td.textContent = text;
        } else if (fmt === 'badge') emp(raw) ? (td.textContent = DASH) : td.appendChild(el(doc, 'span', { className: 'fv-badge', text: txt(raw) }));
        else if (fmt === 'sparkline') {
          const sp = renderCellSparkline(doc, raw);
          if (sp) { td.setAttribute('aria-label', 'Trend ' + sp.first + ' to ' + sp.last); td.appendChild(sp.svg); }
          else { td.className = ''; td.textContent = 'Unavailable'; }
        } else if (fmt === 'bar') {
          const n = toFinite(raw), pct = n !== null ? Math.min(100, Math.max(0, (Math.abs(n) / (barMax.get(c.field) || 1)) * 100)) : 0;
          const fill = el(doc, 'div', 'fv-bar-fill');
          fill.style.width = pct.toFixed(1) + '%';
          td.appendChild(el(doc, 'div', 'fv-bar-cell', el(doc, 'div', 'fv-bar-track', fill), el(doc, 'span', { className: 'fv-num', text: cell(raw, 'number') })));
        } else td.textContent = cell(raw, fmt);
        if (baseCls === 'fv-cell-trunc' && td.textContent) td.setAttribute('data-full-text', td.textContent);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }

    if (block.summary_row && typeof block.summary_row === 'object' && !Array.isArray(block.summary_row)) {
      const str = el(doc, 'tr', 'fv-summary-row');
      for (const c of cols) {
        const fmt = colFmt(c), val = block.summary_row[c.field];
        const fullCls = ((numCls(c, fmt) || '') + (val !== undefined ? deltaToneSuffix(fmt, val) : '')).trim();
        str.appendChild(el(doc, 'td', { className: fullCls || undefined, text: val !== undefined ? formatMeasure(val, fmt) : '' }));
      }
      tbody.appendChild(str);
    }

    tbl.appendChild(tbody); wrap.appendChild(tbl); containerEl.appendChild(wrap);
    if (!filtered.length) containerEl.appendChild(el(doc, 'div', { className: 'fv-empty', text: 'No matching rows.' }));
    if (totalPages > 1) {
      const pBtn = (text, dis, d) => el(doc, 'button', { className: 'fv-btn', text, attrs: dis ? { disabled: '' } : undefined, on: { click: () => { if (!dis) { page += d; render(); } } } });
      containerEl.appendChild(el(doc, 'div', 'fv-pager',
        el(doc, 'span', { text: `Page ${page + 1} of ${totalPages} (${filtered.length} rows)` }),
        el(doc, 'div', 'fv-actions', pBtn('Prev', page === 0, -1), pBtn('Next', page >= totalPages - 1, 1)),
      ));
    }
  };

  render();
}
