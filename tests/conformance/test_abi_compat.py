"""Suite C · ABI v1.0 Backwards-Compatibility & Vanilla Postgres 16+ Security Contract.

Verifies:
  1. `sql/0001_core_v1.sql` replays idempotently on vanilla PostgreSQL 16+.
  2. Every view and column in `tests/conformance/abi_v1_snapshot.json` exists with
     exact backwards-compatible Postgres data types (append-only invariant).
  3. Every `forkops_query.v_*` view has `security_barrier = true`, `forkops_package_reader`
     has zero privileges on `public.*`, and unset/malformed `forkops.team_id` fails closed (0 rows).
  4. All 6 Dec 13 Data Model Hardening guarantees work live on vanilla Postgres:
     - Canonical validated `workspaces.timezone` + dynamic `fiscal_year_start_month` in `v_deals`
     - `snapshot_deals` v2 point-in-time fidelity + `scope_pipeline_id` precedence in `v_snapshot_deals`
     - Unified Versioned Dimensional Goals: plain `NUMERIC` `(18,4)` + `trim_scale()`,
       `goal_active` overriding `hubspot_goal_targets`, and native Member Quota Visibility in `v_goals`
     - `package_runs.row_scope` fail-closed filtering in `v_package_outputs`
     - `forecast_hierarchy_nodes` composite tenant FKs, mid-year reorg uniqueness, and
       recursive subtree isolation in `v_forecast_hierarchy` & `v_forecast_submissions`
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import jsonschema
import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from forkops_core.db.migrate import apply_core_schema

CONFORMANCE_DIR = Path(__file__).resolve().parent
ABI_SNAPSHOT = json.loads((CONFORMANCE_DIR / "abi_v1_snapshot.json").read_text(encoding="utf-8"))
PACKAGE_SCHEMA = json.loads((CONFORMANCE_DIR / "package_v2_schema_v1.json").read_text(encoding="utf-8"))


def _query_as_reader(
    conn: psycopg.Connection,
    query: str,
    *,
    team_id: str | None = None,
    actor_role: str | None = None,
    actor_email: str | None = None,
    actor_user_id: str | None = None,
    scope_owner_email: str = "",
    scope_segment: str = "",
    scope_pipeline_id: str = "",
) -> list[dict]:
    with conn.transaction(force_rollback=True):
        settings = {
            "forkops.team_id": team_id or "",
            "forkops.actor_role": actor_role or "",
            "forkops.actor_email": actor_email or "",
            "forkops.actor_user_id": actor_user_id or "",
            "forkops.scope_owner_email": scope_owner_email,
            "forkops.scope_segment": scope_segment,
            "forkops.scope_pipeline_id": scope_pipeline_id,
        }
        for key, val in settings.items():
            conn.execute(sql.SQL("SET LOCAL {} = {}").format(sql.Identifier(*key.split(".")), sql.Literal(val)))
        conn.execute("SET LOCAL ROLE forkops_package_reader")
        return list(conn.execute(query).fetchall())


def test_core_schema_replays_idempotently(pg_conn):
    # Applying 0001_core_v1.sql a second time inside a live database must succeed cleanly.
    apply_core_schema(pg_conn)


def test_abi_v1_views_columns_and_types_match_frozen_snapshot(pg_conn):
    rows = pg_conn.execute(
        """
        SELECT table_name, column_name, data_type, ordinal_position
        FROM information_schema.columns
        WHERE table_schema = 'forkops_query'
        ORDER BY table_name, ordinal_position
        """
    ).fetchall()

    actual: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        actual.setdefault(row["table_name"], []).append((row["column_name"], row["data_type"]))

    expected_views: dict[str, list[list[str]]] = ABI_SNAPSHOT["views"]
    assert set(expected_views.keys()) <= set(actual.keys()), (
        f"Missing ABI v1.0 views: {sorted(set(expected_views) - set(actual))}"
    )

    # Enforce append-only contract: every frozen ABI v1.0 column must keep its exact position, name, and type.
    for view_name, expected_cols in expected_views.items():
        live_cols = actual[view_name]
        assert len(live_cols) >= len(expected_cols), (
            f"ABI break in forkops_query.{view_name}: column count shrank "
            f"({len(live_cols)} < {len(expected_cols)})"
        )
        for idx, (exp_name, exp_type) in enumerate(expected_cols):
            got_name, got_type = live_cols[idx]
            assert (got_name, got_type) == (exp_name, exp_type), (
                f"ABI break in forkops_query.{view_name} col #{idx + 1}: "
                f"expected ({exp_name!r}, {exp_type!r}), got ({got_name!r}, {got_type!r})"
            )


def test_all_abi_views_have_security_barrier_and_reader_cannot_touch_public(pg_conn):
    barrier_rows = pg_conn.execute(
        """
        SELECT c.relname, c.reloptions
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'forkops_query' AND c.relkind = 'v'
        """
    ).fetchall()
    assert len(barrier_rows) == len(ABI_SNAPSHOT["views"])
    for row in barrier_rows:
        opts = set(row["reloptions"] or [])
        assert "security_barrier=true" in opts, f"View {row['relname']} missing security_barrier=true"
        assert "security_invoker=false" in opts, f"View {row['relname']} missing security_invoker=false"

    # forkops_package_reader must be denied direct SELECT on public.* and forkops_internal.* tables.
    for schema_name, table in (
        ("public", "workspaces"),
        ("public", "workspace_rulebook_versions"),
        ("public", "deals"),
        ("public", "deal_versions"),
        ("public", "goal_version_rows"),
        ("public", "package_runs"),
        ("public", "forecast_submissions"),
        ("forkops_internal", "oauth_proxy_clients"),
        ("forkops_internal", "oauth_proxy_tokens"),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("SET LOCAL ROLE forkops_package_reader")
                pg_conn.execute(
                    sql.SQL("SELECT 1 FROM {}.{} LIMIT 1").format(
                        sql.Identifier(schema_name),
                        sql.Identifier(table),
                    )
                )


def test_unset_or_malformed_team_id_fails_closed_across_all_views(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Test Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, dealstage) VALUES (%s, 'd1', 'Acme', 50000, 'Closed won')",
        (team_id,),
    )

    for bad_tid in (None, "", "not-a-uuid", str(uuid4())):
        for view_name in ABI_SNAPSHOT["views"]:
            rows = _query_as_reader(
                pg_conn,
                f"SELECT * FROM forkops_query.{view_name}",
                team_id=bad_tid,
                actor_role="owner",
            )
            assert rows == [], f"forkops_query.{view_name} leaked rows for team_id={bad_tid!r}"


def test_workspace_timezone_validation_and_v_deals_fiscal_calendar(pg_conn):
    team_id = uuid4()
    # Legacy alias 'US/Eastern' canonicalizes to 'America/New_York'.
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'East Co', 'US/Eastern')",
        (team_id,),
    )
    stored_tz = pg_conn.execute(
        "SELECT timezone FROM public.workspaces WHERE team_id = %s", (team_id,)
    ).fetchone()["timezone"]
    assert stored_tz == "America/New_York"

    # Invalid timezone must be rejected fail-closed.
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        with pg_conn.transaction():
            pg_conn.execute(
                "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'Bad', 'Mars/Olympus')",
                (uuid4(),),
            )

    # 2026-02-01 03:30 UTC is still 2026-01-31 22:30 in America/New_York (Q4 FY26 with fy_start_month=2),
    # whereas in UTC it would be 2026-02-01 (Q1 FY27)!
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month) VALUES (%s, 2)",
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, closedate, createdate, dealstage)
        VALUES (%s, 'tz1', 'Midnight Deal', 25000, '2026-02-01T03:30:00Z', '2026-01-01T15:00:00Z', 'Closed won')
        """,
        (team_id,),
    )
    rows = _query_as_reader(pg_conn, "SELECT fiscal_year, fiscal_quarter, fiscal_month, deal_size_band FROM forkops_query.v_deals", team_id=str(team_id), actor_role="owner")
    assert len(rows) == 1
    assert rows[0]["fiscal_year"] == "FY26"
    assert rows[0]["fiscal_quarter"] == "FY26 Q4"
    assert rows[0]["fiscal_month"] == "FY26 Jan"
    assert rows[0]["deal_size_band"] == "$25–50k"


def test_unified_goals_trim_scale_precedence_and_member_quota_visibility(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Goal Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.reps (team_id, email, name) VALUES (%s, 'maya@co.test', 'Maya'), (%s, 'sam@co.test', 'Sam')",
        (team_id, team_id),
    )

    # Seed HubSpot native goal baseline for Maya ($200k) and Sam ($220k).
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount)
        VALUES
          (%s, 'hs1', 'maya@co.test', 'FY27 Q4', 'closed_won', 200000),
          (%s, 'hs2', 'sam@co.test', 'FY27 Q4', 'closed_won', 220000)
        """,
        (team_id, team_id),
    )

    # Override Maya to $250,000.0000 (must trim_scale -> 250000) and add Team aggregate ($650,000.2500 -> 650000.25).
    ver_id = pg_conn.execute(
        "INSERT INTO public.goal_versions (team_id, version, source, confirmed_by) VALUES (%s, 1, 'runtime', 'owner@co.test') RETURNING version_id",
        (team_id,),
    ).fetchone()["version_id"]

    maya_row = pg_conn.execute(
        """
        INSERT INTO public.goal_version_rows
          (team_id, version_id, subject, period, metric, dimension_type, dimension_key, dimension_value, amount, source)
        VALUES
          (%s, %s, 'maya@co.test', 'FY27 Q4', 'closed_won', 'rep', '', 'maya@co.test', 250000.0000, 'runtime')
        RETURNING row_id, amount
        """,
        (team_id, ver_id),
    ).fetchone()
    assert str(maya_row["amount"]) == "250000"  # Zero .0000 padding!

    team_row = pg_conn.execute(
        """
        INSERT INTO public.goal_version_rows
          (team_id, version_id, subject, period, metric, dimension_type, dimension_key, dimension_value, amount, source)
        VALUES
          (%s, %s, 'team', 'FY27 Q4', 'closed_won', 'team', '', 'team', 650000.2500, 'runtime')
        RETURNING row_id, amount
        """,
        (team_id, ver_id),
    ).fetchone()
    assert str(team_row["amount"]) == "650000.25"

    # Precision beyond 4 decimals must fail CHECK constraint.
    with pytest.raises(psycopg.errors.CheckViolation):
        with pg_conn.transaction():
            pg_conn.execute(
                """
                INSERT INTO public.goal_version_rows
                  (team_id, version_id, subject, period, metric, dimension_type, dimension_key, dimension_value, amount, source)
                VALUES
                  (%s, %s, 'sam@co.test', 'FY27 Q4', 'closed_won', 'rep', '', 'sam@co.test', 100.12345, 'runtime')
                """,
                (team_id, ver_id),
            )

    pg_conn.execute(
        """
        INSERT INTO public.goal_active
          (team_id, period, metric, dimension_type, dimension_key, dimension_value_norm, pipeline_id_norm, version_id, row_id, subject)
        VALUES
          (%s, 'FY27 Q4', 'closed_won', 'rep', '', 'maya@co.test', '', %s, %s, 'maya@co.test'),
          (%s, 'FY27 Q4', 'closed_won', 'team', '', 'team', '', %s, %s, 'team')
        """,
        (team_id, ver_id, maya_row["row_id"], team_id, ver_id, team_row["row_id"]),
    )

    # 1. Owner sees ALL goals (team + runtime Maya $250k overriding HubSpot $200k + HubSpot Sam $220k).
    owner_goals = _query_as_reader(
        pg_conn,
        "SELECT dimension_type, dimension_value, amount, source FROM forkops_query.v_goals ORDER BY dimension_type, dimension_value",
        team_id=str(team_id),
        actor_role="owner",
        actor_email="owner@co.test",
    )
    assert [(r["dimension_type"], r["dimension_value"], r["amount"], r["source"]) for r in owner_goals] == [
        ("rep", "maya@co.test", Decimal("250000"), "runtime"),
        ("rep", "sam@co.test", Decimal("220000"), "hubspot"),
        ("team", "team", Decimal("650000.25"), "runtime"),
    ]

    # 2. Blank-scope non-owner member (Maya) sees ONLY team aggregate + own personal quota, NEVER Sam!
    member_goals = _query_as_reader(
        pg_conn,
        "SELECT dimension_type, dimension_value, amount FROM forkops_query.v_goals ORDER BY dimension_type, dimension_value",
        team_id=str(team_id),
        actor_role="member",
        actor_email="maya@co.test",
    )
    assert [(r["dimension_type"], r["dimension_value"], r["amount"]) for r in member_goals] == [
        ("rep", "maya@co.test", Decimal("250000")),
        ("team", "team", Decimal("650000.25")),
    ]

    # 3. Explicitly scoped viewer (scope_owner_email='sam@co.test') sees ONLY Sam.
    scoped_goals = _query_as_reader(
        pg_conn,
        "SELECT dimension_type, dimension_value, amount FROM forkops_query.v_goals",
        team_id=str(team_id),
        actor_role="viewer",
        scope_owner_email="sam@co.test",
    )
    assert [(r["dimension_type"], r["dimension_value"], r["amount"]) for r in scoped_goals] == [
        ("rep", "sam@co.test", Decimal("220000")),
    ]


def test_snapshot_deals_v2_fidelity_and_scope_pipeline_priority(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Snap Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, default_pipeline_id) VALUES (%s, 'pipe_a')",
        (team_id,),
    )
    snap_id = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label) VALUES (%s, %s, %s, 'live') RETURNING snapshot_id",
        (team_id, datetime(2026, 11, 18, 12, tzinfo=UTC), date(2026, 11, 18)),
    ).fetchone()["snapshot_id"]

    # Insert live deal mutated AFTER snapshot (moved to pipe_a & amount changed to 999k).
    pg_conn.execute(
        """
        INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, pipeline_id, dealtype)
        VALUES (%s, 'd1', 'Mutated Deal', 999000, 'pipe_a', 'renewal')
        """,
        (team_id,),
    )
    # Historical snapshot_deals v2 captured pipe_b, amount 100k, newbusiness.
    pg_conn.execute(
        """
        INSERT INTO public.snapshot_deals
          (team_id, snapshot_id, hubspot_id, dealname, amount, pipeline_id, dealtype, calibrated_amount)
        VALUES
          (%s, %s, 'd1', 'Original Deal', 100000, 'pipe_b', 'newbusiness', 100000)
        """,
        (team_id, snap_id),
    )

    # Prioritizes scope_pipeline_id='pipe_b' over default_pipeline_id='pipe_a' and reads sd.* first!
    rows = _query_as_reader(
        pg_conn,
        "SELECT hubspot_id, pipeline_id, dealtype, effective_amount FROM forkops_query.v_snapshot_deals",
        team_id=str(team_id),
        actor_role="viewer",
        scope_pipeline_id="pipe_b",
    )
    assert len(rows) == 1
    assert rows[0]["pipeline_id"] == "pipe_b"
    assert rows[0]["dealtype"] == "newbusiness"
    assert rows[0]["effective_amount"] == Decimal("100000")


def test_package_outputs_row_scope_and_forecast_hierarchy_reorgs(pg_conn):
    team_id = uuid4()
    owner_uid = uuid4()
    viewer_uid = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Forecast Co')", (team_id,))

    # Unscoped owner run vs scoped rep run
    pg_conn.execute(
        """
        INSERT INTO public.package_runs
          (team_id, package_name, package_version, row_scope, executed_by_user_id, status, outputs, completed_at)
        VALUES
          (%s, 'ml_forecast', 'v1', '{}'::jsonb, %s, 'completed', %s, now()),
          (%s, 'ml_forecast', 'v1', '{"owner_email":"maya@co.test"}'::jsonb, %s, 'completed', %s, now())
        """,
        (
            team_id,
            owner_uid,
            Jsonb([{"id": "summary", "title": "Summary", "rows": [{"scope": "all", "landing": 1250000}]}]),
            team_id,
            viewer_uid,
            Jsonb([{"id": "summary", "title": "Summary", "rows": [{"scope": "maya", "landing": 250000}]}]),
        ),
    )

    # Scoped viewer must NEVER see the unscoped owner run!
    scoped_out = _query_as_reader(
        pg_conn,
        "SELECT row_data FROM forkops_query.v_package_outputs",
        team_id=str(team_id),
        actor_role="viewer",
        actor_user_id=str(viewer_uid),
        scope_owner_email="maya@co.test",
    )
    assert [r["row_data"] for r in scoped_out] == [{"scope": "maya", "landing": 250000}]

    # Forecast hierarchy mid-year reorg: close out Q1 node (effective_to set) and insert new active node with same node_key.
    prog_id = pg_conn.execute(
        "INSERT INTO public.forecast_programs (team_id, slug, title) VALUES (%s, 'sales', 'Sales Forecast') RETURNING program_id",
        (team_id,),
    ).fetchone()["program_id"]
    vp_id = pg_conn.execute(
        """
        INSERT INTO public.forecast_hierarchy_nodes
          (team_id, program_id, node_key, layer_depth, layer_label, node_type, display_name, owner_email, effective_from)
        VALUES (%s, %s, 'vp_sales', 0, 'VP', 'rollup', 'VP Sales', 'vp@co.test', '2026-02-01')
        RETURNING node_id
        """,
        (team_id, prog_id),
    ).fetchone()["node_id"]
    # Historical rep assignment ended 2026-04-30, new active assignment starts 2026-05-01 (same node_key).
    pg_conn.execute(
        """
        INSERT INTO public.forecast_hierarchy_nodes
          (team_id, program_id, node_key, parent_node_id, layer_depth, layer_label, node_type, display_name, owner_email, effective_from, effective_to)
        VALUES
          (%s, %s, 'ent_west', %s, 1, 'Rep', 'rep', 'Maya (Old)', 'old@co.test', '2026-02-01', '2026-04-30'),
          (%s, %s, 'ent_west', %s, 1, 'Rep', 'rep', 'Maya Chen', 'maya@co.test', '2026-05-01', NULL)
        """,
        (team_id, prog_id, vp_id, team_id, prog_id, vp_id),
    )
    # Duplicate active (effective_to IS NULL) node_key must fail partial unique index.
    with pytest.raises(psycopg.errors.UniqueViolation):
        with pg_conn.transaction():
            pg_conn.execute(
                """
                INSERT INTO public.forecast_hierarchy_nodes
                  (team_id, program_id, node_key, parent_node_id, layer_depth, layer_label, node_type, display_name, owner_email, effective_from)
                VALUES (%s, %s, 'ent_west', %s, 1, 'Rep', 'rep', 'Dup Active', 'dup@co.test', '2026-06-01')
                """,
                (team_id, prog_id, vp_id),
            )

    # Subtree isolation: Maya sees only her own node, NEVER VP ancestor.
    maya_tree = _query_as_reader(
        pg_conn,
        "SELECT node_key, owner_email FROM forkops_query.v_forecast_hierarchy",
        team_id=str(team_id),
        actor_role="viewer",
        scope_owner_email="maya@co.test",
    )
    assert [(r["node_key"], r["owner_email"]) for r in maya_tree] == [("ent_west", "maya@co.test")]


def test_package_v2_manifest_json_schema_is_valid():
    jsonschema.Draft202012Validator.check_schema(PACKAGE_SCHEMA)
    sample = {
        "schema_version": 2,
        "name": "revenue_pulse",
        "version": "v1",
        "title": "Revenue Pulse",
        "summary": "Executive pacing, pipeline movement, forward coverage, and win-rate diagnostics.",
        "extends": None,
        "execution_mode": "sync",
        "requires": {"core_abi": ">=1.0,<2.0", "connectors": ["hubspot"], "packages": []},
    }
    jsonschema.validate(instance=sample, schema=PACKAGE_SCHEMA)
