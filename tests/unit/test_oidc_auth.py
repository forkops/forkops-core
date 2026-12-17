"""Offline unit tests for native Enterprise OIDC `OidcAuthScopeProvider` & JWKS validation."""

from __future__ import annotations

import base64
import json
import time
from typing import Any
from uuid import UUID

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from forkops_core.auth import (
    OidcAuthenticationError,
    OidcAuthScopeProvider,
    OidcConfig,
    resolve_auth_mode,
)
from forkops_core.auth.oidc import OidcDiscoveryJwksCache, derive_oidc_user_id
from forkops_core.mcp import __main__ as mcp_cli

ISSUER = "https://idp.read-example.com/oauth2/default"
AUDIENCE = "forkops-mcp-client"


def _make_rsa_keypair(kid: str) -> tuple[Any, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    return priv, jwk


def _make_ec_keypair(kid: str) -> tuple[Any, dict[str, Any]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return priv, jwk


def _sign_jwt(
    priv_key: Any,
    claims: dict[str, Any],
    *,
    kid: str,
    alg: str = "RS256",
) -> str:
    return jwt.encode(claims, priv_key, algorithm=alg, headers={"kid": kid})


def _base_claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-123",
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + 600,
        "email": "maya@read.ai",
        "email_verified": True,
        "groups": ["sales-team"],
    }
    claims.update(overrides)
    return claims


def test_oidc_discovery_jwks_validation_and_key_rotation_offline():
    rsa_priv_1, rsa_jwk_1 = _make_rsa_keypair("rsa-key-1")
    rsa_priv_2, rsa_jwk_2 = _make_rsa_keypair("rsa-key-2")
    ec_priv, ec_jwk = _make_ec_keypair("ec-key-1")

    jwks_state = {"keys": [rsa_jwk_1, ec_jwk], "jwks_fetches": 0, "disc_fetches": 0}
    fake_now = {"t": 100.0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(f"{ISSUER}/.well-known/openid-configuration"):
            jwks_state["disc_fetches"] += 1
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "jwks_uri": f"{ISSUER}/v1/keys",
                    "authorization_endpoint": f"{ISSUER}/v1/authorize",
                    "token_endpoint": f"{ISSUER}/v1/token",
                },
            )
        if request.url == httpx.URL(f"{ISSUER}/v1/keys"):
            jwks_state["jwks_fetches"] += 1
            return httpx.Response(200, json={"keys": list(jwks_state["keys"])})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = OidcConfig(
        issuer=ISSUER,
        audiences=(AUDIENCE,),
        allowed_domains=frozenset({"read.ai"}),
        owner_groups=frozenset({"revops-admins"}),
        admin_emails=frozenset({"ceo@read.ai"}),
        default_role="member",
    )
    cache = OidcDiscoveryJwksCache(
        issuer=ISSUER,
        http_client=http_client,
        clock=lambda: fake_now["t"],
    )
    provider = OidcAuthScopeProvider(cfg, jwks_cache=cache)

    # 1. RS256 rep token resolves to member with deterministic UUIDv5
    tok_rs256 = _sign_jwt(rsa_priv_1, _base_claims(), kid="rsa-key-1", alg="RS256")
    actor = provider.resolve_actor(headers={"Authorization": f"Bearer {tok_rs256}"}, transport="http")
    assert actor.actor_role == "member"
    assert actor.actor_email == "maya@read.ai"
    assert actor.actor_user_id == derive_oidc_user_id(issuer=ISSUER, subject="user-123")
    assert actor.scopes == ("packages:run",)
    assert jwks_state["disc_fetches"] == 1
    assert jwks_state["jwks_fetches"] == 1

    # 2. ES256 owner via group uses cached JWKS (zero extra HTTP fetches)
    tok_es256 = _sign_jwt(
        ec_priv,
        _base_claims(sub="owner-1", email="revops@read.ai", groups=["revops-admins"]),
        kid="ec-key-1",
        alg="ES256",
    )
    owner_actor = provider.resolve_actor(headers={"authorization": f"Bearer {tok_es256}"}, transport="http")
    assert owner_actor.actor_role == "owner"
    assert owner_actor.actor_email == "revops@read.ai"
    assert "mcp:tools" in owner_actor.scopes
    assert "packages:publish" in owner_actor.scopes
    assert jwks_state["jwks_fetches"] == 1

    # 3. Admin email override grants owner even without owner group
    tok_admin = _sign_jwt(
        rsa_priv_1,
        _base_claims(sub="ceo-1", email="CEO@READ.AI", groups=[]),
        kid="rsa-key-1",
    )
    ceo_actor = provider.resolve_actor(headers={"Authorization": f"Bearer {tok_admin}"}, transport="http")
    assert ceo_actor.actor_role == "owner"
    assert ceo_actor.actor_email == "ceo@read.ai"

    # 4. Key rotation: IdP publishes rsa-key-2; unknown kid triggers one rate-limited JWKS refresh
    jwks_state["keys"].append(rsa_jwk_2)
    fake_now["t"] += 20.0
    tok_rotated = _sign_jwt(rsa_priv_2, _base_claims(sub="user-rot"), kid="rsa-key-2")
    rotated_actor = provider.resolve_actor(headers={"Authorization": f"Bearer {tok_rotated}"}, transport="http")
    assert rotated_actor.actor_email == "maya@read.ai"
    assert jwks_state["jwks_fetches"] == 2


def test_oidc_rejects_bad_signatures_algs_claims_unverified_email_and_domains():
    rsa_priv, rsa_jwk = _make_rsa_keypair("k1")
    wrong_priv, _ = _make_rsa_keypair("k1")

    cfg = OidcConfig(
        issuer=ISSUER,
        audiences=(AUDIENCE,),
        allowed_domains=frozenset({"read.ai"}),
        owner_groups=frozenset({"revops-admins"}),
        default_role="viewer",
        clock_skew_seconds=0,
    )
    provider = OidcAuthScopeProvider(cfg, jwks_document={"keys": [rsa_jwk]})

    now = int(time.time())

    # alg=none forgery rejected
    hdr_none = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body_none = base64.urlsafe_b64encode(json.dumps(_base_claims()).encode()).rstrip(b"=").decode()
    with pytest.raises(OidcAuthenticationError, match="algorithm"):
        provider.validate_jwt(f"{hdr_none}.{body_none}.")

    # HS256 symmetric algorithm confusion attack rejected
    tok_hs256 = jwt.encode(
        _base_claims(),
        "shared-secret-at-least-32-bytes-long-for-hs256",
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    with pytest.raises(OidcAuthenticationError, match="algorithm"):
        provider.validate_jwt(tok_hs256)

    # Wrong signing key rejected
    with pytest.raises(OidcAuthenticationError):
        provider.validate_jwt(_sign_jwt(wrong_priv, _base_claims(), kid="k1"))

    # Wrong issuer rejected
    with pytest.raises(OidcAuthenticationError):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(iss="https://evil.example.com"), kid="k1"))

    # Wrong audience rejected
    with pytest.raises(OidcAuthenticationError):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(aud="other-app"), kid="k1"))

    # Expired token rejected
    with pytest.raises(OidcAuthenticationError):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(exp=now - 5), kid="k1"))

    # Future nbf token rejected
    with pytest.raises(OidcAuthenticationError):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(nbf=now + 300), kid="k1"))

    # Missing / false / string email_verified rejected fail-closed
    for bad_verified in (None, False, "true", 1):
        claims = _base_claims()
        if bad_verified is None:
            claims.pop("email_verified", None)
        else:
            claims["email_verified"] = bad_verified
        with pytest.raises(OidcAuthenticationError, match="email_verified"):
            provider.validate_jwt(_sign_jwt(rsa_priv, claims, kid="k1"))

    # Disallowed domain rejected fail-closed
    with pytest.raises(OidcAuthenticationError, match="domain"):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(email="attacker@gmail.com"), kid="k1"))

    # Nonce mismatch rejected
    with pytest.raises(OidcAuthenticationError, match="nonce"):
        provider.validate_jwt(_sign_jwt(rsa_priv, _base_claims(nonce="n1"), kid="k1"), expected_nonce="n2")

    # stdio transport and missing Bearer header fail closed
    with pytest.raises(OidcAuthenticationError):
        provider.resolve_actor(headers={"Authorization": "Bearer abc"}, transport="stdio")
    with pytest.raises(OidcAuthenticationError):
        provider.resolve_actor(headers={}, transport="http")


def test_oidc_config_validation_member_groups_and_cli_wiring():
    assert resolve_auth_mode({}) == "local"
    assert resolve_auth_mode({"FORKOPS_AUTH_MODE": "oidc"}) == "oidc"
    with pytest.raises(ValueError, match="Unsupported FORKOPS_AUTH_MODE"):
        resolve_auth_mode({"FORKOPS_AUTH_MODE": "supabase"})

    # Default role can never be elevated to owner
    with pytest.raises(ValueError, match="FORKOPS_OIDC_DEFAULT_ROLE"):
        OidcConfig.from_env(
            {
                "FORKOPS_OIDC_ISSUER": ISSUER,
                "FORKOPS_OIDC_AUDIENCE": AUDIENCE,
                "FORKOPS_OIDC_DEFAULT_ROLE": "owner",
            }
        )

    # HTTP issuer rejected by default
    with pytest.raises(ValueError, match="https://"):
        OidcConfig.from_env(
            {
                "FORKOPS_OIDC_ISSUER": "http://idp.insecure.example.com",
                "FORKOPS_OIDC_AUDIENCE": AUDIENCE,
            }
        )

    # Viewer default + member_groups promotion + owner_groups promotion
    cfg = OidcConfig.from_env(
        {
            "FORKOPS_OIDC_ISSUER": ISSUER,
            "FORKOPS_OIDC_AUDIENCE": AUDIENCE,
            "FORKOPS_OIDC_DEFAULT_ROLE": "viewer",
            "FORKOPS_OIDC_MEMBER_GROUPS": "sales-reps",
            "FORKOPS_OIDC_OWNER_GROUPS": "revops-admins",
            "FORKOPS_OIDC_ADMIN_EMAILS": "vp@read.ai",
        }
    )
    provider = OidcAuthScopeProvider(cfg, team_id=UUID("00000000-0000-0000-0000-000000000099"))
    assert provider.resolve_role(email="guest@read.ai", groups=[]) == "viewer"
    assert provider.resolve_role(email="rep@read.ai", groups=["sales-reps"]) == "member"
    assert provider.resolve_role(email="ops@read.ai", groups=["revops-admins"]) == "owner"
    assert provider.resolve_role(email="vp@read.ai", groups=[]) == "owner"

    # CLI wiring: OAuth proxy requires oidc mode
    with pytest.raises(ValueError, match="FORKOPS_AUTH_MODE=oidc"):
        mcp_cli.build_http_app(
            demo=False,
            host="0.0.0.0",
            port=8080,
            bearer_token="a" * 40,
            env={"FORKOPS_AUTH_MODE": "local", "FORKOPS_MCP_OAUTH_PROXY": "true"},
        )

    # CLI wiring: direct OIDC mode mounts OidcAuthScopeProvider with upstream issuer
    app_oidc = mcp_cli.build_http_app(
        demo=False,
        host="0.0.0.0",
        port=8080,
        public_host="mcp.internal.read.ai",
        resource_url="https://mcp.internal.read.ai/mcp",
        env={
            "FORKOPS_AUTH_MODE": "oidc",
            "FORKOPS_OIDC_ISSUER": ISSUER,
            "FORKOPS_OIDC_AUDIENCE": AUDIENCE,
        },
    )
    assert app_oidc._auth_provider.provider_id == "oidc"
    assert app_oidc._issuer == ISSUER
    assert app_oidc._oauth_proxy is None

    # CLI wiring: OIDC + OAuth 2.1 DCR proxy mounts proxy with self-issuer
    app_proxy = mcp_cli.build_http_app(
        demo=False,
        host="0.0.0.0",
        port=8080,
        public_host="mcp.internal.read.ai",
        resource_url="https://mcp.internal.read.ai/mcp",
        env={
            "FORKOPS_AUTH_MODE": "oidc",
            "FORKOPS_MCP_OAUTH_PROXY": "true",
            "FORKOPS_OIDC_ISSUER": ISSUER,
            "FORKOPS_OIDC_CLIENT_ID": "okta-web-client-id",
            "FORKOPS_OIDC_CLIENT_SECRET": "okta-web-client-secret",
            "DATABASE_URL": "postgresql://forkops@127.0.0.1:5432/forkops",
        },
    )
    assert app_proxy._auth_provider.provider_id == "oidc"
    assert app_proxy._oauth_proxy is not None
    assert app_proxy._issuer == "https://mcp.internal.read.ai"
