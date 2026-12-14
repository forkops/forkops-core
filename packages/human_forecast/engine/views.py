"""Schema, default config, scenarios, workflows, context, and Tier-1 views for human_forecast@v1."""

from __future__ import annotations

from typing import Any

HUMAN_FORECAST_DEFAULT_CONFIG: dict[str, Any] = {
    "program_slug": "default",
    "primary_call_category": "most_likely",
    "variance_gap_threshold_pct": 10.0,
    "cadence": "weekly",
    "final_due_weekday": 2,
    "final_due_time_local": "17:00",
    "default_layer_offset_hours": 24,
    "business_days_only": True,
}

HUMAN_FORECAST_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_slug": {
            "type": "string",
            "default": "default",
            "description": "Forecast program slug configured via manage_forecast(action='configure').",
        },
        "primary_call_category": {
            "type": "string",
            "enum": ["commit", "most_likely", "best_case"],
            "default": "most_likely",
            "description": "Forecast category treated as the headline Call for roll-ups, variance, and accuracy.",
        },
        "variance_gap_threshold_pct": {
            "type": "number",
            "minimum": 1,
            "maximum": 50,
            "default": 10.0,
            "description": "Human-vs-Model variance % threshold for optimistic_gap / sandbag_gap flags.",
        },
        "cadence": {
            "type": "string",
            "enum": ["weekly", "biweekly", "monthly"],
            "default": "weekly",
            "description": "Default cadence fallback when no custom program is configured yet.",
        },
        "final_due_weekday": {
            "type": "integer",
            "minimum": 0,
            "maximum": 6,
            "default": 2,
            "description": "Final executive roll-up due weekday (0=Mon..6=Sun; default 2=Wednesday).",
        },
        "final_due_time_local": {
            "type": "string",
            "default": "17:00",
            "description": "Final roll-up local wall-clock due time (HH:MM).",
        },
        "default_layer_offset_hours": {
            "type": "integer",
            "minimum": 0,
            "maximum": 168,
            "default": 24,
            "description": "Default hours earlier each lower org layer is due relative to the layer above it.",
        },
        "business_days_only": {
            "type": "boolean",
            "default": True,
            "description": "Skip weekends when stepping cascading layer due dates backwards.",
        },
        "exclude_deal_types": {"type": "array", "items": {"type": "string"}},
        "min_deal_amount": {"type": "number"},
        "deal_filter_query": {
            "type": ["string", "null"],
            "default": None,
            "description": "Optional SQL compute hook referencing spec.queries returning hubspot_id to scope deals.",
        },
    },
}

HUMAN_FORECAST_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "rollup_summary",
        "title": "Forecast Roll-Up Summary",
        "description": "Headline org Call (Commit / Most Likely / Best Case), gap to quota, WoW delta, vs Model P50 delta, submission readiness, and trailing accuracy.",
        "columns": [
            "program_slug",
            "fiscal_period",
            "cycle_key",
            "cycle_label",
            "cycle_week_index",
            "cycle_status",
            "hierarchy_mode",
            "final_due_at",
            "timezone",
            "primary_call_category",
            "day_of_quarter",
            "total_days_in_quarter",
            "actor_scope_tier",
            "actor_node_key",
            "closed_won_qtd",
            "quota",
            "commit_amount",
            "most_likely_amount",
            "best_case_amount",
            "headline_call",
            "gap_to_quota",
            "wow_delta",
            "model_p10",
            "model_p50",
            "model_median",
            "model_p90",
            "top_deal_share_pct",
            "open_deal_count",
            "range_shape",
            "vs_model_delta",
            "manager_override_delta",
            "submitted_nodes",
            "total_nodes",
            "submission_completion_pct",
            "overdue_nodes",
            "stale_nodes",
            "overall_mape_pct",
            "overall_bias_pct",
            "commit_hit_rate_pct",
            "avg_override_value_add_pct",
        ],
        "column_types": [
            "text", "text", "text", "text", "number", "text", "text", "date",
            "text", "text", "number", "number", "text", "text",
            "number", "number", "number", "number", "number", "number",
            "number", "number", "number", "number", "number", "number", "number", "text", "number", "number", "number",
            "number", "number", "number", "number", "number",
            "number", "number", "number", "number",
        ],
    },
    {
        "id": "hierarchy_rollup",
        "title": "N-Layer Hierarchy Roll-Up",
        "description": "Arbitrary-depth org tree roll-up with HubSpot bottom-up baseline, children roll-up sum, submitted call, manager override delta, cascading due timestamp, and submission status.",
        "columns": [
            "node_key",
            "parent_node_key",
            "layer_depth",
            "layer_label",
            "node_type",
            "display_name",
            "owner_email",
            "quota",
            "closed_won_qtd",
            "hubspot_bottom_up",
            "children_rollup_commit",
            "children_rollup_most_likely",
            "children_rollup_best_case",
            "children_rollup_call",
            "submitted_call",
            "manager_override_delta",
            "children_submitted_count",
            "children_total_count",
            "commit_amount",
            "most_likely_amount",
            "best_case_amount",
            "gap_to_quota",
            "wow_delta",
            "due_at",
            "submission_status",
            "call_source",
            "rationale",
            "submission_version",
            "has_submission",
            "is_fallback",
            "has_assessment",
            "submitted_at",
            "submitted_by_email",
            "model_p10",
            "model_p50",
            "model_median",
            "model_p90",
            "top_deal_share_pct",
            "open_deal_count",
            "range_shape",
            "claude_thread_url",
            "has_claude_thread",
            "field_insights",
        ],
        "column_types": [
            "text", "text", "number", "text", "text", "text", "text",
            "number", "number", "number",
            "number", "number", "number", "number", "number", "number", "number", "number",
            "number", "number", "number", "number", "number",
            "date", "text", "text", "text",
            "number", "boolean", "boolean", "boolean", "date", "text",
            "number", "number", "number", "number", "number", "number", "text",
            "text", "boolean", "json",
        ],
    },
    {
        "id": "wow_waterfall",
        "title": "Week-over-Week Call Waterfall",
        "description": "Bridge from prior cycle Call to current Call across Closed Won additions, pipeline/rep shifts, and manager overrides.",
        "columns": ["step", "amount", "step_type"],
        "column_types": ["text", "number", "text"],
    },
    {
        "id": "human_vs_model",
        "title": "Human Call vs Model P50",
        "description": "Node-by-node variance between Human Call and empirical ml_forecast@v1 P50 landing.",
        "columns": [
            "node_key",
            "display_name",
            "layer_label",
            "human_call",
            "model_p50",
            "variance_dollars",
            "variance_pct",
            "flag",
        ],
        "column_types": ["text", "text", "text", "number", "number", "number", "number", "text"],
    },
    {
        "id": "forecast_accuracy",
        "title": "Longitudinal Forecast Accuracy Ledger",
        "description": "Historical accuracy by node, layer depth, and week-of-quarter across completed locked quarters (MAPE, signed bias, commit hit rate, and manager override value-add).",
        "columns": [
            "fiscal_period",
            "cycle_key",
            "cycle_week_index",
            "node_key",
            "display_name",
            "layer_depth",
            "layer_label",
            "actual_closed_won",
            "submitted_call",
            "commit_amount",
            "children_rollup_call",
            "abs_error_pct",
            "signed_bias_pct",
            "commit_hit",
            "override_value_add_pct",
        ],
        "column_types": [
            "text", "text", "number", "text", "text", "number", "text",
            "number", "number", "number", "number", "number", "number", "text", "number",
        ],
    },
]

HUMAN_FORECAST_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "most_likely",
        "title": "Most Likely Call",
        "description": "Evaluates org roll-ups, WoW bridge, and Human-vs-Model variance on Most Likely.",
        "config": {"primary_call_category": "most_likely"},
    },
    {
        "id": "commit_only",
        "title": "Commit View",
        "description": "Evaluates org roll-ups and gap to quota strictly on Commit.",
        "config": {"primary_call_category": "commit"},
    },
    {
        "id": "best_case",
        "title": "Best Case Upside",
        "description": "Evaluates org roll-ups on Best Case upside.",
        "config": {"primary_call_category": "best_case"},
    },
]

HUMAN_FORECAST_DEFAULT_VIEWS: list[dict[str, Any]] = [
    {
        "id": "rollup_overview",
        "title": "Forecast Roll-Up",
        "mode": "blocks",
        "blocks": [
            {
                "id": "rollup_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "rollup_summary",
                "items": [
                    {"label": "Headline Call", "field": "headline_call", "format": "money", "tone": "good"},
                    {"label": "Commit", "field": "commit_amount", "format": "money"},
                    {"label": "Best Case", "field": "best_case_amount", "format": "money"},
                    {"label": "vs Model P50", "field": "vs_model_delta", "format": "signedMoney"},
                    {"label": "Manager Override", "field": "manager_override_delta", "format": "signedMoney"},
                    {"label": "Submitted", "field": "submission_completion_pct", "format": "pct"},
                ],
            },
            {
                "id": "wow_bridge",
                "kind": "waterfall",
                "span": 6,
                "title": "Week-over-Week Call Movement",
                "subtitle": "Prior cycle Call to current Call bridge",
                "dataset": "wow_waterfall",
                "step_col": "step",
                "value_col": "amount",
                "type_col": "step_type",
                "format": "money",
            },
            {
                "id": "human_model_dumbbell",
                "kind": "dumbbell",
                "span": 6,
                "title": "Human Call vs Model P50",
                "subtitle": "Comparing team judgment against empirical pipeline math",
                "dataset": "human_vs_model",
                "category_col": "display_name",
                "start_col": "model_p50",
                "end_col": "human_call",
                "start_label": "Model P50",
                "end_label": "Human Call",
                "format": "money",
                "tooltip_cols": ["layer_label", "variance_dollars", "variance_pct", "flag"],
            },
            {
                "id": "hierarchy_table",
                "kind": "table",
                "span": 12,
                "title": "Org Hierarchy Roll-Up & Deadlines",
                "subtitle": "Arbitrary N-layer roll-up with manager overrides and cascading due status",
                "dataset": "hierarchy_rollup",
                "search": True,
                "page_size": 30,
                "columns": [
                    {"field": "display_name", "label": "Org / Rep"},
                    {"field": "layer_label", "label": "Layer"},
                    {"field": "closed_won_qtd", "label": "Closed QTD", "format": "money", "align": "right"},
                    {"field": "commit_amount", "label": "Commit", "format": "money", "align": "right"},
                    {"field": "most_likely_amount", "label": "Most Likely", "format": "money", "align": "right"},
                    {"field": "best_case_amount", "label": "Best Case", "format": "money", "align": "right"},
                    {"field": "manager_override_delta", "label": "Override", "format": "signedMoney", "align": "right"},
                    {"field": "wow_delta", "label": "WoW", "format": "signedMoney", "align": "right"},
                    {"field": "submission_status", "label": "Status", "format": "badge"},
                ],
            },
        ],
    },
    {
        "id": "accuracy_ledger",
        "title": "Accuracy Ledger",
        "mode": "blocks",
        "blocks": [
            {
                "id": "accuracy_callout",
                "kind": "callout",
                "span": 12,
                "dataset": "rollup_summary",
                "tone": "info",
                "template": (
                    "Cycle {{cycle_label}} ({{cycle_status}}) · {{submitted_nodes|integer}}/{{total_nodes|integer}} "
                    "submitted ({{overdue_nodes|integer}} overdue, {{stale_nodes|integer}} stale rollups) · "
                    "Historical MAPE {{overall_mape_pct|pct}} · Commit hit rate {{commit_hit_rate_pct|pct}}."
                ),
            },
            {
                "id": "human_vs_model_table",
                "kind": "table",
                "span": 12,
                "title": "Human vs Model Variance Audit",
                "dataset": "human_vs_model",
                "search": True,
                "page_size": 25,
                "columns": [
                    {"field": "display_name", "label": "Org / Rep"},
                    {"field": "layer_label", "label": "Layer"},
                    {"field": "human_call", "label": "Human Call", "format": "money", "align": "right"},
                    {"field": "model_p50", "label": "Model P50", "format": "money", "align": "right"},
                    {"field": "variance_dollars", "label": "Variance $", "format": "signedMoney", "align": "right"},
                    {"field": "variance_pct", "label": "Variance %", "format": "pct", "align": "right"},
                    {"field": "flag", "label": "Signal", "format": "badge"},
                ],
            },
            {
                "id": "accuracy_history_table",
                "kind": "table",
                "span": 12,
                "title": "Longitudinal Forecast Accuracy",
                "subtitle": "Locked weekly calls vs actual quarter bookings (positive override value-add = manager improved accuracy)",
                "dataset": "forecast_accuracy",
                "search": True,
                "page_size": 25,
                "collapsible": True,
                "columns": [
                    {"field": "fiscal_period", "label": "Period"},
                    {"field": "cycle_week_index", "label": "Wk", "format": "integer", "align": "right"},
                    {"field": "display_name", "label": "Org / Rep"},
                    {"field": "layer_label", "label": "Layer"},
                    {"field": "actual_closed_won", "label": "Actual", "format": "money", "align": "right"},
                    {"field": "submitted_call", "label": "Call", "format": "money", "align": "right"},
                    {"field": "abs_error_pct", "label": "Abs Err %", "format": "pct", "align": "right"},
                    {"field": "signed_bias_pct", "label": "Bias %", "format": "pct", "align": "right"},
                    {"field": "commit_hit", "label": "Commit Hit", "format": "badge"},
                    {"field": "override_value_add_pct", "label": "Override Lift", "format": "pts", "align": "right"},
                ],
            },
        ],
    },
]

HUMAN_FORECAST_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "chase_overdue_submissions",
        "title": "Chase Overdue & Stale Roll-Ups",
        "description": "Identify overdue reps/managers and stale parent roll-ups based on cascading layer deadlines, and draft crisp reminder messages.",
        "prompt_template": (
            "Using rollup_summary and hierarchy_rollup, list every node whose submission_status is "
            "'overdue', 'stale_rollup', or 'due_soon' in exact deadline order (due_at), explain what is "
            "blocking the final roll-up, and draft concise Slack/email nudges. Remind users they can submit "
            "updates via manage_forecast(action='submit', ...)."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "brief",
    },
    {
        "id": "manager_override_review",
        "title": "Manager Override & Bias Review",
        "description": "Audit where leaders are calling above or below their team roll-ups and empirical model P50, grounded in historical accuracy.",
        "prompt_template": (
            "Using hierarchy_rollup, human_vs_model, and forecast_accuracy, highlight the largest "
            "manager_override_delta judgments, largest Human-vs-Model gaps (optimistic_gap / sandbag_gap), "
            "and whether each leader's historical override_value_add_pct has improved or hurt accuracy."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "memo",
    },
]

HUMAN_FORECAST_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Clari-style bottom-up human forecasting stored in ForkOps Postgres (zero writes to HubSpot). "
        "Supports arbitrary N-layer org hierarchies, configurable weekly/biweekly/monthly cadence with "
        "cascading layer deadlines (e.g., Wed exec -> Tue VP -> Mon Manager -> Fri Rep), immutable weekly "
        "submission versions, exact Decimal manager override deltas, WoW movement bridges, Human-vs-Model "
        "variance against ml_forecast@v1, and longitudinal accuracy scoring across locked quarters."
    ),
    "cannot_compute": (
        "When no custom hierarchy is configured yet, derives a read-only Day-1 2-layer tree from synced "
        "HubSpot reps (hierarchy_mode='auto_derived'). Longitudinal forecast_accuracy returns cannot_compute "
        "until at least one completed fiscal quarter has a locked cycle."
    ),
    "manage_forecast_usage": {
        "configure": "manage_forecast(action='configure', program='default', payload={title, cadence, final_due_weekday, final_due_time_local, timezone, default_layer_offset_hours, business_days_only, primary_call_category, nodes: [{node_key, parent_key, layer_label, node_type, display_name, owner_email, due_offset_hours?}]})",
        "submit": "manage_forecast(action='submit', program='default', payload={node_key, commit_amount?, most_likely_amount?, best_case_amount?, rationale?, deal_verdicts?, call_actions?, fiscal_period?, cycle_key?, source?})",
        "lock": "manage_forecast(action='lock', program='default', payload={fiscal_period?, cycle_key?})",
    },
    "reading_guidance": [
        "Always distinguish submitted human calls from children_rollup_call and hubspot_baseline fallbacks.",
        "Surface overdue and stale_rollup nodes before presenting headline totals as final.",
        "Pair headline human Call with manager_override_delta and vs_model_delta (Human vs ml_forecast P50).",
        "Never write forecasts to HubSpot; use manage_forecast to configure hierarchies, submit calls, or lock weekly cycles in ForkOps.",
    ],
}
