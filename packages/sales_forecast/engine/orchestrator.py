"""Deterministic composite orchestration helpers for sales_forecast@v1."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.engine_helpers import fiscal_quarter_label, stage_class, to_date
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds

from ._history import _deal_state_as_of
from .cadence import parse_timestamp
from .rollup import _dec_opt, _submission_primary_call
from .steps import order_deal_trace

ZERO = Decimal("0")
TWO_DP = Decimal("0.01")


def _dec(val: Any) -> Decimal:
    if val is None or isinstance(val, bool):
        return ZERO
    if isinstance(val, Decimal):
        return val if val.is_finite() else ZERO
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else ZERO
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _r2(val: Decimal | float | int | None) -> float | None:
    if val is None:
        return None
    d = _dec(val) if not isinstance(val, Decimal) else val
    if not d.is_finite():
        return None
    return float(d.quantize(TWO_DP, rounding=ROUND_HALF_UP))


def _fmt_money(amount: Decimal | float, sym: str = "$") -> str:
    d = _dec(amount)
    abs_val = abs(d)
    sign = "-" if d < ZERO else ""
    if abs_val >= Decimal("1000000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000000')):.2f}M"
    if abs_val >= Decimal("1000"):
        return f"{sign}{sym}{float(abs_val / Decimal('1000')):.1f}K"
    return f"{sign}{sym}{float(abs_val):,.0f}"


# ---------------------------------------------------------------------------
# 1. Exact Since-Last-Call / Trailing-7d Movement Bridge ("What moved")
# ---------------------------------------------------------------------------

def resolve_movement_window(
    *,
    fiscal_period: str,
    as_of_date: date,
    cycles: Sequence[Mapping[str, Any]],
    movement_window_mode: str = "since_last_locked_cycle",
) -> tuple[date, str, str | None]:
    """Resolve `(window_start, window_label, prior_locked_cycle_key)` deterministically."""
    window_start = as_of_date - timedelta(days=7)
    window_label = f"Trailing 7d ({window_start.isoformat()} -> {as_of_date.isoformat()})"
    prior_locked_cycle_key: str | None = None

    if str(movement_window_mode or "").strip().lower() == "since_last_locked_cycle":
        locked_candidates: list[tuple[date, str]] = []
        for c in cycles:
            if str(c.get("status") or "").lower() != "locked":
                continue
            if str(c.get("fiscal_period") or "") != fiscal_period:
                continue
            l_ts = parse_timestamp(c.get("locked_at")) or parse_timestamp(c.get("final_due_at"))
            if l_ts is not None:
                l_day = l_ts.date()
                if l_day < as_of_date:
                    locked_candidates.append((l_day, str(c.get("cycle_key") or "")))
        if locked_candidates:
            locked_candidates.sort(key=lambda x: x[0], reverse=True)
            window_start, prior_locked_cycle_key = locked_candidates[0]
            window_label = f"Since locked cycle {prior_locked_cycle_key} ({window_start.isoformat()} -> {as_of_date.isoformat()})"
    return window_start, window_label, prior_locked_cycle_key


def compute_call_movement(
    *,
    deals: Sequence[Mapping[str, Any]],
    history_by_deal: Mapping[str, Mapping[str, list[tuple[date, str]]]],
    fiscal_period: str,
    as_of_date: date,
    cycles: Sequence[Mapping[str, Any]],
    movement_window_mode: str = "since_last_locked_cycle",
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    sym: str = "$",
    start_deals_pit: Sequence[Mapping[str, Any]] | None = None,
    end_deals_pit: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Compute exact Decimal pipeline movement bridge & per-deal What-Moved deltas."""
    q_start, q_end = period_bounds(fiscal_period, fy_start_month=fy_start_month)
    window_start, window_label, prior_locked_cycle_key = resolve_movement_window(
        fiscal_period=fiscal_period,
        as_of_date=as_of_date,
        cycles=cycles,
        movement_window_mode=movement_window_mode,
    )

    buckets: dict[str, Decimal] = {
        "start_open": ZERO,
        "new": ZERO,
        "expanded": ZERO,
        "pulled_in": ZERO,
        "slipped_out": ZERO,
        "contracted": ZERO,
        "closed_lost": ZERO,
        "closed_won": ZERO,
        "end_open": ZERO,
    }
    counts: dict[str, int] = {k: 0 for k in buckets}
    per_deal_movement: dict[str, dict[str, Any]] = {}

    use_pit = start_deals_pit is not None and end_deals_pit is not None
    if use_pit:
        start_by_id = {
            str(d.get("hubspot_id") or ""): d
            for d in (start_deals_pit or ())
            if str(d.get("hubspot_id") or "")
        }
        end_by_id = {
            str(d.get("hubspot_id") or ""): d
            for d in (end_deals_pit or ())
            if str(d.get("hubspot_id") or "")
        }
        iter_items: list[tuple[str, date | None, tuple[bool, str, date | None, Decimal], tuple[bool, str, date | None, Decimal]]] = []
        for hid in sorted(set(start_by_id) | set(end_by_id)):
            sd = start_by_id.get(hid)
            ed = end_by_id.get(hid)
            created = to_date((ed or sd or {}).get("createdate"))
            if sd is not None:
                s_amt_raw = sd["calibrated_amount"] if sd.get("calibrated_amount") is not None else sd.get("amount")
                s_state = (True, stage_class(sd.get("dealstage")), to_date(sd.get("closedate")), _dec(s_amt_raw))
            else:
                s_state = (False, "uncreated", None, ZERO)
            if ed is not None:
                e_amt_raw = ed["calibrated_amount"] if ed.get("calibrated_amount") is not None else ed.get("amount")
                e_state = (True, stage_class(ed.get("dealstage")), to_date(ed.get("closedate")), _dec(e_amt_raw))
            else:
                e_state = (False, "deleted", None, ZERO)
            iter_items.append((hid, created, s_state, e_state))
        movement_basis = "deal_timeline"
    else:
        iter_items = []
        for deal in deals:
            hid = str(deal.get("hubspot_id") or "")
            hist = history_by_deal.get(hid, {})
            created = to_date(deal.get("createdate"))
            s_state = _deal_state_as_of(deal, hist, window_start)
            e_state = _deal_state_as_of(deal, hist, as_of_date)
            iter_items.append((hid, created, s_state, e_state))
        movement_basis = "history_stream"

    for hid, created, (s_exists, s_sc, s_cd, s_amt), (e_exists, e_sc, e_cd, e_amt) in iter_items:

        in_start = s_exists and s_sc == "open" and s_cd is not None and q_start <= s_cd <= q_end
        in_end_open = e_exists and e_sc == "open" and e_cd is not None and q_start <= e_cd <= q_end
        in_end_won = e_exists and e_sc == "closed_won" and e_cd is not None and q_start <= e_cd <= q_end
        in_end_lost = e_exists and e_sc == "closed_lost" and e_cd is not None and q_start <= e_cd <= q_end

        if in_start:
            buckets["start_open"] += s_amt
            counts["start_open"] += 1

        if in_end_open:
            buckets["end_open"] += e_amt
            counts["end_open"] += 1
            if in_start:
                if e_amt > s_amt:
                    diff = e_amt - s_amt
                    buckets["expanded"] += diff
                    counts["expanded"] += 1
                    per_deal_movement[hid] = {
                        "bucket": "expanded",
                        "delta": _r2(diff) or 0.0,
                        "note": f"Expanded +{_fmt_money(diff, sym)} ({_fmt_money(s_amt, sym)} -> {_fmt_money(e_amt, sym)})",
                    }
                elif e_amt < s_amt:
                    diff = s_amt - e_amt
                    buckets["contracted"] += diff
                    counts["contracted"] += 1
                    per_deal_movement[hid] = {
                        "bucket": "contracted",
                        "delta": _r2(-diff) or 0.0,
                        "note": f"Contracted -{_fmt_money(diff, sym)} ({_fmt_money(s_amt, sym)} -> {_fmt_money(e_amt, sym)})",
                    }
            else:
                if created is not None and created > window_start:
                    buckets["new"] += e_amt
                    counts["new"] += 1
                    per_deal_movement[hid] = {
                        "bucket": "new",
                        "delta": _r2(e_amt) or 0.0,
                        "note": f"New deal added (+{_fmt_money(e_amt, sym)})",
                    }
                else:
                    buckets["pulled_in"] += e_amt
                    counts["pulled_in"] += 1
                    per_deal_movement[hid] = {
                        "bucket": "pulled_in",
                        "delta": _r2(e_amt) or 0.0,
                        "note": f"Pulled into {fiscal_period} (+{_fmt_money(e_amt, sym)})",
                    }
        elif in_end_won:
            # Only book if newly won during window (not already closed_won at window_start)
            already_won = s_exists and s_sc == "closed_won" and s_cd is not None and q_start <= s_cd <= q_end
            if not already_won:
                buckets["closed_won"] += e_amt
                counts["closed_won"] += 1
                if in_start:
                    if e_amt > s_amt:
                        buckets["expanded"] += e_amt - s_amt
                        counts["expanded"] += 1
                    elif e_amt < s_amt:
                        buckets["contracted"] += s_amt - e_amt
                        counts["contracted"] += 1
                else:
                    if created is not None and created > window_start:
                        buckets["new"] += e_amt
                        counts["new"] += 1
                    else:
                        buckets["pulled_in"] += e_amt
                        counts["pulled_in"] += 1
                per_deal_movement[hid] = {
                    "bucket": "closed_won",
                    "delta": _r2(-e_amt) or 0.0,
                    "note": f"Closed won ({_fmt_money(e_amt, sym)})",
                }
        elif in_end_lost:
            already_lost = s_exists and s_sc == "closed_lost" and s_cd is not None and q_start <= s_cd <= q_end
            if not already_lost:
                buckets["closed_lost"] += e_amt
                counts["closed_lost"] += 1
                if in_start:
                    if e_amt > s_amt:
                        buckets["expanded"] += e_amt - s_amt
                        counts["expanded"] += 1
                    elif e_amt < s_amt:
                        buckets["contracted"] += s_amt - e_amt
                        counts["contracted"] += 1
                else:
                    if created is not None and created > window_start:
                        buckets["new"] += e_amt
                        counts["new"] += 1
                    else:
                        buckets["pulled_in"] += e_amt
                        counts["pulled_in"] += 1
                per_deal_movement[hid] = {
                    "bucket": "closed_lost",
                    "delta": _r2(-e_amt) or 0.0,
                    "note": f"Closed lost (-{_fmt_money(e_amt, sym)})",
                }
        elif in_start:
            buckets["slipped_out"] += s_amt
            counts["slipped_out"] += 1
            per_deal_movement[hid] = {
                "bucket": "slipped_out",
                "delta": _r2(-s_amt) or 0.0,
                "note": f"Slipped out of {fiscal_period} (-{_fmt_money(s_amt, sym)})",
            }

    # Exact Decimal identity verification
    lhs = (
        buckets["start_open"]
        + buckets["new"]
        + buckets["expanded"]
        + buckets["pulled_in"]
        - buckets["slipped_out"]
        - buckets["contracted"]
        - buckets["closed_lost"]
        - buckets["closed_won"]
    )
    assert lhs == buckets["end_open"], f"Call movement bridge mismatch: {lhs} != {buckets['end_open']}"

    step_defs = [
        ("start_open", "Prior Open Pipeline", "start", Decimal("1")),
        ("new", "New Created", "delta", Decimal("1")),
        ("expanded", "Expanded", "delta", Decimal("1")),
        ("pulled_in", "Pulled In", "delta", Decimal("1")),
        ("slipped_out", "Slipped Out", "delta", Decimal("-1")),
        ("contracted", "Contracted", "delta", Decimal("-1")),
        ("closed_lost", "Closed Lost", "delta", Decimal("-1")),
        ("closed_won", "Closed Won", "delta", Decimal("-1")),
        ("end_open", "Current Open Pipeline", "total", Decimal("1")),
    ]
    rows = [
        {
            "step_id": sid,
            "step": label,
            "amount": _r2(buckets[sid] * sign) or 0.0,
            "gross_amount": _r2(buckets[sid]) or 0.0,
            "deal_count": counts[sid],
            "step_type": stype,
        }
        for sid, label, stype, sign in step_defs
    ]
    meta = {
        "window_start": window_start.isoformat(),
        "window_end": as_of_date.isoformat(),
        "window_label": window_label,
        "prior_locked_cycle_key": prior_locked_cycle_key,
        "basis": movement_basis,
        "net_open_change": _r2(buckets["end_open"] - buckets["start_open"]) or 0.0,
        "closed_won_in_window": _r2(buckets["closed_won"]) or 0.0,
        "slipped_out_in_window": _r2(buckets["slipped_out"]) or 0.0,
    }
    return rows, per_deal_movement, meta


# ---------------------------------------------------------------------------
# 2. Prioritized Agenda Queue (Deterministic Inspection Priority Score)
# ---------------------------------------------------------------------------

def build_agenda_queue(
    *,
    hierarchy_rows: Sequence[Mapping[str, Any]],
    human_vs_model_rows: Sequence[Mapping[str, Any]],
    rep_play_matrix: Sequence[Mapping[str, Any]],
    ranked_plays: Sequence[Mapping[str, Any]],
    agenda_weights: Mapping[str, Any],
    sym: str = "$",
) -> list[dict[str, Any]]:
    w_model = _dec(agenda_weights.get("model_gap_weight", 1.0))
    w_wow = _dec(agenda_weights.get("wow_drop_weight", 1.5))
    w_risk = _dec(agenda_weights.get("risk_weight", 1.0))
    overdue_bonus = _dec(agenda_weights.get("overdue_bonus", 50000.0))

    hvm_by_node = {str(r.get("node_key") or ""): r for r in human_vs_model_rows}
    rep_play_by_email = {str(r.get("owner_email") or "").strip().lower(): r for r in rep_play_matrix}

    # Build subtree owner sets so rollup nodes inherit their team's active plays & dollars_at_risk!
    children_by_parent: dict[str, list[str]] = defaultdict(list)
    node_by_key: dict[str, Mapping[str, Any]] = {}
    for row in hierarchy_rows:
        nk = str(row.get("node_key") or "")
        node_by_key[nk] = row
        pk = row.get("parent_node_key")
        if pk:
            children_by_parent[str(pk)].append(nk)

    def _subtree_emails(nk: str) -> set[str]:
        out: set[str] = set()
        node = node_by_key.get(nk)
        if node and node.get("owner_email"):
            out.add(str(node["owner_email"]).strip().lower())
        for ch in children_by_parent.get(nk, ()):
            out |= _subtree_emails(ch)
        return out

    scored: list[tuple[Decimal, int, str, dict[str, Any]]] = []
    for dfs_idx, row in enumerate(hierarchy_rows):
        nk = str(row.get("node_key") or "")
        dname = str(row.get("display_name") or nk).strip()
        layer_depth = int(row.get("layer_depth") or 0)
        layer_label = str(row.get("layer_label") or "")
        sub_status = str(row.get("submission_status") or "pending")
        em = str(row.get("owner_email") or "").strip().lower()

        hvm = hvm_by_node.get(nk, {})
        human_call = _dec(row.get("submitted_call"))
        raw_model_p50 = hvm.get("model_p50") if hvm else row.get("model_p50")
        model_p50: Decimal | None = _dec(raw_model_p50) if raw_model_p50 is not None else None
        raw_hvm_delta = hvm.get("variance_dollars") if hvm else None
        hvm_delta: Decimal | None = (
            _dec(raw_hvm_delta)
            if raw_hvm_delta is not None
            else ((human_call - model_p50) if model_p50 is not None else None)
        )
        wow_delta = _dec(row.get("wow_delta")) if row.get("wow_delta") is not None else ZERO
        override_delta = _dec(row.get("manager_override_delta")) if row.get("manager_override_delta") is not None else ZERO

        # Aggregate active plays & dollars_at_risk across node's subtree
        subtree_ems = _subtree_emails(nk)
        play_cnt = 0
        risk_dollars = ZERO
        top_play_headline = ""
        if row.get("node_type") == "rep" and em in rep_play_by_email:
            rp = rep_play_by_email[em]
            play_cnt = int(rp.get("active_plays") or 0)
            risk_dollars = _dec(rp.get("dollars_at_risk"))
            for p in ranked_plays:
                if str(p.get("owner_scope") or "").strip().lower() == em:
                    top_play_headline = str(p.get("headline") or "")
                    break
        else:
            seen_pids: set[str] = set()
            for p in ranked_plays:
                scope = str(p.get("owner_scope") or "").strip().lower()
                if scope in subtree_ems or (layer_depth == 0 and scope == "team"):
                    pid = str(p.get("play_id") or "")
                    if pid in seen_pids:
                        continue
                    seen_pids.add(pid)
                    play_cnt += 1
                    if str(p.get("category") or "") in {"close_now", "de_risk"}:
                        risk_dollars += _dec(p.get("dollar_impact"))
                    if not top_play_headline:
                        top_play_headline = str(p.get("headline") or "")

        is_urgent_status = sub_status in {"overdue", "stale_rollup"}
        wow_drop = max(ZERO, -wow_delta)
        score = (
            w_model * abs(hvm_delta or ZERO)
            + w_wow * wow_drop
            + w_risk * risk_dollars
            + (overdue_bonus if is_urgent_status else ZERO)
        )

        # Build sharp top_inspection_focus
        focus_parts: list[str] = []
        if sub_status == "stale_rollup":
            focus_parts.append("Stale roll-up (child updated after submit)")
        elif sub_status == "overdue":
            focus_parts.append("Overdue submission")
        if hvm_delta is not None and abs(hvm_delta) >= Decimal("10000"):
            dir_lbl = "above" if hvm_delta > ZERO else "below"
            focus_parts.append(f"{_fmt_money(abs(hvm_delta), sym)} {dir_lbl} Model P50")
        if wow_drop >= Decimal("10000"):
            focus_parts.append(f"WoW drop -{_fmt_money(wow_drop, sym)}")
        if risk_dollars > ZERO:
            focus_parts.append(f"{_fmt_money(risk_dollars, sym)} at risk ({play_cnt} play{'s' if play_cnt != 1 else ''})")
        if not focus_parts:
            focus_parts.append(top_play_headline or "On track — quick confirmation check")

        entry = {
            "priority_rank": 0,
            "priority_score": _r2(score) or 0.0,
            "node_key": nk,
            "display_name": dname,
            "layer_depth": layer_depth,
            "layer_label": layer_label,
            "owner_email": em,
            "submission_status": sub_status,
            "quota": _r2(_dec(row.get("quota"))) if row.get("quota") is not None else None,
            "quota_basis": row.get("quota_basis"),
            "children_quota_sum": row.get("children_quota_sum"),
            "quota_buffer": row.get("quota_buffer"),
            "closed_won_qtd": _r2(_dec(row.get("closed_won_qtd"))) or 0.0,
            "human_call": _r2(human_call) or 0.0,
            "model_p50": _r2(model_p50) if model_p50 is not None else None,
            "human_vs_model_delta": _r2(hvm_delta) if hvm_delta is not None else None,
            "wow_delta": _r2(wow_delta) if row.get("wow_delta") is not None else None,
            "manager_override_delta": _r2(override_delta) or 0.0,
            "active_play_count": play_cnt,
            "dollars_at_risk": _r2(risk_dollars) or 0.0,
            "top_inspection_focus": " · ".join(focus_parts[:3]),
            "parent_node_key": row.get("parent_node_key"),
            "node_type": str(row.get("node_type") or "rep"),
            "dfs_order": dfs_idx,
            "commit_amount": _r2(_dec(row.get("commit_amount"))) if row.get("commit_amount") is not None else None,
            "most_likely_amount": _r2(_dec(row.get("most_likely_amount"))) if row.get("most_likely_amount") is not None else None,
            "best_case_amount": _r2(_dec(row.get("best_case_amount"))) if row.get("best_case_amount") is not None else None,
            "children_rollup_commit": _r2(_dec(row.get("children_rollup_commit"))) if row.get("children_rollup_commit") is not None else None,
            "children_rollup_most_likely": _r2(_dec(row.get("children_rollup_most_likely"))) if row.get("children_rollup_most_likely") is not None else None,
            "children_rollup_best_case": _r2(_dec(row.get("children_rollup_best_case"))) if row.get("children_rollup_best_case") is not None else None,
            "children_rollup_call": _r2(_dec(row.get("children_rollup_call"))) if row.get("children_rollup_call") is not None else None,
            "children_submitted_count": int(row.get("children_submitted_count") or 0),
            "children_total_count": int(row.get("children_total_count") or 0),
            "hubspot_bottom_up": _r2(_dec(row.get("hubspot_bottom_up"))) if row.get("hubspot_bottom_up") is not None else None,
            "due_at": row.get("due_at"),
            "rationale": str(row.get("rationale") or ""),
            "call_source": str(row.get("call_source") or ""),
            "submission_version": int(row.get("submission_version") or 0),
            "has_submission": bool(row.get("has_submission")),
            "is_fallback": bool(row.get("is_fallback")),
            "has_assessment": bool(row.get("has_assessment")),
            "submitted_at": row.get("submitted_at"),
            "model_p10": row.get("model_p10"),
            "model_median": row.get("model_median"),
            "model_p90": row.get("model_p90"),
            "top_deal_share_pct": row.get("top_deal_share_pct"),
            "open_deal_count": row.get("open_deal_count"),
            "range_shape": row.get("range_shape"),
            "claude_thread_url": row.get("claude_thread_url"),
            "has_claude_thread": bool(row.get("has_claude_thread")),
            "field_insights": list(row.get("field_insights") or ()),
        }
        scored.append((score, layer_depth, nk, entry))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    queue: list[dict[str, Any]] = []
    for idx, (_, _, _, entry) in enumerate(scored, start=1):
        entry["priority_rank"] = idx
        queue.append(entry)
    return queue


# ---------------------------------------------------------------------------
# 3. Deal Inspection Docket (Merges What Moved + ML Risk + Plays + Verdicts)
# ---------------------------------------------------------------------------

def build_deal_inspection_docket(
    *,
    open_in_q_deals: Sequence[Mapping[str, Any]],
    ml_deal_predictions: Sequence[Mapping[str, Any]],
    play_deals: Sequence[Mapping[str, Any]],
    ranked_plays: Sequence[Mapping[str, Any]],
    per_deal_movement: Mapping[str, Mapping[str, Any]],
    verdicts_by_deal: Mapping[str, Mapping[str, Any]],
    owner_labels: Mapping[str, str],
    min_docket_deal_amount: Decimal,
    max_docket_deals: int,
    portal_id: str | None = None,
    deal_traces: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    effective_categories: Mapping[str, str] | None = None,
    custom_risk_flags_by_deal: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    pid = str(portal_id or "").strip()
    ml_by_id = {str(r.get("hubspot_id") or ""): r for r in ml_deal_predictions}
    total_weighted_open = sum((float(r.get("expected_value") or 0.0) for r in ml_deal_predictions), 0.0)
    play_by_id = {str(p.get("play_id") or ""): p for p in ranked_plays}

    plays_for_deal: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = defaultdict(list)
    for pd in play_deals:
        hid = str(pd.get("hubspot_id") or "")
        parent_play = play_by_id.get(str(pd.get("play_id") or ""))
        if hid and parent_play:
            plays_for_deal[hid].append((pd, parent_play))

    candidates: list[tuple[int, Decimal, str, dict[str, Any]]] = []
    for d in open_in_q_deals:
        hid = str(d.get("hubspot_id") or "")
        amt = _dec(d.get("amount"))
        if amt < min_docket_deal_amount and hid not in plays_for_deal and hid not in verdicts_by_deal:
            continue

        ml = ml_by_id.get(hid, {})
        mv = per_deal_movement.get(hid, {})
        verdict = verdicts_by_deal.get(hid, {})
        linked_plays = plays_for_deal.get(hid, [])
        top_pd, top_play = linked_plays[0] if linked_plays else ({}, {})

        risk_flag = str(ml.get("risk_flag") or "on_track")
        mv_bucket = str(mv.get("bucket") or "unchanged")
        em = str(d.get("owner_email") or "").strip().lower()
        oname = str(d.get("owner_name") or owner_labels.get(em, "") or em or "Unassigned")
        cd = to_date(d.get("closedate"))

        urgency = 0
        if linked_plays:
            urgency += 30
        if risk_flag not in {"on_track", ""}:
            urgency += 20
        if mv_bucket in {"slipped_out", "contracted"}:
            urgency += 15
        elif mv_bucket in {"new", "expanded", "pulled_in"}:
            urgency += 5
        if verdict:
            urgency += 10

        inspection_q = (
            str(top_play.get("inspection_question") or "").strip()
            or (
                f"Model flags {risk_flag} ({ml.get('primary_risk_reason')}) — what buyer milestone confirms close by {cd.isoformat() if cd else 'quarter-end'}?"
                if risk_flag not in {"on_track", ""}
                else f"Confirm buyer close plan and paper-process timeline for {d.get('dealname') or hid}."
            )
        )
        rec_action = (
            str(top_play.get("recommended_action") or "").strip()
            or "Verify buyer mutual action plan and confirm forecast category."
        )

        eff_cat = (
            effective_categories[hid]
            if effective_categories is not None and hid in effective_categories
            else str(d.get("forecast_category") or "pipeline")
        )
        raw_trace = (deal_traces or {}).get(hid)
        if raw_trace is None:
            raw_trace = ml.get("calculation_trace")
        calc_trace = order_deal_trace(raw_trace)
        custom_flags = list((custom_risk_flags_by_deal or {}).get(hid) or ())

        row = {
            "docket_rank": 0,
            "hubspot_id": hid,
            "dealname": str(d.get("dealname") or hid),
            "owner_name": oname,
            "owner_email": em,
            "dealstage": str(d.get("dealstage") or "Open"),
            "amount": _r2(amt) or 0.0,
            "close_date": cd.isoformat() if cd else None,
            "hubspot_category": eff_cat,
            "human_category": str(verdict.get("category") or "") or None,
            "human_verdict_note": str(verdict.get("note") or "") or None,
            "win_probability_pct": ml.get("win_probability_pct"),
            "expected_value": ml.get("expected_value"),
            "risk_flag": risk_flag,
            "what_moved_bucket": mv_bucket,
            "what_moved_delta": mv.get("delta", 0.0),
            "what_moved_note": str(mv.get("note") or "No material change"),
            "play_type": str(top_play.get("play_type") or "") or None,
            "signal_detail": str(top_pd.get("signal_detail") or ml.get("primary_risk_reason") or "On track"),
            "inspection_question": inspection_q,
            "recommended_action": rec_action,
            "slip_count": int(ml.get("slip_count") or 0) if ml.get("slip_count") is not None else None,
            "days_in_stage": ml.get("days_in_stage"),
            "concentration_pct": (
                round((float(ml.get("expected_value") or 0.0) / total_weighted_open) * 100.0, 1)
                if total_weighted_open > 0 and ml.get("expected_value") is not None
                else None
            ),
            "hubspot_url": (
                f"https://app.hubspot.com/contacts/{pid}/record/0-3/{hid}"
                if pid and hid.isdigit()
                else None
            ),
            "calculation_trace": calc_trace,
            **({"custom_risk_flags": custom_flags} if custom_flags else {}),
        }
        candidates.append((urgency, amt, hid, row))

    candidates.sort(key=lambda x: (-x[0], -x[1], x[2]))
    docket: list[dict[str, Any]] = []
    for idx, (_, _, _, row) in enumerate(candidates[: max(1, max_docket_deals)], start=1):
        row["docket_rank"] = idx
        docket.append(row)
    return docket


# ---------------------------------------------------------------------------
# 4. Call Decisions & Committed Actions Ledger
# ---------------------------------------------------------------------------

def build_call_decisions_ledger(
    *,
    current_cycle_submissions: Sequence[Mapping[str, Any]],
    visible_node_keys: set[str],
    node_display_by_key: Mapping[str, str],
    primary_call_category: str = "most_likely",
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Extract live call overrides, deal verdicts, and committed follow-up call_actions."""
    entries: list[dict[str, Any]] = []
    verdicts_by_deal: dict[str, dict[str, Any]] = {}
    primary_cat = str(primary_call_category or "most_likely").strip().lower()
    kids_field = (
        "children_rollup_commit"
        if primary_cat == "commit"
        else ("children_rollup_best_case" if primary_cat == "best_case" else "children_rollup_most_likely")
    )

    for sub in sorted(
        current_cycle_submissions,
        key=lambda s: (str(s.get("submitted_at") or ""), str(s.get("node_key") or "")),
        reverse=True,
    ):
        nk = str(sub.get("node_key") or "")
        if nk not in visible_node_keys:
            continue
        dname = node_display_by_key.get(nk, nk)
        sub_at = str(sub.get("submitted_at") or "")
        sub_by = str(sub.get("submitted_by_email") or "")
        src = str(sub.get("source") or "human_mcp")

        # 1. Call override or manager override rationale
        call_amt = _submission_primary_call(sub, primary_cat)
        kids_amt = _dec_opt(sub.get(kids_field))
        override_delta = (call_amt - kids_amt) if (call_amt is not None and kids_amt is not None) else None
        if src == "call_override" or sub.get("rationale") or (override_delta is not None and override_delta != ZERO):
            entries.append({
                "entry_type": "call_override" if src == "call_override" else "forecast_rationale",
                "action_id": "",
                "node_key": nk,
                "display_name": dname,
                "owner_email": sub_by,
                "hubspot_id": "",
                "category": src,
                "amount": _r2(override_delta if override_delta is not None else call_amt),
                "due_date": None,
                "status": "recorded",
                "detail": str(sub.get("rationale") or f"Submitted call override ({src})"),
                "recorded_at": sub_at,
            })

        # 2. Deal verdicts (strictly stored in ForkOps, never HubSpot)
        for v in sub.get("deal_verdicts") or ():
            if not isinstance(v, Mapping):
                continue
            hid = str(v.get("hubspot_id") or "").strip()
            if not hid:
                continue
            if hid not in verdicts_by_deal:
                verdicts_by_deal[hid] = dict(v)
            entries.append({
                "entry_type": "deal_verdict",
                "action_id": "",
                "node_key": nk,
                "display_name": dname,
                "owner_email": sub_by,
                "hubspot_id": hid,
                "category": str(v.get("category") or v.get("risk_status") or "reviewed"),
                "amount": None,
                "due_date": str(v.get("expected_close_date") or "") or None,
                "status": str(v.get("risk_status") or "confirmed"),
                "detail": str(v.get("note") or f"Deal verdict recorded ({v.get('category') or 'reviewed'})"),
                "recorded_at": sub_at,
            })

        # 3. Committed call follow-up actions
        for act in sub.get("call_actions") or ():
            if not isinstance(act, Mapping):
                continue
            entries.append({
                "entry_type": "call_action",
                "action_id": str(act.get("id") or ""),
                "node_key": nk,
                "display_name": dname,
                "owner_email": str(act.get("owner_email") or sub_by),
                "hubspot_id": str(act.get("deal_hubspot_id") or act.get("hubspot_id") or ""),
                "category": str(act.get("play_id") or "action"),
                "amount": None,
                "due_date": str(act.get("due_date") or "") or None,
                "status": str(act.get("status") or "open"),
                "detail": str(act.get("action") or ""),
                "recorded_at": sub_at,
            })

        # 4. Lightweight field insights (deal & market/competitive intelligence)
        for ins in sub.get("field_insights") or ():
            if not isinstance(ins, Mapping):
                continue
            note_txt = str(ins.get("note") or "").strip()
            if not note_txt:
                continue
            entries.append({
                "entry_type": "field_insight",
                "action_id": "",
                "node_key": nk,
                "display_name": dname,
                "owner_email": sub_by,
                "hubspot_id": str(ins.get("deal_hubspot_id") or ""),
                "category": str(ins.get("tag") or "general"),
                "amount": None,
                "due_date": None,
                "status": "shared",
                "detail": note_txt,
                "recorded_at": sub_at,
            })

    return entries, verdicts_by_deal


# ---------------------------------------------------------------------------
# 5. Trailing Accuracy & Weekly Stability Panel
# ---------------------------------------------------------------------------

def build_trailing_accuracy_panel(
    *,
    cycles: Sequence[Mapping[str, Any]],
    submissions: Sequence[Mapping[str, Any]],
    root_node_keys: set[str],
    fiscal_period: str,
    human_accuracy_rows: Sequence[Mapping[str, Any]],
    human_summary: Mapping[str, Any],
    ml_summary: Mapping[str, Any],
    ml_backtest: Sequence[Mapping[str, Any]] = (),
    is_org_scope: bool = False,
) -> list[dict[str, Any]]:
    """Last 4 weekly cycles in current quarter + completed-quarter accuracy rows."""
    panel: list[dict[str, Any]] = []

    # Part A: Last 4 weekly cycles in current quarter (call stability)
    q_cycles = sorted(
        [c for c in cycles if str(c.get("fiscal_period") or "") == fiscal_period],
        key=lambda c: (int(c.get("cycle_week_index") or 0), str(c.get("cycle_key") or "")),
    )[-4:]

    subs_by_cycle: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in submissions:
        if s.get("is_current", True):
            subs_by_cycle[str(s.get("cycle_id") or "")].append(s)

    prev_call: Decimal | None = None
    for cyc in q_cycles:
        cid = str(cyc.get("cycle_id") or "")
        c_subs = subs_by_cycle.get(cid, [])
        root_subs = [s for s in c_subs if str(s.get("node_key") or "") in root_node_keys]
        call_sum = sum((_dec(s.get("most_likely_amount")) for s in root_subs if s.get("most_likely_amount") is not None), ZERO)
        commit_sum = sum((_dec(s.get("commit_amount")) for s in root_subs if s.get("commit_amount") is not None), ZERO)
        if is_org_scope and cyc.get("closed_won_at_lock") is not None:
            cw_val: Decimal | None = _dec(cyc.get("closed_won_at_lock"))
        elif root_subs:
            cw_val = sum((_dec(s.get("closed_won_qtd")) for s in root_subs), ZERO)
        else:
            cw_val = None
        wow_d = (call_sum - prev_call) if (prev_call is not None and root_subs) else None
        if root_subs:
            prev_call = call_sum

        panel.append({
            "panel_section": "weekly_stability",
            "fiscal_period": fiscal_period,
            "cycle_label": str(cyc.get("cycle_label") or cyc.get("cycle_key") or ""),
            "cycle_status": str(cyc.get("status") or "open"),
            "human_call": _r2(call_sum) if root_subs else None,
            "commit_amount": _r2(commit_sum) if root_subs else None,
            "actual_or_qtd": _r2(cw_val) if cw_val is not None else None,
            "wow_delta": _r2(wow_d) if wow_d is not None else None,
            "human_mape_pct": None,
            "human_bias_pct": None,
            "model_mape_pct": None,
            "commit_hit_rate_pct": None,
        })

    # Part B: Completed-quarter accuracy summary (root level) + overall summary row
    model_mape_by_quarter: dict[str, float] = {}
    for bt_row in ml_backtest:
        q_lbl = str(bt_row.get("quarter") or "").strip()
        err = bt_row.get("error_pct")
        if q_lbl and err is not None and str(bt_row.get("basis") or "") != "cannot_compute":
            model_mape_by_quarter[q_lbl] = round(abs(float(err)), 1)

    acc_by_period: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in human_accuracy_rows:
        if r.get("abs_error_pct") is not None:
            acc_by_period[str(r.get("fiscal_period") or "")].append(r)

    for fp in sorted(acc_by_period.keys()):
        rows = acc_by_period[fp]
        roots = [r for r in rows if int(r.get("layer_depth") or 0) == 0] or rows
        avg_mape = round(sum(float(r["abs_error_pct"]) for r in roots) / len(roots), 1)
        biases = [float(r["signed_bias_pct"]) for r in roots if r.get("signed_bias_pct") is not None]
        avg_bias = round(sum(biases) / len(biases), 1) if biases else None
        hits = [1.0 if str(r.get("commit_hit")) in {"yes", "True", "true"} else 0.0 for r in roots if r.get("commit_hit") not in (None, "n/a")]
        hit_rate = round(sum(hits) / len(hits) * 100.0, 1) if hits else None
        last_root = roots[-1]
        panel.append({
            "panel_section": "completed_quarter_accuracy",
            "fiscal_period": fp,
            "cycle_label": f"{fp} ({len(roots)} locked chk)",
            "cycle_status": "completed",
            "human_call": last_root.get("submitted_call"),
            "commit_amount": last_root.get("commit_amount"),
            "actual_or_qtd": last_root.get("actual_closed_won"),
            "wow_delta": None,
            "human_mape_pct": avg_mape,
            "human_bias_pct": avg_bias,
            "model_mape_pct": model_mape_by_quarter.get(fp),
            "commit_hit_rate_pct": hit_rate,
        })

    # Always include an explicit overall accuracy benchmark row (honest None when no completed locked quarters exist)
    panel.append({
        "panel_section": "overall_benchmark",
        "fiscal_period": "All Completed",
        "cycle_label": "Trailing Accuracy Benchmark",
        "cycle_status": "ok" if human_summary.get("overall_mape_pct") is not None else "cannot_compute",
        "human_call": None,
        "commit_amount": None,
        "actual_or_qtd": None,
        "wow_delta": None,
        "human_mape_pct": human_summary.get("overall_mape_pct"),
        "human_bias_pct": human_summary.get("overall_bias_pct"),
        "model_mape_pct": ml_summary.get("backtest_mape_pct"),
        "commit_hit_rate_pct": human_summary.get("commit_hit_rate_pct"),
    })
    return panel


# ---------------------------------------------------------------------------
# 6. Full-Quarter Week-by-Week Trajectory & Same-Time Prior-Quarter Benchmark
# ---------------------------------------------------------------------------

def _pct_of(num_d: Decimal | None, den_d: Decimal | None) -> float | None:
    if num_d is None or den_d is None or den_d <= ZERO:
        return None
    return float(((num_d / den_d) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _cov_of(open_d: Decimal | None, won_d: Decimal | None, quota_d: Decimal | None) -> float | None:
    if open_d is None or quota_d is None or quota_d <= ZERO:
        return None
    rem = quota_d - (won_d or ZERO)
    if rem <= ZERO:
        return None
    return float((open_d / rem).quantize(TWO_DP, rounding=ROUND_HALF_UP))


def build_weekly_trajectory(
    *,
    cycles: Sequence[Mapping[str, Any]],
    submissions: Sequence[Mapping[str, Any]],
    root_node_keys: set[str],
    visible_node_keys: set[str],
    node_display_by_key: Mapping[str, str],
    node_meta_by_key: Mapping[str, Mapping[str, Any]],
    fiscal_period: str,
    fy_start_month: int,
    active_cycle_key: str,
    call_brief: Mapping[str, Any],
    live_open_pipeline: Decimal,
    is_org_scope: bool,
    tz: Any,
    primary_call_category: str = "most_likely",
    pit_metrics_fn: Callable[[datetime, str], tuple[Decimal, Decimal] | None] | None = None,
    as_of_date: date | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Compute chronological week-by-week trajectory for the quarter plus same-time prior-quarter comparison."""
    subs_by_cycle: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in submissions:
        if s.get("is_current", True):
            subs_by_cycle[str(s.get("cycle_id") or "")].append(s)

    try:
        fp_q_start, fp_q_end = period_bounds(fiscal_period, fy_start_month=fy_start_month)
    except Exception:
        fp_q_start, fp_q_end = None, None

    live_quota = _dec_opt(call_brief.get("quota"))
    live_won = _dec_opt(call_brief.get("closed_won_qtd")) or ZERO
    live_call = _dec_opt(call_brief.get("human_call"))
    live_wc = _dec_opt(call_brief.get("human_commit"))
    live_bc = _dec_opt(call_brief.get("human_best_case"))
    live_p50 = _dec_opt(call_brief.get("model_p50"))
    live_sub_cnt = int(call_brief.get("submitted_nodes") or 0)
    live_tot_cnt = int(call_brief.get("total_nodes") or max(len(visible_node_keys), 1))
    min_depth = min((int(m.get("layer_depth") or 0) for m in node_meta_by_key.values()), default=0)

    def _cycle_local_date(cyc: Mapping[str, Any], is_live_open: bool, wk_idx: int) -> date | None:
        if is_live_open and as_of_date is not None:
            if fp_q_start is not None and fp_q_end is not None:
                return max(fp_q_start, min(as_of_date, fp_q_end))
            return as_of_date
        ts = parse_timestamp(cyc.get("locked_at")) or parse_timestamp(cyc.get("final_due_at"))
        if ts is not None:
            try:
                return ts.astimezone(tz).date()
            except Exception:
                return ts.date()
        if fp_q_start is not None and fp_q_end is not None:
            span = max(0, (fp_q_end - fp_q_start).days)
            return fp_q_start + timedelta(days=min(max(0, (wk_idx - 1) * 7 + 6), span))
        return None

    def _cycle_date_label(cyc: Mapping[str, Any], is_live_open: bool) -> str:
        if is_live_open:
            return "Live"
        ts = parse_timestamp(cyc.get("locked_at")) or parse_timestamp(cyc.get("final_due_at"))
        if ts is None:
            return ""
        try:
            local_ts = ts.astimezone(tz)
            return f"{local_ts.strftime('%b')} {local_ts.day}"
        except Exception:
            return ""

    def _cycle_leaders(c_subs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        rows: list[tuple[int, str, dict[str, Any]]] = []
        for s in c_subs:
            nk = str(s.get("node_key") or "")
            if nk not in visible_node_keys:
                continue
            meta = node_meta_by_key.get(nk) or {}
            dep = int(meta.get("layer_depth") or 0)
            if dep > min_depth + 1:
                continue
            call_v = _submission_primary_call(s, primary_call_category)
            if call_v is None:
                continue
            nm = str(node_display_by_key.get(nk) or nk)
            rows.append((
                dep,
                nm.lower(),
                {
                    "node_key": nk,
                    "name": nm,
                    "role": str(meta.get("layer_label") or ""),
                    "call": _r2(call_v),
                    "worst": _r2(_dec_opt(s.get("commit_amount"))),
                    "best": _r2(_dec_opt(s.get("best_case_amount"))),
                    "rationale": str(s.get("rationale") or "").strip()[:180],
                },
            ))
        rows.sort(key=lambda x: (x[0], x[1]))
        return [r[2] for r in rows[:8]]

    def _build_cycle_point(cyc: Mapping[str, Any], fp_target: str, is_active: bool) -> dict[str, Any]:
        cid = str(cyc.get("cycle_id") or "")
        ck = str(cyc.get("cycle_key") or "")
        wk_idx = int(cyc.get("cycle_week_index") or 1)
        st = str(cyc.get("status") or "open").lower()
        is_live_open = is_active and st != "locked"
        meta = cyc.get("metadata") if isinstance(cyc.get("metadata"), Mapping) else {}
        snap = meta.get("snapshot") if isinstance(meta.get("snapshot"), Mapping) else {}
        c_subs = subs_by_cycle.get(cid, [])
        root_subs = [s for s in c_subs if str(s.get("node_key") or "") in root_node_keys]
        vis_subs = [s for s in c_subs if str(s.get("node_key") or "") in visible_node_keys]

        if is_live_open:
            won_d: Decimal | None = live_won
            open_d: Decimal | None = live_open_pipeline
            quota_d: Decimal | None = live_quota
            call_d: Decimal | None = live_call
            wc_d: Decimal | None = live_wc
            bc_d: Decimal | None = live_bc
            p50_d: Decimal | None = live_p50
            sub_cnt = live_sub_cnt
            tot_cnt = live_tot_cnt
        else:
            quota_d = (_dec_opt(snap.get("quota")) if is_org_scope else None) or (live_quota if fp_target == fiscal_period else None)
            won_d = _dec_opt(snap.get("closed_won_qtd")) if is_org_scope else None
            if won_d is None and is_org_scope and cyc.get("closed_won_at_lock") is not None:
                won_d = _dec_opt(cyc.get("closed_won_at_lock"))
            if won_d is None and root_subs:
                won_d = sum((_dec(s.get("closed_won_qtd")) for s in root_subs), ZERO)

            open_d = _dec_opt(snap.get("open_pipeline")) if is_org_scope else None
            if (won_d is None or open_d is None) and pit_metrics_fn is not None:
                ts = parse_timestamp(cyc.get("locked_at")) or parse_timestamp(cyc.get("final_due_at"))
                if ts is not None:
                    pit = pit_metrics_fn(ts, fp_target)
                    if pit is not None:
                        if won_d is None:
                            won_d = pit[0]
                        if open_d is None:
                            open_d = pit[1]

            call_d = _dec_opt(snap.get("human_call")) if is_org_scope else None
            wc_d = _dec_opt(snap.get("worst_case")) if is_org_scope else None
            bc_d = _dec_opt(snap.get("best_case")) if is_org_scope else None
            if call_d is None and root_subs:
                call_d = sum((_submission_primary_call(s, primary_call_category) or ZERO for s in root_subs), ZERO)
            if wc_d is None and root_subs:
                wc_d = sum((_dec_opt(s.get("commit_amount")) or ZERO for s in root_subs), ZERO)
            if bc_d is None and root_subs:
                bc_d = sum((_dec_opt(s.get("best_case_amount")) or ZERO for s in root_subs), ZERO)

            p50_d = _dec_opt(snap.get("model_p50")) if is_org_scope else None
            sub_cnt = int(snap.get("submitted_count")) if (is_org_scope and snap.get("submitted_count") is not None) else len(vis_subs)
            tot_cnt = int(snap.get("total_count")) if (is_org_scope and snap.get("total_count") is not None) else live_tot_cnt

        cov = _dec_opt(snap.get("coverage_ratio")) if (not is_live_open and is_org_scope and snap.get("coverage_ratio") is not None) else None
        cov_f = float(cov.quantize(TWO_DP, rounding=ROUND_HALF_UP)) if cov is not None else _cov_of(open_d, won_d, quota_d)
        c_date = _cycle_local_date(cyc, is_live_open, wk_idx) if fp_target == fiscal_period else None
        c_day = (c_date - fp_q_start).days + 1 if (c_date is not None and fp_q_start is not None) else None

        return {
            "cycle_key": ck,
            "cycle_label": str(cyc.get("cycle_label") or f"Week {wk_idx}"),
            "week_index": wk_idx,
            "status": st,
            "is_current": is_active,
            "date_label": _cycle_date_label(cyc, is_live_open),
            "iso_date": c_date.isoformat() if c_date is not None else None,
            "day": c_day,
            "won": _r2(won_d),
            "open_pipeline": _r2(open_d),
            "quota": _r2(quota_d),
            "won_pct": _pct_of(won_d, quota_d),
            "coverage_ratio": cov_f,
            "human_call": _r2(call_d),
            "worst_case": _r2(wc_d),
            "best_case": _r2(bc_d),
            "call_pct": _pct_of(call_d, quota_d),
            "model_p50": _r2(p50_d),
            "wow_delta": None,
            "submitted_count": sub_cnt,
            "total_count": tot_cnt,
            "leaders": _cycle_leaders(c_subs),
        }

    q_cycles = sorted(
        [c for c in cycles if str(c.get("fiscal_period") or "") == fiscal_period],
        key=lambda c: (int(c.get("cycle_week_index") or 0), str(c.get("cycle_key") or "")),
    )

    weeks: list[dict[str, Any]] = []
    seen_active = False
    for cyc in q_cycles:
        ck = str(cyc.get("cycle_key") or "")
        is_act = bool(active_cycle_key and ck == active_cycle_key)
        if is_act:
            seen_active = True
        weeks.append(_build_cycle_point(cyc, fiscal_period, is_act))

    if active_cycle_key and not seen_active:
        act_wk = int(call_brief.get("cycle_week_index") or 1)
        synth = {
            "cycle_id": "",
            "cycle_key": active_cycle_key,
            "cycle_label": str(call_brief.get("cycle_label") or f"Week {act_wk}"),
            "cycle_week_index": act_wk,
            "status": str(call_brief.get("cycle_status") or "open"),
            "final_due_at": call_brief.get("final_due_at"),
            "metadata": {},
        }
        weeks.append(_build_cycle_point(synth, fiscal_period, True))
        weeks.sort(key=lambda r: (int(r["week_index"]), str(r["cycle_key"])))

    prev_call_d: Decimal | None = None
    for row in weeks:
        cur_c = _dec_opt(row.get("human_call"))
        if cur_c is not None:
            if prev_call_d is not None:
                row["wow_delta"] = _r2(cur_c - prev_call_d)
            prev_call_d = cur_c

    # Same-time prior-quarter benchmark (matching week_index within ±1 week)
    prior_same_week: dict[str, Any] | None = None
    try:
        q_start, _ = period_bounds(fiscal_period, fy_start_month=fy_start_month)
        prev_fp = fiscal_quarter_label(q_start - timedelta(days=1), fy_start_month=fy_start_month)
        cur_wk_idx = int(call_brief.get("cycle_week_index") or (weeks[-1]["week_index"] if weeks else 0))
        prev_cycles = [
            c for c in cycles
            if str(c.get("fiscal_period") or "") == prev_fp and str(c.get("status") or "").lower() == "locked"
        ]
        if prev_cycles and cur_wk_idx > 0:
            best_c = min(
                prev_cycles,
                key=lambda c: abs(int(c.get("cycle_week_index") or 0) - cur_wk_idx),
            )
            if abs(int(best_c.get("cycle_week_index") or 0) - cur_wk_idx) <= 1:
                pt = _build_cycle_point(best_c, prev_fp, False)
                if pt["won"] is not None or pt["human_call"] is not None:
                    prior_same_week = {
                        "fiscal_period": prev_fp,
                        "week_index": pt["week_index"],
                        "cycle_label": pt["cycle_label"],
                        "won": pt["won"],
                        "quota": pt["quota"],
                        "won_pct": pt["won_pct"],
                        "open_pipeline": pt["open_pipeline"],
                        "coverage_ratio": pt["coverage_ratio"],
                        "human_call": pt["human_call"],
                        "call_pct": pt["call_pct"],
                        "model_p50": pt["model_p50"],
                    }
    except Exception:
        prior_same_week = None

    return weeks, prior_same_week


def build_trajectory_steps(
    *,
    deals: Sequence[Mapping[str, Any]],
    weeks: Sequence[Mapping[str, Any]],
    cycles: Sequence[Mapping[str, Any]],
    root_submission_history: Sequence[Mapping[str, Any]],
    root_node_keys: set[str],
    fiscal_period: str,
    q_start: date,
    q_end: date,
    as_of_date: date,
    tz: Any,
    tz_name: str | None = None,
    primary_call_category: str = "most_likely",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute exact pure-Decimal step-up events for closed-won deals and discrete puts/takes for forecast calls."""
    end_d = max(q_start, min(as_of_date, q_end))

    # 1. Closed-won deal step-ups grouped by exact close date (cumulative staircase across QTD)
    won_by_date: dict[date, list[Mapping[str, Any]]] = defaultdict(list)
    for d in deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cd = to_date(d.get("closedate"), tz_name=tz_name)
        if cd is None or not (q_start <= cd <= end_d):
            continue
        if _dec(d.get("amount")) <= ZERO:
            continue
        won_by_date[cd].append(d)

    won_steps: list[dict[str, Any]] = []
    running_won = ZERO
    for cd in sorted(won_by_date.keys()):
        day_deals = won_by_date[cd]
        day_sum = sum((_dec(d.get("amount")) for d in day_deals), ZERO)
        running_won += day_sum
        top_deal = max(day_deals, key=lambda d: (_dec(d.get("amount")), str(d.get("dealname") or "")))
        top_name = str(top_deal.get("dealname") or top_deal.get("hubspot_id") or "Closed won deal").strip()[:48]
        won_steps.append({
            "day": (cd - q_start).days + 1,
            "iso_date": cd.isoformat(),
            "date_label": f"{cd.strftime('%b')} {cd.day}",
            "delta": _r2(day_sum),
            "cum": _r2(running_won),
            "count": len(day_deals),
            "top": top_name,
        })

    # 2. Forecast call puts & takes (weekly calls + mid-week root call revisions)
    cyc_by_key = {
        str(c.get("cycle_key") or ""): c
        for c in cycles
        if str(c.get("fiscal_period") or "") == fiscal_period
    }
    hist_by_cycle: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in root_submission_history:
        if str(s.get("node_key") or "") in root_node_keys:
            hist_by_cycle[str(s.get("cycle_id") or "")].append(s)

    def _sub_sort_key(s: Mapping[str, Any]) -> tuple[datetime, int]:
        ts = parse_timestamp(s.get("submitted_at")) or datetime.min.replace(tzinfo=UTC)
        return (ts, int(s.get("version") or 1))

    call_steps: list[dict[str, Any]] = []
    prev_call: Decimal | None = None
    last_day: int = 0

    for wk in weeks:
        ck = str(wk.get("cycle_key") or "")
        wk_idx = int(wk.get("week_index") or 1)
        wk_day = int(wk.get("day")) if wk.get("day") is not None else max(1, (wk_idx - 1) * 7 + 6)
        wk_call = _dec_opt(wk.get("human_call"))
        cyc = cyc_by_key.get(ck)
        cid = str(cyc.get("cycle_id") or "") if cyc else ""
        c_hist = sorted(hist_by_cycle.get(cid, ()), key=_sub_sort_key)

        if c_hist:
            # Consolidate intraday edits to the single end-of-day settled call per distinct calendar day
            # strictly between the previous week's day and this week's checkpoint day (prevents vertical pile-ups).
            settled_by_day: dict[int, tuple[date | None, str, Decimal, str]] = {}
            cur_by_root: dict[str, Decimal] = {}
            for s in c_hist:
                nk = str(s.get("node_key") or "")
                cv = _submission_primary_call(s, primary_call_category)
                if cv is None:
                    continue
                cur_by_root[nk] = cv
                if len(cur_by_root) < len(root_node_keys):
                    continue
                total_c = sum(cur_by_root.values(), ZERO)
                ts = parse_timestamp(s.get("submitted_at"))
                if ts is None:
                    continue
                try:
                    local_dt = ts.astimezone(tz)
                    s_date = max(q_start, min(local_dt.date(), end_d))
                    s_day = (s_date - q_start).days + 1
                    d_lbl = f"{s_date.strftime('%b')} {s_date.day}"
                except Exception:
                    continue
                if last_day < s_day < wk_day:
                    settled_by_day[s_day] = (s_date, d_lbl, total_c, str(s.get("rationale") or "").strip()[:140])

            for s_day in sorted(settled_by_day.keys()):
                s_date, d_lbl, total_c, rat = settled_by_day[s_day]
                if prev_call is not None and abs(total_c - prev_call) < Decimal("1"):
                    continue
                call_steps.append({
                    "day": s_day,
                    "iso_date": s_date.isoformat() if s_date is not None else "",
                    "date_label": d_lbl,
                    "week_index": wk_idx,
                    "cycle_key": ck,
                    "call": _r2(total_c),
                    "delta": _r2(total_c - prev_call) if prev_call is not None else None,
                    "kind": "edit",
                    "rationale": rat,
                })
                prev_call = total_c
                last_day = s_day

        if wk_call is not None:
            emit_day = max(wk_day, last_day)
            call_steps.append({
                "day": emit_day,
                "iso_date": str(wk.get("iso_date") or ""),
                "date_label": str(wk.get("date_label") or ""),
                "week_index": wk_idx,
                "cycle_key": ck,
                "call": _r2(wk_call),
                "delta": _r2(wk_call - prev_call) if prev_call is not None else None,
                "kind": "week",
                "rationale": "",
            })
            prev_call = wk_call
            last_day = emit_day

    return won_steps, call_steps


def build_prior_trajectory(
    *,
    deals: Sequence[Mapping[str, Any]],
    cycles: Sequence[Mapping[str, Any]],
    submissions: Sequence[Mapping[str, Any]],
    root_node_keys: set[str],
    fiscal_period: str,
    fy_start_month: int,
    is_org_scope: bool,
    tz: Any,
    tz_name: str | None = None,
    primary_call_category: str = "most_likely",
) -> dict[str, Any] | None:
    """Compute prior-quarter day-indexed bookings staircase (Day-1 HubSpot history) plus any locked call/coverage checkpoints."""
    try:
        cur_start, _ = period_bounds(fiscal_period, fy_start_month=fy_start_month)
        prev_fp = fiscal_quarter_label(cur_start - timedelta(days=1), fy_start_month=fy_start_month)
        pq_start, pq_end = period_bounds(prev_fp, fy_start_month=fy_start_month)
    except Exception:
        return None

    won_by_date: dict[date, Decimal] = defaultdict(lambda: ZERO)
    for d in deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cd = to_date(d.get("closedate"), tz_name=tz_name)
        if cd is None or not (pq_start <= cd <= pq_end):
            continue
        amt = _dec(d.get("amount"))
        if amt > ZERO:
            won_by_date[cd] += amt

    won_steps: list[dict[str, Any]] = []
    running = ZERO
    for cd in sorted(won_by_date.keys()):
        running += won_by_date[cd]
        won_steps.append({"day": (cd - pq_start).days + 1, "cum": _r2(running)})

    subs_by_cycle: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in submissions:
        if s.get("is_current", True) and str(s.get("node_key") or "") in root_node_keys:
            subs_by_cycle[str(s.get("cycle_id") or "")].append(s)

    prev_cycles = sorted(
        [
            c for c in cycles
            if str(c.get("fiscal_period") or "") == prev_fp and str(c.get("status") or "").lower() == "locked"
        ],
        key=lambda c: (int(c.get("cycle_week_index") or 0), str(c.get("cycle_key") or "")),
    )
    span_days = max(1, (pq_end - pq_start).days)
    weeks: list[dict[str, Any]] = []
    for cyc in prev_cycles:
        wk_idx = int(cyc.get("cycle_week_index") or 1)
        ts = parse_timestamp(cyc.get("locked_at")) or parse_timestamp(cyc.get("final_due_at"))
        c_day: int
        if ts is not None:
            try:
                ld = max(pq_start, min(ts.astimezone(tz).date(), pq_end))
                c_day = (ld - pq_start).days + 1
            except Exception:
                c_day = min(max(1, (wk_idx - 1) * 7 + 7), span_days + 1)
        else:
            c_day = min(max(1, (wk_idx - 1) * 7 + 7), span_days + 1)

        meta = cyc.get("metadata") if isinstance(cyc.get("metadata"), Mapping) else {}
        snap = meta.get("snapshot") if isinstance(meta.get("snapshot"), Mapping) else {}
        r_subs = subs_by_cycle.get(str(cyc.get("cycle_id") or ""), [])
        call_d = _dec_opt(snap.get("human_call")) if is_org_scope else None
        if call_d is None and r_subs:
            call_d = sum((_submission_primary_call(s, primary_call_category) or ZERO for s in r_subs), ZERO)
        cov_d = _dec_opt(snap.get("coverage_ratio")) if is_org_scope else None
        cov_f = float(cov_d.quantize(TWO_DP, rounding=ROUND_HALF_UP)) if cov_d is not None else None
        won_d = _dec_opt(snap.get("closed_won_qtd")) if is_org_scope else None
        if won_d is None and is_org_scope and cyc.get("closed_won_at_lock") is not None:
            won_d = _dec_opt(cyc.get("closed_won_at_lock"))
        if call_d is not None or cov_f is not None or won_d is not None:
            weeks.append({
                "day": c_day,
                "week_index": wk_idx,
                "won": _r2(won_d),
                "human_call": _r2(call_d),
                "coverage_ratio": cov_f,
            })

    if not won_steps and not weeks:
        return None
    return {"fiscal_period": prev_fp, "won_steps": won_steps, "weeks": weeks}
