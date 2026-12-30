"""Workspace Semantic Profile & Versioned Rulebook read/write service.

Reads/writes immutable rows in `public.workspace_rulebook_versions` (0010 migration)
while maintaining 100% backwards compatibility with `public.workspace_semantic_profile`
(synced automatically via trigger on 0010 DBs, or direct upsert fallback on pre-0010 DBs).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from psycopg.types.json import Jsonb

from forkops_core.db.reader import QueryError, Reader
from forkops_core.packages.access import require_writable
from forkops_core.packages.engine_helpers import fetch_latest_rulebook_row, fetch_rulebook_versions
from forkops_core.packages.semantic_profile import (
    resolve_rulebook,
    validate_close_date_field,
    validate_dimension_mappings,
    validate_segment_definitions,
    validate_shared_rules,
)
from forkops_core.time import canonicalize_timezone, utcnow, validate_fy_start_month

_CURRENCY_RE = re.compile(r"^[A-Z]{3}\Z")
_IDENT_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}\Z")


def _clean_str_list(raw: Any, *, field: str, lowercase: bool = False) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise QueryError(f"{field} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        val = str(item or "").strip()
        if not val:
            continue
        norm = val.lower() if lowercase else val
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _has_rulebook_table(conn: Any) -> bool:
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT to_regclass('public.workspace_rulebook_versions') AS reg"
        ).fetchone()
        return bool(row and row.get("reg") is not None)
    except Exception:
        return False


def list_rulebook_versions(reader: Reader, *, limit: int = 20) -> list[dict[str, Any]]:
    """List immutable Workspace Rulebook versions newest-first."""
    rows = fetch_rulebook_versions(reader, limit=limit)
    out: list[dict[str, Any]] = []
    for row in rows:
        created = row.get("created_at")
        out.append(
            {
                "version": int(row["version"]),
                "profile": dict(row.get("profile") or {}),
                "shared_rules": list(row.get("shared_rules") or []),
                "note": row.get("note"),
                "created_by": row.get("created_by"),
                "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
            }
        )
    return out


def get_rulebook_version(reader: Reader, *, version: int | None = None) -> dict[str, Any] | None:
    """Return a resolved immutable Workspace Rulebook version (latest when `version is None`)."""
    raw = fetch_latest_rulebook_row(reader, version=version)
    if raw is None:
        if version is not None:
            return None
        legacy = reader.semantic_profile() or {}
        if not legacy:
            return None
        return resolve_rulebook(None, fallback_profile=legacy)
    return resolve_rulebook(raw, fallback_profile=reader.semantic_profile())


def get_workspace_profile(reader: Reader) -> dict[str, Any]:
    """Return canonical workspace Rulebook / calibration profile, calendar settings, and pipelines."""
    ws = reader.workspace() or {}
    legacy_prof = reader.semantic_profile() or {}
    rb_row = fetch_latest_rulebook_row(reader)
    rb_profile = dict(rb_row.get("profile") or {}) if isinstance(rb_row, Mapping) else {}
    # Prefer versioned Rulebook fields when present; fall back to synced workspace_semantic_profile.
    prof = {**legacy_prof, **rb_profile} if rb_profile else legacy_prof
    tz_name = canonicalize_timezone(ws.get("timezone"))
    fy_month = validate_fy_start_month(prof.get("fiscal_year_start_month"))
    stages = reader.rows("pipeline_stages")
    pipelines: dict[str, dict[str, Any]] = {}
    for st in stages:
        pid = str(st.get("pipeline_id") or "default")
        entry = pipelines.setdefault(
            pid,
            {
                "pipeline_id": pid,
                "label": st.get("pipeline_label") or pid,
                "is_default": bool(st.get("is_default_pipeline")),
                "stages": [],
            },
        )
        entry["stages"].append(
            {
                "stage_id": st.get("stage_id"),
                "label": st.get("stage_label"),
                "stage_class": st.get("stage_class"),
                "display_order": st.get("display_order"),
            }
        )

    calibration_status = str(
        prof.get("calibration_status")
        or legacy_prof.get("calibration_status")
        or "uncalibrated"
    )
    created_at = rb_row.get("created_at") if isinstance(rb_row, Mapping) else None
    return {
        "team_id": str(reader.team_id),
        "workspace_name": ws.get("name") or "ForkOps Workspace",
        "timezone": tz_name,
        "fiscal_year_start_month": fy_month,
        "revenue_field": str(prof.get("revenue_field") or "amount"),
        "close_date_field": prof.get("close_date_field"),
        "currency_code": prof.get("currency_code") or "USD",
        "default_pipeline_id": prof.get("default_pipeline_id"),
        "excluded_deal_types": list(prof.get("excluded_deal_types") or []),
        "excluded_stage_ids": list(prof.get("excluded_stage_ids") or []),
        "excluded_owner_emails": list(prof.get("excluded_owner_emails") or []),
        "dimension_mappings": dict(prof.get("dimension_mappings") or {}),
        "segments": dict(prof.get("segments") or {}),
        "shared_rules": list(rb_row.get("shared_rules") or []) if isinstance(rb_row, Mapping) else [],
        "rulebook_version": int(rb_row["version"]) if isinstance(rb_row, Mapping) and rb_row.get("version") is not None else None,
        "rulebook_note": rb_row.get("note") if isinstance(rb_row, Mapping) else None,
        "rulebook_created_by": rb_row.get("created_by") if isinstance(rb_row, Mapping) else None,
        "rulebook_created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "calibration": {
            "status": calibration_status,
            "show_banner": calibration_status != "owner_confirmed",
            "evidence": dict(prof.get("calibration_evidence") or legacy_prof.get("calibration_evidence") or {}),
        },
        "pipelines": list(pipelines.values()),
    }


def save_workspace_profile(
    writer: Reader,
    *,
    timezone: str | None = None,
    fiscal_year_start_month: int | None = None,
    revenue_field: str | None = None,
    close_date_field: str | None = None,
    currency_code: str | None = None,
    default_pipeline_id: str | None = None,
    excluded_deal_types: Sequence[str] | None = None,
    excluded_stage_ids: Sequence[str] | None = None,
    excluded_owner_emails: Sequence[str] | None = None,
    dimension_mappings: Mapping[str, Any] | None = None,
    segments: Mapping[str, Any] | None = None,
    shared_rules: Sequence[Mapping[str, Any]] | None = None,
    note: str | None = None,
    confirm: bool = True,
) -> dict[str, Any]:
    """Validate and persist a new immutable Workspace Rulebook version + synced semantic profile (Owner-only)."""
    require_writable(writer.actor, action="save workspace calibration profile")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to save workspace profile")

    current = get_workspace_profile(writer)
    now = utcnow()

    if timezone is not None:
        tz_clean = canonicalize_timezone(timezone)
        writer.conn.execute(
            """
            INSERT INTO public.workspaces (team_id, timezone, updated_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (team_id) DO UPDATE SET
              timezone = EXCLUDED.timezone,
              updated_at = EXCLUDED.updated_at
            """,
            (writer.team_id, tz_clean, now),
        )
    else:
        writer.conn.execute(
            """
            INSERT INTO public.workspaces (team_id)
            VALUES (%s)
            ON CONFLICT (team_id) DO NOTHING
            """,
            (writer.team_id,),
        )

    fy_month = (
        validate_fy_start_month(fiscal_year_start_month)
        if fiscal_year_start_month is not None
        else current["fiscal_year_start_month"]
    )
    rev_field = (
        str(revenue_field).strip()
        if revenue_field is not None
        else current["revenue_field"]
    )
    if not _IDENT_RE.fullmatch(rev_field):
        raise QueryError("revenue_field must be a valid property identifier (1..128 chars)")

    try:
        close_field = (
            validate_close_date_field(close_date_field)
            if close_date_field is not None
            else current.get("close_date_field")
        )
    except ValueError as exc:
        raise QueryError(str(exc)) from None

    curr = (
        str(currency_code).strip().upper()
        if currency_code is not None
        else (current["currency_code"] or "USD")
    )
    if not _CURRENCY_RE.fullmatch(curr):
        raise QueryError("currency_code must be a 3-letter ISO-4217 code (e.g. USD, EUR, GBP)")

    pipe_id = (
        (str(default_pipeline_id).strip() or None)
        if default_pipeline_id is not None
        else current["default_pipeline_id"]
    )
    excl_types = (
        _clean_str_list(excluded_deal_types, field="excluded_deal_types")
        if excluded_deal_types is not None
        else current["excluded_deal_types"]
    )
    excl_stages = (
        _clean_str_list(excluded_stage_ids, field="excluded_stage_ids")
        if excluded_stage_ids is not None
        else current["excluded_stage_ids"]
    )
    excl_owners = (
        _clean_str_list(excluded_owner_emails, field="excluded_owner_emails", lowercase=True)
        if excluded_owner_emails is not None
        else current["excluded_owner_emails"]
    )
    try:
        dim_map = (
            validate_dimension_mappings(dimension_mappings)
            if dimension_mappings is not None
            else dict(current["dimension_mappings"])
        )
        seg_defs = (
            validate_segment_definitions(segments)
            if segments is not None
            else dict(current.get("segments") or {})
        )
        rules_clean = (
            validate_shared_rules(shared_rules)
            if shared_rules is not None
            else list(current.get("shared_rules") or [])
        )
    except ValueError as exc:
        raise QueryError(str(exc)) from None

    cal_status = "owner_confirmed" if confirm else current["calibration"]["status"]
    actor_email = (getattr(writer.actor, "actor_email", None) or "").strip().lower() or None
    clean_note = str(note).strip()[:500] if isinstance(note, str) and note.strip() else None

    if _has_rulebook_table(writer.conn):
        next_ver_row = writer.conn.execute(
            """
            SELECT COALESCE(MAX(version), 0)::int + 1 AS next_version
            FROM public.workspace_rulebook_versions
            WHERE team_id = %s
            """,
            (writer.team_id,),
        ).fetchone()
        next_version = int((next_ver_row or {}).get("next_version") or 1)
        profile_payload: dict[str, Any] = {
            "fiscal_year_start_month": fy_month,
            "revenue_field": rev_field,
            "close_date_field": close_field,
            "currency_code": curr,
            "default_pipeline_id": pipe_id,
            "excluded_deal_types": excl_types,
            "excluded_stage_ids": excl_stages,
            "excluded_owner_emails": excl_owners,
            "dimension_mappings": dim_map,
            "segments": seg_defs,
            "calibration_status": cal_status,
            "calibration_evidence": dict(current["calibration"].get("evidence") or {}),
        }
        writer.conn.execute(
            """
            INSERT INTO public.workspace_rulebook_versions (
              team_id, version, profile, shared_rules, note, created_by, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                writer.team_id,
                next_version,
                Jsonb(profile_payload),
                Jsonb(rules_clean),
                clean_note,
                actor_email,
                now,
            ),
        )
        # Ensure calibration_status & timestamps stay aligned even if trigger syncs core subset.
        writer.conn.execute(
            """
            INSERT INTO public.workspace_semantic_profile (
              team_id, fiscal_year_start_month, revenue_field, currency_code, default_pipeline_id,
              excluded_deal_types, excluded_stage_ids, excluded_owner_emails, dimension_mappings,
              calibration_status, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_id) DO UPDATE SET
              fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
              revenue_field = EXCLUDED.revenue_field,
              currency_code = EXCLUDED.currency_code,
              default_pipeline_id = EXCLUDED.default_pipeline_id,
              excluded_deal_types = EXCLUDED.excluded_deal_types,
              excluded_stage_ids = EXCLUDED.excluded_stage_ids,
              excluded_owner_emails = EXCLUDED.excluded_owner_emails,
              dimension_mappings = EXCLUDED.dimension_mappings,
              calibration_status = EXCLUDED.calibration_status,
              updated_at = EXCLUDED.updated_at
            """,
            (
                writer.team_id,
                fy_month,
                rev_field,
                curr,
                pipe_id,
                excl_types,
                excl_stages,
                excl_owners,
                Jsonb(dim_map),
                cal_status,
                now,
            ),
        )
    else:
        writer.conn.execute(
            """
            INSERT INTO public.workspace_semantic_profile (
              team_id, fiscal_year_start_month, revenue_field, currency_code, default_pipeline_id,
              excluded_deal_types, excluded_stage_ids, excluded_owner_emails, dimension_mappings,
              calibration_status, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_id) DO UPDATE SET
              fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
              revenue_field = EXCLUDED.revenue_field,
              currency_code = EXCLUDED.currency_code,
              default_pipeline_id = EXCLUDED.default_pipeline_id,
              excluded_deal_types = EXCLUDED.excluded_deal_types,
              excluded_stage_ids = EXCLUDED.excluded_stage_ids,
              excluded_owner_emails = EXCLUDED.excluded_owner_emails,
              dimension_mappings = EXCLUDED.dimension_mappings,
              calibration_status = EXCLUDED.calibration_status,
              updated_at = EXCLUDED.updated_at
            """,
            (
                writer.team_id,
                fy_month,
                rev_field,
                curr,
                pipe_id,
                excl_types,
                excl_stages,
                excl_owners,
                Jsonb(dim_map),
                cal_status,
                now,
            ),
        )

    updated = get_workspace_profile(writer)
    updated["saved"] = True
    return updated
