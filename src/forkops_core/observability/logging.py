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
    "level",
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
    "ok",
    "failed",
    "probed",
    "history_queued",
    "channel",
    "error_type",
    "backoff_seconds",
    "programs_checked",
    "cycles_opened",
    "sent",
    "skipped_unconfigured",
})

_VALID_LEVELS = frozenset({"debug", "info", "warning", "error"})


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


def _resolve_event_level(fields: dict[str, Any]) -> str:
    explicit = fields.get("level")
    if isinstance(explicit, str):
        norm = explicit.strip().lower()
        if norm in _VALID_LEVELS:
            return norm
    status = str(fields.get("status") or "").strip().lower()
    if status in {"error", "failed"} or fields.get("error_category") or fields.get("error_type"):
        return "error"
    if status in {"warning", "warn"}:
        return "warning"
    return "info"


def event(logger: logging.Logger, name: str, **fields: Any) -> dict[str, Any]:
    """Emit an allowlisted structured JSON operational event (never raw exceptions or PII)."""
    resolved_level = _resolve_event_level(fields)
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "level": resolved_level,
        "event": str(name).strip()[:64],
    }
    for key, val in fields.items():
        if key not in _ALLOWED_FIELDS or key == "level":
            continue
        safe = _coerce_safe_value(key, val)
        if safe is not None:
            payload[key] = safe
    serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    if resolved_level == "error":
        logger.error(serialized)
    elif resolved_level == "warning":
        logger.warning(serialized)
    elif resolved_level == "debug":
        logger.debug(serialized)
    else:
        logger.info(serialized)
    return payload


class _BelowWarningFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno < logging.WARNING


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("forkops_core")
    root.setLevel(level)
    if not root.handlers:
        fmt = logging.Formatter("%(message)s")
        out_handler = logging.StreamHandler(sys.stdout)
        out_handler.setLevel(logging.DEBUG)
        out_handler.addFilter(_BelowWarningFilter())
        out_handler.setFormatter(fmt)

        err_handler = logging.StreamHandler(sys.stderr)
        err_handler.setLevel(logging.WARNING)
        err_handler.setFormatter(fmt)

        root.addHandler(out_handler)
        root.addHandler(err_handler)
    root.propagate = False
