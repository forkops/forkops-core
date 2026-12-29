"""Core PR 2 integration tests: cross-package goal resolution, live vs snapshot, team-only pacing,
strict pipeline_id isolation, hierarchy overrides & non-double-counting, workspace timezone, and
workspace-wide viewer scope seam.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest
from packages.sales_analytics.engine import overview as rp_overview
from packages.sales_analytics.engine import pulse_adapter as rp
from packages.sales_forecast.engine.compute import compute_sales_forecast as compute_forecast_call
from packages.sales_forecast.engine.human import compute_human_forecast
from packages.sales_forecast.engine.ml import compute_ml_forecast

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import execute_query
from forkops_core.db.store import Store
from forkops_core.goals import capture_snapshot_goals, save_goals_slice
from forkops_core.mcp.server import create_server
from forkops_core.packages.access import PackageAccessStore
from forkops_core.packages.engine_helpers import load_active_goals_for_period
from forkops_core.protocols.goals import GoalSliceChange, hierarchy_dimension_key


def _call_tool(server, name: str, arguments: dict | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return asyncio.run(_run())


def _output_rows(result: dict, output_id: str) -> list[dict]:
    for out in result.get("outputs") or ():
        if out.get("id") == output_id:
            return list(out.get("rows") or ())
    return []


def _seed_deal(
    conn: psycopg.Connection,
    team_id: UUID,
    *,
    hubspot_id: str,
    dealname: str,
    amount: Decimal | int | float,
    dealstage: str,
    closedate: datetime,
    owner_email: str,
    owner_id: str,
    pipeline_id: str = "default",
    forecast_category: str = "commit",
    createdate: datetime | None = None,
) -> None:
    cd = createdate or datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    conn.execute(
        """
        INSERT INTO public.deals (
            team_id, hubspot_id, dealname, amount, closedate, createdate,
            dealstage, dealstage_id, pipeline_id, owner_id, owner_email, forecast_category
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            team_id,
            hubspot_id,
            dealname,
            Decimal(str(amount)),
            closedate,
            cd,
            dealstage,
            dealstage.lower().replace(" ", "_"),
            pipeline_id,
            owner_id,
            owner_email,
            forecast_category,
        ),
    )


def _set_sync_state(conn: psycopg.Connection, team_id: UUID, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO public.sync_state (team_id, key, value)
        VALUES (%s, %s, %s)
        ON CONFLICT (team_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
        """,
        (team_id, key, value),
    )


def _seed_rep(
    conn: psycopg.Connection,
    team_id: UUID,
    *,
    email: str,
    name: str,
    owner_id: str,
) -> None:
    conn.execute(
        """
        INSERT INTO public.reps (team_id, email, name, hubspot_owner_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (team_id, email) DO UPDATE SET name = EXCLUDED.name, hubspot_owner_id = EXCLUDED.hubspot_owner_id
        """,
        (team_id, email, name, owner_id),
    )


def _seed_snapshot_from_deals(
    conn: psycopg.Connection,
    team_id: UUID,
    *,
    taken_at: datetime,
    label: str,
    capture_goals: bool = True,
) -> UUID:
    snap_id = conn.execute(
        """
        INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label)
        VALUES (%s, %s, %s, %s)
        RETURNING snapshot_id
        """,
        (team_id, taken_at, taken_at.date(), label),
    ).fetchone()["snapshot_id"]
    conn.execute(
        """
        INSERT INTO public.snapshot_deals (
            team_id, snapshot_id, hubspot_id, dealname, amount, closedate,
            createdate, dealstage_id, dealstage, pipeline_id, owner_email
        )
        SELECT team_id, %s, hubspot_id, dealname, amount, closedate,
               createdate, dealstage_id, dealstage, pipeline_id, owner_email
        FROM public.deals
        WHERE team_id = %s
        """,
        (snap_id, team_id),
    )
    if capture_goals:
        capture_snapshot_goals(conn, team_id, snap_id)
    return snap_id


# =============================================================================
# 1. Live-read vs Historical Snapshots (Revenue Pulse + Forward Coverage)
# =============================================================================


def test_pr2_live_read_vs_historical_snapshots_and_tombstones(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Live vs Snapshot Co", timezone="America/Chicago")
    _set_sync_state(pg_conn, team_id, "hubspot.portal_id", "9001001")
    _set_sync_state(pg_conn, team_id, "hubspot.pipeline_id", "default")
    _set_sync_state(pg_conn, team_id, "hubspot.last_poll_at", "2026-11-18T18:00:00+00:00")
    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
        VALUES (%s, 2, 'default')
        """,
        (team_id,),
    )

    _seed_rep(pg_conn, team_id, email="maya@live.test", name="Maya Lin", owner_id="o1")
    _seed_rep(pg_conn, team_id, email="sam@live.test", name="Sam Patel", owner_id="o2")

    # FY27 Q4 deals (Closed won + Open) and FY28 Q1 open deal for forward coverage
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_q4_won_1", dealname="Q4 Win Maya", amount=300_000,
        dealstage="Closed won", closedate=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
        owner_email="maya@live.test", owner_id="o1",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_q4_open_1", dealname="Q4 Open Sam", amount=900_000,
        dealstage="Proposal", closedate=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
        owner_email="sam@live.test", owner_id="o2",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_q1_open_1", dealname="Next Q Open Maya", amount=1_000_000,
        dealstage="Qualified", closedate=datetime(2027, 3, 15, 18, 0, tzinfo=UTC),
        owner_email="maya@live.test", owner_id="o1",
    )

    # Initial goals captured into both historical (Nov 17) and latest (Nov 18) snapshots
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q3", dimension_type="rep", dimension_value="maya@live.test", amount=Decimal("400000")),
            GoalSliceChange(period="FY27 Q3", dimension_type="rep", dimension_value="sam@live.test", amount=Decimal("400000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@live.test", amount=Decimal("500000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@live.test", amount=Decimal("500000")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", amount=Decimal("1500000")),
        ],
        actor_email="owner@live.test",
    )

    # Prior-quarter snapshots for STLQ + two Q4 snapshots (Nov 17 historical, Nov 18 latest)
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 8, 18, 18, 0, tzinfo=UTC), label="q3_stlq")
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 10, 31, 18, 0, tzinfo=UTC), label="q3_final")
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 11, 17, 18, 0, tzinfo=UTC), label="q4_hist")
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 11, 18, 18, 0, tzinfo=UTC), label="q4_latest")

    # Mutate live goals AFTER the snapshots:
    # - Bump Maya FY27 Q4 from $500k -> $700k (team becomes $1.2M)
    # - Clear direct FY28 Q1 team goal and replace with 3 monthly goals summing to $2.0M
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@live.test", amount=Decimal("700000")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", amount=None),
            GoalSliceChange(period="FY28 Feb", dimension_type="team", dimension_value="team", amount=Decimal("600000")),
            GoalSliceChange(period="FY28 Mar", dimension_type="team", dimension_value="team", amount=Decimal("600000")),
            GoalSliceChange(period="FY28 Apr", dimension_type="team", dimension_value="team", amount=Decimal("800000")),
        ],
        actor_email="owner@live.test",
    )

    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@live.test")

    # Latest as_of (2026-11-18) reads live goals IMMEDIATELY (including 3-month rollup for Q+1!)
    latest_pacing = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert latest_pacing["team"]["quota_total"] == Decimal("1200000")
    maya_latest = next(r for r in latest_pacing["rows"] if r["rep"] == "maya@live.test")
    assert maya_latest["quota"] == Decimal("700000")

    latest_cov = rp.run_coverage_dashboard_view(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert latest_cov["team"]["quota_total"] == 1_200_000.0

    latest_stlq = rp.run_coverage_vs_stlq(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert latest_stlq["team"]["quota_total"] == 1_200_000.0

    latest_pulse = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert latest_pulse["sections"]["forward_coverage"]["summary"]["target_goal"] == Decimal("2000000")

    # Historical as_of (2026-11-17) strictly preserves frozen snapshot_goal_rows (bitemporal immutability!)
    hist_pacing = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-17")
    assert hist_pacing["team"]["quota_total"] == Decimal("1000000")
    maya_hist = next(r for r in hist_pacing["rows"] if r["rep"] == "maya@live.test")
    assert maya_hist["quota"] == Decimal("500000")

    hist_cov = rp.run_coverage_dashboard_view(reader, quarter="FY27 Q4", as_of="2026-11-17")
    assert hist_cov["team"]["quota_total"] == 1_000_000.0

    hist_pulse = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-17")
    assert hist_pulse["sections"]["forward_coverage"]["summary"]["target_goal"] == Decimal("1500000")

    # HubSpot Tier-2 tombstone suppression on latest as_of
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (
            team_id, hubspot_id, period, metric, target_amount
        ) VALUES (%s, 'hs_team_q4', 'FY27 Q4', 'closed_won', 9999999)
        """,
        (team_id,),
    )
    # Without tombstone, HubSpot team target ($9,999,999) becomes explicit team target on live read
    with_hs = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert with_hs["team"]["quota_total"] == Decimal("9999999")
    assert with_hs["team"]["goal_basis"] == "explicit_team"

    # Tombstone the HubSpot team target -> latest immediately reverts to rep sum ($1.2M)
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=None, clear_mode="tombstone")],
        actor_email="owner@live.test",
    )
    after_tombstone = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert after_tombstone["team"]["quota_total"] == Decimal("1200000")
    assert after_tombstone["team"]["goal_basis"] == "matched_rep_sum"

    # Clearing ALL live goals (even leaving goal_active empty after deleting HubSpot) must NOT resurrect stale snapshot goals on latest!
    pg_conn.execute("DELETE FROM public.hubspot_goal_targets WHERE team_id = %s", (team_id,))
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q3", dimension_type="rep", dimension_value="maya@live.test", amount=None),
            GoalSliceChange(period="FY27 Q3", dimension_type="rep", dimension_value="sam@live.test", amount=None),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@live.test", amount=None),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@live.test", amount=None),
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=None, clear_mode="revert_to_hubspot"),
            GoalSliceChange(period="FY28 Feb", dimension_type="team", dimension_value="team", amount=None),
            GoalSliceChange(period="FY28 Mar", dimension_type="team", dimension_value="team", amount=None),
            GoalSliceChange(period="FY28 Apr", dimension_type="team", dimension_value="team", amount=None),
        ],
        actor_email="owner@live.test",
    )
    assert pg_conn.execute("SELECT COUNT(*) AS n FROM public.goal_active WHERE team_id = %s", (team_id,)).fetchone()["n"] == 0
    cleared_latest = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert cleared_latest["team"]["quota_total"] is None
    assert cleared_latest["team"]["goal_basis"] == "missing"
    # Historical snapshot still preserves its frozen $1.0M!
    still_hist = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-17")
    assert still_hist["team"]["quota_total"] == Decimal("1000000")

    # Regression #1a: non-owner with blank actor_email on historical as_of MUST fail closed (zero peer rep quotas leaked!)
    blank_viewer_reader = Reader(pg_conn, team_id, actor_role="viewer", actor_email=None)
    blank_hist = rp.run_quota_pacing(blank_viewer_reader, quarter="FY27 Q4", as_of="2026-11-17")
    assert all(r["quota"] is None for r in blank_hist["rows"] if r["scope"] == "rep")
    assert blank_hist["team"]["quota_total"] is None

    # Regression #1b: owner_emails multi-rep scope on historical as_of returns ONLY authorized subtree reps
    scoped_mgr_reader = Reader(
        pg_conn,
        team_id,
        actor_role="member",
        actor_email="mgr@live.test",
        row_scope={"owner_emails": ["maya@live.test"]},
    )
    scoped_hist = rp.run_quota_pacing(scoped_mgr_reader, quarter="FY27 Q4", as_of="2026-11-17")
    scoped_reps = {r["rep"]: r["quota"] for r in scoped_hist["rows"] if r["scope"] == "rep"}
    assert scoped_reps.get("maya@live.test") == Decimal("500000")
    assert scoped_reps.get("sam@live.test") is None

    # Regression #4a: run_coverage_dashboard_view with zero goals reports goal_basis='missing' (never 'matched_rep_sum')
    cleared_cov = rp.run_coverage_dashboard_view(reader, quarter="FY27 Q4", as_of="2026-11-18", config={"sample_goals": None})
    assert cleared_cov["team"]["goal_basis"] == "missing"
    assert cleared_cov["team"]["quota_total"] is None


# =============================================================================
# 2. Team-Only Pacing (0 Rep Quotas) + Positive / Negative Buffer Math
# =============================================================================


def test_pr2_team_only_pacing_and_buffer_reconciliation(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Buffer Co", timezone="America/Chicago")
    _set_sync_state(pg_conn, team_id, "hubspot.portal_id", "9002002")
    _set_sync_state(pg_conn, team_id, "hubspot.pipeline_id", "default")
    _set_sync_state(pg_conn, team_id, "hubspot.last_poll_at", "2026-11-18T18:00:00+00:00")
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
        (team_id,),
    )
    _seed_rep(pg_conn, team_id, email="maya@buf.test", name="Maya Lin", owner_id="o1")
    _seed_rep(pg_conn, team_id, email="sam@buf.test", name="Sam Patel", owner_id="o2")

    _seed_deal(
        pg_conn, team_id, hubspot_id="d_m_won", dealname="Maya Deal", amount=800_000,
        dealstage="Closed won", closedate=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
        owner_email="maya@buf.test", owner_id="o1",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_s_won", dealname="Sam Deal", amount=400_000,
        dealstage="Closed won", closedate=datetime(2026, 11, 12, 18, 0, tzinfo=UTC),
        owner_email="sam@buf.test", owner_id="o2",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_m_open", dealname="Maya Open", amount=1_200_000,
        dealstage="Negotiation", closedate=datetime(2026, 12, 20, 18, 0, tzinfo=UTC),
        owner_email="maya@buf.test", owner_id="o1",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="d_s_open", dealname="Sam Open", amount=800_000,
        dealstage="Proposal", closedate=datetime(2026, 12, 22, 18, 0, tzinfo=UTC),
        owner_email="sam@buf.test", owner_id="o2",
    )
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 11, 18, 18, 0, tzinfo=UTC), label="s1", capture_goals=False)

    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@buf.test")

    # Case A: $5M team target + 0 rep quotas
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000"))],
        actor_email="owner@buf.test",
    )
    pacing_a = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    team_row_a = next(r for r in pacing_a["rows"] if r["scope"] == "team")
    assert team_row_a["status"] == "ok"
    assert team_row_a["reason"] is None
    assert team_row_a["goal_basis"] == "explicit_team"
    assert team_row_a["quota"] == Decimal("5000000")
    assert team_row_a["closed_won"] == Decimal("1200000")
    assert team_row_a["attainment_pct"] == 24.0
    assert team_row_a["rep_quota_sum"] is None
    assert team_row_a["buffer_amount"] is None
    assert team_row_a["buffer_pct"] is None

    # Active deal-carrying reps render with actual closed_won and quota=None (never invented!)
    rep_rows_a = {r["rep"]: r for r in pacing_a["rows"] if r["scope"] == "rep"}
    assert rep_rows_a["maya@buf.test"]["closed_won"] == Decimal("800000")
    assert rep_rows_a["maya@buf.test"]["quota"] is None
    assert rep_rows_a["maya@buf.test"]["attainment"] is None
    assert rep_rows_a["sam@buf.test"]["closed_won"] == Decimal("400000")
    assert rep_rows_a["sam@buf.test"]["quota"] is None

    # Team deal lineage works cleanly even with 0 rep quotas
    lineage_a = rp.run_deal_lineage(reader, rep="team", quarter="FY27 Q4", as_of="2026-11-18")
    assert lineage_a["deals_total"] == Decimal("1200000")
    assert len(lineage_a["deals"]) == 2

    # Coverage + overview summary also pace cleanly against $5M
    pulse_a = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18")
    cov_a = pulse_a["sections"]["coverage"]
    assert cov_a["display_state"] == "ready"
    assert cov_a["team"]["quota_total"] == 5_000_000.0
    assert cov_a["team"]["closed_won_to_date"] == 1_200_000.0
    assert cov_a["team"]["open_pipeline"] == 2_000_000.0
    assert cov_a["team"]["remaining_quota"] == 3_800_000.0
    assert cov_a["team"]["goal_basis"] == "explicit_team"

    ov_a = rp_overview.summary(
        pulse_a["sections"]["historical_pacing"],
        cov_a,
        pulse_a["sections"]["sales_trends"],
        "2026-11-18",
        {},
    )
    assert ov_a["goal"]["goal_basis"] == "explicit_team"
    assert ov_a["goal"]["quota"] == Decimal("5000000")
    assert ov_a["goal"]["buffer_amount"] is None
    assert len(ov_a["reps"]) == 2
    assert all(r["quota"] is None for r in ov_a["reps"])

    # Case B: Positive buffer ($5M team vs $4.6M rep sum -> +$400K / +8.7%)
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@buf.test", amount=Decimal("2500000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@buf.test", amount=Decimal("2100000")),
        ],
        actor_email="owner@buf.test",
    )
    pacing_b = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert pacing_b["team"]["goal_basis"] == "explicit_team"
    assert pacing_b["team"]["quota_total"] == Decimal("5000000")
    assert pacing_b["team"]["rep_quota_sum"] == Decimal("4600000")
    assert pacing_b["team"]["buffer_amount"] == Decimal("400000")
    assert pacing_b["team"]["buffer_pct"] == 8.7

    cov_b = rp.run_coverage_dashboard_view(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert cov_b["team"]["rep_quota_sum"] == 4_600_000.0
    assert cov_b["team"]["buffer_amount"] == 400_000.0
    assert cov_b["team"]["buffer_pct"] == 8.7

    # Case C: Negative buffer ($4M team vs $4.6M rep sum -> -$600K / -13.0%)
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("4000000"))],
        actor_email="owner@buf.test",
    )
    pacing_c = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert pacing_c["team"]["quota_total"] == Decimal("4000000")
    assert pacing_c["team"]["rep_quota_sum"] == Decimal("4600000")
    assert pacing_c["team"]["buffer_amount"] == Decimal("-600000")
    assert pacing_c["team"]["buffer_pct"] == -13.0

    # Case D: Blank team target auto-sums additive rep quotas ($4.6M, buffer 0)
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=None)],
        actor_email="owner@buf.test",
    )
    pacing_d = rp.run_quota_pacing(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert pacing_d["team"]["goal_basis"] == "matched_rep_sum"
    assert pacing_d["team"]["quota_total"] == Decimal("4600000")
    assert pacing_d["team"]["rep_quota_sum"] == Decimal("4600000")
    assert pacing_d["team"]["buffer_amount"] == Decimal("0")
    assert pacing_d["team"]["buffer_pct"] == 0.0


# =============================================================================
# 3. Strict pipeline_id Isolation across ALL 4 Official Packages
# =============================================================================


def test_pr2_strict_pipeline_id_isolation_across_all_four_packages(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="MultiPipe Co", timezone="America/Chicago")
    _set_sync_state(pg_conn, team_id, "hubspot.portal_id", "9003003")
    _set_sync_state(pg_conn, team_id, "hubspot.pipeline_id", "pipe_default")
    _set_sync_state(pg_conn, team_id, "hubspot.last_poll_at", "2026-11-18T18:00:00+00:00")
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'pipe_default')",
        (team_id,),
    )
    _seed_rep(pg_conn, team_id, email="maya@mp.test", name="Maya Lin", owner_id="o1")

    # Deals on pipe_default, pipe_ent, and pipe_empty
    for pid, base_id, won_amt, open_amt in (
        ("pipe_default", "def", 200_000, 600_000),
        ("pipe_ent", "ent", 100_000, 350_000),
        ("pipe_empty", "emp", 50_000, 150_000),
    ):
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"{base_id}_w", dealname=f"{pid} Won", amount=won_amt,
            dealstage="Closed won", closedate=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
            owner_email="maya@mp.test", owner_id="o1", pipeline_id=pid,
        )
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"{base_id}_o", dealname=f"{pid} Open", amount=open_amt,
            dealstage="Proposal", closedate=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
            owner_email="maya@mp.test", owner_id="o1", pipeline_id=pid,
        )
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"{base_id}_q1", dealname=f"{pid} Q1", amount=400_000,
            dealstage="Qualified", closedate=datetime(2027, 3, 15, 18, 0, tzinfo=UTC),
            owner_email="maya@mp.test", owner_id="o1", pipeline_id=pid,
        )
        # Historical FY27 Q1/Q2 closed deals so ml_forecast calibrates cleanly per pipeline
        for h_idx in range(1, 6):
            _seed_deal(
                pg_conn, team_id, hubspot_id=f"{base_id}_hist_{h_idx}", dealname=f"{pid} Hist {h_idx}",
                amount=100_000,
                dealstage="Closed won" if h_idx <= 3 else "Closed lost",
                closedate=datetime(2026, 4 + (h_idx % 2), 10 + h_idx, 18, 0, tzinfo=UTC),
                createdate=datetime(2026, 2, 5, 18, 0, tzinfo=UTC),
                owner_email="maya@mp.test", owner_id="o1", pipeline_id=pid,
            )
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 11, 18, 18, 0, tzinfo=UTC), label="s1", capture_goals=False)

    # Seed NULL legacy default + exact pipe_default + exact pipe_ent goals
    save_goals_slice(
        pg_conn,
        team_id,
        [
            # NULL fallback (default pipeline ONLY)
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id=None, amount=Decimal("800000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@mp.test", pipeline_id=None, amount=Decimal("350000")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", pipeline_id=None, amount=Decimal("900000")),
            # Exact pipe_default (must beat NULL without summing!)
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id="pipe_default", amount=Decimal("1000000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@mp.test", pipeline_id="pipe_default", amount=Decimal("400000")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", pipeline_id="pipe_default", amount=Decimal("1200000")),
            # Exact pipe_ent (strictly isolated!)
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id="pipe_ent", amount=Decimal("500000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@mp.test", pipeline_id="pipe_ent", amount=Decimal("300000")),
            GoalSliceChange(period="FY28 Q1", dimension_type="team", dimension_value="team", pipeline_id="pipe_ent", amount=Decimal("600000")),
        ],
        actor_email="owner@mp.test",
    )

    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@mp.test")

    # 1) engine_helpers.load_active_goals_for_period
    def_reps, def_team = load_active_goals_for_period(reader, period="FY27 Q4", pipeline_id="pipe_default")
    assert def_team == Decimal("1000000")
    assert def_reps == {"maya@mp.test": Decimal("400000")}

    ent_reps, ent_team = load_active_goals_for_period(reader, period="FY27 Q4", pipeline_id="pipe_ent")
    assert ent_team == Decimal("500000")
    assert ent_reps == {"maya@mp.test": Decimal("300000")}

    emp_reps, emp_team = load_active_goals_for_period(reader, period="FY27 Q4", pipeline_id="pipe_empty")
    assert emp_team is None
    assert emp_reps == {}

    # 2) revenue_pulse (pacing, coverage, forward_coverage)
    rp_def = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18", config={"pipeline": "pipe_default"})
    assert rp_def["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal("1000000")
    assert next(r for r in rp_def["sections"]["quota_pacing"]["rows"] if r["rep"] == "maya@mp.test")["quota"] == Decimal("400000")
    assert rp_def["sections"]["coverage"]["team"]["quota_total"] == 1_000_000.0
    assert rp_def["sections"]["forward_coverage"]["summary"]["target_goal"] == Decimal("1200000")

    rp_ent = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18", config={"pipeline": "pipe_ent"})
    assert rp_ent["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal("500000")
    assert next(r for r in rp_ent["sections"]["quota_pacing"]["rows"] if r["rep"] == "maya@mp.test")["quota"] == Decimal("300000")
    assert rp_ent["sections"]["coverage"]["team"]["quota_total"] == 500_000.0
    assert rp_ent["sections"]["forward_coverage"]["summary"]["target_goal"] == Decimal("600000")

    rp_emp = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18", config={"pipeline": "pipe_empty"})
    assert rp_emp["sections"]["quota_pacing"]["team"]["quota_total"] is None
    assert rp_emp["sections"]["forward_coverage"]["summary"]["target_goal"] is None

    # 3) ml_forecast
    ml_def = compute_ml_forecast(reader, config={"pipeline": "pipe_default", "backtest_quarters": 0}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    ml_ent = compute_ml_forecast(reader, config={"pipeline": "pipe_ent", "backtest_quarters": 0}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    ml_emp = compute_ml_forecast(reader, config={"pipeline": "pipe_empty", "backtest_quarters": 0}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert _output_rows(ml_def, "forecast_summary")[0]["quota_plan"] == 1_000_000.0
    assert _output_rows(ml_ent, "forecast_summary")[0]["quota_plan"] == 500_000.0
    assert _output_rows(ml_emp, "forecast_summary")[0]["quota_plan"] is None

    # 4) human_forecast & forecast_call
    hf_def = compute_human_forecast(reader, config={"pipeline": "pipe_default"}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    hf_ent = compute_human_forecast(reader, config={"pipeline": "pipe_ent"}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    hf_emp = compute_human_forecast(reader, config={"pipeline": "pipe_empty"}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert _output_rows(hf_def, "rollup_summary")[0]["quota"] == 1_000_000.0
    assert _output_rows(hf_ent, "rollup_summary")[0]["quota"] == 500_000.0
    assert _output_rows(hf_emp, "rollup_summary")[0]["quota"] == 0.0

    fc_def = compute_forecast_call(reader, config={"pipeline": "pipe_default"}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    fc_ent = compute_forecast_call(reader, config={"pipeline": "pipe_ent"}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert _output_rows(fc_def, "call_brief")[0]["quota"] == 1_000_000.0
    assert _output_rows(fc_ent, "call_brief")[0]["quota"] == 500_000.0

    # Clear exact pipe_default goals -> pipe_default cleanly falls back to NULL ($800k / $350k),
    # while pipe_ent stays $500k/$300k and pipe_empty stays None!
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id="pipe_default", amount=None),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@mp.test", pipeline_id="pipe_default", amount=None),
        ],
        actor_email="owner@mp.test",
    )
    fb_reps, fb_team = load_active_goals_for_period(reader, period="FY27 Q4", pipeline_id="pipe_default")
    assert fb_team == Decimal("800000")
    assert fb_reps == {"maya@mp.test": Decimal("350000")}
    assert load_active_goals_for_period(reader, period="FY27 Q4", pipeline_id="pipe_empty") == ({}, None)


# =============================================================================
# 4. Org Hierarchy Overrides, Non-Double-Counting Auto-Sum, Scoped Manager Fix
# =============================================================================


def test_pr2_hierarchy_overrides_auto_sum_and_scoped_manager(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Hier Co", timezone="America/Chicago")
    _set_sync_state(pg_conn, team_id, "hubspot.portal_id", "9004004")
    _set_sync_state(pg_conn, team_id, "hubspot.pipeline_id", "default")
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
        (team_id,),
    )

    reps_spec = [
        ("maya@hier.test", "Maya", "o1", 300_000),
        ("sam@hier.test", "Sam", "o2", 250_000),
        ("jo@hier.test", "Jo", "o3", 200_000),
        ("priya@hier.test", "Priya", "o4", 150_000),
        ("marcus@hier.test", "Marcus", "o5", 100_000),
    ]
    for idx, (em, nm, oid, amt) in enumerate(reps_spec, start=1):
        _seed_rep(pg_conn, team_id, email=em, name=nm, owner_id=oid)
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"hw_{idx}", dealname=f"{nm} Win", amount=amt,
            dealstage="Closed won", closedate=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
            owner_email=em, owner_id=oid,
        )
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"ho_{idx}", dealname=f"{nm} Open", amount=amt * 2,
            dealstage="Negotiation", closedate=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
            owner_email=em, owner_id=oid,
        )

    # 4-layer hierarchy: cro -> {east_mgr -> [maya, sam], west_mgr -> [west_dir -> [jo, priya], marcus]}
    prog_id = uuid4()
    pg_conn.execute(
        """
        INSERT INTO public.forecast_programs (team_id, program_id, slug, title, pipeline_id, timezone)
        VALUES (%s, %s, 'default', 'Global Sales', 'default', 'America/Chicago')
        """,
        (team_id, prog_id),
    )
    node_ids = {
        k: uuid4()
        for k in ("cro", "east_mgr", "west_mgr", "west_dir", "maya", "sam", "jo", "priya", "marcus")
    }
    nodes_seed = [
        ("cro", None, 0, "CRO", "rollup", "Alex CRO", "cro@hier.test"),
        ("east_mgr", "cro", 1, "VP East", "rollup", "East VP", "east.mgr@hier.test"),
        ("west_mgr", "cro", 1, "VP West", "rollup", "West VP", "west.mgr@hier.test"),
        ("west_dir", "west_mgr", 2, "Dir West", "rollup", "West Dir", "west.dir@hier.test"),
        ("maya", "east_mgr", 2, "AE", "rep", "Maya", "maya@hier.test"),
        ("sam", "east_mgr", 2, "AE", "rep", "Sam", "sam@hier.test"),
        ("jo", "west_dir", 3, "AE", "rep", "Jo", "jo@hier.test"),
        ("priya", "west_dir", 3, "AE", "rep", "Priya", "priya@hier.test"),
        ("marcus", "west_mgr", 2, "AE", "rep", "Marcus", "marcus@hier.test"),
    ]
    for nk, pk, depth, label, ntype, dname, em in nodes_seed:
        pg_conn.execute(
            """
            INSERT INTO public.forecast_hierarchy_nodes (
                team_id, program_id, node_id, node_key, parent_node_id,
                layer_depth, layer_label, node_type, display_name, owner_email
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (team_id, prog_id, node_ids[nk], nk, node_ids[pk] if pk else None, depth, label, ntype, dname, em),
        )

    hkey = hierarchy_dimension_key("default")
    save_goals_slice(
        pg_conn,
        team_id,
        [
            # Org target $5.0M
            GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000")),
            # Manager overrides: east_mgr = $2.5M, west_dir = $1.5M (west_mgr intentionally blank -> auto-sums $1.5M + $600k = $2.1M)
            GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="east_mgr", amount=Decimal("2500000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="west_dir", amount=Decimal("1500000")),
            # Rep quotas: raw rep sum = $1.1M + $1.1M + $700k + $600k + $600k = $4.1M
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@hier.test", amount=Decimal("1100000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@hier.test", amount=Decimal("1100000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="jo@hier.test", amount=Decimal("700000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="priya@hier.test", amount=Decimal("600000")),
            GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="marcus@hier.test", amount=Decimal("600000")),
        ],
        actor_email="owner@hier.test",
    )

    # 1) Owner Org view in human_forecast & forecast_call
    owner_reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@hier.test")
    hf_org = compute_human_forecast(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    summary = _output_rows(hf_org, "rollup_summary")[0]
    assert summary["quota"] == 5_000_000.0
    assert summary["goal_basis"] == "explicit_team"
    assert summary["manager_rollup_total"] == 4_600_000.0
    assert summary["raw_rep_quota_total"] == 4_100_000.0
    assert summary["org_buffer"] == 400_000.0
    assert summary["org_buffer_pct"] == 8.7

    by_node = {r["node_key"]: r for r in _output_rows(hf_org, "hierarchy_rollup")}
    assert by_node["east_mgr"]["quota"] == 2_500_000.0
    assert by_node["east_mgr"]["quota_basis"] == "explicit_node"
    assert by_node["east_mgr"]["children_quota_sum"] == 2_200_000.0
    assert by_node["east_mgr"]["quota_buffer"] == 300_000.0

    assert by_node["west_dir"]["quota"] == 1_500_000.0
    assert by_node["west_dir"]["quota_basis"] == "explicit_node"
    assert by_node["west_dir"]["children_quota_sum"] == 1_300_000.0
    assert by_node["west_dir"]["quota_buffer"] == 200_000.0

    # west_mgr MUST equal $1.5M (west_dir effective) + $600k (marcus) = $2.1M (zero double-counting!)
    assert by_node["west_mgr"]["quota"] == 2_100_000.0
    assert by_node["west_mgr"]["quota_basis"] == "children_rollup"
    assert by_node["west_mgr"]["children_quota_sum"] == 2_100_000.0
    assert by_node["west_mgr"]["quota_buffer"] is None

    assert by_node["cro"]["quota"] == 5_000_000.0
    assert by_node["cro"]["quota_basis"] == "explicit_team"
    assert by_node["cro"]["children_quota_sum"] == 4_600_000.0
    assert by_node["cro"]["quota_buffer"] == 400_000.0

    fc_org = compute_forecast_call(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    brief = _output_rows(fc_org, "call_brief")[0]
    assert brief["quota"] == 5_000_000.0
    assert brief["goal_basis"] == "explicit_team"
    assert brief["manager_rollup_total"] == 4_600_000.0
    assert brief["raw_rep_quota_total"] == 4_100_000.0
    assert brief["org_buffer"] == 400_000.0
    assert brief["org_buffer_pct"] == 8.7

    # 2) Scoped Manager view (east.mgr@hier.test): sees east_mgr override + direct reports Maya & Sam ONLY!
    mgr_reader = Reader(
        pg_conn,
        team_id,
        actor_role="member",
        actor_email="east.mgr@hier.test",
        row_scope={"owner_email": "east.mgr@hier.test"},
    )
    hf_mgr = compute_human_forecast(
        mgr_reader,
        params={"period": "FY27 Q4"},
        row_scope={"owner_email": "east.mgr@hier.test"},
        as_of="2026-11-18",
    )
    mgr_summary = _output_rows(hf_mgr, "rollup_summary")[0]
    assert mgr_summary["actor_scope_tier"] == "manager"
    # Org $5.0M MUST NOT overwrite east_mgr's $2.5M!
    assert mgr_summary["quota"] == 2_500_000.0
    assert mgr_summary["goal_basis"] == "explicit_node"
    assert mgr_summary["manager_rollup_total"] == 2_200_000.0
    assert mgr_summary["org_buffer"] == 300_000.0

    mgr_nodes = {r["node_key"]: r for r in _output_rows(hf_mgr, "hierarchy_rollup")}
    assert set(mgr_nodes.keys()) == {"east_mgr", "maya", "sam"}
    assert mgr_nodes["east_mgr"]["quota"] == 2_500_000.0
    assert mgr_nodes["maya"]["quota"] == 1_100_000.0
    assert mgr_nodes["sam"]["quota"] == 1_100_000.0

    # 3) Unscoped non-owner viewer (maya@hier.test, row_scope={}): F-12 strictly scopes non-owners
    #    to their own hierarchy node + downward subtree (NEVER org tier, ZERO peer nodes/rationales)!
    unscoped_viewer = Reader(pg_conn, team_id, actor_role="viewer", actor_email="maya@hier.test")
    hf_unscoped = compute_human_forecast(unscoped_viewer, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    unscoped_summary = _output_rows(hf_unscoped, "rollup_summary")[0]
    assert unscoped_summary["actor_scope_tier"] == "rep"
    unscoped_nodes = {r["node_key"]: r for r in _output_rows(hf_unscoped, "hierarchy_rollup")}
    assert set(unscoped_nodes.keys()) == {"maya"}
    assert unscoped_nodes["maya"]["quota"] == 1_100_000.0

    # 4) Clear explicit org team target -> auto-sums cleanly to manager rollup ($4.6M), never double-counting!
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=None)],
        actor_email="owner@hier.test",
    )
    hf_auto = compute_human_forecast(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    auto_summary = _output_rows(hf_auto, "rollup_summary")[0]
    assert auto_summary["quota"] == 4_600_000.0
    assert auto_summary["goal_basis"] == "manager_rollup"
    assert auto_summary["manager_rollup_total"] == 4_600_000.0
    assert auto_summary["raw_rep_quota_total"] == 4_100_000.0
    assert auto_summary["org_buffer"] is None

    # 5) Multi-root hierarchy (no synthetic CRO root):
    # - With explicit org target $5.0M -> manager_rollup_total = $4.6M, org_buffer = +$400K
    # - With unset org target -> goal_basis = 'manager_rollup', org_buffer = None, org_buffer_pct = None!
    pg_conn.execute(
        "UPDATE public.forecast_hierarchy_nodes SET parent_node_id = NULL WHERE team_id = %s AND node_key IN ('east_mgr', 'west_mgr')",
        (team_id,),
    )
    pg_conn.execute(
        "DELETE FROM public.forecast_hierarchy_nodes WHERE team_id = %s AND node_key = 'cro'",
        (team_id,),
    )
    # Regression #2: Multi-root with UNSET org team target MUST report manager_rollup & org_buffer=None (never explicit_node / 0.0!)
    hf_multi_unset = compute_human_forecast(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    multi_unset = _output_rows(hf_multi_unset, "rollup_summary")[0]
    assert multi_unset["quota"] == 4_600_000.0
    assert multi_unset["goal_basis"] == "manager_rollup"
    assert multi_unset["manager_rollup_total"] == 4_600_000.0
    assert multi_unset["org_buffer"] is None
    assert multi_unset["org_buffer_pct"] is None

    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000"))],
        actor_email="owner@hier.test",
    )
    hf_multi = compute_human_forecast(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    multi_summary = _output_rows(hf_multi, "rollup_summary")[0]
    assert multi_summary["quota"] == 5_000_000.0
    assert multi_summary["manager_rollup_total"] == 4_600_000.0
    assert multi_summary["org_buffer"] == 400_000.0

    # Regression #3: Mixed-case node_key (e.g. 'VP_East' in hierarchy matched against lowercase stored override 'vp_east')
    pg_conn.execute(
        "UPDATE public.forecast_hierarchy_nodes SET node_key = 'VP_East' WHERE team_id = %s AND node_key = 'east_mgr'",
        (team_id,),
    )
    save_goals_slice(
        pg_conn,
        team_id,
        [
            GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="east_mgr", amount=None),
            GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="vp_east", amount=Decimal("2600000")),
        ],
        actor_email="owner@hier.test",
    )
    hf_mixed = compute_human_forecast(owner_reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    mixed_nodes = {r["node_key"]: r for r in _output_rows(hf_mixed, "hierarchy_rollup")}
    assert mixed_nodes["VP_East"]["quota"] == 2_600_000.0
    assert mixed_nodes["VP_East"]["quota_basis"] == "explicit_node"
    assert mixed_nodes["VP_East"]["quota_buffer"] == 400_000.0


# =============================================================================
# 5. Canonical workspaces.timezone across ALL 4 Engines (Asia/Tokyo vs Chicago)
# =============================================================================


def test_pr2_canonical_workspace_timezone_across_all_four_engines(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Tokyo Co", timezone="Asia/Tokyo")
    _set_sync_state(pg_conn, team_id, "hubspot.portal_id", "9005005")
    _set_sync_state(pg_conn, team_id, "hubspot.pipeline_id", "default")
    _set_sync_state(pg_conn, team_id, "hubspot.last_poll_at", "2026-11-18T02:00:00+00:00")
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
        (team_id,),
    )
    _seed_rep(pg_conn, team_id, email="kenji@tokyo.test", name="Kenji Sato", owner_id="o1")

    # 2026-10-31T16:00:00Z = 2026-10-31 11:00 America/Chicago (FY27 Q3)
    #                     = 2026-11-01 01:00 Asia/Tokyo      (FY27 Q4!)
    _seed_deal(
        pg_conn, team_id, hubspot_id="tz_win_1", dealname="Midnight Tokyo Win", amount=250_000,
        dealstage="Closed won", closedate=datetime(2026, 10, 31, 16, 0, tzinfo=UTC),
        owner_email="kenji@tokyo.test", owner_id="o1",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="tz_open_1", dealname="Tokyo Open", amount=400_000,
        dealstage="Proposal", closedate=datetime(2026, 12, 15, 2, 0, tzinfo=UTC),
        owner_email="kenji@tokyo.test", owner_id="o1",
    )
    # Historical FY27 Q1 closed deals so ml_forecast runs full status='ok' calibration (leaving Q3 at $0!)
    for h_idx in range(1, 6):
        _seed_deal(
            pg_conn, team_id, hubspot_id=f"tz_hist_{h_idx}", dealname=f"Tokyo Hist {h_idx}",
            amount=100_000,
            dealstage="Closed won" if h_idx <= 3 else "Closed lost",
            closedate=datetime(2026, 3, 10 + h_idx, 2, 0, tzinfo=UTC),
            createdate=datetime(2026, 2, 2, 2, 0, tzinfo=UTC),
            owner_email="kenji@tokyo.test", owner_id="o1",
        )
    save_goals_slice(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("1000000"))],
        actor_email="owner@tokyo.test",
    )
    _seed_snapshot_from_deals(pg_conn, team_id, taken_at=datetime(2026, 11, 18, 2, 0, tzinfo=UTC), label="tok_s1")

    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@tokyo.test")

    # ABI v_deals baseline agrees: FY27 Q4!
    v_row = execute_query(
        reader,
        "SELECT fiscal_quarter, fiscal_month FROM v_deals WHERE hubspot_id = 'tz_win_1'",
        require_read_only=False,
    ).rows[0]
    assert v_row["fiscal_quarter"] == "FY27 Q4"
    assert v_row["fiscal_month"] == "FY27 Nov"

    # 1) revenue_pulse (pacing, coverage, sales_trends, historical_pacing)
    pulse = rp.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert pulse["timezone"] == "Asia/Tokyo"
    assert pulse["sections"]["quota_pacing"]["team"]["closed_won"] == Decimal("250000")
    assert pulse["sections"]["coverage"]["team"]["closed_won_to_date"] == 250_000.0
    trends_by_q = {r["quarter"]: r["won_amount"] for r in pulse["sections"]["sales_trends"]["rows"]}
    assert trends_by_q.get("FY27 Q4") == Decimal("250000")
    assert trends_by_q.get("FY27 Q3", Decimal(0)) == Decimal(0)

    # 2) ml_forecast
    ml_res = compute_ml_forecast(reader, config={"backtest_quarters": 0}, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert ml_res["diagnostics"]["timezone"] == "Asia/Tokyo"
    assert _output_rows(ml_res, "forecast_summary")[0]["closed_won_qtd"] == 250_000.0

    # 3) human_forecast
    hf_res = compute_human_forecast(reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert _output_rows(hf_res, "rollup_summary")[0]["timezone"] == "Asia/Tokyo"
    assert _output_rows(hf_res, "rollup_summary")[0]["closed_won_qtd"] == 250_000.0

    # 4) forecast_call
    fc_res = compute_forecast_call(reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    assert _output_rows(fc_res, "call_brief")[0]["closed_won_qtd"] == 250_000.0

    # Regression #4b: cadence.build_schedule_layers honors active workspace timezone when program.timezone is unset
    from packages.sales_forecast.engine.cadence import build_schedule_layers

    from forkops_core.time import use_workspace_timezone

    with use_workspace_timezone("Asia/Tokyo"):
        layers = build_schedule_layers(
            program={"default_layer_offset_hours": 24, "business_days_only": True},
            hierarchy_rows=[{"layer_depth": 0, "layer_label": "CRO"}],
            final_due_at=datetime(2026, 11, 18, 8, 0, tzinfo=UTC),  # 17:00 JST
        )
    assert layers[0]["time_label"] == "5 PM JST"
    assert layers[0]["due_time_local"] == "17:00"


# =============================================================================
# 6. P0 Workspace-Wide Viewer Seam (workspace_inspect.resolve_workspace_scope)
# =============================================================================


def test_pr2_workspace_wide_viewer_seam_for_get_goals_stays_fail_closed(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    ws_viewer_uid = uuid4()
    revoked_viewer_uid = uuid4()
    outsider_viewer_uid = uuid4()
    scoped_viewer_uid = uuid4()

    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS public.workspace_memberships (
                    team_id uuid NOT NULL,
                    user_id uuid NOT NULL,
                    role text NOT NULL CHECK (role IN ('owner', 'member', 'viewer')),
                    PRIMARY KEY (team_id, user_id)
                )
                """
            )

            store = Store(conn, team_id)
            store.ensure_workspace(name="WS Viewer Co", timezone="America/Chicago")
            _seed_rep(conn, team_id, email="maya@wsv.test", name="Maya Lin", owner_id="o1")
            _seed_rep(conn, team_id, email="sam@wsv.test", name="Sam Patel", owner_id="o2")

            save_goals_slice(
                conn,
                team_id,
                [
                    GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("2000000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@wsv.test", amount=Decimal("600000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@wsv.test", amount=Decimal("500000")),
                    GoalSliceChange(
                        period="FY27 Q4",
                        dimension_type="custom",
                        dimension_key=hierarchy_dimension_key("default"),
                        dimension_value="east_mgr",
                        amount=Decimal("1200000"),
                    ),
                ],
                actor_email="owner@wsv.test",
            )

            # Workspace-wide viewer: active workspace_memberships(role='viewer') and ZERO package_members rows
            conn.execute(
                "INSERT INTO public.workspace_memberships (team_id, user_id, role) VALUES (%s, %s, 'viewer')",
                (team_id, ws_viewer_uid),
            )
            # Revoked package viewer: ALSO has workspace_memberships(role='viewer'), PLUS a revoked package_members row
            conn.execute(
                "INSERT INTO public.workspace_memberships (team_id, user_id, role) VALUES (%s, %s, 'viewer')",
                (team_id, revoked_viewer_uid),
            )
            access = PackageAccessStore(conn, team_id)
            access.grant_member(
                package_name="private_fork",
                email="revoked@wsv.test",
                role="viewer",
                row_scope={"owner_email": "sam@wsv.test"},
                granted_by="owner@wsv.test",
                user_id=revoked_viewer_uid,
            )
            access.revoke_member(package_name="private_fork", email="revoked@wsv.test")

            # Scoped package viewer: active package_members row with owner_email scope (distinct email from ws_viewer!)
            conn.execute(
                "INSERT INTO public.workspace_memberships (team_id, user_id, role) VALUES (%s, %s, 'viewer')",
                (team_id, scoped_viewer_uid),
            )
            access.grant_member(
                package_name="sales_analytics",
                email="sam@wsv.test",
                role="viewer",
                row_scope={"owner_email": "sam@wsv.test"},
                granted_by="owner@wsv.test",
                user_id=scoped_viewer_uid,
            )

        # A) Workspace-wide viewer: get_goals succeeds with strict Member Quota Visibility (team + own rep ONLY!)
        ws_viewer_server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id,
                actor_role="viewer",
                actor_email="maya@wsv.test",
                actor_user_id=ws_viewer_uid,
                pool=pool,
            )
        )
        ws_goals = _call_tool(ws_viewer_server, "get_goals").structured_content["goals"]
        assert [(g["dimension_type"], g["dimension_value"]) for g in ws_goals] == [
            ("rep", "maya@wsv.test"),
            ("team", "team"),
        ]
        # inspect_workspace & set_goals remain strictly fail-closed!
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call_tool(ws_viewer_server, "inspect_workspace")
        with pytest.raises(Exception, match="capability|owner|read-only|Access"):
            _call_tool(
                ws_viewer_server,
                "set_goals",
                {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": "1000000"}]},
            )

        # B) Revoked package viewer MUST fail closed even when workspace_memberships exists!
        revoked_server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id,
                actor_role="viewer",
                actor_email="revoked@wsv.test",
                actor_user_id=revoked_viewer_uid,
                pool=pool,
            )
        )
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call_tool(revoked_server, "get_goals")
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call_tool(revoked_server, "inspect_workspace")

        # C) Scoped package viewer preserves strict rep-only row_scope (never widened to team!)
        scoped_server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id,
                actor_role="viewer",
                actor_email="sam@wsv.test",
                actor_user_id=scoped_viewer_uid,
                pool=pool,
            )
        )
        scoped_goals = _call_tool(scoped_server, "get_goals").structured_content["goals"]
        assert [(g["dimension_type"], g["dimension_value"]) for g in scoped_goals] == [("rep", "sam@wsv.test")]

        # D) Outsider viewer (no package_members AND no workspace_memberships) fails closed!
        outsider_server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id,
                actor_role="viewer",
                actor_email="outsider@wsv.test",
                actor_user_id=outsider_viewer_uid,
                pool=pool,
            )
        )
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call_tool(outsider_server, "get_goals")
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DROP TABLE IF EXISTS public.workspace_memberships")
        pool.close()
