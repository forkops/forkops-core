"""PostgreSQL 16+ integration tests for OIDC SSO, OAuth 2.1 DCR Proxy, and ABI v1.0 isolation."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.testclient import TestClient

from forkops_core.auth.oauth_proxy import OAuthProxyApp, OAuthProxyConfig
from forkops_core.auth.oidc import OidcAuthScopeProvider, OidcConfig
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.sql_query import execute_query
from forkops_core.goals.service import record_goal_version
from forkops_core.mcp.transport import create_http_app
from forkops_core.packages.access import PackageAccessStore
from forkops_core.protocols.goals import GoalRow

ISSUER = "https://idp.read.ai/oauth2/default"
UPSTREAM_CLIENT_ID = "okta-forkops-web-client"
UPSTREAM_CLIENT_SECRET = "okta-forkops-web-secret-super-strong"
RESOURCE_URL = "https://mcp.internal.read.ai/mcp"
BASE_URL = "https://mcp.internal.read.ai"


def _make_rsa_keypair(kid: str = "idp-key-1") -> tuple[Any, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    return priv, jwk


def _pkce_s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def _sign_token(
    priv_key: Any,
    *,
    sub: str,
    email: str,
    groups: list[str] | None = None,
    nonce: str | None = None,
    aud: str = UPSTREAM_CLIENT_ID,
    kid: str = "idp-key-1",
    email_verified: bool = True,
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": aud,
        "sub": sub,
        "iat": now - 5,
        "nbf": now - 5,
        "exp": now + 600,
        "email": email,
        "email_verified": email_verified,
        "groups": groups or [],
    }
    if nonce is not None:
        claims["nonce"] = nonce
    return jwt.encode(claims, priv_key, algorithm="RS256", headers={"kid": kid})


def _mcp_tool_call(
    client: TestClient,
    token: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> httpx.Response:
    return client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        },
        headers={
            "Host": "mcp.internal.read.ai",
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
    )


def _cleanup_workspace(pool: ConnectionPool, team_id: UUID) -> None:
    with pool.transaction(read_only=False) as conn:
        conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
        conn.execute("DELETE FROM forkops_internal.oauth_proxy_clients WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM public.goal_active WHERE team_id = %s", (team_id,))
        conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))


def _seed_isolation_workspace(pool: ConnectionPool, team_id: UUID) -> None:
    with pool.transaction(read_only=False) as conn:
        conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Read.ai Self-Host')", (team_id,))
        conn.execute("INSERT INTO public.workspace_semantic_profile (team_id) VALUES (%s)", (team_id,))
        conn.execute(
            """
            INSERT INTO public.reps (team_id, email, name)
            VALUES
              (%s, 'cro@read.ai', 'CRO'),
              (%s, 'vp_west@read.ai', 'VP West'),
              (%s, 'vp_east@read.ai', 'VP East'),
              (%s, 'maya@read.ai', 'Maya Chen'),
              (%s, 'sam@read.ai', 'Sam Patel'),
              (%s, 'dan@read.ai', 'Dan Kim')
            """,
            (team_id,) * 6,
        )
        conn.execute(
            """
            INSERT INTO public.deals
              (team_id, hubspot_id, dealname, amount, dealstage, pipeline_id, owner_email, segment)
            VALUES
              (%s, 'd_maya', 'Maya Acme', 120000, 'Open', 'default', 'maya@read.ai', 'midmarket'),
              (%s, 'd_sam', 'Sam Global', 250000, 'Open', 'default', 'sam@read.ai', 'enterprise'),
              (%s, 'd_dan', 'Dan SMB', 40000, 'Open', 'default', 'dan@read.ai', 'smb')
            """,
            (team_id, team_id, team_id),
        )
        record_goal_version(
            conn,
            team_id,
            (
                GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("1000000")),
                GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="maya@read.ai", amount=Decimal("300000")),
                GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="sam@read.ai", amount=Decimal("350000")),
                GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="dan@read.ai", amount=Decimal("350000")),
            ),
            actor_email="revops@read.ai",
        )

        # 3-level forecast hierarchy: CRO -> (VP West -> Maya, VP East -> Sam)
        prog_id, cyc_id = uuid4(), uuid4()
        n_cro, n_west, n_east, n_maya, n_sam = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        conn.execute(
            "INSERT INTO public.forecast_programs (team_id, program_id, slug, title) VALUES (%s, %s, 'default', 'Sales Forecast')",
            (team_id, prog_id),
        )
        conn.execute(
            """
            INSERT INTO public.forecast_hierarchy_nodes
              (team_id, program_id, node_id, parent_node_id, node_key, layer_depth, layer_label, node_type, display_name, owner_email)
            VALUES
              (%s, %s, %s, NULL, 'company', 0, 'CRO', 'rollup', 'Company', 'cro@read.ai'),
              (%s, %s, %s, %s, 'west_mgr', 1, 'VP', 'rollup', 'West', 'vp_west@read.ai'),
              (%s, %s, %s, %s, 'east_mgr', 1, 'VP', 'rollup', 'East', 'vp_east@read.ai'),
              (%s, %s, %s, %s, 'maya', 2, 'Rep', 'rep', 'Maya Chen', 'maya@read.ai'),
              (%s, %s, %s, %s, 'sam', 2, 'Rep', 'rep', 'Sam Patel', 'sam@read.ai')
            """,
            (
                team_id, prog_id, n_cro,
                team_id, prog_id, n_west, n_cro,
                team_id, prog_id, n_east, n_cro,
                team_id, prog_id, n_maya, n_west,
                team_id, prog_id, n_sam, n_east,
            ),
        )
        conn.execute(
            """
            INSERT INTO public.forecast_cycles
              (team_id, program_id, cycle_id, fiscal_period, cycle_key, cycle_label, final_due_at)
            VALUES (%s, %s, %s, 'FY27 Q4', 'w1', 'Week 1', now())
            """,
            (team_id, prog_id, cyc_id),
        )
        for nid, commit_amt, rationale in (
            (n_cro, 950000, "CRO board call"),
            (n_west, 420000, "West rollup"),
            (n_east, 530000, "East rollup"),
            (n_maya, 280000, "Maya rep call"),
            (n_sam, 340000, "Sam rep call"),
        ):
            conn.execute(
                """
                INSERT INTO public.forecast_submissions
                  (team_id, program_id, cycle_id, node_id, due_at, commit_amount, most_likely_amount, rationale)
                VALUES (%s, %s, %s, %s, now(), %s, %s, %s)
                """,
                (team_id, prog_id, cyc_id, nid, commit_amt, commit_amt + 20000, rationale),
            )

        access = PackageAccessStore(conn, team_id)
        access.grant_member(
            package_name="maya_scoped_pulse",
            email="maya@read.ai",
            role="viewer",
            row_scope={"owner_email": "maya@read.ai"},
            granted_by="revops@read.ai",
        )
        access.grant_member(
            package_name="maya_scoped_pulse",
            email="sam@read.ai",
            role="viewer",
            row_scope={"owner_email": "sam@read.ai"},
            granted_by="revops@read.ai",
        )
        access.revoke_member(package_name="maya_scoped_pulse", email="sam@read.ai")


def test_oauth_21_dcr_pkce_refresh_replay_revocation_and_hashed_storage(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    priv_key, jwk = _make_rsa_keypair()

    # Track mock upstream OIDC token exchange
    idp_state: dict[str, Any] = {
        "next_email": "maya@read.ai",
        "next_sub": "oidc-maya",
        "next_groups": ["sales-team"],
        "override_nonce": None,
        "last_upstream_verifier": None,
        "last_upstream_challenge": None,
        "last_upstream_nonce": None,
    }

    def upstream_idp(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(f"{ISSUER}/v1/token"):
            form = dict(parse_qs(request.content.decode("utf-8")))
            verifier = form["code_verifier"][0]
            assert form["client_id"][0] == UPSTREAM_CLIENT_ID
            assert form["client_secret"][0] == UPSTREAM_CLIENT_SECRET
            assert _pkce_s256(verifier) == idp_state["last_upstream_challenge"]
            nonce_to_sign = (
                idp_state["override_nonce"]
                if idp_state["override_nonce"] is not None
                else idp_state["last_upstream_nonce"]
            )
            id_token = _sign_token(
                priv_key,
                sub=idp_state["next_sub"],
                email=idp_state["next_email"],
                groups=idp_state["next_groups"],
                nonce=nonce_to_sign,
            )
            return httpx.Response(200, json={"access_token": "idp-at", "id_token": id_token, "token_type": "Bearer"})
        return httpx.Response(404)

    discovery_doc = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/v1/authorize",
        "token_endpoint": f"{ISSUER}/v1/token",
        "jwks_uri": f"{ISSUER}/v1/keys",
    }

    try:
        _seed_isolation_workspace(pool, team_id)

        oidc_cfg = OidcConfig(
            issuer=ISSUER,
            audiences=(UPSTREAM_CLIENT_ID,),
            allowed_domains=frozenset({"read.ai"}),
            owner_groups=frozenset({"revops-admins"}),
            default_role="member",
        )
        oidc_provider = OidcAuthScopeProvider(
            oidc_cfg,
            team_id=team_id,
            pool=pool,
            discovery_document=discovery_doc,
            jwks_document={"keys": [jwk]},
        )
        proxy_cfg = OAuthProxyConfig(
            upstream_client_id=UPSTREAM_CLIENT_ID,
            upstream_client_secret=UPSTREAM_CLIENT_SECRET,
            upstream_scopes="openid email profile groups",
            resource_url=RESOURCE_URL,
            allowed_redirect_domains=frozenset({"claude.ai", "chatgpt.com"}),
        )
        proxy_app = OAuthProxyApp(
            oidc_provider=oidc_provider,
            config=proxy_cfg,
            http_client=httpx.Client(transport=httpx.MockTransport(upstream_idp)),
        )
        app = create_http_app(
            demo=False,
            auth_provider=oidc_provider,
            oauth_proxy=proxy_app,
            resource=RESOURCE_URL,
            public_host="mcp.internal.read.ai",
        )

        with TestClient(app, base_url=BASE_URL) as client:
            # 1. Discovery endpoints advertise built-in OAuth 2.1 DCR AS + PRM
            prm = client.get("/.well-known/oauth-protected-resource/mcp")
            assert prm.status_code == 200
            assert prm.json()["resource"] == RESOURCE_URL
            assert prm.json()["authorization_servers"] == [BASE_URL]

            as_meta = client.get("/.well-known/oauth-authorization-server")
            assert as_meta.status_code == 200
            meta_json = as_meta.json()
            assert meta_json["issuer"] == BASE_URL
            assert meta_json["registration_endpoint"] == f"{BASE_URL}/oauth/register"
            assert meta_json["authorization_endpoint"] == f"{BASE_URL}/oauth/authorize"
            assert meta_json["token_endpoint"] == f"{BASE_URL}/oauth/token"
            assert meta_json["revocation_endpoint"] == f"{BASE_URL}/oauth/revoke"
            assert meta_json["code_challenge_methods_supported"] == ["S256"]

            # 2. DCR rejects dangerous / disallowed redirect URIs
            for bad_uri in (
                "http://claude.ai/callback",
                "javascript:alert(1)",
                "https://claude.ai/cb#frag",
                "https://evil.attacker.example/cb",
            ):
                bad_reg = client.post("/oauth/register", json={"client_name": "Bad", "redirect_uris": [bad_uri]})
                assert bad_reg.status_code == 400
                assert bad_reg.json()["error"] == "invalid_redirect_uri"

            # 3. DCR registers Claude.ai public PKCE client cleanly (+ loopback CLI URI allowed)
            reg_resp = client.post(
                "/oauth/register",
                json={
                    "client_name": "Claude Web",
                    "redirect_uris": [
                        "https://claude.ai/api/mcp/auth_callback",
                        "http://127.0.0.1:49152/callback",
                    ],
                    "token_endpoint_auth_method": "none",
                },
            )
            assert reg_resp.status_code == 201
            assert reg_resp.headers["cache-control"] == "no-store"
            reg = reg_resp.json()
            client_id = reg["client_id"]
            assert client_id.startswith("fko_")
            assert "client_secret" not in reg

            # Also verify confidential client secret is stored ONLY hashed in Postgres
            conf_reg = client.post(
                "/oauth/register",
                json={
                    "client_name": "Confidential Client",
                    "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
                    "token_endpoint_auth_method": "client_secret_basic",
                },
            )
            assert conf_reg.status_code == 201
            conf_secret = conf_reg.json()["client_secret"]
            with pool.transaction(read_only=True) as conn:
                stored_hash = conn.execute(
                    "SELECT client_secret_hash FROM forkops_internal.oauth_proxy_clients WHERE client_id = %s",
                    (conf_reg.json()["client_id"],),
                ).fetchone()["client_secret_hash"]
                assert stored_hash == hashlib.sha256(conf_secret.encode()).hexdigest()
                assert stored_hash != conf_secret

            redirect_uri = "https://claude.ai/api/mcp/auth_callback"

            # 4. /oauth/authorize rejects unregistered redirect_uri (400 JSON, NEVER redirects!)
            r_unreg = client.get(
                "/oauth/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": "https://claude.ai/unregistered",
                    "code_challenge": _pkce_s256(secrets.token_urlsafe(48)),
                    "code_challenge_method": "S256",
                },
                follow_redirects=False,
            )
            assert r_unreg.status_code == 400

            # /oauth/authorize rejects plain PKCE (redirects error to registered redirect_uri)
            r_plain = client.get(
                "/oauth/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "code_challenge": "a" * 44,
                    "code_challenge_method": "plain",
                    "state": "cli-state-1",
                },
                follow_redirects=False,
            )
            assert r_plain.status_code == 302
            assert "error=invalid_request" in r_plain.headers["location"]

            def _run_authorize_and_callback(
                *,
                verifier: str,
                wrong_cookie: bool = False,
            ) -> httpx.Response:
                client.cookies.clear()
                consent_resp = client.get(
                    "/oauth/authorize",
                    params={
                        "response_type": "code",
                        "client_id": client_id,
                        "redirect_uri": redirect_uri,
                        "code_challenge": _pkce_s256(verifier),
                        "code_challenge_method": "S256",
                        "state": "mcp-client-state-99",
                        "resource": RESOURCE_URL,
                        "scope": "mcp:tools",
                    },
                    follow_redirects=False,
                )
                assert consent_resp.status_code == 200
                assert "text/html" in consent_resp.headers["content-type"]
                assert consent_resp.headers["x-frame-options"] == "DENY"
                assert "frame-ancestors 'none'" in consent_resp.headers["content-security-policy"]
                assert "Claude Web" in consent_resp.text
                consent_cookie = consent_resp.headers["set-cookie"]
                assert "__Host-forkops_oauth_consent=" in consent_cookie
                assert "HttpOnly" in consent_cookie
                assert "Secure" in consent_cookie
                assert "samesite=lax" in consent_cookie.lower()
                m_tok = re.search(r'name="consent_token"\s+value="([^"]+)"', consent_resp.text)
                assert m_tok is not None
                consent_token = m_tok.group(1)

                auth_resp = client.post(
                    "/oauth/authorize",
                    data={"consent_token": consent_token, "decision": "approve"},
                    follow_redirects=False,
                )
                assert auth_resp.status_code == 302
                set_cookie = auth_resp.headers["set-cookie"]
                assert "__Host-forkops_oauth_state=" in set_cookie
                assert "HttpOnly" in set_cookie
                assert "Secure" in set_cookie
                assert "samesite=lax" in set_cookie.lower()

                idp_loc = urlsplit(auth_resp.headers["location"])
                idp_qs = parse_qs(idp_loc.query)
                idp_state["last_upstream_challenge"] = idp_qs["code_challenge"][0]
                idp_state["last_upstream_nonce"] = idp_qs["nonce"][0]
                upstream_state = idp_qs["state"][0]

                if wrong_cookie:
                    client.cookies.clear()
                    client.cookies.set("__Host-forkops_oauth_state", "forged-csrf-cookie")

                return client.get(
                    "/oauth/callback",
                    params={"state": upstream_state, "code": "upstream-idp-code"},
                    follow_redirects=False,
                )

            # 5. Login CSRF defense: wrong browser cookie fails with 400
            csrf_resp = _run_authorize_and_callback(verifier=secrets.token_urlsafe(48), wrong_cookie=True)
            assert csrf_resp.status_code == 400

            # 6. Upstream nonce mismatch fails with access_denied redirect
            idp_state["override_nonce"] = "tampered-nonce"
            nonce_resp = _run_authorize_and_callback(verifier=secrets.token_urlsafe(48))
            assert nonce_resp.status_code == 302
            assert "error=access_denied" in nonce_resp.headers["location"]
            idp_state["override_nonce"] = None

            # 7. Disallowed external email domain fails with access_denied redirect
            idp_state["next_email"] = "outsider@gmail.com"
            dom_resp = _run_authorize_and_callback(verifier=secrets.token_urlsafe(48))
            assert dom_resp.status_code == 302
            assert "error=access_denied" in dom_resp.headers["location"]
            idp_state["next_email"] = "maya@read.ai"

            # 8. Wrong PKCE code_verifier at /oauth/token fails AND burns single-use auth code
            bad_verifier_orig = secrets.token_urlsafe(48)
            cb_bad = _run_authorize_and_callback(verifier=bad_verifier_orig)
            assert cb_bad.status_code == 302
            burned_code = parse_qs(urlsplit(cb_bad.headers["location"]).query)["code"][0]
            tok_bad = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": burned_code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": secrets.token_urlsafe(48),  # wrong verifier!
                },
            )
            assert tok_bad.status_code == 400
            assert tok_bad.json()["error"] == "invalid_grant"
            # Retrying burned code with the REAL verifier still fails (single-use!)
            tok_burn_retry = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": burned_code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": bad_verifier_orig,
                },
            )
            assert tok_burn_retry.status_code == 400

            # 9. Happy path: authorize -> callback -> /oauth/token -> 5-min access + 30-day refresh
            verifier = secrets.token_urlsafe(48)
            cb_ok = _run_authorize_and_callback(verifier=verifier)
            assert cb_ok.status_code == 302
            cb_qs = parse_qs(urlsplit(cb_ok.headers["location"]).query)
            assert cb_qs["state"][0] == "mcp-client-state-99"
            mcp_code = cb_qs["code"][0]

            tok_resp = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": mcp_code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                    "resource": RESOURCE_URL,
                },
            )
            assert tok_resp.status_code == 200
            assert tok_resp.headers["cache-control"] == "no-store"
            tok1 = tok_resp.json()
            assert tok1["access_token"].startswith("fka_")
            assert tok1["refresh_token"].startswith("fkr_")
            assert tok1["expires_in"] == 300

            # Verify zero plaintext tokens stored in Postgres!
            with pool.transaction(read_only=True) as conn:
                hashes = [
                    r["token_hash"]
                    for r in conn.execute(
                        "SELECT token_hash FROM forkops_internal.oauth_proxy_tokens WHERE team_id = %s",
                        (team_id,),
                    ).fetchall()
                ]
                assert tok1["access_token"] not in hashes
                assert tok1["refresh_token"] not in hashes
                assert hashlib.sha256(tok1["access_token"].encode()).hexdigest() in hashes
                assert hashlib.sha256(tok1["refresh_token"].encode()).hexdigest() in hashes

            # 10. Opaque access token calls /mcp get_goals as Maya (Member Quota Visibility!)
            r_goals = _mcp_tool_call(client, tok1["access_token"], "get_goals")
            assert r_goals.status_code == 200
            goals = r_goals.json()["result"]["structuredContent"]["goals"]
            assert {(g["dimension_type"], g["dimension_value"]) for g in goals} == {
                ("team", "team"),
                ("rep", "maya@read.ai"),
            }

            # 11. Rotate refresh token -> fresh access_2 + refresh_2
            rot_resp = client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": tok1["refresh_token"],
                },
            )
            assert rot_resp.status_code == 200
            tok2 = rot_resp.json()
            assert tok2["access_token"] != tok1["access_token"]
            assert tok2["refresh_token"] != tok1["refresh_token"]
            assert _mcp_tool_call(client, tok2["access_token"], "get_goals").status_code == 200

            # 12. REPLAY ATTACK: replaying rotated refresh_1 revokes ENTIRE token family!
            replay_resp = client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": tok1["refresh_token"],
                },
            )
            assert replay_resp.status_code == 400
            assert replay_resp.json()["error"] == "invalid_grant"

            # Both access_2 AND refresh_2 are now immediately dead!
            assert _mcp_tool_call(client, tok2["access_token"], "get_goals").status_code == 401
            dead_rot = client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": tok2["refresh_token"],
                },
            )
            assert dead_rot.status_code == 400

            # 13. RFC 7009 /oauth/revoke revokes active session cleanly
            v3 = secrets.token_urlsafe(48)
            cb3 = _run_authorize_and_callback(verifier=v3)
            code3 = parse_qs(urlsplit(cb3.headers["location"]).query)["code"][0]
            tok3 = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": code3,
                    "redirect_uri": redirect_uri,
                    "code_verifier": v3,
                },
            ).json()
            assert _mcp_tool_call(client, tok3["access_token"], "get_goals").status_code == 200
            rev = client.post(
                "/oauth/revoke",
                data={"token": tok3["refresh_token"], "client_id": client_id},
            )
            assert rev.status_code == 200
            assert _mcp_tool_call(client, tok3["access_token"], "get_goals").status_code == 401
    finally:
        _cleanup_workspace(pool, team_id)
        pool.close()


def test_oidc_provider_enforces_rep_manager_owner_and_package_member_isolation(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    priv_key, jwk = _make_rsa_keypair()

    try:
        _seed_isolation_workspace(pool, team_id)

        oidc_cfg = OidcConfig(
            issuer=ISSUER,
            audiences=(UPSTREAM_CLIENT_ID,),
            allowed_domains=frozenset({"read.ai"}),
            owner_groups=frozenset({"revops-admins"}),
            admin_emails=frozenset({"cro@read.ai"}),
            default_role="member",
        )
        oidc_provider = OidcAuthScopeProvider(
            oidc_cfg,
            team_id=team_id,
            pool=pool,
            jwks_document={"keys": [jwk]},
        )
        app = create_http_app(
            demo=False,
            auth_provider=oidc_provider,
            resource=RESOURCE_URL,
            public_host="mcp.internal.read.ai",
            issuer=ISSUER,
        )

        owner_jwt = _sign_token(priv_key, sub="sub-revops", email="revops@read.ai", groups=["revops-admins"])
        manager_jwt = _sign_token(priv_key, sub="sub-west", email="vp_west@read.ai", groups=["sales-managers"])
        rep_jwt = _sign_token(priv_key, sub="sub-maya", email="maya@read.ai", groups=["sales-reps"])
        sam_jwt = _sign_token(priv_key, sub="sub-sam", email="sam@read.ai", groups=["sales-reps"])
        outsider_jwt = _sign_token(priv_key, sub="sub-out", email="outsider@gmail.com", groups=["revops-admins"])

        # 1. HTTP Streamable MCP end-to-end: Member Quota Visibility & capabilities
        with TestClient(app, base_url=BASE_URL) as client:
            # Disallowed domain -> 401
            assert _mcp_tool_call(client, outsider_jwt, "get_goals").status_code == 401

            # Owner sees ALL 4 goals (team + maya + sam + dan) and can call query_workspace
            r_owner_goals = _mcp_tool_call(client, owner_jwt, "get_goals")
            assert r_owner_goals.status_code == 200
            owner_goals = r_owner_goals.json()["result"]["structuredContent"]["goals"]
            assert {(g["dimension_type"], g["dimension_value"]) for g in owner_goals} == {
                ("team", "team"),
                ("rep", "maya@read.ai"),
                ("rep", "sam@read.ai"),
                ("rep", "dan@read.ai"),
            }
            r_owner_sql = _mcp_tool_call(
                client,
                owner_jwt,
                "query_workspace",
                {"sql": "SELECT node_key FROM v_forecast_hierarchy ORDER BY node_key"},
            )
            assert r_owner_sql.status_code == 200
            assert not r_owner_sql.json()["result"]["isError"]
            assert [r["node_key"] for r in r_owner_sql.json()["result"]["structuredContent"]["rows"]] == [
                "company",
                "east_mgr",
                "maya",
                "sam",
                "west_mgr",
            ]

            # Rep (Maya) sees ONLY team + own quota, NEVER Sam or Dan, and is blocked from query_workspace
            r_rep_goals = _mcp_tool_call(client, rep_jwt, "get_goals")
            assert r_rep_goals.status_code == 200
            rep_goals = r_rep_goals.json()["result"]["structuredContent"]["goals"]
            assert {(g["dimension_type"], g["dimension_value"]) for g in rep_goals} == {
                ("team", "team"),
                ("rep", "maya@read.ai"),
            }
            r_rep_sql = _mcp_tool_call(client, rep_jwt, "query_workspace", {"sql": "SELECT * FROM v_deals"})
            assert r_rep_sql.status_code == 200
            assert r_rep_sql.json()["result"]["isError"] is True

            # Manager (VP West) sees ONLY team aggregate in v_goals (no personal rep quota, zero peer quotas)
            r_mgr_goals = _mcp_tool_call(client, manager_jwt, "get_goals")
            assert r_mgr_goals.status_code == 200
            mgr_goals = r_mgr_goals.json()["result"]["structuredContent"]["goals"]
            assert [(g["dimension_type"], g["dimension_value"]) for g in mgr_goals] == [("team", "team")]

        # 2. Live PostgreSQL ABI v1.0 Forecast Hierarchy subtree & package_members isolation
        owner_actor = oidc_provider.resolve_actor(headers={"Authorization": f"Bearer {owner_jwt}"}, transport="http")
        mgr_actor = oidc_provider.resolve_actor(headers={"Authorization": f"Bearer {manager_jwt}"}, transport="http")
        maya_actor = oidc_provider.resolve_actor(headers={"Authorization": f"Bearer {rep_jwt}"}, transport="http")
        sam_actor = oidc_provider.resolve_actor(headers={"Authorization": f"Bearer {sam_jwt}"}, transport="http")

        # Owner sees all 5 hierarchy nodes & submissions
        with oidc_provider.open_reader(owner_actor) as rdr:
            nodes = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_hierarchy ORDER BY node_key").rows]
            subs = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_submissions ORDER BY node_key").rows]
            assert nodes == ["company", "east_mgr", "maya", "sam", "west_mgr"]
            assert subs == ["company", "east_mgr", "maya", "sam", "west_mgr"]

        # Manager (VP West) sees ONLY west_mgr + descendant maya (NEVER company CRO, east_mgr, or sam!)
        with oidc_provider.open_reader(mgr_actor) as rdr:
            nodes = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_hierarchy ORDER BY node_key").rows]
            subs = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_submissions ORDER BY node_key").rows]
            assert nodes == ["maya", "west_mgr"]
            assert subs == ["maya", "west_mgr"]

        # Rep (Maya) sees ONLY maya (NEVER west_mgr, company, east_mgr, or sam!)
        with oidc_provider.open_reader(maya_actor) as rdr:
            nodes = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_hierarchy ORDER BY node_key").rows]
            subs = [r["node_key"] for r in execute_query(rdr, "SELECT node_key FROM v_forecast_submissions ORDER BY node_key").rows]
            assert nodes == ["maya"]
            assert subs == ["maya"]

            # package_members: Maya allowed on maya_scoped_pulse with owner_email=maya@read.ai, denied on private fork
            dec_ok = oidc_provider.check_package_access(rdr, maya_actor, "maya_scoped_pulse")
            assert dec_ok.allowed is True
            assert dec_ok.effective_row_scope == {"owner_email": "maya@read.ai"}
            dec_priv = oidc_provider.check_package_access(rdr, maya_actor, "exec_board_pulse")
            assert dec_priv.allowed is False

            # Executing v_deals under Maya's effective package row_scope isolates strictly to Maya's deal!
            scoped_deals = execute_query(
                rdr,
                "SELECT hubspot_id FROM v_deals ORDER BY hubspot_id",
                row_scope=dec_ok.effective_row_scope,
            ).rows
            assert scoped_deals == [{"hubspot_id": "d_maya"}]

        # Revoked peer (Sam) is strictly denied fail-closed on maya_scoped_pulse!
        with oidc_provider.open_reader(sam_actor) as rdr:
            dec_sam = oidc_provider.check_package_access(rdr, sam_actor, "maya_scoped_pulse")
            assert dec_sam.allowed is False
            assert "revoked" in (dec_sam.reason or "").lower()
    finally:
        _cleanup_workspace(pool, team_id)
        pool.close()
