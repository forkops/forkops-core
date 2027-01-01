# ForkOps Architecture & Design Principles

This repository contains **ForkOps Core** (`forkops-core`) — the Apache-2.0 open-source GTM operational engine, vanilla PostgreSQL 16+ Read ABI v1.0, unified SEP-1865 MCP App shell, and 2 official RevOps packages (`sales_analytics` and `sales_forecast`).

## Guiding Specifications

ForkOps Core is organized around four architectural pillars:

1. **Thesis, Horizons & Non-Negotiables** — ForkOps is the revenue core for your agents ("the agent does the thinking; ForkOps does the computing and remembering"): deterministic pure-`Decimal` server-side math (`cannot_compute` honesty, `n >= 5` sample floors), BYO-token workflows (zero server-side LLM calls), strictly read-only CRM connectors with scoped least-data defaults (zero personal contact PII or transcripts in v1; governed opt-in contact/call tiers in future horizons), and zero-spyware `FORKOPS_FEEDBACK=off` default.
2. **ForkOps Core & Read ABI v1.0** — Idempotent vanilla PostgreSQL 16+ schema (`sql/0001_core_v1.sql`–`sql/0010_rulebook_lineage_overrides.sql`) exposing 19 append-only `security_barrier = true` views in `forkops_query` (including `v_deal_timeline` and `v_deals_as_of`) strictly to least-privilege `forkops_package_reader`, verified by Conformance Suites A–D. Net-new entities/views key on `(source_system, external_id)`, and compounding Core memory lives in committed/locked state rather than ephemeral `package_runs`.
3. **Official RevOps Package Suite** — Lossless Git↔DB package layout (`forkops.yaml`, `forkops.lock`, `config.yaml`, `rules.yaml`, `context.yaml`, `AGENT.md`, `queries/`, `views/`, `workflows/`, `engine/`), generic `SqlSlotContract` slots, sparse ID-keyed fork overrides, 4-Gate Compile-Verify, and 3-way numeric-diff upgrades across `sales_analytics` and `sales_forecast`—engineered to give AI agents a Day-1 running start.
4. **Open-Core Boundary** — Clean protocol decoupling (`AuthScopeProvider`, `GoalsProvider`, `NotificationChannelAdapter`, `SourceConnector`) so Core runs standalone on vanilla PostgreSQL 16+ with zero proprietary control-plane, auth, or billing dependencies.

## Public Documentation & Verification

- **Quickstart, CLI & Package Suite:** [README.md](../README.md)
- **Conformance Suites A–D & Contribution Rules:** [CONTRIBUTING.md](../CONTRIBUTING.md)
- **Security Model & Responsible Disclosure:** [SECURITY.md](../SECURITY.md)
- **Release History:** [CHANGELOG.md](../CHANGELOG.md)
- **Frozen Read ABI v1.0 Snapshot:** [tests/conformance/abi_v1_snapshot.json](../tests/conformance/abi_v1_snapshot.json)
- **Sales Analytics §9 Golden Acceptance Suite:** [packages/sales_analytics/tests/test_golden_section9.py](../packages/sales_analytics/tests/test_golden_section9.py)
