"""Workspace semantic profile contract and deterministic First-Sync Portal Profiler.

Zero database or network I/O. Pure validation, canonical deal revenue extraction,
unified RevOps dimension intuition, and read-only portal auditing so ForkOps can
render Sales Analytics immediately on Day 1 while surfacing light, evidence-backed
calibration questions when a HubSpot portal has genuine business-rule ambiguities.
"""

from __future__ import annotations

import calendar as std_calendar
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any

from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    active_workspace_timezone,
    local_date,
    validate_fy_start_month,
)

DEFAULT_REVENUE_FIELD = "amount"
VALID_STATUSES: frozenset[str] = frozenset({"auto_inferred", "confirmed", "needs_review"})
DIMENSION_KEYS: tuple[str, ...] = ("segment", "geo", "sales_motion", "use_case", "lead_source")
STANDARD_REVENUE_FIELDS: frozenset[str] = frozenset({"amount", "amount_in_home_currency"})
CUSTOM_REVENUE_FIELD_RE = re.compile(r"^custom_fields\.[a-zA-Z0-9_]{1,128}$")
CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
PROP_NAME_RE = re.compile(r"^[a-zA-Z0-9_]{1,128}$")
DIMENSION_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

MAX_EXCLUSIONS = 100
MAX_CALIBRATION_QUESTIONS = 4

# Revenue metric custom-field heuristics (case-insensitive against property name & label).
_REVENUE_NAME_RE = re.compile(
    r"(?:^|_|\b)(?:arr|acv|mrr|tcv|net_new_arr|new_arr|annual_recurring|annual_contract|"
    r"recurring_revenue|contract_value|annual_value|annualized_revenue|bookings?|deal_arr|"
    r"hs_arr|hs_acv|hs_mrr|hs_tcv)(?:$|_|\b)",
    re.IGNORECASE,
)
_NON_REVENUE_NAME_RE = re.compile(
    r"(?:^|_|\b)(?:discount|prob|probability|pct|percent|percentage|rate|ratio|days?|count|"
    r"score|age|weight|index|rank|target|quota|goal|budget|cost|margin|commission|forecast|"
    r"weighted|closed_won_count|num_|number_of)(?:$|_|\b)",
    re.IGNORECASE,
)

# Deal-type classification heuristics.
_NEW_BUSINESS_TOKENS = frozenset({
    "newbusiness",
    "new business",
    "new_business",
    "net_new",
    "net new",
    "new",
    "new logo",
    "new_logo",
})
_EXISTING_OR_RENEWAL_RE = re.compile(
    r"(?:existing\s*_?\s*business|renewal|renew|upsell|expansion|expand|add[\s_-]?on|"
    r"cross[\s_-]?sell|churn|contraction|downgrade|migration)",
    re.IGNORECASE,
)

# Stage anomaly heuristics (non-sales / duplicate / disqualified stages).
_JUNK_STAGE_RE = re.compile(
    r"(?:^|_|\b)(?:duplicate|dup|disqualified|dq|spam|junk|test|sandbox|invalid|merged|"
    r"unqualified|nurture|no[\s_-]?decision|cancelled|canceled|mistake)(?:$|_|\b)",
    re.IGNORECASE,
)

# Non-sales / system HubSpot owner heuristics.
_NON_SALES_OWNER_RE = re.compile(
    r"(?:^|[._+\-\s])(?:admin|ops|revops|salesops|marketing|support|helpdesk|"
    r"noreply|no-reply|bot|integration|automation|webhook|test|sandbox|hubspot|system|"
    r"service|billing|finance|info)(?:$|[._+\-\s@])",
    re.IGNORECASE,
)

# Unified dimension intuition regexes for CRM field discovery.
_DIMENSION_PATTERNS: dict[str, re.Pattern[str]] = {
    "segment": re.compile(r"(?:^|_)(?:segment|tier|market|icp|account_size|company_tier)(?:$|_)", re.IGNORECASE),
    "geo": re.compile(r"(?:^|_)(?:geo|region|territory|theater|theatre|area|country|state)(?:$|_)", re.IGNORECASE),
    "sales_motion": re.compile(r"(?:^|_)(?:sales_motion|motion|gtm_motion|sales_channel|channel)(?:$|_)", re.IGNORECASE),
    "use_case": re.compile(r"(?:^|_)(?:use_case|product_line|product_family|solution|vertical|line_of_business)(?:$|_)", re.IGNORECASE),
    "lead_source": re.compile(r"(?:^|_)(?:original_source|lead_source|source|acquisition_channel|utm_source)(?:$|_)", re.IGNORECASE),
}

_FY_OPTIONS: tuple[tuple[int, str], ...] = (
    (1, "Jan 1 (calendar year)"),
    (2, "Feb 1"),
    (4, "Apr 1"),
    (7, "Jul 1"),
    (10, "Oct 1"),
)

_DOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_FREEMAIL_OR_GENERIC_DOMAINS: frozenset[str] = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com",
    "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "mac.com",
    "aol.com", "proton.me", "protonmail.com", "pm.me", "hey.com",
    "fastmail.com", "zoho.com", "hubspot.com", "localhost",
})
_SERVICES_HINT_RE = re.compile(
    r"(?:^|_|\b)(?:sow|retainer|engagement|milestone|consulting|agency|"
    r"creative[\s_-]?brief|deliverable|billable|project[\s_-]?work|advisory)(?:$|_|\b)",
    re.IGNORECASE,
)
_PLG_HINT_RE = re.compile(
    r"(?:^|_|\b)(?:free[\s_-]?trial|pql|self[\s_-]?serve|product[\s_-]?qualified|"
    r"checkout|freemium|sign[\s_-]?up|plg)(?:$|_|\b)",
    re.IGNORECASE,
)


def describe_fy_start(fy_start_month: int = DEFAULT_FY_START_MONTH) -> str:
    m = validate_fy_start_month(fy_start_month)
    if m == 1:
        return "Jan 1 (calendar year)"
    return f"{std_calendar.month_abbr[m]} 1"


def validate_revenue_field(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_REVENUE_FIELD
    if not isinstance(value, str):
        raise ValueError("revenue_field must be a string")
    cleaned = value.strip()
    if cleaned in STANDARD_REVENUE_FIELDS or CUSTOM_REVENUE_FIELD_RE.fullmatch(cleaned):
        return cleaned
    raise ValueError(
        "revenue_field must be 'amount', 'amount_in_home_currency', or 'custom_fields.<property>'"
    )


def validate_currency_code(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("currency_code must be a 3-letter ISO currency code")
    cleaned = value.strip().upper()
    if not cleaned:
        return None
    if not CURRENCY_CODE_RE.fullmatch(cleaned):
        raise ValueError("currency_code must be a 3-letter ISO currency code such as USD")
    return cleaned


def _clean_text(value: Any, max_len: int = 128) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = CONTROL_CHARS_RE.sub(" ", str(value)).strip()
    if not text:
        return None
    return text[:max_len]


def _validate_string_list(
    raw: Any,
    field: str,
    *,
    lowercase: bool = False,
    email_only: bool = False,
) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"{field} must be a list of strings")
    if len(raw) > MAX_EXCLUSIONS:
        raise ValueError(f"{field} exceeds maximum of {MAX_EXCLUSIONS} entries")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"{field} items must be strings")
        val = CONTROL_CHARS_RE.sub("", item).strip()
        if not val:
            continue
        if len(val) > 256:
            raise ValueError(f"{field} items must be <= 256 characters")
        if lowercase:
            val = val.lower()
        if email_only and not EMAIL_RE.fullmatch(val):
            raise ValueError(f"{field} contains an invalid email: {val!r}")
        if val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def validate_dimension_mappings(raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("dimension_mappings must be an object")
    if len(raw) > 20:
        raise ValueError("dimension_mappings supports at most 20 dimensions")
    out: dict[str, dict[str, Any]] = {}
    for key, spec in raw.items():
        if not isinstance(key, str) or not DIMENSION_KEY_RE.fullmatch(key):
            raise ValueError(f"Invalid dimension_mappings key: {key!r}")
        if isinstance(spec, str):
            source = _clean_text(spec, 160)
            if not source:
                continue
            out[key] = {"source": source}
            continue
        if not isinstance(spec, Mapping):
            raise ValueError(f"dimension_mappings.{key} must be an object or source string")
        source = _clean_text(spec.get("source"), 160)
        if not source:
            raise ValueError(f"dimension_mappings.{key}.source is required")
        entry: dict[str, Any] = {"source": source}
        label = _clean_text(spec.get("label"), 120)
        if label:
            entry["label"] = label
        if isinstance(spec.get("fill_rate_pct"), (int, float)) and not isinstance(spec.get("fill_rate_pct"), bool):
            entry["fill_rate_pct"] = round(max(0.0, min(100.0, float(spec["fill_rate_pct"]))), 1)
        if isinstance(spec.get("distinct_count"), int) and not isinstance(spec.get("distinct_count"), bool):
            entry["distinct_count"] = max(0, spec["distinct_count"])
        if isinstance(spec.get("top_values"), list):
            entry["top_values"] = [
                v for item in spec["top_values"][:10] if (v := _clean_text(item, 80)) is not None
            ]
        out[key] = entry
    return out


def validate_semantic_profile(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a full or partial workspace semantic profile payload."""
    if not isinstance(raw, Mapping):
        raise ValueError("Semantic profile must be an object")
    fy_start = validate_fy_start_month(raw.get("fiscal_year_start_month", DEFAULT_FY_START_MONTH))
    revenue_field = validate_revenue_field(raw.get("revenue_field", DEFAULT_REVENUE_FIELD))
    currency_code = validate_currency_code(raw.get("currency_code"))
    default_pipeline = _clean_text(raw.get("default_pipeline_id"), 128)
    excluded_deal_types = _validate_string_list(
        raw.get("excluded_deal_types"), "excluded_deal_types", lowercase=True
    )
    excluded_stage_ids = _validate_string_list(
        raw.get("excluded_stage_ids"), "excluded_stage_ids", lowercase=False
    )
    excluded_owner_emails = _validate_string_list(
        raw.get("excluded_owner_emails"), "excluded_owner_emails", lowercase=True, email_only=True
    )
    dimension_mappings = validate_dimension_mappings(raw.get("dimension_mappings"))
    status = raw.get("status", "auto_inferred")
    if status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {sorted(VALID_STATUSES)}")
    return {
        "fiscal_year_start_month": fy_start,
        "revenue_field": revenue_field,
        "currency_code": currency_code,
        "default_pipeline_id": default_pipeline,
        "excluded_deal_types": excluded_deal_types,
        "excluded_stage_ids": excluded_stage_ids,
        "excluded_owner_emails": excluded_owner_emails,
        "dimension_mappings": dimension_mappings,
        "status": status,
    }


def resolve_semantic_profile(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a complete, validated semantic profile with safe Feb-1 / amount defaults."""
    if not row:
        return {
            "fiscal_year_start_month": DEFAULT_FY_START_MONTH,
            "revenue_field": DEFAULT_REVENUE_FIELD,
            "currency_code": None,
            "default_pipeline_id": None,
            "excluded_deal_types": [],
            "excluded_stage_ids": [],
            "excluded_owner_emails": [],
            "dimension_mappings": {},
            "status": "auto_inferred",
            "version": 1,
            "profiler_audit": {},
            "evidence": {},
            "confirmed_at": None,
            "updated_at": None,
            "is_default_fallback": True,
        }
    validated = validate_semantic_profile(row)
    confirmed_at = row.get("confirmed_at")
    updated_at = row.get("updated_at")
    return {
        **validated,
        "version": int(row.get("version") or 1),
        "profiler_audit": dict(row["profiler_audit"]) if isinstance(row.get("profiler_audit"), Mapping) else {},
        "evidence": dict(row["evidence"]) if isinstance(row.get("evidence"), Mapping) else {},
        "confirmed_at": confirmed_at.isoformat() if hasattr(confirmed_at, "isoformat") else confirmed_at,
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at,
        "is_default_fallback": False,
    }


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
        return dec if dec.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def extract_deal_revenue_amount(
    deal: Mapping[str, Any],
    revenue_field: str = DEFAULT_REVENUE_FIELD,
) -> Decimal | None:
    """Extract canonical numeric revenue amount from a mirrored deal row.

    Mirrors forkops_query.v_deals.canonical_amount semantics: returns None on missing
    or malformed values so downstream math reports cannot_compute rather than inventing 0.
    """
    field = validate_revenue_field(revenue_field)
    if field == "amount":
        rf = deal.get("revenue_fields")
        if isinstance(rf, Mapping) and "amount" in rf:
            return _to_decimal(rf.get("amount"))
        return _to_decimal(deal.get("amount"))
    if field == "amount_in_home_currency":
        cf = deal.get("custom_fields")
        if isinstance(cf, Mapping) and "amount_in_home_currency" in cf:
            val = _to_decimal(cf.get("amount_in_home_currency"))
            if val is not None:
                return val
        rf = deal.get("revenue_fields")
        if isinstance(rf, Mapping) and "amount_in_home_currency" in rf:
            return _to_decimal(rf.get("amount_in_home_currency"))
        return None
    prop = field[len("custom_fields."):]
    cf = deal.get("custom_fields")
    if isinstance(cf, Mapping):
        return _to_decimal(cf.get(prop))
    return None


def _deal_day(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return local_date(value, timezone_name=active_workspace_timezone())
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) == 10:
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        return local_date(
            datetime.fromisoformat(text.replace("Z", "+00:00")),
            timezone_name=active_workspace_timezone(),
        )
    except ValueError:
        return None


def _format_money(value: Decimal | float | int) -> str:
    val = float(value)
    abs_val = abs(val)
    sign = "-" if val < 0 else ""
    if abs_val >= 1_000_000:
        return f"{sign}${abs_val / 1_000_000:.2f}M"
    if abs_val >= 1_000:
        return f"{sign}${abs_val / 1_000:,.0f}K"
    return f"{sign}${abs_val:,.0f}"


def _employee_band(value: Any) -> str | None:
    num = _to_decimal(value)
    if num is None or num < 0:
        return None
    if num < 50:
        return "<50"
    if num < 200:
        return "50-199"
    if num < 1000:
        return "200-999"
    return "1000+"


def _audit_fiscal_calendar(
    pipeline_deals: Sequence[Mapping[str, Any]],
    forecasts: Sequence[Mapping[str, Any]],
    existing_fy_start_month: int | None,
) -> tuple[int, dict[str, Any], dict[str, Any] | None]:
    """Detect fiscal calendar hints from synced forecasts and closed-won seasonality."""
    forecast_starts: Counter[int] = Counter()
    for row in forecasts:
        d = _deal_day(row.get("period_start"))
        if d is not None:
            forecast_starts[d.month] += 1

    forecast_cadence: int | None = None
    if len(forecast_starts) >= 2:
        months = set(forecast_starts)
        if months <= {1, 4, 7, 10}:
            forecast_cadence = 1
        elif months <= {2, 5, 8, 11}:
            forecast_cadence = 2
        elif months <= {3, 6, 9, 12}:
            forecast_cadence = 3

    won_by_month: Counter[int] = Counter()
    for deal in pipeline_deals:
        if str(deal.get("dealstage") or "").strip().lower() == "closed won":
            closed = _deal_day(deal.get("closedate"))
            if closed is not None:
                won_by_month[closed.month] += 1

    total_won = sum(won_by_month.values())
    dec_wins = won_by_month.get(12, 0)
    jan_wins = won_by_month.get(1, 0)
    dec_spike = total_won >= 15 and dec_wins >= 4 and dec_wins >= max(jan_wins * 2, jan_wins + 3)
    jan_spike = total_won >= 15 and jan_wins >= 4 and jan_wins >= max(dec_wins * 2, dec_wins + 3)

    if existing_fy_start_month is not None:
        inferred = validate_fy_start_month(existing_fy_start_month)
        basis = "existing_profile"
    elif dec_spike:
        inferred = 1
        basis = "dec_seasonality"
    elif forecast_cadence is not None:
        inferred = forecast_cadence
        basis = "hubspot_forecasts"
    elif jan_spike:
        inferred = 2
        basis = "jan_seasonality"
    else:
        inferred = 1
        basis = "default_jan_1"

    evidence = {
        "inferred_month": inferred,
        "basis": basis,
        "forecast_start_months": sorted(forecast_starts),
        "won_deals_dec": dec_wins,
        "won_deals_jan": jan_wins,
        "total_won_deals": total_won,
    }

    question = None
    if len(pipeline_deals) > 0:
        if forecast_cadence == 1:
            hint = (
                "Synced HubSpot forecasts align to Jan/Apr/Jul/Oct quarters "
                "(could start Jan 1, Apr 1, Jul 1, or Oct 1 — please confirm)."
            )
        elif forecast_cadence == 2:
            hint = "Synced HubSpot forecasts align to Feb/May/Aug/Nov quarters."
        elif dec_spike:
            hint = f"{dec_wins} of {total_won} won deals closed in Dec vs. {jan_wins} in Jan (looks like a calendar fiscal year)."
        elif jan_spike:
            hint = f"{jan_wins} of {total_won} won deals closed in Jan vs. {dec_wins} in Dec (looks like a Feb 1 fiscal year)."
        else:
            hint = f"Currently defaulting to {describe_fy_start(inferred)} because HubSpot does not expose a universal fiscal-year setting."

        recommended_first = 1 if (forecast_cadence == 1 or dec_spike) else inferred
        ordered_opts = sorted(
            _FY_OPTIONS,
            key=lambda pair: (0 if pair[0] == recommended_first else 1, pair[0]),
        )
        question = {
            "id": "fiscal_year",
            "topic": "Fiscal year start",
            "priority": 2,
            "prompt": f"When does your fiscal year start? {hint}",
            "evidence": evidence,
            "options": [
                {
                    "label": label,
                    "value": month,
                    "patch": {"fiscal_year_start_month": month},
                }
                for month, label in ordered_opts
            ],
        }
    return inferred, evidence, question


def _audit_revenue_and_currency(
    pipeline_deals: Sequence[Mapping[str, Any]],
    field_catalog: Sequence[Mapping[str, Any]],
    *,
    company_currency: str | None = None,
) -> tuple[str, str | None, dict[str, Any], list[dict[str, Any]]]:
    """Audit amount vs home-currency vs custom ARR/ACV fields and multi-currency exposure."""
    clean_company_cc: str | None = None
    if isinstance(company_currency, str):
        cand = company_currency.strip().upper()
        if CURRENCY_CODE_RE.fullmatch(cand):
            clean_company_cc = cand

    deal_count = len(pipeline_deals)
    if deal_count == 0:
        return (
            DEFAULT_REVENUE_FIELD,
            clean_company_cc,
            {"deal_count": 0, "currencies": [], "company_currency": clean_company_cc},
            [],
        )

    currencies: Counter[str] = Counter()
    amount_vals: list[Decimal] = []
    home_vals: list[Decimal] = []

    for deal in pipeline_deals:
        cf = deal.get("custom_fields") if isinstance(deal.get("custom_fields"), Mapping) else {}
        rf = deal.get("revenue_fields") if isinstance(deal.get("revenue_fields"), Mapping) else {}
        for key in ("deal_currency_code", "currency"):
            raw_cc = cf.get(key) or rf.get(key)
            if isinstance(raw_cc, str):
                cc = raw_cc.strip().upper()
                if CURRENCY_CODE_RE.fullmatch(cc):
                    currencies[cc] += 1
                    break
        amt = extract_deal_revenue_amount(deal, "amount")
        if amt is not None:
            amount_vals.append(amt)
        home = extract_deal_revenue_amount(deal, "amount_in_home_currency")
        if home is not None:
            home_vals.append(home)

    amount_fill = round((len(amount_vals) / deal_count) * 100.0, 1)
    amount_total = sum(amount_vals, Decimal(0))
    home_fill = round((len(home_vals) / deal_count) * 100.0, 1)
    home_total = sum(home_vals, Decimal(0))

    distinct_currencies = sorted(currencies)
    inferred_currency: str | None = (
        distinct_currencies[0]
        if len(distinct_currencies) == 1
        else (clean_company_cc if len(distinct_currencies) == 0 else None)
    )
    inferred_field = DEFAULT_REVENUE_FIELD
    questions: list[dict[str, Any]] = []

    # Check multi-currency first (highest severity — adding EUR + USD corrupts every total).
    if len(distinct_currencies) > 1:
        home_coverage_of_priced = (len(home_vals) / len(amount_vals)) if amount_vals else 0.0
        if home_coverage_of_priced >= 0.8 and len(home_vals) >= 2:
            inferred_field = "amount_in_home_currency"
            questions.append({
                "id": "multi_currency",
                "topic": "Multi-currency normalization",
                "priority": 1,
                "prompt": (
                    f"Found {len(distinct_currencies)} deal currencies ({', '.join(distinct_currencies[:5])}). "
                    f"Using amount_in_home_currency ({home_fill:.0f}% filled) to avoid mixing currencies — confirm?"
                ),
                "evidence": {
                    "currencies": dict(currencies),
                    "amount_fill_pct": amount_fill,
                    "home_currency_fill_pct": home_fill,
                },
                "options": [
                    {
                        "label": "Use amount_in_home_currency (recommended)",
                        "value": "amount_in_home_currency",
                        "patch": {"revenue_field": "amount_in_home_currency"},
                    },
                    {
                        "label": "Use raw amount as-is",
                        "value": "amount",
                        "patch": {"revenue_field": "amount"},
                    },
                ],
            })
        else:
            questions.append({
                "id": "multi_currency",
                "topic": "Multi-currency warning",
                "priority": 1,
                "prompt": (
                    f"Found {len(distinct_currencies)} deal currencies ({', '.join(distinct_currencies[:5])}), "
                    f"but amount_in_home_currency is only {home_fill:.0f}% filled. Confirm home currency or primary revenue property."
                ),
                "evidence": {
                    "currencies": dict(currencies),
                    "amount_fill_pct": amount_fill,
                    "home_currency_fill_pct": home_fill,
                },
                "options": [
                    {
                        "label": "Use amount_in_home_currency where populated",
                        "value": "amount_in_home_currency",
                        "patch": {"revenue_field": "amount_in_home_currency"},
                    },
                    {
                        "label": "Keep amount",
                        "value": "amount",
                        "patch": {"revenue_field": "amount"},
                    },
                ],
            })

    # Inspect numeric custom deal fields that look like ARR / ACV / MRR / TCV.
    catalog_labels: dict[str, str] = {}
    numeric_candidates: set[str] = set()
    for row in field_catalog:
        if str(row.get("object_type") or "") != "deals":
            continue
        pname = str(row.get("property_name") or "").strip()
        if not pname or not PROP_NAME_RE.fullmatch(pname) or pname in STANDARD_REVENUE_FIELDS:
            continue
        label = str(row.get("label") or pname).strip()
        catalog_labels[pname] = label
        ftype = str(row.get("field_type") or "").strip().lower()
        if ftype == "number" and (_REVENUE_NAME_RE.search(pname) or _REVENUE_NAME_RE.search(label)):
            if not _NON_REVENUE_NAME_RE.search(pname):
                numeric_candidates.add(pname)

    # Also scan deal custom_fields directly in case field_catalog hasn't refreshed yet.
    for deal in pipeline_deals:
        cf = deal.get("custom_fields")
        if not isinstance(cf, Mapping):
            continue
        for pname in cf:
            if (
                isinstance(pname, str)
                and PROP_NAME_RE.fullmatch(pname)
                and pname not in STANDARD_REVENUE_FIELDS
                and _REVENUE_NAME_RE.search(pname)
                and not _NON_REVENUE_NAME_RE.search(pname)
            ):
                numeric_candidates.add(pname)

    candidate_stats: list[dict[str, Any]] = []
    for pname in sorted(numeric_candidates):
        vals = [
            v
            for d in pipeline_deals
            if (v := extract_deal_revenue_amount(d, f"custom_fields.{pname}")) is not None
        ]
        if len(vals) < 3:
            continue
        fill_pct = round((len(vals) / deal_count) * 100.0, 1)
        total = sum(vals, Decimal(0))
        med = Decimal(str(median(vals)))
        candidate_stats.append({
            "field": f"custom_fields.{pname}",
            "property": pname,
            "label": catalog_labels.get(pname, pname),
            "filled_count": len(vals),
            "fill_rate_pct": fill_pct,
            "total": float(total),
            "median": float(med),
        })

    candidate_stats.sort(key=lambda c: (-c["fill_rate_pct"], -c["filled_count"], c["property"]))

    if candidate_stats and inferred_field == DEFAULT_REVENUE_FIELD:
        top = candidate_stats[0]
        base_total = float(amount_total)
        top_total = top["total"]
        diverges = (
            base_total > 0
            and top_total > 0
            and abs(top_total - base_total) / max(base_total, top_total) >= 0.15
        )
        better_filled = amount_fill < 60.0 and top["fill_rate_pct"] >= 75.0
        if (top["fill_rate_pct"] >= 50.0 and diverges) or better_filled:
            questions.append({
                "id": "revenue_metric",
                "topic": "Primary revenue metric",
                "priority": 1,
                "prompt": (
                    f"Core `amount` is {amount_fill:.0f}% filled ({_format_money(amount_total)} total), "
                    f"while `{top['label']}` (`{top['property']}`) is {top['fill_rate_pct']:.0f}% filled "
                    f"({_format_money(top_total)} total). Which should drive Sales Analytics?"
                ),
                "evidence": {
                    "amount_fill_pct": amount_fill,
                    "amount_total": float(amount_total),
                    "top_candidate": top,
                },
                "options": [
                    {
                        "label": f"Use {top['label']} ({top['property']})",
                        "value": top["field"],
                        "patch": {"revenue_field": top["field"]},
                    },
                    {
                        "label": "Keep core HubSpot amount",
                        "value": "amount",
                        "patch": {"revenue_field": "amount"},
                    },
                ],
            })

    audit = {
        "deal_count": deal_count,
        "inferred_field": inferred_field,
        "inferred_currency": inferred_currency,
        "company_currency": clean_company_cc,
        "currencies": dict(currencies),
        "amount_fill_pct": amount_fill,
        "amount_total": float(amount_total),
        "home_currency_fill_pct": home_fill,
        "home_currency_total": float(home_total),
        "custom_revenue_candidates": candidate_stats[:5],
    }
    return inferred_field, inferred_currency, audit, questions


def _audit_pipelines_dealtypes_stages(
    pipeline_deals: Sequence[Mapping[str, Any]],
    pipelines: Sequence[Mapping[str, Any]],
    stages: Mapping[str, str] | Sequence[Mapping[str, Any]],
    active_pipeline_id: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Detect multiple active pipelines, mixed New/Renewal deal types, and junk stages."""
    questions: list[dict[str, Any]] = []

    # 1. Multiple active pipelines
    pipeline_rows: list[dict[str, Any]] = []
    for p in pipelines:
        pid = _clean_text(p.get("id"), 128)
        if not pid:
            continue
        plabel = _clean_text(p.get("label"), 128) or pid
        count = p.get("first_pass_deals")
        pipeline_rows.append({
            "id": pid,
            "label": plabel,
            "deal_count": int(count) if isinstance(count, int) and not isinstance(count, bool) else None,
        })

    active_pipe_row = next((p for p in pipeline_rows if p["id"] == active_pipeline_id), None)
    active_count = (
        active_pipe_row["deal_count"]
        if active_pipe_row and active_pipe_row["deal_count"] is not None
        else len(pipeline_deals)
    )
    secondary_active = [
        p for p in pipeline_rows
        if p["id"] != active_pipeline_id
        and p["deal_count"] is not None
        and p["deal_count"] >= max(10, int(active_count * 0.20))
    ]
    secondary_active.sort(key=lambda p: (-(p["deal_count"] or 0), p["label"]))
    if secondary_active and active_pipe_row:
        top_other = secondary_active[0]
        questions.append({
            "id": "pipeline_scope",
            "topic": "Primary sales pipeline",
            "priority": 4,
            "prompt": (
                f"Tracking '{active_pipe_row['label']}' ({active_count} deals), "
                f"and '{top_other['label']}' also has {top_other['deal_count']} active deals. "
                "Is this the right primary pipeline for Sales Analytics?"
            ),
            "evidence": {
                "active_pipeline": active_pipe_row,
                "secondary_pipelines": secondary_active[:3],
            },
            "options": [
                {
                    "label": f"Keep '{active_pipe_row['label']}'",
                    "value": active_pipe_row["id"],
                    "patch": {"default_pipeline_id": active_pipe_row["id"]},
                },
                *[
                    {
                        "label": f"Switch to '{p['label']}' ({p['deal_count']} deals)",
                        "value": p["id"],
                        "patch": {"default_pipeline_id": p["id"]},
                    }
                    for p in secondary_active[:2]
                ],
            ],
        })

    # 2. Mixed deal types (New Business + Renewals / Existing Business)
    won_deals = [
        d for d in pipeline_deals
        if str(d.get("dealstage") or "").strip().lower() == "closed won"
    ]
    new_count = 0
    existing_count = 0
    existing_amount = Decimal(0)
    total_won_amount = Decimal(0)
    existing_type_counts: Counter[str] = Counter()
    all_type_counts: Counter[str] = Counter()

    for deal in won_deals:
        raw_dt = _clean_text(deal.get("dealtype"), 80)
        amt = extract_deal_revenue_amount(deal, "amount") or Decimal(0)
        total_won_amount += amt
        if not raw_dt:
            continue
        low = raw_dt.lower()
        all_type_counts[low] += 1
        if low in _NEW_BUSINESS_TOKENS:
            new_count += 1
        elif _EXISTING_OR_RENEWAL_RE.search(low):
            existing_count += 1
            existing_amount += amt
            existing_type_counts[low] += 1

    existing_count_share = (existing_count / len(won_deals)) if won_deals else 0.0
    existing_dollar_share = (
        float(existing_amount / total_won_amount) if total_won_amount > 0 else 0.0
    )
    if (
        new_count >= 1
        and existing_count >= 3
        and (existing_count_share >= 0.15 or existing_dollar_share >= 0.15)
    ):
        existing_types = [k for k, _ in existing_type_counts.most_common(5)]
        pct_display = round(max(existing_count_share, existing_dollar_share) * 100.0)
        questions.append({
            "id": "deal_type_scope",
            "topic": "New business vs. renewals",
            "priority": 3,
            "prompt": (
                f"{existing_count} closed-won deals ({pct_display}% / {_format_money(existing_amount)}) "
                f"are tagged {', '.join(existing_types)}. Include them in bookings or focus on New Business?"
            ),
            "evidence": {
                "won_count": len(won_deals),
                "new_business_count": new_count,
                "existing_or_renewal_count": existing_count,
                "existing_or_renewal_amount": float(existing_amount),
                "existing_types": dict(existing_type_counts),
            },
            "options": [
                {
                    "label": f"Exclude {', '.join(existing_types)} (New Business focus)",
                    "value": "exclude_existing",
                    "patch": {"excluded_deal_types": existing_types},
                },
                {
                    "label": "Include all deal types",
                    "value": "include_all",
                    "patch": {"excluded_deal_types": []},
                },
            ],
        })

    # 3. Junk / non-sales stages (Duplicate, Disqualified, Test, Nurture)
    stage_label_by_id: dict[str, str] = {}
    if isinstance(stages, Mapping):
        for sid, slabel in stages.items():
            if sid is not None and slabel is not None:
                stage_label_by_id[str(sid)] = str(slabel)
    else:
        for item in stages:
            if isinstance(item, Mapping) and item.get("id") is not None:
                stage_label_by_id[str(item["id"])] = str(item.get("label") or item["id"])
    # Preserve raw HubSpot stage labels from pipeline metadata when stages_map normalized 0%/100% stages.
    for p in pipelines:
        if not isinstance(p, Mapping):
            continue
        for item in (p.get("stages") or ()):
            if isinstance(item, Mapping) and item.get("id") is not None and item.get("label"):
                raw_lbl = str(item["label"]).strip()
                if raw_lbl:
                    stage_label_by_id[str(item["id"])] = raw_lbl

    stage_deal_counts: Counter[str] = Counter()
    stage_display: dict[str, str] = {}
    for deal in pipeline_deals:
        sid = _clean_text(deal.get("dealstage_id"), 128)
        slabel = _clean_text(deal.get("dealstage"), 128)
        key = sid or slabel
        if not key:
            continue
        stage_deal_counts[key] += 1
        stage_display[key] = stage_label_by_id.get(key) or slabel or key

    suspect_stages: list[dict[str, Any]] = []
    for key, count in stage_deal_counts.most_common():
        label = stage_display.get(key, key)
        if _JUNK_STAGE_RE.search(label) or _JUNK_STAGE_RE.search(key):
            suspect_stages.append({"stage_id": key, "label": label, "deal_count": count})

    if suspect_stages:
        total_suspect = sum(s["deal_count"] for s in suspect_stages)
        names = ", ".join(f"'{s['label']}' ({s['deal_count']})" for s in suspect_stages[:3])
        questions.append({
            "id": "excluded_stages",
            "topic": "Non-sales / duplicate stages",
            "priority": 5,
            "prompt": (
                f"Found {total_suspect} deals in stages that look non-sales ({names}). "
                "Exclude them from win rates and pipeline metrics?"
            ),
            "evidence": {"suspect_stages": suspect_stages[:8]},
            "options": [
                {
                    "label": "Exclude these non-sales stages",
                    "value": "exclude_suspect",
                    "patch": {"excluded_stage_ids": [s["stage_id"] for s in suspect_stages]},
                },
                {
                    "label": "Keep all stages included",
                    "value": "keep_all",
                    "patch": {"excluded_stage_ids": []},
                },
            ],
        })

    audit = {
        "active_pipeline_id": active_pipeline_id,
        "pipeline_count": len(pipeline_rows),
        "secondary_active_pipelines": secondary_active[:3],
        "deal_types": dict(all_type_counts),
        "suspect_stages": suspect_stages[:8],
    }
    return audit, questions


def _intuit_dimension_mappings(
    pipeline_deals: Sequence[Mapping[str, Any]],
    companies: Sequence[Mapping[str, Any]],
    field_catalog: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Unify populated RevOps dimension discovery across deals, companies, and field catalog."""
    total_deals = len(pipeline_deals)
    if total_deals == 0:
        return {}

    company_by_id: dict[str, Mapping[str, Any]] = {
        str(c["hubspot_id"]): c for c in companies if c.get("hubspot_id") not in (None, "")
    }

    def deal_company(deal: Mapping[str, Any]) -> Mapping[str, Any] | None:
        cid = deal.get("primary_company_id")
        if not cid and isinstance(deal.get("revenue_fields"), Mapping):
            cid = deal["revenue_fields"].get("primary_company_id")
        return company_by_id.get(str(cid)) if cid else None

    catalog_by_obj: dict[str, list[Mapping[str, Any]]] = {"deals": [], "companies": []}
    for row in field_catalog:
        obj = str(row.get("object_type") or "")
        if obj in catalog_by_obj:
            catalog_by_obj[obj].append(row)

    def evaluate(source: str, label: str, extractor, *, max_distinct: int = 35) -> dict[str, Any] | None:
        counts: Counter[str] = Counter()
        filled = 0
        for deal in pipeline_deals:
            raw = extractor(deal)
            val = _clean_text(raw, 80)
            if val:
                filled += 1
                counts[val] += 1
        fill_pct = round((filled / total_deals) * 100.0, 1)
        distinct = len(counts)
        if fill_pct < 25.0 or distinct < 2 or distinct > max_distinct:
            return None
        return {
            "source": source,
            "label": label,
            "fill_rate_pct": fill_pct,
            "distinct_count": distinct,
            "top_values": [k for k, _ in counts.most_common(6)],
        }

    def custom_candidates(dim_key: str, max_distinct: int = 35) -> list[dict[str, Any]]:
        pat = _DIMENSION_PATTERNS[dim_key]
        found: list[dict[str, Any]] = []
        for obj_type in ("deals", "companies"):
            for row in catalog_by_obj[obj_type]:
                pname = str(row.get("property_name") or "").strip()
                plabel = str(row.get("label") or pname).strip()
                if not pname or not PROP_NAME_RE.fullmatch(pname):
                    continue
                if not (pat.search(pname) or pat.search(plabel)):
                    continue
                if obj_type == "deals":
                    res = evaluate(
                        f"deals.custom_fields.{pname}",
                        plabel,
                        lambda d, p=pname: (d.get("custom_fields") or {}).get(p)
                        if isinstance(d.get("custom_fields"), Mapping) else None,
                        max_distinct=max_distinct,
                    )
                else:
                    res = evaluate(
                        f"companies.custom_fields.{pname}",
                        plabel,
                        lambda d, p=pname: ((deal_company(d) or {}).get("custom_fields") or {}).get(p)
                        if isinstance((deal_company(d) or {}).get("custom_fields"), Mapping) else None,
                        max_distinct=max_distinct,
                    )
                if res:
                    found.append(res)
        found.sort(key=lambda c: (-c["fill_rate_pct"], c["distinct_count"], c["source"]))
        return found

    mappings: dict[str, dict[str, Any]] = {}

    # 1. segment: deals.segment -> custom segment/tier/market -> company employee band
    seg = (
        evaluate("deals.segment", "Segment", lambda d: d.get("segment"))
        or (custom_candidates("segment") or [None])[0]
        or evaluate(
            "companies.numberofemployees",
            "Company size",
            lambda d: _employee_band(
                (deal_company(d) or {}).get("numberofemployees")
                or (d.get("revenue_fields") or {}).get("company_size")
            ),
        )
    )
    if seg:
        mappings["segment"] = seg

    # 2. geo: custom geo/region/territory -> companies.state -> companies.country
    geo = (
        (custom_candidates("geo", max_distinct=60) or [None])[0]
        or evaluate(
            "companies.state",
            "Company state",
            lambda d: (deal_company(d) or {}).get("state"),
            max_distinct=60,
        )
        or evaluate(
            "companies.country",
            "Company country",
            lambda d: (deal_company(d) or {}).get("country"),
            max_distinct=60,
        )
    )
    if geo:
        mappings["geo"] = geo

    # 3. sales_motion: revenue_fields.sales_motion -> custom motion/channel -> deals.dealtype
    motion = (
        evaluate(
            "deals.revenue_fields.sales_motion",
            "Sales motion",
            lambda d: (d.get("revenue_fields") or {}).get("sales_motion")
            if isinstance(d.get("revenue_fields"), Mapping) else None,
        )
        or (custom_candidates("sales_motion") or [None])[0]
        or evaluate("deals.dealtype", "Deal type", lambda d: d.get("dealtype"))
    )
    if motion:
        mappings["sales_motion"] = motion

    # 4. use_case: revenue_fields.use_case -> custom use_case/product_line -> companies.industry
    use_case = (
        evaluate(
            "deals.revenue_fields.use_case",
            "Use case",
            lambda d: (d.get("revenue_fields") or {}).get("use_case")
            if isinstance(d.get("revenue_fields"), Mapping) else None,
        )
        or (custom_candidates("use_case") or [None])[0]
        or evaluate(
            "companies.industry",
            "Company industry",
            lambda d: (deal_company(d) or {}).get("industry")
            or ((d.get("revenue_fields") or {}).get("company_industry")
                if isinstance(d.get("revenue_fields"), Mapping) else None),
            max_distinct=50,
        )
    )
    if use_case:
        mappings["use_case"] = use_case

    # 5. lead_source: revenue_fields.original_source -> custom lead/original source
    lead_source = (
        evaluate(
            "deals.revenue_fields.original_source",
            "Original source",
            lambda d: (d.get("revenue_fields") or {}).get("original_source")
            if isinstance(d.get("revenue_fields"), Mapping) else None,
        )
        or (custom_candidates("lead_source") or [None])[0]
    )
    if lead_source:
        mappings["lead_source"] = lead_source

    return mappings


def _audit_owners_and_hygiene(
    pipeline_deals: Sequence[Mapping[str, Any]],
    reps: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """Inspect owner activity/non-sales accounts and date hygiene anomalies."""
    deals_by_owner: Counter[str] = Counter()
    created_day_counts: Counter[date] = Counter()
    negative_cycle_count = 0
    won_count = 0
    missing_amount_won = 0

    for deal in pipeline_deals:
        owner = str(deal.get("owner_email") or "").strip().lower()
        if owner:
            deals_by_owner[owner] += 1
        created = _deal_day(deal.get("createdate"))
        closed = _deal_day(deal.get("closedate"))
        if created is not None:
            created_day_counts[created] += 1
        if str(deal.get("dealstage") or "").strip().lower() == "closed won":
            won_count += 1
            if created is not None and closed is not None and created > closed:
                negative_cycle_count += 1
            if extract_deal_revenue_amount(deal, "amount") is None:
                missing_amount_won += 1

    active_owners = sorted(email for email, c in deals_by_owner.items() if c > 0)
    inactive_owners: list[str] = []
    suspected_non_sales: list[str] = []
    for rep in reps:
        email = str(rep.get("email") or "").strip().lower()
        name = str(rep.get("name") or "").strip()
        if not email:
            continue
        if deals_by_owner.get(email, 0) == 0:
            inactive_owners.append(email)
        if _NON_SALES_OWNER_RE.search(email) or (name and _NON_SALES_OWNER_RE.search(name)):
            suspected_non_sales.append(email)

    hygiene_notes: list[str] = []
    if negative_cycle_count > 0 and won_count > 0:
        hygiene_notes.append(
            f"{negative_cycle_count} of {won_count} won deals have createdate after closedate "
            "(excluded from sales cycle rather than clamped to 0)."
        )
    if missing_amount_won > 0 and won_count > 0:
        hygiene_notes.append(
            f"{missing_amount_won} of {won_count} won deals have missing amount values."
        )
    if len(pipeline_deals) >= 20 and created_day_counts:
        peak_day, peak_count = created_day_counts.most_common(1)[0]
        if peak_count / len(pipeline_deals) >= 0.40:
            hygiene_notes.append(
                f"{peak_count} of {len(pipeline_deals)} deals share createdate {peak_day.isoformat()} "
                "(likely a CRM import; sales-cycle medians may reflect import dates)."
            )

    owner_audit = {
        "total_reps": len(reps),
        "active_owner_count": len(active_owners),
        "inactive_owner_count": len(inactive_owners),
        "suspected_non_sales_owners": sorted(set(suspected_non_sales))[:15],
        "negative_cycle_won_count": negative_cycle_count,
        "missing_amount_won_count": missing_amount_won,
    }
    return owner_audit, hygiene_notes


def _percentile(sorted_vals: Sequence[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac, 2)


def _portal_fingerprint(
    pipeline_deals: Sequence[Mapping[str, Any]],
    field_catalog: Sequence[Mapping[str, Any]],
    rev_field: str,
    currency_count: int,
) -> dict[str, Any]:
    """Zero-PII structural shape metrics (ACV distribution, cycle, open pipe, schema size)."""
    won_amounts: list[float] = []
    all_amounts: list[float] = []
    won_cycles: list[float] = []
    open_pipeline = Decimal(0)
    for deal in pipeline_deals:
        stage_low = str(deal.get("dealstage") or "").strip().lower()
        amt = extract_deal_revenue_amount(deal, rev_field)
        if amt is None and rev_field != DEFAULT_REVENUE_FIELD:
            amt = extract_deal_revenue_amount(deal, DEFAULT_REVENUE_FIELD)
        if amt is not None:
            all_amounts.append(float(amt))
            if stage_low == "closed won":
                won_amounts.append(float(amt))
            elif stage_low != "closed lost":
                open_pipeline += amt
        if stage_low == "closed won":
            created = _deal_day(deal.get("createdate"))
            closed = _deal_day(deal.get("closedate"))
            if created is not None and closed is not None and closed >= created:
                won_cycles.append(float((closed - created).days))

    acv_sample = sorted(won_amounts if len(won_amounts) >= 3 else all_amounts)
    won_cycles.sort()
    deal_custom_fields = sum(1 for r in field_catalog if str(r.get("object_type") or "") == "deals")
    return {
        "acv_p10": _percentile(acv_sample, 0.10),
        "acv_p50": _percentile(acv_sample, 0.50),
        "acv_p90": _percentile(acv_sample, 0.90),
        "cycle_days_p50": _percentile(won_cycles, 0.50),
        "open_pipeline_total": float(open_pipeline),
        "custom_field_count": deal_custom_fields,
        "currency_count": currency_count,
    }


def _normalize_corporate_domain(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    if not text or " " in text:
        return None
    for prefix in ("https://", "http://"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rstrip(".")
    if text.startswith("www."):
        text = text[4:]
    if not text or len(text) > 128 or not _DOMAIN_RE.fullmatch(text):
        return None
    tld = text.rsplit(".", 1)[-1]
    if len(tld) < 2 or tld.isdigit() or text in _FREEMAIL_OR_GENERIC_DOMAINS:
        return None
    return text


def _deduce_company_domain(
    workspace_name: str | None,
    reps: Sequence[Mapping[str, Any]],
    pipeline_deals: Sequence[Mapping[str, Any]],
) -> tuple[str | None, str | None]:
    """Deduce the workspace's corporate domain from HubSpot hub_domain or owner email consensus."""
    hub_dom = _normalize_corporate_domain(workspace_name)
    if hub_dom:
        return hub_dom, "workspace_hub_domain"

    active_emails = {
        str(d.get("owner_email") or "").strip().lower()
        for d in pipeline_deals
        if d.get("owner_email")
    }
    candidate_emails = sorted(active_emails) if active_emails else [
        str(r.get("email") or "").strip().lower()
        for r in reps
        if r.get("email")
    ]
    domain_counts: Counter[str] = Counter()
    for email in candidate_emails:
        if "@" not in email:
            continue
        dom = _normalize_corporate_domain(email.rsplit("@", 1)[-1])
        if dom:
            domain_counts[dom] += 1

    total = sum(domain_counts.values())
    if total == 0:
        return None, None
    top_dom, top_cnt = domain_counts.most_common(1)[0]
    if top_cnt / total > 0.5:
        return top_dom, "rep_emails"
    return None, None


def _infer_business_context(
    *,
    workspace_name: str | None,
    pipeline_deals: Sequence[Mapping[str, Any]],
    companies: Sequence[Mapping[str, Any]],
    reps: Sequence[Mapping[str, Any]],
    pipelines: Sequence[Mapping[str, Any]],
    stages: Mapping[str, str] | Sequence[Mapping[str, Any]],
    field_catalog: Sequence[Mapping[str, Any]],
    rev_evidence: Mapping[str, Any],
    scope_evidence: Mapping[str, Any],
    owner_evidence: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Infer lightweight, advisory company domain & business-model context from CRM structure.

    Strictly orientation-only: never drives math, thresholds, or exclusions. Confidence is
    capped at 'medium' so agents always validate assumptions against live data and the owner.
    """
    domain, domain_source = _deduce_company_domain(workspace_name, reps, pipeline_deals)
    active_owners = int(owner_evidence.get("active_owner_count") or 0) or int(owner_evidence.get("total_reps") or 0)
    if active_owners == 0:
        sales_team_tier = "unknown"
    elif active_owners <= 3:
        sales_team_tier = "small_team"
    elif active_owners <= 15:
        sales_team_tier = "growth"
    else:
        sales_team_tier = "scaleup"

    label_tokens: list[str] = []
    for p in pipelines:
        if isinstance(p, Mapping):
            if p.get("label"):
                label_tokens.append(str(p["label"]))
            for st in p.get("stages") or ():
                if isinstance(st, Mapping) and st.get("label"):
                    label_tokens.append(str(st["label"]))
    if isinstance(stages, Mapping):
        label_tokens.extend(str(v) for v in stages.values() if v)
    else:
        for st in stages:
            if isinstance(st, Mapping) and st.get("label"):
                label_tokens.append(str(st["label"]))
    for row in field_catalog:
        if str(row.get("object_type") or "") == "deals":
            if row.get("property_name"):
                label_tokens.append(str(row["property_name"]))
            if row.get("label"):
                label_tokens.append(str(row["label"]))
    schema_blob = " | ".join(label_tokens)

    acv_p50 = fingerprint.get("acv_p50")
    cycle_p50 = fingerprint.get("cycle_days_p50")
    recurring_signals: list[str] = []
    services_signals: list[str] = []
    plg_signals: list[str] = []
    enterprise_signals: list[str] = []

    if rev_evidence.get("custom_revenue_candidates"):
        recurring_signals.append("Custom recurring/ARR revenue field detected")
    deal_types = scope_evidence.get("deal_types") or {}
    if any(_EXISTING_OR_RENEWAL_RE.search(dt) for dt in deal_types) or any(
        _EXISTING_OR_RENEWAL_RE.search(str(p.get("label") or "")) for p in pipelines if isinstance(p, Mapping)
    ):
        recurring_signals.append("Renewal or expansion deal types/pipelines present")

    if _SERVICES_HINT_RE.search(schema_blob):
        services_signals.append("Services/SOW/retainer stage or property naming")
    if _PLG_HINT_RE.search(schema_blob):
        plg_signals.append("Self-serve/trial/PQL funnel naming")
    if isinstance(acv_p50, (int, float)) and acv_p50 < 10_000 and isinstance(cycle_p50, (int, float)) and cycle_p50 <= 14:
        plg_signals.append(f"High-velocity profile (median ACV {_format_money(acv_p50)}, {cycle_p50:g}d cycle)")

    if isinstance(acv_p50, (int, float)) and acv_p50 >= 75_000:
        enterprise_signals.append(f"High-ACV deals (median {_format_money(acv_p50)})")
    if isinstance(cycle_p50, (int, float)) and cycle_p50 >= 90:
        enterprise_signals.append(f"Long sales cycles (median {cycle_p50:g}d)")
    if len(rev_evidence.get("currencies") or {}) > 1:
        enterprise_signals.append("Multi-currency deal book")

    linked_companies = sum(
        1 for d in pipeline_deals
        if d.get("primary_company_id") or (isinstance(d.get("revenue_fields"), Mapping) and d["revenue_fields"].get("primary_company_id"))
    )
    company_link_rate = (linked_companies / len(pipeline_deals)) if pipeline_deals else 0.0

    ind_counts: Counter[str] = Counter()
    for c in companies:
        ind = _clean_text(c.get("industry"), 80)
        if ind:
            ind_counts[ind] += 1
    buyer_industries = [k for k, _ in ind_counts.most_common(3)]

    signals: list[str] = []
    if services_signals and not recurring_signals:
        model_hint = "services_agency"
        signals = services_signals
    elif len(plg_signals) >= 2 or (plg_signals and isinstance(acv_p50, (int, float)) and acv_p50 < 10_000):
        model_hint = "plg_high_velocity"
        signals = plg_signals
    elif recurring_signals and len(enterprise_signals) >= 2:
        model_hint = "enterprise_saas"
        signals = recurring_signals + enterprise_signals
    elif recurring_signals:
        model_hint = "saas_recurring"
        signals = recurring_signals
    elif len(enterprise_signals) >= 2:
        model_hint = "enterprise_b2b"
        signals = enterprise_signals
    elif company_link_rate >= 0.5 and len(pipeline_deals) >= 10:
        model_hint = "b2b_sales"
        signals = [f"{round(company_link_rate * 100)}% of deals linked to B2B company records"]
    else:
        model_hint = "unknown"
        signals = []

    confidence = "medium" if (model_hint != "unknown" and len(signals) >= 2) else "low"
    return {
        "company_domain": domain,
        "domain_source": domain_source,
        "sales_team_tier": sales_team_tier,
        "business_model_hint": model_hint,
        "confidence": confidence,
        "buyer_industries": buyer_industries,
        "signals": signals[:5],
    }


def validate_owner_business_context(
    existing: Mapping[str, Any] | None = None,
    *,
    company_domain: str | None = None,
    business_notes: str | None = None,
) -> dict[str, str]:
    """Validate and merge owner-supplied domain / business_notes overrides (zero-migration)."""
    out: dict[str, str] = {}
    if isinstance(existing, Mapping):
        if isinstance(existing.get("company_domain"), str) and existing["company_domain"].strip():
            out["company_domain"] = existing["company_domain"].strip().lower()
        if isinstance(existing.get("business_notes"), str) and existing["business_notes"].strip():
            out["business_notes"] = existing["business_notes"].strip()[:500]

    if company_domain is not None:
        if not isinstance(company_domain, str):
            raise ValueError("company_domain must be a string")
        if not company_domain.strip():
            out.pop("company_domain", None)
        else:
            norm = _normalize_corporate_domain(company_domain)
            if not norm:
                raise ValueError("company_domain must be a valid corporate domain such as acme.com")
            out["company_domain"] = norm

    if business_notes is not None:
        if not isinstance(business_notes, str):
            raise ValueError("business_notes must be a string")
        cleaned = _clean_text(business_notes, 500)
        if not cleaned:
            out.pop("business_notes", None)
        else:
            out["business_notes"] = cleaned

    return out


def apply_owner_business_context(
    business_context: Mapping[str, Any] | None,
    owner_context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay owner-confirmed domain/business_notes onto auto-inferred business_context."""
    merged = dict(business_context) if isinstance(business_context, Mapping) else {}
    if not isinstance(owner_context, Mapping):
        return merged
    if owner_context.get("company_domain"):
        merged["company_domain"] = owner_context["company_domain"]
        merged["domain_source"] = "owner_confirmed"
    if owner_context.get("business_notes"):
        merged["business_notes"] = owner_context["business_notes"]
    else:
        merged.pop("business_notes", None)
    return merged


def profile_portal(
    *,
    deals: Sequence[Mapping[str, Any]],
    companies: Sequence[Mapping[str, Any]] = (),
    reps: Sequence[Mapping[str, Any]] = (),
    pipelines: Sequence[Mapping[str, Any]] = (),
    stages: Mapping[str, str] | Sequence[Mapping[str, Any]] = (),
    forecasts: Sequence[Mapping[str, Any]] = (),
    field_catalog: Sequence[Mapping[str, Any]] = (),
    active_pipeline_id: str | None = None,
    as_of: date | None = None,
    existing_fy_start_month: int | None = None,
    company_currency: str | None = None,
    workspace_name: str | None = None,
) -> dict[str, Any]:
    """Run deterministic, read-only RevOps Portal Profiler over synced Postgres mirrors.

    Returns a JSON-serializable audit dict containing:
    - ``inferred_profile``: ready-to-persist ``workspace_semantic_profile`` fields
    - ``assumptions``: concise list of active inferred assumptions for Day-1 disclosure
    - ``questions``: at most 4 prioritized, evidence-backed calibration questions
    - ``hygiene_notes``: factual data-quality observations
    - ``summary``: short single-line banner string for light Day-1 UI
    - ``evidence`` / ``stats``: structured backing counts and fill rates
    """
    pipeline_deals = (
        [d for d in deals if str(d.get("pipeline_id") or "") == active_pipeline_id]
        if active_pipeline_id
        else list(deals)
    )
    if active_pipeline_id and not pipeline_deals and deals:
        pipeline_deals = list(deals)

    fy_start_month, fy_evidence, fy_question = _audit_fiscal_calendar(
        pipeline_deals, forecasts, existing_fy_start_month
    )
    rev_field, currency_code, rev_evidence, rev_questions = _audit_revenue_and_currency(
        pipeline_deals, field_catalog, company_currency=company_currency
    )
    scope_evidence, scope_questions = _audit_pipelines_dealtypes_stages(
        pipeline_deals, pipelines, stages, active_pipeline_id
    )
    dimension_mappings = _intuit_dimension_mappings(pipeline_deals, companies, field_catalog)
    owner_evidence, hygiene_notes = _audit_owners_and_hygiene(pipeline_deals, reps)

    all_questions: list[dict[str, Any]] = []
    all_questions.extend(rev_questions)
    if fy_question is not None:
        all_questions.append(fy_question)
    all_questions.extend(scope_questions)
    all_questions.sort(key=lambda q: (q["priority"], q["id"]))
    questions = all_questions[:MAX_CALIBRATION_QUESTIONS]

    # Flag needs_review when at least one high-impact ambiguity exists.
    has_high_impact = any(q["priority"] <= 3 for q in questions)
    status = "needs_review" if has_high_impact else "auto_inferred"

    inferred_profile = validate_semantic_profile({
        "fiscal_year_start_month": fy_start_month,
        "revenue_field": rev_field,
        "currency_code": currency_code,
        "default_pipeline_id": active_pipeline_id,
        "excluded_deal_types": [],
        "excluded_stage_ids": [],
        "excluded_owner_emails": [],
        "dimension_mappings": dimension_mappings,
        "status": status,
    })

    active_pipe_label = next(
        (_clean_text(p.get("label"), 128) for p in pipelines if str(p.get("id") or "") == active_pipeline_id),
        None,
    )
    assumptions = [f"Fiscal year starts {describe_fy_start(fy_start_month)}"]
    assumptions.append(f"Revenue metric: {rev_field}")
    if currency_code:
        assumptions.append(f"Currency: {currency_code}")
    elif len(rev_evidence.get("currencies") or {}) > 1:
        assumptions.append(
            f"Multiple currencies detected ({', '.join(sorted(rev_evidence['currencies'])[:4])})"
        )
    if active_pipe_label:
        assumptions.append(f"Pipeline: {active_pipe_label}")
    if dimension_mappings:
        assumptions.append(f"Auto-mapped dimensions: {', '.join(sorted(dimension_mappings))}")

    basis_parts = [describe_fy_start(fy_start_month), rev_field]
    if active_pipe_label:
        basis_parts.append(active_pipe_label)
    if questions:
        q_word = "check" if len(questions) == 1 else "checks"
        summary = f"Using {' · '.join(basis_parts)} — {len(questions)} quick {q_word} to tailor to your business."
    else:
        summary = f"Using {' · '.join(basis_parts)}."

    fingerprint = _portal_fingerprint(
        pipeline_deals,
        field_catalog,
        rev_field,
        len(rev_evidence.get("currencies") or {}),
    )
    business_context = _infer_business_context(
        workspace_name=workspace_name,
        pipeline_deals=pipeline_deals,
        companies=companies,
        reps=reps,
        pipelines=pipelines,
        stages=stages,
        field_catalog=field_catalog,
        rev_evidence=rev_evidence,
        scope_evidence=scope_evidence,
        owner_evidence=owner_evidence,
        fingerprint=fingerprint,
    )

    return {
        "inferred_profile": inferred_profile,
        "assumptions": assumptions,
        "questions": questions,
        "hygiene_notes": hygiene_notes,
        "summary": summary,
        "needs_review": status == "needs_review",
        "business_context": business_context,
        "evidence": {
            "fiscal_calendar": fy_evidence,
            "revenue": rev_evidence,
            "scope": scope_evidence,
            "owners": owner_evidence,
        },
        "stats": {
            "as_of": as_of.isoformat() if as_of else None,
            "deal_count": len(pipeline_deals),
            "total_synced_deals": len(deals),
            "company_count": len(companies),
            "rep_count": len(reps),
            "pipeline_count": len(pipelines),
            "mapped_dimension_count": len(dimension_mappings),
            **fingerprint,
        },
    }
