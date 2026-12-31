"""Server-side unified Sales Forecast engine for sales_forecast@v1."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from forkops_core.packages.engine_helpers import (
    filter_deal_for_engine,
    float_opt,
    is_history_syncing,
    load_engine_semantic_profile,
    stage_class,
    to_date,
    workspace_timezone,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    normalize_period_unit,
    period_bounds,
    resolve_period_spec,
    resolve_zone,
    use_workspace_timezone,
)

from ._history import _index_history_by_deal
from ._signals import compute_call_signals, resolve_adaptive_deal_floor
from .backtest import build_backtest_status
from .hierarchy import expand_row_scope_for_hierarchy
from .human import (
    _load_forecast_store_data,
    _load_root_submission_history,
    _resolve_actor_role,
    compute_human_forecast,
)
from .ml import compute_ml_forecast
from .orchestrator import (
    _dec,
    _fmt_money,
    build_agenda_queue,
    build_call_decisions_ledger,
    build_deal_inspection_docket,
    build_prior_trajectory,
    build_trailing_accuracy_panel,
    build_trajectory_steps,
    build_weekly_trajectory,
    compute_call_movement,
    resolve_movement_window,
)
from .steps import (
    ZERO,
    BoundSlot,
    apply_amount_step,
    apply_scope_step,
    build_customization_diagnostics,
    currency_symbol,
    extract_forecast_customizations,
    order_deal_trace,
    project_deals_for_forecast,
)
from .views import SALES_FORECAST_DEFAULT_CONFIG


def _load_stage_map(reader, state: Mapping[str, Any], selected_pipeline: str | None) -> dict[str, str]:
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
    try:
        for row in reader.rows("pipeline_stages"):
            if selected_pipeline and row.get("pipeline_id") and str(row["pipeline_id"]) != str(selected_pipeline):
                continue
            sid = str(row.get("stage_id") or "").strip()
            slabel = str(row.get("stage_label") or sid).strip()
            if sid and slabel:
                stage_map.setdefault(sid, slabel)
    except Exception:
        pass
    return stage_map


def compute_sales_forecast(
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
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Unified Sales Forecast engine joining Human Roll-Up, Empirical Bayes Model, Movement & Inspection."""
    cache_cm = reader.cached_reads() if hasattr(reader, "cached_reads") else nullcontext()
    with cache_cm:
        ws_tz = workspace_timezone(reader)
        with use_workspace_timezone(ws_tz):
            return _compute_sales_forecast_inner(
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
                slot_executor=slot_executor,
            )


def _compute_sales_forecast_inner(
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
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    cfg = {**SALES_FORECAST_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    currency_code = profile.get("currency_code")
    sym = currency_symbol(currency_code)

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    portal_id = str(state.get("hubspot.portal_id") or "").strip()
    actor_role, is_owner = _resolve_actor_role(reader)
    history_syncing = is_history_syncing(reader, state)
    selected_pipeline = cfg.get("pipeline") or profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    effective_as_of = as_of or ((params or {}).get("as_of") if isinstance(params, Mapping) else None)
    as_of_date = to_date(effective_as_of, tz_name=ws_tz) or datetime.now(resolve_zone(ws_tz)).date()
    as_of_iso = as_of_date.isoformat()

    requested_period = str((params or {}).get("period") or (params or {}).get("quarter") or cfg.get("fiscal_period") or "").strip()
    requested_cycle_key = str((params or {}).get("cycle_key") or "").strip() or None
    configured_unit = normalize_period_unit(cfg.get("forecast_period"), default="quarter")
    p_spec = resolve_period_spec(
        requested_period or None,
        as_of_date=as_of_date,
        unit=configured_unit,
        fy_start_month=fy_start_month,
    )
    fiscal_period = p_spec.label
    period_unit = p_spec.unit
    forecast_period = p_spec.forecast_period
    q_start, q_end = p_spec.start, p_spec.end

    program_slug = str(cfg.get("program_slug") or "default").strip().lower()
    primary_cat = str(cfg.get("primary_call_category") or "most_likely").strip().lower()
    if primary_cat not in {"commit", "most_likely", "best_case"}:
        primary_cat = "most_likely"
    movement_mode = str(cfg.get("movement_window_mode") or "since_last_locked_cycle").strip().lower()
    max_docket = max(1, int(float_opt(cfg.get("max_docket_deals"), 25)))
    raw_min_docket = cfg.get("min_docket_deal_amount")
    include_mbr = bool(cfg.get("include_mbr_context", True))

    raw_weights = cfg.get("agenda_weights")
    agenda_weights = {
        **SALES_FORECAST_DEFAULT_CONFIG["agenda_weights"],
        **(dict(raw_weights) if isinstance(raw_weights, Mapping) else {}),
    }

    raw_allowed_ids = None
    if isinstance(sql_hook_results, Mapping):
        raw_allowed_ids = sql_hook_results.get("allowed_deal_ids")
        if raw_allowed_ids is None:
            raw_allowed_ids = sql_hook_results.get("deal_filter_ids")
    allowed_deal_ids = frozenset(str(x) for x in raw_allowed_ids) if raw_allowed_ids is not None else None

    raw_custom_play_rows = None
    if isinstance(sql_hook_results, Mapping):
        raw_custom_play_rows = sql_hook_results.get("custom_play_rows")
        if raw_custom_play_rows is None:
            raw_custom_play_rows = sql_hook_results.get("custom_plays")

    deal_hook_results: dict[str, Any] = {}
    if allowed_deal_ids is not None:
        deal_hook_results["allowed_deal_ids"] = allowed_deal_ids
    sub_hook_results = deal_hook_results or None

    pc_hook_results: dict[str, Any] = dict(deal_hook_results)
    if raw_custom_play_rows is not None:
        pc_hook_results["custom_play_rows"] = raw_custom_play_rows
    pc_sub_hook_results = pc_hook_results or None

    shared_filter_cfg: dict[str, Any] = {}
    if selected_pipeline:
        shared_filter_cfg["pipeline"] = selected_pipeline
    if cfg.get("exclude_deal_types") is not None:
        shared_filter_cfg["exclude_deal_types"] = cfg.get("exclude_deal_types")
    if cfg.get("min_deal_amount") is not None:
        shared_filter_cfg["min_deal_amount"] = cfg.get("min_deal_amount")
    if cfg.get("deal_filter_query") is not None:
        shared_filter_cfg["deal_filter_query"] = cfg.get("deal_filter_query")

    # Load forecast store up front so manager Viewer row_scope expands strictly to their subtree's deals
    raw_prog, raw_nodes, raw_cycles, raw_subs = _load_forecast_store_data(reader, program_slug=program_slug)
    node_id_to_key = {str(n.get("node_id") or ""): str(n.get("node_key") or "") for n in raw_nodes}
    prepared_nodes = [
        {
            **n,
            "parent_key": n.get("parent_key") or (node_id_to_key.get(str(n["parent_node_id"])) if n.get("parent_node_id") else None),
        }
        for n in raw_nodes
    ]
    effective_deal_scope: Mapping[str, Any] | None = (
        expand_row_scope_for_hierarchy(prepared_nodes, row_scope) if prepared_nodes else row_scope
    )

    # Resolve MECE 6+1 customizations (YAML rules + Workspace Rulebook + SQL slots) ONCE for the entire run
    customizations = extract_forecast_customizations(
        reader,
        config=cfg,
        profile=profile,
        as_of_date=as_of_date,
        rules=rules,
        slots=slots,
        slot_results=slot_results,
        sql_hook_results=sql_hook_results,
        rulebook=rulebook,
        is_owner=is_owner,
    )

    # 1. Run canonical sub-engines over the exact same snapshot, customizations & Viewer row_scope!
    ml_cfg: dict[str, Any] = dict(shared_filter_cfg)
    for k in (
        "forecast_period",
        "slip_discount_pct",
        "win_rate_multiplier",
        "min_stage_sample",
        "lookback_days",
        "include_create_and_close",
        "current_quarter_only",
        "stage_prior_strength",
        "slip_prior_strength",
        "past_due_factor",
        "stagnation_multiplier",
        "stagnation_penalty",
        "concentration_threshold_pct",
        "backtest_quarters",
    ):
        if k in cfg and cfg[k] is not None:
            ml_cfg[k] = cfg[k]
    if "concentration_threshold_pct" not in ml_cfg and cfg.get("concentration_pct") is not None:
        ml_cfg["concentration_threshold_pct"] = cfg["concentration_pct"]

    ml_step_collector: dict[str, Any] = {}
    ml_res = compute_ml_forecast(
        reader,
        config=ml_cfg,
        params={"period": fiscal_period},
        row_scope=effective_deal_scope,
        as_of=as_of_iso,
        sql_hook_results=sub_hook_results,
        customizations=customizations,
        slot_executor=slot_executor,
        step_collector=ml_step_collector,
    )
    ml_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (ml_res.get("outputs") or ())}
    ml_summary = (ml_outs.get("forecast_summary") or [{}])[0]
    ml_deal_preds = ml_outs.get("deal_predictions") or []
    ml_backtest = ml_outs.get("model_backtest") or []

    hf_cfg: dict[str, Any] = {
        **shared_filter_cfg,
        "program_slug": program_slug,
        "primary_call_category": primary_cat,
    }
    for k in (
        "forecast_period",
        "variance_gap_threshold_pct",
        "cadence",
        "final_due_weekday",
        "final_due_time_local",
        "default_layer_offset_hours",
        "business_days_only",
        "slip_discount_pct",
        "win_rate_multiplier",
        "min_stage_sample",
        "lookback_days",
        "include_create_and_close",
        "current_quarter_only",
        "stage_prior_strength",
        "slip_prior_strength",
        "past_due_factor",
        "stagnation_multiplier",
        "stagnation_penalty",
        "concentration_threshold_pct",
        "backtest_quarters",
    ):
        if k in cfg and cfg[k] is not None:
            hf_cfg[k] = cfg[k]
    if "concentration_threshold_pct" not in hf_cfg and cfg.get("concentration_pct") is not None:
        hf_cfg["concentration_threshold_pct"] = cfg["concentration_pct"]
    hf_params: dict[str, Any] = {"fiscal_period": fiscal_period}
    if requested_cycle_key:
        hf_params["cycle_key"] = requested_cycle_key

    hf_step_collector: dict[str, Any] = {}
    hf_res = compute_human_forecast(
        reader,
        config=hf_cfg,
        params=hf_params,
        row_scope=row_scope,
        as_of=as_of_iso,
        sql_hook_results=sub_hook_results,
        precomputed_ml=ml_res,
        precomputed_store=(raw_prog, raw_nodes, raw_cycles, raw_subs),
        customizations=customizations,
        step_collector=hf_step_collector,
    )
    hf_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (hf_res.get("outputs") or ())}
    hf_summary = (hf_outs.get("rollup_summary") or [{}])[0]
    hf_hierarchy = hf_outs.get("hierarchy_rollup") or []
    hf_hvm = hf_outs.get("human_vs_model") or []
    hf_accuracy = hf_outs.get("forecast_accuracy") or []

    pc_cfg: dict[str, Any] = {
        **shared_filter_cfg,
        "program_slug": program_slug,
        "primary_call_category": primary_cat,
    }
    for k in (
        "forecast_period",
        "min_play_deal_amount",
        "stagnation_multiplier",
        "stagnation_days",
        "min_push_count",
        "model_gap_pct",
        "concentration_pct",
        "target_q_plus_1_coverage",
        "min_sample_size",
        "coaching_win_rate_gap_pts",
        "coaching_cycle_multiplier",
        "segment_dimensions",
        "enabled_detectors",
        "custom_play_queries",
        "slip_discount_pct",
        "win_rate_multiplier",
        "stagnation_penalty",
        "past_due_factor",
        "include_create_and_close",
        "current_quarter_only",
    ):
        if k in cfg and cfg[k] is not None:
            pc_cfg[k] = cfg[k]

    sig_step_collector: dict[str, Any] = {}
    sig_res = compute_call_signals(
        reader,
        config=pc_cfg,
        params={"period": fiscal_period},
        row_scope=effective_deal_scope,
        as_of=as_of_iso,
        sql_hook_results=pc_sub_hook_results,
        precomputed_hf=hf_res,
        customizations=customizations,
        effective_category_by_id=hf_step_collector.get("effective_category_by_id"),
        probs_by_id=ml_step_collector.get("probs_by_id"),
        step_collector=sig_step_collector,
    )
    pc_summary = sig_res["summary"]
    pc_ranked = sig_res["ranked_plays"]
    pc_deals = sig_res["play_deals"]
    pc_rep_matrix = sig_res["rep_play_matrix"]

    # 2. Load scoped deals, apply shared Steps 1 & 2 (`scope`, `amount`), history, and forecast store records
    companies_by_id: dict[str, Mapping[str, Any]] = {}
    if customizations.has_customizations:
        try:
            for c in reader.rows("companies"):
                if c.get("hubspot_id"):
                    companies_by_id[str(c["hubspot_id"])] = c
        except Exception:
            pass
    raw_deals_all = list(reader.rows("deals"))
    baseline_deals = project_deals_for_forecast(
        raw_deals_all,
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config=cfg,
        row_scope=effective_deal_scope,
        allowed_deal_ids=None,
    )
    raw_for_scope = (
        project_deals_for_forecast(
            raw_deals_all,
            reader=reader,
            profile=profile,
            selected_pipeline=None,
            config={},
            row_scope=effective_deal_scope,
            allowed_deal_ids=None,
        )
        if (customizations.slot_for_step("scope") or customizations.rules_for_step("scope"))
        else baseline_deals
    )
    scope_res_main = apply_scope_step(
        raw_tenant_deals=raw_for_scope,
        baseline_deals=baseline_deals,
        customizations=customizations,
        companies_by_id=companies_by_id,
        row_scope=effective_deal_scope,
        selected_pipeline=selected_pipeline,
        as_of_date=as_of_date,
    )
    amt_res_main = apply_amount_step(
        scope_res_main.scoped_deals,
        customizations=customizations,
        companies_by_id=companies_by_id,
        as_of_date=as_of_date,
        q_end=q_end,
        current_quarter_only=bool(cfg.get("current_quarter_only", True)),
    )
    deals = amt_res_main.deals

    # Merge compact per-deal calculation_trace across Steps 2 (`amount`), 3 (`forecast_category`), 5 (`win_probability`)
    merged_deal_traces: dict[str, list[dict[str, Any]]] = {}
    ml_traces: Mapping[str, list[dict[str, Any]]] = ml_step_collector.get("trace_by_deal") or {}
    cat_traces: Mapping[str, list[dict[str, Any]]] = hf_step_collector.get("category_traces") or {}
    for hid in set(ml_traces.keys()) | set(cat_traces.keys()):
        combined = [*(ml_traces.get(hid) or ()), *(cat_traces.get(hid) or ())]
        if combined:
            merged_deal_traces[hid] = order_deal_trace(combined)

    effective_categories: Mapping[str, str] = hf_step_collector.get("effective_category_by_id") or {}
    custom_risk_flags_by_deal: Mapping[str, list[dict[str, Any]]] = sig_step_collector.get("custom_risk_flags_by_deal") or {}

    # Propagate merged traces & custom risk flags onto ml_deal_predictions dataset rows
    enriched_ml_preds: list[dict[str, Any]] = []
    for pred in ml_deal_preds:
        hid = str(pred.get("hubspot_id") or "")
        row_copy = dict(pred)
        row_copy["calculation_trace"] = merged_deal_traces.get(hid, [])
        if hid in effective_categories:
            row_copy["hubspot_category"] = effective_categories[hid]
        if hid in custom_risk_flags_by_deal and custom_risk_flags_by_deal[hid]:
            row_copy["custom_risk_flags"] = list(custom_risk_flags_by_deal[hid])
        enriched_ml_preds.append(row_copy)
    ml_deal_preds = enriched_ml_preds
    qtd_win_rate_pct: float | None = None
    if include_mbr:
        effective_end = min(as_of_date, q_end)
        qtd_won = sum(
            1
            for d in deals
            if stage_class(d.get("dealstage")) == "closed_won"
            and (cd := to_date(d.get("closedate"))) is not None
            and q_start <= cd <= effective_end
        )
        qtd_lost = sum(
            1
            for d in deals
            if stage_class(d.get("dealstage")) == "closed_lost"
            and (cd := to_date(d.get("closedate"))) is not None
            and q_start <= cd <= effective_end
        )
        if qtd_won + qtd_lost > 0:
            qtd_win_rate_pct = float(
                ((Decimal(qtd_won) / Decimal(qtd_won + qtd_lost)) * Decimal("100")).quantize(
                    Decimal("0.1"), rounding=ROUND_HALF_UP
                )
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

    stage_map = _load_stage_map(reader, state, selected_pipeline)
    try:
        history_rows = list(reader.deal_history_stream()) if hasattr(reader, "deal_history_stream") else list(reader.rows("deal_property_history"))
    except Exception:
        history_rows = []
    history_by_deal = _index_history_by_deal(history_rows, stage_map)

    enriched_subs = [
        {**s, "node_key": str(s.get("node_key") or "") or node_id_to_key.get(str(s.get("node_id") or ""), "")}
        for s in raw_subs
    ]

    active_cycle_key = str(hf_summary.get("cycle_key") or "")
    active_cycle_id = next(
        (
            str(c.get("cycle_id") or "")
            for c in raw_cycles
            if str(c.get("fiscal_period") or "") == fiscal_period
            and str(c.get("cycle_key") or "") == active_cycle_key
        ),
        "",
    )
    current_cycle_subs = [
        s for s in enriched_subs
        if active_cycle_id and str(s.get("cycle_id") or "") == active_cycle_id and s.get("is_current", True)
    ]

    visible_node_keys = {str(r.get("node_key") or "") for r in hf_hierarchy}
    node_display_by_key = {str(r.get("node_key") or ""): str(r.get("display_name") or r.get("node_key") or "").strip() for r in hf_hierarchy}
    min_depth = min((int(r.get("layer_depth") or 0) for r in hf_hierarchy), default=0)
    root_node_keys = {str(r.get("node_key") or "") for r in hf_hierarchy if int(r.get("layer_depth") or 0) == min_depth}

    # 3. Compute exact What-Moved bridge since prior locked cycle (or trailing 7d)
    #    Prefer bitemporal deal_versions_as_of when available so mid-week deleted deals reconcile cleanly.
    start_deals_pit: list[dict[str, Any]] | None = None
    end_deals_pit: list[dict[str, Any]] | None = None
    if hasattr(reader, "has_deal_versions") and reader.has_deal_versions():
        win_start, _, _ = resolve_movement_window(
            fiscal_period=fiscal_period,
            as_of_date=as_of_date,
            cycles=raw_cycles,
            movement_window_mode=movement_mode,
        )
        earliest_dv = reader.earliest_deal_version_at() if hasattr(reader, "earliest_deal_version_at") else None
        start_cutoff = datetime.combine(win_start, time.max, tzinfo=UTC)
        end_cutoff = datetime.combine(as_of_date, time.max, tzinfo=UTC)
        if earliest_dv is None or earliest_dv <= start_cutoff:
            raw_start_pit = reader.deal_versions_as_of(start_cutoff, include_deleted=False)
            raw_end_pit = reader.deal_versions_as_of(end_cutoff, include_deleted=False)
            start_deals_pit = [
                dict(d)
                for d in raw_start_pit
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=cfg,
                    row_scope=effective_deal_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]
            end_deals_pit = [
                dict(d)
                for d in raw_end_pit
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=cfg,
                    row_scope=effective_deal_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]

    movement_rows, per_deal_movement, movement_meta = compute_call_movement(
        deals=deals,
        history_by_deal=history_by_deal,
        fiscal_period=fiscal_period,
        as_of_date=as_of_date,
        cycles=raw_cycles,
        movement_window_mode=movement_mode,
        fy_start_month=fy_start_month,
        sym=sym,
        start_deals_pit=start_deals_pit,
        end_deals_pit=end_deals_pit,
    )

    # 4. Call Decisions Ledger (live verdicts, overrides, committed actions)
    decisions_ledger, verdicts_by_deal = build_call_decisions_ledger(
        current_cycle_submissions=current_cycle_subs,
        visible_node_keys=visible_node_keys,
        node_display_by_key=node_display_by_key,
        primary_call_category=str(hf_summary.get("primary_call_category") or primary_cat),
    )

    # 5. Prioritized Agenda Queue
    agenda_queue = build_agenda_queue(
        hierarchy_rows=hf_hierarchy,
        human_vs_model_rows=hf_hvm,
        rep_play_matrix=pc_rep_matrix,
        ranked_plays=pc_ranked,
        agenda_weights=agenda_weights,
        sym=sym,
    )

    # 6. Deal Inspection Docket (adaptive SMB deal floor when min_docket_deal_amount is unset)
    open_in_q_deals = [
        d for d in deals
        if stage_class(d.get("dealstage")) == "open"
        and ((cd := to_date(d.get("closedate"))) is None or cd <= q_end)
    ]
    min_docket_amt = resolve_adaptive_deal_floor(open_in_q_deals, raw_min_docket)
    docket = build_deal_inspection_docket(
        open_in_q_deals=open_in_q_deals,
        ml_deal_predictions=ml_deal_preds,
        play_deals=pc_deals,
        ranked_plays=pc_ranked,
        per_deal_movement=per_deal_movement,
        verdicts_by_deal=verdicts_by_deal,
        owner_labels=owner_labels,
        min_docket_deal_amount=min_docket_amt,
        max_docket_deals=max_docket,
        portal_id=portal_id,
        deal_traces=merged_deal_traces,
        effective_categories=effective_categories,
        custom_risk_flags_by_deal=custom_risk_flags_by_deal,
    )

    # 7. Trailing Accuracy & Weekly Call Stability Panel
    trailing_panel = build_trailing_accuracy_panel(
        cycles=raw_cycles,
        submissions=enriched_subs,
        root_node_keys=root_node_keys,
        fiscal_period=fiscal_period,
        human_accuracy_rows=hf_accuracy,
        human_summary=hf_summary,
        ml_summary=ml_summary,
        ml_backtest=ml_backtest,
        is_org_scope=not bool(row_scope),
    )

    # 8. Executive 1-Row Call Brief (exact reconciliation across all sub-engines!)
    hf_diag = hf_res.get("diagnostics") if isinstance(hf_res.get("diagnostics"), Mapping) else {}
    call_brief = {
        "program_slug": program_slug,
        "cycle_id": active_cycle_id or None,
        "fiscal_period": fiscal_period,
        "period_unit": period_unit,
        "forecast_period": forecast_period,
        "cycle_key": active_cycle_key,
        "cycle_label": str(hf_summary.get("cycle_label") or active_cycle_key),
        "cycle_week_index": hf_summary.get("cycle_week_index"),
        "cycle_status": str(hf_summary.get("cycle_status") or "open"),
        "final_due_at": hf_summary.get("final_due_at"),
        "timezone": hf_summary.get("timezone") or hf_diag.get("timezone") or ws_tz,
        "primary_call_category": hf_summary.get("primary_call_category") or primary_cat,
        "day_of_quarter": hf_summary.get("day_of_quarter") or hf_diag.get("day_of_quarter"),
        "total_days_in_quarter": hf_summary.get("total_days_in_quarter") or hf_diag.get("total_days_in_quarter"),
        "actor_scope_tier": hf_summary.get("actor_scope_tier") or hf_diag.get("actor_scope_tier") or ("rep" if row_scope else "org"),
        "actor_node_key": hf_summary.get("actor_node_key") or hf_diag.get("actor_node_key"),
        "closed_won_qtd": hf_summary.get("closed_won_qtd", 0.0),
        "quota": hf_summary.get("quota"),
        "goal_basis": hf_summary.get("goal_basis"),
        "manager_rollup_total": hf_summary.get("manager_rollup_total"),
        "raw_rep_quota_total": hf_summary.get("raw_rep_quota_total"),
        "org_buffer": hf_summary.get("org_buffer"),
        "org_buffer_pct": hf_summary.get("org_buffer_pct"),
        "human_call": hf_summary.get("headline_call", 0.0),
        "human_commit": hf_summary.get("commit_amount", 0.0),
        "human_best_case": hf_summary.get("best_case_amount", 0.0),
        "model_p50": hf_summary.get("model_p50") if hf_summary.get("model_p50") is not None else ml_summary.get("p50_landing"),
        "model_p10": hf_summary.get("model_p10") if hf_summary.get("model_p10") is not None else ml_summary.get("p10_landing"),
        "model_median": hf_summary.get("model_median") if hf_summary.get("model_median") is not None else ml_summary.get("median_landing"),
        "model_p90": hf_summary.get("model_p90") if hf_summary.get("model_p90") is not None else ml_summary.get("p90_landing"),
        "top_deal_share_pct": hf_summary.get("top_deal_share_pct") if hf_summary.get("top_deal_share_pct") is not None else ml_summary.get("top_deal_share_pct"),
        "open_deal_count": hf_summary.get("open_deal_count") if hf_summary.get("open_deal_count") is not None else ml_summary.get("open_deal_count"),
        "range_shape": hf_summary.get("range_shape") or ml_summary.get("range_shape"),
        "model_composite_p50": ml_summary.get("composite_p50"),
        "model_composite_p10": ml_summary.get("composite_p10"),
        "model_composite_p90": ml_summary.get("composite_p90"),
        "model_create_and_close_est": ml_summary.get("create_and_close_est"),
        "model_open_pipeline": ml_summary.get("open_pipeline"),
        "model_weighted_open": ml_summary.get("weighted_open_forecast"),
        "model_pacing_run_rate_est": ml_summary.get("pacing_run_rate_est"),
        "model_tier": ml_summary.get("model_tier"),
        "brier_score": ml_summary.get("brier_score"),
        "overall_win_rate_pct": ml_summary.get("overall_win_rate_pct"),
        "human_vs_model_delta": hf_summary.get("vs_model_delta"),
        "human_vs_quota_gap": hf_summary.get("gap_to_quota"),
        "wow_call_delta": hf_summary.get("wow_delta"),
        "submitted_nodes": int(hf_summary.get("submitted_nodes") or 0),
        "total_nodes": int(hf_summary.get("total_nodes") or 0),
        "overdue_nodes": int(hf_summary.get("overdue_nodes") or 0),
        "stale_nodes": int(hf_summary.get("stale_nodes") or 0),
        "dollars_at_risk": pc_summary.get("dollars_at_risk", 0.0),
        "active_play_count": int(pc_summary.get("active_play_count") or 0),
        "top_play_headline": str(pc_summary.get("top_play_headline") or "No active risk plays."),
        "movement_window_label": movement_meta["window_label"],
        "net_pipeline_movement": movement_meta["net_open_change"],
        "qtd_win_rate_pct": qtd_win_rate_pct,
        "overall_human_mape_pct": hf_summary.get("overall_mape_pct"),
        "overall_model_mape_pct": ml_summary.get("backtest_mape_pct"),
    }

    live_open_pipeline = sum((_dec(d.get("amount")) for d in open_in_q_deals), Decimal("0"))
    node_meta_by_key = {
        str(r.get("node_key") or ""): {
            "layer_depth": int(r.get("layer_depth") or 0),
            "layer_label": str(r.get("layer_label") or ""),
        }
        for r in hf_hierarchy
    }
    has_dv = hasattr(reader, "has_deal_versions") and reader.has_deal_versions()
    earliest_dv_traj = reader.earliest_deal_version_at() if (has_dv and hasattr(reader, "earliest_deal_version_at")) else None

    def _pit_metrics(as_of_ts: datetime, fp_target: str) -> tuple[Decimal, Decimal] | None:
        if not has_dv or (earliest_dv_traj is not None and earliest_dv_traj > as_of_ts):
            return None
        try:
            raw_pit = reader.deal_versions_as_of(as_of_ts, include_deleted=False)
            fp_start, fp_end = period_bounds(fp_target, fy_start_month=fy_start_month)
            won_t = Decimal("0")
            open_t = Decimal("0")
            for d in raw_pit:
                if not filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=cfg,
                    row_scope=effective_deal_scope,
                    allowed_deal_ids=allowed_deal_ids,
                ):
                    continue
                sc_t = stage_class(d.get("dealstage"))
                cd_t = to_date(d.get("closedate"))
                if sc_t == "closed_won" and cd_t is not None and fp_start <= cd_t <= fp_end:
                    won_t += _dec(d.get("amount"))
                elif sc_t == "open" and (cd_t is None or cd_t <= fp_end):
                    open_t += _dec(d.get("amount"))
            return won_t, open_t
        except Exception:
            return None

    tz_obj = resolve_zone(call_brief["timezone"])
    weekly_trajectory, prior_same_week = build_weekly_trajectory(
        cycles=raw_cycles,
        submissions=enriched_subs,
        root_node_keys=root_node_keys,
        visible_node_keys=visible_node_keys,
        node_display_by_key=node_display_by_key,
        node_meta_by_key=node_meta_by_key,
        fiscal_period=fiscal_period,
        fy_start_month=fy_start_month,
        active_cycle_key=active_cycle_key,
        call_brief=call_brief,
        live_open_pipeline=live_open_pipeline,
        is_org_scope=not bool(row_scope),
        tz=tz_obj,
        primary_call_category=str(call_brief["primary_call_category"] or primary_cat),
        pit_metrics_fn=_pit_metrics if has_dv else None,
        as_of_date=as_of_date,
    )
    q_cycle_ids = {
        str(c.get("cycle_id") or "")
        for c in raw_cycles
        if str(c.get("fiscal_period") or "") == fiscal_period and c.get("cycle_id")
    }
    root_sub_hist = _load_root_submission_history(
        reader,
        program_id=raw_prog.get("program_id") if isinstance(raw_prog, Mapping) else None,
        cycle_ids=q_cycle_ids,
        root_node_keys=root_node_keys,
    )
    won_steps, call_steps = build_trajectory_steps(
        deals=deals,
        weeks=weekly_trajectory,
        cycles=raw_cycles,
        root_submission_history=root_sub_hist,
        root_node_keys=root_node_keys,
        fiscal_period=fiscal_period,
        q_start=q_start,
        q_end=q_end,
        as_of_date=as_of_date,
        tz=tz_obj,
        tz_name=str(call_brief["timezone"] or ""),
        primary_call_category=str(call_brief["primary_call_category"] or primary_cat),
    )
    prior_trajectory = build_prior_trajectory(
        deals=deals,
        cycles=raw_cycles,
        submissions=enriched_subs,
        root_node_keys=root_node_keys,
        fiscal_period=fiscal_period,
        fy_start_month=fy_start_month,
        is_org_scope=not bool(row_scope),
        tz=tz_obj,
        tz_name=str(call_brief["timezone"] or ""),
        primary_call_category=str(call_brief["primary_call_category"] or primary_cat),
    )

    h_call = _dec(call_brief["human_call"])
    empty_workspace = bool(hf_diag.get("empty_workspace")) and len(docket) == 0
    if empty_workspace:
        headline = (
            f"Cannot compute Sales Forecast ({fiscal_period} · {call_brief['cycle_label']}): "
            "no scoped deals or forecast submissions found."
        )
    elif call_brief["model_p50"] is not None:
        m_p50 = _dec(call_brief["model_p50"])
        vs_mod = call_brief["human_vs_model_delta"] or 0.0
        vs_sign = "+" if vs_mod >= 0 else "-"
        headline = (
            f"Sales Forecast ({fiscal_period} · {call_brief['cycle_label']}): "
            f"Call {_fmt_money(h_call, sym)} vs Model P50 {_fmt_money(m_p50, sym)} ({vs_sign}{_fmt_money(abs(vs_mod), sym)}) · "
            f"{call_brief['submitted_nodes']}/{call_brief['total_nodes']} submitted"
            + (f" ({call_brief['overdue_nodes']} overdue)" if call_brief["overdue_nodes"] else "")
            + (f" ({call_brief['stale_nodes']} stale)" if call_brief["stale_nodes"] else "")
            + f" · {_fmt_money(_dec(call_brief['dollars_at_risk']), sym)} at risk · "
            f"{len(docket)} deals on docket."
        )
    else:
        headline = (
            f"Sales Forecast ({fiscal_period} · {call_brief['cycle_label']}): "
            f"Call {_fmt_money(h_call, sym)} · Model P50 cannot_compute · "
            f"{call_brief['submitted_nodes']}/{call_brief['total_nodes']} submitted"
            + (f" ({call_brief['overdue_nodes']} overdue)" if call_brief["overdue_nodes"] else "")
            + (f" ({call_brief['stale_nodes']} stale)" if call_brief["stale_nodes"] else "")
            + f" · {_fmt_money(_dec(call_brief['dollars_at_risk']), sym)} at risk · "
            f"{len(docket)} deals on docket."
        )

    deal_ids = sorted({str(r["hubspot_id"]) for r in docket if str(r.get("hubspot_id") or "")})

    outputs = [
        {
            "id": "call_brief",
            "title": "Sales Forecast Brief",
            "columns": list(call_brief.keys()),
            "rows": [call_brief],
            "row_count": 1,
        },
        {
            "id": "agenda_queue",
            "title": "Team Roll-Up & Prioritized Agenda",
            "columns": [
                "priority_rank", "priority_score", "node_key", "display_name", "layer_depth",
                "layer_label", "owner_email", "submission_status", "quota", "quota_basis",
                "children_quota_sum", "quota_buffer", "closed_won_qtd",
                "human_call", "model_p50", "human_vs_model_delta", "wow_delta",
                "manager_override_delta", "active_play_count", "dollars_at_risk", "top_inspection_focus",
                "parent_node_key", "node_type", "dfs_order", "commit_amount", "most_likely_amount",
                "best_case_amount", "children_rollup_commit", "children_rollup_most_likely",
                "children_rollup_best_case", "children_rollup_call", "children_submitted_count",
                "children_total_count", "hubspot_bottom_up", "due_at", "rationale",
                "call_source", "submission_version", "has_submission", "is_fallback", "has_assessment",
                "submitted_at", "model_p10", "model_median", "model_p90",
                "top_deal_share_pct", "open_deal_count", "range_shape",
                "claude_thread_url", "has_claude_thread", "field_insights",
            ],
            "rows": agenda_queue,
            "row_count": len(agenda_queue),
        },
        {
            "id": "deal_inspection_docket",
            "title": "Deal Inspection Docket & Model Odds",
            "columns": [
                "docket_rank", "hubspot_id", "dealname", "owner_name", "owner_email",
                "dealstage", "amount", "close_date", "hubspot_category", "human_category",
                "human_verdict_note", "win_probability_pct", "expected_value", "risk_flag",
                "what_moved_bucket", "what_moved_delta", "what_moved_note",
                "play_type", "signal_detail", "inspection_question", "recommended_action",
                "slip_count", "days_in_stage", "concentration_pct", "hubspot_url",
                "calculation_trace",
            ],
            "rows": docket,
            "row_count": len(docket),
        },
        {
            "id": "call_movement_summary",
            "title": "Since-Last-Call Pipeline Movement",
            "columns": ["step_id", "step", "amount", "gross_amount", "deal_count", "step_type"],
            "rows": movement_rows,
            "row_count": len(movement_rows),
        },
        {
            "id": "call_decisions_ledger",
            "title": "Live Call Decisions & Committed Actions",
            "columns": [
                "entry_type", "action_id", "node_key", "display_name", "owner_email", "hubspot_id",
                "category", "amount", "due_date", "status", "detail", "recorded_at",
            ],
            "rows": decisions_ledger,
            "row_count": len(decisions_ledger),
        },
        {
            "id": "trailing_accuracy_panel",
            "title": "Weekly Call Stability & Trailing Accuracy",
            "columns": [
                "panel_section", "fiscal_period", "cycle_label", "cycle_status",
                "human_call", "commit_amount", "actual_or_qtd", "wow_delta",
                "human_mape_pct", "human_bias_pct", "model_mape_pct", "commit_hit_rate_pct",
            ],
            "rows": trailing_panel,
            "row_count": len(trailing_panel),
        },
    ]

    ml_diag = ml_res.get("diagnostics") if isinstance(ml_res.get("diagnostics"), Mapping) else {}

    # Assemble unified 6+1 sequential waterfall in MECE order:
    # 1. scope -> 2. amount -> 3. forecast_category -> 4. rollup -> 5. win_probability -> 6. create_and_close -> 7. risk_flags
    ml_wf_all = list(ml_step_collector.get("waterfall_items") or ())
    unified_waterfall: list[dict[str, Any]] = []
    unified_waterfall.extend(it for it in ml_wf_all if it.get("step") == "scope")
    unified_waterfall.extend(it for it in ml_wf_all if it.get("step") == "amount")
    for cat_imp in hf_step_collector.get("category_impacts") or ():
        unified_waterfall.append({
            "step": "forecast_category",
            "source": cat_imp.source,
            "id": cat_imp.id,
            "label": cat_imp.label,
            "deals_affected": cat_imp.deals_affected,
            "delta_expected_amount": ZERO,
            "delta_open_pipeline": ZERO,
            "category_shifts": cat_imp.category_shifts,
            "rollup_deltas": None,
            "flags_added": 0,
        })
    for ru_imp in hf_step_collector.get("rollup_impacts") or ():
        unified_waterfall.append({
            "step": "rollup",
            "source": ru_imp.source,
            "id": ru_imp.id,
            "label": ru_imp.label,
            "deals_affected": ru_imp.deals_affected,
            "delta_expected_amount": ZERO,
            "delta_open_pipeline": ZERO,
            "category_shifts": None,
            "rollup_deltas": ru_imp.rollup_deltas,
            "flags_added": 0,
        })
    unified_waterfall.extend(it for it in ml_wf_all if it.get("step") == "win_probability")
    unified_waterfall.extend(it for it in ml_wf_all if it.get("step") == "create_and_close")
    for rf_imp in sig_step_collector.get("risk_flag_impacts") or ():
        unified_waterfall.append({
            "step": "risk_flags",
            "source": rf_imp.source,
            "id": rf_imp.id,
            "label": rf_imp.label,
            "deals_affected": rf_imp.deals_affected,
            "delta_expected_amount": ZERO,
            "delta_open_pipeline": ZERO,
            "category_shifts": None,
            "rollup_deltas": None,
            "flags_added": rf_imp.flags_added,
        })

    cust_diag = build_customization_diagnostics(
        customizations=customizations,
        waterfall_items=unified_waterfall,
        base_landing=ml_step_collector.get("base_landing") or ml_diag.get("base_landing"),
        final_landing=ml_step_collector.get("final_landing") or ml_diag.get("exact_landing"),
        base_human_call=hf_step_collector.get("base_human_call"),
        custom_human_call=hf_step_collector.get("custom_human_call"),
        sym=sym,
    )
    bt_status_obj = (
        ml_step_collector.get("backtest_status")
        or (ml_diag.get("backtest_status") if isinstance(ml_diag.get("backtest_status"), Mapping) else build_backtest_status({"status": "cannot_compute"}))
    )

    return {
        "status": "cannot_compute" if empty_workspace else "ok",
        "headline": headline,
        "as_of": as_of_iso,
        "period": fiscal_period,
        "fiscal_period": fiscal_period,
        "outputs": outputs,
        "diagnostics": {
            "status": "cannot_compute" if empty_workspace else "ok",
            "empty_workspace": empty_workspace,
            "ml_status": str(ml_res.get("status") or "cannot_compute") if isinstance(ml_res, Mapping) else "cannot_compute",
            "historical_closed_deals": ml_diag.get("historical_closed_deals"),
            "at_risk_pipeline": ml_diag.get("at_risk_pipeline"),
            "backtest_status": bt_status_obj,
            "backtest_mape_pct": ml_diag.get("backtest_mape_pct"),
            "backtest_bias_pct": ml_diag.get("backtest_bias_pct"),
            **cust_diag,
            "history_syncing": history_syncing,
            "program_slug": program_slug,
            "fiscal_period": fiscal_period,
            "period_unit": period_unit,
            "forecast_period": forecast_period,
            "cycle_key": active_cycle_key,
            "cycle_status": call_brief["cycle_status"],
            "timezone": call_brief["timezone"],
            "day_of_quarter": call_brief["day_of_quarter"],
            "total_days_in_quarter": call_brief["total_days_in_quarter"],
            "actor_scope_tier": call_brief["actor_scope_tier"],
            "actor_node_key": call_brief["actor_node_key"],
            "actor_role": actor_role,
            "can_write": bool(hf_diag.get("can_write", is_owner)),
            "can_submit": bool(hf_diag.get("can_submit", actor_role in {"owner", "member"})),
            "can_nudge": bool(hf_diag.get("can_nudge", is_owner)),
            "available_periods": hf_diag.get("available_periods") or [],
            "available_cycles": hf_diag.get("available_cycles") or [],
            "weekly_trajectory": weekly_trajectory,
            "won_steps": won_steps,
            "call_steps": call_steps,
            "prior_trajectory": prior_trajectory,
            "prior_same_week": prior_same_week,
            "actor_claude_thread_url": hf_diag.get("actor_claude_thread_url"),
            "actor_checkin_url": hf_diag.get("actor_checkin_url"),
            "actor_thread_linked": bool(hf_diag.get("actor_thread_linked")),
            "schedule_layers": hf_diag.get("schedule_layers") or [],
            "layer_schedules": hf_diag.get("layer_schedules") or [],
            "category_labels": list(hf_diag.get("category_labels") or ["Worst Case", "Most Likely", "Best Case"]),
            "field_insights_rollup": hf_diag.get("field_insights_rollup") or [],
            **(
                {
                    "roster_drift": hf_diag.get("roster_drift"),
                    "program_setup": hf_diag.get("program_setup"),
                }
                if is_owner and call_brief["actor_scope_tier"] == "org" and hf_diag.get("program_setup") is not None
                else {}
            ),
            "human_vs_model": hf_hvm,
            "wow_waterfall": hf_outs.get("wow_waterfall") or [],
            "ml_model_comparison": ml_outs.get("model_comparison") or [],
            "ml_stage_calibration": ml_outs.get("stage_calibration") or [],
            "ml_backtest": ml_backtest,
            "accuracy_status": hf_diag.get("accuracy_status"),
            "completed_checkpoints": int(hf_diag.get("completed_checkpoints") or 0),
            "overall_mape_pct": hf_diag.get("overall_mape_pct"),
            "overall_bias_pct": hf_diag.get("overall_bias_pct"),
            "commit_hit_rate_pct": hf_diag.get("commit_hit_rate_pct"),
            "avg_override_value_add_pct": hf_diag.get("avg_override_value_add_pct"),
            "forecast_accuracy_rows": (hf_outs.get("forecast_accuracy") or [])[:40],
            "won_deals": hf_diag.get("won_deals") or ml_diag.get("won_deals") or [],
            "range_distribution": ml_diag.get("range_distribution"),
            "hierarchy_mode": hf_summary.get("hierarchy_mode"),
            "setup_hint": hf_diag.get("setup_hint"),
            "movement_window": movement_meta,
            "effective_min_docket_amount": float(min_docket_amt),
            "decisions_recorded": len(decisions_ledger),
            "docket_deal_count": len(docket),
            "agenda_node_count": len(agenda_queue),
            "revenue_field": rev_field,
            "currency_code": currency_code or "USD",
            "applied_config": cfg,
            "sub_engines": ["sales_analytics:what_moved", "sales_forecast:ml", "sales_forecast:human"],
            "_untrusted_data_notice": hf_diag.get("_untrusted_data_notice"),
            "_untrusted_fields": hf_diag.get("_untrusted_fields") or [],
        },
        "datasets": {
            "ml_deal_predictions": {
                "columns": list(ml_deal_preds[0].keys()) if ml_deal_preds else [],
                "column_types": [],
                "rows": ml_deal_preds,
                "row_count": len(ml_deal_preds),
                "truncated": False,
                "lineage_col": "hubspot_id",
            },
        },
        "deal_ids": deal_ids,
    }
