"""Pure server-side dynamic Q+1 forward pipeline coverage engine.

Computes horizon-aware forward bookings projections, dynamic required pipeline
coverage, incremental weekly creation targets above current pace, and Empirical
Bayes stage + slip-count calibration with exact Decimal arithmetic and zero DB,
network, or external ML dependencies.

Degrades honestly across three tiers:
  - ``full_dynamic`` (Tier A): >=2 clean completed quarters of point-in-time
    history within the truncation threshold, >=min_cohort_deals cohort size,
    and positive target goal.
  - ``cycle_adjusted`` (Tier B): Day-1 / syncing / truncated / <2 quarters of
    point-in-time history, calibrated from closed deals' uncensored cycle-time
    win curve F_win(u); slip-in defaults to $0 unless explicitly overridden.
  - ``cannot_compute`` (Tier C): Missing/non-positive goal or fewer than
    min_cohort_deals historical closed deals.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median
from urllib.parse import quote

from forkops_core.time import active_workspace_zone

from . import formatters as fmt
from .calendar import (
    DEFAULT_FY_START_MONTH,
    horizon_date_for_quarter,
    horizon_offset,
    period_bounds,
    shift_period,
    trailing_completed_quarters,
    validate_fy_start_month,
)
from .history import PROPERTIES, cutoff_for, disclosure, instant
from .overview import verdict_for
from .pacing import workspace_date

CITATION = "sales_analytics@v1:forward_coverage"
CLOSED_WON = "Closed won"
CLOSED_LOST = "Closed lost"
CLOSED_STAGES = frozenset({CLOSED_WON, CLOSED_LOST})

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)
SEVEN = Decimal(7)

SLIP_BUCKETS = (
    ("fresh", "Fresh (0 pushes)"),
    ("slipped_once", "Slipped once (1 push)"),
    ("multi_slipped", "Multi-slipped (2+ pushes)"),
)
SLIP_BUCKET_LABELS = dict(SLIP_BUCKETS)
SLIP_MULT_MIN = Decimal("0.15")
SLIP_MULT_MAX = Decimal("1.25")

KERNEL_CALIBRATION_MIN = Decimal("0.40")
KERNEL_CALIBRATION_MAX = Decimal("2.50")

VALID_STRATIFICATIONS = frozenset({"stage_and_slip", "stage_only", "portfolio"})
VALID_TARGET_MODES = frozenset({"dynamic_bridge", "horizon_stlq", "static_multiple"})

DEFAULT_FORWARD_COVERAGE_CONFIG = {
    "lookback_quarters": 4,
    "creation_run_rate_weeks": 8,
    "include_slip_in": True,
    "include_pull_in": True,
    "include_create_and_close": True,
    "stratification": "stage_and_slip",
    "stage_prior_strength": 5,
    "slip_prior_strength": 5,
    "min_cohort_deals": 5,
    "max_truncation_share": Decimal("0.15"),
    "creation_cutoff_ratio": Decimal("0.25"),
    "on_track_pct": Decimal("95.0"),
    "watch_pct": Decimal("85.0"),
    "dated_conversion_override": None,
    "slip_in_rate_override": None,
    "slipped_conversion_override": None,
    "create_and_close_share_override": None,
    "baseline_weekly_creation_override": None,
    "target_mode": "dynamic_bridge",
    "static_multiple": Decimal("3.0"),
}


def _decimal(value) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _require_int(name: str, value, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _require_bool(name: str, value) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _require_decimal(
    name: str,
    value,
    *,
    minimum: Decimal | None = None,
    maximum: Decimal | None = None,
    exclusive_min: bool = False,
) -> Decimal:
    parsed = _decimal(value)
    if parsed is None:
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None:
        if (exclusive_min and parsed <= minimum) or (not exclusive_min and parsed < minimum):
            op = ">" if exclusive_min else ">="
            raise ValueError(f"{name} must be {op} {minimum}")
    if maximum is not None and parsed > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return parsed


def validate_forward_coverage_config(raw) -> dict:
    """Validate and normalize forward_coverage configuration overrides."""
    if raw is None:
        return dict(DEFAULT_FORWARD_COVERAGE_CONFIG)
    if not isinstance(raw, dict):
        raise ValueError("forward_coverage config must be a dict")
    unknown = sorted(set(raw) - set(DEFAULT_FORWARD_COVERAGE_CONFIG))
    if unknown:
        raise ValueError(f"Unknown forward_coverage config keys: {', '.join(unknown)}")
    merged = dict(DEFAULT_FORWARD_COVERAGE_CONFIG)
    merged.update(raw)

    out = {
        "lookback_quarters": _require_int(
            "lookback_quarters", merged["lookback_quarters"], minimum=1, maximum=12
        ),
        "creation_run_rate_weeks": _require_int(
            "creation_run_rate_weeks", merged["creation_run_rate_weeks"], minimum=1, maximum=52
        ),
        "include_slip_in": _require_bool("include_slip_in", merged["include_slip_in"]),
        "include_pull_in": _require_bool("include_pull_in", merged["include_pull_in"]),
        "include_create_and_close": _require_bool(
            "include_create_and_close", merged["include_create_and_close"]
        ),
        "stage_prior_strength": _require_int(
            "stage_prior_strength", merged["stage_prior_strength"], minimum=0, maximum=100
        ),
        "slip_prior_strength": _require_int(
            "slip_prior_strength", merged["slip_prior_strength"], minimum=0, maximum=100
        ),
        "min_cohort_deals": _require_int(
            "min_cohort_deals", merged["min_cohort_deals"], minimum=1, maximum=100
        ),
        "max_truncation_share": _require_decimal(
            "max_truncation_share", merged["max_truncation_share"], minimum=ZERO, maximum=ONE
        ),
        "creation_cutoff_ratio": _require_decimal(
            "creation_cutoff_ratio",
            merged["creation_cutoff_ratio"],
            minimum=ZERO,
            maximum=ONE,
            exclusive_min=True,
        ),
        "on_track_pct": _require_decimal(
            "on_track_pct",
            merged["on_track_pct"],
            minimum=ZERO,
            maximum=Decimal("200"),
            exclusive_min=True,
        ),
        "watch_pct": _require_decimal(
            "watch_pct", merged["watch_pct"], minimum=ZERO, maximum=Decimal("200")
        ),
        "static_multiple": _require_decimal(
            "static_multiple",
            merged["static_multiple"],
            minimum=ZERO,
            maximum=Decimal("50"),
            exclusive_min=True,
        ),
    }
    if out["watch_pct"] > out["on_track_pct"]:
        raise ValueError("watch_pct cannot exceed on_track_pct")

    strat = merged["stratification"]
    if not isinstance(strat, str) or strat not in VALID_STRATIFICATIONS:
        raise ValueError(
            f"stratification must be one of {sorted(VALID_STRATIFICATIONS)}"
        )
    out["stratification"] = strat

    mode = merged["target_mode"]
    if not isinstance(mode, str) or mode not in VALID_TARGET_MODES:
        raise ValueError(f"target_mode must be one of {sorted(VALID_TARGET_MODES)}")
    out["target_mode"] = mode

    for rate_key in (
        "dated_conversion_override",
        "slip_in_rate_override",
        "slipped_conversion_override",
        "create_and_close_share_override",
    ):
        val = merged[rate_key]
        out[rate_key] = (
            None
            if val is None
            else _require_decimal(rate_key, val, minimum=ZERO, maximum=ONE)
        )

    base_override = merged["baseline_weekly_creation_override"]
    out["baseline_weekly_creation_override"] = (
        None
        if base_override is None
        else _require_decimal(
            "baseline_weekly_creation_override", base_override, minimum=ZERO
        )
    )
    return out


def _as_day(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return workspace_date(value)
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) == 10:
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    stamp = instant(text)
    return workspace_date(stamp) if stamp else None


def _deal_url(portal_id, hubspot_id: str) -> str | None:
    if portal_id is None or not str(portal_id).isdigit():
        return None
    return f"https://app.hubspot.com/contacts/{portal_id}/record/0-3/{quote(hubspot_id, safe='')}"


def _in_pipeline(deal: dict, pipeline_id: str) -> bool:
    if "pipeline_id" not in deal:
        return True
    return deal.get("pipeline_id") == pipeline_id


def _is_open_stage(stage: str | None) -> bool:
    return bool(stage) and stage not in CLOSED_STAGES


def _deal_amount(deal: dict) -> Decimal | None:
    if "amount" in deal and deal["amount"] is not None:
        return _decimal(deal["amount"])
    if deal.get("source_basis") == "reconstructed":
        return None
    rev = deal.get("revenue_fields")
    if isinstance(rev, dict) and "amount" in rev:
        return _decimal(rev.get("amount"))
    return None


def _short_period(period: str) -> str:
    parts = str(period or "").split()
    if len(parts) == 2 and parts[0].startswith("FY"):
        return parts[1]
    return str(period or "")


def _quarter_ordinal(day_val: date, fy_start_month: int) -> int:
    fy_start_year = day_val.year if day_val.month >= fy_start_month else day_val.year - 1
    q_idx = ((day_val.month - fy_start_month) % 12) // 3
    return fy_start_year * 4 + q_idx


def slip_bucket_for(push_count: int | None) -> str:
    n = int(push_count or 0)
    if n <= 0:
        return "fresh"
    if n == 1:
        return "slipped_once"
    return "multi_slipped"


def _normalize_deal(deal: dict, *, pipeline_id: str) -> dict:
    if deal.get("_normalized") and deal.get("pipeline_id") == pipeline_id:
        return deal
    hubspot_id = str(deal["hubspot_id"])
    raw_created = deal.get("createdate")
    created_day = (
        deal["created_day"]
        if isinstance(deal.get("created_day"), date) and not isinstance(deal.get("created_day"), datetime)
        else _as_day(raw_created)
    )
    if isinstance(raw_created, str) and len(raw_created.strip()) == 10 and created_day is not None:
        created_inst = instant(created_day)
    else:
        created_inst = instant(raw_created)
    closed_day = _as_day(deal.get("closedate"))
    push_raw = deal.get("quarter_push_count")
    push_count = int(push_raw) if isinstance(push_raw, int) and not isinstance(push_raw, bool) and push_raw >= 0 else 0
    return {
        "_normalized": True,
        "hubspot_id": hubspot_id,
        "name": deal.get("dealname") or deal.get("name") or hubspot_id,
        "amount": _deal_amount(deal),
        "dealstage": deal.get("dealstage") or None,
        "closedate": closed_day,
        "createdate": created_inst,
        "created_day": created_day,
        "in_pipeline": _in_pipeline(deal, pipeline_id),
        "pipeline_id": deal.get("pipeline_id") if "pipeline_id" in deal else pipeline_id,
        "owner_email": (deal.get("owner_email") or "").lower() or None,
        "source_basis": deal.get("source_basis"),
        "truncated_properties": list(deal.get("truncated_properties") or []),
        "quarter_push_count": push_count,
    }


def _group_history_rows(history_rows) -> dict[tuple[str, str], list[tuple[datetime, object]]]:
    """Group revisions by (hubspot_id, property_name) sorted stably ascending by observed_at."""
    grouped: dict[tuple[str, str], list[tuple[datetime, object]]] = defaultdict(list)
    needs_sort: set[tuple[str, str]] = set()
    prop_set = frozenset(PROPERTIES)
    for row in history_rows or ():
        prop = row.get("property_name")
        if prop not in prop_set:
            continue
        stamp = instant(row.get("observed_at"))
        if stamp is None:
            continue
        key = (str(row["hubspot_id"]), prop)
        bucket = grouped[key]
        if bucket and stamp < bucket[-1][0]:
            needs_sort.add(key)
        bucket.append((stamp, row.get("value")))
    for key in needs_sort:
        grouped[key].sort(key=lambda item: item[0])
    return grouped


def _push_counts_by_deal_at_cutoffs(
    closedate_revs_by_deal: dict[str, list[tuple[datetime, object]]],
    ordered_cutoffs: list[datetime],
    *,
    fy_start_month: int,
) -> dict[str, list[int]]:
    """Single forward sweep computing quarter_push_count per deal across sorted cutoffs."""
    result: dict[str, list[int]] = {}
    num_t = len(ordered_cutoffs)
    for deal_id, revs in closedate_revs_by_deal.items():
        counts = [0] * num_t
        idx = 0
        n_revs = len(revs)
        last_q_ord: int | None = None
        pushes = 0
        for ti, cutoff in enumerate(ordered_cutoffs):
            while idx < n_revs and revs[idx][0] <= cutoff:
                raw_val = revs[idx][1]
                closed_dt = instant(raw_val)
                if closed_dt is not None:
                    q_ord = _quarter_ordinal(workspace_date(closed_dt), fy_start_month)
                    if last_q_ord is not None and q_ord > last_q_ord:
                        pushes += 1
                    last_q_ord = q_ord
                idx += 1
            counts[ti] = pushes
        result[deal_id] = counts
    return result


def attach_quarter_push_counts(
    deals,
    history_rows,
    as_of: date | datetime,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> list[dict]:
    """Attach `quarter_push_count` as of `as_of` onto shallow copies of `deals`."""
    fy_m = validate_fy_start_month(fy_start_month)
    cutoff = cutoff_for(as_of)
    grouped = _group_history_rows(history_rows)
    closedate_by_deal = {
        deal_id: revs
        for (deal_id, prop), revs in grouped.items()
        if prop == "closedate"
    }
    push_map = _push_counts_by_deal_at_cutoffs(
        closedate_by_deal, [cutoff], fy_start_month=fy_m
    )
    out: list[dict] = []
    for deal in deals:
        copied = dict(deal)
        hid = str(deal["hubspot_id"])
        if hid in push_map:
            copied["quarter_push_count"] = push_map[hid][0]
        elif (
            not history_rows
            and isinstance(deal.get("quarter_push_count"), int)
            and not isinstance(deal.get("quarter_push_count"), bool)
            and deal["quarter_push_count"] >= 0
        ):
            copied["quarter_push_count"] = deal["quarter_push_count"]
        else:
            copied["quarter_push_count"] = 0
        out.append(copied)
    return out


def reconstruct_books_at_dates(
    *,
    deals,
    history_rows,
    metadata,
    reps,
    stage_map,
    pipeline_id: str,
    timestamps,
    snapshot_books_by_day: dict | None = None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> dict[date, dict]:
    """Single-pass O(R + D*T) point-in-time book reconstruction with exact parity.

    Matches `reconstruct_deals_as_of` for every property, warning, truncation
    flag, and disclosure while preferring `snapshot_books_by_day[day]` whenever
    available and attaching `quarter_push_count` onto every deal.
    """
    fy_m = validate_fy_start_month(fy_start_month)
    if not timestamps:
        return {}

    target_by_day: dict[date, datetime] = {}
    for ts in timestamps:
        day_key = workspace_date(ts) if isinstance(ts, datetime) else ts
        target_by_day[day_key] = cutoff_for(ts)

    ordered_all = sorted(target_by_day.items(), key=lambda item: (item[1], item[0]))
    all_cutoffs = [c for _, c in ordered_all]

    grouped = _group_history_rows(history_rows)
    closedate_by_deal = {
        deal_id: revs
        for (deal_id, prop), revs in grouped.items()
        if prop == "closedate"
    }
    push_counts_all = _push_counts_by_deal_at_cutoffs(
        closedate_by_deal, all_cutoffs, fy_start_month=fy_m
    )

    snap_map = snapshot_books_by_day or {}
    books: dict[date, dict] = {}
    reconstruct_indices: list[tuple[int, date, datetime]] = []

    for all_idx, (day_key, cutoff) in enumerate(ordered_all):
        snap_book = snap_map.get(day_key)
        if snap_book is None:
            snap_book = snap_map.get(day_key.isoformat())
        if snap_book is not None:
            raw_deals = snap_book["deals"] if isinstance(snap_book, dict) else list(snap_book)
            enriched = []
            for d in raw_deals:
                copied = dict(d)
                hid = str(d["hubspot_id"])
                if hid in push_counts_all:
                    copied["quarter_push_count"] = push_counts_all[hid][all_idx]
                elif (
                    isinstance(d.get("quarter_push_count"), int)
                    and not isinstance(d.get("quarter_push_count"), bool)
                    and d["quarter_push_count"] >= 0
                ):
                    copied["quarter_push_count"] = d["quarter_push_count"]
                else:
                    copied["quarter_push_count"] = 0
                enriched.append(copied)
            if isinstance(snap_book, dict):
                book_copy = dict(snap_book)
                book_copy["deals"] = enriched
                book_copy.setdefault("source_basis", "snapshot")
                book_copy.setdefault("warnings", [])
                book_copy.setdefault("truncated_ids", set())
                books[day_key] = book_copy
            else:
                books[day_key] = {
                    "deals": enriched,
                    "source_basis": "snapshot",
                    "warnings": [],
                    "truncated_ids": set(),
                }
        else:
            reconstruct_indices.append((all_idx, day_key, cutoff))

    if not reconstruct_indices:
        return books

    meta = {(str(m["hubspot_id"]), m["property_name"]): m for m in (metadata or ())}
    owners = {
        str(oid): r["email"].lower()
        for r in (reps or ())
        for oid in [r.get("hubspot_owner_id"), *(r.get("hubspot_owner_ids") or [])]
        if oid
    }

    num_rec = len(reconstruct_indices)
    reconstructed_by_t: list[list[dict]] = [[] for _ in range(num_rec)]
    evaluated_by_t: list[set[str]] = [set() for _ in range(num_rec)]
    truncated_by_t: list[set[str]] = [set() for _ in range(num_rec)]
    missing_by_t: list[set[str]] = [set() for _ in range(num_rec)]
    warnings_by_t: list[set[str]] = [set() for _ in range(num_rec)]

    sorted_deals = sorted(deals or (), key=lambda d: str(d["hubspot_id"]))
    for deal in sorted_deals:
        deal_id = str(deal["hubspot_id"])
        created = next(
            (
                instant(meta[deal_id, p].get("deal_created_at"))
                for p in PROPERTIES
                if (deal_id, p) in meta and meta[deal_id, p].get("deal_created_at")
            ),
            None,
        )
        if created is None:
            for ti in range(num_rec):
                missing_by_t[ti].add(deal_id)
            continue

        # Prepare per-property forward cursors for this deal.
        prop_revs = {p: grouped.get((deal_id, p), ()) for p in PROPERTIES}
        prop_idx = {p: 0 for p in PROPERTIES}
        prop_cur: dict[str, tuple[datetime, object] | None] = {p: None for p in PROPERTIES}
        prop_meta = {p: meta.get((deal_id, p), {}) for p in PROPERTIES}
        prop_oldest = {p: instant(prop_meta[p].get("oldest_observed_at")) for p in PROPERTIES}
        prop_capped = {p: bool(prop_meta[p].get("hit_revision_cap")) for p in PROPERTIES}
        deal_pushes = push_counts_all.get(deal_id)

        for ti, (all_idx, _day_key, cutoff) in enumerate(reconstruct_indices):
            if created > cutoff:
                continue
            evaluated_by_t[ti].add(deal_id)

            values: dict[str, object] = {}
            unknown: list[str] = []
            revisions_iso: dict[str, str | None] = {}

            for prop in PROPERTIES:
                revs = prop_revs[prop]
                idx = prop_idx[prop]
                cur = prop_cur[prop]
                n_revs = len(revs)
                while idx < n_revs and revs[idx][0] <= cutoff:
                    if cur is None or revs[idx][0] > cur[0]:
                        cur = revs[idx]
                    idx += 1
                prop_idx[prop] = idx
                prop_cur[prop] = cur

                values[prop] = cur[1] if cur is not None else None
                revisions_iso[prop] = cur[0].isoformat() if cur is not None else None
                oldest = prop_oldest[prop]
                if cur is None and prop_capped[prop] and oldest and oldest > cutoff:
                    unknown.append(prop)
                    truncated_by_t[ti].add(deal_id)

            if values["pipeline"] != pipeline_id:
                continue

            stage_id = values["dealstage"] or None
            stage = stage_map.get(stage_id)
            if stage_id and stage is None:
                warnings_by_t[ti].add(
                    f"Unmapped or archived stage {stage_id}: treated as non-closed open pipeline."
                )
                stage = f"Unmapped stage · {stage_id}"

            amount = None
            raw_amt = values["amount"]
            if raw_amt not in (None, ""):
                try:
                    parsed_amt = Decimal(str(raw_amt))
                    if not parsed_amt.is_finite():
                        raise InvalidOperation
                    amount = parsed_amt
                except InvalidOperation:
                    warnings_by_t[ti].add(
                        "Invalid historical amounts are excluded from amount sums."
                    )
                    amount = None

            raw_close = values["closedate"]
            closed = instant(raw_close)
            if raw_close and closed is None:
                warnings_by_t[ti].add(
                    "Invalid historical close dates are excluded from period sums."
                )

            raw_owner = values["hubspot_owner_id"]
            owner_email = owners.get(str(raw_owner)) if raw_owner is not None else None

            reconstructed_by_t[ti].append(
                {
                    "hubspot_id": deal_id,
                    "dealname": deal.get("dealname"),
                    "createdate": created,
                    "amount": amount,
                    "closedate": closed.astimezone(active_workspace_zone()) if closed else None,
                    "dealstage_id": stage_id,
                    "dealstage": stage,
                    "pipeline_id": values["pipeline"],
                    "owner_id": raw_owner,
                    "owner_email": owner_email,
                    "source_basis": "reconstructed",
                    "property_observed_at": revisions_iso,
                    "truncated_properties": unknown,
                    "quarter_push_count": deal_pushes[all_idx] if deal_pushes else 0,
                }
            )

    for ti, (_all_idx, day_key, _cutoff) in enumerate(reconstruct_indices):
        books[day_key] = {
            "deals": reconstructed_by_t[ti],
            "history_disclosure": disclosure(
                evaluated_by_t[ti], truncated_by_t[ti], missing_by_t[ti]
            ),
            "warnings": sorted(warnings_by_t[ti]),
            "evaluated_ids": evaluated_by_t[ti],
            "truncated_ids": truncated_by_t[ti],
            "missing_createdate_ids": missing_by_t[ti],
        }

    return books


def _lookup_book(historical_books: dict | None, day_val: date):
    if not historical_books:
        return None
    book = historical_books.get(day_val)
    if book is not None:
        return book
    return historical_books.get(day_val.isoformat())


def _book_deals(book) -> list[dict]:
    if book is None:
        return []
    if isinstance(book, dict):
        return list(book.get("deals") or [])
    return list(book)


def _book_truncated_ids(book) -> set[str]:
    if not isinstance(book, dict):
        return set()
    return {str(x) for x in (book.get("truncated_ids") or ())}


def compute_horizon_cohorts(
    *,
    historical_books,
    completed_quarters: list[str],
    signed_offset_days: int,
    pipeline_id: str,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    min_cohort_deals: int = 5,
    stage_prior_strength: int = 5,
    slip_prior_strength: int = 5,
    max_truncation_share: Decimal = Decimal("0.15"),
) -> dict:
    """Compute exact MECE historical cohort bridge & Empirical Bayes stage/slip rates."""
    fy_m = validate_fy_start_month(fy_start_month)
    max_trunc = _require_decimal(
        "max_truncation_share", max_truncation_share, minimum=ZERO, maximum=ONE
    )
    m_stage = Decimal(stage_prior_strength)
    m_slip = Decimal(slip_prior_strength)

    quarter_rows: list[dict] = []
    clean_open_observations: list[dict] = []

    pooled_final_won = ZERO
    pooled_already_won = ZERO
    pooled_dated_open_won = ZERO
    pooled_slipped_in_won = ZERO
    pooled_pulled_in_won = ZERO
    pooled_created_pre_q_won = ZERO
    pooled_created_in_q_won = ZERO

    pooled_target_open_pipe = ZERO
    pooled_prev_q_open_pipe = ZERO
    pooled_slipped_entered_pipe = ZERO
    pooled_other_open_pipe = ZERO
    pooled_created_after_pipe = ZERO

    clean_truncated_won = ZERO
    overall_truncated_won = ZERO
    overall_final_won = ZERO
    clean_quarters_count = 0

    for quarter in completed_quarters:
        q_start, q_end = period_bounds(quarter, fy_start_month=fy_m)
        prev_q = shift_period(quarter, -1, fy_start_month=fy_m)
        prev_q_start, prev_q_end = period_bounds(prev_q, fy_start_month=fy_m)
        t_q = horizon_date_for_quarter(quarter, signed_offset_days, fy_start_month=fy_m)
        t_q_cutoff = cutoff_for(t_q)
        q_end_cutoff = cutoff_for(q_end)

        book_h = _lookup_book(historical_books, t_q)
        book_end = _lookup_book(historical_books, q_end)

        if book_h is None or book_end is None:
            quarter_rows.append(
                {
                    "quarter": quarter,
                    "start": q_start.isoformat(),
                    "end": q_end.isoformat(),
                    "horizon_date": t_q.isoformat(),
                    "clean": False,
                    "exclusion_reason": "Missing historical book at horizon or quarter end",
                    "final_won": None,
                    "target_open_pipe": None,
                    "prev_q_open_pipe": None,
                    "other_open_pipe": None,
                    "already_won": None,
                    "dated_open_won": None,
                    "slipped_in_won": None,
                    "pulled_in_won": None,
                    "created_pre_q_won": None,
                    "created_in_q_won": None,
                    "truncated_won_amount": None,
                    "truncated_won_share": None,
                    "dated_conversion": None,
                    "slip_in_rate": None,
                    "slipped_conversion": None,
                    "slip_in_yield": None,
                    "pull_in_yield": None,
                    "in_q_create_close_share": None,
                    "direct_after_yield": None,
                }
            )
            continue

        h_deals = {
            str(d["hubspot_id"]): _normalize_deal(d, pipeline_id=pipeline_id)
            for d in _book_deals(book_h)
        }
        end_deals = {
            str(d["hubspot_id"]): _normalize_deal(d, pipeline_id=pipeline_id)
            for d in _book_deals(book_end)
        }
        h_truncated_ids = _book_truncated_ids(book_h)

        # Open & already-won books at horizon t_q
        target_open_h: dict[str, dict] = {}
        prev_q_open_h: dict[str, dict] = {}
        other_open_h: dict[str, dict] = {}
        already_won_h_ids: set[str] = set()

        for hid, d in h_deals.items():
            if not d["in_pipeline"]:
                continue
            if d["dealstage"] == CLOSED_WON and d["closedate"] and q_start <= d["closedate"] <= q_end:
                already_won_h_ids.add(hid)
                continue
            if not _is_open_stage(d["dealstage"]) or d["amount"] is None:
                continue
            if d["closedate"] and q_start <= d["closedate"] <= q_end:
                target_open_h[hid] = d
            elif d["closedate"] and prev_q_start <= d["closedate"] <= prev_q_end:
                prev_q_open_h[hid] = d
            else:
                other_open_h[hid] = d

        # Final won deals in quarter q at q_end
        final_won_map: dict[str, dict] = {}
        for hid, d in end_deals.items():
            if (
                d["in_pipeline"]
                and d["dealstage"] == CLOSED_WON
                and d["closedate"] is not None
                and q_start <= d["closedate"] <= q_end
                and d["amount"] is not None
            ):
                final_won_map[hid] = d

        target_open_pipe = sum((d["amount"] for d in target_open_h.values()), ZERO)
        prev_q_open_pipe = sum((d["amount"] for d in prev_q_open_h.values()), ZERO)
        other_open_pipe = sum((d["amount"] for d in other_open_h.values()), ZERO)
        final_won = sum((d["amount"] for d in final_won_map.values()), ZERO)

        # Exact MECE partition of final_won
        already_won = ZERO
        dated_open_won = ZERO
        slipped_in_won = ZERO
        pulled_in_won = ZERO
        created_pre_q_won = ZERO
        created_in_q_won = ZERO
        truncated_won = ZERO

        for hid, end_d in sorted(final_won_map.items()):
            amt = end_d["amount"]
            assert amt is not None
            h_d = h_deals.get(hid)

            # Check truncation of closedate (or excluded pipeline) at horizon t_q
            if h_d is not None and "closedate" in h_d["truncated_properties"]:
                truncated_won += amt
            elif h_d is None and hid in h_truncated_ids and (
                end_d["createdate"] is None or end_d["createdate"] <= t_q_cutoff
            ):
                truncated_won += amt

            if hid in already_won_h_ids:
                already_won += amt
            elif hid in target_open_h:
                dated_open_won += amt
            elif hid in prev_q_open_h:
                slipped_in_won += amt
            elif h_d is not None or end_d["createdate"] is None or end_d["createdate"] <= t_q_cutoff:
                pulled_in_won += amt
            else:
                created_day = end_d["created_day"]
                if created_day is not None and created_day < q_start:
                    created_pre_q_won += amt
                else:
                    created_in_q_won += amt

        partition_sum = (
            already_won
            + dated_open_won
            + slipped_in_won
            + pulled_in_won
            + created_pre_q_won
            + created_in_q_won
        )
        if partition_sum != final_won:
            raise AssertionError(
                f"MECE partition mismatch in {quarter}: {partition_sum} != {final_won}"
            )

        # Slip-in denominator: deals open in q-1 at t_q that entered q (closed in q or still dated >= q_start)
        slipped_entered_pipe = ZERO
        for hid, p_d in prev_q_open_h.items():
            end_d = end_deals.get(hid)
            if (
                end_d is not None
                and end_d["in_pipeline"]
                and end_d["closedate"] is not None
                and end_d["closedate"] >= q_start
            ):
                assert p_d["amount"] is not None
                slipped_entered_pipe += p_d["amount"]

        # Total pipeline created strictly after t_q through q_end
        created_after_pipe = ZERO
        for _hid, end_d in end_deals.items():
            if (
                end_d["in_pipeline"]
                and end_d["amount"] is not None
                and end_d["amount"] > ZERO
                and end_d["createdate"] is not None
                and t_q_cutoff < end_d["createdate"] <= q_end_cutoff
            ):
                created_after_pipe += end_d["amount"]

        truncated_won_share = (truncated_won / final_won) if final_won > ZERO else ZERO
        overall_truncated_won += truncated_won
        overall_final_won += final_won

        exclusion_reason = None
        if not final_won_map and not target_open_h:
            exclusion_reason = "No deals recorded in quarter"
        elif truncated_won_share > max_trunc:
            exclusion_reason = (
                f"Truncated won share {fmt.pct(truncated_won_share * HUNDRED)} "
                f"exceeds {fmt.pct(max_trunc * HUNDRED)} limit"
            )
        is_clean = exclusion_reason is None

        created_after_won = created_pre_q_won + created_in_q_won
        q_dated_conv = (dated_open_won / target_open_pipe) if target_open_pipe > ZERO else None
        q_slip_in_rate = (slipped_entered_pipe / prev_q_open_pipe) if prev_q_open_pipe > ZERO else None
        q_slipped_conv = (slipped_in_won / slipped_entered_pipe) if slipped_entered_pipe > ZERO else None
        q_slip_in_yield = (slipped_in_won / prev_q_open_pipe) if prev_q_open_pipe > ZERO else None
        q_pull_in_yield = (
            min(ONE, pulled_in_won / other_open_pipe) if other_open_pipe > ZERO else None
        )
        q_in_q_cc_share = (created_in_q_won / final_won) if final_won > ZERO else None
        q_direct_after_yield = (
            created_after_won / created_after_pipe if created_after_pipe > ZERO else None
        )

        quarter_rows.append(
            {
                "quarter": quarter,
                "start": q_start.isoformat(),
                "end": q_end.isoformat(),
                "horizon_date": t_q.isoformat(),
                "clean": is_clean,
                "exclusion_reason": exclusion_reason,
                "final_won": final_won,
                "final_won_count": len(final_won_map),
                "target_open_pipe": target_open_pipe,
                "target_open_count": len(target_open_h),
                "prev_q_open_pipe": prev_q_open_pipe,
                "prev_q_open_count": len(prev_q_open_h),
                "other_open_pipe": other_open_pipe,
                "already_won": already_won,
                "dated_open_won": dated_open_won,
                "slipped_in_won": slipped_in_won,
                "pulled_in_won": pulled_in_won,
                "created_pre_q_won": created_pre_q_won,
                "created_in_q_won": created_in_q_won,
                "created_after_pipe": created_after_pipe,
                "truncated_won_amount": truncated_won,
                "truncated_won_share": truncated_won_share,
                "dated_conversion": q_dated_conv,
                "slip_in_rate": q_slip_in_rate,
                "slipped_conversion": q_slipped_conv,
                "slip_in_yield": q_slip_in_yield,
                "pull_in_yield": q_pull_in_yield,
                "in_q_create_close_share": q_in_q_cc_share,
                "direct_after_yield": q_direct_after_yield,
            }
        )

        if is_clean:
            clean_quarters_count += 1
            pooled_final_won += final_won
            pooled_already_won += already_won
            pooled_dated_open_won += dated_open_won
            pooled_slipped_in_won += slipped_in_won
            pooled_pulled_in_won += pulled_in_won
            pooled_created_pre_q_won += created_pre_q_won
            pooled_created_in_q_won += created_in_q_won
            pooled_target_open_pipe += target_open_pipe
            pooled_prev_q_open_pipe += prev_q_open_pipe
            pooled_slipped_entered_pipe += slipped_entered_pipe
            pooled_other_open_pipe += other_open_pipe
            pooled_created_after_pipe += created_after_pipe
            clean_truncated_won += truncated_won

            for hid, h_d in target_open_h.items():
                won_amt = final_won_map[hid]["amount"] if hid in final_won_map else ZERO
                clean_open_observations.append(
                    {
                        "quarter": quarter,
                        "hubspot_id": hid,
                        "stage": h_d["dealstage"] or "Unknown stage",
                        "slip_bucket": slip_bucket_for(h_d["quarter_push_count"]),
                        "open_amount": h_d["amount"],
                        "won_amount": won_amt,
                    }
                )

    # Dollar-pooled portfolio rates across clean quarters
    c_portfolio = (
        pooled_dated_open_won / pooled_target_open_pipe
        if pooled_target_open_pipe > ZERO
        else ZERO
    )
    pooled_slip_in_rate = (
        pooled_slipped_entered_pipe / pooled_prev_q_open_pipe
        if pooled_prev_q_open_pipe > ZERO
        else ZERO
    )
    pooled_slipped_conversion = (
        pooled_slipped_in_won / pooled_slipped_entered_pipe
        if pooled_slipped_entered_pipe > ZERO
        else ZERO
    )
    pooled_slip_in_yield = (
        pooled_slipped_in_won / pooled_prev_q_open_pipe
        if pooled_prev_q_open_pipe > ZERO
        else ZERO
    )
    pooled_pull_in_yield = (
        min(ONE, pooled_pulled_in_won / pooled_other_open_pipe)
        if pooled_other_open_pipe > ZERO
        else ZERO
    )
    pooled_in_q_cc_share = (
        pooled_created_in_q_won / pooled_final_won
        if pooled_final_won > ZERO
        else None
    )
    pooled_created_after_won = pooled_created_pre_q_won + pooled_created_in_q_won
    pooled_direct_after_yield = (
        pooled_created_after_won / pooled_created_after_pipe
        if pooled_created_after_pipe > ZERO
        else None
    )
    clean_truncated_share = (
        clean_truncated_won / pooled_final_won if pooled_final_won > ZERO else ZERO
    )
    overall_truncated_share = (
        overall_truncated_won / overall_final_won if overall_final_won > ZERO else ZERO
    )

    # Empirical Bayes stage conversion calibration
    stage_stats: dict[str, dict] = defaultdict(
        lambda: {"n": 0, "open": ZERO, "won": ZERO}
    )
    for obs in clean_open_observations:
        st = stage_stats[obs["stage"]]
        st["n"] += 1
        st["open"] += obs["open_amount"]
        st["won"] += obs["won_amount"]

    stage_calibration: dict[str, dict] = {}
    for stage, st in sorted(stage_stats.items()):
        n_g = st["n"]
        open_g = st["open"]
        won_g = st["won"]
        c_raw = (won_g / open_g) if open_g > ZERO else None
        if n_g == 0 or c_raw is None:
            c_shrunk = c_portfolio
            basis = "portfolio_fallback"
        else:
            c_shrunk = (Decimal(n_g) * c_raw + m_stage * c_portfolio) / (
                Decimal(n_g) + m_stage
            )
            basis = "empirical_stage" if n_g >= min_cohort_deals else "shrunk_stage"
        stage_calibration[stage] = {
            "stage": stage,
            "historical_deals_n": n_g,
            "historical_open_amount": open_g,
            "historical_won_amount": won_g,
            "raw_conversion": c_raw,
            "shrunk_conversion": c_shrunk,
            "portfolio_conversion": c_portfolio,
            "basis": basis,
        }

    # Empirical Bayes slip-count multiplier calibration (stage-adjusted)
    slip_stats: dict[str, dict] = {
        key: {"n": 0, "open": ZERO, "won": ZERO, "expected_stage": ZERO}
        for key, _ in SLIP_BUCKETS
    }
    for obs in clean_open_observations:
        b = obs["slip_bucket"]
        c_g = stage_calibration[obs["stage"]]["shrunk_conversion"]
        st = slip_stats[b]
        st["n"] += 1
        st["open"] += obs["open_amount"]
        st["won"] += obs["won_amount"]
        st["expected_stage"] += obs["open_amount"] * c_g

    slip_calibration: dict[str, dict] = {}
    for key, label in SLIP_BUCKETS:
        st = slip_stats[key]
        n_b = st["n"]
        exp_b = st["expected_stage"]
        raw_mult = (st["won"] / exp_b) if exp_b > ZERO else None
        if n_b == 0 or raw_mult is None:
            shrunk_mult = ONE
            basis = "neutral_fallback"
        else:
            unclamped = (Decimal(n_b) * raw_mult + m_slip * ONE) / (
                Decimal(n_b) + m_slip
            )
            shrunk_mult = max(SLIP_MULT_MIN, min(SLIP_MULT_MAX, unclamped))
            basis = "empirical_slip" if n_b >= min_cohort_deals else "shrunk_slip"
        slip_calibration[key] = {
            "bucket": key,
            "label": label,
            "historical_deals_n": n_b,
            "historical_open_amount": st["open"],
            "historical_won_amount": st["won"],
            "raw_multiplier": raw_mult,
            "shrunk_multiplier": shrunk_mult,
            "basis": basis,
        }

    return {
        "signed_offset_days": signed_offset_days,
        "completed_quarters": list(completed_quarters),
        "clean_quarters_count": clean_quarters_count,
        "cohort_deals_n": len(clean_open_observations),
        "quarters": quarter_rows,
        "pooled": {
            "final_won": pooled_final_won,
            "already_won": pooled_already_won,
            "dated_open_won": pooled_dated_open_won,
            "slipped_in_won": pooled_slipped_in_won,
            "pulled_in_won": pooled_pulled_in_won,
            "created_pre_q_won": pooled_created_pre_q_won,
            "created_in_q_won": pooled_created_in_q_won,
            "target_open_pipe": pooled_target_open_pipe,
            "prev_q_open_pipe": pooled_prev_q_open_pipe,
            "slipped_entered_pipe": pooled_slipped_entered_pipe,
            "other_open_pipe": pooled_other_open_pipe,
            "created_after_pipe": pooled_created_after_pipe,
        },
        "rates": {
            "dated_conversion": c_portfolio if pooled_target_open_pipe > ZERO else None,
            "slip_in_rate": pooled_slip_in_rate if pooled_prev_q_open_pipe > ZERO else None,
            "slipped_conversion": (
                pooled_slipped_conversion if pooled_slipped_entered_pipe > ZERO else None
            ),
            "slip_in_yield": pooled_slip_in_yield if pooled_prev_q_open_pipe > ZERO else None,
            "pull_in_yield": pooled_pull_in_yield if pooled_other_open_pipe > ZERO else None,
            "in_q_create_close_share": pooled_in_q_cc_share,
            "direct_after_yield": pooled_direct_after_yield,
        },
        "truncated_won_share": clean_truncated_share,
        "overall_truncated_won_share": overall_truncated_share,
        "stage_calibration": stage_calibration,
        "slip_calibration": slip_calibration,
    }


def _evaluate_day_yield(
    f_win: list[Decimal],
    day_val: date,
    target_start: date,
    target_end: date,
) -> Decimal:
    """Probability a $1 deal created on `day_val` closes won inside [target_start, target_end]."""
    if day_val > target_end or not f_win:
        return ZERO
    max_u = len(f_win) - 1
    u_end = min(max_u, (target_end - day_val).days)
    if u_end < 0:
        return ZERO
    f_end = f_win[u_end]
    if day_val < target_start:
        u_before = (target_start - day_val).days - 1
        if u_before < 0:
            return f_end
        f_before = f_win[min(max_u, u_before)]
        return max(ZERO, f_end - f_before)
    return f_end


def _build_weekly_chunks(
    start_day: date,
    end_day: date,
    target_start: date,
) -> list[tuple[date, date, bool]]:
    """Partition inclusive [start_day, end_day] into <=7-day chunks never crossing target_start."""
    if start_day > end_day:
        return []
    segments: list[tuple[date, date, bool]] = []
    if start_day < target_start:
        pre_end = min(end_day, target_start - timedelta(days=1))
        segments.append((start_day, pre_end, False))
        if end_day >= target_start:
            segments.append((target_start, end_day, True))
    else:
        segments.append((start_day, end_day, True))

    chunks: list[tuple[date, date, bool]] = []
    for seg_start, seg_end, is_in_q in segments:
        cur = seg_start
        while cur <= seg_end:
            nxt = min(seg_end, cur + timedelta(days=6))
            chunks.append((cur, nxt, is_in_q))
            cur = nxt + timedelta(days=1)
    return chunks


def compute_creation_kernel(
    *,
    deals,
    as_of: date | datetime,
    target_period: str,
    pipeline_id: str,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    creation_run_rate_weeks: int = 8,
    creation_cutoff_ratio: Decimal = Decimal("0.25"),
    direct_after_yield: Decimal | None = None,
) -> dict:
    """Build uncensored empirical win-by-age kernel F_win(u) and weekly creation yield.

    Operates strictly on `deals` (`createdate`, `closedate`, `dealstage`, `amount`)
    with zero 20-edit history dependency.
    """
    fy_m = validate_fy_start_month(fy_start_month)
    as_of_day = workspace_date(as_of) if isinstance(as_of, datetime) else as_of
    target_start, target_end = period_bounds(target_period, fy_start_month=fy_m)
    cutoff_ratio = _require_decimal(
        "creation_cutoff_ratio",
        creation_cutoff_ratio,
        minimum=ZERO,
        maximum=ONE,
        exclusive_min=True,
    )

    normalized = [
        _normalize_deal(d, pipeline_id=pipeline_id)
        for d in (deals or ())
    ]
    in_pipe = [d for d in normalized if d["in_pipeline"]]

    # Closed-deal summary (win rate, cycle days) & uncensored cohort for F_win(u)
    eligible: list[tuple[int, Decimal, int | None]] = []  # (observed_age, amount, win_cycle)
    closed_won_amt = ZERO
    closed_total_amt = ZERO
    closed_deal_count = 0
    won_deal_count = 0
    won_cycles: list[int] = []
    negative_cycle_excluded = 0

    # Trailing weekly creation run-rate window: exact (creation_run_rate_weeks * 7) days ending as_of_day
    run_rate_start = as_of_day - timedelta(days=creation_run_rate_weeks * 7 - 1)
    trailing_created_pipe = ZERO
    trailing_created_count = 0

    for d in in_pipe:
        amt = d["amount"]
        c_day = d["created_day"]
        cl_day = d["closedate"]
        stage = d["dealstage"]

        if (
            c_day is not None
            and run_rate_start <= c_day <= as_of_day
            and amt is not None
            and amt > ZERO
        ):
            trailing_created_pipe += amt
            trailing_created_count += 1

        is_closed_by_as_of = (
            stage in CLOSED_STAGES
            and cl_day is not None
            and cl_day <= as_of_day
        )
        if is_closed_by_as_of:
            if c_day is not None and cl_day < c_day:
                negative_cycle_excluded += 1
                continue
            if amt is not None and amt > ZERO:
                closed_deal_count += 1
                closed_total_amt += amt
                if stage == CLOSED_WON:
                    won_deal_count += 1
                    closed_won_amt += amt
                    if c_day is not None:
                        won_cycles.append((cl_day - c_day).days)

        if c_day is None or c_day > as_of_day or amt is None or amt <= ZERO:
            continue
        obs_age = (as_of_day - c_day).days
        win_cycle: int | None = None
        if is_closed_by_as_of and stage == CLOSED_WON:
            win_cycle = (cl_day - c_day).days
        eligible.append((obs_age, amt, win_cycle))

    baseline_weekly_creation = trailing_created_pipe / Decimal(creation_run_rate_weeks)
    overall_win_rate = (
        closed_won_amt / closed_total_amt if closed_total_amt > ZERO else None
    )
    median_cycle_days = (
        Decimal(str(median(won_cycles))) if won_cycles else None
    )

    # In-Q Create & Close share directly from deals across last 4 completed quarters
    completed_4q = trailing_completed_quarters(as_of_day, count=4, fy_start_month=fy_m)
    q_bounds_4 = [period_bounds(q, fy_start_month=fy_m) for q in completed_4q]
    deals_4q_won = ZERO
    deals_4q_cc_won = ZERO
    for d in in_pipe:
        if (
            d["dealstage"] == CLOSED_WON
            and d["closedate"] is not None
            and d["amount"] is not None
            and d["amount"] > ZERO
        ):
            cl_day = d["closedate"]
            c_day = d["created_day"]
            if c_day is not None and cl_day < c_day:
                continue
            for qs, qe in q_bounds_4:
                if qs <= cl_day <= qe:
                    deals_4q_won += d["amount"]
                    if c_day is not None and qs <= c_day <= qe:
                        deals_4q_cc_won += d["amount"]
                    break
    in_q_cc_share_from_deals = (
        deals_4q_cc_won / deals_4q_won if deals_4q_won > ZERO else None
    )

    # Build uncensored cumulative dollar win-by-age curve F_win(u) via exact Decimal difference arrays
    max_u = max(
        365,
        (target_end - as_of_day).days + 14,
        (target_end - target_start).days + 100,
    )
    f_win: list[Decimal] = [ZERO] * (max_u + 1)
    if eligible:
        diff_denom = [ZERO] * (max_u + 2)
        diff_num = [ZERO] * (max_u + 2)
        diff_cnt = [0] * (max_u + 2)
        for obs_age, amt, win_cycle in eligible:
            end_u = min(obs_age, max_u)
            diff_denom[0] += amt
            diff_denom[end_u + 1] -= amt
            diff_cnt[0] += 1
            diff_cnt[end_u + 1] -= 1
            if win_cycle is not None and win_cycle <= end_u:
                diff_num[win_cycle] += amt
                diff_num[end_u + 1] -= amt

        min_mature = min(len(eligible), max(5, min(20, len(eligible) // 10)))
        run_denom = ZERO
        run_num = ZERO
        run_cnt = 0
        prev_val = ZERO
        for u in range(max_u + 1):
            run_denom += diff_denom[u]
            run_num += diff_num[u]
            run_cnt += diff_cnt[u]
            if run_cnt >= min_mature and run_denom > ZERO:
                raw_val = run_num / run_denom
                val = raw_val if raw_val > prev_val else prev_val
            else:
                val = prev_val
            f_win[u] = val
            prev_val = val

    f_win_max = f_win[-1] if f_win else ZERO
    c_ref = overall_win_rate if (overall_win_rate is not None and overall_win_rate > ZERO) else f_win_max

    # Integrate remaining creation window strictly after as_of_day through target_end
    rem_start = as_of_day + timedelta(days=1)
    chunks = _build_weekly_chunks(rem_start, target_end, target_start)
    raw_schedule: list[dict] = []
    k_pre_q_raw = ZERO
    k_in_q_raw = ZERO
    total_rem_weeks = ZERO

    for chunk_start, chunk_end, is_in_q in chunks:
        n_days = (chunk_end - chunk_start).days + 1
        delta_w = Decimal(n_days) / SEVEN
        day_sum = ZERO
        for offset in range(n_days):
            day_sum += _evaluate_day_yield(
                f_win, chunk_start + timedelta(days=offset), target_start, target_end
            )
        k_week_raw = day_sum / Decimal(n_days)
        contrib_raw = delta_w * k_week_raw
        total_rem_weeks += delta_w
        if is_in_q:
            k_in_q_raw += contrib_raw
        else:
            k_pre_q_raw += contrib_raw
        raw_schedule.append(
            {
                "start": chunk_start.isoformat(),
                "end": chunk_end.isoformat(),
                "is_in_quarter": is_in_q,
                "delta_weeks": delta_w,
                "raw_yield": k_week_raw,
            }
        )

    k_rem_raw = k_pre_q_raw + k_in_q_raw
    raw_avg_yield = (k_rem_raw / total_rem_weeks) if total_rem_weeks > ZERO else ZERO

    # Optional Tier A soft calibration against empirical direct_after_yield
    calibration_scale = ONE
    calibrated = False
    if (
        direct_after_yield is not None
        and direct_after_yield > ZERO
        and raw_avg_yield > ZERO
    ):
        raw_scale = direct_after_yield / raw_avg_yield
        calibration_scale = max(
            KERNEL_CALIBRATION_MIN, min(KERNEL_CALIBRATION_MAX, raw_scale)
        )
        calibrated = True

    weekly_schedule: list[dict] = []
    k_pre_q = ZERO
    k_in_q = ZERO
    for row in raw_schedule:
        k_cal = min(ONE, row["raw_yield"] * calibration_scale)
        contrib = row["delta_weeks"] * k_cal
        if row["is_in_quarter"]:
            k_in_q += contrib
        else:
            k_pre_q += contrib
        weekly_schedule.append(
            {
                **row,
                "calibrated_yield": k_cal,
                "yield_contribution": contrib,
            }
        )
    k_rem = k_pre_q + k_in_q

    effective_creation_weeks = (
        k_rem / c_ref if (c_ref is not None and c_ref > ZERO) else ZERO
    )

    # Determine creation cutoff date & window status
    creation_cutoff_date: date | None = None
    if c_ref is not None and c_ref > ZERO and eligible:
        threshold = cutoff_ratio * c_ref
        scan_earliest = min(as_of_day, target_start) - timedelta(days=365)
        d_cur = target_end
        while d_cur >= scan_earliest:
            raw_d = _evaluate_day_yield(f_win, d_cur, target_start, target_end)
            cal_d = min(ONE, raw_d * calibration_scale)
            if cal_d >= threshold:
                creation_cutoff_date = d_cur
                break
            d_cur -= timedelta(days=1)

    if c_ref is None or c_ref <= ZERO or not eligible:
        window_status = "unavailable"
    elif (
        creation_cutoff_date is None
        or creation_cutoff_date < as_of_day
        or k_rem <= ZERO
        or effective_creation_weeks < Decimal("0.5")
    ):
        window_status = "closed"
    elif (
        (creation_cutoff_date - as_of_day).days <= 14
        or effective_creation_weeks < Decimal("2.0")
    ):
        window_status = "closing"
    else:
        window_status = "open"

    # Compact F_win sample grid at 15-day increments for inspection/diagnostics
    f_win_summary = {
        u: f_win[u]
        for u in (0, 15, 30, 45, 60, 90, 120, 150, 180, 270, 365)
        if u <= max_u
    }

    return {
        "as_of": as_of_day.isoformat(),
        "target_period": target_period,
        "baseline_weekly_creation": baseline_weekly_creation,
        "trailing_created_pipe": trailing_created_pipe,
        "trailing_created_count": trailing_created_count,
        "creation_run_rate_weeks": creation_run_rate_weeks,
        "remaining_yield_factor": k_rem,
        "pre_q_yield_factor": k_pre_q,
        "in_q_yield_factor": k_in_q,
        "raw_remaining_yield_factor": k_rem_raw,
        "calibration_scale": calibration_scale,
        "calibrated_to_direct_cohort": calibrated,
        "effective_creation_weeks": effective_creation_weeks,
        "total_remaining_weeks": total_rem_weeks,
        "creation_cutoff_date": (
            creation_cutoff_date.isoformat() if creation_cutoff_date else None
        ),
        "creation_window_status": window_status,
        "in_q_create_close_share_from_deals": in_q_cc_share_from_deals,
        "overall_win_rate": overall_win_rate,
        "asymptotic_win_rate": f_win_max,
        "median_cycle_days": median_cycle_days,
        "closed_deal_count": closed_deal_count,
        "won_deal_count": won_deal_count,
        "eligible_deal_count": len(eligible),
        "negative_cycle_excluded_count": negative_cycle_excluded,
        "weekly_schedule": weekly_schedule,
        "f_win_summary": f_win_summary,
        "_f_win": f_win,
    }


def _kernel_k_rem_from_date(
    f_win: list[Decimal],
    calibration_scale: Decimal,
    from_day: date,
    target_start: date,
    target_end: date,
) -> Decimal:
    """Evaluate calibrated remaining creation yield factor K_rem strictly after `from_day`."""
    rem_start = from_day + timedelta(days=1)
    if rem_start > target_end or not f_win:
        return ZERO
    total = ZERO
    cur = rem_start
    while cur <= target_end:
        raw_d = _evaluate_day_yield(f_win, cur, target_start, target_end)
        total += min(ONE, raw_d * calibration_scale)
        cur += timedelta(days=1)
    return total / SEVEN


def _quarter_open_pipe_from_book(
    book,
    *,
    q_start: date,
    q_end: date,
    pipeline_id: str,
) -> Decimal:
    total = ZERO
    for raw in _book_deals(book):
        d = _normalize_deal(raw, pipeline_id=pipeline_id)
        if (
            d["in_pipeline"]
            and _is_open_stage(d["dealstage"])
            and d["closedate"] is not None
            and q_start <= d["closedate"] <= q_end
            and d["amount"] is not None
        ):
            total += d["amount"]
    return total


def _quarter_final_won_from_book(
    book,
    *,
    q_start: date,
    q_end: date,
    pipeline_id: str,
) -> Decimal:
    total = ZERO
    for raw in _book_deals(book):
        d = _normalize_deal(raw, pipeline_id=pipeline_id)
        if (
            d["in_pipeline"]
            and d["dealstage"] == CLOSED_WON
            and d["closedate"] is not None
            and q_start <= d["closedate"] <= q_end
            and d["amount"] is not None
        ):
            total += d["amount"]
    return total


def _build_lineage_entry(
    deal: dict,
    *,
    portal_id,
    stage_conv: Decimal | None = None,
    slip_mult: Decimal | None = None,
    effective_conv: Decimal | None = None,
    expected_bookings: Decimal | None = None,
) -> dict:
    entry = {
        "hubspot_id": deal["hubspot_id"],
        "name": deal["name"],
        "amount": deal["amount"],
        "dealstage": deal["dealstage"],
        "closedate": deal["closedate"].isoformat() if deal["closedate"] else None,
        "createdate": deal["created_day"].isoformat() if deal["created_day"] else None,
        "owner_email": deal["owner_email"],
        "quarter_push_count": deal["quarter_push_count"],
        "slip_bucket": slip_bucket_for(deal["quarter_push_count"]),
        "url": _deal_url(portal_id, deal["hubspot_id"]),
    }
    if stage_conv is not None:
        entry["stage_conversion"] = stage_conv
    if slip_mult is not None:
        entry["slip_multiplier"] = slip_mult
    if effective_conv is not None:
        entry["effective_conversion"] = effective_conv
    if expected_bookings is not None:
        entry["expected_bookings"] = expected_bookings
    return entry


def _build_horizon_curve(
    *,
    as_of_day: date,
    target_period: str,
    target_start: date,
    target_end: date,
    completed_quarters: list[str],
    historical_books,
    historical_goals: dict | None,
    pipeline_id: str,
    fy_start_month: int,
    goal: Decimal,
    cfg: dict,
    f_win: list[Decimal],
    calibration_scale: Decimal,
    r_base: Decimal,
    c_req: Decimal | None,
    expected_slip_in: Decimal,
    expected_pull_in: Decimal,
    current_signed_offset_days: int,
    current_coverage_x: Decimal | None,
    dynamic_target_coverage_x: Decimal | None,
) -> list[dict]:
    """Compute weekly horizon curve across offset_weeks = -13..+13."""
    period_days = (target_end - target_start).days + 1
    current_week_idx = max(-13, min(13, round(current_signed_offset_days / 7)))

    # Pre-fetch final denominators for completed quarters
    q_meta: list[tuple[str, date, date, Decimal]] = []
    goals_map = historical_goals or {}
    for q in completed_quarters:
        qs, qe = period_bounds(q, fy_start_month=fy_start_month)
        g_q = _decimal(goals_map.get(q))
        if g_q is not None and g_q > ZERO:
            denom = g_q
        else:
            b_end = _lookup_book(historical_books, qe)
            denom = (
                _quarter_final_won_from_book(b_end, q_start=qs, q_end=qe, pipeline_id=pipeline_id)
                if b_end is not None
                else ZERO
            )
        if denom > ZERO:
            q_meta.append((q, qs, qe, denom))

    curve: list[dict] = []
    for w in range(-13, 14):
        offset_days = w * 7
        is_current = w == current_week_idx
        label = "T0w" if w == 0 else f"T{w:+d}w"
        display_label = (
            "Q start"
            if w == 0
            else f"{abs(w)}w out"
            if w < 0
            else f"Wk {w}"
        )

        # Historical pooled & range coverage across completed quarters at offset_days
        hist_ratios: list[Decimal] = []
        hist_open_sum = ZERO
        hist_denom_sum = ZERO
        for q, qs, qe, denom in q_meta:
            t_qw = horizon_date_for_quarter(q, offset_days, fy_start_month=fy_start_month)
            b_h = _lookup_book(historical_books, t_qw)
            if b_h is None:
                continue
            open_q = _quarter_open_pipe_from_book(
                b_h, q_start=qs, q_end=qe, pipeline_id=pipeline_id
            )
            hist_open_sum += open_q
            hist_denom_sum += denom
            hist_ratios.append(open_q / denom)

        hist_cov_x = (
            hist_open_sum / hist_denom_sum if hist_denom_sum > ZERO else None
        )
        hist_min_x = min(hist_ratios) if hist_ratios else None
        hist_max_x = max(hist_ratios) if hist_ratios else None

        # Current target quarter historical trajectory up to current_week_idx
        cur_cov_x: Decimal | None = None
        if is_current:
            cur_cov_x = current_coverage_x
        elif w < current_week_idx:
            t_target_w = horizon_date_for_quarter(
                target_period, offset_days, fy_start_month=fy_start_month
            )
            if t_target_w <= as_of_day:
                b_tw = _lookup_book(historical_books, t_target_w)
                if b_tw is not None and goal > ZERO:
                    open_tw = _quarter_open_pipe_from_book(
                        b_tw, q_start=target_start, q_end=target_end, pipeline_id=pipeline_id
                    )
                    cur_cov_x = open_tw / goal

        # Dynamic required coverage multiple at week w
        req_cov_x: Decimal | None
        if is_current:
            req_cov_x = dynamic_target_coverage_x
        elif cfg["target_mode"] == "static_multiple":
            req_cov_x = cfg["static_multiple"]
        elif cfg["target_mode"] == "horizon_stlq" and hist_cov_x is not None:
            req_cov_x = hist_cov_x
        elif c_req is not None and c_req > ZERO and goal > ZERO:
            t_w = horizon_date_for_quarter(
                target_period, offset_days, fy_start_month=fy_start_month
            )
            if cfg["include_create_and_close"]:
                k_w = _kernel_k_rem_from_date(
                    f_win, calibration_scale, t_w, target_start, target_end
                )
                exp_new_w = r_base * k_w
            else:
                exp_new_w = ZERO
            # Slip-in applies before quarter starts; once inside quarter, carry-in is already on book.
            slip_w = expected_slip_in if w <= 0 else ZERO
            # Inside quarter, linear burn-down of already-booked quota reduces remaining open pipe needed.
            if w > 0:
                elapsed_frac = min(ONE, Decimal(offset_days) / Decimal(period_days))
                rem_goal_w = max(ZERO, goal * (ONE - elapsed_frac))
                pull_w = expected_pull_in * (ONE - elapsed_frac)
            else:
                rem_goal_w = goal
                pull_w = expected_pull_in
            needed_from_open_w = max(ZERO, rem_goal_w - slip_w - pull_w - exp_new_w)
            req_pipe_w = needed_from_open_w / c_req
            req_cov_x = req_pipe_w / goal
        else:
            req_cov_x = None

        curve.append(
            {
                "offset_weeks": w,
                "signed_offset_days": offset_days,
                "label": label,
                "display_label": display_label,
                "historical_coverage_x": hist_cov_x,
                "historical_min_x": hist_min_x,
                "historical_max_x": hist_max_x,
                "historical_quarters_n": len(hist_ratios),
                "required_coverage_x": req_cov_x,
                "current_coverage_x": cur_cov_x,
                "is_current": is_current,
            }
        )

    return curve


def _cannot_compute_result(
    *,
    reason: str,
    as_of_day: date,
    current_period: str,
    target_period: str,
    pipeline_id: str,
    goal_basis: str,
    goal: Decimal | None,
    horizon: dict,
    cfg: dict,
    target_open_deals: list[dict],
    current_q_open_deals: list[dict],
    target_already_won_deals: list[dict],
    target_open_pipe: Decimal,
    current_q_open_pipe: Decimal,
    target_already_won: Decimal,
    kernel_public: dict,
    historical_quarters: list[dict],
    portal_id,
    warnings: list[str],
    notes: list[str],
    deal_count: int,
) -> dict:
    short_target = _short_period(target_period)
    target_open_sorted = sorted(
        target_open_deals,
        key=lambda d: (-(d["amount"] or ZERO), d["hubspot_id"]),
    )
    current_open_sorted = sorted(
        current_q_open_deals,
        key=lambda d: (-(d["amount"] or ZERO), d["hubspot_id"]),
    )
    already_won_sorted = sorted(
        target_already_won_deals,
        key=lambda d: (-(d["amount"] or ZERO), d["hubspot_id"]),
    )
    return {
        "status": "cannot_compute",
        "reason": reason,
        "tier": "cannot_compute",
        "tier_note": "Insufficient data",
        "source_basis": "cannot_compute",
        "citation": CITATION,
        "as_of": as_of_day.isoformat(),
        "current_period": current_period,
        "target_period": target_period,
        "pipeline_id": pipeline_id,
        "goal_basis": goal_basis or "none",
        "deal_count": deal_count,
        "headline": f"{target_period} outlook unavailable — {reason}",
        "action_text": reason,
        "cta_label": f"Plan {short_target}",
        "horizon": horizon,
        "summary": {
            "verdict_status": None,
            "verdict": None,
            "target_goal": goal,
            "projected_landing": None,
            "projected_attainment_pct": None,
            "projected_variance": None,
            "bookings_gap": None,
            "target_open_pipe": target_open_pipe,
            "target_open_count": len(target_open_deals),
            "target_already_won": target_already_won,
            "target_already_won_count": len(target_already_won_deals),
            "current_q_open_pipe": current_q_open_pipe,
            "current_q_open_count": len(current_q_open_deals),
            "current_coverage_x": None,
            "dynamic_required_pipe": None,
            "dynamic_target_coverage_x": None,
            "open_pipe_gap": None,
            "portfolio_expected_from_open": None,
            "stage_only_expected_from_open": None,
            "stratified_expected_from_open": None,
            "active_expected_from_open": None,
            "stage_mix_delta": None,
            "slip_age_delta": None,
            "slipped_open_share_pct": None,
            "expected_slip_in_bookings": None,
            "expected_pull_in_bookings": None,
            "expected_pre_q_new_bookings": None,
            "expected_in_q_create_close_bookings": None,
            "expected_new_pipe_bookings": None,
            "baseline_weekly_creation": kernel_public["baseline_weekly_creation"],
            "incremental_weekly_pipe_needed": None,
            "total_weekly_pipe_needed": None,
            "effective_creation_weeks": kernel_public["effective_creation_weeks"],
            "remaining_yield_factor": kernel_public["remaining_yield_factor"],
            "creation_window_status": kernel_public["creation_window_status"],
            "creation_cutoff_date": kernel_public["creation_cutoff_date"],
            "days_to_start": horizon["days_to_start"],
            "weeks_to_start": horizon["weeks_to_start"],
            "days_to_end": horizon["days_to_end"],
            "weeks_to_end": horizon["weeks_to_end"],
            "signed_offset_days": horizon["signed_offset_days"],
            "target_mode": cfg["target_mode"],
            "stratification": cfg["stratification"],
        },
        "rates": {
            "dated_conversion": None,
            "effective_open_conversion": None,
            "slip_in_rate": None,
            "slipped_conversion": None,
            "slip_in_yield": None,
            "pull_in_yield": None,
            "in_q_create_close_share": kernel_public["in_q_create_close_share_from_deals"],
            "direct_after_yield": None,
            "overall_win_rate": kernel_public["overall_win_rate"],
            "median_cycle_days": kernel_public["median_cycle_days"],
            "clean_quarters_count": 0,
            "cohort_deals_n": 0,
            "closed_deal_count": kernel_public["closed_deal_count"],
            "truncated_won_share": None,
        },
        "bridge": [],
        "curve": [],
        "stage_calibration": [],
        "slip_calibration": [],
        "historical_quarters": historical_quarters,
        "creation_kernel": kernel_public,
        "lineage": {
            "target_open": [
                _build_lineage_entry(d, portal_id=portal_id) for d in target_open_sorted
            ],
            "current_q_open": [
                _build_lineage_entry(d, portal_id=portal_id) for d in current_open_sorted
            ],
            "target_already_won": [
                _build_lineage_entry(d, portal_id=portal_id) for d in already_won_sorted
            ],
        },
        "config": cfg,
        "warnings": sorted(set(warnings)),
        "notes": notes,
    }


def compute_forward_coverage(
    *,
    current_deals,
    historical_books,
    as_of: date | datetime,
    target_period: str,
    current_period: str,
    target_goal,
    goal_basis: str,
    pipeline_id: str,
    portal_id=None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    config: dict | None = None,
    historical_goals: dict | None = None,
    stage_order: list[str] | None = None,
    history_available: bool = True,
) -> dict:
    """Compute complete dynamic Q+1 forward coverage projection, bridge, and curve."""
    cfg = validate_forward_coverage_config(config)
    fy_m = validate_fy_start_month(fy_start_month)
    as_of_day = workspace_date(as_of) if isinstance(as_of, datetime) else as_of
    horizon = horizon_offset(as_of_day, target_period, fy_start_month=fy_m)
    target_start, target_end = period_bounds(target_period, fy_start_month=fy_m)
    current_start, current_end = period_bounds(current_period, fy_start_month=fy_m)
    goal = _decimal(target_goal)

    warnings: list[str] = []
    notes: list[str] = []

    # Normalize current book in pipeline
    norm_deals = [
        _normalize_deal(d, pipeline_id=pipeline_id)
        for d in (current_deals or ())
    ]
    in_pipe_deals = [d for d in norm_deals if d["in_pipeline"]]

    target_open_deals: list[dict] = []
    target_already_won_deals: list[dict] = []
    current_q_open_deals: list[dict] = []
    other_open_deals: list[dict] = []
    missing_amt_target = 0

    for d in in_pipe_deals:
        stage = d["dealstage"]
        cl = d["closedate"]
        amt = d["amount"]
        if stage == CLOSED_WON and cl is not None and target_start <= cl <= target_end:
            if amt is not None:
                target_already_won_deals.append(d)
            continue
        if not _is_open_stage(stage):
            continue
        if cl is not None and target_start <= cl <= target_end:
            if amt is None:
                missing_amt_target += 1
            else:
                target_open_deals.append(d)
        elif (
            current_period != target_period
            and cl is not None
            and current_start <= cl <= current_end
        ):
            if amt is not None:
                current_q_open_deals.append(d)
        elif amt is not None:
            other_open_deals.append(d)

    if missing_amt_target:
        warnings.append(
            f"{missing_amt_target} open {target_period} deal(s) without a valid amount are excluded from pipeline sums."
        )

    target_open_pipe = sum((d["amount"] for d in target_open_deals), ZERO)
    target_already_won = sum((d["amount"] for d in target_already_won_deals), ZERO)
    current_q_open_pipe = sum((d["amount"] for d in current_q_open_deals), ZERO)
    other_open_pipe = sum((d["amount"] for d in other_open_deals), ZERO)

    completed_quarters = trailing_completed_quarters(
        as_of_day, count=cfg["lookback_quarters"], fy_start_month=fy_m
    )

    cohorts = None
    if history_available and historical_books:
        cohorts = compute_horizon_cohorts(
            historical_books=historical_books,
            completed_quarters=completed_quarters,
            signed_offset_days=horizon["signed_offset_days"],
            pipeline_id=pipeline_id,
            fy_start_month=fy_m,
            min_cohort_deals=cfg["min_cohort_deals"],
            stage_prior_strength=cfg["stage_prior_strength"],
            slip_prior_strength=cfg["slip_prior_strength"],
            max_truncation_share=cfg["max_truncation_share"],
        )

    clean_quarters_count = cohorts["clean_quarters_count"] if cohorts else 0
    cohort_deals_n = cohorts["cohort_deals_n"] if cohorts else 0
    clean_trunc_share = cohorts["truncated_won_share"] if cohorts else None
    overall_trunc_share = cohorts["overall_truncated_won_share"] if cohorts else None
    historical_quarters = cohorts["quarters"] if cohorts else []

    tier_a_ready = bool(
        history_available
        and cohorts is not None
        and clean_quarters_count >= 2
        and cohort_deals_n >= cfg["min_cohort_deals"]
        and clean_trunc_share is not None
        and clean_trunc_share <= cfg["max_truncation_share"]
    )

    direct_after = (
        cohorts["rates"]["direct_after_yield"]
        if (tier_a_ready and cohorts is not None)
        else None
    )
    kernel_deals = list(in_pipe_deals)
    if historical_books:
        seen_kernel_ids = {d["hubspot_id"] for d in kernel_deals}
        for q in reversed(completed_quarters):
            _, qe = period_bounds(q, fy_start_month=fy_m)
            b_end = _lookup_book(historical_books, qe)
            if b_end is None:
                continue
            for raw_d in _book_deals(b_end):
                nd = _normalize_deal(raw_d, pipeline_id=pipeline_id)
                if nd["in_pipeline"] and nd["hubspot_id"] not in seen_kernel_ids:
                    seen_kernel_ids.add(nd["hubspot_id"])
                    kernel_deals.append(nd)

    kernel_raw = compute_creation_kernel(
        deals=kernel_deals,
        as_of=as_of_day,
        target_period=target_period,
        pipeline_id=pipeline_id,
        fy_start_month=fy_m,
        creation_run_rate_weeks=cfg["creation_run_rate_weeks"],
        creation_cutoff_ratio=cfg["creation_cutoff_ratio"],
        direct_after_yield=direct_after,
    )
    f_win = kernel_raw["_f_win"]
    kernel_public = {k: v for k, v in kernel_raw.items() if k != "_f_win"}

    if kernel_public["negative_cycle_excluded_count"]:
        warnings.append(
            f"{kernel_public['negative_cycle_excluded_count']} deal(s) with close date before create date were excluded from sales-cycle calibration."
        )

    # Tier C check 1: goal required
    if goal is None or goal <= ZERO:
        return _cannot_compute_result(
            reason=f"No positive {target_period} bookings goal configured",
            as_of_day=as_of_day,
            current_period=current_period,
            target_period=target_period,
            pipeline_id=pipeline_id,
            goal_basis=goal_basis or "none",
            goal=goal,
            horizon=horizon,
            cfg=cfg,
            target_open_deals=target_open_deals,
            current_q_open_deals=current_q_open_deals,
            target_already_won_deals=target_already_won_deals,
            target_open_pipe=target_open_pipe,
            current_q_open_pipe=current_q_open_pipe,
            target_already_won=target_already_won,
            kernel_public=kernel_public,
            historical_quarters=historical_quarters,
            portal_id=portal_id,
            warnings=warnings,
            notes=notes,
            deal_count=len(in_pipe_deals),
        )

    # Determine Tier A vs Tier B vs Tier C (insufficient closed deals)
    if tier_a_ready:
        tier = "full_dynamic"
        source_basis = "reconstructed"
        excluded_q = [q for q in historical_quarters if not q["clean"]]
        if excluded_q:
            warnings.append(
                f"Excluded {len(excluded_q)} historical quarter(s) from cohort calibration ({excluded_q[0]['exclusion_reason']})."
            )
    elif (
        kernel_public["closed_deal_count"] >= cfg["min_cohort_deals"]
        or cfg["dated_conversion_override"] is not None
    ):
        tier = "cycle_adjusted"
        source_basis = "live_mirror"
        if not history_available or not historical_books:
            notes.append(
                f"Point-in-time history unavailable — using cycle-adjusted estimate from closed deals; slip-in defaults to {fmt.money(0)} unless overridden."
            )
        elif (
            overall_trunc_share is not None
            and overall_trunc_share > cfg["max_truncation_share"]
        ):
            warnings.append(
                f"Historical 20-edit truncation ({fmt.pct(overall_trunc_share * HUNDRED)}) exceeded {fmt.pct(cfg['max_truncation_share'] * HUNDRED)} threshold — fell back to cycle-adjusted model."
            )
            notes.append(
                f"Using cycle-adjusted estimate from closed deals because point-in-time history exceeded truncation limit; slip-in defaults to {fmt.money(0)} unless overridden."
            )
        else:
            notes.append(
                f"Fewer than 2 clean historical quarters at this horizon ({clean_quarters_count} available, {cohort_deals_n} deals) — using cycle-adjusted estimate; slip-in defaults to {fmt.money(0)} unless overridden."
            )
    else:
        return _cannot_compute_result(
            reason=(
                f"Need at least {cfg['min_cohort_deals']} historical closed deals "
                f"to calibrate {target_period} forward coverage (found {kernel_public['closed_deal_count']})"
            ),
            as_of_day=as_of_day,
            current_period=current_period,
            target_period=target_period,
            pipeline_id=pipeline_id,
            goal_basis=goal_basis,
            goal=goal,
            horizon=horizon,
            cfg=cfg,
            target_open_deals=target_open_deals,
            current_q_open_deals=current_q_open_deals,
            target_already_won_deals=target_already_won_deals,
            target_open_pipe=target_open_pipe,
            current_q_open_pipe=current_q_open_pipe,
            target_already_won=target_already_won,
            kernel_public=kernel_public,
            historical_quarters=historical_quarters,
            portal_id=portal_id,
            warnings=warnings,
            notes=notes,
            deal_count=len(in_pipe_deals),
        )

    # 1. Calibrate portfolio, stage, and slip rates (honoring overrides)
    raw_c_port = (
        cohorts["rates"]["dated_conversion"]
        if (tier == "full_dynamic" and cohorts and cohorts["rates"]["dated_conversion"] is not None)
        else (kernel_public["overall_win_rate"] or ZERO)
    )
    if cfg["dated_conversion_override"] is not None:
        c_port = cfg["dated_conversion_override"]
        notes.append(f"Using dated conversion override ({fmt.pct(c_port * HUNDRED)}).")
    else:
        c_port = raw_c_port

    stage_scale = (
        (c_port / raw_c_port)
        if (cfg["dated_conversion_override"] is not None and raw_c_port > ZERO)
        else ONE
    )

    stage_rate_map: dict[str, Decimal] = {}
    stage_meta_map: dict[str, dict] = {}
    if tier == "full_dynamic" and cohorts is not None:
        for stage, row in cohorts["stage_calibration"].items():
            eff_rate = (
                min(ONE, row["shrunk_conversion"] * stage_scale)
                if cfg["dated_conversion_override"] is not None
                else row["shrunk_conversion"]
            )
            stage_rate_map[stage] = eff_rate
            stage_meta_map[stage] = row

    slip_mult_map: dict[str, Decimal] = {}
    slip_meta_map: dict[str, dict] = {}
    for key, label in SLIP_BUCKETS:
        if tier == "full_dynamic" and cohorts is not None:
            row = cohorts["slip_calibration"][key]
            slip_mult_map[key] = row["shrunk_multiplier"]
            slip_meta_map[key] = row
        else:
            slip_mult_map[key] = ONE
            slip_meta_map[key] = {
                "bucket": key,
                "label": label,
                "historical_deals_n": 0,
                "historical_open_amount": ZERO,
                "historical_won_amount": ZERO,
                "raw_multiplier": None,
                "shrunk_multiplier": ONE,
                "basis": "neutral_fallback",
            }

    # Evaluate every open deal in target_period under portfolio, stage-only, and stage+slip
    portfolio_expected_from_open = ZERO
    stage_only_expected_from_open = ZERO
    stratified_expected_from_open = ZERO
    slipped_open_pipe = ZERO

    open_by_stage: dict[str, dict] = defaultdict(
        lambda: {"open": ZERO, "count": 0, "exp_stage": ZERO, "exp_strat": ZERO}
    )
    open_by_slip: dict[str, dict] = {
        key: {"open": ZERO, "count": 0, "exp_strat": ZERO}
        for key, _ in SLIP_BUCKETS
    }
    target_open_lineage: list[dict] = []

    for d in sorted(
        target_open_deals,
        key=lambda item: (-(item["amount"] or ZERO), item["hubspot_id"]),
    ):
        amt = d["amount"]
        assert amt is not None
        stage = d["dealstage"] or "Unknown stage"
        s_bucket = slip_bucket_for(d["quarter_push_count"])
        if d["quarter_push_count"] >= 1:
            slipped_open_pipe += amt

        c_g = stage_rate_map.get(stage, c_port)
        s_mult = slip_mult_map[s_bucket]
        c_strat = min(ONE, c_g * s_mult)

        exp_port = amt * c_port
        exp_stage = amt * c_g
        exp_strat = amt * c_strat

        portfolio_expected_from_open += exp_port
        stage_only_expected_from_open += exp_stage
        stratified_expected_from_open += exp_strat

        st_agg = open_by_stage[stage]
        st_agg["open"] += amt
        st_agg["count"] += 1
        st_agg["exp_stage"] += exp_stage
        st_agg["exp_strat"] += exp_strat

        sl_agg = open_by_slip[s_bucket]
        sl_agg["open"] += amt
        sl_agg["count"] += 1
        sl_agg["exp_strat"] += exp_strat

        if cfg["stratification"] == "stage_and_slip":
            active_c, active_exp = c_strat, exp_strat
        elif cfg["stratification"] == "stage_only":
            active_c, active_exp = c_g, exp_stage
        else:
            active_c, active_exp = c_port, exp_port

        target_open_lineage.append(
            _build_lineage_entry(
                d,
                portal_id=portal_id,
                stage_conv=c_g,
                slip_mult=s_mult,
                effective_conv=active_c,
                expected_bookings=active_exp,
            )
        )

    stage_mix_delta = stage_only_expected_from_open - portfolio_expected_from_open
    slip_age_delta = stratified_expected_from_open - stage_only_expected_from_open
    slipped_open_share_pct = (
        (slipped_open_pipe / target_open_pipe) * HUNDRED
        if target_open_pipe > ZERO
        else ZERO
    )

    if cfg["stratification"] == "stage_and_slip":
        active_expected_from_open = stratified_expected_from_open
    elif cfg["stratification"] == "stage_only":
        active_expected_from_open = stage_only_expected_from_open
    else:
        active_expected_from_open = portfolio_expected_from_open

    effective_open_conversion = (
        active_expected_from_open / target_open_pipe
        if target_open_pipe > ZERO
        else c_port
    )

    # Build ordered stage_calibration table
    all_stages = set(open_by_stage) | set(stage_meta_map)
    if stage_order:
        order_index = {name: i for i, name in enumerate(stage_order)}
        ordered_stages = sorted(
            all_stages,
            key=lambda s: (order_index.get(s, len(order_index)), s),
        )
    else:
        ordered_stages = sorted(all_stages)

    stage_calibration_rows: list[dict] = []
    for stage in ordered_stages:
        agg = open_by_stage.get(stage) or {"open": ZERO, "count": 0, "exp_stage": ZERO, "exp_strat": ZERO}
        meta_row = stage_meta_map.get(stage)
        c_g = stage_rate_map.get(stage, c_port)
        if tier == "cycle_adjusted":
            basis = "cycle_adjusted_portfolio"
        elif meta_row is not None:
            basis = meta_row["basis"]
        else:
            basis = "portfolio_fallback"
        stage_calibration_rows.append(
            {
                "stage": stage,
                "open_amount": agg["open"],
                "open_count": agg["count"],
                "historical_deals_n": meta_row["historical_deals_n"] if meta_row else 0,
                "historical_open_amount": meta_row["historical_open_amount"] if meta_row else ZERO,
                "historical_won_amount": meta_row["historical_won_amount"] if meta_row else ZERO,
                "raw_conversion": meta_row["raw_conversion"] if meta_row else None,
                "shrunk_conversion": c_g,
                "portfolio_conversion": c_port,
                "expected_bookings_stage_only": agg["exp_stage"],
                "expected_bookings_stratified": agg["exp_strat"],
                "basis": basis,
            }
        )

    # Build ordered slip_calibration table
    slip_calibration_rows: list[dict] = []
    for key, label in SLIP_BUCKETS:
        agg = open_by_slip[key]
        meta_row = slip_meta_map[key]
        open_share = (
            (agg["open"] / target_open_pipe) * HUNDRED
            if target_open_pipe > ZERO
            else ZERO
        )
        eff_conv_b = (
            agg["exp_strat"] / agg["open"]
            if agg["open"] > ZERO
            else min(ONE, c_port * meta_row["shrunk_multiplier"])
        )
        slip_calibration_rows.append(
            {
                "bucket": key,
                "label": label,
                "open_amount": agg["open"],
                "open_count": agg["count"],
                "open_share_pct": open_share,
                "historical_deals_n": meta_row["historical_deals_n"],
                "historical_open_amount": meta_row["historical_open_amount"],
                "historical_won_amount": meta_row["historical_won_amount"],
                "raw_multiplier": meta_row["raw_multiplier"],
                "shrunk_multiplier": meta_row["shrunk_multiplier"],
                "effective_conversion": eff_conv_b,
                "expected_bookings": agg["exp_strat"],
                "basis": meta_row["basis"],
            }
        )

    # 2. Slip-in bookings
    if cfg["slip_in_rate_override"] is not None:
        eff_slip_in_rate = cfg["slip_in_rate_override"]
    elif tier == "full_dynamic" and cohorts and cohorts["rates"]["slip_in_rate"] is not None:
        eff_slip_in_rate = cohorts["rates"]["slip_in_rate"]
    else:
        eff_slip_in_rate = ZERO

    if cfg["slipped_conversion_override"] is not None:
        eff_slipped_conv = cfg["slipped_conversion_override"]
    elif tier == "full_dynamic" and cohorts and cohorts["rates"]["slipped_conversion"] is not None:
        eff_slipped_conv = cohorts["rates"]["slipped_conversion"]
    else:
        eff_slipped_conv = c_port

    if (
        cfg["slip_in_rate_override"] is not None
        or cfg["slipped_conversion_override"] is not None
    ):
        eff_slip_in_yield = eff_slip_in_rate * eff_slipped_conv
    elif tier == "full_dynamic" and cohorts and cohorts["rates"]["slip_in_yield"] is not None:
        eff_slip_in_yield = cohorts["rates"]["slip_in_yield"]
    else:
        eff_slip_in_yield = ZERO

    expected_slip_in = (
        current_q_open_pipe * eff_slip_in_yield
        if (cfg["include_slip_in"] and current_period != target_period)
        else ZERO
    )

    # 3. Pull-in bookings
    eff_pull_in_yield = (
        cohorts["rates"]["pull_in_yield"]
        if (tier == "full_dynamic" and cohorts and cohorts["rates"]["pull_in_yield"] is not None)
        else ZERO
    )
    expected_pull_in = (
        other_open_pipe * eff_pull_in_yield if cfg["include_pull_in"] else ZERO
    )

    # 4. Organic new pipeline bookings (Pre-Q + In-Q Create & Close)
    r_base = (
        cfg["baseline_weekly_creation_override"]
        if cfg["baseline_weekly_creation_override"] is not None
        else kernel_public["baseline_weekly_creation"]
    )
    k_pre_q = kernel_public["pre_q_yield_factor"]
    k_in_q = kernel_public["in_q_yield_factor"]
    k_rem = kernel_public["remaining_yield_factor"]

    if not cfg["include_create_and_close"]:
        expected_pre_q_new = ZERO
        expected_in_q_cc = ZERO
        expected_new_pipe = ZERO
    elif cfg["create_and_close_share_override"] is not None:
        expected_pre_q_new = r_base * k_pre_q
        expected_in_q_cc = goal * cfg["create_and_close_share_override"]
        expected_new_pipe = expected_pre_q_new + expected_in_q_cc
        notes.append(
            f"Using create-and-close share override ({fmt.pct(cfg['create_and_close_share_override'] * HUNDRED)} of goal)."
        )
    else:
        expected_pre_q_new = r_base * k_pre_q
        expected_in_q_cc = r_base * k_in_q
        expected_new_pipe = expected_pre_q_new + expected_in_q_cc

    # 5. Projected landing, gap, verdict
    projected_landing = (
        target_already_won
        + active_expected_from_open
        + expected_slip_in
        + expected_pull_in
        + expected_new_pipe
    )
    projected_attainment_pct = (projected_landing / goal) * HUNDRED
    projected_variance = projected_landing - goal
    bookings_gap = max(ZERO, goal - projected_landing)

    if projected_attainment_pct >= cfg["on_track_pct"]:
        verdict_status = "on_track"
    elif projected_attainment_pct >= cfg["watch_pct"]:
        verdict_status = "watch"
    else:
        verdict_status = "at_risk"
    verdict = verdict_for(verdict_status)

    # 6. Dynamic required pipeline & coverage multiple
    remaining_goal = max(ZERO, goal - target_already_won)
    current_coverage_x = (
        target_open_pipe / remaining_goal if remaining_goal > ZERO else None
    )
    c_req = (
        effective_open_conversion
        if (target_open_pipe > ZERO and effective_open_conversion > ZERO)
        else (c_port if c_port > ZERO else None)
    )

    if cfg["target_mode"] == "static_multiple":
        dynamic_target_coverage_x = cfg["static_multiple"]
        dynamic_required_pipe = remaining_goal * cfg["static_multiple"]
    elif cfg["target_mode"] == "horizon_stlq":
        hist_multiples: list[Decimal] = []
        goals_map = historical_goals or {}
        for qrow in historical_quarters:
            if not qrow.get("clean"):
                continue
            q_open = qrow.get("target_open_pipe")
            q_goal = _decimal(goals_map.get(qrow["quarter"]))
            q_denom = q_goal if (q_goal is not None and q_goal > ZERO) else qrow.get("final_won")
            if q_open is not None and q_denom is not None and q_denom > ZERO:
                hist_multiples.append(q_open / q_denom)
        if hist_multiples:
            dynamic_target_coverage_x = Decimal(str(median(hist_multiples)))
            dynamic_required_pipe = remaining_goal * dynamic_target_coverage_x
        else:
            notes.append(
                "No clean historical horizon coverage multiple available for horizon_stlq; falling back to dynamic bridge."
            )
            other_inflows = (
                target_already_won + expected_slip_in + expected_pull_in + expected_new_pipe
            )
            needed_from_open = max(ZERO, goal - other_inflows)
            dynamic_required_pipe = (
                needed_from_open / c_req if c_req is not None else None
            )
            dynamic_target_coverage_x = (
                dynamic_required_pipe / remaining_goal
                if (dynamic_required_pipe is not None and remaining_goal > ZERO)
                else (ZERO if dynamic_required_pipe == ZERO else None)
            )
    else:
        other_inflows = (
            target_already_won + expected_slip_in + expected_pull_in + expected_new_pipe
        )
        needed_from_open = max(ZERO, goal - other_inflows)
        dynamic_required_pipe = (
            needed_from_open / c_req if c_req is not None else None
        )
        dynamic_target_coverage_x = (
            dynamic_required_pipe / remaining_goal
            if (dynamic_required_pipe is not None and remaining_goal > ZERO)
            else (ZERO if dynamic_required_pipe == ZERO else None)
        )

    open_pipe_gap = (
        max(ZERO, dynamic_required_pipe - target_open_pipe)
        if dynamic_required_pipe is not None
        else None
    )

    # 7. Incremental weekly pipeline creation ask above current pace
    if bookings_gap <= ZERO:
        incremental_weekly_pipe_needed: Decimal | None = ZERO
        total_weekly_pipe_needed: Decimal | None = r_base
    elif (
        kernel_public["creation_window_status"] in ("closed", "unavailable")
        or k_rem <= ZERO
    ):
        incremental_weekly_pipe_needed = None
        total_weekly_pipe_needed = None
    else:
        incremental_weekly_pipe_needed = bookings_gap / k_rem
        total_weekly_pipe_needed = r_base + incremental_weekly_pipe_needed

    # 8. Locked headline, action_text, cta_label, tier_note
    short_target = _short_period(target_period)
    cta_label = f"Plan {short_target}"

    if bookings_gap > ZERO:
        headline = (
            f"{target_period} tracking {fmt.money(bookings_gap)} short "
            f"({fmt.pct(projected_attainment_pct)} of goal)"
        )
    else:
        headline = (
            f"{target_period} tracking {fmt.money(projected_landing)} "
            f"({fmt.pct(projected_attainment_pct)} of goal)"
        )

    if bookings_gap <= ZERO:
        horizon_txt = (
            f"{horizon['weeks_to_start']:.1f} wks out"
            if horizon["is_future_period"]
            else f"{horizon['weeks_to_end']:.1f} wks left"
        )
        action_text = (
            f"On pace for {horizon_txt} "
            f"({fmt.multiple(current_coverage_x)} open vs {fmt.multiple(dynamic_target_coverage_x)} needed here)"
        )
    elif (
        kernel_public["creation_window_status"] in ("closed", "unavailable")
        or incremental_weekly_pipe_needed is None
    ):
        action_text = (
            f"Creation window closed — protect {current_period} carry-in & convert open book"
        )
    else:
        eff_wks = kernel_public["effective_creation_weeks"]
        eff_txt = f" (~{eff_wks:.1f} eff. wks)" if eff_wks > ZERO else ""
        if kernel_public["creation_window_status"] == "closing":
            action_text = (
                f"Window closing — need +{fmt.money(incremental_weekly_pipe_needed)}/wk "
                f"above pace{eff_txt}"
            )
        else:
            action_text = (
                f"Need +{fmt.money(incremental_weekly_pipe_needed)}/wk "
                f"above pace{eff_txt}"
            )

    strat_label_map = {
        "stage_and_slip": "stage & slip",
        "stage_only": "stage",
        "portfolio": "portfolio",
    }
    if tier == "full_dynamic":
        tier_note = (
            f"{clean_quarters_count}Q empirical bridge · {strat_label_map[cfg['stratification']]}"
        )
    else:
        tier_note = "Cycle-adjusted (closed-deal kernel)"

    # 9. Ordered Bookings Bridge (running waterfall coordinates + exact Decimal reconciliation)
    bridge: list[dict] = []
    running = ZERO

    def _add_bridge_component(
        key: str,
        label: str,
        amt: Decimal,
        *,
        count: int | None,
        detail: str,
        basis: str,
        sub_breakdown: dict | None = None,
    ) -> None:
        nonlocal running
        r_start = running
        r_end = running + amt
        running = r_end
        row = {
            "key": key,
            "label": label,
            "kind": "component",
            "amount": amt,
            "share_of_goal_pct": (amt / goal) * HUNDRED,
            "running_start": r_start,
            "running_end": r_end,
            "count": count,
            "detail": detail,
            "source_basis": basis,
        }
        if sub_breakdown is not None:
            row["breakdown"] = sub_breakdown
        bridge.append(row)

    if target_already_won > ZERO:
        _add_bridge_component(
            "already_won",
            f"{short_target} Already won",
            target_already_won,
            count=len(target_already_won_deals),
            detail=f"Booked early for {target_period}",
            basis="closed_won",
        )

    open_label = (
        f"{short_target} Open (stratified)"
        if (tier == "full_dynamic" and cfg["stratification"] != "portfolio")
        else f"{short_target} Open"
    )
    _add_bridge_component(
        "target_open",
        open_label,
        active_expected_from_open,
        count=len(target_open_deals),
        detail=(
            f"{fmt.money(target_open_pipe)} open × {fmt.pct(effective_open_conversion * HUNDRED)} eff. conv."
        ),
        basis=cfg["stratification"] if tier == "full_dynamic" else "cycle_adjusted",
    )

    slip_detail = (
        f"{fmt.money(current_q_open_pipe)} {current_period} open × {fmt.pct(eff_slip_in_yield * HUNDRED)} yield"
        if cfg["include_slip_in"] and eff_slip_in_yield > ZERO
        else (
            "Excluded by config"
            if not cfg["include_slip_in"]
            else f"Defaults to {fmt.money(0)} in cycle-adjusted tier"
            if tier == "cycle_adjusted"
            else f"No historical carry-in yield from {current_period}"
        )
    )
    _add_bridge_component(
        "slip_in",
        f"{_short_period(current_period)} Slip-in",
        expected_slip_in,
        count=len(current_q_open_deals),
        detail=slip_detail,
        basis="empirical_cohort" if tier == "full_dynamic" else "cycle_adjusted_zero",
    )

    pull_detail = (
        f"{fmt.money(other_open_pipe)} other open × {fmt.pct(eff_pull_in_yield * HUNDRED)} yield"
        if cfg["include_pull_in"] and eff_pull_in_yield > ZERO
        else (
            "Excluded by config"
            if not cfg["include_pull_in"]
            else f"Defaults to {fmt.money(0)} in cycle-adjusted tier"
            if tier == "cycle_adjusted"
            else "No historical pull-in yield"
        )
    )
    _add_bridge_component(
        "pull_in",
        "Pull-in",
        expected_pull_in,
        count=len(other_open_deals),
        detail=pull_detail,
        basis="empirical_cohort" if tier == "full_dynamic" else "cycle_adjusted_zero",
    )

    if not cfg["include_create_and_close"]:
        new_detail = "Excluded by config"
    else:
        new_detail = (
            f"Pre-Q {fmt.money(expected_pre_q_new)} + In-Q C&C {fmt.money(expected_in_q_cc)} "
            f"at {fmt.money(r_base)}/wk"
        )
    _add_bridge_component(
        "organic_new",
        "Organic New",
        expected_new_pipe,
        count=None,
        detail=new_detail,
        basis="creation_kernel",
        sub_breakdown={
            "pre_q_new": expected_pre_q_new,
            "in_q_create_close": expected_in_q_cc,
        },
    )

    if running != projected_landing:
        raise AssertionError(
            f"Forward bookings bridge failed to reconcile: {running} != {projected_landing}"
        )

    bridge.append(
        {
            "key": "projected_landing",
            "label": "Projected Landing",
            "kind": "total",
            "amount": projected_landing,
            "share_of_goal_pct": projected_attainment_pct,
            "running_start": ZERO,
            "running_end": projected_landing,
            "count": None,
            "detail": f"{fmt.pct(projected_attainment_pct)} of {fmt.money(goal)} goal",
            "source_basis": tier,
        }
    )
    bridge.append(
        {
            "key": "bookings_gap",
            "label": "Bookings Gap" if bookings_gap > ZERO else "Surplus vs Goal",
            "kind": "gap",
            "amount": bookings_gap if bookings_gap > ZERO else projected_variance,
            "share_of_goal_pct": (
                (bookings_gap / goal) * HUNDRED
                if bookings_gap > ZERO
                else (projected_variance / goal) * HUNDRED
            ),
            "running_start": projected_landing,
            "running_end": goal,
            "count": None,
            "detail": (
                f"{fmt.money(bookings_gap)} short of {fmt.money(goal)} goal"
                if bookings_gap > ZERO
                else f"{fmt.money(projected_variance)} ahead of {fmt.money(goal)} goal"
            ),
            "source_basis": tier,
        }
    )

    # 10. Weekly horizon curve (T-13w .. T+13w)
    curve = _build_horizon_curve(
        as_of_day=as_of_day,
        target_period=target_period,
        target_start=target_start,
        target_end=target_end,
        completed_quarters=completed_quarters,
        historical_books=historical_books,
        historical_goals=historical_goals,
        pipeline_id=pipeline_id,
        fy_start_month=fy_m,
        goal=goal,
        cfg=cfg,
        f_win=f_win,
        calibration_scale=kernel_public["calibration_scale"],
        r_base=r_base,
        c_req=c_req,
        expected_slip_in=expected_slip_in,
        expected_pull_in=expected_pull_in,
        current_signed_offset_days=horizon["signed_offset_days"],
        current_coverage_x=current_coverage_x,
        dynamic_target_coverage_x=dynamic_target_coverage_x,
    )

    current_q_open_lineage = [
        _build_lineage_entry(d, portal_id=portal_id)
        for d in sorted(
            current_q_open_deals,
            key=lambda item: (-(item["amount"] or ZERO), item["hubspot_id"]),
        )
    ]
    already_won_lineage = [
        _build_lineage_entry(d, portal_id=portal_id)
        for d in sorted(
            target_already_won_deals,
            key=lambda item: (-(item["amount"] or ZERO), item["hubspot_id"]),
        )
    ]

    in_q_cc_share = (
        cfg["create_and_close_share_override"]
        if cfg["create_and_close_share_override"] is not None
        else (
            cohorts["rates"]["in_q_create_close_share"]
            if (tier == "full_dynamic" and cohorts and cohorts["rates"]["in_q_create_close_share"] is not None)
            else kernel_public["in_q_create_close_share_from_deals"]
        )
    )

    return {
        "status": "ok",
        "reason": None,
        "tier": tier,
        "tier_note": tier_note,
        "source_basis": source_basis,
        "citation": CITATION,
        "as_of": as_of_day.isoformat(),
        "current_period": current_period,
        "target_period": target_period,
        "pipeline_id": pipeline_id,
        "goal_basis": goal_basis,
        "deal_count": len(in_pipe_deals),
        "headline": headline,
        "action_text": action_text,
        "cta_label": cta_label,
        "horizon": horizon,
        "summary": {
            "verdict_status": verdict_status,
            "verdict": verdict,
            "target_goal": goal,
            "projected_landing": projected_landing,
            "projected_attainment_pct": projected_attainment_pct,
            "projected_variance": projected_variance,
            "bookings_gap": bookings_gap,
            "target_open_pipe": target_open_pipe,
            "target_open_count": len(target_open_deals),
            "target_already_won": target_already_won,
            "target_already_won_count": len(target_already_won_deals),
            "current_q_open_pipe": current_q_open_pipe,
            "current_q_open_count": len(current_q_open_deals),
            "current_coverage_x": current_coverage_x,
            "dynamic_required_pipe": dynamic_required_pipe,
            "dynamic_target_coverage_x": dynamic_target_coverage_x,
            "open_pipe_gap": open_pipe_gap,
            "portfolio_expected_from_open": portfolio_expected_from_open,
            "stage_only_expected_from_open": stage_only_expected_from_open,
            "stratified_expected_from_open": stratified_expected_from_open,
            "active_expected_from_open": active_expected_from_open,
            "stage_mix_delta": stage_mix_delta,
            "slip_age_delta": slip_age_delta,
            "slipped_open_share_pct": slipped_open_share_pct,
            "expected_slip_in_bookings": expected_slip_in,
            "expected_pull_in_bookings": expected_pull_in,
            "expected_pre_q_new_bookings": expected_pre_q_new,
            "expected_in_q_create_close_bookings": expected_in_q_cc,
            "expected_new_pipe_bookings": expected_new_pipe,
            "baseline_weekly_creation": r_base,
            "incremental_weekly_pipe_needed": incremental_weekly_pipe_needed,
            "total_weekly_pipe_needed": total_weekly_pipe_needed,
            "effective_creation_weeks": kernel_public["effective_creation_weeks"],
            "remaining_yield_factor": k_rem,
            "creation_window_status": kernel_public["creation_window_status"],
            "creation_cutoff_date": kernel_public["creation_cutoff_date"],
            "days_to_start": horizon["days_to_start"],
            "weeks_to_start": horizon["weeks_to_start"],
            "days_to_end": horizon["days_to_end"],
            "weeks_to_end": horizon["weeks_to_end"],
            "signed_offset_days": horizon["signed_offset_days"],
            "target_mode": cfg["target_mode"],
            "stratification": cfg["stratification"],
        },
        "rates": {
            "dated_conversion": c_port,
            "effective_open_conversion": effective_open_conversion,
            "slip_in_rate": eff_slip_in_rate,
            "slipped_conversion": eff_slipped_conv,
            "slip_in_yield": eff_slip_in_yield,
            "pull_in_yield": eff_pull_in_yield,
            "in_q_create_close_share": in_q_cc_share,
            "direct_after_yield": direct_after,
            "overall_win_rate": kernel_public["overall_win_rate"],
            "median_cycle_days": kernel_public["median_cycle_days"],
            "clean_quarters_count": clean_quarters_count,
            "cohort_deals_n": cohort_deals_n,
            "closed_deal_count": kernel_public["closed_deal_count"],
            "truncated_won_share": clean_trunc_share,
        },
        "bridge": bridge,
        "curve": curve,
        "stage_calibration": stage_calibration_rows,
        "slip_calibration": slip_calibration_rows,
        "historical_quarters": historical_quarters,
        "creation_kernel": kernel_public,
        "lineage": {
            "target_open": target_open_lineage,
            "current_q_open": current_q_open_lineage,
            "target_already_won": already_won_lineage,
        },
        "config": cfg,
        "warnings": sorted(set(warnings)),
        "notes": notes,
    }
