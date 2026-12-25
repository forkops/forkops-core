"""CLI entrypoint for `python -m forkops_core.mcp` / `forkops-mcp` (`stdio` or Streamable HTTP)."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import uvicorn

from forkops_core.auth import (
    OAuthProxyApp,
    OAuthProxyConfig,
    OidcAuthScopeProvider,
    parse_trusted_proxy_cidrs,
    parse_trusted_proxy_hops,
    resolve_auth_mode,
)
from forkops_core.auth.oauth_proxy import _parse_bool_env
from forkops_core.mcp.transport import (
    DEFAULT_REQUEST_RATE_LIMIT_MAX,
    CoreHttpMiddleware,
    create_http_app,
    run_stdio,
)
from forkops_core.observability import configure_logging


def resolve_http_resource(
    *,
    host: str,
    port: int,
    public_host: str | None = None,
    resource_url: str | None = None,
) -> tuple[str, str | None]:
    """Resolve canonical MCP resource URL and public_host for CLI / ALB deployments."""
    clean_public_host = (public_host or "").strip() or None
    clean_resource_url = (resource_url or "").strip() or None
    if clean_resource_url:
        return clean_resource_url, clean_public_host
    if clean_public_host:
        primary_host = clean_public_host.split(",", 1)[0].strip()
        return f"https://{primary_host}/mcp", clean_public_host
    return f"http://{host}:{port}/mcp", None


def load_bearer_token_from_env(env: Mapping[str, str] | None = None) -> str | None:
    """Load static HTTP bearer token strictly from env var or secret file (never CLI argv; F-06)."""
    environ = os.environ if env is None else env
    raw_token = (environ.get("FORKOPS_MCP_BEARER_TOKEN") or "").strip()
    if raw_token:
        return raw_token
    token_file = (environ.get("FORKOPS_MCP_BEARER_TOKEN_FILE") or "").strip()
    if not token_file:
        return None
    path = Path(token_file)
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"Failed to read FORKOPS_MCP_BEARER_TOKEN_FILE ({token_file}): {exc.strerror or exc}") from None
    if not content:
        raise ValueError(f"FORKOPS_MCP_BEARER_TOKEN_FILE ({token_file}) is empty.")
    return content


def build_http_app(
    *,
    demo: bool,
    host: str,
    port: int,
    bearer_token: str | None = None,
    public_host: str | None = None,
    resource_url: str | None = None,
    auth_mode: str | None = None,
    oauth_proxy: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> CoreHttpMiddleware:
    """Build the configured HTTP ASGI app (`demo`, `local`, `oidc`, or `oidc` + OAuth 2.1 DCR proxy)."""
    environ = os.environ if env is None else env
    resource, resolved_public_host = resolve_http_resource(
        host=host,
        port=port,
        public_host=public_host,
        resource_url=resource_url,
    )
    if demo:
        return create_http_app(
            demo=True,
            resource=resource,
            public_host=resolved_public_host,
        )

    trusted_hops = parse_trusted_proxy_hops(env=environ)
    trusted_cidrs = parse_trusted_proxy_cidrs(env=environ)
    raw_req_limit = (environ.get("FORKOPS_REQUEST_RATE_LIMIT_MAX") or "").strip()
    req_limit = int(raw_req_limit) if raw_req_limit else DEFAULT_REQUEST_RATE_LIMIT_MAX

    mode = resolve_auth_mode(environ, override=auth_mode)
    proxy_enabled = (
        oauth_proxy
        if oauth_proxy is not None
        else _parse_bool_env(environ.get("FORKOPS_MCP_OAUTH_PROXY"), default=False)
    )

    if mode == "oidc":
        oidc_provider = OidcAuthScopeProvider.from_env(environ)
        if proxy_enabled:
            proxy_config = OAuthProxyConfig.from_env(resource_url=resource, env=environ)
            proxy_app = OAuthProxyApp(oidc_provider=oidc_provider, config=proxy_config)
            return create_http_app(
                demo=False,
                auth_provider=oidc_provider,
                oauth_proxy=proxy_app,
                resource=resource,
                public_host=resolved_public_host,
                issuer=proxy_app.issuer,
                trusted_proxy_hops=trusted_hops,
                trusted_proxy_cidrs=trusted_cidrs,
                request_rate_limit_max=req_limit,
            )
        return create_http_app(
            demo=False,
            auth_provider=oidc_provider,
            resource=resource,
            public_host=resolved_public_host,
            issuer=oidc_provider.issuer,
            trusted_proxy_hops=trusted_hops,
            trusted_proxy_cidrs=trusted_cidrs,
            request_rate_limit_max=req_limit,
        )

    if proxy_enabled:
        raise ValueError("FORKOPS_MCP_OAUTH_PROXY=true requires FORKOPS_AUTH_MODE=oidc")

    resolved_bearer = bearer_token if bearer_token is not None else load_bearer_token_from_env(environ)
    return create_http_app(
        demo=False,
        bearer_token=resolved_bearer,
        resource=resource,
        public_host=resolved_public_host,
        trusted_proxy_hops=trusted_hops,
        trusted_proxy_cidrs=trusted_cidrs,
        request_rate_limit_max=req_limit,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="forkops-mcp",
        description="Run the ForkOps Core MCP server over stdio or Streamable HTTP.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run zero-auth, zero-Docker read-only FairHarbor demo mode.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default="stdio",
        help="Transport protocol (default: stdio).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8080, help="HTTP bind port (default: 8080).")
    parser.add_argument(
        "--public-host",
        default=os.environ.get("FORKOPS_PUBLIC_HOST"),
        help="Public hostname(s) behind reverse proxy/ALB, comma-separated (env: FORKOPS_PUBLIC_HOST).",
    )
    parser.add_argument(
        "--resource-url",
        default=os.environ.get("FORKOPS_MCP_RESOURCE_URL"),
        help="Canonical external MCP resource URL, e.g. https://mcp.example.com/mcp (env: FORKOPS_MCP_RESOURCE_URL).",
    )
    parser.add_argument(
        "--auth-mode",
        default=None,
        help="Authentication mode: 'local' (default) or 'oidc' (env: FORKOPS_AUTH_MODE).",
    )
    parser.add_argument(
        "--oauth-proxy",
        action="store_true",
        default=None,
        help="Enable built-in OAuth 2.1 DCR proxy in oidc mode (env: FORKOPS_MCP_OAUTH_PROXY=true).",
    )
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        run_stdio(demo=bool(args.demo))
        return 0

    configure_logging()
    app = build_http_app(
        demo=bool(args.demo),
        host=args.host,
        port=args.port,
        public_host=args.public_host,
        resource_url=args.resource_url,
        auth_mode=args.auth_mode,
        oauth_proxy=True if args.oauth_proxy else None,
    )
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
