-- ============================================================================
-- ForkOps Core v1 · Canonical Vanilla PostgreSQL 16+ Baseline & Read ABI v1.0
-- License: Apache-2.0
--
-- Design Guarantees:
--   1. 100% vanilla PostgreSQL 16+ (zero external auth/hosting/billing coupling).
--   2. Universal composite (team_id, ...) keys on every tenant table so
--      single-tenant Core and multi-workspace overlays share identical DDL.
--   3. All Dec 13 Data Model Hardening fixes baked in from Day 1:
--      - Canonical validated workspaces.timezone + fiscal_year_start_month
--      - snapshot_deals v2 point-in-time columns & scope_pipeline_id precedence
--      - Unified Versioned Dimensional Goals with plain NUMERIC (18,4) + trim_scale()
--      - Native Member Quota Visibility in forkops_query.v_goals
--      - Typed package_runs.row_scope + executed_by_user_id
--      - Composite tenant FKs & mid-year reorg uniqueness on forecast_* tables
--   4. Read-only ABI v1.0 via 17 security_barrier views in forkops_query.*,
--      accessible strictly to NOBYPASSRLS role forkops_package_reader.
--   5. Safe to replay idempotently.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS forkops_query;
CREATE SCHEMA IF NOT EXISTS forkops_internal;

-- Dedicated least-privilege read-only role for governed package/MCP SQL queries.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    CREATE ROLE forkops_package_reader NOLOGIN NOBYPASSRLS;
  END IF;
  -- Allow the connection owner role on vanilla Postgres to SET LOCAL ROLE cleanly.
  IF current_user <> 'forkops_package_reader' THEN
    EXECUTE format('GRANT forkops_package_reader TO %I', current_user);
  END IF;
END $$;

REVOKE ALL ON SCHEMA public FROM forkops_package_reader;
REVOKE ALL ON SCHEMA forkops_internal FROM PUBLIC, forkops_package_reader;
REVOKE ALL ON SCHEMA forkops_query FROM PUBLIC;
GRANT USAGE ON SCHEMA forkops_query TO forkops_package_reader;

-- ============================================================================
-- 0. Internal Validation & Immutability Trigger Functions
-- ============================================================================

CREATE OR REPLACE FUNCTION forkops_internal.immutable_row()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  IF TG_OP = 'DELETE'
     AND pg_catalog.current_setting('forkops.allow_workspace_cascade_delete', true) = 'on' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'Rows in %.% are immutable', TG_TABLE_SCHEMA, TG_TABLE_NAME
    USING ERRCODE = '55000';
END $$;

CREATE OR REPLACE FUNCTION forkops_internal.validate_workspace_timezone()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
  raw_tz text;
  norm_tz text;
BEGIN
  raw_tz := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(NEW.timezone, '')), ''), 'America/Chicago');
  norm_tz := CASE raw_tz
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
    ELSE raw_tz
  END;

  IF pg_catalog.length(norm_tz) > 64 OR NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_timezone_names ptn WHERE ptn.name = norm_tz
  ) THEN
    RAISE EXCEPTION 'Invalid IANA workspace timezone: %', raw_tz USING ERRCODE = '22023';
  END IF;

  NEW.timezone := norm_tz;
  RETURN NEW;
END $$;

-- ============================================================================
-- 1. Workspace & Semantic Profile
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.workspaces (
  team_id uuid NOT NULL,
  name text NOT NULL DEFAULT 'ForkOps Workspace'
    CHECK (length(btrim(name)) BETWEEN 1 AND 128),
  timezone text NOT NULL DEFAULT 'America/Chicago'
    CHECK (length(btrim(timezone)) BETWEEN 1 AND 64),
  permission_aware_sync boolean NOT NULL DEFAULT false,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(metadata) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id)
);

DROP TRIGGER IF EXISTS validate_workspace_timezone ON public.workspaces;
CREATE TRIGGER validate_workspace_timezone
  BEFORE INSERT OR UPDATE OF timezone ON public.workspaces
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.validate_workspace_timezone();

CREATE TABLE IF NOT EXISTS public.workspace_semantic_profile (
  team_id uuid NOT NULL,
  fiscal_year_start_month smallint NOT NULL DEFAULT 2
    CHECK (fiscal_year_start_month BETWEEN 1 AND 12),
  revenue_field text NOT NULL DEFAULT 'amount'
    CHECK (length(btrim(revenue_field)) BETWEEN 1 AND 128),
  currency_code text
    CHECK (currency_code IS NULL OR currency_code ~ '^[A-Z]{3}$'),
  default_pipeline_id text,
  excluded_deal_types text[] NOT NULL DEFAULT ARRAY[]::text[],
  excluded_stage_ids text[] NOT NULL DEFAULT ARRAY[]::text[],
  excluded_owner_emails text[] NOT NULL DEFAULT ARRAY[]::text[],
  dimension_mappings jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(dimension_mappings) = 'object'),
  calibration_status text NOT NULL DEFAULT 'uncalibrated'
    CHECK (calibration_status IN ('uncalibrated', 'auto_profiled', 'owner_confirmed')),
  calibration_evidence jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(calibration_evidence) = 'object'),
  profiled_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.workspace_field_catalog (
  team_id uuid NOT NULL,
  object_type text NOT NULL
    CHECK (object_type IN ('deals', 'companies', 'products', 'line_items', 'quotes', 'forecasts')),
  property_name text NOT NULL
    CHECK (length(btrim(property_name)) BETWEEN 1 AND 128),
  label text,
  field_type text,
  source_type text,
  is_custom boolean NOT NULL DEFAULT false,
  fill_rate numeric,
  sample_count integer NOT NULL DEFAULT 0 CHECK (sample_count >= 0),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, object_type, property_name),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

-- ============================================================================
-- 2. CRM Mirror & Property History (Read-Only Mirror, Zero Personal Contact PII)
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.reps (
  team_id uuid NOT NULL,
  email text NOT NULL
    CHECK (email = lower(btrim(email)) AND length(email) > 0),
  hubspot_owner_id text,
  name text,
  is_active boolean NOT NULL DEFAULT true,
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, email),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.pipeline_stages (
  team_id uuid NOT NULL,
  pipeline_id text NOT NULL
    CHECK (length(btrim(pipeline_id)) > 0),
  stage_id text NOT NULL
    CHECK (length(btrim(stage_id)) > 0),
  pipeline_label text,
  stage_label text NOT NULL,
  display_order integer NOT NULL DEFAULT 0,
  stage_class text NOT NULL DEFAULT 'open'
    CHECK (stage_class IN ('open', 'closed_won', 'closed_lost')),
  probability numeric,
  is_default_pipeline boolean NOT NULL DEFAULT false,
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, pipeline_id, stage_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.deals (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL
    CHECK (length(btrim(hubspot_id)) > 0),
  dealname text,
  amount numeric,
  closedate timestamptz,
  createdate timestamptz,
  dealstage_id text,
  dealstage text,
  pipeline_id text,
  is_default_pipeline boolean NOT NULL DEFAULT true,
  owner_id text,
  owner_email text,
  dealtype text,
  forecast_category text,
  segment text,
  primary_company_id text,
  revenue_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(revenue_fields) = 'object'),
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  is_fixture boolean NOT NULL DEFAULT false,
  is_seed boolean NOT NULL DEFAULT false,
  lastmodified timestamptz,
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_deals_team_pipeline_closedate
  ON public.deals (team_id, pipeline_id, closedate);
CREATE INDEX IF NOT EXISTS idx_deals_team_owner
  ON public.deals (team_id, owner_email);
CREATE INDEX IF NOT EXISTS idx_deals_team_company
  ON public.deals (team_id, primary_company_id);

-- Strictly B2B company firmographics only (zero personal contact PII or street addresses).
CREATE TABLE IF NOT EXISTS public.companies (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL
    CHECK (length(btrim(hubspot_id)) > 0),
  name text,
  domain text,
  industry text,
  numberofemployees integer,
  annualrevenue numeric,
  city text,
  state text,
  country text,
  postal_code text,
  state_code text,
  country_code text,
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.products (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL CHECK (length(btrim(hubspot_id)) > 0),
  name text,
  hs_sku text,
  price numeric,
  hs_billing_period text,
  description text,
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.line_items (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL CHECK (length(btrim(hubspot_id)) > 0),
  deal_hubspot_id text,
  product_hubspot_id text,
  name text,
  quantity numeric,
  price numeric,
  amount numeric,
  discount numeric,
  hs_discount_percentage numeric,
  hs_billing_period text,
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_line_items_team_deal
  ON public.line_items (team_id, deal_hubspot_id);

CREATE TABLE IF NOT EXISTS public.quotes (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL CHECK (length(btrim(hubspot_id)) > 0),
  deal_hubspot_id text,
  title text,
  status text,
  amount numeric,
  currency text,
  expiration_date timestamptz,
  created_at_hs timestamptz,
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_quotes_team_deal
  ON public.quotes (team_id, deal_hubspot_id);

CREATE TABLE IF NOT EXISTS public.forecasts (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL CHECK (length(btrim(hubspot_id)) > 0),
  owner_email text,
  pipeline_id text,
  period_start date,
  period_end date,
  forecast_type text,
  amount numeric,
  custom_fields jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_fields) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.deal_property_history (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL,
  property_name text NOT NULL,
  observed_at timestamptz NOT NULL,
  value text,
  source_type text,
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id, property_name, observed_at),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_deal_property_history_prop_deal
  ON public.deal_property_history (team_id, property_name, hubspot_id, observed_at);

CREATE TABLE IF NOT EXISTS public.deal_history_meta (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL,
  property_name text NOT NULL,
  deal_created_at timestamptz,
  oldest_observed_at timestamptz,
  hit_revision_cap boolean NOT NULL DEFAULT false,
  fetched_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id, property_name),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.sync_cursors (
  team_id uuid NOT NULL,
  connector_id text NOT NULL,
  object_type text NOT NULL,
  cursor_value text,
  cursor_ts timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, connector_id, object_type),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.sync_state (
  team_id uuid NOT NULL,
  key text NOT NULL,
  value text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, key),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.sync_audit_log (
  team_id uuid NOT NULL,
  audit_id uuid NOT NULL DEFAULT gen_random_uuid(),
  event_type text NOT NULL,
  actor_id text,
  details jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(details) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, audit_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sync_audit_log_team_created
  ON public.sync_audit_log (team_id, created_at DESC);

-- ============================================================================
-- 3. Unified Versioned Dimensional Goals (Sole Goals Store)
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.goal_versions (
  team_id uuid NOT NULL,
  version_id uuid NOT NULL DEFAULT gen_random_uuid(),
  version integer NOT NULL CHECK (version >= 1),
  source text NOT NULL
    CHECK (source IN ('runtime', 'file', 'hubspot', 'document', 'demo')),
  note text,
  confirmed_by text,
  confirmed_at timestamptz NOT NULL DEFAULT now(),
  plan_snapshot jsonb,
  PRIMARY KEY (team_id, version_id),
  UNIQUE (team_id, version),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE,
  CONSTRAINT goal_versions_plan_snapshot_array_chk CHECK (
    plan_snapshot IS NULL OR jsonb_typeof(plan_snapshot) = 'array'
  )
);

ALTER TABLE public.goal_versions
  ADD COLUMN IF NOT EXISTS plan_snapshot jsonb;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.goal_versions'::regclass
      AND conname = 'goal_versions_plan_snapshot_array_chk'
  ) THEN
    ALTER TABLE public.goal_versions
      ADD CONSTRAINT goal_versions_plan_snapshot_array_chk CHECK (
        plan_snapshot IS NULL OR jsonb_typeof(plan_snapshot) = 'array'
      );
  END IF;
END $$;

DROP TRIGGER IF EXISTS immutable_goal_versions ON public.goal_versions;
CREATE TRIGGER immutable_goal_versions
  BEFORE UPDATE OR DELETE ON public.goal_versions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.immutable_row();

CREATE TABLE IF NOT EXISTS public.goal_version_rows (
  team_id uuid NOT NULL,
  version_id uuid NOT NULL,
  row_id uuid NOT NULL DEFAULT gen_random_uuid(),
  subject text NOT NULL CHECK (btrim(subject) <> ''),
  period text NOT NULL CHECK (btrim(period) <> ''),
  metric text NOT NULL DEFAULT 'closed_won' CHECK (btrim(metric) <> ''),
  dimension_type text NOT NULL DEFAULT 'rep'
    CHECK (dimension_type IN ('team', 'rep', 'segment', 'geo', 'industry', 'deal_type', 'custom')),
  dimension_key text NOT NULL DEFAULT '',
  dimension_value text NOT NULL CHECK (btrim(dimension_value) <> ''),
  pipeline_id text,
  -- Plain NUMERIC bounded to precision 18, scale 4 (trimmed on insert via trim_scale()).
  -- Nullable ONLY when is_deleted = true (tombstone / clear audit row).
  amount numeric,
  is_deleted boolean NOT NULL DEFAULT false,
  source text NOT NULL
    CHECK (source IN ('runtime', 'file', 'hubspot', 'document', 'demo')),
  applied boolean NOT NULL DEFAULT true,
  citation_note text,
  PRIMARY KEY (team_id, version_id, row_id),
  FOREIGN KEY (team_id, version_id)
    REFERENCES public.goal_versions(team_id, version_id) ON DELETE CASCADE,
  CONSTRAINT goal_version_rows_amount_state_chk CHECK (
    (is_deleted AND amount IS NULL)
    OR (
      NOT is_deleted
      AND amount IS NOT NULL
      AND amount = round(amount, 4)
      AND abs(amount) < 100000000000000::numeric
    )
  ),
  CONSTRAINT goal_version_rows_rep_email_chk CHECK (
    dimension_type <> 'rep'
    OR (dimension_value = lower(dimension_value) AND position('@' IN dimension_value) > 1)
  )
);

ALTER TABLE public.goal_version_rows
  ADD COLUMN IF NOT EXISTS is_deleted boolean NOT NULL DEFAULT false;

ALTER TABLE public.goal_version_rows
  ALTER COLUMN amount DROP NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.goal_version_rows'::regclass
      AND conname = 'goal_version_rows_amount_state_chk'
  ) THEN
    ALTER TABLE public.goal_version_rows
      ADD CONSTRAINT goal_version_rows_amount_state_chk CHECK (
        (is_deleted AND amount IS NULL)
        OR (
          NOT is_deleted
          AND amount IS NOT NULL
          AND amount = round(amount, 4)
          AND abs(amount) < 100000000000000::numeric
        )
      );
  END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS goal_version_rows_dimensional_unique_idx
  ON public.goal_version_rows (
    team_id,
    version_id,
    period,
    metric,
    dimension_type,
    dimension_key,
    lower(btrim(dimension_value)),
    COALESCE(NULLIF(btrim(pipeline_id), ''), '')
  );

CREATE OR REPLACE FUNCTION forkops_internal.normalize_goal_version_row()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  NEW.pipeline_id := NULLIF(pg_catalog.btrim(COALESCE(NEW.pipeline_id, '')), '');
  NEW.metric := pg_catalog.lower(pg_catalog.btrim(COALESCE(NEW.metric, 'closed_won')));
  NEW.dimension_type := pg_catalog.lower(pg_catalog.btrim(COALESCE(NEW.dimension_type, 'rep')));
  NEW.dimension_key := pg_catalog.btrim(COALESCE(NEW.dimension_key, ''));
  NEW.dimension_value := pg_catalog.btrim(COALESCE(NEW.dimension_value, ''));
  NEW.is_deleted := COALESCE(NEW.is_deleted, false);
  IF NEW.is_deleted THEN
    NEW.amount := NULL;
  ELSIF NEW.amount IS NOT NULL THEN
    NEW.amount := pg_catalog.trim_scale(NEW.amount);
  END IF;

  IF NEW.dimension_type = 'rep' AND NEW.dimension_value <> '' THEN
    NEW.dimension_value := pg_catalog.lower(NEW.dimension_value);
  ELSIF NEW.dimension_type = 'team' AND NEW.dimension_value = '' THEN
    NEW.dimension_value := 'team';
  END IF;

  IF NULLIF(pg_catalog.btrim(COALESCE(NEW.subject, '')), '') IS NULL THEN
    NEW.subject := CASE
      WHEN NEW.dimension_type = 'team' THEN 'team'
      WHEN NEW.dimension_type = 'rep' THEN pg_catalog.lower(NEW.dimension_value)
      WHEN NEW.dimension_key <> '' THEN NEW.dimension_type || ':' || NEW.dimension_key || ':' || pg_catalog.lower(NEW.dimension_value)
      ELSE NEW.dimension_type || ':' || pg_catalog.lower(NEW.dimension_value)
    END;
    IF NEW.pipeline_id IS NOT NULL THEN
      NEW.subject := NEW.subject || '|pipeline:' || NEW.pipeline_id;
    END IF;
  END IF;

  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS normalize_goal_version_row ON public.goal_version_rows;
CREATE TRIGGER normalize_goal_version_row
  BEFORE INSERT ON public.goal_version_rows
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.normalize_goal_version_row();

DROP TRIGGER IF EXISTS immutable_goal_version_rows ON public.goal_version_rows;
CREATE TRIGGER immutable_goal_version_rows
  BEFORE UPDATE OR DELETE ON public.goal_version_rows
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.immutable_row();

CREATE TABLE IF NOT EXISTS public.goal_active (
  team_id uuid NOT NULL,
  period text NOT NULL,
  metric text NOT NULL DEFAULT 'closed_won',
  dimension_type text NOT NULL
    CHECK (dimension_type IN ('team', 'rep', 'segment', 'geo', 'industry', 'deal_type', 'custom')),
  dimension_key text NOT NULL DEFAULT '',
  dimension_value_norm text NOT NULL,
  pipeline_id_norm text NOT NULL DEFAULT '',
  version_id uuid NOT NULL,
  row_id uuid NOT NULL,
  subject text NOT NULL,
  is_deleted boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (
    team_id,
    period,
    metric,
    dimension_type,
    dimension_key,
    dimension_value_norm,
    pipeline_id_norm
  ),
  FOREIGN KEY (team_id, version_id, row_id)
    REFERENCES public.goal_version_rows(team_id, version_id, row_id) ON DELETE RESTRICT
);

ALTER TABLE public.goal_active
  ADD COLUMN IF NOT EXISTS is_deleted boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS public.hubspot_goal_targets (
  team_id uuid NOT NULL,
  hubspot_id text NOT NULL CHECK (length(btrim(hubspot_id)) > 0),
  goal_name text,
  owner_id text,
  owner_email text,
  pipeline_id text,
  period text,
  metric text NOT NULL DEFAULT 'closed_won',
  target_amount numeric
    CHECK (target_amount IS NULL OR (target_amount = round(target_amount, 4) AND abs(target_amount) < 100000000000000::numeric)),
  currency_code text,
  start_datetime timestamptz,
  end_datetime timestamptz,
  raw_properties jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(raw_properties) = 'object'),
  synced_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, hubspot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

-- ============================================================================
-- 4. Bitemporal Snapshots (snapshot_deals v2 Point-in-Time Fidelity)
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.snapshots (
  team_id uuid NOT NULL,
  snapshot_id uuid NOT NULL DEFAULT gen_random_uuid(),
  taken_at timestamptz NOT NULL,
  snapshot_date date NOT NULL,
  is_demo boolean NOT NULL DEFAULT false,
  label text,
  definition_version text NOT NULL DEFAULT 'core@v1',
  fiscal_year_start_month smallint NOT NULL DEFAULT 2
    CHECK (fiscal_year_start_month BETWEEN 1 AND 12),
  PRIMARY KEY (team_id, snapshot_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_snapshots_team_date
  ON public.snapshots (team_id, snapshot_date, is_demo, taken_at DESC);

CREATE TABLE IF NOT EXISTS public.snapshot_deals (
  team_id uuid NOT NULL,
  snapshot_id uuid NOT NULL,
  hubspot_id text NOT NULL,
  dealname text,
  amount numeric,
  closedate timestamptz,
  dealstage_id text,
  dealstage text,
  owner_email text,
  forecast_category text,
  segment text,
  forecast_category_captured boolean NOT NULL DEFAULT false,
  segment_captured boolean NOT NULL DEFAULT false,
  -- v2 point-in-time columns (immune to later live CRM mutations/deletions):
  pipeline_id text,
  dealtype text,
  createdate timestamptz,
  primary_company_id text,
  revenue_fields jsonb,
  calibrated_amount numeric,
  PRIMARY KEY (team_id, snapshot_id, hubspot_id),
  FOREIGN KEY (team_id, snapshot_id)
    REFERENCES public.snapshots(team_id, snapshot_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_snapshot_deals_team_snapshot_pipeline
  ON public.snapshot_deals (team_id, snapshot_id, pipeline_id);

CREATE TABLE IF NOT EXISTS public.snapshot_goal_rows (
  team_id uuid NOT NULL,
  snapshot_id uuid NOT NULL,
  version_id uuid NOT NULL,
  row_id uuid NOT NULL,
  subject text NOT NULL,
  period text NOT NULL,
  metric text NOT NULL DEFAULT 'closed_won',
  dimension_type text NOT NULL
    CHECK (dimension_type IN ('team', 'rep', 'segment', 'geo', 'industry', 'deal_type', 'custom')),
  dimension_key text NOT NULL DEFAULT '',
  dimension_value text NOT NULL,
  pipeline_id text,
  amount numeric NOT NULL
    CHECK (amount = round(amount, 4) AND abs(amount) < 100000000000000::numeric),
  source text NOT NULL
    CHECK (source IN ('runtime', 'file', 'hubspot', 'document', 'demo')),
  PRIMARY KEY (team_id, snapshot_id, version_id, row_id),
  FOREIGN KEY (team_id, snapshot_id)
    REFERENCES public.snapshots(team_id, snapshot_id) ON DELETE CASCADE,
  FOREIGN KEY (team_id, version_id, row_id)
    REFERENCES public.goal_version_rows(team_id, version_id, row_id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS snapshot_goal_rows_dimensional_unique_idx
  ON public.snapshot_goal_rows (
    team_id,
    snapshot_id,
    period,
    metric,
    dimension_type,
    dimension_key,
    lower(btrim(dimension_value)),
    COALESCE(NULLIF(btrim(pipeline_id), ''), '')
  );

CREATE OR REPLACE FUNCTION forkops_internal.check_goal_reference()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
  ref_row public.goal_version_rows%ROWTYPE;
BEGIN
  SELECT r.*
  INTO ref_row
  FROM public.goal_version_rows r
  WHERE (r.team_id, r.version_id, r.row_id) = (NEW.team_id, NEW.version_id, NEW.row_id);

  IF NOT FOUND
     OR (ref_row.subject, ref_row.period, ref_row.metric, ref_row.dimension_type, ref_row.dimension_key)
        IS DISTINCT FROM (NEW.subject, NEW.period, NEW.metric, NEW.dimension_type, NEW.dimension_key) THEN
    RAISE EXCEPTION 'Goal reference does not match goal_version_rows' USING ERRCODE = '23514';
  END IF;

  IF TG_TABLE_NAME = 'goal_active' THEN
    IF NEW.dimension_value_norm IS DISTINCT FROM pg_catalog.lower(pg_catalog.btrim(ref_row.dimension_value))
       OR NEW.pipeline_id_norm IS DISTINCT FROM COALESCE(NULLIF(pg_catalog.btrim(ref_row.pipeline_id), ''), '')
       OR NEW.is_deleted IS DISTINCT FROM ref_row.is_deleted THEN
      RAISE EXCEPTION 'Active goal key does not match goal_version_rows' USING ERRCODE = '23514';
    END IF;
  ELSIF TG_TABLE_NAME = 'snapshot_goal_rows' THEN
    IF ref_row.is_deleted
       OR ref_row.amount IS NULL
       OR NEW.amount <> ref_row.amount
       OR NEW.dimension_value IS DISTINCT FROM ref_row.dimension_value
       OR NEW.pipeline_id IS DISTINCT FROM ref_row.pipeline_id THEN
      RAISE EXCEPTION 'Snapshot goal row does not match goal_version_rows' USING ERRCODE = '23514';
    END IF;
    NEW.amount := pg_catalog.trim_scale(NEW.amount);
  END IF;

  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS check_goal_active_reference ON public.goal_active;
CREATE TRIGGER check_goal_active_reference
  BEFORE INSERT OR UPDATE ON public.goal_active
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.check_goal_reference();

DROP TRIGGER IF EXISTS check_snapshot_goal_reference ON public.snapshot_goal_rows;
CREATE TRIGGER check_snapshot_goal_reference
  BEFORE INSERT OR UPDATE ON public.snapshot_goal_rows
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.check_goal_reference();

-- ============================================================================
-- 5. Packages, Drafts, Access & Materialized Runs
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.workspace_package_versions (
  team_id uuid NOT NULL,
  package_name text NOT NULL
    CHECK (package_name ~ '^[a-z][a-z0-9_]{0,127}$'),
  version text NOT NULL
    CHECK (version ~ '^v[1-9][0-9]{0,30}$'),
  schema_version smallint NOT NULL DEFAULT 2 CHECK (schema_version = 2),
  extends text,
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 128),
  definition jsonb NOT NULL CHECK (jsonb_typeof(definition) = 'object'),
  definition_yaml text NOT NULL,
  context_yaml text,
  health_contract jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(health_contract) = 'object'),
  lock_manifest jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(lock_manifest) = 'object'),
  note text,
  created_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, package_name, version),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

DROP TRIGGER IF EXISTS immutable_workspace_package_versions ON public.workspace_package_versions;
CREATE TRIGGER immutable_workspace_package_versions
  BEFORE UPDATE OR DELETE ON public.workspace_package_versions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.immutable_row();

CREATE TABLE IF NOT EXISTS public.workspace_package_active (
  team_id uuid NOT NULL,
  package_name text NOT NULL,
  active_version text NOT NULL,
  display_title text,
  is_workspace_default boolean NOT NULL DEFAULT false,
  archived_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, package_name),
  FOREIGN KEY (team_id, package_name, active_version)
    REFERENCES public.workspace_package_versions(team_id, package_name, version) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS public.workspace_package_drafts (
  team_id uuid NOT NULL,
  package_name text NOT NULL
    CHECK (package_name ~ '^[a-z][a-z0-9_]{0,127}$'),
  updated_by text NOT NULL CHECK (length(btrim(updated_by)) > 0),
  base_version text,
  definition jsonb NOT NULL CHECK (jsonb_typeof(definition) = 'object'),
  definition_yaml text NOT NULL,
  context_yaml text,
  lock_manifest jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(lock_manifest) = 'object'),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, package_name, updated_by),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.package_members (
  team_id uuid NOT NULL,
  package_name text NOT NULL,
  member_email text NOT NULL
    CHECK (member_email = lower(btrim(member_email)) AND length(member_email) > 0),
  user_id uuid,
  role text NOT NULL DEFAULT 'viewer'
    CHECK (role IN ('owner', 'viewer')),
  status text NOT NULL DEFAULT 'active'
    CHECK (status IN ('active', 'revoked')),
  row_scope jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(row_scope) = 'object'),
  granted_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, package_name, member_email),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.package_runs (
  team_id uuid NOT NULL,
  run_id uuid NOT NULL DEFAULT gen_random_uuid(),
  package_name text NOT NULL,
  package_version text NOT NULL,
  scenario_name text,
  params jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(params) = 'object'),
  selection jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(selection) = 'object'),
  -- First-class typed row_scope & actor tracking for fail-closed v_package_outputs:
  row_scope jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(row_scope) = 'object'),
  executed_by_user_id uuid,
  executed_by_email text,
  snapshot_id uuid,
  status text NOT NULL DEFAULT 'completed'
    CHECK (status IN ('running', 'completed', 'failed')),
  headline text,
  outputs jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(outputs) = 'array'),
  payload_bytes integer NOT NULL DEFAULT 0 CHECK (payload_bytes >= 0),
  started_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  PRIMARY KEY (team_id, run_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_package_runs_team_pkg_completed
  ON public.package_runs (team_id, package_name, completed_at DESC);
CREATE INDEX IF NOT EXISTS idx_package_runs_team_executor
  ON public.package_runs (team_id, executed_by_user_id);

CREATE TABLE IF NOT EXISTS public.package_audit_log (
  team_id uuid NOT NULL,
  audit_id uuid NOT NULL DEFAULT gen_random_uuid(),
  package_name text NOT NULL,
  action text NOT NULL,
  actor_id text,
  actor_email text,
  version text,
  details jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(details) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, audit_id),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

-- ============================================================================
-- 6. Stateful Operational Package Extension — Human Forecasting
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.forecast_programs (
  team_id uuid NOT NULL,
  program_id uuid NOT NULL DEFAULT gen_random_uuid(),
  slug text NOT NULL DEFAULT 'default'
    CHECK (slug ~ '^[a-z][a-z0-9_-]{0,63}$'),
  title text NOT NULL DEFAULT 'Sales Forecast'
    CHECK (length(btrim(title)) BETWEEN 1 AND 128),
  pipeline_id text,
  cadence text NOT NULL DEFAULT 'weekly'
    CHECK (cadence IN ('weekly', 'biweekly', 'monthly')),
  final_due_weekday smallint NOT NULL DEFAULT 2
    CHECK (final_due_weekday BETWEEN 0 AND 6),
  final_due_time_local time NOT NULL DEFAULT '17:00',
  timezone text NOT NULL DEFAULT 'America/Chicago'
    CHECK (length(btrim(timezone)) BETWEEN 1 AND 64),
  default_layer_offset_hours integer NOT NULL DEFAULT 24
    CHECK (default_layer_offset_hours BETWEEN 0 AND 168),
  business_days_only boolean NOT NULL DEFAULT true,
  primary_call_category text NOT NULL DEFAULT 'most_likely'
    CHECK (length(btrim(primary_call_category)) BETWEEN 1 AND 64),
  categories jsonb NOT NULL DEFAULT '["commit", "most_likely", "best_case"]'::jsonb
    CHECK (jsonb_typeof(categories) = 'array'),
  hubspot_category_map jsonb NOT NULL DEFAULT '{"commit":"commit","bestcase":"best_case","best_case":"best_case","most_likely":"most_likely","pipeline":"pipeline","omitted":"omitted"}'::jsonb
    CHECK (jsonb_typeof(hubspot_category_map) = 'object'),
  layer_schedules jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(layer_schedules) = 'array'),
  config jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(config) = 'object'),
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by text,
  PRIMARY KEY (team_id, program_id),
  UNIQUE (team_id, slug),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_forecast_programs_team
  ON public.forecast_programs (team_id, is_active);

CREATE TABLE IF NOT EXISTS public.forecast_hierarchy_nodes (
  team_id uuid NOT NULL,
  program_id uuid NOT NULL,
  node_id uuid NOT NULL DEFAULT gen_random_uuid(),
  node_key text NOT NULL
    CHECK (length(btrim(node_key)) BETWEEN 1 AND 128),
  parent_node_id uuid,
  layer_depth integer NOT NULL DEFAULT 0
    CHECK (layer_depth BETWEEN 0 AND 10),
  layer_label text NOT NULL DEFAULT 'Team'
    CHECK (length(btrim(layer_label)) BETWEEN 1 AND 64),
  node_type text NOT NULL DEFAULT 'rep'
    CHECK (node_type IN ('rollup', 'rep')),
  display_name text NOT NULL
    CHECK (length(btrim(display_name)) BETWEEN 1 AND 128),
  owner_email text,
  segment_filter text,
  pipeline_id text,
  due_offset_hours integer
    CHECK (due_offset_hours IS NULL OR due_offset_hours BETWEEN 0 AND 336),
  claude_thread_url text,
  notifications_opted_out boolean NOT NULL DEFAULT false,
  is_active boolean NOT NULL DEFAULT true,
  effective_from date NOT NULL DEFAULT CURRENT_DATE,
  effective_to date,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, node_id),
  UNIQUE (team_id, program_id, node_id),
  -- Supports mid-year reorgs: same node_key may recur with disjoint effective_from dates.
  UNIQUE (team_id, program_id, node_key, effective_from),
  FOREIGN KEY (team_id, program_id)
    REFERENCES public.forecast_programs(team_id, program_id) ON DELETE CASCADE,
  FOREIGN KEY (team_id, program_id, parent_node_id)
    REFERENCES public.forecast_hierarchy_nodes(team_id, program_id, node_id) ON DELETE RESTRICT,
  CHECK (effective_to IS NULL OR effective_to >= effective_from),
  CHECK (parent_node_id IS NULL OR parent_node_id <> node_id)
);

-- At most one active (effective_to IS NULL) record per (team_id, program_id, node_key).
CREATE UNIQUE INDEX IF NOT EXISTS idx_forecast_hierarchy_nodes_active_key
  ON public.forecast_hierarchy_nodes (team_id, program_id, node_key)
  WHERE effective_to IS NULL;

CREATE INDEX IF NOT EXISTS idx_forecast_hierarchy_nodes_parent
  ON public.forecast_hierarchy_nodes (team_id, program_id, parent_node_id);

CREATE TABLE IF NOT EXISTS public.forecast_cycles (
  team_id uuid NOT NULL,
  program_id uuid NOT NULL,
  cycle_id uuid NOT NULL DEFAULT gen_random_uuid(),
  fiscal_period text NOT NULL CHECK (length(btrim(fiscal_period)) BETWEEN 1 AND 32),
  cycle_key text NOT NULL CHECK (length(btrim(cycle_key)) BETWEEN 1 AND 64),
  cycle_label text NOT NULL CHECK (length(btrim(cycle_label)) BETWEEN 1 AND 64),
  cycle_week_index integer NOT NULL DEFAULT 1 CHECK (cycle_week_index >= 1),
  final_due_at timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'locked')),
  locked_at timestamptz,
  locked_by text,
  closed_won_at_lock numeric,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(metadata) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, cycle_id),
  UNIQUE (team_id, program_id, cycle_id),
  UNIQUE (team_id, program_id, fiscal_period, cycle_key),
  FOREIGN KEY (team_id, program_id)
    REFERENCES public.forecast_programs(team_id, program_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_forecast_cycles_team_period
  ON public.forecast_cycles (team_id, program_id, fiscal_period, final_due_at DESC);

CREATE TABLE IF NOT EXISTS public.forecast_submissions (
  team_id uuid NOT NULL,
  program_id uuid NOT NULL,
  cycle_id uuid NOT NULL,
  node_id uuid NOT NULL,
  submission_id uuid NOT NULL DEFAULT gen_random_uuid(),
  version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  is_current boolean NOT NULL DEFAULT true,
  submission_kind text NOT NULL DEFAULT 'submission'
    CHECK (submission_kind IN ('submission', 'forecast', 'assessment', 'carry_forward', 'lock_snapshot')),
  submitted_by text,
  submitted_by_email text,
  submitted_at timestamptz NOT NULL DEFAULT now(),
  due_at timestamptz NOT NULL,
  is_late boolean NOT NULL DEFAULT false,
  closed_won_qtd numeric NOT NULL DEFAULT 0,
  commit_amount numeric,
  most_likely_amount numeric,
  best_case_amount numeric,
  custom_categories jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(custom_categories) = 'object'),
  children_rollup_commit numeric,
  children_rollup_most_likely numeric,
  children_rollup_best_case numeric,
  source text NOT NULL DEFAULT 'human_mcp'
    CHECK (source IN ('human_mcp', 'hubspot_baseline', 'carry_forward', 'call_override')),
  rationale text,
  deal_verdicts jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(deal_verdicts) = 'array'),
  field_insights jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(field_insights) = 'array'),
  call_actions jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(call_actions) = 'array'),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(metadata) = 'object'),
  PRIMARY KEY (team_id, submission_id),
  UNIQUE (team_id, cycle_id, node_id, version),
  FOREIGN KEY (team_id, program_id, cycle_id)
    REFERENCES public.forecast_cycles(team_id, program_id, cycle_id) ON DELETE CASCADE,
  FOREIGN KEY (team_id, program_id, node_id)
    REFERENCES public.forecast_hierarchy_nodes(team_id, program_id, node_id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_forecast_submissions_current
  ON public.forecast_submissions (team_id, cycle_id, node_id)
  WHERE is_current = true;

CREATE INDEX IF NOT EXISTS idx_forecast_submissions_team_cycle
  ON public.forecast_submissions (team_id, cycle_id, is_current);

CREATE INDEX IF NOT EXISTS idx_forecast_submissions_team_node
  ON public.forecast_submissions (team_id, node_id, submitted_at DESC);

-- Append-only ledger guard: allow only superseding is_current from true -> false.
CREATE OR REPLACE FUNCTION forkops_internal.guard_forecast_submission_update()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF pg_catalog.current_setting('forkops.allow_workspace_cascade_delete', true) = 'on' THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'forecast_submissions rows are append-only' USING ERRCODE = '55000';
  END IF;
  IF OLD.is_current = true AND NEW.is_current = false
     AND (NEW.team_id, NEW.program_id, NEW.cycle_id, NEW.node_id, NEW.submission_id, NEW.version,
          NEW.closed_won_qtd, NEW.commit_amount, NEW.most_likely_amount, NEW.best_case_amount,
          NEW.children_rollup_commit, NEW.children_rollup_most_likely, NEW.children_rollup_best_case,
          NEW.submission_kind, NEW.source, NEW.rationale, NEW.deal_verdicts, NEW.field_insights,
          NEW.call_actions, NEW.custom_categories)
         IS NOT DISTINCT FROM
         (OLD.team_id, OLD.program_id, OLD.cycle_id, OLD.node_id, OLD.submission_id, OLD.version,
          OLD.closed_won_qtd, OLD.commit_amount, OLD.most_likely_amount, OLD.best_case_amount,
          OLD.children_rollup_commit, OLD.children_rollup_most_likely, OLD.children_rollup_best_case,
          OLD.submission_kind, OLD.source, OLD.rationale, OLD.deal_verdicts, OLD.field_insights,
          OLD.call_actions, OLD.custom_categories) THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'forecast_submissions rows are append-only (only is_current true->false transition is allowed)'
    USING ERRCODE = '55000';
END $$;

DROP TRIGGER IF EXISTS guard_forecast_submission_update ON public.forecast_submissions;
CREATE TRIGGER guard_forecast_submission_update
  BEFORE UPDATE OR DELETE ON public.forecast_submissions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.guard_forecast_submission_update();

CREATE TABLE IF NOT EXISTS public.forecast_notifications_ledger (
  team_id uuid NOT NULL,
  program_id uuid NOT NULL,
  cycle_id uuid NOT NULL,
  node_id uuid NOT NULL,
  notification_id uuid NOT NULL DEFAULT gen_random_uuid(),
  idempotency_key text NOT NULL CHECK (length(btrim(idempotency_key)) BETWEEN 1 AND 128),
  node_key text NOT NULL,
  recipient_email text NOT NULL,
  channel text NOT NULL DEFAULT 'email'
    CHECK (channel IN ('email', 'sms', 'slack', 'webhook')),
  notification_kind text NOT NULL
    CHECK (notification_kind IN ('due_soon', 'overdue', 'stale_rollup', 'manual_nudge')),
  trigger_source text NOT NULL DEFAULT 'worker_cadence'
    CHECK (trigger_source IN ('manual_mcp', 'worker_cadence')),
  checkin_url text NOT NULL,
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'sent', 'skipped_unconfigured', 'failed')),
  provider_message_id text,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  dispatched_at timestamptz,
  PRIMARY KEY (team_id, notification_id),
  UNIQUE (team_id, cycle_id, node_id, idempotency_key),
  FOREIGN KEY (team_id, program_id, cycle_id)
    REFERENCES public.forecast_cycles(team_id, program_id, cycle_id) ON DELETE CASCADE,
  FOREIGN KEY (team_id, program_id, node_id)
    REFERENCES public.forecast_hierarchy_nodes(team_id, program_id, node_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_forecast_notifications_program_recent
  ON public.forecast_notifications_ledger (team_id, program_id, created_at DESC);

-- ============================================================================
-- 7. Canonical Read ABI v1.0 (`forkops_query.v_*` — 17 Security-Barrier Views)
--
-- Session GUC Contract (SET LOCAL inside per-query transaction):
--   forkops.team_id           UUID (required; missing/invalid fails closed -> 0 rows)
--   forkops.actor_role        'owner' | 'member' | 'viewer' (default fail-closed: 'viewer')
--   forkops.actor_email       normalized lowercase email (empty fails closed for rep match)
--   forkops.actor_user_id     optional UUID
--   forkops.scope_owner_email optional explicit row_scope owner filter
--   forkops.scope_segment     optional explicit row_scope segment filter
--   forkops.scope_pipeline_id optional explicit row_scope pipeline filter
-- ============================================================================

-- 7.1 forkops_query.v_deals (43 columns)
CREATE OR REPLACE VIEW forkops_query.v_deals
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  d.hubspot_id,
  d.dealname,
  d.amount,
  d.closedate,
  d.createdate,
  d.dealstage_id,
  d.dealstage,
  d.pipeline_id,
  d.owner_id,
  d.owner_email,
  r.name AS owner_name,
  d.dealtype,
  d.forecast_category,
  d.segment,
  COALESCE(NULLIF(d.primary_company_id, ''), NULLIF(d.revenue_fields->>'primary_company_id', '')) AS primary_company_id,
  c.name AS company_name,
  COALESCE(c.industry, NULLIF(d.revenue_fields->>'company_industry', '')) AS company_industry,
  COALESCE(c.numberofemployees::text, NULLIF(d.revenue_fields->>'company_size', '')) AS company_size,
  d.revenue_fields,
  d.custom_fields,
  d.synced_at,
  c.city AS company_city,
  c.state AS company_state,
  c.country AS company_country,
  c.postal_code AS company_postal_code,
  calc1.eff_stage_class AS stage_class,
  (calc1.eff_stage_class = 'closed_won') AS is_closed_won,
  (calc1.eff_stage_class = 'open') AS is_open,
  CASE
    WHEN calc1.close_ct IS NULL THEN NULL::text
    ELSE calc3.close_fy_label
         || ' Q'
         || ((((EXTRACT(MONTH FROM calc1.close_ct)::int - calc1.fy_start + 12) % 12) / 3) + 1)::text
  END AS fiscal_quarter,
  CASE
    WHEN calc1.close_ct IS NULL THEN NULL::text
    ELSE calc3.close_fy_label
         || ' '
         || (ARRAY['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'])[
           EXTRACT(MONTH FROM calc1.close_ct)::int
         ]
  END AS fiscal_month,
  CASE
    WHEN calc1.close_ct IS NOT NULL AND calc1.create_ct IS NOT NULL
      THEN GREATEST(0, (calc1.close_ct - calc1.create_ct))::integer
    ELSE NULL::integer
  END AS cycle_days,
  calc1.eff_amt AS canonical_amount,
  calc1.eff_amt AS effective_amount,
  CASE
    WHEN calc1.default_pid IS NOT NULL
      THEN (COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default') IS NOT DISTINCT FROM calc1.default_pid)
    WHEN ps.is_default_pipeline IS NOT NULL THEN ps.is_default_pipeline
    ELSE d.is_default_pipeline
  END AS is_default_pipeline,
  COALESCE(
    wsp.excluded_deal_types IS NOT NULL
    AND NULLIF(lower(btrim(d.dealtype)), '') IS NOT NULL
    AND lower(btrim(d.dealtype)) = ANY(wsp.excluded_deal_types),
    false
  ) AS is_excluded_deal_type,
  (calc1.eff_stage_class = 'closed_lost') AS is_closed_lost,
  ps.display_order AS stage_order,
  calc3.close_fy_label AS fiscal_year,
  CASE
    WHEN calc1.create_ct IS NULL THEN NULL::text
    ELSE calc3.create_fy_label
         || ' Q'
         || ((((EXTRACT(MONTH FROM calc1.create_ct)::int - calc1.fy_start + 12) % 12) / 3) + 1)::text
  END AS created_fiscal_quarter,
  CASE
    WHEN calc1.eff_stage_class = 'open' AND calc1.create_ct IS NOT NULL
      THEN GREATEST(0, ((now() AT TIME ZONE calc0.ws_tz)::date - calc1.create_ct))::integer
    ELSE NULL::integer
  END AS age_days,
  CASE
    WHEN calc1.eff_amt IS NULL THEN NULL::text
    WHEN calc1.eff_amt < 10000 THEN '<$10k'
    WHEN calc1.eff_amt < 25000 THEN '$10–25k'
    WHEN calc1.eff_amt < 50000 THEN '$25–50k'
    WHEN calc1.eff_amt < 100000 THEN '$50–100k'
    ELSE '$100k+'
  END AS deal_size_band,
  COALESCE(NULLIF(btrim(c.state_code), ''), calc3.norm_state) AS company_state_code,
  COALESCE(NULLIF(btrim(c.country_code), ''), calc2.norm_country) AS company_country_code
FROM public.deals d
LEFT JOIN public.workspace_semantic_profile wsp
  ON wsp.team_id = d.team_id
LEFT JOIN public.sync_state ss_pipe
  ON ss_pipe.team_id = d.team_id
 AND ss_pipe.key = 'hubspot.pipeline_id'
LEFT JOIN public.reps r
  ON r.team_id = d.team_id
 AND r.email = lower(d.owner_email)
LEFT JOIN public.companies c
  ON c.team_id = d.team_id
 AND c.hubspot_id = COALESCE(NULLIF(d.primary_company_id, ''), NULLIF(d.revenue_fields->>'primary_company_id', ''))
LEFT JOIN public.pipeline_stages ps
  ON ps.team_id = d.team_id
 AND ps.pipeline_id = COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
 AND ps.stage_id = d.dealstage_id
CROSS JOIN (
  SELECT COALESCE(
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
        WHERE w_tz.team_id = (
          CASE
            WHEN pg_catalog.current_setting('forkops.team_id', true)
                 ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
            ELSE NULL::uuid
          END
        )
      ) w_norm
    ),
    'America/Chicago'
  ) AS ws_tz
) calc0
CROSS JOIN LATERAL (
  SELECT
    LEAST(12, GREATEST(1, COALESCE(wsp.fiscal_year_start_month, 2)::int)) AS fy_start,
    CASE WHEN d.closedate IS NULL THEN NULL::date ELSE (d.closedate AT TIME ZONE calc0.ws_tz)::date END AS close_ct,
    CASE WHEN d.createdate IS NULL THEN NULL::date ELSE (d.createdate AT TIME ZONE calc0.ws_tz)::date END AS create_ct,
    COALESCE(
      ps.stage_class,
      CASE
        WHEN lower(btrim(COALESCE(d.dealstage, ''))) = 'closed won' THEN 'closed_won'
        WHEN lower(btrim(COALESCE(d.dealstage, ''))) = 'closed lost' THEN 'closed_lost'
        ELSE 'open'
      END
    ) AS eff_stage_class,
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
    END AS eff_amt,
    COALESCE(
      NULLIF(btrim(wsp.default_pipeline_id), ''),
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
      WHEN calc1.close_ct IS NULL THEN NULL::integer
      ELSE EXTRACT(YEAR FROM calc1.close_ct)::int
           + CASE WHEN calc1.fy_start > 1 AND EXTRACT(MONTH FROM calc1.close_ct)::int >= calc1.fy_start THEN 1 ELSE 0 END
    END AS close_fy,
    CASE
      WHEN calc1.create_ct IS NULL THEN NULL::integer
      ELSE EXTRACT(YEAR FROM calc1.create_ct)::int
           + CASE WHEN calc1.fy_start > 1 AND EXTRACT(MONTH FROM calc1.create_ct)::int >= calc1.fy_start THEN 1 ELSE 0 END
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
) calc3
WHERE d.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.owner_email, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.segment, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
       = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.2 forkops_query.v_companies (14 columns)
CREATE OR REPLACE VIEW forkops_query.v_companies
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  c.hubspot_id,
  c.name,
  c.domain,
  c.industry,
  c.numberofemployees,
  c.annualrevenue,
  c.custom_fields,
  c.synced_at,
  c.city,
  c.state,
  c.country,
  c.postal_code,
  c.state_code,
  c.country_code
FROM public.companies c
WHERE c.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    (
      NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
      AND NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
      AND NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    )
    OR EXISTS (
      SELECT 1
      FROM public.deals d
      WHERE d.team_id = c.team_id
        AND COALESCE(NULLIF(d.primary_company_id, ''), NULLIF(d.revenue_fields->>'primary_company_id', '')) = c.hubspot_id
        AND (
          NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
          OR lower(btrim(COALESCE(d.owner_email, '')))
             = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
        )
        AND (
          NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
          OR lower(btrim(COALESCE(d.segment, '')))
             = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
        )
        AND (
          NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
          OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
             = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
        )
    )
  );

-- 7.3 forkops_query.v_pipeline_stages (7 columns)
CREATE OR REPLACE VIEW forkops_query.v_pipeline_stages
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  ps.pipeline_id,
  ps.stage_id,
  ps.stage_label,
  ps.display_order,
  ps.stage_class,
  ps.probability,
  ps.is_default_pipeline
FROM public.pipeline_stages ps
WHERE ps.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR ps.pipeline_id = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.4 forkops_query.v_deal_stage_history (16 columns)
CREATE OR REPLACE VIEW forkops_query.v_deal_stage_history
  WITH (security_barrier = true, security_invoker = false) AS
WITH scoped_deals AS (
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
  LEFT JOIN public.workspace_semantic_profile wsp ON wsp.team_id = d.team_id
  LEFT JOIN public.reps r ON r.team_id = d.team_id AND r.email = lower(d.owner_email)
  LEFT JOIN public.pipeline_stages ps_cur
    ON ps_cur.team_id = d.team_id
   AND ps_cur.pipeline_id = COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
   AND ps_cur.stage_id = d.dealstage_id
  WHERE d.team_id = (
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END
  )
    AND (
      NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
      OR lower(btrim(COALESCE(d.owner_email, '')))
         = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
    )
    AND (
      NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
      OR lower(btrim(COALESCE(d.segment, '')))
         = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
    )
    AND (
      NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
      OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
         = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
    )
),
stage_events AS (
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
  JOIN scoped_deals sd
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
FROM stage_events se;

-- 7.5 forkops_query.v_deal_line_items (18 columns)
CREATE OR REPLACE VIEW forkops_query.v_deal_line_items
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  li.hubspot_id,
  li.deal_hubspot_id,
  d.dealname,
  d.dealstage,
  d.closedate,
  d.owner_email,
  li.product_hubspot_id,
  p.name AS product_name,
  p.hs_sku AS product_sku,
  li.name,
  li.quantity,
  li.price,
  li.amount,
  li.discount,
  li.hs_discount_percentage,
  li.hs_billing_period,
  li.custom_fields,
  li.synced_at
FROM public.line_items li
JOIN public.deals d
  ON d.team_id = li.team_id
 AND d.hubspot_id = li.deal_hubspot_id
LEFT JOIN public.products p
  ON p.team_id = li.team_id
 AND p.hubspot_id = li.product_hubspot_id
WHERE li.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.owner_email, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.segment, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
       = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.6 forkops_query.v_products (8 columns)
CREATE OR REPLACE VIEW forkops_query.v_products
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  p.hubspot_id,
  p.name,
  p.hs_sku,
  p.price,
  p.hs_billing_period,
  p.description,
  p.custom_fields,
  p.synced_at
FROM public.products p
WHERE p.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
);

-- 7.7 forkops_query.v_quotes (13 columns)
CREATE OR REPLACE VIEW forkops_query.v_quotes
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  q.hubspot_id,
  q.deal_hubspot_id,
  d.dealname,
  d.dealstage,
  d.owner_email,
  q.title,
  q.status,
  q.amount,
  q.currency,
  q.expiration_date,
  q.created_at_hs,
  q.custom_fields,
  q.synced_at
FROM public.quotes q
JOIN public.deals d
  ON d.team_id = q.team_id
 AND d.hubspot_id = q.deal_hubspot_id
WHERE q.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.owner_email, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.segment, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
       = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.8 forkops_query.v_forecasts (10 columns — Member Forecast Privacy + Row-Scope Enforced)
CREATE OR REPLACE VIEW forkops_query.v_forecasts
  WITH (security_barrier = true, security_invoker = false) AS
WITH ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.actor_email', true), ''))) AS actor_email,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
)
SELECT
  f.hubspot_id,
  f.owner_email,
  r.name AS owner_name,
  f.pipeline_id,
  f.period_start,
  f.period_end,
  f.forecast_type,
  f.amount,
  f.custom_fields,
  f.synced_at
FROM public.forecasts f
JOIN ctx ON ctx.tid = f.team_id
LEFT JOIN public.reps r
  ON r.team_id = f.team_id
 AND r.email = lower(f.owner_email)
WHERE ctx.scope_segment = ''
  AND (
    ctx.scope_pipeline = ''
    OR COALESCE(NULLIF(btrim(f.pipeline_id), ''), 'default') = ctx.scope_pipeline
  )
  AND (
    CASE
      WHEN ctx.scope_owner <> '' THEN
        lower(btrim(COALESCE(f.owner_email, ''))) = ctx.scope_owner
      WHEN ctx.actor_role = 'owner' THEN true
      ELSE (
        ctx.actor_email <> ''
        AND lower(btrim(COALESCE(f.owner_email, ''))) = ctx.actor_email
      )
    END
  );

-- 7.9 forkops_query.v_deal_history (7 columns)
CREATE OR REPLACE VIEW forkops_query.v_deal_history
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  h.hubspot_id,
  h.property_name,
  h.value,
  h.observed_at,
  d.dealname,
  d.owner_email,
  d.pipeline_id
FROM public.deal_property_history h
JOIN public.deals d
  ON d.team_id = h.team_id
 AND d.hubspot_id = h.hubspot_id
WHERE h.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.owner_email, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
    OR lower(btrim(COALESCE(d.segment, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default')
       = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.10 forkops_query.v_snapshots (6 columns)
CREATE OR REPLACE VIEW forkops_query.v_snapshots
  WITH (security_barrier = true, security_invoker = false) AS
SELECT
  s.snapshot_id,
  s.taken_at,
  s.snapshot_date,
  s.is_demo,
  s.label,
  s.definition_version
FROM public.snapshots s
WHERE s.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
);

-- 7.11 forkops_query.v_snapshot_deals (23 columns — snapshot_deals v2 point-in-time first)
CREATE OR REPLACE VIEW forkops_query.v_snapshot_deals
  WITH (security_barrier = true, security_invoker = false) AS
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
WHERE sd.team_id = (
  CASE
    WHEN pg_catalog.current_setting('forkops.team_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
    ELSE NULL::uuid
  END
)
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)), '') IS NULL
    OR lower(btrim(COALESCE(sd.owner_email, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_owner_email', true)))
  )
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_segment', true)), '') IS NULL
    OR lower(btrim(COALESCE(sd.segment, '')))
       = lower(btrim(pg_catalog.current_setting('forkops.scope_segment', true)))
  )
  -- Prioritize explicit forkops.scope_pipeline_id over workspace default_pipeline_id.
  AND (
    NULLIF(btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true)), '') IS NULL
    OR COALESCE(NULLIF(btrim(calc.eff_pipeline_id), ''), 'default')
       = btrim(pg_catalog.current_setting('forkops.scope_pipeline_id', true))
  );

-- 7.12 forkops_query.v_goals (10 columns — Unified Goals + Tombstones + Monthly Rollups + Member Quota Visibility)
CREATE OR REPLACE VIEW forkops_query.v_goals
  WITH (security_barrier = true, security_invoker = false) AS
WITH ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.actor_email', true), ''))) AS actor_email,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
),
ws_cal AS (
  SELECT
    ctx.tid,
    LEAST(12, GREATEST(1, COALESCE(wsp.fiscal_year_start_month, 2)::int)) AS fy_start
  FROM ctx
  LEFT JOIN public.workspace_semantic_profile wsp
    ON wsp.team_id = ctx.tid
),
tier1_goals AS (
  -- Tier 1: Active non-deleted versioned goals (runtime / file / document / demo / promoted hubspot).
  SELECT
    ga.team_id,
    gvr.dimension_type,
    gvr.dimension_key,
    gvr.dimension_value,
    gvr.period,
    gvr.metric,
    gvr.pipeline_id,
    gvr.amount,
    gvr.source,
    gv.confirmed_at AS observed_at
  FROM public.goal_active ga
  JOIN ctx ON ctx.tid = ga.team_id
  JOIN public.goal_version_rows gvr
    ON gvr.team_id = ga.team_id
   AND gvr.version_id = ga.version_id
   AND gvr.row_id = ga.row_id
  JOIN public.goal_versions gv
    ON gv.team_id = gvr.team_id
   AND gv.version_id = gvr.version_id
  WHERE NOT ga.is_deleted
    AND NOT gvr.is_deleted
    AND gvr.amount IS NOT NULL
),
tier2_hubspot_agg AS (
  -- Aggregate multi-row HubSpot native goals per dimensional key (fixes monthly/multi-goal collisions).
  SELECT
    ht.team_id,
    CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep'::text ELSE 'team'::text END AS dimension_type,
    ''::text AS dimension_key,
    CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team'::text END AS dimension_value,
    btrim(ht.period) AS period,
    lower(btrim(COALESCE(ht.metric, 'closed_won'))) AS metric,
    NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '') AS pipeline_id,
    pg_catalog.trim_scale(SUM(ht.target_amount)) AS amount,
    'hubspot'::text AS source,
    MAX(ht.synced_at) AS observed_at
  FROM public.hubspot_goal_targets ht
  JOIN ctx ON ctx.tid = ht.team_id
  WHERE NULLIF(btrim(COALESCE(ht.period, '')), '') IS NOT NULL
    AND ht.target_amount IS NOT NULL
    AND ht.target_amount > 0
  GROUP BY
    ht.team_id,
    CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep'::text ELSE 'team'::text END,
    CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team'::text END,
    btrim(ht.period),
    lower(btrim(COALESCE(ht.metric, 'closed_won'))),
    NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '')
),
tier2_goals AS (
  -- Tier 2: Read-only HubSpot baseline (suppressed by ANY Tier 1 active row OR tombstone in goal_active).
  SELECT
    hs.team_id,
    hs.dimension_type,
    hs.dimension_key,
    hs.dimension_value,
    hs.period,
    hs.metric,
    hs.pipeline_id,
    hs.amount,
    hs.source,
    hs.observed_at
  FROM tier2_hubspot_agg hs
  WHERE NOT EXISTS (
    SELECT 1
    FROM public.goal_active ga2
    WHERE ga2.team_id = hs.team_id
      AND ga2.period = hs.period
      AND ga2.metric = hs.metric
      AND ga2.dimension_type = hs.dimension_type
      AND ga2.dimension_key = hs.dimension_key
      AND ga2.dimension_value_norm = lower(btrim(hs.dimension_value))
      AND ga2.pipeline_id_norm = COALESCE(hs.pipeline_id, '')
  )
),
direct_goals AS (
  SELECT * FROM tier1_goals
  UNION ALL
  SELECT * FROM tier2_goals
),
monthly_candidates AS (
  -- Resolved monthly goals eligible for 3-month -> quarterly rollup (additive metrics only).
  SELECT
    dg.team_id,
    dg.dimension_type,
    dg.dimension_key,
    dg.dimension_value,
    lower(btrim(dg.dimension_value)) AS dimension_value_norm,
    dg.metric,
    COALESCE(dg.pipeline_id, '') AS pipeline_id_norm,
    dg.amount,
    dg.source,
    dg.observed_at,
    parsed.mon_num,
    parsed.fy_prefix
      || ' Q'
      || ((((parsed.mon_num - ws_cal.fy_start + 12) % 12) / 3) + 1)::text AS q_period
  FROM direct_goals dg
  CROSS JOIN ws_cal
  CROSS JOIN LATERAL (
    SELECT
      CASE
        WHEN upper(split_part(btrim(dg.period), ' ', 1)) ~ '^FY20[0-9]{2}$'
          THEN 'FY' || right(upper(split_part(btrim(dg.period), ' ', 1)), 2)
        ELSE upper(split_part(btrim(dg.period), ' ', 1))
      END AS fy_prefix,
      CASE lower(btrim(substring(btrim(dg.period) FROM '\s+([A-Za-z]{3})$')))
        WHEN 'jan' THEN 1
        WHEN 'feb' THEN 2
        WHEN 'mar' THEN 3
        WHEN 'apr' THEN 4
        WHEN 'may' THEN 5
        WHEN 'jun' THEN 6
        WHEN 'jul' THEN 7
        WHEN 'aug' THEN 8
        WHEN 'sep' THEN 9
        WHEN 'oct' THEN 10
        WHEN 'nov' THEN 11
        WHEN 'dec' THEN 12
        ELSE NULL::int
      END AS mon_num
  ) parsed
  WHERE btrim(dg.period) ~* '^FY([0-9]{2}|[0-9]{4})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)$'
    AND parsed.mon_num IS NOT NULL
    AND dg.metric NOT IN ('win_rate', 'nrr', 'acv')
),
monthly_quarter_groups AS (
  SELECT
    mc.team_id,
    mc.dimension_type,
    mc.dimension_key,
    MIN(mc.dimension_value) AS dimension_value,
    mc.dimension_value_norm,
    mc.q_period AS period,
    mc.metric,
    NULLIF(mc.pipeline_id_norm, '') AS pipeline_id,
    mc.pipeline_id_norm,
    pg_catalog.trim_scale(SUM(mc.amount)) AS amount,
    CASE
      WHEN COUNT(DISTINCT mc.source) = 1 THEN MIN(mc.source)
      ELSE 'runtime'::text
    END AS source,
    MAX(mc.observed_at) AS observed_at
  FROM monthly_candidates mc
  GROUP BY
    mc.team_id,
    mc.dimension_type,
    mc.dimension_key,
    mc.dimension_value_norm,
    mc.q_period,
    mc.metric,
    mc.pipeline_id_norm
  HAVING COUNT(DISTINCT mc.mon_num) = 3
),
monthly_quarter_rollups AS (
  -- Emit 3-month quarterly rollup ONLY when no direct quarterly goal/tombstone or HubSpot quarterly target exists.
  SELECT
    mq.team_id,
    mq.dimension_type,
    mq.dimension_key,
    mq.dimension_value,
    mq.period,
    mq.metric,
    mq.pipeline_id,
    mq.amount,
    mq.source,
    mq.observed_at
  FROM monthly_quarter_groups mq
  WHERE NOT EXISTS (
    SELECT 1
    FROM public.goal_active ga_q
    WHERE ga_q.team_id = mq.team_id
      AND ga_q.period = mq.period
      AND ga_q.metric = mq.metric
      AND ga_q.dimension_type = mq.dimension_type
      AND ga_q.dimension_key = mq.dimension_key
      AND ga_q.dimension_value_norm = mq.dimension_value_norm
      AND ga_q.pipeline_id_norm = mq.pipeline_id_norm
  )
    AND NOT EXISTS (
      SELECT 1
      FROM tier2_hubspot_agg hs_q
      WHERE hs_q.team_id = mq.team_id
        AND hs_q.period = mq.period
        AND hs_q.metric = mq.metric
        AND hs_q.dimension_type = mq.dimension_type
        AND hs_q.dimension_key = mq.dimension_key
        AND lower(btrim(hs_q.dimension_value)) = mq.dimension_value_norm
        AND COALESCE(hs_q.pipeline_id, '') = mq.pipeline_id_norm
    )
),
unified_goals AS (
  SELECT * FROM direct_goals
  UNION ALL
  SELECT * FROM monthly_quarter_rollups
)
SELECT
  ug.dimension_type,
  ug.dimension_key,
  ug.dimension_value,
  ug.period,
  ug.metric,
  ug.pipeline_id,
  ug.amount,
  ug.source,
  ug.observed_at,
  r.name AS owner_name
FROM unified_goals ug
CROSS JOIN ctx
LEFT JOIN public.reps r
  ON r.team_id = ug.team_id
 AND ug.dimension_type = 'rep'
 AND r.email = lower(btrim(ug.dimension_value))
WHERE
  (
    ctx.scope_pipeline = ''
    OR COALESCE(NULLIF(btrim(ug.pipeline_id), ''), 'default') = ctx.scope_pipeline
  )
  AND (
    ctx.scope_segment = ''
    OR (ug.dimension_type = 'segment' AND lower(btrim(ug.dimension_value)) = ctx.scope_segment)
  )
  AND (
    CASE
      WHEN ctx.scope_owner <> '' THEN (
        ug.dimension_type = 'rep'
        AND lower(btrim(ug.dimension_value)) = ctx.scope_owner
      )
      WHEN ctx.scope_segment <> '' THEN true
      WHEN ctx.actor_role = 'owner' THEN true
      ELSE (
        ug.dimension_type = 'team'
        OR (
          ug.dimension_type = 'rep'
          AND ctx.actor_email <> ''
          AND lower(btrim(ug.dimension_value)) = ctx.actor_email
        )
      )
    END
  );

-- 7.13 forkops_query.v_package_outputs (9 columns — Strict team_id + row_scope Match)
CREATE OR REPLACE VIEW forkops_query.v_package_outputs
  WITH (security_barrier = true, security_invoker = false) AS
WITH ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    CASE
      WHEN pg_catalog.current_setting('forkops.actor_user_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.actor_user_id', true)::uuid
      ELSE NULL::uuid
    END AS actor_uid,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
)
SELECT
  pr.run_id,
  pr.package_name,
  pr.package_version,
  COALESCE(pr.scenario_name, 'base') AS scenario_name,
  out_elem->>'id' AS output_id,
  out_elem->>'title' AS output_title,
  (row_with_ord.ord - 1)::integer AS row_index,
  row_with_ord.row_data,
  pr.completed_at
FROM public.package_runs pr
JOIN ctx ON ctx.tid = pr.team_id
CROSS JOIN LATERAL jsonb_array_elements(pr.outputs) AS out_elem
CROSS JOIN LATERAL jsonb_array_elements(
  CASE
    WHEN jsonb_typeof(out_elem->'rows') = 'array' THEN out_elem->'rows'
    WHEN jsonb_typeof(out_elem->'sample_rows') = 'array' THEN out_elem->'sample_rows'
    ELSE '[]'::jsonb
  END
) WITH ORDINALITY AS row_with_ord(row_data, ord)
WHERE pr.status = 'completed'
  AND lower(btrim(COALESCE(pr.row_scope->>'owner_email', ''))) = ctx.scope_owner
  AND lower(btrim(COALESCE(pr.row_scope->>'segment', ''))) = ctx.scope_segment
  AND btrim(COALESCE(pr.row_scope->>'pipeline_id', '')) = ctx.scope_pipeline
  AND (
    ctx.actor_role = 'owner'
    OR (ctx.scope_owner <> '' OR ctx.scope_segment <> '' OR ctx.scope_pipeline <> '')
    OR (pr.executed_by_user_id IS NOT NULL AND pr.executed_by_user_id = ctx.actor_uid)
  );

-- 7.14 forkops_query.v_forecast_hierarchy (24 columns — Subtree-Scoped)
CREATE OR REPLACE VIEW forkops_query.v_forecast_hierarchy
  WITH (security_barrier = true, security_invoker = false) AS
WITH RECURSIVE team_ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.actor_email', true), ''))) AS actor_email,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
),
visible_nodes AS (
  SELECT n.node_id, n.team_id, n.program_id
  FROM public.forecast_hierarchy_nodes n
  JOIN team_ctx ctx ON n.team_id = ctx.tid
  WHERE (
    CASE
      WHEN ctx.scope_owner <> '' THEN
        lower(btrim(COALESCE(n.owner_email, ''))) = ctx.scope_owner
      WHEN ctx.scope_segment <> '' THEN true
      WHEN ctx.actor_role = 'owner' THEN true
      ELSE (
        ctx.actor_email <> ''
        AND lower(btrim(COALESCE(n.owner_email, ''))) = ctx.actor_email
      )
    END
  )
  UNION
  SELECT child.node_id, child.team_id, child.program_id
  FROM public.forecast_hierarchy_nodes child
  JOIN visible_nodes vn
    ON child.team_id = vn.team_id
   AND child.program_id = vn.program_id
   AND child.parent_node_id = vn.node_id
)
SELECT
  p.slug AS program_slug,
  p.title AS program_title,
  p.cadence,
  p.final_due_weekday,
  p.final_due_time_local,
  p.timezone,
  p.default_layer_offset_hours,
  p.business_days_only,
  p.primary_call_category,
  n.node_key,
  pn.node_key AS parent_node_key,
  n.layer_depth,
  n.layer_label,
  n.node_type,
  n.display_name,
  n.owner_email,
  n.segment_filter,
  COALESCE(n.pipeline_id, p.pipeline_id) AS pipeline_id,
  COALESCE(n.due_offset_hours, n.layer_depth * p.default_layer_offset_hours) AS due_offset_hours,
  n.is_active,
  n.effective_from,
  n.effective_to,
  p.layer_schedules,
  n.claude_thread_url
FROM public.forecast_hierarchy_nodes n
JOIN visible_nodes vn
  ON vn.node_id = n.node_id
 AND vn.team_id = n.team_id
JOIN public.forecast_programs p
  ON p.program_id = n.program_id
 AND p.team_id = n.team_id
LEFT JOIN public.forecast_hierarchy_nodes pn
  ON pn.node_id = n.parent_node_id
 AND pn.team_id = n.team_id
CROSS JOIN team_ctx ctx
WHERE (
  ctx.scope_segment = ''
  OR lower(btrim(COALESCE(n.segment_filter, ''))) = ctx.scope_segment
)
  AND (
    ctx.scope_pipeline = ''
    OR COALESCE(NULLIF(btrim(COALESCE(n.pipeline_id, p.pipeline_id)), ''), 'default') = ctx.scope_pipeline
  );

-- 7.15 forkops_query.v_forecast_cycles (11 columns)
CREATE OR REPLACE VIEW forkops_query.v_forecast_cycles
  WITH (security_barrier = true, security_invoker = false) AS
WITH team_ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
)
SELECT
  p.slug AS program_slug,
  p.title AS program_title,
  c.fiscal_period,
  c.cycle_key,
  c.cycle_label,
  c.cycle_week_index,
  c.final_due_at,
  c.status,
  c.locked_at,
  CASE
    WHEN ctx.scope_owner <> '' OR ctx.scope_segment <> '' THEN NULL::numeric
    ELSE c.closed_won_at_lock
  END AS closed_won_at_lock,
  c.created_at
FROM public.forecast_cycles c
JOIN public.forecast_programs p
  ON p.team_id = c.team_id
 AND p.program_id = c.program_id
JOIN team_ctx ctx ON ctx.tid = c.team_id
WHERE ctx.scope_pipeline = ''
   OR COALESCE(NULLIF(btrim(p.pipeline_id), ''), 'default') = ctx.scope_pipeline;

-- 7.16 forkops_query.v_forecast_submissions (32 columns — Subtree-Scoped)
CREATE OR REPLACE VIEW forkops_query.v_forecast_submissions
  WITH (security_barrier = true, security_invoker = false) AS
WITH RECURSIVE team_ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.actor_email', true), ''))) AS actor_email,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
),
visible_nodes AS (
  SELECT n.node_id, n.team_id, n.program_id
  FROM public.forecast_hierarchy_nodes n
  JOIN team_ctx ctx ON n.team_id = ctx.tid
  WHERE (
    CASE
      WHEN ctx.scope_owner <> '' THEN
        lower(btrim(COALESCE(n.owner_email, ''))) = ctx.scope_owner
      WHEN ctx.scope_segment <> '' THEN true
      WHEN ctx.actor_role = 'owner' THEN true
      ELSE (
        ctx.actor_email <> ''
        AND lower(btrim(COALESCE(n.owner_email, ''))) = ctx.actor_email
      )
    END
  )
  UNION
  SELECT child.node_id, child.team_id, child.program_id
  FROM public.forecast_hierarchy_nodes child
  JOIN visible_nodes vn
    ON child.team_id = vn.team_id
   AND child.program_id = vn.program_id
   AND child.parent_node_id = vn.node_id
)
SELECT
  p.slug AS program_slug,
  c.fiscal_period,
  c.cycle_key,
  c.cycle_label,
  c.cycle_week_index,
  c.status AS cycle_status,
  n.node_key,
  n.layer_depth,
  n.layer_label,
  n.node_type,
  n.display_name,
  n.owner_email,
  s.version,
  s.is_current,
  s.submitted_by_email,
  s.submitted_at,
  s.due_at,
  s.is_late,
  s.closed_won_qtd,
  s.commit_amount,
  s.most_likely_amount,
  s.best_case_amount,
  s.children_rollup_commit,
  s.children_rollup_most_likely,
  s.children_rollup_best_case,
  CASE
    WHEN s.most_likely_amount IS NOT NULL AND s.children_rollup_most_likely IS NOT NULL
    THEN s.most_likely_amount - s.children_rollup_most_likely
    ELSE NULL::numeric
  END AS manager_override_delta,
  s.source,
  s.rationale,
  s.deal_verdicts,
  s.call_actions,
  s.submission_kind,
  s.field_insights
FROM public.forecast_submissions s
JOIN visible_nodes vn
  ON vn.team_id = s.team_id
 AND vn.program_id = s.program_id
 AND vn.node_id = s.node_id
JOIN public.forecast_hierarchy_nodes n
  ON n.team_id = s.team_id
 AND n.node_id = s.node_id
JOIN public.forecast_programs p
  ON p.team_id = s.team_id
 AND p.program_id = s.program_id
JOIN public.forecast_cycles c
  ON c.team_id = s.team_id
 AND c.cycle_id = s.cycle_id
CROSS JOIN team_ctx ctx
WHERE (
  ctx.scope_segment = ''
  OR lower(btrim(COALESCE(n.segment_filter, ''))) = ctx.scope_segment
)
  AND (
    ctx.scope_pipeline = ''
    OR COALESCE(NULLIF(btrim(COALESCE(n.pipeline_id, p.pipeline_id)), ''), 'default') = ctx.scope_pipeline
  );

-- 7.17 forkops_query.v_forecast_notifications (15 columns — Subtree-Scoped)
CREATE OR REPLACE VIEW forkops_query.v_forecast_notifications
  WITH (security_barrier = true, security_invoker = false) AS
WITH RECURSIVE team_ctx AS (
  SELECT
    CASE
      WHEN pg_catalog.current_setting('forkops.team_id', true)
           ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
      THEN pg_catalog.current_setting('forkops.team_id', true)::uuid
      ELSE NULL::uuid
    END AS tid,
    COALESCE(NULLIF(lower(btrim(pg_catalog.current_setting('forkops.actor_role', true))), ''), 'viewer') AS actor_role,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.actor_email', true), ''))) AS actor_email,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_owner_email', true), ''))) AS scope_owner,
    lower(btrim(COALESCE(pg_catalog.current_setting('forkops.scope_segment', true), ''))) AS scope_segment,
    btrim(COALESCE(pg_catalog.current_setting('forkops.scope_pipeline_id', true), '')) AS scope_pipeline
),
visible_nodes AS (
  SELECT n.node_id, n.team_id, n.program_id
  FROM public.forecast_hierarchy_nodes n
  JOIN team_ctx ctx ON n.team_id = ctx.tid
  WHERE (
    CASE
      WHEN ctx.scope_owner <> '' THEN
        lower(btrim(COALESCE(n.owner_email, ''))) = ctx.scope_owner
      WHEN ctx.scope_segment <> '' THEN true
      WHEN ctx.actor_role = 'owner' THEN true
      ELSE (
        ctx.actor_email <> ''
        AND lower(btrim(COALESCE(n.owner_email, ''))) = ctx.actor_email
      )
    END
  )
  UNION
  SELECT child.node_id, child.team_id, child.program_id
  FROM public.forecast_hierarchy_nodes child
  JOIN visible_nodes vn
    ON child.team_id = vn.team_id
   AND child.program_id = vn.program_id
   AND child.parent_node_id = vn.node_id
)
SELECT
  p.slug AS program_slug,
  c.fiscal_period,
  c.cycle_key,
  fn.node_key,
  n.display_name,
  n.layer_depth,
  n.layer_label,
  fn.recipient_email,
  fn.channel,
  fn.notification_kind,
  fn.trigger_source,
  fn.checkin_url,
  fn.status,
  fn.created_at,
  fn.dispatched_at
FROM public.forecast_notifications_ledger fn
JOIN visible_nodes vn
  ON vn.team_id = fn.team_id
 AND vn.program_id = fn.program_id
 AND vn.node_id = fn.node_id
JOIN public.forecast_hierarchy_nodes n
  ON n.team_id = fn.team_id
 AND n.node_id = fn.node_id
JOIN public.forecast_programs p
  ON p.team_id = fn.team_id
 AND p.program_id = fn.program_id
JOIN public.forecast_cycles c
  ON c.team_id = fn.team_id
 AND c.cycle_id = fn.cycle_id
CROSS JOIN team_ctx ctx
WHERE (
  ctx.scope_segment = ''
  OR lower(btrim(COALESCE(n.segment_filter, ''))) = ctx.scope_segment
)
  AND (
    ctx.scope_pipeline = ''
    OR COALESCE(NULLIF(btrim(COALESCE(n.pipeline_id, p.pipeline_id)), ''), 'default') = ctx.scope_pipeline
  );

-- ============================================================================
-- 8. Least-Privilege Grants for forkops_package_reader
-- ============================================================================

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM forkops_package_reader;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA forkops_internal FROM PUBLIC, forkops_package_reader;
REVOKE ALL ON ALL TABLES IN SCHEMA forkops_query FROM PUBLIC;
GRANT SELECT ON ALL TABLES IN SCHEMA forkops_query TO forkops_package_reader;
