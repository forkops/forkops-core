"""Pure Decimal N-layer bottom-up forecast roll-up, WoW waterfall, and Human-vs-Model variance."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.engine_helpers import fiscal_quarter_label, stage_class, to_date, to_float
from forkops_core.time import DEFAULT_FY_START_MONTH, active_workspace_timezone, period_bounds

from .cadence import (
    classify_submission_status,
    compute_node_due_at,
    parse_timestamp,
    resolve_zone,
)
from .hierarchy import index_children, normalize_email
from .models import compute_discrete_landing_distribution

ZERO = Decimal("0")
TWO_DP = Decimal("0.01")


def _dec(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return ZERO
    if isinstance(value, Decimal):
        return value if value.is_finite() else ZERO
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else ZERO
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _dec_opt(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _r2(val: Decimal | None) -> float | None:
    if val is None:
        return None
    return float(val.quantize(TWO_DP))


def _map_hubspot_category(raw_cat: Any, cat_map: Mapping[str, Any]) -> str:
    norm = str(raw_cat or "").strip().lower().replace(" ", "_")
    if not norm:
        return "pipeline"
    mapped = cat_map.get(norm)
    if isinstance(mapped, str) and mapped.strip():
        return mapped.strip().lower()
    if "commit" in norm:
        return "commit"
    if "most" in norm or "likely" in norm:
        return "most_likely"
    if "best" in norm or "upside" in norm:
        return "best_case"
    if "omit" in norm:
        return "omitted"
    return "pipeline"


DEFAULT_CATEGORY_LABELS: tuple[str, str, str] = ("Worst Case", "Most Likely", "Best Case")
CATEGORY_LABEL_PRESETS: dict[str, tuple[str, str, str]] = {
    "standard": ("Worst Case", "Most Likely", "Best Case"),
    "executive": ("Worst Case", "Most Likely", "Best Case"),
    "worst_most_best": ("Worst Case", "Most Likely", "Best Case"),
    "board_commit": ("Worst Case", "Commit", "Best Case"),
    "clari": ("Commit", "Most Likely", "Best Case"),
    "commit_floor": ("Commit", "Most Likely", "Best Case"),
}


def normalize_primary_category(raw: Any) -> str:
    norm = str(raw or "most_likely").strip().lower().replace(" ", "_").replace("-", "_")
    if norm in {"commit", "worst_case", "worst", "low", "floor"}:
        return "commit"
    if norm in {"best_case", "best", "high", "upside"}:
        return "best_case"
    if norm in {"most_likely", "likely", "mid", "expected"}:
        return "most_likely"
    return norm


def validate_category_labels(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        key = raw.strip().lower().replace(" ", "_").replace("-", "_")
        if key in CATEGORY_LABEL_PRESETS:
            return list(CATEGORY_LABEL_PRESETS[key])
        raise ValueError(
            "category_labels preset must be one of: standard (Worst Case/Most Likely/Best Case), "
            "board_commit (Worst Case/Commit/Best Case), or clari (Commit/Most Likely/Best Case)."
        )
    if isinstance(raw, Mapping):
        low = raw.get("low") or raw.get("worst_case") or raw.get("commit")
        mid = raw.get("mid") or raw.get("most_likely")
        high = raw.get("high") or raw.get("best_case")
        items = [low, mid, high]
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        items = list(raw)
    else:
        raise ValueError("category_labels must be a 3-item list [low, mid, high], preset name, or {low, mid, high} map.")
    if len(items) != 3:
        raise ValueError("category_labels must specify exactly 3 tier labels [low, mid, high].")
    cleaned: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        s = str(item or "").strip()
        if not s or len(s) > 28:
            raise ValueError(f"category_labels[{idx}] must be 1..28 non-empty characters.")
        low_s = s.lower()
        if low_s in seen:
            raise ValueError("category_labels must contain 3 distinct tier labels.")
        seen.add(low_s)
        cleaned.append(s)
    return cleaned


def resolve_category_labels(program: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(program, Mapping):
        return list(DEFAULT_CATEGORY_LABELS)
    cfg = program.get("config") if isinstance(program.get("config"), Mapping) else {}
    raw = cfg.get("category_labels") if isinstance(cfg, Mapping) else None
    if raw is None:
        raw = program.get("category_labels")
    if raw is not None:
        try:
            res = validate_category_labels(raw)
            if res:
                return res
        except ValueError:
            pass
    return list(DEFAULT_CATEGORY_LABELS)


def _call_field_for_category(primary_cat: str) -> str:
    norm = normalize_primary_category(primary_cat)
    if norm == "commit":
        return "commit_amount"
    if norm == "best_case":
        return "best_case_amount"
    return "most_likely_amount"


def _submission_primary_call(sub: Mapping[str, Any] | None, primary_cat: str) -> Decimal | None:
    if sub is None:
        return None
    field = _call_field_for_category(primary_cat)
    val = _dec_opt(sub.get(field))
    if val is not None:
        return val
    # Fall back gracefully if a rep only entered commit or most_likely
    for alt in ("most_likely_amount", "commit_amount", "best_case_amount"):
        v = _dec_opt(sub.get(alt))
        if v is not None:
            return v
    return None


def compute_node_bottom_up_totals(
    *,
    deals: Sequence[Mapping[str, Any]],
    quotas_by_email: Mapping[str, Decimal],
    nodes: Sequence[Mapping[str, Any]],
    fiscal_period: str,
    fy_start_month: int,
    hubspot_category_map: Mapping[str, Any],
    hierarchy_goals: Mapping[str, Decimal] | None = None,
    effective_category_by_id: Mapping[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute exact Decimal QTD closed-won, HubSpot bottom-up buckets, and non-double-counting node quotas."""
    _, q_end = period_bounds(fiscal_period, fy_start_month=fy_start_month)
    children_map = index_children(nodes)
    node_by_key = {str(n["node_key"]): n for n in nodes}
    node_goal_overrides = {
        str(k).strip().lower(): _dec(v)
        for k, v in (hierarchy_goals or {}).items()
        if str(k).strip() and _dec(v) > ZERO
    }

    # Index deals by owner_email once
    deals_by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for d in deals:
        em = normalize_email(d.get("owner_email"))
        if em:
            deals_by_owner[em].append(d)

    leaf_metrics: dict[str, dict[str, Any]] = {}

    def _matches_node_scope(deal: Mapping[str, Any], node: Mapping[str, Any]) -> bool:
        seg = str(node.get("segment_filter") or "").strip().lower()
        if seg and str(deal.get("segment") or "").strip().lower() != seg:
            return False
        pipe = str(node.get("pipeline_id") or "").strip()
        if pipe and (str(deal.get("pipeline_id") or "").strip() or "default") != pipe:
            return False
        return True

    for nk, node in node_by_key.items():
        if node.get("node_type") != "rep":
            continue
        em = normalize_email(node.get("owner_email"))
        closed_won = ZERO
        open_commit = ZERO
        open_most_likely = ZERO
        open_best_case = ZERO
        open_pipeline = ZERO
        deal_ids: list[str] = []

        for d in deals_by_owner.get(em or "", ()):
            if not _matches_node_scope(d, node):
                continue
            amt = _dec(d.get("amount"))
            sc = stage_class(d.get("dealstage"))
            cdate = to_date(d.get("closedate"))
            if sc == "closed_won":
                if cdate is not None and fiscal_quarter_label(cdate, fy_start_month=fy_start_month) == fiscal_period:
                    closed_won += amt
            elif sc == "open":
                if cdate is not None and cdate > q_end:
                    continue
                open_pipeline += amt
                hid = str(d.get("hubspot_id") or "")
                if hid:
                    deal_ids.append(hid)
                if effective_category_by_id is not None and hid in effective_category_by_id:
                    cat = effective_category_by_id[hid]
                else:
                    cat = _map_hubspot_category(d.get("forecast_category"), hubspot_category_map)
                if cat == "commit":
                    open_commit += amt
                    open_most_likely += amt
                    open_best_case += amt
                elif cat == "most_likely":
                    open_most_likely += amt
                    open_best_case += amt
                elif cat == "best_case":
                    open_best_case += amt

        raw_rep_q = quotas_by_email.get(em or "", ZERO)
        explicit_leaf_q = node_goal_overrides.get(nk.strip().lower())
        eff_leaf_q = explicit_leaf_q if explicit_leaf_q is not None else raw_rep_q
        leaf_metrics[nk] = {
            "closed_won_qtd": closed_won,
            "open_pipeline": open_pipeline,
            "hs_commit": closed_won + open_commit,
            "hs_most_likely": closed_won + open_most_likely,
            "hs_best_case": closed_won + open_best_case,
            "quota": eff_leaf_q,
            "raw_rep_quota": raw_rep_q,
            "children_quota_sum": None,
            "explicit_node_quota": explicit_leaf_q,
            "quota_basis": (
                "explicit_node"
                if explicit_leaf_q is not None
                else ("rep" if raw_rep_q > ZERO else "missing")
            ),
            "quota_buffer": None,
            "deal_ids": deal_ids,
        }

    # Bottom-up recursive aggregation for arbitrary N layers.
    # Manager effective quota = explicit_override ?? sum(child.effective) (never double-counts nested overrides).
    resolved: dict[str, dict[str, Any]] = {}

    def _agg(nk: str) -> dict[str, Any]:
        if nk in resolved:
            return resolved[nk]
        node = node_by_key[nk]
        if node.get("node_type") == "rep":
            resolved[nk] = leaf_metrics[nk]
            return resolved[nk]
        kids = children_map.get(nk, ())
        cw = ZERO
        op = ZERO
        hc = ZERO
        hml = ZERO
        hbc = ZERO
        children_q = ZERO
        raw_rep_q = ZERO
        dids: list[str] = []
        for ch in kids:
            cm = _agg(str(ch["node_key"]))
            cw += cm["closed_won_qtd"]
            op += cm["open_pipeline"]
            hc += cm["hs_commit"]
            hml += cm["hs_most_likely"]
            hbc += cm["hs_best_case"]
            children_q += cm["quota"]
            raw_rep_q += cm["raw_rep_quota"]
            dids.extend(cm["deal_ids"])
        explicit_override = node_goal_overrides.get(nk.strip().lower())
        eff_q = explicit_override if explicit_override is not None else children_q
        q_basis = (
            "explicit_node"
            if explicit_override is not None
            else ("children_rollup" if children_q > ZERO else "missing")
        )
        q_buffer = (
            explicit_override - children_q
            if (explicit_override is not None and children_q > ZERO)
            else None
        )
        resolved[nk] = {
            "closed_won_qtd": cw,
            "open_pipeline": op,
            "hs_commit": hc,
            "hs_most_likely": hml,
            "hs_best_case": hbc,
            "quota": eff_q,
            "raw_rep_quota": raw_rep_q,
            "children_quota_sum": children_q if kids else None,
            "explicit_node_quota": explicit_override,
            "quota_basis": q_basis,
            "quota_buffer": q_buffer,
            "deal_ids": list(dict.fromkeys(dids)),
        }
        return resolved[nk]

    for nk in node_by_key:
        _agg(nk)
    return resolved


def compute_hierarchy_rollup(
    *,
    program: Mapping[str, Any],
    nodes: Sequence[Mapping[str, Any]],
    current_submissions: Mapping[str, Mapping[str, Any]],
    prior_submissions: Mapping[str, Mapping[str, Any]],
    bottom_up: Mapping[str, Mapping[str, Any]],
    model_p50_by_owner: Mapping[str, Decimal],
    model_closed_by_owner: Mapping[str, Decimal],
    model_deal_terms_by_owner: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    final_due_at: datetime,
    as_of_dt: datetime,
    variance_gap_threshold_pct: float = 10.0,
    team_goal_total: Decimal | None = None,
    explicit_team_goal: Decimal | None = None,
    ml_available: bool = True,
    ml_exact_landing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build exact N-layer roll-up table, WoW waterfall, Human-vs-Model variance, and headline summary."""
    tz = resolve_zone(program.get("timezone"))
    primary_cat = str(program.get("primary_call_category") or "most_likely").strip().lower()
    default_offset = int(program.get("default_layer_offset_hours") if program.get("default_layer_offset_hours") is not None else 24)
    biz_days = bool(program.get("business_days_only", True))
    layer_schedules = program.get("layer_schedules") if isinstance(program.get("layer_schedules"), Sequence) and not isinstance(program.get("layer_schedules"), (str, bytes)) else None
    terms_by_owner = model_deal_terms_by_owner or {}

    children_map = index_children(nodes)
    node_by_key = {str(n["node_key"]): n for n in nodes}

    # Pre-compute effective numbers recursively bottom-up so every parent sums its children's effective calls
    computed: dict[str, dict[str, Any]] = {}

    def _hs_primary(bu: Mapping[str, Any]) -> Decimal:
        if primary_cat == "commit":
            return bu["hs_commit"]
        if primary_cat == "best_case":
            return bu["hs_best_case"]
        return bu["hs_most_likely"]

    def _eval(nk: str) -> dict[str, Any]:
        if nk in computed:
            return computed[nk]
        node = node_by_key[nk]
        bu = bottom_up[nk]
        is_rollup = node.get("node_type") == "rollup"
        kids = children_map.get(nk, ())
        sub = current_submissions.get(nk)
        prior_sub = prior_submissions.get(nk)
        sub_custom = sub.get("custom_categories") if isinstance(sub, Mapping) and isinstance(sub.get("custom_categories"), Mapping) else {}
        has_assessment = bool(sub_custom.get("_assessment"))
        is_assessment_only = has_assessment and not bool(sub_custom.get("_owner_submitted"))
        owner_sub = None if is_assessment_only else sub

        child_results = [_eval(str(ch["node_key"])) for ch in kids]
        children_rollup_commit: Decimal | None = None
        children_rollup_ml: Decimal | None = None
        children_rollup_bc: Decimal | None = None
        children_rollup_call: Decimal | None = None
        children_total_count = len(child_results)
        children_submitted_count = sum(1 for c in child_results if c["has_submission"])
        child_latest_sub: datetime | None = None
        children_complete = True

        if is_rollup and child_results:
            children_rollup_commit = sum((c["eff_commit"] for c in child_results), ZERO)
            children_rollup_ml = sum((c["eff_most_likely"] for c in child_results), ZERO)
            children_rollup_bc = sum((c["eff_best_case"] for c in child_results), ZERO)
            children_rollup_call = sum((c["eff_call"] for c in child_results), ZERO)
            for c in child_results:
                if c["latest_submitted_at"] is not None:
                    if child_latest_sub is None or c["latest_submitted_at"] > child_latest_sub:
                        child_latest_sub = c["latest_submitted_at"]
                if not c["has_submission"]:
                    children_complete = False
        elif is_rollup:
            children_rollup_commit = ZERO
            children_rollup_ml = ZERO
            children_rollup_bc = ZERO
            children_rollup_call = ZERO

        due_at = compute_node_due_at(
            final_due_at,
            layer_depth=int(node.get("layer_depth") or 0),
            default_layer_offset_hours=default_offset,
            node_due_offset_hours=node.get("due_offset_hours"),
            timezone_name=str(program.get("timezone") or active_workspace_timezone()),
            business_days_only=biz_days,
            layer_schedules=layer_schedules,
        )
        status = classify_submission_status(
            submission=owner_sub,
            child_latest_submitted_at=child_latest_sub,
            children_complete=children_complete,
            due_at=due_at,
            as_of_dt=as_of_dt,
            is_rollup=is_rollup,
            tz=tz,
        )

        # Effective commit / most_likely / best_case
        if sub is not None:
            eff_commit = _dec_opt(sub.get("commit_amount"))
            if eff_commit is None:
                eff_commit = children_rollup_commit if children_rollup_commit is not None else bu["hs_commit"]
            eff_ml = _dec_opt(sub.get("most_likely_amount"))
            if eff_ml is None:
                eff_ml = children_rollup_ml if children_rollup_ml is not None else bu["hs_most_likely"]
            eff_bc = _dec_opt(sub.get("best_case_amount"))
            if eff_bc is None:
                eff_bc = children_rollup_bc if children_rollup_bc is not None else bu["hs_best_case"]
            eff_call = _submission_primary_call(sub, primary_cat)
            if eff_call is None:
                eff_call = children_rollup_call if (is_rollup and child_results and children_rollup_call is not None) else _hs_primary(bu)
            call_source = "leader_assessment" if is_assessment_only else str(sub.get("source") or "human_mcp")
            sub_ts = parse_timestamp(owner_sub.get("submitted_at"), default_tz=tz) if owner_sub is not None else None
            if (
                sub_ts is None
                and is_assessment_only
                and _submission_primary_call(sub, primary_cat) is not None
            ):
                sub_ts = parse_timestamp(sub.get("submitted_at"), default_tz=tz)
            latest_ts = sub_ts
            if child_latest_sub is not None and (latest_ts is None or child_latest_sub > latest_ts):
                latest_ts = child_latest_sub
        elif is_rollup and child_results:
            eff_commit = children_rollup_commit if children_rollup_commit is not None else bu["hs_commit"]
            eff_ml = children_rollup_ml if children_rollup_ml is not None else bu["hs_most_likely"]
            eff_bc = children_rollup_bc if children_rollup_bc is not None else bu["hs_best_case"]
            eff_call = children_rollup_call if children_rollup_call is not None else _hs_primary(bu)
            call_source = "children_rollup"
            latest_ts = child_latest_sub
        else:
            eff_commit = bu["hs_commit"]
            eff_ml = bu["hs_most_likely"]
            eff_bc = bu["hs_best_case"]
            eff_call = _hs_primary(bu)
            call_source = "hubspot_baseline"
            latest_ts = None

        # Manager override delta = submitted_call - children_rollup_call (only meaningful on submitted/assessed rollup nodes)
        override_delta: Decimal | None = None
        if is_rollup and sub is not None and children_rollup_call is not None and _submission_primary_call(sub, primary_cat) is not None:
            override_delta = eff_call - children_rollup_call

        # Prior cycle call for WoW delta
        prior_call: Decimal | None = None
        if prior_sub is not None:
            prior_call = _submission_primary_call(prior_sub, primary_cat)
        elif is_rollup and child_results and any(c["prior_call"] is not None for c in child_results):
            prior_call = sum((c["prior_call"] or ZERO for c in child_results), ZERO)
        wow_delta = (eff_call - prior_call) if prior_call is not None else None

        # Subtree model P50 landing + exact level-aware discrete outcome distribution
        if node.get("node_type") == "rep":
            em = normalize_email(node.get("owner_email")) or ""
            model_p50 = model_p50_by_owner.get(em, ZERO)
            model_closed = model_closed_by_owner.get(em, ZERO)
            node_deal_terms = list(terms_by_owner.get(em, ()))
        else:
            model_p50 = sum((c["model_p50"] for c in child_results), ZERO)
            model_closed = sum((c["model_closed"] for c in child_results), ZERO)
            node_deal_terms = [t for c in child_results for t in c["model_deal_terms"]]

        node_dist = compute_discrete_landing_distribution(
            float(bu["closed_won_qtd"]),
            node_deal_terms,
            include_bins=False,
        )

        sub_submitted_ts = parse_timestamp(sub.get("submitted_at"), default_tz=tz) if sub is not None else None
        computed[nk] = {
            "node": node,
            "bu": bu,
            "is_rollup": is_rollup,
            "has_submission": owner_sub is not None,
            "has_assessment": has_assessment,
            "is_assessment_only": is_assessment_only,
            "submission_version": int(sub.get("version") or 0) if sub is not None else 0,
            "submitted_at_iso": sub_submitted_ts.isoformat() if sub_submitted_ts is not None else None,
            "submission": sub,
            "prior_submission": prior_sub,
            "due_at": due_at,
            "status": status,
            "children_rollup_commit": children_rollup_commit,
            "children_rollup_ml": children_rollup_ml,
            "children_rollup_bc": children_rollup_bc,
            "children_rollup_call": children_rollup_call,
            "children_submitted_count": children_submitted_count,
            "children_total_count": children_total_count,
            "eff_commit": eff_commit,
            "eff_most_likely": eff_ml,
            "eff_best_case": eff_bc,
            "eff_call": eff_call,
            "override_delta": override_delta,
            "prior_call": prior_call,
            "wow_delta": wow_delta,
            "call_source": call_source,
            "latest_submitted_at": latest_ts,
            "model_p50": model_p50,
            "model_closed": model_closed,
            "model_deal_terms": node_deal_terms,
            "model_dist": node_dist,
        }
        return computed[nk]

    # Traverse DFS from roots so the hierarchy table reads cleanly top-down like Clari!
    roots = [n for n in nodes if n.get("parent_key") not in node_by_key]
    roots.sort(key=lambda x: (int(x.get("layer_depth") or 0), str(x.get("display_name") or "").lower(), str(x["node_key"])))

    ordered_keys: list[str] = []
    visited: set[str] = set()

    def _dfs(nk: str) -> None:
        if nk in visited:
            return
        visited.add(nk)
        _eval(nk)
        ordered_keys.append(nk)
        for ch in children_map.get(nk, ()):
            _dfs(str(ch["node_key"]))

    for rt in roots:
        _dfs(str(rt["node_key"]))
    for nk in node_by_key:
        _dfs(nk)

    hierarchy_rows: list[dict[str, Any]] = []
    human_vs_model_rows: list[dict[str, Any]] = []

    # Top-line org target resolution:
    # 1. Explicit `team` (org) target takes precedence even when rep quotas / manager overrides exist.
    # 2. Otherwise, manager/hierarchy rollup total (`sum(root.effective)`), with legacy `team_goal_total` fallback.
    roots_for_quota = [n for n in nodes if n.get("parent_key") not in node_by_key]
    explicit_org_target = (
        _dec(explicit_team_goal) if explicit_team_goal is not None and _dec(explicit_team_goal) > ZERO else None
    )
    sum_root_effective_quota = sum((bottom_up[str(r["node_key"])]["quota"] for r in roots_for_quota), ZERO)
    # Manager rollup total:
    # - Single top-level org root: sum of its direct children's effective targets (distinct from org override & raw reps).
    # - Multiple top-level roots: sum of top-level roots' effective targets (preserving each top manager's override).
    if len(roots_for_quota) == 1:
        rt_bu = bottom_up[str(roots_for_quota[0]["node_key"])]
        manager_rollup_total = (
            rt_bu["children_quota_sum"]
            if rt_bu.get("children_quota_sum") is not None
            else rt_bu["quota"]
        )
    else:
        manager_rollup_total = sum(
            (bottom_up[str(rt["node_key"])]["quota"] for rt in roots_for_quota),
            ZERO,
        )
    raw_rep_quota_total = sum(
        (bottom_up[str(r["node_key"])].get("raw_rep_quota", bottom_up[str(r["node_key"])]["quota"]) for r in roots_for_quota),
        ZERO,
    )

    fallback_team_target = (
        _dec(team_goal_total)
        if (explicit_org_target is None and sum_root_effective_quota <= ZERO and team_goal_total is not None and _dec(team_goal_total) > ZERO)
        else None
    )
    apply_org_quota_to_single_root = (
        len(roots_for_quota) == 1
        and (explicit_org_target is not None or fallback_team_target is not None)
    )
    single_root_key = str(roots_for_quota[0]["node_key"]) if apply_org_quota_to_single_root else None
    single_root_org_quota = explicit_org_target if explicit_org_target is not None else fallback_team_target

    for nk in ordered_keys:
        c = computed[nk]
        node = c["node"]
        bu = c["bu"]
        depth = int(node.get("layer_depth") or 0)
        indent = "  " * depth
        sub = c["submission"]
        children_q_sum: Decimal | None = bu.get("children_quota_sum")
        if single_root_key is not None and nk == single_root_key and single_root_org_quota is not None:
            quota = single_root_org_quota
            node_quota_basis = "explicit_team"
            node_quota_buffer: Decimal | None = (
                (single_root_org_quota - children_q_sum)
                if (children_q_sum is not None and children_q_sum > ZERO)
                else None
            )
        else:
            quota = bu["quota"]
            node_quota_basis = str(bu.get("quota_basis") or ("rep" if quota > ZERO else "missing"))
            node_quota_buffer = bu.get("quota_buffer")
        gap_to_quota = (c["eff_call"] - quota) if quota > ZERO else None

        nd = c["model_dist"]
        node_p50_val: float | None = _r2(c["model_p50"]) if ml_available else None
        node_p10_val: float | None = nd["p10"] if ml_available else None
        node_med_val: float | None = nd["median"] if ml_available else None
        node_p90_val: float | None = nd["p90"] if ml_available else None
        if (
            ml_available
            and isinstance(ml_exact_landing, Mapping)
            and len(roots_for_quota) == 1
            and nk == str(roots_for_quota[0]["node_key"])
            and len(c["model_deal_terms"]) == int(ml_exact_landing.get("open_deal_count") or -1)
            and abs(float(bu["closed_won_qtd"]) - float(ml_exact_landing.get("closed_won_qtd") or 0.0)) < 0.01
        ):
            node_p50_val = float(ml_exact_landing["p50"])
            node_p10_val = float(ml_exact_landing["p10"])
            node_med_val = float(ml_exact_landing["median"])
            node_p90_val = float(ml_exact_landing["p90"])
        thread_url = node.get("claude_thread_url") or None
        raw_ins = sub.get("field_insights") if isinstance(sub, Mapping) and isinstance(sub.get("field_insights"), list) else []
        hierarchy_rows.append({
            "node_key": nk,
            "parent_node_key": node.get("parent_key"),
            "layer_depth": depth,
            "layer_label": str(node.get("layer_label") or ""),
            "node_type": str(node.get("node_type") or "rep"),
            "display_name": f"{indent}{node['display_name']}",
            "owner_email": node.get("owner_email"),
            "quota": _r2(quota),
            "quota_basis": node_quota_basis,
            "children_quota_sum": _r2(children_q_sum) if children_q_sum is not None else None,
            "quota_buffer": _r2(node_quota_buffer) if node_quota_buffer is not None else None,
            "closed_won_qtd": _r2(bu["closed_won_qtd"]),
            "hubspot_bottom_up": _r2(_hs_primary(bu)),
            "children_rollup_commit": _r2(c["children_rollup_commit"]),
            "children_rollup_most_likely": _r2(c["children_rollup_ml"]),
            "children_rollup_best_case": _r2(c["children_rollup_bc"]),
            "children_rollup_call": _r2(c["children_rollup_call"]),
            "submitted_call": _r2(c["eff_call"]),
            "manager_override_delta": _r2(c["override_delta"]) if c["override_delta"] is not None else 0.0,
            "children_submitted_count": c["children_submitted_count"],
            "children_total_count": c["children_total_count"],
            "commit_amount": _r2(c["eff_commit"]),
            "most_likely_amount": _r2(c["eff_most_likely"]),
            "best_case_amount": _r2(c["eff_best_case"]),
            "gap_to_quota": _r2(gap_to_quota),
            "wow_delta": _r2(c["wow_delta"]),
            "due_at": c["due_at"].isoformat(),
            "submission_status": c["status"],
            "call_source": c["call_source"],
            "rationale": (sub.get("rationale") if sub else None) or "",
            "submission_version": c["submission_version"],
            "has_submission": c["has_submission"],
            "is_fallback": c["call_source"] in {"children_rollup", "hubspot_baseline"},
            "has_assessment": c["has_assessment"],
            "submitted_at": c["submitted_at_iso"],
            "submitted_by_email": (sub.get("submitted_by_email") if sub else None),
            "model_p10": node_p10_val,
            "model_p50": node_p50_val,
            "model_median": node_med_val,
            "model_p90": node_p90_val,
            "top_deal_share_pct": nd["top_deal_share_pct"] if ml_available else None,
            "open_deal_count": nd["open_deal_count"],
            "range_shape": nd["range_shape"] if ml_available else "cannot_compute",
            "claude_thread_url": thread_url,
            "has_claude_thread": bool(thread_url),
            "field_insights": list(raw_ins),
        })

        if ml_available and node_p50_val is not None:
            node_p50_dec = _dec(node_p50_val)
            var_dollars: Decimal | None = c["eff_call"] - node_p50_dec
            var_pct: float | None = None
            flag = "aligned"
            if node_p50_dec > ZERO:
                var_pct = round(float((var_dollars / node_p50_dec) * Decimal("100")), 1)
                if var_pct >= variance_gap_threshold_pct:
                    flag = "optimistic_gap"
                elif var_pct <= -variance_gap_threshold_pct:
                    flag = "sandbag_gap"
            elif c["eff_call"] > ZERO:
                flag = "optimistic_gap"
        else:
            var_dollars = None
            var_pct = None
            flag = "cannot_compute"

        human_vs_model_rows.append({
            "node_key": nk,
            "display_name": str(node["display_name"]),
            "layer_label": str(node.get("layer_label") or ""),
            "human_call": _r2(c["eff_call"]),
            "model_p50": node_p50_val,
            "variance_dollars": _r2(var_dollars) if var_dollars is not None else None,
            "variance_pct": var_pct,
            "flag": flag,
        })

    # Headline rollup summary across top-level root(s)
    root_items = [computed[str(r["node_key"])] for r in roots]
    tot_cw = sum((c["bu"]["closed_won_qtd"] for c in root_items), ZERO)
    has_any_node_override = any(
        bottom_up[nk].get("explicit_node_quota") is not None for nk in ordered_keys
    )
    if explicit_org_target is not None:
        tot_quota = explicit_org_target
        top_goal_basis = "explicit_team"
    elif sum_root_effective_quota > ZERO:
        tot_quota = sum_root_effective_quota
        if len(roots) == 1 and bottom_up[str(roots[0]["node_key"])].get("explicit_node_quota") is not None:
            top_goal_basis = "explicit_node"
        elif has_any_node_override:
            top_goal_basis = "manager_rollup"
        else:
            top_goal_basis = "matched_rep_sum"
    elif fallback_team_target is not None:
        tot_quota = fallback_team_target
        top_goal_basis = "explicit_team"
    else:
        tot_quota = ZERO
        top_goal_basis = "missing"

    if tot_quota > ZERO and manager_rollup_total > ZERO and top_goal_basis in {"explicit_team", "explicit_node"}:
        org_buffer: Decimal | None = tot_quota - manager_rollup_total
        org_buffer_pct: float | None = round(float((org_buffer / manager_rollup_total) * Decimal("100")), 1)
    else:
        org_buffer = None
        org_buffer_pct = None
    tot_call = sum((c["eff_call"] for c in root_items), ZERO)
    tot_commit = sum((c["eff_commit"] for c in root_items), ZERO)
    tot_ml = sum((c["eff_most_likely"] for c in root_items), ZERO)
    tot_bc = sum((c["eff_best_case"] for c in root_items), ZERO)
    tot_model_p50 = sum((c["model_p50"] for c in root_items), ZERO)
    root_deal_terms = [t for c in root_items for t in c["model_deal_terms"]]
    root_dist = compute_discrete_landing_distribution(float(tot_cw), root_deal_terms, include_bins=False)
    if ml_available:
        exact_match = (
            isinstance(ml_exact_landing, Mapping)
            and len(root_deal_terms) == int(ml_exact_landing.get("open_deal_count") or -1)
            and abs(float(tot_cw) - float(ml_exact_landing.get("closed_won_qtd") or 0.0)) < 0.01
        )
        tot_model_p50_val: float | None = float(ml_exact_landing["p50"]) if exact_match else _r2(tot_model_p50)
        tot_model_p10_val: float | None = float(ml_exact_landing["p10"]) if exact_match else root_dist["p10"]
        tot_model_med_val: float | None = float(ml_exact_landing["median"]) if exact_match else root_dist["median"]
        tot_model_p90_val: float | None = float(ml_exact_landing["p90"]) if exact_match else root_dist["p90"]
        tot_vs_model_val: float | None = _r2(tot_call - _dec(tot_model_p50_val)) if tot_model_p50_val is not None else None
    else:
        tot_model_p50_val = None
        tot_model_p10_val = None
        tot_model_med_val = None
        tot_model_p90_val = None
        tot_vs_model_val = None
    tot_prior = (
        sum((c["prior_call"] for c in root_items if c["prior_call"] is not None), ZERO)
        if any(c["prior_call"] is not None for c in root_items)
        else None
    )
    tot_wow = (tot_call - tot_prior) if tot_prior is not None else None
    tot_override = sum((c["override_delta"] or ZERO for c in root_items), ZERO)

    submitted_cnt = sum(1 for nk in ordered_keys if computed[nk]["has_submission"])
    overdue_cnt = sum(1 for nk in ordered_keys if computed[nk]["status"] == "overdue")
    stale_cnt = sum(1 for nk in ordered_keys if computed[nk]["status"] == "stale_rollup")
    completion_pct = round((submitted_cnt / max(1, len(ordered_keys))) * 100.0, 1)

    # WoW Waterfall bridge (reconciling prior_call -> current_call cleanly)
    wow_rows: list[dict[str, Any]] = []
    if tot_prior is not None:
        prior_cw = sum(
            (_dec(c["prior_submission"].get("closed_won_qtd")) for c in root_items if c["prior_submission"] is not None),
            ZERO,
        )
        def _prior_children_rollup(psub: Mapping[str, Any]) -> Decimal | None:
            if primary_cat == "commit":
                return _dec_opt(psub.get("children_rollup_commit"))
            if primary_cat == "best_case":
                return _dec_opt(psub.get("children_rollup_best_case"))
            return _dec_opt(psub.get("children_rollup_most_likely"))

        prior_override = ZERO
        for c in root_items:
            if c["prior_submission"] is not None and c["is_rollup"]:
                p_call = _submission_primary_call(c["prior_submission"], primary_cat)
                p_kids = _prior_children_rollup(c["prior_submission"])
                if p_call is not None and p_kids is not None:
                    prior_override += p_call - p_kids
        cw_delta = tot_cw - prior_cw
        override_shift = tot_override - prior_override
        pipe_call_shift = (tot_call - tot_prior) - cw_delta - override_shift
        wow_rows = [
            {"step": "Prior Cycle Call", "amount": _r2(tot_prior), "step_type": "start"},
            {"step": "Closed Won Additions", "amount": _r2(cw_delta), "step_type": "delta"},
            {"step": "Pipeline & Rep Call Changes", "amount": _r2(pipe_call_shift), "step_type": "delta"},
            {"step": "Manager Override Shift", "amount": _r2(override_shift), "step_type": "delta"},
            {"step": "Current Call", "amount": _r2(tot_call), "step_type": "total"},
        ]

    # Collect referenced deal IDs
    all_deal_ids = list(dict.fromkeys(did for c in root_items for did in c["bu"]["deal_ids"]))

    return {
        "hierarchy_rows": hierarchy_rows,
        "wow_rows": wow_rows,
        "human_vs_model_rows": human_vs_model_rows,
        "totals": {
            "closed_won_qtd": _r2(tot_cw),
            "quota": _r2(tot_quota),
            "goal_basis": top_goal_basis,
            "manager_rollup_total": _r2(manager_rollup_total) if manager_rollup_total > ZERO else None,
            "raw_rep_quota_total": _r2(raw_rep_quota_total) if raw_rep_quota_total > ZERO else None,
            "org_buffer": _r2(org_buffer) if org_buffer is not None else None,
            "org_buffer_pct": org_buffer_pct,
            "commit_amount": _r2(tot_commit),
            "most_likely_amount": _r2(tot_ml),
            "best_case_amount": _r2(tot_bc),
            "headline_call": _r2(tot_call),
            "gap_to_quota": _r2(tot_call - tot_quota) if tot_quota > ZERO else None,
            "wow_delta": _r2(tot_wow),
            "model_p10": tot_model_p10_val,
            "model_p50": tot_model_p50_val,
            "model_median": tot_model_med_val,
            "model_p90": tot_model_p90_val,
            "top_deal_share_pct": root_dist["top_deal_share_pct"] if ml_available else None,
            "open_deal_count": root_dist["open_deal_count"],
            "range_shape": root_dist["range_shape"] if ml_available else "cannot_compute",
            "vs_model_delta": tot_vs_model_val,
            "manager_override_delta": _r2(tot_override),
            "submitted_nodes": submitted_cnt,
            "total_nodes": len(ordered_keys),
            "submission_completion_pct": completion_pct,
            "overdue_nodes": overdue_cnt,
            "stale_nodes": stale_cnt,
        },
        "deal_ids": all_deal_ids,
    }


def extract_model_p50_by_owner(
    ml_result: Mapping[str, Any] | None,
    deals: Sequence[Mapping[str, Any]],
    *,
    fiscal_period: str,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Map each owner_email -> expected quarter landing (closed_won_qtd + ml_forecast expected open)."""
    closed_by_owner: dict[str, Decimal] = defaultdict(lambda: ZERO)
    owner_by_hid: dict[str, str] = {}
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        em = normalize_email(d.get("owner_email"))
        if hid and em:
            owner_by_hid[hid] = em
        if em and stage_class(d.get("dealstage")) == "closed_won":
            cdate = to_date(d.get("closedate"))
            if cdate is not None and fiscal_quarter_label(cdate, fy_start_month=fy_start_month) == fiscal_period:
                closed_by_owner[em] += _dec(d.get("amount"))

    expected_by_owner: dict[str, Decimal] = defaultdict(lambda: ZERO, closed_by_owner)
    if isinstance(ml_result, Mapping) and ml_result.get("status") == "ok":
        diag = ml_result.get("diagnostics") if isinstance(ml_result.get("diagnostics"), Mapping) else {}
        exact_terms = diag.get("exact_model_terms") if isinstance(diag.get("exact_model_terms"), list) else None
        if exact_terms is not None:
            for row in exact_terms:
                hid = str(row.get("hubspot_id") or "")
                em = owner_by_hid.get(hid)
                if em:
                    expected_by_owner[em] += _dec(to_float(row.get("expected_value")) or 0.0)
        else:
            preds = next(
                (o.get("rows") or [] for o in (ml_result.get("outputs") or []) if o.get("id") == "deal_predictions"),
                [],
            )
            for row in preds:
                hid = str(row.get("hubspot_id") or "")
                em = owner_by_hid.get(hid)
                if em:
                    expected_by_owner[em] += _dec(to_float(row.get("expected_value")) or 0.0)
    return dict(expected_by_owner), dict(closed_by_owner)


def extract_model_deal_terms_by_owner(
    ml_result: Mapping[str, Any] | None,
    deals: Sequence[Mapping[str, Any]],
) -> dict[str, list[tuple[float, float]]]:
    """Map each owner_email -> [(deal_amount, win_probability), ...] for exact per-node discrete ranges."""
    owner_by_hid: dict[str, str] = {}
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        em = normalize_email(d.get("owner_email"))
        if hid and em:
            owner_by_hid[hid] = em

    terms_by_owner: dict[str, list[tuple[float, float]]] = defaultdict(list)
    if isinstance(ml_result, Mapping) and ml_result.get("status") == "ok":
        diag = ml_result.get("diagnostics") if isinstance(ml_result.get("diagnostics"), Mapping) else {}
        exact_terms = diag.get("exact_model_terms") if isinstance(diag.get("exact_model_terms"), list) else None
        if exact_terms is not None:
            for row in exact_terms:
                hid = str(row.get("hubspot_id") or "")
                em = owner_by_hid.get(hid)
                if not em:
                    continue
                amt = to_float(row.get("amount")) or 0.0
                prob = to_float(row.get("prob"))
                if amt > 0.0 and prob is not None:
                    terms_by_owner[em].append((amt, max(0.0, min(1.0, prob))))
        else:
            preds = next(
                (o.get("rows") or [] for o in (ml_result.get("outputs") or []) if o.get("id") == "deal_predictions"),
                [],
            )
            for row in preds:
                hid = str(row.get("hubspot_id") or "")
                em = owner_by_hid.get(hid)
                if not em:
                    continue
                amt = to_float(row.get("amount")) or 0.0
                prob_pct = to_float(row.get("win_probability_pct"))
                if amt > 0.0 and prob_pct is not None:
                    terms_by_owner[em].append((amt, max(0.0, min(1.0, prob_pct / 100.0))))
    return dict(terms_by_owner)
