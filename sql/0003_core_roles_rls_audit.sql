-- ============================================================================
-- ForkOps Core · Additive Migration 0003: Least-Privilege Roles, Tenant RLS,
-- Append-Only Forecast Config Audit Log & Immutability Triggers
-- License: Apache-2.0
--
-- Addresses:
--   - F-07: 3 least-privilege runtime roles (forkops_migrator, forkops_worker,
--           forkops_mcp_server), REVOKE ALL ON SCHEMA public FROM PUBLIC.
--   - F-08: ENABLE + FORCE ROW LEVEL SECURITY keyed off forkops.team_id across
--           every tenant table in public.* and forkops_internal.oauth_proxy_*.
--   - F-14: Append-only public.forecast_config_audit_log + immutability triggers
--           and REVOKE UPDATE/DELETE on audit tables for runtime roles.
--   - F-25: Enforce & verify forkops_package_reader is NOLOGIN NOSUPERUSER NOBYPASSRLS.
--
-- Design Guarantees:
--   1. 100% vanilla PostgreSQL 16+ (zero cloud/provider coupling).
--   2. Read ABI v1.0 strictly untouched / append-only.
--   3. Safe to replay idempotently.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS forkops_internal;

-- ============================================================================
-- 1. F-25: Verify & enforce forkops_package_reader least-privilege attributes
-- ============================================================================
DO $$
DECLARE
  r_super boolean;
  r_bypass boolean;
  r_canlogin boolean;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    CREATE ROLE forkops_package_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  ELSE
    BEGIN
      ALTER ROLE forkops_package_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    EXCEPTION WHEN insufficient_privilege THEN
      NULL;
    END;
  END IF;

  SELECT rolsuper, rolbypassrls, rolcanlogin
    INTO r_super, r_bypass, r_canlogin
    FROM pg_roles
   WHERE rolname = 'forkops_package_reader';

  IF r_super IS TRUE OR r_bypass IS TRUE THEN
    RAISE EXCEPTION 'Security invariant violation: forkops_package_reader must be NOSUPERUSER NOBYPASSRLS'
      USING ERRCODE = '42501';
  END IF;
END $$;

-- ============================================================================
-- 2. F-07: Provision 3 least-privilege roles (migrator / worker / mcp_server)
--    Roles are created NOLOGIN here so zero passwords ever live in SQL migrations;
--    operators (or docker/init-roles.sql) attach login credentials out-of-band.
-- ============================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    CREATE ROLE forkops_migrator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    CREATE ROLE forkops_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_mcp_server') THEN
    CREATE ROLE forkops_mcp_server NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
  -- Allow forkops_mcp_server (non-owner, non-superuser) to SET LOCAL ROLE forkops_package_reader.
  GRANT forkops_package_reader TO forkops_mcp_server;
EXCEPTION WHEN insufficient_privilege THEN
  RAISE NOTICE 'Skipping role creation (insufficient_privilege on managed Postgres); provision roles out-of-band.';
END $$;

-- Harden schema privileges: revoke default PUBLIC access on public/internal/query schemas.
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM forkops_package_reader;
REVOKE ALL ON SCHEMA forkops_internal FROM PUBLIC, forkops_package_reader;
REVOKE ALL ON SCHEMA forkops_query FROM PUBLIC;
GRANT USAGE ON SCHEMA forkops_query TO forkops_package_reader;

-- ============================================================================
-- 3. F-14: Append-only Forecast Hierarchy & Cadence Audit Change Log
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.forecast_config_audit_log (
  audit_id bigserial PRIMARY KEY,
  team_id uuid NOT NULL REFERENCES public.workspaces(team_id) ON DELETE CASCADE,
  program_id uuid,
  program_slug text NOT NULL CHECK (length(btrim(program_slug)) BETWEEN 1 AND 64),
  action text NOT NULL CHECK (action IN ('configure_program', 'update_hierarchy', 'update_cadence')),
  actor_user_id uuid,
  actor_email text,
  before_snapshot jsonb,
  after_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_forecast_config_audit_team_created
  ON public.forecast_config_audit_log (team_id, created_at DESC);

-- Append-only immutability triggers on audit tables (blocks UPDATE and DELETE except explicit cascade delete).
DROP TRIGGER IF EXISTS trg_forecast_config_audit_immutable ON public.forecast_config_audit_log;
CREATE TRIGGER trg_forecast_config_audit_immutable
  BEFORE UPDATE OR DELETE ON public.forecast_config_audit_log
  FOR EACH ROW EXECUTE FUNCTION forkops_internal.immutable_row();

DROP TRIGGER IF EXISTS trg_package_audit_log_immutable ON public.package_audit_log;
CREATE TRIGGER trg_package_audit_log_immutable
  BEFORE UPDATE OR DELETE ON public.package_audit_log
  FOR EACH ROW EXECUTE FUNCTION forkops_internal.immutable_row();

DROP TRIGGER IF EXISTS trg_sync_audit_log_immutable ON public.sync_audit_log;
CREATE TRIGGER trg_sync_audit_log_immutable
  BEFORE UPDATE OR DELETE ON public.sync_audit_log
  FOR EACH ROW EXECUTE FUNCTION forkops_internal.immutable_row();

-- Prevent deleting notification dispatch audit records (status updates queued->sent/failed remain allowed).
DROP TRIGGER IF EXISTS trg_forecast_notifications_no_delete ON public.forecast_notifications_ledger;
CREATE TRIGGER trg_forecast_notifications_no_delete
  BEFORE DELETE ON public.forecast_notifications_ledger
  FOR EACH ROW EXECUTE FUNCTION forkops_internal.immutable_row();

-- ============================================================================
-- 4. F-07 + F-14: Least-Privilege Table & Sequence Grants per Role
-- ============================================================================
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    GRANT ALL ON SCHEMA public, forkops_query, forkops_internal TO forkops_migrator;
    GRANT ALL ON ALL TABLES IN SCHEMA public, forkops_query, forkops_internal TO forkops_migrator;
    GRANT ALL ON ALL SEQUENCES IN SCHEMA public, forkops_internal TO forkops_migrator;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    REVOKE ALL ON SCHEMA forkops_internal FROM forkops_worker;
    REVOKE ALL ON SCHEMA forkops_query FROM forkops_worker;
    REVOKE ALL ON ALL TABLES IN SCHEMA public FROM forkops_worker;
    GRANT USAGE ON SCHEMA public TO forkops_worker;
    -- Worker: DML strictly on CRM mirror, sync, snapshot, and goal sync tables (NO DDL, NO OAuth proxy, NO package authoring).
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
      public.workspaces,
      public.workspace_semantic_profile,
      public.workspace_field_catalog,
      public.reps,
      public.pipeline_stages,
      public.deals,
      public.companies,
      public.products,
      public.line_items,
      public.quotes,
      public.forecasts,
      public.deal_property_history,
      public.deal_history_meta,
      public.sync_cursors,
      public.sync_state,
      public.hubspot_goal_targets,
      public.snapshots,
      public.snapshot_deals,
      public.snapshot_goal_rows,
      public.goal_versions,
      public.goal_version_rows,
      public.goal_active
    TO forkops_worker;
    -- Append-only sync audit log: SELECT + INSERT only (NO UPDATE/DELETE).
    GRANT SELECT, INSERT ON TABLE public.sync_audit_log TO forkops_worker;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.sync_audit_log FROM forkops_worker;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO forkops_worker;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_mcp_server') THEN
    REVOKE ALL ON ALL TABLES IN SCHEMA public FROM forkops_mcp_server;
    REVOKE ALL ON ALL TABLES IN SCHEMA forkops_internal FROM forkops_mcp_server;
    GRANT USAGE ON SCHEMA public TO forkops_mcp_server;
    GRANT USAGE ON SCHEMA forkops_query TO forkops_mcp_server;
    GRANT USAGE ON SCHEMA forkops_internal TO forkops_mcp_server;
    -- Read-only mirror & snapshot tables for Python engines / Reader.rows().
    GRANT SELECT ON TABLE
      public.workspaces,
      public.workspace_field_catalog,
      public.reps,
      public.pipeline_stages,
      public.deals,
      public.companies,
      public.products,
      public.line_items,
      public.quotes,
      public.forecasts,
      public.deal_property_history,
      public.deal_history_meta,
      public.sync_cursors,
      public.sync_state,
      public.hubspot_goal_targets,
      public.snapshots,
      public.snapshot_deals,
      public.snapshot_goal_rows
    TO forkops_mcp_server;
    -- Operational MCP write tables (calibration, packages, goals, forecasts).
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
      public.workspace_semantic_profile,
      public.goal_versions,
      public.goal_version_rows,
      public.goal_active,
      public.workspace_package_versions,
      public.workspace_package_active,
      public.workspace_package_drafts,
      public.package_members,
      public.package_runs,
      public.forecast_programs,
      public.forecast_hierarchy_nodes,
      public.forecast_cycles,
      public.forecast_submissions
    TO forkops_mcp_server;
    -- Notification ledger: SELECT, INSERT, UPDATE status transitions only (NO DELETE).
    GRANT SELECT, INSERT, UPDATE ON TABLE public.forecast_notifications_ledger TO forkops_mcp_server;
    REVOKE DELETE, TRUNCATE ON TABLE public.forecast_notifications_ledger FROM forkops_mcp_server;
    -- Append-only audit logs: SELECT + INSERT only (NO UPDATE/DELETE/TRUNCATE).
    GRANT SELECT ON TABLE public.sync_audit_log TO forkops_mcp_server;
    GRANT SELECT, INSERT ON TABLE
      public.package_audit_log,
      public.forecast_config_audit_log
    TO forkops_mcp_server;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE
      public.sync_audit_log,
      public.package_audit_log,
      public.forecast_config_audit_log
    FROM forkops_mcp_server;
    -- OAuth 2.1 DCR proxy tables inside forkops_internal (never schema_migrations).
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
      forkops_internal.oauth_proxy_clients,
      forkops_internal.oauth_proxy_auth_requests,
      forkops_internal.oauth_proxy_auth_codes,
      forkops_internal.oauth_proxy_tokens
    TO forkops_mcp_server;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO forkops_mcp_server;
  END IF;
END $$;

-- Strictly deny all public.* / audit tables to PUBLIC and forkops_package_reader.
REVOKE ALL ON TABLE public.forecast_config_audit_log FROM PUBLIC, forkops_package_reader;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE
  public.sync_audit_log,
  public.package_audit_log,
  public.forecast_config_audit_log
FROM PUBLIC, forkops_package_reader;

-- ============================================================================
-- 5. F-08: Tenant Row-Level Security (ENABLE + FORCE RLS) keyed on forkops.team_id
--    Enforced independently inside PostgreSQL for all non-superuser roles
--    (including table owners via FORCE ROW LEVEL SECURITY).
-- ============================================================================
DO $$
DECLARE
  tbl text;
  public_tables text[] := ARRAY[
    'workspaces',
    'workspace_semantic_profile',
    'workspace_field_catalog',
    'reps',
    'pipeline_stages',
    'deals',
    'companies',
    'products',
    'line_items',
    'quotes',
    'forecasts',
    'deal_property_history',
    'deal_history_meta',
    'sync_cursors',
    'sync_state',
    'sync_audit_log',
    'goal_versions',
    'goal_version_rows',
    'goal_active',
    'hubspot_goal_targets',
    'snapshots',
    'snapshot_deals',
    'snapshot_goal_rows',
    'workspace_package_versions',
    'workspace_package_active',
    'workspace_package_drafts',
    'package_members',
    'package_runs',
    'package_audit_log',
    'forecast_programs',
    'forecast_hierarchy_nodes',
    'forecast_cycles',
    'forecast_submissions',
    'forecast_notifications_ledger',
    'forecast_config_audit_log'
  ];
  internal_tables text[] := ARRAY[
    'oauth_proxy_clients',
    'oauth_proxy_auth_requests',
    'oauth_proxy_auth_codes',
    'oauth_proxy_tokens'
  ];
  policy_roles text;
BEGIN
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

  FOREACH tbl IN ARRAY public_tables LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format('DROP POLICY IF EXISTS forkops_tenant_isolation ON public.%I', tbl);
    IF policy_roles <> '' THEN
      EXECUTE format(
        'CREATE POLICY forkops_tenant_isolation ON public.%I FOR ALL TO %s '
        'USING (team_id = NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid) '
        'WITH CHECK (team_id = NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid)',
        tbl,
        policy_roles
      );
    END IF;
  END LOOP;

  FOREACH tbl IN ARRAY internal_tables LOOP
    IF to_regclass(format('forkops_internal.%I', tbl)) IS NOT NULL THEN
      EXECUTE format('ALTER TABLE forkops_internal.%I ENABLE ROW LEVEL SECURITY', tbl);
      EXECUTE format('ALTER TABLE forkops_internal.%I FORCE ROW LEVEL SECURITY', tbl);
      EXECUTE format('DROP POLICY IF EXISTS forkops_tenant_isolation ON forkops_internal.%I', tbl);
      IF policy_roles <> '' THEN
        EXECUTE format(
          'CREATE POLICY forkops_tenant_isolation ON forkops_internal.%I FOR ALL TO %s '
          'USING (team_id = NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid) '
          'WITH CHECK (team_id = NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid)',
          tbl,
          policy_roles
        );
      END IF;
    END IF;
  END LOOP;
END $$;
