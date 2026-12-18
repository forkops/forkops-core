"""Single-tenant local auth provider (zero Supabase) + Zero-Auth Demo read-only provider.

Supports explicit local role & row-scope configuration (`FORKOPS_LOCAL_ROLE`,
`FORKOPS_LOCAL_EMAIL`, `FORKOPS_LOCAL_SCOPE_OWNER`, `FORKOPS_LOCAL_SCOPE_SEGMENT`,
`FORKOPS_LOCAL_SCOPE_PIPELINE`, with deprecated `FORKOPS_SIMULATE_*` aliases).
Defaults fail-closed to least-privileged `viewer` when no role is configured,
and raises `ValueError` on any unrecognized role string.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any, Literal
from uuid import UUID

from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import QueryError, Reader
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.protocols.auth import (
    VALID_ACTOR_ROLES,
    AccessDecision,
    ActorContext,
    ActorRole,
    CapabilityLevel,
)

DEFAULT_LOCAL_TEAM_ID = UUID("00000000-0000-0000-0000-000000000001")
DEMO_FAIRHARBOR_TEAM_ID = UUID("00000000-0000-0000-0000-000000000044")

_SCOPE_TIERS: dict[CapabilityLevel, frozenset[str]] = {
    "run": frozenset({"mcp:tools", "packages:run", "packages:draft", "packages:publish"}),
    "draft": frozenset({"mcp:tools", "packages:draft", "packages:publish"}),
    "publish": frozenset({"mcp:tools", "packages:publish"}),
}


def _clean_role(raw: str | None, *, default: ActorRole = "viewer") -> ActorRole:
    if raw is None:
        return default
    val = str(raw).strip().lower()
    if not val:
        return default
    if val in VALID_ACTOR_ROLES:
        return val  # type: ignore[return-value]
    raise ValueError(
        f"Unrecognized ForkOps actor role {raw!r}; expected one of: {', '.join(sorted(VALID_ACTOR_ROLES))}."
    )


def _clean_email(raw: str | None) -> str | None:
    val = str(raw or "").strip().lower()
    return val or None


class LocalSingleTenantAuthProvider:
    """Default Core `AuthScopeProvider` backed by vanilla PostgreSQL 16+ (zero Supabase)."""

    provider_id = "local_single_tenant"

    def __init__(
        self,
        *,
        database_url: str | None = None,
        team_id: UUID | None = None,
        actor_role: ActorRole | None = None,
        actor_email: str | None = None,
        actor_user_id: UUID | None = None,
        row_scope: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        pool: ConnectionPool | None = None,
    ) -> None:
        self._env = os.environ if env is None else env
        self._database_url = database_url
        self._team_id = team_id
        self._actor_role = _clean_role(actor_role, default="viewer") if actor_role is not None else None
        self._actor_email = actor_email
        self._actor_user_id = actor_user_id
        self._row_scope = dict(row_scope or {})
        self._pool = pool

    def _resolve_db_url(self) -> str:
        url = (self._database_url or self._env.get("DATABASE_URL") or "").strip()
        if not url:
            raise QueryError("DATABASE_URL is required for PostgreSQL-backed ForkOps Core operations")
        return url

    def _get_pool(self) -> ConnectionPool:
        if self._pool is None:
            self._pool = ConnectionPool(self._resolve_db_url())
        return self._pool

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()

    def resolve_actor(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        transport: Literal["stdio", "http"] = "stdio",
    ) -> ActorContext:
        del headers, transport
        if self._team_id is not None:
            team_id = self._team_id
        else:
            raw_tid = (self._env.get("FORKOPS_TEAM_ID") or "").strip()
            team_id = UUID(raw_tid) if raw_tid else DEFAULT_LOCAL_TEAM_ID

        raw_env_role = self._env.get("FORKOPS_LOCAL_ROLE")
        if raw_env_role is None or not str(raw_env_role).strip():
            raw_env_role = self._env.get("FORKOPS_SIMULATE_ROLE")
        role = self._actor_role if self._actor_role is not None else _clean_role(raw_env_role, default="viewer")
        email = _clean_email(
            self._actor_email
            if self._actor_email is not None
            else (
                self._env.get("FORKOPS_LOCAL_EMAIL")
                or self._env.get("FORKOPS_SIMULATE_EMAIL")
                or self._env.get("FORKOPS_ACTOR_EMAIL")
            )
        )
        scope: dict[str, str] = {}
        for key, primary_env_key, legacy_env_key in (
            ("owner_email", "FORKOPS_LOCAL_SCOPE_OWNER", "FORKOPS_SIMULATE_SCOPE_OWNER"),
            ("segment", "FORKOPS_LOCAL_SCOPE_SEGMENT", "FORKOPS_SIMULATE_SCOPE_SEGMENT"),
            ("pipeline_id", "FORKOPS_LOCAL_SCOPE_PIPELINE", "FORKOPS_SIMULATE_SCOPE_PIPELINE"),
        ):
            val = (
                self._row_scope.get(key)
                or self._env.get(primary_env_key)
                or self._env.get(legacy_env_key)
                or ""
            ).strip()
            if val:
                scope[key] = val.lower() if key in {"owner_email", "segment"} else val

        scopes = ("mcp:tools",) if role == "owner" else ("packages:run",)
        return ActorContext(
            team_id=team_id,
            actor_role=role,
            actor_email=email,
            actor_user_id=self._actor_user_id,
            scopes=scopes,
            row_scope=scope,
            permission_aware_sync=False,
            is_demo=False,
        )

    def check_capability(
        self,
        actor: ActorContext,
        level: CapabilityLevel,
    ) -> tuple[bool, str | None]:
        if actor.is_demo and level != "run":
            return False, "Zero-Auth Demo MCP is strictly read-only."
        allowed = _SCOPE_TIERS[level]
        if any(s in allowed for s in actor.scopes):
            return True, None
        return False, f"Actor role '{actor.actor_role}' does not have '{level}' capability."

    def check_package_access(
        self,
        reader: Any,
        actor: ActorContext,
        package_name: str,
        *,
        require_owner: bool = False,
    ) -> AccessDecision:
        if actor.actor_role == "owner":
            return AccessDecision(
                allowed=True,
                effective_role="owner",
                effective_row_scope=dict(actor.row_scope),
            )
        if require_owner:
            return AccessDecision(
                allowed=False,
                effective_role=actor.actor_role,
                effective_row_scope=dict(actor.row_scope),
                reason="Only workspace owners can modify, publish, or manage package access.",
            )
        # Enforce package_members fail-closed for revoked/non-member viewers on private forks;
        # DB grant_scope always dominates over caller-supplied row_scope.
        effective_scope = dict(actor.row_scope)
        is_official = package_name in OFFICIAL_PACKAGE_NAMES
        if reader is not None and getattr(reader, "conn", None) is not None:
            row = None
            actor_user_id = actor.actor_user_id
            actor_email = (actor.actor_email or "").strip().lower() or None
            if actor_user_id is not None or actor_email is not None:
                row = reader.conn.execute(
                    """
                    SELECT role, status, row_scope
                    FROM public.package_members
                    WHERE team_id = %s
                      AND package_name = %s
                      AND (
                        (%s::uuid IS NOT NULL AND user_id = %s::uuid)
                        OR (%s::text IS NOT NULL AND member_email = %s::text)
                      )
                    ORDER BY (status = 'revoked') DESC, (role = 'owner') DESC
                    LIMIT 1
                    """,
                    (
                        actor.team_id,
                        package_name,
                        actor_user_id,
                        actor_user_id,
                        actor_email,
                        actor_email,
                    ),
                ).fetchone()
            if row is not None:
                if str(row.get("status") or "").strip().lower() != "active":
                    return AccessDecision(
                        allowed=False,
                        effective_role=actor.actor_role,
                        effective_row_scope=effective_scope,
                        reason=f"Access to package '{package_name}' has been revoked.",
                    )
                if isinstance(row.get("row_scope"), Mapping):
                    for k in ("owner_email", "segment", "pipeline_id"):
                        v = str(row["row_scope"].get(k) or "").strip()
                        if v:
                            effective_scope[k] = v.lower() if k in {"owner_email", "segment"} else v
                return AccessDecision(
                    allowed=True,
                    effective_role=actor.actor_role,
                    effective_row_scope=effective_scope,
                )
            if not is_official:
                return AccessDecision(
                    allowed=False,
                    effective_role=actor.actor_role,
                    effective_row_scope=effective_scope,
                    reason=f"Access denied for private workspace package '{package_name}'.",
                )
        elif not is_official and not actor.is_demo:
            return AccessDecision(
                allowed=False,
                effective_role=actor.actor_role,
                effective_row_scope=effective_scope,
                reason=f"Access denied for private workspace package '{package_name}'.",
            )
        return AccessDecision(
            allowed=True,
            effective_role=actor.actor_role,
            effective_row_scope=effective_scope,
        )

    @contextmanager
    def open_reader(self, actor: ActorContext):
        pool = self._get_pool()
        with pool.transaction(read_only=True, team_id=actor.team_id) as conn:
            yield Reader(conn, actor.team_id, actor=actor)

    @contextmanager
    def open_writer(self, actor: ActorContext):
        if actor.is_demo:
            raise QueryError("Zero-Auth Demo MCP does not permit write transactions.")
        pool = self._get_pool()
        with pool.transaction(read_only=False, team_id=actor.team_id) as conn:
            yield Reader(conn, actor.team_id, actor=actor)


class DemoReadOnlyAuthProvider(LocalSingleTenantAuthProvider):
    """Strictly read-only Zero-Auth Demo MCP provider over synthetic FairHarbor fixtures."""

    provider_id = "demo_readonly"

    def __init__(self, *, database_url: str | None = None, pool: ConnectionPool | None = None) -> None:
        super().__init__(
            database_url=database_url,
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role="viewer",
            actor_email="demo@fairharbor.example",
            pool=pool,
        )

    def resolve_actor(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        transport: Literal["stdio", "http"] = "stdio",
    ) -> ActorContext:
        del headers, transport
        return ActorContext(
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role="viewer",
            actor_email="demo@fairharbor.example",
            scopes=("packages:run",),
            row_scope={},
            permission_aware_sync=False,
            is_demo=True,
        )
