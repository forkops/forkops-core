---
id: manager_override_review
title: Manager Override & Bias Review
description: Audit where leaders are calling above or below their team roll-ups and empirical model P50,
  grounded in historical accuracy.
query_refs: []
starter_metrics: []
allowed_roles:
- owner
- viewer
output_format: memo
---

Using hierarchy_rollup, human_vs_model, and forecast_accuracy, highlight the largest manager_override_delta judgments, largest Human-vs-Model gaps (optimistic_gap / sandbag_gap), and whether each leader's historical override_value_add_pct has improved or hurt accuracy.
