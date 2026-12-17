"""Idempotent Core schema migrator (`sql/0001_core_v1.sql` + additive migrations) on vanilla PostgreSQL 16+."""

from __future__ import annotations

import psycopg

from forkops_core.observability.db_tls import connect_postgres
from forkops_core.paths import core_schema_path, sql_migration_paths


def core_schema_sql() -> str:
    return core_schema_path().read_text(encoding="utf-8")


def apply_core_schema(conn: psycopg.Connection) -> None:
    """Apply Core v1 baseline and additive Core SQL migrations idempotently."""
    migrations = sql_migration_paths()
    if not migrations:
        conn.execute(core_schema_sql())
        return
    for path in migrations:
        conn.execute(path.read_text(encoding="utf-8"))


def migrate_database(database_url: str) -> None:
    """Connect to `database_url` and idempotently apply all Core SQL migrations."""
    with connect_postgres(database_url, autocommit=True, connect_timeout=15) as conn:
        apply_core_schema(conn)
