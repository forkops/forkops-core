"""Streamable HTTP & `stdio` transport wrappers with fail-closed auth and public discovery."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider
from forkops_core.mcp.discovery import discovery_response
from forkops_core.mcp.health import HealthProbe
from forkops_core.mcp.server import actor_context_var, create_server
from forkops_core.protocols.auth import AuthScopeProvider
from forkops_core.protocols.goals import GoalsProvider
from forkops_core.protocols.notifications import NotificationChannelAdapter

_PUBLIC_HOST_RE = re.compile(r"^[a-zA-Z0-9.-]+$")
_FORBIDDEN_QUERY_TOKEN_KEYS = frozenset({"access_token", "token", "api_key"})


class AuthenticationError(PermissionError):
    """Raised by HTTP auth providers or bearer middleware when credentials are invalid/missing."""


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
        resource: str | None = None,
        issuer: str | None = None,
        metadata_url: str | None = None,
    ) -> None:
        self._app = mcp_app
        self._auth_provider = auth_provider
        self._health = health
        self._demo = demo
        self._bearer_digest = (
            hashlib.sha256(bearer_token.encode("utf-8")).digest()
            if isinstance(bearer_token, str) and bearer_token.strip()
            else None
        )
        self._allow_anonymous_local = allow_anonymous_local
        self._resource = resource
        self._issuer = issuer
        self._metadata_url = metadata_url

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

        # 2. Authenticate `/mcp` requests and bind ActorContext for the duration of the call.
        headers = _headers_dict(scope)
        query_keys = set(parse_qs((scope.get("query_string") or b"").decode("latin1")).keys())
        if _FORBIDDEN_QUERY_TOKEN_KEYS.intersection(query_keys):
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
                await _unauthorized_response(metadata_url=self._metadata_url)(scope, receive, send)
                return
            actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
        elif self._allow_anonymous_local:
            actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
        else:
            try:
                actor = self._auth_provider.resolve_actor(headers=headers, transport="http")
            except (AuthenticationError, PermissionError, ValueError):
                await _unauthorized_response(metadata_url=self._metadata_url)(scope, receive, send)
                return

        # Strip Authorization header before forwarding downstream.
        clean_scope = dict(
            scope,
            headers=[(k, v) for k, v in scope.get("headers", ()) if k.lower() != b"authorization"],
        )
        token = actor_context_var.set(actor)
        try:
            await self._app(clean_scope, receive, send)
        finally:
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
    resource: str | None = None,
    issuer: str | None = None,
    metadata_url: str | None = None,
    public_host: str | None = None,
    health: HealthProbe | None = None,
) -> CoreHttpMiddleware:
    """Create the hardened Streamable HTTP ASGI app for ForkOps Core or Cloud."""
    resolved_provider: AuthScopeProvider
    if auth_provider is not None:
        resolved_provider = auth_provider
    elif demo:
        resolved_provider = DemoMemoryAuthProvider()
    else:
        resolved_provider = LocalSingleTenantAuthProvider()

    # Fail closed if someone tries to expose non-demo HTTP with default local provider and no bearer token.
    if (
        not demo
        and resolved_provider.provider_id == "local_single_tenant"
        and not (isinstance(bearer_token, str) and bearer_token.strip())
        and not allow_anonymous_local
    ):
        raise ValueError(
            "HTTP MCP server requires either demo=True, a custom AuthScopeProvider, "
            "a non-empty bearer_token, or explicit allow_anonymous_local=True."
        )

    mcp_server = server or create_server(
        auth_provider=resolved_provider,
        goals_providers=goals_providers,
        notification_adapters=notification_adapters,
        on_refresh=on_refresh,
        demo=demo,
    )

    hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*", "testserver"]
    origins = ["http://localhost:*", "http://127.0.0.1:*", "http://[::1]:*"]
    resolved_host = public_host or (urlsplit(resource).hostname if resource else None)
    if resolved_host:
        if not _PUBLIC_HOST_RE.fullmatch(resolved_host):
            raise ValueError("public_host must be a valid hostname")
        hosts.extend([resolved_host, f"{resolved_host}:*"])
        origins.append(f"https://{resolved_host}")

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
        bearer_token=bearer_token,
        allow_anonymous_local=allow_anonymous_local,
        resource=resource,
        issuer=issuer,
        metadata_url=metadata_url,
    )


def run_stdio(
    *,
    auth_provider: AuthScopeProvider | None = None,
    demo: bool = False,
) -> None:
    """Run ForkOps Core MCP server over `stdio` (Claude Desktop / Claude Code / Cursor)."""
    server = create_server(auth_provider=auth_provider, demo=demo)
    server.run(transport="stdio")
