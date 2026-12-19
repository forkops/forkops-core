"""Connector-agnostic atomic single-workspace sync orchestrator.

Guarantees:
  1. All HTTP/source reads happen BEFORE opening DB write transactions.
  2. `sync_cursors` advances ONLY inside the same atomic commit transaction as the synced rows
     (if DB commit fails or rolls back, the cursor never advances).
  3. Deletion reconciliation enforces a catastrophic-wipe guard so transient empty CRM responses
     never wipe `public.deals`.
  4. Captures timezone-aware `snapshot_deals` v2 snapshots + `snapshot_goal_rows`.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from forkops_core.connectors.hubspot.client import (
    HubSpotError,
    HubSpotPermissionError,
    parse_hubspot_timestamp,
    validate_currency_code,
)
from forkops_core.connectors.hubspot.connector import HubSpotConnector
from forkops_core.connectors.hubspot.custom_fields import extract_custom_fields
from forkops_core.connectors.hubspot.revops_objects import (
    normalize_company,
    normalize_deal,
    normalize_forecast_object,
    normalize_goal_target,
    normalize_owner,
    normalize_pipeline_stages,
    normalize_product,
)
from forkops_core.connectors.sync.deal_versions import (
    record_backfill_deal_versions,
    sync_live_deal_versions_from_mirror,
)
from forkops_core.connectors.sync.history import (
    clear_pending_history,
    enqueue_pending_history,
    pending_history_ids,
    upsert_history,
)
from forkops_core.connectors.sync.profiler import refresh_workspace_semantic_profile
from forkops_core.connectors.sync.snapshots import take_live_snapshot
from forkops_core.db.store import Store
from forkops_core.observability.logging import event
from forkops_core.protocols.connector import SourceConnector
from forkops_core.time import DEFAULT_FY_START_MONTH, utcnow

LOG = logging.getLogger("forkops_core.sync")


class DeletionGuardError(RuntimeError):
    """Raised when deletion reconcile detects an anomalous mass-deletion drop."""


@dataclass(frozen=True)
class SyncSummary:
    connector_id: str
    deals_upserted: int
    companies_upserted: int
    deals_deleted: int
    history_revisions: int
    native_goals_upserted: int
    snapshot_id: UUID | None


def _clean_opt_text(value: Any, *, max_len: int = 240) -> str | None:
    if value is None:
        return None
    txt = str(value).strip()
    return txt[:max_len] if txt else None


def _parse_opt_decimal(value: Any) -> Decimal | None:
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


def _extract_assoc_id(raw: Mapping[str, Any], assoc_key: str) -> str | None:
    assocs = raw.get("associations")
    if not isinstance(assocs, Mapping):
        return None
    bucket = assocs.get(assoc_key)
    if not isinstance(bucket, Mapping):
        return None
    items = bucket.get("results")
    if not isinstance(items, list) or not items:
        return None
    first = items[0]
    return _clean_opt_text(first.get("id"), max_len=128) if isinstance(first, Mapping) else None


def _normalize_line_item(
    raw: Mapping[str, Any],
    *,
    custom_specs: Sequence[Any] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_opt_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    deal_id = _extract_assoc_id(raw, "deals") or _clean_opt_text(props.get("deal_hubspot_id"), max_len=128)
    prod_id = (
        _clean_opt_text(props.get("hs_product_id"), max_len=128)
        or _extract_assoc_id(raw, "products")
        or _clean_opt_text(props.get("product_hubspot_id"), max_len=128)
    )
    return {
        "hubspot_id": hid,
        "deal_hubspot_id": deal_id,
        "product_hubspot_id": prod_id,
        "name": _clean_opt_text(props.get("name"), max_len=240),
        "quantity": _parse_opt_decimal(props.get("quantity")),
        "price": _parse_opt_decimal(props.get("price")),
        "amount": _parse_opt_decimal(props.get("amount")),
        "discount": _parse_opt_decimal(props.get("discount")),
        "hs_discount_percentage": _parse_opt_decimal(props.get("hs_discount_percentage")),
        "hs_billing_period": _clean_opt_text(props.get("hs_billing_period"), max_len=64),
        "custom_fields": extract_custom_fields(props, custom_specs),
        "synced_at": synced_at,
    }


def _normalize_quote(
    raw: Mapping[str, Any],
    *,
    custom_specs: Sequence[Any] = (),
    synced_at: datetime,
) -> dict[str, Any] | None:
    if raw.get("archived"):
        return None
    hid = _clean_opt_text(raw.get("id"), max_len=128)
    if not hid:
        return None
    props = raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {}
    deal_id = _extract_assoc_id(raw, "deals") or _clean_opt_text(props.get("deal_hubspot_id"), max_len=128)
    return {
        "hubspot_id": hid,
        "deal_hubspot_id": deal_id,
        "title": _clean_opt_text(props.get("hs_title") or props.get("title"), max_len=240),
        "status": _clean_opt_text(props.get("hs_status") or props.get("status"), max_len=64),
        "amount": _parse_opt_decimal(props.get("hs_quote_amount") or props.get("amount")),
        "currency": validate_currency_code(props.get("hs_currency") or props.get("currency")),
        "expiration_date": parse_hubspot_timestamp(props.get("hs_expiration_date") or props.get("expiration_date")),
        "created_at_hs": parse_hubspot_timestamp(props.get("hs_createdate") or props.get("created_at_hs")),
        "custom_fields": extract_custom_fields(props, custom_specs),
        "synced_at": synced_at,
    }


def guard_reconcile_deletions(
    existing_ids: set[str],
    live_ids: frozenset[str],
    *,
    min_guard_rows: int = 10,
    max_delete_fraction: float = 0.50,
) -> set[str]:
    """Return IDs safe to delete, or raise `DeletionGuardError` on anomalous mass drops."""
    to_delete = existing_ids - set(live_ids)
    if not to_delete:
        return set()
    if len(existing_ids) >= min_guard_rows:
        fraction = len(to_delete) / len(existing_ids)
        if fraction > max_delete_fraction:
            raise DeletionGuardError(
                f"Deletion guard blocked mass wipe: {len(to_delete)}/{len(existing_ids)} "
                f"({fraction:.0%}) rows missing from reconcile snapshot."
            )
    return to_delete


class SyncEngine:
    """Single-workspace sync engine parameterized solely by `Store` and `SourceConnector`."""

    def __init__(
        self,
        store: Store,
        connector: SourceConnector,
        *,
        now: Callable[[], datetime] = utcnow,
        min_guard_rows: int = 10,
        max_delete_fraction: float = 0.50,
    ) -> None:
        self.store = store
        self.connector = connector
        self._now = now
        self.min_guard_rows = int(min_guard_rows)
        self.max_delete_fraction = float(max_delete_fraction)

    def _custom_specs(self, object_type: str):
        if isinstance(self.connector, HubSpotConnector):
            return self.connector.safe_custom_specs(object_type)
        return ()

    def run_sync(
        self,
        *,
        reconcile: bool = False,
        include_history: bool = True,
        take_snapshot: bool = True,
        on_before_commit: Callable[[], None] | None = None,
        progress_callback: Callable[[str, int], None] | None = None,
    ) -> SyncSummary:
        """Execute one full or incremental sync cycle safely outside long DB locks."""
        started = self._now()
        self.store.ensure_workspace()

        def _emit_progress(stage: str, count: int) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(stage, int(count))
            except Exception:
                LOG.debug("Sync progress callback failed at stage=%s", stage, exc_info=True)

        # 1. Fetch metadata & data strictly OUTSIDE any DB write transaction.
        portal_seed = self.connector.profile_portal()
        raw_pipelines = self.connector.fetch_pipelines_and_stages()
        try:
            raw_owners = self.connector.fetch_owners()
        except HubSpotPermissionError:
            raw_owners = ()
        try:
            raw_goals = self.connector.fetch_native_goals() if self.connector.capabilities.supports_native_goals else ()
        except HubSpotError:
            raw_goals = ()

        deal_cursor, deal_cursor_ts = self.store.cursor(self.connector.connector_id, "deals")
        deal_batches = []
        deals_fetched = 0
        for batch in self.connector.fetch_changes(object_type="deals", cursor=deal_cursor, since=deal_cursor_ts):
            deal_batches.append(batch)
            deals_fetched += len(batch.records)
            _emit_progress("deals", deals_fetched)
        if not deal_batches:
            _emit_progress("deals", 0)

        comp_batches = []
        companies_fetched = 0
        if "companies" in self.connector.capabilities.supported_objects:
            comp_cursor, comp_cursor_ts = self.store.cursor(self.connector.connector_id, "companies")
            try:
                for batch in self.connector.fetch_changes(
                    object_type="companies", cursor=comp_cursor, since=comp_cursor_ts
                ):
                    comp_batches.append(batch)
                    companies_fetched += len(batch.records)
                    _emit_progress("companies", companies_fetched)
            except HubSpotPermissionError:
                comp_batches = []

        prod_batches = []
        if "products" in self.connector.capabilities.supported_objects:
            prod_cursor, prod_cursor_ts = self.store.cursor(self.connector.connector_id, "products")
            try:
                prod_batches = list(
                    self.connector.fetch_changes(object_type="products", cursor=prod_cursor, since=prod_cursor_ts)
                )
            except HubSpotError:
                prod_batches = []

        forecast_batches = []
        if "forecasts" in self.connector.capabilities.supported_objects:
            fc_cursor, fc_cursor_ts = self.store.cursor(self.connector.connector_id, "forecasts")
            try:
                forecast_batches = list(
                    self.connector.fetch_changes(object_type="forecasts", cursor=fc_cursor, since=fc_cursor_ts)
                )
            except HubSpotError:
                forecast_batches = []

        line_item_batches = []
        if "line_items" in self.connector.capabilities.supported_objects:
            li_cursor, li_cursor_ts = self.store.cursor(self.connector.connector_id, "line_items")
            try:
                line_item_batches = list(
                    self.connector.fetch_changes(object_type="line_items", cursor=li_cursor, since=li_cursor_ts)
                )
            except HubSpotError:
                line_item_batches = []

        quote_batches = []
        if "quotes" in self.connector.capabilities.supported_objects:
            qt_cursor, qt_cursor_ts = self.store.cursor(self.connector.connector_id, "quotes")
            try:
                quote_batches = list(
                    self.connector.fetch_changes(object_type="quotes", cursor=qt_cursor, since=qt_cursor_ts)
                )
            except HubSpotError:
                quote_batches = []

        reconcile_live_ids: frozenset[str] | None = None
        if reconcile and self.connector.capabilities.supports_deletion_reconcile:
            reconcile_live_ids = self.connector.fetch_all_ids_for_reconcile("deals")

        # Normalize fetched payloads in memory.
        fallback_pipeline_id = (
            str(raw_pipelines[0]["id"]).strip()
            if raw_pipelines and raw_pipelines[0].get("id") is not None and str(raw_pipelines[0]["id"]).strip()
            else None
        )
        pinned_pipeline_id = (
            str(portal_seed.default_pipeline_id).strip()
            if portal_seed.default_pipeline_id is not None and str(portal_seed.default_pipeline_id).strip()
            else None
        )
        batch_pipe_counts = Counter(
            str(props.get("pipeline") or "").strip() or "default"
            for batch in deal_batches
            for raw in batch.records
            if not raw.get("archived") and raw.get("id")
            for props in (raw.get("properties") if isinstance(raw.get("properties"), Mapping) else {},)
        )
        provisional_default_pid = (
            pinned_pipeline_id
            or (
                min(
                    batch_pipe_counts.items(),
                    key=lambda item: (-item[1], 0 if item[0] == fallback_pipeline_id else 1, item[0]),
                )[0]
                if batch_pipe_counts
                else fallback_pipeline_id
            )
        )

        stage_rows = normalize_pipeline_stages(
            raw_pipelines,
            default_pipeline_id=provisional_default_pid,
            synced_at=started,
        )
        stage_labels = {(r["pipeline_id"], r["stage_id"]): r["stage_label"] for r in stage_rows}

        owner_rows = [o for raw in raw_owners if (o := normalize_owner(raw, synced_at=started)) is not None]
        owners_by_id = {
            str(o["hubspot_owner_id"]): o["email"]
            for o in owner_rows
            if o.get("hubspot_owner_id")
        }

        deal_specs = self._custom_specs("deals")
        comp_specs = self._custom_specs("companies")
        prod_specs = self._custom_specs("products")
        fc_specs = self._custom_specs("forecasts")
        li_specs = self._custom_specs("line_items")
        qt_specs = self._custom_specs("quotes")

        deal_rows = [
            d
            for batch in deal_batches
            for raw in batch.records
            if (
                d := normalize_deal(
                    raw,
                    owners_by_id=owners_by_id,
                    stage_labels=stage_labels,
                    default_pipeline_id=provisional_default_pid,
                    custom_specs=deal_specs,
                    synced_at=started,
                )
            )
            is not None
        ]
        company_rows = [
            c
            for batch in comp_batches
            for raw in batch.records
            if (c := normalize_company(raw, custom_specs=comp_specs, synced_at=started)) is not None
        ]
        product_rows = [
            p
            for batch in prod_batches
            for raw in batch.records
            if (p := normalize_product(raw, custom_specs=prod_specs, synced_at=started)) is not None
        ]
        forecast_rows = [
            f
            for batch in forecast_batches
            for raw in batch.records
            if (f := normalize_forecast_object(raw, owners_by_id=owners_by_id, custom_specs=fc_specs, synced_at=started))
            is not None
        ]
        line_item_rows = [
            li
            for batch in line_item_batches
            for raw in batch.records
            if (li := _normalize_line_item(raw, custom_specs=li_specs, synced_at=started)) is not None
        ]
        quote_rows = [
            qt
            for batch in quote_batches
            for raw in batch.records
            if (qt := _normalize_quote(raw, custom_specs=qt_specs, synced_at=started)) is not None
        ]
        catalog_rows = [{**dict(cat), "synced_at": started} for cat in portal_seed.field_catalog]

        pending_ids: list[str] = []
        history_deal_ids: list[str] = []
        raw_history: Sequence[Mapping[str, Any]] = ()
        if include_history and self.connector.capabilities.supports_property_history:
            pending_ids = pending_history_ids(self.store)
            if reconcile_live_ids:
                pending_for_fetch = [i for i in pending_ids if i in reconcile_live_ids]
            else:
                pending_for_fetch = pending_ids
            history_deal_ids = list(
                dict.fromkeys([*(d["hubspot_id"] for d in deal_rows), *pending_for_fetch])
            )
            if history_deal_ids:
                raw_history = self.connector.fetch_history_wave(history_deal_ids)
                _emit_progress("history", len(history_deal_ids))

        ws_tz = portal_seed.timezone or self.store.workspace_timezone()
        fy_start_month = DEFAULT_FY_START_MONTH
        try:
            prof_row = self.store.conn.execute(
                "SELECT fiscal_year_start_month FROM public.workspace_semantic_profile WHERE team_id = %s",
                (self.store.team_id,),
            ).fetchone()
            if prof_row and prof_row.get("fiscal_year_start_month") is not None:
                parsed_fy = int(prof_row["fiscal_year_start_month"])
                if 1 <= parsed_fy <= 12:
                    fy_start_month = parsed_fy
        except Exception:
            fy_start_month = DEFAULT_FY_START_MONTH
        goal_rows = [
            g
            for raw in raw_goals
            if (
                g := normalize_goal_target(
                    raw,
                    owners_by_id=owners_by_id,
                    timezone_name=ws_tz,
                    fy_start_month=fy_start_month,
                    synced_at=started,
                )
            )
            is not None
        ]

        # 2. Single atomic commit: rows + cursors + history + profile + bitemporal snapshot!
        #    If anything fails inside commit_cycle(), PostgreSQL rolls back EVERYTHING including sync_cursors.
        deals_deleted = 0
        deleted_ids: set[str] = set()
        history_rev_count = 0
        snapshot_id: UUID | None = None

        with self.store.commit_cycle():
            if portal_seed.timezone:
                self.store.update_workspace_timezone(portal_seed.timezone)
            if portal_seed.portal_id:
                self.store.set_state(f"{self.connector.connector_id}.portal_id", portal_seed.portal_id, started)
            if portal_seed.currency_code:
                self.store.set_state(f"{self.connector.connector_id}.company_currency", portal_seed.currency_code, started)
            if pinned_pipeline_id:
                self.store.set_state(f"{self.connector.connector_id}.pipeline_id", pinned_pipeline_id, started)

            self.store.upsert_many(
                "workspace_field_catalog",
                ("object_type", "property_name"),
                catalog_rows,
            )
            self.store.upsert_many("pipeline_stages", ("pipeline_id", "stage_id"), stage_rows)
            self.store.upsert_many("reps", ("email",), owner_rows)
            self.store.upsert_many("deals", ("hubspot_id",), deal_rows)
            self.store.upsert_many("companies", ("hubspot_id",), company_rows)
            self.store.upsert_many("products", ("hubspot_id",), product_rows)
            self.store.upsert_many("line_items", ("hubspot_id",), line_item_rows)
            self.store.upsert_many("quotes", ("hubspot_id",), quote_rows)
            self.store.upsert_many("forecasts", ("hubspot_id",), forecast_rows)
            self.store.upsert_many("hubspot_goal_targets", ("hubspot_id",), goal_rows)

            if reconcile_live_ids is not None:
                existing_ids = self.store.object_ids("deals")
                deleted_ids = guard_reconcile_deletions(
                    existing_ids,
                    reconcile_live_ids,
                    min_guard_rows=self.min_guard_rows,
                    max_delete_fraction=self.max_delete_fraction,
                )
                deals_deleted = self.store.delete_missing_ids("deals", reconcile_live_ids)
                if deleted_ids:
                    clear_pending_history(self.store, sorted(deleted_ids), started)

            if stage_rows:
                history_stage_map: dict[str, dict[str, str]] = {}
                for sr in stage_rows:
                    pid = str(sr["pipeline_id"])
                    sid = str(sr["stage_id"])
                    cls = str(sr.get("stage_class") or "").strip().lower()
                    label = (
                        "Closed won"
                        if cls == "closed_won"
                        else "Closed lost"
                        if cls == "closed_lost"
                        else str(sr.get("stage_label") or sid)
                    )
                    history_stage_map.setdefault(pid, {})[sid] = label
                self.store.set_state(
                    f"{self.connector.connector_id}.history_stage_map",
                    json.dumps(history_stage_map, sort_keys=True),
                    started,
                )

            if include_history:
                if raw_history:
                    history_rev_count, _ = upsert_history(self.store, raw_history, synced_at=started)
                if pending_ids:
                    clear_pending_history(self.store, history_deal_ids, started)
                remaining_pending = pending_history_ids(self.store)
                if (
                    self.connector.capabilities.supports_property_history
                    and not remaining_pending
                    and (history_deal_ids or deal_rows or bool(self.store.object_ids("deals")))
                ):
                    self.store.set_state(
                        f"{self.connector.connector_id}.history_backfill_completed_at",
                        started.isoformat(),
                        started,
                    )
            elif self.connector.capabilities.supports_property_history and deal_rows:
                enqueue_pending_history(self.store, [d["hubspot_id"] for d in deal_rows], started)

            # Advance cursors ONLY inside this atomic commit transaction!
            for obj_type, batches in (
                ("deals", deal_batches),
                ("companies", comp_batches),
                ("products", prod_batches),
                ("line_items", line_item_batches),
                ("quotes", quote_batches),
                ("forecasts", forecast_batches),
            ):
                if batches:
                    last = batches[-1]
                    if last.next_cursor is not None or last.next_cursor_ts is not None:
                        self.store.set_cursor(
                            self.connector.connector_id,
                            obj_type,
                            cursor_value=last.next_cursor,
                            cursor_ts=last.next_cursor_ts,
                            updated_at=started,
                        )

            self.store.set_state(f"{self.connector.connector_id}.last_poll_at", started.isoformat(), started)
            self.store.set_state("sync.watermark", started.isoformat(), started)

            profile = refresh_workspace_semantic_profile(
                self.store,
                now=started,
                pinned_pipeline_id=pinned_pipeline_id,
                fallback_pipeline_id=fallback_pipeline_id,
            )
            resolved_pipeline_id = (
                str(profile.get("default_pipeline_id") or "").strip() or None
                if isinstance(profile, Mapping)
                else None
            )
            if resolved_pipeline_id:
                self.store.set_state(f"{self.connector.connector_id}.pipeline_id", resolved_pipeline_id, started)
                self.store.conn.execute(
                    """
                    UPDATE public.pipeline_stages
                    SET is_default_pipeline = (pipeline_id = %s)
                    WHERE team_id = %s
                      AND is_default_pipeline IS DISTINCT FROM (pipeline_id = %s)
                    """,
                    (resolved_pipeline_id, self.store.team_id, resolved_pipeline_id),
                )
                self.store.conn.execute(
                    """
                    UPDATE public.deals
                    SET is_default_pipeline = (COALESCE(NULLIF(btrim(pipeline_id), ''), 'default') = %s)
                    WHERE team_id = %s
                      AND is_default_pipeline IS DISTINCT FROM (COALESCE(NULLIF(btrim(pipeline_id), ''), 'default') = %s)
                    """,
                    (resolved_pipeline_id, self.store.team_id, resolved_pipeline_id),
                )

            # Dual-write source-agnostic bitemporal deal timeline (AC-PLT-40, Slice 1).
            # Live changes run before history backfill so backfill trims strictly < earliest live valid_from.
            sync_live_deal_versions_from_mirror(
                self.store,
                observed_at=started,
                full=bool(reconcile),
                changed_ids=[d["hubspot_id"] for d in deal_rows],
                removed_ids=sorted(deleted_ids),
                source_system=self.connector.connector_id,
                basis="live",
            )
            if include_history and raw_history:
                record_backfill_deal_versions(
                    self.store,
                    raw_history,
                    recorded_at=started,
                    source_system=self.connector.connector_id,
                )

            if take_snapshot:
                snapshot_id = take_live_snapshot(self.store, now=lambda: started, sync_deal_versions=False)

            # Optional fault-injection hook for Conformance Suite rollback tests.
            if on_before_commit is not None:
                on_before_commit()

        if take_snapshot:
            _emit_progress("snapshot", len(deal_rows))

        event(
            LOG,
            "sync_completed",
            status="ok",
            team_id=self.store.team_id,
            connector_id=self.connector.connector_id,
            row_count=len(deal_rows),
        )
        return SyncSummary(
            connector_id=self.connector.connector_id,
            deals_upserted=len(deal_rows),
            companies_upserted=len(company_rows),
            deals_deleted=deals_deleted,
            history_revisions=history_rev_count,
            native_goals_upserted=len(goal_rows),
            snapshot_id=snapshot_id,
        )
