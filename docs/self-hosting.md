# Self-Hosting ForkOps Core on AWS (ECS/EKS + RDS PostgreSQL 16+ + OIDC)

ForkOps Core is 100% **Apache-2.0** and runs in your own VPC using **two Python containers** (`forkops-mcp` + `forkops-worker`), **vanilla PostgreSQL 16+** (e.g., AWS RDS), and **one read-only HubSpot Private App token** — with zero Node.js, zero Next.js, zero Supabase, zero server-side LLM calls, and zero outbound telemetry (`FORKOPS_FEEDBACK=off`).

With native **Enterprise OIDC SSO** (`FORKOPS_AUTH_MODE=oidc`) and the optional built-in **OAuth 2.1 DCR Proxy** (`FORKOPS_MCP_OAUTH_PROXY=true`), every user authenticates via your corporate IdP (Okta, Google Workspace, Microsoft Entra ID, or Auth0), automatically activating PostgreSQL Read ABI v1.0 isolation:

- **Member Quota Visibility (`forkops_query.v_goals`):** Owners see all quotas; members see team aggregates plus only their own personal quota (never peers' quotas).
- **Forecast Hierarchy Subtree Isolation (`v_forecast_hierarchy`, `v_forecast_submissions`):** Managers see only their own node and downward reporting subtree; reps see only their own node; owners see the entire hierarchy.
- **Per-Package `row_scope` & Revocation (`public.package_members`):** Owners can share private package forks with explicit `owner_email`, `segment`, or `pipeline_id` scopes enforced fail-closed inside PostgreSQL.

---

## Architecture Overview

```text
Claude.ai / ChatGPT / Claude Code / Codex
                   │ HTTPS (TLS 1.2+)
                   ▼
        AWS Application Load Balancer (ALB)
           │  Host: mcp.internal.example.com
           ▼
   ┌─────────────────────────────────────────┐
   │  forkops-mcp (UID 10001, port 8080)     │
   │  - Streamable HTTP MCP (/mcp)           │
   │  - Public discovery (/.well-known/*)    │
   │  - Optional OAuth 2.1 DCR proxy (/oauth)│
   │  - /healthz & /readyz                   │
   └──────────────────┬──────────────────────┘
                      │ TLS verify-full (AWS RDS Global CA)
                      ▼
       AWS RDS PostgreSQL 16+ (Vanilla PG)
                      ▲
                      │ TLS verify-full
   ┌──────────────────┴──────────────────────┐
   │  forkops-worker (UID 10001)             │
   │  - Read-only HubSpot Private App sync   │
   │  - Exponential backoff on transient err │
   │  - Optional /healthz & /readyz probe    │
   └─────────────────────────────────────────┘
```

### Non-Negotiable Security Properties

| Control | Implementation |
| --- | --- |
| **Read-Only CRM Firewall** | `ReadOnlyHubSpot` allows only allowlisted `GET` and read-only `POST .../search` / `batch/read` paths; mutating methods raise `ReadOnlyViolationError` locally before any socket I/O. |
| **Scoped Data Default (Zero Contact PII in v1)** | `/crm/objects/*/contacts*`, conversations, transcripts, default free-text custom strings, and `products.description` are excluded in v1; HubSpot owner work emails/names are synced into `public.reps` for attribution and scoping. Optional `FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES` supports `none` or an exact CSV allowlist. |
| **Non-Root Containers** | `docker/Dockerfile` uses digest-pinned `python:3.12-slim`, installs hash-verified `requirements.lock` (`--require-hashes`), runs as UID `10001` (`forkops`) with `access_log=False`, and includes a `HEALTHCHECK`. |
| **3-Role PG RLS & Read ABI** | Separate `forkops_migrator`, `forkops_worker`, and `forkops_mcp_server` roles (`NOSUPERUSER NOBYPASSRLS`), `FORCE ROW LEVEL SECURITY` on tenant tables, append-only audit triggers, and `forkops_package_reader` over Read ABI v1.0 views with server-side row caps. |
| **Sandboxed MCP App Shell** | Strict `default-src 'none'; connect-src 'none'`, build-time pinned dual SHA-256 script hashes verified at startup, runtime WebRTC/`innerHTML` hardening, offline WOFF2 fonts, and `FORKOPS_ALLOW_CUSTOM_VIEW_JS=false` by default in HTTP/OIDC mode. |
| **Hashed OAuth 2.1 Storage** | Only SHA-256 hashes of client secrets, PKCE states, browser binding cookies, auth codes, 5-min access tokens, and 30-day rotating refresh tokens are stored in `forkops_internal.oauth_proxy_*`. Replayed refresh tokens immediately revoke the entire session family. |

---

## Step 1: Provision AWS RDS PostgreSQL 16+ & RDS Global CA Bundle

1. Provision an **Amazon RDS for PostgreSQL 16** (or 17) instance in a private VPC subnet with `rds.force_ssl = 1`.
2. Download the official AWS RDS Global CA bundle and mount it into both containers (e.g., `/etc/ssl/certs/rds-global-bundle.pem` via EFS, ConfigMap, or your derived container image):

   ```sh
   curl -fsSL https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem \
     -o rds-global-bundle.pem
   ```

3. Set `FORKOPS_PG_SSLROOTCERT=/etc/ssl/certs/rds-global-bundle.pem` in both `forkops-mcp` and `forkops-worker`.
   - All non-local PostgreSQL hosts automatically default to **`sslmode=verify-full`** (using `FORKOPS_PG_SSLROOTCERT` or `sslrootcert=system`); insecure modes (`disable`, `allow`, `prefer`) on remote hosts are rejected fail-closed unless `FORKOPS_ALLOW_INSECURE_LOCAL_DB=true` is explicitly set (intended strictly for local Docker Compose bridge networks).
4. Apply the idempotent vanilla PostgreSQL migrations (`sql/0001_core_v1.sql`–`sql/0010_rulebook_lineage_overrides.sql`, tracked in `forkops_internal.schema_migrations` under an advisory lock) as your deploy-time migrator role (`forkops_migrator`):

   ```sh
   export DATABASE_URL="postgresql://forkops_migrator:<STRONG_PASSWORD>@<rds-endpoint>:5432/forkops"
   export FORKOPS_PG_SSLROOTCERT="/etc/ssl/certs/rds-global-bundle.pem"
   export FORKOPS_TEAM_ID="00000000-0000-0000-0000-000000000001"  # or your workspace UUID

   forkops init --postgres
   ```

   Then configure runtime containers with their least-privilege roles (`forkops_worker` for `forkops-worker` and `forkops_mcp_server` for `forkops-mcp`). `forkops-worker` does not run schema migrations in its polling loop unless you explicitly pass `--migrate-on-startup` or set `FORKOPS_WORKER_AUTO_MIGRATE=true`.

---

## Step 2: Create a Strictly Read-Only HubSpot Private App

In HubSpot (**Settings → Integrations → Private Apps → Create a private app**), grant **only** read scopes — never write scopes and never `crm.objects.contacts.read`:

- **Required read scopes:**
  - `crm.objects.deals.read`
  - `crm.objects.owners.read`
  - `crm.schemas.deals.read`
- **Recommended optional read scopes** (enables company firmographics, native HubSpot goals/forecasts, products/line items/quotes, and multi-currency):
  - `crm.objects.companies.read`, `crm.schemas.companies.read`
  - `crm.objects.goals.read`
  - `crm.objects.forecasts.read`, `crm.schemas.forecasts.read`
  - `crm.objects.products.read`
  - `crm.objects.line_items.read`, `crm.schemas.line_items.read`
  - `crm.objects.quotes.read`, `crm.schemas.quotes.read`
  - `settings.currencies.read`

Store the resulting Private App token in AWS Secrets Manager and inject it as `HUBSPOT_ACCESS_TOKEN` into `forkops-worker` only (`forkops-mcp` does not need `HUBSPOT_ACCESS_TOKEN` unless you wire an on-demand refresh hook).

---

## Step 3: Choose an Authentication Mode

ForkOps Core supports three deployment auth modes on Streamable HTTP:

1. **Enterprise OIDC + Built-in OAuth 2.1 DCR Proxy (Recommended for Claude.ai Web, ChatGPT, Claude Code, Codex):**
   Set `FORKOPS_AUTH_MODE=oidc` and `FORKOPS_MCP_OAUTH_PROXY=true`. `forkops-mcp` handles RFC 7591 Dynamic Client Registration, S256 PKCE, `nonce`, cookie-bound `state`, 5-minute opaque access tokens, and 30-day rotating refresh tokens with automatic replay revocation — using one standard OIDC Web App registered in Okta, Google Workspace, Entra ID, or Auth0.
2. **Direct Enterprise OIDC JWT Validation (`FORKOPS_AUTH_MODE=oidc`, `FORKOPS_MCP_OAUTH_PROXY=false`):**
   `forkops-mcp` validates asymmetric OIDC JWT bearer tokens directly against cached Discovery JWKS (`RS*`, `ES*`, `PS*`, `EdDSA` only). Ideal when your gateway or CLI clients mint IdP JWTs directly.
3. **Single-Tenant Static Bearer Token (`FORKOPS_AUTH_MODE=local`, default):**
   Set a high-entropy `FORKOPS_MCP_BEARER_TOKEN` (`>= 32` characters, e.g., `openssl rand -hex 32`). Placeholder and short tokens fail closed at startup.

### Option A: Okta Setup (OIDC + OAuth 2.1 DCR Proxy)

1. In Okta Admin Console (**Applications → Create App Integration → OIDC - OpenID Connect → Web Application**):
   - **Grant type:** Authorization Code (PKCE supported automatically).
   - **Sign-in redirect URI:** `https://mcp.internal.example.com/oauth/callback`
   - **Assignments:** Assign the Okta groups allowed to access ForkOps.
2. Under **Sign On → OpenID Connect ID Token → Groups claim filter**, emit a `groups` claim on the ID token (for example, matching `revops-admins` or your ForkOps role groups).
3. Configure `forkops-mcp` environment variables:

   ```dotenv
   FORKOPS_AUTH_MODE=oidc
   FORKOPS_MCP_OAUTH_PROXY=true
   FORKOPS_OIDC_ISSUER=https://your-org.okta.com/oauth2/default
   FORKOPS_OIDC_CLIENT_ID=<okta-client-id>
   FORKOPS_OIDC_CLIENT_SECRET=<okta-client-secret>
   FORKOPS_OIDC_AUDIENCE=<okta-client-id>
   FORKOPS_OIDC_SCOPES=openid email profile groups
   FORKOPS_OIDC_ALLOWED_DOMAINS=example.com
   FORKOPS_OIDC_OWNER_GROUPS=revops-admins
   FORKOPS_OIDC_ADMIN_EMAILS=revops-lead@example.com
   FORKOPS_OIDC_DEFAULT_ROLE=member
   ```

### Option B: Google Workspace Setup (OIDC + OAuth 2.1 DCR Proxy)

Google Workspace does not support OAuth 2.1 Dynamic Client Registration natively, so `FORKOPS_MCP_OAUTH_PROXY=true` bridges Claude.ai and ChatGPT cleanly to Google Workspace:

1. In Google Cloud Console (**APIs & Services → OAuth consent screen**):
   - Set **User Type** to **Internal** (restricts login to your Google Workspace organization).
2. Under **Credentials → Create Credentials → OAuth client ID → Web application**:
   - **Authorized redirect URI:** `https://mcp.internal.example.com/oauth/callback`
3. Configure `forkops-mcp` environment variables:

   ```dotenv
   FORKOPS_AUTH_MODE=oidc
   FORKOPS_MCP_OAUTH_PROXY=true
   FORKOPS_OIDC_ISSUER=https://accounts.google.com
   FORKOPS_OIDC_CLIENT_ID=<google-client-id>.apps.googleusercontent.com
   FORKOPS_OIDC_CLIENT_SECRET=<google-client-secret>
   FORKOPS_OIDC_AUDIENCE=<google-client-id>.apps.googleusercontent.com
   FORKOPS_OIDC_SCOPES=openid email profile
   FORKOPS_OIDC_ALLOWED_DOMAINS=example.com
   FORKOPS_OIDC_ADMIN_EMAILS=revops-lead@example.com,vp-sales@example.com
   FORKOPS_OIDC_DEFAULT_ROLE=member
   ```

### Option C: Microsoft Entra ID / Auth0 Notes

- **Microsoft Entra ID:** Set `FORKOPS_OIDC_ISSUER=https://login.microsoftonline.com/<tenant-id>/v2.0`, register `https://mcp.internal.example.com/oauth/callback` as a Web redirect URI, and add the optional ID token claims `email` and `xms_edov` / verified `email_verified` (plus `groups` or App `roles` with `FORKOPS_OIDC_GROUPS_CLAIM=groups,roles`). Because ForkOps Core strictly enforces `email_verified=true` fail-closed, ensure your IdP emits boolean `email_verified: true`.
- **Auth0:** Set `FORKOPS_OIDC_ISSUER=https://<your-tenant>.us.auth0.com/` (note Auth0's trailing slash in `iss`), add a post-login Action copying roles/groups into a custom claim (e.g., `FORKOPS_OIDC_GROUPS_CLAIM=https://forkops.example.com/groups`), and register `https://mcp.internal.example.com/oauth/callback`.

### Role Mapping Reference

| Environment Variable | Behavior |
| --- | --- |
| `FORKOPS_OIDC_ALLOWED_DOMAINS` | Optional comma-separated email domain allowlist (e.g., `example.com`). Fail-closed for OIDC login, forecast hierarchy node emails, and outbound forecast email notifications when set. |
| `FORKOPS_OIDC_ADMIN_EMAILS` | Comma-separated emails mapped to `owner` (full read/write, package authoring, all quotas/hierarchy). |
| `FORKOPS_OIDC_OWNER_GROUPS` | Comma-separated IdP group names mapped to `owner`. |
| `FORKOPS_OIDC_MEMBER_GROUPS` | Optional comma-separated IdP groups mapped to `member` when `FORKOPS_OIDC_DEFAULT_ROLE=viewer`. |
| `FORKOPS_OIDC_DEFAULT_ROLE` | Default role for authenticated users not in owner/member mappings: `member` (default) or `viewer` (never `owner`). |
| `FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS` | **Required** for `POST /oauth/register` (DCR fails closed when unset). Comma-separated HTTPS domain allowlist for DCR `redirect_uris` (e.g., `claude.ai,claude.com,chatgpt.com,openai.com`). RFC 8252 loopback `http://127.0.0.1` / `localhost` remains permitted alongside configured domains for local CLIs. |
| `FORKOPS_OAUTH_MAX_REGISTERED_CLIENTS` | Optional bounded cap on active DCR clients per workspace (default `256`). |
| `FORKOPS_TRUSTED_PROXY_HOPS` | Number of trusted reverse-proxy hops (e.g. `1` behind an AWS ALB) used to extract client IPs from the right of `X-Forwarded-For` (`0` default ignores `X-Forwarded-For`). |

---

## Step 4: Deploy on AWS ECS Fargate or EKS Behind an ALB

### Build & Push the Image

Build from the repository root using `docker/Dockerfile` (runs as non-root UID `10001`):

```sh
docker build -f docker/Dockerfile -t <aws-account>.dkr.ecr.<region>.amazonaws.com/forkops-core:latest .
docker push <aws-account>.dkr.ecr.<region>.amazonaws.com/forkops-core:latest
```

### Container 1: `forkops-mcp` (ECS Service / EKS Deployment)

- **Command:**

  ```json
  ["forkops-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8080"]
  ```

- **Environment variables** (inject secrets from AWS Secrets Manager / SSM Parameter Store):
  - `DATABASE_URL`
  - `FORKOPS_PG_SSLROOTCERT=/etc/ssl/certs/rds-global-bundle.pem`
  - `FORKOPS_TEAM_ID=<workspace-uuid>`
  - `FORKOPS_PUBLIC_HOST=mcp.internal.example.com` (comma-separated if also accepting the raw ALB DNS name)
  - `FORKOPS_MCP_RESOURCE_URL=https://mcp.internal.example.com/mcp`
  - `FORKOPS_FEEDBACK=off`
  - Plus either OIDC + OAuth proxy env vars (Step 3) **or** `FORKOPS_MCP_BEARER_TOKEN` (`local` mode).
- **AWS ALB & Target Group settings:**
  - Terminate TLS 1.2+ on the ALB listener (`443`) using an ACM certificate for `mcp.internal.example.com`, forwarding HTTP `8080` to the ECS/EKS target group.
  - **Target Group Health Check Path:** `/readyz` (or `/healthz` for liveness). Health endpoints bypass DNS-rebinding `Host` checks so AWS ALB's private-IP health probes always receive `200 OK`, while `/mcp` strictly validates `Host` and `Origin` against `FORKOPS_PUBLIC_HOST` / `FORKOPS_MCP_RESOURCE_URL`.
  - Set ALB idle timeout to at least **120 seconds** for analytical package queries.

### Container 2: `forkops-worker` (ECS Service / EKS Deployment — desired count `1`)

- **Command:**

  ```json
  ["forkops-worker", "--interval-seconds", "300"]
  ```

- **Environment variables:**
  - `DATABASE_URL`
  - `FORKOPS_PG_SSLROOTCERT=/etc/ssl/certs/rds-global-bundle.pem`
  - `FORKOPS_TEAM_ID=<workspace-uuid>`
  - `HUBSPOT_ACCESS_TOKEN=<read-only-private-app-token>`
  - `FORKOPS_WORKER_HEALTH_PORT=8081` (optional lightweight `/healthz` + `/readyz` probe for ECS/EKS)
  - `FORKOPS_CADENCE_ENABLED=true` (default `true`; runs the automated `sales_forecast` cycle-open & deadline-reminder pass every 15 minutes using least-privilege `forkops_worker` grants from `sql/0008_worker_forecast_cadence.sql`; set `false` to disable)
  - `FORKOPS_FEEDBACK=off`
- **Resilience behavior:** Transient HubSpot or RDS errors are caught, logged as allowlisted JSON (`worker_sync_failed`, zero secrets/PII), and retried with bounded exponential backoff (`10s → 300s`). After 5 consecutive failures (or DB unreachability), `/readyz` flips to `503` while `/healthz` remains `200`.

---

## Step 5: Connect AI Clients

### Claude.ai Web

1. Open **Settings → Connectors → Add custom connector** (requires `FORKOPS_MCP_OAUTH_PROXY=true`).
2. Enter the MCP server URL:

   ```text
   https://mcp.internal.example.com/mcp
   ```

3. Click **Connect**. Claude.ai automatically fetches `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`, registers via `/oauth/register` (DCR), and opens your Okta / Google Workspace / Entra ID SSO login screen.

### ChatGPT

1. Open **Settings → Apps & Connectors → Create / Add MCP Connector** (requires `FORKOPS_MCP_OAUTH_PROXY=true`).
2. Enter the MCP server URL:

   ```text
   https://mcp.internal.example.com/mcp
   ```

3. Choose **OAuth** authentication. ChatGPT auto-discovers metadata, performs DCR + S256 PKCE, and redirects you through corporate SSO.

### Claude Code

- **With OIDC + OAuth 2.1 DCR Proxy (`FORKOPS_MCP_OAUTH_PROXY=true`):**

  ```sh
  claude mcp add --transport http forkops https://mcp.internal.example.com/mcp
  ```

  Run `/mcp` inside Claude Code to sign in through your browser via Okta / Google Workspace / Entra ID.

- **With Static Bearer Token (`FORKOPS_AUTH_MODE=local`):**

  ```sh
  claude mcp add --transport http forkops https://mcp.internal.example.com/mcp \
    --header "Authorization: Bearer ${FORKOPS_MCP_BEARER_TOKEN}"
  ```

### Codex

Add ForkOps to `~/.codex/config.toml`:

- **With OIDC + OAuth 2.1 DCR Proxy:**

  ```toml
  [mcp_servers.forkops]
  url = "https://mcp.internal.example.com/mcp"
  ```

- **With Static Bearer Token (`FORKOPS_AUTH_MODE=local`):**

  ```toml
  [mcp_servers.forkops]
  url = "https://mcp.internal.example.com/mcp"
  bearer_token_env_var = "FORKOPS_MCP_BEARER_TOKEN"
  ```

---

## Step 6: Verification & Troubleshooting

Verify public discovery and health endpoints after deployment:

```sh
curl -fsS https://mcp.internal.example.com/healthz
curl -fsS https://mcp.internal.example.com/readyz
curl -fsS https://mcp.internal.example.com/.well-known/mcp.json
curl -fsS https://mcp.internal.example.com/.well-known/oauth-protected-resource/mcp
curl -fsS https://mcp.internal.example.com/.well-known/oauth-authorization-server
```

Verify `/mcp` fails closed without credentials (`401 Unauthorized` with `WWW-Authenticate: Bearer ... resource_metadata=...`):

```sh
curl -i -X POST https://mcp.internal.example.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

### Common Issues

- **`421 Invalid Host header` on `/mcp`:** Ensure `FORKOPS_PUBLIC_HOST` or `FORKOPS_MCP_RESOURCE_URL` matches the exact `Host` header forwarded by your ALB/reverse proxy.
- **`401 Unauthorized` after OIDC login:** Check that your IdP emits boolean `email_verified: true` in the ID token, that the user's domain matches `FORKOPS_OIDC_ALLOWED_DOMAINS`, and that `FORKOPS_OIDC_ISSUER` matches the exact `iss` string in the token (including trailing slash for Auth0).
- **`invalid_grant` on refresh after a network glitch:** ForkOps rotates refresh tokens on every use and revokes the entire session family if a rotated refresh token is replayed. Simply reconnect the MCP client to start a clean session.
- **RDS SSL handshake failure:** Confirm `/etc/ssl/certs/rds-global-bundle.pem` exists inside the container, is readable by UID `10001` (`chmod 644`), and matches the RDS hostname (no CNAME mismatch under `sslmode=verify-full`).
