"""Unit tests for weekly forecast snapshot freezing and quarter trajectory computation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from forkops_core.mcp.demo_memory import DemoMemoryReader
from forkops_core.mcp.forecast_service import configure_forecast_program, lock_forecast_cycle, submit_forecast
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols.auth import ActorContext
from forkops_core.time import resolve_zone

_orchestrator = import_official_engine("sales_forecast", "orchestrator")
_compute = import_official_engine("sales_forecast", "compute")
build_prior_trajectory = _orchestrator.build_prior_trajectory
build_trajectory_steps = _orchestrator.build_trajectory_steps
build_weekly_trajectory = _orchestrator.build_weekly_trajectory
compute_sales_forecast = _compute.compute_sales_forecast


class _StubForecastReader:
    def __init__(self) -> None:
        self.conn = None
        self.team_id = uuid4()
        self.actor = ActorContext(
            team_id=self.team_id,
            actor_role="owner",
            actor_email="cro@acme.example",
            actor_user_id=uuid4(),
            is_demo=False,
        )
        self.forecast_programs: list[dict] = []
        self.forecast_hierarchy_nodes: list[dict] = []
        self.forecast_cycles: list[dict] = []
        self.forecast_submissions: list[dict] = []
        self.forecast_notifications_ledger: list[dict] = []
        self._deals = [
            {
                "hubspot_id": "d_won",
                "dealname": "Acme Platform",
                "amount": Decimal("1800000"),
                "dealstage": "closedwon",
                "closedate": "2026-12-05",
                "owner_email": "rep@acme.example",
                "owner_name": "Alex Rep",
                "pipeline": "default",
            },
            {
                "hubspot_id": "d_open",
                "dealname": "Beacon Expansion",
                "amount": Decimal("5500000"),
                "dealstage": "negotiation",
                "closedate": "2026-12-28",
                "owner_email": "rep@acme.example",
                "owner_name": "Alex Rep",
                "pipeline": "default",
            },
        ]
        ver_id = uuid4()
        row_id = uuid4()
        self._goal_active = [{"version_id": ver_id, "row_id": row_id, "is_deleted": False}]
        self._goal_rows = [
            {
                "version_id": ver_id,
                "row_id": row_id,
                "period": "FY27 Q4",
                "metric": "closed_won",
                "dimension_type": "team",
                "dimension_key": "",
                "dimension_value": "team",
                "pipeline_id": None,
                "amount": Decimal("4000000"),
                "is_deleted": False,
            }
        ]

    def workspace(self) -> dict:
        return {"timezone": "America/Chicago", "metadata": {"fiscal_year_start_month": 2}}

    def rows(self, name: str) -> list[dict]:
        if name == "deals":
            return list(self._deals)
        if name == "goal_active":
            return list(self._goal_active)
        if name == "goal_version_rows":
            return list(self._goal_rows)
        if name == "sync_state":
            return [{"key": "hubspot.pipeline_id", "value": "default"}]
        if name == "pipeline_stages":
            return [
                {"pipeline_id": "default", "stage_id": "negotiation", "stage_label": "Negotiation", "stage_class": "open", "display_order": 3},
                {"pipeline_id": "default", "stage_id": "closedwon", "stage_label": "Closed Won", "stage_class": "closed_won", "display_order": 5},
            ]
        return []


def test_lock_forecast_cycle_freezes_full_point_in_time_snapshot():
    reader = _StubForecastReader()
    now = datetime(2026, 12, 15, 22, 0, tzinfo=UTC)
    configure_forecast_program(
        reader,
        program="default",
        title="Sales Forecast",
        cadence="weekly",
        final_due_weekday=2,
        final_due_time_local="17:00",
        timezone="America/Chicago",
        nodes=[
            {"node_key": "cro", "parent_key": None, "node_type": "rollup", "display_name": "Dana Voss", "layer_label": "CRO", "owner_email": "cro@acme.example"},
            {"node_key": "rep", "parent_key": "cro", "node_type": "rep", "display_name": "Alex Rep", "layer_label": "AE", "owner_email": "rep@acme.example"},
        ],
    )
    submit_forecast(
        reader,
        program="default",
        node_key="cro",
        commit_amount=3600000,
        most_likely_amount=4200000,
        best_case_amount=5000000,
        rationale="Locked pre-holiday commit.",
        fiscal_period="FY27 Q4",
        cycle_key="2026-W50",
        now=now,
    )

    locked = lock_forecast_cycle(
        reader,
        program="default",
        fiscal_period="FY27 Q4",
        cycle_key="2026-W50",
        now=now,
    )
    snap = locked["snapshot"]
    assert snap["closed_won_qtd"] == 1800000.0
    assert snap["open_pipeline"] == 5500000.0
    assert snap["quota"] == 4000000.0
    # 5.5M open / (4.0M quota - 1.8M won) = 2.5x coverage
    assert snap["coverage_ratio"] == 2.5
    assert snap["human_call"] == 4200000.0
    assert snap["worst_case"] == 3600000.0
    assert snap["best_case"] == 5000000.0
    assert snap["submitted_count"] == 1
    assert snap["total_count"] == 2
    assert reader.forecast_cycles[0]["metadata"]["snapshot"] == snap


def test_build_weekly_trajectory_and_prior_same_week_comparison():
    c_q3 = {
        "cycle_id": "q3-w9",
        "fiscal_period": "FY27 Q3",
        "cycle_key": "2026-W40",
        "cycle_label": "Week 9",
        "cycle_week_index": 9,
        "status": "locked",
        "locked_at": datetime(2026, 10, 1, 22, 0, tzinfo=UTC),
        "closed_won_at_lock": Decimal("1760000"),
        "metadata": {
            "snapshot": {
                "closed_won_qtd": 1760000.0,
                "open_pipeline": 4480000.0,
                "quota": 4000000.0,
                "coverage_ratio": 2.0,
                "human_call": 3920000.0,
                "worst_case": 3400000.0,
                "best_case": 4600000.0,
                "model_p50": 3880000.0,
                "submitted_count": 6,
                "total_count": 6,
            }
        },
    }
    c_w7 = {
        "cycle_id": "q4-w7",
        "fiscal_period": "FY27 Q4",
        "cycle_key": "2026-W50",
        "cycle_label": "Week 7",
        "cycle_week_index": 7,
        "status": "locked",
        "locked_at": datetime(2026, 12, 15, 22, 0, tzinfo=UTC),
        "closed_won_at_lock": Decimal("1420000"),
        "metadata": {
            "snapshot": {
                "closed_won_qtd": 1420000.0,
                "open_pipeline": 7482000.0,
                "quota": 4000000.0,
                "coverage_ratio": 2.9,
                "human_call": 4400000.0,
                "worst_case": 3700000.0,
                "best_case": 5200000.0,
                "model_p50": 4050000.0,
                "submitted_count": 6,
                "total_count": 6,
            }
        },
    }
    c_w8 = {
        "cycle_id": "q4-w8",
        "fiscal_period": "FY27 Q4",
        "cycle_key": "2026-W51",
        "cycle_label": "Week 8",
        "cycle_week_index": 8,
        "status": "locked",
        "locked_at": datetime(2026, 12, 22, 22, 0, tzinfo=UTC),
        "closed_won_at_lock": Decimal("1780000"),
        "metadata": {
            "snapshot": {
                "closed_won_qtd": 1780000.0,
                "open_pipeline": 5550000.0,
                "quota": 4000000.0,
                "coverage_ratio": 2.5,
                "human_call": 4210000.0,
                "worst_case": 3570000.0,
                "best_case": 5010000.0,
                "model_p50": 3950000.0,
                "submitted_count": 6,
                "total_count": 6,
            }
        },
    }
    c_w9 = {
        "cycle_id": "q4-w9",
        "fiscal_period": "FY27 Q4",
        "cycle_key": "2026-W52",
        "cycle_label": "Week 9",
        "cycle_week_index": 9,
        "status": "open",
        "final_due_at": datetime(2026, 12, 30, 22, 0, tzinfo=UTC),
        "metadata": {},
    }
    subs = [
        {"cycle_id": "q4-w8", "node_key": "cro", "is_current": True, "most_likely_amount": Decimal("4210000"), "commit_amount": Decimal("3570000"), "best_case_amount": Decimal("5010000"), "rationale": "Waiting on Acme security review."},
        {"cycle_id": "q4-w8", "node_key": "east", "is_current": True, "most_likely_amount": Decimal("2150000"), "commit_amount": Decimal("1800000"), "best_case_amount": Decimal("2500000"), "rationale": "Strong enterprise pull-in."},
    ]
    weeks, prior = build_weekly_trajectory(
        cycles=[c_q3, c_w7, c_w8, c_w9],
        submissions=subs,
        root_node_keys={"cro"},
        visible_node_keys={"cro", "east"},
        node_display_by_key={"cro": "Dana Voss", "east": "East Region"},
        node_meta_by_key={"cro": {"layer_depth": 0, "layer_label": "CRO"}, "east": {"layer_depth": 1, "layer_label": "VP"}},
        fiscal_period="FY27 Q4",
        fy_start_month=2,
        active_cycle_key="2026-W52",
        call_brief={
            "cycle_week_index": 9,
            "cycle_label": "Week 9",
            "cycle_status": "open",
            "closed_won_qtd": 2040000.0,
            "quota": 4000000.0,
            "human_call": 4300000.0,
            "human_commit": 3600000.0,
            "human_best_case": 5100000.0,
            "model_p50": 3910000.0,
            "submitted_nodes": 5,
            "total_nodes": 6,
        },
        live_open_pipeline=Decimal("4508000"),
        is_org_scope=True,
        tz=resolve_zone("America/Chicago"),
    )
    assert [w["week_index"] for w in weeks] == [7, 8, 9]
    assert weeks[0]["wow_delta"] is None
    assert weeks[1]["wow_delta"] == -190000.0
    assert weeks[2]["wow_delta"] == 90000.0
    assert weeks[2]["date_label"] == "Live"
    assert weeks[2]["coverage_ratio"] == 2.3
    assert len(weeks[1]["leaders"]) == 2
    assert weeks[1]["leaders"][0]["rationale"] == "Waiting on Acme security review."
    assert prior is not None
    assert prior["fiscal_period"] == "FY27 Q3"
    assert prior["week_index"] == 9
    assert prior["won_pct"] == 44.0
    assert prior["coverage_ratio"] == 2.0


def test_demo_sales_forecast_emits_weekly_trajectory_in_diagnostics():
    actor = ActorContext(team_id=uuid4(), actor_role="owner", actor_email="demo@fairharbor.example", actor_user_id=uuid4(), is_demo=True)
    reader = DemoMemoryReader(actor)
    res = compute_sales_forecast(reader, config={}, params={})
    traj = res["diagnostics"]["weekly_trajectory"]
    assert len(traj) >= 2
    assert traj[0]["status"] == "locked"
    assert traj[0]["won"] == 185000.0
    assert traj[0]["coverage_ratio"] == 2.87
    assert traj[0]["day"] is not None
    assert traj[-1]["is_current"] is True
    assert traj[-1]["date_label"] == "Live"
    won_steps = res["diagnostics"]["won_steps"]
    call_steps = res["diagnostics"]["call_steps"]
    assert len(won_steps) >= 1
    assert won_steps[-1]["cum"] == pytest.approx(res["outputs"][0]["rows"][0]["closed_won_qtd"], abs=0.01)
    assert len(call_steps) >= 2


def test_build_trajectory_steps_captures_deal_step_ups_and_midweek_call_puts_takes():
    tz = resolve_zone("America/Chicago")
    q_start = date(2026, 11, 1)
    q_end = date(2027, 1, 31)
    as_of = date(2026, 12, 29)
    deals = [
        {"hubspot_id": "d1", "dealname": "Alpha Inc", "dealstage": "closedwon", "amount": Decimal("120000"), "closedate": "2026-11-10"},
        {"hubspot_id": "d2", "dealname": "Beta LLC", "dealstage": "closedwon", "amount": Decimal("80000"), "closedate": "2026-12-04"},
        {"hubspot_id": "d3", "dealname": "Gamma Co", "dealstage": "closedwon", "amount": Decimal("150000"), "closedate": "2026-12-04"},
        {"hubspot_id": "d4", "dealname": "Delta Corp", "dealstage": "closedwon", "amount": Decimal("90000"), "closedate": "2026-12-18"},
        {"hubspot_id": "d5", "dealname": "Open Deal", "dealstage": "proposal", "amount": Decimal("500000"), "closedate": "2026-12-20"},
    ]
    cycles = [
        {"cycle_id": "c5", "fiscal_period": "FY27 Q4", "cycle_key": "2026-W49", "cycle_week_index": 5, "status": "locked"},
        {"cycle_id": "c6", "fiscal_period": "FY27 Q4", "cycle_key": "2026-W50", "cycle_week_index": 6, "status": "locked"},
        {"cycle_id": "c9", "fiscal_period": "FY27 Q4", "cycle_key": "2026-W53", "cycle_week_index": 9, "status": "open"},
    ]
    weeks = [
        {"cycle_key": "2026-W49", "week_index": 5, "day": 32, "iso_date": "2026-12-02", "date_label": "Dec 2", "human_call": 4600000.0},
        {"cycle_key": "2026-W50", "week_index": 6, "day": 39, "iso_date": "2026-12-09", "date_label": "Dec 9", "human_call": 4630000.0},
        {"cycle_key": "2026-W53", "week_index": 9, "day": 59, "iso_date": "2026-12-29", "date_label": "Live", "human_call": 4430000.0},
    ]
    hist = [
        {"cycle_id": "c9", "node_key": "cro", "version": 1, "is_current": False, "submitted_at": datetime(2026, 12, 22, 14, 0, tzinfo=UTC), "most_likely_amount": Decimal("4580000"), "rationale": "Morning pass"},
        {"cycle_id": "c9", "node_key": "cro", "version": 2, "is_current": False, "submitted_at": datetime(2026, 12, 22, 18, 0, tzinfo=UTC), "most_likely_amount": Decimal("4550000"), "rationale": "Early Wk 9 read"},
        {"cycle_id": "c9", "node_key": "cro", "version": 3, "is_current": False, "submitted_at": datetime(2026, 12, 29, 14, 0, tzinfo=UTC), "most_likely_amount": Decimal("4200000"), "rationale": "Intraday draft 1"},
        {"cycle_id": "c9", "node_key": "cro", "version": 4, "is_current": False, "submitted_at": datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "most_likely_amount": Decimal("3500000"), "rationale": "Intraday draft 2"},
        {"cycle_id": "c9", "node_key": "cro", "version": 5, "is_current": True, "submitted_at": datetime(2026, 12, 29, 16, 0, tzinfo=UTC), "most_likely_amount": Decimal("4430000"), "rationale": "Slipped deal"},
    ]
    won_steps, call_steps = build_trajectory_steps(
        deals=deals,
        weeks=weeks,
        cycles=cycles,
        root_submission_history=hist,
        root_node_keys={"cro"},
        fiscal_period="FY27 Q4",
        q_start=q_start,
        q_end=q_end,
        as_of_date=as_of,
        tz=tz,
        tz_name="America/Chicago",
    )
    assert [(s["iso_date"], s["delta"], s["cum"], s["count"], s["top"]) for s in won_steps] == [
        ("2026-11-10", 120000.0, 120000.0, 1, "Alpha Inc"),
        ("2026-12-04", 230000.0, 350000.0, 2, "Gamma Co"),
        ("2026-12-18", 90000.0, 440000.0, 1, "Delta Corp"),
    ]
    assert [(s["kind"], s["call"], s["delta"]) for s in call_steps] == [
        ("week", 4600000.0, None),
        ("week", 4630000.0, 30000.0),
        ("edit", 4550000.0, -80000.0),
        ("week", 4430000.0, -120000.0),
    ]

    # Day-1 prior-quarter trajectory works from HubSpot closed-won deals even with zero Q3 locked cycles
    q3_deals = [
        {"hubspot_id": "q3-1", "dealname": "Q3 Early", "dealstage": "closedwon", "amount": Decimal("210000"), "closedate": "2026-08-18"},
        {"hubspot_id": "q3-2", "dealname": "Q3 Mid", "dealstage": "closedwon", "amount": Decimal("340000"), "closedate": "2026-09-22"},
    ]
    pt = build_prior_trajectory(
        deals=q3_deals,
        cycles=[],
        submissions=[],
        root_node_keys={"cro"},
        fiscal_period="FY27 Q4",
        fy_start_month=2,
        is_org_scope=True,
        tz=tz,
        tz_name="America/Chicago",
    )
    assert pt is not None
    assert pt["fiscal_period"] == "FY27 Q3"
    assert pt["won_steps"] == [{"day": 18, "cum": 210000.0}, {"day": 53, "cum": 550000.0}]
    assert pt["weeks"] == []


def test_compute_sales_forecast_uses_cached_reads_and_single_store_load(monkeypatch):
    """Ensure sales_forecast enters reader.cached_reads() and loads forecast store once (zero N× query amplification)."""
    from contextlib import contextmanager

    actor = ActorContext(team_id=uuid4(), actor_role="owner", actor_email="demo@fairharbor.example", actor_user_id=uuid4(), is_demo=True)
    reader = DemoMemoryReader(actor)

    cache_depth = 0
    entered_cached = 0
    orig_rows = reader.rows
    rows_cache: dict[tuple[str, str | None], list[dict]] = {}
    uncached_hits: dict[str, int] = {}

    @contextmanager
    def _counting_cached_reads():
        nonlocal cache_depth, entered_cached
        cache_depth += 1
        if cache_depth == 1:
            entered_cached += 1
            rows_cache.clear()
        try:
            yield reader
        finally:
            cache_depth -= 1
            if cache_depth == 0:
                rows_cache.clear()

    def _counting_rows(table: str, snapshot_id=None):
        key = (table, str(snapshot_id) if snapshot_id is not None else None)
        if cache_depth > 0 and key in rows_cache:
            return list(rows_cache[key])
        uncached_hits[table] = uncached_hits.get(table, 0) + 1
        res = orig_rows(table, snapshot_id=snapshot_id)
        if cache_depth > 0:
            rows_cache[key] = res
        return list(res)

    store_calls = 0
    _human_mod = import_official_engine("sales_forecast", "human")
    orig_load_store = _compute._load_forecast_store_data

    def _counting_store(*a, **kw):
        nonlocal store_calls
        store_calls += 1
        return orig_load_store(*a, **kw)

    monkeypatch.setattr(reader, "cached_reads", _counting_cached_reads)
    monkeypatch.setattr(reader, "rows", _counting_rows)
    monkeypatch.setattr(_compute, "_load_forecast_store_data", _counting_store)
    monkeypatch.setattr(_human_mod, "_load_forecast_store_data", _counting_store)

    res = compute_sales_forecast(reader, config={}, params={"period": "FY27 Q3"})
    assert res["fiscal_period"] == "FY27 Q3"
    assert entered_cached == 1
    assert store_calls == 1
    assert uncached_hits.get("deals", 0) == 1
    assert uncached_hits.get("reps", 0) == 1
    assert uncached_hits.get("sync_state", 0) == 1
    assert uncached_hits.get("goal_active", 0) == 1
    assert uncached_hits.get("goal_version_rows", 0) == 1
