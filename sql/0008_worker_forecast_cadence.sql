-- ============================================================================
-- ForkOps Core · Additive Migration 0008: Least-Privilege Forecast Cadence
-- Grants for forkops_worker
-- License: Apache-2.0
--
-- Grants forkops_worker the minimum privileges required to run automated
-- weekly forecast cadence passes (`run_forecast_cadence_pass`) under
-- NOBYPASSRLS + FORCE ROW LEVEL SECURITY:
--   - SELECT on forecast_programs, forecast_hierarchy_nodes, forecast_submissions
--   - SELECT, INSERT on forecast_cycles (auto-open current cycle; never update/lock/delete)
--   - SELECT, INSERT, UPDATE on forecast_notifications_ledger (queue + mark sent/failed; never delete)
--
-- Design Guarantees:
--   1. 100% vanilla PostgreSQL 16+ (zero cloud/provider coupling).
--   2. Read ABI v1.0 (`forkops_query.v_*`) strictly untouched.
--   3. Safe to replay idempotently.
-- ============================================================================

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    GRANT SELECT ON TABLE
      public.forecast_programs,
      public.forecast_hierarchy_nodes,
      public.forecast_submissions
    TO forkops_worker;

    GRANT SELECT, INSERT ON TABLE
      public.forecast_cycles
    TO forkops_worker;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE
      public.forecast_cycles
    FROM forkops_worker;

    GRANT SELECT, INSERT, UPDATE ON TABLE
      public.forecast_notifications_ledger
    TO forkops_worker;
    REVOKE DELETE, TRUNCATE ON TABLE
      public.forecast_notifications_ledger
    FROM forkops_worker;
  END IF;
END $$;
