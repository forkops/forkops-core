"""Revenue Pulse quota pacing calculation (exact Decimal math, ForkOps 07 §9 pins)."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from forkops_core.time import active_workspace_zone, resolve_zone

TZ = ZoneInfo("America/Chicago")
DEFINITION_VERSION = "sales_analytics@v1"
PERIODS = {
    "FY27 Q3": (date(2026, 8, 1), date(2026, 10, 31)),
    "FY27 Q4": (date(2026, 11, 1), date(2027, 1, 31)),
}
FIXTURE_TEAM = frozenset(f"{name}@fairharbor.example" for name in ("maya", "sam", "jo"))
ZERO = Decimal(0)
HUNDRED = Decimal(100)


def chicago_date(value: datetime) -> date:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Snapshot and source timestamps must include a timezone")
    return value.astimezone(TZ).date()


def workspace_date(value: datetime, *, tz_name: str | None = None) -> date:
    """Convert a timezone-aware timestamp to a date in the workspace timezone (default active/Chicago)."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Snapshot and source timestamps must include a timezone")
    tz = resolve_zone(tz_name) if tz_name else active_workspace_zone()
    return value.astimezone(tz).date()


def resolve_period_bounds(quarter: str, *, periods=None, fy_start_month: int = 2) -> tuple[date, date]:
    if periods is not None:
        if quarter in periods:
            return periods[quarter]
        raise KeyError(quarter)
    if fy_start_month == 2 and quarter in PERIODS:
        return PERIODS[quarter]
    if isinstance(quarter, str):
        parts = quarter.split()
        if len(parts) == 2 and parts[1].startswith("Q"):
            from .calendar import period_bounds
            try:
                return period_bounds(quarter, fy_start_month=fy_start_month)
            except ValueError:
                pass
    raise KeyError(quarter)


def elapsed_fraction(
    quarter: str,
    as_of: datetime,
    *,
    periods=None,
    fy_start_month: int = 2,
    tz_name: str | None = None,
) -> Decimal:
    start, end = resolve_period_bounds(quarter, periods=periods, fy_start_month=fy_start_month)
    total = (end - start).days + 1
    days = max(0, min(total, (workspace_date(as_of, tz_name=tz_name) - start).days + 1))
    return Decimal(days) / total


def metrics(closed: Decimal, quota: Decimal | None, elapsed: Decimal):
    if quota is None:
        return None, None, "cannot_compute", "missing_quota"
    # Preserve the MVP's zero-quota convention; section 9 uses positive quotas.
    attainment = closed / quota if quota else ZERO
    return attainment, attainment / elapsed if elapsed else None, "ok", None


def compute_quarter(
    deals: list[dict],
    quotas: list[dict],
    reps: list[dict],
    *,
    quarter: str,
    as_of: datetime,
    dataset: str,
    periods=None,
    fy_start_month: int = 2,
    team_goal: Decimal | None = None,
    tz_name: str | None = None,
) -> list[dict]:
    if dataset not in {"fixture", "full"}:
        raise ValueError("Stored pacing dataset must be fixture or full")
    start, end = resolve_period_bounds(quarter, periods=periods, fy_start_month=fy_start_month)
    elapsed = elapsed_fraction(quarter, as_of, periods=periods, fy_start_month=fy_start_month, tz_name=tz_name)
    won: dict[str, Decimal] = {}
    all_won_total = ZERO
    fixture_won_total = ZERO
    for deal in deals:
        closedate = deal.get("closedate")
        if (str(deal.get("dealstage") or "").strip().lower() != "closed won" or closedate is None
                or (dataset == "fixture" and not deal.get("is_fixture"))
                or not start <= workspace_date(closedate, tz_name=tz_name) <= end):
            continue
        amt = Decimal(str(deal.get("amount") or 0))
        all_won_total += amt
        email = (deal.get("owner_email") or "").lower()
        if email:
            won[email] = won.get(email, ZERO) + amt
            if email in FIXTURE_TEAM:
                fixture_won_total += amt
    quota_of = {q["rep_email"].lower(): Decimal(str(q["amount"]))
                for q in quotas if q["quarter"] == quarter}
    owners = {r["email"].lower(): r for r in reps}
    rows = []
    for email in sorted(quota_of.keys() | won.keys()):
        rep, closed, quota = owners.get(email, {}), won.get(email, ZERO), quota_of.get(email)
        attainment, pace, status, reason = metrics(closed, quota, elapsed)
        if not rep.get("hubspot_owner_id"):
            attainment, pace, status, reason = None, None, "cannot_compute", "no_hubspot_owner"
        rows.append({
            "dataset": dataset, "quarter": quarter, "result_key": email, "scope": "rep",
            "name": rep.get("name") or email, "closed_won": closed, "quota": quota,
            "attainment": attainment, "elapsed_fraction": elapsed, "pace": pace,
            "status": status, "reason": reason,
        })
    members = [r for r in rows if r["status"] == "ok"
               and (dataset == "full" or r["result_key"] in FIXTURE_TEAM)]
    rep_quota_sum: Decimal | None = sum((r["quota"] for r in members), ZERO) if members else None
    explicit_team = Decimal(str(team_goal)) if team_goal is not None else None
    if explicit_team is not None and explicit_team > ZERO:
        closed = fixture_won_total if dataset == "fixture" else all_won_total
        quota = explicit_team
        attainment, pace, status, reason = metrics(closed, quota, elapsed)
        goal_basis = "explicit_team"
        if rep_quota_sum is not None and rep_quota_sum > ZERO:
            buffer_amount: Decimal | None = explicit_team - rep_quota_sum
            buffer_pct: float | None = round(float((buffer_amount / rep_quota_sum) * HUNDRED), 1)
        else:
            buffer_amount = None
            buffer_pct = None
    else:
        closed = sum((r["closed_won"] for r in members), ZERO)
        quota = rep_quota_sum
        attainment, pace, status, reason = metrics(closed, quota, elapsed)
        reason = reason if members else "no_matched_reps"
        goal_basis = "matched_rep_sum" if members else "missing"
        buffer_amount = ZERO if members else None
        buffer_pct = 0.0 if members else None
    rows.append({
        "dataset": dataset, "quarter": quarter, "result_key": "team", "scope": "team",
        "name": "Team", "closed_won": closed, "quota": quota, "attainment": attainment,
        "elapsed_fraction": elapsed, "pace": pace, "status": status,
        "reason": reason, "goal_basis": goal_basis, "rep_quota_sum": rep_quota_sum,
        "buffer_amount": buffer_amount, "buffer_pct": buffer_pct,
    })
    return rows


def pct(ratio, digits: int = 1) -> float | None:
    return round(float(ratio) * 100, digits) if ratio is not None else None
