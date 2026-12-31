"""Server-side multi-model forecasting engine for sales_forecast@v1 (MECE Statistical Track: Steps 1, 2, 5, 6)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from forkops_core.packages.engine_helpers import (
    collect_won_deals,
    float_opt,
    is_history_syncing,
    load_active_goals_for_period,
    load_deal_history_stream,
    load_engine_semantic_profile,
    load_stage_label_map,
    stage_class,
    to_date,
    to_float,
    workspace_timezone,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    normalize_period_unit,
    resolve_period_spec,
    resolve_zone,
    use_workspace_timezone,
)

from .backtest import build_backtest_status, compute_model_backtest
from .models import (
    classify_deal_risk,
    compute_discrete_landing_distribution,
    estimate_create_and_close,
    estimate_pacing_run_rate,
    extract_deal_history_signals,
    fit_stage_slip_calibrator,
)
from .steps import (
    ZERO,
    BoundSlot,
    ForecastCustomizations,
    apply_amount_step,
    apply_create_and_close_step,
    apply_scope_step,
    apply_win_probability_step,
    build_customization_diagnostics,
    currency_symbol,
    dec,
    extract_forecast_customizations,
    order_deal_trace,
    project_deals_for_forecast,
)
from .views import ML_FORECAST_DEFAULT_CONFIG


def _resolve_is_owner(reader: Any) -> bool:
    actor_obj = getattr(reader, "actor", None)
    role = str(
        getattr(reader, "actor_role", None)
        or getattr(actor_obj, "actor_role", None)
        or "owner"
    ).strip().lower()
    return (role or "owner") == "owner"


def _load_companies_by_id(reader: Any) -> dict[str, Mapping[str, Any]]:
    companies_by_id: dict[str, Mapping[str, Any]] = {}
    try:
        for c in reader.rows("companies"):
            if c.get("hubspot_id"):
                companies_by_id[str(c["hubspot_id"])] = c
    except Exception:
        pass
    return companies_by_id


def compute_ml_forecast(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
    rules: Sequence[Any] | None = None,
    slots: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    rulebook: Mapping[str, Any] | None = None,
    customizations: ForecastCustomizations | None = None,
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
    step_collector: dict[str, Any] | None = None,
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
            rules=rules,
            slots=slots,
            slot_results=slot_results,
            rulebook=rulebook,
            customizations=customizations,
            slot_executor=slot_executor,
            step_collector=step_collector,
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
    rules: Sequence[Any] | None = None,
    slots: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    rulebook: Mapping[str, Any] | None = None,
    customizations: ForecastCustomizations | None = None,
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
    step_collector: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = {**ML_FORECAST_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    currency_code = profile.get("currency_code")
    sym = currency_symbol(currency_code)

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    portal_id = str(state.get("hubspot.portal_id") or "").strip()
    history_syncing = is_history_syncing(reader, state)
    default_pipeline_id = profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    selected_pipeline = cfg.get("pipeline") or default_pipeline_id
    effective_as_of = as_of or ((params or {}).get("as_of") if isinstance(params, Mapping) else None)
    as_of_date = to_date(effective_as_of, tz_name=ws_tz) or datetime.now(resolve_zone(ws_tz)).date()
    requested_period = str(((params or {}).get("period") if isinstance(params, Mapping) else None) or "").strip()
    configured_unit = normalize_period_unit(cfg.get("forecast_period"), default="quarter")
    p_spec = resolve_period_spec(
        requested_period or None,
        as_of_date=as_of_date,
        unit=configured_unit,
        fy_start_month=fy_start_month,
    )
    current_fq = p_spec.label
    period_unit = p_spec.unit
    q_start, q_end = p_spec.start, p_spec.end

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

    cust = customizations or extract_forecast_customizations(
        reader,
        config=cfg,
        profile=profile,
        as_of_date=as_of_date,
        rules=rules,
        slots=slots,
        slot_results=slot_results,
        sql_hook_results=sql_hook_results,
        rulebook=rulebook,
        is_owner=_resolve_is_owner(reader),
    )

    owner_labels = {
        str(r["email"]).lower(): r["name"]
        for r in reader.rows("reps")
        if r.get("email") and r.get("name")
    }
    companies_by_id = _load_companies_by_id(reader)
    raw_deals = list(reader.rows("deals"))

    # Baseline deals after workspace semantic profile + stock config filters + row_scope (pre-Step-1 custom scope)
    baseline_deals = project_deals_for_forecast(
        raw_deals,
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=row_scope,
        allowed_deal_ids=None,
    )

    has_scope_cust = cust.slot_for_step("scope") is not None or bool(cust.rules_for_step("scope"))
    raw_for_scope = (
        project_deals_for_forecast(
            raw_deals,
            reader=reader,
            profile=profile,
            selected_pipeline=None,
            config={},
            row_scope=row_scope,
            allowed_deal_ids=None,
        )
        if has_scope_cust
        else baseline_deals
    )

    history_rows = load_deal_history_stream(reader, properties=("dealstage", "closedate", "amount"))
    stage_map = load_stage_label_map(reader, raw_for_scope if has_scope_cust else baseline_deals)
    universe_signals = (
        extract_deal_history_signals(
            raw_for_scope,
            history_rows,
            stage_map=stage_map,
            as_of_date=as_of_date,
            fy_start_month=fy_start_month,
            period_unit=period_unit,
        )
        if has_scope_cust
        else None
    )

    # Step 1 (`scope`): SQL slot replaces baseline scope, then YAML `include`/`exclude` rules apply on top
    scope_res = apply_scope_step(
        raw_tenant_deals=raw_for_scope,
        baseline_deals=baseline_deals,
        customizations=cust,
        companies_by_id=companies_by_id,
        row_scope=row_scope,
        selected_pipeline=selected_pipeline,
        history_signals=universe_signals,
        as_of_date=as_of_date,
    )
    scoped_deals = scope_res.scoped_deals

    def _partition_deals(dlist: Sequence[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]], float, int, float, int]:
        cl: list[Mapping[str, Any]] = []
        op: list[Mapping[str, Any]] = []
        out_q_pipe = 0.0
        out_q_cnt = 0
        cw_qtd = 0.0
        cw_cnt = 0
        for d in dlist:
            sc = stage_class(d.get("dealstage"))
            cdate = to_date(d.get("closedate"))
            amt = to_float(d.get("amount")) or 0.0
            if sc in ("closed_won", "closed_lost"):
                if cdate is None or (as_of_date - cdate).days <= lookback_days:
                    cl.append(d)
                if sc == "closed_won" and cdate is not None and q_start <= cdate <= q_end:
                    cw_qtd += amt
                    cw_cnt += 1
            else:
                if current_quarter_only and cdate is not None and cdate > q_end:
                    out_q_pipe += amt
                    out_q_cnt += 1
                    continue
                op.append(d)
        return cl, op, cw_qtd, cw_cnt, out_q_pipe, out_q_cnt

    # Check closed deal count for calibration; if a non-legacy `scope` slot filtered strictly to open deals,
    # retain baseline closed history for EB calibration (never adding those deals to QTD won or open pipeline).
    closed_for_cal, _, _, _, _, _ = _partition_deals(scoped_deals)
    scope_slot_obj = cust.slot_for_step("scope")
    if (
        len(closed_for_cal) < 5
        and scope_slot_obj is not None
        and not scope_slot_obj.is_legacy
        and len(scoped_deals) > 0
    ):
        base_closed_cand, _, _, _, _, _ = _partition_deals(baseline_deals)
        if len(base_closed_cand) >= 5:
            closed_for_cal = base_closed_cand

    if len(closed_for_cal) < 5:
        sync_note = " (deal history sync in progress)" if history_syncing else ""
        bt_cc_status = build_backtest_status({"status": "cannot_compute"})
        if step_collector is not None:
            step_collector.update({
                "waterfall_items": [],
                "trace_by_deal": {},
                "probs_by_id": {},
                "base_landing": None,
                "final_landing": None,
                "backtest_status": bt_cc_status,
            })
        cust_diag = build_customization_diagnostics(
            customizations=cust,
            waterfall_items=[],
            base_landing=None,
            final_landing=None,
            sym=sym,
        )
        return {
            "status": "cannot_compute",
            "headline": f"Cannot compute forecast: only {len(closed_for_cal)} historical closed deal(s) (minimum 5 required){sync_note}.",
            "as_of": as_of_date.isoformat(),
            "period": current_fq,
            "outputs": [
                {
                    "id": "forecast_summary",
                    "title": "Forecast Summary",
                    "columns": ["status", "historical_closed_deals", "minimum_required"],
                    "rows": [{"status": "cannot_compute", "historical_closed_deals": len(closed_for_cal), "minimum_required": 5}],
                    "row_count": 1,
                },
            ],
            "diagnostics": {
                "status": "cannot_compute",
                "model_tier": "cannot_compute",
                "historical_closed_deals": len(closed_for_cal),
                "minimum_required": 5,
                "history_syncing": history_syncing,
                "fiscal_year_start_month": fy_start_month,
                "timezone": ws_tz,
                "revenue_field": rev_field,
                "currency_code": currency_code,
                "applied_config": cfg,
                **cust_diag,
                "backtest_status": build_backtest_status({"status": "cannot_compute"}),
            },
            "deal_ids": [],
        }

    # Build deal history signals across scoped + calibration deals
    sig_pool_by_id: dict[str, Mapping[str, Any]] = {}
    for d in closed_for_cal:
        hid = str(d.get("hubspot_id") or "")
        if hid:
            sig_pool_by_id[hid] = d
    for d in scoped_deals:
        hid = str(d.get("hubspot_id") or "")
        if hid:
            sig_pool_by_id[hid] = d
    history_signals = extract_deal_history_signals(
        list(sig_pool_by_id.values()),
        history_rows,
        stage_map=stage_map,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        period_unit=period_unit,
    )

    # Step 2 (`amount`): SQL slot replaces baseline amount, then YAML `multiply`/`set`/`cap`/`floor` stack on top
    trace_by_deal: dict[str, list[dict[str, Any]]] = {}
    amt_res = apply_amount_step(
        scoped_deals,
        customizations=cust,
        companies_by_id=companies_by_id,
        history_signals=history_signals,
        as_of_date=as_of_date,
        q_end=q_end,
        current_quarter_only=current_quarter_only,
        trace_by_deal=trace_by_deal,
    )
    deals = amt_res.deals

    closed_deals_scoped, open_deals, closed_won_qtd, qtd_won_count, out_quarter_open_pipeline, out_quarter_open_deals = _partition_deals(deals)
    closed_deals = closed_deals_scoped if len(closed_deals_scoped) >= 5 else closed_for_cal

    calibrator = fit_stage_slip_calibrator(
        closed_deals,
        history_signals,
        stage_prior_strength=stage_prior_strength,
        slip_prior_strength=slip_prior_strength,
        min_stage_sample=min_stage_sample,
    )

    deals_by_id: dict[str, Mapping[str, Any]] = {
        str(d.get("hubspot_id") or "").strip(): d
        for d in deals
        if str(d.get("hubspot_id") or "").strip()
    }
    qtd_won_ids: list[str] = [
        str(d.get("hubspot_id") or "").strip()
        for d in deals
        if stage_class(d.get("dealstage")) == "closed_won"
        and (cd := to_date(d.get("closedate"))) is not None
        and q_start <= cd <= q_end
        and str(d.get("hubspot_id") or "").strip()
    ]

    # First pass: score every open deal for baseline EB probability (pre-Step-5)
    scored_temp: list[dict[str, Any]] = []
    referenced_ids: list[str] = []
    base_prob_by_id: dict[str, Decimal] = {}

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
        base_prob_by_id[hid] = dec(prob)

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
            "expected_value": round(amt * prob, 2),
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

    # Step 5 (`win_probability`): SQL slot replaces baseline prob, then YAML rules stack cleanly (clamped [0.02, 0.95])
    wp_res = apply_win_probability_step(
        scored_temp,
        deals_by_id=deals_by_id,
        customizations=cust,
        companies_by_id=companies_by_id,
        trace_by_deal=trace_by_deal,
    )

    open_total = 0.0
    weighted_open = 0.0
    stage_agg: dict[str, dict[str, Any]] = {}
    for item in scored_temp:
        hid = item["hubspot_id"]
        if hid in wp_res.probs_by_id:
            item["prob"] = float(wp_res.probs_by_id[hid])
        amt = float(item["amount"])
        prob = float(item["prob"])
        expected = amt * prob
        item["expected_value"] = round(expected, 2)
        open_total += amt
        weighted_open += expected

        stage_name = item["dealstage"]
        if stage_name not in stage_agg:
            stage_agg[stage_name] = {
                "stage": stage_name,
                "open_deals": 0,
                "open_amount": 0.0,
                "expected_amount": 0.0,
                "prob_sum": 0.0,
                "slip_sum": 0,
                "median_dwell_days": item["stage_med"],
            }
        sa = stage_agg[stage_name]
        sa["open_deals"] += 1
        sa["open_amount"] += amt
        sa["expected_amount"] += expected
        sa["prob_sum"] += prob
        sa["slip_sum"] += item["slip_count"]

    # Second pass: assign risk flags (needs final weighted_open total for concentration_risk)
    deal_rows: list[dict[str, Any]] = []
    at_risk_pipeline = 0.0
    for item in scored_temp:
        hid = item["hubspot_id"]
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
            period_unit=period_unit,
        )
        if risk_flag != "on_track":
            at_risk_pipeline += item["amount"]
        deal_rows.append({
            "hubspot_id": hid,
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
            "calculation_trace": order_deal_trace(trace_by_deal.get(hid)),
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

    total_days_in_quarter = max(1, (q_end - q_start).days + 1)
    day_of_quarter = max(1, min(total_days_in_quarter, (as_of_date - q_start).days + 1))

    # Step 6 (`create_and_close`): default yield kernel -> SQL slot -> YAML rules (`multiply`/`set`/`disable`)
    base_cc_est, base_cc_note = estimate_create_and_close(
        closed_deals,
        current_fq=current_fq,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        p25_won_cycle_days=history_signals.overall_won_cycle_p25,
        include_create_and_close=include_cc,
        win_rate_mult=win_rate_mult,
        slip_discount_pct=slip_discount_pct,
    )
    cc_step_res = apply_create_and_close_step(
        base_cc_est,
        base_note=base_cc_note,
        period_key=current_fq,
        context={
            "day_of_quarter": day_of_quarter,
            "remaining_days": max(0, (q_end - as_of_date).days),
            "total_days_in_quarter": total_days_in_quarter,
            "closed_won_qtd": closed_won_r,
            "open_pipeline": round(open_total, 2),
            "open_deal_count": len(open_deals),
            "pipeline_id": selected_pipeline,
            "segment": (row_scope or {}).get("segment"),
        },
        customizations=cust,
    )
    cc_est = float(cc_step_res.final_cc_est)
    cc_note = cc_step_res.note

    # Hard MECE Rule: Discrete P10/P50/P90 is ALWAYS strictly derived from post-Step 1, 2, 5, 6 deals + cc_est!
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

    final_landing_summary = {
        "closed_won_qtd": closed_won_r,
        "weighted_open": weighted_open_r,
        "open_deal_count": len(open_deals),
        "p10": p10_landing,
        "p50": p50_landing,
        "median": median_landing,
        "p90": p90_landing,
        "composite_p50": composite_p50,
    }

    # Build exact sequential EV waterfall & base-vs-custom comparison
    ml_waterfall_items: list[dict[str, Any]] = []
    if not cust.has_statistical_customizations:
        base_landing_summary = dict(final_landing_summary)
    else:
        open_ids_scoped = [item["hubspot_id"] for item in scored_temp]

        def _cohort_ev(deal_subset: Sequence[Mapping[str, Any]], cal_obj, sig_obj) -> tuple[Decimal, Decimal, list[tuple[float, float]], Decimal, Decimal]:
            cl_sub, op_sub, _, _, _, _ = _partition_deals(deal_subset)
            cw_d = sum(
                (
                    max(ZERO, dec(d.get("amount")))
                    for d in deal_subset
                    if stage_class(d.get("dealstage")) == "closed_won"
                    and (cd := to_date(d.get("closedate"))) is not None
                    and q_start <= cd <= q_end
                ),
                ZERO,
            )
            w_open_d = ZERO
            open_pipe_d = ZERO
            terms_sub: list[tuple[float, float]] = []
            for d in op_sub:
                a_d = max(ZERO, dec(d.get("amount")))
                open_pipe_d += a_d
                hid = str(d.get("hubspot_id") or "")
                cdate = to_date(d.get("closedate"))
                scount = sig_obj.slip_counts.get(hid, 0)
                dwell = sig_obj.days_in_stage.get(hid)
                st_med = sig_obj.stage_won_dwell_medians.get(str(d.get("dealstage") or "Open").lower())
                pr, _, _ = cal_obj.estimate_deal_probability(
                    d,
                    slip_count=scount,
                    days_in_stage=dwell,
                    stage_won_median=st_med,
                    past_due=bool(cdate is not None and cdate < as_of_date),
                    win_rate_mult=win_rate_mult,
                    slip_discount_pct=slip_discount_pct,
                    past_due_factor=past_due_factor,
                    stagnation_multiplier=stagnation_multiplier,
                    stagnation_penalty=stagnation_penalty,
                )
                w_open_d += a_d * dec(pr)
                terms_sub.append((float(a_d), float(pr)))
            cc_sub, _ = estimate_create_and_close(
                cl_sub if len(cl_sub) >= 5 else closed_deals,
                current_fq=current_fq,
                as_of_date=as_of_date,
                fy_start_month=fy_start_month,
                p25_won_cycle_days=sig_obj.overall_won_cycle_p25,
                include_create_and_close=include_cc,
                win_rate_mult=win_rate_mult,
                slip_discount_pct=slip_discount_pct,
            )
            return cw_d, w_open_d, terms_sub, open_pipe_d, max(ZERO, dec(cc_sub))

        if scope_res.impacts:
            base_cl, _, _, _, _, _ = _partition_deals(baseline_deals)
            base_sig = universe_signals or history_signals
            base_cal = (
                fit_stage_slip_calibrator(
                    base_cl,
                    base_sig,
                    stage_prior_strength=stage_prior_strength,
                    slip_prior_strength=slip_prior_strength,
                    min_stage_sample=min_stage_sample,
                )
                if len(base_cl) >= 5
                else calibrator
            )
            b_cw, b_wopen, b_terms, prev_open_pipe, b_cc = _cohort_ev(baseline_deals, base_cal, base_sig)
            base_dist = compute_discrete_landing_distribution(float(b_cw), b_terms, cc_est=float(b_cc), include_bins=False)
            base_landing_summary = {
                "closed_won_qtd": round(float(b_cw), 2),
                "weighted_open": round(float(b_wopen), 2),
                "open_deal_count": len(b_terms),
                "p10": base_dist["p10"],
                "p50": round(float(b_cw + b_wopen), 2),
                "median": base_dist["median"],
                "p90": base_dist["p90"],
                "composite_p50": round(float(b_cw + b_wopen + b_cc), 2),
            }
            prev_ev = b_cw + b_wopen + b_cc
            univ_by_id = {str(d.get("hubspot_id") or "").strip(): d for d in raw_for_scope if str(d.get("hubspot_id") or "").strip()}
            for s_idx, s_imp in enumerate(scope_res.impacts):
                is_last_scope = s_idx == len(scope_res.impacts) - 1
                sub_deals = [univ_by_id[h] for h in s_imp.resulting_ids if h in univ_by_id]
                if is_last_scope:
                    # Final scope checkpoint uses exact scoped calibrator & pre-Step-2 amounts so Step 2 telescopes cleanly
                    s_cw = sum((amt_res.base_amounts_by_id.get(h, ZERO) for h in qtd_won_ids), ZERO)
                    s_wopen = sum((amt_res.base_amounts_by_id.get(h, ZERO) * base_prob_by_id.get(h, ZERO) for h in open_ids_scoped), ZERO)
                    s_open_pipe = sum((amt_res.base_amounts_by_id.get(h, ZERO) for h in open_ids_scoped), ZERO)
                    cur_ev = s_cw + s_wopen + cc_step_res.base_cc_est
                else:
                    s_cw, s_wopen, _, s_open_pipe, s_cc = _cohort_ev(sub_deals, base_cal, base_sig)
                    cur_ev = s_cw + s_wopen + s_cc
                ml_waterfall_items.append({
                    "step": "scope",
                    "source": s_imp.source,
                    "id": s_imp.id,
                    "label": s_imp.label,
                    "deals_affected": s_imp.deals_affected,
                    "delta_expected_amount": cur_ev - prev_ev,
                    "delta_open_pipeline": s_open_pipe - prev_open_pipe,
                    "category_shifts": None,
                    "rollup_deltas": None,
                    "flags_added": 0,
                })
                prev_ev = cur_ev
                prev_open_pipe = s_open_pipe
        else:
            b_cw = sum((amt_res.base_amounts_by_id.get(h, ZERO) for h in qtd_won_ids), ZERO)
            b_wopen = sum((amt_res.base_amounts_by_id.get(h, ZERO) * base_prob_by_id.get(h, ZERO) for h in open_ids_scoped), ZERO)
            b_terms = [(float(amt_res.base_amounts_by_id.get(h, ZERO)), float(base_prob_by_id.get(h, ZERO))) for h in open_ids_scoped]
            b_cc = cc_step_res.base_cc_est
            base_dist = compute_discrete_landing_distribution(float(b_cw), b_terms, cc_est=float(b_cc), include_bins=False)
            base_landing_summary = {
                "closed_won_qtd": round(float(b_cw), 2),
                "weighted_open": round(float(b_wopen), 2),
                "open_deal_count": len(b_terms),
                "p10": base_dist["p10"],
                "p50": round(float(b_cw + b_wopen), 2),
                "median": base_dist["median"],
                "p90": base_dist["p90"],
                "composite_p50": round(float(b_cw + b_wopen + b_cc), 2),
            }
            prev_ev = b_cw + b_wopen + b_cc

        # Step 2 (`amount`) sequential waterfall deltas
        for a_snap in amt_res.snapshots:
            a_cw = sum((a_snap.amounts_by_id.get(h, ZERO) for h in qtd_won_ids), ZERO)
            a_wopen = sum((a_snap.amounts_by_id.get(h, ZERO) * base_prob_by_id.get(h, ZERO) for h in open_ids_scoped), ZERO)
            cur_ev = a_cw + a_wopen + cc_step_res.base_cc_est
            ml_waterfall_items.append({
                "step": "amount",
                "source": a_snap.source,
                "id": a_snap.id,
                "label": a_snap.label,
                "deals_affected": a_snap.deals_affected,
                "delta_expected_amount": cur_ev - prev_ev,
                "delta_open_pipeline": a_snap.delta_open_pipeline,
                "category_shifts": None,
                "rollup_deltas": None,
                "flags_added": 0,
            })
            prev_ev = cur_ev

        # Step 5 (`win_probability`) sequential waterfall deltas
        for wp_imp in wp_res.impacts:
            ml_waterfall_items.append({
                "step": "win_probability",
                "source": wp_imp.source,
                "id": wp_imp.id,
                "label": wp_imp.label,
                "deals_affected": wp_imp.deals_affected,
                "delta_expected_amount": wp_imp.delta_expected_amount,
                "delta_open_pipeline": ZERO,
                "category_shifts": None,
                "rollup_deltas": None,
                "flags_added": 0,
            })
            prev_ev += wp_imp.delta_expected_amount

        # Step 6 (`create_and_close`) sequential waterfall deltas
        for cc_imp in cc_step_res.impacts:
            ml_waterfall_items.append({
                "step": "create_and_close",
                "source": cc_imp.source,
                "id": cc_imp.id,
                "label": cc_imp.label,
                "deals_affected": 0,
                "delta_expected_amount": cc_imp.delta_expected_amount,
                "delta_open_pipeline": ZERO,
                "category_shifts": None,
                "rollup_deltas": None,
                "flags_added": 0,
            })
            prev_ev += cc_imp.delta_expected_amount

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

    # Multi-quarter historical backtest (honest 3-tier field classification + SQL slot AST gate)
    legacy_allowed_ids = scope_slot_obj.allowed_ids_override if (scope_slot_obj and scope_slot_obj.is_legacy) else None
    backtest_res = compute_model_backtest(
        reader,
        all_deals=baseline_deals if not legacy_allowed_ids else scoped_deals,
        history_rows=history_rows,
        stage_map=stage_map,
        current_fq=current_fq,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=row_scope,
        allowed_deal_ids=legacy_allowed_ids,
        backtest_quarters=backtest_quarters,
        lookback_days=lookback_days,
        stage_prior_strength=stage_prior_strength,
        slip_prior_strength=slip_prior_strength,
        min_stage_sample=min_stage_sample,
        past_due_factor=past_due_factor,
        stagnation_multiplier=stagnation_multiplier,
        stagnation_penalty=stagnation_penalty,
        customizations=cust,
        companies_by_id=companies_by_id,
        slot_executor=slot_executor,
    )
    bt_status_obj = build_backtest_status(backtest_res)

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

    summary_row = {
        "period": current_fq,
        "period_unit": period_unit,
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

    if step_collector is not None:
        step_collector.update({
            "waterfall_items": ml_waterfall_items,
            "trace_by_deal": trace_by_deal,
            "probs_by_id": wp_res.probs_by_id,
            "base_landing": base_landing_summary,
            "final_landing": final_landing_summary,
            "backtest_status": bt_status_obj,
        })

    cust_diag = build_customization_diagnostics(
        customizations=cust,
        waterfall_items=ml_waterfall_items,
        base_landing=base_landing_summary,
        final_landing=final_landing_summary,
        sym=sym,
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
                    "calculation_trace",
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
            "period_unit": period_unit,
            "forecast_period": p_spec.forecast_period,
            "model_tier": calibrator.calibration_tier,
            "historical_closed_deals": len(closed_deals),
            "overall_win_rate_pct": round(calibrator.overall_win_rate * 100.0, 1),
            "brier_score": calibrator.brier_score,
            "backtest_status": bt_status_obj,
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
            "exact_landing": final_landing_summary,
            "base_landing": base_landing_summary,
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
            **cust_diag,
        },
        "deal_ids": referenced_ids,
    }
