"""Enterprise Security Audit v1.6.1 Regression Suite (Core Findings 1–5).

Verifies:
  1. OAuth 2.1 DCR proxy fail-closed allowlist, explicit HTML consent step with
     CSRF cookie + single-use Postgres token, bounded registered-client cap, and
     proxy-aware `/oauth/*` rate limiting.
  2. Server-side `confirmation_token` enforcement on `apply_package_edit(publish=True)`,
     Postgres-backed multi-replica `WriteConfirmationStore` with TTL cleanup, and
     strict layout-key allowlisting on `update_package_layout`.
  3. Non-superuser Docker Compose defaults (`forkops_migrator`, `forkops_worker`,
     `forkops_mcp_server`), removal of hardcoded `forkops` passwords, and live
     end-to-end execution of Core MCP endpoints + worker + CLI export under
     `NOBYPASSRLS` database roles with `FORCE ROW LEVEL SECURITY` active.
  4. `forkops export` RLS transaction scoping and `_sql_literal` hardening against
     NUL bytes, backslashes (`standard_conforming_strings=off`), and non-finite floats.
  5. Proxy-aware client IP extraction (`FORKOPS_TRUSTED_PROXY_HOPS` / CIDRs) and
     principal/tenant-keyed rate limiting preventing shared-ALB / corporate-NAT lockout.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import anyio
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from mcp.server.mcpserver.exceptions import ToolError
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.auth.oauth_proxy import (
    OAuthProxyApp,
    OAuthProxyConfig,
    _validate_redirect_uri,
)
from forkops_core.auth.oidc import OidcAuthScopeProvider, OidcConfig
from forkops_core.auth.rate_limit import (
    extract_client_ip,
    parse_trusted_proxy_cidrs,
    parse_trusted_proxy_hops,
)
from forkops_core.cli.export_cmd import _sql_literal, _write_sql_table, run_export
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.store import Store
from forkops_core.mcp.confirm import ConfirmationError, WriteConfirmationStore
from forkops_core.mcp.server import create_server
from forkops_core.mcp.transport import AuthenticationError, create_http_app
from forkops_core.protocols.auth import ActorContext

REPO_ROOT = Path(__file__).resolve().parents[2]
ISSUER = "https://idp.audit.example/oauth2/default"
UPSTREAM_CLIENT_ID = "audit-upstream-client"
UPSTREAM_CLIENT_SECRET = "audit-upstream-secret-0123456789"
RESOURCE_URL = "https://mcp.audit.example/mcp"
BASE_URL = "https://mcp.audit.example"


def _call_tool(server, name: str, arguments: dict[str, Any] | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return anyio.run(_run)


def _pkce_s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def _make_jwk() -> dict[str, Any]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = "audit-k1"
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    return jwk


def _with_role_credentials(base_url: str, role: str, password: str) -> str:
    parsed = urlsplit(base_url)
    host = parsed.hostname or "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return urlunsplit((parsed.scheme, f"{role}:{password}@{host}{port}", parsed.path, parsed.query, parsed.fragment))


def _cleanup_team(pool: ConnectionPool, team_id: UUID) -> None:
    with pool.transaction(read_only=False) as conn:
        conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
        conn.execute("DELETE FROM forkops_internal.write_confirmations WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM forkops_internal.oauth_proxy_clients WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM public.workspace_package_active WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM public.goal_active WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))


# =============================================================================
# 1. OAuth 2.1 DCR Proxy Lockdown: Fail-Closed Allowlist, Consent, Cap & Limits
# =============================================================================


def test_oauth_proxy_fail_closed_dcr_consent_cap_and_rate_limit(pg_database_url: str):
    # Unit check: unallowlisted https:// redirect URI fails closed when allowlist is empty
    with pytest.raises(ValueError, match="FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS"):
        _validate_redirect_uri("https://evil.attacker.example/callback")
    with pytest.raises(ValueError, match="FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS"):
        _validate_redirect_uri("https://claude.ai/api/mcp/auth_callback", allowed_redirect_domains=frozenset())

    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    jwk = _make_jwk()
    discovery_doc = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/v1/authorize",
        "token_endpoint": f"{ISSUER}/v1/token",
        "jwks_uri": f"{ISSUER}/v1/keys",
    }

    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'OAuth Audit Co')", (team_id,))

        oidc_cfg = OidcConfig(
            issuer=ISSUER,
            audiences=(UPSTREAM_CLIENT_ID,),
            allowed_domains=frozenset({"audit.example"}),
            default_role="member",
        )
        oidc_provider = OidcAuthScopeProvider(
            oidc_cfg,
            team_id=team_id,
            pool=pool,
            discovery_document=discovery_doc,
            jwks_document={"keys": [jwk]},
        )

        # (a) Unset FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS -> POST /oauth/register fails closed!
        locked_cfg = OAuthProxyConfig.from_env(
            resource_url=RESOURCE_URL,
            env={"FORKOPS_OIDC_CLIENT_ID": UPSTREAM_CLIENT_ID},
        )
        assert locked_cfg.allowed_redirect_domains == frozenset()
        locked_app = create_http_app(
            demo=False,
            auth_provider=oidc_provider,
            oauth_proxy=OAuthProxyApp(oidc_provider=oidc_provider, config=locked_cfg),
            resource=RESOURCE_URL,
            public_host="mcp.audit.example",
        )
        with TestClient(locked_app, base_url=BASE_URL) as c_locked:
            for uri in ("https://evil.example/cb", "https://claude.ai/api/mcp/auth_callback", "http://127.0.0.1:8080/cb"):
                r = c_locked.post("/oauth/register", json={"client_name": "Evil", "redirect_uris": [uri]})
                assert r.status_code == 400
                assert r.json()["error"] == "invalid_redirect_uri"
                assert "FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS" in r.json()["error_description"]

        # (b) Explicit allowlist + bounded registered-client cap (2) + explicit consent + rate limit
        proxy_cfg = OAuthProxyConfig(
            upstream_client_id=UPSTREAM_CLIENT_ID,
            upstream_client_secret=UPSTREAM_CLIENT_SECRET,
            resource_url=RESOURCE_URL,
            allowed_redirect_domains=frozenset({"claude.ai"}),
            max_registered_clients=2,
            register_rate_limit_max=5,
            oauth_rate_limit_max=10,
            trusted_proxy_hops=1,
        )
        proxy_app = OAuthProxyApp(oidc_provider=oidc_provider, config=proxy_cfg)
        app = create_http_app(
            demo=False,
            auth_provider=oidc_provider,
            oauth_proxy=proxy_app,
            resource=RESOURCE_URL,
            public_host="mcp.audit.example",
            trusted_proxy_hops=1,
        )

        with TestClient(app, base_url=BASE_URL) as client:
            # Unallowlisted domain still rejected
            r_bad_dom = client.post(
                "/oauth/register",
                json={"client_name": "BadDom", "redirect_uris": ["https://attacker.example/cb"]},
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            assert r_bad_dom.status_code == 400
            assert r_bad_dom.json()["error"] == "invalid_redirect_uri"

            # Register client #1 with HTML/XSS-like name to verify escaping on consent screen
            xss_name = '<script>alert("xss")</script> Claude'
            r1 = client.post(
                "/oauth/register",
                json={"client_name": xss_name, "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            assert r1.status_code == 201
            cid1 = r1.json()["client_id"]

            # Register client #2 (hits cap of 2)
            r2 = client.post(
                "/oauth/register",
                json={"client_name": "Claude #2", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            assert r2.status_code == 201

            # Client #3 exceeds bounded cap -> 429 too_many_clients!
            r3 = client.post(
                "/oauth/register",
                json={"client_name": "Claude #3", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            assert r3.status_code == 429
            assert r3.json()["error"] == "too_many_clients"

            # Rate limiting on /oauth/register: 5 requests already made from 198.51.100.10;
            # 6th fails with 429 even if attacker spoofs leftmost X-Forwarded-For!
            r_spoofed_1 = client.post(
                "/oauth/register",
                json={"client_name": "Spam", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
                headers={"X-Forwarded-For": "203.0.113.1, 198.51.100.10"},
            )
            assert r_spoofed_1.status_code == 429
            r_spoofed_2 = client.post(
                "/oauth/register",
                json={"client_name": "Spam2", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
                headers={"X-Forwarded-For": "203.0.113.2, 198.51.100.10"},
            )
            assert r_spoofed_2.status_code == 429
            assert r_spoofed_2.json()["error"] == "too_many_requests"
            assert int(r_spoofed_2.headers["retry-after"]) >= 1

            # Explicit consent step in GET /oauth/authorize (NO silent 302 redirect!)
            verifier = secrets.token_urlsafe(48)
            auth_params = {
                "response_type": "code",
                "client_id": cid1,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_challenge": _pkce_s256(verifier),
                "code_challenge_method": "S256",
                "state": "st-consent-1",
                "resource": RESOURCE_URL,
                "scope": "mcp:tools",
            }
            client.cookies.clear()
            get_resp = client.get(
                "/oauth/authorize",
                params=auth_params,
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            assert get_resp.status_code == 200
            assert "<script>" not in get_resp.text
            assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in get_resp.text
            assert "https://claude.ai/api/mcp/auth_callback" in get_resp.text
            assert get_resp.headers["x-frame-options"] == "DENY"
            assert "form-action 'self'" in get_resp.headers["content-security-policy"]
            m_tok = re.search(r'name="consent_token"\s+value="([^"]+)"', get_resp.text)
            assert m_tok is not None
            consent_token = m_tok.group(1)

            # Submitting consent with forged browser cookie fails closed (400)
            saved_cookie = client.cookies.get("__Host-forkops_oauth_consent")
            assert saved_cookie
            client.cookies.clear()
            client.cookies.set("__Host-forkops_oauth_consent", "forged-cookie")
            bad_post = client.post(
                "/oauth/authorize",
                data={"consent_token": consent_token, "decision": "approve"},
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            assert bad_post.status_code == 400

            # Restoring real cookie + decision=deny redirects access_denied to registered redirect_uri
            client.cookies.clear()
            client.cookies.set("__Host-forkops_oauth_consent", saved_cookie)
            deny_post = client.post(
                "/oauth/authorize",
                data={"consent_token": consent_token, "decision": "deny"},
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            assert deny_post.status_code == 302
            assert "error=access_denied" in deny_post.headers["location"]
            assert "state=st-consent-1" in deny_post.headers["location"]

            # Replaying consumed consent_token fails closed (400)
            client.cookies.clear()
            client.cookies.set("__Host-forkops_oauth_consent", saved_cookie)
            replay_post = client.post(
                "/oauth/authorize",
                data={"consent_token": consent_token, "decision": "approve"},
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            assert replay_post.status_code == 400

            # Fresh GET -> POST decision=approve redirects to upstream IdP cleanly
            client.cookies.clear()
            get_resp2 = client.get(
                "/oauth/authorize",
                params=auth_params,
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            tok2 = re.search(r'name="consent_token"\s+value="([^"]+)"', get_resp2.text).group(1)
            approve_post = client.post(
                "/oauth/authorize",
                data={"consent_token": tok2, "decision": "approve"},
                headers={"X-Forwarded-For": "198.51.100.20"},
                follow_redirects=False,
            )
            assert approve_post.status_code == 302
            assert approve_post.headers["location"].startswith(f"{ISSUER}/v1/authorize?")
            assert "__Host-forkops_oauth_state=" in approve_post.headers["set-cookie"]
    finally:
        _cleanup_team(pool, team_id)
        pool.close()


# =============================================================================
# 2. apply_package_edit Confirmation Gate + Multi-Replica Postgres Store
# =============================================================================


def test_apply_package_edit_confirmation_and_multi_replica_pg_store(pg_database_url: str):
    team_id = uuid4()
    pool_replica_a = ConnectionPool(pg_database_url)
    pool_replica_b = ConnectionPool(pg_database_url)
    now_box = {"now": datetime.now(UTC)}

    try:
        with pool_replica_a.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Replica Co')", (team_id,))

        store_a = WriteConfirmationStore(
            pool=pool_replica_a,
            ttl_seconds=60.0,
            now_fn=lambda: now_box["now"],
        )
        store_b = WriteConfirmationStore(
            pool=pool_replica_b,
            ttl_seconds=60.0,
            now_fn=lambda: now_box["now"],
        )
        owner_a = LocalSingleTenantAuthProvider(
            team_id=team_id, actor_role="owner", actor_email="owner@replica.test", pool=pool_replica_a
        )
        owner_b = LocalSingleTenantAuthProvider(
            team_id=team_id, actor_role="owner", actor_email="owner@replica.test", pool=pool_replica_b
        )
        other_owner = LocalSingleTenantAuthProvider(
            team_id=team_id, actor_role="owner", actor_email="other@replica.test", pool=pool_replica_b
        )

        server_a = create_server(auth_provider=owner_a, confirm_store=store_a)
        server_b = create_server(auth_provider=owner_b, confirm_store=store_b)
        server_other = create_server(auth_provider=other_owner, confirm_store=store_b)

        # Create a workspace fork first
        fork_res = _call_tool(
            server_a,
            "fork_package",
            {"source_package": "sales_analytics", "new_name": "audit_pulse"},
        ).structured_content
        assert fork_res["version"] == "v1"

        ops = [{"op": "set_config", "config": {"min_deal_amount": 7500}}]

        # 1. apply_package_edit(publish=True) with invalid/empty token FAILS closed!
        for bad_tok in ("", "fok_conf_forged_token_value_12345", "not-even-prefixed"):
            with pytest.raises(ToolError, match="Confirmation|confirmation_token"):
                _call_tool(
                    server_a,
                    "apply_package_edit",
                    {"package": "audit_pulse", "ops": ops, "publish": True, "confirmation_token": bad_tok},
                )

        # 2. apply_package_edit(publish=True) WITHOUT token does NOT publish -> returns confirmation prompt
        prompt = _call_tool(
            server_a,
            "apply_package_edit",
            {"package": "audit_pulse", "ops": ops, "publish": True},
        ).structured_content
        assert prompt["status"] == "confirmation_required"
        assert prompt["requires_confirmation"] is True
        assert prompt["action"] == "apply_package_edit.publish"
        tok = prompt["confirmation_token"]
        assert tok.startswith("fok_conf_")

        # Active version is still v1 (nothing published yet)
        desc_before = _call_tool(server_a, "describe_package", {"package": "audit_pulse"}).structured_content
        assert desc_before["version"] == "v1"

        # Verify ONLY SHA-256 hash stored in PostgreSQL (never plaintext token!)
        with pool_replica_a.transaction(read_only=True, team_id=team_id) as conn:
            hashes = [
                r["token_hash"]
                for r in conn.execute(
                    "SELECT token_hash FROM forkops_internal.write_confirmations WHERE team_id = %s",
                    (team_id,),
                ).fetchall()
            ]
            assert tok not in hashes
            assert hashlib.sha256(tok.encode("utf-8")).hexdigest() in hashes

        # 3. Wrong actor on Replica B rejected
        with pytest.raises(ToolError, match="actor"):
            _call_tool(
                server_other,
                "apply_package_edit",
                {"package": "audit_pulse", "ops": ops, "publish": True, "confirmation_token": tok},
            )

        # 4. Tampered ops on Replica B rejected
        with pytest.raises(ToolError, match="payload mismatch"):
            _call_tool(
                server_b,
                "apply_package_edit",
                {
                    "package": "audit_pulse",
                    "ops": [{"op": "set_config", "config": {"min_deal_amount": 999999}}],
                    "publish": True,
                    "confirmation_token": tok,
                },
            )

        # 5. Valid token issued on Replica A succeeds on SEPARATE Replica B!
        published = _call_tool(
            server_b,
            "apply_package_edit",
            {"package": "audit_pulse", "ops": ops, "publish": True, "confirmation_token": tok},
        ).structured_content
        assert published["saved_to"] == "published"
        assert published["version"] == "v2"

        # 6. Replay on Replica A immediately rejected (single-use across replicas!)
        with pytest.raises(ToolError, match="unknown, expired, or already used"):
            _call_tool(
                server_a,
                "apply_package_edit",
                {"package": "audit_pulse", "ops": ops, "publish": True, "confirmation_token": tok},
            )

        # 7. Default apply_package_edit (publish omitted -> False) saves draft without publishing
        draft_res = _call_tool(
            server_a,
            "apply_package_edit",
            {"package": "audit_pulse", "ops": [{"op": "set_config", "config": {"min_deal_amount": 8000}}]},
        ).structured_content
        assert draft_res["saved_to"] == "draft"
        assert draft_res["has_draft"] is True

        # 8. update_package_layout rejects non-layout keys (e.g. js injection attempt)
        with pytest.raises(ToolError, match="only supports layout keys"):
            _call_tool(
                server_a,
                "update_package_layout",
                {"package": "audit_pulse", "changes": [{"block_id": "pacing", "js": "alert(1)"}]},
            )

        # 9. TTL expiry + cleanup_expired removes stale rows from Postgres
        actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@replica.test", scopes=("mcp:tools",))
        exp_prompt = store_a.issue(actor, action="test.ttl", target="t", payload={"k": 1}, summary="ttl test")
        now_box["now"] = now_box["now"] + timedelta(seconds=65)
        with pytest.raises(ConfirmationError, match="unknown, expired, or already used"):
            store_b.consume(actor, token=exp_prompt["confirmation_token"], action="test.ttl", target="t", payload={"k": 1})
        with pool_replica_b.transaction(read_only=True, team_id=team_id) as conn:
            rem = conn.execute(
                "SELECT COUNT(*)::int AS cnt FROM forkops_internal.write_confirmations WHERE team_id = %s AND consumed_at IS NULL",
                (team_id,),
            ).fetchone()["cnt"]
            assert rem == 0
    finally:
        _cleanup_team(pool_replica_a, team_id)
        pool_replica_a.close()
        pool_replica_b.close()


# =============================================================================
# 3. Docker Compose Non-Superuser Defaults & Live NOBYPASSRLS Verification
# =============================================================================


def test_docker_compose_drops_superuser_and_hardcoded_passwords():
    compose = (REPO_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    env_example = (REPO_ROOT / "docker" / ".env.example").read_text(encoding="utf-8")
    init_roles = (REPO_ROOT / "docker" / "init-roles.sql").read_text(encoding="utf-8")
    init_pw = (REPO_ROOT / "docker" / "init-role-passwords.sh").read_text(encoding="utf-8")

    # Zero hardcoded `forkops` password fallbacks in Compose or .env.example
    assert ":-forkops}" not in compose.replace("${POSTGRES_DB:-forkops}", "")
    assert "POSTGRES_PASSWORD=forkops" not in env_example
    assert "forkops:forkops" not in env_example
    assert "${POSTGRES_PASSWORD:?" in compose
    assert "${FORKOPS_MIGRATOR_PASSWORD:?" in compose
    assert "${FORKOPS_WORKER_PASSWORD:?" in compose
    assert "${FORKOPS_MCP_PASSWORD:?" in compose

    # Least-privilege NOBYPASSRLS roles wired per service
    assert "postgresql://forkops_migrator:${FORKOPS_MIGRATOR_PASSWORD" in compose
    assert "postgresql://forkops_worker:${FORKOPS_WORKER_PASSWORD" in compose
    assert "postgresql://forkops_mcp_server:${FORKOPS_MCP_PASSWORD" in compose
    assert "FORKOPS_WORKER_AUTO_MIGRATE: ${FORKOPS_WORKER_AUTO_MIGRATE:-false}" in compose
    assert "./init-roles.sql:/docker-entrypoint-initdb.d/01-init-roles.sql:ro" in compose
    assert "./init-role-passwords.sh:/docker-entrypoint-initdb.d/02-init-role-passwords.sh:ro" in compose
    assert "ALTER SCHEMA public OWNER TO forkops_migrator;" in init_roles
    assert "NOBYPASSRLS" in init_pw


def test_core_endpoints_and_cli_export_under_nobypassrls_roles(pg_database_url: str, tmp_path: Path):
    """Proves worker, MCP tools, Postgres confirmation store, and CLI export all work cleanly under NOBYPASSRLS + FORCE RLS."""
    team_a = uuid4()
    team_b = uuid4()
    pw_worker = "WkrAuditPass_9xK2mN8pQ4!"
    pw_mcp = "McpAuditPass_7zR5vT3wY6!"

    # Grant LOGIN + passwords to the NOBYPASSRLS runtime roles on the disposable test DB.
    with psycopg.connect(pg_database_url, autocommit=True, row_factory=dict_row) as admin_conn:
        apply_core_schema(admin_conn)
        db_name = admin_conn.execute("SELECT current_database() AS db").fetchone()["db"]
        admin_conn.execute(
            f"ALTER ROLE forkops_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '{pw_worker}'"
        )
        admin_conn.execute(
            f"ALTER ROLE forkops_mcp_server LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '{pw_mcp}'"
        )
        admin_conn.execute(f'GRANT CONNECT ON DATABASE "{db_name}" TO forkops_worker, forkops_mcp_server')

        # Verify ENABLE + FORCE ROW LEVEL SECURITY on new internal tables too!
        rls_rows = admin_conn.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'forkops_internal'
              AND c.relname IN ('write_confirmations', 'oauth_proxy_consent_requests')
            """
        ).fetchall()
        assert len(rls_rows) == 2
        for r in rls_rows:
            assert r["relrowsecurity"] is True
            assert r["relforcerowsecurity"] is True

        # Verify both runtime roles are strictly NOSUPERUSER NOBYPASSRLS
        role_attrs = admin_conn.execute(
            """
            SELECT rolname, rolsuper, rolbypassrls
            FROM pg_roles
            WHERE rolname IN ('forkops_worker', 'forkops_mcp_server')
            """
        ).fetchall()
        assert len(role_attrs) == 2
        for ra in role_attrs:
            assert ra["rolsuper"] is False
            assert ra["rolbypassrls"] is False

    worker_url = _with_role_credentials(pg_database_url, "forkops_worker", pw_worker)
    mcp_url = _with_role_credentials(pg_database_url, "forkops_mcp_server", pw_mcp)

    admin_pool = ConnectionPool(pg_database_url)
    mcp_pool_1 = ConnectionPool(mcp_url)
    mcp_pool_2 = ConnectionPool(mcp_url)

    try:
        # 1. Worker (NOBYPASSRLS) seeds Team A and Team B cleanly with Store pinning forkops.team_id
        for tid, ws_name, deal_name in (
            (team_a, "Tenant Alpha RLS", r"Alpha \ Deal 'One'"),
            (team_b, "Tenant Beta RLS", "Beta Secret Deal"),
        ):
            with psycopg.connect(worker_url, autocommit=False, row_factory=dict_row) as wconn:
                st = Store(wconn, tid)
                st.ensure_workspace(name=ws_name, timezone="America/Chicago")
                wconn.execute(
                    """
                    INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, dealstage, pipeline_id)
                    VALUES (%s, %s, %s, 75000, 'Closed won', 'default')
                    """,
                    (tid, f"hs-{tid.hex[:6]}", deal_name),
                )
                wconn.execute(
                    """
                    INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label)
                    VALUES (%s, now(), current_date, 'rls-test')
                    """,
                    (tid,),
                )
                wconn.commit()

        # Verify worker scoped to Team A is blocked by FORCE RLS from inserting Team B rows
        with psycopg.connect(worker_url, autocommit=False, row_factory=dict_row) as wconn:
            Store(wconn, team_a)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                wconn.execute(
                    "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, 'cross', 'Hijack', 1)",
                    (team_b,),
                )
            wconn.rollback()

        # 2. MCP server running strictly as forkops_mcp_server (NOBYPASSRLS) executes reads, SQL, and confirmed writes!
        auth_1 = LocalSingleTenantAuthProvider(
            team_id=team_a, actor_role="owner", actor_email="owner@alpha.test", pool=mcp_pool_1
        )
        auth_2 = LocalSingleTenantAuthProvider(
            team_id=team_a, actor_role="owner", actor_email="owner@alpha.test", pool=mcp_pool_2
        )
        srv_1 = create_server(auth_provider=auth_1)
        srv_2 = create_server(auth_provider=auth_2)

        # Read ABI query_workspace via forkops_package_reader sees ONLY Team A's deal
        q_res = _call_tool(srv_1, "query_workspace", {"sql": "SELECT dealname FROM v_deals"}).structured_content
        assert [r["dealname"] for r in q_res["rows"]] == [r"Alpha \ Deal 'One'"]

        # set_goals & get_goals under NOBYPASSRLS
        g_set = _call_tool(
            srv_1,
            "set_goals",
            {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 500000}]},
        ).structured_content
        assert g_set["version"] == 1
        g_get = _call_tool(srv_1, "get_goals", {"period": "FY27 Q4"}).structured_content
        assert g_get["count"] == 1

        # fork_package + apply_package_edit(publish=True) with Postgres confirmation across 2 NOBYPASSRLS instances!
        _call_tool(srv_1, "fork_package", {"source_package": "sales_analytics", "new_name": "alpha_pulse"})
        ops = [{"op": "set_config", "config": {"min_deal_amount": 2500}}]
        p_req = _call_tool(
            srv_1,
            "apply_package_edit",
            {"package": "alpha_pulse", "ops": ops, "publish": True},
        ).structured_content
        assert p_req["requires_confirmation"] is True
        p_done = _call_tool(
            srv_2,
            "apply_package_edit",
            {
                "package": "alpha_pulse",
                "ops": ops,
                "publish": True,
                "confirmation_token": p_req["confirmation_token"],
            },
        ).structured_content
        assert p_done["saved_to"] == "published"
        assert p_done["version"] == "v2"

        # 3. `forkops export` running strictly as forkops_mcp_server (NOBYPASSRLS) exports Team A cleanly & NEVER Team B!
        export_dir = tmp_path / "rls_export"
        out_buf = io.StringIO()
        rc = run_export(out_dir=export_dir, fmt="sql", database_url=mcp_url, team_id=team_a, stream=out_buf)
        assert rc == 0
        manifest = json.loads((export_dir / "manifest.json").read_text(encoding="utf-8"))
        assert "alpha_pulse@v2" in manifest["packages"]
        assert manifest["tables"]["snapshots"] == 1
        assert manifest["tables"]["goal_active"] == 1
        snap_sql = (export_dir / "data" / "snapshots.sql").read_text(encoding="utf-8")
        assert str(team_a) in snap_sql
        assert str(team_b) not in snap_sql
        assert "SET standard_conforming_strings = on;" in snap_sql
    finally:
        mcp_pool_1.close()
        mcp_pool_2.close()
        _cleanup_team(admin_pool, team_a)
        _cleanup_team(admin_pool, team_b)
        admin_pool.close()
        # Restore NOLOGIN on the shared ephemeral cluster roles so earlier tests asserting rolcanlogin=False stay green!
        with psycopg.connect(pg_database_url, autocommit=True) as admin_conn:
            admin_conn.execute("ALTER ROLE forkops_worker NOLOGIN")
            admin_conn.execute("ALTER ROLE forkops_mcp_server NOLOGIN")


# =============================================================================
# 4. CLI Export `_sql_literal` Hardening (NUL, Backslashes, Non-Finite Floats)
# =============================================================================


def test_export_sql_literal_hardening_and_live_pg_replay(pg_conn, tmp_path: Path):
    # NUL bytes rejected everywhere (plain strings, dict keys/values, lists)
    for bad in ("abc\x00def", {"key": "val\x00ue"}, {"k\x00": "v"}, ["ok", "bad\x00"]):
        with pytest.raises(ValueError, match="NUL byte"):
            _sql_literal(bad)

    # Non-finite floats & Decimals rejected fail-closed (including nested in JSON)
    for bad_num in (
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        {"val": float("nan")},
        [float("inf")],
    ):
        with pytest.raises(ValueError):
            _sql_literal(bad_num)

    # Backslash-quote breakout payloads serialize safely with E'...' and replay losslessly
    # under BOTH standard_conforming_strings=on AND standard_conforming_strings=off!
    nasty_str = r"Acme\' ; DROP TABLE public.deals; --" + "\nline2\r\nC:\\Users\\admin\\"
    nasty_json = {"path": r"C:\Users\'evil", "sql": r"'; SELECT 1; --", "multiline": "a\nb"}

    lit_str = _sql_literal(nasty_str)
    lit_json = _sql_literal(nasty_json)
    assert lit_str.startswith("E'")
    assert lit_json.startswith("E'") and lit_json.endswith("'::jsonb")

    for scs in ("on", "off"):
        with pg_conn.transaction(force_rollback=True):
            pg_conn.execute(f"SET LOCAL standard_conforming_strings = {scs}")
            got_str = pg_conn.execute(f"SELECT {lit_str} AS v").fetchone()["v"]
            got_json = pg_conn.execute(f"SELECT {lit_json} AS v").fetchone()["v"]
            assert got_str == nasty_str
            assert got_json == nasty_json

    sql_file = tmp_path / "hardened.sql"
    _write_sql_table(sql_file, "snapshots", [{"label": nasty_str}])
    text = sql_file.read_text(encoding="utf-8")
    assert "SET standard_conforming_strings = on;" in text


# =============================================================================
# 5. Proxy-Aware IP Extraction & Principal/Tenant-Keyed Rate Limiting
# =============================================================================


def test_proxy_aware_and_principal_keyed_rate_limiting():
    # (a) Trusted proxy hop extraction ignores spoofable leftmost X-Forwarded-For
    scope_behind_alb = {
        "client": ("10.0.1.50", 54321),
        "headers": [(b"x-forwarded-for", b"1.2.3.4, 198.51.100.7")],
    }
    # Default hops=0 -> ignores XFF completely, returns direct peer IP
    assert extract_client_ip(scope_behind_alb, trusted_proxy_hops=0) == "10.0.1.50"
    # hops=1 (single ALB) -> extracts rightmost ALB-appended client IP, NOT spoofed 1.2.3.4!
    assert extract_client_ip(scope_behind_alb, trusted_proxy_hops=1) == "198.51.100.7"
    # hops=2 (CDN + ALB) -> extracts 2nd from right
    scope_cdn_alb = {
        "client": ("10.0.1.50", 54321),
        "headers": [(b"x-forwarded-for", b"9.9.9.9, 198.51.100.7, 54.182.0.1")],
    }
    assert extract_client_ip(scope_cdn_alb, trusted_proxy_hops=2) == "198.51.100.7"

    # CIDR verification: untrusted peer IP cannot spoof XFF even if hops=1
    trusted_nets = parse_trusted_proxy_cidrs("10.0.0.0/8")
    scope_untrusted_peer = {
        "client": ("203.0.113.99", 54321),
        "headers": [(b"x-forwarded-for", b"198.51.100.7")],
    }
    assert extract_client_ip(scope_untrusted_peer, trusted_proxy_hops=1, trusted_proxy_networks=trusted_nets) == "203.0.113.99"
    assert extract_client_ip(scope_behind_alb, trusted_proxy_hops=1, trusted_proxy_networks=trusted_nets) == "198.51.100.7"
    assert parse_trusted_proxy_hops(env={"FORKOPS_TRUSTED_PROXY_HOPS": "2"}) == 2
    with pytest.raises(ValueError):
        parse_trusted_proxy_hops(env={"FORKOPS_TRUSTED_PROXY_HOPS": "-1"})

    # (b) Shared-ALB / Corporate-NAT non-lockout + principal/tenant-keyed request rate limiting
    team_1 = uuid4()
    team_2 = uuid4()
    uid_alice = uuid4()
    uid_bob = uuid4()

    class _MultiPrincipalAuthProvider:
        provider_id = "test_multi_principal"

        def resolve_actor(self, *, headers=None, transport="http"):
            auth = (headers or {}).get("authorization", "")
            if auth == "Bearer tok-alice-valid":
                return ActorContext(
                    team_id=team_1,
                    actor_role="member",
                    actor_email="alice@corp.test",
                    actor_user_id=uid_alice,
                    scopes=("packages:run",),
                )
            if auth == "Bearer tok-bob-valid":
                return ActorContext(
                    team_id=team_1,
                    actor_role="member",
                    actor_email="bob@corp.test",
                    actor_user_id=uid_bob,
                    scopes=("packages:run",),
                )
            if auth == "Bearer tok-tenant2-alice":
                return ActorContext(
                    team_id=team_2,
                    actor_role="member",
                    actor_email="alice@corp.test",
                    actor_user_id=uid_alice,
                    scopes=("packages:run",),
                )
            raise AuthenticationError("Invalid token")

        def check_capability(self, actor, level):
            return True, None

        def check_package_access(self, reader, actor, package_name, *, require_owner=False):
            raise NotImplementedError

        def open_reader(self, actor):
            raise NotImplementedError

        def open_writer(self, actor):
            raise NotImplementedError

    app = create_http_app(
        demo=False,
        auth_provider=_MultiPrincipalAuthProvider(),
        resource="http://localhost:8080/mcp",
        auth_rate_limit_max_failures=2,
        auth_rate_limit_window_seconds=60.0,
        request_rate_limit_max=2,
        request_rate_limit_window_seconds=60.0,
        trusted_proxy_hops=1,
    )
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "rl-nat", "version": "1"},
        },
    }
    nat_ip = "198.51.100.42"

    def _post(token: str, *, xff: str = nat_ip):
        return client.post(
            "/mcp",
            json=init_req,
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {token}",
                "X-Forwarded-For": xff,
            },
        )

    with TestClient(app, base_url="http://localhost:8080") as client:
        # 1. Broken client retries same expired token behind corporate NAT -> throttled on 3rd attempt
        assert _post("tok-expired-loop").status_code == 401
        assert _post("tok-expired-loop").status_code == 401
        assert _post("tok-expired-loop").status_code == 429

        # 2. Legitimate user Alice from the EXACT SAME corporate NAT IP is NOT locked out!
        assert _post("tok-alice-valid").status_code == 200
        assert _post("tok-alice-valid").status_code == 200
        # Alice hits her own principal/tenant request cap (max=2) -> 429
        assert _post("tok-alice-valid").status_code == 429

        # 3. Bob (different principal) AND Alice on Tenant 2 (different tenant) on the SAME NAT IP are unaffected!
        assert _post("tok-bob-valid").status_code == 200
        assert _post("tok-tenant2-alice").status_code == 200

        # 4. Attacker spraying distinct random bad tokens from same NAT IP gets IP-level 429,
        #    while active authenticated Bob (cached valid cred) STILL succeeds!
        assert _post("tok-spray-bad-1").status_code == 401
        assert _post("tok-spray-bad-2").status_code == 429  # 1st distinct was tok-expired-loop, 2nd was tok-spray-bad-1 -> cap 2 hit!
        assert _post("tok-bob-valid").status_code == 200
