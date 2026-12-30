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
    "workspace_rulebook_versions",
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
        self._has_deal_versions_cache: bool | None = None
        self._live_tracking_since_cache: Any = ...
        self._earliest_deal_version_at_cache: dict[str, Any] = {}
        self._deal_versions_as_of_cache: dict[tuple[Any, str | None, bool], list[dict[str, Any]]] = {}
        self._deal_versions_created_at_cache: dict[str, Any] | None = None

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
            self._has_deal_versions_cache = None
            self._live_tracking_since_cache = ...
            self._earliest_deal_version_at_cache = {}
            self._deal_versions_as_of_cache = {}
            self._deal_versions_created_at_cache = None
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
                self._has_deal_versions_cache = None
                self._live_tracking_since_cache = ...
                self._earliest_deal_version_at_cache = {}
                self._deal_versions_as_of_cache = {}
                self._deal_versions_created_at_cache = None

    def rows(self, table: str, snapshot_id: UUID | str | None = None) -> list[dict[str, Any]]:
        if table not in ALLOWED_READ_TABLES:
            raise ValueError(f"Unsupported read table: {table!r}")
        snap_key = str(snapshot_id) if snapshot_id is not None else None
        cache_key = (table, snap_key)
        if self._rows_cache is not None and cache_key in self._rows_cache:
            return list(self._rows_cache[cache_key])

        snap_uuid: UUID | None = None
        snap_taken_at: Any = None
        with self.rls_scope():
            if snapshot_id is not None:
                if table not in SNAPSHOT_SCOPED_TABLES:
                    raise ValueError(f"Table {table!r} does not accept snapshot_id filtering")
                snap_uuid = UUID(str(snapshot_id))
                query = sql.SQL("SELECT * FROM public.{} WHERE team_id = %s AND snapshot_id = %s").format(
                    sql.Identifier(table)
                )
                result = list(self.conn.execute(query, (self.team_id, snap_uuid)).fetchall())
                if table == "snapshot_deals" and not result:
                    snap_row = self.conn.execute(
                        "SELECT taken_at FROM public.snapshots WHERE team_id = %s AND snapshot_id = %s",
                        (self.team_id, snap_uuid),
                    ).fetchone()
                    if snap_row is not None:
                        snap_taken_at = snap_row.get("taken_at")
            else:
                query = sql.SQL("SELECT * FROM public.{} WHERE team_id = %s").format(sql.Identifier(table))
                result = list(self.conn.execute(query, (self.team_id,)).fetchall())

        # Slice 3 (AC-PLT-42): zero-copy live snapshots store 0 rows in `public.snapshot_deals`
        # and project point-in-time deals seamlessly from `public.deal_versions`.
        if table == "snapshot_deals" and snap_uuid is not None and not result and snap_taken_at is not None:
            dv_rows = self.deal_versions_as_of(snap_taken_at, include_deleted=False)
            result = [
                {
                    "team_id": self.team_id,
                    "snapshot_id": snap_uuid,
                    "hubspot_id": r["external_id"],
                    "dealname": r.get("dealname"),
                    "amount": r.get("amount"),
                    "closedate": r.get("closedate"),
                    "dealstage_id": r.get("dealstage_id"),
                    "dealstage": r.get("dealstage"),
                    "owner_email": r.get("owner_email"),
                    "forecast_category": r.get("forecast_category"),
                    "segment": r.get("segment"),
                    "forecast_category_captured": r.get("forecast_category") is not None,
                    "segment_captured": r.get("segment") is not None,
                    "pipeline_id": r.get("pipeline_id"),
                    "dealtype": r.get("dealtype"),
                    "createdate": r.get("createdate"),
                    "primary_company_id": r.get("primary_company_id"),
                    "revenue_fields": r.get("revenue_fields") or {},
                    "calibrated_amount": r.get("calibrated_amount"),
                    "is_fixture": bool(r.get("is_fixture", False)),
                }
                for r in dv_rows
            ]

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

    def has_deal_versions(self) -> bool:
        """Return True when this workspace has at least one row in `public.deal_versions`."""
        if self.conn is None:
            return False
        caching = self._rows_cache is not None
        if caching and self._has_deal_versions_cache is not None:
            return self._has_deal_versions_cache
        with self.rls_scope():
            row = self.conn.execute(
                "SELECT 1 FROM public.deal_versions WHERE team_id = %s LIMIT 1",
                (self.team_id,),
            ).fetchone()
        exists = row is not None
        if caching:
            self._has_deal_versions_cache = exists
        return exists

    def live_tracking_since(self) -> Any:
        """Return earliest `basis = 'live'` `valid_from` timestamp for this workspace."""
        if self.conn is None:
            return None
        caching = self._rows_cache is not None
        if caching and self._live_tracking_since_cache is not ...:
            return self._live_tracking_since_cache
        with self.rls_scope():
            row = self.conn.execute(
                """
                SELECT MIN(valid_from) AS earliest
                FROM public.deal_versions
                WHERE team_id = %s AND basis = 'live'
                """,
                (self.team_id,),
            ).fetchone()
        earliest = row["earliest"] if row else None
        if caching:
            self._live_tracking_since_cache = earliest
        return earliest

    def earliest_deal_version_at(self, pipeline_id: str | None = None) -> Any:
        """Return earliest `valid_from` across `public.deal_versions` for a pipeline (or all)."""
        if self.conn is None:
            return None
        cache_key = str(pipeline_id).strip() or "default" if pipeline_id is not None else "__all__"
        caching = self._rows_cache is not None
        if caching and cache_key in self._earliest_deal_version_at_cache:
            return self._earliest_deal_version_at_cache[cache_key]
        with self.rls_scope():
            if pipeline_id is not None:
                row = self.conn.execute(
                    """
                    SELECT MIN(valid_from) AS earliest
                    FROM public.deal_versions
                    WHERE team_id = %s
                      AND COALESCE(NULLIF(btrim(pipeline_id), ''), 'default') = %s
                    """,
                    (self.team_id, cache_key),
                ).fetchone()
            else:
                row = self.conn.execute(
                    """
                    SELECT MIN(valid_from) AS earliest
                    FROM public.deal_versions
                    WHERE team_id = %s
                    """,
                    (self.team_id,),
                ).fetchone()
        earliest = row["earliest"] if row else None
        if caching:
            self._earliest_deal_version_at_cache[cache_key] = earliest
        return earliest

    def deal_versions_as_of(
        self,
        cutoff: Any,
        *,
        pipeline_id: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        """Point-in-time GiST range lookup on `public.deal_versions` (`valid_during @> cutoff`).

        Preserves deals that existed at `cutoff` even if later mutated or soft-deleted.
        """
        if self.conn is None or cutoff is None:
            return []
        norm_pid = str(pipeline_id).strip() or "default" if pipeline_id is not None else None
        cache_key = (cutoff, norm_pid, bool(include_deleted))
        caching = self._rows_cache is not None
        if caching and cache_key in self._deal_versions_as_of_cache:
            return [dict(r) for r in self._deal_versions_as_of_cache[cache_key]]

        clauses = [
            "team_id = %s",
            "valid_during @> %s::timestamptz",
        ]
        params: list[Any] = [self.team_id, cutoff]
        if not include_deleted:
            clauses.append("NOT is_deleted")
        if norm_pid is not None:
            clauses.append("COALESCE(NULLIF(btrim(pipeline_id), ''), 'default') = %s")
            params.append(norm_pid)

        where_sql = " AND ".join(clauses)
        with self.rls_scope():
            rows = list(
                self.conn.execute(
                    f"""
                    SELECT
                      version_id,
                      source_system,
                      external_id,
                      external_id AS hubspot_id,
                      valid_from,
                      valid_to,
                      recorded_at,
                      is_deleted,
                      basis,
                      dealname,
                      pipeline_id,
                      dealstage_id,
                      dealstage,
                      amount,
                      calibrated_amount,
                      closedate,
                      createdate,
                      owner_id,
                      owner_email,
                      dealtype,
                      forecast_category,
                      segment,
                      primary_company_id,
                      revenue_fields,
                      is_fixture
                    FROM public.deal_versions
                    WHERE {where_sql}
                    ORDER BY source_system, external_id
                    """,
                    params,
                ).fetchall()
            )
        if caching:
            self._deal_versions_as_of_cache[cache_key] = rows
            return [dict(r) for r in rows]
        return [dict(r) for r in rows]

    def deal_versions_created_at_map(self) -> dict[str, Any]:
        """Return earliest recorded `createdate` per `external_id` across `public.deal_versions`."""
        if self.conn is None:
            return {}
        caching = self._rows_cache is not None
        if caching and self._deal_versions_created_at_cache is not None:
            return dict(self._deal_versions_created_at_cache)
        with self.rls_scope():
            rows = list(
                self.conn.execute(
                    """
                    SELECT external_id, MIN(createdate) AS createdate
                    FROM public.deal_versions
                    WHERE team_id = %s AND createdate IS NOT NULL
                    GROUP BY external_id
                    """,
                    (self.team_id,),
                ).fetchall()
            )
        result = {str(r["external_id"]): r["createdate"] for r in rows}
        if caching:
            self._deal_versions_created_at_cache = result
            return dict(result)
        return result

    def deal_versions_history_stream(
        self,
        properties: tuple[str, ...] = ("dealstage", "closedate", "amount"),
    ) -> list[dict[str, Any]]:
        """Derive ordered property-change events directly from `public.deal_versions`.

        Emits one `(hubspot_id, property_name, value, observed_at)` record per real
        change across contiguous non-deleted intervals (preserving live edits beyond
        HubSpot's 20-edit history cap and soft-deleted deals' prior history).
        """
        if self.conn is None:
            return []
        allowed_props = {"dealstage", "closedate", "amount", "hubspot_owner_id", "pipeline"}
        prop_key = tuple(sorted(p for p in properties if p in allowed_props))
        if not prop_key:
            return []
        with self.rls_scope():
            rows = list(
                self.conn.execute(
                    """
                    SELECT
                      source_system,
                      external_id,
                      valid_from,
                      is_deleted,
                      dealstage_id,
                      dealstage,
                      closedate,
                      amount,
                      owner_id,
                      pipeline_id
                    FROM public.deal_versions
                    WHERE team_id = %s
                    ORDER BY source_system, external_id, valid_from ASC
                    """,
                    (self.team_id,),
                ).fetchall()
            )

        events: list[dict[str, Any]] = []
        last_seen: dict[tuple[str, str, str], str] = {}
        for row in rows:
            if row.get("is_deleted"):
                continue
            src = str(row["source_system"])
            ext_id = str(row["external_id"])
            obs_at = row["valid_from"]
            values_map: dict[str, str | None] = {
                "dealstage": (
                    str(row["dealstage_id"]).strip()
                    if row.get("dealstage_id") not in (None, "")
                    else (str(row["dealstage"]).strip() if row.get("dealstage") not in (None, "") else None)
                ),
                "closedate": (
                    row["closedate"].isoformat()
                    if hasattr(row.get("closedate"), "isoformat")
                    else (str(row["closedate"]) if row.get("closedate") not in (None, "") else None)
                ),
                "amount": str(row["amount"]) if row.get("amount") is not None else None,
                "hubspot_owner_id": str(row["owner_id"]).strip() if row.get("owner_id") not in (None, "") else None,
                "pipeline": str(row["pipeline_id"]).strip() if row.get("pipeline_id") not in (None, "") else None,
            }
            for prop in prop_key:
                val = values_map.get(prop)
                if val is None or val == "":
                    continue
                key = (src, ext_id, prop)
                if last_seen.get(key) != val:
                    last_seen[key] = val
                    events.append(
                        {
                            "hubspot_id": ext_id,
                            "property_name": prop,
                            "value": val,
                            "observed_at": obs_at,
                        }
                    )
        return events

    def deal_created_at_map(self) -> dict[str, Any]:
        """Return earliest recorded deal_created_at per hubspot_id from deal_versions + deal_history_meta."""
        if self.conn is None:
            return {}
        caching = self._rows_cache is not None
        if caching and self._deal_created_at_cache is not None:
            return dict(self._deal_created_at_cache)
        result = self.deal_versions_created_at_map()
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
        for r in rows:
            hid = str(r["hubspot_id"])
            val = r["deal_created_at"]
            if hid not in result or (val is not None and result[hid] is not None and val < result[hid]):
                result[hid] = val
        if caching:
            self._deal_created_at_cache = result
            return dict(result)
        return result

    def earliest_history_at(self, pipeline_id: str | None = None) -> Any:
        """Return earliest observed timestamp across `deal_versions` and `deal_history_meta`."""
        if self.conn is None:
            return None
        cache_key = str(pipeline_id).strip() or "default" if pipeline_id is not None else "__all__"
        caching = self._rows_cache is not None
        if caching and cache_key in self._earliest_history_at_cache:
            return self._earliest_history_at_cache[cache_key]
        dv_earliest = self.earliest_deal_version_at(pipeline_id)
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
        meta_earliest = row["earliest"] if row else None
        candidates = [ts for ts in (dv_earliest, meta_earliest) if ts is not None]
        earliest = min(candidates) if candidates else None
        if caching:
            self._earliest_history_at_cache[cache_key] = earliest
        return earliest

    def deal_history_stream(
        self,
        properties: tuple[str, ...] = ("dealstage", "closedate", "amount"),
    ) -> list[dict[str, Any]]:
        """Single-pass ordered deal change stream: prefers `deal_versions`, falls back to `deal_property_history`."""
        allowed_props = {"dealstage", "closedate", "amount", "hubspot_owner_id", "pipeline"}
        prop_key = tuple(sorted(p for p in properties if p in allowed_props))
        if not prop_key:
            return []
        caching = self._rows_cache is not None
        if caching and prop_key in self._deal_history_stream_cache:
            return list(self._deal_history_stream_cache[prop_key])

        if self.has_deal_versions():
            rows = self.deal_versions_history_stream(properties=prop_key)
        else:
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
            conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(team_id))))))
            yield Reader(conn, team_id, actor=actor)
