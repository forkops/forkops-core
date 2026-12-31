"""Canonical workspace timezone canonicalization and dynamic fiscal calendar helpers.

Replaces hardcoded `America/Chicago` assumptions while preserving `America/Chicago`
and `fiscal_year_start_month = 2` defaults for uncalibrated workspaces and ForkOps 07 §9 fixtures.
"""

from __future__ import annotations

import calendar
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "America/Chicago"
DEFAULT_TZ = ZoneInfo(DEFAULT_TIMEZONE)
DEFAULT_FY_START_MONTH = 2
VALID_PERIOD_UNITS: frozenset[str] = frozenset({"month", "quarter"})

_ACTIVE_WORKSPACE_TZ: ContextVar[str | None] = ContextVar("forkops_active_workspace_tz", default=None)

# Matches legacy HubSpot / POSIX IANA aliases canonicalized identically inside forkops_query.v_deals.
TIMEZONE_ALIASES: dict[str, str] = {
    "US/Eastern": "America/New_York",
    "US/Central": "America/Chicago",
    "US/Mountain": "America/Denver",
    "US/Pacific": "America/Los_Angeles",
    "US/Arizona": "America/Phoenix",
    "US/Alaska": "America/Anchorage",
    "US/Hawaii": "Pacific/Honolulu",
    "Canada/Eastern": "America/Toronto",
    "Canada/Central": "America/Winnipeg",
    "Canada/Mountain": "America/Edmonton",
    "Canada/Pacific": "America/Vancouver",
    "Canada/Atlantic": "America/Halifax",
    "EST5EDT": "America/New_York",
    "CST6CDT": "America/Chicago",
    "MST7MDT": "America/Denver",
    "PST8PDT": "America/Los_Angeles",
    "GB": "Europe/London",
    "GB-Eire": "Europe/London",
    "Eire": "Europe/Dublin",
    "Japan": "Asia/Tokyo",
    "Singapore": "Asia/Singapore",
    "Hongkong": "Asia/Hong_Kong",
    "NZ": "Pacific/Auckland",
    "GMT": "Etc/GMT",
    "GMT0": "Etc/GMT",
    "Greenwich": "Etc/GMT",
    "Universal": "UTC",
    "Zulu": "UTC",
}

_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_TO_NUM = {m.lower(): i + 1 for i, m in enumerate(_MONTH_NAMES)}
_QUARTER_RE = re.compile(r"^FY(\d{2}|\d{4})\s+Q([1-4])\Z")
_MONTH_RE = re.compile(r"^FY(\d{2}|\d{4})\s+([A-Za-z]{3})\Z")


def utcnow() -> datetime:
    return datetime.now(UTC)


def canonicalize_timezone(value: str | None, *, default: str = DEFAULT_TIMEZONE) -> str:
    """Validate and canonicalize an IANA timezone name, falling back safely to `default`."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 64:
        return default
    candidate = TIMEZONE_ALIASES.get(raw, raw)
    try:
        ZoneInfo(candidate)
        return candidate
    except ZoneInfoNotFoundError:
        return default


def resolve_zone(value: str | None, *, default: str = DEFAULT_TIMEZONE) -> ZoneInfo:
    return ZoneInfo(canonicalize_timezone(value, default=default))


def active_workspace_timezone() -> str:
    """Return the active execution workspace timezone (defaults to America/Chicago)."""
    cur = _ACTIVE_WORKSPACE_TZ.get()
    return canonicalize_timezone(cur) if cur else DEFAULT_TIMEZONE


def active_workspace_zone() -> ZoneInfo:
    return ZoneInfo(active_workspace_timezone())


@contextmanager
def use_workspace_timezone(tz_name: str | None):
    """Bind the workspace timezone for pure engine helpers within a single execution pass."""
    canonical = canonicalize_timezone(tz_name)
    token = _ACTIVE_WORKSPACE_TZ.set(canonical)
    try:
        yield canonical
    finally:
        _ACTIVE_WORKSPACE_TZ.reset(token)


def validate_fy_start_month(value: int | None) -> int:
    if value is None:
        return DEFAULT_FY_START_MONTH
    month = int(value)
    if not 1 <= month <= 12:
        raise ValueError(f"fiscal_year_start_month must be between 1 and 12, got {value!r}")
    return month


def local_date(value: datetime, *, timezone_name: str | None = None) -> date:
    """Convert a timezone-aware timestamp to a calendar date in the workspace's timezone."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Snapshot and source timestamps must include a timezone")
    return value.astimezone(resolve_zone(timezone_name)).date()


def day_bounds(day: date, *, timezone_name: str | None = None) -> tuple[datetime, datetime]:
    """Return DST-safe half-open `[start, next_day_start)` timestamps in the workspace timezone."""
    tz = resolve_zone(timezone_name)
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start, end


def fiscal_year_for_date(day: date, *, fy_start_month: int = DEFAULT_FY_START_MONTH) -> int:
    m = validate_fy_start_month(fy_start_month)
    return day.year + (1 if m > 1 and day.month >= m else 0)


def fiscal_year(day: date, fy_start_month: int = DEFAULT_FY_START_MONTH) -> int:
    return fiscal_year_for_date(day, fy_start_month=fy_start_month)


def chicago_date(value: datetime) -> date:
    """Compatibility helper for America/Chicago calendar date (Section 9 fixtures)."""
    return local_date(value, timezone_name=DEFAULT_TIMEZONE)


def fiscal_year_label(fy_year: int) -> str:
    if 2000 <= fy_year <= 2099:
        return f"FY{fy_year % 100:02d}"
    return f"FY{fy_year}"


def period_label(
    day: date,
    *,
    monthly: bool = False,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> str:
    if monthly:
        return fiscal_month_for_date(day, fy_start_month=fy_start_month)
    return fiscal_quarter_for_date(day, fy_start_month=fy_start_month)


def comparison_period(
    period: str,
    day: date,
    compare: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[date, int, str, date, date]:
    m = validate_fy_start_month(fy_start_month)
    start, end = period_bounds(period, fy_start_month=m)
    monthly = not period.split()[1].startswith("Q")
    if compare not in {"month", "quarter", "year"} or monthly != (compare == "month"):
        raise ValueError(
            "Month comparisons require a monthly period; quarter/year comparisons require a fiscal quarter"
        )
    if day < start:
        raise ValueError("as_of precedes the requested period")
    current = min(day, end)
    n = (current - start).days + 1
    offset = {"month": 1, "quarter": 3, "year": 12}[compare]
    year, month = divmod(start.year * 12 + start.month - 1 - offset, 12)
    prior = period_label(date(year, month + 1, 1), monthly=monthly, fy_start_month=m)
    prior_start, prior_end = period_bounds(prior, fy_start_month=m)
    comparison_day = min(prior_start + timedelta(days=n - 1), prior_end)
    return current, n, prior, comparison_day, prior_end


def fiscal_quarter_for_date(day: date, *, fy_start_month: int = DEFAULT_FY_START_MONTH) -> str:
    m = validate_fy_start_month(fy_start_month)
    fy = fiscal_year_for_date(day, fy_start_month=m)
    q_num = (((day.month - m) % 12) // 3) + 1
    return f"{fiscal_year_label(fy)} Q{q_num}"


def fiscal_month_for_date(day: date, *, fy_start_month: int = DEFAULT_FY_START_MONTH) -> str:
    m = validate_fy_start_month(fy_start_month)
    fy = fiscal_year_for_date(day, fy_start_month=m)
    return f"{fiscal_year_label(fy)} {_MONTH_NAMES[day.month - 1]}"


def quarter_months(
    period: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[str, str, str]:
    """Return the 3 canonical fiscal-month labels belonging to a fiscal quarter (oldest-first)."""
    m = validate_fy_start_month(fy_start_month)
    clean = str(period or "").strip()
    if not _QUARTER_RE.fullmatch(clean):
        raise ValueError(f"quarter_months requires a fiscal quarter such as 'FY27 Q4', got {period!r}")
    start, _ = period_bounds(clean, fy_start_month=m)
    base_total = start.year * 12 + (start.month - 1)
    months: list[str] = []
    for offset in range(3):
        year, month0 = divmod(base_total + offset, 12)
        months.append(fiscal_month_for_date(date(year, month0 + 1, 1), fy_start_month=m))
    return (months[0], months[1], months[2])


def quarter_for_month_period(
    period: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> str | None:
    """Map a fiscal-month label (e.g. 'FY27 Nov') to its enclosing fiscal quarter, or None if not monthly."""
    m = validate_fy_start_month(fy_start_month)
    clean = str(period or "").strip()
    mm = _MONTH_RE.fullmatch(clean)
    if not mm or mm.group(2).lower() not in _MONTH_TO_NUM:
        return None
    start, _ = period_bounds(clean, fy_start_month=m)
    return fiscal_quarter_for_date(start, fy_start_month=m)


def period_bounds(
    period: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[date, date]:
    """Resolve `FY27 Q4` or `FY27 Nov` to exact inclusive `(start_date, end_date)`."""
    m = validate_fy_start_month(fy_start_month)
    clean = str(period or "").strip()

    qm = _QUARTER_RE.fullmatch(clean)
    if qm:
        fy_raw = int(qm.group(1))
        fy = 2000 + fy_raw if len(qm.group(1)) == 2 else fy_raw
        q = int(qm.group(2))
        fy_start_year = fy - 1 if m > 1 else fy
        start_total = fy_start_year * 12 + (m - 1) + (q - 1) * 3
        end_total = start_total + 2
        sy, sm = divmod(start_total, 12)
        ey, em = divmod(end_total, 12)
        last_day = calendar.monthrange(ey, em + 1)[1]
        return date(sy, sm + 1, 1), date(ey, em + 1, last_day)

    mm = _MONTH_RE.fullmatch(clean)
    if mm:
        fy_raw = int(mm.group(1))
        fy = 2000 + fy_raw if len(mm.group(1)) == 2 else fy_raw
        mon = _MONTH_TO_NUM.get(mm.group(2).lower())
        if mon is not None:
            cal_year = (fy - 1 if (m > 1 and mon >= m) else fy)
            last_day = calendar.monthrange(cal_year, mon)[1]
            return date(cal_year, mon, 1), date(cal_year, mon, last_day)

    raise ValueError(f"Unsupported fiscal period format: {period!r}")


def shift_period(
    period: str,
    offset: int,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> str:
    """Shift a fiscal quarter (e.g. 'FY27 Q4') or fiscal month (e.g. 'FY27 Nov') by offset steps."""
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("offset must be an integer")
    m = validate_fy_start_month(fy_start_month)
    start, _ = period_bounds(period, fy_start_month=m)
    monthly = not period.split()[1].startswith("Q")
    step_months = 1 if monthly else 3
    total_months = start.year * 12 + (start.month - 1) + offset * step_months
    year, month0 = divmod(total_months, 12)
    return period_label(date(year, month0 + 1, 1), monthly=monthly, fy_start_month=m)


def next_quarter(
    period: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> str:
    """Validate a fiscal quarter label and return the immediately following fiscal quarter."""
    m = validate_fy_start_month(fy_start_month)
    period_bounds(period, fy_start_month=m)
    if not period.split()[1].startswith("Q"):
        raise ValueError("next_quarter requires a fiscal quarter such as FY27 Q4")
    return shift_period(period, 1, fy_start_month=m)


def trailing_completed_quarters(
    as_of: date,
    count: int = 4,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> list[str]:
    """Return `count` completed fiscal quarters strictly before the quarter containing `as_of`, oldest-first."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("count must be a non-negative integer")
    m = validate_fy_start_month(fy_start_month)
    if count == 0:
        return []
    current_q = period_label(as_of, monthly=False, fy_start_month=m)
    return [shift_period(current_q, -i, fy_start_month=m) for i in range(count, 0, -1)]


def horizon_offset(
    as_of: date,
    period: str,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> dict[str, object]:
    """Describe `as_of` relative to a fiscal quarter or month's start and end dates."""
    m = validate_fy_start_month(fy_start_month)
    start, end = period_bounds(period, fy_start_month=m)
    monthly = not period.split()[1].startswith("Q")
    canonical = period_label(start, monthly=monthly, fy_start_month=m)
    days_to_start = max(0, (start - as_of).days)
    days_to_end = max(0, (end - as_of).days)
    return {
        "period": canonical,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "period_days": (end - start).days + 1,
        "signed_offset_days": (as_of - start).days,
        "days_to_start": days_to_start,
        "days_to_end": days_to_end,
        "weeks_to_start": Decimal(days_to_start) / Decimal(7),
        "weeks_to_end": Decimal(days_to_end) / Decimal(7),
        "is_future_period": as_of < start,
    }


def horizon_date_for_quarter(
    quarter: str,
    signed_offset_days: int,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> date:
    """Map a signed day offset from quarter start onto a historical/target fiscal quarter."""
    if isinstance(signed_offset_days, bool) or not isinstance(signed_offset_days, int):
        raise ValueError("signed_offset_days must be an integer")
    m = validate_fy_start_month(fy_start_month)
    start, end = period_bounds(quarter, fy_start_month=m)
    if not quarter.split()[1].startswith("Q"):
        raise ValueError("horizon_date_for_quarter requires a fiscal quarter such as FY27 Q4")
    max_offset = (end - start).days
    if signed_offset_days >= max_offset:
        return end
    return start + timedelta(days=signed_offset_days)


@dataclass(frozen=True)
class PeriodSpec:
    """Canonical fiscal period descriptor (label, unit, inclusive [start, end] date bounds)."""

    label: str
    unit: str
    start: date
    end: date

    @property
    def total_days(self) -> int:
        return max(1, (self.end - self.start).days + 1)

    @property
    def forecast_period(self) -> str:
        return "monthly" if self.unit == "month" else "quarterly"


def normalize_period_unit(value: str | None, *, default: str = "quarter") -> str:
    """Normalize period/horizon config values (`monthly`/`month` -> `month`, `quarterly`/`quarter` -> `quarter`)."""
    raw = str(value or "").strip().lower()
    if not raw:
        return default
    if raw in {"month", "monthly"}:
        return "month"
    if raw in {"quarter", "quarterly"}:
        return "quarter"
    return default


def period_unit_for_label(period: str) -> str:
    """Infer canonical period unit (`month` or `quarter`) from a fiscal period label."""
    clean = str(period or "").strip()
    if _QUARTER_RE.fullmatch(clean):
        return "quarter"
    mm = _MONTH_RE.fullmatch(clean)
    if mm and mm.group(2).lower() in _MONTH_TO_NUM:
        return "month"
    raise ValueError(f"Unsupported fiscal period format: {period!r}")


def period_ordinal(
    day: date,
    *,
    unit: str = "quarter",
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> int:
    """Return a strictly monotonic integer ordinal for the month or fiscal quarter containing `day`."""
    m = validate_fy_start_month(fy_start_month)
    u = normalize_period_unit(unit)
    if u == "month":
        return day.year * 12 + (day.month - 1)
    fy = fiscal_year_for_date(day, fy_start_month=m)
    q_idx = ((day.month - m) % 12) // 3
    return fy * 4 + q_idx


def period_label_for_unit(
    day: date,
    *,
    unit: str = "quarter",
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> str:
    """Format `day` as a canonical fiscal month (`FY27 Nov`) or fiscal quarter (`FY27 Q4`)."""
    u = normalize_period_unit(unit)
    return period_label(day, monthly=(u == "month"), fy_start_month=fy_start_month)


def prior_periods(
    current_period: str,
    count: int,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> list[tuple[str, date, date]]:
    """Return up to `count` completed prior fiscal periods (months or quarters), most recent first."""
    if count <= 0:
        return []
    m = validate_fy_start_month(fy_start_month)
    period_unit_for_label(current_period)
    out: list[tuple[str, date, date]] = []
    for offset in range(1, count + 1):
        prev_label = shift_period(current_period, -offset, fy_start_month=m)
        prev_start, prev_end = period_bounds(prev_label, fy_start_month=m)
        out.append((prev_label, prev_start, prev_end))
    return out


def resolve_period_spec(
    period: str | None = None,
    *,
    as_of_date: date,
    unit: str = "quarter",
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> PeriodSpec:
    """Resolve an optional explicit period label (or `as_of_date` + `unit`) into a canonical `PeriodSpec`."""
    m = validate_fy_start_month(fy_start_month)
    clean = str(period or "").strip()
    if clean:
        u = period_unit_for_label(clean)
        start, end = period_bounds(clean, fy_start_month=m)
        canonical = period_label_for_unit(start, unit=u, fy_start_month=m)
        return PeriodSpec(label=canonical, unit=u, start=start, end=end)
    u = normalize_period_unit(unit)
    canonical = period_label_for_unit(as_of_date, unit=u, fy_start_month=m)
    start, end = period_bounds(canonical, fy_start_month=m)
    return PeriodSpec(label=canonical, unit=u, start=start, end=end)
