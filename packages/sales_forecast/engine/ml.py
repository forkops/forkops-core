"""Server-side multi-model forecasting engine for ml_forecast@v1 (ForkOps 16 Phase 1)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from forkops_core.packages import engine_helpers as fmt
from forkops_core.packages.engine_helpers import (
    collect_won_deals,
    fiscal_quarter_label,
    float_opt,
    is_history_syncing,
    load_active_goals_for_period,
    load_deal_history_stream,
    load_engine_semantic_profile,
    load_stage_label_map,
    project_engine_deals,
    stage_class,
    to_date,
    to_float,
    workspace_timezone,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds, resolve_zone, use_workspace_timezone

from .backtest import compute_model_backtest
from .models import (
    classify_deal_risk,
    compute_discrete_landing_distribution,
    estimate_create_and_close,
    estimate_pacing_run_rate,
    extract_deal_history_signals,
    fit_stage_slip_calibrator,
)
from .views import ML_FORECAST_DEFAULT_CONFIG


def compute_ml_forecast(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic multi-model quarter-end landing forecast, deal risk scoring, and backtest."""
    ws_tz = workspace_timezone(reader)
    with use_workspace_timezone(ws_tz):
        return _compute_ml_forecast_inner(
            reader,
            ws_tz=ws_tz,
            config=config,
            params=params,
            row_scope=row_scope,
            as_of=as_of,
            sql_hook_results=sql_hook_results,
        )


def _compute_ml_forecast_inner(
    reader,
    *,
    ws_tz: str,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = {**ML_FORECAST_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    currency_code = profile.get("currency_code")
    sym = fmt.currency_symbol(currency_code)

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    portal_id = str(state.get("hubspot.portal_id") or "").strip()
    history_syncing = is_history_syncing(reader, state)
    default_pipeline_id = profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    selected_pipeline = cfg.get("pipeline") or default_pipeline_id
    effective_as_of = as_of or ((params or {}).get("as_of") if isinstance(params, Mapping) else None)
    as_of_date = to_date(effective_as_of, tz_name=ws_tz) or datetime.now(resolve_zone(ws_tz)).date()
    requested_period = str(((params or {}).get("period") if isinstance(params, Mapping) else None) or "").strip()
    current_fq = requested_period or fiscal_quarter_label(as_of_date, fy_start_month=fy_start_month)
    q_start, q_end = period_bounds(current_fq, fy_start_month=fy_start_month)

    slip_discount_pct = max(0.0, min(80.0, float_opt(cfg.get("slip_discount_pct"), 0.0)))
    win_rate_mult = max(0.5, min(1.5, float_opt(cfg.get("win_rate_multiplier"), 1.0)))
    min_stage_sample = max(1, int(float_opt(cfg.get("min_stage_sample"), 3.0)))
    lookback_days = max(30, int(float_opt(cfg.get("lookback_days"), 365.0)))
    include_cc = bool(cfg.get("include_create_and_close", True))
    current_quarter_only = bool(cfg.get("current_quarter_only", True))
    stage_prior_strength = max(0.0, min(50.0, float_opt(cfg.get("stage_prior_strength"), 5.0)))
    slip_prior_strength = max(0.0, min(50.0, float_opt(cfg.get("slip_prior_strength"), 5.0)))
    past_due_factor = max(0.1, min(1.0, float_opt(cfg.get("past_due_factor"), 0.70)))
    stagnation_multiplier = max(1.1, min(5.0, float_opt(cfg.get("stagnation_multiplier"), 2.0)))
    stagnation_penalty = max(0.2, min(1.0, float_opt(cfg.get("stagnation_penalty"), 0.80)))
    concentration_threshold_pct = max(10.0, min(90.0, float_opt(cfg.get("concentration_threshold_pct"), 35.0)))
    backtest_quarters = max(0, min(8, int(float_opt(cfg.get("backtest_quarters"), 4.0))))

    owner_labels = {
        str(r["email"]).lower(): r["name"]
        for r in reader.rows("reps")
        if r.get("email") and r.get("name")
    }
    raw_allowed_ids = (sql_hook_results or {}).get("allowed_deal_ids") if isinstance(sql_hook_results, Mapping) else None
    allowed_deal_ids = frozenset(str(x) for x in raw_allowed_ids) if raw_allowed_ids is not None else None
    deals = project_engine_deals(
        list(reader.rows("deals")),
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=row_scope,
        allowed_deal_ids=allowed_deal_ids,
    )

    closed_deals: list[Mapping[str, Any]] = []
    open_deals: list[Mapping[str, Any]] = []
    out_quarter_open_pipeline = 0.0
    out_quarter_open_deals = 0
    closed_won_qtd = 0.0
    qtd_won_count = 0

    for d in deals:
        sc = stage_class(d.get("dealstage"))
        cdate = to_date(d.get("closedate"))
        amt = to_float(d.get("amount")) or 0.0
        if sc in ("closed_won", "closed_lost"):
            if cdate is None or (as_of_date - cdate).days <= lookback_days:
                closed_deals.append(d)
            if sc == "closed_won" and cdate is not None and fiscal_quarter_label(cdate, fy_start_month=fy_start_month) == current_fq:
                closed_won_qtd += amt
                qtd_won_count += 1
        else:
            if current_quarter_only and cdate is not None and cdate > q_end:
                out_quarter_open_pipeline += amt
                out_quarter_open_deals += 1
                continue
            open_deals.append(d)

    if len(closed_deals) < 5:
        sync_note = " (deal history sync in progress)" if history_syncing else ""
        return {
            "status": "cannot_compute",
            "headline": f"Cannot compute forecast: only {len(closed_deals)} historical closed deal(s) (minimum 5 required){sync_note}.",
            "as_of": as_of_date.isoformat(),
            "period": current_fq,
            "outputs": [
                {
                    "id": "forecast_summary",
                    "title": "Forecast Summary",
                    "columns": ["status", "historical_closed_deals", "minimum_required"],
                    "rows": [{"status": "cannot_compute", "historical_closed_deals": len(closed_deals), "minimum_required": 5}],
                    "row_count": 1,
                },
            ],
            "diagnostics": {
                "status": "cannot_compute",
                "model_tier": "cannot_compute",
                "historical_closed_deals": len(closed_deals),
                "minimum_required": 5,
                "history_syncing": history_syncing,
                "fiscal_year_start_month": fy_start_month,
                "timezone": ws_tz,
                "revenue_field": rev_field,
                "currency_code": currency_code,
                "applied_config": cfg,
            },
            "deal_ids": [],
        }

    history_rows = load_deal_history_stream(reader, properties=("dealstage", "closedate", "amount"))
    stage_map = load_stage_label_map(reader, deals)
    history_signals = extract_deal_history_signals(
        deals,
        history_rows,
        stage_map=stage_map,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
    )
    calibrator = fit_stage_slip_calibrator(
        closed_deals,
        history_signals,
        stage_prior_strength=stage_prior_strength,
        slip_prior_strength=slip_prior_strength,
        min_stage_sample=min_stage_sample,
    )

    # First pass: score every open deal and compute weighted totals
    open_total = 0.0
    weighted_open = 0.0
    scored_temp: list[dict[str, Any]] = []
    stage_agg: dict[str, dict[str, Any]] = {}
    referenced_ids: list[str] = []

    for d in open_deals:
        amt = to_float(d.get("amount")) or 0.0
        cdate = to_date(d.get("closedate"))
        past_due = cdate is not None and cdate < as_of_date
        hid = str(d.get("hubspot_id") or "")
        scount = history_signals.slip_counts.get(hid, 0)
        dwell = history_signals.days_in_stage.get(hid)
        stage_name = str(d.get("dealstage") or "Open")
        stage_med = history_signals.stage_won_dwell_medians.get(stage_name.lower())

        prob, basis, is_stalled = calibrator.estimate_deal_probability(
            d,
            slip_count=scount,
            days_in_stage=dwell,
            stage_won_median=stage_med,
            past_due=past_due,
            win_rate_mult=win_rate_mult,
            slip_discount_pct=slip_discount_pct,
            past_due_factor=past_due_factor,
            stagnation_multiplier=stagnation_multiplier,
            stagnation_penalty=stagnation_penalty,
        )
        expected = amt * prob
        open_total += amt
        weighted_open += expected

        if stage_name not in stage_agg:
            stage_agg[stage_name] = {
                "stage": stage_name,
                "open_deals": 0,
                "open_amount": 0.0,
                "expected_amount": 0.0,
                "prob_sum": 0.0,
                "slip_sum": 0,
                "median_dwell_days": stage_med,
            }
        sa = stage_agg[stage_name]
        sa["open_deals"] += 1
        sa["open_amount"] += amt
        sa["expected_amount"] += expected
        sa["prob_sum"] += prob
        sa["slip_sum"] += scount

        owner_email = str(d.get("owner_email") or "").lower()
        owner_name = owner_labels.get(owner_email) or d.get("owner_email") or "Unassigned"
        if hid:
            referenced_ids.append(hid)

        scored_temp.append({
            "hubspot_id": hid,
            "dealname": str(d.get("dealname") or hid),
            "owner_name": owner_name,
            "owner_email": owner_email,
            "dealstage": stage_name,
            "close_date": cdate.isoformat() if cdate else None,
            "amount": round(amt, 2),
            "prob": prob,
            "expected_value": round(expected, 2),
            "past_due": past_due,
            "slip_count": scount,
            "days_in_stage": dwell,
            "is_stalled": is_stalled,
            "stage_med": stage_med,
            "calibration_basis": basis,
            "hubspot_url": (
                f"https://app.hubspot.com/contacts/{portal_id}/record/0-3/{hid}"
                if portal_id and hid.isdigit()
                else None
            ),
        })

    # Second pass: assign risk flags (needs weighted_open total for concentration_risk)
    deal_rows: list[dict[str, Any]] = []
    at_risk_pipeline = 0.0
    for item in scored_temp:
        risk_flag, risk_reason = classify_deal_risk(
            past_due=item["past_due"],
            slip_count=item["slip_count"],
            is_stalled=item["is_stalled"],
            days_in_stage=item["days_in_stage"],
            stage_won_median=item["stage_med"],
            expected_value=item["expected_value"],
            weighted_open_total=weighted_open,
            open_deal_count=len(open_deals),
            concentration_threshold_pct=concentration_threshold_pct,
            prob=item["prob"],
        )
        if risk_flag != "on_track":
            at_risk_pipeline += item["amount"]
        deal_rows.append({
            "hubspot_id": item["hubspot_id"],
            "dealname": item["dealname"],
            "owner_name": item["owner_name"],
            "owner_email": item["owner_email"],
            "dealstage": item["dealstage"],
            "close_date": item["close_date"],
            "amount": item["amount"],
            "win_probability_pct": round(item["prob"] * 100.0, 1),
            "expected_value": item["expected_value"],
            "risk_flag": risk_flag,
            "slip_count": item["slip_count"],
            "days_in_stage": item["days_in_stage"],
            "primary_risk_reason": risk_reason,
            "calibration_basis": item["calibration_basis"],
            "hubspot_url": item["hubspot_url"],
        })

    deal_rows.sort(key=lambda r: (-r["expected_value"], -r["amount"], r["dealname"]))
    closed_won_r = round(closed_won_qtd, 2)
    weighted_open_r = round(weighted_open, 2)

    # Optional scoped quota plan from unified versioned goals (strictly acyclic — zero import of human_forecast)
    quota_plan: float | None = None
    try:
        _, team_q = load_active_goals_for_period(
            reader,
            period=current_fq,
            row_scope=row_scope,
            pipeline_id=selected_pipeline,
            default_pipeline_id=default_pipeline_id,
            fy_start_month=fy_start_month,
        )
        if team_q is not None and team_q > 0:
            quota_plan = round(float(team_q), 2)
    except Exception:
        quota_plan = None

    # Model 2: Open pipe + in-quarter create-and-close composite
    cc_est, cc_note = estimate_create_and_close(
        closed_deals,
        current_fq=current_fq,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        p25_won_cycle_days=history_signals.overall_won_cycle_p25,
        include_create_and_close=include_cc,
        win_rate_mult=win_rate_mult,
        slip_discount_pct=slip_discount_pct,
    )
    landing_dist = compute_discrete_landing_distribution(
        closed_won_r,
        [(item["amount"], item["prob"]) for item in scored_temp],
        cc_est=cc_est,
        quota=quota_plan,
        won_deal_count=qtd_won_count,
        currency_symbol=sym,
    )
    p50_landing = round(closed_won_r + weighted_open_r, 2)
    p10_landing = landing_dist["p10"]
    p90_landing = landing_dist["p90"]
    median_landing = landing_dist["median"]
    composite_p50 = round(closed_won_r + weighted_open_r + cc_est, 2)
    composite_p10 = round(p10_landing + cc_est, 2)
    composite_p90 = round(p90_landing + cc_est, 2)
    won_deal_rows = collect_won_deals(
        deals,
        owner_labels=owner_labels,
        start_date=q_start,
        end_date=q_end,
    )

    # Model 3: Historical pacing run-rate projection
    pacing_est, pacing_note = estimate_pacing_run_rate(
        closed_deals,
        closed_won_qtd=closed_won_r,
        current_fq=current_fq,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
    )

    model_comparison_rows: list[dict[str, Any]] = [
        {
            "model_id": "stage_slip_eb",
            "model_name": "Empirical Stage + Slip-Age",
            "landing_estimate": p50_landing,
            "open_pipe_component": weighted_open_r,
            "create_and_close_component": 0.0,
            "vs_primary_delta": 0.0,
            "calibration_note": (
                f"Tier={calibrator.calibration_tier} · EB priors ({stage_prior_strength:g}/{slip_prior_strength:g}) · "
                f"Brier {calibrator.brier_score}"
            ),
        },
        {
            "model_id": "composite_landing",
            "model_name": "Open Pipe + Create-and-Close",
            "landing_estimate": composite_p50,
            "open_pipe_component": weighted_open_r,
            "create_and_close_component": cc_est,
            "vs_primary_delta": round(composite_p50 - p50_landing, 2),
            "calibration_note": cc_note,
        },
    ]
    if pacing_est is not None:
        pacing_open_comp = round(max(0.0, pacing_est - closed_won_r), 2)
        pacing_landing_reconciled = round(closed_won_r + pacing_open_comp, 2)
        model_comparison_rows.append({
            "model_id": "pacing_run_rate",
            "model_name": "Historical Pacing Run-Rate",
            "landing_estimate": pacing_landing_reconciled,
            "open_pipe_component": pacing_open_comp,
            "create_and_close_component": 0.0,
            "vs_primary_delta": round(pacing_landing_reconciled - p50_landing, 2),
            "calibration_note": pacing_note,
        })

    # Multi-quarter historical backtest (leak-free point-in-time evaluation)
    backtest_res = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=history_rows,
        stage_map=stage_map,
        current_fq=current_fq,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=row_scope,
        allowed_deal_ids=allowed_deal_ids,
        backtest_quarters=backtest_quarters,
        lookback_days=lookback_days,
        stage_prior_strength=stage_prior_strength,
        slip_prior_strength=slip_prior_strength,
        min_stage_sample=min_stage_sample,
        past_due_factor=past_due_factor,
        stagnation_multiplier=stagnation_multiplier,
        stagnation_penalty=stagnation_penalty,
    )

    stage_rows = [
        {
            "stage": sa["stage"],
            "open_deals": sa["open_deals"],
            "open_amount": round(sa["open_amount"], 2),
            "avg_win_probability_pct": round((sa["prob_sum"] / sa["open_deals"]) * 100.0, 1),
            "expected_amount": round(sa["expected_amount"], 2),
            "avg_slip_count": round(sa["slip_sum"] / sa["open_deals"], 2),
            "median_dwell_days": sa["median_dwell_days"],
        }
        for sa in sorted(stage_agg.values(), key=lambda x: -x["expected_amount"])
    ]

    total_days_in_quarter = max(1, (q_end - q_start).days + 1)
    day_of_quarter = max(1, min(total_days_in_quarter, (as_of_date - q_start).days + 1))

    summary_row = {
        "period": current_fq,
        "day_of_quarter": day_of_quarter,
        "total_days_in_quarter": total_days_in_quarter,
        "quota_plan": quota_plan,
        "closed_won_qtd": closed_won_r,
        "qtd_won_deals": qtd_won_count,
        "open_pipeline": round(open_total, 2),
        "open_deal_count": len(open_deals),
        "weighted_open_forecast": weighted_open_r,
        "p10_landing": p10_landing,
        "p50_landing": p50_landing,
        "p90_landing": p90_landing,
        "median_landing": median_landing,
        "top_deal_share_pct": landing_dist["top_deal_share_pct"],
        "range_shape": landing_dist["range_shape"],
        "overall_win_rate_pct": round(calibrator.overall_win_rate * 100.0, 1),
        "brier_score": calibrator.brier_score,
        "model_tier": calibrator.calibration_tier,
        "composite_p50": composite_p50,
        "composite_p10": composite_p10,
        "composite_p90": composite_p90,
        "create_and_close_est": cc_est,
        "pacing_run_rate_est": pacing_est,
        "backtest_mape_pct": backtest_res["mape_pct"],
        "backtest_bias_pct": backtest_res["signed_bias_pct"],
        "at_risk_pipeline": round(at_risk_pipeline, 2),
    }

    if cc_est > 0:
        headline = (
            f"{current_fq} landing forecast {sym}{composite_p50:,.0f} "
            f"(P10 {sym}{composite_p10:,.0f} – P90 {sym}{composite_p90:,.0f}) · "
            f"{sym}{closed_won_r:,.0f} won + {sym}{weighted_open_r:,.0f} weighted open + {sym}{cc_est:,.0f} expected new deals."
        )
    else:
        headline = (
            f"{current_fq} P50 landing forecast {sym}{p50_landing:,.0f} "
            f"(P10 {sym}{p10_landing:,.0f} – P90 {sym}{p90_landing:,.0f}) · "
            f"{sym}{closed_won_r:,.0f} closed + {sym}{weighted_open_r:,.0f} weighted open."
        )

    return {
        "status": "ok",
        "headline": headline,
        "as_of": as_of_date.isoformat(),
        "period": current_fq,
        "outputs": [
            {
                "id": "forecast_summary",
                "title": "Forecast Landing Summary",
                "columns": list(summary_row.keys()),
                "rows": [summary_row],
                "row_count": 1,
            },
            {
                "id": "model_comparison",
                "title": "Forecast Model Comparison",
                "columns": [
                    "model_id",
                    "model_name",
                    "landing_estimate",
                    "open_pipe_component",
                    "create_and_close_component",
                    "vs_primary_delta",
                    "calibration_note",
                ],
                "rows": model_comparison_rows,
                "row_count": len(model_comparison_rows),
            },
            {
                "id": "stage_calibration",
                "title": "Stage Conversion & Expected Landing",
                "columns": [
                    "stage",
                    "open_deals",
                    "open_amount",
                    "avg_win_probability_pct",
                    "expected_amount",
                    "avg_slip_count",
                    "median_dwell_days",
                ],
                "rows": stage_rows,
                "row_count": len(stage_rows),
            },
            {
                "id": "deal_predictions",
                "title": "Deal-Level Forecast Predictions",
                "columns": [
                    "hubspot_id",
                    "dealname",
                    "owner_name",
                    "owner_email",
                    "dealstage",
                    "close_date",
                    "amount",
                    "win_probability_pct",
                    "expected_value",
                    "risk_flag",
                    "slip_count",
                    "days_in_stage",
                    "primary_risk_reason",
                    "hubspot_url",
                ],
                "rows": deal_rows,
                "row_count": len(deal_rows),
            },
            {
                "id": "model_backtest",
                "title": "Historical Multi-Quarter Backtest",
                "columns": [
                    "quarter",
                    "checkpoint_day",
                    "actual_bookings",
                    "predicted_p50",
                    "predicted_p10",
                    "predicted_p90",
                    "error_pct",
                    "in_band",
                    "basis",
                ],
                "rows": backtest_res["rows"],
                "row_count": len(backtest_res["rows"]),
            },
        ],
        "diagnostics": {
            "status": "ok",
            "model_tier": calibrator.calibration_tier,
            "historical_closed_deals": len(closed_deals),
            "overall_win_rate_pct": round(calibrator.overall_win_rate * 100.0, 1),
            "brier_score": calibrator.brier_score,
            "backtest_status": backtest_res["status"],
            "backtest_quarters_evaluated": backtest_res["quarters_evaluated"],
            "backtest_mape_pct": backtest_res["mape_pct"],
            "backtest_bias_pct": backtest_res["signed_bias_pct"],
            "backtest_hit_rate_pct": backtest_res["hit_rate_pct"],
            "out_quarter_open_deals": out_quarter_open_deals,
            "out_quarter_open_pipeline": round(out_quarter_open_pipeline, 2),
            "at_risk_pipeline": round(at_risk_pipeline, 2),
            "won_deals": won_deal_rows,
            "won_deal_count": qtd_won_count,
            "range_distribution": landing_dist,
            "exact_model_terms": [
                {
                    "hubspot_id": item["hubspot_id"],
                    "amount": item["amount"],
                    "prob": item["prob"],
                    "expected_value": item["amount"] * item["prob"],
                }
                for item in scored_temp
            ],
            "exact_landing": {
                "closed_won_qtd": closed_won_r,
                "weighted_open": weighted_open_r,
                "open_deal_count": len(open_deals),
                "p10": p10_landing,
                "p50": p50_landing,
                "median": median_landing,
                "p90": p90_landing,
                "composite_p50": composite_p50,
            },
            "history_syncing": history_syncing,
            "calibration_note": (
                f"Empirical Bayes stage+slip ({calibrator.calibration_tier}) with create-and-close "
                "composite and historical pacing sanity check."
            ),
            "fiscal_year_start_month": fy_start_month,
            "timezone": ws_tz,
            "revenue_field": rev_field,
            "currency_code": currency_code,
            "applied_config": cfg,
        },
        "deal_ids": referenced_ids,
    }
