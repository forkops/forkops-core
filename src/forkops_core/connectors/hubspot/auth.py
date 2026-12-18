"""HubSpot `AuthAdapter` & OAuth/Private App scope validation for ForkOps Core (F-10)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

_SCOPES_PATH = Path(__file__).resolve().with_name("scopes.json")

FORBIDDEN_SCOPE_SUBSTRINGS: tuple[str, ...] = (
    "contacts",
    "conversations",
    "transcripts",
    "sales-email",
    ".write",
    "automation",
    "oauth",
)


class HubSpotScopeError(PermissionError):
    """Raised when granted HubSpot OAuth scopes violate least-privilege or read-only policy."""


def load_hubspot_scopes() -> dict[str, Any]:
    """Load the canonical read-only HubSpot scope manifest (`scopes.json`)."""
    return json.loads(_SCOPES_PATH.read_text(encoding="utf-8"))


def validate_oauth_scopes(
    granted_scopes: Sequence[str],
    *,
    allow_legacy: bool = True,
) -> tuple[bool, list[str], list[str]]:
    """Validate OAuth granted scopes against `scopes.json` (F-10).

    Returns ``(ok, missing_required, disallowed_scopes)``.
    Any write scope or contact/conversation/transcript/sales-email scope is ALWAYS disallowed.
    """
    manifest = load_hubspot_scopes()
    required = {str(s).strip() for s in manifest.get("required") or () if str(s).strip()}
    optional = {str(s).strip() for s in manifest.get("optional") or () if str(s).strip()}
    legacy = (
        {str(s).strip() for s in manifest.get("accepted_legacy") or () if str(s).strip()}
        if allow_legacy
        else set()
    )
    allowed = required | optional | legacy
    granted = {str(s).strip() for s in granted_scopes if str(s).strip()}

    missing = sorted(required - granted)
    disallowed: list[str] = []
    for scope in sorted(granted):
        low = scope.lower()
        if any(bad in low for bad in FORBIDDEN_SCOPE_SUBSTRINGS) or scope not in allowed:
            disallowed.append(scope)
    return (not missing and not disallowed), missing, disallowed


def assert_valid_oauth_scopes(
    granted_scopes: Sequence[str],
    *,
    allow_legacy: bool = True,
) -> None:
    """Fail closed with `HubSpotScopeError` if OAuth scopes are missing required or hold disallowed scopes."""
    ok, missing, disallowed = validate_oauth_scopes(granted_scopes, allow_legacy=allow_legacy)
    if ok:
        return
    parts: list[str] = []
    if missing:
        parts.append(f"missing required scope(s): {', '.join(missing)}")
    if disallowed:
        parts.append(f"disallowed/non-minimal scope(s): {', '.join(disallowed)}")
    raise HubSpotScopeError("HubSpot OAuth scope validation failed (" + "; ".join(parts) + ").")


class HubSpotPrivateAppAuth:
    """Single-tenant HubSpot Private App read-only token adapter (`AuthAdapter`).

    Note: HubSpot does not provide a public scope-introspection endpoint for Private App
    tokens (`pat-...`). Scope minimization is configured in HubSpot Private App settings
    (granting only the read-only scopes listed in `scopes.json`) and enforced at runtime
    by `ReadOnlyHubSpot`'s fail-closed HTTP allowlist firewall.

    `forkops-cloud` injects its own `HubSpotOAuthAuth` implementing the exact same
    `AuthAdapter` protocol without modifying any Core sync or connector code.
    """

    auth_kind = "private_app"

    def __init__(
        self,
        *,
        access_token: str | None = None,
        portal_id: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._env = os.environ if env is None else env
        self._access_token = access_token
        self._portal_id = portal_id

    def _token(self) -> str:
        tok = (self._access_token or self._env.get("HUBSPOT_ACCESS_TOKEN") or "").strip()
        if not tok:
            raise ValueError("HUBSPOT_ACCESS_TOKEN is required for HubSpotPrivateAppAuth")
        return tok

    def authorization_headers(self, team_id: UUID) -> Mapping[str, str]:
        del team_id
        return {"Authorization": f"Bearer {self._token()}"}

    def portal_key(self, team_id: UUID) -> str | None:
        pid = (self._portal_id or self._env.get("HUBSPOT_PORTAL_ID") or "").strip()
        return pid or str(team_id)

    def refresh_if_needed(self, team_id: UUID) -> bool:
        del team_id
        return False
