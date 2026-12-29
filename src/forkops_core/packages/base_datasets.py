"""Canonical tabular base datasets projected from Revenue Pulse Python engines.

Exposes the 5 official Revenue Pulse views as zero-SQL, governed Tier-1 datasets
(`base:pacing`, `base:pipeline_movement`, `base:coverage`, `base:sales_trends`,
`base:where_we_win`) while preserving 100% pure-Decimal Python math and full
HubSpot `deal_ids` lineage.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

BASE_DATASET_METRICS: tuple[str, ...] = (
    "pacing",
    "pipeline_movement",
    "coverage",
    "sales_trends",
    "where_we_win",
)

BASE_DATASET_IDS: frozenset[str] = frozenset(f"base:{m}" for m in BASE_DATASET_METRICS)

BASE_DATASET_TITLES: dict[str, str] = {
    "pacing": "Pacing",
    "pipeline_movement": "What moved",
    "coverage": "Coverage",
    "sales_trends": "Sales cycle & deal size",
    "where_we_win": "Where we win",
}

_SCHEMA_DEFS: dict[str, dict[str, Any]] = {
    "base:pacing": {
        "id": "base:pacing",
        "metric": "pacing",
        "title": "Pacing",
        "columns": [
            "day",
            "date",
            "days_remaining",
            "bookings",
            "won_count",
            "prior_quarter_bookings",
            "prior_year_bookings",
            "plan_target",
            "deal_ids",
        ],
        "column_types": [
            "integer",
            "date",
            "integer",
            "numeric",
            "integer",
            "numeric",
            "numeric",
            "numeric",
            "text[]",
        ],
        "lineage_col": "deal_ids",
        "default_promotion": {
            "kind": "area",
            "x": "day",
            "y": "bookings",
            "benchmark_col": "prior_quarter_bookings",
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
    },
    "base:pipeline_movement": {
        "id": "base:pipeline_movement",
        "metric": "pipeline_movement",
        "title": "What moved",
        "columns": [
            "key",
            "label",
            "kind",
            "waterfall_type",
            "amount",
            "signed_amount",
            "count",
            "running_start",
            "running_end",
            "deal_ids",
        ],
        "column_types": [
            "text",
            "text",
            "text",
            "text",
            "numeric",
            "numeric",
            "integer",
            "numeric",
            "numeric",
            "text[]",
        ],
        "lineage_col": "deal_ids",
        "default_promotion": {
            "kind": "waterfall",
            "step_col": "label",
            "value_col": "signed_amount",
            "type_col": "waterfall_type",
            "tooltip_cols": ["count"],
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
    },
    "base:coverage": {
        "id": "base:coverage",
        "metric": "coverage",
        "title": "Coverage",
        "columns": [
            "rep",
            "name",
            "scope",
            "quota",
            "closed_won_to_date",
            "remaining_quota",
            "open_pipeline",
            "coverage",
            "comparison_coverage",
            "coverage_delta",
            "implied_attainment_pct",
            "status",
            "deal_ids",
        ],
        "column_types": [
            "text",
            "text",
            "text",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "text",
            "text[]",
        ],
        "lineage_col": "deal_ids",
        "default_promotion": {
            "kind": "bar",
            "x": "name",
            "y": "coverage",
            "orientation": "horizontal",
            "target": 3.0,
            "format": "multiple",
            "tooltip_cols": ["open_pipeline", "remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
    },
    "base:sales_trends": {
        "id": "base:sales_trends",
        "metric": "sales_trends",
        "title": "Sales cycle & deal size",
        "columns": [
            "quarter",
            "start",
            "end",
            "quarter_to_date",
            "won_count",
            "won_amount",
            "average_deal_size",
            "median_deal_size",
            "median_cycle_days",
            "deal_ids",
        ],
        "column_types": [
            "text",
            "date",
            "date",
            "boolean",
            "integer",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "text[]",
        ],
        "lineage_col": "deal_ids",
        "default_promotion": {
            "kind": "combo",
            "x": "quarter",
            "bar_y": "average_deal_size",
            "line_y": "median_cycle_days",
            "y_label": "Avg Deal Size",
            "y2_label": "Median Cycle (d)",
            "tooltip_cols": ["won_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
    },
    "base:where_we_win": {
        "id": "base:where_we_win",
        "metric": "where_we_win",
        "title": "Where we win",
        "columns": [
            "dimension",
            "value",
            "closed_count",
            "won_count",
            "won_amount",
            "win_rate_pct",
            "dollar_win_rate_pct",
            "share_of_won_pct",
            "average_deal_size",
            "median_cycle_days",
            "open_amount",
            "open_count",
            "win_rate_delta_pts",
            "deal_ids",
        ],
        "column_types": [
            "text",
            "text",
            "integer",
            "integer",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "numeric",
            "integer",
            "numeric",
            "text[]",
        ],
        "lineage_col": "deal_ids",
        "default_promotion": {
            "kind": "bar",
            "x": "value",
            "y": "win_rate_pct",
            "orientation": "horizontal",
            "format": "pct",
            "tooltip_cols": ["won_count", "closed_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
    },
}


def _enrich_schema(raw: Mapping[str, Any]) -> dict[str, Any]:
    cols = list(raw["columns"])
    types = list(raw["column_types"])
    out = deepcopy(dict(raw))
    out["col_types"] = dict(zip(cols, types, strict=True))
    return out


BASE_DATASET_SCHEMAS: dict[str, dict[str, Any]] = {
    ds_id: _enrich_schema(defn) for ds_id, defn in _SCHEMA_DEFS.items()
}

LEGACY_GOAL_PACING_SCHEMA: dict[str, Any] = _enrich_schema({
    "id": "base:pacing",
    "metric": "pacing",
    "title": "Pacing (Goal Pacing)",
    "columns": [
        "rep",
        "name",
        "scope",
        "closed_won",
        "quota",
        "attainment_pct",
        "pace_pct",
        "status",
        "deal_ids",
    ],
    "column_types": [
        "text",
        "text",
        "text",
        "numeric",
        "numeric",
        "numeric",
        "numeric",
        "text",
        "text[]",
    ],
    "lineage_col": "deal_ids",
    "default_promotion": {
        "kind": "bar",
        "x": "name",
        "y": "attainment_pct",
        "orientation": "horizontal",
        "format": "pct",
        "tooltip_cols": ["closed_won", "quota", "pace_pct"],
        "deal_ids_col": "deal_ids",
    },
})


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
        return d if d.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_ids(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        if isinstance(item, (str, int)) and not isinstance(item, bool):
            sid = str(item).strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    return out


def _ids_from_deal_records(records: Any) -> list[str]:
    if not isinstance(records, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for rec in records:
        if isinstance(rec, Mapping):
            raw_id = rec.get("hubspot_id")
            if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool):
                sid = str(raw_id).strip()
                if sid and sid not in seen:
                    seen.add(sid)
                    out.append(sid)
        elif isinstance(rec, (str, int)) and not isinstance(rec, bool):
            sid = str(rec).strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    return out


def _collect_lineage_ids_recursive(node: Any, out: list[str], seen: set[str]) -> None:
    if isinstance(node, Mapping):
        if "ids" in node and isinstance(node["ids"], (list, tuple)):
            for sid in _clean_ids(node["ids"]):
                if sid not in seen:
                    seen.add(sid)
                    out.append(sid)
        if "deals" in node and isinstance(node["deals"], (list, tuple)):
            for sid in _ids_from_deal_records(node["deals"]):
                if sid not in seen:
                    seen.add(sid)
                    out.append(sid)
        raw_hid = node.get("hubspot_id")
        if isinstance(raw_hid, (str, int)) and not isinstance(raw_hid, bool):
            sid = str(raw_hid).strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
        for key, child in node.items():
            if key in {"ids", "deals", "hubspot_id"}:
                continue
            if isinstance(child, (Mapping, list, tuple)):
                _collect_lineage_ids_recursive(child, out, seen)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _collect_lineage_ids_recursive(item, out, seen)


def _extract_coverage_row_deal_ids(
    row: Mapping[str, Any],
    lineage_obj: Mapping[str, Any] | None,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(lineage_obj, Mapping):
        # Prioritize current-period buckets (open_pipeline + closed_won_to_date)
        # so clicking a rep/team bar drills into current-quarter coverage deals.
        has_current_buckets = any(k in lineage_obj for k in ("open_pipeline", "closed_won_to_date"))
        if has_current_buckets:
            for bucket_key in ("open_pipeline", "closed_won_to_date"):
                b = lineage_obj.get(bucket_key)
                if isinstance(b, Mapping):
                    for sid in _clean_ids(b.get("ids")):
                        if sid not in seen:
                            seen.add(sid)
                            out.append(sid)
                    for sid in _ids_from_deal_records(b.get("deals")):
                        if sid not in seen:
                            seen.add(sid)
                            out.append(sid)
        if not out:
            _collect_lineage_ids_recursive(lineage_obj, out, seen)
    if not out:
        out = _clean_ids(row.get("deal_ids"))
    return out


def _envelope(schema: Mapping[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "columns": list(schema["columns"]),
        "column_types": list(schema["column_types"]),
        "rows": rows,
        "row_count": len(rows),
        "truncated": False,
        "lineage_col": str(schema.get("lineage_col") or "deal_ids"),
        "error": None,
    }


def _project_pacing(dash_result: Mapping[str, Any]) -> dict[str, Any]:
    views = dash_result.get("views") if isinstance(dash_result.get("views"), Mapping) else {}
    pacing = views.get("pacing") if isinstance(views.get("pacing"), Mapping) else {}
    overview = dash_result.get("overview") if isinstance(dash_result.get("overview"), Mapping) else {}

    is_historical = (
        pacing.get("metric_kind") == "historical_pacing"
        or isinstance(pacing.get("alignments"), Mapping)
        or isinstance(pacing.get("periods"), Mapping)
    )
    if not is_historical and isinstance(pacing.get("rows"), list):
        # Legacy goal_pacing fallback (quota_pacing@v1)
        team_lin = pacing.get("lineage") if isinstance(pacing.get("lineage"), Mapping) else {}
        rep_lin = pacing.get("lineage_by_rep") if isinstance(pacing.get("lineage_by_rep"), Mapping) else {}
        out_rows: list[dict[str, Any]] = []
        for row in pacing["rows"]:
            if not isinstance(row, Mapping):
                continue
            rep_key = row.get("rep")
            lin = team_lin if rep_key == "team" else (rep_lin.get(rep_key) if isinstance(rep_lin, Mapping) else {})
            ids = _ids_from_deal_records(lin.get("deals") if isinstance(lin, Mapping) else None)
            if not ids:
                ids = _clean_ids(row.get("deal_ids"))
            out_rows.append({
                "rep": str(rep_key) if rep_key is not None else None,
                "name": str(row.get("name")) if row.get("name") is not None else (str(rep_key) if rep_key is not None else None),
                "scope": str(row.get("scope")) if row.get("scope") is not None else ("team" if rep_key == "team" else "rep"),
                "closed_won": _dec(row.get("closed_won")),
                "quota": _dec(row.get("quota")),
                "attainment_pct": _dec(row.get("attainment_pct")),
                "pace_pct": _dec(row.get("pace_pct")),
                "status": str(row.get("status")) if row.get("status") is not None else None,
                "deal_ids": ids,
            })
        return _envelope(LEGACY_GOAL_PACING_SCHEMA, out_rows)

    periods = pacing.get("periods") if isinstance(pacing.get("periods"), Mapping) else {}
    cur_period = periods.get("current") if isinstance(periods.get("current"), Mapping) else {}
    start_date: date | None = None
    raw_start = cur_period.get("start")
    if isinstance(raw_start, str) and raw_start:
        try:
            start_date = date.fromisoformat(raw_start[:10])
        except ValueError:
            start_date = None

    alignments = pacing.get("alignments") if isinstance(pacing.get("alignments"), Mapping) else {}
    elapsed_mode = alignments.get("elapsed_days") if isinstance(alignments.get("elapsed_days"), Mapping) else {}
    raw_rows = elapsed_mode.get("rows") if isinstance(elapsed_mode.get("rows"), list) else pacing.get("rows")
    rows_src = raw_rows if isinstance(raw_rows, list) else []

    total_days = _int_or_none(cur_period.get("days")) or len(rows_src)

    # Resolve team quota & optional non-linear pacing curve daily_fractions using exact Decimal math.
    goal_obj = overview.get("goal") if isinstance(overview.get("goal"), Mapping) else {}
    quota = _dec(goal_obj.get("quota"))
    if quota is None:
        cov = views.get("coverage") if isinstance(views.get("coverage"), Mapping) else {}
        cov_team = next(
            (r for r in (cov.get("rows") or ()) if isinstance(r, Mapping) and r.get("rep") == "team"),
            None,
        )
        if isinstance(cov_team, Mapping):
            quota = _dec(cov_team.get("quota"))
    if quota is not None and quota <= 0:
        quota = None

    curve_obj = overview.get("pacing_curve") if isinstance(overview.get("pacing_curve"), Mapping) else {}
    daily_fracs = curve_obj.get("daily_fractions") if isinstance(curve_obj.get("daily_fractions"), list) else None

    out_rows = []
    for idx, row in enumerate(rows_src):
        if not isinstance(row, Mapping):
            continue
        day_num = _int_or_none(row.get("day"))
        if day_num is None:
            day_num = idx + 1
        days_rem = _int_or_none(row.get("days_remaining"))
        if days_rem is None and total_days:
            days_rem = max(0, total_days - day_num)
        aligned = row.get("aligned") if isinstance(row.get("aligned"), Mapping) else {}
        cur_pt = aligned.get("current") if isinstance(aligned.get("current"), Mapping) else None
        pq_pt = aligned.get("previous_quarter") if isinstance(aligned.get("previous_quarter"), Mapping) else None
        py_pt = (
            aligned.get("same_quarter_last_year")
            if isinstance(aligned.get("same_quarter_last_year"), Mapping)
            else None
        )

        if start_date is not None:
            row_date: str | None = (start_date + timedelta(days=day_num - 1)).isoformat()
        elif isinstance(cur_pt, Mapping) and isinstance(cur_pt.get("date"), str):
            row_date = cur_pt["date"]
        else:
            row_date = None

        plan_target: Decimal | None = None
        if quota is not None and total_days and total_days > 0:
            frac: Decimal | None = None
            if daily_fracs is not None and 0 <= (day_num - 1) < len(daily_fracs):
                frac = _dec(daily_fracs[day_num - 1])
            if frac is None:
                frac = Decimal(day_num) / Decimal(total_days)
            plan_target = quota * frac

        out_rows.append({
            "day": day_num,
            "date": row_date,
            "days_remaining": days_rem,
            "bookings": _dec(cur_pt.get("bookings")) if cur_pt is not None else None,
            "won_count": _int_or_none(cur_pt.get("won_count")) if cur_pt is not None else None,
            "prior_quarter_bookings": _dec(pq_pt.get("bookings")) if pq_pt is not None else None,
            "prior_year_bookings": _dec(py_pt.get("bookings")) if py_pt is not None else None,
            "plan_target": plan_target,
            "deal_ids": _clean_ids(cur_pt.get("deal_ids")) if cur_pt is not None else [],
        })

    return _envelope(BASE_DATASET_SCHEMAS["base:pacing"], out_rows)


def _waterfall_type_for_bucket(kind: str | None, signed_amount: Decimal | None) -> str:
    k = str(kind or "").strip().lower()
    if k in {"total", "subtotal"}:
        return "total"
    if k == "inflow":
        return "positive"
    if k in {"won_outflow", "adverse_outflow", "outflow", "negative"}:
        return "negative"
    if k == "positive":
        return "positive"
    if signed_amount is not None and signed_amount < 0:
        return "negative"
    return "positive"


def _project_pipeline_movement(dash_result: Mapping[str, Any]) -> dict[str, Any]:
    views = dash_result.get("views") if isinstance(dash_result.get("views"), Mapping) else {}
    mv = views.get("pipeline_movement") if isinstance(views.get("pipeline_movement"), Mapping) else {}
    buckets = mv.get("buckets") if isinstance(mv.get("buckets"), list) else None
    active_win = mv.get("window") or mv.get("default_window") or "week"
    if not buckets and isinstance(mv.get("windows"), Mapping):
        win_obj = mv["windows"].get(active_win)
        if isinstance(win_obj, Mapping) and isinstance(win_obj.get("buckets"), list):
            buckets = win_obj["buckets"]

    lineage_obj = mv.get("lineage") if isinstance(mv.get("lineage"), Mapping) else {}
    by_bucket = lineage_obj.get("by_bucket") if isinstance(lineage_obj.get("by_bucket"), Mapping) else {}

    out_rows: list[dict[str, Any]] = []
    for bucket in buckets or ():
        if not isinstance(bucket, Mapping):
            continue
        b_key = str(bucket.get("key") or "")
        b_kind = str(bucket.get("kind") or "")
        signed = _dec(bucket.get("signed_amount"))
        amt = _dec(bucket.get("amount"))
        ids = _clean_ids(bucket.get("deal_ids"))
        if not ids and b_key in by_bucket:
            ids = _ids_from_deal_records(by_bucket.get(b_key))
        cnt = _int_or_none(bucket.get("count"))
        if cnt is None:
            cnt = len(ids)
        out_rows.append({
            "key": b_key,
            "label": str(bucket.get("label") or b_key),
            "kind": b_kind,
            "waterfall_type": _waterfall_type_for_bucket(b_kind, signed),
            "amount": amt,
            "signed_amount": signed,
            "count": cnt,
            "running_start": _dec(bucket.get("running_start")),
            "running_end": _dec(bucket.get("running_end")),
            "deal_ids": ids,
        })
    return _envelope(BASE_DATASET_SCHEMAS["base:pipeline_movement"], out_rows)


def _project_coverage(dash_result: Mapping[str, Any]) -> dict[str, Any]:
    views = dash_result.get("views") if isinstance(dash_result.get("views"), Mapping) else {}
    cov = views.get("coverage") if isinstance(views.get("coverage"), Mapping) else {}
    rows = cov.get("rows") if isinstance(cov.get("rows"), list) else []
    team_lin = cov.get("lineage") if isinstance(cov.get("lineage"), Mapping) else {}
    rep_lin = cov.get("lineage_by_rep") if isinstance(cov.get("lineage_by_rep"), Mapping) else {}

    out_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        rep_key = row.get("rep")
        scope = str(row.get("scope") or ("team" if rep_key == "team" else "rep"))
        lin_src = team_lin if rep_key == "team" else rep_lin.get(rep_key)
        ids = _extract_coverage_row_deal_ids(row, lin_src if isinstance(lin_src, Mapping) else None)
        out_rows.append({
            "rep": str(rep_key) if rep_key is not None else None,
            "name": str(row.get("name")) if row.get("name") is not None else (str(rep_key) if rep_key is not None else None),
            "scope": scope,
            "quota": _dec(row.get("quota")),
            "closed_won_to_date": _dec(row.get("closed_won_to_date")),
            "remaining_quota": _dec(row.get("remaining_quota")),
            "open_pipeline": _dec(row.get("open_pipeline")),
            "coverage": _dec(row.get("coverage")),
            "comparison_coverage": _dec(row.get("comparison_coverage")),
            "coverage_delta": _dec(row.get("coverage_delta")),
            "implied_attainment_pct": _dec(row.get("implied_attainment_pct")),
            "status": str(row.get("status")) if row.get("status") is not None else None,
            "deal_ids": ids,
        })
    return _envelope(BASE_DATASET_SCHEMAS["base:coverage"], out_rows)


def _project_sales_trends(dash_result: Mapping[str, Any]) -> dict[str, Any]:
    views = dash_result.get("views") if isinstance(dash_result.get("views"), Mapping) else {}
    st = views.get("sales_trends") if isinstance(views.get("sales_trends"), Mapping) else {}
    rows = st.get("rows") if isinstance(st.get("rows"), list) else []

    out_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        out_rows.append({
            "quarter": str(row.get("quarter")) if row.get("quarter") is not None else None,
            "start": str(row.get("start")) if row.get("start") is not None else None,
            "end": str(row.get("end")) if row.get("end") is not None else None,
            "quarter_to_date": bool(row.get("quarter_to_date", False)),
            "won_count": _int_or_none(row.get("won_count")),
            "won_amount": _dec(row.get("won_amount")),
            "average_deal_size": _dec(row.get("average_deal_size")),
            "median_deal_size": _dec(row.get("median_deal_size")),
            "median_cycle_days": _dec(row.get("median_cycle_days")),
            "deal_ids": _clean_ids(row.get("deal_ids")),
        })
    return _envelope(BASE_DATASET_SCHEMAS["base:sales_trends"], out_rows)


def _project_where_we_win(dash_result: Mapping[str, Any]) -> dict[str, Any]:
    views = dash_result.get("views") if isinstance(dash_result.get("views"), Mapping) else {}
    www = views.get("where_we_win") if isinstance(views.get("where_we_win"), Mapping) else {}
    rows = www.get("rows") if isinstance(www.get("rows"), list) else []

    out_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        out_rows.append({
            "dimension": str(row.get("dimension")) if row.get("dimension") is not None else None,
            "value": str(row.get("value")) if row.get("value") is not None else None,
            "closed_count": _int_or_none(row.get("closed_count")),
            "won_count": _int_or_none(row.get("won_count")),
            "won_amount": _dec(row.get("won_amount")),
            "win_rate_pct": _dec(row.get("win_rate_pct")),
            "dollar_win_rate_pct": _dec(row.get("dollar_win_rate_pct")),
            "share_of_won_pct": _dec(row.get("share_of_won_pct")),
            "average_deal_size": _dec(row.get("average_deal_size")),
            "median_cycle_days": _dec(row.get("median_cycle_days")),
            "open_amount": _dec(row.get("open_amount")),
            "open_count": _int_or_none(row.get("open_count")),
            "win_rate_delta_pts": _dec(row.get("win_rate_delta_pts")),
            "deal_ids": _clean_ids(row.get("deal_ids")),
        })
    return _envelope(BASE_DATASET_SCHEMAS["base:where_we_win"], out_rows)


_PROJECTORS = {
    "pacing": _project_pacing,
    "pipeline_movement": _project_pipeline_movement,
    "coverage": _project_coverage,
    "sales_trends": _project_sales_trends,
    "where_we_win": _project_where_we_win,
}


def project_base_datasets(
    dash_result: Mapping[str, Any],
    metrics: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Project canonical Revenue Pulse engine outputs into Tier-1 `base:<metric>` datasets.

    Args:
        dash_result: The `result` dictionary returned by `revenue_dashboard.build(...)`.
        metrics: Optional iterable of metric names (e.g. `["pacing", "coverage"]`) or
            `base:<metric>` dataset IDs. Defaults to all 5 official metrics present in
            `dash_result["views"]` (or all 5 if none specified).

    Returns:
        Mapping of `"base:<metric>" -> dataset_envelope` preserving pure-Decimal math
        and full HubSpot `deal_ids` lineage.
    """
    if not isinstance(dash_result, Mapping):
        raise ValueError("dash_result must be a mapping")

    if metrics is None:
        selected = list(BASE_DATASET_METRICS)
    else:
        selected = []
        seen: set[str] = set()
        for raw_m in metrics:
            if not isinstance(raw_m, str):
                raise ValueError(f"Unsupported base dataset metric {raw_m!r}")
            m = raw_m.removeprefix("base:").strip()
            if m not in _PROJECTORS:
                raise ValueError(
                    f"Unknown base dataset metric {raw_m!r}; allowed: {', '.join(BASE_DATASET_METRICS)}"
                )
            if m not in seen:
                seen.add(m)
                selected.append(m)

    out: dict[str, dict[str, Any]] = {}
    for metric in selected:
        out[f"base:{metric}"] = _PROJECTORS[metric](dash_result)
    return out


_TABLE_PROMOTION_COLUMNS: dict[str, list[dict[str, Any]]] = {
    "pacing": [
        {"field": "day", "label": "Day", "format": "integer", "align": "right"},
        {"field": "date", "label": "Date", "format": "date"},
        {"field": "bookings", "label": "Bookings", "format": "compactMoney", "align": "right"},
        {"field": "won_count", "label": "Wins", "format": "count", "align": "right"},
        {"field": "prior_quarter_bookings", "label": "Prior Qtr", "format": "compactMoney", "align": "right"},
        {"field": "plan_target", "label": "Plan", "format": "compactMoney", "align": "right"},
    ],
    "pipeline_movement": [
        {"field": "label", "label": "Bucket"},
        {"field": "signed_amount", "label": "Impact", "format": "compactSignedMoney", "align": "right"},
        {"field": "count", "label": "Deals", "format": "count", "align": "right"},
        {"field": "running_end", "label": "Running Open", "format": "compactMoney", "align": "right"},
    ],
    "coverage": [
        {"field": "name", "label": "Rep"},
        {"field": "quota", "label": "Goal", "format": "compactMoney", "align": "right"},
        {"field": "closed_won_to_date", "label": "Won", "format": "compactMoney", "align": "right"},
        {"field": "open_pipeline", "label": "Open Pipeline", "format": "compactMoney", "align": "right"},
        {"field": "coverage", "label": "Coverage", "format": "multiple", "align": "right"},
        {"field": "implied_attainment_pct", "label": "Implied", "format": "pct", "align": "right"},
    ],
    "sales_trends": [
        {"field": "quarter", "label": "Quarter"},
        {"field": "won_count", "label": "Wins", "format": "count", "align": "right"},
        {"field": "won_amount", "label": "Won", "format": "compactMoney", "align": "right"},
        {"field": "average_deal_size", "label": "Avg Deal", "format": "compactMoney", "align": "right"},
        {"field": "median_deal_size", "label": "Median Deal", "format": "compactMoney", "align": "right"},
        {"field": "median_cycle_days", "label": "Median Cycle", "format": "days", "align": "right"},
    ],
    "where_we_win": [
        {"field": "dimension", "label": "Dimension"},
        {"field": "value", "label": "Segment"},
        {"field": "closed_count", "label": "Closed", "format": "count", "align": "right"},
        {"field": "won_count", "label": "Won", "format": "count", "align": "right"},
        {"field": "win_rate_pct", "label": "Win Rate", "format": "pct", "align": "right"},
        {"field": "won_amount", "label": "Won $", "format": "compactMoney", "align": "right"},
        {"field": "open_amount", "label": "Open $", "format": "compactMoney", "align": "right"},
    ],
}

_KIND_PROMOTION_PRESETS: dict[str, dict[str, dict[str, Any]]] = {
    "pacing": {
        "bar": {
            "kind": "bar",
            "x": "day",
            "y": "bookings",
            "format": "compactMoney",
            "tooltip_cols": ["won_count", "prior_quarter_bookings"],
            "deal_ids_col": "deal_ids",
        },
        "line": {
            "kind": "line",
            "x": "day",
            "y": "bookings",
            "benchmark_col": "prior_quarter_bookings",
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
        "area": deepcopy(BASE_DATASET_SCHEMAS["base:pacing"]["default_promotion"]),
        "combo": {
            "kind": "combo",
            "x": "day",
            "bar_y": "bookings",
            "line_y": "prior_quarter_bookings",
            "y_label": "Bookings",
            "y2_label": "Prior Qtr",
            "tooltip_cols": ["won_count"],
            "deal_ids_col": "deal_ids",
        },
        "scatter": {
            "kind": "scatter",
            "x": "day",
            "y": "bookings",
            "tooltip_cols": ["won_count", "prior_quarter_bookings"],
            "deal_ids_col": "deal_ids",
        },
        "dumbbell": {
            "kind": "dumbbell",
            "category_col": "date",
            "start_col": "prior_quarter_bookings",
            "end_col": "bookings",
            "start_label": "Prior Qtr",
            "end_label": "Current",
            "format": "compactMoney",
            "deal_ids_col": "deal_ids",
        },
    },
    "pipeline_movement": {
        "waterfall": deepcopy(BASE_DATASET_SCHEMAS["base:pipeline_movement"]["default_promotion"]),
        "bar": {
            "kind": "bar",
            "x": "label",
            "y": "signed_amount",
            "format": "compactMoney",
            "tooltip_cols": ["count"],
            "deal_ids_col": "deal_ids",
        },
        "line": {
            "kind": "line",
            "x": "label",
            "y": "running_end",
            "format": "compactMoney",
            "tooltip_cols": ["signed_amount", "count"],
            "deal_ids_col": "deal_ids",
        },
        "area": {
            "kind": "area",
            "x": "label",
            "y": "running_end",
            "format": "compactMoney",
            "tooltip_cols": ["signed_amount", "count"],
            "deal_ids_col": "deal_ids",
        },
        "combo": {
            "kind": "combo",
            "x": "label",
            "bar_y": "signed_amount",
            "line_y": "running_end",
            "y_label": "Movement",
            "y2_label": "Running Open",
            "tooltip_cols": ["count"],
            "deal_ids_col": "deal_ids",
        },
    },
    "coverage": {
        "bar": deepcopy(BASE_DATASET_SCHEMAS["base:coverage"]["default_promotion"]),
        "line": {
            "kind": "line",
            "x": "name",
            "y": "coverage",
            "benchmark_col": "comparison_coverage",
            "format": "multiple",
            "tooltip_cols": ["open_pipeline", "remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
        "area": {
            "kind": "area",
            "x": "name",
            "y": "coverage",
            "benchmark_col": "comparison_coverage",
            "format": "multiple",
            "tooltip_cols": ["open_pipeline", "remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
        "combo": {
            "kind": "combo",
            "x": "name",
            "bar_y": "open_pipeline",
            "line_y": "coverage",
            "y_label": "Open Pipeline",
            "y2_label": "Coverage (x)",
            "tooltip_cols": ["remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
        "scatter": {
            "kind": "scatter",
            "x": "open_pipeline",
            "y": "coverage",
            "label_col": "name",
            "tooltip_cols": ["remaining_quota", "implied_attainment_pct"],
            "deal_ids_col": "deal_ids",
        },
        "dumbbell": {
            "kind": "dumbbell",
            "category_col": "name",
            "start_col": "comparison_coverage",
            "end_col": "coverage",
            "start_label": "Prior",
            "end_label": "Current",
            "format": "multiple",
            "tooltip_cols": ["open_pipeline", "remaining_quota"],
            "deal_ids_col": "deal_ids",
        },
    },
    "sales_trends": {
        "combo": deepcopy(BASE_DATASET_SCHEMAS["base:sales_trends"]["default_promotion"]),
        "bar": {
            "kind": "bar",
            "x": "quarter",
            "y": "won_amount",
            "format": "compactMoney",
            "tooltip_cols": ["won_count", "average_deal_size"],
            "deal_ids_col": "deal_ids",
        },
        "line": {
            "kind": "line",
            "x": "quarter",
            "y": "average_deal_size",
            "format": "compactMoney",
            "tooltip_cols": ["won_count", "median_cycle_days"],
            "deal_ids_col": "deal_ids",
        },
        "area": {
            "kind": "area",
            "x": "quarter",
            "y": "won_amount",
            "format": "compactMoney",
            "tooltip_cols": ["won_count", "average_deal_size"],
            "deal_ids_col": "deal_ids",
        },
        "scatter": {
            "kind": "scatter",
            "x": "median_cycle_days",
            "y": "average_deal_size",
            "size_col": "won_count",
            "label_col": "quarter",
            "tooltip_cols": ["won_amount"],
            "deal_ids_col": "deal_ids",
        },
    },
    "where_we_win": {
        "bar": deepcopy(BASE_DATASET_SCHEMAS["base:where_we_win"]["default_promotion"]),
        "line": {
            "kind": "line",
            "x": "value",
            "y": "win_rate_pct",
            "format": "pct",
            "tooltip_cols": ["won_count", "closed_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
        "area": {
            "kind": "area",
            "x": "value",
            "y": "win_rate_pct",
            "format": "pct",
            "tooltip_cols": ["won_count", "closed_count", "won_amount"],
            "deal_ids_col": "deal_ids",
        },
        "combo": {
            "kind": "combo",
            "x": "value",
            "bar_y": "won_amount",
            "line_y": "win_rate_pct",
            "y_label": "Won Amount",
            "y2_label": "Win Rate %",
            "tooltip_cols": ["won_count", "closed_count"],
            "deal_ids_col": "deal_ids",
        },
        "heatmap": {
            "kind": "heatmap",
            "x": "dimension",
            "y": "value",
            "value_col": "win_rate_pct",
            "count_col": "closed_count",
            "format": "pct",
            "deal_ids_col": "deal_ids",
        },
        "scatter": {
            "kind": "scatter",
            "x": "average_deal_size",
            "y": "win_rate_pct",
            "size_col": "won_amount",
            "color_col": "dimension",
            "label_col": "value",
            "tooltip_cols": ["won_count", "closed_count"],
            "deal_ids_col": "deal_ids",
        },
    },
}

_PRESERVED_BLOCK_META_KEYS: tuple[str, ...] = (
    "span",
    "title",
    "subtitle",
    "collapsible",
    "default_collapsed",
    "hidden",
    "density",
    "filter_by",
    "cross_filter",
    "min_sample",
)


def promote_native_card_block(
    block: Mapping[str, Any],
    target_kind: str | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Promote a `native_card` block into a Tier-1 declarative block bound to `base:<metric>`.

    Preserves block id, span, title, layout flags, and HubSpot `deal_ids` lineage while
    dropping `native_card`-only keys (`card`, `metric`).
    """
    if not isinstance(block, Mapping):
        raise ValueError("block must be a mapping")
    bkind = block.get("kind")
    if bkind != "native_card":
        raise ValueError(f"promote_native_card_block requires kind='native_card' (got {bkind!r})")

    metric = block.get("metric")
    if not metric and isinstance(block.get("card"), str) and block["card"].startswith("sales_analytics:"):
        metric = block["card"].split(":", 1)[1]
    if not isinstance(metric, str) or metric not in BASE_DATASET_TITLES:
        raise ValueError(
            f"Unknown native_card metric {metric!r}; allowed: {', '.join(BASE_DATASET_METRICS)}"
        )

    ds_id = f"base:{metric}"
    default_promo = BASE_DATASET_SCHEMAS[ds_id]["default_promotion"]
    eff_kind = target_kind.strip() if isinstance(target_kind, str) and target_kind.strip() else str(default_promo["kind"])

    if eff_kind == "table":
        preset: dict[str, Any] = {
            "kind": "table",
            "columns": deepcopy(_TABLE_PROMOTION_COLUMNS[metric]),
            "deal_ids_col": "deal_ids",
        }
    elif eff_kind in _KIND_PROMOTION_PRESETS[metric]:
        preset = deepcopy(_KIND_PROMOTION_PRESETS[metric][eff_kind])
    elif eff_kind == default_promo["kind"]:
        preset = deepcopy(default_promo)
    else:
        raise ValueError(
            f"Unsupported target_kind {eff_kind!r} for native_card '{metric}'; "
            f"supported: {', '.join(sorted({*_KIND_PROMOTION_PRESETS[metric].keys(), 'table'}))}"
        )

    promoted: dict[str, Any] = {
        "id": str(block.get("id") or metric),
        "kind": preset["kind"],
        "span": block["span"] if block.get("span") is not None else 12,
        "title": block["title"] if block.get("title") is not None else BASE_DATASET_TITLES[metric],
        "dataset": ds_id,
    }
    for k in _PRESERVED_BLOCK_META_KEYS:
        if k in {"span", "title"}:
            continue
        if k in block and block[k] is not None:
            promoted[k] = deepcopy(block[k])

    # Preserve explicit display setting when promoting to a chart (not table).
    if preset["kind"] != "table" and block.get("display") is not None:
        promoted["display"] = block["display"]

    for k, v in preset.items():
        if k == "kind":
            continue
        promoted[k] = deepcopy(v)

    if overrides is not None:
        if not isinstance(overrides, Mapping):
            raise ValueError("overrides must be a mapping")
        for k, v in overrides.items():
            if k in {"id", "card", "metric"}:
                continue
            if k == "dataset":
                if isinstance(v, str) and v.strip():
                    promoted["dataset"] = v.strip()
                continue
            if v is None:
                promoted.pop(k, None)
            else:
                promoted[k] = deepcopy(v)

    return promoted
