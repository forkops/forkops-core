# Security Policy

## Supported Versions

Security fixes are released on the active `1.x` line (`main` branch).

| Version | Supported |
| --- | --- |
| `1.x` | Yes |
| `< 1.0` | No |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues, pull requests, or discussions.

Instead, report privately using either:

1. **GitHub Private Vulnerability Reporting:** [Open a private security advisory](https://github.com/forkops/forkops-core/security/advisories/new)
2. **Email:** `security@forkops.ai`

Please include:

- Affected version, component, or file path
- Clear reproduction steps or a minimal proof of concept
- Expected impact and any suggested remediation

We aim to acknowledge reports within **48 hours**, provide an initial triage assessment within **5 business days**, and coordinate a fix and public advisory once resolved.

## Security Model & Non-Negotiable Guarantees

ForkOps Core is engineered around fail-closed isolation and minimal privilege:

### 1. Strictly Read-Only CRM Connectors

- `ReadOnlyHubSpot` (`src/forkops_core/connectors/hubspot/client.py`) enforces a fail-closed HTTP method and path allowlist **before** any request reaches the network transport.
- Only allowlisted `GET` endpoints and read-only `POST .../search` / `POST .../batch/read` endpoints under HubSpot API `2026-09` are permitted.
- Any mutating HTTP method (`PUT`, `PATCH`, `DELETE`, or creation `POST`) raises `ReadOnlyViolationError` locally.
- Required CRM scopes (`src/forkops_core/connectors/hubspot/scopes.json`) are strictly read-only (`crm.objects.deals.read`, `crm.objects.owners.read`, `crm.schemas.deals.read`, plus optional read scopes for companies, goals, forecasts, products, line items, and quotes).

### 2. Zero Personal Contact PII

- Contact endpoints (`/crm/objects/*/contacts*`) and free-text notes/transcripts are permanently blocked at the HTTP firewall.
- Custom property ingestion (`select_safe_custom_properties` in `src/forkops_core/connectors/hubspot/custom_fields.py`) denies personal emails, phone numbers, home street addresses, government/financial identifiers, personal names, free-text notes, call transcripts, recordings, and credential-like fields.
- Only B2B company firmographics (`city`, `state`, `country`, `postal_code`, `industry`, `numberofemployees`, `annualrevenue`) and allowlisted deal/RevOps metrics are mirrored.

### 3. Strict Sandboxed UI & CSP (`connect-src 'none'`)

- The unified SEP-1865 MCP App shell (`src/forkops_core/mcp/app_shell.py`) enforces:
  - `default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'`
  - Dual SHA-256 script hash pinning (`forkops-inner-sha256` and `forkops-viz-sha256`) verified on import and at build time
  - Offline bundled OFL WOFF2 fonts (`font-src data:`) and inline SVG wordmark (`img-src data:`) with zero external network fetches
  - Nested iframe isolation (`sandbox="allow-scripts"`, never `allow-same-origin`) and strict `postMessage` origin/type allowlisting
- `ui/verify-bundle.mjs` fails CI if `eval`, `new Function`, `fetch`, `XMLHttpRequest`, `WebSocket`, `sendBeacon`, `allow-same-origin`, or third-party `node_modules` bundles appear in `ui/dist/`.

### 4. Least-Privilege SQL Read ABI & Fail-Closed Scoping

- Package queries execute through a read-only SELECT AST guard (`src/forkops_core/db/sql_query.py`) under the `forkops_package_reader` PostgreSQL role, which holds zero privileges on `public.*` base tables.
- Every Read ABI v1.0 view (`forkops_query.v_*`) is declared `WITH (security_barrier = true, security_invoker = false)` and fails closed (returning zero rows) when `forkops.team_id` is unset or malformed.
- Row-scope filters (`owner_email`, `segment`, `pipeline_id`), Member Quota Visibility (`v_goals`), and recursive forecast subtree isolation (`v_forecast_hierarchy`, `v_forecast_submissions`) are enforced inside PostgreSQL views and verified by Conformance Suite C.

### 5. Zero-Spyware Default & Credential Hygiene

- `FORKOPS_FEEDBACK` defaults strictly to `off`; ForkOps Core transmits zero background telemetry.
- `forkops feedback` locally redacts emails, URLs, UUIDs, tokens, currency amounts, and raw SQL and sends nothing unless explicitly invoked with `--send` and interactive human `SEND` confirmation.
- When running Streamable HTTP (`forkops-mcp --transport http`), always set a strong `FORKOPS_MCP_BEARER_TOKEN`, keep `.env` files gitignored with mode `600`, and place TLS termination in front of any non-loopback deployment.
