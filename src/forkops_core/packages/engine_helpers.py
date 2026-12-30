"""Shared deterministic helpers for ForkOps official base compute engines."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.goals.service import (
    _compute_monthly_rollups,
    resolve_goal_metric,
)
from forkops_core.packages.semantic_profile import (
    DEFAULT_CLOSE_DATE_FIELD,
    DEFAULT_REVENUE_FIELD,
    PROP_NAME_RE,
    evaluate_shared_rules_on_deals,
    extract_deal_close_date,
    extract_deal_revenue_amount,
    resolve_rulebook,
    resolve_rulebook_inheritance,
)
from forkops_core.protocols.goals import hierarchy_dimension_key
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    DEFAULT_TIMEZONE,
    active_workspace_zone,
    canonicalize_timezone,
    fiscal_quarter_for_date,
    fiscal_year,
    period_bounds,
    period_label,
    resolve_zone,
    validate_fy_start_month,
)


def workspace_timezone(reader: Any) -> str:
    """Resolve canonical workspace IANA timezone from `reader.workspace()` (fallback America/Chicago)."""
    ws_attr = getattr(reader, "workspace", None)
    ws = ws_attr() if callable(ws_attr) else (ws_attr if isinstance(ws_attr, Mapping) else None)
    if isinstance(ws, Mapping) and ws.get("timezone"):
        return canonicalize_timezone(str(ws["timezone"]))
    if hasattr(reader, "sync_state_map"):
        try:
            st = reader.sync_state_map()
            if isinstance(st, Mapping) and st.get("workspace.timezone"):
                return canonicalize_timezone(str(st["workspace.timezone"]))
        except Exception:
            pass
    elif hasattr(reader, "rows"):
        try:
            for r in reader.rows("sync_state"):
                if r.get("key") == "workspace.timezone" and r.get("value"):
                    return canonicalize_timezone(str(r["value"]))
        except Exception:
            pass
    return DEFAULT_TIMEZONE


def workspace_zone(reader: Any):
    return resolve_zone(workspace_timezone(reader))


def to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def float_opt(value: Any, default: float) -> float:
    parsed = to_float(value)
    return default if parsed is None else parsed


def to_date(value: Any, *, tz_name: str | None = None) -> date | None:
    if value is None:
        return None
    tz = resolve_zone(tz_name) if tz_name else active_workspace_zone()
    if isinstance(value, datetime):
        return value.astimezone(tz).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            if raw.isdigit() and len(raw) >= 10:
                ts = int(raw)
                if len(raw) >= 13:
                    ts = ts / 1000.0
                return datetime.fromtimestamp(ts, tz).date()
            if "T" in raw or " " in raw:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return dt.astimezone(tz).date() if dt.tzinfo else dt.date()
            return date.fromisoformat(raw[:10])
        except (ValueError, OverflowError, OSError):
            return None
    return None


def stage_class(stage: Any) -> str:
    norm = str(stage or "").strip().lower()
    if norm in {"closed won", "closedwon", "closed_won"}:
        return "closed_won"
    if norm in {"closed lost", "closedlost", "closed_lost"}:
        return "closed_lost"
    return "open"


def fiscal_quarter_label(d: date, fy_start_month: int = DEFAULT_FY_START_MONTH) -> str:
    return period_label(d, fy_start_month=fy_start_month)


def quarter_ordinal(d: date, fy_start_month: int = DEFAULT_FY_START_MONTH) -> int:
    m = validate_fy_start_month(fy_start_month)
    fy = fiscal_year(d, m)
    q_idx = ((d.month - m) % 12) // 3
    return fy * 4 + q_idx


def prior_fiscal_quarters(
    current_fq: str,
    count: int,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> list[tuple[str, date, date]]:
    """Return up to `count` completed fiscal quarters immediately preceding `current_fq` (most recent first)."""
    if count <= 0:
        return []
    m = validate_fy_start_month(fy_start_month)
    cur_start, _ = period_bounds(current_fq, fy_start_month=m)
    out: list[tuple[str, date, date]] = []
    anchor = cur_start
    for _ in range(count):
        prev_end = anchor - timedelta(days=1)
        prev_label = period_label(prev_end, fy_start_month=m)
        prev_start, prev_bound_end = period_bounds(prev_label, fy_start_month=m)
        out.append((prev_label, prev_start, prev_bound_end))
        anchor = prev_start
    return out


def is_real_pg_connection(conn: Any) -> bool:
    if conn is None:
        return False
    try:
        import psycopg

        return isinstance(conn, psycopg.Connection)
    except Exception:
        return False


_CALIBRATION_STATUS_MAP: dict[str, str] = {
    "owner_confirmed": "confirmed",
    "confirmed": "confirmed",
    "auto_profiled": "auto_inferred",
    "auto_inferred": "auto_inferred",
    "uncalibrated": "auto_inferred",
    "needs_review": "needs_review",
}


def _normalize_profile_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize `0001_core_v1.sql` (`calibration_status` / `calibration_evidence`) for `resolve_semantic_profile`."""
    row = dict(raw)
    if "status" not in row or row["status"] is None:
        cal = str(row.get("calibration_status") or "").strip().lower()
        row["status"] = _CALIBRATION_STATUS_MAP.get(cal, "auto_inferred")
    else:
        st = str(row["status"]).strip().lower()
        row["status"] = _CALIBRATION_STATUS_MAP.get(st, st)
    if "evidence" not in row and isinstance(row.get("calibration_evidence"), Mapping):
        row["evidence"] = dict(row["calibration_evidence"])
    return row


def fetch_rulebook_versions(reader, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return Workspace Rulebook versions newest-first across PG Reader, DemoMemoryReader, and stubs."""
    explicit = getattr(reader, "rulebook_versions", None)
    if callable(explicit):
        try:
            rows = explicit(limit=limit)
            if isinstance(rows, list):
                return [dict(r) for r in rows]
        except Exception:
            pass
    conn = getattr(reader, "conn", None)
    team_id = getattr(reader, "team_id", None)
    if is_real_pg_connection(conn) and team_id is not None:
        try:
            rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else nullcontext()
            with rls_ctx:
                with conn.transaction():
                    reg = conn.execute(
                        "SELECT to_regclass('public.workspace_rulebook_versions') AS reg"
                    ).fetchone()
                    if not reg or reg.get("reg") is None:
                        return []
                    rows = conn.execute(
                        """
                        SELECT team_id, version, profile, shared_rules, note, created_by, created_at
                        FROM public.workspace_rulebook_versions
                        WHERE team_id = %s
                        ORDER BY version DESC
                        LIMIT %s
                        """,
                        (team_id, max(1, min(100, int(limit)))),
                    ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []
    if hasattr(reader, "rows"):
        try:
            rows = list(reader.rows("workspace_rulebook_versions"))
            rows.sort(key=lambda r: int(r.get("version") or 0), reverse=True)
            return [dict(r) for r in rows[: max(1, min(100, int(limit)))]]
        except Exception:
            pass
    return []


def fetch_latest_rulebook_row(reader, *, version: int | None = None) -> dict[str, Any] | None:
    """Return requested or latest `workspace_rulebook_versions` row (None on pre-0010 DBs or empty)."""
    explicit = getattr(reader, "latest_rulebook_version", None)
    if callable(explicit):
        try:
            fetched = explicit(version=version) if version is not None else explicit()
            if isinstance(fetched, Mapping):
                return dict(fetched)
        except TypeError:
            if version is None:
                fetched = explicit()
                if isinstance(fetched, Mapping):
                    return dict(fetched)
        except Exception:
            pass
    conn = getattr(reader, "conn", None)
    team_id = getattr(reader, "team_id", None)
    if is_real_pg_connection(conn) and team_id is not None:
        try:
            rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else nullcontext()
            with rls_ctx:
                with conn.transaction():
                    reg = conn.execute(
                        "SELECT to_regclass('public.workspace_rulebook_versions') AS reg"
                    ).fetchone()
                    if not reg or reg.get("reg") is None:
                        return None
                    if version is not None:
                        row = conn.execute(
                            """
                            SELECT team_id, version, profile, shared_rules, note, created_by, created_at
                            FROM public.workspace_rulebook_versions
                            WHERE team_id = %s AND version = %s
                            """,
                            (team_id, int(version)),
                        ).fetchone()
                    else:
                        row = conn.execute(
                            """
                            SELECT team_id, version, profile, shared_rules, note, created_by, created_at
                            FROM public.workspace_rulebook_versions
                            WHERE team_id = %s
                            ORDER BY version DESC
                            LIMIT 1
                            """,
                            (team_id,),
                        ).fetchone()
            return dict(row) if isinstance(row, Mapping) else None
        except Exception:
            return None
    versions = fetch_rulebook_versions(reader, limit=100)
    if not versions:
        return None
    if version is not None:
        for row in versions:
            if int(row.get("version") or 0) == int(version):
                return dict(row)
        return None
    return dict(versions[0])


def _load_legacy_semantic_profile_row(reader) -> dict[str, Any] | None:
    explicit = getattr(reader, "semantic_profile", None)
    if callable(explicit):
        fetched = explicit()
        return _normalize_profile_row(fetched) if isinstance(fetched, Mapping) else None
    if isinstance(explicit, Mapping):
        return _normalize_profile_row(explicit)
    cache = getattr(reader, "_semantic_profile_cache", None)
    team_id = getattr(reader, "team_id", None)
    if isinstance(cache, dict) and team_id in cache and isinstance(cache[team_id], Mapping):
        return _normalize_profile_row(cache[team_id])
    conn = getattr(reader, "conn", None)
    if is_real_pg_connection(conn) and team_id is not None:
        rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else nullcontext()
        with rls_ctx:
            with conn.transaction():
                row = conn.execute(
                    """SELECT team_id, fiscal_year_start_month, revenue_field, currency_code,
                              default_pipeline_id, excluded_deal_types, excluded_stage_ids,
                              excluded_owner_emails, dimension_mappings, calibration_status,
                              calibration_evidence, profiled_at, updated_at
                       FROM public.workspace_semantic_profile
                       WHERE team_id = %s""",
                    (team_id,),
                ).fetchone()
        if isinstance(row, Mapping):
            return _normalize_profile_row(row)
    return None


def load_engine_rulebook(reader) -> dict[str, Any]:
    """Load latest versioned Workspace Rulebook with seamless `workspace_semantic_profile` fallback."""
    legacy_row = _load_legacy_semantic_profile_row(reader)
    rb_row = fetch_latest_rulebook_row(reader)
    if rb_row is not None:
        return resolve_rulebook(rb_row, fallback_profile=legacy_row)
    if legacy_row is not None:
        return resolve_rulebook(None, fallback_profile=legacy_row)
    return resolve_rulebook(None)


def load_engine_semantic_profile(reader) -> dict[str, Any]:
    """Load workspace semantic profile + versioned Rulebook fields for engines and services."""
    return load_engine_rulebook(reader)


def is_history_syncing(reader: Any, state: Mapping[str, str] | None = None) -> bool:
    """Return True when background deal property history backfill is still in progress."""
    if state is None:
        if hasattr(reader, "sync_state_map"):
            try:
                state = reader.sync_state_map()
            except Exception:
                state = {}
        elif hasattr(reader, "rows"):
            try:
                state = {str(r["key"]): str(r["value"]) for r in reader.rows("sync_state") if r.get("value") is not None}
            except Exception:
                state = {}
        else:
            state = {}
    if str(state.get("hubspot.history_backfill_pending") or "").strip() == "1":
        return True
    for key in ("history.pending_ids", "hubspot.history_pending_ids"):
        raw = state.get(key)
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, list) and any(str(x).strip() for x in parsed):
            return True
    return False


def load_engine_custom_fields(reader, rev_field: str) -> dict[str, dict[str, Any]]:
    if rev_field == DEFAULT_REVENUE_FIELD:
        return {}
    if rev_field == "amount_in_home_currency":
        prop = "amount_in_home_currency"
    elif rev_field.startswith("custom_fields."):
        prop = rev_field[len("custom_fields."):]
        if not PROP_NAME_RE.fullmatch(prop):
            return {}
    else:
        return {}
    conn = getattr(reader, "conn", None)
    team_id = getattr(reader, "team_id", None)
    if not is_real_pg_connection(conn) or team_id is None:
        return {}
    try:
        from psycopg import sql as psql

        query = psql.SQL(
            "SELECT hubspot_id, custom_fields->>{} AS val FROM public.deals WHERE team_id = %s"
        ).format(psql.Literal(prop))
        rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else nullcontext()
        with rls_ctx:
            with conn.transaction():
                rows = conn.execute(query, (team_id,)).fetchall()
        return {
            str(r["hubspot_id"]): {prop: r["val"]}
            for r in rows
            if r.get("hubspot_id") not in (None, "")
        }
    except Exception:
        return {}


def load_deal_history_stream(
    reader,
    properties: tuple[str, ...] = ("dealstage", "closedate", "amount"),
) -> list[dict[str, Any]]:
    """Load ordered deal_property_history rows safely across live Reader and offline stubs."""
    stream_fn = getattr(reader, "deal_history_stream", None)
    if callable(stream_fn):
        try:
            rows = stream_fn(properties=properties)
            if isinstance(rows, list):
                return rows
        except TypeError:
            try:
                rows = stream_fn()
                if isinstance(rows, list):
                    return rows
            except Exception:
                pass
        except Exception:
            pass
    direct = getattr(reader, "deal_property_history", None)
    if isinstance(direct, list):
        allowed = set(properties)
        return [dict(r) for r in direct if r.get("property_name") in allowed]
    conn = getattr(reader, "conn", None)
    stub = getattr(conn, "deal_property_history", None)
    if isinstance(stub, list):
        allowed = set(properties)
        return [dict(r) for r in stub if r.get("property_name") in allowed]
    return []


def load_stage_label_map(reader, deals: list[Mapping[str, Any]]) -> dict[str, str]:
    """Map raw HubSpot stage IDs to readable stage labels from deals and optional pipeline_stages."""
    mapping: dict[str, str] = {}
    conn = getattr(reader, "conn", None)
    team_id = getattr(reader, "team_id", None)
    if is_real_pg_connection(conn) and team_id is not None:
        try:
            with conn.transaction():
                rows = conn.execute(
                    """SELECT stage_id, stage_label
                       FROM public.pipeline_stages
                       WHERE team_id = %s""",
                    (team_id,),
                ).fetchall()
            for r in rows:
                sid = str(r.get("stage_id") or "").strip()
                lbl = str(r.get("stage_label") or "").strip()
                if sid and lbl:
                    mapping[sid] = lbl
        except Exception:
            pass
    stub_stages = getattr(reader, "pipeline_stages", None) or getattr(conn, "pipeline_stages", None)
    if isinstance(stub_stages, list):
        for r in stub_stages:
            sid = str(r.get("stage_id") or "").strip()
            lbl = str(r.get("stage_label") or "").strip()
            if sid and lbl:
                mapping[sid] = lbl
    for d in deals:
        sid = str(d.get("dealstage_id") or "").strip()
        lbl = str(d.get("dealstage") or "").strip()
        if sid and lbl and sid not in mapping:
            mapping[sid] = lbl
    return mapping


def load_snapshots_and_deals(reader) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """Safely load snapshots and snapshot_deals without sending unhandled SQL to minimal stubs."""
    conn = getattr(reader, "conn", None)
    explicit_snaps = getattr(reader, "backtest_snapshots", None)
    explicit_deals = getattr(reader, "backtest_snapshot_deals", None)
    if isinstance(explicit_snaps, list) and isinstance(explicit_deals, Mapping):
        return list(explicit_snaps), {str(k): list(v) for k, v in explicit_deals.items()}
    if not is_real_pg_connection(conn):
        conn_snaps = getattr(conn, "snapshots", None)
        conn_sdeals = getattr(conn, "snapshot_deals", None)
        if isinstance(conn_snaps, list) and isinstance(conn_sdeals, Mapping):
            return list(conn_snaps), {str(k): list(v) for k, v in conn_sdeals.items()}
        if hasattr(reader, "rows"):
            try:
                return list(reader.rows("snapshots")), {}
            except Exception:
                return [], {}
        return [], {}
    try:
        snaps = list(reader.rows("snapshots"))
    except Exception:
        return [], {}
    return snaps, {}


def filter_deal_for_engine(
    deal: Mapping[str, Any],
    *,
    selected_pipeline: str | None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, Any] | None,
    allowed_deal_ids: frozenset[str] | None = None,
) -> bool:
    if allowed_deal_ids is not None:
        hid = str(deal.get("hubspot_id") or "").strip()
        if not hid or hid not in allowed_deal_ids:
            return False
    if selected_pipeline:
        sel = str(selected_pipeline).strip() or "default"
        deal_pipeline = str(deal.get("pipeline_id") or "").strip() or "default"
        if deal_pipeline != sel:
            return False
    exclude_types = {
        str(t).strip().lower()
        for t in (config.get("exclude_deal_types") or [])
        if isinstance(t, str) and t.strip()
    }
    if exclude_types and str(deal.get("dealtype") or "").strip().lower() in exclude_types:
        return False
    min_amt = to_float(config.get("min_deal_amount"))
    if min_amt is not None:
        amt = to_float(deal.get("amount")) or 0.0
        if amt < min_amt:
            return False
    if row_scope:
        scope_owners = row_scope.get("owner_emails")
        if scope_owners is not None:
            allowed_owners = {str(e).strip().lower() for e in scope_owners if str(e).strip()}
            if str(deal.get("owner_email") or "").strip().lower() not in allowed_owners:
                return False
        else:
            scope_owner = str(row_scope.get("owner_email") or "").strip().lower()
            if scope_owner and str(deal.get("owner_email") or "").strip().lower() != scope_owner:
                return False
        scope_seg = str(row_scope.get("segment") or "").strip().lower()
        if scope_seg and str(deal.get("segment") or "").strip().lower() != scope_seg:
            return False
        scope_pipe = str(row_scope.get("pipeline_id") or "").strip()
        if scope_pipe and (str(deal.get("pipeline_id") or "").strip() or "default") != scope_pipe:
            return False
    return True


def _apply_dimension_segment_mapping(
    deal: dict[str, Any],
    *,
    dimension_mappings: Mapping[str, Any],
    segments: Mapping[str, Any],
) -> None:
    """Populate `deal['segment']` from Workspace Rulebook `dimension_mappings` / `segments` when unset."""
    if deal.get("segment"):
        return
    seg_map = dimension_mappings.get("segment")
    source = str(seg_map.get("source") or "").strip() if isinstance(seg_map, Mapping) else (str(seg_map).strip() if isinstance(seg_map, str) else "")
    if source:
        if source.startswith("deals.custom_fields."):
            prop = source[len("deals.custom_fields."):]
            cf = deal.get("custom_fields")
            if isinstance(cf, Mapping) and cf.get(prop):
                deal["segment"] = str(cf[prop]).strip()
                return
        elif source.startswith("deals.revenue_fields."):
            prop = source[len("deals.revenue_fields."):]
            rf = deal.get("revenue_fields")
            if isinstance(rf, Mapping) and rf.get(prop):
                deal["segment"] = str(rf[prop]).strip()
                return
        elif source.startswith("deals."):
            prop = source[len("deals."):]
            if deal.get(prop):
                deal["segment"] = str(deal[prop]).strip()
                return
    if segments:
        amt = to_float(deal.get("amount"))
        emp = to_float(deal.get("company_employees") or (deal.get("revenue_fields") or {}).get("company_size"))
        for seg_key, seg_def in segments.items():
            if not isinstance(seg_def, Mapping):
                continue
            min_amt = to_float(seg_def.get("min_amount"))
            max_amt = to_float(seg_def.get("max_amount"))
            min_emp = to_float(seg_def.get("min_employees"))
            max_emp = to_float(seg_def.get("max_employees"))
            has_bounds = any(x is not None for x in (min_amt, max_amt, min_emp, max_emp))
            if not has_bounds:
                continue
            if min_amt is not None and (amt is None or amt < min_amt):
                continue
            if max_amt is not None and (amt is None or amt > max_amt):
                continue
            if min_emp is not None and (emp is None or emp < min_emp):
                continue
            if max_emp is not None and (emp is None or emp > max_emp):
                continue
            deal["segment"] = str(seg_def.get("label") or seg_key)
            return


def project_engine_deals_with_provenance(
    deals: list[Mapping[str, Any]],
    *,
    reader,
    profile: Mapping[str, Any],
    selected_pipeline: str | None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, Any] | None,
    allowed_deal_ids: frozenset[str] | None = None,
    package_rules: list[Mapping[str, Any]] | None = None,
    package_overrides: Mapping[str, Any] | None = None,
    apply_shared_rules: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """Project deals inheriting Workspace Rulebook exclusions, fields, segments, and shared rules.

    Returns `(projected_deals, overrides_rulebook_provenance, rulebook_rule_impacts)`.
    """
    inherited = resolve_rulebook_inheritance(
        profile,
        package_config=config,
        package_rules=package_rules,
        package_overrides=package_overrides,
    )
    eff_prof = inherited["effective_profile"]
    ex_types = {
        str(t).strip().lower()
        for t in (eff_prof.get("excluded_deal_types") or ())
        if isinstance(t, str) and t.strip()
    }
    ex_stages = {
        str(s).strip()
        for s in (eff_prof.get("excluded_stage_ids") or ())
        if isinstance(s, str) and s.strip()
    }
    ex_stages_lower = {s.lower() for s in ex_stages}
    ex_owners = {
        str(e).strip().lower()
        for e in (eff_prof.get("excluded_owner_emails") or ())
        if isinstance(e, str) and e.strip()
    }
    rev_field = str(eff_prof.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    close_field = eff_prof.get("close_date_field")
    dim_mappings = eff_prof.get("dimension_mappings") if isinstance(eff_prof.get("dimension_mappings"), Mapping) else {}
    segments = eff_prof.get("segments") if isinstance(eff_prof.get("segments"), Mapping) else {}

    custom_fields_by_id: dict[str, dict[str, Any]] = {}
    if rev_field != DEFAULT_REVENUE_FIELD and any("custom_fields" not in d for d in deals):
        custom_fields_by_id = load_engine_custom_fields(reader, rev_field)
    if close_field and close_field != DEFAULT_CLOSE_DATE_FIELD and any("custom_fields" not in d for d in deals):
        close_cf = load_engine_custom_fields(reader, str(close_field))
        for hid, props in close_cf.items():
            custom_fields_by_id.setdefault(hid, {}).update(props)

    # Strip `exclude_deal_types` from config when rulebook inheritance already reconciled exclusions
    # (so an explicit `override_rulebook_exclusions` or `include_deal_types` is respected cleanly).
    effective_filter_cfg = dict(config)
    if inherited["overrides_rulebook"] and "excluded_deal_types" in inherited["overridden_keys"]:
        effective_filter_cfg.pop("exclude_deal_types", None)

    projected: list[dict[str, Any]] = []
    for raw in deals:
        if ex_types and str(raw.get("dealtype") or "").strip().lower() in ex_types:
            continue
        if ex_stages:
            sid = str(raw.get("dealstage_id") or "").strip()
            slabel = str(raw.get("dealstage") or "").strip().lower()
            if (sid and sid in ex_stages) or (slabel and slabel in ex_stages_lower):
                continue
        if ex_owners and str(raw.get("owner_email") or "").strip().lower() in ex_owners:
            continue

        needs_copy = (
            rev_field != DEFAULT_REVENUE_FIELD
            or (close_field and close_field != DEFAULT_CLOSE_DATE_FIELD)
            or bool(dim_mappings.get("segment"))
            or bool(segments)
        )
        deal = dict(raw) if needs_copy else raw  # type: ignore[assignment]
        hid = str(raw.get("hubspot_id") or "")
        if needs_copy and "custom_fields" not in deal and hid in custom_fields_by_id:
            deal["custom_fields"] = custom_fields_by_id[hid]
        if rev_field != DEFAULT_REVENUE_FIELD and ("custom_fields" in deal or "revenue_fields" in deal):
            deal["amount"] = extract_deal_revenue_amount(deal, rev_field)
        if close_field and close_field != DEFAULT_CLOSE_DATE_FIELD:
            recog_close = extract_deal_close_date(deal, str(close_field))
            if recog_close is not None:
                deal["closedate"] = recog_close
        if needs_copy and (dim_mappings.get("segment") or segments):
            _apply_dimension_segment_mapping(deal, dimension_mappings=dim_mappings, segments=segments)

        if filter_deal_for_engine(
            deal,
            selected_pipeline=selected_pipeline,
            config=effective_filter_cfg,
            row_scope=row_scope,
            allowed_deal_ids=allowed_deal_ids,
        ):
            projected.append(deal)

    shared_impacts: list[dict[str, Any]] = []
    if apply_shared_rules and inherited["effective_shared_rules"]:
        projected, shared_impacts = evaluate_shared_rules_on_deals(
            projected,
            inherited["effective_shared_rules"],
        )

    return projected, inherited["provenance"], shared_impacts


def project_engine_deals(
    deals: list[Mapping[str, Any]],
    *,
    reader,
    profile: Mapping[str, Any],
    selected_pipeline: str | None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, Any] | None,
    allowed_deal_ids: frozenset[str] | None = None,
    package_rules: list[Mapping[str, Any]] | None = None,
    package_overrides: Mapping[str, Any] | None = None,
    apply_shared_rules: bool = True,
) -> list[dict[str, Any]]:
    projected, _, _ = project_engine_deals_with_provenance(
        deals,
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config=config,
        row_scope=row_scope,
        allowed_deal_ids=allowed_deal_ids,
        package_rules=package_rules,
        package_overrides=package_overrides,
        apply_shared_rules=apply_shared_rules,
    )
    return projected


def collect_won_deals(
    deals: list[Mapping[str, Any]],
    *,
    owner_labels: Mapping[str, str] | None = None,
    start_date: date,
    end_date: date,
    max_rows: int = 250,
    tz_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return period-scoped Closed Won deals sorted by amount desc, then latest close date."""
    labels = owner_labels or {}
    rows: list[dict[str, Any]] = []
    for d in deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"), tz_name=tz_name)
        if cdate is None or not (start_date <= cdate <= end_date):
            continue
        amt = round(to_float(d.get("amount")) or 0.0, 2)
        em = str(d.get("owner_email") or "").strip().lower()
        owner_name = str(labels.get(em) or d.get("owner_name") or em or "Unassigned")
        hid = str(d.get("hubspot_id") or "")
        rows.append({
            "hubspot_id": hid,
            "dealname": str(d.get("dealname") or hid or "Closed Won deal"),
            "owner_name": owner_name,
            "owner_email": em,
            "close_date": cdate.isoformat(),
            "amount": amt,
        })
    rows.sort(key=lambda r: (-r["amount"], -int((r["close_date"] or "0000-00-00").replace("-", "")), r["dealname"]))
    return rows[:max_rows]


def _dec_goal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _canonical_period_key(period: str, *, fy_start_month: int) -> str:
    clean = str(period or "").strip()
    if not clean:
        return ""
    try:
        start, _ = period_bounds(clean, fy_start_month=fy_start_month)
        parts = clean.split()
        if len(parts) == 2 and parts[1].upper().startswith("Q"):
            return fiscal_quarter_for_date(start, fy_start_month=fy_start_month).lower()
        return period_label(start, monthly=True, fy_start_month=fy_start_month).lower()
    except ValueError:
        return clean.lower()


def _resolve_default_pipeline_id(reader: Any, explicit: str | None = None) -> str:
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    try:
        prof = load_engine_semantic_profile(reader)
        pid = str(prof.get("default_pipeline_id") or "").strip()
        if pid:
            return pid
    except Exception:
        pass
    if hasattr(reader, "sync_state_map"):
        try:
            pid = str((reader.sync_state_map() or {}).get("hubspot.pipeline_id") or "").strip()
            if pid:
                return pid
        except Exception:
            pass
    elif hasattr(reader, "rows"):
        try:
            for r in reader.rows("sync_state"):
                if r.get("key") == "hubspot.pipeline_id" and str(r.get("value") or "").strip():
                    return str(r["value"]).strip()
        except Exception:
            pass
    return "default"


def _resolve_fy_start(reader: Any, explicit: int | None = None) -> int:
    if explicit is not None:
        return validate_fy_start_month(explicit)
    try:
        prof = load_engine_semantic_profile(reader)
        if prof.get("fiscal_year_start_month") is not None:
            return validate_fy_start_month(int(prof["fiscal_year_start_month"]))
    except Exception:
        pass
    return DEFAULT_FY_START_MONTH


def _pipeline_match_priority(
    row_pipe: str | None,
    *,
    target_pid: str,
    is_default_selected: bool,
) -> int:
    """Return 2 for exact pipeline match, 1 for NULL fallback on default pipeline, 0 for excluded."""
    clean = str(row_pipe or "").strip()
    if clean:
        return 2 if clean == target_pid else 0
    return 1 if is_default_selected else 0


def load_effective_goals_bundle(
    reader: Any,
    *,
    period: str,
    metric: str = "closed_won",
    pipeline_id: str | None = None,
    default_pipeline_id: str | None = None,
    row_scope: Mapping[str, Any] | None = None,
    fy_start_month: int | None = None,
    program_slug: str | None = None,
    visible_node_keys: set[str] | frozenset[str] | None = None,
    allow_demo_full: bool = False,
) -> dict[str, Any]:
    """Load canonical effective goals (Tier 1 active/tombstone > Tier 2 HubSpot SUM > 3-month rollup).

    Enforces strict `pipeline_id` isolation (exact `pipeline_id == target` takes precedence over
    `pipeline_id IS NULL` on the default pipeline only; secondary pipelines NEVER inherit default
    or cross-pipeline targets; multiple pipelines are NEVER summed together) and Member Quota Visibility.
    """
    actor_role = str(getattr(reader, "actor_role", "owner") or "owner").strip().lower()
    actor_email = str(getattr(reader, "actor_email", "") or "").strip().lower()
    is_demo_actor = bool(getattr(getattr(reader, "actor", None), "is_demo", False))
    effective_scope = dict(row_scope) if isinstance(row_scope, Mapping) else dict(getattr(reader, "row_scope", {}) or {})
    scope_owners_raw = effective_scope.get("owner_emails")
    scope_owners: set[str] | None = None
    if scope_owners_raw is not None:
        scope_owners = {str(e).strip().lower() for e in scope_owners_raw if str(e).strip()}
    elif effective_scope.get("owner_email"):
        scope_owners = {str(effective_scope["owner_email"]).strip().lower()}
    scope_pipe = str(effective_scope.get("pipeline_id") or "").strip()

    demo_full = bool(allow_demo_full and is_demo_actor and scope_owners is None)
    fy_m = _resolve_fy_start(reader, fy_start_month)
    default_pid = _resolve_default_pipeline_id(reader, default_pipeline_id)
    # Persisted/explicit row_scope.pipeline_id always dominates caller selection.
    target_pid = scope_pipe or str(pipeline_id or "").strip() or default_pid
    is_default_selected = target_pid == default_pid

    canonical_metric, _ = resolve_goal_metric(metric)
    target_period_key = _canonical_period_key(period, fy_start_month=fy_m)

    # 1. Load Tier-1 active pointers + rows (BOTH active rows and tombstones).
    tier1_all: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    has_active_table_rows = False
    try:
        active_ptrs = list(reader.rows("goal_active"))
        has_active_table_rows = bool(active_ptrs)
        if active_ptrs:
            ptr_deleted: dict[tuple[str, str], bool] = {
                (str(p["version_id"]), str(p["row_id"])): bool(p.get("is_deleted", False))
                for p in active_ptrs
            }
            for row in reader.rows("goal_version_rows"):
                vr_key = (str(row.get("version_id")), str(row.get("row_id")))
                if vr_key not in ptr_deleted:
                    continue
                is_del = bool(ptr_deleted[vr_key] or row.get("is_deleted", False) or row.get("amount") is None)
                row_period = str(row.get("period") or "").strip()
                if not row_period:
                    continue
                row_metric_raw = str(row.get("metric") or "closed_won").strip().lower()
                try:
                    row_metric, _ = resolve_goal_metric(row_metric_raw)
                except Exception:
                    row_metric = row_metric_raw
                dim_type = str(row.get("dimension_type") or "").strip().lower()
                dim_key = str(row.get("dimension_key") or "").strip()
                dim_val = str(row.get("dimension_value") or "").strip()
                dim_val_norm = dim_val.lower()
                pipe_clean = str(row.get("pipeline_id") or "").strip() or None
                pipe_norm = pipe_clean or ""
                amt = None if is_del else _dec_goal(row.get("amount"))
                if not is_del and (amt is None or amt < 0):
                    continue
                gkey = (row_period, row_metric, dim_type, dim_key, dim_val_norm, pipe_norm)
                tier1_all[gkey] = {
                    "period": row_period,
                    "metric": row_metric,
                    "dimension_type": dim_type,
                    "dimension_key": dim_key,
                    "dimension_value": dim_val,
                    "dimension_value_norm": dim_val_norm,
                    "pipeline_id": pipe_clean,
                    "pipeline_id_norm": pipe_norm,
                    "amount": amt,
                    "is_deleted": is_del,
                    "source": str(row.get("source") or "runtime"),
                }
    except Exception:
        tier1_all = {}

    # 2. Load Tier-2 HubSpot targets (aggregated via SUM per dimensional key, target_amount > 0).
    hs_agg: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    has_hs_rows = False
    try:
        hs_goals = list(reader.rows("hubspot_goal_targets"))
        has_hs_rows = bool(hs_goals)
    except Exception:
        hs_goals = []
    for ht in hs_goals:
        raw_period = str(ht.get("period") or "").strip()
        amt = _dec_goal(ht.get("target_amount"))
        if not raw_period or amt is None or amt <= 0:
            continue
        owner_em = str(ht.get("owner_email") or "").strip().lower()
        dim_type = "rep" if owner_em else "team"
        dim_val = owner_em if owner_em else "team"
        ht_metric_raw = str(ht.get("metric") or "closed_won").strip().lower()
        try:
            ht_metric, _ = resolve_goal_metric(ht_metric_raw)
        except Exception:
            ht_metric = ht_metric_raw
        ht_pipe = str(ht.get("pipeline_id") or "").strip() or None
        pipe_norm = ht_pipe or ""
        gkey = (raw_period, ht_metric, dim_type, "", dim_val, pipe_norm)
        if gkey in hs_agg:
            hs_agg[gkey]["amount"] = hs_agg[gkey]["amount"] + amt
        else:
            hs_agg[gkey] = {
                "period": raw_period,
                "metric": ht_metric,
                "dimension_type": dim_type,
                "dimension_key": "",
                "dimension_value": dim_val,
                "dimension_value_norm": dim_val,
                "pipeline_id": ht_pipe,
                "pipeline_id_norm": pipe_norm,
                "amount": amt,
                "is_deleted": False,
                "source": "hubspot",
            }

    # 3. Combine direct effective goals (Tier-1 active rows + Tier-2 HubSpot rows not in Tier-1 active/tombstone).
    direct_rows: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    # Index Tier-1 keys by canonical period so 4-digit FY2027 suppression matches FY27 cleanly too.
    tier1_canonical_keys: set[tuple[str, str, str, str, str, str]] = set()
    for gkey, item in tier1_all.items():
        tier1_canonical_keys.add((_canonical_period_key(gkey[0], fy_start_month=fy_m), *gkey[1:]))
        if not item["is_deleted"] and item["amount"] is not None:
            direct_rows[gkey] = item

    hs_canonical_keys: set[tuple[str, str, str, str, str, str]] = set()
    for gkey, item in hs_agg.items():
        ckey = (_canonical_period_key(gkey[0], fy_start_month=fy_m), *gkey[1:])
        hs_canonical_keys.add(ckey)
        if ckey in tier1_canonical_keys:
            continue
        direct_rows[gkey] = item

    # 4. Synthesize 3-month -> quarterly rollups (excluding any key covered by Tier-1 active/tombstone or direct HubSpot).
    rollups = _compute_monthly_rollups(direct_rows, fy_start_month=fy_m)
    effective_rows: list[dict[str, Any]] = list(direct_rows.values())
    for qkey, rollup in rollups.items():
        ckey = (_canonical_period_key(qkey[0], fy_start_month=fy_m), *qkey[1:])
        if ckey in tier1_canonical_keys or ckey in hs_canonical_keys:
            continue
        effective_rows.append(rollup)

    # 5. Filter by period, metric, strict pipeline_id precedence, and Member Quota Visibility.
    rep_best: dict[str, tuple[int, Decimal, str]] = {}
    team_best: tuple[int, Decimal, str] | None = None
    hier_key_target = hierarchy_dimension_key(program_slug) if program_slug else None
    hier_best: dict[str, tuple[int, Decimal, str]] = {}
    visible_by_lower: dict[str, str] | None = (
        {str(k).strip().lower(): str(k).strip() for k in visible_node_keys if str(k).strip()}
        if visible_node_keys is not None
        else None
    )

    for row in effective_rows:
        if _canonical_period_key(row["period"], fy_start_month=fy_m) != target_period_key:
            continue
        if row["metric"] != canonical_metric:
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=target_pid,
            is_default_selected=is_default_selected,
        )
        if prio == 0:
            continue
        amt = row.get("amount")
        if amt is None or amt <= 0:
            continue
        src = str(row.get("source") or "runtime")
        dim_type = row["dimension_type"]
        dim_key = row["dimension_key"]
        dim_val_norm = row["dimension_value_norm"]

        if dim_type == "rep":
            if not dim_val_norm:
                continue
            if scope_owners is not None:
                if dim_val_norm not in scope_owners:
                    continue
            elif not demo_full and actor_role != "owner":
                if not actor_email or dim_val_norm != actor_email:
                    continue
            prev = rep_best.get(dim_val_norm)
            if prev is None or prio > prev[0]:
                rep_best[dim_val_norm] = (prio, amt, src)
        elif dim_type == "team":
            if scope_owners is not None:
                continue
            if team_best is None or prio > team_best[0]:
                team_best = (prio, amt, src)
        elif dim_type == "custom" and hier_key_target is not None and dim_key.lower() == hier_key_target:
            node_key_raw = str(row.get("dimension_value") or "").strip()
            node_key_norm = dim_val_norm
            if not node_key_norm:
                continue
            if actor_role != "owner" and not demo_full:
                # Non-owners only see hierarchy node targets explicitly inside an authorized subtree
                # (unscoped members/viewers never see peer/manager custom targets).
                if scope_owners is None or visible_by_lower is None or node_key_norm not in visible_by_lower:
                    continue
            elif visible_by_lower is not None and node_key_norm not in visible_by_lower:
                continue
            canonical_nk = visible_by_lower[node_key_norm] if visible_by_lower is not None else node_key_raw
            prev_h = hier_best.get(canonical_nk)
            if prev_h is None or prio > prev_h[0]:
                hier_best[canonical_nk] = (prio, amt, src)

    has_goal_versions = False
    if not (has_active_table_rows or has_hs_rows):
        try:
            has_goal_versions = bool(reader.rows("goal_versions"))
        except Exception:
            has_goal_versions = False

    quotas_by_owner = {em: val[1] for em, val in rep_best.items()}
    rep_sources = {em: val[2] for em, val in rep_best.items()}
    rep_quota_sum = sum(quotas_by_owner.values(), Decimal(0))
    team_goal = team_best[1] if team_best is not None else None
    team_source = team_best[2] if team_best is not None else None
    hierarchy_goals = {nk: val[1] for nk, val in hier_best.items()}
    hierarchy_sources = {nk: val[2] for nk, val in hier_best.items()}

    if team_goal is not None and team_goal > 0:
        effective_team_goal: Decimal | None = team_goal
        goal_basis = "explicit_team"
    elif rep_quota_sum > 0:
        effective_team_goal = rep_quota_sum
        goal_basis = "matched_rep_sum"
    else:
        effective_team_goal = None
        goal_basis = "missing"

    return {
        "rep_quotas": quotas_by_owner,
        "rep_sources": rep_sources,
        "rep_quota_sum": rep_quota_sum,
        "team_goal": team_goal,
        "team_source": team_source,
        "effective_team_goal": effective_team_goal,
        "goal_basis": goal_basis,
        "hierarchy_goals": hierarchy_goals,
        "hierarchy_sources": hierarchy_sources,
        "pipeline_id": target_pid,
        "has_live_goal_store_rows": has_active_table_rows or has_hs_rows or has_goal_versions,
    }


def load_active_goals_for_period(
    reader: Any,
    *,
    period: str,
    metric: str = "closed_won",
    row_scope: Mapping[str, Any] | None = None,
    pipeline_id: str | None = None,
    default_pipeline_id: str | None = None,
    fy_start_month: int | None = None,
) -> tuple[dict[str, Decimal], Decimal | None]:
    """Load active dimensional/rep goals with strict pipeline isolation, tombstones, and 3-month rollups."""
    bundle = load_effective_goals_bundle(
        reader,
        period=period,
        metric=metric,
        pipeline_id=pipeline_id,
        default_pipeline_id=default_pipeline_id,
        row_scope=row_scope,
        fy_start_month=fy_start_month,
    )
    return bundle["rep_quotas"], bundle["effective_team_goal"]


# ── Shared Display Number & Currency Formatting (zero cross-package coupling) ──

MINUS = "\u2212"  # True mathematical minus (−), never hyphen-minus (-).

_BAND_K_RE = re.compile(r"(\d)k\b")
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
    "AUD": "A$",
    "NZD": "NZ$",
    "JPY": "¥",
    "CHF": "CHF ",
}

_CURRENCY_CODE: ContextVar[str | None] = ContextVar("forkops_currency_code", default=None)


def currency_symbol(currency_code: str | None = None) -> str:
    """Resolve display currency prefix for an ISO 4217 currency code (defaults to '$')."""
    raw = currency_code if currency_code is not None else _CURRENCY_CODE.get()
    if not isinstance(raw, str) or not raw.strip():
        return "$"
    code = raw.strip().upper()
    if code in CURRENCY_SYMBOLS:
        return CURRENCY_SYMBOLS[code]
    if _ISO_CURRENCY_RE.fullmatch(code):
        return f"{code} "
    return "$"


@contextmanager
def currency_context(currency_code: str | None):
    """Temporarily bind default currency_code for nested display formatting calls."""
    token = _CURRENCY_CODE.set(currency_code)
    try:
        yield
    finally:
        _CURRENCY_CODE.reset(token)


def _fmt_dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        d = Decimal(str(value))
    except Exception:
        return None
    return d if d.is_finite() else None


def _round_half_up(value: Decimal, digits: int) -> Decimal:
    q = Decimal(1) if digits <= 0 else Decimal(10) ** (-digits)
    return value.quantize(q, rounding=ROUND_HALF_UP)


def money(value: Any, *, exact: bool = False, unit: str | None = None, currency_code: str | None = None) -> str:
    """Display money: exact under 10K; otherwise 3 significant figures with K/M/B."""
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    sym = currency_symbol(currency_code)
    if d == 0:
        if unit == "M":
            return f"{sym}0.00M"
        if unit == "K":
            return f"{sym}0K"
        if unit == "B":
            return f"{sym}0.00B"
        return f"{sym}0"
    sign = MINUS if d < 0 else ""
    a = abs(d)
    if exact or (a < Decimal(10_000) and unit is None):
        rounded = int(_round_half_up(a, 0))
        if rounded == 0:
            return f"{sym}0"
        return f"{sign}{sym}{rounded:,}"
    if unit is not None:
        div = {"K": Decimal(1_000), "M": Decimal(1_000_000), "B": Decimal(1_000_000_000)}[unit]
        digits = 0 if unit == "K" else 2
        r = _round_half_up(a / div, digits)
        return f"{sign}{sym}{r:.{digits}f}{unit}"
    for div, suf in (
        (Decimal(1_000), "K"),
        (Decimal(1_000_000), "M"),
        (Decimal(1_000_000_000), "B"),
    ):
        x = a / div
        if x >= Decimal(1000) and suf != "B":
            continue
        digits = 2 if x < Decimal(10) else 1 if x < Decimal(100) else 0
        r = _round_half_up(x, digits)
        if r >= Decimal(1000) and suf != "B":
            continue
        if r >= Decimal(100) and digits > 0:
            digits = 0
            r = _round_half_up(x, 0)
        elif r >= Decimal(10) and digits > 1:
            digits = 1
            r = _round_half_up(x, 1)
        return f"{sign}{sym}{r:.{digits}f}{suf}"
    return f"{sign}{sym}{int(_round_half_up(a, 0)):,}"


def signed_money(value: Any, *, exact: bool = False, unit: str | None = None, currency_code: str | None = None) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    if d == 0:
        return money(0, exact=exact, unit=unit, currency_code=currency_code)
    formatted = money(d, exact=exact, unit=unit, currency_code=currency_code)
    return ("+" + formatted) if d > 0 else formatted


def pct(value: Any, *, signed: bool = False) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0%"
    if signed:
        prefix = "+" if d > 0 else MINUS
    else:
        prefix = MINUS if d < 0 else ""
    return f"{prefix}{r:.1f}%"


def pts(value: Any) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0 pts"
    prefix = "+" if d > 0 else MINUS
    return f"{prefix}{r:.1f} pts"


def multiple(value: Any, *, signed: bool = False) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0x"
    if signed:
        prefix = "+" if d > 0 else MINUS
    else:
        prefix = MINUS if d < 0 else ""
    return f"{prefix}{r:.1f}x"


def count(value: Any) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    return f"{int(_round_half_up(d, 0)):,}"


def days_text(value: Any) -> str:
    d = _fmt_dec(value)
    if d is None:
        return "Unavailable"
    rounded = int(_round_half_up(d, 0))
    return f"{rounded:,} {'day' if rounded == 1 else 'days'}"


def axis_money(value: Any, *, currency_code: str | None = None) -> str:
    """Clean axis tick labels ($0, $20K, $1M, $4M) using uppercase K/M/B."""
    d = _fmt_dec(value)
    if d is None:
        return ""
    sym = currency_symbol(currency_code)
    if d == 0:
        return f"{sym}0"
    sign = MINUS if d < 0 else ""
    a = abs(d)
    if a >= Decimal(1_000_000_000):
        v = float(a / Decimal(1_000_000_000))
        return f"{sign}{sym}{v:g}B"
    if a >= Decimal(1_000_000):
        v = float(a / Decimal(1_000_000))
        return f"{sign}{sym}{v:g}M"
    if a >= Decimal(1_000):
        v = float(a / Decimal(1_000))
        return f"{sign}{sym}{v:g}K"
    return f"{sign}{sym}{float(a):g}"


def deal_size_label(label: str, *, currency_code: str | None = None) -> str:
    """Normalize deal-size band labels to uppercase K (e.g. '<$10k' -> '<$10K')."""
    if not isinstance(label, str):
        return str(label)
    normalized = _BAND_K_RE.sub(r"\1K", label)
    sym = currency_symbol(currency_code)
    if sym != "$":
        normalized = normalized.replace("$", sym)
    return normalized


def short_date(iso_value: str | date | datetime | None, *, include_year: bool = True) -> str:
    if not iso_value:
        return "—"
    if isinstance(iso_value, datetime):
        d = iso_value.date()
    elif isinstance(iso_value, date):
        d = iso_value
    else:
        raw = str(iso_value).strip()
        if not raw:
            return "—"
        try:
            d = date.fromisoformat(raw[:10])
        except ValueError:
            return raw
    if include_year:
        return f"{d.strftime('%b')} {d.day}, {d.year}"
    return f"{d.strftime('%b')} {d.day}"


def short_date_range(start_iso: str, end_iso: str) -> str:
    s = date.fromisoformat(start_iso[:10])
    e = date.fromisoformat(end_iso[:10])
    if s.year == e.year:
        return f"{s.strftime('%b')} {s.day} – {e.strftime('%b')} {e.day}"
    return f"{short_date(s)} – {short_date(e)}"


def same_unit_pair(a: Any, b: Any) -> str | None:
    """Return a shared unit ('M' or 'K') when comparing two dollar amounts in one sentence."""
    da, db = _fmt_dec(a), _fmt_dec(b)
    if da is None or db is None:
        return None
    peak = max(abs(da), abs(db))
    if peak >= Decimal(1_000_000):
        return "M"
    if peak >= Decimal(10_000):
        return "K"
    return None
