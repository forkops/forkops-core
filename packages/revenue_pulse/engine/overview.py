"""Revenue Pulse overview: goal pacing, end-of-quarter projections, status and materiality.

Pure functions over views that are already computed (historical pacing, coverage,
sales trends, and pipeline movement). Attainment and pace reuse quota_pacing@v1's
formula; nothing here reads sources, and missing inputs stay ``None`` instead of
becoming zero.
"""

from datetime import date
from decimal import Decimal

from .pacing import metrics

HUNDRED = Decimal(100)
STATUS_ORDER = ("on_track", "watch", "at_risk")
DEFAULT_STATUS_THRESHOLDS = {"on_track": Decimal("1.0"), "watch": Decimal("0.90")}
DEFAULT_COVERAGE_THRESHOLDS = {"on_track": Decimal("3.0"), "watch": Decimal("2.0")}
DEFAULT_MATERIALITY = {
    "pacing_change_pct": Decimal("5.0"),
    "movement_min_dollars": Decimal("25000"),
    "movement_open_pct": Decimal("0.05"),
    "coverage_delta": Decimal("0.1"),
    "trend_change_pct": Decimal("15.0"),
    "win_rate_delta_pts": Decimal("5.0"),
    "mix_shift_pts": Decimal("5.0"),
    "alignment_gap_pts": Decimal("8.0"),
}


def _dec(value):
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _pct(value):
    return None if value is None else value * HUNDRED


def _merge_thresholds(base, override):
    merged = {k: _dec(v) for k, v in base.items()}
    if isinstance(override, dict):
        for k in ("on_track", "watch"):
            if override.get(k) is not None:
                val = _dec(override[k])
                if val is not None:
                    merged[k] = val
    return merged


def status_for(pace, thresholds):
    """Pace ratio to a status bucket using the package's pinned thresholds."""
    if pace is None:
        return None
    val = _dec(pace)
    if val >= _dec(thresholds["on_track"]):
        return "on_track"
    if val >= _dec(thresholds["watch"]):
        return "watch"
    return "at_risk"


def coverage_status_for(coverage, thresholds=None):
    """Coverage multiple to a status bucket (defaults: >=3.0x on_track, >=2.0x watch, <2.0x at_risk)."""
    if coverage is None:
        return None
    bands = thresholds or DEFAULT_COVERAGE_THRESHOLDS
    val = _dec(coverage)
    if val >= _dec(bands["on_track"]):
        return "on_track"
    if val >= _dec(bands["watch"]):
        return "watch"
    return "at_risk"


def verdict_for(status):
    """Map governed status key to design-system semantic token ('good' | 'moderate' | 'bad')."""
    return {"on_track": "good", "watch": "moderate", "at_risk": "bad"}.get(status)


def is_material_pacing(change_pct, threshold=None):
    val = _dec(change_pct)
    if val is None:
        return False
    limit = _dec(threshold) if threshold is not None else DEFAULT_MATERIALITY["pacing_change_pct"]
    return abs(val) >= limit


SMB_OPEN_THRESHOLD = Decimal("100000")
SMB_MOVEMENT_MIN_DOLLARS = Decimal("2500")


def is_material_movement(net_change, start_open=None, *, min_dollars=None, open_pct=None):
    net = _dec(net_change)
    if net is None or net == 0:
        return False
    default_floor = DEFAULT_MATERIALITY["movement_min_dollars"]
    floor_amt = _dec(min_dollars) if min_dollars is not None else default_floor
    pct_limit = _dec(open_pct) if open_pct is not None else DEFAULT_MATERIALITY["movement_open_pct"]
    start = abs(_dec(start_open) or Decimal(0))
    if start_open is not None and start < SMB_OPEN_THRESHOLD and floor_amt == default_floor:
        floor_amt = SMB_MOVEMENT_MIN_DOLLARS
    threshold = max(floor_amt, start * pct_limit)
    return abs(net) >= threshold


def is_material_coverage(delta, threshold=None):
    val = _dec(delta)
    if val is None:
        return False
    limit = _dec(threshold) if threshold is not None else DEFAULT_MATERIALITY["coverage_delta"]
    return abs(round(val, 12)) > limit


def named_movement_buckets(win):
    """Select the 1–2 headline driver buckets explaining a pipeline movement window."""
    if not isinstance(win, dict) or win.get("status") != "ok":
        return []
    buckets = [b for b in (win.get("buckets") or []) if b.get("kind") != "total" and (_dec(b.get("amount")) or 0) > 0]
    if not buckets:
        return []
    net = _dec(win.get("net_change")) or Decimal(0)
    if net < 0:
        drivers = [b for b in buckets if (_dec(b.get("signed_amount")) or 0) < 0]
    elif net > 0:
        drivers = [b for b in buckets if (_dec(b.get("signed_amount")) or 0) > 0]
    else:
        drivers = buckets
    ranked = sorted(drivers or buckets, key=lambda b: (-abs(_dec(b.get("signed_amount")) or Decimal(0)), str(b.get("key", ""))))
    if not ranked:
        return []
    top = ranked[0]
    chosen = [top["key"]]
    if len(ranked) > 1:
        second = ranked[1]
        top_amt = abs(_dec(top.get("signed_amount")) or Decimal(0))
        sec_amt = abs(_dec(second.get("signed_amount")) or Decimal(0))
        if top_amt > 0 and sec_amt >= top_amt * Decimal("0.5"):
            chosen.append(second["key"])
    return chosen


def _calendar(pacing, as_of):
    current = ((pacing or {}).get("periods") or {}).get("current") or {}
    if not current.get("start") or not current.get("days"):
        return None
    start = date.fromisoformat(current["start"])
    total = int(current["days"])
    day = max(0, min(total, (date.fromisoformat(as_of) - start).days + 1))
    return {"period": current.get("period"), "start": current["start"], "end": current["end"],
            "day": day, "days": total, "days_left": total - day, "elapsed": Decimal(day) / total}


def _same_day_change(pacing, calendar, materiality):
    """Current bookings vs each comparison period on the same aligned day."""
    aligned = ((pacing or {}).get("alignments") or {}).get("elapsed_days") or {}
    rows = {row.get("day"): row for row in aligned.get("rows") or []}
    row = rows.get(calendar["day"]) if calendar else None
    out = {}
    if not row:
        return out
    current = (row.get("aligned") or {}).get("current")
    limit = materiality["pacing_change_pct"]
    for key in ("previous_quarter", "same_quarter_last_year"):
        point = (row.get("aligned") or {}).get(key)
        cur, base = _dec((current or {}).get("bookings")), _dec((point or {}).get("bookings"))
        change_pct = (cur / base - 1) * HUNDRED if cur is not None and base else None
        out[key] = {
            "period": (((pacing.get("periods") or {}).get(key)) or {}).get("period"),
            "bookings": base,
            "change_pct": change_pct,
            "material": is_material_pacing(change_pct, limit) if change_pct is not None else None,
        }
    return out


def summary(
    pacing,
    coverage,
    sales_trends,
    as_of,
    settings,
    *,
    movement=None,
    where_we_win=None,
    overrides=None,
    pacing_curve=None,
    run_rate_method="linear",
    show_linear_reference=True,
):
    """Governed overview numbers for the hero, KPIs, projections, materiality, and rep table."""
    override_map = overrides if isinstance(overrides, dict) else {}
    thresholds = _merge_thresholds(
        settings.get("status_thresholds") or DEFAULT_STATUS_THRESHOLDS,
        override_map.get("status_thresholds"),
    )
    cov_thresholds = _merge_thresholds(
        settings.get("coverage_thresholds") or DEFAULT_COVERAGE_THRESHOLDS,
        override_map.get("coverage_thresholds"),
    )
    raw_mat = settings.get("materiality") or {}
    materiality = {k: _dec(raw_mat.get(k, default)) for k, default in DEFAULT_MATERIALITY.items()}

    calendar = _calendar(pacing, as_of)
    expected = None
    curve_meta = None
    if calendar is not None:
        if pacing_curve is not None:
            expected = pacing_curve.expected_fraction(calendar["day"])
            curve_meta = pacing_curve.to_metadata()
            if not pacing_curve.is_linear:
                curve_meta["daily_fractions"] = [round(float(f), 6) for f in pacing_curve.daily_fractions]
                curve_meta["show_linear_reference"] = bool(show_linear_reference)
        else:
            expected = calendar["elapsed"]
        calendar["expected_fraction"] = expected
        calendar["expected_pct"] = _pct(expected)
    eff_run_rate_method = run_rate_method if run_rate_method in {"linear", "curve_scaled"} else "linear"

    rows = (coverage or {}).get("rows") or []
    team_meta = (coverage or {}).get("team") or {}
    team = next((r for r in rows if r.get("rep") == "team"), {})
    quota = _dec(team.get("quota"))
    closed = _dec(team.get("closed_won_to_date"))
    goal = None
    is_sample_goal = (coverage or {}).get("goal_basis") == "sample"
    if calendar and quota is not None and closed is not None and quota > 0:
        elapsed = calendar["elapsed"]
        plan_frac = expected if expected is not None else elapsed
        attainment, pace, _, _ = metrics(closed, quota, plan_frac)
        remaining = _dec(team.get("remaining_quota"))
        days_left = calendar["days_left"]
        implied = None if (team.get("metric_status") or {}).get("implied_attainment") == "cannot_compute" else team
        pace_status = None if is_sample_goal else status_for(pace, thresholds)
        goal_pace_amt = quota * plan_frac
        needed_day = remaining / days_left if remaining is not None and days_left > 0 else None
        actual_day = closed / calendar["day"] if calendar["day"] else None
        if eff_run_rate_method == "curve_scaled":
            run_rate_val = (closed / plan_frac) if plan_frac > 0 else None
        else:
            run_rate_val = closed / calendar["day"] * calendar["days"] if calendar["day"] else None
        req_lift = (
            (needed_day / actual_day - 1) * HUNDRED
            if needed_day is not None and actual_day is not None and actual_day > 0
            else None
        )
        rep_q_sum = _dec(team_meta.get("rep_quota_sum"))
        buf_amt = _dec(team_meta.get("buffer_amount"))
        if buf_amt is None and team_meta.get("goal_basis") == "explicit_team" and rep_q_sum is not None and rep_q_sum > 0:
            buf_amt = quota - rep_q_sum
        buf_pct = team_meta.get("buffer_pct")
        if buf_pct is None and buf_amt is not None and rep_q_sum is not None and rep_q_sum > 0:
            buf_pct = round(float((buf_amt / rep_q_sum) * HUNDRED), 1)
        goal = {
            "basis": team.get("scope") or "team",
            "goal_basis": team_meta.get("goal_basis") or ("sample" if is_sample_goal else "matched_rep_sum"),
            "quota": quota,
            "rep_quota_sum": rep_q_sum,
            "buffer_amount": buf_amt,
            "buffer_pct": buf_pct,
            "closed_won": closed,
            "attainment_pct": _pct(attainment),
            "elapsed_pct": _pct(elapsed),
            "expected_pct": _pct(plan_frac),
            "pace_pct": _pct(pace),
            "goal_pace_amount": goal_pace_amt,
            "ahead_behind_plan": closed - goal_pace_amt,
            "pace_gap_amount": closed - goal_pace_amt,
            "pace_gap_pts": _pct(attainment) - _pct(plan_frac),
            "remaining_quota": remaining,
            "needed_per_day": needed_day,
            "actual_per_day": actual_day,
            "required_lift_pct": req_lift,
            "run_rate_landing": run_rate_val,
            "run_rate_pct": _pct(run_rate_val / quota) if run_rate_val is not None and quota > 0 else None,
            "run_rate_method": eff_run_rate_method,
            "implied_closed_won": _dec(implied.get("implied_closed_won")) if implied else None,
            "implied_attainment_pct": _dec(implied.get("implied_attainment_pct")) if implied else None,
            "status": pace_status,
            "verdict": verdict_for(pace_status),
            "sample": is_sample_goal,
        }
    reps = []
    if calendar:
        rep_plan_frac = expected if expected is not None else calendar["elapsed"]
        for row in rows:
            if row.get("rep") == "team":
                continue
            rep_quota, rep_closed = _dec(row.get("quota")), _dec(row.get("closed_won_to_date"))
            attainment = pace = None
            if rep_quota is not None and rep_quota > 0 and rep_closed is not None:
                attainment, pace, _, _ = metrics(rep_closed, rep_quota, rep_plan_frac)
            rep_status = None if is_sample_goal else status_for(pace, thresholds)
            rep_cov = _dec(row.get("coverage"))
            rep_cov_status = None if is_sample_goal else coverage_status_for(rep_cov, cov_thresholds)
            reps.append({
                "rep": row.get("rep"),
                "name": row.get("name") or row.get("rep"),
                "quota": rep_quota,
                "closed_won": rep_closed,
                "attainment_pct": _pct(attainment),
                "pace_pct": _pct(pace),
                "coverage": rep_cov,
                "coverage_status": rep_cov_status,
                "coverage_verdict": verdict_for(rep_cov_status),
                "status": rep_status,
                "verdict": verdict_for(rep_status),
                "reason": None if pace is not None else (row.get("reason") or "No goal for this rep"),
            })
        reps.sort(key=lambda r: (r["pace_pct"] is None, -(r["pace_pct"] or 0), str(r["name"])))

    on_track_pct = thresholds["on_track"] * HUNDRED
    watch_pct = thresholds["watch"] * HUNDRED
    reps_with_goal = [r for r in reps if r.get("pace_pct") is not None]
    closing_reps = [r for r in reps if (r.get("closed_won") or Decimal(0)) > 0]
    rep_won_total = sum((r["closed_won"] for r in closing_reps), Decimal(0))
    top2_share = None
    if len(closing_reps) >= 3 and rep_won_total > 0:
        top2 = sorted((r["closed_won"] for r in closing_reps), reverse=True)[:2]
        top2_share = (sum(top2, Decimal(0)) / rep_won_total) * HUNDRED
    rep_summary = {
        "with_goal_count": len(reps_with_goal),
        "on_track_count": sum(1 for r in reps_with_goal if r["pace_pct"] >= on_track_pct),
        "watch_count": sum(1 for r in reps_with_goal if watch_pct <= r["pace_pct"] < on_track_pct),
        "at_risk_count": sum(1 for r in reps_with_goal if r["pace_pct"] < watch_pct),
        "closing_reps": len(closing_reps),
        "top2_share_pct": top2_share,
    }

    team_cov = _dec(team.get("coverage"))
    team_open = _dec(team.get("open_pipeline"))
    team_rem = _dec(team.get("remaining_quota"))
    target_mult = _dec(cov_thresholds["on_track"])
    needed_pipe = team_rem * target_mult if team_rem is not None and team_rem > 0 and target_mult is not None else None
    pipe_gap = team_open - needed_pipe if team_open is not None and needed_pipe is not None else None
    www_wr = _dec(((where_we_win or {}).get("overall") or {}).get("win_rate_pct"))
    wr_needed_mult = HUNDRED / www_wr if www_wr is not None and www_wr > 0 else None
    wr_needed_pipe = (
        team_rem * wr_needed_mult
        if team_rem is not None and team_rem > 0 and wr_needed_mult is not None
        else None
    )
    team_cov_status = None if is_sample_goal else coverage_status_for(team_cov, cov_thresholds)
    team_cov_delta = None if (coverage or {}).get("history_starts_date") else _dec(team.get("coverage_delta"))
    cov_summary = {
        "coverage": team_cov,
        "open_pipeline": team_open,
        "remaining_quota": team_rem,
        "target_multiple": target_mult,
        "needed_pipeline": needed_pipe,
        "pipeline_gap": pipe_gap,
        "win_rate_pct": www_wr,
        "win_rate_needed_multiple": wr_needed_mult,
        "win_rate_needed_pipeline": wr_needed_pipe,
        "comparison_conversion_pct": _dec(team.get("comparison_conversion_pct")),
        "implied_closed_won": _dec(team.get("implied_closed_won")),
        "implied_attainment_pct": _dec(team.get("implied_attainment_pct")),
        "status": team_cov_status,
        "verdict": verdict_for(team_cov_status),
        "delta": team_cov_delta,
        "delta_material": is_material_coverage(team_cov_delta, materiality["coverage_delta"]) if team_cov_delta is not None else None,
        "thresholds": cov_thresholds,
        "sample": is_sample_goal,
    }

    movement_meta = {}
    if isinstance(movement, dict):
        for win_key, win in (movement.get("windows") or {}).items():
            if not isinstance(win, dict):
                continue
            net = _dec(win.get("net_change"))
            start_open = _dec(win.get("start_open"))
            movement_meta[win_key] = {
                "material": (
                    is_material_movement(
                        net,
                        start_open,
                        min_dollars=materiality["movement_min_dollars"],
                        open_pct=materiality["movement_open_pct"],
                    )
                    if win.get("status") == "ok" and not win.get("history_starts_date")
                    else None
                ),
                "named_buckets": named_movement_buckets(win),
            }

    quarters = []
    comparison_period = (coverage or {}).get("comparison_period") if (coverage or {}).get("compare") == "quarter" else None
    for row in (sales_trends or {}).get("rows") or []:
        entry = {"quarter": row["quarter"], "won_amount": _dec(row.get("won_amount")),
                 "quarter_to_date": bool(row.get("quarter_to_date")), "goal": None, "goal_met": None}
        if row.get("quarter_to_date") and goal:
            entry["goal"] = quota
            entry["implied_closed_won"] = goal["implied_closed_won"]
        elif comparison_period and row["quarter"] == comparison_period and team.get("comparison_quota") is not None:
            entry["goal"] = _dec(team["comparison_quota"])
            final = _dec(team.get("comparison_final_attainment"))
            entry["goal_met"] = None if final is None else final >= 1
        quarters.append(entry)
    out = {
        "calendar": calendar,
        "goal": goal,
        "same_day": _same_day_change(pacing, calendar, materiality),
        "coverage": cov_summary,
        "movement": movement_meta,
        "reps": reps,
        "rep_summary": rep_summary,
        "quarters": quarters,
        "thresholds": thresholds,
        "coverage_thresholds": cov_thresholds,
        "materiality": materiality,
        "sample_goals": (coverage or {}).get("sample_goals"),
    }
    if curve_meta is not None:
        out["pacing_curve"] = curve_meta
    return out
