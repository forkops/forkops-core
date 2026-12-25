-- ============================================================================
-- ForkOps Core · Additive Migration 0007 · Enterprise Security Audit Hardening
-- License: Apache-2.0
--
-- Adds vanilla PostgreSQL 16+ tables inside `forkops_internal`:
--   1. `forkops_internal.write_confirmations` — multi-replica, TTL-bounded,
--      single-use actor/payload-bound write confirmation tokens for high-impact
--      MCP mutations (`patch_package`, `apply_package_edit`, `publish_package`,
--      `manage_forecast`, `manage_package_access`).
--   2. `forkops_internal.oauth_proxy_consent_requests` — short-lived, single-use
--      explicit user consent challenges for `GET /oauth/authorize` ->
--      `POST /oauth/authorize` before redirecting to the upstream OIDC IdP.
--
-- Design Guarantees:
--   1. 100% vanilla PostgreSQL 16+ (zero cloud/provider dependencies).
--   2. Strictly isolated inside `forkops_internal` with ZERO privileges for
--      `PUBLIC`, `forkops_package_reader`, or `forkops_worker` (Read ABI v1.0
--      untouched).
--   3. Stores ONLY SHA-256 hashes of confirmation tokens, consent tokens, and
--      browser binding cookies (never plaintext secrets).
--   4. Enforces `ENABLE` + `FORCE ROW LEVEL SECURITY` keyed on `forkops.team_id`
--      using initplan-cached `(SELECT NULLIF(current_setting(...), '')::uuid)`.
--   5. Safe to replay idempotently.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS forkops_internal;

REVOKE ALL ON SCHEMA forkops_internal FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON SCHEMA forkops_internal FROM forkops_package_reader;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    REVOKE ALL ON SCHEMA forkops_internal FROM forkops_worker;
  END IF;
END $$;

-- 1. Multi-Replica PostgreSQL-Backed Write Confirmation Store
CREATE TABLE IF NOT EXISTS forkops_internal.write_confirmations (
  token_hash text PRIMARY KEY CHECK (length(token_hash) = 64),
  team_id uuid NOT NULL,
  actor_role text NOT NULL CHECK (actor_role IN ('owner', 'member', 'viewer')),
  actor_email text NOT NULL DEFAULT '',
  actor_user_id text NOT NULL DEFAULT '',
  action text NOT NULL CHECK (length(btrim(action)) BETWEEN 1 AND 128),
  target text NOT NULL CHECK (length(target) <= 256),
  payload_hash text NOT NULL CHECK (length(payload_hash) = 64),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_write_confirmations_team_expires
  ON forkops_internal.write_confirmations (team_id, expires_at);

CREATE INDEX IF NOT EXISTS idx_write_confirmations_expires
  ON forkops_internal.write_confirmations (expires_at);

-- 2. Explicit User Consent Challenges for OAuth 2.1 DCR Proxy (`GET` -> `POST /oauth/authorize`)
CREATE TABLE IF NOT EXISTS forkops_internal.oauth_proxy_consent_requests (
  consent_hash text PRIMARY KEY CHECK (length(consent_hash) = 64),
  team_id uuid NOT NULL,
  client_id text NOT NULL,
  redirect_uri text NOT NULL CHECK (length(btrim(redirect_uri)) BETWEEN 1 AND 1024),
  client_state text,
  code_challenge text NOT NULL CHECK (length(btrim(code_challenge)) BETWEEN 43 AND 128),
  code_challenge_method text NOT NULL DEFAULT 'S256' CHECK (code_challenge_method = 'S256'),
  resource text,
  scope text NOT NULL DEFAULT 'mcp:tools',
  browser_binding_hash text NOT NULL CHECK (length(browser_binding_hash) = 64),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (team_id, client_id)
    REFERENCES forkops_internal.oauth_proxy_clients(team_id, client_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_consent_requests_team_expires
  ON forkops_internal.oauth_proxy_consent_requests (team_id, expires_at);

CREATE INDEX IF NOT EXISTS idx_oauth_proxy_consent_requests_expires
  ON forkops_internal.oauth_proxy_consent_requests (expires_at);

-- 3. Strict Least-Privilege Grants & Tenant RLS (ENABLE + FORCE RLS)
REVOKE ALL ON TABLE
  forkops_internal.write_confirmations,
  forkops_internal.oauth_proxy_consent_requests
FROM PUBLIC;

DO $$
DECLARE
  tbl text;
  new_tables text[] := ARRAY[
    'write_confirmations',
    'oauth_proxy_consent_requests'
  ];
  policy_roles text;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    REVOKE ALL ON TABLE
      forkops_internal.write_confirmations,
      forkops_internal.oauth_proxy_consent_requests
    FROM forkops_package_reader;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    REVOKE ALL ON TABLE
      forkops_internal.write_confirmations,
      forkops_internal.oauth_proxy_consent_requests
    FROM forkops_worker;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    GRANT ALL ON TABLE
      forkops_internal.write_confirmations,
      forkops_internal.oauth_proxy_consent_requests
    TO forkops_migrator;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_mcp_server') THEN
    GRANT USAGE ON SCHEMA forkops_internal TO forkops_mcp_server;
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
      forkops_internal.write_confirmations,
      forkops_internal.oauth_proxy_consent_requests
    TO forkops_mcp_server;
    BEGIN
      GRANT SET ON PARAMETER temp_file_limit TO forkops_mcp_server;
      ALTER ROLE forkops_package_reader SET temp_file_limit = '64MB';
    EXCEPTION WHEN insufficient_privilege OR undefined_object THEN
      NULL;
    END;
  END IF;

  SELECT COALESCE(string_agg(quote_ident(rolname), ', ' ORDER BY rolname), '')
    INTO policy_roles
    FROM pg_roles
   WHERE rolname IN (
           'forkops_migrator',
           'forkops_worker',
           'forkops_mcp_server',
           'forkops_package_reader'
         )
      OR (rolname = current_user AND NOT rolsuper AND NOT rolbypassrls);

  FOREACH tbl IN ARRAY new_tables LOOP
    EXECUTE format('ALTER TABLE forkops_internal.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE forkops_internal.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format('DROP POLICY IF EXISTS forkops_tenant_isolation ON forkops_internal.%I', tbl);
    IF policy_roles <> '' THEN
      EXECUTE format(
        'CREATE POLICY forkops_tenant_isolation ON forkops_internal.%I FOR ALL TO %s '
        'USING (team_id = (SELECT NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid)) '
        'WITH CHECK (team_id = (SELECT NULLIF(pg_catalog.current_setting(''forkops.team_id'', true), '''')::uuid))',
        tbl,
        policy_roles
      );
    END IF;
  END LOOP;
END $$;
