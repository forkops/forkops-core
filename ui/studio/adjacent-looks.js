// ForkOps Wave 7 — Zero-dependency Adjacent Looks Engine & RevOps Starter Recipes.
// Used exclusively by forkops.ai Web Studio (NOT imported by MCP App bundles — 0 B MCP cost).
// Maintains 1:1 parity with Python packages/revenue_pulse/base_datasets.py & packages/package_v2.py.

const LINEAGE_COLS = new Set(['deal_ids', 'lineage', 'hubspot_id', 'deal_id']);
const NUMERIC_TYPE_RE = /int|num|dec|double|real|float/i;
const DATE_TYPE_RE = /date|time/i;
const BOOL_TYPE_RE = /bool/i;
const ARRAY_TYPE_RE = /\[\]|array|json/i;
const GEO_COL_RE = /^(state|state_code|region|country|country_code|territory|geo|geo_code|province)$/i;
const TIME_COL_RE = /^(day|date|week|month|quarter|fiscal_quarter|fiscal_month|period|year|closedate|createdate)$/i;

const CHART_KINDS = new Set([
  'bar', 'line', 'area', 'combo', 'waterfall', 'funnel',
  'heatmap', 'scatter', 'distribution', 'dumbbell', 'geo_map',
]);
const SHOW_VALUES_KINDS = new Set([
  'bar', 'line', 'area', 'waterfall', 'funnel', 'heatmap', 'combo', 'dumbbell',
]);
const NUMBER_FORMAT_KINDS = new Set([
  'bar', 'line', 'area', 'waterfall', 'funnel', 'heatmap',
  'scatter', 'combo', 'distribution', 'dumbbell', 'geo_map', 'kpi_strip', 'table',
]);
const STANDARD_SORT_KINDS = new Set(['bar', 'funnel', 'heatmap', 'table']);
const UNIVERSAL_KEYS = new Set([
  'id', 'kind', 'span', 'title', 'subtitle', 'dataset', 'filter_by', 'cross_filter',
  'deal_ids_col', 'min_sample', 'collapsible', 'default_collapsed', 'hidden', 'density',
]);

export const BASE_DATASET_SCHEMAS = Object.freeze({
  'base:pacing': Object.freeze({
    id: 'base:pacing',
    metric: 'pacing',
    title: 'Bookings Pacing',
    lineage_col: 'deal_ids',
    columns: Object.freeze([
      Object.freeze({ name: 'day', type: 'integer', label: 'Day' }),
      Object.freeze({ name: 'date', type: 'date', label: 'Date' }),
      Object.freeze({ name: 'days_remaining', type: 'integer', label: 'Days Remaining' }),
      Object.freeze({ name: 'bookings', type: 'numeric', label: 'Bookings', format: 'compactMoney' }),
      Object.freeze({ name: 'won_count', type: 'integer', label: 'Won Deals', format: 'count' }),
      Object.freeze({ name: 'prior_quarter_bookings', type: 'numeric', label: 'Prior Quarter', format: 'compactMoney' }),
      Object.freeze({ name: 'prior_year_bookings', type: 'numeric', label: 'Prior Year', format: 'compactMoney' }),
      Object.freeze({ name: 'plan_target', type: 'numeric', label: 'Plan Target', format: 'compactMoney' }),
      Object.freeze({ name: 'deal_ids', type: 'text[]', label: 'Deal IDs' }),
    ]),
    default_promotion: Object.freeze({
      kind: 'area',
      dataset: 'base:pacing',
      x: 'day',
      y: 'bookings',
      benchmark_col: 'prior_quarter_bookings',
      format: 'compactMoney',
      deal_ids_col: 'deal_ids',
    }),
    table_columns: Object.freeze([
      Object.freeze({ field: 'day', label: 'Day', format: 'integer', align: 'right' }),
      Object.freeze({ field: 'date', label: 'Date', format: 'date' }),
      Object.freeze({ field: 'bookings', label: 'Bookings', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'prior_quarter_bookings', label: 'Prior Qtr', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'plan_target', label: 'Plan Target', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'won_count', label: 'Won Deals', format: 'count', align: 'right' }),
    ]),
  }),

  'base:pipeline_movement': Object.freeze({
    id: 'base:pipeline_movement',
    metric: 'pipeline_movement',
    title: 'Pipeline Movement',
    lineage_col: 'deal_ids',
    columns: Object.freeze([
      Object.freeze({ name: 'key', type: 'text', label: 'Key' }),
      Object.freeze({ name: 'label', type: 'text', label: 'Step' }),
      Object.freeze({ name: 'kind', type: 'text', label: 'Kind' }),
      Object.freeze({ name: 'waterfall_type', type: 'text', label: 'Waterfall Type' }),
      Object.freeze({ name: 'amount', type: 'numeric', label: 'Amount', format: 'compactMoney' }),
      Object.freeze({ name: 'signed_amount', type: 'numeric', label: 'Signed Amount', format: 'compactSignedMoney' }),
      Object.freeze({ name: 'count', type: 'integer', label: 'Deals', format: 'count' }),
      Object.freeze({ name: 'running_start', type: 'numeric', label: 'Running Start', format: 'compactMoney' }),
      Object.freeze({ name: 'running_end', type: 'numeric', label: 'Running End', format: 'compactMoney' }),
      Object.freeze({ name: 'deal_ids', type: 'text[]', label: 'Deal IDs' }),
    ]),
    default_promotion: Object.freeze({
      kind: 'waterfall',
      dataset: 'base:pipeline_movement',
      step_col: 'label',
      value_col: 'signed_amount',
      type_col: 'waterfall_type',
      tooltip_cols: Object.freeze(['count']),
      format: 'compactMoney',
      deal_ids_col: 'deal_ids',
    }),
    table_columns: Object.freeze([
      Object.freeze({ field: 'label', label: 'Movement' }),
      Object.freeze({ field: 'signed_amount', label: 'Change', format: 'compactSignedMoney', align: 'right' }),
      Object.freeze({ field: 'count', label: 'Deals', format: 'count', align: 'right' }),
      Object.freeze({ field: 'running_end', label: 'Ending Pipeline', format: 'compactMoney', align: 'right' }),
    ]),
  }),

  'base:coverage': Object.freeze({
    id: 'base:coverage',
    metric: 'coverage',
    title: 'Pipeline Coverage',
    lineage_col: 'deal_ids',
    columns: Object.freeze([
      Object.freeze({ name: 'rep', type: 'text', label: 'Rep' }),
      Object.freeze({ name: 'name', type: 'text', label: 'Name' }),
      Object.freeze({ name: 'scope', type: 'text', label: 'Scope' }),
      Object.freeze({ name: 'quota', type: 'numeric', label: 'Quota', format: 'compactMoney' }),
      Object.freeze({ name: 'closed_won_to_date', type: 'numeric', label: 'Closed Won', format: 'compactMoney' }),
      Object.freeze({ name: 'remaining_quota', type: 'numeric', label: 'Remaining Quota', format: 'compactMoney' }),
      Object.freeze({ name: 'open_pipeline', type: 'numeric', label: 'Open Pipeline', format: 'compactMoney' }),
      Object.freeze({ name: 'coverage', type: 'numeric', label: 'Coverage', format: 'multiple' }),
      Object.freeze({ name: 'comparison_coverage', type: 'numeric', label: 'Prior Coverage', format: 'multiple' }),
      Object.freeze({ name: 'coverage_delta', type: 'numeric', label: 'Coverage Delta', format: 'multiple' }),
      Object.freeze({ name: 'implied_attainment_pct', type: 'numeric', label: 'Implied Attainment', format: 'pct' }),
      Object.freeze({ name: 'status', type: 'text', label: 'Status' }),
      Object.freeze({ name: 'deal_ids', type: 'text[]', label: 'Deal IDs' }),
    ]),
    default_promotion: Object.freeze({
      kind: 'bar',
      dataset: 'base:coverage',
      x: 'name',
      y: 'coverage',
      orientation: 'horizontal',
      target: 3.0,
      format: 'multiple',
      tooltip_cols: Object.freeze(['open_pipeline', 'remaining_quota']),
      deal_ids_col: 'deal_ids',
    }),
    table_columns: Object.freeze([
      Object.freeze({ field: 'name', label: 'Rep' }),
      Object.freeze({ field: 'coverage', label: 'Coverage', format: 'multiple', align: 'right' }),
      Object.freeze({ field: 'open_pipeline', label: 'Open Pipeline', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'remaining_quota', label: 'Remaining Quota', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'implied_attainment_pct', label: 'Implied Att.', format: 'pct', align: 'right' }),
      Object.freeze({ field: 'status', label: 'Status', format: 'badge' }),
    ]),
  }),

  'base:sales_trends': Object.freeze({
    id: 'base:sales_trends',
    metric: 'sales_trends',
    title: 'Sales Cycle & Deal Size',
    lineage_col: 'deal_ids',
    columns: Object.freeze([
      Object.freeze({ name: 'quarter', type: 'text', label: 'Quarter' }),
      Object.freeze({ name: 'start', type: 'date', label: 'Quarter Start' }),
      Object.freeze({ name: 'end', type: 'date', label: 'Quarter End' }),
      Object.freeze({ name: 'quarter_to_date', type: 'boolean', label: 'QTD' }),
      Object.freeze({ name: 'won_count', type: 'integer', label: 'Won Deals', format: 'count' }),
      Object.freeze({ name: 'won_amount', type: 'numeric', label: 'Won Revenue', format: 'compactMoney' }),
      Object.freeze({ name: 'average_deal_size', type: 'numeric', label: 'Avg Deal Size', format: 'compactMoney' }),
      Object.freeze({ name: 'median_deal_size', type: 'numeric', label: 'Median Deal Size', format: 'compactMoney' }),
      Object.freeze({ name: 'median_cycle_days', type: 'numeric', label: 'Median Cycle (d)', format: 'days' }),
      Object.freeze({ name: 'deal_ids', type: 'text[]', label: 'Deal IDs' }),
    ]),
    default_promotion: Object.freeze({
      kind: 'combo',
      dataset: 'base:sales_trends',
      x: 'quarter',
      bar_y: 'average_deal_size',
      line_y: 'median_cycle_days',
      y_label: 'Avg Deal Size',
      y2_label: 'Median Cycle (d)',
      tooltip_cols: Object.freeze(['won_count', 'won_amount']),
      deal_ids_col: 'deal_ids',
    }),
    table_columns: Object.freeze([
      Object.freeze({ field: 'quarter', label: 'Quarter' }),
      Object.freeze({ field: 'won_amount', label: 'Won Revenue', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'won_count', label: 'Won Deals', format: 'count', align: 'right' }),
      Object.freeze({ field: 'average_deal_size', label: 'Avg Deal Size', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'median_cycle_days', label: 'Median Cycle', format: 'days', align: 'right' }),
    ]),
  }),

  'base:where_we_win': Object.freeze({
    id: 'base:where_we_win',
    metric: 'where_we_win',
    title: 'Where We Win',
    lineage_col: 'deal_ids',
    columns: Object.freeze([
      Object.freeze({ name: 'dimension', type: 'text', label: 'Dimension' }),
      Object.freeze({ name: 'value', type: 'text', label: 'Segment' }),
      Object.freeze({ name: 'closed_count', type: 'integer', label: 'Closed Deals', format: 'count' }),
      Object.freeze({ name: 'won_count', type: 'integer', label: 'Won Deals', format: 'count' }),
      Object.freeze({ name: 'won_amount', type: 'numeric', label: 'Won Revenue', format: 'compactMoney' }),
      Object.freeze({ name: 'win_rate_pct', type: 'numeric', label: 'Win Rate', format: 'pct' }),
      Object.freeze({ name: 'dollar_win_rate_pct', type: 'numeric', label: 'Dollar Win Rate', format: 'pct' }),
      Object.freeze({ name: 'share_of_won_pct', type: 'numeric', label: 'Share of Won', format: 'pct' }),
      Object.freeze({ name: 'average_deal_size', type: 'numeric', label: 'Avg Deal Size', format: 'compactMoney' }),
      Object.freeze({ name: 'median_cycle_days', type: 'numeric', label: 'Median Cycle (d)', format: 'days' }),
      Object.freeze({ name: 'open_amount', type: 'numeric', label: 'Open Pipeline', format: 'compactMoney' }),
      Object.freeze({ name: 'open_count', type: 'integer', label: 'Open Deals', format: 'count' }),
      Object.freeze({ name: 'win_rate_delta_pts', type: 'numeric', label: 'Win Rate Delta', format: 'pts' }),
      Object.freeze({ name: 'deal_ids', type: 'text[]', label: 'Deal IDs' }),
    ]),
    default_promotion: Object.freeze({
      kind: 'bar',
      dataset: 'base:where_we_win',
      x: 'value',
      y: 'win_rate_pct',
      orientation: 'horizontal',
      format: 'pct',
      tooltip_cols: Object.freeze(['won_count', 'closed_count', 'won_amount']),
      deal_ids_col: 'deal_ids',
    }),
    table_columns: Object.freeze([
      Object.freeze({ field: 'value', label: 'Segment' }),
      Object.freeze({ field: 'win_rate_pct', label: 'Win Rate', format: 'pct', align: 'right' }),
      Object.freeze({ field: 'won_amount', label: 'Won Revenue', format: 'compactMoney', align: 'right' }),
      Object.freeze({ field: 'won_count', label: 'Won', format: 'count', align: 'right' }),
      Object.freeze({ field: 'closed_count', label: 'Closed', format: 'count', align: 'right' }),
      Object.freeze({ field: 'average_deal_size', label: 'Avg Deal Size', format: 'compactMoney', align: 'right' }),
    ]),
  }),
});

export const STARTER_RECIPES = /* @__PURE__ */ (() => Object.freeze([
  // Zero-SQL canonical Revenue Pulse base:* blocks
  Object.freeze({
    id: 'base_pacing_area',
    scope: 'block',
    category: 'Revenue Pulse (Base)',
    title: 'Bookings Pacing Curve',
    description: 'Cumulative bookings vs. prior quarter benchmark from base:pacing (zero SQL).',
    kind: 'area',
    requiresBase: true,
    block: Object.freeze({
      id: 'pacing_curve',
      kind: 'area',
      span: 12,
      title: 'Bookings Pacing vs. Prior Quarter',
      dataset: 'base:pacing',
      x: 'day',
      y: 'bookings',
      benchmark_col: 'prior_quarter_bookings',
      format: 'compactMoney',
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'base_pipeline_bridge',
    scope: 'block',
    category: 'Revenue Pulse (Base)',
    title: 'Pipeline Movement Bridge',
    description: 'Waterfall bridge of starting, created, won, lost, and ending pipeline.',
    kind: 'waterfall',
    requiresBase: true,
    block: Object.freeze({
      id: 'pipeline_bridge',
      kind: 'waterfall',
      span: 12,
      title: 'Pipeline Movement Bridge',
      dataset: 'base:pipeline_movement',
      step_col: 'label',
      value_col: 'signed_amount',
      type_col: 'waterfall_type',
      tooltip_cols: Object.freeze(['count']),
      format: 'compactMoney',
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'base_rep_coverage',
    scope: 'block',
    category: 'Revenue Pulse (Base)',
    title: 'Rep Coverage vs. 3.0x Target',
    description: 'Ranked horizontal bullet bars comparing each rep against the 3.0x coverage mark.',
    kind: 'bar',
    requiresBase: true,
    block: Object.freeze({
      id: 'rep_coverage',
      kind: 'bar',
      span: 6,
      title: 'Pipeline Coverage by Rep',
      dataset: 'base:coverage',
      x: 'name',
      y: 'coverage',
      orientation: 'horizontal',
      variant: 'bullet',
      sort: 'value_desc',
      target: 3.0,
      format: 'multiple',
      tooltip_cols: Object.freeze(['open_pipeline', 'remaining_quota']),
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'base_sales_trends_combo',
    scope: 'block',
    category: 'Revenue Pulse (Base)',
    title: 'Deal Size & Sales Cycle Trend',
    description: 'Dual-axis combo chart of average deal size and median cycle days by quarter.',
    kind: 'combo',
    requiresBase: true,
    block: Object.freeze({
      id: 'sales_trends_combo',
      kind: 'combo',
      span: 6,
      title: 'Deal Size & Sales Cycle',
      dataset: 'base:sales_trends',
      x: 'quarter',
      bar_y: 'average_deal_size',
      line_y: 'median_cycle_days',
      y_label: 'Avg Deal Size',
      y2_label: 'Median Cycle (d)',
      tooltip_cols: Object.freeze(['won_count', 'won_amount']),
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'base_where_we_win_ranked',
    scope: 'block',
    category: 'Revenue Pulse (Base)',
    title: 'Win Rate by Segment',
    description: 'Ranked horizontal bars with deal counts and full HubSpot drill-down.',
    kind: 'bar',
    requiresBase: true,
    block: Object.freeze({
      id: 'win_rate_by_segment',
      kind: 'bar',
      span: 6,
      title: 'Where We Win',
      dataset: 'base:where_we_win',
      x: 'value',
      y: 'win_rate_pct',
      orientation: 'horizontal',
      variant: 'ranked',
      sort: 'value_desc',
      format: 'pct',
      tooltip_cols: Object.freeze(['won_count', 'closed_count', 'won_amount']),
      deal_ids_col: 'deal_ids',
    }),
  }),

  // Governed SQL blocks over forkops_query.v_*
  Object.freeze({
    id: 'sql_stage_funnel',
    scope: 'block',
    category: 'Pipeline & Deals (SQL)',
    title: 'Open Pipeline by Stage Funnel',
    description: 'Ordered stage conversion funnel from forkops_query.v_deals & v_pipeline_stages.',
    kind: 'funnel',
    requiresBase: false,
    datasets: Object.freeze({
      open_by_stage: Object.freeze({
        kind: 'sql',
        sql: "SELECT COALESCE(s.stage_label, d.dealstage) AS stage, COALESCE(s.display_order, 99) AS stage_order, COALESCE(SUM(d.effective_amount), 0) AS open_amount, COUNT(*)::int AS deal_count, ARRAY_AGG(d.hubspot_id) AS deal_ids FROM forkops_query.v_deals d LEFT JOIN forkops_query.v_pipeline_stages s ON s.stage_id = d.dealstage AND s.pipeline_id = d.pipeline_id WHERE d.is_open AND NOT d.is_excluded_deal_type GROUP BY 1, 2 ORDER BY 2",
      }),
    }),
    block: Object.freeze({
      id: 'stage_funnel',
      kind: 'funnel',
      span: 6,
      title: 'Open Pipeline by Stage',
      dataset: 'open_by_stage',
      stage_col: 'stage',
      order_col: 'stage_order',
      value_col: 'open_amount',
      count_col: 'deal_count',
      format: 'compactMoney',
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'sql_rep_leaderboard',
    scope: 'block',
    category: 'Pipeline & Deals (SQL)',
    title: 'Closed-Won Leaderboard by Rep',
    description: 'Ranked closed-won revenue by owner using calibrated effective_amount.',
    kind: 'bar',
    requiresBase: false,
    datasets: Object.freeze({
      rep_closed_won: Object.freeze({
        kind: 'sql',
        sql: "SELECT COALESCE(owner_name, 'Unassigned') AS owner_name, COALESCE(SUM(effective_amount), 0) AS won_amount, COUNT(*)::int AS won_count, ARRAY_AGG(hubspot_id) AS deal_ids FROM forkops_query.v_deals WHERE is_closed_won AND NOT is_excluded_deal_type GROUP BY 1 ORDER BY 2 DESC",
      }),
    }),
    block: Object.freeze({
      id: 'rep_leaderboard',
      kind: 'bar',
      span: 6,
      title: 'Closed-Won by Rep',
      dataset: 'rep_closed_won',
      x: 'owner_name',
      y: 'won_amount',
      orientation: 'horizontal',
      variant: 'ranked',
      sort: 'value_desc',
      format: 'compactMoney',
      tooltip_cols: Object.freeze(['won_count']),
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'sql_top_open_deals',
    scope: 'block',
    category: 'Pipeline & Deals (SQL)',
    title: 'Top Open Deals Table',
    description: 'Searchable, sortable table of the 25 largest open deals with HubSpot links.',
    kind: 'table',
    requiresBase: false,
    datasets: Object.freeze({
      top_open_deals: Object.freeze({
        kind: 'sql',
        sql: "SELECT hubspot_id, dealname, COALESCE(owner_name, 'Unassigned') AS owner_name, dealstage, effective_amount, closedate FROM forkops_query.v_deals WHERE is_open AND NOT is_excluded_deal_type ORDER BY effective_amount DESC LIMIT 25",
      }),
    }),
    block: Object.freeze({
      id: 'top_open_deals_tbl',
      kind: 'table',
      span: 12,
      title: 'Top Open Deals',
      dataset: 'top_open_deals',
      sort: Object.freeze({ field: 'effective_amount', dir: 'desc' }),
      columns: Object.freeze([
        Object.freeze({ field: 'dealname', label: 'Deal', format: 'deal_link' }),
        Object.freeze({ field: 'owner_name', label: 'Owner' }),
        Object.freeze({ field: 'dealstage', label: 'Stage', format: 'badge' }),
        Object.freeze({ field: 'effective_amount', label: 'Amount', format: 'compactMoney', align: 'right' }),
        Object.freeze({ field: 'closedate', label: 'Close Date', format: 'date' }),
      ]),
      deal_ids_col: 'hubspot_id',
    }),
  }),
  Object.freeze({
    id: 'sql_quarterly_bookings',
    scope: 'block',
    category: 'Pipeline & Deals (SQL)',
    title: 'Quarterly Bookings Trend',
    description: 'Closed-won revenue and deal count by fiscal quarter.',
    kind: 'bar',
    requiresBase: false,
    datasets: Object.freeze({
      quarterly_bookings: Object.freeze({
        kind: 'sql',
        sql: "SELECT fiscal_quarter, COALESCE(SUM(effective_amount), 0) AS won_amount, COUNT(*)::int AS won_count, ARRAY_AGG(hubspot_id) AS deal_ids FROM forkops_query.v_deals WHERE is_closed_won AND NOT is_excluded_deal_type AND fiscal_quarter IS NOT NULL GROUP BY 1 ORDER BY 1",
      }),
    }),
    block: Object.freeze({
      id: 'quarterly_bookings_bar',
      kind: 'bar',
      span: 6,
      title: 'Bookings by Fiscal Quarter',
      dataset: 'quarterly_bookings',
      x: 'fiscal_quarter',
      y: 'won_amount',
      orientation: 'vertical',
      show_values: true,
      format: 'compactMoney',
      tooltip_cols: Object.freeze(['won_count']),
      deal_ids_col: 'deal_ids',
    }),
  }),
  Object.freeze({
    id: 'sql_us_state_map',
    scope: 'block',
    category: 'Pipeline & Deals (SQL)',
    title: 'US State Heatmap (Closed-Won)',
    description: 'Albers US choropleth map (flippable to Hex Tiles) of closed-won revenue by company state.',
    kind: 'geo_map',
    requiresBase: false,
    datasets: Object.freeze({
      us_state_bookings: Object.freeze({
        kind: 'sql',
        sql: "SELECT company_state_code AS state, COALESCE(SUM(effective_amount), 0) AS won_amount, COUNT(*)::int AS won_count, ARRAY_AGG(hubspot_id) AS deal_ids FROM forkops_query.v_deals WHERE is_closed_won AND NOT is_excluded_deal_type AND company_state_code IS NOT NULL GROUP BY 1 ORDER BY 2 DESC",
      }),
    }),
    block: Object.freeze({
      id: 'us_state_heatmap',
      kind: 'geo_map',
      span: 6,
      title: 'Closed-Won Revenue by US State',
      dataset: 'us_state_bookings',
      map: 'us_states',
      region_col: 'state',
      value_col: 'won_amount',
      format: 'compactMoney',
      color_scale: 'good',
      tooltip_cols: Object.freeze(['won_count']),
      deal_ids_col: 'deal_ids',
    }),
  }),

  // Full multi-block starter views for "+ Add View"
  Object.freeze({
    id: 'view_pipeline_review',
    scope: 'view',
    category: 'Starter Views',
    title: 'Pipeline Inspection View',
    description: 'Complete inspection tab with KPI summary, stage funnel, rep leaderboard, and top deals.',
    requiresBase: false,
    view: Object.freeze({
      id: 'pipeline_inspection',
      title: 'Pipeline Inspection',
      mode: 'blocks',
      datasets: Object.freeze({
        pipe_kpis: Object.freeze({
          kind: 'sql',
          sql: "SELECT COALESCE(SUM(effective_amount) FILTER (WHERE is_open), 0) AS open_pipeline, COUNT(*) FILTER (WHERE is_open)::int AS open_deals, COALESCE(SUM(effective_amount) FILTER (WHERE is_closed_won), 0) AS won_revenue, COALESCE(AVG(effective_amount) FILTER (WHERE is_open), 0) AS avg_open_deal FROM forkops_query.v_deals WHERE NOT is_excluded_deal_type",
        }),
        open_by_stage: Object.freeze({
          kind: 'sql',
          sql: "SELECT COALESCE(s.stage_label, d.dealstage) AS stage, COALESCE(s.display_order, 99) AS stage_order, COALESCE(SUM(d.effective_amount), 0) AS open_amount, COUNT(*)::int AS deal_count, ARRAY_AGG(d.hubspot_id) AS deal_ids FROM forkops_query.v_deals d LEFT JOIN forkops_query.v_pipeline_stages s ON s.stage_id = d.dealstage AND s.pipeline_id = d.pipeline_id WHERE d.is_open AND NOT d.is_excluded_deal_type GROUP BY 1, 2 ORDER BY 2",
        }),
        rep_open: Object.freeze({
          kind: 'sql',
          sql: "SELECT COALESCE(owner_name, 'Unassigned') AS owner_name, COALESCE(SUM(effective_amount), 0) AS open_amount, COUNT(*)::int AS open_count, ARRAY_AGG(hubspot_id) AS deal_ids FROM forkops_query.v_deals WHERE is_open AND NOT is_excluded_deal_type GROUP BY 1 ORDER BY 2 DESC",
        }),
        top_open_deals: Object.freeze({
          kind: 'sql',
          sql: "SELECT hubspot_id, dealname, COALESCE(owner_name, 'Unassigned') AS owner_name, dealstage, effective_amount, closedate FROM forkops_query.v_deals WHERE is_open AND NOT is_excluded_deal_type ORDER BY effective_amount DESC LIMIT 25",
        }),
      }),
      blocks: Object.freeze([
        Object.freeze({
          id: 'pipe_kpi_strip',
          kind: 'kpi_strip',
          span: 12,
          dataset: 'pipe_kpis',
          items: Object.freeze([
            Object.freeze({ field: 'open_pipeline', label: 'Open Pipeline', format: 'compactMoney' }),
            Object.freeze({ field: 'open_deals', label: 'Open Deals', format: 'count' }),
            Object.freeze({ field: 'won_revenue', label: 'Closed Won', format: 'compactMoney' }),
            Object.freeze({ field: 'avg_open_deal', label: 'Avg Open Deal', format: 'compactMoney' }),
          ]),
        }),
        Object.freeze({
          id: 'pipe_stage_funnel',
          kind: 'funnel',
          span: 6,
          title: 'Open Pipeline by Stage',
          dataset: 'open_by_stage',
          stage_col: 'stage',
          order_col: 'stage_order',
          value_col: 'open_amount',
          count_col: 'deal_count',
          format: 'compactMoney',
          deal_ids_col: 'deal_ids',
        }),
        Object.freeze({
          id: 'pipe_rep_bar',
          kind: 'bar',
          span: 6,
          title: 'Open Pipeline by Rep',
          dataset: 'rep_open',
          x: 'owner_name',
          y: 'open_amount',
          orientation: 'horizontal',
          variant: 'ranked',
          sort: 'value_desc',
          format: 'compactMoney',
          tooltip_cols: Object.freeze(['open_count']),
          deal_ids_col: 'deal_ids',
        }),
        Object.freeze({
          id: 'pipe_top_deals',
          kind: 'table',
          span: 12,
          title: 'Top Open Deals',
          dataset: 'top_open_deals',
          sort: Object.freeze({ field: 'effective_amount', dir: 'desc' }),
          columns: Object.freeze([
            Object.freeze({ field: 'dealname', label: 'Deal', format: 'deal_link' }),
            Object.freeze({ field: 'owner_name', label: 'Owner' }),
            Object.freeze({ field: 'dealstage', label: 'Stage', format: 'badge' }),
            Object.freeze({ field: 'effective_amount', label: 'Amount', format: 'compactMoney', align: 'right' }),
            Object.freeze({ field: 'closedate', label: 'Close Date', format: 'date' }),
          ]),
          deal_ids_col: 'hubspot_id',
        }),
      ]),
    }),
  }),
  Object.freeze({
    id: 'view_rep_scorecard',
    scope: 'view',
    category: 'Starter Views',
    title: 'Rep Coverage & Win Rate (Base)',
    description: 'Zero-SQL executive scorecard built directly over base:coverage and base:where_we_win.',
    requiresBase: true,
    view: Object.freeze({
      id: 'rep_scorecard',
      title: 'Rep Scorecard',
      mode: 'blocks',
      blocks: Object.freeze([
        Object.freeze({
          id: 'cov_bullet',
          kind: 'bar',
          span: 6,
          title: 'Pipeline Coverage by Rep',
          dataset: 'base:coverage',
          x: 'name',
          y: 'coverage',
          orientation: 'horizontal',
          variant: 'bullet',
          sort: 'value_desc',
          target: 3.0,
          format: 'multiple',
          tooltip_cols: Object.freeze(['open_pipeline', 'remaining_quota']),
          deal_ids_col: 'deal_ids',
        }),
        Object.freeze({
          id: 'win_ranked',
          kind: 'bar',
          span: 6,
          title: 'Where We Win',
          dataset: 'base:where_we_win',
          x: 'value',
          y: 'win_rate_pct',
          orientation: 'horizontal',
          variant: 'ranked',
          sort: 'value_desc',
          format: 'pct',
          tooltip_cols: Object.freeze(['won_count', 'closed_count', 'won_amount']),
          deal_ids_col: 'deal_ids',
        }),
        Object.freeze({
          id: 'cov_detail_table',
          kind: 'table',
          span: 12,
          title: 'Rep Coverage Detail',
          dataset: 'base:coverage',
          sort: Object.freeze({ field: 'coverage', dir: 'desc' }),
          deal_ids_col: 'deal_ids',
        }),
      ]),
    }),
  }),
]))();

// --- Internal helpers ---

function stripUndefined(obj) {
  const out = {};
  for (const [k, v] of Object.entries(obj)) {
    if (v !== undefined) out[k] = v;
  }
  return out;
}

function cloneShallow(val) {
  if (Array.isArray(val)) return val.map(cloneShallow);
  if (val && typeof val === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(val)) out[k] = cloneShallow(v);
    return out;
  }
  return val;
}

function cleanLabel(colName) {
  return String(colName || '')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function resolveNativeMetric(block) {
  const raw = (typeof block?.card === 'string' && block.card)
    || (typeof block?.metric === 'string' && block.metric)
    || (typeof block?.id === 'string' && block.id)
    || '';
  return raw.startsWith('revenue_pulse:') ? raw.slice('revenue_pulse:'.length) : raw;
}

function normalizeSchema(datasetSchema, block) {
  if (typeof datasetSchema === 'string' && BASE_DATASET_SCHEMAS[datasetSchema]) {
    const s = BASE_DATASET_SCHEMAS[datasetSchema];
    return { dataset: s.id, columns: s.columns.map((c) => ({ ...c })), lineage_col: s.lineage_col };
  }
  if (datasetSchema && typeof datasetSchema === 'object') {
    let cols = [];
    if (Array.isArray(datasetSchema.columns) && datasetSchema.columns.length > 0) {
      const types = Array.isArray(datasetSchema.column_types) ? datasetSchema.column_types : [];
      cols = typeof datasetSchema.columns[0] === 'string'
        ? datasetSchema.columns.map((name, i) => ({ name: String(name), type: String(types[i] || 'text'), label: cleanLabel(name) }))
        : datasetSchema.columns
          .filter((c) => c && (c.name || c.field))
          .map((c) => ({
            name: String(c.name || c.field),
            type: String(c.type || 'text'),
            label: c.label || cleanLabel(c.name || c.field),
            ...(c.format ? { format: c.format } : {}),
          }));
    } else if (Array.isArray(datasetSchema.rows) && datasetSchema.rows.length > 0 && datasetSchema.rows[0]) {
      cols = Object.keys(datasetSchema.rows[0]).map((name) => {
        const sample = datasetSchema.rows.find((r) => r?.[name] != null)?.[name];
        const type = Array.isArray(sample) ? 'text[]' : (typeof sample === 'number' ? 'numeric' : typeof sample === 'boolean' ? 'boolean' : 'text');
        return { name, type, label: cleanLabel(name) };
      });
    }
    return {
      dataset: datasetSchema.id || datasetSchema.dataset || block?.dataset || null,
      columns: cols,
      lineage_col: datasetSchema.lineage_col || (cols.some((c) => c.name === 'deal_ids') ? 'deal_ids' : null),
    };
  }
  // Fallback: check BASE_DATASET_SCHEMAS via block.dataset or native_card metric
  const dsKey = typeof block?.dataset === 'string' ? block.dataset : (block?.kind === 'native_card' ? 'base:' + resolveNativeMetric(block) : null);
  if (dsKey && BASE_DATASET_SCHEMAS[dsKey]) {
    const s = BASE_DATASET_SCHEMAS[dsKey];
    return { dataset: s.id, columns: s.columns.map((c) => ({ ...c })), lineage_col: s.lineage_col };
  }
  // Infer minimal columns from block fields if no schema supplied
  const inferred = [];
  const seen = new Set();
  const add = (name, type) => {
    if (typeof name !== 'string' || !name || name.startsWith('$control.') || seen.has(name)) return;
    seen.add(name);
    inferred.push({ name, type, label: cleanLabel(name) });
  };
  if (block && typeof block === 'object') {
    for (const k of ['x', 'series', 'stage_col', 'step_col', 'category_col', 'region_col', 'group_col', 'label_col']) add(block[k], 'text');
    for (const k of ['y', 'value_col', 'bar_y', 'line_y', 'benchmark_col', 'target_col', 'start_col', 'end_col', 'size_col', 'count_col', 'days_col']) add(block[k], 'numeric');
    if (Array.isArray(block.columns)) {
      for (const c of block.columns) if (c?.field) add(c.field, /money|pct|pts|mult|days|int|count|num|bar/i.test(c.format || '') ? 'numeric' : 'text');
    }
    if (Array.isArray(block.items)) {
      for (const it of block.items) if (it?.field) add(it.field, 'numeric');
    }
  }
  return { dataset: block?.dataset || null, columns: inferred, lineage_col: block?.deal_ids_col || null };
}

function classifyColumns(schema) {
  const usable = (schema.columns || []).filter((c) => c && c.name && !LINEAGE_COLS.has(c.name) && !ARRAY_TYPE_RE.test(c.type));
  const numeric = usable.filter((c) => NUMERIC_TYPE_RE.test(c.type));
  const date = usable.filter((c) => DATE_TYPE_RE.test(c.type) || TIME_COL_RE.test(c.name));
  const categorical = usable.filter((c) => !NUMERIC_TYPE_RE.test(c.type) && !BOOL_TYPE_RE.test(c.type));
  const geo = usable.filter((c) => GEO_COL_RE.test(c.name));
  const hasWaterfallType = usable.some((c) => /^(waterfall_type|step_type)$/i.test(c.name));
  const primaryDim = date[0]?.name || categorical[0]?.name || usable[0]?.name || null;
  const secondaryDim = categorical.find((c) => c.name !== primaryDim)?.name || null;
  const nonDimNumeric = numeric.filter((c) => c.name !== primaryDim && !/^(day|days_remaining|stage_order|display_order)$/i.test(c.name));
  const primaryMeasure = nonDimNumeric[0]?.name || numeric[0]?.name || null;
  const secondaryMeasure = nonDimNumeric.find((c) => c.name !== primaryMeasure)?.name || numeric.find((c) => c.name !== primaryMeasure)?.name || null;
  return {
    all: usable,
    numeric,
    categorical,
    date,
    geo,
    hasWaterfallType,
    primaryDim,
    secondaryDim,
    primaryMeasure,
    secondaryMeasure,
  };
}

function extractCurrentAxes(block, cols) {
  const x = block?.x || block?.stage_col || block?.step_col || block?.category_col || block?.region_col || block?.group_col || cols.primaryDim;
  const y = block?.y || block?.value_col || block?.bar_y || block?.end_col || cols.primaryMeasure;
  const y2 = block?.line_y || block?.benchmark_col || block?.target_col || block?.start_col
    || cols.numeric.find((c) => c.name !== y && c.name !== x && !/^(day|days_remaining)$/i.test(c.name))?.name
    || cols.secondaryMeasure;
  const series = block?.series || block?.group_col
    || cols.categorical.find((c) => c.name !== x)?.name
    || null;
  return { x, y, y2, series };
}

function buildColumnsForTable(schema, block) {
  const dsKey = schema.dataset || block?.dataset;
  if (dsKey && BASE_DATASET_SCHEMAS[dsKey]?.table_columns) {
    return cloneShallow(BASE_DATASET_SCHEMAS[dsKey].table_columns);
  }
  const usable = (schema.columns || []).filter((c) => !LINEAGE_COLS.has(c.name) && !ARRAY_TYPE_RE.test(c.type));
  return usable.slice(0, 8).map((c) => stripUndefined({
    field: c.name,
    label: c.label || cleanLabel(c.name),
    format: c.format,
    align: NUMERIC_TYPE_RE.test(c.type) ? 'right' : undefined,
  }));
}

function preserveUniversal(block) {
  const out = {};
  for (const k of UNIVERSAL_KEYS) {
    if (k !== 'kind' && block?.[k] !== undefined) out[k] = cloneShallow(block[k]);
  }
  return out;
}

const PROMOTION_ALTERNATIVES = {
  pacing: {
    bar: { x: 'day', y: 'bookings', orientation: 'vertical', format: 'compactMoney' },
    line: { x: 'day', y: 'bookings', benchmark_col: 'prior_quarter_bookings', format: 'compactMoney' },
    area: { x: 'day', y: 'bookings', benchmark_col: 'prior_quarter_bookings', format: 'compactMoney' },
    combo: { x: 'day', bar_y: 'bookings', line_y: 'prior_quarter_bookings', y_label: 'Bookings', y2_label: 'Prior Quarter' },
    dumbbell: { category_col: 'date', start_col: 'prior_quarter_bookings', end_col: 'bookings', format: 'compactMoney' },
  },
  pipeline_movement: {
    waterfall: { step_col: 'label', value_col: 'signed_amount', type_col: 'waterfall_type', tooltip_cols: ['count'], format: 'compactMoney' },
    bar: { x: 'label', y: 'signed_amount', orientation: 'horizontal', format: 'compactSignedMoney', tooltip_cols: ['count', 'running_end'] },
    line: { x: 'label', y: 'running_end', format: 'compactMoney', tooltip_cols: ['signed_amount', 'count'] },
    area: { x: 'label', y: 'running_end', format: 'compactMoney', tooltip_cols: ['signed_amount', 'count'] },
    funnel: { stage_col: 'label', value_col: 'amount', count_col: 'count', format: 'compactMoney' },
  },
  coverage: {
    bar: { x: 'name', y: 'coverage', orientation: 'horizontal', target: 3.0, format: 'multiple', tooltip_cols: ['open_pipeline', 'remaining_quota'] },
    line: { x: 'name', y: 'coverage', benchmark_col: 'comparison_coverage', format: 'multiple' },
    area: { x: 'name', y: 'coverage', benchmark_col: 'comparison_coverage', format: 'multiple' },
    combo: { x: 'name', bar_y: 'open_pipeline', line_y: 'coverage', y_label: 'Open Pipeline', y2_label: 'Coverage (x)', tooltip_cols: ['remaining_quota'] },
    dumbbell: { category_col: 'name', start_col: 'comparison_coverage', end_col: 'coverage', start_label: 'Prior Coverage', end_label: 'Current Coverage', format: 'multiple' },
    scatter: { x: 'remaining_quota', y: 'open_pipeline', label_col: 'name', format: 'compactMoney' },
  },
  sales_trends: {
    combo: { x: 'quarter', bar_y: 'average_deal_size', line_y: 'median_cycle_days', y_label: 'Avg Deal Size', y2_label: 'Median Cycle (d)', tooltip_cols: ['won_count', 'won_amount'] },
    bar: { x: 'quarter', y: 'won_amount', orientation: 'vertical', format: 'compactMoney', tooltip_cols: ['won_count', 'average_deal_size'] },
    line: { x: 'quarter', y: 'average_deal_size', benchmark_col: 'median_deal_size', format: 'compactMoney', tooltip_cols: ['won_count', 'median_cycle_days'] },
    area: { x: 'quarter', y: 'won_amount', format: 'compactMoney', tooltip_cols: ['won_count', 'average_deal_size'] },
  },
  where_we_win: {
    bar: { x: 'value', y: 'win_rate_pct', orientation: 'horizontal', format: 'pct', tooltip_cols: ['won_count', 'closed_count', 'won_amount'] },
    line: { x: 'value', y: 'win_rate_pct', format: 'pct', tooltip_cols: ['won_count', 'won_amount'] },
    area: { x: 'value', y: 'won_amount', format: 'compactMoney', tooltip_cols: ['win_rate_pct', 'won_count'] },
    combo: { x: 'value', bar_y: 'won_amount', line_y: 'win_rate_pct', y_label: 'Won Revenue', y2_label: 'Win Rate (%)', tooltip_cols: ['won_count', 'closed_count'] },
    scatter: { x: 'average_deal_size', y: 'win_rate_pct', size_col: 'won_amount', label_col: 'value', tooltip_cols: ['won_count', 'closed_count'] },
    funnel: { stage_col: 'value', value_col: 'won_amount', count_col: 'won_count', format: 'compactMoney' },
  },
};

/**
 * Promote a Revenue Pulse `native_card` block to a canonical Tier-1 block bound to `base:<metric>`.
 * Matches Python `packages/revenue_pulse/base_datasets.py:promote_native_card_block` 1:1.
 */
export function promoteNativeCardToBlock(block, targetKind = null, overrides = {}) {
  if (!block || typeof block !== 'object') {
    throw new Error('promoteNativeCardToBlock requires a block object');
  }
  const metric = resolveNativeMetric(block);
  const dsId = `base:${metric}`;
  const schema = BASE_DATASET_SCHEMAS[dsId];
  if (!schema) {
    throw new Error(`Unsupported native card metric for promotion: '${metric || 'unknown'}'`);
  }

  const def = cloneShallow(schema.default_promotion);
  const kind = targetKind || def.kind;
  const baseMeta = {
    ...preserveUniversal(block),
    id: block.id || metric,
    span: Number.isInteger(block.span) ? block.span : 12,
    title: block.title || schema.title,
    dataset: dsId,
    deal_ids_col: 'deal_ids',
  };

  let body;
  if (kind === def.kind) {
    body = { ...def };
  } else if (kind === 'table') {
    body = {
      kind: 'table',
      dataset: dsId,
      columns: cloneShallow(schema.table_columns),
      deal_ids_col: 'deal_ids',
    };
  } else if (PROMOTION_ALTERNATIVES[metric]?.[kind]) {
    body = { kind, dataset: dsId, ...cloneShallow(PROMOTION_ALTERNATIVES[metric][kind]), deal_ids_col: 'deal_ids' };
  } else {
    // Generic fallback mapping using schema columns
    const norm = normalizeSchema(schema, baseMeta);
    const cols = classifyColumns(norm);
    body = mapBlockToKind({ ...baseMeta, ...def }, kind, null, norm, cols);
  }

  const merged = stripUndefined({
    ...baseMeta,
    ...body,
    ...(overrides && typeof overrides === 'object' ? cloneShallow(overrides) : {}),
  });
  delete merged.card;
  delete merged.metric;
  if (merged.variant === 'default') delete merged.variant;
  if (merged.kind === 'bar') {
    if (merged.variant === 'horizontal' || merged.variant === 'ranked' || merged.variant === 'bullet') merged.orientation = 'horizontal';
    else if (merged.variant === 'vertical') merged.orientation = 'vertical';
  }
  return merged;
}

function mapBlockToKind(block, targetKind, targetVariant, schema, cols) {
  const base = preserveUniversal(block);
  const { x, y, y2, series } = extractCurrentAxes(block, cols);
  const out = { ...base, kind: targetKind };

  if (block.number_format && NUMBER_FORMAT_KINDS.has(targetKind)) out.number_format = block.number_format;
  if (block.show_values !== undefined && SHOW_VALUES_KINDS.has(targetKind)) out.show_values = block.show_values;
  if (block.display && CHART_KINDS.has(targetKind)) out.display = block.display;
  if (block.format && targetKind !== 'table' && targetKind !== 'combo') out.format = block.format;
  if (block.tooltip_cols && targetKind !== 'table' && targetKind !== 'kpi_strip') out.tooltip_cols = cloneShallow(block.tooltip_cols);
  if (block.color_map && ['bar', 'line', 'area', 'combo', 'scatter', 'distribution', 'dumbbell'].includes(targetKind)) {
    out.color_map = cloneShallow(block.color_map);
  }
  if (block.sort) {
    if (targetKind === 'dumbbell' && ['none', 'delta_desc', 'end_desc'].includes(block.sort)) out.sort = block.sort;
    else if (STANDARD_SORT_KINDS.has(targetKind) && (typeof block.sort === 'string' && ['none', 'value_desc', 'value_asc', 'label_asc', 'label_desc'].includes(block.sort))) {
      out.sort = block.sort;
    } else if (targetKind === 'table' && typeof block.sort === 'object' && block.sort.field) {
      out.sort = cloneShallow(block.sort);
    }
  }

  switch (targetKind) {
    case 'bar': {
      out.x = x || 'x';
      out.y = y || 'y';
      if (block.target !== undefined) out.target = block.target;
      if (block.target_col) out.target_col = block.target_col;
      if (block.limit !== undefined) out.limit = block.limit;
      const v = targetVariant || (block.kind === 'bar' ? block.variant : null);
      if (v === 'horizontal' || v === 'ranked' || v === 'bullet') out.orientation = 'horizontal';
      else if (v === 'vertical') out.orientation = 'vertical';
      else if (block.kind === 'bar' && block.orientation) out.orientation = block.orientation;
      else out.orientation = cols.date.some((c) => c.name === out.x) ? 'vertical' : 'horizontal';

      if (v === 'stacked' || v === 'stacked_100' || v === 'grouped') {
        if (block.series || series) out.series = block.series || series;
        if (v === 'stacked') out.stack = true;
        else if (v === 'stacked_100') out.stack = '100%';
      } else if (block.kind === 'bar' && block.series) {
        out.series = block.series;
        if (block.stack) out.stack = block.stack;
      }
      if (v === 'ranked' && !out.sort) out.sort = 'value_desc';
      if (v && v !== 'default') out.variant = v;
      break;
    }
    case 'line':
    case 'area': {
      out.x = x || 'x';
      out.y = y || 'y';
      if (block.benchmark_col) out.benchmark_col = block.benchmark_col;
      if (block.reference_line) out.reference_line = cloneShallow(block.reference_line);
      if (block.series || (targetVariant && /stacked/.test(targetVariant) && series)) {
        out.series = block.series || series;
      }
      if (targetVariant && targetVariant !== 'default') out.variant = targetVariant;
      break;
    }
    case 'combo': {
      out.x = x || 'x';
      out.bar_y = block.bar_y || y || cols.primaryMeasure || 'y';
      out.line_y = block.line_y || (y2 && y2 !== out.bar_y ? y2 : cols.secondaryMeasure) || out.bar_y;
      if (block.y_label) out.y_label = block.y_label;
      if (block.y2_label) out.y2_label = block.y2_label;
      break;
    }
    case 'waterfall': {
      out.step_col = block.step_col || block.category_col || x || 'label';
      out.value_col = block.value_col || y || 'signed_amount';
      const typeCol = block.type_col || schema.columns.find((c) => /^(waterfall_type|step_type)$/i.test(c.name))?.name;
      if (typeCol) out.type_col = typeCol;
      break;
    }
    case 'funnel': {
      out.stage_col = block.stage_col || x || 'stage';
      out.value_col = block.value_col || y || 'value';
      const cntCol = block.count_col || schema.columns.find((c) => /^(count|deal_count|won_count|closed_count|cnt)$/i.test(c.name))?.name;
      if (cntCol && cntCol !== out.value_col) out.count_col = cntCol;
      if (block.order_col) out.order_col = block.order_col;
      if (targetVariant && targetVariant !== 'default') out.variant = targetVariant;
      break;
    }
    case 'heatmap': {
      out.x = series || cols.secondaryDim || x || 'x';
      out.y = x && x !== out.x ? x : (cols.primaryDim || 'y');
      out.value_col = block.value_col || y || 'value';
      if (block.color_scale) out.color_scale = block.color_scale;
      break;
    }
    case 'scatter': {
      out.x = cols.numeric[0]?.name || y || 'x';
      out.y = cols.numeric.find((c) => c.name !== out.x)?.name || y2 || out.x;
      if (x && !NUMERIC_TYPE_RE.test(schema.columns.find((c) => c.name === x)?.type || '')) out.label_col = x;
      else if (cols.categorical[0]?.name) out.label_col = cols.categorical[0].name;
      const sizeCol = cols.numeric.find((c) => c.name !== out.x && c.name !== out.y)?.name;
      if (sizeCol) out.size_col = sizeCol;
      break;
    }
    case 'dumbbell': {
      out.category_col = block.category_col || x || 'category';
      out.start_col = block.start_col || y2 || cols.secondaryMeasure || cols.primaryMeasure || 'start';
      out.end_col = block.end_col || y || cols.primaryMeasure || 'end';
      if (targetVariant && targetVariant !== 'default') out.variant = targetVariant;
      break;
    }
    case 'distribution': {
      out.value_col = block.value_col || y || cols.primaryMeasure || 'value';
      if (series && targetVariant === 'dot') out.group_col = series;
      else if (block.group_col) out.group_col = block.group_col;
      if (targetVariant === 'dot') out.variant = 'dot';
      break;
    }
    case 'geo_map': {
      out.map = block.map || 'us_states';
      out.region_col = block.region_col || cols.geo[0]?.name || x || 'state';
      out.value_col = block.value_col || y || 'value';
      if (block.color_scale) out.color_scale = block.color_scale;
      if (targetVariant === 'hex' || targetVariant === 'albers') out.variant = targetVariant;
      break;
    }
    case 'kpi_strip': {
      out.items = cols.numeric.slice(0, 4).map((c) => stripUndefined({
        field: c.name,
        label: c.label || cleanLabel(c.name),
        format: c.format,
      }));
      break;
    }
    case 'table': {
      const tableCols = block.kind === 'table' && Array.isArray(block.columns) && block.columns.length
        ? cloneShallow(block.columns)
        : buildColumnsForTable(schema, block);
      if (tableCols.length) out.columns = tableCols;
      if (block.page_size) out.page_size = block.page_size;
      if (block.search !== undefined) out.search = block.search;
      break;
    }
    default:
      break;
  }

  return stripUndefined(out);
}

const KIND_VARIANTS = {
  bar: [
    { value: 'horizontal', label: 'Horizontal' },
    { value: 'vertical', label: 'Vertical' },
    { value: 'ranked', label: 'Ranked' },
    { value: 'grouped', label: 'Grouped' },
    { value: 'stacked', label: 'Stacked' },
    { value: 'stacked_100', label: '100% Stacked' },
    { value: 'bullet', label: 'Bullet' },
  ],
  line: [
    { value: 'default', label: 'Straight' },
    { value: 'smooth', label: 'Smooth' },
    { value: 'stepped', label: 'Stepped' },
  ],
  area: [
    { value: 'default', label: 'Straight' },
    { value: 'smooth', label: 'Smooth' },
    { value: 'stepped', label: 'Stepped' },
    { value: 'stacked', label: 'Stacked' },
    { value: 'stacked_100', label: '100% Stacked' },
  ],
  funnel: [
    { value: 'default', label: 'Centered Funnel' },
    { value: 'ranked', label: 'Conversion Ladder' },
  ],
  geo_map: [
    { value: 'albers', label: 'Albers Map' },
    { value: 'hex', label: 'Hex Tiles' },
  ],
  distribution: [
    { value: 'default', label: 'Histogram' },
    { value: 'dot', label: 'Strip / Dot' },
  ],
  dumbbell: [
    { value: 'default', label: 'Dumbbell' },
    { value: 'slope', label: 'Slope' },
  ],
};

function currentBarVariant(block) {
  if (block.variant && block.variant !== 'default') return block.variant;
  if (block.stack === '100%' || block.stack === 'percent') return 'stacked_100';
  if (block.stack) return 'stacked';
  if (block.orientation === 'vertical') return 'vertical';
  if (block.orientation === 'horizontal') return 'horizontal';
  return 'default';
}

/**
 * Deterministic Adjacent Looks engine (Visual × Data Organization × Formatting).
 * Inspects block + datasetSchema column types and returns only valid, 0ms-previewable options.
 */
export function getAdjacentLooks(block, datasetSchema = null) {
  const b = block && typeof block === 'object' ? block : {};
  const kind = b.kind || 'bar';
  const schema = normalizeSchema(datasetSchema, b);
  const cols = classifyColumns(schema);
  const isNativeCard = kind === 'native_card';
  const isNonDataNative = kind === 'native_story' || kind === 'native_kpi_strip' || kind === 'callout' || kind === 'custom_sandbox' || kind === 'editorial_html';

  const visual = [];
  const addVis = (opt) => {
    const curVar = kind === 'bar' ? currentBarVariant(b) : (b.variant || 'default');
    const optVar = opt.variant || 'default';
    const isCurrent = !opt.promoteFromNative && opt.kind === kind && (
      opt.isNative ? ((opt.patch?.display || 'both') === (b.display || 'both'))
        : (optVar === curVar || (optVar === 'default' && !b.variant))
    );
    visual.push({ ...opt, isCurrent });
  };

  if (isNativeCard) {
    const metric = resolveNativeMetric(b);
    const baseSchema = BASE_DATASET_SCHEMAS[`base:${metric}`];
    addVis({
      id: 'native_both',
      kind: 'native_card',
      label: 'Editorial Card (Chart + Table)',
      description: 'Default Revenue Pulse bespoke SVG chart and table.',
      category: 'Native Editorial',
      isNative: true,
      patch: { display: 'both' },
    });
    addVis({
      id: 'native_chart',
      kind: 'native_card',
      label: 'Editorial Card (Chart Only)',
      description: 'Bespoke Revenue Pulse chart without detail table.',
      category: 'Native Editorial',
      isNative: true,
      patch: { display: 'chart' },
    });
    addVis({
      id: 'native_table',
      kind: 'native_card',
      label: 'Editorial Card (Table Only)',
      description: 'Bespoke Revenue Pulse detail table only.',
      category: 'Native Editorial',
      isNative: true,
      patch: { display: 'table' },
    });
    if (baseSchema) {
      const defKind = baseSchema.default_promotion.kind;
      const promoteCandidates = [
        { kind: defKind, label: `Promote to ${cleanLabel(defKind)}`, description: `Reshape using governed base:${metric} dataset (zero SQL).` },
        { kind: 'bar', variant: 'ranked', label: 'Ranked Horizontal Bar', description: `Promote base:${metric} to a ranked bar chart.` },
        { kind: 'bar', variant: 'vertical', label: 'Column Chart', description: `Promote base:${metric} to vertical columns.` },
        { kind: 'line', variant: 'smooth', label: 'Smooth Line', description: `Promote base:${metric} to a smooth trend line.` },
        { kind: 'area', variant: 'default', label: 'Area Chart', description: `Promote base:${metric} to a filled area chart.` },
        ...(metric === 'pipeline_movement' ? [{ kind: 'waterfall', label: 'Waterfall Bridge', description: 'Floating bridge from starting to ending pipeline.' }] : []),
        ...(cols.numeric.length >= 2 ? [{ kind: 'combo', label: 'Combo (Bar + Line)', description: `Dual-axis bar and line over base:${metric}.` }] : []),
        ...(metric === 'coverage' || metric === 'pacing' ? [{ kind: 'dumbbell', label: 'Before vs. After Dumbbell', description: 'Direct comparison vs. prior period.' }] : []),
        ...(metric === 'where_we_win' || metric === 'coverage' ? [{ kind: 'scatter', label: 'Scatter / Bubble', description: 'Compare two metrics simultaneously.' }] : []),
        { kind: 'table', label: 'Interactive Table', description: `Promote base:${metric} to a sortable, searchable table.` },
      ];
      const seenPromo = new Set();
      for (const pc of promoteCandidates) {
        const key = `${pc.kind}:${pc.variant || 'default'}`;
        if (seenPromo.has(key)) continue;
        seenPromo.add(key);
        addVis({
          id: `promote_${pc.kind}_${pc.variant || 'default'}`,
          kind: pc.kind,
          variant: pc.variant || 'default',
          label: pc.label,
          description: pc.description,
          category: 'Reshape (Base Dataset)',
          promoteFromNative: true,
          dataset: baseSchema.id,
        });
      }
    }
  } else if (!isNonDataNative) {
    const hasDim = cols.categorical.length > 0 || cols.date.length > 0;
    const hasNum = cols.numeric.length > 0;
    const hasMultiDim = cols.categorical.length >= 2 || (cols.date.length >= 1 && cols.categorical.length >= 1);
    const hasMultiNum = cols.numeric.length >= 2;
    const isTimeLike = cols.date.length > 0;

    if (hasDim && hasNum) {
      if (isTimeLike) {
        addVis({ id: 'line_default', kind: 'line', variant: 'default', label: 'Line Chart', description: 'Track trend progression across periods.', category: 'Trend' });
        addVis({ id: 'line_smooth', kind: 'line', variant: 'smooth', label: 'Smooth Line', description: 'Curved trend line across periods.', category: 'Trend' });
        addVis({ id: 'area_default', kind: 'area', variant: 'default', label: 'Area Chart', description: 'Filled cumulative trend area.', category: 'Trend' });
        addVis({ id: 'line_stepped', kind: 'line', variant: 'stepped', label: 'Stepped Line', description: 'Step-change progression across intervals.', category: 'Trend' });
      }
      addVis({ id: 'bar_horizontal', kind: 'bar', variant: 'horizontal', label: 'Horizontal Bar', description: 'Compare categories with clear label room.', category: 'Comparison' });
      addVis({ id: 'bar_ranked', kind: 'bar', variant: 'ranked', label: 'Ranked Bar', description: 'Horizontal bars auto-sorted highest to lowest.', category: 'Comparison' });
      addVis({ id: 'bar_vertical', kind: 'bar', variant: 'vertical', label: 'Column Chart', description: 'Vertical bars ideal for ordered intervals.', category: 'Comparison' });
      if (hasMultiNum || b.target !== undefined || b.target_col) {
        addVis({ id: 'bar_bullet', kind: 'bar', variant: 'bullet', label: 'Bullet Chart', description: 'Horizontal bars against target tracks.', category: 'Comparison' });
      }
      if (hasMultiDim || b.series) {
        addVis({ id: 'bar_grouped', kind: 'bar', variant: 'grouped', label: 'Grouped Bar', description: 'Side-by-side series comparison.', category: 'Composition' });
        addVis({ id: 'bar_stacked', kind: 'bar', variant: 'stacked', label: 'Stacked Bar', description: 'Total and part-to-whole composition.', category: 'Composition' });
        addVis({ id: 'bar_stacked_100', kind: 'bar', variant: 'stacked_100', label: '100% Stacked Bar', description: 'Relative share across categories.', category: 'Composition' });
        addVis({ id: 'area_stacked', kind: 'area', variant: 'stacked', label: 'Stacked Area', description: 'Cumulative series volume over time.', category: 'Composition' });
      }
      if (!isTimeLike) {
        addVis({ id: 'line_default', kind: 'line', variant: 'default', label: 'Line Chart', description: 'Connect category values sequentially.', category: 'Trend' });
        addVis({ id: 'area_default', kind: 'area', variant: 'default', label: 'Area Chart', description: 'Filled line profile.', category: 'Trend' });
      }
      addVis({ id: 'funnel_default', kind: 'funnel', variant: 'default', label: 'Funnel', description: 'Stage-to-stage conversion and drop-off.', category: 'Flow' });
      addVis({ id: 'funnel_ranked', kind: 'funnel', variant: 'ranked', label: 'Conversion Ladder', description: 'Left-aligned stage conversion bars.', category: 'Flow' });
    }

    if (cols.hasWaterfallType || kind === 'waterfall') {
      addVis({ id: 'waterfall_default', kind: 'waterfall', variant: 'default', label: 'Waterfall Bridge', description: 'Floating positive/negative bridge steps.', category: 'Flow' });
    }
    if (hasDim && hasMultiNum) {
      addVis({ id: 'combo_default', kind: 'combo', variant: 'default', label: 'Combo (Bar + Line)', description: 'Compare two measures on dual axes.', category: 'Comparison' });
      addVis({ id: 'dumbbell_default', kind: 'dumbbell', variant: 'default', label: 'Dumbbell Delta', description: 'Compare start vs. end values per category.', category: 'Comparison' });
    }
    if (hasMultiNum) {
      addVis({ id: 'scatter_default', kind: 'scatter', variant: 'default', label: 'Scatter / Bubble', description: 'Plot correlation between two numeric columns.', category: 'Correlation' });
    }
    if (hasMultiDim && hasNum) {
      addVis({ id: 'heatmap_default', kind: 'heatmap', variant: 'default', label: 'Cohort Heatmap', description: '2D color-intensity matrix across two dimensions.', category: 'Matrix' });
    }
    if (cols.geo.length > 0 && hasNum) {
      addVis({ id: 'geo_albers', kind: 'geo_map', variant: 'albers', label: 'US Albers Map', description: 'Geographic choropleth map.', category: 'Geo' });
      addVis({ id: 'geo_hex', kind: 'geo_map', variant: 'hex', label: 'US Hex Tile Map', description: 'Equal-area hex tile map.', category: 'Geo' });
    }
    if (hasNum) {
      addVis({ id: 'dist_default', kind: 'distribution', variant: 'default', label: 'Distribution Histogram', description: 'Value frequency bins with median & IQR.', category: 'Distribution' });
      addVis({ id: 'dist_dot', kind: 'distribution', variant: 'dot', label: 'Strip / Dot Plot', description: 'Individual record spread across lanes.', category: 'Distribution' });
      addVis({ id: 'kpi_strip_default', kind: 'kpi_strip', variant: 'default', label: 'KPI Strip', description: 'Headline metric summary tiles.', category: 'Summary' });
    }
    // Table is always compatible with any dataset
    addVis({ id: 'table_default', kind: 'table', variant: 'default', label: 'Data Table', description: 'Sortable, searchable table with CSV export.', category: 'Table' });
  }

  const sortOptions = kind === 'dumbbell'
    ? [
        { value: 'none', label: 'Original order' },
        { value: 'delta_desc', label: 'Largest change' },
        { value: 'end_desc', label: 'Highest end value' },
      ]
    : [
        { value: 'none', label: 'Original order' },
        { value: 'value_desc', label: 'Value (high → low)' },
        { value: 'value_asc', label: 'Value (low → high)' },
        { value: 'label_asc', label: 'Label (A → Z)' },
        { value: 'label_desc', label: 'Label (Z → A)' },
      ];

  return {
    schema,
    visual,
    organization: {
      fields: {
        all: cols.all,
        numeric: cols.numeric,
        categorical: cols.categorical,
        date: cols.date,
        geo: cols.geo,
      },
      display: {
        supported: CHART_KINDS.has(kind) || isNativeCard,
        current: b.display || (isNativeCard ? 'both' : 'chart'),
        options: [
          { value: 'chart', label: 'Chart' },
          { value: 'both', label: 'Chart + Table' },
          { value: 'table', label: 'Table' },
        ],
      },
      sort: {
        supported: STANDARD_SORT_KINDS.has(kind) || kind === 'dumbbell',
        current: typeof b.sort === 'string' ? b.sort : (b.sort && typeof b.sort === 'object' ? `${b.sort.field}:${b.sort.dir || 'asc'}` : 'none'),
        options: sortOptions,
      },
      span: {
        current: Number.isInteger(b.span) ? b.span : 12,
        options: [4, 6, 8, 12],
      },
      supportsLimit: kind === 'bar',
      supportsSeries: kind === 'bar' || kind === 'line' || kind === 'area',
    },
    formatting: {
      number_format: {
        supported: NUMBER_FORMAT_KINDS.has(kind),
        current: b.number_format || 'auto',
        options: [
          { value: 'auto', label: 'Auto' },
          { value: 'compact', label: 'Compact ($1.2M)' },
          { value: 'exact', label: 'Exact ($1,200,000)' },
          { value: 'percent', label: 'Percent (42.5%)' },
          { value: 'integer', label: 'Integer (1,200)' },
        ],
      },
      density: {
        current: b.density || 'comfortable',
        options: [
          { value: 'compact', label: 'Compact' },
          { value: 'comfortable', label: 'Comfortable' },
          { value: 'spacious', label: 'Spacious' },
        ],
      },
      show_values: {
        supported: SHOW_VALUES_KINDS.has(kind),
        current: b.show_values === true,
      },
      variants: KIND_VARIANTS[kind] || [],
      collapsible: {
        supported: true,
        current: Boolean(b.collapsible),
      },
    },
  };
}

/**
 * Pure 0ms block transformation for applying an Adjacent Look or inspector patch.
 * Returns a clean, Gate-2-compatible block spec without mutating the input block.
 */
export function applyAdjacentLook(block, look, datasetSchema = null) {
  if (!block || typeof block !== 'object') {
    throw new Error('applyAdjacentLook requires a block object');
  }
  if (!look || typeof look !== 'object') return cloneShallow(block);

  const schema = normalizeSchema(datasetSchema, block);
  const cols = classifyColumns(schema);
  const patch = look.patch && typeof look.patch === 'object' ? look.patch : {};

  // 1. Native card promotion or native_card display update
  if (block.kind === 'native_card') {
    const targetKind = look.kind || patch.kind;
    if (targetKind && targetKind !== 'native_card') {
      const overrides = stripUndefined({
        ...patch,
        ...(look.variant && look.variant !== 'default' ? { variant: look.variant } : {}),
      });
      delete overrides.kind;
      return promoteNativeCardToBlock(block, targetKind, overrides);
    }
    const next = { ...cloneShallow(block), ...cloneShallow(patch) };
    for (const k of ['display', 'density', 'span', 'title', 'subtitle', 'collapsible', 'default_collapsed']) {
      if (look[k] !== undefined) next[k] = look[k];
    }
    return stripUndefined(next);
  }

  // 2. Kind switch (e.g., bar -> line, bar -> table, line -> combo, etc.)
  const targetKind = look.kind || patch.kind;
  const targetVariant = look.variant !== undefined ? look.variant : patch.variant;
  if (targetKind && targetKind !== block.kind) {
    const mapped = mapBlockToKind(block, targetKind, targetVariant, schema, cols);
    const merged = { ...mapped, ...cloneShallow(patch) };
    merged.kind = targetKind;
    if (targetVariant && targetVariant !== 'default') merged.variant = targetVariant;
    else if (targetVariant === 'default') delete merged.variant;
    return stripUndefined(merged);
  }

  // 3. Same-kind variant, organization, or formatting update
  const next = cloneShallow(block);
  const directFields = [
    'variant', 'display', 'density', 'sort', 'show_values', 'number_format',
    'span', 'title', 'subtitle', 'collapsible', 'default_collapsed', 'limit',
    'orientation', 'stack', 'x', 'y', 'series', 'benchmark_col', 'target',
    'target_col', 'bar_y', 'line_y', 'stage_col', 'value_col', 'step_col',
    'type_col', 'category_col', 'start_col', 'end_col', 'region_col',
    'color_scale', 'x_label', 'y_label', 'y2_label', 'format',
  ];
  const combined = { ...look, ...patch };
  for (const k of directFields) {
    if (Object.hasOwn(combined, k)) {
      if (combined[k] === undefined || combined[k] === null || combined[k] === '') delete next[k];
      else next[k] = cloneShallow(combined[k]);
    }
  }

  // Normalize canonical defaults so stored YAML stays clean & minimal
  if (next.variant === 'default') delete next.variant;
  if (next.density === 'comfortable') delete next.density;
  if (next.number_format === 'auto') delete next.number_format;
  if (next.sort === 'none') delete next.sort;
  if (next.display === 'chart' && CHART_KINDS.has(next.kind)) delete next.display;

  // Keep bar orientation/stack synchronized with variant changes
  if (next.kind === 'bar' && Object.hasOwn(combined, 'variant')) {
    const v = combined.variant;
    if (v === 'horizontal' || v === 'ranked' || v === 'bullet') next.orientation = 'horizontal';
    else if (v === 'vertical') next.orientation = 'vertical';
    if (v === 'stacked') next.stack = true;
    else if (v === 'stacked_100') next.stack = '100%';
    else if (v === 'grouped') delete next.stack;
    if (v === 'ranked' && !next.sort) next.sort = 'value_desc';
    if ((v === 'stacked' || v === 'stacked_100' || v === 'grouped') && !next.series && cols.secondaryDim) {
      next.series = cols.secondaryDim;
    }
  }
  if (next.kind === 'area' && (next.variant === 'stacked' || next.variant === 'stacked_100') && !next.series && cols.secondaryDim) {
    next.series = cols.secondaryDim;
  }

  return stripUndefined(next);
}
