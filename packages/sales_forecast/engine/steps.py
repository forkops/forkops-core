"""MECE 6+1 Step Pipeline Decomposition, Trace Attribution & Backtest Audits for sales_forecast@v1.

Pipeline architecture (ForkOps 17 v4 · Milestone 2):
  Shared Deal Inputs:
    1. `scope`             — default: active open + closed-won deals in target period after exclusions.
                             YAML actions: `include`, `exclude`. SQL slot: `(hubspot_id)`.
    2. `amount`            — default: `effective_amount`.
                             YAML actions: `multiply`, `set`, `cap`, `floor`. SQL slot: `(hubspot_id, forecast_amount)`.
  Human Forecast Track:
    3. `forecast_category` — default: `hubspot_category_map` into commit/most_likely/best_case/pipeline/omitted.
                             YAML actions: `set_category`, `downgrade_to`. SQL slot: `(hubspot_id, forecast_category, reason?)`.
    4. `rollup`            — default: N-layer human hierarchy roll-up.
                             YAML actions: `haircut_pct`, `bias_adjust`. SQL slot: `(node_id, adjusted_call, note?)`.
  Statistical Model Track:
    5. `win_probability`   — default: EB stage in-quarter close prob + slip/stagnation/past-due clamped [0.02, 0.95].
                             YAML actions: `multiply`, `add`, `set`, `clamp`. SQL slot: `(hubspot_id, win_probability, reason?)`.
    6. `create_and_close`  — default: creation-to-close yield kernel.
                             YAML actions: `multiply`, `set`, `disable`. SQL slot: `(period_key, expected_amount, p10?, p50?, p90?)`.
    * Hard MECE Rule: Discrete P10/P50/P90 landing distribution is ALWAYS strictly derived from Steps 1, 2, 5, 6.
  Call Inspection Layer:
    7. `risk_flags`        — default: push-count, stagnation, overdue, concentration signals (alerts only, never alters dollars).
                             YAML action: `flag` (`severity`, `category`, `message`).
                             SQL slot: `(hubspot_id, category, severity, title, detail)`.

Precedence:
  When BOTH a SQL slot and YAML rules are bound on a step, the SQL slot replaces that step's
  baseline and YAML rules apply sequentially in declared order on top.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.db.sql_query import SQLValidationError, validate_sql
from forkops_core.packages import engine_helpers as _engine_helpers
from forkops_core.packages.engine_helpers import (
    filter_deal_for_engine,
    stage_class,
    to_date,
)
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD

try:
    from forkops_core.packages.engine_helpers import currency_symbol as _core_currency_symbol
except ImportError:  # pragma: no cover — fallback before M1 lands engine_helpers.currency_symbol
    _core_currency_symbol = None

try:
    from forkops_core.packages import rules as _core_rules
except ImportError:  # pragma: no cover — fallback before M1 lands rules.py
    _core_rules = None

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TWO_DP = Decimal("0.01")
FOUR_DP = Decimal("0.0001")
WIN_PROB_MIN = Decimal("0.02")
WIN_PROB_MAX = Decimal("0.95")

_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
    "AUD": "A$",
    "NZD": "NZ$",
    "JPY": "¥",
    "CHF": "CHF ",
}

SALES_FORECAST_STEPS: tuple[str, ...] = (
    "scope",
    "amount",
    "forecast_category",
    "rollup",
    "win_probability",
    "create_and_close",
    "risk_flags",
)

STATISTICAL_STEPS: frozenset[str] = frozenset({
    "scope",
    "amount",
    "win_probability",
    "create_and_close",
})

DEAL_TRACE_STEPS: tuple[str, ...] = (
    "amount",
    "forecast_category",
    "win_probability",
)

STEP_ALLOWED_ACTIONS: dict[str, tuple[str, ...]] = {
    "scope": ("include", "exclude"),
    "amount": ("multiply", "set", "cap", "floor"),
    "forecast_category": ("set_category", "downgrade_to"),
    "rollup": ("haircut_pct", "bias_adjust"),
    "win_probability": ("multiply", "add", "set", "clamp"),
    "create_and_close": ("multiply", "set", "disable"),
    "risk_flags": ("flag",),
}

SALES_FORECAST_SLOT_SCHEMAS: dict[str, dict[str, Any]] = {
    "scope": {
        "required_columns": ("hubspot_id",),
        "optional_columns": (),
        "fallback_behavior": "fail_closed",
        "supports_point_in_time": True,
    },
    "amount": {
        "required_columns": ("hubspot_id", "forecast_amount"),
        "optional_columns": ("reason",),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": True,
    },
    "forecast_category": {
        "required_columns": ("hubspot_id", "forecast_category"),
        "optional_columns": ("reason",),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": True,
    },
    "rollup": {
        "required_columns": ("node_id", "adjusted_call"),
        "optional_columns": ("note",),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": False,
    },
    "win_probability": {
        "required_columns": ("hubspot_id", "win_probability"),
        "optional_columns": ("reason",),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": True,
    },
    "create_and_close": {
        "required_columns": ("period_key", "expected_amount"),
        "optional_columns": ("p10", "p50", "p90"),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": True,
    },
    "risk_flags": {
        "required_columns": ("hubspot_id", "category", "severity", "title", "detail"),
        "optional_columns": (),
        "fallback_behavior": "default_for_missing_rows",
        "supports_point_in_time": False,
    },
}

CANONICAL_FORECAST_CATEGORIES: tuple[str, ...] = (
    "commit",
    "most_likely",
    "best_case",
    "pipeline",
    "omitted",
)

CATEGORY_RANK: dict[str, int] = {
    "commit": 4,
    "most_likely": 3,
    "best_case": 2,
    "pipeline": 1,
    "omitted": 0,
}

VALID_RISK_CATEGORIES: frozenset[str] = frozenset({
    "close_now",
    "de_risk",
    "pipe_gen",
    "coach",
    "accelerate",
})
VALID_RISK_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low"})

ALLOWED_CONDITION_OPS: frozenset[str] = frozenset({
    "eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "is_null", "not_null", "contains",
})

# Three-tier rule field classification for honest bitemporal backtesting (FR-PKG-503..505)
BITEMPORAL_SNAPSHOTTED_FIELDS: frozenset[str] = frozenset({
    "hubspot_id", "external_id", "dealname", "pipeline_id", "is_default_pipeline",
    "dealstage_id", "dealstage", "stage", "stage_class", "stage_order",
    "is_open", "is_closed_won", "is_closed_lost",
    "amount", "effective_amount", "canonical_amount", "calibrated_amount", "base_amount",
    "closedate", "close_date", "fiscal_year", "fiscal_quarter", "fiscal_month",
    "owner_id", "owner_email", "owner_name",
    "dealtype", "deal_type", "forecast_category", "base_forecast_category",
    "segment", "primary_company_id", "revenue_fields", "is_excluded_deal_type",
    # Derived point-in-time signals computed strictly <= checkpoint date:
    "days_in_stage", "dwell_days", "slip_count", "push_count", "past_due", "is_stalled", "age_days",
    # Period/context fields for create_and_close:
    "period", "fiscal_period", "period_key", "day_of_quarter", "remaining_days",
    "total_days_in_quarter", "closed_won_qtd", "open_pipeline", "open_deal_count",
    "base_create_and_close",
})

STATIC_CREATION_AND_FIRMOGRAPHIC_FIELDS: frozenset[str] = frozenset({
    "createdate", "create_date", "created_fiscal_quarter",
    "hs_analytics_source", "lead_source", "original_source",
    "hs_analytics_source_data_1", "hs_analytics_source_data_2", "source",
    "custom_fields.hs_analytics_source", "custom_fields.lead_source", "custom_fields.original_source",
    "custom_fields.hs_analytics_source_data_1", "custom_fields.hs_analytics_source_data_2",
    "company_name", "company_industry", "company_size",
    "company_city", "company_state", "company_country", "company_postal_code",
    "company_state_code", "company_country_code",
})

POINT_IN_TIME_SQL_VIEWS: frozenset[str] = frozenset({
    "v_deals_as_of",
    "v_deal_timeline",
    "v_snapshot_deals",
    "v_snapshots",
    "v_deal_history",
    "v_deal_stage_history",
})

LIVE_ONLY_SQL_VIEWS: frozenset[str] = frozenset({
    "v_deals",
    "v_deal_line_items",
    "v_quotes",
    "v_forecasts",
})


def currency_symbol(currency_code: str | None = None) -> str:
    """Resolve display currency prefix without cross-package sales_analytics imports."""
    if _core_currency_symbol is not None:
        return str(_core_currency_symbol(currency_code))
    if not isinstance(currency_code, str) or not currency_code.strip():
        return "$"
    code = currency_code.strip().upper()
    if code in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[code]
    if _ISO_CURRENCY_RE.fullmatch(code):
        return f"{code} "
    return "$"


def project_deals_for_forecast(
    deals: list[Mapping[str, Any]],
    *,
    reader: Any,
    profile: Mapping[str, Any],
    selected_pipeline: str | None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, Any] | None,
    allowed_deal_ids: frozenset[str] | None = None,
    project_fn: Any = None,
) -> list[dict[str, Any]]:
    """Project deals while deferring Workspace Rulebook `shared_rules` to MECE Steps 1–2.

    In ForkOps 17 M3+, `engine_helpers.project_engine_deals` defaults to `apply_shared_rules=True`.
    Because `sales_forecast` evaluates inherited Rulebook `shared_rules` (`scope`, `amount`)
    inside `apply_scope_step` / `apply_amount_step` for sequential waterfall attribution,
    per-deal `calculation_trace`, and `disabled_rulebook_rules` / `overrides_rulebook` tracking,
    we pass `apply_shared_rules=False` whenever supported while staying compatible with pre-M3
    `project_engine_deals` signatures.
    """
    fn = project_fn if project_fn is not None else _engine_helpers.project_engine_deals
    kwargs: dict[str, Any] = {
        "reader": reader,
        "profile": profile,
        "selected_pipeline": selected_pipeline,
        "config": config,
        "row_scope": row_scope,
        "allowed_deal_ids": allowed_deal_ids,
    }
    try:
        sig = inspect.signature(fn)
        if "apply_shared_rules" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            kwargs["apply_shared_rules"] = False
    except (TypeError, ValueError):
        pass
    return fn(deals, **kwargs)


def dec(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, Decimal):
        return val if val.is_finite() else default
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def dec_opt(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def r2(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = val if isinstance(val, Decimal) else dec_opt(val)
    if d is None or not d.is_finite():
        return None
    return float(d.quantize(TWO_DP, rounding=ROUND_HALF_UP))


def r4(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = val if isinstance(val, Decimal) else dec_opt(val)
    if d is None or not d.is_finite():
        return None
    return float(d.quantize(FOUR_DP, rounding=ROUND_HALF_UP))


def fmt_delta_money(amount: Decimal | float, sym: str = "$") -> str:
    d = dec(amount)
    abs_val = abs(d)
    sign = "+" if d > ZERO else ("-" if d < ZERO else "")
    if abs_val >= Decimal("1000000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000000')):.2f}M"
    if abs_val >= Decimal("1000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000')):.1f}K"
    return f"{sign}{sym}{float(abs_val):,.0f}"


def normalize_forecast_category(raw: Any, cat_map: Mapping[str, Any] | None = None) -> str:
    """Normalize a raw CRM or rule forecast category into canonical 5-tier vocabulary."""
    norm = str(raw or "").strip().lower().replace(" ", "_").replace("-", "_")
    if not norm:
        return "pipeline"
    if isinstance(cat_map, Mapping):
        mapped = cat_map.get(norm)
        if isinstance(mapped, str) and mapped.strip():
            cand = mapped.strip().lower().replace(" ", "_").replace("-", "_")
            if cand in CATEGORY_RANK:
                return cand
    if norm in CATEGORY_RANK:
        return norm
    if norm == "bestcase" or "best" in norm or "upside" in norm:
        return "best_case"
    if "commit" in norm:
        return "commit"
    if "most" in norm or "likely" in norm:
        return "most_likely"
    if "omit" in norm:
        return "omitted"
    return "pipeline"


def clamp_win_probability(val: Decimal, *, lo: Decimal = WIN_PROB_MIN, hi: Decimal = WIN_PROB_MAX) -> Decimal:
    eff_lo = max(WIN_PROB_MIN, min(WIN_PROB_MAX, lo))
    eff_hi = max(eff_lo, min(WIN_PROB_MAX, hi))
    return max(eff_lo, min(eff_hi, val))


# ---------------------------------------------------------------------------
# Normalized Customization Containers
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NormalizedRule:
    id: str
    label: str
    step: str
    when: Mapping[str, Any]
    adjust: Mapping[str, Any]
    reason: str
    owner: str
    review_by: str | None = None
    review_overdue: bool = False
    source: str = "package"  # "package" | "rulebook"
    declared_order: int = 0


@dataclass(frozen=True)
class BoundSlot:
    slot_name: str
    step: str
    query_ref: str | None
    sql: str | None
    rows: tuple[Mapping[str, Any], ...]
    summary: str
    supports_point_in_time: bool
    views_referenced: tuple[str, ...] = ()
    is_legacy: bool = False
    allowed_ids_override: frozenset[str] | None = None
    legacy_play_batches: tuple[tuple[str, tuple[Mapping[str, Any], ...]], ...] = ()


@dataclass(frozen=True)
class ForecastCustomizations:
    rules: tuple[NormalizedRule, ...]
    slots: dict[str, BoundSlot]
    overrides_rulebook: dict[str, Any]
    is_owner: bool = True

    def rules_for_step(self, step: str) -> list[NormalizedRule]:
        return [r for r in self.rules if r.step == step]

    def slot_for_step(self, step: str) -> BoundSlot | None:
        return self.slots.get(step)

    @property
    def has_customizations(self) -> bool:
        return bool(self.rules or self.slots or self.overrides_rulebook.get("overrides_rulebook"))

    @property
    def has_statistical_customizations(self) -> bool:
        return any(r.step in STATISTICAL_STEPS for r in self.rules) or any(
            s in STATISTICAL_STEPS for s in self.slots
        )


def _normalize_single_rule(
    raw: Any,
    *,
    source: str,
    as_of_date: date,
    declared_order: int,
) -> NormalizedRule | None:
    if raw is None:
        return None
    if isinstance(raw, NormalizedRule):
        return raw
    if not isinstance(raw, Mapping):
        # Support dataclass / object instances from forkops_core.packages.rules
        if hasattr(raw, "id") and hasattr(raw, "step"):
            raw = {
                "id": getattr(raw, "id", ""),
                "label": getattr(raw, "label", ""),
                "step": getattr(raw, "step", ""),
                "enabled": getattr(raw, "enabled", True),
                "when": getattr(raw, "when", {}) or {},
                "adjust": getattr(raw, "adjust", {}) or {},
                "reason": getattr(raw, "reason", ""),
                "owner": getattr(raw, "owner", ""),
                "review_by": getattr(raw, "review_by", None),
            }
        else:
            return None
    if raw.get("enabled") is False:
        return None
    step = str(raw.get("step") or "").strip().lower()
    if step not in STEP_ALLOWED_ACTIONS:
        return None
    rid = str(raw.get("id") or f"rule_{declared_order}").strip()
    label = str(raw.get("label") or rid).strip()
    reason = str(raw.get("reason") or "").strip()
    owner = str(raw.get("owner") or "").strip()
    when = dict(raw["when"]) if isinstance(raw.get("when"), Mapping) else {}
    adjust = dict(raw["adjust"]) if isinstance(raw.get("adjust"), Mapping) else {}
    raw_review = raw.get("review_by")
    review_iso: str | None = None
    review_overdue = False
    if raw_review not in (None, ""):
        rdate = to_date(raw_review)
        if rdate is not None:
            review_iso = rdate.isoformat()
            review_overdue = as_of_date > rdate
        else:
            review_iso = str(raw_review).strip()
    return NormalizedRule(
        id=rid,
        label=label,
        step=step,
        when=when,
        adjust=adjust,
        reason=reason,
        owner=owner,
        review_by=review_iso,
        review_overdue=review_overdue,
        source=source,
        declared_order=declared_order,
    )


def _extract_slot_rows(raw_val: Any) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    """Extract `(rows, meta)` from either a raw row list or a structured slot result object/dict."""
    if raw_val is None:
        return [], {}
    if isinstance(raw_val, Mapping):
        if "rows" in raw_val and isinstance(raw_val.get("rows"), Sequence) and not isinstance(raw_val.get("rows"), (str, bytes)):
            meta = {k: v for k, v in raw_val.items() if k != "rows"}
            return [r for r in raw_val["rows"] if isinstance(r, Mapping)], meta
        return [raw_val], {}
    if hasattr(raw_val, "rows"):
        rows_attr = getattr(raw_val, "rows", ()) or ()
        meta = {
            "query_ref": getattr(raw_val, "query_ref", None),
            "sql": getattr(raw_val, "sql", None),
            "summary": getattr(raw_val, "summary", None),
            "views_referenced": tuple(getattr(raw_val, "views_referenced", ()) or ()),
            "supports_point_in_time": (
                getattr(raw_val, "point_in_time_compatible", None)
                if getattr(raw_val, "point_in_time_compatible", None) is not None
                else getattr(raw_val, "supports_point_in_time", None)
            ),
        }
        return [r for r in rows_attr if isinstance(r, Mapping)], meta
    if isinstance(raw_val, Sequence) and not isinstance(raw_val, (str, bytes)):
        return [r for r in raw_val if isinstance(r, Mapping)], {}
    return [], {}


def _load_rulebook_payload(reader: Any, profile: Mapping[str, Any], rulebook: Mapping[str, Any] | None) -> dict[str, Any]:
    if isinstance(rulebook, Mapping):
        return dict(rulebook)
    rb_attr = getattr(reader, "rulebook", None)
    if callable(rb_attr):
        try:
            fetched = rb_attr()
            if isinstance(fetched, Mapping):
                return dict(fetched)
        except Exception:
            pass
    elif isinstance(rb_attr, Mapping):
        return dict(rb_attr)
    out: dict[str, Any] = {}
    if profile.get("rulebook_version") is not None:
        out["version"] = profile.get("rulebook_version")
    elif not profile.get("is_default_fallback") and profile.get("version") is not None:
        out["version"] = profile.get("version")
    if isinstance(profile.get("shared_rules"), Sequence) and not isinstance(profile.get("shared_rules"), (str, bytes)):
        out["shared_rules"] = list(profile.get("shared_rules") or ())
    out["profile"] = dict(profile)
    return out


def extract_forecast_customizations(
    reader: Any,
    *,
    config: Mapping[str, Any] | None,
    profile: Mapping[str, Any],
    as_of_date: date,
    rules: Sequence[Any] | None = None,
    slots: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
    rulebook: Mapping[str, Any] | None = None,
    is_owner: bool = True,
) -> ForecastCustomizations:
    """Resolve active YAML rules, Workspace Rulebook inheritance/overrides, and SQL slots."""
    cfg = dict(config) if isinstance(config, Mapping) else {}
    hooks = dict(sql_hook_results) if isinstance(sql_hook_results, Mapping) else {}
    rb = _load_rulebook_payload(reader, profile, rulebook)

    rb_version: int | None = None
    raw_rb_ver = rb.get("version") if rb.get("version") is not None else rb.get("rulebook_version")
    if raw_rb_ver is not None:
        try:
            rb_version = int(raw_rb_ver)
        except (TypeError, ValueError):
            rb_version = None

    # 1. Resolve package rules + Workspace Rulebook shared_rules (`scope` / `amount`)
    raw_pkg_rules: list[Any] = []
    if rules is not None:
        raw_pkg_rules = list(rules)
    elif isinstance(cfg.get("rules"), Sequence) and not isinstance(cfg.get("rules"), (str, bytes)):
        raw_pkg_rules = list(cfg.get("rules") or ())

    raw_rb_shared = rb.get("shared_rules")
    rb_shared_list = (
        list(raw_rb_shared)
        if isinstance(raw_rb_shared, Sequence) and not isinstance(raw_rb_shared, (str, bytes))
        else []
    )

    rb_overrides_cfg = cfg.get("rulebook_overrides") if isinstance(cfg.get("rulebook_overrides"), Mapping) else {}
    disabled_rb_ids = {
        str(x).strip()
        for x in (
            *(cfg.get("disabled_rulebook_rules") or ()),
            *(cfg.get("rules_disabled") or ()),
            *(rb_overrides_cfg.get("disabled_rules") or ()),
        )
        if str(x).strip()
    }
    pkg_rule_ids_all: set[str] = set()
    for item in raw_pkg_rules:
        if isinstance(item, Mapping) and item.get("id"):
            pkg_rule_ids_all.add(str(item["id"]).strip())
        elif hasattr(item, "id") and item.id:
            pkg_rule_ids_all.add(str(item.id).strip())

    inherited_shared_rule_ids: list[str] = []
    overridden_rule_ids: list[str] = []
    normalized_rules: list[NormalizedRule] = []
    order_idx = 0

    for item in rb_shared_list:
        rid = str(item.get("id") if isinstance(item, Mapping) else getattr(item, "id", "") or "").strip()
        step = str(item.get("step") if isinstance(item, Mapping) else getattr(item, "step", "") or "").strip().lower()
        if step not in {"scope", "amount"}:
            continue
        if rid and (rid in disabled_rb_ids or rid in pkg_rule_ids_all):
            overridden_rule_ids.append(rid)
            continue
        norm = _normalize_single_rule(item, source="rulebook", as_of_date=as_of_date, declared_order=order_idx)
        if norm is not None:
            order_idx += 1
            normalized_rules.append(norm)
            inherited_shared_rule_ids.append(norm.id)

    for item in raw_pkg_rules:
        norm = _normalize_single_rule(item, source="package", as_of_date=as_of_date, declared_order=order_idx)
        if norm is not None:
            order_idx += 1
            normalized_rules.append(norm)

    # Detect config-level Workspace Rulebook overrides (explicit package overrides of rulebook profile)
    rb_prof = rb.get("profile") if isinstance(rb.get("profile"), Mapping) else profile
    overridden_keys: list[str] = []
    if isinstance(cfg.get("_overridden_rulebook_keys"), Sequence) and not isinstance(cfg.get("_overridden_rulebook_keys"), (str, bytes)):
        overridden_keys.extend(str(k) for k in cfg["_overridden_rulebook_keys"] if str(k).strip())
    if cfg.get("revenue_field") and str(cfg["revenue_field"]) != str(rb_prof.get("revenue_field") or DEFAULT_REVENUE_FIELD):
        if "revenue_field" not in overridden_keys:
            overridden_keys.append("revenue_field")
    if cfg.get("fiscal_year_start_month") is not None and int(cfg["fiscal_year_start_month"]) != int(rb_prof.get("fiscal_year_start_month") or 2):
        if "fiscal_year_start_month" not in overridden_keys:
            overridden_keys.append("fiscal_year_start_month")
    if cfg.get("pipeline") and rb_prof.get("default_pipeline_id") and str(cfg["pipeline"]) != str(rb_prof["default_pipeline_id"]):
        if "default_pipeline_id" not in overridden_keys:
            overridden_keys.append("default_pipeline_id")
    if cfg.get("override_rulebook_exclusions") is True:
        if "excluded_deal_types" not in overridden_keys:
            overridden_keys.append("excluded_deal_types")

    overrides_flag = bool(overridden_keys or overridden_rule_ids or cfg.get("overrides_rulebook") is True)
    if overrides_flag:
        parts: list[str] = []
        if overridden_keys:
            parts.append(f"keys: {', '.join(overridden_keys)}")
        if overridden_rule_ids:
            parts.append(f"rules: {', '.join(overridden_rule_ids)}")
        rb_summary = (
            "Overrides Workspace Rulebook"
            + (f" v{rb_version}" if rb_version is not None else "")
            + (f" ({'; '.join(parts)})" if parts else "")
        )
    elif rb_version is not None:
        rb_summary = (
            f"Inherits Workspace Rulebook v{rb_version}"
            + (
                f" ({len(inherited_shared_rule_ids)} shared rule{'s' if len(inherited_shared_rule_ids) != 1 else ''})"
                if inherited_shared_rule_ids
                else ""
            )
        )
    else:
        rb_summary = "Inherits workspace semantic profile defaults."

    overrides_rulebook = {
        "rulebook_version": rb_version,
        "overrides_rulebook": overrides_flag,
        "inherited_shared_rule_ids": inherited_shared_rule_ids,
        "overridden_keys": overridden_keys,
        "overridden_rule_ids": overridden_rule_ids,
        "summary": rb_summary,
    }

    # 2. Resolve SQL slots (unified `slots:` contract + backwards-compatible legacy hooks)
    bound_slots: dict[str, BoundSlot] = {}
    slot_meta_map: dict[str, Mapping[str, Any]] = {}
    for meta_key in ("slot_metadata", "slot_queries", "slots_meta"):
        if isinstance(hooks.get(meta_key), Mapping):
            for k, v in hooks[meta_key].items():
                if isinstance(v, Mapping):
                    slot_meta_map[str(k)] = v
    if isinstance(slots, Mapping):
        for k, v in slots.items():
            if isinstance(v, Mapping):
                slot_meta_map.setdefault(str(k), v)
    if isinstance(cfg.get("slots"), Mapping):
        for k, v in cfg["slots"].items():
            if isinstance(v, str) and v.strip():
                slot_meta_map.setdefault(str(k), {"query_ref": v.strip()})
            elif isinstance(v, Mapping):
                slot_meta_map.setdefault(str(k), v)

    hooks_slots_dict: dict[str, Any] = {}
    if isinstance(hooks.get("slots"), Mapping):
        hooks_slots_dict.update(hooks["slots"])
    elif isinstance(hooks.get("slot_results"), Mapping):
        hooks_slots_dict.update(hooks["slot_results"])
    if isinstance(slot_results, Mapping):
        hooks_slots_dict.update(slot_results)

    for slot_name in SALES_FORECAST_STEPS:
        raw_slot_val = None
        if slot_name in hooks_slots_dict:
            raw_slot_val = hooks_slots_dict[slot_name]
        elif slot_name in hooks:
            raw_slot_val = hooks[slot_name]
        elif isinstance(slots, Mapping) and slot_name in slots:
            cand = slots[slot_name]
            if isinstance(cand, Mapping) and "rows" in cand:
                raw_slot_val = cand
            elif isinstance(cand, Sequence) and not isinstance(cand, (str, bytes)):
                raw_slot_val = cand
            elif hasattr(cand, "rows"):
                raw_slot_val = cand

        meta = dict(slot_meta_map.get(slot_name) or {})
        if raw_slot_val is not None:
            rows, extracted_meta = _extract_slot_rows(raw_slot_val)
            for mk, mv in extracted_meta.items():
                if mv is not None and (mk not in meta or mk in {"views_referenced", "supports_point_in_time"}):
                    meta[mk] = mv
            qref = str(meta.get("query_ref") or "").strip() or None
            sql_txt = str(meta.get("sql") or "").strip() or None
            summary = str(meta.get("summary") or meta.get("description") or "").strip()
            if not summary:
                summary = f"Custom SQL baseline for {slot_name.replace('_', ' ')} ({len(rows)} row{'s' if len(rows) != 1 else ''})"
            schema_default_pit = bool(SALES_FORECAST_SLOT_SCHEMAS[slot_name]["supports_point_in_time"])
            raw_pit = meta.get("point_in_time_compatible")
            if raw_pit is None:
                raw_pit = meta.get("supports_point_in_time")
            sup_pit = bool(schema_default_pit if raw_pit is None else raw_pit)
            raw_views = meta.get("views_referenced") or ()
            views_ref = tuple(str(v).strip().lower() for v in raw_views if str(v).strip())
            bound_slots[slot_name] = BoundSlot(
                slot_name=slot_name,
                step=slot_name,
                query_ref=qref,
                sql=sql_txt,
                rows=tuple(dict(r) for r in rows),
                summary=summary,
                supports_point_in_time=sup_pit,
                views_referenced=views_ref,
                is_legacy=False,
            )

    # Legacy `allowed_deal_ids` / `deal_filter_ids` -> `scope` slot if not already bound
    if "scope" not in bound_slots:
        raw_allowed = hooks.get("allowed_deal_ids")
        if raw_allowed is None:
            raw_allowed = hooks.get("deal_filter_ids")
        if raw_allowed is not None:
            allowed_fs = frozenset(str(x).strip() for x in raw_allowed if str(x).strip())
            meta = dict(slot_meta_map.get("scope") or {})
            qref = str(meta.get("query_ref") or cfg.get("deal_filter_query") or "").strip() or None
            sql_txt = str(meta.get("sql") or "").strip() or None
            bound_slots["scope"] = BoundSlot(
                slot_name="scope",
                step="scope",
                query_ref=qref,
                sql=sql_txt,
                rows=tuple({"hubspot_id": hid} for hid in sorted(allowed_fs)),
                summary=str(meta.get("summary") or f"Custom SQL deal scope ({len(allowed_fs)} deal{'s' if len(allowed_fs) != 1 else ''})"),
                supports_point_in_time=bool(meta.get("supports_point_in_time", True)),
                is_legacy=True,
                allowed_ids_override=allowed_fs,
            )

    # Legacy `custom_play_rows` / `custom_plays` -> attach to `risk_flags` slot
    raw_custom_plays = hooks.get("custom_play_rows")
    if raw_custom_plays is None:
        raw_custom_plays = hooks.get("custom_plays")
    if isinstance(raw_custom_plays, Sequence) and not isinstance(raw_custom_plays, (str, bytes)) and raw_custom_plays:
        batches = tuple(
            (str(qref), tuple(dict(r) for r in rows if isinstance(r, Mapping)))
            for qref, rows in raw_custom_plays
            if isinstance(rows, Sequence)
        )
        if batches:
            existing_rf = bound_slots.get("risk_flags")
            if existing_rf is not None:
                bound_slots["risk_flags"] = BoundSlot(
                    slot_name="risk_flags",
                    step="risk_flags",
                    query_ref=existing_rf.query_ref,
                    sql=existing_rf.sql,
                    rows=existing_rf.rows,
                    summary=existing_rf.summary,
                    supports_point_in_time=False,
                    is_legacy=existing_rf.is_legacy,
                    legacy_play_batches=batches,
                )
            else:
                total_rows = sum(len(b[1]) for b in batches)
                qref_first = batches[0][0]
                meta = dict(slot_meta_map.get("risk_flags") or {})
                bound_slots["risk_flags"] = BoundSlot(
                    slot_name="risk_flags",
                    step="risk_flags",
                    query_ref=str(meta.get("query_ref") or qref_first or "").strip() or None,
                    sql=str(meta.get("sql") or "").strip() or None,
                    rows=(),
                    summary=str(meta.get("summary") or f"Custom SQL inspection signals ({total_rows} row{'s' if total_rows != 1 else ''})"),
                    supports_point_in_time=False,
                    is_legacy=True,
                    legacy_play_batches=batches,
                )

    return ForecastCustomizations(
        rules=tuple(normalized_rules),
        slots=bound_slots,
        overrides_rulebook=overrides_rulebook,
        is_owner=bool(is_owner),
    )


# ---------------------------------------------------------------------------
# Pure-Decimal Bounded Rule Condition Evaluator & Deal Context Enricher
# ---------------------------------------------------------------------------

def build_deal_rule_context(
    deal: Mapping[str, Any],
    *,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    slip_count: int = 0,
    days_in_stage: int | None = None,
    past_due: bool = False,
    is_stalled: bool = False,
    amount_override: Decimal | None = None,
    forecast_category_override: str | None = None,
    win_probability: Decimal | None = None,
) -> dict[str, Any]:
    """Build a deterministic, side-effect-free attribute dictionary for evaluating YAML rules on a deal."""
    cf = deal.get("custom_fields") if isinstance(deal.get("custom_fields"), Mapping) else {}
    rf = deal.get("revenue_fields") if isinstance(deal.get("revenue_fields"), Mapping) else {}
    comp_id = str(deal.get("primary_company_id") or "").strip()
    comp = dict((companies_by_id or {}).get(comp_id, {}) or {})

    sc = stage_class(deal.get("dealstage"))
    amt_dec = amount_override if amount_override is not None else dec(deal.get("amount"))
    amt_float = float(amt_dec)
    fc_val = forecast_category_override if forecast_category_override is not None else normalize_forecast_category(deal.get("forecast_category"))

    lead_source = (
        deal.get("lead_source")
        or deal.get("hs_analytics_source")
        or deal.get("original_source")
        or cf.get("lead_source")
        or cf.get("hs_analytics_source")
        or cf.get("original_source")
    )

    company_industry = deal.get("company_industry") or comp.get("industry")
    company_state_code = deal.get("company_state_code") or comp.get("state_code") or comp.get("state")
    company_country_code = deal.get("company_country_code") or comp.get("country_code") or comp.get("country")
    company_name = deal.get("company_name") or comp.get("name")
    company_size = deal.get("company_size") or comp.get("numberofemployees")

    ctx: dict[str, Any] = dict(deal)
    ctx.update({
        "amount": amt_float,
        "effective_amount": amt_float,
        "stage": str(deal.get("dealstage") or ""),
        "dealstage": str(deal.get("dealstage") or ""),
        "stage_class": sc,
        "is_open": sc == "open",
        "is_closed_won": sc == "closed_won",
        "is_closed_lost": sc == "closed_lost",
        "forecast_category": fc_val,
        "deal_type": deal.get("dealtype"),
        "dealtype": deal.get("dealtype"),
        "slip_count": int(slip_count),
        "push_count": int(slip_count),
        "days_in_stage": days_in_stage,
        "dwell_days": days_in_stage,
        "past_due": bool(past_due),
        "is_stalled": bool(is_stalled),
        "lead_source": lead_source,
        "hs_analytics_source": lead_source,
        "original_source": lead_source,
        "company_name": company_name,
        "company_industry": company_industry,
        "company_size": company_size,
        "company_state_code": company_state_code,
        "company_country_code": company_country_code,
        "companies": {
            **comp,
            "name": company_name,
            "industry": company_industry,
            "numberofemployees": company_size,
            "state_code": company_state_code,
            "country_code": company_country_code,
        },
        "custom_fields": dict(cf),
        "revenue_fields": dict(rf),
    })
    if win_probability is not None:
        ctx["win_probability"] = float(win_probability)
    return ctx


def _resolve_field_value(ctx: Mapping[str, Any], field_path: str) -> Any:
    key = str(field_path or "").strip()
    if not key:
        return None
    if key in ctx:
        val = ctx[key]
        if val is not None:
            return val
    if "." in key:
        parts = key.split(".")
        cur: Any = ctx
        for part in parts:
            if isinstance(cur, Mapping) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur is not None:
            return cur
        # Fallback aliases: companies.<prop> -> company_<prop>, custom_fields.<prop> -> <prop>
        if parts[0] == "companies" and len(parts) == 2:
            return ctx.get(f"company_{parts[1]}")
        if parts[0] == "custom_fields" and len(parts) == 2:
            return ctx.get(parts[1])
    # Fallback into custom_fields if top-level missing
    cf = ctx.get("custom_fields")
    if isinstance(cf, Mapping) and key in cf:
        return cf[key]
    return ctx.get(key)


def _compare_eq(actual: Any, expected: Any) -> bool:
    if actual is None and expected is None:
        return True
    if actual is None or expected is None:
        return False
    if isinstance(expected, bool) or isinstance(actual, bool):
        return bool(actual) == bool(expected) if isinstance(actual, bool) and isinstance(expected, bool) else str(actual).strip().lower() == str(expected).strip().lower()
    d_act = dec_opt(actual)
    d_exp = dec_opt(expected)
    if d_act is not None and d_exp is not None:
        return d_act == d_exp
    return str(actual).strip().lower() == str(expected).strip().lower()


def _compare_order(actual: Any, expected: Any) -> int | None:
    if actual is None or expected is None:
        return None
    d_act = dec_opt(actual)
    d_exp = dec_opt(expected)
    if d_act is not None and d_exp is not None:
        return -1 if d_act < d_exp else (1 if d_act > d_exp else 0)
    dt_act = to_date(actual)
    dt_exp = to_date(expected)
    if dt_act is not None and dt_exp is not None:
        return -1 if dt_act < dt_exp else (1 if dt_act > dt_exp else 0)
    s_act = str(actual).strip().lower()
    s_exp = str(expected).strip().lower()
    return -1 if s_act < s_exp else (1 if s_act > s_exp else 0)


def _eval_op(actual: Any, op: str, expected: Any) -> bool:
    norm_op = str(op or "").strip().lower()
    if norm_op == "eq":
        return _compare_eq(actual, expected)
    if norm_op == "neq":
        return not _compare_eq(actual, expected)
    if norm_op == "is_null":
        is_null = actual is None or (isinstance(actual, str) and not actual.strip())
        return is_null if expected is not False else not is_null
    if norm_op == "not_null":
        not_null = actual is not None and not (isinstance(actual, str) and not actual.strip())
        return not_null if expected is not False else not not_null
    if norm_op == "in":
        if not isinstance(expected, Sequence) or isinstance(expected, (str, bytes)):
            return False
        return any(_compare_eq(actual, item) for item in expected)
    if norm_op == "not_in":
        if not isinstance(expected, Sequence) or isinstance(expected, (str, bytes)):
            return True
        return not any(_compare_eq(actual, item) for item in expected)
    if norm_op == "contains":
        if actual is None or expected is None:
            return False
        if isinstance(actual, Sequence) and not isinstance(actual, (str, bytes)):
            return any(_compare_eq(item, expected) for item in actual)
        return str(expected).strip().lower() in str(actual).strip().lower()
    if norm_op in {"gt", "gte", "lt", "lte"}:
        cmp_val = _compare_order(actual, expected)
        if cmp_val is None:
            return False
        if norm_op == "gt":
            return cmp_val > 0
        if norm_op == "gte":
            return cmp_val >= 0
        if norm_op == "lt":
            return cmp_val < 0
        return cmp_val <= 0
    return False


def evaluate_rule_when(when: Mapping[str, Any] | None, ctx: Mapping[str, Any], *, _depth: int = 0) -> bool:
    """Evaluate a bounded YAML `when` condition deterministically against `ctx` (max nesting depth 2)."""
    if not when:
        return True
    if _depth > 3:
        return False

    # Delegate to M1 forkops_core.packages.rules.evaluate_condition when present and canonical leaf/combinator
    if _depth == 0 and _core_rules is not None:
        eval_fn = (
            getattr(_core_rules, "evaluate_condition", None)
            or getattr(_core_rules, "evaluate_when", None)
            or getattr(_core_rules, "matches_when", None)
        )
        if callable(eval_fn) and (
            ("field" in when and "op" in when) or "all" in when or "any" in when
        ):
            try:
                return bool(eval_fn(when, ctx))
            except Exception:
                pass

    # Explicit combinators: `all` / `any`
    if "all" in when and isinstance(when["all"], Sequence) and not isinstance(when["all"], (str, bytes)):
        return all(
            evaluate_rule_when(sub, ctx, _depth=_depth + 1)
            for sub in when["all"]
            if isinstance(sub, Mapping)
        )
    if "any" in when and isinstance(when["any"], Sequence) and not isinstance(when["any"], (str, bytes)):
        subs = [sub for sub in when["any"] if isinstance(sub, Mapping)]
        return any(evaluate_rule_when(sub, ctx, _depth=_depth + 1) for sub in subs)

    # Explicit predicate form: {field, op, value}
    if "field" in when and "op" in when:
        actual = _resolve_field_value(ctx, str(when["field"]))
        return _eval_op(actual, str(when["op"]), when.get("value"))

    # Compact field-map form: {lead_source: {eq: "partner"}, amount: {gt: 100000}}
    for raw_field, cond in when.items():
        if raw_field in {"all", "any"}:
            continue
        actual = _resolve_field_value(ctx, str(raw_field))
        if isinstance(cond, Mapping):
            for op_key, op_val in cond.items():
                if not _eval_op(actual, str(op_key), op_val):
                    return False
        else:
            if not _compare_eq(actual, cond):
                return False
    return True


def parse_rule_action(step: str, adjust: Mapping[str, Any]) -> tuple[str, Any]:
    """Normalize either compact (`{multiply: 1.5}`) or tagged (`{action: 'multiply', value: 1.5}`) adjust dicts."""
    allowed = STEP_ALLOWED_ACTIONS.get(step, ())
    if not isinstance(adjust, Mapping) or not adjust:
        raise ValueError(f"Empty adjust action for step '{step}'")

    tagged = adjust.get("action") or adjust.get("op") or adjust.get("type")
    if isinstance(tagged, str) and tagged.strip().lower() in allowed:
        act_name = tagged.strip().lower()
        if act_name == "clamp":
            if "value" in adjust:
                return act_name, adjust["value"]
            return act_name, [adjust.get("min", WIN_PROB_MIN), adjust.get("max", WIN_PROB_MAX)]
        if act_name == "flag":
            if isinstance(adjust.get("flag"), Mapping):
                return act_name, adjust["flag"]
            return act_name, {
                k: v for k, v in adjust.items() if k not in {"action", "op", "type"}
            }
        return act_name, adjust.get("value", True)

    for act_name in allowed:
        if act_name in adjust:
            return act_name, adjust[act_name]

    raise ValueError(
        f"Adjust action {dict(adjust)!r} is not allowed on step '{step}' (allowed: {', '.join(allowed)})"
    )


# ---------------------------------------------------------------------------
# Trace Helper
# ---------------------------------------------------------------------------

def append_step_trace(
    trace_by_deal: dict[str, list[dict[str, Any]]],
    *,
    hubspot_id: str,
    step: str,
    baseline_value: Any,
    baseline_label: str,
    source: str,
    label: str,
    before: Any,
    after: Any,
    rule_id: str | None = None,
) -> None:
    """Record compact calculation_trace entries ONLY when custom logic alters a deal on a step."""
    if not hubspot_id or step not in DEAL_TRACE_STEPS:
        return
    if before == after:
        return
    entries = trace_by_deal.setdefault(hubspot_id, [])
    has_step_baseline = any(e["step"] == step and e["source"] == "baseline" for e in entries)
    if not has_step_baseline:
        entries.append({
            "step": step,
            "source": "baseline",
            "label": baseline_label,
            "before": baseline_value,
            "after": baseline_value,
        })
    entry: dict[str, Any] = {
        "step": step,
        "source": source,
        "label": label,
        "before": before,
        "after": after,
    }
    if source == "rule" and rule_id:
        entry["rule_id"] = rule_id
    entries.append(entry)


def order_deal_trace(entries: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Order per-deal calculation_trace deterministically by MECE step order."""
    if not entries:
        return []
    step_order = {s: idx for idx, s in enumerate(DEAL_TRACE_STEPS)}
    indexed = list(enumerate(entries))
    indexed.sort(key=lambda pair: (step_order.get(str(pair[1].get("step") or ""), 99), pair[0]))
    return [dict(item) for _, item in indexed]


# ---------------------------------------------------------------------------
# Step 1: `scope` (Shared Deal Input)
# ---------------------------------------------------------------------------

@dataclass
class ScopeStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    added_ids: frozenset[str]
    removed_ids: frozenset[str]
    resulting_ids: frozenset[str]


@dataclass
class ScopeStepResult:
    scoped_deals: list[dict[str, Any]]
    baseline_deals: list[dict[str, Any]]
    impacts: list[ScopeStepImpact]
    slot_deals_affected: int = 0


def apply_scope_step(
    *,
    raw_tenant_deals: Sequence[Mapping[str, Any]],
    baseline_deals: Sequence[Mapping[str, Any]],
    customizations: ForecastCustomizations,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    row_scope: Mapping[str, Any] | None = None,
    selected_pipeline: str | None = None,
    history_signals: Any = None,
    as_of_date: date | None = None,
) -> ScopeStepResult:
    """Apply Step 1 (`scope`): SQL slot replaces baseline scope, then YAML `include`/`exclude` rules apply on top.

    NEVER bypasses `row_scope` tenant/viewer security isolation!
    """
    base_list = [dict(d) for d in baseline_deals]
    scope_slot = customizations.slot_for_step("scope")
    scope_rules = customizations.rules_for_step("scope")

    if scope_slot is None and not scope_rules:
        return ScopeStepResult(scoped_deals=base_list, baseline_deals=base_list, impacts=[])

    # Build row_scope-safe universe for `include` rules (strictly enforcing row_scope & pipeline!)
    universe_by_id: dict[str, dict[str, Any]] = {}
    for d in raw_tenant_deals:
        hid = str(d.get("hubspot_id") or "").strip()
        if not hid:
            continue
        # Row scope is a security boundary — never bypassed by any custom rule or slot!
        if not filter_deal_for_engine(
            d,
            selected_pipeline=None,
            config={},
            row_scope=row_scope,
            allowed_deal_ids=None,
        ):
            continue
        universe_by_id[hid] = dict(d)
    for d in base_list:
        hid = str(d.get("hubspot_id") or "").strip()
        if hid:
            universe_by_id[hid] = dict(d)

    current_ids: set[str] = {str(d.get("hubspot_id") or "").strip() for d in base_list if str(d.get("hubspot_id") or "").strip()}
    impacts: list[ScopeStepImpact] = []
    slot_affected = 0

    # 1. SQL slot replaces baseline scope (strictly intersected with row-scoped universe)
    if scope_slot is not None:
        if scope_slot.allowed_ids_override is not None:
            slot_ids = scope_slot.allowed_ids_override
        else:
            slot_ids = frozenset(
                str(r.get("hubspot_id") or r.get("deal_hubspot_id") or "").strip()
                for r in scope_slot.rows
                if str(r.get("hubspot_id") or r.get("deal_hubspot_id") or "").strip()
            )
        new_ids = {hid for hid in slot_ids if hid in universe_by_id}
        removed = frozenset(current_ids - new_ids)
        added = frozenset(new_ids - current_ids)
        slot_affected = len(removed) + len(added)
        current_ids = new_ids
        impacts.append(
            ScopeStepImpact(
                source="sql_slot",
                id=scope_slot.query_ref or "scope",
                label=scope_slot.summary,
                deals_affected=slot_affected,
                added_ids=added,
                removed_ids=removed,
                resulting_ids=frozenset(current_ids),
            )
        )

    # 2. YAML rules (`include` / `exclude`) apply sequentially on top
    slip_map = getattr(history_signals, "slip_counts", {}) or {}
    dwell_map = getattr(history_signals, "days_in_stage", {}) or {}
    for rule in scope_rules:
        act_name, act_val = parse_rule_action("scope", rule.adjust)
        if act_val is False:
            continue
        added_r: set[str] = set()
        removed_r: set[str] = set()
        if act_name == "exclude":
            for hid in list(current_ids):
                d = universe_by_id[hid]
                cd = to_date(d.get("closedate"))
                ctx = build_deal_rule_context(
                    d,
                    companies_by_id=companies_by_id,
                    slip_count=int(slip_map.get(hid, 0)),
                    days_in_stage=dwell_map.get(hid),
                    past_due=bool(cd is not None and as_of_date is not None and cd < as_of_date),
                )
                if evaluate_rule_when(rule.when, ctx):
                    current_ids.discard(hid)
                    removed_r.add(hid)
        elif act_name == "include":
            for hid, d in universe_by_id.items():
                if hid in current_ids:
                    continue
                if selected_pipeline:
                    dp = str(d.get("pipeline_id") or "").strip() or "default"
                    if dp != str(selected_pipeline).strip():
                        continue
                cd = to_date(d.get("closedate"))
                ctx = build_deal_rule_context(
                    d,
                    companies_by_id=companies_by_id,
                    slip_count=int(slip_map.get(hid, 0)),
                    days_in_stage=dwell_map.get(hid),
                    past_due=bool(cd is not None and as_of_date is not None and cd < as_of_date),
                )
                if evaluate_rule_when(rule.when, ctx):
                    current_ids.add(hid)
                    added_r.add(hid)
        impacts.append(
            ScopeStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=len(added_r) + len(removed_r),
                added_ids=frozenset(added_r),
                removed_ids=frozenset(removed_r),
                resulting_ids=frozenset(current_ids),
            )
        )

    # Preserve deterministic ordering: baseline order first, then any newly included deals by hubspot_id
    ordered_deals: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in base_list:
        hid = str(d.get("hubspot_id") or "").strip()
        if hid and hid in current_ids and hid not in seen:
            ordered_deals.append(d)
            seen.add(hid)
    for hid in sorted(current_ids - seen):
        ordered_deals.append(universe_by_id[hid])

    return ScopeStepResult(
        scoped_deals=ordered_deals,
        baseline_deals=base_list,
        impacts=impacts,
        slot_deals_affected=slot_affected,
    )


# ---------------------------------------------------------------------------
# Step 2: `amount` (Shared Deal Input)
# ---------------------------------------------------------------------------

@dataclass
class AmountSubStepSnapshot:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    amounts_by_id: dict[str, Decimal]
    delta_open_pipeline: Decimal


@dataclass
class AmountStepResult:
    deals: list[dict[str, Any]]
    base_amounts_by_id: dict[str, Decimal]
    final_amounts_by_id: dict[str, Decimal]
    snapshots: list[AmountSubStepSnapshot]


def apply_amount_step(
    deals: Sequence[Mapping[str, Any]],
    *,
    customizations: ForecastCustomizations,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    history_signals: Any = None,
    as_of_date: date | None = None,
    q_end: date | None = None,
    current_quarter_only: bool = True,
    trace_by_deal: dict[str, list[dict[str, Any]]] | None = None,
) -> AmountStepResult:
    """Apply Step 2 (`amount`): SQL slot `(hubspot_id, forecast_amount)` then YAML `multiply`/`set`/`cap`/`floor`."""
    work_deals = [dict(d) for d in deals]
    base_amounts: dict[str, Decimal] = {}
    cur_amounts: dict[str, Decimal] = {}
    is_target_open: dict[str, bool] = {}

    for d in work_deals:
        hid = str(d.get("hubspot_id") or "").strip()
        if not hid:
            continue
        amt = max(ZERO, dec(d.get("amount")))
        base_amounts[hid] = amt
        cur_amounts[hid] = amt
        sc = stage_class(d.get("dealstage"))
        cd = to_date(d.get("closedate"))
        is_target_open[hid] = sc == "open" and (not current_quarter_only or q_end is None or cd is None or cd <= q_end)

    amt_slot = customizations.slot_for_step("amount")
    amt_rules = customizations.rules_for_step("amount")
    if amt_slot is None and not amt_rules:
        return AmountStepResult(
            deals=work_deals,
            base_amounts_by_id=base_amounts,
            final_amounts_by_id=cur_amounts,
            snapshots=[],
        )

    trace_map = trace_by_deal if trace_by_deal is not None else {}
    slip_map = getattr(history_signals, "slip_counts", {}) or {}
    dwell_map = getattr(history_signals, "days_in_stage", {}) or {}
    snapshots: list[AmountSubStepSnapshot] = []

    # 1. SQL slot replaces baseline amount for matched deals
    if amt_slot is not None:
        slot_by_id: dict[str, tuple[Decimal, str | None]] = {}
        for row in amt_slot.rows:
            hid = str(row.get("hubspot_id") or row.get("deal_hubspot_id") or "").strip()
            if not hid:
                continue
            val = dec_opt(row.get("forecast_amount"))
            if val is not None and val >= ZERO:
                reason = str(row.get("reason") or "").strip() or None
                slot_by_id[hid] = (val, reason)

        affected = 0
        delta_open = ZERO
        for d in work_deals:
            hid = str(d.get("hubspot_id") or "").strip()
            if hid not in slot_by_id:
                continue
            new_amt, reason = slot_by_id[hid]
            old_amt = cur_amounts[hid]
            if new_amt != old_amt:
                affected += 1
                if is_target_open.get(hid):
                    delta_open += new_amt - old_amt
                cur_amounts[hid] = new_amt
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="amount",
                    baseline_value=r2(base_amounts[hid]),
                    baseline_label="CRM amount",
                    source="sql_slot",
                    label=reason or amt_slot.summary,
                    before=r2(old_amt),
                    after=r2(new_amt),
                )
        snapshots.append(
            AmountSubStepSnapshot(
                source="sql_slot",
                id=amt_slot.query_ref or "amount",
                label=amt_slot.summary,
                deals_affected=affected,
                amounts_by_id=dict(cur_amounts),
                delta_open_pipeline=delta_open,
            )
        )

    # 2. YAML rules apply sequentially on top
    for rule in amt_rules:
        act_name, act_val = parse_rule_action("amount", rule.adjust)
        arg_dec = dec_opt(act_val)
        if arg_dec is None or arg_dec < ZERO:
            continue
        affected = 0
        delta_open = ZERO
        for d in work_deals:
            hid = str(d.get("hubspot_id") or "").strip()
            if not hid:
                continue
            old_amt = cur_amounts[hid]
            cd = to_date(d.get("closedate"))
            ctx = build_deal_rule_context(
                d,
                companies_by_id=companies_by_id,
                slip_count=int(slip_map.get(hid, 0)),
                days_in_stage=dwell_map.get(hid),
                past_due=bool(cd is not None and as_of_date is not None and cd < as_of_date),
                amount_override=old_amt,
            )
            if not evaluate_rule_when(rule.when, ctx):
                continue
            if act_name == "multiply":
                new_amt = (old_amt * arg_dec).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            elif act_name == "set":
                new_amt = arg_dec.quantize(TWO_DP, rounding=ROUND_HALF_UP)
            elif act_name == "cap":
                new_amt = min(old_amt, arg_dec).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            elif act_name == "floor":
                new_amt = max(old_amt, arg_dec).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            else:
                continue
            new_amt = max(ZERO, new_amt)
            if new_amt != old_amt:
                affected += 1
                if is_target_open.get(hid):
                    delta_open += new_amt - old_amt
                cur_amounts[hid] = new_amt
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="amount",
                    baseline_value=r2(base_amounts[hid]),
                    baseline_label="CRM amount",
                    source="rule",
                    rule_id=rule.id,
                    label=rule.label,
                    before=r2(old_amt),
                    after=r2(new_amt),
                )
        snapshots.append(
            AmountSubStepSnapshot(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=affected,
                amounts_by_id=dict(cur_amounts),
                delta_open_pipeline=delta_open,
            )
        )

    for d in work_deals:
        hid = str(d.get("hubspot_id") or "").strip()
        if hid in cur_amounts:
            d["base_amount"] = float(base_amounts[hid])
            d["amount"] = float(cur_amounts[hid])

    return AmountStepResult(
        deals=work_deals,
        base_amounts_by_id=base_amounts,
        final_amounts_by_id=cur_amounts,
        snapshots=snapshots,
    )


# ---------------------------------------------------------------------------
# Step 3: `forecast_category` (Human Forecast Track)
# ---------------------------------------------------------------------------

@dataclass
class CategoryStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    category_shifts: dict[str, Any]


@dataclass
class CategoryStepResult:
    effective_category_by_id: dict[str, str]
    base_category_by_id: dict[str, str]
    impacts: list[CategoryStepImpact]


def _bucket_contributions(cat: str, amt: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """Return cumulative `(commit, most_likely, best_case)` contribution matching rollup.py."""
    if cat == "commit":
        return amt, amt, amt
    if cat == "most_likely":
        return ZERO, amt, amt
    if cat == "best_case":
        return ZERO, ZERO, amt
    return ZERO, ZERO, ZERO


def apply_forecast_category_step(
    open_deals: Sequence[Mapping[str, Any]],
    *,
    customizations: ForecastCustomizations,
    hubspot_category_map: Mapping[str, Any] | None = None,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    history_signals: Any = None,
    as_of_date: date | None = None,
    trace_by_deal: dict[str, list[dict[str, Any]]] | None = None,
) -> CategoryStepResult:
    """Apply Step 3 (`forecast_category`): SQL slot replaces mapped category, then YAML rules apply on top.

    Strictly isolated to the Human Forecast Track (NEVER alters ML win_probability or P10/P50/P90).
    """
    base_cats: dict[str, str] = {}
    cur_cats: dict[str, str] = {}
    for d in open_deals:
        hid = str(d.get("hubspot_id") or "").strip()
        if not hid:
            continue
        mapped = normalize_forecast_category(d.get("forecast_category"), hubspot_category_map)
        base_cats[hid] = mapped
        cur_cats[hid] = mapped

    cat_slot = customizations.slot_for_step("forecast_category")
    cat_rules = customizations.rules_for_step("forecast_category")
    if cat_slot is None and not cat_rules:
        return CategoryStepResult(
            effective_category_by_id=cur_cats,
            base_category_by_id=base_cats,
            impacts=[],
        )

    trace_map = trace_by_deal if trace_by_deal is not None else {}
    slip_map = getattr(history_signals, "slip_counts", {}) or {}
    dwell_map = getattr(history_signals, "days_in_stage", {}) or {}
    impacts: list[CategoryStepImpact] = []

    # 1. SQL slot replaces baseline category for matched deals
    if cat_slot is not None:
        slot_by_id: dict[str, tuple[str, str | None]] = {}
        for row in cat_slot.rows:
            hid = str(row.get("hubspot_id") or row.get("deal_hubspot_id") or "").strip()
            raw_cat = row.get("forecast_category")
            if not hid or raw_cat in (None, ""):
                continue
            norm_cat = normalize_forecast_category(raw_cat)
            reason = str(row.get("reason") or "").strip() or None
            slot_by_id[hid] = (norm_cat, reason)

        shifted = 0
        dollars_shifted = ZERO
        d_commit = ZERO
        d_ml = ZERO
        d_bc = ZERO
        for d in open_deals:
            hid = str(d.get("hubspot_id") or "").strip()
            if hid not in slot_by_id:
                continue
            new_cat, reason = slot_by_id[hid]
            old_cat = cur_cats[hid]
            if new_cat != old_cat:
                amt = dec(d.get("amount"))
                oc, oml, obc = _bucket_contributions(old_cat, amt)
                nc, nml, nbc = _bucket_contributions(new_cat, amt)
                d_commit += nc - oc
                d_ml += nml - oml
                d_bc += nbc - obc
                shifted += 1
                dollars_shifted += amt
                cur_cats[hid] = new_cat
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="forecast_category",
                    baseline_value=base_cats[hid],
                    baseline_label="CRM category",
                    source="sql_slot",
                    label=reason or cat_slot.summary,
                    before=old_cat,
                    after=new_cat,
                )
        impacts.append(
            CategoryStepImpact(
                source="sql_slot",
                id=cat_slot.query_ref or "forecast_category",
                label=cat_slot.summary,
                deals_affected=shifted,
                category_shifts={
                    "deals_shifted": shifted,
                    "dollars_shifted": r2(dollars_shifted) or 0.0,
                    "commit_delta": r2(d_commit) or 0.0,
                    "most_likely_delta": r2(d_ml) or 0.0,
                    "best_case_delta": r2(d_bc) or 0.0,
                },
            )
        )

    # 2. YAML rules (`set_category` / `downgrade_to`) apply sequentially on top
    for rule in cat_rules:
        act_name, act_val = parse_rule_action("forecast_category", rule.adjust)
        target_cat = normalize_forecast_category(act_val)
        shifted = 0
        dollars_shifted = ZERO
        d_commit = ZERO
        d_ml = ZERO
        d_bc = ZERO
        for d in open_deals:
            hid = str(d.get("hubspot_id") or "").strip()
            if not hid:
                continue
            old_cat = cur_cats[hid]
            cd = to_date(d.get("closedate"))
            ctx = build_deal_rule_context(
                d,
                companies_by_id=companies_by_id,
                slip_count=int(slip_map.get(hid, 0)),
                days_in_stage=dwell_map.get(hid),
                past_due=bool(cd is not None and as_of_date is not None and cd < as_of_date),
                forecast_category_override=old_cat,
            )
            if not evaluate_rule_when(rule.when, ctx):
                continue
            if act_name == "set_category":
                new_cat = target_cat
            elif act_name == "downgrade_to":
                # Only moves DOWN rank (commit > most_likely > best_case > pipeline > omitted)
                new_cat = target_cat if CATEGORY_RANK[target_cat] < CATEGORY_RANK[old_cat] else old_cat
            else:
                continue
            if new_cat != old_cat:
                amt = dec(d.get("amount"))
                oc, oml, obc = _bucket_contributions(old_cat, amt)
                nc, nml, nbc = _bucket_contributions(new_cat, amt)
                d_commit += nc - oc
                d_ml += nml - oml
                d_bc += nbc - obc
                shifted += 1
                dollars_shifted += amt
                cur_cats[hid] = new_cat
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="forecast_category",
                    baseline_value=base_cats[hid],
                    baseline_label="CRM category",
                    source="rule",
                    rule_id=rule.id,
                    label=rule.label,
                    before=old_cat,
                    after=new_cat,
                )
        impacts.append(
            CategoryStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=shifted,
                category_shifts={
                    "deals_shifted": shifted,
                    "dollars_shifted": r2(dollars_shifted) or 0.0,
                    "commit_delta": r2(d_commit) or 0.0,
                    "most_likely_delta": r2(d_ml) or 0.0,
                    "best_case_delta": r2(d_bc) or 0.0,
                },
            )
        )

    return CategoryStepResult(
        effective_category_by_id=cur_cats,
        base_category_by_id=base_cats,
        impacts=impacts,
    )


# ---------------------------------------------------------------------------
# Step 4: `rollup` (Human Forecast Track)
# ---------------------------------------------------------------------------

@dataclass
class RollupStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    rollup_deltas: list[dict[str, Any]]


@dataclass
class RollupStepResult:
    hierarchy_rows: list[dict[str, Any]]
    human_vs_model_rows: list[dict[str, Any]]
    totals: dict[str, Any]
    base_human_call: float
    custom_human_call: float
    impacts: list[RollupStepImpact]


def apply_rollup_step(
    *,
    hierarchy_rows: Sequence[Mapping[str, Any]],
    human_vs_model_rows: Sequence[Mapping[str, Any]],
    totals: Mapping[str, Any],
    nodes: Sequence[Mapping[str, Any]],
    primary_call_category: str,
    variance_gap_threshold_pct: float,
    customizations: ForecastCustomizations,
) -> RollupStepResult:
    """Apply Step 4 (`rollup`): SQL slot `(node_id, adjusted_call, note?)` then YAML `haircut_pct`/`bias_adjust`."""
    rows = [dict(r) for r in hierarchy_rows]
    hvm_rows = [dict(r) for r in human_vs_model_rows]
    tot = dict(totals)
    base_headline = float(tot.get("headline_call") or 0.0)

    rollup_slot = customizations.slot_for_step("rollup")
    rollup_rules = customizations.rules_for_step("rollup")
    if rollup_slot is None and not rollup_rules:
        return RollupStepResult(
            hierarchy_rows=rows,
            human_vs_model_rows=hvm_rows,
            totals=tot,
            base_human_call=base_headline,
            custom_human_call=base_headline,
            impacts=[],
        )

    node_id_by_key = {str(n.get("node_key") or ""): str(n.get("node_id") or "") for n in nodes}
    key_by_node_id = {str(n.get("node_id") or ""): str(n.get("node_key") or "") for n in nodes if n.get("node_id")}
    row_by_key = {str(r.get("node_key") or ""): r for r in rows}

    # Build children map so unsubmitted rollup parents automatically stay reconciled bottom-up
    children_by_parent: dict[str, list[str]] = {}
    for r in rows:
        pk = r.get("parent_node_key")
        if pk and str(pk) in row_by_key:
            children_by_parent.setdefault(str(pk), []).append(str(r["node_key"]))

    pcat = str(primary_call_category or "most_likely").strip().lower()
    primary_field = (
        "commit_amount" if pcat == "commit" else ("best_case_amount" if pcat == "best_case" else "most_likely_amount")
    )

    def _set_node_call(row: dict[str, Any], new_call: Decimal) -> None:
        clamped = max(ZERO, new_call).quantize(TWO_DP, rounding=ROUND_HALF_UP)
        old_call = dec(row.get("submitted_call"))
        delta = clamped - old_call
        row["submitted_call"] = float(clamped)
        row[primary_field] = float(clamped)
        # Keep commit <= most_likely <= best_case monotonic cleanly
        c_amt = dec(row.get("commit_amount"))
        ml_amt = dec(row.get("most_likely_amount"))
        bc_amt = dec(row.get("best_case_amount"))
        if pcat == "most_likely":
            c_amt = min(c_amt, clamped)
            bc_amt = max(bc_amt, clamped)
            row["commit_amount"] = float(c_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
            row["best_case_amount"] = float(bc_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
        elif pcat == "commit":
            ml_amt = max(ml_amt, clamped)
            bc_amt = max(bc_amt, ml_amt)
            row["most_likely_amount"] = float(ml_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
            row["best_case_amount"] = float(bc_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
        elif pcat == "best_case":
            ml_amt = min(ml_amt, clamped)
            c_amt = min(c_amt, ml_amt)
            row["most_likely_amount"] = float(ml_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
            row["commit_amount"] = float(c_amt.quantize(TWO_DP, rounding=ROUND_HALF_UP))
        if delta != ZERO and row.get("wow_delta") is not None:
            row["wow_delta"] = r2(dec(row["wow_delta"]) + delta)

    def _reconcile_parent_children_sums() -> None:
        # Bottom-up by layer_depth descending so parents see updated children
        by_depth = sorted(rows, key=lambda r: -int(r.get("layer_depth") or 0))
        for r in by_depth:
            nk = str(r.get("node_key") or "")
            kids = children_by_parent.get(nk)
            if not kids:
                continue
            k_rows = [row_by_key[ck] for ck in kids]
            sum_call = sum((dec(kr.get("submitted_call")) for kr in k_rows), ZERO)
            sum_c = sum((dec(kr.get("commit_amount")) for kr in k_rows), ZERO)
            sum_ml = sum((dec(kr.get("most_likely_amount")) for kr in k_rows), ZERO)
            sum_bc = sum((dec(kr.get("best_case_amount")) for kr in k_rows), ZERO)
            r["children_rollup_call"] = r2(sum_call)
            r["children_rollup_commit"] = r2(sum_c)
            r["children_rollup_most_likely"] = r2(sum_ml)
            r["children_rollup_best_case"] = r2(sum_bc)
            if not r.get("has_submission") and r.get("call_source") == "children_rollup":
                _set_node_call(r, sum_call)
            elif r.get("has_submission") or r.get("has_assessment"):
                r["manager_override_delta"] = r2(dec(r.get("submitted_call")) - sum_call) or 0.0

    impacts: list[RollupStepImpact] = []

    # 1. SQL slot replaces node calls for matched nodes
    if rollup_slot is not None:
        slot_by_key: dict[str, tuple[Decimal, str | None]] = {}
        for srow in rollup_slot.rows:
            raw_nid = str(srow.get("node_id") or srow.get("node_key") or "").strip()
            if not raw_nid:
                continue
            nk = raw_nid if raw_nid in row_by_key else key_by_node_id.get(raw_nid, "")
            if not nk or nk not in row_by_key:
                continue
            adj_call = dec_opt(srow.get("adjusted_call"))
            if adj_call is not None and adj_call >= ZERO:
                note = str(srow.get("note") or "").strip() or None
                slot_by_key[nk] = (adj_call, note)

        deltas: list[dict[str, Any]] = []
        for r in sorted(rows, key=lambda x: -int(x.get("layer_depth") or 0)):
            nk = str(r.get("node_key") or "")
            if nk not in slot_by_key:
                continue
            new_call, note = slot_by_key[nk]
            old_call = dec(r.get("submitted_call"))
            if new_call != old_call:
                _set_node_call(r, new_call)
                r["call_source"] = "sql_slot"
                if note:
                    r["rationale"] = f"{r['rationale']} · {note}".strip(" ·") if r.get("rationale") else note
                deltas.append({
                    "node_key": nk,
                    "display_name": str(r.get("display_name") or nk).strip(),
                    "before_call": r2(old_call) or 0.0,
                    "after_call": r2(new_call) or 0.0,
                    "delta_call": r2(new_call - old_call) or 0.0,
                })
        _reconcile_parent_children_sums()
        impacts.append(
            RollupStepImpact(
                source="sql_slot",
                id=rollup_slot.query_ref or "rollup",
                label=rollup_slot.summary,
                deals_affected=len(deltas),
                rollup_deltas=deltas,
            )
        )

    # 2. YAML rules (`haircut_pct` / `bias_adjust`) apply sequentially bottom-up
    for rule in rollup_rules:
        act_name, act_val = parse_rule_action("rollup", rule.adjust)
        val_dec = dec_opt(act_val)
        if val_dec is None:
            continue
        deltas = []
        for r in sorted(rows, key=lambda x: -int(x.get("layer_depth") or 0)):
            nk = str(r.get("node_key") or "")
            node_ctx = {
                **r,
                "node_id": node_id_by_key.get(nk) or nk,
                "display_name": str(r.get("display_name") or nk).strip(),
                "human_call": r.get("submitted_call"),
            }
            if not evaluate_rule_when(rule.when, node_ctx):
                continue
            old_call = dec(r.get("submitted_call"))
            if act_name == "haircut_pct":
                factor = max(ZERO, ONE - (val_dec / HUNDRED))
                new_call = (old_call * factor).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            elif act_name == "bias_adjust":
                # Matches M1 rules.py: signed percentage adjustment (e.g. -5 = -5%, +8 = +8%)
                factor = max(ZERO, ONE + (val_dec / HUNDRED))
                new_call = (old_call * factor).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            else:
                continue
            if new_call != old_call:
                _set_node_call(r, new_call)
                deltas.append({
                    "node_key": nk,
                    "display_name": str(r.get("display_name") or nk).strip(),
                    "before_call": r2(old_call) or 0.0,
                    "after_call": r2(new_call) or 0.0,
                    "delta_call": r2(new_call - old_call) or 0.0,
                })
        _reconcile_parent_children_sums()
        impacts.append(
            RollupStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=len(deltas),
                rollup_deltas=deltas,
            )
        )

    # Refresh per-node gap_to_quota, human_vs_model_rows, and top-level root totals
    hvm_by_key = {str(h.get("node_key") or ""): h for h in hvm_rows}
    for r in rows:
        nk = str(r.get("node_key") or "")
        q = dec(r.get("quota"))
        eff = dec(r.get("submitted_call"))
        r["gap_to_quota"] = r2(eff - q) if q > ZERO else None
        hvm = hvm_by_key.get(nk)
        if hvm is not None:
            hvm["human_call"] = r2(eff)
            mp50 = dec_opt(hvm.get("model_p50"))
            if mp50 is not None:
                vd = eff - mp50
                hvm["variance_dollars"] = r2(vd)
                if mp50 > ZERO:
                    vp = round(float((vd / mp50) * HUNDRED), 1)
                    hvm["variance_pct"] = vp
                    hvm["flag"] = (
                        "optimistic_gap" if vp >= variance_gap_threshold_pct
                        else ("sandbag_gap" if vp <= -variance_gap_threshold_pct else "aligned")
                    )
                else:
                    hvm["variance_pct"] = None
                    hvm["flag"] = "optimistic_gap" if eff > ZERO else "aligned"

    min_depth = min((int(r.get("layer_depth") or 0) for r in rows), default=0)
    root_rows = [r for r in rows if int(r.get("layer_depth") or 0) == min_depth]
    new_headline = sum((dec(r.get("submitted_call")) for r in root_rows), ZERO)
    new_commit = sum((dec(r.get("commit_amount")) for r in root_rows), ZERO)
    new_ml = sum((dec(r.get("most_likely_amount")) for r in root_rows), ZERO)
    new_bc = sum((dec(r.get("best_case_amount")) for r in root_rows), ZERO)
    tot["headline_call"] = r2(new_headline)
    tot["commit_amount"] = r2(new_commit)
    tot["most_likely_amount"] = r2(new_ml)
    tot["best_case_amount"] = r2(new_bc)
    tot_q = dec(tot.get("quota"))
    tot["gap_to_quota"] = r2(new_headline - tot_q) if tot_q > ZERO else None
    tot_mp50 = dec_opt(tot.get("model_p50"))
    if tot_mp50 is not None:
        tot["vs_model_delta"] = r2(new_headline - tot_mp50)
    if tot.get("wow_delta") is not None:
        tot["wow_delta"] = r2(dec(tot["wow_delta"]) + (new_headline - dec(base_headline)))

    return RollupStepResult(
        hierarchy_rows=rows,
        human_vs_model_rows=hvm_rows,
        totals=tot,
        base_human_call=base_headline,
        custom_human_call=float(new_headline.quantize(TWO_DP, rounding=ROUND_HALF_UP)),
        impacts=impacts,
    )


# ---------------------------------------------------------------------------
# Step 5: `win_probability` (Statistical Model Track)
# ---------------------------------------------------------------------------

@dataclass
class WinProbStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    delta_expected_amount: Decimal


@dataclass
class WinProbStepResult:
    probs_by_id: dict[str, Decimal]
    base_probs_by_id: dict[str, Decimal]
    impacts: list[WinProbStepImpact]


def apply_win_probability_step(
    scored_items: Sequence[Mapping[str, Any]],
    *,
    deals_by_id: Mapping[str, Mapping[str, Any]],
    customizations: ForecastCustomizations,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    trace_by_deal: dict[str, list[dict[str, Any]]] | None = None,
) -> WinProbStepResult:
    """Apply Step 5 (`win_probability`): SQL slot replaces baseline prob, then YAML rules stack cleanly.

    Every adjustment is strictly clamped to [0.02, 0.95] (`WIN_PROB_MIN`, `WIN_PROB_MAX`).
    """
    base_probs: dict[str, Decimal] = {}
    cur_probs: dict[str, Decimal] = {}
    amt_by_id: dict[str, Decimal] = {}
    for item in scored_items:
        hid = str(item.get("hubspot_id") or "").strip()
        if not hid:
            continue
        p = clamp_win_probability(dec(item.get("prob"), WIN_PROB_MIN))
        base_probs[hid] = p
        cur_probs[hid] = p
        amt_by_id[hid] = max(ZERO, dec(item.get("amount")))

    wp_slot = customizations.slot_for_step("win_probability")
    wp_rules = customizations.rules_for_step("win_probability")
    if wp_slot is None and not wp_rules:
        return WinProbStepResult(
            probs_by_id=cur_probs,
            base_probs_by_id=base_probs,
            impacts=[],
        )

    trace_map = trace_by_deal if trace_by_deal is not None else {}
    impacts: list[WinProbStepImpact] = []

    # 1. SQL slot replaces baseline win_probability (clamped [0.02, 0.95])
    if wp_slot is not None:
        slot_by_id: dict[str, tuple[Decimal, str | None]] = {}
        for row in wp_slot.rows:
            hid = str(row.get("hubspot_id") or row.get("deal_hubspot_id") or "").strip()
            raw_p = dec_opt(row.get("win_probability"))
            if not hid or raw_p is None:
                continue
            clamped = clamp_win_probability(raw_p)
            reason = str(row.get("reason") or "").strip() or None
            slot_by_id[hid] = (clamped, reason)

        affected = 0
        delta_ev = ZERO
        for item in scored_items:
            hid = str(item.get("hubspot_id") or "").strip()
            if hid not in slot_by_id:
                continue
            new_p, reason = slot_by_id[hid]
            old_p = cur_probs[hid]
            if new_p != old_p:
                affected += 1
                delta_ev += amt_by_id[hid] * (new_p - old_p)
                cur_probs[hid] = new_p
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="win_probability",
                    baseline_value=r4(base_probs[hid]),
                    baseline_label="Base model",
                    source="sql_slot",
                    label=reason or wp_slot.summary,
                    before=r4(old_p),
                    after=r4(new_p),
                )
        impacts.append(
            WinProbStepImpact(
                source="sql_slot",
                id=wp_slot.query_ref or "win_probability",
                label=wp_slot.summary,
                deals_affected=affected,
                delta_expected_amount=delta_ev,
            )
        )

    # 2. YAML rules (`multiply`, `add`, `set`, `clamp`) stack sequentially on top!
    for rule in wp_rules:
        act_name, act_val = parse_rule_action("win_probability", rule.adjust)
        affected = 0
        delta_ev = ZERO
        for item in scored_items:
            hid = str(item.get("hubspot_id") or "").strip()
            if not hid:
                continue
            old_p = cur_probs[hid]
            raw_deal = deals_by_id.get(hid) or item
            ctx = build_deal_rule_context(
                raw_deal,
                companies_by_id=companies_by_id,
                slip_count=int(item.get("slip_count") or 0),
                days_in_stage=item.get("days_in_stage"),
                past_due=bool(item.get("past_due")),
                is_stalled=bool(item.get("is_stalled")),
                amount_override=amt_by_id[hid],
                win_probability=old_p,
            )
            if not evaluate_rule_when(rule.when, ctx):
                continue
            if act_name == "multiply":
                mult = dec_opt(act_val)
                if mult is None or mult < ZERO:
                    continue
                new_p = clamp_win_probability(old_p * mult)
            elif act_name == "add":
                delta = dec_opt(act_val)
                if delta is None:
                    continue
                new_p = clamp_win_probability(old_p + delta)
            elif act_name == "set":
                target = dec_opt(act_val)
                if target is None:
                    continue
                new_p = clamp_win_probability(target)
            elif act_name == "clamp":
                lo_v, hi_v = WIN_PROB_MIN, WIN_PROB_MAX
                if isinstance(act_val, Sequence) and not isinstance(act_val, (str, bytes)) and len(act_val) == 2:
                    lo_v = dec(act_val[0], WIN_PROB_MIN)
                    hi_v = dec(act_val[1], WIN_PROB_MAX)
                elif isinstance(act_val, Mapping):
                    lo_v = dec(act_val.get("min"), WIN_PROB_MIN)
                    hi_v = dec(act_val.get("max"), WIN_PROB_MAX)
                new_p = clamp_win_probability(old_p, lo=lo_v, hi=hi_v)
            else:
                continue

            if new_p != old_p:
                affected += 1
                delta_ev += amt_by_id[hid] * (new_p - old_p)
                cur_probs[hid] = new_p
                append_step_trace(
                    trace_map,
                    hubspot_id=hid,
                    step="win_probability",
                    baseline_value=r4(base_probs[hid]),
                    baseline_label="Base model",
                    source="rule",
                    rule_id=rule.id,
                    label=rule.label,
                    before=r4(old_p),
                    after=r4(new_p),
                )
        impacts.append(
            WinProbStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=affected,
                delta_expected_amount=delta_ev,
            )
        )

    return WinProbStepResult(
        probs_by_id=cur_probs,
        base_probs_by_id=base_probs,
        impacts=impacts,
    )


# ---------------------------------------------------------------------------
# Step 6: `create_and_close` (Statistical Model Track)
# ---------------------------------------------------------------------------

@dataclass
class CreateCloseStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    delta_expected_amount: Decimal


@dataclass
class CreateCloseStepResult:
    base_cc_est: Decimal
    final_cc_est: Decimal
    note: str
    slot_quantiles: dict[str, float | None] | None
    impacts: list[CreateCloseStepImpact]


def apply_create_and_close_step(
    base_cc_est: float | Decimal,
    *,
    base_note: str,
    period_key: str,
    context: Mapping[str, Any],
    customizations: ForecastCustomizations,
) -> CreateCloseStepResult:
    """Apply Step 6 (`create_and_close`): SQL slot replaces baseline yield, then YAML `multiply`/`set`/`disable`."""
    base_dec = max(ZERO, dec(base_cc_est)).quantize(TWO_DP, rounding=ROUND_HALF_UP)
    cur = base_dec
    note = base_note
    slot_quantiles: dict[str, float | None] | None = None
    impacts: list[CreateCloseStepImpact] = []

    cc_slot = customizations.slot_for_step("create_and_close")
    cc_rules = customizations.rules_for_step("create_and_close")
    if cc_slot is None and not cc_rules:
        return CreateCloseStepResult(
            base_cc_est=base_dec,
            final_cc_est=cur,
            note=note,
            slot_quantiles=None,
            impacts=[],
        )

    # 1. SQL slot `(period_key, expected_amount, p10?, p50?, p90?)`
    if cc_slot is not None:
        target_norm = str(period_key or "").strip().lower()
        matched_row: Mapping[str, Any] | None = None
        for row in cc_slot.rows:
            pk = str(row.get("period_key") or "").strip().lower()
            if pk == target_norm:
                matched_row = row
                break
        if matched_row is None:
            for row in cc_slot.rows:
                pk = str(row.get("period_key") or "").strip().lower()
                if pk in {"*", "all", "default", ""}:
                    matched_row = row
                    break
        delta_ev = ZERO
        if matched_row is not None:
            exp_val = dec_opt(matched_row.get("expected_amount"))
            if exp_val is not None and exp_val >= ZERO:
                new_cc = exp_val.quantize(TWO_DP, rounding=ROUND_HALF_UP)
                delta_ev = new_cc - cur
                cur = new_cc
                note = f"SQL slot override ({cc_slot.summary})."
                if any(matched_row.get(k) is not None for k in ("p10", "p50", "p90")):
                    slot_quantiles = {
                        "p10": r2(dec_opt(matched_row.get("p10"))),
                        "p50": r2(dec_opt(matched_row.get("p50"))),
                        "p90": r2(dec_opt(matched_row.get("p90"))),
                    }
        impacts.append(
            CreateCloseStepImpact(
                source="sql_slot",
                id=cc_slot.query_ref or "create_and_close",
                label=cc_slot.summary,
                delta_expected_amount=delta_ev,
            )
        )

    # 2. YAML rules (`multiply`, `set`, `disable`)
    for rule in cc_rules:
        act_name, act_val = parse_rule_action("create_and_close", rule.adjust)
        rule_ctx = {
            **context,
            "period": period_key,
            "fiscal_period": period_key,
            "period_key": period_key,
            "base_create_and_close": float(base_dec),
            "create_and_close": float(cur),
        }
        delta_ev = ZERO
        if evaluate_rule_when(rule.when, rule_ctx):
            old = cur
            if act_name == "disable" and act_val is not False:
                cur = ZERO
                note = f"Disabled by rule '{rule.label}'."
            elif act_name == "multiply":
                mult = dec_opt(act_val)
                if mult is not None and mult >= ZERO:
                    cur = (old * mult).quantize(TWO_DP, rounding=ROUND_HALF_UP)
                    note = f"{note} · Rule '{rule.label}'."
            elif act_name == "set":
                val = dec_opt(act_val)
                if val is not None and val >= ZERO:
                    cur = val.quantize(TWO_DP, rounding=ROUND_HALF_UP)
                    note = f"Set by rule '{rule.label}'."
            delta_ev = cur - old
        impacts.append(
            CreateCloseStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                delta_expected_amount=delta_ev,
            )
        )

    return CreateCloseStepResult(
        base_cc_est=base_dec,
        final_cc_est=cur,
        note=note,
        slot_quantiles=slot_quantiles,
        impacts=impacts,
    )


# ---------------------------------------------------------------------------
# Step 7: `risk_flags` (Call Inspection Layer — alerts only, NEVER alters dollars)
# ---------------------------------------------------------------------------

@dataclass
class RiskFlagStepImpact:
    source: str  # "sql_slot" | "rule"
    id: str
    label: str
    deals_affected: int
    flags_added: int


@dataclass
class RiskFlagsStepResult:
    custom_plays: list[dict[str, Any]]
    custom_play_deals: list[dict[str, Any]]
    flags_by_deal: dict[str, list[dict[str, Any]]]
    impacts: list[RiskFlagStepImpact]


def _slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return cleaned[:48] or "custom"


def apply_risk_flags_step(
    open_deals: Sequence[Mapping[str, Any]],
    *,
    customizations: ForecastCustomizations,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    history_signals: Any = None,
    as_of_date: date | None = None,
    owner_labels: Mapping[str, str] | None = None,
    row_scope: Mapping[str, Any] | None = None,
    probs_by_id: Mapping[str, Decimal] | None = None,
    categories_by_id: Mapping[str, str] | None = None,
) -> RiskFlagsStepResult:
    """Apply Step 7 (`risk_flags`): alerts only — NEVER alters amounts, probabilities, or P50."""
    rf_slot = customizations.slot_for_step("risk_flags")
    rf_rules = customizations.rules_for_step("risk_flags")
    if rf_slot is None and not rf_rules:
        return RiskFlagsStepResult(custom_plays=[], custom_play_deals=[], flags_by_deal={}, impacts=[])

    deals_by_id = {str(d.get("hubspot_id") or "").strip(): d for d in open_deals if str(d.get("hubspot_id") or "").strip()}
    owners_map = owner_labels or {}
    slip_map = getattr(history_signals, "slip_counts", {}) or {}
    dwell_map = getattr(history_signals, "days_in_stage", {}) or {}

    custom_plays: list[dict[str, Any]] = []
    custom_play_deals: list[dict[str, Any]] = []
    flags_by_deal: dict[str, list[dict[str, Any]]] = {}
    impacts: list[RiskFlagStepImpact] = []

    def _owner_for(d: Mapping[str, Any]) -> tuple[str, str]:
        em = str(d.get("owner_email") or "").strip().lower()
        name = str(d.get("owner_name") or owners_map.get(em, "") or em or "Unassigned")
        return em, name

    # 1. SQL slot `(hubspot_id, category, severity, title, detail)` (new unified contract;
    #    legacy `custom_play_queries` rows with `play_key`/`recommended_action` are merged by `_signals.py`)
    native_slot_rows = [
        r for r in (rf_slot.rows if rf_slot is not None else ())
        if not (rf_slot is not None and rf_slot.legacy_play_batches and ("play_key" in r or "play_id" in r) and "title" not in r)
    ]
    if rf_slot is not None and native_slot_rows:
        slot_deals_seen: set[str] = set()
        slot_flags = 0
        safe_slot_ref = (rf_slot.query_ref if customizations.is_owner else None) or "risk_flags"
        for idx, row in enumerate(native_slot_rows):
            hid = str(row.get("hubspot_id") or row.get("deal_hubspot_id") or "").strip()
            if not hid or hid not in deals_by_id:
                continue
            d = deals_by_id[hid]
            raw_cat = str(row.get("category") or "de_risk").strip().lower()
            play_cat = raw_cat if raw_cat in VALID_RISK_CATEGORIES else "de_risk"
            sev = str(row.get("severity") or "medium").strip().lower()
            if sev not in VALID_RISK_SEVERITIES:
                sev = "medium"
            title = str(row.get("title") or row.get("headline") or f"Custom risk flag ({safe_slot_ref})").strip()[:300]
            detail = str(row.get("detail") or row.get("message") or title).strip()[:500]
            em, oname = _owner_for(d)
            amt = dec(d.get("amount"))
            cd = to_date(d.get("closedate"))
            pid = f"slot_flag:{_slug(safe_slot_ref)}:{_slug(hid)}:{idx}"

            flags_by_deal.setdefault(hid, []).append({
                "source": "sql_slot",
                "rule_id": None,
                "category": raw_cat or "de_risk",
                "severity": sev,
                "title": title,
                "detail": detail,
            })
            slot_deals_seen.add(hid)
            slot_flags += 1
            custom_plays.append({
                "play_id": pid,
                "play_type": f"slot_risk_flag:{safe_slot_ref}",
                "category": play_cat,
                "severity": sev,
                "backing_type": "deal_backed",
                "dollar_impact": r2(amt) or 0.0,
                "deal_count": 1,
                "owner_scope": em or "team",
                "owner_name": oname,
                "headline": title,
                "recommended_action": detail,
                "inspection_question": f"Review custom flag on {d.get('dealname') or hid}: {title}",
                "evidence_summary": detail,
            })
            custom_play_deals.append({
                "play_id": pid,
                "play_type": f"slot_risk_flag:{safe_slot_ref}",
                "category": play_cat,
                "hubspot_id": hid,
                "dealname": str(d.get("dealname") or hid),
                "owner_name": oname,
                "owner_email": em,
                "dealstage": str(d.get("dealstage") or "Open"),
                "amount": r2(amt) or 0.0,
                "close_date": cd.isoformat() if cd else None,
                "signal_detail": detail,
            })
        impacts.append(
            RiskFlagStepImpact(
                source="sql_slot",
                id=rf_slot.query_ref or "risk_flags",
                label=rf_slot.summary,
                deals_affected=len(slot_deals_seen),
                flags_added=slot_flags,
            )
        )
    elif rf_slot is not None and rf_slot.legacy_play_batches:
        # Legacy custom_play_queries are merged inside _signals.py; still record slot attribution cleanly
        total_rows = sum(len(b[1]) for b in rf_slot.legacy_play_batches)
        affected_hids = {
            str(r.get("hubspot_id") or "").strip()
            for _, rows in rf_slot.legacy_play_batches
            for r in rows
            if str(r.get("hubspot_id") or "").strip()
        }
        impacts.append(
            RiskFlagStepImpact(
                source="sql_slot",
                id=rf_slot.query_ref or "risk_flags",
                label=rf_slot.summary,
                deals_affected=len(affected_hids) or total_rows,
                flags_added=total_rows,
            )
        )

    # 2. YAML `risk_flags` rules (`flag: {severity, category, message}`)
    for rule in rf_rules:
        act_name, act_val = parse_rule_action("risk_flags", rule.adjust)
        if act_name != "flag":
            continue
        spec = act_val if isinstance(act_val, Mapping) else {"message": str(act_val)}
        sev = str(spec.get("severity") or "medium").strip().lower()
        if sev not in VALID_RISK_SEVERITIES:
            sev = "medium"
        raw_cat = str(spec.get("category") or "de_risk").strip().lower()
        play_cat = raw_cat if raw_cat in VALID_RISK_CATEGORIES else "de_risk"
        msg = str(spec.get("message") or spec.get("detail") or rule.reason or rule.label).strip()[:500]
        title = str(spec.get("title") or rule.label).strip()[:300]

        matched_deals: list[Mapping[str, Any]] = []
        for d in open_deals:
            hid = str(d.get("hubspot_id") or "").strip()
            if not hid:
                continue
            cd = to_date(d.get("closedate"))
            ctx = build_deal_rule_context(
                d,
                companies_by_id=companies_by_id,
                slip_count=int(slip_map.get(hid, 0)),
                days_in_stage=dwell_map.get(hid),
                past_due=bool(cd is not None and as_of_date is not None and cd < as_of_date),
                forecast_category_override=(categories_by_id or {}).get(hid),
                win_probability=(probs_by_id or {}).get(hid),
            )
            if not evaluate_rule_when(rule.when, ctx):
                continue
            matched_deals.append(d)
            flags_by_deal.setdefault(hid, []).append({
                "source": "rule",
                "rule_id": rule.id,
                "category": raw_cat or "de_risk",
                "severity": sev,
                "title": title,
                "detail": msg,
            })

        if matched_deals:
            total_amt = sum((dec(d.get("amount")) for d in matched_deals), ZERO)
            owners = sorted({_owner_for(d)[0] for d in matched_deals if _owner_for(d)[0]})
            owner_scope = owners[0] if len(owners) == 1 else "team"
            owner_name = owners_map.get(owner_scope, owner_scope) if owner_scope != "team" else "Team"
            pid = f"rule_flag:{_slug(rule.id)}"
            custom_plays.append({
                "play_id": pid,
                "play_type": f"rule_risk_flag:{rule.id}",
                "category": play_cat,
                "severity": sev,
                "backing_type": "deal_backed",
                "dollar_impact": r2(total_amt) or 0.0,
                "deal_count": len(matched_deals),
                "owner_scope": owner_scope,
                "owner_name": owner_name,
                "headline": f"{title} ({len(matched_deals)} deal{'s' if len(matched_deals) != 1 else ''})",
                "recommended_action": msg,
                "inspection_question": f"Rule '{rule.label}' flagged {len(matched_deals)} deal(s): {msg}",
                "evidence_summary": msg,
            })
            for d in matched_deals:
                hid = str(d.get("hubspot_id") or "").strip()
                em, oname = _owner_for(d)
                cd = to_date(d.get("closedate"))
                custom_play_deals.append({
                    "play_id": pid,
                    "play_type": f"rule_risk_flag:{rule.id}",
                    "category": play_cat,
                    "hubspot_id": hid,
                    "dealname": str(d.get("dealname") or hid),
                    "owner_name": oname,
                    "owner_email": em,
                    "dealstage": str(d.get("dealstage") or "Open"),
                    "amount": r2(dec(d.get("amount"))) or 0.0,
                    "close_date": cd.isoformat() if cd else None,
                    "signal_detail": msg,
                })

        impacts.append(
            RiskFlagStepImpact(
                source="rule",
                id=rule.id,
                label=rule.label,
                deals_affected=len(matched_deals),
                flags_added=len(matched_deals),
            )
        )

    return RiskFlagsStepResult(
        custom_plays=custom_plays,
        custom_play_deals=custom_play_deals,
        flags_by_deal=flags_by_deal,
        impacts=impacts,
    )


# ---------------------------------------------------------------------------
# Diagnostics Payload Builders (Locked M2 Contract for @ui-m2 & package_runs)
# ---------------------------------------------------------------------------

def build_customization_diagnostics(
    *,
    customizations: ForecastCustomizations,
    waterfall_items: Sequence[Mapping[str, Any]],
    base_landing: Mapping[str, Any] | None,
    final_landing: Mapping[str, Any] | None,
    base_human_call: float | None = None,
    custom_human_call: float | None = None,
    sym: str = "$",
) -> dict[str, Any]:
    """Assemble `rule_impacts`, `base_comparison`, Viewer-safe `active_rules_summary`, and `overrides_rulebook`."""
    b_land = base_landing or {}
    f_land = final_landing or {}

    base_p50 = r2(dec_opt(b_land.get("p50")))
    final_p50 = r2(dec_opt(f_land.get("p50")))
    p50_delta = r2(dec(final_p50) - dec(base_p50)) if (base_p50 is not None and final_p50 is not None) else None

    base_med = r2(dec_opt(b_land.get("median")))
    final_med = r2(dec_opt(f_land.get("median")))
    med_delta = r2(dec(final_med) - dec(base_med)) if (base_med is not None and final_med is not None) else None

    base_p10 = r2(dec_opt(b_land.get("p10")))
    final_p10 = r2(dec_opt(f_land.get("p10")))
    base_p90 = r2(dec_opt(b_land.get("p90")))
    final_p90 = r2(dec_opt(f_land.get("p90")))

    base_comp_p50 = r2(dec_opt(b_land.get("composite_p50")))
    final_comp_p50 = r2(dec_opt(f_land.get("composite_p50")))
    comp_p50_delta = (
        r2(dec(final_comp_p50) - dec(base_comp_p50))
        if (base_comp_p50 is not None and final_comp_p50 is not None)
        else None
    )

    base_ev = base_comp_p50 if base_comp_p50 is not None else base_p50
    final_ev = final_comp_p50 if final_comp_p50 is not None else final_p50
    total_delta_ev = (
        r2(dec(final_ev) - dec(base_ev))
        if (base_ev is not None and final_ev is not None)
        else None
    )

    ordered_items: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(waterfall_items, start=1):
        step_s = str(raw_item.get("step") or "")
        src_s = str(raw_item.get("source") or "rule")
        raw_id = str(raw_item.get("id") or "")
        # Never leak SQL query_ref identifiers to non-owner Viewers in rule_impacts!
        safe_id = step_s if (src_s == "sql_slot" and not customizations.is_owner) else raw_id
        ordered_items.append({
            "order": idx,
            "step": step_s,
            "source": src_s,
            "id": safe_id,
            "label": str(raw_item.get("label") or ""),
            "deals_affected": int(raw_item.get("deals_affected") or 0),
            "delta_expected_amount": r2(dec_opt(raw_item.get("delta_expected_amount"))),
            "delta_open_pipeline": r2(dec_opt(raw_item.get("delta_open_pipeline"))),
            "category_shifts": raw_item.get("category_shifts"),
            "rollup_deltas": raw_item.get("rollup_deltas"),
            "flags_added": int(raw_item.get("flags_added") or 0),
        })

    rule_impacts = {
        "base_expected_amount": base_ev,
        "final_expected_amount": final_ev,
        "total_delta_expected_amount": total_delta_ev,
        "base_p50": base_p50,
        "final_p50": final_p50,
        "p50_delta": p50_delta,
        "base_median": base_med,
        "final_median": final_med,
        "median_delta": med_delta,
        "base_p10": base_p10,
        "final_p10": final_p10,
        "base_p90": base_p90,
        "final_p90": final_p90,
        "base_composite_p50": base_comp_p50,
        "final_composite_p50": final_comp_p50,
        "composite_p50_delta": comp_p50_delta,
        "items": ordered_items,
    }

    human_delta = (
        r2(dec(custom_human_call) - dec(base_human_call))
        if (base_human_call is not None and custom_human_call is not None)
        else None
    )
    has_cust = customizations.has_customizations
    base_comparison = {
        "has_customizations": has_cust,
        "active_rule_count": len(customizations.rules),
        "active_slot_count": len(customizations.slots),
        "base_p50": base_p50,
        "custom_p50": final_p50,
        "delta_vs_base": p50_delta,
        "base_composite_p50": base_comp_p50,
        "custom_composite_p50": final_comp_p50,
        "composite_delta_vs_base": comp_p50_delta,
        "base_median": base_med,
        "custom_median": final_med,
        "median_delta_vs_base": med_delta,
        "base_p10": base_p10,
        "custom_p10": final_p10,
        "base_p90": base_p90,
        "custom_p90": final_p90,
        "base_human_call": r2(base_human_call) if base_human_call is not None else None,
        "custom_human_call": r2(custom_human_call) if custom_human_call is not None else None,
        "human_call_delta_vs_base": human_delta,
    }

    # Index waterfall impacts by (source, step, id) and (source, step) for active_rules_summary
    item_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    slot_item_by_step: dict[str, dict[str, Any]] = {}
    for it in ordered_items:
        item_by_key[(it["source"], it["step"], it["id"])] = it
        if it["source"] == "sql_slot":
            slot_item_by_step[it["step"]] = it

    def _impact_text(step: str, it: Mapping[str, Any] | None) -> str:
        if not it:
            return "No deals affected"
        affected = int(it.get("deals_affected") or 0)
        if step == "forecast_category" and isinstance(it.get("category_shifts"), Mapping):
            cs = it["category_shifts"]
            n_sh = int(cs.get("deals_shifted") or 0)
            dol = float(cs.get("dollars_shifted") or 0.0)
            if n_sh == 0:
                return "0 deals shifted"
            return f"{n_sh} deal{'s' if n_sh != 1 else ''} shifted ({fmt_delta_money(dol, sym).lstrip('+')})"
        if step == "rollup" and isinstance(it.get("rollup_deltas"), list):
            rds = it["rollup_deltas"]
            if not rds:
                return "0 nodes adjusted"
            tot_d = sum((dec(x.get("delta_call")) for x in rds), ZERO)
            return f"{fmt_delta_money(tot_d, sym)} across {len(rds)} node{'s' if len(rds) != 1 else ''}"
        if step == "risk_flags":
            fl = int(it.get("flags_added") or 0)
            return f"{fl} alert{'s' if fl != 1 else ''} flagged ({affected} deal{'s' if affected != 1 else ''})"
        d_ev = it.get("delta_expected_amount")
        if d_ev is not None:
            if step == "create_and_close":
                return f"{fmt_delta_money(d_ev, sym)} expected"
            return f"{fmt_delta_money(d_ev, sym)} expected ({affected} deal{'s' if affected != 1 else ''})"
        return f"{affected} deal{'s' if affected != 1 else ''} affected"

    summary_rules: list[dict[str, Any]] = []
    for r in customizations.rules:
        it = item_by_key.get(("rule", r.step, r.id))
        summary_rules.append({
            "id": r.id,
            "label": r.label,
            "step": r.step,
            "source": r.source,
            "reason": r.reason,
            "owner": r.owner,
            "review_by": r.review_by,
            "review_overdue": r.review_overdue,
            "deals_affected": int(it["deals_affected"]) if it else 0,
            "delta_expected_amount": it["delta_expected_amount"] if it else None,
            "impact_summary": _impact_text(r.step, it),
            "category_shifts": it.get("category_shifts") if it else None,
            "rollup_deltas": it.get("rollup_deltas") if it else None,
            "flags_added": int(it["flags_added"]) if it else 0,
        })

    summary_slots: list[dict[str, Any]] = []
    for step_name in SALES_FORECAST_STEPS:
        slot = customizations.slots.get(step_name)
        if slot is None:
            continue
        it = slot_item_by_step.get(step_name) or item_by_key.get(("sql_slot", step_name, slot.query_ref or step_name))
        entry: dict[str, Any] = {
            "slot_name": slot.slot_name,
            "step": slot.step,
            "summary": slot.summary,
            "deals_affected": int(it["deals_affected"]) if it else len(slot.rows),
            "delta_expected_amount": it["delta_expected_amount"] if it else None,
            "impact_summary": _impact_text(step_name, it),
            "supports_point_in_time": slot.supports_point_in_time,
        }
        # STRICT SECURITY INVARIANT: Raw SQL / query_ref ONLY for workspace Owners (NEVER Viewers!).
        if customizations.is_owner:
            if slot.query_ref:
                entry["query_ref"] = slot.query_ref
            if slot.sql:
                cleaned_sql = " ".join(slot.sql.split())
                entry["sql_preview"] = cleaned_sql[:240] + ("…" if len(cleaned_sql) > 240 else "")
        summary_slots.append(entry)

    active_rules_summary = {
        "has_customizations": has_cust,
        "rules": summary_rules,
        "slots": summary_slots,
    }

    return {
        "rule_impacts": rule_impacts,
        "base_comparison": base_comparison,
        "active_rules_summary": active_rules_summary,
        "overrides_rulebook": dict(customizations.overrides_rulebook),
    }


# ---------------------------------------------------------------------------
# Honest Bitemporal Backtest Helpers (FR-PKG-503..506)
# ---------------------------------------------------------------------------

def extract_when_fields(when: Mapping[str, Any] | None) -> set[str]:
    """Recursively collect every deal/attribute field referenced in a YAML `when` tree."""
    if not isinstance(when, Mapping):
        return set()
    fields: set[str] = set()
    if "all" in when and isinstance(when["all"], Sequence) and not isinstance(when["all"], (str, bytes)):
        for sub in when["all"]:
            fields |= extract_when_fields(sub)
        return fields
    if "any" in when and isinstance(when["any"], Sequence) and not isinstance(when["any"], (str, bytes)):
        for sub in when["any"]:
            fields |= extract_when_fields(sub)
        return fields
    if "field" in when and isinstance(when["field"], str) and when["field"].strip():
        fields.add(when["field"].strip())
        return fields
    for k in when:
        if k not in {"all", "any", "op", "value"}:
            fields.add(str(k).strip())
    return fields


@dataclass(frozen=True)
class RuleFieldClassification:
    bitemporal_fields: tuple[str, ...]
    static_fields: tuple[str, ...]
    un_snapshotted_fields: tuple[str, ...]

    @property
    def uses_static_deal_attributes(self) -> bool:
        return bool(self.static_fields)

    @property
    def approximate_field_not_snapshotted(self) -> bool:
        return bool(self.un_snapshotted_fields)


def classify_rule_fields_for_backtest(
    rules: Sequence[NormalizedRule],
    *,
    steps: frozenset[str] = STATISTICAL_STEPS,
) -> RuleFieldClassification:
    """Three-tier rule field classification for honest bitemporal backtesting (FR-PKG-503..505)."""
    bitemp: set[str] = set()
    static: set[str] = set()
    unsnap: set[str] = set()

    for rule in rules:
        if rule.step not in steps:
            continue
        for raw_field in extract_when_fields(rule.when):
            norm = raw_field.strip().lower()
            if not norm:
                continue
            if norm in BITEMPORAL_SNAPSHOTTED_FIELDS:
                bitemp.add(raw_field)
            elif norm in STATIC_CREATION_AND_FIRMOGRAPHIC_FIELDS or norm.startswith("companies."):
                static.add(raw_field)
            else:
                unsnap.add(raw_field)

    return RuleFieldClassification(
        bitemporal_fields=tuple(sorted(bitemp)),
        static_fields=tuple(sorted(static)),
        un_snapshotted_fields=tuple(sorted(unsnap)),
    )


@dataclass(frozen=True)
class SlotBacktestAudit:
    live_sql_slots: tuple[str, ...]
    point_in_time_sql_slots: tuple[str, ...]
    blocked: bool
    explanation: str | None
    suggested_prompt: str | None


_FROM_VIEW_RE = re.compile(r"\b(?:forkops_query\.)?(v_[a-z0-9_]+)\b", re.IGNORECASE)


def _extract_referenced_views(sql_text: str) -> tuple[str, ...]:
    """Extract referenced `forkops_query.v_*` views via core SQL AST validator (with safe regex fallback)."""
    try:
        validated = validate_sql(sql_text)
        return tuple(v.lower() for v in validated.views)
    except SQLValidationError:
        # Handle v_deals_as_of before SQL migration registers it in CANONICAL_VIEW_COLUMNS
        return tuple(dict.fromkeys(m.group(1).lower() for m in _FROM_VIEW_RE.finditer(sql_text)))
    except Exception:
        return tuple(dict.fromkeys(m.group(1).lower() for m in _FROM_VIEW_RE.finditer(sql_text)))


def audit_sql_slots_for_backtest(
    customizations: ForecastCustomizations,
    *,
    steps: frozenset[str] = STATISTICAL_STEPS,
) -> SlotBacktestAudit:
    """AST gate checking whether statistical SQL slots use bitemporal views or live `v_deals` (FR-PKG-506)."""
    live_slots: list[str] = []
    pit_slots: list[str] = []

    for step_name in sorted(steps):
        slot = customizations.slots.get(step_name)
        if slot is None:
            continue
        if slot.views_referenced:
            views = slot.views_referenced
            has_live = any(v in LIVE_ONLY_SQL_VIEWS for v in views)
            has_pit = any(v in POINT_IN_TIME_SQL_VIEWS for v in views)
            if has_live:
                live_slots.append(step_name)
            elif has_pit or slot.supports_point_in_time:
                pit_slots.append(step_name)
            else:
                live_slots.append(step_name)
        elif slot.sql:
            views = _extract_referenced_views(slot.sql)
            has_live = any(v in LIVE_ONLY_SQL_VIEWS for v in views)
            has_pit = any(v in POINT_IN_TIME_SQL_VIEWS for v in views)
            if has_live:
                live_slots.append(step_name)
            elif has_pit or slot.supports_point_in_time:
                pit_slots.append(step_name)
            else:
                live_slots.append(step_name)
        else:
            # When only pre-executed rows were provided (no SQL text), honor explicit supports_point_in_time flag
            if not slot.supports_point_in_time:
                live_slots.append(step_name)
            elif not slot.is_legacy:
                pit_slots.append(step_name)

    if live_slots:
        slots_str = ", ".join(live_slots)
        return SlotBacktestAudit(
            live_sql_slots=tuple(live_slots),
            point_in_time_sql_slots=tuple(pit_slots),
            blocked=True,
            explanation=(
                f"Historical backtesting is unavailable because SQL slot(s) ({slots_str}) query live "
                "`forkops_query.v_deals` instead of point-in-time `forkops_query.v_deals_as_of` "
                "(preventing look-ahead leakage into prior quarters)."
            ),
            suggested_prompt=(
                f"Rewrite my {slots_str} SQL slot query to read from `forkops_query.v_deals_as_of` "
                "instead of `forkops_query.v_deals` so ForkOps can backtest historical quarters cleanly."
            ),
        )

    return SlotBacktestAudit(
        live_sql_slots=(),
        point_in_time_sql_slots=tuple(pit_slots),
        blocked=False,
        explanation=None,
        suggested_prompt=None,
    )
