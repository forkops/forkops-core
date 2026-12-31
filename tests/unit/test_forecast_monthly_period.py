"""Unit tests for Monthly | Quarterly Sales Forecast & Goals Drawer 3-month breakdown."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from forkops_core.goals.drawer import build_goals_drawer
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
from forkops_core.packages.official import import_official_engine
from forkops_core.time import (
    PeriodSpec,
    normalize_period_unit,
    period_label_for_unit,
    period_ordinal,
    period_unit_for_label,
    prior_periods,
    resolve_period_spec,
)

sf_cadence = import_official_engine("sales_forecast", "cadence")
sf_compute = import_official_engine("sales_forecast", "compute")
sf_models = import_official_engine("sales_forecast", "models")
sf_accuracy = import_official_engine("sales_forecast", "accuracy")


def test_period_spec_and_month_quarter_helpers():
    assert normalize_period_unit("monthly") == "month"
    assert normalize_period_unit("quarterly") == "quarter"
    assert normalize_period_unit(None) == "quarter"
    assert period_unit_for_label("FY27 Dec") == "month"
    assert period_unit_for_label("FY27 Q4") == "quarter"

    with pytest.raises(ValueError):
        period_unit_for_label("FY27 H1")

    spec_q = resolve_period_spec(None, as_of_date=date(2026, 12, 11), unit="quarter", fy_start_month=2)
    assert spec_q == PeriodSpec(label="FY27 Q4", unit="quarter", start=date(2026, 11, 1), end=date(2027, 1, 31))
    assert spec_q.forecast_period == "quarterly"

    spec_m = resolve_period_spec(None, as_of_date=date(2026, 12, 11), unit="month", fy_start_month=2)
    assert spec_m == PeriodSpec(label="FY27 Dec", unit="month", start=date(2026, 12, 1), end=date(2026, 12, 31))
    assert spec_m.forecast_period == "monthly"

    # Explicit monthly period overrides default unit
    spec_exp = resolve_period_spec("FY27 Nov", as_of_date=date(2026, 12, 11), unit="quarter", fy_start_month=2)
    assert spec_exp.unit == "month"
    assert spec_exp.label == "FY27 Nov"

    # Month ordinal increments across adjacent months inside the SAME fiscal quarter (FY27 Q4 = Nov/Dec/Jan)
    assert period_ordinal(date(2026, 11, 10), unit="quarter", fy_start_month=2) == period_ordinal(
        date(2026, 12, 15), unit="quarter", fy_start_month=2
    )
    assert period_ordinal(date(2026, 12, 15), unit="month", fy_start_month=2) == (
        period_ordinal(date(2026, 11, 10), unit="month", fy_start_month=2) + 1
    )

    prev_months = prior_periods("FY27 Dec", 3, fy_start_month=2)
    assert [p[0] for p in prev_months] == ["FY27 Nov", "FY27 Oct", "FY27 Sep"]
    assert period_label_for_unit(date(2027, 1, 15), unit="month", fy_start_month=2) == "FY27 Jan"


def test_monthly_cadence_guardrail_snaps_monthly_submission_to_weekly():
    sched = sf_cadence.resolve_active_cycle_schedule(
        {"cadence": "monthly", "final_due_weekday": 2, "final_due_time_local": "17:00", "timezone": "America/Chicago"},
        as_of_date=date(2026, 12, 10),
        fy_start_month=2,
        fiscal_period="FY27 Dec",
    )
    assert sched.fiscal_period == "FY27 Dec"
    assert "-W" in sched.cycle_key
    assert 1 <= sched.cycle_week_index <= 5


def test_extract_deal_history_signals_cross_month_vs_cross_quarter_slips():
    deals = [
        {"hubspot_id": "d1", "dealstage": "Negotiation", "createdate": "2026-10-15", "closedate": "2026-12-20", "amount": 50000},
    ]
    # Close date pushed from Nov 15 -> Dec 20 (both inside FY27 Q4 when fy_start_month=2)
    history = [
        {"hubspot_id": "d1", "property_name": "closedate", "value": "2026-11-15", "observed_at": "2026-11-01T12:00:00Z"},
        {"hubspot_id": "d1", "property_name": "closedate", "value": "2026-12-20", "observed_at": "2026-11-20T12:00:00Z"},
    ]
    sig_q = sf_models.extract_deal_history_signals(
        deals, history, stage_map={}, as_of_date=date(2026, 12, 10), fy_start_month=2, period_unit="quarter"
    )
    sig_m = sf_models.extract_deal_history_signals(
        deals, history, stage_map={}, as_of_date=date(2026, 12, 10), fy_start_month=2, period_unit="month"
    )
    assert sig_q.slip_counts["d1"] == 0
    assert sig_m.slip_counts["d1"] == 1


def test_compute_sales_forecast_monthly_mode_end_to_end():
    reader = DemoMemoryReader(DemoMemoryAuthProvider().resolve_actor())
    as_of = "2026-12-11"

    q_res = sf_compute.compute_sales_forecast(reader, config={"forecast_period": "quarterly"}, as_of=as_of)
    assert q_res["status"] == "ok"
    assert q_res["fiscal_period"] == "FY27 Q4"
    assert q_res["diagnostics"]["period_unit"] == "quarter"
    assert q_res["diagnostics"]["forecast_period"] == "quarterly"

    m_res = sf_compute.compute_sales_forecast(reader, config={"forecast_period": "monthly"}, as_of=as_of)
    assert m_res["status"] == "ok"
    assert m_res["fiscal_period"] == "FY27 Dec"
    assert m_res["diagnostics"]["period_unit"] == "month"
    assert m_res["diagnostics"]["forecast_period"] == "monthly"
    brief_m = next(o["rows"][0] for o in m_res["outputs"] if o["id"] == "call_brief")
    assert brief_m["period_unit"] == "month"
    assert brief_m["forecast_period"] == "monthly"
    assert brief_m["day_of_quarter"] == 11
    assert brief_m["total_days_in_quarter"] == 31

    avail = [p["period"] for p in m_res["diagnostics"]["available_periods"]]
    assert "FY27 Dec" in avail
    assert "FY27 Nov" in avail
    assert "FY27 Jan" in avail
    assert all("Q" not in p for p in avail)

    # Monthly closed won is strictly <= quarterly closed won for the enclosing quarter
    brief_q = next(o["rows"][0] for o in q_res["outputs"] if o["id"] == "call_brief")
    assert brief_m["closed_won_qtd"] <= brief_q["closed_won_qtd"]

    # Backtest runs on prior months when enabled
    bt_status = m_res["diagnostics"]["backtest_status"]
    assert bt_status["period_unit"] == "month"


def test_forecast_accuracy_separates_monthly_and_quarterly_cycles():
    nodes = [
        {"node_key": "rep_a", "parent_key": None, "node_type": "rep", "layer_depth": 0, "layer_label": "AE", "display_name": "Rep A", "owner_email": "a@acme.com"},
    ]
    deals = [
        {"hubspot_id": "w1", "dealstage": "closedwon", "closedate": "2026-11-18", "amount": 100000, "owner_email": "a@acme.com"},
        {"hubspot_id": "w2", "dealstage": "closedwon", "closedate": "2026-09-20", "amount": 250000, "owner_email": "a@acme.com"},
    ]
    cycles = [
        {"cycle_id": "c_q3", "fiscal_period": "FY27 Q3", "cycle_key": "2026-W40", "cycle_week_index": 9, "status": "locked"},
        {"cycle_id": "c_nov", "fiscal_period": "FY27 Nov", "cycle_key": "2026-W46", "cycle_week_index": 2, "status": "locked"},
    ]
    subs = {
        "c_q3": {"rep_a": {"most_likely_amount": Decimal("250000"), "commit_amount": Decimal("200000")}},
        "c_nov": {"rep_a": {"most_likely_amount": Decimal("110000"), "commit_amount": Decimal("90000")}},
    }

    acc_m = sf_accuracy.compute_forecast_accuracy(
        program={"primary_call_category": "most_likely"},
        nodes=nodes,
        locked_cycles=cycles,
        submissions_by_cycle=subs,
        deals=deals,
        as_of_date=date(2026, 12, 11),
        fy_start_month=2,
        period_unit="month",
    )
    assert acc_m["status"] == "ok"
    assert [r["fiscal_period"] for r in acc_m["rows"]] == ["FY27 Nov"]
    assert acc_m["overall_mape_pct"] == 10.0

    acc_q = sf_accuracy.compute_forecast_accuracy(
        program={"primary_call_category": "most_likely"},
        nodes=nodes,
        locked_cycles=cycles,
        submissions_by_cycle=subs,
        deals=deals,
        as_of_date=date(2026, 12, 11),
        fy_start_month=2,
        period_unit="quarter",
    )
    assert acc_q["status"] == "ok"
    assert [r["fiscal_period"] for r in acc_q["rows"]] == ["FY27 Q3"]
    assert acc_q["overall_mape_pct"] == 0.0


def test_goals_drawer_monthly_mode_and_quarterly_3month_breakdown_and_viewer_redaction():
    reader = DemoMemoryReader(DemoMemoryAuthProvider().resolve_actor())
    # Promote reader actor to non-demo owner for full drawer inspection
    reader.actor = SimpleNamespace(
        user_id=uuid4(),
        actor_role="owner",
        actor_email="cro@fairharbor.io",
        is_demo=False,
        is_read_only=False,
    )
    reader.actor_role = "owner"

    # 1. Quarterly view returns collapsible 3-month breakdown for FY27 Q4 (Nov, Dec, Jan)
    qd = build_goals_drawer(reader, period="FY27 Q4", package_name="sales_forecast")
    assert qd["active"]["period"] == "FY27 Q4"
    assert qd["active"]["period_unit"] == "quarter"
    mb = qd["monthly_breakdown"]
    assert mb is not None
    assert mb["quarter"] == "FY27 Q4"
    assert [m["period"] for m in mb["months"]] == ["FY27 Nov", "FY27 Dec", "FY27 Jan"]
    assert [m["label"] for m in mb["months"]] == ["Nov", "Dec", "Jan"]
    period_vals = [p["period"] for p in qd["catalogs"]["periods"]]
    assert "FY27 Nov" in period_vals and "FY27 Dec" in period_vals and "FY27 Jan" in period_vals

    # 2. Monthly view preserves FY27 Dec (no coercion to FY27 Q4), sets enclosing_quarter, omits monthly_breakdown
    md = build_goals_drawer(reader, period="FY27 Dec", package_name="sales_forecast")
    assert md["active"]["period"] == "FY27 Dec"
    assert md["active"]["period_unit"] == "month"
    assert md["active"]["enclosing_quarter"] == "FY27 Q4"
    assert md["next_quarter"]["period"] == "FY27 Jan"
    assert md["monthly_breakdown"] is None
    m_period_vals = [p["period"] for p in md["catalogs"]["periods"]]
    assert "FY27 Dec" in m_period_vals and "FY27 Q4" in m_period_vals

    # 3. Non-owner Viewer receives strict redaction (zero monthly_breakdown leakage)
    reader.actor = SimpleNamespace(
        user_id=uuid4(),
        actor_role="viewer",
        actor_email="rep@fairharbor.io",
        is_demo=False,
        is_read_only=True,
    )
    reader.actor_role = "viewer"
    vd = build_goals_drawer(reader, period="FY27 Dec", package_name="sales_forecast")
    assert vd["view_only"] is True
    assert vd["active"]["period"] == "FY27 Dec"
    assert vd["active"]["period_unit"] == "month"
    assert "monthly_breakdown" not in vd
    assert "owners" not in vd
