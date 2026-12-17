// Immutable, SHA-256-pinned bootstrap executed inside the nested sandboxed srcdoc iframe.
// Runs before any custom view HTML or JS is mounted and exposes a frozen window.forkops helper.
import {
  compactMoney,
  currencySymbol,
  formatDate,
  formatTick,
  formatValue,
  inferFormat,
  isUnavailable,
  setDefaultCurrency,
  toFinite,
} from './viz/format.js';
import {
  applyCrossFilter,
  applyLocalControls,
  area,
  bar,
  callout,
  combo,
  distribution,
  dumbbell,
  extractDealIds,
  funnel,
  geoMap,
  heatmap,
  kpiStrip,
  line,
  normalizeDataset,
  renderBlock,
  resolveControlRef,
  scatter,
  table,
  waterfall,
} from './viz/index.js';

const isArr = Array.isArray;

(() => {
  const parentWin = window.parent;
  let frameId = null;
  const postToParent = (payload) => {
    try {
      parentWin.postMessage(frameId ? { ...payload, frameId } : payload, '*');
    } catch {
      // Ignore messaging failures during iframe teardown.
    }
  };

  const NS = 'http://www.w3.org/2000/svg';
  const oF = Object.freeze;
  const setOf = s => new Set(s.split(' '));
  const rawCreateElementNS = typeof document.createElementNS === 'function' ? document.createElementNS.bind(document) : null;
  const SAFE_CUSTOM_SVG_TAGS = setOf('svg g rect circle ellipse line polyline polygon path text tspan title defs clipPath linearGradient stop');
  const SAFE_CUSTOM_SVG_TAGS_LC = new Set([...SAFE_CUSTOM_SVG_TAGS].map(t => t.toLowerCase()));
  const BLOCKED_SVG_ATTRS = setOf('href xlink:href src srcdoc action formaction xmlns');
  const UNSAFE_SVG_VAL_RE = /javascript\s*:|https?:|\/\/[a-z0-9.-]+|expression\s*\(|url\(\s*['"]?\s*(?!#)/i;

  function createSafeSvg(tag, attrs, ...children) {
    const t = String(tag ?? '').trim();
    if (!SAFE_CUSTOM_SVG_TAGS.has(t)) throw new Error(`Disallowed SVG tag: ${t}`);
    const node = rawCreateElementNS ? rawCreateElementNS(NS, t) : document.createElementNS(NS, t);
    if (attrs && typeof attrs === 'object') {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null) continue;
        const kl = String(k).trim().toLowerCase(), vs = String(v);
        if (!kl || kl.startsWith('on') || BLOCKED_SVG_ATTRS.has(kl) || UNSAFE_SVG_VAL_RE.test(vs)) throw new Error(`Disallowed SVG attribute: ${k}`);
        node.setAttribute(k, vs);
      }
    }
    const appendKids = list => {
      for (const c of list) {
        if (c == null || c === false) continue;
        if (isArr(c)) { appendKids(c); continue; }
        if (typeof c === 'string' || typeof c === 'number') node.append(document.createTextNode(String(c)));
        else if (c && typeof c === 'object' && c.nodeType === 1 && SAFE_CUSTOM_SVG_TAGS_LC.has(String(c.tagName || '').toLowerCase())) node.append(c);
        else throw new Error('Disallowed SVG child node');
      }
    };
    appendKids(children);
    return node;
  }
  const TAGS = setOf('rect circle line text polyline path');
  const ATTRS = setOf('x y x1 x2 y1 y2 width height rx cx cy r font-size stroke-width');
  const COLORS = setOf('#18231d #68716c #cbd1cd #e8ece8 #587a28 #b44a3a white #0c0e12 #5c5f66 #888b91 #e7e5df #d6d3cb #f6f5f1 #007240 #ba8200 #be260b #107c10 #a86a00 #5a3fd6 none var(--ink) var(--muted) var(--ghost) var(--grid) var(--line) var(--surface) var(--good) var(--moderate) var(--bad) url(#fo-hatch)');
  const SVG_CLASSES = setOf('t-ink t-surface t-sans t-good t-bad grid base ref s goal s-compare s-compare2 dot bar bar-ink bar-partial hatch-line zero-tick annot heat-0 heat-1 heat-2 heat-3 heat-4 heat-5 heat-na');
  const POINTS_RE = /^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)*$/;
  const PATH_D_RE = /^[MLHVZmlhvzAa0-9.,\s-]+$/;
  const HEX_RE = /^#[0-9a-fA-F]{6}$/;
  const DEFAULT_COLORS = oF({
    ink: '#0c0e12', muted: '#5c5f66', ghost: '#888b91', grid: '#e7e5df',
    line: '#d6d3cb', surface: '#f6f5f1', accent: '#0c0e12', adverse: '#be260b',
  });
  const DEFAULT_HEX_TO_TOKEN = oF({
    '#18231d': 'ink', '#68716c': 'muted', '#cbd1cd': 'ghost', '#e8ece8': 'grid',
    '#587a28': 'accent', '#b44a3a': 'adverse', white: 'white',
  });
  const DASH = new Set(['1 3', '2 3', '3 3', '4 3', '5 4']);
  const ANCHORS = setOf('start middle end');
  const INTERACTIONS = setOf('row scrub column');

  function freezeTheme(raw) {
    const rc = raw?.colors && typeof raw.colors === 'object' ? raw.colors : {}, colors = {}, cssVars = {};
    for (const k of Object.keys(DEFAULT_COLORS)) {
      const c = rc[k], v = typeof c === 'string' && HEX_RE.test(c) ? c.toLowerCase() : DEFAULT_COLORS[k];
      colors[k] = v; cssVars['--' + k] = v;
    }
    const sOr = (k, fb = null) => (typeof raw?.[k] === 'string' ? raw[k] : fb);
    return oF({ preset: sOr('preset', 'forkops'), colors: oF(colors), css_vars: oF(cssVars), brand_name: sOr('brand_name'), subtitle: sOr('subtitle'), logo_data_uri: sOr('logo_data_uri') });
  }

  let currentTheme = freezeTheme(null);
  function applyInnerTheme(raw) {
    currentTheme = freezeTheme(raw);
    const st = document.documentElement?.style;
    if (st?.setProperty) {
      for (const [k, v] of Object.entries(currentTheme.css_vars)) st.setProperty(k, v);
      st.setProperty('--border', currentTheme.colors.ghost);
    }
  }
  const remapColor = v => { const t = DEFAULT_HEX_TO_TOKEN[v]; return (!t || t === 'white') ? v : (currentTheme.colors[t] || v); };
  const postError = err => postToParent({ type: 'forkops:runtime_error', message: String((err && typeof err === 'object' && 'message' in err ? err.message : err) || 'Custom view runtime error').slice(0, 400) });
  window.addEventListener('error', e => postError(e.error || e.message || 'Custom view runtime error'));
  window.addEventListener('unhandledrejection', e => postError(e.reason || 'Unhandled promise rejection'));

  const MINUS = '−';
  const normalizeZero = n => (Object.is(n, -0) || n === 0 ? 0 : n);
  const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}(?:$|T)/;
  const fv = k => (v, o) => formatValue(v, k, o);
  const fmt = oF({
    money: fv('money'), signedMoney: fv('signedMoney'), compactMoney: (v, o) => compactMoney(v, o),
    compactSignedMoney: fv('compactSignedMoney'), pts: fv('pts'), count: fv('count'), pct: fv('pct'), multiple: fv('multiple'),
    date: v => (v instanceof Date || (typeof v === 'string' && ISO_DATE_RE.test(v.trim()))) ? formatDate(v) : 'Unavailable',
  });

  // Strict SVG geometry allowlist (1:1 parity with dashboard.js; single-read frozen snapshot prevents TOCTOU).
  const MAX_CHARTS = 12, MAX_CHOICES = 32;
  const badChart = (m = 'Invalid starter chart') => { throw new Error(m); };
  const assertText = (v, max = 4000) => (typeof v === 'string' && v.length <= max ? v : badChart());

  function snapshotShape(shape, allowInt = true) {
    if (!shape || typeof shape !== 'object') badChart();
    const kind = shape.kind, rawAttrs = shape.attrs;
    if (!TAGS.has(kind) || !rawAttrs || typeof rawAttrs !== 'object') badChart();
    const clean = Object.create(null);
    for (const [k, v] of Object.entries(rawAttrs)) {
      const t = typeof v === 'string' ? v.trim() : '';
      if (ATTRS.has(k) && Number.isFinite(v) && v >= -1e5 && v <= 1e5) clean[k] = v;
      else if (k === 'opacity' && Number.isFinite(v) && v >= 0 && v <= 1) clean[k] = v;
      else if (((k === 'fill' || k === 'stroke') && COLORS.has(v)) || (k === 'stroke-dasharray' && DASH.has(v)) || (k === 'text-anchor' && ANCHORS.has(v))) clean[k] = v;
      else if (k === 'class' && typeof v === 'string' && t.split(/\s+/).every(c => SVG_CLASSES.has(c))) clean[k] = t;
      else if (k === 'points' && kind === 'polyline' && typeof v === 'string' && v.length <= 16000 && POINTS_RE.test(t)) clean[k] = t;
      else if (k === 'd' && kind === 'path' && typeof v === 'string' && v.length <= 2000 && PATH_D_RE.test(t)) clean[k] = t;
      else if (k === 'font-weight' && (v === 400 || v === 500 || v === '400' || v === '500')) clean[k] = String(v);
      else badChart(`Disallowed starter chart attribute: ${k}`);
    }
    const text = shape.text !== undefined ? assertText(shape.text) : undefined;
    const tooltip = shape.tooltip !== undefined ? assertText(shape.tooltip) : undefined;
    const row = shape.row !== undefined ? assertText(String(shape.row)) : undefined;
    let interaction, highlight;
    if (allowInt && shape.interaction !== undefined) {
      const ri = shape.interaction, rh = shape.highlight, ra = shape.anchor;
      if (!INTERACTIONS.has(ri) || kind !== 'rect' || !tooltip || !isArr(rh) || rh.length > 4) badChart();
      interaction = ri; highlight = oF(rh.map(it => snapshotShape(it, false)));
      if (ra != null) snapshotShape({ kind: 'rect', attrs: ra }, false);
    }
    return oF({ kind, attrs: oF(clean), text, tooltip, row, interaction, highlight });
  }

  function snapshotChart(chart, narrow = false) {
    if (!chart || typeof chart !== 'object') badChart();
    const { width, height, shapes: rawShapes, narrow: rawNarrow } = chart;
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0 || !isArr(rawShapes) || rawShapes.length > 2000) badChart();
    const copy = { width, height, shapes: oF(rawShapes.map(s => snapshotShape(s, true))), narrow: undefined };
    for (const k of ['title', 'note', 'value', 'period', 'comparison', 'empty']) copy[k] = chart[k] != null ? assertText(chart[k]) : undefined;
    if (rawNarrow !== undefined) { if (narrow) badChart(); copy.narrow = snapshotChart(rawNarrow, true); }
    return oF(copy);
  }
  const snapshotCharts = items => (items == null ? oF([]) : (isArr(items) && items.length <= MAX_CHARTS ? oF(items.map(c => snapshotChart(c, false))) : badChart()));

  function collectRowDealIds(card, row) {
    const ids = [], seen = new Set(), rm = card?.records && typeof card.records === 'object' ? card.records : null;
    for (const g of isArr(row?.evidence) ? row.evidence : []) {
      const pushId = id => { const s = String(id || ''); if (s && !seen.has(s)) { seen.add(s); ids.push(s); } };
      if (isArr(g.record_ids)) for (const rid of g.record_ids) { const rec = rm && Object.hasOwn(rm, rid) ? rm[rid] : null; pushId((rec && (rec.hubspot_id || rec.id)) || rid); }
      else if (isArr(g.records)) for (const rec of g.records) pushId(rec && (rec.hubspot_id || rec.id));
    }
    return ids;
  }

  let latestData = null;
  const listeners = new Set();

  function openRecords(entityType, ids, title) {
    const type = typeof entityType === 'string' && entityType.trim() ? entityType.trim().toLowerCase() : 'deal';
    const raw = isArr(ids) ? ids : [];
    const cleanIds = [];
    const seen = new Set();
    for (const id of raw) {
      if (cleanIds.length >= 5000) break;
      if (typeof id === 'string' || typeof id === 'number') {
        const s = String(id).trim();
        if (s && !seen.has(s)) { seen.add(s); cleanIds.push(s); }
      }
    }
    const cleanTitle = typeof title === 'string' ? title.slice(0, 200) : '';
    postToParent({ type: 'forkops:open_deals', entity_type: type, hubspot_ids: cleanIds, title: cleanTitle });
  }

  function openDeals(hubspotIds, title) {
    openRecords('deal', hubspotIds, title);
  }

  function setCrossFilter(field, value) {
    if (field === null || field === undefined || field === '') {
      postToParent({ type: 'forkops:set_cross_filter', field: null, value: null });
      return;
    }
    if (typeof field !== 'string') return;
    const cleanField = field.trim().slice(0, 128);
    if (!cleanField || cleanField === '__proto__' || cleanField === 'constructor' || cleanField === 'prototype') return;
    if (value === null || value === undefined) {
      postToParent({ type: 'forkops:set_cross_filter', field: null, value: null });
      return;
    }
    if (typeof value !== 'string' && typeof value !== 'number' && typeof value !== 'boolean') return;
    if (typeof value === 'number' && !Number.isFinite(value)) return;
    postToParent({
      type: 'forkops:set_cross_filter',
      field: cleanField,
      value: typeof value === 'string' ? value.slice(0, 200) : value,
    });
  }

  const h = (tag, text, cls, attrs) => {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    if (attrs) for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) n.setAttribute(k, String(v));
    return n;
  };
  const svgEl = (tag, attrs) => {
    const n = document.createElementNS(NS, tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    return n;
  };
  const on = (n, ev, fn) => n.addEventListener(ev, fn);
  const onAct = (n, fn) => { on(n, 'click', fn); on(n, 'keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); } }); };
  const alCls = a => (a === 'left' || a === 'right' ? 'fk-align-' + a : '');

  function renderStarterChart(containerEl, metricId) {
    if (!containerEl || typeof containerEl.appendChild !== 'function' || typeof containerEl.replaceChildren !== 'function') {
      throw new Error('renderStarterChart requires a valid DOM container element');
    }
    containerEl.replaceChildren();
    const key = typeof metricId === 'string' ? metricId : '';
    const card = latestData?.starter_cards && Object.hasOwn(latestData.starter_cards, key) ? latestData.starter_cards[key] : null;
    if (!card || typeof card !== 'object') {
      containerEl.append(h('p', 'Starter chart unavailable for this metric.', 'fk-chart-empty'));
      return void scheduleResize();
    }

    const wrap = h('section', '', 'fk-starter-card');
    if (card.title) {
      const head = h('div', '', 'fk-card-head');
      head.append(h('span', assertText(card.title), 'fk-card-label'));
      if (card.period_label) head.append(h('span', assertText(card.period_label), 'fk-card-period'));
      wrap.append(head);
    }
    const headline = card.headline ? h('h3', assertText(card.headline), 'fk-card-headline') : null;
    if (headline) wrap.append(headline);

    const rowsById = new Map();
    for (const row of card.table?.rows || []) if (row && typeof row.id === 'string') rowsById.set(row.id, row);

    const baseCharts = snapshotCharts(card.charts);
    let safeChoices = null;
    if (isArr(card.explorer?.choices)) {
      if (card.explorer.choices.length > MAX_CHOICES) throw new Error('Invalid starter chart explorer choices');
      if (card.explorer.choices.length > 1) {
        safeChoices = card.explorer.choices.map(c => {
          if (!c || typeof c !== 'object') throw new Error('Invalid starter chart choice');
          return Object.freeze({
            id: assertText(c.id),
            label: assertText(c.label),
            headline: c.headline != null ? assertText(c.headline) : null,
            charts: c.charts !== undefined ? snapshotCharts(c.charts) : baseCharts,
          });
        });
      }
    }

    const chartsHost = h('div', '', 'fk-charts');
    const drawCharts = (items) => {
      chartsHost.replaceChildren();
      if (!isArr(items) || !items.length) {
        if (card.empty) chartsHost.append(h('p', assertText(card.empty), 'fk-chart-empty'));
        return;
      }
      for (const chart of items) {
        const figure = h('figure', '', 'fk-figure');
        if (chart.title) {
          const ch = h('div', '', 'fk-chart-head');
          ch.append(h('strong', chart.title));
          if (chart.period) ch.append(h('span', chart.period, 'fk-card-period'));
          figure.append(ch);
        }
        if (chart.empty) {
          figure.append(h('p', chart.empty, 'fk-chart-empty'));
          chartsHost.append(figure);
          continue;
        }
        const tooltip = h('p', '', 'fk-tooltip', { role: 'tooltip' });
        let activeHighlight = null;

        const makeMark = (shape) => {
          const mark = svgEl(shape.kind);
          for (const [attr, val] of Object.entries(shape.attrs)) {
            mark.setAttribute(attr, String((attr === 'fill' || attr === 'stroke') ? remapColor(val) : val));
          }
          if (shape.text !== undefined) mark.textContent = shape.text;
          return mark;
        };

        const drawSvg = (layout, className) => {
          const svg = svgEl('svg', { viewBox: `0 0 ${layout.width} ${layout.height}`, role: 'group', 'aria-label': card.title || key, ...(className ? { class: className } : {}) });
          const interactive = [];
          for (const shape of layout.shapes) {
            const mark = makeMark(shape);
            let highlight = null;
            if (shape.interaction) {
              mark.setAttribute('class', `fk-hit fk-${shape.interaction}-target`);
              highlight = svgEl('g', { class: `fk-highlight fk-${shape.interaction}-highlight`, 'aria-hidden': 'true' });
              for (const item of shape.highlight) highlight.append(makeMark(item));
              if (shape.interaction === 'row' || shape.interaction === 'column') svg.prepend(highlight);
              else svg.append(highlight);
            }
            if (shape.tooltip) {
              mark.setAttribute('tabindex', '0');
              mark.setAttribute('aria-label', shape.tooltip);
              const show = () => {
                activeHighlight?.classList.remove('is-active');
                tooltip.textContent = shape.tooltip;
                tooltip.classList.add('is-visible');
                if (highlight) { highlight.classList.add('is-active'); activeHighlight = highlight; }
              };
              const hide = () => { tooltip.classList.remove('is-visible'); highlight?.classList.remove('is-active'); };
              on(mark, 'mouseenter', show); on(mark, 'focus', show);
              on(mark, 'mouseleave', hide); on(mark, 'blur', hide);
              if (shape.row !== undefined && rowsById.has(shape.row)) {
                const row = rowsById.get(shape.row);
                const triggerDeals = () => openDeals(collectRowDealIds(card, row), card.title ? `${card.title} · ${shape.tooltip.split('\n')[0]}` : shape.tooltip.split('\n')[0]);
                mark.setAttribute('role', 'button');
                on(mark, 'click', triggerDeals);
                on(mark, 'keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); triggerDeals(); } });
              }
            }
            if (shape.interaction) interactive.push(mark); else svg.append(mark);
          }
          svg.append(...interactive);
          figure.append(svg);
        };

        drawSvg(chart, chart.narrow ? 'fk-chart-wide' : '');
        if (chart.narrow) drawSvg(chart.narrow, 'fk-chart-narrow');
        if (chart.note) figure.append(h('figcaption', chart.note, 'fk-figcaption'));
        figure.append(tooltip);
        chartsHost.append(figure);
      }
    };

    if (safeChoices) {
      const defaultId = card.explorer.default || safeChoices[0].id;
      const controls = h('div', '', 'fk-explorer');
      const applyChoice = (c) => {
        if (headline && c.headline) headline.textContent = c.headline;
        drawCharts(c.charts);
        scheduleResize();
      };
      if (card.explorer.control === 'toggle') {
        const group = h('div', '', 'fk-toggle', { role: 'group' });
        const buttons = safeChoices.map(c => {
          const btn = h('button', c.label, '', { type: 'button', 'aria-pressed': String(c.id === defaultId) });
          on(btn, 'click', () => {
            for (const b of buttons) b.btn.setAttribute('aria-pressed', String(b.id === c.id));
            applyChoice(c);
          });
          group.append(btn);
          return { id: c.id, btn };
        });
        controls.append(group);
      } else {
        const sel = h('select', '', 'fk-select', { 'aria-label': card.explorer.label || 'Breakdown' });
        for (const c of safeChoices) {
          const opt = h('option', c.label);
          opt.value = c.id;
          opt.selected = c.id === defaultId;
          sel.append(opt);
        }
        on(sel, 'change', () => { const f = safeChoices.find(c => c.id === sel.value); if (f) applyChoice(f); });
        controls.append(sel);
      }
      wrap.append(controls);
      drawCharts((safeChoices.find(c => c.id === defaultId) || safeChoices[0]).charts);
    } else {
      drawCharts(baseCharts);
    }

    wrap.append(chartsHost);
    if (isArr(card.notes) && card.notes.length) {
      const notes = h('div', '', 'fk-notes');
      for (const note of card.notes) notes.append(h('p', assertText(note)));
      wrap.append(notes);
    }
    containerEl.append(wrap);
    scheduleResize();
  }

  function onData(callback) {
    if (typeof callback !== 'function') return () => {};
    listeners.add(callback);
    if (latestData !== null) {
      try {
        callback(latestData);
      } catch (err) {
        postError(err);
      }
    }
    return () => { listeners.delete(callback); };
  }

  const UI_TONES = setOf('good warn bad neutral');
  const UI_FMTS = setOf('money signedMoney pct multiple date');
  const formatUiValue = (value, k) => UI_FMTS.has(k) ? fmt[k](value) : (value == null || value === '' ? 'Unavailable' : String(value));
  const normalizeTone = t => (typeof t === 'string' && UI_TONES.has(t) ? t : 'neutral');
  const reqEl = (el, name, method = 'replaceChildren') => {
    if (!el || typeof el[method] !== 'function') throw new Error(`forkops.ui.${name} requires a valid DOM container`);
  };

  const uiKit = Object.freeze({
    badge: (text, tone = 'neutral') => h('span', text ?? '', 'fk-badge fk-tone-' + normalizeTone(tone)),

    emptyState(containerEl, message, detail) {
      reqEl(containerEl, 'emptyState');
      const box = h('div', '', 'fk-empty');
      box.append(h('p', message || 'No data available.', 'fk-empty-title'));
      if (detail) box.append(h('p', detail, 'fk-empty-detail'));
      containerEl.replaceChildren(box);
      scheduleResize();
      return box;
    },

    section(containerEl, opts = {}) {
      reqEl(containerEl, 'section', 'appendChild');
      const sec = h('section', '', 'fk-section'), head = h('div', '', 'fk-section-head'), titles = h('div', '', 'fk-section-titles');
      if (opts.title) titles.append(h('h2', opts.title, 'fk-section-title'));
      if (opts.subtitle) titles.append(h('p', opts.subtitle, 'fk-section-sub'));
      head.append(titles);
      if (opts.badge) head.append(uiKit.badge(opts.badge, opts.tone));
      const body = h('div', '', 'fk-section-body');
      sec.append(head, body);
      containerEl.append(sec);
      scheduleResize();
      return body;
    },

    kpiStrip(containerEl, items) {
      reqEl(containerEl, 'kpiStrip');
      containerEl.replaceChildren();
      const list = isArr(items) ? items.slice(0, 8) : [];
      if (!list.length) return void uiKit.emptyState(containerEl, 'No KPI metrics available.');
      const strip = h('div', '', 'fk-kpi-strip', { 'data-count': list.length });
      for (const item of list) {
        if (!item || typeof item !== 'object') continue;
        const click = typeof item.onClick === 'function' || (isArr(item.dealIds) && item.dealIds.length > 0);
        const card = h(click ? 'button' : 'div', '', 'fk-kpi fk-tone-' + normalizeTone(item.tone), click ? { type: 'button' } : undefined);
        const valText = item.format ? formatUiValue(item.value, item.format) : (item.value ?? 'Unavailable');
        card.append(h('span', item.label || '', 'fk-kpi-label'), h('strong', valText, 'fk-kpi-value'));
        if (item.delta != null && item.delta !== '') card.append(h('span', item.delta, 'fk-kpi-delta'));
        if (click) on(card, 'click', () => (typeof item.onClick === 'function' ? item.onClick(item) : openDeals(item.dealIds, item.label || 'Source deals')));
        strip.append(card);
      }
      containerEl.append(strip);
      scheduleResize();
    },

    table(containerEl, opts = {}) {
      reqEl(containerEl, 'table');
      containerEl.replaceChildren();
      const rawRows = isArr(opts.rows) ? opts.rows : [];
      const rawCols = isArr(opts.columns) && opts.columns.length
        ? opts.columns : (rawRows[0] && typeof rawRows[0] === 'object' ? Object.keys(rawRows[0]).map(k => ({ key: k, label: k })) : []);
      if (!rawCols.length || !rawRows.length) return void uiKit.emptyState(containerEl, opts.emptyText || 'No rows to display.');
      const cols = rawCols.map(c => (typeof c === 'string' ? { key: c, label: c } : c));
      const pageSize = Math.max(5, Math.min(200, Number(opts.pageSize) || 25));
      const st = { k: null, d: 1, q: '', exp: false };
      const wrap = h('div', '', 'fk-table-block');
      if (opts.search) {
        const ph = typeof opts.searchPlaceholder === 'string' ? opts.searchPlaceholder : 'Filter rows…';
        const si = h('input', '', 'fk-table-search', { type: 'search', placeholder: ph, 'aria-label': ph });
        on(si, 'input', () => { st.q = si.value.trim().toLowerCase(); st.exp = false; renderBody(); });
        wrap.append(si);
      }
      const scroll = h('div', '', 'fk-table-scroll'), tbl = h('table', '', 'fk-table'), thead = h('thead'), hr = h('tr'), ths = [];
      for (const col of cols) {
        const th = h('th', '', alCls(col.align), { scope: 'col' }), btn = h('button', col.label || col.key, 'fk-sort-btn', { type: 'button' });
        on(btn, 'click', () => { st.d = st.k === col.key ? -st.d : 1; st.k = col.key; renderBody(); });
        th.append(btn); hr.append(th); ths.push([col.key, th]);
      }
      thead.append(hr);
      const tbody = h('tbody'), moreBtn = h('button', '', 'fk-show-more', { type: 'button' });
      moreBtn.hidden = true;
      on(moreBtn, 'click', () => { st.exp = true; renderBody(); });
      tbl.append(thead, tbody); scroll.append(tbl); wrap.append(scroll, moreBtn);

      const renderBody = () => {
        for (const [k, th] of ths) st.k === k ? th.setAttribute('aria-sort', st.d === 1 ? 'ascending' : 'descending') : th.removeAttribute('aria-sort');
        let rows = st.q ? rawRows.filter(r => cols.some(c => String(r?.[c.key] ?? '').toLowerCase().includes(st.q))) : rawRows;
        if (st.k) {
          const sk = st.k;
          rows = [...rows].sort((a, b) => {
            const av = a?.[sk], bv = b?.[sk];
            if (av == null || bv == null) return av == null && bv == null ? 0 : av == null ? 1 : -1;
            const an = toFinite(av), bn = toFinite(bv);
            return (an !== null && bn !== null ? an - bn : String(av).localeCompare(String(bv))) * st.d;
          });
        }
        tbody.replaceChildren(...(st.exp ? rows : rows.slice(0, pageSize)).map(row => {
          const tr = h('tr'), dealId = row && (row.hubspot_id || row.deal_hubspot_id);
          if (typeof opts.onRowClick === 'function' || dealId) {
            tr.className = 'fk-row-clickable'; tr.tabIndex = 0;
            onAct(tr, () => (typeof opts.onRowClick === 'function' ? opts.onRowClick(row) : openDeals([dealId], row.dealname || row.name || String(dealId))));
          }
          for (const col of cols) tr.append(h('td', formatUiValue(row?.[col.key], col.format), alCls(col.align)));
          return tr;
        }));
        moreBtn.hidden = st.exp || rows.length <= pageSize;
        if (!moreBtn.hidden) moreBtn.textContent = `Show all ${rows.length} rows`;
        scheduleResize();
      };
      containerEl.append(wrap);
      renderBody();
    },

    barChart(containerEl, opts = {}) {
      reqEl(containerEl, 'barChart');
      containerEl.replaceChildren();
      const items = (isArr(opts.items) ? opts.items.slice(0, Math.max(1, Math.min(40, Number(opts.maxBars) || 12))) : []).filter(it => it && typeof it === 'object' && toFinite(it.value) !== null);
      if (!items.length) return void uiKit.emptyState(containerEl, opts.emptyText || 'No numeric values to chart.');
      const maxVal = Math.max(...items.map(it => Math.abs(toFinite(it.value) || 0)), 1e-9);
      const wrap = h('div', '', 'fk-bar-list'), tip = h('p', '', 'fk-tooltip', { role: 'tooltip' });
      for (const item of items) {
        const num = toFinite(item.value) || 0, click = typeof opts.onBarClick === 'function' || item.dealIds?.length > 0;
        const row = h(click ? 'button' : 'div', '', 'fk-bar-row', click ? { type: 'button' } : undefined);
        const track = h('span', '', 'fk-bar-track'), fill = h('span', '', 'fk-bar-fill fk-tone-' + normalizeTone(item.tone || (num < 0 ? 'bad' : 'good')));
        fill.style.width = Math.max(0, Math.min(100, (Math.abs(num) / maxVal) * 100)).toFixed(1) + '%'; track.append(fill);
        const lbl = item.label || 'Unknown', valStr = item.display != null ? String(item.display) : formatUiValue(num, opts.format || 'money');
        row.append(h('span', lbl, 'fk-bar-label', { title: lbl }), track, h('span', valStr, 'fk-bar-val'));
        const show = () => { tip.textContent = item.tooltip || `${lbl}: ${valStr}`; tip.classList.add('is-visible'); };
        const hide = () => tip.classList.remove('is-visible');
        on(row, 'mouseenter', show); on(row, 'focus', show); on(row, 'mouseleave', hide); on(row, 'blur', hide);
        if (click) on(row, 'click', () => (typeof opts.onBarClick === 'function' ? opts.onBarClick(item) : openDeals(item.dealIds, String(lbl))));
        wrap.append(row);
      }
      wrap.append(tip);
      containerEl.append(wrap);
      scheduleResize();
    },
  });

  let geoPackSeq = 0;
  const pendingGeoPacks = new Map();
  const runtimeGeoPacks = Object.create(null);

  function requestGeoPack(mapKey) {
    const key = typeof mapKey === 'string' ? mapKey.trim() : '';
    if (!key) return Promise.resolve(null);
    const cached = runtimeGeoPacks[key] || latestData?.geo_packs?.[key];
    if (cached && cached.regions) return Promise.resolve(cached);
    const reqId = `gp_${++geoPackSeq}`;
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        pendingGeoPacks.delete(reqId);
        resolve(null);
      }, 8000);
      pendingGeoPacks.set(reqId, (pack) => {
        clearTimeout(timer);
        resolve(pack || null);
        if (typeof queueMicrotask === 'function') queueMicrotask(scheduleResize);
        else setTimeout(scheduleResize, 0);
      });
      postToParent({ type: 'forkops:load_geo_pack', request_id: reqId, requestId: reqId, map: key, mapKey: key });
    });
  }

  function wrapViz(fn, isBlockRenderer = false) {
    return function wrappedViz(containerEl, specOrBlock, ctxOrRows) {
      if (!containerEl?.appendChild) throw new Error('forkops.viz requires a valid DOM container element');
      const rawSpec = specOrBlock && typeof specOrBlock === 'object' ? specOrBlock : {};
      const isArrArg = isArr(ctxOrRows);
      const rawCtx = !isArrArg && ctxOrRows && typeof ctxOrRows === 'object' ? ctxOrRows : {};
      const isPlain = !isArrArg && isArr(rawCtx.rows) && !rawCtx.datasets && !rawCtx.queries;
      let block = rawSpec, datasets = rawCtx.datasets ?? latestData?.datasets ?? latestData?.queries ?? {};
      let queries = rawCtx.queries ?? latestData?.queries ?? latestData?.datasets ?? {};
      if (isArrArg || isPlain || (!ctxOrRows && isArr(rawSpec.rows))) {
        const dsName = rawSpec.dataset || '_inline', inlineDs = { rows: isArrArg ? ctxOrRows : (isPlain ? rawCtx.rows : rawSpec.rows) };
        if (isPlain) for (const k of ['columns', 'column_types', 'lineage_col', 'row_count', 'truncated', 'error']) if (rawCtx[k] !== undefined) inlineDs[k] = rawCtx[k];
        block = { id: rawSpec.id || 'viz', ...rawSpec, dataset: dsName };
        datasets = { ...datasets, [dsName]: inlineDs }; queries = { ...queries, [dsName]: inlineDs };
      }
      const customDeal = typeof rawCtx.onDealClick === 'function' ? rawCtx.onDealClick : (typeof rawSpec.onDealClick === 'function' ? rawSpec.onDealClick : null);
      const mergedCtx = {
        ...rawCtx, datasets, queries,
        params: rawCtx.params ?? latestData?.params ?? {},
        dealsById: rawCtx.dealsById ?? rawCtx.deals_by_id ?? latestData?.deals_by_id ?? {},
        geoPacks: Object.assign({}, latestData?.geo_packs, runtimeGeoPacks, rawCtx.geoPacks ?? rawCtx.geo_packs),
        theme: rawCtx.theme ?? latestData?.theme ?? currentTheme,
        localControls: rawCtx.localControls !== undefined ? rawCtx.localControls : (latestData?.local_controls ?? []),
        controlState: rawCtx.controlState !== undefined ? rawCtx.controlState : (latestData?.control_state ?? {}),
        crossFilter: rawCtx.crossFilter !== undefined ? rawCtx.crossFilter : (latestData?.cross_filter ?? null),
        onOpenDeals: rawSpec.drilldown === false ? undefined : (customDeal ? (i, t) => customDeal(i, t) : (typeof rawCtx.onOpenDeals === 'function' ? rawCtx.onOpenDeals : openDeals)),
        onOpenLink: typeof rawCtx.onOpenLink === 'function' ? rawCtx.onOpenLink : (url => postToParent({ type: 'forkops:open_link', url })),
        onLoadGeoPack: typeof rawCtx.onLoadGeoPack === 'function' ? rawCtx.onLoadGeoPack : requestGeoPack,
        onLocalControlChange: (...a) => { rawCtx.onLocalControlChange?.(...a); scheduleResize(); },
        onCrossFilterChange: (cf, ...r) => {
          if (typeof rawCtx.onCrossFilterChange === 'function') rawCtx.onCrossFilterChange(cf, ...r);
          else setCrossFilter(cf && typeof cf === 'object' && cf.field ? cf.field : null, cf?.field ? cf.value : null);
          scheduleResize();
        },
        onStateChange: (...a) => { rawCtx.onStateChange?.(...a); scheduleResize(); },
      };
      if (isBlockRenderer) {
        if (mergedCtx.localControls == null && isArr(rawSpec.local_controls)) mergedCtx.localControls = rawSpec.local_controls;
        if (mergedCtx.controlState == null && rawSpec.control_state && typeof rawSpec.control_state === 'object') mergedCtx.controlState = rawSpec.control_state;
      }
      const res = fn(containerEl, block, mergedCtx);
      scheduleResize();
      return res;
    };
  }

  const vizApi = oF(Object.assign(
    Object.fromEntries(Object.entries({ kpiStrip, geoMap, funnel, bar, line, area, waterfall, heatmap, scatter, combo, distribution, dumbbell, table, callout }).map(([k, fn]) => [k, wrapViz(fn)])),
    { renderBlock: wrapViz(renderBlock, true) },
  ));

  const forkopsApi = oF({
    onData, openDeals, openRecords, setCrossFilter, renderStarterChart, svg: createSafeSvg, fmt, ui: uiKit, viz: vizApi,
    get theme() { return currentTheme; },
    get queries() { return latestData?.queries || {}; },
    get datasets() { return latestData?.datasets || latestData?.queries || {}; },
    get raw_datasets() { return latestData?.raw_datasets || latestData?.datasets || latestData?.queries || {}; },
    get cross_filter() { return latestData?.cross_filter ?? null; },
    get control_state() { return latestData?.control_state || {}; },
    get local_controls() { return latestData?.local_controls || []; },
    get params() { return latestData?.params || {}; },
    get deals_by_id() { return latestData?.deals_by_id || {}; },
  });

  Object.defineProperty(window, 'forkops', {
    value: forkopsApi,
    writable: false,
    configurable: false,
    enumerable: true,
  });

  let resizeScheduled = false;
  let lastHeight = 0;
  let minFrameHeight = 200;
  function measureHeight() {
    resizeScheduled = false;
    let bottom = 0;
    const scrollY = window.scrollY || 0;
    for (const child of document.body ? document.body.children : []) {
      if (child.tagName === 'SCRIPT' || child.tagName === 'STYLE') continue;
      const rect = child.getBoundingClientRect ? child.getBoundingClientRect() : null;
      if (rect && rect.bottom + scrollY > bottom) bottom = rect.bottom + scrollY;
    }
    // Skip measuring while hidden inside a collapsed block (display:none -> 0x0 viewport).
    if (bottom === 0 && typeof window.innerWidth === 'number' && window.innerWidth === 0) return;
    const bodyStyle = document.body && window.getComputedStyle ? window.getComputedStyle(document.body) : null;
    const padBottom = bodyStyle ? parseFloat(bodyStyle.paddingBottom) || 0 : 0;
    const height = Math.max(minFrameHeight, Math.min(12000, Math.ceil(bottom + padBottom + 8)));
    if (height !== lastHeight) {
      lastHeight = height;
      postToParent({ type: 'forkops:resize', height });
    }
  }

  function scheduleResize() {
    if (resizeScheduled) return;
    resizeScheduled = true;
    if (typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(measureHeight);
    } else {
      measureHeight();
    }
  }

  const viewRoot = document.getElementById('forkops-view-root');
  if (typeof window.ResizeObserver === 'function') {
    const observer = new window.ResizeObserver(() => scheduleResize());
    if (viewRoot) observer.observe(viewRoot);
    if (document.body) observer.observe(document.body);
  }
  window.addEventListener('resize', scheduleResize);

  const FORBIDDEN_TAGS = setOf('script iframe frame frameset object embed meta base link');
  const rawCreateElement = typeof document.createElement === 'function' ? document.createElement.bind(document) : null;
  let hardened = false;

  function hardenRuntime() {
    if (hardened) return;
    hardened = true;
    const def = (t, k, d) => { if (t) try { Object.defineProperty(t, k, { configurable: false, ...d }); } catch {} };
    const blockM = (t, ns) => ns.split(' ').forEach(n => def(t, n, { writable: false, value() { throw new Error(`Blocked DOM API: ${n}`); } }));
    const blockA = (t, ns) => ns.split(' ').forEach(n => def(t, n, { get() { return undefined; }, set() { throw new Error(`Blocked DOM API: ${n}`); } }));
    try {
      if (typeof Document !== 'undefined' && Document.prototype) {
        const origCE = Document.prototype.createElement, origCENS = Document.prototype.createElementNS;
        if (typeof origCE === 'function') def(Document.prototype, 'createElement', { writable: false, value(tag, opts) { const s = String(tag ?? ''), norm = s.trim().toLowerCase(); if (FORBIDDEN_TAGS.has(norm)) throw new Error(`Blocked element tag: ${norm}`); return arguments.length > 1 ? origCE.call(this || document, s, opts) : origCE.call(this || document, s); } });
        if (typeof origCENS === 'function') def(Document.prototype, 'createElementNS', { writable: false, value(ns, qn, opts) { const nsVal = ns == null ? null : String(ns), s = String(qn ?? ''), loc = s.trim().toLowerCase().split(':').pop(); if (FORBIDDEN_TAGS.has(loc)) throw new Error(`Blocked element tag: ${loc}`); return arguments.length > 2 ? origCENS.call(this || document, nsVal, s, opts) : origCENS.call(this || document, nsVal, s); } });
        blockM(Document.prototype, 'write writeln open parseHTMLUnsafe');
        blockM(Document, 'parseHTMLUnsafe');
      }
      if (typeof Range !== 'undefined') blockM(Range.prototype, 'createContextualFragment');
      if (typeof DOMImplementation !== 'undefined') blockM(DOMImplementation.prototype, 'createHTMLDocument');
      if (typeof Element !== 'undefined') { blockM(Element.prototype, 'insertAdjacentHTML setHTMLUnsafe'); blockA(Element.prototype, 'outerHTML innerHTML'); }
      if (typeof HTMLElement !== 'undefined' && Object.hasOwn(HTMLElement.prototype || {}, 'innerHTML')) blockA(HTMLElement.prototype, 'outerHTML innerHTML');
      if (typeof ShadowRoot !== 'undefined') { blockM(ShadowRoot.prototype, 'setHTMLUnsafe'); blockA(ShadowRoot.prototype, 'innerHTML'); }
      if (typeof Node !== 'undefined') blockM(Node.prototype, 'getRootNode');
      if (typeof HTMLIFrameElement !== 'undefined') { blockA(HTMLIFrameElement.prototype, 'srcdoc contentWindow contentDocument'); blockM(HTMLIFrameElement.prototype, 'getSVGDocument'); }
      if (typeof UIEvent !== 'undefined') blockA(UIEvent.prototype, 'view');
      for (const g of 'DOMParser Reflect RTCPeerConnection webkitRTCPeerConnection mozRTCPeerConnection RTCDataChannel WebTransport'.split(' ')) {
        for (const t of [window, typeof globalThis !== 'undefined' ? globalThis : null]) {
          if (!t) continue;
          try { delete t[g]; } catch {}
          def(t, g, { value: undefined, writable: false });
        }
      }
    } catch {}
  }

  const URI_ATTRS = setOf('href xlink:href src action formaction poster background cite data');
  const ED_KINDS = setOf('bar line area funnel heatmap waterfall scatter combo kpi_strip geo_map table callout distribution dumbbell');
  const ED_FMT = { currency: 'money', signed_money: 'signedMoney', signedmoney: 'signedMoney', compact_money: 'compactMoney', compactmoney: 'compactMoney', compact_signed_money: 'compactSignedMoney', compactsignedmoney: 'compactSignedMoney', percent: 'pct', int: 'integer' };
  const ED_STR_ATTRS = 'x,x-col:x y,y-col:y value,value-col:value_col label,label-col:label_col series,series-col:series stage-col order-col count-col days-col region-col category-col step-col type-col size-col color-col bar-y line-y group-col start-col end-col target-col benchmark-col deal-ids-col deal-id-col map orientation density display variant tone'.split(' ');
  const edState = new WeakMap();
  let edSeq = 0;

  function sanitizeHtmlNode(rootNode, isEd) {
    if (!rootNode?.querySelectorAll) return;
    for (const node of [...rootNode.querySelectorAll('*')]) {
      const tag = String(node.tagName || '').trim().toLowerCase();
      if (FORBIDDEN_TAGS.has(tag)) { node.remove(); continue; }
      for (const a of [...(node.attributes || [])]) {
        const k = String(a.name || '').trim().toLowerCase(), rv = String(a.value || ''), c = rv.replace(/[\u0000-\u0020]+/g, '').toLowerCase();
        if (k.startsWith('on') || k === 'srcdoc' || /^(?:javascript|vbscript):/.test(c)
          || (URI_ATTRS.has(k) && (/^data:text\/html/.test(c) || (isEd && /^(?:https?:|\/\/)/.test(c))))
          || (k === 'style' && /(?:javascript\s*:|expression\s*\(|url\(\s*['"]?\s*(?:https?:|\/\/|javascript:))/i.test(rv))) {
          node.removeAttribute(a.name);
        }
      }
      if (tag === 'template' && node.content) sanitizeHtmlNode(node.content, isEd);
    }
  }

  const pBool = v => { if (v == null) return; const t = String(v).trim().toLowerCase(); return t === '' || t === 'true' || t === '1' ? true : t === 'false' || t === '0' ? false : undefined; };
  const pInt = (v, lo, hi) => { const t = v == null ? '' : String(v).trim(); if (!/^-?\d+$/.test(t)) return null; const n = Number(t); return n >= lo && n <= hi ? n : null; };
  const pJson = s => { try { return JSON.parse(s); } catch { return null; } };
  const pList = s => { const t = (s || '').trim(); if (!t) return; if (t[0] === '[') { const a = pJson(t); return isArr(a) ? a.map(x => String(x).trim()).filter(Boolean) : undefined; } return t.split(',').map(x => x.trim()).filter(Boolean); };
  const getCol = (r, c) => {
    if (!r || typeof r !== 'object' || !c) return null;
    if (Object.hasOwn(r, c)) return [c, r[c]];
    const l = c.toLowerCase(), k = Object.keys(r).find(x => x.toLowerCase() === l);
    return k ? [k, r[k]] : null;
  };
  const locFix = (v, d) => v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  const fixZ = (v, d) => normalizeZero(Number(v.toFixed(d))).toFixed(d);

  function fmtEdVal(raw, fn, dec, col, colType) {
    if (isUnavailable(raw) || raw === '') return null;
    const inf = inferFormat(col, colType);
    let f = String(fn || '').trim().toLowerCase();
    if (!f) f = typeof raw === 'number' ? (/^(money|pct|multiple|days|count)$/.test(inf) ? inf : 'number') : inf === 'date' ? 'date' : 'text';
    if (f === 'text') return String(raw);
    if (f === 'date') { const d = fmt.date(raw); return d === 'Unavailable' ? null : d; }
    const n = toFinite(raw);
    if (n === null) return null;
    const z = normalizeZero(n), a = Math.abs(z);
    if (f === 'compact_money' || f === 'compactmoney' || f === 'compact') {
      const sym = f !== 'compact' || inf === 'money' ? currencySymbol() : '';
      if (dec === null) return sym ? compactMoney(z) : (a >= 1e3 && a < 1e4 ? (z < 0 ? MINUS : '') + (Math.round(a / 100) / 10).toFixed(1).replace(/\.0$/, '') + 'K' : formatTick(z, 'number'));
      const sg = z < 0 ? MINUS : '';
      if (a < (sym ? 1e4 : 1e3)) return sg + sym + locFix(a, dec);
      for (const [dv, sf] of [[1e3, 'K'], [1e6, 'M'], [1e9, 'B']]) {
        const x = a / dv;
        if (x < 1e3 || sf === 'B') return sg + sym + (Math.round((x + Number.EPSILON) * 10 ** dec) / 10 ** dec).toFixed(dec) + sf;
      }
    }
    if (dec !== null) {
      if (f === 'currency' || f === 'money') return (z < 0 ? '-' : '') + currencySymbol() + locFix(a, dec);
      if (f === 'signed_money' || f === 'signedmoney') return (z > 0 ? '+' : z < 0 ? '-' : '') + currencySymbol() + locFix(a, dec);
      if (f === 'percent' || f === 'pct') return fixZ(z, dec) + '%';
      if (f === 'pts') { const v = normalizeZero(Number(z.toFixed(dec))); return `${v > 0 ? '+' : v < 0 ? MINUS : ''}${Math.abs(v).toFixed(dec)} pts`; }
      if (f === 'multiple') return fixZ(z, dec) + 'x';
      if (f === 'number') return locFix(z, dec);
    }
    const out = formatValue(z, ED_FMT[f] || f);
    return out === 'Unavailable' ? null : out;
  }

  function hydrateFoVal(node, st, data) {
    const at = st.attrs, fb = Object.hasOwn(at, 'fallback') ? at.fallback : '\u2014';
    const cr = resolveControlRef((at.col || at.field || '').trim(), data.local_controls, data.control_state);
    const col = String(cr.field || '').trim(), dec = pInt(at.decimals, 0, 6);
    const eq = typeof at.where === 'string' ? at.where.indexOf('=') : -1;
    const wh = eq > 0 ? [at.where.slice(0, eq).trim(), at.where.slice(eq + 1).trim().replace(/^(['"])(.*)\1$/, '$2').toLowerCase()] : null;
    const rIdx = at.row !== undefined && at.row !== '' ? pInt(at.row, 0, 1e5) : 0;
    const fWh = rs => wh ? rs.filter(r => { const g = getCol(r, wh[0]); return g && String(g[1] ?? '').trim().toLowerCase() === wh[1]; }) : rs;

    let row = null, colType = null, linCol = null, sCard = null;
    const sk = (at['starter-metric'] || at.starter_metric || '').trim();
    if (sk) {
      const m = data.starter_metrics && Object.hasOwn(data.starter_metrics, sk) ? data.starter_metrics[sk] : null;
      sCard = data.starter_cards && Object.hasOwn(data.starter_cards, sk) ? data.starter_cards[sk] : null;
      if (m && typeof m === 'object') {
        if (!wh && rIdx === 0 && getCol(m, col)) row = m;
        else if (isArr(m.rows)) { const rs = fWh(applyLocalControls({}, m.rows, data.local_controls, data.control_state).rows); row = rIdx !== null ? rs[rIdx] ?? null : null; }
      } else if (sCard && !wh && rIdx === 0 && getCol(sCard, col)) row = sCard;
    } else {
      const dn = (at.dataset || at.query || '').trim(), rds = dn ? (data.datasets?.[dn] ?? data.queries?.[dn]) : null;
      if (rds) {
        const ds = normalizeDataset(rds);
        linCol = ds.lineage_col; colType = ds.colMap.get(col) || null;
        let rs = applyLocalControls({}, ds.rows, data.local_controls, data.control_state).rows;
        const cf = data.cross_filter;
        if (cf?.field && cf.value != null) {
          const fbr = (at['filter-by'] || '').trim().toLowerCase();
          if (fbr !== 'false' && fbr !== 'none') {
            const ef = fbr ? pList(at['filter-by']) : null;
            if (ef ? ef.includes(cf.field) : (rs.some(r => r && Object.hasOwn(r, cf.field)) && (!wh || wh[0].toLowerCase() !== cf.field.toLowerCase()))) {
              rs = applyCrossFilter({ filter_by: [cf.field] }, rs, cf);
            }
          }
        }
        rs = fWh(rs); row = rIdx !== null ? rs[rIdx] ?? null : null;
      }
    }

    const hit = getCol(row, col), txt = hit ? fmtEdVal(hit[1], at.format || cr.format || '', dec, hit[0], colType) : null;
    node.textContent = txt ?? fb;
    node.classList.toggle('is-unavailable', txt === null);
    if (txt === null) node.setAttribute('data-unavailable', 'true'); else node.removeAttribute('data-unavailable');

    let ids = pBool(at.drilldown) !== false && row ? extractDealIds(row, null, linCol ? { lineage_col: linCol } : null) : [];
    if (!ids.length && sCard && typeof row?.id === 'string' && isArr(sCard.table?.rows)) {
      const m = sCard.table.rows.find(r => r?.id === row.id);
      if (m) ids = collectRowDealIds(sCard, m);
    }
    st.ids = ids; st.title = at.title || at.label || row?.dealname || row?.name || col || 'Source Deals';
    if (!st.bound) {
      st.bound = true;
      const go = () => { if (st.ids.length) openDeals(st.ids, st.title); };
      on(node, 'click', go);
      on(node, 'keydown', e => { if ((e.key === 'Enter' || e.key === ' ') && st.ids.length) { e.preventDefault(); go(); } });
    }
    node.classList.toggle('fo-val-drillable', ids.length > 0);
    if (ids.length) { node.setAttribute('role', 'button'); node.setAttribute('tabindex', '0'); if (!at.title) node.setAttribute('title', 'Inspect source deals in HubSpot'); }
    else { node.removeAttribute('role'); node.removeAttribute('tabindex'); }
  }

  function hydrateEditorialTags(root, data) {
    if (!root?.querySelectorAll || !data) return;
    const nodes = root.querySelectorAll('fo-val, fo-viz, fo-table');
    if (!nodes?.length) return;
    for (const node of nodes) {
      const tag = String(node.tagName || '').trim().toLowerCase();
      let st = edState.get(node);
      if (!st) {
        const attrs = Object.create(null);
        for (const a of node.attributes || []) { const k = String(a.name || '').trim().toLowerCase(); if (k) attrs[k] = String(a.value ?? ''); }
        st = { tag, attrs, innerText: (node.textContent || '').trim(), seq: ++edSeq, ids: [], title: '', bound: false };
        edState.set(node, st);
      }
      if (tag === 'fo-val') { hydrateFoVal(node, st, data); continue; }

      const at = st.attrs, isTbl = tag === 'fo-table', blk = {};
      const cfg = at.config ? pJson(at.config) : null;
      if (cfg && typeof cfg === 'object' && !isArr(cfg)) Object.assign(blk, cfg);
      const kind = isTbl ? 'table' : String(at.kind || blk.kind || '').trim().toLowerCase();
      blk.id = at.id || blk.id || `fo-${isTbl ? 'table' : 'viz'}-${st.seq}`;
      blk.kind = kind; blk.span = 12;
      const dn = (at.dataset || at.query || '').trim();
      if (dn) blk.dataset = dn;
      if (at.title !== undefined) blk.title = at.title;
      if (at.subtitle !== undefined) blk.subtitle = at.subtitle;
      for (const sp of ED_STR_ATTRS) {
        const [ks, bkp] = sp.split(':'), bk = bkp || ks.replace(/-/g, '_');
        for (const ak of ks.split(',')) { const av = at[ak]?.trim(); if (av) { blk[bk] = av; break; } }
      }
      if (/^(bar|line|area)$/.test(kind) && !blk.y && blk.value_col) blk.y = blk.value_col;
      if (kind === 'bar' && !blk.x && blk.label_col) blk.x = blk.label_col;
      if (kind === 'waterfall' && !blk.category_col && !blk.step_col && blk.label_col) blk.category_col = blk.label_col;
      if (at.palette?.trim()) { blk.palette = at.palette.trim(); if (!blk.color_scale) blk.color_scale = blk.palette; }
      if (at['color-scale']?.trim()) blk.color_scale = at['color-scale'].trim();
      if (at.columns?.trim()) {
        const t = at.columns.trim(), arr = t[0] === '[' ? pJson(t) : t.split(',');
        if (isArr(arr)) {
          const cols = arr.map(it => typeof it === 'string' && it.trim()
            ? { field: it.trim(), label: it.trim().replace(/_/g, ' ') }
            : (it && typeof it === 'object' && String(it.field || it.key || '').trim()
              ? { ...it, field: String(it.field || it.key).trim(), label: it.label || String(it.field || it.key).trim().replace(/_/g, ' ') }
              : null)).filter(Boolean);
          if (cols.length) blk.columns = cols;
        }
      }
      if (at.sort?.trim()) {
        const t = at.sort.trim(), ci = t.indexOf(':');
        if (t[0] === '{') { const o = pJson(t); if (o && typeof o === 'object' && !isArr(o)) blk.sort = o; }
        else if (ci > 0) blk.sort = { field: t.slice(0, ci).trim(), dir: t.slice(ci + 1).trim().toLowerCase() === 'desc' ? 'desc' : 'asc' };
        else blk.sort = t;
      }
      const lim = pInt(at.limit, 1, 5000);
      if (lim !== null) { blk.limit = lim; if (kind === 'table' && !blk.page_size) blk.page_size = lim; }
      const sv = pBool(at['show-values']); if (sv !== undefined) blk.show_values = sv;
      if (at['number-format']?.trim()) blk.number_format = at['number-format'].trim();
      if (at.format?.trim()) { const fl = at.format.trim().toLowerCase(); if (fl === 'compact' && !blk.number_format) blk.number_format = 'compact'; else blk.format = ED_FMT[fl] || at.format.trim(); }
      const srch = pBool(at.searchable ?? at.search); if (srch !== undefined) blk.search = srch;
      const drl = pBool(at.drilldown); if (drl !== undefined) blk.drilldown = drl;
      if (at['cross-filter'] !== undefined) {
        const cr = at['cross-filter'].trim(), cl = cr.toLowerCase();
        if (!cr || cl === 'false' || cl === 'none') delete blk.cross_filter;
        else if (cr[0] === '{') { const o = pJson(cr); if (o?.field) blk.cross_filter = o; }
        else if (cl === 'true') { const f = blk.x || blk.stage_col || blk.region_col || blk.category_col || blk.step_col; if (f) blk.cross_filter = { field: f }; }
        else blk.cross_filter = { field: cr };
      }
      if (at['filter-by'] !== undefined) {
        const fl = at['filter-by'].trim().toLowerCase();
        blk.filter_by = !fl || fl === 'false' || fl === 'none' ? [] : (pList(at['filter-by']) || []);
      } else if (!isArr(blk.filter_by) && data.cross_filter?.field) {
        const cff = data.cross_filter.field;
        if (blk.cross_filter?.field !== cff && (!data.cross_filter.blockId || blk.id !== data.cross_filter.blockId) && blk.dataset
          && normalizeDataset(data.datasets?.[blk.dataset] ?? data.queries?.[blk.dataset]).rows.some(r => r && Object.hasOwn(r, cff))) {
          blk.filter_by = [cff];
        }
      }
      if (kind === 'callout' && blk.template === undefined) blk.template = at.template ?? st.innerText ?? '';
      if (kind === 'kpi_strip' && at.items) { const it = pJson(at.items); if (isArr(it)) blk.items = it; }
      node.replaceChildren();
      if (!ED_KINDS.has(kind)) node.append(h('div', `Unsupported visualization kind: ${kind || 'unknown'}`, 'fv-empty'));
      else vizApi.renderBlock(node, blk);
    }
    scheduleResize();
  }

  let mounted = false;
  let editorialMode = false;
  window.addEventListener('message', (event) => {
    if (event.source !== parentWin) return;
    const msg = event.data;
    if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return;
    if (msg.type === 'forkops:mount') {
      if (mounted) return;
      mounted = true;
      editorialMode = msg.editorial === true;
      if (typeof msg.frameId === 'string' && msg.frameId) frameId = msg.frameId;
      if (msg.inline === true) minFrameHeight = 50;
      try {
        if (viewRoot && typeof msg.html === 'string') {
          // Parse in an inert detached <template> so <meta http-equiv="refresh"> or
          // other active elements can never fire in the live document before removal.
          const tpl = document.createElement('template');
          tpl.innerHTML = msg.html;
          const frag = tpl.content;
          if (frag && typeof frag.querySelectorAll === 'function') {
            sanitizeHtmlNode(frag, editorialMode);
            viewRoot.replaceChildren(frag);
          } else {
            const box = document.createElement('div');
            box.innerHTML = msg.html;
            sanitizeHtmlNode(box, editorialMode);
            viewRoot.replaceChildren(...box.childNodes);
          }
        }
        hardenRuntime();
        if (!editorialMode && typeof msg.js === 'string' && msg.js.trim()) {
          const scriptEl = rawCreateElement
            ? rawCreateElement('script')
            : document.createElement('script');
          scriptEl.textContent = `(function(){\n'use strict';\n${msg.js}\n}).call(undefined);`;
          document.body.append(scriptEl);
        }
        if (latestData !== null && viewRoot) hydrateEditorialTags(viewRoot, latestData);
        scheduleResize();
      } catch (err) {
        postError(err);
      }
      return;
    }
    if (msg.type === 'forkops:geo_pack_result') {
      const reqId = msg.request_id ?? msg.requestId;
      const resolve = reqId ? pendingGeoPacks.get(reqId) : null;
      if (resolve) {
        pendingGeoPacks.delete(reqId);
        const pack = msg.pack && msg.pack.regions ? msg.pack : null;
        const mKey = msg.map ?? msg.mapKey;
        if (pack && typeof mKey === 'string' && mKey) runtimeGeoPacks[mKey] = pack;
        resolve(pack);
      }
      return;
    }
    if (msg.type === 'forkops:data') {
      if (msg.theme !== undefined) applyInnerTheme(msg.theme);
      setDefaultCurrency(msg.semantic_profile?.currency_code || null);
      latestData = Object.freeze({
        version: msg.version,
        package: msg.package,
        as_of: msg.as_of,
        freshness: msg.freshness,
        is_demo: msg.is_demo,
        semantic_profile: msg.semantic_profile || null,
        params: msg.params,
        starter_metrics: msg.starter_metrics,
        starter_cards: msg.starter_cards,
        datasets: msg.datasets || msg.queries || {},
        queries: msg.queries || msg.datasets || {},
        raw_datasets: msg.raw_datasets || msg.datasets || msg.queries || {},
        cross_filter: msg.cross_filter ?? null,
        control_state: msg.control_state || {},
        local_controls: isArr(msg.local_controls) ? msg.local_controls : [],
        outputs: msg.outputs || [],
        deals_by_id: msg.deals_by_id,
        geo_packs: msg.geo_packs || {},
        theme: currentTheme,
      });
      if (viewRoot) {
        try {
          hydrateEditorialTags(viewRoot, latestData);
        } catch (err) {
          postError(err);
        }
      }
      for (const cb of [...listeners]) {
        try {
          cb(latestData);
        } catch (err) {
          postError(err);
        }
      }
      scheduleResize();
    }
  });

  postToParent({ type: 'forkops:ready' });
})();
