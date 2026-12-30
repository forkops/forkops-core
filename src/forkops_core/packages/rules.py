"""Bounded pure-Decimal declarative YAML rules validator, evaluator, trace & EV waterfall helpers.

Shared uniformly by PackageV2 packages (`rules.yaml` / `spec.rules`) and the Workspace
Rulebook (`shared_rules`). Deliberately bounded so declarative rules never grow into a
Turing-complete DSL — complex multi-row, window, or cross-field calculations must use
governed read-only SQL queries bound to package steps via `slots:`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import yaml

from forkops_core.packages.errors import CompileError, PackageError

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

ALLOWED_CONDITION_OPS: frozenset[str] = frozenset({
    "eq",
    "neq",
    "in",
    "not_in",
    "gt",
    "gte",
    "lt",
    "lte",
    "is_null",
    "not_null",
    "contains",
})
UNARY_CONDITION_OPS: frozenset[str] = frozenset({"is_null", "not_null"})
ORDERING_CONDITION_OPS: frozenset[str] = frozenset({"gt", "gte", "lt", "lte"})
SET_CONDITION_OPS: frozenset[str] = frozenset({"in", "not_in"})
ALLOWED_COMBINATORS: frozenset[str] = frozenset({"all", "any"})

MAX_CONDITION_DEPTH = 2
MAX_RULES_PER_PACKAGE = 64
MAX_IN_LIST_ITEMS = 100
MAX_LABEL_CHARS = 128
MAX_REASON_CHARS = 500
MAX_MESSAGE_CHARS = 300

RULE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}\Z", re.ASCII)
STEP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z", re.ASCII)
FIELD_PATH_RE = re.compile(
    r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}(?:\.[a-zA-Z_][a-zA-Z0-9_]{0,63}){0,2}\Z",
    re.ASCII,
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+\Z")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z", re.ASCII)
_SUBQUERY_RE = re.compile(r"\bselect\b.*\bfrom\b", re.IGNORECASE | re.DOTALL)
_TEMPLATE_EXPR_RE = re.compile(r"\{\{.*?\}\}|\$\{.*?\}")
_VAR_REF_RE = re.compile(r"^\$[a-zA-Z_][a-zA-Z0-9_.]*\Z")
_FORMULA_STR_RE = re.compile(r"^=\s*[a-zA-Z_(]")
_ARITH_EXPR_RE = re.compile(r"[+\-*/()]|(?:\b(?:sum|avg|count|min|max)\s*\()", re.IGNORECASE)

VALID_FORECAST_CATEGORIES: tuple[str, ...] = (
    "commit",
    "most_likely",
    "best_case",
    "pipeline",
    "omitted",
)
VALID_FORECAST_CATEGORY_SET: frozenset[str] = frozenset(VALID_FORECAST_CATEGORIES)
CATEGORY_RANK: dict[str, int] = {cat: idx for idx, cat in enumerate(VALID_FORECAST_CATEGORIES)}

VALID_FLAG_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low"})
VALID_FLAG_CATEGORIES: frozenset[str] = frozenset({
    "close_now",
    "de_risk",
    "pipe_gen",
    "coach",
    "accelerate",
    "hygiene",
    "risk",
})

REQUIRED_RULE_FIELDS: frozenset[str] = frozenset({
    "id",
    "label",
    "step",
    "when",
    "adjust",
    "reason",
    "owner",
})
OPTIONAL_RULE_FIELDS: frozenset[str] = frozenset({"enabled", "review_by"})
ALLOWED_RULE_FIELDS: frozenset[str] = REQUIRED_RULE_FIELDS | OPTIONAL_RULE_FIELDS

# Anti-bloat forbidden constructs — explicitly rejected with an error pointing to `slots:`.
FORBIDDEN_BLOAT_KEYS: frozenset[str] = frozenset({
    # Loops / iteration
    "for", "foreach", "while", "loop", "map", "reduce", "filter", "iterate",
    # Variables / local bindings
    "var", "vars", "let", "const", "assign", "set_var", "define", "bindings",
    # Cross-row aggregations / windowing
    "aggregate", "agg", "group_by", "having", "sum", "avg", "mean", "count",
    "min", "max", "window", "over", "partition_by",
    # Arbitrary arithmetic / subqueries / scripting
    "expr", "expression", "formula", "calc", "eval", "exec", "script", "code",
    "python", "js", "javascript", "sql", "query", "subquery", "lambda", "fn", "function",
})

ALL_KNOWN_ACTIONS: frozenset[str] = frozenset({
    "include",
    "exclude",
    "multiply",
    "add",
    "set",
    "cap",
    "floor",
    "clamp",
    "set_category",
    "downgrade_to",
    "haircut_pct",
    "bias_adjust",
    "disable",
    "flag",
})

_SLOTS_HINT = (
    "Declarative YAML rules are intentionally bounded; move complex multi-level logic, "
    "loops, variables, cross-row aggregations, inter-field arithmetic, or subqueries "
    "into a governed read-only SQL query bound via `slots:`."
)


class RuleValidationError(PackageError):
    """Raised when a declarative YAML rule violates schema, bounds, or anti-bloat guards."""


@dataclass(frozen=True)
class StepContract:
    """Typed contract for a single customizable calculation step on a BaseEngine."""

    name: str
    allowed_actions: frozenset[str]
    value_type: str = "decimal"  # "boolean"|"decimal"|"category"|"probability"|"rollup"|"flags"
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    description: str = ""


@dataclass(frozen=True)
class StepRuleResult:
    """Deterministic result of evaluating all enabled rules on a single step for one record."""

    step: str
    initial_value: Any
    final_value: Any
    changed: bool
    matched_rule_ids: tuple[str, ...]
    traces: tuple[dict[str, Any], ...]
    flags: tuple[dict[str, Any], ...] = ()


SALES_ANALYTICS_STEP_CONTRACTS: dict[str, StepContract] = {
    "scope": StepContract(
        name="scope",
        allowed_actions=frozenset({"include", "exclude"}),
        value_type="boolean",
        description="Deal inclusion/exclusion filter prior to pacing, movement, and win-rate calculations.",
    ),
    "amount": StepContract(
        name="amount",
        allowed_actions=frozenset({"multiply", "set", "cap", "floor"}),
        value_type="decimal",
        min_value=ZERO,
        description="Effective deal amount adjustment prior to bookings and pipeline aggregations.",
    ),
    "pacing_curve": StepContract(
        name="pacing_curve",
        allowed_actions=frozenset(),
        value_type="custom",
        description="SQL-slot-driven custom quarter bookings pacing curve.",
    ),
    "stage_weights": StepContract(
        name="stage_weights",
        allowed_actions=frozenset(),
        value_type="custom",
        description="SQL-slot-driven custom pipeline coverage stage weights.",
    ),
}

SALES_FORECAST_STEP_CONTRACTS: dict[str, StepContract] = {
    "scope": StepContract(
        name="scope",
        allowed_actions=frozenset({"include", "exclude"}),
        value_type="boolean",
        description="Shared deal inclusion/exclusion scope for Human and Statistical forecast tracks.",
    ),
    "amount": StepContract(
        name="amount",
        allowed_actions=frozenset({"multiply", "set", "cap", "floor"}),
        value_type="decimal",
        min_value=ZERO,
        description="Per-deal forecast amount adjustment before roll-up and landing distribution.",
    ),
    "forecast_category": StepContract(
        name="forecast_category",
        allowed_actions=frozenset({"set_category", "downgrade_to"}),
        value_type="category",
        description="Human forecast category classification (commit, most_likely, best_case, pipeline, omitted).",
    ),
    "rollup": StepContract(
        name="rollup",
        allowed_actions=frozenset({"haircut_pct", "bias_adjust"}),
        value_type="rollup",
        min_value=ZERO,
        description="Hierarchy node/layer call adjustment on the human forecast roll-up.",
    ),
    "win_probability": StepContract(
        name="win_probability",
        allowed_actions=frozenset({"multiply", "add", "set", "clamp"}),
        value_type="probability",
        min_value=Decimal("0.02"),
        max_value=Decimal("0.95"),
        description="Empirical Bayes in-quarter close probability adjustment (clamped to [0.02, 0.95]).",
    ),
    "create_and_close": StepContract(
        name="create_and_close",
        allowed_actions=frozenset({"multiply", "set", "disable"}),
        value_type="decimal",
        min_value=ZERO,
        description="In-quarter create-and-close yield kernel adjustment.",
    ),
    "risk_flags": StepContract(
        name="risk_flags",
        allowed_actions=frozenset({"flag"}),
        value_type="flags",
        description="Call inspection alerts only; never alters forecast dollar amounts.",
    ),
}

DEFAULT_STEP_CONTRACTS: dict[str, StepContract] = {
    **SALES_ANALYTICS_STEP_CONTRACTS,
    **SALES_FORECAST_STEP_CONTRACTS,
}


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            d = Decimal(s)
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _json_num(d: Decimal) -> int | float:
    return int(d) if d == d.to_integral_value() else float(d)


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and DATE_RE.fullmatch(value.strip()[:10]):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _check_bloat_keys(mapping: Mapping[str, Any], *, path: str) -> None:
    for k in mapping:
        ks = str(k).strip().lower()
        if ks in FORBIDDEN_BLOAT_KEYS:
            raise RuleValidationError(
                f"{path} uses disallowed construct '{k}'. {_SLOTS_HINT}"
            )


def _reject_expression_string(raw: str, *, path: str) -> None:
    stripped = raw.strip()
    if (
        _TEMPLATE_EXPR_RE.search(raw)
        or _SUBQUERY_RE.search(raw)
        or _VAR_REF_RE.fullmatch(stripped)
        or _FORMULA_STR_RE.match(stripped)
    ):
        raise RuleValidationError(
            f"{path} contains variable/formula/script/subquery syntax ({raw!r}). {_SLOTS_HINT}"
        )


def _validate_numeric_literal(
    raw: Any,
    *,
    path: str,
    min_val: Decimal | None = None,
    max_val: Decimal | None = None,
) -> Decimal:
    if isinstance(raw, Mapping):
        raise RuleValidationError(
            f"{path} must be a numeric literal (inter-field references/expressions are disallowed). {_SLOTS_HINT}"
        )
    if isinstance(raw, str):
        _reject_expression_string(raw, path=path)
    d = _to_decimal(raw)
    if d is None:
        if isinstance(raw, str) and _ARITH_EXPR_RE.search(raw.strip()):
            raise RuleValidationError(
                f"{path} contains arithmetic or aggregation syntax ({raw!r}). {_SLOTS_HINT}"
            )
        raise RuleValidationError(f"{path} must be a finite numeric literal; got {raw!r}")
    if min_val is not None and d < min_val:
        raise RuleValidationError(f"{path} must be >= {min_val}; got {d}")
    if max_val is not None and d > max_val:
        raise RuleValidationError(f"{path} must be <= {max_val}; got {d}")
    return d


def _validate_scalar_literal(raw: Any, *, path: str) -> Any:
    if isinstance(raw, Mapping):
        _check_bloat_keys(raw, path=path)
        raise RuleValidationError(
            f"{path} must be a literal scalar (variables, cross-field references, or subqueries are disallowed). {_SLOTS_HINT}"
        )
    if isinstance(raw, (list, tuple, set)):
        raise RuleValidationError(f"{path} must be a scalar literal, not a list")
    if raw is None:
        raise RuleValidationError(f"{path} cannot be null; use op 'is_null' or 'not_null'")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float, Decimal)):
        d = _to_decimal(raw)
        if d is None:
            raise RuleValidationError(f"{path} must be a finite number")
        return _json_num(d)
    if isinstance(raw, str):
        _reject_expression_string(raw, path=path)
        return raw
    raise RuleValidationError(f"{path} has unsupported literal type {type(raw).__name__}")


def validate_condition(cond: Any, *, depth: int = 0, path: str = "when") -> dict[str, Any]:
    """Validate and canonicalize a bounded `when` condition tree (max combinator depth 2)."""
    if not isinstance(cond, Mapping) or not cond:
        raise RuleValidationError(f"{path} must be a non-empty condition object")
    _check_bloat_keys(cond, path=path)

    keys = set(cond.keys())
    combinators = keys & ALLOWED_COMBINATORS
    if combinators:
        if len(keys) != 1:
            raise RuleValidationError(
                f"{path} combinator node must contain only 'all' or 'any'; got {sorted(keys)}"
            )
        comb = next(iter(combinators))
        next_depth = depth + 1
        if next_depth > MAX_CONDITION_DEPTH:
            raise RuleValidationError(
                f"{path}.{comb} exceeds maximum logical combinator nesting depth of {MAX_CONDITION_DEPTH}. {_SLOTS_HINT}"
            )
        children = cond[comb]
        if not isinstance(children, list) or not children:
            raise RuleValidationError(f"{path}.{comb} must be a non-empty list of conditions")
        return {
            comb: [
                validate_condition(child, depth=next_depth, path=f"{path}.{comb}[{idx}]")
                for idx, child in enumerate(children)
            ]
        }

    # Leaf predicate: {field, op, value?}
    extra = sorted(keys - {"field", "op", "value"})
    if extra:
        raise RuleValidationError(
            f"{path} has unknown predicate key(s): {', '.join(extra)}; "
            f"expected 'field', 'op', and optional 'value' (or combinator 'all'/'any'). {_SLOTS_HINT}"
        )

    raw_field = cond.get("field")
    if not isinstance(raw_field, str) or not raw_field.strip():
        raise RuleValidationError(f"{path}.field must be a non-empty field name")
    field_name = raw_field.strip()
    _reject_expression_string(field_name, path=f"{path}.field")
    if not FIELD_PATH_RE.fullmatch(field_name):
        raise RuleValidationError(
            f"{path}.field '{field_name}' must be a plain field identifier or dot-path "
            f"(no arithmetic, functions, or expressions). {_SLOTS_HINT}"
        )

    op = cond.get("op")
    if not isinstance(op, str) or op not in ALLOWED_CONDITION_OPS:
        raise RuleValidationError(
            f"{path}.op {op!r} is not allowed; allowed operators: {', '.join(sorted(ALLOWED_CONDITION_OPS))}. {_SLOTS_HINT}"
        )

    if op in UNARY_CONDITION_OPS:
        if "value" in cond and cond["value"] is not None:
            raise RuleValidationError(f"{path}.value must be omitted for unary operator '{op}'")
        return {"field": field_name, "op": op}

    if "value" not in cond:
        raise RuleValidationError(f"{path}.value is required for operator '{op}'")
    raw_val = cond["value"]

    if op in SET_CONDITION_OPS:
        if not isinstance(raw_val, list) or not (1 <= len(raw_val) <= MAX_IN_LIST_ITEMS):
            raise RuleValidationError(
                f"{path}.value for '{op}' must be a list of 1..{MAX_IN_LIST_ITEMS} scalar literals"
            )
        clean_list = [_validate_scalar_literal(item, path=f"{path}.value[{i}]") for i, item in enumerate(raw_val)]
        return {"field": field_name, "op": op, "value": clean_list}

    if op in ORDERING_CONDITION_OPS:
        if isinstance(raw_val, str) and DATE_RE.fullmatch(raw_val.strip()):
            try:
                date.fromisoformat(raw_val.strip())
            except ValueError:
                raise RuleValidationError(f"{path}.value '{raw_val}' is not a valid ISO date") from None
            return {"field": field_name, "op": op, "value": raw_val.strip()}
        d = _validate_numeric_literal(raw_val, path=f"{path}.value")
        return {"field": field_name, "op": op, "value": _json_num(d)}

    if op == "contains":
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise RuleValidationError(f"{path}.value for 'contains' must be a non-empty string")
        _reject_expression_string(raw_val, path=f"{path}.value")
        return {"field": field_name, "op": op, "value": raw_val}

    # eq / neq
    return {"field": field_name, "op": op, "value": _validate_scalar_literal(raw_val, path=f"{path}.value")}


def _normalize_adjust(
    raw_adjust: Any,
    *,
    step: str,
    step_contract: StepContract | None,
    path: str,
) -> dict[str, Any]:
    if not isinstance(raw_adjust, Mapping) or not raw_adjust:
        raise RuleValidationError(f"{path} must be a non-empty typed action object")
    _check_bloat_keys(raw_adjust, path=path)

    # Support canonical `{<action>: <val>}` and input alias `{"action": "<action>", ...}`.
    if "action" in raw_adjust:
        action = raw_adjust.get("action")
        if not isinstance(action, str) or not action.strip():
            raise RuleValidationError(f"{path}.action must be a non-empty action string")
        action = action.strip()
        if action == "flag":
            val: Any = {k: v for k, v in raw_adjust.items() if k != "action"}
        elif action in {"include", "exclude", "disable"}:
            val = raw_adjust.get("value", True)
        elif action == "clamp" and "min" in raw_adjust and "max" in raw_adjust:
            val = {"min": raw_adjust["min"], "max": raw_adjust["max"]}
        elif "value" in raw_adjust:
            val = raw_adjust["value"]
        else:
            raise RuleValidationError(f"{path} with action '{action}' requires a 'value' field")
    else:
        if len(raw_adjust) != 1:
            raise RuleValidationError(
                f"{path} must specify exactly one typed action; got {sorted(raw_adjust.keys())}"
            )
        action, val = next(iter(raw_adjust.items()))
        if not isinstance(action, str):
            raise RuleValidationError(f"{path} action key must be a string")

    allowed = (
        step_contract.allowed_actions
        if step_contract is not None
        else (DEFAULT_STEP_CONTRACTS[step].allowed_actions if step in DEFAULT_STEP_CONTRACTS else ALL_KNOWN_ACTIONS)
    )
    if action not in allowed:
        if not allowed:
            raise RuleValidationError(
                f"{path}: step '{step}' does not accept YAML rule actions; bind a SQL query via `slots:` instead."
            )
        raise RuleValidationError(
            f"{path}: action '{action}' is not allowed for step '{step}'; "
            f"allowed actions: {', '.join(sorted(allowed))}"
        )

    if action in {"include", "exclude", "disable"}:
        if val is not True:
            raise RuleValidationError(
                f"{path}.{action} must be true (use 'enabled: false' to disable a rule)"
            )
        return {action: True}

    if action == "multiply":
        d = _validate_numeric_literal(val, path=f"{path}.multiply", min_val=ZERO)
        return {"multiply": _json_num(d)}

    if action == "add":
        min_v = Decimal("-1") if step == "win_probability" else None
        max_v = ONE if step == "win_probability" else None
        d = _validate_numeric_literal(val, path=f"{path}.add", min_val=min_v, max_val=max_v)
        return {"add": _json_num(d)}

    if action == "set":
        min_v = ZERO
        max_v = ONE if step == "win_probability" else None
        d = _validate_numeric_literal(val, path=f"{path}.set", min_val=min_v, max_val=max_v)
        return {"set": _json_num(d)}

    if action in {"cap", "floor"}:
        d = _validate_numeric_literal(val, path=f"{path}.{action}", min_val=ZERO)
        return {action: _json_num(d)}

    if action == "clamp":
        if isinstance(val, (list, tuple)) and len(val) == 2:
            lo_raw, hi_raw = val[0], val[1]
        elif isinstance(val, Mapping) and set(val.keys()) == {"min", "max"}:
            lo_raw, hi_raw = val["min"], val["max"]
        else:
            raise RuleValidationError(f"{path}.clamp must be {{min, max}} or [min, max]")
        lo_bound = ZERO if step == "win_probability" else None
        hi_bound = ONE if step == "win_probability" else None
        lo = _validate_numeric_literal(lo_raw, path=f"{path}.clamp.min", min_val=lo_bound, max_val=hi_bound)
        hi = _validate_numeric_literal(hi_raw, path=f"{path}.clamp.max", min_val=lo_bound, max_val=hi_bound)
        if lo > hi:
            raise RuleValidationError(f"{path}.clamp min ({lo}) cannot exceed max ({hi})")
        return {"clamp": {"min": _json_num(lo), "max": _json_num(hi)}}

    if action in {"set_category", "downgrade_to"}:
        if not isinstance(val, str) or val.strip().lower() not in VALID_FORECAST_CATEGORY_SET:
            raise RuleValidationError(
                f"{path}.{action} must be one of: {', '.join(VALID_FORECAST_CATEGORIES)}"
            )
        return {action: val.strip().lower()}

    if action == "haircut_pct":
        d = _validate_numeric_literal(val, path=f"{path}.haircut_pct", min_val=ZERO, max_val=HUNDRED)
        return {"haircut_pct": _json_num(d)}

    if action == "bias_adjust":
        d = _validate_numeric_literal(val, path=f"{path}.bias_adjust", min_val=Decimal("-100"), max_val=HUNDRED)
        return {"bias_adjust": _json_num(d)}

    if action == "flag":
        if not isinstance(val, Mapping):
            raise RuleValidationError(f"{path}.flag must be an object with severity, category, and message")
        _check_bloat_keys(val, path=f"{path}.flag")
        extra_f = sorted(set(val.keys()) - {"severity", "category", "message"})
        if extra_f:
            raise RuleValidationError(f"{path}.flag has unknown field(s): {', '.join(extra_f)}")
        sev = str(val.get("severity") or "").strip().lower()
        if sev not in VALID_FLAG_SEVERITIES:
            raise RuleValidationError(
                f"{path}.flag.severity must be one of: {', '.join(sorted(VALID_FLAG_SEVERITIES))}"
            )
        cat = str(val.get("category") or "").strip().lower()
        if cat not in VALID_FLAG_CATEGORIES and not STEP_NAME_RE.fullmatch(cat):
            raise RuleValidationError(
                f"{path}.flag.category must be one of {', '.join(sorted(VALID_FLAG_CATEGORIES))} or a lowercase slug"
            )
        msg = val.get("message")
        if not isinstance(msg, str) or not msg.strip() or len(msg.strip()) > MAX_MESSAGE_CHARS:
            raise RuleValidationError(f"{path}.flag.message must be a non-empty string (<= {MAX_MESSAGE_CHARS} chars)")
        return {"flag": {"severity": sev, "category": cat, "message": msg.strip()}}

    raise RuleValidationError(f"{path}: unsupported action '{action}'")


def validate_rule(
    raw_rule: Any,
    *,
    step_contracts: Mapping[str, StepContract] | None = None,
    index: int | None = None,
) -> dict[str, Any]:
    """Validate and canonicalize a single declarative YAML rule."""
    prefix = f"rules[{index}]" if index is not None else "rule"
    if not isinstance(raw_rule, Mapping):
        raise RuleValidationError(f"{prefix} must be an object")
    _check_bloat_keys(raw_rule, path=prefix)

    extra = sorted(set(raw_rule.keys()) - ALLOWED_RULE_FIELDS)
    if extra:
        raise RuleValidationError(
            f"{prefix} has unknown field(s): {', '.join(extra)}; allowed: {', '.join(sorted(ALLOWED_RULE_FIELDS))}"
        )
    missing = sorted(REQUIRED_RULE_FIELDS - set(raw_rule.keys()))
    if missing:
        raise RuleValidationError(f"{prefix} is missing required field(s): {', '.join(missing)}")

    rid = raw_rule.get("id")
    if not isinstance(rid, str) or not RULE_ID_RE.fullmatch(rid.strip()):
        raise RuleValidationError(f"{prefix}.id must be a lowercase slug matching {RULE_ID_RE.pattern}")
    rid = rid.strip()

    label = raw_rule.get("label")
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > MAX_LABEL_CHARS:
        raise RuleValidationError(f"{prefix}.label must be a non-empty string (<= {MAX_LABEL_CHARS} chars)")

    step = raw_rule.get("step")
    if not isinstance(step, str) or not STEP_NAME_RE.fullmatch(step.strip()):
        raise RuleValidationError(f"{prefix}.step must be a lowercase step slug")
    step = step.strip()
    contract: StepContract | None = None
    if step_contracts is not None:
        if step not in step_contracts:
            raise RuleValidationError(
                f"{prefix}.step '{step}' is not declared by this engine; "
                f"available steps: {', '.join(sorted(step_contracts.keys()))}"
            )
        contract = step_contracts[step]

    enabled_raw = raw_rule.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        raise RuleValidationError(f"{prefix}.enabled must be a boolean")

    reason = raw_rule.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > MAX_REASON_CHARS:
        raise RuleValidationError(f"{prefix}.reason must be a non-empty string (<= {MAX_REASON_CHARS} chars)")

    owner = raw_rule.get("owner")
    if not isinstance(owner, str) or not EMAIL_RE.fullmatch(owner.strip()) or len(owner.strip()) > 254:
        raise RuleValidationError(f"{prefix}.owner must be a valid email address")

    review_by_raw = raw_rule.get("review_by")
    review_by: str | None = None
    if review_by_raw is not None:
        if isinstance(review_by_raw, date) and not isinstance(review_by_raw, datetime):
            review_by = review_by_raw.isoformat()
        elif isinstance(review_by_raw, str) and DATE_RE.fullmatch(review_by_raw.strip()):
            try:
                date.fromisoformat(review_by_raw.strip())
            except ValueError:
                raise RuleValidationError(f"{prefix}.review_by must be a valid calendar date (YYYY-MM-DD)") from None
            review_by = review_by_raw.strip()
        else:
            raise RuleValidationError(f"{prefix}.review_by must be an ISO date (YYYY-MM-DD)")

    when = validate_condition(raw_rule.get("when"), depth=0, path=f"{prefix}.when")
    adjust = _normalize_adjust(raw_rule.get("adjust"), step=step, step_contract=contract, path=f"{prefix}.adjust")

    canonical: dict[str, Any] = {
        "id": rid,
        "label": label.strip(),
        "step": step,
        "enabled": enabled_raw,
        "when": when,
        "adjust": adjust,
        "reason": reason.strip(),
        "owner": owner.strip().lower(),
    }
    if review_by is not None:
        canonical["review_by"] = review_by
    return canonical


def validate_rules(
    raw_rules: Any,
    *,
    step_contracts: Mapping[str, StepContract] | None = None,
) -> list[dict[str, Any]]:
    """Validate and canonicalize an ordered list of declarative YAML rules."""
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise RuleValidationError("rules must be a list of rule objects")
    if len(raw_rules) > MAX_RULES_PER_PACKAGE:
        raise RuleValidationError(f"rules supports at most {MAX_RULES_PER_PACKAGE} rules per package")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_rules):
        rule = validate_rule(item, step_contracts=step_contracts, index=idx)
        if rule["id"] in seen_ids:
            raise RuleValidationError(f"Duplicate rule id '{rule['id']}' in rules[{idx}]")
        seen_ids.add(rule["id"])
        out.append(rule)
    return out


def extract_rule_fields(rule: Mapping[str, Any]) -> frozenset[str]:
    """Return every field path referenced inside a rule's `when` condition tree."""
    found: set[str] = set()

    def _walk(node: Any) -> None:
        if not isinstance(node, Mapping):
            return
        if "all" in node and isinstance(node["all"], Sequence):
            for child in node["all"]:
                _walk(child)
        elif "any" in node and isinstance(node["any"], Sequence):
            for child in node["any"]:
                _walk(child)
        elif isinstance(node.get("field"), str):
            found.add(node["field"].strip())

    _walk(rule.get("when"))
    return frozenset(found)


def is_rule_review_overdue(rule: Mapping[str, Any], *, as_of: date | str | None = None) -> bool:
    """Advisory check only — returns True when `review_by < as_of`; never disables a rule."""
    raw = rule.get("review_by")
    if not raw:
        return False
    review_d = _to_date(raw)
    if review_d is None:
        return False
    ref_d = _to_date(as_of) if as_of is not None else date.today()
    return ref_d is not None and review_d < ref_d


def _get_field(record: Mapping[str, Any], field_path: str) -> Any:
    if field_path in record:
        return record[field_path]
    if "." in field_path:
        parts = field_path.split(".")
        cur: Any = record
        for part in parts:
            if isinstance(cur, Mapping) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur is not None:
            return cur
        # Convenience aliases for flattened ABI columns (e.g. companies.industry -> company_industry)
        if parts[0] == "companies" and len(parts) == 2:
            flat = f"company_{parts[1]}"
            if flat in record:
                return record[flat]
        if parts[0] == "custom_fields" and len(parts) == 2 and parts[1] in record:
            return record[parts[1]]
    else:
        cf = record.get("custom_fields")
        if isinstance(cf, Mapping) and field_path in cf:
            return cf[field_path]
    return None


def _scalar_eq(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    dl, dr = _to_decimal(left), _to_decimal(right)
    if dl is not None and dr is not None:
        return dl == dr
    return str(left).strip().lower() == str(right).strip().lower()


def evaluate_condition(condition: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """Pure-Decimal deterministic condition evaluator."""
    if "all" in condition:
        return all(evaluate_condition(c, record) for c in condition["all"])
    if "any" in condition:
        return any(evaluate_condition(c, record) for c in condition["any"])

    val = _get_field(record, str(condition["field"]))
    op = str(condition["op"])
    is_missing = val is None or (isinstance(val, str) and val.strip() == "")

    if op == "is_null":
        return is_missing
    if op == "not_null":
        return not is_missing

    target = condition.get("value")
    if op == "eq":
        return False if val is None else _scalar_eq(val, target)
    if op == "neq":
        return True if val is None else not _scalar_eq(val, target)
    if op == "in":
        return False if val is None else any(_scalar_eq(val, item) for item in target)
    if op == "not_in":
        return True if val is None else all(not _scalar_eq(val, item) for item in target)
    if op == "contains":
        if val is None:
            return False
        if isinstance(val, (list, tuple, set, frozenset)):
            return any(_scalar_eq(item, target) for item in val)
        return str(target).lower() in str(val).lower()
    if op in ORDERING_CONDITION_OPS:
        if val is None:
            return False
        dl, dr = _to_decimal(val), _to_decimal(target)
        if dl is not None and dr is not None:
            lhs: Any = dl
            rhs: Any = dr
        else:
            d1, d2 = _to_date(val), _to_date(target)
            if d1 is None or d2 is None:
                return False
            lhs, rhs = d1, d2
        if op == "gt":
            return lhs > rhs
        if op == "gte":
            return lhs >= rhs
        if op == "lt":
            return lhs < rhs
        if op == "lte":
            return lhs <= rhs
    return False


def make_trace_entry(
    *,
    step: str,
    source: str,
    label: str,
    before: Any,
    after: Any,
    rule_id: str | None = None,
) -> dict[str, Any]:
    """Build a compact canonical per-deal calculation trace entry."""
    entry: dict[str, Any] = {
        "step": step,
        "source": source,
        "label": label,
        "before": before,
        "after": after,
    }
    if rule_id is not None:
        entry["rule_id"] = rule_id
    return entry


def _apply_single_action(
    step: str,
    current: Any,
    adjust: Mapping[str, Any],
    *,
    rule: Mapping[str, Any],
) -> tuple[Any, dict[str, Any] | None]:
    action, param = next(iter(adjust.items()))

    if action == "include":
        return True, None
    if action == "exclude":
        return False, None
    if action == "disable":
        return ZERO, None

    if action == "set_category":
        return str(param).strip().lower(), None
    if action == "downgrade_to":
        cur_cat = str(current or "").strip().lower()
        target_cat = str(param).strip().lower()
        cur_rank = CATEGORY_RANK.get(cur_cat, -1)
        target_rank = CATEGORY_RANK.get(target_cat, -1)
        if cur_rank >= 0 and target_rank > cur_rank:
            return target_cat, None
        return cur_cat, None

    if action == "flag":
        flag_obj = {
            "rule_id": rule["id"],
            "label": rule["label"],
            "severity": param["severity"],
            "category": param["category"],
            "message": param["message"],
        }
        return current, flag_obj

    cur_dec = _to_decimal(current)
    if cur_dec is None:
        cur_dec = ZERO

    if action == "multiply":
        return cur_dec * _to_decimal(param), None  # type: ignore[operator]
    if action == "add":
        return cur_dec + _to_decimal(param), None  # type: ignore[operator]
    if action == "set":
        return _to_decimal(param), None
    if action == "cap":
        cap_d = _to_decimal(param)
        return (min(cur_dec, cap_d) if cap_d is not None else cur_dec), None
    if action == "floor":
        floor_d = _to_decimal(param)
        return (max(cur_dec, floor_d) if floor_d is not None else cur_dec), None
    if action == "clamp":
        lo = _to_decimal(param["min"])
        hi = _to_decimal(param["max"])
        out = cur_dec
        if lo is not None:
            out = max(lo, out)
        if hi is not None:
            out = min(hi, out)
        return out, None
    if action == "haircut_pct":
        pct = _to_decimal(param) or ZERO
        return cur_dec * (ONE - pct / HUNDRED), None
    if action == "bias_adjust":
        pct = _to_decimal(param) or ZERO
        return cur_dec * (ONE + pct / HUNDRED), None
    return current, None


def _clamp_decimal(val: Any, bounds: tuple[Decimal | None, Decimal | None] | None) -> Any:
    if bounds is None or not isinstance(val, Decimal):
        return val
    lo, hi = bounds
    out = val
    if lo is not None and out < lo:
        out = lo
    if hi is not None and out > hi:
        out = hi
    return out


def apply_step_rules(
    step: str,
    record: Mapping[str, Any],
    baseline_value: Any,
    rules: Sequence[Mapping[str, Any]],
    *,
    sql_slot_value: Any = None,
    sql_slot_label: str | None = None,
    baseline_label: str = "Base",
    clamp_bounds: tuple[Decimal | None, Decimal | None] | None = None,
) -> StepRuleResult:
    """Evaluate enabled rules for `step` in declared list order (after optional SQL slot baseline).

    Returns empty `traces` when neither a SQL slot nor any matching rule alters the step.
    """
    is_numeric = step in {"amount", "rollup", "win_probability", "create_and_close"}
    cur: Any = _to_decimal(baseline_value) if is_numeric and baseline_value is not None else baseline_value
    initial = cur

    traces: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    matched_ids: list[str] = []

    if sql_slot_value is not None:
        slot_val: Any = _to_decimal(sql_slot_value) if is_numeric else sql_slot_value
        slot_val = _clamp_decimal(slot_val, clamp_bounds)
        if slot_val != cur:
            traces.append(
                make_trace_entry(
                    step=step,
                    source="baseline",
                    label=baseline_label,
                    before=None,
                    after=cur,
                )
            )
            traces.append(
                make_trace_entry(
                    step=step,
                    source="sql_slot",
                    label=sql_slot_label or f"SQL slot ({step})",
                    before=cur,
                    after=slot_val,
                )
            )
            cur = slot_val

    for rule in rules:
        if rule.get("step") != step or rule.get("enabled", True) is False:
            continue
        if not evaluate_condition(rule["when"], record):
            continue
        before = cur
        next_val, emitted_flag = _apply_single_action(step, cur, rule["adjust"], rule=rule)
        next_val = _clamp_decimal(next_val, clamp_bounds)
        if emitted_flag is not None:
            flags.append(emitted_flag)
            matched_ids.append(str(rule["id"]))
            traces.append(
                make_trace_entry(
                    step=step,
                    source="rule",
                    rule_id=str(rule["id"]),
                    label=str(rule["label"]),
                    before=None,
                    after=emitted_flag["message"],
                )
            )
        elif next_val != before:
            if not traces:
                traces.append(
                    make_trace_entry(
                        step=step,
                        source="baseline",
                        label=baseline_label,
                        before=None,
                        after=initial,
                    )
                )
            matched_ids.append(str(rule["id"]))
            traces.append(
                make_trace_entry(
                    step=step,
                    source="rule",
                    rule_id=str(rule["id"]),
                    label=str(rule["label"]),
                    before=before,
                    after=next_val,
                )
            )
            cur = next_val

    return StepRuleResult(
        step=step,
        initial_value=initial,
        final_value=cur,
        changed=bool(traces),
        matched_rule_ids=tuple(matched_ids),
        traces=tuple(traces),
        flags=tuple(flags),
    )


def compute_ev_waterfall(
    deals: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
    *,
    win_prob_bounds: tuple[Decimal | None, Decimal | None] = (Decimal("0.02"), Decimal("0.95")),
    as_of: date | str | None = None,
) -> dict[str, Any]:
    """Compute exact pure-Decimal sequential Expected Value waterfall attribution across deals.

    Each deal mapping should carry baseline fields:
      `hubspot_id` (or `id`), `included` (default True), `amount` (numeric),
      `win_probability` (numeric in 0..1), and optional `forecast_category` plus any
      attribute referenced by rule conditions.

    Guarantees exact additive conservation:
        baseline_expected_amount + sum(r["delta_expected_amount"] for r in rule_impacts)
            == final_expected_amount
    """
    states: list[dict[str, Any]] = []
    for idx, d in enumerate(deals):
        amt = _to_decimal(d.get("amount")) or ZERO
        prob = _to_decimal(d.get("win_probability"))
        if prob is None:
            prob = ZERO
        states.append({
            "deal_id": str(d.get("hubspot_id") or d.get("id") or f"deal_{idx}"),
            "record": dict(d),
            "included": bool(d.get("included", True)),
            "amount": amt,
            "win_probability": prob,
            "forecast_category": str(d.get("forecast_category") or "").strip().lower(),
            "traces": [],
            "flags": [],
        })

    def _ev(st: Mapping[str, Any]) -> Decimal:
        return (st["amount"] * st["win_probability"]) if st["included"] else ZERO

    baseline_ev = sum((_ev(st) for st in states), ZERO)
    impacts: list[dict[str, Any]] = []

    for rule in rules:
        if rule.get("enabled", True) is False:
            continue
        step = str(rule["step"])
        ev_before_total = sum((_ev(st) for st in states), ZERO)
        affected = 0
        cat_shifts: dict[str, int] = {}
        cat_shift_dollars = ZERO
        flags_raised = 0

        for st in states:
            rec = {
                **st["record"],
                "amount": st["amount"],
                "win_probability": st["win_probability"],
                "forecast_category": st["forecast_category"],
            }
            if not evaluate_condition(rule["when"], rec):
                continue

            if step == "scope":
                before = st["included"]
                nxt, _ = _apply_single_action(step, before, rule["adjust"], rule=rule)
                if nxt != before:
                    st["included"] = bool(nxt)
                    affected += 1
                    st["traces"].append(
                        make_trace_entry(
                            step=step, source="rule", rule_id=rule["id"], label=rule["label"],
                            before=before, after=st["included"],
                        )
                    )
            elif step == "amount":
                before = st["amount"]
                nxt, _ = _apply_single_action(step, before, rule["adjust"], rule=rule)
                nxt = _clamp_decimal(nxt, (ZERO, None))
                if nxt != before:
                    st["amount"] = nxt
                    affected += 1
                    st["traces"].append(
                        make_trace_entry(
                            step=step, source="rule", rule_id=rule["id"], label=rule["label"],
                            before=before, after=nxt,
                        )
                    )
            elif step == "win_probability":
                before = st["win_probability"]
                nxt, _ = _apply_single_action(step, before, rule["adjust"], rule=rule)
                nxt = _clamp_decimal(nxt, win_prob_bounds)
                if nxt != before:
                    st["win_probability"] = nxt
                    affected += 1
                    st["traces"].append(
                        make_trace_entry(
                            step=step, source="rule", rule_id=rule["id"], label=rule["label"],
                            before=before, after=nxt,
                        )
                    )
            elif step == "forecast_category":
                before = st["forecast_category"]
                nxt, _ = _apply_single_action(step, before, rule["adjust"], rule=rule)
                if nxt != before:
                    st["forecast_category"] = nxt
                    affected += 1
                    key = f"{before or 'unset'}->{nxt}"
                    cat_shifts[key] = cat_shifts.get(key, 0) + 1
                    cat_shift_dollars += st["amount"]
                    st["traces"].append(
                        make_trace_entry(
                            step=step, source="rule", rule_id=rule["id"], label=rule["label"],
                            before=before, after=nxt,
                        )
                    )
            elif step == "risk_flags":
                _, emitted = _apply_single_action(step, None, rule["adjust"], rule=rule)
                if emitted is not None:
                    st["flags"].append(emitted)
                    affected += 1
                    flags_raised += 1
                    st["traces"].append(
                        make_trace_entry(
                            step=step, source="rule", rule_id=rule["id"], label=rule["label"],
                            before=None, after=emitted["message"],
                        )
                    )

        ev_after_total = sum((_ev(st) for st in states), ZERO)
        entry: dict[str, Any] = {
            "rule_id": rule["id"],
            "label": rule["label"],
            "step": step,
            "reason": rule["reason"],
            "owner": rule["owner"],
            "deals_affected": affected,
            "delta_expected_amount": ev_after_total - ev_before_total,
            "review_overdue": is_rule_review_overdue(rule, as_of=as_of),
        }
        if rule.get("review_by") is not None:
            entry["review_by"] = rule["review_by"]
        if step == "forecast_category":
            entry["category_shifts"] = cat_shifts
            entry["category_shift_dollars"] = cat_shift_dollars
        if step == "risk_flags":
            entry["flags_raised"] = flags_raised
        impacts.append(entry)

    final_ev = sum((_ev(st) for st in states), ZERO)
    return {
        "baseline_expected_amount": baseline_ev,
        "final_expected_amount": final_ev,
        "total_delta_expected_amount": final_ev - baseline_ev,
        "rule_impacts": impacts,
        "deal_states": {
            st["deal_id"]: {
                "included": st["included"],
                "amount": st["amount"],
                "win_probability": st["win_probability"],
                "forecast_category": st["forecast_category"],
                "traces": list(st["traces"]),
                "flags": list(st["flags"]),
            }
            for st in states
        },
    }


class _UniqueRuleYamlLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise CompileError(f"YAML keys in rules.yaml must be unique strings (duplicate key: {key!r})")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


_UniqueRuleYamlLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load_rules_yaml(
    text: str,
    *,
    step_contracts: Mapping[str, StepContract] | None = None,
    validate: bool = True,
) -> list[dict[str, Any]]:
    """Parse `rules.yaml` (accepts either a top-level list or `{rules: [...]}` mapping)."""
    if not isinstance(text, str) or not text.strip():
        return []
    try:
        parsed = yaml.load(text, Loader=_UniqueRuleYamlLoader)
    except yaml.YAMLError as exc:
        raise CompileError(f"Invalid YAML in rules.yaml: {exc}") from None
    if parsed is None:
        return []
    if isinstance(parsed, Mapping):
        if set(parsed.keys()) != {"rules"} or not isinstance(parsed["rules"], list):
            raise CompileError("rules.yaml mapping must contain only a 'rules' list")
        raw_list = parsed["rules"]
    elif isinstance(parsed, list):
        raw_list = parsed
    else:
        raise CompileError("rules.yaml must contain a YAML list of rules or a {'rules': [...]} mapping")
    if not validate:
        return [deepcopy(dict(r)) if isinstance(r, Mapping) else r for r in raw_list]
    return validate_rules(raw_list, step_contracts=step_contracts)


def dump_rules_yaml(rules: Sequence[Mapping[str, Any]]) -> str:
    """Serialize validated rules losslessly to canonical `rules.yaml`."""
    return yaml.safe_dump(
        {"rules": [deepcopy(dict(r)) for r in rules]},
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
