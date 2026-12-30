-- ============================================================================
-- ForkOps Core · Additive Migration 0009 · Point-in-Time Bitemporal Deal View
-- (`forkops_query.v_deals_as_of`)
-- (ForkOps 17 · M2 · Vanilla PostgreSQL 16+ · Apache-2.0)
--
-- 1. Appends Read ABI v1.0 security-barrier view `forkops_query.v_deals_as_of`
--    (`security_barrier = true, security_invoker = false`), granted strictly to
--    `forkops_package_reader`.
-- 2. Parameterized by transaction-local `forkops.as_of_date`:
--      - Unset / empty: defaults to `now()`.
--      - ISO date (`YYYY-MM-DD`): resolves end-of-day in the workspace's
--        canonical IANA timezone (`((date + 1)::timestamp AT TIME ZONE ws_tz) - 1us`).
--      - Naive ISO timestamp: interpreted in the workspace's IANA timezone.
--      - ISO timestamptz: exact timestamp with time zone.
--      - Malformed string: fails closed (NULL -> 0 rows).
-- 3. Primary source is bitemporal `public.deal_versions` (`dv.valid_during @>
--    as_of_ts AND NOT dv.is_deleted`, leveraging the GiST index from 0004),
--    with seamless fallback to the latest `public.snapshot_deals` snapshot
--    (`taken_at <= as_of_ts`) when a demo/legacy workspace has no
--    `deal_versions` rows covering `as_of_ts`.
-- 4. Enforces identical fail-closed `forkops.team_id` and Viewer `row_scope`
--    (`scope_owner_email`, `scope_segment`, `scope_pipeline_id`) predicates as
--    `v_deals` / `v_deal_timeline`, and exposes point-in-time-safe columns
--    matching `v_deals` / `v_deal_timeline` names & types (plus safe B2B
--    company firmographics and creation-immutable `original_source`).
--
-- Safe to replay idempotently on vanilla PostgreSQL 16+ and hosted PostgreSQL;
-- Read ABI v1.0 strictly append-only with zero breaking changes.
-- ============================================================================

-- Fast latest-snapshot-before-as_of lookup for demo/legacy fallback path.
CREATE INDEX IF NOT EXISTS idx_snapshots_team_taken_at
  ON public.snapshots (team_id, taken_at DESC, snapshot_id DESC);

-- Fail-closed Read ABI v1.0 point-in-time deal view (46 columns).
CREATE OR REPLACE VIEW forkops_query.v_deals_as_of
  WITH (security_barrier = true, security_invoker = false) AS
WITH base_ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    NULLIF(btrim(pg_catalog.current_setting('forkops.as_of_date', true)), '') AS raw_as_of,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') AS scope_owner_email,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') AS scope_segment,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') AS scope_pipeline_id
),
tz_ctx AS MATERIALIZED (
  SELECT
    bc.tid,
    bc.raw_as_of,
    bc.scope_owner_email,
    bc.scope_segment,
    bc.scope_pipeline_id,
    COALESCE(
      (
        SELECT
          CASE
            WHEN w_norm.tz_norm IN (
              'America/Chicago', 'America/New_York', 'America/Denver', 'America/Los_Angeles',
              'America/Phoenix', 'America/Anchorage', 'Pacific/Honolulu', 'America/Toronto',
              'America/Vancouver', 'Europe/London', 'Europe/Dublin', 'Europe/Paris',
              'Europe/Berlin', 'Europe/Amsterdam', 'Asia/Tokyo', 'Asia/Singapore',
              'Australia/Sydney', 'Pacific/Auckland', 'UTC'
            ) THEN w_norm.tz_norm
            WHEN pg_catalog.length(w_norm.tz_norm) <= 64
                 AND EXISTS (
                   SELECT 1 FROM pg_catalog.pg_timezone_names ptn WHERE ptn.name = w_norm.tz_norm
                 )
              THEN w_norm.tz_norm
            ELSE 'America/Chicago'
          END
        FROM (
          SELECT
            CASE COALESCE(NULLIF(pg_catalog.btrim(COALESCE(w_tz.timezone, '')), ''), 'America/Chicago')
              WHEN 'US/Eastern' THEN 'America/New_York'
              WHEN 'US/Central' THEN 'America/Chicago'
              WHEN 'US/Mountain' THEN 'America/Denver'
              WHEN 'US/Pacific' THEN 'America/Los_Angeles'
              WHEN 'US/Arizona' THEN 'America/Phoenix'
              WHEN 'US/Alaska' THEN 'America/Anchorage'
              WHEN 'US/Hawaii' THEN 'Pacific/Honolulu'
              WHEN 'Canada/Eastern' THEN 'America/Toronto'
              WHEN 'Canada/Central' THEN 'America/Winnipeg'
              WHEN 'Canada/Mountain' THEN 'America/Edmonton'
              WHEN 'Canada/Pacific' THEN 'America/Vancouver'
              WHEN 'Canada/Atlantic' THEN 'America/Halifax'
              WHEN 'EST5EDT' THEN 'America/New_York'
              WHEN 'CST6CDT' THEN 'America/Chicago'
              WHEN 'MST7MDT' THEN 'America/Denver'
              WHEN 'PST8PDT' THEN 'America/Los_Angeles'
              WHEN 'GB' THEN 'Europe/London'
              WHEN 'GB-Eire' THEN 'Europe/London'
              WHEN 'Eire' THEN 'Europe/Dublin'
              WHEN 'Japan' THEN 'Asia/Tokyo'
              WHEN 'Singapore' THEN 'Asia/Singapore'
              WHEN 'Hongkong' THEN 'Asia/Hong_Kong'
              WHEN 'NZ' THEN 'Pacific/Auckland'
              WHEN 'GMT' THEN 'Etc/GMT'
              WHEN 'GMT0' THEN 'Etc/GMT'
              WHEN 'Greenwich' THEN 'Etc/GMT'
              WHEN 'Universal' THEN 'UTC'
              WHEN 'Zulu' THEN 'UTC'
              ELSE COALESCE(NULLIF(pg_catalog.btrim(COALESCE(w_tz.timezone, '')), ''), 'America/Chicago')
            END AS tz_norm
          FROM public.workspaces w_tz
          WHERE w_tz.team_id = bc.tid
        ) w_norm
      ),
      'America/Chicago'
    ) AS ws_tz
  FROM base_ctx bc
),
ctx AS (
  SELECT
    tc.tid,
    tc.ws_tz,
    tc.scope_owner_email,
    tc.scope_segment,
    tc.scope_pipeline_id,
    CASE
      WHEN tc.tid IS NULL THEN NULL::timestamptz
      WHEN tc.raw_as_of IS NULL THEN now()
      WHEN tc.raw_as_of ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        THEN (((tc.raw_as_of::date + 1)::timestamp AT TIME ZONE tc.ws_tz) - interval '1 microsecond')
      WHEN tc.raw_as_of ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?$'
        THEN (tc.raw_as_of::timestamp AT TIME ZONE tc.ws_tz)
      WHEN tc.raw_as_of ~* '^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?\s*(Z|[+-][0-9]{2}(:?[0-9]{2})?)$'
        THEN tc.raw_as_of::timestamptz
      ELSE NULL::timestamptz
    END AS as_of_ts,
    LEAST(12, GREATEST(1, COALESCE(wsp.fiscal_year_start_month, 2)::int)) AS fy_start,
    COALESCE(wsp.revenue_field, 'amount') AS revenue_field,
    NULLIF(btrim(wsp.default_pipeline_id), '') AS wsp_default_pipeline_id,
    wsp.excluded_deal_types
  FROM tz_ctx tc
  LEFT JOIN public.workspace_semantic_profile wsp
    ON wsp.team_id = tc.tid
),
has_dv AS (
  SELECT EXISTS (
    SELECT 1
    FROM public.deal_versions dv0
    CROSS JOIN ctx
    WHERE ctx.tid IS NOT NULL
      AND ctx.as_of_ts IS NOT NULL
      AND dv0.team_id = ctx.tid
      AND dv0.valid_during @> ctx.as_of_ts
  ) AS flag
),
fallback_snap AS (
  SELECT s.team_id, s.snapshot_id, s.taken_at, s.is_demo
  FROM public.snapshots s
  CROSS JOIN ctx
  CROSS JOIN has_dv
  WHERE NOT has_dv.flag
    AND ctx.tid IS NOT NULL
    AND ctx.as_of_ts IS NOT NULL
    AND s.team_id = ctx.tid
    AND s.taken_at <= ctx.as_of_ts
    AND EXISTS (
      SELECT 1
      FROM public.snapshot_deals sd0
      WHERE sd0.team_id = s.team_id
        AND sd0.snapshot_id = s.snapshot_id
    )
  ORDER BY s.taken_at DESC, s.snapshot_id DESC
  LIMIT 1
),
raw_rows AS (
  -- --------------------------------------------------------------------------
  -- 1. Primary Path: Bitemporal `public.deal_versions` via GiST range lookup
  -- --------------------------------------------------------------------------
  SELECT
    dv.team_id,
    dv.source_system,
    dv.external_id,
    CASE WHEN dv.source_system = 'hubspot' THEN dv.external_id ELSE NULL::text END AS hubspot_id,
    dv.basis,
    dv.dealname,
    dv.pipeline_id,
    dv.dealstage_id,
    dv.dealstage,
    dv.amount,
    CASE
      WHEN ctx.revenue_field = 'amount' THEN dv.amount
      WHEN ctx.revenue_field = 'amount_in_home_currency' THEN
        CASE
          WHEN dv.revenue_fields->>'calibrated_revenue_field' = 'amount_in_home_currency'
            THEN dv.calibrated_amount
          WHEN btrim(COALESCE(dv.revenue_fields->>'amount_in_home_currency', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(dv.revenue_fields->>'amount_in_home_currency')::numeric
          WHEN dv.calibrated_amount IS NOT NULL AND dv.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN dv.calibrated_amount
          ELSE NULL::numeric
        END
      WHEN ctx.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN dv.revenue_fields->>'calibrated_revenue_field' = ctx.revenue_field
            THEN dv.calibrated_amount
          WHEN btrim(COALESCE(dv.revenue_fields->>substring(ctx.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(dv.revenue_fields->>substring(ctx.revenue_field FROM 15))::numeric
          WHEN dv.calibrated_amount IS NOT NULL AND dv.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN dv.calibrated_amount
          ELSE NULL::numeric
        END
      ELSE COALESCE(dv.calibrated_amount, dv.amount)
    END AS effective_amount,
    dv.closedate,
    COALESCE(dv.createdate, d.createdate) AS createdate,
    dv.owner_id,
    dv.owner_email,
    dv.dealtype,
    dv.forecast_category,
    dv.segment,
    COALESCE(
      NULLIF(btrim(dv.revenue_fields->>'original_source'), ''),
      NULLIF(btrim(dv.revenue_fields->>'hs_analytics_source'), ''),
      NULLIF(btrim(d.revenue_fields->>'original_source'), ''),
      NULLIF(btrim(d.custom_fields->>'hs_analytics_source'), '')
    ) AS original_source,
    COALESCE(
      NULLIF(dv.primary_company_id, ''),
      NULLIF(dv.revenue_fields->>'primary_company_id', ''),
      NULLIF(d.primary_company_id, ''),
      NULLIF(d.revenue_fields->>'primary_company_id', '')
    ) AS primary_company_id,
    dv.revenue_fields
  FROM public.deal_versions dv
  CROSS JOIN ctx
  CROSS JOIN has_dv
  LEFT JOIN public.deals d
    ON dv.source_system = 'hubspot'
   AND d.team_id = dv.team_id
   AND d.hubspot_id = dv.external_id
  WHERE has_dv.flag
    AND ctx.tid IS NOT NULL
    AND ctx.as_of_ts IS NOT NULL
    AND dv.team_id = ctx.tid
    AND dv.valid_during @> ctx.as_of_ts
    AND NOT dv.is_deleted
    AND (
      ctx.scope_owner_email IS NULL
      OR lower(btrim(COALESCE(dv.owner_email, ''))) = lower(ctx.scope_owner_email)
    )
    AND (
      ctx.scope_segment IS NULL
      OR lower(btrim(COALESCE(dv.segment, ''))) = lower(ctx.scope_segment)
    )
    AND (
      ctx.scope_pipeline_id IS NULL
      OR COALESCE(NULLIF(btrim(dv.pipeline_id), ''), 'default') = ctx.scope_pipeline_id
    )

  UNION ALL

  -- --------------------------------------------------------------------------
  -- 2. Fallback Path: Latest `public.snapshot_deals` snapshot <= `as_of_ts`
  --    (for demo/legacy workspaces with no `deal_versions` covering `as_of_ts`)
  -- --------------------------------------------------------------------------
  SELECT
    sd.team_id,
    'hubspot'::text AS source_system,
    sd.hubspot_id AS external_id,
    sd.hubspot_id,
    CASE WHEN fs.is_demo THEN 'demo'::text ELSE 'snapshot'::text END AS basis,
    sd.dealname,
    COALESCE(sd.pipeline_id, d.pipeline_id) AS pipeline_id,
    sd.dealstage_id,
    sd.dealstage,
    sd.amount,
    CASE
      WHEN ctx.revenue_field = 'amount' THEN sd.amount
      WHEN ctx.revenue_field = 'amount_in_home_currency' THEN
        CASE
          WHEN sd.revenue_fields->>'calibrated_revenue_field' = 'amount_in_home_currency'
            THEN sd.calibrated_amount
          WHEN btrim(COALESCE(sd.revenue_fields->>'amount_in_home_currency', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(sd.revenue_fields->>'amount_in_home_currency')::numeric
          WHEN sd.calibrated_amount IS NOT NULL AND sd.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN sd.calibrated_amount
          WHEN sd.pipeline_id IS NULL
           AND btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', d.revenue_fields->>'amount_in_home_currency', ''))
               ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', d.revenue_fields->>'amount_in_home_currency'))::numeric
          WHEN sd.revenue_fields IS NULL
            OR (
              sd.revenue_fields->>'calibrated_revenue_field' IS DISTINCT FROM 'amount_in_home_currency'
              AND NOT (sd.revenue_fields ? 'amount_in_home_currency')
            )
            THEN sd.amount
          ELSE NULL::numeric
        END
      WHEN ctx.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN sd.revenue_fields->>'calibrated_revenue_field' = ctx.revenue_field
            THEN sd.calibrated_amount
          WHEN btrim(COALESCE(sd.revenue_fields->>substring(ctx.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(sd.revenue_fields->>substring(ctx.revenue_field FROM 15))::numeric
          WHEN sd.calibrated_amount IS NOT NULL AND sd.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN sd.calibrated_amount
          WHEN sd.pipeline_id IS NULL
           AND btrim(COALESCE(d.custom_fields->>substring(ctx.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(d.custom_fields->>substring(ctx.revenue_field FROM 15))::numeric
          WHEN sd.revenue_fields IS NULL
            OR (
              sd.revenue_fields->>'calibrated_revenue_field' IS DISTINCT FROM ctx.revenue_field
              AND NOT (sd.revenue_fields ? substring(ctx.revenue_field FROM 15))
            )
            THEN sd.amount
          ELSE NULL::numeric
        END
      ELSE COALESCE(sd.calibrated_amount, sd.amount)
    END AS effective_amount,
    sd.closedate,
    COALESCE(sd.createdate, d.createdate) AS createdate,
    NULL::text AS owner_id,
    sd.owner_email,
    COALESCE(sd.dealtype, d.dealtype) AS dealtype,
    sd.forecast_category,
    sd.segment,
    COALESCE(
      NULLIF(btrim(sd.revenue_fields->>'original_source'), ''),
      NULLIF(btrim(sd.revenue_fields->>'hs_analytics_source'), ''),
      NULLIF(btrim(d.revenue_fields->>'original_source'), ''),
      NULLIF(btrim(d.custom_fields->>'hs_analytics_source'), '')
    ) AS original_source,
    COALESCE(
      NULLIF(sd.primary_company_id, ''),
      NULLIF(sd.revenue_fields->>'primary_company_id', ''),
      NULLIF(d.primary_company_id, ''),
      NULLIF(d.revenue_fields->>'primary_company_id', '')
    ) AS primary_company_id,
    COALESCE(sd.revenue_fields, d.revenue_fields, '{}'::jsonb) AS revenue_fields
  FROM fallback_snap fs
  CROSS JOIN ctx
  CROSS JOIN has_dv
  JOIN public.snapshot_deals sd
    ON sd.team_id = fs.team_id
   AND sd.snapshot_id = fs.snapshot_id
  LEFT JOIN public.deals d
    ON d.team_id = sd.team_id
   AND d.hubspot_id = sd.hubspot_id
  WHERE NOT has_dv.flag
    AND ctx.tid IS NOT NULL
    AND ctx.as_of_ts IS NOT NULL
    AND sd.team_id = ctx.tid
    AND (
      ctx.scope_owner_email IS NULL
      OR lower(btrim(COALESCE(sd.owner_email, ''))) = lower(ctx.scope_owner_email)
    )
    AND (
      ctx.scope_segment IS NULL
      OR lower(btrim(COALESCE(sd.segment, ''))) = lower(ctx.scope_segment)
    )
    AND (
      ctx.scope_pipeline_id IS NULL
      OR COALESCE(NULLIF(btrim(COALESCE(sd.pipeline_id, d.pipeline_id)), ''), 'default') = ctx.scope_pipeline_id
    )
)
SELECT
  ctx.as_of_ts AS as_of_at,
  rr.source_system,
  rr.external_id,
  rr.hubspot_id,
  rr.basis,
  rr.dealname,
  rr.pipeline_id,
  CASE
    WHEN calc1.default_pid IS NOT NULL
      THEN (COALESCE(NULLIF(btrim(rr.pipeline_id), ''), 'default') IS NOT DISTINCT FROM calc1.default_pid)
    WHEN ps.is_default_pipeline IS NOT NULL THEN ps.is_default_pipeline
    ELSE true
  END AS is_default_pipeline,
  rr.dealstage_id,
  rr.dealstage,
  calc1.eff_stage_class AS stage_class,
  ps.display_order AS stage_order,
  (calc1.eff_stage_class = 'open') AS is_open,
  (calc1.eff_stage_class = 'closed_won') AS is_closed_won,
  (calc1.eff_stage_class = 'closed_lost') AS is_closed_lost,
  rr.amount,
  rr.effective_amount AS canonical_amount,
  rr.effective_amount,
  rr.closedate,
  rr.createdate,
  calc3.close_fy_label AS fiscal_year,
  CASE
    WHEN calc1.close_local IS NULL THEN NULL::text
    ELSE calc3.close_fy_label
         || ' Q'
         || ((((EXTRACT(MONTH FROM calc1.close_local)::int - ctx.fy_start + 12) % 12) / 3) + 1)::text
  END AS fiscal_quarter,
  CASE
    WHEN calc1.close_local IS NULL THEN NULL::text
    ELSE calc3.close_fy_label
         || ' '
         || (ARRAY['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'])[
           EXTRACT(MONTH FROM calc1.close_local)::int
         ]
  END AS fiscal_month,
  CASE
    WHEN calc1.create_local IS NULL THEN NULL::text
    ELSE calc3.create_fy_label
         || ' Q'
         || ((((EXTRACT(MONTH FROM calc1.create_local)::int - ctx.fy_start + 12) % 12) / 3) + 1)::text
  END AS created_fiscal_quarter,
  CASE
    WHEN calc1.close_local IS NOT NULL AND calc1.create_local IS NOT NULL
      THEN GREATEST(0, (calc1.close_local - calc1.create_local))::integer
    ELSE NULL::integer
  END AS cycle_days,
  CASE
    WHEN calc1.eff_stage_class = 'open' AND calc1.create_local IS NOT NULL
      THEN GREATEST(0, (calc1.as_of_local - calc1.create_local))::integer
    ELSE NULL::integer
  END AS age_days,
  CASE
    WHEN rr.effective_amount IS NULL THEN NULL::text
    WHEN rr.effective_amount < 10000 THEN '<$10k'
    WHEN rr.effective_amount < 25000 THEN '$10–25k'
    WHEN rr.effective_amount < 50000 THEN '$25–50k'
    WHEN rr.effective_amount < 100000 THEN '$50–100k'
    ELSE '$100k+'
  END AS deal_size_band,
  COALESCE(rr.owner_id, r.hubspot_owner_id) AS owner_id,
  rr.owner_email,
  r.name AS owner_name,
  rr.dealtype,
  rr.forecast_category,
  rr.segment,
  rr.original_source,
  rr.primary_company_id,
  c.name AS company_name,
  COALESCE(c.industry, NULLIF(rr.revenue_fields->>'company_industry', '')) AS company_industry,
  COALESCE(c.numberofemployees::text, NULLIF(rr.revenue_fields->>'company_size', '')) AS company_size,
  c.city AS company_city,
  c.state AS company_state,
  c.country AS company_country,
  c.postal_code AS company_postal_code,
  COALESCE(NULLIF(btrim(c.state_code), ''), calc3.norm_state) AS company_state_code,
  COALESCE(NULLIF(btrim(c.country_code), ''), calc2.norm_country) AS company_country_code,
  rr.revenue_fields,
  COALESCE(
    ctx.excluded_deal_types IS NOT NULL
    AND NULLIF(lower(btrim(rr.dealtype)), '') IS NOT NULL
    AND lower(btrim(rr.dealtype)) = ANY(ctx.excluded_deal_types),
    false
  ) AS is_excluded_deal_type
FROM raw_rows rr
CROSS JOIN ctx
LEFT JOIN public.sync_state ss_pipe
  ON ss_pipe.team_id = rr.team_id
 AND ss_pipe.key = rr.source_system || '.pipeline_id'
LEFT JOIN public.reps r
  ON r.team_id = rr.team_id
 AND r.email = lower(rr.owner_email)
LEFT JOIN public.companies c
  ON c.team_id = rr.team_id
 AND c.hubspot_id = rr.primary_company_id
LEFT JOIN public.pipeline_stages ps
  ON ps.team_id = rr.team_id
 AND ps.pipeline_id = COALESCE(NULLIF(btrim(rr.pipeline_id), ''), 'default')
 AND ps.stage_id = rr.dealstage_id
CROSS JOIN LATERAL (
  SELECT
    (ctx.as_of_ts AT TIME ZONE ctx.ws_tz)::date AS as_of_local,
    CASE
      WHEN rr.closedate IS NULL THEN NULL::date
      ELSE (rr.closedate AT TIME ZONE ctx.ws_tz)::date
    END AS close_local,
    CASE
      WHEN rr.createdate IS NULL THEN NULL::date
      ELSE (rr.createdate AT TIME ZONE ctx.ws_tz)::date
    END AS create_local,
    COALESCE(
      ps.stage_class,
      CASE
        WHEN lower(btrim(COALESCE(rr.dealstage, ''))) IN ('closed won', 'closedwon')
          OR lower(btrim(COALESCE(rr.dealstage_id, ''))) IN ('closed won', 'closedwon')
          THEN 'closed_won'
        WHEN lower(btrim(COALESCE(rr.dealstage, ''))) IN ('closed lost', 'closedlost')
          OR lower(btrim(COALESCE(rr.dealstage_id, ''))) IN ('closed lost', 'closedlost')
          THEN 'closed_lost'
        ELSE 'open'
      END
    ) AS eff_stage_class,
    COALESCE(
      ctx.wsp_default_pipeline_id,
      NULLIF(btrim(ss_pipe.value), '')
    ) AS default_pid,
    btrim(regexp_replace(replace(lower(COALESCE(c.country, '')), '.', ''), '\s+', ' ', 'g')) AS country_clean,
    btrim(
      regexp_replace(
        btrim(
          regexp_replace(
            replace(replace(replace(lower(COALESCE(c.state, '')), '.', ''), '-', ' '), ',', ' '),
            '\s+', ' ', 'g'
          )
        ),
        '(?:^us\s+|\s+(?:us|usa)$)', '', 'g'
      )
    ) AS state_clean
) calc1
CROSS JOIN LATERAL (
  SELECT
    CASE
      WHEN calc1.close_local IS NULL THEN NULL::integer
      ELSE EXTRACT(YEAR FROM calc1.close_local)::int
           + CASE WHEN ctx.fy_start > 1 AND EXTRACT(MONTH FROM calc1.close_local)::int >= ctx.fy_start THEN 1 ELSE 0 END
    END AS close_fy,
    CASE
      WHEN calc1.create_local IS NULL THEN NULL::integer
      ELSE EXTRACT(YEAR FROM calc1.create_local)::int
           + CASE WHEN ctx.fy_start > 1 AND EXTRACT(MONTH FROM calc1.create_local)::int >= ctx.fy_start THEN 1 ELSE 0 END
    END AS create_fy,
    CASE
      WHEN calc1.country_clean IN ('', 'n/a', 'na', 'none', 'null', 'unknown', '--', '-') THEN NULL::text
      WHEN calc1.country_clean IN ('us', 'usa', 'u s', 'u s a', 'united states', 'united states of america', 'america') THEN 'US'
      WHEN calc1.country_clean IN ('uk', 'gb', 'gbr', 'united kingdom', 'great britain', 'britain', 'england', 'scotland', 'wales', 'northern ireland') THEN 'GB'
      WHEN calc1.country_clean IN ('ca', 'can', 'canada') THEN 'CA'
      WHEN calc1.country_clean IN ('de', 'deu', 'germany', 'deutschland') THEN 'DE'
      WHEN calc1.country_clean IN ('fr', 'fra', 'france') THEN 'FR'
      WHEN calc1.country_clean IN ('au', 'aus', 'australia') THEN 'AU'
      WHEN calc1.country_clean IN ('in', 'ind', 'india') THEN 'IN'
      WHEN calc1.country_clean IN ('jp', 'jpn', 'japan') THEN 'JP'
      WHEN calc1.country_clean IN ('ie', 'irl', 'ireland') THEN 'IE'
      WHEN calc1.country_clean IN ('nl', 'nld', 'netherlands', 'the netherlands', 'holland') THEN 'NL'
      WHEN calc1.country_clean IN ('es', 'esp', 'spain') THEN 'ES'
      WHEN calc1.country_clean IN ('it', 'ita', 'italy') THEN 'IT'
      WHEN calc1.country_clean IN ('br', 'bra', 'brazil') THEN 'BR'
      WHEN calc1.country_clean IN ('mx', 'mex', 'mexico') THEN 'MX'
      WHEN calc1.country_clean IN ('sg', 'sgp', 'singapore') THEN 'SG'
      WHEN calc1.country_clean IN ('il', 'isr', 'israel') THEN 'IL'
      WHEN calc1.country_clean IN ('se', 'swe', 'sweden') THEN 'SE'
      WHEN calc1.country_clean IN ('no', 'nor', 'norway') THEN 'NO'
      WHEN calc1.country_clean IN ('dk', 'dnk', 'denmark') THEN 'DK'
      WHEN calc1.country_clean IN ('fi', 'fin', 'finland') THEN 'FI'
      WHEN calc1.country_clean IN ('ch', 'che', 'switzerland') THEN 'CH'
      WHEN calc1.country_clean IN ('at', 'aut', 'austria') THEN 'AT'
      WHEN calc1.country_clean IN ('be', 'bel', 'belgium') THEN 'BE'
      WHEN calc1.country_clean IN ('pl', 'pol', 'poland') THEN 'PL'
      WHEN calc1.country_clean IN ('pt', 'prt', 'portugal') THEN 'PT'
      WHEN calc1.country_clean IN ('nz', 'nzl', 'new zealand') THEN 'NZ'
      WHEN calc1.country_clean IN ('kr', 'kor', 'south korea', 'republic of korea', 'korea') THEN 'KR'
      WHEN calc1.country_clean IN ('cn', 'chn', 'china') THEN 'CN'
      WHEN calc1.country_clean IN ('za', 'zaf', 'south africa') THEN 'ZA'
      WHEN calc1.country_clean IN ('ae', 'are', 'uae', 'united arab emirates') THEN 'AE'
      WHEN calc1.country_clean IN ('hk', 'hkg', 'hong kong') THEN 'HK'
      WHEN calc1.country_clean IN ('tw', 'twn', 'taiwan') THEN 'TW'
      WHEN calc1.country_clean IN ('ar', 'arg', 'argentina') THEN 'AR'
      WHEN calc1.country_clean IN ('cl', 'chl', 'chile') THEN 'CL'
      WHEN calc1.country_clean IN ('co', 'col', 'colombia') THEN 'CO'
      WHEN calc1.country_clean IN ('cz', 'cze', 'czechia', 'czech republic') THEN 'CZ'
      WHEN calc1.country_clean IN ('gr', 'grc', 'greece') THEN 'GR'
      WHEN calc1.country_clean IN ('hu', 'hun', 'hungary') THEN 'HU'
      WHEN calc1.country_clean IN ('id', 'idn', 'indonesia') THEN 'ID'
      WHEN calc1.country_clean IN ('my', 'mys', 'malaysia') THEN 'MY'
      WHEN calc1.country_clean IN ('ph', 'phl', 'philippines') THEN 'PH'
      WHEN calc1.country_clean IN ('ro', 'rou', 'romania') THEN 'RO'
      WHEN calc1.country_clean IN ('sa', 'sau', 'saudi arabia') THEN 'SA'
      WHEN calc1.country_clean IN ('th', 'tha', 'thailand') THEN 'TH'
      WHEN calc1.country_clean IN ('tr', 'tur', 'turkey', 'turkiye') THEN 'TR'
      WHEN calc1.country_clean IN ('ua', 'ukr', 'ukraine') THEN 'UA'
      WHEN calc1.country_clean IN ('vn', 'vnm', 'vietnam', 'viet nam') THEN 'VN'
      WHEN calc1.country_clean = 'namibia' THEN 'NA'
      WHEN calc1.country_clean ~ '^[a-z]{2}$' AND upper(calc1.country_clean) = ANY (ARRAY[
        'AD','AE','AF','AG','AI','AL','AM','AO','AQ','AR','AS','AT','AU','AW','AX','AZ',
        'BA','BB','BD','BE','BF','BG','BH','BI','BJ','BL','BM','BN','BO','BQ','BR','BS','BT','BV','BW','BY','BZ',
        'CA','CC','CD','CF','CG','CH','CI','CK','CL','CM','CN','CO','CR','CU','CV','CW','CX','CY','CZ',
        'DE','DJ','DK','DM','DO','DZ','EC','EE','EG','EH','ER','ES','ET','FI','FJ','FK','FM','FO','FR',
        'GA','GB','GD','GE','GF','GG','GH','GI','GL','GM','GN','GP','GQ','GR','GS','GT','GU','GW','GY',
        'HK','HM','HN','HR','HT','HU','ID','IE','IL','IM','IN','IO','IQ','IR','IS','IT','JE','JM','JO','JP',
        'KE','KG','KH','KI','KM','KN','KP','KR','KW','KY','KZ','LA','LB','LC','LI','LK','LR','LS','LT','LU','LV','LY',
        'MA','MC','MD','ME','MF','MG','MH','MK','ML','MM','MN','MO','MP','MQ','MR','MS','MT','MU','MV','MW','MX','MY','MZ',
        'NC','NE','NF','NG','NI','NL','NO','NP','NR','NU','NZ','OM',
        'PA','PE','PF','PG','PH','PK','PL','PM','PN','PR','PS','PT','PW','PY','QA',
        'RE','RO','RS','RU','RW','SA','SB','SC','SD','SE','SG','SH','SI','SJ','SK','SL','SM','SN','SO','SR','SS','ST','SV','SX','SY','SZ',
        'TC','TD','TF','TG','TH','TJ','TK','TL','TM','TN','TO','TR','TT','TV','TW','TZ',
        'UA','UG','UM','US','UY','UZ','VA','VC','VE','VG','VI','VN','VU','WF','WS','YE','YT','ZA','ZM','ZW'
      ]) THEN upper(calc1.country_clean)
      ELSE NULL::text
    END AS norm_country
) calc2
CROSS JOIN LATERAL (
  SELECT
    CASE
      WHEN calc2.close_fy IS NULL THEN NULL::text
      WHEN calc2.close_fy BETWEEN 2000 AND 2099 THEN 'FY' || lpad((calc2.close_fy % 100)::text, 2, '0')
      ELSE 'FY' || calc2.close_fy::text
    END AS close_fy_label,
    CASE
      WHEN calc2.create_fy IS NULL THEN NULL::text
      WHEN calc2.create_fy BETWEEN 2000 AND 2099 THEN 'FY' || lpad((calc2.create_fy % 100)::text, 2, '0')
      ELSE 'FY' || calc2.create_fy::text
    END AS create_fy_label,
    CASE
      WHEN calc2.norm_country IS NOT NULL AND calc2.norm_country <> 'US' THEN NULL::text
      WHEN calc1.state_clean IN ('al', 'alabama', 'ala') THEN 'AL'
      WHEN calc1.state_clean IN ('ak', 'alaska') THEN 'AK'
      WHEN calc1.state_clean IN ('az', 'arizona', 'ariz') THEN 'AZ'
      WHEN calc1.state_clean IN ('ar', 'arkansas', 'ark') THEN 'AR'
      WHEN calc1.state_clean IN ('ca', 'california', 'calif', 'cal') THEN 'CA'
      WHEN calc1.state_clean IN ('co', 'colorado', 'colo') THEN 'CO'
      WHEN calc1.state_clean IN ('ct', 'connecticut', 'conn') THEN 'CT'
      WHEN calc1.state_clean IN ('de', 'delaware', 'del') THEN 'DE'
      WHEN calc1.state_clean IN ('dc', 'd c', 'district of columbia', 'washington dc', 'washington d c') THEN 'DC'
      WHEN calc1.state_clean IN ('fl', 'florida', 'fla') THEN 'FL'
      WHEN calc1.state_clean IN ('ga', 'georgia') THEN 'GA'
      WHEN calc1.state_clean IN ('hi', 'hawaii') THEN 'HI'
      WHEN calc1.state_clean IN ('id', 'idaho') THEN 'ID'
      WHEN calc1.state_clean IN ('il', 'illinois', 'ill') THEN 'IL'
      WHEN calc1.state_clean IN ('in', 'indiana', 'ind') THEN 'IN'
      WHEN calc1.state_clean IN ('ia', 'iowa') THEN 'IA'
      WHEN calc1.state_clean IN ('ks', 'kansas', 'kans', 'kan') THEN 'KS'
      WHEN calc1.state_clean IN ('ky', 'kentucky') THEN 'KY'
      WHEN calc1.state_clean IN ('la', 'louisiana') THEN 'LA'
      WHEN calc1.state_clean IN ('me', 'maine') THEN 'ME'
      WHEN calc1.state_clean IN ('md', 'maryland') THEN 'MD'
      WHEN calc1.state_clean IN ('ma', 'massachusetts', 'mass') THEN 'MA'
      WHEN calc1.state_clean IN ('mi', 'michigan', 'mich') THEN 'MI'
      WHEN calc1.state_clean IN ('mn', 'minnesota', 'minn') THEN 'MN'
      WHEN calc1.state_clean IN ('ms', 'mississippi', 'miss') THEN 'MS'
      WHEN calc1.state_clean IN ('mo', 'missouri') THEN 'MO'
      WHEN calc1.state_clean IN ('mt', 'montana', 'mont') THEN 'MT'
      WHEN calc1.state_clean IN ('ne', 'nebraska', 'nebr', 'neb') THEN 'NE'
      WHEN calc1.state_clean IN ('nv', 'nevada', 'nev') THEN 'NV'
      WHEN calc1.state_clean IN ('nh', 'n h', 'new hampshire') THEN 'NH'
      WHEN calc1.state_clean IN ('nj', 'n j', 'new jersey') THEN 'NJ'
      WHEN calc1.state_clean IN ('nm', 'n m', 'new mexico') THEN 'NM'
      WHEN calc1.state_clean IN ('ny', 'n y', 'new york') THEN 'NY'
      WHEN calc1.state_clean IN ('nc', 'n c', 'north carolina', 'n car') THEN 'NC'
      WHEN calc1.state_clean IN ('nd', 'n d', 'north dakota', 'n dak') THEN 'ND'
      WHEN calc1.state_clean IN ('oh', 'ohio') THEN 'OH'
      WHEN calc1.state_clean IN ('ok', 'oklahoma', 'okla') THEN 'OK'
      WHEN calc1.state_clean IN ('or', 'oregon', 'oreg', 'ore') THEN 'OR'
      WHEN calc1.state_clean IN ('pa', 'pennsylvania', 'penna', 'penn') THEN 'PA'
      WHEN calc1.state_clean IN ('ri', 'r i', 'rhode island') THEN 'RI'
      WHEN calc1.state_clean IN ('sc', 's c', 'south carolina', 's car') THEN 'SC'
      WHEN calc1.state_clean IN ('sd', 's d', 'south dakota', 's dak') THEN 'SD'
      WHEN calc1.state_clean IN ('tn', 'tennessee', 'tenn') THEN 'TN'
      WHEN calc1.state_clean IN ('tx', 'texas', 'tex') THEN 'TX'
      WHEN calc1.state_clean IN ('ut', 'utah') THEN 'UT'
      WHEN calc1.state_clean IN ('vt', 'vermont') THEN 'VT'
      WHEN calc1.state_clean IN ('va', 'virginia') THEN 'VA'
      WHEN calc1.state_clean IN ('wa', 'washington', 'wash') THEN 'WA'
      WHEN calc1.state_clean IN ('wv', 'w v', 'west virginia', 'w va') THEN 'WV'
      WHEN calc1.state_clean IN ('wi', 'wisconsin', 'wisc', 'wis') THEN 'WI'
      WHEN calc1.state_clean IN ('wy', 'wyoming', 'wyo') THEN 'WY'
      ELSE NULL::text
    END AS norm_state
) calc3;

REVOKE ALL ON TABLE forkops_query.v_deals_as_of FROM PUBLIC;
GRANT SELECT ON TABLE forkops_query.v_deals_as_of TO forkops_package_reader;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    GRANT ALL ON TABLE forkops_query.v_deals_as_of TO forkops_migrator;
  END IF;
END $$;
