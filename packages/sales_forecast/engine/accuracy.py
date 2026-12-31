"""Longitudinal human forecast accuracy engine (MAPE, signed bias, commit hit rate, override value-add)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from forkops_core.packages.engine_helpers import stage_class, to_date
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    normalize_period_unit,
    period_label_for_unit,
    period_ordinal,
)

from .hierarchy import descendant_node_keys, index_children, normalize_email
from .rollup import ZERO, _dec, _dec_opt, _r2, _submission_primary_call


def compute_forecast_accuracy(
    *,
    program: Mapping[str, Any],
    nodes: Sequence[Mapping[str, Any]],
    locked_cycles: Sequence[Mapping[str, Any]],
    submissions_by_cycle: Mapping[str, Mapping[str, Mapping[str, Any]]],
    deals: Sequence[Mapping[str, Any]],
    as_of_date: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    period_unit: str = "quarter",
) -> dict[str, Any]:
    """Measure forecast accuracy across completed fiscal periods with locked cycles.

    Returns exact MAPE, signed bias % (positive = over-caller, negative = sandbagger),
    commit hit rate (actual >= commit), and manager override value-add %
    (abs_error(children_rollup) - abs_error(submitted_call)).
    """
    primary_cat = str(program.get("primary_call_category") or "most_likely").strip().lower()
    unit = normalize_period_unit(period_unit)
    cur_ord = period_ordinal(as_of_date, unit=unit, fy_start_month=fy_start_month)

    children_map = index_children(nodes)
    node_by_key = {str(n["node_key"]): n for n in nodes}

    # Map each node_key -> set of rep owner_emails in its subtree
    subtree_owners: dict[str, set[str]] = {}
    for nk in node_by_key:
        desc_keys = descendant_node_keys(nk, children_map)
        owners = {
            em
            for dk in desc_keys
            if (n := node_by_key.get(dk)) is not None
            and n.get("node_type") == "rep"
            and (em := normalize_email(n.get("owner_email"))) is not None
        }
        subtree_owners[nk] = owners

    # Actual final closed-won bookings per (fiscal_period, owner_email) for completed periods of matching grain
    actual_by_period_owner: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    completed_periods: set[str] = set()
    for d in deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"))
        if cdate is None:
            continue
        if period_ordinal(cdate, unit=unit, fy_start_month=fy_start_month) >= cur_ord:
            continue
        fp_lbl = period_label_for_unit(cdate, unit=unit, fy_start_month=fy_start_month)
        completed_periods.add(fp_lbl)
        em = normalize_email(d.get("owner_email"))
        if em:
            actual_by_period_owner[(fp_lbl, em)] += _dec(d.get("amount"))

    rows: list[dict[str, Any]] = []
    abs_errors: list[float] = []
    signed_biases: list[float] = []
    commit_checks = 0
    commit_hits = 0
    override_value_adds: list[float] = []

    for cyc in sorted(
        locked_cycles,
        key=lambda c: (str(c.get("fiscal_period") or ""), int(c.get("cycle_week_index") or 0), str(c.get("cycle_key") or "")),
    ):
        if str(cyc.get("status") or "").lower() != "locked":
            continue
        fp = str(cyc.get("fiscal_period") or "").strip()
        if fp not in completed_periods:
            continue
        cid = str(cyc.get("cycle_id") or "")
        subs = submissions_by_cycle.get(cid, {})
        week_idx = int(cyc.get("cycle_week_index") or 1)

        for nk, sub in sorted(subs.items(), key=lambda kv: (int(node_by_key.get(kv[0], {}).get("layer_depth") or 0), kv[0])):
            node = node_by_key.get(nk)
            if node is None:
                continue
            owners = subtree_owners.get(nk, set())
            actual = sum((actual_by_period_owner.get((fp, em), ZERO) for em in owners), ZERO)
            call_amt = _submission_primary_call(sub, primary_cat)
            if call_amt is None:
                continue

            commit_amt = _dec_opt(sub.get("commit_amount"))
            children_rollup = (
                _dec_opt(sub.get("children_rollup_commit"))
                if primary_cat == "commit"
                else (
                    _dec_opt(sub.get("children_rollup_best_case"))
                    if primary_cat == "best_case"
                    else _dec_opt(sub.get("children_rollup_most_likely"))
                )
            )

            abs_err_pct: float | None = None
            bias_pct: float | None = None
            override_va_pct: float | None = None

            if actual > ZERO:
                signed_ratio = float(((call_amt - actual) / actual) * Decimal("100"))
                bias_pct = round(signed_ratio, 1)
                abs_err_pct = round(abs(signed_ratio), 1)
                abs_errors.append(abs_err_pct)
                signed_biases.append(bias_pct)

                if node.get("node_type") == "rollup" and children_rollup is not None:
                    child_abs_err = abs(float(((children_rollup - actual) / actual) * Decimal("100")))
                    override_va_pct = round(child_abs_err - abs_err_pct, 1)
                    override_value_adds.append(override_va_pct)

            commit_hit_label = "n/a"
            if commit_amt is not None:
                commit_checks += 1
                hit = actual >= commit_amt
                if hit:
                    commit_hits += 1
                commit_hit_label = "yes" if hit else "no"

            rows.append({
                "fiscal_period": fp,
                "cycle_key": str(cyc.get("cycle_key") or ""),
                "cycle_week_index": week_idx,
                "node_key": nk,
                "display_name": str(node.get("display_name") or nk),
                "layer_depth": int(node.get("layer_depth") or 0),
                "layer_label": str(node.get("layer_label") or ""),
                "actual_closed_won": _r2(actual),
                "submitted_call": _r2(call_amt),
                "commit_amount": _r2(commit_amt),
                "children_rollup_call": _r2(children_rollup),
                "abs_error_pct": abs_err_pct,
                "signed_bias_pct": bias_pct,
                "commit_hit": commit_hit_label,
                "override_value_add_pct": override_va_pct,
            })

    if not rows:
        return {
            "status": "cannot_compute",
            "rows": [],
            "overall_mape_pct": None,
            "overall_bias_pct": None,
            "commit_hit_rate_pct": None,
            "avg_override_value_add_pct": None,
            "completed_checkpoints": 0,
        }

    return {
        "status": "ok",
        "rows": rows,
        "overall_mape_pct": round(sum(abs_errors) / len(abs_errors), 1) if abs_errors else None,
        "overall_bias_pct": round(sum(signed_biases) / len(signed_biases), 1) if signed_biases else None,
        "commit_hit_rate_pct": round((commit_hits / commit_checks) * 100.0, 1) if commit_checks else None,
        "avg_override_value_add_pct": (
            round(sum(override_value_adds) / len(override_value_adds), 1) if override_value_adds else None
        ),
        "completed_checkpoints": len(rows),
    }
