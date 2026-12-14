"""Sample goals: a new workspace sees every goal view on its first pull.

Sample goals are computed on the fly and never stored. Each rep's sample quota for
a fiscal quarter is that rep's closed-won amount in the previous fiscal quarter,
grown by ``sample_goals.growth`` and rounded to ``sample_goals.round_to``. Reps
with no previous-quarter wins get the median of the other reps' sample quotas.
Everything derived from them is labelled ``goal_basis = sample``.
"""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from .calendar import DEFAULT_FY_START_MONTH, period_bounds, period_label
from .compute import day as chicago_day
from .compute import decimal as to_decimal

SOURCE = "sample"


def previous_quarter(period, *, fy_start_month=DEFAULT_FY_START_MONTH):
    start, _ = period_bounds(period, fy_start_month=fy_start_month)
    return period_label(start - timedelta(days=1), fy_start_month=fy_start_month)


def _round(value, step):
    step = Decimal(step)
    return int((value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step)


def sample_quotas(deals, reps, period, settings, *, cutoff=None, fy_start_month=DEFAULT_FY_START_MONTH):
    """Sample quota rows for ``period`` (a fiscal quarter) from previous-quarter wins.

    ``deals`` are the selected pipeline's mirrored deals; ``reps`` the workspace reps.
    Returns ``{"rows": [...], "basis_period": ..., "growth": ..., "round_to": ...}``.
    Rows use the quota shape (rep_email, quarter, amount, source). No rows are
    returned when no matched rep won anything in the previous quarter.
    """
    if not period.split()[1].startswith("Q"):
        return {"rows": [], "basis_period": None, "growth": settings["growth"], "round_to": settings["round_to"]}
    basis = previous_quarter(period, fy_start_month=fy_start_month)
    start, end = period_bounds(basis, fy_start_month=fy_start_month)
    if cutoff is not None:
        end = min(end, cutoff)
    growth = Decimal(str(settings["growth"]))
    deal_owner_emails = {
        email
        for deal in deals
        if (email := (deal.get("owner_email") or "").strip().lower())
    }
    owners = {
        r["email"].lower(): r
        for r in reps
        if r.get("hubspot_owner_id") and r.get("email") and r["email"].lower() in deal_owner_emails
    }
    won = {email: Decimal(0) for email in owners}
    for deal in deals:
        if str(deal.get("dealstage") or "").strip().lower() != "closed won":
            continue
        closed = chicago_day(deal.get("closedate"))
        email = (deal.get("owner_email") or "").lower()
        amount = to_decimal(deal.get("amount"))
        if closed is None or email not in owners or amount is None or not start <= closed <= end:
            continue
        won[email] += amount
    sampled = {email: _round(total * (1 + growth), settings["round_to"]) for email, total in won.items() if total > 0}
    if not sampled:
        return {"rows": [], "basis_period": basis, "growth": settings["growth"], "round_to": settings["round_to"]}
    fallback = _round(Decimal(str(median(sampled.values()))), settings["round_to"])
    rows = []
    for email in sorted(owners):
        amount = sampled.get(email, fallback)
        rows.append({
            "rep_email": email,
            "quarter": period,
            "amount": amount,
            "source": SOURCE,
            "basis_period": basis,
            "basis_actual": won[email],
            "fallback": email not in sampled,
        })
    return {"rows": rows, "basis_period": basis, "growth": settings["growth"], "round_to": settings["round_to"]}


def describe(settings, basis_period):
    from .formatters import currency_symbol

    raw = Decimal(str(settings["growth"])) * 100
    pct = int(raw) if raw == raw.to_integral_value() else raw.normalize()
    step = int(settings["round_to"])
    sym = currency_symbol()
    rounding = f"{sym}{step // 1000}k" if step >= 1000 and step % 1000 == 0 else f"{sym}{step:,}"
    return (f"Sample goals: each rep's {basis_period} closed won +{pct}%, rounded to {rounding} "
            "(reps without wins get the median). Not real goals — replace them in chat (set_goals), HubSpot Goals, or the Goals Worksheet.")
