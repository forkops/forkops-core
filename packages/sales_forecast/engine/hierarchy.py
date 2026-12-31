"""Arbitrary N-layer forecast org hierarchy validation, Day-1 bootstrap, and row_scope subtree filtering."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

NODE_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._@/-]{0,127}$")
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
CLAUDE_THREAD_URL_RE = re.compile(r"^https://claude\.ai/(?:chat|project)/[A-Za-z0-9_-]{8,128}$")
DEFAULT_CLAUDE_CHECKIN_URL = "https://claude.ai/new?q=Open%20my%20weekly%20forecast%20in%20ForkOps"
MAX_HIERARCHY_DEPTH = 10


class HierarchyError(ValueError):
    """Raised when an org hierarchy definition is malformed or cyclic."""


def _allowed_email_domains(
    allowed_domains: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> frozenset[str]:
    if allowed_domains is not None:
        return frozenset(str(d).strip().lower().lstrip("@") for d in allowed_domains if str(d).strip())
    environ = os.environ if env is None else env
    raw = str(environ.get("FORKOPS_OIDC_ALLOWED_DOMAINS") or "").strip()
    if not raw:
        return frozenset()
    return frozenset(d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip())


def normalize_email(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    return cleaned or None


def validate_claude_thread_url(raw: Any) -> str | None:
    """Validate and normalize a standing Claude thread/project URL (or return None to unlink)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HierarchyError("claude_thread_url must be a string URL pointing to https://claude.ai/chat/... or /project/...")
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Strip harmless browser query/fragment suffixes and trailing slash before strict regex validation
    cleaned = cleaned.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if not CLAUDE_THREAD_URL_RE.fullmatch(cleaned):
        raise HierarchyError(
            "claude_thread_url must match https://claude.ai/chat/<id> or https://claude.ai/project/<id>."
        )
    return cleaned


def resolve_claude_checkin_url(claude_thread_url: str | None) -> tuple[str, bool]:
    """Return (checkin_url, is_linked) for nudges and weekly reminders."""
    if isinstance(claude_thread_url, str) and CLAUDE_THREAD_URL_RE.fullmatch(claude_thread_url.strip()):
        return claude_thread_url.strip(), True
    return DEFAULT_CLAUDE_CHECKIN_URL, False


def validate_hierarchy_nodes(
    raw_nodes: Sequence[Mapping[str, Any]],
    *,
    allowed_domains: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Validate an arbitrary N-layer tree, check for cycles, and compute exact layer_depth."""
    if not raw_nodes:
        raise HierarchyError("Forecast hierarchy requires at least one node.")
    domain_allowlist = _allowed_email_domains(allowed_domains, env)

    by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for idx, raw in enumerate(raw_nodes):
        if not isinstance(raw, Mapping):
            raise HierarchyError(f"nodes[{idx}] must be an object.")
        node_key = str(raw.get("node_key") or "").strip()
        if not node_key or not NODE_KEY_RE.fullmatch(node_key):
            raise HierarchyError(f"nodes[{idx}].node_key {node_key!r} is invalid.")
        if node_key in by_key:
            raise HierarchyError(f"Duplicate node_key {node_key!r} in hierarchy.")

        parent_key_raw = raw.get("parent_key")
        if parent_key_raw is None:
            parent_key_raw = raw.get("parent_node_key")
        parent_key = str(parent_key_raw).strip() if parent_key_raw not in (None, "") else None
        if parent_key == node_key:
            raise HierarchyError(f"Node {node_key!r} cannot be its own parent.")

        node_type = str(raw.get("node_type") or "rep").strip().lower()
        if node_type not in {"rollup", "rep"}:
            raise HierarchyError(f"Node {node_key!r} has invalid node_type {node_type!r}; use 'rollup' or 'rep'.")

        display_name = str(raw.get("display_name") or node_key).strip()
        if not display_name:
            raise HierarchyError(f"Node {node_key!r} requires a non-empty display_name.")

        layer_label = str(raw.get("layer_label") or ("Leader" if node_type == "rollup" else "Rep")).strip()
        owner_email = normalize_email(raw.get("owner_email"))
        if node_type == "rep" and not owner_email:
            raise HierarchyError(f"Rep node {node_key!r} must include owner_email.")
        if owner_email is not None:
            if not _EMAIL_RE.fullmatch(owner_email):
                raise HierarchyError(f"Node {node_key!r} has invalid owner_email {owner_email!r}.")
            if domain_allowlist:
                domain = owner_email.rsplit("@", 1)[1]
                if domain not in domain_allowlist:
                    raise HierarchyError(
                        f"Node {node_key!r} owner_email domain {domain!r} is outside FORKOPS_OIDC_ALLOWED_DOMAINS."
                    )

        due_offset = raw.get("due_offset_hours")
        parsed_offset: int | None = None
        if due_offset is not None:
            if isinstance(due_offset, bool) or not isinstance(due_offset, (int, float)):
                raise HierarchyError(f"Node {node_key!r} due_offset_hours must be an integer between 0 and 336.")
            parsed_offset = int(due_offset)
            if not (0 <= parsed_offset <= 336):
                raise HierarchyError(f"Node {node_key!r} due_offset_hours must be between 0 and 336.")

        seg_filter = str(raw.get("segment_filter") or "").strip() or None
        pipe_id = str(raw.get("pipeline_id") or "").strip() or None
        thread_provided = "claude_thread_url" in raw
        thread_url = validate_claude_thread_url(raw.get("claude_thread_url")) if thread_provided else None

        by_key[node_key] = {
            "node_key": node_key,
            "parent_key": parent_key,
            "node_type": node_type,
            "display_name": display_name,
            "layer_label": layer_label,
            "owner_email": owner_email,
            "segment_filter": seg_filter,
            "pipeline_id": pipe_id,
            "due_offset_hours": parsed_offset,
            "claude_thread_url": thread_url,
            "_claude_thread_url_provided": thread_provided,
            "is_active": bool(raw.get("is_active", True)),
        }
        order.append(node_key)

    # Validate parent references exist and detect cycles while computing exact layer_depth
    depths: dict[str, int] = {}
    visiting: set[str] = set()

    def _compute_depth(k: str) -> int:
        if k in depths:
            return depths[k]
        if k in visiting:
            raise HierarchyError(f"Cycle detected in forecast hierarchy involving node {k!r}.")
        visiting.add(k)
        pk = by_key[k]["parent_key"]
        if pk is None:
            d = 0
        else:
            if pk not in by_key:
                raise HierarchyError(f"Node {k!r} references unknown parent_key {pk!r}.")
            if by_key[pk]["node_type"] != "rollup":
                raise HierarchyError(f"Parent node {pk!r} of {k!r} must have node_type='rollup'.")
            d = _compute_depth(pk) + 1
        visiting.remove(k)
        if d > MAX_HIERARCHY_DEPTH:
            raise HierarchyError(f"Forecast hierarchy exceeds maximum depth of {MAX_HIERARCHY_DEPTH} layers.")
        depths[k] = d
        return d

    for k in order:
        by_key[k]["layer_depth"] = _compute_depth(k)

    # Return deterministically ordered by (layer_depth, display_name, node_key)
    out = [by_key[k] for k in order]
    out.sort(key=lambda n: (n["layer_depth"], n["display_name"].lower(), n["node_key"]))
    return out


def build_auto_derived_hierarchy(
    deals: Sequence[Mapping[str, Any]],
    reps: Sequence[Mapping[str, Any]],
    *,
    program_title: str = "All Sales",
) -> list[dict[str, Any]]:
    """Zero-cold-start Day-1 2-layer virtual tree: Root ('all_sales') -> active deal-carrying reps."""
    rep_names: dict[str, str] = {}
    for r in reps:
        em = normalize_email(r.get("email"))
        if em:
            rep_names[em] = str(r.get("name") or em).strip()

    active_owners: set[str] = set()
    for d in deals:
        em = normalize_email(d.get("owner_email"))
        if em:
            active_owners.add(em)
            rep_names.setdefault(em, em)

    if not active_owners:
        active_owners = set(rep_names.keys())

    nodes: list[dict[str, Any]] = [
        {
            "node_id": "virtual:all_sales",
            "node_key": "all_sales",
            "parent_node_id": None,
            "parent_key": None,
            "layer_depth": 0,
            "layer_label": "Leadership",
            "node_type": "rollup",
            "display_name": program_title or "All Sales",
            "owner_email": None,
            "segment_filter": None,
            "pipeline_id": None,
            "due_offset_hours": 0,
            "is_active": True,
        }
    ]
    for em in sorted(active_owners):
        nodes.append({
            "node_id": f"virtual:{em}",
            "node_key": em,
            "parent_node_id": "virtual:all_sales",
            "parent_key": "all_sales",
            "layer_depth": 1,
            "layer_label": "Rep",
            "node_type": "rep",
            "display_name": rep_names.get(em, em),
            "owner_email": em,
            "segment_filter": None,
            "pipeline_id": None,
            "due_offset_hours": None,
            "is_active": True,
        })
    return nodes


def index_children(nodes: Sequence[Mapping[str, Any]]) -> dict[str | None, list[dict[str, Any]]]:
    """Map parent_key (None for roots) -> sorted child node dicts."""
    by_id = {str(n["node_id"]): str(n["node_key"]) for n in nodes if n.get("node_id") is not None}
    children: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for n in nodes:
        item = dict(n)
        pkey = item.get("parent_key")
        if pkey is None and item.get("parent_node_id") is not None:
            pkey = by_id.get(str(item["parent_node_id"]))
            item["parent_key"] = pkey
        children[pkey].append(item)
    for kids in children.values():
        kids.sort(key=lambda x: (int(x.get("layer_depth") or 0), str(x.get("display_name") or "").lower(), str(x["node_key"])))
    return children


def descendant_node_keys(root_key: str, children_map: Mapping[str | None, Sequence[Mapping[str, Any]]]) -> set[str]:
    """Return {root_key} plus all descendant node_keys."""
    seen: set[str] = set()
    stack = [root_key]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for ch in children_map.get(cur, ()):
            stack.append(str(ch["node_key"]))
    return seen


def filter_hierarchy_for_row_scope(
    nodes: Sequence[Mapping[str, Any]],
    row_scope: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """Enforce Viewer row_scope: return ONLY matching owner's node(s) + descendants (never peers/ancestors)."""
    if not row_scope:
        return [dict(n) for n in nodes]

    scope_owner = normalize_email(row_scope.get("owner_email"))
    scope_seg = str(row_scope.get("segment") or "").strip().lower() or None
    scope_pipe = str(row_scope.get("pipeline_id") or "").strip() or None

    children_map = index_children(nodes)
    allowed_keys: set[str] | None = None

    if scope_owner:
        roots = [
            str(n["node_key"])
            for n in nodes
            if normalize_email(n.get("owner_email")) == scope_owner
        ]
        allowed_keys = set()
        for rk in roots:
            allowed_keys |= descendant_node_keys(rk, children_map)

    out: list[dict[str, Any]] = []
    for n in nodes:
        nk = str(n["node_key"])
        if allowed_keys is not None and nk not in allowed_keys:
            continue
        n_seg = str(n.get("segment_filter") or "").strip().lower() or None
        if scope_seg and n_seg and n_seg != scope_seg:
            continue
        n_pipe = str(n.get("pipeline_id") or "").strip() or None
        if scope_pipe and n_pipe and n_pipe != scope_pipe:
            continue
        item = dict(n)
        # Re-root visible top nodes if their parent was filtered out by row_scope
        if allowed_keys is not None and item.get("parent_key") not in allowed_keys:
            item["parent_key"] = None
            item["parent_node_id"] = None
        out.append(item)
    return out


def expand_row_scope_for_hierarchy(
    nodes: Sequence[Mapping[str, Any]],
    row_scope: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Expand a manager's Viewer row_scope to strictly their hierarchy subtree's owner_emails.

    Fail-closed:
    - If row_scope is empty or has no owner_email, returns a shallow copy unchanged.
    - If nodes is empty or owner_email matches no node, returns row_scope unchanged (never widens).
    - If owner_email matches a manager/rollup node, returns owner_emails containing ONLY that node's
      email and its descendant nodes' emails (never peers or ancestors).
    """
    if not row_scope:
        return None
    base = dict(row_scope)
    if not base.get("owner_email") or not nodes:
        return base

    scoped = filter_hierarchy_for_row_scope(nodes, base)
    if not scoped:
        return base

    subtree_emails = sorted(
        {
            em
            for n in scoped
            if (em := normalize_email(n.get("owner_email"))) is not None
        }
    )
    if not subtree_emails:
        return base

    base["owner_emails"] = tuple(subtree_emails)
    roots = [n for n in scoped if not n.get("parent_key")]
    if roots and not base.get("segment"):
        root_segs = {str(n.get("segment_filter") or "").strip() for n in roots}
        if len(root_segs) == 1:
            only_seg = next(iter(root_segs))
            if only_seg:
                base["segment"] = only_seg
    if roots and not base.get("pipeline_id"):
        root_pipes = {str(n.get("pipeline_id") or "").strip() for n in roots}
        if len(root_pipes) == 1:
            only_pipe = next(iter(root_pipes))
            if only_pipe:
                base["pipeline_id"] = only_pipe
    return base


def detect_roster_drift(
    deals: Sequence[Mapping[str, Any]],
    reps: Sequence[Mapping[str, Any]],
    active_nodes: Sequence[Mapping[str, Any]],
    *,
    inactive_nodes: Sequence[Mapping[str, Any]] = (),
    fiscal_period: str | None = None,
    fy_start_month: int = 2,
) -> dict[str, Any]:
    """Compare HubSpot reps/deal-owners against configured forecast hierarchy nodes (Owner-only admin view)."""
    from forkops_core.packages.engine_helpers import stage_class, to_date, to_float
    from forkops_core.time import period_bounds

    p_bounds = period_bounds(fiscal_period, fy_start_month=fy_start_month) if fiscal_period else None

    rep_names: dict[str, str] = {}
    for r in reps:
        em = normalize_email(r.get("email"))
        if em:
            rep_names[em] = str(r.get("name") or em).strip()

    open_counts: dict[str, int] = defaultdict(int)
    open_pipe: dict[str, float] = defaultdict(float)
    qtd_won_counts: dict[str, int] = defaultdict(int)
    for d in deals:
        em = normalize_email(d.get("owner_email"))
        if not em:
            continue
        rep_names.setdefault(em, str(d.get("owner_name") or em).strip())
        sc = stage_class(d.get("dealstage"))
        amt = to_float(d.get("amount")) or 0.0
        if sc == "open":
            open_counts[em] += 1
            open_pipe[em] += amt
        elif sc == "closed_won" and p_bounds is not None:
            cd = to_date(d.get("closedate"))
            if cd is not None and p_bounds[0] <= cd <= p_bounds[1]:
                qtd_won_counts[em] += 1

    active_emails = {
        em
        for n in active_nodes
        if n.get("is_active", True) and (em := normalize_email(n.get("owner_email"))) is not None
    }
    archived_emails = {
        em
        for n in inactive_nodes
        if not n.get("is_active", True) and (em := normalize_email(n.get("owner_email"))) is not None
    }

    hubspot_reps = [
        {
            "email": em,
            "name": rep_names.get(em, em),
            "open_deal_count": open_counts.get(em, 0),
            "open_pipeline": round(open_pipe.get(em, 0.0), 2),
            "in_hierarchy": em in active_emails,
        }
        for em in sorted(rep_names.keys(), key=lambda e: (-open_pipe.get(e, 0.0), rep_names.get(e, e).lower(), e))
    ]

    new_hubspot_reps = [
        {
            "email": r["email"],
            "name": r["name"],
            "open_deal_count": r["open_deal_count"],
            "open_pipeline": r["open_pipeline"],
            "was_archived": r["email"] in archived_emails,
        }
        for r in hubspot_reps
        if r["email"] not in active_emails and (r["open_deal_count"] > 0 or qtd_won_counts.get(r["email"], 0) > 0)
    ]

    archived_summary = [
        {
            "node_key": str(n.get("node_key") or ""),
            "display_name": str(n.get("display_name") or n.get("node_key") or ""),
            "owner_email": normalize_email(n.get("owner_email")),
            "layer_label": str(n.get("layer_label") or "Rep"),
        }
        for n in inactive_nodes
        if not n.get("is_active", True)
    ]

    zero_activity_nodes = [
        {
            "node_key": str(n.get("node_key") or ""),
            "display_name": str(n.get("display_name") or n.get("node_key") or ""),
            "owner_email": em,
            "layer_label": str(n.get("layer_label") or "Rep"),
        }
        for n in active_nodes
        if n.get("is_active", True)
        and str(n.get("node_type") or "") == "rep"
        and (em := normalize_email(n.get("owner_email"))) is not None
        and open_counts.get(em, 0) == 0
        and qtd_won_counts.get(em, 0) == 0
    ]

    return {
        "hubspot_reps": hubspot_reps,
        "new_hubspot_reps": new_hubspot_reps,
        "inactive_nodes": archived_summary,
        "zero_activity_nodes": zero_activity_nodes,
    }
