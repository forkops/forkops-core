"""Immutable workspace package, draft, access, and run persistence over `0001_core_v1.sql`."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from forkops_core.packages.errors import PackageStoreError, VersionConflict, package_name
from forkops_core.packages.overrides import compute_spec_overrides
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.time import utcnow

VERSION_RE = re.compile(r"^v([1-9][0-9]{0,30})\Z")
MAX_DISPLAY_TITLE_CHARS = 128


def _table_has_column(conn: Any, table_name: str, column_name: str) -> bool:
    """Return True when `public.<table_name>` has `<column_name>` (safe across pre/post-0010 DBs)."""
    try:
        row = conn.execute(
            """
            SELECT 1
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = %s
              AND a.attname = %s
              AND a.attnum > 0
              AND NOT a.attisdropped
            LIMIT 1
            """,
            (table_name, column_name),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _auto_compute_overrides(extends: str | None, definition: Mapping[str, Any]) -> dict[str, Any] | None:
    """Auto-compute sparse ID-keyed overrides against an official upstream spec when `extends` is set."""
    if not extends:
        return None
    base_slug = extends.split("@", 1)[0].strip()
    if base_slug not in OFFICIAL_PACKAGE_NAMES:
        return None
    try:
        from forkops_core.mcp.executor import load_official_spec

        base_spec = load_official_spec(base_slug)
        return compute_spec_overrides(base_spec, definition)
    except Exception:
        return None


def clean_display_title(title: Any) -> str | None:
    if title is None:
        return None
    if not isinstance(title, str):
        raise PackageStoreError("Package title must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in title):
        raise PackageStoreError("Package title contains disallowed control characters")
    cleaned = title.strip()
    if not cleaned:
        raise PackageStoreError("Package title must be non-empty")
    if len(cleaned) > MAX_DISPLAY_TITLE_CHARS:
        raise PackageStoreError(f"Package title must be at most {MAX_DISPLAY_TITLE_CHARS} characters")
    return cleaned


def _normalize_row_scope(row_scope: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(row_scope, Mapping):
        return {}
    out: dict[str, str] = {}
    for key in ("owner_email", "segment", "pipeline_id"):
        val = str(row_scope.get(key) or "").strip()
        if val:
            out[key] = val.lower() if key in {"owner_email", "segment"} else val
    return out


class PackageStore:
    """Tenant-scoped insert-only package persistence on vanilla PostgreSQL 16+."""

    def __init__(self, conn: psycopg.Connection[Any], team_id: UUID) -> None:
        self.conn = conn
        self.team_id = UUID(str(team_id))

    def next_version(self, pkg_slug: str) -> str:
        rows = self.conn.execute(
            "SELECT version FROM public.workspace_package_versions WHERE team_id = %s AND package_name = %s",
            (self.team_id, pkg_slug),
        ).fetchall()
        highest = 0
        for row in rows:
            m = VERSION_RE.fullmatch(str(row["version"]))
            if m:
                highest = max(highest, int(m.group(1)))
        return f"v{highest + 1}"

    def save_version(
        self,
        *,
        name: str,
        definition: Mapping[str, Any],
        definition_yaml: str,
        context_yaml: str | None = None,
        health_contract: Mapping[str, Any] | None = None,
        lock_manifest: Mapping[str, Any] | None = None,
        overrides: Mapping[str, Any] | None = None,
        note: str | None = None,
        created_by: str | None = None,
        activate: bool = True,
        display_title: str | None = None,
        is_workspace_default: bool = False,
    ) -> dict[str, Any]:
        slug = package_name(name)
        if slug in OFFICIAL_PACKAGE_NAMES:
            raise PackageStoreError(f"Official package name {slug!r} cannot be overwritten as a workspace fork")
        title = clean_display_title(display_title or definition.get("title") or slug) or slug
        extends = str(definition.get("extends") or "").strip() or None
        version = self.next_version(slug)
        now = utcnow()
        resolved_overrides: dict[str, Any] | None = (
            dict(overrides)
            if isinstance(overrides, Mapping)
            else _auto_compute_overrides(extends, definition)
        )
        has_overrides_col = _table_has_column(self.conn, "workspace_package_versions", "overrides")

        try:
            if has_overrides_col:
                self.conn.execute(
                    """
                    INSERT INTO public.workspace_package_versions (
                      team_id, package_name, version, schema_version, extends, title,
                      definition, definition_yaml, context_yaml, health_contract, lock_manifest,
                      overrides, note, created_by, created_at
                    )
                    VALUES (%s, %s, %s, 2, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.team_id,
                        slug,
                        version,
                        extends,
                        title,
                        Jsonb(dict(definition)),
                        definition_yaml,
                        context_yaml,
                        Jsonb(dict(health_contract or {})),
                        Jsonb(dict(lock_manifest or {})),
                        Jsonb(resolved_overrides) if resolved_overrides is not None else None,
                        note,
                        created_by,
                        now,
                    ),
                )
            else:
                self.conn.execute(
                    """
                    INSERT INTO public.workspace_package_versions (
                      team_id, package_name, version, schema_version, extends, title,
                      definition, definition_yaml, context_yaml, health_contract, lock_manifest,
                      note, created_by, created_at
                    )
                    VALUES (%s, %s, %s, 2, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.team_id,
                        slug,
                        version,
                        extends,
                        title,
                        Jsonb(dict(definition)),
                        definition_yaml,
                        context_yaml,
                        Jsonb(dict(health_contract or {})),
                        Jsonb(dict(lock_manifest or {})),
                        note,
                        created_by,
                        now,
                    ),
                )
        except psycopg.errors.UniqueViolation:
            raise VersionConflict(f"Concurrent version write for {slug}@{version}") from None

        if activate:
            if is_workspace_default:
                self.conn.execute(
                    "UPDATE public.workspace_package_active SET is_workspace_default = false WHERE team_id = %s",
                    (self.team_id,),
                )
            self.conn.execute(
                """
                INSERT INTO public.workspace_package_active
                  (team_id, package_name, active_version, display_title, is_workspace_default, archived_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, NULL, %s)
                ON CONFLICT (team_id, package_name) DO UPDATE SET
                  active_version = EXCLUDED.active_version,
                  display_title = COALESCE(EXCLUDED.display_title, workspace_package_active.display_title),
                  is_workspace_default = CASE
                    WHEN EXCLUDED.is_workspace_default THEN true
                    ELSE workspace_package_active.is_workspace_default
                  END,
                  archived_at = NULL,
                  updated_at = EXCLUDED.updated_at
                """,
                (self.team_id, slug, version, title, is_workspace_default, now),
            )

        self.audit(slug, "publish_version", actor_email=created_by, version=version, details={"note": note})
        return {
            "package_name": slug,
            "version": version,
            "citation": f"{slug}@{version}",
            "title": title,
            "created_at": now,
        }

    def get_version(self, name: str, version: str | None = None) -> dict[str, Any] | None:
        slug = package_name(name)
        if version is None:
            active = self.conn.execute(
                """
                SELECT active_version, display_title, is_workspace_default, archived_at
                FROM public.workspace_package_active
                WHERE team_id = %s AND package_name = %s
                """,
                (self.team_id, slug),
            ).fetchone()
            if not active:
                return None
            version = active["active_version"]
        row = self.conn.execute(
            """
            SELECT v.*, a.active_version, a.display_title, a.is_workspace_default, a.archived_at
            FROM public.workspace_package_versions v
            LEFT JOIN public.workspace_package_active a
              ON a.team_id = v.team_id AND a.package_name = v.package_name
            WHERE v.team_id = %s AND v.package_name = %s AND v.version = %s
            """,
            (self.team_id, slug, version),
        ).fetchone()
        return dict(row) if row else None

    def list_packages(
        self,
        *,
        include_archived: bool = False,
        include_definition: bool = False,
    ) -> list[dict[str, Any]]:
        clause = "" if include_archived else "AND a.archived_at IS NULL"
        extra_cols = ", v.definition" if include_definition else ""
        rows = self.conn.execute(
            f"""
            SELECT a.package_name, a.active_version, COALESCE(a.display_title, v.title) AS title,
                   a.is_workspace_default, a.archived_at, a.updated_at, v.extends, v.note, v.created_by{extra_cols}
            FROM public.workspace_package_active a
            JOIN public.workspace_package_versions v
              ON v.team_id = a.team_id AND v.package_name = a.package_name AND v.version = a.active_version
            WHERE a.team_id = %s {clause}
            ORDER BY a.is_workspace_default DESC, a.package_name ASC
            """,
            (self.team_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def save_draft(
        self,
        *,
        name: str,
        updated_by: str,
        definition: Mapping[str, Any],
        definition_yaml: str,
        context_yaml: str | None = None,
        base_version: str | None = None,
        lock_manifest: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        slug = package_name(name)
        actor_key = str(updated_by or "").strip()
        if not actor_key:
            raise PackageStoreError("updated_by is required to save a private draft")
        now = utcnow()
        self.conn.execute(
            """
            INSERT INTO public.workspace_package_drafts
              (team_id, package_name, updated_by, base_version, definition, definition_yaml, context_yaml, lock_manifest, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_id, package_name, updated_by) DO UPDATE SET
              base_version = EXCLUDED.base_version,
              definition = EXCLUDED.definition,
              definition_yaml = EXCLUDED.definition_yaml,
              context_yaml = EXCLUDED.context_yaml,
              lock_manifest = EXCLUDED.lock_manifest,
              updated_at = EXCLUDED.updated_at
            """,
            (
                self.team_id,
                slug,
                actor_key,
                base_version,
                Jsonb(dict(definition)),
                definition_yaml,
                context_yaml,
                Jsonb(dict(lock_manifest or {})),
                now,
            ),
        )
        return {"package_name": slug, "updated_by": actor_key, "updated_at": now}

    def get_draft(self, name: str, *, updated_by: str) -> dict[str, Any] | None:
        slug = package_name(name)
        row = self.conn.execute(
            """
            SELECT * FROM public.workspace_package_drafts
            WHERE team_id = %s AND package_name = %s AND updated_by = %s
            """,
            (self.team_id, slug, updated_by.strip()),
        ).fetchone()
        return dict(row) if row else None

    def discard_draft(self, name: str, *, updated_by: str) -> bool:
        slug = package_name(name)
        res = self.conn.execute(
            """
            DELETE FROM public.workspace_package_drafts
            WHERE team_id = %s AND package_name = %s AND updated_by = %s
            """,
            (self.team_id, slug, updated_by.strip()),
        )
        return bool(res.rowcount)

    def set_active_version(self, name: str, version: str, *, actor_email: str | None = None) -> dict[str, Any]:
        slug = package_name(name)
        exists = self.get_version(slug, version)
        if not exists:
            raise PackageStoreError(f"Package version {slug}@{version} does not exist")
        now = utcnow()
        self.conn.execute(
            """
            UPDATE public.workspace_package_active
            SET active_version = %s, updated_at = %s
            WHERE team_id = %s AND package_name = %s
            """,
            (version, now, self.team_id, slug),
        )
        self.audit(slug, "set_active_version", actor_email=actor_email, version=version)
        return {"package_name": slug, "active_version": version}

    def record_run(
        self,
        *,
        package: str,
        version: str,
        outputs: Sequence[Mapping[str, Any]],
        row_scope: Mapping[str, Any] | None = None,
        executed_by_user_id: UUID | None = None,
        executed_by_email: str | None = None,
        scenario_name: str | None = None,
        params: Mapping[str, Any] | None = None,
        selection: Mapping[str, Any] | None = None,
        snapshot_id: UUID | None = None,
        headline: str | None = None,
        status: str = "completed",
        completed_at: datetime | None = None,
        rulebook_version: int | None = None,
        parent_package_version: str | None = None,
        applied_rules_digest: str | None = None,
        rule_impacts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    ) -> UUID:
        out_list = [dict(o) for o in outputs]
        payload_bytes = len(json.dumps(out_list, default=str).encode("utf-8"))
        done = completed_at or utcnow()
        has_lineage = _table_has_column(self.conn, "package_runs", "rulebook_version")
        if has_lineage:
            clean_rb_ver = int(rulebook_version) if rulebook_version is not None else None
            clean_parent = str(parent_package_version).strip() or None if parent_package_version else None
            clean_digest = str(applied_rules_digest).strip() or None if applied_rules_digest else None
            impacts_param = Jsonb(rule_impacts) if rule_impacts is not None else None
            run_id: UUID = self.conn.execute(
                """
                INSERT INTO public.package_runs (
                  team_id, package_name, package_version, scenario_name, params, selection,
                  row_scope, executed_by_user_id, executed_by_email, snapshot_id,
                  status, headline, outputs, payload_bytes, started_at, completed_at,
                  rulebook_version, parent_package_version, applied_rules_digest, rule_impacts
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING run_id
                """,
                (
                    self.team_id,
                    package_name(package),
                    version,
                    scenario_name,
                    Jsonb(dict(params or {})),
                    Jsonb(dict(selection or {})),
                    Jsonb(_normalize_row_scope(row_scope)),
                    executed_by_user_id,
                    executed_by_email.strip().lower() if executed_by_email else None,
                    snapshot_id,
                    status,
                    headline,
                    Jsonb(out_list),
                    payload_bytes,
                    done,
                    done if status == "completed" else None,
                    clean_rb_ver,
                    clean_parent,
                    clean_digest,
                    impacts_param,
                ),
            ).fetchone()["run_id"]
            return run_id

        run_id = self.conn.execute(
            """
            INSERT INTO public.package_runs (
              team_id, package_name, package_version, scenario_name, params, selection,
              row_scope, executed_by_user_id, executed_by_email, snapshot_id,
              status, headline, outputs, payload_bytes, started_at, completed_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING run_id
            """,
            (
                self.team_id,
                package_name(package),
                version,
                scenario_name,
                Jsonb(dict(params or {})),
                Jsonb(dict(selection or {})),
                Jsonb(_normalize_row_scope(row_scope)),
                executed_by_user_id,
                executed_by_email.strip().lower() if executed_by_email else None,
                snapshot_id,
                status,
                headline,
                Jsonb(out_list),
                payload_bytes,
                done,
                done if status == "completed" else None,
            ),
        ).fetchone()["run_id"]
        return run_id

    def audit(
        self,
        package: str,
        action: str,
        *,
        actor_id: str | None = None,
        actor_email: str | None = None,
        version: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO public.package_audit_log
              (team_id, package_name, action, actor_id, actor_email, version, details)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                self.team_id,
                package,
                action,
                actor_id,
                actor_email,
                version,
                Jsonb(dict(details or {})),
            ),
        )
