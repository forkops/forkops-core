// Immutable, SHA-256-pinned bootstrap executed inside the nested sandboxed srcdoc iframe.
// Runs before any custom view HTML or JS is mounted and exposes a frozen window.forkops helper.
import {
  compactMoney,
  currencySymbol,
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
  const rawCreateElementNS = typeof document.createElementNS === 'function'
    ? document.createElementNS.bind(document)
    : null;
  const SAFE_CUSTOM_SVG_TAGS = new Set('svg g rect circle ellipse line polyline polygon path text tspan title defs clipPath linearGradient stop'.split(' '));
  const SAFE_CUSTOM_SVG_TAGS_LC = new Set([...SAFE_CUSTOM_SVG_TAGS].map((t) => t.toLowerCase()));
  const BLOCKED_SVG_ATTRS = new Set(['href', 'xlink:href', 'src', 'srcdoc', 'action', 'formaction', 'xmlns']);
  const UNSAFE_SVG_VAL_RE = /javascript\s*:|https?:|\/\/[a-z0-9.-]+|expression\s*\(|url\(\s*['"]?\s*(?!#)/i;

  function createSafeSvg(tag, attrs, ...children) {
    const t = String(tag ?? '').trim();
    if (!SAFE_CUSTOM_SVG_TAGS.has(t)) throw new Error(`Disallowed SVG tag: ${t}`);
    const node = rawCreateElementNS ? rawCreateElementNS(NS, t) : document.createElementNS(NS, t);
    if (attrs && typeof attrs === 'object') {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null) continue;
        const kl = String(k).trim().toLowerCase();
        if (!kl || kl.startsWith('on') || BLOCKED_SVG_ATTRS.has(kl)) {
          throw new Error(`Disallowed SVG attribute: ${k}`);
        }
        const vs = String(v);
        if (UNSAFE_SVG_VAL_RE.test(vs)) {
          throw new Error(`Disallowed SVG attribute value for ${k}`);
        }
        node.setAttribute(k, vs);
      }
    }
    const appendKids = (list) => {
      for (const child of list) {
        if (child === null || child === undefined || child === false) continue;
        if (Array.isArray(child)) { appendKids(child); continue; }
        if (typeof child === 'string' || typeof child === 'number') {
          node.appendChild(document.createTextNode(String(child)));
        } else if (child && typeof child === 'object' && child.nodeType === 1 && SAFE_CUSTOM_SVG_TAGS_LC.has(String(child.tagName || '').toLowerCase())) {
          node.appendChild(child);
        } else {
          throw new Error('Disallowed SVG child node');
        }
      }
    };
    appendKids(children);
    return node;
  }
  const TAGS = new Set(['rect', 'circle', 'line', 'text', 'polyline', 'path']);
  const ATTRS = new Set([
    'x', 'y', 'x1', 'x2', 'y1', 'y2', 'width', 'height',
    'rx', 'cx', 'cy', 'r', 'font-size', 'stroke-width',
  ]);
  const COLORS = new Set([
    '#18231d', '#68716c', '#cbd1cd', '#e8ece8', '#587a28', '#b44a3a', 'white',
    '#0c0e12', '#5c5f66', '#888b91', '#e7e5df', '#d6d3cb', '#f6f5f1',
    '#007240', '#ba8200', '#be260b', '#107c10', '#a86a00', '#5a3fd6',
    'none', 'var(--ink)', 'var(--muted)', 'var(--ghost)', 'var(--grid)', 'var(--line)',
    'var(--surface)', 'var(--good)', 'var(--moderate)', 'var(--bad)', 'url(#fo-hatch)',
  ]);
  const SVG_CLASSES = new Set([
    't-ink', 't-surface', 't-sans', 't-good', 't-bad',
    'grid', 'base', 'ref', 's', 'goal', 's-compare', 's-compare2',
    'dot', 'bar', 'bar-ink', 'bar-partial', 'hatch-line', 'zero-tick', 'annot',
    'heat-0', 'heat-1', 'heat-2', 'heat-3', 'heat-4', 'heat-5', 'heat-na',
  ]);
  const POINTS_RE = /^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)*$/;
  const PATH_D_RE = /^[MLHVZmlhvzAa0-9.,\s-]+$/;
  const HEX_RE = /^#[0-9a-fA-F]{6}$/;
  // Default "forkops" preset; DEFAULT_HEX_TO_TOKEN keys stay the canonical chart hexes.
  const DEFAULT_COLORS = Object.freeze({
    ink: '#0c0e12',
    muted: '#5c5f66',
    ghost: '#888b91',
    grid: '#e7e5df',
    line: '#d6d3cb',
    surface: '#f6f5f1',
    accent: '#0c0e12',
    adverse: '#be260b',
  });
  const DEFAULT_HEX_TO_TOKEN = Object.freeze({
    '#18231d': 'ink',
    '#68716c': 'muted',
    '#cbd1cd': 'ghost',
    '#e8ece8': 'grid',
    '#587a28': 'accent',
    '#b44a3a': 'adverse',
    white: 'white',
  });
  const DASH = new Set(['1 3', '2 3', '3 3', '4 3', '5 4']);
  const ANCHORS = new Set(['start', 'middle', 'end']);
  const INTERACTIONS = new Set(['row', 'scrub', 'column']);
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  function freezeTheme(raw) {
    const rawColors = raw && typeof raw === 'object' && raw.colors && typeof raw.colors === 'object' ? raw.colors : {};
    const colors = {};
    const cssVars = {};
    for (const token of Object.keys(DEFAULT_COLORS)) {
      const candidate = rawColors[token];
      const val = typeof candidate === 'string' && HEX_RE.test(candidate) ? candidate.toLowerCase() : DEFAULT_COLORS[token];
      colors[token] = val;
      cssVars['--' + token] = val;
    }
    return Object.freeze({
      preset: raw && typeof raw.preset === 'string' ? raw.preset : 'forkops',
      colors: Object.freeze(colors),
      css_vars: Object.freeze(cssVars),
      brand_name: raw && typeof raw.brand_name === 'string' ? raw.brand_name : null,
      subtitle: raw && typeof raw.subtitle === 'string' ? raw.subtitle : null,
      logo_data_uri: raw && typeof raw.logo_data_uri === 'string' ? raw.logo_data_uri : null,
    });
  }

  let currentTheme = freezeTheme(null);

  function applyInnerTheme(raw) {
    currentTheme = freezeTheme(raw);
    const rootStyle = document.documentElement && document.documentElement.style;
    if (rootStyle && typeof rootStyle.setProperty === 'function') {
      for (const [k, v] of Object.entries(currentTheme.css_vars)) {
        rootStyle.setProperty(k, v);
      }
      rootStyle.setProperty('--border', currentTheme.colors.ghost);
    }
  }

  function remapColor(value) {
    const token = DEFAULT_HEX_TO_TOKEN[value];
    if (!token || token === 'white') return value;
    return currentTheme.colors[token] || value;
  }

  function postError(err) {
    const raw = err && typeof err === 'object' && 'message' in err ? err.message : err;
    const msg = String(raw || 'Custom view runtime error').slice(0, 400);
    postToParent({ type: 'forkops:runtime_error', message: msg });
  }

  window.addEventListener('error', (event) => {
    postError(event.error || event.message || 'Custom view runtime error');
  });
  window.addEventListener('unhandledrejection', (event) => {
    postError(event.reason || 'Unhandled promise rejection');
  });

  // Null-safe formatters returning "Unavailable" for null, undefined, or non-finite inputs.
  function commaInt(absInt) {
    const s = String(Math.round(absInt));
    return s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function normalizeZero(n) {
    return Object.is(n, -0) || n === 0 ? 0 : n;
  }

  const MINUS = '−';
  const numFmt = fn => v => {
    const n = toFinite(v);
    return n === null ? 'Unavailable' : fn(normalizeZero(n));
  };
  const fmt = Object.freeze({
    money: numFmt(n => { const r = normalizeZero(Math.round(n)), sym = currencySymbol(); return r < 0 ? `-${sym}${commaInt(-r)}` : `${sym}${commaInt(r)}`; }),
    signedMoney: numFmt(n => { const r = normalizeZero(Math.round(n)), sym = currencySymbol(); return r > 0 ? `+${sym}${commaInt(r)}` : r < 0 ? `-${sym}${commaInt(-r)}` : `${sym}0`; }),
    compactMoney: (v, o) => compactMoney(v, o),
    compactSignedMoney: (v, o) => { const n = toFinite(v); if (n === null) return 'Unavailable'; const z = normalizeZero(n); return (z > 0 ? '+' : '') + compactMoney(z, o); },
    pts: numFmt(n => { const z = normalizeZero(Number(n.toFixed(1))); return `${z > 0 ? '+' : z < 0 ? MINUS : ''}${Math.abs(z).toFixed(1)} pts`; }),
    count: numFmt(n => commaInt(normalizeZero(Math.round(n)))),
    pct: numFmt(n => `${normalizeZero(Number(n.toFixed(1))).toFixed(1)}%`),
    multiple: numFmt(n => `${normalizeZero(Number(n.toFixed(1))).toFixed(1)}x`),
    date(value) {
      if (value instanceof Date) return Number.isFinite(value.getTime()) ? `${value.getUTCDate()} ${MONTHS[value.getUTCMonth()]} ${value.getUTCFullYear()}` : 'Unavailable';
      if (typeof value !== 'string') return 'Unavailable';
      const iso = /^(\d{4})-(\d{2})-(\d{2})(?:$|T)/.exec(value.trim());
      if (!iso) return 'Unavailable';
      const y = +iso[1], m = +iso[2], d = +iso[3];
      if (m < 1 || m > 12 || d < 1 || d > 31) return 'Unavailable';
      const dt = new Date(Date.UTC(y, m - 1, d));
      return (dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d) ? `${d} ${MONTHS[m - 1]} ${y}` : 'Unavailable';
    },
  });

  // Strict SVG geometry allowlist (1:1 parity with dashboard.js).
  // Reads each property once into a fresh frozen snapshot so getter mutations cannot TOCTOU.
  const MAX_CHARTS = 12;
  const MAX_CHOICES = 32;

  function assertText(value, max = 4000) {
    if (typeof value !== 'string' || value.length > max) throw new Error('Invalid starter chart text');
    return value;
  }

  function snapshotShape(shape, allowInteraction = true) {
    if (!shape || typeof shape !== 'object') throw new Error('Invalid starter chart shape');
    const kind = shape.kind;
    const rawAttrs = shape.attrs;
    if (!TAGS.has(kind) || !rawAttrs || typeof rawAttrs !== 'object') {
      throw new Error('Invalid starter chart shape');
    }
    const cleanAttrs = Object.create(null);
    for (const [k, v] of Object.entries(rawAttrs)) {
      const t = typeof v === 'string' ? v.trim() : '';
      if (ATTRS.has(k) && Number.isFinite(v) && v >= -1e5 && v <= 1e5) cleanAttrs[k] = v;
      else if (k === 'opacity' && Number.isFinite(v) && v >= 0 && v <= 1) cleanAttrs[k] = v;
      else if (((k === 'fill' || k === 'stroke') && COLORS.has(v)) || (k === 'stroke-dasharray' && DASH.has(v)) || (k === 'text-anchor' && ANCHORS.has(v))) cleanAttrs[k] = v;
      else if (k === 'class' && typeof v === 'string' && t.split(/\s+/).every(c => SVG_CLASSES.has(c))) cleanAttrs[k] = t;
      else if (k === 'points' && kind === 'polyline' && typeof v === 'string' && v.length <= 16000 && POINTS_RE.test(t)) cleanAttrs[k] = t;
      else if (k === 'd' && kind === 'path' && typeof v === 'string' && v.length <= 2000 && PATH_D_RE.test(t)) cleanAttrs[k] = t;
      else if (k === 'font-weight' && (v === 400 || v === 500 || v === '400' || v === '500')) cleanAttrs[k] = String(v);
      else throw new Error(`Disallowed starter chart attribute: ${k}`);
    }
    const text = shape.text !== undefined ? assertText(shape.text) : undefined;
    const tooltip = shape.tooltip !== undefined ? assertText(shape.tooltip) : undefined;
    const row = shape.row !== undefined ? assertText(String(shape.row)) : undefined;

    let interaction;
    let highlight;
    if (allowInteraction && shape.interaction !== undefined) {
      const rawInteraction = shape.interaction;
      if (!INTERACTIONS.has(rawInteraction) || kind !== 'rect' || !tooltip) {
        throw new Error('Invalid starter chart interaction');
      }
      const rawHighlight = shape.highlight;
      if (!Array.isArray(rawHighlight) || rawHighlight.length > 4) {
        throw new Error('Invalid starter chart highlight');
      }
      interaction = rawInteraction;
      highlight = Object.freeze(rawHighlight.map(item => snapshotShape(item, false)));
      const rawAnchor = shape.anchor;
      if (rawAnchor !== undefined && rawAnchor !== null) {
        snapshotShape({ kind: 'rect', attrs: rawAnchor }, false);
      }
    }

    return Object.freeze({
      kind,
      attrs: Object.freeze(cleanAttrs),
      text,
      tooltip,
      row,
      interaction,
      highlight,
    });
  }

  function snapshotChart(chart, narrow = false) {
    if (!chart || typeof chart !== 'object') throw new Error('Invalid starter chart geometry');
    const width = chart.width;
    const height = chart.height;
    const rawShapes = chart.shapes;
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0
        || !Array.isArray(rawShapes) || rawShapes.length > 2000) {
      throw new Error('Invalid starter chart geometry');
    }
    const copy = {
      width,
      height,
      title: undefined,
      note: undefined,
      value: undefined,
      period: undefined,
      comparison: undefined,
      empty: undefined,
      shapes: Object.freeze(rawShapes.map(shape => snapshotShape(shape, true))),
      narrow: undefined,
    };
    for (const key of ['title', 'note', 'value', 'period', 'comparison', 'empty']) {
      const val = chart[key];
      if (val !== undefined && val !== null) copy[key] = assertText(val);
    }
    const rawNarrow = chart.narrow;
    if (rawNarrow !== undefined) {
      if (narrow) throw new Error('Invalid nested starter chart');
      copy.narrow = snapshotChart(rawNarrow, true);
    }
    return Object.freeze(copy);
  }

  function snapshotCharts(items) {
    if (items === undefined || items === null) return Object.freeze([]);
    if (!Array.isArray(items) || items.length > MAX_CHARTS) {
      throw new Error('Invalid starter charts collection');
    }
    return Object.freeze(items.map(ch => snapshotChart(ch, false)));
  }

  function collectRowDealIds(card, row) {
    const ids = [];
    const seen = new Set();
    if (!row || !Array.isArray(row.evidence)) return ids;
    const recordsMap = card && card.records && typeof card.records === 'object' ? card.records : null;
    for (const group of row.evidence) {
      if (Array.isArray(group.record_ids)) {
        for (const rid of group.record_ids) {
          const rec = recordsMap && Object.prototype.hasOwnProperty.call(recordsMap, rid) ? recordsMap[rid] : null;
          const id = String((rec && (rec.hubspot_id || rec.id)) || rid || '');
          if (id && !seen.has(id)) { seen.add(id); ids.push(id); }
        }
      } else if (Array.isArray(group.records)) {
        for (const rec of group.records) {
          const id = String((rec && (rec.hubspot_id || rec.id)) || '');
          if (id && !seen.has(id)) { seen.add(id); ids.push(id); }
        }
      }
    }
    return ids;
  }

  let latestData = null;
  const listeners = new Set();

  function openRecords(entityType, ids, title) {
    const type = typeof entityType === 'string' && entityType.trim() ? entityType.trim().toLowerCase() : 'deal';
    const raw = Array.isArray(ids) ? ids : [];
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

  function renderStarterChart(containerEl, metricId) {
    if (!containerEl || typeof containerEl.appendChild !== 'function' || typeof containerEl.replaceChildren !== 'function') {
      throw new Error('renderStarterChart requires a valid DOM container element');
    }
    containerEl.replaceChildren();
    const key = typeof metricId === 'string' ? metricId : '';
    const card = latestData?.starter_cards && Object.hasOwn(latestData.starter_cards, key) ? latestData.starter_cards[key] : null;
    if (!card || typeof card !== 'object') {
      containerEl.appendChild(h('p', 'Starter chart unavailable for this metric.', 'fk-chart-empty'));
      return void scheduleResize();
    }

    const wrap = h('section', '', 'fk-starter-card');
    if (card.title) {
      const head = h('div', '', 'fk-card-head');
      head.appendChild(h('span', assertText(card.title), 'fk-card-label'));
      if (card.period_label) head.appendChild(h('span', assertText(card.period_label), 'fk-card-period'));
      wrap.appendChild(head);
    }
    const headline = card.headline ? h('h3', assertText(card.headline), 'fk-card-headline') : null;
    if (headline) wrap.appendChild(headline);

    const rowsById = new Map();
    for (const row of card.table?.rows || []) if (row && typeof row.id === 'string') rowsById.set(row.id, row);

    const baseCharts = snapshotCharts(card.charts);
    let safeChoices = null;
    if (Array.isArray(card.explorer?.choices)) {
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
      if (!Array.isArray(items) || !items.length) {
        if (card.empty) chartsHost.appendChild(h('p', assertText(card.empty), 'fk-chart-empty'));
        return;
      }
      for (const chart of items) {
        const figure = h('figure', '', 'fk-figure');
        if (chart.title) {
          const ch = h('div', '', 'fk-chart-head');
          ch.appendChild(h('strong', chart.title));
          if (chart.period) ch.appendChild(h('span', chart.period, 'fk-card-period'));
          figure.appendChild(ch);
        }
        if (chart.empty) {
          figure.appendChild(h('p', chart.empty, 'fk-chart-empty'));
          chartsHost.appendChild(figure);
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
              for (const item of shape.highlight) highlight.appendChild(makeMark(item));
              if (shape.interaction === 'row' || shape.interaction === 'column') svg.prepend(highlight);
              else svg.appendChild(highlight);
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
            if (shape.interaction) interactive.push(mark); else svg.appendChild(mark);
          }
          svg.append(...interactive);
          figure.appendChild(svg);
        };

        drawSvg(chart, chart.narrow ? 'fk-chart-wide' : '');
        if (chart.narrow) drawSvg(chart.narrow, 'fk-chart-narrow');
        if (chart.note) figure.appendChild(h('figcaption', chart.note, 'fk-figcaption'));
        figure.appendChild(tooltip);
        chartsHost.appendChild(figure);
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
          group.appendChild(btn);
          return { id: c.id, btn };
        });
        controls.appendChild(group);
      } else {
        const sel = h('select', '', 'fk-select', { 'aria-label': card.explorer.label || 'Breakdown' });
        for (const c of safeChoices) {
          const opt = h('option', c.label);
          opt.value = c.id;
          opt.selected = c.id === defaultId;
          sel.appendChild(opt);
        }
        on(sel, 'change', () => { const f = safeChoices.find(c => c.id === sel.value); if (f) applyChoice(f); });
        controls.appendChild(sel);
      }
      wrap.appendChild(controls);
      drawCharts((safeChoices.find(c => c.id === defaultId) || safeChoices[0]).charts);
    } else {
      drawCharts(baseCharts);
    }

    wrap.appendChild(chartsHost);
    if (Array.isArray(card.notes) && card.notes.length) {
      const notes = h('div', '', 'fk-notes');
      for (const note of card.notes) notes.appendChild(h('p', assertText(note)));
      wrap.appendChild(notes);
    }
    containerEl.appendChild(wrap);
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

  const UI_TONES = new Set(['good', 'warn', 'bad', 'neutral']);
  const UI_FMTS = new Set(['money', 'signedMoney', 'pct', 'multiple', 'date']);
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
      box.appendChild(h('p', message || 'No data available.', 'fk-empty-title'));
      if (detail) box.appendChild(h('p', detail, 'fk-empty-detail'));
      containerEl.replaceChildren(box);
      scheduleResize();
      return box;
    },

    section(containerEl, opts = {}) {
      reqEl(containerEl, 'section', 'appendChild');
      const sec = h('section', '', 'fk-section'), head = h('div', '', 'fk-section-head'), titles = h('div', '', 'fk-section-titles');
      if (opts.title) titles.appendChild(h('h2', opts.title, 'fk-section-title'));
      if (opts.subtitle) titles.appendChild(h('p', opts.subtitle, 'fk-section-sub'));
      head.appendChild(titles);
      if (opts.badge) head.appendChild(uiKit.badge(opts.badge, opts.tone));
      const body = h('div', '', 'fk-section-body');
      sec.append(head, body);
      containerEl.appendChild(sec);
      scheduleResize();
      return body;
    },

    kpiStrip(containerEl, items) {
      reqEl(containerEl, 'kpiStrip');
      containerEl.replaceChildren();
      const list = Array.isArray(items) ? items.slice(0, 8) : [];
      if (!list.length) return void uiKit.emptyState(containerEl, 'No KPI metrics available.');
      const strip = h('div', '', 'fk-kpi-strip', { 'data-count': list.length });
      for (const item of list) {
        if (!item || typeof item !== 'object') continue;
        const click = typeof item.onClick === 'function' || (Array.isArray(item.dealIds) && item.dealIds.length > 0);
        const card = h(click ? 'button' : 'div', '', 'fk-kpi fk-tone-' + normalizeTone(item.tone), click ? { type: 'button' } : undefined);
        const valText = item.format ? formatUiValue(item.value, item.format) : (item.value ?? 'Unavailable');
        card.append(h('span', item.label || '', 'fk-kpi-label'), h('strong', valText, 'fk-kpi-value'));
        if (item.delta != null && item.delta !== '') card.appendChild(h('span', item.delta, 'fk-kpi-delta'));
        if (click) on(card, 'click', () => (typeof item.onClick === 'function' ? item.onClick(item) : openDeals(item.dealIds, item.label || 'Source deals')));
        strip.appendChild(card);
      }
      containerEl.appendChild(strip);
      scheduleResize();
    },

    table(containerEl, opts = {}) {
      reqEl(containerEl, 'table');
      containerEl.replaceChildren();
      const rawRows = Array.isArray(opts.rows) ? opts.rows : [];
      const rawCols = Array.isArray(opts.columns) && opts.columns.length
        ? opts.columns
        : (rawRows[0] && typeof rawRows[0] === 'object' ? Object.keys(rawRows[0]).map(k => ({ key: k, label: k })) : []);
      if (!rawCols.length || !rawRows.length) return void uiKit.emptyState(containerEl, opts.emptyText || 'No rows to display.');
      const cols = rawCols.map(c => (typeof c === 'string' ? { key: c, label: c } : c));
      const pageSize = Math.max(5, Math.min(200, Number(opts.pageSize) || 25));
      const state = { sortKey: null, sortDir: 1, term: '', expanded: false };
      const wrap = h('div', '', 'fk-table-block');
      let searchInput = null;
      if (opts.search) {
        const ph = typeof opts.searchPlaceholder === 'string' ? opts.searchPlaceholder : 'Filter rows…';
        searchInput = h('input', '', 'fk-table-search', { type: 'search', placeholder: ph, 'aria-label': ph });
        wrap.appendChild(searchInput);
      }
      const scroll = h('div', '', 'fk-table-scroll'), tbl = h('table', '', 'fk-table'), thead = h('thead'), headRow = h('tr'), thMap = new Map();
      for (const col of cols) {
        const th = h('th', '', col.align === 'left' || col.align === 'right' ? 'fk-align-' + col.align : '', { scope: 'col' });
        const btn = h('button', col.label || col.key, 'fk-sort-btn', { type: 'button' });
        on(btn, 'click', () => {
          if (state.sortKey === col.key) state.sortDir = -state.sortDir; else { state.sortKey = col.key; state.sortDir = 1; }
          renderBody();
        });
        th.appendChild(btn); headRow.appendChild(th); thMap.set(col.key, th);
      }
      thead.appendChild(headRow);
      const tbody = h('tbody');
      tbl.append(thead, tbody); scroll.appendChild(tbl);
      const moreBtn = h('button', '', 'fk-show-more', { type: 'button' });
      moreBtn.hidden = true;
      on(moreBtn, 'click', () => { state.expanded = true; renderBody(); });
      wrap.append(scroll, moreBtn);

      function renderBody() {
        for (const [k, th] of thMap) {
          if (state.sortKey === k) th.setAttribute('aria-sort', state.sortDir === 1 ? 'ascending' : 'descending');
          else th.removeAttribute('aria-sort');
        }
        let rows = state.term
          ? rawRows.filter(r => cols.some(c => String(r?.[c.key] ?? '').toLowerCase().includes(state.term.toLowerCase())))
          : rawRows;
        if (state.sortKey) {
          const sk = state.sortKey;
          rows = [...rows].sort((a, b) => {
            const av = a?.[sk], bv = b?.[sk];
            if (av == null && bv == null) return 0;
            if (av == null) return 1; if (bv == null) return -1;
            const an = toFinite(av), bn = toFinite(bv);
            return (an !== null && bn !== null ? an - bn : String(av).localeCompare(String(bv))) * state.sortDir;
          });
        }
        tbody.replaceChildren();
        for (const row of (state.expanded ? rows : rows.slice(0, pageSize))) {
          const tr = h('tr'), dealId = row && (row.hubspot_id || row.deal_hubspot_id);
          if (typeof opts.onRowClick === 'function' || dealId) {
            tr.className = 'fk-row-clickable'; tr.tabIndex = 0;
            const go = () => (typeof opts.onRowClick === 'function' ? opts.onRowClick(row) : openDeals([dealId], row.dealname || row.name || String(dealId)));
            on(tr, 'click', go);
            on(tr, 'keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } });
          }
          for (const col of cols) tr.appendChild(h('td', formatUiValue(row?.[col.key], col.format), col.align === 'left' || col.align === 'right' ? 'fk-align-' + col.align : ''));
          tbody.appendChild(tr);
        }
        moreBtn.hidden = state.expanded || rows.length <= pageSize;
        if (!moreBtn.hidden) moreBtn.textContent = `Show all ${rows.length} rows`;
        scheduleResize();
      }
      if (searchInput) on(searchInput, 'input', () => { state.term = searchInput.value.trim(); state.expanded = false; renderBody(); });
      containerEl.appendChild(wrap);
      renderBody();
    },

    barChart(containerEl, opts = {}) {
      reqEl(containerEl, 'barChart');
      containerEl.replaceChildren();
      const maxBars = Math.max(1, Math.min(40, Number(opts.maxBars) || 12));
      const items = (Array.isArray(opts.items) ? opts.items.slice(0, maxBars) : []).filter(it => it && typeof it === 'object' && toFinite(it.value) !== null);
      if (!items.length) return void uiKit.emptyState(containerEl, opts.emptyText || 'No numeric values to chart.');
      const maxVal = Math.max(...items.map(it => Math.abs(toFinite(it.value) || 0)), 1e-9);
      const wrap = h('div', '', 'fk-bar-list'), tip = h('p', '', 'fk-tooltip', { role: 'tooltip' });
      for (const item of items) {
        const num = toFinite(item.value) || 0, pct = Math.max(0, Math.min(100, (Math.abs(num) / maxVal) * 100));
        const click = typeof opts.onBarClick === 'function' || (Array.isArray(item.dealIds) && item.dealIds.length > 0);
        const row = h(click ? 'button' : 'div', '', 'fk-bar-row', click ? { type: 'button' } : undefined);
        const track = h('span', '', 'fk-bar-track'), fill = h('span', '', 'fk-bar-fill fk-tone-' + normalizeTone(item.tone || (num < 0 ? 'bad' : 'good')));
        fill.style.width = pct.toFixed(1) + '%'; track.appendChild(fill);
        const valStr = item.display != null ? String(item.display) : formatUiValue(num, opts.format || 'money');
        const barLbl = item.label || 'Unknown';
        row.append(h('span', barLbl, 'fk-bar-label', { title: barLbl }), track, h('span', valStr, 'fk-bar-val'));
        const show = () => { tip.textContent = item.tooltip || `${item.label || 'Unknown'}: ${valStr}`; tip.classList.add('is-visible'); };
        const hide = () => tip.classList.remove('is-visible');
        on(row, 'mouseenter', show); on(row, 'focus', show); on(row, 'mouseleave', hide); on(row, 'blur', hide);
        if (click) on(row, 'click', () => (typeof opts.onBarClick === 'function' ? opts.onBarClick(item) : openDeals(item.dealIds, String(item.label || 'Source deals'))));
        wrap.appendChild(row);
      }
      wrap.appendChild(tip);
      containerEl.appendChild(wrap);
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
      if (!containerEl || typeof containerEl.appendChild !== 'function') {
        throw new Error('forkops.viz requires a valid DOM container element');
      }
      const rawSpec = specOrBlock && typeof specOrBlock === 'object' ? specOrBlock : {};
      const isArrRows = Array.isArray(ctxOrRows);
      const isPlainRowsCtx = !isArrRows && ctxOrRows && typeof ctxOrRows === 'object'
        && Array.isArray(ctxOrRows.rows) && !ctxOrRows.datasets && !ctxOrRows.queries;
      const hasSpecRows = !ctxOrRows && Array.isArray(rawSpec.rows);
      const rawCtx = (!isArrRows && ctxOrRows && typeof ctxOrRows === 'object') ? ctxOrRows : {};

      const baseDatasets = rawCtx.datasets ?? latestData?.datasets ?? latestData?.queries ?? {};
      const baseQueries = rawCtx.queries ?? latestData?.queries ?? latestData?.datasets ?? {};
      let block = rawSpec;
      let datasets = baseDatasets;
      let queries = baseQueries;
      if (isArrRows || isPlainRowsCtx || hasSpecRows) {
        const dsName = rawSpec.dataset || '_inline';
        const inlineDs = isArrRows ? { rows: ctxOrRows } : (isPlainRowsCtx ? {
          rows: ctxOrRows.rows,
          ...(Array.isArray(ctxOrRows.columns) ? { columns: ctxOrRows.columns } : {}),
          ...(Array.isArray(ctxOrRows.column_types) ? { column_types: ctxOrRows.column_types } : {}),
          ...(ctxOrRows.lineage_col ? { lineage_col: ctxOrRows.lineage_col } : {}),
          ...(ctxOrRows.row_count !== undefined ? { row_count: ctxOrRows.row_count } : {}),
          ...(ctxOrRows.truncated !== undefined ? { truncated: ctxOrRows.truncated } : {}),
          ...(ctxOrRows.error !== undefined ? { error: ctxOrRows.error } : {}),
        } : { rows: rawSpec.rows });
        block = { id: rawSpec.id || 'viz', ...rawSpec, dataset: dsName };
        datasets = { ...baseDatasets, [dsName]: inlineDs };
        queries = { ...baseQueries, [dsName]: inlineDs };
      }

      const customDealClick = typeof rawCtx.onDealClick === 'function'
        ? rawCtx.onDealClick
        : (typeof rawSpec.onDealClick === 'function' ? rawSpec.onDealClick : null);

      const mergedCtx = {
        ...rawCtx,
        datasets,
        queries,
        params: rawCtx.params ?? latestData?.params ?? {},
        dealsById: rawCtx.dealsById ?? rawCtx.deals_by_id ?? latestData?.deals_by_id ?? {},
        geoPacks: Object.assign({}, latestData?.geo_packs, runtimeGeoPacks, rawCtx.geoPacks ?? rawCtx.geo_packs),
        theme: rawCtx.theme ?? latestData?.theme ?? currentTheme,
        localControls: rawCtx.localControls !== undefined ? rawCtx.localControls : (latestData?.local_controls ?? []),
        controlState: rawCtx.controlState !== undefined ? rawCtx.controlState : (latestData?.control_state ?? {}),
        crossFilter: rawCtx.crossFilter !== undefined ? rawCtx.crossFilter : (latestData?.cross_filter ?? null),
        onOpenDeals: rawSpec.drilldown === false
          ? undefined
          : (customDealClick
            ? (ids, title) => customDealClick(ids, title)
            : (typeof rawCtx.onOpenDeals === 'function' ? rawCtx.onOpenDeals : (ids, title) => openDeals(ids, title))),
        onOpenLink: typeof rawCtx.onOpenLink === 'function'
          ? rawCtx.onOpenLink
          : (url) => { postToParent({ type: 'forkops:open_link', url }); },
        onLoadGeoPack: typeof rawCtx.onLoadGeoPack === 'function' ? rawCtx.onLoadGeoPack : requestGeoPack,
        onLocalControlChange: (...args) => {
          rawCtx.onLocalControlChange?.(...args);
          scheduleResize();
        },
        onCrossFilterChange: (nextCf, ...rest) => {
          if (typeof rawCtx.onCrossFilterChange === 'function') {
            rawCtx.onCrossFilterChange(nextCf, ...rest);
          } else if (nextCf && typeof nextCf === 'object' && nextCf.field) {
            setCrossFilter(nextCf.field, nextCf.value);
          } else {
            setCrossFilter(null, null);
          }
          scheduleResize();
        },
        onStateChange: (...args) => {
          rawCtx.onStateChange?.(...args);
          scheduleResize();
        },
      };
      if (isBlockRenderer) {
        if (mergedCtx.localControls == null && Array.isArray(rawSpec.local_controls)) {
          mergedCtx.localControls = rawSpec.local_controls;
        }
        if (mergedCtx.controlState == null && rawSpec.control_state && typeof rawSpec.control_state === 'object') {
          mergedCtx.controlState = rawSpec.control_state;
        }
      }
      const res = fn(containerEl, block, mergedCtx);
      scheduleResize();
      return res;
    };
  }

  const vizApi = Object.freeze({
    kpiStrip: wrapViz(kpiStrip),
    geoMap: wrapViz(geoMap),
    funnel: wrapViz(funnel),
    bar: wrapViz(bar),
    line: wrapViz(line),
    area: wrapViz(area),
    waterfall: wrapViz(waterfall),
    heatmap: wrapViz(heatmap),
    scatter: wrapViz(scatter),
    combo: wrapViz(combo),
    distribution: wrapViz(distribution),
    dumbbell: wrapViz(dumbbell),
    table: wrapViz(table),
    callout: wrapViz(callout),
    renderBlock: wrapViz(renderBlock, true),
  });

  const forkopsApi = Object.freeze({
    onData,
    openDeals,
    openRecords,
    setCrossFilter,
    renderStarterChart,
    svg: createSafeSvg,
    fmt,
    ui: uiKit,
    viz: vizApi,
    get theme() {
      return currentTheme;
    },
    get queries() {
      return latestData?.queries || {};
    },
    get datasets() {
      return latestData?.datasets || latestData?.queries || {};
    },
    get raw_datasets() {
      return latestData?.raw_datasets || latestData?.datasets || latestData?.queries || {};
    },
    get cross_filter() {
      return latestData?.cross_filter ?? null;
    },
    get control_state() {
      return latestData?.control_state || {};
    },
    get local_controls() {
      return latestData?.local_controls || [];
    },
    get params() {
      return latestData?.params || {};
    },
    get deals_by_id() {
      return latestData?.deals_by_id || {};
    },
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

  const FORBIDDEN_TAGS = new Set([
    'script',
    'iframe',
    'frame',
    'frameset',
    'object',
    'embed',
    'meta',
    'base',
    'link',
  ]);
  const rawCreateElement = typeof document.createElement === 'function'
    ? document.createElement.bind(document)
    : null;
  let hardened = false;

  function hardenRuntime() {
    if (hardened) return;
    hardened = true;
    const blockMethod = (proto, name) => {
      if (!proto) return;
      try {
        Object.defineProperty(proto, name, {
          value() {
            throw new Error(`Blocked DOM API: ${name}`);
          },
          writable: false,
          configurable: false,
        });
      } catch {
        // Ignore non-configurable host descriptors in test shims.
      }
    };
    const blockAccessor = (proto, name) => {
      if (!proto) return;
      try {
        Object.defineProperty(proto, name, {
          get() {
            return undefined;
          },
          set() {
            throw new Error(`Blocked DOM API: ${name}`);
          },
          configurable: false,
        });
      } catch {
        // Ignore non-configurable host descriptors in test shims.
      }
    };
    try {
      if (typeof Document !== 'undefined' && Document.prototype) {
        const origCE = Document.prototype.createElement;
        const origCENS = Document.prototype.createElementNS;
        if (typeof origCE === 'function') {
          Object.defineProperty(Document.prototype, 'createElement', {
            value(tag, opts) {
              const s = String(tag ?? '');
              const norm = s.trim().toLowerCase();
              if (FORBIDDEN_TAGS.has(norm)) throw new Error(`Blocked element tag: ${norm}`);
              return arguments.length > 1
                ? origCE.call(this || document, s, opts)
                : origCE.call(this || document, s);
            },
            writable: false,
            configurable: false,
          });
        }
        if (typeof origCENS === 'function') {
          Object.defineProperty(Document.prototype, 'createElementNS', {
            value(ns, qname, opts) {
              const nsVal = ns == null ? null : String(ns);
              const s = String(qname ?? '');
              const local = s.trim().toLowerCase().split(':').pop();
              if (FORBIDDEN_TAGS.has(local)) throw new Error(`Blocked element tag: ${local}`);
              return arguments.length > 2
                ? origCENS.call(this || document, nsVal, s, opts)
                : origCENS.call(this || document, nsVal, s);
            },
            writable: false,
            configurable: false,
          });
        }
        for (const m of ['write', 'writeln', 'open', 'parseHTMLUnsafe']) {
          blockMethod(Document.prototype, m);
        }
        blockMethod(Document, 'parseHTMLUnsafe');
      }
      if (typeof Range !== 'undefined') blockMethod(Range.prototype, 'createContextualFragment');
      if (typeof DOMImplementation !== 'undefined') blockMethod(DOMImplementation.prototype, 'createHTMLDocument');
      if (typeof Element !== 'undefined') {
        blockMethod(Element.prototype, 'insertAdjacentHTML');
        blockMethod(Element.prototype, 'setHTMLUnsafe');
        blockAccessor(Element.prototype, 'outerHTML');
      }
      if (typeof ShadowRoot !== 'undefined') blockMethod(ShadowRoot.prototype, 'setHTMLUnsafe');
      if (typeof Node !== 'undefined') blockMethod(Node.prototype, 'getRootNode');
      if (typeof HTMLIFrameElement !== 'undefined') {
        for (const k of ['srcdoc', 'contentWindow', 'contentDocument']) {
          blockAccessor(HTMLIFrameElement.prototype, k);
        }
        blockMethod(HTMLIFrameElement.prototype, 'getSVGDocument');
      }
      if (typeof UIEvent !== 'undefined') blockAccessor(UIEvent.prototype, 'view');
      for (const g of ['DOMParser', 'Reflect']) {
        try {
          if (g in window) {
            Object.defineProperty(window, g, {
              value: undefined,
              writable: false,
              configurable: false,
            });
          }
        } catch {
          // Ignore non-configurable globals in test shims.
        }
      }
    } catch {
      // Ignore partial environment errors in non-browser DOM shims.
    }
  }

  const URI_ATTRS = new Set('href xlink:href src action formaction poster background cite data'.split(' '));
  const ED_KINDS = new Set('bar line area funnel heatmap waterfall scatter combo kpi_strip geo_map table callout distribution dumbbell'.split(' '));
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
  const pList = s => { const t = (s || '').trim(); if (!t) return; if (t[0] === '[') { const a = pJson(t); return Array.isArray(a) ? a.map(x => String(x).trim()).filter(Boolean) : undefined; } return t.split(',').map(x => x.trim()).filter(Boolean); };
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
    const z = normalizeZero(n);
    if (f === 'currency' || f === 'money') return dec === null ? fmt.money(z) : (z < 0 ? '-' : '') + currencySymbol() + locFix(Math.abs(z), dec);
    if (f === 'signed_money' || f === 'signedmoney') return dec === null ? fmt.signedMoney(z) : (z > 0 ? '+' : z < 0 ? '-' : '') + currencySymbol() + locFix(Math.abs(z), dec);
    if (f === 'compact_money' || f === 'compactmoney' || f === 'compact') {
      const sym = f !== 'compact' || inf === 'money' ? currencySymbol() : '';
      if (sym && dec === null) return compactMoney(z);
      if (!sym && dec === null) {
        const a = Math.abs(z);
        return a >= 1e3 && a < 1e4 ? (z < 0 ? MINUS : '') + (Math.round(a / 100) / 10).toFixed(1).replace(/\.0$/, '') + 'K' : formatTick(z, 'number');
      }
      const a = Math.abs(z), sg = z < 0 ? MINUS : '';
      if (a < (sym ? 1e4 : 1e3)) return sg + sym + locFix(a, dec);
      for (const [dv, sf] of [[1e3, 'K'], [1e6, 'M'], [1e9, 'B']]) {
        const x = a / dv;
        if (x < 1e3 || sf === 'B') return sg + sym + (Math.round((x + Number.EPSILON) * 10 ** dec) / 10 ** dec).toFixed(dec) + sf;
      }
    }
    if (f === 'percent' || f === 'pct') return fixZ(z, dec ?? 1) + '%';
    if (f === 'pts') { const d = dec ?? 1, v = normalizeZero(Number(z.toFixed(d))); return `${v > 0 ? '+' : v < 0 ? MINUS : ''}${Math.abs(v).toFixed(d)} pts`; }
    if (f === 'multiple') return fixZ(z, dec ?? 1) + 'x';
    if (f === 'days') return commaInt(Math.round(z)) + 'd';
    if (f === 'integer' || f === 'int' || f === 'count') { const r = normalizeZero(Math.round(z)); return r < 0 ? `-${commaInt(-r)}` : commaInt(r); }
    if (f === 'number') return dec !== null ? locFix(z, dec) : formatValue(z, 'number');
    const out = formatValue(raw, ED_FMT[f] || fn);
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
        else if (Array.isArray(m.rows)) { const rs = fWh(applyLocalControls({}, m.rows, data.local_controls, data.control_state).rows); row = rIdx !== null ? rs[rIdx] ?? null : null; }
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
    if (!ids.length && sCard && typeof row?.id === 'string' && Array.isArray(sCard.table?.rows)) {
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
      if (cfg && typeof cfg === 'object' && !Array.isArray(cfg)) Object.assign(blk, cfg);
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
        if (Array.isArray(arr)) {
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
        if (t[0] === '{') { const o = pJson(t); if (o && typeof o === 'object' && !Array.isArray(o)) blk.sort = o; }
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
      } else if (!Array.isArray(blk.filter_by) && data.cross_filter?.field) {
        const cff = data.cross_filter.field;
        if (blk.cross_filter?.field !== cff && (!data.cross_filter.blockId || blk.id !== data.cross_filter.blockId) && blk.dataset
          && normalizeDataset(data.datasets?.[blk.dataset] ?? data.queries?.[blk.dataset]).rows.some(r => r && Object.hasOwn(r, cff))) {
          blk.filter_by = [cff];
        }
      }
      if (kind === 'callout' && blk.template === undefined) blk.template = at.template ?? st.innerText ?? '';
      if (kind === 'kpi_strip' && at.items) { const it = pJson(at.items); if (Array.isArray(it)) blk.items = it; }
      node.replaceChildren();
      if (!ED_KINDS.has(kind)) node.appendChild(h('div', `Unsupported visualization kind: ${kind || 'unknown'}`, 'fv-empty'));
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
          document.body.appendChild(scriptEl);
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
        local_controls: Array.isArray(msg.local_controls) ? msg.local_controls : [],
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
