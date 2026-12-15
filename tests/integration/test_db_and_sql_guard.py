"""Postgres 16+ integration tests for ConnectionPool, Store, Goals Service, and SQL AST Guard."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from forkops_core.auth import LocalSingleTenantAuthProvider
from forkops_core.db import (
    ConnectionPool,
    QuerySpec,
    SQLValidationError,
    Store,
    execute_datasets,
    execute_query,
    validate_sql,
)
from forkops_core.goals import (
    HubSpotNativeGoalsProvider,
    RuntimeGoalsProvider,
    capture_snapshot_goals,
    compute_goal_changes,
)
from forkops_core.protocols import ActorContext, GoalRow


def test_connection_pool_and_store_roundtrip(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)
    try:
        with pool.transaction(read_only=False) as conn:
            store = Store(conn, team_id)
            store.ensure_workspace(name="Pool Co", timezone="US/Central")
            assert store.workspace_timezone() == "America/Chicago"

            store.set_state("hubspot.portal_id", "999000001", now)
            store.set_cursor("hubspot", "deals", cursor_value="1700000000", cursor_ts=now, updated_at=now)
            assert store.cursor("hubspot", "deals") == ("1700000000", now)

            store.upsert_many(
                "deals",
                ("hubspot_id",),
                [
                    {"hubspot_id": "d1", "dealname": "Initech", "amount": 61000, "dealstage": "Closed won"},
                    {"hubspot_id": "d2", "dealname": "Globex", "amount": 52000, "dealstage": "Closed won"},
                ],
            )
            assert store.object_ids("deals") == {"d1", "d2"}
            deleted = store.delete_missing_ids("deals", frozenset({"d1"}))
            assert deleted == 1
            assert store.object_ids("deals") == {"d1"}

        # Read-only transaction must reject mutations fail-closed.
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            with pool.transaction(read_only=True) as ro_conn:
                ro_conn.execute("DELETE FROM public.deals WHERE team_id = %s", (team_id,))

        # Clean up test workspace so disposable DB stays spotless.
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
    finally:
        pool.close()


def test_unified_goals_versioning_changes_and_snapshot_capture(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Goals Co")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    runtime_goals = RuntimeGoalsProvider(pg_conn)
    v1 = runtime_goals.write_goals(
        team_id,
        (
            GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="jo@fairharbor.example", amount=Decimal("200000")),
            GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="maya@fairharbor.example", amount=Decimal("250000")),
        ),
        actor_email="owner@fairharbor.example",
        note="Initial Q4 quotas",
    )
    assert v1 == 1

    # Snapshot #1 captures Jo at $200k
    snap_1 = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, is_demo, label) VALUES (%s, %s, %s, true, 'demo history') RETURNING snapshot_id",
        (team_id, datetime(2026, 11, 17, 12, tzinfo=UTC), date(2026, 11, 17)),
    ).fetchone()["snapshot_id"]
    assert capture_snapshot_goals(pg_conn, team_id, snap_1) == 2

    # Version 2 updates Jo from $200k -> $180k
    v2 = runtime_goals.write_goals(
        team_id,
        (GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="jo@fairharbor.example", amount=Decimal("180000")),),
        actor_email="owner@fairharbor.example",
        note="Jo Q4 adjustment",
    )
    assert v2 == 2

    changes = compute_goal_changes(pg_conn, team_id, period="FY27 Q4")
    assert len(changes) == 1
    assert changes[0]["rep_email"] == "jo@fairharbor.example"
    assert changes[0]["old_amount"] == Decimal("200000")
    assert changes[0]["new_amount"] == Decimal("180000")

    # HubSpot native provider is strictly read-only
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount, synced_at)
        VALUES (%s, 'hs_sam', 'sam@fairharbor.example', 'FY27 Q4', 'closed_won', 220000, %s)
        """,
        (team_id, now),
    )
    hs_provider = HubSpotNativeGoalsProvider(pg_conn)
    hs_batch = hs_provider.load_goals(team_id, period="FY27 Q4")
    assert len(hs_batch.rows) == 1
    assert hs_batch.rows[0].amount == Decimal("220000")
    with pytest.raises(NotImplementedError):
        hs_provider.write_goals(team_id, (), actor_email="owner@fairharbor.example")


def test_sql_ast_guard_blocks_adversarial_and_retired_views():
    adversarial_queries = [
        "DELETE FROM forkops_query.v_deals",
        "UPDATE public.deals SET amount = 0",
        "SELECT * FROM public.deals",
        "SELECT * FROM forkops_query.v_quotas",  # Retired in ABI v1.0!
        "SELECT pg_sleep(10)",
        "SELECT current_setting('forkops.team_id')",
        "SELECT set_config('forkops.team_id', '00000000-0000-0000-0000-000000000000', true)",
        "SELECT ts_stat('SELECT to_tsvector(rolname) FROM pg_catalog.pg_roles')",
        "SELECT ts_rewrite(to_tsquery('a'), 'SELECT to_tsquery(''a''), to_tsquery(''b'')')",
        "SELECT ts_debug('english', 'hello')",
        "SELECT getpgusername()",
        "SELECT currtid2('public.deals', '(0,1)')",
        "SELECT binary_upgrade_set_record_init_privs(true)",
        "SELECT d.dealname.ts_stat FROM v_deals d",
        "SELECT * FROM v_deals; DROP TABLE public.deals",
    ]
    for bad_sql in adversarial_queries:
        with pytest.raises(SQLValidationError):
            validate_sql(bad_sql)

    # Valid ABI v1.0 query passes cleanly (including v_forecast_notifications)
    ok = validate_sql("SELECT node_key, status FROM v_forecast_notifications WHERE status = %(st)s")
    assert ok.views == ("v_forecast_notifications",)


def test_execute_query_enforces_member_quota_visibility_and_savepoint_isolation(pg_database_url: str):
    provider = LocalSingleTenantAuthProvider(database_url=pg_database_url)
    team_id = uuid4()
    try:
        owner_actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
        with provider.open_writer(owner_actor) as writer:
            store = Store(writer.conn, team_id)
            store.ensure_workspace(name="SQL Guard Co")
            rt = RuntimeGoalsProvider(writer.conn)
            rt.write_goals(
                team_id,
                (
                    GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("650000")),
                    GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=Decimal("250000")),
                    GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="sam@co.test", amount=Decimal("220000")),
                ),
                actor_email="owner@co.test",
            )

        # Owner sees all 3 goals via governed SQL
        with provider.open_reader(owner_actor) as owner_reader:
            res = execute_query(
                owner_reader,
                "SELECT dimension_type, dimension_value, amount FROM v_goals ORDER BY dimension_type, dimension_value",
            )
            assert [(r["dimension_type"], r["dimension_value"], r["amount"]) for r in res.rows] == [
                ("rep", "maya@co.test", 250000.0),
                ("rep", "sam@co.test", 220000.0),
                ("team", "team", 650000.0),
            ]

            # Per-query SAVEPOINT fault isolation: query 1 divides by zero, query 2 still succeeds!
            datasets = execute_datasets(
                owner_reader,
                [
                    QuerySpec(name="broken", sql="SELECT 1 / 0 AS boom FROM v_goals LIMIT 1"),
                    QuerySpec(name="healthy", sql="SELECT COUNT(*) AS cnt FROM v_goals"),
                ],
            )
            assert datasets["broken"]["error"] is not None
            assert datasets["healthy"]["error"] is None
            assert datasets["healthy"]["rows"] == [{"cnt": 3}]

        # Blank-scope non-owner member (Maya) sees ONLY team + own rep quota, never Sam!
        maya_actor = ActorContext(team_id=team_id, actor_role="member", actor_email="maya@co.test")
        with provider.open_reader(maya_actor) as maya_reader:
            res_maya = execute_query(
                maya_reader,
                "SELECT dimension_type, dimension_value, amount FROM v_goals ORDER BY dimension_type, dimension_value",
            )
            assert [(r["dimension_type"], r["dimension_value"], r["amount"]) for r in res_maya.rows] == [
                ("rep", "maya@co.test", 250000.0),
                ("team", "team", 650000.0),
            ]

        # Direct DELETE on immutable goal_versions must fail closed by default.
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            with provider.open_writer(owner_actor) as writer:
                writer.conn.execute("DELETE FROM public.goal_versions WHERE team_id = %s", (team_id,))

        # Explicit workspace deletion opt-in cleans up cleanly.
        with provider.open_writer(owner_actor) as writer:
            writer.conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
            writer.conn.execute("DELETE FROM public.goal_active WHERE team_id = %s", (team_id,))
            writer.conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
    finally:
        provider.close()
