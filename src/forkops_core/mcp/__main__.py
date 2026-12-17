"""CLI entrypoint for `python -m forkops_core.mcp` / `forkops-mcp` (`stdio` or Streamable HTTP)."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from forkops_core.mcp.transport import create_http_app, run_stdio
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
        "--bearer-token",
        default=os.environ.get("FORKOPS_MCP_BEARER_TOKEN"),
        help="Bearer token for local single-tenant HTTP mode (env: FORKOPS_MCP_BEARER_TOKEN).",
    )
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        run_stdio(demo=bool(args.demo))
        return 0

    configure_logging()
    resource, public_host = resolve_http_resource(
        host=args.host,
        port=args.port,
        public_host=args.public_host,
        resource_url=args.resource_url,
    )
    app = create_http_app(
        demo=bool(args.demo),
        bearer_token=args.bearer_token,
        resource=resource,
        public_host=public_host,
    )
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
