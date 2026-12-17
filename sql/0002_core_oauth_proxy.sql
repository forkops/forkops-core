-- ============================================================================
-- ForkOps Core · Additive Migration 0002: Built-in OAuth 2.1 DCR Proxy Store
-- License: Apache-2.0
--
-- Design Guarantees:
--   1. 100% vanilla PostgreSQL 16+ (zero external auth/hosting/billing schemas).
--   2. Strictly isolated inside `forkops_internal` with ZERO privileges for
--      `PUBLIC` or `forkops_package_reader` (Read ABI v1.0 untouched).
--   3. Stores ONLY SHA-256 hashes of client secrets, upstream states, browser
--      binding cookies, authorization codes, and opaque access/refresh tokens.
--   4. Supports OAuth 2.1 S256 PKCE, dynamic client registration (RFC 7591),
--      single-use authorization codes, and rotating refresh token families with
--      automatic full-family revocation on replay detection.
--   5. Safe to replay idempotently.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS forkops_internal;

REVOKE ALL ON SCHEMA forkops_internal FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON SCHEMA forkops_internal FROM forkops_package_reader;
  END IF;
END $$;

-- 1. RFC 7591 Dynamic Client Registrations
CREATE TABLE IF NOT EXISTS forkops_internal.oauth_proxy_clients (
  team_id uuid NOT NULL,
  client_id text NOT NULL CHECK (length(btrim(client_id)) BETWEEN 8 AND 128),
  client_secret_hash text,
  client_name text NOT NULL DEFAULT 'MCP Client'
    CHECK (length(btrim(client_name)) BETWEEN 1 AND 128),
  redirect_uris jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(redirect_uris) = 'array'),
  grant_types jsonb NOT NULL DEFAULT '["authorization_code","refresh_token"]'::jsonb
    CHECK (jsonb_typeof(grant_types) = 'array'),
  response_types jsonb NOT NULL DEFAULT '["code"]'::jsonb
    CHECK (jsonb_typeof(response_types) = 'array'),
  token_endpoint_auth_method text NOT NULL DEFAULT 'none'
    CHECK (token_endpoint_auth_method IN ('none', 'client_secret_post', 'client_secret_basic')),
  scope text NOT NULL DEFAULT 'mcp:tools'
    CHECK (length(btrim(scope)) BETWEEN 1 AND 512),
  created_at timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  revoked_at timestamptz,
  PRIMARY KEY (team_id, client_id)
);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_clients_active
  ON forkops_internal.oauth_proxy_clients (team_id, client_id)
  WHERE revoked_at IS NULL;

-- 2. Pending Upstream OIDC PKCE Authorization Requests (short-lived, single-use)
CREATE TABLE IF NOT EXISTS forkops_internal.oauth_proxy_auth_requests (
  state_hash text PRIMARY KEY CHECK (length(state_hash) = 64),
  team_id uuid NOT NULL,
  client_id text NOT NULL,
  redirect_uri text NOT NULL CHECK (length(btrim(redirect_uri)) BETWEEN 1 AND 1024),
  client_state text,
  code_challenge text NOT NULL CHECK (length(btrim(code_challenge)) BETWEEN 43 AND 128),
  code_challenge_method text NOT NULL DEFAULT 'S256' CHECK (code_challenge_method = 'S256'),
  resource text,
  scope text NOT NULL DEFAULT 'mcp:tools',
  upstream_code_verifier text NOT NULL CHECK (length(btrim(upstream_code_verifier)) BETWEEN 43 AND 128),
  upstream_nonce text NOT NULL CHECK (length(btrim(upstream_nonce)) BETWEEN 16 AND 128),
  browser_binding_hash text NOT NULL CHECK (length(browser_binding_hash) = 64),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (team_id, client_id)
    REFERENCES forkops_internal.oauth_proxy_clients(team_id, client_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_auth_requests_expires
  ON forkops_internal.oauth_proxy_auth_requests (expires_at);

-- 3. Single-Use MCP Authorization Codes (60s TTL)
CREATE TABLE IF NOT EXISTS forkops_internal.oauth_proxy_auth_codes (
  code_hash text PRIMARY KEY CHECK (length(code_hash) = 64),
  team_id uuid NOT NULL,
  client_id text NOT NULL,
  redirect_uri text NOT NULL CHECK (length(btrim(redirect_uri)) BETWEEN 1 AND 1024),
  code_challenge text NOT NULL CHECK (length(btrim(code_challenge)) BETWEEN 43 AND 128),
  resource text,
  scope text NOT NULL DEFAULT 'mcp:tools',
  subject text NOT NULL CHECK (length(btrim(subject)) BETWEEN 1 AND 256),
  actor_email text NOT NULL CHECK (length(btrim(actor_email)) BETWEEN 3 AND 320),
  actor_role text NOT NULL CHECK (actor_role IN ('owner', 'member', 'viewer')),
  actor_groups jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(actor_groups) = 'array'),
  row_scope jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(row_scope) = 'object'),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (team_id, client_id)
    REFERENCES forkops_internal.oauth_proxy_clients(team_id, client_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_auth_codes_expires
  ON forkops_internal.oauth_proxy_auth_codes (expires_at);

-- 4. Hashed Opaque Access (5-min) & Rotating Refresh (30-day) Tokens
CREATE TABLE IF NOT EXISTS forkops_internal.oauth_proxy_tokens (
  token_hash text PRIMARY KEY CHECK (length(token_hash) = 64),
  token_type text NOT NULL CHECK (token_type IN ('access', 'refresh')),
  family_id uuid NOT NULL,
  team_id uuid NOT NULL,
  client_id text NOT NULL,
  resource text,
  scope text NOT NULL DEFAULT 'mcp:tools',
  subject text NOT NULL CHECK (length(btrim(subject)) BETWEEN 1 AND 256),
  actor_email text NOT NULL CHECK (length(btrim(actor_email)) BETWEEN 3 AND 320),
  actor_role text NOT NULL CHECK (actor_role IN ('owner', 'member', 'viewer')),
  actor_groups jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(actor_groups) = 'array'),
  row_scope jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(row_scope) = 'object'),
  expires_at timestamptz NOT NULL,
  rotated_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (team_id, client_id)
    REFERENCES forkops_internal.oauth_proxy_clients(team_id, client_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_tokens_family
  ON forkops_internal.oauth_proxy_tokens (family_id);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_tokens_team_email
  ON forkops_internal.oauth_proxy_tokens (team_id, actor_email, token_type)
  WHERE revoked_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_tokens_expires
  ON forkops_internal.oauth_proxy_tokens (expires_at);

-- Enforce strict zero-privilege boundary for PUBLIC and forkops_package_reader.
REVOKE ALL ON ALL TABLES IN SCHEMA forkops_internal FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON ALL TABLES IN SCHEMA forkops_internal FROM forkops_package_reader;
  END IF;
END $$;
