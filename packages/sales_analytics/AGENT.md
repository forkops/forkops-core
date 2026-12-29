# Sales Analytics (`sales_analytics@v1`) — Agent Authoring & Fork Guide

## Package Contract
- **Citation:** `sales_analytics@v1` (sub-views: `:pacing`, `:pipeline_movement`, `:coverage`, `:forward_coverage`, `:sales_trends`, `:where_we_win`)
- **Core ABI:** `>=1.0,<2.0` (`forkops_query.v_deals`, `v_deal_timeline`, `v_deal_stage_history`, `v_companies`, `v_pipeline_stages`, `v_snapshots`, `v_snapshot_deals`, `v_goals`, `v_deal_history`)
- **Deterministic Math Law:** All dollar totals, percentages, multiples, Empirical Bayes shrinkage rates, and sample floors (`n >= 5`) are computed server-side in pure `Decimal`. Never recompute or fabricate zeroes for `cannot_compute`.

## Forking Safely
- **Tier L1 (Config Fork):** Set `extends: sales_analytics@v1` and customize `config.yaml` (pacing curves like `monthly_weights`, stage weighting, excluded deal types, threshold bands, `forward_coverage` assumptions). Runs natively on both self-hosted and ForkOps Cloud.
- **Tier L2 (Governed SQL & Views Fork):** Add read-only SQL files in `queries/*.sql` (over `forkops_query.v_*`), declarative `views/*.yaml`, or `workflows/*.md`. Validate with `forkops test` before `forkops push`.
- **Tier L3 (Custom Python Engine):** Adding `engine/*.py` classifies the fork as Tier L3 (self-hosted in H1; move custom logic into governed SQL hooks to deploy on ForkOps Cloud).

## Optional Feedback (`FORKOPS_FEEDBACK`)
Self-hosted installations keep feedback **strictly off by default** (`FORKOPS_FEEDBACK=off`, which blocks `--send`).
When a user explicitly asks to share a bug report or feature request with the maintainers, run
`forkops feedback --kind bug --title "<summary>" --body "<details>"` (dry-run by default) to scrub emails, URLs, UUIDs, known token prefixes, currency amounts, and SQL queries locally, and **show the exact printed JSON payload to the human to verify no company or deal names remain before setting `FORKOPS_FEEDBACK=interactive` and re-running with `--send`**.
