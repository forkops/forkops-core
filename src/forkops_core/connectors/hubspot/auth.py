"""HubSpot `AuthAdapter` implementation for single-tenant self-hosted ForkOps Core."""

from __future__ import annotations

import os
from collections.abc import Mapping
from uuid import UUID


class HubSpotPrivateAppAuth:
    """Single-tenant HubSpot Private App read-only token adapter (`AuthAdapter`).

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
