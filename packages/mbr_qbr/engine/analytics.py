"""Deterministic MBR / QBR business-review analytics in exact Decimal (ForkOps 16 Phase 4)."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.engine_helpers import stage_class, to_date
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds, period_label

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TWO_DP = Decimal("0.01")


def _dec(val: Any) -> Decimal:
    if val is None or isinstance(val, bool):
        return ZERO
    if isinstance(val, Decimal):
        return val if val.is_finite() else ZERO
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else ZERO
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _dec_opt(val: Any) -> Decimal | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _r2(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = _dec(val) if not isinstance(val, Decimal) else val
    if not d.is_finite():
        return None
    return float(d.quantize(TWO_DP, rounding=ROUND_HALF_UP))


def _r1(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = _dec(val) if not isinstance(val, Decimal) else val
    if not d.is_finite():
        return None
    return float(d.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _pct_change(cur: Decimal, prev: Decimal) -> float | None:
    if prev <= ZERO:
        return None
    return _r1(((cur - prev) / prev) * HUNDRED)


def _fmt_money(amount: Decimal | float, sym: str = "$") -> str:
    d = _dec(amount)
    abs_val = abs(d)
    sign = "-" if d < ZERO else ""
    if abs_val >= Decimal("1000000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000000')):.2f}M"
    if abs_val >= Decimal("1000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000')):.1f}K"
    return f"{sign}{sym}{float(abs_val):,.0f}"


@dataclass(frozen=True)
class ReviewPeriodWindow:
    cadence: str  # "qbr" | "mbr"
    period: str
    period_start: date
    period_end: date
    effective_end: date
    is_in_flight: bool
    prior_period: str
    prior_start: date
    prior_end: date
    yoy_period: str
    yoy_start: date
    yoy_end: date
    next_period: str
    next_start: date
    next_end: date


def _shift_month(d: date, months: int) -> date:
    y, m0 = divmod(d.year * 12 + (d.month - 1) + months, 12)
    return date(y, m0 + 1, 1)


def resolve_review_period(
    *,
    as_of_date: date,
    review_cadence: str = "qbr",
    period_mode: str = "completed",
    explicit_period: str | None = None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> ReviewPeriodWindow:
    """Resolve target, prior, YoY, and next-period windows honoring fiscal_year_start_month."""
    cadence = "mbr" if str(review_cadence or "qbr").strip().lower() == "mbr" else "qbr"
    monthly = cadence == "mbr"

    if explicit_period and str(explicit_period).strip():
        target_period = str(explicit_period).strip()
        p_start, p_end = period_bounds(target_period, fy_start_month=fy_start_month)
        monthly = not target_period.split()[1].startswith("Q")
        cadence = "mbr" if monthly else "qbr"
    else:
        cur_period = period_label(as_of_date, monthly=monthly, fy_start_month=fy_start_month)
        cur_start, cur_end = period_bounds(cur_period, fy_start_month=fy_start_month)
        mode = str(period_mode or "completed").strip().lower()
        if mode == "in_flight" or as_of_date >= cur_end:
            target_period, p_start, p_end = cur_period, cur_start, cur_end
        else:
            prev_day = cur_start - timedelta(days=1)
            target_period = period_label(prev_day, monthly=monthly, fy_start_month=fy_start_month)
            p_start, p_end = period_bounds(target_period, fy_start_month=fy_start_month)

    effective_end = min(as_of_date, p_end)
    is_in_flight = as_of_date < p_end

    step_months = 1 if monthly else 3
    prior_period = period_label(_shift_month(p_start, -step_months), monthly=monthly, fy_start_month=fy_start_month)
    prior_start, prior_end = period_bounds(prior_period, fy_start_month=fy_start_month)

    yoy_period = period_label(_shift_month(p_start, -12), monthly=monthly, fy_start_month=fy_start_month)
    yoy_start, yoy_end = period_bounds(yoy_period, fy_start_month=fy_start_month)

    next_period = period_label(_shift_month(p_start, step_months), monthly=monthly, fy_start_month=fy_start_month)
    next_start, next_end = period_bounds(next_period, fy_start_month=fy_start_month)

    return ReviewPeriodWindow(
        cadence=cadence,
        period=target_period,
        period_start=p_start,
        period_end=p_end,
        effective_end=effective_end,
        is_in_flight=is_in_flight,
        prior_period=prior_period,
        prior_start=prior_start,
        prior_end=prior_end,
        yoy_period=yoy_period,
        yoy_start=yoy_start,
        yoy_end=yoy_end,
        next_period=next_period,
        next_start=next_start,
        next_end=next_end,
    )


# ---------------------------------------------------------------------------
# Point-in-time state reconstruction + exact Decimal Revenue & Pipeline Bridge
# ---------------------------------------------------------------------------

def _index_history_by_deal(
    history_rows: Sequence[Mapping[str, Any]],
    stage_map: Mapping[str, str],
) -> dict[str, dict[str, list[tuple[date, str]]]]:
    indexed: dict[str, dict[str, list[tuple[date, str]]]] = defaultdict(lambda: defaultdict(list))
    for row in history_rows:
        hid = str(row.get("hubspot_id") or "").strip()
        if not hid:
            continue
        obs = to_date(row.get("observed_at"))
        if obs is None:
            continue
        prop = str(row.get("property_name") or "").strip().lower()
        raw_val = str(row.get("value") or "").strip()
        if not raw_val:
            continue
        if prop == "dealstage":
            raw_val = stage_map.get(raw_val, raw_val)
        if prop in {"dealstage", "closedate", "amount"}:
            indexed[hid][prop].append((obs, raw_val))
    for props in indexed.values():
        for rev_list in props.values():
            rev_list.sort(key=lambda x: x[0])
    return indexed


def _value_as_of(revs: Sequence[tuple[date, str]], anchor: date) -> str | None:
    chosen: str | None = None
    for obs, val in revs:
        if obs <= anchor:
            chosen = val
        else:
            break
    return chosen


def _deal_state_as_of(
    deal: Mapping[str, Any],
    deal_hist: Mapping[str, list[tuple[date, str]]],
    anchor: date,
) -> tuple[bool, str, date | None, Decimal]:
    """Return (exists, stage_class_str, close_date, amount) as of `anchor` without look-ahead."""
    created = to_date(deal.get("createdate"))
    if created is not None and created > anchor:
        return False, "uncreated", None, ZERO

    cur_stage = str(deal.get("dealstage") or "Open")
    cur_sc = stage_class(cur_stage)
    cur_cd = to_date(deal.get("closedate"))
    cur_amt = _dec(deal.get("amount"))

    # Stage as of anchor
    st_val = _value_as_of(deal_hist.get("dealstage", ()), anchor)
    if st_val is not None:
        sc = stage_class(st_val)
    else:
        # Honest fallback when stage history is absent: closed deal was still open before its close date
        if cur_sc in {"closed_won", "closed_lost"} and cur_cd is not None and cur_cd > anchor:
            sc = "open"
        else:
            sc = cur_sc

    # Close date as of anchor
    cd_val = _value_as_of(deal_hist.get("closedate", ()), anchor)
    cd = to_date(cd_val) if cd_val is not None else cur_cd

    # Amount as of anchor
    amt_val = _value_as_of(deal_hist.get("amount", ()), anchor)
    amt = _dec(amt_val) if amt_val is not None else cur_amt

    return True, sc, cd, amt


def compute_revenue_bridge(
    *,
    deals: Sequence[Mapping[str, Any]],
    history_by_deal: Mapping[str, Mapping[str, list[tuple[date, str]]]],
    window: ReviewPeriodWindow,
) -> tuple[list[dict[str, Any]], dict[str, Decimal]]:
    """Compute exact Decimal revenue & pipeline bridge reconciling to the penny (AC-SA-BR-1).

    Identity:
      starting_open + (new_created + amount_expanded + pulled_in)
        - (slipped_out + amount_contracted)
        == ending_open + closed_won + closed_lost
    """
    start_anchor = window.period_start - timedelta(days=1)
    end_anchor = window.effective_end
    p_start = window.period_start
    p_end = window.period_end

    buckets: dict[str, Decimal] = {
        "starting_open": ZERO,
        "new_created": ZERO,
        "amount_expanded": ZERO,
        "pulled_in": ZERO,
        "slipped_out": ZERO,
        "amount_contracted": ZERO,
        "closed_lost": ZERO,
        "closed_won": ZERO,
        "ending_open": ZERO,
    }
    counts: dict[str, int] = {k: 0 for k in buckets}

    for deal in deals:
        hid = str(deal.get("hubspot_id") or "")
        hist = history_by_deal.get(hid, {})
        created = to_date(deal.get("createdate"))

        s_exists, s_sc, s_cd, s_amt = _deal_state_as_of(deal, hist, start_anchor)
        e_exists, e_sc, e_cd, e_amt = _deal_state_as_of(deal, hist, end_anchor)

        in_start = s_exists and s_sc == "open" and s_cd is not None and p_start <= s_cd <= p_end
        in_end_open = e_exists and e_sc == "open" and e_cd is not None and p_start <= e_cd <= p_end
        in_end_won = e_exists and e_sc == "closed_won" and e_cd is not None and p_start <= e_cd <= p_end
        in_end_lost = e_exists and e_sc == "closed_lost" and e_cd is not None and p_start <= e_cd <= p_end

        if in_start:
            buckets["starting_open"] += s_amt
            counts["starting_open"] += 1

        if in_end_open:
            buckets["ending_open"] += e_amt
            counts["ending_open"] += 1
            if in_start:
                if e_amt > s_amt:
                    buckets["amount_expanded"] += e_amt - s_amt
                    counts["amount_expanded"] += 1
                elif e_amt < s_amt:
                    buckets["amount_contracted"] += s_amt - e_amt
                    counts["amount_contracted"] += 1
            else:
                if created is not None and created >= p_start:
                    buckets["new_created"] += e_amt
                    counts["new_created"] += 1
                else:
                    buckets["pulled_in"] += e_amt
                    counts["pulled_in"] += 1
        elif in_end_won:
            buckets["closed_won"] += e_amt
            counts["closed_won"] += 1
            if in_start:
                if e_amt > s_amt:
                    buckets["amount_expanded"] += e_amt - s_amt
                    counts["amount_expanded"] += 1
                elif e_amt < s_amt:
                    buckets["amount_contracted"] += s_amt - e_amt
                    counts["amount_contracted"] += 1
            else:
                # Entered and won in the same period: booked symmetrically on inflow + closed_won!
                if created is not None and created >= p_start:
                    buckets["new_created"] += e_amt
                    counts["new_created"] += 1
                else:
                    buckets["pulled_in"] += e_amt
                    counts["pulled_in"] += 1
        elif in_end_lost:
            buckets["closed_lost"] += e_amt
            counts["closed_lost"] += 1
            if in_start:
                if e_amt > s_amt:
                    buckets["amount_expanded"] += e_amt - s_amt
                    counts["amount_expanded"] += 1
                elif e_amt < s_amt:
                    buckets["amount_contracted"] += s_amt - e_amt
                    counts["amount_contracted"] += 1
            else:
                if created is not None and created >= p_start:
                    buckets["new_created"] += e_amt
                    counts["new_created"] += 1
                else:
                    buckets["pulled_in"] += e_amt
                    counts["pulled_in"] += 1
        elif in_start:
            # Was open in period at start, no longer open/closed in period at end -> slipped out!
            buckets["slipped_out"] += s_amt
            counts["slipped_out"] += 1

    # Verify exact Decimal identity unconditionally
    pos = buckets["new_created"] + buckets["amount_expanded"] + buckets["pulled_in"]
    neg = buckets["slipped_out"] + buckets["amount_contracted"]
    lhs = buckets["starting_open"] + pos - neg
    rhs = buckets["ending_open"] + buckets["closed_won"] + buckets["closed_lost"]
    assert lhs == rhs, f"Revenue bridge mismatch: {lhs} != {rhs}"

    step_defs = [
        ("starting_open", "Starting Open Pipeline", "start", Decimal("1")),
        ("new_created", "New Pipeline Created", "delta", Decimal("1")),
        ("amount_expanded", "Amount Expanded", "delta", Decimal("1")),
        ("pulled_in", "Pulled In", "delta", Decimal("1")),
        ("slipped_out", "Slipped Out", "delta", Decimal("-1")),
        ("amount_contracted", "Amount Contracted", "delta", Decimal("-1")),
        ("closed_lost", "Closed Lost", "delta", Decimal("-1")),
        ("closed_won", "Closed Won", "delta", Decimal("-1")),
        ("ending_open", "Ending Open Pipeline", "total", Decimal("1")),
    ]
    rows = [
        {
            "step_id": sid,
            "step": label,
            "amount": _r2(buckets[sid] * sign) or 0.0,
            "gross_amount": _r2(buckets[sid]) or 0.0,
            "deal_count": counts[sid],
            "step_type": stype,
        }
        for sid, label, stype, sign in step_defs
    ]
    return rows, buckets


# ---------------------------------------------------------------------------
# Period Closed/Created Cohort Summary (for Exec Scorecard & Deltas)
# ---------------------------------------------------------------------------

def _period_cohort_metrics(
    deals: Sequence[Mapping[str, Any]],
    *,
    p_start: date,
    p_end: date,
) -> dict[str, Any]:
    won_amt = ZERO
    won_cnt = 0
    lost_cnt = 0
    created_amt = ZERO
    created_cnt = 0
    cycles: list[float] = []

    for d in deals:
        amt = _dec(d.get("amount"))
        cr = to_date(d.get("createdate"))
        cd = to_date(d.get("closedate"))
        sc = stage_class(d.get("dealstage"))

        if cr is not None and p_start <= cr <= p_end:
            created_amt += amt
            created_cnt += 1

        if cd is not None and p_start <= cd <= p_end:
            if sc == "closed_won":
                won_amt += amt
                won_cnt += 1
                if cr is not None and cd >= cr:
                    cycles.append(float((cd - cr).days))
            elif sc == "closed_lost":
                lost_cnt += 1

    closed_cnt = won_cnt + lost_cnt
    win_rate = _r1((Decimal(won_cnt) / Decimal(closed_cnt)) * HUNDRED) if closed_cnt > 0 else None
    avg_acv = _r2(won_amt / Decimal(won_cnt)) if won_cnt > 0 else None
    med_cycle = _r1(statistics.median(cycles)) if cycles else None

    return {
        "closed_won": won_amt,
        "won_cnt": won_cnt,
        "lost_cnt": lost_cnt,
        "closed_cnt": closed_cnt,
        "win_rate_pct": win_rate,
        "avg_acv": avg_acv,
        "median_cycle_days": med_cycle,
        "pipeline_created": created_amt,
        "created_cnt": created_cnt,
    }


def compute_exec_scorecard(
    *,
    deals: Sequence[Mapping[str, Any]],
    window: ReviewPeriodWindow,
    quota: Decimal,
    ending_open_pipeline: Decimal,
    prior_human_mape_pct: float | None,
    prior_human_bias_pct: float | None,
    prior_model_mape_pct: float | None,
    prior_model_bias_pct: float | None,
    dispersion_meta: Mapping[str, Any],
) -> dict[str, Any]:
    cur = _period_cohort_metrics(deals, p_start=window.period_start, p_end=window.effective_end)
    prev = _period_cohort_metrics(deals, p_start=window.prior_start, p_end=window.prior_end)
    yoy = _period_cohort_metrics(deals, p_start=window.yoy_start, p_end=window.yoy_end)

    cw = cur["closed_won"]
    attainment = _r1((cw / quota) * HUNDRED) if quota > ZERO else None
    variance = _r2(cw - quota) if quota > ZERO else None

    prior_delta_pct = _pct_change(cw, prev["closed_won"]) if prev["closed_cnt"] > 0 else None
    yoy_delta_pct = _pct_change(cw, yoy["closed_won"]) if yoy["closed_cnt"] > 0 else None

    wr_delta = (
        _r1(cur["win_rate_pct"] - prev["win_rate_pct"])
        if cur["win_rate_pct"] is not None and prev["win_rate_pct"] is not None
        else None
    )
    acv_delta = (
        _pct_change(_dec(cur["avg_acv"]), _dec(prev["avg_acv"]))
        if cur["avg_acv"] is not None and prev["avg_acv"] is not None and prev["avg_acv"] > 0
        else None
    )
    cyc_delta = (
        _r1(cur["median_cycle_days"] - prev["median_cycle_days"])
        if cur["median_cycle_days"] is not None and prev["median_cycle_days"] is not None
        else None
    )

    return {
        "period": window.period,
        "review_cadence": window.cadence.upper(),
        "period_status": "in_flight" if window.is_in_flight else "completed",
        "closed_won": _r2(cw) or 0.0,
        "closed_won_deals": cur["won_cnt"],
        "quota": _r2(quota) if quota > ZERO else None,
        "attainment_pct": attainment,
        "variance_to_plan": variance,
        "prior_period": window.prior_period,
        "prior_period_delta_pct": prior_delta_pct,
        "yoy_period": window.yoy_period,
        "yoy_delta_pct": yoy_delta_pct,
        "win_rate_pct": cur["win_rate_pct"],
        "win_rate_delta_pts": wr_delta,
        "avg_acv": cur["avg_acv"],
        "acv_delta_pct": acv_delta,
        "median_cycle_days": cur["median_cycle_days"],
        "cycle_delta_days": cyc_delta,
        "pipeline_created": _r2(cur["pipeline_created"]) or 0.0,
        "ending_open_pipeline": _r2(ending_open_pipeline) or 0.0,
        "pct_reps_at_plan": dispersion_meta.get("pct_reps_at_plan"),
        "top_20_pct_concentration": dispersion_meta.get("top_20_pct_concentration"),
        "prior_human_call_mape_pct": prior_human_mape_pct,
        "prior_human_bias_pct": prior_human_bias_pct,
        "prior_model_mape_pct": prior_model_mape_pct,
        "prior_model_bias_pct": prior_model_bias_pct,
        "human_accuracy_status": "ok" if prior_human_mape_pct is not None else "cannot_compute",
        "model_accuracy_status": "ok" if prior_model_mape_pct is not None else "cannot_compute",
    }


# ---------------------------------------------------------------------------
# Stage Funnel Conversion & Dwell (Current vs Prior Period)
# ---------------------------------------------------------------------------

def compute_funnel_conversion(
    *,
    deals: Sequence[Mapping[str, Any]],
    history_by_deal: Mapping[str, Mapping[str, list[tuple[date, str]]]],
    ordered_stages: Sequence[tuple[int, str]],
    window: ReviewPeriodWindow,
) -> list[dict[str, Any]]:
    stage_order_list = list(ordered_stages)
    if not stage_order_list:
        seen_stages: dict[str, int] = {}
        for d in deals:
            st = str(d.get("dealstage") or "").strip()
            if st and stage_class(st) == "open" and st.lower() not in seen_stages:
                seen_stages[st.lower()] = len(seen_stages)
        stage_order_list = sorted(
            [(idx, s) for s, idx in seen_stages.items()],
            key=lambda x: x[0],
        )
        # Preserve original capitalization where possible
        cap_map = {str(d.get("dealstage") or "").strip().lower(): str(d.get("dealstage") or "").strip() for d in deals}
        stage_order_list = [(idx, cap_map.get(s, s.title())) for idx, s in stage_order_list]

    if not stage_order_list:
        return []

    def _window_stage_stats(w_start: date, w_end: date) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, list[float]]]:
        entered: dict[str, set[str]] = defaultdict(set)
        won_from: dict[str, set[str]] = defaultdict(set)
        dwells: dict[str, list[float]] = defaultdict(list)

        for d in deals:
            hid = str(d.get("hubspot_id") or "")
            if not hid:
                continue
            sc_cur = stage_class(d.get("dealstage"))
            cd_cur = to_date(d.get("closedate"))
            cr_cur = to_date(d.get("createdate"))
            srevs = history_by_deal.get(hid, {}).get("dealstage", [])

            if srevs:
                dedup: list[tuple[date, str]] = []
                for obs, st in srevs:
                    if not dedup or dedup[-1][1].lower() != st.lower():
                        dedup.append((obs, st))
                for idx, (obs, st) in enumerate(dedup):
                    if stage_class(st) != "open":
                        continue
                    if not (w_start <= obs <= w_end):
                        continue
                    st_l = st.lower()
                    entered[st_l].add(hid)
                    if sc_cur == "closed_won":
                        won_from[st_l].add(hid)
                    next_obs = dedup[idx + 1][0] if idx + 1 < len(dedup) else min(w_end, cd_cur or w_end)
                    if next_obs >= obs:
                        dwells[st_l].append(float((next_obs - obs).days))
            else:
                # Fallback when stage history is empty: attribute deals created/closed in window to current open stage
                ref_day = cd_cur if sc_cur in {"closed_won", "closed_lost"} else cr_cur
                if ref_day is not None and w_start <= ref_day <= w_end and sc_cur == "open":
                    st_l = str(d.get("dealstage") or "").strip().lower()
                    if st_l:
                        entered[st_l].add(hid)

        return entered, won_from, dwells

    cur_ent, cur_won, cur_dwell = _window_stage_stats(window.period_start, window.effective_end)
    prev_ent, _, prev_dwell = _window_stage_stats(window.prior_start, window.prior_end)

    rows: list[dict[str, Any]] = []
    for idx, (order_num, label) in enumerate(stage_order_list):
        st_l = label.lower()
        c_set = cur_ent.get(st_l, set())
        p_set = prev_ent.get(st_l, set())
        c_cnt = len(c_set)
        p_cnt = len(p_set)

        stage_to_next: float | None = None
        prior_to_next: float | None = None
        if idx + 1 < len(stage_order_list):
            next_l = stage_order_list[idx + 1][1].lower()
            if c_cnt > 0:
                progressed = len(c_set & cur_ent.get(next_l, set())) + len(cur_won.get(st_l, set()) - cur_ent.get(next_l, set()))
                stage_to_next = _r1(min(100.0, (progressed / c_cnt) * 100.0))
            if p_cnt > 0:
                p_prog = len(p_set & prev_ent.get(next_l, set()))
                prior_to_next = _r1(min(100.0, (p_prog / p_cnt) * 100.0))
        else:
            if c_cnt > 0:
                stage_to_next = _r1((len(cur_won.get(st_l, set())) / c_cnt) * 100.0)

        conv_delta = _r1(stage_to_next - prior_to_next) if (stage_to_next is not None and prior_to_next is not None) else None
        cum_win = _r1((len(cur_won.get(st_l, set())) / c_cnt) * 100.0) if c_cnt > 0 else None
        c_med_d = _r1(statistics.median(cur_dwell[st_l])) if cur_dwell.get(st_l) else None
        p_med_d = _r1(statistics.median(prev_dwell[st_l])) if prev_dwell.get(st_l) else None
        d_delta = _r1(c_med_d - p_med_d) if (c_med_d is not None and p_med_d is not None) else None

        rows.append({
            "stage_order": order_num,
            "stage_label": label,
            "deals_entered": c_cnt,
            "prior_deals_entered": p_cnt,
            "stage_to_next_pct": stage_to_next,
            "prior_stage_to_next_pct": prior_to_next,
            "conversion_delta_pts": conv_delta,
            "cumulative_win_rate_pct": cum_win,
            "median_dwell_days": c_med_d,
            "prior_median_dwell_days": p_med_d,
            "dwell_delta_days": d_delta,
        })
    return rows


# ---------------------------------------------------------------------------
# Segment & Win/Loss Mix Shifts
# ---------------------------------------------------------------------------

def compute_segment_and_win_loss(
    *,
    deals: Sequence[Mapping[str, Any]],
    companies_by_id: Mapping[str, Mapping[str, Any]],
    dimensions: Sequence[str],
    window: ReviewPeriodWindow,
    min_sample_size: int = 5,
) -> list[dict[str, Any]]:
    floor = max(5, int(min_sample_size))

    def _dim_val(d: Mapping[str, Any], dim: str) -> str:
        if dim == "segment":
            return str(d.get("segment") or "").strip()
        if dim == "dealtype":
            return str(d.get("dealtype") or "").strip()
        comp = companies_by_id.get(str(d.get("primary_company_id") or ""), {})
        if dim == "company_industry":
            return str(d.get("company_industry") or comp.get("industry") or "").strip()
        if dim == "company_state_code":
            return str(d.get("company_state_code") or comp.get("state_code") or comp.get("state") or "").strip().upper()
        return str(d.get(dim) or "").strip()

    def _agg(w_start: date, w_end: date) -> tuple[dict[tuple[str, str], dict[str, Any]], Decimal, int]:
        agg: dict[tuple[str, str], dict[str, Any]] = {}
        tot_won_amt = ZERO
        tot_won_cnt = 0
        for d in deals:
            sc = stage_class(d.get("dealstage"))
            if sc not in {"closed_won", "closed_lost"}:
                continue
            cd = to_date(d.get("closedate"))
            if cd is None or not (w_start <= cd <= w_end):
                continue
            amt = _dec(d.get("amount"))
            cr = to_date(d.get("createdate"))
            if sc == "closed_won":
                tot_won_amt += amt
                tot_won_cnt += 1
            for dim in dimensions:
                val = _dim_val(d, dim)
                if not val:
                    continue
                b = agg.setdefault((dim, val), {"won": 0, "lost": 0, "won_amt": ZERO, "cycles": []})
                if sc == "closed_won":
                    b["won"] += 1
                    b["won_amt"] += amt
                    if cr is not None and cd >= cr:
                        b["cycles"].append(float((cd - cr).days))
                else:
                    b["lost"] += 1
        return agg, tot_won_amt, tot_won_cnt

    cur_agg, cur_tot_amt, cur_tot_cnt = _agg(window.period_start, window.effective_end)
    prev_agg, prev_tot_amt, _ = _agg(window.prior_start, window.prior_end)

    rows: list[dict[str, Any]] = []
    for (dim, val), b in sorted(cur_agg.items(), key=lambda item: (item[0][0], -item[1]["won_amt"], item[0][1])):
        n_closed = b["won"] + b["lost"]
        wr = _r1((Decimal(b["won"]) / Decimal(n_closed)) * HUNDRED) if n_closed > 0 else None
        acv = _r2(b["won_amt"] / Decimal(b["won"])) if b["won"] > 0 else None
        cyc = _r1(statistics.median(b["cycles"])) if b["cycles"] else None
        b_share = _r1((b["won_amt"] / cur_tot_amt) * HUNDRED) if cur_tot_amt > ZERO else None
        c_share = _r1((Decimal(b["won"]) / Decimal(cur_tot_cnt)) * HUNDRED) if cur_tot_cnt > 0 else None

        pb = prev_agg.get((dim, val))
        p_wr: float | None = None
        p_share: float | None = None
        if pb:
            pn = pb["won"] + pb["lost"]
            if pn > 0:
                p_wr = _r1((Decimal(pb["won"]) / Decimal(pn)) * HUNDRED)
            if prev_tot_amt > ZERO:
                p_share = _r1((pb["won_amt"] / prev_tot_amt) * HUNDRED)

        wr_delta = _r1(wr - p_wr) if (wr is not None and p_wr is not None) else None
        share_shift = _r1(b_share - p_share) if (b_share is not None and p_share is not None) else None

        rows.append({
            "dimension": dim,
            "bucket": val,
            "closed_won": _r2(b["won_amt"]) or 0.0,
            "closed_deals": n_closed,
            "won_deals": b["won"],
            "win_rate_pct": wr,
            "prior_win_rate_pct": p_wr,
            "win_rate_delta_pts": wr_delta,
            "avg_acv": acv,
            "median_cycle_days": cyc,
            "bookings_share_pct": b_share,
            "deal_count_share_pct": c_share,
            "prior_bookings_share_pct": p_share,
            "share_shift_pts": share_shift,
            "low_sample": n_closed < floor,
        })
    return rows


# ---------------------------------------------------------------------------
# Rep Attainment Dispersion
# ---------------------------------------------------------------------------

def compute_rep_dispersion(
    *,
    deals: Sequence[Mapping[str, Any]],
    quotas_by_owner: Mapping[str, Decimal],
    owner_labels: Mapping[str, str],
    window: ReviewPeriodWindow,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}

    def _ensure(em: str, name: str = "") -> dict[str, Any]:
        key = em.strip().lower()
        if key not in stats:
            stats[key] = {
                "owner_email": key,
                "owner_name": name or owner_labels.get(key, key),
                "won_amt": ZERO,
                "won_cnt": 0,
                "lost_cnt": 0,
                "cycles": [],
            }
        return stats[key]

    for em in quotas_by_owner:
        if em and em != "team":
            _ensure(em)

    tot_won_amt = ZERO
    for d in deals:
        sc = stage_class(d.get("dealstage"))
        if sc not in {"closed_won", "closed_lost"}:
            continue
        cd = to_date(d.get("closedate"))
        if cd is None or not (window.period_start <= cd <= window.effective_end):
            continue
        em = str(d.get("owner_email") or "").strip().lower()
        if not em:
            continue
        st = _ensure(em, str(d.get("owner_name") or ""))
        amt = _dec(d.get("amount"))
        if sc == "closed_won":
            st["won_amt"] += amt
            st["won_cnt"] += 1
            tot_won_amt += amt
            cr = to_date(d.get("createdate"))
            if cr is not None and cd >= cr:
                st["cycles"].append(float((cd - cr).days))
        else:
            st["lost_cnt"] += 1

    rows: list[dict[str, Any]] = []
    bands = {"at_or_above_100": 0, "band_80_99": 0, "below_80": 0, "no_quota": 0}
    quota_carrying = 0

    for em, st in stats.items():
        q = quotas_by_owner.get(em, ZERO)
        if q > ZERO:
            quota_carrying += 1
            att = _r1((st["won_amt"] / q) * HUNDRED)
            if att is not None and att >= 100.0:
                band = ">=100%"
                bands["at_or_above_100"] += 1
            elif att is not None and att >= 80.0:
                band = "80-99%"
                bands["band_80_99"] += 1
            else:
                band = "<80%"
                bands["below_80"] += 1
        else:
            att = None
            band = "no_quota"
            bands["no_quota"] += 1

        n_closed = st["won_cnt"] + st["lost_cnt"]
        wr = _r1((Decimal(st["won_cnt"]) / Decimal(n_closed)) * HUNDRED) if n_closed > 0 else None
        acv = _r2(st["won_amt"] / Decimal(st["won_cnt"])) if st["won_cnt"] > 0 else None
        cyc = _r1(statistics.median(st["cycles"])) if st["cycles"] else None
        b_share = _r1((st["won_amt"] / tot_won_amt) * HUNDRED) if tot_won_amt > ZERO else None

        rows.append({
            "owner_name": st["owner_name"],
            "owner_email": em,
            "closed_won": _r2(st["won_amt"]) or 0.0,
            "quota": _r2(q) if q > ZERO else None,
            "attainment_pct": att,
            "attainment_band": band,
            "closed_won_deals": st["won_cnt"],
            "win_rate_pct": wr,
            "avg_acv": acv,
            "median_cycle_days": cyc,
            "bookings_share_pct": b_share,
        })

    rows.sort(key=lambda r: (-_dec(r["closed_won"]), -(r["attainment_pct"] or -1.0), str(r["owner_name"]).lower()))

    pct_at_plan = _r1((bands["at_or_above_100"] / quota_carrying) * 100.0) if quota_carrying > 0 else None
    top_20_conc: float | None = None
    if rows and tot_won_amt > ZERO:
        top_k = max(1, math.ceil(len(rows) * 0.20))
        top_sum = sum((_dec(r["closed_won"]) for r in rows[:top_k]), ZERO)
        top_20_conc = _r1((top_sum / tot_won_amt) * HUNDRED)

    meta = {
        "quota_carrying_reps": quota_carrying,
        "pct_reps_at_plan": pct_at_plan,
        "top_20_pct_concentration": top_20_conc,
        "bands": bands,
    }
    return rows, meta


# ---------------------------------------------------------------------------
# Forward Outlook (Next-Period Coverage + Top 5 Play Calling Plays)
# ---------------------------------------------------------------------------

def compute_forward_outlook(
    *,
    deals: Sequence[Mapping[str, Any]],
    window: ReviewPeriodWindow,
    next_period_goal: Decimal,
    top_plays: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    next_open = ZERO
    next_open_cnt = 0
    for d in deals:
        if stage_class(d.get("dealstage")) != "open":
            continue
        cd = to_date(d.get("closedate"))
        if cd is not None and window.next_start <= cd <= window.next_end:
            next_open += _dec(d.get("amount"))
            next_open_cnt += 1

    cov_mult = _r2(next_open / next_period_goal) if next_period_goal > ZERO else None
    rows: list[dict[str, Any]] = [
        {
            "item_type": "coverage_summary",
            "next_period": window.next_period,
            "open_pipeline": _r2(next_open) or 0.0,
            "open_deals": next_open_cnt,
            "next_period_goal": _r2(next_period_goal) if next_period_goal > ZERO else None,
            "coverage_multiple": cov_mult,
            "play_id": "",
            "severity": "info",
            "category": "outlook",
            "dollar_impact": _r2(next_open) or 0.0,
            "headline": (
                f"{window.next_period} open pipeline: {_fmt_money(next_open)}"
                + (f" ({cov_mult:.2f}x vs {_fmt_money(next_period_goal)} goal)" if cov_mult is not None else " (no next-period goal configured)")
            ),
            "recommended_action": "Review top 5 active plays below to protect current close and build next-period coverage.",
        }
    ]

    for p in list(top_plays)[:5]:
        rows.append({
            "item_type": "active_play",
            "next_period": window.next_period,
            "open_pipeline": None,
            "open_deals": int(p.get("deal_count") or 0),
            "next_period_goal": None,
            "coverage_multiple": None,
            "play_id": str(p.get("play_id") or ""),
            "severity": str(p.get("severity") or "medium"),
            "category": str(p.get("category") or ""),
            "dollar_impact": _r2(_dec(p.get("dollar_impact"))) or 0.0,
            "headline": str(p.get("headline") or ""),
            "recommended_action": str(p.get("recommended_action") or ""),
        })

    meta = {
        "next_period": window.next_period,
        "next_open_pipeline": _r2(next_open) or 0.0,
        "next_period_goal": _r2(next_period_goal) if next_period_goal > ZERO else None,
        "coverage_multiple": cov_mult,
        "imported_play_count": min(5, len(top_plays)),
    }
    return rows, meta
