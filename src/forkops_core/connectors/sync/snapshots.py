"""Atomic bitemporal daily live snapshots (`snapshot_deals` v2 + `snapshot_goal_rows`).

Captures point-in-time `pipeline_id`, `dealtype`, `createdate`, `primary_company_id`,
`revenue_fields`, and `calibrated_amount` alongside `snapshot_goal_rows` using each
workspace's canonical `workspaces.timezone` and `fiscal_year_start_month`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from forkops_core.db.store import Store
from forkops_core.goals.service import capture_snapshot_goals
from forkops_core.time import DEFAULT_FY_START_MONTH, day_bounds, local_date, utcnow


class SnapshotError(Exception):
    """Raised when snapshot preconditions fail."""


def _parse_numeric(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    txt = str(value).strip()
    if not txt:
        return None
    try:
        dec = Decimal(txt)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def compute_calibrated_amount(deal: Mapping[str, Any], revenue_field: str) -> Decimal | None:
    """Resolve point-in-time calibrated deal revenue matching `v_deals` & `v_snapshot_deals`."""
    field = (revenue_field or "amount").strip()
    if field == "amount":
        return _parse_numeric(deal.get("amount"))
    rev_fields = deal.get("revenue_fields") if isinstance(deal.get("revenue_fields"), Mapping) else {}
    custom = deal.get("custom_fields") if isinstance(deal.get("custom_fields"), Mapping) else {}
    if field == "amount_in_home_currency":
        val = custom.get("amount_in_home_currency")
        if val is None:
            val = rev_fields.get("amount_in_home_currency")
        return _parse_numeric(val)
    if field.startswith("custom_fields."):
        return _parse_numeric(custom.get(field.removeprefix("custom_fields.")))
    return _parse_numeric(deal.get("amount"))


def _load_profile_snapshot_settings(store: Store) -> tuple[str, int]:
    row = store.conn.execute(
        """
        SELECT revenue_field, fiscal_year_start_month
        FROM public.workspace_semantic_profile
        WHERE team_id = %s
        """,
        (store.team_id,),
    ).fetchone()
    if not row:
        return "amount", DEFAULT_FY_START_MONTH
    rev_field = str(row.get("revenue_field") or "amount").strip() or "amount"
    fy_month = int(row.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    return rev_field, fy_month


def take_live_snapshot(
    store: Store,
    *,
    now: Callable[[], datetime] = utcnow,
    label: str = "live",
    definition_version: str = "core@v1",
    sync_deal_versions: bool = True,
    write_snapshot_deals: bool = False,
) -> UUID:
    """Create or replace today's lightweight live snapshot checkpoint in workspace timezone.

    As of Slice 3 (`AC-PLT-42`), live snapshots record the daily checkpoint in
    `public.snapshots` and freeze goals into `public.snapshot_goal_rows`, relying on
    change-only `public.deal_versions` for point-in-time deal state instead of
    photocopying every deal into `public.snapshot_deals` (pass `write_snapshot_deals=True`
    only when explicitly requesting legacy materialization).

    Never overwrites or deletes `is_demo = true` historical snapshots.
    """
    taken_at = now()
    tz_name = store.workspace_timezone()
    snap_day = local_date(taken_at, timezone_name=tz_name)
    start_ts, end_ts = day_bounds(snap_day, timezone_name=tz_name)
    revenue_field, fy_start_month = _load_profile_snapshot_settings(store)

    if sync_deal_versions:
        from forkops_core.connectors.sync.deal_versions import sync_live_deal_versions_from_mirror

        sync_live_deal_versions_from_mirror(
            store,
            observed_at=taken_at,
            full=True,
            basis="live",
        )

    # Replace any existing live snapshot on this workspace-local calendar day (keep is_demo=true intact).
    store.conn.execute(
        """
        DELETE FROM public.snapshots
        WHERE team_id = %s
          AND is_demo = false
          AND (snapshot_date = %s OR (taken_at >= %s AND taken_at < %s))
        """,
        (store.team_id, snap_day, start_ts, end_ts),
    )

    snapshot_id: UUID = store.conn.execute(
        """
        INSERT INTO public.snapshots
          (team_id, taken_at, snapshot_date, is_demo, label, definition_version, fiscal_year_start_month)
        VALUES (%s, %s, %s, false, %s, %s, %s)
        RETURNING snapshot_id
        """,
        (store.team_id, taken_at, snap_day, label, definition_version, fy_start_month),
    ).fetchone()["snapshot_id"]

    if write_snapshot_deals:
        deals = list(
            store.conn.execute(
                "SELECT * FROM public.deals WHERE team_id = %s ORDER BY hubspot_id",
                (store.team_id,),
            ).fetchall()
        )
        if deals:
            with store.conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO public.snapshot_deals (
                      team_id, snapshot_id, hubspot_id, dealname, amount, closedate,
                      dealstage_id, dealstage, owner_email, forecast_category, segment,
                      forecast_category_captured, segment_captured,
                      pipeline_id, dealtype, createdate, primary_company_id,
                      revenue_fields, calibrated_amount
                    )
                    VALUES (
                      %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s,
                      %s, %s,
                      %s, %s, %s, %s,
                      %s, %s
                    )
                    """,
                    [
                        (
                            store.team_id,
                            snapshot_id,
                            d["hubspot_id"],
                            d.get("dealname"),
                            d.get("amount"),
                            d.get("closedate"),
                            d.get("dealstage_id"),
                            d.get("dealstage"),
                            d.get("owner_email"),
                            d.get("forecast_category"),
                            d.get("segment"),
                            d.get("forecast_category") is not None,
                            d.get("segment") is not None,
                            d.get("pipeline_id"),
                            d.get("dealtype"),
                            d.get("createdate"),
                            d.get("primary_company_id"),
                            Jsonb(
                                {
                                    **(d.get("revenue_fields") or {}),
                                    "calibrated_revenue_field": revenue_field,
                                }
                            ),
                            compute_calibrated_amount(d, revenue_field),
                        )
                        for d in deals
                    ],
                )

    capture_snapshot_goals(store.conn, store.team_id, snapshot_id)
    return snapshot_id
