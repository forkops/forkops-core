"""Canonical RevOps starter recipes for single-op `add_recipe` authoring.

Maintains 1:1 parity with `apps/mcp/ui/studio/adjacent-looks.js` and verified
`forkops_query.v_*` / `base:*` schemas so agents can materialize proven,
governed RevOps visualizations in a single `patch_package` operation.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

_RAW_RECIPES: tuple[dict[str, Any], ...] = (
    {
        "id": "us_state_heatmap",
        "title": "US State Heatmap (Closed-Won)",
        "description": "US choropleth map of closed-won revenue by normalized company_state_code over forkops_query.v_deals.",
        "category": "Pipeline & Deals (SQL)",
        "requires_base": False,
        "dataset_id": "us_state_bookings",
        "dataset": {
            "kind": "sql",
            "sql": (
                "SELECT company_state_code AS state, "
                "COALESCE(SUM(effective_amount), 0) AS won_amount, "
                "COUNT(*)::int AS won_count, "
                "ARRAY_AGG(hubspot_id) AS deal_ids "
                "FROM forkops_query.v_deals "
                "WHERE is_closed_won AND NOT is_excluded_deal_type AND company_state_code IS NOT NULL "
                "GROUP BY 1 ORDER BY 2 DESC"
            ),
        },
        "block": {
            "id": "us_state_heatmap",
            "kind": "geo_map",
            "span": 6,
            "title": "Closed-Won Revenue by US State",
            "dataset": "us_state_bookings",
            "map": "us_states",
            "region_col": "state",
            "value_col": "won_amount",
            "format": "compactMoney",
            "color_scale": "good",
            "tooltip_cols": ["won_count"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "stage_funnel",
        "title": "Open Pipeline by Stage Funnel",
        "description": "Ordered open-pipeline stage funnel joining forkops_query.v_deals and v_pipeline_stages.",
        "category": "Pipeline & Deals (SQL)",
        "requires_base": False,
        "dataset_id": "open_by_stage",
        "dataset": {
            "kind": "sql",
            "sql": (
                "SELECT COALESCE(s.stage_label, d.dealstage) AS stage, "
                "COALESCE(s.display_order, d.stage_order, 99) AS stage_order, "
                "COALESCE(SUM(d.effective_amount), 0) AS open_amount, "
                "COUNT(*)::int AS deal_count, "
                "ARRAY_AGG(d.hubspot_id) AS deal_ids "
                "FROM forkops_query.v_deals d "
                "LEFT JOIN forkops_query.v_pipeline_stages s "
                "ON (s.stage_id = d.dealstage_id OR s.stage_id = d.dealstage) "
                "AND s.pipeline_id = d.pipeline_id "
                "WHERE d.is_open AND NOT d.is_excluded_deal_type "
                "GROUP BY 1, 2 ORDER BY 2"
            ),
        },
        "block": {
            "id": "stage_funnel",
            "kind": "funnel",
            "span": 6,
            "title": "Open Pipeline by Stage",
            "dataset": "open_by_stage",
            "stage_col": "stage",
            "order_col": "stage_order",
            "value_col": "open_amount",
            "count_col": "deal_count",
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "rep_leaderboard",
        "title": "Closed-Won Leaderboard by Rep",
        "description": "Ranked horizontal bar chart of closed-won revenue by owner using calibrated effective_amount.",
        "category": "Pipeline & Deals (SQL)",
        "requires_base": False,
        "dataset_id": "rep_closed_won",
        "dataset": {
            "kind": "sql",
            "sql": (
                "SELECT COALESCE(owner_name, 'Unassigned') AS owner_name, "
                "COALESCE(SUM(effective_amount), 0) AS won_amount, "
                "COUNT(*)::int AS won_count, "
                "ARRAY_AGG(hubspot_id) AS deal_ids "
                "FROM forkops_query.v_deals "
                "WHERE is_closed_won AND NOT is_excluded_deal_type "
                "GROUP BY 1 ORDER BY 2 DESC"
            ),
        },
        "block": {
            "id": "rep_leaderboard",
            "kind": "bar",
            "span": 6,
            "title": "Closed-Won by Rep",
            "dataset": "rep_closed_won",
            "x": "owner_name",
            "y": "won_amount",
            "orientation": "horizontal",
            "variant": "ranked",
            "sort": "value_desc",
            "format": "compactMoney",
            "tooltip_cols": ["won_count"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "top_open_deals",
        "title": "Top Open Deals Table",
        "description": "Searchable, sortable table of the 25 largest open deals with verified HubSpot links.",
        "category": "Pipeline & Deals (SQL)",
        "requires_base": False,
        "dataset_id": "top_open_deals",
        "dataset": {
            "kind": "sql",
            "sql": (
                "SELECT hubspot_id, dealname, "
                "COALESCE(owner_name, 'Unassigned') AS owner_name, "
                "dealstage, effective_amount, closedate "
                "FROM forkops_query.v_deals "
                "WHERE is_open AND NOT is_excluded_deal_type "
                "ORDER BY effective_amount DESC LIMIT 25"
            ),
        },
        "block": {
            "id": "top_open_deals",
            "kind": "table",
            "span": 12,
            "title": "Top Open Deals",
            "dataset": "top_open_deals",
            "search": True,
            "sort": {"field": "effective_amount", "dir": "desc"},
            "columns": [
                {"field": "dealname", "label": "Deal", "format": "deal_link"},
                {"field": "owner_name", "label": "Owner"},
                {"field": "dealstage", "label": "Stage", "format": "badge"},
                {"field": "effective_amount", "label": "Amount", "format": "compactMoney", "align": "right"},
                {"field": "closedate", "label": "Close Date", "format": "date"},
            ],
            "deal_ids_col": "hubspot_id",
        },
    },
    {
        "id": "quarterly_bookings",
        "title": "Quarterly Bookings Trend",
        "description": "Closed-won revenue and deal count by fiscal quarter over forkops_query.v_deals.",
        "category": "Pipeline & Deals (SQL)",
        "requires_base": False,
        "dataset_id": "quarterly_bookings",
        "dataset": {
            "kind": "sql",
            "sql": (
                "SELECT fiscal_quarter, "
                "COALESCE(SUM(effective_amount), 0) AS won_amount, "
                "COUNT(*)::int AS won_count, "
                "ARRAY_AGG(hubspot_id) AS deal_ids "
                "FROM forkops_query.v_deals "
                "WHERE is_closed_won AND NOT is_excluded_deal_type AND fiscal_quarter IS NOT NULL "
                "GROUP BY 1 ORDER BY 1"
            ),
        },
        "block": {
            "id": "quarterly_bookings",
            "kind": "bar",
            "span": 6,
            "title": "Bookings by Fiscal Quarter",
            "dataset": "quarterly_bookings",
            "x": "fiscal_quarter",
            "y": "won_amount",
            "orientation": "vertical",
            "show_values": True,
            "format": "compactMoney",
            "tooltip_cols": ["won_count"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "win_loss_by_segment",
        "title": "Win Rate by Segment",
        "description": "Ranked horizontal win-rate bar chart powered by governed base:where_we_win (zero SQL).",
        "category": "Sales Analytics (Base)",
        "requires_base": True,
        "dataset_id": "base:where_we_win",
        "dataset": None,
        "block": {
            "id": "win_loss_by_segment",
            "kind": "bar",
            "span": 6,
            "title": "Win Rate by Segment",
            "dataset": "base:where_we_win",
            "x": "value",
            "y": "win_rate_pct",
            "orientation": "horizontal",
            "variant": "ranked",
            "sort": "value_desc",
            "format": "pct",
            "tooltip_cols": ["won_count", "closed_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "pacing_curve_compare",
        "title": "Bookings Pacing Curve",
        "description": "Cumulative bookings vs. prior quarter benchmark powered by governed base:pacing (zero SQL).",
        "category": "Sales Analytics (Base)",
        "requires_base": True,
        "dataset_id": "base:pacing",
        "dataset": None,
        "block": {
            "id": "pacing_curve_compare",
            "kind": "area",
            "span": 12,
            "title": "Bookings Pacing vs. Prior Quarter",
            "dataset": "base:pacing",
            "x": "day",
            "y": "bookings",
            "benchmark_col": "prior_quarter_bookings",
            "format": "compactMoney",
            "tooltip_cols": ["won_count", "plan_target"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "pipeline_bridge",
        "title": "Pipeline Movement Bridge",
        "description": "Waterfall bridge of starting, created, won, lost, and ending pipeline from base:pipeline_movement (zero SQL).",
        "category": "Sales Analytics (Base)",
        "requires_base": True,
        "dataset_id": "base:pipeline_movement",
        "dataset": None,
        "block": {
            "id": "pipeline_bridge",
            "kind": "waterfall",
            "span": 12,
            "title": "Pipeline Movement Bridge",
            "dataset": "base:pipeline_movement",
            "step_col": "label",
            "value_col": "signed_amount",
            "type_col": "waterfall_type",
            "tooltip_cols": ["count"],
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "rep_coverage",
        "title": "Rep Coverage vs. 3.0x Target",
        "description": "Ranked horizontal bullet bars comparing each rep against the 3.0x coverage mark from base:coverage (zero SQL).",
        "category": "Sales Analytics (Base)",
        "requires_base": True,
        "dataset_id": "base:coverage",
        "dataset": None,
        "block": {
            "id": "rep_coverage",
            "kind": "bar",
            "span": 6,
            "title": "Pipeline Coverage by Rep",
            "dataset": "base:coverage",
            "x": "name",
            "y": "coverage",
            "orientation": "horizontal",
            "variant": "bullet",
            "sort": "value_desc",
            "target": 3.0,
            "format": "multiple",
            "tooltip_cols": ["open_pipeline", "remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
    },
    {
        "id": "sales_trends_combo",
        "title": "Deal Size & Sales Cycle Trend",
        "description": "Dual-axis combo chart of average deal size and median cycle days by quarter from base:sales_trends (zero SQL).",
        "category": "Sales Analytics (Base)",
        "requires_base": True,
        "dataset_id": "base:sales_trends",
        "dataset": None,
        "block": {
            "id": "sales_trends_combo",
            "kind": "combo",
            "span": 6,
            "title": "Deal Size & Sales Cycle",
            "dataset": "base:sales_trends",
            "x": "quarter",
            "bar_y": "average_deal_size",
            "line_y": "median_cycle_days",
            "y_label": "Avg Deal Size",
            "y2_label": "Median Cycle (d)",
            "tooltip_cols": ["won_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
    },
)

RECIPES: dict[str, dict[str, Any]] = {r["id"]: deepcopy(r) for r in _RAW_RECIPES}


def list_recipes() -> list[dict[str, Any]]:
    """Return compact metadata for all canonical RevOps starter recipes."""
    out: list[dict[str, Any]] = []
    for r in _RAW_RECIPES:
        out.append({
            "id": r["id"],
            "title": r["title"],
            "description": r["description"],
            "category": r["category"],
            "kind": r["block"]["kind"],
            "span": int(r["block"].get("span", 12)),
            "dataset_id": r["dataset_id"],
            "requires_base": bool(r["requires_base"]),
            "uses_sql": r["dataset"] is not None,
        })
    return out


def resolve_recipe(
    recipe_id: str,
    *,
    block_id: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    span: int | str | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve a canonical recipe into `{dataset_id, dataset, block}` ready for insertion."""
    if not isinstance(recipe_id, str) or not recipe_id.strip():
        raise ValueError(f"recipe_id must be a non-empty string; available: {', '.join(RECIPES)}")
    key = recipe_id.strip()
    recipe = RECIPES.get(key)
    if recipe is None:
        raise ValueError(f"Unknown recipe {recipe_id!r}; available: {', '.join(RECIPES)}")

    dataset_id = str(recipe["dataset_id"])
    dataset = deepcopy(recipe["dataset"]) if recipe.get("dataset") is not None else None
    block = deepcopy(recipe["block"])

    if overrides is not None:
        if not isinstance(overrides, Mapping):
            raise ValueError("overrides must be an object")
        for k, v in overrides.items():
            if v is None:
                block.pop(k, None)
            else:
                block[k] = deepcopy(v)

    if block_id is not None:
        if not isinstance(block_id, str) or not block_id.strip():
            raise ValueError("block_id must be a non-empty string")
        block["id"] = block_id.strip()
    if title is not None:
        block["title"] = title
    if subtitle is not None:
        block["subtitle"] = subtitle
    if span is not None:
        block["span"] = span

    return {
        "dataset_id": dataset_id,
        "dataset": dataset,
        "block": block,
    }
