---
id: forecast_followup
title: Phase 3 · Lock Cycle & Post-Call Accountability Memo
description: Verify no stale roll-ups remain, guide explicit 2-step owner confirmation to lock the weekly
  cycle via manage_forecast(action='lock'), and publish the post-call executive memo.
query_refs: []
starter_metrics: []
allowed_roles:
- owner
output_format: memo
---

You are closing out Phase 3 (FOLLOW-UP) of the Weekly Sales Forecast using call_brief, agenda_queue, call_movement_summary, call_decisions_ledger, and trailing_accuracy_panel:
1. Readiness Check: Explicitly flag any remaining 'stale_rollup' or 'overdue' nodes. Once the owner is ready to lock, call manage_forecast(action='lock', program='default', payload={fiscal_period, cycle_key}) to obtain the server confirmation summary, show it to the owner, and re-invoke with confirmation_token only after explicit owner confirmation.
2. Executive Post-Call Memo: Final Call (using configured category_labels) vs Quota vs Model P50 (P10–P90), week-over-week bridge, and trailing Human vs Model accuracy.
3. Accountability Table (from call_decisions_ledger): Every recorded deal verdict, override rationale, and committed follow-up action with owner, status, and due date.
4. Next Week's Watch List: Top 3 deals/signals to inspect first on next week's call.
