"""Core persistence, validation, snapshot capture, and version diffing for Unified Dimensional Goals."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from forkops_core.protocols.goals import (
    GOAL_METRIC_ALIASES,
    GOAL_METRIC_CATALOG,
    NON_ADDITIVE_GOAL_METRICS,
    VALID_CLEAR_MODES,
    VALID_GOAL_DIMENSIONS,
    VALID_GOAL_SOURCES,
    GoalMetricSpec,
    GoalRow,
    GoalSliceChange,
    GoalSourceTag,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    fiscal_month_for_date,
    period_bounds,
    quarter_for_month_period,
    quarter_months,
    utcnow,
    validate_fy_start_month,
)

MAX_ABS_GOAL_AMOUNT = Decimal("100000000000000")  # < 10^14 -> fits NUMERIC(18,4)
POSITIVE_AMOUNT_ERROR = "Enter a positive value under 100 trillion."
MAX_DECIMALS_ERROR = "Use up to four decimal places."
MAX_GOAL_PERIOD_LEN = 64
MAX_GOAL_DIMENSION_KEY_LEN = 64
MAX_GOAL_DIMENSION_VALUE_LEN = 256
MAX_GOAL_PIPELINE_ID_LEN = 128
MAX_GOAL_CITATION_NOTE_LEN = 500
MAX_GOAL_VERSION_NOTE_LEN = 1000


def _validate_goal_text(
    raw: str | None,
    *,
    field: str,
    max_len: int,
    allow_newlines: bool = False,
) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val:
        return None
    if len(val) > max_len:
        raise GoalValidationError(f"Goal {field} exceeds maximum length of {max_len} characters.")
    if allow_newlines:
        if "\x00" in val or any((ord(ch) < 32 and ch not in {"\n", "\r", "\t"}) or ord(ch) == 127 for ch in val):
            raise GoalValidationError(f"Goal {field} contains invalid control characters.")
    else:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
            raise GoalValidationError(f"Goal {field} contains invalid control characters.")
    return val

GoalKey = tuple[str, str, str, str, str, str]


class GoalValidationError(ValueError):
    """Raised when a goal row fails dimensional, numeric precision, or source checks."""


def resolve_goal_metric(metric: str | None) -> tuple[str, dict[str, str] | None]:
    """Canonicalize a goal metric name and return an explicit binding receipt when an alias matched."""
    raw = str(metric or "closed_won").strip().lower()
    if not raw:
        raise GoalValidationError("Goal metric must be non-empty")
    if len(raw) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise GoalValidationError(f"Invalid goal metric name: {raw!r}")
    canonical = GOAL_METRIC_ALIASES.get(raw)
    if canonical is not None:
        return canonical, {"requested": raw, "canonical": canonical}
    return raw, None


def get_metric_spec(metric: str | None) -> GoalMetricSpec:
    """Return canonical unit/additivity/validation metadata for a built-in or custom goal metric."""
    canonical, _ = resolve_goal_metric(metric)
    known = GOAL_METRIC_CATALOG.get(canonical)
    if known is not None:
        return known
    return GoalMetricSpec(
        key=canonical,
        label=canonical.replace("_", " ").title(),
        unit="$",
        additive=True,
        max_decimals=4,
        whole_only=False,
    )


def _trim_decimal(dec: Decimal) -> Decimal:
    """Trim trailing fractional zeros without emitting scientific notation for integers."""
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal(0)
    sign, digits, exp = normalized.as_tuple()
    if isinstance(exp, int) and exp > 0:
        return Decimal((sign, digits + (0,) * exp, 0))
    return normalized


def normalize_goal_amount(
    value: Any,
    *,
    metric: str = "closed_won",
    allow_zero: bool = False,
) -> Decimal:
    """Parse and validate a plain Decimal bounded to (18,4) with metric unit constraints."""
    if isinstance(value, bool) or value is None:
        raise GoalValidationError(POSITIVE_AMOUNT_ERROR)
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise GoalValidationError(f"Invalid decimal goal amount: {value!r}") from None
    if not dec.is_finite():
        raise GoalValidationError(POSITIVE_AMOUNT_ERROR)
    if allow_zero:
        if dec < 0 or dec >= MAX_ABS_GOAL_AMOUNT:
            raise GoalValidationError(POSITIVE_AMOUNT_ERROR)
    else:
        if dec <= 0 or dec >= MAX_ABS_GOAL_AMOUNT:
            raise GoalValidationError(POSITIVE_AMOUNT_ERROR)

    rounded = dec.quantize(Decimal("0.0001"))
    if dec != rounded:
        raise GoalValidationError(MAX_DECIMALS_ERROR)

    spec = get_metric_spec(metric)
    if spec.whole_only and dec != dec.to_integral_value():
        raise GoalValidationError(f"{spec.label} must be a whole number.")
    if spec.max_value is not None and dec > spec.max_value:
        raise GoalValidationError(f"{spec.label} cannot exceed {spec.max_value}.")

    return _trim_decimal(dec)


def _build_subject(
    dim_type: str,
    dim_key: str,
    dim_val: str,
    pipeline_id: str | None,
) -> str:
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
    return subject


def _goal_key(item: Mapping[str, Any]) -> GoalKey:
    return (
        str(item["period"]),
        str(item["metric"]),
        str(item["dimension_type"]),
        str(item["dimension_key"]),
        str(item["dimension_value_norm"]),
        str(item["pipeline_id_norm"]),
    )


def normalize_goal_row(row: GoalRow, *, allow_zero: bool = False) -> dict[str, Any]:
    dim_type = str(row.dimension_type or "").strip().lower()
    if dim_type not in VALID_GOAL_DIMENSIONS:
        raise GoalValidationError(f"Unsupported dimension_type: {dim_type!r}")

    source = str(row.source or "").strip().lower()
    if source not in VALID_GOAL_SOURCES:
        raise GoalValidationError(f"Unsupported goal source: {source!r}")

    period = _validate_goal_text(row.period, field="period", max_len=MAX_GOAL_PERIOD_LEN) or ""
    if not period:
        raise GoalValidationError("Goal period must be non-empty")

    metric, alias_binding = resolve_goal_metric(row.metric)

    dim_key = _validate_goal_text(row.dimension_key, field="dimension_key", max_len=MAX_GOAL_DIMENSION_KEY_LEN) or ""
    dim_val = _validate_goal_text(row.dimension_value, field="dimension_value", max_len=MAX_GOAL_DIMENSION_VALUE_LEN) or ""
    if dim_type == "team" and not dim_val:
        dim_val = "team"
    if dim_type == "rep":
        dim_val = dim_val.lower()
        if "@" not in dim_val or dim_val.startswith("@"):
            raise GoalValidationError(f"Rep goal requires a valid email address, got {dim_val!r}")
    if not dim_val:
        raise GoalValidationError("Goal dimension_value must be non-empty")

    pipeline_id = _validate_goal_text(row.pipeline_id, field="pipeline_id", max_len=MAX_GOAL_PIPELINE_ID_LEN)
    citation_note = _validate_goal_text(
        row.citation_note,
        field="citation_note",
        max_len=MAX_GOAL_CITATION_NOTE_LEN,
        allow_newlines=True,
    )
    is_deleted = bool(getattr(row, "is_deleted", False))

    if is_deleted:
        if row.amount is not None:
            raise GoalValidationError("Deleted goal tombstone cannot specify an amount")
        amount: Decimal | None = None
    else:
        amount = normalize_goal_amount(row.amount, metric=metric, allow_zero=allow_zero)

    subject = _build_subject(dim_type, dim_key, dim_val, pipeline_id)

    return {
        "subject": subject,
        "period": period,
        "metric": metric,
        "alias_binding": alias_binding,
        "dimension_type": dim_type,
        "dimension_key": dim_key,
        "dimension_value": dim_val,
        "dimension_value_norm": dim_val.lower(),
        "pipeline_id": pipeline_id,
        "pipeline_id_norm": pipeline_id or "",
        "amount": amount,
        "is_deleted": is_deleted,
        "source": source,
        "citation_note": citation_note,
    }


def _resolve_workspace_fy_start_month(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    explicit: int | None = None,
) -> int:
    if explicit is not None:
        return validate_fy_start_month(explicit)
    row = conn.execute(
        "SELECT fiscal_year_start_month FROM public.workspace_semantic_profile WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    if row and row.get("fiscal_year_start_month") is not None:
        return validate_fy_start_month(int(row["fiscal_year_start_month"]))
    return DEFAULT_FY_START_MONTH


def _serialize_plan_snapshot(state_map: Mapping[GoalKey, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Serialize full `goal_active` state deterministically for immutable `goal_versions.plan_snapshot`."""
    snapshot: list[dict[str, Any]] = []
    for key in sorted(state_map.keys()):
        item = state_map[key]
        is_deleted = bool(item.get("is_deleted", False))
        amt = item.get("amount")
        snapshot.append(
            {
                "period": item["period"],
                "metric": item["metric"],
                "dimension_type": item["dimension_type"],
                "dimension_key": item["dimension_key"],
                "dimension_value": item["dimension_value"],
                "pipeline_id": item["pipeline_id"],
                "amount": None if (is_deleted or amt is None) else str(_trim_decimal(Decimal(str(amt)))),
                "is_deleted": is_deleted,
                "source": item["source"],
                "citation_note": item.get("citation_note"),
            }
        )
    return snapshot


def _load_active_state_map(
    conn: psycopg.Connection[Any],
    team_id: UUID,
) -> dict[GoalKey, dict[str, Any]]:
    """Load the full current `goal_active` state (both active targets and tombstones)."""
    rows = conn.execute(
        """
        SELECT
          ga.period,
          ga.metric,
          ga.dimension_type,
          ga.dimension_key,
          ga.dimension_value_norm,
          ga.pipeline_id_norm,
          ga.is_deleted AS active_is_deleted,
          gvr.subject,
          gvr.dimension_value,
          gvr.pipeline_id,
          gvr.amount,
          gvr.is_deleted AS row_is_deleted,
          gvr.source,
          gvr.citation_note,
          gv.version,
          gv.confirmed_at
        FROM public.goal_active ga
        JOIN public.goal_version_rows gvr
          ON gvr.team_id = ga.team_id
         AND gvr.version_id = ga.version_id
         AND gvr.row_id = ga.row_id
        JOIN public.goal_versions gv
          ON gv.team_id = gvr.team_id
         AND gv.version_id = gvr.version_id
        WHERE ga.team_id = %s
        """,
        (team_id,),
    ).fetchall()

    state: dict[GoalKey, dict[str, Any]] = {}
    for r in rows:
        is_deleted = bool(r["active_is_deleted"] or r["row_is_deleted"] or r["amount"] is None)
        amt = (
            None
            if is_deleted
            else normalize_goal_amount(r["amount"], metric=r["metric"], allow_zero=True)
        )
        entry = {
            "subject": r["subject"],
            "period": r["period"],
            "metric": r["metric"],
            "dimension_type": r["dimension_type"],
            "dimension_key": r["dimension_key"],
            "dimension_value": r["dimension_value"],
            "dimension_value_norm": r["dimension_value_norm"],
            "pipeline_id": r["pipeline_id"],
            "pipeline_id_norm": r["pipeline_id_norm"],
            "amount": amt,
            "is_deleted": is_deleted,
            "source": r["source"],
            "citation_note": r["citation_note"],
            "version": int(r["version"]),
            "observed_at": r["confirmed_at"],
        }
        state[_goal_key(entry)] = entry
    return state


def _load_hubspot_aggregated_map(
    conn: psycopg.Connection[Any],
    team_id: UUID,
) -> dict[GoalKey, dict[str, Any]]:
    """Aggregate read-only `hubspot_goal_targets` identically to `forkops_query.v_goals`."""
    rows = conn.execute(
        """
        SELECT
          btrim(ht.period) AS period,
          lower(btrim(COALESCE(ht.metric, 'closed_won'))) AS metric,
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep' ELSE 'team' END AS dimension_type,
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team' END AS dimension_value,
          NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '') AS pipeline_id,
          pg_catalog.trim_scale(SUM(ht.target_amount)) AS amount,
          MAX(ht.synced_at) AS observed_at
        FROM public.hubspot_goal_targets ht
        WHERE ht.team_id = %s
          AND NULLIF(btrim(COALESCE(ht.period, '')), '') IS NOT NULL
          AND ht.target_amount IS NOT NULL
          AND ht.target_amount > 0
        GROUP BY
          btrim(ht.period),
          lower(btrim(COALESCE(ht.metric, 'closed_won'))),
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep' ELSE 'team' END,
          CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team' END,
          NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '')
        """,
        (team_id,),
    ).fetchall()

    out: dict[GoalKey, dict[str, Any]] = {}
    for r in rows:
        try:
            g = GoalRow(
                period=str(r["period"]).strip(),
                dimension_type=r["dimension_type"],
                dimension_key="",
                dimension_value=str(r["dimension_value"]).strip(),
                metric=str(r["metric"] or "closed_won").strip().lower(),
                pipeline_id=r["pipeline_id"],
                amount=Decimal(str(r["amount"])),
                source="hubspot",
            )
            norm = normalize_goal_row(g)
        except GoalValidationError:
            continue
        norm["observed_at"] = r["observed_at"]
        out[_goal_key(norm)] = norm
    return out


def _compute_monthly_rollups(
    direct_rows: Mapping[GoalKey, Mapping[str, Any]],
    *,
    fy_start_month: int,
) -> dict[GoalKey, dict[str, Any]]:
    """Compute 3-month -> quarterly rollups for additive metrics across resolved direct rows."""
    buckets: dict[GoalKey, dict[str, Mapping[str, Any]]] = {}
    for item in direct_rows.values():
        if item.get("is_deleted") or item.get("amount") is None:
            continue
        metric = str(item["metric"])
        if metric in NON_ADDITIVE_GOAL_METRICS:
            continue
        q_period = quarter_for_month_period(str(item["period"]), fy_start_month=fy_start_month)
        if q_period is None:
            continue
        month_start, _ = period_bounds(str(item["period"]), fy_start_month=fy_start_month)
        canonical_month = fiscal_month_for_date(month_start, fy_start_month=fy_start_month)
        q_key: GoalKey = (
            q_period,
            metric,
            str(item["dimension_type"]),
            str(item["dimension_key"]),
            str(item["dimension_value_norm"]),
            str(item["pipeline_id_norm"]),
        )
        buckets.setdefault(q_key, {})[canonical_month] = item

    rollups: dict[GoalKey, dict[str, Any]] = {}
    for q_key, by_month in buckets.items():
        q_period, metric, dim_type, dim_key, dim_val_norm, pipe_norm = q_key
        expected = quarter_months(q_period, fy_start_month=fy_start_month)
        if not all(m in by_month for m in expected):
            continue
        ordered_items = [by_month[m] for m in expected]
        total = _trim_decimal(sum((Decimal(str(it["amount"])) for it in ordered_items), Decimal(0)))
        sources = {str(it["source"]) for it in ordered_items}
        rollup_source = next(iter(sources)) if len(sources) == 1 else "runtime"
        observed_candidates = [it.get("observed_at") for it in ordered_items if it.get("observed_at") is not None]
        observed_at = max(observed_candidates) if observed_candidates else None
        dim_val = min(str(it["dimension_value"]) for it in ordered_items)
        pipeline_id = pipe_norm or None
        rollups[q_key] = {
            "subject": _build_subject(dim_type, dim_key, dim_val, pipeline_id),
            "period": q_period,
            "metric": metric,
            "dimension_type": dim_type,
            "dimension_key": dim_key,
            "dimension_value": dim_val,
            "dimension_value_norm": dim_val_norm,
            "pipeline_id": pipeline_id,
            "pipeline_id_norm": pipe_norm,
            "amount": total,
            "is_deleted": False,
            "source": rollup_source,
            "all_hubspot": sources == {"hubspot"},
            "rollup_months": list(expected),
            "citation_note": "Rolled up from 3 months",
            "observed_at": observed_at,
        }
    return rollups


def _insert_goal_version_row(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    ver_id: UUID,
    item: Mapping[str, Any],
    *,
    applied: bool,
) -> UUID:
    return conn.execute(
        """
        INSERT INTO public.goal_version_rows
          (team_id, version_id, subject, period, metric, dimension_type, dimension_key,
           dimension_value, pipeline_id, amount, is_deleted, source, applied, citation_note)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
            None if item.get("is_deleted") else item["amount"],
            bool(item.get("is_deleted", False)),
            item["source"],
            applied,
            item.get("citation_note"),
        ),
    ).fetchone()["row_id"]


def _upsert_goal_active(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    ver_id: UUID,
    row_id: UUID,
    item: Mapping[str, Any],
    *,
    ts: datetime,
) -> None:
    conn.execute(
        """
        INSERT INTO public.goal_active
          (team_id, period, metric, dimension_type, dimension_key,
           dimension_value_norm, pipeline_id_norm, version_id, row_id, subject, is_deleted, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (team_id, period, metric, dimension_type, dimension_key, dimension_value_norm, pipeline_id_norm)
        DO UPDATE SET
          version_id = EXCLUDED.version_id,
          row_id = EXCLUDED.row_id,
          subject = EXCLUDED.subject,
          is_deleted = EXCLUDED.is_deleted,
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
            bool(item.get("is_deleted", False)),
            ts,
        ),
    )


def _delete_goal_active_key(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    key: GoalKey,
) -> None:
    period, metric, dim_type, dim_key, dim_val_norm, pipe_norm = key
    conn.execute(
        """
        DELETE FROM public.goal_active
        WHERE team_id = %s
          AND period = %s
          AND metric = %s
          AND dimension_type = %s
          AND dimension_key = %s
          AND dimension_value_norm = %s
          AND pipeline_id_norm = %s
        """,
        (team_id, period, metric, dim_type, dim_key, dim_val_norm, pipe_norm),
    )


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
    note = _validate_goal_text(note, field="note", max_len=MAX_GOAL_VERSION_NOTE_LEN, allow_newlines=True)

    normalized = [normalize_goal_row(r) for r in rows]
    seen_keys: set[GoalKey] = set()
    for item in normalized:
        k = _goal_key(item)
        if k in seen_keys:
            raise GoalValidationError(f"Duplicate goal target key in batch: {item['subject']} ({item['period']}, {item['metric']})")
        seen_keys.add(k)

    ts = confirmed_at or utcnow()
    row_applied = activate if applied is None else bool(applied)

    # Serialize concurrent MAX(version) + 1 allocations per workspace cleanly.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 29))",
        (f"goal_versions:{team_id}",),
    )

    plan_snapshot_param: Jsonb | None = None
    if activate:
        next_state = _load_active_state_map(conn, team_id)
        for item in normalized:
            next_state[_goal_key(item)] = item
        plan_snapshot_param = Jsonb(_serialize_plan_snapshot(next_state))

    next_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS next_version FROM public.goal_versions WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    next_version = int(next_ver_row["next_version"])

    ver_id = conn.execute(
        """
        INSERT INTO public.goal_versions
          (team_id, version, source, note, confirmed_by, confirmed_at, plan_snapshot)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING version_id
        """,
        (team_id, next_version, source, note, actor_email, ts, plan_snapshot_param),
    ).fetchone()["version_id"]

    for item in normalized:
        row_id = _insert_goal_version_row(conn, team_id, ver_id, item, applied=row_applied)
        if activate:
            _upsert_goal_active(conn, team_id, ver_id, row_id, item, ts=ts)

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


def _parse_slice_change(
    raw: GoalSliceChange | GoalRow | Mapping[str, Any],
    *,
    default_source: GoalSourceTag,
) -> tuple[dict[str, Any], str]:
    """Normalize a single partial-slice upsert or clear change into `(norm_item, clear_mode)`."""
    if isinstance(raw, GoalSliceChange):
        dim_type = raw.dimension_type
        dim_val = raw.dimension_value
        period = raw.period
        metric = raw.metric
        dim_key = raw.dimension_key
        pipeline_id = raw.pipeline_id
        amount = raw.amount
        is_deleted = amount is None
        row_source = raw.source or default_source
        citation_note = raw.citation_note
        clear_mode = str(raw.clear_mode or "auto").strip().lower()
    elif isinstance(raw, GoalRow):
        dim_type = raw.dimension_type
        dim_val = raw.dimension_value
        period = raw.period
        metric = raw.metric
        dim_key = raw.dimension_key
        pipeline_id = raw.pipeline_id
        if bool(raw.is_deleted) and raw.amount is not None:
            raise GoalValidationError("Deleted goal tombstone cannot specify an amount")
        is_deleted = bool(raw.is_deleted) or raw.amount is None
        amount = None if is_deleted else raw.amount
        row_source = raw.source or default_source
        citation_note = raw.citation_note
        clear_mode = "auto"
    elif isinstance(raw, Mapping):
        dim_type = str(raw.get("dimension_type") or "team")  # type: ignore[assignment]
        dim_val = str(raw.get("dimension_value") or ("team" if dim_type == "team" else ""))
        period = str(raw.get("period") or "")
        metric = str(raw.get("metric") or "closed_won")
        dim_key = str(raw.get("dimension_key") or "")
        pipeline_id = str(raw["pipeline_id"]) if raw.get("pipeline_id") else None
        raw_amount = raw.get("amount")
        has_non_empty_amount = raw_amount is not None and not (
            isinstance(raw_amount, str) and not raw_amount.strip()
        )
        explicit_deleted = bool(raw.get("is_deleted", False))
        if explicit_deleted and has_non_empty_amount:
            raise GoalValidationError("Deleted goal tombstone cannot specify an amount")
        is_deleted = explicit_deleted or not has_non_empty_amount
        amount = None if is_deleted else raw_amount  # type: ignore[assignment]
        row_source = str(raw.get("source") or default_source)  # type: ignore[assignment]
        citation_note = str(raw["citation_note"]) if raw.get("citation_note") else None
        clear_mode = str(raw.get("clear_mode") or "auto").strip().lower()
    else:
        raise GoalValidationError(f"Unsupported goal change entry: {type(raw).__name__}")

    if clear_mode not in VALID_CLEAR_MODES:
        raise GoalValidationError(f"Unsupported clear_mode: {clear_mode!r}")

    row = GoalRow(
        period=period,
        dimension_type=dim_type,
        dimension_value=dim_val,
        amount=None if is_deleted else amount,
        metric=metric,
        dimension_key=dim_key,
        pipeline_id=pipeline_id,
        source=row_source,
        citation_note=citation_note,
        is_deleted=is_deleted,
    )
    return normalize_goal_row(row), clear_mode


def save_goals_slice(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    changes: Sequence[GoalSliceChange | GoalRow | Mapping[str, Any]],
    *,
    source: GoalSourceTag = "runtime",
    actor_email: str | None = None,
    note: str | None = None,
    confirmed_at: datetime | None = None,
    fy_start_month: int | None = None,
) -> dict[str, Any]:
    """Apply a partial slice of goal upserts/clears while preserving ALL untouched targets.

    HubSpot clear semantics (HubSpot remains strictly read-only):
    - `clear_mode="auto"` (default):
      - Clearing a local ForkOps override on top of a HubSpot target (or 3-month rollup)
        deletes the override from `goal_active`, cleanly reverting to the baseline.
      - Clearing a raw `"From HubSpot"` target (or raw 3-month rollup) writes a tombstone
        (`is_deleted=true, amount=NULL`) into `goal_version_rows` + `goal_active` so `v_goals`
        and snapshots suppress it without modifying HubSpot.
      - Clearing a ForkOps-only row deletes it from `goal_active` cleanly.
    - `clear_mode="revert_to_hubspot"`: removes any local override or tombstone from `goal_active`.
    - `clear_mode="tombstone"`: writes an explicit tombstone to `goal_active`.
    """
    if not changes:
        raise GoalValidationError("Provide at least one goal change.")
    if source not in VALID_GOAL_SOURCES:
        raise GoalValidationError(f"Unsupported goal version source: {source!r}")
    note = _validate_goal_text(note, field="note", max_len=MAX_GOAL_VERSION_NOTE_LEN, allow_newlines=True)

    parsed: list[tuple[dict[str, Any], str]] = []
    seen_keys: set[GoalKey] = set()
    aliases_seen: dict[tuple[str, str], dict[str, str]] = {}
    for entry in changes:
        item, clear_mode = _parse_slice_change(entry, default_source=source)
        key = _goal_key(item)
        if key in seen_keys:
            raise GoalValidationError(
                f"Duplicate goal target key in batch: {item['subject']} ({item['period']}, {item['metric']})"
            )
        seen_keys.add(key)
        alias = item.get("alias_binding")
        if alias:
            aliases_seen[(alias["requested"], alias["canonical"])] = alias
        parsed.append((item, clear_mode))

    metric_aliases_bound = list(aliases_seen.values())
    ts = confirmed_at or utcnow()

    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 29))",
        (f"goal_versions:{team_id}",),
    )

    fy_start = _resolve_workspace_fy_start_month(conn, team_id, fy_start_month)
    active_map = _load_active_state_map(conn, team_id)
    hubspot_map = _load_hubspot_aggregated_map(conn, team_id)

    # Evaluate monthly changes before quarterly changes so 3-month rollup detection inside
    # a mixed monthly+quarterly batch sees the exact resulting monthly state.
    ordered_parsed = sorted(
        parsed,
        key=lambda pair: 0 if quarter_for_month_period(pair[0]["period"], fy_start_month=fy_start) else 1,
    )

    next_state: dict[GoalKey, dict[str, Any]] = dict(active_map)
    rows_to_insert: list[tuple[dict[str, Any], str]] = []  # (item, active_op: "upsert" | "delete")
    rows_written = 0
    rows_cleared = 0
    rows_reverted = 0
    rows_tombstoned = 0

    def _current_monthly_rollups() -> dict[GoalKey, dict[str, Any]]:
        direct: dict[GoalKey, Mapping[str, Any]] = {}
        for k, v in next_state.items():
            if not v.get("is_deleted") and v.get("amount") is not None:
                direct[k] = v
        for k, v in hubspot_map.items():
            if k not in next_state:
                direct[k] = v
        return _compute_monthly_rollups(direct, fy_start_month=fy_start)

    for item, clear_mode in ordered_parsed:
        key = _goal_key(item)
        existing = active_map.get(key)

        if not item["is_deleted"]:
            next_state[key] = item
            rows_to_insert.append((item, "upsert"))
            rows_written += 1
            continue

        # Clear / delete intent
        rollups_now = _current_monthly_rollups()
        has_hubspot = key in hubspot_map
        has_rollup = key in rollups_now
        has_baseline = has_hubspot or has_rollup

        if clear_mode == "revert_to_hubspot":
            if existing is not None:
                next_state.pop(key, None)
                audit_item = dict(item)
                if not audit_item.get("citation_note"):
                    audit_item["citation_note"] = "Reverted to HubSpot baseline"
                rows_to_insert.append((audit_item, "delete"))
                rows_cleared += 1
                rows_reverted += 1
            continue

        if clear_mode == "tombstone":
            tombstone_item = dict(item)
            if not tombstone_item.get("citation_note"):
                tombstone_item["citation_note"] = "Suppressed target"
            next_state[key] = tombstone_item
            rows_to_insert.append((tombstone_item, "upsert"))
            rows_cleared += 1
            rows_tombstoned += 1
            continue

        # clear_mode == "auto"
        if existing is not None and not existing["is_deleted"]:
            # Delete local value (or local override on top of HubSpot / 3-month rollup).
            next_state.pop(key, None)
            audit_item = dict(item)
            if not audit_item.get("citation_note"):
                audit_item["citation_note"] = (
                    "Reverted local override to HubSpot baseline"
                    if has_hubspot
                    else "Reverted local override to 3-month rollup"
                    if has_rollup
                    else "Cleared target"
                )
            rows_to_insert.append((audit_item, "delete"))
            rows_cleared += 1
            if has_baseline:
                rows_reverted += 1
        elif existing is None and has_baseline:
            # Raw HubSpot or raw 3-month rollup -> write explicit tombstone so `x` unsets it cleanly.
            tombstone_item = dict(item)
            if not tombstone_item.get("citation_note"):
                tombstone_item["citation_note"] = (
                    "Suppressed HubSpot target" if has_hubspot else "Suppressed 3-month rollup"
                )
            next_state[key] = tombstone_item
            rows_to_insert.append((tombstone_item, "upsert"))
            rows_cleared += 1
            rows_tombstoned += 1
        # Else: already tombstoned or already unset -> safe no-op.

    if not rows_to_insert:
        cur_row = conn.execute(
            """
            SELECT COALESCE(MAX(v.version), 0) AS cur_version
            FROM public.goal_versions v
            WHERE v.team_id = %s
              AND (
                v.plan_snapshot IS NOT NULL
                OR EXISTS (
                  SELECT 1 FROM public.goal_version_rows r
                  WHERE r.team_id = v.team_id AND r.version_id = v.version_id AND r.applied = true
                )
              )
            """,
            (team_id,),
        ).fetchone()
        return {
            "ok": True,
            "version_id": None,
            "version": int(cur_row["cur_version"]) if cur_row else 0,
            "rows_written": 0,
            "rows_cleared": 0,
            "rows_reverted": 0,
            "rows_tombstoned": 0,
            "metric_aliases_bound": metric_aliases_bound,
            "source": source,
            "changed": False,
        }

    next_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS next_version FROM public.goal_versions WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    next_version = int(next_ver_row["next_version"])

    plan_snapshot_json = Jsonb(_serialize_plan_snapshot(next_state))
    ver_id = conn.execute(
        """
        INSERT INTO public.goal_versions
          (team_id, version, source, note, confirmed_by, confirmed_at, plan_snapshot)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING version_id
        """,
        (team_id, next_version, source, note, actor_email, ts, plan_snapshot_json),
    ).fetchone()["version_id"]

    for item, op in rows_to_insert:
        row_id = _insert_goal_version_row(conn, team_id, ver_id, item, applied=True)
        if op == "upsert":
            _upsert_goal_active(conn, team_id, ver_id, row_id, item, ts=ts)
        else:
            _delete_goal_active_key(conn, team_id, _goal_key(item))

    return {
        "ok": True,
        "version_id": str(ver_id),
        "version": next_version,
        "rows_written": rows_written,
        "rows_cleared": rows_cleared,
        "rows_reverted": rows_reverted,
        "rows_tombstoned": rows_tombstoned,
        "metric_aliases_bound": metric_aliases_bound,
        "source": source,
        "changed": True,
    }


def list_goal_versions(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """List recent applied goal plan versions, excluding archive-only HubSpot snapshot freezes."""
    safe_limit = max(1, min(int(limit), 100))
    rows = conn.execute(
        """
        SELECT
          v.version_id,
          v.version,
          v.source,
          v.note,
          v.confirmed_by,
          v.confirmed_at,
          v.plan_snapshot,
          (
            SELECT COUNT(*)
            FROM public.goal_version_rows r
            WHERE r.team_id = v.team_id
              AND r.version_id = v.version_id
              AND r.applied = true
          ) AS changes_count
        FROM public.goal_versions v
        WHERE v.team_id = %s
          AND (
            v.plan_snapshot IS NOT NULL
            OR EXISTS (
              SELECT 1
              FROM public.goal_version_rows r
              WHERE r.team_id = v.team_id
                AND r.version_id = v.version_id
                AND r.applied = true
            )
          )
        ORDER BY v.version DESC
        LIMIT %s
        """,
        (team_id, safe_limit),
    ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        snap = r.get("plan_snapshot")
        if isinstance(snap, list):
            active_count = sum(1 for item in snap if not bool(item.get("is_deleted", False)))
            tombstone_count = sum(1 for item in snap if bool(item.get("is_deleted", False)))
        else:
            active_count = int(r["changes_count"])
            tombstone_count = 0
        out.append(
            {
                "version_id": str(r["version_id"]),
                "version": int(r["version"]),
                "source": r["source"],
                "note": r["note"],
                "confirmed_by": r["confirmed_by"],
                "confirmed_at": r["confirmed_at"],
                "changes_count": int(r["changes_count"]),
                "active_row_count": active_count,
                "tombstone_count": tombstone_count,
                "has_plan_snapshot": snap is not None,
            }
        )
    return out


def _reconstruct_version_state(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    target_version: int,
    plan_snapshot: Any,
) -> dict[GoalKey, dict[str, Any]]:
    """Reconstruct full `goal_active` state for `target_version` from `plan_snapshot` or legacy replay."""
    state: dict[GoalKey, dict[str, Any]] = {}

    if isinstance(plan_snapshot, list):
        for entry in plan_snapshot:
            is_deleted = bool(entry.get("is_deleted", False)) or entry.get("amount") is None
            row = GoalRow(
                period=str(entry["period"]),
                dimension_type=entry["dimension_type"],
                dimension_value=str(entry["dimension_value"]),
                amount=None if is_deleted else Decimal(str(entry["amount"])),
                metric=str(entry.get("metric") or "closed_won"),
                dimension_key=str(entry.get("dimension_key") or ""),
                pipeline_id=entry.get("pipeline_id"),
                source=entry.get("source") or "runtime",
                citation_note=entry.get("citation_note"),
                is_deleted=is_deleted,
            )
            norm = normalize_goal_row(row, allow_zero=True)
            state[_goal_key(norm)] = norm
        return state

    # Deterministic replay fallback for pre-PR-1 legacy versions without `plan_snapshot`.
    legacy_rows = conn.execute(
        """
        SELECT
          r.period,
          r.metric,
          r.dimension_type,
          r.dimension_key,
          r.dimension_value,
          r.pipeline_id,
          r.amount,
          r.is_deleted,
          r.source,
          r.citation_note
        FROM public.goal_version_rows r
        JOIN public.goal_versions v
          ON v.team_id = r.team_id
         AND v.version_id = r.version_id
        WHERE r.team_id = %s
          AND v.version <= %s
          AND r.applied = true
        ORDER BY v.version ASC, r.row_id ASC
        """,
        (team_id, target_version),
    ).fetchall()

    for r in legacy_rows:
        is_deleted = bool(r["is_deleted"]) or r["amount"] is None
        row = GoalRow(
            period=str(r["period"]),
            dimension_type=r["dimension_type"],
            dimension_value=str(r["dimension_value"]),
            amount=None if is_deleted else Decimal(str(r["amount"])),
            metric=str(r["metric"]),
            dimension_key=str(r["dimension_key"]),
            pipeline_id=r["pipeline_id"],
            source=r["source"],
            citation_note=r["citation_note"],
            is_deleted=is_deleted,
        )
        norm = normalize_goal_row(row, allow_zero=True)
        state[_goal_key(norm)] = norm
    return state


def restore_goal_version(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    target_version: int,
    *,
    actor_email: str | None = None,
    note: str | None = None,
    confirmed_at: datetime | None = None,
) -> dict[str, Any]:
    """Restore the full goal plan from `target_version` by appending a new immutable `vN+1`."""
    if isinstance(target_version, bool) or not isinstance(target_version, int) or target_version < 1:
        raise GoalValidationError(f"target_version must be a positive integer, got {target_version!r}")
    note = _validate_goal_text(note, field="note", max_len=MAX_GOAL_VERSION_NOTE_LEN, allow_newlines=True)

    ts = confirmed_at or utcnow()
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 29))",
        (f"goal_versions:{team_id}",),
    )

    ver_row = conn.execute(
        """
        SELECT
          v.version_id,
          v.version,
          v.source,
          v.plan_snapshot,
          EXISTS (
            SELECT 1
            FROM public.goal_version_rows r
            WHERE r.team_id = v.team_id
              AND r.version_id = v.version_id
              AND r.applied = true
          ) AS has_applied_rows
        FROM public.goal_versions v
        WHERE v.team_id = %s
          AND v.version = %s
        """,
        (team_id, target_version),
    ).fetchone()
    if ver_row is None:
        raise GoalValidationError(f"Goal version v{target_version} does not exist.")
    if ver_row["plan_snapshot"] is None and not ver_row["has_applied_rows"]:
        raise GoalValidationError(
            f"Goal version v{target_version} is an archive-only snapshot freeze and cannot be restored."
        )

    target_state = _reconstruct_version_state(conn, team_id, target_version, ver_row["plan_snapshot"])
    current_state = _load_active_state_map(conn, team_id)

    next_ver_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS next_version FROM public.goal_versions WHERE team_id = %s",
        (team_id,),
    ).fetchone()
    next_version = int(next_ver_row["next_version"])

    restore_note = note or f"Restored from v{target_version}"
    plan_snapshot_json = Jsonb(_serialize_plan_snapshot(target_state))
    new_ver_id = conn.execute(
        """
        INSERT INTO public.goal_versions
          (team_id, version, source, note, confirmed_by, confirmed_at, plan_snapshot)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING version_id
        """,
        (team_id, next_version, "runtime", restore_note, actor_email, ts, plan_snapshot_json),
    ).fetchone()["version_id"]

    active_rows = 0
    tombstones = 0
    for key in sorted(target_state.keys()):
        item = target_state[key]
        row_id = _insert_goal_version_row(conn, team_id, new_ver_id, item, applied=True)
        _upsert_goal_active(conn, team_id, new_ver_id, row_id, item, ts=ts)
        if item["is_deleted"]:
            tombstones += 1
        else:
            active_rows += 1

    removed_keys = 0
    for key in sorted(set(current_state.keys()) - set(target_state.keys())):
        prev = current_state[key]
        removal_item = {
            "subject": prev["subject"],
            "period": prev["period"],
            "metric": prev["metric"],
            "dimension_type": prev["dimension_type"],
            "dimension_key": prev["dimension_key"],
            "dimension_value": prev["dimension_value"],
            "dimension_value_norm": prev["dimension_value_norm"],
            "pipeline_id": prev["pipeline_id"],
            "pipeline_id_norm": prev["pipeline_id_norm"],
            "amount": None,
            "is_deleted": True,
            "source": "runtime",
            "citation_note": f"Removed by restore to v{target_version}",
        }
        _insert_goal_version_row(conn, team_id, new_ver_id, removal_item, applied=True)
        _delete_goal_active_key(conn, team_id, key)
        removed_keys += 1

    return {
        "ok": True,
        "restored_from_version": target_version,
        "version_id": str(new_ver_id),
        "version": next_version,
        "active_rows": active_rows,
        "tombstones": tombstones,
        "removed_keys": removed_keys,
        "note": restore_note,
    }


def resolve_effective_goals(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    *,
    period: str | None = None,
    pipeline_id: str | None = None,
    metric: str | None = None,
    fy_start_month: int | None = None,
    include_tombstones: bool = False,
) -> list[dict[str, Any]]:
    """Resolve effective Tier-1 + Tier-2 + 3-month rollup goals with exact provenance metadata."""
    fy_start = _resolve_workspace_fy_start_month(conn, team_id, fy_start_month)
    active_map = _load_active_state_map(conn, team_id)
    hubspot_map = _load_hubspot_aggregated_map(conn, team_id)

    direct_rows: dict[GoalKey, dict[str, Any]] = {}
    for key, item in active_map.items():
        if not item["is_deleted"] and item["amount"] is not None:
            direct_rows[key] = item
    for key, item in hubspot_map.items():
        if key not in active_map:
            direct_rows[key] = item

    monthly_rollups = _compute_monthly_rollups(direct_rows, fy_start_month=fy_start)

    metric_filter: str | None = None
    if metric:
        metric_filter, _ = resolve_goal_metric(metric)
    period_filter = period.strip() if period else None
    pipeline_filter = (pipeline_id.strip() or None) if pipeline_id is not None else None

    def _matches_filters(item: Mapping[str, Any]) -> bool:
        if period_filter is not None and item["period"] != period_filter:
            return False
        if metric_filter is not None and item["metric"] != metric_filter:
            return False
        if pipeline_id is not None:
            if (item.get("pipeline_id") or None) != pipeline_filter:
                return False
        return True

    def _enrich(
        key: GoalKey,
        item: Mapping[str, Any],
        *,
        is_monthly_rollup: bool,
        rollup_months: list[str],
    ) -> dict[str, Any]:
        spec = get_metric_spec(item["metric"])
        hs_direct = hubspot_map.get(key)
        rollup_base = monthly_rollups.get(key)
        is_deleted = bool(item.get("is_deleted", False))

        is_local_override = False
        baseline_amount: Decimal | None = None
        baseline_kind: str | None = None

        if is_deleted:
            provenance = "tombstone"
            provenance_label = "Cleared"
            if hs_direct is not None:
                baseline_amount = hs_direct["amount"]
                baseline_kind = "hubspot"
            elif rollup_base is not None:
                baseline_amount = rollup_base["amount"]
                baseline_kind = "monthly_rollup"
        elif is_monthly_rollup:
            provenance = "monthly_rollup"
            provenance_label = "Rolled up from 3 months"
            if rollup_base is not None and rollup_base.get("all_hubspot"):
                baseline_amount = rollup_base["amount"]
                baseline_kind = "monthly_rollup"
        elif key in active_map:
            if hs_direct is not None:
                is_local_override = True
                baseline_amount = hs_direct["amount"]
                baseline_kind = "hubspot"
                provenance = "local_override"
                provenance_label = "Edited in ForkOps"
            elif rollup_base is not None:
                is_local_override = True
                baseline_amount = rollup_base["amount"]
                baseline_kind = "monthly_rollup"
                provenance = "local_override"
                provenance_label = "Edited in ForkOps"
            else:
                src = str(item["source"])
                provenance = "forkops" if src == "runtime" else src
                provenance_label = "Edited in ForkOps" if src == "runtime" else f"From {src}"
        else:
            provenance = "hubspot"
            provenance_label = "From HubSpot"
            baseline_amount = item["amount"]
            baseline_kind = "hubspot"

        return {
            "period": item["period"],
            "metric": item["metric"],
            "metric_label": spec.label,
            "metric_unit": spec.unit,
            "metric_additive": spec.additive,
            "dimension_type": item["dimension_type"],
            "dimension_key": item["dimension_key"],
            "dimension_value": item["dimension_value"],
            "pipeline_id": item["pipeline_id"],
            "amount": None if is_deleted else item["amount"],
            "source": item["source"],
            "is_deleted": is_deleted,
            "citation_note": item.get("citation_note"),
            "observed_at": item.get("observed_at"),
            "is_local_override": is_local_override,
            "is_monthly_rollup": is_monthly_rollup,
            "rollup_months": rollup_months,
            "hubspot_baseline_amount": baseline_amount,
            "baseline_kind": baseline_kind,
            "provenance": provenance,
            "provenance_label": provenance_label,
        }

    results: list[tuple[GoalKey, dict[str, Any]]] = []
    for key, item in direct_rows.items():
        if _matches_filters(item):
            results.append((key, _enrich(key, item, is_monthly_rollup=False, rollup_months=[])))

    for key, rollup in monthly_rollups.items():
        if key in active_map or key in hubspot_map:
            continue
        if _matches_filters(rollup):
            results.append(
                (key, _enrich(key, rollup, is_monthly_rollup=True, rollup_months=list(rollup["rollup_months"])))
            )

    if include_tombstones:
        for key, item in active_map.items():
            if item["is_deleted"] and _matches_filters(item):
                results.append((key, _enrich(key, item, is_monthly_rollup=False, rollup_months=[])))

    results.sort(key=lambda pair: pair[0])
    return [row for _, row in results]


def capture_snapshot_goals(
    conn: psycopg.Connection[Any],
    team_id: UUID,
    snapshot_id: UUID,
) -> int:
    """Freeze all active Tier-1 (`goal_active`), uncovered Tier-2 HubSpot, and 3-month rollup goals."""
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
          AND NOT ga.is_deleted
          AND NOT gvr.is_deleted
          AND gvr.amount IS NOT NULL
        ON CONFLICT (team_id, snapshot_id, version_id, row_id) DO NOTHING
        """,
        (snapshot_id, team_id),
    )
    captured = int(res.rowcount or 0)

    # Also freeze uncovered Tier-2 read-only HubSpot native goals (matching v_goals precedence
    # and aggregating multi-row targets via SUM) via an archive-only `goal_versions` batch
    # (activate=False, applied=False, plan_snapshot=NULL) so Tier-1 precedence, `list_goal_versions`,
    # and `compute_goal_changes` remain completely untouched.
    hs_rows = conn.execute(
        """
        WITH hs_agg AS (
          SELECT
            ht.team_id,
            btrim(ht.period) AS period,
            lower(btrim(COALESCE(ht.metric, 'closed_won'))) AS metric,
            CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep' ELSE 'team' END AS dimension_type,
            CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team' END AS dimension_value,
            NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '') AS pipeline_id,
            pg_catalog.trim_scale(SUM(ht.target_amount)) AS target_amount,
            MAX(ht.synced_at) AS synced_at
          FROM public.hubspot_goal_targets ht
          WHERE ht.team_id = %s
            AND NULLIF(btrim(COALESCE(ht.period, '')), '') IS NOT NULL
            AND ht.target_amount IS NOT NULL
            AND ht.target_amount > 0
          GROUP BY
            ht.team_id,
            btrim(ht.period),
            lower(btrim(COALESCE(ht.metric, 'closed_won'))),
            CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN 'rep' ELSE 'team' END,
            CASE WHEN NULLIF(lower(btrim(COALESCE(ht.owner_email, ''))), '') IS NOT NULL THEN lower(btrim(ht.owner_email)) ELSE 'team' END,
            NULLIF(btrim(COALESCE(ht.pipeline_id, '')), '')
        )
        SELECT
          hs.period,
          hs.metric,
          hs.dimension_type,
          hs.dimension_value,
          hs.pipeline_id,
          hs.target_amount,
          hs.synced_at
        FROM hs_agg hs
        WHERE NOT EXISTS (
          SELECT 1
          FROM public.goal_active ga2
          WHERE ga2.team_id = hs.team_id
            AND ga2.period = hs.period
            AND ga2.metric = hs.metric
            AND ga2.dimension_type = hs.dimension_type
            AND ga2.dimension_key = ''
            AND ga2.dimension_value_norm = lower(btrim(hs.dimension_value))
            AND ga2.pipeline_id_norm = COALESCE(hs.pipeline_id, '')
        )
          AND NOT EXISTS (
            SELECT 1
            FROM public.snapshot_goal_rows sgr
            WHERE sgr.team_id = hs.team_id
              AND sgr.snapshot_id = %s
              AND sgr.period = hs.period
              AND sgr.metric = hs.metric
              AND sgr.dimension_type = hs.dimension_type
              AND sgr.dimension_key = ''
              AND lower(btrim(sgr.dimension_value)) = lower(btrim(hs.dimension_value))
              AND COALESCE(NULLIF(btrim(sgr.pipeline_id), ''), '') = COALESCE(hs.pipeline_id, '')
          )
        ORDER BY hs.synced_at DESC, hs.period ASC, hs.dimension_value ASC
        """,
        (team_id, snapshot_id),
    ).fetchall()

    deduped_hs: list[GoalRow] = []
    seen_keys: set[GoalKey] = set()
    for row in hs_rows:
        try:
            g = GoalRow(
                period=str(row["period"]).strip(),
                dimension_type=row["dimension_type"],
                dimension_key="",
                dimension_value=str(row["dimension_value"]).strip(),
                metric=str(row["metric"] or "closed_won").strip().lower(),
                pipeline_id=row["pipeline_id"],
                amount=normalize_goal_amount(row["target_amount"], metric=str(row["metric"] or "closed_won")),
                source="hubspot",
            )
            norm = normalize_goal_row(g)
        except GoalValidationError:
            continue
        key = _goal_key(norm)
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

    # Step 3: Synthesize uncovered 3-month -> quarterly rollups matching v_goals (respecting tombstones!).
    snap_meta = conn.execute(
        "SELECT fiscal_year_start_month FROM public.snapshots WHERE team_id = %s AND snapshot_id = %s",
        (team_id, snapshot_id),
    ).fetchone()
    fy_start = (
        validate_fy_start_month(int(snap_meta["fiscal_year_start_month"]))
        if snap_meta and snap_meta.get("fiscal_year_start_month") is not None
        else _resolve_workspace_fy_start_month(conn, team_id)
    )
    existing_snap_rows = conn.execute(
        """
        SELECT period, metric, dimension_type, dimension_key, dimension_value, pipeline_id, amount, source
        FROM public.snapshot_goal_rows
        WHERE team_id = %s AND snapshot_id = %s
        """,
        (team_id, snapshot_id),
    ).fetchall()

    snap_map: dict[GoalKey, dict[str, Any]] = {}
    for r in existing_snap_rows:
        dim_val = str(r["dimension_value"]).strip()
        pipe = (str(r["pipeline_id"]).strip() or None) if r["pipeline_id"] else None
        entry = {
            "period": str(r["period"]).strip(),
            "metric": str(r["metric"]).strip().lower(),
            "dimension_type": str(r["dimension_type"]).strip().lower(),
            "dimension_key": str(r["dimension_key"] or "").strip(),
            "dimension_value": dim_val,
            "dimension_value_norm": dim_val.lower(),
            "pipeline_id": pipe,
            "pipeline_id_norm": pipe or "",
            "amount": Decimal(str(r["amount"])),
            "is_deleted": False,
            "source": str(r["source"]),
        }
        snap_map[_goal_key(entry)] = entry

    active_keys = set(_load_active_state_map(conn, team_id).keys())
    rollups = _compute_monthly_rollups(snap_map, fy_start_month=fy_start)
    rollup_rows_to_freeze: list[GoalRow] = []
    for q_key, rollup in sorted(rollups.items()):
        if q_key in snap_map or q_key in active_keys:
            continue
        try:
            rollup_rows_to_freeze.append(
                GoalRow(
                    period=rollup["period"],
                    dimension_type=rollup["dimension_type"],
                    dimension_key=rollup["dimension_key"],
                    dimension_value=rollup["dimension_value"],
                    metric=rollup["metric"],
                    pipeline_id=rollup["pipeline_id"],
                    amount=normalize_goal_amount(rollup["amount"], metric=rollup["metric"]),
                    source=rollup["source"],
                    citation_note="Rolled up from 3 months",
                )
            )
        except GoalValidationError:
            continue

    if rollup_rows_to_freeze:
        batch_source: GoalSourceTag = (
            "hubspot" if all(r.source == "hubspot" for r in rollup_rows_to_freeze) else "runtime"
        )
        rollup_ver_id, _ = _record_goal_version_internal(
            conn,
            team_id,
            rollup_rows_to_freeze,
            source=batch_source,
            note="Snapshot freeze of 3-month quarterly goal rollups",
            activate=False,
            applied=False,
        )
        res_ru = conn.execute(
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
            (snapshot_id, team_id, rollup_ver_id),
        )
        captured += int(res_ru.rowcount or 0)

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
          r.is_deleted,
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

    prev_by_key: dict[tuple[str, str, str, str, str, str], Decimal | None] = {}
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
        is_deleted = bool(row["is_deleted"]) or row["amount"] is None
        amt = (
            None
            if is_deleted
            else normalize_goal_amount(row["amount"], metric=row["metric"], allow_zero=True)
        )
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
                "is_deleted": is_deleted,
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
