"""Workspace Semantic Profile & calibration read/write service over `0001_core_v1.sql`."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from psycopg.types.json import Jsonb

from forkops_core.db.reader import QueryError, Reader
from forkops_core.packages.access import require_writable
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


def get_workspace_profile(reader: Reader) -> dict[str, Any]:
    """Return canonical workspace calibration profile, calendar settings, and discovered pipelines."""
    ws = reader.workspace() or {}
    prof = reader.semantic_profile() or {}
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

    calibration_status = str(prof.get("calibration_status") or "uncalibrated")
    return {
        "team_id": str(reader.team_id),
        "workspace_name": ws.get("name") or "ForkOps Workspace",
        "timezone": tz_name,
        "fiscal_year_start_month": fy_month,
        "revenue_field": str(prof.get("revenue_field") or "amount"),
        "currency_code": prof.get("currency_code") or "USD",
        "default_pipeline_id": prof.get("default_pipeline_id"),
        "excluded_deal_types": list(prof.get("excluded_deal_types") or []),
        "excluded_stage_ids": list(prof.get("excluded_stage_ids") or []),
        "excluded_owner_emails": list(prof.get("excluded_owner_emails") or []),
        "dimension_mappings": dict(prof.get("dimension_mappings") or {}),
        "calibration": {
            "status": calibration_status,
            "show_banner": calibration_status != "owner_confirmed",
            "evidence": dict(prof.get("calibration_evidence") or {}),
        },
        "pipelines": list(pipelines.values()),
    }


def save_workspace_profile(
    writer: Reader,
    *,
    timezone: str | None = None,
    fiscal_year_start_month: int | None = None,
    revenue_field: str | None = None,
    currency_code: str | None = None,
    default_pipeline_id: str | None = None,
    excluded_deal_types: Sequence[str] | None = None,
    excluded_stage_ids: Sequence[str] | None = None,
    excluded_owner_emails: Sequence[str] | None = None,
    dimension_mappings: Mapping[str, Any] | None = None,
    confirm: bool = True,
) -> dict[str, Any]:
    """Validate and persist workspace semantic profile and timezone changes (Owner-only)."""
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
    dim_map = (
        dict(dimension_mappings)
        if isinstance(dimension_mappings, Mapping)
        else current["dimension_mappings"]
    )
    cal_status = "owner_confirmed" if confirm else current["calibration"]["status"]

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
