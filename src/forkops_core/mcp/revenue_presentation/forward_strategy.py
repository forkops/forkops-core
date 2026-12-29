"""Deterministic, server-side forward-looking RevOps & GTM Strategy Analyst engine.

Computes forward-looking commercial outlooks, risk/opportunity diagnostics, and
quantified executive levers over already-computed governed Sales Analytics views,
overview summaries, attention signals, and projected workspace deals.

Strict ForkOps 15 invariants:
- Zero business logic in view JS; all forward strategy math runs server-side here.
- Strictly grounded in actual computed workspace numbers (zero fabricated statistics).
- Honors ``min_sample >= 5``, safe ``Decimal`` math, and ``cannot_compute`` / ``None``
  honesty (never turns unavailable inputs into zero).
- Discloses ``(sample goals)`` whenever ``goal_basis == "sample"``, works honestly
  when ``goal_basis == "none"``, and respects workspace currency formatting.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

from forkops_core.packages.official import import_official_engine

fmt = import_official_engine("sales_analytics", "formatters")

MIN_SAMPLE = 5
HUNDRED = Decimal(100)
DEFAULT_COVERAGE_MULTIPLE = Decimal("3.0")
Q1_CLIFF_RATIO = Decimal("0.85")
OVER_COVERED_FLOOR = Decimal("3.5")
UNDER_COVERED_CEIL = Decimal("2.0")

SUGGESTED_PRIMITIVES: frozenset[str] = frozenset({
    "waterfall",
    "combo",
    "line",
    "bar",
    "dumbbell",
    "distribution",
    "scatter",
    "funnel",
    "heatmap",
})

REC_CATEGORIES: frozenset[str] = frozenset({
    "forecast_risk",
    "deal_rescue",
    "next_quarter_cliff",
    "operating_leverage",
    "strategic_shift",
})

REC_HORIZONS: frozenset[str] = frozenset({
    "this_quarter",
    "next_quarter",
    "structural",
})

_DIM_LABELS: dict[str, str] = {
    "deal_size_band": "Deal size",
    "company_industry": "Industry",
    "company_size": "Company size",
    "deal_type": "Deal type",
    "owner": "Sales rep",
    "original_source": "Acquisition source",
    "use_case": "Use case",
    "sales_motion": "Sales motion",
}

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_FY_Q_RE = re.compile(r"^FY(\d{2}|\d{4})\s+Q([1-4])$")
_Q_ONLY_RE = re.compile(r"\b(Q[1-4])\b")
_MONEY_TOKEN_RE = re.compile(r"^(\d+(?:\.\d+)?)([kmb])?$", re.IGNORECASE)
_CURRENCY_STRIP_RE = re.compile(r"(?:CA\$|A\$|NZ\$|CHF\s*|[A-Z]{3}\s+|[$€£¥])")

_COMMIT_CATEGORIES = frozenset({"commit", "best_case", "best case"})
_LATE_STAGE_TOKENS = (
    "commit",
    "negotiat",
    "contract",
    "proposal",
    "decision",
    "closing",
    "verbal",
    "procurement",
    "legal",
)
_FINAL_CLOSING_TOKENS = (
    "commit",
    "contract",
    "closing",
    "verbal",
)
_EARLY_STAGE_TOKENS = (
    "discovery",
    "qualif",
    "prospect",
    "appointment",
    "intro",
    "lead",
    "mql",
    "sql",
    "sdr",
    "outbound",
    "inbound",
    "new",
)
_RESCUE_SIGNAL_IDS = frozenset({"slipped_deals", "past_due_open", "stale_contact_open"})


@dataclass(frozen=True)
class ForwardCandidate:
    score: float
    theme: str
    dimension: str | None
    item: dict[str, str]


@dataclass(frozen=True)
class _CalendarCtx:
    period: str | None
    short_q: str
    q_start: date | None
    q_end: date | None
    as_of: date | None
    days_left: int | None
    q1_start: date | None
    q1_end: date | None
    q1_label: str
    q1_short: str


@dataclass(frozen=True)
class _SegmentMixResult:
    dimension: str
    total_open: Decimal
    flat_expected_open: Decimal
    mix_expected_open: Decimal
    mix_drag_amount: Decimal
    mix_drag_pct: Decimal | None
    flat_implied_landing: Decimal | None
    mix_adjusted_landing: Decimal | None
    overall_wr_pct: Decimal
    closed_won: Decimal | None
    quota: Decimal | None
    remaining_quota: Decimal | None
    drag_seg_value: str | None
    drag_seg_open: Decimal
    drag_seg_wr_pct: Decimal | None
    drag_seg_closed_n: int
    drag_seg_deal_size: Decimal | None
    drag_seg_deal_size_kind: str
    drag_seg_drag_dollars: Decimal
    drag_seg_open_share_pct: Decimal | None
    best_seg_value: str | None
    best_seg_wr_pct: Decimal | None
    best_seg_closed_n: int
    qualified_count: int


@dataclass(frozen=True)
class _FeasibilityRescueResult:
    days_left: int | None
    median_cycle_days: Decimal | None
    cycle_sample_n: int
    cq_open_total: Decimal | None
    feasible_open_pipeline: Decimal | None
    cycle_at_risk_pipeline: Decimal | None
    cycle_at_risk_count: int
    rescue_cohort_amount: Decimal | None
    rescue_cohort_count: int | None
    rescue_top_k_count: int
    rescue_top_k_amount: Decimal | None
    rescue_top_name: str | None
    rescue_top_amount: Decimal | None
    remaining_quota: Decimal | None


@dataclass(frozen=True)
class _Q1CliffResult:
    q1_label: str
    q1_short: str
    q_plus_1_open_pipeline: Decimal | None
    q_plus_1_open_count: int
    q_plus_1_required_pipeline: Decimal | None
    q_plus_1_shortfall: Decimal | None
    q_plus_1_weekly_creation_target: Decimal | None
    selling_weeks_left: Decimal | None
    median_cycle_days: Decimal | None
    cycle_sample_n: int
    target_bookings: Decimal | None
    target_basis: str | None
    req_multiple: Decimal | None
    used_wr_pct: Decimal | None
    creation_window_closed: bool


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value))
            return d if d.is_finite() else None
        except Exception:
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s or s.lower() in {"cannot_compute", "nan", "inf", "-inf", "infinity", "-infinity"}:
            return None
        try:
            d = Decimal(s)
            return d if d.is_finite() else None
        except Exception:
            return None
    return None


def _int_nonneg(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    d = _dec(value)
    if d is None or d < 0:
        return None
    return int(d)


def _json_money(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _clean(text: str, max_len: int) -> str:
    cleaned = " ".join(_CONTROL_CHAR_RE.sub(" ", str(text or "")).split()).strip()
    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 1:
        return cleaned[:max_len]
    cut = cleaned[: max_len - 1].rstrip(" ,;:-")
    space = cut.rfind(" ")
    if space >= max_len // 2:
        cut = cut[:space].rstrip(" ,;:-")
    return cut + "…"


def _clean_with_suffix(text: str, suffix: str, max_len: int) -> str:
    """Clean and clamp ``text + suffix`` while guaranteeing ``suffix`` is preserved."""
    clean_suffix = " ".join(_CONTROL_CHAR_RE.sub(" ", str(suffix or "")).split()).strip()
    if not clean_suffix:
        return _clean(text, max_len)
    combined = f"{text}{suffix}"
    cleaned_full = " ".join(_CONTROL_CHAR_RE.sub(" ", combined).split()).strip()
    if len(cleaned_full) <= max_len:
        return cleaned_full
    sep = " " if suffix.startswith(" ") else ""
    body_budget = max(1, max_len - len(clean_suffix) - len(sep))
    body = _clean(text, body_budget)
    return f"{body}{sep}{clean_suffix}"[:max_len]


def _finish_sentence(text: str, sample_suffix: str, max_len: int) -> str:
    """Clean a sentence, append optional ``sample_suffix`` + period, and clamp within ``max_len``."""
    stripped = str(text or "").strip().rstrip(".")
    end = f"{sample_suffix}." if sample_suffix else "."
    return _clean_with_suffix(stripped, end, max_len)


def _normalize_goal_basis(goal_basis: Any) -> str:
    raw = str(goal_basis or "none").strip().lower()
    if raw in {"confirmed", "sample", "none"}:
        return raw
    return "none"


def _group_label(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return "Unknown"
    if "_" in text or (text.isupper() and len(text) > 4):
        return text.replace("_", " ").title()
    return text[0].upper() + text[1:] if text[0].islower() else text


def _dim_label(dim_key: str) -> str:
    return _DIM_LABELS.get(dim_key, _group_label(dim_key))


def _format_snake_band(raw: str, currency_code: str | None) -> str | None:
    sym = fmt.currency_symbol(currency_code)
    low = raw.strip().lower()
    m_under = re.fullmatch(r"under_(\d+(?:\.\d+)?)([kmb])?", low)
    if m_under:
        suf = (m_under.group(2) or "").upper()
        return f"<{sym}{m_under.group(1)}{suf}"
    m_over = re.fullmatch(r"over_(\d+(?:\.\d+)?)([kmb])?", low)
    if m_over:
        suf = (m_over.group(2) or "").upper()
        return f"{sym}{m_over.group(1)}{suf}+"
    m_rng = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb])?_to_(\d+(?:\.\d+)?)([kmb])?", low)
    if m_rng:
        s1 = (m_rng.group(2) or "").upper()
        s2 = (m_rng.group(4) or "").upper()
        return f"{sym}{m_rng.group(1)}{s1}–{sym}{m_rng.group(3)}{s2}"
    return None


def _seg_label(dim_key: str, raw_val: Any, owner_labels: Mapping[str, str], currency_code: str | None) -> str:
    raw = str(raw_val or "").strip()
    if dim_key == "owner":
        return str(owner_labels.get(raw) or owner_labels.get(raw.lower()) or raw)
    if dim_key == "deal_size_band":
        snake = _format_snake_band(raw, currency_code)
        if snake is not None:
            return snake
        return fmt.deal_size_label(raw, currency_code=currency_code)
    return _group_label(raw)


def _fmt_pct(val: Decimal, *, signed: bool = False) -> str:
    rounded = float(val)
    return f"{rounded:+.1f}%" if signed else f"{rounded:.1f}%"


def _fmt_pts(val: Decimal, *, signed: bool = True) -> str:
    rounded = float(val)
    return f"{rounded:+.1f} pts" if signed else f"{rounded:.1f} pts"


def _fmt_mult(val: Decimal, *, signed: bool = False) -> str:
    rounded = float(val)
    return f"{rounded:+.1f}x" if signed else f"{rounded:.1f}x"


def _days_adj(value: Decimal | int | None) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    rounded = int(d.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return f"{rounded:,}-day"


def _parse_day(raw: Any) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s or len(s) < 10:
            return None
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _quantile(sorted_vals: Sequence[Decimal], q: float) -> Decimal:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * q
    lo = int(pos)
    hi = min(n - 1, lo + 1)
    frac = Decimal(str(pos - lo))
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _deal_id(deal: Mapping[str, Any]) -> str:
    return str(deal.get("hubspot_id") or deal.get("id") or "").strip()


def _deal_name(deal: Mapping[str, Any]) -> str:
    return str(deal.get("dealname") or deal.get("name") or _deal_id(deal) or "Deal").strip()


def _deal_amount(deal: Mapping[str, Any]) -> Decimal | None:
    for key in ("amount", "effective_amount"):
        val = _dec(deal.get(key))
        if val is not None:
            return val
    rev = deal.get("revenue_fields")
    if isinstance(rev, Mapping):
        return _dec(rev.get("amount"))
    return None


def _is_closed_won(deal: Mapping[str, Any]) -> bool:
    if deal.get("is_closed_won") is True:
        return True
    if str(deal.get("stage_class") or "").strip().lower() == "closed_won":
        return True
    stage = str(deal.get("dealstage") or deal.get("stage_label") or "").strip().lower()
    return stage in {"closed won", "closedwon"}


def _is_closed_lost(deal: Mapping[str, Any]) -> bool:
    if deal.get("is_closed_lost") is True:
        return True
    if str(deal.get("stage_class") or "").strip().lower() == "closed_lost":
        return True
    stage = str(deal.get("dealstage") or deal.get("stage_label") or "").strip().lower()
    return stage in {"closed lost", "closedlost"}


def _is_open_deal(deal: Mapping[str, Any]) -> bool:
    if _is_closed_won(deal) or _is_closed_lost(deal):
        return False
    if deal.get("is_closed") is True:
        return False
    if deal.get("is_open") is True or str(deal.get("stage_class") or "").strip().lower() == "open":
        return True
    stage = str(deal.get("dealstage") or deal.get("stage_label") or "").strip()
    return bool(stage)


def _deal_cycle_days(deal: Mapping[str, Any]) -> Decimal | None:
    explicit = _dec(deal.get("cycle_days"))
    if explicit is not None and Decimal(0) <= explicit <= Decimal(3650):
        return explicit
    c_day = _parse_day(deal.get("createdate"))
    cl_day = _parse_day(deal.get("closedate"))
    if c_day is None or cl_day is None:
        return None
    delta = (cl_day - c_day).days
    if 0 <= delta <= 3650:
        return Decimal(delta)
    return None


def _end_stage_text(raw_stage: Any) -> str:
    s = str(raw_stage or "").strip()
    for arrow in ("→", "->"):
        if arrow in s:
            s = s.rsplit(arrow, 1)[-1].strip()
    return s.lower()


def _is_late_stage_or_commit(deal: Mapping[str, Any]) -> bool:
    fcat = str(deal.get("forecast_category") or "").strip().lower()
    if fcat in _COMMIT_CATEGORIES:
        return True
    stage = _end_stage_text(deal.get("dealstage") or deal.get("stage_label") or deal.get("stage"))
    return any(tok in stage for tok in _LATE_STAGE_TOKENS)


def _is_final_closing_stage(deal: Mapping[str, Any]) -> bool:
    fcat = str(deal.get("forecast_category") or "").strip().lower()
    if fcat == "commit":
        return True
    stage = _end_stage_text(deal.get("dealstage") or deal.get("stage_label") or deal.get("stage"))
    return any(tok in stage for tok in _FINAL_CLOSING_TOKENS)


def _is_early_stage(deal: Mapping[str, Any]) -> bool:
    if _is_late_stage_or_commit(deal):
        return False
    stage = _end_stage_text(deal.get("dealstage") or deal.get("stage_label") or deal.get("stage"))
    return any(tok in stage for tok in _EARLY_STAGE_TOKENS)


def _shift_months(day_val: date, months: int) -> date:
    total = day_val.year * 12 + (day_val.month - 1) + months
    year, month0 = divmod(total, 12)
    return date(year, month0 + 1, 1)


def _next_quarter_label(period: str | None) -> tuple[str, str]:
    if period:
        m = _FY_Q_RE.fullmatch(period.strip())
        if m:
            yr_str, q_str = m.group(1), m.group(2)
            q_num = int(q_str)
            if q_num < 4:
                nxt_q = q_num + 1
                return f"FY{yr_str} Q{nxt_q}", f"Q{nxt_q}"
            nxt_yr = int(yr_str) + 1
            if len(yr_str) == 2:
                nxt_yr_str = f"{nxt_yr % 100:02d}"
            else:
                nxt_yr_str = f"{nxt_yr:04d}"
            return f"FY{nxt_yr_str} Q1", "Q1"
        mq = _Q_ONLY_RE.search(period)
        if mq:
            q_num = int(mq.group(1)[1])
            nxt_q = 1 if q_num == 4 else q_num + 1
            return f"Q{nxt_q}", f"Q{nxt_q}"
    return "Q+1", "Q+1"


def _short_quarter(period: str | None) -> str:
    if period:
        mq = _Q_ONLY_RE.search(period)
        if mq:
            return mq.group(1)
    return "CQ"


def _resolve_calendar(
    views: Mapping[str, Any],
    overview: Mapping[str, Any] | None,
    as_of: str | date | datetime | None,
) -> _CalendarCtx:
    cal = overview.get("calendar") if isinstance(overview, Mapping) and isinstance(overview.get("calendar"), Mapping) else {}
    pacing = views.get("pacing") if isinstance(views.get("pacing"), Mapping) else {}
    cur_p = (
        pacing.get("periods", {}).get("current")
        if isinstance(pacing.get("periods"), Mapping) and isinstance(pacing.get("periods", {}).get("current"), Mapping)
        else {}
    )
    trends = views.get("sales_trends") if isinstance(views.get("sales_trends"), Mapping) else {}
    t_rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
    qtd_row = next((r for r in reversed(t_rows) if isinstance(r, Mapping) and r.get("quarter_to_date")), {})

    period_raw = (
        cal.get("period")
        or cur_p.get("period")
        or pacing.get("period")
        or (views.get("pipeline_movement") or {}).get("period")
        or qtd_row.get("quarter")
    )
    period = str(period_raw).strip() if period_raw else None

    q_start = _parse_day(cal.get("start")) or _parse_day(cur_p.get("start")) or _parse_day(qtd_row.get("start"))
    q_end = _parse_day(cal.get("end")) or _parse_day(cur_p.get("end"))
    if q_end is None and q_start is not None and q_start.day == 1:
        q_end = _shift_months(q_start, 3) - timedelta(days=1)

    as_of_day = (
        _parse_day(as_of)
        or _parse_day(cur_p.get("through"))
        or _parse_day(pacing.get("as_of"))
        or _parse_day((views.get("coverage") or {}).get("as_of"))
        or _parse_day((views.get("where_we_win") or {}).get("as_of"))
        or _parse_day(trends.get("as_of"))
    )
    if as_of_day is None and q_start is not None:
        day_num = _int_nonneg(cal.get("day"))
        if day_num is not None and day_num >= 1:
            as_of_day = q_start + timedelta(days=day_num - 1)

    days_left = _int_nonneg(cal.get("days_left"))
    if days_left is None and q_end is not None and as_of_day is not None:
        days_left = max(0, (q_end - as_of_day).days)

    q1_start: date | None = None
    q1_end: date | None = None
    if q_end is not None:
        q1_start = q_end + timedelta(days=1)
        if q1_start.day == 1:
            q1_end = _shift_months(q1_start, 3) - timedelta(days=1)
        else:
            q1_end = q1_start + timedelta(days=90)

    q1_label, q1_short = _next_quarter_label(period)
    return _CalendarCtx(
        period=period,
        short_q=_short_quarter(period),
        q_start=q_start,
        q_end=q_end,
        as_of=as_of_day,
        days_left=days_left,
        q1_start=q1_start,
        q1_end=q1_end,
        q1_label=q1_label,
        q1_short=q1_short,
    )


def _overall_win_rate(
    views: Mapping[str, Any],
    pipeline_deals: Sequence[Mapping[str, Any]],
) -> tuple[Decimal | None, int]:
    www = views.get("where_we_win")
    if isinstance(www, Mapping):
        overall = www.get("overall")
        if isinstance(overall, Mapping):
            closed_n = _int_nonneg(overall.get("closed_count")) or 0
            wr = _dec(overall.get("win_rate_pct"))
            if closed_n >= MIN_SAMPLE and wr is not None and Decimal(0) <= wr <= HUNDRED:
                return wr, closed_n
            if closed_n > 0:
                # Governed where_we_win explicitly has fewer than MIN_SAMPLE closed deals.
                return None, closed_n

    # Fallback: compute from pipeline_deals closed deals if where_we_win absent/empty.
    won_n = 0
    closed_n = 0
    for d in pipeline_deals:
        if not isinstance(d, Mapping):
            continue
        if _is_closed_won(d):
            won_n += 1
            closed_n += 1
        elif _is_closed_lost(d):
            closed_n += 1
    if closed_n >= MIN_SAMPLE:
        return (Decimal(won_n) / Decimal(closed_n)) * HUNDRED, closed_n
    return None, closed_n


def _historical_median_cycle(
    views: Mapping[str, Any],
    pipeline_deals: Sequence[Mapping[str, Any]],
) -> tuple[Decimal | None, int]:
    trends = views.get("sales_trends")
    if isinstance(trends, Mapping) and trends.get("display_state") in {"ready", None}:
        rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
        closed_rows = [r for r in rows if isinstance(r, Mapping) and not r.get("quarter_to_date")]
        qtd_rows = [r for r in rows if isinstance(r, Mapping) and r.get("quarter_to_date")]
        for r in (*reversed(closed_rows), *reversed(qtd_rows)):
            n = _int_nonneg(r.get("cycle_sample_count")) or 0
            cyc = _dec(r.get("median_cycle_days"))
            if n >= MIN_SAMPLE and cyc is not None and cyc > 0:
                return cyc, n

    won_cycles: list[Decimal] = []
    for d in pipeline_deals:
        if not isinstance(d, Mapping) or not _is_closed_won(d):
            continue
        cd = _deal_cycle_days(d)
        if cd is not None and cd > 0:
            won_cycles.append(cd)
    if len(won_cycles) >= MIN_SAMPLE:
        won_cycles.sort()
        return _quantile(won_cycles, 0.5), len(won_cycles)
    return None, len(won_cycles)


def _extract_goal_numbers(
    views: Mapping[str, Any],
    overview: Mapping[str, Any] | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    cal: _CalendarCtx,
    goal_basis: str,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Return (closed_won, quota, remaining_quota) respecting goal_basis."""
    goal = overview.get("goal") if isinstance(overview, Mapping) and isinstance(overview.get("goal"), Mapping) else {}
    cov = views.get("coverage") if isinstance(views.get("coverage"), Mapping) else {}
    cov_rows = cov.get("rows") if isinstance(cov.get("rows"), Sequence) else []
    team_cov = next((r for r in cov_rows if isinstance(r, Mapping) and r.get("rep") == "team"), {})

    closed_won = _dec(goal.get("closed_won"))
    if closed_won is None:
        closed_won = _dec(team_cov.get("closed_won_to_date"))
    if closed_won is None:
        trends = views.get("sales_trends") if isinstance(views.get("sales_trends"), Mapping) else {}
        t_rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
        qtd = next((r for r in reversed(t_rows) if isinstance(r, Mapping) and r.get("quarter_to_date")), {})
        closed_won = _dec(qtd.get("won_amount"))
        if closed_won is None:
            closed_won = _dec(qtd.get("known_won_amount"))
    if closed_won is None and pipeline_deals and cal.q_start is not None and cal.q_end is not None:
        cq_won = [
            amt
            for d in pipeline_deals
            if isinstance(d, Mapping)
            and _is_closed_won(d)
            and (cday := _parse_day(d.get("closedate"))) is not None
            and cal.q_start <= cday <= cal.q_end
            and (amt := _deal_amount(d)) is not None
        ]
        if cq_won:
            closed_won = sum(cq_won, Decimal(0))

    if goal_basis == "none":
        return closed_won, None, None

    quota = _dec(goal.get("quota"))
    if quota is None:
        quota = _dec(team_cov.get("quota"))
    if quota is None and isinstance(cov.get("team"), Mapping):
        quota = _dec(cov["team"].get("quota_total"))
    if quota is not None and quota <= 0:
        quota = None

    remaining_quota = _dec(goal.get("remaining_quota"))
    if remaining_quota is None:
        remaining_quota = _dec(team_cov.get("remaining_quota"))
    if remaining_quota is None and quota is not None and closed_won is not None:
        remaining_quota = max(Decimal(0), quota - closed_won)
    if remaining_quota is not None and remaining_quota < 0:
        remaining_quota = Decimal(0)

    return closed_won, quota, remaining_quota


def _cq_open_deals(
    pipeline_deals: Sequence[Mapping[str, Any]],
    cal: _CalendarCtx,
) -> list[tuple[Mapping[str, Any], Decimal]]:
    out: list[tuple[Mapping[str, Any], Decimal]] = []
    for d in pipeline_deals:
        if not isinstance(d, Mapping) or not _is_open_deal(d):
            continue
        amt = _deal_amount(d)
        if amt is None or amt <= 0:
            continue
        if cal.q_start is not None and cal.q_end is not None:
            cday = _parse_day(d.get("closedate"))
            if cday is None or not (cal.q_start <= cday <= cal.q_end):
                continue
        out.append((d, amt))
    return out


def _parse_money_token(tok: str, fallback_suffix: str = "") -> Decimal | None:
    m = _MONEY_TOKEN_RE.fullmatch(tok.strip())
    if not m:
        return None
    val = Decimal(m.group(1))
    suf = (m.group(2) or fallback_suffix).lower()
    mult = {"": Decimal(1), "k": Decimal(1_000), "m": Decimal(1_000_000), "b": Decimal(1_000_000_000)}.get(suf)
    return val * mult if mult is not None else None


def _parse_band_bounds(label: str) -> tuple[Decimal | None, Decimal | None] | None:
    s = _CURRENCY_STRIP_RE.sub("", str(label or "").strip()).strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("<"):
        hi = _parse_money_token(low[1:].strip())
        return (None, hi) if hi is not None else None
    if low.startswith("under_"):
        hi = _parse_money_token(low[6:].strip())
        return (None, hi) if hi is not None else None
    if low.endswith("+"):
        lo = _parse_money_token(low[:-1].strip())
        return (lo, None) if lo is not None else None
    if low.startswith("over_"):
        lo = _parse_money_token(low[5:].strip())
        return (lo, None) if lo is not None else None
    for sep in ("–", "-", "_to_"):
        if sep in low:
            parts = low.split(sep, 1)
            if len(parts) == 2:
                hi_raw = parts[1].strip()
                m_hi = _MONEY_TOKEN_RE.fullmatch(hi_raw)
                hi_suf = (m_hi.group(2) or "") if m_hi else ""
                lo = _parse_money_token(parts[0].strip(), fallback_suffix=hi_suf)
                hi = _parse_money_token(hi_raw)
                if lo is not None and hi is not None and hi >= lo:
                    return (lo, hi)
    return None


def _match_band_value(amt: Decimal, band_bounds: Sequence[tuple[str, Decimal | None, Decimal | None]]) -> str | None:
    for raw_val, lo, hi in band_bounds:
        if lo is None and hi is not None and amt < hi:
            return raw_val
        if lo is not None and hi is None and amt >= lo:
            return raw_val
        if lo is not None and hi is not None and lo <= amt < hi:
            return raw_val
    return None


def _deal_dim_raw(deal: Mapping[str, Any], dim_key: str) -> str | None:
    if dim_key == "owner":
        val = deal.get("owner_email") or deal.get("owner")
        return str(val).strip() if val not in (None, "") else None
    sources: list[Mapping[str, Any]] = [deal]
    rev = deal.get("revenue_fields")
    if isinstance(rev, Mapping):
        sources.append(rev)
    cf = deal.get("custom_fields")
    if isinstance(cf, Mapping):
        sources.append(cf)
    keys = (dim_key, "dealtype") if dim_key == "deal_type" else (dim_key,)
    for src in sources:
        for k in keys:
            val = src.get(k)
            if val not in (None, ""):
                return str(val).strip()
    return None


def _make_item(
    *,
    rec_id: str,
    category: str,
    horizon: str,
    eyebrow: str,
    title: str,
    outlook: str,
    driver: str,
    lever: str,
    why_now: str,
    impact_label: str,
    cta_label: str,
    suggested_primitive: str,
    prompt: str,
    sample_suffix: str = "",
) -> dict[str, str]:
    prim = suggested_primitive if suggested_primitive in SUGGESTED_PRIMITIVES else "bar"
    cat = category if category in REC_CATEGORIES else "strategic_shift"
    hor = horizon if horizon in REC_HORIZONS else "this_quarter"
    out_txt = _clean(outlook.rstrip("."), 180)
    drv_txt = _finish_sentence(driver, sample_suffix, 200)
    why_txt = _finish_sentence(why_now, sample_suffix, 280)
    return {
        "id": _clean(rec_id, 64),
        "category": cat,
        "horizon": hor,
        "eyebrow": _clean(eyebrow.upper(), 32),
        "title": _clean(title, 80),
        "outlook": out_txt,
        "driver": drv_txt,
        "lever": _clean(lever.rstrip("."), 220),
        "why_now": why_txt,
        "impact_label": _clean(impact_label, 32),
        "cta_label": _clean(cta_label, 28),
        "suggested_primitive": prim,
        "prompt": _clean(prompt, 520),
    }


# ---------------------------------------------------------------------------
# Model 1: Mix-Adjusted Quarter Landing & Segment Drag
# ---------------------------------------------------------------------------


def _compute_mix_adjusted_landing(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    cal: _CalendarCtx,
    goal_basis: str,
) -> _SegmentMixResult | None:
    www = views.get("where_we_win")
    if not isinstance(www, Mapping) or www.get("display_state") not in {"ready", None}:
        return None
    rows = www.get("rows")
    if not isinstance(rows, Sequence) or not rows:
        return None

    overall_wr_pct, _overall_n = _overall_win_rate(views, pipeline_deals)
    if overall_wr_pct is None:
        return None
    overall_wr = overall_wr_pct / HUNDRED

    closed_won, quota, remaining_quota = _extract_goal_numbers(views, overview, pipeline_deals, cal, goal_basis)
    has_any_open_deals = any(isinstance(d, Mapping) and _is_open_deal(d) for d in pipeline_deals)
    cq_open = _cq_open_deals(pipeline_deals, cal)

    # Team open fallback ONLY when pipeline_deals does not contain open deals at all.
    team_open_fallback: Decimal | None = None
    if not cq_open and not has_any_open_deals:
        ov_cov = overview.get("coverage") if isinstance(overview, Mapping) and isinstance(overview.get("coverage"), Mapping) else {}
        team_open_fallback = _dec(ov_cov.get("open_pipeline"))
        if team_open_fallback is None:
            cov = views.get("coverage") if isinstance(views.get("coverage"), Mapping) else {}
            team_row = next((r for r in (cov.get("rows") or []) if isinstance(r, Mapping) and r.get("rep") == "team"), {})
            team_open_fallback = _dec(team_row.get("open_pipeline"))
        if team_open_fallback is None and isinstance(www.get("open_pipeline"), Mapping):
            team_open_fallback = _dec(www["open_pipeline"].get("open_amount"))

    # Group governed where_we_win rows by dimension.
    dim_rows: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        dim = str(r.get("dimension") or "").strip()
        if dim:
            dim_rows.setdefault(dim, []).append(r)

    open_only_by_dim: dict[str, list[Mapping[str, Any]]] = {}
    open_pipe_meta = www.get("open_pipeline") if isinstance(www.get("open_pipeline"), Mapping) else {}
    for r in open_pipe_meta.get("open_only_rows") or ():
        if isinstance(r, Mapping):
            dim = str(r.get("dimension") or "").strip()
            if dim:
                open_only_by_dim.setdefault(dim, []).append(r)

    results: list[_SegmentMixResult] = []
    for dim in sorted(dim_rows):
        d_rows = dim_rows[dim]
        qualified: dict[str, Mapping[str, Any]] = {}
        qual_lower_map: dict[str, str] = {}
        id_to_seg: dict[str, str] = {}
        for r in d_rows:
            val = str(r.get("value") or "").strip()
            if not val:
                continue
            for did in r.get("open_deal_ids") or ():
                s_did = str(did or "").strip()
                if s_did:
                    id_to_seg[s_did] = val
            if val == "(missing)":
                continue
            closed_n = _int_nonneg(r.get("closed_count")) or 0
            wr = _dec(r.get("win_rate_pct"))
            if closed_n >= MIN_SAMPLE and wr is not None and Decimal(0) <= wr <= HUNDRED:
                qualified[val] = r
                qual_lower_map[val.lower()] = val

        for r in open_only_by_dim.get(dim, ()):
            val = str(r.get("value") or "").strip()
            if val:
                for did in r.get("open_deal_ids") or ():
                    s_did = str(did or "").strip()
                    if s_did and s_did not in id_to_seg:
                        id_to_seg[s_did] = val

        if len(qualified) < 2:
            continue

        # Parse deal-size band ranges once if needed for fallback attribute mapping.
        band_bounds: list[tuple[str, Decimal | None, Decimal | None]] = []
        if dim == "deal_size_band":
            for val in qualified:
                parsed = _parse_band_bounds(val)
                if parsed is not None:
                    band_bounds.append((val, parsed[0], parsed[1]))

        seg_open_amt: dict[str, Decimal] = {}
        seg_open_deals: dict[str, list[Decimal]] = {}
        unqualified_open = Decimal(0)

        if cq_open:
            for deal, amt in cq_open:
                did = _deal_id(deal)
                mapped: str | None = id_to_seg.get(did) if did else None
                if mapped is None:
                    raw_attr = _deal_dim_raw(deal, dim)
                    if raw_attr is not None:
                        mapped = qual_lower_map.get(raw_attr.lower(), raw_attr)
                    elif dim == "deal_size_band" and band_bounds:
                        mapped = _match_band_value(amt, band_bounds)
                if mapped is not None and mapped in qualified:
                    seg_open_amt[mapped] = seg_open_amt.get(mapped, Decimal(0)) + amt
                    seg_open_deals.setdefault(mapped, []).append(amt)
                else:
                    unqualified_open += amt
            total_open = sum(seg_open_amt.values(), Decimal(0)) + unqualified_open
        elif not has_any_open_deals:
            # Fallback to governed where_we_win open_amount or open_share_pct * team_open.
            has_open_amt = any(_dec(r.get("open_amount")) is not None for r in d_rows)
            if has_open_amt:
                for r in d_rows:
                    val = str(r.get("value") or "").strip()
                    oamt = _dec(r.get("open_amount"))
                    if oamt is None or oamt <= 0:
                        continue
                    if val in qualified:
                        seg_open_amt[val] = seg_open_amt.get(val, Decimal(0)) + oamt
                    else:
                        unqualified_open += oamt
                for r in open_only_by_dim.get(dim, ()):
                    oamt = _dec(r.get("open_amount"))
                    if oamt is not None and oamt > 0:
                        unqualified_open += oamt
                total_open = sum(seg_open_amt.values(), Decimal(0)) + unqualified_open
            elif team_open_fallback is not None and team_open_fallback > 0:
                total_share = Decimal(0)
                for r in d_rows:
                    val = str(r.get("value") or "").strip()
                    oshare = _dec(r.get("open_share_pct"))
                    if oshare is None or oshare <= 0:
                        continue
                    if total_share + oshare > HUNDRED:
                        oshare = max(Decimal(0), HUNDRED - total_share)
                    total_share += oshare
                    oamt = team_open_fallback * (oshare / HUNDRED)
                    if val in qualified:
                        seg_open_amt[val] = seg_open_amt.get(val, Decimal(0)) + oamt
                    else:
                        unqualified_open += oamt
                if total_share < HUNDRED:
                    unqualified_open += team_open_fallback * ((HUNDRED - total_share) / HUNDRED)
                total_open = sum(seg_open_amt.values(), Decimal(0)) + unqualified_open
            else:
                continue
        else:
            continue

        if total_open <= 0 or not seg_open_amt:
            continue

        mix_expected_open = unqualified_open * overall_wr
        for seg_val, oamt in seg_open_amt.items():
            seg_wr_pct = _dec(qualified[seg_val].get("win_rate_pct"))
            assert seg_wr_pct is not None
            mix_expected_open += oamt * (seg_wr_pct / HUNDRED)

        flat_expected_open = total_open * overall_wr
        mix_drag_amount = flat_expected_open - mix_expected_open
        mix_drag_pct = (mix_drag_amount / flat_expected_open * HUNDRED) if flat_expected_open > 0 else None

        flat_implied_landing = (closed_won + flat_expected_open) if closed_won is not None else None
        mix_adjusted_landing = (closed_won + mix_expected_open) if closed_won is not None else None

        # Find biggest drag segment (lowest-converting over-indexed segment by dollar drag).
        drag_candidates: list[tuple[Decimal, str, Decimal, Decimal, Mapping[str, Any]]] = []
        for seg_val, oamt in seg_open_amt.items():
            if oamt <= 0:
                continue
            r = qualified[seg_val]
            seg_wr_pct = _dec(r.get("win_rate_pct"))
            assert seg_wr_pct is not None
            if seg_wr_pct < overall_wr_pct:
                drag_d = oamt * ((overall_wr_pct - seg_wr_pct) / HUNDRED)
                drag_candidates.append((drag_d, seg_val, oamt, seg_wr_pct, r))
        drag_candidates.sort(key=lambda t: (-t[0], -t[2], t[1]))

        drag_seg_value: str | None = None
        drag_seg_open = Decimal(0)
        drag_seg_wr_pct: Decimal | None = None
        drag_seg_closed_n = 0
        drag_seg_deal_size: Decimal | None = None
        drag_seg_deal_size_kind = "median"
        drag_seg_drag_dollars = Decimal(0)
        drag_seg_open_share_pct: Decimal | None = None

        if drag_candidates:
            drag_d, seg_val, oamt, seg_wr_pct, r = drag_candidates[0]
            drag_seg_value = seg_val
            drag_seg_open = oamt
            drag_seg_wr_pct = seg_wr_pct
            drag_seg_closed_n = _int_nonneg(r.get("closed_count")) or 0
            drag_seg_drag_dollars = drag_d
            drag_seg_open_share_pct = (oamt / total_open) * HUNDRED if total_open > 0 else None
            # Typical deal size for converting lever dollars into ~N additional wins.
            open_amts = seg_open_deals.get(seg_val)
            if open_amts:
                sorted_amts = sorted(open_amts)
                drag_seg_deal_size = _quantile(sorted_amts, 0.5)
                drag_seg_deal_size_kind = "median"
            else:
                med_sz = _dec(r.get("median_deal_size"))
                if med_sz is not None and med_sz > 0:
                    drag_seg_deal_size = med_sz
                    drag_seg_deal_size_kind = "median"
                else:
                    avg_sz = _dec(r.get("average_deal_size"))
                    if avg_sz is not None and avg_sz > 0:
                        drag_seg_deal_size = avg_sz
                        drag_seg_deal_size_kind = "avg"
                    else:
                        won_amt = _dec(r.get("won_amount"))
                        won_cnt = _int_nonneg(r.get("won_count")) or 0
                        if won_amt is not None and won_amt > 0 and won_cnt > 0:
                            drag_seg_deal_size = won_amt / Decimal(won_cnt)
                            drag_seg_deal_size_kind = "avg"

        # Find highest-converting qualified segment (above overall win rate).
        best_candidates: list[tuple[Decimal, int, str]] = []
        for seg_val, r in qualified.items():
            seg_wr_pct = _dec(r.get("win_rate_pct"))
            assert seg_wr_pct is not None
            if seg_wr_pct > overall_wr_pct:
                best_candidates.append((seg_wr_pct, _int_nonneg(r.get("closed_count")) or 0, seg_val))
        best_candidates.sort(key=lambda t: (-t[0], -t[1], t[2]))

        best_seg_value: str | None = None
        best_seg_wr_pct: Decimal | None = None
        best_seg_closed_n = 0
        if best_candidates:
            best_seg_wr_pct, best_seg_closed_n, best_seg_value = best_candidates[0]

        results.append(
            _SegmentMixResult(
                dimension=dim,
                total_open=total_open,
                flat_expected_open=flat_expected_open,
                mix_expected_open=mix_expected_open,
                mix_drag_amount=mix_drag_amount,
                mix_drag_pct=mix_drag_pct,
                flat_implied_landing=flat_implied_landing,
                mix_adjusted_landing=mix_adjusted_landing,
                overall_wr_pct=overall_wr_pct,
                closed_won=closed_won,
                quota=quota,
                remaining_quota=remaining_quota,
                drag_seg_value=drag_seg_value,
                drag_seg_open=drag_seg_open,
                drag_seg_wr_pct=drag_seg_wr_pct,
                drag_seg_closed_n=drag_seg_closed_n,
                drag_seg_deal_size=drag_seg_deal_size,
                drag_seg_deal_size_kind=drag_seg_deal_size_kind,
                drag_seg_drag_dollars=drag_seg_drag_dollars,
                drag_seg_open_share_pct=drag_seg_open_share_pct,
                best_seg_value=best_seg_value,
                best_seg_wr_pct=best_seg_wr_pct,
                best_seg_closed_n=best_seg_closed_n,
                qualified_count=len(qualified),
            )
        )

    if not results:
        return None

    # Prefer the dimension with the largest positive mix drag (biggest risk to landing);
    # if none has positive drag, pick the largest absolute mix effect deterministically.
    positives = [r for r in results if r.mix_drag_amount > 0]
    pool = positives or results
    pool.sort(key=lambda r: (-abs(r.mix_drag_amount), -r.qualified_count, r.dimension))
    return pool[0]


def _build_mix_adjusted_candidate(
    res: _SegmentMixResult | None,
    *,
    cal: _CalendarCtx,
    owner_labels: Mapping[str, str],
    goal_basis: str,
    currency_code: str | None,
) -> ForwardCandidate | None:
    if res is None or res.mix_drag_amount <= 0 or res.drag_seg_value is None or res.drag_seg_wr_pct is None:
        return None

    drag_pct = res.mix_drag_pct or Decimal(0)
    gap_to_quota = (
        max(Decimal(0), res.quota - res.mix_adjusted_landing)
        if res.quota is not None and res.mix_adjusted_landing is not None
        else None
    )

    material_drag = drag_pct >= Decimal("5.0") or (
        res.quota is not None and res.quota > 0 and res.mix_drag_amount >= res.quota * Decimal("0.03")
    )
    material_miss = (
        gap_to_quota is not None
        and res.quota is not None
        and res.quota > 0
        and gap_to_quota > res.quota * Decimal("0.05")
        and drag_pct >= Decimal("3.0")
    )
    if not (material_drag or material_miss):
        return None

    dim_lbl = _dim_label(res.dimension)
    drag_lbl = _seg_label(res.dimension, res.drag_seg_value, owner_labels, currency_code)
    best_lbl = (
        _seg_label(res.dimension, res.best_seg_value, owner_labels, currency_code)
        if res.best_seg_value is not None
        else None
    )
    period_disp = cal.period or "Current quarter"
    sample_suffix = " (sample goals)" if goal_basis == "sample" and res.quota is not None else ""

    # Quantify one crisp, realistic action lever (never suggest shifting deals into smaller deal_size_band tiers).
    lever_goal_dollars = gap_to_quota if (gap_to_quota is not None and gap_to_quota > 0) else res.mix_drag_amount
    can_shift_dim = res.dimension != "deal_size_band"
    lever = f"Fix {drag_lbl} win rate"
    why_lever = f"rebalance {drag_lbl} mix"

    if res.drag_seg_open > 0:
        pts_for_goal = (lever_goal_dollars / res.drag_seg_open) * HUNDRED
        max_realistic_lift = Decimal("15.0")
        max_feasible_wr = min(Decimal("85.0"), max(res.overall_wr_pct + Decimal("20.0"), res.best_seg_wr_pct or Decimal("70.0")))
        if pts_for_goal > 0 and pts_for_goal <= max_realistic_lift and res.drag_seg_wr_pct + pts_for_goal <= max_feasible_wr:
            lift_pts = pts_for_goal
            recov_dollars = lever_goal_dollars
            outcome_phrase = "close the gap" if (gap_to_quota is not None and gap_to_quota > 0) else "erase mix drag"
            wins_short = ""
            wins_full = ""
            if res.drag_seg_deal_size is not None and res.drag_seg_deal_size > 0:
                add_wins = max(1, int((recov_dollars / res.drag_seg_deal_size).to_integral_value(rounding=ROUND_CEILING)))
                win_word = "win" if add_wins == 1 else "wins"
                wins_short = f" (~{add_wins:,} {win_word})"
                wins_full = (
                    f" (~{add_wins:,} {win_word} at "
                    f"{fmt.money(res.drag_seg_deal_size, currency_code=currency_code)} {res.drag_seg_deal_size_kind})"
                )
            lever = f"Lift {drag_lbl} win rate {_fmt_pts(lift_pts)}{wins_short}"
            why_lever = f"lift {drag_lbl} win rate {_fmt_pts(lift_pts)}{wins_full} to {outcome_phrase}"
        else:
            step_dollars = res.drag_seg_open * Decimal("0.05")
            lever = f"Fix {drag_lbl} win rate (+5 pts = +{fmt.money(step_dollars, currency_code=currency_code)})"
            if can_shift_dim and best_lbl is not None and res.best_seg_wr_pct is not None and res.best_seg_wr_pct > res.drag_seg_wr_pct:
                why_lever = f"fix {drag_lbl} conversion (+5 pts adds {fmt.money(step_dollars, currency_code=currency_code)}) or shift into {best_lbl}"
            else:
                why_lever = f"fix {drag_lbl} conversion (+5 pts adds {fmt.money(step_dollars, currency_code=currency_code)})"

    share_bit = (
        f"{_fmt_pct(res.drag_seg_open_share_pct)} of {cal.short_q} open pipe "
        if res.drag_seg_open_share_pct is not None
        else ""
    )

    if res.quota is not None and res.mix_adjusted_landing is not None and res.flat_implied_landing is not None:
        driver = (
            f"Projects {fmt.money(res.mix_adjusted_landing, currency_code=currency_code)} vs "
            f"{fmt.money(res.quota, currency_code=currency_code)} ({fmt.money(res.mix_drag_amount, currency_code=currency_code)} mix drag); "
            f"{drag_lbl} holds {share_bit}at {_fmt_pct(res.drag_seg_wr_pct)} WR vs {_fmt_pct(res.overall_wr_pct)} (n={res.drag_seg_closed_n})."
        )
        if gap_to_quota is not None and gap_to_quota > 0:
            outlook = f"{cal.short_q} tracking {fmt.money(gap_to_quota, currency_code=currency_code)} short"
            impact_label = f"{fmt.money(gap_to_quota, currency_code=currency_code)} gap"
        else:
            outlook = f"Mix drags {cal.short_q} by {fmt.money(res.mix_drag_amount, currency_code=currency_code)}"
            impact_label = f"{fmt.money(res.mix_drag_amount, currency_code=currency_code)} drag"
        why_now = (
            f"{cal.short_q} mix-adjusted landing is {fmt.money(res.mix_adjusted_landing, currency_code=currency_code)} "
            f"({fmt.money(res.mix_drag_amount, currency_code=currency_code)} drag vs flat) as {drag_lbl} converts at "
            f"{_fmt_pct(res.drag_seg_wr_pct)}; {why_lever}"
        )
        prompt = (
            f"Add a '{period_disp} Mix-Adjusted Path to Plan' tab to my Sales Analytics showing closed-won to date, "
            f"mix-adjusted landing, and gap to quota, a waterfall bridging {dim_lbl.lower()} mix-weighted open yield "
            f"against flat implied landing and goal, interactive controls to model win-rate lift or mix shift by "
            f"{dim_lbl.lower()}, and a clickable HubSpot triage table of open {drag_lbl} deals."
        )
    else:
        driver = (
            f"Mix-weighted open yield is {fmt.money(res.mix_expected_open, currency_code=currency_code)} "
            f"({fmt.money(res.mix_drag_amount, currency_code=currency_code)} below flat); "
            f"{drag_lbl} holds {share_bit}at {_fmt_pct(res.drag_seg_wr_pct)} WR (n={res.drag_seg_closed_n})."
        )
        outlook = f"Mix drags {cal.short_q} by {fmt.money(res.mix_drag_amount, currency_code=currency_code)}"
        impact_label = f"{fmt.money(res.mix_drag_amount, currency_code=currency_code)} drag"
        why_now = (
            f"{cal.short_q} open yield drops {fmt.money(res.mix_drag_amount, currency_code=currency_code)} vs flat "
            f"({fmt.money(res.mix_expected_open, currency_code=currency_code)} vs "
            f"{fmt.money(res.flat_expected_open, currency_code=currency_code)}) from {drag_lbl} ({_fmt_pct(res.drag_seg_wr_pct)} WR); "
            f"{why_lever}"
        )
        prompt = (
            f"Add a '{period_disp} Mix-Adjusted Open Yield' tab to my Sales Analytics showing flat vs. mix-adjusted "
            f"open yield and mix drag, a waterfall comparing {dim_lbl.lower()} segment-weighted yield against overall "
            f"win rate, interactive controls to model win-rate lift or pipeline mix shift by {dim_lbl.lower()}, "
            f"and a clickable HubSpot triage table of open {drag_lbl} deals."
        )

    score = 84.0 + min(10.0, float(drag_pct) * 0.45)
    if gap_to_quota is not None and res.quota is not None and res.quota > 0:
        gap_pct = float(gap_to_quota / res.quota * HUNDRED)
        score += min(6.0, gap_pct * 0.2)
    if goal_basis == "sample" and res.quota is not None:
        score -= 4.0
    score = min(99.0, score)

    return ForwardCandidate(
        score=score,
        theme="mix_adjusted_landing",
        dimension=res.dimension,
        item=_make_item(
            rec_id="mix_adjusted_quarter_landing",
            category="forecast_risk",
            horizon="this_quarter",
            eyebrow=f"{cal.short_q} MIX DRAG",
            title=f"{cal.short_q} Mix-Adjusted Landing & Levers",
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=impact_label,
            cta_label="Model levers",
            suggested_primitive="waterfall",
            prompt=prompt,
            sample_suffix=sample_suffix,
        ),
    )


# ---------------------------------------------------------------------------
# Model 2: Closing-Window Feasibility & Deal Rescue Triage
# ---------------------------------------------------------------------------


def _build_deal_amount_lookup(
    views: Mapping[str, Any],
    pipeline_deals: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Decimal], dict[str, Mapping[str, Any]]]:
    amt_by_id: dict[str, Decimal] = {}
    deal_by_id: dict[str, Mapping[str, Any]] = {}
    for d in pipeline_deals:
        if not isinstance(d, Mapping):
            continue
        did = _deal_id(d)
        if not did:
            continue
        deal_by_id[did] = d
        amt = _deal_amount(d)
        if amt is not None and amt > 0:
            amt_by_id[did] = amt

    www = views.get("where_we_win")
    if isinstance(www, Mapping):
        for d in www.get("open_lineage") or ():
            if not isinstance(d, Mapping):
                continue
            did = _deal_id(d)
            if not did or did in amt_by_id:
                continue
            amt = _deal_amount(d)
            if amt is not None and amt > 0:
                amt_by_id[did] = amt

    mv = views.get("pipeline_movement")
    if isinstance(mv, Mapping):
        lin_w = (mv.get("lineage") or {}).get("windows") if isinstance(mv.get("lineage"), Mapping) else {}
        if isinstance(lin_w, Mapping):
            for wk in ("week", "qtd"):
                w_entry = lin_w.get(wk)
                if not isinstance(w_entry, Mapping):
                    continue
                by_b = w_entry.get("by_bucket") if isinstance(w_entry.get("by_bucket"), Mapping) else {}
                for b_deals in by_b.values():
                    if not isinstance(b_deals, Sequence):
                        continue
                    for entry in b_deals:
                        if not isinstance(entry, Mapping):
                            continue
                        did = _deal_id(entry)
                        if not did or did in amt_by_id:
                            continue
                        raw_amt = _dec(entry.get("end_amount")) or _dec(entry.get("start_amount"))
                        if raw_amt is None:
                            imp = _dec(entry.get("impact"))
                            raw_amt = abs(imp) if imp is not None else None
                        if raw_amt is not None and raw_amt > 0:
                            amt_by_id[did] = raw_amt
    return amt_by_id, deal_by_id


def _compute_feasibility_and_rescue(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None,
    attention_signals: Sequence[Mapping[str, Any]] | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    cal: _CalendarCtx,
    goal_basis: str,
) -> _FeasibilityRescueResult:
    median_cycle, cycle_n = _historical_median_cycle(views, pipeline_deals)
    _closed_won, _quota, remaining_quota = _extract_goal_numbers(views, overview, pipeline_deals, cal, goal_basis)

    amt_by_id, deal_by_id = _build_deal_amount_lookup(views, pipeline_deals)
    cq_open = _cq_open_deals(pipeline_deals, cal)
    cq_open_total = sum((amt for _, amt in cq_open), Decimal(0)) if cq_open else None

    # Gather flagged deal IDs & rescue candidates from real attention_signals.
    flagged_ids: set[str] = set()
    signal_rescue_candidates: dict[str, tuple[str, Decimal | None, bool, bool]] = {}
    has_rescue_signals = False

    for sig in attention_signals or ():
        if not isinstance(sig, Mapping):
            continue
        sig_id = str(sig.get("id") or "").strip()
        if sig_id not in _RESCUE_SIGNAL_IDS:
            continue
        recs = sig.get("records")
        if not isinstance(recs, Sequence) or not recs:
            continue
        has_rescue_signals = True
        for rec in recs:
            if not isinstance(rec, Mapping):
                continue
            did = _deal_id(rec)
            if not did:
                continue
            # If the deal is known closed in pipeline_deals, skip it.
            known_deal = deal_by_id.get(did)
            if known_deal is not None and not _is_open_deal(known_deal):
                continue
            flagged_ids.add(did)
            amt = amt_by_id.get(did)
            if amt is None:
                cand_amt = _dec(rec.get("amount")) or _dec(rec.get("impact"))
                if cand_amt is not None and cand_amt > 0:
                    amt = abs(cand_amt)
            name = _deal_name(known_deal) if known_deal is not None else _deal_name(rec)
            stage_src = known_deal if known_deal is not None else rec
            late = _is_late_stage_or_commit(stage_src) or _is_late_stage_or_commit(rec)
            early = _is_early_stage(stage_src) and not late
            prev = signal_rescue_candidates.get(did)
            if prev is None or (prev[1] is None and amt is not None) or (not prev[2] and late):
                signal_rescue_candidates[did] = (name, amt, late, early)

    # Also detect past-due or stalled late-stage open deals directly from pipeline_deals.
    direct_rescue_candidates: dict[str, tuple[str, Decimal | None, bool, bool]] = {}
    if cal.as_of is not None:
        for d in pipeline_deals:
            if not isinstance(d, Mapping) or not _is_open_deal(d):
                continue
            did = _deal_id(d)
            if not did:
                continue
            cday = _parse_day(d.get("closedate"))
            is_past_due = cday is not None and cday < cal.as_of
            is_in_cq = (
                cday is not None
                and (cal.q_start is None or cday >= cal.q_start)
                and (cal.q_end is None or cday <= cal.q_end)
            )
            created = _parse_day(d.get("createdate"))
            is_stalled_late = False
            if median_cycle is not None and created is not None and is_in_cq and _is_late_stage_or_commit(d):
                age_days = max(0, (cal.as_of - created).days)
                if Decimal(age_days) > median_cycle * Decimal("1.25"):
                    is_stalled_late = True

            if is_past_due or is_stalled_late:
                flagged_ids.add(did)
                if _is_late_stage_or_commit(d) or (is_past_due and not _is_early_stage(d)):
                    amt = _deal_amount(d)
                    if amt is not None and amt <= 0:
                        amt = None
                    direct_rescue_candidates[did] = (
                        _deal_name(d),
                        amt,
                        _is_late_stage_or_commit(d),
                        False,
                    )

    # Merge rescue candidates; filter out explicitly early-stage deals when late-stage deals exist.
    merged_rescue = dict(direct_rescue_candidates)
    for did, entry in signal_rescue_candidates.items():
        if did not in merged_rescue or (merged_rescue[did][1] is None and entry[1] is not None):
            merged_rescue[did] = entry

    has_late = any(entry[2] for entry in merged_rescue.values())
    filtered_rescue = {
        did: entry
        for did, entry in merged_rescue.items()
        if (not entry[3]) or (not has_late)
    }

    rescue_cohort_count: int | None = None
    rescue_cohort_amount: Decimal | None = None
    rescue_top_k_count = 0
    rescue_top_k_amount: Decimal | None = None
    rescue_top_name: str | None = None
    rescue_top_amount: Decimal | None = None

    if filtered_rescue:
        rescue_cohort_count = len(filtered_rescue)
        priced_rescue = [(did, name, amt) for did, (name, amt, _, _) in filtered_rescue.items() if amt is not None and amt > 0]
        if priced_rescue:
            rescue_cohort_amount = sum((amt for _, _, amt in priced_rescue), Decimal(0))
            priced_rescue.sort(key=lambda t: (-t[2], t[0]))
            top_slice = priced_rescue[:10]
            rescue_top_k_count = len(top_slice)
            rescue_top_k_amount = sum((amt for _, _, amt in top_slice), Decimal(0))
            rescue_top_name = priced_rescue[0][1]
            rescue_top_amount = priced_rescue[0][2]
    elif cq_open or has_rescue_signals:
        rescue_cohort_count = 0
        rescue_cohort_amount = Decimal(0)

    # Separate current-quarter open pipeline into feasible vs cycle-at-risk.
    feasible_open: Decimal | None = None
    cycle_at_risk: Decimal | None = None
    at_risk_count = 0

    if cal.days_left is not None and cal.as_of is not None and median_cycle is not None and cq_open:
        evaluatable = 0
        feas_sum = Decimal(0)
        risk_sum = Decimal(0)
        for deal, amt in cq_open:
            did = _deal_id(deal)
            cday = _parse_day(deal.get("closedate"))
            created = _parse_day(deal.get("createdate"))
            is_flagged = (did in flagged_ids) or (cday is not None and cday < cal.as_of)

            if is_flagged:
                evaluatable += 1
                risk_sum += amt
                at_risk_count += 1
                continue

            if created is not None:
                evaluatable += 1
                age_days = max(0, (cal.as_of - created).days)
                rem_cycle = max(Decimal(0), median_cycle - Decimal(age_days))
                if rem_cycle > Decimal(cal.days_left) and not _is_final_closing_stage(deal):
                    risk_sum += amt
                    at_risk_count += 1
                else:
                    feas_sum += amt
            elif _is_final_closing_stage(deal):
                evaluatable += 1
                feas_sum += amt

        # Only report feasibility split when >= 50% of CQ open deals could be honestly evaluated.
        if evaluatable > 0 and evaluatable * 2 >= len(cq_open):
            feasible_open = feas_sum
            cycle_at_risk = risk_sum

    return _FeasibilityRescueResult(
        days_left=cal.days_left,
        median_cycle_days=median_cycle,
        cycle_sample_n=cycle_n,
        cq_open_total=cq_open_total,
        feasible_open_pipeline=feasible_open,
        cycle_at_risk_pipeline=cycle_at_risk,
        cycle_at_risk_count=at_risk_count,
        rescue_cohort_amount=rescue_cohort_amount,
        rescue_cohort_count=rescue_cohort_count,
        rescue_top_k_count=rescue_top_k_count,
        rescue_top_k_amount=rescue_top_k_amount,
        rescue_top_name=rescue_top_name,
        rescue_top_amount=rescue_top_amount,
        remaining_quota=remaining_quota,
    )


def _build_feasibility_rescue_candidate(
    res: _FeasibilityRescueResult,
    *,
    cal: _CalendarCtx,
    goal_basis: str,
    currency_code: str | None,
) -> ForwardCandidate | None:
    has_rescue = (
        res.rescue_cohort_count is not None
        and res.rescue_cohort_count >= 1
        and res.rescue_cohort_amount is not None
        and res.rescue_cohort_amount > 0
    )
    risk_share = (
        (res.cycle_at_risk_pipeline / res.cq_open_total * HUNDRED)
        if res.cycle_at_risk_pipeline is not None and res.cq_open_total is not None and res.cq_open_total > 0
        else None
    )
    has_cycle_risk = (
        res.cycle_at_risk_pipeline is not None
        and res.cycle_at_risk_pipeline > 0
        and risk_share is not None
        and risk_share >= Decimal("25.0")
    )

    material_rescue = False
    if has_rescue:
        assert res.rescue_cohort_count is not None and res.rescue_cohort_amount is not None
        if res.rescue_cohort_count >= 2:
            material_rescue = True
        elif res.remaining_quota is not None and res.remaining_quota > 0 and res.rescue_cohort_amount >= res.remaining_quota * Decimal("0.15"):
            material_rescue = True
        elif res.cq_open_total is not None and res.cq_open_total > 0 and res.rescue_cohort_amount >= res.cq_open_total * Decimal("0.10"):
            material_rescue = True
        elif res.rescue_cohort_amount >= Decimal("25000"):
            material_rescue = True

    if not (material_rescue or has_cycle_risk):
        return None

    period_disp = cal.period or "Current quarter"
    uses_goals = has_rescue and goal_basis != "none" and res.remaining_quota is not None and res.remaining_quota > 0
    sample_suffix = " (sample goals)" if goal_basis == "sample" and uses_goals else ""
    days_compact = f"{res.days_left}d left" if res.days_left is not None else cal.short_q
    days_short = f"the {fmt.days_text(res.days_left)} left" if res.days_left is not None else f"this {cal.short_q}"
    days_bit = f"{fmt.days_text(res.days_left)} left in {cal.short_q}" if res.days_left is not None else f"this {cal.short_q}"

    if has_cycle_risk and res.feasible_open_pipeline is not None and res.cycle_at_risk_pipeline is not None:
        assert res.median_cycle_days is not None and risk_share is not None
        risk_whole = int(risk_share.to_integral_value(rounding=ROUND_HALF_UP))
        outlook = f"{risk_whole}% of {cal.short_q} pipe at cycle risk"
        driver = (
            f"Only {fmt.money(res.feasible_open_pipeline, currency_code=currency_code)} fits {days_short}; "
            f"{fmt.money(res.cycle_at_risk_pipeline, currency_code=currency_code)} across {res.cycle_at_risk_count:,} open "
            f"{'deal' if res.cycle_at_risk_count == 1 else 'deals'} faces risk at the {_days_adj(res.median_cycle_days)} median cycle (n={res.cycle_sample_n})."
        )
    else:
        assert res.rescue_cohort_count is not None and res.rescue_cohort_amount is not None
        if res.rescue_cohort_count > 10:
            outlook = f"{res.rescue_cohort_count:,} late-stage deals stalled"
        else:
            outlook = (
                f"{fmt.money(res.rescue_cohort_amount, currency_code=currency_code)} in late-stage "
                f"{'deal' if res.rescue_cohort_count == 1 else 'deals'} stalled"
            )
        top_bit = (
            f" (led by {res.rescue_top_name}, {fmt.money(res.rescue_top_amount, currency_code=currency_code)})"
            if res.rescue_top_name and res.rescue_top_amount is not None
            else ""
        )
        driver = (
            f"{res.rescue_cohort_count:,} late-stage {'deal' if res.rescue_cohort_count == 1 else 'deals'} "
            f"({fmt.money(res.rescue_cohort_amount, currency_code=currency_code)}) pushed or past due with {days_compact}{top_bit}."
        )

    if has_rescue:
        assert res.rescue_cohort_count is not None and res.rescue_cohort_amount is not None
        deal_word = "deal" if res.rescue_cohort_count == 1 else "deals"
        hold_verb = "holds" if res.rescue_cohort_count == 1 else "hold"
        if res.rescue_cohort_count > 10 and res.rescue_top_k_count >= 1 and res.rescue_top_k_amount is not None and res.rescue_top_k_amount > 0:
            rest_count = res.rescue_cohort_count - res.rescue_top_k_count
            scrub_bit = f", scrub other {rest_count:,}" if rest_count > 0 else ""
            lever = (
                f"Rescue top {res.rescue_top_k_count} "
                f"({fmt.money(res.rescue_top_k_amount, currency_code=currency_code)}){scrub_bit}"
            )
            why_now = (
                f"With {days_bit}, {res.rescue_cohort_count:,} pushed/past-due deals hold "
                f"{fmt.money(res.rescue_cohort_amount, currency_code=currency_code)}; prioritize the top "
                f"{res.rescue_top_k_count} ({fmt.money(res.rescue_top_k_amount, currency_code=currency_code)})"
            )
            impact_label = f"Top {res.rescue_top_k_count}: {fmt.money(res.rescue_top_k_amount, currency_code=currency_code)}"
        elif uses_goals:
            assert res.remaining_quota is not None
            cov_pct = (res.rescue_cohort_amount / res.remaining_quota) * HUNDRED
            lever = f"Rescue {res.rescue_cohort_count:,} late-stage {deal_word} ({fmt.money(res.rescue_cohort_amount, currency_code=currency_code)})"
            why_now = (
                f"With {days_bit}, rescuing {res.rescue_cohort_count:,} late-stage {deal_word} "
                f"({fmt.money(res.rescue_cohort_amount, currency_code=currency_code)}) covers {_fmt_pct(cov_pct)} "
                f"of the {fmt.money(res.remaining_quota, currency_code=currency_code)} remaining quota"
            )
            impact_label = f"{fmt.money(res.rescue_cohort_amount, currency_code=currency_code)} rescue"
        else:
            share_open = (
                f" ({_fmt_pct(res.rescue_cohort_amount / res.cq_open_total * HUNDRED)} of {cal.short_q} pipe)"
                if res.cq_open_total is not None and res.cq_open_total > 0
                else ""
            )
            lever = f"Triage {res.rescue_cohort_count:,} late-stage {deal_word} ({fmt.money(res.rescue_cohort_amount, currency_code=currency_code)})"
            why_now = (
                f"With {days_bit}, {res.rescue_cohort_count:,} pushed/past-due late-stage {deal_word} {hold_verb} "
                f"{fmt.money(res.rescue_cohort_amount, currency_code=currency_code)}{share_open} ready for executive rescue"
            )
            impact_label = f"{fmt.money(res.rescue_cohort_amount, currency_code=currency_code)} rescue"
    else:
        assert res.cycle_at_risk_pipeline is not None and res.feasible_open_pipeline is not None
        lever = f"Defend {fmt.money(res.feasible_open_pipeline, currency_code=currency_code)} feasible pipe, pull forward"
        why_now = (
            f"Only {fmt.money(res.feasible_open_pipeline, currency_code=currency_code)} of {cal.short_q} open pipe fits "
            f"{days_short} at the {_days_adj(res.median_cycle_days)} median cycle; "
            f"{fmt.money(res.cycle_at_risk_pipeline, currency_code=currency_code)} is cycle-at-risk"
        )
        impact_label = f"{fmt.money(res.cycle_at_risk_pipeline, currency_code=currency_code)} at risk"

    prompt = (
        f"Add a '{period_disp} Feasibility & Deal Rescue' tab to my Sales Analytics showing feasible open pipeline, "
        f"cycle-at-risk pipeline, and rescue pool coverage, a stage-velocity funnel compared to {cal.short_q} days "
        f"remaining, interactive controls to model rescue recovery scenarios, and a prioritized clickable HubSpot "
        f"triage table of pushed, past-due, and stalled deals."
    )

    score = 81.0
    if has_rescue and uses_goals and res.remaining_quota is not None and res.remaining_quota > 0:
        assert res.rescue_cohort_amount is not None
        score += min(11.0, float(res.rescue_cohort_amount / res.remaining_quota * HUNDRED) * 0.14)
    elif risk_share is not None:
        score += min(10.0, float(risk_share) * 0.16)
    if res.days_left is not None and res.days_left <= 30:
        score += 4.0
    if goal_basis == "sample" and uses_goals:
        score -= 4.0
    score = min(97.0, score)

    eyebrow = f"{cal.short_q} DEAL RESCUE" if has_rescue else f"{cal.short_q} FEASIBILITY"
    return ForwardCandidate(
        score=score,
        theme="closing_window_rescue",
        dimension=None,
        item=_make_item(
            rec_id="closing_window_rescue",
            category="deal_rescue",
            horizon="this_quarter",
            eyebrow=eyebrow,
            title=f"{cal.short_q} Closing Feasibility & Rescue",
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=impact_label,
            cta_label="Triage deals",
            suggested_primitive="funnel",
            prompt=prompt,
            sample_suffix=sample_suffix,
        ),
    )


# ---------------------------------------------------------------------------
# Model 3: Next-Quarter (Q+1) Pipeline Cliff & Weekly Creation Target
# ---------------------------------------------------------------------------


def _compute_q_plus_1_cliff(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    cal: _CalendarCtx,
    goal_basis: str,
) -> _Q1CliffResult:
    if cal.q1_start is None or cal.q1_end is None or cal.as_of is None:
        return _Q1CliffResult(
            q1_label=cal.q1_label,
            q1_short=cal.q1_short,
            q_plus_1_open_pipeline=None,
            q_plus_1_open_count=0,
            q_plus_1_required_pipeline=None,
            q_plus_1_shortfall=None,
            q_plus_1_weekly_creation_target=None,
            selling_weeks_left=None,
            median_cycle_days=None,
            cycle_sample_n=0,
            target_bookings=None,
            target_basis=None,
            req_multiple=None,
            used_wr_pct=None,
            creation_window_closed=False,
        )

    # 1. Sum open deals with closedate inside Q+1 (requires pipeline_deals to be supplied).
    q1_open_pipeline: Decimal | None = None
    q1_open_count = 0
    if pipeline_deals:
        open_all = [d for d in pipeline_deals if isinstance(d, Mapping) and _is_open_deal(d)]
        dated_open = [(d, cday) for d in open_all if (cday := _parse_day(d.get("closedate"))) is not None]
        if not open_all:
            q1_open_pipeline = Decimal(0)
        elif not dated_open:
            # Open deals exist, but none have a parseable closedate -> cannot determine Q+1 open pipeline.
            q1_open_pipeline = None
        else:
            q1_deals = [d for d, cday in dated_open if cal.q1_start <= cday <= cal.q1_end]
            q1_open_count = len(q1_deals)
            if not q1_deals:
                q1_open_pipeline = Decimal(0)
            else:
                priced = [amt for d in q1_deals if (amt := _deal_amount(d)) is not None and amt > 0]
                if priced:
                    q1_open_pipeline = sum(priced, Decimal(0))

    # 2. Estimate Q+1 target bookings: current quota (if goal_basis != "none") else prior-4Q avg won bookings.
    _closed_won, quota, _rem_q = _extract_goal_numbers(views, overview, pipeline_deals, cal, goal_basis)
    target_bookings: Decimal | None = None
    target_basis: str | None = None

    if goal_basis != "none" and quota is not None and quota > 0:
        target_bookings = quota
        target_basis = "quota"
    else:
        trends = views.get("sales_trends")
        if isinstance(trends, Mapping) and trends.get("display_state") in {"ready", None}:
            rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
            closed_rows = [r for r in rows if isinstance(r, Mapping) and not r.get("quarter_to_date")]
            recent_4 = closed_rows[-4:]
            valid_amts: list[Decimal] = []
            total_wins = 0
            for r in recent_4:
                wa = _dec(r.get("won_amount"))
                if wa is None:
                    wa = _dec(r.get("known_won_amount"))
                wc = _int_nonneg(r.get("won_count")) or _int_nonneg(r.get("won_deals")) or 0
                if wa is not None and wa > 0:
                    valid_amts.append(wa)
                    total_wins += wc
            if valid_amts and total_wins >= MIN_SAMPLE:
                target_bookings = sum(valid_amts, Decimal(0)) / Decimal(len(valid_amts))
                target_basis = f"prior_{len(valid_amts)}q_avg"

    # 3. Required pipeline = target_bookings / overall_wr (n >= 5) or 3x coverage target fallback.
    overall_wr_pct, _wr_n = _overall_win_rate(views, pipeline_deals)
    req_pipeline: Decimal | None = None
    req_mult: Decimal | None = None
    used_wr_pct: Decimal | None = None

    if target_bookings is not None and target_bookings > 0:
        if overall_wr_pct is not None and overall_wr_pct > 0:
            used_wr_pct = overall_wr_pct
            req_mult = HUNDRED / overall_wr_pct
            req_pipeline = target_bookings * req_mult
        else:
            ov_cov = overview.get("coverage") if isinstance(overview, Mapping) and isinstance(overview.get("coverage"), Mapping) else {}
            fallback_mult = _dec(ov_cov.get("target_multiple"))
            req_mult = fallback_mult if (fallback_mult is not None and fallback_mult > 0) else DEFAULT_COVERAGE_MULTIPLE
            req_pipeline = target_bookings * req_mult

    # 4. Shortfall and cycle-adjusted weekly creation target.
    shortfall: Decimal | None = None
    if q1_open_pipeline is not None and req_pipeline is not None:
        shortfall = max(Decimal(0), req_pipeline - q1_open_pipeline)

    median_cycle, cycle_n = _historical_median_cycle(views, pipeline_deals)
    selling_weeks: Decimal | None = None
    weekly_target: Decimal | None = None
    creation_window_closed = False

    if median_cycle is not None and shortfall is not None:
        days_to_q1_end = (cal.q1_end - cal.as_of).days
        lead_days = int(median_cycle.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        creation_days = days_to_q1_end - lead_days
        if creation_days > 0:
            selling_weeks = max(Decimal("1"), Decimal(creation_days) / Decimal(7))
            weekly_target = shortfall / selling_weeks if shortfall > 0 else Decimal(0)
        else:
            creation_window_closed = True

    return _Q1CliffResult(
        q1_label=cal.q1_label,
        q1_short=cal.q1_short,
        q_plus_1_open_pipeline=q1_open_pipeline,
        q_plus_1_open_count=q1_open_count,
        q_plus_1_required_pipeline=req_pipeline,
        q_plus_1_shortfall=shortfall,
        q_plus_1_weekly_creation_target=weekly_target,
        selling_weeks_left=selling_weeks,
        median_cycle_days=median_cycle,
        cycle_sample_n=cycle_n,
        target_bookings=target_bookings,
        target_basis=target_basis,
        req_multiple=req_mult,
        used_wr_pct=used_wr_pct,
        creation_window_closed=creation_window_closed,
    )


def _build_q_plus_1_cliff_candidate(
    res: _Q1CliffResult,
    *,
    goal_basis: str,
    currency_code: str | None,
) -> ForwardCandidate | None:
    if (
        res.q_plus_1_open_pipeline is None
        or res.q_plus_1_required_pipeline is None
        or res.q_plus_1_required_pipeline <= 0
        or res.q_plus_1_shortfall is None
        or res.q_plus_1_shortfall <= 0
    ):
        return None

    # Strict cliff gate: only emit when Q+1 open pipeline is < 85% of required.
    if res.q_plus_1_open_pipeline >= res.q_plus_1_required_pipeline * Q1_CLIFF_RATIO:
        return None

    uses_sample_goals = goal_basis == "sample" and res.target_basis == "quota"
    sample_suffix = " (sample goals)" if uses_sample_goals else ""
    covered_pct = (res.q_plus_1_open_pipeline / res.q_plus_1_required_pipeline) * HUNDRED

    basis_note = (
        f"current {fmt.money(res.target_bookings, currency_code=currency_code)} quota"
        if res.target_basis == "quota"
        else f"prior-quarter avg {fmt.money(res.target_bookings, currency_code=currency_code)} bookings"
    )
    rate_note = (
        f"{_fmt_pct(res.used_wr_pct)} historical win rate"
        if res.used_wr_pct is not None
        else f"{_fmt_mult(res.req_multiple or DEFAULT_COVERAGE_MULTIPLE)} coverage fallback"
    )

    short_pct = int((Decimal(100) - covered_pct).to_integral_value(rounding=ROUND_HALF_UP))
    outlook = f"{res.q1_label} pipe is {short_pct}% short"
    q1_gap_ctx = (
        f"{fmt.money(res.q_plus_1_open_pipeline, currency_code=currency_code)} open vs "
        f"{fmt.money(res.q_plus_1_required_pipeline, currency_code=currency_code)} needed; "
    )

    if res.median_cycle_days is not None and res.selling_weeks_left is not None and res.q_plus_1_weekly_creation_target is not None:
        wk_disp = f"{float(res.selling_weeks_left):.1f}"
        driver = (
            f"{q1_gap_ctx}based on {basis_note} at {rate_note} and a {_days_adj(res.median_cycle_days)} median cycle "
            f"(n={res.cycle_sample_n}), {wk_disp} selling weeks left."
        )
        weekly_str = f"{fmt.money(res.q_plus_1_weekly_creation_target, currency_code=currency_code)}/wk"
        lever = f"Add {weekly_str} for {wk_disp} weeks"
        why_now = (
            f"{res.q1_label} holds {fmt.money(res.q_plus_1_open_pipeline, currency_code=currency_code)} vs "
            f"{fmt.money(res.q_plus_1_required_pipeline, currency_code=currency_code)} needed; at the "
            f"{_days_adj(res.median_cycle_days)} median cycle, create {weekly_str} starting this week"
        )
        impact_label = weekly_str
    elif res.creation_window_closed and res.median_cycle_days is not None:
        driver = (
            f"{q1_gap_ctx}the {_days_adj(res.median_cycle_days)} median cycle (n={res.cycle_sample_n}) "
            f"exceeds days remaining until {res.q1_label} ends."
        )
        lever = f"Target fast-cycle deals for {fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} gap"
        why_now = (
            f"{res.q1_label} is {fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} short of "
            f"{fmt.money(res.q_plus_1_required_pipeline, currency_code=currency_code)} needed and the "
            f"{_days_adj(res.median_cycle_days)} cycle cutoff has passed"
        )
        impact_label = f"{fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} gap"
    else:
        driver = f"{q1_gap_ctx}based on {basis_note} at {rate_note} ({res.q_plus_1_open_count:,} open deals in {res.q1_label})."
        lever = f"Add {fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} in new {res.q1_short} pipe"
        why_now = (
            f"{res.q1_label} open pipeline sits at {fmt.money(res.q_plus_1_open_pipeline, currency_code=currency_code)} vs "
            f"{fmt.money(res.q_plus_1_required_pipeline, currency_code=currency_code)} needed — "
            f"build {fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} ahead of {res.q1_short}"
        )
        impact_label = f"{fmt.money(res.q_plus_1_shortfall, currency_code=currency_code)} gap"

    prompt = (
        f"Add a '{res.q1_label} Pipeline Cliff & Creation Plan' tab to my Sales Analytics showing {res.q1_short} open "
        f"pipeline vs. required pipeline, shortfall, and weekly creation target, a combo chart of weekly new-pipeline "
        f"creation bars vs. required weekly pace through the cycle cutoff, interactive win-rate and coverage scenario "
        f"controls, and a clickable HubSpot table of open {res.q1_label} deals."
    )

    shortfall_pct = float(Decimal(100) - covered_pct)
    score = 80.0 + min(15.0, shortfall_pct * 0.17)
    if res.q_plus_1_weekly_creation_target is not None:
        score += 2.0
    if uses_sample_goals:
        score -= 4.0
    score = min(98.0, score)

    return ForwardCandidate(
        score=score,
        theme="next_quarter_cliff",
        dimension=None,
        item=_make_item(
            rec_id="next_quarter_pipeline_cliff",
            category="next_quarter_cliff",
            horizon="next_quarter",
            eyebrow=f"{res.q1_short} PIPE CLIFF",
            title=f"{res.q1_label} Pipeline Cliff & Creation Plan",
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=impact_label,
            cta_label=f"Plan {res.q1_short}",
            suggested_primitive="combo",
            prompt=prompt,
            sample_suffix=sample_suffix,
        ),
    )


# ---------------------------------------------------------------------------
# Model 4: Operating Leverage — Rep Conversion / Capacity Reallocation
# ---------------------------------------------------------------------------


def _detect_rep_operating_leverage(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    owner_labels: Mapping[str, str],
    cal: _CalendarCtx,
    goal_basis: str,
    currency_code: str | None,
) -> ForwardCandidate | None:
    # 1. Gather per-rep open pipeline from CQ open deals + coverage rows + where_we_win open_amount.
    open_by_rep: dict[str, Decimal] = {}
    cq_open = _cq_open_deals(pipeline_deals, cal)
    for deal, amt in cq_open:
        owner = str(deal.get("owner_email") or deal.get("owner") or "").strip().lower()
        if owner:
            open_by_rep[owner] = open_by_rep.get(owner, Decimal(0)) + amt

    cov = views.get("coverage") if isinstance(views.get("coverage"), Mapping) else {}
    cov_by_rep: dict[str, dict[str, Any]] = {}
    for r in cov.get("rows") or ():
        if not isinstance(r, Mapping) or r.get("rep") == "team":
            continue
        rep_id = str(r.get("rep") or "").strip()
        if not rep_id:
            continue
        rk = rep_id.lower()
        cov_by_rep[rk] = {
            "rep": rep_id,
            "name": str(r.get("name") or owner_labels.get(rep_id) or owner_labels.get(rk) or rep_id).strip(),
            "coverage": _dec(r.get("coverage")),
            "open_pipeline": _dec(r.get("open_pipeline")),
            "remaining_quota": _dec(r.get("remaining_quota")),
            "quota": _dec(r.get("quota")),
            "closed_won": _dec(r.get("closed_won_to_date")),
        }
        if rk not in open_by_rep and cov_by_rep[rk]["open_pipeline"] is not None and cov_by_rep[rk]["open_pipeline"] > 0:
            open_by_rep[rk] = cov_by_rep[rk]["open_pipeline"]

    if isinstance(overview, Mapping) and isinstance(overview.get("reps"), Sequence):
        for r in overview["reps"]:
            if not isinstance(r, Mapping):
                continue
            rep_id = str(r.get("rep") or "").strip()
            if not rep_id or rep_id == "team":
                continue
            rk = rep_id.lower()
            entry = cov_by_rep.setdefault(
                rk,
                {
                    "rep": rep_id,
                    "name": str(r.get("name") or owner_labels.get(rep_id) or owner_labels.get(rk) or rep_id).strip(),
                    "coverage": None,
                    "open_pipeline": None,
                    "remaining_quota": None,
                    "quota": None,
                    "closed_won": None,
                },
            )
            if r.get("name"):
                entry["name"] = str(r["name"]).strip()
            if entry["coverage"] is None:
                entry["coverage"] = _dec(r.get("coverage"))
            if entry["quota"] is None:
                entry["quota"] = _dec(r.get("quota"))
            if entry["closed_won"] is None:
                entry["closed_won"] = _dec(r.get("closed_won"))
            if entry["open_pipeline"] is None and rk in open_by_rep:
                entry["open_pipeline"] = open_by_rep[rk]
            if entry["remaining_quota"] is None and entry["quota"] is not None and entry["closed_won"] is not None:
                entry["remaining_quota"] = max(Decimal(0), entry["quota"] - entry["closed_won"])
            if (
                entry["open_pipeline"] is None
                and entry["coverage"] is not None
                and entry["remaining_quota"] is not None
                and entry["remaining_quota"] > 0
            ):
                entry["open_pipeline"] = entry["coverage"] * entry["remaining_quota"]
                if rk not in open_by_rep and entry["open_pipeline"] > 0:
                    open_by_rep[rk] = entry["open_pipeline"]

    # 2. Gather per-rep historical win rates (strict closed_count >= 5) from win_rate_by_rep / where_we_win.
    rep_wr_rows: dict[str, tuple[str, Decimal, int, Decimal | None]] = {}
    for view_key in ("win_rate_by_rep", "where_we_win"):
        v_obj = views.get(view_key)
        if not isinstance(v_obj, Mapping) or v_obj.get("display_state") not in {"ready", None}:
            continue
        for r in v_obj.get("rows") or ():
            if not isinstance(r, Mapping):
                continue
            dim = str(r.get("dimension") or ("owner" if view_key == "win_rate_by_rep" else "")).strip()
            if dim != "owner":
                continue
            raw_rep = str(r.get("value") or r.get("rep") or "").strip()
            if not raw_rep or raw_rep == "(missing)":
                continue
            closed_n = _int_nonneg(r.get("closed_count")) or 0
            wr = _dec(r.get("win_rate_pct"))
            if closed_n < MIN_SAMPLE or wr is None or not (Decimal(0) <= wr <= HUNDRED):
                continue
            rk = raw_rep.lower()
            if rk not in rep_wr_rows:
                row_open = _dec(r.get("open_amount"))
                rep_wr_rows[rk] = (raw_rep, wr, closed_n, row_open)
                if rk not in open_by_rep and row_open is not None and row_open > 0:
                    open_by_rep[rk] = row_open

    # Lever A: Conversion lift on below-median reps' current open pipeline.
    conv_recoverable = Decimal(0)
    conv_total_open = Decimal(0)
    conv_below: list[tuple[Decimal, str, Decimal, Decimal, int, Decimal]] = []
    med_wr_pct: Decimal | None = None
    top_rep_name: str | None = None
    top_rep_wr: Decimal | None = None
    wr_spread = Decimal(0)

    if len(rep_wr_rows) >= 2:
        wr_vals = sorted(item[1] for item in rep_wr_rows.values())
        med_wr_pct = _quantile(wr_vals, 0.5)
        wr_spread = wr_vals[-1] - wr_vals[0]
        ranked_reps = sorted(
            rep_wr_rows.items(),
            key=lambda kv: (-kv[1][1], -kv[1][2], kv[0]),
        )
        top_rk, (top_raw, top_wr, _top_n, _) = ranked_reps[0]
        top_rep_name = _seg_label("owner", top_raw, owner_labels, currency_code)
        if top_rk in cov_by_rep and cov_by_rep[top_rk]["name"]:
            top_rep_name = cov_by_rep[top_rk]["name"]
        top_rep_wr = top_wr

        for rk, (raw_rep, wr, closed_n, row_open) in sorted(rep_wr_rows.items()):
            rep_open = open_by_rep.get(rk)
            if rep_open is None and row_open is not None and row_open > 0:
                rep_open = row_open
            if rep_open is None or rep_open <= 0:
                continue
            conv_total_open += rep_open
            if wr < med_wr_pct:
                lift_pts = med_wr_pct - wr
                recov = rep_open * (lift_pts / HUNDRED)
                if recov > 0:
                    name = (
                        cov_by_rep[rk]["name"]
                        if rk in cov_by_rep and cov_by_rep[rk]["name"]
                        else _seg_label("owner", raw_rep, owner_labels, currency_code)
                    )
                    conv_recoverable += recov
                    conv_below.append((recov, name, wr, rep_open, closed_n, lift_pts))

        conv_below.sort(key=lambda t: (-t[0], -t[3], t[1]))

    conv_material = (
        len(conv_below) >= 1
        and wr_spread >= Decimal("10.0")
        and conv_total_open > 0
        and (conv_recoverable >= Decimal("10000") or conv_recoverable >= conv_total_open * Decimal("0.03"))
    )

    # Lever B: Capacity rebalancing from over-covered (>= 3.5x) to under-covered (< 2.0x) reps.
    rebalance_pipe = Decimal(0)
    over_reps: list[tuple[Decimal, Decimal, str, Decimal]] = []
    under_reps: list[tuple[Decimal, Decimal, str, Decimal, Decimal]] = []
    if goal_basis != "none" and cov_by_rep:
        ov_cov = overview.get("coverage") if isinstance(overview, Mapping) and isinstance(overview.get("coverage"), Mapping) else {}
        target_mult = _dec(ov_cov.get("target_multiple"))
        if target_mult is None or target_mult <= 0:
            target_mult = DEFAULT_COVERAGE_MULTIPLE
        for _rk, info in sorted(cov_by_rep.items()):
            c_val = info["coverage"]
            r_open = info["open_pipeline"]
            r_rem = info["remaining_quota"]
            if c_val is None or r_open is None or r_rem is None or r_rem <= 0:
                continue
            if c_val >= OVER_COVERED_FLOOR and r_open > target_mult * r_rem:
                excess = r_open - target_mult * r_rem
                if excess > 0:
                    over_reps.append((excess, c_val, info["name"], r_open))
            elif c_val < UNDER_COVERED_CEIL:
                need = max(Decimal(0), target_mult * r_rem - r_open)
                if need > 0:
                    under_reps.append((need, c_val, info["name"], r_open, r_rem))
        over_reps.sort(key=lambda t: (-t[0], -t[1], t[2]))
        under_reps.sort(key=lambda t: (t[1], -t[0], t[2]))
        if over_reps and under_reps:
            rebalance_pipe = min(
                sum((t[0] for t in over_reps), Decimal(0)),
                sum((t[0] for t in under_reps), Decimal(0)),
            )

    overall_wr_pct, _wr_n = _overall_win_rate(views, pipeline_deals)
    rebalance_expected_yield = (
        rebalance_pipe * (overall_wr_pct / HUNDRED)
        if rebalance_pipe > 0 and overall_wr_pct is not None and overall_wr_pct > 0
        else None
    )
    rebalance_material = rebalance_pipe >= Decimal("25000") or (
        rebalance_pipe > 0 and len(over_reps) >= 1 and len(under_reps) >= 1 and over_reps[0][1] - under_reps[0][1] >= Decimal("2.0")
    )

    if not conv_material and not rebalance_material:
        return None

    # Pick primary lever: prefer conversion lift when material (directly recoverable bookings without goal dependency),
    # unless rebalance is the only material lever.
    if conv_material and med_wr_pct is not None:
        top_recov, bot_name, bot_wr, bot_open, bot_n, bot_lift = conv_below[0]
        n_below = len(conv_below)
        rep_word = "rep" if n_below == 1 else "reps"
        outlook = f"+{fmt.money(conv_recoverable, currency_code=currency_code)} upside from rep coaching"
        top_bit = f" vs {top_rep_name} at {_fmt_pct(top_rep_wr)}" if top_rep_name and top_rep_wr is not None else ""
        shift_pair = min(over_reps[0][0], under_reps[0][0]) if (over_reps and under_reps) else Decimal(0)
        rebal_addon = (
            f"; or shift {fmt.money(shift_pair, currency_code=currency_code)} from {over_reps[0][2]} to {under_reps[0][2]}"
            if rebalance_material and shift_pair > 0
            else ""
        )
        driver = (
            f"{bot_name} converts {_fmt_pct(bot_wr)} (n={bot_n}) on {fmt.money(bot_open, currency_code=currency_code)} "
            f"open pipe{top_bit} ({_fmt_pts(wr_spread, signed=False)} spread){rebal_addon}."
        )
        lever = f"Coach {bot_name} {_fmt_pts(bot_lift)} (+{fmt.money(top_recov, currency_code=currency_code)})"
        why_now = (
            f"Lifting {n_below:,} below-median {rep_word} to {_fmt_pct(med_wr_pct)} median recovers "
            f"+{fmt.money(conv_recoverable, currency_code=currency_code)} on current open pipe "
            f"({bot_name} at {_fmt_pct(bot_wr)}, n={bot_n}, leads at +{fmt.money(top_recov, currency_code=currency_code)}{rebal_addon})"
        )
        impact_label = f"+{fmt.money(conv_recoverable, currency_code=currency_code)}/qtr"
        sample_suffix = " (sample goals)" if (rebalance_material and goal_basis == "sample") else ""
        score = min(94.0, 77.0 + min(12.0, float(wr_spread) * 0.35) + (4.0 if rebalance_material else 0.0))
        if goal_basis != "none":
            prompt = (
                "Add a 'Rep Operating Leverage & Capacity' tab to my Sales Analytics showing current expected yield, "
                "median-lift recoverable bookings, and rebalanceable pipeline, horizontal bar charts comparing rep "
                "win rate against team median and coverage against a 3x target, interactive controls to model rep "
                "conversion lift or inbound rebalancing, and a clickable HubSpot coaching table."
            )
        else:
            prompt = (
                "Add a 'Rep Conversion Operating Leverage' tab to my Sales Analytics showing current expected yield, "
                "team median benchmark, and recoverable lift, a horizontal bar chart comparing rep win rate against "
                "the team median weighted by open pipeline, interactive controls to model rep conversion lift, "
                "and a clickable HubSpot coaching table."
            )
        return ForwardCandidate(
            score=score,
            theme="rep_operating_leverage",
            dimension="owner",
            item=_make_item(
                rec_id="rep_operating_leverage",
                category="operating_leverage",
                horizon="structural",
                eyebrow="REP LEVERAGE",
                title="Rep Conversion & Capacity Leverage",
                outlook=outlook,
                driver=driver,
                lever=lever,
                why_now=why_now,
                impact_label=impact_label,
                cta_label="Model lift",
                suggested_primitive="bar",
                prompt=prompt,
                sample_suffix=sample_suffix,
            ),
        )

    # Lever B only (capacity rebalancing from >= 3.5x over-covered to < 2.0x under-covered reps).
    hi_ex, hi_cov, hi_name, _hi_open = over_reps[0]
    lo_need, lo_cov, lo_name, lo_open, lo_rem = under_reps[0]
    shift_pair = min(hi_ex, lo_need)
    new_lo_cov = (lo_open + shift_pair) / lo_rem if lo_rem > 0 else lo_cov
    yield_bit = (
        f" (~{fmt.money(rebalance_expected_yield, currency_code=currency_code)} at {_fmt_pct(overall_wr_pct)} WR)"
        if rebalance_expected_yield is not None and overall_wr_pct is not None
        else ""
    )
    sample_suffix = " (sample goals)" if goal_basis == "sample" else ""
    outlook = f"Rep coverage ranges {_fmt_mult(lo_cov)}–{_fmt_mult(hi_cov)}"
    driver = (
        f"{hi_name} carries {_fmt_mult(hi_cov)} coverage while {lo_name} sits at {_fmt_mult(lo_cov)} "
        f"({fmt.money(lo_open, currency_code=currency_code)} open vs {fmt.money(lo_rem, currency_code=currency_code)} remaining)."
    )
    lever = f"Shift {fmt.money(shift_pair, currency_code=currency_code)} from {hi_name} to {lo_name}"
    why_now = (
        f"{hi_name} sits at {_fmt_mult(hi_cov)} while {lo_name} has {_fmt_mult(lo_cov)}; "
        f"rebalancing {fmt.money(shift_pair, currency_code=currency_code)} lifts {lo_name} to {_fmt_mult(new_lo_cov)}{yield_bit}"
    )
    prompt = (
        "Add a 'Rep Capacity Reallocation' tab to my Sales Analytics showing over-covered excess, under-covered "
        "deficit, and rebalanceable pipeline, a horizontal bar chart comparing each rep's coverage against a 3x "
        "target, interactive controls to model inbound and open pipeline rebalancing across reps, and a clickable "
        "HubSpot reassignment triage table."
    )
    score = min(90.0, 74.0 + min(12.0, float(hi_cov - lo_cov) * 3.5))
    if goal_basis == "sample":
        score -= 4.0

    return ForwardCandidate(
        score=score,
        theme="rep_operating_leverage",
        dimension="owner",
        item=_make_item(
            rec_id="rep_operating_leverage",
            category="operating_leverage",
            horizon="structural",
            eyebrow="REP LEVERAGE",
            title="Rep Capacity Reallocation",
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=f"{fmt.money(rebalance_pipe, currency_code=currency_code)} to shift",
            cta_label="Model shift",
            suggested_primitive="bar",
            prompt=prompt,
            sample_suffix=sample_suffix,
        ),
    )


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------


def build_strategy_summary(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None = None,
    attention_signals: Sequence[Mapping[str, Any]] | None = None,
    pipeline_deals: Sequence[Mapping[str, Any]] = (),
    owner_labels: Mapping[str, str] | None = None,
    as_of: str | date | datetime | None = None,
    goal_basis: str = "none",
    currency_code: str | None = None,
) -> dict[str, Any]:
    """Return a compact JSON-safe dict of forward strategy metrics with honest ``None`` when uncomputable."""
    del owner_labels  # Reserved for signature parity with detect_forward_candidates.
    norm_goal = _normalize_goal_basis(goal_basis)
    if not isinstance(views, Mapping):
        return {
            "mix_adjusted_landing": None,
            "flat_implied_landing": None,
            "mix_drag_amount": None,
            "feasible_open_pipeline": None,
            "cycle_at_risk_pipeline": None,
            "rescue_cohort_amount": None,
            "rescue_cohort_count": None,
            "q_plus_1_open_pipeline": None,
            "q_plus_1_required_pipeline": None,
            "q_plus_1_weekly_creation_target": None,
            "days_left": None,
            "goal_basis": norm_goal,
        }

    deals = tuple(pipeline_deals or ())
    with fmt.currency_context(currency_code):
        cal = _resolve_calendar(views, overview, as_of)
        mix_res = _compute_mix_adjusted_landing(
            views,
            overview=overview,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )
        feas_res = _compute_feasibility_and_rescue(
            views,
            overview=overview,
            attention_signals=attention_signals,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )
        q1_res = _compute_q_plus_1_cliff(
            views,
            overview=overview,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )

    return {
        "mix_adjusted_landing": _json_money(mix_res.mix_adjusted_landing) if mix_res is not None else None,
        "flat_implied_landing": _json_money(mix_res.flat_implied_landing) if mix_res is not None else None,
        "mix_drag_amount": _json_money(mix_res.mix_drag_amount) if mix_res is not None else None,
        "feasible_open_pipeline": _json_money(feas_res.feasible_open_pipeline),
        "cycle_at_risk_pipeline": _json_money(feas_res.cycle_at_risk_pipeline),
        "rescue_cohort_amount": _json_money(feas_res.rescue_cohort_amount),
        "rescue_cohort_count": feas_res.rescue_cohort_count,
        "q_plus_1_open_pipeline": _json_money(q1_res.q_plus_1_open_pipeline),
        "q_plus_1_required_pipeline": _json_money(q1_res.q_plus_1_required_pipeline),
        "q_plus_1_weekly_creation_target": _json_money(q1_res.q_plus_1_weekly_creation_target),
        "days_left": cal.days_left,
        "goal_basis": norm_goal,
    }


def detect_forward_candidates(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None = None,
    attention_signals: Sequence[Mapping[str, Any]] | None = None,
    pipeline_deals: Sequence[Mapping[str, Any]] = (),
    owner_labels: Mapping[str, str] | None = None,
    as_of: str | date | datetime | None = None,
    goal_basis: str = "none",
    currency_code: str | None = None,
) -> list[ForwardCandidate]:
    """Run all 4 deterministic forward-looking strategy models and return ranked candidates."""
    if not isinstance(views, Mapping):
        return []

    norm_goal = _normalize_goal_basis(goal_basis)
    owners = owner_labels or {}
    deals = tuple(pipeline_deals or ())

    with fmt.currency_context(currency_code):
        cal = _resolve_calendar(views, overview, as_of)
        candidates: list[ForwardCandidate] = []

        mix_res = _compute_mix_adjusted_landing(
            views,
            overview=overview,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )
        mix_cand = _build_mix_adjusted_candidate(
            mix_res,
            cal=cal,
            owner_labels=owners,
            goal_basis=norm_goal,
            currency_code=currency_code,
        )
        if mix_cand is not None:
            candidates.append(mix_cand)

        feas_res = _compute_feasibility_and_rescue(
            views,
            overview=overview,
            attention_signals=attention_signals,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )
        feas_cand = _build_feasibility_rescue_candidate(
            feas_res,
            cal=cal,
            goal_basis=norm_goal,
            currency_code=currency_code,
        )
        if feas_cand is not None:
            candidates.append(feas_cand)

        q1_res = _compute_q_plus_1_cliff(
            views,
            overview=overview,
            pipeline_deals=deals,
            cal=cal,
            goal_basis=norm_goal,
        )
        q1_cand = _build_q_plus_1_cliff_candidate(
            q1_res,
            goal_basis=norm_goal,
            currency_code=currency_code,
        )
        if q1_cand is not None:
            candidates.append(q1_cand)

        rep_cand = _detect_rep_operating_leverage(
            views,
            overview=overview,
            pipeline_deals=deals,
            owner_labels=owners,
            cal=cal,
            goal_basis=norm_goal,
            currency_code=currency_code,
        )
        if rep_cand is not None:
            candidates.append(rep_cand)

    candidates.sort(key=lambda c: (-round(c.score, 4), c.item["id"]))
    return candidates
