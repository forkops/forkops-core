"""Streamable HTTP & `stdio` transport wrappers with fail-closed auth and public discovery."""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider
from forkops_core.mcp.discovery import _base_url, _resource_path, discovery_response
from forkops_core.mcp.executor import transport_mode_var
from forkops_core.mcp.health import HealthProbe
from forkops_core.mcp.server import actor_context_var, create_server
from forkops_core.protocols.auth import AuthScopeProvider
from forkops_core.protocols.goals import GoalsProvider
from forkops_core.protocols.notifications import NotificationChannelAdapter

_PUBLIC_HOST_RE = re.compile(r"^[a-zA-Z0-9.-]+$")
_FORBIDDEN_QUERY_TOKEN_KEYS = frozenset({"access_token", "token", "api_key"})

MIN_BEARER_TOKEN_LENGTH = 32
_PLACEHOLDER_BEARER_TOKENS = frozenset({
    "change-me",
    "change-me-before-exposing",
    "changeme",
    "replace-me",
    "your-token-here",
    "your-secret-token",
    "secret",
    "token",
    "password",
    "default",
    "example",
    "test",
    "dev",
    "placeholder",
})
_PLACEHOLDER_BEARER_PREFIXES = (
    "change-me",
    "changeme",
    "replace-me",
    "your-",
    "placeholder",
)


class AuthenticationError(PermissionError):
    """Raised by HTTP auth providers or bearer middleware when credentials are invalid/missing."""


def validate_bearer_token(bearer_token: str | None, *, allow_weak: bool = False) -> str:
    """Validate and normalize a static HTTP bearer token, rejecting weak or placeholder values."""
    if not isinstance(bearer_token, str) or not bearer_token.strip():
        raise ValueError("bearer_token must be a non-empty string")
    token = bearer_token.strip()
    if allow_weak:
        return token
    lowered = token.lower()
    if lowered in _PLACEHOLDER_BEARER_TOKENS or any(
        lowered.startswith(prefix) for prefix in _PLACEHOLDER_BEARER_PREFIXES
    ):
        raise ValueError(
            "FORKOPS_MCP_BEARER_TOKEN must not use a placeholder value; "
            "generate a strong secret (e.g. `openssl rand -hex 32`)."
        )
    if len(token) < MIN_BEARER_TOKEN_LENGTH:
        raise ValueError(
            f"FORKOPS_MCP_BEARER_TOKEN must be at least {MIN_BEARER_TOKEN_LENGTH} characters long "
            "(generate a strong secret with `openssl rand -hex 32`)."
        )
    return token


def _parse_public_hosts(public_host: str | None) -> list[str]:
    if public_host is None:
        return []
    raw = public_host.strip()
    if not raw:
        return []
    parsed_hosts: list[str] = []
    for part in raw.split(","):
        host = part.strip()
        if not host or not _PUBLIC_HOST_RE.fullmatch(host):
            raise ValueError("public_host must be a valid hostname")
        if host not in parsed_hosts:
            parsed_hosts.append(host)
    return parsed_hosts


def _append_unique(items: list[str], *values: str) -> None:
    for val in values:
        if val not in items:
            items.append(val)


DEFAULT_AUTH_RATE_LIMIT_MAX_FAILURES = 20
DEFAULT_AUTH_RATE_LIMIT_WINDOW_SECONDS = 60.0
DEFAULT_AUTH_RATE_LIMIT_MAX_TRACKED_IPS = 4096


class _AuthFailureRateLimiter:
    """In-memory per-IP sliding-window throttle on repeated HTTP 401 failures (F-06)."""

    def __init__(
        self,
        *,
        max_failures: int = DEFAULT_AUTH_RATE_LIMIT_MAX_FAILURES,
        window_seconds: float = DEFAULT_AUTH_RATE_LIMIT_WINDOW_SECONDS,
        max_tracked_ips: int = DEFAULT_AUTH_RATE_LIMIT_MAX_TRACKED_IPS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max(0, int(max_failures))
        self._window_seconds = max(1.0, float(window_seconds))
        self._max_tracked_ips = max(64, int(max_tracked_ips))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _prune_ip_locked(self, ip: str, now: float) -> deque[float] | None:
        dq = self._failures.get(ip)
        if dq is None:
            return None
        cutoff = now - self._window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._failures.pop(ip, None)
            return None
        return dq

    def retry_after_seconds(self, ip: str) -> int | None:
        """Return Retry-After seconds if `ip` is currently rate-limited, else None."""
        if self._max_failures <= 0:
            return None
        now = float(self._clock())
        with self._lock:
            dq = self._prune_ip_locked(ip, now)
            if dq is None or len(dq) < self._max_failures:
                return None
            wait = max(1, int(self._window_seconds - (now - dq[0])) + 1)
            return wait

    def record_failure(self, ip: str) -> None:
        if self._max_failures <= 0:
            return
        now = float(self._clock())
        with self._lock:
            dq = self._prune_ip_locked(ip, now)
            if dq is None:
                if len(self._failures) >= self._max_tracked_ips:
                    # Evict oldest tracked bucket to cap memory strictly.
                    oldest_ip = min(self._failures, key=lambda k: self._failures[k][-1] if self._failures[k] else 0.0)
                    self._failures.pop(oldest_ip, None)
                dq = deque()
                self._failures[ip] = dq
            dq.append(now)


def _client_ip(scope: Mapping[str, Any]) -> str:
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client and client[0]:
        return str(client[0]).strip()
    return "unknown"


def _rate_limited_response(retry_after: int) -> JSONResponse:
    return JSONResponse(
        {"error": "Too Many Requests"},
        status_code=429,
        headers={
            "Retry-After": str(max(1, int(retry_after))),
            "Cache-Control": "no-store",
        },
    )


def _unauthorized_response(*, metadata_url: str | None = None, scope: str = "mcp:tools") -> JSONResponse:
    challenge = 'Bearer realm="ForkOps"'
    if metadata_url:
        challenge += f', resource_metadata="{metadata_url}", scope="{scope}"'
    return JSONResponse(
        {"error": "Unauthorized"},
        status_code=401,
        headers={
            "WWW-Authenticate": challenge,
            "Cache-Control": "no-store",
        },
    )


def _headers_dict(scope: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_k, raw_v in scope.get("headers") or ():
        key = raw_k.decode("latin1").lower()
        val = raw_v.decode("latin1")
        out[key] = val
    return out


class CoreHttpMiddleware:
    """ASGI wrapper combining public health/discovery endpoints with fail-closed `/mcp` auth."""

    def __init__(
        self,
        mcp_app: Any,
        *,
        auth_provider: AuthScopeProvider,
        health: HealthProbe,
        demo: bool = False,
        bearer_token: str | None = None,
        allow_anonymous_local: bool = False,
        allow_weak_bearer_token: bool = False,
        resource: str | None = None,
        issuer: str | None = None,
        metadata_url: str | None = None,
        oauth_proxy: Any | None = None,
        auth_rate_limit_max_failures: int = DEFAULT_AUTH_RATE_LIMIT_MAX_FAILURES,
        auth_rate_limit_window_seconds: float = DEFAULT_AUTH_RATE_LIMIT_WINDOW_SECONDS,
    ) -> None:
        if demo and getattr(auth_provider, "provider_id", None) != "demo_memory":
            raise ValueError("Cannot combine demo=True with a non-demo auth_provider (fail-closed).")
        self._app = mcp_app
        self._auth_provider = auth_provider
        self._health = health
        self._demo = demo
        normalized_bearer: str | None = None
        if isinstance(bearer_token, str) and bearer_token.strip():
            normalized_bearer = (
                bearer_token.strip()
                if demo
                else validate_bearer_token(bearer_token, allow_weak=allow_weak_bearer_token)
            )
        self._bearer_digest = (
            hashlib.sha256(normalized_bearer.encode("utf-8")).digest()
            if normalized_bearer is not None
            else None
        )
        self._allow_anonymous_local = allow_anonymous_local
        self._resource = resource
        self._issuer = issuer
        self._metadata_url = metadata_url
        self._oauth_proxy = oauth_proxy
        self._auth_limiter = _AuthFailureRateLimiter(
            max_failures=auth_rate_limit_max_failures,
            window_seconds=auth_rate_limit_window_seconds,
        )

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()

        # 1. Public unauthenticated health & discovery endpoints (zero tenant data).
        if path == "/healthz":
            await self._health.healthz()(scope, receive, send)
            return
        if path == "/readyz":
            await self._health.readyz()(scope, receive, send)
            return
        disc = discovery_response(
            path,
            method=method,
            resource=self._resource,
            issuer=self._issuer,
            demo=self._demo,
        )
        if disc is not None:
            await disc(scope, receive, send)
            return

        # 1b. Optional built-in OAuth 2.1 DCR proxy routes (`/.well-known/oauth-authorization-server`, `/oauth/*`).
        if self._oauth_proxy is not None and self._oauth_proxy.matches_path(path):
            await self._oauth_proxy(scope, receive, send)
            return

        # 2. Authenticate `/mcp` requests and bind ActorContext for the duration of the call.
        client_ip = _client_ip(scope)
        if not self._demo:
            retry_after = self._auth_limiter.retry_after_seconds(client_ip)
            if retry_after is not None:
                await _rate_limited_response(retry_after)(scope, receive, send)
                return

        headers = _headers_dict(scope)
        query_keys = set(parse_qs((scope.get("query_string") or b"").decode("latin1")).keys())
        if _FORBIDDEN_QUERY_TOKEN_KEYS.intersection(query_keys):
            if not self._demo:
                self._auth_limiter.record_failure(client_ip)
            await _unauthorized_response(metadata_url=self._metadata_url)(scope, receive, send)
            return

        if self._demo:
            actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
        elif self._bearer_digest is not None:
            raw_auth = headers.get("authorization", "")
            parts = raw_auth.split(" ", 1)
            if (
                len(parts) != 2
                or parts[0].lower() != "bearer"
                or not hmac.compare_digest(
                    hashlib.sha256(parts[1].strip().encode("utf-8")).digest(),
                    self._bearer_digest,
                )
            ):
                self._auth_limiter.record_failure(client_ip)
                await _unauthorized_response(metadata_url=self._metadata_url)(scope, receive, send)
                return
            actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
        elif self._allow_anonymous_local:
            actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
        else:
            try:
                actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
            except (AuthenticationError, PermissionError, ValueError):
                self._auth_limiter.record_failure(client_ip)
                await _unauthorized_response(metadata_url=self._metadata_url)(scope, receive, send)
                return

        # Strip Authorization header before forwarding downstream.
        clean_scope = dict(
            scope,
            headers=[(k, v) for k, v in scope.get("headers", ()) if k.lower() != b"authorization"],
        )
        token = actor_context_var.set(actor)
        transport_token = transport_mode_var.set("http")
        try:
            await self._app(clean_scope, receive, send)
        finally:
            transport_mode_var.reset(transport_token)
            actor_context_var.reset(token)


def create_http_app(
    *,
    server: MCPServer | None = None,
    auth_provider: AuthScopeProvider | None = None,
    goals_providers: Sequence[GoalsProvider] | None = None,
    notification_adapters: Mapping[str, NotificationChannelAdapter] | None = None,
    on_refresh: Callable[..., Mapping[str, Any]] | None = None,
    demo: bool = False,
    bearer_token: str | None = None,
    allow_anonymous_local: bool = False,
    allow_weak_bearer_token: bool = False,
    resource: str | None = None,
    issuer: str | None = None,
    metadata_url: str | None = None,
    public_host: str | None = None,
    health: HealthProbe | None = None,
    oauth_proxy: Any | None = None,
    auth_rate_limit_max_failures: int = DEFAULT_AUTH_RATE_LIMIT_MAX_FAILURES,
    auth_rate_limit_window_seconds: float = DEFAULT_AUTH_RATE_LIMIT_WINDOW_SECONDS,
) -> CoreHttpMiddleware:
    """Create the hardened Streamable HTTP ASGI app for ForkOps Core or Cloud."""
    if demo and auth_provider is not None and getattr(auth_provider, "provider_id", None) != "demo_memory":
        raise ValueError("Cannot combine demo=True with a non-demo auth_provider (fail-closed).")
    resolved_provider: AuthScopeProvider
    if auth_provider is not None:
        resolved_provider = auth_provider
    elif demo:
        resolved_provider = DemoMemoryAuthProvider()
    else:
        resolved_provider = LocalSingleTenantAuthProvider()

    validated_bearer: str | None = None
    has_bearer = isinstance(bearer_token, str) and bool(bearer_token.strip())

    # Fail closed if someone tries to expose non-demo HTTP with default local provider and no bearer token.
    if (
        not demo
        and resolved_provider.provider_id == "local_single_tenant"
        and not has_bearer
        and not allow_anonymous_local
    ):
        raise ValueError(
            "HTTP MCP server requires either demo=True, a custom AuthScopeProvider, "
            "a non-empty bearer_token, or explicit allow_anonymous_local=True."
        )

    if not demo and has_bearer:
        validated_bearer = validate_bearer_token(bearer_token, allow_weak=allow_weak_bearer_token)
    elif has_bearer:
        validated_bearer = str(bearer_token).strip()

    mcp_server = server or create_server(
        auth_provider=resolved_provider,
        goals_providers=goals_providers,
        notification_adapters=notification_adapters,
        on_refresh=on_refresh,
        demo=demo,
    )

    public_hosts = _parse_public_hosts(public_host)
    resolved_resource = resource.strip() if isinstance(resource, str) and resource.strip() else None
    if resolved_resource is None and public_hosts:
        resolved_resource = f"https://{public_hosts[0]}/mcp"

    hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*", "testserver"]
    origins = ["http://localhost:*", "http://127.0.0.1:*", "http://[::1]:*"]

    for host in public_hosts:
        _append_unique(hosts, host, f"{host}:*")
        _append_unique(origins, f"https://{host}", f"https://{host}:*")

    if resolved_resource:
        parsed_res = urlsplit(resolved_resource)
        res_host = parsed_res.hostname
        if parsed_res.scheme not in {"http", "https"} or not res_host:
            raise ValueError("resource must be a valid http(s) URL with a valid hostname")
        if res_host != "::1":
            if not _PUBLIC_HOST_RE.fullmatch(res_host):
                raise ValueError("public_host must be a valid hostname")
            _append_unique(hosts, res_host, f"{res_host}:*")
            _append_unique(origins, f"https://{res_host}", f"https://{res_host}:*")
            if parsed_res.scheme == "http":
                _append_unique(origins, f"http://{res_host}", f"http://{res_host}:*")

    resolved_issuer = issuer
    if resolved_issuer is None and oauth_proxy is not None:
        resolved_issuer = oauth_proxy.issuer

    resolved_metadata_url = metadata_url
    if resolved_metadata_url is None and resolved_issuer and not demo:
        base = _base_url(resolved_resource)
        resolved_metadata_url = f"{base}/.well-known/oauth-protected-resource{_resource_path(resolved_resource)}"

    starlette_app = mcp_server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        max_request_body_size=1024 * 1024,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=origins,
        ),
    )

    probe = health or HealthProbe(demo=demo)
    return CoreHttpMiddleware(
        starlette_app,
        auth_provider=resolved_provider,
        health=probe,
        demo=demo,
        bearer_token=validated_bearer,
        allow_anonymous_local=allow_anonymous_local,
        allow_weak_bearer_token=allow_weak_bearer_token,
        resource=resolved_resource,
        issuer=resolved_issuer,
        metadata_url=resolved_metadata_url,
        oauth_proxy=oauth_proxy,
        auth_rate_limit_max_failures=auth_rate_limit_max_failures,
        auth_rate_limit_window_seconds=auth_rate_limit_window_seconds,
    )


def run_stdio(
    *,
    auth_provider: AuthScopeProvider | None = None,
    demo: bool = False,
) -> None:
    """Run ForkOps Core MCP server over `stdio` (Claude Desktop / Claude Code / Cursor)."""
    server = create_server(auth_provider=auth_provider, demo=demo)
    server.run(transport="stdio")
