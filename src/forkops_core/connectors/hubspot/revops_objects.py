"""Pure HubSpot object normalizers (B2B firmographics only; zero personal contact PII)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.connectors.hubspot.client import parse_hubspot_timestamp, validate_currency_code
from forkops_core.connectors.hubspot.custom_fields import CustomPropertySpec, extract_custom_fields
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    fiscal_month_for_date,
    fiscal_quarter_for_date,
    resolve_zone,
)

_MAX_GOAL_TARGET_AMOUNT = Decimal("100000000000000")

_DEAL_GOAL_OBJECTS = frozenset({"0-3", "deals", "deal"})
_DEFAULT_GOAL_REVENUE_PROPS = frozenset({
    "amount",
    "amount_in_home_currency",
    "hs_closed_amount",
    "hs_closed_amount_in_home_currency",
})


def _clean_text(value: Any, *, max_len: int = 240) -> str | None:
    if value is None:
        return None
    txt = str(value).strip()
    return txt[:max_len] if txt else None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    txt = str(value).strip()
    if not txt:
        return None
    try:
        dec = Decimal(txt)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _parse_int32(value: Any) -> int | None:
    dec = _parse_decimal(value)
    if dec is None:
        return None
    n = int(dec)
    return n if -2_147_483_648 <= n <= 2_147_483_647 else None


def _parse_date(value: Any) -> date | None:
    dt = parse_hubspot_timestamp(value)
    return dt.date() if dt is not None else None


def classify_stage(stage_label: str | None, metadata: Mapping[str, Any] | None = None) -> str:
    meta = metadata or {}
    is_closed = str(meta.get("isClosed") or "").strip().lower() == "true"
    prob = _parse_decimal(meta.get("probability"))
    low = str(stage_label or "").strip().lower()
    if low in {"closed won", "closedwon"} or (is_closed and prob is not None and prob >= Decimal("1")):
        return "closed_won"
    if low in {"closed lost", "closedlost"} or (is_closed and (prob is None or prob == Decimal("0"))):
        return "closed_lost"
    return "open"


def normalize_pipeline_stages(
    raw_pipelines: Sequence[Mapping[str, Any]],
    *,
    default_pipeline_id: str | None = None,
    synced_at: datetime,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, pipe in enumerate(raw_pipelines):
        pid = _clean_text(pipe.get("id"), max_len=128)
        if not pid:
            continue
        plabel = _clean_text(pipe.get("label"), max_len=160) or pid
        is_default = (pid == default_pipeline_id) if default_pipeline_id else (idx == 0)
        for s_idx, st in enumerate(pipe.get("stages") or ()):
            sid = _clean_text(st.get("id"), max_len=128)
            if not sid:
                continue
            slabel = _clean_text(st.get("label"), max_len=160) or sid
            meta = st.get("metadata") if isinstance(st.get("metadata"), Mapping) else {}
            order_val = _parse_int32(st.get("displayOrder"))
            rows.append({
                "pipeline_id": pid,
                "stage_id": sid,
                "pipeline_label": plabel,
                "stage_label": slabel,
                "display_order": order_val if order_val is not None else s_idx,
                "stage_class": classify_stage(slabel, meta),
                "probability": _parse_decimal(meta.get("probability")),
                "is_default_pipeline": is_default,
                "synced_at": synced_at,
            })
    return rows


def normalize_owner(raw: Mapping[str, Any], *, synced_at: datetime) -> dict[str, Any] | None:
    email = _clean_text(raw.get("email"), max_len=240)
    if not email:
        return None
    email = email.lower()
    first = _clean_text(raw.get("firstName"), max_len=80) or ""
    last = _clean_text(raw.get("lastName"), max_len=80) or ""
    full = f"{first} {last}".strip() or email
    return {
        "email": email,
        "hubspot_owner_id": _clean_text(raw.get("id"), max_len=128),
        "name": full,
        "is_active": not bool(raw.get("archived", False)),
        "synced_at": synced_at,
    }


def _extract_primary_company_id(raw: Mapping[str, Any]) -> str | None:
    assocs = raw.get("associations")
    if not isinstance(assocs, Mapping):
        return None
    companies = assocs.get("companies")
    if not isinstance(companies, Mapping):
        return None
    items = companies.get("results")
    if not isinstance(items, list) or not items:
        return None
    for item in items:
        if isinstance(item, Mapping) and str(item.get("type") or "").lower() == "deal_to_company":
            cid = _clean_text(item.get("id"), max_len=128)
            if cid:
                return cid
    first = items[0]
    return _clean_text(first.get("id"), max_len=128) if isinstance(first, Mapping) else None


def normalize_deal(
    raw: Mapping[str, Any],
    *,
    owners_by_id: Mapping[str, str],
    stage_labels: Mapping[tuple[str, str], str],
    default_pipeline_id: str | None,
    custom_specs: Sequence[CustomPropertySpec] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    pipeline_id = _clean_text(props.get("pipeline"), max_len=128) or "default"
    stage_id = _clean_text(props.get("dealstage"), max_len=128)
    stage_label = stage_labels.get((pipeline_id, stage_id or ""), stage_id)
    owner_id = _clean_text(props.get("hubspot_owner_id"), max_len=128)
    owner_email = owners_by_id.get(owner_id) if owner_id else None
    amount = _parse_decimal(props.get("amount"))
    home_amount = _parse_decimal(props.get("amount_in_home_currency"))
    primary_company_id = _extract_primary_company_id(raw)

    rev_fields: dict[str, Any] = {}
    if amount is not None:
        rev_fields["amount"] = str(amount)
    if home_amount is not None:
        rev_fields["amount_in_home_currency"] = str(home_amount)
    if props.get("deal_currency_code"):
        code = validate_currency_code(props.get("deal_currency_code"))
        if code:
            rev_fields["deal_currency_code"] = code
    if primary_company_id:
        rev_fields["primary_company_id"] = primary_company_id

    custom = extract_custom_fields(props, custom_specs)
    segment_val = _clean_text(custom.get("segment") or props.get("segment"), max_len=128)

    return {
        "hubspot_id": hid,
        "dealname": _clean_text(props.get("dealname"), max_len=240),
        "amount": amount,
        "closedate": parse_hubspot_timestamp(props.get("closedate")),
        "createdate": parse_hubspot_timestamp(props.get("createdate")),
        "dealstage_id": stage_id,
        "dealstage": stage_label,
        "pipeline_id": pipeline_id,
        "is_default_pipeline": (pipeline_id == default_pipeline_id) if default_pipeline_id else True,
        "owner_id": owner_id,
        "owner_email": owner_email,
        "dealtype": _clean_text(props.get("dealtype"), max_len=128),
        "forecast_category": _clean_text(props.get("hs_forecast_category"), max_len=64),
        "segment": segment_val,
        "primary_company_id": primary_company_id,
        "revenue_fields": rev_fields,
        "custom_fields": custom,
        "is_fixture": str(props.get("forkops_fixture") or "").strip().lower() == "true",
        "is_seed": str(props.get("forkops_seed") or "").strip().lower() == "true",
        "lastmodified": parse_hubspot_timestamp(props.get("hs_lastmodifieddate")),
        "synced_at": synced_at,
    }


def normalize_company(
    raw: Mapping[str, Any],
    *,
    custom_specs: Sequence[CustomPropertySpec] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    """Normalize B2B company firmographics ONLY (never street address or contact PII)."""
    if raw.get("archived"):
        return None
    hid = _clean_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    return {
        "hubspot_id": hid,
        "name": _clean_text(props.get("name"), max_len=240),
        "domain": _clean_text(props.get("domain"), max_len=240),
        "industry": _clean_text(props.get("industry"), max_len=160),
        "numberofemployees": _parse_int32(props.get("numberofemployees")),
        "annualrevenue": _parse_decimal(props.get("annualrevenue")),
        "city": _clean_text(props.get("city"), max_len=128),
        "state": _clean_text(props.get("state"), max_len=128),
        "country": _clean_text(props.get("country"), max_len=128),
        "postal_code": _clean_text(props.get("zip"), max_len=32),
        "custom_fields": extract_custom_fields(props, custom_specs),
        "synced_at": synced_at,
    }


def _resolve_goal_target_period(
    start_at: datetime,
    end_at: datetime,
    *,
    timezone_name: str,
    fy_start_month: int,
) -> str:
    """Resolve HubSpot goal start/end timestamps to a fiscal month (single-month) or quarter."""
    start_utc = start_at.astimezone(UTC)
    end_utc = end_at.astimezone(UTC)
    start_is_utc_midnight = start_utc.time() == time(0, 0)
    end_is_utc_boundary = (
        end_utc.time() == time(0, 0)
        or (end_utc.hour == 23 and end_utc.minute == 59 and end_utc.second == 59)
    )

    if start_is_utc_midnight and end_is_utc_boundary:
        # Date-only UTC calendar boundaries (e.g. 2026-11-01T00:00:00Z..2026-11-30T23:59:59Z
        # or half-open 2026-11-01T00:00:00Z..2026-12-01T00:00:00Z) must not shift backward
        # across month/quarter lines in western workspace timezones.
        eff_start = start_utc.date()
        if end_utc > start_utc and end_utc.time() == time(0, 0):
            eff_end = (end_utc - timedelta(seconds=1)).date()
        else:
            eff_end = end_utc.date()
    else:
        tz = resolve_zone(timezone_name)
        start_local = start_utc.astimezone(tz)
        end_local = end_utc.astimezone(tz)
        eff_start = start_local.date()
        if end_local > start_local and end_local.time() == time(0, 0):
            eff_end = (end_local - timedelta(seconds=1)).date()
        else:
            eff_end = end_local.date()

    if (eff_start.year, eff_start.month) == (eff_end.year, eff_end.month):
        return fiscal_month_for_date(eff_start, fy_start_month=fy_start_month)
    return fiscal_quarter_for_date(eff_start, fy_start_month=fy_start_month)


def normalize_goal_target(
    raw: Mapping[str, Any],
    *,
    owners_by_id: Mapping[str, str],
    timezone_name: str,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    allowed_revenue_props: frozenset[str] = _DEFAULT_GOAL_REVENUE_PROPS,
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    obj = str(props.get("hs_kpi_object_type_id") or "").strip().lower()
    prop = str(props.get("hs_kpi_property_name") or "").strip().lower()
    metric_type = str(props.get("hs_kpi_metric_type") or "").strip().upper()
    target_amount = _parse_decimal(props.get("hs_target_amount"))
    start_at = parse_hubspot_timestamp(props.get("hs_start_datetime"))
    end_at = parse_hubspot_timestamp(props.get("hs_end_datetime"))

    if (
        target_amount is None
        or target_amount <= 0
        or target_amount >= _MAX_GOAL_TARGET_AMOUNT
        or start_at is None
        or end_at is None
        or end_at < start_at
    ):
        return None
    if obj and obj not in _DEAL_GOAL_OBJECTS:
        return None
    if not prop or prop not in allowed_revenue_props:
        return None
    if metric_type and metric_type != "SUM":
        return None

    owner_id = _clean_text(props.get("hubspot_owner_id"), max_len=128)
    owner_email = owners_by_id.get(owner_id) if owner_id else None
    period = _resolve_goal_target_period(
        start_at,
        end_at,
        timezone_name=timezone_name,
        fy_start_month=fy_start_month,
    )

    return {
        "hubspot_id": hid,
        "goal_name": _clean_text(props.get("hs_goal_name"), max_len=240),
        "owner_id": owner_id,
        "owner_email": owner_email,
        "pipeline_id": _clean_text(props.get("hs_pipeline"), max_len=128),
        "period": period,
        "metric": "closed_won",
        "target_amount": target_amount,
        "currency_code": validate_currency_code(props.get("hs_goal_target_currency_code")),
        "start_datetime": start_at,
        "end_datetime": end_at,
        "raw_properties": {k: v for k, v in props.items() if v is not None},
        "synced_at": synced_at,
    }


def normalize_product(
    raw: Mapping[str, Any],
    *,
    custom_specs: Sequence[CustomPropertySpec] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    return {
        "hubspot_id": hid,
        "name": _clean_text(props.get("name"), max_len=240),
        "hs_sku": _clean_text(props.get("hs_sku"), max_len=128),
        "price": _parse_decimal(props.get("price")),
        "hs_billing_period": _clean_text(props.get("hs_billing_period"), max_len=64),
        "description": None,  # F-11: Drop unused free-text products.description (ABI column preserved as NULL).
        "custom_fields": extract_custom_fields(props, custom_specs),
        "synced_at": synced_at,
    }


def normalize_forecast_object(
    raw: Mapping[str, Any],
    *,
    owners_by_id: Mapping[str, str],
    custom_specs: Sequence[CustomPropertySpec] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    owner_id = _clean_text(props.get("hubspot_owner_id") or props.get("hs_assigned_user_id"), max_len=128)
    owner_email = owners_by_id.get(owner_id) if owner_id else _clean_text(props.get("owner_email"), max_len=240)
    return {
        "hubspot_id": hid,
        "owner_email": owner_email.lower() if owner_email else None,
        "pipeline_id": _clean_text(props.get("hs_pipeline") or props.get("pipeline"), max_len=128),
        "period_start": _parse_date(props.get("hs_start_datetime") or props.get("period_start")),
        "period_end": _parse_date(props.get("hs_end_datetime") or props.get("period_end")),
        "forecast_type": _clean_text(props.get("hs_forecast_type") or props.get("forecast_type"), max_len=64),
        "amount": _parse_decimal(props.get("hs_forecast_amount") or props.get("amount")),
        "custom_fields": extract_custom_fields(props, custom_specs),
        "synced_at": synced_at,
    }
