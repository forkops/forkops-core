# Pipeline Forecast (`ml_forecast@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `ml_forecast@v1`
- **Execution Mode:** `async_capable`
- **Core ABI:** `>=1.0,<2.0`
- **Outputs:** `forecast_summary`, `model_comparison`, `stage_calibration`, `deal_predictions`, `model_backtest`

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: ml_forecast@v1` and tune `config.yaml` assumptions.
- **Tier L2 (Governed SQL & Views Fork):** Add read-only `queries/*.sql` over `forkops_query.v_*`, declarative `views/*.yaml`, or `workflows/*.md`.
- **Tier L3 (Custom Python Engine):** Adding custom `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Feedback is **strictly off by default** (`FORKOPS_FEEDBACK=off`). Use `forkops feedback --draft` to scrub PII and raw values locally and confirm the sanitized payload before sending.
