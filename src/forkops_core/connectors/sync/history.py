"""Sparse property history ingestion with durable pending queues and bulk UNNEST writes."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from forkops_core.connectors.hubspot.client import HISTORY_PROPERTIES, HubSpotError, parse_hubspot_timestamp
from forkops_core.db.store import Store

PENDING_HISTORY_KEY = "history.pending_ids"


def parse_history_rows(
    raw_deals: Sequence[Mapping[str, Any]],
    *,
    synced_at: datetime,
    properties: Sequence[str] = HISTORY_PROPERTIES,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """Parse raw CRM history payloads into `(revisions, metadata)` tuples."""
    revisions: list[tuple[Any, ...]] = []
    metadata: list[tuple[Any, ...]] = []
    try:
        for deal in raw_deals:
            if not isinstance(deal, Mapping) or deal.get("archived"):
                continue
            hid = str(deal["id"]).strip()
            if not hid:
                continue
            props = deal.get("properties") if isinstance(deal.get("properties"), Mapping) else {}
            created = parse_hubspot_timestamp(props.get("createdate"))
            history = deal.get("propertiesWithHistory")
            if not isinstance(history, Mapping):
                continue
            for prop_name in properties:
                versions = history.get(prop_name, [])
                if not isinstance(versions, list):
                    raise ValueError("Expected list of history versions")
                observed: list[datetime] = []
                for ver in versions:
                    if not isinstance(ver, Mapping):
                        raise ValueError("Expected history version dict")
                    at = parse_hubspot_timestamp(ver.get("timestamp"))
                    if at is None:
                        raise ValueError("Missing history timestamp")
                    val = ver.get("value")
                    src = ver.get("sourceType")
                    observed.append(at)
                    revisions.append(
                        (hid, prop_name, at, None if val in (None, "") else str(val), str(src) if src else None)
                    )
                metadata.append(
                    (
                        hid,
                        prop_name,
                        created,
                        min(observed, default=None),
                        len(versions) >= 20,
                        synced_at,
                    )
                )
    except (KeyError, TypeError, ValueError) as exc:
        raise HubSpotError("Invalid deal property history payload", reason="history_parse") from exc
    return revisions, metadata


def upsert_history(
    store: Store,
    raw_deals: Sequence[Mapping[str, Any]],
    *,
    synced_at: datetime,
    properties: Sequence[str] = HISTORY_PROPERTIES,
) -> tuple[int, int]:
    """Atomically write sparse property revisions and metadata using single-statement bulk UNNEST."""
    revisions, metadata = parse_history_rows(raw_deals, synced_at=synced_at, properties=properties)
    dedup_rev = list({(r[0], r[1], r[2]): r for r in revisions}.values())
    dedup_meta = list({(m[0], m[1]): m for m in metadata}.values())

    with store.conn.cursor() as cur:
        if dedup_rev:
            cur.execute(
                """
                INSERT INTO public.deal_property_history
                  (team_id, hubspot_id, property_name, observed_at, value, source_type, synced_at)
                SELECT %s, u.hubspot_id, u.property_name, u.observed_at, u.value, u.source_type, %s
                FROM unnest(
                  %s::text[], %s::text[], %s::timestamptz[], %s::text[], %s::text[]
                ) AS u(hubspot_id, property_name, observed_at, value, source_type)
                ON CONFLICT (team_id, hubspot_id, property_name, observed_at)
                DO UPDATE SET
                  value = EXCLUDED.value,
                  source_type = EXCLUDED.source_type,
                  synced_at = EXCLUDED.synced_at
                """,
                (
                    store.team_id,
                    synced_at,
                    [r[0] for r in dedup_rev],
                    [r[1] for r in dedup_rev],
                    [r[2] for r in dedup_rev],
                    [r[3] for r in dedup_rev],
                    [r[4] for r in dedup_rev],
                ),
            )
        if dedup_meta:
            cur.execute(
                """
                INSERT INTO public.deal_history_meta
                  (team_id, hubspot_id, property_name, deal_created_at, oldest_observed_at, hit_revision_cap, fetched_at)
                SELECT %s, u.hubspot_id, u.property_name, u.deal_created_at, u.oldest_observed_at, u.hit_revision_cap, u.fetched_at
                FROM unnest(
                  %s::text[], %s::text[], %s::timestamptz[], %s::timestamptz[], %s::boolean[], %s::timestamptz[]
                ) AS u(hubspot_id, property_name, deal_created_at, oldest_observed_at, hit_revision_cap, fetched_at)
                ON CONFLICT (team_id, hubspot_id, property_name) DO UPDATE SET
                  deal_created_at = EXCLUDED.deal_created_at,
                  oldest_observed_at = EXCLUDED.oldest_observed_at,
                  hit_revision_cap = EXCLUDED.hit_revision_cap,
                  fetched_at = EXCLUDED.fetched_at
                """,
                (
                    store.team_id,
                    [m[0] for m in dedup_meta],
                    [m[1] for m in dedup_meta],
                    [m[2] for m in dedup_meta],
                    [m[3] for m in dedup_meta],
                    [m[4] for m in dedup_meta],
                    [m[5] for m in dedup_meta],
                ),
            )
    return len(dedup_rev), len(dedup_meta)


def pending_history_ids(store: Store) -> list[str]:
    raw = store.state(PENDING_HISTORY_KEY)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return list(dict.fromkeys(str(x).strip() for x in parsed if str(x).strip()))


def enqueue_pending_history(store: Store, deal_ids: Sequence[str], now: datetime) -> list[str]:
    existing = pending_history_ids(store)
    combined = list(dict.fromkeys([*(str(x).strip() for x in deal_ids if str(x).strip()), *existing]))
    if combined != existing:
        store.set_state(PENDING_HISTORY_KEY, json.dumps(combined), now)
    return combined


def clear_pending_history(store: Store, fetched_ids: Sequence[str], now: datetime) -> list[str]:
    existing = pending_history_ids(store)
    if not existing:
        return []
    done = {str(x).strip() for x in fetched_ids if str(x).strip()}
    remaining = [x for x in existing if x not in done]
    if remaining != existing:
        store.set_state(PENDING_HISTORY_KEY, json.dumps(remaining), now)
    return remaining
