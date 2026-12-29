"""Unit tests and synthetic leave-one-quarter-out backtest for dynamic Q+1 forward coverage."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from packages.sales_analytics.engine.calendar import (
    comparison_period,
    horizon_date_for_quarter,
    horizon_offset,
    next_quarter,
    period_bounds,
    period_label,
    shift_period,
    trailing_completed_quarters,
)
from packages.sales_analytics.engine.forward_coverage import (
    CITATION,
    DEFAULT_FORWARD_COVERAGE_CONFIG,
    SLIP_MULT_MAX,
    SLIP_MULT_MIN,
    attach_quarter_push_counts,
    compute_creation_kernel,
    compute_forward_coverage,
    compute_horizon_cohorts,
    reconstruct_books_at_dates,
    validate_forward_coverage_config,
)
from packages.sales_analytics.engine.history import PROPERTIES, reconstruct_deals_as_of

PIPELINE = "default"
STAGE_MAP = {
    "disc": "Discovery",
    "prop": "Proposal",
    "neg": "Negotiation",
    "won": "Closed won",
    "lost": "Closed lost",
}


def _iso_utc(d: date, hour: int = 16) -> str:
    return f"{d.isoformat()}T{hour:02d}:00:00Z"


def _make_deal(
    hid: str,
    *,
    amount,
    stage: str,
    closedate: date | None,
    createdate: date,
    pipeline_id: str = PIPELINE,
    owner_email: str = "rep@example.test",
    quarter_push_count: int = 0,
    truncated_properties: list[str] | None = None,
) -> dict:
    return {
        "hubspot_id": hid,
        "dealname": f"Deal {hid}",
        "amount": Decimal(str(amount)) if amount is not None else None,
        "dealstage": stage,
        "closedate": closedate.isoformat() if closedate else None,
        "createdate": _iso_utc(createdate),
        "pipeline_id": pipeline_id,
        "owner_email": owner_email,
        "quarter_push_count": quarter_push_count,
        "truncated_properties": list(truncated_properties or []),
    }


# ---------------------------------------------------------------------------
# 1. Fiscal calendar helpers
# ---------------------------------------------------------------------------


def test_calendar_shift_and_next_quarter_feb_and_jan_fy():
    # Feb 1 FY (default)
    assert shift_period("FY27 Q4", 1) == "FY28 Q1"
    assert shift_period("FY27 Q1", -1) == "FY26 Q4"
    assert shift_period("FY27 Q4", 0) == "FY27 Q4"
    assert shift_period("FY27 Q4", -4) == "FY26 Q4"
    assert shift_period("FY27 Jan", 1) == "FY28 Feb"
    assert shift_period("FY27 Feb", -1) == "FY26 Jan"
    assert shift_period("FY27 Nov", 2) == "FY27 Jan"
    assert next_quarter("FY27 Q4") == "FY28 Q1"
    assert next_quarter("FY27 Q1") == "FY27 Q2"

    # Jan 1 FY
    assert shift_period("FY26 Q4", 1, fy_start_month=1) == "FY27 Q1"
    assert shift_period("FY26 Q1", -1, fy_start_month=1) == "FY25 Q4"
    assert shift_period("FY26 Dec", 1, fy_start_month=1) == "FY27 Jan"
    assert next_quarter("FY26 Q4", fy_start_month=1) == "FY27 Q1"

    # Validation
    with pytest.raises(ValueError):
        next_quarter("FY27 Nov")
    with pytest.raises(ValueError):
        shift_period("FY27 Q4", True)  # type: ignore[arg-type]

    # Existing functions preserved
    assert period_label(date(2026, 11, 18)) == "FY27 Q4"
    assert period_bounds("FY28 Q1") == (date(2027, 2, 1), date(2027, 4, 30))
    assert comparison_period("FY27 Q4", date(2026, 11, 18), "quarter")[2] == "FY27 Q3"


def test_trailing_completed_quarters_and_horizon_helpers():
    # Strictly before quarter containing as_of, oldest-first
    assert trailing_completed_quarters(date(2026, 12, 28), count=4) == [
        "FY26 Q4",
        "FY27 Q1",
        "FY27 Q2",
        "FY27 Q3",
    ]
    # Even on the final day of FY27 Q4, FY27 Q4 is the containing quarter -> excluded
    assert trailing_completed_quarters(date(2027, 1, 31), count=2) == [
        "FY27 Q2",
        "FY27 Q3",
    ]
    assert trailing_completed_quarters(date(2027, 2, 1), count=2) == [
        "FY27 Q3",
        "FY27 Q4",
    ]
    assert trailing_completed_quarters(date(2026, 12, 15), count=3, fy_start_month=1) == [
        "FY26 Q1",
        "FY26 Q2",
        "FY26 Q3",
    ]
    assert trailing_completed_quarters(date(2026, 12, 28), count=0) == []

    # Horizon offset 5 weeks before FY28 Q1 (starts 2027-02-01, ends 2027-04-30)
    h = horizon_offset(date(2026, 12, 28), "FY28 Q1")
    assert h["period"] == "FY28 Q1"
    assert h["start"] == "2027-02-01"
    assert h["end"] == "2027-04-30"
    assert h["period_days"] == 89
    assert h["signed_offset_days"] == -35
    assert h["days_to_start"] == 35
    assert h["days_to_end"] == 123
    assert h["weeks_to_start"] == Decimal(5)
    assert h["weeks_to_end"] == Decimal(123) / Decimal(7)
    assert h["is_future_period"] is True

    # Inside period
    h_in = horizon_offset(date(2027, 2, 15), "FY28 Q1")
    assert h_in["signed_offset_days"] == 14
    assert h_in["days_to_start"] == 0
    assert h_in["is_future_period"] is False

    # Mapping offsets onto historical quarters
    assert horizon_date_for_quarter("FY27 Q3", -35) == date(2026, 6, 27)
    # Clamping at end of short 89-day Q1 when offset exceeds length (e.g. from 92-day Q3/Q4)
    assert horizon_date_for_quarter("FY27 Q1", 91) == date(2026, 4, 30)
    assert horizon_date_for_quarter("FY27 Q1", 88) == date(2026, 4, 30)
    assert horizon_date_for_quarter("FY27 Q1", 0) == date(2026, 2, 1)

    with pytest.raises(ValueError):
        horizon_date_for_quarter("FY27 Nov", -10)


# ---------------------------------------------------------------------------
# 2. Config validation
# ---------------------------------------------------------------------------


def test_validate_forward_coverage_config():
    defaults = validate_forward_coverage_config(None)
    assert defaults == DEFAULT_FORWARD_COVERAGE_CONFIG
    assert defaults is not DEFAULT_FORWARD_COVERAGE_CONFIG

    custom = validate_forward_coverage_config(
        {
            "lookback_quarters": 6,
            "include_slip_in": False,
            "stratification": "stage_only",
            "dated_conversion_override": "0.35",
            "baseline_weekly_creation_override": 250000,
            "target_mode": "static_multiple",
            "static_multiple": "3.5",
        }
    )
    assert custom["lookback_quarters"] == 6
    assert custom["include_slip_in"] is False
    assert custom["stratification"] == "stage_only"
    assert custom["dated_conversion_override"] == Decimal("0.35")
    assert custom["baseline_weekly_creation_override"] == Decimal("250000")
    assert custom["static_multiple"] == Decimal("3.5")

    for bad in (
        {"unknown_key": 1},
        {"lookback_quarters": 0},
        {"lookback_quarters": True},
        {"include_slip_in": "yes"},
        {"stratification": "invalid"},
        {"target_mode": "unknown"},
        {"on_track_pct": 80, "watch_pct": 90},
        {"dated_conversion_override": "1.5"},
        {"static_multiple": 0},
        {"creation_cutoff_ratio": 0},
        "not_a_dict",
    ):
        with pytest.raises(ValueError):
            validate_forward_coverage_config(bad)


# ---------------------------------------------------------------------------
# 3. Single-pass sweeper parity & quarter_push_count
# ---------------------------------------------------------------------------


def test_reconstruct_books_at_dates_exact_parity_and_push_counts():
    deals = [
        {"hubspot_id": "d1", "dealname": "Alpha"},
        {"hubspot_id": "d2", "dealname": "Beta"},
        {"hubspot_id": "d3", "dealname": "NoCreate"},
        {"hubspot_id": "d4", "dealname": "UnmappedAndBadAmt"},
    ]
    reps = [
        {
            "email": "Alice@Example.Test",
            "hubspot_owner_id": "own-1",
            "hubspot_owner_ids": ["own-1", "own-old"],
        }
    ]

    # Intentionally UNSORTED history with multi-quarter pushes, intra-quarter move,
    # pull-in + re-push, duplicate timestamps, pipeline switch, and truncation.
    history_rows = [
        # d1: created 2026-03-01 in FY27 Q1; close pushes Q1 -> Q2 -> Q3 (2 pushes!),
        # plus an intra-quarter adjustment in Q2 (0 extra pushes).
        {"hubspot_id": "d1", "property_name": "closedate", "observed_at": "2026-06-15T12:00:00Z", "value": "2026-09-15T12:00:00Z"},
        {"hubspot_id": "d1", "property_name": "pipeline", "observed_at": "2026-03-01T10:00:00Z", "value": PIPELINE},
        {"hubspot_id": "d1", "property_name": "dealstage", "observed_at": "2026-03-01T10:00:00Z", "value": "disc"},
        {"hubspot_id": "d1", "property_name": "amount", "observed_at": "2026-03-01T10:00:00Z", "value": "100000"},
        {"hubspot_id": "d1", "property_name": "hubspot_owner_id", "observed_at": "2026-03-01T10:00:00Z", "value": "own-old"},
        {"hubspot_id": "d1", "property_name": "closedate", "observed_at": "2026-03-01T10:00:00Z", "value": "2026-04-15T12:00:00Z"},
        {"hubspot_id": "d1", "property_name": "closedate", "observed_at": "2026-04-20T12:00:00Z", "value": "2026-05-15T12:00:00Z"},
        {"hubspot_id": "d1", "property_name": "closedate", "observed_at": "2026-05-10T12:00:00Z", "value": "2026-06-20T12:00:00Z"},
        {"hubspot_id": "d1", "property_name": "dealstage", "observed_at": "2026-06-15T12:00:00Z", "value": "neg"},
        {"hubspot_id": "d1", "property_name": "amount", "observed_at": "2026-06-15T12:00:00Z", "value": "125000.50"},
        # Duplicate timestamp on amount: first encountered in input wins (parity with reconstruct_deals_as_of)
        {"hubspot_id": "d1", "property_name": "amount", "observed_at": "2026-06-15T12:00:00Z", "value": "999999"},
        # d2: created 2026-02-15, amount capped before 2026-05-01
        {"hubspot_id": "d2", "property_name": "pipeline", "observed_at": "2026-02-15T10:00:00Z", "value": PIPELINE},
        {"hubspot_id": "d2", "property_name": "dealstage", "observed_at": "2026-02-15T10:00:00Z", "value": "prop"},
        {"hubspot_id": "d2", "property_name": "closedate", "observed_at": "2026-02-15T10:00:00Z", "value": "2026-07-01T12:00:00Z"},
        {"hubspot_id": "d2", "property_name": "amount", "observed_at": "2026-05-01T10:00:00Z", "value": "50000"},
        # d4: unmapped stage + invalid amount + invalid closedate
        {"hubspot_id": "d4", "property_name": "pipeline", "observed_at": "2026-04-01T10:00:00Z", "value": PIPELINE},
        {"hubspot_id": "d4", "property_name": "dealstage", "observed_at": "2026-04-01T10:00:00Z", "value": "archived_xyz"},
        {"hubspot_id": "d4", "property_name": "amount", "observed_at": "2026-04-01T10:00:00Z", "value": "not-a-number"},
        {"hubspot_id": "d4", "property_name": "closedate", "observed_at": "2026-04-01T10:00:00Z", "value": "bad-date"},
    ]

    metadata = []
    for p in PROPERTIES:
        metadata.append({"hubspot_id": "d1", "property_name": p, "deal_created_at": "2026-03-01T10:00:00Z", "hit_revision_cap": False, "oldest_observed_at": "2026-03-01T10:00:00Z"})
        metadata.append({"hubspot_id": "d2", "property_name": p, "deal_created_at": "2026-02-15T10:00:00Z", "hit_revision_cap": p == "amount", "oldest_observed_at": "2026-05-01T10:00:00Z"})
        metadata.append({"hubspot_id": "d3", "property_name": p, "deal_created_at": None, "hit_revision_cap": False, "oldest_observed_at": None})
        metadata.append({"hubspot_id": "d4", "property_name": p, "deal_created_at": "2026-04-01T10:00:00Z", "hit_revision_cap": False, "oldest_observed_at": "2026-04-01T10:00:00Z"})

    timestamps = [
        date(2026, 3, 15),
        date(2026, 4, 25),
        date(2026, 5, 20),
        date(2026, 6, 30),
    ]

    swept = reconstruct_books_at_dates(
        deals=deals,
        history_rows=history_rows,
        metadata=metadata,
        reps=reps,
        stage_map=STAGE_MAP,
        pipeline_id=PIPELINE,
        timestamps=timestamps,
    )

    for ts in timestamps:
        ref = reconstruct_deals_as_of(
            deals=deals,
            history=history_rows,
            metadata=metadata,
            reps=reps,
            stage_map=STAGE_MAP,
            pipeline_id=PIPELINE,
            as_of=ts,
        )
        got = swept[ts]
        assert got["history_disclosure"] == ref["history_disclosure"]
        assert got["warnings"] == ref["warnings"]
        assert got["evaluated_ids"] == ref["evaluated_ids"]
        assert got["truncated_ids"] == ref["truncated_ids"]
        assert got["missing_createdate_ids"] == ref["missing_createdate_ids"]
        # Strip quarter_push_count to confirm 100% field-by-field parity
        got_deals_stripped = [
            {k: v for k, v in d.items() if k != "quarter_push_count"}
            for d in got["deals"]
        ]
        assert got_deals_stripped == ref["deals"]

    # Verify exact quarter_push_count progression on d1 across timestamps
    push_by_ts = {
        ts: next(d["quarter_push_count"] for d in swept[ts]["deals"] if d["hubspot_id"] == "d1")
        for ts in timestamps
    }
    assert push_by_ts == {
        date(2026, 3, 15): 0,  # Q1
        date(2026, 4, 25): 1,  # pushed Q1 -> Q2
        date(2026, 5, 20): 1,  # intra-Q2 move does NOT increment
        date(2026, 6, 30): 2,  # pushed Q2 -> Q3
    }

    # Verify snapshot_books_by_day preference avoids truncation while attaching push counts
    snap_day = date(2026, 3, 15)
    snap_deals = [_make_deal("d2", amount=50000, stage="Proposal", closedate=date(2026, 7, 1), createdate=date(2026, 2, 15))]
    with_snap = reconstruct_books_at_dates(
        deals=deals,
        history_rows=history_rows,
        metadata=metadata,
        reps=reps,
        stage_map=STAGE_MAP,
        pipeline_id=PIPELINE,
        timestamps=timestamps,
        snapshot_books_by_day={snap_day: {"deals": snap_deals}},
    )
    assert with_snap[snap_day]["source_basis"] == "snapshot"
    assert with_snap[snap_day]["truncated_ids"] == set()
    assert with_snap[snap_day]["deals"][0]["amount"] == Decimal("50000")
    assert with_snap[snap_day]["deals"][0]["quarter_push_count"] == 0

    # Verify attach_quarter_push_counts helper does not mutate inputs
    input_deals = [{"hubspot_id": "d1"}, {"hubspot_id": "d2"}]
    enriched = attach_quarter_push_counts(input_deals, history_rows, date(2026, 6, 30))
    assert "quarter_push_count" not in input_deals[0]
    assert {d["hubspot_id"]: d["quarter_push_count"] for d in enriched} == {"d1": 2, "d2": 0}


# ---------------------------------------------------------------------------
# 4. Exact MECE cohort partition & rates
# ---------------------------------------------------------------------------


def test_compute_horizon_cohorts_exact_mece_and_rates():
    # Single completed quarter FY27 Q3 (2026-08-01 .. 2026-10-31), prev FY27 Q2 (2026-05-01 .. 2026-07-31)
    # Evaluate at signed_offset_days = -35 -> t_q = 2026-06-27
    q = "FY27 Q3"
    q_start, q_end = period_bounds(q)
    t_q = horizon_date_for_quarter(q, -35)
    assert t_q == date(2026, 6, 27)

    book_h = {
        "deals": [
            # 1. already_won
            _make_deal("aw1", amount=50000, stage="Closed won", closedate=date(2026, 8, 5), createdate=date(2026, 5, 1)),
            # 2. dated_open_won (2 deals) + dated_open_lost (2 deals)
            _make_deal("do1", amount=100000, stage="Negotiation", closedate=date(2026, 8, 20), createdate=date(2026, 5, 10)),
            _make_deal("do2", amount=100000, stage="Discovery", closedate=date(2026, 9, 15), createdate=date(2026, 5, 20), quarter_push_count=2),
            _make_deal("dl1", amount=100000, stage="Negotiation", closedate=date(2026, 8, 25), createdate=date(2026, 5, 12)),
            _make_deal("dl2", amount=100000, stage="Discovery", closedate=date(2026, 9, 25), createdate=date(2026, 5, 22), quarter_push_count=2),
            # 3. prev_q_open (Q2 open at t_q): 1 slips & wins, 1 slips & loses, 2 stay in Q2
            _make_deal("sl1", amount=80000, stage="Negotiation", closedate=date(2026, 7, 20), createdate=date(2026, 4, 15)),
            _make_deal("sl2", amount=80000, stage="Proposal", closedate=date(2026, 7, 25), createdate=date(2026, 4, 18)),
            _make_deal("q2w", amount=160000, stage="Negotiation", closedate=date(2026, 7, 15), createdate=date(2026, 4, 10)),
            # 4. other_open (Q4 open at t_q): 1 pulls into Q3 & wins, 1 stays in Q4
            _make_deal("pi1", amount=60000, stage="Proposal", closedate=date(2026, 11, 15), createdate=date(2026, 5, 1)),
            _make_deal("pi2", amount=140000, stage="Discovery", closedate=date(2026, 12, 1), createdate=date(2026, 5, 5)),
        ]
    }
    book_end = {
        "deals": [
            _make_deal("aw1", amount=50000, stage="Closed won", closedate=date(2026, 8, 5), createdate=date(2026, 5, 1)),
            _make_deal("do1", amount=120000, stage="Closed won", closedate=date(2026, 8, 20), createdate=date(2026, 5, 10)),  # upsized
            _make_deal("do2", amount=100000, stage="Closed lost", closedate=date(2026, 9, 15), createdate=date(2026, 5, 20)),
            _make_deal("dl1", amount=100000, stage="Closed won", closedate=date(2026, 8, 25), createdate=date(2026, 5, 12)),
            _make_deal("dl2", amount=100000, stage="Closed lost", closedate=date(2026, 9, 25), createdate=date(2026, 5, 22)),
            _make_deal("sl1", amount=80000, stage="Closed won", closedate=date(2026, 8, 10), createdate=date(2026, 4, 15)),
            _make_deal("sl2", amount=80000, stage="Closed lost", closedate=date(2026, 9, 1), createdate=date(2026, 4, 18)),
            _make_deal("q2w", amount=160000, stage="Closed won", closedate=date(2026, 7, 15), createdate=date(2026, 4, 10)),
            _make_deal("pi1", amount=60000, stage="Closed won", closedate=date(2026, 10, 5), createdate=date(2026, 5, 1)),
            _make_deal("pi2", amount=140000, stage="Discovery", closedate=date(2026, 12, 1), createdate=date(2026, 5, 5)),
            # 5. created_pre_q_won (created after t_q=Jun 27, before q_start=Aug 1)
            _make_deal("cpq1", amount=70000, stage="Closed won", closedate=date(2026, 9, 10), createdate=date(2026, 7, 10)),
            # 6. created_in_q_won (created >= q_start=Aug 1)
            _make_deal("ciq1", amount=90000, stage="Closed won", closedate=date(2026, 10, 20), createdate=date(2026, 8, 15)),
            # Created after t_q and lost (affects direct_after_yield denominator)
            _make_deal("cal1", amount=240000, stage="Closed lost", closedate=date(2026, 10, 25), createdate=date(2026, 8, 20)),
        ]
    }

    cohorts = compute_horizon_cohorts(
        historical_books={t_q: book_h, q_end: book_end},
        completed_quarters=[q],
        signed_offset_days=-35,
        pipeline_id=PIPELINE,
        min_cohort_deals=2,
        stage_prior_strength=5,
        slip_prior_strength=5,
    )

    qrow = cohorts["quarters"][0]
    assert qrow["clean"] is True
    assert qrow["already_won"] == Decimal("50000")
    assert qrow["dated_open_won"] == Decimal("220000")  # 120k + 100k
    assert qrow["slipped_in_won"] == Decimal("80000")
    assert qrow["pulled_in_won"] == Decimal("60000")
    assert qrow["created_pre_q_won"] == Decimal("70000")
    assert qrow["created_in_q_won"] == Decimal("90000")
    assert (
        qrow["already_won"]
        + qrow["dated_open_won"]
        + qrow["slipped_in_won"]
        + qrow["pulled_in_won"]
        + qrow["created_pre_q_won"]
        + qrow["created_in_q_won"]
        == qrow["final_won"]
        == Decimal("570000")
    )

    rates = cohorts["rates"]
    # dated_conversion = 220k / 400k = 0.55
    assert rates["dated_conversion"] == Decimal("0.55")
    # slip_in_rate = (80k + 80k) / 320k = 0.5; slipped_conversion = 80k / 160k = 0.5; yield = 0.25
    assert rates["slip_in_rate"] == Decimal("0.5")
    assert rates["slipped_conversion"] == Decimal("0.5")
    assert rates["slip_in_yield"] == Decimal("0.25")
    assert rates["slip_in_rate"] * rates["slipped_conversion"] == rates["slip_in_yield"]
    # pull_in_yield = 60k / 200k = 0.30
    assert rates["pull_in_yield"] == Decimal("0.3")
    # direct_after_yield = (70k + 90k) / (70k + 90k + 240k) = 160k / 400k = 0.40
    assert rates["direct_after_yield"] == Decimal("0.4")
    assert rates["in_q_create_close_share"] == Decimal("90000") / Decimal("570000")


# ---------------------------------------------------------------------------
# 5. Creation kernel: short-cycle vs long-cycle, right-censoring, closed window
# ---------------------------------------------------------------------------


def test_creation_kernel_short_vs_long_cycle_and_uncensored():
    as_of = date(2026, 12, 28)  # 5 weeks before FY28 Q1 (2027-02-01 .. 2027-04-30)

    def _cycle_deals(cycle_days: int, *, add_young_open: bool = False) -> list[dict]:
        deals = []
        # 20 mature deals created 180..220 days before as_of, 25% won at exact cycle_days
        for i in range(20):
            c_day = as_of - timedelta(days=180 + i * 2)
            won = i % 4 == 0
            deals.append(
                _make_deal(
                    f"m-{i}",
                    amount=50000,
                    stage="Closed won" if won else "Closed lost",
                    closedate=c_day + timedelta(days=cycle_days),
                    createdate=c_day,
                )
            )
        # Trailing 8 weeks creation: 8 deals * $50k = $400k -> $50k/wk
        for i in range(8):
            c_day = as_of - timedelta(days=i * 7)
            deals.append(
                _make_deal(
                    f"r-{i}",
                    amount=50000,
                    stage="Discovery",
                    closedate=date(2027, 3, 15),
                    createdate=c_day,
                )
            )
        if add_young_open:
            # 60 brand-new deals created 3 days before as_of (must NOT bias F_win(30)!)
            for i in range(60):
                deals.append(
                    _make_deal(
                        f"y-{i}",
                        amount=50000,
                        stage="Discovery",
                        closedate=date(2027, 4, 15),
                        createdate=as_of - timedelta(days=3),
                    )
                )
        # Add 1 negative-cycle deal that must be excluded cleanly
        deals.append(
            _make_deal(
                "neg-1",
                amount=999999,
                stage="Closed won",
                closedate=as_of - timedelta(days=200),
                createdate=as_of - timedelta(days=150),
            )
        )
        return deals

    k_short = compute_creation_kernel(
        deals=_cycle_deals(30),
        as_of=as_of,
        target_period="FY28 Q1",
        pipeline_id=PIPELINE,
    )
    k_short_with_young = compute_creation_kernel(
        deals=_cycle_deals(30, add_young_open=True),
        as_of=as_of,
        target_period="FY28 Q1",
        pipeline_id=PIPELINE,
    )
    k_long_early = compute_creation_kernel(
        deals=_cycle_deals(120),
        as_of=as_of,
        target_period="FY28 Q1",
        pipeline_id=PIPELINE,
    )
    k_long_closed = compute_creation_kernel(
        deals=_cycle_deals(120),
        as_of=date(2027, 1, 15),  # 105 days before Apr 30 < 120d cycle!
        target_period="FY28 Q1",
        pipeline_id=PIPELINE,
    )

    assert k_short["negative_cycle_excluded_count"] == 1
    assert k_short["overall_win_rate"] == Decimal("0.25")
    assert k_short["median_cycle_days"] == Decimal("30")
    assert k_short["baseline_weekly_creation"] == Decimal("50000")
    assert k_short["creation_window_status"] == "open"
    assert k_short["creation_cutoff_date"] == "2027-03-31"
    # Uncensored invariance: 60 young open deals (age 3d < 30d) must not drag F_win(30) down;
    # at u=30, 20 mature closed + 3 trailing open deals (age 35, 42, 49d) -> 5/23;
    # at u=60, only the 20 mature closed deals qualify -> exact 0.25.
    assert k_short["f_win_summary"][30] == k_short_with_young["f_win_summary"][30] == Decimal(5) / Decimal(23)
    assert k_short["f_win_summary"][60] == k_short_with_young["f_win_summary"][60] == Decimal("0.25")

    # Short cycle has far more effective creation weeks than long cycle at the same horizon
    assert k_short["effective_creation_weeks"] > Decimal("10")
    assert k_long_early["effective_creation_weeks"] < Decimal("1")
    assert k_long_early["remaining_yield_factor"] < k_short["remaining_yield_factor"]

    # Long cycle 2 weeks before Q1 start -> creation window completely closed
    assert k_long_closed["creation_window_status"] == "closed"
    assert k_long_closed["remaining_yield_factor"] == Decimal(0)
    assert k_long_closed["effective_creation_weeks"] == Decimal(0)
    assert k_long_closed["creation_cutoff_date"] == "2026-12-31"

    # Soft calibration against direct_after_yield preserves decay shape while scaling total K_rem
    k_cal = compute_creation_kernel(
        deals=_cycle_deals(30),
        as_of=as_of,
        target_period="FY28 Q1",
        pipeline_id=PIPELINE,
        direct_after_yield=Decimal("0.30"),
    )
    assert k_cal["calibrated_to_direct_cohort"] is True
    assert k_cal["calibration_scale"] > Decimal("1")
    assert k_cal["remaining_yield_factor"] > k_short["remaining_yield_factor"]


# ---------------------------------------------------------------------------
# 6. Empirical Bayes Stage + Slip Stratification & Shrinkage
# ---------------------------------------------------------------------------


def _build_stratified_history(as_of: date) -> tuple[dict[date, dict], list[dict]]:
    """Build 3 clean historical quarters where Negotiation wins 70%, Discovery 10%,
    and multi-slipped deals win at ~0.35x of stage rate."""
    completed = trailing_completed_quarters(as_of, count=3)
    h_off = horizon_offset(as_of, "FY28 Q1")["signed_offset_days"]
    books: dict[date, dict] = {}
    all_deals: list[dict] = []

    for qi, q in enumerate(completed):
        qs, qe = period_bounds(q)
        prev_q = shift_period(q, -1)
        p_qs, p_qe = period_bounds(prev_q)
        t_q = horizon_date_for_quarter(q, h_off)
        h_list = []
        e_list = []

        # 10 Negotiation fresh deals: 7 win (70%)
        for i in range(10):
            hid = f"q{qi}-neg-{i}"
            c_day = qs - timedelta(days=50)
            h_list.append(_make_deal(hid, amount=100000, stage="Negotiation", closedate=qs + timedelta(days=20), createdate=c_day, quarter_push_count=0))
            won = i < 7
            end_d = _make_deal(hid, amount=100000, stage="Closed won" if won else "Closed lost", closedate=qs + timedelta(days=20), createdate=c_day, quarter_push_count=0)
            e_list.append(end_d)
            all_deals.append(end_d)

        # 10 Discovery fresh deals: 1 wins (10%)
        for i in range(10):
            hid = f"q{qi}-disc-{i}"
            c_day = qs - timedelta(days=45)
            h_list.append(_make_deal(hid, amount=100000, stage="Discovery", closedate=qs + timedelta(days=40), createdate=c_day, quarter_push_count=0))
            won = i == 0
            end_d = _make_deal(hid, amount=100000, stage="Closed won" if won else "Closed lost", closedate=qs + timedelta(days=40), createdate=c_day, quarter_push_count=0)
            e_list.append(end_d)
            all_deals.append(end_d)

        # 6 Negotiation multi-slipped (2 pushes) deals: only 1 wins (~17% vs 70% stage!)
        for i in range(6):
            hid = f"q{qi}-mslip-{i}"
            c_day = qs - timedelta(days=120)
            h_list.append(_make_deal(hid, amount=100000, stage="Negotiation", closedate=qs + timedelta(days=30), createdate=c_day, quarter_push_count=2))
            won = i == 0
            end_d = _make_deal(hid, amount=100000, stage="Closed won" if won else "Closed lost", closedate=qs + timedelta(days=30), createdate=c_day, quarter_push_count=2)
            e_list.append(end_d)
            all_deals.append(end_d)

        # 1 tiny Proposal deal in q0 only (n=1 -> must shrink strongly toward portfolio!)
        if qi == 0:
            hid = f"q{qi}-prop-tiny"
            c_day = qs - timedelta(days=45)
            h_list.append(_make_deal(hid, amount=100000, stage="Proposal", closedate=qs + timedelta(days=35), createdate=c_day, quarter_push_count=0))
            end_d = _make_deal(hid, amount=100000, stage="Closed won", closedate=qs + timedelta(days=35), createdate=c_day, quarter_push_count=0)
            e_list.append(end_d)
            all_deals.append(end_d)

        # Q-1 carry-in deals: 2 of 4 slip into Q and 1 wins
        for i in range(4):
            hid = f"q{qi}-prev-{i}"
            c_day = p_qs + timedelta(days=10)
            h_list.append(_make_deal(hid, amount=100000, stage="Negotiation", closedate=p_qe - timedelta(days=5), createdate=c_day))
            if i == 0:
                end_d = _make_deal(hid, amount=100000, stage="Closed won", closedate=qs + timedelta(days=15), createdate=c_day)
            elif i == 1:
                end_d = _make_deal(hid, amount=100000, stage="Closed lost", closedate=qs + timedelta(days=20), createdate=c_day)
            else:
                end_d = _make_deal(hid, amount=100000, stage="Closed won", closedate=p_qe - timedelta(days=5), createdate=c_day)
            e_list.append(end_d)
            all_deals.append(end_d)

        # In-Q created deals (40-day cycle, 25% win)
        for i in range(4):
            hid = f"q{qi}-inqc-{i}"
            c_day = qs + timedelta(days=5)
            won = i == 0
            end_d = _make_deal(hid, amount=100000, stage="Closed won" if won else "Closed lost", closedate=c_day + timedelta(days=40), createdate=c_day)
            e_list.append(end_d)
            all_deals.append(end_d)

        books[t_q] = {"deals": h_list}
        books[qe] = {"deals": e_list}

    return books, all_deals


def test_empirical_bayes_stage_and_slip_shrinkage_and_deltas():
    as_of = date(2026, 12, 28)
    books, hist_closed = _build_stratified_history(as_of)

    # Current book: late-stage heavy vs early-stage & multi-slipped heavy
    late_fresh_open = [
        _make_deal("cur-1", amount=1000000, stage="Negotiation", closedate=date(2027, 2, 20), createdate=date(2026, 12, 1), quarter_push_count=0),
        _make_deal("cur-2", amount=500000, stage="Proposal", closedate=date(2027, 3, 10), createdate=date(2026, 12, 5), quarter_push_count=0),
        _make_deal("cur-3", amount=200000, stage="UnseenStage", closedate=date(2027, 3, 20), createdate=date(2026, 12, 10), quarter_push_count=0),
    ]
    early_slipped_open = [
        _make_deal("cur-a", amount=1000000, stage="Discovery", closedate=date(2027, 2, 20), createdate=date(2026, 10, 1), quarter_push_count=0),
        _make_deal("cur-b", amount=700000, stage="Negotiation", closedate=date(2027, 3, 10), createdate=date(2026, 7, 1), quarter_push_count=2),
    ]

    res_late = compute_forward_coverage(
        current_deals=hist_closed + late_fresh_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("2000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        portal_id="123456",
        config={"lookback_quarters": 3},
        stage_order=["Discovery", "Proposal", "Negotiation"],
    )
    res_early = compute_forward_coverage(
        current_deals=hist_closed + early_slipped_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("2000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3},
    )

    assert res_late["tier"] == "full_dynamic"
    assert res_late["citation"] == CITATION

    # Stage shrinkage checks
    stages = {r["stage"]: r for r in res_late["stage_calibration"]}
    # Proposal had n=1 with 100% raw win -> shrinks heavily toward portfolio (~0.35), NOT 1.0!
    assert stages["Proposal"]["basis"] == "shrunk_stage"
    assert stages["Proposal"]["raw_conversion"] == Decimal("1")
    assert stages["Proposal"]["shrunk_conversion"] < Decimal("0.60")
    # UnseenStage had n=0 -> exact portfolio fallback
    assert stages["UnseenStage"]["basis"] == "portfolio_fallback"
    assert stages["UnseenStage"]["shrunk_conversion"] == res_late["rates"]["dated_conversion"]
    # Large-n Negotiation vs Discovery
    assert stages["Negotiation"]["basis"] == "empirical_stage"
    assert stages["Discovery"]["basis"] == "empirical_stage"
    assert stages["Negotiation"]["shrunk_conversion"] > stages["Discovery"]["shrunk_conversion"] + Decimal("0.25")

    # Slip-count shrinkage & bounds
    slips = {r["bucket"]: r for r in res_early["slip_calibration"]}
    assert SLIP_MULT_MIN <= slips["multi_slipped"]["shrunk_multiplier"] <= SLIP_MULT_MAX
    assert slips["multi_slipped"]["shrunk_multiplier"] < slips["fresh"]["shrunk_multiplier"]

    # Exact identity: portfolio + stage_mix_delta + slip_age_delta == stratified
    for res in (res_late, res_early):
        s = res["summary"]
        assert (
            s["portfolio_expected_from_open"] + s["stage_mix_delta"] + s["slip_age_delta"]
            == s["stratified_expected_from_open"]
        )

    # Late-stage fresh book has positive stage_mix_delta; early+slipped book has negative slip_age_delta
    assert res_late["summary"]["stage_mix_delta"] > Decimal(0)
    assert res_early["summary"]["slip_age_delta"] < Decimal(0)
    assert res_late["summary"]["stratified_expected_from_open"] > res_early["summary"]["stratified_expected_from_open"]

    # Lineage carries HubSpot URLs and per-deal stratified conversion metadata
    assert res_late["lineage"]["target_open"][0]["url"] == "https://app.hubspot.com/contacts/123456/record/0-3/cur-1"
    assert "effective_conversion" in res_late["lineage"]["target_open"][0]


# ---------------------------------------------------------------------------
# 7. Tier A -> Tier B (missing history / truncation > 15%) -> Tier C
# ---------------------------------------------------------------------------


def test_tier_degradation_full_dynamic_to_cycle_adjusted_to_cannot_compute():
    as_of = date(2026, 12, 28)
    books, hist_closed = _build_stratified_history(as_of)
    cur_open = [
        _make_deal("o1", amount=1500000, stage="Negotiation", closedate=date(2027, 3, 1), createdate=date(2026, 12, 1)),
        _make_deal("q0-1", amount=800000, stage="Negotiation", closedate=date(2027, 1, 20), createdate=date(2026, 11, 10)),
    ]

    # Tier A: full_dynamic
    tier_a = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3},
    )
    assert tier_a["status"] == "ok"
    assert tier_a["tier"] == "full_dynamic"
    assert tier_a["summary"]["expected_slip_in_bookings"] > Decimal(0)
    assert len(tier_a["curve"]) == 27
    assert [p["offset_weeks"] for p in tier_a["curve"]] == list(range(-13, 14))
    assert sum(1 for p in tier_a["curve"] if p["is_current"]) == 1

    # Tier B (missing history / Day-1)
    tier_b_no_hist = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books={},
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        history_available=False,
    )
    assert tier_b_no_hist["status"] == "ok"
    assert tier_b_no_hist["tier"] == "cycle_adjusted"
    assert tier_b_no_hist["summary"]["expected_slip_in_bookings"] == Decimal(0)
    assert tier_b_no_hist["summary"]["stage_mix_delta"] == Decimal(0)
    assert tier_b_no_hist["summary"]["slip_age_delta"] == Decimal(0)
    assert any("cycle-adjusted" in n.lower() for n in tier_b_no_hist["notes"])

    # Tier B via truncation > 15% across historical books
    trunc_books = {}
    for day_key, book in books.items():
        trunc_deals = []
        for d in book["deals"]:
            dc = dict(d)
            dc["truncated_properties"] = ["closedate"]
            trunc_deals.append(dc)
        trunc_books[day_key] = {"deals": trunc_deals}

    tier_b_trunc = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=trunc_books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "max_truncation_share": Decimal("0.15")},
    )
    assert tier_b_trunc["status"] == "ok"
    assert tier_b_trunc["tier"] == "cycle_adjusted"
    assert any("truncation" in w.lower() for w in tier_b_trunc["warnings"])

    # Tier C: missing goal
    tier_c_no_goal = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=None,
        goal_basis="none",
        pipeline_id=PIPELINE,
    )
    assert tier_c_no_goal["status"] == "cannot_compute"
    assert tier_c_no_goal["tier"] == "cannot_compute"
    assert "goal" in tier_c_no_goal["reason"].lower()
    assert tier_c_no_goal["summary"]["target_open_pipe"] == Decimal("1500000")

    # Tier C: fewer than min_cohort_deals historical closed deals
    tiny_deals = [
        _make_deal(f"c{i}", amount=100000, stage="Closed won", closedate=date(2026, 9, 1), createdate=date(2026, 8, 1))
        for i in range(3)
    ] + cur_open
    tier_c_sparse = compute_forward_coverage(
        current_deals=tiny_deals,
        historical_books={},
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        history_available=False,
    )
    assert tier_c_sparse["status"] == "cannot_compute"
    assert tier_c_sparse["tier"] == "cannot_compute"
    assert "closed deals" in tier_c_sparse["reason"].lower()


# ---------------------------------------------------------------------------
# 8. Config overrides, target modes & locked headline/action text decisions
# ---------------------------------------------------------------------------


def test_config_overrides_target_modes_and_headline_action_framing():
    as_of = date(2026, 12, 28)
    books, hist_closed = _build_stratified_history(as_of)
    cur_open = [
        _make_deal("o1", amount=1000000, stage="Negotiation", closedate=date(2027, 2, 25), createdate=date(2026, 12, 1)),
        _make_deal("o2", amount=500000, stage="Discovery", closedate=date(2027, 3, 15), createdate=date(2026, 12, 10)),
        _make_deal("q0-1", amount=800000, stage="Negotiation", closedate=date(2027, 1, 20), createdate=date(2026, 11, 15)),
        _make_deal("q2-1", amount=400000, stage="Discovery", closedate=date(2027, 6, 1), createdate=date(2026, 12, 5)),
    ]

    base = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3},
    )
    no_slip = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "include_slip_in": False},
    )
    no_pull = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "include_pull_in": False},
    )
    no_cc = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "include_create_and_close": False},
    )
    port_only = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "stratification": "portfolio"},
    )
    static_3x = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "target_mode": "static_multiple", "static_multiple": Decimal("3.0")},
    )
    stlq = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3, "target_mode": "horizon_stlq"},
    )
    rate_overrides = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("3000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={
            "lookback_quarters": 3,
            "stratification": "portfolio",
            "dated_conversion_override": Decimal("0.40"),
            "slip_in_rate_override": Decimal("0.50"),
            "slipped_conversion_override": Decimal("0.20"),
            "create_and_close_share_override": Decimal("0.10"),
            "baseline_weekly_creation_override": Decimal("100000"),
        },
    )

    assert no_slip["summary"]["expected_slip_in_bookings"] == Decimal(0)
    assert no_slip["summary"]["projected_landing"] < base["summary"]["projected_landing"]
    assert no_pull["summary"]["expected_pull_in_bookings"] == Decimal(0)
    assert no_cc["summary"]["expected_new_pipe_bookings"] == Decimal(0)
    assert no_cc["summary"]["expected_in_q_create_close_bookings"] == Decimal(0)
    assert port_only["summary"]["active_expected_from_open"] == port_only["summary"]["portfolio_expected_from_open"]
    assert static_3x["summary"]["dynamic_target_coverage_x"] == Decimal("3.0")
    assert static_3x["summary"]["dynamic_required_pipe"] == Decimal("9000000")
    assert stlq["summary"]["dynamic_target_coverage_x"] is not None
    assert rate_overrides["summary"]["active_expected_from_open"] == Decimal("600000")  # $1.5M * 0.40
    assert rate_overrides["summary"]["expected_slip_in_bookings"] == Decimal("80000")   # $800k * 0.50 * 0.20
    assert rate_overrides["summary"]["expected_in_q_create_close_bookings"] == Decimal("300000")  # $3M * 0.10
    assert rate_overrides["summary"]["baseline_weekly_creation"] == Decimal("100000")

    # Locked Decision 1 & 2: Behind goal with open creation window
    assert "FY28 Q1 tracking " in base["headline"]
    assert " short (" in base["headline"]
    assert "% of goal)" in base["headline"]
    assert "above pace" in base["action_text"]
    assert "eff. wks" in base["action_text"]
    assert base["cta_label"] == "Plan Q1"

    # Locked Decision 1 & 2: On track / ahead of goal
    on_track = compute_forward_coverage(
        current_deals=hist_closed + cur_open,
        historical_books=books,
        as_of=as_of,
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("500000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3},
    )
    assert on_track["summary"]["verdict_status"] == "on_track"
    assert on_track["summary"]["bookings_gap"] == Decimal(0)
    assert on_track["summary"]["incremental_weekly_pipe_needed"] == Decimal(0)
    assert " short " not in on_track["headline"]
    assert "FY28 Q1 tracking " in on_track["headline"]
    assert on_track["action_text"].startswith("On pace for 5.0 wks out (")

    # Locked Decision 2: Closed creation window
    long_cycle_deals = [
        _make_deal(
            f"lc-{i}",
            amount=100000,
            stage="Closed won" if i % 4 == 0 else "Closed lost",
            closedate=date(2026, 7, 1) + timedelta(days=120 + i),
            createdate=date(2026, 7, 1) + timedelta(days=i),
        )
        for i in range(16)
    ] + [
        _make_deal("open-1", amount=1000000, stage="Negotiation", closedate=date(2027, 3, 1), createdate=date(2026, 10, 1)),
    ]
    closed_win = compute_forward_coverage(
        current_deals=long_cycle_deals,
        historical_books={},
        as_of=date(2027, 1, 15),  # 105 days before Apr 30 < 120d cycle
        target_period="FY28 Q1",
        current_period="FY27 Q4",
        target_goal=Decimal("2000000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        history_available=False,
    )
    assert closed_win["summary"]["creation_window_status"] == "closed"
    assert closed_win["summary"]["incremental_weekly_pipe_needed"] is None
    assert (
        closed_win["action_text"]
        == "Creation window closed — protect FY27 Q4 carry-in & convert open book"
    )


# ---------------------------------------------------------------------------
# 9. Synthetic Leave-One-Quarter-Out (LOQO) End-to-End Backtest
# ---------------------------------------------------------------------------


def test_synthetic_leave_one_quarter_out_backtest():
    """Simulate 5 full fiscal quarters via deal property history, reconstruct
    via single-pass sweeper, and validate out-of-sample Q+1 projections at T-5w."""
    quarters = ["FY26 Q4", "FY27 Q1", "FY27 Q2", "FY27 Q3", "FY27 Q4"]
    deals = []
    history_rows = []
    metadata = []
    reps = [{"email": "rep@example.test", "hubspot_owner_id": "own-1"}]
    actual_won_by_q: dict[str, Decimal] = {}

    def _add_history_deal(
        hid: str,
        *,
        created: date,
        init_stage: str,
        init_amt: int,
        init_close: date,
        end_stage: str,
        end_date: date,
        end_close: date | None = None,
        push_dates: list[tuple[date, date]] = (),
    ):
        deals.append({"hubspot_id": hid, "dealname": hid})
        t0 = _iso_utc(created, 14)
        for p, v in (
            ("pipeline", PIPELINE),
            ("dealstage", init_stage),
            ("amount", str(init_amt)),
            ("closedate", _iso_utc(init_close, 16)),
            ("hubspot_owner_id", "own-1"),
        ):
            history_rows.append({"hubspot_id": hid, "property_name": p, "observed_at": t0, "value": v})
            metadata.append(
                {
                    "hubspot_id": hid,
                    "property_name": p,
                    "deal_created_at": t0,
                    "hit_revision_cap": False,
                    "oldest_observed_at": t0,
                }
            )
        for obs_d, new_close in push_dates:
            history_rows.append(
                {"hubspot_id": hid, "property_name": "closedate", "observed_at": _iso_utc(obs_d, 15), "value": _iso_utc(new_close, 16)}
            )
        final_close = end_close or init_close
        if final_close != init_close and not push_dates:
            history_rows.append(
                {"hubspot_id": hid, "property_name": "closedate", "observed_at": _iso_utc(end_date, 15), "value": _iso_utc(final_close, 16)}
            )
        history_rows.append(
            {"hubspot_id": hid, "property_name": "dealstage", "observed_at": _iso_utc(end_date, 16), "value": end_stage}
        )

    # Stationary generative process across all 5 quarters:
    # - 10 Negotiation deals dated for Q at T-5w ($100k each), 60% win -> $600k
    # - 10 Discovery deals dated for Q at T-5w ($100k each), 20% win -> $200k
    # - 4 Q-1 deals open at T-5w ($100k each): 2 slip into Q, 1 wins -> $100k
    # - 8 deals created after T-5w (45d cycle, $100k each): 25% win -> $200k
    # Total realized bookings per quarter = $1,100,000!
    for qi, q in enumerate(quarters):
        qs, qe = period_bounds(q)
        prev_q = shift_period(q, -1)
        p_qs, p_qe = period_bounds(prev_q)
        won_total = Decimal(0)

        for i in range(10):
            won = i < 6
            _add_history_deal(
                f"q{qi}-neg-{i}",
                created=qs - timedelta(days=55),
                init_stage="neg",
                init_amt=100000,
                init_close=qs + timedelta(days=20 + i),
                end_stage="won" if won else "lost",
                end_date=qs + timedelta(days=20 + i),
            )
            if won:
                won_total += Decimal("100000")

        for i in range(10):
            won = i < 2
            _add_history_deal(
                f"q{qi}-disc-{i}",
                created=qs - timedelta(days=50),
                init_stage="disc",
                init_amt=100000,
                init_close=qs + timedelta(days=40 + i),
                end_stage="won" if won else "lost",
                end_date=qs + timedelta(days=40 + i),
            )
            if won:
                won_total += Decimal("100000")

        # Carry-in deals from prev_q (open in prev_q at T-5w)
        for i in range(4):
            slips = i < 2
            won = i == 0
            c_day = p_qs + timedelta(days=15)
            init_cl = p_qe - timedelta(days=5)
            if slips:
                final_cl = qs + timedelta(days=15 + i * 5)
                _add_history_deal(
                    f"q{qi}-carry-{i}",
                    created=c_day,
                    init_stage="neg",
                    init_amt=100000,
                    init_close=init_cl,
                    end_stage="won" if won else "lost",
                    end_date=final_cl,
                    push_dates=[(qs - timedelta(days=2), final_cl)],
                )
                if won:
                    won_total += Decimal("100000")
            else:
                _add_history_deal(
                    f"q{qi}-carry-{i}",
                    created=c_day,
                    init_stage="neg",
                    init_amt=100000,
                    init_close=init_cl,
                    end_stage="lost",
                    end_date=init_cl,
                )

        # Post-T-5w created deals (45d cycle, evenly spaced across 8 weeks before cutoff)
        for i in range(8):
            c_day = qs - timedelta(days=30) + timedelta(days=i * 7)
            cl_day = c_day + timedelta(days=45)
            won = i % 4 == 0
            _add_history_deal(
                f"q{qi}-new-{i}",
                created=c_day,
                init_stage="disc",
                init_amt=100000,
                init_close=cl_day,
                end_stage="won" if won else "lost",
                end_date=cl_day,
            )
            if won and qs <= cl_day <= qe:
                won_total += Decimal("100000")

        actual_won_by_q[q] = won_total

    # Evaluate out-of-sample on FY27 Q4 (using strictly prior quarters FY26 Q4..FY27 Q3 as history!)
    eval_target = "FY27 Q4"
    eval_current = "FY27 Q3"
    eval_as_of = horizon_date_for_quarter(eval_target, -35)  # 5 weeks before FY27 Q4

    # Reconstruct all needed historical dates strictly <= eval_as_of (zero future leakage!)
    prior_qs = trailing_completed_quarters(eval_as_of, count=3)  # FY26 Q4, FY27 Q1, FY27 Q2
    needed_dates = {eval_as_of}
    for pq in prior_qs:
        _, pq_end = period_bounds(pq)
        needed_dates.add(horizon_date_for_quarter(pq, -35))
        needed_dates.add(pq_end)
    assert all(d <= eval_as_of for d in needed_dates)

    books = reconstruct_books_at_dates(
        deals=deals,
        history_rows=history_rows,
        metadata=metadata,
        reps=reps,
        stage_map=STAGE_MAP,
        pipeline_id=PIPELINE,
        timestamps=sorted(needed_dates),
    )

    result = compute_forward_coverage(
        current_deals=books[eval_as_of]["deals"],
        historical_books=books,
        as_of=eval_as_of,
        target_period=eval_target,
        current_period=eval_current,
        target_goal=Decimal("1200000"),
        goal_basis="team",
        pipeline_id=PIPELINE,
        config={"lookback_quarters": 3},
    )

    assert result["status"] == "ok"
    assert result["tier"] == "full_dynamic"
    assert result["rates"]["clean_quarters_count"] == 3

    # Bridge components reconcile to exact Decimal projected_landing
    comp_sum = sum(
        (b["amount"] for b in result["bridge"] if b["kind"] == "component"),
        Decimal(0),
    )
    assert comp_sum == result["summary"]["projected_landing"]

    # Out-of-sample projection accuracy check vs realized FY27 Q4 bookings ($1.1M)
    actual = actual_won_by_q[eval_target]
    projected = result["summary"]["projected_landing"]
    rel_error = abs(projected - actual) / actual
    assert rel_error <= Decimal("0.15"), f"LOQO error too high: projected={projected}, actual={actual}"
