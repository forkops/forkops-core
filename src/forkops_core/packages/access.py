"""Role enforcement, row-scope validation, and package member access control.

Uses `ActorContext` (resolved via `AuthScopeProvider`) and `public.package_members`
without any Supabase Auth or multi-tenant cloud table coupling.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from forkops_core.packages.errors import PackageError
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.protocols.auth import ActorContext

VALID_PACKAGE_ROLES: frozenset[str] = frozenset({"owner", "viewer"})
VALID_ROW_SCOPE_KEYS: frozenset[str] = frozenset({"owner_email", "segment", "pipeline_id"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+\Z")
_TITLE_SLUG_RE = re.compile(r"[^a-z0-9]+")


class AccessDeniedError(PackageError):
    """Explicit authorization denial for Viewer or non-owner callers."""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def normalize_email(email: str | None) -> str:
    if not isinstance(email, str):
        raise PackageError("Enter a valid email address")
    cleaned = email.strip().lower()
    if (
        not cleaned
        or len(cleaned) > 320
        or not _EMAIL_RE.fullmatch(cleaned)
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
    ):
        raise PackageError("Enter a valid email address")
    return cleaned


def validate_package_title(title: Any) -> str:
    """Validate a workspace package title (1..128 printable chars, never an official reserved slug)."""
    if not isinstance(title, str):
        raise PackageError("Package title must be a non-empty string")
    cleaned = " ".join(title.strip().split())
    if not cleaned or len(cleaned) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise PackageError("Package title must be 1..128 printable characters")
    normalized = _TITLE_SLUG_RE.sub("_", cleaned.lower()).strip("_")
    reserved = OFFICIAL_PACKAGE_NAMES | frozenset({"quota_pacing", "pipeline_coverage"})
    if normalized in reserved:
        raise PackageError(
            f"Choose a distinct package title; official name {cleaned!r} is reserved."
        )
    return cleaned


def validate_row_scope(row_scope: Any) -> dict[str, str]:
    """Validate optional Viewer row-level scoping filter (owner_email, segment, pipeline_id)."""
    if row_scope is None:
        return {}
    if not isinstance(row_scope, Mapping):
        raise PackageError("row_scope must be an object with optional keys: owner_email, segment, pipeline_id")
    extra = sorted(set(row_scope.keys()) - VALID_ROW_SCOPE_KEYS)
    if extra:
        raise PackageError(
            f"Unsupported row_scope key(s): {', '.join(extra)}; allowed: owner_email, segment, pipeline_id"
        )
    cleaned: dict[str, str] = {}
    for key, val in row_scope.items():
        if val is None:
            continue
        if not isinstance(val, str):
            raise PackageError(f"row_scope.{key} must be a string")
        text = val.strip()
        if not text:
            continue
        if key == "owner_email":
            cleaned[key] = normalize_email(text)
        else:
            if len(text) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
                raise PackageError(f"row_scope.{key} must be 1..128 printable characters")
            cleaned[key] = text
    return cleaned


def require_attributed_actor(actor: ActorContext, *, action: str = "modify workspace state") -> None:
    """Refuse unattributed writes when both `actor_email` and `actor_user_id` are unset (F-01)."""
    has_email = isinstance(actor.actor_email, str) and bool(actor.actor_email.strip())
    if not has_email and actor.actor_user_id is None:
        raise AccessDeniedError(
            f"An attributed actor identity (actor_email or actor_user_id) is required to {action}. "
            "Configure FORKOPS_LOCAL_EMAIL (or OIDC authentication)."
        )


def require_owner(actor: ActorContext, *, action: str = "perform this action") -> None:
    if actor.actor_role != "owner":
        raise AccessDeniedError(f"Only workspace owners can {action} (caller role: {actor.actor_role}).")


def require_writable(actor: ActorContext, *, action: str = "modify workspace state") -> None:
    if actor.is_read_only:
        raise AccessDeniedError(f"Workspace session is read-only and cannot {action}.")
    require_owner(actor, action=action)
    require_attributed_actor(actor, action=action)


class PackageAccessStore:
    """Tenant-scoped CRUD over `public.package_members`."""

    def __init__(self, conn: psycopg.Connection, team_id: UUID | str) -> None:
        self.conn = conn
        self.team_id = UUID(str(team_id))

    def list_members(self, package_name: str) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(
                """
                SELECT member_email, user_id, role, status, row_scope, granted_by, created_at, updated_at
                FROM public.package_members
                WHERE team_id = %s AND package_name = %s AND status = 'active'
                ORDER BY role ASC, member_email ASC
                """,
                (self.team_id, package_name),
            ).fetchall()
        return [
            {
                "email": r["member_email"],
                "user_id": str(r["user_id"]) if r["user_id"] else None,
                "role": r["role"],
                "status": r["status"],
                "row_scope": dict(r["row_scope"] or {}),
                "granted_by": r["granted_by"],
                "created_at": _iso(r["created_at"]),
                "updated_at": _iso(r["updated_at"]),
            }
            for r in rows
        ]

    def grant_member(
        self,
        *,
        package_name: str,
        email: str,
        role: str = "viewer",
        row_scope: Mapping[str, Any] | None = None,
        granted_by: str | None = None,
        user_id: UUID | None = None,
    ) -> dict[str, Any]:
        norm_email = normalize_email(email)
        if role not in VALID_PACKAGE_ROLES:
            raise PackageError("Role must be 'owner' or 'viewer'")
        scope = validate_row_scope(row_scope)
        with self.conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute(
                """
                INSERT INTO public.package_members (
                  team_id, package_name, member_email, user_id, role, status, row_scope, granted_by
                ) VALUES (%s, %s, %s, %s, %s, 'active', %s, %s)
                ON CONFLICT (team_id, package_name, member_email) DO UPDATE SET
                  user_id = COALESCE(EXCLUDED.user_id, public.package_members.user_id),
                  role = EXCLUDED.role,
                  status = 'active',
                  row_scope = EXCLUDED.row_scope,
                  granted_by = COALESCE(EXCLUDED.granted_by, public.package_members.granted_by),
                  updated_at = now()
                RETURNING member_email, user_id, role, status, row_scope, granted_by, created_at, updated_at
                """,
                (self.team_id, package_name, norm_email, user_id, role, Jsonb(scope), granted_by),
            ).fetchone()
        assert row is not None
        return {
            "email": row["member_email"],
            "user_id": str(row["user_id"]) if row["user_id"] else None,
            "role": row["role"],
            "status": row["status"],
            "row_scope": dict(row["row_scope"] or {}),
            "granted_by": row["granted_by"],
            "created_at": _iso(row["created_at"]),
            "updated_at": _iso(row["updated_at"]),
        }

    def revoke_member(self, *, package_name: str, email: str) -> bool:
        norm_email = normalize_email(email)
        cur = self.conn.execute(
            """
            UPDATE public.package_members
            SET status = 'revoked', updated_at = now()
            WHERE team_id = %s AND package_name = %s AND member_email = %s AND status = 'active'
            """,
            (self.team_id, package_name, norm_email),
        )
        return (cur.rowcount or 0) > 0

    def get_effective_row_scope(self, *, package_name: str, actor: ActorContext) -> dict[str, str]:
        """Resolve effective row_scope: Owners are unrestricted unless explicitly scoped; Viewers merge grant scope."""
        merged = validate_row_scope(actor.row_scope)
        if actor.actor_role == "owner":
            return merged
        actor_user_id = actor.actor_user_id
        actor_email = (actor.actor_email or "").strip().lower() or None
        if actor_user_id is None and actor_email is None:
            return merged
        with self.conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute(
                """
                SELECT row_scope FROM public.package_members
                WHERE team_id = %s
                  AND package_name = %s
                  AND status = 'active'
                  AND (
                    (%s::uuid IS NOT NULL AND user_id = %s::uuid)
                    OR (%s::text IS NOT NULL AND member_email = %s::text)
                  )
                ORDER BY (role = 'owner') DESC
                LIMIT 1
                """,
                (
                    self.team_id,
                    package_name,
                    actor_user_id,
                    actor_user_id,
                    actor_email,
                    actor_email,
                ),
            ).fetchone()
        if row and isinstance(row["row_scope"], Mapping):
            grant_scope = validate_row_scope(row["row_scope"])
            # Persisted DB grant scope always dominates over caller-supplied scope.
            return {**merged, **grant_scope}
        return merged

    def can_view_package(self, *, package_name: str, actor: ActorContext) -> bool:
        if actor.actor_role == "owner":
            return True
        if package_name in OFFICIAL_PACKAGE_NAMES:
            return True
        actor_user_id = actor.actor_user_id
        actor_email = (actor.actor_email or "").strip().lower() or None
        if actor_user_id is None and actor_email is None:
            return False
        with self.conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute(
                """
                SELECT 1 AS ok FROM public.package_members
                WHERE team_id = %s
                  AND package_name = %s
                  AND status = 'active'
                  AND (
                    (%s::uuid IS NOT NULL AND user_id = %s::uuid)
                    OR (%s::text IS NOT NULL AND member_email = %s::text)
                  )
                LIMIT 1
                """,
                (
                    self.team_id,
                    package_name,
                    actor_user_id,
                    actor_user_id,
                    actor_email,
                    actor_email,
                ),
            ).fetchone()
        return row is not None
