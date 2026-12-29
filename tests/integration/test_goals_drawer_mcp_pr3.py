"""Core PR 3 integration & unit tests: Goals Drawer backend (`drawer.py`), 2 app-only MCP tools
(`get_goals_drawer`, `save_goals_slice`), strict non-owner redaction, demo showcase, hierarchy,
restore, validation, `tools/list` budget, and Revenue Pulse dashboard entry-point metadata.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.goals import capture_snapshot_goals
from forkops_core.goals import save_goals_slice as save_goals_slice_db
from forkops_core.mcp.revenue_presentation.dashboard_builder import build_revenue_pulse_bundle
from forkops_core.mcp.server import STAGE1_INSTRUCTIONS, create_server
from forkops_core.packages.access import PackageAccessStore
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols.auth import ActorContext
from forkops_core.protocols.goals import GoalSliceChange, hierarchy_dimension_key

rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")


def _call(server, name: str, arguments: dict | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return asyncio.run(_run())


def _list_tools(server):
    async def _run():
        return await server.list_tools()

    return asyncio.run(_run())


def _set_state(conn: psycopg.Connection, team_id: UUID, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO public.sync_state (team_id, key, value)
        VALUES (%s, %s, %s)
        ON CONFLICT (team_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
        """,
        (team_id, key, value),
    )


def _seed_rep(conn: psycopg.Connection, team_id: UUID, *, email: str, name: str, owner_id: str) -> None:
    conn.execute(
        """
        INSERT INTO public.reps (team_id, email, name, hubspot_owner_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (team_id, email) DO UPDATE SET name = EXCLUDED.name, hubspot_owner_id = EXCLUDED.hubspot_owner_id
        """,
        (team_id, email, name, owner_id),
    )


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
    pipeline_id: str = "pipe_default",
    segment: str | None = None,
    dealtype: str | None = None,
    createdate: datetime | None = None,
) -> None:
    cd = createdate or datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    conn.execute(
        """
        INSERT INTO public.deals (
            team_id, hubspot_id, dealname, amount, closedate, createdate,
            dealstage, dealstage_id, pipeline_id, owner_id, owner_email, segment, dealtype
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
            segment,
            dealtype,
        ),
    )


# =============================================================================
# 1. Owner Full Payload, Reconciliation, Linked Q+1, Slices, HubSpot & Restore
# =============================================================================


def test_pr3_owner_drawer_full_payload_reconciliation_slices_and_restore(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    try:
        with pool.transaction(read_only=False) as conn:
            store = Store(conn, team_id)
            store.ensure_workspace(name="Drawer Co", timezone="America/Chicago")
            _set_state(conn, team_id, "hubspot.portal_id", "9101001")
            _set_state(conn, team_id, "hubspot.pipeline_id", "pipe_default")
            _set_state(conn, team_id, "hubspot.pipeline_label", "New Business")
            conn.execute(
                """
                INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
                VALUES (%s, 2, 'pipe_default')
                """,
                (team_id,),
            )
            conn.execute(
                """
                INSERT INTO public.pipeline_stages (team_id, pipeline_id, pipeline_label, stage_id, stage_label, display_order, is_default_pipeline)
                VALUES
                  (%s, 'pipe_default', 'New Business', 'closedwon', 'Closed won', 1, true),
                  (%s, 'pipe_exp', 'Expansion', 'closedwon', 'Closed won', 1, false)
                """,
                (team_id, team_id),
            )
            # 3 reps: Maya & Sam carry deals; Alex is an inactive HubSpot owner (no deals/quota)
            _seed_rep(conn, team_id, email="maya@drw.test", name="Maya Chen", owner_id="101")
            _seed_rep(conn, team_id, email="sam@drw.test", name="Sam Patel", owner_id="102")
            _seed_rep(conn, team_id, email="alex@drw.test", name="Alex Admin", owner_id="103")

            # Prior Q (FY27 Q3) actuals: Sam ($1.2M) > Maya ($900k) -> Sam must sort first!
            _seed_deal(
                conn, team_id, hubspot_id="q3_m", dealname="Q3 Maya", amount=900_000,
                dealstage="Closed won", closedate=datetime(2026, 9, 15, 18, 0, tzinfo=UTC),
                owner_email="maya@drw.test", owner_id="101", segment="Enterprise", dealtype="newbusiness",
            )
            _seed_deal(
                conn, team_id, hubspot_id="q3_s", dealname="Q3 Sam", amount=1_200_000,
                dealstage="Closed won", closedate=datetime(2026, 10, 5, 18, 0, tzinfo=UTC),
                owner_email="sam@drw.test", owner_id="102", segment="Mid-Market", dealtype="newbusiness",
            )
            # Current Q (FY27 Q4) actuals: $1.5M closed won
            _seed_deal(
                conn, team_id, hubspot_id="q4_m", dealname="Q4 Maya", amount=1_500_000,
                dealstage="Closed won", closedate=datetime(2026, 11, 12, 18, 0, tzinfo=UTC),
                owner_email="maya@drw.test", owner_id="101", segment="Enterprise", dealtype="newbusiness",
            )
            # Seed a HubSpot Tier-2 target for Sam ($2.1M) to verify HubSpot pill + revert/tombstone
            conn.execute(
                """
                INSERT INTO public.hubspot_goal_targets (
                    team_id, hubspot_id, owner_email, pipeline_id, period, metric, target_amount
                ) VALUES (%s, 'hs_sam_q4', 'sam@drw.test', 'pipe_default', 'FY27 Q4', 'closed_won', 2100000)
                """,
                (team_id,),
            )

        owner_auth = LocalSingleTenantAuthProvider(
            team_id=team_id, actor_role="owner", actor_email="owner@drw.test", pool=pool
        )
        server = create_server(auth_provider=owner_auth)

        # Save v1: $5M team target + $2.5M Maya quota + Segment Enterprise $3M + Win rate 31% + FY28 Q1 $5.5M
        r1 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "", "amount": 5_000_000},
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "rep", "dimension_value": "maya@drw.test", "amount": 2_500_000},
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "segment", "dimension_value": "Enterprise", "amount": 3_000_000},
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "win_rate", "dimension_type": "team", "dimension_value": "team", "amount": 31},
                    {"period": "FY28 Q1", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": 5_500_000},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "package_name": "sales_analytics"},
            },
        ).structured_content
        assert r1["ok"] is True
        assert r1["version"] == 1
        d1 = r1["drawer"]

        assert d1["can_edit"] is True
        assert d1["view_only"] is False
        assert d1["demo_public"] is False
        assert d1["supports_hierarchy"] is False
        assert d1["active"]["period"] == "FY27 Q4"
        assert d1["active"]["next_period"] == "FY28 Q1"
        assert d1["active"]["pipeline_id"] == "pipe_default"
        assert d1["active"]["pipeline_label"] == "New Business"
        assert d1["active"]["metric"] == "closed_won"
        assert d1["active"]["unit"] == "$"
        assert d1["active"]["is_additive"] is True

        # Catalogs: 7+ rolling quarters, 2 pipelines, all 6 built-in metrics, CRM dimensions
        assert len(d1["catalogs"]["periods"]) >= 7
        assert [p["pipeline_id"] for p in d1["catalogs"]["pipelines"]] == ["pipe_default", "pipe_exp"]
        assert d1["catalogs"]["pipelines"][0]["is_default"] is True
        assert [m["metric"] for m in d1["catalogs"]["metrics"]] == [
            "closed_won", "pipeline_created", "win_rate", "nrr", "acv", "deals_won"
        ]
        seg_cat = next(c for c in d1["catalogs"]["dimensions"] if c["dimension_type"] == "segment")
        assert set(seg_cat["values"]) >= {"Enterprise", "Mid-Market"}

        # Hero + Positive buffer reconciliation ($5.0M vs Maya $2.5M + HubSpot Sam $2.1M = $4.6M -> +$400K / +8.7%)
        assert d1["hero"]["label"] == "Team target"
        assert d1["hero"]["explicit_target"] == 5_000_000.0
        assert d1["hero"]["effective_target"] == 5_000_000.0
        assert d1["hero"]["is_sample"] is False
        assert d1["hero"]["provenance"] == {"kind": "confirmed", "label": "Confirmed · v1", "version": 1, "is_confirmed": True}
        assert d1["hero"]["actual"] == {"value": 1_500_000.0, "verb": "won"}
        assert d1["hero"]["reconciliation"] == {
            "mode": "reps",
            "assigned_count": 2,
            "assigned_sum": 4_600_000.0,
            "buffer_amount": 400_000.0,
            "buffer_pct": 8.7,
            "manager_rollup_total": None,
            "org_buffer_amount": None,
        }

        # Next quarter linked target ($5.5M)
        assert d1["next_quarter"]["period"] == "FY28 Q1"
        assert d1["next_quarter"]["explicit_target"] == 5_500_000.0
        assert d1["next_quarter"]["effective_target"] == 5_500_000.0

        # Active owners default filter (2 active, 3 total; sorted by prior_q_actual desc: Sam $1.2M > Maya $900k!)
        assert d1["active_owner_count"] == 2
        assert d1["total_owner_count"] == 3
        assert [o["email"] for o in d1["owners"]] == ["sam@drw.test", "maya@drw.test"]
        sam_row = d1["owners"][0]
        assert sam_row["prior_q_actual"] == 1_200_000.0
        assert sam_row["quota"] == 2_100_000.0
        assert sam_row["source"] == "hubspot"
        assert sam_row["has_hubspot_default"] is True
        assert sam_row["hubspot_amount"] == 2_100_000.0
        assert sam_row["is_tombstoned"] is False

        # include_all_owners=True expands to Alex Admin too
        d_all = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "pipeline_id": "pipe_default", "include_all_owners": True},
        ).structured_content
        assert len(d_all["owners"]) == 3
        alex_row = next(o for o in d_all["owners"] if o["email"] == "alex@drw.test")
        assert alex_row["is_active_default"] is False
        assert alex_row["quota"] is None

        # Other slices: Enterprise segment + Win rate other metric
        assert len(d1["other_slices"]["dimensions"]) == 1
        assert d1["other_slices"]["dimensions"][0]["dimension_type"] == "segment"
        assert d1["other_slices"]["dimensions"][0]["rows"][0]["dimension_value"] == "Enterprise"
        assert d1["other_slices"]["dimensions"][0]["rows"][0]["amount"] == 3_000_000.0
        assert d1["other_slices"]["other_metrics"] == [
            {"metric": "win_rate", "label": "Win rate", "unit": "%", "amount": 31.0, "source": "runtime"}
        ]

        # Non-additive metric view (win_rate): never sums %!
        d_wr = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "win_rate"},
        ).structured_content
        assert d_wr["hero"]["label"] == "Win rate target"
        assert d_wr["hero"]["effective_target"] == 31.0
        assert d_wr["active"]["is_additive"] is False
        assert d_wr["active"]["max_value"] == 100.0
        assert d_wr["hero"]["reconciliation"]["mode"] == "none"
        assert d_wr["hero"]["reconciliation"]["assigned_sum"] is None

        # Save v2: Negative buffer ($4M vs $4.6M -> -$600K / -13.0%) + update FY28 Q1 -> 3 monthly targets ($6M)
        r2 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": 4_000_000},
                    {"period": "FY28 Q1", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": None},
                    {"period": "FY28 Feb", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": 2_000_000},
                    {"period": "FY28 Mar", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": 2_000_000},
                    {"period": "FY28 Apr", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": 2_000_000},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        assert r2["version"] == 2
        d2 = r2["drawer"]
        assert d2["hero"]["reconciliation"]["buffer_amount"] == -600_000.0
        assert d2["hero"]["reconciliation"]["buffer_pct"] == -13.0
        # Next quarter automatically reflects 3-month rollup ($6M) with monthly_rollup provenance!
        assert d2["next_quarter"]["effective_target"] == 6_000_000.0
        assert d2["next_quarter"]["provenance"]["kind"] == "monthly_rollup"
        assert d2["next_quarter"]["provenance"]["label"] == "Rolled up from 3 months"
        # Enterprise segment & Win rate slices were preserved untouched!
        assert d2["other_slices"]["dimensions"][0]["rows"][0]["amount"] == 3_000_000.0
        assert d2["other_slices"]["other_metrics"][0]["amount"] == 31.0

        # Save v3: Clear team target -> auto-sums cleanly to $4.6M ("Sum of quotas")
        r3 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": None},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        assert r3["version"] == 3
        d3 = r3["drawer"]
        assert d3["hero"]["explicit_target"] is None
        assert d3["hero"]["effective_target"] == 4_600_000.0
        assert d3["hero"]["provenance"]["kind"] == "derived"
        assert d3["hero"]["provenance"]["label"] == "Sum of quotas"
        assert d3["hero"]["reconciliation"]["buffer_amount"] is None

        # Restore v1 -> creates immutable v4 with full plan restored!
        r4 = _call(
            server,
            "save_goals_slice",
            {
                "action": "restore",
                "restore_version": 1,
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        assert r4["ok"] is True
        assert r4["version"] == 4
        assert r4["restored_from"] == 1
        d4 = r4["drawer"]
        assert d4["hero"]["explicit_target"] == 5_000_000.0
        assert d4["next_quarter"]["explicit_target"] == 5_500_000.0
        assert [v["version"] for v in d4["versions"]] == [4, 3, 2, 1]
        assert d4["versions"][0]["is_current"] is True
        assert d4["versions"][0]["active_slice_target"] == 5_000_000.0
        assert d4["versions"][1]["active_slice_target"] == 4_600_000.0
        assert d4["versions"][2]["active_slice_target"] == 4_000_000.0
        assert d4["versions"][3]["active_slice_target"] == 5_000_000.0

        # HubSpot override -> revert_to_hubspot -> tombstone round-trip via save_goals_slice
        r5 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "rep", "dimension_value": "sam@drw.test", "amount": 2_300_000},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        sam_v5 = next(o for o in r5["drawer"]["owners"] if o["email"] == "sam@drw.test")
        assert sam_v5["quota"] == 2_300_000.0
        assert sam_v5["source"] == "drawer"
        assert sam_v5["has_hubspot_default"] is True
        assert sam_v5["hubspot_amount"] == 2_100_000.0
        assert sam_v5["is_tombstoned"] is False

        # Clear local override (auto) -> reverts to HubSpot $2.1M!
        r6 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "rep", "dimension_value": "sam@drw.test", "amount": None},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        sam_v6 = next(o for o in r6["drawer"]["owners"] if o["email"] == "sam@drw.test")
        assert sam_v6["quota"] == 2_100_000.0
        assert sam_v6["source"] == "hubspot"
        assert sam_v6["is_tombstoned"] is False

        # Clear raw HubSpot target (auto) -> tombstones it cleanly (quota=None, is_tombstoned=True)!
        r7 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "rep", "dimension_value": "sam@drw.test", "amount": None},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        sam_v7 = next(o for o in r7["drawer"]["owners"] if o["email"] == "sam@drw.test")
        assert sam_v7["quota"] is None
        assert sam_v7["source"] is None
        assert sam_v7["has_hubspot_default"] is True
        assert sam_v7["is_tombstoned"] is True

        # Regression #1: Archive-only HubSpot snapshot freeze (applied=false, plan_snapshot IS NULL)
        # MUST NOT pollute Owner hero.provenance.version OR Viewer team_target.version!
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO public.hubspot_goal_targets (
                    team_id, hubspot_id, owner_email, pipeline_id, period, metric, target_amount
                ) VALUES (%s, 'hs_extra_q3', 'maya@drw.test', 'pipe_default', 'FY27 Q3', 'closed_won', 950000)
                """,
                (team_id,),
            )
            snap_id = conn.execute(
                """
                INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label)
                VALUES (%s, %s, %s, 'hs_freeze_snap')
                RETURNING snapshot_id
                """,
                (team_id, datetime(2026, 11, 18, 18, 0, tzinfo=UTC), datetime(2026, 11, 18, 18, 0, tzinfo=UTC).date()),
            ).fetchone()["snapshot_id"]
            capture_snapshot_goals(conn, team_id, snap_id)
            raw_max_ver = conn.execute(
                "SELECT MAX(version) AS max_ver FROM public.goal_versions WHERE team_id = %s",
                (team_id,),
            ).fetchone()["max_ver"]
            assert raw_max_ver == 8  # archive-only freeze created v8; last real applied version is v7!

        d_after_freeze = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "pipeline_id": "pipe_default"},
        ).structured_content
        assert d_after_freeze["versions"][0]["version"] == 7
        assert d_after_freeze["hero"]["provenance"]["version"] == 4  # team target itself was confirmed at v4 (or <= 7, NEVER 8!)
        assert d_after_freeze["hero"]["provenance"]["version"] != 8
        assert d_after_freeze["next_quarter"]["provenance"]["version"] != 8

        member_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="member", actor_email="maya@drw.test", pool=pool
            )
        )
        m_after_freeze = _call(
            member_srv,
            "get_goals_drawer",
            {"period": "FY27 Q4", "pipeline_id": "pipe_default"},
        ).structured_content
        assert m_after_freeze["team_target"]["version"] == 7
        assert m_after_freeze["team_target"]["provenance_label"] == "Confirmed · v7"

        # Regression #2: Clearing all goals on a slice with prior-Q wins triggers sample fallback,
        # and versions[0]["active_slice_target"] MUST be None (NEVER the unsaved sample target!)
        r_clear_all = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "team", "dimension_value": "team", "amount": None},
                    {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won", "dimension_type": "rep", "dimension_value": "maya@drw.test", "amount": None},
                ],
                "active_context": {"period": "FY27 Q4", "pipeline_id": "pipe_default", "metric": "closed_won"},
            },
        ).structured_content
        d_cleared = r_clear_all["drawer"]
        assert d_cleared["hero"]["is_sample"] is True
        assert d_cleared["hero"]["sample_target"] is not None
        assert d_cleared["versions"][0]["active_slice_target"] is None

        # Validation guardrails: <=0, win_rate > 100, non-integer deals_won, contradictory is_deleted+amount
        for bad_change, err_pat in (
            ({"period": "FY27 Q4", "dimension_type": "team", "amount": 0}, "positive value"),
            ({"period": "FY27 Q4", "dimension_type": "team", "metric": "win_rate", "amount": 105}, "cannot exceed 100"),
            ({"period": "FY27 Q4", "dimension_type": "team", "metric": "deals_won", "amount": 5.5}, "whole number"),
            ({"period": "FY27 Q4", "dimension_type": "team", "amount": 500_000, "is_deleted": True}, "tombstone"),
        ):
            with pytest.raises(Exception, match=err_pat):
                _call(server, "save_goals_slice", {"action": "save", "changes": [bad_change]})
    finally:
        pool.close()


# =============================================================================
# 2. Nested Org Hierarchy Drawer (No Double-Counting + Manager Override Save)
# =============================================================================


def test_pr3_hierarchy_drawer_overrides_and_non_double_counting(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    try:
        with pool.transaction(read_only=False) as conn:
            store = Store(conn, team_id)
            store.ensure_workspace(name="Hier Drawer Co", timezone="America/Chicago")
            conn.execute(
                "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
                (team_id,),
            )
            prog_id = uuid4()
            conn.execute(
                "INSERT INTO public.forecast_programs (team_id, program_id, slug, title, pipeline_id) VALUES (%s, %s, 'default', 'Sales', 'default')",
                (team_id, prog_id),
            )
            nids = {k: uuid4() for k in ("cro", "east_mgr", "west_mgr", "west_dir", "maya", "sam", "jo", "priya", "marcus")}
            for nk, pk, depth, lbl, nt, dn, em in (
                ("cro", None, 0, "CRO", "rollup", "Alex CRO", "cro@hd.test"),
                ("east_mgr", "cro", 1, "VP East", "rollup", "Elena Vance", "east@hd.test"),
                ("west_mgr", "cro", 1, "VP West", "rollup", "Marcus Cole", "west@hd.test"),
                ("west_dir", "west_mgr", 2, "Dir West", "rollup", "Devon Lee", "wdir@hd.test"),
                ("maya", "east_mgr", 2, "AE", "rep", "Maya", "maya@hd.test"),
                ("sam", "east_mgr", 2, "AE", "rep", "Sam", "sam@hd.test"),
                ("jo", "west_dir", 3, "AE", "rep", "Jo", "jo@hd.test"),
                ("priya", "west_dir", 3, "AE", "rep", "Priya", "priya@hd.test"),
                ("marcus", "west_mgr", 2, "AE", "rep", "Marcus", "marcus@hd.test"),
            ):
                conn.execute(
                    """
                    INSERT INTO public.forecast_hierarchy_nodes (
                        team_id, program_id, node_id, node_key, parent_node_id,
                        layer_depth, layer_label, node_type, display_name, owner_email
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (team_id, prog_id, nids[nk], nk, nids[pk] if pk else None, depth, lbl, nt, dn, em),
                )
                if nt == "rep":
                    _seed_rep(conn, team_id, email=em, name=dn, owner_id=f"o_{nk}")

            hkey = hierarchy_dimension_key("default")
            save_goals_slice_db(
                conn,
                team_id,
                [
                    GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="east_mgr", amount=Decimal("2500000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="custom", dimension_key=hkey, dimension_value="west_dir", amount=Decimal("1500000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@hd.test", amount=Decimal("1100000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@hd.test", amount=Decimal("1100000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="jo@hd.test", amount=Decimal("700000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="priya@hd.test", amount=Decimal("600000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="marcus@hd.test", amount=Decimal("600000")),
                ],
                actor_email="owner@hd.test",
            )

        server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="owner@hd.test", pool=pool
            )
        )
        d_hf = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "package_name": "sales_forecast"},
        ).structured_content
        assert d_hf["supports_hierarchy"] is True
        assert d_hf["hero"]["label"] == "Org target"
        assert d_hf["hero"]["reconciliation"] == {
            "mode": "hierarchy",
            "assigned_count": 5,
            "assigned_sum": 4_100_000.0,
            "buffer_amount": None,
            "buffer_pct": None,
            "manager_rollup_total": 4_600_000.0,
            "org_buffer_amount": 400_000.0,
        }
        assert d_hf["hierarchy"]["program_slug"] == "default"
        cro_node = d_hf["hierarchy"]["nodes"][0]
        assert cro_node["node_key"] == "cro"
        assert cro_node["node_type"] == "org"
        by_key = {n["node_key"]: n for n in cro_node["children"]}
        assert by_key["east_mgr"]["explicit_target"] == 2_500_000.0
        assert by_key["east_mgr"]["auto_sum"] == 2_200_000.0
        assert by_key["east_mgr"]["buffer_delta"] == 300_000.0
        # west_mgr auto-sums west_dir ($1.5M) + marcus ($600k) = $2.1M (zero double-counting!)
        assert by_key["west_mgr"]["explicit_target"] is None
        assert by_key["west_mgr"]["auto_sum"] == 2_100_000.0
        assert by_key["west_mgr"]["effective_target"] == 2_100_000.0

        # Saving an override on west_mgr via save_goals_slice updates manager_rollup_total without touching reps
        r_upd = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [
                    {
                        "period": "FY27 Q4",
                        "metric": "closed_won",
                        "dimension_type": "custom",
                        "dimension_key": "hierarchy:default",
                        "dimension_value": "west_mgr",
                        "amount": 2_400_000,
                    }
                ],
                "active_context": {"period": "FY27 Q4", "package_name": "sales_forecast"},
            },
        ).structured_content
        assert r_upd["drawer"]["supports_hierarchy"] is True
        assert r_upd["drawer"]["hero"]["reconciliation"]["manager_rollup_total"] == 4_900_000.0
        assert r_upd["drawer"]["hero"]["reconciliation"]["org_buffer_amount"] == 100_000.0
        assert r_upd["drawer"]["hero"]["reconciliation"]["assigned_sum"] == 4_100_000.0

        # Clear explicit org target -> v3 auto-sums manager rollup ($4.9M), then set org target $5.2M (v4):
        # Version history shows v4 = $5.2M AND historical v3 = $4.9M (hierarchy rollup, NOT $4.1M raw reps!)
        _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [{"period": "FY27 Q4", "dimension_type": "team", "dimension_value": "team", "amount": None}],
                "active_context": {"period": "FY27 Q4", "package_name": "sales_forecast"},
            },
        )
        r_v4 = _call(
            server,
            "save_goals_slice",
            {
                "action": "save",
                "changes": [{"period": "FY27 Q4", "dimension_type": "team", "dimension_value": "team", "amount": 5_200_000}],
                "active_context": {"period": "FY27 Q4", "package_name": "sales_forecast"},
            },
        ).structured_content
        v_by_num = {v["version"]: v["active_slice_target"] for v in r_v4["drawer"]["versions"]}
        assert v_by_num[4] == 5_200_000.0
        assert v_by_num[3] == 4_900_000.0

        # Regression #3 (multi-pipeline hierarchy): selecting pipeline 'pipe_exp' resolves program bound to 'pipe_exp'
        with pool.transaction(read_only=False) as conn:
            exp_prog_id = uuid4()
            exp_mgr_id = uuid4()
            conn.execute(
                "INSERT INTO public.forecast_programs (team_id, program_id, slug, title, pipeline_id) VALUES (%s, %s, 'expansion', 'Expansion', 'pipe_exp')",
                (team_id, exp_prog_id),
            )
            conn.execute(
                """
                INSERT INTO public.forecast_hierarchy_nodes (
                    team_id, program_id, node_id, node_key, layer_depth, layer_label, node_type, display_name, owner_email
                ) VALUES (%s, %s, %s, 'exp_vp', 0, 'VP Expansion', 'rollup', 'Exp VP', 'exp@hd.test')
                """,
                (team_id, exp_prog_id, exp_mgr_id),
            )
        d_exp = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "pipeline_id": "pipe_exp", "package_name": "sales_forecast"},
        ).structured_content
        assert d_exp["supports_hierarchy"] is True
        assert d_exp["hierarchy"]["program_slug"] == "expansion"
        assert [n["node_key"] for n in d_exp["hierarchy"]["nodes"]] == ["exp_vp"]

        # Non-additive metric on sales_forecast disables hierarchy mode cleanly
        d_nonadd = _call(
            server,
            "get_goals_drawer",
            {"period": "FY27 Q4", "metric": "win_rate", "package_name": "sales_forecast"},
        ).structured_content
        assert d_nonadd["supports_hierarchy"] is False
        assert d_nonadd["hierarchy"] is None
        assert d_nonadd["hero"]["reconciliation"]["mode"] == "none"
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.forecast_programs WHERE team_id = %s", (team_id,))
        pool.close()


# =============================================================================
# 3. Strict Server-Side Viewer Redaction & Fail-Closed Write Enforcement
# =============================================================================


def test_pr3_strict_viewer_redaction_and_fail_closed_security(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    ws_viewer_uid = uuid4()
    blank_email_uid = uuid4()
    scoped_viewer_uid = uuid4()
    revoked_viewer_uid = uuid4()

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
            store.ensure_workspace(name="Sec Drawer Co", timezone="America/Chicago")
            _seed_rep(conn, team_id, email="maya@sec.test", name="Maya Chen", owner_id="o1")
            _seed_rep(conn, team_id, email="sam@sec.test", name="Sam Patel", owner_id="o2")
            _seed_rep(conn, team_id, email="secretpeer@sec.test", name="Secret Peer", owner_id="o3")

            save_goals_slice_db(
                conn,
                team_id,
                [
                    GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="maya@sec.test", amount=Decimal("1200000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="sam@sec.test", amount=Decimal("1100000")),
                    GoalSliceChange(period="FY27 Q4", dimension_type="rep", dimension_value="secretpeer@sec.test", amount=Decimal("999000")),
                    GoalSliceChange(
                        period="FY27 Q4",
                        dimension_type="custom",
                        dimension_key=hierarchy_dimension_key("default"),
                        dimension_value="east_mgr",
                        amount=Decimal("2500000"),
                    ),
                ],
                actor_email="owner@sec.test",
            )

            for uid in (ws_viewer_uid, blank_email_uid, scoped_viewer_uid, revoked_viewer_uid):
                conn.execute(
                    "INSERT INTO public.workspace_memberships (team_id, user_id, role) VALUES (%s, %s, 'viewer')",
                    (team_id, uid),
                )
            access = PackageAccessStore(conn, team_id)
            access.grant_member(
                package_name="sales_analytics",
                email="sam@sec.test",
                role="viewer",
                row_scope={"owner_email": "sam@sec.test"},
                granted_by="owner@sec.test",
                user_id=scoped_viewer_uid,
            )
            access.grant_member(
                package_name="private_fork",
                email="revoked@sec.test",
                role="viewer",
                row_scope={"owner_email": "sam@sec.test"},
                granted_by="owner@sec.test",
                user_id=revoked_viewer_uid,
            )
            access.revoke_member(package_name="private_fork", email="revoked@sec.test")

        forbidden_keys = {"owners", "hierarchy", "other_slices", "versions", "catalogs", "hero", "next_quarter"}

        # A) Workspace-wide viewer: sees Team target + own quota ONLY; zero peer data anywhere!
        ws_viewer_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="viewer", actor_email="maya@sec.test", actor_user_id=ws_viewer_uid, pool=pool
            )
        )
        v_res = _call(ws_viewer_srv, "get_goals_drawer", {"period": "FY27 Q4"}).structured_content
        assert v_res["can_edit"] is False
        assert v_res["view_only"] is True
        assert v_res["demo_public"] is False
        assert forbidden_keys.isdisjoint(v_res.keys())
        assert v_res["team_target"]["effective"] == 5_000_000.0
        assert v_res["team_target"]["formatted"] == "$5,000,000"
        assert v_res["viewer_quota"] == {"amount": 1_200_000.0, "formatted": "$1,200,000", "source": "runtime"}
        assert v_res["viewer_name"] == "Maya Chen"
        raw_json = json.dumps(v_res)
        assert "secretpeer@sec.test" not in raw_json
        assert "Secret Peer" not in raw_json
        assert "sam@sec.test" not in raw_json
        assert "east_mgr" not in raw_json
        assert "999000" not in raw_json

        # Spoofing demo_public=True MUST NOT bypass redaction (no such client parameter!)
        spoof_res = _call(ws_viewer_srv, "get_goals_drawer", {"period": "FY27 Q4", "demo_public": True}).structured_content
        assert spoof_res["demo_public"] is False
        assert spoof_res["can_edit"] is False
        assert forbidden_keys.isdisjoint(spoof_res.keys())
        assert "secretpeer@sec.test" not in json.dumps(spoof_res)
        from forkops_core.goals.drawer import build_goals_drawer

        with pytest.raises(TypeError, match="demo_public"):
            build_goals_drawer(None, demo_public=True)  # type: ignore[call-arg]

        # Viewer write MUST fail closed
        with pytest.raises(Exception, match="capability|owner|read-only|Access"):
            _call(
                ws_viewer_srv,
                "save_goals_slice",
                {"action": "save", "changes": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 100}]},
            )

        # B) Member (non-owner): identical strict redaction + write blocked
        member_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="member", actor_email="maya@sec.test", pool=pool
            )
        )
        m_res = _call(member_srv, "get_goals_drawer", {"period": "FY27 Q4"}).structured_content
        assert m_res["can_edit"] is False
        assert m_res["demo_public"] is False
        assert forbidden_keys.isdisjoint(m_res.keys())
        assert m_res["viewer_quota"]["amount"] == 1_200_000.0
        assert "sam@sec.test" not in json.dumps(m_res)
        with pytest.raises(Exception, match="capability|owner|read-only|Access"):
            _call(
                member_srv,
                "save_goals_slice",
                {"action": "save", "changes": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 100}]},
            )

        # C) Explicitly owner_email-scoped viewer: team_target omitted (None), own quota only!
        scoped_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="viewer", actor_email="sam@sec.test", actor_user_id=scoped_viewer_uid, pool=pool
            )
        )
        s_res = _call(scoped_srv, "get_goals_drawer", {"period": "FY27 Q4"}).structured_content
        assert s_res["team_target"] is None
        assert s_res["viewer_quota"]["amount"] == 1_100_000.0
        assert forbidden_keys.isdisjoint(s_res.keys())
        assert "5000000" not in json.dumps(s_res)
        assert "maya@sec.test" not in json.dumps(s_res)

        # D) Blank actor_email workspace-wide viewer: zero peer rep quotas leaked!
        blank_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="viewer", actor_email=None, actor_user_id=blank_email_uid, pool=pool
            )
        )
        b_res = _call(blank_srv, "get_goals_drawer", {"period": "FY27 Q4"}).structured_content
        assert b_res["viewer_quota"] is None
        assert b_res["team_target"]["effective"] == 5_000_000.0
        assert "maya@sec.test" not in json.dumps(b_res)

        # E) Revoked package viewer fails closed even with workspace_memberships
        revoked_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="viewer", actor_email="revoked@sec.test", actor_user_id=revoked_viewer_uid, pool=pool
            )
        )
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call(revoked_srv, "get_goals_drawer", {"period": "FY27 Q4"})

        # F) TOCTOU demoted writer.actor inside open_writer fails closed with zero DB writes!
        class DemotingAuthProvider(LocalSingleTenantAuthProvider):
            @contextmanager
            def open_writer(self, actor: ActorContext):
                with self._get_pool().transaction(read_only=False) as conn:
                    demoted = ActorContext(
                        team_id=actor.team_id,
                        actor_role="viewer",
                        actor_email=actor.actor_email,
                        scopes=("packages:run",),
                    )
                    yield Reader(conn, demoted.team_id, actor=demoted)

        demoted_srv = create_server(
            auth_provider=DemotingAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="owner@sec.test", pool=pool
            )
        )
        with pytest.raises(Exception, match="capability|owner|read-only|Access"):
            _call(
                demoted_srv,
                "save_goals_slice",
                {"action": "save", "changes": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 9_999_999}]},
            )
        # Confirm DB team target was NOT mutated
        with pool.transaction(read_only=True) as conn:
            ver_cnt = conn.execute("SELECT COUNT(*) AS n FROM public.goal_versions WHERE team_id = %s", (team_id,)).fetchone()["n"]
            assert ver_cnt == 1
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DROP TABLE IF EXISTS public.workspace_memberships")
        pool.close()


# =============================================================================
# 4. Demo Showcase Mode Read-Only + Write Rejection + tools/list 38 KB Budget
# =============================================================================


def test_pr3_demo_mode_showcase_and_tools_list_budget():
    assert len(STAGE1_INSTRUCTIONS) <= 2_400
    server = create_server(demo=True)

    # Verify tools/list budget <= 38,000 B with 21 model + 9 app-only tools
    tools = _list_tools(server)
    serialized = json.dumps(
        [t.model_dump(by_alias=True, exclude_none=True) for t in tools],
        separators=(",", ":"),
    ).encode("utf-8")
    assert len(serialized) <= 38_000, f"tools/list exceeded 38 KB: {len(serialized)} B"
    app_only = {t.name for t in tools if ((t.meta or {}).get("ui") or {}).get("visibility") == ["app"]}
    assert {"get_goals_drawer", "save_goals_slice"} <= app_only
    assert len(tools) - len(app_only) == 21

    # Demo get_goals_drawer returns full read-only showcase payload (`demo_public=True`)
    demo_rp = _call(server, "get_goals_drawer", {"package_name": "sales_analytics"}).structured_content
    assert demo_rp["can_edit"] is False
    assert demo_rp["view_only"] is True
    assert demo_rp["demo_public"] is True
    assert demo_rp["active"]["period"] == "FY27 Q4"
    assert demo_rp["hero"]["effective_target"] == 750_000.0
    assert demo_rp["next_quarter"]["effective_target"] == 825_000.0
    assert len(demo_rp["owners"]) == 6
    assert len(demo_rp["versions"]) >= 1

    # Demo hierarchy showcase works for sales_forecast
    demo_hf = _call(server, "get_goals_drawer", {"package_name": "sales_forecast"}).structured_content
    assert demo_hf["demo_public"] is True
    assert demo_hf["supports_hierarchy"] is True
    assert demo_hf["hierarchy"] is not None
    assert len(demo_hf["hierarchy"]["nodes"]) >= 1

    # Demo writes MUST fail closed
    with pytest.raises(Exception, match="read-only|capability|owner|Access"):
        _call(
            server,
            "save_goals_slice",
            {"action": "save", "changes": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 2_000_000}]},
        )


# =============================================================================
# 5. Dashboard Entry-Point Metadata (Team-Only, Missing Q+1, Sample Goals)
# =============================================================================


def test_pr3_dashboard_builder_entry_point_metadata_and_sample_drawer(pg_conn: psycopg.Connection):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Entry Co", timezone="America/Chicago")
    _set_state(pg_conn, team_id, "hubspot.portal_id", "9202002")
    _set_state(pg_conn, team_id, "hubspot.pipeline_id", "default")
    _set_state(pg_conn, team_id, "hubspot.last_poll_at", "2026-11-18T18:00:00+00:00")
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
        (team_id,),
    )
    _seed_rep(pg_conn, team_id, email="maya@ep.test", name="Maya Lin", owner_id="o1")

    # Prior Q win so sample goals compute cleanly when 0 real goals exist
    _seed_deal(
        pg_conn, team_id, hubspot_id="ep_q3_w", dealname="Q3 Win", amount=400_000,
        dealstage="Closed won", closedate=datetime(2026, 9, 15, 18, 0, tzinfo=UTC),
        owner_email="maya@ep.test", owner_id="o1", pipeline_id="default",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="ep_q4_w", dealname="Q4 Win", amount=500_000,
        dealstage="Closed won", closedate=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
        owner_email="maya@ep.test", owner_id="o1", pipeline_id="default",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="ep_q4_o", dealname="Q4 Open", amount=1_000_000,
        dealstage="Proposal", closedate=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
        owner_email="maya@ep.test", owner_id="o1", pipeline_id="default",
    )
    _seed_deal(
        pg_conn, team_id, hubspot_id="ep_q1_o", dealname="Q1 Open", amount=800_000,
        dealstage="Qualified", closedate=datetime(2027, 3, 15, 18, 0, tzinfo=UTC),
        owner_email="maya@ep.test", owner_id="o1", pipeline_id="default",
    )

    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@ep.test")

    # 1) Zero real goals -> sample goals in drawer AND dashboard_builder entry points
    from forkops_core.goals.drawer import build_goals_drawer

    samp_drawer = build_goals_drawer(reader, period="FY27 Q4", pipeline_id="default")
    assert samp_drawer["hero"]["is_sample"] is True
    assert samp_drawer["hero"]["sample_target"] == 460_000.0  # $400k * 1.15 rounded to $5k
    assert samp_drawer["hero"]["provenance"] == {
        "kind": "sample",
        "label": "Sample — not saved",
        "version": None,
        "is_confirmed": False,
    }

    rp_samp = rp_adapter.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18")
    bundle_samp = build_revenue_pulse_bundle(reader, rp_samp, is_owner=True)
    ep_samp = bundle_samp["dash_result"]["goals_entry_points"]
    assert ep_samp["is_sample"] is True
    assert ep_samp["missing_q1_goal"] is True
    assert ep_samp["target_period"] == "FY28 Q1"
    assert ep_samp["missing_q1_callout"] == "No FY28 Q1 goal configured"
    assert bundle_samp["base_dashboard"]["goals_entry_points"] == ep_samp

    # 2) Team-only $5M (0 rep quotas) + missing Q+1 -> team_only_no_rep_quotas=True & missing_q1_goal=True
    save_goals_slice_db(
        pg_conn,
        team_id,
        [GoalSliceChange(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("5000000"))],
        actor_email="owner@ep.test",
    )
    rp_team_only = rp_adapter.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18")
    bundle_team = build_revenue_pulse_bundle(reader, rp_team_only, is_owner=True)
    ep_team = bundle_team["dash_result"]["goals_entry_points"]
    assert ep_team["is_sample"] is False
    assert ep_team["team_only_no_rep_quotas"] is True
    assert bundle_team["dash_result"]["overview"]["team_only_no_rep_quotas"] is True
    assert ep_team["missing_q1_goal"] is True
    assert bundle_team["dash_result"]["forward_coverage"]["missing_q1_goal"] is True


def test_pr3_zero_cold_start_circular_imports():
    """Verify every cold-start entrypoint imports cleanly without circular-import crashes."""
    import subprocess
    import sys

    for stmt in (
        "import forkops_core.packages.engine_helpers",
        "import forkops_core.mcp.executor",
        "import forkops_core.cli.main",
        "from forkops_core.goals import build_goals_drawer; assert callable(build_goals_drawer)",
        "from forkops_core.goals.drawer import build_goals_drawer; assert callable(build_goals_drawer)",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Cold-start import failed for {stmt!r}:\n{proc.stderr}"


def test_pr3_hierarchy_splits_combined_name_and_segment_without_duplication(pg_database_url: str):
    """Combined 'Name · Segment' display_name splits cleanly into display_name and role_label."""
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    try:
        with pool.transaction(read_only=False) as conn:
            Store(conn, team_id).ensure_workspace(name="Split Label Org", timezone="America/Chicago")
            conn.execute(
                "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
                (team_id,),
            )
            prog_id = uuid4()
            conn.execute(
                "INSERT INTO public.forecast_programs (team_id, program_id, slug, title, pipeline_id) VALUES (%s, %s, 'default', 'Sales', 'default')",
                (team_id, prog_id),
            )
            nids = {k: uuid4() for k in ("cro", "vp_comm", "rep_maya")}
            for nk, pk, depth, lbl, nt, dn, em in (
                ("cro", None, 0, "CRO", "rollup", "Dana Voss · CRO", "cro@split-label.test"),
                ("vp_comm", "cro", 1, "VP", "rollup", "Ellis Park · Commercial & Strategic", "vp@split-label.test"),
                ("rep_maya", "vp_comm", 2, "AE", "rep", "Maya Chen", "maya@split-label.test"),
            ):
                conn.execute(
                    """
                    INSERT INTO public.forecast_hierarchy_nodes (
                        team_id, program_id, node_id, node_key, parent_node_id,
                        layer_depth, layer_label, node_type, display_name, owner_email
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (team_id, prog_id, nids[nk], nk, nids[pk] if pk else None, depth, lbl, nt, dn, em),
                )
        server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="owner@split-label.test", pool=pool
            )
        )
        drawer = _call(
            server,
            "get_goals_drawer",
            {"package_name": "sales_forecast", "period": "FY27 Q4"},
        ).structured_content
        roots = drawer["hierarchy"]["nodes"]
        assert roots[0]["display_name"] == "Dana Voss"
        assert roots[0]["role_label"] == "CRO"
        vp = roots[0]["children"][0]
        assert vp["display_name"] == "Ellis Park"
        assert vp["role_label"] == "Commercial & Strategic"
        rep = vp["children"][0]
        assert rep["display_name"] == "Maya Chen"
        assert rep["role_label"] == "AE"
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.forecast_hierarchy_nodes WHERE team_id = %s", (team_id,))
            conn.execute("DELETE FROM public.forecast_programs WHERE team_id = %s", (team_id,))
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
        pool.close()
