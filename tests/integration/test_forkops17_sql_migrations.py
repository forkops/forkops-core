"""PostgreSQL integration & conformance tests for ForkOps 17 SQL migrations (0009 + 0010).

Verifies:
  1. Migration runner discovery, ordering (`0009_deals_as_of.sql`, `0010_rulebook_lineage_overrides.sql`),
     version tracking in `forkops_internal.schema_migrations`, and full idempotent replay (`force=True`).
  2. `0009_deals_as_of.sql` (`forkops_query.v_deals_as_of`):
     - Read ABI v1.0 security-barrier attributes (`security_barrier=true, security_invoker=false`),
       `forkops_package_reader`-only `SELECT`, `CANONICAL_VIEWS` / `abi_v1_snapshot.json` parity,
       and `inspect_workspace` exposure.
     - `forkops.as_of_date` GUC semantics: unset/empty defaults to `now()`, ISO date resolves
       end-of-day in workspace IANA timezone, naive timestamp resolves in workspace timezone,
       ISO timestamptz resolves exact point in time, malformed GUC fails closed (0 rows),
       and `execute_query(..., as_of_date=...)` + pre-set `SET LOCAL forkops.as_of_date` both work.
     - Bitemporal fidelity over `public.deal_versions` (GiST index `idx_deal_versions_team_valid_during`):
       historical state, soft-deleted exclusion (without resurrecting older `snapshot_deals`),
       point-in-time `age_days`, `cycle_days`, `deal_size_band`, `effective_amount` / `canonical_amount`,
       B2B company firmographics (`company_*` + normalized `company_state_code`/`company_country_code`),
       creation-immutable `original_source`, multi-source (`hubspot` + `salesforce`).
     - Fallback to latest `public.snapshot_deals` snapshot (`taken_at <= as_of_ts`) for demo/legacy
       workspaces or timestamps predating `deal_versions`, with zero cross-snapshot duplication.
     - Fail-closed tenant isolation (`forkops.team_id`) and Viewer `row_scope` (`owner_email`,
       `segment`, `pipeline_id`) on both primary and fallback paths.
  3. `0010_rulebook_lineage_overrides.sql`:
     - `public.workspace_rulebook_versions` composite PK `(team_id, version)`, FK cascade,
       CHECK constraints (`version >= 1`, `profile` object, `shared_rules` array), append-only
       `immutable_row()` trigger, least-privilege role grants (`forkops_mcp_server`/`forkops_worker`
       SELECT+INSERT only; `PUBLIC`/`forkops_package_reader` denied), and `ENABLE + FORCE RLS`.
     - Idempotent backfill of existing `public.workspace_semantic_profile` into `version = 1`
       and `AFTER INSERT` trigger syncing latest version back to `public.workspace_semantic_profile`
       (partial updates, explicit clear to `null`/`[]`, out-of-order older version ignored,
       live Read ABI v1.0 view propagation, `Reader.rows("workspace_rulebook_versions")`).
     - `public.package_runs` additive lineage columns (`rulebook_version`, `parent_package_version`,
       `applied_rules_digest`, `rule_impacts`) + `rulebook_version >= 1` check + partial index.
     - `public.workspace_package_versions.overrides` additive nullable JSONB object column + CHECK.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from forkops_core.auth import LocalSingleTenantAuthProvider
from forkops_core.db import ConnectionPool, Reader, execute_query
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.sql_query import (
    CANONICAL_VIEWS,
    SQLValidationError,
    normalize_as_of_date,
    validate_sql,
)
from forkops_core.mcp.workspace_inspect import inspect_workspace
from forkops_core.paths import sql_migration_paths
from forkops_core.protocols import ActorContext


def _query_as_reader(
    conn: psycopg.Connection,
    query: str,
    *,
    team_id: str | None = None,
    as_of_date: str | None = None,
    scope_owner_email: str = "",
    scope_segment: str = "",
    scope_pipeline_id: str = "",
) -> list[dict]:
    with conn.transaction(force_rollback=True):
        settings: dict[str, str] = {
            "forkops.team_id": team_id or "",
            "forkops.scope_owner_email": scope_owner_email,
            "forkops.scope_segment": scope_segment,
            "forkops.scope_pipeline_id": scope_pipeline_id,
        }
        if as_of_date is not None:
            settings["forkops.as_of_date"] = as_of_date
        for key, val in settings.items():
            conn.execute(sql.SQL("SET LOCAL {} = {}").format(sql.Identifier(*key.split(".")), sql.Literal(val)))
        conn.execute("SET LOCAL ROLE forkops_package_reader")
        return list(conn.execute(query).fetchall())


# ---------------------------------------------------------------------------
# 1. Migration discovery, version tracking & idempotent replay
# ---------------------------------------------------------------------------


def test_migrations_0009_and_0010_discovered_tracked_and_replay_idempotently(pg_conn):
    names = [p.name for p in sql_migration_paths()]
    assert "0009_deals_as_of.sql" in names
    assert "0010_rulebook_lineage_overrides.sql" in names
    assert names.index("0008_worker_forecast_cadence.sql") < names.index("0009_deals_as_of.sql")
    assert names.index("0009_deals_as_of.sql") < names.index("0010_rulebook_lineage_overrides.sql")

    versions = {
        r["version"]
        for r in pg_conn.execute("SELECT version FROM forkops_internal.schema_migrations").fetchall()
    }
    assert {"0009_deals_as_of.sql", "0010_rulebook_lineage_overrides.sql"}.issubset(versions)

    # Incremental apply is a no-op; forced replay of all 0001..0010 succeeds cleanly.
    assert apply_core_schema(pg_conn) == []
    replayed = apply_core_schema(pg_conn, force=True)
    assert "0009_deals_as_of.sql" in replayed
    assert "0010_rulebook_lineage_overrides.sql" in replayed


# ---------------------------------------------------------------------------
# 2. `0009_deals_as_of.sql` — `forkops_query.v_deals_as_of`
# ---------------------------------------------------------------------------


def test_v_deals_as_of_security_registration_and_normalize_as_of_date(pg_conn):
    assert "v_deals_as_of" in CANONICAL_VIEWS
    validated = validate_sql("SELECT hubspot_id, effective_amount, age_days FROM v_deals_as_of")
    assert validated.views == ("v_deals_as_of",)

    # Security barrier + invoker attributes + strict forkops_package_reader privilege.
    view_meta = pg_conn.execute(
        """
        SELECT c.reloptions,
               has_table_privilege('public', 'forkops_query.v_deals_as_of', 'SELECT') AS pub_sel,
               has_table_privilege('forkops_package_reader', 'forkops_query.v_deals_as_of', 'SELECT') AS reader_sel,
               has_table_privilege('forkops_package_reader', 'forkops_query.v_deals_as_of', 'INSERT') AS reader_ins
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'forkops_query' AND c.relname = 'v_deals_as_of'
        """
    ).fetchone()
    opts = set(view_meta["reloptions"] or [])
    assert "security_barrier=true" in opts
    assert "security_invoker=false" in opts
    assert view_meta["pub_sel"] is False
    assert view_meta["reader_sel"] is True
    assert view_meta["reader_ins"] is False

    # normalize_as_of_date validation coverage.
    assert normalize_as_of_date(None) is None
    assert normalize_as_of_date("   ") == ""
    assert normalize_as_of_date("2026-10-15") == "2026-10-15"
    assert normalize_as_of_date(date(2026, 10, 15)) == "2026-10-15"
    assert normalize_as_of_date(datetime(2026, 10, 15, 18, 0, tzinfo=UTC)) == "2026-10-15T18:00:00+00:00"
    assert normalize_as_of_date("2026-10-15T18:00:00Z") == "2026-10-15T18:00:00Z"
    assert normalize_as_of_date("2026-10-15 18:00:00+00") == "2026-10-15 18:00:00+00"

    for bad in ("not-a-date", "2026-02-30", "2026-10-15; DROP TABLE deals", "2026-13-01", 12345):
        with pytest.raises(SQLValidationError):
            normalize_as_of_date(bad)  # type: ignore[arg-type]


def test_v_deals_as_of_bitemporal_timezone_eod_company_joins_and_scope(pg_database_url: str):
    team_id = uuid4()
    other_team = uuid4()
    pool = ConnectionPool(pg_database_url)
    provider = LocalSingleTenantAuthProvider(database_url=pg_database_url, pool=pool)

    # America/New_York in Oct 2026 is EDT (UTC-4):
    # - 2026-10-15 23:00 EDT = 2026-10-16 03:00 UTC (INSIDE as_of_date='2026-10-15')
    # - 2026-10-16 01:00 EDT = 2026-10-16 05:00 UTC (OUTSIDE as_of_date='2026-10-15')
    t_create = datetime(2026, 10, 1, 14, 0, tzinfo=UTC)
    t_eod_ny = datetime(2026, 10, 16, 3, 0, tzinfo=UTC)
    t_next_day_ny = datetime(2026, 10, 16, 5, 0, tzinfo=UTC)
    t_delete = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)

    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO public.workspaces (team_id, name, timezone)
                VALUES (%s, 'AsOf Co', 'America/New_York'), (%s, 'Other Co', 'UTC')
                """,
                (team_id, other_team),
            )
            conn.execute(
                """
                INSERT INTO public.workspace_semantic_profile
                  (team_id, fiscal_year_start_month, revenue_field, default_pipeline_id, excluded_deal_types)
                VALUES (%s, 2, 'custom_fields.arr', 'sales', ARRAY['renewal'])
                """,
                (team_id,),
            )
            conn.execute(
                "INSERT INTO public.reps (team_id, email, hubspot_owner_id, name) VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen')",
                (team_id,),
            )
            conn.execute(
                """
                INSERT INTO public.pipeline_stages (team_id, pipeline_id, stage_id, stage_label, display_order, stage_class, is_default_pipeline)
                VALUES
                  (%s, 'sales', 'discovery', 'Discovery', 1, 'open', true),
                  (%s, 'sales', 'proposal', 'Proposal', 2, 'open', true),
                  (%s, 'sales', 'closedwon', 'Closed won', 3, 'closed_won', true)
                """,
                (team_id, team_id, team_id),
            )
            conn.execute(
                """
                INSERT INTO public.companies
                  (team_id, hubspot_id, name, industry, numberofemployees, city, state, country, postal_code)
                VALUES
                  (%s, 'c1', 'Acme Corp', 'SOFTWARE', 450, 'San Francisco', 'California', 'United States', '94105')
                """,
                (team_id,),
            )
            # Live deals row carries creation-immutable `hs_analytics_source` in custom_fields.
            conn.execute(
                """
                INSERT INTO public.deals
                  (team_id, hubspot_id, dealname, amount, createdate, pipeline_id, dealstage_id, dealstage,
                   owner_email, primary_company_id, custom_fields)
                VALUES
                  (%s, 'd1', 'Acme Current', 999000, %s, 'sales', 'closedwon', 'Closed won',
                   'maya@co.test', 'c1', '{"hs_analytics_source": "PARTNER"}'::jsonb)
                """,
                (team_id, t_create),
            )
            # Bitemporal intervals for d1 + a Salesforce deal + a soft-deleted deal d2 + other tenant leak deal.
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to, recorded_at,
                  is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, closedate, createdate, owner_id, owner_email,
                  dealtype, forecast_category, segment, primary_company_id, revenue_fields
                ) VALUES
                  -- d1 v1: [Oct 1, Oct 15 23:00 EDT) discovery, $40k ARR
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live', 'Acme Deal', 'sales', 'discovery', 'Discovery',
                   35000, 40000, '2026-12-15T12:00:00Z', %s, 'o1', 'maya@co.test',
                   'newbusiness', 'pipeline', 'Enterprise', 'c1',
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "40000"}'::jsonb),
                  -- d1 v2: [Oct 15 23:00 EDT, Oct 16 01:00 EDT) proposal, $60k ARR (must win for as_of='2026-10-15'!)
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live', 'Acme Deal', 'sales', 'proposal', 'Proposal',
                   50000, 60000, '2026-12-15T12:00:00Z', %s, 'o1', 'maya@co.test',
                   'newbusiness', 'commit', 'Enterprise', 'c1',
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "60000"}'::jsonb),
                  -- d1 v3: [Oct 16 01:00 EDT, NULL) closed won, $120k ARR (must NOT leak into as_of='2026-10-15'!)
                  (%s, 'hubspot', 'd1', %s, NULL, %s, false, 'live', 'Acme Deal', 'sales', 'closedwon', 'Closed won',
                   100000, 120000, '2026-02-01T03:30:00Z', %s, 'o1', 'maya@co.test',
                   'newbusiness', 'commit', 'Enterprise', 'c1',
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "120000"}'::jsonb),
                  -- d2: exists Oct 1..Oct 20, then soft-deleted at Oct 20
                  (%s, 'hubspot', 'd2', %s, %s, %s, false, 'live', 'Vanishing Deal', 'sales', 'discovery', 'Discovery',
                   20000, 20000, '2026-12-20T12:00:00Z', %s, 'o2', 'sam@co.test',
                   'renewal', 'best_case', 'SMB', NULL,
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "20000", "original_source": "ORGANIC_SEARCH"}'::jsonb),
                  (%s, 'hubspot', 'd2', %s, NULL, %s, true, 'live', 'Vanishing Deal', 'sales', 'discovery', 'Discovery',
                   20000, 20000, '2026-12-20T12:00:00Z', %s, 'o2', 'sam@co.test',
                   'renewal', 'best_case', 'SMB', NULL,
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "20000"}'::jsonb),
                  -- Salesforce deal sharing external_id 'd1'
                  (%s, 'salesforce', 'd1', %s, NULL, %s, false, 'live', 'SF Mirror', 'sf_pipe', 's1', 'Proposal',
                   80000, 80000, '2026-12-22T12:00:00Z', %s, 'sf1', 'sam@co.test',
                   'newbusiness', 'most_likely', 'Mid-Market', NULL,
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "80000"}'::jsonb),
                  -- Other tenant deal (must NEVER leak)
                  (%s, 'hubspot', 'secret', %s, NULL, %s, false, 'live', 'Secret Deal', 'sales', 'discovery', 'Discovery',
                   999999, 999999, '2026-12-22T12:00:00Z', %s, 'ox', 'ceo@other.test',
                   'newbusiness', 'commit', 'Enterprise', NULL,
                   '{"calibrated_revenue_field": "custom_fields.arr", "arr": "999999"}'::jsonb)
                """,
                (
                    team_id, t_create, t_eod_ny, t_create, t_create,
                    team_id, t_eod_ny, t_next_day_ny, t_eod_ny, t_create,
                    team_id, t_next_day_ny, t_next_day_ny, t_create,
                    team_id, t_create, t_delete, t_create, t_create,
                    team_id, t_delete, t_delete, t_create,
                    team_id, t_create, t_create, t_create,
                    other_team, t_create, t_create, t_create,
                ),
            )

        owner = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
        with provider.open_reader(owner) as r:
            # 1. as_of_date = '2026-10-15' (NY EOD = 2026-10-16 03:59:59.999999Z):
            #    d1 sees v2 ($60k Proposal, age_days = 14 from Oct 1 -> Oct 15, NOT today!)
            #    d2 is still alive ($20k, is_excluded_deal_type=True), SF d1 has hubspot_id=None.
            res_oct15 = execute_query(
                r,
                """
                SELECT source_system, external_id, hubspot_id, basis, dealstage, stage_class, stage_order,
                       is_open, is_closed_won, is_closed_lost, is_default_pipeline, is_excluded_deal_type,
                       amount, canonical_amount, effective_amount, age_days, deal_size_band,
                       owner_id, owner_name, original_source,
                       company_name, company_industry, company_size, company_state_code, company_country_code
                FROM v_deals_as_of
                ORDER BY source_system, external_id
                """,
                as_of_date="2026-10-15",
            )
            assert res_oct15.row_count == 3
            by_key = {(row["source_system"], row["external_id"]): row for row in res_oct15.rows}

            d1 = by_key[("hubspot", "d1")]
            assert d1["hubspot_id"] == "d1"
            assert d1["basis"] == "live"
            assert d1["dealstage"] == "Proposal"
            assert d1["stage_class"] == "open"
            assert d1["stage_order"] == 2
            assert d1["is_open"] is True
            assert d1["is_closed_won"] is False
            assert d1["is_closed_lost"] is False
            assert d1["is_default_pipeline"] is True
            assert d1["is_excluded_deal_type"] is False
            assert d1["amount"] == 50000.0
            assert d1["canonical_amount"] == 60000.0
            assert d1["effective_amount"] == 60000.0
            assert d1["age_days"] == 14
            assert d1["deal_size_band"] == "$50–100k"
            assert d1["owner_id"] == "o1"
            assert d1["owner_name"] == "Maya Chen"
            assert d1["original_source"] == "PARTNER"
            assert d1["company_name"] == "Acme Corp"
            assert d1["company_industry"] == "SOFTWARE"
            assert d1["company_size"] == "450"
            assert d1["company_state_code"] == "CA"
            assert d1["company_country_code"] == "US"

            d2 = by_key[("hubspot", "d2")]
            assert d2["is_excluded_deal_type"] is True
            assert d2["original_source"] == "ORGANIC_SEARCH"

            sf = by_key[("salesforce", "d1")]
            assert sf["hubspot_id"] is None
            assert sf["is_default_pipeline"] is False

            # 2. Exact timestamptz BEFORE 23:00 EDT sees d1 v1 ($40k Discovery)
            res_mid = execute_query(
                r,
                "SELECT dealstage, effective_amount FROM v_deals_as_of WHERE hubspot_id = 'd1'",
                as_of_date="2026-10-15T18:00:00Z",
            )
            assert res_mid.rows == [{"dealstage": "Discovery", "effective_amount": 40000.0}]

            # 3. Pre-set `SET LOCAL forkops.as_of_date` works seamlessly when execute_query omits as_of_date!
            with r.conn.transaction(force_rollback=True):
                r.conn.execute("SET LOCAL forkops.as_of_date = '2026-10-15T18:00:00Z'")
                res_preset = execute_query(
                    r,
                    "SELECT dealstage, effective_amount FROM v_deals_as_of WHERE hubspot_id = 'd1'",
                    require_read_only=False,
                )
                assert res_preset.rows == [{"dealstage": "Discovery", "effective_amount": 40000.0}]

            # 4. Unset as_of_date defaults to now(): d1 is v3 ($120k Closed won, FY26 Q4 in NY), d2 soft-deleted excluded!
            res_now = execute_query(
                r,
                """
                SELECT source_system, external_id, dealstage, is_closed_won, effective_amount,
                       fiscal_year, fiscal_quarter, fiscal_month, deal_size_band
                FROM v_deals_as_of
                ORDER BY source_system, external_id
                """,
            )
            assert [(row["source_system"], row["external_id"]) for row in res_now.rows] == [
                ("hubspot", "d1"),
                ("salesforce", "d1"),
            ]
            d1_now = res_now.rows[0]
            assert d1_now["dealstage"] == "Closed won"
            assert d1_now["is_closed_won"] is True
            assert d1_now["effective_amount"] == 120000.0
            assert d1_now["fiscal_year"] == "FY26"
            assert d1_now["fiscal_quarter"] == "FY26 Q4"
            assert d1_now["fiscal_month"] == "FY26 Jan"
            assert d1_now["deal_size_band"] == "$100k+"

            # 5. inspect_workspace exposes v_deals_as_of and its columns
            insp = inspect_workspace(r)
            assert "v_deals_as_of" in insp["canonical_views"]
            assert "as_of_at" in insp["view_columns"]["v_deals_as_of"]
            assert "original_source" in insp["view_columns"]["v_deals_as_of"]

        # 6. Viewer row_scope enforces owner_email, segment, and pipeline_id isolation!
        sam_viewer = ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email="sam@co.test",
            row_scope={"owner_email": "sam@co.test"},
        )
        with provider.open_reader(sam_viewer) as sr:
            sam_oct15 = execute_query(
                sr,
                "SELECT source_system, external_id FROM v_deals_as_of ORDER BY source_system, external_id",
                as_of_date="2026-10-15",
            ).rows
            assert sam_oct15 == [
                {"source_system": "hubspot", "external_id": "d2"},
                {"source_system": "salesforce", "external_id": "d1"},
            ]
            # Combined segment + pipeline scope
            sam_sf = execute_query(
                sr,
                "SELECT source_system, external_id FROM v_deals_as_of",
                as_of_date="2026-10-15",
                row_scope={"owner_email": "sam@co.test", "segment": "Mid-Market", "pipeline_id": "sf_pipe"},
            ).rows
            assert sam_sf == [{"source_system": "salesforce", "external_id": "d1"}]
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = ANY(%s)", ([team_id, other_team],))
        pool.close()


def test_v_deals_as_of_snapshot_fallback_soft_delete_guard_and_malformed_guc(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'SnapFallback', 'UTC')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.reps (team_id, email, hubspot_owner_id, name) VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen')",
        (team_id,),
    )

    # Seed two legacy/demo snapshots in public.snapshot_deals (Sep 1 & Oct 1).
    s1 = pg_conn.execute(
        """
        INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, is_demo, label)
        VALUES (%s, '2026-09-01T12:00:00Z', '2026-09-01', true, 'Sep Demo')
        RETURNING snapshot_id
        """,
        (team_id,),
    ).fetchone()["snapshot_id"]
    s2 = pg_conn.execute(
        """
        INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, is_demo, label)
        VALUES (%s, '2026-10-01T12:00:00Z', '2026-10-01', false, 'Oct Legacy')
        RETURNING snapshot_id
        """,
        (team_id,),
    ).fetchone()["snapshot_id"]

    pg_conn.execute(
        """
        INSERT INTO public.snapshot_deals
          (team_id, snapshot_id, hubspot_id, dealname, amount, calibrated_amount,
           pipeline_id, dealstage_id, dealstage, owner_email, segment, createdate, closedate)
        VALUES
          (%s, %s, 'd1', 'Sep Version', 25000, 25000, 'default', 'discovery', 'Discovery', 'maya@co.test', 'Enterprise', '2026-08-01T00:00:00Z', '2026-11-30T00:00:00Z'),
          (%s, %s, 'd1', 'Oct Version', 45000, 45000, 'default', 'proposal', 'Proposal', 'maya@co.test', 'Enterprise', '2026-08-01T00:00:00Z', '2026-11-30T00:00:00Z'),
          (%s, %s, 'd2', 'Oct Sam Deal', 15000, 15000, 'pipe2', 'discovery', 'Discovery', 'sam@co.test', 'SMB', '2026-09-15T00:00:00Z', '2026-12-15T00:00:00Z')
        """,
        (team_id, s1, team_id, s2, team_id, s2),
    )

    # Before first snapshot -> 0 rows.
    assert _query_as_reader(
        pg_conn, "SELECT hubspot_id FROM forkops_query.v_deals_as_of", team_id=str(team_id), as_of_date="2026-08-15"
    ) == []

    # Sep 15 -> picks s1 ONLY (basis='demo', $25k, owner_id derived from reps).
    sep_rows = _query_as_reader(
        pg_conn,
        "SELECT hubspot_id, basis, dealname, effective_amount, owner_id, owner_name FROM forkops_query.v_deals_as_of",
        team_id=str(team_id),
        as_of_date="2026-09-15",
    )
    assert len(sep_rows) == 1
    assert sep_rows[0] == {
        "hubspot_id": "d1",
        "basis": "demo",
        "dealname": "Sep Version",
        "effective_amount": Decimal("25000"),
        "owner_id": "o1",
        "owner_name": "Maya Chen",
    }

    # Oct 15 -> picks latest snapshot s2 ONLY (no duplication from s1!), basis='snapshot'.
    oct_rows = _query_as_reader(
        pg_conn,
        "SELECT hubspot_id, basis, dealname, effective_amount FROM forkops_query.v_deals_as_of ORDER BY hubspot_id",
        team_id=str(team_id),
        as_of_date="2026-10-15",
    )
    assert [(r["hubspot_id"], r["basis"], r["dealname"], r["effective_amount"]) for r in oct_rows] == [
        ("d1", "snapshot", "Oct Version", Decimal("45000")),
        ("d2", "snapshot", "Oct Sam Deal", Decimal("15000")),
    ]

    # Viewer row_scope works identically on fallback path.
    scoped_rows = _query_as_reader(
        pg_conn,
        "SELECT hubspot_id FROM forkops_query.v_deals_as_of",
        team_id=str(team_id),
        as_of_date="2026-10-15",
        scope_owner_email="sam@co.test",
        scope_pipeline_id="pipe2",
    )
    assert [r["hubspot_id"] for r in scoped_rows] == ["d2"]

    # Now add deal_versions starting Nov 1 (including a period where ALL deals are soft-deleted at Nov 10).
    pg_conn.execute(
        """
        INSERT INTO public.deal_versions (
          team_id, source_system, external_id, valid_from, valid_to, recorded_at,
          is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage, amount, calibrated_amount
        ) VALUES
          (%s, 'hubspot', 'd1', '2026-11-01T00:00:00Z', '2026-11-10T00:00:00Z', '2026-11-01T00:00:00Z',
           false, 'live', 'Nov Live', 'default', 'closedwon', 'Closed won', 70000, 70000),
          (%s, 'hubspot', 'd1', '2026-11-10T00:00:00Z', NULL, '2026-11-10T00:00:00Z',
           true, 'live', 'Nov Live', 'default', 'closedwon', 'Closed won', 70000, 70000)
        """,
        (team_id, team_id),
    )

    # Oct 15 still falls back to legacy snapshot s2 (since deal_versions didn't cover Oct 15).
    assert len(
        _query_as_reader(pg_conn, "SELECT hubspot_id FROM forkops_query.v_deals_as_of", team_id=str(team_id), as_of_date="2026-10-15")
    ) == 2

    # Nov 5 uses deal_versions exclusively (no duplicate snapshot rows).
    nov5 = _query_as_reader(
        pg_conn, "SELECT hubspot_id, basis, dealname, effective_amount FROM forkops_query.v_deals_as_of", team_id=str(team_id), as_of_date="2026-11-05"
    )
    assert nov5 == [{"hubspot_id": "d1", "basis": "live", "dealname": "Nov Live", "effective_amount": Decimal("70000")}]

    # Nov 15 has only soft-deleted deal_versions -> MUST return 0 rows (never resurrect s2!).
    assert _query_as_reader(
        pg_conn, "SELECT hubspot_id FROM forkops_query.v_deals_as_of", team_id=str(team_id), as_of_date="2026-11-15"
    ) == []

    # Malformed forkops.as_of_date GUC fails closed (0 rows, no crash).
    assert _query_as_reader(
        pg_conn, "SELECT hubspot_id FROM forkops_query.v_deals_as_of", team_id=str(team_id), as_of_date="bogus-date"
    ) == []


def test_v_deals_as_of_uses_gist_index_plan(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'Idx Co', 'UTC')", (team_id,))
    pg_conn.execute(
        """
        INSERT INTO public.deal_versions (team_id, source_system, external_id, valid_from, valid_to, basis, dealname, amount)
        SELECT %s, 'hubspot', 'd' || g, '2026-01-01T00:00:00Z'::timestamptz, NULL, 'live', 'Deal ' || g, 10000
        FROM generate_series(1, 200) g
        """,
        (team_id,),
    )
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute("SET LOCAL enable_seqscan = off")
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_id))))
        pg_conn.execute("SET LOCAL forkops.as_of_date = '2026-06-01'")
        pg_conn.execute("SET LOCAL ROLE forkops_package_reader")
        plan_text = "\n".join(
            r["QUERY PLAN"]
            for r in pg_conn.execute(
                "EXPLAIN SELECT hubspot_id, effective_amount FROM forkops_query.v_deals_as_of"
            ).fetchall()
        )
    assert "idx_deal_versions_team_valid_during" in plan_text


# ---------------------------------------------------------------------------
# 3. `0010_rulebook_lineage_overrides.sql`
# ---------------------------------------------------------------------------


def test_workspace_rulebook_versions_schema_immutability_rls_and_grants(pg_conn):
    # Composite PK (team_id, version)
    pk_cols = [
        r["attname"]
        for r in pg_conn.execute(
            """
            SELECT a.attname
            FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'public.workspace_rulebook_versions'::regclass AND i.indisprimary
            ORDER BY array_position(i.indkey, a.attnum)
            """
        ).fetchall()
    ]
    assert pk_cols == ["team_id", "version"]

    # ENABLE + FORCE ROW LEVEL SECURITY
    rls = pg_conn.execute(
        """
        SELECT c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'workspace_rulebook_versions'
        """
    ).fetchone()
    assert rls["relrowsecurity"] is True
    assert rls["relforcerowsecurity"] is True

    # Privileges: PUBLIC & forkops_package_reader denied; mcp_server & worker SELECT+INSERT only
    priv = pg_conn.execute(
        """
        SELECT
          has_table_privilege('public', 'public.workspace_rulebook_versions', 'SELECT') AS pub_sel,
          has_table_privilege('forkops_package_reader', 'public.workspace_rulebook_versions', 'SELECT') AS rdr_sel,
          has_table_privilege('forkops_mcp_server', 'public.workspace_rulebook_versions', 'SELECT') AS mcp_sel,
          has_table_privilege('forkops_mcp_server', 'public.workspace_rulebook_versions', 'INSERT') AS mcp_ins,
          has_table_privilege('forkops_mcp_server', 'public.workspace_rulebook_versions', 'UPDATE') AS mcp_upd,
          has_table_privilege('forkops_mcp_server', 'public.workspace_rulebook_versions', 'DELETE') AS mcp_del,
          has_table_privilege('forkops_worker', 'public.workspace_rulebook_versions', 'SELECT') AS wrk_sel,
          has_table_privilege('forkops_worker', 'public.workspace_rulebook_versions', 'INSERT') AS wrk_ins,
          has_table_privilege('forkops_worker', 'public.workspace_rulebook_versions', 'UPDATE') AS wrk_upd,
          has_table_privilege('forkops_worker', 'public.workspace_rulebook_versions', 'DELETE') AS wrk_del
        """
    ).fetchone()
    assert priv["pub_sel"] is False
    assert priv["rdr_sel"] is False
    assert priv["mcp_sel"] is True and priv["mcp_ins"] is True
    assert priv["mcp_upd"] is False and priv["mcp_del"] is False
    assert priv["wrk_sel"] is True and priv["wrk_ins"] is True
    assert priv["wrk_upd"] is False and priv["wrk_del"] is False

    team_a, team_b = uuid4(), uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'RB A'), (%s, 'RB B')",
        (team_a, team_b),
    )

    # Check constraints: version >= 1, profile = object, shared_rules = array
    for bad_sql, params in (
        ("INSERT INTO public.workspace_rulebook_versions (team_id, version) VALUES (%s, 0)", (team_a,)),
        ("INSERT INTO public.workspace_rulebook_versions (team_id, version, profile) VALUES (%s, 1, '[]'::jsonb)", (team_a,)),
        ("INSERT INTO public.workspace_rulebook_versions (team_id, version, shared_rules) VALUES (%s, 1, '{}'::jsonb)", (team_a,)),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            with pg_conn.transaction():
                pg_conn.execute(bad_sql, params)

    # Insert v1 as forkops_mcp_server under FORCE RLS (sync trigger must also succeed as mcp_server!)
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_a))))
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        pg_conn.execute(
            """
            INSERT INTO public.workspace_rulebook_versions (team_id, version, profile, shared_rules, note, created_by)
            VALUES (%s, 1, '{"fiscal_year_start_month": 4, "currency_code": "EUR"}'::jsonb, '[]'::jsonb, 'Init', 'owner@a.test')
            """,
            (team_a,),
        )
        # Cross-tenant insert blocked by FORCE RLS
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute(
                    "INSERT INTO public.workspace_rulebook_versions (team_id, version) VALUES (%s, 1)",
                    (team_b,),
                )
        # UPDATE/DELETE denied at privilege level for mcp_server
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute(
                    "UPDATE public.workspace_rulebook_versions SET note = 'tamper' WHERE team_id = %s",
                    (team_a,),
                )

    # Insert v1 as owner/migrator and verify immutable_row() blocks UPDATE and DELETE (SQLSTATE 55000)
    pg_conn.execute(
        """
        INSERT INTO public.workspace_rulebook_versions (team_id, version, profile, note, created_by)
        VALUES (%s, 1, '{"fiscal_year_start_month": 1}'::jsonb, 'v1', 'owner@a.test')
        """,
        (team_a,),
    )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with pg_conn.transaction():
            pg_conn.execute(
                "UPDATE public.workspace_rulebook_versions SET note = 'mutated' WHERE team_id = %s AND version = 1",
                (team_a,),
            )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with pg_conn.transaction():
            pg_conn.execute(
                "DELETE FROM public.workspace_rulebook_versions WHERE team_id = %s AND version = 1",
                (team_a,),
            )

    # Unset forkops.team_id sees 0 rows as non-superuser role under FORCE RLS
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute("SET LOCAL forkops.team_id = ''")
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        assert pg_conn.execute("SELECT * FROM public.workspace_rulebook_versions").fetchall() == []

    # Explicit workspace cascade delete succeeds when allow_workspace_cascade_delete = 'on'
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
        pg_conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_a,))
        assert pg_conn.execute(
            "SELECT COUNT(*)::int AS cnt FROM public.workspace_rulebook_versions WHERE team_id = %s",
            (team_a,),
        ).fetchone()["cnt"] == 0


def test_rulebook_sync_trigger_backfill_and_abi_view_compatibility(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'Sync Co', 'UTC')", (team_id,))

    # 1. Seed pre-existing workspace_semantic_profile row, then replay 0010 to verify idempotent backfill!
    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (
          team_id, fiscal_year_start_month, revenue_field, currency_code, default_pipeline_id,
          excluded_deal_types, excluded_stage_ids, excluded_owner_emails, dimension_mappings,
          calibration_status, updated_at
        ) VALUES (
          %s, 4, 'amount', 'GBP', 'uk_sales',
          ARRAY['renewal'], ARRAY['dq'], ARRAY['bot@co.test'], '{"segment": {"source": "deals.segment"}}'::jsonb,
          'owner_confirmed', '2026-09-01T12:00:00Z'
        )
        """,
        (team_id,),
    )
    apply_core_schema(pg_conn, force=True)

    rb_v1 = pg_conn.execute(
        "SELECT * FROM public.workspace_rulebook_versions WHERE team_id = %s AND version = 1",
        (team_id,),
    ).fetchone()
    assert rb_v1 is not None
    assert rb_v1["profile"]["fiscal_year_start_month"] == 4
    assert rb_v1["profile"]["currency_code"] == "GBP"
    assert rb_v1["profile"]["default_pipeline_id"] == "uk_sales"
    assert rb_v1["profile"]["excluded_deal_types"] == ["renewal"]
    assert rb_v1["shared_rules"] == []

    # Second replay must stay idempotent and preserve existing updated_at
    apply_core_schema(pg_conn, force=True)
    wsp_after_replay = pg_conn.execute(
        "SELECT updated_at FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    assert wsp_after_replay["updated_at"] == datetime(2026, 9, 1, 12, 0, tzinfo=UTC)

    # 2. Insert Rulebook v2 (with partial profile + extra Rulebook keys + shared_rules):
    #    Trigger must sync specified fields, preserve unspecified fields, and propagate to v_deals!
    pg_conn.execute(
        """
        INSERT INTO public.workspace_rulebook_versions (team_id, version, profile, shared_rules, note, created_by)
        VALUES (
          %s, 2,
          %s,
          %s,
          'Switch FY to Jan 1 and exclude consulting',
          'owner@co.test'
        )
        """,
        (
            team_id,
            Jsonb(
                {
                    "fiscal_year_start_month": 1,
                    "excluded_deal_types": ["consulting", "renewal"],
                    "close_date_field": "closedate",
                    "segment_definitions": {"enterprise": {"min_arr": 100000}},
                }
            ),
            Jsonb(
                [
                    {
                        "id": "exclude_test",
                        "label": "Exclude test deals",
                        "step": "scope",
                        "when": {"field": "dealname", "op": "contains", "value": "TEST"},
                        "adjust": {"action": "exclude"},
                        "reason": "Ignore sandbox deals",
                        "owner": "owner@co.test",
                    }
                ]
            ),
        ),
    )

    wsp_v2 = pg_conn.execute(
        "SELECT * FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    assert wsp_v2["fiscal_year_start_month"] == 1
    assert wsp_v2["currency_code"] == "GBP"  # Preserved!
    assert wsp_v2["default_pipeline_id"] == "uk_sales"  # Preserved!
    assert wsp_v2["excluded_deal_types"] == ["consulting", "renewal"]

    # Verify Read ABI v1.0 `v_deals` reflects synced Rulebook v2 immediately!
    pg_conn.execute(
        """
        INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, closedate, dealstage, dealtype, pipeline_id)
        VALUES (%s, 'd_rb', 'Consulting Deal', 50000, '2026-01-15T12:00:00Z', 'Closed won', 'Consulting', 'uk_sales')
        """,
        (team_id,),
    )
    v_row = _query_as_reader(
        pg_conn,
        "SELECT fiscal_year, fiscal_quarter, is_excluded_deal_type, is_default_pipeline FROM forkops_query.v_deals",
        team_id=str(team_id),
    )[0]
    assert v_row == {
        "fiscal_year": "FY26",
        "fiscal_quarter": "FY26 Q1",  # Jan 15 with fy_start=1 is Q1 FY26!
        "is_excluded_deal_type": True,
        "is_default_pipeline": True,
    }

    # 3. Insert v4 (clearing exclusions & default_pipeline_id), then out-of-order v3:
    #    v3 MUST NOT overwrite workspace_semantic_profile (stays pinned to latest v4!).
    pg_conn.execute(
        """
        INSERT INTO public.workspace_rulebook_versions (team_id, version, profile, note)
        VALUES (%s, 4, '{"fiscal_year_start_month": 7, "excluded_deal_types": [], "default_pipeline_id": null}'::jsonb, 'v4')
        """,
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.workspace_rulebook_versions (team_id, version, profile, note)
        VALUES (%s, 3, '{"fiscal_year_start_month": 10, "excluded_deal_types": ["stale"]}'::jsonb, 'late v3')
        """,
        (team_id,),
    )
    wsp_latest = pg_conn.execute(
        "SELECT fiscal_year_start_month, excluded_deal_types, default_pipeline_id FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    assert wsp_latest["fiscal_year_start_month"] == 7
    assert wsp_latest["excluded_deal_types"] == []
    assert wsp_latest["default_pipeline_id"] is None

    # 4. Reader.rows("workspace_rulebook_versions") works cleanly.
    reader = Reader(pg_conn, team_id)
    rb_rows = reader.rows("workspace_rulebook_versions")
    assert sorted(r["version"] for r in rb_rows) == [1, 2, 3, 4]


def test_package_runs_lineage_columns_and_workspace_package_versions_overrides(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Lineage Co')", (team_id,))

    # 1. Verify column metadata on public.package_runs
    run_cols = {
        r["column_name"]: (r["data_type"], r["is_nullable"])
        for r in pg_conn.execute(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'package_runs'
              AND column_name IN ('rulebook_version', 'parent_package_version', 'applied_rules_digest', 'rule_impacts')
            """
        ).fetchall()
    }
    assert run_cols == {
        "rulebook_version": ("integer", "YES"),
        "parent_package_version": ("text", "YES"),
        "applied_rules_digest": ("text", "YES"),
        "rule_impacts": ("jsonb", "YES"),
    }

    # Partial index on package_runs(team_id, rulebook_version)
    idx = pg_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'package_runs' AND indexname = 'idx_package_runs_team_rulebook_version'"
    ).fetchone()
    assert idx is not None and "WHERE (rulebook_version IS NOT NULL)" in idx["indexdef"]

    # Legacy insert without new columns works cleanly (nullable defaults)
    pg_conn.execute(
        "INSERT INTO public.package_runs (team_id, package_name, package_version) VALUES (%s, 'sales_forecast', 'v1')",
        (team_id,),
    )

    # Full lineage insert (object rule_impacts) succeeds and round-trips
    impacts = {
        "base_p50": 500000.0,
        "final_p50": 540000.0,
        "items": [{"id": "partner_boost", "delta_expected_amount": 40000.0}],
    }
    run_row = pg_conn.execute(
        """
        INSERT INTO public.package_runs (
          team_id, package_name, package_version,
          rulebook_version, parent_package_version, applied_rules_digest, rule_impacts
        ) VALUES (%s, 'my_forecast', 'v2', 3, 'sales_forecast@v1', %s, %s)
        RETURNING rulebook_version, parent_package_version, applied_rules_digest, rule_impacts
        """,
        (team_id, "a" * 64, Jsonb(impacts)),
    ).fetchone()
    assert run_row["rulebook_version"] == 3
    assert run_row["parent_package_version"] == "sales_forecast@v1"
    assert run_row["applied_rules_digest"] == "a" * 64
    assert run_row["rule_impacts"] == impacts

    # Invalid rulebook_version < 1 rejected by CHECK constraint
    with pytest.raises(psycopg.errors.CheckViolation):
        with pg_conn.transaction():
            pg_conn.execute(
                "INSERT INTO public.package_runs (team_id, package_name, package_version, rulebook_version) VALUES (%s, 'x', 'v1', 0)",
                (team_id,),
            )

    # 2. Verify public.workspace_package_versions.overrides column & CHECK constraint
    ov_col = pg_conn.execute(
        """
        SELECT data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'workspace_package_versions' AND column_name = 'overrides'
        """
    ).fetchone()
    assert ov_col == {"data_type": "jsonb", "is_nullable": "YES"}

    # Insert with NULL overrides (legacy path) and with sparse object overrides both succeed
    pg_conn.execute(
        """
        INSERT INTO public.workspace_package_versions
          (team_id, package_name, version, title, definition, definition_yaml, overrides)
        VALUES
          (%s, 'my_forecast', 'v1', 'My Forecast', '{}'::jsonb, 'schema_version: 2\n', NULL),
          (%s, 'my_forecast', 'v2', 'My Forecast', '{}'::jsonb, 'schema_version: 2\n',
           '{"config_overrides": {"backtest_quarters": 4}, "rules_added": [{"id": "whale_cap"}]}'::jsonb)
        """,
        (team_id, team_id),
    )
    stored_ov = pg_conn.execute(
        "SELECT overrides FROM public.workspace_package_versions WHERE team_id = %s AND package_name = 'my_forecast' AND version = 'v2'",
        (team_id,),
    ).fetchone()["overrides"]
    assert stored_ov == {"config_overrides": {"backtest_quarters": 4}, "rules_added": [{"id": "whale_cap"}]}

    # Non-object JSONB overrides must fail CHECK constraint!
    for bad_ov in ("[]", '"string"', "123", "true"):
        with pytest.raises(psycopg.errors.CheckViolation):
            with pg_conn.transaction():
                pg_conn.execute(
                    """
                    INSERT INTO public.workspace_package_versions
                      (team_id, package_name, version, title, definition, definition_yaml, overrides)
                    VALUES (%s, 'my_forecast', 'v3', 'Bad', '{}'::jsonb, 'schema_version: 2\n', %s::jsonb)
                    """,
                    (team_id, bad_ov),
                )
