"""Schema, default config, scenarios, Tier-1 views, 3-phase BYO-token workflows, and context for sales_forecast@v1."""

from __future__ import annotations

from typing import Any

SALES_FORECAST_DEFAULT_CONFIG: dict[str, Any] = {
    "program_slug": "default",
    "forecast_period": "quarterly",
    "primary_call_category": "most_likely",
    "cadence": "weekly",
    "final_due_weekday": 2,
    "final_due_time_local": "17:00",
    "default_layer_offset_hours": 24,
    "business_days_only": True,
    "agenda_weights": {
        "model_gap_weight": 1.0,
        "wow_drop_weight": 1.5,
        "risk_weight": 1.0,
        "overdue_bonus": 50000.0,
    },
    "max_docket_deals": 25,
    "min_docket_deal_amount": None,
    "movement_window_mode": "since_last_locked_cycle",
    "include_mbr_context": True,
    "slip_discount_pct": 0.0,
    "win_rate_multiplier": 1.0,
    "min_stage_sample": 3,
    "lookback_days": 365,
    "include_create_and_close": True,
    "current_quarter_only": True,
    "stage_prior_strength": 5.0,
    "slip_prior_strength": 5.0,
    "past_due_factor": 0.70,
    "stagnation_days": 21,
    "stagnation_multiplier": 2.0,
    "stagnation_penalty": 0.80,
    "min_push_count": 2,
    "min_play_deal_amount": None,
    "model_gap_pct": 15.0,
    "concentration_pct": 35.0,
    "concentration_threshold_pct": 35.0,
    "variance_gap_threshold_pct": 10.0,
    "backtest_quarters": 4,
    "exclude_deal_types": [],
    "min_deal_amount": None,
    "custom_play_queries": [],
}

# Internal sub-engine defaults kept in sync cleanly.
ML_FORECAST_DEFAULT_CONFIG: dict[str, Any] = {
    "forecast_period": "quarterly",
    "slip_discount_pct": 0,
    "win_rate_multiplier": 1.0,
    "min_stage_sample": 3,
    "lookback_days": 365,
    "include_create_and_close": True,
    "current_quarter_only": True,
    "stage_prior_strength": 5.0,
    "slip_prior_strength": 5.0,
    "past_due_factor": 0.70,
    "stagnation_multiplier": 2.0,
    "stagnation_penalty": 0.80,
    "concentration_threshold_pct": 35.0,
    "backtest_quarters": 4,
}

HUMAN_FORECAST_DEFAULT_CONFIG: dict[str, Any] = {
    "program_slug": "default",
    "forecast_period": "quarterly",
    "primary_call_category": "most_likely",
    "variance_gap_threshold_pct": 10.0,
    "cadence": "weekly",
    "final_due_weekday": 2,
    "final_due_time_local": "17:00",
    "default_layer_offset_hours": 24,
    "business_days_only": True,
}

SALES_FORECAST_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_slug": {
            "type": "string",
            "default": "default",
            "tier": "advanced",
            "description": "Forecast program slug configured via manage_forecast(action='configure').",
        },
        "forecast_period": {
            "type": "string",
            "enum": ["quarterly", "monthly"],
            "default": "quarterly",
            "tier": "basic",
            "description": "Target forecast horizon (quarterly default or monthly).",
        },
        "primary_call_category": {
            "type": "string",
            "enum": ["commit", "most_likely", "best_case"],
            "default": "most_likely",
            "tier": "basic",
            "description": "Primary forecast tier (Worst Case / Commit, Most Likely, or Best Case) used for the headline team call.",
        },
        "cadence": {
            "type": "string",
            "enum": ["weekly", "biweekly", "monthly"],
            "default": "weekly",
            "tier": "basic",
            "description": "How often forecast cycles run and lock (weekly, biweekly, or monthly).",
        },
        "final_due_weekday": {
            "type": "integer",
            "minimum": 0,
            "maximum": 6,
            "default": 2,
            "tier": "basic",
            "description": "Weekday when the final executive forecast locks (0=Mon .. 6=Sun).",
        },
        "final_due_time_local": {
            "type": "string",
            "default": "17:00",
            "tier": "basic",
            "description": "Local cutoff time (HH:MM) for the final executive forecast lock.",
        },
        "default_layer_offset_hours": {
            "type": "integer",
            "minimum": 0,
            "maximum": 168,
            "default": 24,
            "tier": "advanced",
            "description": "Cascading business-hour lead time per org layer below the executive lock.",
        },
        "business_days_only": {
            "type": "boolean",
            "default": True,
            "tier": "advanced",
            "description": "Skip weekends when computing cascading layer submission deadlines.",
        },
        "agenda_weights": {
            "type": "object",
            "tier": "advanced",
            "properties": {
                "model_gap_weight": {
                    "type": "number",
                    "minimum": 0,
                    "default": 1.0,
                    "tier": "advanced",
                    "description": "Priority weight on dollar spread between Human Call and Model P50.",
                },
                "wow_drop_weight": {
                    "type": "number",
                    "minimum": 0,
                    "default": 1.5,
                    "tier": "advanced",
                    "description": "Priority weight on week-over-week downward call revisions.",
                },
                "risk_weight": {
                    "type": "number",
                    "minimum": 0,
                    "default": 1.0,
                    "tier": "advanced",
                    "description": "Priority weight on open pipeline dollars flagged at risk.",
                },
                "overdue_bonus": {
                    "type": "number",
                    "minimum": 0,
                    "default": 50000.0,
                    "tier": "advanced",
                    "description": "Priority score boost applied to overdue or stale roll-up nodes.",
                },
            },
            "description": "Deterministic priority weights ranking leaders on the live forecast call agenda.",
        },
        "max_docket_deals": {
            "type": "integer",
            "minimum": 5,
            "maximum": 100,
            "default": 25,
            "tier": "advanced",
            "description": "Maximum number of high-priority open deals included in the inspection docket.",
        },
        "min_docket_deal_amount": {
            "type": ["number", "null"],
            "minimum": 0,
            "default": None,
            "tier": "advanced",
            "description": "Minimum deal size for the inspection docket (leave blank to adapt to team median deal size, capped at $25K).",
        },
        "movement_window_mode": {
            "type": "string",
            "enum": ["since_last_locked_cycle", "trailing_7d"],
            "default": "since_last_locked_cycle",
            "tier": "advanced",
            "description": "Comparison window for the What-Moved pipeline bridge (since last locked cycle or trailing 7 days).",
        },
        "include_mbr_context": {
            "type": "boolean",
            "default": True,
            "tier": "advanced",
            "description": "Include quarter-to-date win-rate context on the executive call brief.",
        },
        "slip_discount_pct": {
            "type": "number",
            "minimum": 0,
            "maximum": 80,
            "default": 0.0,
            "tier": "advanced",
            "description": "Extra slippage haircut (%) applied to open deal win odds and in-quarter new-deal velocity.",
        },
        "win_rate_multiplier": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 1.5,
            "default": 1.0,
            "tier": "advanced",
            "description": "Scenario multiplier applied to historical stage conversion rates (e.g. 1.1 for +10% upside).",
        },
        "min_stage_sample": {
            "type": "integer",
            "minimum": 1,
            "default": 3,
            "tier": "advanced",
            "description": "Minimum historical closed deals in a stage bucket before falling back to overall win rate.",
        },
        "lookback_days": {
            "type": "integer",
            "minimum": 30,
            "default": 365,
            "tier": "basic",
            "description": "Trailing lookback window (in days) of closed deals used to calibrate win probabilities.",
        },
        "include_create_and_close": {
            "type": "boolean",
            "default": True,
            "tier": "basic",
            "description": "Include expected bookings from new deals created and closed within the remaining quarter.",
        },
        "current_quarter_only": {
            "type": "boolean",
            "default": True,
            "tier": "basic",
            "description": "Limit open forecast pipeline strictly to current-quarter, past-due, and undated deals.",
        },
        "stage_prior_strength": {
            "type": "number",
            "minimum": 0,
            "maximum": 50,
            "default": 5.0,
            "tier": "advanced",
            "description": "Empirical Bayes smoothing weight pulling small stage samples toward the overall win rate.",
        },
        "slip_prior_strength": {
            "type": "number",
            "minimum": 0,
            "maximum": 50,
            "default": 5.0,
            "tier": "advanced",
            "description": "Empirical Bayes smoothing weight for cross-quarter slip-age conversion decay.",
        },
        "past_due_factor": {
            "type": "number",
            "minimum": 0.1,
            "maximum": 1.0,
            "default": 0.70,
            "tier": "advanced",
            "description": "Probability discount multiplier applied to open deals whose close date has already passed.",
        },
        "stagnation_days": {
            "type": "integer",
            "minimum": 5,
            "maximum": 180,
            "default": 21,
            "tier": "advanced",
            "description": "Days in the same stage before a late-stage deal triggers a stalled-commit risk alert.",
        },
        "stagnation_multiplier": {
            "type": "number",
            "minimum": 1.1,
            "maximum": 5.0,
            "default": 2.0,
            "tier": "advanced",
            "description": "Multiple of historical won stage dwell time before a deal is marked stage-stalled.",
        },
        "stagnation_penalty": {
            "type": "number",
            "minimum": 0.2,
            "maximum": 1.0,
            "default": 0.80,
            "tier": "advanced",
            "description": "Win-probability multiplier applied to deals flagged as stage-stalled.",
        },
        "min_push_count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "default": 2,
            "tier": "advanced",
            "description": "Cross-quarter close-date pushes required to flag a deal as a serial slipper.",
        },
        "min_play_deal_amount": {
            "type": ["number", "null"],
            "minimum": 0,
            "default": None,
            "tier": "advanced",
            "description": "Minimum deal size to trigger deal-backed risk alerts (leave blank to adapt to team median, capped at $25K).",
        },
        "model_gap_pct": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 100.0,
            "default": 15.0,
            "tier": "advanced",
            "description": "Percentage by which Human Call exceeds Model P50 before triggering an optimism audit signal.",
        },
        "concentration_pct": {
            "type": "number",
            "minimum": 10.0,
            "maximum": 90.0,
            "default": 35.0,
            "tier": "advanced",
            "description": "Share (%) of remaining quota gap above which a single deal triggers concentration risk.",
        },
        "concentration_threshold_pct": {
            "type": "number",
            "minimum": 10.0,
            "maximum": 90.0,
            "default": 35.0,
            "tier": "advanced",
            "description": "Share (%) of weighted open forecast above which a single deal is marked concentration_risk.",
        },
        "variance_gap_threshold_pct": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 50.0,
            "default": 10.0,
            "tier": "advanced",
            "description": "Percentage gap between Human Call and Model P50 that flags optimistic or sandbag variance.",
        },
        "backtest_quarters": {
            "type": "integer",
            "minimum": 0,
            "maximum": 8,
            "default": 4,
            "tier": "advanced",
            "description": "Number of completed prior fiscal quarters evaluated in the leak-free model backtest.",
        },
        "exclude_deal_types": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "tier": "basic",
            "description": "Deal types (for example renewals or services) excluded from all forecast calculations.",
        },
        "min_deal_amount": {
            "type": ["number", "null"],
            "default": None,
            "tier": "basic",
            "description": "Minimum deal size included in forecast calculations (leave blank to include all amounts).",
        },
        "custom_play_queries": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "tier": "advanced",
            "description": "Legacy Layer-3 SQL signal hooks (prefer slots.risk_flags for new customizations).",
        },
        "deal_filter_query": {
            "type": ["string", "null"],
            "default": None,
            "tier": "advanced",
            "description": "Legacy SQL deal-scope query ref (prefer slots.scope for new customizations).",
        },
    },
}

SALES_FORECAST_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "call_brief",
        "title": "Sales Forecast Brief",
        "description": "One-row executive summary reconciling Human Call, Worst/Best Case, Model P10/P50/P90 & Composite, Quota gap, WoW call delta, submission readiness, What-Moved delta, and top active risk signal.",
        "columns": [
            "program_slug", "cycle_id", "fiscal_period", "cycle_key", "cycle_label",
            "cycle_week_index", "cycle_status", "final_due_at", "timezone", "primary_call_category",
            "day_of_quarter", "total_days_in_quarter", "actor_scope_tier", "actor_node_key",
            "closed_won_qtd", "quota", "goal_basis", "manager_rollup_total",
            "raw_rep_quota_total", "org_buffer", "org_buffer_pct",
            "human_call", "human_commit", "human_best_case",
            "model_p50", "model_p10", "model_median", "model_p90",
            "top_deal_share_pct", "open_deal_count", "range_shape",
            "model_composite_p50", "model_composite_p10", "model_composite_p90",
            "model_create_and_close_est", "model_open_pipeline", "model_weighted_open",
            "model_pacing_run_rate_est", "model_tier", "brier_score", "overall_win_rate_pct",
            "human_vs_model_delta", "human_vs_quota_gap",
            "wow_call_delta", "submitted_nodes", "total_nodes", "overdue_nodes", "stale_nodes",
            "dollars_at_risk", "active_play_count", "top_play_headline",
            "movement_window_label", "net_pipeline_movement", "qtd_win_rate_pct",
            "overall_human_mape_pct", "overall_model_mape_pct",
        ],
        "column_types": [
            "text", "text", "text", "text", "text",
            "number", "text", "date", "text", "text",
            "number", "number", "text", "text",
            "number", "number", "text", "number",
            "number", "number", "number",
            "number", "number", "number",
            "number", "number", "number", "number",
            "number", "number", "text",
            "number", "number", "number",
            "number", "number", "number",
            "number", "text", "number", "number",
            "number", "number",
            "number", "number", "number", "number", "number",
            "number", "number", "text",
            "text", "number", "number",
            "number", "number",
        ],
    },
    {
        "id": "agenda_queue",
        "title": "Team Roll-Up & Prioritized Agenda",
        "description": "Arbitrary N-layer org hierarchy with quotas, closed-won, team roll-up calls, manager overrides, Model P10/P50/P90, WoW deltas, and Inspection Priority Score.",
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
        "column_types": [
            "number", "number", "text", "text", "number",
            "text", "text", "text", "number", "text",
            "number", "number", "number",
            "number", "number", "number", "number",
            "number", "number", "number", "text",
            "text", "text", "number", "number", "number",
            "number", "number", "number", "number", "number", "number", "number",
            "number", "date", "text",
            "text", "number", "boolean", "boolean", "boolean",
            "date", "number", "number", "number", "number", "number", "text",
            "text", "boolean", "json",
        ],
    },
    {
        "id": "deal_inspection_docket",
        "title": "Deal Inspection Docket & Model Odds",
        "description": "Prioritized open deals merging What-Moved deltas, Empirical Bayes win probability & risk flags, deal inspection questions, and live human verdicts.",
        "columns": [
            "docket_rank", "hubspot_id", "dealname", "owner_name", "owner_email",
            "dealstage", "amount", "close_date", "hubspot_category", "human_category",
            "human_verdict_note", "win_probability_pct", "expected_value", "risk_flag",
            "what_moved_bucket", "what_moved_delta", "what_moved_note",
            "play_type", "signal_detail", "inspection_question", "recommended_action",
            "slip_count", "days_in_stage", "concentration_pct", "hubspot_url",
            "calculation_trace",
        ],
        "column_types": [
            "number", "text", "text", "text", "text",
            "text", "number", "date", "text", "text",
            "text", "number", "number", "text",
            "text", "number", "text",
            "text", "text", "text", "text",
            "number", "number", "number", "text",
            "json",
        ],
    },
    {
        "id": "call_movement_summary",
        "title": "Since-Last-Call Pipeline Movement",
        "description": "Exact Decimal What-Moved bridge since the prior locked forecast cycle (or trailing 7 days), backed by bitemporal deal history.",
        "columns": ["step_id", "step", "amount", "gross_amount", "deal_count", "step_type"],
        "column_types": ["text", "text", "number", "number", "number", "text"],
    },
    {
        "id": "call_decisions_ledger",
        "title": "Live Call Decisions & Committed Actions",
        "description": "Recorded call overrides, deal verdicts, rationales, field notes, and committed follow-up actions for the active cycle (persisted strictly in ForkOps).",
        "columns": [
            "entry_type", "action_id", "node_key", "display_name", "owner_email", "hubspot_id",
            "category", "amount", "due_date", "status", "detail", "recorded_at",
        ],
        "column_types": [
            "text", "text", "text", "text", "text", "text",
            "text", "number", "date", "text", "text", "date",
        ],
    },
    {
        "id": "trailing_accuracy_panel",
        "title": "Weekly Call Stability & Trailing Accuracy",
        "description": "Last 4 weekly cycles' call stability paired with completed-quarter Human vs Model forecast accuracy.",
        "columns": [
            "panel_section", "fiscal_period", "cycle_label", "cycle_status",
            "human_call", "commit_amount", "actual_or_qtd", "wow_delta",
            "human_mape_pct", "human_bias_pct", "model_mape_pct", "commit_hit_rate_pct",
        ],
        "column_types": [
            "text", "text", "text", "text",
            "number", "number", "number", "number",
            "number", "number", "number", "number",
        ],
    },
]

SALES_FORECAST_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "standard_call",
        "title": "Weekly Forecast (Base)",
        "description": "Standard weekly forecast combining N-layer human roll-ups, Empirical Bayes stage+slip model, and since-last-lock movement.",
        "config": {
            "movement_window_mode": "since_last_locked_cycle",
            "max_docket_deals": 25,
            "slip_discount_pct": 0.0,
            "win_rate_multiplier": 1.0,
            "include_create_and_close": True,
        },
    },
    {
        "id": "conservative",
        "title": "Conservative (-15% slip)",
        "description": "Models 15% additional slippage across open pipeline and in-quarter create-and-close velocity.",
        "config": {
            "slip_discount_pct": 15.0,
            "win_rate_multiplier": 1.0,
            "include_create_and_close": True,
        },
    },
    {
        "id": "upside",
        "title": "Upside (+10% win rate)",
        "description": "Models a 10% conversion lift from executive deal focus across open pipeline.",
        "config": {
            "slip_discount_pct": 0.0,
            "win_rate_multiplier": 1.1,
            "include_create_and_close": True,
        },
    },
    {
        "id": "open_pipe_only",
        "title": "Open Pipe Only",
        "description": "Excludes in-quarter create-and-close velocity; models strictly from existing open pipeline.",
        "config": {
            "slip_discount_pct": 0.0,
            "win_rate_multiplier": 1.0,
            "include_create_and_close": False,
        },
    },
    {
        "id": "executive_deep_dive",
        "title": "Executive Deep Dive ($75K+)",
        "description": "Focuses the inspection docket strictly on large deals >= $75K with heavy Human-vs-Model gap weighting.",
        "config": {
            "min_docket_deal_amount": 75000.0,
            "max_docket_deals": 15,
            "agenda_weights": {
                "model_gap_weight": 2.0,
                "wow_drop_weight": 1.5,
                "risk_weight": 1.0,
                "overdue_bonus": 50000.0,
            },
        },
    },
    {
        "id": "end_of_quarter_war_room",
        "title": "End-of-Quarter War Room",
        "description": "Trailing 7-day movement bridge focused on floor-tier reliability and urgent closing risks.",
        "config": {
            "primary_call_category": "commit",
            "movement_window_mode": "trailing_7d",
            "min_docket_deal_amount": 15000.0,
            "max_docket_deals": 40,
        },
    },
]

SALES_FORECAST_DEFAULT_VIEWS: list[dict[str, Any]] = [
    {
        "id": "forecast_command_center",
        "title": "Sales Forecast",
        "mode": "blocks",
        "blocks": [
            {
                "id": "call_brief_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "call_brief",
                "items": [
                    {"label": "Team Call", "field": "human_call", "format": "money", "tone": "good"},
                    {"label": "Model P50", "field": "model_p50", "format": "money"},
                    {"label": "Call vs Model", "field": "human_vs_model_delta", "format": "signedMoney"},
                    {"label": "WoW Call Δ", "field": "wow_call_delta", "format": "signedMoney"},
                    {"label": "Dollars at Risk", "field": "dollars_at_risk", "format": "money", "tone": "warn"},
                    {"label": "Overdue", "field": "overdue_nodes", "format": "integer", "tone": "bad"},
                ],
            },
            {
                "id": "call_movement_waterfall",
                "kind": "waterfall",
                "span": 12,
                "title": "What Moved Since Last Call",
                "subtitle": "Exact Decimal open-pipeline movement bridge",
                "dataset": "call_movement_summary",
                "step_col": "step",
                "value_col": "amount",
                "type_col": "step_type",
                "format": "money",
            },
            {
                "id": "agenda_queue_table",
                "kind": "table",
                "span": 12,
                "title": "Team Roll-Up & Prioritized Agenda",
                "subtitle": "Ranked by Human-vs-Model gap, WoW drops, risk signals, and overdue/stale status",
                "dataset": "agenda_queue",
                "search": True,
                "page_size": 20,
                "columns": [
                    {"field": "priority_rank", "label": "#", "format": "integer", "align": "right"},
                    {"field": "display_name", "label": "Leader / Rep"},
                    {"field": "layer_label", "label": "Layer"},
                    {"field": "submission_status", "label": "Status", "format": "badge"},
                    {"field": "human_call", "label": "Call", "format": "money", "align": "right"},
                    {"field": "model_p50", "label": "Model P50", "format": "money", "align": "right"},
                    {"field": "human_vs_model_delta", "label": "vs Model", "format": "signedMoney", "align": "right"},
                    {"field": "dollars_at_risk", "label": "At Risk", "format": "money", "align": "right"},
                    {"field": "top_inspection_focus", "label": "Focus"},
                ],
            },
            {
                "id": "deal_docket_table",
                "kind": "table",
                "span": 12,
                "title": "Deal Inspection Docket",
                "subtitle": "Click any deal to open its governed HubSpot record",
                "dataset": "deal_inspection_docket",
                "search": True,
                "page_size": 20,
                "columns": [
                    {"field": "dealname", "label": "Deal", "format": "deal_link"},
                    {"field": "owner_name", "label": "Owner"},
                    {"field": "amount", "label": "Amount", "format": "money", "align": "right"},
                    {"field": "win_probability_pct", "label": "Win Prob", "format": "pct", "align": "right"},
                    {"field": "risk_flag", "label": "Risk", "format": "badge"},
                    {"field": "what_moved_bucket", "label": "Moved", "format": "badge"},
                    {"field": "inspection_question", "label": "Inspection Question"},
                ],
            },
        ],
    },
    {
        "id": "model_forecast",
        "title": "Model Forecast",
        "mode": "blocks",
        "blocks": [
            {
                "id": "model_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "call_brief",
                "items": [
                    {"label": "Model P50", "field": "model_p50", "format": "money"},
                    {"label": "Composite (+C&C)", "field": "model_composite_p50", "format": "money"},
                    {"label": "P10 Floor", "field": "model_p10", "format": "money"},
                    {"label": "P90 Upside", "field": "model_p90", "format": "money"},
                    {"label": "Closed Won QTD", "field": "closed_won_qtd", "format": "money"},
                    {"label": "Win Rate", "field": "overall_win_rate_pct", "format": "pct"},
                ],
            },
            {
                "id": "model_deals_table",
                "kind": "table",
                "span": 12,
                "title": "Scored Open Deals",
                "subtitle": "Empirical Bayes stage + slip win probability and risk classification",
                "dataset": "deal_inspection_docket",
                "search": True,
                "page_size": 20,
                "columns": [
                    {"field": "dealname", "label": "Deal", "format": "deal_link"},
                    {"field": "owner_name", "label": "Owner"},
                    {"field": "dealstage", "label": "Stage"},
                    {"field": "amount", "label": "Amount", "format": "money", "align": "right"},
                    {"field": "win_probability_pct", "label": "Win Prob", "format": "pct", "align": "right"},
                    {"field": "expected_value", "label": "Expected", "format": "money", "align": "right"},
                    {"field": "slip_count", "label": "Slips", "format": "integer", "align": "right"},
                    {"field": "days_in_stage", "label": "Dwell", "format": "days", "align": "right"},
                    {"field": "risk_flag", "label": "Risk", "format": "badge"},
                ],
            },
        ],
    },
    {
        "id": "decisions_and_accuracy",
        "title": "Decisions & Accuracy",
        "mode": "blocks",
        "blocks": [
            {
                "id": "call_readiness_callout",
                "kind": "callout",
                "span": 12,
                "dataset": "call_brief",
                "tone": "info",
                "template": (
                    "{{fiscal_period}} · {{cycle_label}} ({{cycle_status}}) · "
                    "{{submitted_nodes|integer}}/{{total_nodes|integer}} submitted "
                    "({{overdue_nodes|integer}} overdue, {{stale_nodes|integer}} stale) · "
                    "Trailing Human MAPE {{overall_human_mape_pct|pct}} · Model MAPE {{overall_model_mape_pct|pct}}."
                ),
            },
            {
                "id": "decisions_ledger_table",
                "kind": "table",
                "span": 12,
                "title": "Recorded Call Decisions & Committed Actions",
                "subtitle": "Persisted strictly in ForkOps Postgres via manage_forecast(action='submit')",
                "dataset": "call_decisions_ledger",
                "search": True,
                "page_size": 25,
                "columns": [
                    {"field": "entry_type", "label": "Type", "format": "badge"},
                    {"field": "display_name", "label": "Node"},
                    {"field": "owner_email", "label": "Owner"},
                    {"field": "category", "label": "Category", "format": "badge"},
                    {"field": "amount", "label": "Amount / Δ", "format": "signedMoney", "align": "right"},
                    {"field": "due_date", "label": "Due", "format": "date"},
                    {"field": "status", "label": "Status", "format": "badge"},
                    {"field": "detail", "label": "Decision / Action"},
                ],
            },
            {
                "id": "trailing_accuracy_table",
                "kind": "table",
                "span": 12,
                "title": "Weekly Call Stability & Trailing Forecast Accuracy",
                "dataset": "trailing_accuracy_panel",
                "page_size": 15,
                "columns": [
                    {"field": "panel_section", "label": "Section", "format": "badge"},
                    {"field": "cycle_label", "label": "Checkpoint"},
                    {"field": "cycle_status", "label": "Status", "format": "badge"},
                    {"field": "human_call", "label": "Call", "format": "money", "align": "right"},
                    {"field": "commit_amount", "label": "Floor", "format": "money", "align": "right"},
                    {"field": "actual_or_qtd", "label": "Actual / QTD", "format": "money", "align": "right"},
                    {"field": "human_mape_pct", "label": "Human MAPE", "format": "pct", "align": "right"},
                    {"field": "model_mape_pct", "label": "Model MAPE", "format": "pct", "align": "right"},
                ],
            },
        ],
    },
]

SALES_FORECAST_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "forecast_prepare",
        "title": "Phase 1 · Prepare Weekly Forecast Packet",
        "description": "Generate the pre-call executive packet: submission readiness chase list, model landing range, prioritized agenda, What-Moved summary, and top 3-5 deal inspection questions per leader.",
        "prompt_template": (
            "You are running Phase 1 (PREPARE) of the Weekly Sales Forecast using strictly the server-computed "
            "outputs of sales_forecast@v1 (zero manual arithmetic). Use the workspace's configured category_labels "
            "(default: Worst Case / Most Likely / Best Case). Produce a crisp Pre-Call Packet:\n"
            "1. Executive Snapshot (from call_brief): Closed Won QTD, Quota, Human Call vs Model P50 (and P10–P90 / Composite +C&C), WoW delta, and net What-Moved pipeline shift.\n"
            "2. Pre-Call Chase List (from agenda_queue): Flag every 'overdue' and 'stale_rollup' node first so leaders update before the call.\n"
            "3. Time-Boxed Agenda (from agenda_queue in priority_rank order): Allocate minutes to the top risk/variance leaders first.\n"
            "4. Deal Inspection Prep (from deal_inspection_docket): List the top 3-5 deals per prioritized leader with exact amount, win_probability_pct, what_moved_note, and inspection_question."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "brief",
    },
    {
        "id": "forecast_run",
        "title": "Phase 2 · Run Live Weekly Forecast Call",
        "description": "Interactive BYO-token live call facilitator stepping node-by-node through agenda_queue and persisting confirmed calls, deal verdicts, and action items via manage_forecast.",
        "prompt_template": (
            "You are facilitating Phase 2 (RUN LIVE) of the Weekly Sales Forecast inside the user's own LLM runtime. "
            "Use the workspace's configured category_labels (default: Worst Case / Most Likely / Best Case) and step through agenda_queue one node at a time in priority_rank order:\n"
            "1. Present that node's exact governed numbers (human_call, model_p50, human_vs_model_delta, wow_delta, manager_override_delta) "
            "plus its top 2-3 deals from deal_inspection_docket (with what_moved_note and inspection_question).\n"
            "2. Ask the leader for: (a) deal verdicts (category, risk_status, note), (b) revised 3-tier call + rationale, "
            "and (c) committed follow-up actions (owner_email, action, due_date, deal_hubspot_id).\n"
            "3. Immediately after the leader confirms each node, persist the update strictly in ForkOps (NEVER HubSpot) by calling:\n"
            "   manage_forecast(action='submit', program='default', payload={node_key, worst_case_amount, most_likely_amount, best_case_amount, rationale, deal_verdicts, call_actions, submission_kind})\n"
            "4. Re-run sales_forecast@v1 when requested to show live updated roll-ups and any newly stale parent roll-ups before moving to the next node."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner"],
        "output_format": "checklist",
    },
    {
        "id": "forecast_followup",
        "title": "Phase 3 · Lock Cycle & Post-Call Accountability Memo",
        "description": "Verify no stale roll-ups remain, guide explicit 2-step owner confirmation to lock the weekly cycle via manage_forecast(action='lock'), and publish the post-call executive memo.",
        "prompt_template": (
            "You are closing out Phase 3 (FOLLOW-UP) of the Weekly Sales Forecast using call_brief, agenda_queue, "
            "call_movement_summary, call_decisions_ledger, and trailing_accuracy_panel:\n"
            "1. Readiness Check: Explicitly flag any remaining 'stale_rollup' or 'overdue' nodes. Once the owner is ready to lock, "
            "call manage_forecast(action='lock', program='default', payload={fiscal_period, cycle_key}) to obtain the server confirmation summary, "
            "show it to the owner, and re-invoke with confirmation_token only after explicit owner confirmation.\n"
            "2. Executive Post-Call Memo: Final Call (using configured category_labels) vs Quota vs Model P50 (P10–P90), week-over-week bridge, "
            "and trailing Human vs Model accuracy.\n"
            "3. Accountability Table (from call_decisions_ledger): Every recorded deal verdict, override rationale, and committed follow-up action with owner, status, and due date.\n"
            "4. Next Week's Watch List: Top 3 deals/signals to inspect first on next week's call."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner"],
        "output_format": "memo",
    },
]

SALES_FORECAST_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Unified Sales Forecast package joining Empirical Bayes stage+slip quarter-end landing distributions "
        "(P10/P50/P90, create-and-close composite, pacing run-rate, multi-quarter backtesting), arbitrary N-layer "
        "human forecast roll-ups (cascading deadlines, manager judgment tracking, WoW waterfall, verdicts/actions, "
        "longitudinal accuracy), bitemporal since-last-call pipeline movement, and deal risk inspection signals. "
        "Zero ForkOps-billed LLM calls — all numbers compute deterministically server-side and live call decisions "
        "write strictly to ForkOps Postgres via manage_forecast (never HubSpot)."
    ),
    "workflows_guide": {
        "prepare": "run_workflow(package='sales_forecast', workflow='forecast_prepare')",
        "run": "run_workflow(package='sales_forecast', workflow='forecast_run')",
        "followup": "run_workflow(package='sales_forecast', workflow='forecast_followup')",
    },
    "reading_guidance": [
        "Every headline figure in call_brief reconciles identically across Human Roll-Up, Model P50/Composite, and What Moved.",
        "Always check overdue_nodes and stale_nodes before treating headline roll-ups as final.",
        "Respect the workspace's configured category_labels (default: Worst Case / Most Likely / Best Case).",
        "Use agenda_queue in priority_rank order to spend call time where variance and risk are highest.",
        "Persist calls, deal verdicts, and committed actions via manage_forecast(action='submit', ...) and lock weekly cycles via two-step confirmed manage_forecast(action='lock', ...).",
    ],
}
