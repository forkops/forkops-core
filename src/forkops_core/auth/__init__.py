"""Core `AuthScopeProvider` implementations: Local, Zero-Auth Demo, and Enterprise OIDC + OAuth 2.1 DCR Proxy."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

from .local import DemoReadOnlyAuthProvider, LocalSingleTenantAuthProvider
from .oauth_proxy import ClientRegistrationCapError, OAuthProxyApp, OAuthProxyConfig, OAuthProxyStore
from .oidc import OidcAuthenticationError, OidcAuthScopeProvider, OidcConfig, OidcIdentity
from .rate_limit import (
    SlidingWindowRateLimiter,
    extract_client_ip,
    parse_trusted_proxy_cidrs,
    parse_trusted_proxy_hops,
)

AuthMode = Literal["local", "oidc"]
VALID_AUTH_MODES: frozenset[str] = frozenset({"local", "oidc"})


def resolve_auth_mode(env: Mapping[str, str] | None = None, *, override: str | None = None) -> AuthMode:
    """Resolve `FORKOPS_AUTH_MODE` (`local` default or `oidc`), failing closed on unknown values."""
    environ = os.environ if env is None else env
    raw = override if override is not None else environ.get("FORKOPS_AUTH_MODE")
    mode = (raw or "local").strip().lower()
    if mode not in VALID_AUTH_MODES:
        raise ValueError(f"Unsupported FORKOPS_AUTH_MODE {mode!r}; expected 'local' or 'oidc'.")
    return mode  # type: ignore[return-value]


__all__ = [
    "AuthMode",
    "ClientRegistrationCapError",
    "DemoReadOnlyAuthProvider",
    "LocalSingleTenantAuthProvider",
    "OAuthProxyApp",
    "OAuthProxyConfig",
    "OAuthProxyStore",
    "OidcAuthScopeProvider",
    "OidcAuthenticationError",
    "OidcConfig",
    "OidcIdentity",
    "SlidingWindowRateLimiter",
    "VALID_AUTH_MODES",
    "extract_client_ip",
    "parse_trusted_proxy_cidrs",
    "parse_trusted_proxy_hops",
    "resolve_auth_mode",
]
