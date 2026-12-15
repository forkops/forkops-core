"""pipeline_coverage@v1 computation.

Open pipeline is unweighted deal amount for every open stage (anything that
is not Closed won or Closed lost) with a close date in the quarter, as of
the snapshot. Coverage is open pipeline / remaining quota. STLQ conversion
is the fraction of the day-N pipeline that was closed-won by quarter end.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .coverage_models import (
    DEFINITION_VERSION,
    TABLE_COLUMNS,
    CoverageRow,
    Lineage,
    LineageBucket,
)
from .pacing import pct, resolve_period_bounds, workspace_date

CLOSED_WON = "Closed won"
CLOSED_LOST = "Closed lost"
CLOSED_STAGES = {CLOSED_WON, CLOSED_LOST}
_CLOSED_WON_LOWER = "closed won"
_CLOSED_STAGES_LOWER = {"closed won", "closed lost"}


def is_open(deal: dict) -> bool:
    return str(deal.get("dealstage") or "").strip().lower() not in _CLOSED_STAGES_LOWER


def close_date(deal: dict, *, tz_name: str | None = None):
    return deal.get("close_date") or (workspace_date(deal["closedate"], tz_name=tz_name) if deal.get("closedate") else None)


def owner_email(deal: dict) -> str | None:
    email = (deal.get("owner_email") or "").lower()
    return email or None


def _in_quarter(deal: dict, quarter: str, periods=None) -> bool:
    start, end = resolve_period_bounds(quarter, periods=periods)
    cd = close_date(deal)
    return cd is not None and start <= cd <= end


def open_pipeline_deals(deals: Iterable[dict], quarter: str, periods=None) -> list[dict]:
    return [d for d in deals if is_open(d) and _in_quarter(d, quarter, periods)]


def closed_won_deals(deals: Iterable[dict], quarter: str, periods=None) -> list[dict]:
    return [
        d for d in deals
        if str(d.get("dealstage") or "").strip().lower() == _CLOSED_WON_LOWER and _in_quarter(d, quarter, periods)
    ]


def amount_of(deals: Iterable[dict]) -> float:
    return sum(float(d.get("amount") or 0) for d in deals)


def ids_of(deals: Iterable[dict]) -> list[str]:
    return [str(d["hubspot_id"]) for d in deals]


def bucket(deals: list[dict]) -> LineageBucket:
    return LineageBucket(ids=ids_of(deals), count=len(deals), amount=amount_of(deals))


def _owned(deals: Iterable[dict], email: str | None) -> list[dict]:
    if email is None:
        return list(deals)
    return [d for d in deals if owner_email(d) == email]


def coverage_ratio(open_pipeline: float, remaining_quota: float | None) -> tuple[float | None, str | None]:
    if remaining_quota is None:
        return None, "missing_quota"
    if remaining_quota <= 0:
        return None, "remaining_quota_not_positive"
    return open_pipeline / remaining_quota, None


def conversion_ratio(converted: float, pipeline: float) -> tuple[float | None, str | None]:
    if pipeline <= 0:
        return None, "zero_stlq_pipeline"
    return converted / pipeline, None


def implied_attainment(
    closed_won: float,
    open_pipeline: float,
    conversion: float | None,
    quota: float | None,
) -> tuple[float | None, float | None, str | None]:
    if quota is None:
        return None, None, "missing_quota"
    if conversion is None:
        return None, None, "missing_stlq_conversion"
    implied_closed = closed_won + open_pipeline * conversion
    if quota == 0:
        return implied_closed, 0.0, None
    return implied_closed, implied_closed / quota, None


def build_lineage(
    *,
    now_open: list[dict],
    now_won: list[dict],
    stlq_open: list[dict],
    stlq_won: list[dict],
    converted: list[dict],
    not_converted: list[dict],
    final_won: list[dict],
    email: str | None = None,
) -> Lineage:
    return Lineage(
        open_pipeline=bucket(_owned(now_open, email)),
        closed_won_to_date=bucket(_owned(now_won, email)),
        stlq_open_pipeline=bucket(_owned(stlq_open, email)),
        stlq_closed_won_to_date=bucket(_owned(stlq_won, email)),
        stlq_converted=bucket(_owned(converted, email)),
        stlq_not_converted=bucket(_owned(not_converted, email)),
        stlq_final_closed_won=bucket(_owned(final_won, email)),
    )


def converted_from_pipeline(stlq_open: list[dict], final_won: list[dict]) -> tuple[list[dict], list[dict]]:
    """Deals in the STLQ open pipeline that are Closed won at quarter end."""
    won_ids = {str(d["hubspot_id"]) for d in final_won}
    converted, not_converted = [], []
    for d in stlq_open:
        (converted if str(d["hubspot_id"]) in won_ids else not_converted).append(d)
    return converted, not_converted


def _round_x(ratio: float | None) -> float | None:
    if ratio is None:
        return None
    return round(ratio, 1)


def row_for(
    *,
    key: str,
    name: str,
    scope: str,
    quota: float | None,
    closed_won: float,
    open_pipeline: float,
    stlq_quota: float | None,
    stlq_closed_won: float,
    stlq_open: float,
    stlq_final_won: float,
    converted_amount: float,
    has_owner: bool,
) -> CoverageRow:
    reasons: list[str] = []
    status = "ok"
    reason = None
    if not has_owner:
        status = "cannot_compute"
        reason = "no_hubspot_owner"
        reasons.append("no_hubspot_owner")
    elif quota is None:
        status = "cannot_compute"
        reason = "missing_quota"
        reasons.append("missing_quota")

    remaining = (quota - closed_won) if quota is not None else None
    stlq_remaining = (stlq_quota - stlq_closed_won) if stlq_quota is not None else None

    # A cannot_compute row (no owner, or no quota) must not look like a real 0x.
    if status != "ok":
        cov = stlq_cov = delta = final_att = conv = implied_closed = implied = None
        if reason:
            reasons.append(f"coverage: {reason}")
    else:
        cov, cov_reason = coverage_ratio(open_pipeline, remaining)
        if cov_reason:
            reasons.append(f"coverage: {cov_reason}")

        stlq_cov, stlq_cov_reason = coverage_ratio(stlq_open, stlq_remaining)
        if stlq_cov_reason:
            reasons.append(f"stlq_coverage: {stlq_cov_reason}")

        if cov is not None and stlq_cov is not None:
            delta = cov - stlq_cov
        else:
            delta = None
            reasons.append("coverage_delta: one_or_both_coverage_cannot_compute")

        if stlq_quota is None:
            final_att = None
            reasons.append("stlq_final_attainment: missing_quota")
        elif stlq_quota == 0:
            final_att = 0.0
        else:
            final_att = stlq_final_won / stlq_quota

        conv, conv_reason = conversion_ratio(converted_amount, stlq_open)
        if conv_reason:
            reasons.append(f"stlq_conversion: {conv_reason}")

        implied_closed, implied, implied_reason = implied_attainment(
            closed_won, open_pipeline, conv, quota,
        )
        if implied_reason:
            reasons.append(f"implied_attainment: {implied_reason}")

    return CoverageRow(
        rep=key,
        name=name,
        scope=scope,  # type: ignore[arg-type]
        quota=quota,
        closed_won_to_date=closed_won,
        remaining_quota=remaining,
        open_pipeline=open_pipeline,
        coverage=cov,
        coverage_x=_round_x(cov),
        stlq_quota=stlq_quota,
        stlq_closed_won_to_date=stlq_closed_won,
        stlq_remaining_quota=stlq_remaining,
        stlq_open_pipeline=stlq_open,
        stlq_coverage=stlq_cov,
        stlq_coverage_x=_round_x(stlq_cov),
        coverage_delta=delta,
        coverage_delta_x=_round_x(delta),
        stlq_final_closed_won=stlq_final_won,
        stlq_final_attainment=final_att,
        stlq_final_attainment_pct=pct(final_att),
        stlq_conversion=conv,
        stlq_conversion_pct=pct(conv),
        implied_closed_won=implied_closed,
        implied_attainment=implied,
        implied_attainment_pct=pct(implied),
        status=status,
        reason=reason,
        reasons=reasons,
        citation=DEFINITION_VERSION,
    )


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    # Integers in this demo; still keep a thousands separator.
    return f"${value:,.0f}"


def _times(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}x"


def _pct(value: float | None) -> str:
    shown = pct(value)
    if shown is None:
        return "—"
    return f"{shown}%"


def _delta(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.1f}x"


def render_markdown(rows: list[CoverageRow]) -> str:
    headers = [
        "Rep",
        "Quota",
        "Closed-won to date",
        "Remaining quota",
        "Open pipeline",
        "Coverage",
        "STLQ coverage",
        "Coverage Δ",
        "STLQ final attainment",
        "STLQ conversion",
        "Implied attainment",
    ]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        label = r.name if r.scope == "team" else (r.name or r.rep)
        lines.append("| " + " | ".join([
            label.replace("|", "\\|").replace("\n", " ").replace("\r", " "),
            _money(r.quota),
            _money(r.closed_won_to_date),
            _money(r.remaining_quota),
            _money(r.open_pipeline),
            _times(r.coverage),
            _times(r.stlq_coverage),
            _delta(r.coverage_delta),
            _pct(r.stlq_final_attainment),
            _pct(r.stlq_conversion),
            _pct(r.implied_attainment),
        ]) + " |")
    return "\n".join(lines)


def compute_coverage(
    *,
    now_deals: list[dict],
    stlq_deals: list[dict],
    final_deals: list[dict],
    now_quotas: list[dict],
    stlq_quotas: list[dict],
    reps: dict[str, dict],
    quarter: str,
    prior_quarter: str,
    emails: list[str] | None = None,
    pipeline_filter: Callable[[list[dict], str], list[dict]] | None = None,
    periods: dict | None = None,
) -> tuple[list[CoverageRow], dict[str, Lineage], Lineage, list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute per-rep and team rows plus lineage.

    `emails`, if given, is the display order of active-goal rep emails for this
    comparison. Otherwise every email present on either quota list or with
    credited deals is included.

    Returns (rows including team, lineage_by_rep, team_lineage, team_members, non_team).
    """
    now_open = open_pipeline_deals(now_deals, quarter, periods)
    now_won = closed_won_deals(now_deals, quarter, periods)
    stlq_open = open_pipeline_deals(stlq_deals, prior_quarter, periods)
    stlq_won = closed_won_deals(stlq_deals, prior_quarter, periods)
    final_won = closed_won_deals(final_deals, prior_quarter, periods)
    if pipeline_filter is not None:
        now_open = pipeline_filter(now_open, quarter)
        stlq_open = pipeline_filter(stlq_open, prior_quarter)
    converted, not_converted = converted_from_pipeline(stlq_open, final_won)

    def quota_map(rows: list[dict], qtr: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for q in rows:
            if q["quarter"] == qtr:
                out[q["rep_email"].lower()] = float(q["amount"])
        return out

    now_q = quota_map(now_quotas, quarter)
    stlq_q = quota_map(stlq_quotas, prior_quarter)

    all_emails: set[str] = set(now_q) | set(stlq_q)
    for d in now_open + now_won + stlq_open + stlq_won + final_won:
        if owner_email(d):
            all_emails.add(owner_email(d))  # type: ignore[arg-type]

    if emails is not None:
        order = [e.lower() for e in emails]
        extra = sorted(all_emails - set(order))
        order = order + extra
    else:
        order = sorted(all_emails)

    rows: list[CoverageRow] = []
    lineage_by_rep: dict[str, Lineage] = {}
    members: list[dict[str, Any]] = []
    non_team: list[dict[str, Any]] = []

    for email in order:
        rep = reps.get(email) or {}
        has_owner = bool(rep.get("hubspot_owner_id"))
        name = rep.get("name") or email
        r = row_for(
            key=email,
            name=name,
            scope="rep",
            quota=now_q.get(email),
            closed_won=amount_of(_owned(now_won, email)),
            open_pipeline=amount_of(_owned(now_open, email)),
            stlq_quota=stlq_q.get(email),
            stlq_closed_won=amount_of(_owned(stlq_won, email)),
            stlq_open=amount_of(_owned(stlq_open, email)),
            stlq_final_won=amount_of(_owned(final_won, email)),
            converted_amount=amount_of(_owned(converted, email)),
            has_owner=has_owner,
        )
        rows.append(r)
        lineage_by_rep[email] = build_lineage(
            now_open=now_open, now_won=now_won, stlq_open=stlq_open,
            stlq_won=stlq_won, converted=converted, not_converted=not_converted,
            final_won=final_won, email=email,
        )
        if has_owner and r.quota is not None:
            members.append({"name": name, "email": email})
        else:
            why = "no_hubspot_owner" if not has_owner else "missing_quota"
            non_team.append({"email": email, "name": name, "reason": why})

    member_emails = {m["email"] for m in members}
    team_lineage = build_lineage(
        now_open=[d for d in now_open if owner_email(d) in member_emails],
        now_won=[d for d in now_won if owner_email(d) in member_emails],
        stlq_open=[d for d in stlq_open if owner_email(d) in member_emails],
        stlq_won=[d for d in stlq_won if owner_email(d) in member_emails],
        converted=[d for d in converted if owner_email(d) in member_emails],
        not_converted=[d for d in not_converted if owner_email(d) in member_emails],
        final_won=[d for d in final_won if owner_email(d) in member_emails],
    )
    if members:
        team_quota = sum(now_q[m["email"]] for m in members)
        team_stlq_quota = sum(stlq_q[m["email"]] for m in members if m["email"] in stlq_q)
        # If a member is missing a Q-1 quota, treat team STLQ quota as missing.
        if any(m["email"] not in stlq_q for m in members):
            team_stlq_quota_val: float | None = None
        else:
            team_stlq_quota_val = team_stlq_quota
        team_row = row_for(
            key="team",
            name="Team",
            scope="team",
            quota=team_quota,
            closed_won=team_lineage.closed_won_to_date.amount,
            open_pipeline=team_lineage.open_pipeline.amount,
            stlq_quota=team_stlq_quota_val,
            stlq_closed_won=team_lineage.stlq_closed_won_to_date.amount,
            stlq_open=team_lineage.stlq_open_pipeline.amount,
            stlq_final_won=team_lineage.stlq_final_closed_won.amount,
            converted_amount=team_lineage.stlq_converted.amount,
            has_owner=True,
        )
    else:
        team_row = row_for(
            key="team",
            name="Team",
            scope="team",
            quota=None,
            closed_won=0.0,
            open_pipeline=0.0,
            stlq_quota=None,
            stlq_closed_won=0.0,
            stlq_open=0.0,
            stlq_final_won=0.0,
            converted_amount=0.0,
            has_owner=True,
        )
        team_row.status = "cannot_compute"
        team_row.reason = "no_matched_reps"
        team_row.reasons = ["no_matched_reps"]

    rows.append(team_row)
    return rows, lineage_by_rep, team_lineage, members, non_team


# Re-export for callers that only import compute.
__all__ = [
    "DEFINITION_VERSION",
    "TABLE_COLUMNS",
    "amount_of",
    "build_lineage",
    "closed_won_deals",
    "compute_coverage",
    "converted_from_pipeline",
    "open_pipeline_deals",
    "render_markdown",
]
