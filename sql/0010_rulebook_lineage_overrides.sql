-- ============================================================================
-- ForkOps Core · Additive Migration 0010 · Versioned Workspace Rulebook,
-- Package Run Lineage & Sparse Override Forks
-- (ForkOps 17 · M3 · Vanilla PostgreSQL 16+ · Apache-2.0)
--
-- 1. Adds append-only `public.workspace_rulebook_versions` with composite PK
--    `(team_id, version)`, `forkops_internal.immutable_row()` trigger, least-
--    privilege role grants, and `ENABLE` + `FORCE ROW LEVEL SECURITY` scoped
--    strictly to Core roles (`forkops_migrator`, `forkops_worker`,
--    `forkops_mcp_server`, `forkops_package_reader`).
-- 2. Backfills existing `public.workspace_semantic_profile` rows cleanly into
--    `workspace_rulebook_versions` (`version = 1`, idempotent `ON CONFLICT DO
--    NOTHING`) and installs an `AFTER INSERT` trigger keeping
--    `public.workspace_semantic_profile` synchronized to the latest rulebook
--    version so every Read ABI v1.0 view remains 100% backwards compatible.
-- 3. Extends `public.package_runs` with additive nullable lineage columns:
--    `rulebook_version`, `parent_package_version`, `applied_rules_digest`,
--    and `rule_impacts`.
-- 4. Extends `public.workspace_package_versions` with additive nullable
--    `overrides jsonb` (`CHECK (overrides IS NULL OR jsonb_typeof(overrides) = 'object')`).
--
-- Safe to replay idempotently on vanilla PostgreSQL 16+ and hosted PostgreSQL;
-- Read ABI v1.0 strictly untouched.
-- ============================================================================

-- 1. Append-only Versioned Workspace Rulebook
CREATE TABLE IF NOT EXISTS public.workspace_rulebook_versions (
  team_id      uuid NOT NULL,
  version      integer NOT NULL CHECK (version >= 1),
  profile      jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(profile) = 'object'),
  shared_rules jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(shared_rules) = 'array'),
  note         text,
  created_by   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, version),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

-- Enforce strict append-only immutability (allows explicit workspace cascade delete only).
DROP TRIGGER IF EXISTS immutable_workspace_rulebook_versions ON public.workspace_rulebook_versions;
CREATE TRIGGER immutable_workspace_rulebook_versions
  BEFORE UPDATE OR DELETE ON public.workspace_rulebook_versions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.immutable_row();

-- 2. Idempotent Backfill: existing `workspace_semantic_profile` -> Rulebook v1
--    (Executed before installing the sync trigger so existing `updated_at` values stay intact.)
INSERT INTO public.workspace_rulebook_versions (
  team_id,
  version,
  profile,
  shared_rules,
  note,
  created_by,
  created_at
)
SELECT
  wsp.team_id,
  1,
  jsonb_build_object(
    'fiscal_year_start_month', wsp.fiscal_year_start_month,
    'revenue_field', wsp.revenue_field,
    'currency_code', wsp.currency_code,
    'default_pipeline_id', wsp.default_pipeline_id,
    'excluded_deal_types', to_jsonb(COALESCE(wsp.excluded_deal_types, ARRAY[]::text[])),
    'excluded_stage_ids', to_jsonb(COALESCE(wsp.excluded_stage_ids, ARRAY[]::text[])),
    'excluded_owner_emails', to_jsonb(COALESCE(wsp.excluded_owner_emails, ARRAY[]::text[])),
    'dimension_mappings', COALESCE(wsp.dimension_mappings, '{}'::jsonb),
    'calibration_status', wsp.calibration_status,
    'calibration_evidence', COALESCE(wsp.calibration_evidence, '{}'::jsonb),
    'profiled_at', wsp.profiled_at
  ),
  '[]'::jsonb,
  'Backfilled from workspace_semantic_profile',
  'system:migration_0010',
  COALESCE(wsp.updated_at, now())
FROM public.workspace_semantic_profile wsp
ON CONFLICT (team_id, version) DO NOTHING;

-- 3. AFTER INSERT Trigger: sync latest Rulebook version -> `public.workspace_semantic_profile`
CREATE OR REPLACE FUNCTION forkops_internal.sync_rulebook_to_semantic_profile()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
  v_max_version integer;
  v_existing public.workspace_semantic_profile%ROWTYPE;
  v_has_existing boolean;
  v_profile jsonb := COALESCE(NEW.profile, '{}'::jsonb);
  v_fy_start smallint;
  v_revenue_field text;
  v_currency_code text;
  v_default_pipeline_id text;
  v_excluded_deal_types text[];
  v_excluded_stage_ids text[];
  v_excluded_owner_emails text[];
  v_dimension_mappings jsonb;
  v_calibration_status text;
  v_calibration_evidence jsonb;
  v_profiled_at timestamptz;
BEGIN
  -- Keep `workspace_semantic_profile` pinned strictly to the latest version.
  SELECT pg_catalog.max(v.version)
    INTO v_max_version
    FROM public.workspace_rulebook_versions v
   WHERE v.team_id = NEW.team_id;

  IF v_max_version IS NOT NULL AND NEW.version < v_max_version THEN
    RETURN NEW;
  END IF;

  SELECT wsp.*
    INTO v_existing
    FROM public.workspace_semantic_profile wsp
   WHERE wsp.team_id = NEW.team_id;
  v_has_existing := FOUND;

  IF v_profile ? 'fiscal_year_start_month'
     AND NULLIF(pg_catalog.btrim(COALESCE(v_profile->>'fiscal_year_start_month', '')), '') IS NOT NULL THEN
    v_fy_start := (pg_catalog.btrim(v_profile->>'fiscal_year_start_month'))::smallint;
  ELSIF v_has_existing THEN
    v_fy_start := v_existing.fiscal_year_start_month;
  ELSE
    v_fy_start := 2;
  END IF;

  IF v_profile ? 'revenue_field'
     AND NULLIF(pg_catalog.btrim(COALESCE(v_profile->>'revenue_field', '')), '') IS NOT NULL THEN
    v_revenue_field := pg_catalog.btrim(v_profile->>'revenue_field');
  ELSIF v_has_existing THEN
    v_revenue_field := v_existing.revenue_field;
  ELSE
    v_revenue_field := 'amount';
  END IF;

  IF v_profile ? 'currency_code' THEN
    v_currency_code := NULLIF(pg_catalog.upper(pg_catalog.btrim(COALESCE(v_profile->>'currency_code', ''))), '');
  ELSIF v_has_existing THEN
    v_currency_code := v_existing.currency_code;
  ELSE
    v_currency_code := NULL;
  END IF;

  IF v_profile ? 'default_pipeline_id' THEN
    v_default_pipeline_id := NULLIF(pg_catalog.btrim(COALESCE(v_profile->>'default_pipeline_id', '')), '');
  ELSIF v_has_existing THEN
    v_default_pipeline_id := v_existing.default_pipeline_id;
  ELSE
    v_default_pipeline_id := NULL;
  END IF;

  IF v_profile ? 'excluded_deal_types' THEN
    IF pg_catalog.jsonb_typeof(v_profile->'excluded_deal_types') = 'array' THEN
      SELECT COALESCE(pg_catalog.array_agg(e.val), ARRAY[]::text[])
        INTO v_excluded_deal_types
        FROM pg_catalog.jsonb_array_elements_text(v_profile->'excluded_deal_types') AS e(val);
    ELSIF v_profile->'excluded_deal_types' = 'null'::jsonb THEN
      v_excluded_deal_types := ARRAY[]::text[];
    ELSE
      RAISE EXCEPTION 'workspace_rulebook_versions.profile.excluded_deal_types must be a JSON array'
        USING ERRCODE = '22023';
    END IF;
  ELSIF v_has_existing THEN
    v_excluded_deal_types := v_existing.excluded_deal_types;
  ELSE
    v_excluded_deal_types := ARRAY[]::text[];
  END IF;

  IF v_profile ? 'excluded_stage_ids' THEN
    IF pg_catalog.jsonb_typeof(v_profile->'excluded_stage_ids') = 'array' THEN
      SELECT COALESCE(pg_catalog.array_agg(e.val), ARRAY[]::text[])
        INTO v_excluded_stage_ids
        FROM pg_catalog.jsonb_array_elements_text(v_profile->'excluded_stage_ids') AS e(val);
    ELSIF v_profile->'excluded_stage_ids' = 'null'::jsonb THEN
      v_excluded_stage_ids := ARRAY[]::text[];
    ELSE
      RAISE EXCEPTION 'workspace_rulebook_versions.profile.excluded_stage_ids must be a JSON array'
        USING ERRCODE = '22023';
    END IF;
  ELSIF v_has_existing THEN
    v_excluded_stage_ids := v_existing.excluded_stage_ids;
  ELSE
    v_excluded_stage_ids := ARRAY[]::text[];
  END IF;

  IF v_profile ? 'excluded_owner_emails' THEN
    IF pg_catalog.jsonb_typeof(v_profile->'excluded_owner_emails') = 'array' THEN
      SELECT COALESCE(pg_catalog.array_agg(e.val), ARRAY[]::text[])
        INTO v_excluded_owner_emails
        FROM pg_catalog.jsonb_array_elements_text(v_profile->'excluded_owner_emails') AS e(val);
    ELSIF v_profile->'excluded_owner_emails' = 'null'::jsonb THEN
      v_excluded_owner_emails := ARRAY[]::text[];
    ELSE
      RAISE EXCEPTION 'workspace_rulebook_versions.profile.excluded_owner_emails must be a JSON array'
        USING ERRCODE = '22023';
    END IF;
  ELSIF v_has_existing THEN
    v_excluded_owner_emails := v_existing.excluded_owner_emails;
  ELSE
    v_excluded_owner_emails := ARRAY[]::text[];
  END IF;

  IF v_profile ? 'dimension_mappings' THEN
    IF pg_catalog.jsonb_typeof(v_profile->'dimension_mappings') = 'object' THEN
      v_dimension_mappings := v_profile->'dimension_mappings';
    ELSIF v_profile->'dimension_mappings' = 'null'::jsonb THEN
      v_dimension_mappings := '{}'::jsonb;
    ELSE
      RAISE EXCEPTION 'workspace_rulebook_versions.profile.dimension_mappings must be a JSON object'
        USING ERRCODE = '22023';
    END IF;
  ELSIF v_has_existing THEN
    v_dimension_mappings := v_existing.dimension_mappings;
  ELSE
    v_dimension_mappings := '{}'::jsonb;
  END IF;

  IF v_profile ? 'calibration_status'
     AND NULLIF(pg_catalog.btrim(COALESCE(v_profile->>'calibration_status', '')), '') IS NOT NULL THEN
    v_calibration_status := pg_catalog.btrim(v_profile->>'calibration_status');
  ELSIF v_has_existing THEN
    v_calibration_status := v_existing.calibration_status;
  ELSE
    v_calibration_status := 'uncalibrated';
  END IF;

  IF v_profile ? 'calibration_evidence' THEN
    IF pg_catalog.jsonb_typeof(v_profile->'calibration_evidence') = 'object' THEN
      v_calibration_evidence := v_profile->'calibration_evidence';
    ELSIF v_profile->'calibration_evidence' = 'null'::jsonb THEN
      v_calibration_evidence := '{}'::jsonb;
    ELSE
      RAISE EXCEPTION 'workspace_rulebook_versions.profile.calibration_evidence must be a JSON object'
        USING ERRCODE = '22023';
    END IF;
  ELSIF v_has_existing THEN
    v_calibration_evidence := v_existing.calibration_evidence;
  ELSE
    v_calibration_evidence := '{}'::jsonb;
  END IF;

  IF v_profile ? 'profiled_at' THEN
    v_profiled_at := NULLIF(pg_catalog.btrim(COALESCE(v_profile->>'profiled_at', '')), '')::timestamptz;
  ELSIF v_has_existing THEN
    v_profiled_at := v_existing.profiled_at;
  ELSE
    v_profiled_at := NULL;
  END IF;

  INSERT INTO public.workspace_semantic_profile (
    team_id,
    fiscal_year_start_month,
    revenue_field,
    currency_code,
    default_pipeline_id,
    excluded_deal_types,
    excluded_stage_ids,
    excluded_owner_emails,
    dimension_mappings,
    calibration_status,
    calibration_evidence,
    profiled_at,
    updated_at
  )
  VALUES (
    NEW.team_id,
    v_fy_start,
    v_revenue_field,
    v_currency_code,
    v_default_pipeline_id,
    v_excluded_deal_types,
    v_excluded_stage_ids,
    v_excluded_owner_emails,
    v_dimension_mappings,
    v_calibration_status,
    v_calibration_evidence,
    v_profiled_at,
    COALESCE(NEW.created_at, now())
  )
  ON CONFLICT (team_id) DO UPDATE SET
    fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
    revenue_field = EXCLUDED.revenue_field,
    currency_code = EXCLUDED.currency_code,
    default_pipeline_id = EXCLUDED.default_pipeline_id,
    excluded_deal_types = EXCLUDED.excluded_deal_types,
    excluded_stage_ids = EXCLUDED.excluded_stage_ids,
    excluded_owner_emails = EXCLUDED.excluded_owner_emails,
    dimension_mappings = EXCLUDED.dimension_mappings,
    calibration_status = EXCLUDED.calibration_status,
    calibration_evidence = EXCLUDED.calibration_evidence,
    profiled_at = EXCLUDED.profiled_at,
    updated_at = EXCLUDED.updated_at;

  RETURN NEW;
END $$;

REVOKE ALL ON FUNCTION forkops_internal.sync_rulebook_to_semantic_profile() FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON FUNCTION forkops_internal.sync_rulebook_to_semantic_profile() FROM forkops_package_reader;
  END IF;
END $$;

DROP TRIGGER IF EXISTS sync_rulebook_to_semantic_profile ON public.workspace_rulebook_versions;
CREATE TRIGGER sync_rulebook_to_semantic_profile
  AFTER INSERT ON public.workspace_rulebook_versions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.sync_rulebook_to_semantic_profile();

-- 4. Least-Privilege Role Grants & Tenant RLS (ENABLE + FORCE RLS) on `workspace_rulebook_versions`
REVOKE ALL ON TABLE public.workspace_rulebook_versions FROM PUBLIC;

DO $$
DECLARE
  policy_roles text;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON TABLE public.workspace_rulebook_versions FROM forkops_package_reader;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    GRANT ALL ON TABLE public.workspace_rulebook_versions TO forkops_migrator;
  END IF;

  -- Append-only: worker and MCP server may SELECT and INSERT versions, never UPDATE/DELETE/TRUNCATE.
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    GRANT SELECT, INSERT ON TABLE public.workspace_rulebook_versions TO forkops_worker;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.workspace_rulebook_versions FROM forkops_worker;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_mcp_server') THEN
    GRANT SELECT, INSERT ON TABLE public.workspace_rulebook_versions TO forkops_mcp_server;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.workspace_rulebook_versions FROM forkops_mcp_server;
  END IF;

  -- Scope Core's tenant-isolation policy strictly to Core's own roles (plus a non-superuser
  -- single-tenant owner running migrations) so downstream extensions adding per-user RLS
  -- on separate roles are never OR-widened by a TO PUBLIC permissive policy.
  SELECT COALESCE(string_agg(quote_ident(rolname), ', ' ORDER BY rolname), '')
    INTO policy_roles
    FROM pg_roles
   WHERE rolname IN (
           'forkops_migrator',
           'forkops_worker',
           'forkops_mcp_server',
           'forkops_package_reader'
         )
      OR (rolname = current_user AND NOT rolsuper AND NOT rolbypassrls);

  ALTER TABLE public.workspace_rulebook_versions ENABLE ROW LEVEL SECURITY;
  ALTER TABLE public.workspace_rulebook_versions FORCE ROW LEVEL SECURITY;
  DROP POLICY IF EXISTS forkops_tenant_isolation ON public.workspace_rulebook_versions;
  IF policy_roles <> '' THEN
    EXECUTE format(
      'CREATE POLICY forkops_tenant_isolation ON public.workspace_rulebook_versions FOR ALL TO %s '
      'USING (team_id = (SELECT NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid)) '
      'WITH CHECK (team_id = (SELECT NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid))',
      policy_roles
    );
  END IF;
END $$;

-- 5. Extend `public.package_runs` with additive nullable Run Lineage columns
ALTER TABLE public.package_runs
  ADD COLUMN IF NOT EXISTS rulebook_version integer,
  ADD COLUMN IF NOT EXISTS parent_package_version text,
  ADD COLUMN IF NOT EXISTS applied_rules_digest text,
  ADD COLUMN IF NOT EXISTS rule_impacts jsonb;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.package_runs'::regclass
      AND conname = 'package_runs_rulebook_version_chk'
  ) THEN
    ALTER TABLE public.package_runs
      ADD CONSTRAINT package_runs_rulebook_version_chk
      CHECK (rulebook_version IS NULL OR rulebook_version >= 1);
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_package_runs_team_rulebook_version
  ON public.package_runs (team_id, rulebook_version)
  WHERE rulebook_version IS NOT NULL;

-- 6. Extend `public.workspace_package_versions` with additive sparse `overrides jsonb`
ALTER TABLE public.workspace_package_versions
  ADD COLUMN IF NOT EXISTS overrides jsonb;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conrelid = 'public.workspace_package_versions'::regclass
      AND conname = 'workspace_package_versions_overrides_object_chk'
  ) THEN
    ALTER TABLE public.workspace_package_versions
      ADD CONSTRAINT workspace_package_versions_overrides_object_chk
      CHECK (overrides IS NULL OR jsonb_typeof(overrides) = 'object');
  END IF;
END $$;
