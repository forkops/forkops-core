"""Server-side Monthly & Quarterly Business Review engine for mbr_qbr@v1 (ForkOps 16 Phase 4)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from forkops_core.packages.engine_helpers import (
    collect_won_deals,
    float_opt,
    is_history_syncing,
    load_active_goals_for_period,
    load_engine_semantic_profile,
    project_engine_deals,
    to_date,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import DEFAULT_FY_START_MONTH
from forkops_core.time import DEFAULT_TZ as TZ

from ...human_forecast.engine import compute_human_forecast
from ...ml_forecast.engine import compute_ml_forecast
from ...play_calling.engine import compute_play_calling
from ...revenue_pulse.engine import formatters as fmt
from .analytics import (
    ZERO,
    _dec,
    _fmt_money,
    _index_history_by_deal,
    compute_exec_scorecard,
    compute_forward_outlook,
    compute_funnel_conversion,
    compute_rep_dispersion,
    compute_revenue_bridge,
    compute_segment_and_win_loss,
    resolve_review_period,
)
from .views import MBR_QBR_DEFAULT_CONFIG


def _load_stage_metadata(reader, state: Mapping[str, Any], selected_pipeline: str | None) -> tuple[dict[str, str], list[tuple[int, str]]]:
    stage_map: dict[str, str] = {}
    for key in ("hubspot.stages_map", "hubspot.history_stage_map"):
        raw = state.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    stage_map.update({str(k): str(v) for k, v in parsed.items()})
            except Exception:
                pass

    ordered_open: list[tuple[int, str]] = []
    seen: set[str] = set()
    try:
        for row in reader.rows("pipeline_stages"):
            if selected_pipeline and row.get("pipeline_id") and str(row["pipeline_id"]) != str(selected_pipeline):
                continue
            sid = str(row.get("stage_id") or "").strip()
            slabel = str(row.get("stage_label") or sid).strip()
            if sid and slabel:
                stage_map.setdefault(sid, slabel)
            if str(row.get("stage_class") or "open") == "open" and slabel.lower() not in seen:
                seen.add(slabel.lower())
                ordered_open.append((int(row.get("display_order") or len(ordered_open)), slabel))
    except Exception:
        pass

    ordered_open.sort(key=lambda x: (x[0], x[1].lower()))
    return stage_map, ordered_open


def _load_quotas_for_period(
    reader,
    *,
    period: str,
    row_scope: Mapping[str, str] | None,
) -> tuple[dict[str, Decimal], Decimal]:
    by_owner, team_total = load_active_goals_for_period(
        reader, period=period, row_scope=row_scope
    )
    return by_owner, (team_total if team_total is not None else ZERO)


def compute_mbr_qbr(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic Monthly / Quarterly Business Review engine."""
    cfg = {**MBR_QBR_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    currency_code = profile.get("currency_code")
    sym = fmt.currency_symbol(currency_code)

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    history_syncing = is_history_syncing(reader, state)
    selected_pipeline = cfg.get("pipeline") or profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    effective_as_of = as_of or ((params or {}).get("as_of") if isinstance(params, Mapping) else None)
    as_of_date = to_date(effective_as_of) or datetime.now(TZ).date()

    explicit_period = (
        str((params or {}).get("period") or (params or {}).get("quarter") or cfg.get("period") or "").strip() or None
    )
    review_cadence = str((params or {}).get("review_cadence") or cfg.get("review_cadence") or "qbr").strip().lower()
    period_mode = str((params or {}).get("period_mode") or cfg.get("period_mode") or "completed").strip().lower()

    window = resolve_review_period(
        as_of_date=as_of_date,
        review_cadence=review_cadence,
        period_mode=period_mode,
        explicit_period=explicit_period,
        fy_start_month=fy_start_month,
    )

    min_sample_size = max(5, int(float_opt(cfg.get("min_sample_size"), 5)))
    raw_dims = cfg.get("segment_dimensions")
    segment_dims = (
        [str(x).strip() for x in raw_dims if str(x).strip()]
        if isinstance(raw_dims, Sequence) and not isinstance(raw_dims, (str, bytes))
        else ["segment", "dealtype", "company_industry", "company_state_code"]
    )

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

    owner_labels: dict[str, str] = {}
    try:
        for r in reader.rows("reps"):
            em = str(r.get("email") or "").strip().lower()
            if em:
                owner_labels[em] = str(r.get("name") or em)
    except Exception:
        pass
    for d in deals:
        em = str(d.get("owner_email") or "").strip().lower()
        if em and em not in owner_labels:
            owner_labels[em] = str(d.get("owner_name") or em)

    companies_by_id: dict[str, Mapping[str, Any]] = {}
    try:
        for c in reader.rows("companies"):
            if c.get("hubspot_id"):
                companies_by_id[str(c["hubspot_id"])] = c
    except Exception:
        pass

    stage_map, ordered_stages = _load_stage_metadata(reader, state, selected_pipeline)
    try:
        history_rows = list(reader.deal_history_stream()) if hasattr(reader, "deal_history_stream") else list(reader.rows("deal_property_history"))
    except Exception:
        history_rows = []
    history_by_deal = _index_history_by_deal(history_rows, stage_map)

    # 1. Exact Decimal Revenue & Pipeline Bridge
    bridge_rows, bridge_buckets = compute_revenue_bridge(
        deals=deals,
        history_by_deal=history_by_deal,
        window=window,
    )

    # 2. Quotas & Rep Dispersion
    quotas_by_owner, period_quota = _load_quotas_for_period(reader, period=window.period, row_scope=row_scope)
    _, next_period_goal = _load_quotas_for_period(reader, period=window.next_period, row_scope=row_scope)

    rep_rows, dispersion_meta = compute_rep_dispersion(
        deals=deals,
        quotas_by_owner=quotas_by_owner,
        owner_labels=owner_labels,
        window=window,
    )

    # 3. Stage Funnel Conversion & Dwell
    funnel_rows = compute_funnel_conversion(
        deals=deals,
        history_by_deal=history_by_deal,
        ordered_stages=ordered_stages,
        window=window,
    )

    # 4. Segment & Win/Loss Mix Shifts
    segment_rows = compute_segment_and_win_loss(
        deals=deals,
        companies_by_id=companies_by_id,
        dimensions=segment_dims,
        window=window,
        min_sample_size=min_sample_size,
    )

    shared_sub_cfg: dict[str, Any] = {}
    if selected_pipeline:
        shared_sub_cfg["pipeline"] = selected_pipeline
    if cfg.get("exclude_deal_types") is not None:
        shared_sub_cfg["exclude_deal_types"] = cfg.get("exclude_deal_types")
    if cfg.get("min_deal_amount") is not None:
        shared_sub_cfg["min_deal_amount"] = cfg.get("min_deal_amount")

    # 5. Optional Longitudinal Forecast Accuracy Joins (ml_forecast@v1 -> human_forecast@v1)
    # Run ML once first so human_forecast and play_calling reuse canonical results without duplicate passes.
    # Never fabricates 0%: leaves None (cannot_compute) when history is absent!
    ml_res: Mapping[str, Any] | None = None
    prior_model_mape: float | None = None
    prior_model_bias: float | None = None
    try:
        ml_res = compute_ml_forecast(
            reader,
            config=shared_sub_cfg,
            row_scope=row_scope,
            as_of=as_of_date.isoformat(),
            sql_hook_results={"allowed_deal_ids": allowed_deal_ids} if allowed_deal_ids is not None else None,
        )
        ml_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (ml_res.get("outputs") or ())}
        bt_rows = [
            r for r in (ml_outs.get("model_backtest") or ())
            if r.get("error_pct") is not None and str(r.get("basis") or "") != "cannot_compute"
        ]
        target_bt = [r for r in bt_rows if str(r.get("quarter") or "") == window.period] or bt_rows
        if target_bt:
            prior_model_mape = round(sum(abs(float(r["error_pct"])) for r in target_bt) / len(target_bt), 1)
            prior_model_bias = round(sum(float(r["error_pct"]) for r in target_bt) / len(target_bt), 1)
        else:
            ml_sum = (ml_outs.get("forecast_summary") or [{}])[0]
            if ml_sum.get("backtest_mape_pct") is not None:
                prior_model_mape = float(ml_sum["backtest_mape_pct"])
            if ml_sum.get("backtest_bias_pct") is not None:
                prior_model_bias = float(ml_sum["backtest_bias_pct"])
    except Exception:
        ml_res = None
        prior_model_mape = None
        prior_model_bias = None

    hf_res: Mapping[str, Any] | None = None
    prior_human_mape: float | None = None
    prior_human_bias: float | None = None
    try:
        hf_res = compute_human_forecast(
            reader,
            config={**shared_sub_cfg, "program_slug": str(cfg.get("program_slug") or "default")},
            row_scope=row_scope,
            as_of=as_of_date.isoformat(),
            sql_hook_results={"allowed_deal_ids": allowed_deal_ids} if allowed_deal_ids is not None else None,
            precomputed_ml=ml_res if not row_scope else None,
        )
        hf_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (hf_res.get("outputs") or ())}
        hf_acc_rows = hf_outs.get("forecast_accuracy") or []
        period_acc = [
            r for r in hf_acc_rows
            if str(r.get("fiscal_period") or "") == window.period and r.get("abs_error_pct") is not None
        ]
        if period_acc:
            # Prefer depth-0 root rows if present
            root_acc = [r for r in period_acc if int(r.get("layer_depth") or 0) == 0] or period_acc
            prior_human_mape = round(sum(float(r["abs_error_pct"]) for r in root_acc) / len(root_acc), 1)
            biases = [float(r["signed_bias_pct"]) for r in root_acc if r.get("signed_bias_pct") is not None]
            if biases:
                prior_human_bias = round(sum(biases) / len(biases), 1)
        else:
            hf_sum = (hf_outs.get("rollup_summary") or [{}])[0]
            if hf_sum.get("overall_mape_pct") is not None:
                prior_human_mape = float(hf_sum["overall_mape_pct"])
            if hf_sum.get("overall_bias_pct") is not None:
                prior_human_bias = float(hf_sum["overall_bias_pct"])
    except Exception:
        hf_res = None
        prior_human_mape = None
        prior_human_bias = None

    # 6. Executive Scorecard
    scorecard = compute_exec_scorecard(
        deals=deals,
        window=window,
        quota=period_quota,
        ending_open_pipeline=bridge_buckets["ending_open"],
        prior_human_mape_pct=prior_human_mape,
        prior_human_bias_pct=prior_human_bias,
        prior_model_mape_pct=prior_model_mape,
        prior_model_bias_pct=prior_model_bias,
        dispersion_meta=dispersion_meta,
    )

    # 7. Forward Outlook (Next-Period Coverage + Top 5 Plays from play_calling@v1)
    top_plays: list[Mapping[str, Any]] = []
    if bool(cfg.get("include_play_outlook", True)):
        try:
            pc_res = compute_play_calling(
                reader,
                config={
                    **shared_sub_cfg,
                    "program_slug": str(cfg.get("program_slug") or "default"),
                    "min_sample_size": min_sample_size,
                    "segment_dimensions": segment_dims,
                },
                row_scope=row_scope,
                as_of=as_of_date.isoformat(),
                sql_hook_results={"allowed_deal_ids": allowed_deal_ids} if allowed_deal_ids is not None else None,
                precomputed_hf=hf_res,
            )
            pc_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (pc_res.get("outputs") or ())}
            top_plays = pc_outs.get("ranked_plays") or []
        except Exception:
            top_plays = []

    outlook_rows, outlook_meta = compute_forward_outlook(
        deals=deals,
        window=window,
        next_period_goal=next_period_goal,
        top_plays=top_plays,
    )

    # Deal IDs for Source Deals drawer (deals closed or open in review period)
    period_deal_ids = sorted({
        str(d["hubspot_id"])
        for d in deals
        if d.get("hubspot_id")
        and (cd := to_date(d.get("closedate"))) is not None
        and window.period_start <= cd <= window.period_end
    })

    empty_workspace = not deals
    overall_status = "cannot_compute" if empty_workspace else "ok"
    if empty_workspace:
        headline = (
            f"{window.cadence.upper()} {window.period}: "
            "No deals found in scope — connect or sync CRM deals to compute business review metrics."
        )
    else:
        att_txt = f" ({scorecard['attainment_pct']:.1f}% of {_fmt_money(period_quota, sym)} plan)" if scorecard["attainment_pct"] is not None else ""
        wr_txt = f" · Win rate {scorecard['win_rate_pct']:.1f}%" if scorecard["win_rate_pct"] is not None else ""
        headline = (
            f"{window.cadence.upper()} {window.period} ({scorecard['period_status']}): "
            f"{_fmt_money(_dec(scorecard['closed_won']), sym)} Closed Won{att_txt}{wr_txt} · "
            f"{_fmt_money(_dec(scorecard['pipeline_created']), sym)} created · "
            f"{window.next_period} open {_fmt_money(_dec(outlook_meta['next_open_pipeline']), sym)}"
        )

    outputs = [
        {
            "id": "exec_scorecard",
            "title": "Executive Business Review Scorecard",
            "columns": list(scorecard.keys()),
            "rows": [scorecard],
            "row_count": 1,
        },
        {
            "id": "revenue_bridge",
            "title": "Revenue & Pipeline Bridge",
            "columns": ["step_id", "step", "amount", "gross_amount", "deal_count", "step_type"],
            "rows": bridge_rows,
            "row_count": len(bridge_rows),
        },
        {
            "id": "funnel_conversion",
            "title": "Stage Funnel Conversion & Dwell",
            "columns": [
                "stage_order", "stage_label", "deals_entered", "prior_deals_entered",
                "stage_to_next_pct", "prior_stage_to_next_pct", "conversion_delta_pts",
                "cumulative_win_rate_pct", "median_dwell_days", "prior_median_dwell_days", "dwell_delta_days",
            ],
            "rows": funnel_rows,
            "row_count": len(funnel_rows),
        },
        {
            "id": "segment_and_win_loss",
            "title": "Segment & Win/Loss Mix Analysis",
            "columns": [
                "dimension", "bucket", "closed_won", "closed_deals", "won_deals",
                "win_rate_pct", "prior_win_rate_pct", "win_rate_delta_pts",
                "avg_acv", "median_cycle_days", "bookings_share_pct", "deal_count_share_pct",
                "prior_bookings_share_pct", "share_shift_pts", "low_sample",
            ],
            "rows": segment_rows,
            "row_count": len(segment_rows),
        },
        {
            "id": "rep_dispersion",
            "title": "Rep Attainment Dispersion",
            "columns": [
                "owner_name", "owner_email", "closed_won", "quota", "attainment_pct",
                "attainment_band", "closed_won_deals", "win_rate_pct", "avg_acv",
                "median_cycle_days", "bookings_share_pct",
            ],
            "rows": rep_rows,
            "row_count": len(rep_rows),
        },
        {
            "id": "forward_outlook",
            "title": "Next-Period Outlook & Top Plays",
            "columns": [
                "item_type", "next_period", "open_pipeline", "open_deals", "next_period_goal",
                "coverage_multiple", "play_id", "severity", "category", "dollar_impact",
                "headline", "recommended_action",
            ],
            "rows": outlook_rows,
            "row_count": len(outlook_rows),
        },
    ]

    return {
        "status": overall_status,
        "headline": headline,
        "as_of": as_of_date.isoformat(),
        "fiscal_period": window.period,
        "outputs": outputs,
        "diagnostics": {
            "status": overall_status,
            "history_syncing": history_syncing,
            "empty_workspace": empty_workspace,
            "review_cadence": window.cadence,
            "period": window.period,
            "period_start": window.period_start.isoformat(),
            "period_end": window.period_end.isoformat(),
            "effective_end": window.effective_end.isoformat(),
            "is_in_flight": window.is_in_flight,
            "prior_period": window.prior_period,
            "yoy_period": window.yoy_period,
            "next_period": window.next_period,
            "fiscal_year_start_month": fy_start_month,
            "revenue_field": rev_field,
            "currency_code": currency_code or "USD",
            "dispersion": dispersion_meta,
            "outlook": outlook_meta,
            "human_accuracy_status": scorecard["human_accuracy_status"],
            "model_accuracy_status": scorecard["model_accuracy_status"],
            "bridge_reconciled": True,
            "won_deals": collect_won_deals(
                deals,
                owner_labels=owner_labels,
                start_date=window.period_start,
                end_date=window.effective_end,
            ),
            "applied_config": cfg,
        },
        "deal_ids": period_deal_ids,
    }
