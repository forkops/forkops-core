// Lossless transport decoding and strict schema validation for Package v2 Wave 4 payloads.
import { COLOR_TOKENS, HEX_RE } from './design-system/theme.js';
import { isArr } from './shared/dom.js';
import {
  gunzipBase64Json,
  hasControlChar,
  isPlainObject,
  safeLogoDataUri,
} from './shared/format.js';

const MAX_ENCODED = 4_000_000;
const MAX_DECODED = 30_000_000;
const MAX_VIEWS = 24;
const MAX_OUTPUTS = 24;
const PARAM_TYPES = new Set(['string', 'number', 'boolean', 'date', 'period']);
const CITATION_RE = /^[a-z][a-z0-9_]{0,127}@v[1-9][0-9]{0,30}$/;

export { safeLogoDataUri };

const str = (v, fb = '') => (typeof v === 'string' ? v : fb);
const strNe = (v, fb = null) => (typeof v === 'string' && v ? v : fb);
const numFin = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const objOr = (v, fb = {}) => (isPlainObject(v) ? v : fb);

export function normalizeThemePayload(raw) {
  if (!isPlainObject(raw)) return null;
  const rawColors = objOr(raw.colors), colors = {}, cssVars = {};
  for (const t of COLOR_TOKENS) {
    if (typeof rawColors[t] === 'string' && HEX_RE.test(rawColors[t])) {
      colors[t] = rawColors[t].toLowerCase();
      cssVars['--' + t] = colors[t];
    }
  }
  const cleanText = (val, max) => {
    if (typeof val !== 'string' || hasControlChar(val)) return null;
    const t = val.trim();
    return t && t.length <= max ? t : null;
  };
  return {
    preset: typeof raw.preset === 'string' && raw.preset.length <= 32 ? raw.preset : 'forkops',
    colors, css_vars: cssVars,
    brand_name: cleanText(raw.brand_name, 64),
    subtitle: cleanText(raw.subtitle, 120),
    logo_data_uri: safeLogoDataUri(raw.logo_data_uri),
  };
}

export async function unpackPackageV2Payload(meta) {
  if (!isPlainObject(meta)) throw new Error('Missing package metadata');
  const raw = meta.package_v2_payload;
  if (!isPlainObject(raw)) throw new Error('Missing package_v2_payload');
  let decoded = raw;
  if (raw.schema_version !== 2) {
    if (raw.encoding !== 'gzip+base64' || typeof raw.data !== 'string' || raw.data.length > MAX_ENCODED) {
      throw new Error('Invalid package_v2_payload encoding');
    }
    decoded = await gunzipBase64Json(raw.data, MAX_DECODED, 'Package payload too large');
  }
  return validatePackageV2Payload(decoded);
}

export function validatePackageV2Payload(data) {
  if (!isPlainObject(data) || data.schema_version !== 2) throw new Error('Invalid Package v2 schema_version');
  const pkg = data.package;
  if (!isPlainObject(pkg) || !strNe(pkg.name) || !strNe(pkg.title) || !strNe(pkg.version) || typeof pkg.citation !== 'string') {
    throw new Error('Invalid package header metadata');
  }
  const hasBaseDashboard = isPlainObject(data.base_dashboard);
  const extendsVal = typeof data.extends === 'string' && CITATION_RE.test(data.extends) ? data.extends : null;
  const minViews = (hasBaseDashboard || extendsVal !== null) ? 0 : 1;
  if (!isArr(data.views) || data.views.length < minViews || data.views.length > MAX_VIEWS) {
    throw new Error(minViews === 0 ? `Package v2 supports 0-${MAX_VIEWS} views when extending a base package` : `Package v2 requires 1-${MAX_VIEWS} views`);
  }
  const isOwnerLive = str(pkg.role, 'member') === 'owner' && !Boolean(pkg.preview);
  const seenViewIds = new Set(), strArr = a => (isArr(a) ? a.filter(x => strNe(x)) : null);
  const views = data.views.map(v => {
    if (!isPlainObject(v) || !strNe(v.id) || seenViewIds.has(v.id) || !strNe(v.title)) throw new Error('Invalid view definition');
    seenViewIds.add(v.id);
    const mode = v.mode === 'blocks' || v.mode === 'sandbox' || v.mode === 'editorial'
      ? v.mode
      : (isArr(v.blocks) ? 'blocks' : 'sandbox');
    const out = {
      id: v.id, title: v.title,
      mode,
      html: str(v.html), css: str(v.css), js: mode === 'editorial' ? '' : str(v.js),
    };
    if (isArr(v.blocks)) out.blocks = v.blocks;
    if (isArr(v.local_controls)) out.local_controls = v.local_controls;
    if (isPlainObject(v.datasets)) out.datasets = v.datasets;
    else if (isArr(v.datasets)) out.datasets = strArr(v.datasets);
    if (isArr(v.query_refs)) out.query_refs = strArr(v.query_refs);
    if (v.custom_view_js_disabled === true) out.custom_view_js_disabled = true;
    if (isArr(v.params)) out.params = strArr(v.params);
    if (isArr(v.geo_packs)) out.geo_packs = strArr(v.geo_packs);
    if (v.collapsible !== undefined) out.collapsible = Boolean(v.collapsible);
    if (v.hidden === true) out.hidden = true;
    if (isOwnerLive && isPlainObject(v.health)) out.health = v.health;
    return out;
  });

  const paramsSchema = [];
  if (data.params_schema != null) {
    if (!isArr(data.params_schema) || data.params_schema.length > 16) throw new Error('Invalid params_schema');
    for (const item of data.params_schema) {
      if (!isPlainObject(item) || !strNe(item.name) || typeof item.label !== 'string' || !PARAM_TYPES.has(item.type)) {
        throw new Error('Invalid param schema entry');
      }
      paramsSchema.push({
        name: item.name, label: item.label, type: item.type,
        default: item.default ?? null, value: item.value ?? item.default ?? null,
        options: isArr(item.options) ? item.options.filter(o => isPlainObject(o) && o.value !== undefined).map(o => ({ value: String(o.value), label: typeof o.label === 'string' ? o.label : String(o.value) })) : null,
        scope: item.scope === 'view' ? 'view' : 'global',
        views: strArr(item.views),
      });
    }
  }

  const visibleViews = views.filter(v => v.hidden !== true);
  const visibleViewIds = new Set(visibleViews.map(v => v.id));
  const hasComposablePulse = views.some(v => v.id === 'sales_analytics' && v.mode === 'blocks');
  const hasImplicitBase = hasBaseDashboard && !hasComposablePulse;
  const flatBaseTabs = data.flat_base_tabs === true && hasImplicitBase;
  const baseSlotIds = flatBaseTabs && isArr(data.base_dashboard?.template?.slots)
    ? data.base_dashboard.template.slots.map(s => s?.metric).filter(m => strNe(m)) : [];
  let activeView;
  if (flatBaseTabs && typeof pkg.active_view === 'string' && baseSlotIds.includes(pkg.active_view)) activeView = pkg.active_view;
  else if (!flatBaseTabs && hasImplicitBase && pkg.active_view === 'sales_analytics') activeView = 'sales_analytics';
  else if (typeof pkg.active_view === 'string' && visibleViewIds.has(pkg.active_view)) activeView = pkg.active_view;
  else activeView = flatBaseTabs && baseSlotIds.length ? baseSlotIds[0] : (hasImplicitBase ? 'sales_analytics' : (visibleViews[0]?.id || views[0]?.id || null));

  let selection = null;
  if (isPlainObject(data.selection)) {
    const cleanSel = {};
    if (typeof data.selection.period === 'string' && data.selection.period.trim()) cleanSel.period = data.selection.period.trim();
    if (['month', 'quarter', 'year'].includes(data.selection.compare)) cleanSel.compare = data.selection.compare;
    if (typeof data.selection.as_of === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(data.selection.as_of)) cleanSel.as_of = data.selection.as_of;
    if (Object.keys(cleanSel).length) selection = cleanSel;
  }

  const mapList = (raw, max, fn) => isArr(raw) ? raw.filter(x => isPlainObject(x) && strNe(x.id) && strNe(x.title)).slice(0, max).map(fn) : [];
  const workflows = mapList(data.workflows, 12, w => ({ id: w.id, title: w.title, description: str(w.description), output_format: str(w.output_format, 'brief') }));
  const outputs = isArr(data.outputs) ? data.outputs.filter(o => isPlainObject(o) && strNe(o.id)).slice(0, MAX_OUTPUTS) : [];
  const scenarios = mapList(data.scenarios, 8, s => ({ id: s.id, title: s.title, description: str(s.description) }));

  let draft = null;
  if (isPlainObject(data.draft) && data.draft.is_draft === true) {
    const rawDiff = isPlainObject(data.draft.diff) ? data.draft.diff : null;
    draft = {
      is_draft: true, base_version: str(data.draft.base_version), note: str(data.draft.note, null),
      diff: rawDiff ? { changed: Boolean(rawDiff.changed), summary: str(rawDiff.summary), changes: isArr(rawDiff.changes) ? rawDiff.changes.slice(0, 50) : [] } : null,
      updated_at: str(data.draft.updated_at, null),
    };
  }

  const queries = isPlainObject(data.queries) && Object.keys(data.queries).length ? data.queries : objOr(data.datasets);
  const datasets = isPlainObject(data.datasets) ? data.datasets : queries;

  const sp = isPlainObject(data.semantic_profile) ? {
    currency_code: typeof data.semantic_profile.currency_code === 'string' && /^[A-Za-z]{3}$/.test(data.semantic_profile.currency_code.trim())
      ? data.semantic_profile.currency_code.trim().toUpperCase() : null,
    fiscal_year_start_month: Number.isInteger(data.semantic_profile.fiscal_year_start_month) && data.semantic_profile.fiscal_year_start_month >= 1 && data.semantic_profile.fiscal_year_start_month <= 12
      ? data.semantic_profile.fiscal_year_start_month : 2,
  } : null;

  const rawStarterCards = objOr(data.starter_cards);
  const starterCards = hasBaseDashboard && isPlainObject(data.base_dashboard.cards)
    ? { ...data.base_dashboard.cards, ...rawStarterCards }
    : rawStarterCards;

  return {
    schema_version: 2,
    package: {
      name: pkg.name, title: pkg.title, summary: str(pkg.summary), version: pkg.version,
      parent: str(pkg.parent, null), citation: pkg.citation, role: str(pkg.role, 'member'),
      preview: Boolean(pkg.preview), manage_enabled: pkg.manage_enabled === true, active_view: activeView,
      ...(pkg.pinned_version === true ? { pinned_version: true } : {}),
    },
    view_id: strNe(data.view_id), as_of: str(data.as_of), freshness: objOr(data.freshness),
    is_demo: Boolean(data.is_demo), demo_public: Boolean(data.demo_public),
    pipeline_id: str(data.pipeline_id, null), pipeline_label: str(data.pipeline_label, null),
    semantic_profile: sp,
    params_schema: paramsSchema, params: objOr(data.params),
    starter_metrics: objOr(data.starter_metrics), starter_cards: starterCards,
    datasets, queries, deals_by_id: objOr(data.deals_by_id),
    deals_truncated: Boolean(data.deals_truncated), deal_count: numFin(data.deal_count),
    geo_packs: objOr(data.geo_packs), cache_hit: Boolean(data.cache_hit), execution_ms: numFin(data.execution_ms),
    views, outputs, workflows, scenarios, active_scenario: strNe(data.active_scenario),
    diagnostics: objOr(data.diagnostics, null), headline: strNe(data.headline),
    draft, extends: extendsVal, flat_base_tabs: flatBaseTabs,
    ...(data.stock_views_modified === true ? { stock_views_modified: true } : {}),
    ...(data.custom_view_js_disabled === true ? { custom_view_js_disabled: true } : {}),
    base_views: isOwnerLive && isPlainObject(data.base_views) ? data.base_views : null,
    base_dashboard: hasBaseDashboard ? data.base_dashboard : null, selection,
    theme: normalizeThemePayload(data.theme),
    ...(isOwnerLive && isPlainObject(data.health) ? { health: data.health } : {}),
    ...(isOwnerLive && isPlainObject(data.recent_edit) ? { recent_edit: data.recent_edit } : {}),
  };
}
