"""Pure Decimal pacing curve math for Sales Analytics forks.

Zero database or network I/O. Computes expected cumulative plan fractions across
a fiscal quarter for linear pace (default, bit-for-bit compatible with ForkOps
07 §9) as well as monthly weights (e.g., 20/20/60), weekly weights, piecewise
day checkpoints, business-day schedules, and empirical trailing-quarter curves.
"""

from __future__ import annotations

import calendar as std_calendar
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.config_hooks import (
    MAX_HOOK_LABEL_CHARS,
    parse_sql_pacing_curve_rows,
    validate_hook_query_ref,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    active_workspace_timezone,
    local_date,
    validate_fy_start_month,
)


def _shift_quarter(start: date, offset: int) -> date:
    months = start.year * 12 + start.month - 1 + offset * 3
    year, month = divmod(months, 12)
    return date(year, month + 1, 1)


def _deal_day(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not hasattr(value, "hour"):
        return value
    return local_date(value, timezone_name=active_workspace_timezone())


def _deal_amount(deal: Mapping[str, Any]) -> Decimal | None:
    raw = (deal.get("revenue_fields") or {}).get("amount") if isinstance(deal.get("revenue_fields"), Mapping) else deal.get("amount")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = Decimal(str(raw))
        return dec if dec.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


deal_amount = _deal_amount
deal_day = _deal_day
shift_quarter = _shift_quarter

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z", re.ASCII)

CURVE_TYPES: frozenset[str] = frozenset({
    "linear",
    "monthly_weights",
    "week_weights",
    "day_points",
    "business_days",
    "historical_empirical",
    "sql_query",
})
INTRA_MODES: frozenset[str] = frozenset({"even_days", "business_days"})
EMPIRICAL_GRANULARITIES: frozenset[str] = frozenset({"monthly", "daily"})
MAX_HOLIDAYS = 31
MAX_DAY_POINTS = 95
MIN_WEEK_WEIGHTS = 2
MAX_WEEK_WEIGHTS = 14


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return Decimal(str(value))
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _fmt_weight(val: Decimal) -> str:
    pct = (val * HUNDRED).quantize(Decimal("0.1"))
    if pct == pct.to_integral_value():
        return str(int(pct))
    return f"{pct:.1f}".rstrip("0").rstrip(".")


def _parse_holidays(raw: Any, field: str = "pacing.curve.holidays") -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{field} must be a list of ISO dates (YYYY-MM-DD)")
    if len(raw) > MAX_HOLIDAYS:
        raise ValueError(f"{field} supports at most {MAX_HOLIDAYS} holiday dates")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not DATE_RE.fullmatch(item.strip()):
            raise ValueError(f"{field} entries must be ISO dates (YYYY-MM-DD), got {item!r}")
        iso = item.strip()
        try:
            date.fromisoformat(iso)
        except ValueError:
            raise ValueError(f"{field} contains invalid calendar date {iso!r}") from None
        if iso not in seen:
            seen.add(iso)
            out.append(iso)
    return sorted(out)


def _validate_weights(
    raw: Any,
    *,
    field: str,
    exact_len: int | None = None,
    min_len: int | None = None,
    max_len: int | None = None,
) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{field} must be a non-empty list of numbers")
    if exact_len is not None and len(raw) != exact_len:
        raise ValueError(
            f"{field} must have exactly {exact_len} weights (e.g., [20, 20, 60] for months 1, 2, and 3)"
        )
    if min_len is not None and len(raw) < min_len:
        raise ValueError(f"{field} must have at least {min_len} weights")
    if max_len is not None and len(raw) > max_len:
        raise ValueError(f"{field} supports at most {max_len} weights")
    decimals: list[Decimal] = []
    for idx, item in enumerate(raw):
        val = _dec(item)
        if val is None or val < ZERO:
            raise ValueError(f"{field}[{idx}] must be a non-negative finite number")
        decimals.append(val)
    total = sum(decimals, ZERO)
    if total <= ZERO:
        raise ValueError(f"{field} must contain at least one positive weight")
    if abs(total - HUNDRED) <= Decimal("0.05"):
        return [round(float(v), 4) for v in decimals]
    if abs(total - ONE) <= Decimal("0.001"):
        return [round(float(v * HUNDRED), 4) for v in decimals]
    raise ValueError(
        f"{field} must sum to 100 (percentages, e.g. [20, 20, 60]) or 1.0 (fractions, e.g. [0.2, 0.2, 0.6]); got {float(total):g}"
    )


def validate_pacing_curve_spec(raw: Any) -> dict[str, Any]:
    """Validate and canonicalize a pacing curve specification."""
    if raw is None:
        return {"type": "linear"}
    if not isinstance(raw, Mapping):
        raise ValueError(
            "pacing.curve must be an object with 'type' in "
            f"{sorted(CURVE_TYPES)}"
        )
    ctype = raw.get("type")
    if ctype == "sql":
        ctype = "sql_query"
    if not isinstance(ctype, str) or ctype not in CURVE_TYPES:
        raise ValueError(
            f"pacing.curve.type must be one of: {', '.join(sorted(CURVE_TYPES))}"
        )

    if ctype == "linear":
        extra = sorted(set(raw.keys()) - {"type"})
        if extra:
            raise ValueError(f"Unknown field(s) in linear pacing.curve: {', '.join(extra)}")
        return {"type": "linear"}

    if ctype == "monthly_weights":
        extra = sorted(set(raw.keys()) - {"type", "weights", "intra_month", "holidays"})
        if extra:
            raise ValueError(f"Unknown field(s) in monthly_weights pacing.curve: {', '.join(extra)}")
        weights = _validate_weights(raw.get("weights"), field="pacing.curve.weights", exact_len=3)
        intra = raw.get("intra_month", "even_days")
        if not isinstance(intra, str) or intra not in INTRA_MODES:
            raise ValueError(f"pacing.curve.intra_month must be one of: {', '.join(sorted(INTRA_MODES))}")
        holidays = _parse_holidays(raw.get("holidays"))
        out: dict[str, Any] = {"type": "monthly_weights", "weights": weights, "intra_month": intra}
        if holidays:
            out["holidays"] = holidays
        return out

    if ctype == "week_weights":
        extra = sorted(set(raw.keys()) - {"type", "weights", "intra_week", "holidays"})
        if extra:
            raise ValueError(f"Unknown field(s) in week_weights pacing.curve: {', '.join(extra)}")
        weights = _validate_weights(
            raw.get("weights"),
            field="pacing.curve.weights",
            min_len=MIN_WEEK_WEIGHTS,
            max_len=MAX_WEEK_WEIGHTS,
        )
        intra = raw.get("intra_week", "even_days")
        if not isinstance(intra, str) or intra not in INTRA_MODES:
            raise ValueError(f"pacing.curve.intra_week must be one of: {', '.join(sorted(INTRA_MODES))}")
        holidays = _parse_holidays(raw.get("holidays"))
        out = {"type": "week_weights", "weights": weights, "intra_week": intra}
        if holidays:
            out["holidays"] = holidays
        return out

    if ctype == "day_points":
        extra = sorted(set(raw.keys()) - {"type", "points"})
        if extra:
            raise ValueError(f"Unknown field(s) in day_points pacing.curve: {', '.join(extra)}")
        raw_pts = raw.get("points")
        if not isinstance(raw_pts, list) or not raw_pts:
            raise ValueError("pacing.curve.points must be a non-empty list of {day, cum_pct} objects")
        if len(raw_pts) > MAX_DAY_POINTS:
            raise ValueError(f"pacing.curve.points supports at most {MAX_DAY_POINTS} checkpoints")
        pts: list[dict[str, Any]] = []
        prev_day = 0
        prev_pct = ZERO
        for idx, pt in enumerate(raw_pts):
            if not isinstance(pt, Mapping):
                raise ValueError(f"pacing.curve.points[{idx}] must be an object with 'day' and 'cum_pct'")
            pt_extra = sorted(set(pt.keys()) - {"day", "cum_pct"})
            if pt_extra:
                raise ValueError(f"Unknown field(s) in pacing.curve.points[{idx}]: {', '.join(pt_extra)}")
            day_val = pt.get("day")
            if isinstance(day_val, bool) or not isinstance(day_val, int) or day_val < 1 or day_val > 100:
                raise ValueError(f"pacing.curve.points[{idx}].day must be an integer between 1 and 100")
            if day_val <= prev_day:
                raise ValueError("pacing.curve.points must have strictly increasing 'day' values")
            pct_val = _dec(pt.get("cum_pct"))
            if pct_val is None or pct_val < ZERO or pct_val > HUNDRED:
                raise ValueError(f"pacing.curve.points[{idx}].cum_pct must be between 0 and 100")
            if pct_val < prev_pct:
                raise ValueError("pacing.curve.points must have monotonically non-decreasing 'cum_pct' values")
            prev_day = day_val
            prev_pct = pct_val
            pts.append({"day": day_val, "cum_pct": round(float(pct_val), 4)})
        return {"type": "day_points", "points": pts}

    if ctype == "business_days":
        extra = sorted(set(raw.keys()) - {"type", "exclude_weekends", "holidays"})
        if extra:
            raise ValueError(f"Unknown field(s) in business_days pacing.curve: {', '.join(extra)}")
        excl = raw.get("exclude_weekends", True)
        if not isinstance(excl, bool):
            raise ValueError("pacing.curve.exclude_weekends must be a boolean")
        holidays = _parse_holidays(raw.get("holidays"))
        out = {"type": "business_days", "exclude_weekends": excl}
        if holidays:
            out["holidays"] = holidays
        return out

    if ctype == "sql_query":
        extra = sorted(set(raw.keys()) - {"type", "query_ref", "label", "intra_month", "holidays"})
        if extra:
            raise ValueError(f"Unknown field(s) in sql_query pacing.curve: {', '.join(extra)}")
        query_ref = validate_hook_query_ref(raw.get("query_ref"), "pacing.curve.query_ref")
        out_sql: dict[str, Any] = {"type": "sql_query", "query_ref": query_ref}
        if raw.get("label") is not None:
            lbl = raw["label"]
            if not isinstance(lbl, str) or not lbl.strip():
                raise ValueError("pacing.curve.label must be a non-empty string")
            cleaned_lbl = " ".join(lbl.strip().split())
            if len(cleaned_lbl) > MAX_HOOK_LABEL_CHARS:
                raise ValueError(f"pacing.curve.label must be at most {MAX_HOOK_LABEL_CHARS} characters")
            out_sql["label"] = cleaned_lbl
        if raw.get("intra_month") is not None:
            intra_s = raw["intra_month"]
            if not isinstance(intra_s, str) or intra_s not in INTRA_MODES:
                raise ValueError(f"pacing.curve.intra_month must be one of: {', '.join(sorted(INTRA_MODES))}")
            out_sql["intra_month"] = intra_s
        holidays_s = _parse_holidays(raw.get("holidays"))
        if holidays_s:
            out_sql["holidays"] = holidays_s
        return out_sql

    # historical_empirical
    extra = sorted(set(raw.keys()) - {"type", "lookback_quarters", "granularity"})
    if extra:
        raise ValueError(f"Unknown field(s) in historical_empirical pacing.curve: {', '.join(extra)}")
    lookback = raw.get("lookback_quarters", 4)
    if isinstance(lookback, bool) or not isinstance(lookback, int) or not 1 <= lookback <= 12:
        raise ValueError("pacing.curve.lookback_quarters must be an integer between 1 and 12")
    gran = raw.get("granularity", "monthly")
    if not isinstance(gran, str) or gran not in EMPIRICAL_GRANULARITIES:
        raise ValueError(
            f"pacing.curve.granularity must be one of: {', '.join(sorted(EMPIRICAL_GRANULARITIES))}"
        )
    return {
        "type": "historical_empirical",
        "lookback_quarters": lookback,
        "granularity": gran,
    }


def _quarter_month_spans(start: date, end: date) -> list[tuple[date, date, int]]:
    spans: list[tuple[date, date, int]] = []
    cur = start
    while cur <= end:
        last_dom = std_calendar.monthrange(cur.year, cur.month)[1]
        m_end = min(end, date(cur.year, cur.month, last_dom))
        spans.append((cur, m_end, (m_end - cur).days + 1))
        cur = m_end + timedelta(days=1)
    return spans


def _normalize_dec_weights(weights: Sequence[float | Decimal]) -> list[Decimal]:
    decs = [Decimal(str(w)) for w in weights]
    total = sum(decs, ZERO)
    if total <= ZERO:
        return [ONE / Decimal(len(decs)) for _ in decs]
    return [w / total for w in decs]


def _fill_weighted_spans(
    spans: Sequence[tuple[date, date, int]],
    norm_weights: Sequence[Decimal],
    *,
    intra_mode: str,
    holiday_dates: frozenset[date],
) -> tuple[Decimal, ...]:
    fractions: list[Decimal] = []
    prior_cum = ZERO
    for idx, (s_start, _s_end, s_days) in enumerate(spans):
        w = norm_weights[idx]
        if intra_mode == "business_days":
            active_flags = [
                (s_start + timedelta(days=offset)).weekday() < 5
                and (s_start + timedelta(days=offset)) not in holiday_dates
                for offset in range(s_days)
            ]
            active_total = sum(1 for flag in active_flags if flag)
            if active_total > 0:
                seen = 0
                for flag in active_flags:
                    if flag:
                        seen += 1
                    fractions.append(prior_cum + w * Decimal(seen) / Decimal(active_total))
                prior_cum += w
                continue
        for k in range(1, s_days + 1):
            fractions.append(prior_cum + w * Decimal(k) / Decimal(s_days))
        prior_cum += w
    if fractions:
        fractions[-1] = ONE
    return tuple(fractions)


def _linear_fractions(total_days: int) -> tuple[Decimal, ...]:
    return tuple(
        ONE if d == total_days else Decimal(d) / Decimal(total_days)
        for d in range(1, total_days + 1)
    )


@dataclass(frozen=True)
class ResolvedPacingCurve:
    spec: dict[str, Any]
    curve_type: str
    is_linear: bool
    short_label: str
    description: str
    daily_fractions: tuple[Decimal, ...]
    monthly_breakdown: tuple[dict[str, Any], ...] = ()
    fallback_reason: str | None = None

    @property
    def days(self) -> int:
        return len(self.daily_fractions)

    def expected_fraction(self, day: int) -> Decimal:
        if day <= 0 or not self.daily_fractions:
            return ZERO
        if day >= len(self.daily_fractions):
            return ONE
        return self.daily_fractions[day - 1]

    def to_metadata(self) -> dict[str, Any]:
        return {
            "type": self.curve_type,
            "is_linear": self.is_linear,
            "label": self.short_label,
            "description": self.description,
            "spec": dict(self.spec),
            "monthly_breakdown": [dict(m) for m in self.monthly_breakdown],
            **({"fallback_reason": self.fallback_reason} if self.fallback_reason else {}),
        }


def _build_monthly_breakdown(
    spans: Sequence[tuple[date, date, int]],
    daily_fractions: Sequence[Decimal],
) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    day_cursor = 0
    prev_cum = ZERO
    for s_start, s_end, s_days in spans:
        day_cursor += s_days
        end_cum = daily_fractions[min(day_cursor, len(daily_fractions)) - 1] if daily_fractions else ZERO
        share = end_cum - prev_cum
        prev_cum = end_cum
        out.append({
            "month": s_start.strftime("%b %Y"),
            "start": s_start.isoformat(),
            "end": s_end.isoformat(),
            "days": s_days,
            "weight_pct": round(float(share * HUNDRED), 1),
        })
    return tuple(out)


def resolve_pacing_curve(
    curve_spec: Mapping[str, Any] | None,
    start: date,
    end: date,
    *,
    historical_deals: Sequence[Mapping[str, Any]] | None = None,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    sql_curve_rows: Sequence[Mapping[str, Any]] | None = None,
    sql_curve_error: str | None = None,
) -> ResolvedPacingCurve:
    """Resolve a validated pacing curve into exact daily cumulative Decimal fractions."""
    if end < start:
        raise ValueError("Quarter end date precedes start date")
    canonical = validate_pacing_curve_spec(curve_spec)
    ctype = canonical["type"]
    total_days = (end - start).days + 1
    month_spans = _quarter_month_spans(start, end)
    holidays = frozenset(date.fromisoformat(h) for h in canonical.get("holidays", ()))

    if ctype == "linear":
        fracs = _linear_fractions(total_days)
        return ResolvedPacingCurve(
            spec=canonical,
            curve_type="linear",
            is_linear=True,
            short_label="even pace",
            description="Straight-line calendar-day pacing across the quarter.",
            daily_fractions=fracs,
            monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        )

    if ctype == "monthly_weights":
        norm_w = _normalize_dec_weights(canonical["weights"])
        if len(month_spans) == 3:
            fracs = _fill_weighted_spans(
                month_spans,
                norm_w,
                intra_mode=canonical.get("intra_month", "even_days"),
                holiday_dates=holidays,
            )
        else:
            fracs = _linear_fractions(total_days)
        tag = "/".join(_fmt_weight(w) for w in norm_w)
        intra_note = (
            "business days within each month"
            if canonical.get("intra_month") == "business_days"
            else "evenly across each month's days"
        )
        return ResolvedPacingCurve(
            spec=canonical,
            curve_type="monthly_weights",
            is_linear=False,
            short_label=f"{tag} plan",
            description=f"Monthly plan {tag}% spread {intra_note}.",
            daily_fractions=fracs,
            monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        )

    if ctype == "week_weights":
        norm_w = _normalize_dec_weights(canonical["weights"])
        k = len(norm_w)
        week_spans: list[tuple[date, date, int]] = []
        if (k - 1) * 7 < total_days <= k * 7 + 2:
            cur = start
            for idx in range(k):
                rem_days = (end - cur).days + 1
                span_len = rem_days if idx == k - 1 else min(7, rem_days)
                s_end = cur + timedelta(days=span_len - 1)
                week_spans.append((cur, s_end, span_len))
                cur = s_end + timedelta(days=1)
        else:
            base, rem = divmod(total_days, k)
            cur = start
            for idx in range(k):
                span_len = base + (1 if idx < rem else 0)
                s_end = cur + timedelta(days=span_len - 1)
                week_spans.append((cur, s_end, span_len))
                cur = s_end + timedelta(days=1)
        fracs = _fill_weighted_spans(
            week_spans,
            norm_w,
            intra_mode=canonical.get("intra_week", "even_days"),
            holiday_dates=holidays,
        )
        return ResolvedPacingCurve(
            spec=canonical,
            curve_type="week_weights",
            is_linear=False,
            short_label=f"{k}-week plan",
            description=f"Custom {k}-week pacing curve across the quarter.",
            daily_fractions=fracs,
            monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        )

    if ctype == "day_points":
        anchors: list[tuple[int, Decimal]] = [(0, ZERO)]
        for pt in canonical["points"]:
            d_val = min(total_days, int(pt["day"]))
            f_val = Decimal(str(pt["cum_pct"])) / HUNDRED
            if d_val == anchors[-1][0]:
                anchors[-1] = (d_val, max(anchors[-1][1], f_val))
            else:
                anchors.append((d_val, max(anchors[-1][1], f_val)))
        if anchors[-1][0] < total_days:
            anchors.append((total_days, ONE))
        else:
            anchors[-1] = (total_days, ONE)
        fracs_list: list[Decimal] = []
        seg_idx = 0
        for d in range(1, total_days + 1):
            while seg_idx + 1 < len(anchors) and d > anchors[seg_idx + 1][0]:
                seg_idx += 1
            d0, f0 = anchors[seg_idx]
            d1, f1 = anchors[min(seg_idx + 1, len(anchors) - 1)]
            if d1 <= d0:
                fracs_list.append(f1)
            else:
                fracs_list.append(f0 + (f1 - f0) * Decimal(d - d0) / Decimal(d1 - d0))
        if fracs_list:
            fracs_list[-1] = ONE
        fracs = tuple(fracs_list)
        return ResolvedPacingCurve(
            spec=canonical,
            curve_type="day_points",
            is_linear=False,
            short_label="custom plan",
            description=f"Custom {len(canonical['points'])}-point cumulative pacing curve.",
            daily_fractions=fracs,
            monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        )

    if ctype == "business_days":
        excl_wknd = bool(canonical.get("exclude_weekends", True))
        active_flags = [
            (not excl_wknd or (start + timedelta(days=i)).weekday() < 5)
            and (start + timedelta(days=i)) not in holidays
            for i in range(total_days)
        ]
        total_active = sum(1 for f in active_flags if f)
        if total_active <= 0:
            fracs = _linear_fractions(total_days)
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="business_days",
                is_linear=True,
                short_label="even pace",
                description="Business-day schedule had no active days; fell back to linear pace.",
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
                fallback_reason="No active business days in period; fell back to linear pace.",
            )
        seen = 0
        fracs_list = []
        for flag in active_flags:
            if flag:
                seen += 1
            fracs_list.append(Decimal(seen) / Decimal(total_active))
        fracs_list[-1] = ONE
        fracs = tuple(fracs_list)
        hol_note = f" excluding {len(holidays)} holiday(s)" if holidays else ""
        return ResolvedPacingCurve(
            spec=canonical,
            curve_type="business_days",
            is_linear=False,
            short_label="business-day plan",
            description=f"Paced evenly across {total_active} business days{hol_note}.",
            daily_fractions=fracs,
            monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        )

    if ctype == "sql_query":
        qref = canonical["query_ref"]
        custom_label = canonical.get("label")
        if sql_curve_error:
            fracs = _linear_fractions(total_days)
            reason = f"SQL pacing curve query '{qref}' failed ({sql_curve_error}); using linear pace."
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="sql_query",
                is_linear=True,
                short_label="even pace",
                description=reason,
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
                fallback_reason=reason,
            )
        if not sql_curve_rows:
            fracs = _linear_fractions(total_days)
            reason = f"SQL pacing curve query '{qref}' returned 0 rows; using linear pace."
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="sql_query",
                is_linear=True,
                short_label="even pace",
                description=reason,
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
                fallback_reason=reason,
            )
        try:
            parsed = parse_sql_pacing_curve_rows(sql_curve_rows, query_ref=qref)
        except ValueError as exc:
            fracs = _linear_fractions(total_days)
            reason = f"SQL pacing curve query '{qref}' returned invalid rows ({exc}); using linear pace."
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="sql_query",
                is_linear=True,
                short_label="even pace",
                description=reason,
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
                fallback_reason=reason,
            )
        if parsed["shape"] == "monthly_weights":
            norm_w = _normalize_dec_weights(parsed["weights"])
            if len(month_spans) == 3:
                fracs = _fill_weighted_spans(
                    month_spans,
                    norm_w,
                    intra_mode=canonical.get("intra_month", "even_days"),
                    holiday_dates=holidays,
                )
            else:
                fracs = _linear_fractions(total_days)
            tag = "/".join(_fmt_weight(w) for w in norm_w)
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="sql_query",
                is_linear=False,
                short_label=custom_label or f"{tag} plan",
                description=f"SQL-computed monthly pacing curve ({tag}%) from '{qref}'.",
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
            )
        if parsed["shape"] == "day_points":
            anchors_s: list[tuple[int, Decimal]] = [(0, ZERO)]
            for pt in parsed["points"]:
                d_val = min(total_days, int(pt["day"]))
                f_val = pt["cum_pct"] / HUNDRED
                if d_val == anchors_s[-1][0]:
                    anchors_s[-1] = (d_val, max(anchors_s[-1][1], f_val))
                else:
                    anchors_s.append((d_val, max(anchors_s[-1][1], f_val)))
            if anchors_s[-1][0] < total_days:
                anchors_s.append((total_days, ONE))
            else:
                anchors_s[-1] = (total_days, ONE)
            fracs_s: list[Decimal] = []
            seg_idx_s = 0
            for d in range(1, total_days + 1):
                while seg_idx_s + 1 < len(anchors_s) and d > anchors_s[seg_idx_s + 1][0]:
                    seg_idx_s += 1
                d0, f0 = anchors_s[seg_idx_s]
                d1, f1 = anchors_s[min(seg_idx_s + 1, len(anchors_s) - 1)]
                if d1 <= d0:
                    fracs_s.append(f1)
                else:
                    fracs_s.append(f0 + (f1 - f0) * Decimal(d - d0) / Decimal(d1 - d0))
            if fracs_s:
                fracs_s[-1] = ONE
            fracs = tuple(fracs_s)
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="sql_query",
                is_linear=False,
                short_label=custom_label or "SQL plan",
                description=f"SQL-computed {len(parsed['points'])}-point pacing curve from '{qref}'.",
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
            )

    # historical_empirical
    _ = validate_fy_start_month(fy_start_month)
    lookback = int(canonical.get("lookback_quarters", 4))
    granularity = str(canonical.get("granularity", "monthly"))
    deals = list(historical_deals or ())
    q_starts = [shift_quarter(start, -offset) for offset in range(lookback, 0, -1)]

    won_deals: list[tuple[date, Decimal]] = []
    for d in deals:
        if d.get("dealstage") != "Closed won" or not d.get("closedate"):
            continue
        cd = deal_day(d.get("closedate"))
        amt = deal_amount(d)
        if amt is None:
            amt = _dec(d.get("amount"))
        if cd is not None and amt is not None and amt > ZERO:
            won_deals.append((cd, amt))

    if granularity == "monthly" and len(month_spans) == 3:
        m_totals = [ZERO, ZERO, ZERO]
        quarters_used = 0
        wins_used = 0
        for qs in q_starts:
            qe = shift_quarter(qs, 1) - timedelta(days=1)
            q_spans = _quarter_month_spans(qs, qe)
            if len(q_spans) != 3:
                continue
            q_m = [ZERO, ZERO, ZERO]
            q_wins = 0
            for cd, amt in won_deals:
                if qs <= cd <= qe:
                    for m_idx, (ms, me, _) in enumerate(q_spans):
                        if ms <= cd <= me:
                            q_m[m_idx] += amt
                            q_wins += 1
                            break
            if sum(q_m, ZERO) > ZERO:
                quarters_used += 1
                wins_used += q_wins
                for i in range(3):
                    m_totals[i] += q_m[i]
        grand = sum(m_totals, ZERO)
        if grand > ZERO and quarters_used > 0:
            norm_w = [m / grand for m in m_totals]
            fracs = _fill_weighted_spans(
                month_spans,
                norm_w,
                intra_mode="even_days",
                holiday_dates=frozenset(),
            )
            pcts = "/".join(_fmt_weight(w) for w in norm_w)
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="historical_empirical",
                is_linear=False,
                short_label=f"trailing {quarters_used}Q curve",
                description=(
                    f"Empirical monthly curve from trailing {quarters_used} closed quarter(s): "
                    f"{pcts}% (n={wins_used} wins)."
                ),
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
            )
    elif granularity == "daily":
        q_curves: list[list[Decimal]] = []
        wins_used = 0
        for qs in q_starts:
            qe = shift_quarter(qs, 1) - timedelta(days=1)
            q_len = (qe - qs).days + 1
            by_day = [ZERO] * q_len
            q_wins = 0
            for cd, amt in won_deals:
                if qs <= cd <= qe:
                    by_day[(cd - qs).days] += amt
                    q_wins += 1
            q_total = sum(by_day, ZERO)
            if q_total <= ZERO:
                continue
            wins_used += q_wins
            cum_list: list[Decimal] = []
            running = ZERO
            for amt_d in by_day:
                running += amt_d
                cum_list.append(running / q_total)
            aligned: list[Decimal] = []
            for d_idx in range(total_days):
                src_idx = min(d_idx, q_len - 1)
                aligned.append(cum_list[src_idx])
            aligned[-1] = ONE
            q_curves.append(aligned)
        if q_curves:
            n_q = Decimal(len(q_curves))
            avg_fracs = [
                sum((c[d_idx] for c in q_curves), ZERO) / n_q
                for d_idx in range(total_days)
            ]
            # Enforce monotonicity and exact endpoint.
            for idx in range(1, len(avg_fracs)):
                if avg_fracs[idx] < avg_fracs[idx - 1]:
                    avg_fracs[idx] = avg_fracs[idx - 1]
            avg_fracs[-1] = ONE
            fracs = tuple(avg_fracs)
            return ResolvedPacingCurve(
                spec=canonical,
                curve_type="historical_empirical",
                is_linear=False,
                short_label=f"trailing {len(q_curves)}Q curve",
                description=(
                    f"Empirical daily pacing curve averaged across trailing "
                    f"{len(q_curves)} closed quarter(s) (n={wins_used} wins)."
                ),
                daily_fractions=fracs,
                monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
            )

    fracs = _linear_fractions(total_days)
    reason = f"No closed-won bookings in trailing {lookback} closed quarter(s); using linear pace."
    return ResolvedPacingCurve(
        spec=canonical,
        curve_type="historical_empirical",
        is_linear=True,
        short_label="even pace",
        description=reason,
        daily_fractions=fracs,
        monthly_breakdown=_build_monthly_breakdown(month_spans, fracs),
        fallback_reason=reason,
    )
