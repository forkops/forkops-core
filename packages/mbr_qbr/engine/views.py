"""Schema, default config, scenarios, multi-tab Tier-1 + Tier-1.5 views, workflows, and context for mbr_qbr@v1."""

from __future__ import annotations

from typing import Any

MBR_QBR_DEFAULT_CONFIG: dict[str, Any] = {
    "review_cadence": "qbr",
    "period_mode": "completed",
    "segment_dimensions": ["segment", "dealtype", "company_industry", "company_state_code"],
    "min_sample_size": 5,
    "program_slug": "default",
    "include_play_outlook": True,
}

MBR_QBR_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "review_cadence": {
            "type": "string",
            "enum": ["qbr", "mbr"],
            "default": "qbr",
            "description": "Review cadence: 'qbr' (fiscal quarter) or 'mbr' (fiscal month).",
        },
        "period_mode": {
            "type": "string",
            "enum": ["completed", "in_flight"],
            "default": "completed",
            "description": "Default period when params.period is omitted: most recently completed (Q-1/M-1) or in-flight (Q0/M0).",
        },
        "period": {
            "type": ["string", "null"],
            "default": None,
            "description": "Optional explicit fiscal period override (e.g. 'FY27 Q3' or 'FY27 Nov').",
        },
        "segment_dimensions": {
            "type": "array",
            "items": {"type": "string"},
            "default": ["segment", "dealtype", "company_industry", "company_state_code"],
            "description": "Workspace-calibrated dimensions evaluated in segment_and_win_loss.",
        },
        "min_sample_size": {
            "type": "integer",
            "minimum": 5,
            "maximum": 100,
            "default": 5,
            "description": "Sample size floor (enforced >= 5) flagging low_sample segment rows.",
        },
        "program_slug": {
            "type": "string",
            "default": "default",
            "description": "Optional human_forecast program slug used to join longitudinal forecast accuracy.",
        },
        "include_play_outlook": {
            "type": "boolean",
            "default": True,
            "description": "Import top 5 active plays from play_calling@v1 into forward_outlook.",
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

MBR_QBR_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "exec_scorecard",
        "title": "Executive Business Review Scorecard",
        "description": "Closed won, quota attainment, prior-period & YoY deltas, win rate, ACV, cycle days, pipeline created, rep dispersion, and forecast accuracy.",
        "columns": [
            "period", "review_cadence", "period_status",
            "closed_won", "closed_won_deals", "quota", "attainment_pct", "variance_to_plan",
            "prior_period", "prior_period_delta_pct", "yoy_period", "yoy_delta_pct",
            "win_rate_pct", "win_rate_delta_pts", "avg_acv", "acv_delta_pct",
            "median_cycle_days", "cycle_delta_days", "pipeline_created", "ending_open_pipeline",
            "pct_reps_at_plan", "top_20_pct_concentration",
            "prior_human_call_mape_pct", "prior_human_bias_pct",
            "prior_model_mape_pct", "prior_model_bias_pct",
            "human_accuracy_status", "model_accuracy_status",
        ],
        "column_types": [
            "text", "text", "text",
            "number", "number", "number", "number", "number",
            "text", "number", "text", "number",
            "number", "number", "number", "number",
            "number", "number", "number", "number",
            "number", "number",
            "number", "number", "number", "number",
            "text", "text",
        ],
    },
    {
        "id": "revenue_bridge",
        "title": "Revenue & Pipeline Bridge",
        "description": "Exact Decimal period waterfall (starting_open + positive deltas - negative deltas == ending_open + closed_won + closed_lost).",
        "columns": ["step_id", "step", "amount", "gross_amount", "deal_count", "step_type"],
        "column_types": ["text", "text", "number", "number", "number", "text"],
    },
    {
        "id": "funnel_conversion",
        "title": "Stage Funnel Conversion & Dwell",
        "description": "Ordered stage-to-stage conversion %, cumulative win rate %, and median dwell days (current vs prior period delta).",
        "columns": [
            "stage_order", "stage_label", "deals_entered", "prior_deals_entered",
            "stage_to_next_pct", "prior_stage_to_next_pct", "conversion_delta_pts",
            "cumulative_win_rate_pct", "median_dwell_days", "prior_median_dwell_days", "dwell_delta_days",
        ],
        "column_types": [
            "number", "text", "number", "number",
            "number", "number", "number",
            "number", "number", "number", "number",
        ],
    },
    {
        "id": "segment_and_win_loss",
        "title": "Segment & Win/Loss Mix Analysis",
        "description": "Win rate, ACV, cycle days, bookings dollar share vs deal count share, and period-over-period shift across workspace dimensions.",
        "columns": [
            "dimension", "bucket", "closed_won", "closed_deals", "won_deals",
            "win_rate_pct", "prior_win_rate_pct", "win_rate_delta_pts",
            "avg_acv", "median_cycle_days", "bookings_share_pct", "deal_count_share_pct",
            "prior_bookings_share_pct", "share_shift_pts", "low_sample",
        ],
        "column_types": [
            "text", "text", "number", "number", "number",
            "number", "number", "number",
            "number", "number", "number", "number",
            "number", "number", "boolean",
        ],
    },
    {
        "id": "rep_dispersion",
        "title": "Rep Attainment Dispersion",
        "description": "Per-rep attainment bands (>=100%, 80-99%, <80%, no_quota), win rate, ACV, cycle days, and bookings concentration.",
        "columns": [
            "owner_name", "owner_email", "closed_won", "quota", "attainment_pct",
            "attainment_band", "closed_won_deals", "win_rate_pct", "avg_acv",
            "median_cycle_days", "bookings_share_pct",
        ],
        "column_types": [
            "text", "text", "number", "number", "number",
            "text", "number", "number", "number",
            "number", "number",
        ],
    },
    {
        "id": "forward_outlook",
        "title": "Next-Period Outlook & Top Plays",
        "description": "Next-period open pipeline coverage vs goal plus top 5 active GTM plays imported from play_calling@v1.",
        "columns": [
            "item_type", "next_period", "open_pipeline", "open_deals", "next_period_goal",
            "coverage_multiple", "play_id", "severity", "category", "dollar_impact",
            "headline", "recommended_action",
        ],
        "column_types": [
            "text", "text", "number", "number", "number",
            "number", "text", "text", "text", "number",
            "text", "text",
        ],
    },
]

MBR_QBR_DEFAULT_SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "last_qbr",
        "title": "Completed QBR (Q-1)",
        "description": "Audit-proof review of the most recently completed fiscal quarter.",
        "config": {"review_cadence": "qbr", "period_mode": "completed"},
    },
    {
        "id": "in_flight_qbr",
        "title": "In-Flight Quarter (Q0)",
        "description": "Mid-quarter executive check-in for the current in-flight fiscal quarter.",
        "config": {"review_cadence": "qbr", "period_mode": "in_flight"},
    },
    {
        "id": "last_mbr",
        "title": "Completed MBR (M-1)",
        "description": "Monthly business review of the most recently completed fiscal month.",
        "config": {"review_cadence": "mbr", "period_mode": "completed"},
    },
    {
        "id": "in_flight_mbr",
        "title": "In-Flight Month (M0)",
        "description": "Month-to-date operating review for the current fiscal month.",
        "config": {"review_cadence": "mbr", "period_mode": "in_flight"},
    },
]

_EXEC_BRIEF_HTML = """<section class="mbr-brief">
  <div class="mbr-brief-kicker">
    <fo-val dataset="exec_scorecard" col="review_cadence"></fo-val> ·
    <fo-val dataset="exec_scorecard" col="period"></fo-val>
    (<fo-val dataset="exec_scorecard" col="period_status"></fo-val>)
  </div>
  <h2 class="mbr-brief-headline">
    Closed Won <fo-val dataset="exec_scorecard" col="closed_won" format="money"></fo-val>
    · Attainment <fo-val dataset="exec_scorecard" col="attainment_pct" format="pct"></fo-val>
    · Win Rate <fo-val dataset="exec_scorecard" col="win_rate_pct" format="pct"></fo-val>
  </h2>
  <p class="mbr-brief-sub">
    Pipeline created <fo-val dataset="exec_scorecard" col="pipeline_created" format="money"></fo-val> ·
    Avg ACV <fo-val dataset="exec_scorecard" col="avg_acv" format="money"></fo-val> ·
    Median cycle <fo-val dataset="exec_scorecard" col="median_cycle_days" format="days"></fo-val> ·
    Reps at plan <fo-val dataset="exec_scorecard" col="pct_reps_at_plan" format="pct"></fo-val> ·
    Human MAPE <fo-val dataset="exec_scorecard" col="prior_human_call_mape_pct" format="pct"></fo-val> ·
    Model MAPE <fo-val dataset="exec_scorecard" col="prior_model_mape_pct" format="pct"></fo-val>
  </p>
</section>"""

_EXEC_BRIEF_CSS = """.mbr-brief{padding:16px 20px;border:1px solid var(--border,#e5e7eb);border-radius:10px;background:var(--surface,#fff)}
.mbr-brief-kicker{font-size:11px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--muted,#6b7280);margin-bottom:6px}
.mbr-brief-headline{margin:0 0 6px;font-size:20px;font-weight:600;color:var(--ink,#111827)}
.mbr-brief-sub{margin:0;font-size:13px;color:var(--muted,#4b5563);line-height:1.5}"""

MBR_QBR_DEFAULT_VIEWS: list[dict[str, Any]] = [
    {
        "id": "executive_summary",
        "title": "Executive Summary",
        "mode": "blocks",
        "blocks": [
            {
                "id": "exec_editorial_brief",
                "kind": "editorial_html",
                "span": 12,
                "datasets": ["exec_scorecard"],
                "html": _EXEC_BRIEF_HTML,
                "css": _EXEC_BRIEF_CSS,
            },
            {
                "id": "exec_kpis",
                "kind": "kpi_strip",
                "span": 12,
                "dataset": "exec_scorecard",
                "items": [
                    {"label": "Closed Won", "field": "closed_won", "format": "money", "tone": "good"},
                    {"label": "Quota Attainment", "field": "attainment_pct", "format": "pct"},
                    {"label": "vs Prior Period", "field": "prior_period_delta_pct", "format": "pct"},
                    {"label": "Win Rate", "field": "win_rate_pct", "format": "pct"},
                    {"label": "Avg ACV", "field": "avg_acv", "format": "money"},
                    {"label": "Median Cycle", "field": "median_cycle_days", "format": "days"},
                ],
            },
            {
                "id": "exec_revenue_bridge",
                "kind": "waterfall",
                "span": 12,
                "title": "Period Revenue & Pipeline Bridge",
                "subtitle": "Exact Decimal bridge from Starting Open to Ending Open and Bookings",
                "dataset": "revenue_bridge",
                "step_col": "step",
                "value_col": "amount",
                "type_col": "step_type",
                "format": "money",
            },
        ],
    },
    {
        "id": "pipeline_and_funnel",
        "title": "Pipeline & Funnel",
        "mode": "blocks",
        "blocks": [
            {
                "id": "funnel_bar",
                "kind": "bar",
                "span": 6,
                "title": "Stage-to-Next Conversion %",
                "dataset": "funnel_conversion",
                "x": "stage_label",
                "y": "stage_to_next_pct",
                "orientation": "horizontal",
                "format": "pct",
                "tooltip_cols": ["deals_entered", "cumulative_win_rate_pct", "median_dwell_days"],
            },
            {
                "id": "dwell_bar",
                "kind": "bar",
                "span": 6,
                "title": "Median Stage Dwell Days",
                "dataset": "funnel_conversion",
                "x": "stage_label",
                "y": "median_dwell_days",
                "orientation": "horizontal",
                "format": "days",
                "tooltip_cols": ["deals_entered", "dwell_delta_days"],
            },
            {
                "id": "funnel_table",
                "kind": "table",
                "span": 12,
                "title": "Funnel Conversion & Dwell Table",
                "dataset": "funnel_conversion",
                "columns": [
                    {"field": "stage_label", "label": "Stage"},
                    {"field": "deals_entered", "label": "Deals", "format": "integer", "align": "right"},
                    {"field": "stage_to_next_pct", "label": "Conv %", "format": "pct", "align": "right"},
                    {"field": "conversion_delta_pts", "label": "vs Prior", "format": "pts", "align": "right"},
                    {"field": "cumulative_win_rate_pct", "label": "Cum Win %", "format": "pct", "align": "right"},
                    {"field": "median_dwell_days", "label": "Dwell", "format": "days", "align": "right"},
                    {"field": "dwell_delta_days", "label": "Dwell Δ", "format": "days", "align": "right"},
                ],
            },
        ],
    },
    {
        "id": "mix_and_win_loss",
        "title": "Mix & Win/Loss",
        "mode": "blocks",
        "blocks": [
            {
                "id": "segment_table",
                "kind": "table",
                "span": 12,
                "title": "Segment & Dimension Performance",
                "subtitle": "Bookings share, win rate, ACV, cycle days, and period-over-period shifts",
                "dataset": "segment_and_win_loss",
                "search": True,
                "page_size": 25,
                "columns": [
                    {"field": "dimension", "label": "Dimension", "format": "badge"},
                    {"field": "bucket", "label": "Segment / Bucket"},
                    {"field": "closed_won", "label": "Closed Won", "format": "money", "align": "right"},
                    {"field": "closed_deals", "label": "Closed", "format": "integer", "align": "right"},
                    {"field": "win_rate_pct", "label": "Win Rate", "format": "pct", "align": "right"},
                    {"field": "win_rate_delta_pts", "label": "WR Δ", "format": "pts", "align": "right"},
                    {"field": "avg_acv", "label": "Avg ACV", "format": "money", "align": "right"},
                    {"field": "bookings_share_pct", "label": "Bookings %", "format": "pct", "align": "right"},
                    {"field": "share_shift_pts", "label": "Share Δ", "format": "pts", "align": "right"},
                    {"field": "low_sample", "label": "Low n", "format": "badge"},
                ],
            },
        ],
    },
    {
        "id": "team_and_accuracy",
        "title": "Team & Accuracy",
        "mode": "blocks",
        "blocks": [
            {
                "id": "accuracy_callout",
                "kind": "callout",
                "span": 12,
                "dataset": "exec_scorecard",
                "tone": "info",
                "template": (
                    "Team dispersion: {{pct_reps_at_plan|pct}} of quota-carrying reps at/above plan · "
                    "Top-20% concentration {{top_20_pct_concentration|pct}} · "
                    "Human Forecast MAPE {{prior_human_call_mape_pct|pct}} ({{human_accuracy_status}}) · "
                    "Model Backtest MAPE {{prior_model_mape_pct|pct}} ({{model_accuracy_status}})."
                ),
            },
            {
                "id": "rep_dispersion_table",
                "kind": "table",
                "span": 12,
                "title": "Rep Attainment Dispersion Scorecard",
                "dataset": "rep_dispersion",
                "search": True,
                "page_size": 25,
                "columns": [
                    {"field": "owner_name", "label": "Rep"},
                    {"field": "attainment_band", "label": "Band", "format": "badge"},
                    {"field": "closed_won", "label": "Closed Won", "format": "money", "align": "right"},
                    {"field": "quota", "label": "Quota", "format": "money", "align": "right"},
                    {"field": "attainment_pct", "label": "Attainment", "format": "pct", "align": "right"},
                    {"field": "win_rate_pct", "label": "Win Rate", "format": "pct", "align": "right"},
                    {"field": "avg_acv", "label": "Avg ACV", "format": "money", "align": "right"},
                    {"field": "bookings_share_pct", "label": "Share %", "format": "pct", "align": "right"},
                ],
            },
        ],
    },
    {
        "id": "next_period_outlook",
        "title": "Next-Period Outlook",
        "mode": "blocks",
        "blocks": [
            {
                "id": "outlook_table",
                "kind": "table",
                "span": 12,
                "title": "Next-Period Coverage & Top 5 Active Plays",
                "subtitle": "Compounding next-period coverage alongside top active plays from play_calling@v1",
                "dataset": "forward_outlook",
                "page_size": 10,
                "columns": [
                    {"field": "severity", "label": "Priority", "format": "badge"},
                    {"field": "category", "label": "Category", "format": "badge"},
                    {"field": "headline", "label": "Outlook / Play"},
                    {"field": "dollar_impact", "label": "Impact", "format": "money", "align": "right"},
                    {"field": "recommended_action", "label": "Next Action"},
                ],
            },
        ],
    },
]

MBR_QBR_DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "id": "draft_qbr_memo",
        "title": "Draft QBR Executive Memo",
        "description": "Write a board-ready Quarterly Business Review memo grounded strictly in server-computed scorecard, bridge, funnel, mix, dispersion, and outlook outputs.",
        "prompt_template": (
            "Draft a crisp executive QBR memo strictly grounded in exec_scorecard, revenue_bridge, "
            "funnel_conversion, segment_and_win_loss, rep_dispersion, and forward_outlook. Structure into: "
            "(1) Headline Verdict & Attainment vs Plan, (2) Revenue & Pipeline Bridge, (3) Funnel & Mix Drivers "
            "(flagging any low_sample buckets), (4) Rep Dispersion & Forecast Accuracy (explicitly noting "
            "cannot_compute where history is absent — never fabricate 0%), and (5) Next-Quarter Outlook & Top Plays."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "memo",
    },
    {
        "id": "draft_mbr_readout",
        "title": "Draft MBR Operating Readout",
        "description": "Produce a concise Monthly Business Review readout highlighting monthly bookings, pipeline creation, funnel bottlenecks, and immediate next-month priorities.",
        "prompt_template": (
            "Using exec_scorecard, revenue_bridge, funnel_conversion, rep_dispersion, and forward_outlook, "
            "write a tight 1-page Monthly Business Review readout covering bookings vs plan, MoM delta, "
            "top pipeline inflow/outflow bridge items, biggest stage dwell bottleneck, and the top 3 plays for next month."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "brief",
    },
    {
        "id": "board_qa_prep",
        "title": "Board & Executive Q&A Prep",
        "description": "Anticipate the 8 toughest CFO/CEO/Board questions from the QBR data and prepare audit-proof data-backed answers.",
        "prompt_template": (
            "Review exec_scorecard, revenue_bridge, segment_and_win_loss, rep_dispersion, and forward_outlook "
            "as a skeptical board member. List the 8 sharpest questions (covering attainment variance, slippage, "
            "win-rate/ACV shifts, rep concentration, forecast accuracy bias, and next-period coverage) with "
            "exact, auditable answers citing only the server-computed outputs."
        ),
        "query_refs": [],
        "starter_metrics": [],
        "allowed_roles": ["owner", "viewer"],
        "output_format": "brief",
    },
]

MBR_QBR_CONTEXT: dict[str, Any] = {
    "methodology": (
        "Audit-proof Monthly and Quarterly Business Review computed deterministically server-side in exact Decimal. "
        "Supports completed periods (Q-1 / M-1) and in-flight periods (Q0 / M0), respects workspace_semantic_profile "
        "(fiscal_year_start_month, revenue_field, currency_code, exclusions), reconciles the period revenue & pipeline "
        "bridge to the penny, evaluates stage funnel conversion/dwell, segment mix shifts, rep attainment dispersion, "
        "joins human_forecast@v1 & ml_forecast@v1 accuracy when available, and imports top 5 active plays from play_calling@v1."
    ),
    "cannot_compute": (
        "Prior-period deltas, YoY deltas, quota attainment, and human/model forecast accuracy return null "
        "(cannot_compute) when underlying historical periods, quotas, or locked forecast cycles do not exist — "
        "never fabricated as 0%."
    ),
    "reading_guidance": [
        "Lead with exec_scorecard headline attainment, prior-period delta, and revenue_bridge inflows vs outflows.",
        "Always check low_sample flags in segment_and_win_loss before drawing conclusions on small cohorts (n < 5).",
        "Report human_accuracy_status and model_accuracy_status honestly when prior locked forecast history is absent.",
        "Bridge backward-looking QBR/MBR diagnostics directly into forward_outlook coverage and top 5 active plays.",
    ],
}
