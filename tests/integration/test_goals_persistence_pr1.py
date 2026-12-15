"""Core PR 1 tests: canonical goal persistence, validation, tombstones, restore, and monthly rollups."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.connectors.hubspot.revops_objects import normalize_goal_target
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import execute_query
from forkops_core.goals import (
    GoalValidationError,
    HubSpotNativeGoalsProvider,
    RuntimeGoalsProvider,
    capture_snapshot_goals,
    compute_goal_changes,
    get_metric_spec,
    list_goal_versions,
    normalize_goal_amount,
    record_goal_version,
    resolve_effective_goals,
    resolve_goal_metric,
    restore_goal_version,
    save_goals_slice,
)
from forkops_core.mcp.server import create_server
from forkops_core.protocols.auth import ActorContext
from forkops_core.protocols.goals import GoalRow, GoalSliceChange, hierarchy_dimension_key
from forkops_core.time import quarter_for_month_period, quarter_months


def _call_tool(server, name: str, arguments: dict | None = None):
    import asyncio

    async def _run():
        return await server.call_tool(name, arguments or {})

    return asyncio.run(_run())


def _query_v_goals(
    conn: psycopg.Connection,
    team_id,
    *,
    actor_role: str = "owner",
    actor_email: str | None = "owner@co.test",
    where: str = "",
) -> list[dict]:
    reader = Reader(conn, team_id, actor_role=actor_role, actor_email=actor_email)
    sql = (
        "SELECT dimension_type, dimension_key, dimension_value, period, metric, "
        "pipeline_id, amount, source, observed_at, owner_name FROM v_goals"
    )
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY period, metric, dimension_type, dimension_key, dimension_value, pipeline_id NULLS FIRST"
    return execute_query(reader, sql, require_read_only=False).rows


# =============================================================================
# 1. Pure Unit Tests: Fiscal Calendar Helpers, Metric Catalog, Aliases, HubSpot
# =============================================================================


def test_fiscal_quarter_month_helpers_across_fy_starts():
    assert quarter_months("FY27 Q4", fy_start_month=2) == ("FY27 Nov", "FY27 Dec", "FY27 Jan")
    assert quarter_months("FY27 Q1", fy_start_month=2) == ("FY27 Feb", "FY27 Mar", "FY27 Apr")
    assert quarter_months("FY26 Q4", fy_start_month=1) == ("FY26 Oct", "FY26 Nov", "FY26 Dec")
    assert quarter_months("FY26 Q4", fy_start_month=4) == ("FY26 Jan", "FY26 Feb", "FY26 Mar")
    assert quarter_months("FY27 Q1", fy_start_month=7) == ("FY27 Jul", "FY27 Aug", "FY27 Sep")

    assert quarter_for_month_period("FY27 Nov", fy_start_month=2) == "FY27 Q4"
    assert quarter_for_month_period("FY27 Jan", fy_start_month=2) == "FY27 Q4"
    assert quarter_for_month_period("FY26 Feb", fy_start_month=4) == "FY26 Q4"
    assert quarter_for_month_period("FY27 Q4", fy_start_month=2) is None

    with pytest.raises(ValueError):
        quarter_months("FY27 Nov")


def test_metric_catalog_validation_and_alias_normalization():
    # Alias normalization produces explicit binding receipt.
    for alias in ("bookings", "revenue", "quota", "BOOKINGS"):
        canonical, receipt = resolve_goal_metric(alias)
        assert canonical == "closed_won"
        assert receipt == {"requested": alias.lower(), "canonical": "closed_won"}

    canonical, receipt = resolve_goal_metric("closed_won")
    assert canonical == "closed_won"
    assert receipt is None

    # Built-in catalog metadata
    assert get_metric_spec("closed_won").unit == "$"
    assert get_metric_spec("closed_won").additive is True
    assert get_metric_spec("pipeline_created").additive is True
    assert get_metric_spec("deals_won").unit == "#"
    assert get_metric_spec("deals_won").whole_only is True
    assert get_metric_spec("win_rate").unit == "%"
    assert get_metric_spec("win_rate").additive is False
    assert get_metric_spec("win_rate").max_value == Decimal("100")
    assert get_metric_spec("nrr").unit == "%"
    assert get_metric_spec("nrr").max_value is None
    assert get_metric_spec("acv").additive is False

    # Positive-only and upper bound enforcement
    for bad in (0, "0", "-1", "-0.01", "100000000000000", "NaN", "Infinity", None, True):
        with pytest.raises(GoalValidationError, match="positive value under 100 trillion"):
            normalize_goal_amount(bad)

    with pytest.raises(GoalValidationError, match="Invalid decimal"):
        normalize_goal_amount("not_a_number")

    with pytest.raises(GoalValidationError, match="four decimal places"):
        normalize_goal_amount("12.34567")

    # deals_won requires whole integers
    assert normalize_goal_amount("25.0000", metric="deals_won") == Decimal("25")
    with pytest.raises(GoalValidationError, match="whole number"):
        normalize_goal_amount("25.5", metric="deals_won")

    # win_rate capped at 100%, nrr uncapped
    assert normalize_goal_amount("100", metric="win_rate") == Decimal("100")
    assert normalize_goal_amount("32.5", metric="win_rate") == Decimal("32.5")
    with pytest.raises(GoalValidationError, match="100"):
        normalize_goal_amount("100.01", metric="win_rate")

    assert normalize_goal_amount("118.25", metric="nrr") == Decimal("118.25")
    assert hierarchy_dimension_key("Enterprise") == "hierarchy:enterprise"


def test_hubspot_normalize_goal_target_monthly_quarterly_and_timezone_boundaries():
    now = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    owners = {"o1": "maya@co.test"}

    def _raw(gid: str, start: str, end: str, amount: str = "50000") -> dict:
        return {
            "id": gid,
            "properties": {
                "hs_goal_name": f"Goal {gid}",
                "hubspot_owner_id": "o1",
                "hs_kpi_object_type_id": "0-3",
                "hs_kpi_property_name": "amount",
                "hs_kpi_metric_type": "SUM",
                "hs_target_amount": amount,
                "hs_start_datetime": start,
                "hs_end_datetime": end,
            },
        }

    # UTC-midnight monthly boundaries must stay in November even in America/Chicago (UTC-6)!
    g_utc_inc = normalize_goal_target(
        _raw("m1", "2026-11-01T00:00:00Z", "2026-11-30T23:59:59Z"),
        owners_by_id=owners,
        timezone_name="America/Chicago",
        fy_start_month=2,
        synced_at=now,
    )
    assert g_utc_inc is not None and g_utc_inc["period"] == "FY27 Nov"

    # Half-open UTC-midnight monthly goal (Nov 1 00:00Z .. Dec 1 00:00Z)
    g_utc_half = normalize_goal_target(
        _raw("m2", "2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        owners_by_id=owners,
        timezone_name="America/Chicago",
        fy_start_month=2,
        synced_at=now,
    )
    assert g_utc_half is not None and g_utc_half["period"] == "FY27 Nov"

    # Portal-local Chicago monthly goal (Nov 1 00:00 CDT = 05:00Z .. Nov 30 23:59:59 CST = Dec 1 05:59:59Z)
    g_chi_local = normalize_goal_target(
        _raw("m3", "2026-11-01T05:00:00Z", "2026-12-01T05:59:59Z"),
        owners_by_id=owners,
        timezone_name="America/Chicago",
        fy_start_month=2,
        synced_at=now,
    )
    assert g_chi_local is not None and g_chi_local["period"] == "FY27 Nov"

    # Portal-local Asia/Tokyo monthly goal (Nov 1 00:00 JST = Oct 31 15:00Z .. Nov 30 23:59:59 JST = Nov 30 14:59:59Z)
    g_tokyo = normalize_goal_target(
        _raw("m4", "2026-10-31T15:00:00Z", "2026-11-30T14:59:59Z"),
        owners_by_id=owners,
        timezone_name="Asia/Tokyo",
        fy_start_month=2,
        synced_at=now,
    )
    assert g_tokyo is not None and g_tokyo["period"] == "FY27 Nov"

    # Multi-month / quarterly goal maps to fiscal quarter
    g_q = normalize_goal_target(
        _raw("q1", "2026-11-01T06:00:00Z", "2027-01-31T23:59:59Z", amount="250000"),
        owners_by_id=owners,
        timezone_name="America/Chicago",
        fy_start_month=2,
        synced_at=now,
    )
    assert g_q is not None and g_q["period"] == "FY27 Q4"

    # Zero or negative targets are rejected
    assert (
        normalize_goal_target(
            _raw("z1", "2026-11-01T00:00:00Z", "2026-11-30T23:59:59Z", amount="0"),
            owners_by_id=owners,
            timezone_name="UTC",
            fy_start_month=2,
            synced_at=now,
        )
        is None
    )
    assert (
        normalize_goal_target(
            _raw("n1", "2026-11-01T00:00:00Z", "2026-11-30T23:59:59Z", amount="-100"),
            owners_by_id=owners,
            timezone_name="UTC",
            fy_start_month=2,
            synced_at=now,
        )
        is None
    )


# =============================================================================
# 2. Postgres Integration Tests: Slice Preservation, Tombstones, Restore, Rollups
# =============================================================================


def test_partial_slice_preservation_and_hierarchy_visibility(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Slice Co')", (team_id,))

    # v1: Seed goals across multiple periods, metrics, pipelines, dimensions, and hierarchy node.
    r1 = save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("650000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="segment", dimension_value="Enterprise", amount=Decimal("400000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", metric="win_rate", amount=Decimal("32.5")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", amount=Decimal("720000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id="pipe_ent", amount=Decimal("500000")),
            GoalSliceChange(
                period="FY27 Q4",
                dimension_type="custom",
                dimension_key=hierarchy_dimension_key("default"),
                dimension_value="ent_west",
                amount=Decimal("350000"),
            ),
        ],
        actor_email="owner@co.test",
        note="Initial operating plan",
    )
    assert r1["version"] == 1
    assert r1["rows_written"] == 6

    # v2: Edit ONLY a single rep row via alias metric 'bookings' -> must normalize & preserve ALL 6 untouched rows!
    r2 = save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(
                period="FY27 Q4",
                dimension_type="rep",
                dimension_value="maya@co.test",
                metric="bookings",
                amount=Decimal("250000"),
            ),
        ],
        actor_email="owner@co.test",
        note="Set Maya target",
    )
    assert r2["version"] == 2
    assert r2["rows_written"] == 1
    assert r2["metric_aliases_bound"] == [{"requested": "bookings", "canonical": "closed_won"}]

    # Owner sees ALL 7 rows in v_goals (6 untouched + Maya).
    owner_rows = _query_v_goals(pg_conn, team_id, actor_role="owner", actor_email="owner@co.test")
    assert len(owner_rows) == 7
    keys = {
        (r["period"], r["metric"], r["dimension_type"], r["dimension_key"], r["dimension_value"], r["pipeline_id"])
        for r in owner_rows
    }
    assert ("FY27 Q4", "closed_won", "rep", "", "maya@co.test", None) in keys
    assert ("FY27 Q4", "closed_won", "custom", "hierarchy:default", "ent_west", None) in keys
    assert ("FY27 Q4", "closed_won", "segment", "", "Enterprise", None) in keys
    assert ("FY27 Q4", "win_rate", "team", "", "team", None) in keys
    assert ("FY28 Q1", "closed_won", "team", "", "team", None) in keys
    assert ("FY27 Q4", "closed_won", "team", "", "team", "pipe_ent") in keys

    # Non-owner member (Maya) sees ONLY team rows + own rep row — NEVER hierarchy node or segment targets!
    maya_rows = _query_v_goals(pg_conn, team_id, actor_role="member", actor_email="maya@co.test")
    assert all(r["dimension_type"] in {"team", "rep"} for r in maya_rows)
    assert not any(r["dimension_key"].startswith("hierarchy:") for r in maya_rows)
    assert any(r["dimension_type"] == "rep" and r["dimension_value"] == "maya@co.test" for r in maya_rows)

    # Clear local-only Segment target -> removed cleanly from goal_active (no tombstone needed).
    r3 = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="segment", dimension_value="Enterprise", amount=None)],
        actor_email="owner@co.test",
        note="Clear Enterprise target",
    )
    assert r3["version"] == 3
    assert r3["rows_cleared"] == 1
    assert r3["rows_reverted"] == 0
    assert r3["rows_tombstoned"] == 0
    assert len(_query_v_goals(pg_conn, team_id, actor_role="owner")) == 6
    assert (
        pg_conn.execute(
            "SELECT COUNT(*) AS n FROM public.goal_active WHERE team_id = %s AND is_deleted = true",
            (team_id,),
        ).fetchone()["n"]
        == 0
    )


def test_hubspot_clear_revert_then_tombstone_and_immutable_restore(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'HS Clear Co')", (team_id,))
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)

    # Seed read-only HubSpot baseline for Sam ($220k) and Maya ($200k).
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount, synced_at)
        VALUES
          (%s, 'hs_sam', 'sam@co.test', 'FY27 Q4', 'closed_won', 220000, %s),
          (%s, 'hs_maya', 'maya@co.test', 'FY27 Q4', 'closed_won', 200000, %s)
        """,
        (team_id, now, team_id, now),
    )

    # v1: Override Sam to $250k + set Team to $650k.
    v1 = save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("650000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@co.test", amount=Decimal("250000")),
        ],
        actor_email="owner@co.test",
        note="Override Sam",
    )
    assert v1["version"] == 1

    eff_v1 = {
        (r["dimension_type"], r["dimension_value"]): r
        for r in resolve_effective_goals(pg_conn, team_id, period="FY27 Q4")
    }
    assert eff_v1[("rep", "sam@co.test")]["amount"] == Decimal("250000")
    assert eff_v1[("rep", "sam@co.test")]["is_local_override"] is True
    assert eff_v1[("rep", "sam@co.test")]["hubspot_baseline_amount"] == Decimal("220000")
    assert eff_v1[("rep", "maya@co.test")]["provenance"] == "hubspot"

    # v2: First `x` clear on overridden Sam REVERTS to HubSpot $220k (deletes local override).
    v2 = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@co.test", amount=None)],
        actor_email="owner@co.test",
        note="Revert Sam to HubSpot",
    )
    assert v2["version"] == 2
    assert v2["rows_cleared"] == 1
    assert v2["rows_reverted"] == 1
    assert v2["rows_tombstoned"] == 0

    vg_v2 = {(r["dimension_type"], r["dimension_value"]): (r["amount"], r["source"]) for r in _query_v_goals(pg_conn, team_id)}
    assert vg_v2[("rep", "sam@co.test")] == (220000.0, "hubspot")

    # v3: Second `x` clear on raw HubSpot Sam writes TOMBSTONE suppressing Sam in v_goals & snapshots!
    v3 = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@co.test", amount=None)],
        actor_email="owner@co.test",
        note="Suppress Sam",
    )
    assert v3["version"] == 3
    assert v3["rows_cleared"] == 1
    assert v3["rows_reverted"] == 0
    assert v3["rows_tombstoned"] == 1

    vg_v3 = {(r["dimension_type"], r["dimension_value"]) for r in _query_v_goals(pg_conn, team_id)}
    assert ("rep", "sam@co.test") not in vg_v3
    assert ("rep", "maya@co.test") in vg_v3
    assert ("team", "team") in vg_v3

    # RuntimeGoalsProvider.load_goals MUST also skip tombstones!
    rt_batch = RuntimeGoalsProvider(pg_conn).load_goals(team_id, period="FY27 Q4")
    assert [(r.dimension_type, r.dimension_value, r.amount) for r in rt_batch.rows] == [
        ("team", "team", Decimal("650000")),
    ]

    # Snapshot capture MUST honor Sam's tombstone AND create archive-only HubSpot freeze batch for Maya
    # without polluting list_goal_versions or compute_goal_changes!
    snap_id = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label) VALUES (%s, %s, %s, 's1') RETURNING snapshot_id",
        (team_id, now, date(2026, 11, 18)),
    ).fetchone()["snapshot_id"]
    captured = capture_snapshot_goals(pg_conn, team_id, snap_id)
    assert captured == 2  # Team ($650k) + Maya ($200k HubSpot); Sam is tombstoned!
    assert capture_snapshot_goals(pg_conn, team_id, snap_id) == 0  # 100% idempotent

    snap_vals = {
        (r["dimension_type"], r["dimension_value"])
        for r in pg_conn.execute(
            "SELECT dimension_type, dimension_value FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s",
            (team_id, snap_id),
        ).fetchall()
    }
    assert snap_vals == {("team", "team"), ("rep", "maya@co.test")}

    # HubSpot table remained 100% read-only!
    hs_sam = pg_conn.execute(
        "SELECT target_amount FROM public.hubspot_goal_targets WHERE team_id = %s AND hubspot_id = 'hs_sam'",
        (team_id,),
    ).fetchone()
    assert hs_sam["target_amount"] == Decimal("220000")

    # History list MUST exclude the archive-only HubSpot snapshot freeze (version 4)!
    versions = list_goal_versions(pg_conn, team_id, limit=10)
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert all(v["has_plan_snapshot"] for v in versions)

    # Restoring archive-only freeze (v4) must fail closed!
    with pytest.raises(GoalValidationError, match="archive-only"):
        restore_goal_version(pg_conn, team_id, 4, actor_email="owner@co.test")

    # Restore v1 -> creates immutable v5, v1..v3 untouched, Sam back to $250k runtime!
    restored = restore_goal_version(pg_conn, team_id, 1, actor_email="owner@co.test")
    assert restored["version"] == 5
    assert restored["restored_from_version"] == 1
    vg_v5 = {(r["dimension_type"], r["dimension_value"]): (r["amount"], r["source"]) for r in _query_v_goals(pg_conn, team_id)}
    assert vg_v5[("rep", "sam@co.test")] == (250000.0, "runtime")
    assert vg_v5[("team", "team")] == (650000.0, "runtime")

    # Restore v3 -> creates immutable v6, Sam is tombstoned again!
    restored_v3 = restore_goal_version(pg_conn, team_id, 3, actor_email="owner@co.test")
    assert restored_v3["version"] == 6
    assert restored_v3["tombstones"] == 1
    assert ("rep", "sam@co.test") not in {(r["dimension_type"], r["dimension_value"]) for r in _query_v_goals(pg_conn, team_id)}

    # Explicit revert_to_hubspot on a tombstone brings HubSpot Sam back cleanly!
    v7 = save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(
                period="FY27 Q4",
                dimension_type="rep",
                dimension_value="sam@co.test",
                amount=None,
                clear_mode="revert_to_hubspot",
            )
        ],
        actor_email="owner@co.test",
        note="Un-suppress Sam",
    )
    assert v7["version"] == 7
    assert v7["rows_reverted"] == 1
    vg_v7 = {(r["dimension_type"], r["dimension_value"]): (r["amount"], r["source"]) for r in _query_v_goals(pg_conn, team_id)}
    assert vg_v7[("rep", "sam@co.test")] == (220000.0, "hubspot")

    # compute_goal_changes handles cleared/tombstoned rows without crashing
    diffs = compute_goal_changes(pg_conn, team_id, period="FY27 Q4")
    assert any(d["dimension_value"] == "sam@co.test" and d["new_amount"] is None for d in diffs)
    assert any(d["dimension_value"] == "sam@co.test" and d["new_amount"] == Decimal("250000") for d in diffs)


def test_restore_legacy_version_without_plan_snapshot(pg_conn):
    """Pre-PR-1 goal_versions rows with plan_snapshot=NULL still appear in history and restore cleanly."""
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Legacy Co')", (team_id,))

    # Insert legacy v1 directly (plan_snapshot=NULL)
    ver_id = pg_conn.execute(
        "INSERT INTO public.goal_versions (team_id, version, source, note, confirmed_by) VALUES (%s, 1, 'runtime', 'Legacy v1', 'owner@co.test') RETURNING version_id",
        (team_id,),
    ).fetchone()["version_id"]
    row_id = pg_conn.execute(
        """
        INSERT INTO public.goal_version_rows
          (team_id, version_id, subject, period, metric, dimension_type, dimension_key, dimension_value, amount, source, applied)
        VALUES (%s, %s, 'team', 'FY27 Q4', 'closed_won', 'team', '', 'team', 500000, 'runtime', true)
        RETURNING row_id
        """,
        (team_id, ver_id),
    ).fetchone()["row_id"]
    pg_conn.execute(
        """
        INSERT INTO public.goal_active
          (team_id, period, metric, dimension_type, dimension_key, dimension_value_norm, pipeline_id_norm, version_id, row_id, subject)
        VALUES (%s, 'FY27 Q4', 'closed_won', 'team', '', 'team', '', %s, %s, 'team')
        """,
        (team_id, ver_id, row_id),
    )

    # Save v2 changing team to 600k and adding Maya 200k
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("600000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=Decimal("200000")),
        ],
        actor_email="owner@co.test",
    )

    versions = list_goal_versions(pg_conn, team_id, limit=5)
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[1]["has_plan_snapshot"] is False

    # Restore legacy v1 -> creates v3, reverts team to 500k and removes Maya!
    res = restore_goal_version(pg_conn, team_id, 1, actor_email="owner@co.test")
    assert res["version"] == 3
    assert res["removed_keys"] == 1
    rows = _query_v_goals(pg_conn, team_id)
    assert [(r["dimension_type"], r["dimension_value"], r["amount"]) for r in rows] == [("team", "team", 500000.0)]


def test_hubspot_monthly_aggregation_and_three_month_quarterly_rollup(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Rollup Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month) VALUES (%s, 2)",
        (team_id,),
    )
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)

    # 1. Maya: all 3 months of FY27 Q4 (Nov 80k, Dec 90k, Jan 100k) -> must roll up to FY27 Q4 = 270k!
    # 2. Sam: only 2 months (Nov 40k, Dec 40k) -> must NOT fabricate FY27 Q4!
    # 3. Alex: 2 HubSpot rows in SAME month FY27 Nov (30k + 20k) -> must aggregate to 50k without duplicate!
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount, synced_at)
        VALUES
          (%s, 'm_nov', 'maya@co.test', 'FY27 Nov', 'closed_won', 80000, %s),
          (%s, 'm_dec', 'maya@co.test', 'FY27 Dec', 'closed_won', 90000, %s),
          (%s, 'm_jan', 'maya@co.test', 'FY27 Jan', 'closed_won', 100000, %s),
          (%s, 's_nov', 'sam@co.test', 'FY27 Nov', 'closed_won', 40000, %s),
          (%s, 's_dec', 'sam@co.test', 'FY27 Dec', 'closed_won', 40000, %s),
          (%s, 'a_nov1', 'alex@co.test', 'FY27 Nov', 'closed_won', 30000, %s),
          (%s, 'a_nov2', 'alex@co.test', 'FY27 Nov', 'closed_won', 20000, %s)
        """,
        (team_id, now, team_id, now, team_id, now, team_id, now, team_id, now, team_id, now, team_id, now),
    )

    # Non-additive metric (win_rate) across 3 months must NEVER roll up to a summed quarterly %!
    record_goal_version(
        pg_conn,
        team_id,
        [
            GoalRow(period="FY27 Nov", dimension_type="team", dimension_value="team", metric="win_rate", amount=Decimal("30")),
            GoalRow(period="FY27 Dec", dimension_type="team", dimension_value="team", metric="win_rate", amount=Decimal("30")),
            GoalRow(period="FY27 Jan", dimension_type="team", dimension_value="team", metric="win_rate", amount=Decimal("30")),
        ],
        actor_email="owner@co.test",
    )

    # Verify HubSpotNativeGoalsProvider aggregates Alex cleanly
    hs_batch = HubSpotNativeGoalsProvider(pg_conn).load_goals(team_id, period="FY27 Nov")
    by_rep = {r.dimension_value: r.amount for r in hs_batch.rows}
    assert by_rep["alex@co.test"] == Decimal("50000")

    # Verify v_goals emits Maya FY27 Q4 rollup (270k), aggregates Alex (50k), skips Sam Q4, skips win_rate Q4!
    vg_q4 = _query_v_goals(pg_conn, team_id, where="period = 'FY27 Q4'")
    assert [(r["dimension_value"], r["metric"], r["amount"], r["source"]) for r in vg_q4] == [
        ("maya@co.test", "closed_won", 270000.0, "hubspot"),
    ]
    vg_nov = _query_v_goals(pg_conn, team_id, where="period = 'FY27 Nov' AND metric = 'closed_won'")
    assert {r["dimension_value"]: r["amount"] for r in vg_nov} == {
        "alex@co.test": 50000.0,
        "maya@co.test": 80000.0,
        "sam@co.test": 40000.0,
    }

    # Verify resolve_effective_goals reports exact rollup provenance
    eff_q4 = resolve_effective_goals(pg_conn, team_id, period="FY27 Q4")
    assert len(eff_q4) == 1
    assert eff_q4[0]["amount"] == Decimal("270000")
    assert eff_q4[0]["is_monthly_rollup"] is True
    assert eff_q4[0]["provenance_label"] == "Rolled up from 3 months"
    assert eff_q4[0]["rollup_months"] == ["FY27 Nov", "FY27 Dec", "FY27 Jan"]

    # Verify capture_snapshot_goals captures 3 months + synthesized FY27 Q4 rollup idempotently
    snap_id = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label, fiscal_year_start_month) VALUES (%s, %s, %s, 'ru', 2) RETURNING snapshot_id",
        (team_id, now, date(2026, 11, 18)),
    ).fetchone()["snapshot_id"]
    n_cap = capture_snapshot_goals(pg_conn, team_id, snap_id)
    assert n_cap > 0
    assert capture_snapshot_goals(pg_conn, team_id, snap_id) == 0  # Idempotent!
    snap_q4 = pg_conn.execute(
        "SELECT dimension_value, metric, amount, source FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s AND period = 'FY27 Q4'",
        (team_id, snap_id),
    ).fetchall()
    assert [(r["dimension_value"], r["metric"], r["amount"], r["source"]) for r in snap_q4] == [
        ("maya@co.test", "closed_won", Decimal("270000"), "hubspot"),
    ]

    # Override Maya FY27 Q4 -> 300k; monthly rows untouched!
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=Decimal("300000"))],
        actor_email="owner@co.test",
    )
    eff_ov = resolve_effective_goals(pg_conn, team_id, period="FY27 Q4")
    assert eff_ov[0]["amount"] == Decimal("300000")
    assert eff_ov[0]["is_local_override"] is True
    assert eff_ov[0]["hubspot_baseline_amount"] == Decimal("270000")

    # First clear on FY27 Q4 reverts cleanly to "Rolled up from 3 months" ($270k)
    rev = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=None)],
        actor_email="owner@co.test",
    )
    assert rev["rows_reverted"] == 1
    assert rev["rows_tombstoned"] == 0
    eff_back = resolve_effective_goals(pg_conn, team_id, period="FY27 Q4")
    assert eff_back[0]["amount"] == Decimal("270000")
    assert eff_back[0]["is_monthly_rollup"] is True

    # Second clear on raw rollup tombstones FY27 Q4 (suppressed in v_goals & next snapshot!)
    tomb = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=None)],
        actor_email="owner@co.test",
    )
    assert tomb["rows_tombstoned"] == 1
    assert _query_v_goals(pg_conn, team_id, where="period = 'FY27 Q4'") == []

    snap2 = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label, fiscal_year_start_month) VALUES (%s, %s, %s, 'ru2', 2) RETURNING snapshot_id",
        (team_id, now, date(2026, 11, 19)),
    ).fetchone()["snapshot_id"]
    capture_snapshot_goals(pg_conn, team_id, snap2)
    assert (
        pg_conn.execute(
            "SELECT COUNT(*) AS n FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s AND period = 'FY27 Q4'",
            (team_id, snap2),
        ).fetchone()["n"]
        == 0
    )


def test_monthly_rollup_honors_custom_fiscal_year_start_month(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'FY4 Rollup Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month) VALUES (%s, 4)",
        (team_id,),
    )
    now = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount, synced_at)
        VALUES
          (%s, 'j1', 'maya@fy4.test', 'FY26 Jan', 'closed_won', 100000, %s),
          (%s, 'f1', 'maya@fy4.test', 'FY26 Feb', 'closed_won', 110000, %s),
          (%s, 'm1', 'maya@fy4.test', 'FY26 Mar', 'closed_won', 120000, %s)
        """,
        (team_id, now, team_id, now, team_id, now),
    )

    vg_q4 = _query_v_goals(pg_conn, team_id, where="period = 'FY26 Q4'")
    assert [(r["dimension_value"], r["amount"], r["source"]) for r in vg_q4] == [
        ("maya@fy4.test", 330000.0, "hubspot"),
    ]
    eff_q4 = resolve_effective_goals(pg_conn, team_id, period="FY26 Q4")
    assert len(eff_q4) == 1 and eff_q4[0]["amount"] == Decimal("330000")


def test_schema_idempotent_replay_and_mcp_set_goals_alias_and_clear(pg_database_url: str):
    pool = ConnectionPool(pg_database_url)
    try:
        # Replay core schema idempotently to verify upgrade safety
        with pool.transaction(read_only=False) as conn:
            apply_core_schema(conn)
            apply_core_schema(conn)
            team_id = uuid4()
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'MCP Goals Co')", (team_id,))

        owner_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="owner",
            actor_email="owner@mcp.test",
            pool=pool,
        )
        server = create_server(auth_provider=owner_auth)

        # Positive-only enforcement through MCP set_goals
        with pytest.raises(Exception, match="positive value under 100 trillion"):
            _call_tool(
                server,
                "set_goals",
                {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 0}]},
            )

        # Alias binding receipt through MCP set_goals + alias query through get_goals
        res = _call_tool(
            server,
            "set_goals",
            {
                "goals": [
                    {"period": "FY27 Q4", "dimension_type": "team", "metric": "revenue", "amount": 600000},
                    {"period": "FY27 Q4", "dimension_type": "rep", "dimension_value": "maya@mcp.test", "metric": "quota", "amount": 250000},
                ],
                "note": "MCP alias test",
            },
        ).structured_content
        assert res["ok"] is True
        assert res["version"] == 1
        assert res["rows_written"] == 2
        assert {"requested": "revenue", "canonical": "closed_won"} in res["metric_aliases_bound"]
        assert {"requested": "quota", "canonical": "closed_won"} in res["metric_aliases_bound"]

        got = _call_tool(server, "get_goals", {"period": "FY27 Q4", "metric": "bookings"}).structured_content
        assert got["count"] == 2

        # Contradictory is_deleted=True + non-empty amount must fail closed in MCP set_goals
        with pytest.raises(Exception, match="cannot specify an amount"):
            _call_tool(
                server,
                "set_goals",
                {
                    "goals": [
                        {
                            "period": "FY27 Q4",
                            "dimension_type": "team",
                            "amount": 500000,
                            "is_deleted": True,
                        }
                    ]
                },
            )

        # Clearing a row through MCP set_goals preserves untouched rows
        clr = _call_tool(
            server,
            "set_goals",
            {
                "goals": [
                    {"period": "FY27 Q4", "dimension_type": "rep", "dimension_value": "maya@mcp.test", "amount": None},
                ],
                "note": "Clear Maya via MCP",
            },
        ).structured_content
        assert clr["version"] == 2
        assert clr["rows_cleared"] == 1
        got_after = _call_tool(server, "get_goals", {"period": "FY27 Q4"}).structured_content
        assert got_after["count"] == 1
        assert got_after["goals"][0]["dimension_type"] == "team"
    finally:
        pool.close()


def test_four_digit_fy_monthly_rollup_sql_python_parity(pg_conn):
    """4-digit FY monthly labels ('FY2027 Nov/Dec/Jan') must roll up to canonical 'FY27 Q4' in SQL & Python."""
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'FY4Digit Co')", (team_id,))
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month) VALUES (%s, 2)",
        (team_id,),
    )
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (team_id, hubspot_id, owner_email, period, metric, target_amount, synced_at)
        VALUES
          (%s, 'f4_nov', 'maya@fy4d.test', 'FY2027 Nov', 'closed_won', 80000, %s),
          (%s, 'f4_dec', 'maya@fy4d.test', 'FY2027 Dec', 'closed_won', 90000, %s),
          (%s, 'f4_jan', 'maya@fy4d.test', 'FY2027 Jan', 'closed_won', 100000, %s)
        """,
        (team_id, now, team_id, now, team_id, now),
    )

    # Both v_goals (SQL) and resolve_effective_goals (Python) must emit canonical 'FY27 Q4' = 270k.
    vg_q = _query_v_goals(pg_conn, team_id, where="period LIKE '%Q4'")
    assert [(r["period"], r["dimension_value"], r["amount"], r["source"]) for r in vg_q] == [
        ("FY27 Q4", "maya@fy4d.test", 270000.0, "hubspot"),
    ]
    eff_q = resolve_effective_goals(pg_conn, team_id, period="FY27 Q4")
    assert len(eff_q) == 1
    assert eff_q[0]["period"] == "FY27 Q4"
    assert eff_q[0]["amount"] == Decimal("270000")
    assert eff_q[0]["is_monthly_rollup"] is True

    # capture_snapshot_goals must also freeze canonical 'FY27 Q4' = 270k!
    snap_id = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label, fiscal_year_start_month) VALUES (%s, %s, %s, 'f4', 2) RETURNING snapshot_id",
        (team_id, now, date(2026, 11, 18)),
    ).fetchone()["snapshot_id"]
    capture_snapshot_goals(pg_conn, team_id, snap_id)
    snap_q4 = pg_conn.execute(
        "SELECT period, amount FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s AND period LIKE '%%Q4'",
        (team_id, snap_id),
    ).fetchall()
    assert [(r["period"], r["amount"]) for r in snap_q4] == [("FY27 Q4", Decimal("270000"))]

    # Canonical 'FY27 Q4' tombstone via save_goals_slice MUST suppress the 4-digit FY rollup in v_goals!
    tomb = save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@fy4d.test", amount=None)],
        actor_email="owner@fy4d.test",
    )
    assert tomb["rows_tombstoned"] == 1
    assert _query_v_goals(pg_conn, team_id, where="period LIKE '%Q4'") == []


def test_contradictory_is_deleted_with_amount_rejected_in_service(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Validate Co')", (team_id,))

    with pytest.raises(GoalValidationError, match="cannot specify an amount"):
        save_goals_slice(
            pg_conn,
            team_id,
            [{"period": "FY27 Q4", "dimension_type": "team", "amount": 500000, "is_deleted": True}],
            actor_email="owner@co.test",
        )

    with pytest.raises(GoalValidationError, match="cannot specify an amount"):
        save_goals_slice(
            pg_conn,
            team_id,
            [
                GoalRow(
                    period="FY27 Q4",
                    dimension_type="team",
                    dimension_value="team",
                    amount=Decimal("500000"),
                    is_deleted=True,
                )
            ],
            actor_email="owner@co.test",
        )


def test_set_goals_rechecks_live_writer_actor_role_fail_closed(pg_database_url: str):
    """If open_writer refreshes a demoted role onto writer.actor, set_goals MUST fail closed before writing."""
    pool = ConnectionPool(pg_database_url)
    try:
        team_id = uuid4()
        with pool.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'TOCTOU Co')", (team_id,))

        base_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="owner",
            actor_email="demoted@co.test",
            pool=pool,
        )

        class DemotingAuthProvider(LocalSingleTenantAuthProvider):
            @contextmanager
            def open_writer(self, actor: ActorContext):
                demoted = ActorContext(
                    team_id=actor.team_id,
                    actor_role="viewer",
                    actor_email=actor.actor_email,
                    scopes=("packages:run",),
                )
                with super().open_writer(actor) as writer:
                    yield SimpleNamespace(conn=writer.conn, actor=demoted)

        provider = DemotingAuthProvider(
            team_id=team_id,
            actor_role="owner",
            actor_email="demoted@co.test",
            pool=pool,
        )
        server = create_server(auth_provider=provider)

        with pytest.raises(Exception, match="publish|viewer|capability|owner"):
            _call_tool(
                server,
                "set_goals",
                {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 500000}]},
            )

        # Confirm zero rows were persisted
        with base_auth.open_reader(base_auth.resolve_actor()) as rdr:
            n = rdr.conn.execute(
                "SELECT COUNT(*) AS n FROM public.goal_versions WHERE team_id = %s",
                (team_id,),
            ).fetchone()["n"]
            assert n == 0
    finally:
        pool.close()

