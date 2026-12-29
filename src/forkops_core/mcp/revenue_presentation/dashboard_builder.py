"""Assemble canonical Sales Analytics `dash_result`, `base_dashboard`, `base:*` datasets, and movement ranges.

Pure server-side presentation assembly (zero SQL/Cloud/LLM/Sheets imports). Delegates
numerical calculations to `packages/sales_analytics/engine` and chart/story geometry to
`revenue_interactive` + `revenue_overview_display` + `insight_recommendations`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from forkops_core.packages import base_datasets
from forkops_core.packages.official import import_official_engine
from forkops_core.packages.pulse_config import (
    diff_config_from_defaults,
    merge_definition_settings,
    resolve_revenue_pulse_config,
)
from forkops_core.packages.theme import resolve_theme
from forkops_core.time import validate_fy_start_month

from . import (
    DEFAULT_CARDS,
    METRICS,
    build_base_dashboard,
    data_contract,
    insight_recommendations,
    revenue_interactive,
)

fmt = import_official_engine("sales_analytics", "formatters")
rp_overview = import_official_engine("sales_analytics", "overview")
rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")


def _json_native(value: Any) -> Any:
    """Convert Decimals -> float and dates/UUIDs -> ISO strings matching `revenue_reports.json_payload`."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_native(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_native(v) for v in value]
    return str(value)


def _unique_deal_ids(lineage: Any) -> set[str]:
    found: set[str] = set()

    def _visit(val: Any) -> None:
        if isinstance(val, Mapping):
            if "hubspot_id" in val and val["hubspot_id"]:
                found.add(str(val["hubspot_id"]))
            for child in val.values():
                _visit(child)
        elif isinstance(val, list):
            for child in val:
                _visit(child)

    _visit(lineage)
    return found


def _compact_headline(view: str, data: Mapping[str, Any]) -> str:
    if view == "pipeline_movement":
        return str(data.get("headline") or "")
    if data.get("metric_kind") == "historical_pacing":
        return str(data.get("headline") or "")
    dstate = data.get("display_state")
    if dstate == "no_goals":
        return "Add goals to unlock"
    if dstate == "unavailable":
        return str(data.get("headline") or "") if view == "coverage" else "Exact snapshot unavailable"
    if dstate == "no_closed_deals":
        return "No closed deals in this window"
    if view == "coverage":
        team = next((r for r in (data.get("rows") or []) if r.get("rep") == "team"), {})
        if team.get("coverage") is None:
            return "Coverage unavailable for this period"
        if team.get("comparison_coverage") is None:
            return f"{team['coverage']:.1f}x coverage · prior unavailable"
        return f"{team['coverage']:.1f}x vs {team['comparison_coverage']:.1f}x last {data.get('compare', 'quarter')}"
    if view == "sales_trends":
        trends = data.get("trends") or {}
        for key, label in (("median_cycle_days", "cycle"), ("average_deal_size", "deal size")):
            tr = trends.get(key) or {}
            if tr.get("noticeable") and tr.get("change_pct") is not None:
                return f"{label.title()} {tr['change_pct']:+.1f}% vs prior 4Q"
        if trends and all(t.get("status") == "ok" for t in trends.values()):
            return "No notable cycle or size change"
        return "Too little history for a trend"
    if view == "where_we_win":
        dim = (data.get("chart_settings") or {}).get("dimension")
        ranked = sorted(
            [
                r
                for r in (data.get("rows") or [])
                if r.get("dimension") == dim and r.get("value") != "(missing)" and r.get("win_rate_pct") is not None
            ],
            key=lambda r: (-float(r["win_rate_pct"]), -int(r.get("closed_count") or 0), str(r.get("value"))),
        )
        if ranked:
            overall_wr = float((data.get("overall") or {}).get("win_rate_pct") or 0.0)
            return f"Top group wins {float(ranked[0]['win_rate_pct']):.1f}% vs {overall_wr:.1f}%"
        return "Too few closed deals to rank wins"
    return str(data.get("headline") or "")


def build_revenue_pulse_bundle(
    reader: Any,
    rp_res: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
    resolved_theme: Mapping[str, Any] | None = None,
    effective_title: str = "Sales Analytics",
    citation: str = "sales_analytics@v1",
    parent: str | None = None,
    metrics: Sequence[str] | None = None,
    base_views: Mapping[str, Any] | None = None,
    freshness: Mapping[str, Any] | None = None,
    is_owner: bool = False,
) -> dict[str, Any]:
    """Build canonical `dash_result`, `base_dashboard`, `starter_cards`, `starter_metrics`, and `base:*` datasets."""
    sections = rp_res.get("sections") or {}
    prof = reader.semantic_profile() or {}
    fy_month = validate_fy_start_month(prof.get("fiscal_year_start_month"))
    currency_code = prof.get("currency_code") or "USD"

    cfg_raw = dict(config or {})
    resolved_cfg, _ = resolve_revenue_pulse_config(cfg_raw)
    base_def = rp_adapter.load_package_config()
    effective_settings = merge_definition_settings(base_def, resolved_cfg)

    as_of_str = str(rp_res.get("as_of") or date.today().isoformat())
    period_str = str(rp_res.get("quarter") or "")
    compare_str = str(rp_res.get("compare") or "quarter")
    pipe_id = str(rp_res.get("pipeline_id") or prof.get("default_pipeline_id") or "default")
    pipe_label = str(rp_res.get("pipeline_label") or pipe_id)
    is_demo = bool(rp_res.get("is_demo") or getattr(getattr(reader, "actor", None), "is_demo", False))
    eff_freshness = dict(freshness if freshness is not None else (rp_res.get("freshness") or {}))
    if is_demo and eff_freshness.get("stale") is not True:
        eff_freshness["stale"] = False

    deals = rp_adapter._enrich_deals_with_companies(reader)
    reps = reader.rows("reps")
    owner_labels = {
        str(r["email"]).lower(): str(r["name"])
        for r in reps
        if r.get("email") and r.get("name")
    }
    # Preserve exact case keys as well for display lookups
    for r in reps:
        if r.get("email") and r.get("name"):
            owner_labels[str(r["email"])] = str(r["name"])

    pacing_raw = deepcopy(dict(sections.get("historical_pacing") or {}))
    movement_raw = deepcopy(dict(sections.get("pipeline_movement") or {}))
    coverage_raw = deepcopy(dict(sections.get("coverage") or {}))
    trends_raw = deepcopy(dict(sections.get("sales_trends") or {}))
    wins_raw = deepcopy(dict(sections.get("where_we_win") or {}))
    forward_raw = deepcopy(dict(sections.get("forward_coverage") or {})) if sections.get("forward_coverage") else None

    no_closed = int((trends_raw.get("closed_window") or {}).get("closed_deals") or 0) == 0

    views: dict[str, dict[str, Any]] = {}
    for vkey, vdata in (
        ("pacing", pacing_raw),
        ("pipeline_movement", movement_raw),
        ("coverage", coverage_raw),
        ("sales_trends", trends_raw),
        ("where_we_win", wins_raw),
    ):
        if not vdata:
            continue
        if vkey == "pacing":
            dstate = "ready" if vdata.get("status") == "ok" else "unavailable"
        elif vkey == "pipeline_movement":
            dstate = (
                "ready"
                if any(w.get("status") == "ok" for w in (vdata.get("windows") or {}).values())
                else "unavailable"
            )
        elif vkey == "coverage":
            dstate = str(vdata.get("display_state") or ("ready" if vdata.get("status") == "ok" else "unavailable"))
        elif no_closed:
            dstate = "no_closed_deals"
        else:
            dstate = "ready"

        vdata.setdefault("view", vkey)
        vdata.setdefault(
            "citation",
            "sales_analytics@v1:historical_pacing"
            if vkey == "pacing" and vdata.get("metric_kind") == "historical_pacing"
            else f"{citation}:{vkey}",
        )
        vdata.setdefault("definition_version", citation)
        vdata.setdefault("as_of", as_of_str)
        vdata.setdefault("period", period_str)
        vdata.setdefault("compare", compare_str)
        vdata["pipeline_id"] = pipe_id
        vdata["pipeline_label"] = pipe_label
        vdata["is_demo"] = is_demo
        vdata["freshness"] = eff_freshness
        vdata["display_state"] = dstate
        vdata["deal_count"] = int(vdata.get("deal_count") or len(_unique_deal_ids(vdata.get("lineage"))))
        vdata["dashboard_headline"] = _compact_headline(vkey, vdata)
        if vdata.get("goal_basis") == "sample" and dstate == "ready" and not vdata["dashboard_headline"].startswith("Sample goals"):
            vdata["dashboard_headline"] = "Sample goals · " + vdata["dashboard_headline"]
        views[vkey] = vdata

    cov_team = (views.get("coverage") or {}).get("team") or {}
    has_goals = cov_team.get("quota_total") is not None
    goal_basis = (
        "sample"
        if (views.get("coverage") or {}).get("goal_basis") == "sample"
        else ("confirmed" if has_goals else "none")
    )

    with fmt.currency_context(currency_code):
        executive_kpis = revenue_interactive.build_executive_kpis(
            views,
            pipeline_deals=deals,
            has_goals=has_goals,
        )
        attention_signals = revenue_interactive.build_attention_signals(
            views,
            pipeline_deals=deals,
            as_of=as_of_str,
            owner_labels=owner_labels,
            activity_by_id=None,
        )
        analyst_brief = revenue_interactive.build_analyst_brief(
            views,
            pipeline_deals=deals,
            has_goals=(goal_basis == "confirmed"),
            owner_labels=owner_labels,
            as_of=as_of_str,
            activity_by_id=None,
        )
        overview = rp_overview.summary(
            views.get("pacing") or {},
            views.get("coverage") or {},
            views.get("sales_trends") or {},
            as_of_str,
            effective_settings,
            movement=views.get("pipeline_movement"),
            where_we_win=views.get("where_we_win"),
            run_rate_method=resolved_cfg["pacing"]["run_rate_method"],
            show_linear_reference=resolved_cfg["pacing"]["show_linear_reference"],
        )
        recommended_views = insight_recommendations.build_recommended_views(
            views,
            overview=overview,
            attention_signals=attention_signals,
            pipeline_deals=deals,
            owner_labels=owner_labels,
            as_of=as_of_str,
            goal_basis=goal_basis,
            currency_code=currency_code,
        )
        strategy_outlook = insight_recommendations.build_strategy_outlook(
            views,
            overview=overview,
            attention_signals=attention_signals,
            pipeline_deals=deals,
            owner_labels=owner_labels,
            as_of=as_of_str,
            goal_basis=goal_basis,
            currency_code=currency_code,
        )

        # Ensure a Plan Q+1 forward coverage recommendation is surfaced when forward_coverage is calibrated.
        if (
            isinstance(forward_raw, Mapping)
            and forward_raw.get("status") == "ok"
            and not any(r.get("horizon") == "next_quarter" for r in recommended_views)
        ):
            q_next = str(forward_raw.get("target_period") or "Q+1")
            q_short = q_next.split()[-1] if " " in q_next else "Q+1"
            fc_sum = forward_raw.get("summary") or {}
            proj = fc_sum.get("projected_landing")
            goal_v = fc_sum.get("target_goal")
            open_q1 = fc_sum.get("target_open_pipe")
            att_pct = fc_sum.get("projected_attainment_pct")
            rec_item = {
                "id": "plan_q_plus_one",
                "title": f"{q_next} Forward Pipeline Plan",
                "eyebrow": f"{q_short} Outlook",
                "outlook": f"{q_next} projected landing {fmt.money(proj)} ({float(att_pct or 0):.0f}% of {fmt.money(goal_v)} plan)."[:180],
                "driver": f"{fmt.money(open_q1)} open {q_next} pipeline already dated across {int(fc_sum.get('target_open_count') or 0)} active deals."[:200],
                "lever": f"Protect weekly creation pace and stage conversion to lock {q_next} bookings target."[:220],
                "why_now": f"Dynamic {q_next} forward coverage bridge is calibrated on historical conversion and sales cycle."[:280],
                "suggested_primitive": "waterfall",
                "category": "next_quarter_cliff",
                "horizon": "next_quarter",
                "impact_label": f"{fmt.money(proj)} proj"[:32],
                "cta_label": "Plan Q+1",
                "prompt": f"Inspect the {q_next} forward_coverage output in sales_analytics and help me build a {q_next} pipeline creation plan.",
            }
            recommended_views = [*recommended_views[:2], rec_item]

        assumption_overrides = diff_config_from_defaults(resolved_cfg)
        all_deal_ids = {str(d["hubspot_id"]) for d in deals if d.get("hubspot_id")}
        fc_sum_ep = (forward_raw.get("summary") or {}) if isinstance(forward_raw, Mapping) else {}
        fc_target_period = str(forward_raw.get("target_period") or "") if isinstance(forward_raw, Mapping) else ""
        missing_q1_goal = bool(
            isinstance(forward_raw, Mapping)
            and fc_target_period
            and (fc_sum_ep.get("target_goal") is None or forward_raw.get("goal_basis") == "missing")
        )
        if isinstance(forward_raw, dict):
            forward_raw["missing_q1_goal"] = missing_q1_goal
        ov_goal_ep = overview.get("goal") if isinstance(overview, Mapping) else None
        ov_reps_ep = overview.get("reps") if isinstance(overview, Mapping) else ()
        team_only_no_rep_quotas = bool(
            isinstance(ov_goal_ep, Mapping)
            and ov_goal_ep.get("goal_basis") == "explicit_team"
            and not any(r.get("quota") is not None for r in (ov_reps_ep or ()))
        )
        if isinstance(overview, dict):
            overview["team_only_no_rep_quotas"] = team_only_no_rep_quotas
        goals_entry_points = {
            "period": period_str,
            "pipeline_id": pipe_id,
            "pipeline_label": pipe_label,
            "metric": "closed_won",
            "goal_basis": goal_basis,
            "is_sample": goal_basis == "sample",
            "team_only_no_rep_quotas": team_only_no_rep_quotas,
            "missing_q1_goal": missing_q1_goal,
            "target_period": fc_target_period or None,
            "missing_q1_callout": f"No {fc_target_period} goal configured" if missing_q1_goal else None,
        }
        raw_dash: dict[str, Any] = {
            "definition_version": citation,
            "citation": citation,
            "parent": parent,
            "team_id": str(getattr(reader, "team_id", "")),
            "as_of": as_of_str,
            "period": period_str,
            "compare": compare_str,
            "pipeline_id": pipe_id,
            "pipeline_label": pipe_label,
            "is_demo": is_demo,
            "is_owner": is_owner,
            "deal_count": len(all_deal_ids),
            "goal_basis": goal_basis,
            "goals_entry_points": goals_entry_points,
            "freshness": eff_freshness,
            "owner_labels": owner_labels,
            "semantic_profile": {
                "currency_code": currency_code,
                "fiscal_year_start_month": fy_month,
            },
            "views": views,
            "overview": overview,
            "executive_kpis": executive_kpis,
            "attention_signals": attention_signals,
            "analyst_brief": analyst_brief,
            "recommended_views": recommended_views,
            "strategy_outlook": strategy_outlook,
            "forward_coverage": forward_raw,
        }
        if assumption_overrides:
            raw_dash["assumption_overrides"] = assumption_overrides
            raw_dash["applied_assumptions"] = resolved_cfg

        # Normalize Decimals -> float identically to 3292c79's revenue_reports.json_payload
        dash_result: dict[str, Any] = json.loads(json.dumps(_json_native(raw_dash)))
        bv = base_views if isinstance(base_views, Mapping) else {}
        hidden_base = set(bv.get("hidden") or ())
        if metrics is not None:
            selected_metrics = list(dict.fromkeys(metrics))
        elif bv.get("enabled") is not None:
            selected_metrics = [m for m in dict.fromkeys(bv["enabled"]) if m not in hidden_base]
        else:
            selected_metrics = [m for m in DEFAULT_CARDS if m not in hidden_base]
        valid_metrics = [m for m in selected_metrics if m in METRICS and METRICS[m]["view"] in dash_result["views"]]
        dash_result["data_contract"] = data_contract(dash_result, metrics=valid_metrics or None)

        theme_obj = (
            dict(resolved_theme)
            if isinstance(resolved_theme, Mapping) and "colors" in resolved_theme
            else resolve_theme(resolved_theme)
        )
        base_dash = build_base_dashboard(
            dash_result,
            metrics=valid_metrics if (metrics is not None or bv.get("enabled") is not None) else None,
            resolved_theme=theme_obj,
            effective_title=effective_title,
            base_views=base_views,
            preserve_overview_for_blocks=True,
        )

        base_cards = (
            base_dash.get("cards")
            if isinstance(base_dash, Mapping) and isinstance(base_dash.get("cards"), Mapping)
            else {}
        )
        starter_cards: dict[str, Any] = {}
        starter_metrics: dict[str, Any] = {}
        for m in valid_metrics:
            vname = METRICS[m]["view"]
            vdata = dash_result["views"][vname]
            starter_metrics[m] = {
                k: v
                for k, v in vdata.items()
                if k not in {"lineage", "lineage_by_rep", "open_lineage", "deal_ids", "open_deal_ids", "table_markdown"}
            }
            if m not in base_cards:
                starter_cards[m] = revenue_interactive.build_card(dash_result, m)

        projected_datasets = base_datasets.project_base_datasets(dash_result)

    return {
        "dash_result": dash_result,
        "base_dashboard": base_dash,
        "starter_cards": starter_cards,
        "starter_metrics": starter_metrics,
        "base_datasets": projected_datasets,
        "pipeline_id": pipe_id,
        "pipeline_label": pipe_label,
    }


def build_movement_range_response(
    reader: Any,
    *,
    start_date: str,
    end_date: str,
    period: str | None = None,
) -> dict[str, Any]:
    """Compute a validated custom date-range movement response matching `validateMovementRangeResponse`."""
    prof = reader.semantic_profile() or {}
    currency_code = prof.get("currency_code") or "USD"
    deals = rp_adapter._enrich_deals_with_companies(reader)
    _pipe_id, pipe_label = rp_adapter._resolve_pipeline_info(reader, deals)
    reps = reader.rows("reps")
    owner_labels = {
        str(r["email"]).lower(): str(r["name"])
        for r in reps
        if r.get("email") and r.get("name")
    }
    for r in reps:
        if r.get("email") and r.get("name"):
            owner_labels[str(r["email"])] = str(r["name"])

    with fmt.currency_context(currency_code):
        raw_data = rp_adapter.run_pipeline_movement(
            reader,
            quarter=period,
            window="custom",
            start_date=start_date,
            end_date=end_date,
            deals=deals,
        )
        data = json.loads(json.dumps(_json_native(raw_data)))
        return json.loads(
            json.dumps(
                _json_native(
                    revenue_interactive.movement_range_response(data, owner_labels, pipeline_label=pipe_label)
                )
            )
        )
