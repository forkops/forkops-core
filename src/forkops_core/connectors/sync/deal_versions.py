"""Source-agnostic bitemporal deal interval writer (`public.deal_versions`).

Maintains non-overlapping `[valid_from, valid_to)` intervals per
`(team_id, source_system, external_id)` with `recorded_at` system clock,
soft-deletion tracking (`is_deleted`), and 1-word provenance `basis`
(`'live' | 'backfill' | 'demo'`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from forkops_core.connectors.hubspot.client import HISTORY_PROPERTIES, parse_hubspot_timestamp
from forkops_core.connectors.sync.snapshots import compute_calibrated_amount
from forkops_core.db.store import Store

DEFAULT_SOURCE_SYSTEM = "hubspot"
_INSERT_BATCH_SIZE = 500

_INSERT_SQL = """
INSERT INTO public.deal_versions (
  team_id, source_system, external_id, valid_from, valid_to, recorded_at,
  is_deleted, basis, dealname, pipeline_id, dealstage_id, dealstage,
  amount, calibrated_amount, closedate, createdate, owner_id, owner_email,
  dealtype, forecast_category, segment, primary_company_id, revenue_fields, is_fixture
)
VALUES (
  %s, %s, %s, %s, %s, %s,
  %s, %s, %s, %s, %s, %s,
  %s, %s, %s, %s, %s, %s,
  %s, %s, %s, %s, %s, %s
)
"""


def _norm_utc(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = parse_hubspot_timestamp(value)
    if parsed is None:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _norm_decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() else None


def _norm_json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, Jsonb):
        value = value.obj
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _canonical_json(value: Any) -> str:
    return json.dumps(_norm_json_dict(value), sort_keys=True, default=str)


def _resolve_revenue_field(store: Store) -> str:
    try:
        row = store.conn.execute(
            "SELECT revenue_field FROM public.workspace_semantic_profile WHERE team_id = %s",
            (store.team_id,),
        ).fetchone()
        if row and row.get("revenue_field"):
            return str(row["revenue_field"]).strip() or "amount"
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):
        pass
    return "amount"


def _state_signature(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        bool(row.get("is_deleted", False)),
        row.get("dealname"),
        row.get("pipeline_id"),
        row.get("dealstage_id"),
        row.get("dealstage"),
        _norm_decimal(row.get("amount")),
        _norm_decimal(row.get("calibrated_amount")),
        _norm_utc(row.get("closedate")),
        _norm_utc(row.get("createdate")),
        row.get("owner_id"),
        row.get("owner_email"),
        row.get("dealtype"),
        row.get("forecast_category"),
        row.get("segment"),
        row.get("primary_company_id"),
        _canonical_json(row.get("revenue_fields")),
        bool(row.get("is_fixture", False)),
    )


def _mirror_row_to_version_attrs(
    deal_row: Mapping[str, Any],
    *,
    revenue_field: str,
) -> dict[str, Any]:
    revenue_fields = {
        **_norm_json_dict(deal_row.get("revenue_fields")),
        "calibrated_revenue_field": revenue_field,
    }
    primary_company_id = deal_row.get("primary_company_id") or revenue_fields.get("primary_company_id") or None
    return {
        "is_deleted": False,
        "dealname": deal_row.get("dealname"),
        "pipeline_id": deal_row.get("pipeline_id"),
        "dealstage_id": deal_row.get("dealstage_id"),
        "dealstage": deal_row.get("dealstage"),
        "amount": _norm_decimal(deal_row.get("amount")),
        "calibrated_amount": compute_calibrated_amount(deal_row, revenue_field),
        "closedate": _norm_utc(deal_row.get("closedate")),
        "createdate": _norm_utc(deal_row.get("createdate")),
        "owner_id": deal_row.get("owner_id"),
        "owner_email": deal_row.get("owner_email"),
        "dealtype": deal_row.get("dealtype"),
        "forecast_category": deal_row.get("forecast_category"),
        "segment": deal_row.get("segment"),
        "primary_company_id": primary_company_id,
        "revenue_fields": Jsonb(revenue_fields),
        "is_fixture": bool(deal_row.get("is_fixture", False)),
    }


def _deleted_version_attrs(previous: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "is_deleted": True,
        "dealname": previous.get("dealname"),
        "pipeline_id": previous.get("pipeline_id"),
        "dealstage_id": previous.get("dealstage_id"),
        "dealstage": previous.get("dealstage"),
        "amount": _norm_decimal(previous.get("amount")),
        "calibrated_amount": _norm_decimal(previous.get("calibrated_amount")),
        "closedate": _norm_utc(previous.get("closedate")),
        "createdate": _norm_utc(previous.get("createdate")),
        "owner_id": previous.get("owner_id"),
        "owner_email": previous.get("owner_email"),
        "dealtype": previous.get("dealtype"),
        "forecast_category": previous.get("forecast_category"),
        "segment": previous.get("segment"),
        "primary_company_id": previous.get("primary_company_id"),
        "revenue_fields": Jsonb(_norm_json_dict(previous.get("revenue_fields"))),
        "is_fixture": bool(previous.get("is_fixture", False)),
    }


def _bulk_insert_versions(store: Store, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    params = [
        (
            store.team_id,
            r["source_system"],
            r["external_id"],
            r["valid_from"],
            r["valid_to"],
            r["recorded_at"],
            r["is_deleted"],
            r["basis"],
            r["dealname"],
            r["pipeline_id"],
            r["dealstage_id"],
            r["dealstage"],
            r["amount"],
            r["calibrated_amount"],
            r["closedate"],
            r["createdate"],
            r["owner_id"],
            r["owner_email"],
            r["dealtype"],
            r["forecast_category"],
            r["segment"],
            r["primary_company_id"],
            r["revenue_fields"],
            r["is_fixture"],
        )
        for r in rows
    ]
    with store.conn.cursor() as cur:
        for idx in range(0, len(params), _INSERT_BATCH_SIZE):
            cur.executemany(_INSERT_SQL, params[idx : idx + _INSERT_BATCH_SIZE])


def sync_live_deal_versions_from_mirror(
    store: Store,
    *,
    observed_at: datetime,
    full: bool,
    changed_ids: Sequence[str] = (),
    removed_ids: Sequence[str] = (),
    owners_changed: bool = False,
    source_system: str = DEFAULT_SOURCE_SYSTEM,
    basis: str = "live",
) -> dict[str, int]:
    """Dual-write live deal changes and deletions from `public.deals` into `public.deal_versions`.

    Caller holds the workspace write transaction (`Store.commit_cycle` / `Store.cycle`)
    after `public.deals`, `public.reps`, `public.pipeline_stages`, and
    `public.workspace_semantic_profile` have been updated.
    """
    stats = {"inserted": 0, "closed": 0, "updated": 0, "deleted": 0}
    conn = getattr(store, "conn", None)
    if conn is None or not hasattr(conn, "execute") or not hasattr(conn, "cursor"):
        return stats

    obs_ts = _norm_utc(observed_at)
    if obs_ts is None:
        return stats

    full_scan = bool(full or owners_changed)
    target_changed = sorted({str(did).strip() for did in changed_ids if did and str(did).strip()})
    target_removed = sorted({str(did).strip() for did in removed_ids if did and str(did).strip()})
    if not full_scan and not target_changed and not target_removed:
        return stats

    revenue_field = _resolve_revenue_field(store)

    if full_scan:
        mirror_rows = list(
            conn.execute(
                "SELECT * FROM public.deals WHERE team_id = %s",
                (store.team_id,),
            ).fetchall()
        )
        active_rows = list(
            conn.execute(
                """
                SELECT * FROM public.deal_versions
                WHERE team_id = %s AND source_system = %s AND valid_to IS NULL
                """,
                (store.team_id, source_system),
            ).fetchall()
        )
    else:
        mirror_rows = (
            list(
                conn.execute(
                    "SELECT * FROM public.deals WHERE team_id = %s AND hubspot_id = ANY(%s)",
                    (store.team_id, target_changed),
                ).fetchall()
            )
            if target_changed
            else []
        )
        lookup_ids = sorted(set(target_changed) | set(target_removed))
        active_rows = list(
            conn.execute(
                """
                SELECT * FROM public.deal_versions
                WHERE team_id = %s AND source_system = %s
                  AND valid_to IS NULL AND external_id = ANY(%s)
                """,
                (store.team_id, source_system, lookup_ids),
            ).fetchall()
        )

    mirror_by_id = {str(r["hubspot_id"]): r for r in mirror_rows}
    active_by_id = {str(r["external_id"]): r for r in active_rows}

    to_close_ids: list[int] = []
    to_insert: list[dict[str, Any]] = []
    to_update_in_place: list[tuple[int, dict[str, Any], datetime, str]] = []

    for ext_id, mirror_row in mirror_by_id.items():
        attrs = _mirror_row_to_version_attrs(mirror_row, revenue_field=revenue_field)
        existing = active_by_id.get(ext_id)
        if existing is None:
            to_insert.append(
                {
                    "source_system": source_system,
                    "external_id": ext_id,
                    "valid_from": obs_ts,
                    "valid_to": None,
                    "recorded_at": obs_ts,
                    "basis": basis,
                    **attrs,
                }
            )
            continue

        if _state_signature(existing) == _state_signature(attrs) and existing.get("basis") == basis:
            continue

        existing_from = _norm_utc(existing["valid_from"])
        if existing_from is not None and existing_from < obs_ts:
            to_close_ids.append(int(existing["version_id"]))
            to_insert.append(
                {
                    "source_system": source_system,
                    "external_id": ext_id,
                    "valid_from": obs_ts,
                    "valid_to": None,
                    "recorded_at": obs_ts,
                    "basis": basis,
                    **attrs,
                }
            )
        else:
            # Same-instant re-sync (or existing row at/after obs_ts): update in place
            # to preserve strict valid_to > valid_from without zero-width intervals.
            to_update_in_place.append((int(existing["version_id"]), attrs, obs_ts, basis))

    # Detect deleted deals: explicit removed_ids plus any active non-deleted deal absent from a full mirror.
    deletion_candidates = set(target_removed) - set(mirror_by_id)
    if full:
        deletion_candidates.update(set(active_by_id) - set(mirror_by_id))

    for ext_id in sorted(deletion_candidates):
        existing = active_by_id.get(ext_id)
        if existing is None or bool(existing.get("is_deleted", False)):
            continue
        del_attrs = _deleted_version_attrs(existing)
        existing_from = _norm_utc(existing["valid_from"])
        if existing_from is not None and existing_from < obs_ts:
            to_close_ids.append(int(existing["version_id"]))
            to_insert.append(
                {
                    "source_system": source_system,
                    "external_id": ext_id,
                    "valid_from": obs_ts,
                    "valid_to": None,
                    "recorded_at": obs_ts,
                    "basis": basis,
                    **del_attrs,
                }
            )
            stats["deleted"] += 1
        else:
            to_update_in_place.append((int(existing["version_id"]), del_attrs, obs_ts, basis))
            stats["deleted"] += 1

    if to_close_ids:
        conn.execute(
            """
            UPDATE public.deal_versions
            SET valid_to = %s
            WHERE team_id = %s AND version_id = ANY(%s)
            """,
            (obs_ts, store.team_id, to_close_ids),
        )
        stats["closed"] = len(to_close_ids)

    if to_insert:
        _bulk_insert_versions(store, to_insert)
        stats["inserted"] = len(to_insert)

    if to_update_in_place:
        with conn.cursor() as cur:
            cur.executemany(
                """
                UPDATE public.deal_versions
                SET recorded_at = GREATEST(recorded_at, %s),
                    basis = %s,
                    is_deleted = %s,
                    dealname = %s,
                    pipeline_id = %s,
                    dealstage_id = %s,
                    dealstage = %s,
                    amount = %s,
                    calibrated_amount = %s,
                    closedate = %s,
                    createdate = %s,
                    owner_id = %s,
                    owner_email = %s,
                    dealtype = %s,
                    forecast_category = %s,
                    segment = %s,
                    primary_company_id = %s,
                    revenue_fields = %s,
                    is_fixture = %s
                WHERE team_id = %s AND version_id = %s
                """,
                [
                    (
                        rec_ts,
                        row_basis,
                        attrs["is_deleted"],
                        attrs["dealname"],
                        attrs["pipeline_id"],
                        attrs["dealstage_id"],
                        attrs["dealstage"],
                        attrs["amount"],
                        attrs["calibrated_amount"],
                        attrs["closedate"],
                        attrs["createdate"],
                        attrs["owner_id"],
                        attrs["owner_email"],
                        attrs["dealtype"],
                        attrs["forecast_category"],
                        attrs["segment"],
                        attrs["primary_company_id"],
                        attrs["revenue_fields"],
                        attrs["is_fixture"],
                        store.team_id,
                        vid,
                    )
                    for vid, attrs, rec_ts, row_basis in to_update_in_place
                ],
            )
        stats["updated"] = len(to_update_in_place)

    return stats


def _load_stage_maps(store: Store, *, source_system: str) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Load per-pipeline stage label maps from `pipeline_stages` + `sync_state`."""
    by_pipeline: dict[str, dict[str, str]] = {}
    flat: dict[str, str] = {}

    for row in store.conn.execute(
        """
        SELECT pipeline_id, stage_id, stage_label, stage_class
        FROM public.pipeline_stages
        WHERE team_id = %s
        """,
        (store.team_id,),
    ).fetchall():
        pid = str(row["pipeline_id"])
        sid = str(row["stage_id"])
        cls = str(row.get("stage_class") or "").strip().lower()
        label = (
            "Closed won"
            if cls == "closed_won"
            else "Closed lost"
            if cls == "closed_lost"
            else str(row.get("stage_label") or sid)
        )
        by_pipeline.setdefault(pid, {})[sid] = label
        flat[sid] = label

    state = store.all_state() if hasattr(store, "all_state") else {}
    raw_hist_map = state.get(f"{source_system}.history_stage_map") or state.get("hubspot.history_stage_map")
    if raw_hist_map:
        try:
            parsed = json.loads(raw_hist_map)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            for pid, smap in parsed.items():
                if isinstance(smap, dict):
                    cleaned = {
                        str(sid): (
                            str(lbl).removeprefix("Open · ").strip()
                            if str(lbl).startswith("Open · ")
                            else str(lbl)
                        )
                        for sid, lbl in smap.items()
                        if lbl is not None
                    }
                    by_pipeline.setdefault(str(pid), {}).update(cleaned)
                    flat.update(cleaned)

    return by_pipeline, flat


def _load_owner_emails(store: Store) -> dict[str, str]:
    emails: dict[str, str] = {}
    for row in store.conn.execute(
        "SELECT email, hubspot_owner_id FROM public.reps WHERE team_id = %s",
        (store.team_id,),
    ).fetchall():
        email = (row.get("email") or "").strip().lower()
        oid = row.get("hubspot_owner_id")
        if email and oid:
            emails[str(oid)] = email
    return emails


def record_backfill_deal_versions(
    store: Store,
    raw_history_deals: Sequence[Mapping[str, Any]],
    *,
    recorded_at: datetime,
    source_system: str = DEFAULT_SOURCE_SYSTEM,
) -> dict[str, int]:
    """Stitch CRM `propertiesWithHistory` into non-overlapping `basis='backfill'` intervals.

    Backfill intervals are strictly trimmed before each deal's earliest non-backfill
    (`live` / `demo`) `valid_from` so live capture owns `[live_start, infinity)`
    seamlessly with zero overlap and full idempotency on replay.
    """
    stats = {"deals": 0, "inserted": 0}
    conn = getattr(store, "conn", None)
    if not raw_history_deals or conn is None or not hasattr(conn, "execute") or not hasattr(conn, "cursor"):
        return stats

    rec_ts = _norm_utc(recorded_at)
    if rec_ts is None:
        return stats

    deduped_deals = list(
        {
            str(d["id"]).strip(): d
            for d in raw_history_deals
            if isinstance(d, Mapping) and d.get("id") not in (None, "") and str(d["id"]).strip()
        }.values()
    )
    deal_ids = sorted(str(d["id"]).strip() for d in deduped_deals)
    if not deal_ids:
        return stats

    revenue_field = _resolve_revenue_field(store)
    stages_by_pipeline, flat_stages = _load_stage_maps(store, source_system=source_system)
    owners_by_id = _load_owner_emails(store)

    mirror_by_id = {
        str(r["hubspot_id"]): r
        for r in conn.execute(
            "SELECT * FROM public.deals WHERE team_id = %s AND hubspot_id = ANY(%s)",
            (store.team_id, deal_ids),
        ).fetchall()
    }
    floor_by_id: dict[str, datetime] = {}
    for row in conn.execute(
        """
        SELECT external_id, MIN(valid_from) AS earliest
        FROM public.deal_versions
        WHERE team_id = %s AND source_system = %s
          AND external_id = ANY(%s) AND basis <> 'backfill'
        GROUP BY external_id
        """,
        (store.team_id, source_system, deal_ids),
    ).fetchall():
        ts = _norm_utc(row.get("earliest"))
        if ts is not None:
            floor_by_id[str(row["external_id"])] = ts

    rows_to_insert: list[dict[str, Any]] = []
    processed_ids: set[str] = set()

    for deal in deduped_deals:
        if not isinstance(deal, Mapping) or deal.get("archived") or deal.get("id") in (None, ""):
            continue
        ext_id = str(deal["id"]).strip()
        if not ext_id:
            continue
        history = deal.get("propertiesWithHistory")
        if not isinstance(history, Mapping):
            continue
        processed_ids.add(ext_id)

        # Group all property edits by exact UTC timestamp so simultaneous edits form one state.
        events_by_ts: dict[datetime, dict[str, str | None]] = {}
        for prop_name in HISTORY_PROPERTIES:
            versions = history.get(prop_name)
            if not isinstance(versions, list):
                continue
            for version in versions:
                if not isinstance(version, Mapping):
                    continue
                at = _norm_utc(version.get("timestamp"))
                if at is None:
                    continue
                raw_val = version.get("value")
                val = None if raw_val in (None, "") else str(raw_val)
                events_by_ts.setdefault(at, {})[prop_name] = val

        if not events_by_ts:
            continue

        mirror = mirror_by_id.get(ext_id, {})
        props = deal.get("properties") if isinstance(deal.get("properties"), Mapping) else {}
        createdate = _norm_utc(props.get("createdate")) or _norm_utc(mirror.get("createdate"))
        live_floor = floor_by_id.get(ext_id)

        current_props: dict[str, str | None] = {p: None for p in HISTORY_PROPERTIES}
        timeline_states: list[tuple[datetime, dict[str, Any]]] = []

        for event_ts in sorted(events_by_ts):
            if live_floor is not None and event_ts >= live_floor:
                break
            current_props.update(events_by_ts[event_ts])

            pid = current_props["pipeline"]
            stage_id = current_props["dealstage"]
            stage_map = stages_by_pipeline.get(pid or "", flat_stages)
            stage_label = stage_map.get(stage_id, flat_stages.get(stage_id, stage_id)) if stage_id else None
            owner_id = current_props["hubspot_owner_id"]
            owner_email = owners_by_id.get(owner_id) if owner_id else None
            amt = _norm_decimal(current_props["amount"])
            cal_amt = amt if revenue_field == "amount" else None
            close_dt = _norm_utc(current_props["closedate"])

            attrs = {
                "is_deleted": False,
                "dealname": mirror.get("dealname"),
                "pipeline_id": pid,
                "dealstage_id": stage_id,
                "dealstage": stage_label,
                "amount": amt,
                "calibrated_amount": cal_amt,
                "closedate": close_dt,
                "createdate": createdate,
                "owner_id": owner_id,
                "owner_email": owner_email,
                "dealtype": mirror.get("dealtype"),
                "forecast_category": None,
                "segment": None,
                "primary_company_id": mirror.get("primary_company_id"),
                "revenue_fields": Jsonb({"calibrated_revenue_field": revenue_field} if cal_amt is not None else {}),
                "is_fixture": bool(mirror.get("is_fixture", False)),
            }

            if timeline_states and _state_signature(timeline_states[-1][1]) == _state_signature(attrs):
                continue
            timeline_states.append((event_ts, attrs))

        if not timeline_states:
            continue

        for idx, (start_ts, attrs) in enumerate(timeline_states):
            if idx + 1 < len(timeline_states):
                end_ts = timeline_states[idx + 1][0]
            else:
                end_ts = live_floor  # Seamless handoff to live capture, or open if no live row yet.
            if end_ts is not None and end_ts <= start_ts:
                continue
            rows_to_insert.append(
                {
                    "source_system": source_system,
                    "external_id": ext_id,
                    "valid_from": start_ts,
                    "valid_to": end_ts,
                    "recorded_at": rec_ts,
                    "basis": "backfill",
                    **attrs,
                }
            )

    if processed_ids:
        conn.execute(
            """
            DELETE FROM public.deal_versions
            WHERE team_id = %s AND source_system = %s
              AND external_id = ANY(%s) AND basis = 'backfill'
            """,
            (store.team_id, source_system, sorted(processed_ids)),
        )
        stats["deals"] = len(processed_ids)

    if rows_to_insert:
        _bulk_insert_versions(store, rows_to_insert)
        stats["inserted"] = len(rows_to_insert)

    return stats
