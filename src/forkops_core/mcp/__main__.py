"""CLI entrypoint for `python -m forkops_core.mcp` / `forkops-mcp` (`stdio` or Streamable HTTP)."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from forkops_core.mcp.transport import create_http_app, run_stdio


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
        "--bearer-token",
        default=os.environ.get("FORKOPS_MCP_BEARER_TOKEN"),
        help="Bearer token for local single-tenant HTTP mode (env: FORKOPS_MCP_BEARER_TOKEN).",
    )
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        run_stdio(demo=bool(args.demo))
        return 0

    app = create_http_app(
        demo=bool(args.demo),
        bearer_token=args.bearer_token,
        resource=f"http://{args.host}:{args.port}/mcp",
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
