"""Deterministic forecasting models, Empirical Bayes stage+slip calibration, and risk scoring."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from forkops_core.packages.engine_helpers import (
    stage_class,
    to_date,
    to_float,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    normalize_period_unit,
    period_bounds,
    period_label_for_unit,
    period_ordinal,
    period_unit_for_label,
)

STAGE_ORDER_PRIORS: dict[str, float] = {
    "commit": 1.35,
    "contract": 1.30,
    "negotiation": 1.25,
    "proposal": 1.00,
    "best_case": 1.00,
    "demo": 0.75,
    "discovery": 0.55,
    "qualified": 0.55,
    "appointment": 0.45,
    "pipeline": 0.75,
}

# Fallback multiplicative decay when a deal has observed quarter pushes in history
# but historical closed deals have sparse slip transitions (<3 observations in bucket).
DEFAULT_SLIP_DECAY: dict[str, float] = {
    "0": 1.00,
    "1": 0.85,
    "2+": 0.65,
}


@dataclass(frozen=True)
class DealHistorySignals:
    slip_counts: dict[str, int]
    days_in_stage: dict[str, int | None]
    visited_stages_by_deal: dict[str, set[str]]
    stage_won_dwell_medians: dict[str, float]
    overall_won_cycle_median: float | None
    overall_won_cycle_p25: float | None
    has_stage_history: bool
    has_slip_history: bool


def slip_bucket(slip_count: int) -> str:
    if slip_count <= 0:
        return "0"
    if slip_count == 1:
        return "1"
    return "2+"


def _resolve_stage_name(raw_value: Any, stage_map: Mapping[str, str]) -> str:
    txt = str(raw_value or "").strip()
    if not txt:
        return ""
    return stage_map.get(txt, txt)


def _percentile(sorted_vals: Sequence[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, pct)) * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def extract_deal_history_signals(
    deals: Sequence[Mapping[str, Any]],
    history_rows: Sequence[Mapping[str, Any]],
    *,
    stage_map: Mapping[str, str],
    as_of_date: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    period_unit: str = "quarter",
) -> DealHistorySignals:
    """Compute per-deal cross-period push slip counts, stage dwell days, and visited-stage history."""
    unit = normalize_period_unit(period_unit)
    deal_by_id: dict[str, Mapping[str, Any]] = {
        str(d.get("hubspot_id") or ""): d
        for d in deals
        if d.get("hubspot_id") not in (None, "")
    }
    close_revs: dict[str, list[tuple[date, date]]] = defaultdict(list)
    stage_revs: dict[str, list[tuple[date, str]]] = defaultdict(list)

    for row in history_rows:
        hid = str(row.get("hubspot_id") or "")
        if not hid or hid not in deal_by_id:
            continue
        obs_date = to_date(row.get("observed_at"))
        if obs_date is None or obs_date > as_of_date:
            continue
        prop = str(row.get("property_name") or "").strip().lower()
        if prop == "closedate":
            cdate = to_date(row.get("value"))
            if cdate is not None:
                close_revs[hid].append((obs_date, cdate))
        elif prop == "dealstage":
            st = _resolve_stage_name(row.get("value"), stage_map)
            if st:
                stage_revs[hid].append((obs_date, st))

    slip_counts: dict[str, int] = {}
    days_in_stage: dict[str, int | None] = {}
    visited_stages_by_deal: dict[str, set[str]] = {}
    won_stage_dwells: dict[str, list[float]] = defaultdict(list)
    won_cycles: list[float] = []

    for hid, deal in deal_by_id.items():
        # 1. Cross-period close date push count (cross-quarter or cross-month per active forecast unit)
        crevs = sorted(close_revs.get(hid, ()), key=lambda x: x[0])
        pushes = 0
        prev_ord: int | None = None
        for _, cdate in crevs:
            p_ord = period_ordinal(cdate, unit=unit, fy_start_month=fy_start_month)
            if prev_ord is not None and p_ord > prev_ord:
                pushes += 1
            prev_ord = p_ord
        slip_counts[hid] = pushes

        # 2. Stage transitions, dwell days, and visited stages
        srevs = sorted(stage_revs.get(hid, ()), key=lambda x: x[0])
        sc = stage_class(deal.get("dealstage"))
        cur_stage = str(deal.get("dealstage") or "Open").strip()
        created = to_date(deal.get("createdate"))
        closed = to_date(deal.get("closedate"))

        visited: set[str] = set()
        if srevs:
            dedup: list[tuple[date, str]] = []
            for obs, st in srevs:
                if not dedup or dedup[-1][1].lower() != st.lower():
                    dedup.append((obs, st))
            for idx, (obs, st) in enumerate(dedup):
                if stage_class(st) == "open":
                    visited.add(st.lower())
                    if sc == "closed_won":
                        next_obs = dedup[idx + 1][0] if idx + 1 < len(dedup) else (closed or as_of_date)
                        dwell = max(0, (next_obs - obs).days)
                        won_stage_dwells[st.lower()].append(float(dwell))
            # Current stage entry date for open deals
            if sc == "open":
                entered = dedup[-1][0]
                for obs, st in reversed(dedup):
                    if st.lower() == cur_stage.lower():
                        entered = obs
                        break
                days_in_stage[hid] = max(0, (as_of_date - entered).days)
            else:
                days_in_stage[hid] = None
        else:
            if sc == "open":
                days_in_stage[hid] = max(0, (as_of_date - created).days) if created is not None else None
            else:
                days_in_stage[hid] = None
        visited_stages_by_deal[hid] = visited

        if sc == "closed_won" and created is not None and closed is not None and closed >= created:
            won_cycles.append(float((closed - created).days))

    stage_won_dwell_medians: dict[str, float] = {
        st: round(float(statistics.median(vals)), 1)
        for st, vals in won_stage_dwells.items()
        if vals
    }
    won_cycles_sorted = sorted(won_cycles)
    overall_median = round(float(statistics.median(won_cycles_sorted)), 1) if won_cycles_sorted else None
    overall_p25 = round(float(_percentile(won_cycles_sorted, 0.25) or 0.0), 1) if won_cycles_sorted else None

    closed_with_stage_hist = sum(
        1
        for hid, deal in deal_by_id.items()
        if stage_class(deal.get("dealstage")) in ("closed_won", "closed_lost")
        and bool(visited_stages_by_deal.get(hid))
    )
    has_slip_history = any(pushes > 0 for pushes in slip_counts.values())

    return DealHistorySignals(
        slip_counts=slip_counts,
        days_in_stage=days_in_stage,
        visited_stages_by_deal=visited_stages_by_deal,
        stage_won_dwell_medians=stage_won_dwell_medians,
        overall_won_cycle_median=overall_median,
        overall_won_cycle_p25=overall_p25,
        has_stage_history=closed_with_stage_hist >= 3,
        has_slip_history=has_slip_history,
    )


@dataclass(frozen=True)
class EmpiricalStageSlipCalibrator:
    overall_win_rate: float
    historical_closed_count: int
    cat_stats: dict[str, tuple[int, int]]
    stage_stats: dict[str, tuple[int, int]]
    slip_stats: dict[str, tuple[int, int]]
    calibration_tier: str
    brier_score: float
    stage_prior_strength: float
    slip_prior_strength: float
    min_stage_sample: int

    def estimate_deal_probability(
        self,
        deal: Mapping[str, Any],
        *,
        slip_count: int,
        days_in_stage: int | None,
        stage_won_median: float | None,
        past_due: bool,
        win_rate_mult: float,
        slip_discount_pct: float,
        past_due_factor: float,
        stagnation_multiplier: float,
        stagnation_penalty: float,
    ) -> tuple[float, str, bool]:
        """Return (probability, calibration_basis, is_stage_stalled)."""
        stage_raw = str(deal.get("dealstage") or "Open").strip()
        stage_key = stage_raw.lower()
        fc_key = str(deal.get("forecast_category") or deal.get("segment") or "default").strip().lower() or "default"

        # 1. Stage conversion base with Empirical Bayes shrinkage
        if stage_key in self.stage_stats and self.stage_stats[stage_key][1] >= 1:
            w_s, n_s = self.stage_stats[stage_key]
            alpha = self.stage_prior_strength
            base = (w_s + alpha * self.overall_win_rate) / (n_s + alpha)
            basis = f"eb_stage_{stage_key} (n={n_s})"
        else:
            w_c, n_c = self.cat_stats.get(fc_key, (0, 0))
            if n_c >= self.min_stage_sample:
                alpha = self.stage_prior_strength
                base = (w_c + alpha * self.overall_win_rate) / (n_c + alpha)
                basis = f"eb_{fc_key} (n={n_c})"
            else:
                base = self.overall_win_rate
                basis = f"empirical_overall (n={self.historical_closed_count})"
            prior_mult = 1.0
            for token, mult in STAGE_ORDER_PRIORS.items():
                if token in stage_key:
                    prior_mult = mult
                    break
            base = base * prior_mult

        # 2. Slip-age Empirical Bayes factor
        sb = slip_bucket(slip_count)
        slip_mult = 1.0
        if sb != "0":
            w_b, n_b = self.slip_stats.get(sb, (0, 0))
            if n_b >= 3 and self.overall_win_rate > 0:
                beta = self.slip_prior_strength
                p_slip = (w_b + beta * self.overall_win_rate) / (n_b + beta)
                slip_mult = min(1.0, max(0.35, p_slip / max(self.overall_win_rate, 0.05)))
                basis += f" · slip_{sb}_eb(n={n_b})"
            else:
                slip_mult = DEFAULT_SLIP_DECAY[sb]
                basis += f" · slip_{sb}_prior"

        # 3. Stage stagnation penalty
        is_stalled = (
            days_in_stage is not None
            and stage_won_median is not None
            and stage_won_median >= 3.0
            and days_in_stage > stagnation_multiplier * stage_won_median
        )
        stall_mult = stagnation_penalty if is_stalled else 1.0

        # 4. Past-due & scenario overrides
        pd_mult = past_due_factor if past_due else 1.0
        adjusted = base * slip_mult * stall_mult * pd_mult * win_rate_mult * (1.0 - slip_discount_pct / 100.0)
        prob = max(0.02, min(0.95, adjusted))
        return prob, basis, is_stalled


def fit_stage_slip_calibrator(
    closed_deals: Sequence[Mapping[str, Any]],
    history_signals: DealHistorySignals,
    *,
    stage_prior_strength: float = 5.0,
    slip_prior_strength: float = 5.0,
    min_stage_sample: int = 3,
) -> EmpiricalStageSlipCalibrator:
    """Fit deterministic Empirical Bayes stage + slip-age conversion tables and leave-one-out Brier score."""
    total = len(closed_deals)
    won_count = sum(1 for d in closed_deals if stage_class(d.get("dealstage")) == "closed_won")
    overall_win_rate = won_count / total

    cat_raw: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    seg_raw: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    stage_raw: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    slip_raw: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    post_outcome_labels = frozenset({
        "closed", "closedwon", "closedlost", "closed_won", "closed_lost",
        "omitted", "commit", "best_case", "bestcase", "most_likely", "pipeline",
    })

    for d in closed_deals:
        is_won = stage_class(d.get("dealstage")) == "closed_won"
        fc_key = str(d.get("forecast_category") or d.get("segment") or "default").strip().lower() or "default"
        cat_raw[fc_key][1] += 1
        if is_won:
            cat_raw[fc_key][0] += 1

        seg_candidate = str(d.get("segment") or "default").strip().lower() or "default"
        if seg_candidate in post_outcome_labels:
            seg_candidate = "default"
        seg_raw[seg_candidate][1] += 1
        if is_won:
            seg_raw[seg_candidate][0] += 1

        hid = str(d.get("hubspot_id") or "")
        for st in history_signals.visited_stages_by_deal.get(hid, ()):
            stage_raw[st][1] += 1
            if is_won:
                stage_raw[st][0] += 1

        sb = slip_bucket(history_signals.slip_counts.get(hid, 0))
        slip_raw[sb][1] += 1
        if is_won:
            slip_raw[sb][0] += 1

    # Leave-one-out Brier score using historical stage_stats + slip_stats with EB shrinkage
    # (never leaking post-outcome forecast_category labels like closed/omitted/commit).
    alpha = max(0.0, float(stage_prior_strength))
    beta = max(0.0, float(slip_prior_strength))
    min_samp = max(1, int(min_stage_sample))
    brier_sum = 0.0
    for d in closed_deals:
        y = 1.0 if stage_class(d.get("dealstage")) == "closed_won" else 0.0
        p_overall_loo = (won_count - y) / max(1, total - 1) if total > 1 else overall_win_rate
        hid = str(d.get("hubspot_id") or "")
        visited = sorted(history_signals.visited_stages_by_deal.get(hid, ()))

        if visited:
            stage_probs: list[float] = []
            for st in visited:
                w_s, n_s = stage_raw[st]
                n_loo = n_s - 1
                if n_loo >= 1:
                    stage_probs.append(((w_s - y) + alpha * p_overall_loo) / (n_loo + alpha))
                else:
                    stage_probs.append(p_overall_loo)
            base_loo = sum(stage_probs) / len(stage_probs)
        else:
            seg_key = str(d.get("segment") or "default").strip().lower() or "default"
            if seg_key in post_outcome_labels:
                seg_key = "default"
            w_seg, n_seg = seg_raw[seg_key]
            n_seg_loo = n_seg - 1
            if n_seg_loo >= min_samp:
                base_loo = ((w_seg - y) + alpha * p_overall_loo) / (n_seg_loo + alpha)
            else:
                base_loo = p_overall_loo

        sb = slip_bucket(history_signals.slip_counts.get(hid, 0))
        slip_mult = 1.0
        if sb != "0":
            w_b, n_b = slip_raw[sb]
            n_b_loo = n_b - 1
            if n_b_loo >= 3 and p_overall_loo > 0:
                p_slip_loo = ((w_b - y) + beta * p_overall_loo) / (n_b_loo + beta)
                slip_mult = min(1.0, max(0.35, p_slip_loo / max(p_overall_loo, 0.05)))
            else:
                slip_mult = DEFAULT_SLIP_DECAY[sb]

        p_loo = max(0.02, min(0.95, base_loo * slip_mult))
        brier_sum += (p_loo - y) ** 2
    brier_score = round(brier_sum / max(1, total), 4)

    has_slip_buckets = (slip_raw.get("1", [0, 0])[1] + slip_raw.get("2+", [0, 0])[1]) >= 1
    if history_signals.has_stage_history or history_signals.has_slip_history or has_slip_buckets:
        tier = "full_stage_slip"
    else:
        tier = "stage_only"

    return EmpiricalStageSlipCalibrator(
        overall_win_rate=overall_win_rate,
        historical_closed_count=total,
        cat_stats={k: (v[0], v[1]) for k, v in cat_raw.items()},
        stage_stats={k: (v[0], v[1]) for k, v in stage_raw.items()},
        slip_stats={k: (v[0], v[1]) for k, v in slip_raw.items()},
        calibration_tier=tier,
        brier_score=brier_score,
        stage_prior_strength=max(0.0, float(stage_prior_strength)),
        slip_prior_strength=max(0.0, float(slip_prior_strength)),
        min_stage_sample=max(1, int(min_stage_sample)),
    )


def estimate_create_and_close(
    closed_deals: Sequence[Mapping[str, Any]],
    *,
    current_fq: str,
    as_of_date: date,
    fy_start_month: int,
    p25_won_cycle_days: float | None,
    include_create_and_close: bool,
    win_rate_mult: float,
    slip_discount_pct: float,
) -> tuple[float, str]:
    """Estimate remaining in-period create-and-close bookings from completed prior periods."""
    if not include_create_and_close:
        return 0.0, "Disabled by scenario/config (include_create_and_close=false)."

    unit = period_unit_for_label(current_fq)
    is_mo = unit == "month"
    p_noun = "Month" if is_mo else "Quarter"
    p_plural = "months" if is_mo else "quarters"
    p_short = "mo" if is_mo else "Q"

    q_start, q_end = period_bounds(current_fq, fy_start_month=fy_start_month)
    total_days = max(1, (q_end - q_start).days + 1)
    remaining_days = max(0, (q_end - as_of_date).days)

    if remaining_days == 0:
        return 0.0, f"{p_noun} end reached; no remaining create-and-close window."
    if p25_won_cycle_days is not None and p25_won_cycle_days > 0 and remaining_days < 0.5 * p25_won_cycle_days:
        return (
            0.0,
            f"Creation window closed ({remaining_days}d left < 50% of p25 won cycle {p25_won_cycle_days:.0f}d).",
        )

    cur_ord = period_ordinal(q_start, unit=unit, fy_start_month=fy_start_month)
    completed_periods: set[str] = set()
    cc_by_p: dict[str, float] = defaultdict(float)

    for d in closed_deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"))
        if cdate is None:
            continue
        if period_ordinal(cdate, unit=unit, fy_start_month=fy_start_month) >= cur_ord:
            continue
        p_lbl = period_label_for_unit(cdate, unit=unit, fy_start_month=fy_start_month)
        completed_periods.add(p_lbl)
        crdate = to_date(d.get("createdate"))
        if crdate is not None and period_label_for_unit(crdate, unit=unit, fy_start_month=fy_start_month) == p_lbl:
            cc_by_p[p_lbl] += to_float(d.get("amount")) or 0.0

    if not completed_periods:
        return 0.0, f"No completed prior {p_plural} available to calibrate create-and-close velocity."

    avg_p_cc = sum(cc_by_p.get(p, 0.0) for p in completed_periods) / len(completed_periods)
    remaining_frac = remaining_days / total_days
    scenario_factor = win_rate_mult * (1.0 - slip_discount_pct / 100.0)
    est = round(max(0.0, avg_p_cc * remaining_frac * scenario_factor), 2)
    note = (
        f"Avg {len(completed_periods)} prior {p_short} create-and-close × "
        f"{remaining_days}/{total_days}d remaining."
    )
    return est, note


def estimate_pacing_run_rate(
    closed_deals: Sequence[Mapping[str, Any]],
    *,
    closed_won_qtd: float,
    current_fq: str,
    as_of_date: date,
    fy_start_month: int,
) -> tuple[float | None, str]:
    """Project period-end bookings from PTD closed-won divided by empirical or linear completion share."""
    unit = period_unit_for_label(current_fq)
    is_mo = unit == "month"
    min_zero_days = 3 if is_mo else 7
    ptd_lbl = "MTD" if is_mo else "QTD"
    unit_lbl = "month" if is_mo else "quarter"

    q_start, q_end = period_bounds(current_fq, fy_start_month=fy_start_month)
    total_days = max(1, (q_end - q_start).days + 1)
    clamped_day = min(max(as_of_date, q_start), q_end)
    elapsed_days = max(1, (clamped_day - q_start).days + 1)

    if elapsed_days < min_zero_days and closed_won_qtd <= 0:
        return None, f"Cannot compute run-rate in the first {min_zero_days} days with zero {ptd_lbl} bookings."

    cur_ord = period_ordinal(q_start, unit=unit, fy_start_month=fy_start_month)
    q_totals: dict[str, float] = defaultdict(float)
    q_by_day: dict[str, float] = defaultdict(float)

    for d in closed_deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"))
        if cdate is None or period_ordinal(cdate, unit=unit, fy_start_month=fy_start_month) >= cur_ord:
            continue
        amt = to_float(d.get("amount")) or 0.0
        if amt <= 0:
            continue
        p_lbl = period_label_for_unit(cdate, unit=unit, fy_start_month=fy_start_month)
        pq_start, _ = period_bounds(p_lbl, fy_start_month=fy_start_month)
        day_idx = (cdate - pq_start).days + 1
        q_totals[p_lbl] += amt
        if day_idx <= elapsed_days:
            q_by_day[p_lbl] += amt

    valid_shares = [
        q_by_day[q] / q_totals[q]
        for q in q_totals
        if q_totals[q] > 0
    ]
    if len(valid_shares) >= 2:
        share = sum(valid_shares) / len(valid_shares)
        basis = f"Empirical {len(valid_shares)}-{unit_lbl} completion curve at day {elapsed_days}"
    else:
        share = elapsed_days / total_days
        basis = f"Linear calendar pace (day {elapsed_days}/{total_days})"

    if share <= 0.01:
        share = elapsed_days / total_days
        basis = f"Linear calendar pace fallback (day {elapsed_days}/{total_days})"

    est = round(max(closed_won_qtd, closed_won_qtd / share), 2)
    return est, f"{basis} ({share * 100.0:.1f}% expected elapsed)."


def classify_deal_risk(
    *,
    past_due: bool,
    slip_count: int,
    is_stalled: bool,
    days_in_stage: int | None,
    stage_won_median: float | None,
    expected_value: float,
    weighted_open_total: float,
    open_deal_count: int,
    concentration_threshold_pct: float,
    prob: float,
    period_unit: str = "quarter",
) -> tuple[str, str]:
    """Return deterministic priority-ordered (risk_flag, primary_risk_reason)."""
    if past_due:
        return "past_due", "Close date is in the past"
    if slip_count >= 2:
        p_plural = "months" if normalize_period_unit(period_unit) == "month" else "quarters"
        return "serial_slipper", f"Close date pushed across {p_plural} {slip_count} times"
    if is_stalled:
        med_txt = f"{stage_won_median:.0f}d" if stage_won_median is not None else "median"
        return "stage_stalled", f"In stage {days_in_stage}d (>2x won median {med_txt})"
    if (
        open_deal_count >= 3
        and weighted_open_total > 0
        and (expected_value / weighted_open_total) * 100.0 >= concentration_threshold_pct
    ):
        share = (expected_value / weighted_open_total) * 100.0
        return "concentration_risk", f"Represents {share:.0f}% of weighted open forecast"
    if prob < 0.20:
        return "low_prob", f"Calibrated win probability below 20% ({prob * 100.0:.1f}%)"
    return "on_track", "Healthy stage velocity and conversion profile"


def _build_distribution_bins(
    pmf: Sequence[tuple[float, float]],
    *,
    closed_won: float,
    shift: float,
    shape: str,
    target_bins: int = 26,
) -> list[dict[str, float]]:
    """Aggregate an exact or DP open-deal PMF into compact, monotonic visual density bins."""
    pts = [(float(a), float(p)) for a, p in pmf if p > 1e-9]
    if not pts:
        return []
    total_mass = sum(p for _, p in pts)
    if total_mass <= 0.0:
        return []
    pts = [(a, p / total_mass) for a, p in pts]
    pts.sort(key=lambda kv: kv[0])

    if shape == "binary" and len(pts) <= 12:
        rem = 1.0
        out: list[dict[str, float]] = []
        for a, p in pts:
            if p >= 0.002:
                tot = round(closed_won + shift + a, 2)
                out.append({
                    "lo": tot,
                    "hi": tot,
                    "mid": tot,
                    "prob_pct": round(p * 100.0, 1),
                    "cum_gte_pct": round(max(0.0, min(100.0, rem * 100.0)), 1),
                })
            rem -= p
        return out

    def _q(target: float) -> float:
        cum = 0.0
        for a, p in pts:
            cum += p
            if cum >= target - 1e-12:
                return a
        return pts[-1][0]

    v_lo = _q(0.005)
    v_hi = _q(0.995)
    if v_hi <= v_lo + 1e-6:
        tot = round(closed_won + shift + pts[0][0], 2)
        return [{"lo": tot, "hi": tot, "mid": tot, "prob_pct": 100.0, "cum_gte_pct": 100.0}]

    span = v_hi - v_lo
    pad = span * 0.03
    lo_bound = max(pts[0][0], v_lo - pad)
    hi_bound = min(pts[-1][0], v_hi + pad)
    if hi_bound <= lo_bound + 1e-6:
        lo_bound, hi_bound = v_lo, v_hi

    n_bins = max(12, min(28, int(target_bins)))
    width = (hi_bound - lo_bound) / n_bins
    masses = [0.0] * n_bins
    for a, p in pts:
        if a <= lo_bound:
            idx = 0
        elif a >= hi_bound:
            idx = n_bins - 1
        else:
            idx = min(n_bins - 1, int((a - lo_bound) / width))
        masses[idx] += p

    rem = 1.0
    bins: list[dict[str, float]] = []
    for i, m_i in enumerate(masses):
        b_lo = lo_bound + i * width
        b_hi = hi_bound if i == n_bins - 1 else lo_bound + (i + 1) * width
        b_mid = (b_lo + b_hi) / 2.0
        bins.append({
            "lo": round(closed_won + shift + b_lo, 2),
            "hi": round(closed_won + shift + b_hi, 2),
            "mid": round(closed_won + shift + b_mid, 2),
            "prob_pct": round(m_i * 100.0, 1),
            "cum_gte_pct": round(max(0.0, min(100.0, rem * 100.0)), 1),
        })
        rem -= m_i
    return bins


def _fmt_ml_short(val: float, sym: str = "$") -> str:
    n = float(val or 0.0)
    sg = "\u2212" if n < 0 else ""
    a = abs(n)
    if a >= 1e6:
        return f"{sg}{sym}{a / 1e6:.2f}M"
    if a >= 1e3:
        if a >= 1e4 or abs(a / 1e3 - round(a / 1e3)) < 0.05:
            return f"{sg}{sym}{a / 1e3:,.0f}K"
        return f"{sg}{sym}{a / 1e3:,.1f}K"
    return f"{sg}{sym}{round(a):,}"


def _fmt_ml_exact(val: float, sym: str = "$") -> str:
    n = round(float(val or 0.0), 2)
    sg = "\u2212" if n < 0 else ""
    a = abs(n)
    return f"{sg}{sym}{a:,.2f}" if abs(round(a) - a) >= 0.005 else f"{sg}{sym}{a:,.0f}"


def _fmt_ml_pct(val: float) -> str:
    return f"{round(float(val), 1):g}%"


def _build_visual_mode(
    *,
    bins: Sequence[Mapping[str, float]],
    won: float,
    open_expected: float,
    cc: float,
    p10: float,
    p90: float,
    open_pipeline: float,
    open_deal_count: int,
    won_deal_count: int | None,
    quota: float | None,
    hit_pct: float | None,
    is_spikes: bool,
    base: bool,
    sym: str,
) -> dict[str, Any]:
    """Build server-canonical formatted strings and 0..1 normalized geometry for ML Forecast visuals."""
    expected = round(won + open_expected + cc, 2)
    p10_v = round(p10 + cc, 2)
    p90_v = round(p90 + cc, 2)
    left = round(max(0.0, expected - won), 2)
    values = {
        "won": round(won, 2),
        "expected": expected,
        "open": round(open_expected, 2),
        "new": round(cc, 2),
        "left": left,
        "p10": p10_v,
        "p90": p90_v,
        "pipe": round(open_pipeline, 2),
    }
    short = {k: _fmt_ml_short(v, sym) for k, v in values.items()}
    display = {k: _fmt_ml_exact(v, sym) for k, v in values.items()}

    q_val = float(quota) if quota is not None and quota > 0 else None
    right = max(p90_v, expected, q_val or 0.0, won, 1.0) * 1.018
    positions = {
        k: round(max(0.0, min(1.0, v / right)), 8)
        for k, v in (
            ("won", won),
            ("mean", expected),
            ("p10", p10_v),
            ("p90", p90_v),
            ("quota", q_val or 0.0),
        )
    }
    gap_delta = round(q_val - expected, 2) if q_val is not None else None
    gauge = {
        "positions": positions,
        "quota": _fmt_ml_short(q_val, sym) if q_val is not None else None,
        "quota_long": _fmt_ml_exact(q_val, sym) if q_val is not None else None,
        "gap": _fmt_ml_exact(abs(gap_delta), sym) if gap_delta is not None else None,
        "gap_above": bool(gap_delta is not None and gap_delta > 0),
        "hit": _fmt_ml_pct(hit_pct) if hit_pct is not None else None,
    }

    slices: list[dict[str, Any]] = []
    chart: dict[str, Any] = {
        "p10": 0.0,
        "mean": 0.5,
        "p90": 1.0,
        "quota": None,
        "quota_below": False,
        "quota_above": False,
    }
    if bins:
        if is_spikes:
            mids = [float(b["mid"]) for b in bins]
            span = max(mids[-1] - mids[0], 1.0)
            pad = span * 0.12857143
            lo_ax, hi_ax = mids[0] - pad, mids[-1] + pad
        else:
            lo_ax, hi_ax = float(bins[0]["lo"]), float(bins[-1]["hi"])
            if hi_ax <= lo_ax + 1e-6:
                lo_ax, hi_ax = lo_ax - 1.0, hi_ax + 1.0

        def _at(x: float) -> float:
            return round((x - lo_ax) / (hi_ax - lo_ax), 8)

        def _at_clamped(x: float) -> float:
            return round(max(0.0, min(1.0, (x - lo_ax) / (hi_ax - lo_ax))), 8)

        peak = max((float(b["prob_pct"]) for b in bins), default=1.0) or 1.0
        q_norm = _at(q_val) if q_val is not None else None
        chart = {
            "p10": _at_clamped(p10_v),
            "mean": _at_clamped(expected),
            "p90": _at_clamped(p90_v),
            "quota": q_norm if (q_norm is not None and 0.0 <= q_norm <= 1.0) else None,
            "quota_below": bool(q_norm is not None and q_norm < 0.0),
            "quota_above": bool(q_norm is not None and q_norm > 1.0),
        }

        spike_labels = [""] * len(bins)
        if is_spikes:
            if open_deal_count == 2 and len(bins) == 4:
                spike_labels = ["Neither", "Small only", "Large only", "Both"]
            elif open_deal_count == 2 and len(bins) == 3:
                spike_labels = ["Neither", "One deal", "Both"]
            elif open_deal_count == 1 and len(bins) == 2:
                spike_labels = ["Missed", "Closed"]

        for i, b in enumerate(bins):
            x_val = float(b["mid"])
            if is_spikes:
                lbl = _fmt_ml_exact(x_val, sym)
                desc = spike_labels[i]
                s_lo = (x_val + float(bins[i - 1]["mid"])) / 2.0 if i > 0 else lo_ax
                s_hi = (x_val + float(bins[i + 1]["mid"])) / 2.0 if i < len(bins) - 1 else hi_ax
            else:
                s_lo = float(b["lo"])
                s_hi = float(b["hi"])
                if i == 0:
                    lbl = f"Below {_fmt_ml_exact(s_hi, sym)}"
                elif i == len(bins) - 1:
                    lbl = f"From {_fmt_ml_exact(s_lo, sym)}"
                else:
                    lbl = f"{_fmt_ml_exact(s_lo, sym)} – {_fmt_ml_exact(s_hi, sym)}"
                desc = ""
            threshold = _fmt_ml_exact(x_val if is_spikes else s_lo, sym) if (is_spikes or i > 0) else "all outcomes"
            slices.append({
                "x": _at_clamped(x_val),
                "a": _at_clamped(s_lo),
                "b": _at_clamped(s_hi),
                "h": round(max(0.0, min(1.0, float(b["prob_pct"]) / peak)), 8),
                "label": lbl,
                "threshold": threshold,
                "compact": _fmt_ml_short(x_val, sym),
                "chance": _fmt_ml_pct(b["prob_pct"]),
                "odds": _fmt_ml_pct(b["cum_gte_pct"]),
                "outcome": desc,
            })

    kind = "spikes" if is_spikes else ("continuous" if len(slices) >= 2 else "none")
    out: dict[str, Any] = {
        "kind": kind,
        "scenario": "Forecast" if base else "Open deals only",
        "short": short,
        "display": display,
        "deals": f"{open_deal_count} {'deal' if open_deal_count == 1 else 'deals'}",
        "wins": (
            f"{won_deal_count} {'deal' if won_deal_count == 1 else 'deals'}"
            if won_deal_count is not None
            else ""
        ),
        "gauge": gauge,
        "chart": chart,
        "slices": slices,
    }
    if is_spikes:
        words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
        kw = words.get(len(slices), str(len(slices))).capitalize()
        nw = words.get(open_deal_count, str(open_deal_count))
        lands_on_mean = any(abs(float(b["mid"]) - expected) <= max(1.0, expected * 0.005) for b in bins)
        out["spikes_copy"] = {
            "lead_em": f"{kw} possible finishes",
            "lead_rest": f"from {nw} open {'deal' if open_deal_count == 1 else 'deals'}.",
            "detail": (
                f"{short['expected']} is the average. "
                + ("One combination lands near it." if lands_on_mean else "No combination lands there.")
            ),
        }
    return out


def compute_discrete_landing_distribution(
    closed_won: float,
    deal_terms: Sequence[tuple[float, float]],
    *,
    exact_limit: int = 12,
    dp_buckets: int = 400,
    cc_est: float = 0.0,
    quota: float | None = None,
    include_bins: bool = True,
    won_deal_count: int | None = None,
    currency_symbol: str = "$",
) -> dict[str, Any]:
    """Deterministic exact discrete deal-outcome landing distribution (level-aware lumpy ranges).

    Computes the exact Poisson-Binomial sum of independent deal outcomes S = sum(A_i * Bernoulli(p_i)):
      - N == 0: degenerate point mass at closed_won.
      - 1 <= N <= exact_limit (default 12): exact 2^N subset enumeration (<= 4,096 states, <0.5ms).
      - N > exact_limit: deterministic mean-preserving quantized DP convolution over `dp_buckets` bins.

    Returns additive `expected` (closed_won + sum(A_i * p_i)) alongside true discrete quantiles
    (`p10`, `median`, `p90`), `top_deal_share_pct`, `open_deal_count`, `range_shape`
    ('none' | 'binary' | 'lumpy' | 'diversified'), canonical probability density `bins`, and
    optional `prob_hit_quota_pct`.
    """
    cw = max(0.0, float(closed_won or 0.0))
    cc = max(0.0, float(cc_est or 0.0))
    q_val = float(quota) if quota is not None and float(quota) > 0 else None
    terms: list[tuple[float, float]] = []
    for raw_amt, raw_p in deal_terms:
        amt = float(raw_amt or 0.0)
        if amt <= 0.0 or not math.isfinite(amt):
            continue
        p = max(0.0, min(1.0, float(raw_p if raw_p is not None else 0.0)))
        terms.append((amt, p))

    n = len(terms)
    open_total = sum(a for a, _ in terms)
    weighted_open = sum(a * p for a, p in terms)
    expected = round(cw + weighted_open, 2)

    if n == 0 or open_total <= 0.0:
        cw_r = round(cw, 2)
        base_r = round(cw + cc, 2)
        hit_base = (100.0 if base_r >= q_val else 0.0) if q_val is not None else None
        hit_open = (100.0 if cw_r >= q_val else 0.0) if q_val is not None else None
        b_zero = [{"lo": base_r, "hi": base_r, "mid": base_r, "prob_pct": 100.0, "cum_gte_pct": 100.0}]
        o_zero = [{"lo": cw_r, "hi": cw_r, "mid": cw_r, "prob_pct": 100.0, "cum_gte_pct": 100.0}] if cc > 0 else []
        vis_zero: dict[str, Any] | None = None
        if include_bins:
            vis_zero = {
                "baseline": _build_visual_mode(
                    bins=b_zero,
                    won=cw_r,
                    open_expected=0.0,
                    cc=cc,
                    p10=cw_r,
                    p90=cw_r,
                    open_pipeline=0.0,
                    open_deal_count=0,
                    won_deal_count=won_deal_count,
                    quota=q_val,
                    hit_pct=hit_base,
                    is_spikes=False,
                    base=True,
                    sym=currency_symbol,
                ),
            }
            if cc > 0:
                vis_zero["open"] = _build_visual_mode(
                    bins=o_zero,
                    won=cw_r,
                    open_expected=0.0,
                    cc=0.0,
                    p10=cw_r,
                    p90=cw_r,
                    open_pipeline=0.0,
                    open_deal_count=0,
                    won_deal_count=won_deal_count,
                    quota=q_val,
                    hit_pct=hit_open,
                    is_spikes=False,
                    base=False,
                    sym=currency_symbol,
                )
        return {
            "p10": cw_r,
            "median": cw_r,
            "expected": cw_r,
            "p90": cw_r,
            "open_deal_count": 0,
            "open_pipeline": 0.0,
            "top_deal_amount": 0.0,
            "top_deal_share_pct": 0.0,
            "range_width_pct": 0.0,
            "range_shape": "none",
            "bins": b_zero,
            "open_bins": o_zero,
            "prob_hit_quota_pct": hit_base,
            "open_prob_hit_quota_pct": hit_open,
            **({"visual": vis_zero} if vis_zero is not None else {}),
        }

    top_deal = max(a for a, _ in terms)
    top_share_pct = round((top_deal / open_total) * 100.0, 1)

    if n <= exact_limit:
        dist: dict[float, float] = {0.0: 1.0}
        for amt, p in terms:
            q = 1.0 - p
            nxt: dict[float, float] = defaultdict(float)
            for s, pr in dist.items():
                if pr <= 0.0:
                    continue
                if q > 0.0:
                    nxt[s] += pr * q
                if p > 0.0:
                    nxt[round(s + amt, 2)] += pr * p
            dist = nxt
        outcomes = sorted(dist.items(), key=lambda kv: kv[0])
        pmf_points = outcomes

        def _exact_quantile(q_target: float) -> float:
            cum = 0.0
            for val, pr in outcomes:
                cum += pr
                if cum >= q_target - 1e-12:
                    return val
            return outcomes[-1][0]

        raw_p10 = round(cw + _exact_quantile(0.10), 2)
        raw_med = round(cw + _exact_quantile(0.50), 2)
        raw_p90 = round(cw + _exact_quantile(0.90), 2)
    else:
        b = max(50, int(dp_buckets))
        step = open_total / b
        dp = [0.0] * (b + 1)
        dp[0] = 1.0
        cur_max = 0
        for amt, p in terms:
            q = 1.0 - p
            u = amt / step
            lo = int(math.floor(u))
            frac = u - lo
            hi = lo + 1
            nxt_max = b if cur_max + hi >= b else cur_max + hi
            nxt_dp = [0.0] * (b + 1)
            p_lo = p * (1.0 - frac)
            p_hi = p * frac
            for k in range(cur_max + 1):
                mass = dp[k]
                if mass <= 1e-15:
                    continue
                if q > 0.0:
                    nxt_dp[k] += mass * q
                if p > 0.0:
                    idx_lo = b if k + lo >= b else k + lo
                    idx_hi = b if k + hi >= b else k + hi
                    nxt_dp[idx_lo] += mass * p_lo
                    nxt_dp[idx_hi] += mass * p_hi
            dp = nxt_dp
            cur_max = nxt_max
        pmf_points = [(k * step, pr) for k, pr in enumerate(dp) if pr > 1e-9]

        def _dp_quantile(q_target: float) -> float:
            cum = 0.0
            for k, pr in enumerate(dp):
                prev = cum
                cum += pr
                if cum >= q_target - 1e-12:
                    if pr > 1e-12 and k > 0:
                        within = max(0.0, min(1.0, (q_target - prev) / pr))
                        return ((k - 1) + within) * step
                    return k * step
            return open_total

        raw_p10 = round(cw + _dp_quantile(0.10), 2)
        raw_med = round(cw + _dp_quantile(0.50), 2)
        raw_p90 = round(cw + _dp_quantile(0.90), 2)

    # Guarantee p10 <= expected <= p90 even on extreme tail lotteries while keeping median exact
    p10 = round(max(cw, min(raw_p10, expected)), 2)
    p90 = round(min(cw + open_total, max(raw_p90, expected)), 2)
    median = round(max(cw, min(cw + open_total, raw_med)), 2)

    if n <= 2 or top_share_pct >= 60.0:
        shape = "binary"
    elif n <= 6 or top_share_pct >= 30.0:
        shape = "lumpy"
    else:
        shape = "diversified"

    denom = max(expected, open_total, 1.0)
    width_pct = round(((p90 - p10) / denom) * 100.0, 1)

    baseline_bins = (
        _build_distribution_bins(pmf_points, closed_won=cw, shift=cc, shape=shape) if include_bins else []
    )
    open_bins = (
        _build_distribution_bins(pmf_points, closed_won=cw, shift=0.0, shape=shape)
        if include_bins and cc > 0
        else []
    )

    def _hit_pct(shift_amt: float) -> float | None:
        if q_val is None:
            return None
        mass = sum(pr for a, pr in pmf_points if cw + shift_amt + a >= q_val - 1e-6)
        return round(max(0.0, min(100.0, mass * 100.0)), 1)

    hit_base = _hit_pct(cc)
    hit_open = _hit_pct(0.0)
    visual: dict[str, Any] | None = None
    if include_bins:
        open_exp = round(max(0.0, expected - cw), 2)
        is_spikes = (
            shape == "binary"
            and n <= exact_limit
            and 2 <= len(baseline_bins) <= 8
            and all(abs(b["hi"] - b["lo"]) < 1e-6 for b in baseline_bins)
        )
        visual = {
            "baseline": _build_visual_mode(
                bins=baseline_bins,
                won=cw,
                open_expected=open_exp,
                cc=cc,
                p10=p10,
                p90=p90,
                open_pipeline=open_total,
                open_deal_count=n,
                won_deal_count=won_deal_count,
                quota=q_val,
                hit_pct=hit_base,
                is_spikes=is_spikes,
                base=True,
                sym=currency_symbol,
            ),
        }
        if cc > 0 and open_bins:
            visual["open"] = _build_visual_mode(
                bins=open_bins,
                won=cw,
                open_expected=open_exp,
                cc=0.0,
                p10=p10,
                p90=p90,
                open_pipeline=open_total,
                open_deal_count=n,
                won_deal_count=won_deal_count,
                quota=q_val,
                hit_pct=hit_open,
                is_spikes=is_spikes,
                base=False,
                sym=currency_symbol,
            )

    return {
        "p10": p10,
        "median": median,
        "expected": expected,
        "p90": p90,
        "open_deal_count": n,
        "open_pipeline": round(open_total, 2),
        "top_deal_amount": round(top_deal, 2),
        "top_deal_share_pct": top_share_pct,
        "range_width_pct": width_pct,
        "range_shape": shape,
        "bins": baseline_bins,
        "open_bins": open_bins,
        "prob_hit_quota_pct": hit_base,
        "open_prob_hit_quota_pct": hit_open,
        **({"visual": visual} if visual is not None else {}),
    }
