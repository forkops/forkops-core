"""Core observability primitives: vanilla Postgres TLS, allowlisted JSON logging, and default-off feedback switch."""

from .db_tls import connect_postgres, resolve_postgres_tls
from .logging import configure_logging, event, sanitize_hubspot_endpoint
from .telemetry import DEFAULT_FEEDBACK_MODE, feedback_enabled, feedback_mode

__all__ = [
    "DEFAULT_FEEDBACK_MODE",
    "configure_logging",
    "connect_postgres",
    "event",
    "feedback_enabled",
    "feedback_mode",
    "resolve_postgres_tls",
    "sanitize_hubspot_endpoint",
]
