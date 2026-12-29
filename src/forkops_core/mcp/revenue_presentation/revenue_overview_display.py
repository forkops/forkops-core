"""Overview presentation: Story Block, 4-tile KPI strip, bookings pace chart, and Story drill-down.

Formats numbers already computed by ``packages.sales_analytics.overview`` and the
governed views using ``packages.sales_analytics.formatters`` (design-system/02-type.md).
Nothing in this module derives a business metric.
"""

from __future__ import annotations

import re
from decimal import Decimal
from math import ceil

from forkops_core.packages.official import import_official_engine

from .pacing_charts import label_positions
from .revenue_interactive import (
    GHOST,
    INK,
    MUTED,
    STATUS_LABELS,
    STATUS_TONES,
    _short_period,
    caption,
    column_band,
    primitive,
    scrub_band,
)

fmt = import_official_engine("sales_analytics", "formatters")
to_decimal = import_official_engine("sales_analytics", "compute").decimal
_rp_overview = import_official_engine("sales_analytics", "overview")
DEFAULT_COVERAGE_THRESHOLDS = _rp_overview.DEFAULT_COVERAGE_THRESHOLDS
DEFAULT_STATUS_THRESHOLDS = _rp_overview.DEFAULT_STATUS_THRESHOLDS
is_material_pacing = _rp_overview.is_material_pacing
status_for = _rp_overview.status_for
verdict_for = _rp_overview.verdict_for

COMPARISON = {"quarter": "last qtr", "month": "last mo", "year": "last yr"}
LEGACY_COMPARISON = {"quarter": "STLQ", "month": "STLM", "year": "STLY"}


def _nice_ticks(values):
    """Clean axis: step from 1/2/2.5/5 x 10^n with at most five intervals (minimizes empty top headroom)."""
    peak = max([1.0, *values])
    raw = peak / 5
    magnitude = 10 ** len(str(int(raw))) / 10 if raw >= 1 else 1
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    count = int(-(-peak // step))
    return step * count, [step * i for i in range(count + 1)]


def _num(value):
    return None if value is None else float(value)


def _tone(value, *, inverse=False, material=True):
    if value is None or value == 0 or not material:
        return "neutral"
    positive = value > 0
    return "positive" if positive != inverse else "adverse"


def _verdict_from_delta(value, *, inverse=False, material=True):
    if value is None or value == 0 or not material:
        return None
    positive = value > 0
    return "good" if positive != inverse else "bad"


def _status(status, pace_pct, thresholds):
    if not status:
        return None
    on_track = float(thresholds["on_track"]) * 100
    watch = float(thresholds["watch"]) * 100
    bands = f"On track: pace to goal ≥ {on_track:.0f}% · Watch: {watch:.0f}–{on_track:.0f}% · Off track: under {watch:.0f}%"
    return {
        "label": STATUS_LABELS[status],
        "tone": STATUS_TONES[status],
        "verdict": verdict_for(status),
        "title": bands,
        "tooltip": f"{pace_pct:.1f}% of pace · {bands}",
    }


def _coverage_status_badge(status, coverage_val, thresholds):
    if not status:
        return None
    on_track = float(thresholds["on_track"])
    watch = float(thresholds["watch"])
    return {
        "label": STATUS_LABELS[status],
        "tone": STATUS_TONES[status],
        "verdict": verdict_for(status),
        "tooltip": (
            f"{coverage_val:.1f}x coverage · On track ≥ {on_track:.1f}x · "
            f"Watch {watch:.1f}–{on_track:.1f}x · Off track < {watch:.1f}x"
        ),
    }


def _currency_of(result) -> str | None:
    if not isinstance(result, dict):
        return None
    sp = result.get("semantic_profile")
    return sp.get("currency_code") if isinstance(sp, dict) else None


def _overview(result):
    overview = result.get("overview")
    return overview if isinstance(overview, dict) else {}


def is_sample(result):
    return bool((_overview(result).get("goal") or {}).get("sample"))


def goal_word(result, *, title=False):
    word = "placeholder goal" if is_sample(result) else "goal"
    return word[:1].upper() + word[1:] if title else word


def sample_notice(result):
    info = _overview(result).get("sample_goals") or {}
    if not is_sample(result) or not info.get("description"):
        return None
    return {
        "label": "Placeholder goals",
        "text": "These are placeholder goals. Click 'Add goals' to add your real goals.",
    }


def period_detail(result):
    calendar = _overview(result).get("calendar")
    if not calendar:
        return None
    return f"Day {calendar['day']} of {calendar['days']} · {calendar['days_left']} days left"


def _qtd_bookings(result):
    rows = (result.get("views") or {}).get("sales_trends", {}).get("rows") or []
    return to_decimal(rows[-1].get("won_amount")) if rows and rows[-1].get("quarter_to_date") else None


def _story_headline(
    short_period,
    day_num,
    status,
    closed_won,
    has_goal,
    *,
    sample=False,
    pq=None,
    ly=None,
    attainment=None,
    elapsed=None,
    pace=None,
    pace_gap=None,
):
    best_comp = None
    for comp in (pq, ly):
        if isinstance(comp, dict) and comp.get("period") and to_decimal(comp.get("change_pct")) is not None:
            best_comp = comp
            break
    comp_chg = to_decimal(best_comp.get("change_pct")) if best_comp else None
    comp_mat = bool(best_comp.get("material")) if best_comp and best_comp.get("material") is not None else is_material_pacing(comp_chg)

    if sample:
        if best_comp is not None and comp_chg is not None:
            if comp_chg > 0:
                lead = f"{short_period} bookings are {abs(comp_chg):.1f}% ahead of {best_comp['period']} pace"
            elif comp_chg < 0:
                lead = f"{short_period} bookings are {abs(comp_chg):.1f}% below {best_comp['period']} pace"
            else:
                lead = f"{short_period} bookings match {best_comp['period']} pace"
            if attainment is not None and elapsed is not None:
                return f"{lead} — {attainment:.1f}% of placeholder plan, {elapsed:.1f}% elapsed."
            return f"{lead}, {day_num} days in."
        if attainment is not None and elapsed is not None:
            return f"{short_period} is at {attainment:.1f}% of placeholder plan, {elapsed:.1f}% through the quarter."
        if closed_won is not None and closed_won > 0:
            return f"{short_period} bookings stand at {fmt.money(closed_won)}, {day_num} days in."
        return f"No closed-won deals in {short_period} yet, {day_num} days in."

    if not has_goal:
        if best_comp is not None and comp_chg is not None and elapsed is not None:
            rel = "ahead of" if comp_chg > 0 else ("below" if comp_chg < 0 else "matching")
            if comp_chg == 0:
                return f"{short_period} bookings match {best_comp['period']} pace, {elapsed:.1f}% through the quarter."
            return f"{short_period} bookings are {abs(comp_chg):.1f}% {rel} {best_comp['period']} pace, {elapsed:.1f}% elapsed."
        if closed_won is not None and closed_won > 0:
            return f"{short_period} bookings stand at {fmt.money(closed_won)}, {day_num} days in."
        return f"No closed-won deals in {short_period} yet, {day_num} days in."

    # Confirmed goal: lead with gap/status against even pace, contrasted with real YoY/QoQ momentum.
    pace_clause = ""
    if pace_gap is not None and pace is not None:
        if status == "on_track":
            if pace_gap > 0:
                pace_clause = f"{short_period} is {fmt.money(pace_gap)} ahead of even pace ({pace:.1f}%)"
            else:
                pace_clause = f"{short_period} is right on even pace ({pace:.1f}%)"
        elif status == "watch":
            pace_clause = f"{short_period} is {fmt.money(abs(pace_gap))} off even pace ({pace:.1f}%)"
        else:
            pace_clause = f"{short_period} is {fmt.money(abs(pace_gap))} behind even pace ({pace:.1f}%)"
    else:
        if status == "on_track":
            pace_clause = f"{short_period} bookings are running ahead of plan"
        elif status == "watch":
            pace_clause = f"{short_period} bookings are slightly behind plan"
        else:
            pace_clause = f"{short_period} bookings are behind plan"

    if best_comp is not None and comp_chg is not None and comp_mat:
        if status == "on_track":
            if comp_chg > 0:
                return f"{pace_clause} and up {abs(comp_chg):.1f}% vs {best_comp['period']}."
            return f"{pace_clause}, though down {abs(comp_chg):.1f}% vs {best_comp['period']}."
        if comp_chg > 0:
            return f"{pace_clause}, though up {abs(comp_chg):.1f}% vs {best_comp['period']}."
        return f"{pace_clause} and down {abs(comp_chg):.1f}% vs {best_comp['period']}."

    return f"{pace_clause}, {day_num} days in."


def _build_story_drill(result):
    """Build exact 2-level Story drill-down (QTD Closed Won -> Reps -> Rep's Deals).

    Uses the exact same deal cohort that produced the Story figure, adding an
    explicit 'Unassigned' row whenever unassigned deals are included so Level 1
    sums to the exact Story total.
    """
    overview = _overview(result)
    goal = overview.get("goal")
    views = result.get("views") or {}
    owner_labels = result.get("owner_labels") or {}
    cov = views.get("coverage") or {}
    pacing = views.get("pacing") or {}
    reps_meta = {(r.get("rep") or "").lower(): r for r in (overview.get("reps") or []) if r.get("rep")}

    raw_deals = []
    if goal and isinstance((cov.get("lineage") or {}).get("closed_won_to_date"), dict):
        raw_deals = list(cov["lineage"]["closed_won_to_date"].get("deals") or [])
    elif isinstance(pacing.get("lineage"), list):
        cur_period = (overview.get("calendar") or {}).get("period") or result.get("period")
        cur_start = ((pacing.get("periods") or {}).get("current") or {}).get("start")
        cur_end = ((pacing.get("periods") or {}).get("current") or {}).get("end")
        for d in pacing["lineage"]:
            if cur_start and cur_end and d.get("closedate"):
                cday = str(d["closedate"])[:10]
                if cur_start <= cday <= cur_end:
                    raw_deals.append(d)
            elif d.get("period") == cur_period:
                raw_deals.append(d)

    if not raw_deals and not reps_meta:
        return None

    grouped: dict[str, list[dict]] = {}
    excluded_missing = 0
    for d in raw_deals:
        amt = to_decimal(d.get("amount"))
        if amt is None:
            excluded_missing += 1
            continue
        email = (d.get("owner_email") or "").strip().lower() or "__unassigned__"
        grouped.setdefault(email, []).append({
            "id": str(d.get("hubspot_id", "")),
            "name": d.get("name") or d.get("dealname") or str(d.get("hubspot_id", "")),
            "closed": fmt.short_date(d.get("closedate")),
            "stage": d.get("dealstage") or "Closed won",
            "amount_exact": fmt.money(amt, exact=True),
            "amount": float(amt),
            "url": d.get("url"),
        })

    # Include every rep with won deals or a goal in the period.
    all_keys = set(grouped.keys()) | set(reps_meta.keys())
    rep_rows = []
    grand_total = Decimal(0)
    grand_deals = 0
    for key in all_keys:
        deals = grouped.get(key, [])
        deals.sort(key=lambda x: (-x["amount"], x["id"]))
        rep_sum = sum((to_decimal(x["amount"]) or Decimal(0) for x in deals), Decimal(0))
        meta = reps_meta.get(key)
        if not deals and (not meta or meta.get("quota") is None):
            continue
        if key == "__unassigned__":
            name = "Unassigned"
        else:
            name = owner_labels.get(key) or (meta.get("name") if meta else None) or key
        rep_quota = to_decimal(meta.get("quota")) if meta else None
        rep_pace = to_decimal(meta.get("pace_pct")) if meta else None
        rep_verdict = meta.get("verdict") if meta else None
        grand_total += rep_sum
        grand_deals += len(deals)
        rep_rows.append({
            "id": key,
            "name": name,
            "deal_count": len(deals),
            "quota_disp": fmt.money(rep_quota) if rep_quota is not None else "—",
            "pace_disp": fmt.pct(rep_pace) if rep_pace is not None else "—",
            "verdict": rep_verdict,
            "closed_won": float(rep_sum),
            "closed_won_exact": fmt.money(rep_sum, exact=True),
            "deals": deals,
        })

    rep_rows.sort(key=lambda r: (r["id"] == "__unassigned__", -r["closed_won"], str(r["name"])))
    if not rep_rows:
        return None
    return {
        "total": float(grand_total),
        "total_exact": fmt.money(grand_total, exact=True),
        "rep_count": len(rep_rows),
        "deal_count": grand_deals,
        "excluded_missing_amount": excluded_missing,
        "reps": rep_rows,
    }


def _pacing_curve_info(result):
    curve = _overview(result).get("pacing_curve")
    return curve if isinstance(curve, dict) else None


def _assumptions_notice(result):
    overrides = result.get("assumption_overrides") if isinstance(result, dict) else None
    if not isinstance(overrides, list) or not overrides:
        return None
    count = len(overrides)
    lines = [f"{o['label']}: {o['value']} (default: {o['default']})" for o in overrides]
    return {
        "label": "1 custom assumption" if count == 1 else f"{count} custom assumptions",
        "text": "Custom fork assumptions:\n" + "\n".join(lines),
        "items": overrides,
    }


def build_hero(result):
    with fmt.currency_context(_currency_of(result)):
        return _build_hero_inner(result)


def _build_hero_inner(result):
    overview = _overview(result)
    calendar, goal = overview.get("calendar"), overview.get("goal")
    if not calendar:
        return None
    period = calendar.get("period") or result.get("period") or ""
    short_p = _short_period(period)
    # Note: keep unused citation lookup clean (full citation stays in ⓘ popovers & ··· menu).
    thresholds = overview.get("thresholds") or DEFAULT_STATUS_THRESHOLDS
    curve = _pacing_curve_info(result)
    is_custom_curve = bool(curve and not curve.get("is_linear", True))
    curve_label = str(curve.get("label") or "custom plan") if is_custom_curve else "even pace"
    assumptions = _assumptions_notice(result)

    pq = (overview.get("same_day") or {}).get("previous_quarter") or {}
    ly = (overview.get("same_day") or {}).get("same_quarter_last_year") or {}
    pq_chg = to_decimal(pq.get("change_pct"))
    pq_mat = pq.get("material") if pq.get("material") is not None else is_material_pacing(pq_chg)

    side = []
    for item in (pq, ly):
        if not item.get("period"):
            continue
        change = to_decimal(item.get("change_pct"))
        mat = item.get("material") if item.get("material") is not None else is_material_pacing(change)
        side.append({
            "label": f"vs {item['period']}, same day",
            "value": fmt.pct(change, signed=True) if change is not None else "—",
            "tone": _tone(change, material=mat),
            "material": bool(mat) if change is not None else None,
            "tooltip": (
                f"{item['period']} through day {calendar['day']}: {fmt.money(item.get('bookings'), exact=True)}"
                if item.get("bookings") is not None
                else f"{item['period']}: unavailable on day {calendar['day']}"
            ),
        })

    comparison = LEGACY_COMPARISON.get(result.get("compare", "quarter"), "STLQ")
    drill = _build_story_drill(result)
    provenance = ""
    story_role = period or f"Day {calendar['day']} of {calendar['days']}"
    story_subject = f"Day {calendar['day']} of {calendar['days']}" if period else ""

    if goal:
        sample_mode = is_sample(result)
        attainment = to_decimal(goal["attainment_pct"])
        elapsed = to_decimal(goal["elapsed_pct"])
        expected = to_decimal(goal.get("expected_pct")) if goal.get("expected_pct") is not None else elapsed
        pace = to_decimal(goal["pace_pct"])
        remaining = to_decimal(goal.get("remaining_quota"))
        closed_won = to_decimal(goal["closed_won"])
        quota = to_decimal(goal["quota"])
        goal_pace_amt = to_decimal(goal.get("goal_pace_amount"))
        pace_gap = to_decimal(goal.get("pace_gap_amount"))
        if pace_gap is None and closed_won is not None and goal_pace_amt is not None:
            pace_gap = closed_won - goal_pace_amt
        pace_gap_pts = to_decimal(goal.get("pace_gap_pts"))
        if pace_gap_pts is None and attainment is not None and expected is not None:
            pace_gap_pts = attainment - expected
        days_left = calendar["days_left"]
        needed_day = to_decimal(goal.get("needed_per_day"))
        actual_day = to_decimal(goal.get("actual_per_day"))
        if actual_day is None and closed_won is not None and calendar["day"]:
            actual_day = closed_won / calendar["day"]
        req_lift = to_decimal(goal.get("required_lift_pct"))
        run_rate = to_decimal(goal.get("run_rate_landing"))
        run_rate_pct = to_decimal(goal.get("run_rate_pct"))
        if run_rate_pct is None and run_rate is not None and quota:
            run_rate_pct = (run_rate / quota) * Decimal(100)
        implied = to_decimal(goal.get("implied_closed_won"))
        implied_pct = to_decimal(goal.get("implied_attainment_pct"))
        verdict = None if sample_mode else (goal.get("verdict") or verdict_for(goal.get("status")))
        fill_pct = round(min(100.0, max(0.0, float(attainment))), 1)
        marker_pct = round(min(100.0, max(0.0, float(expected))), 1)
        pace_tooltip = (
            f"Attainment ({fmt.pct(attainment)}) ÷ expected plan to date ({fmt.pct(expected)} on {curve_label}; {fmt.pct(elapsed)} of quarter elapsed)"
            if is_custom_curve
            else f"Attainment ({fmt.pct(attainment)}) ÷ quarter elapsed ({fmt.pct(elapsed)})"
        )

        ly_chg = to_decimal(ly.get("change_pct")) if ly.get("period") else None
        ly_mat = ly.get("material") if ly.get("material") is not None else is_material_pacing(ly_chg)
        pq_tip = (
            f"{pq['period']} through day {calendar['day']}: {fmt.money(pq.get('bookings'), exact=True)}"
            if pq.get("bookings") is not None
            else (f"{pq['period']} same-day bookings unavailable" if pq.get("period") else "")
        )
        ly_tip = (
            f"{ly['period']} through day {calendar['day']}: {fmt.money(ly.get('bookings'), exact=True)}"
            if ly.get("bookings") is not None
            else (f"{ly['period']} same-day bookings unavailable" if ly.get("period") else "")
        )

        # Executive ledger: 4 high-signal C-suite cuts (Landing, Required pace, Benchmarks, Rep breadth).
        rr_method = goal.get("run_rate_method") or "linear"
        ledger = []
        if rr_method == "curve_scaled":
            rr_label = "Plan-weighted landing"
            rr_tip_lines = [
                f"Plan-weighted landing: {fmt.money(run_rate, exact=True)} ({run_rate_pct:.1f}% of {goal_word(result)})"
                if run_rate is not None and run_rate_pct is not None
                else "Plan-weighted landing unavailable",
                f"Closed won to date ÷ expected plan fraction ({fmt.pct(expected)} on {curve_label}). Not a forecast.",
            ]
        else:
            rr_label = "Run-rate landing"
            rr_tip_lines = [
                f"Straight-line landing: {fmt.money(run_rate, exact=True)} ({run_rate_pct:.1f}% of {goal_word(result)})"
                if run_rate is not None and run_rate_pct is not None
                else "Run-rate landing unavailable",
                (
                    f"At current {fmt.money(actual_day)}/day QTD clip over {calendar['days']} days. Not a forecast."
                    if actual_day is not None
                    else "Straight-line projection, not a forecast."
                ),
            ]
        if implied is not None and implied_pct is not None:
            rr_tip_lines.append(
                f"Open pipeline at {comparison} conversion implies {fmt.money(implied, exact=True)} ({implied_pct:.1f}%)."
            )
        ledger.append({
            "label": rr_label,
            "value": fmt.money(run_rate) if run_rate is not None else "—",
            "sub": f"{run_rate_pct:.1f}% of plan" if run_rate_pct is not None else None,
            "tone": "neutral",
            "verdict": None,
            "tooltip": "\n".join(rr_tip_lines),
        })

        left_tip_lines = [
            f"{fmt.money(remaining, exact=True)} remaining over {days_left} {'day' if days_left == 1 else 'days'} left"
            if remaining is not None
            else "Remaining goal unavailable",
        ]
        if needed_day is not None:
            clip_line = f"Required pace: {fmt.money(needed_day)}/day"
            if actual_day is not None:
                clip_line += f" vs {fmt.money(actual_day)}/day QTD"
                if req_lift is not None:
                    clip_line += f" ({fmt.pct(req_lift, signed=True)})"
            left_tip_lines.append(clip_line)
        left_sub = (
            f"{fmt.money(needed_day)}/day · {days_left}d"
            if needed_day is not None and remaining is not None and remaining > 0
            else f"{days_left} {'day' if days_left == 1 else 'days'}"
        )
        ledger.append({
            "label": "Left to close",
            "value": fmt.money(remaining) if remaining is not None else "—",
            "sub": left_sub,
            "tone": "neutral",
            "verdict": None,
            "tooltip": "\n".join(left_tip_lines),
        })

        rep_sum = overview.get("rep_summary") if isinstance(overview.get("rep_summary"), dict) else {}
        with_goal_n = int(rep_sum.get("with_goal_count") or 0)
        on_track_n = int(rep_sum.get("on_track_count") or 0)
        watch_n = int(rep_sum.get("watch_count") or 0)
        at_risk_n = int(rep_sum.get("at_risk_count") or 0)
        top2_share = to_decimal(rep_sum.get("top2_share_pct"))
        show_rep_row = with_goal_n >= 2 and drill is not None

        if pq.get("period"):
            pq_sub = f"{ly['period']} {fmt.pct(ly_chg, signed=True)}" if (show_rep_row and ly_chg is not None) else None
            comb_tip = pq_tip + (f"\n{ly_tip}" if (pq_sub and ly_tip) else "")
            ledger.append({
                "label": f"vs {pq['period']}, same day",
                "value": fmt.pct(pq_chg, signed=True) if pq_chg is not None else "can’t compute",
                "sub": pq_sub,
                "tone": _tone(pq_chg, material=pq_mat),
                "verdict": _verdict_from_delta(pq_chg, material=pq_mat),
                "cant_compute": pq_chg is None,
                "tooltip": comb_tip,
            })

        if show_rep_row:
            on_track_th = float(thresholds["on_track"]) * 100
            watch_th = float(thresholds["watch"]) * 100
            rep_verdict = (
                None if sample_mode
                else ("good" if on_track_n * 2 >= with_goal_n else ("bad" if on_track_n == 0 else None))
            )
            rep_tip_lines = [
                f"{on_track_n} on pace (≥{on_track_th:.0f}%) · {watch_n} watch ({watch_th:.0f}–{on_track_th:.0f}%) · {at_risk_n} behind (<{watch_th:.0f}%)",
            ]
            if top2_share is not None:
                rep_tip_lines.append(f"Top 2 reps account for {top2_share:.1f}% of QTD closed won.")
            rep_tip_lines.append("Click to inspect individual reps and deals.")
            ledger.append({
                "label": "Reps on pace",
                "value": f"{on_track_n} of {with_goal_n}",
                "sub": f"top 2 = {top2_share:.0f}%" if top2_share is not None else f"≥{on_track_th:.0f}%",
                "tone": "neutral" if sample_mode else ("positive" if rep_verdict == "good" else "adverse" if rep_verdict == "bad" else "neutral"),
                "verdict": rep_verdict,
                "action": "drill",
                "tooltip": "\n".join(rep_tip_lines),
            })
        elif ly.get("period") and ly_chg is not None:
            ledger.append({
                "label": f"vs {ly['period']}, same day",
                "value": fmt.pct(ly_chg, signed=True),
                "sub": None,
                "tone": _tone(ly_chg, material=ly_mat),
                "verdict": _verdict_from_delta(ly_chg, material=ly_mat),
                "cant_compute": False,
                "tooltip": ly_tip,
            })

        side.append({
            "label": "Needed per remaining day",
            "value": fmt.money(needed_day) if needed_day is not None else "—",
            "tone": "neutral",
            "tooltip": f"{fmt.money(remaining, exact=True)} remaining goal over {days_left} days left",
        })
        if rr_method == "curve_scaled":
            side.append({
                "label": "Plan-weighted landing",
                "value": fmt.money(run_rate) if run_rate is not None else "—",
                "tone": "neutral",
                "tooltip": f"Closed won to date ÷ expected plan fraction ({fmt.pct(expected)} on {curve_label}). Not a forecast.",
            })
        else:
            side.append({
                "label": "Run-rate landing",
                "value": fmt.money(run_rate),
                "tone": "neutral",
                "tooltip": "Closed won to date ÷ elapsed days × period length. A straight line, not a forecast.",
            })
        if implied is not None and implied_pct is not None:
            implied_status = status_for(implied_pct / 100, thresholds)
            note = (
                f"Open pipeline at {comparison} conversion implies {fmt.money(implied)} "
                f"({implied_pct:.1f}% of {goal_word(result)})."
            )
            note_tone = "neutral" if sample_mode else STATUS_TONES.get(implied_status, "neutral")
        else:
            note = f"Implied landing is unavailable until {comparison} conversion can be computed."
            note_tone = "neutral"

        # Verdict row: explicit good / moderate / bad for confirmed goals; calm neutral pace + real momentum for placeholder goals.
        verdict_detail = None
        if pace is not None and pace_gap is not None:
            verdict_detail = (
                f"Right on {curve_label}" if pace_gap == 0 else f"{fmt.signed_money(pace_gap)} vs {curve_label}"
            )

        verdict_pill = None
        if sample_mode and pace is not None:
            verdict_pill = {
                "label": f"{pace:.1f}% of placeholder pace",
                "tone": "neutral",
                "verdict": None,
                "tooltip": (
                    f"{pace_tooltip} against unconfirmed placeholder goal "
                    f"({fmt.money(quota, exact=True)}). Add real goals to unlock status verdicts."
                    if is_custom_curve
                    else (
                        f"Attainment ({attainment:.1f}%) ÷ elapsed ({elapsed:.1f}%) against unconfirmed placeholder goal "
                        f"({fmt.money(quota, exact=True)}). Add real goals to unlock status verdicts."
                    )
                ),
            }

        momentum_badge = None
        if sample_mode:
            if pq.get("period") and pq_chg is not None:
                momentum_badge = {
                    "label": f"{fmt.pct(pq_chg, signed=True)} vs {pq['period']}",
                    "verdict": _verdict_from_delta(pq_chg, material=pq_mat),
                    "tooltip": pq_tip,
                }
            elif ly.get("period") and ly_chg is not None:
                momentum_badge = {
                    "label": f"{fmt.pct(ly_chg, signed=True)} vs {ly['period']}",
                    "verdict": _verdict_from_delta(ly_chg, material=ly_mat),
                    "tooltip": ly_tip,
                }

        # Interactive Pace Bar payload (all tooltips and geometry computed server-side).
        deal_count = int(drill["deal_count"]) if drill else None
        fill_tip_lines = [
            f"Booked: {fmt.money(closed_won, exact=True)} ({attainment:.1f}% of {fmt.money(quota, exact=True)} {goal_word(result)})",
        ]
        if deal_count is not None:
            fill_tip_lines.append(f"{deal_count:,} closed-won {'deal' if deal_count == 1 else 'deals'} · Click to inspect reps & deals")
        marker_tip = (
            f"{curve_label} · Day {calendar['day']} of {calendar['days']} ({expected:.1f}% due · {elapsed:.1f}% elapsed)\n"
            f"Expected booked by today: {fmt.money(goal_pace_amt, exact=True)}"
            if is_custom_curve
            else (
                f"Even pace · Day {calendar['day']} of {calendar['days']} ({elapsed:.1f}% elapsed)\n"
                f"Expected booked by today: {fmt.money(goal_pace_amt, exact=True)}"
            )
        )
        rem_pct_val = max(0.0, 100.0 - float(attainment))
        rem_tip_lines = [
            f"Left to close: {fmt.money(remaining, exact=True)} ({rem_pct_val:.1f}%) over {days_left} {'day' if days_left == 1 else 'days'}",
        ]
        if needed_day is not None and remaining is not None and remaining > 0:
            rem_line = f"Needed pace: {fmt.money(needed_day)}/day"
            if actual_day is not None:
                rem_line += f" (vs {fmt.money(actual_day)}/day QTD)"
            rem_tip_lines.append(rem_line)
        progress = {
            "fill_pct": fill_pct,
            "marker_pct": marker_pct,
            "verdict": None if sample_mode else (verdict or "good"),
            "marker_label": curve_label,
            "marker_value": fmt.money(goal_pace_amt),
            "start_label": fmt.money(0),
            "end_label": f"{fmt.money(quota)} {goal_word(result)}",
            "aria_label": (
                f"{attainment:.1f}% of {goal_word(result)} booked; the {curve_label} mark for today is {expected:.1f}%"
                if is_custom_curve
                else f"{attainment:.1f}% of {goal_word(result)} booked; the straight-line pace mark for today is {elapsed:.1f}%"
            ),
            "fill_tooltip": "\n".join(fill_tip_lines),
            "marker_tooltip": marker_tip,
            "remaining_tooltip": "\n".join(rem_tip_lines),
        }
        if abs(fill_pct - marker_pct) >= 0.8 and pace_gap is not None and pace_gap_pts is not None:
            is_ahead = fill_pct > marker_pct
            progress["gap"] = {
                "left_pct": round(min(fill_pct, marker_pct), 1),
                "width_pct": round(abs(fill_pct - marker_pct), 1),
                "kind": "ahead" if is_ahead else "behind",
                "tooltip": (
                    f"{'Ahead of' if is_ahead else 'Behind'} {curve_label} by {fmt.money(abs(pace_gap), exact=True)} ({fmt.pts(pace_gap_pts)})\n"
                    f"{pace:.1f}% of {curve_label if is_custom_curve else 'straight-line pace'} · Day {calendar['day']} of {calendar['days']}"
                ),
            }
        if run_rate is not None and run_rate_pct is not None and run_rate_pct > 0:
            proj_pct = round(min(100.0, max(0.0, float(run_rate_pct))), 1)
            if abs(proj_pct - fill_pct) >= 4.0 and abs(proj_pct - marker_pct) >= 4.0:
                proj_tip_lines = [
                    f"{rr_label}: {fmt.money(run_rate, exact=True)} ({run_rate_pct:.1f}% of {goal_word(result)})",
                    (
                        f"Closed won ÷ expected plan ({expected:.1f}% on {curve_label}) · Not a forecast"
                        if rr_method == "curve_scaled"
                        else (
                            f"Straight-line at {fmt.money(actual_day)}/day QTD · Not a forecast"
                            if actual_day is not None
                            else "Straight-line projection · Not a forecast"
                        )
                    ),
                ]
                if implied is not None and implied_pct is not None:
                    proj_tip_lines.append(
                        f"Open pipeline at {comparison} conversion implies {fmt.money(implied, exact=True)} ({implied_pct:.1f}%)"
                    )
                progress["projection"] = {
                    "pct": proj_pct,
                    "over_target": bool(run_rate_pct > 100),
                    "label": "",
                    "tooltip": "\n".join(proj_tip_lines),
                }

        booked_ctx = f"booked of {fmt.money(quota)} {goal_word(result)}"
        if deal_count is not None:
            booked_ctx += f" · {deal_count:,} {'win' if deal_count == 1 else 'wins'}"

        return {
            "label_role": story_role,
            "label_subject": story_subject,
            "eyebrow": "Closed won · quarter to date",
            "value": fmt.money(closed_won),
            "value_exact": fmt.money(closed_won, exact=True),
            "context": f"of {fmt.money(quota)} {goal_word(result)}",
            "primary_stat": {
                "value": fmt.pct(attainment),
                "label": "of placeholder plan" if sample_mode else "of plan",
                "elapsed_value": fmt.pct(elapsed),
                "elapsed_label": f"through {short_p}",
                "booked_value": fmt.money(closed_won),
                "booked_context": booked_ctx,
            },
            "headline": _story_headline(
                short_p, calendar["day"], goal.get("status"), closed_won, True,
                sample=sample_mode, pq=pq, ly=ly,
                attainment=attainment, elapsed=elapsed, pace=pace, pace_gap=pace_gap,
            ),
            "status": None if sample_mode else (_status(goal.get("status"), float(pace), thresholds) if pace is not None else None),
            **({"verdict_pill": verdict_pill} if verdict_pill else {}),
            **({"verdict_detail": verdict_detail} if verdict_detail else {}),
            **({"momentum_badge": momentum_badge} if momentum_badge else {}),
            "ledger": ledger,
            "progress": progress,
            "summary": (
                f"{attainment:.1f}% attained · {expected:.1f}% {curve_label} due ({elapsed:.1f}% elapsed) · {pace:.1f}% of pace"
                if is_custom_curve
                else f"{attainment:.1f}% attained · {elapsed:.1f}% of quarter elapsed · {pace:.1f}% of pace"
            ),
            "provenance": provenance,
            "side": side,
            "note": note,
            "note_tone": note_tone,
            **({"sample": sample_notice(result), "action": "goals"} if sample_notice(result) else {}),
            **({"assumptions": assumptions} if assumptions else {}),
            **({"drill": drill} if drill else {}),
            "tooltip": "\n".join([
                f"{fmt.money(closed_won, exact=True)} closed won of {fmt.money(quota, exact=True)} {goal_word(result)} ({attainment:.1f}%)",
                (
                    f"Day {calendar['day']} of {calendar['days']} ({expected:.1f}% {curve_label} due · {elapsed:.1f}% elapsed · {pace:.1f}% of {curve_label})"
                    if is_custom_curve
                    else f"Day {calendar['day']} of {calendar['days']} ({elapsed:.1f}% elapsed · {pace:.1f}% of even pace)"
                ),
                "Click to inspect reps and closed-won deals.",
            ]),
        }

    bookings = _qtd_bookings(result)
    elapsed_no_goal = (to_decimal(calendar.get("elapsed")) or Decimal(0)) * Decimal(100)
    ledger = []
    pq_tip_ng = ""
    if pq.get("period"):
        pq_tip_ng = (
            f"{pq['period']} through day {calendar['day']}: {fmt.money(pq.get('bookings'), exact=True)}"
            if pq.get("bookings") is not None
            else f"{pq['period']} same-day bookings unavailable"
        )
        ledger.append({
            "label": f"vs {pq['period']}, same day",
            "value": fmt.pct(pq_chg, signed=True) if pq_chg is not None else "can’t compute",
            "sub": None,
            "tone": _tone(pq_chg, material=pq_mat),
            "verdict": _verdict_from_delta(pq_chg, material=pq_mat),
            "cant_compute": pq_chg is None,
            "tooltip": pq_tip_ng,
        })
    ly_chg_ng = None
    ly_mat_ng = False
    ly_tip_ng = ""
    if ly.get("period"):
        ly_chg_ng = to_decimal(ly.get("change_pct"))
        ly_mat_ng = ly.get("material") if ly.get("material") is not None else is_material_pacing(ly_chg_ng)
        ly_tip_ng = (
            f"{ly['period']} through day {calendar['day']}: {fmt.money(ly.get('bookings'), exact=True)}"
            if ly.get("bookings") is not None
            else f"{ly['period']} same-day bookings unavailable"
        )
        ledger.append({
            "label": f"vs {ly['period']}, same day",
            "value": fmt.pct(ly_chg_ng, signed=True) if ly_chg_ng is not None else "can’t compute",
            "sub": None,
            "tone": _tone(ly_chg_ng, material=ly_mat_ng),
            "verdict": _verdict_from_delta(ly_chg_ng, material=ly_mat_ng),
            "cant_compute": ly_chg_ng is None,
            "tooltip": ly_tip_ng,
        })
    momentum_ng = None
    if pq.get("period") and pq_chg is not None:
        momentum_ng = {"label": f"{fmt.pct(pq_chg, signed=True)} vs {pq['period']}", "verdict": _verdict_from_delta(pq_chg, material=pq_mat), "tooltip": pq_tip_ng}
    elif ly.get("period") and ly_chg_ng is not None:
        momentum_ng = {"label": f"{fmt.pct(ly_chg_ng, signed=True)} vs {ly['period']}", "verdict": _verdict_from_delta(ly_chg_ng, material=ly_mat_ng), "tooltip": ly_tip_ng}
    deal_cnt_ng = int(drill["deal_count"]) if drill else None
    return {
        "label_role": story_role,
        "label_subject": story_subject,
        "eyebrow": "Closed won · quarter to date",
        "value": fmt.money(bookings) if bookings is not None else "Unavailable",
        "value_exact": fmt.money(bookings, exact=True) if bookings is not None else "Unavailable",
        "context": f"{period} · day {calendar['day']} of {calendar['days']}",
        "primary_stat": {
            "value": fmt.money(bookings) if bookings is not None else "Unavailable",
            "label": "booked",
            "elapsed_value": fmt.pct(elapsed_no_goal),
            "elapsed_label": f"through {short_p}",
            "booked_value": f"{deal_cnt_ng:,} {'win' if deal_cnt_ng == 1 else 'wins'}" if deal_cnt_ng is not None else "",
            "booked_context": "No goal on file — add goals to track % of plan",
        },
        "headline": _story_headline(short_p, calendar["day"], None, bookings, False, pq=pq, ly=ly, elapsed=elapsed_no_goal),
        "status": None,
        **({"momentum_badge": momentum_ng} if momentum_ng else {}),
        "ledger": ledger,
        "progress": None,
        "summary": "",
        "provenance": provenance,
        "side": side,
        "note": "Add goals to track attainment, pace to plan, and coverage.",
        "note_tone": "neutral",
        "action": "goals",
        **({"assumptions": assumptions} if assumptions else {}),
        **({"drill": drill} if drill else {}),
        "tooltip": "Selected-pipeline closed won with a close-date cutoff; no goal is on file for this period.",
    }


def kpi_cards(result, *, hide_qtd=False):
    """Four flat hairline-topped KPI tiles matching design-system/components/KpiTile:
    open pipeline, win rate, avg deal size, median cycle.
    """
    with fmt.currency_context(_currency_of(result)):
        return _kpi_cards_inner(result, hide_qtd=hide_qtd)


def _kpi_cards_inner(result, *, hide_qtd=False):
    overview = _overview(result)
    views = result.get("views") or {}
    movement = views.get("pipeline_movement") or {}
    week = (movement.get("windows") or {}).get("week") or {}
    mov_meta = (overview.get("movement") or {}).get("week") or {}
    www = views.get("where_we_win") or {}
    www_overall = www.get("overall") or {}
    www_traj = www.get("trajectory") if isinstance(www.get("trajectory"), dict) else {}
    trends = views.get("sales_trends") or {}
    trend_rows = trends.get("rows") or []
    trends_meta = trends.get("trends") or {}
    last_closed = trend_rows[-2] if len(trend_rows) >= 2 else None
    qtd_row = trend_rows[-1] if trend_rows else None
    tiles = []

    # 1. Pipeline coverage (open pipeline vs needed coverage — never a naked meaningless dollar figure)
    cov_sum = overview.get("coverage") if isinstance(overview.get("coverage"), dict) else {}
    cov_thresholds = overview.get("coverage_thresholds") or DEFAULT_COVERAGE_THRESHOLDS
    sample_mode = is_sample(result)
    period_label = (overview.get("calendar") or {}).get("period") or result.get("period") or ""
    comparison = LEGACY_COMPARISON.get(result.get("compare", "quarter"), "STLQ")
    active_metrics = (result.get("data_contract") or {}).get("metrics") or {}
    cov_click_metric = "coverage" if "coverage" in active_metrics else "pipeline_movement"

    open_amt = None
    open_count = None
    if week.get("status") == "ok":
        open_amt = to_decimal(week.get("end_open"))
        open_count = int(week.get("end_open_count") or 0)
    elif week.get("current_open") is not None:
        open_amt = to_decimal(week.get("current_open"))
        open_count = int(week.get("current_open_count") or 0)
    elif cov_sum.get("open_pipeline") is not None:
        open_amt = to_decimal(cov_sum.get("open_pipeline"))
    else:
        for kpi in result.get("executive_kpis") or []:
            m = re.fullmatch(r"(?:[A-Z]{3}\s|CA\$|A\$|NZ\$|[$€£¥])([\d,]+)", str(kpi.get("value") or ""))
            if kpi.get("id") == "open_pipeline" and m:
                open_amt = Decimal(m.group(1).replace(",", ""))
                break

    cov_val = to_decimal(cov_sum.get("coverage"))
    cov_open = to_decimal(cov_sum.get("open_pipeline")) or open_amt
    rem_quota = to_decimal(cov_sum.get("remaining_quota"))
    if rem_quota is None and isinstance(overview.get("goal"), dict):
        rem_quota = to_decimal(overview["goal"].get("remaining_quota"))
    target_mult = to_decimal(cov_sum.get("target_multiple")) or to_decimal(cov_thresholds.get("on_track")) or Decimal("3.0")
    needed_pipe = to_decimal(cov_sum.get("needed_pipeline"))
    if needed_pipe is None and rem_quota is not None and rem_quota > 0 and target_mult:
        needed_pipe = rem_quota * target_mult
    pipe_gap = to_decimal(cov_sum.get("pipeline_gap"))
    if pipe_gap is None and cov_open is not None and needed_pipe is not None:
        pipe_gap = cov_open - needed_pipe
    wr_needed_mult = to_decimal(cov_sum.get("win_rate_needed_multiple"))
    wr_needed_pipe = to_decimal(cov_sum.get("win_rate_needed_pipeline"))
    www_wr_overall = to_decimal(cov_sum.get("win_rate_pct")) or to_decimal(www_overall.get("win_rate_pct"))
    if wr_needed_mult is None and www_wr_overall is not None and www_wr_overall > 0:
        wr_needed_mult = Decimal(100) / www_wr_overall
        if rem_quota is not None and rem_quota > 0:
            wr_needed_pipe = rem_quota * wr_needed_mult

    week_delta_pill = None
    week_net = None
    week_mat = False
    if week.get("status") == "ok" and not week.get("history_starts_date"):
        week_net = to_decimal(week.get("net_change"))
        mat = mov_meta.get("material")
        if mat is None:
            mat = bool(week_net and abs(week_net) >= Decimal(25_000))
        week_mat = bool(mat)
        week_delta_pill = {
            "value": fmt.signed_money(week_net),
            "base": "wk",
            "verdict": _verdict_from_delta(week_net, material=week_mat),
            "material": week_mat,
        }

    if cov_val is not None:
        cov_status = None if sample_mode else cov_sum.get("status")
        cov_verdict = None if sample_mode else cov_sum.get("verdict")
        gauge_max = max(float(target_mult) * 1.5, float(cov_val), 4.5)
        cov_tip_lines = [
            f"Open pipeline: {fmt.money(cov_open, exact=True)}"
            + (f" ({open_count:,} {'deal' if open_count == 1 else 'deals'})" if open_count is not None else "")
            if cov_open is not None
            else "Open pipeline unavailable",
        ]
        if rem_quota is not None:
            cov_tip_lines.append(
                f"Left to close: {fmt.money(rem_quota, exact=True)} → {fmt.multiple(cov_val)} coverage"
            )
        if needed_pipe is not None:
            gap_str = f" ({fmt.signed_money(pipe_gap, exact=True)})" if pipe_gap is not None else ""
            cov_tip_lines.append(
                f"Target ({target_mult:.1f}x): {fmt.money(needed_pipe, exact=True)} needed{gap_str}"
            )
        if wr_needed_mult is not None and www_wr_overall is not None:
            wr_pipe_txt = f" ({fmt.money(wr_needed_pipe)})" if wr_needed_pipe is not None else ""
            cov_tip_lines.append(
                f"At {www_wr_overall:.1f}% trailing win rate, implied need is {wr_needed_mult:.1f}x{wr_pipe_txt}"
            )
        comp_conv = to_decimal(cov_sum.get("comparison_conversion_pct"))
        implied_att = to_decimal(cov_sum.get("implied_attainment_pct"))
        implied_won = to_decimal(cov_sum.get("implied_closed_won"))
        if implied_won is not None and implied_att is not None:
            conv_str = f" ({comp_conv:.1f}%)" if comp_conv is not None else ""
            cov_tip_lines.append(
                f"At {comparison} conversion{conv_str}: implies {fmt.money(implied_won)} ({implied_att:.1f}% of {goal_word(result)})"
            )

        open_part = f"{fmt.money(cov_open)} open" if cov_open is not None else ""
        if pipe_gap is not None and pipe_gap < 0:
            gap_part = f"{fmt.money(abs(pipe_gap))} short"
        elif pipe_gap is not None and pipe_gap > 0:
            gap_part = f"+{fmt.money(pipe_gap)} cushion"
        else:
            gap_part = f"{open_count:,} deals" if open_count is not None else ""
        meta_str = " · ".join(p for p in (open_part, gap_part) if p)

        open_tile = {
            "id": "open_pipeline",
            "label": "Pipeline Coverage",
            "label_role": "Pipeline coverage",
            "label_subject": period_label or None,
            "value": fmt.multiple(cov_val),
            "value_suffix": f"of {target_mult:.1f}x",
            "value_none": False,
            "bar": {
                "fill_pct": round(min(100.0, max(0.0, float(cov_val) / gauge_max * 100.0)), 1),
                "target_pct": round(min(100.0, max(0.0, float(target_mult) / gauge_max * 100.0)), 1),
                "verdict": cov_verdict,
            },
            "context": "\n".join(cov_tip_lines),
            "tone": "neutral" if sample_mode else STATUS_TONES.get(cov_status, "neutral"),
            "metric": cov_click_metric,
        }
        if cov_status:
            open_tile["status"] = _coverage_status_badge(cov_status, float(cov_val), cov_thresholds)
        if week_delta_pill and not cov_status:
            open_tile["delta_pill"] = week_delta_pill
        if meta_str:
            open_tile["meta_text"] = meta_str
    elif rem_quota is not None and rem_quota <= 0 and isinstance(overview.get("goal"), dict):
        open_tile = {
            "id": "open_pipeline",
            "label": "Pipeline Coverage",
            "label_role": "Pipeline coverage",
            "label_subject": period_label or None,
            "value": "Goal met",
            "value_suffix": f"{fmt.money(cov_open)} open" if cov_open is not None else None,
            "value_none": False,
            "context": f"Remaining goal is $0; {fmt.money(cov_open, exact=True)} remains open for upside." if cov_open is not None else "Remaining goal is $0.",
            "meta_text": f"{open_count:,} open deals" if open_count is not None else "Upside pipeline",
            "tone": "positive" if not sample_mode else "neutral",
            "metric": cov_click_metric,
        }
        if week_delta_pill:
            open_tile["delta_pill"] = week_delta_pill
    else:
        # No goals on file: anchor open pipeline to prior closed quarter so it still has scale context.
        prior_won = to_decimal(last_closed.get("won_amount")) if last_closed else None
        prior_mult = (
            open_amt / prior_won
            if open_amt is not None and prior_won is not None and prior_won > 0
            else None
        )
        open_tile = {
            "id": "open_pipeline",
            "label": "Open Pipeline",
            "label_role": "Open pipeline",
            "label_subject": period_label or None,
            "value": fmt.money(open_amt) if open_amt is not None else "—",
            **({"value_suffix": f"{prior_mult:.1f}x {last_closed['quarter']}"} if prior_mult is not None else {}),
            "value_none": open_amt is None,
            "context": (
                f"{fmt.money(open_amt, exact=True)} open ({open_count:,} deals)"
                + (f"\n{prior_mult:.1f}x {last_closed['quarter']} bookings ({fmt.money(prior_won, exact=True)})" if prior_mult is not None else "")
                + "\nAdd goals to measure pipeline coverage against remaining plan."
                if open_amt is not None and open_count is not None
                else "Selected pipeline · Add goals to measure coverage vs plan."
            ),
            "tone": "neutral",
            "metric": "pipeline_movement",
        }
        if open_count is not None:
            open_tile["meta_text"] = f"{open_count:,} {'deal' if open_count == 1 else 'deals'}"
        if week_delta_pill:
            open_tile["delta_pill"] = week_delta_pill
            open_tile["tone"] = _tone(week_net, material=week_mat)
            if week_net is not None and not week_mat and week_net != 0:
                open_tile["not_material"] = True
        elif week.get("history_syncing"):
            open_tile["cant_compute"] = "this week: syncing history"
        elif week:
            open_tile["cant_compute"] = "this week: can’t compute"
    tiles.append(open_tile)

    # 2. Win rate (trailing 4Q + momentum delta + sweet-spot context in tooltip)
    wr_val = to_decimal(www_overall.get("win_rate_pct"))
    low_wr_val = to_decimal(www_overall.get("low_sample_win_rate_pct")) if wr_val is None else None
    won_c = int(www_overall.get("won_count") or 0)
    closed_c = int(www_overall.get("closed_count") or 0)
    win_qtrs = int((www.get("window") or {}).get("quarters") or 4)
    eff_wr = wr_val if wr_val is not None else low_wr_val
    wr_ctx_lines = [
        f"{won_c:,} won / {closed_c:,} closed deals (trailing {win_qtrs}Q)"
        if closed_c > 0
        else "No closed deals in window",
    ]
    www_qual = [
        r for r in (www.get("rows") or [])
        if r.get("value") != "(missing)" and r.get("win_rate_pct") is not None
    ]
    if www_qual:
        top_seg = max(www_qual, key=lambda r: (float(r["win_rate_pct"]), int(r.get("closed_count") or 0)))
        wr_ctx_lines.append(f"Strongest segment: {top_seg['value']} ({float(top_seg['win_rate_pct']):.1f}%, n={top_seg.get('closed_count', 0)})")
    wr_tile = {
        "id": "win_rate",
        "label": "Win Rate",
        "label_role": "Win rate",
        "label_subject": f"Trailing {win_qtrs}Q",
        "value": fmt.pct(eff_wr) if eff_wr is not None else "—",
        "value_none": eff_wr is None,
        "context": "\n".join(wr_ctx_lines),
        "tone": "neutral",
        "metric": "where_we_win",
    }
    if wr_val is not None:
        wr_delta = to_decimal(www_traj.get("win_rate_delta_pts"))
        short_base = str(www_traj.get("short_base") or "prior 2q")
        if wr_delta is not None:
            wr_mat = bool(www_traj.get("win_rate_delta_material"))
            wr_tile["delta_pill"] = {
                "value": fmt.pts(wr_delta),
                "base": short_base,
                "verdict": _verdict_from_delta(wr_delta, material=wr_mat),
                "material": wr_mat,
            }
            wr_tile["tone"] = _tone(wr_delta, material=wr_mat)
            wr_tile["meta_text"] = f"{won_c:,}/{closed_c:,} closed"
        else:
            wr_tile["meta_text"] = f"{won_c:,} of {closed_c:,} closed"
            if www_traj:
                wr_tile["cant_compute"] = f"vs {short_base}: can’t compute"
    elif low_wr_val is not None:
        wr_tile["meta_text"] = f"Low sample (n={closed_c})"
    else:
        wr_tile["cant_compute"] = f"need 5+ closed ({closed_c} now)" if closed_c >= 2 else (f"need 2+ closed ({closed_c} now)" if closed_c > 0 else "no closed deals")
    tiles.append(wr_tile)

    # 3. Avg deal size (paired with median to surface enterprise skew)
    size_row = (
        last_closed if last_closed and last_closed.get("average_deal_size") is not None
        else qtd_row if qtd_row and qtd_row.get("average_deal_size") is not None
        else None
    )
    if size_row is not None:
        is_closed_q = size_row is last_closed
        q_sub = f"{size_row['quarter']} QTD" if size_row.get("quarter_to_date") else size_row["quarter"]
        size_trend = trends_meta.get("average_deal_size") or {}
        chg = to_decimal(size_trend.get("change_pct")) if is_closed_q else None
        mat = bool(size_trend.get("noticeable")) if chg is not None else False
        n_amt = int(size_row.get("amount_sample_count") or 0)
        med_size = to_decimal(size_row.get("median_deal_size"))
        low_size_chg = (
            to_decimal(size_trend.get("low_sample_change_pct"))
            if (chg is None and is_closed_q and size_trend.get("low_sample"))
            else None
        )
        size_ctx_lines = [f"{size_row['quarter']} · avg {fmt.money(size_row['average_deal_size'], exact=True)} (n={n_amt:,})"]
        if med_size is not None:
            size_ctx_lines.append(f"Median deal size: {fmt.money(med_size, exact=True)}")
        if size_trend.get("baseline") is not None and is_closed_q:
            size_ctx_lines.append(f"Prior 4Q average: {fmt.money(size_trend['baseline'], exact=True)}")
        size_tile = {
            "id": "avg_deal_size",
            "label": "Avg Deal Size",
            "label_role": "Avg deal size",
            "label_subject": q_sub,
            "value": fmt.money(size_row["average_deal_size"]),
            **({"value_suffix": f"med {fmt.money(med_size)}"} if med_size is not None else {}),
            "value_none": False,
            "context": "\n".join(size_ctx_lines),
            "tone": _tone(chg, material=mat),
            "metric": "where_we_win",
        }
        if chg is not None:
            size_tile["delta_pill"] = {
                "value": fmt.pct(chg, signed=True),
                "base": "prior 4Q",
                "verdict": _verdict_from_delta(chg, material=mat),
                "material": mat,
            }
        elif low_size_chg is not None:
            lq = int(size_trend.get("low_sample_quarters") or 1)
            size_tile["delta_pill"] = {
                "value": fmt.pct(low_size_chg, signed=True),
                "base": f"prior {lq} {'qtr' if lq == 1 else 'qtrs'}",
                "verdict": None,
                "material": False,
            }
            size_tile["meta_text"] = f"Low sample (n={n_amt})"
        elif 2 <= n_amt < 5:
            size_tile["meta_text"] = f"Low sample (n={n_amt})"
        else:
            size_tile["cant_compute"] = "vs prior 4Q: can’t compute"
        tiles.append(size_tile)
    else:
        tiles.append({
            "id": "avg_deal_size",
            "label": "Avg Deal Size",
            "label_role": "Avg deal size",
            "value": "—",
            "value_none": True,
            "context": "No won deal amounts in window",
            "cant_compute": "can’t compute",
            "tone": "neutral",
            "metric": "where_we_win",
        })

    # 4. Median cycle
    cycle_row = (
        last_closed if last_closed and last_closed.get("median_cycle_days") is not None
        else qtd_row if qtd_row and qtd_row.get("median_cycle_days") is not None
        else None
    )
    if cycle_row is not None:
        is_closed_q = cycle_row is last_closed
        q_sub = f"{cycle_row['quarter']} QTD" if cycle_row.get("quarter_to_date") else cycle_row["quarter"]
        cyc_trend = trends_meta.get("median_cycle_days") or {}
        chg = to_decimal(cyc_trend.get("change_pct")) if is_closed_q else None
        mat = bool(cyc_trend.get("noticeable")) if chg is not None else False
        n_cyc = int(cycle_row.get("cycle_sample_count") or 0)
        low_cyc_chg = (
            to_decimal(cyc_trend.get("low_sample_change_pct"))
            if (chg is None and is_closed_q and cyc_trend.get("low_sample"))
            else None
        )
        cyc_ctx_lines = [f"{cycle_row['quarter']} · {fmt.days_text(cycle_row['median_cycle_days'])} (n={n_cyc:,})"]
        if cyc_trend.get("baseline") is not None and is_closed_q:
            cyc_ctx_lines.append(f"Prior 4Q average: {fmt.days_text(cyc_trend['baseline'])}")
        # Shorter sales cycle is good, longer is bad (inverse=True).
        cycle_tile = {
            "id": "median_cycle",
            "label": "Median Cycle",
            "label_role": "Median cycle",
            "label_subject": q_sub,
            "value": fmt.days_text(cycle_row["median_cycle_days"]),
            "value_none": False,
            "context": "\n".join(cyc_ctx_lines),
            "tone": _tone(chg, inverse=True, material=mat),
            "metric": "where_we_win",
        }
        if chg is not None:
            cycle_tile["delta_pill"] = {
                "value": fmt.pct(chg, signed=True),
                "base": "prior 4Q",
                "verdict": _verdict_from_delta(chg, inverse=True, material=mat),
                "material": mat,
            }
            if n_cyc > 0:
                cycle_tile["meta_text"] = f"n={n_cyc:,} wins"
        elif low_cyc_chg is not None:
            lq = int(cyc_trend.get("low_sample_quarters") or 1)
            cycle_tile["delta_pill"] = {
                "value": fmt.pct(low_cyc_chg, signed=True),
                "base": f"prior {lq} {'qtr' if lq == 1 else 'qtrs'}",
                "verdict": None,
                "material": False,
            }
            cycle_tile["meta_text"] = f"Low sample (n={n_cyc})"
        elif 2 <= n_cyc < 5:
            cycle_tile["meta_text"] = f"Low sample (n={n_cyc})"
        else:
            cycle_tile["cant_compute"] = "vs prior 4Q: can’t compute"
        tiles.append(cycle_tile)
    else:
        tiles.append({
            "id": "median_cycle",
            "label": "Median Cycle",
            "label_role": "Median cycle",
            "value": "—",
            "value_none": True,
            "context": "No sales cycle history in window",
            "cant_compute": "can’t compute",
            "tone": "neutral",
            "metric": "where_we_win",
        })

    if not hide_qtd:
        # Fallback if called without a Story Block: keep legacy KPIs compact if present.
        return tiles
    return tiles


def merged_pacing_chart(data, result, tips_by_day):
    """Design-system Bookings Pace chart matching reference/overview-after.html.

    ViewBox 660x280, warm stone canvas, 2px --ink QTD polyline + solid end dot +
    vertical callout hairline, 1.5px --ghost solid PQ, 1.5px --ghost dashed LY,
    1px --ink dotted goal pace line, interactive legend keys, and contiguous scrub bands.
    """
    with fmt.currency_context(_currency_of(result)):
        return _merged_pacing_chart_inner(data, result, tips_by_day)


def _merged_pacing_chart_inner(data, result, tips_by_day):
    current = (data.get("periods") or {}).get("current") or {}
    aligned = (data.get("alignments") or {}).get("elapsed_days") or {}
    series = aligned.get("series") or {}
    if not current.get("start") or not current.get("days") or not series.get("current"):
        return None
    days = int(current["days"])
    today = series["current"][-1]["x"]
    goal = _overview(result).get("goal") if result else None
    quota = _num(goal["quota"]) if goal else None

    values = [_num(p["bookings"]) for points in series.values() for p in points]
    if quota is not None:
        values.append(quota)
    curve = _pacing_curve_info(result) if result else None
    daily_fracs = (curve or {}).get("daily_fractions")
    is_custom_curve = bool(
        curve
        and not curve.get("is_linear", True)
        and isinstance(daily_fracs, list)
        and len(daily_fracs) == days
    )
    goal_series_label = (
        str(curve.get("label") or f"{goal_word(result)} pace")
        if is_custom_curve
        else f"{goal_word(result)} pace"
    )

    hi, ticks = _nice_ticks(values)
    end_label_texts = {}
    if quota is not None:
        end_label_texts["goal"] = goal_series_label if is_custom_curve else ("placeholder" if is_sample(result) else "goal pace")
    for key in ("same_quarter_last_year", "previous_quarter"):
        if series.get(key):
            end_label_texts[key] = ((data.get("periods") or {}).get(key) or {}).get("period") or key
    max_end_chars = max((len(lbl) for lbl in end_label_texts.values()), default=0)
    right_margin = max(84, ceil(max_end_chars * 7.0) + 16)
    max_y_chars = max((len(fmt.axis_money(v)) for v in ticks), default=4)
    left = max(48, ceil(max_y_chars * 7.2) + 14)
    width, height, top, bottom = 660, 280, 14, 250
    right = max(left + 260, width - right_margin)

    def x(day_val):
        if days <= 1:
            return float(left)
        return round(left + (day_val - 1) / (days - 1) * (right - left), 1)

    def y(value):
        return round(bottom - value / hi * (bottom - top), 1)

    shapes = []
    for value in ticks:
        if value == 0:
            shapes.append(primitive("line", x1=left, x2=right, y1=y(0), y2=y(0), **{"class": "base"}))
        else:
            shapes.append(primitive("line", x1=left, x2=right, y1=y(value), y2=y(value), **{"class": "grid"}))
        shapes.append(caption(fmt.axis_money(value), left - 10, round(y(value) + 4, 1), anchor="end"))

    # X-axis ticks: day 1, 30, 60, final day
    shapes.append(caption("day 1", x(1), 272, anchor="start"))
    for mark_day in (30, 60):
        if mark_day < days - 10:
            shapes.append(caption(str(mark_day), x(mark_day), 272, anchor="middle"))
    shapes.append(caption(str(days), x(days), 272, anchor="end"))

    ends = {}
    end_labels = {}

    if quota is not None:
        if is_custom_curve:
            if curve.get("show_linear_reference", True):
                y0_lin = y(quota / days) if days > 0 else y(0)
                shapes.append(
                    primitive("line", x1=x(1), y1=y0_lin, x2=x(days), y2=y(quota), series="linear_ref", **{"class": "ref"})
                )
            plan_poly = " ".join(
                f"{x(d)},{y(quota * float(daily_fracs[d - 1]))}" for d in range(1, days + 1)
            )
            shapes.append(
                primitive("polyline", points=plan_poly, fill="none", series="goal", **{"class": "goal"})
            )
        else:
            y0 = y(quota / days) if days > 0 else y(0)
            shapes.append(primitive("line", x1=x(1), y1=y0, x2=x(days), y2=y(quota), series="goal", **{"class": "goal"}))
        ends["goal"] = y(quota)
        end_labels["goal"] = (end_label_texts["goal"], True)

    for key, cls in (("same_quarter_last_year", "s s-compare2"), ("previous_quarter", "s s-compare")):
        pts = series.get(key) or []
        if not pts:
            continue
        poly = " ".join(f"{x(p['x'])},{y(_num(p['bookings']))}" for p in pts)
        shapes.append(primitive("polyline", points=poly, series=key, **{"class": cls}))
        last = pts[-1]
        ends[key] = y(_num(last["bookings"]))
        end_labels[key] = (end_label_texts[key], False)

    cur_pts = series["current"]
    cur_poly = " ".join(f"{x(p['x'])},{y(_num(p['bookings']))}" for p in cur_pts)
    shapes.append(primitive("polyline", points=cur_poly, series="current", **{"class": "s"}))

    for key, label_y in label_positions(ends, top + 4, bottom - 4, 16).items():
        text_lbl, is_ink = end_labels[key]
        attrs = {"x": round(right + 8, 1), "y": round(label_y + 4, 1)}
        if is_ink:
            attrs["class"] = "t-ink"
        shapes.append(primitive("text", text=text_lbl, series=key, **attrs))

    # Same-day comparison dot on prior quarter
    rows_by_day = {row["day"]: row for row in aligned.get("rows") or []}
    today_row = rows_by_day.get(today)
    if today_row and (today_row.get("aligned") or {}).get("previous_quarter"):
        pq_val = _num(today_row["aligned"]["previous_quarter"]["bookings"])
        shapes.append(primitive("circle", cx=x(today), cy=y(pq_val), r=3, fill="var(--ghost)", series="previous_quarter"))

    # Current endpoint callout hairline + dot
    cur_x = x(today)
    cur_val = _num(cur_pts[-1]["bookings"])
    cur_y = y(cur_val)
    annot_top = max(top + 8, round(cur_y - 40, 1))
    annot_bot = max(annot_top + 6, round(cur_y - 8, 1))
    shapes.append(primitive("line", x1=cur_x, x2=cur_x, y1=annot_bot, y2=annot_top, series="current", **{"class": "annot"}))
    label_anchor = "end" if cur_x > left + 130 else "start"
    label_x = round(cur_x - 6, 1) if label_anchor == "end" else round(cur_x + 6, 1)
    shapes.append(primitive(
        "text",
        text=f"day {today} · {fmt.money(Decimal(str(cur_val)))}",
        x=label_x,
        y=round(annot_top + 8, 1),
        series="current",
        **{"class": "t-ink", "text-anchor": label_anchor},
    ))
    shapes.append(primitive("circle", cx=cur_x, cy=cur_y, r=4.5, series="current", **{"class": "dot"}))

    # Contiguous scrub hit bands bound to aligned-day rows (exact shared midpoints)
    spacing = (right - left) / max(1, days - 1)
    for day_idx in range(1, days + 1):
        row = rows_by_day.get(day_idx)
        if not row or day_idx not in tips_by_day:
            continue
        tip_text = tips_by_day[day_idx]
        if is_custom_curve and quota is not None:
            frac = float(daily_fracs[day_idx - 1])
            plan_val = Decimal(str(quota)) * Decimal(str(frac))
            tip_text = f"{tip_text}\n{goal_series_label}: {fmt.money(plan_val)} ({frac * 100:.1f}%)"
        points = []
        for k, col in (("current", INK), ("previous_quarter", MUTED), ("same_quarter_last_year", GHOST)):
            if row["aligned"].get(k):
                points.append((y(_num(row["aligned"][k]["bookings"])), col, k))
        x_raw = left + (day_idx - 1) * spacing
        edge_left = round(max(left, x_raw - spacing / 2), 1)
        edge_right = round(min(right, x_raw + spacing / 2), 1)
        shapes.append(scrub_band(f"elapsed_days-{day_idx}", tip_text, x(day_idx), edge_left, edge_right, top, bottom, points))

    legend_items = [{"series": "current", "label": current.get("period") or "Current", "kind": "current"}]
    for key, kind in (("previous_quarter", "compare"), ("same_quarter_last_year", "compare2")):
        if series.get(key):
            p_label = ((data.get("periods") or {}).get(key) or {}).get("period") or key
            legend_items.append({"series": key, "label": p_label, "kind": kind})
    if quota is not None:
        legend_items.append({"series": "goal", "label": goal_series_label, "kind": "goal"})

    return {
        "width": width,
        "height": height,
        "svg_class": "fo-chart",
        "legend_items": legend_items,
        "shapes": shapes,
        "note": "",
    }


def pacing_goal_stats(result):
    """Goal summary stats (kept for API/test callers)."""
    with fmt.currency_context(_currency_of(result)):
        return _pacing_goal_stats_inner(result)


def _pacing_goal_stats_inner(result):
    overview = _overview(result)
    goal = overview.get("goal")
    if not goal:
        return None
    comparison = LEGACY_COMPARISON.get(result.get("compare", "quarter"), "STLQ")
    implied_pct = to_decimal(goal.get("implied_attainment_pct"))
    thresholds = overview.get("thresholds") or DEFAULT_STATUS_THRESHOLDS
    status = status_for(implied_pct / 100, thresholds) if implied_pct is not None else None
    implied = to_decimal(goal.get("implied_closed_won"))
    curve = _pacing_curve_info(result)
    is_custom_curve = bool(curve and not curve.get("is_linear", True))
    expected_pct = to_decimal(goal.get("expected_pct")) if goal.get("expected_pct") is not None else to_decimal(goal["elapsed_pct"])
    rr_method = goal.get("run_rate_method") or "linear"
    pace_ctx = (
        f"{fmt.money(goal['quota'], exact=True)} goal × {expected_pct:.1f}% ({curve['label']})"
        if is_custom_curve
        else f"{fmt.money(goal['quota'], exact=True)} goal × {to_decimal(goal['elapsed_pct']):.1f}% elapsed"
    )
    rr_stat = (
        {
            "label": "Plan-weighted",
            "value": fmt.money(goal.get("run_rate_landing")) if goal.get("run_rate_landing") is not None else "—",
            "context": f"Closed won ÷ {expected_pct:.1f}% expected plan",
            "tooltip": f"Landing scaled by the active pacing curve ({curve['label'] if is_custom_curve else 'linear'}). Not a forecast.",
        }
        if rr_method == "curve_scaled"
        else {
            "label": "Run rate",
            "value": fmt.money(goal.get("run_rate_landing")),
            "context": "Closed won ÷ elapsed days × period length",
            "tooltip": "Straight-line landing at the current daily rate. Not a forecast.",
        }
    )
    return [
        {
            "label": f"{goal_word(result, title=True)} pace today",
            "value": fmt.money(goal["goal_pace_amount"]),
            "context": pace_ctx,
            "tooltip": f"Where closed won should be today to finish on goal\n{fmt.money(goal['goal_pace_amount'], exact=True)}",
        },
        rr_stat,
        {
            "label": "Implied",
            "value": fmt.money(implied) if implied is not None else "—",
            "context": f"Open pipeline at {comparison} conversion" + (f" · {implied_pct:.1f}% of goal" if implied_pct is not None else ""),
            "tooltip": (
                f"Implied landing {fmt.money(implied, exact=True)} ({implied_pct:.1f}% of goal, {STATUS_LABELS[status]})"
                if implied is not None and status
                else f"{comparison} conversion unavailable"
            ),
        },
    ]


def quarterly_section(result):
    """Kept for callers/tests; uses design-system monochrome bars + hatched QTD."""
    with fmt.currency_context(_currency_of(result)):
        return _quarterly_section_inner(result)


def _quarterly_section_inner(result):
    overview = _overview(result)
    quarters = overview.get("quarters") or []
    if len(quarters) < 2:
        return None
    values = []
    for q in quarters:
        won = _num(q.get("won_amount")) or 0
        values += [won, _num(q.get("goal")) or 0]
        if q.get("implied_closed_won") is not None:
            values.append(_num(q["implied_closed_won"]))
    hi, ticks = _nice_ticks(values)
    width, height, left, right, top, bottom = 660, 230, 48, 650, 24, 194

    def y(value):
        return round(bottom - value / hi * (bottom - top), 1)

    shapes = []
    for value in ticks:
        shapes.append(caption(fmt.axis_money(value), left - 10, round(y(value) + 4, 1), anchor="end"))
        shapes.append(primitive("line", x1=left, x2=right, y1=y(value), y2=y(value), **{"class": "base" if value == 0 else "grid"}))
    column = (right - left) / len(quarters)
    for i, q in enumerate(quarters):
        cx = left + column * i + column / 2
        bar = min(36.0, column * 0.46)
        won = _num(q.get("won_amount"))
        top_y = y(won or 0)
        tips = [f"{q['quarter']}{' QTD' if q['quarter_to_date'] else ''} · closed won {fmt.money(q.get('won_amount'), exact=True)}"]
        if won:
            cls = "bar-partial" if q["quarter_to_date"] else ("bar-ink" if i == len(quarters) - 2 else "bar")
            shapes.append(primitive("rect", x=round(cx - bar / 2, 1), y=y(won), width=round(bar, 1),
                                    height=round(bottom - y(won), 1), rx=2, **{"class": cls}))
        goal_value = _num(q.get("goal"))
        if goal_value is not None:
            gy = y(goal_value)
            shapes.append(primitive("line", x1=round(cx - bar / 2 - 6, 1), x2=round(cx + bar / 2 + 6, 1),
                                    y1=gy, y2=gy, stroke=INK, **{"stroke-width": 1.5}))
            tips.append(f"{goal_word(result, title=True)} {fmt.money(q['goal'], exact=True)}")
        shapes.append(caption(q["quarter"], round(cx, 1), bottom + 20, anchor="middle"))
        shapes.append(column_band(None, "\n".join(tips), round(left + column * i, 1), round(column, 1), top, bottom - top, cx, top_y))
    return {
        "id": "quarterly_bookings",
        "placement": "after",
        "title": "Bookings by quarter",
        "subtitle": ("Placeholder goals, not real. " if is_sample(result) else "") + "Closed won by fiscal quarter.",
        "chart": {"width": width, "height": height, "svg_class": "fo-chart", "hatch": True, "shapes": shapes},
        "footer": None,
    }


def rep_section(result):
    with fmt.currency_context(_currency_of(result)):
        return _rep_section_inner(result)


def _rep_section_inner(result):
    overview = _overview(result)
    goal, reps, calendar = overview.get("goal"), overview.get("reps") or [], overview.get("calendar")
    if not goal or not reps:
        return None
    thresholds = overview.get("thresholds") or DEFAULT_STATUS_THRESHOLDS
    curve = _pacing_curve_info(result)
    is_custom_curve = bool(curve and not curve.get("is_linear", True))
    expected_marker = round(float(goal.get("expected_pct") if goal.get("expected_pct") is not None else goal["elapsed_pct"]), 1)
    cov_team = next((r for r in (result["views"].get("coverage") or {}).get("rows", []) if r.get("rep") == "team"), {})
    owner_labels = result.get("owner_labels") or {}

    def row(name, rep, is_team=False):
        attainment, pace = to_decimal(rep.get("attainment_pct")), to_decimal(rep.get("pace_pct"))
        has_goal = rep.get("quota") is not None and attainment is not None
        status = rep.get("status")
        return {
            "name": name,
            "is_team": is_team,
            "cells": [
                fmt.money(rep.get("closed_won"), exact=True) if rep.get("closed_won") is not None else "—",
                fmt.money(rep.get("quota"), exact=True) if rep.get("quota") is not None else "—",
                fmt.pct(attainment) if has_goal else "—",
                fmt.pct(pace) if pace is not None else "—",
                fmt.multiple(rep.get("coverage")) if rep.get("coverage") is not None else "—",
            ],
            "pace_tone": ("positive" if status == "on_track" else "adverse" if status == "at_risk" else "neutral") if pace is not None else "neutral",
            "bar": {"fill_pct": round(min(100.0, float(attainment)), 1), "marker_pct": expected_marker} if has_goal else None,
            "status": (
                _status(status, float(pace), thresholds)
                if status
                else {"label": "No goal", "tone": "neutral", "verdict": None, "tooltip": rep.get("reason") or "No goal for this rep"}
            ),
        }

    rows = [row("Team", {**goal, "coverage": cov_team.get("coverage"), "quota": goal["quota"]}, True)]
    for rep in reps:
        if rep.get("quota") is None and not rep.get("closed_won"):
            continue
        rows.append(row(owner_labels.get(rep["rep"], rep["name"]), rep))
    on_track = float(thresholds["on_track"]) * 100
    watch = float(thresholds["watch"]) * 100
    curve_note = f" ({curve['label']})" if is_custom_curve else ""
    return {
        "id": "rep_detail",
        "placement": "after",
        "title": "Rep detail",
        "subtitle": (
            ("Placeholder goals, not real. " if is_sample(result) else "")
            + f"Sorted by pace{curve_note} · day {calendar['day']} of {calendar['days']}. "
            + f"On track ≥ {on_track:.0f}% · Watch {watch:.0f}–{on_track:.0f}% · Off track < {watch:.0f}%."
        ),
        "columns": ["Rep", "QTD won", goal_word(result, title=True), "% attained", "Pace", "Coverage", "Status"],
        "rows": rows,
    }


def overview_payload(result):
    with fmt.currency_context(_currency_of(result)):
        hero = build_hero(result)
        return {
            "hero": hero,
            "sections": [],
            "kpis": kpi_cards(result, hide_qtd=hero is not None),
            "sample": sample_notice(result),
            "period_detail": period_detail(result),
            "short_period": _short_period(result.get("period")),
        }
