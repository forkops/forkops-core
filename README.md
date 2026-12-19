# ForkOps Core (`forkops-core`)

Open-source (**Apache-2.0**), agent-first GTM operational engine and official RevOps package suite.

- **100% Vanilla PostgreSQL 16+ Bitemporal Revenue OLAP Core:** Idempotent vanilla migrations ([sql/0001_core_v1.sql](sql/0001_core_v1.sql)–[sql/0006_bitemporal_slice3_trim_snapshots.sql](sql/0006_bitemporal_slice3_trim_snapshots.sql)) with change-only bitemporal deal history (`public.deal_versions` + GiST `tstzrange` lookups, zero daily deal photocopies), 3 least-privilege runtime roles, `FORCE ROW LEVEL SECURITY`, and 18 Read ABI v1.0 views (`forkops_query.v_*`, including `v_deal_timeline`) exposed strictly to `forkops_package_reader`. Zero proprietary platform or billing lock-in.
- **Deterministic Pure-`Decimal` Math & BYO-Token Workflows:** Every metric computes server-side (`cannot_compute` honesty, `n >= 5` sample floors, zero business logic in view JS, zero server-side LLM API calls).
- **Strictly Read-Only CRM & Zero Personal Contact PII:** HubSpot `2026-09` connector enforces a fail-closed read-only HTTP allowlist, excludes contacts, personal emails, phone numbers, street addresses, notes, transcripts, and default free-text custom strings (syncing only HubSpot owner work emails/names into `public.reps` for attribution and scoping).
- **Unified SEP-1865 MCP App Shell:** Single zero-dependency HTML/SVG shell (`connect-src 'none'`, build-time pinned dual SHA-256 CSP hashes, offline OFL fonts) + lean universal MCP surface (21 model-visible + 9 app-only tools, `tools/list <= 38 KB`).
- **Zero-Spyware Default:** `FORKOPS_FEEDBACK=off` by default (strictly blocks `--send`); `forkops feedback` scrubs emails/URLs/UUIDs/tokens/amounts/SQL locally and requires explicit `FORKOPS_FEEDBACK=interactive` + human "Show Before Send" confirmation.

## 60-Second Quickstart (Zero Docker, Zero Credentials)

Install `forkops-core` and initialize the bundled FairHarbor synthetic workspace:

```sh
pip install forkops-core
forkops init --demo
```

`forkops init --demo` writes `.forkops/config.yaml` and `.forkops/mcp-clients.json` (mode `0600`) and prints a ready-to-paste MCP configuration backed by all 4 official packages.

### Connect Claude Desktop (`stdio`)

Add the following to your `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "forkops": {
      "command": "forkops-mcp",
      "args": ["--demo"],
      "env": {
        "FORKOPS_FEEDBACK": "off"
      }
    }
  }
}
```

### Connect Claude Code or Cursor

**Claude Code (CLI):**

```sh
claude mcp add forkops -e FORKOPS_FEEDBACK=off -- forkops-mcp --demo
```

Or drop the same `mcpServers` JSON above into `.mcp.json` at your project root.

**Cursor:**

Paste the same `mcpServers` JSON into `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global).

> If you installed `forkops-core` inside a virtual environment, set `"command"` to the full path of `forkops-mcp` (for example `/path/to/.venv/bin/forkops-mcp`).

Then try asking your assistant:

- *"Run `revenue_pulse` for the current quarter and explain what moved."*
- *"Compare `ml_forecast` and `human_forecast` for this week's forecast call."*
- *"Run `forecast_call` and walk through the top deals on the inspection docket."*

## Self-Hosted Single-Tenant Stack (Docker Compose + PostgreSQL 16 + HubSpot)

From a checkout of this repository, scaffold and start the self-hosted Compose stack (`postgres:16-alpine`, `forkops-worker`, and `forkops-mcp` over Streamable HTTP; `Dockerfile` builds from the local repository sources):

```sh
forkops up --write-only
cp .env.example .env && chmod 600 .env
# Edit .env: set HUBSPOT_ACCESS_TOKEN (read-only Private App token)
# and a strong FORKOPS_MCP_BEARER_TOKEN
docker compose up -d
```

Once running:

- **Streamable HTTP MCP endpoint:** `http://127.0.0.1:8080/mcp` (requires `Authorization: Bearer $FORKOPS_MCP_BEARER_TOKEN`)
- **Public agent discovery:** `/.well-known/mcp.json`, `/.well-known/oauth-protected-resource/mcp`, `/.well-known/forkops-packages.json`, and `/llms.txt`
- **Read-only sync worker:** polls HubSpot every `FORKOPS_SYNC_INTERVAL_SECONDS` (default `300`s) and snapshots point-in-time deal state into PostgreSQL
- **AWS ECS/EKS + RDS PostgreSQL 16+ + Enterprise OIDC SSO / OAuth 2.1 DCR Proxy:** see the full [Self-Hosting Runbook](docs/self-hosting.md)

To initialize an existing PostgreSQL 16+ database and run a read-only HubSpot sync directly without Docker (`forkops-worker` reads `DATABASE_URL` and `HUBSPOT_ACCESS_TOKEN` from your shell environment):

```sh
export DATABASE_URL=postgresql://forkops:forkops@127.0.0.1:5432/forkops
export HUBSPOT_ACCESS_TOKEN=pat-...   # read-only HubSpot Private App token
forkops init --postgres
forkops-worker --once
```

## Official Package Suite (Apache-2.0)

All 4 official packages run through the universal `run_package` tool (with `include_ui=false` headless JSON parity) and follow the lossless Git layout (`forkops.yaml`, `forkops.lock`, `config.yaml`, `context.yaml`, `AGENT.md`, `views/`, `workflows/`, `engine/`):

| Package | Description |
| --- | --- |
| [`revenue_pulse@v1`](packages/revenue_pulse/) | Executive quota pacing, What Moved bridge, STLQ and dynamic Q+1 forward coverage, sales trends, and win-rate diagnostics |
| [`ml_forecast@v1`](packages/ml_forecast/) | Empirical Bayes stage+slip quarter-end landing distribution (P10/P50/P90), create-and-close composite, deal risk scoring, and backtesting |
| [`human_forecast@v1`](packages/human_forecast/) | Arbitrary N-layer human forecast roll-up, cascading cadence deadlines, manager overrides, WoW waterfall, and accuracy tracking |
| [`forecast_call@v1`](packages/forecast_call/) | Weekly Forecast Call composite orchestrator joining Revenue Pulse, ML Forecast, Human Forecast, and deal inspection signals with 3-phase BYO-token workflows |

*Coming soon: Play Calling, MBR / QBR, and Territory Design.*

## CLI & Server Entrypoints

```sh
forkops init --demo [--postgres --database-url ...] [--dir .] # Initialize workspace & print MCP config
forkops up [--write-only] [-d] [--dir .]                      # Scaffold / start Docker Compose stack
forkops pull <package> [--version vN] [--force] [--dir .]     # Pull official package or fork into Git dir
forkops test [dir] [--database-url ...] [--run-package-tests] # Compile + 4-Gate Verify (+ opt-in pytest)
forkops push [dir] [--draft] [--verify-lock] [--note "..."]   # Verify + enforce L1/L2 gate + push
forkops export [--out ./export] [--format sql|parquet]        # Zero-lock-in Git + data export
forkops upgrade [dir] [--preview | --apply] [--yes]           # 3-way merge + single-snapshot numeric diff
forkops feedback --kind bug --title ... --body ... [--send]   # Locally PII-scrubbed Show-Before-Send report
```

Companion runtime entrypoints installed by `forkops-core`:

- `forkops-mcp [--demo] [--transport stdio|http] [--host 127.0.0.1] [--port 8080]` — Universal lean MCP server
- `forkops-worker [--once] [--reconcile] [--interval-seconds 300]` — Read-only single-workspace HubSpot sync runner

## ForkOps Cloud

ForkOps Core is 100% Apache-2.0, self-hostable on vanilla PostgreSQL 16+, and runs with zero proprietary dependencies.

For teams that prefer managed multi-tenant hosting — browser OAuth for HubSpot and MCP clients, workspace RBAC and member invites, managed background syncs, and hosted demos without operating PostgreSQL or Docker — **[ForkOps Cloud](https://forkops.ai)** builds directly on top of `forkops-core` and Read ABI v1.0 with identical package semantics. Use `forkops export` at any time to move packages, snapshots, goals, and forecasts cleanly between Cloud and self-hosted Core.

## Development & Conformance

```sh
python -m pip install -e ".[dev]"
ruff check .
pytest -q -rs
cd ui && npm ci && npm run build && npm test
```

- **Contributing & Conformance Suites A–D:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security Policy & Responsible Disclosure:** [SECURITY.md](SECURITY.md)
- **Release History:** [CHANGELOG.md](CHANGELOG.md)
- **License:** Apache License 2.0 — see [LICENSE](LICENSE).
