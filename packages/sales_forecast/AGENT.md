# Sales Forecast (`sales_forecast@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `sales_forecast@v1`
- **Execution Mode:** `sync`
- **Core ABI:** `>=1.0,<2.0` (`forkops_query.v_deals`, `v_deal_timeline`, `v_deal_stage_history`, `v_pipeline_stages`, `v_goals`, `v_forecast_hierarchy`, `v_forecast_cycles`, `v_forecast_submissions`, `v_forecast_notifications`)
- **Outputs:** `call_brief`, `agenda_queue`, `deal_inspection_docket`, `call_movement_summary`, `call_decisions_ledger`, `trailing_accuracy_panel`
- **Views:** `forecast_command_center` (Team Call & Roll-Up), `model_forecast` (Empirical Bayes P10/P50/P90 & Diagnostics), `decisions_and_accuracy` (Decisions Ledger & Trailing Accuracy)
- **Workflows:** `forecast_prepare`, `forecast_run`, `forecast_followup`

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: sales_forecast@v1` and tune `config.yaml` assumptions (slip discount, win-rate multiplier, agenda priority weights, SMB/enterprise deal floor, stagnation thresholds).
- **Tier L2 (Governed SQL & Views Fork):** Add read-only `queries/*.sql` over `forkops_query.v_*`, declarative `views/*.yaml`, or `workflows/*.md`.
- **Tier L3 (Custom Python Engine):** Adding custom `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Feedback is **strictly off by default** (`FORKOPS_FEEDBACK=off`, which blocks `--send`). Run `forkops feedback --kind bug --title "<summary>" --body "<details>"` (dry-run by default) to scrub emails, URLs, UUIDs, known token prefixes, currency amounts, and SQL queries locally, and review the printed payload before setting `FORKOPS_FEEDBACK=interactive` and re-running with `--send`.
