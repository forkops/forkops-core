"""Suite A · Automated Connector Conformance Suite (Offline, Zero Live Network).

Proves every `SourceConnector` implementation enforces:
  1. Read-only HTTP method & endpoint firewall (zero mutations, zero contacts)
  2. 429 Retry-After backoff & rate-limit resilience
  3. Cursor-advance-only-after-DB-commit atomicity
  4. Deletion reconciliation + catastrophic mass-wipe guard
  5. Workspace timezone & DST snapshot day-bounds + snapshot_deals v2 immutability
  6. Zero personal-contact PII ingestion (B2B firmographics allowed)
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest

from forkops_core.connectors.hubspot import (
    AccountRateLimiter,
    HubSpotConnector,
    HubSpotPrivateAppAuth,
    HubSpotRateLimited,
    ReadOnlyHubSpot,
    ReadOnlyViolationError,
    select_safe_custom_properties,
)
from forkops_core.connectors.sync import DeletionGuardError, SyncEngine, take_live_snapshot
from forkops_core.db import Store
from forkops_core.protocols import AuthAdapter, SourceConnector
from forkops_core.time import day_bounds, local_date


def _build_mock_hubspot_transport(
    *,
    deals: list[dict[str, Any]],
    companies: list[dict[str, Any]] | None = None,
    goals: list[dict[str, Any]] | None = None,
    history_payload: list[dict[str, Any]] | None = None,
    timezone: str = "America/Chicago",
    currency: str = "USD",
    portal_id: int = 999000001,
    fail_429_times: int = 0,
) -> tuple[httpx.MockTransport, list[tuple[str, str]]]:
    calls: list[tuple[str, str]] = []
    remaining_429 = [fail_429_times]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((request.method, path))
        if remaining_429[0] > 0:
            remaining_429[0] -= 1
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"category": "RATE_LIMIT"})

        if path == "/account-info/2026-09/details":
            return httpx.Response(200, json={"portalId": portal_id, "timeZone": timezone, "companyCurrency": currency})
        if path == "/crm/pipelines/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "default",
                            "label": "Sales Pipeline",
                            "stages": [
                                {"id": "discovery", "label": "Discovery", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.2"}},
                                {"id": "closedwon", "label": "Closed won", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "1.0"}},
                                {"id": "closedlost", "label": "Closed lost", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "0.0"}},
                            ],
                        }
                    ]
                },
            )
        if path == "/crm/owners/2026-09":
            return httpx.Response(
                200,
                json={"results": [{"id": "o1", "email": "maya@co.test", "firstName": "Maya", "lastName": "Chen"}]},
            )
        if path == "/crm/properties/2026-09/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": "segment", "label": "Segment", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
                        {"name": "personal_email", "label": "Personal Email", "type": "string", "fieldType": "text", "hubspotDefined": False},
                        {"name": "call_transcript", "label": "Call Transcript", "type": "string", "fieldType": "textarea", "hubspotDefined": False},
                        {"name": "notes_last_contacted", "label": "Last Contacted", "type": "datetime", "fieldType": "date", "hubspotDefined": True},
                    ]
                },
            )
        if path.startswith("/crm/properties/2026-09/"):
            return httpx.Response(200, json={"results": []})
        if path == "/crm/objects/2026-09/deals":
            return httpx.Response(200, json={"results": deals})
        if path == "/crm/objects/2026-09/deals/search":
            return httpx.Response(200, json={"results": deals})
        if path == "/crm/objects/2026-09/deals/batch/read":
            return httpx.Response(200, json={"results": history_payload or []})
        if path in ("/crm/objects/2026-09/companies", "/crm/objects/2026-09/companies/search"):
            return httpx.Response(200, json={"results": companies or []})
        if path == "/crm/objects/2026-09/goal_targets":
            return httpx.Response(200, json={"results": goals or []})
        if path.startswith("/crm/objects/2026-09/"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={"message": f"Unexpected mock path: {path}"})

    return httpx.MockTransport(handler), calls


def test_connector_protocol_conformance():
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    connector = HubSpotConnector(uuid4(), auth)
    assert isinstance(auth, AuthAdapter)
    assert isinstance(connector, SourceConnector)


def test_readonly_http_method_firewall():
    transport_hit = False

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal transport_hit
        transport_hit = True
        return httpx.Response(200, json={})

    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    client = ReadOnlyHubSpot(uuid4(), auth, transport=httpx.MockTransport(fail_if_called), sleep=lambda _: None)

    forbidden_requests = [
        ("POST", "/crm/objects/2026-09/deals"),          # Create deal mutation!
        ("PATCH", "/crm/objects/2026-09/deals/123"),     # Update deal mutation!
        ("PUT", "/crm/objects/2026-09/deals/123"),       # Put deal mutation!
        ("DELETE", "/crm/objects/2026-09/deals/123"),    # Delete deal mutation!
        ("GET", "/crm/objects/2026-09/contacts"),        # Personal contacts PII!
        ("POST", "/crm/objects/2026-09/contacts/search"),
        ("GET", "/crm/v3/objects/notes"),                # Notes / transcripts!
    ]
    for method, path in forbidden_requests:
        with pytest.raises(ReadOnlyViolationError):
            client.request(method, path)
    assert transport_hit is False, "Read-only firewall must block BEFORE hitting HTTP transport!"


def test_429_rate_limit_backoff_and_retry():
    sleeps: list[float] = []
    now = [100.0]

    def fake_sleep(d: float) -> None:
        sleeps.append(d)
        now[0] += d

    transport, calls = _build_mock_hubspot_transport(deals=[], fail_429_times=2)
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    limiter = AccountRateLimiter(max_requests=10, clock=lambda: now[0], sleep=fake_sleep)
    client = ReadOnlyHubSpot(uuid4(), auth, transport=transport, limiter=limiter, sleep=fake_sleep)

    details = client.account_details()
    assert details["portalId"] == 999000001
    assert len(calls) == 3  # 2x 429 + 1x 200
    assert sleeps == [1.0, 1.0]

    # Exhausted 429 retries must raise HubSpotRateLimited
    always_429, _ = _build_mock_hubspot_transport(deals=[], fail_429_times=10)
    now2 = [200.0]

    def fast_sleep(d: float) -> None:
        now2[0] += d

    failing_client = ReadOnlyHubSpot(
        uuid4(),
        auth,
        transport=always_429,
        limiter=AccountRateLimiter(clock=lambda: now2[0], sleep=fast_sleep),
        sleep=fast_sleep,
    )
    with pytest.raises(HubSpotRateLimited):
        failing_client.account_details()


def test_cursor_advances_only_after_commit(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Cursor Co")
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    sync_time = datetime(2026, 11, 18, 12, tzinfo=UTC)

    deals = [
        {
            "id": "d1",
            "properties": {
                "dealname": "Initech",
                "amount": "61000",
                "dealstage": "closedwon",
                "pipeline": "default",
                "hubspot_owner_id": "o1",
                "closedate": "2026-11-09T12:00:00Z",
                "createdate": "2026-10-01T12:00:00Z",
                "hs_lastmodifieddate": "1762689600000",
            },
        }
    ]
    transport, _ = _build_mock_hubspot_transport(deals=deals)
    connector = HubSpotConnector(team_id, auth, transport=transport, sleep=lambda _: None)
    engine = SyncEngine(store, connector, now=lambda: sync_time)

    # Inject failure right before commit; cursor and deals MUST roll back!
    def boom() -> None:
        raise RuntimeError("Simulated DB crash before commit")

    with pytest.raises(RuntimeError, match="Simulated DB crash"):
        engine.run_sync(on_before_commit=boom)

    assert store.cursor("hubspot", "deals") == (None, None)
    assert store.object_ids("deals") == set()

    # Clean replay succeeds and advances cursor atomically
    summary = engine.run_sync()
    assert summary.deals_upserted == 1
    assert summary.snapshot_id is not None
    assert store.cursor("hubspot", "deals")[0] == "1762689600000"
    assert store.object_ids("deals") == {"d1"}


def test_deletion_reconcile_and_catastrophic_wipe_guard(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Reconcile Co")
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    # Seed 12 deals in mirror
    initial_deals = [
        {
            "id": f"d{i}",
            "properties": {
                "dealname": f"Deal {i}",
                "amount": "10000",
                "dealstage": "discovery",
                "pipeline": "default",
                "hs_lastmodifieddate": "1762689600000",
            },
        }
        for i in range(1, 13)
    ]
    t1, _ = _build_mock_hubspot_transport(deals=initial_deals)
    SyncEngine(store, HubSpotConnector(team_id, auth, transport=t1, sleep=lambda _: None), now=lambda: now).run_sync()
    assert len(store.object_ids("deals")) == 12

    # Normal single-deal deletion (11 live out of 12 -> 8.3% drop, allowed)
    t2, _ = _build_mock_hubspot_transport(deals=initial_deals[:11])
    res2 = SyncEngine(
        store, HubSpotConnector(team_id, auth, transport=t2, sleep=lambda _: None), now=lambda: now
    ).run_sync(reconcile=True)
    assert res2.deals_deleted == 1
    assert len(store.object_ids("deals")) == 11

    # Catastrophic empty API glitch (0 live out of 11 -> 100% drop > 50%, MUST trip DeletionGuardError!)
    t3, _ = _build_mock_hubspot_transport(deals=[])
    with pytest.raises(DeletionGuardError):
        SyncEngine(
            store, HubSpotConnector(team_id, auth, transport=t3, sleep=lambda _: None), now=lambda: now
        ).run_sync(reconcile=True)
    assert len(store.object_ids("deals")) == 11  # Zero rows wiped!


def test_timezone_and_dst_snapshot_v2_fidelity(pg_conn):
    # Verify DST day-bounds across multiple global timezones
    for tz_name, day_val, expected_hours in [
        ("America/Chicago", date(2026, 3, 8), 23),   # Spring forward
        ("America/Chicago", date(2026, 11, 1), 25),  # Fall back
        ("UTC", date(2026, 3, 8), 24),
        ("Europe/London", date(2026, 3, 29), 23),    # BST spring forward
        ("Asia/Tokyo", date(2026, 3, 8), 24),        # No DST
    ]:
        s, e = day_bounds(day_val, timezone_name=tz_name)
        assert (e.astimezone(UTC) - s.astimezone(UTC)).total_seconds() == expected_hours * 3600

    # Verify zero-copy snapshot v2 point-in-time immutability even after live deal mutation & deletion
    # (AC-PLT-42: 0 photocopy rows written to public.snapshot_deals; served seamlessly via deal_versions).
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="TZ Snap Co", timezone="Europe/London")
    snap_ts = datetime(2026, 11, 18, 23, 30, tzinfo=UTC)
    assert local_date(snap_ts, timezone_name="Europe/London") == date(2026, 11, 18)

    store.upsert(
        "deals",
        ("hubspot_id",),
        {
            "hubspot_id": "d_hist",
            "dealname": "Point-In-Time Deal",
            "amount": Decimal("85000"),
            "pipeline_id": "pipe_ent",
            "dealtype": "newbusiness",
            "createdate": datetime(2026, 10, 1, 12, tzinfo=UTC),
            "primary_company_id": "comp_1",
            "revenue_fields": {"amount": "85000"},
        },
    )
    snap_id = take_live_snapshot(store, now=lambda: snap_ts)

    # Zero heavy photocopy rows written to public.snapshot_deals!
    raw_copy_count = pg_conn.execute(
        "SELECT COUNT(*)::int AS cnt FROM public.snapshot_deals WHERE team_id = %s AND snapshot_id = %s",
        (team_id, snap_id),
    ).fetchone()["cnt"]
    assert raw_copy_count == 0

    # Mutate and then delete the live deal completely
    pg_conn.execute("DELETE FROM public.deals WHERE team_id = %s AND hubspot_id = 'd_hist'", (team_id,))

    # Both governed `forkops_query.v_snapshot_deals` and `Reader.rows("snapshot_deals", snap_id)`
    # preserve exact point-in-time immutability from `public.deal_versions`.
    from forkops_core.db.reader import Reader
    from forkops_core.protocols.auth import ActorContext

    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute("SELECT set_config('forkops.team_id', %s, true)", (str(team_id),))
        pg_conn.execute("SET LOCAL ROLE forkops_package_reader")
        row = pg_conn.execute(
            """
            SELECT pipeline_id, dealtype, primary_company_id, calibrated_amount, effective_amount
            FROM forkops_query.v_snapshot_deals
            WHERE snapshot_id = %s AND hubspot_id = 'd_hist'
            """,
            (snap_id,),
        ).fetchone()
    assert row["pipeline_id"] == "pipe_ent"
    assert row["dealtype"] == "newbusiness"
    assert row["primary_company_id"] == "comp_1"
    assert row["calibrated_amount"] == Decimal("85000")
    assert row["effective_amount"] == Decimal("85000")

    reader = Reader(pg_conn, team_id, actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="o@tz.test"))
    py_rows = reader.rows("snapshot_deals", snap_id)
    assert len(py_rows) == 1
    assert py_rows[0]["pipeline_id"] == "pipe_ent"
    assert py_rows[0]["dealtype"] == "newbusiness"
    assert py_rows[0]["primary_company_id"] == "comp_1"
    assert py_rows[0]["calibrated_amount"] == Decimal("85000")


def test_zero_personal_contact_pii_ingestion(pg_conn):
    raw_props = [
        {"name": "segment", "label": "Segment", "type": "enumeration", "fieldType": "select"},
        {"name": "personal_email", "label": "Personal Email", "type": "string", "fieldType": "text"},
        {"name": "cellphone", "label": "Mobile Phone", "type": "string", "fieldType": "text"},
        {"name": "home_street_address", "label": "Street Address", "type": "string", "fieldType": "text"},
        {"name": "ssn", "label": "SSN", "type": "string", "fieldType": "text"},
        {"name": "api_secret", "label": "API Secret", "type": "string", "fieldType": "text"},
        {"name": "call_transcript", "label": "Transcript", "type": "string", "fieldType": "textarea"},
        {"name": "contact_firstname", "label": "First Name", "type": "string", "fieldType": "text"},
        {"name": "notes_last_contacted", "label": "Last Contacted", "type": "datetime", "fieldType": "date", "hubspotDefined": True},
    ]
    allowed = select_safe_custom_properties("deals", raw_props)
    allowed_names = {s.name for s in allowed}
    assert allowed_names == {"segment", "notes_last_contacted"}

    # Full sync with B2B company firmographics + PII fields on deal proves PII is excluded & B2B geo is preserved.
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="PII Guard Co")
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    deals = [
        {
            "id": "d1",
            "properties": {
                "dealname": "Acme Corp",
                "amount": "50000",
                "dealstage": "discovery",
                "pipeline": "default",
                "segment": "Enterprise",
                "personal_email": "alice.private@gmail.com",
                "call_transcript": "Secret call notes",
                "hs_lastmodifieddate": "1762689600000",
            },
            "associations": {"companies": {"results": [{"id": "c1", "type": "deal_to_company"}]}},
        }
    ]
    companies = [
        {
            "id": "c1",
            "properties": {
                "name": "Acme Corp",
                "domain": "acme.example",
                "industry": "BIOTECHNOLOGY",
                "numberofemployees": "500",
                "city": "Austin",
                "state": "Texas",
                "country": "United States",
                "zip": "78701",
                "hs_lastmodifieddate": "1762689600000",
            },
        }
    ]
    transport, calls = _build_mock_hubspot_transport(deals=deals, companies=companies)
    connector = HubSpotConnector(team_id, auth, transport=transport, sleep=lambda _: None)
    SyncEngine(store, connector, now=lambda: now).run_sync()

    # Zero contact endpoints ever called
    assert all("contacts" not in path for _, path in calls)

    deal_row = pg_conn.execute(
        "SELECT custom_fields, primary_company_id FROM public.deals WHERE team_id = %s AND hubspot_id = 'd1'",
        (team_id,),
    ).fetchone()
    assert deal_row["primary_company_id"] == "c1"
    assert deal_row["custom_fields"] == {"segment": "Enterprise"}
    assert "personal_email" not in deal_row["custom_fields"]
    assert "call_transcript" not in deal_row["custom_fields"]

    comp_row = pg_conn.execute(
        "SELECT city, state, country, postal_code, industry, numberofemployees FROM public.companies WHERE team_id = %s AND hubspot_id = 'c1'",
        (team_id,),
    ).fetchone()
    assert comp_row == {
        "city": "Austin",
        "state": "Texas",
        "country": "United States",
        "postal_code": "78701",
        "industry": "BIOTECHNOLOGY",
        "numberofemployees": 500,
    }


def test_property_history_unnest_and_native_goals_sync(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="History & Goals Co")
    auth = HubSpotPrivateAppAuth(access_token="pat-test-token")
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)

    deals = [
        {
            "id": "d1",
            "properties": {
                "dealname": "Initech",
                "amount": "61000",
                "dealstage": "closedwon",
                "pipeline": "default",
                "hubspot_owner_id": "o1",
                "closedate": "2026-11-09T12:00:00Z",
                "createdate": "2026-10-01T12:00:00Z",
                "hs_lastmodifieddate": "1762689600000",
            },
        }
    ]
    history_payload = [
        {
            "id": "d1",
            "properties": {"createdate": "2026-10-01T12:00:00Z"},
            "propertiesWithHistory": {
                "dealstage": [
                    {"value": "discovery", "timestamp": "2026-10-01T12:00:00Z", "sourceType": "CRM_UI"},
                    {"value": "closedwon", "timestamp": "2026-11-09T12:00:00Z", "sourceType": "CRM_UI"},
                ],
                "amount": [
                    {"value": "55000", "timestamp": "2026-10-01T12:00:00Z", "sourceType": "CRM_UI"},
                    {"value": "61000", "timestamp": "2026-11-05T12:00:00Z", "sourceType": "CRM_UI"},
                ],
            },
        }
    ]
    goals = [
        {
            "id": "g1",
            "properties": {
                "hs_goal_name": "Maya Q4 Revenue",
                "hubspot_owner_id": "o1",
                "hs_pipeline": "default",
                "hs_start_datetime": "2026-11-01T06:00:00Z",
                "hs_end_datetime": "2027-01-31T23:59:59Z",
                "hs_target_amount": "250000",
                "hs_goal_target_currency_code": "USD",
                "hs_kpi_object_type_id": "0-3",
                "hs_kpi_property_name": "amount",
                "hs_kpi_metric_type": "SUM",
            },
        }
    ]
    transport, _ = _build_mock_hubspot_transport(deals=deals, history_payload=history_payload, goals=goals)
    summary = SyncEngine(
        store, HubSpotConnector(team_id, auth, transport=transport, sleep=lambda _: None), now=lambda: now
    ).run_sync()

    assert summary.history_revisions == 4
    assert summary.native_goals_upserted == 1

    goal_row = pg_conn.execute(
        "SELECT owner_email, period, target_amount FROM public.hubspot_goal_targets WHERE team_id = %s AND hubspot_id = 'g1'",
        (team_id,),
    ).fetchone()
    assert goal_row == {"owner_email": "maya@co.test", "period": "FY27 Q4", "target_amount": Decimal("250000")}

    profile = pg_conn.execute(
        "SELECT calibration_status, currency_code, default_pipeline_id FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    assert profile == {
        "calibration_status": "auto_profiled",
        "currency_code": "USD",
        "default_pipeline_id": "default",
    }
