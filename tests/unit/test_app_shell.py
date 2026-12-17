"""Unit tests for the unified single SEP-1865 MCP App shell (PR 7)."""

from __future__ import annotations

import base64
import re
from hashlib import sha256

import pytest
from mcp.server.apps import APP_MIME_TYPE, Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from forkops_core.mcp import app_shell


def test_app_shell_bundle_budgets_and_dual_sha256_banner():
    app_bytes = len(app_shell.SCRIPT.encode("utf-8"))
    viz_bytes = len(app_shell.VIZ_SCRIPT.encode("utf-8"))
    assert app_bytes <= 468_000, f"forkops-app.js exceeded budget: {app_bytes}"
    assert viz_bytes <= 108_000, f"forkops-viz.js exceeded budget: {viz_bytes}"
    assert app_bytes + viz_bytes <= 568_000

    banner = re.match(
        r"^/\* forkops-inner-sha256:([A-Za-z0-9+/=]{43,44}) \*/"
        r"/\* forkops-viz-sha256:([A-Za-z0-9+/=]{43,44}) \*/",
        app_shell.SCRIPT,
    )
    assert banner is not None
    assert banner.group(1) == app_shell.BOOTSTRAP_HASH
    assert banner.group(2) == app_shell.VIZ_HASH

    computed_viz = base64.b64encode(sha256(app_shell.VIZ_SCRIPT.encode("utf-8")).digest()).decode("ascii")
    computed_app = base64.b64encode(sha256(app_shell.SCRIPT.encode("utf-8")).digest()).decode("ascii")
    assert computed_viz == app_shell.VIZ_HASH
    assert computed_app == app_shell.SCRIPT_HASH


def test_html_shell_csp_fonts_and_zero_retired_hooks():
    html = app_shell.html_shell()
    csp = app_shell.shell_csp()

    assert "default-src 'none'" in csp
    assert "connect-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "form-action 'none'" in csp
    assert "'unsafe-eval'" not in csp
    assert f"'sha256-{app_shell.SCRIPT_HASH}'" in csp
    assert f"'sha256-{app_shell.BOOTSTRAP_HASH}'" in csp
    assert f"'sha256-{app_shell.VIZ_HASH}'" in csp
    assert "'strict-dynamic'" in csp

    assert f'<meta http-equiv="Content-Security-Policy" content="{csp}">' in html
    assert "font-family:'Instrument Sans'" in html
    assert "font-family:'JetBrains Mono'" in html
    assert '<template id="forkops-wordmark">data:image/svg+xml,' in html
    assert '<script id="forkops-viz-src">' in html

    # Zero retired server-LLM, Google Sheets, legacy shell, or unsafe eval/network tokens.
    for forbidden in (
        "prompt_package_edit",
        "goals_worksheet_url",
        "get_goals_worksheet_url",
        "openGoalsSheet",
        "forkops:open_goals",
        "run_revenue_pulse",
        "allow-same-origin",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
    ):
        assert forbidden not in app_shell.SCRIPT, f"forkops-app.js must not contain {forbidden}"
        assert forbidden not in app_shell.VIZ_SCRIPT, f"forkops-viz.js must not contain {forbidden}"


def test_uri_format_and_mcp_server_registration_with_fallback_templates():
    assert re.fullmatch(r"ui://forkops/package-v2-[0-9a-f]{12}\.html", app_shell.URI)

    apps = Apps()
    app_shell.register_view(apps)
    server = MCPServer("forkops-test", extensions=[apps])
    app_shell.register_fallback_templates(server)

    # Verify canonical resource & both version-tolerant fallback templates are registered.
    resources = server._resource_manager.list_resources()
    templates = server._resource_manager.list_templates()
    assert any(str(r.uri) == app_shell.URI and r.mime_type == APP_MIME_TYPE for r in resources)

    template_uris = {t.uri_template for t in templates}
    assert app_shell.LEGACY_URI_TEMPLATE in template_uris
    assert app_shell.LEGACY_REVENUE_PULSE_URI_TEMPLATE in template_uris

    # Verify fallback template handlers accept valid 12-hex / "fallback" hashes and reject invalid ones.
    by_uri = {t.uri_template: t for t in templates}
    pkg_fn = by_uri[app_shell.LEGACY_URI_TEMPLATE].fn
    rp_fn = by_uri[app_shell.LEGACY_REVENUE_PULSE_URI_TEMPLATE].fn

    assert pkg_fn("0123456789ab") == app_shell.html_shell()
    assert pkg_fn("fallback") == app_shell.html_shell()
    assert rp_fn("abcdef012345") == app_shell.html_shell()
    assert rp_fn("fallback") == app_shell.html_shell()

    with pytest.raises(ResourceNotFoundError):
        pkg_fn("../etc/passwd")
    with pytest.raises(ResourceNotFoundError):
        rp_fn("not-valid-hash!")
