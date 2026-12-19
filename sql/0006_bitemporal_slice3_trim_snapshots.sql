-- ============================================================================
-- ForkOps Core · Additive Migration 0006 · Zero-Copy Daily Snapshots &
-- Bitemporal `v_snapshot_deals` Compatibility View
-- (ForkOps 15 · AC-PLT-42 · Slice 3 · Vanilla PostgreSQL 16+ · Apache-2.0)
--
-- 1. Upgrades `forkops_query.v_snapshot_deals` (preserving the exact 23-column
--    Read ABI v1.0 signature & `security_barrier = true, security_invoker = false`)
--    so daily live snapshots no longer need to photocopy every deal into
--    `public.snapshot_deals`:
--      - Snapshots that have explicit rows in `public.snapshot_deals` (legacy
--        and demo snapshots) continue reading those exact rows verbatim.
--      - Zero-copy snapshots (0 rows in `public.snapshot_deals`) project their
--        point-in-time deal book directly from `public.deal_versions` via the
--        GiST range index (`dv.valid_during @> s.taken_at AND NOT dv.is_deleted`).
-- 2. Enforces identical `forkops.team_id` fail-closed tenant isolation, Viewer
--    `row_scope` (`owner_email`, `segment`, `pipeline_id` priority), calibrated
--    `effective_amount`, and `is_excluded_deal_type` semantics across both paths.
--
-- Safe to replay idempotently on vanilla PostgreSQL 16+ and hosted PostgreSQL;
-- Read ABI v1.0 strictly preserved with zero breaking changes.
-- ============================================================================

CREATE OR REPLACE VIEW forkops_query.v_snapshot_deals
  WITH (security_barrier = true, security_invoker = false) AS
WITH ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') AS scope_owner_email,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') AS scope_segment,
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') AS scope_pipeline_id
)
-- ----------------------------------------------------------------------------
-- 1. Legacy & Demo Snapshots (explicit rows stored in `public.snapshot_deals`)
-- ----------------------------------------------------------------------------
SELECT
  sd.snapshot_id,
  s.taken_at,
  s.is_demo,
  s.label,
  sd.hubspot_id,
  sd.dealname,
  sd.amount,
  sd.closedate,
  sd.dealstage_id,
  sd.dealstage,
  sd.owner_email,
  sd.forecast_category,
  sd.segment,
  sd.forecast_category_captured,
  sd.segment_captured,
  calc.eff_pipeline_id AS pipeline_id,
  calc.eff_dealtype AS dealtype,
  calc.eff_createdate AS createdate,
  calc.eff_primary_company_id AS primary_company_id,
  calc.eff_revenue_fields AS revenue_fields,
  calc.eff_calibrated_amount AS calibrated_amount,
  calc.eff_calibrated_amount AS effective_amount,
  COALESCE(
    wsp.excluded_deal_types IS NOT NULL
    AND NULLIF(lower(btrim(calc.eff_dealtype)), '') IS NOT NULL
    AND lower(btrim(calc.eff_dealtype)) = ANY(wsp.excluded_deal_types),
    false
  ) AS is_excluded_deal_type
FROM public.snapshot_deals sd
CROSS JOIN ctx
JOIN public.snapshots s
  ON s.team_id = sd.team_id
 AND s.snapshot_id = sd.snapshot_id
LEFT JOIN public.workspace_semantic_profile wsp
  ON wsp.team_id = sd.team_id
LEFT JOIN public.deals d
  ON d.team_id = sd.team_id
 AND d.hubspot_id = sd.hubspot_id
 AND sd.pipeline_id IS NULL
CROSS JOIN LATERAL (
  SELECT
    COALESCE(sd.pipeline_id, d.pipeline_id) AS eff_pipeline_id,
    COALESCE(sd.dealtype, d.dealtype) AS eff_dealtype,
    COALESCE(sd.createdate, d.createdate) AS eff_createdate,
    COALESCE(
      NULLIF(sd.primary_company_id, ''),
      NULLIF(sd.revenue_fields->>'primary_company_id', ''),
      NULLIF(d.primary_company_id, ''),
      NULLIF(d.revenue_fields->>'primary_company_id', '')
    ) AS eff_primary_company_id,
    COALESCE(sd.revenue_fields, d.revenue_fields) AS eff_revenue_fields,
    CASE
      WHEN COALESCE(wsp.revenue_field, 'amount') = 'amount' THEN sd.amount
      WHEN wsp.revenue_field = 'amount_in_home_currency' THEN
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
      WHEN wsp.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN sd.revenue_fields->>'calibrated_revenue_field' = wsp.revenue_field
            THEN sd.calibrated_amount
          WHEN btrim(COALESCE(sd.revenue_fields->>substring(wsp.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(sd.revenue_fields->>substring(wsp.revenue_field FROM 15))::numeric
          WHEN sd.calibrated_amount IS NOT NULL AND sd.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN sd.calibrated_amount
          WHEN sd.pipeline_id IS NULL
           AND btrim(COALESCE(d.custom_fields->>substring(wsp.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(d.custom_fields->>substring(wsp.revenue_field FROM 15))::numeric
          WHEN sd.revenue_fields IS NULL
            OR (
              sd.revenue_fields->>'calibrated_revenue_field' IS DISTINCT FROM wsp.revenue_field
              AND NOT (sd.revenue_fields ? substring(wsp.revenue_field FROM 15))
            )
            THEN sd.amount
          ELSE NULL::numeric
        END
      ELSE COALESCE(sd.calibrated_amount, sd.amount)
    END AS eff_calibrated_amount
) calc
WHERE sd.team_id = ctx.tid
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
    OR COALESCE(NULLIF(btrim(calc.eff_pipeline_id), ''), 'default') = ctx.scope_pipeline_id
  )

UNION ALL

-- ----------------------------------------------------------------------------
-- 2. Zero-Copy Live Snapshots (projected from bitemporal `public.deal_versions`)
-- ----------------------------------------------------------------------------
SELECT
  s.snapshot_id,
  s.taken_at,
  s.is_demo,
  s.label,
  dv.external_id AS hubspot_id,
  dv.dealname,
  dv.amount,
  dv.closedate,
  dv.dealstage_id,
  dv.dealstage,
  dv.owner_email,
  dv.forecast_category,
  dv.segment,
  (dv.forecast_category IS NOT NULL) AS forecast_category_captured,
  (dv.segment IS NOT NULL) AS segment_captured,
  dv.pipeline_id,
  dv.dealtype,
  dv.createdate,
  COALESCE(
    NULLIF(dv.primary_company_id, ''),
    NULLIF(dv.revenue_fields->>'primary_company_id', '')
  ) AS primary_company_id,
  dv.revenue_fields,
  dv_calc.eff_calibrated_amount AS calibrated_amount,
  dv_calc.eff_calibrated_amount AS effective_amount,
  COALESCE(
    wsp.excluded_deal_types IS NOT NULL
    AND NULLIF(lower(btrim(dv.dealtype)), '') IS NOT NULL
    AND lower(btrim(dv.dealtype)) = ANY(wsp.excluded_deal_types),
    false
  ) AS is_excluded_deal_type
FROM public.snapshots s
CROSS JOIN ctx
JOIN public.deal_versions dv
  ON dv.team_id = s.team_id
 AND NOT dv.is_deleted
 AND dv.valid_during @> s.taken_at
LEFT JOIN public.workspace_semantic_profile wsp
  ON wsp.team_id = s.team_id
CROSS JOIN LATERAL (
  SELECT
    CASE
      WHEN COALESCE(wsp.revenue_field, 'amount') = 'amount' THEN dv.amount
      WHEN wsp.revenue_field = 'amount_in_home_currency' THEN
        CASE
          WHEN dv.revenue_fields->>'calibrated_revenue_field' = 'amount_in_home_currency'
            THEN dv.calibrated_amount
          WHEN btrim(COALESCE(dv.revenue_fields->>'amount_in_home_currency', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(dv.revenue_fields->>'amount_in_home_currency')::numeric
          WHEN dv.calibrated_amount IS NOT NULL AND dv.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN dv.calibrated_amount
          ELSE NULL::numeric
        END
      WHEN wsp.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN dv.revenue_fields->>'calibrated_revenue_field' = wsp.revenue_field
            THEN dv.calibrated_amount
          WHEN btrim(COALESCE(dv.revenue_fields->>substring(wsp.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(dv.revenue_fields->>substring(wsp.revenue_field FROM 15))::numeric
          WHEN dv.calibrated_amount IS NOT NULL AND dv.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN dv.calibrated_amount
          ELSE NULL::numeric
        END
      ELSE COALESCE(dv.calibrated_amount, dv.amount)
    END AS eff_calibrated_amount
) dv_calc
WHERE s.team_id = ctx.tid
  AND NOT EXISTS (
    SELECT 1
    FROM public.snapshot_deals sd0
    WHERE sd0.team_id = s.team_id
      AND sd0.snapshot_id = s.snapshot_id
  )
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
  );

REVOKE ALL ON TABLE forkops_query.v_snapshot_deals FROM PUBLIC;
GRANT SELECT ON TABLE forkops_query.v_snapshot_deals TO forkops_package_reader;
