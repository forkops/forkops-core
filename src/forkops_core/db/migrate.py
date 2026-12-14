"""Idempotent baseline migrator for `sql/0001_core_v1.sql` on vanilla PostgreSQL 16+."""

from __future__ import annotations

import psycopg

from forkops_core.observability.db_tls import connect_postgres
from forkops_core.paths import core_schema_path


def core_schema_sql() -> str:
    return core_schema_path().read_text(encoding="utf-8")


def apply_core_schema(conn: psycopg.Connection) -> None:
    """Apply `0001_core_v1.sql` idempotently on an open PostgreSQL connection."""
    conn.execute(core_schema_sql())


def migrate_database(database_url: str) -> None:
    """Connect to `database_url` and idempotently apply Core v1 baseline schema."""
    with connect_postgres(database_url, autocommit=True, connect_timeout=15) as conn:
        apply_core_schema(conn)
