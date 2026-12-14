"""Allowlisted structured JSON logs that never emit raw provider errors, secrets, or PII."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

_HUBSPOT_API_VERSION = "2026-09"
_SYNC_OBJECTS = ("deals", "companies", "products", "line_items", "quotes", "forecasts")
_ASSOC_PAIRS = (
    ("deals", "companies"),
    ("deals", "line_items"),
    ("deals", "quotes"),
    ("line_items", "deals"),
    ("line_items", "products"),
    ("quotes", "deals"),
)
_STATIC_HUBSPOT_ENDPOINTS = frozenset({
    f"/crm/owners/{_HUBSPOT_API_VERSION}",
    f"/account-info/{_HUBSPOT_API_VERSION}/details",
    f"/crm/pipelines/{_HUBSPOT_API_VERSION}/deals",
    f"/crm/objects/{_HUBSPOT_API_VERSION}/goal_targets",
    f"/crm/objects/{_HUBSPOT_API_VERSION}/goal_targets/search",
    f"/crm/objects/{_HUBSPOT_API_VERSION}/goal_targets/batch/read",
    *(
        path
        for obj in _SYNC_OBJECTS
        for path in (
            f"/crm/objects/{_HUBSPOT_API_VERSION}/{obj}",
            f"/crm/objects/{_HUBSPOT_API_VERSION}/{obj}/search",
            f"/crm/objects/{_HUBSPOT_API_VERSION}/{obj}/batch/read",
            f"/crm/properties/{_HUBSPOT_API_VERSION}/{obj}",
        )
    ),
    *(
        f"/crm/associations/{_HUBSPOT_API_VERSION}/{src}/{dst}/batch/read"
        for src, dst in _ASSOC_PAIRS
    ),
})
_PARAM_HUBSPOT_PATTERNS = (
    (
        re.compile(rf"^/crm/pipelines/{_HUBSPOT_API_VERSION}/deals/[A-Za-z0-9_:-]{{1,128}}$"),
        f"/crm/pipelines/{_HUBSPOT_API_VERSION}/deals/:id",
    ),
    (
        re.compile(rf"^/crm/pipelines/{_HUBSPOT_API_VERSION}/deals/[A-Za-z0-9_:-]{{1,128}}/stages$"),
        f"/crm/pipelines/{_HUBSPOT_API_VERSION}/deals/:id/stages",
    ),
    (
        re.compile(
            rf"^/crm/objects/{_HUBSPOT_API_VERSION}/(deals)/[A-Za-z0-9_:-]{{1,128}}/associations/(companies|line_items|quotes)$"
        ),
        rf"/crm/objects/{_HUBSPOT_API_VERSION}/\1/:id/associations/\2",
    ),
)

_ALLOWED_FIELDS = frozenset({
    "service",
    "event",
    "status",
    "team_id",
    "connector_id",
    "package",
    "version",
    "view_id",
    "stage",
    "duration_ms",
    "row_count",
    "status_code",
    "error_category",
    "endpoint",
    "attempt",
})


def sanitize_hubspot_endpoint(path: Any) -> str | None:
    """Map an allowlisted HubSpot path to a parameterized template with zero IDs/query/PII."""
    raw = str(path or "").split("?", 1)[0].strip()
    if not raw:
        return None
    if raw in _STATIC_HUBSPOT_ENDPOINTS:
        return raw
    for pattern, template in _PARAM_HUBSPOT_PATTERNS:
        if pattern.fullmatch(raw):
            return pattern.sub(template, raw)
    return None


def _coerce_safe_value(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key == "endpoint":
        return sanitize_hubspot_endpoint(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value.strip()[:128]
    return None


def event(logger: logging.Logger, name: str, **fields: Any) -> dict[str, Any]:
    """Emit an allowlisted structured JSON operational event (never raw exceptions or PII)."""
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "event": str(name).strip()[:64],
    }
    for key, val in fields.items():
        if key not in _ALLOWED_FIELDS:
            continue
        safe = _coerce_safe_value(key, val)
        if safe is not None:
            payload[key] = safe
    logger.info(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return payload


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("forkops_core")
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(handler)
    root.propagate = False
