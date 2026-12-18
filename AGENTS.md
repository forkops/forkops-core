# Working on ForkOps Core

1. **Architecture & Specs:** Review [specs/README.md](specs/README.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) before modifying ABI views, official packages, or connectors. Keep Read ABI v1.0 strictly append-only.
2. **Apache-2.0 Boundary Law:** `forkops-core` and `packages/` must run cleanly on vanilla PostgreSQL 16+ with zero imports from `forkops-cloud`, Supabase Auth/PostgREST, proprietary OAuth brokers, or Stripe billing.
3. **Read-Only CRM & Zero-PII Law:** All CRM connectors are 100% read-only everywhere. B2B company firmographics are permitted; personal contact PII, street addresses, notes, transcripts, and secrets are strictly excluded. Zero Google Sheets OAuth (`drive.file`).
4. **Bitter-Lesson & BYO-Token Law:** Zero ForkOps-billed LLM calls inside any engine or package path. Every number computes deterministically server-side in pure `Decimal` / governed SQL (`cannot_compute` honesty, `n >= 5` floors, zero business logic in view JS).
5. **Unified Surface & Budgets:** One unified SEP-1865 MCP App shell (`connect-src 'none'`, zero `innerHTML`, zero `unsafe-eval`), universal lean MCP surface (`tools/list <= 38,000 B`, `instructions <= 2,400 chars`), headless `include_ui=False` parity.
6. **Zero-Spyware Feedback:** Embedded package feedback (`AGENT.md` / `forkops feedback`) stays default-off on self-hosted (`FORKOPS_FEEDBACK=off`), locally PII-scrubbed, and strictly human "Show Before Send".
7. **Conformance Gate:** Every PR must pass `ruff check .`, `pytest`, Connector/Package/ABI Conformance Suites (including all ForkOps 07 §9 golden acceptance pins), and the Zero-Cloud-Import Guard.
8. **Git Sync Hygiene & Harness Parity:**
   - Before starting work: run `make sync` (`git fetch --prune origin` and fast-forward local `main` via `--ff-only`), then create a feature branch directly from `origin/main` (`git checkout -b <branch> --no-track origin/main`).
   - Never commit directly to `main`; land all changes via signed PRs (`commit.gpgsign=true`, `tag.gpgsign=true`) after `make check` and `make smoke` pass.
   - Immediately after a PR merges on GitHub: switch to `main`, run `make sync` to fast-forward local `main` and prune stale remote-tracking refs, and delete the merged local branch (`git branch -d <branch>`).
   - Standard repo commands: `make sync` (prune + FF `main`), `make check` (`ruff` + `pytest` + `ui` tests), `make smoke` (zero-Docker CLI + stdio `--demo` MCP smoke).
