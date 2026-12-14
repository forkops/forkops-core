"""Unified single Trusted-Frame SEP-1865 MCP App shell for ForkOps Core.

Loads the zero-dependency built UI bundle (`ui/dist/forkops-*` in dev,
`forkops_core/_ui_assets/forkops-*` in wheels) and bundled OFL WOFF2 fonts
(`src/forkops_core/fonts/`), verifies the dual SHA-256 bootstrap + shared-viz
banner on import, and serves strict `connect-src 'none'` HTML resources with
version-tolerant fallback templates for both `package-v2-*` and retired
`revenue-pulse-v2-*` resource URIs.
"""

from __future__ import annotations

import base64
import re
from hashlib import sha256
from typing import Any

from mcp.server.apps import APP_MIME_TYPE, Apps, ResourceCsp, ResourcePermissions
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from forkops_core.paths import fonts_dir, ui_assets_dir

ASSETS = ui_assets_dir()
FONTS = fonts_dir()

VIZ_SCRIPT = (ASSETS / "forkops-viz.js").read_text(encoding="utf-8")
SCRIPT = (ASSETS / "forkops-app.js").read_text(encoding="utf-8")
DS_STYLE = (ASSETS / "forkops-ds.css").read_text(encoding="utf-8")
VIZ_STYLE = (ASSETS / "forkops-viz.css").read_text(encoding="utf-8")
STYLE = (ASSETS / "forkops.css").read_text(encoding="utf-8")
INNER_STYLE = (ASSETS / "forkops-inner.css").read_text(encoding="utf-8")
WORDMARK_URI = (ASSETS / "forkops-wordmark.txt").read_text(encoding="utf-8")

FONT_SANS = base64.b64encode((FONTS / "InstrumentSans-Variable.woff2").read_bytes()).decode("ascii")
FONT_MONO = base64.b64encode((FONTS / "JetBrainsMono-App.woff2").read_bytes()).decode("ascii")
FONT = FONT_SANS

_BOOTSTRAP_HASH_RE = re.compile(
    r"^/\* forkops-inner-sha256:([A-Za-z0-9+/=]{43,44}) \*/"
    r"/\* forkops-viz-sha256:([A-Za-z0-9+/=]{43,44}) \*/"
)
_bootstrap_match = _BOOTSTRAP_HASH_RE.match(SCRIPT)
if not _bootstrap_match:
    raise RuntimeError(
        "forkops-app.js is missing its pinned forkops-inner-sha256 / forkops-viz-sha256 banner"
    )

BOOTSTRAP_HASH = _bootstrap_match.group(1)
_VIZ_BANNER_HASH = _bootstrap_match.group(2)
VIZ_HASH = base64.b64encode(sha256(VIZ_SCRIPT.encode("utf-8")).digest()).decode("ascii")
if VIZ_HASH != _VIZ_BANNER_HASH:
    raise RuntimeError("forkops-viz.js SHA-256 does not match pinned banner in forkops-app.js")
SCRIPT_HASH = base64.b64encode(sha256(SCRIPT.encode("utf-8")).digest()).decode("ascii")

ASSET_HASH = sha256(
    (
        VIZ_SCRIPT
        + SCRIPT
        + DS_STYLE
        + VIZ_STYLE
        + STYLE
        + INNER_STYLE
        + WORDMARK_URI
        + FONT_SANS
        + FONT_MONO
    ).encode("utf-8")
).hexdigest()[:12]

URI = f"ui://forkops/package-v2-{ASSET_HASH}.html"
LEGACY_URI_TEMPLATE = "ui://forkops/package-v2-{asset_hash}.html"
LEGACY_REVENUE_PULSE_URI_TEMPLATE = "ui://forkops/revenue-pulse-v2-{asset_hash}.html"
_ASSET_HASH_RE = re.compile(r"^(?:[0-9a-f]{12}|fallback)$")

_FALLBACK_UI_META: dict[str, Any] = {
    "ui": {
        "csp": {"connectDomains": [], "resourceDomains": []},
        "permissions": {"clipboardWrite": {}},
        "prefersBorder": True,
    }
}


def font_css() -> str:
    """Return inline base64 `@font-face` declarations for the bundled OFL typefaces."""
    return (
        "@font-face{font-family:'Instrument Sans';src:url(data:font/woff2;base64,"
        + FONT_SANS
        + ') format("woff2");font-weight:400 700;font-style:normal;font-display:swap}'
        "@font-face{font-family:'JetBrains Mono';src:url(data:font/woff2;base64,"
        + FONT_MONO
        + ') format("woff2");font-weight:400 500;font-style:normal;font-display:swap}'
    )


def shell_csp() -> str:
    """Strict outer-shell CSP pinning reviewed outer, shared-viz, and inner bootstrap hashes."""
    return (
        "default-src 'none'; connect-src 'none'; "
        f"script-src 'sha256-{SCRIPT_HASH}' 'sha256-{BOOTSTRAP_HASH}' 'strict-dynamic' 'sha256-{VIZ_HASH}'; "
        "style-src 'unsafe-inline'; font-src data:; img-src data:; "
        "frame-src 'self' about:; base-uri 'none'; form-action 'none'"
    )


def html_shell() -> str:
    """Build the single self-contained SEP-1865 MCP App HTML document."""
    csp = shell_csp()
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
        '<style id="forkops-font">' + font_css() + "</style>"
        '<style id="forkops-ds">' + DS_STYLE + "</style>"
        '<style id="forkops-viz-css">' + VIZ_STYLE + "</style>"
        "<style>" + STYLE + "</style>"
        '<template id="forkops-inner-css">' + INNER_STYLE + "</template>"
        '<template id="forkops-wordmark">' + WORDMARK_URI + "</template>"
        '</head><body class="fo"><main>'
        '<p id="status" role="status">Loading package view…</p>'
        '<div id="package-root" hidden></div>'
        '</main><script id="forkops-viz-src">' + VIZ_SCRIPT + "</script>"
        "<script>" + SCRIPT + "</script></body></html>"
    )


def register_view(apps: Apps) -> None:
    """Register the canonical content-hashed unified MCP App HTML resource."""
    apps.add_html_resource(
        URI,
        html_shell(),
        title="ForkOps Package View",
        description="Unified Trusted-Frame sandboxed MCP App over governed ForkOps RevOps packages.",
        csp=ResourceCsp(connect_domains=[], resource_domains=[]),
        permissions=ResourcePermissions(clipboard_write={}),
        prefers_border=True,
    )


def register_fallback_templates(server: Any) -> None:
    """Serve the unified shell for older content-hashed `package-v2-*` and `revenue-pulse-v2-*` URIs."""

    @server.resource(
        LEGACY_URI_TEMPLATE,
        name="package_v2_legacy_view",
        title="ForkOps Package View",
        description="Version-tolerant Trusted-Frame sandboxed view for historical chats and cached connectors.",
        mime_type=APP_MIME_TYPE,
        meta=_FALLBACK_UI_META,
    )
    def legacy_package_v2_shell(asset_hash: str) -> str:
        if not _ASSET_HASH_RE.fullmatch(asset_hash):
            raise ResourceNotFoundError(f"Unknown resource: ui://forkops/package-v2-{asset_hash}.html")
        return html_shell()

    @server.resource(
        LEGACY_REVENUE_PULSE_URI_TEMPLATE,
        name="revenue_pulse_legacy_view",
        title="ForkOps Package View",
        description="Version-tolerant alias routing historical Revenue Pulse view URIs to the unified ForkOps shell.",
        mime_type=APP_MIME_TYPE,
        meta=_FALLBACK_UI_META,
    )
    def legacy_revenue_pulse_shell(asset_hash: str) -> str:
        if not _ASSET_HASH_RE.fullmatch(asset_hash):
            raise ResourceNotFoundError(f"Unknown resource: ui://forkops/revenue-pulse-v2-{asset_hash}.html")
        return html_shell()


# Backwards-compatible alias matching reference server wiring.
register_fallback_template = register_fallback_templates
