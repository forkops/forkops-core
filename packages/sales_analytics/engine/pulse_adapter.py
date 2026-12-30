"""Database-backed Revenue Pulse adapter over ForkOps Core v1 (0001_core_v1.sql).

Reads exclusively from canonical Core v1 tables via `Reader` (zero `public.quotas`,
zero Google Sheets OAuth, zero HubSpot writes) and delegates 100% of numerical
computation to the pure `Decimal` engines in `packages.sales_analytics.engine`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from forkops_core.db.reader import QueryError, Reader
from forkops_core.packages.engine_helpers import (
    _apply_dimension_segment_mapping,
    _pipeline_match_priority,
    load_effective_goals_bundle,
    load_engine_custom_fields,
    load_engine_rulebook,
    load_engine_semantic_profile,
)
from forkops_core.packages.pulse_config import (
    merge_definition_settings,
    resolve_revenue_pulse_config,
)
from forkops_core.packages.semantic_profile import (
    DEFAULT_CLOSE_DATE_FIELD,
    DEFAULT_REVENUE_FIELD,
    evaluate_shared_rules_on_deals,
    extract_deal_close_date,
    extract_deal_revenue_amount,
    resolve_rulebook_inheritance,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    canonicalize_timezone,
    local_date,
    next_quarter,
    period_bounds,
    period_label,
    resolve_zone,
    shift_period,
    use_workspace_timezone,
    validate_fy_start_month,
)

from . import compute as rp_compute
from . import coverage as rp_coverage
from . import forward_coverage as rp_forward
from . import historical_pacing as rp_hist_pacing
from . import history as rp_history
from . import movement as rp_movement
from . import pacing as rp_pacing
from . import sample_goals as rp_sample_goals
from .coverage_models import TABLE_COLUMNS

CITATION = "sales_analytics@v1"
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def load_package_config() -> dict[str, Any]:
    cfg_path = _PACKAGE_ROOT / "config.yaml"
    if not cfg_path.is_file():
        return {}
    return dict(yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {})


def load_package_context() -> dict[str, Any]:
    ctx_path = _PACKAGE_ROOT / "context.yaml"
    if not ctx_path.is_file():
        return {}
    return dict(yaml.safe_load(ctx_path.read_text(encoding="utf-8")) or {})


def _workspace_calendar(reader: Reader) -> tuple[str, int]:
    ws = reader.workspace() or {}
    prof = reader.semantic_profile() or {}
    tz_name = canonicalize_timezone(ws.get("timezone"))
    fy_month = validate_fy_start_month(prof.get("fiscal_year_start_month"))
    return tz_name, fy_month


def parse_as_of(value: str | date | datetime | None, *, tz_name: str = "America/Chicago") -> date | datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=resolve_zone(tz_name))
    if isinstance(value, date):
        return value
    try:
        if "T" in value:
            stamp = datetime.fromisoformat(value)
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=resolve_zone(tz_name))
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise QueryError("as_of must be an ISO date or datetime") from None


def select_snapshot(
    snaps: list[dict[str, Any]],
    as_of: str | date | datetime | None = None,
    *,
    tz_name: str = "America/Chicago",
) -> dict[str, Any]:
    parsed = parse_as_of(as_of, tz_name=tz_name)
    eligible = list(snaps)
    if isinstance(parsed, datetime):
        eligible = [s for s in snaps if s["taken_at"] <= parsed]
    elif parsed is not None:
        eligible = [s for s in snaps if local_date(s["taken_at"], timezone_name=tz_name) == parsed]
    if not eligible:
        raise QueryError("No snapshot for the requested date; sync or seed demo history first")
    return max(
        eligible,
        key=lambda s: (
            local_date(s["taken_at"], timezone_name=tz_name),
            not bool(s["is_demo"]),
            s["taken_at"],
        ),
    )


def snapshot_meta(snap: Mapping[str, Any], *, tz_name: str = "America/Chicago") -> dict[str, Any]:
    tz = resolve_zone(tz_name)
    return {
        "snapshot_id": str(snap["snapshot_id"]),
        "taken_at": snap["taken_at"].astimezone(tz).isoformat(),
        "is_demo": bool(snap["is_demo"]),
        "label": snap.get("label"),
    }


def _snapshot_deals(reader: Reader, snapshot_id: Any) -> list[dict[str, Any]]:
    """Read snapshot_deals and carry over is_fixture/is_seed tags from live deals."""
    live_flags = {
        str(d["hubspot_id"]): (bool(d.get("is_fixture")), bool(d.get("is_seed")))
        for d in reader.rows("deals")
        if d.get("hubspot_id")
    }
    out: list[dict[str, Any]] = []
    for d in reader.rows("snapshot_deals", snapshot_id):
        row = dict(d)
        is_fix, is_seed = live_flags.get(str(row.get("hubspot_id") or ""), (False, False))
        row.setdefault("is_fixture", is_fix)
        row.setdefault("is_seed", is_seed)
        out.append(row)
    return out


def _is_demo_reader(reader: Reader) -> bool:
    if bool(getattr(getattr(reader, "actor", None), "is_demo", False)):
        return True
    ws = reader.workspace() if hasattr(reader, "workspace") else None
    meta = (ws or {}).get("metadata") if isinstance(ws, Mapping) else None
    return bool(isinstance(meta, Mapping) and meta.get("demo"))


def _resolve_selected_and_default_pipeline(
    reader: Reader,
    deals: list[dict[str, Any]],
    *,
    config: Mapping[str, Any] | None = None,
) -> tuple[str, str, str]:
    state = reader.sync_state_map()
    prof = reader.semantic_profile() or {}
    default_pid = (
        str(
            prof.get("default_pipeline_id")
            or state.get("hubspot.pipeline_id")
            or (deals[0].get("pipeline_id") if deals else "")
            or "default"
        ).strip()
        or "default"
    )
    scope_pid = str((getattr(reader, "row_scope", {}) or {}).get("pipeline_id") or "").strip()
    cfg_pid = str((config or {}).get("pipeline") or "").strip() if isinstance(config, Mapping) else ""
    selected_pid = scope_pid or cfg_pid or default_pid
    pipe_label = ""
    for st in reader.rows("pipeline_stages"):
        if str(st.get("pipeline_id") or "") == selected_pid and st.get("pipeline_label"):
            pipe_label = str(st["pipeline_label"])
            break
    if not pipe_label:
        pipe_label = "FairHarbor Sales" if _is_demo_reader(reader) else (selected_pid or "Default Pipeline")
    return selected_pid, default_pid, pipe_label


def _resolve_pipeline_info(reader: Reader, deals: list[dict[str, Any]]) -> tuple[str, str]:
    selected_pid, _, pipe_label = _resolve_selected_and_default_pipeline(reader, deals)
    return selected_pid, pipe_label


def _filter_deals_for_pipeline(
    deals: list[dict[str, Any]],
    *,
    selected_pipeline: str,
    default_pipeline: str,
) -> list[dict[str, Any]]:
    is_default = selected_pipeline == default_pipeline
    out: list[dict[str, Any]] = []
    for d in deals:
        raw_pid = str(d.get("pipeline_id") or "").strip()
        if raw_pid:
            if raw_pid == selected_pipeline:
                out.append(d)
        elif is_default:
            out.append(d)
    return out


def _is_latest_as_of_day(
    snaps: list[dict[str, Any]],
    target_day: date,
    *,
    tz_name: str,
) -> bool:
    if not snaps:
        return True
    latest_day = max(local_date(s["taken_at"], timezone_name=tz_name) for s in snaps)
    return target_day >= latest_day


def _extract_scope_owners(reader: Reader) -> set[str] | None:
    raw_scope = getattr(reader, "row_scope", None)
    if not isinstance(raw_scope, Mapping):
        return None
    raw_multi = raw_scope.get("owner_emails")
    if raw_multi is not None:
        return {str(e).strip().lower() for e in raw_multi if str(e).strip()}
    single = str(raw_scope.get("owner_email") or "").strip().lower()
    if single:
        return {single}
    return None


def _snapshot_goals_for_period(
    reader: Reader,
    snapshot_id: Any,
    *,
    period: str,
    metric: str = "closed_won",
    pipeline_id: str,
    default_pipeline_id: str,
    allow_demo_full: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Load point-in-time `snapshot_goal_rows` for `period` with strict pipeline isolation & visibility."""
    raw_rows = reader.rows("snapshot_goal_rows", snapshot_id)
    actor_role = str(getattr(reader, "actor_role", "owner") or "owner").lower()
    actor_email = (getattr(reader, "actor_email", None) or "").strip().lower()
    scope_owners = _extract_scope_owners(reader)
    demo_full = bool(allow_demo_full and _is_demo_reader(reader) and scope_owners is None)
    is_default_selected = pipeline_id == default_pipeline_id

    rep_best: dict[str, tuple[int, dict[str, Any]]] = {}
    team_best: tuple[int, dict[str, Any]] | None = None

    for row in raw_rows:
        if str(row.get("period") or "").strip() != period or str(row.get("metric") or "closed_won").strip().lower() != metric:
            continue
        prio = _pipeline_match_priority(
            row.get("pipeline_id"),
            target_pid=pipeline_id,
            is_default_selected=is_default_selected,
        )
        if prio == 0:
            continue
        dim_type = str(row.get("dimension_type") or "").strip().lower()
        amt = Decimal(str(row["amount"]))
        src = str(row.get("source") or "runtime")
        if dim_type == "rep":
            rep_email = str(row.get("dimension_value") or "").strip().lower()
            if not rep_email:
                continue
            if scope_owners is not None:
                if rep_email not in scope_owners:
                    continue
            elif not demo_full and actor_role != "owner":
                if not actor_email or rep_email != actor_email:
                    continue
            prev = rep_best.get(rep_email)
            if prev is None or prio > prev[0]:
                rep_best[rep_email] = (
                    prio,
                    {
                        "rep_email": rep_email,
                        "quarter": period,
                        "amount": amt,
                        "source": src,
                    },
                )
        elif dim_type == "team":
            if scope_owners is not None:
                continue
            if team_best is None or prio > team_best[0]:
                team_best = (
                    prio,
                    {
                        "period": period,
                        "amount": amt,
                        "source": src,
                    },
                )

    rep_quotas = [entry for _, entry in sorted(rep_best.values(), key=lambda pair: pair[1]["rep_email"])]
    return rep_quotas, (team_best[1] if team_best is not None else None)


def _resolve_period_goals_for_pulse(
    reader: Reader,
    *,
    period: str,
    snapshot_id: Any | None,
    is_latest_as_of: bool,
    pipeline_id: str,
    default_pipeline_id: str,
    fy_start_month: int,
    metric: str = "closed_won",
    allow_demo_full: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Resolve live effective goals on current/latest `as_of`, or frozen `snapshot_goal_rows` historically."""
    if is_latest_as_of or snapshot_id is None:
        bundle = load_effective_goals_bundle(
            reader,
            period=period,
            metric=metric,
            pipeline_id=pipeline_id,
            default_pipeline_id=default_pipeline_id,
            fy_start_month=fy_start_month,
            allow_demo_full=allow_demo_full,
        )
        if bundle["has_live_goal_store_rows"] or snapshot_id is None:
            rep_quotas = [
                {
                    "rep_email": em,
                    "quarter": period,
                    "amount": amt,
                    "source": bundle["rep_sources"].get(em, "runtime"),
                }
                for em, amt in sorted(bundle["rep_quotas"].items())
            ]
            team_goal = (
                {
                    "period": period,
                    "amount": bundle["team_goal"],
                    "source": bundle["team_source"] or "runtime",
                }
                if bundle["team_goal"] is not None
                else None
            )
            return rep_quotas, team_goal
    return _snapshot_goals_for_period(
        reader,
        snapshot_id,
        period=period,
        metric=metric,
        pipeline_id=pipeline_id,
        default_pipeline_id=default_pipeline_id,
        allow_demo_full=allow_demo_full,
    )


def _snapshot_rep_quotas(
    reader: Reader,
    snapshot_id: Any,
    *,
    metric: str = "closed_won",
    allow_demo_full: bool = False,
) -> list[dict[str, Any]]:
    """Map canonical `snapshot_goal_rows` (dimension_type='rep') into pacing/coverage quota rows."""
    raw_rows = reader.rows("snapshot_goal_rows", snapshot_id)
    actor_role = str(getattr(reader, "actor_role", "owner") or "owner").lower()
    actor_email = (getattr(reader, "actor_email", None) or "").strip().lower()
    scope_owners = _extract_scope_owners(reader)
    demo_full = bool(allow_demo_full and _is_demo_reader(reader) and scope_owners is None)

    out: list[dict[str, Any]] = []
    for row in raw_rows:
        if row.get("dimension_type") != "rep" or row.get("metric") != metric:
            continue
        rep_email = str(row.get("dimension_value") or "").strip().lower()
        if not rep_email:
            continue
        # Enforce Member Quota Visibility identically to forkops_query.v_goals
        if scope_owners is not None:
            if rep_email not in scope_owners:
                continue
        elif not demo_full and actor_role != "owner":
            if not actor_email or rep_email != actor_email:
                continue
        out.append({
            "rep_email": rep_email,
            "quarter": row["period"],
            "amount": Decimal(str(row["amount"])),
            "source": row.get("source") or "runtime",
        })
    return out


def _snapshot_team_goal(
    reader: Reader,
    snapshot_id: Any | None,
    period: str,
    *,
    metric: str = "closed_won",
) -> dict[str, Any] | None:
    """Resolve explicit team goal for `period` from snapshot_goal_rows or active goal_version_rows."""
    rows = reader.rows("snapshot_goal_rows", snapshot_id) if snapshot_id is not None else []
    for row in rows:
        if row.get("dimension_type") == "team" and row.get("period") == period and row.get("metric") == metric:
            return {
                "period": period,
                "amount": Decimal(str(row["amount"])),
                "source": row.get("source") or "runtime",
            }
    active = reader.rows("goal_active")
    if active:
        active_ids = {(g["version_id"], g["row_id"]) for g in active}
        for row in reader.rows("goal_version_rows"):
            if (
                (row.get("version_id"), row.get("row_id")) in active_ids
                and row.get("dimension_type") == "team"
                and row.get("period") == period
                and row.get("metric") == metric
            ):
                return {
                    "period": period,
                    "amount": Decimal(str(row["amount"])),
                    "source": row.get("source") or "runtime",
                }
    return None


def _active_rep_quotas(
    reader: Reader,
    *,
    metric: str = "closed_won",
    allow_demo_full: bool = False,
) -> list[dict[str, Any]]:
    """Fallback to active goal_version_rows when no snapshot_goal_rows exist (e.g. live mirror)."""
    active = reader.rows("goal_active")
    if not active:
        return []
    active_ids = {(g["version_id"], g["row_id"]) for g in active}
    actor_role = str(getattr(reader, "actor_role", "owner") or "owner").lower()
    actor_email = (getattr(reader, "actor_email", None) or "").strip().lower()
    scope_owners = _extract_scope_owners(reader)
    demo_full = bool(allow_demo_full and _is_demo_reader(reader) and scope_owners is None)

    out: list[dict[str, Any]] = []
    for row in reader.rows("goal_version_rows"):
        if (row.get("version_id"), row.get("row_id")) not in active_ids:
            continue
        if row.get("dimension_type") != "rep" or row.get("metric") != metric:
            continue
        rep_email = str(row.get("dimension_value") or "").strip().lower()
        if not rep_email:
            continue
        if scope_owners is not None:
            if rep_email not in scope_owners:
                continue
        elif not demo_full and actor_role != "owner":
            if not actor_email or rep_email != actor_email:
                continue
        out.append({
            "rep_email": rep_email,
            "quarter": row["period"],
            "amount": Decimal(str(row["amount"])),
            "source": row.get("source") or "runtime",
        })
    return out


def _freshness(reader: Reader) -> dict[str, Any]:
    state = reader.sync_state_map()
    tz_name, _ = _workspace_calendar(reader)
    is_demo = _is_demo_reader(reader)
    hs_raw = state.get("hubspot.last_poll_at")
    result: dict[str, Any] = {
        "hubspot_last_poll_at": hs_raw,
        "goals_last_updated_at": state.get("goals.last_updated_at"),
        "timezone": tz_name,
    }
    forced_stale = str(state.get("stale") or "").strip().lower() == "true"
    if forced_stale:
        result["stale"] = True
    elif is_demo:
        result["stale"] = False
    else:
        try:
            if not hs_raw:
                result["stale"] = False
            else:
                stamp = datetime.fromisoformat(hs_raw)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=UTC)
                now = datetime.now(UTC)
                raw_next = state.get("hubspot.next_sync_at")
                if raw_next:
                    nxt = datetime.fromisoformat(raw_next)
                    if nxt.tzinfo is not None:
                        result["stale"] = now > nxt.astimezone(UTC) + timedelta(minutes=15)
                    else:
                        result["stale"] = stamp > now or (now - stamp > timedelta(hours=24))
                else:
                    result["stale"] = stamp > now or (now - stamp > timedelta(hours=24))
        except (TypeError, ValueError):
            result["stale"] = True
    return result


def _resolve_rep(rep: str, rows: list[dict[str, Any]]) -> str:
    key = rep.strip().lower()
    if key == "team":
        return "team"
    exact = [r["rep"] for r in rows if r["scope"] == "rep" and r["rep"].lower() == key]
    if exact:
        return exact[0]
    for first_only in (False, True):
        matched = {
            r["rep"]
            for r in rows
            if r["scope"] == "rep"
            and r.get("name")
            and (r["name"].split()[0] if first_only else r["name"]).lower() == key
        }
        if len(matched) == 1:
            return matched.pop()
        if len(matched) > 1:
            raise QueryError("Ambiguous rep name; use the exact owner email")
    raise QueryError("Unknown rep; use an owner email, unique name, or team")


def _membership(rows: list[dict[str, Any]], scope: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    members = [
        {"name": r["name"], "email": r["rep"]}
        for r in rows
        if r["scope"] == "rep"
        and r["status"] == "ok"
        and (scope == "all" or r["rep"] in rp_pacing.FIXTURE_TEAM)
    ]
    emails = {m["email"] for m in members}
    excluded = [
        {
            "email": r["rep"],
            "name": r["name"],
            "reason": r["reason"] or "Not a fixture team member",
        }
        for r in rows
        if r["scope"] == "rep" and r["rep"] not in emails
    ]
    team = next(r for r in rows if r["scope"] == "team")
    goal_basis = team.get("goal_basis") or ("matched_rep_sum" if members else "missing")
    reason = (
        "Explicit team target"
        if goal_basis == "explicit_team"
        else "Sum matched quota rows" + (" for Maya, Sam and Jo only" if scope == "fixture" else "")
    )
    return (
        {
            "members": members,
            "quota_total": team["quota"],
            "closed_won": team["closed_won"],
            "goal_basis": goal_basis,
            "rep_quota_sum": team.get("rep_quota_sum"),
            "buffer_amount": team.get("buffer_amount"),
            "buffer_pct": team.get("buffer_pct"),
            "reason": reason,
        },
        excluded,
    )


def _goal_changes(
    reader: Reader,
    snap: Mapping[str, Any],
    snaps: list[dict[str, Any]],
    quarter: str,
    *,
    tz_name: str = "America/Chicago",
    pipeline_id: str = "default",
    default_pipeline_id: str = "default",
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    is_latest_as_of: bool = False,
    allow_demo_full: bool = False,
) -> list[dict[str, Any]]:
    snap_day = local_date(snap["taken_at"], timezone_name=tz_name)
    earlier = [s for s in snaps if local_date(s["taken_at"], timezone_name=tz_name) < snap_day]
    if not earlier:
        return []
    previous = select_snapshot(earlier, tz_name=tz_name)

    prev_quotas, _ = _snapshot_goals_for_period(
        reader,
        previous["snapshot_id"],
        period=quarter,
        pipeline_id=pipeline_id,
        default_pipeline_id=default_pipeline_id,
        allow_demo_full=allow_demo_full,
    )
    cur_quotas, _ = _resolve_period_goals_for_pulse(
        reader,
        period=quarter,
        snapshot_id=snap["snapshot_id"],
        is_latest_as_of=is_latest_as_of,
        pipeline_id=pipeline_id,
        default_pipeline_id=default_pipeline_id,
        fy_start_month=fy_start_month,
        allow_demo_full=allow_demo_full,
    )
    before = {q["rep_email"]: q["amount"] for q in prev_quotas if q["quarter"] == quarter}
    after = {q["rep_email"]: q["amount"] for q in cur_quotas if q["quarter"] == quarter}
    changes: list[dict[str, Any]] = []
    for email in sorted(before.keys() | after.keys()):
        if before.get(email) != after.get(email):
            changes.append({
                "rep_email": email,
                "quarter": quarter,
                "old_amount": before.get(email),
                "new_amount": after.get(email),
                "since_snapshot_id": str(previous["snapshot_id"]),
                "since_taken_at": snapshot_meta(previous, tz_name=tz_name)["taken_at"],
            })
    return changes


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def run_quota_pacing(
    reader: Reader,
    *,
    quarter: str = "FY27 Q4",
    rep: str | None = None,
    scope: str = "all",
    as_of: str | date | datetime | None = None,
    allow_demo_full: bool = False,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute exact Decimal quota pacing from stored snapshots and live/frozen canonical goals."""
    if scope not in {"all", "fixture"}:
        raise QueryError("scope must be 'all' or 'fixture'")
    dataset = "full" if scope == "all" else "fixture"
    tz_name, fy_month = _workspace_calendar(reader)
    # Validate quarter format
    try:
        period_bounds(quarter, fy_start_month=fy_month)
    except ValueError as exc:
        raise QueryError(str(exc)) from None

    with use_workspace_timezone(tz_name):
        snaps = reader.rows("snapshots")
        snap = select_snapshot(snaps, as_of, tz_name=tz_name)
        raw_deals = _snapshot_deals(reader, snap["snapshot_id"])
        selected_pid, default_pid, _ = _resolve_selected_and_default_pipeline(reader, raw_deals, config=config)
        deals = _filter_deals_for_pipeline(raw_deals, selected_pipeline=selected_pid, default_pipeline=default_pid)
        snap_day = local_date(snap["taken_at"], timezone_name=tz_name)
        is_latest = (as_of is None) or _is_latest_as_of_day(snaps, snap_day, tz_name=tz_name)
        quotas, team_goal_obj = _resolve_period_goals_for_pulse(
            reader,
            period=quarter,
            snapshot_id=snap["snapshot_id"],
            is_latest_as_of=is_latest,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            fy_start_month=fy_month,
            allow_demo_full=allow_demo_full,
        )
        reps = reader.rows("reps")

        computed = rp_pacing.compute_quarter(
            deals=deals,
            quotas=quotas,
            reps=reps,
            quarter=quarter,
            as_of=snap["taken_at"],
            dataset=dataset,
            fy_start_month=fy_month,
            team_goal=(team_goal_obj["amount"] if team_goal_obj else None),
            tz_name=tz_name,
        )
        rows: list[dict[str, Any]] = []
        for r in computed:
            row_entry: dict[str, Any] = {
                "rep": r["result_key"],
                "name": r["name"],
                "scope": r["scope"],
                "closed_won": r["closed_won"],
                "quota": r["quota"],
                "attainment": r["attainment"],
                "attainment_pct": rp_pacing.pct(r["attainment"]),
                "pace": r["pace"],
                "pace_pct": rp_pacing.pct(r["pace"]),
                "elapsed_fraction": r["elapsed_fraction"],
                "status": r["status"],
                "reason": r["reason"],
                "citation": CITATION,
            }
            if r["scope"] == "team":
                row_entry["goal_basis"] = r.get("goal_basis")
                row_entry["rep_quota_sum"] = r.get("rep_quota_sum")
                row_entry["buffer_amount"] = r.get("buffer_amount")
                row_entry["buffer_pct"] = r.get("buffer_pct")
            rows.append(row_entry)
        rows.sort(key=lambda r: (r["scope"] == "team", r["rep"]))
        team, non_team = _membership(rows, scope)
        if rep is not None:
            key = _resolve_rep(rep, rows)
            rows = [r for r in rows if r["rep"] == key]

        changes = _goal_changes(
            reader,
            snap,
            snaps,
            quarter,
            tz_name=tz_name,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            fy_start_month=fy_month,
            is_latest_as_of=is_latest,
            allow_demo_full=allow_demo_full,
        )
        return {
            "definition_version": CITATION,
            "citation": CITATION,
            "quarter": quarter,
            "scope": scope,
            "pipeline_id": selected_pid,
            "as_of": snap_day.isoformat(),
            "snapshot": snapshot_meta(snap, tz_name=tz_name),
            "freshness": _freshness(reader),
            "rows": rows,
            "team": team,
            "non_team_reps": non_team,
            "goal_changes": changes,
            "quota_changes": changes,
        }


def run_deal_lineage(
    reader: Reader,
    *,
    rep: str,
    quarter: str = "FY27 Q4",
    as_of: str | date | datetime | None = None,
    scope: str = "all",
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return exact deal-level lineage summing to closed_won for a rep or team."""
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name):
        pacing = run_quota_pacing(reader, quarter=quarter, rep=rep, scope=scope, as_of=as_of, config=config)
        (row,) = pacing["rows"]
        sid = pacing["snapshot"]["snapshot_id"]
        is_explicit_team = row["rep"] == "team" and pacing["team"].get("goal_basis") == "explicit_team"
        emails = {m["email"] for m in pacing["team"]["members"]} if row["rep"] == "team" else {row["rep"]}
        start, end = period_bounds(quarter, fy_start_month=fy_month)
        state = reader.sync_state_map()
        portal = quote(state.get("hubspot.portal_id", "999000001"), safe="")

        raw_deals = _snapshot_deals(reader, sid)
        selected_pid, default_pid, _ = _resolve_selected_and_default_pipeline(reader, raw_deals, config=config)
        scoped_deals = _filter_deals_for_pipeline(raw_deals, selected_pipeline=selected_pid, default_pipeline=default_pid)

        deals: list[dict[str, Any]] = []
        for d in scoped_deals:
            owner_em = (d.get("owner_email") or "").lower()
            if (
                str(d.get("dealstage") or "").strip().lower() != "closed won"
                or not d.get("closedate")
                or not (start <= local_date(d["closedate"], timezone_name=tz_name) <= end)
                or (scope == "fixture" and not d.get("is_fixture"))
            ):
                continue
            if is_explicit_team:
                if scope == "fixture" and owner_em not in rp_pacing.FIXTURE_TEAM:
                    continue
            elif owner_em not in emails:
                continue
            amt = Decimal(str(d["amount"])) if d.get("amount") is not None else Decimal(0)
            deals.append({
                "hubspot_id": d["hubspot_id"],
                "name": d.get("dealname") or "",
                "amount": amt,
                "closedate": d["closedate"].isoformat(),
                "dealstage": d["dealstage"],
                "owner_email": d.get("owner_email"),
                "url": f"https://app.hubspot.com/contacts/{portal}/record/0-3/{quote(str(d['hubspot_id']), safe='')}",
            })
        deals.sort(key=lambda d: (d["closedate"], d["hubspot_id"]))
        total = sum((d["amount"] for d in deals), Decimal(0))
        if total != row["closed_won"]:
            raise QueryError("Stored pacing and lineage disagree; refresh this workspace snapshot")

        snaps = reader.rows("snapshots")
        snap_day = date.fromisoformat(pacing["as_of"])
        is_latest = (as_of is None) or _is_latest_as_of_day(snaps, snap_day, tz_name=tz_name)
        cur_quotas, cur_team_goal = _resolve_period_goals_for_pulse(
            reader,
            period=quarter,
            snapshot_id=sid,
            is_latest_as_of=is_latest,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            fy_start_month=fy_month,
        )
        quotas = [q for q in cur_quotas if q["quarter"] == quarter and q["rep_email"] in emails]
        quota_info = {
            "amount": row["quota"],
            "source": (
                (cur_team_goal["source"] if cur_team_goal else "sum of matched rep goals")
                if row["rep"] == "team"
                else (quotas[0]["source"] if quotas else None)
            ),
            "observed_at": pacing["snapshot"]["taken_at"],
        }
        result = {k: v for k, v in pacing.items() if k not in {"rows", "team", "non_team_reps"}}
        result |= row | {"scope": scope, "quota": quota_info, "deals": deals, "deals_total": total}
        if row["rep"] == "team":
            result |= {"team": pacing["team"], "non_team_reps": pacing["non_team_reps"]}
        return result


def run_coverage_vs_stlq(
    reader: Reader,
    *,
    quarter: str = "FY27 Q4",
    as_of: str | date | datetime | None = None,
    rep: str | None = None,
    allow_demo_full: bool = False,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute exact pipeline coverage vs same-time-last-quarter from stored snapshots."""
    tz_name, fy_month = _workspace_calendar(reader)
    try:
        start, end = period_bounds(quarter, fy_start_month=fy_month)
    except ValueError as exc:
        raise QueryError(str(exc)) from None

    with use_workspace_timezone(tz_name):
        snaps = reader.rows("snapshots")
        snap = select_snapshot(snaps, as_of, tz_name=tz_name)
        day = local_date(snap["taken_at"], timezone_name=tz_name)
        if day < start:
            raise QueryError("Selected snapshot precedes the requested quarter")

        n = (min(day, end) - start).days + 1
        prior = shift_period(quarter, -1, fy_start_month=fy_month)
        prior_start, prior_end = period_bounds(prior, fy_start_month=fy_month)
        stlq_day = min(prior_start + timedelta(days=n - 1), prior_end)

        try:
            stlq = select_snapshot(snaps, stlq_day, tz_name=tz_name)
            final = select_snapshot(snaps, prior_end, tz_name=tz_name)
        except QueryError:
            raise QueryError(f"{quarter} has no prior-quarter snapshots ({prior}); STLQ cannot be computed") from None

        raw_now = reader.rows("snapshot_deals", snap["snapshot_id"])
        selected_pid, default_pid, _ = _resolve_selected_and_default_pipeline(reader, raw_now, config=config)
        now_deals = _filter_deals_for_pipeline(raw_now, selected_pipeline=selected_pid, default_pipeline=default_pid)
        stlq_deals = _filter_deals_for_pipeline(
            reader.rows("snapshot_deals", stlq["snapshot_id"]),
            selected_pipeline=selected_pid,
            default_pipeline=default_pid,
        )
        final_deals = _filter_deals_for_pipeline(
            reader.rows("snapshot_deals", final["snapshot_id"]),
            selected_pipeline=selected_pid,
            default_pipeline=default_pid,
        )

        is_latest = (as_of is None) or _is_latest_as_of_day(snaps, day, tz_name=tz_name)
        now_quotas, current_team_goal = _resolve_period_goals_for_pulse(
            reader,
            period=quarter,
            snapshot_id=snap["snapshot_id"],
            is_latest_as_of=is_latest,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            fy_start_month=fy_month,
            allow_demo_full=allow_demo_full,
        )
        stlq_quotas, prior_team_goal = _resolve_period_goals_for_pulse(
            reader,
            period=prior,
            snapshot_id=stlq["snapshot_id"],
            is_latest_as_of=False,
            pipeline_id=selected_pid,
            default_pipeline_id=default_pid,
            fy_start_month=fy_month,
            allow_demo_full=allow_demo_full,
        )

        rows, by_rep, lineage, members, non_team = rp_coverage.compute_coverage(
            now_deals=now_deals,
            stlq_deals=stlq_deals,
            final_deals=final_deals,
            now_quotas=now_quotas,
            stlq_quotas=stlq_quotas,
            reps={str(r["email"]).lower(): r for r in reader.rows("reps") if r.get("email")},
            quarter=quarter,
            prior_quarter=prior,
            periods={quarter: (start, end), prior: (prior_start, prior_end)},
        )
        if current_team_goal or prior_team_goal:
            rows, lineage = _explicit_team_coverage(
                rows,
                now_deals,
                stlq_deals,
                final_deals,
                quarter,
                prior,
                members,
                current_team_goal,
                prior_team_goal,
                fy_start_month=fy_month,
            )
        team = next(r for r in rows if r.rep == "team")
        if rep is not None:
            key = _resolve_rep(rep, [r.model_dump() for r in rows])
            rows = [r for r in rows if r.rep == key]
            lineage = lineage if key == "team" else by_rep[key]
            by_rep = {} if key == "team" else {key: by_rep[key]}

        notes = ["Quote the stored book without rescaling. Demo volume is not a target coverage multiple."]
        if stlq["is_demo"] or final["is_demo"]:
            notes.append("STLQ or prior-quarter-end uses seeded demo history, not historical HubSpot pulls.")

        return {
            "definition_version": CITATION,
            "citation": CITATION,
            "quarter": quarter,
            "prior_quarter": prior,
            "pipeline_id": selected_pid,
            "as_of": day.isoformat(),
            "day_of_quarter": n,
            "stlq_date": stlq_day.isoformat(),
            "prior_quarter_end": prior_end.isoformat(),
            "scope": "all",
            "columns": list(TABLE_COLUMNS),
            "rows": [r.model_dump() for r in rows],
            "table_markdown": rp_coverage.render_markdown(rows),
            "snapshot": snapshot_meta(snap, tz_name=tz_name),
            "stlq_snapshot": snapshot_meta(stlq, tz_name=tz_name),
            "stlq_final_snapshot": snapshot_meta(final, tz_name=tz_name),
            "team": {
                "members": members,
                "quota_total": team.quota,
                "closed_won_to_date": team.closed_won_to_date,
                "open_pipeline": team.open_pipeline,
                "remaining_quota": team.remaining_quota,
                "goal_basis": "explicit_team" if current_team_goal else ("matched_rep_sum" if members else "missing"),
                "reason": "Explicit team target" if current_team_goal else "Portfolio sums of matched goal members; never an average of rep ratios",
            },
            "non_team_reps": non_team,
            "lineage": lineage.model_dump(),
            "lineage_by_rep": {email: value.model_dump() for email, value in by_rep.items()},
            "freshness": _freshness(reader),
            "notes": notes,
        }


def _enrich_deals_with_companies(
    reader: Reader,
    *,
    allowed_deal_ids: frozenset[str] | None = None,
    config: Mapping[str, Any] | None = None,
    package_rules: list[Mapping[str, Any]] | None = None,
    package_overrides: Mapping[str, Any] | None = None,
    rulebook_meta_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    deals = reader.rows("deals")
    rulebook = load_engine_rulebook(reader)
    inherited = resolve_rulebook_inheritance(
        rulebook,
        package_config=config,
        package_rules=package_rules,
        package_overrides=package_overrides,
    )
    profile = inherited["effective_profile"]
    ex_types = {
        str(t).strip().lower()
        for t in (profile.get("excluded_deal_types") or ())
        if isinstance(t, str) and t.strip()
    }
    ex_stages = {
        str(s).strip()
        for s in (profile.get("excluded_stage_ids") or ())
        if isinstance(s, str) and s.strip()
    }
    ex_stages_lower = {s.lower() for s in ex_stages}
    ex_owners = {
        str(e).strip().lower()
        for e in (profile.get("excluded_owner_emails") or ())
        if isinstance(e, str) and e.strip()
    }
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    close_field = profile.get("close_date_field")
    dim_mappings = profile.get("dimension_mappings") if isinstance(profile.get("dimension_mappings"), Mapping) else {}
    segments = profile.get("segments") if isinstance(profile.get("segments"), Mapping) else {}

    custom_fields_by_id: dict[str, dict[str, Any]] = {}
    if rev_field != DEFAULT_REVENUE_FIELD and any("custom_fields" not in d for d in deals):
        custom_fields_by_id = load_engine_custom_fields(reader, rev_field)
    if close_field and close_field != DEFAULT_CLOSE_DATE_FIELD and any("custom_fields" not in d for d in deals):
        close_cf = load_engine_custom_fields(reader, str(close_field))
        for hid, props in close_cf.items():
            custom_fields_by_id.setdefault(hid, {}).update(props)

    companies = {
        str(c["hubspot_id"]): c
        for c in reader.rows("companies")
        if c.get("hubspot_id")
    }
    reps = {str(r["email"]).lower(): r for r in reader.rows("reps") if r.get("email")}
    out: list[dict[str, Any]] = []
    for d in deals:
        hid = str(d.get("hubspot_id") or "").strip()
        if allowed_deal_ids is not None and (not hid or hid not in allowed_deal_ids):
            continue
        if ex_types and str(d.get("dealtype") or "").strip().lower() in ex_types:
            continue
        if ex_stages:
            sid = str(d.get("dealstage_id") or "").strip()
            slabel = str(d.get("dealstage") or "").strip().lower()
            if (sid and sid in ex_stages) or (slabel and slabel in ex_stages_lower):
                continue
        email = (d.get("owner_email") or "").strip().lower()
        if ex_owners and email in ex_owners:
            continue

        row = dict(d)
        if "custom_fields" not in row and hid in custom_fields_by_id:
            row["custom_fields"] = custom_fields_by_id[hid]
        if rev_field != DEFAULT_REVENUE_FIELD:
            cal_amt = extract_deal_revenue_amount(row, rev_field)
            row["amount"] = cal_amt
            rf_copy = dict(row.get("revenue_fields") or {}) if isinstance(row.get("revenue_fields"), Mapping) else {}
            if cal_amt is not None:
                rf_copy["amount"] = str(cal_amt)
            else:
                rf_copy.pop("amount", None)
            row["revenue_fields"] = rf_copy
        elif not row.get("revenue_fields") and row.get("amount") is not None:
            # Clean seed/mirror fallback when revenue_fields dict is empty but amount is explicitly populated.
            row["revenue_fields"] = {"amount": str(row["amount"])}

        if close_field and close_field != DEFAULT_CLOSE_DATE_FIELD:
            recog_close = extract_deal_close_date(row, str(close_field))
            if recog_close is not None:
                row["closedate"] = recog_close

        cid = row.get("primary_company_id")
        comp = companies.get(str(cid)) if cid else None
        if comp:
            row.setdefault("company_name", comp.get("name"))
            row.setdefault("company_industry", comp.get("industry"))
            row.setdefault("company_employees", comp.get("numberofemployees"))
            row.setdefault("company_state_code", comp.get("state_code") or comp.get("state"))
            row.setdefault("company_country_code", comp.get("country_code") or comp.get("country"))
        if email in reps and not row.get("owner_name"):
            row["owner_name"] = reps[email].get("name")
        if dim_mappings.get("segment") or segments:
            _apply_dimension_segment_mapping(row, dimension_mappings=dim_mappings, segments=segments)
        out.append(row)

    rule_impacts: list[dict[str, Any]] = []
    if inherited["effective_shared_rules"]:
        out, rule_impacts = evaluate_shared_rules_on_deals(out, inherited["effective_shared_rules"])

    if rulebook_meta_out is not None:
        rulebook_meta_out["rulebook_version"] = inherited["rulebook_version"]
        rulebook_meta_out["overrides_rulebook"] = inherited["provenance"]
        rulebook_meta_out["rule_impacts"] = rule_impacts
        rulebook_meta_out["effective_rules"] = inherited["effective_rules"]
    return out


def _effective_settings(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    base = load_package_config()
    resolved, _ = resolve_revenue_pulse_config(config or {})
    return merge_definition_settings(base, resolved)


def run_sales_trends(
    reader: Reader,
    *,
    as_of: str | date | datetime | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name):
        parsed = parse_as_of(as_of, tz_name=tz_name)
        as_of_day = (
            local_date(parsed, timezone_name=tz_name)
            if isinstance(parsed, datetime)
            else (parsed or local_date(datetime.now(UTC), timezone_name=tz_name))
        )
        state = reader.sync_state_map()
        portal_id = state.get("hubspot.portal_id", "999000001")
        settings = _effective_settings(config)
        raw_deals = _enrich_deals_with_companies(reader)
        selected_pid, default_pid, _ = _resolve_selected_and_default_pipeline(reader, raw_deals, config=config)
        deals = _filter_deals_for_pipeline(raw_deals, selected_pipeline=selected_pid, default_pipeline=default_pid)
        return rp_compute.sales_trends(deals, as_of_day, settings, portal_id, fy_start_month=fy_month)


def _discovered_schema(reader: Reader, deals: list[dict[str, Any]]) -> set[str]:
    schema: set[str] = set()
    for row in reader.rows("workspace_field_catalog"):
        fname = row.get("field_name")
        if fname:
            schema.add(str(fname))
    for d in deals:
        rf = d.get("revenue_fields")
        if isinstance(rf, Mapping):
            schema.update(str(k) for k in rf)
        if d.get("dealtype"):
            schema.add("deal_type")
    return schema


def run_where_we_win(
    reader: Reader,
    *,
    as_of: str | date | datetime | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name):
        parsed = parse_as_of(as_of, tz_name=tz_name)
        as_of_day = (
            local_date(parsed, timezone_name=tz_name)
            if isinstance(parsed, datetime)
            else (parsed or local_date(datetime.now(UTC), timezone_name=tz_name))
        )
        state = reader.sync_state_map()
        portal_id = state.get("hubspot.portal_id", "999000001")
        settings = _effective_settings(config)
        raw_deals = _enrich_deals_with_companies(reader)
        selected_pid, default_pid, _ = _resolve_selected_and_default_pipeline(reader, raw_deals, config=config)
        deals = _filter_deals_for_pipeline(raw_deals, selected_pipeline=selected_pid, default_pipeline=default_pid)
        company_access = bool(reader.rows("companies"))
        schema = _discovered_schema(reader, deals)
        return rp_compute.where_we_win(
            deals, as_of_day, settings, portal_id, schema, company_access, fy_start_month=fy_month
        )


def _format_day(day: date) -> str:
    return f"{day.day} {day.strftime('%b %Y')}"


def _is_history_syncing(state: Mapping[str, str]) -> bool:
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


def _build_history_stage_map(reader: Reader, pipeline_id: str, state: Mapping[str, str]) -> dict[str, str]:
    """Build stage_id -> normalized stage label ('Closed won'/'Closed lost'/stage_label) for reconstruction."""
    stage_map: dict[str, str] = {}
    raw_map = state.get("hubspot.history_stage_map")
    if raw_map:
        try:
            parsed = json.loads(raw_map)
            if isinstance(parsed, Mapping):
                pipe_entry = parsed.get(pipeline_id)
                if isinstance(pipe_entry, Mapping):
                    stage_map.update({str(k): str(v) for k, v in pipe_entry.items() if k and v})
        except (TypeError, ValueError):
            pass
    try:
        for st in reader.rows("pipeline_stages"):
            if str(st.get("pipeline_id") or "") != pipeline_id:
                continue
            sid = str(st.get("stage_id") or "").strip()
            if not sid:
                continue
            cls = str(st.get("stage_class") or "").strip().lower()
            if cls == "closed_won":
                stage_map[sid] = "Closed won"
            elif cls == "closed_lost":
                stage_map[sid] = "Closed lost"
            elif st.get("stage_label"):
                stage_map[sid] = str(st["stage_label"])
            else:
                stage_map.setdefault(sid, sid)
    except Exception:
        pass
    return stage_map


def _timeline_day_book(
    reader: Reader,
    *,
    stage_map: Mapping[str, str],
    pipeline_id: str,
    day: date,
    as_of_day: date,
    tz_name: str,
    history_syncing: bool,
    allow_as_of_day: bool = False,
    allowed_deal_ids: frozenset[str] | None = None,
) -> dict[str, Any] | None:
    """Fast point-in-time book via GiST range lookup on `public.deal_versions` (AC-PLT-41).

    Preserves deals that existed on `day` even if later mutated or soft-deleted.
    """
    if (not allow_as_of_day and day >= as_of_day) or history_syncing:
        return None
    if not hasattr(reader, "has_deal_versions") or not reader.has_deal_versions():
        return None

    tz = resolve_zone(tz_name)
    stamp = datetime.combine(day, time.max, tz)
    raw_rows = reader.deal_versions_as_of(stamp, pipeline_id=pipeline_id, include_deleted=False)
    live_since = reader.live_tracking_since() if hasattr(reader, "live_tracking_since") else None
    earliest_dv = reader.earliest_deal_version_at(pipeline_id) if hasattr(reader, "earliest_deal_version_at") else None
    earliest_inst = rp_history.instant(earliest_dv) if earliest_dv is not None else None
    if not raw_rows and (earliest_inst is None or stamp < earliest_inst):
        return None

    profile = load_engine_semantic_profile(reader)
    ex_types = {
        str(t).strip().lower()
        for t in (profile.get("excluded_deal_types") or ())
        if isinstance(t, str) and t.strip()
    }
    ex_stages = {
        str(s).strip()
        for s in (profile.get("excluded_stage_ids") or ())
        if isinstance(s, str) and s.strip()
    }
    ex_stages_lower = {s.lower() for s in ex_stages}
    ex_owners = {
        str(e).strip().lower()
        for e in (profile.get("excluded_owner_emails") or ())
        if isinstance(e, str) and e.strip()
    }
    scope_owners = _extract_scope_owners(reader)
    raw_scope = getattr(reader, "row_scope", None)
    scope_segment = (
        str(raw_scope.get("segment") or "").strip().lower()
        if isinstance(raw_scope, Mapping)
        else ""
    )
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    reps_by_id = {
        str(r["hubspot_owner_id"]): str(r["email"]).lower()
        for r in reader.rows("reps")
        if r.get("hubspot_owner_id") and r.get("email")
    }

    deals: list[dict[str, Any]] = []
    evaluated_ids: set[str] = set()
    has_backfill = False
    has_demo = False

    for row in raw_rows:
        ext_id = str(row.get("external_id") or row.get("hubspot_id") or "").strip()
        if not ext_id:
            continue
        if allowed_deal_ids is not None and ext_id not in allowed_deal_ids:
            continue
        if ex_types and str(row.get("dealtype") or "").strip().lower() in ex_types:
            continue
        sid = str(row.get("dealstage_id") or "").strip() or None
        raw_stage = row.get("dealstage")
        stage = stage_map.get(sid) if sid and sid in stage_map else (str(raw_stage) if raw_stage else None)
        if sid and stage is None:
            stage = f"Unmapped stage · {sid}"
        if ex_stages:
            slabel_low = str(stage or "").strip().lower()
            if (sid and sid in ex_stages) or (slabel_low and slabel_low in ex_stages_lower):
                continue
        owner_id = str(row.get("owner_id") or "").strip() or None
        owner_email = (str(row.get("owner_email") or "").strip().lower() or None) or (
            reps_by_id.get(owner_id) if owner_id else None
        )
        if ex_owners and owner_email and owner_email in ex_owners:
            continue
        if scope_owners is not None and (not owner_email or owner_email not in scope_owners):
            continue
        if scope_segment and str(row.get("segment") or "").strip().lower() != scope_segment:
            continue

        rf = dict(row.get("revenue_fields") or {}) if isinstance(row.get("revenue_fields"), Mapping) else {}
        if rev_field == DEFAULT_REVENUE_FIELD:
            amt = row.get("amount")
        elif rf.get("calibrated_revenue_field") == rev_field:
            amt = row.get("calibrated_amount")
        elif rev_field == "amount_in_home_currency" and rf.get("amount_in_home_currency") not in (None, ""):
            try:
                amt = Decimal(str(rf["amount_in_home_currency"]).strip())
            except Exception:
                amt = None
        else:
            amt = row.get("calibrated_amount") if row.get("calibrated_amount") is not None else row.get("amount")

        closed_raw = row.get("closedate")
        closed_dt = rp_history.instant(closed_raw)
        created_raw = row.get("createdate")
        created_dt = rp_history.instant(created_raw)
        row_basis = str(row.get("basis") or "live").strip().lower()
        if row_basis == "backfill":
            has_backfill = True
        elif row_basis == "demo":
            has_demo = True
        evaluated_ids.add(ext_id)
        deals.append(
            {
                "hubspot_id": ext_id,
                "source_system": row.get("source_system") or "hubspot",
                "dealname": row.get("dealname"),
                "amount": amt,
                "calibrated_amount": row.get("calibrated_amount"),
                "closedate": closed_dt.astimezone(tz) if closed_dt is not None else None,
                "createdate": created_dt,
                "dealstage_id": sid,
                "dealstage": stage,
                "pipeline_id": row.get("pipeline_id") or pipeline_id,
                "owner_id": owner_id,
                "owner_email": owner_email,
                "dealtype": row.get("dealtype"),
                "forecast_category": row.get("forecast_category"),
                "segment": row.get("segment"),
                "primary_company_id": row.get("primary_company_id"),
                "revenue_fields": rf,
                "is_fixture": bool(row.get("is_fixture", False)),
                "is_seed": False,
                "source_basis": (
                    "demo history" if row_basis == "demo" else ("live" if row_basis == "live" else "reconstructed")
                ),
                "truncated_properties": [],
            }
        )

    if has_demo:
        return {
            "snapshot_id": None,
            "taken_at": stamp,
            "is_demo": True,
            "label": "demo history",
            "source_basis": "demo history",
            "is_current_mirror": False,
            "_deals": deals,
            "_book": None,
        }

    live_inst = rp_history.instant(live_since) if live_since is not None else None
    is_live_window = (
        not has_backfill
        and live_inst is not None
        and stamp >= live_inst
    )
    if is_live_window:
        return {
            "snapshot_id": None,
            "taken_at": stamp,
            "is_demo": False,
            "label": "bitemporal deal timeline",
            "source_basis": "live",
            "is_current_mirror": False,
            "_deals": deals,
            "_book": None,
        }

    # Pre-live backfill or pre-history window: check truncation metadata if available.
    truncated_ids: set[str] = set()
    if evaluated_ids and getattr(reader, "conn", None) is not None:
        try:
            with reader.rls_scope():
                trunc_rows = reader.conn.execute(
                    """
                    SELECT DISTINCT hubspot_id
                    FROM public.deal_history_meta
                    WHERE team_id = %s
                      AND hubspot_id = ANY(%s)
                      AND hit_revision_cap = true
                      AND oldest_observed_at IS NOT NULL
                      AND oldest_observed_at > %s
                    """,
                    (reader.team_id, sorted(evaluated_ids), stamp),
                ).fetchall()
            truncated_ids = {str(r["hubspot_id"]) for r in trunc_rows}
        except Exception:
            truncated_ids = set()

    book_payload = {
        "deals": deals,
        "history_disclosure": rp_history.disclosure(evaluated_ids, truncated_ids, set()),
        "warnings": [],
        "evaluated_ids": evaluated_ids,
        "truncated_ids": truncated_ids,
        "missing_createdate_ids": set(),
    }
    return {
        "snapshot_id": None,
        "taken_at": stamp,
        "is_demo": False,
        "label": rp_history.LABEL,
        "source_basis": "reconstructed",
        "is_current_mirror": False,
        "_deals": deals,
        "_book": book_payload,
    }


def _reconstruct_day_book(
    reader: Reader,
    *,
    state: Mapping[str, str],
    mirror_deals: list[dict[str, Any]],
    reps_rows: list[dict[str, Any]],
    stage_map: Mapping[str, str],
    pipeline_id: str,
    day: date,
    as_of_day: date,
    tz_name: str,
    history_syncing: bool,
) -> dict[str, Any] | None:
    """Step 4 fallback: read bitemporal `deal_versions` first, else reconstruct from `deal_property_history`."""
    if day >= as_of_day or history_syncing:
        return None
    if hasattr(reader, "has_deal_versions") and reader.has_deal_versions():
        tl_book = _timeline_day_book(
            reader,
            stage_map=stage_map,
            pipeline_id=pipeline_id,
            day=day,
            as_of_day=as_of_day,
            tz_name=tz_name,
            history_syncing=history_syncing,
        )
        if tl_book is not None:
            return tl_book
    if not hasattr(reader, "deal_history"):
        return None
    qtd_floor = state.get("hubspot.history_qtd_floor")
    qtd_ready = False
    if state.get("hubspot.history_qtd_ready_at") and qtd_floor:
        try:
            qtd_ready = day >= date.fromisoformat(qtd_floor[:10])
        except ValueError:
            qtd_ready = False
    tz = resolve_zone(tz_name)
    stamp = datetime.combine(day, time.max, tz)
    history, metadata = reader.deal_history(stamp)
    if not metadata:
        return None
    if not (bool(state.get("hubspot.history_backfill_completed_at")) or qtd_ready or bool(metadata)):
        return None
    book = rp_history.reconstruct_deals_as_of(
        deals=mirror_deals,
        history=history,
        metadata=metadata,
        reps=reps_rows,
        stage_map=stage_map,
        pipeline_id=pipeline_id,
        as_of=stamp,
    )
    return {
        "snapshot_id": None,
        "taken_at": stamp,
        "is_demo": False,
        "label": rp_history.LABEL,
        "source_basis": "reconstructed",
        "is_current_mirror": False,
        "_deals": book["deals"],
        "_book": book,
    }


def _combine_movement_basis(
    start_book: Mapping[str, Any],
    end_book: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any] | None, list[str]]:
    reconstructed = [
        b["_book"] for b in (start_book, end_book) if b.get("source_basis") == "reconstructed" and b.get("_book")
    ]
    if reconstructed:
        disc = rp_history.disclosure(
            set().union(*(b["evaluated_ids"] for b in reconstructed)),
            set().union(*(b["truncated_ids"] for b in reconstructed)),
            set().union(*(b["missing_createdate_ids"] for b in reconstructed)),
        )
        warnings = sorted({w for b in reconstructed for w in b["warnings"]})
        return "reconstructed", rp_history.LABEL, disc, warnings
    if any(b.get("source_basis") == "demo history" for b in (start_book, end_book)):
        return "demo history", "demo history", None, []
    label = "live snapshot & current synced mirror" if end_book.get("is_current_mirror") else "live snapshots"
    return "live", label, None, []


def _exact_snapshot_for_day(
    snaps: list[dict[str, Any]],
    target_day: date,
    *,
    tz_name: str = "America/Chicago",
) -> dict[str, Any] | None:
    eligible = [s for s in snaps if local_date(s["taken_at"], timezone_name=tz_name) == target_day]
    if not eligible:
        return None
    return max(eligible, key=lambda s: (not bool(s.get("is_demo")), s["taken_at"]))


def _rename_stlq_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            (k.replace("stlq_", "comparison_", 1) if isinstance(k, str) and k.startswith("stlq_") else k): _rename_stlq_fields(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_rename_stlq_fields(v) for v in value]
    return value


def _deal_details(deals: list[dict[str, Any]], portal: str | None) -> list[dict[str, Any]]:
    portal_q = quote(str(portal), safe="") if portal and str(portal).isdigit() else None
    out: list[dict[str, Any]] = []
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        closed = d.get("closedate")
        out.append({
            "hubspot_id": hid,
            "name": str(d.get("dealname") or d.get("name") or hid),
            "amount": float(d["amount"]) if d.get("amount") is not None else None,
            "dealstage": str(d.get("dealstage") or d.get("stage_label") or d.get("stage") or ""),
            "closedate": closed.isoformat() if isinstance(closed, (datetime, date)) else (str(closed) if closed else None),
            "owner_email": d.get("owner_email"),
            **(
                {"url": f"https://app.hubspot.com/contacts/{portal_q}/record/0-3/{quote(hid, safe='')}"}
                if portal_q and hid
                else {}
            ),
        })
    return out


def _enrich_coverage_lineage(
    buckets: Any,
    books: Mapping[str, list[dict[str, Any]]],
    snapshots: Mapping[str, dict[str, Any] | None],
    portal: str | None,
    *,
    tz_name: str = "America/Chicago",
) -> dict[str, Any]:
    raw = _rename_stlq_fields(buckets.model_dump())
    out: dict[str, Any] = {}
    for name, bucket in raw.items():
        source = (
            "final"
            if name == "comparison_final_closed_won"
            else "comparison"
            if name.startswith("comparison_")
            else "current"
        )
        snap = snapshots.get(source)
        by_id = {str(d["hubspot_id"]): d for d in books.get(source, []) if d.get("hubspot_id")}
        if snap is not None and not (name in {"comparison_converted", "comparison_not_converted"} and snapshots.get("final") is None):
            snap_m = snapshot_meta(snap, tz_name=tz_name) if snap.get("snapshot_id") else {
                "snapshot_id": None,
                "taken_at": snap["taken_at"].astimezone(resolve_zone(tz_name)).isoformat(),
                "label": snap.get("label") or "current synced mirror",
            }
            out[name] = bucket | {
                "snapshot_id": snap_m.get("snapshot_id"),
                "source_basis": snap.get("source_basis") or ("demo history" if snap.get("is_demo") else "live"),
                "observed_at": snap_m["taken_at"],
                "label": snap_m.get("label"),
                "status": "ok",
                "deals": _deal_details([by_id[i] for i in bucket.get("ids", []) if i in by_id], portal),
            }
        else:
            out[name] = {
                "ids": [],
                "count": None,
                "amount": None,
                "deals": [],
                "snapshot_id": None,
                "status": "cannot_compute",
            }
    return out


def _apply_coverage_availability(
    row: dict[str, Any],
    *,
    period: str,
    prior: str,
    day: date,
    prior_day: date,
    final_day: date,
    current: dict[str, Any] | None,
    comparison: dict[str, Any] | None,
    final: dict[str, Any] | None,
) -> None:
    now_fields = ("quota", "closed_won_to_date", "remaining_quota", "open_pipeline", "coverage", "coverage_x")
    prior_fields = tuple(f"comparison_{f}" for f in now_fields)
    final_fields = ("comparison_final_closed_won", "comparison_final_attainment", "comparison_final_attainment_pct")
    converted = ("comparison_conversion", "comparison_conversion_pct", "implied_closed_won", "implied_attainment", "implied_attainment_pct")
    if not current:
        for f in (*now_fields, *converted):
            row[f] = None
    if not comparison:
        for f in (*prior_fields, *converted, "comparison_final_attainment", "comparison_final_attainment_pct"):
            row[f] = None
    if not final:
        for f in (*final_fields, *converted):
            row[f] = None
    if row.get("coverage") is None or row.get("comparison_coverage") is None:
        row["coverage_delta"] = row["coverage_delta_x"] = None

    now_reason = (
        f"no snapshot for {day.isoformat()}"
        if not current
        else "no matching HubSpot owner"
        if row.get("reason") == "no_hubspot_owner"
        else f"no matched goal for {period}"
        if row.get("quota") is None
        else "remaining goal is not positive"
    )
    prior_reason = (
        f"no snapshot for {prior_day.isoformat()}"
        if not comparison
        else f"no matched goal for {prior}"
        if row.get("comparison_quota") is None
        else "comparison remaining goal is not positive"
    )
    conv_reason = (
        f"no snapshot for {prior_day.isoformat()}"
        if not comparison
        else f"no snapshot for {final_day.isoformat()}"
        if not final
        else "comparison open pipeline is empty"
    )
    reasons: dict[str, str] = {}
    for field, reason in (
        ("coverage", now_reason),
        ("comparison_coverage", prior_reason),
        ("coverage_delta", now_reason if row.get("coverage") is None else prior_reason),
        ("comparison_conversion", conv_reason),
        ("comparison_final_attainment", f"no snapshot for {final_day.isoformat()}" if not final else prior_reason),
        ("implied_attainment", conv_reason if row.get("comparison_conversion") is None else now_reason),
    ):
        if row.get(field) is None:
            reasons[field] = now_reason if (row.get("quota") is None or row.get("reason") == "no_hubspot_owner") else reason
    row["metric_status"] = {
        f: ("cannot_compute" if f in reasons else "ok")
        for f in (
            "coverage",
            "comparison_coverage",
            "coverage_delta",
            "comparison_conversion",
            "comparison_final_attainment",
            "implied_attainment",
        )
    }
    row["reasons"] = reasons
    row["status"] = "cannot_compute" if reasons else "ok"
    row["reason"] = next(iter(reasons.values()), None)


def _explicit_team_coverage(
    rows: list[Any],
    now: list[dict[str, Any]],
    prior: list[dict[str, Any]],
    final: list[dict[str, Any]],
    period: str,
    previous: str,
    members: list[dict[str, Any]],
    current_goal: Mapping[str, Any] | None,
    prior_goal: Mapping[str, Any] | None,
    *,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[list[Any], Any]:
    periods = {
        period: period_bounds(period, fy_start_month=fy_start_month),
        previous: period_bounds(previous, fy_start_month=fy_start_month),
    }
    emails = {m["email"] for m in members}

    def cohort(deals: list[dict[str, Any]], goal: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        return deals if goal else [d for d in deals if rp_coverage.owner_email(d) in emails]

    now_open = cohort(rp_coverage.open_pipeline_deals(now, period, periods), current_goal)
    now_won = cohort(rp_coverage.closed_won_deals(now, period, periods), current_goal)
    prior_open = cohort(rp_coverage.open_pipeline_deals(prior, previous, periods), prior_goal)
    prior_won = cohort(rp_coverage.closed_won_deals(prior, previous, periods), prior_goal)
    final_won = cohort(rp_coverage.closed_won_deals(final, previous, periods), prior_goal)
    converted, unconverted = rp_coverage.converted_from_pipeline(
        prior_open, rp_coverage.closed_won_deals(final, previous, periods)
    )
    lineage = rp_coverage.build_lineage(
        now_open=now_open,
        now_won=now_won,
        stlq_open=prior_open,
        stlq_won=prior_won,
        converted=converted,
        not_converted=unconverted,
        final_won=final_won,
    )
    original = next(r for r in rows if r.rep == "team")
    row = rp_coverage.row_for(
        key="team",
        name="Team",
        scope="team",
        has_owner=True,
        quota=float(current_goal["amount"]) if current_goal else original.quota,
        stlq_quota=float(prior_goal["amount"]) if prior_goal else original.stlq_quota,
        closed_won=lineage.closed_won_to_date.amount,
        open_pipeline=lineage.open_pipeline.amount,
        stlq_closed_won=lineage.stlq_closed_won_to_date.amount,
        stlq_open=lineage.stlq_open_pipeline.amount,
        stlq_final_won=lineage.stlq_final_closed_won.amount,
        converted_amount=lineage.stlq_converted.amount,
    )
    return [row if r.rep == "team" else r for r in rows], lineage


def run_coverage_dashboard_view(
    reader: Reader,
    *,
    quarter: str | None = None,
    as_of: str | date | datetime | None = None,
    compare: str = "quarter",
    config: Mapping[str, Any] | None = None,
    deals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the full `comparison_`-normalized Coverage view for Revenue Pulse presentation & base:coverage."""
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name):
        parsed = parse_as_of(as_of, tz_name=tz_name)
        as_of_day = (
            local_date(parsed, timezone_name=tz_name)
            if isinstance(parsed, datetime)
            else (parsed or local_date(datetime.now(UTC), timezone_name=tz_name))
        )
        active_period = quarter or period_label(as_of_day, monthly=(compare == "month"), fy_start_month=fy_month)
        start, end = period_bounds(active_period, fy_start_month=fy_month)
        eff_day = min(as_of_day, end)
        n = max(1, (eff_day - start).days + 1)
        prior_offset = -4 if compare == "year" else -1
        prior = shift_period(active_period, prior_offset, fy_start_month=fy_month)
        prior_start, prior_end = period_bounds(prior, fy_start_month=fy_month)
        prior_day = min(prior_start + timedelta(days=n - 1), prior_end)

        snaps = reader.rows("snapshots")
        raw_mirror_deals = deals if deals is not None else _enrich_deals_with_companies(reader)
        state = reader.sync_state_map()
        portal_id = state.get("hubspot.portal_id")
        pipe_id, default_pipe_id, pipe_label = _resolve_selected_and_default_pipeline(
            reader, raw_mirror_deals, config=config
        )
        mirror_deals = _filter_deals_for_pipeline(
            raw_mirror_deals, selected_pipeline=pipe_id, default_pipeline=default_pipe_id
        )
        is_demo = _is_demo_reader(reader)
        settings = _effective_settings(config)
        is_latest = (as_of is None) or _is_latest_as_of_day(snaps, as_of_day, tz_name=tz_name)

        current_snap = _exact_snapshot_for_day(snaps, eff_day, tz_name=tz_name)
        if current_snap is not None:
            now_deals = _filter_deals_for_pipeline(
                _snapshot_deals(reader, current_snap["snapshot_id"]),
                selected_pipeline=pipe_id,
                default_pipeline=default_pipe_id,
            )
            now_quotas, current_team_goal = _resolve_period_goals_for_pulse(
                reader,
                period=active_period,
                snapshot_id=current_snap["snapshot_id"],
                is_latest_as_of=is_latest,
                pipeline_id=pipe_id,
                default_pipeline_id=default_pipe_id,
                fy_start_month=fy_month,
                allow_demo_full=True,
            )
            current_meta: dict[str, Any] | None = {
                **current_snap,
                "source_basis": "demo history" if current_snap.get("is_demo") else "live",
            }
        elif mirror_deals:
            obs_raw = state.get("hubspot.last_poll_at")
            obs_dt = datetime.fromisoformat(obs_raw) if obs_raw else datetime.now(UTC)
            if obs_dt.tzinfo is None:
                obs_dt = obs_dt.replace(tzinfo=UTC)
            now_deals = list(mirror_deals)
            now_quotas, current_team_goal = _resolve_period_goals_for_pulse(
                reader,
                period=active_period,
                snapshot_id=None,
                is_latest_as_of=True,
                pipeline_id=pipe_id,
                default_pipeline_id=default_pipe_id,
                fy_start_month=fy_month,
                allow_demo_full=True,
            )
            current_meta = {
                "snapshot_id": None,
                "taken_at": obs_dt,
                "is_demo": is_demo,
                "label": "current synced mirror",
                "source_basis": "live_mirror",
            }
        else:
            now_deals = []
            now_quotas = []
            current_team_goal = None
            current_meta = None

        reps_list = reader.rows("reps")
        reps_with_email = [r for r in reps_list if r.get("email")]
        history_syncing = _is_history_syncing(state)
        stage_map = _build_history_stage_map(reader, pipe_id, state)
        earliest_meta_at = reader.earliest_history_at(pipe_id) if hasattr(reader, "earliest_history_at") else None
        earliest_meta_day = local_date(earliest_meta_at, timezone_name=tz_name) if earliest_meta_at is not None else None
        coverage_history_starts_date: str | None = None

        comp_snap = _exact_snapshot_for_day(snaps, prior_day, tz_name=tz_name)
        final_snap = _exact_snapshot_for_day(snaps, prior_end, tz_name=tz_name)
        comp_meta: dict[str, Any] | None = (
            {**comp_snap, "source_basis": "demo history" if comp_snap.get("is_demo") else "live"}
            if comp_snap is not None
            else None
        )
        final_meta: dict[str, Any] | None = (
            {**final_snap, "source_basis": "demo history" if final_snap.get("is_demo") else "live"}
            if final_snap is not None
            else None
        )
        prior_deals = (
            _filter_deals_for_pipeline(
                _snapshot_deals(reader, comp_snap["snapshot_id"]),
                selected_pipeline=pipe_id,
                default_pipeline=default_pipe_id,
            )
            if comp_snap
            else []
        )
        if comp_snap is not None:
            prior_quotas, prior_team_goal = _resolve_period_goals_for_pulse(
                reader,
                period=prior,
                snapshot_id=comp_snap["snapshot_id"],
                is_latest_as_of=False,
                pipeline_id=pipe_id,
                default_pipeline_id=default_pipe_id,
                fy_start_month=fy_month,
                allow_demo_full=True,
            )
        else:
            prior_quotas, prior_team_goal = [], None
        final_deals = (
            _filter_deals_for_pipeline(
                _snapshot_deals(reader, final_snap["snapshot_id"]),
                selected_pipeline=pipe_id,
                default_pipeline=default_pipe_id,
            )
            if final_snap
            else []
        )

        if comp_snap is None and not history_syncing:
            if earliest_meta_day is not None and prior_day < earliest_meta_day:
                coverage_history_starts_date = earliest_meta_day.isoformat()
            else:
                comp_book = _reconstruct_day_book(
                    reader,
                    state=state,
                    mirror_deals=mirror_deals,
                    reps_rows=reps_with_email,
                    stage_map=stage_map,
                    pipeline_id=pipe_id,
                    day=prior_day,
                    as_of_day=as_of_day,
                    tz_name=tz_name,
                    history_syncing=history_syncing,
                )
                if comp_book is not None:
                    comp_meta = comp_book
                    prior_deals = comp_book["_deals"]
                    prior_quotas, prior_team_goal = _resolve_period_goals_for_pulse(
                        reader,
                        period=prior,
                        snapshot_id=None,
                        is_latest_as_of=True,
                        pipeline_id=pipe_id,
                        default_pipeline_id=default_pipe_id,
                        fy_start_month=fy_month,
                        allow_demo_full=True,
                    )

        if final_snap is None and not history_syncing:
            if earliest_meta_day is None or prior_end >= earliest_meta_day:
                final_book = _reconstruct_day_book(
                    reader,
                    state=state,
                    mirror_deals=mirror_deals,
                    reps_rows=reps_with_email,
                    stage_map=stage_map,
                    pipeline_id=pipe_id,
                    day=prior_end,
                    as_of_day=as_of_day,
                    tz_name=tz_name,
                    history_syncing=history_syncing,
                )
                if final_book is not None:
                    final_meta = final_book
                    final_deals = final_book["_deals"]

        sample: dict[str, Any] | None = None
        prior_uses_sample = False
        sample_cfg = settings.get("sample_goals")
        if (
            isinstance(sample_cfg, Mapping)
            and current_meta is not None
            and current_team_goal is None
            and not any(q["quarter"] == active_period for q in now_quotas)
        ):
            cur_sample = rp_sample_goals.sample_quotas(
                mirror_deals, reps_list, active_period, sample_cfg, cutoff=eff_day, fy_start_month=fy_month
            )
            if cur_sample.get("rows"):
                pri_sample = rp_sample_goals.sample_quotas(
                    mirror_deals, reps_list, prior, sample_cfg, cutoff=eff_day, fy_start_month=fy_month
                )
                now_quotas = cur_sample["rows"]
                if prior_team_goal is None and not any(q["quarter"] == prior for q in prior_quotas):
                    prior_quotas = pri_sample.get("rows") or []
                    prior_uses_sample = bool(prior_quotas)
                sample = {
                    "growth": sample_cfg.get("growth"),
                    "round_to": sample_cfg.get("round_to"),
                    "basis_period": cur_sample.get("basis_period"),
                    "comparison_basis_period": pri_sample.get("basis_period"),
                    "description": rp_sample_goals.describe(sample_cfg, cur_sample.get("basis_period")),
                    "rows": [
                        {k: r[k] for k in ("rep_email", "quarter", "amount", "basis_period", "basis_actual", "fallback") if k in r}
                        for r in [*cur_sample["rows"], *(pri_sample.get("rows") or [] if prior_uses_sample else [])]
                    ],
                }

        reps_map = {str(r["email"]).lower(): r for r in reps_list if r.get("email")}
        raw_rows, by_rep, team_lineage, members, non_team = rp_coverage.compute_coverage(
            now_deals=now_deals,
            stlq_deals=prior_deals,
            final_deals=final_deals,
            now_quotas=now_quotas,
            stlq_quotas=prior_quotas,
            reps=reps_map,
            quarter=active_period,
            prior_quarter=prior,
            periods={active_period: (start, end), prior: (prior_start, prior_end)},
        )
        matched_rep_quota_sum = sum(
            (Decimal(str(q["amount"])) for q in now_quotas if q["quarter"] == active_period and q["rep_email"].lower() in {m["email"] for m in members}),
            Decimal(0),
        )
        rep_quota_sum_val: Decimal | None = matched_rep_quota_sum if members and matched_rep_quota_sum > 0 else None
        if current_team_goal is not None and rep_quota_sum_val is not None:
            buf_amt: Decimal | None = Decimal(str(current_team_goal["amount"])) - rep_quota_sum_val
            buf_pct: float | None = round(float((buf_amt / rep_quota_sum_val) * Decimal(100)), 1)
        elif current_team_goal is None and rep_quota_sum_val is not None:
            buf_amt = Decimal(0)
            buf_pct = 0.0
        else:
            buf_amt = None
            buf_pct = None

        if current_team_goal or prior_team_goal:
            raw_rows, team_lineage = _explicit_team_coverage(
                raw_rows,
                now_deals,
                prior_deals,
                final_deals,
                active_period,
                prior,
                members,
                current_team_goal,
                prior_team_goal,
                fy_start_month=fy_month,
            )

        rows = [_rename_stlq_fields(r.model_dump()) for r in raw_rows]
        for r in rows:
            _apply_coverage_availability(
                r,
                period=active_period,
                prior=prior,
                day=eff_day,
                prior_day=prior_day,
                final_day=prior_end,
                current=current_meta,
                comparison=comp_meta,
                final=final_meta,
            )

        total = next(r for r in rows if r["rep"] == "team")
        if total["coverage"] is None:
            headline = f"Coverage unavailable for {active_period} ({total.get('reason') or 'missing inputs'})."
        elif total["comparison_coverage"] is None:
            headline = f"Coverage is {total['coverage']:.1f}x on day {n}; comparison unavailable."
        else:
            flat_thresh = float(settings.get("coverage_flat_threshold") or 0.1)
            delta_val = float(total["coverage_delta"] or 0.0)
            direction = "flat" if abs(delta_val) <= flat_thresh else ("up" if delta_val > 0 else "down")
            headline = f"Coverage is {total['coverage']:.1f}x on day {n}, {direction} vs {total['comparison_coverage']:.1f}x same time last {compare}."
        if sample:
            headline = "Sample goals · " + headline

        books = {"current": now_deals, "comparison": prior_deals, "final": final_deals}
        snapshots_map = {"current": current_meta, "comparison": comp_meta, "final": final_meta}
        enriched_team_lineage = _enrich_coverage_lineage(team_lineage, books, snapshots_map, portal_id, tz_name=tz_name)
        enriched_rep_lineage = {
            email: _enrich_coverage_lineage(buckets, books, snapshots_map, portal_id, tz_name=tz_name)
            for email, buckets in by_rep.items()
        }

        has_any_goal = bool(current_team_goal or any(q["quarter"] == active_period for q in now_quotas))
        if sample and total["quota"] is not None:
            display_state = "unavailable" if total["status"] == "cannot_compute" and total["coverage"] is None else "ready"
        elif not has_any_goal and total["quota"] is None:
            display_state = "no_goals"
        elif total["coverage"] is None:
            display_state = "unavailable"
        else:
            display_state = "ready"

        notes = [
            "Exact live snapshots precede demo history, then reconstructed HubSpot history for past dates. Nearby snapshots and current values are never substituted.",
            "Conversion retains comparison-date deal IDs, amounts and owners; late additions are excluded.",
        ]
        if current_meta and current_meta.get("source_basis") == "live_mirror":
            notes.insert(0, "Today's daily snapshot has not run yet; current coverage uses the latest synced HubSpot mirror and active goals.")
        if sample:
            notes.insert(0, str(sample["description"]))

        result: dict[str, Any] = {
            "view": "coverage",
            "definition_version": CITATION,
            "citation": f"{CITATION}:coverage",
            "source_definition_version": "pipeline_coverage@v1",
            "period": active_period,
            "comparison_period": prior,
            "compare": compare,
            "as_of": eff_day.isoformat(),
            "day_of_period": n,
            "comparison_date": prior_day.isoformat(),
            "comparison_period_end": prior_end.isoformat(),
            "pipeline_id": pipe_id,
            "pipeline_label": pipe_label,
            "is_demo": is_demo,
            "source_basis": (current_meta or {}).get("source_basis") or ("demo history" if is_demo else "live"),
            "snapshot": snapshot_meta(current_snap, tz_name=tz_name) if current_snap else None,
            "comparison_snapshot": snapshot_meta(comp_snap, tz_name=tz_name) if comp_snap else None,
            "comparison_final_snapshot": snapshot_meta(final_snap, tz_name=tz_name) if final_snap else None,
            "rows": rows,
            "status": total["status"],
            "reason": total["reason"],
            "display_state": display_state,
            "headline": headline,
            "table_markdown": rp_coverage.render_markdown(raw_rows),
            "team": {
                "members": members,
                "quota_total": total["quota"],
                "rep_quota_sum": float(rep_quota_sum_val) if rep_quota_sum_val is not None else None,
                "buffer_amount": float(buf_amt) if buf_amt is not None else None,
                "buffer_pct": buf_pct,
                "closed_won_to_date": total["closed_won_to_date"],
                "open_pipeline": total["open_pipeline"],
                "remaining_quota": total["remaining_quota"],
                "coverage": total["coverage"],
                "goal_basis": (
                    "sample"
                    if sample
                    else (
                        "explicit_team"
                        if current_team_goal
                        else ("matched_rep_sum" if members else "missing")
                    )
                ),
                "comparison_goal_basis": (
                    "sample"
                    if prior_uses_sample
                    else (
                        "explicit_team"
                        if prior_team_goal
                        else ("matched_rep_sum" if total.get("comparison_quota") is not None else "missing")
                    )
                ),
                "reason": (
                    "Explicit team target"
                    if current_team_goal
                    else (
                        "Portfolio sums of matched goal members; never average rep ratios."
                        if (members or sample)
                        else "No matched goals for this period."
                    )
                ),
            },
            "non_team_reps": non_team,
            "lineage": enriched_team_lineage,
            "lineage_by_rep": enriched_rep_lineage,
            "freshness": _freshness(reader),
            "notes": notes,
        }
        if sample:
            result["goal_basis"] = "sample"
            result["sample_goals"] = sample
        if coverage_history_starts_date and comp_meta is None:
            result["history_starts_date"] = coverage_history_starts_date
        return result


def run_pipeline_movement(
    reader: Reader,
    *,
    quarter: str | None = None,
    as_of: str | date | datetime | None = None,
    window: str = "week",
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    deals: list[dict[str, Any]] | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute exact full-flow pipeline movement across preset windows or a custom date range."""
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name):
        return _run_pipeline_movement_inner(
            reader,
            quarter=quarter,
            as_of=as_of,
            window=window,
            start_date=start_date,
            end_date=end_date,
            deals=deals,
            config=config,
            tz_name=tz_name,
            fy_month=fy_month,
        )


def _run_pipeline_movement_inner(
    reader: Reader,
    *,
    quarter: str | None,
    as_of: str | date | datetime | None,
    window: str,
    start_date: str | date | None,
    end_date: str | date | None,
    deals: list[dict[str, Any]] | None,
    config: Mapping[str, Any] | None,
    tz_name: str,
    fy_month: int,
) -> dict[str, Any]:
    tz = resolve_zone(tz_name)
    parsed = parse_as_of(as_of, tz_name=tz_name)
    as_of_day = (
        local_date(parsed, timezone_name=tz_name)
        if isinstance(parsed, datetime)
        else (parsed or local_date(datetime.now(UTC), timezone_name=tz_name))
    )
    raw_mirror_deals = deals if deals is not None else _enrich_deals_with_companies(reader)
    state = reader.sync_state_map()
    portal_id = state.get("hubspot.portal_id")
    pipe_id, default_pipe_id, pipe_label = _resolve_selected_and_default_pipeline(
        reader, raw_mirror_deals, config=config
    )
    mirror_deals = _filter_deals_for_pipeline(
        raw_mirror_deals, selected_pipeline=pipe_id, default_pipeline=default_pipe_id
    )
    is_demo = _is_demo_reader(reader)
    snaps = reader.rows("snapshots")
    snap_days = sorted({local_date(s["taken_at"], timezone_name=tz_name) for s in snaps})
    reps_rows = [r for r in reader.rows("reps") if r.get("email")]
    stage_map = _build_history_stage_map(reader, pipe_id, state)
    history_syncing = _is_history_syncing(state)

    earliest_meta_at = reader.earliest_history_at(pipe_id) if hasattr(reader, "earliest_history_at") else None
    earliest_meta_day = local_date(earliest_meta_at, timezone_name=tz_name) if earliest_meta_at is not None else None
    earliest_candidates = [d for d in (earliest_meta_day, snap_days[0] if snap_days else None) if d is not None]
    earliest_history_day = min(earliest_candidates) if earliest_candidates else None

    obs_raw = state.get("hubspot.last_poll_at")
    obs_dt = datetime.fromisoformat(obs_raw) if obs_raw else datetime.now(UTC)
    if obs_dt.tzinfo is None:
        obs_dt = obs_dt.replace(tzinfo=UTC)

    created_at_by_id = {
        str(d["hubspot_id"]): d.get("createdate")
        for d in mirror_deals
        if d.get("hubspot_id") and d.get("createdate") is not None
    }
    if hasattr(reader, "deal_created_at_map"):
        for hid, dt_val in (reader.deal_created_at_map() or {}).items():
            if dt_val is not None:
                created_at_by_id.setdefault(str(hid), dt_val)

    book_cache: dict[tuple[date, bool], dict[str, Any] | None] = {}

    def _resolve_day_book(target_day: date, *, allow_mirror: bool = False) -> dict[str, Any] | None:
        cache_key = (target_day, allow_mirror)
        if cache_key in book_cache:
            return book_cache[cache_key]

        # 1 & 2: Exact workspace-day live snapshot > demo history snapshot.
        snap = _exact_snapshot_for_day(snaps, target_day, tz_name=tz_name)
        if snap is not None:
            book: dict[str, Any] | None = {
                "snapshot_id": str(snap["snapshot_id"]),
                "taken_at": snap["taken_at"],
                "is_demo": bool(snap.get("is_demo")),
                "label": "seeded demo history" if snap.get("is_demo") else "live snapshot",
                "source_basis": "demo history" if snap.get("is_demo") else "live",
                "is_current_mirror": False,
                "_deals": _snapshot_deals(reader, snap["snapshot_id"]),
            }
        # 3: On as_of_day for T_end, fall back to current synced mirror.
        elif allow_mirror and target_day == as_of_day and mirror_deals:
            book = {
                "snapshot_id": None,
                "taken_at": obs_dt,
                "is_demo": is_demo,
                "label": "current synced mirror",
                "source_basis": "live_mirror",
                "is_current_mirror": True,
                "_deals": list(mirror_deals),
            }
        # 4: Reconstructed point-in-time book from deal_property_history for past dates.
        else:
            book = _reconstruct_day_book(
                reader,
                state=state,
                mirror_deals=mirror_deals,
                reps_rows=reps_rows,
                stage_map=stage_map,
                pipeline_id=pipe_id,
                day=target_day,
                as_of_day=as_of_day,
                tz_name=tz_name,
                history_syncing=history_syncing,
            )

        book_cache[cache_key] = book
        return book

    def _bmeta(book: dict[str, Any] | None) -> dict[str, Any] | None:
        if not book:
            return None
        meta: dict[str, Any] = {
            "snapshot_id": book["snapshot_id"],
            "taken_at": book["taken_at"].astimezone(tz).isoformat(),
            "is_demo": book["is_demo"],
            "label": book["label"],
            "source_basis": book["source_basis"],
            "is_current_mirror": book.get("is_current_mirror", False),
        }
        if book.get("source_basis") == "reconstructed" and book.get("_book"):
            meta["history_disclosure"] = book["_book"]["history_disclosure"]
        return meta

    is_custom = window == "custom" or (start_date is not None and end_date is not None)
    if is_custom:
        if start_date is None or end_date is None:
            raise QueryError("start_date and end_date are required for a custom movement range")
        d_start = start_date if isinstance(start_date, date) else date.fromisoformat(str(start_date).strip())
        d_end = end_date if isinstance(end_date, date) else date.fromisoformat(str(end_date).strip())
        try:
            custom_spec = rp_movement.custom_window_boundaries(
                period=quarter,
                start_date=d_start,
                end_date=d_end,
                today=max(as_of_day, local_date(datetime.now(UTC), timezone_name=tz_name)),
                fy_start_month=fy_month,
            )
        except ValueError as exc:
            raise QueryError(str(exc)) from None
        target_period = custom_spec["period"]
        q_start = custom_spec["quarter_start"]
        q_end = custom_spec["quarter_end"]
        as_of_end_day = custom_spec["end_day"]
        ordered_keys = ("custom",)
        bounds_map = {"custom": custom_spec}
        selected_key = "custom"
    else:
        try:
            wb = rp_movement.window_boundaries(quarter, as_of_day, fy_start_month=fy_month)
        except ValueError as exc:
            raise QueryError(str(exc)) from None
        target_period = wb["period"]
        q_start = wb["quarter_start"]
        q_end = wb["quarter_end"]
        as_of_end_day = wb["end_day"]
        ordered_keys = tuple(wb["windows"].keys())
        bounds_map = wb["windows"]
        selected_key = window if window in bounds_map else rp_movement.DEFAULT_WINDOW

    primary_end_book = _resolve_day_book(as_of_end_day, allow_mirror=(as_of_end_day == as_of_day))
    primary_open_total: Decimal | None = None
    primary_open_count: int | None = None
    if primary_end_book is not None:
        primary_open_total, primary_open_count = rp_movement.open_pipeline_summary(
            primary_end_book["_deals"],
            period=target_period,
            pipeline_id=pipe_id,
            periods={target_period: (q_start, q_end)},
            fy_start_month=fy_month,
        )

    windows_result: dict[str, dict[str, Any]] = {}
    used_books: list[dict[str, Any]] = []
    for wkey in ordered_keys:
        wspec = bounds_map[wkey]
        requested_start_day = wspec["start_day"]
        requested_from_day = wspec["from_day"]
        e_day = wspec["end_day"]
        start_book = _resolve_day_book(requested_start_day, allow_mirror=False)
        end_book = _resolve_day_book(e_day, allow_mirror=(e_day == as_of_day))
        custom_label = wspec.get("label") if wkey == "custom" else None
        custom_phrase = wspec.get("phrase") if wkey == "custom" else None

        if start_book is None or end_book is None:
            if start_book is not None:
                used_books.append(start_book)
            if end_book is not None:
                used_books.append(end_book)
            missing_parts = []
            if start_book is None:
                missing_parts.append(f"no snapshot or completed HubSpot history for {_format_day(requested_start_day)}")
            if end_book is None:
                missing_parts.append(f"no snapshot or completed HubSpot history for {_format_day(e_day)}")
            reason = "; ".join(missing_parts)
            cur_open_total = primary_open_total
            cur_open_count = primary_open_count
            if end_book is not None and end_book is not primary_end_book:
                cur_open_total, cur_open_count = rp_movement.open_pipeline_summary(
                    end_book["_deals"],
                    period=target_period,
                    pipeline_id=pipe_id,
                    periods={target_period: (q_start, q_end)},
                    fy_start_month=fy_month,
                )
            win_out = rp_movement.unavailable_window(
                period=target_period,
                window=wkey,
                start_day=requested_start_day,
                end_day=e_day,
                from_day=requested_from_day,
                reason=reason,
                label=custom_label,
                syncing=history_syncing,
                current_open=cur_open_total,
                current_open_count=cur_open_count,
                start_boundary=_bmeta(start_book),
                end_boundary=_bmeta(end_book),
            )
            windows_result[wkey] = win_out
            continue

        # Entire requested range predates HubSpot property history (reconstructed end boundary).
        if (
            end_book.get("source_basis") == "reconstructed"
            and earliest_meta_day is not None
            and e_day < earliest_meta_day
        ):
            windows_result[wkey] = rp_movement.unavailable_window(
                period=target_period,
                window=wkey,
                start_day=requested_start_day,
                end_day=e_day,
                from_day=requested_from_day,
                label=custom_label,
                reason=(
                    f"HubSpot deal property history starts {_format_day(earliest_meta_day)}; "
                    f"choose dates on or after {_format_day(earliest_meta_day)}"
                ),
                start_boundary=_bmeta(start_book),
                end_boundary=_bmeta(end_book),
                syncing=history_syncing,
                current_open=primary_open_total,
                current_open_count=primary_open_count,
                history_starts_date=earliest_meta_day.isoformat(),
            )
            continue

        # Auto-anchor start date to earliest available history when requested_start_day predates
        # HubSpot property history (e.g., mid-quarter migration), preventing fake $0 Start open.
        effective_start_day = requested_start_day
        effective_from_day = requested_from_day
        anchored_history_day: date | None = None
        if (
            start_book.get("source_basis") == "reconstructed"
            and earliest_meta_day is not None
            and requested_start_day < earliest_meta_day
        ):
            start_open_check, _ = rp_movement.open_pipeline_summary(
                start_book["_deals"],
                period=target_period,
                pipeline_id=pipe_id,
                periods={target_period: (q_start, q_end)},
                fy_start_month=fy_month,
            )
            if start_open_check == 0:
                mid_snaps = [
                    local_date(s["taken_at"], timezone_name=tz_name)
                    for s in snaps
                    if requested_start_day < local_date(s["taken_at"], timezone_name=tz_name) < earliest_meta_day
                ]
                anchor_day = min(mid_snaps) if mid_snaps else earliest_meta_day
                if anchor_day >= e_day:
                    windows_result[wkey] = rp_movement.unavailable_window(
                        period=target_period,
                        window=wkey,
                        start_day=requested_start_day,
                        end_day=e_day,
                        from_day=requested_from_day,
                        label=custom_label,
                        reason=(
                            f"HubSpot deal property history starts {_format_day(anchor_day)}; "
                            f"movement will appear once changes occur after {_format_day(anchor_day)}"
                        ),
                        start_boundary=_bmeta(start_book),
                        end_boundary=_bmeta(end_book),
                        syncing=history_syncing,
                        current_open=primary_open_total,
                        current_open_count=primary_open_count,
                        history_starts_date=anchor_day.isoformat(),
                    )
                    continue
                anchored_book = _resolve_day_book(anchor_day, allow_mirror=False)
                if anchored_book is not None:
                    start_book = anchored_book
                    effective_start_day = anchor_day
                    effective_from_day = anchor_day
                    anchored_history_day = anchor_day

        used_books.append(start_book)
        used_books.append(end_book)

        start_eod = datetime.combine(effective_start_day, time.max, tz)
        t_start = min(start_book["taken_at"], start_eod) if start_book["snapshot_id"] is not None else start_eod
        t_end = end_book["taken_at"]
        effective_label = (
            rp_movement.format_date_range(effective_from_day, e_day) if wkey == "custom" else custom_label
        )
        effective_phrase = (
            rp_movement.custom_window_phrase(effective_from_day, e_day) if wkey == "custom" else custom_phrase
        )

        win_out = rp_movement.compute_movement(
            start_deals=start_book["_deals"],
            end_deals=end_book["_deals"],
            period=target_period,
            window=wkey,
            t_start=t_start,
            t_end=t_end,
            pipeline_id=pipe_id,
            portal_id=portal_id,
            created_at_by_id=created_at_by_id,
            periods={target_period: (q_start, q_end)},
            fy_start_month=fy_month,
            from_day=effective_from_day,
            label=effective_label,
            window_phrase=effective_phrase,
        )
        basis, basis_label, hist_disc, hist_warnings = _combine_movement_basis(start_book, end_book)
        win_out["source_basis"] = basis
        win_out["basis_label"] = basis_label
        win_out["start_boundary"] = _bmeta(start_book)
        win_out["end_boundary"] = _bmeta(end_book)
        if hist_disc is not None:
            win_out["history_disclosure"] = hist_disc
            win_out["truncated_deal_count"] = hist_disc["truncated_deals"]
        if anchored_history_day is not None:
            win_out["history_starts_date"] = anchored_history_day.isoformat()
            win_out["history_anchored"] = True
            win_out["requested_start_date"] = requested_start_day.isoformat()
            win_out["requested_from_date"] = requested_from_day.isoformat()
        elif (
            win_out["start_open"] == 0
            and win_out["end_open"] > 0
            and start_book.get("source_basis") == "reconstructed"
            and earliest_meta_at is not None
            and earliest_meta_day is not None
            and rp_history.instant(earliest_meta_at) > rp_history.instant(t_start)
        ):
            win_out["history_starts_date"] = earliest_meta_day.isoformat()
        if hist_warnings:
            win_out["warnings"] = sorted(set(win_out.get("warnings") or []) | set(hist_warnings))
        windows_result[wkey] = win_out

    if selected_key not in windows_result or windows_result[selected_key]["status"] != "ok":
        first_ready = next((k for k in ordered_keys if windows_result[k]["status"] == "ok"), None)
        if first_ready is not None and not is_custom:
            selected_key = first_ready

    selected = windows_result[selected_key]
    windows_clean = {k: {wk: wv for wk, wv in v.items() if wk != "lineage"} for k, v in windows_result.items()}
    any_ready = any(w["status"] == "ok" for w in windows_result.values())

    all_reconstructed = [
        b["_book"] for b in used_books if b.get("source_basis") == "reconstructed" and b.get("_book")
    ]
    overall_disclosure = (
        rp_history.disclosure(
            set().union(*(b["evaluated_ids"] for b in all_reconstructed)),
            set().union(*(b["truncated_ids"] for b in all_reconstructed)),
            set().union(*(b["missing_createdate_ids"] for b in all_reconstructed)),
        )
        if all_reconstructed
        else None
    )
    overall_warnings = sorted(
        {
            *(w for win in windows_result.values() for w in (win.get("warnings") or [])),
            *(w for b in all_reconstructed for w in b["warnings"]),
        }
    )

    overall_basis = (
        selected["source_basis"]
        if selected["status"] == "ok"
        else "reconstructed"
        if all_reconstructed
        else "demo history"
        if any(b.get("source_basis") == "demo history" for b in used_books)
        else "live"
        if any_ready
        else "cannot_compute"
    )

    notes = [
        "Every open-pipeline movement reconciles exactly: Start open + New + Pulled in + Upsized - Closed won - Slipped - Closed lost - Downsized = End open."
    ]
    if overall_disclosure is not None:
        notes.append(overall_disclosure["note"])
    notes.extend(overall_warnings)

    unique_ids: set[str] = set()
    for win in windows_result.values():
        lin = win.get("lineage") or {}
        for deals_list in (lin.get("by_bucket") or {}).values():
            for entry in deals_list:
                if entry.get("hubspot_id"):
                    unique_ids.add(str(entry["hubspot_id"]))

    out: dict[str, Any] = {
        "view": "pipeline_movement",
        "definition_version": CITATION,
        "citation": rp_movement.CITATION,
        "source_definition_version": rp_movement.CITATION,
        "period": target_period,
        "quarter_start": q_start.isoformat(),
        "as_of": as_of_day.isoformat(),
        "window": selected_key,
        "default_window": selected_key,
        "pipeline_id": pipe_id,
        "pipeline_label": pipe_label,
        "is_demo": is_demo,
        "source_basis": overall_basis,
        "status": selected["status"],
        "reason": selected.get("reason"),
        "history_syncing": history_syncing,
        "display_state": "ready" if any_ready else "unavailable",
        "headline": selected["headline"],
        "dashboard_headline": selected["headline"],
        "start_open": selected["start_open"],
        "end_open": selected["end_open"],
        "net_change": selected["net_change"],
        "start_open_count": selected["start_open_count"],
        "end_open_count": selected["end_open_count"],
        "buckets": selected["buckets"],
        "in_window_closed_summary": selected["in_window_closed_summary"],
        "start_boundary": selected.get("start_boundary"),
        "end_boundary": selected.get("end_boundary"),
        "windows": windows_clean,
        "lineage": {
            "window": selected_key,
            "by_bucket": selected["lineage"]["by_bucket"],
            "in_window_closed": selected["lineage"]["in_window_closed"],
            "windows": {k: v["lineage"] for k, v in windows_result.items()},
        },
        "deal_count": len(unique_ids),
        "team": {
            "members": sorted({str(d["owner_email"]).lower() for d in mirror_deals if d.get("owner_email")}),
            "rule": "All selected-pipeline open deals in target fiscal quarter; no goals required",
        },
        "freshness": _freshness(reader),
        "notes": notes,
        "warnings": overall_warnings,
    }
    if overall_disclosure is not None:
        out["history_disclosure"] = overall_disclosure
        out["truncated_deal_count"] = overall_disclosure["truncated_deals"]
    if earliest_history_day is not None:
        out["earliest_history_date"] = earliest_history_day.isoformat()
    return out


def run_revenue_pulse(
    reader: Reader,
    *,
    quarter: str | None = None,
    as_of: str | date | datetime | None = None,
    scope: str = "all",
    compare: str = "quarter",
    config: Mapping[str, Any] | None = None,
    include_forward_coverage: bool = True,
    sql_hook_results: Mapping[str, Any] | None = None,
    package_rules: list[Mapping[str, Any]] | None = None,
    package_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified official `revenue_pulse@v1` compute entrypoint over `Reader`."""
    tz_name, fy_month = _workspace_calendar(reader)
    with use_workspace_timezone(tz_name), reader.cached_reads():
        parsed = parse_as_of(as_of, tz_name=tz_name)
        as_of_day = (
            local_date(parsed, timezone_name=tz_name)
            if isinstance(parsed, datetime)
            else (parsed or local_date(datetime.now(UTC), timezone_name=tz_name))
        )
        active_quarter = quarter or period_label(as_of_day, monthly=False, fy_start_month=fy_month)
        raw_allowed = (sql_hook_results or {}).get("allowed_deal_ids") if isinstance(sql_hook_results, Mapping) else None
        allowed_deal_ids = frozenset(str(x) for x in raw_allowed) if raw_allowed is not None else None

        rulebook_meta: dict[str, Any] = {}
        raw_deals = _enrich_deals_with_companies(
            reader,
            allowed_deal_ids=allowed_deal_ids,
            config=config,
            package_rules=package_rules,
            package_overrides=package_overrides,
            rulebook_meta_out=rulebook_meta,
        )
        state = reader.sync_state_map()
        portal_id = state.get("hubspot.portal_id", "999000001")
        pipe_id, default_pipe_id, pipe_label = _resolve_selected_and_default_pipeline(
            reader, raw_deals, config=config
        )
        deals = _filter_deals_for_pipeline(raw_deals, selected_pipeline=pipe_id, default_pipeline=default_pipe_id)
        is_demo = _is_demo_reader(reader)
        settings = _effective_settings(config)

        trends = rp_compute.sales_trends(deals, as_of_day, settings, portal_id, fy_start_month=fy_month)
        company_access = bool(reader.rows("companies")) or state.get("hubspot.company_access") == "true"
        schema = _discovered_schema(reader, deals)
        wins = rp_compute.where_we_win(
            deals, as_of_day, settings, portal_id, schema, company_access, fy_start_month=fy_month
        )

        # Determine sync coverage floor for historical pacing cleanly (never fabricate on empty/unsynced workspaces).
        covered_from: date | None = None
        if state.get("hubspot.last_full_poll_at") or is_demo or (state.get("hubspot.last_poll_at") and deals):
            covered_from = date.min
        elif state.get("hubspot.window_start"):
            try:
                covered_from = date.fromisoformat(str(state["hubspot.window_start"])[:10])
            except ValueError:
                covered_from = None
        elif deals:
            covered_from = date.min

        q_start: date | None = None
        if quarter:
            try:
                cand_start, _ = period_bounds(quarter, fy_start_month=fy_month)
                if quarter.split()[1].startswith("Q"):
                    q_start = cand_start
            except (ValueError, IndexError):
                q_start = None

        hist_pacing = rp_hist_pacing.compute(
            deals,
            as_of_day,
            portal=portal_id,
            covered_from=covered_from,
            start=q_start,
            fy_start_month=fy_month,
        )

        movement_block = run_pipeline_movement(
            reader,
            quarter=active_quarter,
            as_of=as_of_day,
            deals=deals,
            config=config,
        )

        coverage_view = run_coverage_dashboard_view(
            reader,
            quarter=active_quarter,
            as_of=as_of_day,
            compare=compare,
            config=config,
            deals=deals,
        )

        snaps = reader.rows("snapshots")
        pacing_block: dict[str, Any] | None = None
        coverage_block: dict[str, Any] | None = None
        if snaps:
            try:
                pacing_block = run_quota_pacing(
                    reader,
                    quarter=active_quarter,
                    scope=scope,
                    as_of=as_of_day,
                    allow_demo_full=is_demo,
                    config=config,
                )
            except QueryError:
                pacing_block = None
            try:
                coverage_block = run_coverage_vs_stlq(
                    reader,
                    quarter=active_quarter,
                    as_of=as_of_day,
                    allow_demo_full=is_demo,
                    config=config,
                )
            except QueryError:
                coverage_block = None

        forward_block: dict[str, Any] | None = None
        if include_forward_coverage:
            q_next = next_quarter(active_quarter, fy_start_month=fy_month)
            fc_cfg = settings.get("forward_coverage") or {}
            is_latest_fc = (as_of is None) or _is_latest_as_of_day(snaps, as_of_day, tz_name=tz_name)
            if is_latest_fc or not snaps:
                next_goals = load_effective_goals_bundle(
                    reader,
                    period=q_next,
                    pipeline_id=pipe_id,
                    default_pipeline_id=default_pipe_id,
                    fy_start_month=fy_month,
                    allow_demo_full=is_demo,
                )
                goal_amt: Decimal | None = next_goals["effective_team_goal"]
                goal_basis = next_goals["goal_basis"]
                if goal_basis == "explicit_team" and next_goals["team_source"] == "hubspot":
                    goal_basis = "hubspot_native"
                elif (
                    goal_basis == "matched_rep_sum"
                    and next_goals["rep_sources"]
                    and set(next_goals["rep_sources"].values()) == {"hubspot"}
                ):
                    goal_basis = "hubspot_native"
            else:
                try:
                    fc_snap = select_snapshot(snaps, as_of_day, tz_name=tz_name)
                    fc_rep_q, fc_team_g = _resolve_period_goals_for_pulse(
                        reader,
                        period=q_next,
                        snapshot_id=fc_snap["snapshot_id"],
                        is_latest_as_of=False,
                        pipeline_id=pipe_id,
                        default_pipeline_id=default_pipe_id,
                        fy_start_month=fy_month,
                        allow_demo_full=is_demo,
                    )
                except QueryError:
                    fc_rep_q, fc_team_g = [], None
                if fc_team_g is not None and fc_team_g["amount"] > 0:
                    goal_amt = fc_team_g["amount"]
                    goal_basis = "hubspot_native" if fc_team_g.get("source") == "hubspot" else "explicit_team"
                elif fc_rep_q:
                    goal_amt = sum((q["amount"] for q in fc_rep_q), Decimal(0))
                    srcs = {q.get("source") for q in fc_rep_q}
                    goal_basis = "hubspot_native" if srcs == {"hubspot"} else "matched_rep_sum"
                else:
                    goal_amt = None
                    goal_basis = "missing"
            fc_hist_books: dict[date, dict[str, Any]] = {}
            fc_history_available = bool(reader.deal_history_stream())
            if hasattr(reader, "has_deal_versions") and reader.has_deal_versions():
                fc_history_available = True
                fc_stage_map = _build_history_stage_map(reader, pipe_id, state)
                fc_hist_syncing = _is_history_syncing(state)
                fc_validated = rp_forward.validate_forward_coverage_config(fc_cfg)
                fc_horizon = rp_forward.horizon_offset(as_of_day, q_next, fy_start_month=fy_month)
                fc_completed = rp_forward.trailing_completed_quarters(
                    as_of_day,
                    count=fc_validated["lookback_quarters"],
                    fy_start_month=fy_month,
                )
                fc_dates: set[date] = set()
                for cq in fc_completed:
                    _, cq_end = period_bounds(cq, fy_start_month=fy_month)
                    cq_h = rp_forward.horizon_date_for_quarter(
                        cq, fc_horizon["signed_offset_days"], fy_start_month=fy_month
                    )
                    fc_dates.add(cq_h)
                    fc_dates.add(cq_end)
                closedate_stream = reader.deal_history_stream(properties=("closedate",))
                for target_d in sorted(fc_dates):
                    exact_s = _exact_snapshot_for_day(snaps, target_d, tz_name=tz_name)
                    if exact_s is not None:
                        snap_d_rows = _filter_deals_for_pipeline(
                            _snapshot_deals(reader, exact_s["snapshot_id"]),
                            selected_pipeline=pipe_id,
                            default_pipeline=default_pipe_id,
                        )
                        fc_hist_books[target_d] = {
                            "deals": rp_forward.attach_quarter_push_counts(
                                snap_d_rows, closedate_stream, target_d, fy_start_month=fy_month
                            ),
                            "source_basis": "demo history" if exact_s.get("is_demo") else "snapshot",
                            "warnings": [],
                            "truncated_ids": set(),
                        }
                    else:
                        tl_book = _timeline_day_book(
                            reader,
                            stage_map=fc_stage_map,
                            pipeline_id=pipe_id,
                            day=target_d,
                            as_of_day=as_of_day,
                            tz_name=tz_name,
                            history_syncing=fc_hist_syncing,
                            allow_as_of_day=True,
                            allowed_deal_ids=allowed_deal_ids,
                        )
                        if tl_book is not None and tl_book.get("_deals"):
                            tl_trunc = (tl_book.get("_book") or {}).get("truncated_ids", set())
                            fc_hist_books[target_d] = {
                                "deals": rp_forward.attach_quarter_push_counts(
                                    tl_book["_deals"], closedate_stream, target_d, fy_start_month=fy_month
                                ),
                                "source_basis": tl_book.get("source_basis") or "live",
                                "warnings": [],
                                "truncated_ids": set(tl_trunc),
                            }
            forward_block = rp_forward.compute_forward_coverage(
                current_deals=deals,
                historical_books=fc_hist_books,
                as_of=as_of_day,
                target_period=q_next,
                current_period=active_quarter,
                target_goal=goal_amt,
                goal_basis=goal_basis,
                pipeline_id=str(pipe_id),
                portal_id=portal_id,
                fy_start_month=fy_month,
                config=fc_cfg,
                history_available=fc_history_available,
            )

        outputs = [
            {"id": "historical_pacing", "title": "Historical Pacing", "data": hist_pacing},
            {"id": "pipeline_movement", "title": "Pipeline Movement", "data": movement_block},
            {"id": "sales_trends", "title": "Sales Trends", "data": trends},
            {"id": "where_we_win", "title": "Where We Win", "data": wins},
        ]
        if pacing_block is not None:
            outputs.insert(0, {"id": "quota_pacing", "title": "Quota Pacing", "data": pacing_block})
        if coverage_block is not None:
            outputs.append({"id": "coverage_vs_stlq", "title": "Coverage vs STLQ", "data": coverage_block})
        if forward_block is not None:
            outputs.append({"id": "forward_coverage", "title": "Q+1 Forward Coverage", "data": forward_block})

        return {
            "package": "sales_analytics",
            "version": "v1",
            "citation": CITATION,
            "quarter": active_quarter,
            "compare": compare,
            "as_of": as_of_day.isoformat(),
            "pipeline_id": pipe_id,
            "pipeline_label": pipe_label,
            "is_demo": is_demo,
            "fiscal_year_start_month": fy_month,
            "timezone": tz_name,
            "freshness": _freshness(reader),
            "rulebook_version": rulebook_meta.get("rulebook_version"),
            "overrides_rulebook": rulebook_meta.get("overrides_rulebook"),
            "rule_impacts": rulebook_meta.get("rule_impacts") or [],
            "outputs": outputs,
            "sections": {
                "quota_pacing": pacing_block,
                "historical_pacing": hist_pacing,
                "pipeline_movement": movement_block,
                "coverage": coverage_view,
                "coverage_vs_stlq": coverage_block,
                "sales_trends": trends,
                "where_we_win": wins,
                "forward_coverage": forward_block,
            },
        }


__all__ = [
    "CITATION",
    "DEFAULT_FY_START_MONTH",
    "load_package_config",
    "load_package_context",
    "parse_as_of",
    "rp_movement",
    "run_coverage_dashboard_view",
    "run_coverage_vs_stlq",
    "run_deal_lineage",
    "run_pipeline_movement",
    "run_quota_pacing",
    "run_revenue_pulse",
    "run_sales_trends",
    "run_where_we_win",
    "select_snapshot",
    "snapshot_meta",
]
