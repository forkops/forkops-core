# ForkOps Architecture & Design Principles

This repository contains **ForkOps Core** (`forkops-core`) — the Apache-2.0 open-source GTM operational engine, vanilla PostgreSQL 16+ Read ABI v1.0, unified SEP-1865 MCP App shell, and 4 official RevOps packages.

## Guiding Specifications

ForkOps Core is organized around four architectural pillars:

1. **Thesis, Horizons & Non-Negotiables** — Deterministic pure-`Decimal` server-side math (`cannot_compute` honesty, `n >= 5` sample floors), BYO-token workflows (zero server-side LLM calls), strictly read-only CRM connectors with zero personal contact PII, and zero-spyware `FORKOPS_FEEDBACK=off` default.
2. **ForkOps Core & Read ABI v1.0** — Idempotent vanilla PostgreSQL 16+ schema (`sql/0001_core_v1.sql`) exposing 17 append-only `security_barrier = true` views in `forkops_query` strictly to least-privilege `forkops_package_reader`, verified by Conformance Suites A–D.
3. **Official RevOps Package Suite** — Lossless Git↔DB package layout (`forkops.yaml`, `forkops.lock`, `config.yaml`, `context.yaml`, `AGENT.md`, `views/`, `workflows/`, `engine/`), 4-Gate Compile-Verify, and 3-way upgrade previews across `revenue_pulse`, `ml_forecast`, `human_forecast`, and `forecast_call` *(coming soon: Play Calling, MBR / QBR, Territory Design)*.
4. **Open-Core Boundary** — Clean protocol decoupling (`AuthScopeProvider`, `GoalsProvider`, `NotificationChannelAdapter`, `SourceConnector`) so Core runs standalone on vanilla PostgreSQL 16+ with zero proprietary control-plane, auth, or billing dependencies.

## Public Documentation & Verification

- **Quickstart, CLI & Package Suite:** [README.md](../README.md)
- **Conformance Suites A–D & Contribution Rules:** [CONTRIBUTING.md](../CONTRIBUTING.md)
- **Security Model & Responsible Disclosure:** [SECURITY.md](../SECURITY.md)
- **Release History:** [CHANGELOG.md](../CHANGELOG.md)
- **Frozen Read ABI v1.0 Snapshot:** [tests/conformance/abi_v1_snapshot.json](../tests/conformance/abi_v1_snapshot.json)
- **Revenue Pulse §9 Golden Acceptance Suite:** [packages/revenue_pulse/tests/test_golden_section9.py](../packages/revenue_pulse/tests/test_golden_section9.py)
