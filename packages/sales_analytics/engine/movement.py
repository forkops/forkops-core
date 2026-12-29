"""Pure server-side pipeline movement ("What moved") waterfall bridge calculator.

Computes exact open-pipeline bridge buckets for a fiscal quarter Q and selected
pipeline P across five presets (day, yesterday, week, mtd, qtd) and arbitrary
inclusive custom date ranges:

    start_open + new + pulled_in + upsized
      - closed_won - slipped - closed_lost - downsized == end_open

Deals that enter Q's pipeline (created or pulled in) and close won/lost within
the same window are booked symmetrically on both sides (+New/+Pulled in and
-Closed won/-Closed lost), and pre-close amount changes are booked in
Upsized/Downsized so Closed won/Closed lost reflect actual end amounts while
the open-pipeline bridge identity holds to exact Decimal precision.

All dollar math uses exact Decimal precision. No database, network, or mutable
current-property fallbacks exist in this module.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from forkops_core.time import active_workspace_zone

from .calendar import DEFAULT_FY_START_MONTH, period_bounds, period_label
from .formatters import currency_symbol
from .history import instant
from .pacing import workspace_date

CITATION = "sales_analytics@v1:pipeline_movement"
CLOSED_WON = "Closed won"
CLOSED_LOST = "Closed lost"
CLOSED_STAGES = frozenset({CLOSED_WON, CLOSED_LOST})
_CLOSED_WON_LOWER = frozenset({"closed won", "closedwon", "closed_won"})
_CLOSED_LOST_LOWER = frozenset({"closed lost", "closedlost", "closed_lost"})
_CLOSED_STAGES_LOWER = _CLOSED_WON_LOWER | _CLOSED_LOST_LOWER

WINDOWS = ("day", "yesterday", "week", "mtd", "qtd")
ALL_WINDOWS = (*WINDOWS, "custom")
DEFAULT_WINDOW = "week"
WINDOW_LABELS = {
    "day": "Today",
    "yesterday": "Yesterday",
    "week": "This week",
    "mtd": "Month to date",
    "qtd": "Quarter to date",
    "custom": "Custom range",
}
WINDOW_PHRASES = {
    "day": "today",
    "yesterday": "yesterday",
    "week": "this week",
    "mtd": "month to date",
    "qtd": "quarter to date",
    "custom": "in selected range",
}

BUCKET_SPECS = (
    ("start_open", "Start open", "total"),
    ("new", "New", "inflow"),
    ("pulled_in", "Pulled in", "inflow"),
    ("upsized", "Expanded", "inflow"),
    ("closed_won", "Closed won", "won_outflow"),
    ("slipped", "Slipped out", "adverse_outflow"),
    ("closed_lost", "Closed lost", "adverse_outflow"),
    ("downsized", "Contracted", "adverse_outflow"),
    ("end_open", "End open", "total"),
)
MOVEMENT_BUCKETS = (
    "new",
    "pulled_in",
    "upsized",
    "closed_won",
    "slipped",
    "closed_lost",
    "downsized",
)
DRIVER_PHRASES = {
    "new": "in new pipeline",
    "pulled_in": "pulled into quarter",
    "upsized": "in deal expansions",
    "closed_won": "closed won",
    "slipped": "slipped out of quarter",
    "closed_lost": "closed lost",
    "downsized": "in deal contractions",
}
# Deterministic tie-break order if two movement buckets have equal absolute dollars.
DRIVER_PRIORITY = (
    "slipped",
    "closed_won",
    "new",
    "pulled_in",
    "closed_lost",
    "upsized",
    "downsized",
)


def _money(value: Decimal) -> str:
    return f"{currency_symbol()}{value:,.0f}"


def _decimal(value) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except InvalidOperation:
        return None


def _close_day(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return workspace_date(value)
    if isinstance(value, date):
        return value
    text = str(value)
    if len(text) == 10:
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    stamp = instant(value)
    return workspace_date(stamp) if stamp else None


def _deal_url(portal_id, hubspot_id: str) -> str | None:
    if portal_id is None or not str(portal_id).isdigit():
        return None
    return f"https://app.hubspot.com/contacts/{portal_id}/record/0-3/{quote(hubspot_id, safe='')}"


def _in_pipeline(deal: dict, pipeline_id: str) -> bool:
    if "pipeline_id" not in deal:
        return True
    return deal.get("pipeline_id") == pipeline_id


def _is_closed_won_stage(stage: str | None) -> bool:
    return bool(stage) and stage.strip().lower() in _CLOSED_WON_LOWER


def _is_closed_lost_stage(stage: str | None) -> bool:
    return bool(stage) and stage.strip().lower() in _CLOSED_LOST_LOWER


def _is_closed_stage(stage: str | None) -> bool:
    return bool(stage) and stage.strip().lower() in _CLOSED_STAGES_LOWER


def _is_open_stage(stage: str | None) -> bool:
    return bool(stage) and not _is_closed_stage(stage)


def quarter_bounds(
    period: str | None,
    as_of_day: date,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[str, date, date]:
    target = period_label(as_of_day, fy_start_month=fy_start_month) if period is None else period
    start, end = period_bounds(target, fy_start_month=fy_start_month)
    parts = target.split()
    if len(parts) != 2 or not parts[1].startswith("Q"):
        raise ValueError("Pipeline movement requires a fiscal quarter such as FY27 Q4")
    return period_label(start, monthly=False, fy_start_month=fy_start_month), start, end


def _short_day_label(d: date, *, include_year: bool = False) -> str:
    return f"{d.strftime('%b')} {d.day}, {d.year}" if include_year else f"{d.strftime('%b')} {d.day}"


def format_date_range(from_day: date, end_day: date) -> str:
    if from_day == end_day:
        return _short_day_label(from_day)
    cross_year = from_day.year != end_day.year
    return f"{_short_day_label(from_day, include_year=cross_year)} – {_short_day_label(end_day, include_year=cross_year)}"


def custom_window_phrase(from_day: date, end_day: date) -> str:
    if from_day == end_day:
        return f"on {_short_day_label(from_day)}"
    return f"from {format_date_range(from_day, end_day)}"


def window_boundaries(
    period: str | None,
    as_of: date | datetime,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> dict:
    """Resolve exact Chicago boundary dates and cutoffs for day, yesterday, week, mtd, and qtd."""
    tz = active_workspace_zone()
    as_of_day = workspace_date(as_of) if isinstance(as_of, datetime) else as_of
    canonical_period, q_start, q_end = quarter_bounds(period, as_of_day, fy_start_month=fy_start_month)
    if as_of_day < q_start:
        raise ValueError("as_of precedes the requested period")
    end_day = min(as_of_day, q_end)
    if isinstance(as_of, datetime) and workspace_date(as_of) <= q_end:
        t_end = as_of.astimezone(tz)
    else:
        t_end = datetime.combine(end_day, time.max, tz)
    yesterday_day = end_day - timedelta(days=1)
    yesterday_end = datetime.combine(yesterday_day, time.max, tz)
    month_start = end_day.replace(day=1)
    specs = (
        ("day", end_day, end_day - timedelta(days=1), end_day, t_end),
        ("yesterday", yesterday_day, yesterday_day - timedelta(days=1), yesterday_day, yesterday_end),
        ("week", end_day - timedelta(days=6), end_day - timedelta(days=7), end_day, t_end),
        ("mtd", month_start, month_start - timedelta(days=1), end_day, t_end),
        ("qtd", q_start, q_start - timedelta(days=1), end_day, t_end),
    )
    return {
        "period": canonical_period,
        "quarter_start": q_start,
        "quarter_end": q_end,
        "end_day": end_day,
        "t_end": t_end,
        "windows": {
            key: {
                "window": key,
                "label": WINDOW_LABELS[key],
                "from_day": from_day,
                "start_day": start_day,
                "t_start": datetime.combine(start_day, time.max, active_workspace_zone()),
                "end_day": win_end_day,
                "t_end": win_t_end,
            }
            for key, from_day, start_day, win_end_day, win_t_end in specs
        },
    }


def custom_window_boundaries(
    *,
    period: str | None,
    start_date: date,
    end_date: date,
    today: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> dict:
    """Resolve exact inclusive Chicago boundaries for a user-picked custom date range."""
    if start_date > end_date:
        raise ValueError("start_date cannot be after end_date")
    if end_date > today:
        raise ValueError("end_date cannot be in the future")
    canonical_period, q_start, q_end = quarter_bounds(period, end_date, fy_start_month=fy_start_month)
    start_day = start_date - timedelta(days=1)
    return {
        "period": canonical_period,
        "quarter_start": q_start,
        "quarter_end": q_end,
        "window": "custom",
        "label": format_date_range(start_date, end_date),
        "phrase": custom_window_phrase(start_date, end_date),
        "from_day": start_date,
        "start_day": start_day,
        "t_start": datetime.combine(start_day, time.max, active_workspace_zone()),
        "end_day": end_date,
        "t_end": datetime.combine(end_date, time.max, active_workspace_zone()),
    }


def _normalize_deal(deal: dict, *, pipeline_id: str, created_at_by_id: dict | None = None) -> dict:
    hubspot_id = str(deal["hubspot_id"])
    created = instant(deal.get("createdate"))
    if created is None and created_at_by_id:
        created = instant(created_at_by_id.get(hubspot_id))
    return {
        "hubspot_id": hubspot_id,
        "name": deal.get("dealname") or deal.get("name") or hubspot_id,
        "amount": _decimal(deal.get("amount")),
        "dealstage": deal.get("dealstage") or None,
        "closedate": _close_day(deal.get("closedate")),
        "createdate": created,
        "in_pipeline": _in_pipeline(deal, pipeline_id),
        "pipeline_id": deal.get("pipeline_id") if "pipeline_id" in deal else pipeline_id,
        "owner_email": (deal.get("owner_email") or "").lower() or None,
        "source_basis": deal.get("source_basis"),
        "truncated_properties": list(deal.get("truncated_properties") or []),
    }


def _deal_lineage_entry(
    *,
    bucket: str,
    impact: Decimal,
    start_deal: dict | None,
    end_deal: dict | None,
    portal_id,
    change_note: str | None = None,
) -> dict:
    ref = end_deal or start_deal
    assert ref is not None
    hubspot_id = ref["hubspot_id"]
    entry = {
        "hubspot_id": hubspot_id,
        "name": (end_deal["name"] if end_deal and end_deal.get("name") else None)
        or (start_deal["name"] if start_deal and start_deal.get("name") else None)
        or hubspot_id,
        "bucket": bucket,
        "impact": impact,
        "start_amount": start_deal["amount"] if start_deal else None,
        "end_amount": end_deal["amount"] if end_deal else None,
        "start_stage": start_deal["dealstage"] if start_deal else None,
        "end_stage": end_deal["dealstage"] if end_deal else None,
        "start_closedate": start_deal["closedate"].isoformat() if start_deal and start_deal["closedate"] else None,
        "end_closedate": end_deal["closedate"].isoformat() if end_deal and end_deal["closedate"] else None,
        "owner_email": (end_deal["owner_email"] if end_deal and end_deal.get("owner_email") else None)
        or (start_deal["owner_email"] if start_deal and start_deal.get("owner_email") else None),
        "start_owner_email": start_deal["owner_email"] if start_deal else None,
        "end_owner_email": end_deal["owner_email"] if end_deal else None,
        "url": _deal_url(portal_id, hubspot_id),
    }
    if change_note:
        entry["change_note"] = change_note
    truncated = sorted(
        {
            *(start_deal["truncated_properties"] if start_deal else ()),
            *(end_deal["truncated_properties"] if end_deal else ()),
        }
    )
    if truncated:
        entry["truncated_properties"] = truncated
    return entry


def format_headline(
    *,
    period: str,
    window: str,
    start_open: Decimal,
    end_open: Decimal,
    net_change: Decimal,
    bucket_totals: dict[str, Decimal],
    window_phrase: str | None = None,
) -> str:
    phrase = window_phrase or WINDOW_PHRASES[window]
    if start_open == 0 and end_open == 0:
        return f"No open {period} pipeline recorded {phrase}."
    if net_change == 0 and all(bucket_totals[k] == 0 for k in MOVEMENT_BUCKETS):
        return f"No open {period} pipeline movement {phrase} ({_money(end_open)})."
    top_key = max(
        (k for k in MOVEMENT_BUCKETS if bucket_totals[k] != 0),
        key=lambda k: (abs(bucket_totals[k]), -DRIVER_PRIORITY.index(k)),
    )
    top_amount = abs(bucket_totals[top_key])
    driver = f"{_money(top_amount)} {DRIVER_PHRASES[top_key]}"
    if net_change > 0:
        return f"{period} open pipeline grew {_money(net_change)} {phrase} — {driver}."
    if net_change < 0:
        return f"{period} open pipeline fell {_money(abs(net_change))} {phrase} — {driver}."
    return f"{period} open pipeline held steady {phrase} — {driver}."


def open_pipeline_summary(
    deals,
    *,
    period: str,
    pipeline_id: str,
    periods: dict | None = None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[Decimal, int]:
    """Compute exact open-pipeline total and count for a quarter and pipeline."""
    q_start, q_end = (
        periods[period]
        if periods and period in periods
        else period_bounds(period, fy_start_month=fy_start_month)
    )
    total = Decimal(0)
    count = 0
    for raw in deals:
        deal = _normalize_deal(raw, pipeline_id=pipeline_id)
        if not deal["in_pipeline"] or not _is_open_stage(deal["dealstage"]):
            continue
        if deal["closedate"] is None or not (q_start <= deal["closedate"] <= q_end):
            continue
        if deal["amount"] is None:
            continue
        total += deal["amount"]
        count += 1
    return total, count


def unavailable_window(
    *,
    period: str,
    window: str,
    start_day: date,
    end_day: date,
    reason: str,
    from_day: date | None = None,
    label: str | None = None,
    start_boundary: dict | None = None,
    end_boundary: dict | None = None,
    syncing: bool = False,
    current_open: Decimal | None = None,
    current_open_count: int | None = None,
    history_starts_date: str | None = None,
) -> dict:
    headline = (
        f"Syncing {period} deal history"
        if syncing
        else f"{period} pipeline movement unavailable"
    )
    effective_from = from_day if from_day is not None else min(start_day + timedelta(days=1), end_day)
    out = {
        "window": window,
        "label": label or WINDOW_LABELS[window],
        "period": period,
        "from_date": effective_from.isoformat(),
        "start_date": start_day.isoformat(),
        "end_date": end_day.isoformat(),
        "status": "cannot_compute",
        "reason": reason,
        "history_syncing": bool(syncing),
        "source_basis": "cannot_compute",
        "start_open": None,
        "new": None,
        "pulled_in": None,
        "upsized": None,
        "closed_won": None,
        "slipped": None,
        "closed_lost": None,
        "downsized": None,
        "end_open": None,
        "net_change": None,
        "start_open_count": None,
        "end_open_count": None,
        "current_open": current_open,
        "current_open_count": current_open_count,
        "buckets": [],
        "in_window_closed_summary": {
            "count": 0,
            "won_count": 0,
            "won_amount": Decimal(0),
            "lost_count": 0,
            "lost_amount": Decimal(0),
            "deal_ids": [],
        },
        "excluded_missing_amount": {"start": 0, "end": 0, "start_ids": [], "end_ids": []},
        "start_boundary": start_boundary,
        "end_boundary": end_boundary,
        "headline": headline,
        "lineage": {"by_bucket": {}, "in_window_closed": []},
        "warnings": [],
    }
    if history_starts_date:
        out["history_starts_date"] = history_starts_date
    return out


def compute_movement(
    *,
    start_deals,
    end_deals,
    period: str,
    window: str,
    t_start: datetime,
    t_end: datetime,
    pipeline_id: str,
    portal_id=None,
    created_at_by_id: dict | None = None,
    periods: dict | None = None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    from_day: date | None = None,
    label: str | None = None,
    window_phrase: str | None = None,
) -> dict:
    """Compute one exact full-flow pipeline movement bridge between T_start and T_end."""
    if window not in WINDOW_LABELS:
        raise ValueError("window must be day, yesterday, week, mtd, qtd, or custom")
    q_start, q_end = (
        periods[period]
        if periods and period in periods
        else period_bounds(period, fy_start_month=fy_start_month)
    )
    start_cutoff = instant(t_start)
    end_cutoff = instant(t_end)
    assert start_cutoff is not None and end_cutoff is not None

    start_all = {
        str(d["hubspot_id"]): _normalize_deal(d, pipeline_id=pipeline_id, created_at_by_id=created_at_by_id)
        for d in start_deals
    }
    end_all = {
        str(d["hubspot_id"]): _normalize_deal(d, pipeline_id=pipeline_id, created_at_by_id=created_at_by_id)
        for d in end_deals
    }

    start_open_map: dict[str, dict] = {}
    end_open_map: dict[str, dict] = {}
    excluded_start: list[str] = []
    excluded_end: list[str] = []

    for hubspot_id, deal in sorted(start_all.items()):
        if deal["in_pipeline"] and _is_open_stage(deal["dealstage"]) and deal["closedate"] and q_start <= deal["closedate"] <= q_end:
            if deal["amount"] is None:
                excluded_start.append(hubspot_id)
            else:
                start_open_map[hubspot_id] = deal

    for hubspot_id, deal in sorted(end_all.items()):
        if deal["in_pipeline"] and _is_open_stage(deal["dealstage"]) and deal["closedate"] and q_start <= deal["closedate"] <= q_end:
            if deal["amount"] is None:
                excluded_end.append(hubspot_id)
            else:
                end_open_map[hubspot_id] = deal

    bucket_entries: dict[str, list[dict]] = {key: [] for key, _, _ in BUCKET_SPECS}
    bucket_totals: dict[str, Decimal] = {key: Decimal(0) for key, _, _ in BUCKET_SPECS}
    won_amount_at_end = Decimal(0)
    warnings: set[str] = set()

    for hubspot_id, s_deal in start_open_map.items():
        amt = s_deal["amount"]
        assert amt is not None
        bucket_totals["start_open"] += amt
        bucket_entries["start_open"].append(
            _deal_lineage_entry(
                bucket="start_open",
                impact=amt,
                start_deal=s_deal,
                end_deal=end_all.get(hubspot_id),
                portal_id=portal_id,
            )
        )

    for hubspot_id, e_deal in end_open_map.items():
        amt = e_deal["amount"]
        assert amt is not None
        bucket_totals["end_open"] += amt
        bucket_entries["end_open"].append(
            _deal_lineage_entry(
                bucket="end_open",
                impact=amt,
                start_deal=start_all.get(hubspot_id),
                end_deal=e_deal,
                portal_id=portal_id,
            )
        )

    # E \ S -> new or pulled_in
    for hubspot_id in sorted(set(end_open_map) - set(start_open_map)):
        e_deal = end_open_map[hubspot_id]
        s_deal = start_all.get(hubspot_id)
        amt = e_deal["amount"]
        assert amt is not None
        if e_deal["createdate"] is not None and e_deal["createdate"] > start_cutoff:
            bucket = "new"
            note = "Created during window"
        else:
            bucket = "pulled_in"
            if e_deal["createdate"] is None:
                warnings.add("Deals without a recorded creation date are classified as pulled in rather than new.")
            if s_deal and not s_deal["in_pipeline"]:
                note = "Moved into pipeline"
            elif s_deal and _is_closed_stage(s_deal["dealstage"]):
                note = f"Reopened from {s_deal['dealstage']}"
            elif s_deal and s_deal["closedate"] and not (q_start <= s_deal["closedate"] <= q_end):
                note = f"Close date moved into {period}"
            else:
                note = f"Entered {period} open pipeline"
        bucket_totals[bucket] += amt
        bucket_entries[bucket].append(
            _deal_lineage_entry(
                bucket=bucket,
                impact=amt,
                start_deal=s_deal,
                end_deal=e_deal,
                portal_id=portal_id,
                change_note=note,
            )
        )

    # S & E -> upsized, downsized, or unchanged
    for hubspot_id in sorted(set(start_open_map) & set(end_open_map)):
        s_deal = start_open_map[hubspot_id]
        e_deal = end_open_map[hubspot_id]
        assert s_deal["amount"] is not None and e_deal["amount"] is not None
        diff = e_deal["amount"] - s_deal["amount"]
        if diff > 0:
            bucket_totals["upsized"] += diff
            bucket_entries["upsized"].append(
                _deal_lineage_entry(
                    bucket="upsized",
                    impact=diff,
                    start_deal=s_deal,
                    end_deal=e_deal,
                    portal_id=portal_id,
                    change_note="Amount increased",
                )
            )
        elif diff < 0:
            shrink = -diff
            bucket_totals["downsized"] += shrink
            bucket_entries["downsized"].append(
                _deal_lineage_entry(
                    bucket="downsized",
                    impact=diff,
                    start_deal=s_deal,
                    end_deal=e_deal,
                    portal_id=portal_id,
                    change_note="Amount decreased",
                )
            )

    # S \ E -> closed_won, closed_lost, or slipped (pre-close amount deltas go to upsized/downsized)
    for hubspot_id in sorted(set(start_open_map) - set(end_open_map)):
        s_deal = start_open_map[hubspot_id]
        e_deal = end_all.get(hubspot_id)
        s_amt = s_deal["amount"]
        assert s_amt is not None
        won_in_quarter = (
            e_deal is not None
            and e_deal["in_pipeline"]
            and _is_closed_won_stage(e_deal["dealstage"])
            and (e_deal["closedate"] is None or q_start <= e_deal["closedate"] <= q_end)
        )
        lost_in_pipeline = (
            e_deal is not None
            and e_deal["in_pipeline"]
            and _is_closed_lost_stage(e_deal["dealstage"])
        )
        if won_in_quarter or lost_in_pipeline:
            assert e_deal is not None
            bucket = "closed_won" if won_in_quarter else "closed_lost"
            e_amt = e_deal["amount"] if e_deal["amount"] is not None else s_amt
            diff = e_amt - s_amt
            if diff > 0:
                bucket_totals["upsized"] += diff
                bucket_entries["upsized"].append(
                    _deal_lineage_entry(
                        bucket="upsized",
                        impact=diff,
                        start_deal=s_deal,
                        end_deal=e_deal,
                        portal_id=portal_id,
                        change_note=(
                            f"Amount increased before closing {'won' if won_in_quarter else 'lost'} "
                            f"({_money(s_amt)} → {_money(e_amt)})"
                        ),
                    )
                )
            elif diff < 0:
                shrink = -diff
                bucket_totals["downsized"] += shrink
                bucket_entries["downsized"].append(
                    _deal_lineage_entry(
                        bucket="downsized",
                        impact=diff,
                        start_deal=s_deal,
                        end_deal=e_deal,
                        portal_id=portal_id,
                        change_note=(
                            f"Amount decreased before closing {'won' if won_in_quarter else 'lost'} "
                            f"({_money(s_amt)} → {_money(e_amt)})"
                        ),
                    )
                )
            if won_in_quarter:
                won_amount_at_end += e_amt
                note = f"Closed won at {_money(e_amt)}" if e_amt != s_amt else "Closed won"
            else:
                note = f"Closed lost at {_money(e_amt)}" if e_amt != s_amt else "Closed lost"
            bucket_totals[bucket] += e_amt
            bucket_entries[bucket].append(
                _deal_lineage_entry(
                    bucket=bucket,
                    impact=-e_amt,
                    start_deal=s_deal,
                    end_deal=e_deal,
                    portal_id=portal_id,
                    change_note=note,
                )
            )
        else:
            if (
                e_deal is not None
                and e_deal["in_pipeline"]
                and _is_closed_won_stage(e_deal["dealstage"])
                and e_deal["closedate"] is not None
                and not (q_start <= e_deal["closedate"] <= q_end)
            ):
                note = f"Closed won outside {period} ({e_deal['closedate'].isoformat()})"
            elif e_deal is None or not e_deal["in_pipeline"]:
                note = "Moved to another pipeline"
            elif e_deal["closedate"] is None:
                note = "Close date cleared"
            elif e_deal["closedate"] > q_end:
                note = f"Close date pushed to {e_deal['closedate'].isoformat()}"
            elif e_deal["closedate"] < q_start:
                note = f"Close date moved before {period}"
            elif e_deal["amount"] is None:
                note = "Amount cleared"
            else:
                note = f"Left {period} open pipeline"
            bucket_totals["slipped"] += s_amt
            bucket_entries["slipped"].append(
                _deal_lineage_entry(
                    bucket="slipped",
                    impact=-s_amt,
                    start_deal=s_deal,
                    end_deal=e_deal,
                    portal_id=portal_id,
                    change_note=note,
                )
            )

    # Full-flow in-window closed deals (outside S and E):
    # Deals created or pulled into Q during the window and already closed won/lost by T_end
    # are booked symmetrically (+New/+Pulled in and -Closed won/-Closed lost) so the bridge
    # reconciles to the exact cent AND QTD Closed won ties out to actual QTD bookings.
    fast_won_count = 0
    fast_won_amount = Decimal(0)
    fast_lost_count = 0
    fast_lost_amount = Decimal(0)
    fast_entries: list[dict] = []
    for hubspot_id, e_deal in sorted(end_all.items()):
        if hubspot_id in start_open_map or hubspot_id in end_open_map:
            continue
        if not e_deal["in_pipeline"] or not _is_closed_stage(e_deal["dealstage"]):
            continue
        if e_deal["closedate"] is None or not (q_start <= e_deal["closedate"] <= q_end):
            continue
        s_deal = start_all.get(hubspot_id)
        if (
            s_deal is not None
            and s_deal["in_pipeline"]
            and _is_closed_stage(s_deal["dealstage"])
            and _is_closed_won_stage(s_deal["dealstage"]) == _is_closed_won_stage(e_deal["dealstage"])
            and s_deal["closedate"] is not None
            and q_start <= s_deal["closedate"] <= q_end
        ):
            # Already in this closed state inside Q at T_start -> did not close during window.
            continue
        if e_deal["amount"] is None:
            excluded_end.append(hubspot_id)
            continue
        is_new = e_deal["createdate"] is not None and e_deal["createdate"] > start_cutoff
        if s_deal is None and not is_new and e_deal["closedate"] <= workspace_date(start_cutoff):
            # Pre-existing deal absent from start_book whose close date is on or before T_start
            # (e.g., closed before partial history started) — did not close during this window.
            continue
        e_amt = e_deal["amount"]
        inflow_bucket = "new" if is_new else "pulled_in"
        if not is_new and e_deal["createdate"] is None:
            warnings.add("Deals without a recorded creation date are classified as pulled in rather than new.")
        is_won = _is_closed_won_stage(e_deal["dealstage"])
        outflow_bucket = "closed_won" if is_won else "closed_lost"
        verb = "closed won" if is_won else "closed lost"
        if is_new:
            note = f"Created & {verb} in window"
        elif s_deal and not s_deal["in_pipeline"]:
            note = f"Moved into pipeline & {verb}"
        elif s_deal and _is_closed_stage(s_deal["dealstage"]):
            note = f"Reopened from {s_deal['dealstage']} & {verb}"
        elif s_deal and s_deal["closedate"] and not (q_start <= s_deal["closedate"] <= q_end):
            note = f"Pulled into {period} & {verb}"
        else:
            note = f"Pulled in & {verb}"
        bucket_totals[inflow_bucket] += e_amt
        bucket_entries[inflow_bucket].append(
            _deal_lineage_entry(
                bucket=inflow_bucket,
                impact=e_amt,
                start_deal=s_deal,
                end_deal=e_deal,
                portal_id=portal_id,
                change_note=note,
            )
        )
        bucket_totals[outflow_bucket] += e_amt
        bucket_entries[outflow_bucket].append(
            _deal_lineage_entry(
                bucket=outflow_bucket,
                impact=-e_amt,
                start_deal=s_deal,
                end_deal=e_deal,
                portal_id=portal_id,
                change_note=note,
            )
        )
        if is_won:
            won_amount_at_end += e_amt
            fast_won_count += 1
            fast_won_amount += e_amt
        else:
            fast_lost_count += 1
            fast_lost_amount += e_amt
        fast_entries.append(
            _deal_lineage_entry(
                bucket="in_window_closed",
                impact=e_amt if is_won else -e_amt,
                start_deal=s_deal,
                end_deal=e_deal,
                portal_id=portal_id,
                change_note=note,
            )
        )
    fast_entries.sort(key=lambda r: (-abs(r["impact"]), r["hubspot_id"]))

    # Exact accounting identity check — exact Decimal, zero tolerance.
    reconciled_end = (
        bucket_totals["start_open"]
        + bucket_totals["new"]
        + bucket_totals["pulled_in"]
        + bucket_totals["upsized"]
        - bucket_totals["closed_won"]
        - bucket_totals["slipped"]
        - bucket_totals["closed_lost"]
        - bucket_totals["downsized"]
    )
    if reconciled_end != bucket_totals["end_open"]:
        raise AssertionError(f"Bridge failed to reconcile: {reconciled_end} != {bucket_totals['end_open']}")

    # Build ordered waterfall buckets with running cumulative coordinates.
    buckets: list[dict] = []
    running = Decimal(0)
    for key, b_label, kind in BUCKET_SPECS:
        entries = sorted(bucket_entries[key], key=lambda r: (-abs(r["impact"]), r["hubspot_id"]))
        bucket_entries[key] = entries
        amount = bucket_totals[key]
        if kind == "total":
            signed = amount
            r_start = Decimal(0)
            r_end = amount
            if key == "start_open":
                running = amount
        elif kind == "inflow":
            signed = amount
            r_start = running
            r_end = running + amount
            running = r_end
        else:
            signed = -amount
            r_start = running
            r_end = running - amount
            running = r_end
        bucket_obj = {
            "key": key,
            "label": b_label,
            "kind": kind,
            "amount": amount,
            "signed_amount": signed,
            "count": len(entries),
            "running_start": r_start,
            "running_end": r_end,
            "deal_ids": [e["hubspot_id"] for e in entries],
        }
        if key == "closed_won":
            bucket_obj["won_amount_at_end"] = won_amount_at_end
        buckets.append(bucket_obj)

    if excluded_start or excluded_end:
        warnings.add(
            f"Deals without a valid amount are excluded from pipeline sums (start: {len(excluded_start)}, end: {len(excluded_end)})."
        )

    start_date_val = workspace_date(start_cutoff)
    end_date_val = workspace_date(end_cutoff)
    effective_from = from_day if from_day is not None else min(start_date_val + timedelta(days=1), end_date_val)
    effective_phrase = (
        window_phrase
        if window_phrase is not None
        else custom_window_phrase(effective_from, end_date_val)
        if window == "custom"
        else WINDOW_PHRASES[window]
    )
    effective_label = (
        label
        if label is not None
        else format_date_range(effective_from, end_date_val)
        if window == "custom"
        else WINDOW_LABELS[window]
    )

    net_change = bucket_totals["end_open"] - bucket_totals["start_open"]
    headline = format_headline(
        period=period,
        window=window,
        start_open=bucket_totals["start_open"],
        end_open=bucket_totals["end_open"],
        net_change=net_change,
        bucket_totals=bucket_totals,
        window_phrase=effective_phrase,
    )

    return {
        "window": window,
        "label": effective_label,
        "period": period,
        "from_date": effective_from.isoformat(),
        "start_date": start_date_val.isoformat(),
        "end_date": end_date_val.isoformat(),
        "t_start": start_cutoff.astimezone(active_workspace_zone()).isoformat(),
        "t_end": end_cutoff.astimezone(active_workspace_zone()).isoformat(),
        "status": "ok",
        "reason": None,
        "start_open": bucket_totals["start_open"],
        "new": bucket_totals["new"],
        "pulled_in": bucket_totals["pulled_in"],
        "upsized": bucket_totals["upsized"],
        "closed_won": bucket_totals["closed_won"],
        "slipped": bucket_totals["slipped"],
        "closed_lost": bucket_totals["closed_lost"],
        "downsized": bucket_totals["downsized"],
        "end_open": bucket_totals["end_open"],
        "net_change": net_change,
        "start_open_count": len(start_open_map),
        "end_open_count": len(end_open_map),
        "won_amount_at_end": won_amount_at_end,
        "buckets": buckets,
        "in_window_closed_summary": {
            "count": fast_won_count + fast_lost_count,
            "won_count": fast_won_count,
            "won_amount": fast_won_amount,
            "lost_count": fast_lost_count,
            "lost_amount": fast_lost_amount,
            "deal_ids": [e["hubspot_id"] for e in fast_entries],
        },
        "excluded_missing_amount": {
            "start": len(excluded_start),
            "end": len(excluded_end),
            "start_ids": excluded_start,
            "end_ids": excluded_end,
        },
        "headline": headline,
        "lineage": {
            "by_bucket": bucket_entries,
            "in_window_closed": fast_entries,
        },
        "warnings": sorted(warnings),
    }
