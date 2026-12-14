"""Revenue Pulse quota pacing calculation (exact Decimal math, ForkOps 07 §9 pins)."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")
DEFINITION_VERSION = "revenue_pulse@v1"
PERIODS = {
    "FY27 Q3": (date(2026, 8, 1), date(2026, 10, 31)),
    "FY27 Q4": (date(2026, 11, 1), date(2027, 1, 31)),
}
FIXTURE_TEAM = frozenset(f"{name}@fairharbor.example" for name in ("maya", "sam", "jo"))
ZERO = Decimal(0)


def chicago_date(value: datetime) -> date:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Snapshot and source timestamps must include a timezone")
    return value.astimezone(TZ).date()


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


def elapsed_fraction(quarter: str, as_of: datetime, *, periods=None, fy_start_month: int = 2) -> Decimal:
    start, end = resolve_period_bounds(quarter, periods=periods, fy_start_month=fy_start_month)
    total = (end - start).days + 1
    days = max(0, min(total, (chicago_date(as_of) - start).days + 1))
    return Decimal(days) / total


def metrics(closed: Decimal, quota: Decimal | None, elapsed: Decimal):
    if quota is None:
        return None, None, "cannot_compute", "missing_quota"
    # Preserve the MVP's zero-quota convention; section 9 uses positive quotas.
    attainment = closed / quota if quota else ZERO
    return attainment, attainment / elapsed if elapsed else None, "ok", None


def compute_quarter(deals: list[dict], quotas: list[dict], reps: list[dict], *,
                    quarter: str, as_of: datetime, dataset: str, periods=None,
                    fy_start_month: int = 2) -> list[dict]:
    if dataset not in {"fixture", "full"}:
        raise ValueError("Stored pacing dataset must be fixture or full")
    start, end = resolve_period_bounds(quarter, periods=periods, fy_start_month=fy_start_month)
    elapsed = elapsed_fraction(quarter, as_of, periods=periods, fy_start_month=fy_start_month)
    won = {}
    for deal in deals:
        closedate = deal.get("closedate")
        if (str(deal.get("dealstage") or "").strip().lower() != "closed won" or closedate is None
                or (dataset == "fixture" and not deal.get("is_fixture"))
                or not start <= chicago_date(closedate) <= end):
            continue
        email = (deal.get("owner_email") or "").lower()
        if email:
            won[email] = won.get(email, ZERO) + Decimal(deal.get("amount") or 0)
    quota_of = {q["rep_email"].lower(): Decimal(q["amount"])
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
    closed = sum((r["closed_won"] for r in members), ZERO)
    quota = sum((r["quota"] for r in members), ZERO) if members else None
    attainment, pace, status, reason = metrics(closed, quota, elapsed)
    rows.append({
        "dataset": dataset, "quarter": quarter, "result_key": "team", "scope": "team",
        "name": "Team", "closed_won": closed, "quota": quota, "attainment": attainment,
        "elapsed_fraction": elapsed, "pace": pace, "status": status,
        "reason": reason if members else "no_matched_reps",
    })
    return rows


def pct(ratio, digits: int = 1) -> float | None:
    return round(float(ratio) * 100, digits) if ratio is not None else None
