"""Generic engine-declared SQL Slot Contract & read-only SAVEPOINT runner (ForkOps 17 M1).

Replaces ad-hoc `config_hooks.py` special cases with one declarative `SqlSlotContract`
abstraction shared across BOTH `sales_analytics` (`deal_scope`, `pacing_curve`,
`stage_weights`) and `sales_forecast` (`scope`, `amount`, `forecast_category`, `rollup`,
`win_probability`, `create_and_close`, `risk_flags`), plus any dynamic entry-point or
self-hosted Tier L3 engine.

Every slot query executes strictly read-only as `forkops_package_reader` inside a
per-query `SAVEPOINT` with Viewer `row_scope`, capped by Core's 3000 ms / 2000 row limits,
and validates AST + output columns/types/bounds at compile time (Gate 2) and runtime.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg import sql

from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import (
    ALLOWED_SCHEMA,
    LOCK_TIMEOUT_MS,
    MAX_COMBINED_BYTES,
    MAX_ROWS_PER_QUERY,
    READER_ROLE,
    STATEMENT_TIMEOUT_MS,
    TEMP_FILE_LIMIT,
    WORK_MEM_LIMIT,
    SQLExecutionError,
    SQLQueryLimitError,
    SQLValidationError,
    ValidatedQuery,
    _conn_is_intact,
    _normalize_row,
    _pg_type_name,
    _rollback_savepoint,
    _safe_execution_error,
    _transaction_is_idle,
    normalize_row_scope,
    validate_parameters,
    validate_sql,
)
from forkops_core.packages.errors import PackageError

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

MAX_SLOT_ROWS = MAX_ROWS_PER_QUERY  # 2000
MAX_SLOT_TIMEOUT_MS = STATEMENT_TIMEOUT_MS  # 3000
SLOT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z", re.ASCII)
QUERY_REF_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z", re.ASCII)
ISO_DATE_OR_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\Z"
)

SlotColumnType = Literal["text", "numeric", "integer", "boolean", "date", "timestamptz"]
FallbackBehavior = Literal["default_for_missing_rows", "fail_closed"]

NUMERIC_PG_TYPES: frozenset[str] = frozenset({"integer", "bigint", "numeric"})
INTEGER_PG_TYPES: frozenset[str] = frozenset({"integer", "bigint"})
DATE_PG_TYPES: frozenset[str] = frozenset({"date", "timestamp", "timestamptz", "text"})
TEXT_PG_TYPES: frozenset[str] = frozenset({"text", "uuid", "integer", "bigint"})
BOOLEAN_PG_TYPES: frozenset[str] = frozenset({"boolean"})

POINT_IN_TIME_DEAL_VIEWS: frozenset[str] = frozenset({"v_deals_as_of", "v_deal_timeline"})
LIVE_ONLY_DEAL_VIEWS: frozenset[str] = frozenset({"v_deals"})

VALID_FORECAST_CATEGORIES: frozenset[str] = frozenset({
    "commit",
    "most_likely",
    "best_case",
    "pipeline",
    "omitted",
})
VALID_FLAG_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low"})
VALID_PLAY_CATEGORIES: frozenset[str] = frozenset({
    "close_now",
    "de_risk",
    "pipe_gen",
    "coach",
    "accelerate",
})


class SlotValidationError(PackageError):
    """Raised when a SQL slot binding, schema, or output violates its SqlSlotContract."""


@dataclass(frozen=True)
class SlotColumnSpec:
    """Strict column schema and value-bounds specification for a SQL slot output column."""

    name: str
    col_type: SlotColumnType
    aliases: tuple[str, ...] = ()
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    allowed_values: frozenset[str] | None = None
    allow_null: bool = False
    max_length: int | None = None

    def all_names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


@dataclass(frozen=True)
class SqlSlotContract:
    """Engine-declared contract for a single read-only SQL compute slot."""

    slot_name: str
    required_columns: tuple[SlotColumnSpec, ...]
    optional_columns: tuple[SlotColumnSpec, ...] = ()
    max_rows: int = MAX_SLOT_ROWS
    timeout_ms: int = MAX_SLOT_TIMEOUT_MS
    fallback_behavior: FallbackBehavior = "default_for_missing_rows"
    supports_point_in_time: bool = False
    alternate_shapes: tuple[tuple[SlotColumnSpec, ...], ...] = ()
    step: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.slot_name, str) or not SLOT_NAME_RE.fullmatch(self.slot_name):
            raise ValueError(f"Invalid slot_name {self.slot_name!r}")
        if not (1 <= self.max_rows <= MAX_SLOT_ROWS):
            raise ValueError(
                f"Slot '{self.slot_name}' max_rows={self.max_rows} must be within Core limits 1..{MAX_SLOT_ROWS}"
            )
        if not (1 <= self.timeout_ms <= MAX_SLOT_TIMEOUT_MS):
            raise ValueError(
                f"Slot '{self.slot_name}' timeout_ms={self.timeout_ms} must be within Core limits 1..{MAX_SLOT_TIMEOUT_MS}"
            )
        if self.fallback_behavior not in {"default_for_missing_rows", "fail_closed"}:
            raise ValueError(
                f"Slot '{self.slot_name}' fallback_behavior must be 'default_for_missing_rows' or 'fail_closed'"
            )

    def candidate_shapes(self) -> tuple[tuple[SlotColumnSpec, ...], ...]:
        return (self.required_columns, *self.alternate_shapes)

    def to_metadata(self) -> dict[str, Any]:
        return {
            "slot_name": self.slot_name,
            "step": self.step or self.slot_name,
            "required_columns": [
                {"name": c.name, "type": c.col_type, **({"aliases": list(c.aliases)} if c.aliases else {})}
                for c in self.required_columns
            ],
            "optional_columns": [
                {"name": c.name, "type": c.col_type, **({"aliases": list(c.aliases)} if c.aliases else {})}
                for c in self.optional_columns
            ],
            "max_rows": self.max_rows,
            "timeout_ms": self.timeout_ms,
            "fallback_behavior": self.fallback_behavior,
            "supports_point_in_time": self.supports_point_in_time,
            "description": self.description,
        }


@dataclass(frozen=True)
class SlotBinding:
    """Active binding of a package query slug onto an engine's declared SQL slot."""

    slot_name: str
    query_ref: str
    source_path: str
    scenario_id: str | None = None
    is_legacy_shim: bool = False
    legacy_hook_kind: str | None = None

    @property
    def target_label(self) -> str:
        prefix = f"scenarios[{self.scenario_id!r}]." if self.scenario_id else ""
        return f"{prefix}{self.source_path}"


@dataclass(frozen=True)
class SlotExecutionResult:
    """Validated runtime output of a single executed SQL slot."""

    slot_name: str
    query_ref: str
    rows: tuple[dict[str, Any], ...]
    columns: tuple[str, ...]
    column_types: tuple[str, ...]
    views_referenced: tuple[str, ...] = ()
    point_in_time_compatible: bool = True
    execution_ms: float = 0.0
    warning: str | None = None
    error: dict[str, Any] | None = None
    matched_shape_index: int = 0
    sql: str | None = None


# ── Official Built-In SQL Slot Contracts ──────────────────────────────────────

SALES_ANALYTICS_SLOT_CONTRACTS: dict[str, SqlSlotContract] = {
    "deal_scope": SqlSlotContract(
        slot_name="deal_scope",
        step="scope",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
        ),
        max_rows=MAX_SLOT_ROWS,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Restricts Sales Analytics metrics to the returned deal hubspot_id cohort.",
    ),
    "pacing_curve": SqlSlotContract(
        slot_name="pacing_curve",
        step="pacing_curve",
        required_columns=(
            SlotColumnSpec("day", "integer", aliases=("day_index",), min_value=ONE, max_value=HUNDRED),
            SlotColumnSpec("cum_pct", "numeric", aliases=("cum_fraction",), min_value=ZERO, max_value=HUNDRED),
        ),
        alternate_shapes=(
            (
                SlotColumnSpec("month_index", "integer", min_value=ONE, max_value=Decimal(3)),
                SlotColumnSpec("weight", "numeric", min_value=ZERO),
            ),
        ),
        max_rows=100,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=False,
        description="Supplies custom quarter bookings pacing curve (day checkpoints or 3 monthly weights).",
    ),
    "stage_weights": SqlSlotContract(
        slot_name="stage_weights",
        step="stage_weights",
        required_columns=(
            SlotColumnSpec("stage_id", "text", aliases=("stage_label", "stage")),
            SlotColumnSpec("weight", "numeric", min_value=ZERO, max_value=HUNDRED),
        ),
        optional_columns=(
            SlotColumnSpec("stage_label", "text", allow_null=True),
            SlotColumnSpec("stage", "text", allow_null=True),
        ),
        max_rows=200,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=False,
        description="Supplies custom per-stage probability weights in [0, 1] (or [0, 100]%) for coverage.",
    ),
}

SALES_FORECAST_SLOT_CONTRACTS: dict[str, SqlSlotContract] = {
    "scope": SqlSlotContract(
        slot_name="scope",
        step="scope",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
        ),
        max_rows=MAX_SLOT_ROWS,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Replaces/restricts the active deal cohort entering Human and Statistical forecast tracks.",
    ),
    "amount": SqlSlotContract(
        slot_name="amount",
        step="amount",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
            SlotColumnSpec("forecast_amount", "numeric", min_value=ZERO),
        ),
        optional_columns=(
            SlotColumnSpec("reason", "text", allow_null=True, max_length=300),
        ),
        max_rows=MAX_SLOT_ROWS,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Overrides baseline per-deal forecast amount prior to YAML amount rules.",
    ),
    "forecast_category": SqlSlotContract(
        slot_name="forecast_category",
        step="forecast_category",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
            SlotColumnSpec("forecast_category", "text", allowed_values=VALID_FORECAST_CATEGORIES),
        ),
        optional_columns=(
            SlotColumnSpec("reason", "text", allow_null=True, max_length=300),
        ),
        max_rows=MAX_SLOT_ROWS,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Overrides baseline human forecast_category per deal prior to YAML category rules.",
    ),
    "rollup": SqlSlotContract(
        slot_name="rollup",
        step="rollup",
        required_columns=(
            SlotColumnSpec("node_id", "text", aliases=("node_key",)),
            SlotColumnSpec("adjusted_call", "numeric", min_value=ZERO),
        ),
        optional_columns=(
            SlotColumnSpec("note", "text", allow_null=True, max_length=500),
        ),
        max_rows=500,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=False,
        description="Overrides baseline human roll-up call per hierarchy node prior to YAML rollup rules.",
    ),
    "win_probability": SqlSlotContract(
        slot_name="win_probability",
        step="win_probability",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
            SlotColumnSpec("win_probability", "numeric", min_value=ZERO, max_value=ONE),
        ),
        optional_columns=(
            SlotColumnSpec("reason", "text", allow_null=True, max_length=300),
        ),
        max_rows=MAX_SLOT_ROWS,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Replaces baseline Empirical Bayes per-deal win probability (in [0, 1]) prior to YAML rules.",
    ),
    "create_and_close": SqlSlotContract(
        slot_name="create_and_close",
        step="create_and_close",
        required_columns=(
            SlotColumnSpec("period_key", "text"),
            SlotColumnSpec("expected_amount", "numeric", min_value=ZERO),
        ),
        optional_columns=(
            SlotColumnSpec("p10", "numeric", min_value=ZERO, allow_null=True),
            SlotColumnSpec("p50", "numeric", min_value=ZERO, allow_null=True),
            SlotColumnSpec("p90", "numeric", min_value=ZERO, allow_null=True),
        ),
        max_rows=100,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=True,
        description="Replaces baseline create-and-close yield estimate prior to YAML create_and_close rules.",
    ),
    "risk_flags": SqlSlotContract(
        slot_name="risk_flags",
        step="risk_flags",
        required_columns=(
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",)),
            SlotColumnSpec("category", "text"),
            SlotColumnSpec("severity", "text", allowed_values=VALID_FLAG_SEVERITIES),
            SlotColumnSpec("title", "text", max_length=300),
            SlotColumnSpec("detail", "text", max_length=500),
        ),
        # Alternate shape supports legacy `custom_play_queries` backwards compatibility cleanly
        # without colliding with the new ForkOps 17 `risk_flags` shape.
        alternate_shapes=(
            (
                SlotColumnSpec("play_key", "text", aliases=("play_id",), max_length=128),
                SlotColumnSpec("headline", "text", max_length=300),
                SlotColumnSpec("dollar_impact", "numeric", min_value=ZERO),
                SlotColumnSpec("recommended_action", "text", max_length=500),
            ),
        ),
        optional_columns=(
            SlotColumnSpec("play_key", "text", aliases=("play_id",), allow_null=True, max_length=128),
            SlotColumnSpec("dollar_impact", "numeric", min_value=ZERO, allow_null=True),
            SlotColumnSpec("category", "text", allow_null=True),
            SlotColumnSpec("severity", "text", allowed_values=VALID_FLAG_SEVERITIES, allow_null=True),
            SlotColumnSpec("hubspot_id", "text", aliases=("deal_hubspot_id",), allow_null=True),
            SlotColumnSpec("owner_email", "text", allow_null=True, max_length=160),
            SlotColumnSpec("owner_name", "text", allow_null=True, max_length=128),
            SlotColumnSpec("dealname", "text", allow_null=True, max_length=200),
            SlotColumnSpec("dealstage", "text", allow_null=True, max_length=128),
            SlotColumnSpec("close_date", "text", allow_null=True, max_length=32),
            SlotColumnSpec("amount", "numeric", min_value=ZERO, allow_null=True),
            SlotColumnSpec("inspection_question", "text", allow_null=True, max_length=500),
            SlotColumnSpec("evidence_summary", "text", allow_null=True, max_length=500),
            SlotColumnSpec("signal_detail", "text", allow_null=True, max_length=300),
        ),
        max_rows=500,
        timeout_ms=MAX_SLOT_TIMEOUT_MS,
        fallback_behavior="default_for_missing_rows",
        supports_point_in_time=False,
        description="Emits custom deal inspection risk flags or legacy custom plays (alerts only).",
    ),
}

ALL_BUILTIN_SLOT_CONTRACTS: dict[str, dict[str, SqlSlotContract]] = {
    "sales_analytics": SALES_ANALYTICS_SLOT_CONTRACTS,
    "sales_forecast": SALES_FORECAST_SLOT_CONTRACTS,
}


def _to_dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    try:
        d = Decimal(str(value).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    d = _to_dec(value)
    if d is None or d != d.to_integral_value():
        return None
    return int(d)


def validate_slot_query_ref(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not QUERY_REF_RE.fullmatch(raw.strip()):
        raise SlotValidationError(
            f"{field} must be a lowercase query slug referencing an entry in spec.queries"
        )
    return raw.strip()


def validate_slot_bindings(
    raw_slots: Any,
    *,
    queries: Mapping[str, Any],
    slot_contracts: Mapping[str, SqlSlotContract] | None = None,
    target_prefix: str = "slots",
) -> dict[str, str]:
    """Validate a `{slot_name: query_ref}` mapping at compile time (Gate 1)."""
    if raw_slots is None:
        return {}
    if not isinstance(raw_slots, Mapping):
        raise SlotValidationError(f"{target_prefix} must be an object mapping slot_name -> query_ref")
    canonical: dict[str, str] = {}
    for raw_name, raw_ref in raw_slots.items():
        if not isinstance(raw_name, str) or not SLOT_NAME_RE.fullmatch(raw_name.strip()):
            raise SlotValidationError(
                f"{target_prefix} key {raw_name!r} must be a lowercase slot slug"
            )
        sname = raw_name.strip()
        if slot_contracts is not None and sname not in slot_contracts:
            avail = ", ".join(sorted(slot_contracts.keys())) or "none"
            raise SlotValidationError(
                f"{target_prefix}.{sname} is not a declared SQL slot for this engine; "
                f"available slots: {avail}"
            )
        qref = validate_slot_query_ref(raw_ref, f"{target_prefix}.{sname}")
        if qref not in queries:
            raise SlotValidationError(
                f"{target_prefix}.{sname} references undeclared package query '{qref}'; "
                "declare it in spec.queries first."
            )
        canonical[sname] = qref
    return canonical


def extract_spec_slot_bindings(
    spec: Mapping[str, Any],
    *,
    extends: str | None = None,
    include_legacy_hooks: bool = True,
) -> list[SlotBinding]:
    """Extract all SQL slot bindings from `spec.slots`, `spec.config.slots`, scenarios, and legacy hooks."""
    if not isinstance(spec, Mapping):
        return []
    eff_extends = extends if extends is not None else (spec.get("extends") if isinstance(spec.get("extends"), str) else None)
    bindings: list[SlotBinding] = []

    def _add_slots_map(raw_map: Any, *, source_prefix: str, scenario_id: str | None = None) -> None:
        if not isinstance(raw_map, Mapping):
            return
        for sname, qref in raw_map.items():
            if isinstance(sname, str) and isinstance(qref, str) and sname.strip() and qref.strip():
                bindings.append(
                    SlotBinding(
                        slot_name=sname.strip(),
                        query_ref=qref.strip(),
                        source_path=f"{source_prefix}.{sname.strip()}",
                        scenario_id=scenario_id,
                        is_legacy_shim=False,
                    )
                )

    _add_slots_map(spec.get("slots"), source_prefix="slots")
    cfg = spec.get("config")
    if isinstance(cfg, Mapping) and isinstance(cfg.get("slots"), Mapping):
        # Active config.slots (including merged scenario overrides) takes precedence over top-level slots
        # for the same slot_name while preserving distinct slots.
        cfg_slot_names = {
            str(k).strip()
            for k, v in cfg["slots"].items()
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
        }
        bindings = [b for b in bindings if not (b.scenario_id is None and b.slot_name in cfg_slot_names)]
        _add_slots_map(cfg.get("slots"), source_prefix="config.slots")

    for scen in spec.get("scenarios") or ():
        if not isinstance(scen, Mapping):
            continue
        sid = str(scen.get("id") or "") or None
        scen_cfg = scen.get("config")
        if isinstance(scen_cfg, Mapping):
            _add_slots_map(scen_cfg.get("slots"), source_prefix="config.slots", scenario_id=sid)

    if include_legacy_hooks:
        from forkops_core.packages.config_hooks import (
            extract_spec_config_sql_hooks,
            hook_binding_to_slot_binding,
        )

        # Track explicit slot bindings so explicit `slots:` takes clean precedence over legacy hooks
        # for single-valued slots (multi-query `custom_play_queries` always appends).
        explicit_keys = {(b.scenario_id, b.slot_name) for b in bindings if b.slot_name != "risk_flags"}
        for hook in extract_spec_config_sql_hooks(spec):
            sb = hook_binding_to_slot_binding(hook, extends=eff_extends)
            if (sb.scenario_id, sb.slot_name) not in explicit_keys:
                bindings.append(sb)

    return bindings


def is_query_point_in_time_compatible(validated_sql: ValidatedQuery) -> bool:
    """Return True if a SQL slot query is safe for point-in-time bitemporal backtesting.

    Queries referencing live `v_deals` fail closed (`False`); queries over `v_deals_as_of`
    or `v_deal_timeline` (or non-deal reference views) return `True`.
    """
    views = {v.lower() for v in validated_sql.views}
    if views & LIVE_ONLY_DEAL_VIEWS:
        return False
    return True


def _match_shape(
    contract: SqlSlotContract,
    available_cols: set[str],
) -> tuple[int, tuple[SlotColumnSpec, ...], dict[str, str]] | None:
    """Match available query columns against required_columns or alternate_shapes."""
    for shape_idx, shape in enumerate(contract.candidate_shapes()):
        col_map: dict[str, str] = {}
        ok = True
        for spec in shape:
            matched = next((alias for alias in spec.all_names() if alias in available_cols), None)
            if matched is None:
                ok = False
                break
            col_map[spec.name] = matched
        if ok:
            return shape_idx, shape, col_map
    return None


def _check_pg_type_compat(
    spec: SlotColumnSpec,
    pg_type: str,
    *,
    slot_name: str,
    query_ref: str,
    actual_col: str,
) -> None:
    if not pg_type or pg_type == "unknown":
        return
    if spec.col_type == "numeric" and pg_type not in NUMERIC_PG_TYPES:
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' column '{actual_col}' has PG type '{pg_type}' (expected numeric)"
        )
    if spec.col_type == "integer" and pg_type not in INTEGER_PG_TYPES and pg_type not in NUMERIC_PG_TYPES:
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' column '{actual_col}' has PG type '{pg_type}' (expected integer)"
        )
    if spec.col_type == "boolean" and pg_type not in BOOLEAN_PG_TYPES:
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' column '{actual_col}' has PG type '{pg_type}' (expected boolean)"
        )
    if spec.col_type in {"date", "timestamptz"} and pg_type not in DATE_PG_TYPES:
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' column '{actual_col}' has PG type '{pg_type}' (expected {spec.col_type})"
        )


def _coerce_column_value(
    spec: SlotColumnSpec,
    raw: Any,
    *,
    slot_name: str,
    query_ref: str,
    row_idx: int,
    actual_col: str,
) -> Any:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if spec.allow_null:
            return None
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}' cannot be null/empty"
        )

    if spec.col_type == "numeric":
        d = _to_dec(raw)
        if d is None:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={raw!r} must be numeric"
            )
        # Special case: pacing_curve `cum_fraction` alias is strictly in [0, 1]
        if actual_col == "cum_fraction" and (d < ZERO or d > ONE):
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} cum_fraction={d} must be between 0 and 1"
            )
        if spec.min_value is not None and d < spec.min_value:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={d} must be >= {spec.min_value}"
            )
        if spec.max_value is not None and d > spec.max_value:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={d} must be <= {spec.max_value}"
            )
        return d

    if spec.col_type == "integer":
        iv = _to_int(raw)
        if iv is None:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={raw!r} must be an integer"
            )
        d = Decimal(iv)
        if spec.min_value is not None and d < spec.min_value:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={iv} must be >= {spec.min_value}"
            )
        if spec.max_value is not None and d > spec.max_value:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={iv} must be <= {spec.max_value}"
            )
        return iv

    if spec.col_type == "boolean":
        if not isinstance(raw, bool):
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}' must be boolean"
            )
        return raw

    if spec.col_type in {"date", "timestamptz"}:
        if isinstance(raw, (date, datetime)):
            return raw.isoformat()
        s = str(raw).strip()
        if not ISO_DATE_OR_TS_RE.fullmatch(s):
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={raw!r} must be an ISO date/timestamp"
            )
        return s

    # text
    if isinstance(raw, bool):
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}' must be text"
        )
    s = str(raw).strip()
    if not s and not spec.allow_null:
        raise SlotValidationError(
            f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}' cannot be empty"
        )
    if spec.allowed_values is not None:
        norm = s.lower()
        if norm not in spec.allowed_values:
            raise SlotValidationError(
                f"Slot '{slot_name}' query '{query_ref}' row {row_idx} column '{actual_col}'={s!r} "
                f"must be one of: {', '.join(sorted(spec.allowed_values))}"
            )
        s = norm
    if spec.max_length is not None:
        s = s[: spec.max_length]
    return s


def validate_slot_columns(
    contract: SqlSlotContract,
    col_types: Mapping[str, str],
    *,
    query_ref: str,
) -> tuple[int, tuple[SlotColumnSpec, ...], dict[str, str]]:
    """Validate column presence and PostgreSQL column types against `SqlSlotContract`."""
    available = {str(k) for k in col_types.keys()}
    matched = _match_shape(contract, available)
    if matched is None:
        shapes_desc = " or ".join(
            "(" + ", ".join("|".join(c.all_names()) for c in shape) + ")"
            for shape in contract.candidate_shapes()
        )
        raise SlotValidationError(
            f"Slot '{contract.slot_name}' query '{query_ref}' must return columns {shapes_desc}; "
            f"got: {', '.join(sorted(available)) or 'none'}"
        )
    shape_idx, shape, col_map = matched
    for cspec in shape:
        actual = col_map[cspec.name]
        _check_pg_type_compat(
            cspec,
            str(col_types.get(actual) or "unknown"),
            slot_name=contract.slot_name,
            query_ref=query_ref,
            actual_col=actual,
        )
    for opt in contract.optional_columns:
        actual = next((a for a in opt.all_names() if a in available), None)
        if actual is not None and actual not in col_map.values():
            _check_pg_type_compat(
                opt,
                str(col_types.get(actual) or "unknown"),
                slot_name=contract.slot_name,
                query_ref=query_ref,
                actual_col=actual,
            )
    return shape_idx, shape, col_map


def validate_slot_rows(
    contract: SqlSlotContract,
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
    col_types: Mapping[str, str] | None = None,
    allow_empty: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Validate slot output rows against `SqlSlotContract` schema, types, and bounds.

    Returns `(normalized_rows, matched_shape_index)`.
    """
    if len(rows) > contract.max_rows:
        raise SlotValidationError(
            f"Slot '{contract.slot_name}' query '{query_ref}' returned {len(rows)} rows "
            f"(max {contract.max_rows})"
        )

    effective_col_types: dict[str, str] = {}
    if col_types:
        effective_col_types = {str(k): str(v) for k, v in col_types.items()}
    elif rows and isinstance(rows[0], Mapping):
        effective_col_types = {str(k): "unknown" for k in rows[0].keys()}

    if not rows:
        shape_idx = 0
        if effective_col_types:
            shape_idx, _, _ = validate_slot_columns(contract, effective_col_types, query_ref=query_ref)
        if contract.fallback_behavior == "fail_closed" and not allow_empty:
            raise SlotValidationError(
                f"Slot '{contract.slot_name}' query '{query_ref}' returned 0 rows and contract requires fail_closed"
            )
        return [], shape_idx

    if not isinstance(rows[0], Mapping):
        raise SlotValidationError(f"Slot '{contract.slot_name}' query '{query_ref}' returned non-object rows")

    shape_idx, shape, col_map = validate_slot_columns(contract, effective_col_types, query_ref=query_ref)

    opt_map: dict[str, tuple[SlotColumnSpec, str]] = {}
    avail_cols = set(effective_col_types.keys())
    for opt in contract.optional_columns:
        if opt.name in col_map:
            continue
        actual = next((a for a in opt.all_names() if a in avail_cols), None)
        if actual is not None:
            opt_map[opt.name] = (opt, actual)

    normalized: list[dict[str, Any]] = []
    for ridx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise SlotValidationError(f"Slot '{contract.slot_name}' query '{query_ref}' row {ridx} is not an object")
        out_row: dict[str, Any] = {}
        for cspec in shape:
            actual = col_map[cspec.name]
            val = _coerce_column_value(
                cspec,
                row.get(actual),
                slot_name=contract.slot_name,
                query_ref=query_ref,
                row_idx=ridx,
                actual_col=actual,
            )
            out_row[cspec.name] = val
            if actual != cspec.name:
                out_row[actual] = val
        for opt_name, (ospec, actual) in opt_map.items():
            val = _coerce_column_value(
                ospec,
                row.get(actual),
                slot_name=contract.slot_name,
                query_ref=query_ref,
                row_idx=ridx,
                actual_col=actual,
            )
            out_row[opt_name] = val
            if actual != opt_name:
                out_row[actual] = val
        normalized.append(out_row)

    # Extra semantic invariants for pacing_curve (monotonic checkpoints / 3-month completeness).
    if contract.slot_name == "pacing_curve" and normalized:
        if shape_idx == 0:
            seen_days: set[int] = set()
            pts: list[tuple[int, Decimal]] = []
            use_frac = "cum_fraction" in col_map.values()
            for r in normalized:
                d_val = int(r["day"])
                if d_val in seen_days:
                    raise SlotValidationError(
                        f"Slot 'pacing_curve' query '{query_ref}' has duplicate day={d_val}"
                    )
                seen_days.add(d_val)
                p_val = Decimal(r["cum_pct"]) * HUNDRED if use_frac else Decimal(r["cum_pct"])
                pts.append((d_val, p_val))
            pts.sort(key=lambda pair: pair[0])
            prev_p = ZERO
            for d_val, p_val in pts:
                if p_val < prev_p:
                    raise SlotValidationError(
                        f"Slot 'pacing_curve' query '{query_ref}' cumulative values must be non-decreasing "
                        f"(day {d_val} dropped below prior checkpoint)"
                    )
                prev_p = p_val
        elif shape_idx == 1:
            by_month: dict[int, Decimal] = {}
            for r in normalized:
                m_val = int(r["month_index"])
                if m_val in by_month:
                    raise SlotValidationError(
                        f"Slot 'pacing_curve' query '{query_ref}' has duplicate month_index={m_val}"
                    )
                by_month[m_val] = Decimal(r["weight"])
            if set(by_month.keys()) != {1, 2, 3}:
                raise SlotValidationError(
                    f"Slot 'pacing_curve' query '{query_ref}' monthly shape must return rows for "
                    f"month_index 1, 2, and 3; got {sorted(by_month.keys())}"
                )
            if sum(by_month.values(), ZERO) <= ZERO:
                raise SlotValidationError(
                    f"Slot 'pacing_curve' query '{query_ref}' monthly weights must sum to a positive number"
                )

    return normalized, shape_idx


def _run_slot_queries_pg(
    reader: Reader,
    *,
    prepared: Sequence[tuple[SlotBinding, SqlSlotContract, ValidatedQuery, dict[str, Any]]],
    row_scope: Mapping[str, Any] | None = None,
    as_of: str | date | datetime | None = None,
    dry_run_limit: int | None = None,
    require_read_only: bool = True,
) -> list[tuple[SlotBinding, SqlSlotContract, ValidatedQuery, list[str], list[str], list[dict[str, Any]], float]]:
    """Execute slot queries read-only as `forkops_package_reader` inside per-query SAVEPOINTs."""
    merged_scope: dict[str, Any] = {}
    reader_scope = getattr(reader, "row_scope", None)
    if isinstance(reader_scope, Mapping):
        merged_scope.update(reader_scope)
    if row_scope is not None:
        merged_scope.update(row_scope)
    scope_vals = normalize_row_scope(merged_scope or None)

    as_of_str: str | None = None
    if as_of is not None:
        if isinstance(as_of, (date, datetime)):
            as_of_str = as_of.isoformat()
        elif isinstance(as_of, str) and ISO_DATE_OR_TS_RE.fullmatch(as_of.strip()):
            as_of_str = as_of.strip()
        else:
            raise SlotValidationError(f"Invalid as_of date for SQL slot execution: {as_of!r}")

    team_uuid = UUID(str(reader.team_id))
    conn = reader.conn
    was_idle = _transaction_is_idle(conn)
    combined_bytes = 2
    out: list[tuple[SlotBinding, SqlSlotContract, ValidatedQuery, list[str], list[str], list[dict[str, Any]], float]] = []

    with conn.transaction(force_rollback=True):
        if was_idle:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        elif require_read_only:
            row = conn.execute("SHOW transaction_read_only").fetchone()
            read_only_val = (
                row["transaction_read_only"]
                if isinstance(row, Mapping)
                else (row[0] if row else None)
            )
            if str(read_only_val).lower() != "on":
                raise SQLExecutionError("SQL slot execution requires a read-only transaction")
        conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'")
        conn.execute("SET LOCAL standard_conforming_strings = on")
        conn.execute(f"SET LOCAL work_mem = '{WORK_MEM_LIMIT}'")
        conn.execute("SAVEPOINT forkops_slot_temp_limit")
        try:
            conn.execute(f"SET LOCAL temp_file_limit = '{TEMP_FILE_LIMIT}'")
        except psycopg.errors.InsufficientPrivilege:
            conn.execute("ROLLBACK TO SAVEPOINT forkops_slot_temp_limit")
        finally:
            conn.execute("RELEASE SAVEPOINT forkops_slot_temp_limit")
        if getattr(reader, "enforce_user_rls", False):
            conn.execute("RESET ROLE")
        conn.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(ALLOWED_SCHEMA)))

        actor_role_val = str(getattr(reader, "actor_role", None) or "viewer").strip().lower()
        if actor_role_val not in {"owner", "member", "viewer"}:
            actor_role_val = "viewer"
        actor_email_val = str(getattr(reader, "actor_email", None) or "").strip().lower()
        reader_user_id = getattr(reader, "user_id", None)
        user_id_val = str(UUID(str(reader_user_id))) if reader_user_id is not None else ""
        set_user_id_guc = bool(getattr(reader, "permission_aware_sync", False) or reader_user_id is not None)

        def _pin_gucs(timeout_ms: int) -> None:
            eff_timeout = min(timeout_ms, MAX_SLOT_TIMEOUT_MS)
            conn.execute(f"SET LOCAL statement_timeout = '{eff_timeout}ms'")
            conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_uuid))))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_role = {}").format(sql.Literal(actor_role_val)))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_email = {}").format(sql.Literal(actor_email_val)))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_user_id = {}").format(sql.Literal(user_id_val)))
            if set_user_id_guc:
                conn.execute(sql.SQL("SET LOCAL forkops.user_id = {}").format(sql.Literal(user_id_val)))
            conn.execute(
                sql.SQL("SET LOCAL forkops.scope_owner_email = {}").format(
                    sql.Literal(scope_vals.get("owner_email", ""))
                )
            )
            conn.execute(
                sql.SQL("SET LOCAL forkops.scope_segment = {}").format(
                    sql.Literal(scope_vals.get("segment", ""))
                )
            )
            conn.execute(
                sql.SQL("SET LOCAL forkops.scope_pipeline_id = {}").format(
                    sql.Literal(scope_vals.get("pipeline_id", ""))
                )
            )
            if as_of_str is not None:
                conn.execute(
                    sql.SQL("SET LOCAL forkops.as_of_date = {}").format(sql.Literal(as_of_str))
                )

        _pin_gucs(MAX_SLOT_TIMEOUT_MS)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(READER_ROLE)))

        for idx, (binding, contract, vsql, bound) in enumerate(prepared):
            _pin_gucs(contract.timeout_ms)
            row_cap = min(contract.max_rows, MAX_SLOT_ROWS)
            if dry_run_limit is not None:
                row_cap = min(row_cap, dry_run_limit)
            sp_ident = sql.Identifier(f"slot_{idx}")
            t0 = perf_counter()
            conn.execute(sql.SQL("SAVEPOINT {}").format(sp_ident))
            try:
                cur = conn.cursor(name=f"forkops_slot_{idx}")
                cur.itersize = row_cap + 1
                if vsql.parameters:
                    cur.execute(vsql.exec_sql, bound)
                else:
                    cur.execute(vsql.exec_sql)
                raw_rows = cur.fetchmany(row_cap + 1)
                if dry_run_limit is None and len(raw_rows) > row_cap:
                    raise SQLQueryLimitError(
                        f"Slot '{contract.slot_name}' query '{binding.query_ref}' exceeded max_rows ({row_cap})"
                    )
                if dry_run_limit is not None and len(raw_rows) > row_cap:
                    raw_rows = raw_rows[:row_cap]
                desc_list = cur.description or ()
                columns = [d.name for d in desc_list]
                col_types = [_pg_type_name(getattr(d, "type_code", None)) for d in desc_list]
                norm_rows = [_normalize_row(r) for r in raw_rows]
                if not columns and norm_rows:
                    columns = list(norm_rows[0].keys())
                    col_types = ["unknown"] * len(columns)
                encoded_size = len(
                    json.dumps({"columns": columns, "rows": norm_rows}, allow_nan=False).encode("utf-8")
                )
                if combined_bytes + encoded_size + 1 > MAX_COMBINED_BYTES:
                    raise SQLQueryLimitError(
                        f"Slot '{contract.slot_name}' exceeded combined JSON byte limit"
                    )
                combined_bytes += encoded_size + 1
                cur.close()
                conn.execute(sql.SQL("RELEASE SAVEPOINT {}").format(sp_ident))
                out.append((binding, contract, vsql, columns, col_types, norm_rows, (perf_counter() - t0) * 1000.0))
            except psycopg.Error as exc:
                if _conn_is_intact(conn):
                    _rollback_savepoint(conn, sp_ident)
                raise _safe_execution_error(exc, query_name=binding.query_ref, views=vsql.views) from None
            except Exception:
                if _conn_is_intact(conn):
                    _rollback_savepoint(conn, sp_ident)
                raise

    return out


def execute_slot_queries(
    reader: Reader,
    *,
    bindings: Sequence[SlotBinding],
    queries: Mapping[str, Any],
    slot_contracts: Mapping[str, SqlSlotContract],
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, Any] | None = None,
    as_of: str | date | datetime | None = None,
    require_read_only: bool = True,
) -> dict[str, SlotExecutionResult]:
    """Execute bound SQL slots read-only as `forkops_package_reader` and validate against contracts."""
    if not bindings or getattr(reader, "conn", None) is None:
        return {}
    params_map = dict(params or {})
    prepared: list[tuple[SlotBinding, SqlSlotContract, ValidatedQuery, dict[str, Any]]] = []
    for binding in bindings:
        contract = slot_contracts.get(binding.slot_name)
        if contract is None:
            raise SlotValidationError(f"No SqlSlotContract declared for slot '{binding.slot_name}'")
        qdef = queries.get(binding.query_ref)
        if qdef is None:
            raise SlotValidationError(
                f"{binding.target_label} references undeclared query '{binding.query_ref}'"
            )
        sql_text = qdef if isinstance(qdef, str) else str(qdef.get("sql") or "")
        qdefaults = dict(qdef.get("defaults") or {}) if isinstance(qdef, Mapping) else {}
        vsql = validate_sql(sql_text)
        merged_in = {**qdefaults, **params_map}
        bound_in = {p: merged_in[p] for p in vsql.parameters if p in merged_in}
        bound = validate_parameters(vsql, bound_in)
        prepared.append((binding, contract, vsql, bound))

    executed = _run_slot_queries_pg(
        reader,
        prepared=prepared,
        row_scope=row_scope,
        as_of=as_of,
        require_read_only=require_read_only,
    )
    results: dict[str, SlotExecutionResult] = {}
    for binding, contract, vsql, columns, col_types, raw_rows, elapsed_ms in executed:
        col_type_map = dict(zip(columns, col_types, strict=False))
        norm_rows, shape_idx = validate_slot_rows(
            contract,
            raw_rows,
            query_ref=binding.query_ref,
            col_types=col_type_map,
            allow_empty=False,
        )
        pit_ok = is_query_point_in_time_compatible(vsql)
        warning = (
            f"Slot '{contract.slot_name}' query '{binding.query_ref}' returned 0 rows; "
            "using default baseline for missing rows."
            if not norm_rows
            else None
        )
        key = binding.slot_name if binding.slot_name not in results else f"{binding.slot_name}:{binding.query_ref}"
        results[key] = SlotExecutionResult(
            slot_name=binding.slot_name,
            query_ref=binding.query_ref,
            rows=tuple(norm_rows),
            columns=tuple(columns),
            column_types=tuple(col_types),
            views_referenced=vsql.views,
            point_in_time_compatible=pit_ok,
            execution_ms=round(elapsed_ms, 2),
            warning=warning,
            matched_shape_index=shape_idx,
            sql=vsql.sql.strip() or None,
        )
    return results


def resolve_slot_results_from_datasets(
    *,
    bindings: Sequence[SlotBinding],
    slot_contracts: Mapping[str, SqlSlotContract],
    sql_datasets: Mapping[str, Mapping[str, Any]],
    queries: Mapping[str, Any] | None = None,
) -> dict[str, SlotExecutionResult]:
    """Validate pre-executed `sql_datasets` envelopes against declared `SqlSlotContract`s."""
    results: dict[str, SlotExecutionResult] = {}
    for binding in bindings:
        contract = slot_contracts.get(binding.slot_name)
        if contract is None:
            continue
        ds = sql_datasets.get(binding.query_ref)
        if not isinstance(ds, Mapping):
            continue
        if ds.get("error"):
            if contract.fallback_behavior == "fail_closed":
                err = ds["error"]
                msg = err.get("message") if isinstance(err, Mapping) else str(err)
                raise SlotValidationError(
                    f"Slot '{contract.slot_name}' query '{binding.query_ref}' failed: {msg}"
                )
            continue

        raw_cols = ds.get("columns") or []
        col_names: list[str] = []
        col_types_list: list[str] = []
        for c in raw_cols:
            if isinstance(c, Mapping) and c.get("name"):
                col_names.append(str(c["name"]))
                col_types_list.append(str(c.get("type") or "unknown"))
            elif isinstance(c, str):
                col_names.append(c)
                col_types_list.append("unknown")
        col_type_map = dict(zip(col_names, col_types_list, strict=False))
        raw_rows = list(ds.get("rows") or ())
        norm_rows, shape_idx = validate_slot_rows(
            contract,
            raw_rows,
            query_ref=binding.query_ref,
            col_types=col_type_map or None,
            allow_empty=False,
        )

        views_ref: tuple[str, ...] = ()
        pit_ok = True
        slot_sql: str | None = None
        if queries and binding.query_ref in queries:
            qdef = queries[binding.query_ref]
            qsql = (qdef if isinstance(qdef, str) else str(qdef.get("sql") or "")).strip()
            if qsql:
                slot_sql = qsql
                try:
                    vsql = validate_sql(qsql)
                    views_ref = vsql.views
                    pit_ok = is_query_point_in_time_compatible(vsql)
                except SQLValidationError:
                    pass

        key = binding.slot_name if binding.slot_name not in results else f"{binding.slot_name}:{binding.query_ref}"
        results[key] = SlotExecutionResult(
            slot_name=binding.slot_name,
            query_ref=binding.query_ref,
            rows=tuple(norm_rows),
            columns=tuple(col_names),
            column_types=tuple(col_types_list),
            views_referenced=views_ref,
            point_in_time_compatible=pit_ok,
            execution_ms=float(ds.get("execution_ms") or 0.0),
            warning=(
                f"Slot '{contract.slot_name}' query '{binding.query_ref}' returned 0 rows."
                if not norm_rows
                else None
            ),
            matched_shape_index=shape_idx,
            sql=slot_sql,
        )
    return results


def validate_slot_gate2(
    reader: Reader,
    *,
    binding: SlotBinding,
    query_sql: str,
    contract: SqlSlotContract,
    bound_params: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Compile-time Gate 2 AST + live PostgreSQL dry-run schema & bounds verification for a SQL slot."""
    vsql = validate_sql(query_sql)
    bound = validate_parameters(vsql, bound_params)
    executed = _run_slot_queries_pg(
        reader,
        prepared=[(binding, contract, vsql, bound)],
        dry_run_limit=min(contract.max_rows, 50),
        require_read_only=False,
    )
    _, _, _, columns, col_types, raw_rows, _ = executed[0]
    col_type_map = dict(zip(columns, col_types, strict=False))
    # Always verify output column names & PG types, plus row value bounds when rows exist.
    validate_slot_columns(contract, col_type_map, query_ref=binding.query_ref)
    warnings: list[dict[str, str]] = []
    if not raw_rows:
        warnings.append({
            "code": "slot_empty_result",
            "target": binding.target_label,
            "message": (
                f"SQL slot '{contract.slot_name}' query '{binding.query_ref}' returned 0 rows "
                "during compile-time dry-run."
            ),
        })
    else:
        validate_slot_rows(
            contract,
            raw_rows,
            query_ref=binding.query_ref,
            col_types=col_type_map,
            allow_empty=True,
        )
    return warnings


def slot_results_to_legacy_hook_results(
    slot_results: Mapping[str, SlotExecutionResult],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project validated `SlotExecutionResult`s into legacy `sql_hook_results` + config overrides.

    Preserves 100% compatibility with existing `sales_analytics` (`deal_scope`,
    `pacing_curve`, `stage_weights`) and `sales_forecast` (`scope`, `risk_flags`)
    consumers while also passing full `slot_results` forward to step-aware engines.
    """
    from forkops_core.packages import config_hooks

    resolved: dict[str, Any] = {}
    cfg_overrides: dict[str, Any] = {}
    allowed_sets: list[frozenset[str]] = []
    custom_play_batches: list[tuple[str, list[dict[str, Any]]]] = []

    for res in slot_results.values():
        rows = list(res.rows)
        if res.slot_name in {"deal_scope", "scope"}:
            allowed_sets.append(
                config_hooks.parse_sql_deal_filter_rows(rows, query_ref=res.query_ref)
            )
        elif res.slot_name == "stage_weights":
            weights = config_hooks.parse_sql_stage_weights_rows(rows, query_ref=res.query_ref)
            if weights:
                resolved["stage_weights"] = weights
                cov_ov = dict(cfg_overrides.get("coverage") or {})
                cov_ov["stage_weights"] = {str(k): float(v) for k, v in weights.items()}
                cov_ov["weighting"] = "stage_weights"
                cfg_overrides["coverage"] = cov_ov
        elif res.slot_name == "pacing_curve":
            parsed_curve = config_hooks.parse_sql_pacing_curve_rows(rows, query_ref=res.query_ref)
            resolved["pacing_curve"] = parsed_curve
            resolved["pacing_curve_rows"] = rows
            resolved["pacing_curve_query_ref"] = res.query_ref
            if parsed_curve.get("shape") == "monthly_weights":
                pacing_ov = dict(cfg_overrides.get("pacing") or {})
                pacing_ov["curve"] = {
                    "type": "monthly_weights",
                    "weights": [float(w) for w in parsed_curve["weights"]],
                }
                cfg_overrides["pacing"] = pacing_ov
            elif parsed_curve.get("shape") == "day_points":
                pacing_ov = dict(cfg_overrides.get("pacing") or {})
                pacing_ov["curve"] = {
                    "type": "day_points",
                    "points": [
                        {"day": int(pt["day"]), "cum_pct": float(pt["cum_pct"])}
                        for pt in parsed_curve["points"]
                    ],
                }
                cfg_overrides["pacing"] = pacing_ov
        elif res.slot_name == "risk_flags" and res.matched_shape_index == 1:
            parsed_plays = config_hooks.parse_sql_custom_play_rows(rows, query_ref=res.query_ref)
            custom_play_batches.append((res.query_ref, parsed_plays))

    if allowed_sets:
        combined = allowed_sets[0]
        for s in allowed_sets[1:]:
            combined = combined & s
        resolved["allowed_deal_ids"] = combined
    if custom_play_batches:
        resolved["custom_play_rows"] = custom_play_batches
    if slot_results:
        resolved["slots"] = dict(slot_results)

    return resolved, cfg_overrides
