"""Deterministic, server-side forward-looking RevOps & strategy analyst engine.

Analyzes already-computed governed Sales Analytics metrics, breakdowns, overview rows,
and projected workspace deals to surface 0-3 ranked, data-backed ``recommended_views``
structured as **Outlook -> Driver -> Lever**, plus optional compact ``strategy_outlook``
forward summary metrics when ``forward_strategy`` is available.

Strict ForkOps 15 invariants:
- Zero business logic in view JS; all forward math & anomaly detection runs server-side.
- Strictly grounded in actual computed workspace numbers (zero fabricated statistics).
- Honors ``min_sample >= 5`` and ``cannot_compute`` / ``None`` honesty (never treats
  unavailable data as zero; returns ``[]`` when no grounded insight meets thresholds).
- Discloses sample goals when ``goal_basis == "sample"`` and respects workspace currency.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from forkops_core.packages.official import import_official_engine

fmt = import_official_engine("sales_analytics", "formatters")

MIN_SAMPLE = 5
MAX_RECOMMENDATIONS = 3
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
_QUARTER_TAG_RE = re.compile(r"\b(Q[1-4])\b")


@dataclass(frozen=True)
class _Candidate:
    score: float
    theme: str
    dimension: str | None
    item: dict[str, str]
    priority: int = 0


def _load_forward_strategy() -> Any | None:
    """Import sibling ``forward_strategy`` module when present; return ``None`` if absent."""
    pkg = __package__ or "forkops_mcp"
    mod_name = f"{pkg}.forward_strategy"
    try:
        return importlib.import_module(mod_name)
    except ModuleNotFoundError as exc:
        if exc.name in {mod_name, "forward_strategy"}:
            return None
        raise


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


def _group_label(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return "Unknown"
    if "_" in text or (text.isupper() and len(text) > 4):
        return text.replace("_", " ").title()
    return text[0].upper() + text[1:] if text[0].islower() else text


def _dim_label(dim_key: str) -> str:
    return _DIM_LABELS.get(dim_key, _group_label(dim_key))


def _seg_label(dim_key: str, raw_val: Any, owner_labels: Mapping[str, str]) -> str:
    raw = str(raw_val or "").strip()
    if dim_key == "owner":
        return str(owner_labels.get(raw) or raw)
    if dim_key == "deal_size_band":
        return fmt.deal_size_label(raw)
    return _group_label(raw)


def _period_tag(overview: Mapping[str, Any] | None, views: Mapping[str, Any] | None) -> str:
    candidates: list[Any] = []
    if isinstance(overview, Mapping) and isinstance(overview.get("calendar"), Mapping):
        candidates.append(overview["calendar"].get("period"))
    if isinstance(views, Mapping):
        pacing = views.get("pacing")
        if isinstance(pacing, Mapping):
            candidates.append(pacing.get("period"))
        mov = views.get("pipeline_movement")
        if isinstance(mov, Mapping):
            candidates.append(mov.get("period"))
    for raw in candidates:
        if isinstance(raw, str):
            m = _QUARTER_TAG_RE.search(raw.upper())
            if m:
                return m.group(1)
    return ""


def _fmt_pct(val: Decimal, *, signed: bool = False) -> str:
    rounded = float(val)
    return f"{rounded:+.1f}%" if signed else f"{rounded:.1f}%"


def _fmt_pts(val: Decimal, *, signed: bool = True) -> str:
    rounded = float(val)
    return f"{rounded:+.1f} pts" if signed else f"{rounded:.1f} pts"


def _fmt_mult(val: Decimal, *, signed: bool = False) -> str:
    rounded = float(val)
    return f"{rounded:+.1f}x" if signed else f"{rounded:.1f}x"


def _parse_day(raw: Any) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _is_closed_won(deal: Mapping[str, Any]) -> bool:
    if deal.get("is_closed_won") is True:
        return True
    stage = str(deal.get("dealstage") or deal.get("stage_label") or "").strip().lower()
    return stage in {"closed won", "closedwon"}


def _is_closed_lost(deal: Mapping[str, Any]) -> bool:
    if deal.get("is_closed_lost") is True:
        return True
    stage = str(deal.get("dealstage") or deal.get("stage_label") or "").strip().lower()
    return stage in {"closed lost", "closedlost"}


def _deal_cycle_days(deal: Mapping[str, Any]) -> Decimal | None:
    explicit = _dec(deal.get("cycle_days"))
    if explicit is not None and explicit >= 0:
        return explicit
    c_day = _parse_day(deal.get("createdate"))
    cl_day = _parse_day(deal.get("closedate"))
    if c_day is None or cl_day is None:
        return None
    delta = (cl_day - c_day).days
    if 0 <= delta <= 3650:
        return Decimal(delta)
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
    suggested_primitive: str,
    prompt: str,
    impact_label: str | None = None,
    cta_label: str | None = None,
) -> dict[str, str]:
    prim = suggested_primitive if suggested_primitive in SUGGESTED_PRIMITIVES else "bar"
    cat = category if category in REC_CATEGORIES else "strategic_shift"
    hor = horizon if horizon in REC_HORIZONS else "structural"
    item: dict[str, str] = {
        "id": _clean(rec_id, 64),
        "category": cat,
        "horizon": hor,
        "eyebrow": _clean(eyebrow, 32).upper(),
        "title": _clean(title, 80),
        "outlook": _clean(outlook.rstrip("."), 180),
        "driver": _clean(driver, 200),
        "lever": _clean(lever.rstrip("."), 220),
        "why_now": _clean(why_now, 280),
        "suggested_primitive": prim,
        "prompt": _clean(prompt, 520),
    }
    if impact_label is not None:
        clean_impact = _clean(impact_label, 32)
        if clean_impact:
            item["impact_label"] = clean_impact
    if cta_label is not None:
        clean_cta = _clean(cta_label, 28)
        if clean_cta:
            item["cta_label"] = clean_cta
    return item


def _normalize_item(raw: Any) -> dict[str, str] | None:
    """Sanitize and enforce #34 contract bounds on an external/forward candidate item."""
    if not isinstance(raw, Mapping):
        return None
    rec_id = _clean(str(raw.get("id") or ""), 64)
    title = _clean(str(raw.get("title") or ""), 80)
    why_now = _clean(str(raw.get("why_now") or ""), 280)
    prompt = _clean(str(raw.get("prompt") or ""), 520)
    raw_prim = str(raw.get("suggested_primitive") or "").strip()
    if not (rec_id and title and why_now and prompt and raw_prim in SUGGESTED_PRIMITIVES):
        return None

    item: dict[str, str] = {
        "id": rec_id,
        "title": title,
        "why_now": why_now,
        "suggested_primitive": raw_prim,
        "prompt": prompt,
    }
    raw_cat = str(raw.get("category") or "").strip()
    if raw_cat in REC_CATEGORIES:
        item["category"] = raw_cat
    raw_hor = str(raw.get("horizon") or "").strip()
    if raw_hor in REC_HORIZONS:
        item["horizon"] = raw_hor
    if raw.get("eyebrow"):
        clean_eb = _clean(str(raw["eyebrow"]), 32).upper()
        if clean_eb:
            item["eyebrow"] = clean_eb
    for key, limit in (
        ("outlook", 180),
        ("driver", 200),
        ("lever", 220),
        ("impact_label", 32),
        ("cta_label", 28),
    ):
        if raw.get(key) is not None:
            cleaned = _clean(str(raw[key]), limit)
            if cleaned:
                item[key] = cleaned
    return item


def _detect_rep_pacing_dispersion(
    overview: Mapping[str, Any] | None,
    *,
    goal_basis: str,
    currency_code: str | None,
    period_tag: str = "",
) -> _Candidate | None:
    if goal_basis == "none" or not isinstance(overview, Mapping):
        return None
    raw_reps = overview.get("reps")
    if not isinstance(raw_reps, Sequence):
        return None

    reps: list[tuple[Decimal, Decimal, Decimal, Decimal, str]] = []
    for r in raw_reps:
        if not isinstance(r, Mapping):
            continue
        pace = _dec(r.get("pace_pct"))
        quota = _dec(r.get("quota"))
        won = _dec(r.get("closed_won"))
        att = _dec(r.get("attainment_pct"))
        if pace is None or quota is None or quota <= 0 or won is None:
            continue
        name = str(r.get("name") or r.get("rep") or "").strip()
        if not name:
            continue
        reps.append((pace, att if att is not None else Decimal(0), won, quota, name))

    if len(reps) < 3:
        return None

    reps.sort(key=lambda item: (-item[0], -item[2], item[4]))
    top = reps[0]
    bot = reps[-1]
    spread = top[0] - bot[0]
    bot_rem = max(Decimal(0), bot[3] - bot[2])
    lagging = [r for r in reps if r[0] < Decimal("90.0")] or [bot]
    lag_rem = sum((max(Decimal(0), r[3] - r[2]) for r in lagging), Decimal(0))

    rep_summary = overview.get("rep_summary") if isinstance(overview.get("rep_summary"), Mapping) else {}
    top2_share = _dec(rep_summary.get("top2_share_pct"))
    at_risk_n = int(rep_summary.get("at_risk_count") or 0)
    sample_note = " (sample goals)" if goal_basis == "sample" else ""
    q_prefix = f"{period_tag} " if period_tag else ""

    if spread >= Decimal("25.0") or (bot[0] < Decimal("75.0") and top[0] >= Decimal("100.0")):
        score = min(96.0, 58.0 + float(spread) * 0.42 + (6.0 if at_risk_n >= 2 else 0.0))
        if goal_basis == "sample":
            score -= 8.0
        outlook = f"{bot[4]} trails at {_fmt_pct(bot[0])} pace"
        driver = (
            f"A {_fmt_pts(spread, signed=False)} pace spread across {len(reps)} reps leaves "
            f"{fmt.money(lag_rem, currency_code=currency_code)} remaining on "
            f"{len(lagging)} behind-pace {'rep' if len(lagging) == 1 else 'reps'}{sample_note}."
        )
        lever = f"Review {bot[4]}'s late-stage deals ({fmt.money(bot_rem, currency_code=currency_code)} left)"
        why_now = (
            f"{top[4]} is pacing at {_fmt_pct(top[0])} ({fmt.money(top[2], currency_code=currency_code)} won) "
            f"while {bot[4]} sits at {_fmt_pct(bot[0])} — a {_fmt_pts(spread, signed=False)} spread "
            f"with {fmt.money(lag_rem, currency_code=currency_code)} remaining on lagging reps{sample_note}."
        )
        impact_label = (
            f"{fmt.money(lag_rem, currency_code=currency_code)} gap"
            if lag_rem > 0
            else f"{_fmt_pts(spread, signed=False)} spread"
        )
        prompt = (
            "Add a 'Rep Attainment & Quota Gap' tab to my Sales Analytics showing current trajectory, quota target, "
            "and required lift, a horizontal bar chart comparing each rep against individual quota, interactive "
            "controls to model a +10% close-rate lift on lagging reps, and a clickable HubSpot triage table of "
            "late-stage deals."
        )
        return _Candidate(
            score=score,
            theme="rep_pacing",
            dimension="owner",
            item=_make_item(
                rec_id="rep_attainment_vs_quota",
                category="operating_leverage",
                horizon="this_quarter",
                eyebrow=f"{q_prefix}REP LEVERAGE",
                title="Rep Attainment & Quota Gap Plan",
                outlook=outlook,
                driver=driver,
                lever=lever,
                why_now=why_now,
                impact_label=impact_label,
                cta_label="Model levers",
                suggested_primitive="bar",
                prompt=prompt,
            ),
        )

    if top2_share is not None and top2_share >= Decimal("65.0"):
        score = min(88.0, 52.0 + float(top2_share - Decimal("50")) * 0.6)
        if goal_basis == "sample":
            score -= 8.0
        outlook = f"Top 2 reps carry {_fmt_pct(top2_share)} of bookings"
        driver = (
            f"Bookings across {len(reps)} reps rely heavily on 2 performers ({fmt.money(top[2], currency_code=currency_code)} "
            f"from {top[4]}) while {bot[4]} sits at {_fmt_pct(bot[0])} pace{sample_note}."
        )
        lever = f"Backstop {bot[4]} ({fmt.money(bot_rem, currency_code=currency_code)} left) via deal reviews"
        why_now = (
            f"Top 2 reps carry {_fmt_pct(top2_share)} of closed-won revenue across {len(reps)} reps "
            f"({top[4]} leads at {_fmt_pct(top[0])} pace){sample_note} — broaden pipeline support to de-risk landing."
        )
        prompt = (
            "Add a 'Rep Concentration & Quota Risk' tab to my Sales Analytics showing closed-won bookings, quota "
            "target, and the gap on trailing reps, a horizontal bar chart of rep attainment against quota, "
            "interactive controls to filter trailing reps or model a +10% conversion lift, and a clickable "
            "HubSpot open-deal triage table."
        )
        return _Candidate(
            score=score,
            theme="rep_pacing",
            dimension="owner",
            item=_make_item(
                rec_id="rep_attainment_vs_quota",
                category="operating_leverage",
                horizon="this_quarter",
                eyebrow=f"{q_prefix}REP RISK",
                title="Rep Concentration & Quota Risk",
                outlook=outlook,
                driver=driver,
                lever=lever,
                why_now=why_now,
                impact_label=f"{_fmt_pct(top2_share)} top-2",
                cta_label="Model levers",
                suggested_primitive="bar",
                prompt=prompt,
            ),
        )
    return None


def _detect_coverage_imbalance(
    views: Mapping[str, Any],
    *,
    goal_basis: str,
    owner_labels: Mapping[str, str],
    currency_code: str | None,
    period_tag: str = "",
) -> _Candidate | None:
    if goal_basis == "none":
        return None
    cov = views.get("coverage")
    if not isinstance(cov, Mapping) or cov.get("display_state") != "ready":
        return None
    rows = cov.get("rows")
    if not isinstance(rows, Sequence):
        return None

    sample_note = " (sample goals)" if goal_basis == "sample" else ""
    q_prefix = f"{period_tag} " if period_tag else ""
    rep_covs: list[tuple[Decimal, Decimal, Decimal | None, str]] = []
    team_row: Mapping[str, Any] | None = None
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        if r.get("rep") == "team":
            team_row = r
            continue
        c_val = _dec(r.get("coverage"))
        open_amt = _dec(r.get("open_pipeline")) or Decimal(0)
        rem_q = _dec(r.get("remaining_quota"))
        if c_val is None:
            continue
        raw_rep = str(r.get("rep") or "")
        name = str(r.get("name") or owner_labels.get(raw_rep) or raw_rep).strip()
        if name:
            rep_covs.append((c_val, open_amt, rem_q, name))

    if len(rep_covs) >= 3:
        rep_covs.sort(key=lambda item: (-item[0], -item[1], item[3]))
        hi = rep_covs[0]
        lo = rep_covs[-1]
        spread = hi[0] - lo[0]
        if spread >= Decimal("1.5") and lo[0] < Decimal("2.0") and hi[0] >= Decimal("3.0"):
            score = min(92.0, 58.0 + float(spread) * 8.0)
            if goal_basis == "sample":
                score -= 8.0
            lo_shortfall = (
                max(Decimal(0), lo[2] * Decimal("3") - lo[1])
                if lo[2] is not None and lo[2] > 0
                else None
            )
            outlook = f"Rep coverage ranges {_fmt_mult(lo[0])}–{_fmt_mult(hi[0])}"
            driver = (
                f"Open pipeline coverage spans {_fmt_mult(lo[0])} to {_fmt_mult(hi[0])} across {len(rep_covs)} reps "
                f"({fmt.money(hi[1], currency_code=currency_code)} with {hi[3]} vs "
                f"{fmt.money(lo[1], currency_code=currency_code)} with {lo[3]}){sample_note}."
            )
            if lo_shortfall is not None and lo_shortfall > 0:
                lever = f"Add {fmt.money(lo_shortfall, currency_code=currency_code)} pipe to {lo[3]} for 3.0x"
                impact_label = f"{fmt.money(lo_shortfall, currency_code=currency_code)} short"
            else:
                lever = (
                    f"Rebalance inbound routing and mid-funnel deals from {hi[3]} ({_fmt_mult(hi[0])}) "
                    f"to {lo[3]} ({_fmt_mult(lo[0])}) to close the {_fmt_mult(spread)} coverage spread."
                )
                impact_label = f"{_fmt_mult(lo[0])}–{_fmt_mult(hi[0])} span"
            why_now = (
                f"Coverage spans {_fmt_mult(lo[0])} ({lo[3]}) to {_fmt_mult(hi[0])} ({hi[3]}) across "
                f"{len(rep_covs)} reps{sample_note} — rebalance open pipeline vs remaining quota."
            )
            prompt = (
                "Add a 'Rep Pipeline Rebalance' tab to my Sales Analytics showing team coverage, 3.0x target, and "
                "pipeline gap, a horizontal bar chart comparing each rep's open pipeline against 3x remaining quota, "
                "interactive controls to compare current vs. rebalanced inbound distribution, and a clickable "
                "HubSpot deal-triage table."
            )
            return _Candidate(
                score=score,
                theme="coverage_imbalance",
                dimension="owner",
                item=_make_item(
                    rec_id="rep_coverage_imbalance",
                    category="operating_leverage",
                    horizon="this_quarter",
                    eyebrow=f"{q_prefix}REP COVERAGE",
                    title="Rep Pipeline Rebalance Plan",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=impact_label,
                    cta_label="Model levers",
                    suggested_primitive="bar",
                    prompt=prompt,
                ),
            )

    if isinstance(team_row, Mapping):
        team_cov = _dec(team_row.get("coverage"))
        team_delta = None if cov.get("history_starts_date") else _dec(team_row.get("coverage_delta"))
        open_amt = _dec(team_row.get("open_pipeline"))
        rem_q = _dec(team_row.get("remaining_quota"))
        if team_cov is not None and (
            team_cov < Decimal("2.2") or (team_delta is not None and team_delta <= Decimal("-0.5"))
        ):
            score = 62.0 + (12.0 if team_cov < Decimal("2.0") else 0.0) + (
                min(16.0, float(abs(team_delta)) * 10.0) if team_delta is not None and team_delta < 0 else 0.0
            )
            if goal_basis == "sample":
                score -= 8.0
            delta_bit = (
                f" ({_fmt_mult(team_delta, signed=True)} vs prior {cov.get('compare', 'quarter')})"
                if team_delta is not None
                else ""
            )
            amt_bit = (
                f" with {fmt.money(open_amt, currency_code=currency_code)} open vs "
                f"{fmt.money(rem_q, currency_code=currency_code)} remaining"
                if open_amt is not None and rem_q is not None and rem_q > 0
                else ""
            )
            needed_3x = rem_q * Decimal("3") if rem_q is not None and rem_q > 0 else None
            pipe_shortfall = (
                max(Decimal(0), needed_3x - open_amt)
                if needed_3x is not None and open_amt is not None
                else None
            )
            outlook = f"Team coverage at {_fmt_mult(team_cov)} (below 3.0x)"
            if pipe_shortfall is not None and pipe_shortfall > 0 and needed_3x is not None:
                driver = (
                    f"Open pipeline is {fmt.money(pipe_shortfall, currency_code=currency_code)} short of 3.0x "
                    f"({fmt.money(needed_3x, currency_code=currency_code)} required on {fmt.money(rem_q, currency_code=currency_code)} remaining){sample_note}."
                )
                lever = f"Add {fmt.money(pipe_shortfall, currency_code=currency_code)} in qualified pipe"
                impact_label = f"{fmt.money(pipe_shortfall, currency_code=currency_code)} gap"
            else:
                driver = (
                    f"Active open pipeline coverage ({_fmt_mult(team_cov)}) sits below healthy buffer levels{delta_bit}{sample_note}."
                )
                lever = "Build qualified pipe on low-coverage reps"
                impact_label = f"{_fmt_mult(team_cov)} cover"
            why_now = (
                f"Team coverage stands at {_fmt_mult(team_cov)}{delta_bit}{amt_bit}{sample_note}"
                + (
                    f" — {fmt.money(pipe_shortfall, currency_code=currency_code)} short of 3.0x buffer."
                    if pipe_shortfall is not None and pipe_shortfall > 0
                    else " — accelerate late-stage progression and pipeline build."
                )
            )
            prompt = (
                "Add a 'Coverage Gap & Pipeline Matrix' tab to my Sales Analytics showing open pipeline, 3.0x target, "
                "and creation lift needed, a rep-by-stage heatmap of open pipeline, interactive controls to filter "
                "by stage or model conversion lift scenarios, and a clickable HubSpot late-stage deal-triage table."
            )
            return _Candidate(
                score=score,
                theme="coverage_imbalance",
                dimension=None,
                item=_make_item(
                    rec_id="coverage_stage_heatmap",
                    category="forecast_risk",
                    horizon="this_quarter",
                    eyebrow=f"{q_prefix}COVERAGE GAP",
                    title="Coverage Gap & Pipeline Matrix",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=impact_label,
                    cta_label="Model levers",
                    suggested_primitive="heatmap",
                    prompt=prompt,
                ),
            )
    return None


def _detect_win_rate_momentum(
    views: Mapping[str, Any],
    *,
    owner_labels: Mapping[str, str],
) -> _Candidate | None:
    www = views.get("where_we_win")
    if not isinstance(www, Mapping) or www.get("display_state") not in {"ready", None}:
        return None
    rows = www.get("rows")
    if not isinstance(rows, Sequence):
        return None

    traj = www.get("trajectory") if isinstance(www.get("trajectory"), Mapping) else {}
    rec_lbl = str(traj.get("recent_label") or "").strip()
    pri_lbl = str(traj.get("prior_label") or "").strip()
    traj_label = (
        str(traj.get("comparison_label") or "").strip()
        or (f"{rec_lbl} vs {pri_lbl}" if rec_lbl and pri_lbl else "Recent 2Q vs Prior 2Q")
    )

    by_dim: dict[str, list[tuple[Decimal, int, Mapping[str, Any]]]] = {}
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        if str(r.get("value") or "") == "(missing)":
            continue
        closed_n = int(r.get("closed_count") or 0)
        if closed_n < MIN_SAMPLE:
            continue
        rec_n = r.get("recent_closed_count")
        pri_n = r.get("prior_closed_count")
        if (rec_n is not None and int(rec_n) < MIN_SAMPLE) or (pri_n is not None and int(pri_n) < MIN_SAMPLE):
            continue
        delta = _dec(r.get("win_rate_delta_pts"))
        rec_wr = _dec(r.get("recent_win_rate_pct"))
        pri_wr = _dec(r.get("prior_win_rate_pct"))
        if delta is None or rec_wr is None or pri_wr is None:
            continue
        if not r.get("win_rate_delta_material") or abs(delta) < Decimal("6.0"):
            continue
        dim = str(r.get("dimension") or "").strip()
        if not dim:
            continue
        by_dim.setdefault(dim, []).append((delta, closed_n, r))

    if not by_dim:
        return None

    best_dim_score = -1.0
    best_dim: str | None = None
    best_entries: list[tuple[Decimal, int, Mapping[str, Any]]] = []
    for dim, entries in sorted(by_dim.items()):
        entries_sorted = sorted(
            entries,
            key=lambda item: (-abs(item[0]), -item[1], str(item[2].get("value") or "")),
        )
        max_abs = float(abs(entries_sorted[0][0]))
        has_both_dirs = any(d > 0 for d, _, _ in entries_sorted) and any(d < 0 for d, _, _ in entries_sorted)
        score = min(97.0, 62.0 + max_abs * 1.35 + (7.0 if has_both_dirs else 0.0))
        if score > best_dim_score:
            best_dim_score = score
            best_dim = dim
            best_entries = entries_sorted

    if best_dim is None or not best_entries:
        return None

    top_delta, top_n, top_row = best_entries[0]
    dim_title = _dim_label(best_dim)
    top_name = _seg_label(best_dim, top_row.get("value"), owner_labels)
    top_pri = _dec(top_row.get("prior_win_rate_pct"))
    top_rec = _dec(top_row.get("recent_win_rate_pct"))
    assert top_pri is not None and top_rec is not None
    top_align = str(top_row.get("open_alignment") or "")

    opp = next((e for e in best_entries[1:] if (e[0] > 0) != (top_delta > 0)), None)
    opp_name = ""
    opp_rec: Decimal | None = None
    if opp is not None:
        opp_delta, _opp_n, opp_row = opp
        opp_name = _seg_label(best_dim, opp_row.get("value"), owner_labels)
        opp_rec = _dec(opp_row.get("recent_win_rate_pct"))
        opp_bit = (
            f" while {opp_name} moved {_fmt_pts(opp_delta)} to {_fmt_pct(opp_rec)}"
            if opp_rec is not None
            else ""
        )
    else:
        opp_bit = ""

    is_drop = top_delta < 0
    if is_drop:
        category = "forecast_risk" if top_align == "over_indexed" else "strategic_shift"
        horizon = "this_quarter" if top_align == "over_indexed" else "structural"
        eyebrow = "WIN-RATE DROP"
        outlook = f"{top_name} win rate fell {_fmt_pts(top_delta)}"
        driver = (
            f"{top_name} ({dim_title}) shifted {_fmt_pts(top_delta)} "
            f"({_fmt_pct(top_pri)} -> {_fmt_pct(top_rec)}, n={top_n}){opp_bit} in {traj_label}."
        )
        if opp is not None and opp_rec is not None:
            lever = f"Qualify {top_name} tighter, shift to {opp_name}"
        else:
            lever = f"Audit recent {top_name} losses"
    else:
        category = "strategic_shift"
        horizon = "structural"
        eyebrow = "WIN-RATE SHIFT"
        outlook = f"{top_name} win rate rose {_fmt_pts(top_delta)}"
        driver = (
            f"{top_name} ({dim_title}) climbed {_fmt_pts(top_delta)} "
            f"({_fmt_pct(top_pri)} -> {_fmt_pct(top_rec)}, n={top_n}){opp_bit} in {traj_label}."
        )
        if opp is not None and opp_rec is not None:
            lever = f"Shift outbound into {top_name} ({_fmt_pct(top_rec)})"
        else:
            lever = f"Expand {top_name} pipe ({_fmt_pct(top_rec)} WR)"

    why_now = (
        f"{top_name} ({dim_title}) win rate shifted {_fmt_pts(top_delta)} "
        f"({_fmt_pct(top_pri)} -> {_fmt_pct(top_rec)}, n={top_n}){opp_bit} in {traj_label} "
        f"— align open-pipeline mix to capture the shift."
    )
    prompt = (
        f"Add a '{dim_title} Win-Rate Shift & Mix Lever' tab to my Sales Analytics grouped by {dim_title.lower()}, "
        f"showing recent win rate vs. prior baseline and implied open-yield shift, a dumbbell chart comparing "
        f"prior vs. recent win rates by {dim_title.lower()}, interactive controls to filter segments or model "
        f"mix reallocation, and a clickable HubSpot open-deal triage table."
    )
    return _Candidate(
        score=best_dim_score,
        theme="win_rate_momentum",
        dimension=best_dim,
        item=_make_item(
            rec_id=f"win_rate_shift_{best_dim}",
            category=category,
            horizon=horizon,
            eyebrow=eyebrow,
            title=f"{dim_title} Win-Rate Shift & Mix Lever",
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=f"{_fmt_pts(top_delta)} shift",
            cta_label="Model levers",
            suggested_primitive="dumbbell",
            prompt=prompt,
        ),
    )


def _detect_win_rate_divergence(
    views: Mapping[str, Any],
    *,
    owner_labels: Mapping[str, str],
    exclude_dimension: str | None = None,
) -> _Candidate | None:
    www = views.get("where_we_win")
    if not isinstance(www, Mapping) or www.get("display_state") not in {"ready", None}:
        return None
    rows = www.get("rows")
    if not isinstance(rows, Sequence):
        return None

    by_dim: dict[str, list[tuple[Decimal, int, Mapping[str, Any]]]] = {}
    for r in rows:
        if not isinstance(r, Mapping) or str(r.get("value") or "") == "(missing)":
            continue
        closed_n = int(r.get("closed_count") or 0)
        wr = _dec(r.get("win_rate_pct"))
        if closed_n < MIN_SAMPLE or wr is None:
            continue
        dim = str(r.get("dimension") or "").strip()
        if dim:
            by_dim.setdefault(dim, []).append((wr, closed_n, r))

    populated_dims = [d for d, vals in sorted(by_dim.items()) if len(vals) >= 2]
    if not populated_dims:
        return None

    # Prefer a dimension distinct from momentum shift if available.
    search_dims = [d for d in populated_dims if d != exclude_dimension] or populated_dims

    best_choice: tuple[float, str, list[tuple[Decimal, int, Mapping[str, Any]]], Mapping[str, Any] | None] | None = None
    for dim in search_dims:
        vals = sorted(by_dim[dim], key=lambda item: (-item[0], -item[1], str(item[2].get("value") or "")))
        spread = vals[0][0] - vals[-1][0]
        misaligned = next(
            (
                item[2]
                for item in vals
                if item[2].get("open_alignment") in {"over_indexed", "under_fed"}
                and _dec(item[2].get("open_share_pct")) is not None
            ),
            None,
        )
        if spread < Decimal("15.0") and misaligned is None:
            continue
        score = min(90.0, 50.0 + float(spread) * 0.78 + (10.0 if misaligned is not None else 0.0))
        if best_choice is None or score > best_choice[0]:
            best_choice = (score, dim, vals, misaligned)

    if best_choice is None:
        return None

    score, dim, vals, misaligned = best_choice
    hi_wr, hi_n, hi_row = vals[0]
    lo_wr, lo_n, lo_row = vals[-1]
    spread = hi_wr - lo_wr
    dim_title = _dim_label(dim)
    hi_name = _seg_label(dim, hi_row.get("value"), owner_labels)
    lo_name = _seg_label(dim, lo_row.get("value"), owner_labels)

    other_dims = [d for d in populated_dims if d != dim]
    use_heatmap = bool(other_dims)
    second_dim = other_dims[0] if other_dims else None

    if misaligned is not None:
        m_name = _seg_label(dim, misaligned.get("value"), owner_labels)
        m_open = _dec(misaligned.get("open_share_pct"))
        m_wr = _dec(misaligned.get("win_rate_pct"))
        is_over = misaligned.get("open_alignment") == "over_indexed"
        m_kind = "over-indexed" if is_over else "under-fed"
        category = "forecast_risk" if is_over else "strategic_shift"
        horizon = "this_quarter"
        eyebrow = "MIX MISALIGNMENT"
        if m_open is not None and m_wr is not None:
            outlook = (
                f"Pipe over-indexed in {m_name} ({_fmt_pct(m_wr)} WR)"
                if is_over
                else f"{m_name} ({_fmt_pct(m_wr)} WR) is under-fed"
            )
            driver = (
                f"{dim_title} win rates diverge by {_fmt_pts(spread, signed=False)}: "
                f"{hi_name} wins {_fmt_pct(hi_wr)} (n={hi_n}) vs {lo_name} at {_fmt_pct(lo_wr)} (n={lo_n})."
            )
            lever = (
                f"Tighten {m_name} qualification"
                if is_over and dim == "deal_size_band"
                else f"Shift pipe from {m_name} toward {hi_name}"
                if is_over
                else f"Route outbound into {m_name} ({_fmt_pct(m_wr)} WR)"
            )
            why_now = (
                f"{dim_title} win rates span {_fmt_pct(hi_wr)} ({hi_name}, n={hi_n}) to {_fmt_pct(lo_wr)} "
                f"({lo_name}, n={lo_n}), and open pipeline is {m_kind} in {m_name} "
                f"({_fmt_pct(m_open)} open $ at {_fmt_pct(m_wr)} win rate)."
            )
        else:
            outlook = f"{hi_name} wins {_fmt_pct(hi_wr)} vs {lo_name} {_fmt_pct(lo_wr)}"
            driver = (
                f"{dim_title} win rates span {_fmt_pct(hi_wr)} ({hi_name}, n={hi_n}) to {_fmt_pct(lo_wr)} "
                f"({lo_name}, n={lo_n}) — a {_fmt_pts(spread, signed=False)} gap."
            )
            lever = f"Qualify {lo_name} tighter" if dim == "deal_size_band" else f"Shift pipe build toward {hi_name}"
            why_now = (
                f"{dim_title} win rates span {_fmt_pct(hi_wr)} ({hi_name}, n={hi_n}) to {_fmt_pct(lo_wr)} "
                f"({lo_name}, n={lo_n}) — a {_fmt_pts(spread, signed=False)} gap."
            )
    else:
        category = "strategic_shift"
        horizon = "structural"
        eyebrow = "SEGMENT SPREAD"
        outlook = f"{hi_name} wins {_fmt_pct(hi_wr)} vs {lo_name} {_fmt_pct(lo_wr)}"
        driver = (
            f"{dim_title} win rates span {_fmt_pct(hi_wr)} ({hi_name}, n={hi_n}) down to {_fmt_pct(lo_wr)} "
            f"({lo_name}, n={lo_n}) — a {_fmt_pts(spread, signed=False)} gap."
        )
        lever = f"Qualify {lo_name} tighter" if dim == "deal_size_band" else f"Focus outbound on {hi_name} ({_fmt_pct(hi_wr)} WR)"
        why_now = (
            f"{dim_title} win rates span {_fmt_pct(hi_wr)} ({hi_name}, n={hi_n}) down to {_fmt_pct(lo_wr)} "
            f"({lo_name}, n={lo_n}) — a {_fmt_pts(spread, signed=False)} gap."
        )

    if use_heatmap and second_dim is not None:
        second_title = _dim_label(second_dim)
        title = f"{dim_title} × {second_title} Mix Matrix"
        prompt = (
            f"Add a '{title}' tab to my Sales Analytics showing blended open yield, sweet-spot benchmark, and "
            f"mix-shift lift, a {dim_title.lower()} by {second_title.lower()} win-rate heatmap, interactive "
            f"controls to toggle open-pipeline alignment vs. closed win rate, and a clickable HubSpot open-deal "
            f"triage table."
        )
        prim = "heatmap"
    else:
        title = f"{dim_title} Win-Rate & Mix Lever"
        prompt = (
            f"Add a '{title}' tab to my Sales Analytics grouped by {dim_title.lower()}, showing blended win rate, "
            f"top-segment benchmark, and mix-shift lift, a horizontal bar chart comparing segment win rates "
            f"against overall win rate, interactive controls to model open-mix reallocation, and a clickable "
            f"HubSpot open-deal triage table."
        )
        prim = "bar"

    return _Candidate(
        score=score,
        theme="win_rate_divergence",
        dimension=dim,
        item=_make_item(
            rec_id=f"win_rate_matrix_{dim}",
            category=category,
            horizon=horizon,
            eyebrow=eyebrow,
            title=title,
            outlook=outlook,
            driver=driver,
            lever=lever,
            why_now=why_now,
            impact_label=f"{_fmt_pts(spread, signed=False)} gap",
            cta_label="Model levers",
            suggested_primitive=prim,
            prompt=prompt,
        ),
    )


def _detect_pipeline_slippage_funnel(
    views: Mapping[str, Any],
    *,
    attention_signals: Sequence[Mapping[str, Any]] | None,
    currency_code: str | None,
    period_tag: str = "",
) -> _Candidate | None:
    q_prefix = f"{period_tag} " if period_tag else ""
    movement = views.get("pipeline_movement")
    windows = movement.get("windows") if isinstance(movement, Mapping) and isinstance(movement.get("windows"), Mapping) else {}
    best_win: tuple[str, Mapping[str, Any]] | None = None
    for wkey, wlabel in (("week", "this week"), ("qtd", "quarter to date")):
        wobj = windows.get(wkey)
        if isinstance(wobj, Mapping) and wobj.get("status") == "ok":
            slipped = abs(_dec(wobj.get("slipped")) or Decimal(0))
            if slipped > 0:
                best_win = (wlabel, wobj)
                break
            if best_win is None:
                best_win = (wlabel, wobj)

    if best_win is not None:
        wlabel, wobj = best_win
        start_open = abs(_dec(wobj.get("start_open")) or Decimal(0))
        slipped = abs(_dec(wobj.get("slipped")) or Decimal(0))
        lost = abs(_dec(wobj.get("closed_lost")) or Decimal(0))
        downsized = abs(_dec(wobj.get("downsized")) or Decimal(0))
        slipped_pct = (slipped / start_open * Decimal(100)) if start_open > 0 else Decimal(0)
        erosion = slipped + lost + downsized
        erosion_pct = (erosion / start_open * Decimal(100)) if start_open > 0 else Decimal(0)

        slip_bucket = next(
            (b for b in (wobj.get("buckets") or []) if isinstance(b, Mapping) and b.get("key") == "slipped"),
            None,
        )
        slip_count = int(slip_bucket.get("count") or 0) if isinstance(slip_bucket, Mapping) else 0

        if slipped >= Decimal("25000") or (start_open > 0 and slipped_pct >= Decimal("8.0")):
            score = min(94.0, 60.0 + float(slipped_pct) * 1.4 + (6.0 if slip_count >= 3 else 0.0))
            cnt_bit = f" ({slip_count:,} {'deal' if slip_count == 1 else 'deals'})" if slip_count > 0 else ""
            pct_bit = f" — {_fmt_pct(slipped_pct)} of start open pipeline" if start_open > 0 else ""
            outlook = f"{fmt.money(slipped, currency_code=currency_code)} slipped {wlabel}"
            driver = (
                f"Close-date pushouts drained {_fmt_pct(slipped_pct)} of start open pipeline "
                f"({fmt.money(start_open, currency_code=currency_code)} start), signaling late-stage dwell friction."
                if start_open > 0
                else f"Repeated close-date pushouts removed {fmt.money(slipped, currency_code=currency_code)} from current-quarter close windows."
            )
            lever = (
                f"Triage {slip_count:,} slipped {'deal' if slip_count == 1 else 'deals'} ({fmt.money(slipped, currency_code=currency_code)})"
                if slip_count > 0
                else f"Triage {fmt.money(slipped, currency_code=currency_code)} in slipped deals"
            )
            why_now = (
                f"{fmt.money(slipped, currency_code=currency_code)} slipped out {wlabel}{cnt_bit}{pct_bit} "
                f"— triage stuck late-stage deals to recover quarter landing."
            )
            prompt = (
                "Add a 'Slipped Deal Rescue & Stage Funnel' tab to my Sales Analytics showing slipped pipeline, "
                "recoverable target, and required rescue rate, a cumulative stage funnel with median stage dwell "
                "time, interactive controls to filter by owner or stage, and a clickable HubSpot slipped-deal "
                "triage table."
            )
            return _Candidate(
                score=score,
                theme="pipeline_slippage",
                dimension=None,
                item=_make_item(
                    rec_id="pipeline_slippage_funnel",
                    category="deal_rescue",
                    horizon="this_quarter",
                    eyebrow=f"{q_prefix}DEAL RESCUE",
                    title="Slipped Deal Rescue & Stage Funnel",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=f"{fmt.money(slipped, currency_code=currency_code)} slipped",
                    cta_label="Triage deals",
                    suggested_primitive="funnel",
                    prompt=prompt,
                ),
            )

        if start_open > 0 and erosion_pct >= Decimal("15.0") and (_dec(wobj.get("net_change")) or Decimal(0)) < 0:
            score = min(84.0, 52.0 + float(erosion_pct) * 0.9)
            outlook = f"{fmt.money(erosion, currency_code=currency_code)} pipe eroded {wlabel}"
            driver = (
                f"Combined slipped, closed-lost, and downsized movement drove net pipeline contraction "
                f"({fmt.money(erosion, currency_code=currency_code)} out vs {fmt.money(start_open, currency_code=currency_code)} start)."
            )
            lever = "Review top drop-off stage & late-stage deals"
            why_now = (
                f"Pipeline erosion (slipped, lost & downsized) totaled {fmt.money(erosion, currency_code=currency_code)} "
                f"{wlabel} — {_fmt_pct(erosion_pct)} of start open pipeline."
            )
            prompt = (
                "Add a 'Pipeline Erosion & Conversion Funnel' tab to my Sales Analytics showing starting open "
                "pipeline, net erosion, and replacement needed, a stage dwell and conversion funnel, interactive "
                "controls by owner or segment, and a clickable HubSpot at-risk deal-triage table."
            )
            return _Candidate(
                score=score,
                theme="pipeline_slippage",
                dimension=None,
                item=_make_item(
                    rec_id="pipeline_slippage_funnel",
                    category="deal_rescue",
                    horizon="this_quarter",
                    eyebrow=f"{q_prefix}PIPE EROSION",
                    title="Pipeline Erosion & Stage Funnel",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=f"{fmt.money(erosion, currency_code=currency_code)} eroded",
                    cta_label="Triage deals",
                    suggested_primitive="funnel",
                    prompt=prompt,
                ),
            )

    # Fallback: past-due open deals signal (still strictly grounded in computed attention_signals).
    for sig in attention_signals or ():
        if not isinstance(sig, Mapping):
            continue
        if sig.get("id") in {"past_due_open", "slipped_deals"}:
            recs = sig.get("records") if isinstance(sig.get("records"), Sequence) else []
            if len(recs) >= 3:
                title_txt = str(sig.get("title") or "").strip()
                detail_txt = str(sig.get("detail") or "").strip()
                if title_txt:
                    outlook = title_txt
                    driver = detail_txt or f"{len(recs):,} open deals carry overdue or pushed close dates."
                    lever = f"Triage {len(recs):,} overdue deals and update close dates"
                    why_now = f"{title_txt} ({detail_txt})." if detail_txt else f"{title_txt}."
                    prompt = (
                        "Add an 'At-Risk & Past-Due Deal Triage' tab to my Sales Analytics showing flagged open "
                        "pipeline, realistic commit, and rescue gap, a stage dwell funnel, interactive controls "
                        "by owner or urgency, and a clickable HubSpot past-due deal-triage table."
                    )
                    return _Candidate(
                        score=64.0,
                        theme="pipeline_slippage",
                        dimension=None,
                        item=_make_item(
                            rec_id="pipeline_slippage_funnel",
                            category="deal_rescue",
                            horizon="this_quarter",
                            eyebrow=f"{q_prefix}DEAL RESCUE",
                            title="At-Risk & Past-Due Deal Triage",
                            outlook=outlook,
                            driver=driver,
                            lever=lever,
                            why_now=why_now,
                            impact_label=f"{len(recs):,} deals at risk",
                            cta_label="Triage deals",
                            suggested_primitive="funnel",
                            prompt=prompt,
                        ),
                    )
    return None


def _detect_cycle_velocity_scatter(
    views: Mapping[str, Any],
    *,
    pipeline_deals: Sequence[Mapping[str, Any]],
) -> _Candidate | None:
    trends = views.get("sales_trends")
    if isinstance(trends, Mapping) and trends.get("display_state") == "ready":
        t_metrics = trends.get("trends") if isinstance(trends.get("trends"), Mapping) else {}
        cyc = t_metrics.get("median_cycle_days") if isinstance(t_metrics.get("median_cycle_days"), Mapping) else {}
        cyc_change = _dec(cyc.get("change_pct"))
        cyc_base = _dec(cyc.get("baseline"))
        rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
        closed_rows = [r for r in rows if isinstance(r, Mapping) and not r.get("quarter_to_date")]
        subj = closed_rows[-1] if closed_rows else (rows[-1] if rows else {})
        subj_cyc = _dec(subj.get("median_cycle_days"))
        subj_n = int(subj.get("cycle_sample_count") or 0)

        if (
            cyc.get("status") == "ok"
            and cyc.get("noticeable")
            and cyc_change is not None
            and abs(cyc_change) >= Decimal("12.0")
            and subj_cyc is not None
            and subj_n >= MIN_SAMPLE
        ):
            is_slower = cyc_change > 0
            direction = "lengthened" if is_slower else "accelerated"
            base_bit = f" vs {fmt.days_text(cyc_base)} prior 4Q avg" if cyc_base is not None else " vs prior 4Q"
            outlook = (
                f"Sales cycle stretched to {fmt.days_text(subj_cyc)}"
                if is_slower
                else f"Sales cycle sped up to {fmt.days_text(subj_cyc)}"
            )
            driver = (
                f"Median sales cycle {direction} {_fmt_pct(cyc_change, signed=True)} to {fmt.days_text(subj_cyc)}"
                f"{base_bit} ({subj.get('quarter', 'last quarter')}, n={subj_n})."
            )
            lever = (
                f"Start Q+1 pipe {fmt.days_text(subj_cyc)} out, review aged deals"
                if is_slower
                else f"Lean into fast-closing deals ({fmt.days_text(subj_cyc)} median)"
            )
            why_now = (
                f"Median sales cycle {direction} {_fmt_pct(cyc_change, signed=True)} to {fmt.days_text(subj_cyc)}"
                f"{base_bit} ({subj.get('quarter', 'last quarter')}, n={subj_n})."
            )
            prompt = (
                "Add a 'Sales Cycle Velocity & Close Feasibility' tab to my Sales Analytics showing current median "
                "sales cycle, prior 4-quarter baseline, and aged open pipeline, a scatter plot of sales cycle days "
                "vs. deal amount colored by won vs. lost with median lines, interactive segment and size filters, "
                "and a clickable HubSpot aged open-deal triage table."
            )
            score = min(91.0, 59.0 + float(abs(cyc_change)) * 0.85)
            return _Candidate(
                score=score,
                theme="cycle_velocity",
                dimension=None,
                item=_make_item(
                    rec_id="cycle_velocity_scatter",
                    category="forecast_risk" if is_slower else "operating_leverage",
                    horizon="this_quarter" if is_slower else "next_quarter",
                    eyebrow="CYCLE DRAG" if is_slower else "VELOCITY GAIN",
                    title="Deal Size vs Cycle Feasibility",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=f"{_fmt_pct(cyc_change, signed=True)} cycle",
                    cta_label="Inspect velocity",
                    suggested_primitive="scatter",
                    prompt=prompt,
                ),
            )

    # Check won vs lost cycle divergence on real closed deals (honoring n >= 5 on BOTH cohorts).
    won_cycles: list[Decimal] = []
    lost_cycles: list[Decimal] = []
    for d in pipeline_deals:
        if not isinstance(d, Mapping):
            continue
        amt = _dec(d.get("amount"))
        if amt is None or amt <= 0:
            continue
        cd = _deal_cycle_days(d)
        if cd is None:
            continue
        if _is_closed_won(d):
            won_cycles.append(cd)
        elif _is_closed_lost(d):
            lost_cycles.append(cd)

    if len(won_cycles) >= MIN_SAMPLE and len(lost_cycles) >= MIN_SAMPLE:
        won_cycles.sort()
        lost_cycles.sort()
        med_won = _quantile(won_cycles, 0.5)
        med_lost = _quantile(lost_cycles, 0.5)
        diff = abs(med_lost - med_won)
        ratio = (med_lost / med_won) if med_won > 0 else Decimal(0)
        if diff >= Decimal("10") and (ratio >= Decimal("1.35") or (med_lost > 0 and med_won / med_lost >= Decimal("1.35"))):
            lost_slower = med_lost > med_won
            longer = "Lost" if lost_slower else "Won"
            shorter = "won" if lost_slower else "lost"
            hi_d, lo_d = (med_lost, med_won) if lost_slower else (med_won, med_lost)
            outlook = (
                f"Lost deals linger {fmt.days_text(med_lost)} vs {fmt.days_text(med_won)} won"
                if lost_slower
                else f"Won deals take {fmt.days_text(med_won)} (lead-time floor)"
            )
            driver = (
                f"{longer} deals take a median {fmt.days_text(hi_d)} to close vs {fmt.days_text(lo_d)} for {shorter} deals "
                f"(n={len(won_cycles)} won, n={len(lost_cycles)} lost)."
            )
            lever = (
                f"Gate open deals past {fmt.days_text(med_won)}"
                if lost_slower
                else f"Build Q+1 pipe {fmt.days_text(med_won)} ahead of close"
            )
            why_now = (
                f"{longer} deals take a median {fmt.days_text(hi_d)} to close vs {fmt.days_text(lo_d)} for {shorter} deals "
                f"(n={len(won_cycles)} won, n={len(lost_cycles)} lost) — gate aged open deals."
            )
            prompt = (
                "Add a 'Won vs Lost Cycle & Stall Triage' tab to my Sales Analytics showing won median cycle, lost "
                "median cycle, and aged open pipeline, a scatter plot of cycle days vs. deal amount for won vs. "
                "lost deals with median lines, interactive age-threshold controls, and a clickable HubSpot "
                "stalled-deal triage table."
            )
            score = min(87.0, 54.0 + float(diff) * 0.7)
            return _Candidate(
                score=score,
                theme="cycle_velocity",
                dimension=None,
                item=_make_item(
                    rec_id="cycle_velocity_scatter",
                    category="deal_rescue" if lost_slower else "strategic_shift",
                    horizon="this_quarter" if lost_slower else "structural",
                    eyebrow="STALLED DEAL DRAG" if lost_slower else "CYCLE DIVERGENCE",
                    title="Won vs Lost Cycle & Stall Triage",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=f"{fmt.days_text(diff)} spread",
                    cta_label="Triage deals" if lost_slower else "Model levers",
                    suggested_primitive="scatter",
                    prompt=prompt,
                ),
            )
    return None


def _detect_deal_size_distribution(
    views: Mapping[str, Any],
    *,
    pipeline_deals: Sequence[Mapping[str, Any]],
    currency_code: str | None,
) -> _Candidate | None:
    # 1. Check real priced closed-won deals in pipeline_deals (n >= 5).
    won_amts: list[Decimal] = []
    for d in pipeline_deals:
        if not isinstance(d, Mapping) or not _is_closed_won(d):
            continue
        amt = _dec(d.get("amount"))
        if amt is not None and amt > 0:
            won_amts.append(amt)

    if len(won_amts) >= MIN_SAMPLE:
        won_amts.sort()
        n = len(won_amts)
        avg_amt = sum(won_amts, Decimal(0)) / Decimal(n)
        med_amt = _quantile(won_amts, 0.5)
        p25 = _quantile(won_amts, 0.25)
        p75 = _quantile(won_amts, 0.75)
        skew = (avg_amt / med_amt) if med_amt > 0 else Decimal(0)
        iqr_ratio = (p75 / p25) if p25 > 0 else Decimal(0)
        if skew >= Decimal("1.35") or iqr_ratio >= Decimal("2.5"):
            score = min(86.0, 50.0 + float(max(skew - Decimal(1), iqr_ratio / Decimal(2) - Decimal(1))) * 18.0)
            outlook = f"Avg ACV runs {skew:.1f}x median ({fmt.money(med_amt, currency_code=currency_code)})"
            if skew >= Decimal("1.35"):
                driver = (
                    f"Closed-won avg deal size ({fmt.money(avg_amt, currency_code=currency_code)}) runs "
                    f"{skew:.1f}x the median ({fmt.money(med_amt, currency_code=currency_code)}, n={n}) — "
                    f"outlier deals skew the mean."
                )
                why_now = (
                    f"Closed-won avg deal size ({fmt.money(avg_amt, currency_code=currency_code)}) runs "
                    f"{skew:.1f}x the median ({fmt.money(med_amt, currency_code=currency_code)}, n={n}) — "
                    f"split whale deals from core forecast."
                )
                impact_label = f"{skew:.1f}x mean/med"
            else:
                driver = (
                    f"Closed-won deal sizes span {fmt.money(p25, currency_code=currency_code)} (P25) to "
                    f"{fmt.money(p75, currency_code=currency_code)} (P75) around a "
                    f"{fmt.money(med_amt, currency_code=currency_code)} median (n={n})."
                )
                why_now = (
                    f"Closed-won deal sizes span {fmt.money(p25, currency_code=currency_code)} (P25) to "
                    f"{fmt.money(p75, currency_code=currency_code)} (P75) around a "
                    f"{fmt.money(med_amt, currency_code=currency_code)} median (n={n})."
                )
                impact_label = f"{iqr_ratio:.1f}x P75/P25"
            lever = f"Track whales (>{fmt.money(p75, currency_code=currency_code)}) separately from core"
            prompt = (
                "Add a 'Deal-Size Skew & Whale Risk' tab to my Sales Analytics showing mean ACV, median ACV, and "
                "top-decile open pipeline, a deal-size distribution chart grouped by size band or rep, interactive "
                "controls to toggle with and without whale outliers, and a clickable HubSpot large-deal triage table."
            )
            return _Candidate(
                score=score,
                theme="deal_size_spread",
                dimension=None,
                item=_make_item(
                    rec_id="deal_size_distribution",
                    category="forecast_risk",
                    horizon="structural",
                    eyebrow="WHALE RISK",
                    title="Deal-Size Skew & Whale Risk",
                    outlook=outlook,
                    driver=driver,
                    lever=lever,
                    why_now=why_now,
                    impact_label=impact_label,
                    cta_label="Model levers",
                    suggested_primitive="distribution",
                    prompt=prompt,
                ),
            )

    # 2. Fallback to governed sales_trends average vs median deal size when pipeline_deals is sparse/unpassed.
    trends = views.get("sales_trends")
    if isinstance(trends, Mapping) and trends.get("display_state") == "ready":
        rows = trends.get("rows") if isinstance(trends.get("rows"), Sequence) else []
        closed_rows = [r for r in rows if isinstance(r, Mapping) and not r.get("quarter_to_date")]
        subj = closed_rows[-1] if closed_rows else (rows[-1] if rows else {})
        sample_n = int(subj.get("amount_sample_count") or 0)
        avg_d = _dec(subj.get("average_deal_size"))
        med_d = _dec(subj.get("median_deal_size"))
        if sample_n >= MIN_SAMPLE and avg_d is not None and med_d is not None and med_d > 0:
            skew = avg_d / med_d
            if skew >= Decimal("1.35"):
                score = min(84.0, 49.0 + float(skew - Decimal(1)) * 20.0)
                q_lbl = str(subj.get("quarter") or "Last quarter")
                outlook = f"Avg deal size runs {skew:.1f}x median"
                driver = (
                    f"{q_lbl} avg deal size ({fmt.money(avg_d, currency_code=currency_code)}) is {skew:.1f}x "
                    f"the median ({fmt.money(med_d, currency_code=currency_code)}, n={sample_n})."
                )
                lever = f"Split whales from {fmt.money(med_d, currency_code=currency_code)} core forecast"
                why_now = (
                    f"{q_lbl} avg deal size ({fmt.money(avg_d, currency_code=currency_code)}) is {skew:.1f}x the median "
                    f"({fmt.money(med_d, currency_code=currency_code)}, n={sample_n}) — track whale deals separately."
                )
                prompt = (
                    "Add a 'Deal-Size Skew & Whale Risk' tab to my Sales Analytics showing mean ACV, median ACV, and "
                    "top-decile open pipeline, a deal-size distribution chart grouped by size band or rep, interactive "
                    "controls to toggle outlier exclusion, and a clickable HubSpot top-deal triage table."
                )
                return _Candidate(
                    score=score,
                    theme="deal_size_spread",
                    dimension=None,
                    item=_make_item(
                        rec_id="deal_size_distribution",
                        category="forecast_risk",
                        horizon="structural",
                        eyebrow="WHALE RISK",
                        title="Deal-Size Skew & Whale Risk",
                        outlook=outlook,
                        driver=driver,
                        lever=lever,
                        why_now=why_now,
                        impact_label=f"{skew:.1f}x mean/med",
                        cta_label="Model levers",
                        suggested_primitive="distribution",
                        prompt=prompt,
                    ),
                )
    return None


def build_strategy_outlook(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None = None,
    attention_signals: Sequence[Mapping[str, Any]] | None = None,
    pipeline_deals: Sequence[Mapping[str, Any]] | None = None,
    owner_labels: Mapping[str, str] | None = None,
    as_of: str | date | None = None,
    goal_basis: str = "none",
    currency_code: str | None = None,
) -> dict[str, Any]:
    """Return compact server-computed forward strategy summary metrics when available."""
    if not isinstance(views, Mapping):
        return {}
    fs_mod = _load_forward_strategy()
    summary_fn = getattr(fs_mod, "build_strategy_summary", None) if fs_mod is not None else None
    if not callable(summary_fn):
        return {}
    with fmt.currency_context(currency_code):
        raw = summary_fn(
            views,
            overview=overview,
            attention_signals=attention_signals,
            pipeline_deals=pipeline_deals or (),
            owner_labels=owner_labels or {},
            as_of=as_of,
            goal_basis=goal_basis,
            currency_code=currency_code,
        )
    if isinstance(raw, Mapping) and raw:
        if not any(v is not None for k, v in raw.items() if k != "goal_basis"):
            return {}
        return dict(raw)
    return {}


def build_recommended_views(
    views: Mapping[str, Any],
    *,
    overview: Mapping[str, Any] | None = None,
    attention_signals: Sequence[Mapping[str, Any]] | None = None,
    pipeline_deals: Sequence[Mapping[str, Any]] | None = None,
    owner_labels: Mapping[str, str] | None = None,
    as_of: str | date | None = None,
    goal_basis: str = "none",
    currency_code: str | None = None,
    max_items: int = MAX_RECOMMENDATIONS,
) -> list[dict[str, str]]:
    """Return 0-3 ranked, forward-first Outlook -> Driver -> Lever decision recommendations."""
    if not isinstance(views, Mapping):
        return []
    owners = owner_labels or {}
    deals = pipeline_deals or ()
    cap = max(0, min(MAX_RECOMMENDATIONS, int(max_items)))
    if cap == 0:
        return []

    period_tag = _period_tag(overview, views)
    candidates: list[_Candidate] = []

    with fmt.currency_context(currency_code):
        # 1. Forward Strategy & Levers models (ranked first with priority=1).
        fs_mod = _load_forward_strategy()
        detect_fn = getattr(fs_mod, "detect_forward_candidates", None) if fs_mod is not None else None
        if callable(detect_fn):
            fwd_candidates = detect_fn(
                views,
                overview=overview,
                attention_signals=attention_signals,
                pipeline_deals=deals,
                owner_labels=owners,
                as_of=as_of,
                goal_basis=goal_basis,
                currency_code=currency_code,
            )
            if isinstance(fwd_candidates, Sequence):
                for fc in fwd_candidates:
                    raw_item = getattr(fc, "item", None)
                    norm_item = _normalize_item(raw_item)
                    if norm_item is None:
                        continue
                    try:
                        score_val = float(getattr(fc, "score", 0.0))
                    except (TypeError, ValueError):
                        score_val = 0.0
                    theme_val = str(getattr(fc, "theme", "") or norm_item["id"])
                    dim_val = getattr(fc, "dimension", None)
                    candidates.append(
                        _Candidate(
                            score=score_val,
                            theme=theme_val,
                            dimension=str(dim_val) if dim_val is not None else None,
                            item=norm_item,
                            priority=1,
                        )
                    )

        # 2. Upgraded Outlook -> Driver -> Lever fallback detectors (priority=0).
        mom = _detect_win_rate_momentum(views, owner_labels=owners)
        if mom is not None:
            candidates.append(mom)

        div = _detect_win_rate_divergence(
            views,
            owner_labels=owners,
            exclude_dimension=mom.dimension if mom is not None else None,
        )
        if div is not None:
            candidates.append(div)

        rep_pace = _detect_rep_pacing_dispersion(
            overview,
            goal_basis=goal_basis,
            currency_code=currency_code,
            period_tag=period_tag,
        )
        if rep_pace is not None:
            candidates.append(rep_pace)

        cov_imb = _detect_coverage_imbalance(
            views,
            goal_basis=goal_basis,
            owner_labels=owners,
            currency_code=currency_code,
            period_tag=period_tag,
        )
        if cov_imb is not None:
            candidates.append(cov_imb)

        slip = _detect_pipeline_slippage_funnel(
            views,
            attention_signals=attention_signals,
            currency_code=currency_code,
            period_tag=period_tag,
        )
        if slip is not None:
            candidates.append(slip)

        cyc = _detect_cycle_velocity_scatter(views, pipeline_deals=deals)
        if cyc is not None:
            candidates.append(cyc)

        dist = _detect_deal_size_distribution(
            views,
            pipeline_deals=deals,
            currency_code=currency_code,
        )
        if dist is not None:
            candidates.append(dist)

    # Deterministic ranking: forward Outlook/Lever candidates first, then highest score, then id ascending.
    candidates.sort(key=lambda c: (-c.priority, -round(c.score, 4), c.item["id"]))

    # Prefer distinct themes and diverse primitives across the top 1-3 slots.
    selected: list[_Candidate] = []
    seen_ids: set[str] = set()
    seen_themes: set[str] = set()
    seen_prims: set[str] = set()

    for cand in candidates:
        cid = cand.item["id"]
        prim = cand.item["suggested_primitive"]
        if cid in seen_ids or cand.theme in seen_themes:
            continue
        if prim in seen_prims:
            continue
        selected.append(cand)
        seen_ids.add(cid)
        seen_themes.add(cand.theme)
        seen_prims.add(prim)
        if len(selected) >= cap:
            break

    # Second pass: fill remaining slots if strong distinct-theme candidates remain.
    if len(selected) < cap:
        for cand in candidates:
            cid = cand.item["id"]
            if cid in seen_ids or cand.theme in seen_themes:
                continue
            selected.append(cand)
            seen_ids.add(cid)
            seen_themes.add(cand.theme)
            if len(selected) >= cap:
                break

    return [c.item for c in selected[:cap]]
