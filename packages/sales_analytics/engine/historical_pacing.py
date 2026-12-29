"""Closed-won bookings reconstructed from the current mirror, never forecasts.

Calendar alignment, cumulative sums, headlines and source membership are computed
here. A zero is valid only inside a known-complete sync window with usable amounts.
"""

from datetime import date, timedelta
from decimal import Decimal

from .calendar import DEFAULT_FY_START_MONTH, validate_fy_start_month
from .compute import (
    amount,
    day,
    is_closed_deal,
    is_closed_won,
    lineage,
    quarter_label,
    quarter_start,
    shift_quarter,
)
from .formatters import currency_symbol

CITATION = "sales_analytics@v1:historical_pacing"
ALIGNMENTS = {"elapsed_days": "Elapsed days", "days_remaining": "Days remaining"}
BASIS = "Reconstructed from current synced closed-won amounts and close dates; not point-in-time snapshots."


def aligned_day(current_days, comparison_days, current_day, alignment):
    """Inclusive day N; remaining excludes that day, so quarter end has 0 left.

    Never clamp/extrapolate across unequal quarter lengths. Unmatched days are
    absent, rather than a held-flat invented observation.
    """
    if alignment not in ALIGNMENTS or not 1 <= current_day <= current_days:
        raise ValueError("Invalid quarter alignment")
    target = current_day if alignment == "elapsed_days" else comparison_days - (current_days-current_day)
    return target if 1 <= target <= comparison_days else None


def _period(deals, start, cutoff, covered_from, *, fy_start_month=DEFAULT_FY_START_MONTH):
    end = shift_quarter(start, 1) - timedelta(days=1)
    until = min(end, cutoff)
    wins = sorted([d for d in deals if is_closed_won(d) and d.get('closedate')
                   and start <= day(d['closedate']) <= until], key=lambda d: (day(d['closedate']), str(d['hubspot_id'])))
    missing = sum(amount(d) is None for d in wins)
    all_missing = bool(wins) and missing == len(wins)
    reason = (
        "History has not been fully synced for this quarter"
        if covered_from is None or covered_from > start
        else f"{missing} closed-won deals have missing or invalid amounts"
        if all_missing
        else None
    )
    points, total, ids = [], Decimal(0), []
    for n in range(1, (until-start).days+2):
        when = start + timedelta(days=n-1)
        for d in wins:
            if day(d['closedate']) == when and amount(d) is not None:
                total += amount(d)
                ids.append(str(d['hubspot_id']))
        points.append({"day": n, "date": when.isoformat(), "bookings": total, "won_count": len(ids), "deal_ids": list(ids)})
    return {"period": quarter_label(start, fy_start_month=fy_start_month), "start": start.isoformat(), "end": end.isoformat(),
            "days": (end-start).days+1, "through": until.isoformat(), "status": "unavailable" if reason else "ok",
            "reason": reason, "missing_amount_count": missing, "points": [] if reason else points}, wins


def compute(deals, as_of, *, portal=None, covered_from=None, start=None, fy_start_month=DEFAULT_FY_START_MONTH):
    fy_m = validate_fy_start_month(fy_start_month)
    start = start or quarter_start(as_of, fy_start_month=fy_m)
    cutoff = min(as_of, shift_quarter(start, 1)-timedelta(days=1))
    if cutoff < start:
        raise ValueError("as_of precedes the requested quarter")
    periods, records = {}, {}
    for key, offset, label in [("current", 0, "Current quarter"), ("previous_quarter", -1, "Previous quarter"),
                               ("same_quarter_last_year", -4, "Same quarter last year")]:
        part, wins = _period(deals, shift_quarter(start, offset), cutoff, covered_from, fy_start_month=fy_m)
        if key != 'current' and not any(d.get('closedate') and is_closed_deal(d)
                and date.fromisoformat(part['start']) <= day(d['closedate']) <= date.fromisoformat(part['end']) for d in deals):
            part |= {"status": "unavailable", "reason": part['reason'] or "No recorded closed deals in this quarter", "points": []}
        periods[key] = part | {"label": label}
        records.update({str(d['hubspot_id']): d for d in wins})
    current_days = periods['current']['days']
    elapsed = (cutoff-start).days+1
    modes = {}
    for mode, label in ALIGNMENTS.items():
        rows, series = [], {key: [] for key in periods}
        notes = [f"{p['label']} ({p['period']}): {p['reason']}; line omitted." for p in periods.values() if p['reason']]
        for p in periods.values():
            if not p['reason'] and p.get('missing_amount_count'):
                cnt = p['missing_amount_count']
                notes.append(
                    f"{p['label']} ({p['period']}): excludes {cnt} closed-won "
                    f"{'deal' if cnt == 1 else 'deals'} with missing amount."
                )
        for n in range(1, current_days+1):
            row = {"day": n, "days_remaining": current_days-n, "aligned": {}}
            for key, part in periods.items():
                target = aligned_day(current_days, part['days'], n, mode)
                point = part['points'][target-1] if target is not None and target <= len(part['points']) else None
                row['aligned'][key] = point
                if point is not None:
                    series[key].append({"x": n if mode == 'elapsed_days' else current_days-n,
                                        **{k: point[k] for k in ('day', 'date', 'bookings', 'won_count')}})
            rows.append(row)
        at = rows[elapsed-1]['aligned']
        now, prior = at['current'], at['previous_quarter']
        compared = 'previous_quarter'
        if prior is None:
            prior, compared = at['same_quarter_last_year'], 'same_quarter_last_year'
        comparison_name = 'prior-quarter' if compared == 'previous_quarter' else 'same-quarter-last-year'
        change = None
        sym = currency_symbol()
        if now is None:
            headline = "Bookings unavailable: incomplete source data"
        elif prior is None:
            headline = f"{sym}{now['bookings']:,.0f} booked; no aligned historical baseline"
        elif prior['bookings'] <= 0:
            headline = f"{sym}{now['bookings']:,.0f} booked; {comparison_name} bookings {sym}{prior['bookings']:,.0f}"
            notes.append("Percentage comparison unavailable when baseline bookings are zero or negative.")
        else:
            change = (now['bookings']/prior['bookings']-1)*100
            headline = (f"Bookings are {abs(change):.1f}% {'ahead of' if change > 0 else 'behind'} {comparison_name} pace"
                        if change else f"Bookings match {comparison_name} pace")
        for key, part in periods.items():
            if part['status'] == 'ok' and key != 'current' and at[key] is None:
                notes.append(f"{part['label']}: no corresponding day at the current cutoff; no extrapolation.")
        scope = f"Day {elapsed} of {current_days}" if mode == 'elapsed_days' else f"{current_days-elapsed} days remaining"
        modes[mode] = {"label": label, "headline": f"{headline} · {label.lower()}", "comparison": compared,
                       "change_pct": change, "scope": scope, "notes": notes, "series": series, "rows": rows}
    return {"metric_kind": "historical_pacing", "period": quarter_label(start, fy_start_month=fy_m), "status": periods['current']['status'],
            "reason": periods['current']['reason'], "basis": BASIS, "default_alignment": "elapsed_days",
            "periods": {key: {k: v for k, v in part.items() if k != 'points'} for key, part in periods.items()},
            "alignments": modes, "headline": modes['elapsed_days']['headline'], "rows": modes['elapsed_days']['rows'],
            "lineage": lineage(list(records.values()), portal),
            "chart_settings": {"type": "cumulative_bookings", "default_alignment": "elapsed_days",
                               "alignments": list(ALIGNMENTS), "baselines": ['previous_quarter', 'same_quarter_last_year']},
            "covered_from": covered_from.isoformat() if covered_from and covered_from != date.min else
                            'Full pipeline sync' if covered_from == date.min else None}
