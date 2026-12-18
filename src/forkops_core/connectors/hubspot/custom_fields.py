"""Structured HubSpot custom property filtering, value capping, and field catalog helpers (F-11).

Default policy blocks ALL free-text ``string`` custom properties (eliminating fields like
``Champion``, ``Next Step``, or ``Decision Maker`` that commonly hold personal contact PII)
and auto-syncs only structured non-free-text RevOps property types (``number``,
``enumeration``, ``bool``/``boolean``, ``date``, ``datetime``) that pass the PII token
exclusion filter, plus essential standard revenue fields (``hs_arr``, ``hs_acv``, ``hs_mrr``,
``hs_tcv``, ``hs_analytics_source``) and allowlisted scalar deal activity rollups.

Operators can override this behavior via ``FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES``:
- Unset / empty: default structured non-free-text RevOps mode.
- ``none``: disable all custom property ingestion completely.
- Comma-separated exact internal property names: strict explicit allowlist (may include
  explicitly approved ``string`` properties).

Note: HubSpot owner work emails and display names are synced separately via ``owners``
into ``public.reps`` for quota, attribution, and forecast hierarchy scoping.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_CUSTOM_PROPERTIES = 100
MAX_VALUE_LENGTH = 500
MAX_LABEL_LENGTH = 200

# F-11: Free-text `string` properties are excluded by default; only structured non-free-text types auto-sync.
ALLOWED_PROPERTY_TYPES = frozenset({"enumeration", "number", "bool", "boolean", "date", "datetime"})
EXPLICIT_ALLOWLIST_PROPERTY_TYPES = ALLOWED_PROPERTY_TYPES | frozenset({"string"})
EXCLUDED_FIELD_TYPES = frozenset({"textarea", "html", "file", "phonenumber"})
_VALID_PROP_NAME_RE = re.compile(r"^[a-zA-Z0-9_]{1,128}\Z")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z0-9])([A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

CORE_COLUMNS_BY_OBJECT: dict[str, frozenset[str]] = {
    "deals": frozenset({
        "dealname", "amount", "closedate", "dealstage", "pipeline", "hubspot_owner_id",
        "dealtype", "createdate", "hs_createdate", "hs_lastmodifieddate", "hs_object_id",
        "forkops_fixture", "forkops_seed", "hs_forecast_category",
    }),
    "companies": frozenset({
        "name", "domain", "industry", "numberofemployees", "annualrevenue",
        "city", "state", "country", "zip",
        "createdate", "hs_createdate", "hs_lastmodifieddate", "hs_object_id",
    }),
    "products": frozenset({
        "name", "hs_sku", "price", "hs_billing_period", "description",
        "createdate", "hs_createdate", "hs_lastmodifieddate", "hs_object_id",
    }),
    "line_items": frozenset({
        "name", "quantity", "price", "amount", "discount", "hs_discount_percentage",
        "hs_billing_period", "hs_product_id",
        "createdate", "hs_createdate", "hs_lastmodifieddate", "hs_object_id",
    }),
    "quotes": frozenset({
        "hs_title", "title", "hs_status", "status", "hs_quote_amount", "amount",
        "hs_currency", "currency", "hs_expiration_date", "expiration_date",
        "hs_createdate", "createdate", "hs_lastmodifieddate", "hs_object_id",
    }),
    "forecasts": frozenset({
        "hubspot_owner_id", "hs_assigned_user_id", "owner_email",
        "hs_pipeline", "pipeline", "pipeline_id",
        "hs_start_datetime", "hs_period_start", "period_start",
        "hs_end_datetime", "hs_period_end", "period_end",
        "hs_forecast_type", "forecast_type", "hs_forecast_amount", "amount",
        "createdate", "hs_createdate", "hs_lastmodifieddate", "hs_object_id",
    }),
}

INTERNAL_NOISE_PREFIXES = (
    "hs_v2_", "hs_date_entered_", "hs_date_exited_", "hs_time_in_",
    "hs_merged_", "hs_pinned_", "hs_all_", "hs_user_ids_",
    "hs_unique_creation_key", "hs_object_source", "hs_read_only",
    "hs_shared_", "hs_was_imported", "hs_created_by_user_id", "hs_updated_by_user_id",
    "notes_last_", "notes_next_", "num_notes", "num_contacted_notes",
    "engagements_last_", "hs_latest_meeting_activity",
)

ALLOWED_DEAL_ACTIVITY_ROLLUP_FIELDS: dict[str, frozenset[str]] = {
    "notes_last_contacted": frozenset({"datetime", "date"}),
    "notes_last_updated": frozenset({"datetime", "date"}),
    "notes_next_activity_date": frozenset({"datetime", "date"}),
    "num_contacted_notes": frozenset({"number"}),
    "hs_latest_meeting_activity": frozenset({"datetime", "date"}),
}

EXCLUDED_TOKENS = frozenset({
    # Email / communication PII
    "email", "emails", "mailto",
    # Phone / messaging PII
    "phone", "phones", "telephone", "mobile", "mobilephone", "cellphone", "fax", "whatsapp", "sms",
    # Street address PII (city/state/country/postal_code are allowed B2B geo)
    "address", "addresses", "street", "apt", "apartment",
    # Government / tax / identity / financial PII
    "ssn", "sin", "tin", "ein", "dob", "birthdate", "passport", "iban", "cvv", "ccv",
    # Secrets / credentials / sensitive markers
    "secret", "secrets", "password", "passwd", "pwd", "token", "tokens", "apikey",
    "credential", "credentials", "bearer", "oauth", "hmac", "salt", "cipher",
    "hidden", "pii", "sensitive", "confidential",
    # Free-text notes / transcripts / recordings / descriptions
    "note", "notes", "transcript", "transcripts", "comment", "comments",
    "memo", "memos", "voicemail", "recording", "description", "descriptions",
    # Personal names / contact fields
    "firstname", "lastname", "fullname", "middlename", "salutation", "contact", "contacts",
})


@dataclass(frozen=True)
class CustomPropertySpec:
    name: str
    label: str
    field_type: str
    source_type: str
    is_custom: bool


def _tokenize(text: str) -> set[str]:
    spaced = _CAMEL_ACRONYM_RE.sub(r"\1 \2", str(text or ""))
    spaced = _CAMEL_LOWER_UPPER_RE.sub(r"\1 \2", spaced)
    return set(_TOKEN_RE.findall(spaced.lower()))


# F-11: Essential standard revenue fields (hs_analytics_source_data_1/_2 removed as free-text risk).
ESSENTIAL_STANDARD_PROPERTIES: dict[str, frozenset[str]] = {
    "deals": frozenset({
        "hs_arr",
        "hs_acv",
        "hs_mrr",
        "hs_tcv",
        "hs_analytics_source",
    }),
}

_HIGH_SIGNAL_REVOPS_RE = re.compile(
    r"(?:^|_|\b)(?:arr|acv|mrr|tcv|bookings?|contract_value|annual_value|recurring_revenue|"
    r"segment|tier|market|icp|geo|region|territory|theater|theatre|"
    r"sales_motion|motion|channel|use_case|product|solution|vertical|line_of_business|"
    r"source|currency|billing|renewal)(?:$|_|\b)",
    re.IGNORECASE,
)


def parse_allowed_custom_properties(env: Mapping[str, str] | None = None) -> frozenset[str] | None:
    """Parse ``FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES`` operator override (F-11).

    Returns:
      - ``None`` when unset/blank (use default structured non-free-text RevOps mode).
      - ``frozenset()`` when set to ``"none"`` (disable all custom property sync).
      - ``frozenset[str]`` of exact internal property names when configured.
    """
    environ = os.environ if env is None else env
    raw = environ.get("FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES")
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.lower() == "none":
        return frozenset()
    names: set[str] = set()
    for part in cleaned.split(","):
        prop = part.strip()
        if not prop:
            continue
        if not _VALID_PROP_NAME_RE.fullmatch(prop):
            raise ValueError(
                f"Invalid property name {prop!r} in FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES"
            )
        names.add(prop)
    return frozenset(names)


def is_property_allowed(
    object_type: str,
    prop: Mapping[str, Any],
    *,
    explicit_allowlist: frozenset[str] | None = None,
) -> bool:
    """Return True iff the HubSpot property schema passes ForkOps's structured property filter (F-11)."""
    name = str(prop.get("name") or "").strip()
    if not name or not _VALID_PROP_NAME_RE.fullmatch(name):
        return False
    if prop.get("archived") or prop.get("hidden"):
        return False
    if name in CORE_COLUMNS_BY_OBJECT.get(object_type, frozenset()):
        return False

    ptype = str(prop.get("type") or "").strip().lower()
    ftype = str(prop.get("fieldType") or "").strip().lower()
    if ftype in EXCLUDED_FIELD_TYPES:
        return False

    if explicit_allowlist is not None:
        if name not in explicit_allowlist:
            return False
        if ptype not in EXPLICIT_ALLOWLIST_PROPERTY_TYPES:
            return False
        tokens = (
            _tokenize(name)
            | _tokenize(str(prop.get("label") or ""))
            | _tokenize(str(prop.get("groupName") or ""))
        )
        if tokens & EXCLUDED_TOKENS:
            return False
        return True

    # Default mode: strictly block free-text `string` custom properties.
    if ptype not in ALLOWED_PROPERTY_TYPES:
        return False

    # Allowlisted scalar deal activity rollups bypass noise/note token blocks.
    if object_type == "deals" and name in ALLOWED_DEAL_ACTIVITY_ROLLUP_FIELDS:
        return ptype in ALLOWED_DEAL_ACTIVITY_ROLLUP_FIELDS[name]

    essential = ESSENTIAL_STANDARD_PROPERTIES.get(object_type, frozenset())
    if name in essential:
        return True

    if name.startswith(INTERNAL_NOISE_PREFIXES):
        return False

    tokens = (
        _tokenize(name)
        | _tokenize(str(prop.get("label") or ""))
        | _tokenize(str(prop.get("groupName") or ""))
    )
    if tokens & EXCLUDED_TOKENS:
        return False
    return True


def select_safe_custom_properties(
    object_type: str,
    raw_properties: Sequence[Mapping[str, Any]],
    *,
    limit: int = MAX_CUSTOM_PROPERTIES,
    env: Mapping[str, str] | None = None,
    explicit_allowlist: frozenset[str] | None = None,
) -> tuple[CustomPropertySpec, ...]:
    """Select up to `limit` structured non-free-text RevOps properties (or explicit operator allowlist)."""
    eff_allowlist = (
        explicit_allowlist
        if explicit_allowlist is not None
        else parse_allowed_custom_properties(env)
    )
    if eff_allowlist is not None and not eff_allowlist:
        return ()

    specs: list[CustomPropertySpec] = []
    seen: set[str] = set()
    for prop in raw_properties:
        if not isinstance(prop, Mapping) or not is_property_allowed(
            object_type,
            prop,
            explicit_allowlist=eff_allowlist,
        ):
            continue
        name = str(prop["name"]).strip()
        if name in seen:
            continue
        seen.add(name)
        label = str(prop.get("label") or name).strip()[:MAX_LABEL_LENGTH]
        specs.append(
            CustomPropertySpec(
                name=name,
                label=label,
                field_type=str(prop.get("fieldType") or "").strip().lower(),
                source_type=str(prop.get("type") or "").strip().lower(),
                is_custom=not bool(prop.get("hubspotDefined", False)),
            )
        )

    essential = ESSENTIAL_STANDARD_PROPERTIES.get(object_type, frozenset())

    def _priority(spec: CustomPropertySpec) -> tuple[int, str]:
        if spec.name in essential or spec.name in ALLOWED_DEAL_ACTIVITY_ROLLUP_FIELDS:
            return (0, spec.name)
        if spec.is_custom and (
            _HIGH_SIGNAL_REVOPS_RE.search(spec.name) or _HIGH_SIGNAL_REVOPS_RE.search(spec.label)
        ):
            return (1, spec.name)
        if spec.is_custom:
            return (2, spec.name)
        return (3, spec.name)

    specs.sort(key=_priority)
    return tuple(specs[:limit])


def sanitize_custom_value(raw: Any, source_type: str) -> Any:
    if raw is None or raw == "":
        return None
    st = source_type.lower()
    if st in {"bool", "boolean"}:
        if isinstance(raw, bool):
            return raw
        low = str(raw).strip().lower()
        if low in {"true", "1", "yes"}:
            return True
        if low in {"false", "0", "no"}:
            return False
        return None
    if st == "number":
        if isinstance(raw, bool):
            return None
        try:
            d = Decimal(str(raw).strip())
            if not d.is_finite():
                return None
            f = float(d)
            return f if math.isfinite(f) else None
        except (InvalidOperation, ValueError):
            return None
    if st in {"date", "datetime"}:
        if isinstance(raw, datetime):
            return raw.astimezone(UTC).isoformat()
        if isinstance(raw, date):
            return raw.isoformat()
        txt = str(raw).strip()
        if txt.isdigit():
            try:
                return datetime.fromtimestamp(int(txt) / 1000.0, tz=UTC).isoformat()
            except (OverflowError, OSError, ValueError):
                return None
        return txt[:64] if txt else None
    text = str(raw).strip()
    return text[:MAX_VALUE_LENGTH] if text else None


def extract_custom_fields(
    properties: Mapping[str, Any],
    specs: Sequence[CustomPropertySpec],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for spec in specs:
        if spec.name not in properties:
            continue
        val = sanitize_custom_value(properties.get(spec.name), spec.source_type)
        if val is not None:
            out[spec.name] = val
    return out
