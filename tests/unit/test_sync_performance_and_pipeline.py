"""Targeted unit & Postgres tests for Core sync performance fixes and most-active pipeline selection."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from psycopg.types.json import Jsonb

from forkops_core.connectors.hubspot import (
    HubSpotConnector,
    HubSpotPrivateAppAuth,
    ReadOnlyHubSpot,
    ReadOnlyViolationError,
)
from forkops_core.connectors.sync import (
    SyncEngine,
    pending_history_ids,
    refresh_workspace_semantic_profile,
)
from forkops_core.db.store import Store


class _SpyCursor:
    def __init__(self, calls: list[tuple[Any, list[list[Any]]]]) -> None:
        self._calls = calls

    def __enter__(self) -> _SpyCursor:
        return self

    def __exit__(self, *args: Any) -> bool:
        return False

    def executemany(self, stmt: Any, params_seq: Any) -> None:
        self._calls.append((stmt, [list(p) for p in params_seq]))


class _SpyConnection:
    def __init__(self) -> None:
        self.execute_calls: list[tuple[Any, Any]] = []
        self.executemany_calls: list[tuple[Any, list[list[Any]]]] = []
        self.cursor_opens = 0

    def execute(self, stmt: Any, params: Any = None) -> None:
        self.execute_calls.append((stmt, params))

    def cursor(self) -> _SpyCursor:
        self.cursor_opens += 1
        return _SpyCursor(self.executemany_calls)


def test_store_upsert_many_batches_via_executemany_chunking_and_heterogeneous_keys():
    team_id = uuid4()
    conn = _SpyConnection()
    store = Store(conn, team_id)  # type: ignore[arg-type]

    # Empty input: returns 0 without opening a cursor or executing SQL.
    assert store.upsert_many("deals", ("hubspot_id",), []) == 0
    assert conn.cursor_opens == 0
    assert conn.executemany_calls == []
    assert conn.execute_calls == []

    # 1,200 homogeneous rows with batch_size=500 -> exactly 3 pipelined executemany calls (500, 500, 200).
    homogeneous = [
        {"hubspot_id": f"d{i}", "dealname": f"Deal {i}", "amount": i * 100}
        for i in range(1200)
    ]
    count = store.upsert_many("deals", ("hubspot_id",), homogeneous, batch_size=500)
    assert count == 1200
    assert conn.execute_calls == []
    assert [len(batch) for _, batch in conn.executemany_calls] == [500, 500, 200]

    # Heterogeneous-key rows are safely grouped by sorted column tuple and JSONB columns adapted.
    conn.executemany_calls.clear()
    mixed = [
        {"hubspot_id": "m1", "dealname": "Alpha"},
        {"hubspot_id": "m2", "dealname": "Beta", "custom_fields": {"tier": "enterprise"}},
        {"hubspot_id": "m3", "dealname": "Gamma"},
    ]
    mixed_count = store.upsert_many("deals", ("hubspot_id",), mixed, batch_size=500)
    assert mixed_count == 3
    assert len(conn.executemany_calls) == 2
    assert sorted(len(batch) for _, batch in conn.executemany_calls) == [1, 2]
    jsonb_batches = [
        batch
        for _, batch in conn.executemany_calls
        if any(isinstance(v, Jsonb) for row in batch for v in row)
    ]
    assert len(jsonb_batches) == 1


def test_store_upsert_many_postgres_roundtrip_and_updates(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Batch Upsert Co")

    rows = [
        {
            "hubspot_id": f"d{i}",
            "dealname": f"Deal {i}",
            "amount": 1000 + i,
            "dealstage": "Discovery",
            "custom_fields": {"segment": "Enterprise" if i % 2 == 0 else "SMB"},
        }
        for i in range(55)
    ]
    # Add a row with a subset of keys to confirm heterogeneous-key DB writes succeed atomically.
    rows.append({"hubspot_id": "d_minimal", "dealname": "Minimal Deal"})

    assert store.upsert_many("deals", ("hubspot_id",), rows, batch_size=20) == 56
    assert len(store.object_ids("deals")) == 56

    # Re-upserting with updated amounts overwrites cleanly via ON CONFLICT DO UPDATE.
    updates = [{"hubspot_id": "d0", "amount": 99999}, {"hubspot_id": "d_minimal", "amount": 5000}]
    assert store.upsert_many("deals", ("hubspot_id",), updates, batch_size=20) == 2
    got = {
        r["hubspot_id"]: int(r["amount"])
        for r in pg_conn.execute(
            "SELECT hubspot_id, amount FROM public.deals WHERE team_id = %s AND hubspot_id IN ('d0', 'd_minimal')",
            (team_id,),
        ).fetchall()
    }
    assert got == {"d0": 99999, "d_minimal": 5000}


def test_readonly_hubspot_reuses_single_httpx_client_across_requests(monkeypatch: pytest.MonkeyPatch):
    real_client_cls = httpx.Client
    created_clients: list[httpx.Client] = []
    closed_clients: list[httpx.Client] = []

    class TrackingClient(real_client_cls):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            created_clients.append(self)

        def close(self) -> None:
            closed_clients.append(self)
            super().close()

    monkeypatch.setattr(httpx, "Client", TrackingClient)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": 999000001, "timeZone": "UTC", "companyCurrency": "USD"})
        if path == "/crm/pipelines/2026-09/deals":
            return httpx.Response(200, json={"results": [{"id": "default", "label": "Sales", "stages": []}]})
        if path == "/crm/owners/2026-09":
            return httpx.Response(200, json={"results": []})
        if path == "/crm/objects/2026-09/deals":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={})

    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    transport = httpx.MockTransport(handler)

    # Blocked mutating requests fail before ever creating an httpx.Client.
    blocked_client = ReadOnlyHubSpot(uuid4(), auth, transport=transport, sleep=lambda _: None)
    with pytest.raises(ReadOnlyViolationError):
        blocked_client.request("DELETE", "/crm/objects/2026-09/deals/1")
    assert len(created_clients) == 0

    # Multiple requests share exactly ONE persistent httpx.Client until closed.
    with ReadOnlyHubSpot(uuid4(), auth, transport=transport, sleep=lambda _: None) as client:
        client.account_details()
        client.pipelines()
        client.owners()
        client.list_objects("deals")
        assert len(created_clients) == 1
        assert len(closed_clients) == 0

    assert len(closed_clients) == 1

    # Reusing after close lazily creates a fresh client and closes cleanly via HubSpotConnector too.
    with HubSpotConnector(uuid4(), auth, transport=transport, sleep=lambda _: None) as connector:
        connector.fetch_pipelines_and_stages()
        connector.fetch_owners()
        assert len(created_clients) == 2
        assert len(closed_clients) == 1
    assert len(closed_clients) == 2


def test_run_sync_two_phase_first_sync_skips_history_queues_pending_and_emits_progress(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Two-Phase Co")
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    t1 = datetime(2026, 11, 18, 12, tzinfo=UTC)
    t2 = datetime(2026, 11, 18, 12, 1, tzinfo=UTC)

    page1_deals = [
        {
            "id": "d1",
            "properties": {
                "dealname": "Acme 1",
                "amount": "40000",
                "dealstage": "discovery",
                "pipeline": "pipe_active",
                "hubspot_owner_id": "o1",
                "closedate": "2026-11-20T12:00:00Z",
                "createdate": "2026-10-01T12:00:00Z",
                "hs_lastmodifieddate": "1762689600000",
            },
        },
        {
            "id": "d2",
            "properties": {
                "dealname": "Acme 2",
                "amount": "55000",
                "dealstage": "closedwon",
                "pipeline": "pipe_active",
                "hubspot_owner_id": "o1",
                "closedate": "2026-11-10T12:00:00Z",
                "createdate": "2026-10-02T12:00:00Z",
                "hs_lastmodifieddate": "1762689700000",
            },
        },
    ]
    page2_deals = [
        {
            "id": "d3",
            "properties": {
                "dealname": "Acme 3",
                "amount": "70000",
                "dealstage": "discovery",
                "pipeline": "pipe_active",
                "hubspot_owner_id": "o1",
                "closedate": "2026-11-25T12:00:00Z",
                "createdate": "2026-10-03T12:00:00Z",
                "hs_lastmodifieddate": "1762689650000",
            },
        },
    ]
    companies = [
        {
            "id": "c1",
            "properties": {
                "name": "Acme Corp",
                "industry": "SOFTWARE",
                "hs_lastmodifieddate": "1762689600000",
            },
        }
    ]
    history_batches_seen: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": 10001, "timeZone": "America/Chicago", "companyCurrency": "USD"})
        if path == "/crm/pipelines/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "pipe_active",
                            "label": "New Business",
                            "stages": [
                                {"id": "discovery", "label": "Discovery", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.3"}},
                                {"id": "closedwon", "label": "Closed won", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "1.0"}},
                            ],
                        }
                    ]
                },
            )
        if path == "/crm/owners/2026-09":
            return httpx.Response(200, json={"results": [{"id": "o1", "email": "maya@co.test", "firstName": "Maya", "lastName": "Chen"}]})
        if path == "/crm/properties/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": "segment", "label": "Segment", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
                        {"name": "region", "label": "Region", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
                    ]
                },
            )
        if path.startswith("/crm/properties/2026-09/"):
            return httpx.Response(200, json={"results": []})
        if path == "/crm/objects/2026-09/deals":
            if request.url.params.get("after") == "p2":
                return httpx.Response(200, json={"results": page2_deals})
            return httpx.Response(200, json={"results": page1_deals, "paging": {"next": {"after": "p2"}}})
        if path == "/crm/objects/2026-09/deals/search":
            # Simulate follow-up incremental sync where no new deals changed since cursor.
            return httpx.Response(200, json={"results": []})
        if path == "/crm/objects/2026-09/deals/batch/read":
            body = json.loads(request.content.decode("utf-8"))
            ids = [item["id"] for item in body.get("inputs", [])]
            history_batches_seen.append(ids)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": did,
                            "properties": {"createdate": "2026-10-01T12:00:00Z"},
                            "propertiesWithHistory": {
                                "dealstage": [
                                    {"value": "discovery", "timestamp": "2026-10-01T12:00:00Z", "sourceType": "CRM_UI"},
                                ]
                            },
                        }
                        for did in ids
                    ]
                },
            )
        if path == "/crm/objects/2026-09/companies":
            return httpx.Response(200, json={"results": companies})
        if path.startswith("/crm/objects/2026-09/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={})

    connector = HubSpotConnector(team_id, auth, transport=httpx.MockTransport(handler), sleep=lambda _: None)

    # Phase 1: fast first_sync with include_history=False streams per-page progress and skips history wave.
    milestones: list[tuple[str, int]] = []
    summary1 = SyncEngine(store, connector, now=lambda: t1).run_sync(
        reconcile=False,
        include_history=False,
        take_snapshot=True,
        progress_callback=lambda stage, count: milestones.append((stage, count)),
    )
    assert summary1.deals_upserted == 3
    assert summary1.companies_upserted == 1
    assert summary1.history_revisions == 0
    assert summary1.snapshot_id is not None
    assert history_batches_seen == []
    # Cursor tracked max modified across BOTH pages (page1 had 1762689700000 > page2 1762689650000).
    assert store.cursor("hubspot", "deals")[0] == "1762689700000"
    assert pending_history_ids(store) == ["d1", "d2", "d3"]
    assert store.state("hubspot.history_backfill_completed_at") is None
    stage_map_raw = store.state("hubspot.history_stage_map")
    assert stage_map_raw is not None
    assert ("deals", 2) in milestones
    assert ("deals", 3) in milestones
    assert ("companies", 1) in milestones
    assert ("snapshot", 3) in milestones

    # Verify workspace_field_catalog was written via batched upsert_many (zero sequential Store.upsert calls).
    cat_count = pg_conn.execute(
        "SELECT COUNT(*) AS cnt FROM public.workspace_field_catalog WHERE team_id = %s",
        (team_id,),
    ).fetchone()["cnt"]
    assert cat_count == 2

    # Failing progress callback must NEVER abort sync; Phase 2 drains pending history even with 0 incremental deals!
    def flaky_callback(stage: str, count: int) -> None:
        raise RuntimeError(f"transient progress sink error at {stage}={count}")

    # If commit rolls back in Phase 2, pending_history_ids must remain intact.
    with pytest.raises(RuntimeError, match="rollback test"):
        SyncEngine(store, connector, now=lambda: t2).run_sync(
            reconcile=False,
            include_history=True,
            on_before_commit=lambda: (_ for _ in ()).throw(RuntimeError("rollback test")),
            progress_callback=flaky_callback,
        )
    assert pending_history_ids(store) == ["d1", "d2", "d3"]

    # Clean Phase 2 succeeds, writes history for all 3 deferred deals, and clears history.pending_ids.
    history_batches_seen.clear()
    summary2 = SyncEngine(store, connector, now=lambda: t2).run_sync(
        reconcile=False,
        include_history=True,
        progress_callback=flaky_callback,
    )
    assert summary2.deals_upserted == 0
    assert summary2.history_revisions == 3
    assert history_batches_seen == [["d1", "d2", "d3"]]
    assert pending_history_ids(store) == []
    assert store.state("hubspot.history_backfill_completed_at") == t2.isoformat()
    stage_map_done = store.state("hubspot.history_stage_map")
    assert stage_map_done is not None
    assert "discovery" in stage_map_done


def test_profiler_selects_most_active_pipeline_by_deal_count_and_respects_pins(pg_conn):
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    pipelines = [
        {
            "id": "999000100",
            "label": "ForkOps Demo",
            "stages": [
                {"id": "demo_open", "label": "Discovery", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.2"}},
            ],
        },
        {
            "id": "999000200",
            "label": "New Business",
            "stages": [
                {"id": "nb_open", "label": "Qualified", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.4"}},
                {"id": "nb_won", "label": "Closed won", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "1.0"}},
            ],
        },
    ]
    deals = [
        *[
            {
                "id": f"demo_{i}",
                "properties": {
                    "dealname": f"Demo Deal {i}",
                    "amount": "10000",
                    "dealstage": "demo_open",
                    "pipeline": "999000100",
                    "hs_lastmodifieddate": "1762689600000",
                },
            }
            for i in range(2)
        ],
        *[
            {
                "id": f"nb_{i}",
                "properties": {
                    "dealname": f"NB Deal {i}",
                    "amount": "50000",
                    "dealstage": "nb_won" if i % 2 == 0 else "nb_open",
                    "pipeline": "999000200",
                    "hs_lastmodifieddate": "1762689600000",
                },
            }
            for i in range(8)
        ],
    ]

    def _make_transport(deal_list: list[dict[str, Any]]) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/account-info/2026-09/details":
                return httpx.Response(200, json={"portalId": 999000001, "timeZone": "America/New_York", "companyCurrency": "USD"})
            if path == "/crm/pipelines/2026-09/deals":
                return httpx.Response(200, json={"results": pipelines})
            if path == "/crm/owners/2026-09":
                return httpx.Response(200, json={"results": []})
            if path.startswith("/crm/properties/2026-09/"):
                return httpx.Response(200, json={"results": []})
            if path in ("/crm/objects/2026-09/deals", "/crm/objects/2026-09/deals/search"):
                return httpx.Response(200, json={"results": deal_list})
            if path.startswith("/crm/objects/2026-09/"):
                return httpx.Response(200, json={"results": []})
            return httpx.Response(404, json={})

        return httpx.MockTransport(handler)

    # 1. Unpinned portal: must select most-active pipeline ("999000200", 8 deals) over pipelines[0] ("999000100", 2 deals).
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Active Pipeline Co")
    connector = HubSpotConnector(team_id, auth, transport=_make_transport(deals), sleep=lambda _: None)
    assert connector.profile_portal().default_pipeline_id is None

    SyncEngine(store, connector, now=lambda: now).run_sync(include_history=False)

    prof = pg_conn.execute(
        "SELECT default_pipeline_id, calibration_status FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    assert prof == {"default_pipeline_id": "999000200", "calibration_status": "auto_profiled"}
    assert store.state("hubspot.pipeline_id") == "999000200"

    stage_flags = {
        r["pipeline_id"]: r["is_default_pipeline"]
        for r in pg_conn.execute(
            "SELECT DISTINCT pipeline_id, is_default_pipeline FROM public.pipeline_stages WHERE team_id = %s",
            (team_id,),
        ).fetchall()
    }
    assert stage_flags == {"999000100": False, "999000200": True}

    # Even if stale sync_state['hubspot.pipeline_id'] holds pipelines[0], profiler heals to most-active pipeline!
    store.set_state("hubspot.pipeline_id", "999000100", now)
    healed = refresh_workspace_semantic_profile(store, now=now)
    assert healed["default_pipeline_id"] == "999000200"

    # 2. Zero-deal portal: falls back cleanly to pipelines[0] ("999000100").
    empty_team_id = uuid4()
    empty_store = Store(pg_conn, empty_team_id)
    empty_store.ensure_workspace(name="Empty Portal Co")
    empty_connector = HubSpotConnector(empty_team_id, auth, transport=_make_transport([]), sleep=lambda _: None)
    SyncEngine(empty_store, empty_connector, now=lambda: now).run_sync(include_history=False)
    empty_prof = pg_conn.execute(
        "SELECT default_pipeline_id FROM public.workspace_semantic_profile WHERE team_id = %s",
        (empty_team_id,),
    ).fetchone()
    assert empty_prof["default_pipeline_id"] == "999000100"

    # 3. Explicitly pinned pipeline via HubSpotConnector(pipeline_id=...) is respected over deal counts.
    pinned_team_id = uuid4()
    pinned_store = Store(pg_conn, pinned_team_id)
    pinned_store.ensure_workspace(name="Connector Pinned Co")
    pinned_connector = HubSpotConnector(
        pinned_team_id,
        auth,
        transport=_make_transport(deals),
        sleep=lambda _: None,
        pipeline_id="999000100",
    )
    assert pinned_connector.profile_portal().default_pipeline_id == "999000100"
    SyncEngine(pinned_store, pinned_connector, now=lambda: now).run_sync(include_history=False)
    pinned_prof = pg_conn.execute(
        "SELECT default_pipeline_id FROM public.workspace_semantic_profile WHERE team_id = %s",
        (pinned_team_id,),
    ).fetchone()
    assert pinned_prof["default_pipeline_id"] == "999000100"

    # 4. Explicitly pinned public.hubspot_connections.pipeline_id (Cloud overlay table) is respected over deal counts.
    pg_conn.execute(
        """
        CREATE TABLE IF NOT EXISTS public.hubspot_connections (
          team_id uuid PRIMARY KEY,
          pipeline_id text
        )
        """
    )
    pg_conn.execute(
        "INSERT INTO public.hubspot_connections (team_id, pipeline_id) VALUES (%s, %s)",
        (team_id, "999000100"),
    )
    conn_pinned = refresh_workspace_semantic_profile(store, now=now)
    assert conn_pinned["default_pipeline_id"] == "999000100"

    # Removing hubspot_connections pin and pinning via workspaces.metadata['default_pipeline_id'] is also respected.
    pg_conn.execute("DELETE FROM public.hubspot_connections WHERE team_id = %s", (team_id,))
    pg_conn.execute(
        "UPDATE public.workspaces SET metadata = jsonb_build_object('default_pipeline_id', '999000100') WHERE team_id = %s",
        (team_id,),
    )
    meta_pinned = refresh_workspace_semantic_profile(store, now=now)
    assert meta_pinned["default_pipeline_id"] == "999000100"

    # Pinning via workspaces.default_pipeline_id column (when present) is also respected.
    pg_conn.execute("UPDATE public.workspaces SET metadata = '{}'::jsonb WHERE team_id = %s", (team_id,))
    pg_conn.execute("ALTER TABLE public.workspaces ADD COLUMN IF NOT EXISTS default_pipeline_id text")
    pg_conn.execute(
        "UPDATE public.workspaces SET default_pipeline_id = %s WHERE team_id = %s",
        ("999000100", team_id),
    )
    ws_col_pinned = refresh_workspace_semantic_profile(store, now=now)
    assert ws_col_pinned["default_pipeline_id"] == "999000100"

    # Owner-confirmed calibration_status is strictly preserved even after removing explicit pins.
    pg_conn.execute("UPDATE public.workspaces SET default_pipeline_id = NULL WHERE team_id = %s", (team_id,))
    pg_conn.execute(
        """
        UPDATE public.workspace_semantic_profile
        SET default_pipeline_id = '999000100', calibration_status = 'owner_confirmed'
        WHERE team_id = %s
        """,
        (team_id,),
    )
    confirmed = refresh_workspace_semantic_profile(store, now=now)
    assert confirmed["default_pipeline_id"] == "999000100"
    assert confirmed["calibration_status"] == "owner_confirmed"


def test_sync_engine_batches_field_catalog_via_upsert_many_not_upsert(pg_conn, monkeypatch: pytest.MonkeyPatch):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Catalog Batch Co")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    upsert_calls: list[str] = []
    upsert_many_tables: list[tuple[str, int]] = []
    orig_upsert = store.upsert
    orig_upsert_many = store.upsert_many

    def tracked_upsert(table: str, key_columns: tuple[str, ...], row: Any) -> None:
        upsert_calls.append(table)
        orig_upsert(table, key_columns, row)

    def tracked_upsert_many(table: str, key_columns: tuple[str, ...], rows: Any, **kwargs: Any) -> int:
        upsert_many_tables.append((table, len(rows)))
        return orig_upsert_many(table, key_columns, rows, **kwargs)

    monkeypatch.setattr(store, "upsert", tracked_upsert)
    monkeypatch.setattr(store, "upsert_many", tracked_upsert_many)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": 10002, "timeZone": "UTC", "companyCurrency": "USD"})
        if path == "/crm/pipelines/2026-09/deals":
            return httpx.Response(200, json={"results": [{"id": "default", "label": "Sales", "stages": []}]})
        if path == "/crm/owners/2026-09":
            return httpx.Response(200, json={"results": []})
        if path == "/crm/properties/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": f"custom_prop_{i}", "label": f"Prop {i}", "type": "enumeration", "fieldType": "select", "hubspotDefined": False}
                        for i in range(10)
                    ]
                },
            )
        if path.startswith("/crm/properties/2026-09/"):
            return httpx.Response(200, json={"results": []})
        if path.startswith("/crm/objects/2026-09/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={})

    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    connector = HubSpotConnector(team_id, auth, transport=httpx.MockTransport(handler), sleep=lambda _: None)
    SyncEngine(store, connector, now=lambda: now).run_sync(include_history=False)

    assert upsert_calls == []
    assert ("workspace_field_catalog", 10) in upsert_many_tables
