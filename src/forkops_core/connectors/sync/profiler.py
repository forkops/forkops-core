"""Zero-API-call Postgres mirror semantic profiler populating `public.workspace_semantic_profile`."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from forkops_core.connectors.hubspot.client import validate_currency_code
from forkops_core.db.store import Store
from forkops_core.time import DEFAULT_FY_START_MONTH, utcnow

DEMO_PORTAL_ID = "999000001"


def _clean_pipeline_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _table_has_column(store: Store, table_name: str, column_name: str) -> bool:
    row = store.conn.execute(
        """
        SELECT EXISTS (
          SELECT 1
          FROM pg_catalog.pg_attribute a
          WHERE a.attrelid = to_regclass(%s)
            AND a.attname = %s
            AND a.attnum > 0
            AND NOT a.attisdropped
        ) AS ok
        """,
        (f"public.{table_name}", column_name),
    ).fetchone()
    return bool(row and row.get("ok"))


def _explicit_pinned_pipeline_id(store: Store) -> str | None:
    """Return any explicitly pinned workspace/connection pipeline without failing on optional overlay columns."""
    if _table_has_column(store, "hubspot_connections", "pipeline_id"):
        row = store.conn.execute(
            """
            SELECT pipeline_id
            FROM public.hubspot_connections
            WHERE team_id = %s
              AND pipeline_id IS NOT NULL
              AND btrim(pipeline_id) <> ''
            LIMIT 1
            """,
            (store.team_id,),
        ).fetchone()
        pid = _clean_pipeline_id(row.get("pipeline_id") if row else None)
        if pid:
            return pid

    if _table_has_column(store, "workspaces", "default_pipeline_id"):
        row = store.conn.execute(
            """
            SELECT default_pipeline_id
            FROM public.workspaces
            WHERE team_id = %s
              AND default_pipeline_id IS NOT NULL
              AND btrim(default_pipeline_id) <> ''
            LIMIT 1
            """,
            (store.team_id,),
        ).fetchone()
        pid = _clean_pipeline_id(row.get("default_pipeline_id") if row else None)
        if pid:
            return pid

    ws_row = store.conn.execute(
        "SELECT metadata FROM public.workspaces WHERE team_id = %s",
        (store.team_id,),
    ).fetchone()
    ws_meta = ws_row.get("metadata") if ws_row and isinstance(ws_row.get("metadata"), dict) else {}
    return _clean_pipeline_id(ws_meta.get("default_pipeline_id"))


def _first_known_pipeline_id(store: Store) -> str | None:
    row = store.conn.execute(
        """
        SELECT pipeline_id
        FROM public.pipeline_stages
        WHERE team_id = %s
        ORDER BY is_default_pipeline DESC, pipeline_id ASC
        LIMIT 1
        """,
        (store.team_id,),
    ).fetchone()
    return _clean_pipeline_id(row.get("pipeline_id") if row else None)


def refresh_workspace_semantic_profile(
    store: Store,
    *,
    now: datetime | None = None,
    pinned_pipeline_id: str | None = None,
    fallback_pipeline_id: str | None = None,
) -> dict[str, Any]:
    """Profile mirrored Postgres data and upsert `workspace_semantic_profile`.

    Strictly preserves `calibration_status = 'owner_confirmed'` choices and explicit
    connection/workspace pipeline pins. Otherwise selects the most-active pipeline by
    deal count, falling back to `fallback_pipeline_id` / first pipeline only when there
    are 0 mirrored deals.
    """
    ts = now or utcnow()
    existing = store.conn.execute(
        "SELECT * FROM public.workspace_semantic_profile WHERE team_id = %s",
        (store.team_id,),
    ).fetchone()
    if existing and existing.get("calibration_status") == "owner_confirmed":
        return dict(existing)

    state = store.all_state()
    portal_id = state.get("hubspot.portal_id")
    currency = validate_currency_code(state.get("hubspot.company_currency")) or "USD"

    deals = list(
        store.conn.execute(
            "SELECT pipeline_id, amount, revenue_fields, dealtype FROM public.deals WHERE team_id = %s",
            (store.team_id,),
        ).fetchall()
    )
    pipe_counts = Counter(
        pid for d in deals if (pid := _clean_pipeline_id(d.get("pipeline_id"))) is not None
    )
    pinned = _clean_pipeline_id(pinned_pipeline_id) or _explicit_pinned_pipeline_id(store)
    fallback_pid = _clean_pipeline_id(fallback_pipeline_id)
    if pinned:
        default_pipeline_id: str | None = pinned
    elif pipe_counts:
        default_pipeline_id = min(
            pipe_counts.items(),
            key=lambda item: (-item[1], 0 if item[0] == fallback_pid else 1, item[0]),
        )[0]
    else:
        default_pipeline_id = (
            fallback_pid
            or _clean_pipeline_id(state.get("hubspot.pipeline_id"))
            or _first_known_pipeline_id(store)
        )

    # Prefer `amount_in_home_currency` when multi-currency deals populate home currency reliably.
    currencies_seen = {
        str((d.get("revenue_fields") or {}).get("deal_currency_code")).upper()
        for d in deals
        if isinstance(d.get("revenue_fields"), dict) and (d.get("revenue_fields") or {}).get("deal_currency_code")
    }
    home_populated = sum(
        1
        for d in deals
        if isinstance(d.get("revenue_fields"), dict)
        and (d.get("revenue_fields") or {}).get("amount_in_home_currency") is not None
    )
    revenue_field = (
        "amount_in_home_currency"
        if len(currencies_seen) > 1 and deals and (home_populated / len(deals)) >= 0.8
        else "amount"
    )

    fy_start_month = DEFAULT_FY_START_MONTH if portal_id == DEMO_PORTAL_ID else (
        int(existing["fiscal_year_start_month"]) if existing and existing.get("fiscal_year_start_month") else DEFAULT_FY_START_MONTH
    )

    evidence = {
        "deal_count": len(deals),
        "pipeline_counts": dict(pipe_counts),
        "currencies_seen": sorted(currencies_seen),
        "home_currency_populated": home_populated,
    }

    store.conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (
          team_id, fiscal_year_start_month, revenue_field, currency_code,
          default_pipeline_id, calibration_status, calibration_evidence, profiled_at, updated_at
        )
        VALUES (%s, %s, %s, %s, %s, 'auto_profiled', %s, %s, %s)
        ON CONFLICT (team_id) DO UPDATE SET
          fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
          revenue_field = EXCLUDED.revenue_field,
          currency_code = EXCLUDED.currency_code,
          default_pipeline_id = EXCLUDED.default_pipeline_id,
          calibration_status = 'auto_profiled',
          calibration_evidence = EXCLUDED.calibration_evidence,
          profiled_at = EXCLUDED.profiled_at,
          updated_at = EXCLUDED.updated_at
        """,
        (
            store.team_id,
            fy_start_month,
            revenue_field,
            currency,
            default_pipeline_id,
            Jsonb(evidence),
            ts,
            ts,
        ),
    )
    return {
        "team_id": store.team_id,
        "fiscal_year_start_month": fy_start_month,
        "revenue_field": revenue_field,
        "currency_code": currency,
        "default_pipeline_id": default_pipeline_id,
        "calibration_status": "auto_profiled",
        "calibration_evidence": evidence,
    }
