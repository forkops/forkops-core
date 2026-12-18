"""Consistent workspace-scoped read-only transaction Reader for ForkOps Core."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from typing import Any
from uuid import UUID

from psycopg import sql
from psycopg.rows import dict_row

from forkops_core.observability.db_tls import connect_postgres
from forkops_core.protocols.auth import ActorContext, ActorRole


class QueryError(ValueError):
    """Safe, actionable error raised by read/query execution layers."""


ALLOWED_READ_TABLES: frozenset[str] = frozenset({
    "workspaces",
    "workspace_semantic_profile",
    "workspace_field_catalog",
    "snapshots",
    "snapshot_deals",
    "snapshot_goal_rows",
    "goal_versions",
    "goal_version_rows",
    "goal_active",
    "hubspot_goal_targets",
    "reps",
    "sync_state",
    "sync_cursors",
    "deals",
    "deal_versions",
    "companies",
    "products",
    "line_items",
    "quotes",
    "forecasts",
    "pipeline_stages",
    "package_runs",
    "forecast_programs",
    "forecast_hierarchy_nodes",
    "forecast_cycles",
    "forecast_submissions",
    "forecast_notifications_ledger",
})

SNAPSHOT_SCOPED_TABLES: frozenset[str] = frozenset({"snapshot_deals", "snapshot_goal_rows"})


class Reader:
    """Read-only workspace-scoped handle backed by one consistent REPEATABLE READ transaction."""

    def __init__(
        self,
        conn: Any,
        team_id: UUID,
        *,
        actor: ActorContext | None = None,
        user_id: UUID | None = None,
        actor_role: ActorRole = "owner",
        actor_email: str | None = None,
        row_scope: dict[str, str] | None = None,
        permission_aware_sync: bool = False,
        rls_scope_factory: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> None:
        self.conn = conn
        if actor is not None:
            self.actor = actor
            self.team_id = UUID(str(actor.team_id))
            self.user_id = actor.actor_user_id
            self.actor_role: ActorRole = actor.actor_role
            self.actor_email = actor.actor_email
            self.row_scope: dict[str, str] = dict(actor.row_scope)
            self.permission_aware_sync = bool(actor.permission_aware_sync)
        else:
            self.team_id = UUID(str(team_id))
            self.user_id = UUID(str(user_id)) if user_id is not None else None
            self.actor_role = actor_role
            self.actor_email = actor_email.strip().lower() if isinstance(actor_email, str) and actor_email.strip() else None
            self.row_scope = dict(row_scope or {})
            self.permission_aware_sync = bool(permission_aware_sync)
            self.actor = ActorContext(
                team_id=self.team_id,
                actor_role=self.actor_role,
                actor_email=self.actor_email,
                actor_user_id=self.user_id,
                row_scope=dict(self.row_scope),
                permission_aware_sync=self.permission_aware_sync,
            )
        self._rls_scope_factory = rls_scope_factory
        self._cache_depth = 0
        self._rows_cache: dict[tuple[str, str | None], list[dict[str, Any]]] | None = None
        self._deal_history_cache: dict[Any, list[dict[str, Any]]] = {}
        self._deal_history_meta_cache: list[dict[str, Any]] | None = None
        self._deal_history_stream_cache: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        self._deal_created_at_cache: dict[str, Any] | None = None
        self._earliest_history_at_cache: dict[str, Any] = {}

    @contextmanager
    def rls_scope(self):
        """Optional hook for Cloud overlays to switch into a per-user RLS role around direct reads."""
        if self._rls_scope_factory is None:
            yield
            return
        with self._rls_scope_factory():
            yield

    @contextmanager
    def cached_reads(self):
        """Memoize repeatable read-only table queries across a single package execution pass."""
        self._cache_depth += 1
        if self._cache_depth == 1:
            self._rows_cache = {}
            self._deal_history_cache = {}
            self._deal_history_meta_cache = None
            self._deal_history_stream_cache = {}
            self._deal_created_at_cache = None
            self._earliest_history_at_cache = {}
        try:
            yield self
        finally:
            self._cache_depth -= 1
            if self._cache_depth == 0:
                self._rows_cache = None
                self._deal_history_cache = {}
                self._deal_history_meta_cache = None
                self._deal_history_stream_cache = {}
                self._deal_created_at_cache = None
                self._earliest_history_at_cache = {}

    def rows(self, table: str, snapshot_id: UUID | str | None = None) -> list[dict[str, Any]]:
        if table not in ALLOWED_READ_TABLES:
            raise ValueError(f"Unsupported read table: {table!r}")
        snap_key = str(snapshot_id) if snapshot_id is not None else None
        cache_key = (table, snap_key)
        if self._rows_cache is not None and cache_key in self._rows_cache:
            return list(self._rows_cache[cache_key])

        with self.rls_scope():
            if snapshot_id is not None:
                if table not in SNAPSHOT_SCOPED_TABLES:
                    raise ValueError(f"Table {table!r} does not accept snapshot_id filtering")
                query = sql.SQL("SELECT * FROM public.{} WHERE team_id = %s AND snapshot_id = %s").format(
                    sql.Identifier(table)
                )
                result = list(self.conn.execute(query, (self.team_id, UUID(str(snapshot_id)))).fetchall())
            else:
                query = sql.SQL("SELECT * FROM public.{} WHERE team_id = %s").format(sql.Identifier(table))
                result = list(self.conn.execute(query, (self.team_id,)).fetchall())

        if self._rows_cache is not None:
            self._rows_cache[cache_key] = result
            return list(result)
        return result

    def workspace(self) -> dict[str, Any] | None:
        rows = self.rows("workspaces")
        return dict(rows[0]) if rows else None

    def semantic_profile(self) -> dict[str, Any] | None:
        rows = self.rows("workspace_semantic_profile")
        return dict(rows[0]) if rows else None

    def sync_state_map(self) -> dict[str, str]:
        return {str(r["key"]): str(r["value"]) for r in self.rows("sync_state") if r.get("value") is not None}

    def deal_history(self, cutoff: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return latest property revisions <= cutoff and metadata joined to active deals."""
        if self.conn is None:
            return [], []
        caching = self._rows_cache is not None
        with self.rls_scope():
            if caching and cutoff in self._deal_history_cache:
                history = self._deal_history_cache[cutoff]
            else:
                history = list(
                    self.conn.execute(
                        """
                        SELECT DISTINCT ON (h.hubspot_id, h.property_name)
                            h.hubspot_id, h.property_name, h.value, h.observed_at
                        FROM public.deal_property_history h
                        JOIN public.deals d USING (team_id, hubspot_id)
                        WHERE h.team_id = %s AND h.observed_at <= %s
                        ORDER BY h.hubspot_id, h.property_name, h.observed_at DESC
                        """,
                        (self.team_id, cutoff),
                    ).fetchall()
                )
                if caching:
                    self._deal_history_cache[cutoff] = history
            if caching and self._deal_history_meta_cache is not None:
                metadata = self._deal_history_meta_cache
            else:
                metadata = list(
                    self.conn.execute(
                        """
                        SELECT h.hubspot_id, h.property_name,
                            h.deal_created_at, h.oldest_observed_at, h.hit_revision_cap
                        FROM public.deal_history_meta h
                        JOIN public.deals d USING (team_id, hubspot_id)
                        WHERE h.team_id = %s
                        """,
                        (self.team_id,),
                    ).fetchall()
                )
                if caching:
                    self._deal_history_meta_cache = metadata
        if caching:
            return list(history), list(metadata)
        return history, metadata

    def deal_created_at_map(self) -> dict[str, Any]:
        """Return earliest recorded deal_created_at per active hubspot_id from deal_history_meta."""
        if self.conn is None:
            return {}
        caching = self._rows_cache is not None
        if caching and self._deal_created_at_cache is not None:
            return dict(self._deal_created_at_cache)
        with self.rls_scope():
            rows = list(
                self.conn.execute(
                    """
                    SELECT DISTINCT ON (h.hubspot_id) h.hubspot_id, h.deal_created_at
                    FROM public.deal_history_meta h
                    JOIN public.deals d USING (team_id, hubspot_id)
                    WHERE h.team_id = %s AND h.deal_created_at IS NOT NULL
                    ORDER BY h.hubspot_id, h.deal_created_at ASC
                    """,
                    (self.team_id,),
                ).fetchall()
            )
        result = {str(r["hubspot_id"]): r["deal_created_at"] for r in rows}
        if caching:
            self._deal_created_at_cache = result
            return dict(result)
        return result

    def earliest_history_at(self, pipeline_id: str | None = None) -> Any:
        """Return earliest oldest_observed_at across active deals for a pipeline (or all pipelines)."""
        if self.conn is None:
            return None
        cache_key = str(pipeline_id).strip() or "default" if pipeline_id is not None else "__all__"
        caching = self._rows_cache is not None
        if caching and cache_key in self._earliest_history_at_cache:
            return self._earliest_history_at_cache[cache_key]
        with self.rls_scope():
            if pipeline_id is not None:
                row = self.conn.execute(
                    """
                    SELECT MIN(h.oldest_observed_at) AS earliest
                    FROM public.deal_history_meta h
                    JOIN public.deals d USING (team_id, hubspot_id)
                    WHERE h.team_id = %s
                      AND COALESCE(NULLIF(btrim(d.pipeline_id), ''), 'default') = %s
                      AND h.oldest_observed_at IS NOT NULL
                    """,
                    (self.team_id, cache_key),
                ).fetchone()
            else:
                row = self.conn.execute(
                    """
                    SELECT MIN(h.oldest_observed_at) AS earliest
                    FROM public.deal_history_meta h
                    JOIN public.deals d USING (team_id, hubspot_id)
                    WHERE h.team_id = %s
                      AND h.oldest_observed_at IS NOT NULL
                    """,
                    (self.team_id,),
                ).fetchone()
        earliest = row["earliest"] if row else None
        if caching:
            self._earliest_history_at_cache[cache_key] = earliest
        return earliest

    def deal_history_stream(
        self,
        properties: tuple[str, ...] = ("dealstage", "closedate", "amount"),
    ) -> list[dict[str, Any]]:
        """Single-pass ordered deal_property_history stream joined to active deals."""
        allowed_props = {"dealstage", "closedate", "amount", "hubspot_owner_id", "pipeline"}
        prop_key = tuple(sorted(p for p in properties if p in allowed_props))
        if not prop_key:
            return []
        caching = self._rows_cache is not None
        if caching and prop_key in self._deal_history_stream_cache:
            return list(self._deal_history_stream_cache[prop_key])

        with self.rls_scope():
            rows = list(
                self.conn.execute(
                    """
                    SELECT h.hubspot_id, h.property_name, h.value, h.observed_at
                    FROM public.deal_property_history h
                    JOIN public.deals d USING (team_id, hubspot_id)
                    WHERE h.team_id = %s AND h.property_name = ANY(%s)
                    ORDER BY h.hubspot_id, h.observed_at ASC
                    """,
                    (self.team_id, list(prop_key)),
                ).fetchall()
            )
        if caching:
            self._deal_history_stream_cache[prop_key] = rows
            return list(rows)
        return rows


@contextmanager
def read_store(
    database_url: str,
    team_id: UUID,
    *,
    actor: ActorContext | None = None,
    read_only: bool = True,
):
    with connect_postgres(
        database_url,
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=15,
        prepare_threshold=None,
    ) as conn:
        with conn.transaction():
            mode = "READ ONLY" if read_only else "READ WRITE"
            conn.execute(f"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, {mode}")
            yield Reader(conn, team_id, actor=actor)
