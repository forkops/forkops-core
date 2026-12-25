"""Optional built-in Python OAuth 2.1 DCR Proxy inside `forkops-mcp` (`FORKOPS_MCP_OAUTH_PROXY=true`).

Bridges MCP OAuth 2.1 clients expecting Dynamic Client Registration (Claude.ai Web,
ChatGPT, Claude Code, Codex, Cursor) to any enterprise OIDC IdP (Okta, Google Workspace,
Microsoft Entra ID, Auth0) using pure Python + Starlette + vanilla PostgreSQL 16+
(`sql/0002_core_oauth_proxy.sql`) with zero Next.js, Node.js, or Supabase dependencies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx
from psycopg.types.json import Jsonb
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from forkops_core.auth.oidc import (
    OidcAuthenticationError,
    OidcAuthScopeProvider,
    _parse_csv,
    _validate_https_url,
)
from forkops_core.auth.rate_limit import (
    IPNetwork,
    SlidingWindowRateLimiter,
    extract_client_ip,
    parse_trusted_proxy_cidrs,
    parse_trusted_proxy_hops,
)
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.pool import ConnectionPool
from forkops_core.mcp.discovery import PUBLIC_HEADERS, _base_url
from forkops_core.observability import event
from forkops_core.protocols.auth import ActorContext

_LOGGER = logging.getLogger("forkops_core.auth.oauth_proxy")

ACCESS_TOKEN_TTL_SECONDS = 300  # 5 minutes
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days
AUTH_REQUEST_TTL_SECONDS = 600  # 10 minutes
AUTH_CODE_TTL_SECONDS = 60  # 60 seconds
MAX_OAUTH_BODY_BYTES = 16 * 1024  # 16 KB
MAX_REDIRECT_URIS = 10
DEFAULT_MAX_REGISTERED_CLIENTS = 256
DEFAULT_OAUTH_REGISTER_RATE_LIMIT = 20
DEFAULT_OAUTH_ENDPOINT_RATE_LIMIT = 60
DEFAULT_OAUTH_RATE_LIMIT_WINDOW_SECONDS = 60.0


class ClientRegistrationCapError(RuntimeError):
    """Raised when a workspace reaches its bounded total OAuth DCR client cap."""

SUPPORTED_SCOPES: tuple[str, ...] = ("mcp:tools", "packages:run", "packages:draft", "packages:publish")
SUPPORTED_AUTH_METHODS: frozenset[str] = frozenset({"none", "client_secret_post", "client_secret_basic"})
SUPPORTED_GRANT_TYPES: frozenset[str] = frozenset({"authorization_code", "refresh_token"})
SUPPORTED_RESPONSE_TYPES: frozenset[str] = frozenset({"code"})

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
_PKCE_CHAR_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}
_CONSENT_PAGE_HEADERS = {
    **_NO_STORE_HEADERS,
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}
_CORS_OAUTH_HEADERS = {
    **_NO_STORE_HEADERS,
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
}


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _parse_bool_env(raw: str | None, *, default: bool = False) -> bool:
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"Invalid boolean environment value: {raw!r}")


def _validate_redirect_uri(
    uri: Any,
    *,
    allowed_redirect_domains: frozenset[str] = frozenset(),
) -> str:
    if not isinstance(uri, str):
        raise ValueError("Each redirect_uri must be a string")
    cleaned = uri.strip()
    if not cleaned or len(cleaned) > 512 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Invalid redirect_uri format")
    parsed = urlsplit(cleaned)
    if parsed.fragment:
        raise ValueError("redirect_uri must not contain a fragment")
    if parsed.username or parsed.password:
        raise ValueError("redirect_uri must not contain credentials")

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("redirect_uri must include a hostname")

    if scheme == "http":
        if host not in _LOOPBACK_HOSTS:
            raise ValueError("Non-loopback redirect_uri must use https://")
        return cleaned

    if scheme != "https":
        raise ValueError("redirect_uri scheme must be https:// (or loopback http://)")

    if not allowed_redirect_domains:
        raise ValueError(
            "FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS must be explicitly configured to allow https:// redirect_uris"
        )

    matched = any(host == d or host.endswith(f".{d}") for d in allowed_redirect_domains)
    if not matched:
        raise ValueError(f"redirect_uri host {host!r} is not in FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS")

    return cleaned


def _append_query_params(url: str, params: Mapping[str, str]) -> str:
    parsed = urlsplit(url)
    existing = parse_qsl(parsed.query, keep_blank_values=True)
    merged = existing + [(k, v) for k, v in params.items() if v is not None]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(merged), ""))


def _oauth_error(
    error: str,
    description: str,
    *,
    status_code: int = 400,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    merged_headers = dict(_CORS_OAUTH_HEADERS)
    if headers:
        merged_headers.update(headers)
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers=merged_headers,
    )


@dataclass(frozen=True)
class OAuthProxyConfig:
    """Configuration for the built-in Python OAuth 2.1 DCR proxy."""

    upstream_client_id: str
    upstream_client_secret: str | None = None
    upstream_scopes: str = "openid email profile"
    resource_url: str = "http://127.0.0.1:8080/mcp"
    allowed_redirect_domains: frozenset[str] = field(default_factory=frozenset)
    access_token_ttl_seconds: int = ACCESS_TOKEN_TTL_SECONDS
    refresh_token_ttl_seconds: int = REFRESH_TOKEN_TTL_SECONDS
    auth_request_ttl_seconds: int = AUTH_REQUEST_TTL_SECONDS
    auth_code_ttl_seconds: int = AUTH_CODE_TTL_SECONDS
    max_registered_clients: int = DEFAULT_MAX_REGISTERED_CLIENTS
    register_rate_limit_max: int = DEFAULT_OAUTH_REGISTER_RATE_LIMIT
    oauth_rate_limit_max: int = DEFAULT_OAUTH_ENDPOINT_RATE_LIMIT
    rate_limit_window_seconds: float = DEFAULT_OAUTH_RATE_LIMIT_WINDOW_SECONDS
    trusted_proxy_hops: int = 0
    trusted_proxy_cidrs: tuple[IPNetwork, ...] = ()
    allow_insecure_http: bool = False

    def __post_init__(self) -> None:
        if not self.upstream_client_id or not self.upstream_client_id.strip():
            raise ValueError("FORKOPS_OIDC_CLIENT_ID is required when FORKOPS_MCP_OAUTH_PROXY=true")
        parsed = urlsplit(self.resource_url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("resource_url must be a valid http(s) URL")
        if parsed.scheme == "http" and (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS and not self.allow_insecure_http:
            raise ValueError("OAuth proxy requires an https:// FORKOPS_MCP_RESOURCE_URL outside loopback")
        if int(self.max_registered_clients) < 1 or int(self.max_registered_clients) > 10_000:
            raise ValueError("FORKOPS_OAUTH_MAX_REGISTERED_CLIENTS must be between 1 and 10000")

    @property
    def base_url(self) -> str:
        return _base_url(self.resource_url)

    @property
    def issuer(self) -> str:
        return self.base_url

    @property
    def callback_url(self) -> str:
        return f"{self.base_url}/oauth/callback"

    @property
    def is_https(self) -> bool:
        return urlsplit(self.base_url).scheme == "https"

    @property
    def state_cookie_name(self) -> str:
        return "__Host-forkops_oauth_state" if self.is_https else "forkops_oauth_state"

    @property
    def consent_cookie_name(self) -> str:
        return "__Host-forkops_oauth_consent" if self.is_https else "forkops_oauth_consent"

    @classmethod
    def from_env(
        cls,
        *,
        resource_url: str,
        env: Mapping[str, str] | None = None,
        allow_insecure_http: bool = False,
    ) -> OAuthProxyConfig:
        environ = os.environ if env is None else env
        client_id = (environ.get("FORKOPS_OIDC_CLIENT_ID") or "").strip()
        if not client_id:
            raise ValueError("FORKOPS_OIDC_CLIENT_ID is required when FORKOPS_MCP_OAUTH_PROXY=true")
        client_secret = (environ.get("FORKOPS_OIDC_CLIENT_SECRET") or "").strip() or None
        upstream_scopes = (environ.get("FORKOPS_OIDC_SCOPES") or "openid email profile").strip() or "openid email profile"
        allowed_redirect_domains = frozenset(
            _parse_csv(environ.get("FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS"), lower=True)
        )
        raw_cap = (environ.get("FORKOPS_OAUTH_MAX_REGISTERED_CLIENTS") or "").strip()
        max_clients = int(raw_cap) if raw_cap else DEFAULT_MAX_REGISTERED_CLIENTS
        trusted_hops = parse_trusted_proxy_hops(env=environ)
        trusted_cidrs = parse_trusted_proxy_cidrs(env=environ)
        return cls(
            upstream_client_id=client_id,
            upstream_client_secret=client_secret,
            upstream_scopes=upstream_scopes,
            resource_url=resource_url,
            allowed_redirect_domains=allowed_redirect_domains,
            max_registered_clients=max_clients,
            trusted_proxy_hops=trusted_hops,
            trusted_proxy_cidrs=trusted_cidrs,
            allow_insecure_http=allow_insecure_http,
        )


class OAuthProxyStore:
    """Vanilla PostgreSQL 16+ persistence layer for `forkops_internal.oauth_proxy_*`."""

    def __init__(
        self,
        pool: ConnectionPool,
        *,
        team_id: UUID,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._pool = pool
        self._team_id = team_id
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
                exists = conn.execute(
                    """
                    SELECT to_regclass('forkops_internal.oauth_proxy_tokens') AS tok_tbl,
                           to_regclass('forkops_internal.oauth_proxy_consent_requests') AS consent_tbl
                    """
                ).fetchone()
                if not exists or exists.get("tok_tbl") is None or exists.get("consent_tbl") is None:
                    apply_core_schema(conn)
            self._schema_ready = True

    def register_client(
        self,
        *,
        client_name: str,
        redirect_uris: Sequence[str],
        grant_types: Sequence[str],
        response_types: Sequence[str],
        token_endpoint_auth_method: str,
        scope: str,
        max_clients: int = DEFAULT_MAX_REGISTERED_CLIENTS,
    ) -> dict[str, Any]:
        self.ensure_schema()
        client_id = f"fko_{secrets.token_urlsafe(24)}"
        client_secret: str | None = None
        client_secret_hash: str | None = None
        if token_endpoint_auth_method != "none":
            client_secret = f"fks_{secrets.token_urlsafe(32)}"
            client_secret_hash = _sha256_hex(client_secret)

        now = self._now()
        cap = max(1, int(max_clients))
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            # Serialize DCR count + insert per team to enforce the bounded cap atomically.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 23))",
                (str(self._team_id),),
            )
            cnt_row = conn.execute(
                """
                SELECT COUNT(*)::int AS cnt
                FROM forkops_internal.oauth_proxy_clients
                WHERE team_id = %s AND revoked_at IS NULL
                """,
                (self._team_id,),
            ).fetchone()
            if int((cnt_row or {}).get("cnt", 0)) >= cap:
                raise ClientRegistrationCapError(
                    f"Workspace reached the maximum registered OAuth client cap ({cap})."
                )
            conn.execute(
                """
                INSERT INTO forkops_internal.oauth_proxy_clients (
                  team_id, client_id, client_secret_hash, client_name,
                  redirect_uris, grant_types, response_types,
                  token_endpoint_auth_method, scope, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    self._team_id,
                    client_id,
                    client_secret_hash,
                    client_name,
                    Jsonb(list(redirect_uris)),
                    Jsonb(list(grant_types)),
                    Jsonb(list(response_types)),
                    token_endpoint_auth_method,
                    scope,
                    now,
                ),
            )
        payload: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": int(now.timestamp()),
            "client_name": client_name,
            "redirect_uris": list(redirect_uris),
            "grant_types": list(grant_types),
            "response_types": list(response_types),
            "token_endpoint_auth_method": token_endpoint_auth_method,
            "scope": scope,
        }
        if client_secret is not None:
            payload["client_secret"] = client_secret
            payload["client_secret_expires_at"] = 0
        return payload

    def create_consent_request(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        client_state: str | None,
        code_challenge: str,
        resource: str | None,
        scope: str,
        consent_token: str,
        browser_binding: str,
        ttl_seconds: int,
    ) -> None:
        self.ensure_schema()
        now = self._now()
        expires_at = now + timedelta(seconds=ttl_seconds)
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            conn.execute(
                "DELETE FROM forkops_internal.oauth_proxy_consent_requests WHERE team_id = %s AND expires_at < %s",
                (self._team_id, now - timedelta(hours=1)),
            )
            conn.execute(
                """
                INSERT INTO forkops_internal.oauth_proxy_consent_requests (
                  consent_hash, team_id, client_id, redirect_uri, client_state,
                  code_challenge, code_challenge_method, resource, scope,
                  browser_binding_hash, expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'S256', %s, %s, %s, %s, %s)
                """,
                (
                    _sha256_hex(consent_token),
                    self._team_id,
                    client_id,
                    redirect_uri,
                    client_state,
                    code_challenge,
                    resource,
                    scope,
                    _sha256_hex(browser_binding),
                    expires_at,
                    now,
                ),
            )

    def consume_consent_request(
        self,
        consent_token: str,
        *,
        browser_binding: str,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Atomically verify browser CSRF binding and consume a single-use consent challenge."""
        self.ensure_schema()
        now = self._now()
        consent_hash = _sha256_hex(consent_token)
        presented_binding_hash = _sha256_hex(browser_binding)
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                SELECT client_id, redirect_uri, client_state, code_challenge,
                       resource, scope, browser_binding_hash, expires_at, consumed_at
                FROM forkops_internal.oauth_proxy_consent_requests
                WHERE consent_hash = %s AND team_id = %s
                FOR UPDATE
                """,
                (consent_hash, self._team_id),
            ).fetchone()
            if row is None or row["consumed_at"] is not None or row["expires_at"] <= now:
                return None, "Consent request expired or already consumed"
            if not hmac.compare_digest(presented_binding_hash, str(row["browser_binding_hash"])):
                return None, "Browser session mismatch on OAuth consent confirmation"
            conn.execute(
                """
                UPDATE forkops_internal.oauth_proxy_consent_requests
                SET consumed_at = %s
                WHERE consent_hash = %s AND team_id = %s AND consumed_at IS NULL
                """,
                (now, consent_hash, self._team_id),
            )
            return dict(row), None

    def get_active_client(self, client_id: str) -> dict[str, Any] | None:
        self.ensure_schema()
        with self._pool.transaction(read_only=True, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                SELECT client_id, client_secret_hash, client_name, redirect_uris,
                       grant_types, response_types, token_endpoint_auth_method, scope
                FROM forkops_internal.oauth_proxy_clients
                WHERE team_id = %s AND client_id = %s AND revoked_at IS NULL
                """,
                (self._team_id, client_id),
            ).fetchone()
        return dict(row) if row else None

    def create_auth_request(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        client_state: str | None,
        code_challenge: str,
        resource: str | None,
        scope: str,
        upstream_state: str,
        upstream_code_verifier: str,
        upstream_nonce: str,
        browser_binding: str,
        ttl_seconds: int,
    ) -> None:
        self.ensure_schema()
        now = self._now()
        expires_at = now + timedelta(seconds=ttl_seconds)
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            # Best-effort cleanup of stale pending auth requests & codes.
            conn.execute(
                "DELETE FROM forkops_internal.oauth_proxy_auth_requests WHERE expires_at < %s",
                (now - timedelta(hours=1),),
            )
            conn.execute(
                "DELETE FROM forkops_internal.oauth_proxy_auth_codes WHERE expires_at < %s",
                (now - timedelta(hours=1),),
            )
            conn.execute(
                """
                INSERT INTO forkops_internal.oauth_proxy_auth_requests (
                  state_hash, team_id, client_id, redirect_uri, client_state,
                  code_challenge, code_challenge_method, resource, scope,
                  upstream_code_verifier, upstream_nonce, browser_binding_hash,
                  expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'S256', %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    _sha256_hex(upstream_state),
                    self._team_id,
                    client_id,
                    redirect_uri,
                    client_state,
                    code_challenge,
                    resource,
                    scope,
                    upstream_code_verifier,
                    upstream_nonce,
                    _sha256_hex(browser_binding),
                    expires_at,
                    now,
                ),
            )

    def consume_auth_request(self, upstream_state: str) -> dict[str, Any] | None:
        self.ensure_schema()
        now = self._now()
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                UPDATE forkops_internal.oauth_proxy_auth_requests
                SET consumed_at = %s
                WHERE state_hash = %s
                  AND team_id = %s
                  AND consumed_at IS NULL
                  AND expires_at > %s
                RETURNING client_id, redirect_uri, client_state, code_challenge,
                          resource, scope, upstream_code_verifier, upstream_nonce,
                          browser_binding_hash
                """,
                (now, _sha256_hex(upstream_state), self._team_id, now),
            ).fetchone()
        return dict(row) if row else None

    def create_auth_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        resource: str | None,
        scope: str,
        subject: str,
        actor_email: str,
        actor_role: str,
        actor_groups: Sequence[str],
        row_scope: Mapping[str, str],
        ttl_seconds: int,
    ) -> str:
        self.ensure_schema()
        code = secrets.token_urlsafe(32)
        now = self._now()
        expires_at = now + timedelta(seconds=ttl_seconds)
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            conn.execute(
                """
                INSERT INTO forkops_internal.oauth_proxy_auth_codes (
                  code_hash, team_id, client_id, redirect_uri, code_challenge,
                  resource, scope, subject, actor_email, actor_role,
                  actor_groups, row_scope, expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    _sha256_hex(code),
                    self._team_id,
                    client_id,
                    redirect_uri,
                    code_challenge,
                    resource,
                    scope,
                    subject,
                    actor_email,
                    actor_role,
                    Jsonb(list(actor_groups)),
                    Jsonb(dict(row_scope)),
                    expires_at,
                    now,
                ),
            )
        return code

    def consume_auth_code(self, code: str) -> dict[str, Any] | None:
        self.ensure_schema()
        now = self._now()
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                UPDATE forkops_internal.oauth_proxy_auth_codes
                SET consumed_at = %s
                WHERE code_hash = %s
                  AND team_id = %s
                  AND consumed_at IS NULL
                  AND expires_at > %s
                RETURNING client_id, redirect_uri, code_challenge, resource, scope,
                          subject, actor_email, actor_role, actor_groups, row_scope
                """,
                (now, _sha256_hex(code), self._team_id, now),
            ).fetchone()
        return dict(row) if row else None

    def issue_token_pair(
        self,
        *,
        client_id: str,
        resource: str | None,
        scope: str,
        subject: str,
        actor_email: str,
        actor_role: str,
        actor_groups: Sequence[str],
        row_scope: Mapping[str, str],
        access_ttl_seconds: int,
        refresh_ttl_seconds: int,
        family_id: UUID | None = None,
    ) -> dict[str, Any]:
        self.ensure_schema()
        now = self._now()
        resolved_family = family_id or uuid4()
        access_token = f"fka_{secrets.token_urlsafe(32)}"
        refresh_token = f"fkr_{secrets.token_urlsafe(32)}"
        access_exp = now + timedelta(seconds=access_ttl_seconds)
        refresh_exp = now + timedelta(seconds=refresh_ttl_seconds)

        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            self._insert_token_pair(
                conn,
                family_id=resolved_family,
                client_id=client_id,
                resource=resource,
                scope=scope,
                subject=subject,
                actor_email=actor_email,
                actor_role=actor_role,
                actor_groups=actor_groups,
                row_scope=row_scope,
                access_token=access_token,
                refresh_token=refresh_token,
                access_exp=access_exp,
                refresh_exp=refresh_exp,
                now=now,
            )
            conn.execute(
                "UPDATE forkops_internal.oauth_proxy_clients SET last_used_at = %s WHERE team_id = %s AND client_id = %s",
                (now, self._team_id, client_id),
            )
        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": int(access_ttl_seconds),
            "refresh_token": refresh_token,
            "scope": scope,
        }

    def _insert_token_pair(
        self,
        conn: Any,
        *,
        family_id: UUID,
        client_id: str,
        resource: str | None,
        scope: str,
        subject: str,
        actor_email: str,
        actor_role: str,
        actor_groups: Sequence[str],
        row_scope: Mapping[str, str],
        access_token: str,
        refresh_token: str,
        access_exp: datetime,
        refresh_exp: datetime,
        now: datetime,
    ) -> None:
        for tok, tok_type, exp in (
            (access_token, "access", access_exp),
            (refresh_token, "refresh", refresh_exp),
        ):
            conn.execute(
                """
                INSERT INTO forkops_internal.oauth_proxy_tokens (
                  token_hash, token_type, family_id, team_id, client_id,
                  resource, scope, subject, actor_email, actor_role,
                  actor_groups, row_scope, expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    _sha256_hex(tok),
                    tok_type,
                    family_id,
                    self._team_id,
                    client_id,
                    resource,
                    scope,
                    subject,
                    actor_email,
                    actor_role,
                    Jsonb(list(actor_groups)),
                    Jsonb(dict(row_scope)),
                    exp,
                    now,
                ),
            )

    def rotate_refresh_token(
        self,
        *,
        refresh_token: str,
        client_id: str,
        resource: str | None,
        access_ttl_seconds: int,
        refresh_ttl_seconds: int,
        policy_evaluator: Callable[[dict[str, Any]], ActorContext],
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Atomically rotate a refresh token; revoke the entire family immediately on replay."""
        self.ensure_schema()
        now = self._now()
        token_hash = _sha256_hex(refresh_token)
        replay_detected = False

        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                SELECT token_hash, token_type, family_id, client_id, resource, scope,
                       subject, actor_email, actor_role, actor_groups, row_scope,
                       expires_at, rotated_at, revoked_at
                FROM forkops_internal.oauth_proxy_tokens
                WHERE token_hash = %s AND team_id = %s
                FOR UPDATE
                """,
                (token_hash, self._team_id),
            ).fetchone()
            if row is None or row["token_type"] != "refresh":
                return None, "Invalid refresh token"

            # Replay or use of revoked refresh token -> revoke ENTIRE token family atomically!
            if row["rotated_at"] is not None or row["revoked_at"] is not None:
                conn.execute(
                    """
                    UPDATE forkops_internal.oauth_proxy_tokens
                    SET revoked_at = COALESCE(revoked_at, %s)
                    WHERE team_id = %s AND family_id = %s
                    """,
                    (now, self._team_id, row["family_id"]),
                )
                replay_detected = True
            elif row["client_id"] != client_id:
                return None, "Refresh token does not belong to client"
            elif row["expires_at"] <= now:
                return None, "Refresh token has expired"
            elif resource and row["resource"] and resource != row["resource"]:
                return None, "Resource mismatch on refresh token"
            else:
                try:
                    actor = policy_evaluator(dict(row))
                except OidcAuthenticationError:
                    conn.execute(
                        """
                        UPDATE forkops_internal.oauth_proxy_tokens
                        SET revoked_at = COALESCE(revoked_at, %s)
                        WHERE team_id = %s AND family_id = %s
                        """,
                        (now, self._team_id, row["family_id"]),
                    )
                    return None, "User is no longer permitted to access this workspace"

                conn.execute(
                    """
                    UPDATE forkops_internal.oauth_proxy_tokens
                    SET rotated_at = %s
                    WHERE token_hash = %s
                    """,
                    (now, token_hash),
                )
                new_access = f"fka_{secrets.token_urlsafe(32)}"
                new_refresh = f"fkr_{secrets.token_urlsafe(32)}"
                self._insert_token_pair(
                    conn,
                    family_id=row["family_id"],
                    client_id=client_id,
                    resource=row["resource"],
                    scope=row["scope"],
                    subject=row["subject"],
                    actor_email=actor.actor_email or row["actor_email"],
                    actor_role=actor.actor_role,
                    actor_groups=list(row["actor_groups"] or []),
                    row_scope=dict(row["row_scope"] or {}),
                    access_token=new_access,
                    refresh_token=new_refresh,
                    access_exp=now + timedelta(seconds=access_ttl_seconds),
                    refresh_exp=now + timedelta(seconds=refresh_ttl_seconds),
                    now=now,
                )
                return (
                    {
                        "access_token": new_access,
                        "token_type": "Bearer",
                        "expires_in": int(access_ttl_seconds),
                        "refresh_token": new_refresh,
                        "scope": row["scope"],
                    },
                    None,
                )

        if replay_detected:
            event(
                _LOGGER,
                "oauth_refresh_replay_detected",
                service="forkops-mcp",
                team_id=self._team_id,
                status="error",
                error_category="refresh_token_replay",
            )
            return None, "Refresh token replay detected; session family revoked"
        return None, "Invalid refresh token"

    def lookup_access_token(self, access_token: str) -> dict[str, Any] | None:
        self.ensure_schema()
        now = self._now()
        with self._pool.transaction(read_only=True, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                SELECT family_id, client_id, resource, scope, subject,
                       actor_email, actor_role, actor_groups, row_scope, expires_at
                FROM forkops_internal.oauth_proxy_tokens
                WHERE token_hash = %s
                  AND team_id = %s
                  AND token_type = 'access'
                  AND revoked_at IS NULL
                  AND expires_at > %s
                """,
                (_sha256_hex(access_token), self._team_id, now),
            ).fetchone()
        return dict(row) if row else None

    def revoke_token(self, token: str, *, client_id: str | None = None) -> None:
        self.ensure_schema()
        now = self._now()
        token_hash = _sha256_hex(token)
        with self._pool.transaction(read_only=False, team_id=self._team_id) as conn:
            row = conn.execute(
                """
                SELECT token_type, family_id, client_id
                FROM forkops_internal.oauth_proxy_tokens
                WHERE token_hash = %s AND team_id = %s
                """,
                (token_hash, self._team_id),
            ).fetchone()
            if row is None:
                return
            if client_id is not None and row["client_id"] != client_id:
                return
            if row["token_type"] == "refresh":
                conn.execute(
                    """
                    UPDATE forkops_internal.oauth_proxy_tokens
                    SET revoked_at = COALESCE(revoked_at, %s)
                    WHERE team_id = %s AND family_id = %s
                    """,
                    (now, self._team_id, row["family_id"]),
                )
            else:
                conn.execute(
                    """
                    UPDATE forkops_internal.oauth_proxy_tokens
                    SET revoked_at = COALESCE(revoked_at, %s)
                    WHERE token_hash = %s AND team_id = %s
                    """,
                    (now, token_hash, self._team_id),
                )


class OAuthProxyApp:
    """ASGI handler for the built-in ForkOps Core OAuth 2.1 DCR proxy."""

    OAUTH_PATHS: frozenset[str] = frozenset({
        "/.well-known/oauth-authorization-server",
        "/oauth/register",
        "/oauth/authorize",
        "/oauth/callback",
        "/oauth/token",
        "/oauth/revoke",
    })

    def __init__(
        self,
        *,
        oidc_provider: OidcAuthScopeProvider,
        config: OAuthProxyConfig,
        store: OAuthProxyStore | None = None,
        http_client: httpx.Client | None = None,
        now_fn: Callable[[], datetime] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._oidc = oidc_provider
        self._config = config
        self._http_client = http_client
        self._store = store or OAuthProxyStore(
            oidc_provider._get_pool(),
            team_id=oidc_provider.resolve_team_id(),
            now_fn=now_fn,
        )
        self._register_limiter = SlidingWindowRateLimiter(
            max_events=config.register_rate_limit_max,
            window_seconds=config.rate_limit_window_seconds,
            clock=clock,
        )
        self._endpoint_limiter = SlidingWindowRateLimiter(
            max_events=config.oauth_rate_limit_max,
            window_seconds=config.rate_limit_window_seconds,
            clock=clock,
        )
        # Bind opaque access token resolution directly onto the OIDC provider.
        self._oidc.set_opaque_token_resolver(self.resolve_access_token)

    @property
    def issuer(self) -> str:
        return self._config.issuer

    @property
    def config(self) -> OAuthProxyConfig:
        return self._config

    @property
    def store(self) -> OAuthProxyStore:
        return self._store

    def matches_path(self, path: str) -> bool:
        return path in self.OAUTH_PATHS

    def build_authorization_server_metadata(self) -> dict[str, Any]:
        base = self._config.base_url
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "scopes_supported": list(SUPPORTED_SCOPES),
        }

    def resolve_access_token(self, access_token: str) -> ActorContext:
        row = self._store.lookup_access_token(access_token)
        if row is None:
            raise OidcAuthenticationError("Invalid or expired OAuth proxy access token")
        if row.get("resource") and not self._resource_matches(str(row["resource"])):
            raise OidcAuthenticationError("OAuth token resource mismatch")
        granted_scopes = tuple(s for s in str(row.get("scope") or "").split() if s)
        return self._oidc.build_actor_from_verified(
            subject=str(row["subject"]),
            email=str(row["actor_email"]),
            groups=list(row.get("actor_groups") or []),
            granted_scopes=granted_scopes,
            row_scope=dict(row.get("row_scope") or {}),
        )

    def _resource_matches(self, requested: str | None) -> bool:
        if not requested:
            return True
        clean = requested.strip().rstrip("/")
        canonical = self._config.resource_url.strip().rstrip("/")
        base = self._config.base_url.strip().rstrip("/")
        return clean in {canonical, base}

    def _normalize_scope(self, raw_scope: str | None) -> str:
        if not raw_scope or not raw_scope.strip():
            return "mcp:tools"
        requested = [s for s in raw_scope.strip().split() if s]
        invalid = [s for s in requested if s not in SUPPORTED_SCOPES]
        if invalid:
            raise ValueError(f"Unsupported scope(s): {', '.join(invalid)}")
        deduped: list[str] = []
        for s in requested:
            if s not in deduped:
                deduped.append(s)
        return " ".join(deduped) or "mcp:tools"

    async def _read_bounded_body(self, request: Request) -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_OAUTH_BODY_BYTES:
                raise ValueError("Request body exceeds 16 KB limit")
            chunks.append(chunk)
        return b"".join(chunks)

    def _extract_client_credentials(
        self,
        request: Request,
        form: Mapping[str, str],
    ) -> tuple[str | None, str | None, str]:
        auth_header = request.headers.get("authorization") or ""
        if auth_header.lower().startswith("basic "):
            encoded = auth_header[6:].strip()
            try:
                decoded = base64.b64decode(encoded).decode("utf-8")
                cid, csec = decoded.split(":", 1)
                return cid, csec, "client_secret_basic"
            except Exception:
                return None, None, "invalid_basic"
        cid = (form.get("client_id") or "").strip() or None
        csec = (form.get("client_secret") or "").strip() or None
        method = "client_secret_post" if csec is not None else "none"
        return cid, csec, method

    def _authenticate_client(
        self,
        request: Request,
        form: Mapping[str, str],
    ) -> tuple[dict[str, Any] | None, str | None]:
        client_id, client_secret, used_method = self._extract_client_credentials(request, form)
        if used_method == "invalid_basic" or not client_id:
            return None, "Missing or malformed client credentials"
        client = self._store.get_active_client(client_id)
        if client is None:
            return None, "Unknown or revoked client_id"

        expected_method = str(client.get("token_endpoint_auth_method") or "none")
        stored_hash = client.get("client_secret_hash")
        if expected_method == "none":
            return client, None
        if used_method != expected_method or not client_secret or not stored_hash:
            return None, "Invalid client authentication"
        if not hmac.compare_digest(_sha256_hex(client_secret), str(stored_hash)):
            return None, "Invalid client_secret"
        return client, None

    def _set_state_cookie(self, response: Response, value: str, *, max_age: int) -> None:
        response.set_cookie(
            key=self._config.state_cookie_name,
            value=value,
            max_age=max_age,
            path="/" if self._config.is_https else "/oauth/callback",
            secure=self._config.is_https,
            httponly=True,
            samesite="lax",
        )

    def _clear_state_cookie(self, response: Response) -> None:
        self._set_state_cookie(response, "", max_age=0)

    def _set_consent_cookie(self, response: Response, value: str, *, max_age: int) -> None:
        response.set_cookie(
            key=self._config.consent_cookie_name,
            value=value,
            max_age=max_age,
            path="/" if self._config.is_https else "/oauth/authorize",
            secure=self._config.is_https,
            httponly=True,
            samesite="lax",
        )

    def _clear_consent_cookie(self, response: Response) -> None:
        self._set_consent_cookie(response, "", max_age=0)

    def _client_ip_for_scope(self, scope: Mapping[str, Any]) -> str:
        return extract_client_ip(
            scope,
            trusted_proxy_hops=self._config.trusted_proxy_hops,
            trusted_proxy_networks=self._config.trusted_proxy_cidrs,
        )

    def _check_oauth_rate_limit(self, scope: Mapping[str, Any], path: str, method: str) -> Response | None:
        if method == "OPTIONS" or path == "/.well-known/oauth-authorization-server":
            return None
        client_ip = self._client_ip_for_scope(scope)
        if path == "/oauth/register":
            retry_after = self._register_limiter.check_and_record(f"oauth_register:{client_ip}")
        else:
            retry_after = self._endpoint_limiter.check_and_record(f"oauth:{path}:{client_ip}")
        if retry_after is not None:
            return _oauth_error(
                "too_many_requests",
                "OAuth rate limit exceeded. Retry later.",
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        return None

    def _render_consent_page(
        self,
        *,
        client_name: str,
        redirect_uri: str,
        scope: str,
        resource: str,
        consent_token: str,
    ) -> HTMLResponse:
        parsed_redir = urlsplit(redirect_uri)
        redirect_origin = f"{parsed_redir.scheme}://{parsed_redir.netloc}"
        esc_client = html.escape(client_name, quote=True)
        esc_origin = html.escape(redirect_origin, quote=True)
        esc_redirect = html.escape(redirect_uri, quote=True)
        esc_resource = html.escape(resource, quote=True)
        esc_token = html.escape(consent_token, quote=True)
        scopes_html = "".join(
            f"<li><code>{html.escape(s, quote=True)}</code></li>"
            for s in scope.split()
            if s
        )
        body = (
            "<!doctype html><html lang=\"en\"><head>"
            "<meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Authorize ForkOps Access</title>"
            "<style>"
            "body{font-family:system-ui,-apple-system,sans-serif;background:#f8f9fa;color:#111827;"
            "margin:0;padding:24px;display:flex;justify-content:center;align-items:center;min-height:100vh}"
            ".card{background:#fff;border:1px solid #e5e7eb;border-radius:12px;max-width:480px;width:100%;"
            "padding:24px;box-shadow:0 4px 16px rgba(0,0,0,.06)}"
            "h1{font-size:18px;margin:0 0 8px}p{font-size:14px;line-height:1.5;color:#374151}"
            ".meta{background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;padding:12px;margin:16px 0;"
            "font-size:13px;word-break:break-all}"
            "ul{margin:8px 0 0;padding-left:20px}li{margin:4px 0}"
            ".actions{display:flex;gap:12px;margin-top:20px}"
            "button{flex:1;padding:10px 16px;border-radius:8px;font-size:14px;font-weight:600;cursor:pointer}"
            ".approve{background:#111827;color:#fff;border:1px solid #111827}"
            ".deny{background:#fff;color:#374151;border:1px solid #d1d5db}"
            "</style></head><body><main class=\"card\">"
            "<h1>Authorize MCP Client</h1>"
            f"<p><strong>{esc_client}</strong> is requesting access to ForkOps on your behalf.</p>"
            "<div class=\"meta\">"
            f"<div><strong>Redirect destination:</strong> {esc_origin}</div>"
            f"<div><strong>Callback URI:</strong> <code>{esc_redirect}</code></div>"
            f"<div><strong>MCP Server:</strong> <code>{esc_resource}</code></div>"
            f"<div><strong>Requested scopes:</strong><ul>{scopes_html}</ul></div>"
            "</div>"
            "<p>Verify the application name and redirect destination before continuing to your identity provider.</p>"
            "<form method=\"POST\" action=\"/oauth/authorize\">"
            f"<input type=\"hidden\" name=\"consent_token\" value=\"{esc_token}\">"
            "<div class=\"actions\">"
            "<button class=\"deny\" type=\"submit\" name=\"decision\" value=\"deny\">Deny</button>"
            "<button class=\"approve\" type=\"submit\" name=\"decision\" value=\"approve\">Continue to Sign In</button>"
            "</div></form></main></body></html>"
        )
        return HTMLResponse(content=body, status_code=200, headers=_CONSENT_PAGE_HEADERS)

    def _exchange_upstream_code(self, *, token_endpoint: str, code: str, code_verifier: str) -> dict[str, Any]:
        _validate_https_url(
            token_endpoint,
            field_name="OIDC token_endpoint",
            allow_insecure_http=self._config.allow_insecure_http or self._oidc.config.allow_insecure_http,
        )
        form_data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.callback_url,
            "client_id": self._config.upstream_client_id,
            "code_verifier": code_verifier,
        }
        if self._config.upstream_client_secret:
            form_data["client_secret"] = self._config.upstream_client_secret

        if self._http_client is not None:
            resp = self._http_client.post(
                token_endpoint,
                data=form_data,
                headers={"Accept": "application/json"},
                follow_redirects=False,
            )
        else:
            with httpx.Client(timeout=15.0, follow_redirects=False) as client:
                resp = client.post(
                    token_endpoint,
                    data=form_data,
                    headers={"Accept": "application/json"},
                )

        if resp.status_code != 200:
            raise OidcAuthenticationError(f"Upstream OIDC token exchange failed ({resp.status_code})")
        payload = resp.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("id_token"), str):
            raise OidcAuthenticationError("Upstream OIDC token response missing id_token")
        return payload

    async def _handle_metadata(self, request: Request) -> Response:
        method = request.method.upper()
        if method == "OPTIONS":
            return Response(status_code=204, headers=PUBLIC_HEADERS)
        if method not in {"GET", "HEAD"}:
            return Response(status_code=405, headers={"Allow": "GET, HEAD, OPTIONS"})
        return JSONResponse(self.build_authorization_server_metadata(), headers=PUBLIC_HEADERS)

    async def _handle_register(self, request: Request) -> Response:
        method = request.method.upper()
        if method == "OPTIONS":
            return Response(status_code=204, headers=_CORS_OAUTH_HEADERS)
        if method != "POST":
            return Response(status_code=405, headers={"Allow": "POST, OPTIONS", **_NO_STORE_HEADERS})

        if not self._config.allowed_redirect_domains:
            return _oauth_error(
                "invalid_redirect_uri",
                "Dynamic client registration is disabled until FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS is configured",
                status_code=400,
            )

        try:
            raw_body = await self._read_bounded_body(request)
            body = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            return _oauth_error("invalid_client_metadata", f"Invalid JSON body: {exc}")
        if not isinstance(body, dict):
            return _oauth_error("invalid_client_metadata", "Registration payload must be a JSON object")

        raw_uris = body.get("redirect_uris")
        if not isinstance(raw_uris, list) or not raw_uris or len(raw_uris) > MAX_REDIRECT_URIS:
            return _oauth_error(
                "invalid_redirect_uri",
                f"redirect_uris must be a non-empty array of at most {MAX_REDIRECT_URIS} URIs",
            )
        redirect_uris: list[str] = []
        try:
            for item in raw_uris:
                validated = _validate_redirect_uri(
                    item,
                    allowed_redirect_domains=self._config.allowed_redirect_domains,
                )
                if validated not in redirect_uris:
                    redirect_uris.append(validated)
        except ValueError as exc:
            return _oauth_error("invalid_redirect_uri", str(exc))

        client_name = str(body.get("client_name") or "MCP Client").strip()
        if not client_name or len(client_name) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in client_name):
            return _oauth_error("invalid_client_metadata", "client_name must be 1..128 printable characters")

        raw_grants = body.get("grant_types") or ["authorization_code", "refresh_token"]
        if not isinstance(raw_grants, list) or not raw_grants or any(g not in SUPPORTED_GRANT_TYPES for g in raw_grants):
            return _oauth_error("invalid_client_metadata", "Unsupported grant_types")
        grant_types = list(dict.fromkeys(str(g) for g in raw_grants))

        raw_responses = body.get("response_types") or ["code"]
        if (
            not isinstance(raw_responses, list)
            or not raw_responses
            or any(rt not in SUPPORTED_RESPONSE_TYPES for rt in raw_responses)
        ):
            return _oauth_error("invalid_client_metadata", "Unsupported response_types")
        response_types = list(dict.fromkeys(str(rt) for rt in raw_responses))

        auth_method = str(body.get("token_endpoint_auth_method") or "none").strip()
        if auth_method not in SUPPORTED_AUTH_METHODS:
            return _oauth_error("invalid_client_metadata", "Unsupported token_endpoint_auth_method")

        try:
            scope = self._normalize_scope(body.get("scope"))
        except ValueError as exc:
            return _oauth_error("invalid_client_metadata", str(exc))

        try:
            registered = self._store.register_client(
                client_name=client_name,
                redirect_uris=redirect_uris,
                grant_types=grant_types,
                response_types=response_types,
                token_endpoint_auth_method=auth_method,
                scope=scope,
                max_clients=self._config.max_registered_clients,
            )
        except ClientRegistrationCapError as exc:
            return _oauth_error("too_many_clients", str(exc), status_code=429)
        return JSONResponse(registered, status_code=201, headers=_CORS_OAUTH_HEADERS)

    async def _handle_authorize(self, request: Request) -> Response:
        method = request.method.upper()
        if method == "POST":
            return await self._handle_authorize_consent_submit(request)
        if method != "GET":
            return Response(status_code=405, headers={"Allow": "GET, POST", **_NO_STORE_HEADERS})

        qp = request.query_params
        client_id = (qp.get("client_id") or "").strip()
        redirect_uri = (qp.get("redirect_uri") or "").strip()
        if not client_id or not redirect_uri:
            return _oauth_error("invalid_request", "client_id and redirect_uri are required")

        # NEVER redirect errors before verifying client_id + exact registered redirect_uri!
        client = self._store.get_active_client(client_id)
        if client is None:
            return _oauth_error("invalid_client", "Unknown or revoked client_id")
        registered_uris = client.get("redirect_uris") or []
        if redirect_uri not in registered_uris:
            return _oauth_error("invalid_request", "redirect_uri is not registered for this client")

        client_state = qp.get("state")

        def _redirect_err(err_code: str, desc: str) -> RedirectResponse:
            params: dict[str, str] = {"error": err_code, "error_description": desc}
            if client_state:
                params["state"] = client_state
            return RedirectResponse(_append_query_params(redirect_uri, params), status_code=302, headers=_NO_STORE_HEADERS)

        if (qp.get("response_type") or "").strip() != "code":
            return _redirect_err("unsupported_response_type", "Only response_type=code is supported")

        code_challenge = (qp.get("code_challenge") or "").strip()
        code_challenge_method = (qp.get("code_challenge_method") or "").strip()
        if code_challenge_method != "S256" or not _CHALLENGE_RE.fullmatch(code_challenge):
            return _redirect_err("invalid_request", "OAuth 2.1 requires PKCE with code_challenge_method=S256")

        resource = (qp.get("resource") or "").strip() or None
        if resource and not self._resource_matches(resource):
            return _redirect_err("invalid_target", "Requested resource does not match this MCP server")

        try:
            scope = self._normalize_scope(qp.get("scope"))
        except ValueError:
            return _redirect_err("invalid_scope", "Requested scope is not supported")

        resolved_resource = resource or self._config.resource_url
        consent_token = secrets.token_urlsafe(32)
        consent_binding = secrets.token_urlsafe(32)

        self._store.create_consent_request(
            client_id=client_id,
            redirect_uri=redirect_uri,
            client_state=client_state,
            code_challenge=code_challenge,
            resource=resolved_resource,
            scope=scope,
            consent_token=consent_token,
            browser_binding=consent_binding,
            ttl_seconds=self._config.auth_request_ttl_seconds,
        )

        resp = self._render_consent_page(
            client_name=str(client.get("client_name") or "MCP Client"),
            redirect_uri=redirect_uri,
            scope=scope,
            resource=resolved_resource,
            consent_token=consent_token,
        )
        self._set_consent_cookie(resp, consent_binding, max_age=self._config.auth_request_ttl_seconds)
        return resp

    async def _handle_authorize_consent_submit(self, request: Request) -> Response:
        try:
            raw_body = await self._read_bounded_body(request)
            form = dict(parse_qsl(raw_body.decode("utf-8"), keep_blank_values=True))
        except Exception:
            resp = _oauth_error("invalid_request", "Malformed consent confirmation body")
            self._clear_consent_cookie(resp)
            return resp

        consent_token = (form.get("consent_token") or "").strip()
        decision = (form.get("decision") or "").strip().lower()
        cookie_val = (request.cookies.get(self._config.consent_cookie_name) or "").strip()
        if not consent_token or not cookie_val:
            resp = _oauth_error("invalid_request", "Missing consent token or browser binding cookie")
            self._clear_consent_cookie(resp)
            return resp

        pending, err_msg = self._store.consume_consent_request(
            consent_token,
            browser_binding=cookie_val,
        )
        if pending is None:
            resp = _oauth_error("invalid_request", err_msg or "Invalid or expired consent request")
            self._clear_consent_cookie(resp)
            return resp

        client_id = str(pending["client_id"])
        redirect_uri = str(pending["redirect_uri"])
        client_state = pending.get("client_state")

        client = self._store.get_active_client(client_id)
        if client is None or redirect_uri not in (client.get("redirect_uris") or []):
            resp = _oauth_error("invalid_client", "Client is no longer active or redirect_uri is unregistered")
            self._clear_consent_cookie(resp)
            return resp

        def _redirect_err(err_code: str, desc: str) -> RedirectResponse:
            params: dict[str, str] = {"error": err_code, "error_description": desc}
            if client_state:
                params["state"] = str(client_state)
            r = RedirectResponse(_append_query_params(redirect_uri, params), status_code=302, headers=_NO_STORE_HEADERS)
            self._clear_consent_cookie(r)
            return r

        if decision != "approve":
            return _redirect_err("access_denied", "User denied authorization")

        try:
            discovery = self._oidc.jwks_cache.get_discovery()
            auth_endpoint = str(discovery.get("authorization_endpoint") or "").strip()
            _validate_https_url(
                auth_endpoint,
                field_name="OIDC authorization_endpoint",
                allow_insecure_http=self._config.allow_insecure_http or self._oidc.config.allow_insecure_http,
            )
        except Exception:
            return _redirect_err("server_error", "Upstream OIDC discovery failed")

        upstream_state = secrets.token_urlsafe(32)
        upstream_nonce = secrets.token_urlsafe(32)
        upstream_verifier = secrets.token_urlsafe(48)
        browser_binding = secrets.token_urlsafe(32)

        self._store.create_auth_request(
            client_id=client_id,
            redirect_uri=redirect_uri,
            client_state=client_state,
            code_challenge=str(pending["code_challenge"]),
            resource=pending.get("resource") or self._config.resource_url,
            scope=str(pending["scope"]),
            upstream_state=upstream_state,
            upstream_code_verifier=upstream_verifier,
            upstream_nonce=upstream_nonce,
            browser_binding=browser_binding,
            ttl_seconds=self._config.auth_request_ttl_seconds,
        )

        upstream_url = _append_query_params(
            auth_endpoint,
            {
                "response_type": "code",
                "client_id": self._config.upstream_client_id,
                "redirect_uri": self._config.callback_url,
                "scope": self._config.upstream_scopes,
                "state": upstream_state,
                "nonce": upstream_nonce,
                "code_challenge": _pkce_s256(upstream_verifier),
                "code_challenge_method": "S256",
            },
        )
        resp = RedirectResponse(upstream_url, status_code=302, headers=_NO_STORE_HEADERS)
        self._clear_consent_cookie(resp)
        self._set_state_cookie(resp, browser_binding, max_age=self._config.auth_request_ttl_seconds)
        return resp

    async def _handle_callback(self, request: Request) -> Response:
        if request.method.upper() != "GET":
            return Response(status_code=405, headers={"Allow": "GET", **_NO_STORE_HEADERS})

        qp = request.query_params
        upstream_state = (qp.get("state") or "").strip()
        cookie_val = (request.cookies.get(self._config.state_cookie_name) or "").strip()
        if not upstream_state or not cookie_val:
            resp = _oauth_error("invalid_request", "Missing OAuth state or browser binding cookie")
            self._clear_state_cookie(resp)
            return resp

        pending = self._store.consume_auth_request(upstream_state)
        if pending is None:
            resp = _oauth_error("invalid_request", "OAuth authorization request expired or already consumed")
            self._clear_state_cookie(resp)
            return resp

        if not hmac.compare_digest(_sha256_hex(cookie_val), str(pending["browser_binding_hash"])):
            resp = _oauth_error("invalid_request", "Browser session mismatch on OAuth callback")
            self._clear_state_cookie(resp)
            return resp

        redirect_uri = str(pending["redirect_uri"])
        client_state = pending.get("client_state")

        def _finish_redirect(params: dict[str, str]) -> RedirectResponse:
            if client_state:
                params["state"] = str(client_state)
            r = RedirectResponse(_append_query_params(redirect_uri, params), status_code=302, headers=_NO_STORE_HEADERS)
            self._clear_state_cookie(r)
            return r

        if qp.get("error"):
            return _finish_redirect({"error": "access_denied", "error_description": "Upstream identity provider denied login"})

        upstream_code = (qp.get("code") or "").strip()
        if not upstream_code:
            return _finish_redirect({"error": "server_error", "error_description": "Upstream identity provider returned no code"})

        try:
            discovery = self._oidc.jwks_cache.get_discovery()
            token_endpoint = str(discovery.get("token_endpoint") or "").strip()
            upstream_tokens = self._exchange_upstream_code(
                token_endpoint=token_endpoint,
                code=upstream_code,
                code_verifier=str(pending["upstream_code_verifier"]),
            )
            identity = self._oidc.validate_jwt(
                str(upstream_tokens["id_token"]),
                expected_nonce=str(pending["upstream_nonce"]),
                expected_audiences=(self._config.upstream_client_id,),
            )
        except OidcAuthenticationError:
            event(
                _LOGGER,
                "oauth_callback_denied",
                service="forkops-mcp",
                team_id=self._oidc.resolve_team_id(),
                status="error",
                error_category="oidc_identity_rejected",
            )
            return _finish_redirect({"error": "access_denied", "error_description": "Account is not authorized for this workspace"})
        except Exception:
            return _finish_redirect({"error": "server_error", "error_description": "Upstream authentication exchange failed"})

        mcp_code = self._store.create_auth_code(
            client_id=str(pending["client_id"]),
            redirect_uri=redirect_uri,
            code_challenge=str(pending["code_challenge"]),
            resource=pending.get("resource"),
            scope=str(pending["scope"]),
            subject=identity.subject,
            actor_email=identity.email,
            actor_role=identity.actor_role,
            actor_groups=identity.groups,
            row_scope=identity.row_scope,
            ttl_seconds=self._config.auth_code_ttl_seconds,
        )
        return _finish_redirect({"code": mcp_code})

    async def _handle_token(self, request: Request) -> Response:
        method = request.method.upper()
        if method == "OPTIONS":
            return Response(status_code=204, headers=_CORS_OAUTH_HEADERS)
        if method != "POST":
            return Response(status_code=405, headers={"Allow": "POST, OPTIONS", **_NO_STORE_HEADERS})

        try:
            raw_body = await self._read_bounded_body(request)
            form = dict(parse_qsl(raw_body.decode("utf-8"), keep_blank_values=True))
        except Exception:
            return _oauth_error("invalid_request", "Malformed token request body")

        client, auth_err = self._authenticate_client(request, form)
        if client is None:
            return _oauth_error(
                "invalid_client",
                auth_err or "Invalid client",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="ForkOps"'},
            )
        client_id = str(client["client_id"])
        grant_type = (form.get("grant_type") or "").strip()

        if grant_type == "authorization_code":
            code = (form.get("code") or "").strip()
            redirect_uri = (form.get("redirect_uri") or "").strip()
            code_verifier = (form.get("code_verifier") or "").strip()
            resource = (form.get("resource") or "").strip() or None
            if not code or not redirect_uri or not _PKCE_CHAR_RE.fullmatch(code_verifier):
                return _oauth_error("invalid_request", "code, redirect_uri, and valid PKCE code_verifier are required")

            code_row = self._store.consume_auth_code(code)
            if code_row is None:
                return _oauth_error("invalid_grant", "Authorization code is invalid, expired, or already used")
            if str(code_row["client_id"]) != client_id or str(code_row["redirect_uri"]) != redirect_uri:
                return _oauth_error("invalid_grant", "Authorization code does not match client_id or redirect_uri")
            if not hmac.compare_digest(_pkce_s256(code_verifier), str(code_row["code_challenge"])):
                return _oauth_error("invalid_grant", "PKCE code_verifier verification failed")
            if resource and code_row.get("resource") and resource.rstrip("/") != str(code_row["resource"]).rstrip("/"):
                return _oauth_error("invalid_target", "Resource does not match authorization request")

            try:
                actor = self._oidc.build_actor_from_verified(
                    subject=str(code_row["subject"]),
                    email=str(code_row["actor_email"]),
                    groups=list(code_row.get("actor_groups") or []),
                    granted_scopes=tuple(str(code_row["scope"]).split()),
                    row_scope=dict(code_row.get("row_scope") or {}),
                )
            except OidcAuthenticationError:
                return _oauth_error("invalid_grant", "User is not authorized for this workspace")

            tokens = self._store.issue_token_pair(
                client_id=client_id,
                resource=code_row.get("resource") or self._config.resource_url,
                scope=str(code_row["scope"]),
                subject=str(code_row["subject"]),
                actor_email=actor.actor_email or str(code_row["actor_email"]),
                actor_role=actor.actor_role,
                actor_groups=list(code_row.get("actor_groups") or []),
                row_scope=dict(code_row.get("row_scope") or {}),
                access_ttl_seconds=self._config.access_token_ttl_seconds,
                refresh_ttl_seconds=self._config.refresh_token_ttl_seconds,
            )
            return JSONResponse(tokens, status_code=200, headers=_CORS_OAUTH_HEADERS)

        if grant_type == "refresh_token":
            refresh_token = (form.get("refresh_token") or "").strip()
            resource = (form.get("resource") or "").strip() or None
            if not refresh_token:
                return _oauth_error("invalid_request", "refresh_token is required")
            if resource and not self._resource_matches(resource):
                return _oauth_error("invalid_target", "Requested resource does not match this MCP server")

            def _eval_policy(row: dict[str, Any]) -> ActorContext:
                return self._oidc.build_actor_from_verified(
                    subject=str(row["subject"]),
                    email=str(row["actor_email"]),
                    groups=list(row.get("actor_groups") or []),
                    granted_scopes=tuple(str(row.get("scope") or "").split()),
                    row_scope=dict(row.get("row_scope") or {}),
                )

            tokens, err = self._store.rotate_refresh_token(
                refresh_token=refresh_token,
                client_id=client_id,
                resource=resource,
                access_ttl_seconds=self._config.access_token_ttl_seconds,
                refresh_ttl_seconds=self._config.refresh_token_ttl_seconds,
                policy_evaluator=_eval_policy,
            )
            if tokens is None:
                return _oauth_error("invalid_grant", err or "Refresh token rejected")
            return JSONResponse(tokens, status_code=200, headers=_CORS_OAUTH_HEADERS)

        return _oauth_error("unsupported_grant_type", "Supported grant_types: authorization_code, refresh_token")

    async def _handle_revoke(self, request: Request) -> Response:
        method = request.method.upper()
        if method == "OPTIONS":
            return Response(status_code=204, headers=_CORS_OAUTH_HEADERS)
        if method != "POST":
            return Response(status_code=405, headers={"Allow": "POST, OPTIONS", **_NO_STORE_HEADERS})

        try:
            raw_body = await self._read_bounded_body(request)
            form = dict(parse_qsl(raw_body.decode("utf-8"), keep_blank_values=True))
        except Exception:
            return _oauth_error("invalid_request", "Malformed revocation request body")

        token = (form.get("token") or "").strip()
        if not token:
            return _oauth_error("invalid_request", "token is required")

        # If client credentials are provided, authenticate the client before revoking.
        auth_client_id: str | None = None
        if form.get("client_id") or (request.headers.get("authorization") or "").lower().startswith("basic "):
            client, auth_err = self._authenticate_client(request, form)
            if client is None:
                return _oauth_error("invalid_client", auth_err or "Invalid client", status_code=401)
            auth_client_id = str(client["client_id"])

        self._store.revoke_token(token, client_id=auth_client_id)
        return JSONResponse({}, status_code=200, headers=_CORS_OAUTH_HEADERS)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        request = Request(scope, receive)
        path = scope.get("path", "")
        method = str(scope.get("method") or "GET").upper()
        limited = self._check_oauth_rate_limit(scope, path, method)
        if limited is not None:
            await limited(scope, receive, send)
            return
        if path == "/.well-known/oauth-authorization-server":
            resp = await self._handle_metadata(request)
        elif path == "/oauth/register":
            resp = await self._handle_register(request)
        elif path == "/oauth/authorize":
            resp = await self._handle_authorize(request)
        elif path == "/oauth/callback":
            resp = await self._handle_callback(request)
        elif path == "/oauth/token":
            resp = await self._handle_token(request)
        elif path == "/oauth/revoke":
            resp = await self._handle_revoke(request)
        else:
            resp = JSONResponse({"error": "not_found"}, status_code=404, headers=_NO_STORE_HEADERS)
        await resp(scope, receive, send)
