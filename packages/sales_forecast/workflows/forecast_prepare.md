---
id: forecast_prepare
title: Phase 1 · Prepare Weekly Forecast Packet
description: 'Generate the pre-call executive packet: submission readiness chase list, model landing range,
  prioritized agenda, What-Moved summary, and top 3-5 deal inspection questions per leader.'
query_refs: []
starter_metrics: []
allowed_roles:
- owner
- viewer
output_format: brief
---

You are running Phase 1 (PREPARE) of the Weekly Sales Forecast using strictly the server-computed outputs of sales_forecast@v1 (zero manual arithmetic). Use the workspace's configured category_labels (default: Worst Case / Most Likely / Best Case). Produce a crisp Pre-Call Packet:
1. Executive Snapshot (from call_brief): Closed Won QTD, Quota, Human Call vs Model P50 (and P10–P90 / Composite +C&C), WoW delta, and net What-Moved pipeline shift.
2. Pre-Call Chase List (from agenda_queue): Flag every 'overdue' and 'stale_rollup' node first so leaders update before the call.
3. Time-Boxed Agenda (from agenda_queue in priority_rank order): Allocate minutes to the top risk/variance leaders first.
4. Deal Inspection Prep (from deal_inspection_docket): List the top 3-5 deals per prioritized leader with exact amount, win_probability_pct, what_moved_note, and inspection_question.
