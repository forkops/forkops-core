"""HubSpot `SourceConnector` driver implementation over `ReadOnlyHubSpot`."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx

from forkops_core.connectors.hubspot.client import (
    COMPANY_B2B_PROPERTIES,
    DEAL_CORE_PROPERTIES,
    HISTORY_PROPERTIES,
    MAX_PAGINATION_PAGES,
    AccountRateLimiter,
    HubSpotError,
    HubSpotPermissionError,
    ReadOnlyHubSpot,
    parse_hubspot_timestamp,
)
from forkops_core.connectors.hubspot.custom_fields import (
    CustomPropertySpec,
    select_safe_custom_properties,
)
from forkops_core.protocols.connector import (
    AuthAdapter,
    ConnectorCapabilities,
    ObjectType,
    PortalProfileSeed,
    SyncBatch,
)


def _cursor_to_ms(cursor: str | None, since: datetime | None) -> int | None:
    if cursor is not None and str(cursor).strip().isdigit():
        return int(str(cursor).strip())
    if since is not None:
        return int(since.timestamp() * 1000)
    return None


def _max_modified_ms(records: Sequence[Mapping[str, Any]]) -> tuple[str | None, datetime | None]:
    max_dt: datetime | None = None
    for rec in records:
        props = rec.get("properties") if isinstance(rec.get("properties"), Mapping) else {}
        dt = parse_hubspot_timestamp(props.get("hs_lastmodifieddate"))
        if dt is not None and (max_dt is None or dt > max_dt):
            max_dt = dt
    if max_dt is None:
        return None, None
    return str(int(max_dt.timestamp() * 1000)), max_dt


class HubSpotConnector:
    """Strictly read-only HubSpot 2026-09 driver implementing `SourceConnector`."""

    connector_id = "hubspot"
    capabilities = ConnectorCapabilities(
        supports_incremental_cursor=True,
        supports_property_history=True,
        supports_native_goals=True,
        supports_deletion_reconcile=True,
        supported_objects=frozenset({"deals", "companies", "products", "line_items", "quotes", "forecasts", "goals"}),
        is_warehouse_source=False,
    )

    def __init__(
        self,
        team_id: UUID,
        auth: AuthAdapter,
        *,
        transport: httpx.BaseTransport | None = None,
        limiter: AccountRateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        pipeline_id: str | None = None,
    ) -> None:
        self.team_id = team_id
        self.client = ReadOnlyHubSpot(
            team_id,
            auth,
            transport=transport,
            limiter=limiter,
            sleep=sleep,
        )
        pinned = str(pipeline_id).strip() if pipeline_id is not None else ""
        self._pinned_pipeline_id: str | None = pinned or None
        self._custom_specs_cache: dict[str, tuple[CustomPropertySpec, ...]] = {}

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> HubSpotConnector:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def safe_custom_specs(self, object_type: str) -> tuple[CustomPropertySpec, ...]:
        if object_type not in self._custom_specs_cache:
            try:
                raw_props = self.client.object_properties(object_type)
                self._custom_specs_cache[object_type] = select_safe_custom_properties(object_type, raw_props)
            except HubSpotPermissionError:
                self._custom_specs_cache[object_type] = ()
        return self._custom_specs_cache[object_type]

    def _base_properties(self, object_type: ObjectType) -> tuple[str, ...]:
        if object_type == "deals":
            return DEAL_CORE_PROPERTIES
        if object_type == "companies":
            return COMPANY_B2B_PROPERTIES
        if object_type == "products":
            # F-11: Drop unused free-text products.description from HubSpot sync.
            return ("name", "hs_sku", "price", "hs_billing_period", "hs_lastmodifieddate")
        if object_type == "line_items":
            return ("name", "quantity", "price", "amount", "discount", "hs_discount_percentage", "hs_billing_period", "hs_product_id", "hs_lastmodifieddate")
        if object_type == "quotes":
            return ("hs_title", "hs_status", "hs_quote_amount", "hs_currency", "hs_expiration_date", "hs_createdate", "hs_lastmodifieddate")
        if object_type == "forecasts":
            return ("hubspot_owner_id", "hs_pipeline", "hs_start_datetime", "hs_end_datetime", "hs_forecast_type", "hs_forecast_amount", "hs_lastmodifieddate")
        return ()

    def fetch_changes(
        self,
        *,
        object_type: ObjectType,
        cursor: str | None,
        since: datetime | None,
        extra_properties: Sequence[str] = (),
    ) -> Iterator[SyncBatch]:
        if object_type == "goals":
            goals = self.fetch_native_goals()
            yield SyncBatch(
                object_type="goals",
                records=goals,
                next_cursor=None,
                next_cursor_ts=None,
                has_more=False,
            )
            return

        custom_specs = self.safe_custom_specs(object_type)
        props = list(dict.fromkeys([*self._base_properties(object_type), *(s.name for s in custom_specs), *extra_properties]))
        since_ms = _cursor_to_ms(cursor, since)

        if since_ms is None:
            # Initial full mirror scan via GET list endpoint (supports inline deal->company associations).
            # Yield one SyncBatch per page so SyncEngine can report live streaming progress.
            assocs = ("companies",) if object_type == "deals" else ()
            max_cur: str | None = None
            max_ts: datetime | None = None
            for page_records, has_more in self.client.iter_object_pages(
                object_type, properties=props, associations=assocs
            ):
                page_cur, page_ts = _max_modified_ms(page_records)
                if page_ts is not None and (max_ts is None or page_ts > max_ts):
                    max_cur, max_ts = page_cur, page_ts
                yield SyncBatch(
                    object_type=object_type,
                    records=tuple(page_records),
                    next_cursor=max_cur,
                    next_cursor_ts=max_ts,
                    has_more=has_more,
                )
            return

        after: str | None = None
        seen_cursors: set[str] = set()
        page_count = 0
        max_cur = cursor
        max_ts = since if since is not None else (parse_hubspot_timestamp(cursor) if cursor else None)
        while True:
            page_count += 1
            if page_count > MAX_PAGINATION_PAGES:
                raise HubSpotError(
                    f"HubSpot incremental search exceeded pagination safety cap ({MAX_PAGINATION_PAGES} pages)",
                    endpoint=f"/crm/objects/2026-09/{object_type}/search",
                )
            page = self.client.search_modified_objects(
                object_type,
                since_ms=since_ms,
                properties=props,
                after=after,
            )
            records = list(page.get("results") or [])
            next_after = ((page.get("paging") or {}).get("next") or {}).get("after")
            if next_after is not None:
                next_after = str(next_after)
                if next_after in seen_cursors or next_after == after:
                    raise HubSpotError(
                        "HubSpot incremental search returned a repeated pagination cursor",
                        endpoint=f"/crm/objects/2026-09/{object_type}/search",
                    )
                seen_cursors.add(next_after)
            after = next_after
            page_cur, page_ts = _max_modified_ms(records)
            if page_ts is not None and (max_ts is None or page_ts > max_ts):
                max_cur, max_ts = page_cur, page_ts
            elif page_cur is not None and max_cur is None:
                max_cur = page_cur
            yield SyncBatch(
                object_type=object_type,
                records=tuple(records),
                next_cursor=max_cur,
                next_cursor_ts=max_ts,
                has_more=bool(after),
            )
            if not after:
                break

    def fetch_history_wave(
        self,
        deal_ids: Sequence[str],
        *,
        properties: Sequence[str] = HISTORY_PROPERTIES,
    ) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.client.deal_property_history(deal_ids, properties=properties))

    def fetch_all_ids_for_reconcile(
        self,
        object_type: ObjectType = "deals",
    ) -> frozenset[str]:
        if object_type == "goals":
            return frozenset(str(g["id"]) for g in self.client.goal_targets() if g.get("id"))
        rows = self.client.list_objects(object_type, properties=())
        return frozenset(str(r["id"]) for r in rows if r.get("id") and not r.get("archived"))

    def fetch_pipelines_and_stages(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.client.pipelines())

    def fetch_owners(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.client.owners())

    def fetch_native_goals(self) -> tuple[Mapping[str, Any], ...]:
        try:
            return tuple(self.client.goal_targets())
        except HubSpotPermissionError:
            return ()

    def profile_portal(self) -> PortalProfileSeed:
        portal_id, tz, currency = self.client.account_metadata()
        catalog: list[dict[str, Any]] = []
        for obj in ("deals", "companies"):
            for spec in self.safe_custom_specs(obj):
                catalog.append({
                    "object_type": obj,
                    "property_name": spec.name,
                    "label": spec.label,
                    "field_type": spec.field_type,
                    "source_type": spec.source_type,
                    "is_custom": spec.is_custom,
                })
        return PortalProfileSeed(
            portal_id=portal_id,
            timezone=tz,
            currency_code=currency,
            default_pipeline_id=self._pinned_pipeline_id,
            field_catalog=tuple(catalog),
        )
