---
id: chase_overdue_submissions
title: Chase Overdue & Stale Roll-Ups
description: Identify overdue reps/managers and stale parent roll-ups based on cascading layer deadlines,
  and draft crisp reminder messages.
query_refs: []
starter_metrics: []
allowed_roles:
- owner
- viewer
output_format: brief
---

Using rollup_summary and hierarchy_rollup, list every node whose submission_status is 'overdue', 'stale_rollup', or 'due_soon' in exact deadline order (due_at), explain what is blocking the final roll-up, and draft concise Slack/email nudges. Remind users they can submit updates via manage_forecast(action='submit', ...).
