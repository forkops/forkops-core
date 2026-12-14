"""Typed read-only SQL compute hook contracts for ForkOps base packages (ForkOps 15 · Layer 3).

Allows governed, AST-validated, read-only package SQL queries (`spec.queries`) to plug
directly into base-engine calculations via `spec.config` without arbitrary Python or Wasm:

- `pacing.curve = {"type": "sql_query", "query_ref": "<qname>", "label"?: "..."}`
    Returns either:
      - Day checkpoints: `(day | day_index, cum_pct | cum_fraction)`
      - Monthly weights: `(month_index [1..3], weight)`
- `coverage.stage_weights_query = "<qname>"`
    Returns `(stage_id | stage_label | stage, weight)`
- `scope.deal_filter_query = "<qname>"` (Revenue Pulse) / `deal_filter_query = "<qname>"` (base engines)
    Returns `(hubspot_id | deal_hubspot_id)`

Every hook query is executed through `sql_query.py` inside `forkops_package_reader`
with per-query `SAVEPOINT` isolation and Viewer `row_scope`, and validated at compile
time in Gate 1 & Gate 2 before commit.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

HOOK_QUERY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z", re.ASCII)
MAX_SQL_CURVE_POINTS = 100
MAX_SQL_STAGE_WEIGHTS = 200
MAX_CUSTOM_PLAY_QUERIES = 12
MAX_CUSTOM_PLAY_ROWS = 500
MAX_HOOK_LABEL_CHARS = 36

HOOK_KIND_PACING_CURVE = "pacing_curve"
HOOK_KIND_STAGE_WEIGHTS = "stage_weights"
HOOK_KIND_DEAL_FILTER = "deal_filter"
HOOK_KIND_CUSTOM_PLAY = "custom_play"

VALID_CUSTOM_PLAY_CATEGORIES: frozenset[str] = frozenset({
    "close_now",
    "de_risk",
    "pipe_gen",
    "coach",
    "accelerate",
})
VALID_CUSTOM_PLAY_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low"})


@dataclass(frozen=True)
class ConfigSqlHookBinding:
    hook_kind: str
    config_path: str
    query_ref: str
    scenario_id: str | None = None

    @property
    def target_label(self) -> str:
        prefix = f"scenarios[{self.scenario_id!r}]." if self.scenario_id else ""
        return f"{prefix}config.{self.config_path}"


def validate_hook_query_ref(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not HOOK_QUERY_NAME_RE.fullmatch(raw.strip()):
        raise ValueError(
            f"{field} must be a lowercase query slug referencing an entry in spec.queries (e.g. 'enterprise_pacing_curve')"
        )
    return raw.strip()


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return Decimal(str(value))
    try:
        d = Decimal(str(value).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _int_val(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    d = _dec(value)
    if d is None or d != d.to_integral_value():
        return None
    return int(d)


def extract_active_config_sql_hooks(
    config: Mapping[str, Any] | None,
    *,
    extends: str | None = None,
    scenario_id: str | None = None,
) -> list[ConfigSqlHookBinding]:
    """Return typed SQL compute hook bindings referenced by a single config object."""
    if not isinstance(config, Mapping) or not config:
        return []
    out: list[ConfigSqlHookBinding] = []
    ext_base = str(extends or "").split("@", 1)[0].strip()

    # 1. Pacing curve SQL hook (revenue_pulse@v1)
    curve_candidates: list[tuple[str, Any]] = []
    pacing_sec = config.get("pacing")
    if isinstance(pacing_sec, Mapping) and "curve" in pacing_sec:
        curve_candidates.append(("pacing.curve.query_ref", pacing_sec.get("curve")))
    elif "pacing_curve" in config:
        curve_candidates.append(("pacing_curve.query_ref", config.get("pacing_curve")))
    for path_label, curve_obj in curve_candidates:
        if isinstance(curve_obj, Mapping) and curve_obj.get("type") in {"sql_query", "sql"}:
            qref = curve_obj.get("query_ref")
            if isinstance(qref, str) and qref.strip():
                out.append(
                    ConfigSqlHookBinding(
                        hook_kind=HOOK_KIND_PACING_CURVE,
                        config_path=path_label,
                        query_ref=qref.strip(),
                        scenario_id=scenario_id,
                    )
                )

    # 2. Coverage stage weights SQL hook (revenue_pulse@v1)
    cov_sec = config.get("coverage")
    if isinstance(cov_sec, Mapping):
        sw_ref = cov_sec.get("stage_weights_query")
        if isinstance(sw_ref, str) and sw_ref.strip():
            out.append(
                ConfigSqlHookBinding(
                    hook_kind=HOOK_KIND_STAGE_WEIGHTS,
                    config_path="coverage.stage_weights_query",
                    query_ref=sw_ref.strip(),
                    scenario_id=scenario_id,
                )
            )
    elif isinstance(config.get("stage_weights_query"), str) and config["stage_weights_query"].strip():
        out.append(
            ConfigSqlHookBinding(
                hook_kind=HOOK_KIND_STAGE_WEIGHTS,
                config_path="stage_weights_query",
                query_ref=config["stage_weights_query"].strip(),
                scenario_id=scenario_id,
            )
        )

    # 3. Scope deal filter SQL hook (revenue_pulse@v1 + ml_forecast@v1 + territory_design@v1)
    scope_sec = config.get("scope")
    if isinstance(scope_sec, Mapping) and isinstance(scope_sec.get("deal_filter_query"), str):
        df_ref = scope_sec["deal_filter_query"].strip()
        if df_ref:
            out.append(
                ConfigSqlHookBinding(
                    hook_kind=HOOK_KIND_DEAL_FILTER,
                    config_path="scope.deal_filter_query",
                    query_ref=df_ref,
                    scenario_id=scenario_id,
                )
            )
    elif isinstance(config.get("deal_filter_query"), str) and config["deal_filter_query"].strip():
        if not ext_base or ext_base in {"revenue_pulse", "ml_forecast", "human_forecast", "play_calling", "mbr_qbr", "forecast_call", "territory_design"}:
            out.append(
                ConfigSqlHookBinding(
                    hook_kind=HOOK_KIND_DEAL_FILTER,
                    config_path="deal_filter_query",
                    query_ref=config["deal_filter_query"].strip(),
                    scenario_id=scenario_id,
                )
            )

    # 4. Custom SQL play hooks (play_calling@v1 and forecast_call@v1)
    raw_custom_plays = config.get("custom_play_queries")
    if (
        isinstance(raw_custom_plays, Sequence)
        and not isinstance(raw_custom_plays, (str, bytes))
        and (not ext_base or ext_base in {"play_calling", "forecast_call"})
    ):
        for idx, raw_ref in enumerate(raw_custom_plays):
            if isinstance(raw_ref, str) and raw_ref.strip():
                out.append(
                    ConfigSqlHookBinding(
                        hook_kind=HOOK_KIND_CUSTOM_PLAY,
                        config_path=f"custom_play_queries[{idx}]",
                        query_ref=raw_ref.strip(),
                        scenario_id=scenario_id,
                    )
                )

    return out


def extract_spec_config_sql_hooks(spec: Mapping[str, Any]) -> list[ConfigSqlHookBinding]:
    """Return all typed SQL compute hook bindings from spec.config and every scenario.config."""
    if not isinstance(spec, Mapping):
        return []
    extends = spec.get("extends") if isinstance(spec.get("extends"), str) else None
    bindings = extract_active_config_sql_hooks(
        spec.get("config") if isinstance(spec.get("config"), Mapping) else None,
        extends=extends,
        scenario_id=None,
    )
    for scen in spec.get("scenarios") or ():
        if not isinstance(scen, Mapping):
            continue
        scen_cfg = scen.get("config")
        if not isinstance(scen_cfg, Mapping):
            continue
        sid = str(scen.get("id") or "")
        bindings.extend(
            extract_active_config_sql_hooks(scen_cfg, extends=extends, scenario_id=sid or None)
        )
    return bindings


def parse_sql_pacing_curve_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
) -> dict[str, Any]:
    """Parse governed SQL rows into a validated day-point or 3-month-weight curve structure.

    Accepted shapes:
      - Shape A (day checkpoints): `(day | day_index)` in 1..100 + `(cum_pct [0..100] | cum_fraction [0..1])`
      - Shape B (monthly weights): `(month_index [1..3])` + `(weight >= 0, positive total)`

    Returns:
      - `{"shape": "empty"}` when `rows` is empty (caller handles honest linear fallback)
      - `{"shape": "day_points", "points": [{"day": int, "cum_pct": Decimal}, ...]}`
      - `{"shape": "monthly_weights", "weights": [Decimal, Decimal, Decimal]}`
    """
    if not rows:
        return {"shape": "empty"}
    first = rows[0]
    if not isinstance(first, Mapping):
        raise ValueError(f"SQL pacing curve query '{query_ref}' returned non-object rows")

    keys = {str(k) for k in first.keys()}
    day_col = "day" if "day" in keys else ("day_index" if "day_index" in keys else None)
    pct_col = "cum_pct" if "cum_pct" in keys else ("cum_fraction" if "cum_fraction" in keys else None)

    if day_col is not None and pct_col is not None:
        if len(rows) > MAX_SQL_CURVE_POINTS:
            raise ValueError(
                f"SQL pacing curve query '{query_ref}' returned {len(rows)} rows (max {MAX_SQL_CURVE_POINTS} checkpoints)"
            )
        parsed_pts: list[tuple[int, Decimal]] = []
        seen_days: set[int] = set()
        for idx, row in enumerate(rows):
            d_val = _int_val(row.get(day_col))
            if d_val is None or not 1 <= d_val <= 100:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' row {idx} has invalid {day_col}={row.get(day_col)!r}; "
                    "expected integer in 1..100"
                )
            if d_val in seen_days:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' has duplicate {day_col}={d_val}"
                )
            seen_days.add(d_val)
            raw_v = _dec(row.get(pct_col))
            if raw_v is None:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' row {idx} has non-numeric {pct_col}={row.get(pct_col)!r}"
                )
            if pct_col == "cum_fraction":
                if raw_v < ZERO or raw_v > ONE:
                    raise ValueError(
                        f"SQL pacing curve '{query_ref}' row {idx} cum_fraction={raw_v} must be between 0 and 1"
                    )
                pct_val = raw_v * HUNDRED
            else:
                if raw_v < ZERO or raw_v > HUNDRED:
                    raise ValueError(
                        f"SQL pacing curve '{query_ref}' row {idx} cum_pct={raw_v} must be between 0 and 100"
                    )
                pct_val = raw_v
            parsed_pts.append((d_val, pct_val))

        parsed_pts.sort(key=lambda pair: pair[0])
        prev_pct = ZERO
        for d_val, pct_val in parsed_pts:
            if pct_val < prev_pct:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' cumulative values must be non-decreasing "
                    f"(day {d_val} dropped below prior checkpoint)"
                )
            prev_pct = pct_val
        return {
            "shape": "day_points",
            "points": [{"day": d, "cum_pct": p} for d, p in parsed_pts],
        }

    if "month_index" in keys and "weight" in keys:
        by_month: dict[int, Decimal] = {}
        for idx, row in enumerate(rows):
            m_val = _int_val(row.get("month_index"))
            if m_val not in {1, 2, 3}:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' row {idx} has invalid month_index={row.get('month_index')!r}; "
                    "expected integer 1, 2, or 3"
                )
            if m_val in by_month:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' has duplicate month_index={m_val}"
                )
            w_val = _dec(row.get("weight"))
            if w_val is None or w_val < ZERO:
                raise ValueError(
                    f"SQL pacing curve '{query_ref}' row {idx} weight={row.get('weight')!r} must be a non-negative number"
                )
            by_month[m_val] = w_val
        if set(by_month.keys()) != {1, 2, 3}:
            raise ValueError(
                f"SQL pacing curve '{query_ref}' monthly shape must return rows for month_index 1, 2, and 3; "
                f"got {sorted(by_month.keys())}"
            )
        weights = [by_month[1], by_month[2], by_month[3]]
        total = sum(weights, ZERO)
        if total <= ZERO:
            raise ValueError(
                f"SQL pacing curve '{query_ref}' monthly weights must sum to a positive number"
            )
        return {"shape": "monthly_weights", "weights": weights}

    raise ValueError(
        f"SQL pacing curve query '{query_ref}' must return either "
        "(day|day_index, cum_pct|cum_fraction) or (month_index, weight); "
        f"got columns: {', '.join(sorted(keys)) or 'none'}"
    )


def parse_sql_stage_weights_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
) -> dict[str, float]:
    """Parse governed SQL rows into a `{stage_id_or_label: weight_in_0_1}` map."""
    if not rows:
        return {}
    first = rows[0]
    if not isinstance(first, Mapping):
        raise ValueError(f"SQL stage_weights query '{query_ref}' returned non-object rows")
    if len(rows) > MAX_SQL_STAGE_WEIGHTS:
        raise ValueError(
            f"SQL stage_weights query '{query_ref}' returned {len(rows)} rows (max {MAX_SQL_STAGE_WEIGHTS})"
        )
    keys = {str(k) for k in first.keys()}
    stage_cols = [c for c in ("stage_id", "stage_label", "stage") if c in keys]
    if not stage_cols or "weight" not in keys:
        raise ValueError(
            f"SQL stage_weights query '{query_ref}' must return 'weight' and at least one of "
            "'stage_id', 'stage_label', or 'stage'; got columns: {', '.join(sorted(keys)) or 'none'}"
        )

    parsed_raw: list[tuple[list[str], float]] = []
    max_raw = 0.0
    for idx, row in enumerate(rows):
        w_dec = _dec(row.get("weight"))
        if w_dec is None or w_dec < ZERO or w_dec > HUNDRED:
            raise ValueError(
                f"SQL stage_weights '{query_ref}' row {idx} weight={row.get('weight')!r} "
                "must be a number in [0, 1] (or percentage in [0, 100])"
            )
        w_float = float(w_dec)
        if w_float > max_raw:
            max_raw = w_float
        row_keys: list[str] = []
        for col in stage_cols:
            raw_k = row.get(col)
            if raw_k is not None and str(raw_k).strip():
                row_keys.append(str(raw_k).strip())
        if row_keys:
            parsed_raw.append((row_keys, w_float))

    scale = 100.0 if max_raw > 1.0 else 1.0
    out: dict[str, float] = {}
    for row_keys, w_float in parsed_raw:
        norm_w = max(0.0, min(1.0, w_float / scale))
        for k in row_keys:
            out[k] = norm_w
    return out


def parse_sql_deal_filter_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
) -> frozenset[str]:
    """Parse governed SQL rows into a frozenset of allowed `hubspot_id` strings."""
    if not rows:
        return frozenset()
    first = rows[0]
    if not isinstance(first, Mapping):
        raise ValueError(f"SQL deal_filter query '{query_ref}' returned non-object rows")
    keys = {str(k) for k in first.keys()}
    id_col = "hubspot_id" if "hubspot_id" in keys else ("deal_hubspot_id" if "deal_hubspot_id" in keys else None)
    if id_col is None:
        raise ValueError(
            f"SQL deal_filter query '{query_ref}' must return column 'hubspot_id' (or 'deal_hubspot_id'); "
            f"got columns: {', '.join(sorted(keys)) or 'none'}"
        )
    allowed: set[str] = set()
    for row in rows:
        raw_id = row.get(id_col)
        if raw_id is not None and not isinstance(raw_id, bool):
            sid = str(raw_id).strip()
            if sid:
                allowed.add(sid)
    return frozenset(allowed)


def parse_sql_custom_play_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
) -> list[dict[str, Any]]:
    """Parse and validate governed SQL rows for Layer-3 custom play hooks (`play_calling@v1`).

    Required columns:
      - `play_key` (or `play_id`)
      - `headline`
      - `dollar_impact` (non-negative finite numeric)
      - `recommended_action`
    Optional columns:
      - `category` (`close_now` | `de_risk` | `pipe_gen` | `coach` | `accelerate`; default `de_risk`)
      - `severity` (`critical` | `high` | `medium` | `low`; default `medium`)
      - `owner_email`, `owner_name`, `hubspot_id` (or `deal_hubspot_id`), `dealname`,
        `dealstage`, `close_date`, `amount`, `inspection_question`, `evidence_summary`, `signal_detail`
    """
    if not rows:
        return []
    first = rows[0]
    if not isinstance(first, Mapping):
        raise ValueError(f"SQL custom_play query '{query_ref}' returned non-object rows")
    if len(rows) > MAX_CUSTOM_PLAY_ROWS:
        raise ValueError(
            f"SQL custom_play query '{query_ref}' returned {len(rows)} rows (max {MAX_CUSTOM_PLAY_ROWS})"
        )
    keys = {str(k) for k in first.keys()}
    key_col = "play_key" if "play_key" in keys else ("play_id" if "play_id" in keys else None)
    missing = [c for c in ("headline", "dollar_impact", "recommended_action") if c not in keys]
    if key_col is None:
        missing.insert(0, "play_key|play_id")
    if missing:
        raise ValueError(
            f"SQL custom_play query '{query_ref}' missing required column(s): {', '.join(missing)}; "
            f"got columns: {', '.join(sorted(keys)) or 'none'}"
        )

    out: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        pkey = str(row.get(key_col) or "").strip()
        if not pkey:
            raise ValueError(f"SQL custom_play '{query_ref}' row {idx} has empty {key_col}")
        headline = str(row.get("headline") or "").strip()
        if not headline:
            raise ValueError(f"SQL custom_play '{query_ref}' row {idx} has empty headline")
        rec_action = str(row.get("recommended_action") or "").strip()
        if not rec_action:
            raise ValueError(f"SQL custom_play '{query_ref}' row {idx} has empty recommended_action")

        impact = _dec(row.get("dollar_impact"))
        if impact is None or impact < ZERO:
            raise ValueError(
                f"SQL custom_play '{query_ref}' row {idx} dollar_impact={row.get('dollar_impact')!r} "
                "must be a non-negative number"
            )

        raw_cat = str(row.get("category") or "de_risk").strip().lower()
        if raw_cat not in VALID_CUSTOM_PLAY_CATEGORIES:
            raise ValueError(
                f"SQL custom_play '{query_ref}' row {idx} category={raw_cat!r} must be one of: "
                f"{', '.join(sorted(VALID_CUSTOM_PLAY_CATEGORIES))}"
            )

        raw_sev = str(row.get("severity") or "medium").strip().lower()
        if raw_sev not in VALID_CUSTOM_PLAY_SEVERITIES:
            raise ValueError(
                f"SQL custom_play '{query_ref}' row {idx} severity={raw_sev!r} must be one of: "
                f"{', '.join(sorted(VALID_CUSTOM_PLAY_SEVERITIES))}"
            )

        hid = str(row.get("hubspot_id") or row.get("deal_hubspot_id") or "").strip() or None
        amt_val: float | None = None
        if row.get("amount") not in (None, ""):
            amt_dec = _dec(row.get("amount"))
            if amt_dec is None or amt_dec < ZERO:
                raise ValueError(f"SQL custom_play '{query_ref}' row {idx} amount must be a non-negative number")
            amt_val = float(amt_dec)

        out.append({
            "play_key": pkey[:128],
            "headline": headline[:300],
            "category": raw_cat,
            "severity": raw_sev,
            "dollar_impact": float(impact),
            "recommended_action": rec_action[:500],
            "inspection_question": str(row.get("inspection_question") or "").strip()[:500] or None,
            "evidence_summary": str(row.get("evidence_summary") or "").strip()[:500] or None,
            "signal_detail": str(row.get("signal_detail") or "").strip()[:300] or None,
            "owner_email": str(row.get("owner_email") or "").strip().lower()[:160] or None,
            "owner_name": str(row.get("owner_name") or "").strip()[:128] or None,
            "hubspot_id": hid,
            "dealname": str(row.get("dealname") or "").strip()[:200] or None,
            "dealstage": str(row.get("dealstage") or "").strip()[:128] or None,
            "close_date": str(row.get("close_date") or "").strip()[:32] or None,
            "amount": amt_val,
        })
    return out


def validate_hook_gate2_schema(
    binding: ConfigSqlHookBinding,
    schema: Mapping[str, Any],
    *,
    numeric_pg_types: frozenset[str],
) -> list[dict[str, str]]:
    """Gate 2 compile-time schema & dry-run row check for a single SQL compute hook.

    Raises `ValueError` on missing columns, incompatible types, or invalid dry-run values.
    Returns non-blocking warnings (e.g., `hook_empty_result`) when dry-run returns 0 rows.
    """
    warnings: list[dict[str, str]] = []
    if schema.get("error"):
        err = schema["error"]
        msg = err.get("message") if isinstance(err, Mapping) else str(err)
        raise ValueError(
            f"{binding.target_label} references query '{binding.query_ref}', which failed dry-run: {msg}"
        )

    col_types: Mapping[str, str] = schema.get("col_types") or {}
    cols = set(col_types.keys())
    rows = list(schema.get("rows") or ())
    row_count = int(schema.get("row_count") or len(rows))

    def _check_numeric(col: str) -> None:
        pg_t = col_types.get(col, "unknown")
        if pg_t != "unknown" and pg_t not in numeric_pg_types:
            raise ValueError(
                f"{binding.target_label} query '{binding.query_ref}' column '{col}' has type '{pg_t}' "
                "(expected numeric/integer)"
            )

    if binding.hook_kind == HOOK_KIND_PACING_CURVE:
        day_col = "day" if "day" in cols else ("day_index" if "day_index" in cols else None)
        pct_col = "cum_pct" if "cum_pct" in cols else ("cum_fraction" if "cum_fraction" in cols else None)
        has_monthly = "month_index" in cols and "weight" in cols
        if day_col is not None and pct_col is not None:
            _check_numeric(day_col)
            _check_numeric(pct_col)
        elif has_monthly:
            _check_numeric("month_index")
            _check_numeric("weight")
        else:
            avail = ", ".join(sorted(cols)) or "none"
            raise ValueError(
                f"{binding.target_label} query '{binding.query_ref}' must return either "
                "(day|day_index, cum_pct|cum_fraction) or (month_index, weight); "
                f"available columns: {avail}."
            )
        if row_count == 0:
            warnings.append({
                "view_id": "revenue_pulse",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL pacing curve hook '{binding.query_ref}' returned 0 rows with default parameters; "
                    "runtime will fall back transparently to linear pace until rows are returned."
                ),
                "hint": "Check filter predicates in spec.queries['" + binding.query_ref + "'].",
            })
        elif rows:
            parse_sql_pacing_curve_rows(rows, query_ref=binding.query_ref)
        return warnings

    if binding.hook_kind == HOOK_KIND_STAGE_WEIGHTS:
        has_stage = any(c in cols for c in ("stage_id", "stage_label", "stage"))
        if not has_stage or "weight" not in cols:
            avail = ", ".join(sorted(cols)) or "none"
            raise ValueError(
                f"{binding.target_label} query '{binding.query_ref}' must return 'weight' and at least one of "
                f"'stage_id', 'stage_label', or 'stage'; available columns: {avail}."
            )
        _check_numeric("weight")
        if row_count == 0:
            warnings.append({
                "view_id": "revenue_pulse",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL stage_weights hook '{binding.query_ref}' returned 0 rows with default parameters; "
                    "open stages will fall back to static stage_weights or 1.0."
                ),
                "hint": "Verify stage conversion query filters in spec.queries['" + binding.query_ref + "'].",
            })
        elif rows:
            parse_sql_stage_weights_rows(rows, query_ref=binding.query_ref)
        return warnings

    if binding.hook_kind == HOOK_KIND_DEAL_FILTER:
        if "hubspot_id" not in cols and "deal_hubspot_id" not in cols:
            avail = ", ".join(sorted(cols)) or "none"
            raise ValueError(
                f"{binding.target_label} query '{binding.query_ref}' must return column 'hubspot_id' "
                f"(or 'deal_hubspot_id'); available columns: {avail}."
            )
        if row_count == 0:
            warnings.append({
                "view_id": "revenue_pulse",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL deal_filter hook '{binding.query_ref}' returned 0 deals with default parameters; "
                    "base package metrics will scope to an empty cohort."
                ),
                "hint": "Verify WHERE filters in spec.queries['" + binding.query_ref + "'] via query_workspace.",
            })
        elif rows:
            parse_sql_deal_filter_rows(rows, query_ref=binding.query_ref)
        return warnings

    if binding.hook_kind == HOOK_KIND_CUSTOM_PLAY:
        has_key = "play_key" in cols or "play_id" in cols
        missing = [c for c in ("headline", "dollar_impact", "recommended_action") if c not in cols]
        if not has_key:
            missing.insert(0, "play_key|play_id")
        if missing:
            avail = ", ".join(sorted(cols)) or "none"
            raise ValueError(
                f"{binding.target_label} query '{binding.query_ref}' missing required column(s): "
                f"{', '.join(missing)}; available columns: {avail}."
            )
        _check_numeric("dollar_impact")
        if "amount" in cols:
            _check_numeric("amount")
        if row_count == 0:
            warnings.append({
                "view_id": "play_board",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"Custom SQL play hook '{binding.query_ref}' returned 0 rows with default parameters; "
                    "no custom plays will fire until matching deals/signals appear."
                ),
                "hint": "Check filter predicates in spec.queries['" + binding.query_ref + "'].",
            })
        elif rows:
            parse_sql_custom_play_rows(rows, query_ref=binding.query_ref)
        return warnings

    return warnings
