"""PostgreSQL integration & parity tests for Slice 2 (AC-PLT-41): Bitemporal Readers.

Verifies:
  1. `forkops_query.v_deal_stage_history` reads `public.deal_versions` first — collapsing
     consecutive non-stage edits (amount changes & backfill->live handoffs) into single
     contiguous stage visits, preserving soft-deleted deals' prior stage dwell, enforcing
     Viewer `row_scope`, and falling back seamlessly to `deal_property_history` when a
     workspace has 0 rows in `deal_versions`.
  2. `Reader` bitemporal primitives (`has_deal_versions`, `live_tracking_since`,
     `earliest_deal_version_at`, `deal_versions_as_of`, `deal_created_at_map`,
     `earliest_history_at`, and `deal_history_stream` derived from `deal_versions`).
  3. `revenue_pulse` (`run_pipeline_movement`, `run_coverage_dashboard_view`,
     `run_revenue_pulse` Q+1 Forward Coverage, and `_timeline_day_book` Viewer `row_scope`
     & pre-history `None` honesty) reading `public.deal_versions` without daily snapshots,
     preserving soft-deleted deals in historical opening books.
  4. `ml_forecast` `compute_model_backtest` reading `public.deal_versions` (`basis = 'deal_timeline'`)
     when no daily snapshot exists for a prior quarter checkpoint.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb

from forkops_core.auth import LocalSingleTenantAuthProvider
from forkops_core.db import ConnectionPool, Reader, execute_query
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols import ActorContext


def _pulse_adapter():
    return import_official_engine("sales_analytics", "pulse_adapter")


def _ml_backtest():
    return import_official_engine("sales_forecast", "backtest")


def test_v_deal_stage_history_reads_deal_versions_with_collapsing_soft_deletes_and_legacy_fallback(
    pg_database_url: str,
):
    team_dv = uuid4()
    team_legacy = uuid4()
    pool = ConnectionPool(pg_database_url)
    provider = LocalSingleTenantAuthProvider(database_url=pg_database_url, pool=pool)

    t1 = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    t3 = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
    t4 = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
    t_del = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)

    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO public.workspaces (team_id, name, timezone)
                VALUES (%s, 'Bitemporal Stage Co', 'America/Chicago'),
                       (%s, 'Legacy Stage Co', 'America/Chicago')
                """,
                (team_dv, team_legacy),
            )
            for tid in (team_dv, team_legacy):
                conn.execute(
                    """
                    INSERT INTO public.pipeline_stages
                      (team_id, pipeline_id, stage_id, stage_label, display_order, stage_class, is_default_pipeline)
                    VALUES
                      (%s, 'default', 'discovery', 'Discovery', 1, 'open', true),
                      (%s, 'default', 'proposal', 'Proposal', 2, 'open', true),
                      (%s, 'default', 'closedwon', 'Closed won', 3, 'closed_won', true)
                    """,
                    (tid, tid, tid),
                )
                conn.execute(
                    """
                    INSERT INTO public.reps (team_id, email, hubspot_owner_id, name)
                    VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen'),
                           (%s, 'sam@co.test', 'o2', 'Sam Lee')
                    """,
                    (tid, tid),
                )

            # Workspace A (deal_versions):
            # - d1: backfill discovery [t1,t2) $40k -> live discovery [t2,t3) $55k (MUST collapse to [t1,t3)!)
            #       -> live proposal [t3,t4) $55k -> live closedwon [t4,NULL) $60k
            # - d2: live discovery [t2,t3) $30k -> live proposal [t3,t_del) $30k -> soft-deleted [t_del,NULL)
            #       (Notice d2 is NOT in public.deals at all — must still retain prior stage dwell!)
            conn.execute(
                """
                INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, dealstage_id, dealstage, pipeline_id, owner_email, segment)
                VALUES (%s, 'd1', 'Acme Platform', 60000, 'closedwon', 'Closed won', 'default', 'maya@co.test', 'Enterprise')
                """,
                (team_dv,),
            )
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to, recorded_at,
                  is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, owner_email, segment
                ) VALUES
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'backfill', 'Acme Platform', 'default', 'discovery', 'Discovery', 40000, 40000, 'maya@co.test', 'Enterprise'),
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live',     'Acme Platform', 'default', 'discovery', 'Discovery', 55000, 55000, 'maya@co.test', 'Enterprise'),
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live',     'Acme Platform', 'default', 'proposal',  'Proposal',  55000, 55000, 'maya@co.test', 'Enterprise'),
                  (%s, 'hubspot', 'd1', %s, NULL, %s, false, 'live',   'Acme Platform', 'default', 'closedwon', 'Closed won', 60000, 60000, 'maya@co.test', 'Enterprise'),
                  (%s, 'hubspot', 'd2', %s, %s, %s, false, 'live',     'Deleted Deal',  'default', 'discovery', 'Discovery', 30000, 30000, 'sam@co.test', 'Mid-Market'),
                  (%s, 'hubspot', 'd2', %s, %s, %s, false, 'live',     'Deleted Deal',  'default', 'proposal',  'Proposal',  30000, 30000, 'sam@co.test', 'Mid-Market'),
                  (%s, 'hubspot', 'd2', %s, NULL, %s, true, 'live',    'Deleted Deal',  'default', 'proposal',  'Proposal',  30000, 30000, 'sam@co.test', 'Mid-Market')
                """,
                (
                    team_dv, t1, t2, t2,
                    team_dv, t2, t3, t2,
                    team_dv, t3, t4, t3,
                    team_dv, t4, t4,
                    team_dv, t2, t3, t2,
                    team_dv, t3, t_del, t3,
                    team_dv, t_del, t_del,
                ),
            )

            # Workspace B (0 deal_versions rows): legacy deal_property_history fallback
            conn.execute(
                """
                INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, dealstage_id, dealstage, pipeline_id, owner_email, segment)
                VALUES (%s, 'leg1', 'Legacy Deal', 25000, 'proposal', 'Proposal', 'default', 'maya@co.test', 'SMB')
                """,
                (team_legacy,),
            )
            conn.execute(
                """
                INSERT INTO public.deal_property_history (team_id, hubspot_id, property_name, value, observed_at)
                VALUES (%s, 'leg1', 'dealstage', 'discovery', %s),
                       (%s, 'leg1', 'dealstage', 'proposal', %s)
                """,
                (team_legacy, t2, team_legacy, t3),
            )

        # 1. Owner on Workspace A sees collapsed d1 visits + preserved d2 visits (prior to soft-delete)
        owner_dv = ActorContext(team_id=team_dv, actor_role="owner", actor_email="owner@co.test")
        with provider.open_reader(owner_dv) as r:
            res = execute_query(
                r,
                """
                SELECT hubspot_id, dealname, effective_amount, owner_email, owner_name,
                       stage_id, stage_label, display_order, stage_class,
                       entered_at, exited_at, days_in_stage, is_current_stage, reached_closed_won
                FROM v_deal_stage_history
                ORDER BY hubspot_id, entered_at
                """,
            )
            assert res.row_count == 5
            d1_rows = [row for row in res.rows if row["hubspot_id"] == "d1"]
            assert len(d1_rows) == 3  # discovery collapsed from 2 rows into 1!
            assert d1_rows[0]["stage_id"] == "discovery"
            assert d1_rows[0]["days_in_stage"] == 39.0
            assert d1_rows[0]["is_current_stage"] is False
            assert d1_rows[0]["reached_closed_won"] is True
            assert d1_rows[0]["effective_amount"] == 60000.0
            assert d1_rows[0]["owner_name"] == "Maya Chen"

            assert d1_rows[1]["stage_id"] == "proposal"
            assert d1_rows[1]["days_in_stage"] == 15.0
            assert d1_rows[1]["is_current_stage"] is False
            assert d1_rows[1]["reached_closed_won"] is True

            assert d1_rows[2]["stage_id"] == "closedwon"
            assert d1_rows[2]["exited_at"] is None
            assert d1_rows[2]["days_in_stage"] is None
            assert d1_rows[2]["is_current_stage"] is True
            assert d1_rows[2]["reached_closed_won"] is True

            # Soft-deleted deal d2 retains its 2 pre-deletion visits with is_current_stage=False
            d2_rows = [row for row in res.rows if row["hubspot_id"] == "d2"]
            assert len(d2_rows) == 2
            assert d2_rows[0]["dealname"] == "Deleted Deal"
            assert d2_rows[0]["stage_id"] == "discovery"
            assert d2_rows[0]["days_in_stage"] == 9.0
            assert d2_rows[0]["is_current_stage"] is False
            assert d2_rows[0]["reached_closed_won"] is False

            assert d2_rows[1]["stage_id"] == "proposal"
            assert d2_rows[1]["days_in_stage"] == 10.0
            assert d2_rows[1]["is_current_stage"] is False
            assert d2_rows[1]["reached_closed_won"] is False

        # 2. Viewer row_scope isolates d2 (Sam) and hides d1 (Maya)
        sam_viewer = ActorContext(
            team_id=team_dv,
            actor_role="viewer",
            actor_email="sam@co.test",
            row_scope={"owner_email": "sam@co.test"},
        )
        with provider.open_reader(sam_viewer) as r:
            scoped = execute_query(r, "SELECT DISTINCT hubspot_id FROM v_deal_stage_history").rows
            assert scoped == [{"hubspot_id": "d2"}]

        # 3. Legacy workspace with 0 deal_versions rows falls back seamlessly to deal_property_history
        owner_leg = ActorContext(team_id=team_legacy, actor_role="owner", actor_email="owner@leg.test")
        with provider.open_reader(owner_leg) as r:
            leg_rows = execute_query(
                r,
                "SELECT hubspot_id, stage_id, days_in_stage, is_current_stage FROM v_deal_stage_history ORDER BY entered_at",
            ).rows
            assert len(leg_rows) == 2
            assert leg_rows[0]["stage_id"] == "discovery"
            assert leg_rows[0]["days_in_stage"] == 9.0
            assert leg_rows[0]["is_current_stage"] is False
            assert leg_rows[1]["stage_id"] == "proposal"
            assert leg_rows[1]["is_current_stage"] is True
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = ANY(%s)", ([team_dv, team_legacy],))
        pool.close()


def test_reader_bitemporal_primitives_and_derived_history_stream(pg_conn):
    team_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'Reader BT Co', 'UTC')",
        (team_id,),
    )
    t_bf = datetime(2026, 8, 15, 12, 0, tzinfo=UTC)
    t_live = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    t_slip = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
    t_del = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)

    pg_conn.execute(
        """
        INSERT INTO public.deal_versions (
          team_id, source_system, external_id, valid_from, valid_to, recorded_at,
          is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
          amount, calibrated_amount, closedate, createdate, owner_id, owner_email
        ) VALUES
          (%s, 'hubspot', 'd1', %s, %s, %s, false, 'backfill', 'Alpha', 'default', 'discovery', 'Discovery',
           40000, 40000, '2026-10-30T12:00:00Z', '2026-08-15T12:00:00Z', 'o1', 'maya@co.test'),
          (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live', 'Alpha', 'default', 'discovery', 'Discovery',
           50000, 50000, '2026-10-30T12:00:00Z', '2026-08-15T12:00:00Z', 'o1', 'maya@co.test'),
          (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live', 'Alpha', 'default', 'proposal', 'Proposal',
           50000, 50000, '2026-12-15T12:00:00Z', '2026-08-15T12:00:00Z', 'o1', 'maya@co.test'),
          (%s, 'hubspot', 'd1', %s, NULL, %s, true, 'live', 'Alpha', 'default', 'proposal', 'Proposal',
           50000, 50000, '2026-12-15T12:00:00Z', '2026-08-15T12:00:00Z', 'o1', 'maya@co.test')
        """,
        (
            team_id, t_bf, t_live, t_live,
            team_id, t_live, t_slip, t_live,
            team_id, t_slip, t_del, t_slip,
            team_id, t_del, t_del,
        ),
    )

    reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test"),
    )
    with reader.cached_reads():
        assert reader.has_deal_versions() is True
        assert reader.live_tracking_since() == t_live
        assert reader.earliest_deal_version_at("default") == t_bf
        assert reader.earliest_history_at("default") == t_bf
        assert reader.deal_created_at_map() == {"d1": t_bf}

        # Point-in-time before deletion sees d1 in proposal; after deletion excludes d1 by default
        before_del = reader.deal_versions_as_of(datetime(2026, 10, 20, 12, 0, tzinfo=UTC), pipeline_id="default")
        assert len(before_del) == 1
        assert before_del[0]["dealstage_id"] == "proposal"
        assert before_del[0]["amount"] == Decimal("50000")

        after_del = reader.deal_versions_as_of(datetime(2026, 10, 28, 12, 0, tzinfo=UTC), pipeline_id="default")
        assert after_del == []
        after_del_inc = reader.deal_versions_as_of(
            datetime(2026, 10, 28, 12, 0, tzinfo=UTC), pipeline_id="default", include_deleted=True
        )
        assert len(after_del_inc) == 1 and after_del_inc[0]["is_deleted"] is True

        # Derived change stream emits ONLY real property transitions (no duplicate unchanged repeats!)
        stream = reader.deal_history_stream(properties=("dealstage", "closedate", "amount"))
        by_prop: dict[str, list[tuple[datetime, str]]] = {}
        for ev in stream:
            by_prop.setdefault(ev["property_name"], []).append((ev["observed_at"], str(ev["value"])))
        assert by_prop["dealstage"] == [(t_bf, "discovery"), (t_slip, "proposal")]
        assert by_prop["amount"] == [(t_bf, "40000"), (t_live, "50000")]
        assert len(by_prop["closedate"]) == 2
        assert by_prop["closedate"][0][0] == t_bf
        assert by_prop["closedate"][1][0] == t_slip


def test_revenue_pulse_movement_coverage_and_forward_coverage_read_deal_versions(pg_conn):
    pa = _pulse_adapter()
    team_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'Pulse BT Co', 'America/Chicago')",
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
        VALUES (%s, 2, 'default')
        """,
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.pipeline_stages
          (team_id, pipeline_id, stage_id, stage_label, display_order, stage_class, is_default_pipeline)
        VALUES
          (%s, 'default', 'discovery', 'Discovery', 1, 'open', true),
          (%s, 'default', 'proposal', 'Proposal', 2, 'open', true),
          (%s, 'default', 'closedwon', 'Closed won', 3, 'closed_won', true),
          (%s, 'default', 'closedlost', 'Closed lost', 4, 'closed_lost', true)
        """,
        (team_id, team_id, team_id, team_id),
    )
    pg_conn.execute(
        """
        INSERT INTO public.reps (team_id, email, hubspot_owner_id, name)
        VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen'),
               (%s, 'sam@co.test', 'o2', 'Sam Lee')
        """,
        (team_id, team_id),
    )
    pg_conn.execute(
        """
        INSERT INTO public.sync_state (team_id, key, value)
        VALUES (%s, 'hubspot.portal_id', '999000111'),
               (%s, 'hubspot.pipeline_id', 'default'),
               (%s, 'hubspot.last_poll_at', '2026-10-15T18:00:00+00:00'),
               (%s, 'hubspot.last_full_poll_at', '2026-10-15T18:00:00+00:00')
        """,
        (team_id, team_id, team_id, team_id),
    )

    # FY27 Q3 (Aug 1 2026 - Oct 31 2026), as_of = Oct 15 2026 (Day 76).
    # Prior quarter FY27 Q2 (May 1 2026 - Jul 31 2026), STLQ day = Jul 15 2026.
    # ZERO rows in public.snapshots -> every historical day MUST resolve via public.deal_versions!
    t_q2_start = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    t_q2_win = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
    t_q3_open = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
    t_q3_mid = datetime(2026, 9, 10, 12, 0, tzinfo=UTC)
    t_q3_del = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)

    # Current mirror deals as of Oct 15 2026 (note: d_deleted is GONE from public.deals!)
    pg_conn.execute(
        """
        INSERT INTO public.deals
          (team_id, hubspot_id, dealname, amount, closedate, createdate, dealstage_id, dealstage, pipeline_id, owner_id, owner_email, segment)
        VALUES
          (%s, 'd_q2_won', 'Q2 Winner', 100000, '2026-07-25T12:00:00Z', '2026-05-01T12:00:00Z', 'closedwon', 'Closed won', 'default', 'o1', 'maya@co.test', 'Enterprise'),
          (%s, 'd_q3_won', 'Q3 Winner',  60000, '2026-09-10T12:00:00Z', '2026-08-01T12:00:00Z', 'closedwon', 'Closed won', 'default', 'o1', 'maya@co.test', 'Enterprise'),
          (%s, 'd_q3_open', 'Q3 Open',   80000, '2026-10-28T12:00:00Z', '2026-08-01T12:00:00Z', 'proposal',  'Proposal',   'default', 'o2', 'sam@co.test',  'Mid-Market'),
          (%s, 'd_q4_fwd',  'Q4 Next',  120000, '2026-12-15T12:00:00Z', '2026-09-01T12:00:00Z', 'discovery', 'Discovery',  'default', 'o1', 'maya@co.test', 'Enterprise')
        """,
        (team_id, team_id, team_id, team_id),
    )

    # Bitemporal deal_versions (matching SyncEngine: backfill strictly < t_q3_open, live >= t_q3_open):
    # - d_q2_won: backfill open on Jul 15 ($100k) -> backfill closedwon [Jul 25, Aug 1) -> live closedwon [Aug 1, NULL)
    # - d_q3_won: live open on Aug 1 ($60k) -> closedwon on Sep 10
    # - d_q3_open: live open on Aug 1 ($80k, Sam)
    # - d_deleted: live open on Aug 1 ($50k, Maya) -> SOFT-DELETED on Sep 20 (NOT in public.deals!)
    # - d_q4_fwd: live open on Sep 1 ($120k, closing Q4)
    pg_conn.execute(
        """
        INSERT INTO public.deal_versions (
          team_id, source_system, external_id, valid_from, valid_to, recorded_at,
          is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
          amount, calibrated_amount, closedate, createdate, owner_id, owner_email, segment, revenue_fields
        ) VALUES
          (%s, 'hubspot', 'd_q2_won', %s, %s, %s, false, 'backfill', 'Q2 Winner', 'default', 'proposal', 'Proposal',
           100000, 100000, '2026-07-28T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q2_won', %s, %s, %s, false, 'backfill', 'Q2 Winner', 'default', 'closedwon', 'Closed won',
           100000, 100000, '2026-07-25T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q2_won', %s, NULL, %s, false, 'live', 'Q2 Winner', 'default', 'closedwon', 'Closed won',
           100000, 100000, '2026-07-25T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q3_won', %s, %s, %s, false, 'live', 'Q3 Winner', 'default', 'proposal', 'Proposal',
           60000, 60000, '2026-10-20T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q3_won', %s, NULL, %s, false, 'live', 'Q3 Winner', 'default', 'closedwon', 'Closed won',
           60000, 60000, '2026-09-10T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q3_open', %s, NULL, %s, false, 'live', 'Q3 Open', 'default', 'proposal', 'Proposal',
           80000, 80000, '2026-10-28T12:00:00Z', %s, 'o2', 'sam@co.test', 'Mid-Market', %s),
          (%s, 'hubspot', 'd_deleted', %s, %s, %s, false, 'live', 'Vanished Deal', 'default', 'discovery', 'Discovery',
           50000, 50000, '2026-10-25T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_deleted', %s, NULL, %s, true, 'live', 'Vanished Deal', 'default', 'discovery', 'Discovery',
           50000, 50000, '2026-10-25T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s),
          (%s, 'hubspot', 'd_q4_fwd', %s, NULL, %s, false, 'live', 'Q4 Next', 'default', 'discovery', 'Discovery',
           120000, 120000, '2026-12-15T12:00:00Z', %s, 'o1', 'maya@co.test', 'Enterprise', %s)
        """,
        (
            team_id, t_q2_start, t_q2_win, t_q3_open, t_q2_start, Jsonb({}),
            team_id, t_q2_win, t_q3_open, t_q3_open, t_q2_start, Jsonb({}),
            team_id, t_q3_open, t_q3_open, t_q2_start, Jsonb({}),
            team_id, t_q3_open, t_q3_mid, t_q3_open, t_q3_open, Jsonb({}),
            team_id, t_q3_mid, t_q3_mid, t_q3_open, Jsonb({}),
            team_id, t_q3_open, t_q3_open, t_q3_open, Jsonb({}),
            team_id, t_q3_open, t_q3_del, t_q3_open, t_q3_open, Jsonb({}),
            team_id, t_q3_del, t_q3_del, t_q3_open, Jsonb({}),
            team_id, t_q3_mid, t_q3_mid, t_q3_mid, Jsonb({}),
        ),
    )

    # Explicit team goals for FY27 Q2 & FY27 Q3 (via HubSpot native goal targets)
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets
          (team_id, hubspot_id, goal_name, owner_email, pipeline_id, period, metric, target_amount)
        VALUES
          (%s, 'g_q2', 'Q2 Team Goal', NULL, 'default', 'FY27 Q2', 'closed_won', 200000),
          (%s, 'g_q3', 'Q3 Team Goal', NULL, 'default', 'FY27 Q3', 'closed_won', 200000)
        """,
        (team_id, team_id),
    )

    owner_reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test"),
    )

    # 1. Pipeline Movement for FY27 Q3 (opening boundary = Aug 1 EOD -> Oct 15):
    #    - custom start_date="2026-08-02" uses start_day=2026-08-01 EOD (after live_tracking_since = Aug 1 12:00Z)
    #    - Start book resolved from live deal_versions ($60k + $80k + $50k deleted = $190k!)
    #    - source_basis == 'live' (NOT 'reconstructed'!)
    #    - Soft-deleted deal d_deleted is preserved in starting pipeline!
    mv = pa.run_pipeline_movement(
        owner_reader,
        quarter="FY27 Q3",
        as_of="2026-10-15",
        window="custom",
        start_date="2026-08-02",
        end_date="2026-10-15",
    )
    assert mv["status"] == "ok"
    assert mv["source_basis"] == "live"
    assert float(mv["start_open"]) == 190000.0
    assert float(mv["end_open"]) == 80000.0
    won_bucket = next(b for b in mv["buckets"] if b["key"] == "closed_won")
    assert abs(float(won_bucket["amount"])) == 60000.0

    # 2. Coverage dashboard view resolves FY27 Q2 STLQ (Jul 15, backfill) & Q2 final (Jul 31) via deal_versions!
    cov = pa.run_coverage_dashboard_view(owner_reader, quarter="FY27 Q3", as_of="2026-10-15", compare="quarter")
    assert cov["comparison_snapshot"] is None  # zero rows in public.snapshots
    assert cov["lineage"]["comparison_open_pipeline"]["source_basis"] == "reconstructed"
    assert cov["lineage"]["comparison_final_closed_won"]["source_basis"] == "reconstructed"
    team_row = next(r for r in cov["rows"] if r["rep"] == "team")
    assert float(team_row["comparison_open_pipeline"]) == 100000.0
    assert float(team_row["comparison_final_closed_won"]) == 100000.0
    assert float(team_row["comparison_conversion"]) == 1.0

    # 3. Pre-history honesty: asking for a date strictly BEFORE earliest_deal_version_at returns None (never fake $0!)
    stage_map = pa._build_history_stage_map(owner_reader, "default", owner_reader.sync_state_map())
    pre_book = pa._timeline_day_book(
        owner_reader,
        stage_map=stage_map,
        pipeline_id="default",
        day=date(2026, 3, 15),
        as_of_day=date(2026, 10, 15),
        tz_name="America/Chicago",
        history_syncing=False,
    )
    assert pre_book is None

    # 4. Viewer row_scope inside _timeline_day_book enforces owner isolation (Sam sees ONLY d_q3_open $80k)
    sam_reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email="sam@co.test",
            row_scope={"owner_email": "sam@co.test"},
        ),
    )
    sam_book = pa._timeline_day_book(
        sam_reader,
        stage_map=stage_map,
        pipeline_id="default",
        day=date(2026, 8, 1),
        as_of_day=date(2026, 10, 15),
        tz_name="America/Chicago",
        history_syncing=False,
    )
    assert sam_book is not None
    assert [d["hubspot_id"] for d in sam_book["_deals"]] == ["d_q3_open"]

    # 5. Unified run_revenue_pulse runs cleanly with Q+1 forward_coverage fed by deal_versions
    pulse = pa.run_revenue_pulse(owner_reader, quarter="FY27 Q3", as_of="2026-10-15", include_forward_coverage=True)
    by_id = {o["id"]: o["data"] for o in pulse["outputs"]}
    assert by_id["pipeline_movement"]["status"] == "ok"
    assert "forward_coverage" in by_id
    assert by_id["forward_coverage"]["target_period"] == "FY27 Q4"
    assert float(by_id["forward_coverage"]["summary"]["target_open_pipe"]) == 120000.0


def test_ml_forecast_backtest_reads_deal_versions_without_snapshots(pg_conn):
    bt = _ml_backtest()
    team_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, 'ML BT Co', 'UTC')",
        (team_id,),
    )

    # Current quarter: FY27 Q3 (as_of = 2026-09-15, Day 46).
    # Prior quarter to backtest: FY27 Q2 (May 1 - Jul 31 2026, checkpoint Day 46 = Jun 15 2026).
    # Training closed deals strictly before Jun 15 2026 (need >= 5 closed deals for Empirical Bayes training).
    all_deals: list[dict] = []
    for idx in range(6):
        is_won = idx < 4
        cdate = f"2026-03-{10 + idx:02d}T12:00:00+00:00"
        all_deals.append(
            {
                "hubspot_id": f"train_{idx}",
                "dealname": f"Train {idx}",
                "amount": 50000.0,
                "dealstage": "Closed won" if is_won else "Closed lost",
                "dealstage_id": "closedwon" if is_won else "closedlost",
                "pipeline_id": "default",
                "closedate": cdate,
                "createdate": "2026-01-15T12:00:00+00:00",
                "owner_email": "maya@co.test",
            }
        )
    # Actual Q2 winner (also present in all_deals as Closed won on Jul 20)
    all_deals.append(
        {
            "hubspot_id": "q2_d1",
            "dealname": "Q2 Winner",
            "amount": 100000.0,
            "dealstage": "Closed won",
            "dealstage_id": "closedwon",
            "pipeline_id": "default",
            "closedate": "2026-07-20T12:00:00+00:00",
            "createdate": "2026-05-05T12:00:00+00:00",
            "owner_email": "maya@co.test",
        }
    )

    # Seed ONLY public.deal_versions (ZERO snapshots, ZERO deal_property_history!)
    # Includes q2_d1 (open at Jun 15 checkpoint -> won Jul 20) AND q2_deleted (open at Jun 15 -> soft-deleted Jul 1!)
    pg_conn.execute(
        """
        INSERT INTO public.deal_versions (
          team_id, source_system, external_id, valid_from, valid_to, recorded_at,
          is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
          amount, calibrated_amount, closedate, createdate, owner_email
        ) VALUES
          (%s, 'hubspot', 'q2_d1', '2026-05-05T12:00:00Z', '2026-07-20T12:00:00Z', '2026-05-05T12:00:00Z',
           false, 'live', 'Q2 Winner', 'default', 'proposal', 'Proposal',
           100000, 100000, '2026-07-25T12:00:00Z', '2026-05-05T12:00:00Z', 'maya@co.test'),
          (%s, 'hubspot', 'q2_d1', '2026-07-20T12:00:00Z', NULL, '2026-07-20T12:00:00Z',
           false, 'live', 'Q2 Winner', 'default', 'closedwon', 'Closed won',
           100000, 100000, '2026-07-20T12:00:00Z', '2026-05-05T12:00:00Z', 'maya@co.test'),
          (%s, 'hubspot', 'q2_deleted', '2026-05-10T12:00:00Z', '2026-07-01T12:00:00Z', '2026-05-10T12:00:00Z',
           false, 'live', 'Q2 Deleted', 'default', 'discovery', 'Discovery',
           40000, 40000, '2026-07-25T12:00:00Z', '2026-05-10T12:00:00Z', 'maya@co.test'),
          (%s, 'hubspot', 'q2_deleted', '2026-07-01T12:00:00Z', NULL, '2026-07-01T12:00:00Z',
           true, 'live', 'Q2 Deleted', 'default', 'discovery', 'Discovery',
           40000, 40000, '2026-07-25T12:00:00Z', '2026-05-10T12:00:00Z', 'maya@co.test')
        """,
        (team_id, team_id, team_id, team_id),
    )

    reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test"),
    )
    res = bt.compute_model_backtest(
        reader,
        all_deals=all_deals,
        history_rows=[],
        stage_map={"discovery": "Discovery", "proposal": "Proposal", "closedwon": "Closed won", "closedlost": "Closed lost"},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 9, 15),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
    )
    assert res["status"] == "ok"
    assert res["quarters_evaluated"] == 1
    row = res["rows"][0]
    assert row["quarter"] == "FY27 Q2"
    assert row["basis"] == "deal_timeline"
    assert row["actual_bookings"] == 100000.0
    assert row["predicted_p50"] > 0
