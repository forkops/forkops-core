"""Leak-free multi-quarter historical backtesting for ml_forecast@v1."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from forkops_core.packages.engine_helpers import (
    filter_deal_for_engine,
    fiscal_quarter_label,
    load_snapshots_and_deals,
    prior_fiscal_quarters,
    stage_class,
    to_date,
    to_float,
)
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds

from .models import (
    compute_discrete_landing_distribution,
    extract_deal_history_signals,
    fit_stage_slip_calibrator,
)


def _reconstruct_deals_from_history(
    deals: Sequence[Mapping[str, Any]],
    history_rows: Sequence[Mapping[str, Any]],
    *,
    stage_map: Mapping[str, str],
    checkpoint_date: date,
) -> list[dict[str, Any]]:
    """Reconstruct point-in-time deal states strictly from revisions <= checkpoint_date."""
    latest: dict[tuple[str, str], tuple[date, Any]] = {}
    for row in history_rows:
        hid = str(row.get("hubspot_id") or "")
        prop = str(row.get("property_name") or "").strip().lower()
        obs = to_date(row.get("observed_at"))
        if not hid or obs is None or obs > checkpoint_date:
            continue
        key = (hid, prop)
        if key not in latest or obs >= latest[key][0]:
            latest[key] = (obs, row.get("value"))

    reconstructed: list[dict[str, Any]] = []
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        created = to_date(d.get("createdate"))
        if created is None or created > checkpoint_date:
            continue
        if not any((hid, p) in latest for p in ("dealstage", "closedate", "amount")):
            continue
        st_raw = latest.get((hid, "dealstage"))
        cd_raw = latest.get((hid, "closedate"))
        amt_raw = latest.get((hid, "amount"))
        stage_val = stage_map.get(str(st_raw[1]).strip(), str(st_raw[1]).strip()) if st_raw else str(d.get("dealstage") or "Open")
        cdate_val = to_date(cd_raw[1]) if cd_raw else to_date(d.get("closedate"))
        amt_val = to_float(amt_raw[1]) if amt_raw else (to_float(d.get("amount")) or 0.0)
        reconstructed.append({
            **d,
            "dealstage": stage_val,
            "closedate": cdate_val.isoformat() if cdate_val else None,
            "amount": amt_val if amt_val is not None else 0.0,
        })
    return reconstructed


def _select_snapshot_for_checkpoint(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    pq_start: date,
    checkpoint_date: date,
) -> Mapping[str, Any] | None:
    """Pick the closest snapshot on or before checkpoint_date within [pq_start, checkpoint_date]."""
    candidates: list[tuple[date, int, Mapping[str, Any]]] = []
    for snap in snapshots:
        snap_date = to_date(snap.get("taken_at"))
        if snap_date is None or snap_date < pq_start or snap_date > checkpoint_date:
            continue
        # Prefer live over demo on the same day
        live_pref = 0 if snap.get("is_demo") else 1
        candidates.append((snap_date, live_pref, snap))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def compute_model_backtest(
    reader,
    *,
    all_deals: Sequence[Mapping[str, Any]],
    history_rows: Sequence[Mapping[str, Any]],
    stage_map: Mapping[str, str],
    current_fq: str,
    as_of_date: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    selected_pipeline: str | None = None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, str] | None = None,
    allowed_deal_ids: frozenset[str] | None = None,
    backtest_quarters: int = 4,
    lookback_days: int = 365,
    stage_prior_strength: float = 5.0,
    slip_prior_strength: float = 5.0,
    min_stage_sample: int = 3,
    past_due_factor: float = 0.70,
    stagnation_multiplier: float = 2.0,
    stagnation_penalty: float = 0.80,
) -> dict[str, Any]:
    """Evaluate prior completed quarters at equivalent day-of-quarter checkpoints without look-ahead leakage."""
    if backtest_quarters <= 0:
        return {
            "status": "disabled",
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
        }

    q_start, _ = period_bounds(current_fq, fy_start_month=fy_start_month)
    day_of_quarter = max(1, (as_of_date - q_start).days + 1)
    prior_qs = prior_fiscal_quarters(current_fq, backtest_quarters, fy_start_month=fy_start_month)
    if not prior_qs:
        return {
            "status": "cannot_compute",
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
        }

    # Actual final bookings per completed quarter from current scoped deals
    actual_by_q: dict[str, float] = defaultdict(float)
    for d in all_deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"))
        if cdate is None:
            continue
        actual_by_q[fiscal_quarter_label(cdate, fy_start_month=fy_start_month)] += to_float(d.get("amount")) or 0.0

    snapshots, stub_snapshot_deals = load_snapshots_and_deals(reader)

    rows: list[dict[str, Any]] = []
    abs_errors: list[float] = []
    signed_errors: list[float] = []
    hits = 0

    for pq_label, pq_start, pq_end in prior_qs:
        cp_date = min(pq_start + timedelta(days=day_of_quarter - 1), pq_end)
        basis = ""
        pit_deals: list[dict[str, Any]] = []

        snap = _select_snapshot_for_checkpoint(snapshots, pq_start=pq_start, checkpoint_date=cp_date)
        raw_sid = (snap.get("snapshot_id") if snap.get("snapshot_id") is not None else snap.get("id")) if snap is not None else None
        if snap is not None and raw_sid is not None:
            sid_key = str(raw_sid)
            raw_sdeals = stub_snapshot_deals.get(sid_key)
            if raw_sdeals is None and isinstance(raw_sid, int):
                raw_sdeals = stub_snapshot_deals.get(raw_sid)
            if raw_sdeals is None:
                try:
                    raw_sdeals = list(reader.rows("snapshot_deals", snapshot_id=raw_sid))
                except Exception:
                    raw_sdeals = []
            pit_deals = [
                dict(d)
                for d in raw_sdeals
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=config,
                    row_scope=row_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]
            basis = "snapshot"
        elif hasattr(reader, "has_deal_versions") and reader.has_deal_versions():
            cp_cutoff = datetime.combine(cp_date, time.max, tzinfo=UTC)
            raw_vdeals = reader.deal_versions_as_of(cp_cutoff, include_deleted=False)
            pit_deals = [
                {
                    **dict(d),
                    "amount": (
                        d["calibrated_amount"]
                        if d.get("calibrated_amount") is not None
                        else d.get("amount")
                    ),
                }
                for d in raw_vdeals
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=config,
                    row_scope=row_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]
            basis = "deal_timeline"
        if not pit_deals and history_rows:
            pit_deals = _reconstruct_deals_from_history(
                all_deals,
                history_rows,
                stage_map=stage_map,
                checkpoint_date=cp_date,
            )
            basis = "reconstructed_history"

        if not pit_deals:
            continue

        # Training set strictly closed BEFORE cp_date within lookback window (zero look-ahead leakage!)
        train_closed = [
            d
            for d in all_deals
            if stage_class(d.get("dealstage")) in ("closed_won", "closed_lost")
            and (cdate := to_date(d.get("closedate"))) is not None
            and cdate < cp_date
            and (cp_date - cdate).days <= lookback_days
        ]
        if len(train_closed) < 5:
            continue

        pit_signals = extract_deal_history_signals(
            list(all_deals),
            history_rows,
            stage_map=stage_map,
            as_of_date=cp_date,
            fy_start_month=fy_start_month,
        )
        cal = fit_stage_slip_calibrator(
            train_closed,
            pit_signals,
            stage_prior_strength=stage_prior_strength,
            slip_prior_strength=slip_prior_strength,
            min_stage_sample=min_stage_sample,
        )

        qtd_won_pit = 0.0
        weighted_open_pit = 0.0
        open_terms_pit: list[tuple[float, float]] = []
        for d in pit_deals:
            sc = stage_class(d.get("dealstage"))
            cdate = to_date(d.get("closedate"))
            amt = to_float(d.get("amount")) or 0.0
            if sc == "closed_won":
                if cdate is not None and fiscal_quarter_label(cdate, fy_start_month=fy_start_month) == pq_label:
                    qtd_won_pit += amt
            elif sc == "open":
                if cdate is not None and cdate > pq_end:
                    continue
                hid = str(d.get("hubspot_id") or "")
                scount = pit_signals.slip_counts.get(hid, 0)
                dwell = pit_signals.days_in_stage.get(hid)
                st_key = str(d.get("dealstage") or "Open").strip().lower()
                st_med = pit_signals.stage_won_dwell_medians.get(st_key)
                prob, _, _ = cal.estimate_deal_probability(
                    d,
                    slip_count=scount,
                    days_in_stage=dwell,
                    stage_won_median=st_med,
                    past_due=(cdate is not None and cdate < cp_date),
                    win_rate_mult=1.0,
                    slip_discount_pct=0.0,
                    past_due_factor=past_due_factor,
                    stagnation_multiplier=stagnation_multiplier,
                    stagnation_penalty=stagnation_penalty,
                )
                weighted_open_pit += amt * prob
                open_terms_pit.append((amt, prob))

        pit_dist = compute_discrete_landing_distribution(qtd_won_pit, open_terms_pit)
        p50 = round(qtd_won_pit + weighted_open_pit, 2)
        p10 = pit_dist["p10"]
        p90 = pit_dist["p90"]
        actual = round(actual_by_q.get(pq_label, 0.0), 2)

        error_pct: float | None = None
        if actual > 0:
            error_pct = round(((p50 - actual) / actual) * 100.0, 1)
            signed_errors.append(error_pct)
            abs_errors.append(abs(error_pct))
        in_band = p10 <= actual <= p90
        if in_band:
            hits += 1

        rows.append({
            "quarter": pq_label,
            "checkpoint_day": (cp_date - pq_start).days + 1,
            "actual_bookings": actual,
            "predicted_p50": p50,
            "predicted_p10": p10,
            "predicted_p90": p90,
            "error_pct": error_pct,
            "in_band": "yes" if in_band else "no",
            "basis": basis,
        })

    if not rows:
        return {
            "status": "cannot_compute",
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
        }

    mape = round(sum(abs_errors) / len(abs_errors), 1) if abs_errors else None
    bias = round(sum(signed_errors) / len(signed_errors), 1) if signed_errors else None
    hit_rate = round((hits / len(rows)) * 100.0, 1)
    return {
        "status": "ok",
        "rows": rows,
        "mape_pct": mape,
        "signed_bias_pct": bias,
        "hit_rate_pct": hit_rate,
        "quarters_evaluated": len(rows),
    }
