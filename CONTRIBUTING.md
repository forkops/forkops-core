# Contributing to ForkOps Core

Thank you for contributing to **ForkOps Core** (`forkops-core`). Every contribution to this repository is licensed under the [Apache License 2.0](LICENSE) (see Section 5).

## Prerequisites

- **Python 3.12+**
- **Node.js 22+** (CI runs Node.js 24)
- **PostgreSQL 16+** (optional locally if `initdb` and `pg_ctl` are on your `PATH`, which `conftest.py` uses to spin up a disposable ephemeral instance automatically; otherwise set `TEST_DATABASE_URL` to a disposable `forkops_test*` database)

## Local Setup

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

cd ui
npm ci
```

## Running Checks

Every pull request must pass Python lint, the full Python test & conformance suite, and the UI bundle + test checks:

```sh
# 1. Python lint
.venv/bin/ruff check .

# 2. Full Python test suite (unit, integration, conformance Suites A-D, §9 golden, portal zoo)
.venv/bin/pytest -q -rs

# 3. UI bundle build, static security verification, and unit tests
cd ui
npm run build
npm test
```

If you modify files under `ui/`, commit the rebuilt `ui/dist/` artifacts and confirm `git diff --exit-code ui/dist/` is clean after running `npm run build`.

To run against an external disposable PostgreSQL 16+ database instead of an automatic ephemeral local cluster:

```sh
TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/forkops_test .venv/bin/pytest -q -rs
```

`conftest.py` refuses any `TEST_DATABASE_URL` whose database name does not start with `forkops_test`.

## Conformance Suites (Suites A–D)

Run each conformance suite individually while iterating:

| Suite | File | What It Enforces |
| --- | --- | --- |
| **Suite A · Connector** | `pytest tests/conformance/test_connector_conformance.py -q` | Read-only HTTP method/path firewall, 429 `Retry-After` backoff, atomic cursor commit, deletion mass-wipe guard, DST/timezone & `snapshot_deals` v2 immutability, zero personal contact PII |
| **Suite B · Packages** | `pytest tests/conformance/test_package_conformance.py -q` | All 7 official packages: lossless Git↔DB round-trip, `forkops.lock` SHA-256 verification, 4-Gate Verify, determinism, `<= 120 KB` headless payload budget, `cannot_compute` honesty, row-scope isolation |
| **Suite C · Read ABI v1.0** | `pytest tests/conformance/test_abi_compat.py -q` | Idempotent `sql/0001_core_v1.sql` replay on vanilla Postgres 16+, frozen append-only `forkops_query.v_*` columns/types (`abi_v1_snapshot.json`), `security_barrier=true`, fail-closed `forkops_package_reader` |
| **Suite D · Boundary Guard** | `pytest tests/conformance/test_import_boundary.py -q` | Apache-2.0 import boundary, zero server-side LLM API SDKs, clean `0001_core_v1.sql` and `ui/dist/` bundles, and `FORKOPS_FEEDBACK=off` zero-spyware default |

## Apache-2.0 Boundary & Architecture Rules

1. **100% Apache-2.0 & Vanilla PostgreSQL 16+:** `src/forkops_core/`, `packages/`, `sql/0001_core_v1.sql`, and `ui/` must run cleanly on vanilla PostgreSQL 16+ with zero imports, schemas, or bundle references to proprietary control planes, hosted auth/billing SDKs, server-side LLM provider SDKs, or non-CRM spreadsheet OAuth flows. Suite D enforces this automatically in CI.
2. **Append-Only Read ABI v1.0:** Never drop, rename, or narrow existing columns in `forkops_query.v_*` views defined in `sql/0001_core_v1.sql` and pinned in `tests/conformance/abi_v1_snapshot.json`.
3. **Read-Only CRM & Zero Personal Contact PII:** All CRM connectors must remain strictly read-only everywhere and exclude personal contact records, street addresses, phone numbers, free-text notes, transcripts, and secrets.
4. **Deterministic Math & BYO-Token Workflows:** Compute every metric server-side in pure `Decimal` or governed SQL (`cannot_compute` honesty, `n >= 5` sample floors, zero business logic in view JS, zero server-side LLM calls).
5. **Lean Universal Surface & Sandboxed UI:** Keep the universal MCP tool surface within wire budgets (`tools/list <= 38,000 B`, `instructions <= 2,400 chars`), preserve `run_package(include_ui=false)` headless parity, and keep `ui/` zero-dependency with strict `connect-src 'none'` CSP verified by `ui/verify-bundle.mjs`.
6. **Zero-Spyware Default:** Never add background telemetry or outbound phone-home traffic. `FORKOPS_FEEDBACK` must default strictly to `off`.

## Pull Request Checklist

- [ ] `.venv/bin/ruff check .` passes with zero errors
- [ ] `.venv/bin/pytest -q -rs` passes (including Suites A–D)
- [ ] `cd ui && npm run build && npm test` passes and `ui/dist/` is in sync
- [ ] New package or ABI behavior includes focused conformance/unit tests
- [ ] Zero secrets, `.env` files, or personal PII fixtures committed
