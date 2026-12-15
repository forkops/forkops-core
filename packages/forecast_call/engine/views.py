"""Schema, default config, scenarios, Tier-1 views, 3-phase BYO-token call workflows, and context for forecast_call@v1."""

from __future__ import annotations

from typing import Any

FORECAST_CALL_DEFAULT_CONFIG: dict[str, Any] = {
    "program_slug": "default",
    "primary_call_category": "most_likely",
    "agenda_weights": {
        "model_gap_weight": 1.0,
        "wow_drop_weight": 1.5,
        "risk_weight": 1.0,
        "overdue_bonus": 50000.0,
    },
    "max_docket_deals": 25,
    "min_docket_deal_amount": 25000.0,
    "movement_window_mode": "since_last_locked_cycle",
    "include_mbr_context": True,
    "slip_discount_pct": 0.0,
    "win_rate_multiplier": 1.0,
    "stagnation_days": 21,
    "stagnation_multiplier": 2.0,
    "min_push_count": 2,
    "min_play_deal_amount": 25000.0,
    "model_gap_pct": 15.0,
    "concentration_pct": 35.0,
    "variance_gap_threshold_pct": 10.0,
    "exclude_deal_types": [],
    "min_deal_amount": None,
    "custom_play_queries": [],
}

FORECAST_CALL_CONFIG_SCHEMA: dict[str, Any] = {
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
            "description": "Primary call category evaluated throughout the forecast call.",
        },
        "agenda_weights": {
            "type": "object",
            "properties": {
                "model_gap_weight": {"type": "number", "minimum": 0, "default": 1.0},
                "wow_drop_weight": {"type": "number", "minimum": 0, "default": 1.5},
                "risk_weight": {"type": "number", "minimum": 0, "default": 1.0},
                "overdue_bonus": {"type": "number", "minimum": 0, "default": 50000.0},
            },
            "description": "Deterministic priority weights ranking agenda_queue nodes for the live forecast call.",
        },
        "max_docket_deals": {
            "type": "integer",
            "minimum": 5,
            "maximum": 100,
            "default": 25,
            "description": "Maximum number of high-priority open deals in deal_inspection_docket.",
        },
        "min_docket_deal_amount": {
            "type": "number",
            "minimum": 0,
            "default": 25000.0,
            "description": "Minimum deal size for inclusion in deal_inspection_docket (active play / verdict deals always included).",
        },
        "movement_window_mode": {
            "type": "string",
            "enum": ["since_last_locked_cycle", "trailing_7d"],
            "default": "since_last_locked_cycle",
            "description": "Window used for What-Moved pipeline movement bridge (defaults to prior locked cycle, falling back to trailing 7d).",
        },
        "include_mbr_context": {
            "type": "boolean",
            "default": True,
            "description": "Include QTD win-rate and mix context from mbr_qbr@v1.",
        },
        "slip_discount_pct": {
            "type": "number",
            "minimum": 0,
            "maximum": 80,
            "default": 0.0,
            "description": "Forwarded to ml_forecast@v1: percentage slip hair-cut applied to open deal probabilities.",
        },
        "win_rate_multiplier": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 1.5,
            "default": 1.0,
            "description": "Forwarded to ml_forecast@v1: scenario multiplier applied to empirical conversion rates.",
        },
        "stagnation_days": {
            "type": "integer",
            "minimum": 5,
            "maximum": 180,
            "default": 21,
            "description": "Forwarded to play_calling@v1: stage dwell days threshold triggering stalled_commit_rescue.",
        },
        "stagnation_multiplier": {
            "type": "number",
            "minimum": 1.1,
            "maximum": 5.0,
            "default": 2.0,
            "description": "Forwarded to ml_forecast@v1 and play_calling@v1: won median stage dwell multiplier for stall detection.",
        },
        "min_push_count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "default": 2,
            "description": "Forwarded to play_calling@v1: minimum cross-quarter close-date pushes for serial_slipper_intervention.",
        },
        "min_play_deal_amount": {
            "type": "number",
            "minimum": 0,
            "default": 25000.0,
            "description": "Forwarded to play_calling@v1: minimum deal amount required to trigger deal-backed plays.",
        },
        "model_gap_pct": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 100.0,
            "default": 15.0,
            "description": "Forwarded to play_calling@v1: % by which Human Call exceeds Model P50 to trigger commit_vs_model_audit.",
        },
        "concentration_pct": {
            "type": "number",
            "minimum": 10.0,
            "maximum": 90.0,
            "default": 35.0,
            "description": "Forwarded to play_calling@v1 and ml_forecast@v1: single-deal concentration risk threshold (%).",
        },
        "variance_gap_threshold_pct": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 50.0,
            "default": 10.0,
            "description": "Forwarded to human_forecast@v1: Human-vs-Model variance % threshold for optimistic/sandbag flags.",
        },
        "exclude_deal_types": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "description": "Exclude deals whose dealtype matches any listed value across forecast_call and all sub-engines.",
        },
        "min_deal_amount": {
            "type": ["number", "null"],
            "default": None,
            "description": "Minimum deal amount included across forecast_call and all sub-engines.",
        },
        "custom_play_queries": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "description": "Layer-3 SQL play hooks forwarded to play_calling@v1 (list of query slugs in spec.queries).",
        },
        "deal_filter_query": {
            "type": ["string", "null"],
            "default": None,
            "description": "Optional SQL compute hook referencing spec.queries returning hubspot_id to scope deals.",
        },
    },
}

FORECAST_CALL_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "call_brief",
        "title": "Weekly Forecast Call Brief",
        "description": "One-row executive header reconciling Human Call, Commit, Model P50, Quota gap, WoW call delta, submission readiness, What-Moved delta, and top active play.",
        "columns": [
            "program_slug", "cycle_id", "fiscal_period", "cycle_key", "cycle_label",
            "cycle_week_index", "cycle_status", "final_due_at", "timezone", "primary_call_category",
            "day_of_quarter", "total_days_in_quarter", "actor_scope_tier", "actor_node_key",
            "closed_won_qtd", "quota", "human_call", "human_commit", "human_best_case",
            "model_p50", "model_p10", "model_median", "model_p90",
            "top_deal_share_pct", "open_deal_count", "range_shape",
            "model_composite_p50", "model_create_and_close_est",
            "model_open_pipeline", "model_weighted_open", "model_pacing_run_rate_est",
            "model_tier", "brier_score", "overall_win_rate_pct",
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
            "number", "number", "number", "number", "number",
            "number", "number", "number", "number", "number", "number", "text", "number", "number",
            "number", "number", "number",
            "text", "number", "number",
            "number", "number",
            "number", "number", "number", "number", "number",
            "number", "number", "text",
            "text", "number", "number",
            "number", "number",
        ],
    },
    {
        "id": "agenda_queue",
        "title": "Prioritized Call Agenda Queue",
        "description": "Org hierarchy nodes ordered by deterministic Inspection Priority Score (Human-vs-Model gap, WoW drops, dollars at risk, overdue/stale penalties).",
        "columns": [
            "priority_rank", "priority_score", "node_key", "display_name", "layer_depth",
            "layer_label", "owner_email", "submission_status", "quota", "closed_won_qtd",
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
            "text", "text", "text", "number", "number",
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
        "title": "Deal Inspection Docket",
        "description": "Prioritized open deals merging What-Moved deltas, ml_forecast win probability & risk flags, play_calling inspection questions, and live human verdicts.",
        "columns": [
            "docket_rank", "hubspot_id", "dealname", "owner_name", "owner_email",
            "dealstage", "amount", "close_date", "hubspot_category", "human_category",
            "human_verdict_note", "win_probability_pct", "expected_value", "risk_flag",
            "what_moved_bucket", "what_moved_delta", "what_moved_note",
            "play_type", "signal_detail", "inspection_question", "recommended_action",
            "slip_count", "days_in_stage", "concentration_pct", "hubspot_url",
        ],
        "column_types": [
            "number", "text", "text", "text", "text",
            "text", "number", "date", "text", "text",
            "text", "number", "number", "text",
            "text", "number", "text",
            "text", "text", "text", "text",
            "number", "number", "number", "text",
        ],
    },
    {
        "id": "call_movement_summary",
        "title": "Since-Last-Call Pipeline Movement",
        "description": "Exact Decimal What-Moved bridge since the prior locked forecast cycle (or trailing 7 days).",
        "columns": ["step_id", "step", "amount", "gross_amount", "deal_count", "step_type"],
        "column_types": ["text", "text", "number", "number", "number", "text"],
    },
    {
        "id": "call_decisions_ledger",
        "title": "Live Call Decisions & Committed Actions",
        "description": "Recorded call overrides, deal verdicts, rationales, and committed follow-up actions for the active cycle (persisted strictly in ForkOps).",
        "columns": [
            "entry_type", "node_key", "display_name", "owner_email", "hubspot_id",
            "category", "amount", "due_date", "status", "detail", "recorded_at",
        ],
        "column_types": [
            "text", "text", "text", "text", "text",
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

FORECAST_CALL_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "standard_call",
        "title": "Weekly Forecast Call",
        "description": "Standard weekly forecast call comparing movement since the last locked cycle.",
        "config": {"movement_window_mode": "since_last_locked_cycle", "max_docket_deals": 25},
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
        "description": "Trailing 7-day movement bridge focused on Commit reliability and urgent closing risks.",
        "config": {
            "primary_call_category": "commit",
            "movement_window_mode": "trailing_7d",
            "min_docket_deal_amount": 15000.0,
            "max_docket_deals": 40,
        },
    },
]

FORECAST_CALL_DEFAULT_VIEWS: list[dict[str, Any]] = [
    {
        "id": "call_command_center",
        "title": "Call Command Center",
        "mode": "blocks",
        "blocks": [
            {
                "id": "call_brief_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "call_brief",
                "items": [
                    {"label": "Human Call", "field": "human_call", "format": "money", "tone": "good"},
                    {"label": "Model P50", "field": "model_p50", "format": "money"},
                    {"label": "Human vs Model", "field": "human_vs_model_delta", "format": "signedMoney"},
                    {"label": "WoW Call Δ", "field": "wow_call_delta", "format": "signedMoney"},
                    {"label": "Dollars at Risk", "field": "dollars_at_risk", "format": "money", "tone": "warn"},
                    {"label": "Overdue / Stale", "field": "overdue_nodes", "format": "integer", "tone": "bad"},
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
                "title": "Prioritized Call Agenda Queue",
                "subtitle": "Ranked by Human-vs-Model gap, WoW drops, risk plays, and overdue/stale status",
                "dataset": "agenda_queue",
                "search": True,
                "page_size": 20,
                "columns": [
                    {"field": "priority_rank", "label": "#", "format": "integer", "align": "right"},
                    {"field": "display_name", "label": "Leader / Rep"},
                    {"field": "layer_label", "label": "Layer"},
                    {"field": "submission_status", "label": "Status", "format": "badge"},
                    {"field": "human_call", "label": "Human Call", "format": "money", "align": "right"},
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
        "id": "call_ledger_and_accuracy",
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
                "title": "Recorded Call Decisions & Committed Plays",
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
                    {"field": "commit_amount", "label": "Commit", "format": "money", "align": "right"},
                    {"field": "actual_or_qtd", "label": "Actual / QTD", "format": "money", "align": "right"},
                    {"field": "human_mape_pct", "label": "Human MAPE", "format": "pct", "align": "right"},
                    {"field": "model_mape_pct", "label": "Model MAPE", "format": "pct", "align": "right"},
                ],
            },
        ],
    },
]

FORECAST_CALL_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "forecast_call_prepare",
        "title": "Phase 1 · Prepare Weekly Forecast Call Packet",
        "description": "Generate the pre-call executive packet: submission readiness chase list, time-boxed prioritized agenda, What-Moved summary, and top 3-5 deal inspection questions per leader.",
        "prompt_template": (
            "You are running Phase 1 (PREPARE) of the Weekly Forecast Call using strictly the server-computed "
            "outputs of forecast_call@v1 (zero manual arithmetic). Produce a crisp Pre-Call Packet:\n"
            "1. Executive Snapshot (from call_brief): Closed Won QTD, Quota, Human Call vs Model P50, WoW delta, and net What-Moved pipeline shift.\n"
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
        "id": "forecast_call_run",
        "title": "Phase 2 · Run Live Weekly Forecast Call",
        "description": "Interactive BYO-token live call facilitator stepping node-by-node through agenda_queue and persisting confirmed overrides, deal verdicts, and action items via manage_forecast.",
        "prompt_template": (
            "You are facilitating Phase 2 (RUN LIVE) of the Weekly Forecast Call inside the user's own LLM runtime. "
            "Step through agenda_queue one node at a time in priority_rank order:\n"
            "1. Present that node's exact governed numbers (human_call, model_p50, human_vs_model_delta, wow_delta, manager_override_delta) "
            "plus its top 2-3 deals from deal_inspection_docket (with what_moved_note and inspection_question).\n"
            "2. Ask the leader for: (a) deal verdicts (category, risk_status, note), (b) revised commit / most_likely / best_case call + rationale, "
            "and (c) committed follow-up actions (owner_email, action, due_date, deal_hubspot_id).\n"
            "3. Immediately after the leader confirms each node, persist the update strictly in ForkOps (NEVER HubSpot) by calling:\n"
            "   manage_forecast(action='submit', program='default', payload={node_key, commit_amount, most_likely_amount, best_case_amount, rationale, deal_verdicts, call_actions, source='call_override'})\n"
            "4. Re-run forecast_call@v1 when requested to show live updated roll-ups and any newly stale parent roll-ups before moving to the next node."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner"],
        "output_format": "checklist",
    },
    {
        "id": "forecast_call_followup",
        "title": "Phase 3 · Lock Cycle & Post-Call Accountability Memo",
        "description": "Verify no stale roll-ups remain, prompt owner confirmation to lock the weekly cycle via manage_forecast(action='lock'), and publish the post-call executive memo.",
        "prompt_template": (
            "You are closing out Phase 3 (FOLLOW-UP) of the Weekly Forecast Call using call_brief, agenda_queue, "
            "call_movement_summary, call_decisions_ledger, and trailing_accuracy_panel:\n"
            "1. Readiness Check: Explicitly flag any remaining 'stale_rollup' or 'overdue' nodes. If clean (or once the owner confirms), "
            "ask for explicit owner confirmation to lock the cycle via manage_forecast(action='lock', program='default', payload={fiscal_period, cycle_key}).\n"
            "2. Executive Post-Call Memo: Final Call (Commit / Most Likely / Best Case) vs Quota vs Model P50, week-over-week bridge, "
            "and trailing Human vs Model accuracy.\n"
            "3. Accountability Table (from call_decisions_ledger): Every recorded deal verdict, override rationale, and committed follow-up action with owner and due date.\n"
            "4. Next Week's Watch List: Top 3 deals/plays to inspect first on next week's call."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner"],
        "output_format": "memo",
    },
]

FORECAST_CALL_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Composite Weekly Forecast Call orchestrator joining all 4 Sales Analytics branches in one governed read snapshot: "
        "Revenue Pulse (What moved since last locked cycle), ml_forecast@v1 (empirical P10/P50/P90 & deal risk), "
        "human_forecast@v1 (arbitrary N-layer roll-ups, cascading deadlines, WoW waterfall, verdicts/actions, accuracy), "
        "play_calling@v1 (dollar-ranked plays & inspection questions), and mbr_qbr@v1 (QTD win-rate context). "
        "Zero ForkOps-billed LLM calls — the customer's own Claude/LLM runtime facilitates Prepare, Run, and Follow-up "
        "using their own tokens, writing live call decisions strictly to ForkOps Postgres via manage_forecast (never HubSpot)."
    ),
    "workflows_guide": {
        "prepare": "run_workflow(package='forecast_call', workflow='forecast_call_prepare')",
        "run": "run_workflow(package='forecast_call', workflow='forecast_call_run')",
        "followup": "run_workflow(package='forecast_call', workflow='forecast_call_followup')",
    },
    "reading_guidance": [
        "Every headline figure in call_brief reconciles identically to standalone ml_forecast, human_forecast, play_calling, and What moved.",
        "Always check overdue_nodes and stale_nodes before treating headline roll-ups as final.",
        "Use agenda_queue in priority_rank order to spend call time where variance and risk are highest.",
        "Persist live overrides, deal verdicts, and committed actions via manage_forecast(action='submit', payload={..., source: 'call_override'}) and lock the cycle via manage_forecast(action='lock', ...).",
    ],
}
