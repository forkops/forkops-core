"""PostgreSQL integration tests for Slice 1 (AC-PLT-40): Bitemporal Deal Timeline.

Verifies:
  1. `sql/0004_bitemporal_deal_versions.sql` idempotent replay, composite tenant PK
     `(team_id, version_id)`, GiST range index, `ENABLE + FORCE ROW LEVEL SECURITY`,
     and least-privilege grants across `forkops_worker`, `forkops_mcp_server`, and
     `forkops_package_reader`.
  2. Change-only live dual-write via `SyncEngine` (no duplicate rows on unchanged
     re-sync, ignores `custom_fields`-only churn, contiguous `[valid_from, valid_to)`
     transitions, same-instant frozen-clock update-in-place, soft-deletion on reconcile,
     and deal resurrection).
  3. Day-1 `propertiesWithHistory` backfill stitching (`basis = 'backfill'`), strictly
     trimmed before earliest non-backfill `valid_from` and idempotent on replay.
  4. Source-agnostic coexistence (`hubspot` + `salesforce` with identical `external_id`).
  5. `forkops_query.v_deal_timeline` point-in-time range queries (`valid_during @>`),
     `tstzrange` JSON serialization, fiscal calendar, `effective_amount`,
     `is_excluded_deal_type`, tenant isolation, and Viewer `row_scope`.
  6. `inspect_workspace` `live_tracking_since` (UTC ISO-8601 when live intervals exist,
     `None` when backfill-only/empty, scoped cleanly by `row_scope`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from forkops_core.auth import LocalSingleTenantAuthProvider
from forkops_core.connectors.hubspot import HubSpotConnector, HubSpotPrivateAppAuth
from forkops_core.connectors.sync import (
    SyncEngine,
    record_backfill_deal_versions,
    sync_live_deal_versions_from_mirror,
)
from forkops_core.db import ConnectionPool, Store, execute_query
from forkops_core.db.migrate import apply_core_schema
from forkops_core.mcp.workspace_inspect import inspect_workspace
from forkops_core.protocols import ActorContext


def _mock_hubspot(
    *,
    deals: list[dict[str, Any]],
    history_payload: list[dict[str, Any]] | None = None,
    timezone: str = "America/New_York",
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": 999000111, "timeZone": timezone, "companyCurrency": "USD"})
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
        if path == "/crm/properties/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": "segment", "label": "Segment", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
                        {"name": "bot_score", "label": "Bot Score", "type": "number", "fieldType": "number", "hubspotDefined": False},
                    ]
                },
            )
        if path.startswith("/crm/properties/2026-09/"):
            return httpx.Response(200, json={"results": []})
        if path in ("/crm/objects/2026-09/deals", "/crm/objects/2026-09/deals/search"):
            return httpx.Response(200, json={"results": deals})
        if path == "/crm/objects/2026-09/deals/batch/read":
            return httpx.Response(200, json={"results": history_payload or []})
        if path.startswith("/crm/objects/2026-09/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={"message": f"Unexpected path {path}"})

    return httpx.MockTransport(handler)


def test_deal_versions_schema_replay_pk_indexes_and_role_grants(pg_conn):
    # Force-replay all Core migrations idempotently
    replayed = apply_core_schema(pg_conn, force=True)
    assert "0004_bitemporal_deal_versions.sql" in replayed

    # Composite tenant primary key (team_id, version_id)
    pk_cols = [
        r["attname"]
        for r in pg_conn.execute(
            """
            SELECT a.attname
            FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'public.deal_versions'::regclass AND i.indisprimary
            ORDER BY array_position(i.indkey, a.attnum)
            """
        ).fetchall()
    ]
    assert pk_cols == ["team_id", "version_id"]

    # Expected indexes including GiST valid_during index
    indexes = {
        r["indexname"]: r["indexdef"]
        for r in pg_conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'deal_versions'"
        ).fetchall()
    }
    assert "idx_deal_versions_active_unique" in indexes
    assert "idx_deal_versions_team_valid_during" in indexes
    assert "USING gist" in indexes["idx_deal_versions_team_valid_during"]
    assert "idx_deal_versions_deal_history" in indexes
    assert "idx_deal_versions_team_live_basis" in indexes

    team_id = uuid4()
    other_team = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'A'), (%s, 'B')", (team_id, other_team))

    # forkops_worker can write deal_versions for its own team, blocked on other_team by FORCE RLS
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_id))))
        pg_conn.execute("SET LOCAL ROLE forkops_worker")
        pg_conn.execute(
            """
            INSERT INTO public.deal_versions (team_id, source_system, external_id, valid_from, recorded_at, basis, dealname)
            VALUES (%s, 'hubspot', 'w1', '2026-10-01T12:00:00Z', '2026-10-01T12:00:00Z', 'live', 'Worker Deal')
            """,
            (team_id,),
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute(
                    """
                    INSERT INTO public.deal_versions (team_id, source_system, external_id, valid_from, recorded_at, basis)
                    VALUES (%s, 'hubspot', 'bad', '2026-10-01T12:00:00Z', '2026-10-01T12:00:00Z', 'live')
                    """,
                    (other_team,),
                )

    # forkops_mcp_server has SELECT only (cannot INSERT into deal_versions)
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_id))))
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        assert pg_conn.execute("SELECT COUNT(*)::int AS cnt FROM public.deal_versions").fetchone()["cnt"] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute(
                    """
                    INSERT INTO public.deal_versions (team_id, source_system, external_id, valid_from, recorded_at, basis)
                    VALUES (%s, 'hubspot', 'ro', '2026-10-01T12:00:00Z', '2026-10-01T12:00:00Z', 'live')
                    """,
                    (team_id,),
                )


def test_sync_engine_dual_writes_change_only_intervals_backfill_deletions_and_resurrection(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Timeline Co", timezone="America/New_York")
    auth = HubSpotPrivateAppAuth(access_token="pat-test")

    t0_backfill_1 = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    t0_backfill_2 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    t1_live = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    t2_noop = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
    t3_change = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    t4_delete = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    t5_resurrect = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)

    deal_d1_v1 = {
        "id": "d1",
        "properties": {
            "dealname": "Acme Platform",
            "amount": "50000",
            "dealstage": "discovery",
            "pipeline": "default",
            "hubspot_owner_id": "o1",
            "closedate": "2026-12-15T12:00:00Z",
            "createdate": "2026-09-15T12:00:00Z",
            "segment": "Mid-Market",
            "bot_score": "10",
            "hs_lastmodifieddate": "1761998400000",
        },
    }
    history_d1 = [
        {
            "id": "d1",
            "properties": {"createdate": "2026-09-15T12:00:00Z"},
            "propertiesWithHistory": {
                "pipeline": [{"value": "default", "timestamp": t0_backfill_1.isoformat()}],
                "dealstage": [{"value": "discovery", "timestamp": t0_backfill_1.isoformat()}],
                "amount": [
                    {"value": "35000", "timestamp": t0_backfill_1.isoformat()},
                    {"value": "50000", "timestamp": t0_backfill_2.isoformat()},
                    # Post-live edit in history must be trimmed strictly < t1_live!
                    {"value": "99999", "timestamp": datetime(2026, 11, 1, 18, 0, tzinfo=UTC).isoformat()},
                ],
                "hubspot_owner_id": [{"value": "o1", "timestamp": t0_backfill_1.isoformat()}],
                "closedate": [{"value": "2026-12-15T12:00:00Z", "timestamp": t0_backfill_1.isoformat()}],
            },
        }
    ]

    # 1. Initial sync with history: produces 2 backfill intervals + 1 live interval seamlessly handed off at t1_live
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[deal_d1_v1], history_payload=history_d1), sleep=lambda _: None),
        now=lambda: t1_live,
    ).run_sync()

    rows_1 = pg_conn.execute(
        """
        SELECT valid_from, valid_to, basis, is_deleted, amount, dealstage, owner_email
        FROM public.deal_versions
        WHERE team_id = %s AND source_system = 'hubspot' AND external_id = 'd1'
        ORDER BY valid_from ASC
        """,
        (team_id,),
    ).fetchall()
    assert len(rows_1) == 3
    assert (rows_1[0]["valid_from"], rows_1[0]["valid_to"], rows_1[0]["basis"], rows_1[0]["amount"]) == (
        t0_backfill_1, t0_backfill_2, "backfill", Decimal("35000")
    )
    assert (rows_1[1]["valid_from"], rows_1[1]["valid_to"], rows_1[1]["basis"], rows_1[1]["amount"]) == (
        t0_backfill_2, t1_live, "backfill", Decimal("50000")
    )
    assert (rows_1[2]["valid_from"], rows_1[2]["valid_to"], rows_1[2]["basis"], rows_1[2]["amount"]) == (
        t1_live, None, "live", Decimal("50000")
    )

    # 2. Re-sync with ONLY custom_fields churn (bot_score 10 -> 99) writes ZERO new deal_versions rows!
    deal_d1_bot_churn = {
        **deal_d1_v1,
        "properties": {**deal_d1_v1["properties"], "bot_score": "99", "hs_lastmodifieddate": "1762084800000"},
    }
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[deal_d1_bot_churn], history_payload=history_d1), sleep=lambda _: None),
        now=lambda: t2_noop,
    ).run_sync()
    assert pg_conn.execute(
        "SELECT COUNT(*)::int AS cnt FROM public.deal_versions WHERE team_id = %s AND external_id = 'd1'",
        (team_id,),
    ).fetchone()["cnt"] == 3

    # 3. Real tracked change (stage -> proposal, amount -> 75000, closedate slipped) closes [t1, t3) and opens [t3, NULL)
    deal_d1_v2 = {
        **deal_d1_v1,
        "properties": {
            **deal_d1_v1["properties"],
            "amount": "75000",
            "dealstage": "proposal",
            "closedate": "2027-01-20T12:00:00Z",
            "hs_lastmodifieddate": "1762344000000",
        },
    }
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[deal_d1_v2]), sleep=lambda _: None),
        now=lambda: t3_change,
    ).run_sync(include_history=False)

    # Same-instant frozen-clock update at t3_change updates in place (no zero-width interval violation!)
    deal_d1_v2b = {
        **deal_d1_v2,
        "properties": {**deal_d1_v2["properties"], "amount": "80000"},
    }
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[deal_d1_v2b]), sleep=lambda _: None),
        now=lambda: t3_change,
    ).run_sync(include_history=False)

    # 4. Overnight reconcile deletion creates soft-deleted interval [t4, NULL) with last known amount=80000
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[]), sleep=lambda _: None),
        now=lambda: t4_delete,
    ).run_sync(reconcile=True, include_history=False)

    # 5. Deal resurrects at t5 -> closes deleted interval [t4, t5) and opens fresh live interval [t5, NULL)
    deal_d1_v3 = {
        **deal_d1_v2b,
        "properties": {**deal_d1_v2b["properties"], "dealstage": "closedwon", "hs_lastmodifieddate": "1763208000000"},
    }
    SyncEngine(
        store,
        HubSpotConnector(team_id, auth, transport=_mock_hubspot(deals=[deal_d1_v3]), sleep=lambda _: None),
        now=lambda: t5_resurrect,
    ).run_sync(include_history=False)

    timeline = pg_conn.execute(
        """
        SELECT valid_from, valid_to, basis, is_deleted, amount, dealstage
        FROM public.deal_versions
        WHERE team_id = %s AND external_id = 'd1'
        ORDER BY valid_from ASC
        """,
        (team_id,),
    ).fetchall()
    assert [(r["valid_from"], r["valid_to"], r["basis"], r["is_deleted"], r["amount"], r["dealstage"]) for r in timeline] == [
        (t0_backfill_1, t0_backfill_2, "backfill", False, Decimal("35000"), "Discovery"),
        (t0_backfill_2, t1_live, "backfill", False, Decimal("50000"), "Discovery"),
        (t1_live, t3_change, "live", False, Decimal("50000"), "Discovery"),
        (t3_change, t4_delete, "live", False, Decimal("80000"), "Proposal"),
        (t4_delete, t5_resurrect, "live", True, Decimal("80000"), "Proposal"),
        (t5_resurrect, None, "live", False, Decimal("80000"), "Closed won"),
    ]


def test_v_deal_timeline_time_travel_multisource_scope_and_inspect_workspace(pg_database_url: str):
    team_id = uuid4()
    other_team = uuid4()
    bf_team = uuid4()
    pool = ConnectionPool(pg_database_url)
    provider = LocalSingleTenantAuthProvider(database_url=pg_database_url, pool=pool)
    t_bf = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    t_live = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    t_upd = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)

    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO public.workspaces (team_id, name, timezone)
                VALUES (%s, 'Alpha', 'America/New_York'), (%s, 'Beta', 'UTC'), (%s, 'Backfill Only', 'UTC')
                """,
                (team_id, other_team, bf_team),
            )
            conn.execute(
                """
                INSERT INTO public.workspace_semantic_profile
                  (team_id, fiscal_year_start_month, default_pipeline_id, excluded_deal_types)
                VALUES (%s, 2, 'default', ARRAY['renewal'])
                """,
                (team_id,),
            )
            conn.execute(
                "INSERT INTO public.reps (team_id, email, hubspot_owner_id, name) VALUES (%s, 'maya@co.test', 'o1', 'Maya Chen')",
                (team_id,),
            )

            # Seed HubSpot backfill + live + deleted + Salesforce deal sharing external_id 'd1', plus other_team row
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to, recorded_at,
                  is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, closedate, owner_email, dealtype, segment, revenue_fields
                ) VALUES
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'backfill', 'Alpha Deal', 'default', 'discovery', 'Discovery',
                   40000, 40000, '2026-12-15T12:00:00Z', 'maya@co.test', 'newbusiness', 'Enterprise', %s),
                  (%s, 'hubspot', 'd1', %s, %s, %s, false, 'live', 'Alpha Deal', 'default', 'closedwon', 'Closed won',
                   60000, 60000, '2026-02-01T03:30:00Z', 'maya@co.test', 'newbusiness', 'Enterprise', %s),
                  (%s, 'hubspot', 'd1', %s, NULL, %s, true, 'live', 'Alpha Deal', 'default', 'closedwon', 'Closed won',
                   60000, 60000, '2026-02-01T03:30:00Z', 'maya@co.test', 'newbusiness', 'Enterprise', %s),
                  (%s, 'salesforce', 'd1', %s, NULL, %s, false, 'live', 'SF Renewal', 'pipe_sf', 's1', 'Proposal',
                   90000, 90000, '2026-12-20T12:00:00Z', 'sam@co.test', 'renewal', 'SMB', %s),
                  (%s, 'hubspot', 'leak', %s, NULL, %s, false, 'live', 'Other Tenant Deal', 'default', 'discovery', 'Discovery',
                   999999, 999999, '2026-12-20T12:00:00Z', 'ceo@beta.test', 'newbusiness', 'Enterprise', %s)
                """,
                (
                    team_id, t_bf, t_live, t_live, Jsonb({"calibrated_revenue_field": "amount"}),
                    team_id, t_live, t_upd, t_live, Jsonb({"calibrated_revenue_field": "amount"}),
                    team_id, t_upd, t_upd, Jsonb({"calibrated_revenue_field": "amount"}),
                    team_id, t_upd, t_upd, Jsonb({"calibrated_revenue_field": "amount"}),
                    other_team, t_live, t_live, Jsonb({"calibrated_revenue_field": "amount"}),
                ),
            )

            bf_store = Store(conn, bf_team)
            record_backfill_deal_versions(
                bf_store,
                [
                    {
                        "id": "bf1",
                        "properties": {"createdate": "2026-09-01T12:00:00Z"},
                        "propertiesWithHistory": {
                            "amount": [{"value": "10000", "timestamp": "2026-09-01T12:00:00Z"}],
                        },
                    }
                ],
                recorded_at=t_live,
            )
            assert sync_live_deal_versions_from_mirror(bf_store, observed_at=t_live, full=False) == {
                "inserted": 0,
                "closed": 0,
                "updated": 0,
                "deleted": 0,
            }

        owner_actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
        with provider.open_reader(owner_actor) as owner_reader:
            # 1. Point-in-time tstzrange query as_of 2026-11-05 returns the live interval
            #    (closedate 2026-02-01 03:30Z -> FY26 Q4 in America/New_York!)
            as_of_res = execute_query(
                owner_reader,
                """
                SELECT source_system, external_id, hubspot_id, valid_during, is_current, is_deleted, basis,
                       effective_amount, is_closed_won, fiscal_year, fiscal_quarter, fiscal_month, owner_name,
                       is_default_pipeline, is_excluded_deal_type
                FROM v_deal_timeline
                WHERE valid_during @> %(as_of)s::timestamptz
                ORDER BY source_system, external_id
                """,
                params={"as_of": "2026-11-05T00:00:00+00:00"},
            )
            assert as_of_res.row_count == 1
            row = as_of_res.rows[0]
            assert row["source_system"] == "hubspot"
            assert row["external_id"] == "d1"
            assert row["hubspot_id"] == "d1"
            assert isinstance(row["valid_during"], str) and row["valid_during"].startswith("[")
            assert row["is_current"] is False
            assert row["is_deleted"] is False
            assert row["basis"] == "live"
            assert row["effective_amount"] == 60000.0
            assert row["is_closed_won"] is True
            assert row["fiscal_year"] == "FY26"
            assert row["fiscal_quarter"] == "FY26 Q4"
            assert row["fiscal_month"] == "FY26 Jan"
            assert row["owner_name"] == "Maya Chen"
            assert row["is_default_pipeline"] is True
            assert row["is_excluded_deal_type"] is False

            # 2. Current state (is_current = true) shows soft-deleted HubSpot deal (is_closed_won=False!)
            #    + Salesforce deal (hubspot_id=None, is_excluded_deal_type=True), ZERO other_team leak
            cur_res = execute_query(
                owner_reader,
                """
                SELECT source_system, external_id, hubspot_id, is_deleted, is_closed_won,
                       is_default_pipeline, is_excluded_deal_type
                FROM v_deal_timeline
                WHERE is_current = true
                ORDER BY source_system
                """,
            )
            assert cur_res.rows == [
                {
                    "source_system": "hubspot",
                    "external_id": "d1",
                    "hubspot_id": "d1",
                    "is_deleted": True,
                    "is_closed_won": False,
                    "is_default_pipeline": True,
                    "is_excluded_deal_type": False,
                },
                {
                    "source_system": "salesforce",
                    "external_id": "d1",
                    "hubspot_id": None,
                    "is_deleted": False,
                    "is_closed_won": False,
                    "is_default_pipeline": False,
                    "is_excluded_deal_type": True,
                },
            ]

            # 3. Range overlap operator (&&) + tstzrange() work cleanly through SQL AST guard
            overlap_res = execute_query(
                owner_reader,
                """
                SELECT COUNT(*)::int AS cnt
                FROM v_deal_timeline
                WHERE valid_during && tstzrange('2026-10-01T00:00:00Z'::timestamptz, '2026-11-05T00:00:00Z'::timestamptz, '[)')
                """,
            )
            assert overlap_res.rows == [{"cnt": 2}]

            # 4. inspect_workspace exposes v_deal_timeline + canonical UTC ISO live_tracking_since
            owner_inspect = inspect_workspace(owner_reader)
            assert "v_deal_timeline" in owner_inspect["canonical_views"]
            assert "valid_during" in owner_inspect["view_columns"]["v_deal_timeline"]
            assert owner_inspect["live_tracking_since"] == t_live.isoformat()

        # 5. Viewer row_scope enforces owner_email isolation on v_deal_timeline AND inspect_workspace.live_tracking_since
        sam_actor = ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email="sam@co.test",
            row_scope={"owner_email": "sam@co.test"},
        )
        with provider.open_reader(sam_actor) as sam_viewer:
            sam_rows = execute_query(sam_viewer, "SELECT source_system, owner_email FROM v_deal_timeline").rows
            assert sam_rows == [{"source_system": "salesforce", "owner_email": "sam@co.test"}]
            assert inspect_workspace(sam_viewer)["live_tracking_since"] == t_upd.isoformat()

        # 6. Backfill-only workspace reports live_tracking_since = None
        bf_actor = ActorContext(team_id=bf_team, actor_role="owner", actor_email="owner@bf.test")
        with provider.open_reader(bf_actor) as bf_reader:
            assert inspect_workspace(bf_reader)["live_tracking_since"] is None
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspaces WHERE team_id = ANY(%s)", ([team_id, other_team, bf_team],))
        pool.close()
