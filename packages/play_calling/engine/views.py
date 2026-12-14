"""Schema, default config, scenarios, Tier-1 views, workflows, and context for play_calling@v1."""

from __future__ import annotations

from typing import Any

from .detectors import ALL_BUILTIN_DETECTORS

PLAY_CALLING_DEFAULT_CONFIG: dict[str, Any] = {
    "min_play_deal_amount": 25000.0,
    "stagnation_multiplier": 2.0,
    "stagnation_days": 21,
    "min_push_count": 2,
    "model_gap_pct": 15.0,
    "concentration_pct": 35.0,
    "target_q_plus_1_coverage": 3.0,
    "min_sample_size": 5,
    "coaching_win_rate_gap_pts": 15.0,
    "coaching_cycle_multiplier": 1.5,
    "segment_dimensions": ["segment", "dealtype", "company_industry", "company_state_code"],
    "enabled_detectors": list(ALL_BUILTIN_DETECTORS),
    "program_slug": "default",
    "custom_play_queries": [],
}

PLAY_CALLING_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "min_play_deal_amount": {
            "type": "number",
            "minimum": 0,
            "default": 25000.0,
            "description": "Minimum deal amount (or gap amount) required to trigger a deal- or gap-backed play.",
        },
        "stagnation_multiplier": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 10.0,
            "default": 2.0,
            "description": "Multiple of historical won stage median dwell days that triggers stalled_commit_rescue.",
        },
        "stagnation_days": {
            "type": "integer",
            "minimum": 5,
            "maximum": 180,
            "default": 21,
            "description": "Absolute stage dwell days threshold that triggers stalled_commit_rescue.",
        },
        "min_push_count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "default": 2,
            "description": "Minimum cross-quarter close-date pushes required to flag a deal in serial_slipper_intervention.",
        },
        "model_gap_pct": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 100.0,
            "default": 15.0,
            "description": "Percentage by which Human Call exceeds ml_forecast P50 to trigger commit_vs_model_audit.",
        },
        "concentration_pct": {
            "type": "number",
            "minimum": 5.0,
            "maximum": 100.0,
            "default": 35.0,
            "description": "Single-deal share (%) of remaining quota gap that triggers concentration risk audit.",
        },
        "target_q_plus_1_coverage": {
            "type": "number",
            "minimum": 1.0,
            "maximum": 10.0,
            "default": 3.0,
            "description": "Minimum Q+1 open pipeline coverage multiple before triggering next_quarter_pipegen_sprint.",
        },
        "min_sample_size": {
            "type": "integer",
            "minimum": 5,
            "maximum": 100,
            "default": 5,
            "description": "Minimum closed-deal sample floor (enforced >= 5) for rep_funnel_coaching and winning_segment_double_down.",
        },
        "coaching_win_rate_gap_pts": {
            "type": "number",
            "minimum": 5.0,
            "maximum": 60.0,
            "default": 15.0,
            "description": "Percentage points below team median win rate required to flag rep_funnel_coaching.",
        },
        "coaching_cycle_multiplier": {
            "type": "number",
            "minimum": 1.1,
            "maximum": 5.0,
            "default": 1.5,
            "description": "Multiple of team median won cycle days required to flag rep_funnel_coaching.",
        },
        "segment_dimensions": {
            "type": "array",
            "items": {"type": "string"},
            "default": ["segment", "dealtype", "company_industry", "company_state_code"],
            "description": "Workspace dimensions scanned by winning_segment_double_down.",
        },
        "enabled_detectors": {
            "type": "array",
            "items": {"type": "string", "enum": list(ALL_BUILTIN_DETECTORS)},
            "default": list(ALL_BUILTIN_DETECTORS),
            "description": "Subset of built-in deterministic play detectors to run.",
        },
        "program_slug": {
            "type": "string",
            "default": "default",
            "description": "Optional human_forecast program slug used to enrich commit_vs_model_audit when configured.",
        },
        "custom_play_queries": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "description": (
                "Layer-3 SQL play hooks: list of read-only query slugs in spec.queries returning "
                "(play_key, headline, category, severity, dollar_impact, recommended_action, ...)."
            ),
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

PLAY_CALLING_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "play_summary",
        "title": "Play Calling Executive Summary",
        "description": "Active play count, total dollars at risk (close_now + de_risk), upside dollars (pipe_gen + coach + accelerate), affected reps/deals, and top play.",
        "columns": [
            "fiscal_period",
            "active_play_count",
            "critical_play_count",
            "high_play_count",
            "dollars_at_risk",
            "upside_dollars",
            "affected_rep_count",
            "affected_deal_count",
            "top_play_id",
            "top_play_headline",
            "custom_play_count",
            "human_forecast_enriched",
        ],
        "column_types": [
            "text", "number", "number", "number", "number", "number",
            "number", "number", "text", "text", "number", "boolean",
        ],
    },
    {
        "id": "ranked_plays",
        "title": "Ranked GTM Plays",
        "description": "Deterministic dollar- and severity-ranked GTM plays with recommended actions, forecast-call inspection questions, and exact evidence.",
        "columns": [
            "play_id",
            "play_type",
            "category",
            "severity",
            "backing_type",
            "dollar_impact",
            "deal_count",
            "owner_scope",
            "owner_name",
            "headline",
            "recommended_action",
            "inspection_question",
            "evidence_summary",
        ],
        "column_types": [
            "text", "text", "text", "text", "text", "number", "number",
            "text", "text", "text", "text", "text", "text",
        ],
    },
    {
        "id": "play_deals",
        "title": "Source Deals by Play",
        "description": "Exact deal-level lineage backing every deal-backed play (sum of amount reconciles to ranked_plays.dollar_impact).",
        "columns": [
            "play_id",
            "play_type",
            "category",
            "hubspot_id",
            "dealname",
            "owner_name",
            "owner_email",
            "dealstage",
            "amount",
            "close_date",
            "signal_detail",
        ],
        "column_types": [
            "text", "text", "text", "text", "text", "text", "text",
            "text", "number", "date", "text",
        ],
    },
    {
        "id": "rep_play_matrix",
        "title": "Rep Play Matrix",
        "description": "Per-rep active play count, critical flags, dollars at risk, upside dollars, and top recommended action.",
        "columns": [
            "owner_name",
            "owner_email",
            "active_plays",
            "critical_plays",
            "dollars_at_risk",
            "upside_dollars",
            "top_play_type",
            "top_action",
        ],
        "column_types": [
            "text", "text", "number", "number", "number", "number", "text", "text",
        ],
    },
    {
        "id": "plays_by_category",
        "title": "Plays by Category",
        "description": "Aggregate play count and dollar impact grouped by GTM play category.",
        "columns": ["category", "category_label", "play_count", "dollar_impact"],
        "column_types": ["text", "text", "number", "number"],
    },
]

PLAY_CALLING_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "standard",
        "title": "Standard Playbook",
        "description": "Runs all 6 built-in detectors plus any configured custom SQL plays with standard thresholds.",
        "config": {},
    },
    {
        "id": "end_of_quarter_sprint",
        "title": "End-of-Quarter Close Sprint",
        "description": "Tightens stall (14d / 1.5x) and push (1+) thresholds to surface every late-stage risk deal immediately.",
        "config": {
            "stagnation_days": 14,
            "stagnation_multiplier": 1.5,
            "min_push_count": 1,
            "model_gap_pct": 10.0,
        },
    },
    {
        "id": "enterprise_focus",
        "title": "Enterprise Deals ($75K+)",
        "description": "Focuses deal-backed plays strictly on large deals >= $75K.",
        "config": {
            "min_play_deal_amount": 75000.0,
            "concentration_pct": 25.0,
        },
    },
]

PLAY_CALLING_DEFAULT_VIEWS: list[dict[str, Any]] = [
    {
        "id": "play_board",
        "title": "Play Calling Board",
        "mode": "blocks",
        "blocks": [
            {
                "id": "play_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "play_summary",
                "items": [
                    {"label": "Active Plays", "field": "active_play_count", "format": "integer"},
                    {"label": "Critical Plays", "field": "critical_play_count", "format": "integer", "tone": "bad"},
                    {"label": "Dollars at Risk", "field": "dollars_at_risk", "format": "money", "tone": "warn"},
                    {"label": "Upside Opportunity", "field": "upside_dollars", "format": "money", "tone": "good"},
                    {"label": "Affected Deals", "field": "affected_deal_count", "format": "integer"},
                    {"label": "Affected Reps", "field": "affected_rep_count", "format": "integer"},
                ],
            },
            {
                "id": "plays_by_category_bar",
                "kind": "bar",
                "span": 6,
                "title": "Dollar Impact by Play Category",
                "subtitle": "Where action moves the quarter most (Close Now, De-Risk, Pipe Gen, Coach, Accelerate)",
                "dataset": "plays_by_category",
                "x": "category_label",
                "y": "dollar_impact",
                "orientation": "horizontal",
                "format": "money",
                "tooltip_cols": ["play_count", "category"],
            },
            {
                "id": "rep_matrix_table",
                "kind": "table",
                "span": 6,
                "title": "Rep Play Matrix",
                "subtitle": "Reps ranked by dollars at risk across active plays",
                "dataset": "rep_play_matrix",
                "search": True,
                "page_size": 12,
                "columns": [
                    {"field": "owner_name", "label": "Rep"},
                    {"field": "active_plays", "label": "Plays", "format": "integer", "align": "right"},
                    {"field": "critical_plays", "label": "Crit", "format": "integer", "align": "right"},
                    {"field": "dollars_at_risk", "label": "At Risk", "format": "money", "align": "right"},
                    {"field": "top_play_type", "label": "Top Play", "format": "badge"},
                ],
            },
            {
                "id": "ranked_plays_table",
                "kind": "table",
                "span": 12,
                "title": "Ranked GTM Plays",
                "subtitle": "Sorted by severity and dollar impact; inspect Source Deals below",
                "dataset": "ranked_plays",
                "search": True,
                "page_size": 20,
                "columns": [
                    {"field": "severity", "label": "Severity", "format": "badge"},
                    {"field": "category", "label": "Category", "format": "badge"},
                    {"field": "headline", "label": "Play"},
                    {"field": "owner_name", "label": "Owner"},
                    {"field": "dollar_impact", "label": "Impact", "format": "money", "align": "right"},
                    {"field": "deal_count", "label": "Deals", "format": "integer", "align": "right"},
                    {"field": "recommended_action", "label": "Action"},
                ],
            },
            {
                "id": "play_deals_table",
                "kind": "table",
                "span": 12,
                "title": "Source Deals Backing Active Plays",
                "subtitle": "Click any deal to open its governed HubSpot record",
                "dataset": "play_deals",
                "search": True,
                "page_size": 20,
                "collapsible": True,
                "columns": [
                    {"field": "dealname", "label": "Deal", "format": "deal_link"},
                    {"field": "owner_name", "label": "Owner"},
                    {"field": "play_type", "label": "Play", "format": "badge"},
                    {"field": "dealstage", "label": "Stage"},
                    {"field": "amount", "label": "Amount", "format": "money", "align": "right"},
                    {"field": "close_date", "label": "Close Date", "format": "date"},
                    {"field": "signal_detail", "label": "Trigger Signal"},
                ],
            },
        ],
    },
]

PLAY_CALLING_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "weekly_play_plan",
        "title": "Weekly GTM Play Plan",
        "description": "Turn this week's highest-dollar deterministic plays into an owner-assigned execution checklist.",
        "prompt_template": (
            "Using play_summary, ranked_plays, and play_deals, produce a crisp weekly execution plan "
            "grouped by category (Close Now, De-Risk, Pipe Gen, Coach, Accelerate). For the top 5 plays, "
            "cite exact dollar_impact, specific deal names from play_deals, the recommended_action, and "
            "the exact inspection_question for leadership."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "checklist",
    },
    {
        "id": "rep_1on1_coaching_brief",
        "title": "Rep 1:1 Coaching Brief",
        "description": "Generate a focused 1:1 agenda for a rep or frontline manager grounded in their active plays and deal lineage.",
        "prompt_template": (
            "Using rep_play_matrix, ranked_plays, and play_deals, prepare a structured 1:1 coaching brief "
            "highlighting each rep's dollars_at_risk, stalled or slipping deals, funnel coaching gaps (n >= 5), "
            "and 3 concrete inspection_questions for their next 1:1."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "brief",
    },
]

PLAY_CALLING_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Deterministic GTM signal-detection and dollar-ranked play calling computed server-side in Python/Postgres "
        "with zero ForkOps-billed LLM calls and zero HubSpot writes. Combines 6 forkable built-in detectors "
        "(stalled_commit_rescue, serial_slipper_intervention, commit_vs_model_audit, next_quarter_pipegen_sprint, "
        "rep_funnel_coaching, winning_segment_double_down) with Layer-3 custom SQL play hooks (config.custom_play_queries) "
        "so RevOps can encode company-specific plays (MEDDPICC gaps, security review delays, renewal windows) cleanly."
    ),
    "lineage_and_floors": (
        "Every deal-backed play reconciles sum(play_deals.amount) == ranked_plays.dollar_impact in exact Decimal. "
        "Statistical coaching and winning-segment plays strictly enforce n >= 5 closed-deal sample floors. "
        "When human_forecast@v1 has no configured program or submissions yet, commit_vs_model_audit degrades cleanly "
        "to standalone single-deal concentration risk."
    ),
    "reading_guidance": [
        "Start with critical and high plays in Close Now and De-Risk before turning to Pipe Gen and Accelerate.",
        "Cite exact deal names and signal_detail from play_deals when preparing managers for forecast calls or 1:1s.",
        "Distinguish deal_backed plays (exact open deal exposure) from gap_backed and metric_backed upside plays.",
        "Fork config thresholds or add spec.queries via config.custom_play_queries to encode company-specific rules.",
    ],
}
