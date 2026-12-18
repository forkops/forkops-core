# Human Forecast Roll-Up (`human_forecast@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `human_forecast@v1`
- **Execution Mode:** `async_capable`
- **Core ABI:** `>=1.0,<2.0`
- **Outputs:** `rollup_summary`, `hierarchy_rollup`, `wow_waterfall`, `human_vs_model`, `forecast_accuracy`

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: human_forecast@v1` and tune `config.yaml` assumptions.
- **Tier L2 (Governed SQL & Views Fork):** Add read-only `queries/*.sql` over `forkops_query.v_*`, declarative `views/*.yaml`, or `workflows/*.md`.
- **Tier L3 (Custom Python Engine):** Adding custom `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Feedback is **strictly off by default** (`FORKOPS_FEEDBACK=off`, which blocks `--send`). Run `forkops feedback --kind bug --title "<summary>" --body "<details>"` (dry-run by default) to scrub emails, URLs, UUIDs, known token prefixes, currency amounts, and SQL queries locally, and review the printed payload before setting `FORKOPS_FEEDBACK=interactive` and re-running with `--send`.
