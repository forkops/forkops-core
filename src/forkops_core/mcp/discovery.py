"""Public machine-readable agent discovery endpoints (`/.well-known/mcp.json`, `/llms.txt`, catalog).

Exposes zero tenant/workspace data — strictly public server metadata, universal
MCP capabilities, and all 4 Apache-2.0 official ForkOps packages.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import yaml
from starlette.responses import JSONResponse, PlainTextResponse, Response

from forkops_core import ABI_VERSION, __version__
from forkops_core.packages.registry import list_base_engines
from forkops_core.paths import builtin_packages_dir

PUBLIC_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Cache-Control": "public, max-age=300",
    "X-Content-Type-Options": "nosniff",
}

UNIVERSAL_MODEL_TOOLS: tuple[str, ...] = (
    "list_packages",
    "describe_package",
    "run_package",
    "run_workflow",
    "get_run",
    "query_workspace",
    "inspect_workspace",
    "fork_package",
    "patch_package",
    "diff_package",
    "publish_package",
    "discard_draft",
    "set_package_version",
    "rename_package",
    "customize_package",
    "get_goals",
    "set_goals",
    "get_workspace_profile",
    "save_workspace_profile",
    "manage_forecast",
    "manage_package_access",
)


@lru_cache(maxsize=1)
def official_packages_payload() -> list[dict[str, Any]]:
    """Build canonical public metadata for all 4 official ForkOps packages."""
    entries: list[dict[str, Any]] = []
    rp_manifest_path = builtin_packages_dir() / "revenue_pulse" / "forkops.yaml"
    rp_manifest: dict[str, Any] = {}
    if rp_manifest_path.is_file():
        rp_manifest = dict(yaml.safe_load(rp_manifest_path.read_text(encoding="utf-8")) or {})
    entries.append(
        {
            "name": "revenue_pulse",
            "version": str(rp_manifest.get("version") or "v1"),
            "citation": f"revenue_pulse@{rp_manifest.get('version') or 'v1'}",
            "title": str(rp_manifest.get("title") or "Revenue Pulse"),
            "summary": str(
                rp_manifest.get("summary")
                or "Executive revenue pacing, pipeline movement, Q+1 forward coverage, and win-rate diagnostics."
            ),
            "when_to_use": str(
                rp_manifest.get("when_to_use")
                or "Use for executive revenue reviews, quota pacing, What Moved bridges, and win/loss drivers."
            ),
            "category": "reporting",
            "execution_mode": str(rp_manifest.get("execution_mode") or "sync"),
            "forkable": True,
            "tool": "run_package",
        }
    )

    for engine in list_base_engines():
        entries.append(
            {
                "name": engine.name,
                "version": engine.version,
                "citation": engine.citation,
                "title": engine.title,
                "summary": engine.summary,
                "when_to_use": engine.when_to_use,
                "category": "analytical_engine",
                "execution_mode": engine.execution_mode,
                "forkable": True,
                "tool": "run_package",
                "config_schema": engine.config_schema,
                "outputs_schema": engine.outputs_schema,
                "default_scenarios": [
                    {
                        "id": s["id"],
                        "title": s["title"],
                        "description": s.get("description", ""),
                    }
                    for s in engine.default_scenarios
                ],
            }
        )
    return entries


def _base_url(resource: str | None) -> str:
    if resource:
        parsed = urlsplit(resource)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return "http://127.0.0.1:8080"


def _resource_path(resource: str | None) -> str:
    if resource:
        path = urlsplit(resource).path.rstrip("/")
        if path:
            return path
    return "/mcp"


def build_protected_resource_metadata(
    *,
    resource: str | None = None,
    issuer: str | None = None,
    scopes_supported: tuple[str, ...] = ("mcp:tools", "packages:run", "packages:draft", "packages:publish"),
) -> dict[str, Any]:
    """Build RFC 9728 OAuth 2.0 Protected Resource Metadata for the MCP endpoint."""
    base = _base_url(resource)
    endpoint = resource or f"{base}/mcp"
    payload: dict[str, Any] = {
        "resource": endpoint,
        "resource_name": "ForkOps Core",
        "resource_documentation": f"{base}/llms.txt",
        "bearer_methods_supported": ["header"],
        "scopes_supported": list(scopes_supported),
    }
    if issuer:
        payload["authorization_servers"] = [issuer]
    return payload


def build_mcp_server_card(
    *,
    resource: str | None = None,
    issuer: str | None = None,
    demo: bool = False,
    scopes_supported: tuple[str, ...] = ("mcp:tools", "packages:run", "packages:draft", "packages:publish"),
) -> dict[str, Any]:
    base = _base_url(resource)
    endpoint = resource or f"{base}/mcp"
    prm_path = f"/.well-known/oauth-protected-resource{_resource_path(endpoint)}"
    packages = official_packages_payload()
    auth_block: dict[str, Any]
    if demo:
        auth_block = {"type": "none", "mode": "demo_readonly"}
    elif issuer:
        auth_block = {
            "type": "oauth2",
            "protected_resource_metadata": f"{base}{prm_path}",
            "authorization_servers": [issuer],
            "scopes_supported": list(scopes_supported),
        }
    else:
        auth_block = {
            "type": "bearer",
            "protected_resource_metadata": f"{base}{prm_path}",
            "scopes_supported": list(scopes_supported),
        }

    return {
        "schema_version": "2026-01",
        "name": "ForkOps Core",
        "version": __version__,
        "core_abi": ABI_VERSION,
        "title": "ForkOps — Open-Source, Agent-First Governed RevOps & GTM Engine",
        "description": (
            "Read-only CRM analytics, 4 official forkable GTM packages (Revenue Pulse, Pipeline Forecast, "
            "Human Forecast, Weekly Forecast Call), governed SQL, "
            "versioned workflows, and unified SEP-1865 MCP Apps."
        ),
        "license": "Apache-2.0",
        "mcp_endpoint": endpoint,
        "transport": "streamable-http",
        "authentication": auth_block,
        "capabilities": {
            "universal_tools": list(UNIVERSAL_MODEL_TOOLS),
            "headless_mode": "run_package(include_ui=false)",
            "authoring_guide_resource": "forkops://harness/authoring-guide",
            "contract_resource_template": "forkops://packages/{package}/contract",
            "packages_catalog_url": f"{base}/.well-known/forkops-packages.json",
            "llms_txt_url": f"{base}/llms.txt",
        },
        "official_packages": [
            {
                "name": p["name"],
                "version": p["version"],
                "citation": p["citation"],
                "title": p["title"],
                "summary": p["summary"],
                "tool": p["tool"],
            }
            for p in packages
        ],
    }


def build_packages_catalog() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "core_abi": ABI_VERSION,
        "packages": official_packages_payload(),
    }


def build_llms_txt(*, resource: str | None = None, demo: bool = False) -> str:
    base = _base_url(resource)
    endpoint = resource or f"{base}/mcp"
    lines = [
        "# ForkOps Core",
        "",
        "> Open-source (Apache-2.0), agent-first governed GTM & RevOps engine over read-only CRM data.",
        f"- MCP Endpoint: {endpoint}",
        f"- Core ABI: {ABI_VERSION}",
        f"- Mode: {'zero-auth read-only demo (FairHarbor)' if demo else 'standard'}",
        f"- Server Card: {base}/.well-known/mcp.json",
        f"- Packages Catalog: {base}/.well-known/forkops-packages.json",
        "",
        "## Official Packages (all executed via universal `run_package`)",
    ]
    for pkg in official_packages_payload():
        lines.append(f"- `{pkg['citation']}` ({pkg['title']}): {pkg['summary']}")
    lines.extend(
        [
            "",
            "## Agent Harness & Authoring",
            "- Read `forkops://harness/authoring-guide` and call `inspect_workspace` before writing SQL or patching packages.",
            "- Pass `include_ui=false` to `run_package` for compact headless JSON outputs.",
            "- Manage dimensional goals with `get_goals` / `set_goals` (unified `forkops_query.v_goals`).",
        ]
    )
    return "\n".join(lines) + "\n"


def discovery_response(
    path: str,
    *,
    method: str = "GET",
    resource: str | None = None,
    issuer: str | None = None,
    demo: bool = False,
) -> Response | None:
    """Return a Starlette Response for public discovery paths, or `None` if unmatched."""
    prm_paths = {
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
        f"/.well-known/oauth-protected-resource{_resource_path(resource)}",
    }
    is_prm = not demo and path in prm_paths
    if not is_prm and path not in {"/.well-known/mcp.json", "/.well-known/forkops-packages.json", "/llms.txt"}:
        return None
    if method == "OPTIONS":
        return Response(status_code=204, headers=PUBLIC_HEADERS)
    if method not in {"GET", "HEAD"}:
        return Response(status_code=405, headers={"Allow": "GET, HEAD, OPTIONS"})

    if is_prm:
        return JSONResponse(
            build_protected_resource_metadata(resource=resource, issuer=issuer),
            headers=PUBLIC_HEADERS,
        )
    if path == "/.well-known/mcp.json":
        return JSONResponse(
            build_mcp_server_card(resource=resource, issuer=issuer, demo=demo),
            headers=PUBLIC_HEADERS,
        )
    if path == "/.well-known/forkops-packages.json":
        return JSONResponse(build_packages_catalog(), headers=PUBLIC_HEADERS)
    return PlainTextResponse(
        build_llms_txt(resource=resource, demo=demo),
        headers=PUBLIC_HEADERS,
    )
