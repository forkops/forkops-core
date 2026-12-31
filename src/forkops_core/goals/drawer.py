"""Server-side payload builder for the Native ForkOps Goals Drawer (`get_goals_drawer` / `save_goals_slice`).

All numbers, rollups, prior-quarter actuals, reconciliation buffers, and provenance labels are
computed server-side in pure `Decimal` using workspace canonical timezone & fiscal calendar.
Zero business logic lives in UI JS; non-owners receive a strictly redacted payload with zero
peer roster, quota, hierarchy, slice, or version leakage.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.db.sql_query import execute_query
from forkops_core.goals.service import (
    GoalValidationError,
    _compute_monthly_rollups,
    _reconstruct_version_state,
    get_metric_spec,
    list_goal_versions,
    resolve_goal_metric,
)
from forkops_core.mcp import workspace_inspect
from forkops_core.packages.engine_helpers import (
    _canonical_period_key,
    _pipeline_match_priority,
    _resolve_default_pipeline_id,
    _resolve_fy_start,
    load_effective_goals_bundle,
    load_engine_semantic_profile,
    stage_class,
    to_date,
    workspace_timezone,
)
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols.goals import (
    GOAL_METRIC_CATALOG,
    HIERARCHY_DIMENSION_KEY_PREFIX,
    GoalMetricSpec,
    hierarchy_dimension_key,
)
from forkops_core.time import (
    fiscal_month_for_date,
    fiscal_quarter_for_date,
    local_date,
    period_bounds,
    period_unit_for_label,
    quarter_for_month_period,
    quarter_months,
    resolve_zone,
    shift_period,
    use_workspace_timezone,
    utcnow,
)

rp_fmt = import_official_engine("sales_analytics", "formatters")
rp_sample_goals = import_official_engine("sales_analytics", "sample_goals")
hf_rollup = import_official_engine("sales_forecast", "rollup")

ZERO = Decimal(0)
HUNDRED = Decimal(100)

HIERARCHY_PACKAGES: frozenset[str] = frozenset({"sales_forecast"})

_PACKAGE_TITLES: dict[str, str] = {
    "sales_analytics": "Sales Analytics",
    "sales_forecast": "Sales Forecast",
}

_METRIC_PLACEHOLDERS: dict[str, str] = {
    "closed_won": "$500,000",
    "pipeline_created": "$2,000,000",
    "win_rate": "30%",
    "nrr": "110%",
    "acv": "$80,000",
    "deals_won": "55",
}

_METRIC_VERBS: dict[str, str] = {
    "closed_won": "won",
    "pipeline_created": "created",
    "win_rate": "win rate",
    "nrr": "NRR",
    "acv": "avg ACV",
    "deals_won": "won",
}

_DIMENSION_LABELS: dict[str, str] = {
    "segment": "Segment",
    "geo": "Geo",
    "industry": "Industry",
    "deal_type": "Deal type",
}

_DEFAULT_SAMPLE_SETTINGS: dict[str, Any] = {
    "growth": 0.15,
    "round_to": 5000,
}


def _dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _f(val: Decimal | None) -> float | None:
    if val is None:
        return None
    return float(val.quantize(Decimal("0.0001")).normalize()) if val != ZERO else 0.0


def _format_goal_value(
    amount: Decimal | float | int | None,
    unit: str,
    *,
    currency_code: str = "USD",
) -> str | None:
    dec = _dec(amount)
    if dec is None:
        return None
    sym = rp_fmt.currency_symbol(currency_code)
    if unit == "%":
        norm = dec.quantize(Decimal("0.01")).normalize()
        text = format(norm, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return f"{text}%"
    if unit == "#":
        return f"{int(dec.to_integral_value()):,}"
    if dec == dec.to_integral_value():
        return f"{sym}{int(dec):,}"
    text = f"{dec:,.2f}".rstrip("0").rstrip(".")
    return f"{sym}{text}"


def _package_title(package_name: str) -> str:
    slug = str(package_name or "sales_analytics").strip().lower() or "sales_analytics"
    return _PACKAGE_TITLES.get(slug) or slug.replace("_", " ").title()


def _resolve_reference_day(reader: Any, *, tz_name: str, is_demo: bool) -> date:
    """Resolve current date in workspace timezone (or latest snapshot day in Demo showcase)."""
    if is_demo:
        try:
            snaps = list(reader.rows("snapshots"))
            if snaps:
                return max(local_date(s["taken_at"], timezone_name=tz_name) for s in snaps if s.get("taken_at"))
        except Exception:
            pass
    return local_date(utcnow(), timezone_name=tz_name)


def _build_period_catalog(
    current_period: str,
    active_period: str,
    *,
    fy_start_month: int,
    period_unit: str = "quarter",
) -> list[dict[str, str]]:
    """Build rolling periods (-2..+4 around current period) plus companion month/quarter drill options."""
    base_periods = [
        shift_period(current_period, offset, fy_start_month=fy_start_month)
        for offset in range(-2, 5)
    ]
    if active_period not in base_periods:
        base_periods.append(active_period)
        base_periods.sort(key=lambda p: period_bounds(p, fy_start_month=fy_start_month)[0])

    if period_unit == "month":
        items = [
            {"period": p, "label": p, "unit": "month", "group": "Months"}
            for p in base_periods
        ]
        enclosing_q = quarter_for_month_period(active_period, fy_start_month=fy_start_month)
        if enclosing_q:
            items.append({"period": enclosing_q, "label": enclosing_q, "unit": "quarter", "group": "Quarter"})
        return items

    items = [
        {"period": p, "label": p, "unit": "quarter", "group": "Quarters"}
        for p in base_periods
    ]
    try:
        for m_lbl in quarter_months(active_period, fy_start_month=fy_start_month):
            items.append({"period": m_lbl, "label": m_lbl, "unit": "month", "group": f"{active_period} months"})
    except ValueError:
        pass
    return items


def _build_pipeline_catalog(
    reader: Any,
    *,
    default_pipeline_id: str,
    deals: Sequence[Mapping[str, Any]] = (),
    goal_pipelines: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Discover workspace pipelines with labels and default marker."""
    labels: dict[str, str] = {}
    order: list[str] = []

    def _register(pid: str | None, label: str | None = None) -> None:
        clean = str(pid or "").strip()
        if not clean:
            return
        if clean not in labels:
            order.append(clean)
            labels[clean] = (str(label or "").strip() or ("Sales Pipeline" if clean == "default" else clean))
        elif label and str(label).strip() and labels[clean] in {clean, "Sales Pipeline"}:
            labels[clean] = str(label).strip()

    try:
        state = reader.sync_state_map() if hasattr(reader, "sync_state_map") else {
            str(r["key"]): str(r["value"]) for r in reader.rows("sync_state") if r.get("value") is not None
        }
    except Exception:
        state = {}

    state_pid = str(state.get("hubspot.pipeline_id") or "").strip()
    state_lbl = str(state.get("hubspot.pipeline_label") or "").strip()
    if default_pipeline_id:
        _register(default_pipeline_id, state_lbl if state_pid == default_pipeline_id else None)
    if state_pid:
        _register(state_pid, state_lbl or None)

    try:
        for st in reader.rows("pipeline_stages"):
            _register(st.get("pipeline_id"), st.get("pipeline_label"))
    except Exception:
        pass

    for d in deals:
        _register(d.get("pipeline_id"))
    for gp in goal_pipelines:
        _register(gp)

    if not order:
        _register("default", "Sales Pipeline")

    # Sort with default pipeline first, then label alphabetically
    order.sort(key=lambda pid: (pid != default_pipeline_id, labels[pid].lower(), pid))
    return [
        {
            "pipeline_id": pid,
            "id": pid,
            "label": labels[pid],
            "is_default": pid == default_pipeline_id,
        }
        for pid in order
    ]


def _build_metric_catalog(currency_code: str, extra_metrics: Sequence[str] = ()) -> list[dict[str, Any]]:
    sym = rp_fmt.currency_symbol(currency_code)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key, spec in GOAL_METRIC_CATALOG.items():
        seen.add(key)
        ph = _METRIC_PLACEHOLDERS.get(key, "")
        if ph.startswith("$") and sym != "$":
            ph = sym + ph[1:]
        items.append(
            {
                "metric": spec.key,
                "label": spec.label,
                "unit": spec.unit,
                "is_additive": spec.additive,
                "max_value": _f(spec.max_value),
                "max_decimals": spec.max_decimals,
                "whole_only": spec.whole_only,
                "placeholder": ph,
            }
        )
    for raw_m in sorted(set(extra_metrics)):
        if raw_m in seen:
            continue
        spec = get_metric_spec(raw_m)
        items.append(
            {
                "metric": spec.key,
                "label": spec.label,
                "unit": spec.unit,
                "is_additive": spec.additive,
                "max_value": _f(spec.max_value),
                "max_decimals": spec.max_decimals,
                "whole_only": spec.whole_only,
                "placeholder": "",
            }
        )
    return items


def _filter_deals_for_pipeline(
    deals: Sequence[Mapping[str, Any]],
    *,
    selected_pipeline: str,
    default_pipeline: str,
) -> list[Mapping[str, Any]]:
    is_default = selected_pipeline == default_pipeline
    out: list[Mapping[str, Any]] = []
    for d in deals:
        dp = str(d.get("pipeline_id") or "").strip()
        if dp:
            if dp == selected_pipeline:
                out.append(d)
        elif is_default:
            out.append(d)
    return out


def _compute_slice_actual(
    deals: Sequence[Mapping[str, Any]],
    *,
    period: str,
    metric: str,
    fy_start_month: int,
    tz_name: str,
) -> tuple[Decimal | None, str]:
    start, end = period_bounds(period, fy_start_month=fy_start_month)
    verb = _METRIC_VERBS.get(metric, "actual")

    if metric == "closed_won":
        total = ZERO
        for d in deals:
            if stage_class(d.get("dealstage")) != "closed_won":
                continue
            cd = to_date(d.get("closedate"), tz_name=tz_name)
            if cd is not None and start <= cd <= end:
                amt = _dec(d.get("amount"))
                if amt is not None:
                    total += amt
        return total, verb

    if metric == "pipeline_created":
        total = ZERO
        for d in deals:
            cr = to_date(d.get("createdate"), tz_name=tz_name)
            if cr is not None and start <= cr <= end:
                amt = _dec(d.get("amount"))
                if amt is not None:
                    total += amt
        return total, verb

    if metric == "deals_won":
        count = 0
        for d in deals:
            if stage_class(d.get("dealstage")) != "closed_won":
                continue
            cd = to_date(d.get("closedate"), tz_name=tz_name)
            if cd is not None and start <= cd <= end:
                count += 1
        return Decimal(count), verb

    if metric == "acv":
        total = ZERO
        count = 0
        for d in deals:
            if stage_class(d.get("dealstage")) != "closed_won":
                continue
            cd = to_date(d.get("closedate"), tz_name=tz_name)
            if cd is not None and start <= cd <= end:
                amt = _dec(d.get("amount"))
                if amt is not None:
                    total += amt
                    count += 1
        return (total / Decimal(count) if count > 0 else None), verb

    if metric == "win_rate":
        won = 0
        lost = 0
        for d in deals:
            sc = stage_class(d.get("dealstage"))
            if sc not in {"closed_won", "closed_lost"}:
                continue
            cd = to_date(d.get("closedate"), tz_name=tz_name)
            if cd is not None and start <= cd <= end:
                if sc == "closed_won":
                    won += 1
                else:
                    lost += 1
        total_closed = won + lost
        if total_closed <= 0:
            return None, verb
        return (Decimal(won) / Decimal(total_closed)) * HUNDRED, verb

    return None, verb


def _compute_owner_actuals(
    deals: Sequence[Mapping[str, Any]],
    *,
    period: str,
    metric: str,
    fy_start_month: int,
    tz_name: str,
) -> dict[str, Decimal | None]:
    by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for d in deals:
        em = str(d.get("owner_email") or "").strip().lower()
        if em:
            by_owner[em].append(d)
    out: dict[str, Decimal | None] = {}
    for em, owner_deals in by_owner.items():
        val, _ = _compute_slice_actual(
            owner_deals,
            period=period,
            metric=metric,
            fy_start_month=fy_start_month,
            tz_name=tz_name,
        )
        out[em] = val
    return out


def _load_full_goal_layers(
    reader: Any,
    *,
    fy_start_month: int,
) -> dict[str, Any]:
    """Load Tier-1 active/tombstone, Tier-2 HubSpot SUM, and 3-month rollup maps for Owner/Demo."""
    tier1_all: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    version_nums: dict[str, int] = {}
    current_version: int | None = None

    try:
        all_version_rows = list(reader.rows("goal_version_rows"))
    except Exception:
        all_version_rows = []
    applied_version_ids = {
        str(r.get("version_id") or "")
        for r in all_version_rows
        if bool(r.get("applied", True)) and r.get("version_id")
    }

    try:
        for gv in reader.rows("goal_versions"):
            vid = str(gv.get("version_id") or "")
            ver = int(gv.get("version") or 0)
            if vid:
                version_nums[vid] = ver
            is_applied_ver = (gv.get("plan_snapshot") is not None) or (vid in applied_version_ids)
            if is_applied_ver and ver > (current_version or 0):
                current_version = ver
    except Exception:
        pass

    try:
        active_ptrs = list(reader.rows("goal_active"))
        ptr_map: dict[tuple[str, str], tuple[bool, int | None]] = {
            (str(p["version_id"]), str(p["row_id"])): (
                bool(p.get("is_deleted", False)),
                version_nums.get(str(p["version_id"])),
            )
            for p in active_ptrs
        }
        if ptr_map:
            for row in all_version_rows:
                vr_key = (str(row.get("version_id")), str(row.get("row_id")))
                if vr_key not in ptr_map:
                    continue
                ptr_del, row_ver = ptr_map[vr_key]
                is_del = bool(ptr_del or row.get("is_deleted", False) or row.get("amount") is None)
                row_period = str(row.get("period") or "").strip()
                if not row_period:
                    continue
                raw_m = str(row.get("metric") or "closed_won").strip().lower()
                try:
                    row_metric, _ = resolve_goal_metric(raw_m)
                except Exception:
                    row_metric = raw_m
                dim_type = str(row.get("dimension_type") or "").strip().lower()
                dim_key = str(row.get("dimension_key") or "").strip()
                dim_val = str(row.get("dimension_value") or "").strip()
                dim_val_norm = dim_val.lower()
                pipe_clean = str(row.get("pipeline_id") or "").strip() or None
                pipe_norm = pipe_clean or ""
                amt = None if is_del else _dec(row.get("amount"))
                if not is_del and (amt is None or amt <= ZERO):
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
                    "version": row_ver,
                    "is_monthly_rollup": False,
                }
    except Exception:
        tier1_all = {}

    hs_agg: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    try:
        hs_rows = list(reader.rows("hubspot_goal_targets"))
    except Exception:
        hs_rows = []
    for ht in hs_rows:
        raw_period = str(ht.get("period") or "").strip()
        amt = _dec(ht.get("target_amount"))
        if not raw_period or amt is None or amt <= ZERO:
            continue
        owner_em = str(ht.get("owner_email") or "").strip().lower()
        dim_type = "rep" if owner_em else "team"
        dim_val = owner_em if owner_em else "team"
        raw_m = str(ht.get("metric") or "closed_won").strip().lower()
        try:
            ht_metric, _ = resolve_goal_metric(raw_m)
        except Exception:
            ht_metric = raw_m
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
                "version": None,
                "is_monthly_rollup": False,
            }

    # Combine direct effective rows (Tier-1 active + Tier-2 HubSpot not covered by Tier-1 active/tombstone)
    tier1_canonical: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    direct_rows: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for gkey, item in tier1_all.items():
        ckey = (_canonical_period_key(gkey[0], fy_start_month=fy_start_month), *gkey[1:])
        tier1_canonical[ckey] = item
        if not item["is_deleted"] and item["amount"] is not None:
            direct_rows[gkey] = item

    hs_canonical: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for gkey, item in hs_agg.items():
        ckey = (_canonical_period_key(gkey[0], fy_start_month=fy_start_month), *gkey[1:])
        hs_canonical[ckey] = item
        if ckey in tier1_canonical:
            continue
        direct_rows[gkey] = item

    rollups = _compute_monthly_rollups(direct_rows, fy_start_month=fy_start_month)
    effective_rows: list[dict[str, Any]] = list(direct_rows.values())
    for qkey, rollup in rollups.items():
        ckey = (_canonical_period_key(qkey[0], fy_start_month=fy_start_month), *qkey[1:])
        if ckey in tier1_canonical or ckey in hs_canonical:
            continue
        effective_rows.append(
            {
                **rollup,
                "dimension_value_norm": str(rollup.get("dimension_value") or "").strip().lower(),
                "version": current_version,
                "is_monthly_rollup": True,
            }
        )

    all_pipelines = {
        str(r.get("pipeline_id") or "").strip()
        for r in [*tier1_all.values(), *hs_agg.values()]
        if str(r.get("pipeline_id") or "").strip()
    }

    return {
        "tier1_all": tier1_all,
        "tier1_canonical": tier1_canonical,
        "hs_agg": hs_agg,
        "hs_canonical": hs_canonical,
        "effective_rows": effective_rows,
        "current_version": current_version,
        "all_pipelines": sorted(all_pipelines),
    }


def _select_slice_rows(
    layers: Mapping[str, Any],
    *,
    period: str,
    pipeline_id: str,
    default_pipeline_id: str,
    metric: str,
    fy_start_month: int,
    program_slug: str | None = None,
) -> dict[str, Any]:
    """Resolve active rows, HubSpot baselines, tombstones, dimensions, and other metrics for one slice."""
    is_default_selected = pipeline_id == default_pipeline_id
    target_pk = _canonical_period_key(period, fy_start_month=fy_start_month)
    hier_key = hierarchy_dimension_key(program_slug) if program_slug else None

    team_best: tuple[int, dict[str, Any]] | None = None
    rep_best: dict[str, tuple[int, dict[str, Any]]] = {}
    hier_best: dict[str, tuple[int, dict[str, Any]]] = {}
    dim_best: dict[tuple[str, str, str], tuple[int, dict[str, Any]]] = {}
    other_metric_best: dict[str, tuple[int, dict[str, Any]]] = {}

    for row in layers["effective_rows"]:
        if _canonical_period_key(row["period"], fy_start_month=fy_start_month) != target_pk:
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=pipeline_id,
            is_default_selected=is_default_selected,
        )
        if prio == 0:
            continue
        amt = row.get("amount")
        if amt is None or amt <= ZERO:
            continue
        rm = row["metric"]
        dt = row["dimension_type"]
        dk = row["dimension_key"]
        dv_norm = row["dimension_value_norm"]

        if rm != metric:
            if dt == "team":
                prev_m = other_metric_best.get(rm)
                if prev_m is None or prio > prev_m[0]:
                    other_metric_best[rm] = (prio, row)
            continue

        if dt == "team":
            if team_best is None or prio > team_best[0]:
                team_best = (prio, row)
        elif dt == "rep" and dv_norm:
            prev_r = rep_best.get(dv_norm)
            if prev_r is None or prio > prev_r[0]:
                rep_best[dv_norm] = (prio, row)
        elif dt == "custom" and dk.lower().startswith(HIERARCHY_DIMENSION_KEY_PREFIX):
            if hier_key is not None and dk.lower() == hier_key and dv_norm:
                prev_h = hier_best.get(dv_norm)
                if prev_h is None or prio > prev_h[0]:
                    hier_best[dv_norm] = (prio, row)
        elif dt in {"segment", "geo", "industry", "deal_type", "custom"} and dv_norm:
            dkey = (dt, dk, dv_norm)
            prev_d = dim_best.get(dkey)
            if prev_d is None or prio > prev_d[0]:
                dim_best[dkey] = (prio, row)

    # HubSpot baseline + tombstone maps for this (period, pipeline, metric)
    hs_rep_best: dict[str, tuple[int, Decimal]] = {}
    hs_team_best: tuple[int, Decimal] | None = None
    for row in layers["hs_agg"].values():
        if (
            _canonical_period_key(row["period"], fy_start_month=fy_start_month) != target_pk
            or row["metric"] != metric
        ):
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=pipeline_id,
            is_default_selected=is_default_selected,
        )
        if prio == 0:
            continue
        if row["dimension_type"] == "team":
            if hs_team_best is None or prio > hs_team_best[0]:
                hs_team_best = (prio, row["amount"])
        elif row["dimension_type"] == "rep" and row["dimension_value_norm"]:
            em = row["dimension_value_norm"]
            prev_hr = hs_rep_best.get(em)
            if prev_hr is None or prio > prev_hr[0]:
                hs_rep_best[em] = (prio, row["amount"])

    tombstoned_reps: set[str] = set()
    team_tombstoned = False
    for row in layers["tier1_all"].values():
        if not row.get("is_deleted"):
            continue
        if (
            _canonical_period_key(row["period"], fy_start_month=fy_start_month) != target_pk
            or row["metric"] != metric
        ):
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=pipeline_id,
            is_default_selected=is_default_selected,
        )
        if prio == 0:
            continue
        if row["dimension_type"] == "team":
            team_tombstoned = True
        elif row["dimension_type"] == "rep" and row["dimension_value_norm"]:
            tombstoned_reps.add(row["dimension_value_norm"])

    return {
        "team_row": team_best[1] if team_best is not None else None,
        "rep_rows": {em: pair[1] for em, pair in rep_best.items()},
        "hier_rows": {nk: pair[1] for nk, pair in hier_best.items()},
        "dim_rows": [pair[1] for pair in dim_best.values()],
        "other_metric_rows": {m: pair[1] for m, pair in other_metric_best.items()},
        "hs_team_amount": hs_team_best[1] if hs_team_best is not None else None,
        "hs_rep_amounts": {em: pair[1] for em, pair in hs_rep_best.items()},
        "tombstoned_reps": tombstoned_reps,
        "team_tombstoned": team_tombstoned,
    }


def _provenance_for_row(
    row: Mapping[str, Any] | None,
    *,
    current_version: int | None,
    derived: bool = False,
    is_sample: bool = False,
) -> dict[str, Any]:
    if row is not None:
        if row.get("is_monthly_rollup"):
            ver = row.get("version") or current_version
            return {
                "kind": "monthly_rollup",
                "label": "Rolled up from 3 months",
                "version": ver,
                "is_confirmed": True,
            }
        src = str(row.get("source") or "runtime").strip().lower()
        if src == "hubspot":
            return {
                "kind": "hubspot",
                "label": "From HubSpot",
                "version": None,
                "is_confirmed": False,
            }
        ver = row.get("version") or current_version
        lbl = f"Confirmed · v{ver}" if ver else "Confirmed"
        return {
            "kind": "confirmed",
            "label": lbl,
            "version": ver,
            "is_confirmed": True,
        }
    if derived:
        return {
            "kind": "derived",
            "label": "Sum of quotas",
            "version": current_version,
            "is_confirmed": bool(current_version),
        }
    if is_sample:
        return {
            "kind": "sample",
            "label": "Sample — not saved",
            "version": None,
            "is_confirmed": False,
        }
    return {
        "kind": "none",
        "label": "No target",
        "version": None,
        "is_confirmed": False,
    }


def _build_dimension_catalog(
    deals: Sequence[Mapping[str, Any]],
    companies: Sequence[Mapping[str, Any]],
    profile: Mapping[str, Any],
    populated_dim_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    companies_by_id = {
        str(c.get("hubspot_id") or ""): c for c in companies if c.get("hubspot_id")
    }
    observed: dict[tuple[str, str], set[str]] = {
        ("segment", ""): set(),
        ("geo", ""): set(),
        ("industry", ""): set(),
        ("deal_type", ""): set(),
    }
    labels: dict[tuple[str, str], str] = {
        ("segment", ""): "Segment",
        ("geo", ""): "Geo",
        ("industry", ""): "Industry",
        ("deal_type", ""): "Deal type",
    }

    for d in deals:
        seg = str(d.get("segment") or "").strip()
        if seg:
            observed[("segment", "")].add(seg)
        dtype = str(d.get("dealtype") or "").strip()
        if dtype:
            observed[("deal_type", "")].add(dtype)
        rf = d.get("revenue_fields") if isinstance(d.get("revenue_fields"), Mapping) else {}
        cid = str(d.get("primary_company_id") or rf.get("primary_company_id") or "").strip()
        comp = companies_by_id.get(cid) or {}
        ind = str(comp.get("industry") or rf.get("company_industry") or "").strip()
        if ind:
            observed[("industry", "")].add(ind)
        geo = str(comp.get("country") or comp.get("state") or rf.get("geo") or "").strip()
        if geo:
            observed[("geo", "")].add(geo)

    # Profile custom dimension_mappings
    dim_maps = profile.get("dimension_mappings")
    if isinstance(dim_maps, Mapping):
        for raw_key, mapping_cfg in dim_maps.items():
            dk = str(raw_key or "").strip().lower()
            if not dk or dk in {"segment", "geo", "industry", "deal_type"}:
                continue
            prop = str(mapping_cfg.get("property") or dk) if isinstance(mapping_cfg, Mapping) else dk
            key_pair = ("custom", dk)
            observed.setdefault(key_pair, set())
            labels[key_pair] = dk.replace("_", " ").title()
            for d in deals:
                cf = d.get("custom_fields") if isinstance(d.get("custom_fields"), Mapping) else {}
                rf = d.get("revenue_fields") if isinstance(d.get("revenue_fields"), Mapping) else {}
                val = str(cf.get(prop) or rf.get(prop) or "").strip()
                if val:
                    observed[key_pair].add(val)

    # Ensure any already-populated goal slice dimension/value is always present in catalog
    for r in populated_dim_rows:
        dt = str(r.get("dimension_type") or "").strip().lower()
        dk = str(r.get("dimension_key") or "").strip()
        dv = str(r.get("dimension_value") or "").strip()
        if dt in {"segment", "geo", "industry", "deal_type", "custom"} and dv:
            kp = (dt, dk)
            observed.setdefault(kp, set()).add(dv)
            labels.setdefault(kp, _DIMENSION_LABELS.get(dt) or (dk.replace("_", " ").title() if dk else dt.title()))

    ordered_keys = [
        ("segment", ""),
        ("geo", ""),
        ("industry", ""),
        ("deal_type", ""),
        *sorted(k for k in observed if k not in {("segment", ""), ("geo", ""), ("industry", ""), ("deal_type", "")}),
    ]
    return [
        {
            "dimension_type": dt,
            "dimension_key": dk,
            "label": labels[(dt, dk)],
            "values": sorted(observed[(dt, dk)], key=str.lower)[:50],
        }
        for dt, dk in ordered_keys
    ]


def _select_forecast_program(
    programs: Sequence[Mapping[str, Any]],
    *,
    selected_pipeline: str,
    default_pipeline: str,
) -> Mapping[str, Any] | None:
    """Prefer a forecast_programs row bound to `selected_pipeline`, then default slug / first."""
    if not programs:
        return None
    for p in programs:
        if str(p.get("pipeline_id") or "").strip() == selected_pipeline:
            return p
    if selected_pipeline == default_pipeline:
        for p in programs:
            if not str(p.get("pipeline_id") or "").strip():
                return p
    return next(
        (p for p in programs if str(p.get("slug") or "").strip().lower() == "default"),
        programs[0],
    )


def _build_hierarchy_section(
    reader: Any,
    *,
    deals: Sequence[Mapping[str, Any]],
    period: str,
    fy_start_month: int,
    rep_quotas: Mapping[str, Decimal],
    hier_rows: Mapping[str, Mapping[str, Any]],
    selected_pipeline: str,
    default_pipeline: str,
) -> tuple[dict[str, Any] | None, Decimal | None, Decimal]:
    """Build nested hierarchy tree and non-double-counting manager_rollup_total + raw_rep_total."""
    try:
        programs = list(reader.rows("forecast_programs"))
        all_nodes = list(reader.rows("forecast_hierarchy_nodes"))
    except Exception:
        return None, None, ZERO

    if not all_nodes:
        return None, None, ZERO

    prog = _select_forecast_program(
        programs,
        selected_pipeline=selected_pipeline,
        default_pipeline=default_pipeline,
    )
    prog_id = str(prog.get("program_id") or "") if prog else ""
    prog_slug = str(prog.get("slug") or "default").strip().lower() if prog else "default"

    active_nodes = [
        dict(n)
        for n in all_nodes
        if bool(n.get("is_active", True))
        and (not prog_id or str(n.get("program_id") or "") == prog_id)
    ]
    if not active_nodes:
        return None, None, ZERO

    id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in active_nodes if n.get("node_id")}
    prepared = [
        {
            **n,
            "parent_key": n.get("parent_key")
            or (id_to_key.get(str(n["parent_node_id"])) if n.get("parent_node_id") else None),
        }
        for n in active_nodes
    ]
    node_by_key = {str(n["node_key"]): n for n in prepared}
    children_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in prepared:
        pk = n.get("parent_key")
        if pk and pk in node_by_key:
            children_map[str(pk)].append(n)
    for ch_list in children_map.values():
        ch_list.sort(key=lambda x: (int(x.get("layer_depth") or 0), str(x.get("display_name") or "").lower(), str(x["node_key"])))

    roots = [n for n in prepared if n.get("parent_key") not in node_by_key]
    roots.sort(key=lambda x: (int(x.get("layer_depth") or 0), str(x.get("display_name") or "").lower(), str(x["node_key"])))

    hierarchy_goals = {nk: r["amount"] for nk, r in hier_rows.items() if r.get("amount") is not None}
    bottom_up = hf_rollup.compute_node_bottom_up_totals(
        deals=deals,
        quotas_by_email=dict(rep_quotas),
        nodes=prepared,
        fiscal_period=period,
        fy_start_month=fy_start_month,
        hubspot_category_map={},
        hierarchy_goals=hierarchy_goals,
    )

    def _split_person_label(raw_name: str, raw_role: str) -> tuple[str, str]:
        name = raw_name.strip()
        role = raw_role.strip()
        parts = re.split(r"\s*[·•—–|]\s*", name, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
        return name, role

    def _to_tree_node(node: Mapping[str, Any], *, is_single_synthetic_org_root: bool = False) -> dict[str, Any]:
        nk = str(node["node_key"])
        bu = bottom_up[nk]
        is_rep = str(node.get("node_type") or "") == "rep"
        kids = [_to_tree_node(ch) for ch in children_map.get(nk, ())]
        if is_rep:
            explicit_t: Decimal | None = bu["quota"] if bu["quota"] > ZERO else None
            auto_s: Decimal | None = None
            eff_t: Decimal | None = explicit_t
            buf_d: Decimal | None = None
            ntype = "rep"
        else:
            explicit_t = bu.get("explicit_node_quota")
            auto_s_raw = bu.get("children_quota_sum")
            auto_s = auto_s_raw if (auto_s_raw is not None and auto_s_raw > ZERO) else None
            eff_t = bu["quota"] if bu["quota"] > ZERO else None
            buf_d = bu.get("quota_buffer")
            ntype = "org" if (is_single_synthetic_org_root and explicit_t is None and kids) else "manager"
        disp_name, role_lbl = _split_person_label(
            str(node.get("display_name") or nk),
            str(node.get("layer_label") or ("AE" if is_rep else "Manager")),
        )
        return {
            "node_id": str(node.get("node_id") or nk),
            "node_key": nk,
            "parent_node_key": node.get("parent_key"),
            "display_name": disp_name,
            "role_label": role_lbl,
            "node_type": ntype,
            "owner_email": (str(node.get("owner_email") or "").strip().lower() or None),
            "explicit_target": _f(explicit_t),
            "auto_sum": _f(auto_s),
            "effective_target": _f(eff_t),
            "buffer_delta": _f(buf_d),
            "children": kids,
        }

    is_single_root = len(roots) == 1
    tree_nodes = [
        _to_tree_node(rt, is_single_synthetic_org_root=(is_single_root and str(rt.get("node_type") or "") != "rep"))
        for rt in roots
    ]

    if is_single_root:
        rt_bu = bottom_up[str(roots[0]["node_key"])]
        mgr_total = (
            rt_bu["children_quota_sum"]
            if rt_bu.get("children_quota_sum") is not None
            else rt_bu["quota"]
        )
    else:
        mgr_total = sum((bottom_up[str(rt["node_key"])]["quota"] for rt in roots), ZERO)

    raw_rep_total = sum(
        (bottom_up[str(rt["node_key"])].get("raw_rep_quota", bottom_up[str(rt["node_key"])]["quota"]) for rt in roots),
        ZERO,
    )
    return (
        {"program_slug": prog_slug, "nodes": tree_nodes, "_prepared_nodes": prepared},
        (mgr_total if mgr_total > ZERO else None),
        raw_rep_total,
    )


def _format_version_channel(source: str | None, note: str | None) -> str:
    src = str(source or "runtime").strip().lower()
    note_l = str(note or "").strip().lower()
    if src == "hubspot":
        return "hubspot"
    if src == "file":
        return "file"
    if src == "document":
        return "document"
    if src == "demo":
        return "demo"
    if "drawer" in note_l or "restored" in note_l:
        return "drawer"
    if "claude" in note_l or "chat" in note_l or "set_goals" in note_l:
        return "claude"
    return "drawer"


def _format_actor_name(confirmed_by: str | None, source: str | None, owner_names: Mapping[str, str]) -> str:
    em = str(confirmed_by or "").strip().lower()
    if em:
        if em in owner_names:
            return owner_names[em]
        local_part = em.split("@", 1)[0]
        return local_part.replace(".", " ").replace("_", " ").title()
    if str(source or "").strip().lower() == "hubspot":
        return "HubSpot"
    return "Workspace owner"


def _compute_snapshot_slice_target(
    state_map: Mapping[Any, Mapping[str, Any]],
    *,
    period: str,
    pipeline_id: str,
    default_pipeline_id: str,
    metric: str,
    fy_start_month: int,
    hs_agg: Mapping[Any, Mapping[str, Any]],
    is_additive: bool,
    hierarchy_nodes: Sequence[Mapping[str, Any]] | None = None,
    program_slug: str | None = None,
) -> Decimal | None:
    """Evaluate active slice headline target from a historical version's reconstructed state."""
    is_default = pipeline_id == default_pipeline_id
    target_pk = _canonical_period_key(period, fy_start_month=fy_start_month)
    hier_key = hierarchy_dimension_key(program_slug) if program_slug else None

    tier1_ckeys: set[tuple[str, str, str, str, str, str]] = set()
    direct: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for gkey, item in state_map.items():
        ckey = (_canonical_period_key(gkey[0], fy_start_month=fy_start_month), *gkey[1:])
        tier1_ckeys.add(ckey)
        if not item.get("is_deleted") and item.get("amount") is not None:
            direct[gkey] = dict(item)
    hs_ckeys: set[tuple[str, str, str, str, str, str]] = set()
    for gkey, item in hs_agg.items():
        ckey = (_canonical_period_key(gkey[0], fy_start_month=fy_start_month), *gkey[1:])
        hs_ckeys.add(ckey)
        if ckey not in tier1_ckeys:
            direct[gkey] = dict(item)

    rollups = _compute_monthly_rollups(direct, fy_start_month=fy_start_month)
    all_rows = list(direct.values())
    for qkey, rollup in rollups.items():
        ckey = (_canonical_period_key(qkey[0], fy_start_month=fy_start_month), *qkey[1:])
        if ckey not in tier1_ckeys and ckey not in hs_ckeys:
            all_rows.append(rollup)

    team_best: tuple[int, Decimal] | None = None
    rep_best: dict[str, tuple[int, Decimal]] = {}
    hier_best: dict[str, tuple[int, Decimal]] = {}
    for row in all_rows:
        if (
            _canonical_period_key(row["period"], fy_start_month=fy_start_month) != target_pk
            or row["metric"] != metric
        ):
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=pipeline_id,
            is_default_selected=is_default,
        )
        if prio == 0:
            continue
        amt = _dec(row.get("amount"))
        if amt is None or amt <= ZERO:
            continue
        dt = row["dimension_type"]
        if dt == "team":
            if team_best is None or prio > team_best[0]:
                team_best = (prio, amt)
        elif dt == "rep":
            em = str(row.get("dimension_value") or "").strip().lower()
            if em and (em not in rep_best or prio > rep_best[em][0]):
                rep_best[em] = (prio, amt)
        elif (
            dt == "custom"
            and hier_key is not None
            and str(row.get("dimension_key") or "").strip().lower() == hier_key
        ):
            nk = str(row.get("dimension_value") or "").strip().lower()
            if nk and (nk not in hier_best or prio > hier_best[nk][0]):
                hier_best[nk] = (prio, amt)

    if team_best is not None:
        return team_best[1]
    if is_additive and hierarchy_nodes:
        bu = hf_rollup.compute_node_bottom_up_totals(
            deals=(),
            quotas_by_email={em: p[1] for em, p in rep_best.items()},
            nodes=hierarchy_nodes,
            fiscal_period=period,
            fy_start_month=fy_start_month,
            hubspot_category_map={},
            hierarchy_goals={nk: p[1] for nk, p in hier_best.items()},
        )
        node_keys = {str(n["node_key"]) for n in hierarchy_nodes}
        roots = [n for n in hierarchy_nodes if n.get("parent_key") not in node_keys]
        if len(roots) == 1:
            rt_bu = bu[str(roots[0]["node_key"])]
            tot = rt_bu["children_quota_sum"] if rt_bu.get("children_quota_sum") is not None else rt_bu["quota"]
        else:
            tot = sum((bu[str(rt["node_key"])]["quota"] for rt in roots), ZERO)
        if tot > ZERO:
            return tot
    if is_additive and rep_best:
        return sum((pair[1] for pair in rep_best.values()), ZERO)
    return None


def _build_versions_history(
    reader: Any,
    *,
    period: str,
    pipeline_id: str,
    default_pipeline_id: str,
    metric: str,
    fy_start_month: int,
    tz_name: str,
    owner_names: Mapping[str, str],
    hs_agg: Mapping[Any, Mapping[str, Any]],
    is_additive: bool,
    current_effective_target: Decimal | None,
    hierarchy_nodes: Sequence[Mapping[str, Any]] | None = None,
    program_slug: str | None = None,
) -> list[dict[str, Any]]:
    tz = resolve_zone(tz_name)
    conn = getattr(reader, "conn", None)
    out: list[dict[str, Any]] = []

    if conn is not None:
        raw_versions = list_goal_versions(conn, reader.team_id, limit=5)
        snap_rows = conn.execute(
            """
            SELECT version_id, plan_snapshot
            FROM public.goal_versions
            WHERE team_id = %s
              AND version_id = ANY(%s::uuid[])
            """,
            (reader.team_id, [v["version_id"] for v in raw_versions]),
        ).fetchall() if raw_versions else []
        snaps_by_id = {str(r["version_id"]): r.get("plan_snapshot") for r in snap_rows}

        for idx, ver_info in enumerate(raw_versions):
            dt_raw = ver_info.get("confirmed_at")
            if isinstance(dt_raw, datetime):
                local_dt = dt_raw.astimezone(tz)
                date_label = f"{local_dt.strftime('%b')} {local_dt.day}"
                confirmed_iso = dt_raw.isoformat()
            else:
                date_label = ""
                confirmed_iso = str(dt_raw) if dt_raw else None
            if idx == 0:
                slice_target = current_effective_target
            else:
                state_map = _reconstruct_version_state(
                    conn,
                    reader.team_id,
                    int(ver_info["version"]),
                    snaps_by_id.get(ver_info["version_id"]),
                )
                slice_target = _compute_snapshot_slice_target(
                    state_map,
                    period=period,
                    pipeline_id=pipeline_id,
                    default_pipeline_id=default_pipeline_id,
                    metric=metric,
                    fy_start_month=fy_start_month,
                    hs_agg=hs_agg,
                    is_additive=is_additive,
                    hierarchy_nodes=hierarchy_nodes,
                    program_slug=program_slug,
                )
            out.append(
                {
                    "version": int(ver_info["version"]),
                    "version_id": str(ver_info["version_id"]),
                    "date_label": date_label,
                    "confirmed_at": confirmed_iso,
                    "actor_name": _format_actor_name(ver_info.get("confirmed_by"), ver_info.get("source"), owner_names),
                    "via_channel": _format_version_channel(ver_info.get("source"), ver_info.get("note")),
                    "active_slice_target": _f(slice_target),
                    "is_current": idx == 0,
                }
            )
        return out

    # In-memory Demo showcase mode
    try:
        mem_versions = sorted(
            list(reader.rows("goal_versions")),
            key=lambda v: int(v.get("version") or 0),
            reverse=True,
        )[:5]
    except Exception:
        mem_versions = []

    for idx, gv in enumerate(mem_versions):
        dt_raw = gv.get("confirmed_at")
        if isinstance(dt_raw, datetime):
            local_dt = dt_raw.astimezone(tz)
            date_label = f"{local_dt.strftime('%b')} {local_dt.day}"
            confirmed_iso = dt_raw.isoformat()
        elif isinstance(dt_raw, str) and dt_raw:
            try:
                parsed = datetime.fromisoformat(dt_raw.replace("Z", "+00:00")).astimezone(tz)
                date_label = f"{parsed.strftime('%b')} {parsed.day}"
            except ValueError:
                date_label = ""
            confirmed_iso = dt_raw
        else:
            date_label = ""
            confirmed_iso = None
        out.append(
            {
                "version": int(gv.get("version") or (len(mem_versions) - idx)),
                "version_id": str(gv.get("version_id") or f"v{idx + 1}"),
                "date_label": date_label,
                "confirmed_at": confirmed_iso,
                "actor_name": _format_actor_name(gv.get("confirmed_by"), gv.get("source"), owner_names),
                "via_channel": _format_version_channel(gv.get("source"), gv.get("note")),
                "active_slice_target": _f(current_effective_target) if idx == 0 else None,
                "is_current": idx == 0,
            }
        )
    return out


def _build_redacted_viewer_payload(
    reader: Any,
    *,
    active_period: str,
    selected_pid: str,
    default_pid: str,
    pipeline_label: str,
    canonical_metric: str,
    metric_spec: GoalMetricSpec,
    package_name: str,
    currency_code: str,
    fy_start_month: int,
    effective_scope: Mapping[str, str],
) -> dict[str, Any]:
    """Strictly redacted payload for authenticated non-owners (ZERO peer data ever queried/returned)."""
    scope_owner = str(effective_scope.get("owner_email") or "").strip().lower()
    actor_email = str(getattr(reader, "actor_email", "") or "").strip().lower()
    viewer_email = scope_owner or actor_email
    is_default_selected = selected_pid == default_pid
    conn = getattr(reader, "conn", None)

    team_best: tuple[int, dict[str, Any]] | None = None
    rep_best: tuple[int, dict[str, Any]] | None = None
    matched_owner_name: str | None = None
    latest_version: int | None = None

    if conn is not None:
        # Query strictly through forkops_query.v_goals so Postgres enforces Member Quota Visibility + row_scope!
        q_res = execute_query(
            reader,
            (
                "SELECT dimension_type, dimension_key, dimension_value, period, metric, "
                "pipeline_id, amount, source, owner_name "
                "FROM v_goals "
                "WHERE metric = %(metric)s"
            ),
            params={"metric": canonical_metric},
            row_scope=dict(effective_scope),
        )
        target_pk = _canonical_period_key(active_period, fy_start_month=fy_start_month)
        for row in q_res.rows:
            if _canonical_period_key(str(row.get("period") or ""), fy_start_month=fy_start_month) != target_pk:
                continue
            prio = _pipeline_match_priority(
                row.get("pipeline_id"),
                target_pid=selected_pid,
                is_default_selected=is_default_selected,
            )
            if prio == 0:
                continue
            amt = _dec(row.get("amount"))
            if amt is None or amt <= ZERO:
                continue
            dt = str(row.get("dimension_type") or "").strip().lower()
            dv = str(row.get("dimension_value") or "").strip().lower()
            if dt == "team" and not scope_owner:
                if team_best is None or prio > team_best[0]:
                    team_best = (prio, {**row, "amount": amt})
            elif dt == "rep" and viewer_email and dv == viewer_email:
                if rep_best is None or prio > rep_best[0]:
                    rep_best = (prio, {**row, "amount": amt})
                    if row.get("owner_name"):
                        matched_owner_name = str(row["owner_name"])

        if team_best is not None and str(team_best[1].get("source") or "").lower() != "hubspot":
            applied_ver_sql = """
                SELECT MAX(v.version) AS max_ver
                FROM public.goal_versions v
                WHERE v.team_id = %s
                  AND (
                    v.plan_snapshot IS NOT NULL
                    OR EXISTS (
                      SELECT 1
                      FROM public.goal_version_rows r
                      WHERE r.team_id = v.team_id
                        AND r.version_id = v.version_id
                        AND r.applied = true
                    )
                  )
            """
            rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else None
            if rls_ctx is not None:
                with rls_ctx:
                    ver_row = conn.execute(applied_ver_sql, (reader.team_id,)).fetchone()
            else:
                ver_row = conn.execute(applied_ver_sql, (reader.team_id,)).fetchone()
            if ver_row and ver_row.get("max_ver"):
                latest_version = int(ver_row["max_ver"])

        if not matched_owner_name and viewer_email:
            rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else None
            if rls_ctx is not None:
                with rls_ctx:
                    name_row = conn.execute(
                        "SELECT name FROM public.reps WHERE team_id = %s AND lower(email) = %s LIMIT 1",
                        (reader.team_id, viewer_email),
                    ).fetchone()
            else:
                name_row = conn.execute(
                    "SELECT name FROM public.reps WHERE team_id = %s AND lower(email) = %s LIMIT 1",
                    (reader.team_id, viewer_email),
                ).fetchone()
            if name_row and name_row.get("name"):
                matched_owner_name = str(name_row["name"])
    else:
        bundle = load_effective_goals_bundle(
            reader,
            period=active_period,
            metric=canonical_metric,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            row_scope=effective_scope,
            fy_start_month=fy_start_month,
            allow_demo_full=False,
        )
        if not scope_owner and bundle["team_goal"] is not None:
            team_best = (
                2,
                {"amount": bundle["team_goal"], "source": bundle["team_source"] or "runtime"},
            )
        if viewer_email and viewer_email in bundle["rep_quotas"]:
            rep_best = (
                2,
                {
                    "amount": bundle["rep_quotas"][viewer_email],
                    "source": bundle["rep_sources"].get(viewer_email, "runtime"),
                },
            )

    team_target: dict[str, Any] | None = None
    if team_best is not None and not scope_owner:
        t_row = team_best[1]
        t_amt = t_row["amount"]
        t_src = str(t_row.get("source") or "runtime").strip().lower()
        if t_src == "hubspot":
            prov_label = "From HubSpot"
            ver_out = None
        elif t_src == "monthly_rollup":
            prov_label = "Rolled up from 3 months"
            ver_out = latest_version
        else:
            prov_label = f"Confirmed · v{latest_version}" if latest_version else "Confirmed"
            ver_out = latest_version
        team_target = {
            "effective": _f(t_amt),
            "formatted": _format_goal_value(t_amt, metric_spec.unit, currency_code=currency_code),
            "provenance_label": prov_label,
            "version": ver_out,
        }

    viewer_quota: dict[str, Any] | None = None
    if rep_best is not None:
        r_row = rep_best[1]
        r_amt = r_row["amount"]
        viewer_quota = {
            "amount": _f(r_amt),
            "formatted": _format_goal_value(r_amt, metric_spec.unit, currency_code=currency_code),
            "source": str(r_row.get("source") or "runtime"),
        }

    p_unit = "quarter"
    try:
        p_unit = period_unit_for_label(active_period)
    except ValueError:
        p_unit = "quarter"

    return {
        "can_edit": False,
        "view_only": True,
        "demo_public": False,
        "package_name": package_name,
        "package_label": _package_title(package_name),
        "active": {
            "period": active_period,
            "period_label": active_period,
            "period_unit": p_unit,
            "pipeline_id": selected_pid,
            "pipeline_label": pipeline_label,
            "metric": canonical_metric,
            "metric_label": metric_spec.label,
            "unit": metric_spec.unit,
        },
        "team_target": team_target,
        "viewer_quota": viewer_quota,
        "viewer_name": matched_owner_name or viewer_email or "",
    }


def build_goals_drawer(
    reader: Any,
    *,
    period: str | None = None,
    pipeline_id: str | None = None,
    metric: str = "closed_won",
    package_name: str = "sales_analytics",
    include_all_owners: bool = False,
) -> dict[str, Any]:
    """Build the complete server-computed payload for `get_goals_drawer`.

    `demo_public` is derived strictly from server-side `reader.actor.is_demo` (never from client params).
    """
    actor = getattr(reader, "actor", None)
    is_demo_public = bool(getattr(actor, "is_demo", False))
    actor_role = str(getattr(reader, "actor_role", "viewer") or "viewer").strip().lower()
    is_read_only = bool(getattr(actor, "is_read_only", actor_role != "owner"))
    can_edit = (actor_role == "owner") and (not is_read_only) and (not is_demo_public)

    pkg_slug = str(package_name or "sales_analytics").strip().lower() or "sales_analytics"
    canonical_metric, _ = resolve_goal_metric(metric or "closed_won")
    metric_spec = get_metric_spec(canonical_metric)

    ws_tz = workspace_timezone(reader)
    profile = load_engine_semantic_profile(reader)
    fy_start_month = _resolve_fy_start(reader, profile.get("fiscal_year_start_month"))
    currency_code = str(profile.get("currency_code") or "USD").upper()
    default_pid = _resolve_default_pipeline_id(reader, profile.get("default_pipeline_id"))

    with use_workspace_timezone(ws_tz), reader.cached_reads():
        ref_day = _resolve_reference_day(reader, tz_name=ws_tz, is_demo=is_demo_public)
        current_quarter = fiscal_quarter_for_date(ref_day, fy_start_month=fy_start_month)

        if period and str(period).strip():
            raw_period = str(period).strip()
            try:
                period_unit = period_unit_for_label(raw_period)
                p_start, _ = period_bounds(raw_period, fy_start_month=fy_start_month)
            except ValueError as exc:
                raise GoalValidationError(str(exc)) from None
            active_period = (
                fiscal_month_for_date(p_start, fy_start_month=fy_start_month)
                if period_unit == "month"
                else fiscal_quarter_for_date(p_start, fy_start_month=fy_start_month)
            )
        else:
            period_unit = "quarter"
            active_period = current_quarter

        current_period = (
            fiscal_month_for_date(ref_day, fy_start_month=fy_start_month)
            if period_unit == "month"
            else current_quarter
        )
        enclosing_quarter = (
            quarter_for_month_period(active_period, fy_start_month=fy_start_month)
            if period_unit == "month"
            else None
        )

        # =====================================================================
        # STRICT NON-OWNER REDACTION PATH (ZERO peer data ever queried/leaked!)
        # =====================================================================
        if not can_edit and not is_demo_public:
            effective_scope = workspace_inspect.resolve_workspace_scope(
                reader,
                allow_blank_active_grant=True,
            )
            scope_pipe = str(effective_scope.get("pipeline_id") or "").strip()
            selected_pid = scope_pipe or str(pipeline_id or "").strip() or default_pid
            pipelines_min = _build_pipeline_catalog(reader, default_pipeline_id=default_pid)
            pipe_label = next(
                (p["label"] for p in pipelines_min if p["pipeline_id"] == selected_pid),
                selected_pid,
            )
            return _build_redacted_viewer_payload(
                reader,
                active_period=active_period,
                selected_pid=selected_pid,
                default_pid=default_pid,
                pipeline_label=pipe_label,
                canonical_metric=canonical_metric,
                metric_spec=metric_spec,
                package_name=pkg_slug,
                currency_code=currency_code,
                fy_start_month=fy_start_month,
                effective_scope=effective_scope,
            )

        # =====================================================================
        # OWNER (`can_edit=True`) OR SERVER-TRUSTED DEMO SHOWCASE (`demo_public=True`)
        # =====================================================================
        next_period = shift_period(active_period, 1, fy_start_month=fy_start_month)
        prior_period = shift_period(active_period, -1, fy_start_month=fy_start_month)

        all_deals = list(reader.rows("deals"))
        all_companies = list(reader.rows("companies"))
        all_reps = list(reader.rows("reps"))
        layers = _load_full_goal_layers(reader, fy_start_month=fy_start_month)

        pipelines_catalog = _build_pipeline_catalog(
            reader,
            default_pipeline_id=default_pid,
            deals=all_deals,
            goal_pipelines=layers["all_pipelines"],
        )
        selected_pid = str(pipeline_id or "").strip() or default_pid
        pipe_entry = next((p for p in pipelines_catalog if p["pipeline_id"] == selected_pid), None)
        if pipe_entry is None:
            pipe_entry = {
                "pipeline_id": selected_pid,
                "id": selected_pid,
                "label": selected_pid,
                "is_default": selected_pid == default_pid,
            }
            pipelines_catalog.append(pipe_entry)
        pipeline_label = pipe_entry["label"]

        pipe_deals = _filter_deals_for_pipeline(
            all_deals,
            selected_pipeline=selected_pid,
            default_pipeline=default_pid,
        )

        # Resolve active hierarchy program slug when package supports hierarchy
        supports_hierarchy = (pkg_slug in HIERARCHY_PACKAGES) and metric_spec.additive
        active_program_slug: str | None = None
        if supports_hierarchy:
            try:
                progs = list(reader.rows("forecast_programs"))
                if progs:
                    chosen_prog = _select_forecast_program(
                        progs,
                        selected_pipeline=selected_pid,
                        default_pipeline=default_pid,
                    )
                    active_program_slug = (
                        str(chosen_prog.get("slug") or "default").strip().lower() or "default"
                        if chosen_prog is not None
                        else None
                    )
                elif reader.rows("forecast_hierarchy_nodes"):
                    active_program_slug = "default"
            except Exception:
                active_program_slug = None

        slice_data = _select_slice_rows(
            layers,
            period=active_period,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            metric=canonical_metric,
            fy_start_month=fy_start_month,
            program_slug=active_program_slug,
        )
        next_slice = _select_slice_rows(
            layers,
            period=next_period,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            metric=canonical_metric,
            fy_start_month=fy_start_month,
            program_slug=None,
        )

        # Active & prior-Q actuals
        actual_val, actual_verb = _compute_slice_actual(
            pipe_deals,
            period=active_period,
            metric=canonical_metric,
            fy_start_month=fy_start_month,
            tz_name=ws_tz,
        )
        prior_by_owner = _compute_owner_actuals(
            pipe_deals,
            period=prior_period,
            metric=canonical_metric,
            fy_start_month=fy_start_month,
            tz_name=ws_tz,
        )

        # Build owner roster (active deal-carrying owners + anyone with quota/HubSpot default on this slice)
        active_deal_emails = {
            str(d.get("owner_email") or "").strip().lower()
            for d in (pipe_deals or all_deals)
            if str(d.get("owner_email") or "").strip()
        }
        quota_or_hs_emails = set(slice_data["rep_rows"].keys()) | set(slice_data["hs_rep_amounts"].keys()) | set(slice_data["tombstoned_reps"])
        active_default_emails = active_deal_emails | quota_or_hs_emails

        rep_by_email: dict[str, Mapping[str, Any]] = {}
        owner_names: dict[str, str] = {}
        for r in all_reps:
            em = str(r.get("email") or "").strip().lower()
            if not em:
                continue
            rep_by_email[em] = r
            if r.get("name"):
                owner_names[em] = str(r["name"])

        all_owner_emails = set(rep_by_email.keys()) | active_default_emails
        all_owner_entries: list[dict[str, Any]] = []
        for em in all_owner_emails:
            rep = rep_by_email.get(em) or {}
            q_row = slice_data["rep_rows"].get(em)
            q_amt: Decimal | None = q_row["amount"] if q_row is not None else None
            hs_amt: Decimal | None = slice_data["hs_rep_amounts"].get(em)
            is_tomb = em in slice_data["tombstoned_reps"]
            if q_row is not None:
                raw_src = str(q_row.get("source") or "runtime").strip().lower()
                src_out: str | None = "monthly_rollup" if q_row.get("is_monthly_rollup") else ("drawer" if raw_src == "runtime" else raw_src)
            else:
                src_out = None
            pq_val = prior_by_owner.get(em)
            if pq_val is None and metric_spec.additive:
                pq_val = ZERO
            disp_name = str(rep.get("name") or em)
            all_owner_entries.append(
                {
                    "owner_id": str(rep.get("hubspot_owner_id") or em),
                    "email": em,
                    "display_name": disp_name,
                    "is_active_default": em in active_default_emails,
                    "prior_q_actual": _f(pq_val),
                    "quota": _f(q_amt),
                    "effective_quota": _f(q_amt),
                    "source": src_out,
                    "has_hubspot_default": hs_amt is not None,
                    "hubspot_amount": _f(hs_amt),
                    "is_tombstoned": is_tomb,
                }
            )

        all_owner_entries.sort(
            key=lambda x: (
                x["prior_q_actual"] is None,
                -(x["prior_q_actual"] or 0.0),
                x["display_name"].lower(),
                x["email"],
            )
        )
        total_owner_count = len(all_owner_entries)
        active_owner_count = sum(1 for x in all_owner_entries if x["is_active_default"])
        visible_owners = [
            x for x in all_owner_entries if include_all_owners or x["is_active_default"]
        ]

        rep_quotas_map: dict[str, Decimal] = {
            em: r["amount"] for em, r in slice_data["rep_rows"].items() if r.get("amount") is not None
        }
        assigned_count = len(rep_quotas_map) if metric_spec.additive else 0
        assigned_sum: Decimal | None = (
            sum(rep_quotas_map.values(), ZERO) if (metric_spec.additive and assigned_count > 0) else None
        )

        # Build optional hierarchy section
        hierarchy_section: dict[str, Any] | None = None
        prepared_hier_nodes: list[dict[str, Any]] | None = None
        manager_rollup_total: Decimal | None = None
        if supports_hierarchy and active_program_slug is not None:
            hierarchy_raw, manager_rollup_total, _raw_rep_total = _build_hierarchy_section(
                reader,
                deals=pipe_deals,
                period=active_period,
                fy_start_month=fy_start_month,
                rep_quotas=rep_quotas_map,
                hier_rows=slice_data["hier_rows"],
                selected_pipeline=selected_pid,
                default_pipeline=default_pid,
            )
            if hierarchy_raw is not None:
                prepared_hier_nodes = hierarchy_raw.pop("_prepared_nodes", None)
                hierarchy_section = hierarchy_raw

        hierarchy_active = bool(supports_hierarchy and hierarchy_section is not None and hierarchy_section.get("nodes"))

        # Hero target, sample fallback, provenance, and reconciliation
        team_row = slice_data["team_row"]
        explicit_team: Decimal | None = team_row["amount"] if team_row is not None else None

        is_sample = False
        sample_target: Decimal | None = None
        if (
            explicit_team is None
            and canonical_metric == "closed_won"
            and assigned_count == 0
            and manager_rollup_total is None
        ):
            samp = rp_sample_goals.sample_quotas(
                pipe_deals,
                all_reps,
                active_period,
                _DEFAULT_SAMPLE_SETTINGS,
                cutoff=ref_day,
                fy_start_month=fy_start_month,
            )
            if samp.get("rows"):
                sample_sum = sum((Decimal(str(r["amount"])) for r in samp["rows"]), ZERO)
                if sample_sum > ZERO:
                    is_sample = True
                    sample_target = sample_sum

        if explicit_team is not None:
            effective_target: Decimal | None = explicit_team
            hero_derived = False
        elif hierarchy_active and manager_rollup_total is not None:
            effective_target = manager_rollup_total
            hero_derived = True
        elif metric_spec.additive and assigned_sum is not None:
            effective_target = assigned_sum
            hero_derived = True
        elif is_sample and sample_target is not None:
            effective_target = sample_target
            hero_derived = False
        else:
            effective_target = None
            hero_derived = False

        hero_provenance = _provenance_for_row(
            team_row,
            current_version=layers["current_version"],
            derived=hero_derived,
            is_sample=is_sample,
        )

        if not metric_spec.additive:
            reconciliation: dict[str, Any] = {
                "mode": "none",
                "assigned_count": 0,
                "assigned_sum": None,
                "buffer_amount": None,
                "buffer_pct": None,
                "manager_rollup_total": None,
                "org_buffer_amount": None,
            }
        elif hierarchy_active:
            org_buf = (
                explicit_team - manager_rollup_total
                if (explicit_team is not None and manager_rollup_total is not None)
                else None
            )
            reconciliation = {
                "mode": "hierarchy",
                "assigned_count": assigned_count,
                "assigned_sum": _f(assigned_sum),
                "buffer_amount": None,
                "buffer_pct": None,
                "manager_rollup_total": _f(manager_rollup_total),
                "org_buffer_amount": _f(org_buf),
            }
        elif assigned_count > 0 and assigned_sum is not None:
            buf_amt = (explicit_team - assigned_sum) if explicit_team is not None else None
            buf_pct = (
                float(((buf_amt / assigned_sum) * HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
                if (buf_amt is not None and assigned_sum > ZERO)
                else None
            )
            reconciliation = {
                "mode": "reps",
                "assigned_count": assigned_count,
                "assigned_sum": _f(assigned_sum),
                "buffer_amount": _f(buf_amt),
                "buffer_pct": buf_pct,
                "manager_rollup_total": None,
                "org_buffer_amount": None,
            }
        else:
            reconciliation = {
                "mode": "none",
                "assigned_count": 0,
                "assigned_sum": None,
                "buffer_amount": None,
                "buffer_pct": None,
                "manager_rollup_total": None,
                "org_buffer_amount": None,
            }

        if hierarchy_active and canonical_metric == "closed_won":
            hero_label = "Org target"
        elif canonical_metric == "closed_won":
            hero_label = "Team target"
        else:
            hero_label = f"{metric_spec.label} target"

        # Next quarter linked target
        nq_team_row = next_slice["team_row"]
        nq_explicit = nq_team_row["amount"] if nq_team_row is not None else None
        nq_rep_sum = (
            sum((r["amount"] for r in next_slice["rep_rows"].values() if r.get("amount") is not None), ZERO)
            if (metric_spec.additive and next_slice["rep_rows"])
            else ZERO
        )
        nq_effective = nq_explicit if nq_explicit is not None else (nq_rep_sum if nq_rep_sum > ZERO else None)
        nq_derived = nq_explicit is None and nq_effective is not None
        next_quarter = {
            "period": next_period,
            "period_label": next_period,
            "explicit_target": _f(nq_explicit),
            "effective_target": _f(nq_effective),
            "provenance": _provenance_for_row(
                nq_team_row,
                current_version=layers["current_version"],
                derived=nq_derived,
                is_sample=False,
            ),
        }

        # Other slices: populated dimension groups + populated other metrics
        dim_groups_map: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in slice_data["dim_rows"]:
            dt = str(r["dimension_type"])
            dk = str(r.get("dimension_key") or "")
            dim_groups_map[(dt, dk)].append(
                {
                    "dimension_value": str(r["dimension_value"]),
                    "amount": _f(r["amount"]),
                    "source": str(r.get("source") or "runtime"),
                }
            )
        other_dim_slices: list[dict[str, Any]] = []
        for (dt, dk), rows_list in sorted(dim_groups_map.items()):
            rows_list.sort(key=lambda x: (-(x["amount"] or 0.0), x["dimension_value"].lower()))
            lbl = _DIMENSION_LABELS.get(dt) or (dk.replace("_", " ").title() if dk else dt.title())
            other_dim_slices.append(
                {
                    "dimension_type": dt,
                    "dimension_key": dk,
                    "label": lbl,
                    "rows": rows_list,
                }
            )

        other_metric_slices: list[dict[str, Any]] = []
        for m_key, m_row in sorted(slice_data["other_metric_rows"].items()):
            ms = get_metric_spec(m_key)
            other_metric_slices.append(
                {
                    "metric": ms.key,
                    "label": ms.label,
                    "unit": ms.unit,
                    "amount": _f(m_row["amount"]),
                    "source": str(m_row.get("source") or "runtime"),
                }
            )

        dim_catalog = _build_dimension_catalog(
            pipe_deals,
            all_companies,
            profile,
            slice_data["dim_rows"],
        )
        extra_metric_keys = [
            *slice_data["other_metric_rows"].keys(),
            *([] if canonical_metric in GOAL_METRIC_CATALOG else [canonical_metric]),
        ]
        metrics_catalog = _build_metric_catalog(currency_code, extra_metrics=extra_metric_keys)
        # Optional 3-month breakdown inside Quarterly view (additive metrics only; auto-rolls up via v_goals).
        monthly_breakdown: dict[str, Any] | None = None
        if period_unit == "quarter" and metric_spec.additive:
            try:
                q_months = quarter_months(active_period, fy_start_month=fy_start_month)
            except ValueError:
                q_months = ()
            if q_months:
                month_entries: list[dict[str, Any]] = []
                month_eff_vals: list[Decimal] = []
                for m_period in q_months:
                    m_slice = _select_slice_rows(
                        layers,
                        period=m_period,
                        pipeline_id=selected_pid,
                        default_pipeline_id=default_pid,
                        metric=canonical_metric,
                        fy_start_month=fy_start_month,
                        program_slug=active_program_slug,
                    )
                    m_team = m_slice["team_row"]
                    m_explicit = m_team["amount"] if m_team is not None else None
                    m_rep_sum = sum(
                        (r["amount"] for r in m_slice["rep_rows"].values() if r.get("amount") is not None),
                        ZERO,
                    )
                    m_effective = m_explicit if m_explicit is not None else (m_rep_sum if m_rep_sum > ZERO else None)
                    m_derived = m_explicit is None and m_effective is not None
                    if m_effective is not None:
                        month_eff_vals.append(m_effective)
                    m_actual, m_verb = _compute_slice_actual(
                        pipe_deals,
                        period=m_period,
                        metric=canonical_metric,
                        fy_start_month=fy_start_month,
                        tz_name=ws_tz,
                    )
                    month_entries.append(
                        {
                            "period": m_period,
                            "label": m_period.split()[-1],
                            "full_label": m_period,
                            "explicit_target": _f(m_explicit),
                            "effective_target": _f(m_effective),
                            "actual": _f(m_actual),
                            "actual_verb": m_verb,
                            "has_hubspot_default": m_slice["hs_team_amount"] is not None,
                            "hubspot_amount": _f(m_slice["hs_team_amount"]),
                            "is_tombstoned": bool(m_slice["team_tombstoned"]),
                            "provenance": _provenance_for_row(
                                m_team,
                                current_version=layers["current_version"],
                                derived=m_derived,
                                is_sample=False,
                            ),
                        }
                    )
                monthly_breakdown = {
                    "quarter": active_period,
                    "months": month_entries,
                    "set_count": len(month_eff_vals),
                    "monthly_sum": _f(sum(month_eff_vals, ZERO)) if month_eff_vals else None,
                    "rolls_up_to_quarter": bool(team_row is not None and team_row.get("is_monthly_rollup")),
                }

        periods_catalog = _build_period_catalog(
            current_period,
            active_period,
            fy_start_month=fy_start_month,
            period_unit=period_unit,
        )

        versions = _build_versions_history(
            reader,
            period=active_period,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            metric=canonical_metric,
            fy_start_month=fy_start_month,
            tz_name=ws_tz,
            owner_names=owner_names,
            hs_agg=layers["hs_agg"],
            is_additive=metric_spec.additive,
            current_effective_target=(None if is_sample else effective_target),
            hierarchy_nodes=prepared_hier_nodes if hierarchy_active else None,
            program_slug=active_program_slug if hierarchy_active else None,
        )

        return {
            "can_edit": can_edit,
            "view_only": not can_edit,
            "demo_public": is_demo_public,
            "package_name": pkg_slug,
            "package_label": _package_title(pkg_slug),
            "supports_hierarchy": hierarchy_active,
            "active": {
                "period": active_period,
                "period_label": active_period,
                "period_unit": period_unit,
                "enclosing_quarter": enclosing_quarter,
                "next_period": next_period,
                "next_period_label": next_period,
                "pipeline_id": selected_pid,
                "pipeline_label": pipeline_label,
                "metric": canonical_metric,
                "metric_label": metric_spec.label,
                "unit": metric_spec.unit,
                "is_additive": metric_spec.additive,
                "max_value": _f(metric_spec.max_value),
                "max_decimals": metric_spec.max_decimals,
                "whole_only": metric_spec.whole_only,
            },
            "catalogs": {
                "periods": periods_catalog,
                "pipelines": pipelines_catalog,
                "metrics": metrics_catalog,
                "dimensions": dim_catalog,
            },
            "hero": {
                "label": hero_label,
                "explicit_target": _f(explicit_team),
                "effective_target": _f(effective_target),
                "is_sample": is_sample,
                "sample_target": _f(sample_target),
                "provenance": hero_provenance,
                "actual": {
                    "value": _f(actual_val),
                    "verb": actual_verb,
                },
                "reconciliation": reconciliation,
            },
            "next_quarter": next_quarter,
            "monthly_breakdown": monthly_breakdown,
            "owners": visible_owners,
            "total_owner_count": total_owner_count,
            "active_owner_count": active_owner_count,
            "hierarchy": hierarchy_section,
            "other_slices": {
                "dimensions": other_dim_slices,
                "other_metrics": other_metric_slices,
            },
            "versions": versions,
        }
