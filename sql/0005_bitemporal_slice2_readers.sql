-- ============================================================================
-- ForkOps Core · Additive Migration 0005 · Bitemporal Slice 2 Readers & Hygiene
-- (ForkOps 15 · AC-PLT-41 · Slice 2 · Vanilla PostgreSQL 16+ · Apache-2.0)
--
-- 1. Upgrades `forkops_query.v_deal_stage_history` (preserving the exact 16-col
--    Read ABI v1.0 signature & security_barrier/security_invoker attributes) to
--    read `public.deal_versions` first — collapsing consecutive non-stage edits
--    (amount/closedate changes or backfill->live handoffs) into contiguous stage
--    visits and preserving soft-deleted deals' prior stage dwell — with seamless
--    fallback to `public.deal_property_history` when a workspace has 0 rows in
--    `public.deal_versions`.
-- 2. Enables non-forced Row-Level Security on `forkops_internal.schema_migrations`
--    (with an explicit policy for `forkops_migrator` when present, leaving all
--    non-migrator runtime/API roles denied) so hosted PostgreSQL security
--    advisors report zero RLS warnings across every ForkOps table.
--
-- Safe to replay idempotently on vanilla PostgreSQL 16+ and hosted PostgreSQL;
-- Read ABI v1.0 strictly preserved with zero breaking changes.
-- ============================================================================

-- 1. Non-forced RLS hygiene on internal migration ledger (table owner &
--    `forkops_migrator` retain full access; PUBLIC/runtime roles stay denied).
ALTER TABLE forkops_internal.schema_migrations ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    DROP POLICY IF EXISTS forkops_migrator_all ON forkops_internal.schema_migrations;
    CREATE POLICY forkops_migrator_all ON forkops_internal.schema_migrations
      FOR ALL TO forkops_migrator
      USING (true)
      WITH CHECK (true);
  END IF;
END $$;

-- 2. Upgrade `forkops_query.v_deal_stage_history` (exact 16 ABI v1.0 columns)
--    to read `public.deal_versions` first with seamless legacy fallback.
CREATE OR REPLACE VIEW forkops_query.v_deal_stage_history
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
),
has_timeline AS (
  SELECT EXISTS (
    SELECT 1
    FROM public.deal_versions dv0
    CROSS JOIN ctx
    WHERE dv0.team_id = ctx.tid
  ) AS flag
),
-- ----------------------------------------------------------------------------
-- Primary path: bitemporal `public.deal_versions`
-- ----------------------------------------------------------------------------
dv_latest AS (
  SELECT DISTINCT ON (dv.team_id, dv.source_system, dv.external_id)
    dv.team_id,
    dv.source_system,
    dv.external_id,
    dv.dealname,
    dv.pipeline_id,
    dv.owner_email,
    dv.segment,
    dv.amount,
    dv.calibrated_amount,
    dv.revenue_fields
  FROM public.deal_versions dv
  CROSS JOIN ctx
  CROSS JOIN has_timeline ht
  WHERE ht.flag
    AND dv.team_id = ctx.tid
  ORDER BY dv.team_id, dv.source_system, dv.external_id, (dv.valid_to IS NULL) DESC, dv.valid_from DESC, dv.version_id DESC
),
dv_scoped_deals AS (
  SELECT
    cur.team_id,
    cur.source_system,
    cur.external_id,
    COALESCE(cur.dealname, d.dealname) AS dealname,
    COALESCE(cur.pipeline_id, d.pipeline_id) AS pipeline_id,
    COALESCE(cur.owner_email, d.owner_email) AS owner_email,
    r.name AS owner_name,
    COALESCE(cur.segment, d.segment) AS segment,
    CASE
      WHEN COALESCE(wsp.revenue_field, 'amount') = 'amount' THEN cur.amount
      WHEN wsp.revenue_field = 'amount_in_home_currency' THEN
        CASE
          WHEN cur.revenue_fields->>'calibrated_revenue_field' = 'amount_in_home_currency'
            THEN cur.calibrated_amount
          WHEN btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', cur.revenue_fields->>'amount_in_home_currency', ''))
               ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', cur.revenue_fields->>'amount_in_home_currency'))::numeric
          WHEN cur.calibrated_amount IS NOT NULL AND cur.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN cur.calibrated_amount
          ELSE NULL::numeric
        END
      WHEN wsp.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN cur.revenue_fields->>'calibrated_revenue_field' = wsp.revenue_field
            THEN cur.calibrated_amount
          WHEN btrim(COALESCE(d.custom_fields->>substring(wsp.revenue_field FROM 15), cur.revenue_fields->>substring(wsp.revenue_field FROM 15), ''))
               ~ '^-?[0-9]+(\.[0-9]+)?$'
            THEN btrim(COALESCE(d.custom_fields->>substring(wsp.revenue_field FROM 15), cur.revenue_fields->>substring(wsp.revenue_field FROM 15)))::numeric
          WHEN cur.calibrated_amount IS NOT NULL AND cur.revenue_fields->>'calibrated_revenue_field' IS NULL
            THEN cur.calibrated_amount
          ELSE NULL::numeric
        END
      ELSE COALESCE(cur.calibrated_amount, cur.amount)
    END AS effective_amount
  FROM dv_latest cur
  CROSS JOIN ctx
  LEFT JOIN public.deals d
    ON cur.source_system = 'hubspot'
   AND d.team_id = cur.team_id
   AND d.hubspot_id = cur.external_id
  LEFT JOIN public.workspace_semantic_profile wsp
    ON wsp.team_id = cur.team_id
  LEFT JOIN public.reps r
    ON r.team_id = cur.team_id
   AND r.email = lower(COALESCE(cur.owner_email, d.owner_email))
  WHERE (
      ctx.scope_owner_email IS NULL
      OR lower(btrim(COALESCE(cur.owner_email, d.owner_email, ''))) = lower(ctx.scope_owner_email)
    )
    AND (
      ctx.scope_segment IS NULL
      OR lower(btrim(COALESCE(cur.segment, d.segment, ''))) = lower(ctx.scope_segment)
    )
    AND (
      ctx.scope_pipeline_id IS NULL
      OR COALESCE(NULLIF(btrim(COALESCE(cur.pipeline_id, d.pipeline_id)), ''), 'default') = ctx.scope_pipeline_id
    )
),
dv_marked AS (
  SELECT
    dv.team_id,
    dv.source_system,
    dv.external_id,
    dv.version_id,
    dv.valid_from,
    dv.valid_to,
    dv.is_deleted,
    NULLIF(btrim(COALESCE(dv.dealstage_id, '')), '') AS norm_stage_id,
    NULLIF(btrim(COALESCE(dv.dealstage, '')), '') AS norm_stage_label,
    COALESCE(NULLIF(btrim(dv.pipeline_id), ''), NULLIF(btrim(sd.pipeline_id), ''), 'default') AS norm_pipeline_id,
    CASE
      WHEN LAG(NULLIF(btrim(COALESCE(dv.dealstage_id, '')), '')) OVER w
             IS DISTINCT FROM NULLIF(btrim(COALESCE(dv.dealstage_id, '')), '')
        OR LAG(dv.is_deleted) OVER w IS DISTINCT FROM dv.is_deleted
        OR LAG(COALESCE(NULLIF(btrim(dv.pipeline_id), ''), NULLIF(btrim(sd.pipeline_id), ''), 'default')) OVER w
             IS DISTINCT FROM COALESCE(NULLIF(btrim(dv.pipeline_id), ''), NULLIF(btrim(sd.pipeline_id), ''), 'default')
        OR LAG(dv.valid_to) OVER w IS DISTINCT FROM dv.valid_from
      THEN 1 ELSE 0
    END AS is_new_run
  FROM public.deal_versions dv
  JOIN dv_scoped_deals sd
    ON sd.team_id = dv.team_id
   AND sd.source_system = dv.source_system
   AND sd.external_id = dv.external_id
  WINDOW w AS (
    PARTITION BY dv.team_id, dv.source_system, dv.external_id
    ORDER BY dv.valid_from ASC, dv.version_id ASC
  )
),
dv_runs AS (
  SELECT
    m.team_id,
    m.source_system,
    m.external_id,
    m.valid_from,
    m.valid_to,
    m.is_deleted,
    m.norm_stage_id,
    m.norm_stage_label,
    m.norm_pipeline_id,
    SUM(m.is_new_run) OVER (
      PARTITION BY m.team_id, m.source_system, m.external_id
      ORDER BY m.valid_from ASC, m.version_id ASC
      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS run_group
  FROM dv_marked m
),
dv_collapsed AS (
  SELECT
    r.team_id,
    r.source_system,
    r.external_id,
    r.run_group,
    MIN(r.norm_stage_id) AS stage_id,
    MAX(r.norm_stage_label) AS raw_stage_label,
    MIN(r.norm_pipeline_id) AS run_pipeline_id,
    MIN(r.valid_from) AS entered_at,
    CASE
      WHEN bool_or(r.valid_to IS NULL) THEN NULL::timestamptz
      ELSE MAX(r.valid_to)
    END AS exited_at,
    bool_or(r.valid_to IS NULL) AS is_current_stage
  FROM dv_runs r
  WHERE NOT r.is_deleted
    AND r.norm_stage_id IS NOT NULL
  GROUP BY r.team_id, r.source_system, r.external_id, r.run_group
),
dv_stage_events AS (
  SELECT
    c.team_id,
    c.source_system,
    c.external_id AS hubspot_id,
    sd.dealname,
    sd.pipeline_id,
    sd.effective_amount,
    sd.owner_email,
    sd.owner_name,
    sd.segment,
    c.stage_id,
    COALESCE(ps.stage_label, c.raw_stage_label, c.stage_id) AS stage_label,
    ps.display_order,
    COALESCE(
      ps.stage_class,
      CASE
        WHEN lower(btrim(COALESCE(c.raw_stage_label, ''))) IN ('closedwon', 'closed won')
          OR lower(btrim(COALESCE(c.stage_id, ''))) IN ('closedwon', 'closed won')
          THEN 'closed_won'
        WHEN lower(btrim(COALESCE(c.raw_stage_label, ''))) IN ('closedlost', 'closed lost')
          OR lower(btrim(COALESCE(c.stage_id, ''))) IN ('closedlost', 'closed lost')
          THEN 'closed_lost'
        ELSE 'open'
      END
    ) AS resolved_stage_class,
    c.entered_at,
    c.exited_at,
    c.is_current_stage
  FROM dv_collapsed c
  JOIN dv_scoped_deals sd
    ON sd.team_id = c.team_id
   AND sd.source_system = c.source_system
   AND sd.external_id = c.external_id
  LEFT JOIN public.pipeline_stages ps
    ON ps.team_id = c.team_id
   AND ps.pipeline_id = c.run_pipeline_id
   AND ps.stage_id = c.stage_id
),
-- ----------------------------------------------------------------------------
-- Fallback path: legacy `public.deal_property_history` when `deal_versions`
-- has 0 rows for the active workspace.
-- ----------------------------------------------------------------------------
legacy_scoped_deals AS (
  SELECT
    d.team_id,
    d.hubspot_id,
    d.dealname,
    d.pipeline_id,
    d.dealstage_id,
    d.owner_email,
    r.name AS owner_name,
    d.segment,
    COALESCE(
      ps_cur.stage_class,
      CASE
        WHEN lower(btrim(COALESCE(d.dealstage, ''))) = 'closed won' THEN 'closed_won'
        WHEN lower(btrim(COALESCE(d.dealstage, ''))) = 'closed lost' THEN 'closed_lost'
        ELSE 'open'
      END
    ) AS d_stage_class,
    CASE
      WHEN COALESCE(wsp.revenue_field, 'amount') = 'amount' THEN d.amount
      WHEN wsp.revenue_field = 'amount_in_home_currency' THEN
        CASE
          WHEN btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', d.revenue_fields->>'amount_in_home_currency', ''))
               ~ '^-?[0-9]+(\.[0-9]+)?$'
          THEN btrim(COALESCE(d.custom_fields->>'amount_in_home_currency', d.revenue_fields->>'amount_in_home_currency'))::numeric
          ELSE NULL::numeric
        END
      WHEN wsp.revenue_field LIKE 'custom_fields.%' THEN
        CASE
          WHEN btrim(COALESCE(d.custom_fields->>substring(wsp.revenue_field FROM 15), d.revenue_fields->>substring(wsp.revenue_field FROM 15), '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
          THEN btrim(COALESCE(d.custom_fields->>substring(wsp.revenue_field FROM 15), d.revenue_fields->>substring(wsp.revenue_field FROM 15)))::numeric
          ELSE NULL::numeric
        END
      ELSE d.amount
    END AS effective_amount
  FROM public.deals d
  CROSS JOIN ctx
  CROSS JOIN has_timeline ht
  LEFT JOIN public.workspace_semantic_profile wsp ON wsp.team_id = d.team_id
  LEFT JOIN public.reps r ON r.team_id = d.team_id AND r.email = lower(d.owner_email)
  LEFT JOIN public.pipeline_stages ps_cur
    ON ps_cur.team_id = d.team_id
   AND ps_cur.pipeline_id = COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
   AND ps_cur.stage_id = d.dealstage_id
  WHERE NOT ht.flag
    AND d.team_id = ctx.tid
    AND (
      ctx.scope_owner_email IS NULL
      OR lower(btrim(COALESCE(d.owner_email, ''))) = lower(ctx.scope_owner_email)
    )
    AND (
      ctx.scope_segment IS NULL
      OR lower(btrim(COALESCE(d.segment, ''))) = lower(ctx.scope_segment)
    )
    AND (
      ctx.scope_pipeline_id IS NULL
      OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default') = ctx.scope_pipeline_id
    )
),
legacy_stage_events AS (
  SELECT
    sd.team_id,
    sd.hubspot_id,
    sd.dealname,
    sd.pipeline_id,
    sd.effective_amount,
    sd.owner_email,
    sd.owner_name,
    sd.segment,
    sd.dealstage_id,
    sd.d_stage_class,
    h.value AS stage_id,
    COALESCE(ps.stage_label, h.value) AS stage_label,
    ps.display_order,
    COALESCE(
      ps.stage_class,
      CASE
        WHEN lower(btrim(COALESCE(h.value, ''))) IN ('closedwon', 'closed won') THEN 'closed_won'
        WHEN lower(btrim(COALESCE(h.value, ''))) IN ('closedlost', 'closed lost') THEN 'closed_lost'
        ELSE 'open'
      END
    ) AS resolved_stage_class,
    h.observed_at AS entered_at,
    LEAD(h.observed_at) OVER (PARTITION BY sd.team_id, sd.hubspot_id ORDER BY h.observed_at) AS exited_at,
    (LEAD(h.observed_at) OVER (PARTITION BY sd.team_id, sd.hubspot_id ORDER BY h.observed_at) IS NULL) AS is_last_event
  FROM public.deal_property_history h
  JOIN legacy_scoped_deals sd
    ON sd.team_id = h.team_id
   AND sd.hubspot_id = h.hubspot_id
  LEFT JOIN public.pipeline_stages ps
    ON ps.team_id = sd.team_id
   AND ps.pipeline_id = COALESCE(NULLIF(btrim(sd.pipeline_id), ''), 'default')
   AND ps.stage_id = h.value
  WHERE h.property_name = 'dealstage'
    AND NULLIF(btrim(h.value), '') IS NOT NULL
)
SELECT
  dse.hubspot_id,
  dse.dealname,
  dse.pipeline_id,
  dse.effective_amount,
  dse.owner_email,
  dse.owner_name,
  dse.segment,
  dse.stage_id,
  dse.stage_label,
  dse.display_order,
  dse.resolved_stage_class AS stage_class,
  dse.entered_at,
  dse.exited_at,
  CASE
    WHEN dse.exited_at IS NOT NULL
      THEN ROUND(GREATEST(0::numeric, EXTRACT(EPOCH FROM (dse.exited_at - dse.entered_at))::numeric / 86400.0), 2)
    WHEN dse.resolved_stage_class = 'open' AND dse.is_current_stage
      THEN ROUND(GREATEST(0::numeric, EXTRACT(EPOCH FROM (now() - dse.entered_at))::numeric / 86400.0), 2)
    ELSE NULL::numeric
  END AS days_in_stage,
  dse.is_current_stage,
  bool_or(dse.resolved_stage_class = 'closed_won')
    OVER (PARTITION BY dse.team_id, dse.source_system, dse.hubspot_id) AS reached_closed_won
FROM dv_stage_events dse
UNION ALL
SELECT
  se.hubspot_id,
  se.dealname,
  se.pipeline_id,
  se.effective_amount,
  se.owner_email,
  se.owner_name,
  se.segment,
  se.stage_id,
  se.stage_label,
  se.display_order,
  se.resolved_stage_class AS stage_class,
  se.entered_at,
  se.exited_at,
  CASE
    WHEN se.exited_at IS NOT NULL
      THEN ROUND(GREATEST(0::numeric, EXTRACT(EPOCH FROM (se.exited_at - se.entered_at))::numeric / 86400.0), 2)
    WHEN se.resolved_stage_class = 'open'
         AND se.is_last_event
         AND se.stage_id IS NOT DISTINCT FROM se.dealstage_id
      THEN ROUND(GREATEST(0::numeric, EXTRACT(EPOCH FROM (now() - se.entered_at))::numeric / 86400.0), 2)
    ELSE NULL::numeric
  END AS days_in_stage,
  (se.is_last_event AND se.stage_id IS NOT DISTINCT FROM se.dealstage_id) AS is_current_stage,
  (
    se.d_stage_class = 'closed_won'
    OR bool_or(se.resolved_stage_class = 'closed_won') OVER (PARTITION BY se.team_id, se.hubspot_id)
  ) AS reached_closed_won
FROM legacy_stage_events se;

REVOKE ALL ON TABLE forkops_query.v_deal_stage_history FROM PUBLIC;
GRANT SELECT ON TABLE forkops_query.v_deal_stage_history TO forkops_package_reader;
