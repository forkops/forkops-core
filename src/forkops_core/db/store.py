"""Transactional, team-scoped Postgres mirror Store for Core sync & snapshot operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from forkops_core.time import DEFAULT_TIMEZONE, canonicalize_timezone


class WorkspaceCollision(Exception):
    """Raised when a duplicate key collision occurs within a workspace transaction."""


class SyncInProgress(Exception):
    """Raised when another worker already holds the advisory sync lock for this workspace."""


OBJECT_TABLES: frozenset[str] = frozenset({
    "deals",
    "companies",
    "products",
    "line_items",
    "quotes",
    "forecasts",
})

JSONB_COLUMNS: frozenset[str] = frozenset({
    "revenue_fields",
    "custom_fields",
    "metadata",
    "dimension_mappings",
    "calibration_evidence",
    "raw_properties",
    "details",
    "params",
    "selection",
    "row_scope",
    "outputs",
})


DEFAULT_UPSERT_BATCH_SIZE = 500


def _adapt_value(col: str, val: Any) -> Any:
    if col in JSONB_COLUMNS and isinstance(val, (dict, list)):
        return Jsonb(val)
    return val


def _build_upsert_sql(
    table: str,
    key_columns: tuple[str, ...],
    cols: Sequence[str],
) -> sql.Composed:
    conflict_cols = ("team_id", *key_columns) if "team_id" not in key_columns else key_columns
    update_cols = [c for c in cols if c not in conflict_cols]
    insert_stmt = sql.SQL("INSERT INTO public.{} ({}) VALUES ({}) ON CONFLICT ({}) ").format(
        sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(c) for c in cols),
        sql.SQL(", ").join(sql.Placeholder() for _ in cols),
        sql.SQL(", ").join(sql.Identifier(c) for c in conflict_cols),
    )
    if update_cols:
        action = sql.SQL("DO UPDATE SET ") + sql.SQL(", ").join(
            sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in update_cols
        )
    else:
        action = sql.SQL("DO NOTHING")
    return insert_stmt + action


class Store:
    """Transactional Postgres mirror. Every read, insert, upsert, and delete is team-scoped."""

    def __init__(self, connection: psycopg.Connection[Any], team_id: UUID) -> None:
        if not isinstance(team_id, UUID):
            raise ValueError("A UUID team_id is required")
        self.conn = connection
        self.team_id = team_id
        self._pin_tenant_context()

    def _pin_tenant_context(self) -> None:
        """Bind `forkops.team_id` on real Postgres connections so FORCE RLS isolates this worker/session."""
        if not isinstance(self.conn, psycopg.Connection):
            return
        info = getattr(self.conn, "info", None)
        status = getattr(info, "transaction_status", None)
        if status == TransactionStatus.INERROR:
            return
        is_local = status == TransactionStatus.INTRANS
        self.conn.execute("SELECT set_config('forkops.team_id', %s, %s)", (str(self.team_id), is_local))

    def ensure_workspace(self, *, name: str = "ForkOps Workspace", timezone: str = DEFAULT_TIMEZONE) -> None:
        canonical_tz = canonicalize_timezone(timezone)
        self.conn.execute(
            """
            INSERT INTO public.workspaces (team_id, name, timezone)
            VALUES (%s, %s, %s)
            ON CONFLICT (team_id) DO NOTHING
            """,
            (self.team_id, name, canonical_tz),
        )

    @contextmanager
    def sync_lock(self):
        """Session-level workspace sync lock (avoids holding a DB transaction open during HTTP sync)."""
        locked = self.conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 9)) AS locked",
            (str(self.team_id),),
        ).fetchone()["locked"]
        if not locked:
            raise SyncInProgress("Workspace sync is already running")
        try:
            yield
        finally:
            if not getattr(self.conn, "closed", False):
                info = getattr(self.conn, "info", None)
                status = getattr(info, "transaction_status", None)
                if status != TransactionStatus.INERROR:
                    try:
                        self.conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, 9))",
                            (str(self.team_id),),
                        )
                    except psycopg.Error:
                        pass

    @contextmanager
    def cycle(self):
        with self.conn.transaction():
            locked = self.conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS locked",
                (str(self.team_id),),
            ).fetchone()["locked"]
            if not locked:
                raise SyncInProgress("Workspace sync is already running")
            try:
                yield
            except psycopg.errors.UniqueViolation:
                raise WorkspaceCollision(
                    "Duplicate store key within this workspace; no rows were changed"
                ) from None

    @contextmanager
    def commit_cycle(self, *, lock_timeout_ms: int = 5000):
        """Short atomic write transaction waiting briefly on advisory lock seed 0."""
        with self.conn.transaction():
            self.conn.execute(
                sql.SQL("SET LOCAL lock_timeout = {}").format(
                    sql.Literal(f"{max(100, int(lock_timeout_ms))}ms")
                )
            )
            try:
                self.conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (str(self.team_id),),
                )
            except psycopg.errors.LockNotAvailable:
                raise SyncInProgress("Workspace sync is already running") from None
            try:
                yield
            except psycopg.errors.UniqueViolation:
                raise WorkspaceCollision(
                    "Duplicate store key within this workspace; no rows were changed"
                ) from None

    def workspace_timezone(self) -> str:
        row = self.conn.execute(
            "SELECT timezone FROM public.workspaces WHERE team_id = %s",
            (self.team_id,),
        ).fetchone()
        return canonicalize_timezone(row["timezone"] if row else None)

    def update_workspace_timezone(self, tz_name: str | None) -> str:
        canonical = canonicalize_timezone(tz_name)
        self.conn.execute(
            "UPDATE public.workspaces SET timezone = %s, updated_at = now() WHERE team_id = %s",
            (canonical, self.team_id),
        )
        return canonical

    def state(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM public.sync_state WHERE team_id = %s AND key = %s",
            (self.team_id, key),
        ).fetchone()
        return row["value"] if row else None

    def all_state(self) -> dict[str, str]:
        return {
            row["key"]: row["value"]
            for row in self.conn.execute(
                "SELECT key, value FROM public.sync_state WHERE team_id = %s",
                (self.team_id,),
            ).fetchall()
            if row["value"] is not None
        }

    def set_state(self, key: str, value: str, observed_at: datetime) -> None:
        self.conn.execute(
            """
            INSERT INTO public.sync_state (team_id, key, value, updated_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (team_id, key) DO UPDATE
              SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
            """,
            (self.team_id, key, value, observed_at),
        )

    def cursor(self, connector_id: str, object_type: str) -> tuple[str | None, datetime | None]:
        row = self.conn.execute(
            """
            SELECT cursor_value, cursor_ts
            FROM public.sync_cursors
            WHERE team_id = %s AND connector_id = %s AND object_type = %s
            """,
            (self.team_id, connector_id, object_type),
        ).fetchone()
        if not row:
            return None, None
        return row["cursor_value"], row["cursor_ts"]

    def set_cursor(
        self,
        connector_id: str,
        object_type: str,
        *,
        cursor_value: str | None,
        cursor_ts: datetime | None,
        updated_at: datetime,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO public.sync_cursors (team_id, connector_id, object_type, cursor_value, cursor_ts, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_id, connector_id, object_type) DO UPDATE
              SET cursor_value = EXCLUDED.cursor_value,
                  cursor_ts = EXCLUDED.cursor_ts,
                  updated_at = EXCLUDED.updated_at
            """,
            (self.team_id, connector_id, object_type, cursor_value, cursor_ts, updated_at),
        )

    def upsert(self, table: str, key_columns: tuple[str, ...], row: Mapping[str, Any]) -> None:
        payload = {"team_id": self.team_id, **dict(row)}
        cols = list(payload.keys())
        values = [_adapt_value(c, payload[c]) for c in cols]
        stmt = _build_upsert_sql(table, key_columns, cols)
        self.conn.execute(stmt, values)

    def upsert_many(
        self,
        table: str,
        key_columns: tuple[str, ...],
        rows: Sequence[Mapping[str, Any]],
        *,
        batch_size: int = DEFAULT_UPSERT_BATCH_SIZE,
    ) -> int:
        if not rows:
            return 0
        chunk_size = max(1, int(batch_size))
        grouped: dict[tuple[str, ...], list[list[Any]]] = {}
        total = 0
        for row in rows:
            payload = {"team_id": self.team_id, **dict(row)}
            cols = tuple(sorted(payload.keys()))
            grouped.setdefault(cols, []).append([_adapt_value(c, payload[c]) for c in cols])
            total += 1

        with self.conn.cursor() as cur:
            for cols, params_list in grouped.items():
                stmt = _build_upsert_sql(table, key_columns, cols)
                for idx in range(0, len(params_list), chunk_size):
                    cur.executemany(stmt, params_list[idx : idx + chunk_size])
        return total

    def delete_missing_ids(self, table: str, keep_ids: frozenset[str]) -> int:
        if table not in OBJECT_TABLES:
            raise ValueError(f"Unsupported object table for deletion reconcile: {table!r}")
        if not keep_ids:
            res = self.conn.execute(
                sql.SQL("DELETE FROM public.{} WHERE team_id = %s").format(sql.Identifier(table)),
                (self.team_id,),
            )
            return int(res.rowcount or 0)
        res = self.conn.execute(
            sql.SQL("DELETE FROM public.{} WHERE team_id = %s AND NOT (hubspot_id = ANY(%s))").format(
                sql.Identifier(table)
            ),
            (self.team_id, list(keep_ids)),
        )
        return int(res.rowcount or 0)

    def object_ids(self, table: str) -> set[str]:
        if table not in OBJECT_TABLES:
            raise ValueError(f"Unsupported object table: {table!r}")
        rows = self.conn.execute(
            sql.SQL("SELECT hubspot_id FROM public.{} WHERE team_id = %s").format(sql.Identifier(table)),
            (self.team_id,),
        ).fetchall()
        return {str(r["hubspot_id"]) for r in rows}
