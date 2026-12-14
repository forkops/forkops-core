"""Auth & row-scope driver protocol (`AuthScopeProvider`) decoupling Core from Supabase/Cloud OAuth."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import UUID

ActorRole = Literal["owner", "member", "viewer"]
CapabilityLevel = Literal["run", "draft", "publish"]

VALID_ACTOR_ROLES: frozenset[str] = frozenset({"owner", "member", "viewer"})


@dataclass(frozen=True)
class ActorContext:
    team_id: UUID
    actor_role: ActorRole
    actor_email: str | None = None
    actor_user_id: UUID | None = None
    scopes: tuple[str, ...] = ("mcp:tools",)
    row_scope: Mapping[str, str] = field(default_factory=dict)
    permission_aware_sync: bool = False
    is_demo: bool = False

    @property
    def is_read_only(self) -> bool:
        return self.is_demo or self.actor_role != "owner"


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    effective_role: ActorRole
    effective_row_scope: Mapping[str, str] = field(default_factory=dict)
    reason: str | None = None


@runtime_checkable
class AuthScopeProvider(Protocol):
    """Resolves caller identity, role, row_scope, and consistent DB transactions."""

    provider_id: str

    def resolve_actor(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        transport: Literal["stdio", "http"] = "stdio",
    ) -> ActorContext: ...

    def check_capability(
        self,
        actor: ActorContext,
        level: CapabilityLevel,
    ) -> tuple[bool, str | None]: ...

    def check_package_access(
        self,
        reader: Any,
        actor: ActorContext,
        package_name: str,
        *,
        require_owner: bool = False,
    ) -> AccessDecision: ...

    def open_reader(self, actor: ActorContext) -> AbstractContextManager[Any]: ...

    def open_writer(self, actor: ActorContext) -> AbstractContextManager[Any]: ...
