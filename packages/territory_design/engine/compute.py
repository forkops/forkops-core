"""Deterministic Territory Design & Rebalancing compute engine (`territory_design@v1`)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from forkops_core.packages.engine_helpers import float_opt as _float_opt
from forkops_core.packages.engine_helpers import is_history_syncing as _is_history_syncing
from forkops_core.packages.engine_helpers import load_engine_semantic_profile as _load_engine_semantic_profile
from forkops_core.packages.engine_helpers import project_engine_deals as _project_engine_deals
from forkops_core.packages.engine_helpers import stage_class as _stage_class
from forkops_core.packages.engine_helpers import to_date as _to_date
from forkops_core.packages.engine_helpers import to_float as _to_float
from forkops_core.packages.semantic_profile import DEFAULT_REVENUE_FIELD
from forkops_core.time import DEFAULT_FY_START_MONTH
from forkops_core.time import DEFAULT_TZ as TZ

from ...revenue_pulse.engine import formatters as fmt
from .views import TERRITORY_DESIGN_DEFAULT_CONFIG


def compute_territory_design(
    reader,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic territory balance analysis & constrained load-balancing proposals."""
    cfg = {**TERRITORY_DESIGN_DEFAULT_CONFIG, **(dict(config) if isinstance(config, Mapping) else {})}
    profile = _load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)
    rev_field = str(profile.get("revenue_field") or DEFAULT_REVENUE_FIELD)
    currency_code = profile.get("currency_code")
    sym = fmt.currency_symbol(currency_code)
    ex_owners = {
        str(e).strip().lower()
        for e in (profile.get("excluded_owner_emails") or ())
        if isinstance(e, str) and e.strip()
    }

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    history_syncing = _is_history_syncing(reader, state)
    selected_pipeline = cfg.get("pipeline") or profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
    as_of_date = _to_date(as_of) or datetime.now(TZ).date()

    balance_dim = str(cfg.get("balance_dimension") or "state").strip().lower()
    if balance_dim not in {"state", "industry", "segment"}:
        balance_dim = "state"
    max_reassignment_pct = max(0.0, min(100.0, _float_opt(cfg.get("max_reassignment_pct"), 25.0)))
    target_rep_count_raw = _to_float(cfg.get("target_rep_count"))
    include_unassigned = bool(cfg.get("include_unassigned", True))

    scope_owner = str((row_scope or {}).get("owner_email") or "").strip().lower()
    scope_seg = str((row_scope or {}).get("segment") or "").strip().lower()
    scope_pipe = str((row_scope or {}).get("pipeline_id") or "").strip()
    has_dim_scope = bool(scope_seg or scope_pipe) and not scope_owner

    companies_by_id: dict[str, Mapping[str, Any]] = {}
    try:
        for c in reader.rows("companies"):
            if c.get("hubspot_id"):
                companies_by_id[str(c["hubspot_id"])] = c
    except Exception:
        companies_by_id = {}

    raw_allowed_ids = (sql_hook_results or {}).get("allowed_deal_ids") if isinstance(sql_hook_results, Mapping) else None
    allowed_deal_ids = frozenset(str(x) for x in raw_allowed_ids) if raw_allowed_ids is not None else None
    open_deals = [
        d for d in _project_engine_deals(
            list(reader.rows("deals")),
            reader=reader,
            profile=profile,
            selected_pipeline=selected_pipeline,
            config=cfg,
            row_scope=row_scope,
            allowed_deal_ids=allowed_deal_ids,
        )
        if _stage_class(d.get("dealstage")) == "open"
    ]
    scoped_deal_owners = (
        {
            str(d.get("owner_email") or "").strip().lower()
            for d in open_deals
            if str(d.get("owner_email") or "").strip()
        }
        if has_dim_scope
        else None
    )

    reps_rows = list(reader.rows("reps"))
    owner_labels: dict[str, str] = {}
    active_rep_keys: list[str] = []
    for r in reps_rows:
        email = str(r.get("email") or "").strip().lower()
        if email:
            if ex_owners and email in ex_owners:
                continue
            if scope_owner and email != scope_owner:
                continue
            if scoped_deal_owners is not None and email not in scoped_deal_owners:
                continue
            owner_labels[email] = str(r.get("name") or email)
            if email not in active_rep_keys:
                active_rep_keys.append(email)

    for d in open_deals:
        em = str(d.get("owner_email") or "").strip().lower()
        if em and em not in owner_labels:
            owner_labels[em] = em
            active_rep_keys.append(em)

    if not active_rep_keys or not open_deals:
        return {
            "status": "cannot_compute",
            "headline": "Cannot compute territory plan: workspace needs at least 1 active rep and 1 open deal.",
            "as_of": as_of_date.isoformat(),
            "outputs": [
                {
                    "id": "territory_summary",
                    "title": "Territory Balance Summary",
                    "columns": ["status", "active_reps", "open_deals"],
                    "rows": [{"status": "cannot_compute", "active_reps": len(active_rep_keys), "open_deals": len(open_deals)}],
                    "row_count": 1,
                },
            ],
            "diagnostics": {
                "status": "cannot_compute",
                "active_reps": len(active_rep_keys),
                "open_deals": len(open_deals),
                "history_syncing": history_syncing,
                "applied_config": cfg,
            },
            "deal_ids": [],
        }

    # Optional headcount scenario: add virtual Open Req slots when target_rep_count > active_reps.
    target_reps = list(active_rep_keys)
    if target_rep_count_raw is not None:
        desired = max(1, min(100, int(target_rep_count_raw)))
        while len(target_reps) < desired:
            req_key = f"open_req_{len(target_reps) - len(active_rep_keys) + 1}"
            target_reps.append(req_key)
            owner_labels[req_key] = f"Open Req #{len(target_reps) - len(active_rep_keys)}"

    current_pipeline: dict[str, float] = {k: 0.0 for k in target_reps}
    current_deals_cnt: dict[str, int] = {k: 0 for k in target_reps}
    dim_buckets: dict[str, dict[str, Any]] = {}
    movable_deals: list[dict[str, Any]] = []
    referenced_ids: list[str] = []

    effective_balance_dim = balance_dim
    if balance_dim == "state":
        has_state = any(
            str(
                (companies_by_id.get(str(d.get("primary_company_id") or ""), {})).get("state_code")
                or (companies_by_id.get(str(d.get("primary_company_id") or ""), {})).get("state")
                or ""
            ).strip()
            for d in open_deals
        )
        if not has_state:
            has_dealtype = any(str(d.get("dealtype") or "").strip() for d in open_deals)
            effective_balance_dim = "dealtype" if has_dealtype else "owner_email"

    for d in open_deals:
        amt = _to_float(d.get("amount")) or 0.0
        owner = str(d.get("owner_email") or "").strip().lower()
        hid = str(d.get("hubspot_id") or "")
        if hid:
            referenced_ids.append(hid)
        comp = companies_by_id.get(str(d.get("primary_company_id") or ""), {})
        if effective_balance_dim == "state":
            dim_val = str(comp.get("state_code") or comp.get("state") or "Unassigned / Unknown").strip() or "Unassigned / Unknown"
        elif effective_balance_dim == "industry":
            dim_val = str(comp.get("industry") or "Unknown").strip() or "Unknown"
        elif effective_balance_dim == "dealtype":
            dim_val = str(d.get("dealtype") or "Unspecified").strip() or "Unspecified"
        elif effective_balance_dim == "owner_email":
            dim_val = owner_labels.get(owner) or owner or "Unassigned"
        else:
            dim_val = str(d.get("segment") or "Unsegmented").strip() or "Unsegmented"

        if dim_val not in dim_buckets:
            dim_buckets[dim_val] = {"dimension": dim_val, "open_deals": 0, "open_pipeline": 0.0}
        dim_buckets[dim_val]["open_deals"] += 1
        dim_buckets[dim_val]["open_pipeline"] += amt

        if owner in current_pipeline:
            current_pipeline[owner] += amt
            current_deals_cnt[owner] += 1
            movable_deals.append({
                "hubspot_id": hid,
                "dealname": str(d.get("dealname") or hid),
                "current_owner": owner,
                "amount": amt,
                "dimension": dim_val,
                "unassigned": False,
            })
        elif include_unassigned:
            movable_deals.append({
                "hubspot_id": hid,
                "dealname": str(d.get("dealname") or hid),
                "current_owner": "",
                "amount": amt,
                "dimension": dim_val,
                "unassigned": True,
            })

    total_pipeline = sum(item["amount"] for item in movable_deals)
    target_per_rep = total_pipeline / max(1, len(target_reps))

    # Deterministic greedy balancing respecting max_reassignment_pct cap.
    proposed_pipeline = dict(current_pipeline)
    proposed_deals_cnt = dict(current_deals_cnt)
    max_moves = int(math.floor(len(movable_deals) * (max_reassignment_pct / 100.0)))
    proposals: list[dict[str, Any]] = []

    # First assign unassigned deals to the lowest-loaded rep (doesn't count against disruption cap).
    for item in sorted((m for m in movable_deals if m["unassigned"]), key=lambda x: (-x["amount"], x["dealname"])):
        dest = min(target_reps, key=lambda r: (proposed_pipeline[r], proposed_deals_cnt[r], r))
        proposed_pipeline[dest] += item["amount"]
        proposed_deals_cnt[dest] += 1
        proposals.append({
            "hubspot_id": item["hubspot_id"],
            "dealname": item["dealname"],
            "dimension": item["dimension"],
            "current_owner": "Unassigned",
            "proposed_owner": owner_labels.get(dest, dest),
            "amount": round(item["amount"], 2),
            "reason": "Assign unassigned open opportunity to lowest-loaded territory",
        })

    # Next rebalance from most-overloaded rep to most-underloaded rep up to max_moves.
    assigned_candidates = sorted(
        (m for m in movable_deals if not m["unassigned"]),
        key=lambda x: (-x["amount"], x["dealname"]),
    )
    moves_used = 0
    for item in assigned_candidates:
        if moves_used >= max_moves:
            break
        src = item["current_owner"]
        dest = min(target_reps, key=lambda r: (proposed_pipeline[r], proposed_deals_cnt[r], r))
        if src == dest:
            continue
        if proposed_pipeline[src] <= target_per_rep * 1.05:
            continue
        gap_before = abs(proposed_pipeline[src] - target_per_rep) + abs(proposed_pipeline[dest] - target_per_rep)
        gap_after = (
            abs((proposed_pipeline[src] - item["amount"]) - target_per_rep)
            + abs((proposed_pipeline[dest] + item["amount"]) - target_per_rep)
        )
        if gap_after < gap_before:
            proposed_pipeline[src] -= item["amount"]
            proposed_deals_cnt[src] -= 1
            proposed_pipeline[dest] += item["amount"]
            proposed_deals_cnt[dest] += 1
            moves_used += 1
            proposals.append({
                "hubspot_id": item["hubspot_id"],
                "dealname": item["dealname"],
                "dimension": item["dimension"],
                "current_owner": owner_labels.get(src, src),
                "proposed_owner": owner_labels.get(dest, dest),
                "amount": round(item["amount"], 2),
                "reason": "Rebalance overloaded book toward target territory quota capacity",
            })

    def _imbalance_ratio(values: list[float]) -> float | None:
        positive = sorted(v for v in values if v > 0)
        if not positive:
            return None
        med = positive[len(positive) // 2]
        return round(positive[-1] / med, 2) if med > 0 else None

    cur_ratio = _imbalance_ratio(list(current_pipeline.values()))
    prop_ratio = _imbalance_ratio(list(proposed_pipeline.values()))

    summary_rows = [
        {
            "rep": owner_labels.get(rk, rk),
            "rep_email": rk,
            "current_deals": current_deals_cnt[rk],
            "current_pipeline": round(current_pipeline[rk], 2),
            "proposed_deals": proposed_deals_cnt[rk],
            "proposed_pipeline": round(proposed_pipeline[rk], 2),
            "delta_pipeline": round(proposed_pipeline[rk] - current_pipeline[rk], 2),
            "vs_target_pct": round(((proposed_pipeline[rk] / target_per_rep) - 1.0) * 100.0, 1) if target_per_rep > 0 else 0.0,
        }
        for rk in sorted(target_reps, key=lambda r: (-proposed_pipeline[r], r))
    ]
    dim_rows = [
        {
            "dimension": b["dimension"],
            "open_deals": b["open_deals"],
            "open_pipeline": round(b["open_pipeline"], 2),
            "share_pct": round((b["open_pipeline"] / total_pipeline) * 100.0, 1) if total_pipeline > 0 else 0.0,
        }
        for b in sorted(dim_buckets.values(), key=lambda x: (-x["open_pipeline"], x["dimension"]))
    ]
    reassigned_pct = round((moves_used / max(1, len(movable_deals))) * 100.0, 1)

    headline = (
        f"{len(target_reps)} territories · target {sym}{target_per_rep:,.0f}/rep · "
        f"imbalance {cur_ratio or 'n/a'}x -> {prop_ratio or 'n/a'}x "
        f"({len(proposals)} proposed move(s), {reassigned_pct:.1f}% book churn)."
    )
    dim_title = {
        "state": "State",
        "industry": "Industry",
        "segment": "Segment",
        "dealtype": "Deal Type",
        "owner_email": "Owner",
    }.get(effective_balance_dim, effective_balance_dim.title())

    return {
        "status": "ok",
        "headline": headline,
        "as_of": as_of_date.isoformat(),
        "outputs": [
            {
                "id": "territory_summary",
                "title": "Territory Load & Proposed Balance",
                "columns": [
                    "rep", "rep_email", "current_deals", "current_pipeline",
                    "proposed_deals", "proposed_pipeline", "delta_pipeline", "vs_target_pct",
                ],
                "rows": summary_rows,
                "row_count": len(summary_rows),
            },
            {
                "id": "dimension_breakdown",
                "title": f"Open Pipeline by {dim_title}",
                "columns": ["dimension", "open_deals", "open_pipeline", "share_pct"],
                "rows": dim_rows,
                "row_count": len(dim_rows),
            },
            {
                "id": "reassignment_proposals",
                "title": "Proposed Reassignments",
                "columns": ["hubspot_id", "dealname", "dimension", "current_owner", "proposed_owner", "amount", "reason"],
                "rows": proposals,
                "row_count": len(proposals),
            },
        ],
        "diagnostics": {
            "status": "ok",
            "rep_count": len(target_reps),
            "active_rep_count": len(active_rep_keys),
            "target_pipeline_per_rep": round(target_per_rep, 2),
            "current_imbalance_ratio": cur_ratio,
            "proposed_imbalance_ratio": prop_ratio,
            "reassigned_pct": reassigned_pct,
            "effective_balance_dimension": effective_balance_dim,
            "fiscal_year_start_month": fy_start_month,
            "revenue_field": rev_field,
            "currency_code": currency_code,
            "history_syncing": history_syncing,
            "applied_config": cfg,
        },
        "deal_ids": referenced_ids,
    }


# ---------------------------------------------------------------------------
# Default Configs, Views, Scenarios, Workflows & Registry
# ---------------------------------------------------------------------------
