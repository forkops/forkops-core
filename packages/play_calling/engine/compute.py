"""Server-side deterministic GTM play calling engine for play_calling@v1 (ForkOps 16 Phase 3)."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from forkops_core.packages.engine_helpers import (
    fiscal_quarter_label,
    float_opt,
    is_history_syncing,
    load_active_goals_for_period,
    load_engine_semantic_profile,
    project_engine_deals,
    stage_class,
    to_date,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds
from forkops_core.time import DEFAULT_TZ as TZ

from ...human_forecast.engine import compute_human_forecast
from ...ml_forecast.engine.models import extract_deal_history_signals
from ...revenue_pulse.engine import formatters as fmt
from .detectors import (
    ALL_BUILTIN_DETECTORS,
    ZERO,
    _dec,
    _fmt_money,
    build_play_summary,
    build_plays_by_category,
    build_rep_play_matrix,
    detect_commit_vs_model_audit,
    detect_next_quarter_pipegen_sprint,
    detect_rep_funnel_coaching,
    detect_serial_slipper_intervention,
    detect_stalled_commit_rescue,
    detect_winning_segment_double_down,
    merge_custom_sql_plays,
    next_fiscal_quarter_label,
    rank_plays,
)
from .views import PLAY_CALLING_DEFAULT_CONFIG


def _load_stage_map_and_late_stages(reader, state: Mapping[str, Any], selected_pipeline: str | None) -> tuple[dict[str, str], frozenset[str]]:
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
    try:
        for row in reader.rows("pipeline_stages"):
            if selected_pipeline and row.get("pipeline_id") and str(row["pipeline_id"]) != str(selected_pipeline):
                continue
            sid = str(row.get("stage_id") or "").strip()
            slabel = str(row.get("stage_label") or sid).strip()
            if sid and slabel:
                stage_map.setdefault(sid, slabel)
            if str(row.get("stage_class") or "open") == "open":
                ordered_open.append((int(row.get("display_order") or 0), slabel.lower()))
    except Exception:
        pass

    late_names: set[str] = set()
    if len(ordered_open) >= 2:
        ordered_open.sort(key=lambda x: x[0])
        cutoff = len(ordered_open) // 2
        for _, label in ordered_open[cutoff:]:
            late_names.add(label)
    return stage_map, frozenset(late_names)


def _load_quotas_for_period(
    reader,
    *,
    fiscal_period: str,
    row_scope: Mapping[str, str] | None,
) -> tuple[dict[str, Decimal], Decimal]:
    by_owner, team_total = load_active_goals_for_period(
        reader, period=fiscal_period, row_scope=row_scope
    )
    return by_owner, (team_total if team_total is not None else ZERO)


def compute_play_calling(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
    precomputed_hf: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic, dollar-ranked GTM signal detection & forkable play calling."""
    cfg = {**PLAY_CALLING_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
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

    requested_period = str((params or {}).get("period") or (params or {}).get("quarter") or cfg.get("fiscal_period") or "").strip()
    fiscal_period = requested_period or fiscal_quarter_label(as_of_date, fy_start_month=fy_start_month)
    _, q_end = period_bounds(fiscal_period, fy_start_month=fy_start_month)

    min_play_amt = _dec(float_opt(cfg.get("min_play_deal_amount"), 25000.0))
    stagnation_mult = max(1.0, float_opt(cfg.get("stagnation_multiplier"), 2.0))
    stagnation_days = max(5, int(float_opt(cfg.get("stagnation_days"), 21)))
    min_push_count = max(1, int(float_opt(cfg.get("min_push_count"), 2)))
    model_gap_pct = max(1.0, float_opt(cfg.get("model_gap_pct"), 15.0))
    concentration_pct = max(5.0, float_opt(cfg.get("concentration_pct"), 35.0))
    target_q1_cov = max(1.0, float_opt(cfg.get("target_q_plus_1_coverage"), 3.0))
    min_sample_size = max(5, int(float_opt(cfg.get("min_sample_size"), 5)))
    coach_wr_gap = max(5.0, float_opt(cfg.get("coaching_win_rate_gap_pts"), 15.0))
    coach_cyc_mult = max(1.1, float_opt(cfg.get("coaching_cycle_multiplier"), 1.5))

    raw_enabled = cfg.get("enabled_detectors")
    enabled_detectors = (
        {str(x).strip() for x in raw_enabled if str(x).strip()}
        if isinstance(raw_enabled, Sequence) and not isinstance(raw_enabled, (str, bytes))
        else set(ALL_BUILTIN_DETECTORS)
    )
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
    deals_by_id = {str(d.get("hubspot_id") or ""): d for d in deals if d.get("hubspot_id") not in (None, "")}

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

    stage_map, late_stage_names = _load_stage_map_and_late_stages(reader, state, selected_pipeline)
    try:
        history_rows = list(reader.deal_history_stream()) if hasattr(reader, "deal_history_stream") else list(reader.rows("deal_property_history"))
    except Exception:
        history_rows = []

    signals = extract_deal_history_signals(
        deals,
        history_rows,
        stage_map=stage_map,
        as_of_date=as_of_date,
        fy_start_month=fy_start_month,
    )

    # Open in-quarter (plus past-due open deals) and closed-won QTD by owner
    open_in_q_deals: list[Mapping[str, Any]] = []
    closed_won_qtd_by_owner: dict[str, Decimal] = defaultdict(lambda: ZERO)
    team_closed_won_qtd = ZERO
    total_won_cnt = 0
    total_closed_cnt = 0

    for d in deals:
        sc = stage_class(d.get("dealstage"))
        cd = to_date(d.get("closedate"))
        amt = _dec(d.get("amount"))
        if sc == "closed_won":
            total_won_cnt += 1
            total_closed_cnt += 1
            if cd is not None and fiscal_quarter_label(cd, fy_start_month=fy_start_month) == fiscal_period:
                em = str(d.get("owner_email") or "").strip().lower()
                if em:
                    closed_won_qtd_by_owner[em] += amt
                team_closed_won_qtd += amt
        elif sc == "closed_lost":
            total_closed_cnt += 1
        elif sc == "open":
            if cd is None or cd <= q_end:
                open_in_q_deals.append(d)

    quotas_by_owner, team_quota = _load_quotas_for_period(reader, fiscal_period=fiscal_period, row_scope=row_scope)
    next_q = next_fiscal_quarter_label(fiscal_period, fy_start_month=fy_start_month)
    _, next_q_goal = _load_quotas_for_period(reader, fiscal_period=next_q, row_scope=row_scope)
    used_proxy_goal = False
    if next_q_goal <= ZERO and team_quota > ZERO:
        next_q_goal = team_quota
        used_proxy_goal = True

    # Optional enrichment from human_forecast@v1 (degrades cleanly standalone when unconfigured!)
    human_vs_model_rows: list[Mapping[str, Any]] = []
    hierarchy_owner_by_node: dict[str, str] = {}
    human_forecast_enriched = False
    if "commit_vs_model_audit" in enabled_detectors:
        try:
            if precomputed_hf is not None:
                hf_res = precomputed_hf
            else:
                hf_cfg: dict[str, Any] = {
                    "program_slug": str(cfg.get("program_slug") or "default"),
                    "variance_gap_threshold_pct": model_gap_pct,
                }
                if selected_pipeline:
                    hf_cfg["pipeline"] = selected_pipeline
                for k in (
                    "exclude_deal_types",
                    "min_deal_amount",
                    "primary_call_category",
                    "slip_discount_pct",
                    "win_rate_multiplier",
                    "stagnation_multiplier",
                    "stagnation_penalty",
                    "past_due_factor",
                    "include_create_and_close",
                    "current_quarter_only",
                    "concentration_threshold_pct",
                ):
                    if k in cfg and cfg[k] is not None:
                        hf_cfg[k] = cfg[k]
                hf_res = compute_human_forecast(
                    reader,
                    config=hf_cfg,
                    params={"fiscal_period": fiscal_period},
                    row_scope=row_scope,
                    as_of=as_of_date.isoformat(),
                    sql_hook_results={"allowed_deal_ids": allowed_deal_ids} if allowed_deal_ids is not None else None,
                )
            hf_outs = {str(o["id"]): list(o.get("rows") or ()) for o in (hf_res.get("outputs") or ())}
            summary_row = (hf_outs.get("rollup_summary") or [{}])[0]
            h_mode = str(summary_row.get("hierarchy_mode") or "")
            submitted_nodes = int(summary_row.get("submitted_nodes") or 0)
            if h_mode == "configured" or submitted_nodes > 0:
                human_forecast_enriched = True
                human_vs_model_rows = hf_outs.get("human_vs_model") or []
                for hr in hf_outs.get("hierarchy_rollup") or ():
                    nk = str(hr.get("node_key") or "")
                    em = str(hr.get("owner_email") or "").strip().lower()
                    if nk and em:
                        hierarchy_owner_by_node[nk] = em
        except Exception:
            human_forecast_enriched = False

    all_plays: list[dict[str, Any]] = []
    all_deals: list[dict[str, Any]] = []

    if "stalled_commit_rescue" in enabled_detectors:
        p1, d1 = detect_stalled_commit_rescue(
            open_in_q_deals=open_in_q_deals,
            signals=signals,
            owner_labels=owner_labels,
            late_stage_names=late_stage_names,
            as_of_date=as_of_date,
            min_play_deal_amount=min_play_amt,
            stagnation_multiplier=stagnation_mult,
            stagnation_days=stagnation_days,
            sym=sym,
        )
        all_plays.extend(p1)
        all_deals.extend(d1)

    if "serial_slipper_intervention" in enabled_detectors:
        p2, d2 = detect_serial_slipper_intervention(
            open_in_q_deals=open_in_q_deals,
            signals=signals,
            owner_labels=owner_labels,
            as_of_date=as_of_date,
            min_play_deal_amount=min_play_amt,
            min_push_count=min_push_count,
            sym=sym,
        )
        all_plays.extend(p2)
        all_deals.extend(d2)

    if "commit_vs_model_audit" in enabled_detectors:
        p3, d3 = detect_commit_vs_model_audit(
            human_vs_model_rows=human_vs_model_rows,
            hierarchy_owner_by_node=hierarchy_owner_by_node,
            open_in_q_deals=open_in_q_deals,
            closed_won_qtd_by_owner=closed_won_qtd_by_owner,
            quotas_by_owner=quotas_by_owner,
            team_quota=team_quota,
            team_closed_won_qtd=team_closed_won_qtd,
            owner_labels=owner_labels,
            model_gap_pct=model_gap_pct,
            concentration_pct=concentration_pct,
            min_play_deal_amount=min_play_amt,
            sym=sym,
        )
        all_plays.extend(p3)
        all_deals.extend(d3)

    if "next_quarter_pipegen_sprint" in enabled_detectors:
        hist_wr = (total_won_cnt / total_closed_cnt) if total_closed_cnt >= min_sample_size else None
        all_plays.extend(
            detect_next_quarter_pipegen_sprint(
                deals=deals,
                current_quarter=fiscal_period,
                q_end=q_end,
                as_of_date=as_of_date,
                fy_start_month=fy_start_month,
                next_q_goal=next_q_goal,
                used_proxy_goal=used_proxy_goal,
                historical_win_rate=hist_wr,
                closed_sample_count=total_closed_cnt,
                min_sample_size=min_sample_size,
                target_q_plus_1_coverage=target_q1_cov,
                min_play_deal_amount=min_play_amt,
                sym=sym,
            )
        )

    if "rep_funnel_coaching" in enabled_detectors:
        all_plays.extend(
            detect_rep_funnel_coaching(
                deals=deals,
                owner_labels=owner_labels,
                min_sample_size=min_sample_size,
                coaching_win_rate_gap_pts=coach_wr_gap,
                coaching_cycle_multiplier=coach_cyc_mult,
                sym=sym,
            )
        )

    if "winning_segment_double_down" in enabled_detectors:
        all_plays.extend(
            detect_winning_segment_double_down(
                deals=deals,
                companies_by_id=companies_by_id,
                segment_dimensions=segment_dims,
                min_sample_size=min_sample_size,
                sym=sym,
            )
        )

    # Layer-3 custom SQL play hooks (validated by Gate 1/2 & executed inside forkops_package_reader)
    raw_custom_batches = None
    if isinstance(sql_hook_results, Mapping):
        raw_custom_batches = sql_hook_results.get("custom_play_rows")
        if raw_custom_batches is None:
            raw_custom_batches = sql_hook_results.get("custom_plays")
    if isinstance(raw_custom_batches, Sequence) and raw_custom_batches:
        cp, cd = merge_custom_sql_plays(
            custom_play_batches=raw_custom_batches,
            deals_by_id=deals_by_id,
            owner_labels=owner_labels,
            row_scope=row_scope,
        )
        all_plays.extend(cp)
        all_deals.extend(cd)

    ranked = rank_plays(all_plays)
    play_rank_idx = {str(p["play_id"]): i for i, p in enumerate(ranked)}
    sorted_deals = sorted(
        all_deals,
        key=lambda d: (play_rank_idx.get(str(d["play_id"]), 9999), -_dec(d.get("amount")), str(d.get("hubspot_id") or "")),
    )
    rep_matrix = build_rep_play_matrix(ranked_plays=ranked, play_deals=sorted_deals, owner_labels=owner_labels)
    by_category = build_plays_by_category(ranked)
    summary = build_play_summary(
        fiscal_period=fiscal_period,
        ranked_plays=ranked,
        play_deals=sorted_deals,
        rep_matrix=rep_matrix,
        human_forecast_enriched=human_forecast_enriched,
    )

    unique_deal_ids = sorted({str(d["hubspot_id"]) for d in sorted_deals if str(d.get("hubspot_id") or "")})

    if not deals and not ranked:
        headline = f"Play Calling ({fiscal_period}): No scoped deals found to analyze."
    elif not ranked and history_syncing:
        headline = (
            f"Play Calling ({fiscal_period}): History backfill still syncing — "
            "stage/slip risk plays will populate once history sync completes."
        )
    elif not ranked:
        headline = f"Play Calling ({fiscal_period}): Pipeline looks clean — 0 risk or coaching plays triggered."
    else:
        headline = (
            f"Play Calling ({fiscal_period}): {summary['active_play_count']} active play{'s' if summary['active_play_count'] != 1 else ''} · "
            f"{_fmt_money(_dec(summary['dollars_at_risk']), sym)} at risk · "
            f"{_fmt_money(_dec(summary['upside_dollars']), sym)} upside · "
            f"Top play: {summary['top_play_headline']}"
        )

    outputs = [
        {
            "id": "play_summary",
            "title": "Play Calling Executive Summary",
            "columns": [
                "fiscal_period", "active_play_count", "critical_play_count", "high_play_count",
                "dollars_at_risk", "upside_dollars", "affected_rep_count", "affected_deal_count",
                "top_play_id", "top_play_headline", "custom_play_count", "human_forecast_enriched",
            ],
            "rows": [summary],
            "row_count": 1,
        },
        {
            "id": "ranked_plays",
            "title": "Ranked GTM Plays",
            "columns": [
                "play_id", "play_type", "category", "severity", "backing_type",
                "dollar_impact", "deal_count", "owner_scope", "owner_name",
                "headline", "recommended_action", "inspection_question", "evidence_summary",
            ],
            "rows": ranked,
            "row_count": len(ranked),
        },
        {
            "id": "play_deals",
            "title": "Source Deals by Play",
            "columns": [
                "play_id", "play_type", "category", "hubspot_id", "dealname",
                "owner_name", "owner_email", "dealstage", "amount", "close_date", "signal_detail",
            ],
            "rows": sorted_deals,
            "row_count": len(sorted_deals),
        },
        {
            "id": "rep_play_matrix",
            "title": "Rep Play Matrix",
            "columns": [
                "owner_name", "owner_email", "active_plays", "critical_plays",
                "dollars_at_risk", "upside_dollars", "top_play_type", "top_action",
            ],
            "rows": rep_matrix,
            "row_count": len(rep_matrix),
        },
        {
            "id": "plays_by_category",
            "title": "Plays by Category",
            "columns": ["category", "category_label", "play_count", "dollar_impact"],
            "rows": by_category,
            "row_count": len(by_category),
        },
    ]

    return {
        "status": "ok",
        "headline": headline,
        "as_of": as_of_date.isoformat(),
        "fiscal_period": fiscal_period,
        "outputs": outputs,
        "diagnostics": {
            "status": "ok",
            "fiscal_period": fiscal_period,
            "next_fiscal_period": next_q,
            "revenue_field": rev_field,
            "currency_code": currency_code or "USD",
            "total_scoped_deals": len(deals),
            "open_in_quarter_deals": len(open_in_q_deals),
            "human_forecast_enriched": human_forecast_enriched,
            "has_stage_history": signals.has_stage_history,
            "has_slip_history": signals.has_slip_history,
            "history_syncing": history_syncing,
            "min_sample_size": min_sample_size,
            "enabled_detectors": sorted(enabled_detectors),
            "custom_play_queries_executed": [q for q, _ in (raw_custom_batches or ())],
            "applied_config": cfg,
        },
        "deal_ids": unique_deal_ids,
    }
