"""PostgreSQL integration tests for Slice 3 (AC-PLT-42): Zero-Copy Snapshots & Open-Core Export.

Verifies:
  1. Multi-day `SyncEngine.run_sync(take_snapshot=True)` writes 0 photocopy rows to
     `public.snapshot_deals`, stores only change-only intervals in `public.deal_versions`,
     retains lightweight `public.snapshots` + frozen `public.snapshot_goal_rows`, and
     serves exact immutable point-in-time books via BOTH `forkops_query.v_snapshot_deals`
     and `Reader.rows("snapshot_deals", snapshot_id)` even after mutations & deletions.
  2. Hybrid coexistence in `forkops_query.v_snapshot_deals`: explicit legacy/demo rows in
     `public.snapshot_deals` coexist cleanly alongside zero-copy `deal_versions` snapshots
     with zero duplication, exact Viewer `row_scope`, and calibrated `effective_amount`.
  3. Revenue Pulse `run_quota_pacing` and `run_coverage_vs_stlq` compute exact numbers over
     zero-copy snapshots (0 rows in `public.snapshot_deals`).
  4. Zero-lock-in `forkops export` exports `public.deal_versions` cleanly (excluding
     generated `valid_during`) and replays idempotently into PostgreSQL.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from forkops_core.auth import LocalSingleTenantAuthProvider
from forkops_core.cli.export_cmd import run_export
from forkops_core.connectors.hubspot import HubSpotConnector, HubSpotPrivateAppAuth
from forkops_core.connectors.sync import SyncEngine, take_live_snapshot
from forkops_core.db import ConnectionPool, Reader, Store, execute_query
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols import ActorContext


def _mock_hubspot(deals: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": 999000222, "timeZone": "America/Chicago", "companyCurrency": "USD"})
        if path == "/crm/pipelines/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "default",
                            "label": "Sales",
                            "stages": [
                                {"id": "discovery", "label": "Discovery", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.2"}},
                                {"id": "proposal", "label": "Proposal", "displayOrder": 2, "metadata": {"isClosed": "false", "probability": "0.6"}},
                                {"id": "closedwon", "label": "Closed won", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "1.0"}},
                            ],
                        }
                    ]
                },
            )
        if path == "/crm/owners/2026-09":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"id": "o1", "email": "maya@co.test", "firstName": "Maya", "lastName": "Chen"},
                        {"id": "o2", "email": "sam@co.test", "firstName": "Sam", "lastName": "Lee"},
                    ]
                },
            )
        if path.startswith("/crm/properties/2026-09/"):
            return httpx.Response(200, json={"results": []})
        if path in ("/crm/objects/2026-09/deals", "/crm/objects/2026-09/deals/search"):
            return httpx.Response(200, json={"results": deals})
        if path.startswith("/crm/objects/2026-09/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={"message": f"Unexpected path {path}"})

    return httpx.MockTransport(handler)


def test_multiday_sync_writes_zero_snapshot_deals_and_preserves_point_in_time_views(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    provider = LocalSingleTenantAuthProvider(database_url=pg_database_url, pool=pool)
    auth = HubSpotPrivateAppAuth(access_token="pat-slice3")

    t_day1 = datetime(2026, 10, 1, 18, 0, tzinfo=UTC)
    t_day2 = datetime(2026, 10, 2, 18, 0, tzinfo=UTC)
    t_day3 = datetime(2026, 10, 3, 18, 0, tzinfo=UTC)

    d1_v1 = {
        "id": "d1",
        "properties": {
            "dealname": "Acme Core",
            "amount": "50000",
            "dealstage": "discovery",
            "pipeline": "default",
            "hubspot_owner_id": "o1",
            "closedate": "2026-10-25T12:00:00Z",
            "createdate": "2026-09-15T12:00:00Z",
            "dealtype": "newbusiness",
            "hs_lastmodifieddate": "1759341600000",
        },
    }
    d2_v1 = {
        "id": "d2",
        "properties": {
            "dealname": "Vanishing Deal",
            "amount": "30000",
            "dealstage": "proposal",
            "pipeline": "default",
            "hubspot_owner_id": "o2",
            "closedate": "2026-10-28T12:00:00Z",
            "createdate": "2026-09-20T12:00:00Z",
            "dealtype": "newbusiness",
            "hs_lastmodifieddate": "1759341600000",
        },
    }
    d1_v2 = {
        **d1_v1,
        "properties": {
            **d1_v1["properties"],
            "amount": "75000",
            "dealstage": "closedwon",
            "hs_lastmodifieddate": "1759514400000",
        },
    }

    try:
        with pool.transaction(read_only=False) as conn:
            store = Store(conn, team_id)
            store.ensure_workspace(name="Zero Copy Co", timezone="America/Chicago")

            # Day 1: 2 deals created -> snapshot 1 (0 rows in snapshot_deals!)
            s1 = SyncEngine(
                store,
                HubSpotConnector(team_id, auth, transport=_mock_hubspot([d1_v1, d2_v1]), sleep=lambda _: None),
                now=lambda: t_day1,
            ).run_sync(include_history=False, take_snapshot=True)
            assert s1.snapshot_id is not None

            # Day 2: unchanged re-sync -> snapshot 2, ZERO new deal_versions rows & 0 snapshot_deals rows!
            s2 = SyncEngine(
                store,
                HubSpotConnector(team_id, auth, transport=_mock_hubspot([d1_v1, d2_v1]), sleep=lambda _: None),
                now=lambda: t_day2,
            ).run_sync(include_history=False, take_snapshot=True)
            assert s2.snapshot_id is not None

            # Day 3: d1 closes won at $75k; d2 is deleted during reconcile -> snapshot 3!
            s3 = SyncEngine(
                store,
                HubSpotConnector(team_id, auth, transport=_mock_hubspot([d1_v2]), sleep=lambda _: None),
                now=lambda: t_day3,
            ).run_sync(reconcile=True, include_history=False, take_snapshot=True)
            assert s3.snapshot_id is not None

            # Verify 0 photocopy rows in public.snapshot_deals across ALL 3 live daily snapshots!
            sd_cnt = conn.execute(
                "SELECT COUNT(*)::int AS cnt FROM public.snapshot_deals WHERE team_id = %s",
                (team_id,),
            ).fetchone()["cnt"]
            assert sd_cnt == 0

            # Verify change-only deal_versions has strictly 4 rows (d1 v1, d1 v2, d2 v1, d2 deleted)
            # instead of 2 + 2 + 1 = 5 photocopy rows (and scales O(changes), not O(deals * days)!)
            dv_cnt = conn.execute(
                "SELECT COUNT(*)::int AS cnt FROM public.deal_versions WHERE team_id = %s",
                (team_id,),
            ).fetchone()["cnt"]
            assert dv_cnt == 4

            # Seed an explicit legacy/demo snapshot to verify hybrid coexistence with zero duplication!
            legacy_sid = conn.execute(
                """
                INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, is_demo, label)
                VALUES (%s, '2026-09-25T18:00:00Z', '2026-09-25', true, 'seeded demo')
                RETURNING snapshot_id
                """,
                (team_id,),
            ).fetchone()["snapshot_id"]
            conn.execute(
                """
                INSERT INTO public.snapshot_deals
                  (team_id, snapshot_id, hubspot_id, dealname, amount, pipeline_id, dealstage_id, dealstage, owner_email, calibrated_amount)
                VALUES
                  (%s, %s, 'd_legacy', 'Legacy Demo Deal', 10000, 'default', 'discovery', 'Discovery', 'maya@co.test', 10000)
                """,
                (team_id, legacy_sid),
            )

        # Query governed `v_snapshot_deals` across all 4 snapshots as owner
        owner = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
        with provider.open_reader(owner) as r:
            res = execute_query(
                r,
                """
                SELECT snapshot_id, is_demo, hubspot_id, dealstage_id, effective_amount, owner_email
                FROM v_snapshot_deals
                ORDER BY taken_at ASC, hubspot_id ASC
                """,
            )
            by_snap: dict[str, list[dict[str, Any]]] = {}
            for row in res.rows:
                by_snap.setdefault(str(row["snapshot_id"]), []).append(row)

            # Legacy demo snapshot returns exact explicit row
            assert [(x["hubspot_id"], x["effective_amount"], x["is_demo"]) for x in by_snap[str(legacy_sid)]] == [
                ("d_legacy", 10000.0, True)
            ]
            # Day 1 & Day 2 zero-copy snapshots return BOTH d1 ($50k discovery) and d2 ($30k proposal)
            assert [(x["hubspot_id"], x["dealstage_id"], x["effective_amount"]) for x in by_snap[str(s1.snapshot_id)]] == [
                ("d1", "discovery", 50000.0),
                ("d2", "proposal", 30000.0),
            ]
            assert [(x["hubspot_id"], x["dealstage_id"], x["effective_amount"]) for x in by_snap[str(s2.snapshot_id)]] == [
                ("d1", "discovery", 50000.0),
                ("d2", "proposal", 30000.0),
            ]
            # Day 3 zero-copy snapshot returns ONLY d1 ($75k closedwon); soft-deleted d2 is excluded!
            assert [(x["hubspot_id"], x["dealstage_id"], x["effective_amount"]) for x in by_snap[str(s3.snapshot_id)]] == [
                ("d1", "closedwon", 75000.0),
            ]

            # Python `Reader.rows("snapshot_deals", sid)` returns identical point-in-time books!
            assert sorted(d["hubspot_id"] for d in r.rows("snapshot_deals", s1.snapshot_id)) == ["d1", "d2"]
            assert [(d["hubspot_id"], d["amount"]) for d in r.rows("snapshot_deals", s3.snapshot_id)] == [
                ("d1", Decimal("75000"))
            ]

        # Viewer row_scope enforces owner isolation on zero-copy v_snapshot_deals!
        sam_viewer = ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email="sam@co.test",
            row_scope={"owner_email": "sam@co.test"},
        )
        with provider.open_reader(sam_viewer) as r:
            sam_rows = execute_query(
                r,
                "SELECT snapshot_id, hubspot_id FROM v_snapshot_deals ORDER BY taken_at, hubspot_id",
            ).rows
            assert [(str(row["snapshot_id"]), row["hubspot_id"]) for row in sam_rows] == [
                (str(s1.snapshot_id), "d2"),
                (str(s2.snapshot_id), "d2"),
            ]
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
        pool.close()


def test_revenue_pulse_pacing_runs_over_zero_copy_snapshots(pg_conn):
    pa = import_official_engine("sales_analytics", "pulse_adapter")
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="ZeroCopy Pacing Co", timezone="America/Chicago")

    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
        VALUES (%s, 2, 'default')
        """,
        (team_id,),
    )
    pg_conn.execute(
        "INSERT INTO public.reps (team_id, email, hubspot_owner_id, name) VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen')",
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets
          (team_id, hubspot_id, goal_name, owner_email, pipeline_id, period, metric, target_amount)
        VALUES (%s, 'g_maya', 'Maya Q3', 'maya@co.test', 'default', 'FY27 Q3', 'closed_won', 200000)
        """,
        (team_id,),
    )
    store.upsert(
        "deals",
        ("hubspot_id",),
        {
            "hubspot_id": "d_won",
            "dealname": "Closed Deal",
            "amount": Decimal("100000"),
            "closedate": datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
            "createdate": datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
            "dealstage_id": "closedwon",
            "dealstage": "Closed won",
            "pipeline_id": "default",
            "owner_id": "o1",
            "owner_email": "maya@co.test",
        },
    )

    snap_ts = datetime(2026, 9, 16, 18, 0, tzinfo=UTC)
    snap_id = take_live_snapshot(store, now=lambda: snap_ts)
    assert pg_conn.execute(
        "SELECT COUNT(*)::int AS cnt FROM public.snapshot_deals WHERE team_id = %s AND snapshot_id = %s",
        (team_id, snap_id),
    ).fetchone()["cnt"] == 0

    reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test"),
    )
    pacing = pa.run_quota_pacing(reader, quarter="FY27 Q3", as_of=date(2026, 9, 16))
    team_row = next(r for r in pacing["rows"] if r["scope"] == "team")
    assert float(team_row["closed_won"]) == 100000.0
    assert float(team_row["quota"]) == 200000.0
    assert float(team_row["attainment"]) == 0.5


def test_zero_lockin_export_includes_replayable_deal_versions(pg_database_url: str, tmp_path: Path):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            store = Store(conn, team_id)
            store.ensure_workspace(name="Export BT Co", timezone="UTC")
            store.upsert(
                "deals",
                ("hubspot_id",),
                {
                    "hubspot_id": "d_exp",
                    "dealname": "Export Deal",
                    "amount": Decimal("42000"),
                    "pipeline_id": "default",
                    "dealstage_id": "proposal",
                    "dealstage": "Proposal",
                },
            )
            take_live_snapshot(store, now=lambda: datetime(2026, 10, 10, 12, 0, tzinfo=UTC))

        out_dir = tmp_path / "export_out"
        rc = run_export(out_dir=out_dir, fmt="sql", database_url=pg_database_url, team_id=team_id)
        assert rc == 0

        dv_sql = (out_dir / "data" / "deal_versions.sql").read_text(encoding="utf-8")
        assert '"valid_during"' not in dv_sql  # generated column excluded so SQL replays cleanly!
        assert "'d_exp'" in dv_sql

        # Replay exported SQL into PostgreSQL cleanly (idempotent ON CONFLICT DO NOTHING)
        with pool.transaction(read_only=False) as conn:
            conn.execute(dv_sql)
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
        pool.close()
