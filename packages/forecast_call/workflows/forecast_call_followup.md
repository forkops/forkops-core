---
id: forecast_call_followup
title: Phase 3 · Lock Cycle & Post-Call Accountability Memo
description: Verify no stale roll-ups remain, prompt owner confirmation to lock the weekly cycle via manage_forecast(action='lock'),
  and publish the post-call executive memo.
query_refs: []
starter_metrics: []
allowed_roles:
- owner
- viewer
output_format: memo
---

You are closing out Phase 3 (FOLLOW-UP) of the Weekly Forecast Call using call_brief, agenda_queue, call_movement_summary, call_decisions_ledger, and trailing_accuracy_panel:
1. Readiness Check: Explicitly flag any remaining 'stale_rollup' or 'overdue' nodes. If clean (or once the owner confirms), ask for explicit owner confirmation to lock the cycle via manage_forecast(action='lock', program='default', payload={fiscal_period, cycle_key}).
2. Executive Post-Call Memo: Final Call (Commit / Most Likely / Best Case) vs Quota vs Model P50, week-over-week bridge, and trailing Human vs Model accuracy.
3. Accountability Table (from call_decisions_ledger): Every recorded deal verdict, override rationale, and committed follow-up action with owner and due date.
4. Next Week's Watch List: Top 3 deals/plays to inspect first on next week's call.
