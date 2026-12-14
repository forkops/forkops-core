# MBR / QBR Business Review (`mbr_qbr@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `mbr_qbr@v1`
- **Execution Mode:** `sync`
- **Core ABI:** `>=1.0,<2.0`
- **Outputs:** `exec_scorecard`, `revenue_bridge`, `funnel_conversion`, `segment_and_win_loss`, `rep_dispersion`, `forward_outlook`

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: mbr_qbr@v1` and tune `config.yaml` assumptions.
- **Tier L2 (Governed SQL & Views Fork):** Add read-only `queries/*.sql` over `forkops_query.v_*`, declarative `views/*.yaml`, or `workflows/*.md`.
- **Tier L3 (Custom Python Engine):** Adding custom `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Feedback is **strictly off by default** (`FORKOPS_FEEDBACK=off`). Use `forkops feedback --draft` to scrub PII and raw values locally and confirm the sanitized payload before sending.
