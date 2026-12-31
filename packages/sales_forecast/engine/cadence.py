"""Forecast cadence resolution and cascading N-layer deadline math."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    active_workspace_timezone,
    normalize_period_unit,
    resolve_period_spec,
)

VALID_CADENCES: frozenset[str] = frozenset({"weekly", "biweekly", "monthly"})
WEEKDAY_NAMES: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class CadenceError(ValueError):
    """Raised when explicit per-level forecast schedule configuration is invalid."""


def resolve_zone(tz_name: str | None) -> ZoneInfo:
    raw = str(tz_name or "").strip() or active_workspace_timezone()
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("America/Chicago")


def parse_local_time(raw: Any, default: time = time(17, 0)) -> time:
    if isinstance(raw, time):
        return raw.replace(tzinfo=None)
    if isinstance(raw, str) and raw.strip():
        parts = raw.strip().split(":")
        try:
            hh = int(parts[0])
            mm = int(parts[1]) if len(parts) > 1 else 0
            ss = int(parts[2]) if len(parts) > 2 else 0
            if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                return time(hh, mm, ss)
        except (ValueError, IndexError):
            pass
    return default


def parse_timestamp(value: Any, *, default_tz: ZoneInfo | None = None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value
        return value.replace(tzinfo=default_tz or UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(17, 0), tzinfo=default_tz or UTC)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=default_tz or UTC)
        except ValueError:
            return None
    return None


def subtract_cascading_offset(
    anchor_local: datetime,
    offset_hours: int,
    *,
    tz: ZoneInfo,
    business_days_only: bool = True,
) -> datetime:
    """Subtract `offset_hours` from a timezone-aware local datetime, optionally skipping weekends.

    Whole-day increments (24h steps) preserve wall-clock local time cleanly across DST boundaries
    and step backwards over Saturday/Sunday when `business_days_only=True`:
      - Wed 17:00 - 24h = Tue 17:00
      - Wed 17:00 - 48h = Mon 17:00
      - Wed 17:00 - 72h = Fri 17:00 (prior week)
    """
    hrs = max(0, int(offset_hours))
    local_dt = anchor_local.astimezone(tz)
    if hrs == 0:
        return local_dt

    whole_days, rem_hours = divmod(hrs, 24)
    cur_date = local_dt.date()
    cur_time = local_dt.time()

    if business_days_only:
        days_left = whole_days
        while days_left > 0:
            cur_date -= timedelta(days=1)
            if cur_date.weekday() < 5:  # Mon..Fri
                days_left -= 1
        result = datetime.combine(cur_date, cur_time, tzinfo=tz)
        if rem_hours > 0:
            result = (result.astimezone(UTC) - timedelta(hours=rem_hours)).astimezone(tz)
            while result.weekday() >= 5:
                result = datetime.combine(result.date() - timedelta(days=1), result.time(), tzinfo=tz)
        return result

    target_date = cur_date - timedelta(days=whole_days)
    result = datetime.combine(target_date, cur_time, tzinfo=tz)
    if rem_hours > 0:
        result = (result.astimezone(UTC) - timedelta(hours=rem_hours)).astimezone(tz)
    return result


def validate_layer_schedules(
    raw_schedules: Sequence[Mapping[str, Any]] | None,
    *,
    final_due_weekday: int = 2,
    final_due_time_local: str | time = "17:00",
) -> list[dict[str, Any]]:
    """Validate and normalize explicit per-level (due_weekday, due_time_local) schedules.

    Entries are indexed by `layer_depth` (0 = executive root / final call, 1 = next layer down, etc.).
    """
    if raw_schedules is None:
        return []
    if not isinstance(raw_schedules, Sequence) or isinstance(raw_schedules, (str, bytes)):
        raise CadenceError("layer_schedules must be a list of per-layer schedule objects.")
    if len(raw_schedules) > 11:
        raise CadenceError("layer_schedules supports at most 11 layers (depth 0..10).")

    seen_depths: set[int] = set()
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_schedules):
        if not isinstance(item, Mapping):
            raise CadenceError(f"layer_schedules[{idx}] must be an object.")
        raw_depth = item.get("layer_depth")
        if isinstance(raw_depth, bool) or not isinstance(raw_depth, int) or not (0 <= raw_depth <= 10):
            raise CadenceError(f"layer_schedules[{idx}].layer_depth must be an integer between 0 and 10.")
        if raw_depth in seen_depths:
            raise CadenceError(f"Duplicate layer_depth {raw_depth} in layer_schedules.")
        seen_depths.add(raw_depth)

        raw_wd = item.get("due_weekday")
        if isinstance(raw_wd, bool) or not isinstance(raw_wd, int) or not (0 <= raw_wd <= 6):
            raise CadenceError(f"layer_schedules[{idx}].due_weekday must be an integer 0..6 (0=Mon..6=Sun).")

        raw_t = item.get("due_time_local")
        parsed_t = _parse_local_time_strict(raw_t)
        label = str(item.get("layer_label") or "").strip()[:64]
        entry: dict[str, Any] = {
            "layer_depth": raw_depth,
            "due_weekday": raw_wd,
            "due_time_local": parsed_t.strftime("%H:%M"),
        }
        if label:
            entry["layer_label"] = label
        normalized.append(entry)

    normalized.sort(key=lambda x: x["layer_depth"])
    # Ensure depth 0, if specified, matches final_due_weekday / final_due_time_local cleanly
    if normalized and normalized[0]["layer_depth"] == 0:
        f_time = parse_local_time(final_due_time_local).strftime("%H:%M")
        if normalized[0]["due_weekday"] != int(final_due_weekday) or normalized[0]["due_time_local"] != f_time:
            raise CadenceError(
                "layer_schedules depth 0 must match final_due_weekday and final_due_time_local."
            )
    return normalized


def _parse_local_time_strict(raw: Any) -> time:
    if isinstance(raw, time):
        return raw.replace(tzinfo=None)
    if isinstance(raw, str) and raw.strip():
        parts = raw.strip().split(":")
        if len(parts) in (2, 3):
            try:
                hh = int(parts[0])
                mm = int(parts[1])
                ss = int(parts[2]) if len(parts) == 3 else 0
                if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                    return time(hh, mm, ss)
            except ValueError:
                pass
    raise CadenceError(f"Invalid due_time_local {raw!r}; expected HH:MM (24-hour local time).")


def _step_back_to_weekday_time(
    ceiling_local: datetime,
    *,
    due_weekday: int,
    due_time: time,
    tz: ZoneInfo,
) -> datetime:
    """Resolve the nearest local datetime matching (due_weekday, due_time) on or before ceiling_local."""
    local_ceil = ceiling_local.astimezone(tz)
    days_back = (local_ceil.weekday() - due_weekday) % 7
    cand_date = local_ceil.date() - timedelta(days=days_back)
    cand = datetime.combine(cand_date, due_time, tzinfo=tz)
    if cand > local_ceil:
        cand = datetime.combine(cand_date - timedelta(days=7), due_time, tzinfo=tz)
    return cand


def compute_node_due_at(
    final_due_at: datetime,
    *,
    layer_depth: int,
    default_layer_offset_hours: int = 24,
    node_due_offset_hours: int | None = None,
    timezone_name: str | None = None,
    business_days_only: bool = True,
    layer_schedules: Sequence[Mapping[str, Any]] | None = None,
) -> datetime:
    """Compute a node's exact cascading due timestamp in the program's local timezone.

    Resolution precedence:
    1. Explicit per-node `node_due_offset_hours` override (if set)
    2. Explicit per-level `layer_schedules` (iterative bottom-up ceiling from depth 0 down to `layer_depth`)
    3. Uniform `layer_depth * default_layer_offset_hours` cascading offset
    """
    tz = resolve_zone(timezone_name)
    depth = max(0, int(layer_depth))
    if node_due_offset_hours is not None:
        return subtract_cascading_offset(
            final_due_at.astimezone(tz),
            max(0, int(node_due_offset_hours)),
            tz=tz,
            business_days_only=business_days_only,
        )

    sched_by_depth: dict[int, Mapping[str, Any]] = {}
    if isinstance(layer_schedules, Sequence) and not isinstance(layer_schedules, (str, bytes)):
        for item in layer_schedules:
            if isinstance(item, Mapping) and isinstance(item.get("layer_depth"), int):
                sched_by_depth[int(item["layer_depth"])] = item

    if sched_by_depth:
        cur = final_due_at.astimezone(tz)
        if 0 in sched_by_depth:
            s0 = sched_by_depth[0]
            t0 = parse_local_time(s0.get("due_time_local"), default=cur.time())
            cur = datetime.combine(cur.date(), t0, tzinfo=tz)
        if depth == 0:
            return cur
        step_hours = max(0, int(default_layer_offset_hours))
        for d in range(1, depth + 1):
            entry = sched_by_depth.get(d)
            if entry is not None and isinstance(entry.get("due_weekday"), int):
                wd = max(0, min(6, int(entry["due_weekday"])))
                dt_time = parse_local_time(entry.get("due_time_local"), default=cur.time())
                cur = _step_back_to_weekday_time(cur, due_weekday=wd, due_time=dt_time, tz=tz)
            else:
                cur = subtract_cascading_offset(
                    cur,
                    step_hours,
                    tz=tz,
                    business_days_only=business_days_only,
                )
        return cur

    offset = depth * max(0, int(default_layer_offset_hours))
    return subtract_cascading_offset(
        final_due_at.astimezone(tz),
        offset,
        tz=tz,
        business_days_only=business_days_only,
    )


@dataclass(frozen=True)
class CycleSchedule:
    fiscal_period: str
    cycle_key: str
    cycle_label: str
    cycle_week_index: int
    final_due_at: datetime


def resolve_active_cycle_schedule(
    program: Mapping[str, Any],
    *,
    as_of_date: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    fiscal_period: str | None = None,
    period_unit: str | None = None,
) -> CycleSchedule:
    """Resolve the active cadence checkpoint (weekly / biweekly / monthly) for `as_of_date`."""
    tz = resolve_zone(program.get("timezone"))
    cadence = str(program.get("cadence") or "weekly").strip().lower()
    if cadence not in VALID_CADENCES:
        cadence = "weekly"
    due_weekday = max(0, min(6, int(program.get("final_due_weekday") if program.get("final_due_weekday") is not None else 2)))
    due_time = parse_local_time(program.get("final_due_time_local"))

    prog_cfg = program.get("config") if isinstance(program.get("config"), Mapping) else {}
    default_unit = normalize_period_unit(
        period_unit or program.get("forecast_period") or prog_cfg.get("forecast_period"),
        default="quarter",
    )
    spec = resolve_period_spec(
        fiscal_period,
        as_of_date=as_of_date,
        unit=default_unit,
        fy_start_month=fy_start_month,
    )
    period = spec.label
    q_start, q_end = spec.start, spec.end
    clamped = min(max(as_of_date, q_start), q_end)

    # A monthly forecast period must not collapse to a single end-of-month checkpoint; snap monthly cadence to weekly.
    if spec.unit == "month" and cadence == "monthly":
        cadence = "weekly"

    if cadence == "monthly":
        # Last matching weekday of the current calendar month (or clamped to period end)
        next_m = date(clamped.year + (1 if clamped.month == 12 else 0), 1 if clamped.month == 12 else clamped.month + 1, 1)
        month_end = min(next_m - timedelta(days=1), q_end)
        delta_back = (month_end.weekday() - due_weekday) % 7
        due_day = max(q_start, month_end - timedelta(days=delta_back))
        week_idx = max(1, ((due_day - q_start).days // 7) + 1)
        cycle_key = f"{clamped.year:04d}-{clamped.month:02d}"
        cycle_label = f"{due_day.strftime('%b %Y')} · {due_day.strftime('%b %d')}"
        return CycleSchedule(
            fiscal_period=period,
            cycle_key=cycle_key,
            cycle_label=cycle_label,
            cycle_week_index=week_idx,
            final_due_at=datetime.combine(due_day, due_time, tzinfo=tz),
        )

    # Weekly or biweekly: target the upcoming cycle's final_due_weekday (Mon=0..Sun=6)
    # so once a week's executive call day passes (e.g., Thursday after Wednesday's call),
    # lower layers submitting on Thu/Fri automatically target next week's executive call.
    week_monday = clamped - timedelta(days=clamped.weekday())
    due_day = week_monday + timedelta(days=due_weekday)
    if due_day < clamped and due_day + timedelta(days=7) <= q_end:
        due_day += timedelta(days=7)
    if due_day < q_start:
        due_day += timedelta(days=7)
    if due_day > q_end:
        due_day = q_end

    week_idx = max(1, ((due_day - q_start).days // 7) + 1)
    if cadence == "biweekly":
        # Snap odd/even biweekly blocks cleanly to even week indices within the quarter
        if week_idx % 2 == 1 and due_day + timedelta(days=7) <= q_end:
            due_day = due_day + timedelta(days=7)
            week_idx = max(1, ((due_day - q_start).days // 7) + 1)
        iso_year, iso_week, _ = due_day.isocalendar()
        cycle_key = f"{iso_year:04d}-BW{iso_week:02d}"
        cycle_label = f"Wk {week_idx} · {due_day.strftime('%b %d')}"
    else:
        iso_year, iso_week, _ = due_day.isocalendar()
        cycle_key = f"{iso_year:04d}-W{iso_week:02d}"
        cycle_label = f"Wk {week_idx} · {due_day.strftime('%b %d')}"

    return CycleSchedule(
        fiscal_period=period,
        cycle_key=cycle_key,
        cycle_label=cycle_label,
        cycle_week_index=week_idx,
        final_due_at=datetime.combine(due_day, due_time, tzinfo=tz),
    )


def classify_submission_status(
    *,
    submission: Mapping[str, Any] | None,
    child_latest_submitted_at: datetime | None,
    children_complete: bool,
    due_at: datetime,
    as_of_dt: datetime,
    is_rollup: bool,
    tz: ZoneInfo,
) -> str:
    """Determine deterministic per-node submission readiness status."""
    as_of_utc = as_of_dt.astimezone(UTC)
    due_utc = due_at.astimezone(UTC)

    if submission is not None:
        sub_at = parse_timestamp(submission.get("submitted_at"), default_tz=tz)
        if (
            is_rollup
            and sub_at is not None
            and child_latest_submitted_at is not None
            and child_latest_submitted_at.astimezone(UTC) > sub_at.astimezone(UTC)
        ):
            return "stale_rollup"
        is_late = bool(submission.get("is_late"))
        if not is_late and sub_at is not None:
            is_late = sub_at.astimezone(UTC) > due_utc
        return "submitted_late" if is_late else "submitted_on_time"

    if as_of_utc > due_utc:
        return "overdue"
    if is_rollup and not children_complete:
        return "waiting_on_children"
    if (due_utc - as_of_utc) <= timedelta(hours=24):
        return "due_soon"
    return "pending"


_TZ_SHORT_MAP: dict[str, str] = {
    "America/Chicago": "CT",
    "America/New_York": "ET",
    "America/Denver": "MT",
    "America/Los_Angeles": "PT",
    "UTC": "UTC",
    "Etc/UTC": "UTC",
}


def format_local_cutoff(dt: datetime, timezone_name: str | None = None) -> str:
    effective_tz = str(timezone_name or "").strip() or active_workspace_timezone()
    tz = resolve_zone(effective_tz)
    local = dt.astimezone(tz)
    hour12 = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    tz_label = _TZ_SHORT_MAP.get(effective_tz) or (local.tzname() or "CT")
    time_part = f"{hour12}" if local.minute == 0 else f"{hour12}:{local.minute:02d}"
    return f"{time_part} {ampm} {tz_label}"


def build_schedule_layers(
    *,
    program: Mapping[str, Any],
    hierarchy_rows: list[dict[str, Any]],
    final_due_at: datetime,
) -> list[dict[str, Any]]:
    """Build bottom-up cascading schedule rows (leaf reps first -> final executive lock last).

    Cutoff time is shown ONLY on the final (depth 0) lock row per design spec.
    """
    tz_name = str(program.get("timezone") or active_workspace_timezone())
    tz = resolve_zone(tz_name)
    default_offset = int(program.get("default_layer_offset_hours") if program.get("default_layer_offset_hours") is not None else 24)
    biz_days = bool(program.get("business_days_only", True))
    raw_layer_scheds = program.get("layer_schedules")
    layer_schedules = raw_layer_scheds if isinstance(raw_layer_scheds, Sequence) and not isinstance(raw_layer_scheds, (str, bytes)) else []
    has_custom_schedules = len(layer_schedules) > 0

    by_depth: dict[int, list[dict[str, Any]]] = {}
    for row in hierarchy_rows:
        depth = int(row.get("layer_depth") or 0)
        by_depth.setdefault(depth, []).append(row)

    layers: list[dict[str, Any]] = []
    # Bottom-up: deepest layer first (AEs -> Managers -> CRO)
    for depth in sorted(by_depth.keys(), reverse=True):
        rows = by_depth[depth]
        first_label = str(rows[0].get("layer_label") or ("CRO" if depth == 0 else "Layer")).strip()
        # Pluralize neatly when multiple nodes share a layer
        if len(rows) > 1 and not first_label.endswith("s"):
            plural_label = f"{first_label}s"
        else:
            plural_label = first_label

        due_dt = compute_node_due_at(
            final_due_at,
            layer_depth=depth,
            default_layer_offset_hours=default_offset,
            timezone_name=tz_name,
            business_days_only=biz_days,
            layer_schedules=layer_schedules,
        ).astimezone(tz)
        weekday_lbl = WEEKDAY_NAMES[due_dt.weekday()]
        is_final = depth == 0
        show_time = is_final or has_custom_schedules
        cutoff_str = format_local_cutoff(due_dt, tz_name) if show_time else ""
        due_display = f"{weekday_lbl} · {cutoff_str}" if show_time else weekday_lbl

        sub_cnt = sum(1 for r in rows if bool(r.get("has_submission")))
        ov_cnt = sum(1 for r in rows if str(r.get("submission_status") or "") == "overdue")
        stale_cnt = sum(1 for r in rows if str(r.get("submission_status") or "") == "stale_rollup")
        tot_cnt = len(rows)

        if ov_cnt > 0:
            status_summary = f"{sub_cnt} of {tot_cnt} submitted · {ov_cnt} overdue"
        elif stale_cnt > 0:
            status_summary = f"{sub_cnt} of {tot_cnt} submitted · {stale_cnt} stale"
        elif sub_cnt == tot_cnt and tot_cnt > 0:
            status_summary = f"{sub_cnt} of {tot_cnt} submitted" if tot_cnt > 1 else "Submitted"
        elif is_final and sub_cnt == 0:
            status_summary = "Lock on call"
        else:
            status_summary = f"{sub_cnt} of {tot_cnt} submitted"

        layers.append({
            "layer_depth": depth,
            "layer_label": plural_label,
            "due_at": due_dt.isoformat(),
            "due_weekday": due_dt.weekday(),
            "due_time_local": due_dt.strftime("%H:%M"),
            "weekday_label": weekday_lbl,
            "time_label": cutoff_str,
            "is_final_layer": is_final,
            "due_display": due_display,
            "submitted_count": sub_cnt,
            "total_count": tot_cnt,
            "overdue_count": ov_cnt,
            "stale_count": stale_cnt,
            "status_summary": status_summary,
            "node_keys": [str(r.get("node_key") or "") for r in rows],
        })
    return layers
