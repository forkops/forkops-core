"""Postgres & presentation tests for Deal Property History reconstruction, auto-anchor, and calm syncing state."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from forkops_core.connectors.sync.history import upsert_history
from forkops_core.connectors.sync.snapshots import take_live_snapshot
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
from forkops_core.mcp.revenue_presentation import dashboard_builder
from forkops_core.packages.official import import_official_engine


def _seed_history_workspace(pg_conn, *, backfill_completed_at: str | None = None):
    """Seed a realistic workspace with ONLY today's snapshot + HubSpot property history starting 2026-11-18."""
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    now = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
    pipe_id = "999000001"

    with store.commit_cycle():
        store.ensure_workspace(name="FairHarbor History Test", timezone="America/Chicago")
        store.set_state("hubspot.portal_id", "999000001", now)
        store.set_state("hubspot.pipeline_id", pipe_id, now)
        store.set_state("hubspot.last_poll_at", now.isoformat(), now)
        if backfill_completed_at is not None:
            store.set_state("hubspot.history_backfill_completed_at", backfill_completed_at, now)

        store.upsert_many(
            "pipeline_stages",
            ("pipeline_id", "stage_id"),
            [
                {
                    "pipeline_id": pipe_id,
                    "stage_id": "st_discovery",
                    "pipeline_label": "FairHarbor Sales",
                    "stage_label": "Discovery",
                    "display_order": 0,
                    "stage_class": "open",
                    "probability": Decimal("0.20"),
                    "is_default_pipeline": True,
                    "synced_at": now,
                },
                {
                    "pipeline_id": pipe_id,
                    "stage_id": "st_proposal",
                    "pipeline_label": "FairHarbor Sales",
                    "stage_label": "Proposal",
                    "display_order": 1,
                    "stage_class": "open",
                    "probability": Decimal("0.60"),
                    "is_default_pipeline": True,
                    "synced_at": now,
                },
                {
                    "pipeline_id": pipe_id,
                    "stage_id": "st_won",
                    "pipeline_label": "FairHarbor Sales",
                    "stage_label": "Contract Signed",
                    "display_order": 2,
                    "stage_class": "closed_won",
                    "probability": Decimal("1.00"),
                    "is_default_pipeline": True,
                    "synced_at": now,
                },
                {
                    "pipeline_id": pipe_id,
                    "stage_id": "st_lost",
                    "pipeline_label": "FairHarbor Sales",
                    "stage_label": "Closed Lost - Price",
                    "display_order": 3,
                    "stage_class": "closed_lost",
                    "probability": Decimal("0.00"),
                    "is_default_pipeline": True,
                    "synced_at": now,
                },
            ],
        )

        store.upsert_many(
            "reps",
            ("email",),
            [
                {
                    "email": "maya@fairharbor.example",
                    "hubspot_owner_id": "101",
                    "name": "Maya Chen",
                    "is_active": True,
                    "synced_at": now,
                },
                {
                    "email": "sam@fairharbor.example",
                    "hubspot_owner_id": "102",
                    "name": "Sam Patel",
                    "is_active": True,
                    "synced_at": now,
                },
            ],
        )

        # Current state on 2026-12-14 (FY27 Q4 runs 2026-11-01 .. 2027-01-31):
        # d1: open since 2026-11-18, upsized from $100k -> $140k on 2026-12-10
        # d2: open $80k on 2026-11-18 & 2026-12-07, closed won on 2026-12-11
        # d3: created on 2026-12-09 (new this week!), open $90k
        # d4: open $50k on 2026-11-18 & 2026-12-07, slipped to FY28 Q1 (2027-02-20) on 2026-12-12
        # d5: open $60k on 2026-11-18, closed lost on 2026-12-03 (before week start)
        deals = [
            {
                "hubspot_id": "d1",
                "dealname": "Northstar Platform",
                "amount": Decimal("140000"),
                "dealstage": "Proposal",
                "dealstage_id": "st_proposal",
                "pipeline_id": pipe_id,
                "is_default_pipeline": True,
                "closedate": datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 11, 18, 15, 0, tzinfo=UTC),
                "owner_id": "101",
                "owner_email": "maya@fairharbor.example",
                "synced_at": now,
            },
            {
                "hubspot_id": "d2",
                "dealname": "Redwood Expansion",
                "amount": Decimal("80000"),
                "dealstage": "Closed won",
                "dealstage_id": "st_won",
                "pipeline_id": pipe_id,
                "is_default_pipeline": True,
                "closedate": datetime(2026, 12, 11, 16, 0, tzinfo=UTC),
                "createdate": datetime(2026, 11, 18, 16, 0, tzinfo=UTC),
                "owner_id": "101",
                "owner_email": "maya@fairharbor.example",
                "synced_at": now,
            },
            {
                "hubspot_id": "d3",
                "dealname": "Summit Net-New",
                "amount": Decimal("90000"),
                "dealstage": "Discovery",
                "dealstage_id": "st_discovery",
                "pipeline_id": pipe_id,
                "is_default_pipeline": True,
                "closedate": datetime(2027, 1, 15, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 12, 9, 14, 0, tzinfo=UTC),
                "owner_id": "102",
                "owner_email": "sam@fairharbor.example",
                "synced_at": now,
            },
            {
                "hubspot_id": "d4",
                "dealname": "Harbor Slip Deal",
                "amount": Decimal("50000"),
                "dealstage": "Discovery",
                "dealstage_id": "st_discovery",
                "pipeline_id": pipe_id,
                "is_default_pipeline": True,
                "closedate": datetime(2027, 2, 20, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 11, 18, 17, 0, tzinfo=UTC),
                "owner_id": "102",
                "owner_email": "sam@fairharbor.example",
                "synced_at": now,
            },
            {
                "hubspot_id": "d5",
                "dealname": "Alder Closed Lost",
                "amount": Decimal("60000"),
                "dealstage": "Closed lost",
                "dealstage_id": "st_lost",
                "pipeline_id": pipe_id,
                "is_default_pipeline": True,
                "closedate": datetime(2026, 12, 3, 18, 0, tzinfo=UTC),
                "createdate": datetime(2026, 11, 18, 18, 0, tzinfo=UTC),
                "owner_id": "102",
                "owner_email": "sam@fairharbor.example",
                "synced_at": now,
            },
        ]
        store.upsert_many("deals", ("hubspot_id",), deals)

        raw_history = [
            {
                "id": "d1",
                "properties": {"createdate": "2026-11-18T15:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-11-18T15:00:00Z", "sourceType": "CRM_UI"}],
                    "hubspot_owner_id": [{"value": "101", "timestamp": "2026-11-18T15:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [
                        {"value": "st_discovery", "timestamp": "2026-11-18T15:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "st_proposal", "timestamp": "2026-12-10T15:00:00Z", "sourceType": "CRM_UI"},
                    ],
                    "amount": [
                        {"value": "100000", "timestamp": "2026-11-18T15:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "140000", "timestamp": "2026-12-10T15:00:00Z", "sourceType": "CRM_UI"},
                    ],
                    "closedate": [{"value": "2026-12-28T12:00:00Z", "timestamp": "2026-11-18T15:00:00Z", "sourceType": "CRM_UI"}],
                },
            },
            {
                "id": "d2",
                "properties": {"createdate": "2026-11-18T16:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-11-18T16:00:00Z", "sourceType": "CRM_UI"}],
                    "hubspot_owner_id": [{"value": "101", "timestamp": "2026-11-18T16:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [
                        {"value": "st_proposal", "timestamp": "2026-11-18T16:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "st_won", "timestamp": "2026-12-11T16:00:00Z", "sourceType": "CRM_UI"},
                    ],
                    "amount": [{"value": "80000", "timestamp": "2026-11-18T16:00:00Z", "sourceType": "CRM_UI"}],
                    "closedate": [
                        {"value": "2026-12-20T12:00:00Z", "timestamp": "2026-11-18T16:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "2026-12-11T16:00:00Z", "timestamp": "2026-12-11T16:00:00Z", "sourceType": "CRM_UI"},
                    ],
                },
            },
            {
                "id": "d3",
                "properties": {"createdate": "2026-12-09T14:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-12-09T14:00:00Z", "sourceType": "CRM_UI"}],
                    "hubspot_owner_id": [{"value": "102", "timestamp": "2026-12-09T14:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [{"value": "st_discovery", "timestamp": "2026-12-09T14:00:00Z", "sourceType": "CRM_UI"}],
                    "amount": [{"value": "90000", "timestamp": "2026-12-09T14:00:00Z", "sourceType": "CRM_UI"}],
                    "closedate": [{"value": "2027-01-15T12:00:00Z", "timestamp": "2026-12-09T14:00:00Z", "sourceType": "CRM_UI"}],
                },
            },
            {
                "id": "d4",
                "properties": {"createdate": "2026-11-18T17:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-11-18T17:00:00Z", "sourceType": "CRM_UI"}],
                    "hubspot_owner_id": [{"value": "102", "timestamp": "2026-11-18T17:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [{"value": "st_discovery", "timestamp": "2026-11-18T17:00:00Z", "sourceType": "CRM_UI"}],
                    "amount": [{"value": "50000", "timestamp": "2026-11-18T17:00:00Z", "sourceType": "CRM_UI"}],
                    "closedate": [
                        {"value": "2026-12-30T12:00:00Z", "timestamp": "2026-11-18T17:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "2027-02-20T12:00:00Z", "timestamp": "2026-12-12T12:00:00Z", "sourceType": "CRM_UI"},
                    ],
                },
            },
            {
                "id": "d5",
                "properties": {"createdate": "2026-11-18T18:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-11-18T18:00:00Z", "sourceType": "CRM_UI"}],
                    "hubspot_owner_id": [{"value": "102", "timestamp": "2026-11-18T18:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [
                        {"value": "st_discovery", "timestamp": "2026-11-18T18:00:00Z", "sourceType": "CRM_UI"},
                        {"value": "st_lost", "timestamp": "2026-12-03T18:00:00Z", "sourceType": "CRM_UI"},
                    ],
                    "amount": [{"value": "60000", "timestamp": "2026-11-18T18:00:00Z", "sourceType": "CRM_UI"}],
                    "closedate": [{"value": "2026-12-15T12:00:00Z", "timestamp": "2026-11-18T18:00:00Z", "sourceType": "CRM_UI"}],
                },
            },
            # Deleted deal whose history rows remain orphaned: MUST be excluded by JOIN public.deals!
            {
                "id": "d_deleted",
                "properties": {"createdate": "2026-11-18T12:00:00Z"},
                "propertiesWithHistory": {
                    "pipeline": [{"value": pipe_id, "timestamp": "2026-11-18T12:00:00Z", "sourceType": "CRM_UI"}],
                    "dealstage": [{"value": "st_discovery", "timestamp": "2026-11-18T12:00:00Z", "sourceType": "CRM_UI"}],
                    "amount": [{"value": "999999", "timestamp": "2026-11-18T12:00:00Z", "sourceType": "CRM_UI"}],
                    "closedate": [{"value": "2026-12-20T12:00:00Z", "timestamp": "2026-11-18T12:00:00Z", "sourceType": "CRM_UI"}],
                },
            },
        ]
        upsert_history(store, raw_history, synced_at=now)
        # Only ONE live snapshot on today (2026-12-14) — exact production single-snapshot shape!
        take_live_snapshot(store, now=lambda: now)

    return team_id, store, now, pipe_id


def test_reader_deal_history_methods_and_demo_memory_empty(pg_conn):
    team_id, _store, _now, pipe_id = _seed_history_workspace(pg_conn)
    reader = Reader(pg_conn, team_id)

    cutoff_dec7 = datetime(2026, 12, 8, 5, 59, 59, tzinfo=UTC)
    with reader.cached_reads():
        hist1, meta1 = reader.deal_history(cutoff_dec7)
        hist2, meta2 = reader.deal_history(cutoff_dec7)
        created_map = reader.deal_created_at_map()
        earliest = reader.earliest_history_at(pipe_id)
        earliest_other = reader.earliest_history_at("999999999")

    assert hist1 == hist2
    assert meta1 == meta2
    # Orphaned deleted deal MUST be excluded from both history and metadata!
    assert "d_deleted" not in {r["hubspot_id"] for r in hist1}
    assert "d_deleted" not in {r["hubspot_id"] for r in meta1}
    assert "d_deleted" not in created_map
    assert set(created_map.keys()) == {"d1", "d2", "d3", "d4", "d5"}

    # On Dec 7, d1's latest amount revision <= cutoff is 100000 (before Dec 10 upsize to 140000).
    d1_amount = next(r for r in hist1 if r["hubspot_id"] == "d1" and r["property_name"] == "amount")
    assert d1_amount["value"] == "100000"
    assert earliest is not None and earliest.date().isoformat() == "2026-11-18"
    assert earliest_other is None

    # DemoMemoryReader cleanly returns empty for all three methods.
    demo_reader = DemoMemoryReader(DemoMemoryAuthProvider().resolve_actor())
    assert demo_reader.deal_history(cutoff_dec7) == ([], [])
    assert demo_reader.deal_created_at_map() == {}
    assert demo_reader.earliest_history_at(pipe_id) is None


def test_pipeline_movement_reconstructs_history_and_auto_anchors_mid_quarter(pg_conn):
    # Deliberately omit hubspot.history_backfill_completed_at & hubspot.history_stage_map
    # to mirror already-backfilled workspaces where deal_history_meta & pipeline_stages exist!
    team_id, _store, _now, _pipe_id = _seed_history_workspace(pg_conn, backfill_completed_at=None)
    reader = Reader(pg_conn, team_id)
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")

    mv = rp_adapter.run_pipeline_movement(reader, quarter="FY27 Q4", as_of="2026-12-14")
    assert mv["status"] == "ok"
    assert mv["history_syncing"] is False
    assert mv["earliest_history_date"] == "2026-11-18"
    assert mv["source_basis"] == "reconstructed"
    assert mv.get("history_disclosure") is not None
    assert mv["history_disclosure"]["truncated_deals"] == 0

    # 1. Weekly bridge (2026-12-07 -> 2026-12-14):
    #    Start open on Dec 7 = d1($100k) + d2($80k) + d4($50k) = $230,000 (d5 already lost Dec 3; d3 created Dec 9)
    #    Inflows: New d3(+$90k), Upsized d1(+$40k)
    #    Outflows: Closed won d2(-$80k), Slipped d4(-$50k)
    #    End open on Dec 14 = d1($140k) + d3($90k) = $230,000 (net_change = $0)
    week = mv["windows"]["week"]
    assert week["status"] == "ok"
    assert week["source_basis"] == "reconstructed"
    assert week["start_open"] == Decimal("230000")
    assert week["new"] == Decimal("90000")
    assert week["upsized"] == Decimal("40000")
    assert week["closed_won"] == Decimal("80000")
    assert week["slipped"] == Decimal("50000")
    assert week["end_open"] == Decimal("230000")
    assert week["net_change"] == Decimal("0")
    assert (
        week["start_open"]
        + week["new"]
        + week["pulled_in"]
        + week["upsized"]
        - week["closed_won"]
        - week["slipped"]
        - week["closed_lost"]
        - week["downsized"]
    ) == week["end_open"]

    # 2. MTD bridge (2026-11-30 -> 2026-12-14): includes d5 closed lost (-$60k) on Dec 3!
    mtd = mv["windows"]["mtd"]
    assert mtd["status"] == "ok"
    assert mtd["start_open"] == Decimal("290000")
    assert mtd["closed_lost"] == Decimal("60000")
    assert mtd["end_open"] == Decimal("230000")

    # 3. QTD bridge (requested start 2026-10-31 < earliest history 2026-11-18):
    #    Auto-anchors cleanly to 2026-11-18 instead of showing fake $0 Start open!
    qtd = mv["windows"]["qtd"]
    assert qtd["status"] == "ok"
    assert qtd["history_anchored"] is True
    assert qtd["history_starts_date"] == "2026-11-18"
    assert qtd["requested_start_date"] == "2026-10-31"
    assert qtd["start_open"] == Decimal("290000")
    assert qtd["end_open"] == Decimal("230000")

    # 4. Custom range completely before history start (2026-11-01 .. 2026-11-10) -> honest cannot_compute.
    pre_mv = rp_adapter.run_pipeline_movement(
        reader,
        quarter="FY27 Q4",
        as_of="2026-12-14",
        window="custom",
        start_date="2026-11-01",
        end_date="2026-11-10",
    )
    assert pre_mv["status"] == "cannot_compute"
    assert pre_mv["windows"]["custom"]["history_starts_date"] == "2026-11-18"

    # 5. Coverage view honors history_starts_date when STLQ comparison predates 2026-11-18.
    cov = rp_adapter.run_coverage_dashboard_view(reader, quarter="FY27 Q4", as_of="2026-12-14")
    assert cov.get("history_starts_date") == "2026-11-18"


@pytest.mark.parametrize(
    ("state_key", "state_val"),
    [
        ("hubspot.history_backfill_pending", "1"),
        ("history.pending_ids", '["d1"]'),
        ("hubspot.history_pending_ids", '["d2"]'),
    ],
)
def test_pipeline_movement_syncing_loading_state_gates_partial_history(pg_conn, state_key: str, state_val: str):
    team_id, store, now, _pipe_id = _seed_history_workspace(pg_conn, backfill_completed_at=None)
    with store.commit_cycle():
        store.set_state(state_key, state_val, now)

    reader = Reader(pg_conn, team_id)
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")

    # Even though deal_property_history rows exist, history_syncing MUST gate Step 4 so partial history never leaks.
    mv = rp_adapter.run_pipeline_movement(reader, quarter="FY27 Q4", as_of="2026-12-14")
    assert mv["history_syncing"] is True
    assert mv["status"] == "cannot_compute"
    for wkey in ("day", "yesterday", "week", "mtd", "qtd"):
        win = mv["windows"][wkey]
        assert win["status"] == "cannot_compute"
        assert win["history_syncing"] is True
        assert win["current_open"] == Decimal("230000")
        assert win["current_open_count"] == 2

    # Revenue Pulse interactive card MUST emit calm "syncing" state (NEVER "cant_compute")!
    rp_res = rp_adapter.run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-12-14")
    bundle = dashboard_builder.build_revenue_pulse_bundle(reader, rp_res)
    pm_card = bundle["base_dashboard"]["cards"]["pipeline_movement"]
    assert pm_card["chart_state"] == "syncing"
    assert pm_card["headline"] == "Building Q4 pipeline history…"
    assert pm_card["support"] == "Deal history is syncing in the background — refresh in a moment for the full bridge."

    for wkey in ("day", "yesterday", "week", "mtd", "qtd"):
        bwin = pm_card["bridge"][wkey]
        assert bwin["state"] == "syncing"
        assert bwin["headline"] == "Building Q4 pipeline history…"
        assert bwin["support"] == "Deal history is syncing in the background — refresh in a moment for the full bridge."
        assert bwin.get("reason")
        assert bwin["end_open"] == 230000.0
        assert bwin["end_count"] == 2

    # Custom date-range response during syncing ALSO emits state="syncing".
    rng = dashboard_builder.build_movement_range_response(
        reader,
        start_date="2026-12-08",
        end_date="2026-12-14",
        period="FY27 Q4",
    )
    assert rng["window"]["state"] == "syncing"
    assert rng["window"]["headline"] == "Building Q4 pipeline history…"
