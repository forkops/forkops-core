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
    if not rows:
        raise GoalValidationError("At least one goal row is required to create a goal version")
    if source not in VALID_GOAL_SOURCES:
        raise GoalValidationError(f"Unsupported goal version source: {source!r}")

    normalized = [normalize_goal_row(r) for r in rows]
    ts = confirmed_at or utcnow()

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
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s)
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

    return next_version


def capture_snapshot_goals(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    snapshot_id: UUID,
) -> int:
    """Freeze all active goal rows into `public.snapshot_goal_rows` for a bitemporal snapshot."""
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
    return int(res.rowcount or 0)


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
