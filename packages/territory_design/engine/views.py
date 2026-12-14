"""Declarative default views, config schema, scenarios, workflows, and context for territory_design@v1."""

from __future__ import annotations

from typing import Any

TERRITORY_DESIGN_DEFAULT_CONFIG: dict[str, Any] = {
    "balance_dimension": "state",
    "max_reassignment_pct": 25,
    "include_unassigned": True,
}

_TERRITORY_DEFAULT_VIEW: dict[str, Any] = {
    "id": "territory_overview",
    "title": "Territory Plan",
    "mode": "blocks",
    "blocks": [
        {
            "id": "territory_balance",
            "kind": "dumbbell",
            "span": 7,
            "title": "Current vs Proposed Territory Load",
            "subtitle": "Open pipeline per rep before and after constrained rebalancing",
            "dataset": "territory_summary",
            "category_col": "rep",
            "start_col": "current_pipeline",
            "end_col": "proposed_pipeline",
            "start_label": "Current",
            "end_label": "Proposed",
            "format": "money",
            "tooltip_cols": ["current_deals", "proposed_deals", "vs_target_pct"],
        },
        {
            "id": "dimension_share",
            "kind": "bar",
            "span": 5,
            "title": "Open Pipeline by Dimension",
            "dataset": "dimension_breakdown",
            "x": "dimension",
            "y": "open_pipeline",
            "orientation": "horizontal",
            "format": "money",
            "tooltip_cols": ["open_deals", "share_pct"],
        },
        {
            "id": "allocation_table",
            "kind": "table",
            "span": 12,
            "title": "Before vs Proposed Allocation",
            "dataset": "territory_summary",
            "search": True,
            "page_size": 20,
            "columns": [
                {"field": "rep", "label": "Rep / Territory"},
                {"field": "current_deals", "label": "Cur Deals", "format": "count", "align": "right"},
                {"field": "current_pipeline", "label": "Current", "format": "money", "align": "right"},
                {"field": "proposed_deals", "label": "New Deals", "format": "count", "align": "right"},
                {"field": "proposed_pipeline", "label": "Proposed", "format": "money", "align": "right"},
                {"field": "delta_pipeline", "label": "Delta", "format": "signedMoney", "align": "right"},
            ],
        },
        {
            "id": "reassignments",
            "kind": "table",
            "span": 12,
            "title": "Proposed Reassignments",
            "subtitle": "Click any deal to open the source HubSpot record",
            "dataset": "reassignment_proposals",
            "search": True,
            "page_size": 20,
            "collapsible": True,
            "columns": [
                {"field": "dealname", "label": "Deal", "format": "deal_link"},
                {"field": "dimension", "label": "Segment / Geo"},
                {"field": "current_owner", "label": "From"},
                {"field": "proposed_owner", "label": "To"},
                {"field": "amount", "label": "Amount", "format": "money", "align": "right"},
                {"field": "reason", "label": "Rationale"},
            ],
        },
    ],
}

TERRITORY_DESIGN_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "balance_dimension": {"type": "string", "enum": ["state", "industry", "segment"], "default": "state"},
        "target_rep_count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "description": "Optional headcount target to simulate adding open AE reqs.",
        },
        "max_reassignment_pct": {
            "type": "number",
            "minimum": 0,
            "maximum": 100,
            "default": 25,
            "description": "Maximum % of open deals eligible to move.",
        },
        "include_unassigned": {"type": "boolean", "default": True},
        "exclude_deal_types": {"type": "array", "items": {"type": "string"}},
        "min_deal_amount": {"type": "number"},
        "deal_filter_query": {
            "type": ["string", "null"],
            "default": None,
            "description": "Optional SQL compute hook referencing spec.queries returning hubspot_id to scope open territory deals.",
        },
    },
}

TERRITORY_DESIGN_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "territory_summary",
        "title": "Territory Load & Proposed Balance",
        "description": "Per-rep current vs proposed pipeline, deal count, and variance to target.",
        "columns": [
            "rep", "rep_email", "current_deals", "current_pipeline",
            "proposed_deals", "proposed_pipeline", "delta_pipeline", "vs_target_pct",
        ],
        "column_types": ["text", "text", "number", "number", "number", "number", "number", "number"],
    },
    {
        "id": "dimension_breakdown",
        "title": "Pipeline by Dimension",
        "description": "Open pipeline share by state, industry, or segment.",
        "columns": ["dimension", "open_deals", "open_pipeline", "share_pct"],
        "column_types": ["text", "number", "number", "number"],
    },
    {
        "id": "reassignment_proposals",
        "title": "Proposed Reassignments",
        "description": "Specific opportunities recommended to move under the churn cap.",
        "columns": ["hubspot_id", "dealname", "dimension", "current_owner", "proposed_owner", "amount", "reason"],
        "column_types": ["text", "text", "text", "text", "text", "number", "text"],
    },
]

TERRITORY_DESIGN_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "current_balance",
        "title": "Audit Current (0% moves)",
        "description": "Measure current territory imbalance without reassigning existing deals.",
        "config": {"max_reassignment_pct": 0},
    },
    {
        "id": "balanced_reallocation",
        "title": "Rebalance (<=25% moves)",
        "description": "Minimize pipeline imbalance while capping disruption at 25% of open deals.",
        "config": {"max_reassignment_pct": 25},
    },
    {
        "id": "add_2_aes",
        "title": "Hire +2 AEs",
        "description": "Simulate carving balanced books for 2 new AE hires.",
        "config": {"max_reassignment_pct": 40, "target_rep_count": 5},
    },
]

TERRITORY_DESIGN_DEFAULT_VIEWS: list[dict[str, Any]] = [_TERRITORY_DEFAULT_VIEW]

TERRITORY_DESIGN_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "territory_rebalance_plan",
        "title": "Territory Rebalance Memo",
        "description": "Draft a leadership memo summarizing territory imbalance, proposed account moves, and rep disruption impact.",
        "prompt_template": (
            "Using the governed territory_summary, dimension_breakdown, and reassignment_proposals outputs, "
            "write an executive Territory Rebalance Memo summarizing before/after imbalance ratios, "
            "rep impact, and recommended next steps."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "memo",
    },
]

TERRITORY_DESIGN_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Deterministic load-balancing across active reps (and optional open AE reqs) "
        "minimizing absolute deviation from equal target pipeline subject to max_reassignment_pct."
    ),
    "cannot_compute": "Requires at least 1 active rep and 1 open deal in the selected pipeline.",
    "reading_guidance": [
        "Quote before/after imbalance ratios, target pipeline per rep, and exact reassignment counts from diagnostics.",
        "Never modify HubSpot directly; treat reassignment_proposals as a governed plan for leadership review.",
    ],
}
