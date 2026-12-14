# Weekly Forecast Call Agent (`forecast_call@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `forecast_call@v1`
- **Execution Mode:** `sync`
- **Core ABI:** `>=1.0,<2.0`
- **Outputs:** `call_brief`, `agenda_queue`, `deal_inspection_docket`, `call_movement_summary`, `call_decisions_ledger`, `trailing_accuracy_panel`

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: forecast_call@v1` and tune `config.yaml` assumptions.
- **Tier L2 (Governed SQL & Views Fork):** Add read-only `queries/*.sql` over `forkops_query.v_*`, declarative `views/*.yaml`, or `workflows/*.md`.
- **Tier L3 (Custom Python Engine):** Adding custom `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Feedback is **strictly off by default** (`FORKOPS_FEEDBACK=off`). Use `forkops feedback --draft` to scrub PII and raw values locally and confirm the sanitized payload before sending.
