"""Server-side native Sales Analytics presentation layer for the unified SEP-1865 shell."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import insight_recommendations, revenue_interactive, revenue_overview_display
from .pulse_template import DEFAULT_CARDS, METRICS, data_contract, default_html, sanitize_template

ORDER: tuple[str, ...] = ("pacing", "pipeline_movement", "where_we_win")
ALL_VIEWS: tuple[str, ...] = ("pacing", "pipeline_movement", "coverage", "sales_trends", "where_we_win")


def build_base_dashboard(
    dash_result: Mapping[str, Any],
    *,
    metrics: Sequence[str] | None = None,
    resolved_theme: Mapping[str, Any] | None = None,
    effective_title: str = "Sales Analytics",
    base_views: Mapping[str, Any] | None = None,
    preserve_overview_for_blocks: bool = True,
) -> dict[str, Any] | None:
    """Build native Sales Analytics `base_dashboard` (`hero`, `executive_kpis`, `cards`, etc.) for SEP-1865."""
    avail = dash_result.get("views") or {}
    if not isinstance(avail, Mapping) or not avail:
        return None

    default_tmpl = sanitize_template(default_html(dash_result))
    bv = base_views if isinstance(base_views, Mapping) else {}
    hidden_base = set(bv.get("hidden") or ())
    if metrics is not None:
        selected = [m for m in dict.fromkeys(metrics) if m in METRICS and METRICS[m]["view"] in avail]
    elif bv.get("enabled") is not None:
        selected = [
            m
            for m in dict.fromkeys(bv["enabled"])
            if m in METRICS and METRICS[m]["view"] in avail and m not in hidden_base
        ]
    else:
        default_slots = [s["metric"] for s in default_tmpl["slots"]] or list(ORDER)
        selected = [
            m
            for m in dict.fromkeys(default_slots)
            if m in METRICS and METRICS[m]["view"] in avail and m not in hidden_base
        ]

    if not selected:
        fallback_metric = next(
            (m for m in ORDER if m in METRICS and METRICS[m]["view"] in avail),
            next((m for m in ALL_VIEWS if m in METRICS and METRICS[m]["view"] in avail), None),
        )
        if fallback_metric is None:
            return None
        filtered_html = (
            f'<main class="{default_tmpl["layout"]}">'
            f'<section data-metric="{fallback_metric}" data-display="both"></section></main>'
        )
        filtered_contract = data_contract(dash_result, metrics=[fallback_metric])
        base_dash = revenue_interactive.presentation(
            dash_result,
            template=filtered_html,
            contract=filtered_contract,
            theme=dict(resolved_theme) if isinstance(resolved_theme, Mapping) else None,
        )
        base_dash["cards"] = {}
        if isinstance(base_dash.get("template"), dict):
            base_dash["template"] = {**base_dash["template"], "slots": []}
    else:
        filtered_html = (
            f'<main class="{default_tmpl["layout"]}">'
            + "".join(f'<section data-metric="{m}" data-display="both"></section>' for m in selected)
            + "</main>"
        )
        filtered_contract = data_contract(dash_result, metrics=selected)
        base_dash = revenue_interactive.presentation(
            dash_result,
            template=filtered_html,
            contract=filtered_contract,
            theme=dict(resolved_theme) if isinstance(resolved_theme, Mapping) else None,
        )

    bv = base_views if isinstance(base_views, Mapping) else {}
    if not preserve_overview_for_blocks:
        if bv.get("story") is False:
            base_dash.pop("hero", None)
        if bv.get("kpi_strip") is False:
            base_dash.pop("executive_kpis", None)
        elif bv.get("hidden_kpis") and isinstance(base_dash.get("executive_kpis"), list):
            hidden_kpis = set(bv["hidden_kpis"])
            filtered_kpis = [k for k in base_dash["executive_kpis"] if k.get("id") not in hidden_kpis]
            if filtered_kpis:
                base_dash["executive_kpis"] = filtered_kpis
            else:
                base_dash.pop("executive_kpis", None)
        if bv.get("attention_strip") is False:
            base_dash.pop("attention_signals", None)

    if isinstance(resolved_theme, Mapping):
        base_dash["theme"] = dict(resolved_theme)
    if isinstance(base_dash.get("header"), dict):
        base_dash["header"]["title"] = effective_title
    if isinstance(dash_result.get("goals_entry_points"), Mapping):
        base_dash["goals_entry_points"] = dict(dash_result["goals_entry_points"])
    return base_dash


__all__ = [
    "ALL_VIEWS",
    "DEFAULT_CARDS",
    "METRICS",
    "ORDER",
    "build_base_dashboard",
    "data_contract",
    "default_html",
    "insight_recommendations",
    "revenue_interactive",
    "revenue_overview_display",
    "sanitize_template",
]
