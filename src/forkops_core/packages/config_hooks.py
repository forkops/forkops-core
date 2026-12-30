"""Backwards-compatible deprecation shim mapping legacy Layer-3 SQL hooks onto `SqlSlotContract`.

Legacy config keys remain 100% supported so existing forks and tests never break:
  - `scope.deal_filter_query` / `deal_filter_query` -> `slots.deal_scope` (`sales_analytics`) or `slots.scope` (`sales_forecast`)
  - `pacing.curve = {"type": "sql_query", "query_ref": "<q>"}` -> `slots.pacing_curve`
  - `coverage.stage_weights_query` / `stage_weights_query` -> `slots.stage_weights`
  - `custom_play_queries: ["<q>", ...]` -> `slots.risk_flags`

New packages should declare bindings directly under `slots: {<slot_name>: <query_ref>}`
validated against engine-declared `SqlSlotContract`s in `forkops_core.packages.slots`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.slots import (
    SALES_ANALYTICS_SLOT_CONTRACTS,
    SALES_FORECAST_SLOT_CONTRACTS,
    SlotBinding,
    SlotValidationError,
    SqlSlotContract,
    validate_slot_columns,
    validate_slot_rows,
)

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

LEGACY_HOOK_TO_SLOT: dict[str, str] = {
    HOOK_KIND_PACING_CURVE: "pacing_curve",
    HOOK_KIND_STAGE_WEIGHTS: "stage_weights",
    HOOK_KIND_DEAL_FILTER: "deal_scope",
    HOOK_KIND_CUSTOM_PLAY: "risk_flags",
}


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


def hook_binding_to_slot_binding(
    binding: ConfigSqlHookBinding,
    *,
    extends: str | None = None,
) -> SlotBinding:
    """Map a legacy `ConfigSqlHookBinding` onto a canonical `SqlSlotContract` `SlotBinding`."""
    ext_base = str(extends or "").split("@", 1)[0].strip()
    if binding.hook_kind == HOOK_KIND_DEAL_FILTER:
        slot_name = "scope" if ext_base == "sales_forecast" else "deal_scope"
    else:
        slot_name = LEGACY_HOOK_TO_SLOT.get(binding.hook_kind, binding.hook_kind)
    return SlotBinding(
        slot_name=slot_name,
        query_ref=binding.query_ref,
        source_path=f"config.{binding.config_path}",
        scenario_id=binding.scenario_id,
        is_legacy_shim=True,
        legacy_hook_kind=binding.hook_kind,
    )


def legacy_hook_contract(hook_kind: str, *, extends: str | None = None) -> SqlSlotContract | None:
    """Return the canonical `SqlSlotContract` backing a legacy hook kind."""
    ext_base = str(extends or "").split("@", 1)[0].strip()
    if hook_kind == HOOK_KIND_DEAL_FILTER:
        return (
            SALES_FORECAST_SLOT_CONTRACTS["scope"]
            if ext_base == "sales_forecast"
            else SALES_ANALYTICS_SLOT_CONTRACTS["deal_scope"]
        )
    if hook_kind == HOOK_KIND_PACING_CURVE:
        return SALES_ANALYTICS_SLOT_CONTRACTS["pacing_curve"]
    if hook_kind == HOOK_KIND_STAGE_WEIGHTS:
        return SALES_ANALYTICS_SLOT_CONTRACTS["stage_weights"]
    if hook_kind == HOOK_KIND_CUSTOM_PLAY:
        return SALES_FORECAST_SLOT_CONTRACTS["risk_flags"]
    return None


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


def extract_active_config_sql_hooks(
    config: Mapping[str, Any] | None,
    *,
    extends: str | None = None,
    scenario_id: str | None = None,
) -> list[ConfigSqlHookBinding]:
    """Return legacy typed SQL compute hook bindings referenced by a single config object."""
    if not isinstance(config, Mapping) or not config:
        return []
    out: list[ConfigSqlHookBinding] = []
    ext_base = str(extends or "").split("@", 1)[0].strip()

    # 1. Pacing curve SQL hook -> slots.pacing_curve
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

    # 2. Coverage stage weights SQL hook -> slots.stage_weights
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

    # 3. Scope deal filter SQL hook -> slots.deal_scope / slots.scope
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
        if not ext_base or ext_base in {"sales_analytics", "sales_forecast"}:
            out.append(
                ConfigSqlHookBinding(
                    hook_kind=HOOK_KIND_DEAL_FILTER,
                    config_path="deal_filter_query",
                    query_ref=config["deal_filter_query"].strip(),
                    scenario_id=scenario_id,
                )
            )

    # 4. Custom SQL inspection signal hooks -> slots.risk_flags
    raw_custom_plays = config.get("custom_play_queries")
    if (
        isinstance(raw_custom_plays, Sequence)
        and not isinstance(raw_custom_plays, (str, bytes))
        and (not ext_base or ext_base in {"sales_forecast"})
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
    """Return all legacy typed SQL compute hook bindings from spec.config and every scenario.config."""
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
    """Parse governed SQL rows via `pacing_curve` `SqlSlotContract` into day_points or monthly_weights."""
    if not rows:
        return {"shape": "empty"}
    contract = SALES_ANALYTICS_SLOT_CONTRACTS["pacing_curve"]
    try:
        norm_rows, shape_idx = validate_slot_rows(contract, rows, query_ref=query_ref)
    except SlotValidationError as exc:
        raise ValueError(str(exc)) from None

    if shape_idx == 0:
        first_keys = set(rows[0].keys()) if isinstance(rows[0], Mapping) else set()
        use_frac = "cum_fraction" in first_keys and "cum_pct" not in first_keys
        parsed_pts = sorted(
            (int(r["day"]), (Decimal(r["cum_pct"]) * HUNDRED if use_frac else Decimal(r["cum_pct"])))
            for r in norm_rows
        )
        return {
            "shape": "day_points",
            "points": [{"day": d, "cum_pct": p} for d, p in parsed_pts],
        }

    by_month = {int(r["month_index"]): Decimal(r["weight"]) for r in norm_rows}
    return {"shape": "monthly_weights", "weights": [by_month[1], by_month[2], by_month[3]]}


def parse_sql_stage_weights_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    query_ref: str,
) -> dict[str, float]:
    """Parse governed SQL rows via `stage_weights` `SqlSlotContract` into `{stage: weight_in_0_1}`."""
    if not rows:
        return {}
    contract = SALES_ANALYTICS_SLOT_CONTRACTS["stage_weights"]
    try:
        norm_rows, _ = validate_slot_rows(contract, rows, query_ref=query_ref)
    except SlotValidationError as exc:
        raise ValueError(str(exc)) from None

    parsed_raw: list[tuple[list[str], float]] = []
    max_raw = 0.0
    for orig_row, norm_row in zip(rows, norm_rows, strict=False):
        w_float = float(norm_row["weight"])
        if w_float > max_raw:
            max_raw = w_float
        row_keys: list[str] = []
        for col in ("stage_id", "stage_label", "stage"):
            raw_k = orig_row.get(col) if isinstance(orig_row, Mapping) else norm_row.get(col)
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
    """Parse governed SQL rows via `deal_scope`/`scope` `SqlSlotContract` into allowed `hubspot_id`s."""
    if not rows:
        return frozenset()
    if not isinstance(rows[0], Mapping):
        raise ValueError(f"SQL deal_filter query '{query_ref}' returned non-object rows")
    keys = {str(k) for k in rows[0].keys()}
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
    """Parse governed SQL rows via `risk_flags` `SqlSlotContract` (legacy custom_play shape)."""
    if not rows:
        return []
    if not isinstance(rows[0], Mapping):
        raise ValueError(f"SQL custom_play query '{query_ref}' returned non-object rows")
    if len(rows) > MAX_CUSTOM_PLAY_ROWS:
        raise ValueError(
            f"SQL custom_play query '{query_ref}' returned {len(rows)} rows (max {MAX_CUSTOM_PLAY_ROWS})"
        )
    keys = {str(k) for k in rows[0].keys()}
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
    """Gate 2 compile-time schema & dry-run check delegating to `SqlSlotContract`."""
    warnings: list[dict[str, str]] = []
    if schema.get("error"):
        err = schema["error"]
        msg = err.get("message") if isinstance(err, Mapping) else str(err)
        raise ValueError(
            f"{binding.target_label} references query '{binding.query_ref}', which failed dry-run: {msg}"
        )

    col_types: Mapping[str, str] = schema.get("col_types") or {}
    rows = list(schema.get("rows") or ())
    row_count = int(schema.get("row_count") or len(rows))
    contract = legacy_hook_contract(binding.hook_kind)

    if contract is not None:
        try:
            validate_slot_columns(contract, col_types, query_ref=binding.query_ref)
        except SlotValidationError as exc:
            raise ValueError(f"{binding.target_label}: {exc}") from None

    # Validate row contents / empty warnings preserving exact legacy codes
    if binding.hook_kind == HOOK_KIND_PACING_CURVE:
        if row_count == 0:
            warnings.append({
                "view_id": "sales_analytics",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL pacing curve hook '{binding.query_ref}' returned 0 rows with default parameters; "
                    "runtime will fall back transparently to linear pace until rows are returned."
                ),
                "hint": f"Check filter predicates in spec.queries['{binding.query_ref}'].",
            })
        elif rows:
            parse_sql_pacing_curve_rows(rows, query_ref=binding.query_ref)
    elif binding.hook_kind == HOOK_KIND_STAGE_WEIGHTS:
        if row_count == 0:
            warnings.append({
                "view_id": "sales_analytics",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL stage_weights hook '{binding.query_ref}' returned 0 rows with default parameters; "
                    "open stages will fall back to static stage_weights or 1.0."
                ),
                "hint": f"Verify stage conversion query filters in spec.queries['{binding.query_ref}'].",
            })
        elif rows:
            parse_sql_stage_weights_rows(rows, query_ref=binding.query_ref)
    elif binding.hook_kind == HOOK_KIND_DEAL_FILTER:
        if row_count == 0:
            warnings.append({
                "view_id": "sales_analytics",
                "severity": "warning",
                "code": "hook_empty_result",
                "target": binding.target_label,
                "message": (
                    f"SQL deal_filter hook '{binding.query_ref}' returned 0 deals with default parameters; "
                    "base package metrics will scope to an empty cohort."
                ),
                "hint": f"Verify WHERE filters in spec.queries['{binding.query_ref}'] via query_workspace.",
            })
        elif rows:
            parse_sql_deal_filter_rows(rows, query_ref=binding.query_ref)
    elif binding.hook_kind == HOOK_KIND_CUSTOM_PLAY:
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
                "hint": f"Check filter predicates in spec.queries['{binding.query_ref}'].",
            })
        elif rows:
            parse_sql_custom_play_rows(rows, query_ref=binding.query_ref)

    return warnings
