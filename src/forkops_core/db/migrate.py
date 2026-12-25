"""Idempotent, version-tracked Core schema migrator on vanilla PostgreSQL 16+ (F-07).

Uses a Postgres advisory lock + `forkops_internal.schema_migrations` version table so:
- Concurrent startup/deploys serialize cleanly without race conditions.
- Already-applied migrations whose SHA-256 matches are skipped in O(1).
- Least-privilege runtime workers (`forkops_worker`) do not repeatedly execute DDL.
"""

from __future__ import annotations

import os
import sys
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg.pq import TransactionStatus

from forkops_core.observability.db_tls import connect_postgres
from forkops_core.paths import core_schema_path, sql_migration_paths

_MIGRATION_LOCK_KEY = "forkops_core_schema_migrations_v1"

_SCHEMA_MIGRATIONS_DDL = """
CREATE SCHEMA IF NOT EXISTS forkops_internal;
CREATE TABLE IF NOT EXISTS forkops_internal.schema_migrations (
  version text PRIMARY KEY,
  checksum_sha256 text NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON TABLE forkops_internal.schema_migrations FROM PUBLIC;
ALTER TABLE forkops_internal.schema_migrations ENABLE ROW LEVEL SECURITY;
"""


def core_schema_sql() -> str:
    return core_schema_path().read_text(encoding="utf-8")


def _migration_entries() -> list[tuple[str, Path]]:
    migrations = sql_migration_paths()
    if not migrations:
        path = core_schema_path()
        return [(path.name, path)]
    return [(p.name, p) for p in migrations]


def _load_applied_versions(conn: psycopg.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT version, checksum_sha256 FROM forkops_internal.schema_migrations"
    ).fetchall()
    applied: dict[str, str] = {}
    for row in rows:
        if isinstance(row, dict):
            applied[str(row["version"])] = str(row["checksum_sha256"])
        else:
            applied[str(row[0])] = str(row[1])
    return applied


def apply_core_schema(conn: psycopg.Connection, *, force: bool = False) -> list[str]:
    """Apply Core v1 baseline and additive Core SQL migrations with advisory lock & version tracking.

    Returns the list of migration version names newly applied in this call.
    """
    in_tx = conn.info.transaction_status == TransactionStatus.INTRANS
    if in_tx:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 17))", (_MIGRATION_LOCK_KEY,))
    else:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 17))", (_MIGRATION_LOCK_KEY,))

    newly_applied: list[str] = []
    try:
        conn.execute(_SCHEMA_MIGRATIONS_DDL)
        applied = {} if force else _load_applied_versions(conn)
        for version, path in _migration_entries():
            sql_text = path.read_text(encoding="utf-8")
            checksum = sha256(sql_text.encode("utf-8")).hexdigest()
            if not force and applied.get(version) == checksum:
                continue
            conn.execute(sql_text)
            conn.execute(
                """
                INSERT INTO forkops_internal.schema_migrations (version, checksum_sha256, applied_at)
                VALUES (%s, %s, now())
                ON CONFLICT (version) DO UPDATE
                  SET checksum_sha256 = EXCLUDED.checksum_sha256,
                      applied_at = EXCLUDED.applied_at
                """,
                (version, checksum),
            )
            newly_applied.append(version)
    finally:
        if not in_tx and not conn.closed and conn.info.transaction_status != TransactionStatus.INERROR:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 17))", (_MIGRATION_LOCK_KEY,))
            except Exception:
                pass
    return newly_applied


def migrate_database(database_url: str, *, force: bool = False) -> list[str]:
    """Connect to `database_url` and idempotently apply all Core SQL migrations."""
    with connect_postgres(database_url, autocommit=True, connect_timeout=15) as conn:
        return apply_core_schema(conn, force=force)


def _cli_main() -> int:
    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print("Error: DATABASE_URL is required to run Core schema migrations.", file=sys.stderr)
        return 2
    applied = migrate_database(db_url)
    if applied:
        print(f"Applied {len(applied)} Core SQL migration(s): {', '.join(applied)}")
    else:
        print("ForkOps Core schema is already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
