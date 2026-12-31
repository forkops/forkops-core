"""Internal deterministic deal-risk & inspection signal detectors for sales_forecast@v1."""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.engine_helpers import (
    stage_class,
    to_date,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    normalize_period_unit,
    period_bounds,
    period_unit_for_label,
    resolve_period_spec,
    shift_period,
)

from .models import DealHistorySignals

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TWO_DP = Decimal("0.01")

SEVERITY_RANK: dict[str, int] = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
}

CATEGORY_LABELS: dict[str, str] = {
    "close_now": "Close Now",
    "de_risk": "De-Risk",
    "pipe_gen": "Pipe Gen",
    "coach": "Coach",
    "accelerate": "Accelerate",
}

RISK_CATEGORIES: frozenset[str] = frozenset({"close_now", "de_risk"})
UPSIDE_CATEGORIES: frozenset[str] = frozenset({"pipe_gen", "coach", "accelerate"})

ALL_BUILTIN_DETECTORS: tuple[str, ...] = (
    "stalled_commit_rescue",
    "serial_slipper_intervention",
    "commit_vs_model_audit",
    "next_quarter_pipegen_sprint",
    "rep_funnel_coaching",
    "winning_segment_double_down",
)

LATE_STAGE_KEYWORDS: tuple[str, ...] = (
    "commit",
    "contract",
    "negotiation",
    "proposal",
    "legal",
    "procurement",
    "closing",
    "verbal",
    "decision",
)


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


def _r2(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = _dec(val) if not isinstance(val, Decimal) else val
    if not d.is_finite():
        return None
    return float(d.quantize(TWO_DP, rounding=ROUND_HALF_UP))


def _slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return cleaned[:48] or "unassigned"


def _fmt_money(amount: Decimal | float, sym: str = "$") -> str:
    d = _dec(amount)
    abs_val = abs(d)
    sign = "-" if d < ZERO else ""
    if abs_val >= Decimal("1000000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000000')):.2f}M"
    if abs_val >= Decimal("1000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000')):.1f}K"
    return f"{sign}{sym}{float(abs_val):,.0f}"


def next_fiscal_quarter_label(fiscal_period: str, *, fy_start_month: int = DEFAULT_FY_START_MONTH) -> str:
    return shift_period(fiscal_period, 1, fy_start_month=fy_start_month)


def _is_late_stage_or_commit(deal: Mapping[str, Any], late_stage_names: frozenset[str]) -> bool:
    fc = str(deal.get("forecast_category") or "").strip().lower().replace(" ", "_")
    if fc in {"commit", "most_likely", "best_case", "bestcase"}:
        if fc == "commit":
            return True
    st = str(deal.get("dealstage") or "").strip().lower()
    if st in late_stage_names:
        return True
    return any(kw in st for kw in LATE_STAGE_KEYWORDS)


def _owner_info(deal: Mapping[str, Any], owner_labels: Mapping[str, str]) -> tuple[str, str]:
    em = str(deal.get("owner_email") or "").strip().lower()
    name = (
        str(deal.get("owner_name") or "").strip()
        or owner_labels.get(em, "")
        or (em if em else "Unassigned")
    )
    return em or "unassigned", name


def _deal_row(
    *,
    play_id: str,
    play_type: str,
    category: str,
    deal: Mapping[str, Any],
    owner_labels: Mapping[str, str],
    signal_detail: str,
) -> dict[str, Any]:
    em, name = _owner_info(deal, owner_labels)
    cd = to_date(deal.get("closedate"))
    return {
        "play_id": play_id,
        "play_type": play_type,
        "category": category,
        "hubspot_id": str(deal.get("hubspot_id") or ""),
        "dealname": str(deal.get("dealname") or deal.get("hubspot_id") or "Unnamed Deal"),
        "owner_name": name,
        "owner_email": em if em != "unassigned" else "",
        "dealstage": str(deal.get("dealstage") or "Open"),
        "amount": _r2(_dec(deal.get("amount"))) or 0.0,
        "close_date": cd.isoformat() if cd else None,
        "signal_detail": signal_detail,
    }


# ---------------------------------------------------------------------------
# Detector 1: stalled_commit_rescue (category: "close_now", deal_backed)
# ---------------------------------------------------------------------------

def detect_stalled_commit_rescue(
    *,
    open_in_q_deals: Sequence[Mapping[str, Any]],
    signals: DealHistorySignals,
    owner_labels: Mapping[str, str],
    late_stage_names: frozenset[str],
    as_of_date: date,
    min_play_deal_amount: Decimal,
    stagnation_multiplier: float,
    stagnation_days: int,
    sym: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_owner: dict[str, list[tuple[Mapping[str, Any], str, int]]] = defaultdict(list)

    for deal in open_in_q_deals:
        amt = _dec(deal.get("amount"))
        if amt < min_play_deal_amount:
            continue
        if not _is_late_stage_or_commit(deal, late_stage_names):
            continue
        hid = str(deal.get("hubspot_id") or "")
        st_key = str(deal.get("dealstage") or "").strip().lower()
        dwell = signals.days_in_stage.get(hid)
        basis = "in stage"
        if dwell is None:
            created = to_date(deal.get("createdate"))
            if created is not None:
                dwell = max(0, (as_of_date - created).days)
                basis = "open age (no stage history)"
        if dwell is None:
            continue
        won_med = signals.stage_won_dwell_medians.get(st_key)
        stalled_vs_med = won_med is not None and won_med > 0 and float(dwell) > stagnation_multiplier * won_med
        stalled_abs = dwell >= stagnation_days
        if not (stalled_vs_med or stalled_abs):
            continue
        if stalled_vs_med and won_med is not None:
            detail = f"{dwell}d {basis} ({float(dwell) / won_med:.1f}x won median of {won_med:.0f}d)"
        else:
            detail = f"{dwell}d {basis} (>= {stagnation_days}d threshold)"
        em, _ = _owner_info(deal, owner_labels)
        by_owner[em].append((deal, detail, dwell))

    plays: list[dict[str, Any]] = []
    play_deals: list[dict[str, Any]] = []
    for em in sorted(by_owner.keys()):
        items = sorted(by_owner[em], key=lambda x: (-_dec(x[0].get("amount")), -x[2], str(x[0].get("hubspot_id") or "")))
        owner_name = _owner_info(items[0][0], owner_labels)[1]
        pid = f"stalled_commit_rescue:{_slug(em)}"
        total_amt = sum((_dec(d.get("amount")) for d, _, _ in items), ZERO)
        max_dwell = max(dw for _, _, dw in items)
        top_deal, top_detail, _ = items[0]
        top_name = str(top_deal.get("dealname") or top_deal.get("hubspot_id") or "top deal")

        if total_amt >= Decimal("150000") or max_dwell >= max(42, stagnation_days * 2):
            severity = "critical"
        elif total_amt >= Decimal("50000") or len(items) >= 2:
            severity = "high"
        else:
            severity = "medium"

        plays.append({
            "play_id": pid,
            "play_type": "stalled_commit_rescue",
            "category": "close_now",
            "severity": severity,
            "backing_type": "deal_backed",
            "dollar_impact": _r2(total_amt) or 0.0,
            "deal_count": len(items),
            "owner_scope": em,
            "owner_name": owner_name,
            "headline": f"Rescue {len(items)} stalled late-stage deal{'s' if len(items) != 1 else ''} ({_fmt_money(total_amt, sym)}) for {owner_name}",
            "recommended_action": (
                f"Run an executive close-plan review on {top_name} ({top_detail}) and confirm buyer-verified mutual close milestones within 48 hours."
            ),
            "inspection_question": (
                f"What specific buyer blocker has held {top_name} for {max_dwell}d, and which executive sponsor can unblock sign-off this week?"
            ),
            "evidence_summary": f"{len(items)} late-stage/commit deals totaling {_fmt_money(total_amt, sym)}; longest stall {max_dwell}d ({top_detail}).",
        })
        for d, detail, _ in items:
            play_deals.append(_deal_row(
                play_id=pid,
                play_type="stalled_commit_rescue",
                category="close_now",
                deal=d,
                owner_labels=owner_labels,
                signal_detail=detail,
            ))

    return plays, play_deals


# ---------------------------------------------------------------------------
# Detector 2: serial_slipper_intervention (category: "de_risk", deal_backed)
# ---------------------------------------------------------------------------

def detect_serial_slipper_intervention(
    *,
    open_in_q_deals: Sequence[Mapping[str, Any]],
    signals: DealHistorySignals,
    owner_labels: Mapping[str, str],
    as_of_date: date,
    min_play_deal_amount: Decimal,
    min_push_count: int,
    sym: str,
    period_unit: str = "quarter",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    is_mo = normalize_period_unit(period_unit) == "month"
    p_noun = "month" if is_mo else "quarter"
    p_plural = "months" if is_mo else "quarters"
    by_owner: dict[str, list[tuple[Mapping[str, Any], str, int, bool]]] = defaultdict(list)

    for deal in open_in_q_deals:
        amt = _dec(deal.get("amount"))
        if amt < min_play_deal_amount:
            continue
        hid = str(deal.get("hubspot_id") or "")
        pushes = int(signals.slip_counts.get(hid, 0))
        cd = to_date(deal.get("closedate"))
        past_due = cd is not None and cd < as_of_date
        if pushes < min_push_count and not past_due:
            continue
        parts: list[str] = []
        if past_due and cd is not None:
            parts.append(f"past due {(as_of_date - cd).days}d")
        if pushes >= min_push_count:
            parts.append(f"pushed {pushes}x across {p_plural}")
        detail = "; ".join(parts)
        em, _ = _owner_info(deal, owner_labels)
        by_owner[em].append((deal, detail, pushes, past_due))

    plays: list[dict[str, Any]] = []
    play_deals: list[dict[str, Any]] = []
    for em in sorted(by_owner.keys()):
        items = sorted(
            by_owner[em],
            key=lambda x: (-_dec(x[0].get("amount")), -int(x[3]), -x[2], str(x[0].get("hubspot_id") or "")),
        )
        owner_name = _owner_info(items[0][0], owner_labels)[1]
        pid = f"serial_slipper_intervention:{_slug(em)}"
        total_amt = sum((_dec(d.get("amount")) for d, _, _, _ in items), ZERO)
        any_both = any(pd and p >= min_push_count for _, _, p, pd in items)
        any_past_due = any(pd for _, _, _, pd in items)
        max_push = max(p for _, _, p, _ in items)
        top_deal, top_detail, _, _ = items[0]
        top_name = str(top_deal.get("dealname") or top_deal.get("hubspot_id") or "top deal")

        if any_both or total_amt >= Decimal("150000"):
            severity = "critical"
        elif any_past_due or total_amt >= Decimal("50000") or max_push >= min_push_count + 1:
            severity = "high"
        else:
            severity = "medium"

        plays.append({
            "play_id": pid,
            "play_type": "serial_slipper_intervention",
            "category": "de_risk",
            "severity": severity,
            "backing_type": "deal_backed",
            "dollar_impact": _r2(total_amt) or 0.0,
            "deal_count": len(items),
            "owner_scope": em,
            "owner_name": owner_name,
            "headline": f"Audit {len(items)} slipping / past-due deal{'s' if len(items) != 1 else ''} ({_fmt_money(total_amt, sym)}) for {owner_name}",
            "recommended_action": (
                f"Require a verified buyer compelling event on {top_name} ({top_detail}) or re-bucket out of Commit into Best Case / next {p_noun}."
            ),
            "inspection_question": (
                f"Why will {top_name} close this {p_noun} instead of slipping again ({top_detail})?"
            ),
            "evidence_summary": (
                f"{len(items)} deals totaling {_fmt_money(total_amt, sym)} flagged "
                f"({sum(1 for _, _, _, pd in items if pd)} past due, max {max_push} {p_noun} pushes)."
            ),
        })
        for d, detail, _, _ in items:
            play_deals.append(_deal_row(
                play_id=pid,
                play_type="serial_slipper_intervention",
                category="de_risk",
                deal=d,
                owner_labels=owner_labels,
                signal_detail=detail,
            ))

    return plays, play_deals


# ---------------------------------------------------------------------------
# Detector 3: commit_vs_model_audit (category: "de_risk")
#   Trigger A: Human Call exceeds ml_forecast P50 by > model_gap_pct (gap_backed)
#   Trigger B: Single open deal > concentration_pct of remaining quota gap (deal_backed)
# ---------------------------------------------------------------------------

def detect_commit_vs_model_audit(
    *,
    human_vs_model_rows: Sequence[Mapping[str, Any]],
    hierarchy_owner_by_node: Mapping[str, str],
    open_in_q_deals: Sequence[Mapping[str, Any]],
    closed_won_qtd_by_owner: Mapping[str, Decimal],
    quotas_by_owner: Mapping[str, Decimal],
    team_quota: Decimal,
    team_closed_won_qtd: Decimal,
    owner_labels: Mapping[str, str],
    model_gap_pct: float,
    concentration_pct: float,
    min_play_deal_amount: Decimal,
    sym: str,
    period_unit: str = "quarter",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    p_noun = "month" if normalize_period_unit(period_unit) == "month" else "quarter"
    plays: list[dict[str, Any]] = []
    play_deals: list[dict[str, Any]] = []

    # Trigger A: Human Call > Model P50 gap (when human_forecast has submitted or configured nodes)
    for row in human_vs_model_rows:
        var_dollars = _dec(row.get("variance_dollars"))
        var_pct = float(row.get("variance_pct") or 0.0)
        if var_dollars < min_play_deal_amount or var_pct <= model_gap_pct:
            continue
        nk = str(row.get("node_key") or "team")
        dname = str(row.get("display_name") or nk)
        owner_em = hierarchy_owner_by_node.get(nk) or (nk if "@" in nk else "team")
        h_call = _dec(row.get("human_call"))
        m_p50 = _dec(row.get("model_p50"))

        severity = "critical" if (var_pct >= model_gap_pct * 2 or var_dollars >= Decimal("200000")) else "high"
        pid = f"commit_vs_model_audit:gap:{_slug(nk)}"
        plays.append({
            "play_id": pid,
            "play_type": "commit_vs_model_audit",
            "category": "de_risk",
            "severity": severity,
            "backing_type": "gap_backed",
            "dollar_impact": _r2(var_dollars) or 0.0,
            "deal_count": 0,
            "owner_scope": owner_em,
            "owner_name": dname,
            "headline": f"Bridge {_fmt_money(var_dollars, sym)} (+{var_pct:.1f}%) Human-vs-Model optimism gap for {dname}",
            "recommended_action": (
                f"Pressure-test the {_fmt_money(var_dollars, sym)} spread between {dname}'s Human Call "
                f"({_fmt_money(h_call, sym)}) and empirical Model P50 ({_fmt_money(m_p50, sym)}); identify which specific deals carry the gap."
            ),
            "inspection_question": (
                f"Your call ({_fmt_money(h_call, sym)}) sits {_fmt_money(var_dollars, sym)} above empirical P50 ({_fmt_money(m_p50, sym)}) — "
                "which two deals are you counting on that historical conversion rates discount?"
            ),
            "evidence_summary": (
                f"Human Call {_fmt_money(h_call, sym)} vs Model P50 {_fmt_money(m_p50, sym)} "
                f"(+{_fmt_money(var_dollars, sym)} / +{var_pct:.1f}%, threshold >{model_gap_pct:.0f}%)."
            ),
        })

    # Trigger B: Single-deal concentration risk (> concentration_pct of remaining quota gap) — works standalone!
    open_by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for d in open_in_q_deals:
        em, _ = _owner_info(d, owner_labels)
        open_by_owner[em].append(d)

    conc_found_by_rep = False
    for em in sorted(open_by_owner.keys()):
        q_amt = quotas_by_owner.get(em, ZERO)
        if q_amt <= ZERO:
            continue
        rem_gap = q_amt - closed_won_qtd_by_owner.get(em, ZERO)
        if rem_gap <= ZERO:
            continue
        flagged: list[tuple[Mapping[str, Any], float]] = []
        for d in open_by_owner[em]:
            amt = _dec(d.get("amount"))
            if amt < min_play_deal_amount:
                continue
            share = float((amt / rem_gap) * HUNDRED)
            if share > concentration_pct:
                flagged.append((d, share))
        if not flagged:
            continue
        conc_found_by_rep = True
        flagged.sort(key=lambda x: (-_dec(x[0].get("amount")), str(x[0].get("hubspot_id") or "")))
        owner_name = _owner_info(flagged[0][0], owner_labels)[1]
        pid = f"commit_vs_model_audit:conc:{_slug(em)}"
        total_amt = sum((_dec(d.get("amount")) for d, _ in flagged), ZERO)
        top_deal, top_share = flagged[0]
        top_name = str(top_deal.get("dealname") or top_deal.get("hubspot_id") or "top deal")
        severity = "critical" if top_share >= 60.0 or total_amt >= Decimal("150000") else "high"
        plays.append({
            "play_id": pid,
            "play_type": "commit_vs_model_audit",
            "category": "de_risk",
            "severity": severity,
            "backing_type": "deal_backed",
            "dollar_impact": _r2(total_amt) or 0.0,
            "deal_count": len(flagged),
            "owner_scope": em,
            "owner_name": owner_name,
            "headline": f"De-risk {top_share:.0f}% single-deal quota concentration ({_fmt_money(total_amt, sym)}) for {owner_name}",
            "recommended_action": (
                f"Assign an executive sponsor and multi-thread {top_name} ({top_share:.0f}% of {owner_name}'s remaining {_fmt_money(rem_gap, sym)} gap) "
                "while pulling backup mid-funnel deals forward."
            ),
            "inspection_question": (
                f"If {top_name} slips out of the {p_noun} ({top_share:.0f}% of your remaining gap), what is your backup path to plan?"
            ),
            "evidence_summary": (
                f"{len(flagged)} deal{'s' if len(flagged) != 1 else ''} exceeding {concentration_pct:.0f}% of remaining quota gap "
                f"({_fmt_money(rem_gap, sym)}); largest is {top_name} at {top_share:.1f}%."
            ),
        })
        for d, share in flagged:
            play_deals.append(_deal_row(
                play_id=pid,
                play_type="commit_vs_model_audit",
                category="de_risk",
                deal=d,
                owner_labels=owner_labels,
                signal_detail=f"{share:.1f}% of remaining quota gap ({_fmt_money(rem_gap, sym)})",
            ))

    # Team-level concentration fallback when per-rep quotas are not configured
    if not conc_found_by_rep and team_quota > ZERO:
        team_gap = team_quota - team_closed_won_qtd
        if team_gap > ZERO:
            team_flagged: list[tuple[Mapping[str, Any], float]] = []
            for d in open_in_q_deals:
                amt = _dec(d.get("amount"))
                if amt < min_play_deal_amount:
                    continue
                share = float((amt / team_gap) * HUNDRED)
                if share > concentration_pct:
                    team_flagged.append((d, share))
            if team_flagged:
                team_flagged.sort(key=lambda x: (-_dec(x[0].get("amount")), str(x[0].get("hubspot_id") or "")))
                pid = "commit_vs_model_audit:conc:team"
                total_amt = sum((_dec(d.get("amount")) for d, _ in team_flagged), ZERO)
                top_deal, top_share = team_flagged[0]
                top_name = str(top_deal.get("dealname") or top_deal.get("hubspot_id") or "top deal")
                plays.append({
                    "play_id": pid,
                    "play_type": "commit_vs_model_audit",
                    "category": "de_risk",
                    "severity": "critical" if top_share >= 50.0 else "high",
                    "backing_type": "deal_backed",
                    "dollar_impact": _r2(total_amt) or 0.0,
                    "deal_count": len(team_flagged),
                    "owner_scope": "team",
                    "owner_name": "Team",
                    "headline": f"De-risk {top_share:.0f}% team quota concentration on {top_name} ({_fmt_money(total_amt, sym)})",
                    "recommended_action": f"Assign executive deal sponsorship on {top_name} and verify parallel upside path.",
                    "inspection_question": f"What happens to our {p_noun} landing if {top_name} ({top_share:.0f}% of remaining team gap) pushes?",
                    "evidence_summary": f"{len(team_flagged)} open deals individually >{concentration_pct:.0f}% of remaining team quota gap ({_fmt_money(team_gap, sym)}).",
                })
                for d, share in team_flagged:
                    play_deals.append(_deal_row(
                        play_id=pid,
                        play_type="commit_vs_model_audit",
                        category="de_risk",
                        deal=d,
                        owner_labels=owner_labels,
                        signal_detail=f"{share:.1f}% of remaining team quota gap ({_fmt_money(team_gap, sym)})",
                    ))

    return plays, play_deals


# ---------------------------------------------------------------------------
# Detector 4: next_quarter_pipegen_sprint (category: "pipe_gen", gap_backed)
# ---------------------------------------------------------------------------

def detect_next_quarter_pipegen_sprint(
    *,
    deals: Sequence[Mapping[str, Any]],
    current_quarter: str,
    q_end: date,
    as_of_date: date,
    fy_start_month: int,
    next_q_goal: Decimal,
    used_proxy_goal: bool,
    historical_win_rate: float | None,
    closed_sample_count: int,
    min_sample_size: int,
    target_q_plus_1_coverage: float,
    min_play_deal_amount: Decimal,
    sym: str,
) -> list[dict[str, Any]]:
    if next_q_goal <= ZERO:
        return []
    next_q = next_fiscal_quarter_label(current_quarter, fy_start_month=fy_start_month)
    nq_start, nq_end = period_bounds(next_q, fy_start_month=fy_start_month)
    next_q_open = sum(
        (
            _dec(d.get("amount"))
            for d in deals
            if stage_class(d.get("dealstage")) == "open"
            and (cd := to_date(d.get("closedate"))) is not None
            and nq_start <= cd <= nq_end
        ),
        ZERO,
    )

    eff_target_cov = Decimal(str(target_q_plus_1_coverage))
    cov_note = f"{target_q_plus_1_coverage:.1f}x configured target"
    if (
        historical_win_rate is not None
        and historical_win_rate > 0
        and closed_sample_count >= min_sample_size
    ):
        empirical_cov = max(2.0, min(6.0, 1.0 / historical_win_rate))
        if empirical_cov > target_q_plus_1_coverage:
            eff_target_cov = Decimal(f"{empirical_cov:.2f}")
            cov_note = f"{empirical_cov:.1f}x empirical ({historical_win_rate * 100:.0f}% win rate, n={closed_sample_count})"

    required_pipe = next_q_goal * eff_target_cov
    gap = required_pipe - next_q_open
    if gap < min_play_deal_amount:
        return []

    rem_days = max(1, (q_end - as_of_date).days)
    rem_weeks = max(1, math.ceil(rem_days / 7))
    weekly_target = gap / Decimal(rem_weeks)
    current_cov = float(next_q_open / next_q_goal) if next_q_goal > ZERO else 0.0

    if current_cov < float(eff_target_cov) * 0.5:
        severity = "critical"
    elif current_cov < float(eff_target_cov) * 0.75:
        severity = "high"
    else:
        severity = "medium"

    p_noun = "month" if period_unit_for_label(current_quarter) == "month" else "quarter"
    proxy_note = f" (current-{p_noun} quota proxy)" if used_proxy_goal else ""
    return [{
        "play_id": f"next_quarter_pipegen_sprint:{_slug(next_q)}",
        "play_type": "next_quarter_pipegen_sprint",
        "category": "pipe_gen",
        "severity": severity,
        "backing_type": "gap_backed",
        "dollar_impact": _r2(gap) or 0.0,
        "deal_count": 0,
        "owner_scope": "team",
        "owner_name": "Team",
        "headline": f"Launch {next_q} pipe-gen sprint: {_fmt_money(weekly_target, sym)}/wk needed ({current_cov:.1f}x vs {float(eff_target_cov):.1f}x target)",
        "recommended_action": (
            f"Generate {_fmt_money(weekly_target, sym)}/week in new {next_q} qualified pipeline across the next {rem_weeks} week{'s' if rem_weeks != 1 else ''} "
            f"to close the {_fmt_money(gap, sym)} coverage shortfall."
        ),
        "inspection_question": (
            f"{next_q} open coverage is {current_cov:.1f}x against a {float(eff_target_cov):.1f}x target — "
            "which outbound, partner, or expansion campaigns will source the missing weekly pipeline?"
        ),
        "evidence_summary": (
            f"{next_q} open pipe {_fmt_money(next_q_open, sym)} vs required {_fmt_money(required_pipe, sym)} "
            f"({cov_note} on {_fmt_money(next_q_goal, sym)} goal{proxy_note}); shortfall {_fmt_money(gap, sym)} = {_fmt_money(weekly_target, sym)}/wk over {rem_weeks}w."
        ),
    }]


# ---------------------------------------------------------------------------
# Detector 5: rep_funnel_coaching (category: "coach", metric_backed, n >= 5)
# ---------------------------------------------------------------------------

def detect_rep_funnel_coaching(
    *,
    deals: Sequence[Mapping[str, Any]],
    owner_labels: Mapping[str, str],
    min_sample_size: int,
    coaching_win_rate_gap_pts: float,
    coaching_cycle_multiplier: float,
    sym: str,
) -> list[dict[str, Any]]:
    floor = max(5, int(min_sample_size))
    rep_won: dict[str, int] = defaultdict(int)
    rep_lost: dict[str, int] = defaultdict(int)
    rep_cycles: dict[str, list[float]] = defaultdict(list)
    rep_open_pipe: dict[str, Decimal] = defaultdict(lambda: ZERO)
    rep_lost_amt: dict[str, Decimal] = defaultdict(lambda: ZERO)

    for d in deals:
        em, _ = _owner_info(d, owner_labels)
        if em == "unassigned":
            continue
        sc = stage_class(d.get("dealstage"))
        amt = _dec(d.get("amount"))
        if sc == "closed_won":
            rep_won[em] += 1
            created = to_date(d.get("createdate"))
            closed = to_date(d.get("closedate"))
            if created and closed and closed >= created:
                rep_cycles[em].append(float((closed - created).days))
        elif sc == "closed_lost":
            rep_lost[em] += 1
            rep_lost_amt[em] += amt
        elif sc == "open":
            rep_open_pipe[em] += amt

    qualifying_wr: dict[str, tuple[float, int]] = {}
    for em in set(rep_won) | set(rep_lost):
        n_closed = rep_won[em] + rep_lost[em]
        if n_closed >= floor:
            qualifying_wr[em] = (rep_won[em] / n_closed * 100.0, n_closed)

    qualifying_cyc: dict[str, tuple[float, int]] = {}
    for em, vals in rep_cycles.items():
        if len(vals) >= floor:
            qualifying_cyc[em] = (float(statistics.median(vals)), len(vals))

    team_med_wr = float(statistics.median(v[0] for v in qualifying_wr.values())) if len(qualifying_wr) >= 2 else None
    team_med_cyc = float(statistics.median(v[0] for v in qualifying_cyc.values())) if len(qualifying_cyc) >= 2 else None

    plays: list[dict[str, Any]] = []
    candidate_reps = sorted(set(qualifying_wr) | set(qualifying_cyc))
    for em in candidate_reps:
        reasons: list[str] = []
        wr_gap_pts = 0.0
        cyc_ratio = 0.0

        if team_med_wr is not None and em in qualifying_wr:
            rep_wr, n_closed = qualifying_wr[em]
            gap = team_med_wr - rep_wr
            if gap >= coaching_win_rate_gap_pts:
                wr_gap_pts = gap
                reasons.append(f"win rate {rep_wr:.1f}% vs team median {team_med_wr:.1f}% (-{gap:.1f} pts, n={n_closed})")

        if team_med_cyc is not None and team_med_cyc > 0 and em in qualifying_cyc:
            rep_cyc, n_won = qualifying_cyc[em]
            ratio = rep_cyc / team_med_cyc
            if ratio >= coaching_cycle_multiplier:
                cyc_ratio = ratio
                reasons.append(f"median won cycle {rep_cyc:.0f}d vs team median {team_med_cyc:.0f}d ({ratio:.1f}x, n={n_won})")

        if not reasons:
            continue

        owner_name = owner_labels.get(em, em)
        open_p = rep_open_pipe.get(em, ZERO)
        if wr_gap_pts > 0:
            base_amt = open_p if open_p > ZERO else rep_lost_amt.get(em, ZERO)
            impact = base_amt * Decimal(f"{wr_gap_pts / 100.0:.4f}")
        else:
            impact = open_p * Decimal("0.20")

        severity = "high" if (wr_gap_pts >= coaching_win_rate_gap_pts + 10.0 or cyc_ratio >= 2.0) else "medium"
        plays.append({
            "play_id": f"rep_funnel_coaching:{_slug(em)}",
            "play_type": "rep_funnel_coaching",
            "category": "coach",
            "severity": severity,
            "backing_type": "metric_backed",
            "dollar_impact": _r2(impact) or 0.0,
            "deal_count": 0,
            "owner_scope": em,
            "owner_name": owner_name,
            "headline": f"Coach {owner_name} on funnel conversion / velocity ({_fmt_money(impact, sym)} upside)",
            "recommended_action": (
                f"Review 3 recent closed-lost and late-stage active calls with {owner_name} in 1:1 coaching to tighten qualification and stage exit criteria."
            ),
            "inspection_question": (
                f"Where in the funnel are {owner_name}'s deals losing momentum ({'; '.join(reasons)}), and what deal-review habit fixes it this month?"
            ),
            "evidence_summary": "; ".join(reasons) + f"; active open pipeline {_fmt_money(open_p, sym)}.",
        })

    return plays


# ---------------------------------------------------------------------------
# Detector 6: winning_segment_double_down (category: "accelerate", n >= 5)
# ---------------------------------------------------------------------------

def detect_winning_segment_double_down(
    *,
    deals: Sequence[Mapping[str, Any]],
    companies_by_id: Mapping[str, Mapping[str, Any]],
    segment_dimensions: Sequence[str],
    min_sample_size: int,
    sym: str,
) -> list[dict[str, Any]]:
    floor = max(5, int(min_sample_size))
    total_won_cnt = 0
    total_closed_cnt = 0
    total_won_amt = ZERO
    total_open_amt = ZERO
    all_won_cycles: list[float] = []

    for d in deals:
        sc = stage_class(d.get("dealstage"))
        amt = _dec(d.get("amount"))
        if sc == "closed_won":
            total_won_cnt += 1
            total_closed_cnt += 1
            total_won_amt += amt
            created = to_date(d.get("createdate"))
            closed = to_date(d.get("closedate"))
            if created and closed and closed >= created:
                all_won_cycles.append(float((closed - created).days))
        elif sc == "closed_lost":
            total_closed_cnt += 1
        elif sc == "open":
            total_open_amt += amt

    if total_closed_cnt < floor or total_won_amt <= ZERO or total_open_amt <= ZERO:
        return []

    overall_wr = total_won_cnt / total_closed_cnt * 100.0
    overall_med_cycle = float(statistics.median(all_won_cycles)) if all_won_cycles else None

    def _dim_value(deal: Mapping[str, Any], dim: str) -> str:
        if dim == "segment":
            return str(deal.get("segment") or "").strip()
        if dim == "dealtype":
            return str(deal.get("dealtype") or "").strip()
        comp = companies_by_id.get(str(deal.get("primary_company_id") or ""), {})
        if dim == "company_industry":
            return str(deal.get("company_industry") or comp.get("industry") or "").strip()
        if dim == "company_state_code":
            return str(deal.get("company_state_code") or comp.get("state") or "").strip().upper()
        return str(deal.get(dim) or "").strip()

    plays: list[dict[str, Any]] = []
    for dim in segment_dimensions:
        buckets: dict[str, dict[str, Any]] = {}
        for d in deals:
            bval = _dim_value(d, dim)
            if not bval:
                continue
            b = buckets.setdefault(bval, {"won": 0, "lost": 0, "won_amt": ZERO, "open_amt": ZERO, "cycles": []})
            sc = stage_class(d.get("dealstage"))
            amt = _dec(d.get("amount"))
            if sc == "closed_won":
                b["won"] += 1
                b["won_amt"] += amt
                created = to_date(d.get("createdate"))
                closed = to_date(d.get("closedate"))
                if created and closed and closed >= created:
                    b["cycles"].append(float((closed - created).days))
            elif sc == "closed_lost":
                b["lost"] += 1
            elif sc == "open":
                b["open_amt"] += amt

        for bval in sorted(buckets.keys()):
            b = buckets[bval]
            n_closed = b["won"] + b["lost"]
            if n_closed < floor or b["won"] < 2:
                continue
            b_wr = b["won"] / n_closed * 100.0
            if b_wr <= overall_wr:
                continue
            b_cyc = float(statistics.median(b["cycles"])) if b["cycles"] else None
            if overall_med_cycle is not None and b_cyc is not None:
                if b_cyc > overall_med_cycle:
                    continue
            elif (b_wr - overall_wr) < 10.0:
                continue

            won_share = float((b["won_amt"] / total_won_amt) * HUNDRED)
            open_share = float((b["open_amt"] / total_open_amt) * HUNDRED)
            share_gap = won_share - open_share
            if share_gap <= 5.0:
                continue

            impact = total_open_amt * Decimal(f"{share_gap / 100.0:.4f}")
            cyc_txt = f", {b_cyc:.0f}d vs {overall_med_cycle:.0f}d cycle" if (b_cyc is not None and overall_med_cycle is not None) else ""
            severity = "high" if impact >= Decimal("100000") else "medium"
            plays.append({
                "play_id": f"winning_segment_double_down:{dim}:{_slug(bval)}",
                "play_type": "winning_segment_double_down",
                "category": "accelerate",
                "severity": severity,
                "backing_type": "metric_backed",
                "dollar_impact": _r2(impact) or 0.0,
                "deal_count": 0,
                "owner_scope": "team",
                "owner_name": "Team",
                "headline": f"Double down on {bval} ({dim.replace('_', ' ')}): {b_wr:.0f}% win rate, under-indexed in open pipe",
                "recommended_action": (
                    f"Shift outbound and marketing spend toward {bval} accounts to close the {share_gap:.1f}-pt pipeline allocation gap "
                    f"({_fmt_money(impact, sym)} target pipe rebalancing)."
                ),
                "inspection_question": (
                    f"{bval} drives {won_share:.1f}% of bookings at {b_wr:.1f}% win rate{cyc_txt} but only {open_share:.1f}% of open pipeline — "
                    "what is holding back sourcing more deals here?"
                ),
                "evidence_summary": (
                    f"n={n_closed} closed deals: win rate {b_wr:.1f}% vs {overall_wr:.1f}% overall{cyc_txt}; "
                    f"bookings share {won_share:.1f}% vs open pipeline share {open_share:.1f}%."
                ),
            })

    return plays


# ---------------------------------------------------------------------------
# Layer-3 Custom SQL Play Merger
# ---------------------------------------------------------------------------

def merge_custom_sql_plays(
    *,
    custom_play_batches: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
    deals_by_id: Mapping[str, Mapping[str, Any]],
    owner_labels: Mapping[str, str],
    row_scope: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge Layer-3 custom SQL hook rows into canonical ranked_plays & play_deals."""
    scope_owner = str((row_scope or {}).get("owner_email") or "").strip().lower()
    grouped: dict[str, list[tuple[str, Mapping[str, Any]]]] = defaultdict(list)

    for query_ref, rows in custom_play_batches:
        for row in rows:
            row_owner = str(row.get("owner_email") or "").strip().lower()
            if scope_owner and row_owner and row_owner != scope_owner:
                continue
            pkey = str(row.get("play_key") or "").strip()
            pid = f"custom:{query_ref}:{_slug(pkey)}"
            grouped[pid].append((query_ref, row))

    plays: list[dict[str, Any]] = []
    play_deals: list[dict[str, Any]] = []

    for pid in sorted(grouped.keys()):
        items = grouped[pid]
        query_ref, first = items[0]
        cat = str(first.get("category") or "de_risk")
        sev = max(
            (str(r.get("severity") or "medium") for _, r in items),
            key=lambda s: SEVERITY_RANK.get(s, 0),
        )
        linked_deals: list[dict[str, Any]] = []
        seen_hids: set[str] = set()
        for _, r in items:
            hid = str(r.get("hubspot_id") or "").strip()
            if not hid or hid in seen_hids:
                continue
            seen_hids.add(hid)
            base_deal = deals_by_id.get(hid, {})
            deal_amt = _dec(r.get("amount")) if r.get("amount") is not None else _dec(base_deal.get("amount") or r.get("dollar_impact"))
            em = str(r.get("owner_email") or base_deal.get("owner_email") or "").strip().lower()
            oname = str(r.get("owner_name") or base_deal.get("owner_name") or owner_labels.get(em, "") or em or "Team")
            linked_deals.append({
                "play_id": pid,
                "play_type": f"custom_sql:{query_ref}",
                "category": cat,
                "hubspot_id": hid,
                "dealname": str(r.get("dealname") or base_deal.get("dealname") or hid),
                "owner_name": oname,
                "owner_email": em,
                "dealstage": str(r.get("dealstage") or base_deal.get("dealstage") or "Open"),
                "amount": _r2(deal_amt) or 0.0,
                "close_date": str(r.get("close_date") or (to_date(base_deal.get("closedate")).isoformat() if to_date(base_deal.get("closedate")) else "")) or None,
                "signal_detail": str(r.get("signal_detail") or first.get("evidence_summary") or f"Custom SQL play ({query_ref})"),
            })

        if linked_deals:
            backing = "deal_backed"
            impact = sum((_dec(d["amount"]) for d in linked_deals), ZERO)
            play_deals.extend(linked_deals)
        else:
            backing = "metric_backed"
            impact = sum((_dec(r.get("dollar_impact")) for _, r in items), ZERO)

        owners = sorted({str(r.get("owner_email") or "").strip().lower() for _, r in items if str(r.get("owner_email") or "").strip()})
        owner_scope = owners[0] if len(owners) == 1 else "team"
        owner_name = owner_labels.get(owner_scope, owner_scope) if owner_scope != "team" else "Team"

        plays.append({
            "play_id": pid,
            "play_type": f"custom_sql:{query_ref}",
            "category": cat,
            "severity": sev,
            "backing_type": backing,
            "dollar_impact": _r2(impact) or 0.0,
            "deal_count": len(linked_deals),
            "owner_scope": owner_scope,
            "owner_name": owner_name,
            "headline": str(first.get("headline") or f"Custom play: {query_ref}"),
            "recommended_action": str(first.get("recommended_action") or "Review flagged accounts and execute custom playbook."),
            "inspection_question": str(first.get("inspection_question") or f"What is the immediate remediation plan for {first.get('headline') or query_ref}?"),
            "evidence_summary": str(first.get("evidence_summary") or f"Triggered by custom SQL query '{query_ref}' ({len(items)} signal row{'s' if len(items) != 1 else ''})."),
        })

    return plays, play_deals


# ---------------------------------------------------------------------------
# Ranking, Aggregation & Summary Builders
# ---------------------------------------------------------------------------

def rank_plays(plays: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        dict(p)
        for p in sorted(
            plays,
            key=lambda p: (
                -SEVERITY_RANK.get(str(p.get("severity") or "low"), 0),
                -_dec(p.get("dollar_impact")),
                str(p.get("play_id") or ""),
            ),
        )
    ]


def build_rep_play_matrix(
    *,
    ranked_plays: Sequence[Mapping[str, Any]],
    play_deals: Sequence[Mapping[str, Any]],
    owner_labels: Mapping[str, str],
) -> list[dict[str, Any]]:
    rep_stats: dict[str, dict[str, Any]] = {}

    def _ensure(em: str, name: str) -> dict[str, Any]:
        key = em.strip().lower()
        if key not in rep_stats:
            rep_stats[key] = {
                "owner_name": name or owner_labels.get(key, key),
                "owner_email": key,
                "play_ids": set(),
                "critical_ids": set(),
                "dollars_at_risk": ZERO,
                "upside_dollars": ZERO,
                "top_play": None,
            }
        return rep_stats[key]

    for p in ranked_plays:
        scope = str(p.get("owner_scope") or "").strip().lower()
        if not scope or scope in {"team", "unassigned"}:
            continue
        st = _ensure(scope, str(p.get("owner_name") or ""))
        pid = str(p["play_id"])
        st["play_ids"].add(pid)
        if p.get("severity") == "critical":
            st["critical_ids"].add(pid)
        amt = _dec(p.get("dollar_impact"))
        if str(p.get("category") or "") in RISK_CATEGORIES:
            st["dollars_at_risk"] += amt
        else:
            st["upside_dollars"] += amt
        if st["top_play"] is None:
            st["top_play"] = p

    # Also attribute team-scoped deal-backed plays back to individual deal owners if not already counted
    play_by_id = {str(p["play_id"]): p for p in ranked_plays}
    for d in play_deals:
        em = str(d.get("owner_email") or "").strip().lower()
        if not em:
            continue
        p = play_by_id.get(str(d["play_id"]))
        if not p or str(p.get("owner_scope") or "").strip().lower() == em:
            continue
        st = _ensure(em, str(d.get("owner_name") or ""))
        pid = str(p["play_id"])
        st["play_ids"].add(pid)
        if p.get("severity") == "critical":
            st["critical_ids"].add(pid)
        amt = _dec(d.get("amount"))
        if str(p.get("category") or "") in RISK_CATEGORIES:
            st["dollars_at_risk"] += amt
        else:
            st["upside_dollars"] += amt
        if st["top_play"] is None:
            st["top_play"] = p

    rows = []
    for st in rep_stats.values():
        top = st["top_play"] or {}
        rows.append({
            "owner_name": st["owner_name"],
            "owner_email": st["owner_email"],
            "active_plays": len(st["play_ids"]),
            "critical_plays": len(st["critical_ids"]),
            "dollars_at_risk": _r2(st["dollars_at_risk"]) or 0.0,
            "upside_dollars": _r2(st["upside_dollars"]) or 0.0,
            "top_play_type": str(top.get("play_type") or ""),
            "top_action": str(top.get("recommended_action") or ""),
        })

    rows.sort(key=lambda r: (-_dec(r["dollars_at_risk"]), -int(r["active_plays"]), str(r["owner_name"]).lower()))
    return rows


def build_plays_by_category(ranked_plays: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {c: 0 for c in CATEGORY_LABELS}
    totals: dict[str, Decimal] = {c: ZERO for c in CATEGORY_LABELS}
    for p in ranked_plays:
        c = str(p.get("category") or "de_risk")
        counts[c] = counts.get(c, 0) + 1
        totals[c] = totals.get(c, ZERO) + _dec(p.get("dollar_impact"))
    rows = [
        {
            "category": c,
            "category_label": CATEGORY_LABELS.get(c, c.replace("_", " ").title()),
            "play_count": counts[c],
            "dollar_impact": _r2(totals[c]) or 0.0,
        }
        for c in CATEGORY_LABELS
        if counts.get(c, 0) > 0
    ]
    rows.sort(key=lambda r: (-_dec(r["dollar_impact"]), -int(r["play_count"]), str(r["category"])))
    return rows


def build_play_summary(
    *,
    fiscal_period: str,
    ranked_plays: Sequence[Mapping[str, Any]],
    play_deals: Sequence[Mapping[str, Any]],
    rep_matrix: Sequence[Mapping[str, Any]],
    human_forecast_enriched: bool,
) -> dict[str, Any]:
    dollars_at_risk = sum(
        (_dec(p.get("dollar_impact")) for p in ranked_plays if str(p.get("category") or "") in RISK_CATEGORIES),
        ZERO,
    )
    upside_dollars = sum(
        (_dec(p.get("dollar_impact")) for p in ranked_plays if str(p.get("category") or "") in UPSIDE_CATEGORIES),
        ZERO,
    )
    unique_deals = {str(d["hubspot_id"]) for d in play_deals if str(d.get("hubspot_id") or "")}
    custom_cnt = sum(1 for p in ranked_plays if str(p.get("play_type") or "").startswith("custom_sql:"))
    top = ranked_plays[0] if ranked_plays else {}
    return {
        "fiscal_period": fiscal_period,
        "active_play_count": len(ranked_plays),
        "critical_play_count": sum(1 for p in ranked_plays if p.get("severity") == "critical"),
        "high_play_count": sum(1 for p in ranked_plays if p.get("severity") == "high"),
        "dollars_at_risk": _r2(dollars_at_risk) or 0.0,
        "upside_dollars": _r2(upside_dollars) or 0.0,
        "affected_rep_count": len(rep_matrix),
        "affected_deal_count": len(unique_deals),
        "top_play_id": str(top.get("play_id") or ""),
        "top_play_headline": str(top.get("headline") or "No active risk or upside plays triggered."),
        "custom_play_count": custom_cnt,
        "human_forecast_enriched": human_forecast_enriched,
    }


# ---------------------------------------------------------------------------
# Internal signal runner for forecast_call@v1
# ---------------------------------------------------------------------------

_SIGNAL_DEFAULT_CONFIG: dict[str, Any] = {
    "min_play_deal_amount": None,
    "stagnation_multiplier": 2.0,
    "stagnation_days": 21,
    "min_push_count": 2,
    "model_gap_pct": 15.0,
    "concentration_pct": 35.0,
    "target_q_plus_1_coverage": 3.0,
    "min_sample_size": 5,
    "coaching_win_rate_gap_pts": 15.0,
    "coaching_cycle_multiplier": 1.5,
    "segment_dimensions": ["segment", "dealtype", "company_industry", "company_state_code"],
    "enabled_detectors": list(ALL_BUILTIN_DETECTORS),
    "program_slug": "default",
    "custom_play_queries": [],
}


def resolve_adaptive_deal_floor(
    open_deals: Sequence[Mapping[str, Any]],
    configured_floor: Any,
    *,
    cap: Decimal = Decimal("25000"),
) -> Decimal:
    """Resolve explicit deal floor or adapt deterministically to the team's median open deal size.

    Mid-market/enterprise teams (median >= $50K) stay at $25,000; SMB teams (e.g. $8K median)
    scale down cleanly (e.g. $4,000) so inspection dockets and risk signals stay populated.
    """
    if configured_floor is not None and configured_floor != "":
        return max(ZERO, _dec(configured_floor))
    amounts = sorted(_dec(d.get("amount")) for d in open_deals if _dec(d.get("amount")) > ZERO)
    if not amounts:
        return ZERO
    mid = len(amounts) // 2
    median_amt = amounts[mid] if len(amounts) % 2 == 1 else (amounts[mid - 1] + amounts[mid]) / Decimal("2")
    if median_amt < Decimal("200"):
        return ZERO
    half_med = (median_amt * Decimal("0.5")).quantize(Decimal("100"), rounding=ROUND_HALF_UP)
    return min(cap, max(ZERO, half_med))


def _load_stage_map_and_late_stages(
    reader, state: Mapping[str, Any], selected_pipeline: str | None
) -> tuple[dict[str, str], frozenset[str]]:
    import json

    stage_map: dict[str, str] = {}
    for key in ("hubspot.stages_map", "hubspot.history_stage_map"):
        raw = state.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    stage_map.update({str(k): str(v) for k, v in parsed.items()})
            except Exception:
                pass

    ordered_open: list[tuple[int, str]] = []
    try:
        for row in reader.rows("pipeline_stages"):
            if selected_pipeline and row.get("pipeline_id") and str(row["pipeline_id"]) != str(selected_pipeline):
                continue
            sid = str(row.get("stage_id") or "").strip()
            slabel = str(row.get("stage_label") or sid).strip()
            if sid and slabel:
                stage_map.setdefault(sid, slabel)
            if str(row.get("stage_class") or "open") == "open":
                ordered_open.append((int(row.get("display_order") or 0), slabel.lower()))
    except Exception:
        pass

    late_names: set[str] = set()
    if len(ordered_open) >= 2:
        ordered_open.sort(key=lambda x: x[0])
        cutoff = len(ordered_open) // 2
        for _, label in ordered_open[cutoff:]:
            late_names.add(label)
    return stage_map, frozenset(late_names)


def compute_call_signals(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
    precomputed_hf: Mapping[str, Any] | None = None,
    rules: Sequence[Any] | None = None,
    slots: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    rulebook: Mapping[str, Any] | None = None,
    customizations: Any = None,
    effective_category_by_id: Mapping[str, str] | None = None,
    probs_by_id: Mapping[str, Decimal] | None = None,
    step_collector: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute dollar-ranked inspection signals, per-deal flags, and rep matrix for sales_forecast@v1."""
    from datetime import datetime

    from forkops_core.packages.engine_helpers import (
        float_opt,
        load_active_goals_for_period,
        load_engine_semantic_profile,
        workspace_timezone,
    )
    from forkops_core.time import resolve_zone, use_workspace_timezone

    from .human import compute_human_forecast
    from .models import extract_deal_history_signals
    from .steps import (
        apply_amount_step,
        apply_risk_flags_step,
        apply_scope_step,
        currency_symbol,
        extract_forecast_customizations,
        project_deals_for_forecast,
    )

    ws_tz = workspace_timezone(reader)
    with use_workspace_timezone(ws_tz):
        return _compute_call_signals_inner(
            reader,
            ws_tz=ws_tz,
            config=config,
            params=params,
            row_scope=row_scope,
            as_of=as_of,
            sql_hook_results=sql_hook_results,
            precomputed_hf=precomputed_hf,
            float_opt=float_opt,
            load_active_goals_for_period=load_active_goals_for_period,
            load_engine_semantic_profile=load_engine_semantic_profile,
            project_engine_deals=project_deals_for_forecast,
            resolve_zone=resolve_zone,
            compute_human_forecast=compute_human_forecast,
            extract_deal_history_signals=extract_deal_history_signals,
            currency_symbol_fn=currency_symbol,
            datetime_cls=datetime,
            rules=rules,
            slots=slots,
            slot_results=slot_results,
            rulebook=rulebook,
            customizations=customizations,
            effective_category_by_id=effective_category_by_id,
            probs_by_id=probs_by_id,
            step_collector=step_collector,
            extract_customizations_fn=extract_forecast_customizations,
            apply_scope_step_fn=apply_scope_step,
            apply_amount_step_fn=apply_amount_step,
            apply_risk_flags_step_fn=apply_risk_flags_step,
        )


def _compute_call_signals_inner(
    reader,
    *,
    ws_tz: str,
    config: Mapping[str, Any] | None,
    params: Mapping[str, Any] | None,
    row_scope: Mapping[str, Any] | None,
    as_of: str | None,
    sql_hook_results: Mapping[str, Any] | None,
    precomputed_hf: Mapping[str, Any] | None,
    float_opt,
    load_active_goals_for_period,
    load_engine_semantic_profile,
    project_engine_deals,
    resolve_zone,
    compute_human_forecast,
    extract_deal_history_signals,
    currency_symbol_fn,
    datetime_cls,
    rules: Sequence[Any] | None = None,
    slots: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    rulebook: Mapping[str, Any] | None = None,
    customizations: Any = None,
    effective_category_by_id: Mapping[str, str] | None = None,
    probs_by_id: Mapping[str, Decimal] | None = None,
    step_collector: dict[str, Any] | None = None,
    extract_customizations_fn=None,
    apply_scope_step_fn=None,
    apply_amount_step_fn=None,
    apply_risk_flags_step_fn=None,
) -> dict[str, Any]:
    cfg = {**_SIGNAL_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    currency_code = profile.get("currency_code")
    sym = currency_symbol_fn(currency_code)

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    default_pipeline_id = profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    selected_pipeline = cfg.get("pipeline") or default_pipeline_id
    effective_as_of = as_of or ((params or {}).get("as_of") if isinstance(params, Mapping) else None)
    as_of_date = to_date(effective_as_of, tz_name=ws_tz) or datetime_cls.now(resolve_zone(ws_tz)).date()

    requested_period = str(
        (params or {}).get("period") or (params or {}).get("quarter") or cfg.get("fiscal_period") or ""
    ).strip()
    configured_unit = normalize_period_unit(cfg.get("forecast_period"), default="quarter")
    p_spec = resolve_period_spec(
        requested_period or None,
        as_of_date=as_of_date,
        unit=configured_unit,
        fy_start_month=fy_start_month,
    )
    fiscal_period = p_spec.label
    period_unit = p_spec.unit
    q_start, q_end = p_spec.start, p_spec.end

    raw_min_play = cfg.get("min_play_deal_amount")
    stagnation_mult = max(1.0, float_opt(cfg.get("stagnation_multiplier"), 2.0))
    stagnation_days = max(5, int(float_opt(cfg.get("stagnation_days"), 21)))
    min_push_count = max(1, int(float_opt(cfg.get("min_push_count"), 2)))
    model_gap_pct = max(1.0, float_opt(cfg.get("model_gap_pct"), 15.0))
    concentration_pct = max(5.0, float_opt(cfg.get("concentration_pct"), 35.0))
    target_q1_cov = max(1.0, float_opt(cfg.get("target_q_plus_1_coverage"), 3.0))
    min_sample_size = max(5, int(float_opt(cfg.get("min_sample_size"), 5)))
    coach_wr_gap = max(5.0, float_opt(cfg.get("coaching_win_rate_gap_pts"), 15.0))
    coach_cyc_mult = max(1.1, float_opt(cfg.get("coaching_cycle_multiplier"), 1.5))

    raw_enabled = cfg.get("enabled_detectors")
    enabled_detectors = (
        {str(x).strip() for x in raw_enabled if str(x).strip()}
        if isinstance(raw_enabled, Sequence) and not isinstance(raw_enabled, (str, bytes))
        else set(ALL_BUILTIN_DETECTORS)
    )
    raw_dims = cfg.get("segment_dimensions")
    segment_dims = (
        [str(x).strip() for x in raw_dims if str(x).strip()]
        if isinstance(raw_dims, Sequence) and not isinstance(raw_dims, (str, bytes))
        else ["segment", "dealtype", "company_industry", "company_state_code"]
    )

    actor_obj = getattr(reader, "actor", None)
    actor_role_sig = str(
        getattr(reader, "actor_role", None) or getattr(actor_obj, "actor_role", None) or "owner"
    ).strip().lower()
    cust = customizations or (
        extract_customizations_fn(
            reader,
            config=cfg,
            profile=profile,
            as_of_date=as_of_date,
            rules=rules,
            slots=slots,
            slot_results=slot_results,
            sql_hook_results=sql_hook_results,
            rulebook=rulebook,
            is_owner=(actor_role_sig == "owner"),
        )
        if extract_customizations_fn is not None
        else None
    )

    raw_allowed_ids = (sql_hook_results or {}).get("allowed_deal_ids") if isinstance(sql_hook_results, Mapping) else None
    allowed_deal_ids = frozenset(str(x) for x in raw_allowed_ids) if raw_allowed_ids is not None else None

    companies_by_id: dict[str, Mapping[str, Any]] = {}
    try:
        for c in reader.rows("companies"):
            if c.get("hubspot_id"):
                companies_by_id[str(c["hubspot_id"])] = c
    except Exception:
        pass

    raw_deals_all = list(reader.rows("deals"))
    deals = project_engine_deals(
        raw_deals_all,
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=row_scope,
        allowed_deal_ids=None if cust is not None else allowed_deal_ids,
    )
    if cust is not None and apply_scope_step_fn is not None and apply_amount_step_fn is not None:
        raw_for_scope = (
            project_engine_deals(
                raw_deals_all,
                reader=reader,
                profile=profile,
                selected_pipeline=None,
                config={},
                row_scope=row_scope,
                allowed_deal_ids=None,
            )
            if (cust.slot_for_step("scope") or cust.rules_for_step("scope"))
            else deals
        )
        scope_res_sig = apply_scope_step_fn(
            raw_tenant_deals=raw_for_scope,
            baseline_deals=deals,
            customizations=cust,
            companies_by_id=companies_by_id,
            row_scope=row_scope,
            selected_pipeline=selected_pipeline,
            as_of_date=as_of_date,
        )
        amt_res_sig = apply_amount_step_fn(
            scope_res_sig.scoped_deals,
            customizations=cust,
            companies_by_id=companies_by_id,
            as_of_date=as_of_date,
            q_end=q_end,
            current_quarter_only=bool(cfg.get("current_quarter_only", True)),
        )
        deals = amt_res_sig.deals

    if effective_category_by_id:
        deals = [
            {**d, "forecast_category": effective_category_by_id[str(d.get("hubspot_id") or "")]}
            if str(d.get("hubspot_id") or "") in effective_category_by_id
            else d
            for d in deals
        ]
    deals_by_id = {str(d.get("hubspot_id") or ""): d for d in deals if d.get("hubspot_id") not in (None, "")}

    owner_labels: dict[str, str] = {}
    try:
        for r in reader.rows("reps"):
            em = str(r.get("email") or "").strip().lower()
            if em:
                owner_labels[em] = str(r.get("name") or em)
    except Exception:
        pass
    for d in deals:
        em = str(d.get("owner_email") or "").strip().lower()
        if em and em not in owner_labels:
            owner_labels[em] = str(d.get("owner_name") or em)

    stage_map, late_stage_names = _load_stage_map_and_late_stages(reader, state, selected_pipeline)
    try:
        history_rows = (
            list(reader.deal_history_stream())
            if hasattr(reader, "deal_history_stream")
            else list(reader.rows("deal_property_history"))
        )
    except Exception:
        history_rows = []

    signals = extract_deal_history_signals(
        deals,
        history_rows,
        stage_map=stage_map,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        period_unit=period_unit,
    )

    open_in_q_deals: list[Mapping[str, Any]] = []
    closed_won_qtd_by_owner: dict[str, Decimal] = defaultdict(lambda: ZERO)
    team_closed_won_qtd = ZERO
    total_won_cnt = 0
    total_closed_cnt = 0

    for d in deals:
        sc = stage_class(d.get("dealstage"))
        cd = to_date(d.get("closedate"))
        amt = _dec(d.get("amount"))
        if sc == "closed_won":
            total_won_cnt += 1
            total_closed_cnt += 1
            if cd is not None and q_start <= cd <= q_end:
                em = str(d.get("owner_email") or "").strip().lower()
                if em:
                    closed_won_qtd_by_owner[em] += amt
                team_closed_won_qtd += amt
        elif sc == "closed_lost":
            total_closed_cnt += 1
        elif sc == "open":
            if cd is None or cd <= q_end:
                open_in_q_deals.append(d)

    min_play_amt = resolve_adaptive_deal_floor(open_in_q_deals, raw_min_play)

    quotas_by_owner, raw_team_q = load_active_goals_for_period(
        reader,
        period=fiscal_period,
        row_scope=row_scope,
        pipeline_id=selected_pipeline,
        default_pipeline_id=default_pipeline_id,
        fy_start_month=fy_start_month,
    )
    team_quota = raw_team_q if raw_team_q is not None else ZERO
    next_q = next_fiscal_quarter_label(fiscal_period, fy_start_month=fy_start_month)
    _, raw_next_q = load_active_goals_for_period(
        reader,
        period=next_q,
        row_scope=row_scope,
        pipeline_id=selected_pipeline,
        default_pipeline_id=default_pipeline_id,
        fy_start_month=fy_start_month,
    )
    next_q_goal = raw_next_q if raw_next_q is not None else ZERO
    used_proxy_goal = False
    if next_q_goal <= ZERO and team_quota > ZERO:
        next_q_goal = team_quota
        used_proxy_goal = True

    human_vs_model_rows: list[Mapping[str, Any]] = []
    hierarchy_owner_by_node: dict[str, str] = {}
    human_forecast_enriched = False
    if "commit_vs_model_audit" in enabled_detectors:
        try:
            if precomputed_hf is not None:
                hf_res = precomputed_hf
            else:
                hf_cfg: dict[str, Any] = {
                    "program_slug": str(cfg.get("program_slug") or "default"),
                    "variance_gap_threshold_pct": model_gap_pct,
                }
                if selected_pipeline:
                    hf_cfg["pipeline"] = selected_pipeline
                for k in (
                    "exclude_deal_types",
                    "min_deal_amount",
                    "primary_call_category",
                    "slip_discount_pct",
                    "win_rate_multiplier",
                    "stagnation_multiplier",
                    "stagnation_penalty",
                    "past_due_factor",
                    "include_create_and_close",
                    "current_quarter_only",
                    "concentration_threshold_pct",
                ):
                    if k in cfg and cfg[k] is not None:
                        hf_cfg[k] = cfg[k]
                hf_res = compute_human_forecast(
                    reader,
                    config=hf_cfg,
                    params={"fiscal_period": fiscal_period},
                    row_scope=row_scope,
                    as_of=as_of_date.isoformat(),
                    sql_hook_results={"allowed_deal_ids": allowed_deal_ids} if allowed_deal_ids is not None else None,
                )
            hf_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (hf_res.get("outputs") or ())}
            summary_row = (hf_outs.get("rollup_summary") or [{}])[0]
            h_mode = str(summary_row.get("hierarchy_mode") or "")
            submitted_nodes = int(summary_row.get("submitted_nodes") or 0)
            if h_mode == "configured" or submitted_nodes > 0:
                human_forecast_enriched = True
                human_vs_model_rows = hf_outs.get("human_vs_model") or []
                for hr in hf_outs.get("hierarchy_rollup") or ():
                    nk = str(hr.get("node_key") or "")
                    em = str(hr.get("owner_email") or "").strip().lower()
                    if nk and em:
                        hierarchy_owner_by_node[nk] = em
        except Exception:
            human_forecast_enriched = False

    all_plays: list[dict[str, Any]] = []
    all_deals: list[dict[str, Any]] = []

    if "stalled_commit_rescue" in enabled_detectors:
        p1, d1 = detect_stalled_commit_rescue(
            open_in_q_deals=open_in_q_deals,
            signals=signals,
            owner_labels=owner_labels,
            late_stage_names=late_stage_names,
            as_of_date=as_of_date,
            min_play_deal_amount=min_play_amt,
            stagnation_multiplier=stagnation_mult,
            stagnation_days=stagnation_days,
            sym=sym,
        )
        all_plays.extend(p1)
        all_deals.extend(d1)

    if "serial_slipper_intervention" in enabled_detectors:
        p2, d2 = detect_serial_slipper_intervention(
            open_in_q_deals=open_in_q_deals,
            signals=signals,
            owner_labels=owner_labels,
            as_of_date=as_of_date,
            min_play_deal_amount=min_play_amt,
            min_push_count=min_push_count,
            sym=sym,
            period_unit=period_unit,
        )
        all_plays.extend(p2)
        all_deals.extend(d2)

    if "commit_vs_model_audit" in enabled_detectors:
        p3, d3 = detect_commit_vs_model_audit(
            human_vs_model_rows=human_vs_model_rows,
            hierarchy_owner_by_node=hierarchy_owner_by_node,
            open_in_q_deals=open_in_q_deals,
            closed_won_qtd_by_owner=closed_won_qtd_by_owner,
            quotas_by_owner=quotas_by_owner,
            team_quota=team_quota,
            team_closed_won_qtd=team_closed_won_qtd,
            owner_labels=owner_labels,
            model_gap_pct=model_gap_pct,
            concentration_pct=concentration_pct,
            min_play_deal_amount=min_play_amt,
            sym=sym,
            period_unit=period_unit,
        )
        all_plays.extend(p3)
        all_deals.extend(d3)

    if "next_quarter_pipegen_sprint" in enabled_detectors:
        hist_wr = (total_won_cnt / total_closed_cnt) if total_closed_cnt >= min_sample_size else None
        all_plays.extend(
            detect_next_quarter_pipegen_sprint(
                deals=deals,
                current_quarter=fiscal_period,
                q_end=q_end,
                as_of_date=as_of_date,
                fy_start_month=fy_start_month,
                next_q_goal=next_q_goal,
                used_proxy_goal=used_proxy_goal,
                historical_win_rate=hist_wr,
                closed_sample_count=total_closed_cnt,
                min_sample_size=min_sample_size,
                target_q_plus_1_coverage=target_q1_cov,
                min_play_deal_amount=min_play_amt,
                sym=sym,
            )
        )

    if "rep_funnel_coaching" in enabled_detectors:
        all_plays.extend(
            detect_rep_funnel_coaching(
                deals=deals,
                owner_labels=owner_labels,
                min_sample_size=min_sample_size,
                coaching_win_rate_gap_pts=coach_wr_gap,
                coaching_cycle_multiplier=coach_cyc_mult,
                sym=sym,
            )
        )

    if "winning_segment_double_down" in enabled_detectors:
        all_plays.extend(
            detect_winning_segment_double_down(
                deals=deals,
                companies_by_id=companies_by_id,
                segment_dimensions=segment_dims,
                min_sample_size=min_sample_size,
                sym=sym,
            )
        )

    raw_custom_batches = None
    if isinstance(sql_hook_results, Mapping):
        raw_custom_batches = sql_hook_results.get("custom_play_rows")
        if raw_custom_batches is None:
            raw_custom_batches = sql_hook_results.get("custom_plays")
    if isinstance(raw_custom_batches, Sequence) and raw_custom_batches:
        cp, cd = merge_custom_sql_plays(
            custom_play_batches=raw_custom_batches,
            deals_by_id=deals_by_id,
            owner_labels=owner_labels,
            row_scope=row_scope,
        )
        all_plays.extend(cp)
        all_deals.extend(cd)

    # Step 7 (`risk_flags` — alerts only, NEVER alters forecast dollars)
    custom_risk_flags_by_deal: dict[str, list[dict[str, Any]]] = {}
    risk_flag_impacts: list[Any] = []
    if cust is not None and apply_risk_flags_step_fn is not None:
        rf_res = apply_risk_flags_step_fn(
            open_in_q_deals,
            customizations=cust,
            companies_by_id=companies_by_id,
            history_signals=signals,
            as_of_date=as_of_date,
            owner_labels=owner_labels,
            row_scope=row_scope,
            probs_by_id=probs_by_id,
            categories_by_id=effective_category_by_id,
        )
        all_plays.extend(rf_res.custom_plays)
        all_deals.extend(rf_res.custom_play_deals)
        custom_risk_flags_by_deal = rf_res.flags_by_deal
        risk_flag_impacts = rf_res.impacts

    if step_collector is not None:
        step_collector.update({
            "custom_risk_flags_by_deal": custom_risk_flags_by_deal,
            "risk_flag_impacts": risk_flag_impacts,
        })

    ranked = rank_plays(all_plays)
    play_rank_idx = {str(p["play_id"]): i for i, p in enumerate(ranked)}
    sorted_deals = sorted(
        all_deals,
        key=lambda d: (play_rank_idx.get(str(d["play_id"]), 9999), -_dec(d.get("amount")), str(d.get("hubspot_id") or "")),
    )
    rep_matrix = build_rep_play_matrix(ranked_plays=ranked, play_deals=sorted_deals, owner_labels=owner_labels)
    summary = build_play_summary(
        fiscal_period=fiscal_period,
        ranked_plays=ranked,
        play_deals=sorted_deals,
        rep_matrix=rep_matrix,
        human_forecast_enriched=human_forecast_enriched,
    )
    return {
        "summary": summary,
        "ranked_plays": ranked,
        "play_deals": sorted_deals,
        "rep_play_matrix": rep_matrix,
        "custom_risk_flags_by_deal": custom_risk_flags_by_deal,
        "risk_flag_impacts": risk_flag_impacts,
    }
