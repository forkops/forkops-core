"""Core persistence, validation, snapshot capture, and version diffing for Unified Dimensional Goals."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import psycopg

from forkops_core.protocols.goals import (
    VALID_GOAL_DIMENSIONS,
    VALID_GOAL_SOURCES,
    GoalRow,
    GoalSourceTag,
)
from forkops_core.time import utcnow

MAX_ABS_GOAL_AMOUNT = Decimal("100000000000000")  # < 10^14 -> fits NUMERIC(18,4)


class GoalValidationError(ValueError):
    """Raised when a goal row fails dimensional, numeric precision, or source checks."""


def normalize_goal_amount(value: Any) -> Decimal:
    """Parse and validate a plain Decimal bounded to (18,4) with trimmed trailing zeros."""
    if isinstance(value, bool) or value is None:
        raise GoalValidationError(f"Goal amount must be a finite number, got {value!r}")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise GoalValidationError(f"Invalid decimal goal amount: {value!r}") from None
    if not dec.is_finite():
        raise GoalValidationError(f"Goal amount must be finite, got {value!r}")
    if abs(dec) >= MAX_ABS_GOAL_AMOUNT:
        raise GoalValidationError(f"Goal amount exceeds (18,4) magnitude bound: {dec}")
    rounded = dec.quantize(Decimal("0.0001"))
    if dec != rounded:
        raise GoalValidationError(f"Goal amount supports at most 4 decimal places, got {dec}")
    # Trim trailing fractional zeros without emitting scientific notation for integers.
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal(0)
    sign, digits, exp = normalized.as_tuple()
    if isinstance(exp, int) and exp > 0:
        return Decimal((sign, digits + (0,) * exp, 0))
    return normalized


def normalize_goal_row(row: GoalRow) -> dict[str, Any]:
    dim_type = str(row.dimension_type or "").strip().lower()
    if dim_type not in VALID_GOAL_DIMENSIONS:
        raise GoalValidationError(f"Unsupported dimension_type: {dim_type!r}")

    source = str(row.source or "").strip().lower()
    if source not in VALID_GOAL_SOURCES:
        raise GoalValidationError(f"Unsupported goal source: {source!r}")

    period = str(row.period or "").strip()
    if not period:
        raise GoalValidationError("Goal period must be non-empty")

    metric = str(row.metric or "closed_won").strip().lower()
    if not metric:
        raise GoalValidationError("Goal metric must be non-empty")

    dim_key = str(row.dimension_key or "").strip()
    dim_val = str(row.dimension_value or "").strip()
    if dim_type == "team" and not dim_val:
        dim_val = "team"
    if dim_type == "rep":
        dim_val = dim_val.lower()
        if "@" not in dim_val or dim_val.startswith("@"):
            raise GoalValidationError(f"Rep goal requires a valid email address, got {dim_val!r}")
    if not dim_val:
        raise GoalValidationError("Goal dimension_value must be non-empty")

    pipeline_id = str(row.pipeline_id or "").strip() or None
    amount = normalize_goal_amount(row.amount)

    if dim_type == "team":
        subject = "team"
    elif dim_type == "rep":
        subject = dim_val
    elif dim_key:
        subject = f"{dim_type}:{dim_key}:{dim_val.lower()}"
    else:
        subject = f"{dim_type}:{dim_val.lower()}"
    if pipeline_id is not None:
        subject = f"{subject}|pipeline:{pipeline_id}"

    return {
        "subject": subject,
        "period": period,
        "metric": metric,
        "dimension_type": dim_type,
        "dimension_key": dim_key,
        "dimension_value": dim_val,
        "dimension_value_norm": dim_val.lower(),
        "pipeline_id": pipeline_id,
        "pipeline_id_norm": pipeline_id or "",
        "amount": amount,
        "source": source,
        "citation_note": row.citation_note,
    }


def _record_goal_version_internal(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    rows: Sequence[GoalRow],
    *,
    source: GoalSourceTag = "runtime",
    actor_email: str | None = None,
    note: str | None = None,
    confirmed_at: datetime | None = None,
    activate: bool = True,
    applied: bool | None = None,
) -> tuple[UUID, int]:
    """Write an immutable `goal_versions` + `goal_version_rows` entry under a per-team xact lock."""
    if not rows:
        raise GoalValidationError("At least one goal row is required to create a goal version")
    if source not in VALID_GOAL_SOURCES:
        raise GoalValidationError(f"Unsupported goal version source: {source!r}")

    normalized = [normalize_goal_row(r) for r in rows]
    ts = confirmed_at or utcnow()
    row_applied = activate if applied is None else bool(applied)

    # Serialize concurrent MAX(version) + 1 allocations per workspace cleanly.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 29))",
        (f"goal_versions:{team_id}",),
    )
    next_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS next_version FROM public.goal_versions WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    next_version = int(next_ver_row["next_version"])

    ver_id = conn.execute(
        """
        INSERT INTO public.goal_versions (team_id, version, source, note, confirmed_by, confirmed_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING version_id
        """,
        (team_id, next_version, source, note, actor_email, ts),
    ).fetchone()["version_id"]

    for item in normalized:
        row_id = conn.execute(
            """
            INSERT INTO public.goal_version_rows
              (team_id, version_id, subject, period, metric, dimension_type, dimension_key,
               dimension_value, pipeline_id, amount, source, applied, citation_note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING row_id
            """,
            (
                team_id,
                ver_id,
                item["subject"],
                item["period"],
                item["metric"],
                item["dimension_type"],
                item["dimension_key"],
                item["dimension_value"],
                item["pipeline_id"],
                item["amount"],
                item["source"],
                row_applied,
                item["citation_note"],
            ),
        ).fetchone()["row_id"]

        if activate:
            conn.execute(
                """
                INSERT INTO public.goal_active
                  (team_id, period, metric, dimension_type, dimension_key,
                   dimension_value_norm, pipeline_id_norm, version_id, row_id, subject, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, period, metric, dimension_type, dimension_key, dimension_value_norm, pipeline_id_norm)
                DO UPDATE SET
                  version_id = EXCLUDED.version_id,
                  row_id = EXCLUDED.row_id,
                  subject = EXCLUDED.subject,
                  updated_at = EXCLUDED.updated_at
                """,
                (
                    team_id,
                    item["period"],
                    item["metric"],
                    item["dimension_type"],
                    item["dimension_key"],
                    item["dimension_value_norm"],
                    item["pipeline_id_norm"],
                    ver_id,
                    row_id,
                    item["subject"],
                    ts,
                ),
            )

    return ver_id, next_version


def record_goal_version(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    rows: Sequence[GoalRow],
    *,
    source: GoalSourceTag = "runtime",
    actor_email: str | None = None,
    note: str | None = None,
    confirmed_at: datetime | None = None,
    activate: bool = True,
) -> int:
    """Write an immutable `goal_versions` + `goal_version_rows` entry and update `goal_active`."""
    _, next_version = _record_goal_version_internal(
        conn,
        team_id,
        rows,
        source=source,
        actor_email=actor_email,
        note=note,
        confirmed_at=confirmed_at,
        activate=activate,
    )
    return next_version


def capture_snapshot_goals(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    snapshot_id: UUID,
) -> int:
    """Freeze all active Tier-1 (`goal_active`) and uncovered Tier-2 (`hubspot_goal_targets`) goals."""
    res = conn.execute(
        """
        INSERT INTO public.snapshot_goal_rows
          (team_id, snapshot_id, version_id, row_id, subject, period, metric,
           dimension_type, dimension_key, dimension_value, pipeline_id, amount, source)
        SELECT
          ga.team_id,
          %s,
          gvr.version_id,
          gvr.row_id,
          gvr.subject,
          gvr.period,
          gvr.metric,
          gvr.dimension_type,
          gvr.dimension_key,
          gvr.dimension_value,
          gvr.pipeline_id,
          gvr.amount,
          gvr.source
        FROM public.goal_active ga
        JOIN public.goal_version_rows gvr
          ON gvr.team_id = ga.team_id
         AND gvr.version_id = ga.version_id
         AND gvr.row_id = ga.row_id
        WHERE ga.team_id = %s
        ON CONFLICT (team_id, snapshot_id, version_id, row_id) DO NOTHING
        """,
        (snapshot_id, team_id),
    )
    captured = int(res.rowcount or 0)

    # Also freeze uncovered Tier-2 read-only HubSpot native goals (matching v_goals precedence)
    # via an immutable archive-only `goal_versions` batch (activate=False, applied=False) so
    # Tier-1 precedence and `compute_goal_changes` remain untouched.
    hs_rows = conn.execute(
        """
        SELECT
          ht.period,
          lower(btrim(COALESCE(ht.metric, 'closed_won'))) AS metric,
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep' ELSE 'team' END AS dimension_type,
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team' END AS dimension_value,
          NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '') AS pipeline_id,
          ht.target_amount,
          ht.synced_at
        FROM public.hubspot_goal_targets ht
        WHERE ht.team_id = %s
          AND ht.period IS NOT NULL
          AND ht.target_amount IS NOT NULL
          AND NOT EXISTS (
            SELECT 1
            FROM public.goal_active ga2
            WHERE ga2.team_id = ht.team_id
              AND ga2.period = ht.period
              AND ga2.metric = lower(btrim(COALESCE(ht.metric, 'closed_won')))
              AND ga2.dimension_type = CASE
                    WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep'
                    ELSE 'team'
                  END
              AND ga2.dimension_key = ''
              AND ga2.dimension_value_norm = CASE
                    WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email))
                    ELSE 'team'
                  END
              AND ga2.pipeline_id_norm = COALESCE(NULLIF(btrim(COALESCE(ht.pipeline_id, '')), ''), '')
          )
          AND NOT EXISTS (
            SELECT 1
            FROM public.snapshot_goal_rows sgr
            WHERE sgr.team_id = ht.team_id
              AND sgr.snapshot_id = %s
              AND sgr.period = ht.period
              AND sgr.metric = lower(btrim(COALESCE(ht.metric, 'closed_won')))
              AND sgr.dimension_type = CASE
                    WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep'
                    ELSE 'team'
                  END
              AND sgr.dimension_key = ''
              AND lower(btrim(sgr.dimension_value)) = CASE
                    WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email))
                    ELSE 'team'
                  END
              AND COALESCE(NULLIF(btrim(sgr.pipeline_id), ''), '') = COALESCE(NULLIF(btrim(COALESCE(ht.pipeline_id, '')), ''), '')
          )
        ORDER BY ht.synced_at DESC, ht.hubspot_id ASC
        """,
        (team_id, snapshot_id),
    ).fetchall()

    deduped_hs: list[GoalRow] = []
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    for row in hs_rows:
        try:
            g = GoalRow(
                period=str(row["period"]).strip(),
                dimension_type=row["dimension_type"],
                dimension_key="",
                dimension_value=str(row["dimension_value"]).strip(),
                metric=str(row["metric"] or "closed_won").strip().lower(),
                pipeline_id=row["pipeline_id"],
                amount=normalize_goal_amount(row["target_amount"]),
                source="hubspot",
            )
            norm = normalize_goal_row(g)
        except GoalValidationError:
            continue
        key = (
            norm["period"],
            norm["metric"],
            norm["dimension_type"],
            norm["dimension_value_norm"],
            norm["pipeline_id_norm"],
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped_hs.append(g)

    if deduped_hs:
        hs_ver_id, _ = _record_goal_version_internal(
            conn,
            team_id,
            deduped_hs,
            source="hubspot",
            note="Snapshot freeze of HubSpot native goals",
            activate=False,
            applied=False,
        )
        res_hs = conn.execute(
            """
            INSERT INTO public.snapshot_goal_rows
              (team_id, snapshot_id, version_id, row_id, subject, period, metric,
               dimension_type, dimension_key, dimension_value, pipeline_id, amount, source)
            SELECT
              gvr.team_id,
              %s,
              gvr.version_id,
              gvr.row_id,
              gvr.subject,
              gvr.period,
              gvr.metric,
              gvr.dimension_type,
              gvr.dimension_key,
              gvr.dimension_value,
              gvr.pipeline_id,
              gvr.amount,
              gvr.source
            FROM public.goal_version_rows gvr
            WHERE gvr.team_id = %s
              AND gvr.version_id = %s
            ON CONFLICT (team_id, snapshot_id, version_id, row_id) DO NOTHING
            """,
            (snapshot_id, team_id, hs_ver_id),
        )
        captured += int(res_hs.rowcount or 0)

    return captured


def compute_goal_changes(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    *,
    period: str | None = None,
    dimension_type: str | None = None,
) -> list[dict[str, Any]]:
    """Deterministically diff consecutive immutable `goal_versions` (replaces legacy `public.quota_changes`)."""
    clauses = ["r.team_id = %s", "r.applied = true"]
    params: list[Any] = [team_id]
    if period:
        clauses.append("r.period = %s")
        params.append(period)
    if dimension_type:
        clauses.append("r.dimension_type = %s")
        params.append(dimension_type.strip().lower())

    rows = conn.execute(
        f"""
        SELECT
          r.dimension_type,
          r.dimension_key,
          r.dimension_value,
          r.period,
          r.metric,
          r.pipeline_id,
          r.amount,
          r.source,
          v.version,
          v.confirmed_at,
          v.confirmed_by
        FROM public.goal_version_rows r
        JOIN public.goal_versions v
          ON v.team_id = r.team_id
         AND v.version_id = r.version_id
        WHERE {' AND '.join(clauses)}
        ORDER BY v.version ASC, r.period, r.metric, r.dimension_type, r.dimension_value
        """,
        params,
    ).fetchall()

    prev_by_key: dict[tuple[str, str, str, str, str, str], Decimal] = {}
    changes: list[dict[str, Any]] = []
    for row in rows:
        key = (
            row["dimension_type"],
            row["dimension_key"],
            row["dimension_value"].lower(),
            row["period"],
            row["metric"],
            row["pipeline_id"] or "",
        )
        amt = normalize_goal_amount(row["amount"])
        if key in prev_by_key and prev_by_key[key] != amt:
            entry: dict[str, Any] = {
                "dimension_type": row["dimension_type"],
                "dimension_key": row["dimension_key"],
                "dimension_value": row["dimension_value"],
                "period": row["period"],
                "quarter": row["period"],
                "metric": row["metric"],
                "pipeline_id": row["pipeline_id"],
                "old_amount": prev_by_key[key],
                "new_amount": amt,
                "version": row["version"],
                "changed_at": row["confirmed_at"],
                "changed_by": row["confirmed_by"],
                "source": row["source"],
            }
            if row["dimension_type"] == "rep":
                entry["rep_email"] = row["dimension_value"].lower()
            changes.append(entry)
        prev_by_key[key] = amt
    return changes
