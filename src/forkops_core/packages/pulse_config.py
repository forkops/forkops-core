"""Canonical Sales Analytics configuration schema, validation, and override diffing.

Brings `sales_analytics@v1` onto the same self-describing `config_schema` +
`default_config` contract as `sales_forecast@v1` while retaining full support
for flat fork config keys (`goal_pacing`, `compare`, `exclude_deal_types`,
`min_deal_amount`, `coverage_green`, `coverage_amber`, `flat_base_tabs`,
`threshold_overrides`).
"""

from __future__ import annotations

import difflib
import math
from collections.abc import Mapping
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.config_hooks import validate_hook_query_ref
from forkops_core.packages.pacing_curve import CURVE_TYPES, validate_pacing_curve_spec
from forkops_core.packages.semantic_profile import validate_revenue_field

VALID_STRATIFICATIONS: frozenset[str] = frozenset({"stage_and_slip", "stage_only", "portfolio"})
VALID_TARGET_MODES: frozenset[str] = frozenset({"dynamic_bridge", "horizon_stlq", "static_multiple"})

DEFAULT_FORWARD_COVERAGE_CONFIG: dict[str, Any] = {
    "lookback_quarters": 4,
    "creation_run_rate_weeks": 8,
    "include_slip_in": True,
    "include_pull_in": True,
    "include_create_and_close": True,
    "stratification": "stage_and_slip",
    "stage_prior_strength": 5,
    "slip_prior_strength": 5,
    "min_cohort_deals": 5,
    "max_truncation_share": Decimal("0.15"),
    "creation_cutoff_ratio": Decimal("0.25"),
    "on_track_pct": Decimal("95.0"),
    "watch_pct": Decimal("85.0"),
    "dated_conversion_override": None,
    "slip_in_rate_override": None,
    "slipped_conversion_override": None,
    "create_and_close_share_override": None,
    "baseline_weekly_creation_override": None,
    "target_mode": "dynamic_bridge",
    "static_multiple": Decimal("3.0"),
}


def _fc_decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _fc_int(name: str, value: Any, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _fc_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _fc_dec(
    name: str,
    value: Any,
    *,
    minimum: Decimal | None = None,
    maximum: Decimal | None = None,
    exclusive_min: bool = False,
) -> Decimal:
    parsed = _fc_decimal(value)
    if parsed is None:
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None:
        if (exclusive_min and parsed <= minimum) or (not exclusive_min and parsed < minimum):
            op = ">" if exclusive_min else ">="
            raise ValueError(f"{name} must be {op} {minimum}")
    if maximum is not None and parsed > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return parsed


def validate_forward_coverage_config(raw: Any) -> dict[str, Any]:
    """Validate and normalize forward_coverage configuration overrides (exact Decimal values)."""
    if raw is None:
        return dict(DEFAULT_FORWARD_COVERAGE_CONFIG)
    if not isinstance(raw, Mapping):
        raise ValueError("forward_coverage config must be a dict")
    unknown = sorted(set(raw) - set(DEFAULT_FORWARD_COVERAGE_CONFIG))
    if unknown:
        raise ValueError(f"Unknown forward_coverage config keys: {', '.join(unknown)}")
    merged = dict(DEFAULT_FORWARD_COVERAGE_CONFIG)
    merged.update(raw)
    zero, one = Decimal(0), Decimal(1)

    out: dict[str, Any] = {
        "lookback_quarters": _fc_int("lookback_quarters", merged["lookback_quarters"], minimum=1, maximum=12),
        "creation_run_rate_weeks": _fc_int("creation_run_rate_weeks", merged["creation_run_rate_weeks"], minimum=1, maximum=52),
        "include_slip_in": _fc_bool("include_slip_in", merged["include_slip_in"]),
        "include_pull_in": _fc_bool("include_pull_in", merged["include_pull_in"]),
        "include_create_and_close": _fc_bool("include_create_and_close", merged["include_create_and_close"]),
        "stage_prior_strength": _fc_int("stage_prior_strength", merged["stage_prior_strength"], minimum=0, maximum=100),
        "slip_prior_strength": _fc_int("slip_prior_strength", merged["slip_prior_strength"], minimum=0, maximum=100),
        "min_cohort_deals": _fc_int("min_cohort_deals", merged["min_cohort_deals"], minimum=1, maximum=100),
        "max_truncation_share": _fc_dec("max_truncation_share", merged["max_truncation_share"], minimum=zero, maximum=one),
        "creation_cutoff_ratio": _fc_dec("creation_cutoff_ratio", merged["creation_cutoff_ratio"], minimum=zero, maximum=one, exclusive_min=True),
        "on_track_pct": _fc_dec("on_track_pct", merged["on_track_pct"], minimum=zero, maximum=Decimal("200"), exclusive_min=True),
        "watch_pct": _fc_dec("watch_pct", merged["watch_pct"], minimum=zero, maximum=Decimal("200")),
        "static_multiple": _fc_dec("static_multiple", merged["static_multiple"], minimum=zero, maximum=Decimal("50"), exclusive_min=True),
    }
    if out["watch_pct"] > out["on_track_pct"]:
        raise ValueError("watch_pct cannot exceed on_track_pct")

    strat = merged["stratification"]
    if not isinstance(strat, str) or strat not in VALID_STRATIFICATIONS:
        raise ValueError(f"stratification must be one of {sorted(VALID_STRATIFICATIONS)}")
    out["stratification"] = strat

    mode = merged["target_mode"]
    if not isinstance(mode, str) or mode not in VALID_TARGET_MODES:
        raise ValueError(f"target_mode must be one of {sorted(VALID_TARGET_MODES)}")
    out["target_mode"] = mode

    for rate_key in (
        "dated_conversion_override",
        "slip_in_rate_override",
        "slipped_conversion_override",
        "create_and_close_share_override",
    ):
        val = merged[rate_key]
        out[rate_key] = None if val is None else _fc_dec(rate_key, val, minimum=zero, maximum=one)

    base_override = merged["baseline_weekly_creation_override"]
    out["baseline_weekly_creation_override"] = (
        None if base_override is None else _fc_dec("baseline_weekly_creation_override", base_override, minimum=zero)
    )
    return out

RUN_RATE_METHODS: frozenset[str] = frozenset({"linear", "curve_scaled"})
COMPARE_MODES: frozenset[str] = frozenset({"month", "quarter", "year"})
COVERAGE_WEIGHTING_MODES: frozenset[str] = frozenset({
    "unweighted",
    "hubspot_probability",
    "stage_weights",
})

CANONICAL_SECTIONS: frozenset[str] = frozenset({
    "pacing",
    "scope",
    "thresholds",
    "materiality",
    "coverage",
    "forward_coverage",
    "trends",
    "where_we_win",
    "layout",
})

LEGACY_TOP_LEVEL_KEYS: frozenset[str] = frozenset({
    "goal_pacing",
    "compare",
    "exclude_deal_types",
    "include_deal_types",
    "min_deal_amount",
    "max_deal_amount",
    "exclude_stage_ids",
    "exclude_owner_emails",
    "revenue_field",
    "coverage_green",
    "coverage_amber",
    "status_thresholds",
    "coverage_thresholds",
    "threshold_overrides",
    "flat_base_tabs",
    "pacing_curve",
    "run_rate_method",
    "deal_filter_query",
    "stage_weights_query",
})

ALL_RECOGNIZED_TOP_KEYS: frozenset[str] = CANONICAL_SECTIONS | LEGACY_TOP_LEVEL_KEYS | frozenset({"slots"})

REVENUE_PULSE_DEFAULT_CONFIG: dict[str, Any] = {
    "pacing": {
        "curve": {"type": "linear"},
        "run_rate_method": "linear",
        "goal_pacing": False,
        "show_linear_reference": True,
    },
    "scope": {
        "exclude_deal_types": [],
        "include_deal_types": [],
        "min_deal_amount": None,
        "max_deal_amount": None,
        "exclude_stage_ids": [],
        "exclude_owner_emails": [],
        "revenue_field": None,
        "deal_filter_query": None,
    },
    "thresholds": {
        "status_thresholds": {"on_track": 1.0, "watch": 0.90},
        "coverage_thresholds": {"on_track": 3.0, "watch": 2.0},
    },
    "materiality": {
        "pacing_change_pct": 5.0,
        "movement_min_dollars": 25000.0,
        "movement_open_pct": 0.05,
        "coverage_delta": 0.1,
        "trend_change_pct": 15.0,
        "win_rate_delta_pts": 5.0,
        "mix_shift_pts": 5.0,
        "alignment_gap_pts": 8.0,
    },
    "coverage": {
        "compare": "quarter",
        "weighting": "unweighted",
        "stage_weights": {},
        "stage_weights_query": None,
        "include_stages": [],
    },
    "forward_coverage": {
        "lookback_quarters": 4,
        "creation_run_rate_weeks": 8,
        "include_slip_in": True,
        "include_pull_in": True,
        "include_create_and_close": True,
        "stratification": "stage_and_slip",
        "stage_prior_strength": 5,
        "slip_prior_strength": 5,
        "min_cohort_deals": 5,
        "max_truncation_share": 0.15,
        "creation_cutoff_ratio": 0.25,
        "on_track_pct": 95.0,
        "watch_pct": 85.0,
        "dated_conversion_override": None,
        "slip_in_rate_override": None,
        "slipped_conversion_override": None,
        "create_and_close_share_override": None,
        "baseline_weekly_creation_override": None,
        "target_mode": "dynamic_bridge",
        "static_multiple": 3.0,
    },
    "trends": {
        "closed_quarters": 8,
        "baseline_quarters": 4,
        "noticeable_change": 0.15,
        "minimum_wins_per_quarter": 5,
    },
    "where_we_win": {
        "win_window_quarters": 4,
        "minimum_closed_deals": 5,
        "deal_size_bands": [10000, 25000, 50000, 100000],
        "company_size_bands": [50, 200, 1000],
    },
    "layout": {
        "flat_base_tabs": False,
    },
}

REVENUE_PULSE_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Fork-level business assumptions for Sales Analytics. Mutate via patch_package(op='set_config') "
        "to adjust pacing curves, thresholds, scope filters, coverage weighting, and trend windows "
        "in place on the Sales Analytics tab without creating redundant views."
    ),
    "properties": {
        "pacing": {
            "type": "object",
            "description": "Goal pacing curve, run-rate landing method, and pacing view mode.",
            "properties": {
                "curve": {
                    "type": "object",
                    "description": (
                        "Expected cumulative quarterly plan curve. Types: 'linear' (default), "
                        "'monthly_weights' (weights: [m1, m2, m3] summing to 100, e.g. [20, 20, 60], "
                        "intra_month: 'even_days'|'business_days'), 'week_weights' (2..14 weekly shares), "
                        "'day_points' ([{day, cum_pct}, ...]), 'business_days' (exclude_weekends, holidays), "
                        "or 'historical_empirical' (lookback_quarters: 1..12, granularity: 'monthly'|'daily'), "
                        "or 'sql_query' (query_ref referencing spec.queries returning (day|day_index, cum_pct|cum_fraction) "
                        "or 3 rows of (month_index, weight), optional label)."
                    ),
                    "properties": {
                        "type": {"type": "string", "enum": sorted(CURVE_TYPES), "default": "linear"},
                        "query_ref": {"type": "string", "description": "Package-level spec.queries key when type='sql_query'."},
                        "label": {"type": "string", "maxLength": 36, "description": "Short display label for Story Block and Bookings Pace legend."},
                        "weights": {"type": "array", "items": {"type": "number"}},
                        "intra_month": {"type": "string", "enum": ["even_days", "business_days"], "default": "even_days"},
                        "intra_week": {"type": "string", "enum": ["even_days", "business_days"], "default": "even_days"},
                        "points": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "day": {"type": "integer", "minimum": 1, "maximum": 100},
                                    "cum_pct": {"type": "number", "minimum": 0, "maximum": 100},
                                },
                                "required": ["day", "cum_pct"],
                            },
                        },
                        "exclude_weekends": {"type": "boolean", "default": True},
                        "holidays": {"type": "array", "items": {"type": "string", "format": "date"}},
                        "lookback_quarters": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
                        "granularity": {"type": "string", "enum": ["monthly", "daily"], "default": "monthly"},
                    },
                    "required": ["type"],
                },
                "run_rate_method": {
                    "type": "string",
                    "enum": ["linear", "curve_scaled"],
                    "default": "linear",
                    "description": "'linear' (QTD / elapsed days * total days) or 'curve_scaled' (QTD / expected plan fraction).",
                },
                "goal_pacing": {
                    "type": "boolean",
                    "default": False,
                    "description": "Use legacy snapshot rep-goal pacing bar chart instead of cumulative historical pacing.",
                },
                "show_linear_reference": {
                    "type": "boolean",
                    "default": True,
                    "description": "Show a subtle straight-line reference line on Bookings Pace when using a non-linear curve.",
                },
            },
        },
        "scope": {
            "type": "object",
            "description": "Deal population filters applied uniformly across all 5 Sales Analytics views and Overview.",
            "properties": {
                "exclude_deal_types": {"type": "array", "items": {"type": "string"}, "default": []},
                "include_deal_types": {"type": "array", "items": {"type": "string"}, "default": []},
                "min_deal_amount": {"type": ["number", "null"], "minimum": 0, "default": None},
                "max_deal_amount": {"type": ["number", "null"], "minimum": 0, "default": None},
                "exclude_stage_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "exclude_owner_emails": {"type": "array", "items": {"type": "string"}, "default": []},
                "revenue_field": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": "Fork-level revenue metric override: 'amount', 'amount_in_home_currency', or 'custom_fields.<prop>'.",
                },
                "deal_filter_query": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": (
                        "Optional SQL compute hook referencing a package-level query in spec.queries returning "
                        "'hubspot_id' (or 'deal_hubspot_id') to scope all Sales Analytics views to a governed deal cohort."
                    ),
                },
            },
        },
        "thresholds": {
            "type": "object",
            "description": "Status bands for Pace to goal and Coverage.",
            "properties": {
                "status_thresholds": {
                    "type": "object",
                    "properties": {
                        "on_track": {"type": "number", "minimum": 0.1, "maximum": 5.0, "default": 1.0},
                        "watch": {"type": "number", "minimum": 0.05, "maximum": 5.0, "default": 0.90},
                    },
                },
                "coverage_thresholds": {
                    "type": "object",
                    "properties": {
                        "on_track": {"type": "number", "minimum": 0.1, "maximum": 20.0, "default": 3.0},
                        "watch": {"type": "number", "minimum": 0.05, "maximum": 20.0, "default": 2.0},
                    },
                },
            },
        },
        "materiality": {
            "type": "object",
            "description": "Materiality gates controlling when deltas are highlighted.",
            "properties": {
                "pacing_change_pct": {"type": "number", "minimum": 0, "default": 5.0},
                "movement_min_dollars": {"type": "number", "minimum": 0, "default": 25000.0},
                "movement_open_pct": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.05},
                "coverage_delta": {"type": "number", "minimum": 0, "default": 0.1},
                "trend_change_pct": {"type": "number", "minimum": 0, "default": 15.0},
                "win_rate_delta_pts": {"type": "number", "minimum": 0, "default": 5.0},
                "mix_shift_pts": {"type": "number", "minimum": 0, "default": 5.0},
                "alignment_gap_pts": {"type": "number", "minimum": 0, "default": 8.0},
            },
        },
        "coverage": {
            "type": "object",
            "description": "Coverage comparison cadence, open-pipeline stage weighting, and stage inclusion filters.",
            "properties": {
                "compare": {"type": "string", "enum": ["month", "quarter", "year"], "default": "quarter"},
                "weighting": {
                    "type": "string",
                    "enum": ["unweighted", "hubspot_probability", "stage_weights"],
                    "default": "unweighted",
                },
                "stage_weights": {
                    "type": "object",
                    "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
                    "default": {},
                    "description": "Map of stage_id or stage label to weight in [0, 1] when weighting='stage_weights'.",
                },
                "stage_weights_query": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": (
                        "Optional SQL compute hook referencing spec.queries returning (stage_id|stage_label|stage, weight) "
                        "to dynamically weight open pipeline coverage from governed workspace history."
                    ),
                },
                "include_stages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Optional allowlist of open stage IDs or labels included in open pipeline coverage.",
                },
            },
        },
        "forward_coverage": {
            "type": "object",
            "description": (
                "Dynamic Q+1 forward coverage and bookings bridge assumptions: historical lookback window, "
                "slip-in / pull-in / Create-and-Close switches, Empirical Bayes stage & slip-count stratification, "
                "creation pace run-rate window, verdict bands, and scenario rate overrides."
            ),
            "properties": {
                "lookback_quarters": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
                "creation_run_rate_weeks": {"type": "integer", "minimum": 1, "maximum": 52, "default": 8},
                "include_slip_in": {"type": "boolean", "default": True},
                "include_pull_in": {"type": "boolean", "default": True},
                "include_create_and_close": {"type": "boolean", "default": True},
                "stratification": {"type": "string", "enum": sorted(VALID_STRATIFICATIONS), "default": "stage_and_slip"},
                "stage_prior_strength": {"type": "integer", "minimum": 0, "maximum": 100, "default": 5},
                "slip_prior_strength": {"type": "integer", "minimum": 0, "maximum": 100, "default": 5},
                "min_cohort_deals": {"type": "integer", "minimum": 1, "maximum": 100, "default": 5},
                "max_truncation_share": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.15},
                "creation_cutoff_ratio": {"type": "number", "exclusiveMinimum": 0.0, "maximum": 1.0, "default": 0.25},
                "on_track_pct": {"type": "number", "exclusiveMinimum": 0.0, "maximum": 200.0, "default": 95.0},
                "watch_pct": {"type": "number", "minimum": 0.0, "maximum": 200.0, "default": 85.0},
                "dated_conversion_override": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0, "default": None},
                "slip_in_rate_override": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0, "default": None},
                "slipped_conversion_override": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0, "default": None},
                "create_and_close_share_override": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0, "default": None},
                "baseline_weekly_creation_override": {"type": ["number", "null"], "minimum": 0.0, "default": None},
                "target_mode": {"type": "string", "enum": sorted(VALID_TARGET_MODES), "default": "dynamic_bridge"},
                "static_multiple": {"type": "number", "exclusiveMinimum": 0.0, "maximum": 50.0, "default": 3.0},
            },
        },
        "trends": {
            "type": "object",
            "description": "Sales cycle & deal size trend window parameters.",
            "properties": {
                "closed_quarters": {"type": "integer", "minimum": 2, "maximum": 16, "default": 8},
                "baseline_quarters": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                "noticeable_change": {"type": "number", "minimum": 0.01, "maximum": 1.0, "default": 0.15},
                "minimum_wins_per_quarter": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
            },
        },
        "where_we_win": {
            "type": "object",
            "description": "Where-we-win cohort window, sample floor, and size bands.",
            "properties": {
                "win_window_quarters": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
                "minimum_closed_deals": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
                "deal_size_bands": {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0}},
                "company_size_bands": {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0}},
            },
        },
        "layout": {
            "type": "object",
            "description": "Presentation structure options for base tabs.",
            "properties": {
                "flat_base_tabs": {"type": "boolean", "default": False},
            },
        },
    },
}


def _finite_number(val: Any, field: str, *, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"{field} must be a finite number")
    num = float(val)
    if lo is not None and num < lo:
        raise ValueError(f"{field} must be >= {lo}")
    if hi is not None and num > hi:
        raise ValueError(f"{field} must be <= {hi}")
    return num


def _int_range(val: Any, field: str, *, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{field} must be an integer")
    if not lo <= val <= hi:
        raise ValueError(f"{field} must be between {lo} and {hi}")
    return val


def _clean_str_list(raw: Any, field: str, *, lowercase: bool = False) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{field} must be a list of strings")
    if len(raw) > 100:
        raise ValueError(f"{field} supports at most 100 items")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"{field} items must be strings")
        cleaned = item.strip()
        if not cleaned:
            continue
        norm = cleaned.lower() if lowercase else cleaned
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _validate_bands(raw: Any, field: str) -> list[int | float]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{field} must be a non-empty ascending list of positive numbers")
    if len(raw) > 12:
        raise ValueError(f"{field} supports at most 12 band edges")
    prev = 0.0
    out: list[int | float] = []
    for idx, item in enumerate(raw):
        num = _finite_number(item, f"{field}[{idx}]")
        if num <= prev:
            raise ValueError(f"{field} must be strictly increasing positive numbers")
        prev = num
        out.append(int(num) if num.is_integer() else num)
    return out


def _validate_threshold_pair(
    raw: Any,
    *,
    field: str,
    default_pair: Mapping[str, float],
    max_val: float,
) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{field} must be an object with 'on_track' and/or 'watch'")
    extra = sorted(set(raw.keys()) - {"on_track", "watch"})
    if extra:
        raise ValueError(f"Unknown key(s) in {field}: {', '.join(extra)}; allowed: on_track, watch")
    on_track = (
        _finite_number(raw["on_track"], f"{field}.on_track", lo=0.05, hi=max_val)
        if raw.get("on_track") is not None
        else float(default_pair["on_track"])
    )
    watch = (
        _finite_number(raw["watch"], f"{field}.watch", lo=0.01, hi=max_val)
        if raw.get("watch") is not None
        else min(float(default_pair["watch"]), on_track)
    )
    if watch > on_track:
        raise ValueError(f"{field}.watch ({watch:g}) cannot exceed {field}.on_track ({on_track:g})")
    return {"on_track": on_track, "watch": watch}


def resolve_revenue_pulse_config(
    raw: Mapping[str, Any] | None,
    *,
    strict_unknown_section_keys: bool = True,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Validate and resolve a fork's `spec.config` onto canonical Revenue Pulse defaults.

    Returns `(resolved_config, warnings)`. Recognized keys/sections are strictly validated
    (raising `ValueError` on invalid types, out-of-range numbers, or bad curve weights).
    Unrecognized top-level keys (often used by custom SQL views or legacy forks) are
    preserved as non-blocking warnings with closest-match suggestions.
    """
    resolved = deepcopy(REVENUE_PULSE_DEFAULT_CONFIG)
    warnings: list[dict[str, str]] = []
    if not raw:
        return resolved, warnings
    if not isinstance(raw, Mapping):
        raise ValueError("config must be a JSON object")

    # 1. Surface warnings for unrecognized top-level keys (with closest canonical hint).
    canonical_targets = sorted(
        list(CANONICAL_SECTIONS)
        + [
            "pacing.curve",
            "pacing.run_rate_method",
            "scope.exclude_deal_types",
            "scope.min_deal_amount",
            "thresholds.status_thresholds",
            "thresholds.coverage_thresholds",
            "coverage.weighting",
            "coverage.compare",
        ]
    )
    for k in sorted(raw.keys()):
        if k not in ALL_RECOGNIZED_TOP_KEYS:
            matches = difflib.get_close_matches(str(k), canonical_targets, n=2, cutoff=0.55)
            hint = (
                f"Did you mean '{matches[0]}'? See describe_package('sales_analytics').config_schema."
                if matches
                else "See describe_package('sales_analytics').config_schema for supported Sales Analytics settings."
            )
            warnings.append({
                "code": "unknown_config_key",
                "target": f"config.{k}",
                "message": f"Config key '{k}' is not a built-in Sales Analytics assumption and will not alter native Sales Analytics calculations.",
                "hint": hint,
            })

    # 2. Legacy flat top-level keys (applied first so explicit nested sections take precedence).
    if "goal_pacing" in raw and raw["goal_pacing"] is not None:
        if not isinstance(raw["goal_pacing"], bool):
            raise ValueError("config.goal_pacing must be a boolean")
        resolved["pacing"]["goal_pacing"] = raw["goal_pacing"]
    if "pacing_curve" in raw and raw["pacing_curve"] is not None:
        resolved["pacing"]["curve"] = validate_pacing_curve_spec(raw["pacing_curve"])
    if "run_rate_method" in raw and raw["run_rate_method"] is not None:
        rrm = raw["run_rate_method"]
        if not isinstance(rrm, str) or rrm not in RUN_RATE_METHODS:
            raise ValueError(f"config.run_rate_method must be one of: {', '.join(sorted(RUN_RATE_METHODS))}")
        resolved["pacing"]["run_rate_method"] = rrm

    if "compare" in raw and raw["compare"] is not None:
        cmp_val = raw["compare"]
        if cmp_val in COMPARE_MODES:
            resolved["coverage"]["compare"] = cmp_val
        elif cmp_val == "yoy":
            resolved["coverage"]["compare"] = "year"
        else:
            raise ValueError(f"config.compare must be one of: {', '.join(sorted(COMPARE_MODES))}")

    if "exclude_deal_types" in raw and raw["exclude_deal_types"] is not None:
        resolved["scope"]["exclude_deal_types"] = _clean_str_list(
            raw["exclude_deal_types"], "config.exclude_deal_types", lowercase=True
        )
    if "include_deal_types" in raw and raw["include_deal_types"] is not None:
        resolved["scope"]["include_deal_types"] = _clean_str_list(
            raw["include_deal_types"], "config.include_deal_types", lowercase=True
        )
    if "min_deal_amount" in raw and raw["min_deal_amount"] is not None:
        resolved["scope"]["min_deal_amount"] = _finite_number(raw["min_deal_amount"], "config.min_deal_amount", lo=0.0)
    if "max_deal_amount" in raw and raw["max_deal_amount"] is not None:
        resolved["scope"]["max_deal_amount"] = _finite_number(raw["max_deal_amount"], "config.max_deal_amount", lo=0.0)
    if "exclude_stage_ids" in raw and raw["exclude_stage_ids"] is not None:
        resolved["scope"]["exclude_stage_ids"] = _clean_str_list(raw["exclude_stage_ids"], "config.exclude_stage_ids")
    if "exclude_owner_emails" in raw and raw["exclude_owner_emails"] is not None:
        resolved["scope"]["exclude_owner_emails"] = _clean_str_list(
            raw["exclude_owner_emails"], "config.exclude_owner_emails", lowercase=True
        )
    if "revenue_field" in raw and raw["revenue_field"] is not None:
        resolved["scope"]["revenue_field"] = validate_revenue_field(raw["revenue_field"])
    if "deal_filter_query" in raw and raw["deal_filter_query"] is not None:
        resolved["scope"]["deal_filter_query"] = validate_hook_query_ref(
            raw["deal_filter_query"], "config.deal_filter_query"
        )
    if "stage_weights_query" in raw and raw["stage_weights_query"] is not None:
        resolved["coverage"]["stage_weights_query"] = validate_hook_query_ref(
            raw["stage_weights_query"], "config.stage_weights_query"
        )
        if "coverage" not in raw or not isinstance(raw.get("coverage"), Mapping) or "weighting" not in raw["coverage"]:
            resolved["coverage"]["weighting"] = "stage_weights"

    if "coverage_green" in raw or "coverage_amber" in raw:
        cov_pair: dict[str, Any] = {}
        if raw.get("coverage_green") is not None:
            cov_pair["on_track"] = raw["coverage_green"]
        if raw.get("coverage_amber") is not None:
            cov_pair["watch"] = raw["coverage_amber"]
        if cov_pair:
            resolved["thresholds"]["coverage_thresholds"] = _validate_threshold_pair(
                cov_pair,
                field="config.coverage_thresholds",
                default_pair=resolved["thresholds"]["coverage_thresholds"],
                max_val=20.0,
            )

    if "threshold_overrides" in raw and raw["threshold_overrides"] is not None:
        to = raw["threshold_overrides"]
        if not isinstance(to, Mapping):
            raise ValueError("config.threshold_overrides must be an object")
        cov_pair = {}
        if to.get("coverage_green") is not None:
            cov_pair["on_track"] = to["coverage_green"]
        if to.get("coverage_amber") is not None:
            cov_pair["watch"] = to["coverage_amber"]
        if isinstance(to.get("coverage_thresholds"), Mapping):
            cov_pair.update(to["coverage_thresholds"])
        if cov_pair:
            resolved["thresholds"]["coverage_thresholds"] = _validate_threshold_pair(
                cov_pair,
                field="config.threshold_overrides.coverage_thresholds",
                default_pair=resolved["thresholds"]["coverage_thresholds"],
                max_val=20.0,
            )
        st_pair: dict[str, Any] = {}
        if to.get("pace_green") is not None:
            st_pair["on_track"] = to["pace_green"]
        if to.get("pace_amber") is not None:
            st_pair["watch"] = to["pace_amber"]
        if isinstance(to.get("status_thresholds"), Mapping):
            st_pair.update(to["status_thresholds"])
        if st_pair:
            resolved["thresholds"]["status_thresholds"] = _validate_threshold_pair(
                st_pair,
                field="config.threshold_overrides.status_thresholds",
                default_pair=resolved["thresholds"]["status_thresholds"],
                max_val=5.0,
            )

    if "status_thresholds" in raw and raw["status_thresholds"] is not None:
        resolved["thresholds"]["status_thresholds"] = _validate_threshold_pair(
            raw["status_thresholds"],
            field="config.status_thresholds",
            default_pair=resolved["thresholds"]["status_thresholds"],
            max_val=5.0,
        )
    if "coverage_thresholds" in raw and raw["coverage_thresholds"] is not None:
        resolved["thresholds"]["coverage_thresholds"] = _validate_threshold_pair(
            raw["coverage_thresholds"],
            field="config.coverage_thresholds",
            default_pair=resolved["thresholds"]["coverage_thresholds"],
            max_val=20.0,
        )
    if "flat_base_tabs" in raw and raw["flat_base_tabs"] is not None:
        if not isinstance(raw["flat_base_tabs"], bool):
            raise ValueError("config.flat_base_tabs must be a boolean")
        resolved["layout"]["flat_base_tabs"] = raw["flat_base_tabs"]

    # 3. Canonical nested sections.
    if "pacing" in raw and raw["pacing"] is not None:
        sec = raw["pacing"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.pacing must be an object")
        allowed = {"curve", "run_rate_method", "goal_pacing", "show_linear_reference"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.pacing: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "curve" in sec:
            resolved["pacing"]["curve"] = validate_pacing_curve_spec(sec["curve"])
        if "run_rate_method" in sec and sec["run_rate_method"] is not None:
            rrm = sec["run_rate_method"]
            if not isinstance(rrm, str) or rrm not in RUN_RATE_METHODS:
                raise ValueError(f"config.pacing.run_rate_method must be one of: {', '.join(sorted(RUN_RATE_METHODS))}")
            resolved["pacing"]["run_rate_method"] = rrm
        if "goal_pacing" in sec and sec["goal_pacing"] is not None:
            if not isinstance(sec["goal_pacing"], bool):
                raise ValueError("config.pacing.goal_pacing must be a boolean")
            resolved["pacing"]["goal_pacing"] = sec["goal_pacing"]
        if "show_linear_reference" in sec and sec["show_linear_reference"] is not None:
            if not isinstance(sec["show_linear_reference"], bool):
                raise ValueError("config.pacing.show_linear_reference must be a boolean")
            resolved["pacing"]["show_linear_reference"] = sec["show_linear_reference"]

    if "scope" in raw and raw["scope"] is not None:
        sec = raw["scope"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.scope must be an object")
        allowed = {
            "exclude_deal_types",
            "include_deal_types",
            "min_deal_amount",
            "max_deal_amount",
            "exclude_stage_ids",
            "exclude_owner_emails",
            "revenue_field",
            "deal_filter_query",
        }
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.scope: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "exclude_deal_types" in sec:
            resolved["scope"]["exclude_deal_types"] = _clean_str_list(
                sec["exclude_deal_types"], "config.scope.exclude_deal_types", lowercase=True
            )
        if "include_deal_types" in sec:
            resolved["scope"]["include_deal_types"] = _clean_str_list(
                sec["include_deal_types"], "config.scope.include_deal_types", lowercase=True
            )
        if "min_deal_amount" in sec:
            resolved["scope"]["min_deal_amount"] = (
                None if sec["min_deal_amount"] is None
                else _finite_number(sec["min_deal_amount"], "config.scope.min_deal_amount", lo=0.0)
            )
        if "max_deal_amount" in sec:
            resolved["scope"]["max_deal_amount"] = (
                None if sec["max_deal_amount"] is None
                else _finite_number(sec["max_deal_amount"], "config.scope.max_deal_amount", lo=0.0)
            )
        if "exclude_stage_ids" in sec:
            resolved["scope"]["exclude_stage_ids"] = _clean_str_list(
                sec["exclude_stage_ids"], "config.scope.exclude_stage_ids"
            )
        if "exclude_owner_emails" in sec:
            resolved["scope"]["exclude_owner_emails"] = _clean_str_list(
                sec["exclude_owner_emails"], "config.scope.exclude_owner_emails", lowercase=True
            )
        if "revenue_field" in sec:
            resolved["scope"]["revenue_field"] = (
                None if sec["revenue_field"] is None else validate_revenue_field(sec["revenue_field"])
            )
        if "deal_filter_query" in sec:
            resolved["scope"]["deal_filter_query"] = (
                None
                if sec["deal_filter_query"] is None
                else validate_hook_query_ref(sec["deal_filter_query"], "config.scope.deal_filter_query")
            )

    min_a = resolved["scope"]["min_deal_amount"]
    max_a = resolved["scope"]["max_deal_amount"]
    if min_a is not None and max_a is not None and max_a < min_a:
        raise ValueError(f"config.scope.max_deal_amount ({max_a:g}) cannot be less than min_deal_amount ({min_a:g})")

    if "thresholds" in raw and raw["thresholds"] is not None:
        sec = raw["thresholds"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.thresholds must be an object")
        allowed = {"status_thresholds", "coverage_thresholds"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.thresholds: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "status_thresholds" in sec and sec["status_thresholds"] is not None:
            resolved["thresholds"]["status_thresholds"] = _validate_threshold_pair(
                sec["status_thresholds"],
                field="config.thresholds.status_thresholds",
                default_pair=resolved["thresholds"]["status_thresholds"],
                max_val=5.0,
            )
        if "coverage_thresholds" in sec and sec["coverage_thresholds"] is not None:
            resolved["thresholds"]["coverage_thresholds"] = _validate_threshold_pair(
                sec["coverage_thresholds"],
                field="config.thresholds.coverage_thresholds",
                default_pair=resolved["thresholds"]["coverage_thresholds"],
                max_val=20.0,
            )

    if "materiality" in raw and raw["materiality"] is not None:
        sec = raw["materiality"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.materiality must be an object")
        allowed = set(REVENUE_PULSE_DEFAULT_CONFIG["materiality"].keys())
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.materiality: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        for k, v in sec.items():
            if k not in allowed or v is None:
                continue
            hi = 1.0 if k == "movement_open_pct" else None
            resolved["materiality"][k] = _finite_number(v, f"config.materiality.{k}", lo=0.0, hi=hi)

    if "coverage" in raw and raw["coverage"] is not None:
        sec = raw["coverage"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.coverage must be an object")
        allowed = {"compare", "weighting", "stage_weights", "stage_weights_query", "include_stages"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.coverage: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "compare" in sec and sec["compare"] is not None:
            cmp_val = sec["compare"]
            if cmp_val not in COMPARE_MODES:
                raise ValueError(f"config.coverage.compare must be one of: {', '.join(sorted(COMPARE_MODES))}")
            resolved["coverage"]["compare"] = cmp_val
        if "weighting" in sec and sec["weighting"] is not None:
            wmode = sec["weighting"]
            if not isinstance(wmode, str) or wmode not in COVERAGE_WEIGHTING_MODES:
                raise ValueError(
                    f"config.coverage.weighting must be one of: {', '.join(sorted(COVERAGE_WEIGHTING_MODES))}"
                )
            resolved["coverage"]["weighting"] = wmode
        if "stage_weights" in sec and sec["stage_weights"] is not None:
            sw = sec["stage_weights"]
            if not isinstance(sw, Mapping):
                raise ValueError("config.coverage.stage_weights must be an object mapping stage IDs/labels to weights in [0, 1]")
            clean_sw: dict[str, float] = {}
            for sk, sv in sw.items():
                if not isinstance(sk, str) or not sk.strip():
                    raise ValueError("config.coverage.stage_weights keys must be non-empty strings")
                clean_sw[sk.strip()] = _finite_number(sv, f"config.coverage.stage_weights[{sk!r}]", lo=0.0, hi=1.0)
            resolved["coverage"]["stage_weights"] = clean_sw
        if "stage_weights_query" in sec:
            resolved["coverage"]["stage_weights_query"] = (
                None
                if sec["stage_weights_query"] is None
                else validate_hook_query_ref(sec["stage_weights_query"], "config.coverage.stage_weights_query")
            )
            if (
                resolved["coverage"]["stage_weights_query"] is not None
                and sec.get("weighting") is None
                and resolved["coverage"]["weighting"] == "unweighted"
            ):
                resolved["coverage"]["weighting"] = "stage_weights"
        if "include_stages" in sec:
            resolved["coverage"]["include_stages"] = _clean_str_list(
                sec["include_stages"], "config.coverage.include_stages"
            )

    if "forward_coverage" in raw and raw["forward_coverage"] is not None:
        sec = raw["forward_coverage"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.forward_coverage must be an object")
        allowed = set(DEFAULT_FORWARD_COVERAGE_CONFIG.keys())
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(
                f"Unknown key(s) in config.forward_coverage: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}"
            )
        filtered = {k: v for k, v in sec.items() if k in allowed}
        validated_fc = validate_forward_coverage_config(filtered)
        resolved["forward_coverage"] = {
            k: (float(v) if isinstance(v, Decimal) else v)
            for k, v in validated_fc.items()
        }

    if "trends" in raw and raw["trends"] is not None:
        sec = raw["trends"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.trends must be an object")
        allowed = {"closed_quarters", "baseline_quarters", "noticeable_change", "minimum_wins_per_quarter"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.trends: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "closed_quarters" in sec and sec["closed_quarters"] is not None:
            resolved["trends"]["closed_quarters"] = _int_range(sec["closed_quarters"], "config.trends.closed_quarters", lo=2, hi=16)
        if "baseline_quarters" in sec and sec["baseline_quarters"] is not None:
            resolved["trends"]["baseline_quarters"] = _int_range(sec["baseline_quarters"], "config.trends.baseline_quarters", lo=1, hi=8)
        if "noticeable_change" in sec and sec["noticeable_change"] is not None:
            resolved["trends"]["noticeable_change"] = _finite_number(
                sec["noticeable_change"], "config.trends.noticeable_change", lo=0.01, hi=1.0
            )
        if "minimum_wins_per_quarter" in sec and sec["minimum_wins_per_quarter"] is not None:
            resolved["trends"]["minimum_wins_per_quarter"] = _int_range(
                sec["minimum_wins_per_quarter"], "config.trends.minimum_wins_per_quarter", lo=1, hi=50
            )
        if resolved["trends"]["baseline_quarters"] >= resolved["trends"]["closed_quarters"]:
            raise ValueError("config.trends.baseline_quarters must be strictly less than closed_quarters")

    if "where_we_win" in raw and raw["where_we_win"] is not None:
        sec = raw["where_we_win"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.where_we_win must be an object")
        allowed = {"win_window_quarters", "minimum_closed_deals", "deal_size_bands", "company_size_bands"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.where_we_win: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "win_window_quarters" in sec and sec["win_window_quarters"] is not None:
            resolved["where_we_win"]["win_window_quarters"] = _int_range(
                sec["win_window_quarters"],
                "config.where_we_win.win_window_quarters",
                lo=1,
                hi=12,
            )
        if "minimum_closed_deals" in sec and sec["minimum_closed_deals"] is not None:
            resolved["where_we_win"]["minimum_closed_deals"] = _int_range(
                sec["minimum_closed_deals"], "config.where_we_win.minimum_closed_deals", lo=1, hi=50
            )
        if "deal_size_bands" in sec and sec["deal_size_bands"] is not None:
            resolved["where_we_win"]["deal_size_bands"] = _validate_bands(
                sec["deal_size_bands"], "config.where_we_win.deal_size_bands"
            )
        if "company_size_bands" in sec and sec["company_size_bands"] is not None:
            resolved["where_we_win"]["company_size_bands"] = _validate_bands(
                sec["company_size_bands"], "config.where_we_win.company_size_bands"
            )

    if "layout" in raw and raw["layout"] is not None:
        sec = raw["layout"]
        if not isinstance(sec, Mapping):
            raise ValueError("config.layout must be an object")
        allowed = {"flat_base_tabs"}
        extra = sorted(set(sec.keys()) - allowed)
        if extra and strict_unknown_section_keys:
            raise ValueError(f"Unknown key(s) in config.layout: {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")
        if "flat_base_tabs" in sec and sec["flat_base_tabs"] is not None:
            if not isinstance(sec["flat_base_tabs"], bool):
                raise ValueError("config.layout.flat_base_tabs must be a boolean")
            resolved["layout"]["flat_base_tabs"] = sec["flat_base_tabs"]

    return resolved, warnings


def _format_curve_summary(curve: Mapping[str, Any]) -> str:
    ctype = curve.get("type", "linear")
    if ctype == "linear":
        return "Linear (even calendar days)"
    if ctype == "monthly_weights":
        weights = curve.get("weights") or []
        tag = "/".join(str(int(w)) if float(w).is_integer() else f"{float(w):.1f}" for w in weights)
        suffix = " (business days)" if curve.get("intra_month") == "business_days" else ""
        return f"Monthly {tag}%{suffix}"
    if ctype == "week_weights":
        return f"{len(curve.get('weights') or [])}-week custom weights"
    if ctype == "day_points":
        return f"Custom {len(curve.get('points') or [])}-point curve"
    if ctype == "business_days":
        hol = len(curve.get("holidays") or [])
        return "Business days" + (f" (-{hol} holidays)" if hol else "")
    if ctype == "historical_empirical":
        return f"Trailing {curve.get('lookback_quarters', 4)}Q empirical ({curve.get('granularity', 'monthly')})"
    if ctype == "sql_query":
        lbl = curve.get("label")
        qref = curve.get("query_ref") or "sql"
        return f"{lbl} (SQL: {qref})" if lbl else f"Custom SQL curve ({qref})"
    return str(ctype)


def diff_config_from_defaults(resolved: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return human-readable list of active overrides differing from stock revenue_pulse@v1 defaults."""
    defs = REVENUE_PULSE_DEFAULT_CONFIG
    overrides: list[dict[str, Any]] = []

    p = resolved.get("pacing") or {}
    if p.get("curve") != defs["pacing"]["curve"]:
        overrides.append({
            "key": "pacing.curve",
            "label": "Pacing curve",
            "value": _format_curve_summary(p["curve"]),
            "default": "Linear",
        })
    if p.get("run_rate_method") != defs["pacing"]["run_rate_method"]:
        overrides.append({
            "key": "pacing.run_rate_method",
            "label": "Run-rate landing",
            "value": "Plan-weighted (curve scaled)" if p["run_rate_method"] == "curve_scaled" else "Straight-line",
            "default": "Straight-line",
        })
    if p.get("goal_pacing") != defs["pacing"]["goal_pacing"]:
        overrides.append({
            "key": "pacing.goal_pacing",
            "label": "Pacing view",
            "value": "Rep goal pacing (snapshot)",
            "default": "Historical cumulative pacing",
        })

    sc = resolved.get("scope") or {}
    if sc.get("exclude_deal_types"):
        overrides.append({
            "key": "scope.exclude_deal_types",
            "label": "Excluded deal types",
            "value": ", ".join(sc["exclude_deal_types"]),
            "default": "None",
        })
    if sc.get("include_deal_types"):
        overrides.append({
            "key": "scope.include_deal_types",
            "label": "Included deal types",
            "value": ", ".join(sc["include_deal_types"]),
            "default": "All",
        })
    if sc.get("min_deal_amount") is not None:
        overrides.append({
            "key": "scope.min_deal_amount",
            "label": "Min deal amount",
            "value": f"${sc['min_deal_amount']:,.0f}",
            "default": "None",
        })
    if sc.get("max_deal_amount") is not None:
        overrides.append({
            "key": "scope.max_deal_amount",
            "label": "Max deal amount",
            "value": f"${sc['max_deal_amount']:,.0f}",
            "default": "None",
        })
    if sc.get("exclude_stage_ids"):
        overrides.append({
            "key": "scope.exclude_stage_ids",
            "label": "Excluded stages",
            "value": ", ".join(sc["exclude_stage_ids"]),
            "default": "None",
        })
    if sc.get("exclude_owner_emails"):
        overrides.append({
            "key": "scope.exclude_owner_emails",
            "label": "Excluded owners",
            "value": f"{len(sc['exclude_owner_emails'])} owner(s)",
            "default": "None",
        })
    if sc.get("revenue_field"):
        overrides.append({
            "key": "scope.revenue_field",
            "label": "Revenue field",
            "value": str(sc["revenue_field"]),
            "default": "Workspace default",
        })
    if sc.get("deal_filter_query"):
        overrides.append({
            "key": "scope.deal_filter_query",
            "label": "Custom deal cohort",
            "value": f"SQL cohort ({sc['deal_filter_query']})",
            "default": "All pipeline deals",
        })

    th = resolved.get("thresholds") or {}
    st = th.get("status_thresholds") or {}
    if st != defs["thresholds"]["status_thresholds"]:
        overrides.append({
            "key": "thresholds.status_thresholds",
            "label": "Pace bands",
            "value": f"On track ≥ {st['on_track']*100:.0f}% · Watch ≥ {st['watch']*100:.0f}%",
            "default": "100% / 90%",
        })
    ct = th.get("coverage_thresholds") or {}
    if ct != defs["thresholds"]["coverage_thresholds"]:
        overrides.append({
            "key": "thresholds.coverage_thresholds",
            "label": "Coverage bands",
            "value": f"On track ≥ {ct['on_track']:.1f}x · Watch ≥ {ct['watch']:.1f}x",
            "default": "3.0x / 2.0x",
        })

    mat = resolved.get("materiality") or {}
    if mat != defs["materiality"]:
        changed_mat = [k for k, v in mat.items() if defs["materiality"].get(k) != v]
        overrides.append({
            "key": "materiality",
            "label": "Materiality gates",
            "value": f"{len(changed_mat)} custom gate(s)",
            "default": "Standard",
        })

    cov = resolved.get("coverage") or {}
    if cov.get("compare") != defs["coverage"]["compare"]:
        overrides.append({
            "key": "coverage.compare",
            "label": "Coverage baseline",
            "value": f"Same time last {cov['compare']}",
            "default": "quarter",
        })
    if cov.get("weighting") != defs["coverage"]["weighting"] or cov.get("stage_weights_query"):
        if cov.get("stage_weights_query"):
            wlabel = f"SQL stage weights ({cov['stage_weights_query']})"
        elif cov["weighting"] == "hubspot_probability":
            wlabel = "HubSpot stage probability"
        else:
            wlabel = f"Custom stage weights ({len(cov.get('stage_weights') or {})} stages)"
        overrides.append({
            "key": "coverage.stage_weights_query" if cov.get("stage_weights_query") else "coverage.weighting",
            "label": "Pipeline weighting",
            "value": wlabel,
            "default": "Unweighted",
        })
    if cov.get("include_stages"):
        overrides.append({
            "key": "coverage.include_stages",
            "label": "Coverage stages",
            "value": ", ".join(cov["include_stages"]),
            "default": "All open stages",
        })

    fc = resolved.get("forward_coverage") or {}
    if fc and fc != defs["forward_coverage"]:
        changed_fc = [k for k, v in fc.items() if defs["forward_coverage"].get(k) != v]
        fc_bits: list[str] = []
        if fc.get("target_mode") != defs["forward_coverage"]["target_mode"]:
            fc_bits.append(f"mode={fc['target_mode']}")
        if fc.get("stratification") != defs["forward_coverage"]["stratification"]:
            fc_bits.append(f"stratification={fc['stratification']}")
        if fc.get("lookback_quarters") != defs["forward_coverage"]["lookback_quarters"]:
            fc_bits.append(f"{fc['lookback_quarters']}Q lookback")
        if not fc_bits:
            fc_bits.append(f"{len(changed_fc)} custom rule(s)")
        overrides.append({
            "key": "forward_coverage",
            "label": "Q+1 forward coverage",
            "value": " · ".join(fc_bits),
            "default": "Dynamic bridge (4Q · stage & slip)",
        })

    tr = resolved.get("trends") or {}
    if tr != defs["trends"]:
        overrides.append({
            "key": "trends",
            "label": "Sales trends window",
            "value": f"{tr['closed_quarters']}Q window · {tr['baseline_quarters']}Q baseline · ≥{tr['minimum_wins_per_quarter']} wins",
            "default": "8Q / 4Q / ≥5 wins",
        })

    www = resolved.get("where_we_win") or {}
    if www != defs["where_we_win"]:
        overrides.append({
            "key": "where_we_win",
            "label": "Where we win rules",
            "value": f"{www['win_window_quarters']}Q window · ≥{www['minimum_closed_deals']} closed",
            "default": "4Q / ≥5 closed",
        })

    return overrides


def merge_definition_settings(
    base_definition: Mapping[str, Any],
    resolved_cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge fork config overrides onto a copy of revenue_pulse's definition.yaml settings."""
    merged = deepcopy(dict(base_definition))
    th = resolved_cfg.get("thresholds") or {}
    if th.get("status_thresholds"):
        merged["status_thresholds"] = dict(th["status_thresholds"])
    if th.get("coverage_thresholds"):
        merged["coverage_thresholds"] = dict(th["coverage_thresholds"])
    mat = resolved_cfg.get("materiality") or {}
    if mat:
        base_mat = dict(merged.get("materiality") or {})
        base_mat.update(mat)
        merged["materiality"] = base_mat
    tr = resolved_cfg.get("trends") or {}
    for k in ("closed_quarters", "baseline_quarters", "noticeable_change", "minimum_wins_per_quarter"):
        if k in tr:
            merged[k] = tr[k]
    www = resolved_cfg.get("where_we_win") or {}
    for k in ("win_window_quarters", "minimum_closed_deals", "deal_size_bands", "company_size_bands"):
        if k in www:
            merged[k] = deepcopy(www[k])
    cov = resolved_cfg.get("coverage") or {}
    if cov.get("compare"):
        merged["compare"] = cov["compare"]
    fc = resolved_cfg.get("forward_coverage") or {}
    if fc:
        merged["forward_coverage"] = deepcopy(dict(fc))
    return merged


def deep_merge_config(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-merge nested config dicts while replacing discriminated-union objects whose `type` changes."""
    out = deepcopy(dict(base))
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
            continue
        existing = out.get(k)
        if isinstance(existing, Mapping) and isinstance(v, Mapping):
            # Discriminated unions (e.g. pacing.curve switching type from monthly_weights -> linear)
            # replace wholesale so old variant-specific keys do not linger.
            if "type" in existing and "type" in v and existing["type"] != v["type"]:
                cleaned = deep_merge_config({}, v)
                if cleaned or len(v) == 0:
                    out[k] = cleaned
                else:
                    out.pop(k, None)
            else:
                merged = deep_merge_config(existing, v)
                if merged or len(v) == 0:
                    out[k] = merged
                else:
                    out.pop(k, None)
        elif isinstance(v, Mapping):
            cleaned = deep_merge_config({}, v)
            if cleaned or len(v) == 0:
                out[k] = cleaned
            else:
                out.pop(k, None)
        else:
            out[k] = deepcopy(v)
    return out
