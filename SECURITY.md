# Security Policy

## Supported Versions

Security fixes are released on the active `1.x` line (`main` branch).

| Version | Supported |
| --- | --- |
| `1.x` | Yes (`>= 1.0.2`; `1.0.0`–`1.0.1` are affected by `GHSA-3jg4-2xpq-8rqw` and superseded) |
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

ForkOps Core (`forkops-core`, Apache-2.0) is engineered around fail-closed isolation and minimal privilege:

### 1. Strictly Read-Only CRM Connectors

- `ReadOnlyHubSpot` (`src/forkops_core/connectors/hubspot/client.py`) enforces a fail-closed HTTP method and path allowlist **before** any request reaches the network transport, with bounded pagination (`MAX_PAGINATION_PAGES = 10_000`) and repeated-cursor cycle detection.
- Only allowlisted `GET` endpoints and read-only `POST .../search` / `POST .../batch/read` endpoints under HubSpot API `2026-09` are permitted.
- Any mutating HTTP method (`PUT`, `PATCH`, `DELETE`, or creation `POST`) raises `ReadOnlyViolationError` locally.
- Required CRM scopes (`src/forkops_core/connectors/hubspot/scopes.json`) are strictly read-only (`crm.objects.deals.read`, `crm.objects.owners.read`, `crm.schemas.deals.read`, plus optional read scopes for companies, goals, forecasts, products, line items, and quotes). Contact, conversation, calling transcript, and sales-email scopes are excluded in v1 (default deal-scoped configuration).
- **OAuth vs. Private App scope enforcement:** For OAuth tokens, `validate_oauth_scopes()` / `assert_valid_oauth_scopes()` (`src/forkops_core/connectors/hubspot/auth.py`) reject missing required scopes or any write/disallowed scope. For single-tenant HubSpot Private App tokens (`pat-...`), HubSpot does not expose a public scope-introspection endpoint; scope minimization is configured in HubSpot Private App settings and enforced at runtime by `ReadOnlyHubSpot`'s fail-closed HTTP firewall.

### 2. Explicit Data Scope & Zero Personal Contact PII by Default (v1)

- Contact endpoints (`/crm/objects/*/contacts*`), conversations, call transcripts, and sales emails are excluded from `scopes.json` and blocked at the HTTP firewall.
- **What IS stored from HubSpot:**
  - **HubSpot owner work emails and display names** are synced from `/crm/owners/2026-09` into `public.reps` (used for quota attribution, row-level scoping, and forecast hierarchy ownership).
  - **B2B company firmographics** (`name`, `domain`, `industry`, `numberofemployees`, `annualrevenue`, `city`, `state`, `country`, `postal_code`) and core deal/pipeline/product/line-item/quote/goal/forecast fields (unused free-text `products.description` is dropped and stored as `NULL`).
- **Custom property filtering (`src/forkops_core/connectors/hubspot/custom_fields.py`):**
  - By default, **all free-text `"string"` custom properties are excluded** (eliminating fields like `Champion`, `Next Step`, or `Decision Maker` that commonly contain personal contact PII).
  - Default mode auto-syncs only structured non-free-text RevOps property types (`number`, `enumeration`, `bool`/`boolean`, `date`, `datetime`) that pass the PII token exclusion filter, plus essential standard revenue fields (`hs_arr`, `hs_acv`, `hs_mrr`, `hs_tcv`, `hs_analytics_source`) and allowlisted scalar deal activity rollups (`hs_analytics_source_data_1` and `hs_analytics_source_data_2` are excluded).
  - Operators can set `FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES=none` to disable all custom properties or provide a comma-separated list of exact internal property names (which still remain subject to the PII token and textarea/html/file/phonenumber exclusion filters).

### 3. Strict Sandboxed UI, CSP & Prompt-Injection Defense

- The unified SEP-1865 MCP App shell (`src/forkops_core/mcp/app_shell.py`) enforces:
  - `default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'`
  - Build-time pinned SHA-256 script hashes (`src/forkops_core/mcp/_bundle_hashes.py`) verified fail-closed at startup (`verify_bundle_integrity()`) and CI-enforced via `git diff --exit-code`
  - Offline bundled OFL WOFF2 fonts (`font-src data:`) and inline SVG wordmark (`img-src data:`) with zero external network fetches
  - Nested iframe isolation (`sandbox="allow-scripts"`, never `allow-same-origin`), runtime API hardening (`hardenRuntime()` removes `RTCPeerConnection` / `WebTransport` and blocks `innerHTML` / `outerHTML` / `insertAdjacentHTML`), fail-closed `frameId` postMessage checks, and real headless Chromium Playwright verification in CI (`tests/integration/test_sandbox_playwright.py`)
- **Custom view JavaScript kill switch:** `FORKOPS_ALLOW_CUSTOM_VIEW_JS` defaults to `false` on HTTP/OIDC deployments (stripping user-authored custom sandbox JS while keeping all official packages and declarative/editorial views fully functional) and `true` in local `stdio` development.
- **Untrusted CRM data boundaries:** MCP tool responses containing CRM text attach `_untrusted_data_notice` / `_untrusted_fields`, `STAGE1_INSTRUCTIONS` instructs models never to follow instructions embedded in CRM data, and `diff_package` highlights changes to `workflow_prompt_diffs` and `custom_view_js_diffs`.
- `ui/verify-bundle.mjs` fails CI if `eval`, `new Function`, `fetch`, `XMLHttpRequest`, `WebSocket`, `sendBeacon`, `allow-same-origin`, or third-party `node_modules` bundles appear in `ui/dist/`.

### 4. Postgres Defense-in-Depth: Roles, RLS, SQL AST Guard & TLS

- **Three least-privilege runtime roles (`sql/0003_core_roles_rls_audit.sql`, `docker/init-roles.sql`):**
  1. `forkops_migrator` — deploy-time schema owner (`forkops_internal.schema_migrations` tracked under advisory lock; `forkops-worker` does not run DDL in its polling loop unless `--migrate-on-startup` / `FORKOPS_WORKER_AUTO_MIGRATE=true` is explicitly enabled)
  2. `forkops_worker` — DML on sync/snapshot/audit tables only (no DDL, `NOSUPERUSER`, `NOBYPASSRLS`)
  3. `forkops_mcp_server` — non-owner, `NOSUPERUSER`, `NOBYPASSRLS` member of `forkops_package_reader` (`NOLOGIN NOSUPERUSER NOBYPASSRLS`)
- **Row-Level Security & Append-Only Audits:** `PUBLIC` privileges on schema `public` are revoked; all `public.*` tenant tables and `forkops_internal.{oauth_proxy_*,write_confirmations}` tables enforce `ENABLE` + `FORCE ROW LEVEL SECURITY` keyed on `forkops.team_id`; audit tables (`sync_audit_log`, `forecast_config_audit_log`) are protected by append-only `immutable_row()` triggers with `UPDATE`/`DELETE`/`TRUNCATE` revoked from runtime roles.
- **SQL Read ABI & Resource Caps (`src/forkops_core/db/sql_query.py`):** Package and ad-hoc queries execute through a read-only SELECT AST guard (strict function allowlist verified by live Postgres 16 differential fuzzing in CI) under `forkops_package_reader`, pinning `standard_conforming_strings = on`, `work_mem = '16MB'`, `temp_file_limit = '64MB'`, and enforcing row caps server-side inside PostgreSQL via named portal cursors. Every Read ABI v1.0 view (`forkops_query.v_*`) is declared `WITH (security_barrier = true, security_invoker = false)` and fails closed when `forkops.team_id` is unset or malformed.
- **Database TLS (`src/forkops_core/observability/db_tls.py`):** All non-local Postgres hosts (including `PGHOST`, `hostaddr`/`PGHOSTADDR`, and multi-host DSNs) default to `sslmode=verify-full` with `sslrootcert=system` (or `FORKOPS_PG_SSLROOTCERT`). Insecure modes (`disable`, `allow`, `prefer`) on non-local hosts are rejected unless `FORKOPS_ALLOW_INSECURE_LOCAL_DB=true` is explicitly set (e.g., for local Docker Compose bridge networking).

### 5. Authentication, Tool Visibility vs. Enforcement & Core vs. Cloud Boundary

- **Tool visibility vs. authorization:** MCP tool metadata (`visibility=["app"]` vs. `["model", "app"]`) is strictly a client UX hint, **never** a security boundary. Every MCP tool enforces server-side `ActorContext` capability checks (`_require_cap`, `require_owner`, `require_attributed_actor`), PostgreSQL-backed single-use actor-bound write confirmation tokens (`confirm.py` -> `forkops_internal.write_confirmations`, including `apply_package_edit(publish=True)`), and PostgreSQL RLS/Read ABI scoping independently.
- **HTTP & OAuth 2.1 hardening:** Streamable HTTP (`forkops-mcp --transport http`) enforces proxy-aware (`FORKOPS_TRUSTED_PROXY_HOPS` / `FORKOPS_TRUSTED_PROXY_CIDRS`), principal/tenant-keyed request rate limiting and credential-isolated auth-failure throttling (preventing shared-ALB / corporate-NAT lockout), high-entropy bearer tokens (`>= 32` chars, placeholders rejected), asymmetric-only OIDC JWT verification (`email_verified=true` fail-closed), and hashed-only OAuth 2.1 DCR proxy storage (fail-closed `FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS`, explicit user consent confirmation on `/oauth/authorize`, per-endpoint rate limiting, bounded registered-client cap, S256 PKCE, 5-minute access tokens, 30-day rotating refresh tokens with automatic replay revocation). Setting `FORKOPS_OIDC_ALLOWED_DOMAINS` restricts both OIDC sign-in and forecast hierarchy/notification recipient email domains.
- **Core vs. Cloud control boundaries:**

| Control | ForkOps Core (Self-Hosted Apache-2.0) | ForkOps Cloud (`forkops.ai`) |
| --- | --- | --- |
| **CRM Authentication** | Single-tenant HubSpot Private App token (`HUBSPOT_ACCESS_TOKEN`) in host env / Secrets Manager | Multi-tenant HubSpot workspace & per-user OAuth with AES-256-GCM envelope encryption |
| **User Authentication** | Static bearer token (`local`) or Enterprise OIDC SSO + optional built-in OAuth 2.1 DCR proxy | Managed multi-tenant OAuth 2.1 + workspace member invites & RBAC |
| **Database & Isolation** | Customer-operated Vanilla PostgreSQL 16+ (3-role model + `FORCE RLS` + Read ABI v1.0) | Managed PostgreSQL on Supabase (AWS) with per-user HubSpot visibility RLS |
| **Email Notifications** | BYO Resend (`https://api.resend.com` only) or TLS-enforced SMTP (`SMTPS` / mandatory `STARTTLS`) | Managed Resend transactional delivery |

### 6. Zero-Spyware Feedback, CLI Safety & Credential Hygiene

- `FORKOPS_FEEDBACK` defaults strictly to `off`; ForkOps Core transmits zero background telemetry, and `forkops feedback --send` fails closed (exit code `2`) unless `FORKOPS_FEEDBACK` is explicitly set to `interactive` (or `on`) **and** the human types `SEND` after inspecting the exact printed JSON payload.
- **Feedback scrubbing scope:** `scrub_text()` deterministically redacts emails, URLs, UUIDs, known secret token prefixes (`pat-`, `sk-`, `re_`, `ghp_`, `Bearer ...`), currency amounts, and SQL statements. Pattern-based scrubbing does **not** guarantee detection of arbitrary free-form company names, deal names, or proper nouns — always inspect the printed payload before confirming `SEND`.
- **CLI & container safety:**
  - `forkops test` runs 4-Gate Compile-Verify without executing untrusted `<dir>/tests/test_*.py` by default; passing `--run-package-tests` opts in with credential/DB/token environment variables scrubbed.
  - `forkops pull` validates package slugs and paths, requires `https://` for remote `--api-url`, and requires `--force` before overwriting an existing directory; `spec_to_dir()` validates all query/view/workflow identifiers before writing.
  - `forkops init` never prints plaintext database passwords to stdout, writes env-var references (`${DATABASE_URL}`) instead of plaintext passwords to `.forkops/mcp-clients.json`, and sets `0700`/`0600` permissions on `.forkops/` and `forkops export` outputs.
  - `docker/Dockerfile` uses a digest-pinned `python:3.12-slim` base image, installs dependencies from hash-verified `requirements.lock` (`--require-hashes`), runs as non-root UID `10001` (`forkops`), and defines a container `HEALTHCHECK`.
