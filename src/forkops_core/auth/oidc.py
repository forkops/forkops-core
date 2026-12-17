"""Native Enterprise OIDC `AuthScopeProvider` (Okta / Google Workspace / Entra ID / Auth0).

Validates asymmetric OIDC JWT signatures against cached Discovery JWKS (`iss`, `aud`,
`exp`, `nbf`, `sub`, and `email_verified=true`), enforces optional fail-closed email
domain allowlists, maps IdP groups/admin emails to ForkOps roles, and resolves
`ActorContext` so PostgreSQL Read ABI v1.0 views automatically enforce Member Quota
Visibility (`v_goals`), Forecast Hierarchy subtree isolation, and `package_members`
`row_scope` with zero Supabase or external web runtime dependencies.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
import jwt
from jwt import InvalidTokenError, PyJWK

from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.observability import event
from forkops_core.protocols.auth import ActorContext, ActorRole

_LOGGER = logging.getLogger("forkops_core.auth.oidc")

ALLOWED_JWT_ALGORITHMS: tuple[str, ...] = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
    "PS256",
    "PS384",
    "PS512",
    "EdDSA",
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+\Z")
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_NON_OWNER_ROLES: frozenset[str] = frozenset({"member", "viewer"})

OWNER_SCOPES: tuple[str, ...] = ("mcp:tools", "packages:run", "packages:draft", "packages:publish")
MEMBER_SCOPES: tuple[str, ...] = ("packages:run",)

DEFAULT_JWKS_CACHE_TTL_SECONDS = 300.0
DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS = 15.0
DEFAULT_CLOCK_SKEW_SECONDS = 60


class OidcAuthenticationError(PermissionError):
    """Fail-closed authentication failure for invalid, expired, or disallowed OIDC tokens."""


def _parse_csv(raw: str | Sequence[str] | None, *, lower: bool = False) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = raw.split(",")
    else:
        parts = [str(item) for item in raw]
    out: list[str] = []
    for part in parts:
        cleaned = part.strip()
        if lower:
            cleaned = cleaned.lower()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return tuple(out)


def _validate_https_url(url: str, *, field_name: str, allow_insecure_http: bool = False) -> str:
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    allowed_schemes = {"https", "http"} if allow_insecure_http else {"https"}
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        scheme_msg = "http(s)://" if allow_insecure_http else "https://"
        raise ValueError(f"{field_name} must be a valid {scheme_msg} URL")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{field_name} must not contain query parameters or fragments")
    return cleaned


def _normalize_verified_email(raw: Any) -> str:
    if not isinstance(raw, str):
        raise OidcAuthenticationError("OIDC token missing valid email claim")
    email = raw.strip().lower()
    if (
        not email
        or len(email) > 320
        or not _EMAIL_RE.fullmatch(email)
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in email)
    ):
        raise OidcAuthenticationError("OIDC token contains an invalid email claim")
    return email


def derive_oidc_user_id(*, issuer: str, subject: str) -> UUID:
    """Derive a deterministic UUIDv5 for `(issuer, sub)` for audit & `package_members` matching."""
    return uuid5(NAMESPACE_URL, f"forkops:oidc:{issuer}:{subject}")


@dataclass(frozen=True)
class OidcConfig:
    """Validated enterprise OIDC configuration for `OidcAuthScopeProvider`."""

    issuer: str
    audiences: tuple[str, ...]
    allowed_domains: frozenset[str] = field(default_factory=frozenset)
    owner_groups: frozenset[str] = field(default_factory=frozenset)
    member_groups: frozenset[str] = field(default_factory=frozenset)
    admin_emails: frozenset[str] = field(default_factory=frozenset)
    default_role: Literal["member", "viewer"] = "member"
    groups_claims: tuple[str, ...] = ("groups",)
    jwks_uri: str | None = None
    jwks_cache_ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS
    clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS
    allow_insecure_http: bool = False

    def __post_init__(self) -> None:
        _validate_https_url(self.issuer, field_name="FORKOPS_OIDC_ISSUER", allow_insecure_http=self.allow_insecure_http)
        if not self.audiences:
            raise ValueError("FORKOPS_OIDC_AUDIENCE must contain at least one audience")
        if self.default_role not in _NON_OWNER_ROLES:
            raise ValueError("FORKOPS_OIDC_DEFAULT_ROLE must be 'member' or 'viewer' (never 'owner')")
        for domain in self.allowed_domains:
            if not _DOMAIN_RE.fullmatch(domain):
                raise ValueError(f"Invalid domain in FORKOPS_OIDC_ALLOWED_DOMAINS: {domain!r}")
        for email in self.admin_emails:
            if not _EMAIL_RE.fullmatch(email):
                raise ValueError(f"Invalid email in FORKOPS_OIDC_ADMIN_EMAILS: {email!r}")
        if self.jwks_uri:
            _validate_https_url(
                self.jwks_uri,
                field_name="FORKOPS_OIDC_JWKS_URI",
                allow_insecure_http=self.allow_insecure_http,
            )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        allow_insecure_http: bool = False,
    ) -> OidcConfig:
        environ = os.environ if env is None else env
        issuer = (environ.get("FORKOPS_OIDC_ISSUER") or "").strip()
        if not issuer:
            raise ValueError("FORKOPS_OIDC_ISSUER is required when FORKOPS_AUTH_MODE=oidc")

        # When OAuth proxy is enabled, fall back to FORKOPS_OIDC_CLIENT_ID if FORKOPS_OIDC_AUDIENCE is unset.
        raw_aud = (environ.get("FORKOPS_OIDC_AUDIENCE") or "").strip()
        if not raw_aud:
            raw_aud = (environ.get("FORKOPS_OIDC_CLIENT_ID") or "").strip()
        audiences = _parse_csv(raw_aud, lower=False)
        if not audiences:
            raise ValueError("FORKOPS_OIDC_AUDIENCE (or FORKOPS_OIDC_CLIENT_ID) is required for OIDC mode")

        allowed_domains = frozenset(_parse_csv(environ.get("FORKOPS_OIDC_ALLOWED_DOMAINS"), lower=True))
        owner_groups = frozenset(_parse_csv(environ.get("FORKOPS_OIDC_OWNER_GROUPS"), lower=False))
        member_groups = frozenset(_parse_csv(environ.get("FORKOPS_OIDC_MEMBER_GROUPS"), lower=False))
        admin_emails = frozenset(_parse_csv(environ.get("FORKOPS_OIDC_ADMIN_EMAILS"), lower=True))
        groups_claims = _parse_csv(environ.get("FORKOPS_OIDC_GROUPS_CLAIM"), lower=False) or ("groups",)

        raw_default_role = (environ.get("FORKOPS_OIDC_DEFAULT_ROLE") or "member").strip().lower()
        if raw_default_role not in _NON_OWNER_ROLES:
            raise ValueError("FORKOPS_OIDC_DEFAULT_ROLE must be 'member' or 'viewer' (never 'owner')")

        jwks_uri = (environ.get("FORKOPS_OIDC_JWKS_URI") or "").strip() or None
        raw_ttl = (environ.get("FORKOPS_OIDC_JWKS_CACHE_TTL_SECONDS") or "").strip()
        cache_ttl = float(raw_ttl) if raw_ttl else DEFAULT_JWKS_CACHE_TTL_SECONDS
        raw_skew = (environ.get("FORKOPS_OIDC_CLOCK_SKEW_SECONDS") or "").strip()
        clock_skew = int(raw_skew) if raw_skew else DEFAULT_CLOCK_SKEW_SECONDS

        return cls(
            issuer=issuer,
            audiences=audiences,
            allowed_domains=allowed_domains,
            owner_groups=owner_groups,
            member_groups=member_groups,
            admin_emails=admin_emails,
            default_role=raw_default_role,  # type: ignore[arg-type]
            groups_claims=groups_claims,
            jwks_uri=jwks_uri,
            jwks_cache_ttl_seconds=max(10.0, cache_ttl),
            clock_skew_seconds=max(0, min(300, clock_skew)),
            allow_insecure_http=allow_insecure_http,
        )


@dataclass(frozen=True)
class OidcIdentity:
    """Verified OIDC user identity resolved from an asymmetric JWT."""

    subject: str
    email: str
    actor_role: ActorRole
    actor_user_id: UUID
    groups: tuple[str, ...]
    scopes: tuple[str, ...]
    row_scope: Mapping[str, str] = field(default_factory=dict)


class OidcDiscoveryJwksCache:
    """Thread-safe OIDC Discovery + JWKS cache with rate-limited key-rotation refresh."""

    def __init__(
        self,
        *,
        issuer: str,
        jwks_uri: str | None = None,
        cache_ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS,
        min_refresh_interval_seconds: float = DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS,
        allow_insecure_http: bool = False,
        discovery_document: Mapping[str, Any] | None = None,
        jwks_document: Mapping[str, Any] | None = None,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._issuer = issuer
        self._explicit_jwks_uri = jwks_uri
        self._cache_ttl = max(1.0, float(cache_ttl_seconds))
        self._min_refresh_interval = max(0.0, float(min_refresh_interval_seconds))
        self._allow_insecure_http = allow_insecure_http
        self._http_client = http_client
        self._clock = clock
        self._lock = threading.Lock()

        self._static_discovery = dict(discovery_document) if discovery_document is not None else None
        self._static_jwks = dict(jwks_document) if jwks_document is not None else None
        self._discovery: dict[str, Any] | None = dict(discovery_document) if discovery_document is not None else None
        self._discovery_expires_at = float("inf") if discovery_document is not None else 0.0
        self._jwks_keys: list[tuple[str | None, PyJWK]] = []
        self._jwks_expires_at = 0.0
        self._last_forced_refresh = 0.0
        if jwks_document is not None:
            self._jwks_keys = self._parse_jwks(jwks_document)
            self._jwks_expires_at = float("inf")

    @staticmethod
    def _parse_jwks(doc: Mapping[str, Any]) -> list[tuple[str | None, PyJWK]]:
        raw_keys = doc.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            raise OidcAuthenticationError("OIDC JWKS document contains no signing keys")
        parsed: list[tuple[str | None, PyJWK]] = []
        for entry in raw_keys:
            if not isinstance(entry, Mapping):
                continue
            use = str(entry.get("use") or "").strip().lower()
            if use and use != "sig":
                continue
            try:
                jwk = PyJWK.from_dict(dict(entry))
            except Exception:
                continue
            kid = str(entry.get("kid")).strip() if entry.get("kid") is not None else None
            parsed.append((kid or None, jwk))
        if not parsed:
            raise OidcAuthenticationError("OIDC JWKS document contains no usable signing keys")
        return parsed

    def _fetch_json(self, url: str) -> dict[str, Any]:
        _validate_https_url(url, field_name="OIDC metadata URL", allow_insecure_http=self._allow_insecure_http)
        if self._http_client is not None:
            resp = self._http_client.get(url, headers={"Accept": "application/json"}, follow_redirects=False)
        else:
            with httpx.Client(timeout=10.0, follow_redirects=False) as client:
                resp = client.get(url, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise OidcAuthenticationError(f"OIDC metadata fetch failed with status {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict):
            raise OidcAuthenticationError("OIDC metadata response must be a JSON object")
        return data

    def get_discovery(self, *, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            if self._static_discovery is not None:
                return dict(self._static_discovery)
            if not force_refresh and self._discovery is not None and now < self._discovery_expires_at:
                return dict(self._discovery)

        url = f"{self._issuer.rstrip('/')}/.well-known/openid-configuration"
        doc = self._fetch_json(url)
        doc_issuer = str(doc.get("issuer") or "").strip()
        if not doc_issuer or doc_issuer != self._issuer:
            raise OidcAuthenticationError("OIDC discovery issuer mismatch")

        with self._lock:
            self._discovery = doc
            self._discovery_expires_at = self._clock() + self._cache_ttl
            return dict(doc)

    def _resolve_jwks_uri(self) -> str:
        if self._explicit_jwks_uri:
            return self._explicit_jwks_uri
        disc = self.get_discovery()
        uri = str(disc.get("jwks_uri") or "").strip()
        if not uri:
            raise OidcAuthenticationError("OIDC discovery metadata missing jwks_uri")
        return _validate_https_url(uri, field_name="jwks_uri", allow_insecure_http=self._allow_insecure_http)

    def _load_jwks(self, *, force: bool = False) -> list[tuple[str | None, PyJWK]]:
        with self._lock:
            now = self._clock()
            if self._static_jwks is not None:
                return list(self._jwks_keys)
            if not force and self._jwks_keys and now < self._jwks_expires_at:
                return list(self._jwks_keys)
            if force and (now - self._last_forced_refresh) < self._min_refresh_interval:
                return list(self._jwks_keys)

        jwks_uri = self._resolve_jwks_uri()
        doc = self._fetch_json(jwks_uri)
        parsed = self._parse_jwks(doc)
        with self._lock:
            now = self._clock()
            self._jwks_keys = parsed
            self._jwks_expires_at = now + self._cache_ttl
            if force:
                self._last_forced_refresh = now
            return list(parsed)

    def get_signing_key(self, kid: str | None) -> PyJWK:
        keys = self._load_jwks(force=False)
        found = self._match_key(keys, kid)
        if found is not None:
            return found

        # Key rotation fallback: attempt one rate-limited refresh for unknown kid.
        if self._static_jwks is None:
            refreshed = self._load_jwks(force=True)
            found = self._match_key(refreshed, kid)
            if found is not None:
                return found

        raise OidcAuthenticationError("Unable to find matching OIDC signing key")

    @staticmethod
    def _match_key(keys: list[tuple[str | None, PyJWK]], kid: str | None) -> PyJWK | None:
        if kid:
            for key_id, jwk in keys:
                if key_id == kid:
                    return jwk
            return None
        if len(keys) == 1:
            return keys[0][1]
        return None


class OidcAuthScopeProvider(LocalSingleTenantAuthProvider):
    """Enterprise OIDC `AuthScopeProvider` on vanilla PostgreSQL 16+ (zero Supabase)."""

    provider_id = "oidc"

    def __init__(
        self,
        config: OidcConfig,
        *,
        database_url: str | None = None,
        team_id: UUID | None = None,
        env: Mapping[str, str] | None = None,
        pool: ConnectionPool | None = None,
        discovery_document: Mapping[str, Any] | None = None,
        jwks_document: Mapping[str, Any] | None = None,
        http_client: httpx.Client | None = None,
        opaque_token_resolver: Callable[[str], ActorContext] | None = None,
        jwks_cache: OidcDiscoveryJwksCache | None = None,
    ) -> None:
        super().__init__(
            database_url=database_url,
            team_id=team_id,
            env=env,
            pool=pool,
        )
        self.config = config
        self._opaque_token_resolver = opaque_token_resolver
        self._jwks_cache = jwks_cache or OidcDiscoveryJwksCache(
            issuer=config.issuer,
            jwks_uri=config.jwks_uri,
            cache_ttl_seconds=config.jwks_cache_ttl_seconds,
            allow_insecure_http=config.allow_insecure_http,
            discovery_document=discovery_document,
            jwks_document=jwks_document,
            http_client=http_client,
        )

    @property
    def issuer(self) -> str:
        return self.config.issuer

    @property
    def jwks_cache(self) -> OidcDiscoveryJwksCache:
        return self._jwks_cache

    def set_opaque_token_resolver(self, resolver: Callable[[str], ActorContext] | None) -> None:
        self._opaque_token_resolver = resolver

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        database_url: str | None = None,
        team_id: UUID | None = None,
        pool: ConnectionPool | None = None,
        allow_insecure_http: bool = False,
        discovery_document: Mapping[str, Any] | None = None,
        jwks_document: Mapping[str, Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> OidcAuthScopeProvider:
        cfg = OidcConfig.from_env(env, allow_insecure_http=allow_insecure_http)
        return cls(
            cfg,
            database_url=database_url,
            team_id=team_id,
            env=env,
            pool=pool,
            discovery_document=discovery_document,
            jwks_document=jwks_document,
            http_client=http_client,
        )

    def resolve_team_id(self) -> UUID:
        if self._team_id is not None:
            return self._team_id
        raw_tid = (self._env.get("FORKOPS_TEAM_ID") or "").strip()
        return UUID(raw_tid) if raw_tid else DEFAULT_LOCAL_TEAM_ID

    def _extract_groups(self, claims: Mapping[str, Any]) -> tuple[str, ...]:
        groups: list[str] = []
        for claim_name in self.config.groups_claims:
            raw = claims.get(claim_name)
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, str):
                        val = item.strip()
                        if val and val not in groups:
                            groups.append(val)
            elif isinstance(raw, str):
                for item in raw.split(","):
                    val = item.strip()
                    if val and val not in groups:
                        groups.append(val)
        return tuple(groups)

    def check_email_domain(self, email: str) -> None:
        if not self.config.allowed_domains:
            return
        domain = email.rsplit("@", 1)[1].lower()
        if domain not in self.config.allowed_domains:
            raise OidcAuthenticationError("Email domain is not allowed for this ForkOps workspace")

    def resolve_role(self, *, email: str, groups: Sequence[str]) -> ActorRole:
        norm_email = email.strip().lower()
        group_set = {g.strip() for g in groups if isinstance(g, str) and g.strip()}
        if norm_email in self.config.admin_emails or bool(group_set & self.config.owner_groups):
            return "owner"
        if self.config.member_groups and bool(group_set & self.config.member_groups):
            return "member"
        return self.config.default_role

    def scopes_for_role(self, role: ActorRole, *, granted_scopes: Sequence[str] | None = None) -> tuple[str, ...]:
        if role != "owner":
            return MEMBER_SCOPES
        if not granted_scopes:
            return OWNER_SCOPES
        granted_set = {s.strip() for s in granted_scopes if isinstance(s, str) and s.strip()}
        if "mcp:tools" in granted_set:
            return OWNER_SCOPES
        filtered = tuple(s for s in OWNER_SCOPES if s in granted_set)
        return filtered or MEMBER_SCOPES

    def build_actor_from_verified(
        self,
        *,
        subject: str,
        email: str,
        groups: Sequence[str] = (),
        granted_scopes: Sequence[str] | None = None,
        row_scope: Mapping[str, str] | None = None,
    ) -> ActorContext:
        norm_email = _normalize_verified_email(email)
        self.check_email_domain(norm_email)
        role = self.resolve_role(email=norm_email, groups=groups)
        scopes = self.scopes_for_role(role, granted_scopes=granted_scopes)
        return ActorContext(
            team_id=self.resolve_team_id(),
            actor_role=role,
            actor_email=norm_email,
            actor_user_id=derive_oidc_user_id(issuer=self.config.issuer, subject=subject),
            scopes=scopes,
            row_scope=dict(row_scope or {}),
            permission_aware_sync=False,
            is_demo=False,
        )

    def validate_jwt(
        self,
        token: str,
        *,
        expected_nonce: str | None = None,
        expected_audiences: Sequence[str] | None = None,
    ) -> OidcIdentity:
        raw_token = token.strip()
        if not raw_token or raw_token.count(".") != 2:
            raise OidcAuthenticationError("Malformed JWT bearer token")

        try:
            header = jwt.get_unverified_header(raw_token)
        except InvalidTokenError as exc:
            raise OidcAuthenticationError("Invalid JWT header") from exc

        alg = str(header.get("alg") or "").strip()
        if alg not in ALLOWED_JWT_ALGORITHMS:
            raise OidcAuthenticationError("Disallowed JWT signing algorithm")

        kid = str(header.get("kid")).strip() if header.get("kid") is not None else None
        signing_key = self._jwks_cache.get_signing_key(kid)

        audiences = list(expected_audiences) if expected_audiences is not None else list(self.config.audiences)
        try:
            claims = jwt.decode(
                raw_token,
                key=signing_key.key,
                algorithms=[alg],
                audience=audiences,
                issuer=self.config.issuer,
                leeway=self.config.clock_skew_seconds,
                options={
                    "require": ["exp", "iss", "aud", "sub"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except InvalidTokenError as exc:
            raise OidcAuthenticationError("OIDC token validation failed") from exc

        if expected_nonce is not None:
            token_nonce = claims.get("nonce")
            if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
                raise OidcAuthenticationError("OIDC token nonce mismatch")

        subject = str(claims.get("sub") or "").strip()
        if not subject:
            raise OidcAuthenticationError("OIDC token missing sub claim")

        if claims.get("email_verified") is not True:
            raise OidcAuthenticationError("OIDC token requires email_verified=true")

        email = _normalize_verified_email(claims.get("email"))
        self.check_email_domain(email)

        groups = self._extract_groups(claims)
        role = self.resolve_role(email=email, groups=groups)
        scopes = self.scopes_for_role(role)
        return OidcIdentity(
            subject=subject,
            email=email,
            actor_role=role,
            actor_user_id=derive_oidc_user_id(issuer=self.config.issuer, subject=subject),
            groups=groups,
            scopes=scopes,
            row_scope={},
        )

    def resolve_actor(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        transport: Literal["stdio", "http"] = "stdio",
    ) -> ActorContext:
        if transport != "http" or not headers:
            raise OidcAuthenticationError("OIDC authentication requires an HTTP Authorization Bearer token")

        raw_auth = ""
        for k, v in headers.items():
            if k.lower() == "authorization":
                raw_auth = v
                break
        parts = raw_auth.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise OidcAuthenticationError("Missing or invalid Authorization Bearer header")

        token = parts[1].strip()
        if self._opaque_token_resolver is not None and token.startswith("fka_"):
            return self._opaque_token_resolver(token)

        try:
            identity = self.validate_jwt(token)
        except OidcAuthenticationError:
            event(
                _LOGGER,
                "oidc_auth_rejected",
                service="forkops-mcp",
                team_id=self.resolve_team_id(),
                status="error",
                error_category="oidc_invalid_token",
            )
            raise

        return ActorContext(
            team_id=self.resolve_team_id(),
            actor_role=identity.actor_role,
            actor_email=identity.email,
            actor_user_id=identity.actor_user_id,
            scopes=identity.scopes,
            row_scope=dict(identity.row_scope),
            permission_aware_sync=False,
            is_demo=False,
        )
